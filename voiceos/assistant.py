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
from . import pointer, websearch
from .actions import apps, system, web
from .instant import InstantAnswers
from .commands import HELP_TEXT, Command, normalize, parse

# "open X and search for Y": several commands in one sentence
_VERBS = (r"(?:open|launch|start|close|quit|go to|visit|search|look (?:up|for)|find|play|pause|turn|set|"
          r"mute|unmute|take|lock|put|show|watch)")
_COMPOUND = re.compile(rf"\b(?:and|then)\s+(?:then\s+)?{_VERBS}\b")
_SPLIT = re.compile(rf"\s*,?\s+(?:and then|and|then)\s+(?={_VERBS}\b)")


class Assistant:
    def __init__(self, cfg: config_mod.Config | None = None, dry_run: bool = False,
                 say: Callable[[str], None] | None = None):
        self.dry_run = dry_run              # describe actions instead of doing them
        self.running = True
        self.say = say or print             # used by custom commands' "say:" actions
        self.after_reply: list[Callable] = []  # run once the reply has been spoken
        self.on_ai_start: Callable[[], None] = lambda: print("🤖 asking the AI…")
        self.on_search: Callable[[str], None] = lambda q: print(f"🔎 searching the web: {q}")
        self.ai: ai_mod.AIClient | None = None
        self.instant: InstantAnswers | None = None
        self._instant_started = False
        self._answer_cache: dict[str, tuple[float, str]] = {}  # question -> (time, spoken answer)
        self._missed = False  # set when a command's target couldn't be found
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
                openrouter_key=ai_mod.api_key_from(cfg.ai_api_key), reasoning=cfg.ai_reasoning)
            if backend:
                self.ai = ai_mod.AIClient(backend, web_search=cfg.ai_web_search, name=cfg.name,
                                          search_fn=websearch.search_compact)
                self.ai.on_search = lambda q: self.on_search(q)
        if self.instant:
            self.instant.stop()
        self.instant = InstantAnswers(cfg.instant, cfg.instant_refresh_minutes,
                                      summarize=self.ai.summarize if self.ai else None)
        if self._instant_started:
            self.instant.start()

    def start_background(self) -> None:
        """Start startup research (instant answers) and warm up the local model."""
        self._instant_started = True
        self.instant.start()
        if self.ai:
            import threading
            threading.Thread(target=self.ai.backend.warm_up, daemon=True).start()

    def describe_ai(self) -> str:
        if not self.ai:
            return "off"
        b = self.ai.backend
        return f"{b.name} ({getattr(b, 'model', ai_mod.OPENROUTER_MODEL)})"

    # --- entry points ------------------------------------------------------
    def handle_text(self, text: str, _depth: int = 0, addressed: bool = True) -> str | None:
        """addressed: the user clearly spoke to us (wake word, hotkey, typed). Only then
        may an unrecognised sentence go to the AI, so background talk never uses quota."""
        normalized = normalize(text)
        custom = self.cfg.match_custom(normalized)
        if custom:
            return self._run_custom(*custom, depth=_depth)
        entry = self.instant.match(normalized) if self.instant else None
        if entry:
            return self.instant.answer(entry)
        cmd = parse(text)
        use_ai = self.ai is not None and addressed and _depth == 0
        if _COMPOUND.search(normalized):
            parts = [parse(p) for p in _SPLIT.split(normalized)]
            if len(parts) > 1 and all(self._understood(p) for p in parts):
                # every part is a plain command: run them directly, no AI needed
                replies = [r for r in (self.handle(p) for p in parts) if r]
                return " ".join(replies) or None
            if use_ai:
                return self._ask_ai(text)
        if use_ai and cmd.intent == "unknown":
            return self._ask_ai(text)
        self._missed = False
        reply = self.handle(cmd)
        if use_ai and self._missed:
            # e.g. "open my music thing": no app by that name, let the AI work it out
            return self._ask_ai(text)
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

    def _ask_ai(self, text: str) -> str | None:
        key = normalize(text)
        cached = self._answer_cache.get(key)
        if cached and time.time() - cached[0] < 1800:
            return cached[1]  # same question asked recently: answer instantly
        self.on_ai_start()
        try:
            plan = self.ai.plan(text, apps.installed_names(), apps.running_names(),
                                [" / ".join(c.phrases) for c in self.cfg.commands])
        except ai_mod.AIError as e:
            return f"Sorry, {e}."
        if plan["say"] and not plan["actions"]:  # a pure answer: worth remembering
            self._answer_cache[key] = (time.time(), plan["say"])
        problems = []
        for action in plan["actions"]:
            custom = self.cfg.match_custom(normalize(action))
            if custom:
                self._run_custom(*custom, depth=1)
                continue
            cmd = parse(action)
            if cmd.intent in self._AI_BLOCKED:
                print(f"   (AI suggested an action I can't run: {action!r})")
                continue
            print(f"   🤖 → {action}")
            reply = self.handle(cmd) or ""
            if reply.startswith(("Sorry", "I couldn't", "Something went wrong")) or "doesn't seem" in reply:
                problems.append(reply)
        return " ".join([plan["say"], *problems]).strip() or None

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

    def _do_help(self, cmd):
        print(HELP_TEXT)
        if self.cfg.commands:
            print("Your custom commands:")
            for c in self.cfg.commands:
                print("  " + " / ".join(c.phrases))
        return ("You can ask me to open or close apps and websites, search the web, "
                "control volume, brightness and music, take screenshots, lock the screen, "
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
        if not screen.elements and not screen.selected_text and not page:
            return ("I can't read anything under the mouse. On a Mac, check that this app has "
                    "Accessibility permission.")
        if self.ai:
            self.on_ai_start()
            try:
                return self.ai.describe(cmd.target, facts) or pointer.plain_answer(screen, page)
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
