"""AI fallback: understands free-form requests and answers questions.

Used only when the built-in parser doesn't understand a sentence. The model
turns the request into a spoken reply plus a list of plain commands that the
normal parser already knows ("open Mail", "search for X on google"), so the AI
can never do anything the assistant couldn't do by voice anyway.

The AI is Google Gemini, used with an API key (aistudio.google.com/apikey).
Without a key there is no AI; the built-in commands and quick answers still work.

Questions go straight to one grounded request (Gemini searches Google itself),
streamed so the first sentence is spoken while the rest is still generated.
Commands come back as function calls. Gemini also hears the recording and, for
"what is this", sees a screenshot.
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import platform
import re
import threading
import urllib.error
import wave
from typing import Callable, Iterator

from . import keys, net

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models/"
GEMINI_MODEL = "auto"   # "auto": the newest stable Flash model this API key may use

_INTRO = """\
You are the brain of a desktop voice assistant called {name} on {os_name}. The \
user spoke a request that the simple command parser did not understand (speech \
recognition may have misheard words: guess what they meant)."""

_JSON_FORMAT = """\
 Reply with ONLY a JSON object:

{{"say": "<what to say out loud>", "actions": ["<command>", ...], "search": "<web query or empty>"}}

"actions" is a list of plain commands, executed in order. Use ONLY these forms:
  open <app name>                       (use exact names from INSTALLED APPS)
  close <app name> / force quit <app name>
  go to <domain or URL>                 (e.g. "go to mail.google.com")
  search for <query> on <google|youtube|wikipedia|amazon|bing|duckduckgo|github|maps>
  volume up / volume down / mute / unmute / set volume to <0-100>
  brightness up / brightness down / set brightness to <0-100>
  play / pause / next song / previous song
  take a screenshot / lock the screen / put the computer to sleep
{custom}"""

_TOOLS_FORMAT = """\
 Do things by calling the provided functions (several calls run in order). Put \
what to say out loud in your text reply.
{custom}"""

_RULES = """\
Rules:
- What you say is spoken by a text-to-speech voice: 1 to 3 short sentences, plain text, \
no markdown, no lists, no URLs read out.
- For questions just answer, without actions.
- {search_rule}
- Never ask the user a follow-up question. Pick the most likely meaning and act on it \
("my email" = the installed mail app, otherwise go to mail.google.com).
- If the request has several parts, do one action per part, in order.
- If an app isn't installed, use its website instead.
- To play a specific song, artist, genre or video search for it on youtube. \
"play"/"pause" only resume or pause what is already playing.
- Only lock, sleep or force quit when the user clearly asked for exactly that.
- If the request is impossible with these commands, say so briefly; don't invent commands.
"""

_JSON_TAIL = """\
- If the speech seems garbled or not meant for you: {{"say": "", "actions": [], "search": ""}}.

Examples:
  "open my email and look for flights to Rome" -> {{"say": "Opening Mail and searching for flights to Rome.", \
"actions": ["open Mail", "search for flights to Rome on google"], "search": ""}}
  "I want to listen to some jazz" -> {{"say": "Here's some jazz on YouTube.", \
"actions": ["search for jazz music on youtube"], "search": ""}}
  "how many legs does a spider have" -> {{"say": "A spider has eight legs.", "actions": [], "search": ""}}
"""

_TOOLS_TAIL = """\
- If the speech seems garbled or not meant for you, reply with an empty text and no calls.
"""

_CONTEXT = """
Now: {now}
INSTALLED APPS: {apps}
RUNNING APPS: {running}{facts}"""

SYSTEM_PROMPT = _INTRO + _JSON_FORMAT + _RULES + _JSON_TAIL + _CONTEXT
TOOLS_PROMPT = _INTRO + _TOOLS_FORMAT + _RULES + _TOOLS_TAIL + _CONTEXT

SEARCH_RULE_ON = ('Questions about specific facts (events, results, winners, dates, people, '
                  'prices, statistics, news, anything that may have changed) MUST be searched: '
                  'leave "say" and "actions" empty and put a short web query in "search". You '
                  'will get the results back. Only answer from memory for general knowledge '
                  '(definitions, maths, how things work, jokes).')
SEARCH_RULE_TOOLS = ('Questions about specific facts (events, results, winners, dates, people, prices, '
                     'statistics, news, anything that may have changed) MUST be looked up: call '
                     'lookup(query) and say nothing yet. Only answer from memory for general '
                     'knowledge (definitions, maths, how things work, jokes).')
SEARCH_RULE_OFF = 'Always leave "search" empty.'
SEARCH_RULE_TOOLS_OFF = 'Answer from what you know; you cannot search the web.'

GROUNDED_SYSTEM = """\
You are {name}, a desktop voice assistant. Now: {now}.{facts}
Answer the user's question in 1 to 2 short spoken sentences of plain text: no \
markdown, no lists, no URLs, no source names or citations. Search the web whenever \
the answer may have changed or you are not certain. Answer exactly what was asked \
(mind the year or name in the question). Never ask a follow-up question."""

DESCRIBE_PROMPT = """\
You are a desktop voice assistant called {name}. The user asked: "{question}"
They are pointing at something on their screen with the mouse. This is what the \
page's source code and the screen's accessibility info say about it:

{context}
{image_note}
Answer in 1 to 3 short spoken sentences, plain text, no markdown. Use only the \
facts above{image_facts}; be concrete (name the element, its text, font, link target or the \
website, whatever the question asks). Don't read out URLs or CSS syntax."""

AUDIO_NOTE = ("\n(The recording of what the user said is attached. Speech recognition "
              "transcribed it as: \"{text}\". If the recording says something different, "
              "trust the recording. Ignore the wake word at its start.)")


class AIError(Exception):
    pass


# Questions whose answers change or are easy to get wrong from memory: always search them.
_NEEDS_LOOKUP = re.compile(
    r"\b(?:current(?:ly)?|latest|recent(?:ly)?|today|tonight|yesterday|tomorrow|this (?:week|month|year)|"
    r"last (?:week|month|year|night)|right now|price|cost|costs|population|won|win|wins|winner|score|result|"
    r"ceo|president|chancellor|prime minister|released?|died|born|elected|(?:19|20)\d\d)\b", re.I)

# A sentence that asks something (rather than asking to do something).
_QUESTION = re.compile(
    r"^(?:(?:hey|so|and|ok(?:ay)?|um+|uh+)\s+)*(?:who|whom|whose|what|what's|whats|when|where|which|why|how|"
    r"is|are|was|were|did|does|do|has|have|had|can|could|will|would|should|tell me|"
    r"do you know|i (?:want|need) to know)\b", re.I)
# Words that mean the user wants an action, not an answer: these go through the planner.
_ACTION_WORDS = re.compile(
    r"\b(?:open|launch|start|close|quit|go to|visit|play|pause|turn|set|mute|unmute|take|lock|"
    r"put|show me|navigate|bring up|search for|look up|find me|type(?! of)|remind|timer)\b", re.I)


# Questions about this computer or the assistant itself: only the planner has that context.
_LOCAL_TOPIC = re.compile(
    r"\b(?:apps?|applications?|programs?|running|installed|computer|mac|macbook|pc|laptop|screen|window|"
    r"volume|brightness|battery|playing|song|track|you|your|yourself|custom commands?)\b", re.I)


def is_lookup_question(text: str, grounded: bool) -> bool:
    """Should this go straight to a web-backed answer, skipping the planning request?

    With Gemini's grounding every question qualifies (Gemini decides whether to
    search). Without it, only questions that are clearly about changing facts do."""
    t = text.strip()
    if not _QUESTION.match(t) or _ACTION_WORDS.search(t) or _LOCAL_TOPIC.search(t):
        return False
    return grounded or bool(_NEEDS_LOOKUP.search(t))


# ============================================================================
# Helpers
# ============================================================================
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[A-Z0-9\"'(])")
_CITATION = re.compile(r"\s*\[\d+(?:[,\s]+\d+)*\]")


def clean_spoken(text: str) -> str:
    """Strip markdown and citation markers so text reads well out loud."""
    text = _CITATION.sub("", text or "")
    text = re.sub(r"\s*\(ran: [^)]*\)", "", text)  # history notes the model may copy
    text = re.sub(r"[*#`_]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def sentences(chunks: Iterator[str]) -> Iterator[str]:
    """Regroup streamed text chunks into whole sentences as soon as each one is complete."""
    buf = ""
    for chunk in chunks:
        buf += chunk
        while True:
            # the first sentence end that leaves a real sentence ("Dr. " or "U.S. " alone don't count)
            m = next((m for m in _SENTENCE_END.finditer(buf) if m.start() >= 12), None)
            if not m:
                break
            sentence, buf = buf[:m.start()], buf[m.end():]
            if sentence.strip():
                yield sentence.strip()
    if buf.strip():
        yield buf.strip()


def pcm_to_wav(pcm: bytes, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def _post(url: str, body: dict, headers: dict, timeout: float) -> dict:
    return net.post_json(url, body, headers, timeout)


# ============================================================================
# Backends: chat(messages, json_mode) -> assistant message dict
# ============================================================================
# Commands the AI can run, as Gemini function declarations. Each call is turned back
# into a plain command sentence ("open Mail"), so the normal parser stays the gate.
ACTION_TOOLS = [
    {"name": "open_app", "description": "Open an installed app (use exact names from INSTALLED APPS).",
     "parameters": {"type": "OBJECT", "properties": {"name": {"type": "STRING"}}, "required": ["name"]}},
    {"name": "close_app", "description": "Quit an app. force=true only if the user asked to force quit.",
     "parameters": {"type": "OBJECT", "properties": {"name": {"type": "STRING"}, "force": {"type": "BOOLEAN"}},
                    "required": ["name"]}},
    {"name": "go_to", "description": "Open a website in the browser.",
     "parameters": {"type": "OBJECT", "properties": {"url": {"type": "STRING", "description": "domain or URL"}},
                    "required": ["url"]}},
    {"name": "web_search", "description": "Open search results for the user to look at. To play a song, "
                                          "artist, genre or video use site=youtube.",
     "parameters": {"type": "OBJECT", "properties": {
         "query": {"type": "STRING"},
         "site": {"type": "STRING", "enum": ["google", "youtube", "wikipedia", "amazon", "bing", "duckduckgo",
                                             "github", "maps"]}}, "required": ["query"]}},
    {"name": "volume", "description": "Change the sound volume.",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING", "enum": ["up", "down", "mute", "unmute", "set"]},
         "level": {"type": "INTEGER", "description": "0-100, only for action=set"}}, "required": ["action"]}},
    {"name": "brightness", "description": "Change the screen brightness.",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING", "enum": ["up", "down", "set"]},
         "level": {"type": "INTEGER", "description": "0-100, only for action=set"}}, "required": ["action"]}},
    {"name": "media", "description": "Control what is already playing.",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING", "enum": ["play", "pause", "next", "previous"]}}, "required": ["action"]}},
    {"name": "system", "description": "Screenshot, lock the screen or sleep. Lock/sleep only if clearly asked.",
     "parameters": {"type": "OBJECT", "properties": {
         "action": {"type": "STRING", "enum": ["screenshot", "lock", "sleep"]}}, "required": ["action"]}},
    {"name": "custom_command", "description": "Run one of the user's own custom commands by its phrase.",
     "parameters": {"type": "OBJECT", "properties": {"phrase": {"type": "STRING"}}, "required": ["phrase"]}},
    {"name": "lookup", "description": "Look up current facts on the web; you get the answer spoken for you.",
     "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}, "required": ["query"]}},
]


def call_to_command(name: str, args: dict) -> tuple[str, str]:
    """Gemini function call -> ("action", "open Mail") or ("search", "query")."""
    a = {k: v for k, v in (args or {}).items() if v not in (None, "")}
    level = a.get("level")
    if name == "open_app":
        return "action", f"open {a.get('name', '')}"
    if name == "close_app":
        return "action", f"{'force quit' if a.get('force') else 'close'} {a.get('name', '')}"
    if name == "go_to":
        return "action", f"go to {a.get('url', '')}"
    if name == "web_search":
        return "action", f"search for {a.get('query', '')} on {a.get('site', 'google')}"
    if name in ("volume", "brightness"):
        act = a.get("action", "")
        if act == "set" and level is not None:
            return "action", f"set {name} to {int(level)}"
        return "action", {"mute": "mute", "unmute": "unmute"}.get(act, f"{name} {act}")
    if name == "media":
        return "action", {"next": "next song", "previous": "previous song"}.get(a.get("action"), a.get("action", ""))
    if name == "system":
        return "action", {"screenshot": "take a screenshot", "lock": "lock the screen",
                          "sleep": "put the computer to sleep"}.get(a.get("action"), "")
    if name == "custom_command":
        return "action", a.get("phrase", "")
    if name == "lookup":
        return "search", a.get("query", "")
    return "action", ""


# ============================================================================
# Choosing a Gemini model
# ============================================================================
_SKIP_MODEL = re.compile(r"lite|preview|exp|tts|image|live|audio|embed|thinking|learnlm|8b|robotics|computer", re.I)
_model_cache: dict[str, list[str]] = {}
_model_lock = threading.Lock()


def _version(name: str) -> tuple:
    m = re.search(r"gemini-(\d+)(?:\.(\d+))?-flash", name)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


def rank_models(models: list[dict]) -> list[str]:
    """Model names from a ListModels answer, best first: stable numbered Flash models
    (newest version first), then the gemini-flash-latest alias, then any other model
    that can answer."""
    usable = [m["name"].removeprefix("models/") for m in models
              if "generateContent" in (m.get("supportedGenerationMethods") or []) and m.get("name")]
    stable = sorted((n for n in usable if _version(n) > (0, 0) and not _SKIP_MODEL.search(n)),
                    key=lambda n: (_version(n), -len(n)), reverse=True)
    alias = [n for n in usable if n == "gemini-flash-latest"]
    rest = sorted((n for n in usable if "flash" in n and n not in stable and n not in alias
                   and not re.search(r"tts|image|live|audio|embed", n)),
                  key=lambda n: (_version(n), -len(n)), reverse=True)
    return stable + alias + rest


def pick_model(api_key: str, exclude: tuple[str, ...] = ()) -> str:
    """The best Gemini model this key may use (asked from Google once, then remembered)."""
    with _model_lock:
        ranked = _model_cache.get(api_key)
    if ranked is None:
        try:
            data = net.get_json(GEMINI_BASE.rstrip("/") + "?pageSize=1000", {"x-goog-api-key": api_key}, timeout=10)
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403):
                raise AIError("the Gemini key was rejected, check it in your config") from e
            raise AIError(f"Gemini returned an error ({e.code}) when listing models") from e
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise AIError("I couldn't reach Gemini") from e
        ranked = rank_models(data.get("models") or [])
        with _model_lock:
            _model_cache[api_key] = ranked
    for name in ranked:
        if name not in exclude:
            return name
    raise AIError("this Gemini key can't use any model that answers questions")


class GeminiBackend:
    """Google Gemini through the REST API with an API key (aistudio.google.com/apikey).

    model "auto" picks the newest stable Flash model the key may use, on the first
    request. If a fixed model stops answering (Google retires old models), the
    backend switches to the best available one once and says so."""
    name = "gemini"
    supports_audio = True

    def __init__(self, api_key: str = "", model: str = GEMINI_MODEL, thinking: bool = False,
                 function_calling: bool = True, audio_input: bool = True, timeout_s: float = 30):
        self.api_key = (api_key or "").strip()
        self.model = (model or GEMINI_MODEL).strip()
        self.thinking = thinking
        self.function_calling = function_calling
        self.supports_audio = audio_input
        self.timeout_s = timeout_s
        self._thinking_config_ok = True  # cleared if the model rejects the thinking setting
        self.configured_model = self.model  # what the config asked for ("auto" or a name)
        self._switched = False              # already replaced a model that wasn't found

    def available(self) -> bool:
        return bool(self.api_key)

    def warm_up(self) -> None:
        net.warm(GEMINI_BASE)
        try:
            self._ensure_model()  # choose the model now, so the first question doesn't wait for it
        except AIError:
            pass

    def _ensure_model(self) -> None:
        if self.model == "auto" and self.api_key:
            self.model = pick_model(self.api_key)
            print(f"Gemini model: {self.model}")

    def _switch_model(self, body: dict | None) -> bool:
        """The model wasn't found: move to the best available one (once). Returns True if switched."""
        if self._switched:
            return False
        self._switched = True
        try:
            new = pick_model(self.api_key, exclude=(self.model,))
        except AIError:
            return False
        print(f"⚠️  The Gemini model {self.model} isn't available any more; using {new} instead. "
              "Set gemini_model = \"auto\" (or this name) in your config to make it stick.")
        self.model = new
        self._thinking_config_ok = True
        if body is not None:
            gc = body.setdefault("generationConfig", {})
            gc.pop("thinkingConfig", None)
            thinking = self._thinking_config()
            if thinking:
                gc["thinkingConfig"] = thinking
        return True

    # --- request building --------------------------------------------------------
    @staticmethod
    def _contents(messages: list[dict]) -> tuple[str, list[dict]]:
        system, contents = [], []
        for m in messages:
            text = m.get("content") or ""
            if m.get("role") == "system":
                system.append(text)
                continue
            role = "model" if m.get("role") == "assistant" else "user"
            if contents and contents[-1]["role"] == role:  # Gemini wants alternating turns
                contents[-1]["parts"].append({"text": text})
            else:
                contents.append({"role": role, "parts": [{"text": text}]})
        return "\n\n".join(system), contents

    def _config(self, json_mode: bool, max_tokens: int = 500) -> dict:
        cfg: dict = {"temperature": 0.2, "maxOutputTokens": max_tokens}
        if json_mode:
            cfg["responseMimeType"] = "application/json"
        thinking = self._thinking_config()
        if thinking:
            cfg["thinkingConfig"] = thinking
        if self.thinking:
            cfg["maxOutputTokens"] = max_tokens + 4000
        return cfg

    def _thinking_config(self) -> dict | None:
        """Keep thinking short (it is the biggest delay), in the form this model family wants."""
        if not self._thinking_config_ok:
            return None
        if self.model.startswith("gemini-2.5"):
            if not self.thinking and "pro" not in self.model:
                return {"thinkingBudget": 0}
            return None
        if re.match(r"gemini-[3-9]", self.model):
            return {"thinkingLevel": "high" if self.thinking else "low"}
        return None

    def _body(self, messages: list[dict], json_mode: bool, *, tools=None, audio: bytes | None = None,
              image: bytes | None = None, max_tokens: int = 500) -> dict:
        self._ensure_model()
        system, contents = self._contents(messages)
        if not contents:
            contents = [{"role": "user", "parts": [{"text": ""}]}]
        extra = []
        if audio:
            extra.append({"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(audio).decode()}})
        if image:
            extra.append({"inline_data": {"mime_type": "image/png", "data": base64.b64encode(image).decode()}})
        if extra:
            contents[-1]["parts"].extend(extra)
        body = {"contents": contents, "generationConfig": self._config(json_mode, max_tokens)}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = tools
        return body

    def _headers(self) -> dict:
        return {"x-goog-api-key": self.api_key}  # a header, so the key never appears in URLs or logs

    @staticmethod
    def _detail(e: urllib.error.HTTPError) -> str:
        try:
            return json.loads(e.read() or b"{}").get("error", {}).get("message", "")
        except Exception:
            return ""

    def _rejects_thinking(self, e: Exception, detail: str, body: dict) -> bool:
        """Did the model refuse our thinking setting? (Then it is dropped for good.)"""
        return (isinstance(e, urllib.error.HTTPError) and e.code == 400 and "thinking" in detail.lower()
                and "thinkingConfig" in body.get("generationConfig", {}))

    def _error(self, e: Exception, detail: str = "") -> AIError:
        if isinstance(e, urllib.error.HTTPError):
            if e.code == 429:
                return AIError("my Gemini requests are used up for now, try again in a minute")
            if e.code in (401, 403) or "API key" in detail:
                return AIError("the Gemini key was rejected, check it in your config")
            if e.code == 404:
                return AIError(f"the Gemini model {self.model} wasn't found, check gemini_model in your config")
            return AIError(f"Gemini returned an error ({e.code}{': ' + detail[:120] if detail else ''})")
        return AIError("I couldn't reach Gemini")

    def _send(self, body: dict, method: str = "generateContent") -> dict:
        if not self.api_key:
            raise AIError("there's no Gemini API key yet. Add it to your config and say reload config")
        url = f"{GEMINI_BASE}{self.model}:{method}"
        try:
            return _post(url, body, self._headers(), self.timeout_s)
        except urllib.error.HTTPError as e:
            detail = self._detail(e)
            if self._rejects_thinking(e, detail, body):
                # this model doesn't accept the thinking setting: drop it for good and retry
                self._thinking_config_ok = False
                body["generationConfig"].pop("thinkingConfig", None)
                return self._send(body, method)
            if e.code == 404 and self._switch_model(body):
                return self._send(body, method)  # retired model: retry with the best available one
            raise self._error(e, detail) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise self._error(e) from e

    @staticmethod
    def _parts(data: dict) -> list[dict]:
        if data.get("error"):
            raise AIError(f"Gemini returned an error: {data['error'].get('message', '')[:120]}")
        cands = data.get("candidates") or []
        if not cands:
            reason = (data.get("promptFeedback") or {}).get("blockReason")
            raise AIError("Gemini blocked that request" if reason else "Gemini sent an empty answer")
        cand = cands[0]
        parts = (cand.get("content") or {}).get("parts") or []
        if not parts and cand.get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION"):
            raise AIError("Gemini wouldn't answer that")
        return parts

    @staticmethod
    def _text(parts: list[dict]) -> str:
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))

    # --- the backend interface -----------------------------------------------------
    def chat(self, messages: list[dict], json_mode: bool = True, audio: bytes | None = None,
             tools: list | None = None) -> dict:
        body = self._body(messages, json_mode and not tools, audio=audio,
                          tools=[{"functionDeclarations": tools}] if tools else None)
        parts = self._parts(self._send(body))
        message = {"content": self._text(parts)}
        calls = [p["functionCall"] for p in parts if p.get("functionCall")]
        if calls:
            message["function_calls"] = [{"name": c.get("name", ""), "args": c.get("args") or {}} for c in calls]
        return message

    @staticmethod
    def _grounded_messages(system: str, question: str, history: list[dict] | None) -> list[dict]:
        return [{"role": "system", "content": system}, *(history or []), {"role": "user", "content": question}]

    def chat_grounded(self, system: str, question: str, audio: bytes | None = None,
                      history: list[dict] | None = None) -> str:
        """One request: Gemini searches Google itself when needed and answers."""
        body = self._body(self._grounded_messages(system, question, history),
                          False, tools=[{"google_search": {}}], audio=audio, max_tokens=300)
        return clean_spoken(self._text(self._parts(self._send(body))))

    def stream_grounded(self, system: str, question: str, audio: bytes | None = None,
                        history: list[dict] | None = None) -> Iterator[str]:
        """Like chat_grounded, but yields text as it is generated."""
        if not self.api_key:
            raise AIError("there's no Gemini API key yet. Add it to your config and say reload config")
        for attempt in (0, 1, 2):
            body = self._body(self._grounded_messages(system, question, history),
                              False, tools=[{"google_search": {}}], audio=audio, max_tokens=300)
            url = f"{GEMINI_BASE}{self.model}:streamGenerateContent?alt=sse"
            yielded = False
            try:
                for event in net.stream_sse(url, body, self._headers(), self.timeout_s):
                    if event.get("error"):
                        raise AIError(f"Gemini returned an error: {event['error'].get('message', '')[:120]}")
                    cands = event.get("candidates") or []
                    if cands:
                        text = self._text((cands[0].get("content") or {}).get("parts") or [])
                        if text:
                            yielded = True
                            yield text
                return
            except urllib.error.HTTPError as e:
                detail = self._detail(e)
                if self._rejects_thinking(e, detail, body) and not yielded and attempt < 2:
                    self._thinking_config_ok = False  # model rejects the thinking setting: retry without
                    continue
                if e.code == 404 and not yielded and attempt < 2 and self._switch_model(None):
                    continue  # retired model: retry with the best available one
                raise self._error(e, detail) from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise self._error(e) from e

    def chat_vision(self, prompt: str, image_png: bytes) -> str:
        body = self._body([{"role": "user", "content": prompt}], False, image=image_png, max_tokens=300)
        return clean_spoken(self._text(self._parts(self._send(body))))


# ============================================================================
# Client
# ============================================================================
class AIClient:
    def __init__(self, backend, history_turns: int = 6, web_search: bool = True,
                 name: str = "Jarvis", facts_fn: Callable[[], list[str]] | None = None):
        self.backend = backend
        self.history_turns = history_turns
        self.web_search = web_search
        self.name = name
        self.facts_fn = facts_fn or (lambda: [])  # things the user asked to be remembered
        self.history: list[dict] = []  # past user/assistant messages, for follow-ups
        self.on_search = lambda query: None  # UI hook

    # --- capabilities ------------------------------------------------------------------
    @property
    def grounded(self) -> bool:
        return self.web_search and hasattr(self.backend, "chat_grounded")

    @property
    def can_search(self) -> bool:
        return self.grounded

    @property
    def uses_tools(self) -> bool:
        return bool(getattr(self.backend, "function_calling", False))

    @property
    def hears_audio(self) -> bool:
        return bool(getattr(self.backend, "supports_audio", False))

    # --- prompts ----------------------------------------------------------------------
    @staticmethod
    def _parse_reply(content: str | None) -> dict:
        text = (content or "").strip()
        m = re.search(r"\{.*\}", text, re.S)  # tolerate stray text around the JSON
        try:
            data = json.loads(m.group(0) if m else text)
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, AttributeError):
            # Not JSON: treat the whole thing as a spoken answer.
            return {"say": re.sub(r"[*#`_]", "", text)[:400], "actions": [], "search": ""}
        actions = data.get("actions") or []
        if isinstance(actions, str):
            actions = [actions]
        return {"say": str(data.get("say") or "").strip(),
                "actions": [str(a).strip() for a in actions if str(a).strip()][:8],
                "search": str(data.get("search") or "").strip()}

    def _facts_text(self) -> str:
        facts = [f for f in (self.facts_fn() or []) if f]
        return ("\nTHINGS THE USER TOLD YOU TO REMEMBER: " + "; ".join(facts)) if facts else ""

    def _system(self, apps, running, custom_phrases, tools: bool = False) -> str:
        os_name = {"Darwin": "macOS", "Windows": "Windows"}.get(platform.system(), platform.system())
        custom = ""
        if custom_phrases:
            if tools:
                custom = "The user's own custom commands (run with custom_command): " + "; ".join(custom_phrases) + "\n"
            else:
                custom = "  " + "\n  ".join(custom_phrases) + "      (the user's own custom commands)\n"
        if tools:
            rule = SEARCH_RULE_TOOLS if self.can_search else SEARCH_RULE_TOOLS_OFF
        else:
            rule = SEARCH_RULE_ON if self.can_search else SEARCH_RULE_OFF
        return (TOOLS_PROMPT if tools else SYSTEM_PROMPT).format(
            name=self.name, os_name=os_name, custom=custom, search_rule=rule,
            now=dt.datetime.now().strftime("%A %d %B %Y, %H:%M"),
            apps=", ".join(sorted(apps)) or "unknown",
            running=", ".join(sorted(running)) or "unknown",
            facts=self._facts_text())

    # --- answering with the web ------------------------------------------------------
    def _lookup(self, question: str, query: str, audio: bytes | None = None,
                on_sentence: Callable[[str], None] | None = None) -> dict:
        """Answer a question from the web. Returns {"say", "spoken"}."""
        self.on_search(query)
        if self.grounded:
            system = GROUNDED_SYSTEM.format(name=self.name, now=dt.datetime.now().strftime("%A %d %B %Y, %H:%M"),
                                            facts=self._facts_text())
            prompt = question if query == question else f"{question}\n(Search for: {query})"
            audio = audio if self.hears_audio else None
            if audio:
                prompt += AUDIO_NOTE.format(text=question)
            # the last few turns, so follow-ups ("and who came second?") make sense
            history = [{"role": m["role"], "content": m["content"]} for m in self.history[-4:]]
            if on_sentence and hasattr(self.backend, "stream_grounded"):
                said = []
                for sentence in sentences(self.backend.stream_grounded(system, prompt, audio, history)):
                    sentence = clean_spoken(sentence)
                    if sentence:
                        said.append(sentence)
                        on_sentence(sentence)
                return {"say": " ".join(said), "spoken": bool(said)}
            return {"say": self.backend.chat_grounded(system, prompt, audio, history), "spoken": False}

        raise AIError("web search isn't available")

    # --- main entry ---------------------------------------------------------------------
    def plan(self, text: str, apps: list[str], running: list[str],
             custom_phrases: list[str] | None = None, audio: bytes | None = None,
             on_sentence: Callable[[str], None] | None = None) -> dict:
        """Work out what to do and say. Returns {"say", "actions", "search", ...}.

        audio: WAV recording of the request (used by backends that can hear).
        on_sentence: called with each sentence as soon as it is ready (streamed
        answers); the reply then has "spoken": True."""
        user = {"role": "user", "content": text}

        # 1. Plain questions about facts: answer from the web straight away, no planning request.
        if self.can_search and is_lookup_question(text, self.grounded):
            answer = self._lookup(text, text, audio, on_sentence)
            reply = {"say": answer["say"], "actions": [], "search": "", "searched": True,
                     "spoken": answer["spoken"]}
            self._remember(user, {"content": self._turn_text(reply)})
            return reply

        # 2. Ask the model what to do.
        hear = audio if (audio and self.hears_audio) else None
        content = text + (AUDIO_NOTE.format(text=text) if hear else "")
        if self.uses_tools:
            system = {"role": "system", "content": self._system(apps, running, custom_phrases, tools=True)}
            message = self.backend.chat([system, *self.history, {"role": "user", "content": content}],
                                        audio=hear, tools=ACTION_TOOLS)
            reply = {"say": clean_spoken(message.get("content") or ""), "actions": [], "search": ""}
            for call in message.get("function_calls", []):
                kind, value = call_to_command(call["name"], call["args"])
                if not value.strip():
                    continue
                if kind == "search":
                    reply["search"] = value
                elif len(reply["actions"]) < 8:
                    reply["actions"].append(value.strip())
            if not self.can_search:
                reply["search"] = ""
            message = {"content": self._turn_text(reply)}
        else:
            system = {"role": "system", "content": self._system(apps, running, custom_phrases)}
            msgs = [system, *self.history, {"role": "user", "content": content}]
            message = self.backend.chat(msgs, audio=hear) if hear else self.backend.chat(msgs)
            reply = self._parse_reply(message.get("content"))

        if self.can_search and not reply["search"] and not reply["actions"] and _NEEDS_LOOKUP.search(text):
            reply["search"] = text  # answered a time-sensitive question from memory: check it

        # 3. The model asked for a web search: answer from Google.
        if reply["search"] and self.can_search:
            answer = self._lookup(text, reply["search"], audio, on_sentence)
            reply = {"say": answer["say"], "actions": reply["actions"], "search": "", "searched": True,
                     "spoken": answer["spoken"]}
            message = {"content": self._turn_text(reply)}

        self._remember(user, message)
        return reply

    def _turn_text(self, reply: dict) -> str:
        """How a finished turn is kept in the history: JSON for JSON-mode models, and plain
        text for function-calling ones (so they keep calling functions, not writing JSON)."""
        if self.uses_tools:
            return reply["say"] + (f" (ran: {'; '.join(reply['actions'])})" if reply["actions"] else "")
        return json.dumps({"say": reply["say"], "actions": reply["actions"]})

    def _remember(self, user: dict, message: dict) -> None:
        # Keep the turn for follow-ups like "close it again".
        assistant = {"role": "assistant", "content": message.get("content") or ""}
        self.history = (self.history + [user, assistant])[-2 * self.history_turns:]

    def describe(self, question: str, context: str, image_png: bytes | None = None) -> str:
        """Answer a question about what the mouse points at, from source-code facts and,
        when the backend can see, a screenshot of the spot."""
        use_image = bool(image_png) and hasattr(self.backend, "chat_vision")
        prompt = DESCRIBE_PROMPT.format(
            name=self.name, question=question, context=context,
            image_note=("A screenshot of that spot is attached; the mouse is at its centre "
                        "(or the circled area fills it).\n") if use_image else "",
            image_facts=" and what you can see in the screenshot" if use_image else "")
        if use_image:
            return self.backend.chat_vision(prompt, image_png)
        message = self.backend.chat([{"role": "user", "content": prompt}], json_mode=False)
        return re.sub(r"[*#`]", "", (message.get("content") or "").strip())

    def summarize(self, instruction: str, material: str) -> str:
        message = self.backend.chat([{"role": "user", "content":
                                      f"{instruction}\n\n{material}\n\nReply in 1 to 3 short spoken "
                                      "sentences, plain text, no markdown."}], json_mode=False)
        return re.sub(r"[*#`]", "", (message.get("content") or "").strip())


def gemini_key_from(config_key: str = "") -> str:
    return keys.get("gemini", config_key)


def make_backend(gemini_key: str = "", gemini_model: str = GEMINI_MODEL, gemini_thinking: bool = False,
                 gemini_tools: bool = True, gemini_audio: bool = True) -> GeminiBackend | None:
    """The Gemini backend, or None while there's no API key."""
    backend = GeminiBackend(gemini_key, gemini_model, gemini_thinking, gemini_tools, gemini_audio)
    return backend if backend.available() else None
