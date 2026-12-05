"""User settings and custom commands, read from ~/.voiceos/config.toml."""
from __future__ import annotations

import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_DIR = Path.home() / ".voiceos"
CONFIG_PATH = CONFIG_DIR / "config.toml"
EXAMPLE_PATH = Path(__file__).with_name("config.example.toml")

MODES = ("wake", "always", "push")


@dataclass
class CustomCommand:
    phrases: list[str]
    actions: list[str] = field(default_factory=list)
    say: str = ""
    _patterns: list[re.Pattern] = field(default_factory=list, repr=False)

    def __post_init__(self):
        from .commands import normalize
        for phrase in self.phrases:
            # "translate {text}" -> r"translate (?P<text>.+)"
            parts = re.split(r"\{(\w+)\}", normalize(phrase))
            rx = "".join(re.escape(p) if i % 2 == 0 else f"(?P<{p}>.+)" for i, p in enumerate(parts))
            self._patterns.append(re.compile(rx))

    def match(self, normalized_text: str) -> dict | None:
        for rx in self._patterns:
            m = rx.fullmatch(normalized_text)
            if m:
                return m.groupdict()
        return None


@dataclass
class Config:
    mode: str = "wake"                 # wake | always | push
    wake_words: list[str] = field(default_factory=lambda: ["jarvis", "big j", "sniper", "lj"])
    hotkey: str = "<ctrl>+<alt>+<space>"
    engine: str = "whisper"            # whisper (offline) | google
    whisper_model: str = ""            # empty = pick automatically from language
    language: str = "en-US"
    voice: str = ""
    speak_replies: bool = True
    sounds: bool = True
    follow_up_seconds: float = 6.0
    conversation_seconds: float = 4.0  # after a reply, listen this long for a follow-up without the wake word
    vad: bool = True                   # use a voice-activity detector (webrtcvad) if it is installed
    end_of_speech_seconds: float = 1.2 # a pause this long means you've finished talking
    wait_for_more_seconds: float = 2.5 # sentence sounds unfinished ("open the…"): wait this long for the rest
    max_phrase_seconds: float = 30.0   # longest single request
    show_timings: bool = False         # print how long hearing, thinking and speaking took
    quick_answers: bool = True         # answer maths, conversions, time zones, weather… without the AI
    confirm_risky: bool = True         # ask before the AI locks, sleeps or force quits
    filler_phrase: str = "Let me check."  # said while looking something up; "" for silence
    app_aliases: dict[str, str] = field(default_factory=dict)
    sites: dict[str, str] = field(default_factory=dict)
    commands: list[CustomCommand] = field(default_factory=list)
    ai_enabled: bool = True
    ai_web_search: bool = True
    ai_gemini_key: str = ""            # or GEMINI_API_KEY, or the OS keychain (--set-key gemini)
    ai_gemini_model: str = "auto"      # "auto": newest stable Flash model the key may use
    ai_gemini_thinking: bool = False   # smarter but slower
    ai_gemini_function_calling: bool = True
    ai_gemini_audio: bool = True       # send the recording along, so misheard words don't matter
    ai_gemini_vision: bool = True      # "what is this" also looks at a screenshot of the spot
    tts_provider: str = "auto"         # auto (ElevenLabs when a key is set) | elevenlabs | system
    elevenlabs_api_key: str = ""       # or the ELEVENLABS_API_KEY environment variable
    elevenlabs_voice: str = ""
    elevenlabs_model: str = ""
    instant: list = field(default_factory=list)   # list[instant.InstantEntry]
    instant_refresh_minutes: float = 30
    path: Path | None = None

    @property
    def name(self) -> str:
        """What the assistant calls itself: the first wake word."""
        return self.wake_words[0].title() if self.wake_words else "Assistant"

    def match_custom(self, normalized_text: str):
        for cmd in self.commands:
            params = cmd.match(normalized_text)
            if params is not None:
                return cmd, params
        return None


class ConfigError(Exception):
    pass


def ensure_user_config() -> Path:
    """Create ~/.voiceos/config.toml from the example if it doesn't exist yet."""
    if not CONFIG_PATH.exists():
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy(EXAMPLE_PATH, CONFIG_PATH)
    return CONFIG_PATH


def _find_key(data, name: str) -> str:
    """A key pasted under the wrong [section] (or at the top of the file) still counts."""
    if isinstance(data, dict):
        if isinstance(data.get(name), str) and data[name].strip():
            return data[name]
        values = data.values()
    elif isinstance(data, list):
        values = data
    else:
        return ""
    for v in values:
        found = _find_key(v, name)
        if found:
            return found
    return ""


def load(path: Path | str | None = None) -> Config:
    path = Path(path) if path else CONFIG_PATH
    if not path.exists():
        return Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as e:
        raise ConfigError(f"{path}: {e}") from e

    cfg = Config(path=path)
    wake = data.get("wake_word", data.get("wake_words"))
    if wake is not None:
        cfg.wake_words = [wake] if isinstance(wake, str) else list(wake)
    for name in ("mode", "hotkey", "engine", "whisper_model", "language", "voice", "filler_phrase"):
        if name in data:
            setattr(cfg, name, str(data[name]))
    for name in ("speak_replies", "sounds", "vad", "show_timings", "quick_answers", "confirm_risky"):
        if name in data:
            setattr(cfg, name, bool(data[name]))
    for name in ("follow_up_seconds", "conversation_seconds", "end_of_speech_seconds",
                 "wait_for_more_seconds", "max_phrase_seconds"):
        if name in data:
            setattr(cfg, name, float(data[name]))
    cfg.app_aliases = {k.lower(): v for k, v in data.get("app_aliases", {}).items()}
    cfg.sites = {k.lower(): v for k, v in data.get("sites", {}).items()}

    ai = data.get("ai", {})
    cfg.ai_enabled = bool(ai.get("enabled", True))
    cfg.ai_web_search = bool(ai.get("web_search", True))
    cfg.ai_gemini_key = str(ai.get("gemini_api_key", ""))
    cfg.ai_gemini_model = str(ai.get("gemini_model", cfg.ai_gemini_model)) or cfg.ai_gemini_model
    cfg.ai_gemini_thinking = bool(ai.get("gemini_thinking", False))
    cfg.ai_gemini_function_calling = bool(ai.get("gemini_function_calling", True))
    cfg.ai_gemini_audio = bool(ai.get("gemini_audio", True))
    cfg.ai_gemini_vision = bool(ai.get("gemini_vision", True))

    speech = data.get("speech", {})
    cfg.tts_provider = str(speech.get("provider", cfg.tts_provider))
    cfg.elevenlabs_api_key = str(speech.get("elevenlabs_api_key", "") or _find_key(data, "elevenlabs_api_key"))
    cfg.elevenlabs_voice = str(speech.get("elevenlabs_voice", ""))
    cfg.elevenlabs_model = str(speech.get("elevenlabs_model", ""))

    from .instant import InstantEntry
    cfg.instant_refresh_minutes = float(data.get("instant_refresh_minutes", 30))
    for i, e in enumerate(data.get("instant", [])):
        if not e.get("phrases") or not (e.get("query") or e.get("source") in ("weather", "news")):
            raise ConfigError(f"{path}: instant answer #{i + 1} needs 'phrases' and a 'query' or 'source'")
        cfg.instant.append(InstantEntry(list(e["phrases"]), source=e.get("source", ""),
                                        query=e.get("query", ""), location=e.get("location", "")))

    for i, c in enumerate(data.get("commands", [])):
        phrases = c.get("phrases") or ([c["phrase"]] if "phrase" in c else [])
        if not phrases:
            raise ConfigError(f"{path}: command #{i + 1} has no 'phrases'")
        cfg.commands.append(CustomCommand(list(phrases), list(c.get("actions", [])), c.get("say", "")))

    if not 0.3 <= cfg.end_of_speech_seconds <= 5:
        raise ConfigError(f"{path}: end_of_speech_seconds must be between 0.3 and 5")
    if cfg.mode not in MODES:
        raise ConfigError(f"{path}: mode must be one of {', '.join(MODES)}")
    if cfg.engine not in ("google", "whisper"):
        raise ConfigError(f"{path}: engine must be 'google' or 'whisper'")
    if cfg.tts_provider not in ("auto", "elevenlabs", "system"):
        raise ConfigError(f"{path}: [speech] provider must be 'auto', 'elevenlabs' or 'system'")
    return cfg
