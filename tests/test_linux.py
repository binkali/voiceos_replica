"""Linux support: desktop files, process matching, Firefox's session file, --trigger, volume.

These use temporary files and fake helper programs, so they run on every OS."""
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceos import pointer, trigger
from voiceos.actions import apps, system


class DesktopFileTests(unittest.TestCase):
    def test_exec_line_placeholders_are_removed(self):
        self.assertEqual(apps._exec_argv("firefox %u"), ["firefox"])
        self.assertEqual(apps._exec_argv('"/opt/My App/app" --name=%c %F', name="My App"),
                         ["/opt/My App/app", "--name=My App"])
        self.assertEqual(apps._exec_argv("printf 100%%"), ["printf", "100%"])

    def test_program_name_from_exec_line(self):
        self.assertEqual(apps._exec_binary("env GDK_BACKEND=x11 /usr/bin/firefox-esr %u"), "firefox-esr")
        self.assertEqual(apps._exec_binary("/usr/bin/flatpak run --branch=stable --command=spotify "
                                           "com.spotify.Client @@u %U @@"), "spotify")
        self.assertEqual(apps._exec_binary("/usr/bin/flatpak run org.gnome.Calculator"), "calculator")
        self.assertEqual(apps._exec_binary("kcalc"), "kcalc")

    def test_only_the_desktop_entry_group_counts(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.desktop"
            f.write_text("[Desktop Entry]\nName=Files\nExec=nautilus --new-window %U\nGenericName=File Manager\n"
                         "[Desktop Action new-window]\nName=New Window\nExec=other\n")
            e = apps._desktop_entry(f)
        self.assertEqual((e["Name"], e["Exec"]), ("Files", "nautilus --new-window %U"))

    def test_spoken_names_find_the_desktops_own_apps(self):
        names = {"KCalc": "KCalc", "Print Settings": "Print Settings", "System Settings": "System Settings",
                 "Konsole": "Konsole", "Text Editor": "Visual Studio Code", "Visual Studio Code": "Visual Studio Code",
                 "Kate": "Kate", "kcalc": "KCalc"}
        with mock.patch.object(apps, "_linux_default", return_value=None):
            resolve = lambda spoken: names.get(apps._linux_resolve(spoken, names))
            self.assertEqual(resolve("calculator"), "KCalc")
            self.assertEqual(resolve("settings"), "System Settings")   # not "Print Settings"
            self.assertEqual(resolve("terminal"), "Konsole")
            self.assertEqual(resolve("notepad"), "Kate")               # a real name beats a nickname
            self.assertEqual(resolve("vs code"), "Visual Studio Code")
            self.assertIsNone(resolve("blorbzap"))

    def test_process_names_cut_by_the_kernel_still_match(self):
        self.assertTrue(apps._binary_matches("gnome-calculator", {"gnome-calculator"[:15]}))
        self.assertTrue(apps._binary_matches("firefox-esr", {"firefox-esr"}))
        self.assertFalse(apps._binary_matches("code", {"vscode-helper"}))


class FirefoxSessionTests(unittest.TestCase):
    @staticmethod
    def mozlz4(raw: bytes) -> bytes:
        """Wrap bytes as an LZ4 block of plain literals (a valid block, just uncompressed)."""
        n = len(raw)
        head = bytes([0xF0]) + bytes([255] * ((n - 15) // 255)) + bytes([(n - 15) % 255]) if n >= 15 \
            else bytes([n << 4])
        return b"mozLz40\0" + n.to_bytes(4, "little") + head + raw

    def test_lz4_block_with_overlapping_match(self):
        # "abc", then copy 9 bytes from 3 back (overlapping), then the final literal "x"
        block = bytes([0x35]) + b"abc" + bytes([3, 0]) + bytes([0x10]) + b"x"
        self.assertEqual(pointer._mozlz4(b"mozLz40\0" + (13).to_bytes(4, "little") + block), b"abcabcabcabcx")

    def test_selected_tab_of_front_window(self):
        session = {"selectedWindow": 2, "windows": [
            {"selected": 1, "tabs": [{"index": 1, "entries": [{"url": "https://wrong.example"}]}]},
            {"selected": 2, "tabs": [{"index": 1, "entries": [{"url": "https://other.example"}]},
                                     {"index": 2, "entries": [{"url": "https://old.example"},
                                                              {"url": "https://cats.example/page"}]}]}]}
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / ".config/mozilla/firefox/abc.default/sessionstore-backups"
            folder.mkdir(parents=True)
            (folder / "recovery.jsonlz4").write_bytes(self.mozlz4(json.dumps(session).encode()))
            with mock.patch.object(Path, "home", return_value=Path(home)):
                self.assertEqual(pointer._firefox_url(), "https://cats.example/page")


@unittest.skipUnless(hasattr(socket, "AF_UNIX"), "Unix sockets only")
class TriggerTests(unittest.TestCase):
    def test_trigger_reaches_the_running_instance(self):
        got = []
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": d}):
            self.assertFalse(trigger.send("talk"))           # nothing running yet
            server = trigger.TriggerServer(lambda: got.append(1))
            self.assertTrue(server.start())
            try:
                self.assertEqual(oct(os.stat(trigger.socket_path()).st_mode & 0o777), "0o600")
                self.assertTrue(trigger.send("talk"))
                for _ in range(50):
                    if got:
                        break
                    time.sleep(0.02)
            finally:
                server.stop()
            self.assertEqual(got, [1])
            self.assertFalse(trigger.socket_path().exists())

    def test_stale_socket_from_a_crash_is_replaced(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": d}):
            stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            stale.bind(str(trigger.socket_path()))
            stale.close()                                    # file left behind, nobody listening
            server = trigger.TriggerServer(lambda: None)
            self.assertTrue(server.start())
            server.stop()


class LinuxVolumeTests(unittest.TestCase):
    def test_wpctl_volume_is_read_and_set_in_percent(self):
        calls = []

        def fake_run(cmd, timeout=10, **kw):
            calls.append(cmd)
            out = "Volume: 0.40\n" if cmd[:2] == ["wpctl", "get-volume"] else ""
            return subprocess.CompletedProcess(cmd, 0, out, "")
        with mock.patch("voiceos.linuxsupport.run", fake_run), \
                mock.patch("voiceos.linuxsupport.which", lambda *n: n[0] if n[0] == "wpctl" else None):
            self.assertEqual(system._linux_volume_get(), (40, False))
            system._linux_volume("up", None)
        self.assertIn(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.50"], calls)
        self.assertIn(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], calls)

    def test_pactl_mute(self):
        calls = []

        def fake_run(cmd, timeout=10, **kw):
            calls.append(cmd)
            out = {"get-sink-volume": "Volume: front-left: 26214 /  40% / -23.88 dB",
                   "get-sink-mute": "Mute: no"}.get(cmd[1], "")
            return subprocess.CompletedProcess(cmd, 0, out, "")
        with mock.patch("voiceos.linuxsupport.run", fake_run), \
                mock.patch("voiceos.linuxsupport.which", lambda *n: n[0] if n[0] == "pactl" else None):
            self.assertEqual(system._linux_volume("mute", None), "Muted.")
        self.assertIn(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"], calls)


if __name__ == "__main__":
    unittest.main()
