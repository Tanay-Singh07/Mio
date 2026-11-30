"""Thread-safe LLM orchestration for Mio.

Encapsulates conversation history behind a lock so the main voice loop
and the BackgroundMonitor can safely share a single ChatSession.

A SendQueue serialises all outbound Groq requests through one daemon
worker, eliminating concurrent-call races entirely.

Supports native tool calling via the ToolRegistry.  When the LLM returns
``tool_calls`` instead of a plain text reply, this module automatically
executes them and performs a follow-up completion so the model can
synthesise a natural language answer from the tool results.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

import config
from permissions import ActionDenied, ActionPermissions
import memory
from memory import ContextManager
from config import MAX_HISTORY, MODEL_STRONG
from groq_errors import groq_safe
from tool_registry import registry as tool_registry

log = logging.getLogger("mio")

# Maximum number of consecutive tool-call rounds before we force a text
# response.  Prevents infinite loops if the model keeps requesting tools.
_MAX_TOOL_ROUNDS = 5


# ---------------------------------------------------------------------------
# ChatSession — bounded, thread-safe conversation history
# ---------------------------------------------------------------------------

class ChatSession:
    """Owns the in-memory conversation window.

    Every public method acquires ``_lock`` before touching ``_history``.
    The generation counter increments on every mutation so callers can
    detect whether the context changed between "enqueue" and "execute".
    """

    def __init__(self, maxlen: int = MAX_HISTORY, *, thread_id: int | None = None) -> None:
        self._history: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self.turn_lock = threading.Lock()
        self.thread_id = thread_id
        self._generation: int = 0

    # -- bootstrap ----------------------------------------------------------

    def restore(self, limit: int | None = None) -> int:
        """Load recent messages from SQLite into the deque.

        Returns the number of messages restored.
        """
        cap = limit if limit is not None else self._history.maxlen or MAX_HISTORY
        saved = memory.get_recent_history(cap, thread_id=self.thread_id)
        with self._lock:
            self._history.clear()
            self._history.extend(saved)
            self._generation += 1
        count = len(saved)
        if count:
            log.info("Restored %d messages from memory.", count)
        return count

    # -- mutations ----------------------------------------------------------

    def add_user(self, content: str) -> int:
        """Append a user message; persist to SQLite.

        Returns the generation *after* the append so the caller can
        pass it into :meth:`send` for staleness detection.
        """
        with self._lock:
            self._history.append({"role": "user", "content": content})
            self._generation += 1
            gen = self._generation
        memory.save_message("user", content, thread_id=self.thread_id)
        return gen

    def add_assistant(self, content: str) -> None:
        """Append an assistant message; persist to SQLite."""
        with self._lock:
            self._history.append({"role": "assistant", "content": content})
            self._generation += 1
        memory.save_message("assistant", content, thread_id=self.thread_id)

    def add_raw(self, message: dict[str, Any]) -> None:
        """Append an arbitrary message dict to the history *without* persisting.

        Used for transient entries that the LLM needs to see (tool-call
        assistant messages and tool-result messages) but that should not
        be stored long-term in SQLite.
        """
        with self._lock:
            self._history.append(message)
            self._generation += 1

    # -- queries ------------------------------------------------------------

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def build_messages(self) -> list[dict[str, Any]]:
        """Return the full prompt (system + context + history) for a Groq call.

        Composes the base system prompt from disk with dynamic context
        from :class:`~memory.ContextManager`, then appends the
        conversation history.  The snapshot is taken under the lock so
        it is always consistent.
        """
        base_prompt = config.get_system_prompt()
        dynamic_ctx = ContextManager.build_context_message() if self.thread_id is None else ""

        if dynamic_ctx:
            system_content = f"{base_prompt}\n\n---\n\n{dynamic_ctx}"
        else:
            system_content = base_prompt

        with self._lock:
            history_snapshot = list(self._history)
        return [{"role": "system", "content": system_content}] + history_snapshot


# ---------------------------------------------------------------------------
# SendQueue — serialises LLM requests through a single daemon worker
# ---------------------------------------------------------------------------

@dataclass
class _ChatRequest:
    """Internal work item for the send queue."""

    command: str
    expected_gen: int
    callback: Callable[[str], None]
    session: ChatSession
    permissions: ActionPermissions
    skip_staleness: bool = False
    done: threading.Event = field(default_factory=threading.Event)
    result: str = ""


class SendQueue:
    """Ensures only one Groq chat completion runs at a time.

    Call :meth:`send` from any thread.  The request is placed on an
    internal ``queue.Queue`` and processed by a single daemon worker,
    which eliminates concurrent-call races.  The caller blocks until the
    worker finishes (or a timeout expires).
    """

    def __init__(self) -> None:
        self._q: queue.Queue[_ChatRequest | None] = queue.Queue()
        self._worker = threading.Thread(
            target=self._run, daemon=True, name="mio-send-worker",
        )
        self._worker.start()

    # -- public API ---------------------------------------------------------

    def send(
        self,
        session: ChatSession,
        command: str,
        *,
        callback: Callable[[str], None] | None = None,
        timeout: float | None = 30.0,
        skip_staleness: bool = False,
        permissions: ActionPermissions | None = None,
    ) -> str:
        """Enqueue a user message, wait for the LLM reply, and return it.

        Parameters
        ----------
        session:
            The ChatSession that owns the conversation history.
        command:
            Raw user text.  ``add_user`` is called *here* (before
            enqueue) so the generation number is captured at submit time.
        callback:
            Optional function called with the assistant reply on the
            worker thread (e.g. ``speak``).  Errors inside the callback
            are logged but do not propagate.
        timeout:
            Maximum seconds to block for the worker to finish.
        skip_staleness:
            If ``True``, the worker will process this request even if
            the session generation has advanced since enqueue.  Use for
            external sources (WebSocket, API) where a concurrent voice
            command should not silently discard the request.

        Returns
        -------
        The assistant's reply text, or an error string if something
        went wrong.
        """
        gen = session.add_user(command)
        req = _ChatRequest(
            command=command,
            expected_gen=gen,
            callback=callback or _noop,
            session=session,
            permissions=permissions or ActionPermissions(),
            skip_staleness=skip_staleness,
        )
        self._q.put(req)
        req.done.wait(timeout=timeout)
        return req.result

    def shutdown(self, *, wait: bool = True) -> None:
        """Signal the worker to exit (best-effort)."""
        self._q.put(None)
        if wait and threading.current_thread() is not self._worker:
            self._worker.join(timeout=3)

    # -- worker -------------------------------------------------------------

    def _run(self) -> None:
        """Process requests one at a time until a ``None`` sentinel."""
        while True:
            req = self._q.get()
            if req is None:
                memory.close_connection()
                break
            try:
                self._handle(req)
            except Exception:
                log.exception("Unhandled error in send-worker")
            finally:
                req.done.set()

    def _handle(self, req: _ChatRequest) -> None:
        current_gen = req.session.generation
        if not req.skip_staleness and current_gen != req.expected_gen:
            log.info(
                "Dropping stale send (expected gen %d, now %d).",
                req.expected_gen, current_gen,
            )
            req.result = ""
            return

        # ----- Multi-turn tool-calling loop --------------------------------
        tools = tool_registry.get_all_schemas() or None

        messages = req.session.build_messages()
        for round_num in range(_MAX_TOOL_ROUNDS):
            response_message = _call_groq_chat(messages, tools=tools)
            if response_message is None or req.permissions.cancelled():
                return

            # -- Normal text reply (no tool calls) --------------------------
            if not getattr(response_message, "tool_calls", None):
                reply = response_message.content or ""
                if reply:
                    req.session.add_assistant(reply)
                req.result = reply
                try:
                    req.callback(reply)
                except Exception:
                    log.exception("Callback error after LLM reply")
                return

            # -- Tool-call response: execute each tool ----------------------
            log.info(
                "LLM requested %d tool call(s) (round %d).",
                len(response_message.tool_calls), round_num + 1,
            )

            # 1. Append the assistant's tool-call message to history so the
            #    follow-up completion can see it.
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": response_message.content or None,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in response_message.tool_calls
                ],
            }
            messages.append(assistant_msg)

            # 2. Execute each tool and append results.
            for tc in response_message.tool_calls:
                fn_name = tc.function.name
                try:
                    arguments = json.loads(tc.function.arguments or "{}") or {}
                except (json.JSONDecodeError, TypeError) as exc:
                    log.error("Failed to parse arguments for %s: %s", fn_name, exc)
                    arguments = {}

                if not isinstance(arguments, dict):
                    arguments = {}
                try:
                    result = tool_registry.execute_tool(fn_name, arguments, req.permissions)
                except ActionDenied as exc:
                    req.result = str(exc)
                    req.session.add_assistant(req.result)
                    req.callback(req.result)
                    return

                tool_result_msg: dict[str, Any] = {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": result,
                }
                messages.append(tool_result_msg)

            # Loop back: the next iteration will build_messages() with the
            # tool results included, and the LLM can either respond with
            # text or request more tools.

        # If we exhaust _MAX_TOOL_ROUNDS without a text reply, force one.
        log.warning(
            "Tool-call loop hit %d rounds; forcing text response.",
            _MAX_TOOL_ROUNDS,
        )
        final_msg = _call_groq_chat(messages, tools=None)
        reply = (final_msg.content or "") if final_msg and not req.permissions.cancelled() else ""
        if reply:
            req.session.add_assistant(reply)
        req.result = reply
        try:
            req.callback(reply)
        except Exception:
            log.exception("Callback error after forced text reply")


# ---------------------------------------------------------------------------
# Groq API call — now returns the raw message object for tool-call inspection
# ---------------------------------------------------------------------------

@groq_safe(
    fallback=None,
    label="chat_completion",
)
def _call_groq_chat(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
) -> Any:
    """Single Groq chat completion, wrapped with retry + fallback.

    Returns the ``choices[0].message`` object so the caller can inspect
    both ``.content`` and ``.tool_calls``.
    """
    kwargs: dict[str, Any] = {
        "messages": messages,
        "model": MODEL_STRONG,
    }
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"

    completion = config.client.chat.completions.create(**kwargs)
    return completion.choices[0].message


def _noop(_msg: str) -> None:
    """Default no-op callback."""
