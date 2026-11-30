"""Connect dashboard turns to Mio's existing conversation and audio services."""

from __future__ import annotations

from typing import Callable

import memory
from permissions import ActionPermissions


class DashboardError(Exception):
    """An error that the dashboard can display directly."""


class DashboardBackend:
    def __init__(self) -> None:
        self._send_queue = None
        self._plugins_loaded = False

    def close(self) -> None:
        if self._send_queue is not None:
            self._send_queue.shutdown(wait=False)

    def turn(
        self,
        thread_id: int | None,
        command: str | None,
        *,
        new_thread: bool,
        permissions: ActionPermissions,
        on_input: Callable[[int | None, str], None],
        on_update: Callable[[], None],
        on_status: Callable[[str], None],
    ) -> None:
        """Handle typed text or one microphone turn on a background thread."""
        import config
        import plugin_loader
        from chat import ChatSession, SendQueue
        from intent_router import process_command

        config.setup()
        if permissions.cancelled():
            return
        if config.client is not None and not self._plugins_loaded:
            plugin_loader.discover()
            self._plugins_loaded = True
        if self._send_queue is None:
            self._send_queue = SendQueue()

        voice_turn = command is None
        if voice_turn:
            if config.stt_client is None:
                raise DashboardError("Set up your Groq key before using the microphone.")
            from audio_engine import listen_for_command, sr

            on_status("Listening…")
            try:
                with sr.Microphone() as source:
                    command = listen_for_command(source)
            except (OSError, AttributeError) as exc:
                raise DashboardError("Microphone unavailable. Check Windows microphone settings.") from exc
            if not command:
                raise DashboardError("I couldn't transcribe that. Try the mic again or type a message.")

        if permissions.cancelled():
            return
        if new_thread:
            title = " ".join(command.split())
            thread_id = memory.create_thread(title if len(title) <= 46 else title[:43].rstrip() + "…")
        on_input(thread_id, command)
        on_status("Working…")

        session = ChatSession(thread_id=thread_id)
        session.restore()
        reply = process_command(command, session, self._send_queue, permissions=permissions)
        on_update()

        if not reply and not permissions.cancelled():
            raise DashboardError("Mio couldn't get a reply. Check your connection and try again.")
        if voice_turn and reply and not permissions.cancelled():
            from audio_engine import speak

            on_status("Speaking…")
            if not speak(reply):
                raise DashboardError("The reply is saved. Voice playback was unavailable.")
