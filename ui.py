"""Control panel at http://127.0.0.1:8000/ui and Jarvis dashboard at /dashboard"""
import base64
import json
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

import appstore
import faceid
import mailbox_reader
import voiceid
from reminders import listing, say_time

router = APIRouter()
PAGE = Path(__file__).parent / "ui.html"
DASHBOARD = Path(__file__).parent / "dashboard.html"


class App(BaseModel):
    name: str
    target: str = ""


class Image(BaseModel):
    image: str = Field(max_length=5_000_000)   # base64 JPEG


class Audio(BaseModel):
    audio: str = Field(max_length=1_500_000)   # base64 16-bit, 16 kHz


class VoiceSettings(BaseModel):
    locked: bool
    threshold: float = Field(ge=0.2, le=0.9)


class Toggle(BaseModel):
    enabled: bool


class EmailSetup(BaseModel):
    address: str = Field(max_length=200)
    password: str = Field(default="", max_length=100)
    query: str = Field(max_length=300)


def attempt(action):
    try:
        return action()
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc))


def picture(data: str):
    def decode():
        image = cv2.imdecode(np.frombuffer(base64.b64decode(data), np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("The picture couldn't be read.")
        return image
    return attempt(decode)


def sound(data: str):
    return attempt(lambda: np.frombuffer(base64.b64decode(data), np.int16).astype(np.float32) / 32768)


@router.get("/ui", response_class=HTMLResponse)
def page():
    return PAGE.read_text(encoding="utf-8")


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard_page():
    return DASHBOARD.read_text(encoding="utf-8")


def _ollama_live() -> dict:
    """Probe local Ollama: running?, active model, installed models."""
    try:
        from brain import MODEL, llm
        # tags = list of installed models
        tags = []
        try:
            listed = llm.list()
            # ollama python client returns objects or dicts depending on version
            models = getattr(listed, "models", None) or listed.get("models", []) if isinstance(listed, dict) else []
            for m in models:
                name = getattr(m, "model", None) or getattr(m, "name", None)
                if name is None and isinstance(m, dict):
                    name = m.get("model") or m.get("name")
                if name:
                    tags.append(name)
        except Exception:
            tags = []
        # quick ping
        ok = True
        try:
            llm.list()
        except Exception:
            ok = False
        return {
            "ok": ok,
            "model": MODEL,
            "models": tags[:12],
            "host": "http://127.0.0.1:11434",
        }
    except Exception as exc:
        return {"ok": False, "model": "—", "models": [], "error": str(exc)[:120], "host": "http://127.0.0.1:11434"}


def _system_live() -> dict:
    """Lightweight host stats (no extra deps required)."""
    import os
    import shutil
    info = {"ram_total_gb": None, "ram_available_gb": None, "gpu": "RTX 3060 (expected)"}
    try:
        # Linux /proc
        if os.path.exists("/proc/meminfo"):
            mem = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2:
                        mem[parts[0].rstrip(":")] = int(parts[1])  # kB
            if "MemTotal" in mem:
                info["ram_total_gb"] = round(mem["MemTotal"] / 1024 / 1024, 1)
            if "MemAvailable" in mem:
                info["ram_available_gb"] = round(mem["MemAvailable"] / 1024 / 1024, 1)
    except Exception:
        pass
    try:
        # disk free on project drive
        usage = shutil.disk_usage(str(Path(__file__).resolve().anchor))
        info["disk_free_gb"] = round(usage.free / 1024 / 1024 / 1024, 1)
    except Exception:
        pass
    return info


@router.get("/api/dashboard")
def dashboard_data():
    """Data the Jarvis dashboard polls: live AI status + reminders."""
    face = faceid.load()
    voice = voiceid.load()
    mail = mailbox_reader.load()
    rows = listing()
    reminders = []
    for rid, text, due, rep in rows:
        when = datetime.fromisoformat(due)
        label = ""
        if rep == "daily":
            label = "daily"
        elif rep:
            label = f"every {rep}"
        reminders.append({
            "id": rid,
            "text": text,
            "when": say_time(when),
            "repeat": label,
            "due": due,
        })

    ollama = _ollama_live()
    system = _system_live()
    try:
        from cloud import status as cloud_status
        cloud = cloud_status()
    except Exception:
        cloud = {"grok": False, "claude": False, "chatgpt": False}

    pending_path = Path(__file__).parent / "pending_updates.json"
    pending_items = []
    if pending_path.exists():
        try:
            pending_items = json.loads(pending_path.read_text(encoding="utf-8")).get("items", [])
        except Exception:
            pending_items = []

    caps_path = Path(__file__).parent / "capabilities.json"
    caps_enabled = []
    if caps_path.exists():
        try:
            caps_enabled = json.loads(caps_path.read_text(encoding="utf-8")).get("enabled", [])
        except Exception:
            caps_enabled = []

    return {
        "email": {"address": mail.get("address") or "", "notify": mail.get("notify", False)},
        "face": {"samples": len(face.get("samples", [])), "greet": face.get("greet", False)},
        "voice": {"locked": voice.get("locked", False), "samples": len(voice.get("samples", []))},
        "reminders": reminders,
        "ollama": ollama,
        "system": system,
        "cloud": cloud,
        "tools_enabled": False,
        "mode": "local",
        "pending_updates": pending_items[-10:],
        "capabilities": caps_enabled,
    }


@router.post("/api/pending/clear")
def clear_pending():
    path = Path(__file__).parent / "pending_updates.json"
    path.write_text(json.dumps({"items": []}, indent=2), encoding="utf-8")
    return {"message": "Pending updates cleared."}


@router.get("/api/status")
def status():
    face, voice = faceid.load(), voiceid.load()
    mail = mailbox_reader.load()
    return {"email": {k: mail[k] for k in ("address", "query", "notify")},
            "apps": appstore.load_apps(),
            "face": {"samples": len(face["samples"]), "greet": face["greet"]},
            "voice": {"samples": len(voice["samples"]), "locked": voice["locked"],
                      "threshold": voice["threshold"], "needed": voiceid.NEEDED}}


@router.post("/api/apps")
def add_app(app: App):
    attempt(lambda: appstore.add_app(app.name, app.target))
    return {"message": "Saved."}


@router.post("/api/apps/delete")
def delete_app(app: App):
    appstore.remove_app(app.name)
    return {"message": "Removed."}


@router.post("/api/face/enroll")
def face_enroll(body: Image):
    count = attempt(lambda: faceid.enroll(picture(body.image)))
    return {"message": f"Face sample {count} saved."}


@router.post("/api/face/test")
def face_test(body: Image):
    count, match, value = attempt(lambda: faceid.identify(picture(body.image)))
    result = "Recognized as you" if match else "Not recognized as you"
    return {"message": f"{result}. Faces: {count}. Score: {value:.2f}"}


@router.post("/api/face/delete")
def face_delete():
    faceid.set_greet(False)
    faceid.DATA.unlink(missing_ok=True)
    return {"message": "Face data deleted."}


@router.post("/api/greet")
def greet(body: Toggle):
    if body.enabled and not faceid.load()["samples"]:
        raise HTTPException(400, "Add face samples first.")
    faceid.set_greet(body.enabled)
    return {"message": "Greeting on." if body.enabled else "Greeting off."}


@router.post("/api/voice/enroll")
def voice_enroll(body: Audio):
    count = attempt(lambda: voiceid.enroll(sound(body.audio)))
    return {"message": f"Voice sample {count} saved."}


@router.post("/api/voice/test")
def voice_test(body: Audio):
    def run():
        audio = sound(body.audio)
        voiceid.check_recording(audio)
        return voiceid.score(audio)
    value = attempt(run)
    need = voiceid.load()["threshold"]
    result = "Match" if value >= need else "No match"
    return {"message": f"{result}. Score {value:.2f}, needs {need:.2f}."}


@router.post("/api/voice/settings")
def voice_settings(body: VoiceSettings):
    data = voiceid.load()
    if body.locked and len(data["samples"]) < voiceid.NEEDED:
        raise HTTPException(400, f"Add at least {voiceid.NEEDED} voice samples first.")
    data.update(locked=body.locked, threshold=body.threshold)
    voiceid.save(data)
    return {"message": "Voice settings saved."}


@router.post("/api/voice/delete")
def voice_delete():
    voiceid.DATA.unlink(missing_ok=True)
    return {"message": "Voice data deleted and voice lock turned off."}


@router.post("/api/email")
def email_setup(body: EmailSetup):
    count = attempt(lambda: mailbox_reader.setup(body.address, body.password, body.query))
    return {"message": f"Connected. {count} emails from the last 30 days match your filter."}


@router.post("/api/email/notify")
def email_notify(body: Toggle):
    try:
        mailbox_reader.set_notify(body.enabled)
    except Exception as exc:
        raise HTTPException(400, mailbox_reader.explain(exc))
    return {"message": "Email alerts on." if body.enabled else "Email alerts off."}


@router.post("/api/email/delete")
def email_delete():
    attempt(mailbox_reader.disconnect)
    return {"message": "Email disconnected and saved password removed."}
