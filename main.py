from __future__ import annotations

import logging
import time

import speech_recognition as sr

import config
import plugin_loader
from audio_engine import (
    listen_for_command,
    listen_for_wake_word,
    recognizer,
    shutdown_audio_engine,
    speak,
)
from chat import ChatSession, SendQueue
from config import MAX_HISTORY, SILENCE_TIMEOUT_COUNT
from intent_router import process_command
from monitor import BackgroundMonitor
from server import WebSocketHub
from summarizer import ConversationSummarizer


# --- LOGGING ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("mio")


# --- MAIN LOOP ---
def main() -> None:
    # 1. Check for keys
    missing_keys = config.setup()

    if missing_keys:
        # Use audio_engine directly to warn the user
        error_msg = f"Configuration required. Please check your terminal to set up: {', '.join(missing_keys)}"
        print(f"CRITICAL: {error_msg}")
        speak("I need your help with some setup in the terminal before I can start.")

        # Now it is safe to block because the user knows why
        from secure_config import SecureConfig
        SecureConfig().setup_wizard()

        # Re-run setup after wizard
        if config.setup():
            print("Setup failed again. Exiting.")
            return

    # Initialise thread-safe chat infrastructure.
    session = ChatSession(maxlen=MAX_HISTORY)
    session.restore(MAX_HISTORY)
    send_queue = SendQueue()

    # Discover plugins.
    plugins = plugin_loader.discover()
    log.info("Loaded %d plugin(s).", len(plugins))

    # Start background monitor (battery alerts, reminders, break suggestions).
    bg_monitor = BackgroundMonitor(speak)
    bg_monitor.start()

    # Start rolling conversation summarizer.
    summarizer = ConversationSummarizer()
    summarizer.start()

    # Start WebSocket hub for external clients (extensions, dashboards).
    ws_hub = WebSocketHub(session, send_queue)
    ws_hub.start()

    speak("System online.")

    # Recovery loop: re-acquire microphone only after hardware errors.
    while True:
        try:
            # Acquire microphone once per recovery cycle and keep it open.
            with sr.Microphone() as source:
                log.info("Calibrating microphone (2 seconds of silence please)...")
                recognizer.adjust_for_ambient_noise(source, duration=2)
                log.info("Calibration complete.")

                # Main listening loop: wake-word and command phases share one stream.
                while True:
                    # Phase 1: Wait for wake word.
                    print("\nListening for 'Hello'...", end="\r")
                    if not listen_for_wake_word(source):
                        continue

                    speak("Yes?")

                    # Phase 2: Continuous conversation.
                    silence_count = 0
                    while silence_count < SILENCE_TIMEOUT_COUNT:
                        print("Listening for command...")
                        command = listen_for_command(source)

                        if command is None:
                            silence_count += 1
                            if silence_count < SILENCE_TIMEOUT_COUNT:
                                log.info("Didn't catch that, still listening...")
                            continue

                        silence_count = 0
                        process_command(command, session, send_queue)

                    log.info("Going back to wake word mode.")
        except OSError as e:
            log.error("Microphone device lost, recovering: %s", e)
            time.sleep(1)
            continue


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nGoodbye!")
    finally:
        shutdown_audio_engine()
