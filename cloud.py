"""Optional cloud services (Grok / Claude / ChatGPT / ElevenLabs).

Keys are read from environment variables or a local secrets.json.
Until you add keys, these functions simply report that cloud is not configured.
"""
import json
import os
from pathlib import Path

SECRETS = Path(__file__).parent / "secrets.json"


def _load_secrets() -> dict:
    data = {}
    if SECRETS.exists():
        try:
            data = json.loads(SECRETS.read_text(encoding="utf-8"))
        except Exception:
            pass
    # Environment variables override file
    for key in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ELEVENLABS_API_KEY"):
        if os.environ.get(key):
            data[key] = os.environ[key]
    return data


def get_api_key(name: str) -> str:
    return str(_load_secrets().get(name, ""))


def status() -> dict:
    s = _load_secrets()
    return {
        "grok": bool(s.get("XAI_API_KEY")),
        "claude": bool(s.get("ANTHROPIC_API_KEY")),
        "chatgpt": bool(s.get("OPENAI_API_KEY")),
        "elevenlabs": bool(s.get("ELEVENLABS_API_KEY")),
    }


def ask_cloud(prompt: str, system: str = "") -> str:
    """Try available cloud providers in order. Returns a reply or a clear message."""
    s = _load_secrets()
    available = []
    if s.get("XAI_API_KEY"):
        available.append("grok")
    if s.get("ANTHROPIC_API_KEY"):
        available.append("claude")
    if s.get("OPENAI_API_KEY"):
        available.append("chatgpt")

    if not available:
        return (
            "Cloud models are not configured yet, Boss. "
            "Add API keys to secrets.json or environment variables "
            "(XAI_API_KEY, ANTHROPIC_API_KEY, OPENAI_API_KEY) when you have them. "
            "For now I am using the local model only."
        )

    # --- Placeholders: implement real calls once keys exist ---
    # Example shape (uncomment and fill when ready):
    #
    # if "grok" in available:
    #     import requests
    #     r = requests.post(
    #         "https://api.x.ai/v1/chat/completions",
    #         headers={"Authorization": f"Bearer {s['XAI_API_KEY']}"},
    #         json={"model": "grok-3", "messages": [
    #             {"role": "system", "content": system},
    #             {"role": "user", "content": prompt},
    #         ]},
    #         timeout=60,
    #     )
    #     return r.json()["choices"][0]["message"]["content"]
    #
    # Similar blocks for Anthropic and OpenAI.

    return (
        f"Cloud is ready for: {', '.join(available)}. "
        "The actual API calls are prepared in cloud.py — "
        "uncomment and adjust the provider blocks when you want to turn them on."
    )
