"""More memory for Hubby: dated chat history, natural fact learning, memory search and editing.

Everything is saved in jarvis.db on this PC.
  chatlog   every exchange with a date, so Hubby can recall what you talked about
  facts     the existing 'Remember that...' memories (shared with brain.py)
  settings  small on/off switches
"""
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

DB_FILE = Path(__file__).parent / "jarvis.db"
RETENTION_DAYS = 180
PENDING_SECONDS = 120
_LOCK = threading.Lock()
summarizer = None        # brain.py sets this to a function: prompt -> text
_pending = {"fact": None, "until": 0.0}

NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
           "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
NUM = r"(\d+|" + "|".join(NUMBERS) + r")"
SENSITIVE = re.compile(r"\b(?:password|passcode|passphrase|pin|cvv|otp|card number|account number|secret key|api key|token)\b", re.I)


def db(sql: str, args: tuple = ()) -> list[tuple]:
    with _LOCK, closing(sqlite3.connect(DB_FILE)) as con, con:
        return con.execute(sql, args).fetchall()


db("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, text TEXT NOT NULL, created TEXT NOT NULL)")
db("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, role TEXT NOT NULL, content TEXT NOT NULL)")
db("CREATE TABLE IF NOT EXISTS chatlog (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL)")
db("CREATE INDEX IF NOT EXISTS chatlog_ts ON chatlog (ts)")
db("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
db("DELETE FROM chatlog WHERE ts < ?", ((datetime.now() - timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds"),))


def setting(key: str, default: str = "") -> str:
    rows = db("SELECT value FROM settings WHERE key = ?", (key,))
    return rows[0][0] if rows else default


def put_setting(key: str, value: str) -> None:
    db("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))


def num(value: str) -> int:
    return int(value) if value.isdigit() else NUMBERS[value.lower()]


# ---------------------------------------------------------------- chat log
def log(user_text: str, reply: str) -> None:
    """Save one exchange. Anything that looks like a password or card detail is skipped."""
    if SENSITIVE.search(user_text) or SENSITIVE.search(reply):
        return
    now = datetime.now().isoformat(timespec="seconds")
    db("INSERT INTO chatlog (ts, role, content) VALUES (?, 'user', ?), (?, 'assistant', ?)",
       (now, user_text, now, reply))


def purge(text: str) -> None:
    """When a memory is forgotten, remove chat lines that repeat it."""
    if len(text.strip()) >= 6:
        db("DELETE FROM chatlog WHERE lower(content) LIKE ?", (f"%{text.strip().lower()}%",))


def clean_for_speech(text: str) -> str:
    """Remove markdown, links and emoji so the voice doesn't read symbols aloud."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\((?:https?://)?[^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"[*_`~>|]+", "", text)
    text = re.sub(r"[\U0001F000-\U0001FFFF☀-➿️]", "", text)
    text = re.sub(r"\s*\n+\s*", ". ", text)
    text = re.sub(r":\s*\.", ":", text)
    text = re.sub(r"\.\s*\.", ".", text)
    return re.sub(r"\s{2,}", " ", text).strip()


# ---------------------------------------------------------------- memories
TOPICS = [
    ("Business", "hobbyist3d shopee lazada customer customers order orders sell selling shop store business "
                 "price prices marketing product products profit supplier"),
    ("3D printing", "printer printers print printing filament stl bambu nozzle slicer model models"),
    ("Computer", "pc computer gpu windows drive monitor keyboard laptop phone server pi homelab"),
    ("People and pets", "wife husband girlfriend boyfriend partner son daughter kid kids mom dad brother sister "
                        "friend dog cat pet"),
    ("Preferences", "like likes love loves prefer prefers hate hates favorite always never usually"),
]


def topic_of(fact: str) -> str:
    words = set(re.findall(r"[a-z0-9]+", fact.lower()))
    for name, keywords in TOPICS:
        if words & set(keywords.split()):
            return name
    return "General"


def all_facts() -> list[tuple[int, str]]:
    """(number shown to Boss, text), numbered in the same order brain.py uses."""
    return [(i, text) for i, (_, text) in enumerate(db("SELECT id, text FROM facts ORDER BY id"), 1)]


def list_reply(rows: list[tuple[int, str]], intro: str) -> str:
    if len(rows) <= 5:
        return f"{intro} " + " ".join(f"{n}: {t}." for n, t in rows)
    groups: dict[str, list[str]] = {}
    for n, t in rows:
        groups.setdefault(topic_of(t), []).append(f"{n}: {t}.")
    return f"{intro} " + " ".join(f"{name}. {' '.join(items)}" for name, items in groups.items())


STOP = set("a an the my our your i me you it that this these those on in of to for about with what do did know "
           "told tell remember memory memories note notes saved have has anything something whats is are "
           "hubby please any all".split())


def keywords(text: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words]


def memory_search(topic: str) -> str:
    keys = keywords(topic)
    rows = all_facts()
    if not rows:
        return "I have no saved memories yet, Boss."
    if not keys:
        return list_reply(rows, "Here is what I remember.")
    found = [(n, t) for n, t in rows
             if all(k in t.lower() for k in keys) or any(k in topic_of(t).lower() for k in keys)]
    if not found:
        return f"I don't have a saved memory about {' '.join(keys)}, Boss."
    return list_reply(found, f"About {' '.join(keys)}, I remember.")


def edit_memory(number: int, new_text: str) -> str:
    rows = db("SELECT id, text FROM facts ORDER BY id")
    if not 1 <= number <= len(rows):
        return f"I don't have a memory number {number}. Ask what I remember to hear the numbers."
    fact_id, old = rows[number - 1]
    new_text = new_text.strip().rstrip(".")
    if not new_text:
        return "What should it say instead?"
    db("UPDATE facts SET text = ? WHERE id = ?", (new_text, fact_id))
    db("DELETE FROM messages WHERE lower(content) LIKE ?", (f"%{old.lower()}%",))   # stale chat can't bring it back
    purge(old)
    return f"Updated memory {number}. It was: {old}. Now: {new_text}."


# ---------------------------------------------------------------- learning facts
QUESTION_START = re.compile(r"^(?:what|who|when|where|why|how|which|can|could|would|will|do|does|did|is|are|am)\b", re.I)
TRANSIENT = re.compile(r"\b(?:today|tonight|tomorrow|yesterday|right now|later|this (?:morning|afternoon|evening|week)|"
                       r"just|about to|going to|gonna|want to|wanna|need to|have to|trying to|feel|feeling|tired|"
                       r"hungry|bored|busy|late|sorry|think|guess|wonder|wish)\b", re.I)
DURABLE = [
    re.compile(r"^my (?:name|nickname|birthday|business|shop|store|company|job|work|printer|printers|pc|computer|gpu|"
               r"phone|car|wife|husband|girlfriend|boyfriend|partner|son|daughter|kids?|dog|cat|pet|favou?rite \w+|"
               r"address|email|website|page|brand|niche|goal|budget|rate|price|schedule|timezone|city|hobby|"
               r"hobbies|main \w+) (?:is|are|was|were)\b.+", re.I),
    re.compile(r"^i (?:own|have a|have an|have my|use|run|sell|print on|print with|drive|work (?:at|for|as|on)|"
               r"live (?:in|at|near)|prefer|usually|always|never|speak|study|studied|am (?:a|an) |am from|"
               r"am based|like to|love to|hate to|don'?t like|do not like|really like|really love)\b.+", re.I),
    re.compile(r"^i'?m (?:a|an|from|based in|living in)\b.+", re.I),
    re.compile(r"^(?:from now on|going forward)\b.+", re.I),
    re.compile(r"^call me\b.+", re.I),
]
NOT_FACT = re.compile(r"^i (?:have|am|'m) (?:to|no|not|a (?:question|problem|idea|meeting|feeling)|an (?:idea|issue|appointment))\b", re.I)


def normalize_fact(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def looks_like_fact(text: str) -> bool:
    t = text.strip()
    words = len(t.split())
    if not 4 <= words <= 30 or t.endswith("?") or QUESTION_START.match(t):
        return False
    if SENSITIVE.search(t) or TRANSIENT.search(t) or NOT_FACT.match(t):
        return False
    return any(p.match(t) for p in DURABLE)


def already_known(fact: str) -> bool:
    key = normalize_fact(fact)
    return any(normalize_fact(t) == key for _, t in all_facts())


def save_fact(fact: str) -> None:
    db("INSERT INTO facts (text, created) VALUES (?, ?)", (fact, datetime.now().isoformat(timespec="seconds")))


def maybe_learn(message: str) -> str | None:
    """Offer to remember a lasting fact Boss mentions. Returns the question to ask, or None."""
    if setting("ask_to_remember", "on") != "on":
        return None
    fact = message.strip().rstrip(".!").strip()
    if not looks_like_fact(fact) or already_known(fact):
        return None
    _pending.update(fact=fact, until=time.time() + PENDING_SECONDS)
    return "Noted. Should I remember that, Boss?"


YES = re.compile(r"(?:yes|yeah|yep|yup|sure|ok|okay|please|do it|go ahead|save (?:it|that)|remember (?:it|that)|"
                 r"yes please|of course)", re.I)
NO = re.compile(r"(?:no|nope|nah|no thanks|don'?t|do not|never mind|skip( it)?|not now|forget it|cancel)", re.I)


# ---------------------------------------------------------------- recalling chats
def _span(word: str, now: datetime):
    """(start, end, spoken name) for a time word, or None."""
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    word = word.lower().strip()
    if word in ("", "today", "earlier", "earlier today", "so far"):
        return day, now + timedelta(minutes=1), "today"
    if word == "this morning":
        return day, day + timedelta(hours=12), "this morning"
    if word == "yesterday":
        return day - timedelta(days=1), day, "yesterday"
    if word == "last night":
        return day - timedelta(hours=6), day + timedelta(hours=4), "last night"
    if word in ("last week", "this week", "the past week", "past week"):
        return day - timedelta(days=7), now + timedelta(minutes=1), "the past week"
    for i, name in enumerate(DAYS):
        if word in (name, "on " + name, "last " + name):
            back = (now.weekday() - i) % 7 or 7
            start = day - timedelta(days=back)
            return start, start + timedelta(days=1), name.capitalize()
    return None


SPANS = (r"today|earlier today|earlier|so far|this morning|yesterday|last night|last week|this week|"
         r"(?:the )?past week|(?:on |last )?(?:" + "|".join(DAYS) + r")")


def _rows(start: datetime, end: datetime, role: str | None = None) -> list[tuple[str, str, str]]:
    sql = "SELECT ts, role, content FROM chatlog WHERE ts >= ? AND ts < ?"
    args: list = [start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")]
    if role:
        sql += " AND role = ?"
        args.append(role)
    return db(sql + " ORDER BY id", tuple(args))


def _short(text: str, limit: int = 70) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def first_log_day() -> str | None:
    rows = db("SELECT MIN(ts) FROM chatlog")
    return rows[0][0] if rows and rows[0][0] else None


def recall_day(word: str) -> str:
    now = datetime.now()
    span = _span(word, now)
    if span is None:
        return "Tell me which day, like today, yesterday, or Monday."
    start, end, label = span
    asked = [c for _, r, c in _rows(start, end, "user") if len(c.split()) >= 2]
    if not asked:
        first = first_log_day()
        since = f" I started saving dated chats on {datetime.fromisoformat(first):%B} {datetime.fromisoformat(first).day}." if first else ""
        return f"I don't have any saved chat for {label}, Boss.{since}"
    if summarizer and len(asked) >= 3:
        log_text = "\n".join(f"Boss: {_short(c, 160)}" for c in asked[-40:])[-3000:]
        try:
            summary = summarizer(
                "Here is what Boss asked his assistant Hubby for " + label + ". In two short spoken sentences, "
                "say what they talked about. No lists, no markdown.\n\n" + log_text)
            summary = clean_for_speech(summary or "")
            if summary:
                return summary
        except Exception:
            pass
    items = " ".join(f"{_short(c, 60)}." for c in asked[-5:])
    return f"For {label}, you asked {len(asked)} things. The latest were: {items}"


def recall_topic(topic: str) -> str:
    keys = keywords(topic)
    if not keys:
        return "What should I look for?"
    rows = db("SELECT ts, content FROM chatlog WHERE role = 'user' ORDER BY id DESC LIMIT 2000")
    hits = [(ts, c) for ts, c in rows if all(k in c.lower() for k in keys)][:3]
    if not hits:
        return f"I can't find anything in our saved chats about {' '.join(keys)}, Boss."
    parts = []
    for ts, content in hits:
        when = datetime.fromisoformat(ts)
        parts.append(f"{when:%A, %B} {when.day} at {when:%I:%M %p}".replace(" 0", " ") + f", you said: {_short(content, 90)}.")
    return " ".join(parts)


# ---------------------------------------------------------------- main entry
def command(message: str) -> str | None:
    """Memory and recall commands. Returns a reply, or None if it isn't one of them."""
    text = message.strip().rstrip(".!?").strip()
    text = re.sub(r"^(?:please|hubby|hey|okay|ok|can you|could you)\b[,\s]*", "", text, flags=re.I)

    if _pending["fact"] and time.time() < _pending["until"]:
        if YES.fullmatch(text):
            fact, _pending["fact"] = _pending["fact"], None
            if not already_known(fact):
                save_fact(fact)
            return f"Saved, Boss: {fact}."
        if NO.fullmatch(text):
            _pending["fact"] = None
            return "Okay, I won't save it."
    _pending["fact"] = None            # any other message cancels the offer

    if re.fullmatch(r"(?:stop|don'?t|do not) (?:asking|ask)(?: me)?(?: to| if i want you to| whether to)? "
                    r"(?:remember|save)(?: things| facts| stuff| that| anything)?", text, re.I):
        put_setting("ask_to_remember", "off")
        return "Okay, I'll stop offering to remember things. You can still say Remember that."
    if re.fullmatch(r"(?:start|resume|keep|go back to) (?:asking|offering)(?: me)?(?: to| if i want you to)? "
                    r"(?:remember|save)(?: things| facts| stuff| that| anything)?(?: again)?"
                    r"|ask(?: me)? (?:to|if i want you to) remember things(?: again)?", text, re.I):
        put_setting("ask_to_remember", "on")
        return "Okay, I'll offer to remember lasting facts again."

    if re.fullmatch(r"(?:what (?:do|did) you (?:remember|know)(?: about me)?|what do you know|"
                    r"(?:list|show|read)(?: me)?(?: all)?(?: of)?(?: my| the)? (?:memories|notes|facts)|"
                    r"what(?:'s| is) in (?:your )?memory)", text, re.I):
        rows = all_facts()
        return list_reply(rows, "Here is what I remember.") if rows else "I have no saved memories yet, Boss."

    m = re.fullmatch(r"(?:what (?:do|did) you (?:know|remember)|what did i tell you|what have i told you|"
                     r"do you remember anything)(?: about| regarding| on)? (.+)", text, re.I) or \
        re.fullmatch(r"(?:search|find|look (?:in|through)|check)(?: my| your| the)? (?:memory|memories)"
                     r"(?: for| about)? (.+)", text, re.I)
    if m and not re.search(r"\b(?:yesterday|today|last night|this morning)\b", m.group(1), re.I):
        reply = memory_search(m.group(1))
        # "what do you know about X" with no saved memory: let the knowledge base and the model try
        if reply.startswith("I don't have a saved memory about") and not re.match(r"(?:search|find|look|check)", text, re.I):
            return None
        return reply

    m = re.fullmatch(r"(?:change|update|edit|correct|fix|replace|rewrite)(?: the)?(?: memory| note| fact)?"
                     r"(?: number| no\.?| #)? " + NUM + r"(?:(?: to| with| so it says| should say| should be| is| as)"
                     r"|[:,])\s*(.+)", text, re.I)
    if m:
        return edit_memory(num(m.group(1)), m.group(2))

    m = re.fullmatch(r"(?:what (?:did|have) (?:we|i)|what (?:was|were) (?:we|i)) "
                     r"(?:talk(?:ed|ing)?|discuss(?:ed|ing)?|chat(?:ted|ting)?|say|said|ask(?:ed|ing)?|do|done|up to)"
                     r"(?: about)?(?: with you)?(?: " + f"({SPANS})" + r")?(?: " + f"({SPANS})" + r")?", text, re.I) or \
        re.fullmatch(r"(?:summari[sz]e|recap|sum up)(?: for me)?(?: our| my)?(?: chat| chats| conversation| talk| day)?"
                     r"(?: from| of| for)?(?: " + f"({SPANS})" + r")?", text, re.I)
    if m:
        word = next((g for g in m.groups() if g), "today")
        return recall_day(word)

    m = re.fullmatch(r"(?:when|what) (?:did|have) i (?:ask|asked|tell|told|say|said|mention|mentioned|talk|talked)"
                     r"(?: you| to you)?(?: about| regarding)? (.+)", text, re.I) or \
        re.fullmatch(r"did i (?:ever )?(?:ask|tell|mention|say)(?: you)?(?: about| regarding)? (.+)", text, re.I) or \
        re.fullmatch(r"what did i (?:ask|tell you|say|say to you)(?: you)? (?:about|regarding) (.+)", text, re.I)
    if m:
        return recall_topic(m.group(1))

    if re.fullmatch(r"(?:clear|delete|erase|wipe)(?: all)?(?: of)?(?: our| my| the)? (?:chat|conversation|saved chat)"
                    r"(?: history| log| logs)?", text, re.I):
        count = db("SELECT COUNT(*) FROM chatlog")[0][0]
        db("DELETE FROM chatlog")
        db("DELETE FROM messages")
        return f"Done. I erased {count // 2} saved exchanges. Your memories are untouched."

    return None
