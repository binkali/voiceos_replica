"""Timers and reminders, kept in ~/.voiceos/reminders.json so they survive a restart.

A single background thread sleeps until the next one is due and then calls
`on_fire(spoken_text)`. Reminders that came due while VoiceOS wasn't running are
announced as missed when it starts.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable


@dataclass
class Item:
    due: float           # epoch seconds
    kind: str            # "timer" | "reminder"
    text: str = ""       # what to remind about
    label: str = ""      # "10 minute" for timers


def say_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    parts = []
    for n, unit in ((h, "hour"), (m, "minute"), (s, "second")):
        if n:
            parts.append(f"{n} {unit}{'s' if n != 1 else ''}")
    if not parts:
        return "0 seconds"
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def say_clock(ts: float) -> str:
    t = dt.datetime.fromtimestamp(ts)
    clock = t.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
    day = t.date() - dt.date.today()
    return clock + (" tomorrow" if day.days == 1 else "")


def next_clock_time(hour: int, minute: int, now: dt.datetime | None = None) -> float:
    """Epoch time of the next hour:minute (today if still ahead, otherwise tomorrow)."""
    now = now or dt.datetime.now()
    t = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if t <= now:
        t += dt.timedelta(days=1)
    return t.timestamp()


class Reminders:
    def __init__(self, on_fire: Callable[[str], None], path: Path | None = None):
        self.on_fire = on_fire
        self.path = path
        self.items: list[Item] = []
        self._cv = threading.Condition()
        self._thread: threading.Thread | None = None
        self._stop = False

    # --- storage -------------------------------------------------------------------
    def load(self, path: Path) -> list[Item]:
        """Use this file from now on; returns the reminders missed while VoiceOS was off."""
        self.path = path
        missed = []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            loaded = [Item(**d) for d in data]
        except (OSError, ValueError, TypeError):
            loaded = []
        now = time.time()
        with self._cv:
            for item in loaded:
                (missed if item.due < now - 5 else self.items).append(item)
            self.items.sort(key=lambda i: i.due)
            self._save()
            self._cv.notify_all()
        return missed

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps([asdict(i) for i in self.items], indent=1), encoding="utf-8")
        except OSError:
            pass

    # --- changes -------------------------------------------------------------------
    def add(self, item: Item) -> Item:
        with self._cv:
            self.items.append(item)
            self.items.sort(key=lambda i: i.due)
            self._save()
            self._cv.notify_all()
        return item

    def cancel(self, kind: str | None = None) -> int:
        with self._cv:
            keep = [i for i in self.items if kind and i.kind != kind]
            n = len(self.items) - len(keep)
            self.items = keep
            self._save()
            self._cv.notify_all()
        return n

    def pending(self) -> list[Item]:
        with self._cv:
            return list(self.items)

    @staticmethod
    def message(item: Item) -> str:
        if item.kind == "timer":
            return f"Your {item.label} timer is done." if item.label else "Your timer is done."
        return f"Reminder: {item.text}."

    # --- background thread ----------------------------------------------------------------
    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._loop, name="reminders", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()

    def _loop(self) -> None:
        while True:
            with self._cv:
                if self._stop:
                    return
                now = time.time()
                due = [i for i in self.items if i.due <= now]
                if not due:
                    wait = (self.items[0].due - now) if self.items else None
                    self._cv.wait(timeout=min(wait, 60) if wait is not None else 60)
                    continue
                self.items = [i for i in self.items if i.due > now]
                self._save()
            for item in due:
                try:
                    self.on_fire(self.message(item))
                except Exception as e:
                    print(f"⚠️  Reminder failed: {e}")
