"""`python -m voiceos --doctor`: checks everything VoiceOS needs and says what to fix."""
from __future__ import annotations

import platform
import sys
import time

from . import ai as ai_mod
from . import config as config_mod
from . import keys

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
            where = ("On a Mac, allow your terminal under System Settings → Privacy & Security → Microphone"
                     if sys.platform == "darwin" else "Check that it isn't muted in your sound settings")
            r.line(WARN, f"Microphone '{info['name']}'", f"it records only silence. {where}")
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


def _check_linux(r: Report) -> None:
    """Linux desktops differ: say which helper programs were found and what is missing."""
    if not sys.platform.startswith("linux"):
        return
    from .linuxsupport import desktop_name, is_wayland, which, x11_usable
    session = "Wayland" if is_wayland() else ("X11" if x11_usable() else "no graphical session found")
    r.line(OK, "Desktop", f"{desktop_name() or 'unknown'} on {session}")

    def tool(what: str, names: tuple[str, ...], install: str, mark: str = WARN) -> None:
        found = which(*names)
        r.line(OK if found else mark, what, f"uses {found}" if found else f"not found: install {install}")

    tool("System voice", ("spd-say", "espeak-ng", "espeak", "festival"),
         "speech-dispatcher or espeak-ng (or add an ElevenLabs key)")
    tool("Volume control", ("wpctl", "pactl", "amixer"), "wireplumber, pulseaudio-utils or alsa-utils")
    tool("Media keys", ("playerctl", "gdbus"), "playerctl")
    tool("Clipboard", (("wl-paste", "xclip", "xsel") if is_wayland() else ("xclip", "xsel")),
         "wl-clipboard" if is_wayland() else "xclip")
    tool("Screenshots", ("spectacle", "gnome-screenshot", "grim", "xfce4-screenshooter") if is_wayland()
         else ("scrot", "maim", "import", "gnome-screenshot", "spectacle", "xfce4-screenshooter"),
         "your desktop's screenshot tool (gnome-screenshot, spectacle, grim) or scrot")
    tool("Typing (dictation)", ("wtype", "ydotool") if is_wayland() else ("xdotool",),
         "wtype (Sway/Hyprland) or ydotool (GNOME/KDE)" if is_wayland() else "xdotool")
    tool("Notifications", ("notify-send", "gdbus"), "libnotify-bin")
    tool("Opening apps", ("gio", "gtk-launch"), "libglib2.0-bin")
    try:
        import gi
        try:
            gi.require_version("AyatanaAppIndicator3", "0.1")
        except ValueError:
            gi.require_version("AppIndicator3", "0.1")
        r.line(OK, "Tray icon (--tray)", "AppIndicator is available")
    except ImportError:
        r.line(WARN, "Tray icon (--tray)", "PyGObject not found: sudo apt install python3-gi, and create the venv "
               "with --system-site-packages (the terminal mode works without it)")
    except ValueError:
        r.line(WARN, "Tray icon (--tray)", "AppIndicator not found: sudo apt install gir1.2-ayatanaappindicator3-0.1 "
               "(Fedora: libayatana-appindicator-gtk3); GNOME also needs the AppIndicator extension")
    from .trigger import shortcut_command
    if is_wayland():
        r.line(WARN, "Push-to-talk hotkey", "Wayland doesn't let apps watch the keyboard: add a keyboard shortcut "
               f"in your desktop's settings that runs `{shortcut_command()}`")
    else:
        try:
            import pynput  # noqa: F401
            r.line(OK, "Push-to-talk hotkey", "pynput is installed")
        except ImportError:
            r.line(WARN, "Push-to-talk hotkey", "add a desktop keyboard shortcut that runs "
                   f"`{shortcut_command()}` (or: sudo apt install python3-dev; pip install pynput)")


def _check_ai(r: Report, cfg) -> None:
    if not cfg.ai_enabled:
        r.line(WARN, "AI", "turned off in the config ([ai] enabled = false)")
        return
    gemini_key = ai_mod.gemini_key_from(cfg.ai_gemini_key)
    if gemini_key:
        # A real (tiny) request: only that shows whether the model still answers for this key.
        backend = ai_mod.GeminiBackend(gemini_key, cfg.ai_gemini_model, function_calling=False)
        try:
            t0 = time.monotonic()
            reply = backend.chat([{"role": "user", "content": "Reply with just: OK"}], json_mode=False)
            ms = (time.monotonic() - t0) * 1000
            said = (reply.get("content") or "").strip()[:20]
            if backend._switched:
                r.line(WARN, "Gemini", f"model {cfg.ai_gemini_model} isn't available any more; VoiceOS uses "
                       f"{backend.model} instead. Set gemini_model = \"auto\" in your config")
            else:
                r.line(OK, "Gemini", f"answers with model {backend.model} ({ms:.0f} ms, said {said!r})")
        except ai_mod.AIError as e:
            r.line(FAIL, "Gemini", str(e))
    else:
        r.line(WARN, "Gemini", "no API key yet, so the AI is off. Get one at https://aistudio.google.com/apikey "
               f"and put it in gemini_api_key under [ai] in {config_mod.CONFIG_PATH}")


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
    from .speaker import Speaker, choose_voice
    key = keys.get("elevenlabs", cfg.elevenlabs_api_key)
    provider, hint = choose_voice(cfg.tts_provider, key)
    if provider == "elevenlabs":
        sp = Speaker(provider=provider, eleven_key=key, eleven_voice=cfg.elevenlabs_voice,
                     eleven_model=cfg.elevenlabs_model)
        problem = sp.check_elevenlabs()
        if problem:
            r.line(FAIL, "Voice", f"ElevenLabs doesn't work: {problem}. The system voice is used instead.")
        else:
            r.line(WARN if hint else OK, "Voice", hint or "ElevenLabs works")
    elif hint:
        r.line(WARN, "Voice", hint)
    else:
        r.line(OK, "Voice", "built-in system voice (no ElevenLabs key found)")
    r.line(OK if keys.has_keyring() else WARN, "Keychain storage for API keys",
           "available" if keys.has_keyring() else "optional: pip install keyring")
    if not sys.platform.startswith("linux"):  # (Linux: see _check_linux)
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
    _check_linux(r)
    _check_ai(r, cfg)
    _check_web(r)
    _check_rest(r, cfg)
    print("\nAll good!" if not r.failed else f"\n{r.failed} problem{'s' if r.failed != 1 else ''} to fix.")
    return 1 if r.failed else 0
