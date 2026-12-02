"""Face recognition with OpenCV YuNet and SFace."""
import json
import os
import threading
import time
from pathlib import Path

import cv2
import numpy as np

BASE = Path(__file__).parent
DETECTOR = BASE / "models" / "face_detection_yunet_2023mar.onnx"
RECOGNIZER = BASE / "models" / "face_recognition_sface_2021dec.onnx"
DATA = BASE / "face_data.json"
SAMPLES_DIR = BASE / "face_samples"
THRESHOLD = 0.40        # higher = stricter (OpenCV's sample value is 0.363)
CAMERA = 0              # change to 1 if the wrong webcam is used
GREET_AFTER_AWAY = 600  # greet again only after not seeing you for 10 minutes

lock = threading.RLock()
camera_lock = threading.Lock()
_models = None
_greeting = None
_last_seen = float("-inf")


def load() -> dict:
    if DATA.exists():
        return json.loads(DATA.read_text())
    return {"samples": [], "greet": False}


def save(data: dict) -> None:
    DATA.write_text(json.dumps(data))


def _analyze(image) -> list[tuple[np.ndarray, np.ndarray]]:
    """Return normalized feature vectors and aligned face crops."""
    global _models
    with lock:
        if _models is None:
            if not DETECTOR.exists() or not RECOGNIZER.exists():
                raise RuntimeError("Face models are missing. Run get_models.py.")
            _models = (cv2.FaceDetectorYN.create(str(DETECTOR), "", (320, 320), 0.8),
                       cv2.FaceRecognizerSF.create(str(RECOGNIZER), ""))
        detector, recognizer = _models
        height, width = image.shape[:2]
        if width > 960:
            image = cv2.resize(image, (960, int(height * 960 / width)))
        detector.setInputSize((image.shape[1], image.shape[0]))
        _, faces = detector.detect(image)
        result = []
        for face in ([] if faces is None else faces):
            crop = recognizer.alignCrop(image, face)
            vector = recognizer.feature(crop).flatten()
            result.append((vector / np.linalg.norm(vector), crop))
        return result


def features(image) -> list:
    """Return one feature vector for each face in the picture."""
    return [vector for vector, _ in _analyze(image)]


def sample_image_path(sample_number: int) -> Path:
    return SAMPLES_DIR / f"sample_{sample_number}.jpg"


def saved_sample_numbers() -> list[int]:
    count = len(load().get("samples", []))
    return [number for number in range(1, count + 1) if sample_image_path(number).is_file()]


def enroll(image) -> int:
    found = _analyze(image)
    if len(found) != 1:
        raise ValueError(f"I need exactly one face in view; I found {len(found)}.")
    with lock:
        data = load()
        if len(data["samples"]) >= 20:
            raise ValueError("You already have 20 samples.")
        sample_number = len(data["samples"]) + 1
        encoded_ok, encoded = cv2.imencode(
            ".jpg", found[0][1], [cv2.IMWRITE_JPEG_QUALITY, 92])
        if not encoded_ok:
            raise RuntimeError("I couldn't save the face sample image.")
        SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
        image_path = sample_image_path(sample_number)
        temp_path = image_path.with_suffix(".tmp")
        temp_path.write_bytes(encoded.tobytes())
        temp_path.replace(image_path)
        try:
            data["samples"].append(found[0][0].tolist())
            save(data)
        except Exception:
            image_path.unlink(missing_ok=True)
            raise
    return sample_number


def identify(image):
    """Return (number of faces, whether Boss is one of them, best score)."""
    samples = np.array(load()["samples"])
    found = features(image)
    if not len(samples) or not found:
        return len(found), False, 0.0
    best = max(float(np.max(samples @ f)) for f in found)
    return len(found), best >= THRESHOLD, best


def capture():
    """Take one picture, then release the camera."""
    with camera_lock:
        cam = cv2.VideoCapture(CAMERA, cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY)
        try:
            frame, ok = None, False
            for _ in range(8):          # let the camera adjust to the light
                ok, frame = cam.read()
            if not ok:
                raise RuntimeError("I couldn't read the webcam. Close other apps that use it.")
            return frame
        finally:
            cam.release()


def describe() -> str:
    if not load()["samples"]:
        return "I haven't learned your face yet. Open the control panel to add it."
    count, is_boss, _ = identify(capture())
    if not count:
        return "I don't see a face."
    if is_boss:
        return "I see you, Boss."
    return "I see a face, but I don't recognize it."


# ---------- Optional greeting ----------
def set_greet(enabled: bool) -> None:
    global _greeting, _last_seen
    with lock:
        data = load()
        data["greet"] = enabled
        save(data)
        _greeting, _last_seen = None, float("-inf")


def check_greeting() -> None:
    global _greeting, _last_seen
    data = load()
    if not data["greet"] or not data["samples"]:
        return
    _, is_boss, _ = identify(capture())
    if is_boss and load()["greet"]:
        now = time.monotonic()
        if now - _last_seen > GREET_AFTER_AWAY:
            _greeting = (now, "Welcome back, Boss.")
        _last_seen = now


def watch() -> None:
    reported = None
    while True:
        try:
            check_greeting()
            reported = None
        except Exception as exc:
            if str(exc) != reported:    # print each problem once
                print("Face greeting:", exc)
                reported = str(exc)
        time.sleep(5)


def pending_greeting() -> list[dict]:
    if _greeting and time.monotonic() - _greeting[0] < 60:
        return [{"id": 0, "due": "greeting", "message": _greeting[1]}]
    return []


def clear_greeting() -> None:
    global _greeting
    _greeting = None
