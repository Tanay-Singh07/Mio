"""Email drafting plugin for Mio — uses Groq 70B to parse requests into mailto: links.

The LLM calls this tool with a natural language email request.  The plugin
uses the 70B model to extract recipient, subject, and body, then opens the
user's default mail client with a pre-filled draft.
"""

from __future__ import annotations

from config import MODEL_STRONG

import json
import logging
import urllib.parse
import webbrowser

from groq import Groq, APITimeoutError, APIConnectionError
from secure_config import SecureConfig

log = logging.getLogger(__name__)

PLUGIN_NAME = "Email Assistant"

TOOL_SCHEMA = {
    "name": "draft_email",
    "description": (
        "Draft and open an email based on the user's request. "
        "Uses AI to extract the recipient, subject, and body, then opens "
        "the default mail client with a pre-filled draft ready to review and send."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "request": {
                "type": "string",
                "description": (
                    "The user's natural language email request, e.g. "
                    "'send an email to John about the meeting tomorrow'."
                ),
            },
        },
        "required": ["request"],
    },
}

# Initialize a local Groq client for the plugin
try:
    _api_key = SecureConfig().get_secret("groq_api_key")
    client = Groq(api_key=_api_key) if _api_key else None
except Exception:
    client = None


def run(request: str = "", **_kwargs: object) -> str:
    """Use the 70B model to parse an email request and open a drafted mailto link."""
    if not client:
        return "I can't access my cloud brain to write emails right now."

    if not request:
        return "I need to know what you'd like the email to say."

    log.info("Extracting email details using strong model...")

    system_prompt = (
        "You are an email parsing engine. Extract the recipient name, subject, and body "
        "from the user's spoken command. "
        "Respond ONLY with a valid JSON object matching this schema: "
        '{"recipient": "Name or empty", "subject": "Summarized subject", "body": "The exact message to send"}'
    )

    try:
        response = client.chat.completions.create(
            model=MODEL_STRONG,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": request},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
            timeout=8.0,
        )

        content = response.choices[0].message.content
        if not content:
            return "I got an empty response trying to draft that email. Please try again."

        result = json.loads(content)
        recipient = result.get("recipient", "")
        subject = result.get("subject", "Message from Mio")
        body = result.get("body", "")

        log.info("Parsed Email -> To: %s | Subject: %s", recipient, subject)

        encoded_subject = urllib.parse.quote(subject)
        encoded_body = urllib.parse.quote(body)

        # Leave the address blank so the user picks the contact in their mail client
        mailto_url = f"mailto:?subject={encoded_subject}&body={encoded_body}"
        webbrowser.open(mailto_url)

        if recipient:
            return f"I've drafted an email to {recipient}. It's ready for you to review and send."
        return "I've drafted the email. Just add the contact and hit send."

    except (APITimeoutError, APIConnectionError) as exc:
        log.error("Network error while parsing email: %s", exc)
        return "Sorry, I couldn't reach the cloud to draft that email."
    except json.JSONDecodeError as exc:
        log.error("Failed to parse JSON from strong model: %s", exc)
        return "I got confused trying to format the email. Please try again."
    except Exception as exc:
        log.error("Unexpected error in email plugin: %s", exc)
        return "Sorry, something went wrong while drafting the email."
