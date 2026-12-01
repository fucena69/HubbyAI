"""Control panel at http://127.0.0.1:8000/ui"""
import base64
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

router = APIRouter()
PAGE = Path(__file__).parent / "ui.html"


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
