"""Speech-to-text engines. Both take raw 16 kHz mono 16-bit PCM and return text."""
from __future__ import annotations

import numpy as np

RATE = 16000


class GoogleSTT:
    """Free Google Web Speech endpoint (via SpeechRecognition). Needs internet."""

    name = "google"

    def __init__(self, language: str = "en-US", hint_words: list[str] | None = None):
        import speech_recognition as sr
        self._sr = sr
        self.language = language
        self.hint_words = hint_words or []
        self.recognizer = sr.Recognizer()

    def transcribe(self, pcm: bytes) -> str | None:
        audio = self._sr.AudioData(pcm, RATE, 2)
        try:
            result = self.recognizer.recognize_google(audio, language=self.language, show_all=True)
        except self._sr.UnknownValueError:
            return None
        except self._sr.RequestError as e:
            raise ConnectionError(f"Google speech service unavailable: {e}") from e
        alternatives = [a.get("transcript", "") for a in (result or {}).get("alternative", [])] \
            if isinstance(result, dict) else []
        if not alternatives:
            return None
        # Google tends to drop names like "Jarvis" from its best guess but keeps them in
        # an alternative: prefer an alternative that starts with a wake word.
        if self.hint_words:
            from .engine import strip_wake_word
            for alt in alternatives:
                if strip_wake_word(alt, self.hint_words)[0]:
                    return alt
        return alternatives[0] or None


class WhisperSTT:
    """Offline recognition with whisper.cpp (pywhispercpp). Model downloads on first use."""

    name = "whisper"
    # Whisper "hears" these in noise; drop them so they never become commands.
    _HALLUCINATIONS = {"", "you", "thank you", "thanks for watching", "bye", "[blank_audio]",
                       "(silence)", "[music]", "(music)"}

    def __init__(self, language: str = "en-US", model: str = "", hint_words: list[str] | None = None):
        try:
            from pywhispercpp.model import Model
        except ImportError as e:
            raise RuntimeError("offline mode needs pywhispercpp: pip install pywhispercpp") from e
        self.language = language.split("-")[0].lower()
        # small.en recognised every wake word in tests (base.en missed a third of them)
        model = model or ("small.en" if self.language == "en" else "small")
        print(f"Loading Whisper model '{model}' (downloads once on first use)…")
        # Mentioning the wake words in the prompt makes Whisper spell them the same way.
        prompt = ", ".join(w.title() if len(w) > 3 else w.upper() for w in (hint_words or []))
        self.model = Model(model, redirect_whispercpp_logs_to=None, print_progress=False,
                           print_realtime=False, single_segment=True, no_context=True,
                           initial_prompt=f"{prompt}." if prompt else "")
        self._multilingual = not model.split("-")[0].endswith(".en")

    def transcribe(self, pcm: bytes) -> str | None:
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        params = {"language": self.language} if self._multilingual else {}
        segments = self.model.transcribe(audio, **params)
        text = " ".join(s.text.strip() for s in segments).strip()
        if text.lower().strip(" .!?") in self._HALLUCINATIONS:
            return None
        return text or None


def make_engine(name: str, language: str, whisper_model: str = "", hint_words: list[str] | None = None):
    if name == "whisper":
        return WhisperSTT(language, whisper_model, hint_words)
    return GoogleSTT(language, hint_words)
