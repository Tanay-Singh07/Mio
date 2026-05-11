"""Joke plugin for Mio — fetches a random joke via native tool calling."""

from __future__ import annotations

import requests

PLUGIN_NAME = "joke"

TOOL_SCHEMA = {
    "name": "tell_joke",
    "description": (
        "Fetch and tell a random joke to make the user laugh. "
        "Call this when the user asks for a joke, wants to hear something funny, "
        "or needs cheering up."
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}


def run(**_kwargs: object) -> str:
    """Fetch a random joke from the JokeAPI."""
    try:
        resp = requests.get(
            "https://v2.jokeapi.dev/joke/Any?type=single&safe-mode",
            timeout=5,
        )
        if resp.status_code == 200:
            data = resp.json()
            if data.get("joke"):
                return data["joke"]
        return "Hmm, I couldn't think of a joke right now."
    except requests.RequestException:
        return "I couldn't reach the joke service right now."
