import unittest
from pathlib import Path

from voiceos import config as config_mod
from voiceos.assistant import Assistant
from voiceos.commands import parse
from voiceos.engine import strip_wake_word


class NewIntentTests(unittest.TestCase):
    def check(self, text, intent, target=None, **extra):
        cmd = parse(text)
        self.assertEqual(cmd.intent, intent, f"{text!r} -> {cmd}")
        if target is not None:
            self.assertEqual(cmd.target, target, f"{text!r} -> {cmd}")
        for k, v in extra.items():
            self.assertEqual(cmd.extra.get(k), v, f"{text!r} -> {cmd}")

    def test_system(self):
        self.check("take a screenshot", "screenshot")
        self.check("screenshot", "screenshot")
        self.check("lock the screen", "lock")
        self.check("lock my computer", "lock")
        self.check("put the computer to sleep", "sleep")
        self.check("sleep mode", "sleep")
        self.check("go to sleep", "sleep")

    def test_brightness(self):
        self.check("brightness up", "brightness", "up")
        self.check("dim the screen", "brightness", "down")
        self.check("set brightness to 70 percent", "brightness", "set", level=70)

    def test_media(self):
        self.check("pause", "media", "pause")
        self.check("pause the music", "media", "pause")
        self.check("stop the music", "media", "pause")
        self.check("play", "media", "play")
        self.check("resume", "media", "play")
        self.check("next song", "media", "next")
        self.check("skip", "media", "next")
        self.check("previous track", "media", "previous")
        self.check("play lofi on youtube", "search", "lofi", engine="youtube")
        self.check("play some lofi music", "search", "lofi music", engine="youtube")
        self.check("play the music", "media", "play")
        self.check("stop spotify", "close", "spotify")

    def test_reload(self):
        self.check("reload config", "reload")


class SpokenLetterWakeWordTests(unittest.TestCase):
    W = ["jarvis", "big j", "sniper", "lj"]

    def test_variants(self):
        for said, rest in [("Jarvis, open Safari.", "open Safari."), ("Big J, next song", "next song"),
                           ("big jay pause", "pause"), ("Sniper open notes", "open notes"),
                           ("L.J., open Spotify", "open Spotify"), ("el jay mute", "mute"),
                           ("L J volume up", "volume up"), ("Big J.", "")]:
            self.assertEqual(strip_wake_word(said, self.W), (True, rest), said)
        for said in ["I love Jarvis movies", "the sniper was good", "elijah open safari", "LJs house"]:
            self.assertFalse(strip_wake_word(said, self.W)[0], said)


class WakeWordTests(unittest.TestCase):
    W = ["computer", "hey assistant"]

    def test_strip(self):
        self.assertEqual(strip_wake_word("Computer, open Safari.", self.W), (True, "open Safari."))
        self.assertEqual(strip_wake_word("hey computer open safari", self.W), (True, "open safari"))
        self.assertEqual(strip_wake_word("Hey, assistant! what time is it", self.W), (True, "what time is it"))
        self.assertEqual(strip_wake_word("Computer.", self.W), (True, ""))
        self.assertEqual(strip_wake_word("my computer is slow", self.W), (False, "my computer is slow"))
        self.assertEqual(strip_wake_word("computers are great", self.W)[0], False)


class ConfigTests(unittest.TestCase):
    def test_example_config_loads(self):
        cfg = config_mod.load(config_mod.EXAMPLE_PATH)
        self.assertEqual(cfg.mode, "wake")
        self.assertEqual(cfg.wake_words, ["jarvis", "big j", "sniper", "lj"])
        self.assertEqual(cfg.name, "Jarvis")
        self.assertEqual(cfg.ai_gemini_model, "gemini-2.5-flash")
        self.assertEqual([e.source or e.query for e in cfg.instant], ["weather", "news"])
        self.assertGreaterEqual(len(cfg.commands), 3)
        self.assertEqual(cfg.app_aliases["editor"], "Visual Studio Code")

    def test_bad_config(self):
        p = Path(self.id() + ".toml")
        try:
            p.write_text('mode = "sometimes"\n')
            with self.assertRaises(config_mod.ConfigError):
                config_mod.load(p)
            p.write_text('[[commands]]\nactions = ["open safari"]\n')
            with self.assertRaises(config_mod.ConfigError):
                config_mod.load(p)
        finally:
            p.unlink(missing_ok=True)

    def test_custom_commands(self):
        cfg = config_mod.load(config_mod.EXAMPLE_PATH)
        cfg.ai_enabled = False
        said = []
        a = Assistant(cfg, dry_run=True, say=said.append)
        self.assertEqual(a.handle_text("Work mode, please"), "Work mode on. Good luck!")
        # placeholders are URL-encoded inside URLs
        import io, contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            a.handle_text("translate guten morgen")
        self.assertIn("text=guten+morgen", out.getvalue())
        # no "say": each step's reply is spoken
        a.cfg.commands.append(config_mod.CustomCommand(["look into {thing}"], ["search for {thing} on google"]))
        with contextlib.redirect_stdout(io.StringIO()):
            a.handle_text("look into berlin weather")
        self.assertTrue(any("berlin weather" in s for s in said), said)

    def test_user_aliases_and_sites(self):
        cfg = config_mod.Config(sites={"school portal": "https://example.edu"})
        a = Assistant(cfg, dry_run=True)
        self.assertEqual(a.handle_text("go to school portal"), "Opening example.edu.")


if __name__ == "__main__":
    unittest.main()
