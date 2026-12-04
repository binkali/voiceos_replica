"""`python -m voiceos --doctor`: checks everything VoiceOS needs and says what to fix."""
from __future__ import annotations

import platform
import sys
import time
import urllib.error

from . import ai as ai_mod
from . import config as config_mod
from . import keys, net

OK, WARN, FAIL = "✅", "⚠️ ", "❌"


class Report:
    def __init__(self):
        self.failed = 0

    def line(self, mark: str, what: str, detail: str = "") -> None:
        if mark == FAIL:
            self.failed += 1
        print(f"{mark} {what}" + (f": {detail}" if detail else ""))


def _check_mic(r: Report, device) -> None:
    try:
        import numpy as np
        import sounddevice as sd
        info = sd.query_devices(device, "input")
        with sd.InputStream(samplerate=16000, channels=1, dtype="int16", device=device) as stream:
            block, _ = stream.read(4800)
        level = float(np.sqrt(np.mean(block.astype(np.float32) ** 2)))
        if level == 0:
            r.line(WARN, f"Microphone '{info['name']}'", "it records only silence. On a Mac, allow your "
                   "terminal under System Settings → Privacy & Security → Microphone")
        else:
            r.line(OK, f"Microphone '{info['name']}'", f"works (noise level {level:.0f})")
    except Exception as e:
        r.line(FAIL, "Microphone", str(e))


def _check_speech(r: Report, cfg) -> None:
    if cfg.engine == "whisper":
        try:
            import pywhispercpp  # noqa: F401
            r.line(OK, "Speech recognition", "offline Whisper is installed")
        except ImportError:
            r.line(FAIL, "Speech recognition", "pip install pywhispercpp (or set engine = \"google\")")
    else:
        try:
            import speech_recognition  # noqa: F401
            r.line(OK, "Speech recognition", "Google Web Speech (needs internet)")
        except ImportError:
            r.line(FAIL, "Speech recognition", "pip install SpeechRecognition")
    try:
        import webrtcvad  # noqa: F401
        r.line(OK, "Voice activity detection", "webrtcvad is installed")
    except ImportError:
        r.line(WARN, "Voice activity detection", "optional: pip install webrtcvad-wheels")


def _check_mac_permissions(r: Report) -> None:
    if sys.platform != "darwin":
        return
    try:
        from ApplicationServices import AXIsProcessTrusted
        if AXIsProcessTrusted():
            r.line(OK, "Accessibility permission", "granted (needed for 'what is this')")
        else:
            r.line(WARN, "Accessibility permission", "not granted: System Settings → Privacy & Security → "
                   "Accessibility → add your terminal app (needed for 'what is this' and the hotkey)")
    except ImportError:
        r.line(WARN, "Accessibility permission", "can't check: pip install pyobjc-framework-ApplicationServices")
    try:
        import Quartz
        if Quartz.CGPreflightScreenCaptureAccess():
            r.line(OK, "Screen Recording permission", "granted (Gemini can look at what you point at)")
        else:
            r.line(WARN, "Screen Recording permission", "not granted: optional, lets Gemini see what you point "
                   "at. System Settings → Privacy & Security → Screen & System Audio Recording")
    except Exception:
        pass


def _check_ai(r: Report, cfg) -> None:
    if not cfg.ai_enabled:
        r.line(WARN, "AI", "turned off in the config ([ai] enabled = false)")
        return
    gemini_key = ai_mod.gemini_key_from(cfg.ai_gemini_key)
    if gemini_key:
        try:
            t0 = time.monotonic()
            net.get_json(f"{ai_mod.GEMINI_BASE}{cfg.ai_gemini_model}", {"x-goog-api-key": gemini_key}, timeout=8)
            r.line(OK, "Gemini", f"key works, model {cfg.ai_gemini_model} ({(time.monotonic() - t0) * 1000:.0f} ms)")
        except urllib.error.HTTPError as e:
            what = {400: "the key is invalid", 403: "the key was rejected",
                    404: f"model {cfg.ai_gemini_model} not found (check gemini_model)"}.get(e.code, f"HTTP {e.code}")
            r.line(FAIL if cfg.ai_provider == "gemini" else WARN, "Gemini", what)
        except OSError as e:
            r.line(WARN, "Gemini", f"couldn't reach Google: {e}")
    else:
        mark = WARN if cfg.ai_provider == "gemini" else OK
        r.line(mark, "Gemini", "no API key yet (optional). Get one at https://aistudio.google.com/apikey and run: "
               "python -m voiceos --set-key gemini")
    ollama = ai_mod.OllamaBackend(cfg.ai_ollama_model, cfg.ai_ollama_url)
    if ollama.available():
        r.line(OK, "Ollama", f"running with {cfg.ai_ollama_model}")
    else:
        r.line(WARN if cfg.ai_provider == "ollama" else OK, "Ollama",
               f"not running or {cfg.ai_ollama_model} not pulled (optional)")
    if ai_mod.api_key_from(cfg.ai_api_key):
        r.line(OK, "OpenRouter", "key set")
    backend = ai_mod.make_backend(
        cfg.ai_provider, ollama_model=cfg.ai_ollama_model, ollama_url=cfg.ai_ollama_url,
        openrouter_key=ai_mod.api_key_from(cfg.ai_api_key), gemini_key=gemini_key,
        gemini_model=cfg.ai_gemini_model)
    if backend:
        r.line(OK, "AI in use", f"{backend.name}" + ("" if backend.name == cfg.ai_provider
                                                    else f" (instead of {cfg.ai_provider})"))
    else:
        r.line(FAIL, "AI in use", "none available: add a Gemini key, start Ollama, or add an OpenRouter key")


def _check_web(r: Report) -> None:
    from . import websearch
    t0 = time.monotonic()
    results = websearch.search("eiffel tower height")
    ms = (time.monotonic() - t0) * 1000
    if results:
        r.line(OK, "Web search", f"{len(results)} results in {ms:.0f} ms")
    else:
        r.line(WARN, "Web search", "no results (offline, or ddgs and Wikipedia are blocked)")
    try:
        websearch.weather("", timeout=6)
        r.line(OK, "Weather", "wttr.in reachable")
    except Exception as e:
        r.line(WARN, "Weather", f"wttr.in unreachable: {e}")


def _check_rest(r: Report, cfg) -> None:
    if cfg.tts_provider == "elevenlabs":
        has = bool(keys.get("elevenlabs", cfg.elevenlabs_api_key))
        r.line(OK if has else WARN, "ElevenLabs voice", "key set" if has else "no key: the system voice is used")
    r.line(OK if keys.has_keyring() else WARN, "Keychain storage for API keys",
           "available" if keys.has_keyring() else "optional: pip install keyring")
    try:
        import pynput  # noqa: F401
        r.line(OK, "Hotkey / typing", "pynput is installed")
    except ImportError:
        r.line(FAIL, "Hotkey / typing", "pip install pynput")


def run_doctor(cfg, device=None) -> int:
    print(f"VoiceOS check-up on {platform.system()} {platform.release()}, Python {platform.python_version()}")
    print(f"Config: {cfg.path or 'none yet (' + str(config_mod.CONFIG_PATH) + ')'}\n")
    r = Report()
    if isinstance(device, str) and device.isdigit():
        device = int(device)
    _check_mic(r, device)
    _check_speech(r, cfg)
    _check_mac_permissions(r)
    _check_ai(r, cfg)
    _check_web(r)
    _check_rest(r, cfg)
    print("\nAll good!" if not r.failed else f"\n{r.failed} problem{'s' if r.failed != 1 else ''} to fix.")
    return 1 if r.failed else 0
