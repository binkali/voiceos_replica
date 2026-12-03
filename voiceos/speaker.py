"""Text-to-speech: ElevenLabs voice, or the voice built into the OS.

ElevenLabs audio is requested as raw 16 kHz PCM and played with sounddevice, so
nothing extra is needed on either OS. Short replies are cached on disk so that
repeated phrases ("Opening Safari.") only cost credits once. If ElevenLabs fails
(quota used up, offline, bad key) the system voice takes over.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ELEVEN_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=pcm_16000"
ELEVEN_DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"  # "George": calm British voice from the free voice library
ELEVEN_DEFAULT_MODEL = "eleven_flash_v2_5"     # lowest latency, half the credits per character
CACHE_DIR = Path.home() / ".voiceos" / "tts_cache"
CACHE_MAX_CHARS = 120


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

    def say(self, text: str) -> None:
        print(f"🔊 {text}")
        if not self.enabled or not text:
            return
        if self.provider == "elevenlabs" and self.eleven_key and not self._eleven_off_reason:
            try:
                self._play_pcm(self._eleven_pcm(text))
                return
            except Exception as e:
                print(f"⚠️  ElevenLabs voice unavailable ({e}); using the system voice.")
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
        try:
            if sys.platform == "darwin":
                cmd = ["say"] + (["-v", self.voice] if self.voice else []) + [text]
                subprocess.run(cmd, check=False)
            elif sys.platform.startswith("win"):
                # Text goes through stdin so quotes/special characters can't break the command.
                ps = ("Add-Type -AssemblyName System.Speech; "
                      "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                      + (f"$s.SelectVoice('{self.voice}'); " if self.voice else "")
                      + "$s.Speak([Console]::In.ReadToEnd())")
                subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                               input=text, text=True, capture_output=True, check=False)
            elif shutil.which("espeak"):
                subprocess.run(["espeak", text], check=False)
        except OSError:
            pass
