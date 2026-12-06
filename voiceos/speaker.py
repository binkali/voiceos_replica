"""Text-to-speech: ElevenLabs voice, or the voice built into the OS.

ElevenLabs audio is requested as raw 16 kHz PCM and played with sounddevice, so
nothing extra is needed on any OS. Short replies are cached on disk so that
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
import re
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


def choose_voice(provider: str, eleven_key: str, forced: bool = False) -> tuple[str, str]:
    """Which voice to use for the [speech] provider setting, plus a hint for the user (or "").

    A key means "use ElevenLabs": config files made from older versions say
    provider = "system" (the old default), and that must not silently win over a
    key the user just pasted in. Only `--tts system` on the command line (forced)
    keeps the built-in voice while a key is set.
    """
    if provider == "auto":
        return ("elevenlabs" if eleven_key else "system"), ""
    if provider == "system" and eleven_key:
        if forced:
            return "system", ""
        return "elevenlabs", ('Using ElevenLabs because a key is set (your config still says '
                              'provider = "system"; change it to "auto" to drop this note).')
    if provider == "elevenlabs" and not eleven_key:
        return "system", "[speech] provider = \"elevenlabs\", but there's no ElevenLabs key; using the built-in voice."
    return provider, ""


def clean_key(key: str) -> str:
    """Drop what copy-and-paste tends to add to a key: spaces, line breaks, quotes, invisible
    characters. (A non-ASCII character in the key would also crash the HTTP request.)"""
    return re.sub(r"[^\x21-\x7e]", "", key or "").strip("'\"`")


def eleven_error(body: str) -> tuple[str, str]:
    """ElevenLabs error body -> (status, message), e.g. ("quota_exceeded", "This request exceeds…")."""
    try:
        detail = json.loads(body).get("detail")
    except (ValueError, AttributeError):
        return "", body.strip()[:200]
    if isinstance(detail, dict):
        return str(detail.get("status", "")), str(detail.get("message", ""))
    if isinstance(detail, list) and detail and isinstance(detail[0], dict):
        return "", str(detail[0].get("msg", ""))
    return "", str(detail or "")


class Speaker:
    def __init__(self, enabled: bool = True, voice: str | None = None, provider: str = "system",
                 eleven_key: str = "", eleven_voice: str = "", eleven_model: str = ""):
        self.enabled = enabled
        self.voice = voice                 # system voice name
        self.configure(provider, eleven_key, eleven_voice, eleven_model)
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
    def configure(self, provider: str, eleven_key: str = "", eleven_voice: str = "",
                  eleven_model: str = "") -> None:
        """Set (or, after "reload config", change) which voice is used."""
        self.provider = provider           # "elevenlabs" | "system"
        self.eleven_key = clean_key(eleven_key)
        self.eleven_voice = (eleven_voice or "").strip() or ELEVEN_DEFAULT_VOICE
        self.eleven_model = (eleven_model or "").strip() or ELEVEN_DEFAULT_MODEL
        self._eleven_off_reason = ""       # set when ElevenLabs failed for good this session
        self._eleven_warned = False        # the "falling back to the system voice" note was printed

    @property
    def uses_elevenlabs(self) -> bool:
        return self._use_eleven()

    def check_elevenlabs(self) -> str:
        """Ask ElevenLabs for a tiny bit of speech. Returns "" if it works, else why not."""
        try:
            self._eleven_pcm("OK", use_cache=False)
            return ""
        except Exception as e:
            return str(e)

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
            if proc.args and proc.args[0] == "spd-say":
                # the speech-dispatcher service keeps talking after its client is gone
                subprocess.Popen(["spd-say", "-C"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
                if not self._eleven_warned:
                    self._eleven_warned = True
                    print(f"⚠️  ElevenLabs voice unavailable: {e}. Using the system voice"
                          + (" for the rest of this session." if self._eleven_off_reason else "."))
        if gen == self._generation:
            self._system_say(text)

    # --- ElevenLabs --------------------------------------------------------------
    def _cache_path(self, text: str) -> Path:
        h = hashlib.sha1(f"{self.eleven_voice}|{self.eleven_model}|{text}".encode()).hexdigest()
        return CACHE_DIR / f"{h}.pcm"

    def _eleven_pcm(self, text: str, use_cache: bool = True) -> bytes:
        cacheable = use_cache and len(text) <= CACHE_MAX_CHARS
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
            status, message = eleven_error(e.read().decode("utf-8", "replace"))
            said = f" ElevenLabs says: {message}" if message else ""
            if e.code in (401, 402, 403) or "quota" in status:
                self._eleven_off_reason = status or f"HTTP {e.code}"
            if "quota" in status:
                raise RuntimeError(f"your ElevenLabs credits are used up.{said}") from e
            if status == "missing_permissions":
                raise RuntimeError("the ElevenLabs key may not use text to speech: on elevenlabs.io → "
                                   f"API keys, give it the Text to Speech permission.{said}") from e
            if e.code == 401:
                raise RuntimeError(f"ElevenLabs rejected the key (check it was copied completely).{said}") from e
            raise RuntimeError(f"ElevenLabs error {e.code}.{said}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"can't reach ElevenLabs ({e.reason})") from e
        if not pcm:
            raise RuntimeError("ElevenLabs sent no audio")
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
            elif shutil.which("spd-say"):
                # Speech Dispatcher: the standard Linux voice (GNOME, KDE and Orca use it).
                # -w waits until it has been spoken, so stop() can cut it off.
                cmd, stdin = ["spd-say", "-w"] + (["-y", self.voice] if self.voice else []) + ["--", text], None
            elif shutil.which("espeak-ng") or shutil.which("espeak"):
                tool = "espeak-ng" if shutil.which("espeak-ng") else "espeak"
                cmd, stdin = [tool] + (["-v", self.voice] if self.voice else []), text  # reads stdin
            elif shutil.which("festival"):
                cmd, stdin = ["festival", "--tts"], text
            else:
                if not getattr(self, "_no_voice_warned", False):
                    self._no_voice_warned = True
                    print("⚠️  No system voice found: install speech-dispatcher (spd-say) or espeak-ng, "
                          "or add an ElevenLabs key.")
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
