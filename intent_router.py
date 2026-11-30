"""Intent classification and command routing for Mio.

Single responsibility: turn raw user text into an intent label, then
dispatch to the correct handler.  All LLM conversation goes through
the thread-safe ChatSession / SendQueue from ``chat.py``.
"""

from __future__ import annotations

import logging
import platform
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from urllib.error import HTTPError, URLError

import psutil
import requests
import desktop_agent
import memory
import plugin_loader
from chat import ChatSession, SendQueue
import config
import system_controls
from permissions import LOCAL_ACTION_REQUIRED, ActionDenied, ActionPermissions, BasicCommand, basic_command, run_tool_action
from config import (
    APP_COMMANDS,
    MODEL_FAST,
    MUSIC_LIBRARY,
)
from groq_errors import groq_safe

log = logging.getLogger("mio")

# ---------------------------------------------------------------------------
# Intent constants
# ---------------------------------------------------------------------------

DESKTOP_INTENTS = frozenset({
    "FILE_OP", "WINDOW_CTL", "SYSTEM_CTL", "TYPE_TEXT", "DESKTOP_ACTION",
})

# Regex patterns for wake-word configuration commands (no LLM call needed).
_WAKE_WORD_SET_RE = re.compile(
    r"(?:wake\s*word|activation\s*phrase)\s+(?:is|to)\s+(.+)",
    re.IGNORECASE,
)
_WAKE_WORD_QUERY_RE = re.compile(
    r"what(?:'s| is) (?:the|my) wake\s*word",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# classify_intent — LLM-based intent classification
# ---------------------------------------------------------------------------

_INTENT_PROMPT = (
    "Classify the user's intent as exactly one of:\n"
    "OPEN_APP - launch a desktop application\n"
    "WEB_SEARCH - search the web\n"
    "PLAY_MUSIC - play, search, or find music/songs/artists on YouTube or a music service\n"
    "SYSTEM_INFO - ask about system status (battery, time, CPU, RAM)\n"
    "NEWS - get news headlines\n"
    "FILE_OP - create, delete, rename, move, copy, or list files/folders\n"
    "WINDOW_CTL - minimize, maximize, close, focus, or snap windows\n"
    "SYSTEM_CTL - change volume, brightness, lock screen, shutdown, restart, wifi\n"
    "TYPE_TEXT - type text into the active window\n"
    "DESKTOP_ACTION - press keyboard shortcuts or take a screenshot\n"
    "CONVERSATION - general chat or anything else\n\n"
    "Examples:\n"
    "- 'play Skyfall by Adele' -> PLAY_MUSIC\n"
    "- 'Surendra song on YouTube' -> PLAY_MUSIC\n"
    "- 'find me some jazz music' -> PLAY_MUSIC\n"
    "- 'open Notepad' -> OPEN_APP\n"
    "- 'create a folder called Work' -> FILE_OP\n"
    "- 'turn the volume up' -> SYSTEM_CTL\n"
    "- 'what time is it' -> SYSTEM_INFO\n"
    "Reply with ONLY the category name, nothing else."
)


@groq_safe(fallback="CONVERSATION", label="classify_intent")
def classify_intent(command: str) -> str:
    """Use Groq fast model to classify user intent into a category."""
    response = config.client.chat.completions.create(
        messages=[
            {"role": "system", "content": _INTENT_PROMPT},
            {"role": "user", "content": command},
        ],
        model=MODEL_FAST,
        temperature=0,
    )
    content = response.choices[0].message.content
    return content.strip().upper() if content else "CONVERSATION"


# ---------------------------------------------------------------------------
# Individual intent handlers
# ---------------------------------------------------------------------------

def _get_system_info(command: str) -> str:
    """Return system information based on what was asked."""
    lower = command.lower()

    if "time" in lower:
        return f"It's {datetime.now().strftime('%I:%M %p')} right now!"

    if "date" in lower or "day" in lower:
        return f"Today is {datetime.now().strftime('%A, %B %d, %Y')}!"

    if "battery" in lower:
        battery = psutil.sensors_battery()
        if battery is None:
            return "I can't detect a battery. Are you on a desktop?"
        status = "charging" if battery.power_plugged else "not charging"
        return f"Battery is at {battery.percent:.0f}% and {status}!"

    if "cpu" in lower or "processor" in lower:
        return f"CPU usage is at {psutil.cpu_percent(interval=1)}% right now!"

    if "ram" in lower or "memory" in lower:
        mem = psutil.virtual_memory()
        used_gb = mem.used / (1024 ** 3)
        total_gb = mem.total / (1024 ** 3)
        return f"You're using {used_gb:.1f} GB out of {total_gb:.1f} GB of RAM!"

    # General overview
    battery = psutil.sensors_battery()
    bat_str = f"{battery.percent:.0f}%" if battery else "no battery"
    cpu = psutil.cpu_percent(interval=1)
    mem = psutil.virtual_memory()
    return (
        f"Here's the quick rundown! "
        f"CPU at {cpu}%, RAM at {mem.percent}%, battery at {bat_str}. "
        f"Running {platform.system()} {platform.release()}!"
    )


def _requested_app(command: str) -> str:
    return re.sub(r"^(?:open|launch|start)\s+", "", command, flags=re.IGNORECASE).strip(" .?!").casefold()


def _open_app(app_name: str) -> str:
    executable = shutil.which(APP_COMMANDS[app_name])
    if executable is None:
        return f"I couldn't find {app_name} in your system PATH."
    try:
        subprocess.Popen([executable])
        return f"Opening {app_name}!"
    except OSError as exc:
        log.error("App launch error for %s: %s", app_name, exc)
        return f"I couldn't open {app_name}."


def _open_browser(url: str, success: str) -> str:
    try:
        if webbrowser.open(url):
            return success
    except (webbrowser.Error, OSError):
        log.exception("Browser failed to open")
    return "I couldn't open the browser."


def _play_song(query: str) -> str:
    video = MUSIC_LIBRARY.get(query.casefold()) or _first_youtube_video_url(query)
    if video:
        return _open_browser(video, f"I opened {query} on YouTube.")
    results = urllib.parse.urlencode({"search_query": query})
    return _open_browser(
        f"https://www.youtube.com/results?{results}", f"I opened YouTube results for {query}.",
    )


def _first_youtube_video_url(query: str) -> str | None:
    """Scrape the first video ID from a YouTube search results page."""
    encoded = urllib.parse.urlencode({"search_query": query})
    url = f"https://www.youtube.com/results?{encoded}"
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Mio/1.0"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        log.error("YouTube search error for '%s': %s", query, exc)
        return None

    match = re.search(r"watch\?v=([A-Za-z0-9_-]{11})", html)
    return f"https://www.youtube.com/watch?v={match.group(1)}" if match else None


def _get_news() -> str:
    if not config.NEWS_API_KEY:
        return "Please set up the news key first."
    try:
        resp = requests.get(
            f"https://newsapi.org/v2/top-headlines?country=us&apiKey={config.NEWS_API_KEY}",
            timeout=10,
        )
        if resp.status_code == 200:
            articles = resp.json().get("articles", [])[:3]
            return "Here are the headlines!\n" + "\n".join(article["title"] for article in articles)
    except requests.RequestException as exc:
        log.error("News fetch error: %s", exc)
    return "I couldn't get the news right now."


def _set_wake_word(phrase: str) -> str:
    if config.set_wake_word(phrase):
        return f"Got it! From now on, say {config.WAKE_WORD} to wake me up."
    return f"Use two to four words with letters only. I'm still listening for {config.WAKE_WORD}."


def _basic_reply(request: BasicCommand) -> str:
    match request.action:
        case "wifi":
            return system_controls.toggle_wifi(request.target)
        case "bluetooth":
            return system_controls.toggle_bluetooth(request.target)
        case "volume_up":
            return system_controls.volume_up()
        case "volume_down":
            return system_controls.volume_down()
        case "mute" | "unmute":
            return system_controls.mute_toggle(request.action == "mute")
        case "youtube":
            return _open_browser("https://www.youtube.com/", "I opened YouTube.")
        case "song":
            return _play_song(request.target)
        case "search":
            query = urllib.parse.urlencode({"q": request.target})
            return _open_browser(f"https://www.google.com/search?{query}", f"I searched for {request.target}.")
    raise ValueError(f"Unknown basic action: {request.action}")


def _dispatch_action(command: str, intent: str, permissions: ActionPermissions) -> str:
    if intent in DESKTOP_INTENTS and permissions.confirm is None:
        raise ActionDenied(LOCAL_ACTION_REQUIRED)
    match intent:
        case "SYSTEM_INFO":
            if re.fullmatch(r"(?:what(?:'s| is) (?:the )?(?:time|date)|what day is it)[?!]?", command, re.IGNORECASE):
                return _get_system_info(command)
            return permissions.run("Read PC status", command, lambda: _get_system_info(command))
        case "NEWS":
            return _get_news()
        case "OPEN_APP":
            app = _requested_app(command)
            if app not in APP_COMMANDS:
                return "Which application would you like to open?"
            return permissions.run("Open application", app, lambda: _open_app(app))
        case "WEB_SEARCH" | "PLAY_MUSIC":
            action = "search" if intent == "WEB_SEARCH" else "song"
            return permissions.run(
                "Search the web" if action == "search" else "Find a song on YouTube", command,
                lambda: _basic_reply(BasicCommand(action, command)),
            )
    prepared = desktop_agent.prepare_action(desktop_agent.parse_command(config.client, command))
    if prepared is None:
        return "I couldn't identify that action and its target. Try naming the app, window or file directly."
    name, target, execute = prepared
    return permissions.run(name, target, execute)

def process_command(
    command: str,
    session: ChatSession,
    send_queue: SendQueue,
    *,
    permissions: ActionPermissions | None = None,
) -> str:
    """Run one turn and persist its transcript in the calling conversation."""
    access = permissions or ActionPermissions()
    command = command.strip()
    if not command:
        return ""
    with session.turn_lock:
        if access.cancelled():
            return ""
        direct = basic_command(command)
        wake_word = _WAKE_WORD_SET_RE.fullmatch(command)
        plugin = plugin_loader.match(command) if not direct and not wake_word else None

        if direct:
            intent = direct.action.upper()
            execute = lambda: access.run(direct.action, direct.target, lambda: _basic_reply(direct), basic=True)
        elif wake_word:
            intent = "SET_WAKE_WORD"
            phrase = wake_word[1].strip()
            execute = lambda: access.run("Change Mio's wake word", phrase, lambda: _set_wake_word(phrase))
        elif _WAKE_WORD_QUERY_RE.search(command):
            intent = "QUERY_WAKE_WORD"
            execute = lambda: f"My wake word is {config.WAKE_WORD}."
        elif plugin:
            intent = f"PLUGIN:{plugin.PLUGIN_NAME}"
            name = getattr(plugin, "TOOL_SCHEMA", {}).get("name", plugin.PLUGIN_NAME)
            execute = lambda: run_tool_action(
                name, command, lambda: plugin_loader.run_plugin(plugin, command), access,
                requires_confirmation=bool(getattr(plugin, "REQUIRES_CONFIRMATION", False)),
            )
        elif re.match(r"^(?:open|launch|start)\s+", command, re.IGNORECASE) and _requested_app(command) in APP_COMMANDS:
            intent = "OPEN_APP"
            execute = lambda: _dispatch_action(command, intent, access)
        elif config.client is None:
            intent = "CONVERSATION_UNAVAILABLE"
            execute = lambda: "Set up your Groq key with python secure_config.py --setup, then try again."
        else:
            intent = classify_intent(command)
            if intent not in DESKTOP_INTENTS | {"OPEN_APP", "WEB_SEARCH", "PLAY_MUSIC", "SYSTEM_INFO", "NEWS"}:
                return send_queue.send(
                    session, command, permissions=access, timeout=None if access.confirm else 30,
                )
            execute = lambda: _dispatch_action(command, intent, access)

        session.add_user(command)
        memory.record_command(command, intent)
        try:
            reply = execute()
        except ActionDenied as exc:
            reply = str(exc)
        if reply:
            session.add_assistant(reply)
        return reply
