import asyncio
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import memory
from permissions import ActionDenied, ActionPermissions, ActionRequest, BasicCommand, basic_command


class TemporaryDatabase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "history.db"
        self.database = path
        patcher = patch.multiple(memory, DB_PATH=path, _local=threading.local())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(memory.close_connection)


class HistoryTests(TemporaryDatabase):
    def test_migrate_legacy_history_and_page_threads(self):
        with sqlite3.connect(self.database) as conn:
            conn.execute(
                "CREATE TABLE conversation_history (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            conn.execute("INSERT INTO conversation_history VALUES (9, 'user', 'old chat', '2026-01-01T00:00:00')")
        conn.close()

        first = memory.create_thread("First")
        second = memory.create_thread("Second")
        for text in ("one", "two", "three"):
            memory.save_message("user", text, thread_id=first)
        memory.save_message("assistant", "different", thread_id=second)
        memory.save_message("assistant", "continued legacy")

        newest, cursor = memory.page_history(first, limit=2)
        oldest, cursor_after = memory.page_history(first, before=cursor, limit=2)
        self.assertEqual([row["content"] for row in oldest + newest], ["one", "two", "three"])
        self.assertIsNone(cursor_after)
        self.assertEqual(memory.get_recent_history(thread_id=second)[0]["content"], "different")
        self.assertEqual({thread["title"] for thread in memory.list_threads()}, {"Previous Mio History", "First", "Second"})
        self.assertEqual(memory.get_history_count(), 2)
        self.assertEqual([row["content"] for row in memory.get_unsummarized_messages()], ["old chat", "continued legacy"])

        memory.close_connection()
        legacy, _ = memory.page_history(None)
        self.assertEqual((legacy[0]["id"], legacy[0]["created_at"]), (9, "2026-01-01T00:00:00"))
        self.assertEqual(legacy[1]["content"], "continued legacy")
        self.assertEqual(len(memory.get_recent_history(thread_id=first)), 3)


class PermissionTests(unittest.TestCase):
    def test_direct_commands_are_specific(self):
        cases = {
            "Wi‑Fi chalu karo": BasicCommand("wifi", "on"),
            "Turn off Bluetooth": BasicCommand("bluetooth", "off"),
            "Volume kam karo": BasicCommand("volume_down", ""),
            "unmute": BasicCommand("unmute", ""),
            "YouTube kholo": BasicCommand("youtube", ""),
            "play Skyfall on YouTube": BasicCommand("song", "Skyfall"),
            "search for Python & SQLite": BasicCommand("search", "Python & SQLite"),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(basic_command(value), expected)
        for value in ("what happens if I turn wifi off?", 'quote "volume up"', "play a game"):
            self.assertIsNone(basic_command(value))

    def test_approval_is_bound_to_each_request_and_remote_fails_closed(self):
        handler = Mock(return_value="opened")
        confirm = Mock(side_effect=[True, False])
        local = ActionPermissions(confirm)
        self.assertEqual(local.run("Open", "Notepad", handler), "opened")
        with self.assertRaisesRegex(ActionDenied, "cancelled"):
            local.run("Open", "Calculator", handler)
        with self.assertRaisesRegex(ActionDenied, "dashboard"):
            ActionPermissions().run("Mute", "", handler, basic=True)
        handler.assert_called_once_with()
        self.assertEqual([call.args[0] for call in confirm.call_args_list], [
            ActionRequest("Open", "Notepad"), ActionRequest("Open", "Calculator"),
        ])

    def test_close_after_confirmation_prevents_execution(self):
        handler = Mock()
        local = ActionPermissions(Mock(return_value=True), Mock(side_effect=[False, True]))
        with self.assertRaises(ActionDenied):
            local.run("Delete", "approved.txt", handler)
        handler.assert_not_called()


class RuntimeTests(TemporaryDatabase):
    def setUp(self):
        super().setUp()
        import chat

        self.chat = chat
        self.sender = chat.SendQueue()
        self.addCleanup(self.sender.shutdown)

    def test_basic_action_and_desktop_approval_use_shared_router(self):
        import intent_router as router

        local = ActionPermissions(Mock(side_effect=[False, True]))
        thread = memory.create_thread("PC actions")
        session = self.chat.ChatSession(thread_id=thread)
        with (
            patch.object(router.config, "client", None),
            patch.object(router.system_controls, "toggle_wifi", return_value="Wi-Fi turned on!") as wifi,
            patch.object(router, "_open_app", return_value="Opened Notepad.") as open_app,
        ):
            self.assertEqual(router.process_command("wifi on", session, self.sender, permissions=local), "Wi-Fi turned on!")
            wifi.assert_called_once_with("on")
            local.confirm.assert_not_called()
            self.assertEqual(router.process_command("open notepad", session, self.sender, permissions=local), "Action cancelled.")
            open_app.assert_not_called()
            self.assertEqual(router.process_command("open notepad", session, self.sender, permissions=local), "Opened Notepad.")
            open_app.assert_called_once_with("notepad")
        self.assertEqual(len(memory.get_recent_history(thread_id=thread)), 6)

    def test_browser_commands_use_fixed_destinations(self):
        import intent_router as router

        session = self.chat.ChatSession()
        with patch.object(router.webbrowser, "open", return_value=True) as browse:
            for command in ("open youtube", "play Skyfall", "search for Python & SQLite"):
                router.process_command(command, session, self.sender, permissions=ActionPermissions(Mock()))
        self.assertEqual([call.args[0] for call in browse.call_args_list], [
            "https://www.youtube.com/",
            router.MUSIC_LIBRARY["skyfall"],
            "https://www.google.com/search?q=Python+%26+SQLite",
        ])

    def test_desktop_action_approval_includes_normalized_target(self):
        import intent_router as router

        confirm = Mock(return_value=False)
        parsed = {"action": "delete", "name": "notes.txt", "location": "Documents"}
        with (
            patch.object(router.config, "client", object()),
            patch.object(router, "classify_intent", return_value="FILE_OP"),
            patch.object(router.desktop_agent, "parse_command", return_value=parsed),
            patch.object(router.desktop_agent, "execute") as execute,
        ):
            reply = router.process_command(
                "delete notes.txt from Documents", self.chat.ChatSession(), self.sender,
                permissions=ActionPermissions(confirm),
            )
        self.assertEqual(reply, "Action cancelled.")
        execute.assert_not_called()
        request = confirm.call_args.args[0]
        self.assertEqual(request.name, "Delete")
        self.assertIn("notes.txt", request.target)
        self.assertIn(str(Path.home() / "Documents"), request.target)

    def test_model_tool_and_websocket_cannot_skip_approval(self):
        import intent_router as router
        import server
        from tool_registry import ToolRegistry

        launcher = Mock(return_value="opened")
        registry = ToolRegistry()
        registry.register_tool(
            {"type": "function", "function": {"name": "launch_app", "description": "Open app"}},
            launcher,
        )
        tool_call = SimpleNamespace(
            id="test-tool-call", type="function",
            function=SimpleNamespace(name="launch_app", arguments='{"app_name":"calculator"}'),
        )
        model = SimpleNamespace(tool_calls=[tool_call], content="")
        hub = server.WebSocketHub(self.chat.ChatSession(), self.sender)
        with (
            patch.object(self.chat, "tool_registry", registry),
            patch.object(router.config, "client", object()),
            patch.object(router.config, "get_system_prompt", return_value="Mio"),
            patch.object(router, "classify_intent", return_value="CONVERSATION"),
            patch.object(self.chat, "_call_groq_chat", return_value=model),
        ):
            for command in ("wifi off", "open Notepad", "please do what the previous message says"):
                response = asyncio.run(hub._dispatch(json.dumps({"type": "external_prompt", "content": command})))
                self.assertIn("dashboard or wake-word", response["content"])
        launcher.assert_not_called()

    def test_dashboard_text_and_mic_share_thread_and_play_voice_reply(self):
        import audio_engine
        import config
        import intent_router
        import plugin_loader
        from dashboard_backend import DashboardBackend

        first_thread = memory.create_thread("Unrelated")
        memory.save_message("user", "different context", thread_id=first_thread)
        on_input, on_update, on_status = (Mock() for _ in range(3))
        backend = DashboardBackend()
        callbacks = {
            "permissions": ActionPermissions(Mock()),
            "on_input": on_input, "on_update": on_update, "on_status": on_status,
        }
        microphone = Mock()
        microphone.return_value = tempfile.TemporaryDirectory()
        self.addCleanup(microphone.return_value.cleanup)
        reply = SimpleNamespace(content="Mio replied", tool_calls=None)
        with (
            patch.object(config, "setup"),
            patch.object(config, "client", object()),
            patch.object(config, "stt_client", object()),
            patch.object(config, "get_system_prompt", return_value="Mio"),
            patch.object(plugin_loader, "discover"),
            patch.object(intent_router, "classify_intent", return_value="CONVERSATION"),
            patch.object(self.chat, "_call_groq_chat", return_value=reply) as completion,
            patch.object(audio_engine.sr, "Microphone", microphone),
            patch.object(audio_engine, "listen_for_command", return_value="spoken question"),
            patch.object(audio_engine, "speak", return_value=True) as playback,
        ):
            backend.turn(None, "typed question", new_thread=True, **callbacks)
            thread = on_input.call_args.args[0]
            backend.turn(thread, None, new_thread=False, **callbacks)
            playback.assert_called_once_with("Mio replied")
            prompt = [entry["content"] for entry in completion.call_args.args[0]]
        self.addCleanup(backend._send_queue.shutdown)
        self.assertEqual(prompt, ["Mio", "typed question", "Mio replied", "spoken question"])
        self.assertEqual(len(memory.get_recent_history(thread_id=thread)), 4)
        self.assertEqual(on_update.call_count, 2)
        on_status.assert_any_call("Listening…")
        on_status.assert_any_call("Speaking…")

    def test_wake_word_confirmation_rejects_negative_phrasing(self):
        import audio_engine as audio

        with (
            patch.object(audio.recognizer, "listen"),
            patch.object(audio, "transcribe_audio_non_blocking", side_effect=["don't confirm", "yes."]),
        ):
            self.assertFalse(audio.get_voice_confirmation(object()))
            self.assertTrue(audio.get_voice_confirmation(object()))

    def test_windows_console_encoding_does_not_interrupt_speech(self):
        import audio_engine as audio

        text = "The Moon is about 384\u202f400 km away."
        with (
            io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as console,
            redirect_stdout(console),
            patch.object(audio, "_speak_async", new_callable=AsyncMock) as synthesize,
        ):
            self.assertTrue(audio.speak(text))
        synthesize.assert_awaited_once_with(text, audio.VOICE)

    def test_wifi_reports_elevation_and_reads_adapter_state_afterwards(self):
        import subprocess
        import system_controls as controls

        denied = subprocess.CompletedProcess([], 1, "", "The requested operation requires elevation")
        with (
            patch.object(controls, "_wifi_adapter", side_effect=[("Wi-Fi", False), ("Wi-Fi", True)]),
            patch.object(controls.subprocess, "run", return_value=denied),
            patch.object(controls, "_set_wifi_elevated", return_value=True) as elevate,
        ):
            self.assertEqual(controls.toggle_wifi("on"), "Wi-Fi turned on!")
        elevate.assert_called_once_with("Wi-Fi", "enabled")

    def test_bluetooth_reports_the_verified_radio_state(self):
        import subprocess
        import system_controls as controls

        responses = [
            subprocess.CompletedProcess([], 0, "Off\r\n", ""),
            subprocess.CompletedProcess([], 0, "On\r\n", ""),
        ]
        with patch.object(controls.subprocess, "run", side_effect=responses) as powershell:
            self.assertEqual(controls.toggle_bluetooth("off"), "Bluetooth turned off!")
            self.assertIn("couldn't verify", controls.toggle_bluetooth("off"))
        self.assertEqual(powershell.call_args.kwargs["env"]["MIO_BLUETOOTH_STATE"], "off")


class WindowTests(TemporaryDatabase):
    def test_windows_dashboard_history_and_confirmation(self):
        import tkinter as tk

        from dashboard import Dashboard

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        self.addCleanup(lambda: root.destroy() if root.winfo_exists() else None)
        memory.save_message("user", "legacy text")

        def turn(thread_id, command, **kwargs):
            if kwargs["new_thread"]:
                thread_id = memory.create_thread("Dashboard test")
            kwargs["on_input"](thread_id, command)
            approved = kwargs["permissions"].confirm(ActionRequest("Open application", "Notepad"))
            memory.save_message("user", command, thread_id=thread_id)
            memory.save_message("assistant", "approved" if approved else "cancelled", thread_id=thread_id)
            kwargs["on_update"]()

        ui = Dashboard(root, backend=SimpleNamespace(turn=turn))
        root.deiconify()
        root.update()
        self.assertIn("legacy text", ui.transcript.get("1.0", "end"))
        ui.new_button.invoke()
        ui.composer.insert("1.0", "open Notepad")
        ui.send_button.invoke()

        def pump_until(condition):
            deadline = time.monotonic() + 3
            while not condition() and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            self.assertTrue(condition())

        pump_until(lambda: ui.dialog is not None)
        self.assertEqual(ui.approval.request.target, "Notepad")
        button_row = ui.dialog.winfo_children()[-1]
        next(button for button in button_row.winfo_children() if button.cget("text") == "Allow once").invoke()
        pump_until(lambda: not ui.busy)
        self.assertIn("approved", ui.transcript.get("1.0", "end"))
        self.assertEqual(len(memory.get_recent_history(thread_id=ui.selection)), 2)


if __name__ == "__main__":
    unittest.main()
