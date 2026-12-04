"""Free web search (no API key) with compact, AI-friendly results, plus weather.

Sources: `ddgs` metasearch and Wikipedia, queried at the same time; ddgs wins if
it answers within a few seconds. Results are trimmed to a few short snippets so a
small local model can read them quickly.
"""
from __future__ import annotations

import concurrent.futures
import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request

try:  # imported here, not inside background threads: an import running in a thread while
    from ddgs import DDGS  # the program exits can deadlock Python's shutdown
except ImportError:  # pragma: no cover
    DDGS = None

UA = {"User-Agent": "Mozilla/5.0 (VoiceOS desktop assistant)"}
TIMEOUT = 4          # seconds per source; a spoken answer that takes longer isn't worth waiting for
DDGS_GRACE = 3.5     # how long ddgs may take before Wikipedia's results are used instead
_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="websearch")


def _clean(text: str, limit: int) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", "", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].rsplit(" ", 1)[0] + "…" if len(text) > limit else text


def _ddgs(query: str, n: int) -> list[dict]:
    if DDGS is None:
        return []
    out = []
    for r in DDGS(timeout=TIMEOUT).text(query, max_results=n):
        out.append({"title": r.get("title", ""), "body": r.get("body", ""), "url": r.get("href", "")})
    return out


def _wikipedia(query: str, n: int, lang: str = "en") -> list[dict]:
    """Top articles with their intro paragraph (which holds the key facts, unlike search snippets)."""
    n = min(n, 3)
    url = (f"https://{lang}.wikipedia.org/w/api.php?action=query&format=json&generator=search"
           f"&gsrlimit={n}&gsrsearch={urllib.parse.quote(query)}"
           f"&prop=extracts&exintro=1&explaintext=1&exlimit={n}")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=TIMEOUT) as r:
        pages = json.load(r).get("query", {}).get("pages", {}).values()
    pages = sorted(pages, key=lambda p: p.get("index", 99))
    return [{"title": p["title"], "body": p.get("extract", ""),
             "url": f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(p['title'].replace(' ', '_'))}"}
            for p in pages]


def _safe(source, query: str, n: int) -> list[dict]:
    try:
        return source(query, n) or []
    except Exception:
        return []


def search(query: str, n: int = 5) -> list[dict]:
    """ddgs and Wikipedia race; ddgs's broader results are preferred if they come in time."""
    ddgs = _pool.submit(_safe, _ddgs, query, n)
    wiki = _pool.submit(_safe, _wikipedia, query, n)
    try:
        results = ddgs.result(timeout=DDGS_GRACE)
        if results:
            return results
    except concurrent.futures.TimeoutError:
        pass
    try:
        results = wiki.result(timeout=TIMEOUT)
    except concurrent.futures.TimeoutError:
        results = []
    if results:
        return results
    try:  # Wikipedia had nothing: give ddgs the rest of its time
        return ddgs.result(timeout=TIMEOUT)
    except concurrent.futures.TimeoutError:
        return []


def compact(results: list[dict], max_chars: int = 1800) -> str:
    """Numbered title + snippet lines, short enough for a small model."""
    lines, used = [], 0
    for i, r in enumerate(results, 1):
        host = urllib.parse.urlparse(r.get("url", "")).netloc.removeprefix("www.")
        line = f"{i}. {_clean(r['title'], 90)} ({host}): {_clean(r['body'], (1000 if i == 1 else 400) if 'wikipedia' in host else 300)}"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


def search_compact(query: str) -> str:
    return compact(search(query))


def news(query: str = "", n: int = 8) -> list[dict]:
    """Current headlines (ddgs news search)."""
    if DDGS is None:
        return []
    results = DDGS(timeout=TIMEOUT + 2).news(query or "world news", max_results=n)
    return [{"title": r.get("title", ""), "body": r.get("body", ""), "url": r.get("url", "")}
            for r in results]


def news_compact(query: str = "") -> str:
    return compact(news(query), max_chars=2200)


def weather(location: str = "", day: int = 0, timeout: float = 10) -> str:
    """Weather as one or two spoken sentences (wttr.in, no key). day: 0 today, 1 tomorrow, 2."""
    url = f"https://wttr.in/{urllib.parse.quote(location)}?format=j1"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "curl/8"}),
                                timeout=timeout) as r:
        data = json.load(r)
    now = data["current_condition"][0]
    days = data["weather"]
    forecast = days[min(day, len(days) - 1)]
    # wttr's "nearest area" is often a neighbourhood: say the place the user asked for instead
    area = location.title() if location else \
        data.get("nearest_area", [{}])[0].get("areaName", [{}])[0].get("value", "your area")
    rain = max((int(h.get("chanceofrain", 0)) for h in forecast.get("hourly", [])), default=0)
    rain_note = f", with up to {rain} percent chance of rain." if rain >= 20 else ", and it should stay dry."
    if day == 0:
        desc = now["weatherDesc"][0]["value"].lower().strip()
        sentence = (f"In {area} it's {now['temp_C']} degrees and {desc}. "
                    f"Today: {forecast['mintempC']} to {forecast['maxtempC']} degrees")
        return sentence + (rain_note if rain >= 20 else ".")
    hourly = forecast.get("hourly", [])
    desc = (hourly[len(hourly) // 2]["weatherDesc"][0]["value"].lower().strip() if hourly else "")
    when = "Tomorrow" if day == 1 else "The day after tomorrow"
    return (f"{when} in {area}: {forecast['mintempC']} to {forecast['maxtempC']} degrees"
            + (f", {desc}" if desc else "") + rain_note)


def wikipedia_summary(query: str, lang: str = "en", sentences: int = 2) -> tuple[str, str] | None:
    """(title, first sentences of the best matching article), or None."""
    url = (f"https://{lang}.wikipedia.org/w/api.php?action=query&format=json&generator=search"
           f"&gsrlimit=1&gsrsearch={urllib.parse.quote(query)}&prop=extracts|pageprops&exintro=1"
           f"&explaintext=1&exsentences={sentences}&redirects=1")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=TIMEOUT) as r:
        pages = list(json.load(r).get("query", {}).get("pages", {}).values())
    if not pages or "disambiguation" in (pages[0].get("pageprops") or {}):
        return None
    extract = pages[0].get("extract", "")
    extract = re.sub(r"\s*\([^()]*(?:\([^()]*\)[^()]*)*\)", "", extract)  # pronunciations, dates
    extract = re.sub(r"\s+", " ", extract).strip()
    return (pages[0]["title"], extract) if extract and "may refer to" not in extract else None


_rates: dict[str, tuple[float, dict]] = {}
_rates_lock = threading.Lock()


def exchange_rate(base: str, target: str) -> float:
    """1 base = ? target (open.er-api.com, free, no key; cached for 6 hours)."""
    base, target = base.upper(), target.upper()
    with _rates_lock:
        cached = _rates.get(base)
    if not cached or time.time() - cached[0] > 6 * 3600:
        url = f"https://open.er-api.com/v6/latest/{base}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=TIMEOUT) as r:
            data = json.load(r)
        if data.get("result") != "success":
            raise ValueError(f"no exchange rates for {base}")
        cached = (time.time(), data["rates"])
        with _rates_lock:
            _rates[base] = cached
    return float(cached[1][target])
