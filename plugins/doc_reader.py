"""Smart Document Reader plugin for Mio — reads and summarizes local text files via Groq 70B.

With native tool calling, the outer LLM extracts ``filename`` and
``location`` directly as typed parameters — eliminating the old inner
LLM extraction call that was needed under trigger matching.
"""

from __future__ import annotations

from config import MODEL_STRONG

import logging
from pathlib import Path

from groq import Groq, APITimeoutError, APIConnectionError, APIStatusError
from secure_config import SecureConfig

log = logging.getLogger(__name__)

PLUGIN_NAME = "Document Reader"

TOOL_SCHEMA = {
    "name": "read_document",
    "description": (
        "Read a local text file from the user's computer and return a spoken summary. "
        "Supports common text formats: .txt, .md, .py, .js, .json, .csv, .log, and more. "
        "Files must be inside the user's home directory for safety."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "filename": {
                "type": "string",
                "description": "The name of the file to read, e.g. 'notes.txt' or 'report.md'.",
            },
            "location": {
                "type": "string",
                "enum": ["desktop", "documents", "downloads"],
                "description": "The folder where the file is located. Defaults to 'desktop'.",
            },
        },
        "required": ["filename"],
    },
}

# Security boundary — never read outside the user's home directory
USER_HOME: Path = Path.home()

# Known spoken location aliases (mirrors file_ops.py)
KNOWN_LOCATIONS: dict[str, Path] = {
    "desktop": USER_HOME / "Desktop",
    "documents": USER_HOME / "Documents",
    "downloads": USER_HOME / "Downloads",
}

# Hard cap on characters sent to the LLM to avoid context window overflows
MAX_CHARS: int = 20_000

# Allowed text file extensions — reject binaries that would produce garbage
TEXT_EXTENSIONS: frozenset[str] = frozenset({
    ".txt", ".md", ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h",
    ".css", ".html", ".json", ".xml", ".yaml", ".yml", ".toml", ".ini",
    ".cfg", ".log", ".csv", ".sh", ".bat", ".ps1", ".rs", ".go", ".rb",
    ".sql", ".env", ".gitignore", ".dockerfile",
})

try:
    _api_key = SecureConfig().get_secret("groq_api_key")
    client = Groq(api_key=_api_key) if _api_key else None
except Exception:
    client = None


def _is_safe_path(path: Path) -> bool:
    """Verify the resolved path stays within the user's home directory."""
    try:
        path.resolve(strict=False).relative_to(USER_HOME)
        return True
    except ValueError:
        return False


def _read_file(path: Path) -> str:
    """Read a text file safely, returning its content or an error string prefixed with 'ERROR:'."""
    if not path.exists():
        return f"ERROR:I couldn't find a file called {path.name} there."

    if path.suffix.lower() not in TEXT_EXTENSIONS and path.suffix:
        return f"ERROR:I can only read text files. {path.name} looks like a binary file."

    if not _is_safe_path(path):
        return "ERROR:I can only read files inside your user folder for safety."

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except PermissionError:
        return f"ERROR:I don't have permission to read {path.name}."
    except OSError as e:
        log.error("File read error for %s: %s", path, e)
        return f"ERROR:Something went wrong reading {path.name}."

    if not text.strip():
        return f"ERROR:The file {path.name} is empty."

    return text[:MAX_CHARS]


def run(filename: str = "", location: str = "desktop", **_kwargs: object) -> str:
    """Read a local text file and return a spoken summary via Groq 70B."""
    if not client:
        return "I can't access my cloud brain to summarize files right now."

    if not filename:
        return "I need a filename to read. Try saying which file you'd like me to summarize."

    base_dir = KNOWN_LOCATIONS.get(location.lower(), KNOWN_LOCATIONS["desktop"])
    file_path = base_dir / filename

    content = _read_file(file_path)
    if content.startswith("ERROR:"):
        return content[6:]  # Strip the prefix and return the user-friendly message

    log.info("Summarizing %s (%d chars) via 70B model...", file_path.name, len(content))

    truncated_note = ""
    if len(content) == MAX_CHARS:
        truncated_note = " Note: the file was truncated to the first 20,000 characters."

    try:
        response = client.chat.completions.create(
            model=MODEL_STRONG,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a document summarizer for a voice assistant. "
                        "Summarize the following document content in 2 to 4 natural spoken sentences. "
                        "Be concise, clear, and conversational. Do not use bullet points or markdown."
                        + truncated_note
                    ),
                },
                {"role": "user", "content": content},
            ],
            temperature=0.3,
            timeout=10.0,
        )

        summary = (response.choices[0].message.content or "").strip()
        if not summary:
            return f"I read {filename} but couldn't generate a summary."
        return f"Here's what {filename} says. {summary}"

    except (APITimeoutError, APIConnectionError) as e:
        log.error("Network error during summarization: %s", e)
        return "I read the file but couldn't reach the cloud to summarize it."
    except APIStatusError as e:
        log.error("API error during summarization (status %s): %s", e.status_code, e)
        return "The cloud service returned an error while summarizing."
    except Exception as e:
        log.error("Unexpected error during summarization: %s", e)
        return "Something went wrong while summarizing the document."
