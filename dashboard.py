"""The local Windows chat and permission dashboard."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import ttk
from typing import Any

import memory
from dashboard_backend import DashboardBackend, DashboardError
from permissions import ActionPermissions, ActionRequest

log = logging.getLogger("mio")

BACKGROUND = "#111519"
SIDEBAR = "#171D22"
PANEL = "#1D252C"
OUTLINE = "#36434B"
TEXT = "#EFF4F2"
MUTED = "#A5B2B8"
ACCENT = "#ACEBCB"
DARK_INK = "#132019"
FONT = "Segoe UI"
APPROVAL_SECONDS = 30
DRAFT = object()


@dataclass
class PendingApproval:
    request: ActionRequest
    deadline: float = field(default_factory=lambda: monotonic() + APPROVAL_SECONDS)
    finished: Event = field(default_factory=Event)
    allowed: bool = False

    def resolve(self, allowed: bool) -> None:
        self.allowed = allowed and monotonic() < self.deadline
        self.finished.set()

    def wait(self) -> bool:
        return self.finished.wait(max(0, self.deadline - monotonic())) and self.allowed


class Dashboard:
    def __init__(self, root: tk.Tk, backend: DashboardBackend | None = None) -> None:
        self.root = root
        self.backend = backend or DashboardBackend()
        self.events: SimpleQueue[tuple[str, Any]] = SimpleQueue()
        self.closing = Event()
        self.approval: PendingApproval | None = None
        self.dialog: tk.Toplevel | None = None
        self.busy = False
        self.selection = DRAFT
        self.thread_ids: list[int | None] = []
        self.rows: list[dict[str, Any]] = []
        self.older_cursor: int | None = None

        root.title("Mio")
        root.geometry("1100x720")
        root.minsize(680, 460)
        root.configure(bg=BACKGROUND)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._refresh_threads()
        self._select(self.thread_ids[0] if self.thread_ids else DRAFT)
        self.composer.focus_set()

    def _build(self) -> None:
        sidebar = tk.Frame(self.root, bg=SIDEBAR, width=255)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="Mio", bg=SIDEBAR, fg=ACCENT, font=(FONT, 26, "bold")).pack(
            anchor="w", padx=22, pady=(22, 17),
        )
        self.new_button = self._button(sidebar, "+  New Chat", self._new_chat, primary=True)
        self.new_button.pack(fill="x", padx=18, ipady=4)
        tk.Label(sidebar, text="Chats", bg=SIDEBAR, fg=MUTED, font=(FONT, 10, "bold")).pack(
            anchor="w", padx=23, pady=(23, 7),
        )
        chat_list = tk.Frame(sidebar, bg=SIDEBAR)
        chat_list.pack(fill="both", expand=True, padx=(14, 10), pady=(0, 14))
        scrollbar = ttk.Scrollbar(chat_list, orient="vertical")
        self.thread_list = tk.Listbox(
            chat_list, bg=SIDEBAR, fg=TEXT, selectbackground=OUTLINE, selectforeground=TEXT,
            font=(FONT, 11), activestyle="none", borderwidth=0, highlightthickness=0,
            exportselection=False, yscrollcommand=scrollbar.set,
        )
        scrollbar.configure(command=self.thread_list.yview)
        scrollbar.pack(side="right", fill="y")
        self.thread_list.pack(side="left", fill="both", expand=True)
        self.thread_list.bind("<<ListboxSelect>>", self._on_thread_selected)

        area = tk.Frame(self.root, bg=BACKGROUND)
        area.pack(fill="both", expand=True, padx=25, pady=(20, 12))
        header = tk.Frame(area, bg=BACKGROUND)
        header.pack(fill="x", pady=(0, 10))
        self.title = tk.Label(header, bg=BACKGROUND, fg=TEXT, font=(FONT, 21, "bold"), anchor="w")
        self.title.pack(side="left", fill="x", expand=True)
        self.older_button = self._button(header, "Load older messages", self._load_older)
        self.older_button.pack(side="right")

        transcript_frame = tk.Frame(area, bg=PANEL, highlightbackground=OUTLINE, highlightthickness=1)
        transcript_frame.pack(fill="both", expand=True)
        transcript_scroll = ttk.Scrollbar(transcript_frame, orient="vertical")
        self.transcript = tk.Text(
            transcript_frame, bg=PANEL, fg=TEXT, font=(FONT, 12), wrap="word",
            padx=21, pady=15, spacing2=3, borderwidth=0, highlightthickness=0,
            state="disabled", cursor="arrow", yscrollcommand=transcript_scroll.set,
        )
        self.transcript.tag_configure("user", foreground=ACCENT, font=(FONT, 10, "bold"), spacing1=10)
        self.transcript.tag_configure("assistant", foreground=TEXT, font=(FONT, 10, "bold"), spacing1=10)
        self.transcript.tag_configure("time", foreground=MUTED, font=(FONT, 9))
        self.transcript.tag_configure("empty", foreground=MUTED)
        transcript_scroll.configure(command=self.transcript.yview)
        transcript_scroll.pack(side="right", fill="y")
        self.transcript.pack(side="left", fill="both", expand=True)

        toolbar = tk.Frame(area, bg=BACKGROUND)
        toolbar.pack(fill="x", pady=(14, 0))
        self.composer = tk.Text(
            toolbar, bg=PANEL, fg=TEXT, insertbackground=TEXT, font=(FONT, 12), wrap="word",
            padx=12, pady=8, height=2, width=1, borderwidth=0, highlightthickness=1,
            highlightbackground=OUTLINE, highlightcolor=ACCENT,
        )
        self.composer.pack(side="left", fill="both", expand=True)
        self.composer.bind("<Return>", self._enter)
        self.composer.bind("<Shift-Return>", lambda _event: None)
        self.mic_button = self._button(toolbar, "Mic", lambda: self._submit(None))
        self.mic_button.pack(side="left", fill="y", padx=(9, 0), ipadx=5)
        self.send_button = self._button(toolbar, "Send", self._send_text, primary=True)
        self.send_button.pack(side="left", fill="y", padx=(8, 0), ipadx=4)
        self.status = tk.StringVar(value="Ready")
        tk.Label(area, textvariable=self.status, bg=BACKGROUND, fg=MUTED, font=(FONT, 10), anchor="w").pack(
            fill="x", pady=(6, 0),
        )

    @staticmethod
    def _button(parent: tk.Misc, label: str, command, *, primary: bool = False) -> tk.Button:
        return tk.Button(
            parent, text=label, command=command, font=(FONT, 10, "bold"), padx=12, pady=7,
            bg=ACCENT if primary else PANEL, fg=DARK_INK if primary else TEXT,
            activebackground="#CEF5E2" if primary else OUTLINE, activeforeground=DARK_INK if primary else TEXT,
            disabledforeground=MUTED, borderwidth=0, highlightthickness=1,
            highlightbackground=OUTLINE, highlightcolor=ACCENT, cursor="hand2",
        )

    def _refresh_threads(self) -> None:
        threads = memory.list_threads()
        self.thread_ids = [thread["id"] for thread in threads]
        self.thread_list.delete(0, "end")
        for thread in threads:
            self.thread_list.insert("end", f"  {thread['title']}")
        self._highlight_current()
        self.title.configure(text=next(
            (thread["title"] for thread in threads if thread["id"] == self.selection), "New Chat",
        ))

    def _highlight_current(self) -> None:
        self.thread_list.selection_clear(0, "end")
        if self.selection in self.thread_ids:
            index = self.thread_ids.index(self.selection)
            self.thread_list.selection_set(index)
            self.thread_list.see(index)

    def _on_thread_selected(self, _event) -> None:
        selected = self.thread_list.curselection()
        if self.busy:
            self._highlight_current()
        elif selected and self.thread_ids[selected[0]] != self.selection:
            self._select(self.thread_ids[selected[0]])

    def _select(self, thread_id) -> None:
        self.selection = thread_id
        self._refresh_threads()
        if thread_id is DRAFT:
            self.rows, self.older_cursor = [], None
        else:
            self.rows, self.older_cursor = memory.page_history(thread_id)
        self._render()

    def _new_chat(self) -> None:
        if not self.busy:
            self.composer.delete("1.0", "end")
            self._select(DRAFT)
            self.status.set("Ready")
            self.composer.focus_set()

    def _load_older(self) -> None:
        if self.older_cursor is None:
            return
        rows, self.older_cursor = memory.page_history(self.selection, before=self.older_cursor)
        anchor = self.rows[0]["id"]
        self.rows = rows + self.rows
        self._render(anchor=anchor)

    def _render(self, *, pending: str = "", anchor: int | None = None) -> None:
        self.older_button.configure(state="normal" if self.older_cursor is not None else "disabled")
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        target = "end"
        for row in self.rows:
            if row["id"] == anchor:
                target = self.transcript.index("end-1c")
            self._append_message(row["role"], row["content"], row["created_at"])
        if pending:
            self._append_message("user", pending)
        elif not self.rows:
            self.transcript.insert("end", "Type a message or click Mic to talk to Mio.", "empty")
        self.transcript.configure(state="disabled")
        self.transcript.see(target)

    def _append_message(self, role: str, content: str, timestamp: str = "") -> None:
        author = "You" if role == "user" else "Mio"
        self.transcript.insert("end", author, "user" if role == "user" else "assistant")
        if timestamp:
            try:
                stamp = datetime.fromisoformat(timestamp).strftime("%d %b %Y · %H:%M")
            except ValueError:
                stamp = timestamp
            self.transcript.insert("end", f"   {stamp}", "time")
        self.transcript.insert("end", "\n" + content.replace("[JA]", "").replace("[/JA]", "") + "\n\n")

    def _enter(self, event) -> str | None:
        if event.state & 1:
            return None
        self._send_text()
        return "break"

    def _send_text(self) -> None:
        command = self.composer.get("1.0", "end-1c").strip()
        if command and not self.busy:
            self.composer.delete("1.0", "end")
            self._submit(command)

    def _submit(self, command: str | None) -> None:
        if self.busy:
            return
        thread_id = None if self.selection is DRAFT else self.selection
        new_thread = self.selection is DRAFT
        self._set_busy(True)
        self.status.set("Preparing Mio…")
        Thread(
            target=self._run_turn, args=(thread_id, new_thread, command), name="mio-dashboard-turn", daemon=True,
        ).start()
        self.root.after(60, self._poll)

    def _run_turn(self, thread_id: int | None, new_thread: bool, command: str | None) -> None:
        message = "Ready"
        try:
            self.backend.turn(
                thread_id, command, new_thread=new_thread,
                permissions=ActionPermissions(self._ask, self.closing.is_set),
                on_input=lambda selected, text: self.events.put(("input", (selected, text))),
                on_update=lambda: self.events.put(("update", None)),
                on_status=lambda status: self.events.put(("status", status)),
            )
        except DashboardError as exc:
            message = str(exc)
        except ImportError:
            log.exception("Mio dependency could not be imported")
            message = "Mio's Python dependencies are missing. Install requirements.txt and reopen Mio."
        except Exception:
            log.exception("Dashboard turn failed")
            message = "Mio couldn't finish that turn. Check the terminal for details."
        finally:
            memory.close_connection()
            self.events.put(("done", (message, command)))

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for button in (self.new_button, self.mic_button, self.send_button):
            button.configure(state="disabled" if busy else "normal")

    def _poll(self) -> None:
        if self.closing.is_set():
            return
        if self.approval and monotonic() >= self.approval.deadline:
            self._close_approval(False)
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except Empty:
                break
            if kind == "input":
                self.selection, text = payload
                self._refresh_threads()
                self._render(pending=text)
            elif kind == "update":
                self._reload_messages()
            elif kind == "status":
                self.status.set(payload)
            elif kind == "approval":
                self._show_approval(payload)
            elif kind == "done":
                self._close_approval(False)
                self._reload_messages()
                message, command = payload
                saved = self.rows and self.rows[-1]["role"] == "user" and self.rows[-1]["content"] == command
                if message != "Ready" and command and not saved and not self.composer.get("1.0", "end-1c").strip():
                    self.composer.insert("1.0", command)
                self.status.set(message)
                self._set_busy(False)
        if self.busy:
            self.root.after(60, self._poll)

    def _reload_messages(self) -> None:
        if self.selection is not DRAFT:
            latest, cursor = memory.page_history(self.selection)
            if self.rows:
                merged = {row["id"]: row for row in self.rows + latest}
                self.rows = [merged[key] for key in sorted(merged)]
            else:
                self.rows, self.older_cursor = latest, cursor
        self._refresh_threads()
        self._render()

    def _ask(self, request: ActionRequest) -> bool:
        if self.closing.is_set():
            return False
        approval = PendingApproval(request)
        self.events.put(("approval", approval))
        return approval.wait() and not self.closing.is_set()

    def _show_approval(self, approval: PendingApproval) -> None:
        if monotonic() >= approval.deadline:
            approval.resolve(False)
            return
        self.approval = approval
        dialog = tk.Toplevel(self.root, bg=SIDEBAR)
        self.dialog = dialog
        dialog.title("Mio permission")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.protocol("WM_DELETE_WINDOW", lambda: self._close_approval(False))
        dialog.bind("<Escape>", lambda _event: self._close_approval(False))
        tk.Label(
            dialog, text=approval.request.name, bg=SIDEBAR, fg=TEXT, font=(FONT, 15, "bold"),
            wraplength=410, justify="left",
        ).pack(anchor="w", padx=20, pady=(18, 7))
        detail = tk.Text(
            dialog, width=53, height=min(8, max(2, len(approval.request.target) // 52 + 2)),
            wrap="word", bg=PANEL, fg=TEXT, font=(FONT, 10), padx=9, pady=8, borderwidth=0,
        )
        detail.insert("1.0", approval.request.target)
        detail.configure(state="disabled")
        detail.pack(padx=20, pady=(0, 12), fill="x")
        buttons = tk.Frame(dialog, bg=SIDEBAR)
        buttons.pack(anchor="e", padx=20, pady=(0, 16))
        cancel = self._button(buttons, "Cancel", lambda: self._close_approval(False))
        cancel.pack(side="left", padx=(0, 8))
        self._button(buttons, "Allow once", lambda: self._close_approval(True), primary=True).pack(side="left")
        dialog.grab_set()
        cancel.focus_set()
        self.status.set("Waiting for permission…")

    def _close_approval(self, allowed: bool) -> None:
        if self.dialog:
            self.dialog.destroy()
            self.dialog = None
        if self.approval:
            self.approval.resolve(allowed)
            self.approval = None
            if not self.closing.is_set():
                self.status.set("Working…")

    def close(self) -> None:
        self.closing.set()
        self._close_approval(False)
        self.backend.close()
        memory.close_connection()
        self.root.destroy()


def launch() -> None:
    root = tk.Tk()
    Dashboard(root)
    root.mainloop()
