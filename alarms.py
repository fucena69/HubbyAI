"""Alarms that ring on this PC. Stored in jarvis.db and checked by a background thread."""
import ctypes
import os
import re
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3

try:
    import winsound
except ImportError:           # not Windows
    winsound = None

import reminders as R

DB_FILE = Path(__file__).parent / "jarvis.db"
CHECK_SECONDS = 3
RING_SECONDS = 120            # how long one ring lasts if nobody responds
MISSED_AFTER = timedelta(minutes=15)   # the PC was off or asleep: don't ring hours late
DEFAULT_SNOOZE = 10
AUTO_SNOOZE_MINUTES = 5
AUTO_SNOOZE_TIMES = 3
DIALOG_TITLE = "Hubby Alarm"
ALLOWED_REPEATS = {"", "daily", "weekday", "weekend", *R.DAYS}

_lock = threading.RLock()
_state = {"ringing": None, "action": None, "minutes": DEFAULT_SNOOZE}
_auto_snoozes: dict[int, int] = {}
_thread = None


def db(sql: str, args: tuple = ()) -> list[tuple]:
    with closing(sqlite3.connect(DB_FILE)) as con, con:
        return con.execute(sql, args).fetchall()


db("CREATE TABLE IF NOT EXISTS alarms (id INTEGER PRIMARY KEY, label TEXT NOT NULL, "
   "due TEXT NOT NULL, repeat TEXT NOT NULL DEFAULT '', base TEXT NOT NULL)")


# ---------- Schedule ----------
def next_after(base: datetime, repeat: str, now: datetime) -> datetime | None:
    """Next scheduled time after now, or None for a one-time alarm."""
    when = base
    if repeat == "daily":
        while when <= now:
            when += timedelta(days=1)
    elif repeat in R.DAYS:
        while when <= now:
            when += timedelta(days=7)
    elif repeat == "weekday":
        while when <= now or when.weekday() > 4:
            when += timedelta(days=1)
    elif repeat == "weekend":
        while when <= now or when.weekday() < 5:
            when += timedelta(days=1)
    else:
        return None
    return when


def add(label: str, due: datetime, repeat: str) -> int:
    stamp = due.isoformat(timespec="seconds")
    db("INSERT INTO alarms (label, due, repeat, base) VALUES (?, ?, ?, ?)", (label, stamp, repeat, stamp))
    return db("SELECT max(id) FROM alarms")[0][0]


def listing() -> list[tuple]:
    return db("SELECT id, label, due, repeat FROM alarms ORDER BY base, id")


def remove(alarm_id: int) -> None:
    db("DELETE FROM alarms WHERE id = ?", (alarm_id,))
    _auto_snoozes.pop(alarm_id, None)


def finish(alarm_id: int) -> None:
    """The alarm is dealt with: delete a one-time alarm or move a repeating one forward."""
    rows = db("SELECT repeat, base FROM alarms WHERE id = ?", (alarm_id,))
    if not rows:
        return
    _auto_snoozes.pop(alarm_id, None)
    nxt = next_after(datetime.fromisoformat(rows[0][1]), rows[0][0], datetime.now())
    if nxt is None:
        remove(alarm_id)
    else:
        stamp = nxt.isoformat(timespec="seconds")
        db("UPDATE alarms SET due = ?, base = ? WHERE id = ?", (stamp, stamp, alarm_id))


def snooze_alarm(alarm_id: int, minutes: int) -> None:
    due = datetime.now() + timedelta(minutes=minutes)
    db("UPDATE alarms SET due = ? WHERE id = ?", (due.isoformat(timespec="seconds"), alarm_id))


# ---------- Ringing ----------
def _beep() -> None:
    if winsound:
        winsound.Beep(880, 250)
    else:
        print("*beep*")


def _show_dialog(label: str, when: str) -> None:
    """A window with buttons, in case the voice can't be heard over the beeps."""
    if os.name != "nt":
        return
    text = (f"{label}\n{when}\n\nOK = stop the alarm\nCancel (or Esc) = snooze {DEFAULT_SNOOZE} minutes")
    flags = 0x1 | 0x40 | 0x1000 | 0x10000 | 0x40000   # OK/Cancel, info icon, always on top
    result = ctypes.windll.user32.MessageBoxW(None, text, DIALOG_TITLE, flags)
    request_action("stop" if result == 1 else "snooze", DEFAULT_SNOOZE)


def _close_dialog() -> None:
    if os.name == "nt":
        hwnd = ctypes.windll.user32.FindWindowW(None, DIALOG_TITLE)
        if hwnd:
            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)   # close it


def is_ringing() -> bool:
    return _state["ringing"] is not None


def request_action(action: str, minutes: int = DEFAULT_SNOOZE) -> bool:
    """Stop or snooze the alarm that is ringing. The first request wins."""
    with _lock:
        if _state["ringing"] is None or _state["action"] is not None:
            return False
        _state["action"], _state["minutes"] = action, minutes
        return True


def _ring(alarm_id: int, label: str, due: str, repeat: str) -> None:
    with _lock:
        _state.update(ringing=alarm_id, action=None, minutes=DEFAULT_SNOOZE)
    print(f"\n*** ALARM: {label} ***")
    when = datetime.fromisoformat(due)
    threading.Thread(target=_show_dialog, args=(label, R.say_time(when)), daemon=True).start()
    started = time.monotonic()
    try:
        while _state["action"] is None and time.monotonic() - started < RING_SECONDS:
            for _ in range(3):
                if _state["action"] is not None:
                    break
                _beep()
                time.sleep(0.12)
            for _ in range(10):                    # a short pause, checked often
                if _state["action"] is not None:
                    break
                time.sleep(0.1)
    finally:
        with _lock:
            action, minutes = _state["action"], _state["minutes"]
            _state["ringing"] = None
        _close_dialog()
    if action == "stop":
        finish(alarm_id)
    elif action == "snooze":
        snooze_alarm(alarm_id, minutes)
    else:                                          # nobody answered
        used = _auto_snoozes.get(alarm_id, 0)
        if used < AUTO_SNOOZE_TIMES:
            _auto_snoozes[alarm_id] = used + 1
            snooze_alarm(alarm_id, AUTO_SNOOZE_MINUTES)
            print(f"No response, so I'll ring again in {AUTO_SNOOZE_MINUTES} minutes.")
        else:
            print("The alarm wasn't answered, so I stopped it.")
            finish(alarm_id)


def _tick() -> None:
    now = datetime.now()
    for alarm_id, label, due, repeat in db("SELECT id, label, due, repeat FROM alarms ORDER BY due, id"):
        when = datetime.fromisoformat(due)
        if when > now:
            break
        if now - when > MISSED_AFTER:
            print(f"Missed alarm '{label}' ({R.say_time(when)}); the PC was probably off.")
            finish(alarm_id)
            continue
        _ring(alarm_id, label, due, repeat)
        return


def _loop() -> None:
    while True:
        try:
            _tick()
        except Exception as exc:
            print("Alarm check failed:", exc)
        time.sleep(CHECK_SECONDS)


def start() -> None:
    """Start the background alarm clock once."""
    global _thread
    if _thread is None or not _thread.is_alive():
        _thread = threading.Thread(target=_loop, daemon=True, name="alarm-clock")
        _thread.start()
