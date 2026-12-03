"""Set alarms that ring on this PC, and stop or snooze them by voice."""
import os
import re

import alarms
import reminders as R
import schedparse as P

NAME = "Alarms"
EXAMPLES = ["set an alarm for 6 AM", "wake me up tomorrow at 5:30 AM", "what are my alarms",
            "cancel alarm number one", "stop the alarm", "snooze 5 minutes"]

if not os.environ.get("HUBBY_NO_RINGER"):
    alarms.start()          # the background clock that rings alarms

pending = P.Pending()
NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "eight": 8, "nine": 9, "ten": 10}
SET = re.compile(r"(?:(?:set|add|create|make)(?: me)?(?: up)?(?:\s+(?:an?|another|the|my|new))*"
                 r"\s+(?:\w+\s+)?alarm|wake me(?: up)?)\b(.*)", re.I)
STOP_WORDS = re.compile(r"(?:stop(?: it| the alarm| alarm| ringing)?|dismiss(?: it| the alarm)?|"
                        r"turn off(?: the)? alarm|that'?s enough|enough|i'?m up|i am up|i'?m awake)", re.I)


def repeat_text(repeat: str) -> str:
    if not repeat:
        return ""
    if repeat == "daily":
        return ", repeating daily"
    if repeat in R.DAYS:
        return f", repeating every {repeat.capitalize()}"
    return f", repeating every {repeat}"


def create(body: str) -> str:
    due, repeat, label, problem = P.resolve(body)
    if problem:
        kind, message = problem
        if kind in ("ampm", "time"):
            return pending.ask(kind, body, None, message)
        pending.clear()
        return message
    pending.clear()
    if repeat not in alarms.ALLOWED_REPEATS:
        return "I can repeat alarms daily, on weekdays, on weekends, or on one day of the week, Boss."
    alarms.add(label or "Alarm", due, repeat)
    named = f" called {label}" if label else ""
    return f"Alarm set{named} for {R.say_time(due)}{repeat_text(repeat)}."


def number_in(text: str):
    m = re.search(r"\b(\d+|" + "|".join(NUM_WORDS) + r")\b", text, re.I)
    if not m:
        return None
    value = m.group(1).lower()
    return int(value) if value.isdigit() else NUM_WORDS[value]


def cancel(request: str) -> str:
    rows = alarms.listing()
    if not rows:
        return "You have no alarms, Boss."
    if re.search(r"\b(?:all|every)\b", request, re.I):
        for row in rows:
            alarms.remove(row[0])
        return f"Cancelled all {len(rows)} alarms."
    number = number_in(request)
    if re.search(r"\b(?:last|latest|newest)\b", request, re.I):
        chosen = max(rows, key=lambda r: r[0])
    elif number is not None:
        if not 1 <= number <= len(rows):
            return "I don't have an alarm with that number. Ask what my alarms are first."
        chosen = rows[number - 1]
    elif len(rows) == 1:
        chosen = rows[0]
    else:
        return "Which alarm? Say cancel alarm number and its number."
    alarms.remove(chosen[0])
    return f"Cancelled the alarm for {R.say_time(__import__('datetime').datetime.fromisoformat(chosen[2]))}."


def handle(text: str) -> str | None:
    t = text.strip().rstrip(".!?").strip()

    if alarms.is_ringing():
        if STOP_WORDS.fullmatch(t):
            alarms.request_action("stop")
            return "Alarm stopped, Boss."
        m = re.fullmatch(r"snooze(?: for)?(?: (\d+|" + "|".join(NUM_WORDS) + r")(?: ?(?:minutes?|mins?))?)?", t, re.I)
        if m:
            minutes = number_in(m.group(1) or "") or alarms.DEFAULT_SNOOZE
            if not 1 <= minutes <= 120:
                return "I can snooze between 1 and 120 minutes."
            alarms.request_action("snooze", minutes)
            return f"Snoozed for {minutes} minutes."
    elif re.fullmatch(r"snooze(?: .*)?|stop the alarm|stop alarm", t, re.I):
        return "No alarm is ringing right now, Boss."

    m = SET.match(t)
    if m:
        pending.clear()
        return create(m.group(1))

    if re.fullmatch(r"(?:(?:what are|what's|whats|what is|list|show)(?: me)?(?: all)?(?: of)?"
                    r"(?: my| the)? alarms?|do i have any alarms?)", t, re.I):
        rows = alarms.listing()
        if not rows:
            return "You have no alarms, Boss."
        from datetime import datetime
        return "Here are your alarms. " + " ".join(
            f"{i}: {label}, {R.say_time(datetime.fromisoformat(due))}{repeat_text(rep)}."
            for i, (_, label, due, rep) in enumerate(rows, 1))

    m = re.match(r"(?:cancel|remove|clear|delete|turn off)\b(.*\balarms?\b.*)", t, re.I)
    if m:
        return cancel(m.group(1))

    result = pending.follow_up(t)
    if result is None:
        return None
    if result[0] == "reply":
        return result[1]
    return create(result[1])
