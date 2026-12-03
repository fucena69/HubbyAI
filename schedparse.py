"""Shared time parsing for alarms and calendar events. Reuses the reminder parser."""
import re
import time
from datetime import datetime

import reminders as R

PENDING_SECONDS = 120
NEVER_MIND = re.compile(r"(?:never ?mind|cancel(?: it| that)?|forget it|no thanks?)", re.I)
# Anything starting like this is a new request, so an unfinished question is dropped.
OTHER = re.compile(r"(?:remember|forget|delete|remove|open|launch|type|play|what|who|how|why|when|where|"
                   r"which|list|show|quote|draft|stop|remind|read|check|search|google|snooze|set|add|"
                   r"schedule|create|make|book|put)\b", re.I)


def clean_task(task: str) -> str:
    task = " ".join(task.split()).strip(" ,.")
    task = re.sub(r"^(?:(?:to|that|about|for|and|called|named|titled|please|an?|the)\b[\s,]*)+", "",
                  task, flags=re.I)
    task = re.sub(r"(?:[\s,]+(?:to|on|at|for|and|please|in|called|named))+$", "", task, flags=re.I)
    return task.strip(" ,.")


def resolve(body: str, now: datetime | None = None):
    """Return (due, repeat, task, problem). problem is None or (kind, message):
    kind 'ampm' or 'time' means ask a short question; 'final' means give up."""
    now = now or datetime.now()
    try:
        due, repeat, task, error = R.parse_when(R.normalize(body), now)
    except OverflowError:
        return None, "", "", ("final", "That's too far ahead, so I didn't set it.")
    if error:
        if error.startswith("Please say AM or PM"):
            return None, "", "", ("ampm", "AM or PM, Boss?")
        if error == R.HELP:
            return None, "", "", ("time", "What time, Boss?")
        return None, "", "", ("final", error)
    return due, repeat, clean_task(task), None


class Pending:
    """One unfinished request waiting for a short answer."""

    def __init__(self):
        self.state = None

    def ask(self, need: str, body: str, extra, question: str) -> str:
        self.state = {"need": need, "body": body, "extra": extra, "question": question,
                      "misses": 0, "expires": time.monotonic() + PENDING_SECONDS}
        return question

    def clear(self):
        self.state = None

    def follow_up(self, text: str):
        """Returns None (not for us), ("reply", message), or ("retry", new_body, extra)."""
        s = self.state
        if s is None:
            return None
        if time.monotonic() > s["expires"]:
            self.state = None
            return None
        if NEVER_MIND.fullmatch(text.strip(" .!?")):
            self.state = None
            return ("reply", "Okay Boss, I didn't set that.")
        answer = R.normalize(text)
        word = answer.lower().strip()
        if re.fullmatch(R.WORD_RE, word):
            answer = str(R.WORDS[word])
        if s["need"] == "ampm":
            m = re.fullmatch(r"(?:in the |at |it'?s |its )?(am|pm|morning|afternoon|evening|night)(?: please)?",
                             answer, re.I)
            if m:
                half = "am" if m.group(1).lower() in ("am", "morning") else "pm"
                return ("retry", f"{s['body']} {half}", s["extra"])
        else:
            if re.fullmatch(r"\d{1,2}(?:[:. ]?\d{2})?(?:\s*(?:am|pm))?", answer, re.I):
                return ("retry", f"{s['body']} at {answer}", s["extra"])
            if re.search(r"\b(?:in|after|at|today|tonight|tomorrow|am|pm|noon|midnight|"
                         r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", answer, re.I):
                return ("retry", f"{s['body']} {answer}", s["extra"])
        if OTHER.match(text.strip()):
            self.state = None
            return None
        s["misses"] += 1
        if s["misses"] >= 3:
            self.state = None
            return ("reply", "I still didn't get it, so I didn't set it.")
        return ("reply", f"Sorry, I didn't catch that. {s['question']} You can also say never mind.")
