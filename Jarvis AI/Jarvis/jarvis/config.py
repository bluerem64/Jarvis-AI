"""Settings. Preferences live in data/settings.json; API keys do not.

Keys are kept in Windows Credential Manager (via keyring), so they are never
written to a plain-text file in this folder.
"""

import json
import logging
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import keyring

from .mouse import STYLES

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SETTINGS_FILE = DATA / "settings.json"

log = logging.getLogger("jarvis")

# What Jarvis runs on
CONNECTIONS = {
    "claude_plan": "Claude, on my Claude plan",
    "claude_api": "Claude, with an API key",
    "gemini": "Gemini, with an API key",
}
KEY_PROVIDER = {"claude_api": "anthropic", "gemini": "gemini"}  # connection -> whose key it needs

# id -> (label, input, output, cache read) in US dollars per million tokens
MODELS = {
    "claude-opus-5-6": ("Opus 5.6 (smartest)", 4.00, 20.00, 0.20),
    "claude-sonnet-5-6": ("Sonnet 5.6 (uses half as much)", 2.00, 10.00, 0.10),
    "claude-haiku-5-5": ("Haiku 5.5 (uses the least)", 0.10, 0.50, 0.01),
}
GEMINI_MODELS = {
    "gemini-helium": ("Gemini Helium (recommended)", 1.50, 7.50, 0.075),
    "gemini-4-carbon": ("Gemini Carbon (smartest, no free tier)", 4.00, 20.00, 0.20),
    "gemini-3.5-flash-lite": ("Gemini 3.5 Flash-Lite (cheapest)", 0.30, 2.50, 0.03),
}
EFFORTS = {"low": "Quick", "medium": "Balanced", "high": "Careful"}
SPEEDS = {"deliberate": "Deliberate", "balanced": "Balanced", "fast": "Fast"}
VOICE_MODELS = {
    "small.en": "English, accurate (480 MB)",
    "base.en": "English, faster (145 MB)",
    "small": "Any language (480 MB)",
}

SPOKEN_VOICES = {
    "bm_george": "George (British)",
    "bm_fable": "Fable (British)",
    "bm_lewis": "Lewis (British)",
    "bm_daniel": "Daniel (British)",
    "bf_emma": "Emma (British)",
    "am_michael": "Michael (American)",
    "am_fenrir": "Fenrir (American)",
    "af_heart": "Heart (American)",
}


@dataclass
class Settings:
    connection: str = "claude_plan"
    model: str = "claude-opus-5-6"
    gemini_model: str = "gemini-helium"
    effort: str = "medium"
    action_speed: str = "balanced"
    custom_instructions: str = ""  # also holds what the person approved for Jarvis to remember
    address: str = ""  # what Jarvis calls the person
    hotkey: str = "Ctrl+Space"
    always_listen: bool = True  # wait for the name all the time, also while hidden
    voice_model: str = "small.en"
    speak_replies: bool = False  # turning it on downloads the voice once
    speak_voice: str = "bm_george"
    auto_continue: bool = False  # confirmations proceed by themselves after 5 s
    pause_every_usd: float = 1.0
    text_color: str = "#EAF2F5"
    background_color: str = "#11181D"
    mouse_style: str = "halo"  # the light around the mouse while Jarvis works
    mouse_color: str = ""  # empty for the style's own colours

    @classmethod
    def load(cls) -> "Settings":
        try:
            raw = json.loads(SETTINGS_FILE.read_text("utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError):
            log.exception("Could not read settings; using defaults")
            return cls()
        known = {f.name for f in fields(cls)}
        settings = cls(**{k: v for k, v in raw.items() if k in known})
        for name, allowed in (
            ("connection", CONNECTIONS),
            ("model", MODELS),
            ("gemini_model", GEMINI_MODELS),
            ("effort", EFFORTS),
            ("action_speed", SPEEDS),
            ("voice_model", VOICE_MODELS),
            ("speak_voice", SPOKEN_VOICES),
            ("mouse_style", STYLES),
        ):
            if getattr(settings, name) not in allowed:
                setattr(settings, name, getattr(cls, name))
        return settings

    def save(self) -> None:
        DATA.mkdir(exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(asdict(self), indent=2), "utf-8")


# One entry per provider, so the keys sit side by side.
def get_api_key(provider: str) -> str:
    saved = keyring.get_password("Jarvis", f"{provider}_api_key")
    return saved or os.environ.get(f"{provider.upper()}_API_KEY", "")


def set_api_key(key: str, provider: str) -> None:
    keyring.set_password("Jarvis", f"{provider}_api_key", key.strip())
