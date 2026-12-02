"""Hubby voice: say "Hey Hubby" once, then talk freely until "stop listening"."""
import json
import queue
import re
import time
from collections import deque
from pathlib import Path

import numpy as np
import requests
import sounddevice as sd
from faster_whisper import WhisperModel
from piper import PiperVoice

import voiceid

# ---------- Settings ----------
BRAIN_URL = "http://127.0.0.1:8000/chat"
REMINDER_CHECK_SECONDS = 5
MIC = None               # None = Windows default mic, or a device number
MIN_LOUDNESS = 300       # lower this if your mic is quiet
SILENCE_SECONDS = 1.5    # pause length that ends your sentence
AUTO_SLEEP_SECONDS = 120 # sleep after this long with no talk; 0 = never
DEFAULT_VOICE = "en_US-lessac-medium"

WAKE = re.compile(r"^\W*(?:hey|hi|hello|okay|ok)\W+(?:hubby|hubbie|hubie|hobby)\b\W*", re.I)
STOP_PHRASES = {"stop listening", "go to sleep", "goodbye", "bye bye"}
# Speech-to-text sometimes invents these from background noise.
NOISE_TEXT = {"", "you", "thank you", "thanks for watching"}

BASE = Path(__file__).parent
VOICES = BASE / "voices"
SETTINGS = BASE / "voice_settings.json"
RATE = 16000
BLOCK = 1280             # 80 ms of audio
NUMBERS = {"one": 1, "two": 2, "to": 2, "three": 3, "four": 4, "for": 4,
           "five": 5, "six": 6}

audio_q: queue.Queue = queue.Queue()
last_check = float("-inf")
check_failed = False
assistant_mode = None


# ---------- Reminders ----------
def api(path):
    return BRAIN_URL.rsplit("/", 1)[0] + path


def set_assistant_state(mode):
    global assistant_mode
    if mode == assistant_mode:
        return
    assistant_mode = mode
    try:
        requests.post(api("/api/assistant/state"), json={"mode": mode}, timeout=1).raise_for_status()
    except requests.RequestException as exc:
        print("Dashboard state update failed:", exc)


def check_reminders():
    """Ask the brain for due reminders, at most once every few seconds."""
    global last_check, check_failed
    if time.monotonic() - last_check < REMINDER_CHECK_SECONDS:
        return []
    last_check = time.monotonic()
    try:
        r = requests.get(api("/reminders/due"), timeout=2)
        r.raise_for_status()
        check_failed = False
        return r.json()
    except requests.RequestException as exc:
        if not check_failed:   # print once, not every few seconds
            print("Reminder check failed:", exc)
            check_failed = True
        return []


def announce(speaker, due):
    for item in due:
        beep(660)
        beep(990)
        speaker.say(item["message"])
        # Marked done only after speaking, so a failure doesn't lose it.
        requests.post(api(f"/reminders/{item['id']}/done"),
                      json={"due": item["due"]}, timeout=10).raise_for_status()


# ---------- Microphone ----------
def on_audio(indata, frames, time, status):
    audio_q.put(indata[:, 0].copy())


def open_mic():
    """Open a fresh mic stream and drop any old audio."""
    while not audio_q.empty():
        audio_q.get_nowait()
    return sd.InputStream(samplerate=RATE, channels=1, dtype="int16",
                          blocksize=BLOCK, device=MIC, callback=on_audio)


def loudness(block):
    return float(np.sqrt(np.mean(block.astype(np.float32) ** 2)))


def listen(timeout=0):
    """Wait for one sentence.

    Returns audio, None if nobody speaks within timeout seconds,
    or a list of reminders that became due while waiting.
    """
    levels = deque(maxlen=125)   # about 10 s, to estimate background noise
    preroll = deque(maxlen=6)    # keeps the start of your first word
    blocks, loud, quiet, waited = [], 0, 0, 0
    quiet_limit = int(SILENCE_SECONDS * RATE / BLOCK)
    max_blocks = int(15 * RATE / BLOCK)
    due = check_reminders()
    if due:
        return due
    with open_mic():
        while True:
            block = audio_q.get(timeout=5)
            level = loudness(block)
            noise = float(np.percentile(levels, 20)) if len(levels) >= 12 else 0.0
            levels.append(level)
            is_loud = level >= max(MIN_LOUDNESS, noise * 3)
            if not blocks:
                due = check_reminders()
                if due:
                    return due
                preroll.append(block)
                if is_loud:
                    blocks, loud = list(preroll), 1
                else:
                    waited += 1
                    if timeout and waited * BLOCK / RATE >= timeout:
                        return None
                continue
            blocks.append(block)
            if is_loud:
                loud, quiet = loud + 1, 0
            else:
                quiet += 1
            if quiet >= quiet_limit or len(blocks) >= max_blocks:
                if loud >= 3:
                    return np.concatenate(blocks).astype(np.float32) / 32768.0
                blocks, loud, quiet = [], 0, 0   # just a click or bump
                preroll.clear()


def transcribe(stt, audio, hotwords=None):
    segments, _ = stt.transcribe(audio, language="en", vad_filter=True,
                                 hotwords=hotwords, condition_on_previous_text=False)
    return " ".join(s.text.strip() for s in segments).strip()


def plain(text):
    """Lowercase, no punctuation, and no 'hubby' or 'please' around a command."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    return " ".join(w for w in words if w not in ("hubby", "please", "hey", "okay", "ok"))


def beep(freq=880):
    t = np.linspace(0, 0.15, int(RATE * 0.15), endpoint=False)
    sd.play((0.2 * np.sin(2 * np.pi * freq * t)).astype(np.float32), RATE)
    sd.wait()


# ---------- Voices ----------
class Speaker:
    def __init__(self):
        saved = self.settings().get("voice", DEFAULT_VOICE)
        names = self.names()
        if not names:
            raise SystemExit(f"No voices found in {VOICES}")
        self.load(saved if saved in names else names[0])

    @staticmethod
    def settings():
        if SETTINGS.exists():
            try:
                return json.loads(SETTINGS.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return {}

    def names(self):
        return sorted(p.stem for p in VOICES.glob("*.onnx"))

    def load(self, name):
        self.voice = PiperVoice.load(VOICES / f"{name}.onnx")
        self.name = name

    def say(self, text):
        print("Hubby:", text)
        set_assistant_state("speaking")
        try:
            settings = self.settings()
            if settings.get("provider") == "elevenlabs":
                response = requests.post(api("/api/voice/speech"), json={"text": text}, timeout=180)
                response.raise_for_status()
                audio = np.frombuffer(response.content, dtype=np.int16)
                if audio.size:
                    sd.play(audio, 22050)
                    sd.wait()
                return

            selected = settings.get("voice", self.name)
            if selected != self.name and selected in self.names():
                self.load(selected)
            for chunk in self.voice.synthesize(text):
                sd.play(chunk.audio_int16_array, chunk.sample_rate)
                sd.wait()
        finally:
            set_assistant_state("listening")

    def _elevenlabs_voices(self):
        response = requests.get(api("/api/elevenlabs/voices"), timeout=30)
        response.raise_for_status()
        return response.json().get("voices", [])

    def _select_elevenlabs_voice(self, voice):
        response = requests.post(
            api("/api/voice/provider"),
            json={"provider": "elevenlabs", "voice_id": voice["voice_id"],
                  "voice_name": voice.get("name", "ElevenLabs voice")},
            timeout=10,
        )
        response.raise_for_status()
        self.say(f"Voice changed to {voice.get('name', 'your selected ElevenLabs voice')}, Boss.")

    def _elevenlabs_command(self, command):
        pick = re.fullmatch(r"(?:use |change (?:your )?)voice (?:to )?(?:number )?(\w+)", command)
        if command in ("list voices", "list your voices") or command in (
            "change voice", "change your voice", "next voice",
        ) or pick:
            try:
                voices = self._elevenlabs_voices()
            except requests.RequestException as exc:
                self.say(f"I couldn't load ElevenLabs voices: {exc}")
                return True
            if not voices:
                self.say("No ElevenLabs voices are available on this account, Boss.")
                return True
            if command in ("list voices", "list your voices"):
                self.say("ElevenLabs voices. " + " ".join(
                    f"{index}: {voice.get('name', 'Unnamed voice')}."
                    for index, voice in enumerate(voices, 1)))
                return True

            current_id = self.settings().get("elevenlabs_voice_id")
            if command in ("change voice", "change your voice", "next voice"):
                current = next((i for i, voice in enumerate(voices) if voice["voice_id"] == current_id), -1)
                selected = voices[(current + 1) % len(voices)]
            else:
                value = pick.group(1)
                number = int(value) if value.isdigit() else NUMBERS.get(value, 0)
                if not 1 <= number <= len(voices):
                    self.say(f"Choose a voice number from 1 to {len(voices)}, Boss.")
                    return True
                selected = voices[number - 1]
            try:
                self._select_elevenlabs_voice(selected)
            except requests.RequestException as exc:
                self.say(f"I couldn't save that voice selection: {exc}")
            return True
        return False

    def command(self, command):
        """Handle voice commands. Returns True if this was one."""
        if self.settings().get("provider") == "elevenlabs":
            return self._elevenlabs_command(command)
        names = self.names()
        pick = re.fullmatch(r"(?:use |change (?:your )?)voice (?:to )?(?:number )?(\w+)", command)
        if command in ("list voices", "list your voices"):
            self.say(" ".join(f"Voice {i}: {n.split('-')[1]}." for i, n in enumerate(names, 1)))
            return True
        if command in ("change voice", "change your voice", "next voice"):
            index = (names.index(self.name) + 1) % len(names)
        elif pick:
            value = pick.group(1)
            number = int(value) if value.isdigit() else NUMBERS.get(value, 0)
            if not 1 <= number <= len(names):
                self.say("I don't have that voice. Say list voices.")
                return True
            index = number - 1
        else:
            return False
        self.load(names[index])
        settings = self.settings()
        settings["voice"] = self.name
        settings["provider"] = "piper"
        SETTINGS.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        self.say(f"This is voice number {index + 1}, Boss.")
        return True


def ask_brain(text):
    r = requests.post(BRAIN_URL, json={"message": text}, timeout=1800)
    r.raise_for_status()
    return r.json()["reply"]


# ---------- Main loop ----------
def main():
    print("Loading voice models...")
    stt = WhisperModel("small", device="cpu", compute_type="int8",
                       download_root=str(BASE / "cache" / "whisper"))
    speaker = Speaker()
    speaker.say("Hubby is ready, Boss.")
    awake, pending = False, ""
    print('\nSleeping. Say "Hey Hubby".')

    while True:
        try:
            if not awake:
                # Speech is checked on this PC; it is not shown, saved, or sent on.
                set_assistant_state("listening")
                sound = listen()
                if isinstance(sound, list):
                    announce(speaker, sound)
                    continue
                set_assistant_state("thinking")
                heard = transcribe(stt, sound, hotwords="Hey Hubby")
                set_assistant_state("listening")
                match = WAKE.match(heard)
                if not match or not voiceid.allowed(sound):
                    continue
                awake, pending = True, heard[match.end():].strip()
                if not pending:
                    speaker.say("Yes, Boss?")

            spoken = None   # audio still to be checked against Boss's voice
            if pending:
                text, pending = pending, ""
            else:
                print("Listening...")
                set_assistant_state("listening")
                audio = listen(AUTO_SLEEP_SECONDS)
                if audio is None:
                    awake = False
                    beep(440)
                    print('\nSleeping. Say "Hey Hubby".')
                    continue
                if isinstance(audio, list):
                    announce(speaker, audio)
                    continue
                set_assistant_state("thinking")
                text = transcribe(stt, audio)
                spoken = audio

            text = WAKE.sub("", text).strip()
            command = plain(text)
            if command in NOISE_TEXT:
                continue
            # "Stop listening" always works, so anyone can make him stop.
            if spoken is not None and command not in STOP_PHRASES and not voiceid.allowed(spoken):
                continue
            print("You:", text)

            if command in STOP_PHRASES:
                speaker.say("Okay Boss, I'll stop listening. Say Hey Hubby to wake me.")
                awake = False
                print('\nSleeping. Say "Hey Hubby".')
            elif not speaker.command(command):
                set_assistant_state("thinking")
                speaker.say(ask_brain(text))
        except KeyboardInterrupt:
            print("\nGoodbye.")
            break
        except Exception as exc:
            print("Error:", exc)
            sd.sleep(2000)


if __name__ == "__main__":
    main()
