"""One-request authorization for Mio's PC actions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable


class ActionDenied(Exception):
    """An action was declined before its handler ran."""


LOCAL_ACTION_REQUIRED = "Use the Mio dashboard or wake-word mode for PC actions."


@dataclass(frozen=True)
class ActionRequest:
    name: str
    target: str


@dataclass(frozen=True)
class ActionPermissions:
    confirm: Callable[[ActionRequest], bool] | None = None
    cancelled: Callable[[], bool] = lambda: False

    def run(
        self, name: str, target: str, execute: Callable[[], str], *, basic: bool = False,
    ) -> str:
        if self.cancelled():
            raise ActionDenied("Action cancelled.")
        if self.confirm is None:
            raise ActionDenied(LOCAL_ACTION_REQUIRED)
        if not basic and not self.confirm(ActionRequest(name, target)):
            raise ActionDenied("Action cancelled.")
        if self.cancelled():
            raise ActionDenied("Action cancelled.")
        return execute()


@dataclass(frozen=True)
class BasicCommand:
    action: str
    target: str


def basic_command(command: str) -> BasicCommand | None:
    """Recognize explicit local commands, without asking a model to infer consent."""
    command = command.strip().rstrip(".!?").strip()
    command = re.sub(r"^please\s+|\s+please$", "", command, flags=re.IGNORECASE)
    command = command.replace("\u2011", "-").replace("\u2013", "-")
    normalized = " ".join(command.casefold().split())
    for device, label in ((r"wi[ -]?fi", "wifi"), ("bluetooth", "bluetooth")):
        match = re.fullmatch(
            rf"(?:(?:turn|switch) )?(?:(on|off) (?:the )?{device}|"
            rf"(?:the )?{device} (on|off|band|chalu)(?: karo)?)",
            normalized,
        )
        if match:
            state = next(state for state in match.groups() if state)
            return BasicCommand(label, {"band": "off", "chalu": "on"}.get(state, state))
        if re.fullmatch(rf"toggle (?:the )?{device}", normalized):
            return BasicCommand(label, "toggle")

    for pattern, action in (
        (r"(?:turn (?:the )?)?volume up|(?:increase|raise) (?:the )?volume|(?:volume|awaaz) badha(?:o| do)", "volume_up"),
        (r"(?:turn (?:the )?)?volume down|(?:decrease|lower) (?:the )?volume|(?:volume|awaaz) kam karo", "volume_down"),
        (r"mute(?: (?:the )?volume)?", "mute"),
        (r"unmute(?: (?:the )?volume)?", "unmute"),
        (r"open youtube|youtube (?:open karo|kholo)", "youtube"),
    ):
        if re.fullmatch(pattern, normalized):
            return BasicCommand(action, "")

    search = re.fullmatch(r"(?:search(?: the web)?(?: for)?|google|look up)\s+(.+)", command, re.IGNORECASE)
    if search:
        return BasicCommand("search", search[1])
    hinglish_song = re.fullmatch(r"(.+?)\s+(?:song\s+)?(?:play|baja) karo", command, re.IGNORECASE)
    if hinglish_song and not normalized.startswith("play "):
        return BasicCommand("song", hinglish_song[1])
    song = re.fullmatch(r"play\s+(.+?)(?:\s+on youtube)?", command, re.IGNORECASE)
    if song and not re.match(r"(?:a game|games|chess|with\b|a role\b)", song[1], re.IGNORECASE):
        return BasicCommand("song", song[1])
    return None


CONVERSATION_TOOLS = frozenset({
    "check_deadlines", "deep_think", "get_weather", "tell_joke", "translate_japanese",
})

PC_TOOLS = {
    "activate_focus_mode": (
        "Activate focus mode", "Mute audio, open the IDE, and close Discord, Slack, Steam, Spotify, Telegram, WhatsApp and Teams.",
    ),
    "activate_game_mode": ("Activate game mode", "Close Discord, Spotify and Chrome."),
    "analyze_screen": ("Analyze the screen", "Capture the current screen and send it to the configured vision service"),
    "draft_email": ("Open an email draft", "Use the request to generate a draft and open it in the default mail app"),
    "launch_app": ("Open an application", ""),
    "read_document": ("Read a local document", "Send its text to Groq for a summary"),
}


def run_tool_action(
    name: str, target: str, execute: Callable[[], str], permissions: ActionPermissions,
    *, requires_confirmation: bool = False,
) -> str:
    if name in CONVERSATION_TOOLS and not requires_confirmation:
        return execute()
    if name not in PC_TOOLS:
        raise ActionDenied("Mio has no permission definition for that tool.")
    label, effect = PC_TOOLS[name]
    detail = "\n".join(part for part in (target, effect) if part)
    return permissions.run(label, detail, execute)
