"""API keys: environment variable, then config file, then the OS keychain.

Every key is optional. VoiceOS starts without any key and uses whatever is
available; add a key later in any of these places and say "reload config":
  - environment variable (e.g. GEMINI_API_KEY)
  - ~/.voiceos/config.toml
  - the OS keychain: `python -m voiceos --set-key gemini` (needs `pip install keyring`)
"""
from __future__ import annotations

import os

SERVICE = "voiceos"
ENV_VARS = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "elevenlabs": ("ELEVENLABS_API_KEY",),
}
NAMES = tuple(ENV_VARS)


def _keyring():
    try:
        import keyring
        return keyring
    except Exception:
        return None


def has_keyring() -> bool:
    return _keyring() is not None


def get(name: str, config_value: str = "") -> str:
    for var in ENV_VARS.get(name, ()):
        if os.environ.get(var):
            return os.environ[var].strip()
    if config_value and config_value.strip():
        return config_value.strip()
    kr = _keyring()
    if kr is not None:
        try:
            return (kr.get_password(SERVICE, name) or "").strip()
        except Exception:
            return ""
    return ""


def store(name: str, value: str) -> None:
    """Save a key in the OS keychain. Raises RuntimeError if keyring isn't installed."""
    kr = _keyring()
    if kr is None:
        raise RuntimeError("the keyring package isn't installed (pip install keyring)")
    if value:
        kr.set_password(SERVICE, name, value)
    else:
        try:
            kr.delete_password(SERVICE, name)
        except Exception:
            pass
