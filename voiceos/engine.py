"""The listening loop: mic -> speech-to-text -> wake word -> assistant -> spoken reply.

Shared by the terminal mode and the tray app. Runs `run()` on a worker thread;
`trigger()` (the push-to-talk hotkey) and `set_mode()` may be called from any thread.
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from typing import Callable

from .assistant import Assistant
from .listener import Listener
from .speaker import Speaker

# States reported to the UI
IDLE, LISTENING, ACTIVE, THINKING, SPEAKING, ERROR = (
    "idle", "listening", "active", "thinking", "speaking", "error")


def strip_wake_word(text: str, wake_words: list[str]) -> tuple[bool, str]:
    """('Hey computer, open Safari', ['computer']) -> (True, 'open Safari')"""
    t = text.strip()
    for w in sorted(wake_words, key=len, reverse=True):
        words = r"\W+".join(map(re.escape, w.split()))
        m = re.match(rf"^\W*(?:(?:hey|hi|ok|okay|yo)\W+)?{words}\b\W*(.*)$", t, re.I | re.S)
        if m:
            return True, m.group(1).strip()
    return False, t


def chime(kind: str = "start") -> None:
    """Short non-blocking sound so you know the assistant is listening."""
    try:
        if sys.platform == "darwin":
            sound = {"start": "Tink", "end": "Pop", "error": "Basso"}.get(kind, "Tink")
            subprocess.Popen(["afplay", f"/System/Library/Sounds/{sound}.aiff"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform.startswith("win"):
            import winsound
            flag = winsound.MB_ICONHAND if kind == "error" else winsound.MB_OK
            winsound.MessageBeep(flag)
    except Exception:
        pass


class Engine:
    def __init__(self, assistant: Assistant, listener: Listener, stt, speaker: Speaker,
                 mode: str = "wake", wake_words: list[str] | None = None,
                 sounds: bool = True, follow_up_s: float = 6.0,
                 on_state: Callable[[str, str], None] | None = None):
        self.assistant = assistant
        self.listener = listener
        self.stt = stt
        self.speaker = speaker
        self.mode = mode
        self.wake_words = wake_words or ["computer"]
        self.sounds = sounds
        self.follow_up_s = follow_up_s
        self.on_state = on_state or (lambda state, detail: None)
        self._trigger = threading.Event()
        self._stop = threading.Event()
        self._mode_changed = threading.Event()

    # --- control (thread-safe) ----------------------------------------------
    def trigger(self) -> None:
        """Push-to-talk: listen for one command right now, no wake word needed."""
        self._trigger.set()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._mode_changed.set()

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set() or not self.assistant.running

    # --- loop --------------------------------------------------------------------
    def _state(self, state: str, detail: str = "") -> None:
        try:
            self.on_state(state, detail)
        except Exception:
            pass

    def _interrupted(self) -> bool:
        return self._stop.is_set() or self._trigger.is_set() or self._mode_changed.is_set()

    def _hear(self, timeout_s: float | None = None, abort=None) -> str | None:
        pcm = self.listener.record_phrase(timeout_s=timeout_s, abort=abort)
        if not pcm:
            return None
        self._state(THINKING)
        try:
            return self.stt.transcribe(pcm)
        except ConnectionError as e:
            print(f"⚠️  {e}")
            self._state(ERROR, str(e))
            time.sleep(1)
            return None

    def _respond(self, command_text: str) -> None:
        print(f"🎤 {command_text}")
        self._state(THINKING, command_text)
        reply = self.assistant.handle_text(command_text)
        if reply:
            self._state(SPEAKING, reply)
            self.speaker.say(reply)
        else:
            print("   (no command recognised)")
            if self.sounds:
                chime("error")
        self.assistant.run_after_reply()

    def _push_to_talk(self) -> None:
        self._trigger.clear()
        self._state(ACTIVE, "Listening for a command…")
        if self.sounds:
            chime("start")
        text = self._hear(timeout_s=self.follow_up_s, abort=self._stop.is_set)
        if text:
            # saying the wake word anyway is fine
            _, rest = strip_wake_word(text, self.wake_words)
            self._respond(rest or text)
        elif self.sounds:
            chime("end")

    def run(self) -> None:
        while not self.stopped:
            self._mode_changed.clear()
            if self._trigger.is_set():
                self._push_to_talk()
                continue
            if self.mode == "push":
                self._state(IDLE, "Press the hotkey to talk")
                self._trigger.wait(timeout=0.25)
                continue

            self._state(LISTENING, "Say the wake word…" if self.mode == "wake" else "Listening…")
            text = self._hear(abort=self._interrupted)
            if not text or self.stopped:
                continue

            if self.mode == "always":
                _, rest = strip_wake_word(text, self.wake_words)
                self._respond(rest or text)
                continue

            woke, rest = strip_wake_word(text, self.wake_words)
            if not woke:
                print(f"   (ignored, no wake word: {text!r})")
                continue
            if rest:
                self._respond(rest)
            else:
                # Just the wake word: wait for the command as a follow-up.
                self._trigger.set()
        self._state(IDLE, "Stopped")
