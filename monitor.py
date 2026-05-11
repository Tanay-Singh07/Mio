"""Background monitoring thread for Mio.

Runs alongside the main voice loop and triggers proactive alerts:
- Low battery warnings
- Due reminders
- Activity-based break suggestions
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Callable, Final

import psutil

import memory

log = logging.getLogger("mio")

CHECK_INTERVAL: Final[int] = 30  # seconds between monitor cycles
LOW_BATTERY_THRESHOLD: Final[int] = 15
BREAK_REMINDER_MINUTES: Final[int] = 120  # suggest a break after 2 hours


class BackgroundMonitor:
    """Daemon thread that watches system state and fires spoken alerts."""

    def __init__(self, speak_fn: Callable[[str], None]) -> None:
        self._speak = speak_fn
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_time = datetime.now()
        self._low_battery_alerted = False
        self._break_alerted = False

    def start(self) -> None:
        """Start the background monitor thread."""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="mio-monitor")
        self._thread.start()
        log.info("Background monitor started.")

    def stop(self) -> None:
        """Signal the monitor to stop."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        log.info("Background monitor stopped.")

    def _run(self) -> None:
        """Main monitor loop."""
        while not self._stop_event.is_set():
            try:
                self._check_battery()
                self._check_reminders()
                self._check_break_time()
            except Exception as e:
                log.error("Monitor error: %s", e)
            self._stop_event.wait(CHECK_INTERVAL)

    def _check_battery(self) -> None:
        """Alert if battery drops below threshold."""
        battery = psutil.sensors_battery()
        if battery is None or battery.power_plugged:
            self._low_battery_alerted = False
            return

        if battery.percent <= LOW_BATTERY_THRESHOLD and not self._low_battery_alerted:
            self._low_battery_alerted = True
            self._speak(
                f"Heads up! Your battery is at {battery.percent:.0f}% "
                "and not charging. You might want to plug in soon."
            )
        elif battery.percent > LOW_BATTERY_THRESHOLD + 5:
            self._low_battery_alerted = False

    def _check_reminders(self) -> None:
        """Speak any reminders that are now due."""
        due = memory.get_due_reminders()
        for reminder in due:
            self._speak(f"Reminder: {reminder['message']}")
            memory.mark_reminder_spoken(reminder["id"])

    def _check_break_time(self) -> None:
        """Suggest a break after continuous usage."""
        elapsed = (datetime.now() - self._start_time).total_seconds() / 60
        if elapsed >= BREAK_REMINDER_MINUTES and not self._break_alerted:
            self._break_alerted = True
            hours = int(elapsed // 60)
            self._speak(
                f"You've been at it for about {hours} hours. "
                "Maybe take a quick break?"
            )
