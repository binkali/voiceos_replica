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


# --- durations and clock times ("10 minutes", "an hour and a half", "5:30 pm") ----------
_UNITS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
          "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}
_DUR_UNIT = {"h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
             "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
             "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1}


def words_to_digits(text: str) -> str:
    """'twenty five minutes' -> '25 minutes', 'a minute' -> '1 minute'."""
    out, i, toks = [], 0, text.split()
    while i < len(toks):
        w = toks[i]
        if w in _TENS:
            n = _TENS[w]
            if i + 1 < len(toks) and toks[i + 1] in _UNITS and _UNITS[toks[i + 1]] < 10:
                n += _UNITS[toks[i + 1]]
                i += 1
            out.append(str(n))
        elif w in _UNITS:
            out.append(str(_UNITS[w]))
        elif w in ("a", "an") and i + 1 < len(toks) and toks[i + 1] in _DUR_UNIT:
            out.append("1")
        else:
            out.append(w)
        i += 1
    return " ".join(out)


def parse_duration(text: str) -> float | None:
    """Seconds in '10 minutes', '1 hour and 30 minutes', 'an hour and a half', '90 sec'; else None."""
    t = text.lower().strip()
    t = re.sub(r"\bhalf an hour\b", "30 minutes", t)
    t = re.sub(r"\bhalf a minute\b", "30 seconds", t)
    t = re.sub(r"\bquarter of an hour\b|\ba quarter hour\b", "15 minutes", t)
    t = words_to_digits(t.replace("-", " "))
    t = re.sub(r"(\d+) (hours?|minutes?) and a half", lambda m: f"{float(m.group(1)) + 0.5} {m.group(2)}", t)
    total, pos = 0.0, 0
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*([a-z]+)", t):
        if m.group(2) not in _DUR_UNIT or re.sub(r"[\s,]|and", "", t[pos:m.start()]):
            return None
        total += float(m.group(1)) * _DUR_UNIT[m.group(2)]
        pos = m.end()
    if pos == 0 or re.sub(r"[\s,.]|and", "", t[pos:]) or total <= 0:
        return None
    return total


def parse_clock(text: str) -> dict | None:
    """'5 pm' / '5:30' / '17:45' / 'noon' -> {"hour", "minute", "exact"} (exact: am/pm or 24h given)."""
    t = text.lower().strip().replace(".", "")
    if t in ("noon", "midday"):
        return {"hour": 12, "minute": 0, "exact": True}
    if t == "midnight":
        return {"hour": 0, "minute": 0, "exact": True}
    t = words_to_digits(t)
    m = re.fullmatch(r"(\d{1,2})(?:(?::|\s)(\d{2}))?\s*(am|pm|a m|p m|o'?clock)?", t)
    if not m:
        return None
    hour, minute, suffix = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").replace(" ", "")
    if hour > 23 or minute > 59:
        return None
    if suffix in ("am", "pm"):
        if hour > 12 or hour == 0:
            return None
        hour = hour % 12 + (12 if suffix == "pm" else 0)
        return {"hour": hour, "minute": minute, "exact": True}
    return {"hour": hour, "minute": minute, "exact": hour > 12 or hour == 0}


def _reminder(t: str) -> Command | None:
    """'remind me in 10 minutes to call mom' / 'remind me to call mom at 5 pm'."""
    m = re.fullmatch(r"remind me (.+)", t)
    if not m:
        return None
    rest = m.group(1)
    what = r"(?:to|that|about|of) (?P<what>.+?)"
    for rx in (rf"(?:in|after) (?P<when>.+?) {what}", rf"{what} (?:in|after) (?P<when>.+)"):
        m = re.fullmatch(rx, rest)
        if m and parse_duration(m.group("when")):
            return Command("reminder", m.group("what"), {"seconds": parse_duration(m.group("when"))})
    for rx in (rf"(?:at|by) (?P<when>.+?) {what}", rf"{what} (?:at|by) (?P<when>.+)"):
        m = re.fullmatch(rx, rest)
        if m and parse_clock(m.group("when")):
            return Command("reminder", m.group("what"), {"clock": parse_clock(m.group("when"))})
    return Command("reminder", rest, {})  # couldn't tell when: the assistant asks to rephrase


def _personal(t: str) -> Command | None:
    """Timers, reminders, memory, clipboard, page summary and typing."""
    # timers
    m = (re.fullmatch(r"(?:set|start|create|make|put on)(?: me)?(?: a| an| the)? (?:timer|countdown)(?: for| of)? (.+)", t)
         or re.fullmatch(r"(?:set|start|create|make)(?: me)?(?: a| an)? (.+?) (?:timer|countdown)", t)
         or re.fullmatch(r"(?:timer|countdown)(?: for)? (.+)", t)
         or re.fullmatch(r"(.+?) timer", t))
    if m and parse_duration(m.group(1)):
        return Command("timer", "", {"seconds": parse_duration(m.group(1))})
    if re.fullmatch(r"(?:cancel|stop|delete|clear|remove|turn off)(?: the| my| all(?: of)?(?: my| the)?)? "
                    r"(?:timers?|reminders?|alarms?|countdowns?)", t):
        kind = "reminder" if "reminder" in t else ("timer" if re.search(r"timer|countdown|alarm", t) else None)
        return Command("cancel_timers", kind or "")
    if re.fullmatch(r"how (?:much time|long)(?: is|'s)? (?:left|remaining)(?: on (?:the|my) timer)?|"
                    r"(?:what|which|list|show me|show)(?: are)?(?: my| the)? (?:timers|reminders)(?: do i have)?|"
                    r"do i have any (?:timers|reminders)", t):
        return Command("timers")
    if t.startswith("remind me "):
        return _reminder(t)

    # memory
    if re.fullmatch(r"what do you (?:remember|know)(?: about me)?|what (?:have|did) i (?:told|tell) you(?: to remember)?|"
                    r"what did you remember", t):
        return Command("recall")
    m = re.fullmatch(r"(?:please )?remember (?:that )?(.+)", t)
    if m and m.group(1) not in ("this", "that", "it"):
        return Command("remember", m.group(1))
    if re.fullmatch(r"forget (?:everything|all of (?:it|that)|all|what i told you|everything i told you)", t):
        return Command("forget", "")
    m = re.fullmatch(r"forget (?:about |that )?(.+)", t)
    if m:
        return Command("forget", m.group(1))

    # clipboard
    copied = r"(?:what i(?: just)? copied|(?:my|the) clipboard|the copied text|what'?s (?:in|on) (?:my|the) clipboard)"
    m = re.fullmatch(rf"(summari[sz]e|explain|read(?: out)?|read me|translate|proofread|fix|correct|check)(?: me)? "
                     rf"{copied}(?: (?:to|into|in) (\w+))?", t)
    if m:
        action = {"summarise": "summarize", "read out": "read", "read me": "read", "fix": "proofread",
                  "correct": "proofread", "check": "proofread"}.get(m.group(1), m.group(1))
        return Command("clipboard", action, {"lang": m.group(2) or ""})
    if re.fullmatch(r"what'?s (?:in|on) (?:my|the) clipboard|what did i copy", t):
        return Command("clipboard", "read", {"lang": ""})

    # the web page in the front browser window
    page = r"(?:page|web ?page|website|site|article|tab|post|blog post)"
    if (re.fullmatch(rf"(?:summari[sz]e|tl ?dr|give me (?:a |the )?summary of|what'?s the gist of|sum up)"
                     rf"(?: this| the| the current| my current| this web)? {page}", t)
            or re.fullmatch(rf"what(?:'s| is) (?:this|the) {page} about", t)):
        return Command("page", t)

    # dictation
    m = re.fullmatch(r"(?:type|dictate)(?: out)?(?: the words?)? (.+)", t)
    if m:
        return Command("type", m.group(1))
    return None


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
    personal = _personal(t)
    if personal:
        return personal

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


_YES = re.compile(r"\b(?:yes|yeah|yep|yup|sure|do it|go ahead|ok|okay|confirm|please do|correct|right)\b", re.I)
_NO = re.compile(r"\b(?:no|nope|don't|do not|cancel|stop|never ?mind|wait)\b", re.I)


def is_yes(text: str | None) -> bool:
    """Is this spoken answer a clear yes?"""
    return bool(text and _YES.search(text) and not _NO.search(text))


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
  what time is it / what's the date / what time is it in Tokyo
  what's 15 percent of 80 / convert 5 miles to km / 100 dollars in euros
  weather in Paris / will it rain tomorrow
  set a timer for 10 minutes / remind me in 20 minutes to call mom /
    remind me to stretch at 5 pm / cancel my timers / how much time is left
  remember that my gym is FitX / what do you remember / forget about my gym
  summarize what I copied / translate my clipboard to Spanish
  summarize this page / type <text>
  reload config                 re-reads your custom commands
  help
  goodbye                       stops the assistant"""
