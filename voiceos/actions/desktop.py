"""Clipboard, typing into the focused app, and desktop notifications."""
from __future__ import annotations

import subprocess
import sys

from ..winsupport import NO_WINDOW, PS_UTF8

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")


def clipboard_text() -> str:
    try:
        if IS_MAC:
            return subprocess.run(["pbpaste"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5).stdout
        if IS_WINDOWS:
            return subprocess.run(["powershell", "-NoProfile", "-Command", PS_UTF8 + "Get-Clipboard -Raw"],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=10, **NO_WINDOW).stdout or ""
        return subprocess.run(["xclip", "-selection", "clipboard", "-o"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def type_text(text: str) -> None:
    """Type text into whatever app has the keyboard focus."""
    from pynput.keyboard import Controller
    Controller().type(text)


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
    except Exception:
        pass
