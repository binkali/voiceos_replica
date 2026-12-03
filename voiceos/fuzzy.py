"""Small helper for matching a spoken name against a list of real names."""
from __future__ import annotations

import difflib
import re
from typing import Iterable


def key(name: str) -> str:
    """'Google Chrome.app' -> 'google chrome'"""
    name = re.sub(r"\.(app|exe|lnk|url)$", "", name, flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def best_match(query: str, candidates: Iterable[str], cutoff: float = 0.85) -> str | None:
    """Return the candidate that best matches the spoken query, or None.

    Priority: exact match > candidate starts with query > query is a whole word
    group inside the candidate > close spelling (difflib).
    """
    q = key(query)
    if not q:
        return None
    pool = {}
    for c in candidates:
        pool.setdefault(key(c), c)
    if q in pool:
        return pool[q]

    def shortest(keys):
        return pool[min(keys, key=len)] if keys else None

    hit = shortest([k for k in pool if k.startswith(q + " ")])
    if hit:
        return hit
    hit = shortest([k for k in pool if re.search(rf"(?:^| ){re.escape(q)}(?: |$)", k)])
    if hit:
        return hit
    # also compare without spaces: "vs code" vs "vscode", "power point"
    squashed = {k.replace(" ", ""): k for k in pool}
    if q.replace(" ", "") in squashed:
        return pool[squashed[q.replace(" ", "")]]
    close = difflib.get_close_matches(q, list(pool), n=1, cutoff=cutoff)
    return pool[close[0]] if close else None
