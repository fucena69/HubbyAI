"""Connect Hubby to the Hobbyist3D website, so he tells you about new quotations and messages.

Hubby asks the website (read-only) for anything new every minute. The website never connects to Hubby.
What customers write is only shown or read aloud. It is never run as a command or sent to the AI model.

Setup, once:   python h3dsite.py setup
Other:         python h3dsite.py test | disconnect

What the website must provide is described in website_api/README.md.
"""
import getpass
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(__file__).parent / "h3d_data.json"      # address and alert settings only, no token
SERVICE = "hubby-h3d"
ACCOUNT = "token"
CHECK_EVERY = 60
lock = threading.RLock()
last_list: list[dict] = []        # items from the latest spoken list
_notice = None                    # (highest id, text)
_inbox: list[dict] = []           # newest customer items, kept in memory only, for the dashboard
_files: dict = {}                 # small cache of downloaded images/3D files
MAX_IMAGE = 8 * 1024 * 1024
MAX_MODEL = 40 * 1024 * 1024
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


class SiteError(Exception):
    """An error whose message is safe to say aloud."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):    # never forward the token to another address
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def load() -> dict:
    data = {"url": "", "notify": True, "cursor": 0, "seen": 0}
    if DATA.exists():
        try:
            data.update(json.loads(DATA.read_text(encoding="utf-8")))
        except ValueError:
            pass
    return data


def save(data: dict) -> None:
    DATA.write_text(json.dumps(data), encoding="utf-8")


def configured() -> bool:
    return bool(load()["url"])


def _token() -> str | None:
    try:
        import keyring
    except ImportError:
        raise SiteError("I need the keyring package. Run pip install keyring.")
    return keyring.get_password(SERVICE, ACCOUNT)


def fetch(params: dict, url: str | None = None, token: str | None = None) -> list[dict]:
    """Ask the website for notifications. Returns a list of items."""
    base = (url or load()["url"]).rstrip("/")
    token = token or _token()
    if not base or not token:
        raise SiteError("Your website isn't connected yet. Run python h3dsite.py setup in my folder.")
    request = urllib.request.Request(f"{base}/api/hubby/notifications?{urllib.parse.urlencode(params)}",
                                     headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with _opener.open(request, timeout=15) as response:
            body = json.loads(response.read(2_000_000).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise SiteError("Your website refused my token. Run python h3dsite.py setup again.")
        raise SiteError(f"Your website answered with error {exc.code}.")
    except (urllib.error.URLError, OSError, TimeoutError):
        raise SiteError("I couldn't reach your website. Check that the Pi is on and the address is right.")
    except ValueError:
        raise SiteError("Your website sent something I couldn't understand.")
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise SiteError("Your website sent something I couldn't understand.")
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("id"), int)]


def setup(url: str, token: str) -> int:
    """Test the connection first, then save. Returns the newest notification id at this moment."""
    url = url.strip().rstrip("/")
    if not re.match(r"https?://[^\s/]+", url):
        raise SiteError("The address must start with http:// or https://")
    latest = fetch({"latest": 1}, url=url, token=token.strip())
    cursor = max((i["id"] for i in latest), default=0)          # only things that arrive from now on are "new"
    import keyring
    keyring.set_password(SERVICE, ACCOUNT, token.strip())
    with lock:
        data = load()
        data.update(url=url, cursor=cursor, seen=cursor, notify=True)
        save(data)
    return cursor


def disconnect() -> None:
    global _notice
    try:
        import keyring
        keyring.delete_password(SERVICE, ACCOUNT)
    except Exception:
        pass
    with lock:
        DATA.unlink(missing_ok=True)
        _notice = None


# ------------------------------------------------------------ speaking
def clean(text, limit: int) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or ""))
    text = re.sub(r"(?:https?://|www\.)\S+", "(link)", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " and more"


def kind(item: dict) -> str:
    return "message" if str(item.get("type", "")).lower().startswith("mess") else "quotation"


def money(item: dict) -> str:
    try:
        amount = float(item["amount"])
    except (KeyError, TypeError, ValueError):
        return ""
    currency = str(item.get("currency") or "PHP").upper()
    word = "pesos" if currency == "PHP" else clean(currency, 5)
    return f"{amount:,.0f} {word}"


def ago(item: dict) -> str:
    try:
        then = datetime.fromisoformat(str(item["created_at"]).replace("Z", "+00:00"))
        if then.tzinfo is None:
            then = then.astimezone()
        minutes = int((datetime.now(timezone.utc) - then).total_seconds() // 60)
    except (KeyError, ValueError):
        return ""
    if minutes < 2:
        return "just now"
    if minutes < 90:
        return f"{minutes} minutes ago"
    if minutes < 36 * 60:
        return f"{round(minutes / 60)} hours ago"
    return f"{round(minutes / 1440)} days ago"


def one_line(item: dict) -> str:
    who = clean(item.get("name"), 40) or "a customer"
    what = clean(item.get("summary") or item.get("title"), 90)
    if kind(item) == "quotation":
        parts = [f"quotation from {who}", what, money(item)]
    else:
        parts = [f"message from {who}", what]
    extras = []
    images = len(item.get("images") or [])
    if images:
        extras.append("1 image" if images == 1 else f"{images} images")
    if item.get("model_url"):
        extras.append("a 3D file")
    if extras:
        parts.append("with " + " and ".join(extras))
    when = ago(item)
    return ", ".join(p for p in parts if p) + (f", {when}" if when else "")


def list_reply(items: list[dict], what: str) -> str:
    global last_list
    with lock:
        last_list = items
    if not items:
        return f"No {what} on your website, Boss."
    return f"Newest {what}. " + " ".join(f"{i}: {one_line(item)}." for i, item in enumerate(items, 1)) + \
        " Say read quotation number, or read message number, and a number, for the details."


def latest(types: tuple[str, ...], limit: int = 5) -> list[dict]:
    params = {"latest": limit}
    if len(types) == 1:
        params["type"] = types[0]
    items = fetch(params)
    return [i for i in items if kind(i) in types or len(types) > 1][:limit]


def detail(number: int, wanted: str | None) -> str:
    with lock:
        items = [i for i in last_list if wanted is None or kind(i) == wanted]
    if not last_list:
        return "Ask me to check your website first, then say read quotation number one."
    if not 1 <= number <= len(items):
        return f"I only have {len(items)} {wanted or 'item'}{'s' if len(items) != 1 else ''} in that list, Boss."
    item = items[number - 1]
    who = clean(item.get("name"), 60) or "a customer"
    text = f"{kind(item).capitalize()} from {who}"
    when = ago(item)
    text += f", {when}." if when else "."
    for label, key in (("About", "title"), ("Details", "summary"), ("Contact", "contact")):
        value = clean(item.get(key), 350)
        if value:
            text += f" {label}: {value}."
    if money(item):
        text += f" Total: {money(item)}."
    return text


# ------------------------------------------------------------ dashboard inbox
def _safe_item(item: dict) -> dict:
    images = [str(u)[:500] for u in (item.get("images") or []) if isinstance(u, str)][:6]
    try:
        amount = float(item["amount"]) if item.get("amount") is not None else None
    except (TypeError, ValueError):
        amount = None
    model_url = item.get("model_url") if isinstance(item.get("model_url"), str) else ""
    return {
        "id": item["id"], "type": kind(item), "name": clean(item.get("name"), 60),
        "title": clean(item.get("title"), 120), "summary": clean(item.get("summary"), 600),
        "contact": clean(item.get("contact"), 120), "amount": amount,
        "currency": clean(item.get("currency") or "PHP", 5).upper(),
        "created_at": clean(item.get("created_at"), 40), "images": images,
        "model_url": model_url[:500], "model_name": clean(item.get("model_name") or model_url.rsplit("/", 1)[-1], 80),
    }


def refresh_inbox() -> None:
    """Keep the newest items in memory so the dashboard can show them."""
    global _inbox
    items = [_safe_item(i) for i in fetch({"latest": 20})]
    items.sort(key=lambda i: i["id"], reverse=True)
    with lock:
        _inbox = items


def inbox_view() -> dict:
    """What the dashboard shows. File addresses stay on the PC; the dashboard only gets counts."""
    data = load()
    with lock:
        items = list(_inbox)
    shown = [{**{k: v for k, v in i.items() if k not in ("images", "model_url")},
              "image_count": len(i["images"]), "has_model": bool(i["model_url"]),
              "model_is_stl": i["model_name"].lower().endswith(".stl") or i["model_url"].lower().split("?")[0].endswith(".stl"),
              "new": i["id"] > data["seen"]} for i in items]
    return {"connected": bool(data["url"]), "unread": sum(1 for i in shown if i["new"]), "items": shown}


def mark_seen(item_id: int | None = None) -> None:
    with lock:
        data = load()
        newest = max([i["id"] for i in _inbox] or [0])
        data["seen"] = max(data["seen"], newest if item_id is None else item_id)
        save(data)


def open_file(item_id: int, what: str, index: int = 0) -> tuple[bytes, str, str]:
    """Download a customer's image or 3D file through the website, with the token.
    Only addresses on the website itself are fetched. Returns (bytes, content type, file name)."""
    with lock:
        item = next((i for i in _inbox if i["id"] == item_id), None)
    if not item:
        raise SiteError("That item isn't in the latest list anymore.")
    if what == "image":
        if not 0 <= index < len(item["images"]):
            raise SiteError("That image doesn't exist.")
        path, limit = item["images"][index], MAX_IMAGE
    elif what == "model":
        path, limit = item["model_url"], MAX_MODEL
    else:
        raise SiteError("Unknown file type.")
    if not path:
        raise SiteError("There is no file.")
    base = load()["url"].rstrip("/")
    # A path like /api/hubby/files/x belongs to the same place the notifications come from, so it is added to the
    # saved address (which may end in /backend). A full address must be on that same host and port.
    target = base + path if path.startswith("/") and not path.startswith("//") else path
    a, b = urllib.parse.urlsplit(base), urllib.parse.urlsplit(target)
    if (a.scheme, a.netloc) != (b.scheme, b.netloc):
        raise SiteError("That file is not on your website, so I won't fetch it.")
    key = (item_id, what, index, target)
    if key in _files:
        return _files[key]
    token = _token()
    request = urllib.request.Request(target, headers={"Authorization": f"Bearer {token}"})
    try:
        with _opener.open(request, timeout=30) as response:
            content_type = response.headers.get_content_type()
            data = response.read(limit + 1)
    except (urllib.error.URLError, OSError, TimeoutError):
        raise SiteError("I couldn't download that file from your website.")
    if len(data) > limit:
        raise SiteError("That file is too large to show here.")
    name = (item["model_name"] if what == "model" and item["model_name"] else
            urllib.parse.urlsplit(target).path.rsplit("/", 1)[-1]) or what
    if what == "image":
        if content_type not in IMAGE_TYPES:
            raise SiteError("That file isn't a picture I can show safely.")
    else:
        content_type = "application/octet-stream"
    result = (data, content_type, name)
    if len(_files) >= 12:
        _files.pop(next(iter(_files)))
    _files[key] = result
    return result


# ------------------------------------------------------------ alerts
def check_new() -> None:
    global _notice
    data = load()
    if not data["url"]:
        return
    refresh_inbox()                       # the dashboard shows new items even when voice alerts are off
    if not data["notify"]:
        return
    items = sorted(fetch({"after": data["cursor"], "limit": 50}), key=lambda i: i["id"])
    items = [i for i in items if i["id"] > data["cursor"]]
    if not items:
        return
    quotes = [i for i in items if kind(i) == "quotation"]
    messages = [i for i in items if kind(i) == "message"]
    counts = []
    if quotes:
        counts.append("1 new quotation" if len(quotes) == 1 else f"{len(quotes)} new quotations")
    if messages:
        counts.append("1 new message" if len(messages) == 1 else f"{len(messages)} new messages")
    text = f"Boss, you have {' and '.join(counts)} on your website. " + \
           (f"{one_line(items[-1])[0].upper()}{one_line(items[-1])[1:]}. " if len(items) == 1 else f"The latest is a {one_line(items[-1])}. ") + \
           "Say check my website for the list."
    with lock:
        if load()["notify"]:
            _notice = (items[-1]["id"], text)


def pending_notice() -> list[dict]:
    if _notice:
        return [{"id": -2, "due": "website", "message": _notice[1]}]
    return []


def clear_notice() -> None:
    global _notice
    with lock:
        if _notice:
            data = load()
            data["cursor"] = max(data["cursor"], _notice[0])
            save(data)
            _notice = None


def set_notify(enabled: bool) -> None:
    global _notice
    with lock:
        data = load()
        data["notify"] = enabled
        save(data)
        _notice = None if not enabled else _notice


def status() -> dict:
    data = load()
    return {"connected": bool(data["url"]), "notify": data["notify"], "url": data["url"]}


def watch() -> None:
    reported = None
    while True:
        try:
            check_new()
            reported = None
        except SiteError as exc:
            if str(exc) != reported:
                reported = str(exc)
                print("Website check:", reported)
        except Exception as exc:
            print("Website check failed:", exc)
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if command == "setup":
            address = input("Website address, for example http://h3d.home : ").strip()
            secret = getpass.getpass("Hubby token (from your website admin): ")
            newest = setup(address, secret)
            print(f"Connected. Hubby will announce quotations and messages that arrive from now on (newest id {newest}).")
        elif command == "test":
            found = latest(("quotation", "message"), 3)
            print(f"Connected. Newest items: {[one_line(i) for i in found] or 'none yet'}")
        elif command == "disconnect":
            disconnect()
            print("Disconnected. The saved token was removed.")
        else:
            print("Usage: python h3dsite.py setup | test | disconnect")
    except SiteError as exc:
        raise SystemExit(str(exc))
