"""Rolling conversation summarizer for Mio.

Runs a daemon thread that periodically checks for unsummarized messages
in SQLite.  When the backlog exceeds a threshold, it calls Groq to
produce a dense, bulleted summary that folds in the previous summary,
then persists the result so :class:`~memory.ContextManager` can inject
it into future prompts.

This gives the LLM long-term conversational memory without growing the
context window — old messages are compressed into a rolling summary
while the deque in ``chat.py`` holds only the recent window.

Usage (from ``main.py``)::

    from summarizer import ConversationSummarizer
    summarizer = ConversationSummarizer()
    summarizer.start()
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Final

import config
import memory
from groq_errors import groq_safe

log = logging.getLogger("mio")

# ---------------------------------------------------------------------------
# Tuning knobs
# ---------------------------------------------------------------------------

# How often the worker wakes up to check for unsummarized messages.
CHECK_INTERVAL_SECONDS: Final[int] = 60

# Minimum unsummarized messages required before a summary cycle triggers.
SUMMARY_THRESHOLD: Final[int] = 20

# How many unsummarized messages to consume per cycle.  Keeps each Groq
# call focused and within token limits.
BATCH_SIZE: Final[int] = 40

# Use the fast model — summarization is a compression task, not a
# reasoning task, so the 8B model handles it well at 3x lower cost.
_SUMMARY_MODEL: Final[str] = config.MODEL_FAST

# ---------------------------------------------------------------------------
# Prompt template
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT: Final[str] = (
    "You are a precise conversation summarizer for a voice assistant named Mio. "
    "Your job is to compress conversation history into a dense, bulleted summary "
    "that preserves every important fact, preference, decision, and action taken.\n\n"
    "Rules:\n"
    "- Output ONLY the summary — no preamble, no commentary.\n"
    "- Use concise bullet points grouped by topic.\n"
    "- Preserve: user preferences, names, specific requests, decisions made, "
    "tool actions taken and their outcomes, recurring themes.\n"
    "- Drop: filler, greetings, repeated acknowledgements, trivial back-and-forth.\n"
    "- If a previous summary is provided, merge new information into it. "
    "Update any facts that have changed. Remove anything that is now stale.\n"
    "- Keep the total summary under 500 words."
)


def _build_user_prompt(
    previous_summary: str | None,
    messages: list[dict[str, Any]],
) -> str:
    """Assemble the user-role prompt for the summarization call."""
    parts: list[str] = []

    if previous_summary:
        parts.append("PREVIOUS SUMMARY (merge new info into this):")
        parts.append(previous_summary)
        parts.append("")

    parts.append("NEW MESSAGES TO INCORPORATE:")
    for msg in messages:
        role = msg["role"].upper()
        content = msg["content"]
        parts.append(f"[{role}]: {content}")

    parts.append("")
    parts.append("Produce the updated rolling summary now.")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Groq call — wrapped with retry + fallback
# ---------------------------------------------------------------------------

@groq_safe(fallback=None, max_retries=2, label="summarizer")
def _generate_summary(
    previous_summary: str | None,
    messages: list[dict[str, Any]],
) -> str | None:
    """Call Groq to produce a rolling summary.

    Returns the summary text, or ``None`` on unrecoverable failure
    (the ``@groq_safe`` fallback).
    """
    user_prompt = _build_user_prompt(previous_summary, messages)

    completion = config.client.chat.completions.create(
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        model=_SUMMARY_MODEL,
        temperature=0.3,
    )
    return completion.choices[0].message.content.strip()


# ---------------------------------------------------------------------------
# ConversationSummarizer — daemon thread
# ---------------------------------------------------------------------------

class ConversationSummarizer:
    """Background worker that periodically rolls up old messages into a
    dense summary stored in ``conversation_summaries``.

    Mirrors the :class:`~monitor.BackgroundMonitor` lifecycle pattern:
    call :meth:`start` once, :meth:`stop` to shut down gracefully.
    """

    def __init__(self) -> None:
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Launch the summarizer daemon thread."""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="mio-summarizer",
        )
        self._thread.start()
        log.info("Conversation summarizer started (interval=%ds, threshold=%d).",
                 CHECK_INTERVAL_SECONDS, SUMMARY_THRESHOLD)

    def stop(self) -> None:
        """Signal the worker to exit."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=10)
        log.info("Conversation summarizer stopped.")

    # -- main loop ----------------------------------------------------------

    def _run(self) -> None:
        """Wake periodically, check for work, summarize if needed."""
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception:
                log.exception("Summarizer cycle error")
            self._stop_event.wait(CHECK_INTERVAL_SECONDS)

    def _tick(self) -> None:
        """Single summarization cycle."""
        unsummarized = memory.get_unsummarized_messages(limit=BATCH_SIZE)

        if len(unsummarized) < SUMMARY_THRESHOLD:
            return

        log.info(
            "Summarizer triggered: %d unsummarized messages (threshold=%d).",
            len(unsummarized), SUMMARY_THRESHOLD,
        )

        # Fetch the previous rolling summary to merge into.
        latest = memory.get_latest_summary()
        previous_text = latest["summary_text"] if latest else None

        # Call Groq.
        summary_text = _generate_summary(previous_text, unsummarized)

        if summary_text is None:
            log.warning("Summarizer: Groq call failed, will retry next cycle.")
            return

        # Persist.
        covered_ids = [msg["id"] for msg in unsummarized]
        memory.save_summary(summary_text, covered_ids)

        log.info(
            "Summarizer: saved rolling summary (%d chars, %d messages covered).",
            len(summary_text), len(covered_ids),
        )
