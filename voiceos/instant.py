"""Instant answers: researched in the background at startup, refreshed periodically.

Each entry in the config's [[instant]] list has phrases and either
  source = "weather"          (wttr.in, optional location)
  source = "news"             (current headlines; optional query = "tech news")
  query  = "<web search>"     (searched, then summarised by the AI if one is available)
When the user says one of the phrases the prepared answer is spoken immediately.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from . import websearch


@dataclass
class InstantEntry:
    phrases: list[str]
    source: str = ""          # "weather", "news" or "" (web search)
    query: str = ""
    location: str = ""
    answer: str = ""
    updated: float = 0.0
    _keys: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self):
        from .commands import normalize
        self._keys = {normalize(p) for p in self.phrases}


class InstantAnswers:
    def __init__(self, entries: list[InstantEntry], refresh_minutes: float = 30,
                 summarize: Callable[[str, str], str] | None = None):
        self.entries = entries
        self.refresh_s = max(5.0, refresh_minutes) * 60
        self.summarize = summarize  # (instruction, material) -> spoken text
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def match(self, normalized_text: str) -> InstantEntry | None:
        for e in self.entries:
            if normalized_text in e._keys:
                return e
        return None

    def answer(self, entry: InstantEntry) -> str:
        """Prepared answer if fresh enough, otherwise research it now."""
        with self._lock:
            fresh = entry.answer and time.time() - entry.updated < 2 * self.refresh_s
        if not fresh:
            self._research(entry)
        return entry.answer or "Sorry, I couldn't find that out right now."

    def _research(self, entry: InstantEntry) -> None:
        try:
            if entry.source == "weather":
                text = websearch.weather(entry.location)
            else:
                if entry.source == "news":
                    material = websearch.news_compact(entry.query)
                    instruction = ("These are current news headlines. Tell the user the three most "
                                   "important different stories, one short sentence each, no sources.")
                else:
                    material = websearch.search_compact(entry.query)
                    instruction = f"Using only these web results, answer briefly for a voice assistant: {entry.query}"
                if not material:
                    return
                if self.summarize:
                    text = self.summarize(instruction, material)
                else:  # no AI: read the first two snippets
                    text = " ".join(line.split(": ", 1)[-1] for line in material.splitlines()[:2])
            with self._lock:
                entry.answer, entry.updated = text.strip(), time.time()
        except Exception as e:
            print(f"⚠️  Instant answer for {entry.phrases[0]!r} failed: {e}")

    def start(self) -> None:
        """Research everything now, then keep it fresh in the background."""
        def loop():
            while not self._stop.is_set():
                for entry in self.entries:
                    if self._stop.is_set():
                        break
                    self._research(entry)
                self._stop.wait(self.refresh_s)
        if self.entries:
            threading.Thread(target=loop, name="instant-answers", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
