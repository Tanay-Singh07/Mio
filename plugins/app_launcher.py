"""Advanced App Launcher plugin for Mio — opens Windows apps by spoken name."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess

log = logging.getLogger(__name__)

PLUGIN_NAME = "App Launcher"

TOOL_SCHEMA = {
    "name": "launch_app",
    "description": (
        "Launch a Windows application by name. Supports: Brave browser, "
        "VS Code, Steam, Apple Music, and Calculator. Use this when the "
        "user asks to open one of these specific apps."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "app_name": {
                "type": "string",
                "enum": ["brave", "vs code", "steam", "apple music", "calculator"],
                "description": "The name of the application to launch.",
            },
        },
        "required": ["app_name"],
    },
}

# Maps spoken names to their launch commands.
# Values ending with ":" are protocol URIs (launched via os.startfile).
# All others are executables (resolved via shutil.which).
APP_REGISTRY: dict[str, str] = {
    "brave": "brave.exe",
    "vs code": "code",
    "steam": "steam:",
    "apple music": "apple-music:",
    "calculator": "calc",
}


def _launch_protocol(name: str, uri: str) -> str:
    """Open a Windows protocol URI (e.g. steam:, apple-music:)."""
    try:
        os.startfile(uri)
        return f"Opening {name}!"
    except OSError as e:
        log.error("Protocol launch failed for %s (%s): %s", name, uri, e)
        return f"I tried to open {name}, but Windows couldn't handle the request."


def _launch_executable(name: str, executable: str) -> str:
    """Resolve and launch an executable by name."""
    resolved = shutil.which(executable)
    if resolved is None:
        return f"I couldn't find {name} in your system PATH."
    try:
        subprocess.Popen(
            [resolved],
            creationflags=subprocess.DETACHED_PROCESS,
        )
        return f"Opening {name}!"
    except OSError as e:
        log.error("Executable launch failed for %s (%s): %s", name, resolved, e)
        return f"Something went wrong trying to open {name}."


def run(app_name: str = "", **_kwargs: object) -> str:
    """Look up the app in the registry and launch it."""
    if not app_name:
        return "I need to know which app you'd like me to open."

    target = APP_REGISTRY.get(app_name.lower())
    if target is None:
        return f"I don't have {app_name} in my app list yet."

    if target.endswith(":"):
        return _launch_protocol(app_name, target)
    return _launch_executable(app_name, target)
