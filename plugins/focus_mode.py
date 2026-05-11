"""Focus Mode plugin for Mio — kills distractions, mutes audio, launches IDE."""

from __future__ import annotations

import logging
import shutil
import subprocess

import psutil

log = logging.getLogger(__name__)

PLUGIN_NAME = "Focus Mode"

TOOL_SCHEMA = {
    "name": "activate_focus_mode",
    "description": (
        "Activate focus mode on the user's PC. Closes known distraction apps "
        "(Discord, Slack, Steam, Spotify, Telegram, WhatsApp, Teams), mutes "
        "system audio, and launches VS Code. Call this when the user wants to "
        "start deep work, study, or enter do-not-disturb mode."
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}

# This tool kills processes — require user confirmation before executing.
REQUIRES_CONFIRMATION = True

# Processes considered distractions — matched case-insensitively against process name
DISTRACTION_PROCESSES: list[str] = [
    "discord.exe",
    "discord",
    "slack.exe",
    "slack",
    "steam.exe",
    "steamwebhelper.exe",
    "spotify.exe",
    "telegram.exe",
    "whatsapp.exe",
    "teams.exe",
]

# Seconds to wait for graceful termination before escalating to kill
GRACEFUL_TIMEOUT: float = 3.0


def _mute_system() -> str | None:
    """Mute system audio via pycaw. Returns an error message on failure, None on success."""
    try:
        from comtypes import CLSCTX_ALL, cast, POINTER
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        volume = cast(interface, POINTER(IAudioEndpointVolume))
        volume.SetMute(True, None)
        return None
    except ImportError:
        log.warning("pycaw/comtypes not installed — skipping mute.")
        return "mute (missing pycaw)"
    except Exception as e:
        log.error("Failed to mute system audio: %s", e)
        return "mute"


def _kill_distractions() -> tuple[list[str], list[str]]:
    """Terminate known distraction processes gracefully, then forcefully if needed.

    Returns (killed, failed) name lists.
    """
    killed: list[str] = []
    failed: list[str] = []
    targets: list[psutil.Process] = []

    # Collect matching processes in a single pass
    distraction_set = {name.lower() for name in DISTRACTION_PROCESSES}
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info["name"] or "").lower()
            if name in distraction_set:
                targets.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not targets:
        return killed, failed

    # Phase 1: graceful termination (SIGTERM / TerminateProcess with exit code 0)
    for proc in targets:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    # Wait for graceful exit
    gone, alive = psutil.wait_procs(targets, timeout=GRACEFUL_TIMEOUT)
    for proc in gone:
        killed.append(proc.info.get("name", "unknown"))

    # Phase 2: force-kill anything still hanging
    for proc in alive:
        name = proc.info.get("name", "unknown")
        try:
            proc.kill()
            proc.wait(timeout=2)
            killed.append(name)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
            failed.append(name)

    return killed, failed


def _launch_ide() -> str | None:
    """Launch VS Code (or fall back to nothing). Returns launched IDE name or None."""
    for ide_cmd, ide_name in [("code", "VS Code"), ("idea64", "IntelliJ")]:
        resolved = shutil.which(ide_cmd)
        if resolved:
            try:
                subprocess.Popen([resolved], creationflags=subprocess.DETACHED_PROCESS)
                return ide_name
            except OSError as e:
                log.error("Failed to launch %s: %s", ide_name, e)
    return None


def run(**_kwargs: object) -> str:
    """Activate focus mode: kill distractions, mute audio, launch IDE."""
    results: list[str] = []

    # 1. Kill distractions
    killed, failed = _kill_distractions()
    if killed:
        names = ", ".join(sorted(set(killed)))
        results.append(f"closed {names}")
    if failed:
        names = ", ".join(sorted(set(failed)))
        results.append(f"couldn't close {names}")

    # 2. Mute system audio
    mute_error = _mute_system()
    if mute_error is None:
        results.append("muted your system")
    else:
        results.append(f"couldn't {mute_error}")

    # 3. Launch IDE
    ide_name = _launch_ide()
    if ide_name:
        results.append(f"launched {ide_name}")

    if not results:
        return "Focus mode is on! No distractions were running, and you're all set."

    summary = ", ".join(results)
    return f"Focus mode activated! I {summary}. Time to lock in."
