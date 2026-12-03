"""Executes parsed commands and produces the spoken reply."""
from __future__ import annotations

import datetime as dt
import re
import subprocess
import time
from typing import Callable
from urllib.parse import quote_plus

from . import config as config_mod
from .actions import apps, system, web
from .commands import HELP_TEXT, Command, normalize, parse


class Assistant:
    def __init__(self, cfg: config_mod.Config | None = None, dry_run: bool = False,
                 say: Callable[[str], None] | None = None):
        self.dry_run = dry_run              # describe actions instead of doing them
        self.running = True
        self.say = say or print             # used by custom commands' "say:" actions
        self.after_reply: list[Callable] = []  # run once the reply has been spoken
        self.apply_config(cfg or config_mod.Config())

    def apply_config(self, cfg: config_mod.Config) -> None:
        self.cfg = cfg
        apps.USER_ALIASES.clear()
        apps.USER_ALIASES.update(cfg.app_aliases)
        web.USER_SITES.clear()
        web.USER_SITES.update(cfg.sites)

    # --- entry points ------------------------------------------------------
    def handle_text(self, text: str, _depth: int = 0) -> str | None:
        custom = self.cfg.match_custom(normalize(text))
        if custom:
            return self._run_custom(*custom, depth=_depth)
        return self.handle(parse(text))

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
                "control volume, brightness and music, take screenshots, or lock the screen.")

    def _do_reload(self, cmd):
        if not self.cfg.path:
            return "There's no config file yet. Use the tray menu or run with --init-config to create one."
        try:
            self.apply_config(config_mod.load(self.cfg.path))
        except config_mod.ConfigError as e:
            return f"Your config has an error: {e}"
        n = len(self.cfg.commands)
        return f"Config reloaded, {n} custom command{'s' if n != 1 else ''}."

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
        return (f"I couldn't find an app called {target}. "
                f"Say 'go to {target}' if you meant a website.")

    def _do_close(self, cmd):
        if self.dry_run:
            return f"[dry run] would close '{cmd.target}' (force={cmd.extra.get('force')})"
        closed = apps.close(cmd.target, force=cmd.extra.get("force", False))
        if not closed:
            return f"{cmd.target.title()} doesn't seem to be running."
        return f"Closed {', '.join(closed)}."

    # --- helpers -----------------------------------------------------------
    def _open_url(self, url: str) -> None:
        if self.dry_run:
            print(f"[dry run] would open {url}")
        else:
            web.open_url(url)
