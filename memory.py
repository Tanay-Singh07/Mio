"""Persistent memory and conversation history for Mio (SQLite-backed).

Also exposes :class:`ContextManager`, which assembles a dynamic context
block from stored preferences, usage patterns, reminders, and a rolling
conversation summary for injection into the LLM prompt.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Final

log = logging.getLogger("mio")

DB_PATH: Final[Path] = Path(__file__).parent / "mio_memory.db"

# Thread-local storage — each thread (main loop, BackgroundMonitor,
# summarizer) gets its own cached connection, avoiding both repeated
# open/close churn and cross-thread sqlite3 access violations.
_local = threading.local()


def _get_connection() -> sqlite3.Connection:
    """Return a thread-local cached connection to the memory database.

    On first call per thread: opens the connection, applies PRAGMAs, and
    ensures tables exist.  Subsequent calls on the same thread return the
    already-open connection with zero overhead.
    """
    if getattr(_local, "conn", None) is None:
        # First call on this thread - full initialization
        conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _ensure_tables(conn)

        # Cache for all future calls on this thread
        _local.conn = conn

    return _local.conn


def _ensure_tables(conn: sqlite3.Connection) -> None:
    """Create tables if they don't exist."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS conversation_history (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            role        TEXT    NOT NULL,
            content     TEXT    NOT NULL,
            created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS user_preferences (
            key         TEXT    PRIMARY KEY,
            value       TEXT    NOT NULL,
            updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS command_stats (
            command     TEXT    PRIMARY KEY,
            intent      TEXT    NOT NULL,
            count       INTEGER NOT NULL DEFAULT 1,
            last_used   TEXT    NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS reminders (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            message     TEXT    NOT NULL,
            remind_at   TEXT    NOT NULL,
            spoken      INTEGER NOT NULL DEFAULT 0,
            created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS conversation_summaries (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            summary_text        TEXT    NOT NULL,
            created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
            covered_message_ids TEXT    NOT NULL DEFAULT '[]'
        );
    """)
    conn.commit()


# --- Conversation History ---

def save_message(role: str, content: str) -> None:
    """Persist a conversation message."""
    conn = _get_connection()
    conn.execute(
        "INSERT INTO conversation_history (role, content, created_at) VALUES (?, ?, ?)",
        (role, content, datetime.now().isoformat()),
    )
    conn.commit()


def get_recent_history(limit: int = 20) -> list[dict[str, str]]:
    """Load the most recent conversation messages."""
    conn = _get_connection()
    rows = conn.execute(
        "SELECT role, content FROM conversation_history ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def get_history_count() -> int:
    """Return total number of stored messages."""
    conn = _get_connection()
    row = conn.execute("SELECT COUNT(*) AS c FROM conversation_history").fetchone()
    return row["c"]


# --- User Preferences ---

def set_preference(key: str, value: Any) -> None:
    """Store a user preference (JSON-serialised)."""
    conn = _get_connection()
    conn.execute(
        "INSERT INTO user_preferences (key, value, updated_at) "
        "VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value), datetime.now().isoformat()),
    )
    conn.commit()


def get_preference(key: str, default: Any = None) -> Any:
    """Retrieve a user preference."""
    conn = _get_connection()
    row = conn.execute(
        "SELECT value FROM user_preferences WHERE key = ?", (key,),
    ).fetchone()
    return json.loads(row["value"]) if row else default


def get_all_preferences() -> dict[str, Any]:
    """Return all stored preferences."""
    conn = _get_connection()
    rows = conn.execute("SELECT key, value FROM user_preferences").fetchall()
    return {r["key"]: json.loads(r["value"]) for r in rows}


# --- Command Statistics ---

def record_command(command: str, intent: str) -> None:
    """Track how often each command/intent is used."""
    conn = _get_connection()
    conn.execute(
        "INSERT INTO command_stats (command, intent, count, last_used) "
        "VALUES (?, ?, 1, ?) "
        "ON CONFLICT(command) DO UPDATE SET "
        "count = count + 1, last_used = excluded.last_used",
        (command.lower().strip(), intent, datetime.now().isoformat()),
    )
    conn.commit()


def get_top_commands(limit: int = 10) -> list[dict[str, Any]]:
    """Return the most frequently used commands."""
    conn = _get_connection()
    rows = conn.execute(
        "SELECT command, intent, count, last_used "
        "FROM command_stats ORDER BY count DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_top_intents() -> list[dict[str, Any]]:
    """Return aggregate usage per intent category."""
    conn = _get_connection()
    rows = conn.execute(
        "SELECT intent, SUM(count) AS total "
        "FROM command_stats GROUP BY intent ORDER BY total DESC",
    ).fetchall()
    return [dict(r) for r in rows]


# --- Reminders ---

def add_reminder(message: str, remind_at: str) -> int:
    """Create a reminder. remind_at is an ISO datetime string. Returns the reminder id."""
    conn = _get_connection()
    cur = conn.execute(
        "INSERT INTO reminders (message, remind_at, created_at) VALUES (?, ?, ?)",
        (message, remind_at, datetime.now().isoformat()),
    )
    conn.commit()
    return cur.lastrowid


def get_due_reminders() -> list[dict[str, Any]]:
    """Return all reminders that are due and haven't been spoken yet."""
    now = datetime.now().isoformat()
    conn = _get_connection()
    rows = conn.execute(
        "SELECT id, message, remind_at FROM reminders "
        "WHERE spoken = 0 AND remind_at <= ?",
        (now,),
    ).fetchall()
    return [dict(r) for r in rows]


def mark_reminder_spoken(reminder_id: int) -> None:
    """Mark a reminder as spoken so it won't trigger again."""
    conn = _get_connection()
    conn.execute(
        "UPDATE reminders SET spoken = 1 WHERE id = ?", (reminder_id,),
    )
    conn.commit()


def get_pending_reminders() -> list[dict[str, Any]]:
    """Return all unspoken reminders (for status display)."""
    conn = _get_connection()
    rows = conn.execute(
        "SELECT id, message, remind_at FROM reminders WHERE spoken = 0 ORDER BY remind_at",
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Conversation Summaries — rolling summarization support
# ---------------------------------------------------------------------------

def save_summary(summary_text: str, covered_message_ids: list[int]) -> int:
    """Persist a new rolling conversation summary.

    Parameters
    ----------
    summary_text:
        The dense summary produced by the summarizer.
    covered_message_ids:
        The ``conversation_history.id`` values that this summary covers.
        Stored as a JSON array so the summarizer knows where to resume.

    Returns the new summary row id.
    """
    conn = _get_connection()
    cur = conn.execute(
        "INSERT INTO conversation_summaries (summary_text, created_at, covered_message_ids) "
        "VALUES (?, ?, ?)",
        (summary_text, datetime.now().isoformat(), json.dumps(covered_message_ids)),
    )
    conn.commit()
    log.info(
        "Saved summary #%d covering %d messages (ids %d–%d).",
        cur.lastrowid, len(covered_message_ids),
        covered_message_ids[0] if covered_message_ids else 0,
        covered_message_ids[-1] if covered_message_ids else 0,
    )
    return cur.lastrowid


def get_latest_summary() -> dict[str, Any] | None:
    """Retrieve the most recent conversation summary.

    Returns a dict with keys ``id``, ``summary_text``, ``created_at``,
    ``covered_message_ids`` (as a Python list), or ``None`` if no
    summaries exist yet.
    """
    conn = _get_connection()
    row = conn.execute(
        "SELECT id, summary_text, created_at, covered_message_ids "
        "FROM conversation_summaries ORDER BY id DESC LIMIT 1",
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "summary_text": row["summary_text"],
        "created_at": row["created_at"],
        "covered_message_ids": json.loads(row["covered_message_ids"]),
    }


def get_unsummarized_messages(limit: int = 20) -> list[dict[str, Any]]:
    """Fetch conversation messages that have not been covered by any summary.

    Looks up the highest message id in the latest summary's
    ``covered_message_ids`` and returns all messages with a higher id,
    oldest first.  If no summaries exist yet, returns the oldest
    ``limit`` messages from the entire history.

    Each returned dict contains ``id``, ``role``, ``content``, and
    ``created_at``.  The ``id`` is needed so the caller can record
    which messages the next summary covers.
    """
    conn = _get_connection()
    latest = get_latest_summary()

    if latest and latest["covered_message_ids"]:
        high_water = max(latest["covered_message_ids"])
        rows = conn.execute(
            "SELECT id, role, content, created_at "
            "FROM conversation_history "
            "WHERE id > ? "
            "ORDER BY id ASC LIMIT ?",
            (high_water, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, role, content, created_at "
            "FROM conversation_history "
            "ORDER BY id ASC LIMIT ?",
            (limit,),
        ).fetchall()

    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# ContextManager — dynamic context injection for the LLM prompt
# ---------------------------------------------------------------------------

# Cap how many items each section contributes to avoid bloating the prompt.
_MAX_INTENT_LINES: Final[int] = 5
_MAX_PREFERENCE_LINES: Final[int] = 10
_MAX_REMINDER_LINES: Final[int] = 5


class ContextManager:
    """Assembles a dynamic context block from persistent memory.

    The output of :meth:`build_context_message` is designed to sit
    between the base system prompt and the conversation history,
    giving the LLM awareness of the user's habits, preferences,
    upcoming reminders, and prior conversation context without
    hardcoding any of it.
    """

    @staticmethod
    def build_context_message(user_id: str = "default") -> str:
        """Fetch preferences, usage patterns, reminders, and the rolling
        summary, then format them into a structured string for prompt
        injection.

        Parameters
        ----------
        user_id:
            Reserved for future multi-user support.  Currently ignored
            (all data is single-user).

        Returns
        -------
        A formatted context string ready for injection, or ``""`` if
        there is nothing meaningful to inject.
        """
        sections: list[str] = []

        _append_conversation_summary(sections)
        _append_preferences(sections)
        _append_usage_patterns(sections)
        _append_reminders(sections)
        _append_session_stats(sections)

        if not sections:
            return ""

        header = "DYNAMIC USER CONTEXT (populated from memory):"
        return header + "\n\n" + "\n\n".join(sections)


# ---------------------------------------------------------------------------
# Section builders (private helpers)
# ---------------------------------------------------------------------------

def _append_conversation_summary(sections: list[str]) -> None:
    """Inject the rolling conversation summary at the top of the context.

    This gives the LLM awareness of topics and facts from conversations
    that have long since fallen out of the active message window.
    """
    latest = get_latest_summary()
    if not latest:
        return

    sections.append(
        "PREVIOUS CONVERSATION SUMMARY:\n" + latest["summary_text"]
    )


def _append_preferences(sections: list[str]) -> None:
    """Add the user preferences section if any exist."""
    prefs = get_all_preferences()
    if not prefs:
        return

    lines = ["USER PREFERENCES:"]
    for key, value in list(prefs.items())[:_MAX_PREFERENCE_LINES]:
        lines.append(f"  {key}: {value}")
    sections.append("\n".join(lines))


def _append_usage_patterns(sections: list[str]) -> None:
    """Add the top-intent summary so the LLM knows the user's habits."""
    intents = get_top_intents()
    if not intents:
        return

    lines = ["USAGE PATTERNS (what this user does most):"]
    for item in intents[:_MAX_INTENT_LINES]:
        lines.append(f"  {item['intent']}: {item['total']} requests")
    sections.append("\n".join(lines))


def _append_reminders(sections: list[str]) -> None:
    """Add pending reminders so the LLM can reference them naturally."""
    pending = get_pending_reminders()
    if not pending:
        return

    lines = ["ACTIVE REMINDERS:"]
    for r in pending[:_MAX_REMINDER_LINES]:
        lines.append(f"  - {r['message']} (due: {r['remind_at']})")
    sections.append("\n".join(lines))


def _append_session_stats(sections: list[str]) -> None:
    """Add a one-line session stat for personality continuity."""
    count = get_history_count()
    if count == 0:
        sections.append("SESSION: This is a brand-new user. Be extra welcoming.")
        return

    sections.append(
        f"SESSION: {count} total messages exchanged so far. "
        "The user is a returning user — reference past context when relevant."
    )
