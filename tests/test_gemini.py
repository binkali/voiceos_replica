import base64
import io
import json
import unittest
import urllib.error
from unittest import mock

from voiceos import ai as ai_mod


def gemini_reply(text="", calls=()):
    parts = ([{"text": text}] if text else []) + [{"functionCall": {"name": n, "args": a}} for n, a in calls]
    return {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}]}


def http_error(code, message=""):
    body = json.dumps({"error": {"message": message}}).encode()
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(body))


class GeminiRequestTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.replies = []

        def fake_post(url, body, headers, timeout):
            self.sent.append({"url": url, "body": json.loads(json.dumps(body)), "headers": headers})
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        patcher = mock.patch.object(ai_mod, "_post", side_effect=fake_post)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_messages_become_gemini_contents(self):
        b = ai_mod.GeminiBackend("key-123", "gemini-2.5-flash", function_calling=False)
        self.replies = [gemini_reply('{"say": "Hi", "actions": []}')]
        msg = b.chat([{"role": "system", "content": "Be brief."},
                      {"role": "user", "content": "hello"},
                      {"role": "assistant", "content": "hi", "reasoning_details": [1]},
                      {"role": "user", "content": "again"}])
        self.assertEqual(msg["content"], '{"say": "Hi", "actions": []}')
        req = self.sent[0]
        self.assertTrue(req["url"].endswith("models/gemini-2.5-flash:generateContent"))
        self.assertNotIn("key-123", req["url"])                       # key goes in a header, not the URL
        self.assertEqual(req["headers"], {"x-goog-api-key": "key-123"})
        body = req["body"]
        self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "Be brief.")
        self.assertEqual([c["role"] for c in body["contents"]], ["user", "model", "user"])
        self.assertEqual(body["contents"][1]["parts"], [{"text": "hi"}])
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        self.assertEqual(body["generationConfig"]["thinkingConfig"], {"thinkingBudget": 0})

    def test_errors_are_spoken_sentences(self):
        b = ai_mod.GeminiBackend("k")
        for code, words in ((429, "used up"), (403, "rejected"), (404, "wasn't found")):
            self.replies = [http_error(code)]
            with self.assertRaises(ai_mod.AIError) as ctx:
                b.chat([{"role": "user", "content": "x"}])
            self.assertIn(words, str(ctx.exception))
        self.replies = [OSError("offline")]
        with self.assertRaisesRegex(ai_mod.AIError, "couldn't reach Gemini"):
            b.chat([{"role": "user", "content": "x"}])

    def test_no_key_is_a_clear_message_not_a_crash(self):
        b = ai_mod.GeminiBackend("")
        self.assertFalse(b.available())
        with self.assertRaisesRegex(ai_mod.AIError, "no Gemini API key"):
            b.chat([{"role": "user", "content": "x"}])
        self.assertEqual(self.sent, [])

    def test_rejected_thinking_setting_is_dropped_and_retried(self):
        b = ai_mod.GeminiBackend("k", "gemini-3-flash")
        self.replies = [http_error(400, "thinkingLevel not supported"), gemini_reply("ok")]
        self.assertEqual(b.chat([{"role": "user", "content": "x"}], json_mode=False)["content"], "ok")
        self.assertIn("thinkingConfig", self.sent[0]["body"]["generationConfig"])
        self.assertNotIn("thinkingConfig", self.sent[1]["body"]["generationConfig"])

    def test_bad_key_keeps_the_thinking_setting(self):
        b = ai_mod.GeminiBackend("k", "gemini-2.5-flash")
        self.replies = [http_error(400, "API key not valid. Please pass a valid API key.")]
        with self.assertRaisesRegex(ai_mod.AIError, "key was rejected"):
            b.chat([{"role": "user", "content": "x"}])
        self.assertEqual(len(self.sent), 1)  # no pointless retry
        self.assertTrue(b._thinking_config_ok)

    def test_blocked_answer(self):
        b = ai_mod.GeminiBackend("k")
        self.replies = [{"candidates": [{"finishReason": "SAFETY"}]}]
        with self.assertRaisesRegex(ai_mod.AIError, "wouldn't answer"):
            b.chat([{"role": "user", "content": "x"}])

    def test_questions_use_google_search_grounding_in_one_request(self):
        b = ai_mod.GeminiBackend("k")
        self.replies = [gemini_reply("Spain won the final [1].")]
        c = ai_mod.AIClient(b, search_fn=lambda q: self.fail("ddgs must not be used with Gemini"))
        reply = c.plan("who won the world cup final", ["Safari"], [])
        self.assertEqual(reply["say"], "Spain won the final.")  # citation marker removed
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["body"]["tools"], [{"google_search": {}}])
        self.assertNotIn("responseMimeType", self.sent[0]["body"]["generationConfig"])

    def test_follow_up_questions_carry_the_conversation(self):
        b = ai_mod.GeminiBackend("k")
        self.replies = [gemini_reply("Argentina won."), gemini_reply("France came second.")]
        c = ai_mod.AIClient(b)
        c.plan("who won the 2022 world cup", [], [])
        self.assertEqual(c.plan("and who came second", [], [])["say"], "France came second.")
        texts = [p["text"] for turn in self.sent[1]["body"]["contents"] for p in turn["parts"]]
        self.assertEqual(texts, ["who won the 2022 world cup", "Argentina won.", "and who came second"])

    def test_general_questions_also_go_straight_to_grounded_answer(self):
        b = ai_mod.GeminiBackend("k")
        self.replies = [gemini_reply("Eight.")]
        c = ai_mod.AIClient(b)
        self.assertEqual(c.plan("how many legs does a spider have", [], [])["say"], "Eight.")
        self.assertEqual(len(self.sent), 1)

    def test_function_calls_become_plain_commands(self):
        b = ai_mod.GeminiBackend("k")
        self.replies = [gemini_reply("Opening Mail and searching flights.", [
            ("open_app", {"name": "Mail"}),
            ("web_search", {"query": "flights to Rome"}),
            ("volume", {"action": "set", "level": 30}),
            ("close_app", {"name": "Xcode", "force": True}),
            ("media", {"action": "next"})])]
        c = ai_mod.AIClient(b)
        reply = c.plan("open my email and look for flights to rome", ["Mail"], [])
        self.assertEqual(reply["actions"], ["open Mail", "search for flights to Rome on google",
                                            "set volume to 30", "force quit Xcode", "next song"])
        body = self.sent[0]["body"]
        names = [f["name"] for f in body["tools"][0]["functionDeclarations"]]
        self.assertIn("open_app", names)
        self.assertNotIn("responseMimeType", body["generationConfig"])  # not allowed with function calling
        self.assertNotIn('"say"', c.history[-1]["content"])  # history in plain words, not JSON

    def test_lookup_call_answers_from_grounded_search(self):
        b = ai_mod.GeminiBackend("k")
        self.replies = [gemini_reply("", [("lookup", {"query": "bitcoin price"})]),
                        gemini_reply("Bitcoin is at 90,000 dollars.")]
        c = ai_mod.AIClient(b)
        reply = c.plan("tell bitcoin price", [], [])
        self.assertEqual(reply["say"], "Bitcoin is at 90,000 dollars.")
        self.assertEqual(self.sent[1]["body"]["tools"], [{"google_search": {}}])

    def test_audio_is_attached(self):
        b = ai_mod.GeminiBackend("k")
        self.replies = [gemini_reply("", [("open_app", {"name": "Safari"})])]
        c = ai_mod.AIClient(b)
        wav = ai_mod.pcm_to_wav(b"\0\0" * 1600)
        c.plan("open safaree", ["Safari"], [], audio=wav)
        parts = self.sent[0]["body"]["contents"][-1]["parts"]
        self.assertIn("trust the recording", parts[0]["text"])
        self.assertEqual(parts[1]["inline_data"]["mime_type"], "audio/wav")
        self.assertEqual(base64.b64decode(parts[1]["inline_data"]["data"])[:4], b"RIFF")

    def test_describe_sends_the_screenshot(self):
        b = ai_mod.GeminiBackend("k")
        self.replies = [gemini_reply("That's a red **Buy** button.")]
        c = ai_mod.AIClient(b)
        self.assertEqual(c.describe("what is this", "- Button: 'Buy'", image_png=b"\x89PNG..."),
                         "That's a red Buy button.")
        parts = self.sent[0]["body"]["contents"][0]["parts"]
        self.assertIn("screenshot", parts[0]["text"])
        self.assertEqual(parts[1]["inline_data"]["mime_type"], "image/png")


class GeminiStreamingTests(unittest.TestCase):
    def test_sentences_are_spoken_as_they_arrive(self):
        events = [gemini_reply("Spain won the World"), gemini_reply(" Cup final in 2023 [1]. They beat"),
                  gemini_reply(" England one nil.")]
        heard = []
        with mock.patch.object(ai_mod.net, "stream_sse", return_value=iter(events)) as stream:
            c = ai_mod.AIClient(ai_mod.GeminiBackend("k"))
            reply = c.plan("who won the women's world cup", [], [], on_sentence=heard.append)
        self.assertEqual(heard, ["Spain won the World Cup final in 2023.", "They beat England one nil."])
        self.assertTrue(reply["spoken"])
        self.assertEqual(reply["say"], "Spain won the World Cup final in 2023. They beat England one nil.")
        self.assertIn("streamGenerateContent?alt=sse", stream.call_args[0][0])


class HelperTests(unittest.TestCase):
    def test_sentence_splitter(self):
        chunks = ["Dr. Smith is here. The U.S. ", "team won. Done"]
        self.assertEqual(list(ai_mod.sentences(iter(chunks))),
                         ["Dr. Smith is here.", "The U.S. team won.", "Done"])

    def test_is_lookup_question(self):
        self.assertTrue(ai_mod.is_lookup_question("who won the game yesterday", grounded=False))
        self.assertFalse(ai_mod.is_lookup_question("how many legs does a spider have", grounded=False))
        self.assertTrue(ai_mod.is_lookup_question("how many legs does a spider have", grounded=True))
        self.assertFalse(ai_mod.is_lookup_question("can you open the latest news site", grounded=True))
        self.assertFalse(ai_mod.is_lookup_question("open my email", grounded=True))
        self.assertFalse(ai_mod.is_lookup_question("which apps are running", grounded=True))
        self.assertFalse(ai_mod.is_lookup_question("who are you", grounded=True))

    def test_backend_order(self):
        dead = "http://127.0.0.1:9"
        b = ai_mod.make_backend("gemini", ollama_url=dead, gemini_key="k")
        self.assertEqual(b.name, "gemini")
        b = ai_mod.make_backend("ollama", ollama_url=dead, gemini_key="k")
        self.assertEqual(b.name, "gemini")  # Ollama isn't running: Gemini takes over
        self.assertIsNone(ai_mod.make_backend("gemini", ollama_url=dead))


if __name__ == "__main__":
    unittest.main()
