"""Menu-bar (macOS) / system-tray (Windows) icon with a push-to-talk hotkey.

The icon color shows what the assistant is doing:
    grey  = idle (push-to-talk mode)     blue   = listening for the wake word
    green = listening for a command      orange = thinking / speaking
    red   = error
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading

from PIL import Image, ImageDraw
import pystray
from pystray import Menu, MenuItem

from . import config as config_mod
from .engine import ACTIVE, ERROR, IDLE, LISTENING, SPEAKING, THINKING, Engine

COLORS = {
    IDLE: (140, 140, 140), LISTENING: (52, 120, 246), ACTIVE: (40, 180, 80),
    THINKING: (245, 150, 30), SPEAKING: (245, 150, 30), ERROR: (220, 50, 50),
}
MODE_LABELS = {"wake": "Wake word", "always": "Always listening", "push": "Push-to-talk only"}


def mic_icon(color: tuple[int, int, int], size: int = 64) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 64
    d.rounded_rectangle([22 * s, 6 * s, 42 * s, 38 * s], radius=10 * s, fill=color)        # capsule
    d.arc([14 * s, 18 * s, 50 * s, 46 * s], start=0, end=180, fill=color, width=round(4 * s))  # cradle
    d.line([32 * s, 46 * s, 32 * s, 55 * s], fill=color, width=round(4 * s))               # stand
    d.line([22 * s, 56 * s, 42 * s, 56 * s], fill=color, width=round(4 * s))               # base
    return img


def _on_main_thread(fn):
    """macOS UI changes must happen on the main thread."""
    if sys.platform == "darwin":
        try:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(fn)
            return
        except ImportError:
            pass
    fn()


def open_file(path) -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-t", str(path)])  # default text editor
    elif sys.platform.startswith("win"):
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])


def run_tray(engine: Engine, hotkey: str, speaker) -> None:
    state = {"name": IDLE, "detail": "Starting…"}
    icons = {k: mic_icon(c) for k, c in COLORS.items()}

    icon = pystray.Icon("voiceos", icons[IDLE], "VoiceOS")

    def on_state(name: str, detail: str) -> None:
        state["name"], state["detail"] = name, detail or state["detail"]

        def update():
            icon.icon = icons.get(name, icons[IDLE])
            icon.title = f"VoiceOS: {state['detail']}"
            icon.update_menu()
        _on_main_thread(update)

    engine.on_state = on_state

    # --- menu actions -----------------------------------------------------------
    def set_mode(mode):
        def action(_icon, _item):
            engine.set_mode(mode)
        return action

    def toggle_replies(_icon, _item):
        speaker.enabled = not speaker.enabled

    def edit_config(_icon, _item):
        open_file(config_mod.ensure_user_config())

    def reload_config(_icon, _item):
        if not engine.assistant.cfg.path:
            engine.assistant.cfg.path = config_mod.ensure_user_config()
        threading.Thread(target=lambda: speaker.say(engine.assistant.handle_text("reload config")),
                         daemon=True).start()

    assistant = engine.assistant

    def switch_ai(provider):
        def action(_icon, _item):
            def work():
                now = assistant.switch_ai(provider)
                note = assistant.ai_note()
                print(f"AI: {now}" + (f"  ⚠️  {note}" if note else ""))
                if provider == "gemini" and note:
                    speaker.say("Gemini has no API key yet. Add it in the config and reload.")
                else:
                    speaker.say("AI is off." if now == "off" else f"Now using {now.split(' (')[0].title()}.")
                _on_main_thread(icon.update_menu)
            threading.Thread(target=work, daemon=True).start()
        return action

    def ai_checked(provider):
        if provider == "off":
            return lambda _: not assistant.cfg.ai_enabled
        return lambda _: assistant.cfg.ai_enabled and assistant.cfg.ai_provider == provider

    def quit_app(_icon, _item):
        engine.stop()
        icon.stop()

    hotkey_label = hotkey.replace("<", "").replace(">", "").replace("+", " + ").title()
    icon.menu = Menu(
        MenuItem(lambda _: state["detail"][:60], None, enabled=False),
        Menu.SEPARATOR,
        MenuItem(f"Talk now   ({hotkey_label})", lambda *_: engine.trigger(), default=True),
        MenuItem("Mode", Menu(*[
            MenuItem(label, set_mode(mode), checked=lambda _, m=mode: engine.mode == m, radio=True)
            for mode, label in MODE_LABELS.items()
        ])),
        MenuItem("Speak replies", toggle_replies, checked=lambda _: speaker.enabled),
        MenuItem("AI", Menu(
            MenuItem(lambda _: f"In use: {assistant.describe_ai()}", None, enabled=False),
            Menu.SEPARATOR,
            MenuItem("Gemini (API key)", switch_ai("gemini"), checked=ai_checked("gemini"), radio=True),
            MenuItem("Ollama (local)", switch_ai("ollama"), checked=ai_checked("ollama"), radio=True),
            MenuItem("OpenRouter", switch_ai("openrouter"), checked=ai_checked("openrouter"), radio=True),
            MenuItem("Off", switch_ai("off"), checked=ai_checked("off"), radio=True),
            Menu.SEPARATOR,
            MenuItem("Add an API key…", edit_config),
        )),
        Menu.SEPARATOR,
        MenuItem("Edit custom commands…", edit_config),
        MenuItem("Reload config", reload_config),
        Menu.SEPARATOR,
        MenuItem("Quit VoiceOS", quit_app),
    )

    # --- background pieces --------------------------------------------------------
    hotkeys = None
    try:
        from pynput import keyboard
        hotkeys = keyboard.GlobalHotKeys({hotkey: engine.trigger})
        hotkeys.start()
    except Exception as e:  # bad hotkey string or missing permission
        print(f"⚠️  Hotkey {hotkey!r} not available: {e}")

    def worker():
        try:
            engine.run()
        finally:
            _on_main_thread(icon.stop)  # e.g. after "goodbye"

    def setup(ic):
        ic.visible = True
        threading.Thread(target=worker, daemon=True).start()

    try:
        icon.run(setup=setup)  # blocks; must be on the main thread on macOS
    finally:
        engine.stop()
        if hotkeys:
            hotkeys.stop()
