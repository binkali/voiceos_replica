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
    app_aliases: dict[str, str] = field(default_factory=dict)
    sites: dict[str, str] = field(default_factory=dict)
    commands: list[CustomCommand] = field(default_factory=list)
    ai_enabled: bool = True
    ai_provider: str = "ollama"        # ollama (local) | openrouter
    ai_ollama_model: str = "gemma3:4b"
    ai_ollama_url: str = "http://localhost:11434"
    ai_api_key: str = ""               # OpenRouter key, or the OPENROUTER_API_KEY environment variable
    ai_reasoning: bool = True
    ai_web_search: bool = True
    tts_provider: str = "system"       # elevenlabs | system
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
    for name in ("mode", "hotkey", "engine", "whisper_model", "language", "voice"):
        if name in data:
            setattr(cfg, name, str(data[name]))
    for name in ("speak_replies", "sounds"):
        if name in data:
            setattr(cfg, name, bool(data[name]))
    if "follow_up_seconds" in data:
        cfg.follow_up_seconds = float(data["follow_up_seconds"])
    cfg.app_aliases = {k.lower(): v for k, v in data.get("app_aliases", {}).items()}
    cfg.sites = {k.lower(): v for k, v in data.get("sites", {}).items()}

    ai = data.get("ai", {})
    cfg.ai_enabled = bool(ai.get("enabled", True))
    cfg.ai_provider = str(ai.get("provider", cfg.ai_provider))
    cfg.ai_ollama_model = str(ai.get("ollama_model", cfg.ai_ollama_model))
    cfg.ai_ollama_url = str(ai.get("ollama_url", cfg.ai_ollama_url))
    cfg.ai_api_key = str(ai.get("api_key", ""))
    cfg.ai_reasoning = bool(ai.get("reasoning", True))
    cfg.ai_web_search = bool(ai.get("web_search", True))

    speech = data.get("speech", {})
    cfg.tts_provider = str(speech.get("provider", cfg.tts_provider))
    cfg.elevenlabs_api_key = str(speech.get("elevenlabs_api_key", ""))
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

    if cfg.mode not in MODES:
        raise ConfigError(f"{path}: mode must be one of {', '.join(MODES)}")
    if cfg.engine not in ("google", "whisper"):
        raise ConfigError(f"{path}: engine must be 'google' or 'whisper'")
    if cfg.ai_provider not in ("ollama", "openrouter"):
        raise ConfigError(f"{path}: [ai] provider must be 'ollama' or 'openrouter'")
    if cfg.tts_provider not in ("elevenlabs", "system"):
        raise ConfigError(f"{path}: [speech] provider must be 'elevenlabs' or 'system'")
    return cfg
