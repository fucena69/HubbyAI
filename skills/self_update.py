"""Let Boss teach Hubby new abilities in a controlled way.

Safe operations only:
  - Add apps/websites to apps.json (open YouTube, etc.)
  - Enable known capability patches (interval reminders, weekly, …)
  - Record a request Hubby cannot apply automatically (for later)

Never runs model-generated Python. Never touches files outside the project.
"""
import json
import re
from datetime import datetime
from pathlib import Path

NAME = "Self update"
EXAMPLES = [
    "update your brain to set reminders every 10 minutes",
    "learn how to open YouTube",
    "add chrome youtube to your apps",
    "what can you learn",
]

BASE = Path(__file__).resolve().parent.parent  # project root (Hubby folder)
APPS_FILE = BASE / "apps.json"
CAPABILITIES_FILE = BASE / "capabilities.json"
PENDING_FILE = BASE / "pending_updates.json"
REMINDERS_FILE = BASE / "reminders.py"

# ---------- Known capability patches (code we already trust) ----------
# Each patch is applied only once and recorded in capabilities.json.

KNOWN = {
    "interval_reminders": {
        "keywords": [
            r"every\s+\d+\s*(?:min|minute|hour|sec|second)",
            r"reminders?\s+every",
            r"interval\s+reminders?",
            r"repeating\s+every",
            r"every\s+10\s*min",
        ],
        "title": "Interval reminders (every N minutes/hours)",
        "description": "Allows 'remind me every 10 minutes to stretch' and similar.",
        "apply": "interval_reminders",
    },
    "weekly_reminders": {
        "keywords": [
            r"every\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)",
            r"every\s+weekday",
            r"every\s+weekend",
            r"weekly\s+reminders?",
        ],
        "title": "Weekly / weekday reminders",
        "description": "Allows 'remind me every Monday at 9am' and 'every weekday'.",
        "apply": "weekly_reminders",
    },
}


def _load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def _save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _caps() -> dict:
    return _load_json(CAPABILITIES_FILE, {"enabled": [], "history": []})


def _mark_enabled(key: str, note: str) -> None:
    data = _caps()
    if key not in data["enabled"]:
        data["enabled"].append(key)
    data["history"].append({
        "key": key,
        "note": note,
        "at": datetime.now().isoformat(timespec="seconds"),
    })
    data["history"] = data["history"][-50:]
    _save_json(CAPABILITIES_FILE, data)


def _queue_pending(request: str, reason: str) -> None:
    data = _load_json(PENDING_FILE, {"items": []})
    data["items"].append({
        "request": request,
        "reason": reason,
        "at": datetime.now().isoformat(timespec="seconds"),
    })
    data["items"] = data["items"][-30:]
    _save_json(PENDING_FILE, data)


# ---------- App learning (YouTube, websites, trusted .exe) ----------
def _learn_app(text: str) -> str | None:
    """Parse 'open/learn YouTube', 'play music on youtube', etc."""
    # Explicit URL + name
    m = re.search(
        r"(?:add|learn|save|update).{0,40}?\b(?:app|site|website)?\s*"
        r"[\"']?([a-z0-9][a-z0-9 ]{0,28})[\"']?\s*"
        r"(?:as|to|=|:)?\s*(https://\S+|\w:\\[^\s]+\.exe)",
        text, re.I,
    )
    if m:
        return _add_app(m.group(1).strip(), m.group(2).strip())

    # "play music on youtube" / "learn to play music on youtube" → YouTube Music
    if re.search(r"\b(?:play|listen(?: to)?|open)\b.*\bmusic\b.*\byoutube\b|\byoutube\b.*\bmusic\b", text, re.I):
        return _add_app("youtube music", "https://music.youtube.com/")

    # "play <something> on youtube" as a learn request → save search-style helper name
    m = re.search(r"\bplay\s+(.+?)\s+on\s+youtube\b", text, re.I)
    if m and re.search(r"\b(?:learn|teach|update|add)\b", text, re.I):
        # Just ensure youtube exists; actual play is handled by the media skill
        _add_app("youtube", "https://www.youtube.com/")
        return (
            "I can play searches on YouTube, Boss. "
            "Say 'play music on youtube' for YouTube Music, "
            "or 'play coldplay on youtube' to search. "
            "You can also say 'open youtube'."
        )

    # "learn how to open youtube" / "update brain to open youtube"
    m = re.search(
        r"(?:open|launch|learn|add|update|teach).{0,60}?\b(youtube|gmail|facebook|instagram|"
        r"twitter|x\.com|reddit|github|shopee|lazada|tiktok)\b",
        text, re.I,
    )
    if m:
        site = m.group(1).lower().replace("x.com", "twitter")
        urls = {
            "youtube": "https://www.youtube.com/",
            "gmail": "https://mail.google.com/",
            "facebook": "https://www.facebook.com/",
            "instagram": "https://www.instagram.com/",
            "twitter": "https://twitter.com/",
            "reddit": "https://www.reddit.com/",
            "github": "https://github.com/",
            "shopee": "https://shopee.ph/",
            "lazada": "https://www.lazada.com.ph/",
            "tiktok": "https://www.tiktok.com/",
        }
        url = urls.get(site)
        if url:
            return _add_app(site, url)

    # "open <name> at https://..."
    m = re.search(r"\b(?:open|add|learn)\s+([a-z0-9][a-z0-9 ]{1,28}?)\s+(?:at|url)\s+(https://\S+)", text, re.I)
    if m:
        return _add_app(m.group(1).strip(), m.group(2).strip())

    return None


def _find_chrome() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        str(Path.home() / "AppData/Local/Google/Chrome/Application/chrome.exe"),
    ]
    for p in candidates:
        if Path(p).is_file():
            return p
    return None


def _add_app(name: str, target: str) -> str:
    name = " ".join(name.lower().split())
    try:
        from appstore import add_app, load_apps
        apps = load_apps()
        if apps.get(name) == target:
            return (
                f"I already know {name}, Boss. Say 'open {name}' to open it. "
                f"For music, say 'play music on youtube' or 'open youtube music'."
            )
        add_app(name, target)
        apps = load_apps()
        how = f"Say 'open {name}'"
        if "music" in name or "youtube" in name:
            how += ", or 'play music on youtube'"
        return f"Learned, Boss. {how}."
    except ValueError as exc:
        return f"I couldn't save that app: {exc}"
    except Exception:
        apps = _load_json(APPS_FILE, {})
        if apps.get(name) == target:
            return f"I already know {name}, Boss. Say 'open {name}'."
        apps[name] = target
        _save_json(APPS_FILE, apps)
        return f"Learned, Boss. Say 'open {name}'."


# ---------- Capability patches ----------
def _match_known(text: str) -> str | None:
    for key, meta in KNOWN.items():
        for pat in meta["keywords"]:
            if re.search(pat, text, re.I):
                return key
    return None


def _apply_interval_reminders() -> str:
    """Enable interval repeats in reminders.py if the old reject is still present."""
    if not REMINDERS_FILE.exists():
        _mark_enabled("interval_reminders", "file missing — flagged only")
        return ("I noted interval reminders as enabled, but I couldn't find reminders.py "
                "to patch. Place the improved reminders file in the project folder.")

    src = REMINDERS_FILE.read_text(encoding="utf-8")
    if "repeating every" in src and "every (?:(\\d+|a|an)\\s+)?(seconds?|minutes?|hours?)" in src:
        _mark_enabled("interval_reminders", "already present")
        return "I already know interval reminders, Boss. Try: remind me every 10 minutes to stretch."

    # If still the old hard reject, we don't surgically rewrite the whole parser here
    # (too risky). We mark the capability and tell Boss to drop in the improved file.
    if "I can only repeat reminders daily for now" in src:
        _mark_enabled("interval_reminders", "needs improved reminders.py")
        return (
            "I understand you want reminders every N minutes. "
            "My current reminders.py still blocks that. "
            "Replace reminders.py with the improved version that supports "
            "'every 10 minutes', then say the reminder again. "
            "I logged this capability so I remember you want it."
        )

    _mark_enabled("interval_reminders", "marked")
    return ("Interval reminders are marked as a capability you want. "
            "If a reminder every 10 minutes still fails, update reminders.py to the version with interval support.")


def _apply_weekly_reminders() -> str:
    _mark_enabled("weekly_reminders", "marked")
    return (
        "Weekly and weekday reminders are noted. "
        "Use an improved reminders.py that supports 'every Monday' / 'every weekday', "
        "or ask me again after that file is in place."
    )


APPLY = {
    "interval_reminders": _apply_interval_reminders,
    "weekly_reminders": _apply_weekly_reminders,
}


def _list_learning() -> str:
    data = _caps()
    enabled = data.get("enabled") or []
    known = ", ".join(KNOWN[k]["title"] for k in KNOWN)
    have = ", ".join(enabled) if enabled else "none yet"
    pending = _load_json(PENDING_FILE, {"items": []}).get("items") or []
    pend = f" {len(pending)} pending idea(s) saved." if pending else ""
    return (
        f"I can learn: apps and websites (say open YouTube), "
        f"and known upgrades ({known}). "
        f"Enabled so far: {have}.{pend}"
    )


def handle(text: str) -> str | None:
    raw = text.strip()

    if re.fullmatch(
        r"(?:what can you (?:learn|update|improve)|list (?:your )?(?:updates|capabilities|learning))",
        raw, re.I,
    ):
        return _list_learning()

    # Must look like a teaching / update request
    if not re.search(
        r"\b(?:update|upgrade|improve|learn|teach|add(?: to)?(?: your)?(?: brain| skills?| apps?)?|"
        r"make yourself|can you (?:learn|start)|enable)\b",
        raw, re.I,
    ):
        return None

    # 1) App / website learning
    app_reply = _learn_app(raw)
    if app_reply:
        return app_reply

    # 2) Known capability patches
    key = _match_known(raw)
    if key:
        if key in _caps().get("enabled", []) and key == "interval_reminders":
            # Still try apply in case file was fixed
            return APPLY[key]()
        return APPLY[key]()

    # 3) Generic "update your brain to …" → save for later, don't invent code
    m = re.search(
        r"(?:update|upgrade|improve|teach|learn).{0,40}?(?:brain|yourself|code|skills?).{0,20}?"
        r"(?:to |how to |that you can )?(.+)",
        raw, re.I,
    )
    wish = (m.group(1) if m else raw).strip(" .,!")
    _queue_pending(wish, "no automatic patch for this yet")
    return (
        f"I saved that idea, Boss: {wish}. "
        "I only auto-apply safe known upgrades and new apps. "
        "For deeper code changes, we add a tested patch first so I don't break myself."
    )
