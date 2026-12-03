"""Opening websites and web searches in the default browser."""
from __future__ import annotations

import re
import webbrowser
from urllib.parse import quote_plus

KNOWN_SITES = {
    "google": "https://www.google.com",
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google mail": "https://mail.google.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com",
    "google maps": "https://maps.google.com",
    "maps": "https://maps.google.com",
    "github": "https://github.com",
    "stack overflow": "https://stackoverflow.com",
    "stackoverflow": "https://stackoverflow.com",
    "reddit": "https://www.reddit.com",
    "wikipedia": "https://www.wikipedia.org",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "facebook": "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "linkedin": "https://www.linkedin.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.com",
    "spotify": "https://open.spotify.com",
    "twitch": "https://www.twitch.tv",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "whatsapp": "https://web.whatsapp.com",
    "outlook": "https://outlook.live.com",
    "leetcode": "https://leetcode.com",
}

SEARCH_URLS = {
    "google": "https://www.google.com/search?q={}",
    "youtube": "https://www.youtube.com/results?search_query={}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={}",
    "amazon": "https://www.amazon.com/s?k={}",
    "bing": "https://www.bing.com/search?q={}",
    "duckduckgo": "https://duckduckgo.com/?q={}",
    "github": "https://github.com/search?q={}",
    "maps": "https://www.google.com/maps/search/{}",
}

_DOMAIN = re.compile(r"^(?:https?://)?[\w-]+(?:\.[\w-]+)+(?:/\S*)?$", re.I)


def looks_like_url(text: str) -> bool:
    return bool(_DOMAIN.match(text.replace(" ", "")))


# Filled from the [sites] section of the config
USER_SITES: dict[str, str] = {}


def known_site(name: str) -> str | None:
    name = name.lower().strip()
    return USER_SITES.get(name) or KNOWN_SITES.get(name)


def to_url(target: str) -> str:
    """'github' -> known URL, 'example.org' -> https://example.org, 'foo bar' -> https://foobar.com"""
    site = known_site(target)
    if site:
        return site
    t = target.strip().lower()
    if looks_like_url(t):
        t = t.replace(" ", "")
    else:
        t = re.sub(r"[^a-z0-9-]", "", t) + ".com"
    if not t.startswith(("http://", "https://")):
        t = "https://" + t
    return t


def open_url(url: str) -> None:
    webbrowser.open(url, new=2)


def search_url(query: str, engine: str = "google") -> str:
    return SEARCH_URLS.get(engine, SEARCH_URLS["google"]).format(quote_plus(query))
