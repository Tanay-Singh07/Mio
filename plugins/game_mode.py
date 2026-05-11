"""Game Mode Optimizer plugin for Mio — kills memory-heavy background apps for gaming."""

from __future__ import annotations

import logging

import psutil

log = logging.getLogger(__name__)

PLUGIN_NAME = "Game Mode"

TOOL_SCHEMA = {
    "name": "activate_game_mode",
    "description": (
        "Activate game mode by terminating memory-heavy background applications "
        "(Discord, Spotify, Chrome) to free up resources for gaming. Call this "
        "when the user wants to optimize their PC for gaming or is about to "
        "start playing a game."
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}

# This tool kills processes — require user confirmation before executing.
REQUIRES_CONFIRMATION = True

# Processes to terminate — matched case-insensitively.
TARGETS: frozenset[str] = frozenset({
    "discord.exe",
    "spotify.exe",
    "chrome.exe",
})

# Seconds to wait for graceful shutdown before force-killing.
GRACEFUL_TIMEOUT: float = 3.0


def _kill_targets() -> tuple[list[str], list[str]]:
    """Terminate target processes. Returns (killed, failed) name lists."""
    killed: list[str] = []
    failed: list[str] = []
    procs: list[psutil.Process] = []

    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info["name"] or "").lower()
            if name in TARGETS:
                procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not procs:
        return killed, failed

    # Phase 1: ask nicely.
    for proc in procs:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    gone, alive = psutil.wait_procs(procs, timeout=GRACEFUL_TIMEOUT)
    for proc in gone:
        killed.append(proc.info.get("name", "unknown"))

    # Phase 2: force-kill stragglers.
    for proc in alive:
        name = proc.info.get("name", "unknown")
        try:
            proc.kill()
            proc.wait(timeout=2)
            killed.append(name)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
            failed.append(name)

    return killed, failed


def run(**_kwargs: object) -> str:
    """Activate game mode by terminating background memory hogs."""
    killed, failed = _kill_targets()

    if not killed and not failed:
        return "Game mode activated. No background apps were running. You are already good to go."

    if failed:
        names = ", ".join(sorted(set(failed)))
        return (
            f"Game mode activated, but I couldn't close {names}. "
            "They might need admin permissions. Everything else is clear."
        )

    return "Game mode activated. Background apps terminated. Ready to play."
