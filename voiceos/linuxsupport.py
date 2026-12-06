"""Small Linux helpers shared by the rest of the code (harmless no-ops elsewhere).

Linux desktops differ a lot, so every feature tries the common tools in turn and
uses the first one that is installed. Nothing here needs root.

X11 vs Wayland: on X11 any program may read the mouse position and the active
window (done here with the pure-Python `python-xlib`). Wayland doesn't allow
that, so on Wayland those parts return nothing and the callers fall back.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

IS_LINUX = sys.platform.startswith("linux")


def is_wayland() -> bool:
    return IS_LINUX and (os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY")))


def desktop_name() -> str:
    """'KDE', 'GNOME', 'XFCE', … ('' if unknown)."""
    return (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").split(":")[0]


def which(*names: str) -> str | None:
    """The first of these programs that is installed (its name), or None."""
    for n in names:
        if shutil.which(n):
            return n
    return None


def run(cmd: list[str], timeout: float = 10, **kw) -> subprocess.CompletedProcess:
    """Run a helper program; a missing program or a timeout counts as a failed run, never raises."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, **kw)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def user_dir(name: str, fallback: str) -> Path:
    """XDG user folder such as PICTURES or DESKTOP (translated names included)."""
    if which("xdg-user-dir"):
        out = run(["xdg-user-dir", name], timeout=3).stdout.strip()
        if out and Path(out).resolve() != Path.home().resolve():  # unset folders point at home
            return Path(out)
    return Path.home() / fallback


def use_sound_server() -> str:
    """Make sounddevice record and play through PipeWire / PulseAudio instead of raw ALSA.

    PortAudio's own default is often a bare hardware device ("hw:3,0") that refuses 16 kHz
    and ignores the microphone and speakers chosen in the desktop's sound settings. The
    sound server's ALSA device ("pipewire", "pulse" or "default") follows those settings
    and converts the sample rate. Returns the device name used ("" if none was found).
    """
    if not IS_LINUX:
        return ""
    try:
        import sounddevice as sd
        devices = sd.query_devices()
    except Exception:
        return ""
    for wanted in ("pipewire", "pulse", "default"):
        for i, d in enumerate(devices):
            if d["name"] == wanted and d["max_input_channels"] > 0 and d["max_output_channels"] > 0:
                sd.default.device = (i, i)
                return wanted
    return ""


# ----------------------------------------------------------------------------
# D-Bus through the `gdbus` command line tool (part of GLib, on every desktop)
# ----------------------------------------------------------------------------
def gdbus(bus: str, dest: str, path: str, method: str, *args: str, timeout: float = 5) -> subprocess.CompletedProcess:
    """`gdbus call` on the session or system bus; args are GVariant text, e.g. "'hello'" or "uint32 5"."""
    return run(["gdbus", "call", f"--{bus}", "--dest", dest, "--object-path", path, "--method", method, *args],
               timeout=timeout)


def gvariant_str(s: str) -> str:
    """A Python string as a GVariant string literal."""
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


# ----------------------------------------------------------------------------
# X11: mouse position and the active window
# ----------------------------------------------------------------------------
_x_lock = threading.Lock()
_x_display = None
_x_failed = False


def _display():
    """A shared Xlib display connection, or None (Wayland without XWayland, no python-xlib…)."""
    global _x_display, _x_failed
    if _x_display is not None or _x_failed:
        return _x_display
    if not IS_LINUX or not os.environ.get("DISPLAY"):
        _x_failed = True
        return None
    try:
        from Xlib import display
        _x_display = display.Display()
    except Exception:
        _x_failed = True
    return _x_display


def x11_usable() -> bool:
    """True on a real X11 session. (Under Wayland, X11 only sees XWayland windows: no use.)"""
    return IS_LINUX and not is_wayland() and _display() is not None


def mouse_position() -> tuple[float, float] | None:
    if not x11_usable():
        return None
    with _x_lock:
        try:
            p = _x_display.screen().root.query_pointer()
            return float(p.root_x), float(p.root_y)
        except Exception:
            return None


def active_window() -> tuple[str, str, int]:
    """(app name, window title, pid) of the focused window; ("", "", 0) if unknown."""
    if not x11_usable():
        return "", "", 0
    with _x_lock:
        try:
            d = _x_display
            root = d.screen().root
            atom = d.intern_atom
            prop = root.get_full_property(atom("_NET_ACTIVE_WINDOW"), 0)
            if not prop or not prop.value or not prop.value[0]:
                return "", "", 0
            win = d.create_resource_object("window", prop.value[0])
            title = ""
            name = win.get_full_property(atom("_NET_WM_NAME"), atom("UTF8_STRING"))
            if name and name.value:
                title = name.value.decode("utf-8", "replace") if isinstance(name.value, bytes) else str(name.value)
            else:
                title = win.get_wm_name() or ""
            cls = win.get_wm_class()
            app = (cls[1] if cls else "") or ""
            pid_prop = win.get_full_property(atom("_NET_WM_PID"), 0)
            pid = int(pid_prop.value[0]) if pid_prop and pid_prop.value else 0
            if pid:
                try:
                    import psutil
                    app = app or psutil.Process(pid).name()
                except Exception:
                    pass
            return app, title, pid
        except Exception:
            return "", "", 0


def screenshot(path: Path) -> bool:
    """Save a picture of the whole screen as PNG. True if it worked.

    Wayland only lets the desktop's own tools take screenshots, so those come first.
    """
    path = Path(path)
    tools = [
        ["spectacle", "--background", "--nonotify", "--fullscreen", "--output", str(path)],  # KDE
        ["gnome-screenshot", "--file", str(path)],                                             # GNOME
        ["grim", str(path)],                                                                   # Sway, Hyprland, …
        ["xfce4-screenshooter", "--fullscreen", "--save", str(path)],
        ["scrot", "--overwrite", str(path)], ["maim", str(path)], ["import", "-window", "root", str(path)],
    ]
    if not is_wayland():
        tools = tools[-3:] + tools[:-3]  # on X11 the small, silent tools are the most reliable
    for cmd in tools:
        if not cmd or not which(cmd[0]):
            continue
        try:
            path.unlink()
        except OSError:
            pass
        if run(cmd, timeout=20).returncode == 0 and path.exists() and path.stat().st_size > 0:
            return True
    if not is_wayland():
        try:
            from PIL import ImageGrab
            ImageGrab.grab(all_screens=True).save(path, "PNG")
            return path.exists()
        except Exception:
            pass
    return False


def selected_text() -> str:
    """The highlighted text (the PRIMARY selection), on X11 and on Wayland."""
    for cmd in (["wl-paste", "--primary", "--no-newline"] if is_wayland() else [],
                ["xclip", "-selection", "primary", "-o"], ["xsel", "--primary", "--output"]):
        if cmd and shutil.which(cmd[0]):
            r = run(cmd, timeout=3)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
    return ""
