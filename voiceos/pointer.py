"""'What is this?' — figure out what the mouse points at, without any image recognition.

1. Mouse path: a background listener remembers recent mouse movement. If the user
   just drew a loop around something, that area is used; otherwise the point
   under the cursor.
2. Screen element: the OS accessibility API names the element(s) there (text,
   role such as heading/link/button, link target) and, in browsers, the page URL.
3. Source code: the page's HTML (and its CSS) is downloaded and checked for title,
   description, site name, language, fonts, and the hovered element's tag,
   classes, link and font.

The collected facts are returned as compact text; the assistant turns them into
a spoken answer.
"""
from __future__ import annotations

import collections
import html as html_lib
import json
import math
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


def _accept_language() -> str:
    """Ask for the page in the user's own language, so it matches what's on screen."""
    langs = []
    if IS_MAC:
        out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        langs = re.findall(r'"?([a-z]{2}(?:-[A-Za-z]+)?)"?', out)
    if not langs:
        import locale
        loc = (locale.getlocale()[0] or "en_US").replace("_", "-")
        langs = [loc, loc.split("-")[0]]
    langs = list(dict.fromkeys(langs + ["en"]))[:4]
    return ",".join(l if i == 0 else f"{l};q={0.9 - i / 10:.1f}" for i, l in enumerate(langs))


UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept-Language": _accept_language()}


# ============================================================================
# 1. Mouse path / circle detection
# ============================================================================
class MouseTracker:
    """Keeps the last few seconds of mouse movement."""

    def __init__(self, keep_s: float = 20.0):
        self.keep_s = keep_s
        self.moves: collections.deque = collections.deque(maxlen=4000)
        self._listener = None
        self._polling = False

    def start(self) -> bool:
        if IS_LINUX:
            return self._start_linux()
        try:
            from pynput import mouse
            self._listener = mouse.Listener(on_move=self._on_move)
            self._listener.daemon = True
            self._listener.start()
            return True
        except Exception as e:
            print(f"⚠️  Mouse tracking unavailable ({e}); circling won't work, pointing still does.")
            return False

    def _on_move(self, x, y):
        self.moves.append((time.monotonic(), float(x), float(y)))

    def _start_linux(self) -> bool:
        """X11: follow the mouse by asking the X server where it is (50 times a second, cheap).
        Wayland doesn't tell apps where the mouse is, so circling can't work there."""
        from . import linuxsupport
        if linuxsupport.mouse_position() is None:
            if linuxsupport.is_wayland():
                print("ℹ️  Wayland doesn't share the mouse position, so 'what is this' uses the highlighted "
                      "text and a screenshot instead of the spot under the mouse.")
            return False
        self._polling = True

        def poll():
            last = None
            while self._polling:
                pos = linuxsupport.mouse_position()
                if pos and pos != last:
                    self._on_move(*pos)
                    last = pos
                time.sleep(0.02)
        threading.Thread(target=poll, name="mouse", daemon=True).start()
        return True

    def stop(self) -> None:
        self._polling = False
        if self._listener:
            self._listener.stop()

    def recent_circle(self, within_s: float = 15.0):
        return find_circle(list(self.moves), time.monotonic() - within_s)


def find_circle(moves: list[tuple[float, float, float]], since: float):
    """Return (left, top, right, bottom) of the most recent loop drawn with the mouse, or None.

    A loop is a stroke (movement without a pause > 0.35 s) that ends near where it
    started, is at least 40 px across, and travels about as far as its outline.
    """
    moves = [m for m in moves if m[0] >= since]
    strokes, current = [], []
    for m in moves:
        if current and m[0] - current[-1][0] > 0.35:
            strokes.append(current)
            current = []
        current.append(m)
    if current:
        strokes.append(current)

    for stroke in reversed(strokes):
        if len(stroke) < 8:
            continue
        xs, ys = [p[1] for p in stroke], [p[2] for p in stroke]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w < 40 or h < 25 or w > 2500 or h > 1600:
            continue
        length = sum(math.dist(a[1:], b[1:]) for a, b in zip(stroke, stroke[1:]))
        gap = math.dist(stroke[0][1:], stroke[-1][1:])
        perimeter = 2 * (w + h)
        if gap <= 0.45 * max(w, h) and 0.6 * perimeter <= length <= 3.5 * perimeter:
            return (min(xs), min(ys), max(xs), max(ys))
    return None


def mouse_position() -> tuple[float, float] | None:
    """Where the mouse is, in screen pixels; None where the OS won't say (Linux on Wayland)."""
    if IS_LINUX:
        from .linuxsupport import mouse_position as x11_position
        return x11_position()
    from pynput.mouse import Controller
    x, y = Controller().position
    return float(x), float(y)


# ============================================================================
# 2. Screen elements via accessibility
# ============================================================================
@dataclass
class ScreenInfo:
    app: str = ""
    window_title: str = ""
    page_url: str = ""
    elements: list[dict] = field(default_factory=list)  # {"role", "text", "link"}
    selected_text: str = ""


_BROWSERS = ("firefox", "safari", "chrome", "chromium", "brave", "edge", "arc", "opera", "vivaldi",
             "msedge", "zen", "librewolf")


def is_browser(app: str) -> bool:
    return any(b in app.lower() for b in _BROWSERS)


# ---------------------------------------------------------------- macOS ------
_enabled_pids: set[int] = set()


def _ax():
    import ApplicationServices as AS
    return AS


def _ax_attr(el, name):
    AS = _ax()
    err, value = AS.AXUIElementCopyAttributeValue(el, name, None)
    return value if err == 0 else None


def _ax_text(el) -> str:
    for name in ("AXValue", "AXTitle", "AXDescription"):
        v = _ax_attr(el, name)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _ax_enable_app(pid: int) -> None:
    """Browsers only build their web-content accessibility tree when asked to."""
    if pid in _enabled_pids:
        return
    AS = _ax()
    app = AS.AXUIElementCreateApplication(pid)
    AS.AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)     # Chromium, Electron
    AS.AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface", True)   # Firefox, Safari
    _enabled_pids.add(pid)
    time.sleep(0.6)


def _mac_describe_point(x: float, y: float) -> tuple[dict | None, str, int]:
    """Element at (x, y) -> ({"role", "text", "link"}, page_url, pid)."""
    AS = _ax()
    system = AS.AXUIElementCreateSystemWide()
    err, el = AS.AXUIElementCopyElementAtPosition(system, x, y, None)
    if err != 0 or el is None:
        return None, "", 0
    err, pid = AS.AXUIElementGetPid(el, None)
    if pid and pid not in _enabled_pids:
        _ax_enable_app(pid)
        err, el = AS.AXUIElementCopyElementAtPosition(system, x, y, None)
        if err != 0 or el is None:
            return None, "", pid

    info = {"role": "", "text": "", "link": ""}
    page_url = ""
    node, depth = el, 0
    while node is not None and depth < 25:
        role = _ax_attr(node, "AXRole") or ""
        text = _ax_text(node)
        if role == "AXWebArea":
            url = _ax_attr(node, "AXURL")
            page_url = str(url.absoluteString() if hasattr(url, "absoluteString") else url or "")
            break
        if role in ("AXWindow", "AXApplication"):
            break
        if not info["role"] and role not in ("AXGroup", "AXUnknown"):
            info["role"] = role.removeprefix("AX")
        if role == "AXStaticText" and depth == 0:
            info["role"] = ""  # prefer the meaningful parent (heading, link, button…)
        if not info["text"] and text:
            info["text"] = text
        if role == "AXLink" and not info["link"]:
            url = _ax_attr(node, "AXURL")
            info["link"] = str(url.absoluteString() if hasattr(url, "absoluteString") else url or "")
            info["role"] = "Link"
        if role == "AXHeading":
            info["role"] = f"Heading (level {_ax_attr(node, 'AXValue') or '?'})"
            info["text"] = info["text"] or _ax_attr(node, "AXTitle") or ""
        if role == "AXImage":
            info["role"] = "Image"
        node = _ax_attr(node, "AXParent")
        depth += 1
    info["role"] = info["role"] or "Text"
    return info, page_url, pid


def _mac_selected_text() -> str:
    AS = _ax()
    focused = _ax_attr(AS.AXUIElementCreateSystemWide(), "AXFocusedUIElement")
    text = _ax_attr(focused, "AXSelectedText") if focused is not None else None
    return text.strip() if isinstance(text, str) else ""


def _mac_front_app() -> tuple[str, str]:
    script = ('tell application "System Events" to set p to first application process whose frontmost is true\n'
              'tell application "System Events" to set t to ""\n'
              'try\n tell application "System Events" to set t to name of front window of p\nend try\n'
              'return (name of p) & "\n" & t')
    out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    name, _, title = out.strip().partition("\n")
    return name, title


def _mac_screen_info(points: list[tuple[float, float]]) -> ScreenInfo:
    info = ScreenInfo()
    info.app, info.window_title = _mac_front_app()
    seen, pid = set(), 0
    for x, y in points:
        el, url, el_pid = _mac_describe_point(x, y)
        pid = pid or el_pid
        info.page_url = info.page_url or url
        if el and el["text"] and el["text"] not in seen:
            seen.add(el["text"])
            info.elements.append(el)
    if not info.window_title and pid:
        window = _ax_attr(_ax().AXUIElementCreateApplication(pid), "AXFocusedWindow")
        info.window_title = (_ax_attr(window, "AXTitle") or "") if window is not None else ""
    info.selected_text = _mac_selected_text()
    return info


# -------------------------------------------------------------- Windows ------
_WIN_PS = r"""
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$T = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$out = @{ elements = @(); url = ""; app = ""; title = "" }
foreach ($p in $args[0] | ConvertFrom-Json) {
  try {
    $el = $A::FromPoint((New-Object System.Windows.Point($p[0], $p[1])))
    $role = $el.Current.ControlType.ProgrammaticName -replace 'ControlType.', ''
    $out.elements += @{ role = $role; text = $el.Current.Name; link = "" }
  } catch {}
}
$h = Add-Type -MemberDefinition '[DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();' -Name W -PassThru
$win = $A::FromHandle($h::GetForegroundWindow())
$out.title = $win.Current.Name
$out.app = (Get-Process -Id $win.Current.ProcessId).ProcessName
$cond = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
foreach ($e in $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)) {
  try { $v = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
        if ($v -match '^(https?://)?[\w-]+(\.[\w-]+)+') { $out.url = $v; break } } catch {}
}
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out | ConvertTo-Json -Depth 4 -Compress
"""


def _win_screen_info(points: list[tuple[float, float]]) -> ScreenInfo:
    info = ScreenInfo()
    pts = json.dumps([[round(x), round(y)] for x, y in points])
    from .winsupport import NO_WINDOW
    r = subprocess.run(["powershell", "-NoProfile", "-Command", _WIN_PS, pts],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, **NO_WINDOW)
    try:
        data = json.loads(r.stdout or "{}")
    except ValueError:
        return info
    info.app, info.window_title = data.get("app", ""), data.get("title", "")
    url = data.get("url", "")
    info.page_url = url if not url or url.startswith("http") else "https://" + url
    els = data.get("elements") or []
    seen = set()
    for el in els if isinstance(els, list) else [els]:
        if el.get("text") and el["text"] not in seen:
            seen.add(el["text"])
            info.elements.append(el)
    return info


# ---------------------------------------------------------------- Linux ------
def _linux_screen_info(points: list[tuple[float, float]]) -> ScreenInfo:
    """The front window (X11) and the highlighted text. Reading single elements would need
    AT-SPI bindings; the screenshot sent to Gemini covers what is under the mouse instead."""
    from . import linuxsupport
    info = ScreenInfo()
    info.app, info.window_title, _ = linuxsupport.active_window()
    info.selected_text = linuxsupport.selected_text()[:2000]
    if is_browser(info.app):
        info.page_url = _linux_browser_url(info.app)
    return info


def _mozlz4(data: bytes) -> bytes:
    """Firefox's .jsonlz4 files: a small header, then one LZ4 block."""
    if not data.startswith(b"mozLz40\0"):
        raise ValueError("not a mozlz4 file")
    src, out, i = data[12:], bytearray(), 0
    n = len(src)
    while i < n:
        token = src[i]
        i += 1
        length = token >> 4
        if length == 15:
            while True:
                b = src[i]
                i += 1
                length += b
                if b != 255:
                    break
        out += src[i:i + length]
        i += length
        if i >= n:
            break
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        length = token & 15
        if length == 15:
            while True:
                b = src[i]
                i += 1
                length += b
                if b != 255:
                    break
        length += 4
        start = len(out) - offset
        if offset >= length:
            out += out[start:start + length]
        else:  # the copy overlaps what it is writing: repeat the pattern
            pattern = bytes(out[start:])
            out += (pattern * (length // len(pattern) + 1))[:length]
    return bytes(out)


def _firefox_url() -> str:
    """URL of the selected tab of Firefox's front window, from its session file (works on
    Wayland too; Firefox writes it every 15 seconds, so a tab opened just now may be missed)."""
    from pathlib import Path
    home = Path.home()
    roots = [home / ".mozilla/firefox", home / ".config/mozilla/firefox",
             home / "snap/firefox/common/.mozilla/firefox", home / ".var/app/org.mozilla.firefox/.mozilla/firefox",
             home / ".var/app/org.mozilla.firefox/config/mozilla/firefox", home / ".librewolf"]
    files = [f for r in roots if r.is_dir() for f in r.glob("*/sessionstore-backups/recovery.jsonlz4")]
    if not files:
        return ""
    newest = max(files, key=lambda f: f.stat().st_mtime)
    try:
        session = json.loads(_mozlz4(newest.read_bytes()))
        windows = session.get("windows") or []
        win = windows[max(0, min(len(windows), session.get("selectedWindow") or 1) - 1)]
        tabs = win.get("tabs") or []
        tab = tabs[max(0, min(len(tabs), win.get("selected") or 1) - 1)]
        entries = tab.get("entries") or []
        url = entries[max(0, min(len(entries), tab.get("index") or len(entries)) - 1)].get("url", "")
        return url if url.startswith("http") else ""
    except (OSError, ValueError, IndexError, KeyError, TypeError):
        return ""


def _copy_address_bar() -> str:
    """X11 only: copy the address bar (Ctrl+L, Ctrl+C) with xdotool and read it back."""
    from . import linuxsupport
    from .actions import desktop
    if linuxsupport.is_wayland() or not linuxsupport.which("xdotool"):
        return ""
    before = desktop.clipboard_text()
    linuxsupport.run(["xdotool", "key", "--clearmodifiers", "ctrl+l", "ctrl+c", "Escape"], timeout=5)
    time.sleep(0.3)
    url = desktop.clipboard_text().strip()
    if before and before != url and linuxsupport.which("xclip"):
        subprocess.run(["xclip", "-selection", "clipboard"], input=before, text=True, timeout=5)  # put it back
    return url if url.startswith("http") and " " not in url else ""


def _linux_browser_url(app: str) -> str:
    if any(b in (app or "").lower() for b in ("firefox", "librewolf", "zen")):
        return _firefox_url() or _copy_address_bar()
    return _copy_address_bar()


def screen_info(points: list[tuple[float, float]]) -> ScreenInfo:
    if IS_MAC:
        return _mac_screen_info(points)
    if IS_WINDOWS:
        return _win_screen_info(points)
    if IS_LINUX:
        return _linux_screen_info(points)
    return ScreenInfo()


def sample_points(box) -> list[tuple[float, float]]:
    """A 4x3 grid inside the circled area (plus its centre)."""
    l, t, r, b = box
    pts = [((l + r) / 2, (t + b) / 2)]
    for i in range(4):
        for j in range(3):
            pts.append((l + (r - l) * (i + 0.5) / 4, t + (b - t) * (j + 0.5) / 3))
    return pts


# ============================================================================
# 3. Source code analysis
# ============================================================================
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(s or "")).strip().lower()


class _PageParser(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
            "source", "track", "wbr"}

    def __init__(self, needles: list[str]):
        super().__init__(convert_charrefs=True)
        self.needles = [n for n in (_norm(x)[:80] for x in needles) if len(n) >= 3]
        self.title, self.lang = "", ""
        self.meta: dict[str, str] = {}
        self.stylesheets: list[str] = []
        self.font_links: list[str] = []
        self.styles: list[str] = []
        self.matches: dict[str, dict] = {}
        self.stack: list[tuple[str, dict]] = []
        self._in = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or a.get("itemprop") or "").lower()
            if key and a.get("content"):
                self.meta.setdefault(key, a["content"])
        elif tag == "link":
            rel, href = a.get("rel", "").lower(), a.get("href", "")
            if "stylesheet" in rel and href:
                (self.font_links if "fonts.googleapis" in href or "use.typekit" in href
                 else self.stylesheets).append(href)
            elif "fonts.googleapis" in href:
                self.font_links.append(href)
        if tag in ("title", "style", "script"):
            self._in = tag
        if tag not in self.VOID:
            self.stack.append((tag, a))
        elif tag == "img" and self.needles:
            alt = _norm(a.get("alt", ""))
            for n in self.needles:
                if n not in self.matches and alt and (n in alt or alt in n):
                    self.matches[n] = {"tag": "img", "attrs": a, "ancestors": [t for t, _ in self.stack[-4:]]}

    def handle_endtag(self, tag):
        if self._in == tag:
            self._in = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._in == "title":
            self.title += data
            return
        if self._in == "style":
            self.styles.append(data)
            return
        if self._in == "script" or not self.stack or not self.needles:
            return
        text = _norm(data)
        if len(text) < 3:
            return
        for n in self.needles:
            if n not in self.matches and (n in text or (len(text) >= 8 and text in n)):
                tag, attrs = self.stack[-1]
                link = next((a.get("href") for t, a in reversed(self.stack) if t == "a" and a.get("href")), "")
                self.matches[n] = {"tag": tag, "attrs": attrs, "link": link,
                                   "ancestors": [t + ("." + a["class"].split()[0] if a.get("class") else "")
                                                 for t, a in self.stack[-5:-1]],
                                   "classes": [c for _, a in self.stack[-5:] for c in a.get("class", "").split()]}


def _fetch(url: str, limit: int = 1_500_000, timeout: float = 8, lang: str | None = None) -> str:
    headers = dict(UA, **({"Accept-Language": lang} if lang else {}))
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(limit)
        charset = r.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, "replace")


_FONT_RULE = re.compile(r"([^{}]+)\{[^{}]*?font-family\s*:\s*([^;}]+)", re.I)
_FONT_FACE = re.compile(r"@font-face\s*\{[^}]*?font-family\s*:\s*['\"]?([^;'\"}]+)", re.I)
_CSS_VAR = re.compile(r"(--[\w-]+)\s*:\s*([^;}]+)")
_GENERIC = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "inherit", "initial",
            "-apple-system", "blinkmacsystemfont", "ui-sans-serif", "ui-serif", "ui-monospace", "emoji",
            "apple color emoji", "segoe ui emoji", "segoe ui symbol", "noto color emoji", "unset"}


def _first_font(value: str, variables: dict[str, str]) -> str:
    for _ in range(3):  # resolve var(--x) a few levels deep
        value = re.sub(r"var\((--[\w-]+)[^)]*\)", lambda m: variables.get(m.group(1), ""), value)
    for part in value.split(","):
        name = part.strip().strip("'\"").strip()
        if name and name.lower() not in _GENERIC and not name.startswith("var("):
            return name
    return ""


@dataclass
class PageFacts:
    url: str
    title: str = ""
    description: str = ""
    site_name: str = ""
    language: str = ""
    generator: str = ""
    fonts: list[str] = field(default_factory=list)
    body_font: str = ""
    elements: dict[str, dict] = field(default_factory=dict)  # needle -> {tag, classes, link, font}
    error: str = ""


_page_cache: dict[str, tuple[float, PageFacts]] = {}


def analyze_page(url: str, element_texts: list[str]) -> PageFacts:
    key = url + "|" + "|".join(element_texts)
    if key in _page_cache and time.time() - _page_cache[key][0] < 300:
        return _page_cache[key][1]
    facts = PageFacts(url=url)

    def parse(lang=None):
        parser = _PageParser(element_texts)
        try:
            parser.feed(_fetch(url, lang=lang))
        except UnicodeError:
            pass
        return parser

    try:
        p = parse()
    except Exception as e:
        facts.error = f"could not download the page source ({type(e).__name__})"
        return facts
    # Sites may show you another language than they serve us (account setting, cookie).
    # If the on-screen texts aren't in the source, try the user's other languages.
    wanted = len(p.needles)
    other_langs = [l.split(";")[0] for l in UA["Accept-Language"].split(",")[1:]]
    for lang in dict.fromkeys(l.split("-")[0] for l in other_langs):
        if wanted == 0 or len(p.matches) * 2 >= wanted:
            break
        try:
            alt = parse(lang)
        except Exception:
            continue
        if len(alt.matches) > len(p.matches):
            p = alt
    m = p.meta
    facts.title = _norm(p.title).title() if p.title.isupper() else re.sub(r"\s+", " ", p.title).strip()
    facts.description = m.get("description") or m.get("og:description") or m.get("twitter:description", "")
    facts.site_name = m.get("og:site_name") or m.get("application-name", "")
    facts.language = p.lang
    facts.generator = m.get("generator", "")

    # CSS: inline <style> blocks + up to 3 external stylesheets
    css = "\n".join(p.styles)
    for href in p.stylesheets[:3]:
        try:
            css += "\n" + _fetch(urllib.parse.urljoin(url, href), limit=800_000, timeout=5)
        except Exception:
            pass
    fonts: list[str] = []
    for href in p.font_links:  # Google Fonts: family=Roboto:wght@400|Open+Sans
        for fam in re.findall(r"family=([^&:]+)", urllib.parse.unquote(href)):
            fonts += [f.replace("+", " ").split(":")[0] for f in fam.split("|")]
    fonts += [f.strip() for f in _FONT_FACE.findall(css)]
    variables = {k: v.strip() for k, v in _CSS_VAR.findall(css)}
    rules = [(sel.strip(), _first_font(val, variables)) for sel, val in _FONT_RULE.findall(css)]
    rules = [(s, f) for s, f in rules if f]
    for sel, font in rules:
        if re.search(r"(^|[\s,])(html|body|:root)\b", sel) and not facts.body_font:
            facts.body_font = font
    counts = collections.Counter(f for _, f in rules)
    fonts += [f for f, _ in counts.most_common(6)]
    facts.fonts = list(dict.fromkeys(f for f in fonts if f))[:6]

    for needle, match in p.matches.items():
        attrs = match.get("attrs", {})
        classes = match.get("classes", []) + attrs.get("class", "").split()
        font = ""
        for cls in reversed(classes):  # the most specific (innermost) class wins
            font = next((f for s, f in rules if re.search(rf"\.{re.escape(cls)}(?![\w-])", s)), "")
            if font:
                break
        if not font:
            font = next((f for s, f in rules if re.search(rf"(^|[\s,]){match['tag']}(?![\w-])", s)), "")
        facts.elements[needle] = {"tag": match["tag"], "classes": classes[-3:], "link": match.get("link", ""),
                                  "alt": attrs.get("alt", ""), "inside": match.get("ancestors", []),
                                  "font": font or facts.body_font}
    _page_cache[key] = (time.time(), facts)
    return facts


# ============================================================================
# Putting it together
# ============================================================================
# The screen area the last gather() looked at (left, top, right, bottom), for a screenshot.
last_region: tuple[float, float, float, float] | None = None


def gather(tracker: MouseTracker | None) -> tuple[ScreenInfo, PageFacts | None, str]:
    """Collect everything about what the mouse points at. Returns (screen, page, how)."""
    global last_region
    box = tracker.recent_circle() if tracker else None
    if box:
        how = "the area the user circled with the mouse"
        points = sample_points(box)
        l, t, r, b = box
        pad = 40
        last_region = (l - pad, t - pad, r + pad, b + pad)
    else:
        pos = mouse_position()
        if pos is None:  # Linux on Wayland: the screenshot shows the whole screen instead
            how = "the screen (the mouse position isn't known)"
            points, last_region = [], None
        else:
            how = "the element under the mouse pointer"
            points = [pos]
            x, y = pos
            last_region = (x - 300, y - 200, x + 300, y + 200)
    screen = screen_info(points)
    page = None
    if screen.page_url.startswith("http"):
        page = analyze_page(screen.page_url, [e["text"] for e in screen.elements] + [screen.selected_text])
    return screen, page, how


def facts_text(screen: ScreenInfo, page: PageFacts | None, how: str) -> str:
    """Compact, model-friendly summary of everything found."""
    lines = [f"Looking at: {how}.", f"Frontmost app: {screen.app or 'unknown'}"
             + (f", window title: {screen.window_title!r}" if screen.window_title else "")]
    if screen.selected_text:
        lines.append(f"Selected (highlighted) text: {screen.selected_text[:600]!r}")
    for el in screen.elements[:8]:
        line = f"- {el.get('role') or 'Element'}: {el['text'][:300]!r}"
        if el.get("link"):
            line += f" (links to {el['link'][:120]})"
        src = page.elements.get(_norm(el["text"])[:80]) if page else None
        if src:
            bits = [f"<{src['tag']}>"]
            if src["classes"]:
                bits.append("classes " + " ".join(src["classes"]))
            if src["font"]:
                bits.append(f"font {src['font']}")
            if src["link"] and not el.get("link"):
                bits.append(f"links to {src['link'][:120]}")
            if src["inside"]:
                bits.append("inside " + " > ".join(src["inside"]))
            line += "; in the source: " + ", ".join(bits)
        lines.append(line)
    if not screen.elements and not screen.selected_text:
        lines.append("- (no readable element found at that spot)")
    if page:
        host = urllib.parse.urlparse(page.url).netloc.removeprefix("www.")
        lines.append(f"Web page: {host}")
        if page.error:
            lines.append(f"  ({page.error})")
        for label, value in (("Title", page.title), ("Site name", page.site_name),
                             ("Description", page.description), ("Language", page.language),
                             ("Built with", page.generator), ("Main body font", page.body_font)):
            if value:
                lines.append(f"  {label}: {value[:300]}")
        if page.fonts:
            lines.append(f"  Fonts used on the page: {', '.join(page.fonts)}")
    return "\n".join(lines)


def plain_answer(screen: ScreenInfo, page: PageFacts | None) -> str:
    """Spoken answer without AI, from the facts alone."""
    parts = []
    if screen.selected_text:
        parts.append(f"You selected: {screen.selected_text[:200]}.")
    elif screen.elements:
        el = screen.elements[0]
        role = (el.get("role") or "text").split(" (")[0].lower()
        parts.append(f"That's a {role} that says: {el['text'][:200]}.")
        src = page.elements.get(_norm(el["text"])[:80]) if page else None
        if src and src.get("font"):
            parts.append(f"It's set in {src['font']}.")
    if page and (page.site_name or page.title):
        parts.append(f"You're on {page.site_name or page.title}.")
        if page.description:
            parts.append(page.description[:200])
    return " ".join(parts) or "I couldn't find anything readable under the mouse."


# Started once by the app (terminal or tray); the assistant reads it.
TRACKER = MouseTracker()
_started = threading.Event()


def start_tracking() -> None:
    if not _started.is_set():
        _started.set()
        TRACKER.start()


# ============================================================================
# Screenshots (for AI backends that can see), current page, readable page text
# ============================================================================
def _mac_can_capture() -> bool:
    """macOS gives a blank picture without Screen Recording permission: check first."""
    try:
        import Quartz
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return True  # unknown: try anyway


def _shrink(png: bytes | None, max_side: int = 1024) -> bytes | None:
    """Retina captures are twice the size needed: scale down so the upload is quick."""
    if not png:
        return png
    try:
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(png))
        if max(img.size) <= max_side:
            return png
        img.thumbnail((max_side, max_side))
        out = io.BytesIO()
        img.save(out, "PNG", optimize=True)
        return out.getvalue()
    except Exception:
        return png


def screenshot_png(region: tuple[float, float, float, float] | None = None) -> bytes | None:
    """PNG of a screen region (screen points), or None if it isn't possible."""
    return _shrink(_capture(region))


def _capture(region: tuple[float, float, float, float] | None = None) -> bytes | None:
    region = region or last_region
    if IS_LINUX:
        return _linux_capture(region)
    if not region:
        return None
    l, t, r, b = (max(0, round(v)) for v in region)
    w, h = max(1, r - l), max(1, b - t)
    try:
        if IS_MAC:
            if not _mac_can_capture():
                return None
            import os
            import tempfile
            fd, path = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            try:
                subprocess.run(["screencapture", "-x", "-t", "png", "-R", f"{l},{t},{w},{h}", path],
                               capture_output=True, timeout=10)
                with open(path, "rb") as f:
                    data = f.read()
            finally:
                os.unlink(path)
            return data or None
        if IS_WINDOWS:
            import io
            from PIL import ImageGrab
            img = ImageGrab.grab(bbox=(l, t, r, b), all_screens=True)
            out = io.BytesIO()
            img.save(out, "PNG")
            return out.getvalue()
    except Exception:
        return None
    return None


def _linux_capture(region) -> bytes | None:
    """Screenshot with the desktop's own tool, cut down to the region if it is known."""
    import io
    import os
    import tempfile
    from PIL import Image
    from . import linuxsupport
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        if not linuxsupport.screenshot(path):
            return None
        img = Image.open(path)
        img.load()
        if region:
            l, t, r, b = (max(0, round(v)) for v in region)
            img = img.crop((l, t, min(r, img.width), min(b, img.height)))
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue()
    except Exception:
        return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


_CHROMIUM = ("Google Chrome", "Google Chrome Canary", "Chromium", "Brave Browser", "Microsoft Edge",
             "Arc", "Vivaldi", "Opera")


def front_page_url() -> tuple[str, str]:
    """(app, URL of the page in the front browser window). URL is "" if there is none."""
    if IS_MAC:
        app, _ = _mac_front_app()
        script = None
        if app in ("Safari", "Safari Technology Preview"):
            script = f'tell application "{app}" to get URL of front document'
        elif app in _CHROMIUM:
            script = f'tell application "{app}" to get URL of active tab of front window'
        if script:
            out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5).stdout
            if out.strip().startswith("http"):
                return app, out.strip()
        info = screen_info([mouse_position()])
        return app or info.app, info.page_url if info.page_url.startswith("http") else ""
    if IS_LINUX:
        from . import linuxsupport
        from .actions import desktop
        app, _, _ = linuxsupport.active_window()
        url = _linux_browser_url(app) if app else ""
        if not url and not app:
            # Wayland: the front window is unknown. Firefox's session file still names its tab.
            url = _firefox_url()
            app = "Firefox" if url else ""
        if not url:  # a page address the user just copied
            copied = desktop.clipboard_text().strip()
            url = copied if copied.startswith("http") and " " not in copied else ""
        return app, url
    pos = mouse_position()
    info = screen_info([pos] if pos else [])
    return info.app, info.page_url if info.page_url.startswith("http") else ""


class _TextParser(HTMLParser):
    """Readable text of a page: headings and paragraphs, without menus, scripts and footers."""
    SKIP = {"script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "button",
            "select", "template", "iframe"}
    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "blockquote", "pre", "td", "dd", "figcaption", "article",
             "section", "div", "br", "tr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.title = ""
        self._in_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def page_text(html: str, limit: int = 8000) -> tuple[str, str]:
    """(title, readable text) of an HTML page; lines that look like menus are dropped."""
    p = _TextParser()
    try:
        p.feed(html)
    except Exception:
        pass
    lines = [re.sub(r"\s+", " ", line).strip() for line in "".join(p.parts).split("\n")]
    lines = [line for line in lines if len(line) > 40 or (len(line.split()) >= 4 and line[-1:] in ".!?:")]
    return re.sub(r"\s+", " ", p.title).strip(), "\n".join(lines)[:limit]
