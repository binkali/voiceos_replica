"""Entry point: `python -m voiceos`"""
from __future__ import annotations

import argparse
import sys

from . import config as config_mod
from .assistant import Assistant
from .commands import normalize
from .speaker import Speaker


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="voiceos", description="Voice assistant for macOS and Windows")
    ap.add_argument("--tray", action="store_true", help="run as a menu-bar / system-tray app")
    ap.add_argument("--text", action="store_true", help="type commands instead of speaking them")
    ap.add_argument("--mode", choices=config_mod.MODES, help="wake (default) | always | push")
    ap.add_argument("--wake-word", action="append", help="wake word (can repeat). Default: jarvis, big j, sniper, lj")
    ap.add_argument("--hotkey", help='push-to-talk hotkey, e.g. "<ctrl>+<alt>+<space>"')
    ap.add_argument("--engine", choices=("google", "whisper"), help="speech recognition engine")
    ap.add_argument("--offline", action="store_const", const="whisper", dest="engine",
                    help="same as --engine whisper")
    ap.add_argument("--whisper-model", help="tiny.en, base.en, small.en, … (default: base.en)")
    ap.add_argument("--lang", help="speech recognition language, e.g. en-US, de-DE")
    ap.add_argument("--voice", help="TTS voice name (macOS: `say -v ?` lists them)")
    ap.add_argument("--ai", choices=("ollama", "openrouter", "off"), help="AI fallback provider")
    ap.add_argument("--tts", choices=("elevenlabs", "system"), help="voice for replies")
    ap.add_argument("--mute", action="store_true", help="don't speak replies out loud")
    ap.add_argument("--no-sounds", action="store_true", help="no chimes")
    ap.add_argument("--dry-run", action="store_true", help="describe actions without performing them")
    ap.add_argument("--config", help=f"config file (default {config_mod.CONFIG_PATH})")
    ap.add_argument("--init-config", action="store_true", help="create the config file and print its path")
    ap.add_argument("--device", help="microphone device index or name (see --list-devices)")
    ap.add_argument("--list-devices", action="store_true", help="list audio devices and exit")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.list_devices:
        import sounddevice as sd
        print(sd.query_devices())
        return 0
    if args.init_config:
        print(config_mod.ensure_user_config())
        return 0

    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2
    # command-line flags win over the config file
    if args.mode:
        cfg.mode = args.mode
    if args.wake_word:
        cfg.wake_words = args.wake_word
    for flag, attr in (("hotkey", "hotkey"), ("engine", "engine"), ("whisper_model", "whisper_model"),
                       ("lang", "language"), ("voice", "voice")):
        if getattr(args, flag):
            setattr(cfg, attr, getattr(args, flag))
    if args.ai == "off":
        cfg.ai_enabled = False
    elif args.ai:
        cfg.ai_provider = args.ai
    if args.tts:
        cfg.tts_provider = args.tts
    if args.mute:
        cfg.speak_replies = False
    if args.no_sounds:
        cfg.sounds = False

    import os
    speaker = Speaker(enabled=cfg.speak_replies, voice=cfg.voice or None, provider=cfg.tts_provider,
                      eleven_key=os.environ.get("ELEVENLABS_API_KEY") or cfg.elevenlabs_api_key,
                      eleven_voice=cfg.elevenlabs_voice, eleven_model=cfg.elevenlabs_model)
    assistant = Assistant(cfg, dry_run=args.dry_run, say=speaker.say)
    if cfg.path:
        print(f"Config: {cfg.path} ({len(cfg.commands)} custom commands, "
              f"{len(cfg.instant)} instant answers)")
    voice = "ElevenLabs" if speaker.provider == "elevenlabs" and speaker.eleven_key else "system voice"
    print(f"AI: {assistant.describe_ai()} | voice: {voice} | wake words: {', '.join(cfg.wake_words)}")
    if cfg.ai_enabled and not assistant.ai:
        print("⚠️  No AI available: start Ollama (ollama serve) or add an OpenRouter key under [ai].")

    from . import pointer
    pointer.start_tracking()          # remembers mouse movement for "what is this" + circling
    assistant.start_background()      # startup research for instant answers, model warm-up

    if args.text:
        return run_text(assistant, speaker)

    from .engine import Engine
    from .listener import Listener
    from .stt import make_engine

    try:
        stt = make_engine(cfg.engine, cfg.language, cfg.whisper_model, hint_words=cfg.wake_words)
    except Exception as e:
        print(f"Could not start the {cfg.engine} speech engine: {e}", file=sys.stderr)
        return 1

    device = int(args.device) if args.device and args.device.isdigit() else args.device
    listener = Listener(device=device)
    print("Calibrating microphone, stay quiet for a second…")
    try:
        listener.calibrate()
    except Exception as e:
        print(f"Could not open the microphone: {e}", file=sys.stderr)
        if sys.platform == "darwin":
            print("macOS: allow your terminal app under System Settings → Privacy & Security → "
                  "Microphone.", file=sys.stderr)
        return 1

    engine = Engine(assistant, listener, stt, speaker, mode=cfg.mode, wake_words=cfg.wake_words,
                    sounds=cfg.sounds, follow_up_s=cfg.follow_up_seconds)

    if args.tray:
        from .tray import run_tray
        print("VoiceOS is in your menu bar / system tray.")
        run_tray(engine, cfg.hotkey, speaker)
        return 0

    return run_terminal(engine, cfg)


def run_text(assistant: Assistant, speaker: Speaker) -> int:
    print("VoiceOS (text mode). Type 'help' for commands, 'goodbye' to quit.")
    while assistant.running:
        try:
            line = input("you> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        reply = assistant.handle_text(line)
        if reply:
            speaker.say(reply)
        elif line.strip() and not assistant.cfg.match_custom(normalize(line)):
            print("   (didn't understand, try 'help')")
        assistant.run_after_reply()
    return 0


def run_terminal(engine, cfg) -> int:
    hotkeys = None
    try:
        from pynput import keyboard
        hotkeys = keyboard.GlobalHotKeys({cfg.hotkey: engine.trigger})
        hotkeys.start()
        hotkey_note = f", or press {cfg.hotkey} to talk"
    except Exception as e:
        print(f"⚠️  Hotkey {cfg.hotkey!r} not available: {e}")
        hotkey_note = ""

    wake = " / ".join(f'"{w}"' for w in cfg.wake_words)
    how = {"wake": f"Start commands with {wake}{hotkey_note}.",
           "always": f"Just say a command{hotkey_note}.",
           "push": f"Press {cfg.hotkey} to talk."}[cfg.mode]
    engine.speaker.say("Voice assistant ready.")
    print(f"Mode: {cfg.mode} ({cfg.engine} speech). {how} Say 'help' for commands, "
          "'goodbye' or Ctrl+C to quit.")
    try:
        engine.run()
    except KeyboardInterrupt:
        print("\nBye!")
    finally:
        if hotkeys:
            hotkeys.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
