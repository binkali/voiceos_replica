# VoiceOS

A voice assistant for **Linux** and **macOS**. It opens and closes apps, opens websites, searches the web, and controls volume, brightness, music, screenshots, screen lock and sleep. You can add your own commands. It also has an AI (Google Gemini, with just an API key) that answers questions from live Google results, answers prepared at startup, instant maths/conversions/world time/weather, timers and reminders, a memory for facts about you, clipboard and web-page summaries, dictation, a natural ElevenLabs voice, and "what is this?" for whatever the mouse points at. Without a key, the commands and quick answers still work.

> Using Windows? Use the [`windows-support`](https://github.com/binkali/voiceos_replica/tree/windows-support) branch: `git clone -b windows-support https://github.com/binkali/voiceos_replica.git`.

## Setup

Requires Python 3.11 or newer. For the AI you only need a free Gemini API key (see [Gemini](#gemini-api-key)).

### Linux (step by step)

Works on GNOME, KDE Plasma, XFCE, Cinnamon and others, on Wayland and X11 (tested on KDE Plasma 6 / Wayland and X11).

1. **Install the system packages.** The tray icon needs your distribution's own PyGObject (it isn't on PyPI as a ready-made package), and the microphone needs PortAudio:
   ```bash
   # Debian, Ubuntu, Mint, Kali, Pop!_OS
   sudo apt install git python3-venv python3-gi gir1.2-ayatanaappindicator3-0.1 libportaudio2 \
       speech-dispatcher xclip wl-clipboard playerctl libnotify-bin
   # Fedora
   sudo dnf install git python3-gobject libayatana-appindicator-gtk3 portaudio speech-dispatcher-utils \
       xclip wl-clipboard playerctl libnotify
   # Arch, Manjaro
   sudo pacman -S git python-gobject libayatana-appindicator portaudio speech-dispatcher \
       xclip wl-clipboard playerctl libnotify
   ```
   Optional, for "type …" (dictation): `xdotool` on X11; on Wayland `wtype` (Sway, Hyprland) or `ydotool` (GNOME, KDE; its `ydotoold` service must be running). `brightnessctl` makes brightness changes more reliable on some laptops. On **GNOME**, also turn on the "AppIndicator and KStatusNotifierItem Support" extension (Ubuntu has it on already) so the tray icon shows.
2. **Clone the repo and enter it:**
   ```bash
   git clone https://github.com/binkali/voiceos_replica.git
   cd voiceos_replica
   ```
3. **Create the virtual environment and install everything.** Use the system's `python3` and `--system-site-packages`, so the venv sees the PyGObject installed in step 1:
   ```bash
   python3 -m venv --system-site-packages .venv
   .venv/bin/python -m pip install --upgrade pip
   .venv/bin/python -m pip install -r requirements.txt
   ```
4. **Create your config and add your keys:**
   ```bash
   .venv/bin/python -m voiceos --init-config      # prints ~/.voiceos/config.toml
   nano ~/.voiceos/config.toml
   ```
   - `[ai]` → `gemini_api_key = "…"` (free key at <https://aistudio.google.com/apikey>)
   - `[speech]` → `elevenlabs_api_key = "…"` for the natural voice (optional; the key alone switches it on, even in older config files that still say `provider = "system"`; without a key the system voice, Speech Dispatcher, is used). `--doctor` tests the key and shows ElevenLabs' own error message if it's refused

   Or keep them in your desktop's keyring (GNOME Keyring / KWallet) instead of the file:
   `.venv/bin/python -m voiceos --set-key gemini` (and `--set-key elevenlabs`).
5. **Set up push-to-talk.** Wayland doesn't let apps watch the keyboard, so the hotkey is a shortcut in your desktop's own settings. Print the command for it:
   ```bash
   .venv/bin/python -m voiceos --print-shortcut
   ```
   - GNOME: Settings → Keyboard → View and Customize Shortcuts → Custom Shortcuts → **+**, paste the command, press e.g. Ctrl+Alt+Space.
   - KDE Plasma: System Settings → Keyboard → Shortcuts → Add New → Command or Script, paste the command, set the shortcut.
   - XFCE: Settings → Keyboard → Application Shortcuts → Add.

   Pressing it makes VoiceOS listen right away, exactly like the hotkey on a Mac. (On X11 you can use the `hotkey` from the config instead: `sudo apt install python3-dev && .venv/bin/python -m pip install pynput`.)
6. **Check everything:**
   ```bash
   .venv/bin/python -m voiceos --doctor
   ```
   It lists every helper program it found and what's missing.
7. **Run it:**
   ```bash
   .venv/bin/python -m voiceos --tray      # icon in the system tray / top bar
   .venv/bin/python -m voiceos             # or in the terminal
   .venv/bin/python -m voiceos --text      # or type instead of speaking, to try it out
   ```
   The first start downloads the Whisper speech model once (~470 MB). Say "Jarvis, what time is it?" or press your shortcut and speak.

**Start with your desktop:** create `~/.config/autostart/voiceos.desktop` (put your own path to the repo in it):
```ini
[Desktop Entry]
Type=Application
Name=VoiceOS
Exec=/home/YOU/voiceos_replica/.venv/bin/python -m voiceos --tray
Path=/home/YOU/voiceos_replica
X-GNOME-Autostart-enabled=true
```

**The microphone:** VoiceOS records and plays through PipeWire/PulseAudio, so it uses the microphone and speakers chosen in your sound settings. `--list-devices` and `--device N` pick another one.

To update later: `git pull`, then run the `pip install -r requirements.txt` line again.

### macOS
```bash
git clone https://github.com/binkali/voiceos_replica.git && cd voiceos_replica
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m voiceos --init-config   # then add your keys to ~/.voiceos/config.toml
.venv/bin/python -m voiceos --doctor
.venv/bin/python -m voiceos --tray          # menu-bar app (or without --tray in the terminal)
```

### macOS permissions
Give these to the app you run it from (Terminal, iTerm, VS Code…) under System Settings → Privacy & Security:

| Permission | Needed for |
|---|---|
| Microphone | listening (asked automatically on first run) |
| Input Monitoring | the push-to-talk hotkey |
| Accessibility | "what is this?" (reading what's under the mouse), "lock the screen" (without it, it just turns the display off), media keys when Spotify/Music aren't running |
| Input Monitoring | also: recording mouse movement, so circling something works |
| Screen Recording | screenshots that show your windows, not just the wallpaper; Gemini looking at what you point at |
| Automation | "summarize this page" asks Safari/Chrome for the current tab's address (macOS asks once) |

### What works where on Linux

| Feature | How on Linux |
|---|---|
| Open / close apps | the apps in your app menu (`.desktop` files, Flatpak and Snap included); closing asks the app to quit, "force quit" kills it. Parts of the desktop itself are never closed |
| Volume | `wpctl` (PipeWire), `pactl` (PulseAudio) or `amixer` |
| Brightness | laptop screens: `brightnessctl`, or the kernel's backlight through systemd-logind (no root needed) |
| Music | any MPRIS player (Spotify, VLC, Rhythmbox, YouTube in Firefox/Chrome…) via `playerctl` or D-Bus |
| Screenshot | your desktop's tool (Spectacle, GNOME Screenshot, grim, xfce4-screenshooter, scrot…), saved to Pictures/Screenshots |
| Lock / sleep | `loginctl lock-session` / `systemctl suspend` |
| Notifications, clipboard | `notify-send` (or D-Bus), `wl-paste` / `xclip` / `xsel` |
| "Summarize this page" | Firefox: read from its session file (even on Wayland; it is saved every 15 s, so a tab you opened a moment ago may be missed). Other browsers on X11: the address bar is copied with `xdotool`. Otherwise: copy the page address (Ctrl+L, Ctrl+C) and ask |
| "What is this?" | the highlighted text, the front window (X11), and, with Gemini, a screenshot of the spot under the mouse (X11) or of the whole screen (Wayland, which doesn't share the mouse position). Circling with the mouse works on X11 |
| Hotkey | a desktop keyboard shortcut running `--trigger` (see step 5) |

## How it listens

| Mode | Behaviour |
|---|---|
| `wake` (default) | Only acts on speech that starts with a wake word: **Jarvis**, **Big J**, **Sniper** or **LJ** ("Jarvis, open Safari"). Saying just "Jarvis" plays a chime and waits for the command. |
| `always` | Acts on every recognised command. |
| `push` | Only listens after you press the hotkey. |

Spoken letters are understood however speech recognition writes them: "LJ" also matches "L.J.", "L J" and "el jay", and "Big J" matches "Big Jay". Change the wake words with `wake_word = [...]` in the config. The first one is also the assistant's name.

The hotkey (**Ctrl+Alt+Space** by default; on Linux the desktop shortcut from [step 5](#linux-step-by-step)) works in every mode and skips the wake word. Change the mode with `--mode`, in the config file, or from the tray menu.

### Speech engines
- `whisper` (default): runs **offline** with whisper.cpp. It downloads the model once (~470 MB for `small.en`), and recognition then takes about 0.5 s per phrase on Apple Silicon. In tests it recognised all four wake words every time. Use `--whisper-model base.en` for speed (it misses about a third of the wake words). Non-English languages use the multilingual models automatically.
- `google`: free Google Web Speech (`--engine google`), needs internet. It often drops "Jarvis" from its best guess, so VoiceOS picks an alternative transcription that contains a wake word when there is one. Saying only "Jarvis" usually isn't recognised.

## Gemini (API key)

The AI is Google Gemini; all it needs is an API key. **You can add the key at any time.** Until there is one, the AI is off (commands and quick answers still work) and VoiceOS prints how to add it.

1. Get a free key at <https://aistudio.google.com/apikey>.
2. Put it in **one** of these places:
   - `gemini_api_key = "…"` under `[ai]` in `~/.voiceos/config.toml`
   - the `GEMINI_API_KEY` environment variable
   - your OS keychain: `python -m voiceos --set-key gemini` (asks for the key; needs `pip install keyring`)
3. Say "reload config" (or restart VoiceOS).

What Gemini adds:
- **Answers with Google Search in one request.** Questions skip the planning step and go straight to Gemini's built-in Google Search grounding. The answer is **streamed**, so the first sentence is spoken while the rest is still being written (typically about 1–2 s to the first word).
- **Function calling:** commands come back as typed function calls, not text to parse (`gemini_function_calling`).
- **It hears you:** the recording is sent along with the transcript, so words Whisper misheard don't matter (`gemini_audio`).
- **It sees:** "what is this?" also sends a screenshot of the spot under the mouse (`gemini_vision`; macOS asks for Screen Recording permission).
- Settings: `gemini_model` and `gemini_thinking` (smarter on hard questions, but slower). The default `gemini_model = "auto"` picks the newest stable Flash model your key may use. If a fixed model name stops working because Google retired it, VoiceOS switches to the best available model by itself and tells you. `--doctor` sends a real test request and shows which model answers.

## AI fallback

When the built-in commands don't understand you, Gemini takes over:
- "**Jarvis**, open my email and look for cheap flights to Rome" → opens Mail and searches Google
- "open something I can write notes in" → opens Notes
- "who won the World Cup final?" → searches the web and speaks a short answer

- **Web search:** Gemini answers questions with its built-in Google Search, in the same request (`web_search`).
- **When it's used:** only when the built-in commands fail, and only when you clearly spoke to the assistant (wake word, hotkey or typed). Several plain commands joined with "and" ("open YouTube and play lofi, then turn the volume down") run directly without the AI.
- **Fast answers:** questions go straight to a Google-backed answer without a planning request, and the connection to Gemini is kept open between requests. "Let me check." is spoken at once while it looks something up (`filler_phrase`).
- **Repeated questions:** answers are cached for a time that depends on the question: scores, prices and anything about "now" for 2 minutes, dated facts for 15 minutes, general knowledge for a day.
- **Risky actions:** if the AI wants to lock, sleep or force quit and you didn't say so yourself, it asks "Should I…?" first and listens for yes or no (`confirm_risky`).
- **What it can do:** the AI can't do anything you couldn't do by voice. It answers with plain commands ("open Notes", "search for X on google"), and the normal command handler runs them. It can't run shell commands, and it can't stop or reconfigure the assistant.
- **Settings:** under `[ai]` in the config (`gemini_*`, `web_search`, `enabled`), `--ai gemini|off`, or **AI → Use Gemini** in the tray menu.

## Quick answers (no AI)

These are answered right away, from this computer or one small free web service:

| Say… | Answer |
|---|---|
| "what's 15 percent of 80", "what is 12 times 7", "square root of 144" | maths |
| "convert 5 miles to km", "how many ounces in a pound", "100 fahrenheit in celsius" | units |
| "100 dollars in euros", "exchange rate of pounds to yen" | currency (open.er-api.com) |
| "what time is it in Tokyo" | world time (offline) |
| "weather in Paris", "will it rain tomorrow", "do I need an umbrella" | weather anywhere (wttr.in) |
| "who is Taylor Swift", "what is a black hole" | Wikipedia's first sentences (only when Gemini isn't in use, since Gemini answers these better) |

Speech that wasn't addressed to the assistant only gets the offline answers. Turn quick answers off with `quick_answers = false`.

## Timers, reminders, memory, clipboard, pages, typing

| Say… | What happens |
|---|---|
| "set a timer for 10 minutes", "set a 5 minute timer" | Speaks and shows a notification when it's done |
| "remind me in 20 minutes to call mom", "remind me to stretch at 5 pm" | Reminders are saved in `~/.voiceos/reminders.json` and survive a restart (missed ones are listed at startup) |
| "how much time is left", "cancel my timers" | |
| "remember that my gym is FitX on Main Street" | Saved in `~/.voiceos/memory.json` and given to the AI, so "open my gym's website" works |
| "what do you remember", "forget about my gym", "forget everything" | |
| "summarize what I copied", "translate my clipboard to Spanish", "proofread my clipboard", "read my clipboard" | Works on the clipboard text |
| "summarize this page", "what is this page about" | Downloads the page in the front browser tab and summarizes it |
| "type Hello world" | Types the words into the focused app |

## Conversation, barge-in, timings

- **Follow-ups without the wake word:** after a reply, the assistant listens for `conversation_seconds` (4 s) more, so "and tomorrow?" works. Set it to 0 to turn this off.
- **Interrupting:** press the hotkey while it's talking and it stops and listens.
- **End-of-speech detection:** a 1.2 s pause means you've finished talking (`end_of_speech_seconds`; raise it if you still get cut off). If what you said sounds unfinished ("open the…", "and…", "um"), it keeps listening up to `wait_for_more_seconds` (2.5 s) for the rest before answering. With `webrtcvad-wheels` installed, a voice detector ignores noise when deciding this.
- **Timings:** `--timings` (or `show_timings = true`) prints how long speech recognition took and when the first word was spoken.

## Instant answers (startup research)

At startup the assistant researches certain phrases in the background and refreshes them every 30 minutes, so they're answered instantly:
- "what's the weather" → current weather for where you are (or a `location` you set)
- "news" / "what's new" → the three main headlines, summarised by the AI

Add your own under `[[instant]]` in the config: `source = "weather"`, `source = "news"` (optionally with a topic `query`), or any web-search `query` you want summarised.

## What is this? (mouse pointer)

Point at something, or **circle it with the mouse**, and ask "what is this?", "what font is this?", "where does this link go?", "explain the highlighted text"… No image recognition is involved:
1. **Screen element:** the OS accessibility API says what's under the pointer: its text, its role (heading, link, button, image), its link target, and in browsers the page's URL. If you just drew a loop with the mouse, every element inside it is read. Highlighted text is included.
2. **Source code:** the page's HTML and CSS are downloaded and checked for title, description, site name, language, CMS, and the fonts used. The hovered element is looked up in the source to get its tag, CSS classes and font.
3. The AI turns those facts into a short spoken answer. Without an AI, a plain answer is built from them.

Works in Firefox, Safari and Chromium browsers (and native apps, for the element part). Pages that build their content with JavaScript, or show you another language because you're logged in, may only partly match their source. The on-screen facts still come through.

## Voice

Replies are spoken by **ElevenLabs** (with `[speech] provider = "auto"`, the default, as soon as you add your key in `elevenlabs_api_key` under `[speech]` in `~/.voiceos/config.toml`, the `ELEVENLABS_API_KEY` variable, or `python -m voiceos --set-key elevenlabs`; or `--tts elevenlabs`) or by the built-in OS voice (when no key is set, or with `--tts system`). ElevenLabs uses the fast `eleven_flash_v2_5` model and the "George" voice; change it with `elevenlabs_voice`. Replies under 120 characters are cached in `~/.voiceos/tts_cache`, so repeated phrases only use credits once. If the credits run out or you're offline, the system voice takes over automatically.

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
| "take a screenshot" | Saves to Desktop (macOS) or Pictures/Screenshots (Linux) |
| "lock the screen", "put the computer to sleep" | Lock / sleep |
| "play some lofi music" / "put on Taylor Swift" | Finds it on YouTube |
| "what is this?", "what font is this?", "explain the highlighted text" | Explains what the mouse points at or circled |
| "what's the weather", "news" | Instant answers prepared at startup |
| "what time is it", "what's the date" | Speaks the answer |
| timers, reminders, memory, clipboard, "summarize this page", "type …" | See above |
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
--voice NAME           system TTS voice (macOS: `say -v ?`, Linux: `spd-say -L`)
--ai gemini|off
--set-key gemini       save an API key in the OS keychain (also: elevenlabs)
--doctor               check microphone, permissions, helper programs, AI keys and web access
--trigger              make the running VoiceOS listen now (for a desktop keyboard shortcut)
--print-shortcut       print the command line for that shortcut
--timings              print how long each step of a reply took
--tts elevenlabs|system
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
- `voiceos/assistant.py`: runs intents and custom commands, and hands everything else to the AI
- `voiceos/ai.py`: the Gemini AI (grounded and streamed answers, function calling, audio, vision)
- `voiceos/net.py`: keep-alive HTTP connections and server-sent-event streaming
- `voiceos/keys.py`: API keys from environment variables, config or the OS keychain
- `voiceos/quick.py`: answers without AI (maths, units, currency, world time, weather, Wikipedia)
- `voiceos/reminders.py`, `voiceos/memory.py`: timers/reminders and remembered facts
- `voiceos/doctor.py`: `--doctor` self-check
- `voiceos/websearch.py`: free web search (sources race each other), news, weather, exchange rates
- `voiceos/instant.py`: startup research for instant answers
- `voiceos/pointer.py`: "what is this?": mouse path, accessibility elements, page source analysis
- `voiceos/speaker.py`: ElevenLabs and system voices
- `voiceos/actions/`: `apps.py`, `web.py`, `system.py`, `desktop.py` (clipboard, typing, notifications), separate code for Linux and macOS (and Windows, kept for the `windows-support` branch)
- `voiceos/linuxsupport.py`: Linux helpers: Wayland/X11, sound server, D-Bus, screenshots, mouse and front window on X11
- `voiceos/trigger.py`: global hotkey (`pynput`) and `--trigger` for desktop keyboard shortcuts
- `voiceos/tray.py`: menu-bar / tray icon (`pystray`)
- `voiceos/config.py`, `voiceos/config.example.toml`: settings and custom commands

Linux notes: brightness only works on laptop screens. Parts of the desktop (the shell, the window manager, the sound server) are never closed.

## Tests
```bash
.venv/bin/python -m unittest discover -s tests -t .
```
