"""Small Windows helpers shared by the rest of the code (harmless no-ops elsewhere)."""
from __future__ import annotations

import subprocess
import sys

IS_WINDOWS = sys.platform.startswith("win")

# Keeps PowerShell and other helper processes from flashing a console window
# (matters for the tray app, which runs without a console).
NO_WINDOW: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WINDOWS else {}

# PowerShell reads stdin and writes stdout in the console code page by default;
# this makes it use UTF-8, so accents, quotes and emoji survive.
PS_UTF8 = ("[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
           "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; ")


def prepare_process() -> None:
    """Call once at startup."""
    # Printing emoji to a Windows console or a redirected pipe must never crash.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if IS_WINDOWS:
        # Per-monitor DPI awareness: mouse positions, UI Automation and screenshots then all
        # use real pixels, so "what is this" looks at the right spot on scaled displays.
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
