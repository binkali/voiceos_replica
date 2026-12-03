import unittest

from voiceos.actions import web
from voiceos.commands import parse
from voiceos.fuzzy import best_match


class ParseTests(unittest.TestCase):
    def check(self, text, intent, target=None, **extra):
        cmd = parse(text)
        self.assertEqual(cmd.intent, intent, f"{text!r} -> {cmd}")
        if target is not None:
            self.assertEqual(cmd.target, target, f"{text!r} -> {cmd}")
        for k, v in extra.items():
            self.assertEqual(cmd.extra.get(k), v, f"{text!r} -> {cmd}")

    def test_open(self):
        self.check("Open Spotify", "open", "spotify")
        self.check("could you please launch the calculator app", "open", "calculator")
        self.check("hey assistant, start google chrome please.", "open", "google chrome")
        self.check("open youtube in the browser", "website", "youtube")

    def test_close(self):
        self.check("close Chrome", "close", "chrome", force=False)
        self.check("quit the music app", "close", "music")
        self.check("force quit Microsoft Word", "close", "microsoft word", force=True)
        self.check("kill discord", "close", "discord", force=True)

    def test_websites(self):
        self.check("go to github dot com", "website", "github.com")
        self.check("open the website reddit", "website", "reddit")
        self.check("open youtube.com", "open", "youtube.com")

    def test_search(self):
        self.check("search for cat videos on youtube", "search", "cat videos", engine="youtube")
        self.check("play lofi beats on youtube", "search", "lofi beats", engine="youtube")
        self.check("google how tall is mount everest", "search", "how tall is mount everest", engine="google")
        self.check("look up python decorators", "search", "python decorators", engine="google")
        self.check("wikipedia alan turing", "search", "alan turing", engine="wikipedia")

    def test_misc(self):
        self.check("what time is it?", "time")
        self.check("what's the date today", "date")
        self.check("turn the volume up", "volume", "up")
        self.check("set volume to 35 percent", "volume", "set", level=35)
        self.check("mute", "volume", "mute")
        self.check("unmute", "volume", "unmute")
        self.check("goodbye", "exit")
        self.check("stop listening", "exit")
        self.check("the weather is nice", "unknown")
        self.check("", "none")


class FuzzyTests(unittest.TestCase):
    apps = ["Google Chrome", "Safari", "Visual Studio Code", "Microsoft Word",
            "System Settings", "Calculator", "Music", "Spotify", "Photo Booth", "Photos"]

    def test_matches(self):
        self.assertEqual(best_match("chrome", self.apps), "Google Chrome")
        self.assertEqual(best_match("spotify", self.apps), "Spotify")
        self.assertEqual(best_match("calculater", self.apps), "Calculator")
        self.assertEqual(best_match("photos", self.apps), "Photos")
        self.assertEqual(best_match("word", self.apps), "Microsoft Word")
        self.assertIsNone(best_match("photoshop", self.apps))
        self.assertIsNone(best_match("banana", self.apps))


class WebTests(unittest.TestCase):
    def test_urls(self):
        self.assertEqual(web.to_url("github"), "https://github.com")
        self.assertEqual(web.to_url("example.org"), "https://example.org")
        self.assertEqual(web.to_url("hacker news"), "https://hackernews.com")
        self.assertTrue(web.looks_like_url("news.ycombinator.com"))
        self.assertFalse(web.looks_like_url("spotify"))
        self.assertIn("q=cat+videos", web.search_url("cat videos", "duckduckgo"))


if __name__ == "__main__":
    unittest.main()
