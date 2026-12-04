"""Keeps every generated 3D model, so Hubby can show earlier ones again.

generated_models/current.json   the model shown on the dashboard
generated_models/history.json   every model made, oldest first

Models made before this file existed (STL files with no record) are found
automatically the first time the list is read.
"""
import json
import re
import struct
import threading
import uuid
from datetime import datetime
from pathlib import Path

MODELS_DIR = Path(__file__).parent / "generated_models"
CURRENT_FILE = MODELS_DIR / "current.json"
HISTORY_FILE = MODELS_DIR / "history.json"
SHAPES = {"cube", "box", "sphere", "cylinder", "cone", "pyramid", "wheel", "hammer", "hunyuan"}
FILE_RE = re.compile(r"[a-z]+_[\w.-]+\.stl")
_LOCK = threading.RLock()


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, data) -> None:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)


def _valid(model) -> bool:
    return (isinstance(model, dict) and model.get("shape") in SHAPES
            and bool(FILE_RE.fullmatch(str(model.get("filename", ""))))
            and (MODELS_DIR / model["filename"]).is_file())


def _stl_size(path: Path) -> list[float]:
    """Width, depth and height of a binary STL, or zeros if it can't be read."""
    try:
        data = path.read_bytes()
        count = struct.unpack_from("<I", data, 80)[0]
        if len(data) != 84 + count * 50 or count == 0:
            return [0.0, 0.0, 0.0]
        low, high = [1e30] * 3, [-1e30] * 3
        for row in struct.iter_unpack("<12fH", data[84:]):
            for vertex in (row[3:6], row[6:9], row[9:12]):
                for axis in range(3):
                    low[axis] = min(low[axis], vertex[axis])
                    high[axis] = max(high[axis], vertex[axis])
        return [round(high[i] - low[i], 3) for i in range(3)]
    except (OSError, struct.error):
        return [0.0, 0.0, 0.0]


def _legacy_entry(path: Path) -> dict:
    shape = path.name.split("_")[0]
    when = datetime.fromtimestamp(path.stat().st_mtime)
    size = _stl_size(path)
    if shape == "hunyuan":
        name = f"Hunyuan3D model ({when:%b} {when.day}, {when:%I:%M %p})".replace(" 0", " ")
    else:
        name = f"{shape.capitalize()} " + " x ".join(f"{v:g}" for v in size if v) + " mm"
    return {
        "id": f"{shape}-{uuid.uuid5(uuid.NAMESPACE_URL, path.name).hex}",
        "name": name, "shape": shape, "dimensions_mm": size,
        "filename": path.name, "created_at": when.isoformat(timespec="microseconds"),
    }


def _load() -> list[dict]:
    """The history list, after adding the current model and any older STL files."""
    with _LOCK:
        items = [m for m in (_read_json(HISTORY_FILE) or []) if isinstance(m, dict)]
        known = {m.get("filename") for m in items}
        changed = False
        current = _read_json(CURRENT_FILE)
        if _valid(current) and current["filename"] not in known:
            items.append({k: v for k, v in current.items() if k != "shown_at"})
            known.add(current["filename"])
            changed = True
        if MODELS_DIR.is_dir():
            for path in sorted(MODELS_DIR.glob("*.stl")):
                if path.name not in known and FILE_RE.fullmatch(path.name) and path.name.split("_")[0] in SHAPES:
                    items.append(_legacy_entry(path))
                    changed = True
        if changed:
            items.sort(key=lambda m: m.get("created_at", ""))
            _write_json(HISTORY_FILE, items)
        return items


def all_models() -> list[dict]:
    """Every model whose STL file still exists, newest first."""
    return [m for m in reversed(_load()) if _valid(m)]


def current() -> dict | None:
    model = _read_json(CURRENT_FILE)
    return model if _valid(model) else None


def get(model_id: str) -> dict | None:
    return next((m for m in all_models() if m.get("id") == model_id), None)


def record(model: dict) -> None:
    """Save a newly made model into the history and show it."""
    with _LOCK:
        # The STL is already on disk, so a scan may have listed it under a made-up name: replace that.
        items = [m for m in _load() if m.get("filename") != model.get("filename")]
        items.append(model)
        items.sort(key=lambda m: m.get("created_at", ""))
        _write_json(HISTORY_FILE, items)
        _write_json(CURRENT_FILE, model)


def show(model_id: str) -> dict | None:
    """Make an earlier model the one on the dashboard."""
    model = get(model_id)
    if model is None:
        return None
    with _LOCK:
        _write_json(CURRENT_FILE, {**model, "shown_at": datetime.now().isoformat(timespec="microseconds")})
    return model


def summaries(limit: int = 30) -> list[dict]:
    keep = ("id", "name", "shape", "dimensions_mm", "created_at")
    return [{k: m.get(k) for k in keep} for m in all_models()[:limit]]


def describe(model: dict) -> str:
    """A short spoken description."""
    when = datetime.fromisoformat(model["created_at"])
    size = " by ".join(f"{v:g}" for v in model.get("dimensions_mm", []) if v)
    size = f", {size} millimeters" if size else ""
    return f"{model['name']}{size}, made {when:%A, %B} {when.day} at {when:%I:%M %p}".replace(" 0", " ")
