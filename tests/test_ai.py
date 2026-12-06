import contextlib
import io
import unittest

from voiceos import ai as ai_mod
from voiceos.assistant import Assistant
from voiceos.config import Config


class FakeAI:
    def __init__(self, plan=None, error=None):
        self.plan_result, self.error, self.calls = plan, error, []

    def plan(self, text, apps, running, custom):
        self.calls.append(text)
        if self.error:
            raise ai_mod.AIError(self.error)
        return self.plan_result


class ScriptedBackend:
    """Returns the given replies in order and records what it was sent."""
    name, model = "fake", "fake"

    def __init__(self, replies):
        self.replies, self.sent = list(replies), []

    def chat(self, messages, json_mode=True):
        self.sent.append(messages)
        return {"content": self.replies.pop(0)}

    def available(self):
        return True

    def warm_up(self):
        pass


def assistant_with(fake):
    a = Assistant(Config(ai_enabled=False), dry_run=True)
    a.ai = fake
    a.on_ai_start = lambda: None
    return a


def quiet(fn, *args, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = fn(*args, **kw)
    return result, out.getvalue()


class AIFallbackTests(unittest.TestCase):
    def test_known_commands_skip_ai(self):
        fake = FakeAI({"say": "x", "actions": []})
        a = assistant_with(fake)
        quiet(a.handle_text, "what time is it")
        quiet(a.handle_text, "go to github.com")
        self.assertEqual(fake.calls, [])

    def test_unknown_goes_to_ai_and_runs_actions(self):
        fake = FakeAI({"say": "Opening your mail and searching flights.",
                       "actions": ["go to mail.google.com", "search for flights to Rome on google"]})
        a = assistant_with(fake)
        reply, out = quiet(a.handle_text, "open my email and look for flights to rome")
        self.assertEqual(fake.calls, ["open my email and look for flights to rome"])
        self.assertEqual(reply, "Opening your mail and searching flights.")
        self.assertIn("https://mail.google.com", out)
        self.assertIn("q=flights+to+rome", out.lower())

    def test_not_addressed_never_uses_ai(self):
        fake = FakeAI({"say": "x", "actions": []})
        a = assistant_with(fake)
        self.assertIsNone(a.handle_text("the weather is nice", addressed=False))
        self.assertEqual(fake.calls, [])

    def test_blocked_actions_are_skipped(self):
        fake = FakeAI({"say": "Done.", "actions": ["goodbye", "reload config", "do a backflip"]})
        a = assistant_with(fake)
        reply, out = quiet(a.handle_text, "please do something weird")
        self.assertTrue(a.running)  # "goodbye" from the AI must not stop the assistant
        self.assertEqual(reply, "Done.")
        self.assertEqual(out.count("can't run"), 3)

    def test_errors_are_spoken(self):
        a = assistant_with(FakeAI(error="my free AI requests for today are used up"))
        reply, _ = quiet(a.handle_text, "tell me a joke")
        self.assertEqual(reply, "Sorry, my free AI requests for today are used up.")

    def test_backend_selection(self):
        from unittest import mock
        from voiceos import keys
        env = {k: v for k, v in __import__("os").environ.items() if k not in ("GEMINI_API_KEY", "GOOGLE_API_KEY")}
        with mock.patch.dict("os.environ", env, clear=True), mock.patch.object(keys, "_keyring", lambda: None):
            # no key yet: no AI, and the banner says how to add one
            a = Assistant(Config())
            self.assertIsNone(a.ai)
            self.assertIn("no API key yet", a.ai_note())
            # a key in the config: Gemini
            a = Assistant(Config(ai_gemini_key="g-key"))
            self.assertEqual(a.ai.backend.name, "gemini")
            self.assertEqual(a.ai_note(), "")
            self.assertIsNone(Assistant(Config(ai_gemini_key="g-key", ai_enabled=False)).ai)
            with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "from-env"}):
                self.assertEqual(Assistant(Config()).ai.backend.api_key, "from-env")
            self.assertEqual(a.switch_ai(False), "off")


class ParseReplyTests(unittest.TestCase):
    P = staticmethod(ai_mod.AIClient._parse_reply)

    def test_formats(self):
        R = lambda say, actions, search="": {"say": say, "actions": actions, "search": search}
        self.assertEqual(self.P('{"say": "Hi", "actions": ["open Mail"]}'), R("Hi", ["open Mail"]))
        self.assertEqual(self.P('Sure! {"say": "Hi", "actions": "open Mail"} ok'), R("Hi", ["open Mail"]))
        self.assertEqual(self.P('{"say": "", "actions": [], "search": "euro to dollar"}'), R("", [], "euro to dollar"))
        self.assertEqual(self.P("**The moon** is far."), R("The moon is far.", []))
        self.assertEqual(self.P(None), R("", []))

    def test_history_is_trimmed(self):
        c = ai_mod.AIClient(ScriptedBackend(['{"say": "ok", "actions": []}'] * 5), history_turns=2)
        for i in range(5):
            c.plan(f"q{i}", [], [])
        self.assertEqual(len(c.history), 4)
        self.assertEqual(c.history[-2]["content"], "q4")


if __name__ == "__main__":
    unittest.main()


class WebSearchFlowTests(unittest.TestCase):
    def test_general_knowledge_not_searched(self):
        backend = ScriptedBackend(['{"say": "Eight.", "actions": [], "search": ""}'])
        c = ai_mod.AIClient(backend)
        self.assertEqual(c.plan("how many legs does a spider have", [], [])["say"], "Eight.")

    def test_search_disabled(self):
        backend = ScriptedBackend(['{"say": "I am not sure.", "actions": [], "search": "x"}'])
        c = ai_mod.AIClient(backend, web_search=False)
        self.assertEqual(c.plan("q", [], [])["say"], "I am not sure.")
        self.assertIn('Always leave "search" empty', backend.sent[0][0]["content"])

    def test_repeated_question_is_cached(self):
        fake = FakeAI({"say": "About 384,000 km.", "actions": []})
        a = assistant_with(fake)
        self.assertEqual(quiet(a.handle_text, "how far is the moon")[0], "About 384,000 km.")
        self.assertEqual(quiet(a.handle_text, "How far is the moon?")[0], "About 384,000 km.")
        self.assertEqual(len(fake.calls), 1)


class RoutingTests(unittest.TestCase):
    def test_missing_app_and_compound_go_to_ai(self):
        fake = FakeAI({"say": "ok", "actions": []})
        a = assistant_with(fake)
        from unittest import mock
        from voiceos.actions import apps
        installed = lambda name: "Calculator" if "calc" in name.lower() else None  # same on every computer
        with mock.patch.object(apps, "find_installed", installed):
            quiet(a.handle_text, "open blorbzap")                       # no such app
            quiet(a.handle_text, "open blorbzap and search for cats")   # a part isn't understood
            quiet(a.handle_text, "open calculator")                     # normal: no AI
        self.assertEqual(fake.calls, ["open blorbzap", "open blorbzap and search for cats"])

    def test_plain_compound_runs_without_ai(self):
        fake = FakeAI({"say": "x", "actions": []})
        a = assistant_with(fake)
        reply, out = quiet(a.handle_text, "open youtube and play some lofi music, then turn the volume down")
        self.assertEqual(fake.calls, [])
        self.assertIn("search_query=lofi+music", out)
        self.assertIn("Searching YouTube for lofi music.", reply)
        self.assertIn("volume down", reply)
