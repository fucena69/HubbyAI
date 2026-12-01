"""Read-only Gmail access for website emails.

Email text is only shown or read aloud. It is never run as a command,
sent to the AI model, or saved to disk or chat history.
"""
import email
import imaplib
import json
import re
import threading
import time
from email.policy import default as POLICY
from html.parser import HTMLParser
from pathlib import Path

DATA = Path(__file__).parent / "email_data.json"   # settings only, no password
SERVICE = "hubby-gmail"
CHECK_EVERY = 300        # seconds between automatic checks
LOOK_BACK = "newer_than:30d"
lock = threading.RLock()
last_list: list = []     # message ids from the latest spoken list
_notice = None           # (set of new ids, text)


def load() -> dict:
    data = {"address": "", "query": "", "notify": False, "announced": []}
    if DATA.exists():
        data.update(json.loads(DATA.read_text(encoding="utf-8")))
    return data


def save(data: dict) -> None:
    DATA.write_text(json.dumps(data), encoding="utf-8")


def get_password(address: str):
    import keyring   # Windows Credential Manager
    return keyring.get_password(SERVICE, address)


class Inbox:
    """A read-only connection to the Gmail inbox."""

    def __init__(self, address: str, password: str, query: str):
        self.address, self.password, self.query = address, password, query

    def __enter__(self):
        self.imap = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=20)
        try:
            self.imap.login(self.address, self.password)
            status, _ = self.imap.select("INBOX", readonly=True)
            if status != "OK":
                raise imaplib.IMAP4.error("Couldn't open the inbox")
        except Exception:
            self.imap.shutdown()
            raise
        return self

    def __exit__(self, *args):
        try:
            self.imap.logout()
        except Exception:
            pass

    def search(self) -> list[str]:
        """Ids matching the filter, newest first. Uses Gmail's own search words."""
        self.imap.literal = f"{self.query} {LOOK_BACK}".encode("utf-8")
        status, data = self.imap.uid("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW")
        if status != "OK":
            raise imaplib.IMAP4.error("Search failed")
        return [i.decode() for i in reversed(data[0].split())]

    def fetch(self, uid: str, part: str):
        # BODY.PEEK reads without marking the email as read.
        status, data = self.imap.uid("FETCH", uid, f"(FLAGS {part})")
        if status != "OK" or not data or not isinstance(data[0], tuple):
            raise imaplib.IMAP4.error("That email couldn't be read")
        flags = b" ".join(x[0] if isinstance(x, tuple) else x for x in data)
        return b"\\Seen" not in flags, email.message_from_bytes(data[0][1], policy=POLICY)


def connect_saved() -> Inbox:
    data = load()
    if not data["address"]:
        raise ValueError("Email isn't set up. Open the control panel to connect it.")
    password = get_password(data["address"])
    if not password:
        raise ValueError("I can't find the email password. Connect again in the control panel.")
    return Inbox(data["address"], password, data["query"])


def explain(exc: Exception) -> str:
    if isinstance(exc, (ValueError, ImportError)):
        return str(exc)
    if isinstance(exc, imaplib.IMAP4.error):
        return "Gmail refused the request. Check the address, app password and filter."
    return "I couldn't connect to Gmail. Check your internet connection."


def setup(address: str, password: str, query: str) -> int:
    """Test the login before saving anything."""
    address, query = address.strip(), " ".join(query.split())
    password = password.replace(" ", "") or (get_password(address) or "")
    if "@" not in address or not password:
        raise ValueError("Enter your Gmail address and app password.")
    if not query:
        raise ValueError("Enter a filter, so I read only website emails.")
    try:
        with Inbox(address, password, query) as inbox:
            found = inbox.search()
    except (OSError, imaplib.IMAP4.error) as exc:
        raise ValueError(explain(exc))
    import keyring
    with lock:
        keyring.set_password(SERVICE, address, password)
        data = load()
        data.update(address=address, query=query, announced=found)  # old mail isn't "new"
        save(data)
    return len(found)


def disconnect() -> None:
    global _notice
    with lock:
        address = load()["address"]
        if address and get_password(address):
            import keyring
            keyring.delete_password(SERVICE, address)
        DATA.unlink(missing_ok=True)
        last_list.clear()
        _notice = None


def clean(text, limit: int) -> str:
    text = re.sub(r"(?:https?://|www\.)\S+", "(link)", str(text or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " and more"


def sender(message) -> str:
    name, address = email.utils.parseaddr(str(message.get("From", "")))
    return clean(f"{name}, {address}" if name else address, 100)


def summary() -> str:
    try:
        with connect_saved() as inbox:
            ids = inbox.search()
            shown = ids[:5]
            lines, unread = [], 0
            for number, uid in enumerate(shown, 1):
                is_new, message = inbox.fetch(uid, "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)]")
                unread += is_new
                lines.append(f"Number {number}{', unread' if is_new else ''}, from {sender(message)}. "
                             f"Subject: {clean(message.get('Subject') or 'none', 100)}.")
    except Exception as exc:
        return explain(exc)
    last_list[:] = shown
    if not ids:
        return "No matching emails in your inbox from the last 30 days, Boss."
    print("\n".join(lines))
    return (f"I found {len(ids)} matching emails from the last 30 days. "
            f"Here are the latest {len(shown)}, with {unread} unread. " + " ".join(lines)
            + " Say read email number one to hear it.")


class TextOnly(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in ("style", "script", "title")

    def handle_endtag(self, tag):
        self.hidden -= tag in ("style", "script", "title") and self.hidden > 0

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def body_text(message) -> str:
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_subtype() == "html":
        parser = TextOnly()
        parser.feed(text)
        text = " ".join(parser.parts)
    return text


def read(number: int) -> str:
    """Read one email from the latest list; 0 means the newest matching email."""
    try:
        with connect_saved() as inbox:
            if number == 0:
                ids = inbox.search()
                if not ids:
                    return "There are no matching emails, Boss."
                uid = ids[0]
            elif 1 <= number <= len(last_list):
                uid = last_list[number - 1]
            else:
                return "Say check my email first, then choose a number from the list."
            _, message = inbox.fetch(uid, "BODY.PEEK[]<0.500000>")   # skip huge attachments
        content = clean(body_text(message), 600) or "I couldn't find readable text in it."
    except Exception as exc:
        return explain(exc)
    return (f"Email from {sender(message)}. Subject: {clean(message.get('Subject') or 'none', 100)}. "
            f"It says: {content}")


# ---------- Optional new-mail announcements ----------
def set_notify(enabled: bool) -> None:
    global _notice
    if enabled:
        with connect_saved() as inbox:
            existing = inbox.search()
    with lock:
        data = load()
        data["notify"] = enabled
        if enabled:
            data["announced"] = existing    # announce only mail that arrives from now on
        save(data)
        _notice = None


def check_new() -> None:
    global _notice
    data = load()
    if not data["notify"]:
        return
    with connect_saved() as inbox:
        new = set(inbox.search()) - set(data["announced"])
    with lock:
        if new and load()["notify"]:
            what = "1 new email" if len(new) == 1 else f"{len(new)} new emails"
            _notice = (new, f"Boss, you have {what} matching your website filter. Say check my email.")


def pending_notice() -> list[dict]:
    if _notice:
        return [{"id": -1, "due": "email", "message": _notice[1]}]
    return []


def clear_notice() -> None:
    global _notice
    with lock:
        if _notice:
            data = load()
            data["announced"] = sorted(set(data["announced"]) | _notice[0])[-1000:]
            save(data)
            _notice = None


def watch() -> None:
    reported = None
    while True:
        try:
            check_new()
            reported = None
        except Exception as exc:
            if explain(exc) != reported:
                reported = explain(exc)
                print("Email check:", reported)
        time.sleep(CHECK_EVERY)
