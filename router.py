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
from groq import (
    APITimeoutError,
    APIConnectionError,
    APIStatusError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
)

import desktop_agent
import memory
import plugin_loader
from audio_engine import get_voice_confirmation, speak
from config import (
    APP_COMMANDS,
    MAX_HISTORY,
    MODEL_FAST,
    MODEL_STRONG,
    MUSIC_LIBRARY,
    NEWS_API_KEY,
    SYSTEM_PROMPT,
    client,
)

log = logging.getLogger("mio")

conversation_history: list[dict[str, str]] = []


def restore_conversation_history(limit: int = MAX_HISTORY) -> None:
    """Restore conversation history from SQLite into in-memory context."""
    saved = memory.get_recent_history(limit)
    if saved:
        conversation_history.extend(saved)
        log.info("Restored %d messages from memory.", len(saved))


def classify_intent(command: str) -> str:
    """Use Groq to classify user intent into a category."""
    try:
        response = client.chat.completions.create(
            messages=[
                {
                    "role": "system",
                    "content": (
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
                    ),
                },
                {"role": "user", "content": command},
            ],
            model=MODEL_FAST,
        )
        content = response.choices[0].message.content
        return content.strip().upper() if content else "CONVERSATION"
    except APITimeoutError as e:
        log.error("Intent classification timeout: %s", e)
        return "CONVERSATION"
    except AuthenticationError as e:
        log.error("Intent classification authentication error: %s", e)
        return "CONVERSATION"
    except PermissionDeniedError as e:
        log.error("Intent classification permission denied: %s", e)
        return "CONVERSATION"
    except RateLimitError as e:
        log.error("Intent classification rate limited: %s", e)
        return "CONVERSATION"
    except APIConnectionError as e:
        log.error("Intent classification network error: %s", e)
        return "CONVERSATION"
    except APIStatusError as e:
        log.error("Intent classification API status %s: %s", e.status_code, e)
        return "CONVERSATION"
    except (AttributeError, IndexError, TypeError, ValueError) as e:
        log.error("Intent classification parse error: %s", e)
        return "CONVERSATION"


def ai_process(command: str) -> str:
    """Send a message to Groq with full conversation history (strong model)."""
    conversation_history.append({"role": "user", "content": command})
    memory.save_message("user", command)

    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + conversation_history[
        -MAX_HISTORY:
    ]

    try:
        completion = client.chat.completions.create(
            messages=messages,
            model=MODEL_STRONG,
        )
        response = completion.choices[0].message.content or ""
        conversation_history.append({"role": "assistant", "content": response})
        memory.save_message("assistant", response)
        return response
    except APITimeoutError as e:
        log.error("Groq chat timeout: %s", e)
        return "Sorry, I timed out talking to the cloud."
    except AuthenticationError as e:
        log.error("Groq chat authentication error: %s", e)
        return "Sorry, my cloud authentication is failing right now."
    except PermissionDeniedError as e:
        log.error("Groq chat permission denied: %s", e)
        return "Sorry, I don't have permission to use that cloud model right now."
    except RateLimitError as e:
        log.error("Groq chat rate limited: %s", e)
        return "Sorry, I hit a cloud rate limit. Please try again in a moment."
    except APIConnectionError as e:
        log.error("Groq chat network error: %s", e)
        return "Sorry, I can't reach the cloud right now."
    except APIStatusError as e:
        log.error("Groq chat API status %s: %s", e.status_code, e)
        return "Sorry, the cloud service returned an error right now."
    except (AttributeError, IndexError, TypeError, ValueError) as e:
        log.error("Groq chat parse error: %s", e)
        return "Sorry, I can't reach the cloud right now."


def get_system_info(command: str) -> str:
    """Return system information based on what was asked."""
    lower = command.lower()

    if "time" in lower:
        now = datetime.now().strftime("%I:%M %p")
        return f"It's {now} right now!"

    if "date" in lower or "day" in lower:
        today = datetime.now().strftime("%A, %B %d, %Y")
        return f"Today is {today}!"

    if "battery" in lower:
        battery = psutil.sensors_battery()
        if battery is None:
            return "I can't detect a battery. Are you on a desktop?"
        status = "charging" if battery.power_plugged else "not charging"
        return f"Battery is at {battery.percent:.0f}% and {status}!"

    if "cpu" in lower or "processor" in lower:
        usage = psutil.cpu_percent(interval=1)
        return f"CPU usage is at {usage}% right now!"

    if "ram" in lower or "memory" in lower:
        mem = psutil.virtual_memory()
        used_gb = mem.used / (1024 ** 3)
        total_gb = mem.total / (1024 ** 3)
        return f"You're using {used_gb:.1f} GB out of {total_gb:.1f} GB of RAM!"

    battery = psutil.sensors_battery()
    bat_str = f"{battery.percent:.0f}%" if battery else "no battery"
    cpu = psutil.cpu_percent(interval=1)
    mem = psutil.virtual_memory()
    return (
        f"Here's the quick rundown! "
        f"CPU at {cpu}%, RAM at {mem.percent}%, battery at {bat_str}. "
        f"Running {platform.system()} {platform.release()}!"
    )


def launch_app(command: str) -> None:
    """Try to open an application based on the command."""
    lower = command.lower()

    for app_name, executable in APP_COMMANDS.items():
        if app_name in lower:
            resolved_path = shutil.which(executable)
            if resolved_path is None:
                speak(f"Hmm, I couldn't find {app_name} in your system PATH.")
                return
            try:
                subprocess.Popen([resolved_path])
                speak(f"Opening {app_name}!")
                return
            except FileNotFoundError:
                speak(f"Hmm, I couldn't find {app_name} in your system PATH.")
                return
            except OSError as e:
                log.error("App launch error for %s: %s", app_name, e)
                speak(f"Something went wrong opening {app_name}.")
                return

    speak("I'm not sure which app you mean. Try saying the app name more clearly!")


def web_search(query: str) -> None:
    """Open a Google search for the user's query."""
    for prefix in ("search for", "search", "google", "look up"):
        if query.lower().startswith(prefix):
            query = query[len(prefix):].strip()
            break

    if not query:
        speak("What should I search for?")
        return

    from urllib.parse import quote_plus

    url = f"https://www.google.com/search?q={quote_plus(query)}"
    speak(f"Searching for {query}!")
    webbrowser.open(url)


def _extract_music_query(command: str) -> str:
    """Extract a clean song/artist query using the fast model for parsing."""
    try:
        response = client.chat.completions.create(
            model=MODEL_FAST,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a music parsing engine. Extract only the song name and artist "
                        "from the user's command. Ignore words like 'play', 'on youtube', or "
                        "punctuation. Respond ONLY with a valid JSON object containing a single "
                        "key 'query'. Example: {\"query\": \"Dhurandhar theme song\"}"
                    ),
                },
                {"role": "user", "content": command},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
        )
        content = response.choices[0].message.content
        if not content:
            log.warning("Fast model returned empty content for music extraction.")
            return command

        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            log.warning("Unexpected music extraction payload type: %s", type(parsed).__name__)
            return command

        query = parsed.get("query")
        if isinstance(query, str) and query.strip():
            return query.strip()

        log.warning("Music extraction JSON missing non-empty 'query'.")
        return command
    except APITimeoutError as exc:
        log.error("Music extraction timeout: %s", exc)
        return command
    except AuthenticationError as exc:
        log.error("Music extraction authentication error: %s", exc)
        return command
    except PermissionDeniedError as exc:
        log.error("Music extraction permission denied: %s", exc)
        return command
    except RateLimitError as exc:
        log.error("Music extraction rate limited: %s", exc)
        return command
    except APIConnectionError as exc:
        log.error("Music extraction network error: %s", exc)
        return command
    except APIStatusError as exc:
        log.error("Music extraction API status %s: %s", exc.status_code, exc)
        return command
    except (json.JSONDecodeError, AttributeError, IndexError, TypeError, ValueError) as exc:
        log.error("Music extraction parse error: %s", exc)
        return command


def _first_youtube_video_url(query: str) -> str | None:
    """Return the first direct YouTube watch URL for a query, if found."""
    encoded_query = urllib.parse.urlencode({"search_query": query})
    search_url = f"https://www.youtube.com/results?{encoded_query}"

    try:
        request = urllib.request.Request(
            search_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Mio/1.0"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            html = response.read().decode("utf-8", errors="ignore")
    except HTTPError as exc:
        log.error("YouTube search HTTP error %s for query '%s': %s", exc.code, query, exc)
        return None
    except URLError as exc:
        log.error("YouTube search network error for query '%s': %s", query, exc)
        return None
    except TimeoutError as exc:
        log.error("YouTube search timeout for query '%s': %s", query, exc)
        return None
    except OSError as exc:
        log.error("YouTube search local IO error for query '%s': %s", query, exc)
        return None

    match = re.search(r"watch\?v=([A-Za-z0-9_-]{11})", html)
    if not match:
        return None

    video_id = match.group(1)
    return f"https://www.youtube.com/watch?v={video_id}"


def play_music_smart(command: str) -> str:
    """Use model-based extraction, then open the first direct-play YouTube result."""
    log.info("Extracting exact song query using fast model...")
    clean_query = _extract_music_query(command)
    log.info("AI extracted music query: %s", clean_query)

    video_url = _first_youtube_video_url(clean_query)
    if video_url is None:
        return f"I searched for {clean_query}, but couldn't find a playable video."

    try:
        opened = webbrowser.open(video_url)
    except webbrowser.Error as exc:
        log.error("Browser open error for '%s': %s", video_url, exc)
        return "Sorry, I found the song but couldn't open the browser."
    except OSError as exc:
        log.error("OS error while opening browser for '%s': %s", video_url, exc)
        return "Sorry, I found the song but couldn't open the browser."

    if not opened:
        log.warning("Browser did not confirm opening URL: %s", video_url)
        return "I found the song, but couldn't open it automatically."

    return f"Playing {clean_query}."


def _handle_desktop_intent(command: str, intent: str) -> None:
    """Route desktop-related intents through the desktop agent."""
    result = desktop_agent.handle(client, command, intent)
    if result["needs_confirmation"]:
        speak(result["response"])
        if get_voice_confirmation():
            response = desktop_agent.execute(result["parsed"])
            speak(response)
        else:
            speak("Okay, cancelled!")
    else:
        speak(result["response"])


DESKTOP_INTENTS = frozenset({
    "FILE_OP",
    "WINDOW_CTL",
    "SYSTEM_CTL",
    "TYPE_TEXT",
    "DESKTOP_ACTION",
})


def process_command(command: str) -> None:
    """Route command using AI intent classification with hardcoded fast-paths."""
    lower = command.lower()

    if "open google" in lower:
        speak("Opening Google!")
        webbrowser.open("https://google.com")
        return
    if "open youtube" in lower:
        speak("Opening YouTube!")
        webbrowser.open("https://youtube.com")
        return
    if "open linkedin" in lower:
        speak("Opening LinkedIn!")
        webbrowser.open("https://linkedin.com")
        return

    if lower.startswith("play"):
        parts = lower.split(" ", 1)
        if len(parts) > 1:
            song_query = parts[1].strip()
            if song_query in MUSIC_LIBRARY:
                speak(f"Playing {song_query}!")
                webbrowser.open(MUSIC_LIBRARY[song_query])
                return

    if ("on youtube" in lower or "youtube" in lower) and any(
        w in lower for w in ("song", "music", "play", "listen")
    ):
        response_text = play_music_smart(command)
        speak(response_text)
        return

    matched_plugin = plugin_loader.match(command)
    if matched_plugin:
        result = plugin_loader.run_plugin(matched_plugin, command)
        speak(result)
        memory.record_command(command, f"PLUGIN:{matched_plugin.PLUGIN_NAME}")
        return

    intent = classify_intent(command)
    log.info("Intent: %s -> %s", command[:50], intent)
    memory.record_command(command, intent)

    if intent in DESKTOP_INTENTS:
        _handle_desktop_intent(command, intent)
    elif intent == "OPEN_APP":
        launch_app(command)
    elif intent == "WEB_SEARCH":
        web_search(command)
    elif intent == "PLAY_MUSIC":
        response_text = play_music_smart(command)
        speak(response_text)
        return
    elif intent == "SYSTEM_INFO":
        info = get_system_info(command)
        speak(info)
    elif intent == "NEWS":
        if not NEWS_API_KEY:
            speak("Please set up the news key first.")
        else:
            try:
                response = requests.get(
                    f"https://newsapi.org/v2/top-headlines?country=us&apiKey={NEWS_API_KEY}",
                    timeout=10,
                )
                if response.status_code == 200:
                    articles = response.json().get("articles", [])[:3]
                    speak("Here are the headlines!")
                    for article in articles:
                        speak(article["title"])
            except requests.RequestException as e:
                log.error("News fetch error: %s", e)
                speak("I couldn't get the news right now.")
    else:
        output = ai_process(command)
        speak(output)
