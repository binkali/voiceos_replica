"""Entry point: `python -m voiceos`"""
from __future__ import annotations

import argparse
import sys
import time

from . import config as config_mod
from . import keys
from .assistant import Assistant
from .commands import is_yes, normalize
from .speaker import Speaker, choose_voice


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="voiceos", description="Voice assistant for Linux and macOS")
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
    ap.add_argument("--voice", help="TTS voice name (macOS: `say -v ?` lists them; Linux: `spd-say -L`)")
    ap.add_argument("--ai", choices=("gemini", "off"), help="turn the Gemini AI on or off")
    ap.add_argument("--tts", choices=("elevenlabs", "system"), help="voice for replies")
    ap.add_argument("--mute", action="store_true", help="don't speak replies out loud")
    ap.add_argument("--no-sounds", action="store_true", help="no chimes")
    ap.add_argument("--dry-run", action="store_true", help="describe actions without performing them")
    ap.add_argument("--config", help=f"config file (default {config_mod.CONFIG_PATH})")
    ap.add_argument("--init-config", action="store_true", help="create the config file and print its path")
    ap.add_argument("--device", help="microphone device index or name (see --list-devices)")
    ap.add_argument("--list-devices", action="store_true", help="list audio devices and exit")
    ap.add_argument("--timings", action="store_true", help="print how long each step of a reply took")
    ap.add_argument("--doctor", action="store_true", help="check microphone, permissions, AI and web access")
    ap.add_argument("--set-key", choices=keys.NAMES, metavar="{" + ",".join(keys.NAMES) + "}",
                    help="save an API key in the OS keychain (asks for it), e.g. --set-key gemini")
    ap.add_argument("--trigger", action="store_true",
                    help="make the running VoiceOS listen now, like the hotkey (bind it to a desktop shortcut)")
    ap.add_argument("--print-shortcut", action="store_true",
                    help="print the command to put in a desktop keyboard shortcut for push-to-talk")
    return ap


def set_key(name: str) -> int:
    import getpass
    try:
        value = getpass.getpass(f"Paste your {name} API key (input is hidden; empty removes it): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return 1
    try:
        keys.store(name, value)
    except RuntimeError as e:
        print(f"Couldn't save it: {e}.")
        print(f"Instead, put it in {config_mod.CONFIG_PATH} or set {keys.ENV_VARS[name][0]}.")
        return 1
    print(f"{'Saved' if value else 'Removed'} the {name} key in your keychain. "
          "Say 'reload config' (or restart VoiceOS) to use it.")
    return 0


def configure_voice(speaker: Speaker, cfg, forced_tts: str | None = None) -> str:
    """Point the speaker at ElevenLabs or the system voice; returns a hint for the user (or "")."""
    eleven_key = keys.get("elevenlabs", cfg.elevenlabs_api_key)
    provider, hint = choose_voice(forced_tts or cfg.tts_provider, eleven_key, forced=bool(forced_tts))
    speaker.configure(provider, eleven_key, cfg.elevenlabs_voice, cfg.elevenlabs_model)
    return hint


def main(argv: list[str] | None = None) -> int:
    from .winsupport import prepare_process
    prepare_process()
    args = build_parser().parse_args(argv)
    if sys.platform.startswith("linux") and not args.trigger and not args.set_key:
        from .linuxsupport import use_sound_server
        use_sound_server()  # PipeWire/PulseAudio, not a raw ALSA device

    if args.list_devices:
        import sounddevice as sd
        print(sd.query_devices())
        return 0
    if args.init_config:
        print(config_mod.ensure_user_config())
        return 0
    if args.set_key:
        return set_key(args.set_key)
    if args.print_shortcut:
        from .trigger import shortcut_command
        print(shortcut_command())
        return 0
    if args.trigger:
        from . import trigger
        if trigger.send("talk"):
            return 0
        print("VoiceOS isn't running (start it with `python -m voiceos` or `--tray` first).", file=sys.stderr)
        return 1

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
        cfg.ai_enabled = True
    if args.tts:
        cfg.tts_provider = args.tts
    if args.mute:
        cfg.speak_replies = False
    if args.no_sounds:
        cfg.sounds = False
    if args.timings:
        cfg.show_timings = True
    if args.doctor:
        from .doctor import run_doctor
        return run_doctor(cfg, args.device)

    speaker = Speaker(enabled=cfg.speak_replies, voice=cfg.voice or None)
    voice_hint = configure_voice(speaker, cfg, args.tts)
    assistant = Assistant(cfg, dry_run=args.dry_run, say=speaker.say)

    def reloaded(new_cfg) -> None:
        hint = configure_voice(speaker, new_cfg, args.tts)
        print(f"Voice: {'ElevenLabs' if speaker.uses_elevenlabs else 'system voice'}")
        if hint:
            print(f"⚠️  {hint}")
    assistant.on_reload = reloaded
    if cfg.path:
        print(f"Config: {cfg.path} ({len(cfg.commands)} custom commands, "
              f"{len(cfg.instant)} instant answers)")
    voice = "ElevenLabs" if speaker.uses_elevenlabs else "system voice"
    print(f"AI: {assistant.describe_ai()} | voice: {voice} | wake words: {', '.join(cfg.wake_words)}")
    note = assistant.ai_note()
    if note:
        print(f"⚠️  {note}")
    if voice_hint:
        print(f"⚠️  {voice_hint}")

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
    listener = Listener(silence_s=cfg.end_of_speech_seconds, max_phrase_s=cfg.max_phrase_seconds,
                        device=device, vad=cfg.vad)
    if cfg.vad and listener.vad is None:
        print("(Tip: pip install webrtcvad-wheels for faster, more reliable end-of-speech detection.)")
    print("Calibrating microphone, stay quiet for a second…")
    try:
        listener.calibrate()
    except Exception as e:
        print(f"Could not open the microphone: {e}", file=sys.stderr)
        if sys.platform == "darwin":
            print("macOS: allow your terminal app under System Settings → Privacy & Security → "
                  "Microphone.", file=sys.stderr)
        elif sys.platform.startswith("linux"):
            print("Linux: check that a microphone is connected and not muted (pavucontrol or your "
                  "sound settings), and that libportaudio2 is installed. `python -m voiceos "
                  "--list-devices` lists the devices; pick one with --device N.", file=sys.stderr)
        return 1

    engine = Engine(assistant, listener, stt, speaker, mode=cfg.mode, wake_words=cfg.wake_words,
                    sounds=cfg.sounds, follow_up_s=cfg.follow_up_seconds,
                    conversation_s=cfg.conversation_seconds, show_timings=cfg.show_timings,
                    filler=cfg.filler_phrase, wait_for_more_s=cfg.wait_for_more_seconds)

    if args.tray:
        try:
            from .tray import run_tray
        except Exception as e:  # Linux without a tray library or without a graphical session
            print(f"⚠️  The tray icon isn't available ({type(e).__name__}: {e}); running in the terminal "
                  "instead. `python -m voiceos --doctor` shows what to install.")
        else:
            print("VoiceOS is in your menu bar / system tray.")
            run_tray(engine, cfg.hotkey, speaker)
            return 0

    return run_terminal(engine, cfg)


def run_text(assistant: Assistant, speaker: Speaker) -> int:
    print("VoiceOS (text mode). Type 'help' for commands, 'goodbye' to quit.")
    assistant.speak_stream = speaker.say_async

    def confirm(question: str) -> bool:
        speaker.say(question)
        try:
            return is_yes(input("yes/no> "))
        except (EOFError, KeyboardInterrupt):
            return False
    assistant.confirm = confirm

    def searching(query: str) -> None:
        print(f"🔎 searching the web: {query}")
        if assistant.cfg.filler_phrase:
            speaker.say_async(assistant.cfg.filler_phrase)
    assistant.on_search = searching

    while assistant.running:
        try:
            line = input("you> ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        t0 = time.monotonic()
        reply = assistant.handle_text(line)
        t_reply = time.monotonic()
        if reply:
            speaker.say(reply)
        elif assistant.spoke_streaming:
            speaker.wait()
        elif line.strip() and not assistant.cfg.match_custom(normalize(line)):
            print("   (didn't understand, try 'help')")
        assistant.run_after_reply()
        if assistant.cfg.show_timings:
            first = speaker.last_audio_start - t0 if speaker.last_audio_start > t0 else t_reply - t0
            print(f"⏱  first word after {first:.2f} s · answer ready after {t_reply - t0:.2f} s")
    return 0


def run_terminal(engine, cfg) -> int:
    from . import trigger
    stop_hotkeys, how_to_talk = trigger.start(cfg.hotkey, engine.trigger)
    hotkey_note = f", or {how_to_talk} to talk" if how_to_talk else ""

    wake = " / ".join(f'"{w}"' for w in cfg.wake_words)
    how = {"wake": f"Start commands with {wake}{hotkey_note}.",
           "always": f"Just say a command{hotkey_note}.",
           "push": f"{(how_to_talk or 'press ' + cfg.hotkey).capitalize()} to talk."}[cfg.mode]
    engine.speaker.say("Voice assistant ready.")
    print(f"Mode: {cfg.mode} ({cfg.engine} speech). {how} Say 'help' for commands, "
          "'goodbye' or Ctrl+C to quit.")
    try:
        engine.run()
    except KeyboardInterrupt:
        print("\nBye!")
    finally:
        stop_hotkeys()
    return 0

if __name__ == "__main__":
    code = main()
    # Exit right away: background threads (instant-answer research, web searches) may still be
    # running, and waiting for them at shutdown can hang. Everything worth keeping is saved already.
    for stream in (sys.stdout, sys.stderr):  # None under pythonw.exe (no console)
        if stream is not None:
            stream.flush()
    import os
    os._exit(code or 0)
