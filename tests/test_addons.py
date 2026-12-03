"""Pointer ('what is this'), instant answers, ElevenLabs fallback. All offline."""
import contextlib
import io
import time
import unittest
from unittest import mock

from voiceos import pointer, speaker, websearch
from voiceos.commands import parse
from voiceos.instant import InstantAnswers, InstantEntry


def loop(cx, cy, r, t0=0.0, n=40):
    import math
    return [(t0 + i * 0.02, cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n))
            for i in range(n + 1)]


class CircleTests(unittest.TestCase):
    def test_loop_found(self):
        box = pointer.find_circle(loop(500, 300, 80), since=-1)
        self.assertIsNotNone(box)
        l, t, r, b = box
        self.assertAlmostEqual((l + r) / 2, 500, delta=3)
        self.assertAlmostEqual((t + b) / 2, 300, delta=3)

    def test_straight_line_is_not_a_loop(self):
        line = [(i * 0.02, 100 + i * 10, 200) for i in range(40)]
        self.assertIsNone(pointer.find_circle(line, since=-1))

    def test_old_and_tiny_loops_ignored(self):
        self.assertIsNone(pointer.find_circle(loop(500, 300, 80, t0=0), since=100))  # too old
        self.assertIsNone(pointer.find_circle(loop(500, 300, 5), since=-1))          # jitter

    def test_latest_loop_wins(self):
        moves = loop(200, 200, 60, t0=0) + loop(900, 600, 60, t0=5)
        l, t, r, b = pointer.find_circle(moves, since=-1)
        self.assertGreater(l, 800)

    def test_sample_points_inside_box(self):
        pts = pointer.sample_points((100, 100, 300, 200))
        self.assertEqual(len(pts), 13)
        self.assertTrue(all(100 <= x <= 300 and 100 <= y <= 200 for x, y in pts))


PAGE = """<!doctype html><html lang="de"><head>
<title>Beispiel Shop</title>
<meta name="description" content="Der beste Shop für Schach.">
<meta property="og:site_name" content="Beispiel">
<meta name="generator" content="WordPress 6.9">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Roboto+Slab:wght@400&family=Inter">
<style>
:root { --brand: 'Inter', sans-serif; }
body { font-family: var(--brand); }
.hero-title { font-family: "Roboto Slab", serif; }
@font-face { font-family: 'Chess Icons'; src: url(x.woff2); }
</style></head><body>
<h1 class="hero-title">Hol dir 50% Rabatt</h1>
<nav><a href="/play"><span class="nav-text">Spielen</span></a></nav>
<img src="a.png" alt="Avatar Bild">
<script>var x = "Spielen";</script>
</body></html>"""


class PageAnalysisTests(unittest.TestCase):
    def setUp(self):
        pointer._page_cache.clear()

    def analyze(self, texts):
        with mock.patch.object(pointer, "_fetch", return_value=PAGE):
            return pointer.analyze_page("https://example.de/shop", texts)

    def test_page_facts(self):
        p = self.analyze([])
        self.assertEqual(p.title, "Beispiel Shop")
        self.assertEqual(p.description, "Der beste Shop für Schach.")
        self.assertEqual(p.site_name, "Beispiel")
        self.assertEqual(p.language, "de")
        self.assertEqual(p.generator, "WordPress 6.9")
        self.assertEqual(p.body_font, "Inter")
        for font in ("Roboto Slab", "Inter", "Chess Icons"):
            self.assertIn(font, p.fonts)

    def test_element_found_in_source(self):
        p = self.analyze(["Hol dir 50% Rabatt", "Spielen", "Avatar Bild"])
        h1 = p.elements["hol dir 50% rabatt"]
        self.assertEqual((h1["tag"], h1["font"]), ("h1", "Roboto Slab"))
        link = p.elements["spielen"]
        self.assertEqual((link["tag"], link["link"], link["font"]), ("span", "/play", "Inter"))
        self.assertEqual(p.elements["avatar bild"]["tag"], "img")

    def test_facts_and_plain_answer(self):
        p = self.analyze(["Hol dir 50% Rabatt"])
        screen = pointer.ScreenInfo(app="Firefox", page_url="https://example.de/shop",
                                    elements=[{"role": "Heading (level 1)", "text": "Hol dir 50% Rabatt", "link": ""}])
        text = pointer.facts_text(screen, p, "the element under the mouse pointer")
        self.assertIn("<h1>", text)
        self.assertIn("font Roboto Slab", text)
        self.assertIn("Description: Der beste Shop", text)
        answer = pointer.plain_answer(screen, p)
        self.assertIn("heading that says: Hol dir 50% Rabatt", answer)
        self.assertIn("Roboto Slab", answer)

    def test_download_failure_is_reported(self):
        with mock.patch.object(pointer, "_fetch", side_effect=OSError("offline")):
            p = pointer.analyze_page("https://example.de/x", ["a"])
        self.assertIn("could not download", p.error)


class PointerCommandTests(unittest.TestCase):
    def test_phrases(self):
        for s in ["what is this", "what font is this", "explain this", "where does this link go",
                  "what am I looking at", "summarize the highlighted text", "translate this",
                  "what is under the mouse"]:
            self.assertEqual(parse(s).intent, "pointer", s)
        for s in ["what time is it", "open this", "how is it going", "search for this song"]:
            self.assertNotEqual(parse(s).intent, "pointer", s)

    def test_assistant_uses_source_facts_not_images(self):
        from voiceos.assistant import Assistant
        from voiceos.config import Config
        a = Assistant(Config(ai_enabled=False))
        screen = pointer.ScreenInfo(app="Safari", elements=[{"role": "Link", "text": "Spielen", "link": "/play"}])
        with mock.patch.object(pointer, "gather", return_value=(screen, None, "the element under the mouse pointer")), \
                contextlib.redirect_stdout(io.StringIO()):
            reply = a.handle_text("what is this")
        self.assertEqual(reply, "That's a link that says: Spielen.")


class InstantTests(unittest.TestCase):
    def test_prepared_answer_is_instant(self):
        e = InstantEntry(["weather", "what's the weather"], source="weather")
        ia = InstantAnswers([e])
        with mock.patch.object(websearch, "weather", return_value="It's 5 degrees.") as w:
            ia._research(e)
            self.assertIs(ia.match("what's the weather"), e)
            self.assertEqual(ia.answer(e), "It's 5 degrees.")
            self.assertEqual(w.call_count, 1)  # answered from the cache, not researched again

    def test_query_is_summarised_by_ai(self):
        e = InstantEntry(["news"], query="top news")
        ia = InstantAnswers([e], summarize=lambda instr, material: "Big news today.")
        with mock.patch.object(websearch, "search_compact", return_value="1. Thing happened"):
            self.assertEqual(ia.answer(e), "Big news today.")

    def test_assistant_answers_instant_phrase(self):
        from voiceos.assistant import Assistant
        from voiceos.config import Config
        e = InstantEntry(["weather"], source="weather")
        e.answer, e.updated = "Sunny.", time.time()
        a = Assistant(Config(ai_enabled=False, instant=[e]))
        self.assertEqual(a.handle_text("Weather?"), "Sunny.")


class SpeakerTests(unittest.TestCase):
    def test_elevenlabs_failure_falls_back_to_system_voice(self):
        s = speaker.Speaker(provider="elevenlabs", eleven_key="k")
        with mock.patch.object(s, "_eleven_pcm", side_effect=RuntimeError("quota")), \
                mock.patch.object(s, "_system_say") as system, contextlib.redirect_stdout(io.StringIO()):
            s.say("Hello")
        system.assert_called_once_with("Hello")

    def test_elevenlabs_used_when_available(self):
        s = speaker.Speaker(provider="elevenlabs", eleven_key="k")
        with mock.patch.object(s, "_eleven_pcm", return_value=b"\0\0") as el, \
                mock.patch.object(s, "_play_pcm") as play, mock.patch.object(s, "_system_say") as system, \
                contextlib.redirect_stdout(io.StringIO()):
            s.say("Hello")
        el.assert_called_once()
        play.assert_called_once_with(b"\0\0")
        system.assert_not_called()

    def test_short_replies_are_cached(self):
        import tempfile
        from pathlib import Path
        s = speaker.Speaker(provider="elevenlabs", eleven_key="k")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(speaker, "CACHE_DIR", Path(d)), \
                mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b"\1\0"
            self.assertEqual(s._eleven_pcm("Opening Safari."), b"\1\0")
            self.assertEqual(s._eleven_pcm("Opening Safari."), b"\1\0")
            self.assertEqual(urlopen.call_count, 1)


if __name__ == "__main__":
    unittest.main()
