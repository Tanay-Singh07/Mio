# Mio — Voice-Powered AI Desktop Companion

> A warm, playful, anime-genius voice assistant that lives on your desktop. She speaks, she listens, she controls your computer — and she genuinely cares.

![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)
![Windows](https://img.shields.io/badge/platform-Windows-green.svg)
![License](https://img.shields.io/badge/license-MIT-lightgrey.svg)

<!-- ![Mio Demo](https://github.com/Escanor925/Mio/assets/your-id/demo.gif) -->
<!-- Uncomment + replace with actual GIF path when ready -->

---

## Key Features

- **Voice-first interaction** — Wake word detection, natural speech recognition, and expressive TTS output
- **Multilingual TTS** — Tag-based voice routing for Japanese (`[JA]Konnichiwa[/JA]`) and Hindi with correct accent
- **Desktop automation** — File ops, window management, volume/brightness, screenshots, keyboard shortcuts
- **AI intent routing** — Groq-powered intent classification with fast-path shortcuts for common commands
- **Tool calling** — Native LLM function calling via a central tool registry
- **Plugin system** — Plugins are discovered at startup and use the shared action permissions
- **Persistent memory** — SQLite-backed conversation history, preferences, reminders, and rolling summaries
- **WebSocket server** — Real-time API for external clients (extensions, dashboards, scripts)
- **Background monitor** — Proactive battery alerts, break reminders, and due reminders
- **Secure key storage** — Windows Credential Manager via `keyring` (no `.env` files with secrets)

---

## Tech Stack

| Component | Technology |
|-----------|------------|
| LLM + STT | Groq API (GPT-OSS 20B and 120B, Whisper Large V3 Turbo) |
| TTS | Edge-TTS (Microsoft Neural voices) |
| Speech Recognition | `speech_recognition` + PyAudio |
| Audio Playback | `pygame` mixer |
| Desktop Automation | `pyautogui`, `pygetwindow`, `pycaw` |
| Key Storage | `keyring` (Windows Credential Manager) |
| Database | SQLite (WAL mode, thread-local connections) |
| WebSocket | `websockets` (asyncio daemon thread) |
| Language | Python 3.10+ |

---

## Quick Setup

### 1. Clone and enter the project

```bash
git clone https://github.com/Escanor925/Mio.git
cd Mio
```

### 2. Create a virtual environment

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# Linux/macOS
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

**Note:** `PyAudio` requires the PortAudio C library. On Windows, the wheel on PyPI usually works out of the box. On Linux, install `portaudio19-dev` first.

### 4. Run the setup wizard

```bash
python secure_config.py --setup
```

This stores your API keys in the OS keychain (Windows Credential Manager). Required keys:
- **Groq API Key** — Get one at [console.groq.com](https://console.groq.com)

Optional keys:
- **News API Key** — Get one at [newsapi.org](https://newsapi.org)

### 5. Launch Mio

```bash
python main.py
```

Say **"Hello"** to wake her up, then speak naturally.

---

## Windows Dashboard

Run these PowerShell commands from the Mio project folder with Windows Python 3.12 and Tcl/Tk installed.

```powershell
py -3.12 -m venv env
.\env\Scripts\python.exe -m pip install -r requirements.txt
.\env\Scripts\python.exe secure_config.py --setup
.\env\Scripts\python.exe main.py --dashboard
```

**New Chat** starts a separate conversation. The sidebar shows saved chats and **Previous Mio History** contains the messages from the original voice assistant. Type and press **Send**, or click **Mic** once, speak, and pause. Voice turns show what Mio heard and play the reply aloud.

Direct Wi-Fi, Bluetooth, volume, YouTube, song and web search commands are preapproved locally. Try “Wi-Fi chalu karo,” “volume up,” “open YouTube,” or “play Skyfall.” When a different PC action needs approval, Mio shows the action and target. Choose **Allow once** or **Cancel**. In wake-word mode, Mio asks for an explicit voice confirmation.

Groq provides conversational replies and speech recognition. Edge TTS provides the spoken reply. Saved history and direct text commands for Wi-Fi, Bluetooth, and volume can be used offline. Windows may request elevation for a single Wi-Fi change. If a YouTube video opens paused, click **Play** in the browser.

## Usage Guide

### Voice Commands

| What you say | What Mio does |
|--------------|---------------|
| "Hello" | Wakes Mio up (default wake word) |
| "What time is it?" | Reports current time |
| "Open Notepad" | Launches the app |
| "Search for Rust tutorials" | Opens Google search |
| "Play Skyfall on YouTube" | Finds and plays the song |
| "Create a folder called Work" | Desktop file operation |
| "Turn the volume up" | System control |
| "Take a screenshot" | Saves to Desktop |
| "Set a reminder for 3pm: meeting" | Stores a reminder |
| "What's the weather?" | Plugin: weather fetch |

### Configurable Wake Word

Mio's wake word is fully configurable and persists across restarts.

**Default:** `"hello"`

**Change via voice command:**
```
"Wake word is hey Mio"
"Activation phrase to hey there"
```

**Query the current wake word:**
```
"What's my wake word?"
"What is the wake word?"
```

**Validation rules:**
- 2–4 words (avoids false positives from short/common phrases)
- Alphabetic characters only (no numbers or special characters)
- On invalid input, Mio speaks a friendly error and keeps the current wake word

**Persistence:** Stored in SQLite via `memory.set_preference("wake_word", ...)`. Survives restarts automatically.

### Multilingual Speech

Mio supports English, Japanese, and Hindi:

- **Japanese** — Mio automatically switches to a Japanese voice when she outputs Romaji wrapped in `[JA]` tags
- **Hindi** — Mio speaks Hinglish naturally with her default voice profile

### Key Management

```bash
# Interactive setup wizard
python secure_config.py --setup

# Check which keys are stored
python secure_config.py --status

# Delete a specific key
python secure_config.py --delete groq_api_key
```

### WebSocket API

Use the dashboard or wake-word mode for PC actions. The WebSocket accepts conversational requests.

Connect to `ws://localhost:8765` and send JSON messages:

```json
{"type": "external_prompt", "content": "What's the weather in Tokyo?"}
```

Response:
```json
{"type": "response", "content": "It's 22°C and sunny in Tokyo!", "source": "llm"}
```

Health check:
```json
{"type": "ping"}
→ {"type": "pong"}
```

Error response (malformed payload, missing field, unknown type):
```json
{"type": "error", "content": "Missing required field: 'content'"}
```

---

## Project Structure

```
Mio/
├── main.py                 # Entry point — voice loop orchestration
├── config.py               # Constants, lazy runtime state, setup()
├── audio_engine.py         # TTS (Edge-TTS), STT (Groq Whisper), pygame playback
├── chat.py                 # Thread-safe ChatSession + SendQueue (LLM orchestration)
├── intent_router.py        # AI intent classification + command routing
├── desktop_agent.py        # Desktop automation dispatcher (file, window, system)
├── system_controls.py      # Volume, brightness, lock, shutdown, Wi-Fi, Bluetooth
├── file_ops.py             # Safe file/folder operations
├── memory.py               # SQLite persistence + ContextManager (dynamic prompt injection)
├── summarizer.py           # Rolling conversation summarizer (daemon thread)
├── monitor.py              # Background monitor (battery, reminders, breaks)
├── server.py               # WebSocket hub for external clients
├── plugin_loader.py        # Auto-discovery plugin system
├── tool_registry.py        # Central LLM function-calling registry
├── groq_errors.py          # Reusable Groq error handling + retry decorator
├── secure_config.py        # OS keychain CRUD + setup wizard
├── system_prompt.txt       # Mio's personality + constraints (loaded at runtime)
├── requirements.txt        # Pinned dependencies
├── plugins/                # Drop-in plugins (auto-discovered)
│   ├── weather.py
│   ├── joke.py
│   ├── sensei.py
│   ├── tracker.py
│   ├── focus_mode.py
│   ├── game_mode.py
│   ├── deep_thinker.py
│   ├── doc_reader.py
│   ├── email_assistant.py
│   ├── app_launcher.py
│   └── vision_analyzer.py
└── mio_memory.db           # SQLite database (auto-created at runtime)
```

---

## Plugin Architecture

Mio supports two plugin contracts:

### New-style (Tool Calling)

The LLM decides when to call your plugin via native function calling:

```python
# plugins/my_plugin.py

PLUGIN_NAME = "my_plugin"

TOOL_SCHEMA = {
    "name": "do_thing",
    "description": "Does a specific thing",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to look up"}
        },
        "required": ["query"],
    },
}

def run(query: str) -> str:
    return f"Done: {query}"
```

### Legacy (Trigger Matching)

Activated by keyword detection:

```python
# plugins/my_legacy_plugin.py

PLUGIN_NAME = "greeter"
TRIGGERS = ["say hi", "greet me"]

def run(command: str) -> str:
    return "Hey there!"
```

Drop either file into `plugins/` and restart Mio. No registration code needed.

---

## Architecture Highlights

### Tag-Based TTS Voice Routing

Mio uses explicit metadata tags instead of Unicode character detection for language switching:

1. `system_prompt.txt` instructs the LLM to wrap Japanese Romaji in `[JA]...[/JA]` tags
2. `audio_engine.py` detects the tags → switches to `ja-JP-NanamiNeural` voice
3. Tags are stripped before TTS — the user never hears "bracket J A bracket"

This eliminates the Romaji/English ambiguity that made Japanese speech unintelligible with the old regex approach.

### Non-Blocking Startup

`config.setup()` returns a list of missing keys instead of blocking. If keys are missing, Mio speaks an audio warning *before* entering the terminal setup wizard — no silent hangs.

### Thread Safety

- `ChatSession` uses a `threading.Lock` with a generation counter for staleness detection
- `SendQueue` serializes all LLM requests through a single daemon worker
- SQLite uses thread-local connections with WAL mode
- `_speak_async` uses `await asyncio.sleep` instead of `time.sleep` to avoid blocking the event loop

---

## Roadmap

- [x] ~~Configurable wake word (not just "Hello")~~ ✅ Done
- [ ] Local fallback mode (offline TTS/STT for when API keys aren't available)
- [ ] Conversation export (`/export chat` → JSON)
- [ ] Multi-user support
- [ ] Linux/macOS system controls
- [ ] Custom voice profiles

---

## License

MIT
