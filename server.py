"""WebSocket hub for Mio — real-time external client channel.

Runs an asyncio WebSocket server on a dedicated daemon thread so it
never blocks the main voice loop or audio engine.  External clients
(Chrome extensions, web dashboards, automation scripts) connect and
exchange JSON messages with the assistant.

The server bridges async WebSocket I/O into Mio's synchronous
:class:`~chat.SendQueue`, which already serialises all LLM requests
through a single worker thread.  This means a WebSocket prompt is
processed with the exact same pipeline as a voice command — same
ChatSession, same tool calling, same memory persistence.

Usage (from ``main.py``)::

    from server import WebSocketHub
    ws_hub = WebSocketHub(session, send_queue)
    ws_hub.start()

JSON Payload Contract
---------------------
**Client → Server (inbound):**

``external_prompt``::

    {
        "type": "external_prompt",
        "content": "What's the weather in Tokyo?"
    }

    Enqueues the content into the SendQueue.  The LLM reply is
    returned as a ``response`` message.

``ping``::

    {"type": "ping"}

    Health-check.  Server replies with ``{"type": "pong"}``.

**Server → Client (outbound):**

``response``::

    {
        "type": "response",
        "content": "It's 22°C and sunny in Tokyo!",
        "source": "llm"
    }

``pong``::

    {"type": "pong"}

``error``::

    {
        "type": "error",
        "content": "Missing required field: 'content'"
    }
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any, Final

from chat import ChatSession, SendQueue

log = logging.getLogger("mio")

DEFAULT_HOST: Final[str] = "localhost"
DEFAULT_PORT: Final[int] = 8765

# How long to wait for the LLM to reply before timing out the WebSocket
# request.  Matches the SendQueue default but can be tuned independently.
_LLM_TIMEOUT: Final[float] = 30.0


# ---------------------------------------------------------------------------
# WebSocketHub
# ---------------------------------------------------------------------------

class WebSocketHub:
    """Asyncio WebSocket server running on its own daemon thread.

    Lifecycle mirrors :class:`~monitor.BackgroundMonitor` and
    :class:`~summarizer.ConversationSummarizer`:

    * :meth:`start` — spins up the thread + event loop + server.
    * :meth:`stop`  — shuts everything down cleanly.

    Thread-safety: the only shared mutable state touched from the async
    handlers is :class:`~chat.SendQueue`, which is already backed by a
    ``queue.Queue`` and is safe to call from any thread.
    """

    def __init__(
        self,
        session: ChatSession,
        send_queue: SendQueue,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
    ) -> None:
        self._session = session
        self._send_queue = send_queue
        self._host = host
        self._port = port

        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: Any = None  # websockets.WebSocketServer
        self._thread: threading.Thread | None = None

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        """Launch the WebSocket server on a background daemon thread."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="mio-websocket",
        )
        self._thread.start()

    def stop(self) -> None:
        """Shut down the server and event loop cleanly."""
        if self._loop is None:
            return

        self._loop.call_soon_threadsafe(self._loop.stop)

        if self._thread:
            self._thread.join(timeout=5)

        log.info("WebSocket hub stopped.")

    # -- background thread --------------------------------------------------

    def _run_loop(self) -> None:
        """Entry point for the daemon thread — owns the event loop."""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)

        try:
            self._loop.run_until_complete(self._start_server())
            log.info(
                "WebSocket hub listening on ws://%s:%d",
                self._host, self._port,
            )
            self._loop.run_forever()
        except Exception:
            log.exception("WebSocket hub fatal error")
        finally:
            # Clean shutdown: close server, cancel remaining tasks, close loop.
            if self._server:
                self._server.close()
                self._loop.run_until_complete(self._server.wait_closed())

            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True),
                )

            self._loop.close()
            self._loop = None

    async def _start_server(self) -> None:
        """Create and store the websockets server."""
        import websockets

        self._server = await websockets.serve(
            self._handle_client,
            self._host,
            self._port,
        )

    # -- connection handler -------------------------------------------------

    async def _handle_client(self, websocket: Any) -> None:
        """Handle a single WebSocket client connection."""
        remote = websocket.remote_address
        log.info("WebSocket client connected: %s", remote)

        try:
            async for raw_message in websocket:
                response = await self._dispatch(raw_message)
                await websocket.send(json.dumps(response))
        except Exception as exc:
            # websockets raises ConnectionClosed variants on disconnect,
            # which is normal — only log unexpected errors.
            exc_name = type(exc).__name__
            if "Closed" in exc_name or "closed" in str(exc).lower():
                log.info("WebSocket client disconnected: %s", remote)
            else:
                log.error("WebSocket handler error (%s): %s", remote, exc)

    # -- message dispatch ---------------------------------------------------

    async def _dispatch(self, raw: str) -> dict[str, Any]:
        """Parse a JSON message and route to the appropriate handler."""
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return _error("Invalid JSON payload.")

        if not isinstance(payload, dict):
            return _error("Payload must be a JSON object.")

        msg_type = payload.get("type", "")

        if msg_type == "ping":
            return {"type": "pong"}

        if msg_type == "external_prompt":
            return await self._handle_prompt(payload)

        return _error(f"Unknown message type: '{msg_type}'")

    async def _handle_prompt(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Process an ``external_prompt`` message.

        Bridges async → sync by running the blocking
        :meth:`SendQueue.send` in the loop's default thread executor.
        """
        content = payload.get("content", "").strip()
        if not content:
            return _error("Missing required field: 'content'")

        log.info("WebSocket prompt received: %s", content[:80])

        # SendQueue.send() blocks until the LLM replies.  Run it in a
        # thread executor so we don't stall the asyncio event loop.
        loop = asyncio.get_running_loop()
        reply = await loop.run_in_executor(
            None,
            self._sync_send,
            content,
        )

        if not reply:
            return _error("LLM did not return a response (timeout or stale).")

        return {
            "type": "response",
            "content": reply,
            "source": "llm",
        }

    def _sync_send(self, content: str) -> str:
        """Synchronous wrapper called from the thread executor.

        No callback is passed — the reply text comes back via the return
        value, not through ``speak()``.  This is intentional: WebSocket
        clients consume text, not audio.

        ``skip_staleness=True`` ensures a concurrent voice command does
        not cause the worker to silently discard this request.
        """
        return self._send_queue.send(
            self._session,
            content,
            timeout=_LLM_TIMEOUT,
            skip_staleness=True,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _error(message: str) -> dict[str, str]:
    """Build a standardised error response."""
    return {"type": "error", "content": message}
