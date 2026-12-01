"""Speaker recognition: lets Hubby ignore voices that don't sound like Boss."""
import json
from pathlib import Path

import numpy as np

BASE = Path(__file__).parent
MODEL = BASE / "models" / "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
DATA = BASE / "voice_data.json"
NEEDED = 3   # samples required before the voice lock can be turned on
_extractor = None


def load() -> dict:
    if DATA.exists():
        return json.loads(DATA.read_text())
    return {"samples": [], "locked": False, "threshold": 0.5}


def save(data: dict) -> None:
    DATA.write_text(json.dumps(data))


def embed(audio: np.ndarray) -> np.ndarray:
    """audio: 16 kHz mono float32, from -1 to 1."""
    global _extractor
    if _extractor is None:
        if not MODEL.exists():
            raise RuntimeError("The voice model is missing. Run get_models.py.")
        import sherpa_onnx
        _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODEL), num_threads=2))
    stream = _extractor.create_stream()
    stream.accept_waveform(sample_rate=16000, waveform=audio)
    stream.input_finished()
    if not _extractor.is_ready(stream):
        raise ValueError("That recording is too short.")
    vector = np.array(_extractor.compute(stream))
    return vector / np.linalg.norm(vector)


def check_recording(audio: np.ndarray) -> None:
    if len(audio) < 16000 * 3:
        raise ValueError("Please record at least 3 seconds.")
    if float(np.sqrt(np.mean(audio ** 2))) < 0.005:
        raise ValueError("That was too quiet. Check your mic and speak up.")


def enroll(audio: np.ndarray) -> int:
    check_recording(audio)
    data = load()
    if len(data["samples"]) >= 15:
        raise ValueError("You already have 15 samples.")
    data["samples"].append(embed(audio).tolist())
    save(data)
    return len(data["samples"])


def score(audio: np.ndarray) -> float:
    samples = np.array(load()["samples"])
    if not len(samples):
        raise ValueError("Add voice samples first.")
    mean = samples.mean(axis=0)
    return float(embed(audio) @ (mean / np.linalg.norm(mean)))


def allowed(audio: np.ndarray) -> bool:
    """True if the lock is off or the voice matches. Errors block when locked."""
    try:
        data = load()
        if not data["locked"]:
            return True
        value = score(audio)
    except Exception as exc:
        print("Voice check failed, so I ignored that:", exc)
        return False
    if value < data["threshold"]:
        print(f"Ignored: voice didn't match (score {value:.2f}, needs {data['threshold']:.2f})")
        return False
    return True
