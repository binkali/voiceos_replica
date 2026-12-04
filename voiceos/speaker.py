"""Text-to-speech: ElevenLabs voice, or the voice built into the OS.

ElevenLabs audio is requested as raw 16 kHz PCM and played with sounddevice, so
nothing extra is needed on either OS. Short replies are cached on disk so that
repeated phrases ("Opening Safari.") only cost credits once. If ElevenLabs fails
(quota used up, offline, bad key) the system voice takes over.

Speech goes through a queue played by one worker thread:
  say(text)        speak and wait until done
  say_async(text)  queue it and return at once (streamed answers: sentence by
                   sentence; ElevenLabs audio for queued sentences is fetched in
                   parallel while the previous one plays)
  stop()           silence immediately and drop everything queued (barge-in)
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ELEVEN_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_16000"
ELEVEN_DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"  # "George": calm British voice from the free voice library
ELEVEN_DEFAULT_MODEL = "eleven_flash_v2_5"     # lowest latency, half the credits per character
CACHE_DIR = Path.home() / ".voiceos" / "tts_cache"
CACHE_MAX_CHARS = 120


def choose_voice(provider: str, eleven_key: str) -> tuple[str, str]:
    """Which voice to use for the [speech] provider setting, plus a hint for the user (or "")."""
    if provider == "auto":
        return ("elevenlabs" if eleven_key else "system"), ""
    if provider == "system" and eleven_key:
        return "system", ('An ElevenLabs key is set, but [speech] provider = "system", so the built-in '
                          'voice is used. Set provider = "auto" in your config to use ElevenLabs.')
    if provider == "elevenlabs" and not eleven_key:
        return "system", "[speech] provider = \"elevenlabs\", but there's no ElevenLabs key; using the built-in voice."
    return provider, ""


class Speaker:
    def __init__(self, enabled: bool = True, voice: str | None = None, provider: str = "system",
                 eleven_key: str = "", eleven_voice: str = "", eleven_model: str = ""):
        self.enabled = enabled
        self.voice = voice                 # system voice name
        self.provider = provider           # "elevenlabs" | "system"
        self.eleven_key = eleven_key
        self.eleven_voice = eleven_voice or ELEVEN_DEFAULT_VOICE
        self.eleven_model = eleven_model or ELEVEN_DEFAULT_MODEL
        self._eleven_off_reason = ""       # set when ElevenLabs failed for good this session
        self._cv = threading.Condition()
        self._items: list[tuple[int, str, concurrent.futures.Future | None]] = []
        self._pending = 0                  # queued + playing
        self._generation = 0               # bumped by stop(): older items are dropped
        self._worker: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._fetch = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="tts-fetch")
        self.speaking = False
        self.last_audio_start = 0.0        # time.monotonic() when the last utterance started playing

    # --- public ---------------------------------------------------------------------
    def say(self, text: str) -> None:
        """Speak and wait until it (and anything queued before it) has been spoken."""
        if self.say_async(text):
            self.wait()

    def say_async(self, text: str) -> bool:
        print(f"🔊 {text}")
        if not self.enabled or not text:
            return False
        with self._cv:
            fut = self._fetch.submit(self._eleven_pcm, text) if self._use_eleven() else None
            self._items.append((self._generation, text, fut))
            self._pending += 1
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="speaker", daemon=True)
                self._worker.start()
            self._cv.notify_all()
        return True

    def wait(self, timeout: float | None = None) -> None:
        with self._cv:
            self._cv.wait_for(lambda: self._pending == 0, timeout)

    def stop(self) -> None:
        """Barge-in: stop talking now and forget what was queued."""
        with self._cv:
            self._generation += 1
            self._pending -= len(self._items)
            self._items.clear()
            proc, was_speaking = self._proc, self.speaking
            self._cv.notify_all()
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        if was_speaking:
            try:
                import sounddevice as sd
                sd.stop()
            except Exception:
                pass

    # --- worker -------------------------------------------------------------------------
    def _use_eleven(self) -> bool:
        return self.provider == "elevenlabs" and bool(self.eleven_key) and not self._eleven_off_reason

    def _run(self) -> None:
        while True:
            with self._cv:
                if not self._cv.wait_for(lambda: self._items, timeout=30):
                    self._worker = None  # idle for a while: let the thread end
                    return
                gen, text, fut = self._items.pop(0)
                self.speaking = True
            try:
                if gen == self._generation:
                    self._speak(text, fut, gen)
            except Exception as e:
                print(f"⚠️  Couldn't speak: {e}")
            finally:
                with self._cv:
                    self._pending = max(0, self._pending - 1)
                    self.speaking = bool(self._items)
                    self._cv.notify_all()

    def _speak(self, text: str, fut, gen: int) -> None:
        self.last_audio_start = time.monotonic()
        if fut is not None:
            try:
                pcm = fut.result()
                if gen == self._generation:
                    self._play_pcm(pcm)
                return
            except Exception as e:
                print(f"⚠️  ElevenLabs voice unavailable ({e}); using the system voice.")
        if gen == self._generation:
            self._system_say(text)

    # --- ElevenLabs --------------------------------------------------------------
    def _cache_path(self, text: str) -> Path:
        h = hashlib.sha1(f"{self.eleven_voice}|{self.eleven_model}|{text}".encode()).hexdigest()
        return CACHE_DIR / f"{h}.pcm"

    def _eleven_pcm(self, text: str) -> bytes:
        cacheable = len(text) <= CACHE_MAX_CHARS
        path = self._cache_path(text)
        if cacheable and path.exists():
            return path.read_bytes()
        body = {"text": text, "model_id": self.eleven_model}
        req = urllib.request.Request(ELEVEN_URL.format(voice=self.eleven_voice), data=json.dumps(body).encode(),
                                     headers={"xi-api-key": self.eleven_key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                pcm = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if "quota" in detail or e.code == 402:
                self._eleven_off_reason = "quota used up"
                raise RuntimeError("your ElevenLabs credits are used up") from e
            if e.code in (401, 403):
                self._eleven_off_reason = "key rejected"
                raise RuntimeError("the ElevenLabs key was rejected") from e
            raise RuntimeError(f"HTTP {e.code}") from e
        if cacheable and pcm:
            try:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                path.write_bytes(pcm)
            except OSError:
                pass
        return pcm

    @staticmethod
    def _play_pcm(pcm: bytes) -> None:
        import numpy as np
        import sounddevice as sd
        audio = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype=np.int16)
        sd.play(audio, 16000)
        sd.wait()

    # --- system voice ------------------------------------------------------------
    def _system_say(self, text: str) -> None:
        """Speak with the OS voice. Runs as a child process so stop() can cut it off."""
        try:
            if sys.platform == "darwin":
                cmd, stdin = ["say"] + (["-v", self.voice] if self.voice else []) + [text], None
            elif sys.platform.startswith("win"):
                # Text goes through stdin so quotes/special characters can't break the command.
                from .winsupport import PS_UTF8
                ps = (PS_UTF8 + "Add-Type -AssemblyName System.Speech; "
                      "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                      + (f"$s.SelectVoice('{self.voice}'); " if self.voice else "")
                      + "$s.Speak([Console]::In.ReadToEnd())")
                cmd, stdin = ["powershell", "-NoProfile", "-Command", ps], text
            elif shutil.which("espeak"):
                cmd, stdin = ["espeak", text], None
            else:
                return
            from .winsupport import NO_WINDOW
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin else None,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", **NO_WINDOW)
            self._proc = proc
            if stdin:
                proc.communicate(stdin)
            else:
                proc.wait()
        except OSError:
            pass
        finally:
            self._proc = None
