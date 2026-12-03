"""Free web search (no API key) with compact, AI-friendly results, plus weather.

Sources, tried in order: `ddgs` metasearch, then Wikipedia. Results are trimmed
to a few short snippets so a small local model can read them quickly.
"""
from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (VoiceOS desktop assistant)"}


def _clean(text: str, limit: int) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", "", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].rsplit(" ", 1)[0] + "…" if len(text) > limit else text


def _ddgs(query: str, n: int) -> list[dict]:
    from ddgs import DDGS
    out = []
    for r in DDGS(timeout=8).text(query, max_results=n):
        out.append({"title": r.get("title", ""), "body": r.get("body", ""), "url": r.get("href", "")})
    return out


def _wikipedia(query: str, n: int, lang: str = "en") -> list[dict]:
    """Top articles with their intro paragraph (which holds the key facts, unlike search snippets)."""
    n = min(n, 3)
    url = (f"https://{lang}.wikipedia.org/w/api.php?action=query&format=json&generator=search"
           f"&gsrlimit={n}&gsrsearch={urllib.parse.quote(query)}"
           f"&prop=extracts&exintro=1&explaintext=1&exlimit={n}")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=8) as r:
        pages = json.load(r).get("query", {}).get("pages", {}).values()
    pages = sorted(pages, key=lambda p: p.get("index", 99))
    return [{"title": p["title"], "body": p.get("extract", ""),
             "url": f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(p['title'].replace(' ', '_'))}"}
            for p in pages]


def search(query: str, n: int = 5) -> list[dict]:
    for source in (_ddgs, _wikipedia):
        try:
            results = source(query, n)
        except Exception:
            continue
        if results:
            return results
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
    from ddgs import DDGS
    results = DDGS(timeout=8).news(query or "world news", max_results=n)
    return [{"title": r.get("title", ""), "body": r.get("body", ""), "url": r.get("url", "")}
            for r in results]


def news_compact(query: str = "") -> str:
    return compact(news(query), max_chars=2200)


def weather(location: str = "") -> str:
    """Current weather + today's range as one spoken sentence (wttr.in, no key)."""
    url = f"https://wttr.in/{urllib.parse.quote(location)}?format=j1"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "curl/8"}), timeout=10) as r:
        data = json.load(r)
    now = data["current_condition"][0]
    today = data["weather"][0]
    area = data.get("nearest_area", [{}])[0].get("areaName", [{}])[0].get("value", location or "your area")
    desc = now["weatherDesc"][0]["value"].lower()
    rain = max((int(h.get("chanceofrain", 0)) for h in today.get("hourly", [])), default=0)
    sentence = (f"In {area} it's {now['temp_C']} degrees and {desc}. "
                f"Today: {today['mintempC']} to {today['maxtempC']} degrees")
    return sentence + (f", with up to {rain} percent chance of rain." if rain >= 20 else ".")
