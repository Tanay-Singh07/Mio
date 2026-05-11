"""Project and Deadline Tracker plugin for Mio — tracks days until key deadlines."""

from __future__ import annotations

import logging
from datetime import date

log = logging.getLogger(__name__)

PLUGIN_NAME = "Deadline Tracker"

TOOL_SCHEMA = {
    "name": "check_deadlines",
    "description": (
        "Check how many days remain until tracked project deadlines. "
        "Call this when the user asks about deadlines, due dates, "
        "how many days are left, or mentions a tracked event by name."
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}

# Active deadlines: (label, target date, daily reminder suffix).
DEADLINES: list[tuple[str, date, str]] = [
    (
        "Meta Hackathon submission",
        date(2026, 4, 8),
        "Don't forget to review your Data Structures and Algorithms today!",
    ),
]


def run(**_kwargs: object) -> str:
    """Report days remaining for tracked deadlines."""
    today = date.today()
    parts: list[str] = []

    for label, target, reminder in DEADLINES:
        delta = (target - today).days

        if delta > 0:
            parts.append(
                f"You have {delta} {'day' if delta == 1 else 'days'} left "
                f"until the {label}. {reminder}"
            )
        elif delta == 0:
            parts.append(f"The {label} is TODAY. Go crush it!")
        else:
            parts.append(f"The {label} was {abs(delta)} days ago. Hope it went well!")

    if not parts:
        return "I don't have any deadlines tracked right now."

    return " ".join(parts)
