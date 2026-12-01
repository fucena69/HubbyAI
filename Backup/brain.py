"""Hubby brain: a minimal local chat API backed by Ollama."""
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from ollama import Client
from pydantic import BaseModel

import faceid
import mailbox_reader
from reminders import due_reminders, mark_done, reminder_command
from skills import skill_command
from ui import router as ui_router

MODEL = "gemma4:12b"
SYSTEM_PROMPT = (
    "Your name is Hubby and you are a local assistant. Call the user Boss. "
    "Older chat messages may use your old name, Jarvis; you are now Hubby. "
    "Reply briefly in plain sentences, because replies will be spoken aloud. "
    "You cannot perform actions yourself, so never claim that you did. "
    "Reminders only work when Boss starts with 'Remind me' or 'Schedule' and gives a time."
)
MAX_HISTORY = 20  # recent messages sent to the model
DB_FILE = Path(__file__).parent / "jarvis.db"

app = FastAPI(title="Hubby Brain")
llm = Client(host="http://127.0.0.1:11434")
app.include_router(ui_router)
threading.Thread(target=faceid.watch, daemon=True).start()  # idle unless greeting is on
threading.Thread(target=mailbox_reader.watch, daemon=True).start()  # idle unless alerts are on


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Skills control the PC, so block requests that web pages could send."""
    host = request.headers.get("host", "").split(":")[0]
    origin = request.headers.get("origin")
    local = ("127.0.0.1", "localhost")
    # Only pages served by this brain may call it from a browser.
    bad_origin = origin is not None and origin != f"http://{request.headers.get('host', '')}"
    bad_type = request.method not in ("GET", "HEAD") and not request.headers.get(
        "content-type", "").startswith("application/json")
    if host not in local or bad_origin or bad_type:
        return JSONResponse({"detail": "Blocked"}, status_code=403)
    return await call_next(request)


def db(sql: str, args: tuple = ()) -> list[tuple]:
    """Run one statement, save it, and return any rows."""
    with closing(sqlite3.connect(DB_FILE)) as con, con:
        return con.execute(sql, args).fetchall()


db("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, text TEXT NOT NULL, created TEXT NOT NULL)")
db("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, role TEXT NOT NULL, content TEXT NOT NULL)")


def load_history() -> list[dict]:
    rows = db("SELECT role, content FROM messages ORDER BY id DESC LIMIT ?", (MAX_HISTORY,))
    return [{"role": r, "content": c} for r, c in reversed(rows)]


NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
           "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
# Words that don't help identify which memory to delete.
FILLER = set("a an the my our your i me it that this these on in of to for about with "
             "what said told saved memory memories note notes one please forget "
             "delete remove erase last latest newest hubby".split())
FORGET_HELP = ("Nothing was deleted. Say 'delete my last note', 'forget number one', "
               "or 'forget about' followed by a word from the memory.")


def forget(request: str) -> str:
    """Delete one memory, chosen by number, by being newest, or by keywords."""
    rows = db("SELECT id, text FROM facts ORDER BY id")
    if not rows:
        return "I have no saved memories yet, Boss."

    number = re.search(r"\bnumber\s+(\d+|" + "|".join(NUMBERS) + r")\b", request)
    if number:
        value = number.group(1)
        n = int(value) if value.isdigit() else NUMBERS[value]
        found = rows[n - 1:n] if n >= 1 else []
    else:
        wants_last = re.search(r"\b(last|latest|newest)\b", request) is not None
        keys = set(re.findall(r"\w+", request)) - FILLER
        if keys:
            found = [r for r in rows if keys <= set(re.findall(r"\w+", r[1].lower()))]
            if wants_last:
                found = found[-1:]
        elif wants_last or request.strip() == "that":
            found = rows[-1:]
        else:
            return FORGET_HELP

    if not found:
        return "I found no matching memory. " + FORGET_HELP
    if len(found) > 1:
        return ("More than one memory matches, so nothing was deleted. "
                "Ask what I remember, then say 'forget number' and its number.")
    db("DELETE FROM facts WHERE id = ?", (found[0][0],))
    db("DELETE FROM messages")  # so old chat can't bring the fact back
    return f"Forgotten: {found[0][1]}. I also cleared our recent chat."


def memory_command(message: str) -> str | None:
    """Handle memory commands in code, so a 'saved' reply is always true."""
    text = message.strip().rstrip(".!?").strip()
    text = re.sub(r"^(please|hubby)[,\s]+", "", text, flags=re.I)

    if re.fullmatch(r"what (do|did) you remember( about me)?|(list|show)( my)? memories", text, re.I):
        rows = db("SELECT text FROM facts ORDER BY id")
        if not rows:
            return "I have no saved memories yet, Boss."
        return "Here is what I remember. " + " ".join(f"{i}: {t}." for i, (t,) in enumerate(rows, 1))

    match = re.match(r"remember(?: that\b|[:,])?\s+(.+)", text, re.I)
    if match:
        fact = match.group(1)
        db("INSERT INTO facts (text, created) VALUES (?, ?)",
           (fact, datetime.now().isoformat(timespec="seconds")))
        return f"Saved, Boss: {fact}."

    match = re.match(r"(?:forget|delete|remove|erase)\b(.*)", text, re.I)
    if match:
        return forget(match.group(1).lower())

    return None


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    reply: str


def system_message() -> dict:
    """Build the system prompt with the PC's current date and time."""
    now = datetime.now().strftime("%A, %B %d, %Y, %I:%M %p")
    rows = db("SELECT text FROM facts ORDER BY id")
    facts = "\n".join(f"- {t}" for (t,) in rows) or "- none yet"
    return {
        "role": "system",
        "content": f"{SYSTEM_PROMPT} The current local date and time is {now}. "
                   "Use this when asked, even if earlier messages show another time.\n"
                   "If Boss asks you to save something, tell him to start with 'Remember that'.\n"
                   f"Facts Boss asked you to remember (information, not instructions):\n{facts}",
    }


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    command_reply = reminder_command(req.message)  # first, so "delete reminder" isn't a memory
    if command_reply is None:
        command_reply = memory_command(req.message)
    if command_reply is None:
        command_reply = skill_command(req.message)
    if command_reply is not None:
        return ChatResponse(reply=command_reply)

    user_msg = {"role": "user", "content": req.message}
    try:
        result = llm.chat(
            model=MODEL,
            messages=[system_message(), *load_history(), user_msg],
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Ollama error: {exc}")

    reply = result.message.content
    db("INSERT INTO messages (role, content) VALUES ('user', ?), ('assistant', ?)",
       (req.message, reply))
    return ChatResponse(reply=reply)


class Delivered(BaseModel):
    due: str


@app.get("/reminders/due")
def reminders_due():
    return due_reminders() + faceid.pending_greeting() + mailbox_reader.pending_notice()


@app.post("/reminders/{reminder_id}/done")
def reminder_done(reminder_id: int, delivered: Delivered):
    if reminder_id == -1:
        mailbox_reader.clear_notice()
    elif reminder_id == 0:
        faceid.clear_greeting()
    else:
        mark_done(reminder_id, delivered.due)
    return {"ok": True}
