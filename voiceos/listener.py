"""Microphone capture with a simple loudness-based phrase detector.

Uses `sounddevice` (ships PortAudio wheels for macOS and Windows, so no PyAudio
build headaches). `record_phrase` blocks until one phrase has been spoken and
returns its raw 16 kHz mono 16-bit PCM; transcription is done by an engine in
`stt.py`.
"""
from __future__ import annotations

import collections
import time
from typing import Callable

import numpy as np
import sounddevice as sd

RATE = 16000
BLOCK = 480  # 30 ms
DEFAULT_SILENCE_S = 1.2


def make_vad(aggressiveness: int = 2):
    """webrtcvad voice-activity detector, or None if it isn't installed."""
    try:
        import webrtcvad
        return webrtcvad.Vad(aggressiveness)
    except Exception:
        return None


class Listener:
    def __init__(self, silence_s: float | None = None, max_phrase_s: float = 30.0,
                 device: int | str | None = None, vad: bool = True):
        self.vad = make_vad() if vad else None
        if silence_s is None:
            # How long a pause must last before the phrase counts as finished. Shorter pauses
            # (breathing, thinking of the next word) are part of the sentence. Below ~1 s the
            # assistant starts answering while you are still in the middle of a sentence.
            silence_s = DEFAULT_SILENCE_S
        self.silence_blocks = int(silence_s * RATE / BLOCK)
        self.max_blocks = int(max_phrase_s * RATE / BLOCK)
        self.preroll_blocks = int(0.3 * RATE / BLOCK)
        self.device = device
        self.threshold = 500.0
        self.level = 0.0  # last measured loudness, for UIs

    def _is_speech(self, block: np.ndarray) -> bool:
        """Loud blocks only count if the voice detector (when installed) hears a voice in them."""
        if self.vad is None:
            return True
        try:
            return self.vad.is_speech(block.tobytes(), RATE)
        except Exception:
            return True

    @staticmethod
    def _rms(block: np.ndarray) -> float:
        return float(np.sqrt(np.mean(block.astype(np.float32) ** 2)))

    def _stream(self):
        return sd.InputStream(samplerate=RATE, channels=1, dtype="int16",
                              blocksize=BLOCK, device=self.device)

    def calibrate(self, seconds: float = 1.0) -> float:
        """Measure background noise so we know what 'speaking' sounds like."""
        levels = []
        with self._stream() as stream:
            for _ in range(int(seconds * RATE / BLOCK)):
                block, _ = stream.read(BLOCK)
                levels.append(self._rms(block))
        noise = float(np.percentile(levels, 90)) if levels else 100.0
        self.threshold = max(noise * 2.5, 250.0)
        return self.threshold

    def record_phrase(self, timeout_s: float | None = None,
                      abort: Callable[[], bool] | None = None) -> bytes | None:
        """Block until someone speaks and return that phrase as PCM.

        Returns None on timeout (nobody started talking), when `abort()` turns
        true, or when the sound was too short to be speech.
        """
        preroll: collections.deque = collections.deque(maxlen=self.preroll_blocks)
        frames: list[bytes] = []
        speaking = False
        quiet = 0
        start = time.monotonic()
        with self._stream() as stream:
            while True:
                if abort and abort():
                    return None
                block, _ = stream.read(BLOCK)
                self.level = self._rms(block)
                loud = self.level > self.threshold and self._is_speech(block)
                if not speaking:
                    preroll.append(block.tobytes())
                    if loud:
                        speaking = True
                        frames.extend(preroll)
                    elif timeout_s and time.monotonic() - start > timeout_s:
                        return None
                    continue
                frames.append(block.tobytes())
                quiet = 0 if loud else quiet + 1
                if quiet >= self.silence_blocks or len(frames) >= self.max_blocks:
                    break
        # ignore clicks/bumps shorter than ~0.3 s of actual sound
        if len(frames) - quiet < self.preroll_blocks + 10:
            return None
        return b"".join(frames)
