"""Opening and closing desktop applications on macOS and Windows.

Each platform implements the same three functions:
    find_installed(name) -> real app name or None
    launch(real_name)     -> None (raises on failure)
    close(name, force)    -> list of closed app names (empty if nothing matched)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from ..fuzzy import best_match, key

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")


class AppError(Exception):
    pass


# Filled from the [app_aliases] section of the config: spoken name -> real app name
USER_ALIASES: dict[str, str] = {}


def _alias(name: str, builtin: dict[str, str]) -> str | None:
    k = key(name)
    return USER_ALIASES.get(k) or USER_ALIASES.get(name.lower().strip()) or builtin.get(k)


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    from ..winsupport import NO_WINDOW
    # Always decode as UTF-8 (never the Windows code page): a "ü" in an app name must not
    # crash the thread that reads the output.
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          **NO_WINDOW, **kw)


# ============================================================================
# macOS
# ============================================================================
MAC_ALIASES = {
    "chrome": "Google Chrome",
    "browser": "Safari",
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "code": "Visual Studio Code",
    "word": "Microsoft Word",
    "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint",
    "outlook": "Microsoft Outlook",
    "teams": "Microsoft Teams",
    "edge": "Microsoft Edge",
    "settings": "System Settings",
    "system preferences": "System Settings",
    "preferences": "System Settings",
    "file explorer": "Finder",
    "explorer": "Finder",
    "files": "Finder",
    "task manager": "Activity Monitor",
    "command prompt": "Terminal",
    "cmd": "Terminal",
    "notepad": "TextEdit",
    "calc": "Calculator",
    "app store": "App Store",
    "store": "App Store",
    "itunes": "Music",
}

_MAC_APP_DIRS = [
    Path("/Applications"),
    Path("/Applications/Utilities"),
    Path("/System/Applications"),
    Path("/System/Applications/Utilities"),
    Path("/System/Library/CoreServices/Applications"),
    Path.home() / "Applications",
]


@lru_cache(maxsize=1)
def _mac_installed() -> dict[str, Path]:
    apps: dict[str, Path] = {"Finder": Path("/System/Library/CoreServices/Finder.app")}
    for d in _MAC_APP_DIRS:
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if p.suffix == ".app":
                apps.setdefault(p.stem, p)
            elif p.is_dir() and not p.name.startswith("."):
                # vendor folders, e.g. /Applications/Adobe Photoshop 2026/*.app
                try:
                    for sub in p.glob("*.app"):
                        apps.setdefault(sub.stem, sub)
                except OSError:
                    pass
    return apps


def _mac_resolve(name: str, candidates) -> str | None:
    alias = _alias(name, MAC_ALIASES)
    if alias:
        hit = best_match(alias, candidates)
        if hit:
            return hit
    return best_match(name, candidates)


def _mac_running() -> list[str]:
    script = ('tell application "System Events" to get name of every application process '
              'whose background only is false')
    out = _run(["osascript", "-e", script]).stdout.strip()
    return [n.strip() for n in out.split(",") if n.strip()]


def _mac_find_installed(name: str) -> str | None:
    return _mac_resolve(name, _mac_installed())


def _mac_launch(app: str) -> None:
    path = _mac_installed().get(app)
    r = _run(["open", "-a", str(path) if path else app])
    if r.returncode != 0:
        raise AppError(r.stderr.strip() or f"could not open {app}")


def _mac_close(name: str, force: bool) -> list[str]:
    running = _mac_running()
    app = _mac_resolve(name, running)
    if not app or app == "Finder" and not force:
        return []
    if force:
        _run(["killall", app])
    else:
        safe = app.replace('"', '\\"')
        r = _run(["osascript", "-e", f'tell application "{safe}" to quit'])
        if r.returncode != 0:
            raise AppError(r.stderr.strip() or f"could not quit {app}")
    return [app]


# ============================================================================
# Windows
# ============================================================================
WIN_ALIASES = {
    "chrome": "Google Chrome",
    "browser": "Microsoft Edge",
    "edge": "Microsoft Edge",
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "code": "Visual Studio Code",
    "word": "Word",
    "excel": "Excel",
    "powerpoint": "PowerPoint",
    "outlook": "Outlook",
    "teams": "Microsoft Teams",
    "finder": "File Explorer",
    "files": "File Explorer",
    "explorer": "File Explorer",
    "activity monitor": "Task Manager",
    "terminal": "Terminal",
    "system settings": "Settings",
    "system preferences": "Settings",
    "textedit": "Notepad",
    "calc": "Calculator",
    "app store": "Microsoft Store",
    "store": "Microsoft Store",
}

# Things that always exist, even if Get-StartApps fails.
WIN_BUILTINS = {
    "Notepad": "notepad.exe",
    "Calculator": "calc.exe",
    "Paint": "mspaint.exe",
    "Command Prompt": "cmd.exe",
    "PowerShell": "powershell.exe",
    "Terminal": "wt.exe",
    "File Explorer": "explorer.exe",
    "Task Manager": "taskmgr.exe",
    "Control Panel": "control.exe",
    "Settings": "ms-settings:",
    "Microsoft Store": "ms-windows-store:",
    "Snipping Tool": "snippingtool.exe",
}

# Display name (lower-case key) -> process image name, for closing apps.
WIN_PROCESSES = {
    "google chrome": "chrome.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "mozilla firefox": "firefox.exe",
    "brave": "brave.exe",
    "opera": "opera.exe",
    "word": "WINWORD.EXE",
    "excel": "EXCEL.EXE",
    "powerpoint": "POWERPNT.EXE",
    "outlook": "OUTLOOK.EXE",
    "onenote": "ONENOTE.EXE",
    "microsoft teams": "ms-teams.exe",
    "visual studio code": "Code.exe",
    "notepad": "notepad.exe",
    "calculator": "CalculatorApp.exe",
    "paint": "mspaint.exe",
    "task manager": "Taskmgr.exe",
    "settings": "SystemSettings.exe",
    "terminal": "WindowsTerminal.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "spotify": "Spotify.exe",
    "discord": "Discord.exe",
    "slack": "slack.exe",
    "zoom": "Zoom.exe",
    "steam": "steam.exe",
    "vlc": "vlc.exe",
    "vlc media player": "vlc.exe",
    "obs studio": "obs64.exe",
    "obs": "obs64.exe",
    "snipping tool": "SnippingTool.exe",
    "whatsapp": "WhatsApp.exe",
}

# Never kill these, even if the user asks: the desktop would break.
WIN_PROTECTED = {
    "explorer.exe", "svchost.exe", "csrss.exe", "winlogon.exe", "lsass.exe", "services.exe",
    "smss.exe", "wininit.exe", "dwm.exe", "system", "registry", "fontdrvhost.exe",
    "python.exe", "pythonw.exe", "py.exe",
}


@lru_cache(maxsize=1)
def _win_installed() -> dict[str, str]:
    """Display name -> launch target (exe path, URI or shell:AppsFolder id)."""
    apps: dict[str, str] = {}
    try:
        from ..winsupport import PS_UTF8
        r = _run(["powershell", "-NoProfile", "-Command",
                  PS_UTF8 + "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                 timeout=20)
        data = json.loads(r.stdout or "[]")
        if isinstance(data, dict):
            data = [data]
        for item in data:
            if item.get("Name") and item.get("AppID"):
                apps[item["Name"]] = "shell:AppsFolder\\" + item["AppID"]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    # Fallback / extra: Start Menu shortcuts
    for base in (os.environ.get("PROGRAMDATA"), os.environ.get("APPDATA")):
        if not base:
            continue
        start = Path(base) / "Microsoft/Windows/Start Menu/Programs"
        if start.is_dir():
            for lnk in start.rglob("*.lnk"):
                apps.setdefault(lnk.stem, str(lnk))
    for name, target in WIN_BUILTINS.items():
        apps.setdefault(name, target)
    return apps


def _win_resolve(name: str, candidates) -> str | None:
    alias = _alias(name, WIN_ALIASES)
    if alias:
        hit = best_match(alias, candidates)
        if hit:
            return hit
    return best_match(name, candidates)


def _win_find_installed(name: str) -> str | None:
    return _win_resolve(name, _win_installed())


def _win_launch(app: str) -> None:
    target = _win_installed().get(app, app)
    try:
        if target.startswith("shell:AppsFolder"):
            subprocess.Popen(["explorer.exe", target])
        else:
            os.startfile(target)  # type: ignore[attr-defined]  (Windows only)
    except OSError as e:
        raise AppError(str(e)) from e


def _win_close(name: str, force: bool) -> list[str]:
    import psutil

    running: dict[str, str] = {}  # stem -> image name
    for p in psutil.process_iter(["name"]):
        n = p.info.get("name") or ""
        if n and n.lower() not in WIN_PROTECTED:
            running.setdefault(Path(n).stem, n)

    image = None
    # 1. spoken name -> display name -> known process image
    display = _win_resolve(name, list(WIN_PROCESSES) + list(WIN_ALIASES))
    if display:
        display = WIN_ALIASES.get(key(display), display)
        image = WIN_PROCESSES.get(key(display))
    # 2. fall back to matching the process names themselves ("close spotify")
    if not image or Path(image).stem not in running and image not in running.values():
        stem = best_match(name, running)
        image = running.get(stem) if stem else None
    if not image or image.lower() not in {v.lower() for v in running.values()}:
        return []
    if image.lower() in WIN_PROTECTED:
        raise AppError(f"I won't close {image}, it is a system process")

    cmd = ["taskkill", "/IM", image, "/T"] + (["/F"] if force else [])
    r = _run(cmd)
    if r.returncode != 0 and not force:
        # Some apps ignore the polite close request; tell the user how to insist.
        raise AppError(f"{Path(image).stem} did not close. Say 'force quit {name}' to kill it")
    return [Path(image).stem]


# ============================================================================
# Public API
# ============================================================================
def find_installed(name: str) -> str | None:
    if IS_MAC:
        return _mac_find_installed(name)
    if IS_WINDOWS:
        return _win_find_installed(name)
    return None


def launch(app: str) -> None:
    if IS_MAC:
        return _mac_launch(app)
    if IS_WINDOWS:
        return _win_launch(app)
    raise AppError("opening apps is only supported on macOS and Windows")


def close(name: str, force: bool = False) -> list[str]:
    if IS_MAC:
        return _mac_close(name, force)
    if IS_WINDOWS:
        return _win_close(name, force)
    raise AppError("closing apps is only supported on macOS and Windows")


def installed_names() -> list[str]:
    """Names of installed apps (for the AI's context)."""
    try:
        if IS_MAC:
            return list(_mac_installed())
        if IS_WINDOWS:
            return list(_win_installed())
    except Exception:
        pass
    return []


def running_names() -> list[str]:
    """Names of apps with windows / user processes that are running now."""
    try:
        if IS_MAC:
            return _mac_running()
        if IS_WINDOWS:
            import psutil
            names = {Path(p.info["name"] or "").stem for p in psutil.process_iter(["name"])}
            known = {Path(v).stem.lower(): k for k, v in WIN_PROCESSES.items()}
            return sorted({known[n.lower()].title() for n in names if n.lower() in known})
    except Exception:
        pass
    return []
