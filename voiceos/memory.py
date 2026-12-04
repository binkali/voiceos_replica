"""Long-term memory: facts the user asked to be remembered ("remember that my gym is FitX").

Kept in ~/.voiceos/memory.json and given to the AI with every request, so it can
answer "where's my gym?" or "open my gym's website".
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

MAX_FACTS = 50


def _first_person(fact: str) -> str:
    """'that my gym is FitX' -> 'my gym is FitX'; 'I'm vegetarian' stays."""
    return re.sub(r"^(?:that|this)\s+", "", fact.strip(), flags=re.I).rstrip(" .")


def _to_second_person(fact: str) -> str:
    """For reading facts back: 'my gym is FitX' -> 'your gym is FitX'."""
    swaps = {"my": "your", "i": "you", "i'm": "you're", "me": "you", "mine": "yours",
             "myself": "yourself", "i've": "you've", "i'll": "you'll", "i am": "you are"}
    return re.sub(r"\b(?:i am|my|i'm|i've|i'll|i|me|mine|myself)\b",
                  lambda m: swaps[m.group(0).lower()], fact, flags=re.I)


class Memory:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.facts: list[str] = []
        self._lock = threading.Lock()

    def load(self, path: Path) -> None:
        self.path = path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            with self._lock:
                self.facts = [str(f) for f in data if str(f).strip()][-MAX_FACTS:]
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.facts, indent=1, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def add(self, fact: str) -> str:
        fact = _first_person(fact)
        with self._lock:
            self.facts = [f for f in self.facts if f.lower() != fact.lower()] + [fact]
            self.facts = self.facts[-MAX_FACTS:]
            self._save()
        return fact

    def forget(self, about: str = "") -> int:
        """Forget facts mentioning `about` (or the last one for "that", everything for "")."""
        with self._lock:
            before = len(self.facts)
            if not about:
                self.facts = []
            elif about in ("that", "it", "this", "the last thing"):
                self.facts = self.facts[:-1]
            else:
                words = [w for w in re.findall(r"\w+", about.lower()) if w not in ("my", "the", "a", "about")]
                self.facts = [f for f in self.facts if not words or not all(w in f.lower() for w in words)]
            self._save()
            return before - len(self.facts)

    def all(self) -> list[str]:
        with self._lock:
            return list(self.facts)

    def spoken(self) -> str:
        facts = self.all()
        if not facts:
            return "You haven't asked me to remember anything yet."
        said = "; ".join(_to_second_person(f) for f in facts[-8:])
        return f"I remember that {said}."
