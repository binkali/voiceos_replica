"""The listening loop: mic -> speech-to-text -> wake word -> assistant -> spoken reply.

Shared by the terminal mode and the tray app. Runs `run()` on a worker thread;
`trigger()` (the push-to-talk hotkey) and `set_mode()` may be called from any thread.

Extras: the hotkey interrupts a reply that is being spoken (barge-in); after a
reply the assistant keeps listening for a few seconds for a follow-up without
the wake word (conversation mode); streamed AI answers are spoken sentence by
sentence; risky AI actions are confirmed by voice.
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
from pathlib import Path
import time
from typing import Callable

from .assistant import Assistant
from .commands import is_yes
from .listener import Listener
from .speaker import Speaker

GAP = bytes(int(0.2 * 16000) * 2)  # 0.2 s of silence between two pieces of one sentence

# States reported to the UI
IDLE, LISTENING, ACTIVE, THINKING, SPEAKING, ERROR = (
    "idle", "listening", "active", "thinking", "speaking", "error")


# How speech recognition may write a spoken letter ("LJ" -> "el jay", "Big J" -> "big jay")
LETTER_NAMES = {
    "a": "a|ay", "b": "b|bee|be", "c": "c|see|sea|cee", "d": "d|dee", "e": "e", "f": "f|ef|eff",
    "g": "g|gee", "h": "h|aitch", "i": "i|eye", "j": "j|jay|jey", "k": "k|kay|cay", "l": "l|el|elle|ell",
    "m": "m|em", "n": "n|en", "o": "o|oh", "p": "p|pee", "q": "q|queue|cue", "r": "r|are|ar",
    "s": "s|es|ess", "t": "t|tee|tea", "u": "u|you", "v": "v|vee", "w": "w|double u", "x": "x|ex",
    "y": "y|why", "z": "z|zed|zee",
}


def _token_pattern(token: str) -> str:
    """'lj' (spoken letters) -> matches LJ / L J / el jay;  'jarvis' -> 'jarvis'."""
    token = token.lower()
    is_letters = token.isalpha() and (len(token) == 1 or (len(token) <= 3 and not re.search(r"[aeiouy]", token)))
    if not is_letters:
        return re.escape(token)
    spelled = r"\W*".join(f"(?:{LETTER_NAMES[c]})" for c in token)
    return f"(?:{re.escape(token)}|{spelled})"


def wake_pattern(wake_word: str) -> str:
    return r"\W+".join(_token_pattern(t) for t in wake_word.split())


def strip_wake_word(text: str, wake_words: list[str]) -> tuple[bool, str]:
    """('Hey Jarvis, open Safari', ['jarvis']) -> (True, 'open Safari')"""
    t = text.strip()
    t = re.sub(r"(?<=\b[A-Za-z])\.", "", t)  # "L.J." -> "LJ", "Big J." -> "Big J"
    for w in sorted(wake_words, key=len, reverse=True):
        m = re.match(rf"^\W*(?:(?:hey|hi|ok|okay|yo)\W+)?{wake_pattern(w)}\b\W*(.*)$", t, re.I | re.S)
        if m:
            return True, m.group(1).strip()
    return False, text.strip()


# A sentence that ends on one of these words isn't finished yet ("open the …", "and …").
_UNFINISHED_WORDS = {
    "and", "or", "but", "so", "because", "then", "also", "plus", "if", "when", "while", "than",
    "the", "a", "an", "my", "your", "his", "her", "their", "our", "its", "this", "that", "these",
    "those", "some", "any", "to", "of", "for", "with", "in", "on", "at", "from", "about", "into",
    "by", "like", "is", "are", "was", "what", "which", "who", "where", "how", "why", "um", "uh",
    "uhm", "erm", "er", "hmm", "please", "can", "could", "would", "should", "will",
}


def sounds_unfinished(text: str) -> bool:
    """'open the' / 'set a timer for' / 'and um…' -> True;  'open Safari.' -> False."""
    t = text.strip()
    if not t:
        return False
    if re.search(r"(,|\.\.\.|…|-|–)\s*$", t):
        return True
    words = re.findall(r"[\w']+", t.lower())
    return bool(words) and words[-1] in _UNFINISHED_WORDS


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
        else:
            # freedesktop sound theme: installed with practically every Linux desktop
            sound = {"start": "message-new-instant", "end": "complete", "error": "dialog-warning"}.get(kind, "message")
            path = f"/usr/share/sounds/freedesktop/stereo/{sound}.oga"
            from .linuxsupport import which
            player = which("pw-play", "paplay", "canberra-gtk-play", "ogg123")
            if player and Path(path).exists():
                args = ["canberra-gtk-play", "-f", path] if player == "canberra-gtk-play" else [player, path]
                subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


class Engine:
    def __init__(self, assistant: Assistant, listener: Listener, stt, speaker: Speaker,
                 mode: str = "wake", wake_words: list[str] | None = None,
                 sounds: bool = True, follow_up_s: float = 6.0,
                 on_state: Callable[[str, str], None] | None = None,
                 conversation_s: float = 4.0, show_timings: bool = False, filler: str = "Let me check.",
                 wait_for_more_s: float = 2.5):
        self.assistant = assistant
        self.listener = listener
        self.stt = stt
        self.speaker = speaker
        self.mode = mode
        self.wake_words = wake_words or ["jarvis"]
        self.sounds = sounds
        self.follow_up_s = follow_up_s
        self.conversation_s = conversation_s
        self.show_timings = show_timings
        self.filler = filler
        self.wait_for_more_s = wait_for_more_s
        self.on_state = on_state or (lambda state, detail: None)
        self._trigger = threading.Event()
        self._stop = threading.Event()
        self._mode_changed = threading.Event()
        self._last_pcm: bytes | None = None
        self._stt_s = 0.0
        self._filler_said = False
        assistant.on_ai_start = self._ai_started
        assistant.on_search = self._searching
        assistant.speak_stream = self._speak_sentence
        assistant.confirm = self._confirm

    def _ai_started(self) -> None:
        print("🤖 thinking…")
        self._state(THINKING, "Thinking…")

    def _searching(self, query: str) -> None:
        print(f"🔎 searching the web: {query}")
        self._state(THINKING, f"Searching: {query}")
        if self.filler and not self._filler_said:
            # Say something right away, so the wait for the answer doesn't feel like silence.
            self._filler_said = True
            self.speaker.say_async(self.filler)

    def _speak_sentence(self, sentence: str) -> None:
        """A sentence of a streamed answer: start speaking it now."""
        self._state(SPEAKING, sentence)
        self.speaker.say_async(sentence)

    def _confirm(self, question: str) -> bool:
        """Ask a yes/no question out loud and listen for the answer."""
        self._state(ACTIVE, question)
        self.speaker.say(question)
        if self.sounds:
            chime("start")
        pcm = self.listener.record_phrase(timeout_s=5, abort=self._stop.is_set)
        answer = None
        if pcm:
            try:
                answer = self.stt.transcribe(pcm)
            except ConnectionError:
                answer = None
        print(f"   🎤 answer: {answer!r}")
        return is_yes(answer)

    # --- control (thread-safe) ----------------------------------------------
    def trigger(self) -> None:
        """Push-to-talk: listen for one command right now, no wake word needed.
        If the assistant is talking, it stops (barge-in)."""
        if self.speaker.speaking:
            self.speaker.stop()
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

    def _hear(self, timeout_s: float | None = None, abort=None, need_wake: bool = False) -> str | None:
        pcm = self.listener.record_phrase(timeout_s=timeout_s, abort=abort)
        if not pcm:
            return None
        self._state(THINKING)
        t0 = time.monotonic()
        try:
            text = self.stt.transcribe(pcm)
            # You paused mid-sentence ("open the … Spotify"): keep listening for the rest and
            # hear the whole thing again, instead of answering half a sentence.
            for _ in range(3):
                if not text or self.wait_for_more_s <= 0 or not sounds_unfinished(text):
                    break
                if need_wake and not strip_wake_word(text, self.wake_words)[0]:
                    break  # background talk, not meant for us
                print(f"   … {text!r} sounds unfinished, listening for the rest")
                self._state(ACTIVE, "Listening for the rest…")
                more = self.listener.record_phrase(timeout_s=self.wait_for_more_s, abort=abort)
                self._state(THINKING)
                if not more:
                    break
                pcm += GAP + more
                text = self.stt.transcribe(pcm) or text
            self._last_pcm = pcm
            return text
        except ConnectionError as e:
            print(f"⚠️  {e}")
            self._state(ERROR, str(e))
            time.sleep(1)
            return None
        finally:
            self._stt_s = time.monotonic() - t0

    def _respond(self, command_text: str, addressed: bool = True) -> bool:
        """Handle one sentence and speak the reply. Returns True if something was said."""
        print(f"🎤 {command_text}")
        self._state(THINKING, command_text)
        self._filler_said = False
        t0 = time.monotonic()
        reply = self.assistant.handle_text(command_text, addressed=addressed,
                                           audio=self._last_pcm if addressed else None)
        t_reply = time.monotonic()
        spoke = bool(reply) or self.assistant.spoke_streaming
        if reply:
            self._state(SPEAKING, reply)
            self.speaker.say(reply)
        elif self.assistant.spoke_streaming:
            self.speaker.wait()  # the streamed sentences are still being spoken
        else:
            print("   (no command recognised)")
            if self.sounds:
                chime("error")
        self.assistant.run_after_reply()
        if self.show_timings:
            first = self.speaker.last_audio_start - t0 if self.speaker.last_audio_start > t0 else t_reply - t0
            print(f"⏱  speech-to-text {self._stt_s:.2f} s · first word after {first:.2f} s · "
                  f"answer ready after {t_reply - t0:.2f} s · done after {time.monotonic() - t0:.2f} s")
        return spoke

    def _converse(self) -> None:
        """After a reply, keep listening briefly for a follow-up that needs no wake word."""
        while self.conversation_s > 0 and not self._interrupted() and not self.stopped:
            self._state(ACTIVE, "Listening for a follow-up…")
            text = self._hear(timeout_s=self.conversation_s, abort=self._interrupted)
            if not text or self.stopped:
                return
            _, rest = strip_wake_word(text, self.wake_words)
            if not rest or not self._respond(rest):
                return

    def _push_to_talk(self) -> None:
        self._trigger.clear()
        self._state(ACTIVE, "Listening for a command…")
        if self.sounds:
            chime("start")
        text = self._hear(timeout_s=self.follow_up_s, abort=self._stop.is_set)
        if text:
            # saying the wake word anyway is fine
            _, rest = strip_wake_word(text, self.wake_words)
            if self._respond(rest or text):
                self._converse()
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
            text = self._hear(abort=self._interrupted, need_wake=self.mode == "wake")
            if not text or self.stopped:
                continue

            if self.mode == "always":
                # Every command works, but only speech with the wake word may use the AI.
                woke, rest = strip_wake_word(text, self.wake_words)
                self._respond(rest or text, addressed=woke)
                continue

            woke, rest = strip_wake_word(text, self.wake_words)
            if not woke:
                print(f"   (ignored, no wake word: {text!r})")
                continue
            if rest:
                if self._respond(rest):
                    self._converse()
            else:
                # Just the wake word: wait for the command as a follow-up.
                self._trigger.set()
        self._state(IDLE, "Stopped")
