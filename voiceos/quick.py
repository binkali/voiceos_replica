"""Quick answers that need no AI: answered locally or from one small, fast web API.

  maths              "what's 15 percent of 80", "what is 12 times 7", "square root of 144"
  unit conversions   "convert 5 miles to km", "how many ounces in a pound", "100 fahrenheit in celsius"
  currency           "100 dollars in euros" (open.er-api.com, cached)
  world time         "what time is it in Tokyo" (zoneinfo, offline)
  weather anywhere   "weather in Paris", "will it rain tomorrow" (wttr.in)
  who/what is        "who is Taylor Swift", "what is a black hole" (Wikipedia; optional)

`answer()` returns None for anything else (or when a web API fails), so the
request continues to the AI as usual. Text passed in is already normalized
(lower case, no trailing punctuation).
"""
from __future__ import annotations

import ast
import datetime as dt
import math
import operator
import re

from . import websearch
from .commands import words_to_digits

_NUM = r"-?\d+(?:\.\d+)?"


def _fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-9 and abs(x) < 1e15:
        return f"{int(round(x)):,}"
    if abs(x) >= 100:
        return f"{x:,.1f}".rstrip("0").rstrip(".")
    if abs(x) >= 1:
        return f"{x:,.2f}".rstrip("0").rstrip(".")
    return f"{x:.4g}"


def _num(word: str) -> float:
    return 1.0 if word in ("a", "an", "one") else float(word)


def _prep(text: str) -> str:
    t = words_to_digits(text.lower())
    t = re.sub(r"(\d) (?=\d{3}\b)", r"\1", t)  # "1 000" (a comma removed by normalize) -> "1000"
    return t


# ============================================================================
# Maths
# ============================================================================
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Mod: operator.mod, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("too big")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sqrt" and len(node.args) == 1:
        return math.sqrt(_eval(node.args[0]))
    raise ValueError("not maths")


_MATH_WORDS = [
    (r"\bsquare root of (" + _NUM + r")", r"sqrt(\1)"),
    (r"(" + _NUM + r") ?(?:percent|%) of (" + _NUM + r")", r"(\1/100*\2)"),
    (r"\bto the power of\b|\braised to(?: the power of)?\b", "**"),
    (r"\bsquared\b", "**2"), (r"\bcubed\b", "**3"),
    (r"\bmultiplied by\b|\btimes\b|(?<=\d) ?x ?(?=\d)", "*"),
    (r"\bdivided by\b|\bover\b", "/"),
    (r"\bplus\b|\band\b", "+"), (r"\bminus\b|\btake away\b", "-"),
    (r"\bmod(?:ulo)?\b", "%"),
]


def maths(text: str) -> str | None:
    m = re.fullmatch(r"(?:what(?:'s| is)|whats|how much is|calculate|compute|solve|work out) (.+)", text)
    expr_words = m.group(1) if m else text
    expr_words = re.sub(r"^(?:the )", "", expr_words)
    expr = _prep(expr_words)
    for rx, repl in _MATH_WORDS:
        expr = re.sub(rx, repl, expr)
    expr = expr.replace("^", "**")
    if not re.fullmatch(r"[\d\s.+\-*/%()sqrt]+", expr) or not re.search(r"\d", expr):
        return None
    if not re.search(r"[+\-*/%]|sqrt", expr.replace("**", "*")) or re.fullmatch(r"\s*-?\d+(?:\.\d+)?\s*", expr):
        return None
    try:
        value = _eval(ast.parse(expr.strip(), mode="eval"))
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, TypeError):
        return None
    if isinstance(value, complex):
        return None
    shown = re.sub(r"(\d) (?=\d{3}\b)", r"\1,", expr_words)
    return f"{shown} is {_fmt(value)}."


# ============================================================================
# Units
# ============================================================================
_UNIT_TABLE = {
    "length": {("millimeter", "millimetre", "mm"): 0.001, ("centimeter", "centimetre", "cm"): 0.01,
               ("meter", "metre"): 1.0, ("kilometer", "kilometre", "km", "k"): 1000.0,
               ("inch", "inches", "in"): 0.0254, ("foot", "feet", "ft"): 0.3048, ("yard", "yd"): 0.9144,
               ("mile", "mi"): 1609.344, ("nautical mile",): 1852.0},
    "mass": {("milligram", "mg"): 1e-6, ("gram", "g"): 0.001, ("kilogram", "kilo", "kg"): 1.0,
             ("tonne", "metric ton", "ton"): 1000.0, ("ounce", "oz"): 0.028349523125,
             ("pound", "lb", "lbs"): 0.45359237, ("stone",): 6.35029318},
    "volume": {("milliliter", "millilitre", "ml"): 0.001, ("centiliter", "centilitre", "cl"): 0.01,
               ("liter", "litre", "l"): 1.0, ("teaspoon", "tsp"): 0.00492892159, ("tablespoon", "tbsp"): 0.0147867648,
               ("fluid ounce", "fl oz"): 0.0295735296, ("cup",): 0.2365882365, ("pint",): 0.473176473,
               ("quart",): 0.946352946, ("gallon",): 3.785411784},
    "speed": {("kilometer per hour", "kilometre per hour", "km per hour", "km/h", "kph", "kmh"): 1 / 3.6,
              ("mile per hour", "miles an hour", "mph"): 0.44704, ("meter per second", "metre per second", "m/s"): 1.0,
              ("knot",): 0.514444},
    "time": {("second", "sec"): 1.0, ("minute", "min"): 60.0, ("hour", "hr"): 3600.0, ("day",): 86400.0,
             ("week",): 604800.0, ("year",): 31557600.0},
}
_UNITS: dict[str, tuple[str, float, str]] = {}  # spoken name -> (dimension, factor, display name)
for _dim, _table in _UNIT_TABLE.items():
    for _names, _factor in _table.items():
        for _name in _names:
            _UNITS[_name] = (_dim, _factor, _names[0])
            if _name not in ("k", "g", "l", "in", "lbs", "feet", "fl oz", "mph", "kph", "kmh") and "/" not in _name:
                _UNITS[_name + "s"] = (_dim, _factor, _names[0])
                if " per " in _name:
                    a, b = _name.split(" per ", 1)
                    _UNITS[f"{a}s per {b}"] = (_dim, _factor, _names[0])
_UNITS["inches"] = ("length", 0.0254, "inch")
_UNITS["feet"] = ("length", 0.3048, "foot")
_TEMPS = {"celsius": "C", "centigrade": "C", "c": "C", "fahrenheit": "F", "f": "F", "kelvin": "K", "k": "K"}


def _unit(name: str):
    name = re.sub(r"^(?:a |an |one |the )", "", name.strip())
    name = re.sub(r"^degrees? ", "", name)
    if name in _TEMPS:
        return ("temp", _TEMPS[name], name)
    return _UNITS.get(name)


def _plural(name: str, value: float) -> str:
    if abs(value - 1) < 1e-9:
        return name
    irregular = {"foot": "feet", "inch": "inches", "century": "centuries"}
    if name in irregular:
        return irregular[name]
    if " per " in name:
        a, b = name.split(" per ", 1)
        return f"{a}s per {b}"
    return name + "s"


def _convert_temp(v: float, a: str, b: str) -> float:
    c = {"C": v, "F": (v - 32) * 5 / 9, "K": v - 273.15}[a]
    return {"C": c, "F": c * 9 / 5 + 32, "K": c + 273.15}[b]


def convert(text: str, online: bool = True) -> str | None:
    t = _prep(text)
    m = re.fullmatch(rf"(?:convert |what(?:'s| is) |whats |how much is |how many \w+(?: \w+)? (?:is|are) )?"
                     rf"({_NUM}|a|an|one) (.+?) (?:in|to|into|in to|as) (.+)", t)
    if m:
        value, src, dst = _num(m.group(1)), m.group(2), m.group(3)
    else:
        m = re.fullmatch(rf"how many (.+?) (?:are |is )?(?:there )?in (?:a |an |one )?(?:({_NUM}) )?(.+)", t)
        if not m:
            return None
        dst, value, src = m.group(1), float(m.group(2) or 1), m.group(3)
    a, b = _unit(src), _unit(dst)
    if not a or not b:
        return currency(value, src, dst) if online else None
    if a[0] != b[0]:
        return None
    if a[0] == "temp":
        result = _convert_temp(value, a[1], b[1])
        names = {"C": "degrees Celsius", "F": "degrees Fahrenheit", "K": "kelvin"}
        return f"{_fmt(value)} {names[a[1]]} is {_fmt(result)} {names[b[1]]}."
    result = value * a[1] / b[1]
    return f"{_fmt(value)} {_plural(a[2], value)} is {_fmt(result)} {_plural(b[2], result)}."


# ============================================================================
# Currency
# ============================================================================
_CURRENCIES = {
    "USD": ("US dollar", ["dollar", "us dollar", "american dollar", "usd", "buck"]),
    "EUR": ("euro", ["euro", "eur"]),
    "GBP": ("British pound", ["pound", "british pound", "pound sterling", "sterling", "gbp", "quid"]),
    "JPY": ("Japanese yen", ["yen", "japanese yen", "jpy"]),
    "CNY": ("Chinese yuan", ["yuan", "renminbi", "rmb", "chinese yuan", "cny"]),
    "INR": ("Indian rupee", ["rupee", "indian rupee", "inr"]),
    "CHF": ("Swiss franc", ["swiss franc", "franc", "chf"]),
    "CAD": ("Canadian dollar", ["canadian dollar", "cad"]),
    "AUD": ("Australian dollar", ["australian dollar", "aud"]),
    "MXN": ("Mexican peso", ["mexican peso", "peso", "mxn"]),
    "KRW": ("South Korean won", ["won", "korean won", "south korean won", "krw"]),
    "BRL": ("Brazilian real", ["real", "reais", "brazilian real", "brl"]),
    "SEK": ("Swedish krona", ["swedish krona", "swedish kronor", "krona", "sek"]),
    "NOK": ("Norwegian krone", ["norwegian krone", "norwegian kroner", "nok"]),
    "DKK": ("Danish krone", ["danish krone", "danish kroner", "dkk"]),
    "PLN": ("Polish zloty", ["zloty", "polish zloty", "pln"]),
    "TRY": ("Turkish lira", ["lira", "turkish lira", "try"]),
    "ZAR": ("South African rand", ["rand", "south african rand", "zar"]),
    "RUB": ("Russian ruble", ["ruble", "rouble", "russian ruble", "rub"]),
    "HKD": ("Hong Kong dollar", ["hong kong dollar", "hkd"]),
    "SGD": ("Singapore dollar", ["singapore dollar", "sgd"]),
    "NZD": ("New Zealand dollar", ["new zealand dollar", "nzd"]),
}
_CUR_BY_NAME = {}
for _code, (_display, _names) in _CURRENCIES.items():
    for _name in _names:
        _CUR_BY_NAME[_name] = _code
        if len(_name) > 3:
            _CUR_BY_NAME[_name + "s"] = _code


def _currency_code(name: str) -> str | None:
    name = re.sub(r"^(?:a |an |one |the )", "", name.strip().lower())
    return _CUR_BY_NAME.get(name)


def currency(value: float, src: str, dst: str) -> str | None:
    a, b = _currency_code(src), _currency_code(dst)
    if not a or not b or a == b:
        return None
    try:
        rate = websearch.exchange_rate(a, b)
    except Exception:
        return None
    result = value * rate
    name_a, name_b = _CURRENCIES[a][0], _CURRENCIES[b][0]
    return (f"{_fmt(value)} {_plural(name_a, value)} is about "
            f"{result:,.2f} {_plural(name_b, result)}.").replace(".00 ", " ")


def exchange(text: str) -> str | None:
    t = _prep(text)
    m = re.fullmatch(r"(?:what(?:'s| is) )?(?:the )?exchange rate (?:of |for |from )?(?:the )?(.+?) (?:to|and|in|against) "
                     r"(?:the )?(.+)", t)
    if m:
        return currency(1, m.group(1), m.group(2))
    return None


# ============================================================================
# World time
# ============================================================================
_PLACES = {
    "uk": "Europe/London", "england": "Europe/London", "britain": "Europe/London", "scotland": "Europe/London",
    "ireland": "Europe/Dublin", "france": "Europe/Paris", "germany": "Europe/Berlin", "spain": "Europe/Madrid",
    "italy": "Europe/Rome", "netherlands": "Europe/Amsterdam", "holland": "Europe/Amsterdam",
    "switzerland": "Europe/Zurich", "austria": "Europe/Vienna", "poland": "Europe/Warsaw",
    "greece": "Europe/Athens", "turkey": "Europe/Istanbul", "russia": "Europe/Moscow", "sweden": "Europe/Stockholm",
    "norway": "Europe/Oslo", "denmark": "Europe/Copenhagen", "finland": "Europe/Helsinki",
    "portugal": "Europe/Lisbon", "belgium": "Europe/Brussels", "ukraine": "Europe/Kyiv", "kiev": "Europe/Kyiv",
    "japan": "Asia/Tokyo", "china": "Asia/Shanghai", "beijing": "Asia/Shanghai", "india": "Asia/Kolkata",
    "mumbai": "Asia/Kolkata", "delhi": "Asia/Kolkata", "new delhi": "Asia/Kolkata", "bangalore": "Asia/Kolkata",
    "korea": "Asia/Seoul", "south korea": "Asia/Seoul", "vietnam": "Asia/Ho_Chi_Minh", "thailand": "Asia/Bangkok",
    "indonesia": "Asia/Jakarta", "philippines": "Asia/Manila", "uae": "Asia/Dubai", "israel": "Asia/Jerusalem",
    "tel aviv": "Asia/Jerusalem", "saudi arabia": "Asia/Riyadh", "pakistan": "Asia/Karachi",
    "egypt": "Africa/Cairo", "nigeria": "Africa/Lagos", "kenya": "Africa/Nairobi", "south africa": "Africa/Johannesburg",
    "cape town": "Africa/Johannesburg", "brazil": "America/Sao_Paulo", "rio": "America/Sao_Paulo",
    "rio de janeiro": "America/Sao_Paulo", "argentina": "America/Argentina/Buenos_Aires",
    "buenos aires": "America/Argentina/Buenos_Aires", "mexico": "America/Mexico_City", "colombia": "America/Bogota",
    "peru": "America/Lima", "chile": "America/Santiago", "canada": "America/Toronto", "ottawa": "America/Toronto",
    "montreal": "America/Toronto", "australia": "Australia/Sydney", "new zealand": "Pacific/Auckland",
    "san francisco": "America/Los_Angeles", "seattle": "America/Los_Angeles", "california": "America/Los_Angeles",
    "las vegas": "America/Los_Angeles", "san diego": "America/Los_Angeles", "portland": "America/Los_Angeles",
    "texas": "America/Chicago", "dallas": "America/Chicago", "houston": "America/Chicago", "austin": "America/Chicago",
    "boston": "America/New_York", "miami": "America/New_York", "washington": "America/New_York",
    "washington dc": "America/New_York", "atlanta": "America/New_York", "philadelphia": "America/New_York",
    "florida": "America/New_York", "nyc": "America/New_York", "colorado": "America/Denver",
    "arizona": "America/Phoenix", "hawaii": "Pacific/Honolulu", "alaska": "America/Anchorage",
    "east coast": "America/New_York", "west coast": "America/Los_Angeles",
}
_tz_index: dict[str, str] | None = None


def _timezone(place: str) -> str | None:
    global _tz_index
    place = re.sub(r"^(?:the )", "", place.strip())
    if place in _PLACES:
        return _PLACES[place]
    if _tz_index is None:
        try:
            import zoneinfo
            _tz_index = {}
            for name in zoneinfo.available_timezones():
                city = name.rsplit("/", 1)[-1].replace("_", " ").lower()
                if "/" in name and not name.startswith(("Etc/", "SystemV/", "US/")):
                    _tz_index.setdefault(city, name)
        except Exception:
            _tz_index = {}
    return _tz_index.get(place)


def world_time(text: str, now: dt.datetime | None = None) -> str | None:
    m = re.fullmatch(r"(?:what(?:'s| is) the (?:current )?time|what time is it(?: now| right now)?|"
                     r"(?:the )?(?:current |local )?time|what time(?:'s| is) it) (?:in|at|over in) (.+?)"
                     r"(?: (?:now|right now))?", text)
    if not m:
        return None
    place = m.group(1)
    tz = _timezone(place)
    if not tz:
        return None
    from zoneinfo import ZoneInfo
    there = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ZoneInfo(tz))
    here = (now or dt.datetime.now(dt.timezone.utc)).astimezone()
    clock = there.strftime("%I:%M %p").lstrip("0")
    day = ""
    if there.date() != here.date():
        day = f" on {there.strftime('%A')}"
    return f"In {place.title()} it's {clock}{day}."


# ============================================================================
# Weather anywhere
# ============================================================================
def _day(word: str | None) -> int:
    return {"tomorrow": 1, "the day after tomorrow": 2}.get(word or "", 0)


def weather_query(text: str) -> tuple[str, int] | None:
    """(location, day) if this asks about the weather, else None."""
    when = r"(today|tonight|tomorrow|the day after tomorrow)"
    patterns = [
        rf"(?:what(?:'s| is| will)|how(?:'s| is)) the weather(?: going to)?(?: be)?(?: like)?(?: {when})?"
        rf"(?: (?:in|at|for) (?P<loc>.+?))?(?: {when})?",
        rf"(?:the )?weather(?: forecast)?(?: {when})?(?: (?:in|for|at) (?P<loc>.+?))?(?: {when})?",
        rf"(?:the )?(?:forecast|weather forecast)(?: for)?(?: {when})?(?: (?:in|for|at) (?P<loc>.+?))?",
        rf"(?:will|is) it (?:going to )?(?:rain|snow|be (?:sunny|cold|hot|warm|windy|cloudy|nice))(?: {when})?"
        rf"(?: (?:in|at) (?P<loc>.+?))?(?: {when})?",
        rf"do i need (?:an |a )?(?:umbrella|jacket|coat)(?: {when})?(?: (?:in|at) (?P<loc>.+?))?(?: {when})?",
    ]
    for rx in patterns:
        m = re.fullmatch(rx, text)
        if m:
            words = [g for g in m.groups() if g in ("today", "tonight", "tomorrow", "the day after tomorrow")]
            return (m.group("loc") or "").strip(), _day(words[0] if words else None)
    return None


def weather(text: str) -> str | None:
    q = weather_query(text)
    if q is None:
        return None
    location, day = q
    try:
        return websearch.weather(location, day, timeout=6)
    except Exception:
        return None


# ============================================================================
# Who / what is (Wikipedia)
# ============================================================================
_NO_WIKI = re.compile(r"\b(?:you|your|i|me|my|we|our|this|that|these|those|it|he|she|they|him|her|them|"
                      r"current|latest|now|today|president|ceo|leader|winner|champion|weather|time|date|"
                      r"day|news|score|price)\b")
_STOP = {"a", "an", "the", "of", "and", "in", "on", "for"}


def who_what(text: str) -> str | None:
    m = (re.fullmatch(r"who (?:is|was) (?P<q>(?!the\b).+)", text)
         or re.fullmatch(r"what (?:is|are|was|were) (?:a|an) (?P<q>.+)", text)
         or re.fullmatch(r"tell me about (?P<q>(?!the\b).+)", text))
    if not m:
        return None
    query = m.group("q").strip()
    if _NO_WIKI.search(query) or len(query.split()) > 5 or re.search(r"\d", query):
        return None
    try:
        found = websearch.wikipedia_summary(query)
    except Exception:
        return None
    if not found:
        return None
    title, extract = found
    q_words = {w for w in re.findall(r"\w+", query.lower()) if w not in _STOP}
    t_words = {w for w in re.findall(r"\w+", re.sub(r"\(.*?\)", "", title).lower()) if w not in _STOP}
    singular = {w.rstrip("s") for w in q_words}
    if not (q_words <= t_words or singular <= {w.rstrip("s") for w in t_words}) or len(t_words) > len(q_words) + 1:
        return None  # the article is about something else
    if len(extract) > 320:
        cut = extract[:320].rsplit(". ", 1)[0]
        extract = cut + "." if len(cut) > 60 else extract[:320].rsplit(" ", 1)[0] + "…"
    return extract


# ============================================================================
def answer(text: str, wikipedia: bool = True, online: bool = True) -> str | None:
    """A quick answer for this (normalized) sentence, or None.

    online=False: only what can be worked out on this computer (used for speech that
    wasn't addressed to the assistant, so background talk never triggers web requests)."""
    for fn in (world_time, maths):
        result = fn(text)
        if result:
            return result
    result = convert(text, online)
    if result or not online:
        return result
    result = exchange(text) or weather(text)
    if result:
        return result
    return who_what(text) if wikipedia else None
