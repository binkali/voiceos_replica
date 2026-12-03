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
    wake_words: list[str] = field(default_factory=lambda: ["computer"])
    hotkey: str = "<ctrl>+<alt>+<space>"
    engine: str = "google"             # google | whisper
    whisper_model: str = ""            # empty = pick automatically from language
    language: str = "en-US"
    voice: str = ""
    speak_replies: bool = True
    sounds: bool = True
    follow_up_seconds: float = 6.0
    app_aliases: dict[str, str] = field(default_factory=dict)
    sites: dict[str, str] = field(default_factory=dict)
    commands: list[CustomCommand] = field(default_factory=list)
    path: Path | None = None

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

    for i, c in enumerate(data.get("commands", [])):
        phrases = c.get("phrases") or ([c["phrase"]] if "phrase" in c else [])
        if not phrases:
            raise ConfigError(f"{path}: command #{i + 1} has no 'phrases'")
        cfg.commands.append(CustomCommand(list(phrases), list(c.get("actions", [])), c.get("say", "")))

    if cfg.mode not in MODES:
        raise ConfigError(f"{path}: mode must be one of {', '.join(MODES)}")
    if cfg.engine not in ("google", "whisper"):
        raise ConfigError(f"{path}: engine must be 'google' or 'whisper'")
    return cfg
