"""Executes parsed commands and produces the spoken reply."""
from __future__ import annotations

import datetime as dt
import re
import subprocess
import time
from typing import Callable
from urllib.parse import quote_plus

from . import ai as ai_mod
from . import config as config_mod
from . import keys, pointer, quick, websearch
from .actions import apps, desktop, system, web
from .instant import InstantAnswers
from .commands import HELP_TEXT, Command, normalize, parse
from .memory import Memory, _to_second_person
from .reminders import Item, Reminders, next_clock_time, say_clock, say_duration

# "open X and search for Y": several commands in one sentence
_VERBS = (r"(?:open|launch|start|close|quit|go to|visit|search|look (?:up|for)|find|play|pause|turn|set|"
          r"mute|unmute|take|lock|put|show|watch)")
_COMPOUND = re.compile(rf"\b(?:and|then)\s+(?:then\s+)?{_VERBS}\b")
_SPLIT = re.compile(rf"\s*,?\s+(?:and then|and|then)\s+(?={_VERBS}\b)")

# Cached AI answers: the key ignores politeness, and the lifetime depends on how fast the answer goes stale.
_CACHE_FILLER = re.compile(r"^(?:(?:hey|so|ok|okay|do you know|can you tell me|could you tell me|tell me|"
                           r"i want to know|i'd like to know|any idea)\s+)+")
_VOLATILE = re.compile(r"\b(?:score|scores|price|prices|stock|stocks|live|now|currently|weather|traffic|"
                       r"playing|news|today|tonight|latest|open|closed)\b")


def _cache_key(text: str) -> str:
    return _CACHE_FILLER.sub("", normalize(text))


def _cache_ttl(text: str) -> float:
    if _VOLATILE.search(text):
        return 120            # scores, prices, "now": a couple of minutes
    if ai_mod._NEEDS_LOOKUP.search(text):
        return 15 * 60        # dated facts ("who won in 2024")
    return 24 * 3600          # general knowledge


def _risky(cmd: Command) -> bool:
    return cmd.intent in ("lock", "sleep") or (cmd.intent == "close" and bool(cmd.extra.get("force")))


_RISKY_ASKED = re.compile(r"\b(?:lock|sleep|force|kill|terminate)\b")


class Assistant:
    def __init__(self, cfg: config_mod.Config | None = None, dry_run: bool = False,
                 say: Callable[[str], None] | None = None):
        self.dry_run = dry_run              # describe actions instead of doing them
        self.running = True
        self.say = say or print             # used by custom commands' "say:" actions
        self.after_reply: list[Callable] = []  # run once the reply has been spoken
        self.on_ai_start: Callable[[], None] = lambda: print("🤖 asking the AI…")
        self.on_search: Callable[[str], None] = lambda q: print(f"🔎 searching the web: {q}")
        # Speak a sentence right away without waiting (streamed answers). Set by the engine/text mode.
        self.speak_stream: Callable[[str], None] | None = None
        # Ask the user a yes/no question; returns True for yes. Set by the engine/text mode.
        self.confirm: Callable[[str], bool] | None = None
        self.spoke_streaming = False  # the last reply was already spoken while it streamed in
        self.ai: ai_mod.AIClient | None = None
        self.instant: InstantAnswers | None = None
        self._instant_started = False
        self._answer_cache: dict[str, tuple[float, float, str]] = {}  # key -> (time, ttl, spoken answer)
        self._missed = False  # set when a command's target couldn't be found
        self._last_text = ""  # the sentence being handled, in its original spelling
        self.memory = Memory()
        self.reminders = Reminders(on_fire=self._reminder_fired)
        self.apply_config(cfg or config_mod.Config())

    def apply_config(self, cfg: config_mod.Config) -> None:
        self.cfg = cfg
        apps.USER_ALIASES.clear()
        apps.USER_ALIASES.update(cfg.app_aliases)
        web.USER_SITES.clear()
        web.USER_SITES.update(cfg.sites)
        self.ai = None
        if cfg.ai_enabled:
            backend = ai_mod.make_backend(
                cfg.ai_provider, ollama_model=cfg.ai_ollama_model, ollama_url=cfg.ai_ollama_url,
                openrouter_key=ai_mod.api_key_from(cfg.ai_api_key), reasoning=cfg.ai_reasoning,
                gemini_key=ai_mod.gemini_key_from(cfg.ai_gemini_key), gemini_model=cfg.ai_gemini_model,
                gemini_thinking=cfg.ai_gemini_thinking, gemini_tools=cfg.ai_gemini_function_calling,
                gemini_audio=cfg.ai_gemini_audio)
            if backend:
                self.ai = ai_mod.AIClient(backend, web_search=cfg.ai_web_search, name=cfg.name,
                                          search_fn=websearch.search_compact, facts_fn=self.memory.all)
                self.ai.on_search = lambda q: self.on_search(q)
        if self.instant:
            self.instant.stop()
        self.instant = InstantAnswers(cfg.instant, cfg.instant_refresh_minutes,
                                      summarize=self.ai.summarize if self.ai else None)
        if self._instant_started:
            self.instant.start()

    def start_background(self) -> None:
        """Start startup research (instant answers), reminders and memory, and warm up the AI."""
        self._instant_started = True
        self.instant.start()
        self.memory.load(config_mod.CONFIG_DIR / "memory.json")
        missed = self.reminders.load(config_mod.CONFIG_DIR / "reminders.json")
        self.reminders.start()
        for item in missed:
            print(f"⏰ Missed while VoiceOS was off: {Reminders.message(item)}")
        if self.ai:
            import threading
            threading.Thread(target=self.ai.backend.warm_up, daemon=True).start()

    def describe_ai(self) -> str:
        if not self.ai:
            return "off"
        b = self.ai.backend
        return f"{b.name} ({getattr(b, 'model', ai_mod.OPENROUTER_MODEL)})"

    def ai_note(self) -> str:
        """A hint for the startup banner when the chosen AI isn't the one in use (e.g. no key yet)."""
        cfg = self.cfg
        if not cfg.ai_enabled:
            return ""
        if cfg.ai_provider == "gemini" and not ai_mod.gemini_key_from(cfg.ai_gemini_key):
            using = f"using {self.describe_ai()} meanwhile" if self.ai else "no AI meanwhile"
            return ("Gemini has no API key yet (" + using + "). Get a free key at "
                    "https://aistudio.google.com/apikey, then put it in gemini_api_key under [ai] in "
                    f"{config_mod.CONFIG_PATH}, set GEMINI_API_KEY, or run: python -m voiceos --set-key gemini. "
                    "Then say 'reload config'.")
        if not self.ai:
            return ("No AI available: add a Gemini key (see above), start Ollama (ollama serve), "
                    "or add an OpenRouter key under [ai].")
        if self.ai.backend.name != cfg.ai_provider:
            return f"{cfg.ai_provider} isn't available, using {self.describe_ai()} instead."
        return ""

    def switch_ai(self, provider: str) -> str:
        """Change the AI backend at runtime ("off" turns it off). Returns what's now in use."""
        if provider == "off":
            self.cfg.ai_enabled = False
        else:
            self.cfg.ai_enabled, self.cfg.ai_provider = True, provider
        self.apply_config(self.cfg)
        return self.describe_ai()

    # --- entry points ------------------------------------------------------
    def handle_text(self, text: str, _depth: int = 0, addressed: bool = True,
                    audio: bytes | None = None) -> str | None:
        """addressed: the user clearly spoke to us (wake word, hotkey, typed). Only then
        may an unrecognised sentence go to the AI, so background talk never uses quota.
        audio: the raw recording of the sentence (16 kHz PCM), for AIs that can listen."""
        if _depth == 0:
            self.spoke_streaming = False
            self._last_text = text
        normalized = normalize(text)
        custom = self.cfg.match_custom(normalized)
        if custom:
            return self._run_custom(*custom, depth=_depth)
        entry = self.instant.match(normalized) if self.instant else None
        if entry:
            return self.instant.answer(entry)
        if self.cfg.quick_answers:
            grounded = bool(self.ai and getattr(self.ai, "grounded", False))
            answer = quick.answer(normalized, wikipedia=not grounded, online=addressed)
            if answer:
                return answer
        cmd = parse(text)
        use_ai = self.ai is not None and addressed and _depth == 0
        if _COMPOUND.search(normalized):
            parts = [parse(p) for p in _SPLIT.split(normalized)]
            if len(parts) > 1 and all(self._understood(p) for p in parts):
                # every part is a plain command: run them directly, no AI needed
                replies = [r for r in (self.handle(p) for p in parts) if r]
                return " ".join(replies) or None
            if use_ai:
                return self._ask_ai(text, audio)
        if use_ai and cmd.intent == "unknown":
            return self._ask_ai(text, audio)
        self._missed = False
        reply = self.handle(cmd)
        if use_ai and self._missed:
            # e.g. "open my music thing": no app by that name, let the AI work it out
            return self._ask_ai(text, audio)
        return reply

    @staticmethod
    def _understood(cmd: Command) -> bool:
        """Would this command work without help? (open: the app/site must exist)"""
        if cmd.intent in ("unknown", "none", "exit", "reload"):
            return False
        if cmd.intent == "open":
            return bool(web.looks_like_url(cmd.target) or web.known_site(cmd.target)
                        or apps.find_installed(cmd.target))
        return True

    # --- AI fallback -------------------------------------------------------
    # The AI may not stop the assistant, reload config or call itself.
    _AI_BLOCKED = {"exit", "reload", "none", "unknown", "help"}

    def _ask_ai(self, text: str, audio: bytes | None = None) -> str | None:
        key = _cache_key(text)
        cached = self._answer_cache.get(key)
        if cached and time.time() - cached[0] < cached[1]:
            return cached[2]  # same question asked recently: answer instantly
        self.on_ai_start()
        extra = {}
        if audio and getattr(self.ai, "hears_audio", False):
            extra["audio"] = ai_mod.pcm_to_wav(audio)
        if self.speak_stream:
            extra["on_sentence"] = self.speak_stream
        try:
            plan = self.ai.plan(text, apps.installed_names(), apps.running_names(),
                                [" / ".join(c.phrases) for c in self.cfg.commands], **extra)
        except ai_mod.AIError as e:
            return f"Sorry, {e}."
        if plan["say"] and not plan["actions"]:  # a pure answer: worth remembering
            self._answer_cache[key] = (time.time(), _cache_ttl(normalize(text)), plan["say"])
        spoken = bool(plan.get("spoken"))
        self.spoke_streaming = spoken
        problems, done = [], []
        user_asked_risky = bool(_RISKY_ASKED.search(normalize(text)))
        for action in plan["actions"]:
            custom = self.cfg.match_custom(normalize(action))
            if custom:
                self._run_custom(*custom, depth=1)
                continue
            cmd = parse(action)
            if cmd.intent in self._AI_BLOCKED:
                print(f"   (AI suggested an action I can't run: {action!r})")
                continue
            if _risky(cmd) and self.cfg.confirm_risky and not user_asked_risky and not self._confirmed(cmd):
                problems.append("Okay, I left that alone.")
                continue
            print(f"   🤖 → {action}")
            reply = self.handle(cmd) or ""
            if reply.startswith(("Sorry", "I couldn't", "Something went wrong")) or "doesn't seem" in reply:
                problems.append(reply)
            elif reply:
                done.append(reply)
        say = "" if spoken else plan["say"]
        if not plan["say"] and done:
            say = " ".join(done)  # the AI acted without words: report what was done
        result = " ".join([say, *problems]).strip()
        return result or (None if not spoken else "")

    def _confirmed(self, cmd: Command) -> bool:
        question = {"lock": "Should I lock the screen?",
                    "sleep": "Should I put the computer to sleep?"}.get(cmd.intent, f"Should I force quit {cmd.target}?")
        if not self.confirm:
            print(f"   (not confirmed, skipped: {question})")
            return False
        return bool(self.confirm(question))

    def handle(self, cmd: Command) -> str | None:
        handler = getattr(self, f"_do_{cmd.intent}", None)
        if handler is None:
            return None
        try:
            return handler(cmd)
        except (apps.AppError, system.SystemError_) as e:
            return f"Sorry, {e}."
        except Exception as e:  # keep the assistant alive no matter what
            return f"Something went wrong: {e}"

    def run_after_reply(self) -> None:
        actions, self.after_reply = self.after_reply, []
        for action in actions:
            action()

    # --- custom commands ---------------------------------------------------
    def _run_custom(self, cmd: config_mod.CustomCommand, params: dict, depth: int) -> str | None:
        if depth > 3:
            return "That custom command calls itself too many times."

        def fill(template: str) -> str:
            def sub(m: re.Match) -> str:
                value = params.get(m.group(1), m.group(0))
                # Inside a URL ("...?text={text}") the words must be URL-encoded.
                inside_url = m.start() > 0 and template[m.start() - 1] in "=/"
                return quote_plus(value) if inside_url else value
            return re.sub(r"\{(\w+)\}", sub, template)

        for raw in cmd.actions:
            action = fill(raw)
            kind, _, arg = action.partition(":")
            kind = kind.strip().lower()
            if kind == "shell" and arg:
                if self.dry_run:
                    print(f"[dry run] would run shell: {arg.strip()}")
                else:
                    subprocess.Popen(arg.strip(), shell=True)
            elif kind == "wait" and arg:
                time.sleep(float(arg))
            elif kind == "say" and arg:
                self.say(arg.strip())
            else:
                reply = self.handle_text(action, depth + 1)
                if reply is None:
                    print(f"   (custom action not understood: {action!r})")
                elif not cmd.say:
                    self.say(reply)  # no summary given: report each step
        return fill(cmd.say) if cmd.say else None

    # --- intents -----------------------------------------------------------
    def _do_none(self, cmd):
        return None

    def _do_unknown(self, cmd):
        return None  # stay quiet, the mic may have caught background talk

    def _do_exit(self, cmd):
        self.running = False
        return "Goodbye!"

    # --- timers, reminders ------------------------------------------------------------
    def _reminder_fired(self, text: str) -> None:
        print(f"⏰ {text}")
        desktop.notify("VoiceOS", text)
        self.say(text)

    def _do_timer(self, cmd):
        secs = float(cmd.extra.get("seconds") or 0)
        if secs <= 0:
            return "How long should the timer be?"
        whole = int(round(secs))
        if whole % 3600 == 0:
            label = f"{whole // 3600} hour"
        elif whole % 60 == 0 and whole < 3600:
            label = f"{whole // 60} minute"
        elif whole < 60:
            label = f"{whole} second"
        else:
            label = ""
        self.reminders.add(Item(time.time() + secs, "timer", label=label))
        return f"Timer set for {say_duration(secs)}."

    def _do_reminder(self, cmd):
        what = _to_second_person(re.sub(r"^(?:to|that|about)\s+", "", cmd.target.strip()))
        if "seconds" in cmd.extra:
            due = time.time() + float(cmd.extra["seconds"])
            when = f"in {say_duration(cmd.extra['seconds'])}"
        elif "clock" in cmd.extra:
            c = cmd.extra["clock"]
            options = [(c["hour"], c["minute"])]
            if not c["exact"] and c["hour"] < 12:
                options.append((c["hour"] + 12, c["minute"]))  # "at 5": whichever 5 o'clock comes first
            due = min(next_clock_time(h, m) for h, m in options)
            when = f"at {say_clock(due)}"
        else:
            return "When should I remind you? For example: remind me in 10 minutes to call mom."
        self.reminders.add(Item(due, "reminder", text=what))
        return f"Okay, I'll remind you to {what} {when}." if not what.startswith(("that ", "about ")) \
            else f"Okay, I'll remind you {what} {when}."

    def _do_cancel_timers(self, cmd):
        kind = cmd.target or None
        n = self.reminders.cancel(kind)
        if not n:
            return f"There's no {kind or 'timer or reminder'} to cancel."
        if kind:
            return f"Cancelled {n} {kind}{'s' if n != 1 else ''}."
        return "Cancelled it." if n == 1 else f"Cancelled all {n} timers and reminders."

    def _do_timers(self, cmd):
        items = self.reminders.pending()
        if not items:
            return "You have no timers or reminders."
        now, parts = time.time(), []
        for item in items[:3]:
            if item.kind == "timer":
                name = f"your {item.label} timer" if item.label else "a timer"
                parts.append(f"{name} has {say_duration(item.due - now)} left")
            else:
                parts.append(f"a reminder to {item.text} at {say_clock(item.due)}")
        text = "; ".join(parts)
        more = f" And {len(items) - 3} more." if len(items) > 3 else ""
        return text[0].upper() + text[1:] + "." + more

    # --- memory ----------------------------------------------------------------------
    def _original(self, pattern: str, fallback: str) -> str:
        """The command's words in their original spelling (names keep their capitals)."""
        m = re.search(pattern, self._last_text, re.I)
        return m.group(1).strip().rstrip(".!?") if m else fallback

    def _do_remember(self, cmd):
        fact = self._original(r"remember\s+(?:that\s+)?(.+)", cmd.target)
        self.memory.add(fact)
        self._answer_cache.clear()  # answers may depend on what's remembered
        return "Okay, I'll remember that."

    def _do_recall(self, cmd):
        return self.memory.spoken()

    def _do_forget(self, cmd):
        n = self.memory.forget(cmd.target)
        self._answer_cache.clear()
        if not cmd.target:
            return "Okay, I forgot everything you told me." if n else "There was nothing to forget."
        return "Okay, I forgot that." if n else "I didn't have anything about that."

    # --- clipboard, page, typing --------------------------------------------------------
    def _do_clipboard(self, cmd):
        text = desktop.clipboard_text().strip()
        if not text:
            return "Your clipboard has no text in it."
        action = cmd.target
        if action == "read" or not self.ai:
            prefix = "" if action == "read" else f"I need the AI to {action} it. "
            if len(text) > 400:
                return prefix + "It's long, here's the start: " + text[:400].rsplit(" ", 1)[0] + "…"
            return prefix + text
        lang = (cmd.extra.get("lang") or "English").title()
        instruction = {
            "summarize": "Summarize this text that the user copied.",
            "explain": "Explain this text that the user copied in simple words.",
            "translate": f"Translate this text that the user copied into {lang}. Say only the translation.",
            "proofread": "Check this text that the user copied for spelling and grammar mistakes and say "
                         "briefly what to fix, or that it looks fine.",
        }.get(action, "Summarize this text that the user copied.")
        self.on_ai_start()
        try:
            return self.ai.summarize(instruction, text[:6000]) or "I couldn't make sense of it."
        except ai_mod.AIError as e:
            return f"Sorry, {e}."

    def _do_page(self, cmd):
        try:
            app, url = pointer.front_page_url()
        except Exception as e:
            return f"Sorry, I couldn't see which page is open: {e}."
        if not url:
            return "I can't see a web page in the front window. Click on the browser window and ask again."
        try:
            title, body = pointer.page_text(pointer._fetch(url))
        except Exception:
            title, body = "", ""
        if not body:
            return (f"That's {title}, but I can't download its text." if title
                    else "I couldn't download that page's text; it may need you to be logged in.")
        if not self.ai:
            first = re.split(r"(?<=[.!?])\s", body, maxsplit=2)
            return (f"That's {title}. " if title else "") + " ".join(first[:2])
        self.on_ai_start()
        try:
            return self.ai.summarize(f'Summarize this web page{f" ({title})" if title else ""} for the user, '
                                     "in 2 or 3 spoken sentences.", body)
        except ai_mod.AIError as e:
            return f"Sorry, {e}."

    def _do_type(self, cmd):
        text = self._original(r"(?:type|dictate)(?:\s+out)?(?:\s+the\s+words?)?\s+(.+)", cmd.target)
        if self.dry_run:
            return f"[dry run] would type {text!r}"
        desktop.type_text(text)
        return "Typed it."

    def _do_help(self, cmd):
        print(HELP_TEXT)
        if self.cfg.commands:
            print("Your custom commands:")
            for c in self.cfg.commands:
                print("  " + " / ".join(c.phrases))
        return ("You can ask me to open or close apps and websites, search the web, "
                "control volume, brightness and music, set timers and reminders, remember things, "
                "work with what you copied or the page you're reading, "
                "or point at something and ask what it is.")

    def _do_reload(self, cmd):
        if not self.cfg.path:
            return "There's no config file yet. Use the tray menu or run with --init-config to create one."
        try:
            self.apply_config(config_mod.load(self.cfg.path))
        except config_mod.ConfigError as e:
            return f"Your config has an error: {e}"
        n = len(self.cfg.commands)
        return f"Config reloaded, {n} custom command{'s' if n != 1 else ''}."

    def _do_pointer(self, cmd):
        """'What is this?': facts from the page source + accessibility, no image recognition."""
        try:
            screen, page, how = pointer.gather(pointer.TRACKER if pointer.TRACKER.moves else None)
        except Exception as e:
            return f"Sorry, I couldn't read what's under the mouse: {e}."
        facts = pointer.facts_text(screen, page, how)
        print(facts)
        image = None
        if self.ai and self.cfg.ai_gemini_vision and hasattr(self.ai.backend, "chat_vision"):
            image = pointer.screenshot_png()  # an AI that can see also gets a picture of the spot
        if not screen.elements and not screen.selected_text and not page and not image:
            return ("I can't read anything under the mouse. On a Mac, check that this app has "
                    "Accessibility permission.")
        if self.ai:
            self.on_ai_start()
            try:
                answer = self.ai.describe(cmd.target, facts, image_png=image) if image \
                    else self.ai.describe(cmd.target, facts)
                return answer or pointer.plain_answer(screen, page)
            except ai_mod.AIError:
                pass
        return pointer.plain_answer(screen, page)

    def _do_time(self, cmd):
        fmt = "%#I:%M %p" if apps.IS_WINDOWS else "%-I:%M %p"
        return "It's " + dt.datetime.now().strftime(fmt) + "."

    def _do_date(self, cmd):
        now = dt.datetime.now()
        return f"Today is {now:%A, %B} {now.day}, {now.year}."

    def _do_volume(self, cmd):
        if self.dry_run:
            return f"[dry run] volume {cmd.target} {cmd.extra.get('level', '')}".strip()
        return system.volume(cmd.target, cmd.extra.get("level"))

    def _do_brightness(self, cmd):
        if self.dry_run:
            return f"[dry run] brightness {cmd.target} {cmd.extra.get('level', '')}".strip()
        return system.brightness(cmd.target, cmd.extra.get("level"))

    def _do_media(self, cmd):
        if self.dry_run:
            return f"[dry run] media {cmd.target}"
        return system.media(cmd.target)

    def _do_screenshot(self, cmd):
        if self.dry_run:
            return "[dry run] screenshot"
        return system.screenshot()

    def _do_lock(self, cmd):
        if self.dry_run:
            return "[dry run] lock screen"
        self.after_reply.append(system.lock)
        return "Locking the screen."

    def _do_sleep(self, cmd):
        if self.dry_run:
            return "[dry run] sleep"
        self.after_reply.append(system.sleep)
        return "Going to sleep."

    def _do_search(self, cmd):
        engine = cmd.extra.get("engine", "google")
        self._open_url(web.search_url(cmd.target, engine))
        names = {"youtube": "YouTube", "github": "GitHub", "duckduckgo": "DuckDuckGo", "maps": "Google Maps"}
        return f"Searching {names.get(engine, engine.title())} for {cmd.target}."

    def _do_website(self, cmd):
        url = web.to_url(cmd.target)
        self._open_url(url)
        host = url.split("://", 1)[-1].removeprefix("www.").split("/")[0].split("?")[0]
        return f"Opening {host}."

    def _do_open(self, cmd):
        target = cmd.target
        if web.looks_like_url(target):
            return self._do_website(cmd)
        app = apps.find_installed(target)
        if app:
            if self.dry_run:
                return f"[dry run] would launch app '{app}'"
            apps.launch(app)
            return f"Opening {app}."
        if web.known_site(target):
            return self._do_website(cmd)
        self._missed = True
        return (f"I couldn't find an app called {target}. "
                f"Say 'go to {target}' if you meant a website.")

    def _do_close(self, cmd):
        if self.dry_run:
            return f"[dry run] would close '{cmd.target}' (force={cmd.extra.get('force')})"
        closed = apps.close(cmd.target, force=cmd.extra.get("force", False))
        if not closed:
            self._missed = True
            return f"{cmd.target.title()} doesn't seem to be running."
        return f"Closed {', '.join(closed)}."

    # --- helpers -----------------------------------------------------------
    def _open_url(self, url: str) -> None:
        if self.dry_run:
            print(f"[dry run] would open {url}")
        else:
            web.open_url(url)
