from __future__ import annotations

import argparse
import logging
import time


# --- LOGGING ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("mio")


# --- MAIN LOOP ---
def main() -> None:
    import speech_recognition as sr

    import config
    import plugin_loader
    from audio_engine import get_voice_confirmation, listen_for_command, listen_for_wake_word, recognizer, speak
    from chat import ChatSession, SendQueue
    from config import MAX_HISTORY, SILENCE_TIMEOUT_COUNT
    from intent_router import process_command
    from monitor import BackgroundMonitor
    from permissions import ActionPermissions, ActionRequest
    from secure_config import SecureConfig
    from server import WebSocketHub
    from summarizer import ConversationSummarizer

    missing = config.setup()
    if missing:
        # Warn user via audio before dropping into blocking terminal input
        speak(f"Setup required. Please enter your keys in the terminal.")
        SecureConfig().setup_wizard()
        if config.setup():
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
                def confirm(action: ActionRequest) -> bool:
                    if not speak(f"{action.name}. {action.target}. Say yes to allow this once."):
                        return False
                    return get_voice_confirmation(source)

                access = ActionPermissions(confirm=confirm)
                log.info("Calibrating microphone (2 seconds of silence please)...")
                recognizer.adjust_for_ambient_noise(source, duration=2)
                log.info("Calibration complete.")

                # Main listening loop: wake-word and command phases share one stream.
                while True:
                    # Phase 1: Wait for wake word.
                    print(f"\nListening for '{config.WAKE_WORD}'...", end="\r")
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
                        reply = process_command(command, session, send_queue, permissions=access)
                        if reply:
                            speak(reply)

                    log.info("Going back to wake word mode.")
        except OSError as e:
            log.error("Microphone device lost, recovering: %s", e)
            time.sleep(1)
            continue


def cli() -> None:
    parser = argparse.ArgumentParser(description="Mio desktop assistant")
    parser.add_argument("--dashboard", action="store_true", help="Open the Windows chat dashboard")
    options = parser.parse_args()
    if options.dashboard:
        from dashboard import launch

        launch()
        return

    from audio_engine import shutdown_audio_engine

    try:
        main()
    except KeyboardInterrupt:
        print("\nGoodbye!")
    finally:
        shutdown_audio_engine()


if __name__ == "__main__":
    cli()
