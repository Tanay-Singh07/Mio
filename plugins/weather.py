"""Weather plugin for Mio — uses wttr.in (no API key required)."""

from __future__ import annotations

import requests

PLUGIN_NAME = "weather"

TOOL_SCHEMA = {
    "name": "get_weather",
    "description": (
        "Get the current weather conditions for a city. "
        "Returns temperature, humidity, and wind. "
        "If no city is given, auto-detects the user's location."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "city": {
                "type": "string",
                "description": "City name (e.g. 'Tokyo', 'New York'). Empty string for auto-detect.",
            },
        },
        "required": [],
    },
}


def run(city: str = "", **_kwargs: object) -> str:
    """Fetch current weather for a city, or auto-detect if none given."""
    try:
        url = f"https://wttr.in/{city}?format=%C+%t+%h+%w"
        resp = requests.get(url, timeout=5, headers={"User-Agent": "curl"})
        if resp.status_code == 200 and "Unknown" not in resp.text:
            return f"Weather in {city or 'your area'}: {resp.text.strip()}."
        return "I couldn't get the weather for that location."
    except requests.RequestException:
        return "I couldn't reach the weather service right now."
