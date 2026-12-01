"""Simple Google search fallback (no API key required).

Uses DuckDuckGo HTML results as a lightweight, key-free way to look things up
when the local model does not know the answer.
"""
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser


class _ResultParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results = []
        self._in_result = False
        self._in_title = False
        self._in_snippet = False
        self._current = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        cls = attrs.get("class", "")
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._current = {"title": "", "url": attrs.get("href", ""), "snippet": ""}
        elif tag == "a" and "result__snippet" in cls:
            self._in_snippet = True
        elif "result__snippet" in cls:
            self._in_snippet = True

    def handle_endtag(self, tag):
        if tag == "a" and self._in_title:
            self._in_title = False
            if self._current.get("title"):
                self.results.append(self._current)
                self._current = {}
        if self._in_snippet and tag in ("a", "div"):
            self._in_snippet = False

    def handle_data(self, data):
        data = data.strip()
        if not data:
            return
        if self._in_title:
            self._current["title"] = (self._current.get("title", "") + " " + data).strip()
        elif self._in_snippet:
            self._current["snippet"] = (self._current.get("snippet", "") + " " + data).strip()


def search(query: str, limit: int = 3) -> str:
    """Return a short spoken-friendly summary of web results, or an error message."""
    query = " ".join(query.split())
    if not query or len(query) > 200:
        return "I need a clearer search query, Boss."
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Hubby/1.0"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return "I couldn't reach the internet right now, Boss."

    parser = _ResultParser()
    try:
        parser.feed(html)
    except Exception:
        return "I found something but couldn't read the results cleanly."

    items = parser.results[:limit]
    if not items:
        # Fallback: just open Google for the user
        return (f"I couldn't extract clean results. "
                f"You can search Google for: {query}")

    lines = []
    for i, item in enumerate(items, 1):
        title = re.sub(r"\s+", " ", item.get("title", ""))[:80]
        snippet = re.sub(r"\s+", " ", item.get("snippet", ""))[:120]
        lines.append(f"{i}. {title}. {snippet}")
    return "Here's what I found. " + " ".join(lines)
