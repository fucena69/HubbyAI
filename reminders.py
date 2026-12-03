"""Reminders and scheduled events, handled in code so times are never guessed."""
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

DB_FILE = Path(__file__).parent / "jarvis.db"

ONES = "one two three four five six seven eight nine".split()
WORDS = {w: i for i, w in enumerate(ONES, 1)}
WORDS.update({w: i for i, w in enumerate(
    "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), 10)})
for tens, value in (("twenty", 20), ("thirty", 30), ("forty", 40), ("fifty", 50)):
    WORDS[tens] = value
    for i, w in enumerate(ONES, 1):
        WORDS[f"{tens} {w}"] = value + i
WORD_RE = "|".join(sorted(WORDS, key=len, reverse=True))

DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
MONTHS = ("january february march april may june july august "
          "september october november december").split()
UNIT = r"(second|minute|hour|day)s?"

HELP = ("I didn't set it. Say, for example, 'remind me in 10 minutes to check the printer', "
        "'remind me every 10 minutes to stretch', "
        "'remind me every Monday at 9 AM to call mom', "
        "or 'remind me tomorrow at 9 AM to pack the order'.")


def _span(n: int, unit: str) -> timedelta:
    return timedelta(**{unit.lower().rstrip("s") + "s": n})


def db(sql: str, args: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(DB_FILE)) as con, con:
        return con.execute(sql, args).fetchall()


db("CREATE TABLE IF NOT EXISTS reminders "
   "(id INTEGER PRIMARY KEY, text TEXT NOT NULL, due TEXT NOT NULL, repeat TEXT NOT NULL DEFAULT '')")


def normalize(text: str) -> str:
    """Tidy speech-to-text output: 'p.m.' to 'pm', and number words to digits."""
    text = text.strip().rstrip(".!?").strip()
    text = re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", text, flags=re.I)
    text = re.sub(r"(?<=\w)-(?=\w)", " ", text)
    digits = lambda m: str(WORDS[m.group(1).lower()])
    # Only convert number words used as times, so the task text stays as spoken.
    text = re.sub(rf"\b({WORD_RE})\b(?=\s+(?:seconds?|minutes?|hours?|days?|am\b|pm\b|o'?clock))",
                  digits, text, flags=re.I)
    text = re.sub(rf"(?:(?<=\bat )|(?<=\bnumber ))({WORD_RE})\b", digits, text, flags=re.I)
    # Short units, "one more minute", and "1 minute from now".
    for short, full in (("secs?", "seconds"), ("mins?", "minutes"), ("hrs?", "hours")):
        text = re.sub(rf"(?<=\d)\s*{short}\b", f" {full}", text, flags=re.I)
    text = re.sub(r"\b(?:1|a|an|one) more (second|minute|hour|day)\b", r"1 \1", text, flags=re.I)
    text = re.sub(r"\b(?:in |after )?(\d+|a|an) (seconds?|minutes?|hours?|days?) from now\b",
                  r"in \1 \2", text, flags=re.I)
    return text


def take(pattern: str, text: str):
    """Find a pattern and cut it out of the text."""
    m = re.search(pattern, text, re.I)
    if m:
        text = text[:m.start()] + " " + text[m.end():]
    return m, text


def parse_when(text: str, now: datetime):
    """Return (due, repeat, task, error)."""
    # 0) Interval repeats: every 10 minutes / every hour / every 2 days
    m, rest = take(rf"\bevery (?:(\d+|a|an)\s+)?(seconds?|minutes?|hours?)\b", text)
    if m:
        raw = m.group(1)
        count = 1 if (raw is None or raw.lower() in ("a", "an")) else int(raw)
        unit = m.group(2).lower().rstrip("s")
        if count < 1 or count > 10000:
            return None, "", text, "That's too far ahead or invalid."
        repeat = f"{count} {unit}{'s' if count != 1 else ''}"
        return now + _span(count, unit), repeat, rest, None

    m, rest = take(rf"\bevery (\d+|a|an)\s+days?\b", text)
    if m:
        count = 1 if m.group(1).lower() in ("a", "an") else int(m.group(1))
        if count < 1 or count > 10000:
            return None, "", text, "That's too far ahead or invalid."
        repeat = f"{count} day{'s' if count != 1 else ''}"
        return now + _span(count, "day"), repeat, rest, None

    # Weekly: every Monday / every weekday / every weekend (continue into clock parsing)
    weekly_repeat = None
    m, text = take(rf"\bevery ({'|'.join(DAYS)})\b", text)
    if m:
        weekly_repeat = m.group(1).lower()
    else:
        m, text = take(r"\bevery (weekday|weekdays|weekend|weekends)\b", text)
        if m:
            w = m.group(1).lower()
            weekly_repeat = "weekday" if w.startswith("weekday") else "weekend"

    if weekly_repeat is None and re.search(r"\bevery\b|\bweekly\b|\bmonthly\b", text, re.I) and not re.search(
            r"\b(?:every ?day|daily)\b", text, re.I):
        return None, "", text, (
            "I can repeat every N minutes/hours/days, daily, every Monday, "
            "every weekday, or every weekend."
        )

    # 1) Relative one-shot
    m, rest = take(r"\b(?:in|after) half an hour\b", text)
    if m:
        return now + timedelta(minutes=30), "", rest, None
    m, rest = take(rf"\b(?:in|after) (\d+|a|an) {UNIT}"
                   rf"(?: and (?:(a half)|(\d+) {UNIT}))?\b", text)
    if m:
        count = 1 if m.group(1).lower() in ("a", "an") else int(m.group(1))
        if count > 10000:
            return None, "", text, "That's too far ahead."
        delta = _span(count, m.group(2))
        if m.group(3):
            delta += _span(1, m.group(2)) / 2
        if m.group(4):
            delta += _span(min(int(m.group(4)), 10000), m.group(5))
        if not delta:
            return None, "", text, HELP
        return now + delta, "", rest, None

    # 2) Day / period / weekly
    repeat, day, period = "", None, None
    if weekly_repeat:
        repeat = weekly_repeat
        if weekly_repeat in DAYS:
            target = DAYS.index(weekly_repeat)
            ahead = (target - now.weekday()) % 7
            day = now.date() + timedelta(days=ahead)
        elif weekly_repeat == "weekday":
            ahead = 0
            while (now.weekday() + ahead) % 7 > 4:
                ahead += 1
            day = now.date() + timedelta(days=ahead)
        else:
            ahead = 0
            while (now.weekday() + ahead) % 7 < 5:
                ahead += 1
            day = now.date() + timedelta(days=ahead)

    m, text = take(r"\b(?:every ?day|daily)\b", text)
    if m:
        repeat = "daily"

    m, text = take(r"\b(?:in the |this )(morning|afternoon|evening)\b", text)
    if m:
        period = "am" if m.group(1).lower() == "morning" else "pm"
    m, text = take(r"\b(today|tonight|tomorrow(?: (?:morning|afternoon|evening|night))?)\b", text)
    if m:
        word = m.group(1).lower()
        day = now.date() + timedelta(days=1 if word.startswith("tomorrow") else 0)
        if word.endswith("morning"):
            period = "am"
        elif word.endswith(("afternoon", "evening", "night")):
            period = "pm"
    if day is None:
        m, text = take(rf"\b(?:on |this |next )?({'|'.join(DAYS)})\b", text)
        if m:
            ahead = (DAYS.index(m.group(1).lower()) - now.weekday()) % 7 or 7
            day = now.date() + timedelta(days=ahead)
    if day is None:
        months = "|".join(MONTHS)
        m, text = take(rf"\b(?:on )?({months}) (\d{{1,2}})(?:st|nd|rd|th)?\b", text)
        if m:
            month, number = MONTHS.index(m.group(1).lower()) + 1, int(m.group(2))
            try:
                day = now.date().replace(month=month, day=number)
                if day < now.date():
                    day = day.replace(year=day.year + 1)
            except ValueError:
                return None, "", text, "That date isn't valid, so I didn't set it."

    # 3) Time
    m, text = take(r"\b(?:at )?(noon|midnight)\b", text)
    if m:
        hour, minute = (12 if m.group(1).lower() == "noon" else 0), 0
    else:
        m, text = take(r"\bat (\d{1,2})(?:[:. ]?(\d{2}))?(?:\s*o'?clock)?(?:\s*(am|pm))?\b", text)
        if not m:
            m, text = take(r"\b(\d{1,2})(?:[:.]?(\d{2}))?\s*(am|pm)\b", text)
        if not m:
            return None, "", text, HELP
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        ampm = (m.group(3) or period or "").lower()
        if minute > 59 or hour > 23 or (ampm and not 1 <= hour <= 12):
            return None, "", text, "That time isn't valid, so I didn't set it."
        if ampm:
            hour = hour % 12 + (12 if ampm == "pm" else 0)
        elif 1 <= hour <= 12:
            return None, "", text, "Please say AM or PM. I didn't set it yet, so say the whole reminder again."

    clock = datetime.min.time().replace(hour=hour, minute=minute)
    due = datetime.combine(day or now.date(), clock)
    if due <= now:
        if repeat in DAYS:
            due += timedelta(days=7)
        elif repeat == "weekday":
            due += timedelta(days=1)
            while due.weekday() > 4:
                due += timedelta(days=1)
        elif repeat == "weekend":
            due += timedelta(days=1)
            while due.weekday() < 5:
                due += timedelta(days=1)
        elif day is None or repeat:
            due += timedelta(days=1)
        else:
            return None, "", text, "That time has already passed, so I didn't set it."
    return due, repeat, text, None


def say_time(due: datetime) -> str:
    return f"{due:%A, %B} {due.day} at {due:%I:%M %p}".replace(" at 0", " at ")


def listing() -> list[tuple]:
    return db("SELECT id, text, due, repeat FROM reminders ORDER BY due, id")


# ---------- Remembering an unfinished reminder ----------
PENDING_SECONDS = 120
pending = None   # {"slots": {...}, "task": str, "need": str, "expires": datetime, "misses": int}

TIME_PATTERNS = [   # (slot, pattern); order matters
    ("rel", r"\b(?:in|after) half an hour\b"),
    ("rel", rf"\b(?:in|after) (?:\d+|a|an) {UNIT}(?: and (?:a half|\d+ {UNIT}))?\b"),
    # Interval + weekly repeats (parsed fully inside parse_when)
    ("repeat", rf"\bevery (?:(?:\d+|a|an)\s+)?(?:seconds?|minutes?|hours?|days?)\b"),
    ("repeat", rf"\bevery (?:{'|'.join(DAYS)}|weekday|weekdays|weekend|weekends)\b"),
    ("repeat", r"\b(?:every ?day|daily)\b"),
    ("period", r"\b(?:in the |this )(?:morning|afternoon|evening)\b"),
    ("day", r"\b(?:today|tonight|tomorrow(?: (?:morning|afternoon|evening|night))?)\b"),
    ("day", rf"\b(?:on |this |next )?(?:{'|'.join(DAYS)})\b"),
    ("day", rf"\b(?:on )?(?:{'|'.join(MONTHS)}) \d{{1,2}}(?:st|nd|rd|th)?\b"),
    ("clock", r"\b(?:at )?(?:noon|midnight)\b"),
    ("clock", r"\bat \d{1,2}(?:[:. ]?\d{2})?(?:\s*o'?clock)?(?:\s*(?:am|pm))?(?!\w)"),
    ("clock", r"\b\d{1,2}(?:[:.]?\d{2})?\s*(?:am|pm)\b"),
]
# While waiting for an answer, these start a different request.
OTHER_COMMAND = re.compile(
    r"(?:remember|forget about|delete|remove|erase|cancel .*reminder|open|launch|type|quote|"
    r"draft|write|list|show|schedule|what|who|how|why|when|where|which|is|are|"
    r"do you|does|did|tell me|stop|change|use voice|read|any new|"
    r"check (?:my |the )?(?:new |website )?(?:e[ -]?mails?|gmail|mail|inbox))\b", re.I)
NEVER_MIND = r"(?:never ?mind|cancel(?: it| that| (?:the|this|that) reminder)?|forget it|stop it|no reminder)"


def split_request(text: str):
    """Separate the time phrases from the task."""
    slots = {}
    for slot, pattern in TIME_PATTERNS:
        m = re.search(pattern, text, re.I)
        if m and slot not in slots:
            slots[slot] = m.group(0)
            text = text[:m.start()] + " | " + text[m.end():]
    task = " ".join(text.replace("|", " ").split()).strip(" ,.?")
    task = re.sub(r"^(?:(?:to|that|about|for|and|please)\b[\s,]*)+", "", task, flags=re.I)
    task = re.sub(r"(?:[\s,]+(?:to|on|at|for|and|please))+$", "", task, flags=re.I)
    return slots, task


def merge(old: dict, new: dict) -> dict:
    """Newer details replace older ones."""
    result = dict(old)
    if "rel" in new:
        for slot in ("day", "clock", "period"):
            result.pop(slot, None)
    elif {"day", "clock"} & set(new):
        result.pop("rel", None)
    if "clock" in new:
        result.pop("period", None)
    result.update(new)
    return result


def ask(slots: dict, task: str, need: str, question: str) -> str:
    global pending
    pending = {"slots": slots, "task": task, "need": need, "misses": 0, "question": question,
               "expires": datetime.now() + timedelta(seconds=PENDING_SECONDS)}
    return question


def _repeat_label(rep: str) -> str:
    if not rep:
        return ""
    if rep == "daily":
        return ", repeating daily"
    if rep in DAYS:
        return f", repeating every {rep.capitalize()}"
    if rep == "weekday":
        return ", repeating every weekday"
    if rep == "weekend":
        return ", repeating every weekend"
    return f", repeating every {rep}"


def build(slots: dict, task: str) -> str:
    """Save the reminder, or ask for the one thing that's missing."""
    global pending
    pending = None
    # Interval "every 10 minutes" is enough on its own (no clock needed).
    has_interval = "repeat" in slots and re.search(
        r"every (?:(?:\d+|a|an)\s+)?(?:seconds?|minutes?|hours?|days?)\b",
        slots.get("repeat", ""), re.I)
    if "rel" not in slots and "clock" not in slots and not has_interval:
        # Weekly still needs a clock time
        return ask(slots, task, "time", "What time, Boss?")

    when = " ".join(slots.values())
    try:
        due, repeat, _, error = parse_when(when, datetime.now())
    except OverflowError:
        return "That's too far ahead, so I didn't set it."
    if error:
        if error.startswith("Please say AM or PM"):
            return ask(slots, task, "ampm", "AM or PM, Boss?")
        if "I can repeat every" in error or "daily" in error.lower():
            return error
        kept = {k: v for k, v in slots.items() if k not in ("clock", "rel")}
        if "already passed" in error:
            return ask(kept, task, "time", "That time has already passed. What new time?")
        kept.pop("day", None)
        return ask(kept, task, "time", "I didn't get a valid date and time. What day and time?")
    if not task:
        return ask(slots, task, "task", "What should I remind you about, Boss?")

    db("INSERT INTO reminders (text, due, repeat) VALUES (?, ?, ?)",
       (task, due.isoformat(timespec="seconds"), repeat))
    return f"Reminder set, Boss: {task}, on {say_time(due)}{_repeat_label(repeat)}."


def new_request(body: str, default_task: str = "") -> str:
    slots, task = split_request(body)
    if pending and datetime.now() < pending["expires"]:
        # Repeating "remind me ..." keeps the details already given.
        slots = merge(pending["slots"], slots)
        task = task or pending["task"]
    return build(slots, task or default_task)


def follow_up(text: str) -> str | None:
    """Use a short answer to finish the unfinished reminder."""
    global pending
    if pending is None:
        return None
    if datetime.now() >= pending["expires"]:
        pending = None
        return None
    if re.fullmatch(NEVER_MIND, text, re.I):
        pending = None
        return "Okay Boss, I didn't set that reminder."
    if OTHER_COMMAND.match(text):
        pending = None
        return None

    need, slots, task = pending["need"], pending["slots"], pending["task"]
    answer = re.sub(r"\b([ap]) m\b", r"\1m", text, flags=re.I)
    answer = re.sub(r"^(?:(?:it's|its|it is|make it|set it|i said|yes|um+|uh+)\b[\s,]*)+", "",
                    answer, flags=re.I)
    answer = re.sub(r"[\s,]+please$", "", answer, flags=re.I)

    if need == "ampm":
        m = re.fullmatch(r"(?:in the |at )?(am|pm|morning|afternoon|evening|night)", answer, re.I)
        if m:
            half = "am" if m.group(1).lower() in ("am", "morning") else "pm"
            clock = re.sub(r"\s*o'?clock", "", slots["clock"], flags=re.I)
            return build({**slots, "clock": f"{clock} {half}"}, task)

    if need == "task":
        new_slots, new_task = split_request(answer)
        if new_slots and not new_task:           # Boss corrected the time
            return build(merge(slots, new_slots), task)
        answer = re.sub(r"^(?:(?:to|that|about|for)\b\s*)+", "", answer, flags=re.I)
        if answer:
            return build(slots, answer)
    else:
        if re.fullmatch(r"\d{1,2}(?:[:. ]?\d{2})?(?:\s*o'?clock)?", answer, re.I):
            answer = "at " + answer
        elif re.fullmatch(rf"(?:\d+|a|an) {UNIT}", answer, re.I):
            answer = "in " + answer
        new_slots, rest = split_request(answer)
        if new_slots:
            merged = merge(slots, new_slots)
            if need == "ampm" and "clock" not in new_slots and "period" not in new_slots \
                    and "day" not in new_slots and "rel" not in new_slots:
                merged = slots
            return build(merged, task or rest)

    pending["misses"] += 1
    if pending["misses"] >= 3:
        pending = None
        return "I still didn't get it, so I didn't set the reminder."
    return f"Sorry, I didn't catch that. {pending['question']} You can also say never mind."


def cancel(request: str) -> str:
    rows = listing()
    if not rows:
        return "You have no reminders, Boss."
    number = re.search(r"\b(\d+)\b", request)
    if re.search(r"\b(last|latest|newest)\b", request, re.I):
        found = [max(rows, key=lambda r: r[0])]
    elif number:
        n = int(number.group(1))
        found = rows[n - 1:n] if n >= 1 else []
    else:
        found = []
    if not found:
        return "Nothing was cancelled. Ask for my reminders, then say 'cancel reminder number' and its number."
    db("DELETE FROM reminders WHERE id = ?", (found[0][0],))
    return f"Cancelled: {found[0][1]}."


def reminder_command(message: str) -> str | None:
    """Return a reply if the message is about reminders, otherwise None."""
    global pending
    text = normalize(message)
    if re.search(r"\b(?:alarms?|calendar)\b", text, re.I):
        return None   # alarms and Google Calendar have their own skills
    text = re.sub(r"^(?:(?:please|hubby|hey|okay|ok|so|and|can you|could you|will you|would you|"
                  r"i want you to|i need you to)\b[,\s]*)+", "", text, flags=re.I)

    if re.fullmatch(r"(?:(?:what are|what's|whats|what is|list|show)(?: me)?(?: all)?(?: of)?"
                    r"(?: my| the)? (?:reminders|schedule|events)|do i have any reminders)",
                    text, re.I):
        rows = listing()
        if not rows:
            return "You have no reminders, Boss."
        def short_rep(rep: str) -> str:
            if not rep:
                return ""
            if rep == "daily":
                return ", daily"
            if rep in DAYS:
                return f", every {rep.capitalize()}"
            if rep in ("weekday", "weekend"):
                return f", every {rep}"
            return f", every {rep}"
        return "Here are your reminders. " + " ".join(
            f"{i}: {t}, {say_time(datetime.fromisoformat(d))}{short_rep(rep)}."
            for i, (_, t, d, rep) in enumerate(rows, 1))

    m = re.match(r"(?:cancel|delete|remove|erase|forget)\b(.*\breminders?\b.*)", text, re.I)
    if m and not (pending and re.fullmatch(r"cancel (?:the|this|that) reminder", text, re.I)):
        return cancel(m.group(1))

    # "set a/the reminder", "set a timer for 5 minutes", "set an alarm at 6 AM"
    m = re.match(r"(?:set|add|create|make)(?: me)?(?: up)?(?: a| an| the| my| another)? "
                 r"(reminder|alarm|timer)\b(.*)", text, re.I)
    if m:
        body, kind = m.group(2), m.group(1).lower()
        if kind == "timer":
            body = re.sub(rf"\bfor (?=(?:\d+|a|an) {UNIT})", "in ", body, flags=re.I)
        return new_request(body, default_task="" if kind == "reminder" else "your time is up")

    if re.match(r"remind me (?:what|who|how|where|why|when|which|of)\b", text, re.I):
        return None   # a question for the AI model, not a reminder

    m = re.match(r"remind me\b(.*)", text, re.I)
    if m:
        return new_request(m.group(1))

    # "remind me" in the middle of a sentence must never reach the AI model,
    # because the model can't set reminders.
    m = re.search(r"\bremind me\b", text, re.I)
    if m:
        before, after = text[:m.start()].strip(" ,"), text[m.end():].strip()
        if re.match(r"(?:in|after|at|on|today|tonight|tomorrow|every)\b", before, re.I):
            return new_request(f"{before} {after}")
        if not re.match(r"(?:what|who|how|where|why|when|which|of)\b", after, re.I):
            return HELP
    if re.search(r"\b(?:set|add|create|make)\b.*\b(?:reminder|alarm|timer)\b", text, re.I):
        return HELP
    m = re.match(r"remember (to\b.*)", text, re.I)
    if m:
        return "To set a reminder, start with 'remind me' and include a time. I haven't saved that."
    m = re.match(r"schedule (?:a |an )?(.+)", text, re.I)
    if m:
        return new_request(m.group(1), default_task="scheduled event")
    return follow_up(text)


def due_reminders() -> list[dict]:
    now = datetime.now()
    result = []
    for rid, text, due, _ in listing():
        when = datetime.fromisoformat(due)
        if when <= now:
            late = now - when > timedelta(minutes=2)
            message = f"Boss, reminder: {text}."
            if late:
                message += f" This was due {say_time(when)}."
            result.append({"id": rid, "due": due, "message": message})
    return result


def mark_done(rid: int, due: str) -> None:
    """Remove a delivered reminder, or advance a repeating one."""
    rows = db("SELECT repeat FROM reminders WHERE id = ? AND due = ?", (rid, due))
    if not rows:
        return
    rep = rows[0][0]
    if not rep:
        db("DELETE FROM reminders WHERE id = ?", (rid,))
        return

    when = datetime.fromisoformat(due)
    now = datetime.now()

    if rep == "daily":
        while when <= now:
            when += timedelta(days=1)
    elif rep in DAYS:
        while when <= now:
            when += timedelta(days=7)
    elif rep == "weekday":
        while when <= now:
            when += timedelta(days=1)
            while when.weekday() > 4:
                when += timedelta(days=1)
    elif rep == "weekend":
        while when <= now:
            when += timedelta(days=1)
            while when.weekday() < 5:
                when += timedelta(days=1)
    else:
        m = re.fullmatch(r"(\d+)\s+(second|minute|hour|day)s?", rep, re.I)
        if not m:
            db("DELETE FROM reminders WHERE id = ?", (rid,))
            return
        delta = _span(int(m.group(1)), m.group(2))
        if not delta:
            db("DELETE FROM reminders WHERE id = ?", (rid,))
            return
        while when <= now:
            when += delta

    db("UPDATE reminders SET due = ? WHERE id = ?", (when.isoformat(timespec="seconds"), rid))
