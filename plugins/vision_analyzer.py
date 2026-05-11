"""Screen-Aware Assistant plugin for Mio — screenshots + Groq vision model for visual Q&A."""

from __future__ import annotations

import base64
import logging
import tempfile
import time
from pathlib import Path

import pyautogui
from groq import Groq, APITimeoutError, APIConnectionError, APIStatusError
from secure_config import SecureConfig

log = logging.getLogger(__name__)

PLUGIN_NAME = "Vision Analyzer"

TOOL_SCHEMA = {
    "name": "analyze_screen",
    "description": (
        "Take a screenshot of the user's screen and analyze it with a vision model. "
        "Can describe what's on screen, identify bugs in visible code, read text, "
        "or answer specific questions about the display. Call this when the user "
        "asks what's on their screen, wants screen help, or asks you to look at "
        "something they're seeing."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": (
                    "A specific question about the screen content, e.g. "
                    "'what error is showing?' or 'what app is open?'. "
                    "If empty, a general description of the screen is returned."
                ),
            },
        },
        "required": [],
    },
}

VISION_MODEL = "llama-3.2-11b-vision-preview"

try:
    _api_key = SecureConfig().get_secret("groq_api_key")
    client = Groq(api_key=_api_key) if _api_key else None
except Exception:
    client = None


def _take_screenshot() -> Path | None:
    """Capture the screen and save to a temp file. Returns the path or None on failure."""
    temp_path = Path(tempfile.gettempdir()) / f"mio_vision_{int(time.time() * 1000)}.png"
    try:
        screenshot = pyautogui.screenshot()
        screenshot.save(str(temp_path))
        return temp_path
    except OSError as e:
        log.error("Screenshot save error: %s", e)
        return None
    except Exception as e:
        log.error("Screenshot capture error: %s", e)
        return None


def _cleanup(path: Path) -> None:
    """Best-effort temp file deletion."""
    try:
        path.unlink(missing_ok=True)
    except OSError as e:
        log.warning("Failed to delete temp screenshot %s: %s", path, e)


def _encode_image(path: Path) -> str | None:
    """Read a screenshot file and return its base64-encoded string."""
    try:
        image_bytes = path.read_bytes()
        return base64.b64encode(image_bytes).decode("utf-8")
    except OSError as e:
        log.error("Failed to read screenshot for encoding: %s", e)
        return None


def run(question: str = "", **_kwargs: object) -> str:
    """Take a screenshot, send it to the vision model, and return a spoken analysis."""
    if not client:
        return "I can't access my cloud brain to analyze your screen right now."

    screenshot_path = _take_screenshot()
    if screenshot_path is None:
        return "I couldn't take a screenshot. Something went wrong with the display capture."

    try:
        image_b64 = _encode_image(screenshot_path)
        if image_b64 is None:
            return "I took a screenshot but couldn't process the image."

        user_prompt = question.strip() if question.strip() else (
            "Describe what you see on the screen and highlight anything notable."
        )
        log.info("Sending screenshot to vision model with prompt: %s", user_prompt[:80])

        response = client.chat.completions.create(
            model=VISION_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a visual assistant for a desktop voice assistant called Mio. "
                        "The user has taken a screenshot of their screen. "
                        "Describe what you see clearly and concisely in spoken English. "
                        "If there is code with errors, identify the bug. "
                        "If there is text, summarize it. "
                        "Keep your response under 4 sentences unless the user asks for detail. "
                        "Do not use markdown, bullet points, or emojis."
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/png;base64,{image_b64}",
                            },
                        },
                    ],
                },
            ],
            temperature=0.3,
            max_tokens=512,
            timeout=15.0,
        )

        analysis = (response.choices[0].message.content or "").strip()
        if not analysis:
            return "I looked at your screen but couldn't come up with anything to say."
        return analysis

    except (APITimeoutError, APIConnectionError) as e:
        log.error("Vision API network error: %s", e)
        return "I couldn't reach the cloud to analyze your screen."
    except APIStatusError as e:
        log.error("Vision API status %s: %s", e.status_code, e)
        if e.status_code == 400:
            return "The vision model couldn't process that screenshot. The image might be too large."
        return "The cloud service returned an error while analyzing your screen."
    except Exception as e:
        log.error("Unexpected error in vision analysis: %s", e)
        return "Something went wrong while analyzing your screen."
    finally:
        _cleanup(screenshot_path)
