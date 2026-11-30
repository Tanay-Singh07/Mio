from __future__ import annotations

import asyncio
import threading
from contextlib import nullcontext
import logging
import re
import tempfile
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

_playback_lock = threading.Lock()


async def _speak_async(text: str, target_voice: str) -> None:
    """Generate and play a reply using a temporary audio file."""
    if not pygame.mixer.get_init():
        pygame.mixer.init(frequency=24000, size=-16, channels=1, buffer=2048)
    with tempfile.TemporaryDirectory(prefix="mio-tts-") as directory:
        temp_file = str(Path(directory) / "reply.mp3")
        communicate = edge_tts.Communicate(text, target_voice, rate="+5%", pitch="+2Hz")
        await asyncio.wait_for(communicate.save(temp_file), timeout=20)
        pygame.mixer.music.load(temp_file)
        try:
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                await asyncio.sleep(0.1)
        finally:
            pygame.mixer.music.unload()


def speak(text: str) -> bool:
    """Deterministic tag-based language routing."""
    if "[JA]" in text or "[/JA]" in text:
        target_voice = "ja-JP-NanamiNeural"
        clean_text = text.replace("[JA]", "").replace("[/JA]", "").strip()
    else:
        target_voice = VOICE
        clean_text = text

    try:
        print(f"Mio: {clean_text}")
    except UnicodeEncodeError:
        # Some Windows terminals use a legacy code page. The speech service
        # and transcript still receive the complete Unicode reply.
        escaped = clean_text.encode("ascii", errors="backslashreplace").decode("ascii")
        print(f"Mio: {escaped}")

    try:
        with _playback_lock:
            asyncio.run(_speak_async(clean_text, target_voice))
        return True
    except Exception as exc:
        log.error("Audio playback error: %s", exc)
        return False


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
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="mio-stt-", suffix=".wav", delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(audio.get_wav_data())
        return temp_path
    except PermissionError as exc:
        log.error("Permission denied writing temp audio file (%s): %s", temp_path, exc)
    except OSError as exc:
        log.error("OS error writing temp audio file (%s): %s", temp_path, exc)
    if temp_path is not None:
        _cleanup_temp_audio_file(temp_path)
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


def get_voice_confirmation(source: sr.AudioSource | None = None) -> bool:
    """Listen for a yes/no voice confirmation after a destructive command."""
    try:
        with (sr.Microphone() if source is None else nullcontext(source)) as microphone:
            audio = recognizer.listen(microphone, timeout=8, phrase_time_limit=3)
            text = transcribe_audio_non_blocking(audio, "confirmation").lower()
            if not text:
                return False
            log.info("Confirmation response: %s", text)
            return text.strip(" .!?").strip() in {"yes", "yeah", "yep", "go ahead", "confirm", "haan", "han"}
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
        return config.WAKE_WORD in word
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
