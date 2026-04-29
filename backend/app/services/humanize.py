"""
Humanize: wrap Playwright/Patchright page actions with human-like cursor movement,
variable-speed typing, and natural scrolling.

Uses python-ghost-cursor for bezier-curve mouse paths. Falls back to plain Playwright
if ghost-cursor isn't available so the worker never breaks on import errors.
"""

from __future__ import annotations

import os
import random
import time
from typing import Any


HUMANIZE_ENABLED = os.environ.get("HUMANIZE_ENABLED", "true").lower() == "true"


def _ghost_cursor_available() -> bool:
    try:
        import python_ghost_cursor  # noqa: F401
        return True
    except Exception:
        return False


class Humanizer:
    """Wraps a Playwright/Patchright Page with human-like interactions.

    `page` is a `patchright.sync_api.Page` (or standard Playwright sync Page).
    """

    def __init__(self, page: Any):
        self.page = page
        self.cursor = None
        if HUMANIZE_ENABLED and _ghost_cursor_available():
            try:
                from python_ghost_cursor.playwright_sync import create_cursor
                self.cursor = create_cursor(page)
            except Exception:
                self.cursor = None

    # ---- Clicking -----------------------------------------------------------

    def click(self, selector: str, *, jitter: bool = True) -> None:
        """Click a selector with bezier-curve cursor (if ghost-cursor is installed)
        and a small post-click jitter."""
        if self.cursor is not None:
            try:
                self.cursor.click(selector=selector)
            except Exception:
                self.page.click(selector)
        else:
            self.page.click(selector)
        if jitter:
            time.sleep(random.uniform(0.25, 0.75))

    def move_to(self, selector: str) -> None:
        """Move cursor to element without clicking (for hover effects)."""
        if self.cursor is not None:
            try:
                self.cursor.move_to(selector=selector)
                return
            except Exception:
                pass
        try:
            self.page.hover(selector)
        except Exception:
            pass

    # ---- Typing -------------------------------------------------------------

    def type(self, selector: str, text: str, *, clear_first: bool = False) -> None:
        """Focus the field and type with per-keystroke variable delays."""
        self.click(selector, jitter=False)
        time.sleep(random.uniform(0.2, 0.5))
        if clear_first:
            self.page.fill(selector, "")
            time.sleep(random.uniform(0.1, 0.3))
        for ch in text:
            self.page.keyboard.type(ch)
            if ch == " ":
                time.sleep(random.uniform(0.10, 0.25))
            elif ch in ".,!?@":
                time.sleep(random.uniform(0.08, 0.20))
            else:
                time.sleep(random.uniform(0.05, 0.18))
        time.sleep(random.uniform(0.2, 0.6))

    def press_key(self, key: str) -> None:
        """Press a single key (e.g. 'Enter', 'Tab')."""
        self.page.keyboard.press(key)
        time.sleep(random.uniform(0.15, 0.4))

    # ---- Scrolling ----------------------------------------------------------

    def scroll(self, total_pixels: int = 500) -> None:
        """Scroll down in small, variably-spaced increments (like a reading human)."""
        remaining = abs(total_pixels)
        direction = 1 if total_pixels >= 0 else -1
        while remaining > 0:
            step = random.randint(40, 140)
            actual = min(step, remaining)
            self.page.mouse.wheel(0, direction * actual)
            time.sleep(random.uniform(0.3, 1.2))
            remaining -= actual

    def idle(self, seconds: float = 2.0) -> None:
        """Random cursor movement that simulates someone reading the page."""
        if self.cursor is not None:
            try:
                self.cursor.random_move()
            except Exception:
                pass
        time.sleep(seconds)

    # ---- Navigation helpers -------------------------------------------------

    def goto(self, url: str, *, wait_until: str = "domcontentloaded", timeout: int = 30000) -> None:
        self.page.goto(url, wait_until=wait_until, timeout=timeout)
        time.sleep(random.uniform(2.0, 4.0))
