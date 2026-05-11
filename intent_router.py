"""Intent classification and command routing for Mio.

Single responsibility: turn raw user text into an intent label, then
dispatch to the correct handler.  All LLM conversation goes through
the thread-safe ChatSession / SendQueue from ``chat.py``.
"""

from __future__ import annotations

import json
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
from audio_engine import get_voice_confirmation, speak
from chat import ChatSession, SendQueue
import config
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
    "FILE_OP",
    "TYPE_TEXT",
})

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
    )
    content = response.choices[0].message.content
    return content.strip().upper() if content else "CONVERSATION"


# ---------------------------------------------------------------------------
# Individual intent handlers
# ---------------------------------------------------------------------------

def _handle_system_info(command: str) -> None:
    speak(_get_system_info(command))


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


def _handle_open_app(command: str) -> None:
    lower = command.lower()
    for app_name, executable in APP_COMMANDS.items():
        if app_name in lower:
            resolved = shutil.which(executable)
            if resolved is None:
                speak(f"Hmm, I couldn't find {app_name} in your system PATH.")
                return
            try:
                subprocess.Popen([resolved])
                speak(f"Opening {app_name}!")
            except (FileNotFoundError, OSError) as exc:
                log.error("App launch error for %s: %s", app_name, exc)
                speak(f"Something went wrong opening {app_name}.")
            return
    speak("I'm not sure which app you mean. Try saying the app name more clearly!")


def _handle_web_search(command: str) -> None:
    query = command
    for prefix in ("search for", "search", "google", "look up"):
        if query.lower().startswith(prefix):
            query = query[len(prefix):].strip()
            break

    if not query:
        speak("What should I search for?")
        return

    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}"
    speak(f"Searching for {query}!")
    webbrowser.open(url)


def _handle_play_music(command: str) -> None:
    """Check local library first, then fall back to smart YouTube search."""
    lower = command.lower()
    for name, url in MUSIC_LIBRARY.items():
        if name in lower:
            speak(f"Playing {name}!")
            webbrowser.open(url)
            return

    speak(_play_music_smart(command))


def _play_music_smart(command: str) -> str:
    """Extract a clean query via LLM, then open the first YouTube result."""
    clean_query = _extract_music_query(command)
    log.info("AI extracted music query: %s", clean_query)

    video_url = _first_youtube_video_url(clean_query)
    if video_url is None:
        return f"I searched for {clean_query}, but couldn't find a playable video."

    try:
        opened = webbrowser.open(video_url)
    except (webbrowser.Error, OSError) as exc:
        log.error("Browser open error for '%s': %s", video_url, exc)
        return "Sorry, I found the song but couldn't open the browser."

    if not opened:
        return "I found the song, but couldn't open it automatically."
    return f"Playing {clean_query}."


@groq_safe(fallback=lambda command: command, label="music_extraction")
def _extract_music_query(command: str) -> str:
    """Use the fast model to pull out a clean song/artist query."""
    response = config.client.chat.completions.create(
        model=MODEL_FAST,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a music parsing engine. Extract only the song name and artist "
                    "from the user's command. Ignore words like 'play', 'on youtube', or "
                    "punctuation. Respond ONLY with a valid JSON object containing a single "
                    'key \'query\'. Example: {"query": "Dhurandhar theme song"}'
                ),
            },
            {"role": "user", "content": command},
        ],
        response_format={"type": "json_object"},
        temperature=0.1,
    )
    content = response.choices[0].message.content
    if not content:
        return command

    parsed = json.loads(content)
    query = parsed.get("query") if isinstance(parsed, dict) else None
    if isinstance(query, str) and query.strip():
        return query.strip()
    return command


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


def _handle_news(_command: str) -> None:
    if not config.NEWS_API_KEY:
        speak("Please set up the news key first.")
        return
    try:
        resp = requests.get(
            f"https://newsapi.org/v2/top-headlines?country=us&apiKey={config.NEWS_API_KEY}",
            timeout=10,
        )
        if resp.status_code == 200:
            articles = resp.json().get("articles", [])[:3]
            speak("Here are the headlines!")
            for article in articles:
                speak(article["title"])
        else:
            speak("I couldn't get the news right now.")
    except requests.RequestException as exc:
        log.error("News fetch error: %s", exc)
        speak("I couldn't get the news right now.")


def _handle_desktop_intent(command: str, intent: str) -> None:
    result = desktop_agent.handle(config.client, command, intent)
    if result["needs_confirmation"]:
        speak(result["response"])
        if get_voice_confirmation():
            speak(desktop_agent.execute(result["parsed"]))
        else:
            speak("Okay, cancelled!")
    else:
        speak(result["response"])


# ---------------------------------------------------------------------------
# Dispatch table — maps intent labels to handlers
# ---------------------------------------------------------------------------

_INTENT_DISPATCH: dict[str, object] = {
    "WEB_SEARCH": _handle_web_search,
    "PLAY_MUSIC": _handle_play_music,
    "SYSTEM_INFO": _handle_system_info,
    "NEWS": _handle_news,
}


# ---------------------------------------------------------------------------
# process_command — the single public entry point
# ---------------------------------------------------------------------------

def process_command(
    command: str,
    session: ChatSession,
    send_queue: SendQueue,
) -> None:
    """Classify *command* and dispatch to the appropriate handler.

    Routing order:
    1. Plugin match (no LLM call needed).
    2. LLM intent classification.
    3. Dispatch via table lookup, with desktop intents and conversation
       as special cases.
    """
    # --- 1. Plugin takes priority (cheap string match) --------------------
    matched_plugin = plugin_loader.match(command)
    if matched_plugin:
        result = plugin_loader.run_plugin(matched_plugin, command)
        speak(result)
        memory.record_command(command, f"PLUGIN:{matched_plugin.PLUGIN_NAME}")
        return

    # --- 2. Classify intent via LLM --------------------------------------
    intent = classify_intent(command)
    log.info("Intent: %s -> %s", command[:50], intent)
    memory.record_command(command, intent)

    # --- 3. Desktop intents (need the intent label forwarded) -------------
    if intent in DESKTOP_INTENTS:
        _handle_desktop_intent(command, intent)
        return

    # --- 4. Table dispatch ------------------------------------------------
    handler = _INTENT_DISPATCH.get(intent)
    if handler is not None:
        handler(command)
        return

    # --- 5. Fallback: conversation via the send queue ---------------------
    reply = send_queue.send(session, command)
    if reply:
        speak(reply)
