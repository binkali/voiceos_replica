# VoiceOS

A voice assistant for **macOS** and **Windows**. It opens and closes apps, opens websites, searches the web, and controls volume, brightness, music, screenshots, screen lock and sleep. You can add your own commands, and it can run offline.

## Setup

Requires Python 3.10+.

**macOS**
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m voiceos --tray        # menu-bar app
.venv/bin/python -m voiceos               # or in the terminal
```

**Windows (PowerShell)**
```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m voiceos --tray
```

### macOS permissions
Give these to the app you run it from (Terminal, iTerm, VS Code…) under System Settings → Privacy & Security:

| Permission | Needed for |
|---|---|
| Microphone | listening (asked automatically on first run) |
| Input Monitoring | the push-to-talk hotkey |
| Accessibility | "lock the screen" (without it, it just turns the display off) and media keys when Spotify/Music aren't running |
| Screen Recording | screenshots that show your windows, not just the wallpaper |

## How it listens

| Mode | Behaviour |
|---|---|
| `wake` (default) | Only acts on speech that starts with the wake word: "**Computer**, open Safari". Saying just "Computer" plays a chime and waits for the command. |
| `always` | Acts on every recognised command. |
| `push` | Only listens after you press the hotkey. |

The hotkey (**Ctrl+Alt+Space** by default) works in every mode and skips the wake word. Change the mode with `--mode`, in the config file, or from the tray menu.

### Speech engines
- `google` (default): free Google Web Speech. Needs internet.
- `whisper`: runs **offline** with whisper.cpp. Use `--offline` or set `engine = "whisper"`. It downloads the model once (~140 MB for `base.en`), and recognition then takes about 0.1 s per phrase on Apple Silicon. Use `--whisper-model small.en` for better accuracy or `tiny.en` for speed. Non-English languages use the multilingual models automatically.

## Commands

| Say… | What happens |
|---|---|
| "open Spotify" / "launch VS Code" | Launches the installed app (fuzzy-matched, so "chrome" finds Google Chrome) |
| "open YouTube" | Opens the site if no app with that name is installed |
| "close Chrome" / "quit Word" / "force quit Zoom" | Quits the app politely or kills it |
| "go to github dot com" | Opens any website |
| "search for X on YouTube" / "play X on YouTube" / "google X" | Web search (google, youtube, wikipedia, amazon, bing, duckduckgo, github, maps) |
| "volume up", "mute", "set volume to 40" | System volume |
| "brightness down", "set brightness to 70" | Built-in display brightness |
| "pause", "play", "next song", "previous track" | Media control (Spotify/Music directly, otherwise media keys) |
| "take a screenshot" | Saves to Desktop (macOS) or Pictures\Screenshots (Windows) |
| "lock the screen", "put the computer to sleep" | Lock / sleep |
| "what time is it", "what's the date" | Speaks the answer |
| "reload config", "help", "goodbye" | |

## Custom commands

Run `python -m voiceos --init-config` (or choose **Edit custom commands…** in the tray menu) to create `~/.voiceos/config.toml`. It contains all the settings plus examples:

```toml
[[commands]]
phrases = ["work mode", "start work"]
actions = ["open Visual Studio Code", "go to mail.google.com", "shell: open ~/Projects"]
say = "Work mode on."

[[commands]]
phrases = ["translate {text}"]          # {text} captures words
actions = ["go to translate.google.com/?sl=auto&tl=en&text={text}"]

[app_aliases]
editor = "Visual Studio Code"           # "open editor"

[sites]
"school portal" = "https://example.edu" # "go to school portal"
```

An action is anything you could say to the assistant, or `shell: …`, `wait: <seconds>`, or `say: …`. Say "reload config" after editing the file.

## Options
```
--tray                 menu-bar / system-tray app
--text                 type commands instead of speaking (for testing)
--mode wake|always|push
--wake-word WORD       (repeatable)
--hotkey KEYS          e.g. "<cmd>+<shift>+j"
--offline              use Whisper (same as --engine whisper)
--whisper-model NAME
--lang de-DE           recognition language
--voice NAME           TTS voice (macOS: `say -v ?`)
--mute / --no-sounds   no spoken replies / no chimes
--dry-run              print what would happen without doing it
--config PATH / --init-config
--list-devices / --device N
```

## Project layout
- `voiceos/engine.py`: the listening loop, modes, wake word and hotkey trigger
- `voiceos/listener.py`: microphone capture and phrase detection (`sounddevice`)
- `voiceos/stt.py`: Google and Whisper engines
- `voiceos/commands.py`: sentence → intent (pure regex, unit-tested)
- `voiceos/assistant.py`: runs intents and custom commands
- `voiceos/actions/`: `apps.py`, `web.py`, `system.py`, separate code for macOS and Windows
- `voiceos/tray.py`: menu-bar / tray icon (`pystray`) and global hotkey (`pynput`)
- `voiceos/config.py`, `voiceos/config.example.toml`: settings and custom commands

Windows notes: critical processes (explorer, svchost, …) are never killed. "set volume to N" is approximate. Brightness only works on laptop screens.

## Tests
```bash
.venv/bin/python -m unittest discover -s tests -t .
```
