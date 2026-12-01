"""Open YouTube and play/search commands."""

import os
import re
import urllib.parse
import webbrowser
import requests
from pathlib import Path

NAME = "Media"

EXAMPLES = [
    "play music",
    "play coldplay",
    "play believer by imagine dragons",
    "play lofi",
    "open youtube",
]

BASE = Path(__file__).resolve().parent.parent
APPS_FILE = BASE / "apps.json"


def _open_url(url: str) -> str:
    """Open a URL with the default browser."""
    try:
        os.startfile(url)
        return "ok"
    except Exception as exc:
        return f"error:{exc}"


def _ensure_app(name: str, url: str) -> None:
    try:
        from appstore import add_app, load_apps

        apps = load_apps()
        if name not in apps:
            add_app(name, url)

    except Exception:
        import json

        apps = {}

        if APPS_FILE.exists():
            try:
                apps = json.loads(APPS_FILE.read_text(encoding="utf-8"))
            except Exception:
                apps = {}

        if name not in apps:
            apps[name] = url
            APPS_FILE.write_text(
                json.dumps(apps, indent=2),
                encoding="utf-8",
            )


def play_first_youtube(query: str) -> bool:
    """
    Search YouTube and immediately open the first video result.
    """
    try:
        response = requests.get(
            "https://www.youtube.com/results?search_query="
            + urllib.parse.quote(query),
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/138.0 Safari/537.36"
                )
            },
            timeout=10,
        )

        match = re.search(r'"videoId":"([^"]+)"', response.text)

        if not match:
            return False

        video_id = match.group(1)

        webbrowser.open(
            f"https://www.youtube.com/watch?v={video_id}"
        )

        return True

    except Exception:
        return False


def handle(text: str) -> str | None:
    t = text.strip().rstrip(".!?").strip()

    # ------------------------------------
    # Play commands
    # ------------------------------------
    m = re.fullmatch(
        r"(?:play|listen(?: to)?|start)\s+(.+)",
        t,
        re.I,
    )

    if m:
        query = m.group(1).strip()

        # Remove "on youtube"
        query = re.sub(
            r"\s+on\s+youtube$",
            "",
            query,
            flags=re.I,
        ).strip()

        if query.lower() in (
            "music",
            "some music",
            "songs",
            "a song",
        ):
            query = "music"

        _ensure_app("youtube", "https://www.youtube.com/")

        if play_first_youtube(query):
            return f"Playing {query} on YouTube, Boss."

        return "I couldn't find that on YouTube."

    # ------------------------------------
    # Search on YouTube
    # ------------------------------------
    m = re.fullmatch(
        r"search(?: for)?\s+(.+?)\s+on\s+youtube",
        t,
        re.I,
    )

    if m:
        query = m.group(1).strip()

        url = (
            "https://www.youtube.com/results?search_query="
            + urllib.parse.quote(query)
        )

        _ensure_app("youtube", "https://www.youtube.com/")

        result = _open_url(url)

        if result == "ok":
            return f"Searching YouTube for {query}, Boss."

        return f"I couldn't open YouTube: {result[6:]}"

    # ------------------------------------
    # Open YouTube
    # ------------------------------------
    if re.fullmatch(
        r"(?:open|launch)(?:\s+the)?\s+youtube",
        t,
        re.I,
    ):
        url = "https://www.youtube.com/"

        _ensure_app("youtube", url)

        result = _open_url(url)

        if result == "ok":
            return "Opening YouTube, Boss."

        return f"I couldn't open YouTube: {result[6:]}"

    return None