"""Opening and closing desktop applications on Linux, macOS and Windows.

Each platform implements the same three functions:
    find_installed(name) -> real app name or None
    launch(real_name)     -> None (raises on failure)
    close(name, force)    -> list of closed app names (empty if nothing matched)
"""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..fuzzy import best_match, key

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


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
# Linux (freedesktop .desktop files: works on GNOME, KDE, XFCE, Cinnamon, …)
# ============================================================================
# Spoken name -> likely real app names, tried in order (desktops name their apps differently).
LINUX_ALIASES: dict[str, tuple[str, ...]] = {
    "chrome": ("Google Chrome", "Chromium"),
    "google chrome": ("Google Chrome", "Chromium"),
    "vs code": ("Visual Studio Code", "VSCodium", "Code - OSS"),
    "vscode": ("Visual Studio Code", "VSCodium", "Code - OSS"),
    "code": ("Visual Studio Code", "VSCodium", "Code - OSS"),
    "edge": ("Microsoft Edge",),
    "word": ("LibreOffice Writer", "OnlyOffice"),
    "excel": ("LibreOffice Calc", "OnlyOffice"),
    "powerpoint": ("LibreOffice Impress", "OnlyOffice"),
    "teams": ("Microsoft Teams", "Teams for Linux"),
    "files": ("Files", "Dolphin", "Nautilus", "Thunar", "Nemo", "Caja", "PCManFM"),
    "file manager": ("Files", "Dolphin", "Nautilus", "Thunar", "Nemo", "Caja", "PCManFM"),
    "file explorer": ("Files", "Dolphin", "Nautilus", "Thunar", "Nemo", "Caja", "PCManFM"),
    "explorer": ("Files", "Dolphin", "Nautilus", "Thunar", "Nemo", "Caja", "PCManFM"),
    "finder": ("Files", "Dolphin", "Nautilus", "Thunar", "Nemo", "Caja", "PCManFM"),
    "terminal": ("Terminal", "Console", "Konsole", "GNOME Terminal", "Ptyxis", "Xfce Terminal",
                 "QTerminal", "Tilix", "Alacritty", "kitty", "WezTerm", "XTerm"),
    "command prompt": ("Terminal", "Console", "Konsole", "GNOME Terminal", "Ptyxis", "Xfce Terminal"),
    "cmd": ("Terminal", "Console", "Konsole", "GNOME Terminal", "Ptyxis", "Xfce Terminal"),
    "settings": ("Settings", "System Settings", "Xfce Settings Manager", "Cinnamon Settings"),
    "system settings": ("Settings", "System Settings", "Xfce Settings Manager", "Cinnamon Settings"),
    "system preferences": ("Settings", "System Settings", "Xfce Settings Manager", "Cinnamon Settings"),
    "preferences": ("Settings", "System Settings", "Xfce Settings Manager"),
    "control panel": ("Settings", "System Settings", "Xfce Settings Manager"),
    "calculator": ("Calculator", "KCalc", "Qalculate!", "Galculator", "SpeedCrunch", "Mate Calculator"),
    "calc": ("Calculator", "KCalc", "Qalculate!", "Galculator", "SpeedCrunch"),
    "text editor": ("Text Editor", "Kate", "KWrite", "gedit", "Mousepad", "Pluma", "Xed", "FeatherPad"),
    "editor": ("Text Editor", "Kate", "KWrite", "gedit", "Mousepad", "Pluma", "Xed"),
    "notepad": ("Text Editor", "KWrite", "Kate", "gedit", "Mousepad", "Pluma", "Xed", "FeatherPad"),
    "textedit": ("Text Editor", "KWrite", "Kate", "gedit", "Mousepad", "Pluma", "Xed"),
    "notes": ("Notes", "Text Editor", "KNotes", "Xournal++", "KWrite"),
    "task manager": ("System Monitor", "Resources", "Mission Center", "Task Manager", "KSysGuard"),
    "activity monitor": ("System Monitor", "Resources", "Mission Center", "Task Manager"),
    "app store": ("Software", "Discover", "GNOME Software", "Pamac", "Software Manager"),
    "store": ("Software", "Discover", "GNOME Software", "Pamac", "Software Manager"),
    "paint": ("Pinta", "KolourPaint", "Drawing", "GIMP"),
    "music": ("Music", "Rhythmbox", "Elisa", "Lollypop", "Amberol", "Strawberry"),
    "itunes": ("Music", "Rhythmbox", "Elisa", "Lollypop", "Strawberry"),
    "photos": ("Image Viewer", "Gwenview", "Shotwell", "Loupe", "Eye of GNOME", "Ristretto"),
    "mail": ("Thunderbird", "Evolution", "Geary", "KMail", "Mail"),
    "email": ("Thunderbird", "Evolution", "Geary", "KMail", "Mail"),
    "calendar": ("Calendar", "KOrganizer", "Merkuro Calendar", "Evolution"),
    "camera": ("Camera", "Cheese", "Kamoso", "Snapshot"),
    "screenshot": ("Screenshot", "Spectacle", "Flameshot", "Xfce Screenshooter"),
    "vlc": ("VLC media player",),
}

# Never close these, even if the user asks: the desktop would break.
LINUX_PROTECTED = {
    "systemd", "init", "dbus-daemon", "dbus-broker", "xorg", "x", "xwayland", "gnome-shell", "gnome-session-b",
    "gnome-session-binary", "plasmashell", "kwin_wayland", "kwin_x11", "ksmserver", "kded6", "kded5",
    "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio", "sddm", "gdm", "gdm3", "lightdm",
    "xfce4-session", "xfwm4", "xfce4-panel", "cinnamon", "cinnamon-session", "mutter", "marco",
    "mate-session", "openbox", "sway", "hyprland", "weston", "sshd", "login", "polkitd",
    "at-spi-bus-launcher", "at-spi2-registryd", "xdg-desktop-portal", "python", "python3",
}


@dataclass
class DesktopApp:
    name: str          # what it is called in the app menu, e.g. "Firefox"
    path: Path         # its .desktop file
    desktop_id: str    # e.g. "org.mozilla.firefox.desktop"
    exec_line: str     # the Exec= command
    binary: str        # program file name, e.g. "firefox", for finding it among the processes


def _linux_data_dirs() -> list[Path]:
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    dirs = [home] + [Path(d) for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    dirs += [home / "flatpak/exports/share", Path("/var/lib/flatpak/exports/share"), Path("/var/lib/snapd/desktop")]
    return list(dict.fromkeys(dirs))


def _desktop_entry(path: Path) -> dict[str, str]:
    """Key/value pairs of the [Desktop Entry] group of a .desktop file."""
    entry: dict[str, str] = {}
    group = ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return entry
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            group = line
            continue
        if group == "[Desktop Entry]" and "=" in line:
            k, _, v = line.partition("=")
            entry.setdefault(k.strip(), v.strip())
    return entry


def _exec_argv(exec_line: str, name: str = "", path: Path | None = None) -> list[str]:
    """Exec= line -> argv, with the %f/%u/… placeholders removed (the spec's field codes)."""
    try:
        parts = shlex.split(exec_line)
    except ValueError:
        parts = exec_line.split()
    argv = []
    for p in parts:
        if re.fullmatch(r"%[fFuUdDnNvmi]", p):
            continue
        p = p.replace("%c", name).replace("%k", str(path or "")).replace("%%", "%")
        argv.append(p)
    return argv


def _exec_binary(exec_line: str) -> str:
    """The program an Exec= line starts: 'env A=1 /usr/bin/firefox %u' -> 'firefox'."""
    argv = _exec_argv(exec_line)
    while argv and (argv[0] in ("env", "/usr/bin/env") or "=" in argv[0] and not argv[0].startswith("/")):
        argv.pop(0)
    while argv and argv[0].startswith("-"):
        argv.pop(0)
    if argv and Path(argv[0]).name in ("flatpak", "snap") and "run" in argv:
        # flatpak run --command=x org.app.Id: the sandboxed program is usually named after the app
        cmd = next((a.split("=", 1)[1] for a in argv if a.startswith("--command=")), "")
        app_id = next((a for a in argv[argv.index("run") + 1:] if not a.startswith("-")), "")
        return cmd or app_id.split(".")[-1].lower()
    return Path(argv[0]).name if argv else ""


def _current_desktops() -> set[str]:
    return {d.lower() for d in (os.environ.get("XDG_CURRENT_DESKTOP") or "").split(":") if d}


@lru_cache(maxsize=1)
def _linux_apps() -> tuple[dict[str, DesktopApp], dict[str, str]]:
    """(real name -> app, every name it may be called -> real name)."""
    import shutil
    apps: dict[str, DesktopApp] = {}
    names: dict[str, str] = {}
    seen_ids: set[str] = set()
    desktops = _current_desktops()
    lang = (os.environ.get("LANG") or "").split(".")[0]
    for base in _linux_data_dirs():
        folder = base / "applications"
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.desktop")):
            desktop_id = str(path.relative_to(folder)).replace("/", "-")
            if desktop_id in seen_ids:
                continue  # an earlier folder (e.g. ~/.local/share) overrides this one
            seen_ids.add(desktop_id)
            e = _desktop_entry(path)
            if e.get("Type", "Application") != "Application" or not e.get("Name") or not e.get("Exec"):
                continue
            if e.get("NoDisplay", "").lower() == "true" or e.get("Hidden", "").lower() == "true":
                continue
            only = {d.lower() for d in e.get("OnlyShowIn", "").split(";") if d}
            never = {d.lower() for d in e.get("NotShowIn", "").split(";") if d}
            if desktops and (only and not only & desktops or never & desktops):
                continue
            try_exec = e.get("TryExec")
            if try_exec and not shutil.which(try_exec):
                continue
            name = e["Name"]
            if name in apps:
                continue
            apps[name] = DesktopApp(name, path, desktop_id, e["Exec"], _exec_binary(e["Exec"]))
            # Other names that should find it: the translated name, the generic name
            # ("Web Browser"), the file name ("org.kde.kcalc" -> "kcalc") and the program.
            for other in (e.get(f"Name[{lang}]"), e.get(f"Name[{lang.split('_')[0]}]"), e.get("GenericName"),
                          desktop_id.removesuffix(".desktop").split(".")[-1], apps[name].binary):
                if other:
                    names.setdefault(other, name)
    for name in apps:
        names[name] = name  # real names always win over other apps' nicknames
    return apps, names


def _linux_default(kind: str) -> str | None:
    """Real name of the default browser / file manager, from the desktop's settings."""
    from ..linuxsupport import run, which
    desktop_id = ""
    if kind == "browser" and which("xdg-settings"):
        desktop_id = run(["xdg-settings", "get", "default-web-browser"], timeout=5).stdout.strip()
    elif kind == "files" and which("xdg-mime"):
        desktop_id = run(["xdg-mime", "query", "default", "inode/directory"], timeout=5).stdout.strip()
    apps, _ = _linux_apps()
    return next((a.name for a in apps.values() if desktop_id and a.desktop_id == desktop_id), None)


def _linux_resolve(name: str, names) -> str | None:
    """Spoken name -> real app name among `names` (dict or list of real names)."""
    k = key(name)
    user = USER_ALIASES.get(k) or USER_ALIASES.get(name.lower().strip())
    if user:
        hit = best_match(user, names)
        if hit:
            return hit
    if k in ("browser", "web browser", "internet", "default browser"):
        hit = _linux_default("browser")
        if hit and hit in names:
            return hit
    if k in ("files", "file manager", "file explorer", "explorer", "finder"):
        hit = _linux_default("files")
        if hit and hit in names:
            return hit
    real = [n for n in names if not isinstance(names, dict) or names[n] == n]
    candidates = LINUX_ALIASES.get(k, ())
    by_key = {key(n): n for n in real}
    for candidate in candidates:      # exact real names first: "Settings" must not find "Print Settings"
        if key(candidate) in by_key:
            return by_key[key(candidate)]
    if k in by_key:
        return by_key[k]
    for candidate in candidates:
        hit = best_match(candidate, real, cutoff=0.9)
        if hit:
            return hit
    return best_match(name, names)


def _linux_find_installed(name: str) -> str | None:
    apps, names = _linux_apps()
    hit = _linux_resolve(name, names)
    return names.get(hit) if hit else None


def _linux_launch(app: str) -> None:
    from ..linuxsupport import which
    apps, _ = _linux_apps()
    entry = apps.get(app)
    detached = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                "start_new_session": True}
    if entry:
        # gio / gtk-launch follow the whole desktop-entry spec (D-Bus activation, Terminal=true, …).
        for cmd in ((["gio", "launch", str(entry.path)] if which("gio") else None),
                    (["gtk-launch", entry.desktop_id] if which("gtk-launch") else None)):
            if not cmd:
                continue
            try:
                if subprocess.run(cmd, timeout=15, **detached).returncode == 0:
                    return
            except (OSError, subprocess.SubprocessError):
                pass
        argv = _exec_argv(entry.exec_line, entry.name, entry.path)
    else:
        argv = [app]
    try:
        subprocess.Popen(argv, **detached)
    except OSError as e:
        raise AppError(f"could not open {app}: {e}") from e


def _linux_processes() -> list:
    """This user's processes (other users' and system processes are never touched)."""
    import psutil
    me = os.getuid()
    procs = []
    for p in psutil.process_iter(["name", "exe", "cmdline", "uids", "pid", "ppid"]):
        try:
            if p.info["uids"] and p.info["uids"].real == me and p.info["pid"] != os.getpid():
                procs.append(p)
        except Exception:
            pass
    return procs


def _proc_names(p) -> set[str]:
    """Every name a process goes by: 'firefox-esr', 'firefox' (exe), 'Discord' (argv[0])…"""
    info = p.info
    out = {(info.get("name") or "").lower()}
    if info.get("exe"):
        out.add(Path(info["exe"]).name.lower())
    if info.get("cmdline"):
        out.add(Path(info["cmdline"][0]).name.lower())
    out.discard("")
    return out


def _binary_matches(binary: str, names: set[str]) -> bool:
    b = binary.lower()
    # the kernel cuts process names to 15 characters
    return bool(b) and any(n == b or (len(n) == 15 and b.startswith(n)) for n in names)


def _linux_close(name: str, force: bool) -> list[str]:
    procs = [p for p in _linux_processes() if not _proc_names(p) & LINUX_PROTECTED]
    apps, names = _linux_apps()
    label = None
    matched = []
    # 1. spoken name -> installed app -> its program -> running processes
    hit = _linux_resolve(name, names)
    if hit:
        app = apps[names[hit]]
        matched = [p for p in procs if _binary_matches(app.binary, _proc_names(p))]
        label = app.name
    # 2. fall back to matching the process names themselves ("close spotify")
    if not matched:
        by_name: dict[str, list] = {}
        for p in procs:
            by_name.setdefault((p.info.get("name") or "").lower(), []).append(p)
        stem = best_match(name, [n for n in by_name if n])
        if stem:
            if stem in LINUX_PROTECTED:
                raise AppError(f"I won't close {stem}, it is part of the desktop")
            matched, label = by_name[stem], stem
    if not matched:
        return []
    pids = {p.pid for p in matched}
    # Politely ask only the main process (it closes its own helpers); force kills them all.
    targets = matched if force else [p for p in matched if p.info.get("ppid") not in pids]
    import psutil
    for p in targets:
        try:
            p.send_signal(signal.SIGKILL if force else signal.SIGTERM)
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied as e:
            raise AppError(f"I'm not allowed to close {label}") from e
    if not force:
        _, alive = psutil.wait_procs(targets, timeout=3)
        if alive:
            raise AppError(f"{label} did not close. Say 'force quit {name}' to kill it")
    return [label]


def _linux_running() -> list[str]:
    apps, _ = _linux_apps()
    running: set[str] = set()
    for p in _linux_processes():
        running |= _proc_names(p)
    return sorted(a.name for a in apps.values() if _binary_matches(a.binary, running))


# ============================================================================
# Public API
# ============================================================================
def find_installed(name: str) -> str | None:
    if IS_MAC:
        return _mac_find_installed(name)
    if IS_WINDOWS:
        return _win_find_installed(name)
    if IS_LINUX:
        return _linux_find_installed(name)
    return None


def launch(app: str) -> None:
    if IS_MAC:
        return _mac_launch(app)
    if IS_WINDOWS:
        return _win_launch(app)
    if IS_LINUX:
        return _linux_launch(app)
    raise AppError("opening apps is only supported on Linux, macOS and Windows")


def close(name: str, force: bool = False) -> list[str]:
    if IS_MAC:
        return _mac_close(name, force)
    if IS_WINDOWS:
        return _win_close(name, force)
    if IS_LINUX:
        return _linux_close(name, force)
    raise AppError("closing apps is only supported on Linux, macOS and Windows")


def installed_names() -> list[str]:
    """Names of installed apps (for the AI's context)."""
    try:
        if IS_MAC:
            return list(_mac_installed())
        if IS_WINDOWS:
            return list(_win_installed())
        if IS_LINUX:
            return list(_linux_apps()[0])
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
        if IS_LINUX:
            return _linux_running()
    except Exception:
        pass
    return []
