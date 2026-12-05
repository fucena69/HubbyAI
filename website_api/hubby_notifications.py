"""Reference code for the Hobbyist3D website: the notification feed Hubby reads.

This is a small FastAPI example. If your site uses another stack (Node, Supabase, Next.js...),
copy the same contract: see README.md. Needs: pip install fastapi uvicorn

Use it:
    from hubby_notifications import router, publish
    app.include_router(router)
    # when a customer sends a quote request or a message:
    publish("quotation", name="Juan", title="PLA bracket x3", summary="3 parts, 120 g each", amount=450,
            images=["/api/hubby/files/ref1.jpg"], model_url="/api/hubby/files/bracket.stl")
    publish("message", name="Maria", summary="Can you print in carbon fiber?", contact="maria@example.com")

Set the secret on the Pi (a long random string) and give the same one to Hubby with: python h3dsite.py setup
    export HUBBY_TOKEN=...     (or put HUBBY_TOKEN in the container's environment)
"""
import hmac
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse

DB_FILE = Path(os.environ.get("HUBBY_FEED_DB", "hubby_feed.db"))
UPLOAD_DIR = Path(os.environ.get("HUBBY_UPLOAD_DIR", "uploads"))     # where the site saves customer files
router = APIRouter()


def _db(sql: str, args: tuple = ()):
    with closing(sqlite3.connect(DB_FILE)) as con, con:
        con.row_factory = sqlite3.Row
        return con.execute(sql, args).fetchall()


_db("""CREATE TABLE IF NOT EXISTS hubby_feed (
    id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, name TEXT, title TEXT, summary TEXT,
    contact TEXT, amount REAL, currency TEXT DEFAULT 'PHP', created_at TEXT NOT NULL,
    images TEXT DEFAULT '[]', model_url TEXT DEFAULT '', model_name TEXT DEFAULT '')""")


def publish(kind: str, name: str = "", title: str = "", summary: str = "", contact: str = "",
            amount: float | None = None, currency: str = "PHP", images: list[str] | None = None,
            model_url: str = "", model_name: str = "") -> None:
    """Call this when a new quotation or message arrives."""
    if kind not in ("quotation", "message"):
        raise ValueError("kind must be 'quotation' or 'message'")
    _db("INSERT INTO hubby_feed (type, name, title, summary, contact, amount, currency, created_at, "
        "images, model_url, model_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, name[:80], title[:200], summary[:1000], contact[:200], amount, currency,
         datetime.now(timezone.utc).isoformat(timespec="seconds"),
         json.dumps((images or [])[:6]), model_url[:500], model_name[:120]))


def _check(authorization: str | None) -> None:
    token = os.environ.get("HUBBY_TOKEN", "")
    given = (authorization or "").removeprefix("Bearer ").strip()
    if len(token) < 24 or not hmac.compare_digest(given, token):
        raise HTTPException(401, "Unauthorized")      # also refuses if no strong token is configured


@router.get("/api/hubby/notifications")
def notifications(after: int = 0, latest: int = 0, type: str | None = None, limit: int = 50,
                  authorization: str | None = Header(None)):
    """after=N: items newer than id N, oldest first (what Hubby polls).
    latest=N: the N newest items, newest first (what "check my website" reads)."""
    _check(authorization)
    where, args = "", []
    if type in ("quotation", "message"):
        where, args = " WHERE type = ?", [type]
    if latest > 0:
        rows = _db(f"SELECT * FROM hubby_feed{where} ORDER BY id DESC LIMIT ?", (*args, min(latest, 20)))
    else:
        clause = (where + " AND id > ?") if where else " WHERE id > ?"
        rows = _db(f"SELECT * FROM hubby_feed{clause} ORDER BY id ASC LIMIT ?", (*args, after, min(limit, 50)))
    items = []
    for row in rows:
        item = dict(row)
        item["images"] = json.loads(item.get("images") or "[]")
        items.append(item)
    return {"items": items}


@router.get("/api/hubby/files/{name}")
def files(name: str, authorization: str | None = Header(None)):
    """Example file route: customer pictures and STL files, readable only with Hubby's token."""
    _check(authorization)
    path = (UPLOAD_DIR / Path(name).name).resolve()
    if UPLOAD_DIR.resolve() not in path.parents or not path.is_file():
        raise HTTPException(404, "Not found")
    return FileResponse(path)
