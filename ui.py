"""Control panel at http://127.0.0.1:8000/ui and Jarvis dashboard at /dashboard"""
import base64
import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
import requests
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

import appstore
import faceid
import h3dsite
import knowledge
import mailbox_reader
import modelstore
import voiceid
from reminders import listing, say_time

router = APIRouter()
PAGE = Path(__file__).parent / "ui.html"
DASHBOARD = Path(__file__).parent / "dashboard.html"
MODELS_DIR = modelstore.MODELS_DIR
_dashboard_image_state = {"query": "", "images": [], "updated_at": None}
_assistant_state = {"mode": "standby", "updated_at": None}


def set_dashboard_images(query: str, images: list[dict]) -> None:
    global _dashboard_image_state
    _dashboard_image_state = {
        "query": query,
        "images": images,
        "updated_at": datetime.now().isoformat(timespec="microseconds"),
    }


def _current_model() -> dict | None:
    return modelstore.current()


def _model_file(model_id: str) -> tuple[dict, Path]:
    """Any model in the history can be downloaded or opened, not just the current one."""
    model = modelstore.get(model_id)
    if not model:
        raise HTTPException(404, "That model is no longer available.")
    return model, MODELS_DIR / model["filename"]


def _speech_settings() -> dict:
    path = Path(__file__).parent / "voice_settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _local_voice_names() -> list[str]:
    return sorted(path.stem for path in (Path(__file__).parent / "voices").glob("*.onnx"))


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


class ElevenLabsKey(BaseModel):
    api_key: str = Field(max_length=256)


class SpeechProvider(BaseModel):
    provider: Literal["piper", "elevenlabs"]
    voice_id: str = Field(default="", max_length=100)
    voice_name: str = Field(default="", max_length=100)


class SpeechText(BaseModel):
    text: str = Field(min_length=1, max_length=5000)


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


@router.get("/api/dashboard")
def dashboard_data():
    """Data the Jarvis dashboard polls: live AI status, reminders, and images."""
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

    current_model = _current_model()
    image_query = _dashboard_image_state["query"]
    images = _dashboard_image_state["images"]
    if current_model and _dashboard_image_state["updated_at"]:
        model_time = datetime.fromisoformat(current_model.get("shown_at") or current_model["created_at"])
        image_time = datetime.fromisoformat(_dashboard_image_state["updated_at"])
        if model_time >= image_time:
            image_query, images = "", []

    return {
        "email": {"address": mail.get("address") or "", "notify": mail.get("notify", False)},
        "face": {"samples": len(face.get("samples", [])), "greet": face.get("greet", False)},
        "voice": {"locked": voice.get("locked", False), "samples": len(voice.get("samples", []))},
        "reminders": reminders,
        "ollama": ollama,
        "cloud": cloud,
        "tools_enabled": False,
        "mode": "local",
        "pending_updates": pending_items[-10:],
        "capabilities": caps_enabled,
        "image_query": image_query,
        "images": images,
        "assistant_state": _assistant_state,
        "current_model": current_model,
        "model_history": modelstore.summaries(12),
        "knowledge": knowledge.status(),
        "website": h3dsite.status(),
        "site_inbox": h3dsite.inbox_view(),
    }


class SiteSeen(BaseModel):
    id: int | None = None          # one item, or leave out for everything


@router.post("/api/site/seen")
def site_seen(body: SiteSeen):
    h3dsite.mark_seen(body.id)
    return {"ok": True}


@router.get("/api/site/file/{item_id}/{what}/{index}")
def site_file(item_id: int, what: str, index: int, download: bool = False):
    """A customer's picture or 3D file, fetched through the website. Never served from anywhere else."""
    try:
        data, content_type, name = h3dsite.open_file(item_id, what, index)
    except h3dsite.SiteError as exc:
        raise HTTPException(404, str(exc))
    safe_name = re.sub(r"[^\w.\- ]", "_", name)[:80] or "file"
    disposition = "attachment" if download else "inline"
    return Response(data, media_type=content_type, headers={
        "Content-Disposition": f'{disposition}; filename="{safe_name}"',
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, max-age=300"})


@router.get("/api/models")
def list_models():
    current = _current_model()
    return {"models": modelstore.summaries(50), "current_id": current["id"] if current else None}


@router.post("/api/models/{model_id}/show")
def show_model(model_id: str):
    """Bring an earlier model back onto the dashboard."""
    model = modelstore.show(model_id)
    if not model:
        raise HTTPException(404, "That model is no longer available.")
    return {"message": f"Showing {model['name']}.", "model": model}


@router.get("/api/models/{model_id}/download")
def download_model(model_id: str):
    model, path = _model_file(model_id)
    return FileResponse(path, media_type="model/stl", filename=model["filename"])


@router.post("/api/models/{model_id}/open")
def open_model_in_bambu(model_id: str):
    model, path = _model_file(model_id)
    roots = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
             os.environ.get("LOCALAPPDATA")]
    candidates = []
    for root in filter(None, roots):
        base = Path(root)
        for folder in ("Bambu Studio", "BambuStudio"):
            for executable in ("bambu-studio.exe", "BambuStudio.exe"):
                candidates.append(base / folder / executable)
    executable = next((candidate for candidate in candidates if candidate.is_file()), None)
    executable = executable or next((Path(found) for command in ("bambu-studio", "bambu-studio.exe")
                                     if (found := shutil.which(command))), None)
    if executable is None:
        raise HTTPException(503, "Bambu Studio was not found. The STL is ready to download.")
    subprocess.Popen([str(executable), str(path)], cwd=str(path.parent), close_fds=True)
    return {"message": f"Opened {model['name']} in Bambu Studio."}


def open_current_model_in_bambu() -> str:
    model = _current_model()
    if not model:
        return "There isn't a generated 3D model to open yet, Boss."
    try:
        return open_model_in_bambu(model["id"])["message"]
    except HTTPException as exc:
        return exc.detail


def save_current_model_dialog() -> str:
    model = _current_model()
    if not model:
        return "There isn't a generated 3D model to download yet, Boss."

    root = None
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        downloads = Path.home() / "Downloads"
        destination = filedialog.asksaveasfilename(
            title="Save 3D model STL",
            initialdir=str(downloads if downloads.is_dir() else Path.home()),
            initialfile=model["filename"],
            defaultextension=".stl",
            filetypes=(("STL model", "*.stl"),),
        )
    except Exception as exc:
        return f"I couldn't open the save dialog: {exc}. Use Download STL on the dashboard."
    finally:
        if root is not None:
            root.destroy()

    if not destination:
        return "Okay Boss, I cancelled the STL download."
    destination = Path(destination).expanduser()
    if destination.suffix.lower() != ".stl":
        destination = destination.with_suffix(".stl")
    try:
        shutil.copyfile(MODELS_DIR / model["filename"], destination)
    except OSError as exc:
        return f"I couldn't save the STL: {exc}."
    return f"Saved {model['name']} to {destination}."


class AssistantState(BaseModel):
    mode: Literal["standby", "listening", "thinking", "speaking"]


@router.post("/api/assistant/state")
def update_assistant_state(state: AssistantState):
    _assistant_state["mode"] = state.mode
    _assistant_state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    return {"ok": True}


@router.post("/api/pending/clear")
def clear_pending():
    path = Path(__file__).parent / "pending_updates.json"
    path.write_text(json.dumps({"items": []}, indent=2), encoding="utf-8")
    return {"message": "Pending updates cleared."}


class PendingUpdate(BaseModel):
    request: str
    reason: str
    at: str


@router.post("/api/pending/delete")
def delete_pending(pending: PendingUpdate):
    path = Path(__file__).parent / "pending_updates.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"items": []}
    items = data.get("items", [])
    match = pending.dict()
    for index, item in enumerate(items):
        if item == match:
            del items[index]
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return {"message": "Pending update removed."}
    raise HTTPException(404, "Pending update not found.")


@router.get("/api/status")
def status():
    face, voice = faceid.load(), voiceid.load()
    mail = mailbox_reader.load()
    speech = _speech_settings()
    from cloud import get_api_key
    return {"email": {k: mail[k] for k in ("address", "query", "notify")},
            "apps": appstore.load_apps(),
            "face": {"samples": len(face["samples"]), "greet": face["greet"]},
            "voice": {"samples": len(voice["samples"]), "locked": voice["locked"],
                      "threshold": voice["threshold"], "needed": voiceid.NEEDED},
            "speech": {"provider": speech.get("provider", "piper"),
                       "local_voice": speech.get("voice", "en_US-lessac-medium"),
                       "local_voices": _local_voice_names(),
                       "voice_id": speech.get("elevenlabs_voice_id", ""),
                       "voice_name": speech.get("elevenlabs_voice_name", ""),
                       "elevenlabs_configured": bool(get_api_key("ELEVENLABS_API_KEY"))}}


@router.post("/api/elevenlabs/key")
def save_elevenlabs_key(body: ElevenLabsKey):
    path = Path(__file__).parent / "secrets.json"
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise HTTPException(400, "secrets.json is invalid; fix it before changing API keys.")
    key = body.api_key.strip()
    if key:
        data["ELEVENLABS_API_KEY"] = key
    else:
        data.pop("ELEVENLABS_API_KEY", None)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)
    return {"message": "ElevenLabs key saved locally." if key else "Saved ElevenLabs key removed."}


@router.get("/api/elevenlabs/voices")
def elevenlabs_voices():
    from cloud import get_api_key

    key = get_api_key("ELEVENLABS_API_KEY")
    if not key:
        raise HTTPException(400, "Add your ElevenLabs API key in the control panel first.")
    try:
        response = requests.get(
            "https://api.elevenlabs.io/v2/voices",
            headers={"xi-api-key": key},
            params={"page_size": 100},
            timeout=20,
        )
    except requests.RequestException:
        raise HTTPException(502, "Couldn't reach ElevenLabs to list voices.")
    if not response.ok:
        raise HTTPException(response.status_code, "ElevenLabs rejected the voice-list request.")
    voices = response.json().get("voices", [])
    return {"voices": [{
        "voice_id": voice.get("voice_id", ""),
        "name": voice.get("name", "Unnamed voice"),
        "category": voice.get("category", ""),
        "labels": voice.get("labels", {}),
    } for voice in voices if voice.get("voice_id")]}


@router.post("/api/voice/provider")
def speech_provider(body: SpeechProvider):
    from cloud import get_api_key

    if body.provider == "elevenlabs":
        if not get_api_key("ELEVENLABS_API_KEY"):
            raise HTTPException(400, "Add your ElevenLabs API key first.")
        if not body.voice_id:
            raise HTTPException(400, "Choose an ElevenLabs voice first.")
    elif body.voice_id and body.voice_id not in _local_voice_names():
        raise HTTPException(400, "That local Piper voice is not installed.")
    path = Path(__file__).parent / "voice_settings.json"
    data = _speech_settings()
    data["provider"] = body.provider
    if body.provider == "piper" and body.voice_id:
        data["voice"] = body.voice_id
    data["elevenlabs_voice_id"] = body.voice_id if body.provider == "elevenlabs" else ""
    data["elevenlabs_voice_name"] = body.voice_name if body.provider == "elevenlabs" else ""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)
    return {"message": f"Speech voice set to {body.voice_name or body.provider}."}


@router.post("/api/voice/speech")
def elevenlabs_speech(body: SpeechText):
    from cloud import get_api_key

    settings = _speech_settings()
    if settings.get("provider") != "elevenlabs":
        raise HTTPException(409, "ElevenLabs speech is not selected.")
    key = get_api_key("ELEVENLABS_API_KEY")
    voice_id = settings.get("elevenlabs_voice_id", "")
    if not key or not voice_id:
        raise HTTPException(400, "Configure an ElevenLabs API key and voice first.")
    try:
        response = requests.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            params={"output_format": "pcm_22050"},
            headers={"xi-api-key": key},
            json={"text": body.text, "model_id": "eleven_multilingual_v2"},
            timeout=120,
        )
    except requests.RequestException:
        raise HTTPException(502, "Couldn't reach ElevenLabs speech service.")
    if not response.ok:
        raise HTTPException(response.status_code, "ElevenLabs couldn't synthesize this response.")
    return Response(content=response.content, media_type="application/octet-stream")


@router.post("/api/elevenlabs/key")
def save_elevenlabs_key(body: ElevenLabsKey):
    path = Path(__file__).parent / "secrets.json"
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise HTTPException(400, "secrets.json is invalid; fix it before changing API keys.")
    key = body.api_key.strip()
    if key:
        data["ELEVENLABS_API_KEY"] = key
    else:
        data.pop("ELEVENLABS_API_KEY", None)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)
    return {"message": "ElevenLabs key saved locally." if key else "Saved ElevenLabs key removed."}


@router.get("/api/elevenlabs/voices")
def elevenlabs_voices():
    from cloud import get_api_key

    key = get_api_key("ELEVENLABS_API_KEY")
    if not key:
        raise HTTPException(400, "Add your ElevenLabs API key in the control panel first.")
    try:
        response = requests.get(
            "https://api.elevenlabs.io/v2/voices",
            headers={"xi-api-key": key},
            params={"page_size": 100},
            timeout=20,
        )
    except requests.RequestException:
        raise HTTPException(502, "Couldn't reach ElevenLabs to list voices.")
    if not response.ok:
        raise HTTPException(response.status_code, "ElevenLabs rejected the voice-list request.")
    voices = response.json().get("voices", [])
    return {"voices": [{
        "voice_id": voice.get("voice_id", ""),
        "name": voice.get("name", "Unnamed voice"),
        "category": voice.get("category", ""),
        "labels": voice.get("labels", {}),
    } for voice in voices if voice.get("voice_id")]}


@router.post("/api/voice/provider")
def speech_provider(body: SpeechProvider):
    from cloud import get_api_key

    if body.provider == "elevenlabs":
        if not get_api_key("ELEVENLABS_API_KEY"):
            raise HTTPException(400, "Add your ElevenLabs API key first.")
        if not body.voice_id:
            raise HTTPException(400, "Choose an ElevenLabs voice first.")
    path = Path(__file__).parent / "voice_settings.json"
    data = _speech_settings()
    data["provider"] = body.provider
    data["elevenlabs_voice_id"] = body.voice_id if body.provider == "elevenlabs" else ""
    data["elevenlabs_voice_name"] = body.voice_name if body.provider == "elevenlabs" else ""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)
    return {"message": f"Speech voice set to {body.voice_name or body.provider}."}


@router.post("/api/voice/speech")
def elevenlabs_speech(body: SpeechText):
    from cloud import get_api_key

    settings = _speech_settings()
    if settings.get("provider") != "elevenlabs":
        raise HTTPException(409, "ElevenLabs speech is not selected.")
    key = get_api_key("ELEVENLABS_API_KEY")
    voice_id = settings.get("elevenlabs_voice_id", "")
    if not key or not voice_id:
        raise HTTPException(400, "Configure an ElevenLabs API key and voice first.")
    try:
        response = requests.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            params={"output_format": "pcm_22050"},
            headers={"xi-api-key": key},
            json={"text": body.text, "model_id": "eleven_multilingual_v2"},
            timeout=120,
        )
    except requests.RequestException:
        raise HTTPException(502, "Couldn't reach ElevenLabs speech service.")
    if not response.ok:
        raise HTTPException(response.status_code, "ElevenLabs couldn't synthesize this response.")
    return Response(content=response.content, media_type="application/octet-stream")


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
    return {"message": f"Face sample {count} and its local photo were saved."}


@router.get("/api/face/samples/{sample_number}/image")
def face_sample_image(sample_number: int):
    if sample_number not in faceid.saved_sample_numbers():
        raise HTTPException(404, "That face sample has no saved photo.")
    return FileResponse(faceid.sample_image_path(sample_number), media_type="image/jpeg")


@router.post("/api/face/test")
def face_test(body: Image):
    count, match, value = attempt(lambda: faceid.identify(picture(body.image)))
    result = "Recognized as you" if match else "Not recognized as you"
    return {"message": f"{result}. Faces: {count}. Score: {value:.2f}"}


@router.post("/api/face/delete")
def face_delete():
    faceid.set_greet(False)
    faceid.DATA.unlink(missing_ok=True)
    if faceid.SAMPLES_DIR.exists():
        for path in faceid.SAMPLES_DIR.iterdir():
            if path.is_file():
                path.unlink()
    set_dashboard_images("", [])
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
