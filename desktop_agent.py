"""Core desktop automation module for Mio.

Orchestrates file operations, system controls, window management,
and keyboard automation. Uses Groq to parse natural language into
structured commands.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Final

import pyautogui
import pygetwindow as gw
from groq import APITimeoutError, APIConnectionError, APIStatusError

from file_ops import (
    copy_path,
    create_file,
    create_folder,
    delete_path,
    list_directory,
    move_path,
    open_file,
    rename_path,
)
from system_controls import (
    brightness_down,
    brightness_up,
    lock_screen,
    mute_toggle,
    restart,
    set_brightness,
    shutdown,
    toggle_bluetooth,
    toggle_wifi,
    volume_down,
    volume_up,
)

log = logging.getLogger("mio")

# pyautogui safety settings
pyautogui.PAUSE = 0.3
pyautogui.FAILSAFE = True

DESTRUCTIVE_ACTIONS: Final[frozenset[str]] = frozenset({
    "delete", "shutdown", "restart", "close_window",
})

PARSE_PROMPT: Final[str] = (
    "You are a command parser for a desktop assistant. "
    "Extract structured parameters from the user's command.\n\n"
    "Return ONLY valid JSON (no markdown, no explanation) matching one of these schemas:\n\n"
    "FILE OPERATIONS:\n"
    '- {"action": "create_folder", "name": "...", "location": "Desktop"}\n'
    '- {"action": "create_file", "name": "...", "location": "Desktop", "content": ""}\n'
    '- {"action": "delete", "name": "...", "location": "Desktop"}\n'
    '- {"action": "rename", "old_name": "...", "new_name": "...", "location": "Desktop"}\n'
    '- {"action": "move", "name": "...", "from": "Desktop", "to": "Documents"}\n'
    '- {"action": "copy", "name": "...", "from": "Desktop", "to": "Documents"}\n'
    '- {"action": "list_dir", "location": "Desktop"}\n'
    '- {"action": "open_file", "name": "...", "location": "Desktop"}\n\n'
    "SYSTEM CONTROLS:\n"
    '- {"action": "volume_up", "step": 10}\n'
    '- {"action": "volume_down", "step": 10}\n'
    '- {"action": "mute"}\n'
    '- {"action": "brightness_up", "step": 10}\n'
    '- {"action": "brightness_down", "step": 10}\n'
    '- {"action": "set_brightness", "level": 50}\n'
    '- {"action": "lock_screen"}\n'
    '- {"action": "shutdown"}\n'
    '- {"action": "restart"}\n'
    '- {"action": "toggle_wifi", "state": "toggle"}\n'
    '- {"action": "toggle_bluetooth", "state": "toggle"}\n\n'
    "WINDOW CONTROL:\n"
    '- {"action": "minimize", "target": "Chrome"}\n'
    '- {"action": "maximize", "target": "Chrome"}\n'
    '- {"action": "close_window", "target": "Chrome"}\n'
    '- {"action": "focus", "target": "Chrome"}\n'
    '- {"action": "snap", "target": "Chrome", "direction": "left"}\n'
    '- {"action": "list_windows"}\n\n'
    "TEXT & KEYBOARD:\n"
    '- {"action": "type_text", "text": "Hello World"}\n'
    '- {"action": "shortcut", "keys": "ctrl+s"}\n'
    '- {"action": "screenshot"}\n\n'
    "Default location is Desktop if not specified. Default step is 10."
)


# --- Command Parsing ---

def parse_command(client: Any, command: str) -> dict[str, Any]:
    """Use Groq to extract structured parameters from a natural language command."""
    try:
        response = client.chat.completions.create(
            messages=[
                {"role": "system", "content": PARSE_PROMPT},
                {"role": "user", "content": command},
            ],
            model="llama-3.1-8b-instant",
        )
        content = response.choices[0].message.content
        if not content:
            return {"action": "unknown"}
        content = content.strip()
        # Strip markdown code fences if the model wraps output
        if content.startswith("```"):
            content = content.split("\n", 1)[1]
            content = content.rsplit("```", 1)[0]
        return json.loads(content.strip())
    except json.JSONDecodeError as e:
        log.error("Command parse JSON error: %s", e)
        return {"action": "unknown"}
    except APITimeoutError as e:
        log.error("Command parse timeout error: %s", e)
        return {"action": "unknown"}
    except APIConnectionError as e:
        log.error("Command parse connection error: %s", e)
        return {"action": "unknown"}
    except APIStatusError as e:
        log.error("Command parse API status error (%s): %s", e.status_code, e)
        return {"action": "unknown"}


def is_destructive(parsed: dict[str, Any]) -> bool:
    """Check if the parsed command requires confirmation."""
    return parsed.get("action", "") in DESTRUCTIVE_ACTIONS


def confirmation_prompt(parsed: dict[str, Any]) -> str:
    """Generate a confirmation prompt for destructive actions."""
    action = parsed.get("action", "")
    if action == "delete":
        name = parsed.get("name", "that")
        return f"Are you sure you want me to delete {name}? Say yes to confirm."
    if action == "shutdown":
        return "Are you sure you want me to shut down your computer? Say yes to confirm."
    if action == "restart":
        return "Are you sure you want me to restart your computer? Say yes to confirm."
    if action == "close_window":
        target = parsed.get("target", "that window")
        return f"Should I close {target}? Say yes to confirm."
    return "Are you sure about that? Say yes to confirm."


# --- Window Management ---

def _find_window(name: str):
    """Find a window by partial title match. Returns the first match or None."""
    name_lower = name.lower()
    for window in gw.getAllWindows():
        if window.title and name_lower in window.title.lower():
            return window
    return None


def minimize_window(target: str) -> str:
    """Minimize a window by name."""
    window = _find_window(target)
    if not window:
        return f"I couldn't find a window called {target}."
    window.minimize()
    return f"Minimized {target}!"


def maximize_window(target: str) -> str:
    """Maximize a window by name."""
    window = _find_window(target)
    if not window:
        return f"I couldn't find a window called {target}."
    window.maximize()
    return f"Maximized {target}!"


def close_window(target: str) -> str:
    """Close a window by name."""
    window = _find_window(target)
    if not window:
        return f"I couldn't find a window called {target}."
    window.close()
    return f"Closed {target}!"


def focus_window(target: str) -> str:
    """Bring a window to the foreground."""
    window = _find_window(target)
    if not window:
        return f"I couldn't find a window called {target}."
    try:
        window.activate()
    except Exception:
        # Some windows resist activation — minimize then restore as fallback
        window.minimize()
        window.restore()
    return f"Brought {target} to the front!"


def snap_window(target: str, direction: str) -> str:
    """Snap a window to the left or right half of the screen."""
    window = _find_window(target)
    if not window:
        return f"I couldn't find a window called {target}."
    try:
        window.activate()
    except Exception:
        window.minimize()
        window.restore()
    time.sleep(0.2)
    if direction == "left":
        pyautogui.hotkey("win", "left")
    elif direction == "right":
        pyautogui.hotkey("win", "right")
    else:
        return f"I don't know how to snap {direction}. Try left or right."
    return f"Snapped {target} to the {direction}!"


def list_windows() -> str:
    """List all visible windows."""
    titles = [w.title for w in gw.getAllWindows() if w.title and w.visible]
    if not titles:
        return "I don't see any open windows."
    names = ", ".join(titles[:10])
    return f"Here are your open windows: {names}."


# --- Keyboard & Mouse ---

def type_text(text: str) -> str:
    """Type text into the currently active window (supports Unicode via clipboard)."""
    import subprocess

    time.sleep(0.5)
    # Use clipboard + Ctrl+V for reliable Unicode support
    subprocess.run(
        ["powershell", "-Command", "Set-Clipboard", "-Value", text],
        capture_output=True, timeout=5,
    )
    pyautogui.hotkey("ctrl", "v")
    return "Typed that out for you!"


def press_shortcut(keys: str) -> str:
    """Press a keyboard shortcut (e.g., 'ctrl+s', 'alt+f4')."""
    key_list = [k.strip() for k in keys.lower().split("+")]
    try:
        pyautogui.hotkey(*key_list)
        return f"Pressed {keys}!"
    except Exception as e:
        log.error("Shortcut error: %s", e)
        return f"I couldn't press {keys}."


def take_screenshot() -> str:
    """Take a screenshot and save to Desktop."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"screenshot_{timestamp}.png"
    save_path = Path.home() / "Desktop" / filename
    try:
        screenshot = pyautogui.screenshot()
        screenshot.save(str(save_path))
        return f"Screenshot saved as {filename} on your Desktop!"
    except Exception as e:
        log.error("Screenshot error: %s", e)
        return "I couldn't take a screenshot."


# --- Action Dispatcher ---

ACTION_MAP: Final[dict[str, Any]] = {
    # File operations
    "create_folder": lambda p: create_folder(p["name"], p.get("location", "Desktop")),
    "create_file": lambda p: create_file(
        p["name"], p.get("location", "Desktop"), p.get("content", ""),
    ),
    "delete": lambda p: delete_path(p["name"], p.get("location", "Desktop")),
    "rename": lambda p: rename_path(
        p["old_name"], p["new_name"], p.get("location", "Desktop"),
    ),
    "move": lambda p: move_path(p["name"], p["from"], p["to"]),
    "copy": lambda p: copy_path(p["name"], p["from"], p["to"]),
    "list_dir": lambda p: list_directory(p.get("location", "Desktop")),
    "open_file": lambda p: open_file(p["name"], p.get("location", "Desktop")),
    # System controls
    "volume_up": lambda p: volume_up(p.get("step", 10)),
    "volume_down": lambda p: volume_down(p.get("step", 10)),
    "mute": lambda _: mute_toggle(),
    "brightness_up": lambda p: brightness_up(p.get("step", 10)),
    "brightness_down": lambda p: brightness_down(p.get("step", 10)),
    "set_brightness": lambda p: set_brightness(p["level"]),
    "lock_screen": lambda _: lock_screen(),
    "shutdown": lambda _: shutdown(),
    "restart": lambda _: restart(),
    "toggle_wifi": lambda p: toggle_wifi(p.get("state", "toggle")),
    "toggle_bluetooth": lambda p: toggle_bluetooth(p.get("state", "toggle")),
    # Window control
    "minimize": lambda p: minimize_window(p["target"]),
    "maximize": lambda p: maximize_window(p["target"]),
    "close_window": lambda p: close_window(p["target"]),
    "focus": lambda p: focus_window(p["target"]),
    "snap": lambda p: snap_window(p["target"], p["direction"]),
    "list_windows": lambda _: list_windows(),
    # Text & keyboard
    "type_text": lambda p: type_text(p["text"]),
    "shortcut": lambda p: press_shortcut(p["keys"]),
    "screenshot": lambda _: take_screenshot(),
}


def execute(parsed: dict[str, Any]) -> str:
    """Execute a parsed command and return the response string."""
    action = parsed.get("action", "unknown")
    handler = ACTION_MAP.get(action)
    if not handler:
        return "I'm not sure how to do that."
    try:
        return handler(parsed)
    except KeyError as e:
        log.error("Missing parameter %s for action %s", e, action)
        return "I didn't quite understand the details of that command."
    except Exception as e:
        log.error("Desktop action error (%s): %s", action, e)
        return "Something went wrong with that command."


def handle(client: Any, command: str, intent: str) -> dict[str, Any]:
    """Main entry point — parse and execute a desktop command.

    Returns a dict with:
      response          — text for Mio to speak
      needs_confirmation — True if the user must confirm first
      parsed            — the structured command (for deferred execution)
    """
    parsed = parse_command(client, command)
    log.info("Parsed [%s]: %s", intent, parsed)

    if parsed.get("action") == "unknown":
        return {
            "response": "I'm not sure what you want me to do. Can you try again?",
            "needs_confirmation": False,
            "parsed": parsed,
        }

    if is_destructive(parsed):
        return {
            "response": confirmation_prompt(parsed),
            "needs_confirmation": True,
            "parsed": parsed,
        }

    return {
        "response": execute(parsed),
        "needs_confirmation": False,
        "parsed": parsed,
    }
