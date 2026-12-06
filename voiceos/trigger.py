"""Push-to-talk from outside: the global hotkey, and `python -m voiceos --trigger`.

The hotkey uses pynput (macOS, Windows, and Linux on X11 if pynput is installed).
Wayland doesn't let apps watch the keyboard, so on Linux the reliable way is a
keyboard shortcut in the desktop's own settings that runs

    env PYTHONPATH=<repo> <repo>/.venv/bin/python -m voiceos --trigger

(`python -m voiceos --print-shortcut` prints the exact line), which tells the running VoiceOS (through a small local socket) to listen now,
exactly like the hotkey does. It works on X11 and Wayland, GNOME, KDE and the rest.
"""
from __future__ import annotations

import os
import shlex
import socket
import sys
import threading
from pathlib import Path
from typing import Callable

from .config import CONFIG_DIR


def shortcut_command() -> str:
    """The command line for a desktop keyboard shortcut. Shortcuts start in the home folder,
    so it names the repo explicitly (VoiceOS isn't installed as a package)."""
    repo = Path(__file__).resolve().parent.parent
    return f"env PYTHONPATH={shlex.quote(str(repo))} {shlex.quote(sys.executable)} -m voiceos --trigger"


def socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return Path(runtime) / "voiceos.sock" if runtime and Path(runtime).is_dir() else CONFIG_DIR / "trigger.sock"


def send(command: str = "talk") -> bool:
    """Ask the running VoiceOS to do something ("talk"). False if it isn't running."""
    if not hasattr(socket, "AF_UNIX"):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            s.connect(str(socket_path()))
            s.sendall(command.encode() + b"\n")
        return True
    except OSError:
        return False


class TriggerServer:
    """Listens on the socket and calls `on_talk` for every "talk" it receives."""

    def __init__(self, on_talk: Callable[[], None]):
        self.on_talk = on_talk
        self._sock: socket.socket | None = None

    def start(self) -> bool:
        if not hasattr(socket, "AF_UNIX"):
            return False
        path = socket_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() or path.is_symlink():
                if send("ping"):
                    print("⚠️  Another VoiceOS is already running; --trigger talks to that one.")
                    return False
                path.unlink()  # left over from a crash
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(str(path))
            os.chmod(path, 0o600)  # only this user may trigger it
            s.listen(4)
        except OSError as e:
            print(f"⚠️  --trigger won't work: {e}")
            return False
        self._sock = s
        threading.Thread(target=self._serve, name="trigger", daemon=True).start()
        return True

    def _serve(self) -> None:
        while self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.settimeout(2)
                    data = conn.recv(64).decode("utf-8", "replace").strip()
                except OSError:
                    continue
            if data == "talk":
                try:
                    self.on_talk()
                except Exception as e:
                    print(f"⚠️  {e}")

    def stop(self) -> None:
        s, self._sock = self._sock, None
        if s is not None:
            try:
                s.close()
                socket_path().unlink()
            except OSError:
                pass


def start(hotkey: str, on_talk: Callable[[], None]) -> tuple[Callable[[], None], str]:
    """Start the global hotkey (where the OS allows it) and the --trigger socket.

    Returns (stop function, how to talk), e.g. "press <ctrl>+<alt>+<space>".
    """
    stoppers: list[Callable[[], None]] = []
    how = ""
    from .linuxsupport import IS_LINUX, is_wayland
    if IS_LINUX and is_wayland():
        pass  # pynput would start fine but never see a key press
    else:
        try:
            from pynput import keyboard
            hk = keyboard.GlobalHotKeys({hotkey: on_talk})
            hk.start()
            stoppers.append(hk.stop)
            how = f"press {hotkey}"
        except ImportError:
            if not IS_LINUX:
                print("⚠️  The hotkey needs pynput: pip install pynput")
        except Exception as e:  # bad hotkey string or missing permission
            print(f"⚠️  Hotkey {hotkey!r} not available: {e}")

    server = TriggerServer(on_talk)
    if server.start():
        stoppers.append(server.stop)
        if not how and IS_LINUX:
            how = "use the keyboard shortcut you set up for `python -m voiceos --trigger`"
            print(f"Push-to-talk on Linux: in your desktop's keyboard settings, add a shortcut that runs\n"
                  f"   {shortcut_command()}\n"
                  "(the hotkey from the config can't be watched here" +
                  (" on Wayland" if is_wayland() else "; or pip install pynput") + ").")

    def stop() -> None:
        for fn in stoppers:
            try:
                fn()
            except Exception:
                pass
    return stop, how
