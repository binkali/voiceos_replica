"""System controls: volume, brightness, media keys, screenshot, lock, sleep."""
from __future__ import annotations

import datetime as dt
import subprocess
import sys
from pathlib import Path

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")

STEP = 10  # percent per "up/down"


class SystemError_(Exception):
    pass


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    from ..winsupport import NO_WINDOW
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          **NO_WINDOW, **kw)


def _osascript(script: str) -> subprocess.CompletedProcess:
    return _run(["osascript", "-e", script])


def _powershell(script: str) -> subprocess.CompletedProcess:
    from ..winsupport import PS_UTF8
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_UTF8 + script])


# ----------------------------------------------------------------------------
# Windows virtual keys (volume + media); keybd_event works for every app.
# ----------------------------------------------------------------------------
VK = {"mute": 0xAD, "vol_down": 0xAE, "vol_up": 0xAF,
      "next": 0xB0, "previous": 0xB1, "stop": 0xB2, "playpause": 0xB3}


def _win_press(vk: int, times: int = 1) -> None:
    import ctypes
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    for _ in range(times):
        user32.keybd_event(vk, 0, 1, 0)      # KEYEVENTF_EXTENDEDKEY, down
        user32.keybd_event(vk, 0, 1 | 2, 0)  # up


# ----------------------------------------------------------------------------
# Volume
# ----------------------------------------------------------------------------
def volume(action: str, level: int | None = None) -> str:
    if IS_MAC:
        if action == "up":
            _osascript(f"set volume output volume ((output volume of (get volume settings)) + {STEP})"
                       " without output muted")
        elif action == "down":
            _osascript(f"set volume output volume ((output volume of (get volume settings)) - {STEP})")
        elif action == "mute":
            _osascript("set volume with output muted")
            return "Muted."
        elif action == "unmute":
            _osascript("set volume without output muted")
        elif action == "set":
            _osascript(f"set volume output volume {level} without output muted")
        now = _osascript("output volume of (get volume settings)").stdout.strip()
        return f"Volume is at {now} percent." if now.isdigit() else "Done."

    if IS_WINDOWS:
        if action == "up":
            _win_press(VK["vol_up"], STEP // 2)  # each press = 2%
        elif action == "down":
            _win_press(VK["vol_down"], STEP // 2)
        elif action in ("mute", "unmute"):
            _win_press(VK["mute"])  # Windows only has a toggle
            return "Toggled mute."
        elif action == "set":
            # No absolute setter without extra libraries: go to 0, then step up.
            _win_press(VK["vol_down"], 50)
            _win_press(VK["vol_up"], round((level or 0) / 2))
            return f"Volume set to about {level} percent."
        return f"Volume {action}."

    raise SystemError_("volume control is only supported on macOS and Windows")


# ----------------------------------------------------------------------------
# Brightness
# ----------------------------------------------------------------------------
def _mac_display():
    """Built-in display brightness through the DisplayServices framework (no permissions needed)."""
    import ctypes
    import ctypes.util
    cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
    ds = ctypes.CDLL("/System/Library/PrivateFrameworks/DisplayServices.framework/DisplayServices")
    cg.CGMainDisplayID.restype = ctypes.c_uint32
    ds.DisplayServicesGetBrightness.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)]
    ds.DisplayServicesSetBrightness.argtypes = [ctypes.c_uint32, ctypes.c_float]
    display = cg.CGMainDisplayID()

    def get() -> float | None:
        b = ctypes.c_float()
        return b.value if ds.DisplayServicesGetBrightness(display, ctypes.byref(b)) == 0 else None

    def set_(v: float) -> bool:
        return ds.DisplayServicesSetBrightness(display, ctypes.c_float(v)) == 0

    return get, set_


def brightness(action: str, level: int | None = None) -> str:
    if IS_MAC:
        try:
            get, set_ = _mac_display()
        except OSError as e:
            raise SystemError_("brightness control isn't available on this Mac") from e
        current = get()
        if current is None:
            raise SystemError_("I can only change the brightness of the built-in display")
        target = {"up": current + STEP / 100, "down": current - STEP / 100}.get(action, (level or 0) / 100)
        target = max(0.0, min(1.0, target))
        if not set_(target):
            raise SystemError_("the display refused the brightness change")
        return f"Brightness is at {round(target * 100)} percent."

    if IS_WINDOWS:
        r = _powershell("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness")
        cur = r.stdout.strip().splitlines()
        if r.returncode != 0 or not cur or not cur[0].isdigit():
            raise SystemError_("I can only change the brightness of a laptop's built-in screen")
        current = int(cur[0])
        target = {"up": current + STEP, "down": current - STEP}.get(action, level or 0)
        target = max(0, min(100, target))
        _powershell("(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods)"
                    f".WmiSetBrightness(1, {target})")
        return f"Brightness is at {target} percent."

    raise SystemError_("brightness control is only supported on macOS and Windows")


# ----------------------------------------------------------------------------
# Media (play / pause / next / previous)
# ----------------------------------------------------------------------------
_MAC_PLAYERS = ("Spotify", "Music")
_MAC_PLAYER_CMD = {"playpause": "playpause", "play": "play", "pause": "pause",
                   "next": "next track", "previous": "previous track"}
_MAC_NX_KEY = {"playpause": 16, "play": 16, "pause": 16, "next": 17, "previous": 18}


def _mac_media_key(key: int) -> None:
    """Post a hardware media-key event (what the F7–F9 keys send)."""
    import Quartz  # must be imported before AppKit so CGEvent() comes back typed
    from AppKit import NSEvent  # pyobjc

    def post(down: bool):
        flags = 0xA00 if down else 0xB00
        ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14, (0, 0), flags, 0, 0, 0, 8, (key << 16) | ((0xA if down else 0xB) << 8), -1)
        Quartz.CGEventPost(0, ev.CGEvent())

    post(True)
    post(False)


def _mac_running_players() -> list[str]:
    names = _osascript('tell application "System Events" to get name of every application process').stdout
    running = {n.strip() for n in names.split(",")}
    return [p for p in _MAC_PLAYERS if p in running]


def media(action: str) -> str:
    words = {"playpause": "Toggled playback.", "play": "Playing.", "pause": "Paused.",
             "next": "Next track.", "previous": "Previous track."}
    if IS_MAC:
        players = _mac_running_players()
        if players:
            # Talking to the player directly is the most reliable route.
            _osascript(f'tell application "{players[0]}" to {_MAC_PLAYER_CMD[action]}')
        else:
            try:
                _mac_media_key(_MAC_NX_KEY[action])
            except ImportError as e:
                raise SystemError_("media keys need pyobjc: pip install pyobjc-framework-Quartz") from e
        return words[action]
    if IS_WINDOWS:
        _win_press(VK["playpause" if action in ("play", "pause") else action])
        return words[action]
    raise SystemError_("media control is only supported on macOS and Windows")


# ----------------------------------------------------------------------------
# Screenshot / lock / sleep
# ----------------------------------------------------------------------------
def screenshot() -> str:
    stamp = dt.datetime.now().strftime("%Y-%m-%d at %H.%M.%S")
    if IS_MAC:
        path = Path.home() / "Desktop" / f"Screenshot {stamp}.png"
        r = _run(["screencapture", "-x", str(path)])
        if r.returncode != 0 or not path.exists():
            raise SystemError_("the screenshot failed. Check Screen Recording permission for your terminal")
        return "Screenshot saved to your desktop."
    if IS_WINDOWS:
        folder = Path.home() / "Pictures" / "Screenshots"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"Screenshot {stamp}.png"
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
            "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size); "
            f"$bmp.Save('{path}', [System.Drawing.Imaging.ImageFormat]::Png)"
        )
        r = _powershell(ps)
        if r.returncode != 0 or not path.exists():
            raise SystemError_("the screenshot failed")
        return "Screenshot saved to Pictures, Screenshots."
    raise SystemError_("screenshots are only supported on macOS and Windows")


def lock() -> str:
    if IS_MAC:
        # Control+Command+Q is the real "Lock Screen" shortcut but needs Accessibility permission.
        r = _osascript('tell application "System Events" to keystroke "q" using {control down, command down}')
        if r.returncode != 0:
            _run(["pmset", "displaysleepnow"])  # locks if "require password" is set to immediately
        return "Locking the screen."
    if IS_WINDOWS:
        _run(["rundll32.exe", "user32.dll,LockWorkStation"])
        return "Locking the screen."
    raise SystemError_("locking is only supported on macOS and Windows")


def sleep() -> None:
    if IS_MAC:
        _run(["pmset", "sleepnow"])
    elif IS_WINDOWS:
        _powershell("Add-Type -AssemblyName System.Windows.Forms; "
                    "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)")
    else:
        raise SystemError_("sleep is only supported on macOS and Windows")
