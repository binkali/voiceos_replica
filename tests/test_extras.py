import contextlib
import datetime as dt
import http.server
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceos import assistant as assistant_mod
from voiceos import net, pointer, quick, speaker, websearch
from voiceos.actions import desktop
from voiceos.assistant import Assistant
from voiceos.commands import is_yes, parse, parse_clock, parse_duration
from voiceos.config import Config
from voiceos.memory import Memory
from voiceos.reminders import Item, Reminders, next_clock_time, say_duration


def quiet(fn, *args, **kw):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args, **kw)


def offline_assistant(**cfg):
    return Assistant(Config(ai_enabled=False, **cfg), dry_run=True)


class ParseTests(unittest.TestCase):
    def test_durations_and_clock(self):
        self.assertEqual(parse_duration("10 minutes"), 600)
        self.assertEqual(parse_duration("an hour and a half"), 5400)
        self.assertEqual(parse_duration("twenty five seconds"), 25)
        self.assertEqual(parse_duration("1 hour 30 minutes"), 5400)
        self.assertIsNone(parse_duration("a while"))
        self.assertEqual(parse_clock("5:30 pm"), {"hour": 17, "minute": 30, "exact": True})
        self.assertEqual(parse_clock("5"), {"hour": 5, "minute": 0, "exact": False})
        self.assertIsNone(parse_clock("lunch"))

    def test_new_intents(self):
        cases = {
            "set a timer for 10 minutes": "timer", "set a 5 minute timer": "timer",
            "remind me in 20 minutes to call mom": "reminder", "remind me to stretch at 5 pm": "reminder",
            "cancel my timers": "cancel_timers", "how much time is left": "timers",
            "remember that my gym is fitx": "remember", "what do you remember": "recall",
            "forget about my gym": "forget", "summarize what i copied": "clipboard",
            "translate my clipboard to spanish": "clipboard", "summarize this page": "page",
            "what is this page about": "page", "type hello world": "type",
        }
        for text, intent in cases.items():
            self.assertEqual(parse(text).intent, intent, text)
        # the old commands still win where they should
        self.assertEqual(parse("summarize the highlighted text").intent, "pointer")
        self.assertEqual(parse("remind me in 5 minutes to turn the volume up").intent, "reminder")

    def test_yes_no(self):
        self.assertTrue(is_yes("Yes, please."))
        self.assertTrue(is_yes("sure go ahead"))
        self.assertFalse(is_yes("no don't"))
        self.assertFalse(is_yes(None))


class QuickAnswerTests(unittest.TestCase):
    def test_local_answers(self):
        self.assertEqual(quick.answer("what's 15 percent of 80", online=False), "15 percent of 80 is 12.")
        self.assertEqual(quick.answer("what is 12 times 7", online=False), "12 times 7 is 84.")
        self.assertEqual(quick.answer("convert 5 miles to km", online=False), "5 miles is 8.05 kilometers.")
        self.assertEqual(quick.answer("how many feet in a mile", online=False), "1 mile is 5,280 feet.")
        self.assertEqual(quick.answer("100 fahrenheit in celsius", online=False),
                         "100 degrees Fahrenheit is 37.78 degrees Celsius.")
        for text in ("what is 2023", "what is rock and roll", "open safari", "what time is it"):
            self.assertIsNone(quick.answer(text, online=False), text)

    def test_world_time(self):
        now = dt.datetime(2026, 12, 4, 12, 0, tzinfo=dt.timezone.utc)
        self.assertIn("9:00 PM", quick.world_time("what time is it in tokyo", now=now))
        self.assertIn("4:00 AM", quick.world_time("time in san francisco", now=now))
        self.assertIsNone(quick.world_time("what time is it in narnia", now=now))

    def test_currency_and_weather_use_the_web_only_when_addressed(self):
        with mock.patch.object(websearch, "exchange_rate", return_value=0.5) as rate:
            self.assertEqual(quick.answer("100 dollars in euros"), "100 US dollars is about 50 euros.")
            self.assertIsNone(quick.answer("100 dollars in euros", online=False))
            self.assertEqual(rate.call_count, 1)
        with mock.patch.object(websearch, "weather", return_value="Sunny.") as w:
            self.assertEqual(quick.answer("will it rain tomorrow in oslo"), "Sunny.")
            w.assert_called_with("oslo", 1, timeout=6)

    def test_wikipedia_only_for_matching_articles(self):
        with mock.patch.object(websearch, "wikipedia_summary", return_value=("Black hole", "A black hole is dense.")):
            self.assertEqual(quick.who_what("what is a black hole"), "A black hole is dense.")
        with mock.patch.object(websearch, "wikipedia_summary", return_value=("Hole (band)", "Hole was a band.")):
            self.assertIsNone(quick.who_what("what is a black hole"))
        with mock.patch.object(websearch, "wikipedia_summary") as wiki:
            self.assertIsNone(quick.who_what("who is the current president"))
            wiki.assert_not_called()

    def test_assistant_answers_quickly_without_ai(self):
        a = offline_assistant()
        self.assertEqual(a.handle_text("What is 6 times 7?"), "6 times 7 is 42.")
        a = offline_assistant(quick_answers=False)
        self.assertIsNone(quiet(a.handle_text, "what is 6 times 7"))


class ReminderTests(unittest.TestCase):
    def test_fires_and_persists(self):
        fired = []
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.json"
            r = Reminders(on_fire=fired.append)
            r.load(path)
            r.start()
            r.add(Item(time.time() + 0.2, "timer", label="1 minute"))
            r.add(Item(time.time() + 3600, "reminder", text="call mom"))
            self.assertEqual(len(json.loads(path.read_text())), 2)
            deadline = time.time() + 3
            while not fired and time.time() < deadline:
                time.sleep(0.05)
            r.stop()
            self.assertEqual(fired, ["Your 1 minute timer is done."])
            self.assertEqual([i.text for i in Reminders(print).load(path) or []], [])  # nothing missed
            again = Reminders(print)
            again.load(path)
            self.assertEqual([i.text for i in again.pending()], ["call mom"])

    def test_missed_while_off(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.json"
            path.write_text(json.dumps([{"due": time.time() - 100, "kind": "reminder", "text": "x", "label": ""}]))
            r = Reminders(print)
            self.assertEqual([i.text for i in r.load(path)], ["x"])
            self.assertEqual(r.pending(), [])

    def test_helpers(self):
        self.assertEqual(say_duration(5400), "1 hour and 30 minutes")
        self.assertEqual(say_duration(61), "1 minute and 1 second")
        now = dt.datetime(2026, 12, 4, 18, 0)
        self.assertEqual(dt.datetime.fromtimestamp(next_clock_time(17, 0, now)).day, 5)  # passed: tomorrow

    def test_assistant_timer_commands(self):
        a = offline_assistant()
        self.assertEqual(a.handle_text("set a timer for 10 minutes"), "Timer set for 10 minutes.")
        self.assertEqual(a.handle_text("Remind me in 2 hours to take my pills"),
                         "Okay, I'll remind you to take your pills in 2 hours.")
        self.assertIn("10 minute timer has", a.handle_text("how much time is left"))
        self.assertEqual(a.handle_text("cancel my timers"), "Cancelled 1 timer.")
        self.assertEqual(a.handle_text("cancel all reminders"), "Cancelled 1 reminder.")
        self.assertEqual(a.handle_text("how much time is left"), "You have no timers or reminders.")
        self.assertIn("When should I remind you", a.handle_text("remind me to do the dishes"))


class MemoryTests(unittest.TestCase):
    def test_remember_recall_forget(self):
        a = offline_assistant()
        self.assertEqual(a.handle_text("Remember that my gym is FitX on Main Street."), "Okay, I'll remember that.")
        self.assertEqual(a.memory.all(), ["my gym is FitX on Main Street"])  # original capitals kept
        self.assertEqual(a.handle_text("what do you remember"), "I remember that your gym is FitX on Main Street.")
        self.assertEqual(a.handle_text("forget about my gym"), "Okay, I forgot that.")
        self.assertEqual(a.memory.all(), [])

    def test_facts_reach_the_ai_prompt(self):
        from voiceos import ai as ai_mod
        m = Memory()
        m.add("I am vegetarian")
        c = ai_mod.AIClient(object(), facts_fn=m.all)
        self.assertIn("I am vegetarian", c._system([], [], None))

    def test_saved_to_file(self):
        with tempfile.TemporaryDirectory() as d:
            m = Memory()
            m.load(Path(d) / "m.json")
            m.add("my car is blue")
            again = Memory()
            again.load(Path(d) / "m.json")
            self.assertEqual(again.all(), ["my car is blue"])


class DesktopCommandTests(unittest.TestCase):
    def test_clipboard_without_ai_reads_it(self):
        a = offline_assistant()
        with mock.patch.object(desktop, "clipboard_text", return_value="Hello there."):
            self.assertEqual(a.handle_text("what's on my clipboard"), "Hello there.")
            self.assertIn("I need the AI to summarize it", a.handle_text("summarize what I copied"))
        with mock.patch.object(desktop, "clipboard_text", return_value=""):
            self.assertEqual(a.handle_text("read my clipboard"), "Your clipboard has no text in it.")

    def test_clipboard_with_ai(self):
        a = offline_assistant()
        a.ai = mock.Mock()
        a.ai.summarize.return_value = "Hola."
        with mock.patch.object(desktop, "clipboard_text", return_value="Hello."):
            self.assertEqual(quiet(a.handle_text, "translate my clipboard to spanish"), "Hola.")
        self.assertIn("into Spanish", a.ai.summarize.call_args[0][0])

    def test_page_summary(self):
        a = offline_assistant()
        html = ("<html><title>Cats</title><nav>Home About Contact</nav><p>Cats are small carnivorous "
                "mammals that people keep as pets.</p><script>x()</script></html>")
        with mock.patch.object(pointer, "front_page_url", return_value=("Safari", "https://cats.example")), \
                mock.patch.object(pointer, "_fetch", return_value=html):
            reply = a.handle_text("summarize this page")
        self.assertEqual(reply, "That's Cats. Cats are small carnivorous mammals that people keep as pets.")
        with mock.patch.object(pointer, "front_page_url", return_value=("Finder", "")):
            self.assertIn("can't see a web page", a.handle_text("summarize this page"))

    def test_type_keeps_original_spelling(self):
        a = offline_assistant()
        self.assertEqual(a.handle_text("Type Hello World"), "[dry run] would type 'Hello World'")


class RiskyActionTests(unittest.TestCase):
    def plan_with(self, actions, confirm=None, text="make my computer safe"):
        a = offline_assistant()
        a.ai = mock.Mock()
        a.ai.plan.return_value = {"say": "", "actions": actions, "search": ""}
        a.on_ai_start = lambda: None
        a.confirm = confirm
        return a, quiet(a.handle_text, text)

    def test_ai_lock_needs_confirmation(self):
        asked = []
        a, reply = self.plan_with(["lock the screen"], confirm=lambda q: asked.append(q) or False)
        self.assertEqual(asked, ["Should I lock the screen?"])
        self.assertEqual(reply, "Okay, I left that alone.")
        self.assertEqual(a.after_reply, [])
        a, reply = self.plan_with(["lock the screen"], confirm=lambda q: True)
        self.assertEqual(reply, "[dry run] lock screen")

    def test_no_question_when_the_user_said_it(self):
        a, reply = self.plan_with(["force quit Xcode"], confirm=lambda q: self.fail("asked"),
                                  text="the coding app hangs, force it")
        self.assertIn("would close 'xcode' (force=True)", reply)


class CacheTests(unittest.TestCase):
    def test_lifetime_depends_on_the_question(self):
        self.assertEqual(assistant_mod._cache_ttl("what's the score"), 120)
        self.assertEqual(assistant_mod._cache_ttl("who won in 2022"), 900)
        self.assertEqual(assistant_mod._cache_ttl("how far is the moon"), 86400)
        self.assertEqual(assistant_mod._cache_key("Do you know how far the moon is?"), "how far the moon is")

    def test_streamed_answers_are_not_spoken_twice(self):
        a = offline_assistant()
        a.ai = mock.Mock()
        a.ai.plan.return_value = {"say": "Eight legs.", "actions": [], "search": "", "spoken": True}
        a.on_ai_start = lambda: None
        a.speak_stream = lambda s: None
        reply = a.handle_text("how many legs does a spider have")
        self.assertEqual(reply, "")
        self.assertTrue(a.spoke_streaming)
        self.assertEqual(a.handle_text("how many legs does a spider have"), "Eight legs.")  # from the cache


class SpeakerQueueTests(unittest.TestCase):
    def test_async_queue_order_and_stop(self):
        s = speaker.Speaker(provider="system")
        spoken, gate = [], threading.Event()

        def fake_say(text):
            spoken.append(text)
            if text == "first":
                gate.wait(2)
        with mock.patch.object(s, "_system_say", side_effect=fake_say), contextlib.redirect_stdout(io.StringIO()):
            s.say_async("first")
            s.say_async("second")
            s.say_async("third")
            time.sleep(0.1)
            self.assertTrue(s.speaking)
            s.stop()            # barge-in: drops "second" and "third"
            gate.set()
            s.wait(2)
            s.say("after")
        self.assertEqual(spoken, ["first", "after"])


class EngineTests(unittest.TestCase):
    def make(self, recordings, transcripts, **kw):
        from voiceos.engine import Engine
        spoken = []

        class FakeSpeaker:
            speaking, last_audio_start = False, 0.0
            say = say_async = staticmethod(spoken.append)

            def wait(self, timeout=None):
                pass

            def stop(self):
                spoken.append("<stopped>")

        recs, texts = iter(recordings), iter(transcripts)
        listener = mock.Mock(record_phrase=lambda timeout_s=None, abort=None: next(recs, None))
        stt = mock.Mock(transcribe=lambda pcm: next(texts))
        e = Engine(offline_assistant(), listener, stt, FakeSpeaker(), sounds=False, **kw)
        return e, spoken

    def test_follow_ups_need_no_wake_word(self):
        e, spoken = self.make([b"pcm", b"pcm"], ["what is 2 plus 2", "Jarvis, what is 3 plus 3"], conversation_s=1)
        self.assertTrue(quiet(e._respond, "what is 1 plus 1"))
        quiet(e._converse)
        self.assertEqual(spoken, ["1 plus 1 is 2.", "2 plus 2 is 4.", "3 plus 3 is 6."])

    def test_conversation_off(self):
        e, spoken = self.make([b"pcm"], ["what is 2 plus 2"], conversation_s=0)
        quiet(e._converse)
        self.assertEqual(spoken, [])

    def test_spoken_confirmation(self):
        e, spoken = self.make([b"pcm", b"pcm"], ["yes please", "no"])
        self.assertTrue(quiet(e._confirm, "Should I lock the screen?"))
        self.assertFalse(quiet(e._confirm, "Should I lock the screen?"))

    def test_hotkey_interrupts_speech(self):
        e, spoken = self.make([], [])
        e.speaker.speaking = True
        e.trigger()
        self.assertEqual(spoken, ["<stopped>"])
        self.assertTrue(e._trigger.is_set())


class NetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            connections = set()

            def log_message(self, *a):
                pass

            def do_POST(self):
                Handler.connections.add(self.client_address)
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path.startswith("/sse"):
                    data = b"".join(b"data: " + json.dumps({"n": i}).encode() + b"\r\n\r\n" for i in range(3))
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                else:
                    data = body if self.path == "/echo" else b'{"error": "nope"}'
                    self.send_response(200 if self.path == "/echo" else 500)
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        cls.handler = Handler
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_keep_alive_json_sse_and_errors(self):
        self.handler.connections.clear()
        for i in range(3):
            self.assertEqual(net.post_json(self.base + "/echo", {"i": i}), {"i": i})
        self.assertEqual(len(self.handler.connections), 1)  # one connection reused for all three
        self.assertEqual([e["n"] for e in net.stream_sse(self.base + "/sse", {})], [0, 1, 2])
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            net.post_json(self.base + "/fail", {})
        self.assertEqual(ctx.exception.code, 500)


class WindowsOutputTests(unittest.TestCase):
    def test_helper_output_is_read_as_utf8(self):
        from voiceos.actions import apps, system
        from voiceos.winsupport import PS_UTF8
        for mod in (apps, system):
            with mock.patch.object(mod.subprocess, "run") as run:
                mod._run(["x"])
            kw = run.call_args.kwargs
            self.assertEqual((kw["encoding"], kw["errors"]), ("utf-8", "replace"))
        with mock.patch.object(system.subprocess, "run") as run:
            system._powershell("Get-Thing")
        self.assertTrue(run.call_args.args[0][-1].startswith(PS_UTF8))

    def test_bytes_from_a_german_windows_console_dont_crash(self):
        import subprocess
        import sys
        from voiceos.actions import apps
        code = "import sys; sys.stdout.buffer.write(bytes([0x81, 0x41]))"  # "ü" in code page 850
        r = apps._run([sys.executable, "-c", code])
        self.assertEqual(r.stdout, "\ufffdA")
        self.assertIsInstance(r, subprocess.CompletedProcess)


class VoiceChoiceTests(unittest.TestCase):
    def test_auto_uses_elevenlabs_when_a_key_is_set(self):
        self.assertEqual(speaker.choose_voice("auto", "k"), ("elevenlabs", ""))
        self.assertEqual(speaker.choose_voice("auto", ""), ("system", ""))

    def test_hints(self):
        # Old config files say provider = "system": a key pasted into them must still be used.
        provider, hint = speaker.choose_voice("system", "k")
        self.assertEqual(provider, "elevenlabs")
        self.assertIn('"auto"', hint)
        self.assertEqual(speaker.choose_voice("system", "k", forced=True), ("system", ""))
        provider, hint = speaker.choose_voice("elevenlabs", "")
        self.assertEqual(provider, "system")
        self.assertIn("no ElevenLabs key", hint)
        self.assertEqual(speaker.choose_voice("elevenlabs", "k"), ("elevenlabs", ""))

    def test_default_is_auto(self):
        self.assertEqual(Config().tts_provider, "auto")

    def test_pasted_key_is_cleaned(self):
        self.assertEqual(speaker.clean_key(' "sk_ab\u200bc12"\n'), "sk_abc12")

    def test_old_config_with_a_key_uses_elevenlabs(self):
        import tempfile
        from voiceos import config as config_mod
        from voiceos.__main__ import configure_voice
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text('[speech]\nprovider = "system"\nelevenlabs_api_key = "sk_123"\n', encoding="utf-8")
            cfg = config_mod.load(path)
        sp = speaker.Speaker()
        with mock.patch.dict("os.environ", {"ELEVENLABS_API_KEY": ""}):
            configure_voice(sp, cfg)
        self.assertTrue(sp.uses_elevenlabs)
        self.assertEqual(sp.eleven_key, "sk_123")

    def test_key_under_the_wrong_section_is_found(self):
        import tempfile
        from voiceos import config as config_mod
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text('[sites]\nx = "https://x.org"\nelevenlabs_api_key = "sk_9"\n', encoding="utf-8")
            self.assertEqual(config_mod.load(path).elevenlabs_api_key, "sk_9")

    def test_elevenlabs_error_message_is_shown(self):
        self.assertEqual(speaker.eleven_error('{"detail": {"status": "quota_exceeded", "message": "No credits"}}'),
                         ("quota_exceeded", "No credits"))
        self.assertEqual(speaker.eleven_error("Bad gateway"), ("", "Bad gateway"))

    def test_reload_config_switches_the_voice(self):
        a = offline_assistant()
        got = []
        a.on_reload = got.append
        a.cfg.path = Path(__file__)  # any existing file; load is mocked
        with mock.patch("voiceos.config.load", return_value=Config()):
            quiet(a.handle_text, "reload config")
        self.assertEqual(len(got), 1)


class Utf8PipeTests(unittest.TestCase):
    def test_text_pipes_without_an_encoding_dont_crash(self):
        import subprocess
        import sys
        from voiceos import winsupport
        original = subprocess.Popen.__init__
        try:
            winsupport.utf8_text_pipes()
            winsupport.utf8_text_pipes()  # twice is harmless
            code = "import sys; sys.stdout.buffer.write(bytes([0x81, 0x41])); sys.stderr.buffer.write(bytes([0x81]))"
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
            self.assertEqual((r.stdout, r.stderr), ("\ufffdA", "\ufffd"))
            r = subprocess.run([sys.executable, "-c", "print('x')"], capture_output=True, text=True,
                               encoding="latin-1")
            self.assertEqual(r.stdout.strip(), "x")  # an explicit encoding is kept
        finally:
            subprocess.Popen.__init__ = original


class EndOfSpeechTests(unittest.TestCase):
    def test_unfinished_sentences(self):
        from voiceos.engine import sounds_unfinished
        for t in ("open the", "Jarvis, set a timer for", "what is the weather in,", "and um…"):
            self.assertTrue(sounds_unfinished(t), t)
        for t in ("open Safari.", "what is 2 plus 2", "Jarvis", ""):
            self.assertFalse(sounds_unfinished(t), t)

    def test_waits_for_the_rest_of_a_sentence(self):
        from voiceos.engine import Engine
        recs = iter([b"aa", b"bb"])
        heard = []

        def transcribe(pcm):
            heard.append(pcm)
            return "Jarvis open the" if pcm == b"aa" else "Jarvis open the calculator"
        listener = mock.Mock(record_phrase=lambda timeout_s=None, abort=None: next(recs, None))
        e = Engine(offline_assistant(), listener, mock.Mock(transcribe=transcribe), mock.Mock(), sounds=False)
        self.assertEqual(quiet(e._hear, need_wake=True), "Jarvis open the calculator")
        self.assertTrue(heard[-1].startswith(b"aa") and heard[-1].endswith(b"bb"))

    def test_background_talk_is_not_extended(self):
        from voiceos.engine import Engine
        listener = mock.Mock(record_phrase=mock.Mock(side_effect=[b"aa", b"bb"]))
        stt = mock.Mock(transcribe=lambda pcm: "and then the")
        e = Engine(offline_assistant(), listener, stt, mock.Mock(), sounds=False)
        quiet(e._hear, need_wake=True)
        self.assertEqual(listener.record_phrase.call_count, 1)

    def test_pause_setting(self):
        import tempfile
        from voiceos import config as config_mod
        self.assertGreaterEqual(Config().end_of_speech_seconds, 1.0)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text("end_of_speech_seconds = 1.6\n", encoding="utf-8")
            self.assertEqual(config_mod.load(path).end_of_speech_seconds, 1.6)


if __name__ == "__main__":
    unittest.main()
