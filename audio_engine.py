from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import time
from concurrent.futures import (
    CancelledError,
    ThreadPoolExecutor,
    TimeoutError as FutureTimeoutError,
)
from pathlib import Path

import edge_tts
import pygame
import speech_recognition as sr
from groq import (
    APITimeoutError,
    APIConnectionError,
    APIStatusError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
)

import config
from config import (
    STT_FUTURE_TIMEOUT_SECONDS,
    STT_MAX_WORKERS,
    STT_MODEL,
    STT_REQUEST_TIMEOUT_SECONDS,
    VOICE,
    WAKE_WORD,
)

log = logging.getLogger("mio")

# Common Whisper hallucinations on silence/static — case-insensitive match.
WHISPER_HALLUCINATIONS: frozenset[str] = frozenset({
    "thank you.",
    "thanks.",
    "thanks for watching.",
    "thanks for watching!",
    "thank you for watching.",
    "thank you for watching!",
    "you",
    "bye.",
    "bye!",
    "the end.",
    "...",
    "",
})

recognizer = sr.Recognizer()
_stt_executor = ThreadPoolExecutor(
    max_workers=STT_MAX_WORKERS,
    thread_name_prefix="mio-stt",
)

# Tune recognizer for ambient environments.
recognizer.energy_threshold = 300
recognizer.dynamic_energy_threshold = True

# Persistent event loop for async TTS (avoids creating/destroying loops).
_loop = asyncio.new_event_loop()

# Initialize pygame mixer - match Edge-TTS output: 24 kHz mono 16-bit.
# This avoids cracking from sample-rate mismatch.
pygame.mixer.init(frequency=24000, size=-16, channels=1, buffer=2048)


async def _speak_async(text: str, target_voice: str) -> None:
    """Generate and play audio using Edge-TTS with deterministic lock release."""
    temp_file = f"temp_voice_{int(time.time() * 1000)}.mp3"
    try:
        # 1. Generate the audio file
        communicate = edge_tts.Communicate(text, target_voice, rate="+5%", pitch="+2Hz")
        await communicate.save(temp_file)

        # 2. Play the audio
        pygame.mixer.music.load(temp_file)
        pygame.mixer.music.play()

        while pygame.mixer.music.get_busy():
            await asyncio.sleep(0.1)  # Use non-blocking sleep in async func

        # 3. CRITICAL: Force the mixer to release the temp_file handle
        pygame.mixer.music.unload()

    except Exception as e:
        log.error("Audio playback error: %s", e)
    finally:
        # 4. Immediate attempt at cleanup
        if os.path.exists(temp_file):
            for i in range(10):  # Increased retry range for Windows sensitivity
                try:
                    os.remove(temp_file)
                    break
                except PermissionError:
                    # If still locked, wait briefly.
                    # On the last attempt, log a warning instead of crashing.
                    if i == 9:
                        log.warning("Final attempt failed to delete locked file: %s", temp_file)
                    time.sleep(0.1)


def speak(text: str) -> None:
    """Speak text aloud via Edge-TTS (sync wrapper)."""

    # 1. Detect explicit Japanese language tags from the LLM
    if "[JA]" in text or "[/JA]" in text:
        target_voice = "ja-JP-NanamiNeural"
        # 2. Strip the functional tags so they aren't spoken aloud
        clean_text = text.replace("[JA]", "").replace("[/JA]", "").strip()
    else:
        target_voice = VOICE
        clean_text = text

    # Print the cleaned text to the console
    print(f"Mio: {clean_text}")

    # Send the cleaned text to the TTS loop
    _loop.run_until_complete(_speak_async(clean_text, target_voice))


def _cleanup_temp_audio_file(file_path: Path) -> None:
    """Best-effort temp file cleanup with logging for forensic visibility."""
    try:
        file_path.unlink(missing_ok=True)
    except PermissionError as exc:
        log.warning("Temp audio file is still locked (%s): %s", file_path, exc)
    except OSError as exc:
        log.warning("Failed to delete temp audio file (%s): %s", file_path, exc)


def _store_audio_for_transcription(audio: sr.AudioData) -> Path | None:
    """Persist microphone audio to WAV so the STT worker can process it safely."""
    temp_path = Path(tempfile.gettempdir()) / f"mio_stt_{int(time.time() * 1000)}.wav"
    try:
        temp_path.write_bytes(audio.get_wav_data())
        return temp_path
    except PermissionError as exc:
        log.error("Permission denied writing temp audio file (%s): %s", temp_path, exc)
        return None
    except OSError as exc:
        log.error("OS error writing temp audio file (%s): %s", temp_path, exc)
        return None


def transcribe_audio_groq(file_path: Path) -> str:
    """Transcribe a temporary WAV file using Groq Whisper."""
    try:
        with file_path.open("rb") as audio_file:
            transcription = config.stt_client.audio.transcriptions.create(
                file=audio_file,
                model=STT_MODEL,
                response_format="json",
                timeout=STT_REQUEST_TIMEOUT_SECONDS,
            )
        text = transcription.text.strip()
        if not text:
            log.warning("Groq STT returned empty text for %s", file_path.name)
            return ""

        # Filter Whisper hallucinations on silence/static.
        if text.lower() in WHISPER_HALLUCINATIONS:
            log.info("Filtered Whisper hallucination: '%s'", text)
            return ""

        return text
    except APITimeoutError as exc:
        log.error("Groq STT timeout for %s: %s", file_path.name, exc)
        return ""
    except AuthenticationError as exc:
        log.error("Groq STT authentication failed for %s: %s", file_path.name, exc)
        return ""
    except PermissionDeniedError as exc:
        log.error("Groq STT permission denied for %s: %s", file_path.name, exc)
        return ""
    except RateLimitError as exc:
        log.error("Groq STT rate limited for %s: %s", file_path.name, exc)
        return ""
    except APIConnectionError as exc:
        log.error("Groq STT network error for %s: %s", file_path.name, exc)
        return ""
    except APIStatusError as exc:
        log.error(
            "Groq STT API status %s for %s: %s",
            exc.status_code,
            file_path.name,
            exc,
        )
        return ""
    except (PermissionError, FileNotFoundError, OSError) as exc:
        log.error("Local audio file error for %s: %s", file_path, exc)
        return ""
    finally:
        _cleanup_temp_audio_file(file_path)


def transcribe_audio_non_blocking(audio: sr.AudioData, context: str) -> str:
    """Run STT in a worker thread so network I/O cannot stall the microphone loop."""
    temp_path = _store_audio_for_transcription(audio)
    if temp_path is None:
        return ""

    future = _stt_executor.submit(transcribe_audio_groq, temp_path)
    try:
        return future.result(timeout=STT_FUTURE_TIMEOUT_SECONDS)
    except FutureTimeoutError:
        log.error(
            "STT worker timeout in %s after %.1fs",
            context,
            STT_FUTURE_TIMEOUT_SECONDS,
        )
        if future.cancel():
            _cleanup_temp_audio_file(temp_path)
        return ""
    except CancelledError:
        log.warning("STT worker task cancelled in %s", context)
        _cleanup_temp_audio_file(temp_path)
        return ""
    except RuntimeError as exc:
        log.error("STT worker runtime error in %s: %s", context, exc)
        _cleanup_temp_audio_file(temp_path)
        return ""


def get_voice_confirmation() -> bool:
    """Listen for a yes/no voice confirmation after a destructive command."""
    try:
        with sr.Microphone() as source:
            audio = recognizer.listen(source, timeout=5, phrase_time_limit=3)
            text = transcribe_audio_non_blocking(audio, "confirmation").lower()
            if not text:
                return False
            log.info("Confirmation response: %s", text)
            return any(
                w in text
                for w in (
                    "yes",
                    "yeah",
                    "yep",
                    "sure",
                    "do it",
                    "go ahead",
                    "confirm",
                )
            )
    except sr.WaitTimeoutError:
        return False
    except OSError as e:
        log.error("Microphone error during confirmation: %s", e)
        return False


def listen_for_wake_word(source: sr.AudioSource) -> bool:
    """Listen for the wake word. Returns True if detected."""
    try:
        audio = recognizer.listen(source, timeout=5, phrase_time_limit=3)
        word = transcribe_audio_non_blocking(audio, "wake-word").lower()
        if not word:
            return False
        return WAKE_WORD in word
    except sr.WaitTimeoutError:
        return False
    except OSError as e:
        log.error("Microphone error during wake-word capture: %s", e)
        return False


def listen_for_command(source: sr.AudioSource) -> str | None:
    """Listen for a user command. Returns text or None on timeout/failure."""
    try:
        recognizer.adjust_for_ambient_noise(source, duration=0.3)
        audio = recognizer.listen(source, timeout=8, phrase_time_limit=10)
        command = transcribe_audio_non_blocking(audio, "command")
        if not command:
            return None
        log.info("You said: %s", command)
        return command
    except sr.WaitTimeoutError:
        return None
    except OSError as e:
        log.error("Microphone error during command capture: %s", e)
        return None


def shutdown_audio_engine() -> None:
    """Shutdown background audio resources gracefully."""
    _stt_executor.shutdown(wait=False, cancel_futures=True)
    pygame.mixer.quit()
