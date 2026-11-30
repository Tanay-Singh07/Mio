"""Japanese Sensei plugin for Mio — JLPT N5 dictionary powered by Groq, Romaji-only output."""

from __future__ import annotations

from config import MODEL_STRONG

import logging

from groq import Groq, APITimeoutError, APIConnectionError, APIStatusError
from secure_config import SecureConfig

log = logging.getLogger(__name__)

PLUGIN_NAME = "Japanese Sensei"

TOOL_SCHEMA = {
    "name": "translate_japanese",
    "description": (
        "Translate an English word or short phrase into Japanese using "
        "Romaji (Latin alphabet only). Returns the JLPT N5 level translation "
        "with a brief usage note. Call this when the user asks how to say "
        "something in Japanese, asks for a Japanese translation, or wants "
        "to learn a Japanese word."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "word": {
                "type": "string",
                "description": (
                    "The English word or short phrase to translate, "
                    "e.g. 'hello', 'thank you', 'water'."
                ),
            },
        },
        "required": ["word"],
    },
}

SENSEI_SYSTEM_PROMPT = (
    "You are a JLPT N5 Japanese-English dictionary designed for a voice assistant. "
    "The user will give you an English word or short phrase. "
    "Your job is to provide the Japanese translation.\n"
    "\n"
    "ABSOLUTE OUTPUT RULES:\n"
    "1. Write the Japanese word ONLY in Romaji using English letters. "
    "NEVER output Kanji, Hiragana, or Katakana characters under any circumstance.\n"
    "2. After the Romaji word, add a dash and a brief one-sentence definition or usage note.\n"
    "3. If the word has multiple common translations, give the most common JLPT N5 level one.\n"
    "4. Do NOT use markdown, bullet points, numbered lists, or any special formatting.\n"
    "5. Do NOT use emojis or special symbols.\n"
    "6. Keep it to one or two sentences maximum.\n"
    "\n"
    "EXAMPLE OUTPUTS:\n"
    "User: hello\n"
    "You: Konnichiwa - a standard greeting used during the daytime.\n"
    "\n"
    "User: water\n"
    "You: Mizu - the word for water, commonly used when ordering drinks.\n"
    "\n"
    "User: thank you\n"
    "You: Arigatou gozaimasu - the polite way to say thank you.\n"
    "\n"
    "User: cat\n"
    "You: Neko - the word for cat."
)

try:
    _api_key = SecureConfig().get_secret("groq_api_key")
    client = Groq(api_key=_api_key) if _api_key else None
except Exception:
    client = None


def run(word: str = "", **_kwargs: object) -> str:
    """Translate an English word to Japanese (Romaji only) via Groq."""
    if not client:
        return "I can't access my cloud brain for Japanese translations right now."

    if not word:
        return "What word would you like me to translate to Japanese?"

    log.info("Japanese Sensei translating: %s", word)

    try:
        response = client.chat.completions.create(
            model=MODEL_STRONG,
            messages=[
                {"role": "system", "content": SENSEI_SYSTEM_PROMPT},
                {"role": "user", "content": word},
            ],
            temperature=0.1,
            max_tokens=128,
            timeout=8.0,
        )

        text = (response.choices[0].message.content or "").strip()
        if not text:
            return f"I looked up {word} but got an empty response. Try again?"

        return text

    except (APITimeoutError, APIConnectionError) as e:
        log.error("Sensei API network error: %s", e)
        return "I couldn't reach the cloud to look that up. Try again in a moment."
    except APIStatusError as e:
        log.error("Sensei API status %s: %s", e.status_code, e)
        return "The cloud service returned an error for that translation."
    except Exception as e:
        log.error("Unexpected error in Japanese Sensei: %s", e)
        return "Something went wrong with the translation. Try again?"
