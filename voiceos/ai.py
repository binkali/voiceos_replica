"""AI fallback: understands free-form requests and answers questions.

Used only when the built-in parser doesn't understand a sentence. The model
turns the request into a spoken reply plus a list of plain commands that the
normal parser already knows ("open Mail", "search for X on google"), so the AI
can never do anything the assistant couldn't do by voice anyway.

Backends:
  ollama      local model (default gemma3:4b): free, unlimited, private
  openrouter  OpenRouter's free `~recursive/flint-latest:free` model (daily limit)

If the model needs current information it asks for a web search; the results are
compacted and sent back for the final answer.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import platform
import re
import urllib.error
import urllib.request

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODEL = "~recursive/flint-latest:free"
OLLAMA_URL = "http://localhost:11434"
OLLAMA_MODEL = "gemma3:4b"

SYSTEM_PROMPT = """\
You are the brain of a desktop voice assistant called {name} on {os_name}. The \
user spoke a request that the simple command parser did not understand (speech \
recognition may have misheard words: guess what they meant). Reply with ONLY a \
JSON object:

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
{custom}
Rules:
- "say" is spoken by a text-to-speech voice: 1 to 3 short sentences, plain text, \
no markdown, no lists, no URLs read out.
- For questions answer in "say" and leave "actions" empty.
- {search_rule}
- Never ask the user a follow-up question. Pick the most likely meaning and act on it \
("my email" = the installed mail app, otherwise go to mail.google.com).
- If the request has several parts, put one action per part, in order.
- If an app isn't installed, use its website instead.
- To play a specific song, artist, genre or video use "search for <it> on youtube". \
"play"/"pause" only resume or pause what is already playing.
- Only lock, sleep or force quit when the user clearly asked for exactly that.
- If the request is impossible with these commands, say so briefly; don't invent commands.
- If the speech seems garbled or not meant for you: {{"say": "", "actions": [], "search": ""}}.

Examples:
  "open my email and look for flights to Rome" -> {{"say": "Opening Mail and searching for flights to Rome.", \
"actions": ["open Mail", "search for flights to Rome on google"], "search": ""}}
  "I want to listen to some jazz" -> {{"say": "Here's some jazz on YouTube.", \
"actions": ["search for jazz music on youtube"], "search": ""}}
  "how many legs does a spider have" -> {{"say": "A spider has eight legs.", "actions": [], "search": ""}}

Now: {now}
INSTALLED APPS: {apps}
RUNNING APPS: {running}"""

SEARCH_RULE_ON = ('Questions about specific facts (events, results, winners, dates, people, '
                  'prices, statistics, news, anything that may have changed) MUST be searched: '
                  'leave "say" and "actions" empty and put a short web query in "search". You '
                  'will get the results back. Only answer from memory for general knowledge '
                  '(definitions, maths, how things work, jokes).')
SEARCH_RULE_OFF = 'Always leave "search" empty.'

ANSWER_FROM_RESULTS = """\
The user asked a voice assistant: "{question}"

Web search results:
{results}

Answer the question using ONLY these results. Answer exactly what was asked (mind \
the year or name in the question), in 1 to 2 short spoken sentences, plain text. \
If the results don't contain the answer, say you couldn't find it. Reply with JSON: \
{{"say": "<answer>"}}"""

DESCRIBE_PROMPT = """\
You are a desktop voice assistant called {name}. The user asked: "{question}"
They are pointing at something on their screen with the mouse. This is what the \
page's source code and the screen's accessibility info say about it:

{context}

Answer in 1 to 3 short spoken sentences, plain text, no markdown. Use only the \
facts above; be concrete (name the element, its text, font, link target or the \
website, whatever the question asks). Don't read out URLs or CSS syntax."""


class AIError(Exception):
    pass


# Questions whose answers change or are easy to get wrong from memory: always search them.
_NEEDS_LOOKUP = re.compile(
    r"\b(?:current(?:ly)?|latest|recent(?:ly)?|today|tonight|yesterday|tomorrow|this (?:week|month|year)|"
    r"last (?:week|month|year|night)|right now|price|cost|costs|population|won|win|wins|winner|score|result|"
    r"ceo|president|chancellor|prime minister|released?|died|born|elected|(?:19|20)\d\d)\b", re.I)


# ============================================================================
# Backends: chat(messages, json_mode) -> assistant message dict
# ============================================================================
def _post(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


class OllamaBackend:
    name = "ollama"

    def __init__(self, model: str = OLLAMA_MODEL, url: str = OLLAMA_URL, timeout_s: float = 90):
        self.model, self.url, self.timeout_s = model, url.rstrip("/"), timeout_s

    def available(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.url}/api/tags", timeout=2) as r:
                names = {m["name"] for m in json.load(r).get("models", [])}
            return self.model in names or f"{self.model}:latest" in names
        except (OSError, ValueError):
            return False

    def warm_up(self) -> None:
        """Load the model into memory so the first real request is fast."""
        try:
            _post(f"{self.url}/api/generate", {"model": self.model, "keep_alive": "30m"}, {}, 120)
        except (OSError, ValueError):
            pass

    def chat(self, messages: list[dict], json_mode: bool = True) -> dict:
        msgs = [dict(m) for m in messages]
        for m in msgs:
            m.pop("reasoning_details", None)
        body = {"model": self.model, "messages": msgs, "stream": False, "keep_alive": "30m",
                "options": {"temperature": 0.2, "num_ctx": 8192}}
        if json_mode:
            body["format"] = "json"
        try:
            data = _post(f"{self.url}/api/chat", body, {}, self.timeout_s)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise AIError(f"the local model {self.model} isn't installed. Run: ollama pull {self.model}") from e
            raise AIError(f"the local AI returned an error ({e.code})") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise AIError("the local AI isn't running. Start Ollama") from e
        return data.get("message") or {}


class OpenRouterBackend:
    name = "openrouter"

    def __init__(self, api_key: str, reasoning: bool = True, timeout_s: float = 45):
        if not api_key:
            raise AIError("no OpenRouter API key configured")
        self.api_key, self.reasoning, self.timeout_s = api_key, reasoning, timeout_s

    def available(self) -> bool:
        return bool(self.api_key)

    def warm_up(self) -> None:
        pass

    def chat(self, messages: list[dict], json_mode: bool = True) -> dict:
        body = {"model": OPENROUTER_MODEL, "messages": messages, "reasoning": {"enabled": self.reasoning}}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            data = _post(OPENROUTER_URL, body, {"Authorization": f"Bearer {self.api_key}",
                                                "X-Title": "VoiceOS"}, self.timeout_s)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise AIError("my free AI requests for today are used up") from e
            if e.code in (401, 403):
                raise AIError("the AI key was rejected, check it in your config") from e
            raise AIError(f"the AI service returned an error ({e.code})") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise AIError("I couldn't reach the AI service") from e
        if "error" in data:
            raise AIError(f"the AI service returned an error: {data['error'].get('message', '')}")
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError) as e:
            raise AIError("the AI service sent an empty answer") from e


# ============================================================================
# Client
# ============================================================================
class AIClient:
    def __init__(self, backend, history_turns: int = 6, web_search: bool = True,
                 name: str = "Jarvis", search_fn=None):
        self.backend = backend
        self.history_turns = history_turns
        self.web_search = web_search
        self.name = name
        self.search_fn = search_fn  # query -> compact text; injected to keep this module offline-testable
        self.history: list[dict] = []  # past user/assistant messages, for follow-ups
        self.on_search = lambda query: None  # UI hook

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

    def _system(self, apps, running, custom_phrases) -> str:
        os_name = {"Darwin": "macOS", "Windows": "Windows"}.get(platform.system(), platform.system())
        custom = ""
        if custom_phrases:
            custom = "  " + "\n  ".join(custom_phrases) + "      (the user's own custom commands)\n"
        return SYSTEM_PROMPT.format(
            name=self.name, os_name=os_name, custom=custom,
            search_rule=SEARCH_RULE_ON if self.web_search and self.search_fn else SEARCH_RULE_OFF,
            now=dt.datetime.now().strftime("%A %d %B %Y, %H:%M"),
            apps=", ".join(sorted(apps)) or "unknown",
            running=", ".join(sorted(running)) or "unknown")

    def plan(self, text: str, apps: list[str], running: list[str],
             custom_phrases: list[str] | None = None) -> dict:
        system = {"role": "system", "content": self._system(apps, running, custom_phrases)}
        user = {"role": "user", "content": text}
        messages = [system, *self.history, user]
        message = self.backend.chat(messages)
        reply = self._parse_reply(message.get("content"))

        can_search = bool(self.search_fn and self.web_search)
        if can_search and not reply["search"] and not reply["actions"] and _NEEDS_LOOKUP.search(text):
            reply["search"] = text  # answered a time-sensitive question from memory: check it

        if reply["search"] and can_search:
            self.on_search(reply["search"])
            results = self.search_fn(reply["search"]) or "(no results found)"
            # A short, focused request: just the question and the results. Small models
            # answer far more accurately without the long command prompt around it.
            message = self.backend.chat([{"role": "user", "content": ANSWER_FROM_RESULTS.format(
                question=text, results=results)}])
            answer = self._parse_reply(message.get("content"))
            reply = {"say": answer["say"], "actions": reply["actions"], "search": "", "searched": True}
            message = {"content": json.dumps({"say": reply["say"], "actions": reply["actions"]})}

        # Keep the turn (reasoning_details passed back unmodified, as OpenRouter wants)
        # for follow-ups like "close it again".
        assistant = {"role": "assistant", "content": message.get("content") or ""}
        if message.get("reasoning_details"):
            assistant["reasoning_details"] = message["reasoning_details"]
        self.history = (self.history + [user, assistant])[-2 * self.history_turns:]
        return reply

    def describe(self, question: str, context: str) -> str:
        """Answer a question about what the mouse points at, from source-code facts (no vision)."""
        prompt = DESCRIBE_PROMPT.format(name=self.name, question=question, context=context)
        message = self.backend.chat([{"role": "user", "content": prompt}], json_mode=False)
        return re.sub(r"[*#`]", "", (message.get("content") or "").strip())

    def summarize(self, instruction: str, material: str) -> str:
        message = self.backend.chat([{"role": "user", "content":
                                      f"{instruction}\n\n{material}\n\nReply in 1 to 3 short spoken "
                                      "sentences, plain text, no markdown."}], json_mode=False)
        return re.sub(r"[*#`]", "", (message.get("content") or "").strip())


def api_key_from(config_key: str = "") -> str:
    return os.environ.get("OPENROUTER_API_KEY") or config_key


def make_backend(provider: str, *, ollama_model: str = OLLAMA_MODEL, ollama_url: str = OLLAMA_URL,
                 openrouter_key: str = "", reasoning: bool = True):
    """Pick the configured backend; fall back to the other one if it isn't usable."""
    ollama = OllamaBackend(ollama_model, ollama_url)
    openrouter = OpenRouterBackend(openrouter_key, reasoning) if openrouter_key else None
    order = [ollama, openrouter] if provider != "openrouter" else [openrouter, ollama]
    for backend in order:
        if backend is not None and backend.available():
            return backend
    return None
