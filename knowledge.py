"""Hubby's own knowledge base (RAG): files you put in the 'knowledge' folder.

Hubby looks here first, and only goes online if his notes don't answer the question.

  knowledge/        drop .txt .md .csv .json .pdf .docx files here (subfolders are fine)
  knowledge.db      the search index (safe to delete; it rebuilds itself)

Search uses meaning (Ollama embedding model) plus keywords. For the meaning search run once:
    ollama pull nomic-embed-text
Without it Hubby still works, using keywords only.
"""
import hashlib
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).parent
KNOWLEDGE_DIR = BASE / "knowledge"
DB_FILE = BASE / "knowledge.db"
EMBED_MODEL = os.environ.get("HUBBY_EMBED_MODEL", "nomic-embed-text")
EXTENSIONS = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".pdf", ".docx"}
CHUNK_CHARS = 900
OVERLAP_CHARS = 150
MAX_FILE_BYTES = 20 * 1024 * 1024
MIN_SCORE = float(os.environ.get("HUBBY_RAG_MIN_SCORE", "0.55"))   # meaning match, 0 to 1
TOP_K = 4
NOTE_FILE = KNOWLEDGE_DIR / "notes_added_by_voice.md"

client = None                      # brain.py sets this to its Ollama client
_LOCK = threading.RLock()
_matrix = {"version": -1, "ids": [], "array": None}
_state = {"embed_ok": None, "last_error": ""}


def db(sql: str, args: tuple = ()) -> list[tuple]:
    with _LOCK, closing(sqlite3.connect(DB_FILE)) as con, con:
        return con.execute(sql, args).fetchall()


db("CREATE TABLE IF NOT EXISTS docs (path TEXT PRIMARY KEY, sig TEXT NOT NULL, chunks INTEGER NOT NULL, added TEXT NOT NULL)")
db("CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY, path TEXT NOT NULL, pos INTEGER NOT NULL, text TEXT NOT NULL, vec BLOB)")
db("CREATE INDEX IF NOT EXISTS chunks_path ON chunks (path)")
try:
    db("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, tokenize='porter unicode61')")
    HAS_FTS = True
except sqlite3.OperationalError:
    HAS_FTS = False


# ------------------------------------------------------------ reading files
def read_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise RuntimeError("PDF files need: pip install pypdf")
        return "\n\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages)
    if ext == ".docx":
        try:
            import docx
        except ImportError:
            raise RuntimeError("Word files need: pip install python-docx")
        document = docx.Document(str(path))
        parts = [p.text for p in document.paragraphs]
        for table in document.tables:
            parts += [" | ".join(cell.text for cell in row.cells) for row in table.rows]
        return "\n".join(parts)
    return path.read_text(encoding="utf-8", errors="replace")


def chunk_text(text: str) -> list[str]:
    """Split into pieces of about 900 characters, on paragraph or sentence edges, with a little overlap."""
    text = re.sub(r"[ \t]+", " ", text.replace("\r", ""))
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[str] = []
    for p in paragraphs:
        while len(p) > CHUNK_CHARS * 1.5:                       # one huge paragraph: cut at a sentence
            cut = max(p.rfind(". ", 0, CHUNK_CHARS), p.rfind("\n", 0, CHUNK_CHARS))
            cut = cut + 1 if cut > CHUNK_CHARS // 3 else CHUNK_CHARS
            pieces.append(p[:cut].strip())
            p = p[cut:].strip()
        pieces.append(p)
    chunks, current = [], ""
    for piece in pieces:
        if current and len(current) + len(piece) + 2 > CHUNK_CHARS:
            chunks.append(current)
            current = current[-OVERLAP_CHARS:].split(" ", 1)[-1] + "\n\n" + piece
        else:
            current = f"{current}\n\n{piece}" if current else piece
    if current.strip():
        chunks.append(current)
    return [c.strip() for c in chunks if len(c.strip()) >= 20]


# ------------------------------------------------------------ embeddings
def embed(texts: list[str], query: bool = False) -> list[list[float]] | None:
    """Vectors from the local Ollama embedding model, or None if it isn't installed."""
    if client is None or _state["embed_ok"] is False and time.time() < _state.get("retry", 0):
        return None
    prefix = "search_query: " if query else "search_document: "
    try:
        out = client.embed(model=EMBED_MODEL, input=[prefix + t for t in texts])
        vectors = out["embeddings"] if isinstance(out, dict) else out.embeddings
        _state.update(embed_ok=True, last_error="")
        return [list(v) for v in vectors]
    except Exception as exc:
        _state.update(embed_ok=False, last_error=str(exc)[:200], retry=time.time() + 120)
        return None


def _pack(vector: list[float]) -> bytes:
    import numpy as np
    arr = np.asarray(vector, dtype="float32")
    norm = float(np.linalg.norm(arr)) or 1.0
    return (arr / norm).tobytes()


# ------------------------------------------------------------ indexing
def _files() -> dict[str, tuple[Path, str]]:
    found = {}
    if KNOWLEDGE_DIR.is_dir():
        for path in KNOWLEDGE_DIR.rglob("*"):
            if path.suffix.lower() in EXTENSIONS and path.is_file() and not path.name.startswith(("~", ".")):
                try:
                    info = path.stat()
                except OSError:
                    continue
                if info.st_size <= MAX_FILE_BYTES:
                    found[str(path.relative_to(KNOWLEDGE_DIR))] = (path, f"{info.st_size}:{int(info.st_mtime)}")
    return found


def _remove(rel: str) -> None:
    ids = [r[0] for r in db("SELECT id FROM chunks WHERE path = ?", (rel,))]
    if HAS_FTS:
        for chunk_id in ids:
            db("DELETE FROM chunks_fts WHERE rowid = ?", (chunk_id,))
    db("DELETE FROM chunks WHERE path = ?", (rel,))
    db("DELETE FROM docs WHERE path = ?", (rel,))


def _index(rel: str, path: Path, sig: str) -> str | None:
    """Index one file. Returns an error message, or None."""
    try:
        chunks = chunk_text(read_text(path))
    except Exception as exc:
        return f"{rel}: {exc}"
    _remove(rel)
    vectors: list = []
    for start in range(0, len(chunks), 16):
        batch = embed([f"{Path(rel).stem}\n{c}" for c in chunks[start:start + 16]])
        vectors += batch if batch else [None] * len(chunks[start:start + 16])
    with _LOCK, closing(sqlite3.connect(DB_FILE)) as con, con:
        for pos, (text, vec) in enumerate(zip(chunks, vectors)):
            cur = con.execute("INSERT INTO chunks (path, pos, text, vec) VALUES (?, ?, ?, ?)",
                              (rel, pos, text, _pack(vec) if vec else None))
            if HAS_FTS:
                con.execute("INSERT INTO chunks_fts (rowid, text) VALUES (?, ?)", (cur.lastrowid, f"{Path(rel).stem} {text}"))
        con.execute("INSERT OR REPLACE INTO docs (path, sig, chunks, added) VALUES (?, ?, ?, ?)",
                    (rel, sig, len(chunks), datetime.now().isoformat(timespec="seconds")))
    _matrix["version"] = -1
    return None


def _fill_missing_vectors() -> None:
    """Chunks saved while the embedding model was missing get their vectors later."""
    rows = db("SELECT id, path, text FROM chunks WHERE vec IS NULL LIMIT 64")
    while rows:
        batch = embed([f"{Path(p).stem}\n{t}" for _, p, t in rows])
        if not batch:
            return
        for (chunk_id, _, _), vec in zip(rows, batch):
            db("UPDATE chunks SET vec = ? WHERE id = ?", (_pack(vec), chunk_id))
        _matrix["version"] = -1
        rows = db("SELECT id, path, text FROM chunks WHERE vec IS NULL LIMIT 64")


def sync() -> dict:
    """Bring the index up to date with the folder. Returns counts and any problems."""
    KNOWLEDGE_DIR.mkdir(exist_ok=True)
    present = _files()
    known = {p: s for p, s in db("SELECT path, sig FROM docs")}
    added = removed = 0
    problems: list[str] = []
    for rel in set(known) - set(present):
        _remove(rel)
        removed += 1
    for rel, (path, sig) in present.items():
        if known.get(rel) != sig:
            error = _index(rel, path, sig)
            if error:
                problems.append(error)
            else:
                added += 1
    if db("SELECT 1 FROM chunks WHERE vec IS NULL LIMIT 1"):
        _fill_missing_vectors()
    return {"added": added, "removed": removed, "problems": problems}


def watch(every: int = 30) -> None:
    """Background thread: keeps the index in step with the folder."""
    time.sleep(5)
    last = None
    while True:
        try:
            snapshot = sorted((rel, sig) for rel, (_, sig) in _files().items())
            if snapshot != last or (db("SELECT 1 FROM chunks WHERE vec IS NULL LIMIT 1") and _state["embed_ok"] is not False):
                sync()
                last = snapshot
        except Exception as exc:
            print("Knowledge sync failed:", exc)
        time.sleep(every)


def status() -> dict:
    docs = db("SELECT COUNT(*) FROM docs")[0][0]
    chunks = db("SELECT COUNT(*) FROM chunks")[0][0]
    return {"documents": docs, "chunks": chunks, "folder": str(KNOWLEDGE_DIR),
            "meaning_search": bool(_state["embed_ok"]), "embed_model": EMBED_MODEL, "error": _state["last_error"]}


# ------------------------------------------------------------ searching
def _load_matrix():
    import numpy as np
    version = db("SELECT COUNT(*) || ':' || COALESCE(MAX(id), 0) FROM chunks WHERE vec IS NOT NULL")[0][0]
    if _matrix["version"] != version:
        rows = db("SELECT id, vec FROM chunks WHERE vec IS NOT NULL")
        _matrix["ids"] = [r[0] for r in rows]
        _matrix["array"] = np.vstack([np.frombuffer(r[1], dtype="float32") for r in rows]) if rows else None
        _matrix["version"] = version
    return _matrix


STOP = set("the a an of to in on at for and or is are was were be do does did what who when where why how which "
           "tell me about my your you i it this that these those can could would should please explain give "
           "say know any there their with from have has had hubby boss notes note".split())


def terms(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in STOP]


def search(query: str, k: int = TOP_K) -> list[dict]:
    """Best matching chunks: [{'path', 'text', 'score'}]. Empty if nothing is a good match."""
    if not db("SELECT 1 FROM chunks LIMIT 1"):
        return []
    scores: dict[int, float] = {}
    keys = terms(query)

    qvec = embed([query], query=True)
    if qvec:
        m = _load_matrix()
        if m["array"] is not None:
            import numpy as np
            q = np.asarray(qvec[0], dtype="float32")
            q /= float(np.linalg.norm(q)) or 1.0
            sims = m["array"] @ q
            for index in np.argsort(-sims)[:k * 3]:
                if sims[index] >= MIN_SCORE:
                    scores[m["ids"][int(index)]] = float(sims[index])

    if keys and HAS_FTS:                       # keyword search: needs most of the important words
        match = " OR ".join(f'"{w}"' for w in keys)
        try:
            rows = db("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?", (match, k * 3))
        except sqlite3.OperationalError:
            rows = []
        for (chunk_id,) in rows:
            text = db("SELECT text FROM chunks WHERE id = ?", (chunk_id,))[0][0].lower()
            hit = sum(1 for w in keys if w in text)
            need = 1 if len(keys) == 1 else max(2, (len(keys) + 1) // 2)
            if hit >= need:
                scores[chunk_id] = max(scores.get(chunk_id, 0), 0.5 + 0.1 * hit / len(keys))
    elif keys:                                 # no FTS5: plain scan
        for chunk_id, text in db("SELECT id, text FROM chunks"):
            hit = sum(1 for w in keys if w in text.lower())
            if hit >= max(1, (len(keys) + 1) // 2):
                scores[chunk_id] = 0.5 + 0.1 * hit / len(keys)

    results = []
    for chunk_id, score in sorted(scores.items(), key=lambda kv: -kv[1])[:k]:
        row = db("SELECT path, text FROM chunks WHERE id = ?", (chunk_id,))
        if row:
            results.append({"path": row[0][0], "text": row[0][1], "score": round(score, 3)})
    return results


def notes_for_prompt(hits: list[dict]) -> str:
    return "\n\n".join(f"[{Path(h['path']).name}]\n{h['text']}" for h in hits)


# ------------------------------------------------------------ voice commands
def add_note(text: str) -> str:
    KNOWLEDGE_DIR.mkdir(exist_ok=True)
    with NOTE_FILE.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M}\n{text.strip()}\n\n")
    sync()
    return "Added to my knowledge notes, Boss."


def command(message: str) -> str | None:
    text = message.strip().rstrip(".!?").strip()
    text = re.sub(r"^(?:please|hubby|hey|okay|ok|can you|could you)\b[,\s]*", "", text, flags=re.I)
    m = re.fullmatch(r"(?:add|save|put|store)(?: this| that)?(?: to| into| in)(?: my| your| the)? "
                     r"(?:knowledge(?: base)?|notes|library|documents)[:,]?\s*(.+)", text, re.I)
    if m:
        return add_note(m.group(1))
    if re.fullmatch(r"(?:update|refresh|rescan|reindex|re-index|reload|sync)(?: my| your| the)? "
                    r"(?:knowledge(?: base)?|notes|library|documents|files)(?: folder)?", text, re.I):
        result = sync()
        info = status()
        reply = (f"Done. I have {info['documents']} documents now. {result['added']} new or changed, "
                 f"{result['removed']} removed.")
        if result["problems"]:
            reply += " I couldn't read: " + "; ".join(result["problems"][:2]) + "."
        if not info["meaning_search"]:
            reply += f" Meaning search is off. Run ollama pull {EMBED_MODEL} to turn it on."
        return reply
    if re.fullmatch(r"(?:what(?:'s| is| do you have) (?:in|inside)(?: your| my| the)? (?:knowledge(?: base)?|library|notes)|"
                    r"(?:list|show)(?: me)?(?: all)?(?: of)?(?: my| your| the)? (?:knowledge(?: base)?|documents|notes|library)|"
                    r"what documents do you have|how many documents do you have)", text, re.I):
        rows = db("SELECT path FROM docs ORDER BY path")
        if not rows:
            return (f"My knowledge base is empty. Put files in the knowledge folder next to my program, "
                    "then say update my knowledge.")
        names = ", ".join(Path(p).stem for (p,) in rows[:8])
        more = f", and {len(rows) - 8} more" if len(rows) > 8 else ""
        return f"I have {len(rows)} documents: {names}{more}."
    return None


def ask_notes_only(query: str, llm_chat) -> str:
    """For 'search my notes for X': answer only from the notes."""
    hits = search(query)
    if not hits:
        return f"I found nothing in my notes about {' '.join(terms(query)) or query}, Boss."
    return llm_chat(hits) or "I found notes, but couldn't summarize them."
