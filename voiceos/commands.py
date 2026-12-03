"""Turns a transcribed sentence into a structured Command.

Pure text processing, no side effects, so it is easy to unit test.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Command:
    intent: str
    target: str = ""
    extra: dict = field(default_factory=dict)


SEARCH_ENGINES = ("google", "youtube", "wikipedia", "amazon", "bing", "duckduckgo", "github", "maps")

_LEADING_FILLER = re.compile(
    r"^(?:(?:hey|hi|ok|okay)\s+(?:assistant|computer|voice\s*os)\b[,\s]*)?"
    r"(?:(?:please|can you|could you|would you|will you|i want you to|i want to|go ahead and)\s+)*",
    re.I,
)
_TRAILING_FILLER = re.compile(
    r"(?:\s+(?:please|for me|now|right now|thanks|thank you))+$", re.I
)
_APP_SUFFIX = re.compile(r"\s+(?:app|application|program)$", re.I)

_THING = r"(?:this|that|these|those|here|it)"
_POINTER = re.compile(
    rf"(?:"
    rf"(?:what|who|which|where)(?:'?s| is| are| does| do| am i| can i)?\b.*\b{_THING}"
    rf"|(?:explain|describe|summari[sz]e|translate|read|define|identify|tell me (?:more )?about|"
    rf"what do you (?:know|think) about)\b.*\b{_THING}"
    rf"|.*\b(?:i'?m|i am|am i) (?:looking|pointing) at"
    rf"|.*\bunder (?:the |my )?(?:mouse|cursor|pointer)"
    rf"|.*\b(?:selected|highlighted|marked|circled) (?:text|part|word|area|thing)"
    rf")\b.*",
)


def normalize(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[,;]", " ", text)  # speech transcripts sprinkle commas everywhere
    text = re.sub(r"[?!.:]+$", "", text.strip())
    text = _LEADING_FILLER.sub("", text)
    text = _TRAILING_FILLER.sub("", text)
    # "github dot com" -> "github.com"
    text = re.sub(r"\s+dot\s+", ".", text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_target(target: str) -> str:
    target = re.sub(r"^(?:the|my|a)\s+", "", target.strip())
    return _APP_SUFFIX.sub("", target).strip()


def parse(text: str) -> Command:
    t = normalize(text)
    if not t:
        return Command("none")

    # --- assistant control -------------------------------------------------
    if re.fullmatch(r"(?:stop listening|goodbye|good bye|bye|exit|quit|"
                    r"(?:exit|quit|close|stop|shut down) (?:the )?assistant)", t):
        return Command("exit")
    if re.fullmatch(r"help|what can you do|what can i say|commands", t):
        return Command("help")
    if re.fullmatch(r"reload (?:the )?(?:config|configuration|settings|commands)", t):
        return Command("reload")

    # --- system ------------------------------------------------------------
    _device = r"(?:the |my )?(?:computer|mac|macbook|pc|laptop|system)"
    if re.fullmatch(rf"(?:take|grab|make|capture) (?:a )?screen ?shot(?: of (?:the |my )?screen)?|screen ?shot|"
                    rf"capture (?:the |my )?screen", t):
        return Command("screenshot")
    if re.fullmatch(rf"lock(?: {_device}| (?:the |my )?screen)?|lock (?:it|up)", t):
        return Command("lock")
    if re.fullmatch(rf"(?:put|send) {_device} to sleep|go to sleep|sleep (?:mode|{_device})|"
                    rf"{_device.replace('(?:the |my )?', '')} (?:go to )?sleep", t):
        return Command("sleep")

    m = re.search(r"\bbrightness (?:to|at) (\d{1,3})(?: percent|%)?$", t)
    if m:
        return Command("brightness", "set", {"level": max(0, min(100, int(m.group(1))))})
    if re.search(r"\b(?:brightness up|(?:increase|raise|turn up) (?:the )?brightness|brighter)\b", t):
        return Command("brightness", "up")
    if re.search(r"\b(?:brightness down|(?:decrease|lower|reduce|turn down|dim) (?:the )?(?:brightness|screen)|"
                 r"dimmer|darker)\b", t):
        return Command("brightness", "down")

    if re.fullmatch(r"(?:next|skip)(?: (?:song|track|video))?|skip (?:this|it)(?: song| track)?", t):
        return Command("media", "next")
    if re.fullmatch(r"(?:previous|last|go back(?: a| one)?)(?: (?:song|track))|previous", t):
        return Command("media", "previous")
    if re.fullmatch(r"(?:pause|stop)(?: (?:the )?(?:music|song|video|playback|it))?", t):
        return Command("media", "pause")
    if re.fullmatch(r"(?:play|resume|continue|unpause)(?: (?:the )?(?:music|song|video|playback|it))?", t):
        return Command("media", "play")
    if re.fullmatch(r"play ?pause|toggle (?:playback|music)", t):
        return Command("media", "playpause")

    # --- time / date -------------------------------------------------------
    if re.search(r"\bwhat(?:'?s| is)? the time\b|\bwhat time is it\b|^time$|^tell me the time$", t):
        return Command("time")
    if re.search(r"\bwhat(?:'?s| is)? (?:the |today'?s )?(?:date|day)\b|\btoday's date\b|^date$", t):
        return Command("date")

    # --- volume ------------------------------------------------------------
    m = re.search(r"\b(?:set )?(?:the )?volume (?:to|at) (\d{1,3})(?: percent|%)?$", t)
    if m:
        return Command("volume", "set", {"level": max(0, min(100, int(m.group(1))))})
    if re.search(r"\bunmute\b", t):
        return Command("volume", "unmute")
    if re.search(r"\bmute\b", t):
        return Command("volume", "mute")
    if re.search(r"\b(?:volume up|turn (?:it |the volume )?up|increase (?:the )?volume|louder)\b", t):
        return Command("volume", "up")
    if re.search(r"\b(?:volume down|turn (?:it |the volume )?down|decrease (?:the )?volume|lower (?:the )?volume|quieter)\b", t):
        return Command("volume", "down")

    # --- what is under the mouse ("what is this", "what font is that") -------------
    if len(t.split()) <= 10 and _POINTER.fullmatch(t):
        return Command("pointer", t)

    # --- search ------------------------------------------------------------
    engines = "|".join(SEARCH_ENGINES)
    m = re.fullmatch(rf"(?:search|look up|find|look for)(?: for)? (.+?) (?:on|in|using) ({engines})", t)
    if m:
        return Command("search", m.group(1), {"engine": m.group(2)})
    m = re.fullmatch(r"(?:play|watch) (.+?) on youtube", t)
    if m:
        return Command("search", m.group(1), {"engine": "youtube"})
    # "play some lofi music" / "put on taylor swift": find it on YouTube
    m = re.fullmatch(r"(?:play|put on|watch)(?: me)? (?:some |a |an |the )?(.+)", t)
    if m:
        return Command("search", m.group(1), {"engine": "youtube"})
    m = re.fullmatch(rf"({engines})(?: search)?(?: for)? (.+)", t)
    if m and not m.group(2).startswith(("open", "close")):
        return Command("search", m.group(2), {"engine": m.group(1)})
    m = re.fullmatch(r"(?:search|look up|search the web)(?: for)? (.+)", t)
    if m:
        return Command("search", m.group(1), {"engine": "google"})

    # --- websites ----------------------------------------------------------
    m = re.fullmatch(r"(?:go to|visit|navigate to|browse to|take me to|"
                     r"open (?:the )?(?:website|site|web ?page|page)(?: for)?) (.+)", t)
    if m:
        return Command("website", _clean_target(m.group(1)))

    # --- apps --------------------------------------------------------------
    m = re.fullmatch(r"(force )?(?:close|quit|exit|kill|terminate|shut down|stop)(?: the)? (.+)", t)
    if m:
        force = bool(m.group(1)) or t.startswith(("kill", "terminate"))
        return Command("close", _clean_target(m.group(2)), {"force": force})
    m = re.fullmatch(r"force (?:close|quit) (.+)", t)
    if m:
        return Command("close", _clean_target(m.group(1)), {"force": True})

    m = re.fullmatch(r"(?:open|launch|start|run|fire up|bring up|show me|show)(?: up)? (.+)", t)
    if m:
        target = _clean_target(m.group(1))
        # "open google.com in the browser" / "open youtube in chrome"
        m2 = re.fullmatch(r"(.+?) in (?:the |my )?(?:browser|web browser)", target)
        if m2:
            return Command("website", m2.group(1))
        return Command("open", target)

    return Command("unknown", t)


HELP_TEXT = """\
Things you can say:
  open <app or website>         e.g. "open Spotify", "open youtube.com"
  close / quit <app>            e.g. "close Chrome", "force quit Word"
  go to <website>               e.g. "go to github dot com"
  search for <x> [on <site>]    sites: google, youtube, wikipedia, amazon, github, maps…
  play <x> on youtube
  volume up / down / mute / unmute / set volume to 40
  brightness up / down / set brightness to 70
  play / pause / next song / previous song
  take a screenshot / lock the screen / put the computer to sleep
  what is this / what font is this /         (about what the mouse points at,
    explain the highlighted text                 or the area you circled with it)
  what time is it / what's the date
  reload config                 re-reads your custom commands
  help
  goodbye                       stops the assistant"""
