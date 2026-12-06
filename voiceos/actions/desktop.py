"""Clipboard, typing into the focused app, and desktop notifications."""
from __future__ import annotations

import shutil
import subprocess
import sys

from ..winsupport import NO_WINDOW, PS_UTF8

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


def clipboard_text() -> str:
    try:
        if IS_MAC:
            return subprocess.run(["pbpaste"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5).stdout
        if IS_WINDOWS:
            return subprocess.run(["powershell", "-NoProfile", "-Command", PS_UTF8 + "Get-Clipboard -Raw"],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=10, **NO_WINDOW).stdout or ""
        from ..linuxsupport import is_wayland
        for cmd in (["wl-paste", "--no-newline"] if is_wayland() else [],
                    ["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]):
            if cmd and shutil.which(cmd[0]):
                r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
                if r.returncode == 0:
                    return r.stdout
        return ""
    except (OSError, subprocess.SubprocessError):
        return ""


class TypingError(Exception):
    pass


def type_text(text: str) -> None:
    """Type text into whatever app has the keyboard focus."""
    if IS_LINUX:
        return _linux_type(text)
    from pynput.keyboard import Controller
    Controller().type(text)


def _linux_type(text: str) -> None:
    """Wayland only lets special tools type into other apps: wtype (Sway, Hyprland, …) or
    ydotool (any desktop; needs its ydotoold service running). On X11: xdotool or pynput."""
    from ..linuxsupport import is_wayland, run
    if is_wayland():
        tools = [["wtype", "--", text], ["ydotool", "type", "--", text]]
    else:
        tools = [["xdotool", "type", "--clearmodifiers", "--delay", "8", "--", text]]
    for cmd in tools:
        if shutil.which(cmd[0]) and run(cmd, timeout=60).returncode == 0:
            return
    if not is_wayland():
        try:
            from pynput.keyboard import Controller
            Controller().type(text)
            return
        except Exception:
            pass
    need = "wtype (Sway, Hyprland) or ydotool (GNOME, KDE)" if is_wayland() else "xdotool"
    raise TypingError(f"typing into other apps needs {need}; install it with your package manager")


def notify(title: str, message: str) -> None:
    """Show a desktop notification (best effort, never raises)."""
    try:
        if IS_MAC:
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.Popen(["osascript", "-e",
                              f'display notification "{esc(message)}" with title "{esc(title)}" sound name "Glass"'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif IS_WINDOWS:
            # Text goes through stdin so quotes can't break the script.
            ps = (PS_UTF8 + "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                  "$t, $m = [Console]::In.ReadToEnd() -split \"`n\", 2; "
                  "$n = New-Object System.Windows.Forms.NotifyIcon; "
                  "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true; "
                  "$n.ShowBalloonTip(10000, $t, $m, 'Info'); Start-Sleep -Seconds 10; $n.Dispose()")
            p = subprocess.Popen(["powershell", "-NoProfile", "-Command", ps], stdin=subprocess.PIPE,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
                                 encoding="utf-8", **NO_WINDOW)
            p.stdin.write(f"{title}\n{message}")
            p.stdin.close()
        elif IS_LINUX:
            if shutil.which("notify-send"):
                subprocess.Popen(["notify-send", "--app-name=VoiceOS", "--icon=audio-input-microphone",
                                  "--", title, message], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif shutil.which("gdbus"):  # the same notification, straight over D-Bus
                from ..linuxsupport import gvariant_str
                subprocess.Popen(["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                                  "--object-path", "/org/freedesktop/Notifications", "--method",
                                  "org.freedesktop.Notifications.Notify", "VoiceOS", "0",
                                  "audio-input-microphone", gvariant_str(title), gvariant_str(message),
                                  "[]", "{}", "10000"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
