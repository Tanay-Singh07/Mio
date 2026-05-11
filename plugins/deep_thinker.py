"""Deep Thinker plugin for Mio — routes complex questions to NVIDIA NIM 405B."""

from __future__ import annotations

import logging

from openai import APIConnectionError, APITimeoutError, OpenAI

from secure_config import get_secret

log = logging.getLogger(__name__)

PLUGIN_NAME = "Deep Thinker"

TOOL_SCHEMA = {
    "name": "deep_think",
    "description": (
        "Route a deeply complex software architecture, computer science, or "
        "hard analytical question to a more powerful reasoning model (NVIDIA "
        "Llama-3.1-405B). Use this when the user explicitly asks for deep "
        "analysis, says 'think hard about this', or poses a problem that "
        "requires expert-level reasoning beyond normal conversation."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "The complex question or problem to analyze deeply.",
            },
        },
        "required": ["question"],
    },
}

# Initialize the NVIDIA NIM client using the OpenAI SDK format
try:
    _nvidia_key = get_secret("nvidia_api_key")
    client = OpenAI(
        base_url="https://integrate.api.nvidia.com/v1",
        api_key=_nvidia_key,
    )
except Exception as e:
    log.warning("Could not initialize NVIDIA client: %s", e)
    _nvidia_key = None
    client = None


def run(question: str = "", **_kwargs: object) -> str:
    """Handle deeply complex queries via NVIDIA NIM."""
    if not client or not _nvidia_key:
        return "I can't access deep thinking right now because the NVIDIA API key is not configured yet."

    if not question:
        return "I need a question to think deeply about."

    log.info("Routing complex query to NVIDIA Llama-3.1-405B...")

    system_prompt = (
        "You are an elite software architect and computer science expert answering a voice query. "
        "You must return plain spoken text. Absolutely NO markdown, NO asterisks, NO code blocks. "
        "Keep the explanation concise, punchy, and conversational. Limit your response to 3 or 4 sentences."
    )

    try:
        response = client.chat.completions.create(
            model="meta/llama-3.1-405b-instruct",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": question},
            ],
            temperature=0.2,
            timeout=15.0,
        )
        text = response.choices[0].message.content
        return text if text else "I ran into a problem processing that complex question."

    except (APITimeoutError, APIConnectionError, TimeoutError, OSError) as e:
        log.error("NVIDIA API network error: %s", e)
        return "My deep thinking connection timed out. Let's try that again later."
    except Exception as e:
        log.error("Deep Thinker error: %s", e)
        return "I ran into a problem processing that complex question."
