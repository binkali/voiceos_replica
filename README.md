# VoiceOS

A voice assistant for **macOS** and **Windows**. It opens and closes apps, opens websites, searches the web, and controls volume, brightness, music, screenshots, screen lock and sleep. You can add your own commands. It also has an AI (Google Gemini with an API key, or a local model) that answers questions from live web results, answers prepared at startup, instant maths/conversions/world time/weather, timers and reminders, a memory for facts about you, clipboard and web-page summaries, dictation, a natural ElevenLabs voice, and "what is this?" for whatever the mouse points at. It can run fully offline.

## Setup

Requires Python 3.10+. For the local AI, install [Ollama](https://ollama.com) and the model:
```bash
brew install ollama && brew services start ollama      # Windows: installer from ollama.com
ollama pull gemma3:4b                                   # ~3.3 GB
```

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
| Accessibility | "what is this?" (reading what's under the mouse), "lock the screen" (without it, it just turns the display off), media keys when Spotify/Music aren't running |
| Input Monitoring | also: recording mouse movement, so circling something works |
| Screen Recording | screenshots that show your windows, not just the wallpaper; Gemini looking at what you point at |
| Automation | "summarize this page" asks Safari/Chrome for the current tab's address (macOS asks once) |

## How it listens

| Mode | Behaviour |
|---|---|
| `wake` (default) | Only acts on speech that starts with a wake word: **Jarvis**, **Big J**, **Sniper** or **LJ** ("Jarvis, open Safari"). Saying just "Jarvis" plays a chime and waits for the command. |
| `always` | Acts on every recognised command. |
| `push` | Only listens after you press the hotkey. |

Spoken letters are understood however speech recognition writes them: "LJ" also matches "L.J.", "L J" and "el jay", and "Big J" matches "Big Jay". Change the wake words with `wake_word = [...]` in the config. The first one is also the assistant's name.

The hotkey (**Ctrl+Alt+Space** by default) works in every mode and skips the wake word. Change the mode with `--mode`, in the config file, or from the tray menu.

### Speech engines
- `whisper` (default): runs **offline** with whisper.cpp. It downloads the model once (~470 MB for `small.en`), and recognition then takes about 0.5 s per phrase on Apple Silicon. In tests it recognised all four wake words every time. Use `--whisper-model base.en` for speed (it misses about a third of the wake words). Non-English languages use the multilingual models automatically.
- `google`: free Google Web Speech (`--engine google`), needs internet. It often drops "Jarvis" from its best guess, so VoiceOS picks an alternative transcription that contains a wake word when there is one. Saying only "Jarvis" usually isn't recognised.

## Gemini (API key)

Gemini is the fastest and smartest backend. **You can add the key at any time.** Until there is one, VoiceOS uses Ollama or OpenRouter and prints how to add it.

1. Get a free key at <https://aistudio.google.com/apikey>.
2. Put it in **one** of these places:
   - `gemini_api_key = "…"` under `[ai]` in `~/.voiceos/config.toml`
   - the `GEMINI_API_KEY` environment variable
   - your OS keychain: `python -m voiceos --set-key gemini` (asks for the key; needs `pip install keyring`)
3. Set `provider = "gemini"` under `[ai]` (or pick **AI → Gemini** in the tray menu), then say "reload config".

What Gemini adds:
- **Answers with Google Search in one request.** Questions skip the planning step and go straight to Gemini's built-in Google Search grounding. The answer is **streamed**, so the first sentence is spoken while the rest is still being written (typically about 1–2 s to the first word).
- **Function calling:** commands come back as typed function calls, not text to parse (`gemini_function_calling`).
- **It hears you:** the recording is sent along with the transcript, so words Whisper misheard don't matter (`gemini_audio`).
- **It sees:** "what is this?" also sends a screenshot of the spot under the mouse (`gemini_vision`; macOS asks for Screen Recording permission).
- Settings: `gemini_model` (default `gemini-2.5-flash`; `gemini-2.5-flash-lite` is even faster) and `gemini_thinking` (smarter on hard questions, but slower).

## AI fallback

When the built-in commands don't understand you, an AI takes over:
- "**Jarvis**, open my email and look for cheap flights to Rome" → opens Mail and searches Google
- "open something I can write notes in" → opens Notes
- "who won the World Cup final?" → searches the web and speaks a short answer

| Provider | |
|---|---|
| `gemini` | Google Gemini with an API key (see above). About 1–2 s, with live Google Search results. |
| `ollama` (default) | Local model (`gemma3:4b`): free, unlimited, private. About 1 s per reply on Apple Silicon, plus 2–5 s when it searches the web. |
| `openrouter` | OpenRouter's free `~recursive/flint-latest:free` (50 requests/day, 5–10 s). Also used automatically if Ollama isn't running and a key is set. |

- **Web search:** the AI looks up facts that change or are easy to get wrong (results, winners, prices, populations, current office holders, anything with a year). It uses free web search without a key, falling back to Wikipedia's article intros. The answer is then written from those results alone, in a short separate request, so even the small local model stays accurate.
- **When it's used:** only when the built-in commands fail, and only when you clearly spoke to the assistant (wake word, hotkey or typed). Several plain commands joined with "and" ("open YouTube and play lofi, then turn the volume down") run directly without the AI.
- **Fast answers:** questions about facts go straight to a web-backed answer without a planning request. Without Gemini, the web search starts while the model is still thinking. Search sources race each other with short timeouts, and connections to the AI are kept open between requests. "Let me check." is spoken at once while it looks something up (`filler_phrase`).
- **Repeated questions:** answers are cached for a time that depends on the question: scores, prices and anything about "now" for 2 minutes, dated facts for 15 minutes, general knowledge for a day.
- **Risky actions:** if the AI wants to lock, sleep or force quit and you didn't say so yourself, it asks "Should I…?" first and listens for yes or no (`confirm_risky`).
- **What it can do:** the AI can't do anything you couldn't do by voice. It answers with plain commands ("open Notes", "search for X on google"), and the normal command handler runs them. It can't run shell commands, and it can't stop or reconfigure the assistant.
- **Settings:** under `[ai]` in the config (`provider`, `gemini_*`, `ollama_model`, `web_search`, `api_key`), `--ai gemini|ollama|openrouter|off`, or the tray menu's **AI** submenu.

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
- **End-of-speech detection:** with `webrtcvad-wheels` installed, a voice detector decides when you've finished talking (0.6 s of silence instead of 0.8 s, and noise is ignored).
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

Replies are spoken by **ElevenLabs** (`[speech] provider = "elevenlabs"` plus `elevenlabs_api_key`, or `--tts elevenlabs`) or by the built-in OS voice (`"system"`). ElevenLabs uses the fast `eleven_flash_v2_5` model and the "George" voice; change it with `elevenlabs_voice`. Replies under 120 characters are cached in `~/.voiceos/tts_cache`, so repeated phrases only use credits once. If the credits run out or you're offline, the system voice takes over automatically.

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
--voice NAME           system TTS voice (macOS: `say -v ?`)
--ai gemini|ollama|openrouter|off
--set-key gemini       save an API key in the OS keychain (also: openrouter, elevenlabs)
--doctor               check microphone, permissions, AI keys and web access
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
- `voiceos/ai.py`: AI fallback (Gemini / Ollama / OpenRouter backends, grounded and streamed answers, web-search step)
- `voiceos/net.py`: keep-alive HTTP connections and server-sent-event streaming
- `voiceos/keys.py`: API keys from environment variables, config or the OS keychain
- `voiceos/quick.py`: answers without AI (maths, units, currency, world time, weather, Wikipedia)
- `voiceos/reminders.py`, `voiceos/memory.py`: timers/reminders and remembered facts
- `voiceos/doctor.py`: `--doctor` self-check
- `voiceos/websearch.py`: free web search (sources race each other), news, weather, exchange rates
- `voiceos/instant.py`: startup research for instant answers
- `voiceos/pointer.py`: "what is this?": mouse path, accessibility elements, page source analysis
- `voiceos/speaker.py`: ElevenLabs and system voices
- `voiceos/actions/`: `apps.py`, `web.py`, `system.py`, `desktop.py` (clipboard, typing, notifications), separate code for macOS and Windows
- `voiceos/tray.py`: menu-bar / tray icon (`pystray`) and global hotkey (`pynput`)
- `voiceos/config.py`, `voiceos/config.example.toml`: settings and custom commands

Windows notes: critical processes (explorer, svchost, …) are never killed. "set volume to N" is approximate. Brightness only works on laptop screens.

## Tests
```bash
.venv/bin/python -m unittest discover -s tests -t .
```
