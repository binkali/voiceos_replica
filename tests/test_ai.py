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

    def __init__(self, replies, reasoning=None):
        self.replies, self.reasoning, self.sent = list(replies), reasoning, []

    def chat(self, messages, json_mode=True):
        self.sent.append(messages)
        msg = {"content": self.replies.pop(0)}
        if self.reasoning:
            msg["reasoning_details"] = self.reasoning
        return msg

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
        dead = "http://127.0.0.1:9"  # nothing listens here: "Ollama not running"
        env = {k: v for k, v in __import__("os").environ.items()
               if k not in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")}
        with mock.patch.dict("os.environ", env, clear=True), mock.patch.object(keys, "_keyring", lambda: None):
            self.assertIsNone(Assistant(Config(ai_ollama_url=dead, ai_api_key="")).ai)
            a = Assistant(Config(ai_ollama_url=dead, ai_api_key="sk-test"))
            self.assertEqual(a.ai.backend.name, "openrouter")  # falls back to OpenRouter
            self.assertIsNone(Assistant(Config(ai_api_key="sk-test", ai_enabled=False)).ai)
            # Gemini chosen but no key yet: another backend is used, and the banner says how to add one
            a = Assistant(Config(ai_provider="gemini", ai_ollama_url=dead, ai_api_key="sk-test"))
            self.assertEqual(a.ai.backend.name, "openrouter")
            self.assertIn("no API key yet", a.ai_note())
            # ...and once a key is there, Gemini is used
            a = Assistant(Config(ai_provider="gemini", ai_ollama_url=dead, ai_gemini_key="g-key"))
            self.assertEqual(a.ai.backend.name, "gemini")
            self.assertEqual(a.ai_note(), "")
            with mock.patch.dict("os.environ", {"GEMINI_API_KEY": "from-env"}):
                a = Assistant(Config(ai_provider="gemini", ai_ollama_url=dead))
                self.assertEqual(a.ai.backend.api_key, "from-env")
            self.assertEqual(a.switch_ai("off"), "off")


class ParseReplyTests(unittest.TestCase):
    P = staticmethod(ai_mod.AIClient._parse_reply)

    def test_formats(self):
        R = lambda say, actions, search="": {"say": say, "actions": actions, "search": search}
        self.assertEqual(self.P('{"say": "Hi", "actions": ["open Mail"]}'), R("Hi", ["open Mail"]))
        self.assertEqual(self.P('Sure! {"say": "Hi", "actions": "open Mail"} ok'), R("Hi", ["open Mail"]))
        self.assertEqual(self.P('{"say": "", "actions": [], "search": "euro to dollar"}'), R("", [], "euro to dollar"))
        self.assertEqual(self.P("**The moon** is far."), R("The moon is far.", []))
        self.assertEqual(self.P(None), R("", []))

    def test_history_keeps_reasoning_and_is_trimmed(self):
        c = ai_mod.AIClient(ScriptedBackend(['{"say": "ok", "actions": []}'] * 5, reasoning=[{"r": 1}]),
                            history_turns=2)
        for i in range(5):
            c.plan(f"q{i}", [], [])
        self.assertEqual(len(c.history), 4)
        self.assertEqual(c.history[-2]["content"], "q4")
        self.assertEqual(c.history[-1]["reasoning_details"], [{"r": 1}])


if __name__ == "__main__":
    unittest.main()


class WebSearchFlowTests(unittest.TestCase):
    def test_search_then_answer(self):
        backend = ScriptedBackend(['{"say": "", "actions": [], "search": "spain world cup final score"}',
                                   '{"say": "Spain beat Argentina one nil."}'])
        searched = []
        c = ai_mod.AIClient(backend, search_fn=lambda q: searched.append(q) or "1. Final: Spain 1-0 Argentina")
        reply = c.plan("I wonder how the world cup final went", [], [])  # not a question: planned first
        self.assertEqual(searched, ["spain world cup final score"])
        self.assertEqual(reply["say"], "Spain beat Argentina one nil.")
        self.assertIn("Spain 1-0 Argentina", backend.sent[1][-1]["content"])  # results were passed back
        self.assertEqual(len(backend.sent[1]), 1)  # answered in a short, separate request
        self.assertEqual(len(c.history), 2)  # one user/assistant turn, not the search plumbing

    def test_time_sensitive_answer_from_memory_is_checked(self):
        backend = ScriptedBackend(['{"say": "Manchester City.", "actions": [], "search": ""}',
                                   '{"say": "Real Madrid won it."}'])
        searched = []
        c = ai_mod.AIClient(backend, search_fn=lambda q: searched.append(q) or "1. Real Madrid won 2-0")
        text = "tell the 2024 champions league final winner"
        self.assertEqual(c.plan(text, [], [])["say"], "Real Madrid won it.")
        self.assertEqual(searched, [text])

    def test_fact_question_skips_the_planning_request(self):
        backend = ScriptedBackend(['{"say": "Real Madrid won it."}'])
        searched = []
        c = ai_mod.AIClient(backend, search_fn=lambda q: searched.append(q) or "1. Real Madrid won 2-0")
        self.assertEqual(c.plan("who won the 2024 champions league final", [], [])["say"], "Real Madrid won it.")
        self.assertEqual(searched, ["who won the 2024 champions league final"])
        self.assertEqual(len(backend.sent), 1)  # straight to the short answer request

    def test_search_starts_while_the_model_plans(self):
        import threading
        started = threading.Event()

        class Planner(ScriptedBackend):
            def chat(self, messages, json_mode=True):
                if len(self.sent) == 0:
                    self.test.assertTrue(started.wait(2), "search didn't start during planning")
                return super().chat(messages, json_mode)

        backend = Planner(['{"say": "", "actions": [], "search": "price of gold"}', '{"say": "About 2000."}'])
        backend.test = self
        c = ai_mod.AIClient(backend, search_fn=lambda q: started.set() or "1. Gold: 2000")
        self.assertEqual(c.plan("gold price check", [], [])["say"], "About 2000.")

    def test_general_knowledge_not_searched(self):
        backend = ScriptedBackend(['{"say": "Eight.", "actions": [], "search": ""}'])
        c = ai_mod.AIClient(backend, search_fn=lambda q: self.fail("searched"))
        self.assertEqual(c.plan("how many legs does a spider have", [], [])["say"], "Eight.")

    def test_search_disabled(self):
        backend = ScriptedBackend(['{"say": "I am not sure.", "actions": [], "search": "x"}'])
        c = ai_mod.AIClient(backend, web_search=False, search_fn=lambda q: self.fail("searched"))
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
