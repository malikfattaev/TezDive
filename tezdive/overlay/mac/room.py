"""What the overlay needs to know about the screen, read in the background and kept, so that
nothing it draws ever waits for another app: the front window, the bottom edges of its tab bars and
toolbars, whether it is full screen, and whether there is a menu bar.

`snapshot()` never blocks: it returns what was last read. macOS only; see window.py."""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any

import AppKit

Box = tuple[float, float, float, float]


@dataclass
class Room:
    window: Box | None = None
    bars: list[float] = field(default_factory=list)
    fullscreen: Box | None = None
    menu_bar_shown: bool = True


def _get(el: Any, name: str) -> Any:
    import ApplicationServices as AX

    err, value = AX.AXUIElementCopyAttributeValue(el, name, None)
    return value if err == 0 else None


def _frame(el: Any) -> Box | None:
    import ApplicationServices as AX

    p, s = _get(el, "AXPosition"), _get(el, "AXSize")
    if p is None or s is None:
        return None
    ok1, at = AX.AXValueGetValue(p, AX.kAXValueCGPointType, None)
    ok2, size = AX.AXValueGetValue(s, AX.kAXValueCGSizeType, None)
    return (at.x, at.y, size.width, size.height) if ok1 and ok2 else None


def front_window_bars(budget_s: float = 0.05) -> tuple[Box | None, list[float]]:
    """The front window's frame and the bottom edges of its tab bar and toolbars, read within the
    budget (top-left origin). Nothing readable: (None, [])."""
    import ApplicationServices as AX

    end = time.monotonic() + budget_s
    app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None or not AX.AXIsProcessTrusted():
        return None, []
    root = AX.AXUIElementCreateApplication(app.processIdentifier())
    AX.AXUIElementSetMessagingTimeout(root, budget_s)
    win = _get(root, "AXFocusedWindow")
    box = _frame(win) if win is not None else None
    if box is None:
        return None, []
    bars, level = [], [win]
    for _depth in range(6):
        below: list[Any] = []
        for el in level:
            for child in list(_get(el, "AXChildren") or [])[:12]:
                if time.monotonic() > end:
                    return box, bars
                role = _get(child, "AXRole")
                if role in ("AXTabGroup", "AXToolbar"):
                    if (f := _frame(child)) is not None and f[3] < 130 and f[2] > box[2] * 0.4:
                        bars.append(f[1] + f[3])
                elif role in ("AXGroup", "AXSplitGroup"):
                    below.append(child)
        level = below[:10]
    return box, bars


class ScreenRoom:
    """Reads in a background thread; `snapshot()` hands out the last reading at once."""

    def __init__(self, screen_w: float, screen_h: float) -> None:
        self.w, self.h = screen_w, screen_h
        self._lock = threading.Lock()
        self._room = Room()
        self._wake = threading.Event()
        self._busy_until = 0.0  # something is on screen: read more often

    def start(self) -> None:
        threading.Thread(target=self._run, name="tezdive-room", daemon=True).start()

    def snapshot(self) -> Room:
        with self._lock:
            return replace(self._room, bars=list(self._room.bars))

    def poke(self) -> None:
        """Something is about to be shown: read again soon, and often for the next 10 s."""
        self._busy_until = time.monotonic() + 10.0
        self._wake.set()

    def _run(self) -> None:
        while True:
            try:
                room = self._read()
                with self._lock:
                    self._room = room
            except Exception as e:  # noqa: BLE001 - a reading that fails is tried again next time
                print(f"overlay: reading the screen: {type(e).__name__}: {e}", file=sys.stderr)
            self._wake.wait(0.5 if time.monotonic() < self._busy_until else 2.0)
            self._wake.clear()

    def _read(self) -> Room:
        screen = AppKit.NSScreen.screens()[0]
        vf, f = screen.visibleFrame(), screen.frame()
        window, bars = front_window_bars()
        full = window if window is not None and window[2] >= self.w - 1 and window[3] >= self.h - 1 else None
        shown = vf.origin.y + vf.size.height < f.size.height - 1 or screen.safeAreaInsets().top > 0
        return Room(window, bars, full, shown)
