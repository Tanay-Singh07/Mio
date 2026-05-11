"""Mio configuration — pure constants and lazy-initialised runtime state.

All side effects (keychain reads, client instantiation, file I/O) are
deferred to :func:`setup`, which **must** be called once from ``main.py``
before any module accesses runtime state.

Usage in consumers
------------------
Pure constants (``MAX_HISTORY``, ``VOICE``, …) can be imported normally::

    from config import MAX_HISTORY

Runtime state (``client``, ``stt_client``, ``NEWS_API_KEY``) **must** be
accessed via the module, not via ``from … import``, because the values
are ``None`` / ``""`` until :func:`setup` runs::

    import config
    config.client.chat.completions.create(…)

The base system prompt is available via :func:`get_system_prompt` so that
the chat layer can compose it with dynamic context.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Final

from groq import Groq

from secure_config import SecureConfig

log = logging.getLogger("mio")

# ---------------------------------------------------------------------------
# Pure constants — safe to ``from config import …`` anywhere
# ---------------------------------------------------------------------------

# Voice / wake word
VOICE: Final[str] = "en-US-AnaNeural"
WAKE_WORD: Final[str] = "hello"

# Local music shortcuts
MUSIC_LIBRARY: Final[dict[str, str]] = {
    "skyfall": "https://www.youtube.com/watch?v=DeumyOzKqgI",
    "anime": "https://www.youtube.com/watch?v=huItwN9h19Y",
    "lofi": "https://www.youtube.com/watch?v=jfKfPfyJRdk",
}

# App launcher — maps spoken names to executables
APP_COMMANDS: Final[dict[str, str]] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "chrome": "chrome",
    "vscode": "code",
    "vs code": "code",
    "file explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "command prompt": "cmd.exe",
    "paint": "mspaint.exe",
}

# Conversation settings
MAX_HISTORY: Final[int] = 20
SILENCE_TIMEOUT_COUNT: Final[int] = 2

# Multi-model routing
MODEL_FAST: Final[str] = "llama-3.1-8b-instant"
MODEL_STRONG: Final[str] = "llama-3.3-70b-versatile"
STT_MODEL: Final[str] = "whisper-large-v3-turbo"
STT_REQUEST_TIMEOUT_SECONDS: Final[float] = 5.0
STT_FUTURE_TIMEOUT_SECONDS: Final[float] = 6.0
STT_MAX_WORKERS: Final[int] = 2

# Intents that benefit from the stronger model
COMPLEX_INTENTS: Final[frozenset[str]] = frozenset({"CONVERSATION"})

# Path to the base system prompt on disk
_PROMPT_PATH: Final[Path] = Path(__file__).parent / "system_prompt.txt"

# ---------------------------------------------------------------------------
# Runtime state — populated by setup(), None/empty until then
# ---------------------------------------------------------------------------

GROQ_API_KEY: str = ""
NEWS_API_KEY: str = ""
client: Groq | None = None
stt_client: Groq | None = None
_system_prompt: str = ""
_initialized: bool = False


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------

def setup() -> list[str]:
    """Read secrets, instantiate API clients, and load the system prompt.

    Must be called exactly once from ``main.py`` before the voice loop
    starts. Returns a list of missing required keys if any, otherwise empty list.
    """
    global GROQ_API_KEY, NEWS_API_KEY, client, stt_client, _system_prompt, _initialized

    if _initialized:
        return []

    cfg = SecureConfig()
    missing = cfg.get_missing_required_keys()

    if not missing:
        # 1. Read secrets.
        GROQ_API_KEY = cfg.get_secret("groq_api_key") or ""
        NEWS_API_KEY = cfg.get_secret("news_api_key") or ""

        # 2. Instantiate Groq clients *after* keys are verified.
        client = Groq(api_key=GROQ_API_KEY)
        stt_client = Groq(api_key=GROQ_API_KEY, timeout=STT_REQUEST_TIMEOUT_SECONDS)

        # 3. Load the base system prompt from disk.
        _system_prompt = _load_system_prompt()

        _initialized = True
        log.info("Config initialised (prompt: %d chars).", len(_system_prompt))

    return missing


def get_system_prompt() -> str:
    """Return the base system prompt loaded from ``system_prompt.txt``.

    Raises ``RuntimeError`` if :func:`setup` has not been called.
    """
    if not _initialized:
        raise RuntimeError("config.setup() must be called before accessing the system prompt")
    return _system_prompt


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _load_system_prompt() -> str:
    """Read the prompt file from disk.  Raises ``FileNotFoundError`` with
    a helpful message if the file is missing.
    """
    if not _PROMPT_PATH.exists():
        raise FileNotFoundError(
            f"System prompt not found at {_PROMPT_PATH}. "
            "Create system_prompt.txt in the project root."
        )
    text = _PROMPT_PATH.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"System prompt file is empty: {_PROMPT_PATH}")
    return text
