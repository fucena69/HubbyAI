"""Add, read, and remove events on your Google Calendar by voice."""
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import gcal
import reminders as R
import schedparse as P

NAME = "Google Calendar"
EXAMPLES = ["add dentist to my Google calendar on Friday at 3 PM",
            "what's on my calendar tomorrow", "delete the last calendar event"]

DB_FILE = Path(__file__).resolve().parent.parent / "jarvis.db"
pending = P.Pending()
VERB = re.compile(r"(?:add|put|create|schedule|book|set up|make|save|new)\b(.*)", re.I)
CAL = re.compile(r"\b(?:to|on|in|into|onto|for)?\s*(?:my |the )?(?:google )?calendar\b", re.I)
DURATION = re.compile(r"\bfor (half an hour|half hour|(\d+|an?|one|two|three|four)\s*"
                      r"(minutes?|mins?|hours?|hrs?))\b", re.I)
WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4}


def db(sql: str, args: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(DB_FILE)) as con, con:
        return con.execute(sql, args).fetchall()


db("CREATE TABLE IF NOT EXISTS gcal_events (id TEXT PRIMARY KEY, summary TEXT, start TEXT, "
   "created TEXT NOT NULL)")


def spoken_time(when: datetime) -> str:
    return R.say_time(when)


def duration_minutes(text: str) -> tuple[int, str]:
    """Pull 'for 30 minutes' out of the text. Default is one hour."""
    m = DURATION.search(text)
    if not m:
        return 60, text
    text = text[:m.start()] + " " + text[m.end():]
    if m.group(1).lower().startswith("half"):
        return 30, text
    raw = m.group(2).lower()
    count = int(raw) if raw.isdigit() else WORDS.get(raw, 1)
    minutes = count * (60 if m.group(3).lower().startswith("h") else 1)
    return max(5, min(minutes, 1440)), text


def create(body: str, title_hint: str = "") -> str:
    minutes, body = duration_minutes(body)
    due, repeat, title, problem = P.resolve(body)
    if problem:
        kind, message = problem
        if kind in ("ampm", "time"):
            return pending.ask(kind, body, (title_hint, minutes), message)
        pending.clear()
        return message
    pending.clear()
    title = title or title_hint
    if not title:
        return "What should the event be called? Say the whole request again with a name."
    try:
        event_id = gcal.add_event(title, due, minutes, repeat)
    except gcal.CalendarError as exc:
        return str(exc)
    db("INSERT OR REPLACE INTO gcal_events (id, summary, start, created) VALUES (?, ?, ?, ?)",
       (event_id, title, due.isoformat(timespec="minutes"), datetime.now().isoformat(timespec="seconds")))
    every = "" if not repeat else f", repeating {repeat}"
    return (f"Added to your Google Calendar: {title}, {spoken_time(due)}{every}. "
            "I'll set a 10 minute pop-up reminder.")


def read_day(word: str) -> str:
    now = datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if word == "tomorrow":
        start += timedelta(days=1)
    elif word == "today":
        start = now          # from now on, not events already over
    try:
        items = gcal.events_between(start, start.replace(hour=0, minute=0, second=0) + timedelta(days=1)
                                    if word != "today" else now.replace(hour=0, minute=0, second=0) + timedelta(days=1))
    except gcal.CalendarError as exc:
        return str(exc)
    if not items:
        return f"Nothing on your Google Calendar {word}, Boss."
    parts = []
    for item in items[:8]:
        title = " ".join(str(item.get("summary") or "no title").split())[:80]
        begin = item.get("start", {})
        if "dateTime" in begin:
            when = datetime.fromisoformat(begin["dateTime"]).astimezone().strftime("%I:%M %p").lstrip("0")
            parts.append(f"{when}: {title}.")
        else:
            parts.append(f"All day: {title}.")
    more = f" And {len(items) - 8} more." if len(items) > 8 else ""
    return f"On your calendar {word}: " + " ".join(parts) + more


def delete_last() -> str:
    rows = db("SELECT id, summary FROM gcal_events ORDER BY created DESC, rowid DESC LIMIT 1")
    if not rows:
        return "I haven't added any calendar events that I can remove, Boss."
    event_id, title = rows[0]
    try:
        gcal.delete_event(event_id)
    except gcal.CalendarError as exc:
        return str(exc)
    db("DELETE FROM gcal_events WHERE id = ?", (event_id,))
    return f"Removed from your Google Calendar: {title}."


def handle(text: str) -> str | None:
    t = text.strip().rstrip(".!?").strip()
    mentions = re.search(r"\bcalendar\b", t, re.I)

    if mentions:
        if re.fullmatch(r"(?:cancel|remove|delete|undo)(?: the| my| that)?(?: last| latest| previous)?"
                        r"(?: google)?(?: calendar)?(?: event| appointment| entry)?(?: i (?:just )?added)?"
                        r"(?: from (?:my )?(?:google )?calendar)?", t, re.I):
            return delete_last()
        m = re.fullmatch(r"(?:what(?:'s| is| do i have)?|read|show|check|do i have anything|anything)"
                         r"(?: me)?(?: on| in| from)?(?: my| the)?(?: google)? calendar(?: (?:for )?(today|tomorrow))?"
                         r"(?: (today|tomorrow))?", t, re.I)
        if m:
            return read_day((m.group(1) or m.group(2) or "today").lower())
        m = VERB.match(t)
        if m:
            pending.clear()
            body = CAL.sub(" ", m.group(1))
            body = re.sub(r"\b(?:an? |the )?(?:new )?(?:calendar )?(?:event|appointment)\b(?: called| named| titled| for)?",
                          " ", body, count=1, flags=re.I)
            return create(body)

    result = pending.follow_up(t)
    if result is None:
        return None
    if result[0] == "reply":
        return result[1]
    return create(result[1], result[2][0])
