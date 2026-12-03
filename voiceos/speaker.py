"""Text-to-speech using the voice built into the OS (no extra installs)."""
from __future__ import annotations

import shutil
import subprocess
import sys


class Speaker:
    def __init__(self, enabled: bool = True, voice: str | None = None):
        self.enabled = enabled
        self.voice = voice

    def say(self, text: str) -> None:
        print(f"🔊 {text}")
        if not self.enabled or not text:
            return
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
