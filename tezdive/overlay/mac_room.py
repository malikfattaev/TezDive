"""What the overlay needs to know about the screen, read in the background and kept, so that
nothing it draws ever waits for another app (docs/design/overlay-v2.md section 1, Window):

- the right end of the front app's menus (its `AXMenuBar`), read when the front app changes;
- the left end of the status items: every running app's `AXExtrasMenuBar`, each read with a
  0.05 s Accessibility timeout, once at the start and again for each app that starts; an app
  that does not answer in time keeps its last value (none: it is left out until it answers);
- the front window, the bottom edges of its tab bars and toolbars, whether it is full screen;
- whether anything but the desktop lies under the camera.

`snapshot()` never blocks: it returns what was last read. macOS only; see mac_app.py."""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import AppKit
import Quartz

Box = tuple[float, float, float, float]
PER_APP_S = 0.05


@dataclass
class Room:
    menus_right: float | None = None
    status_left: float | None = None
    window: Box | None = None
    bars: list[float] = field(default_factory=list)
    fullscreen: Box | None = None
    desktop_under_camera: bool = False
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


def _app(pid: int) -> Any:
    import ApplicationServices as AX

    root = AX.AXUIElementCreateApplication(pid)
    AX.AXUIElementSetMessagingTimeout(root, PER_APP_S)
    return root


def menus_right(pid: int, screen_w: float) -> float | None:
    bar = _get(_app(pid), "AXMenuBar")
    if bar is None:
        return None
    ends = [f[0] + f[2] for item in list(_get(bar, "AXChildren") or [])[:40]
            if (f := _frame(item)) is not None and f[0] < screen_w and f[2] > 0]
    return max(ends) if ends else None


def extras_left(pid: int, screen_w: float) -> tuple[float | None, bool]:
    """The left end of an app's status items, and whether it did not answer in time."""
    import ApplicationServices as AX

    err, bar = AX.AXUIElementCopyAttributeValue(_app(pid), "AXExtrasMenuBar", None)
    if err != 0 or bar is None:
        return None, err == AX.kAXErrorCannotComplete  # (the timeout's error)
    starts = [f[0] for item in list(_get(bar, "AXChildren") or [])[:40]
              if (f := _frame(item)) is not None and screen_w / 2 < f[0] < screen_w and f[2] > 0]
    return (min(starts) if starts else None), False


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


def windows_on_screen(skip_pid: int) -> list[Box]:
    """Ordinary windows of other apps that are on screen (top-left origin). Cheap: no
    Accessibility, only the window server's list."""
    info = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or []
    out = []
    for w in info:
        if w.get("kCGWindowLayer", 1) != 0 or w.get("kCGWindowOwnerPID") == skip_pid:
            continue
        b = w.get("kCGWindowBounds") or {}
        if b.get("Width", 0) > 40 and b.get("Height", 0) > 40:
            out.append((float(b["X"]), float(b["Y"]), float(b["Width"]), float(b["Height"])))
    return out


class MenuRoom:
    """Reads in a background thread; `snapshot()` hands out the last reading at once."""

    def __init__(self, screen_w: float, screen_h: float, camera: Box | None) -> None:
        self.w, self.h, self.camera = screen_w, screen_h, camera
        self._lock = threading.Lock()
        self._room = Room()
        self._extras: dict[int, float | None] = {}
        self._tries: dict[int, int] = {}
        self._front = -1
        self._wake = threading.Event()
        self._busy_until = 0.0  # something is on screen: read the front window and the desktop more often
        self._me = os.getpid()

    def start(self) -> None:
        threading.Thread(target=self._run, name="tezdive-menu-room", daemon=True).start()

    def snapshot(self) -> Room:
        with self._lock:
            r = self._room
            return Room(r.menus_right, r.status_left, r.window, list(r.bars), r.fullscreen,
                        r.desktop_under_camera, r.menu_bar_shown)

    def poke(self) -> None:
        """Something is about to be shown: read again soon, and often for the next 10 s."""
        self._busy_until = time.monotonic() + 10.0
        self._wake.set()

    def _set(self, **kw: Any) -> None:
        with self._lock:
            for k, v in kw.items():
                setattr(self._room, k, v)

    def _run(self) -> None:
        last_apps = 0.0
        while True:
            try:
                self._once(time.monotonic() - last_apps > 2.0)
            except Exception as e:  # noqa: BLE001 - a reading that fails is tried again next time
                print(f"overlay: reading the menu bar: {type(e).__name__}: {e}", file=sys.stderr)
            if time.monotonic() - last_apps > 2.0:
                last_apps = time.monotonic()
            self._wake.wait(0.5 if time.monotonic() < self._busy_until else 2.0)
            self._wake.clear()

    def _once(self, apps: bool) -> None:
        import ApplicationServices as AX

        trusted = AX.AXIsProcessTrusted()
        ws = AppKit.NSWorkspace.sharedWorkspace()
        front = ws.frontmostApplication()
        pid = front.processIdentifier() if front is not None else 0
        if trusted and pid != self._front:
            self._front = pid
            self._set(menus_right=menus_right(pid, self.w))
        if trusted and apps:
            running = {a.processIdentifier() for a in ws.runningApplications()}
            for gone in set(self._extras) - running:
                self._extras.pop(gone, None)
            for p in running - set(self._extras):
                if self._tries.get(p, 0) >= 5:
                    continue  # no status item, or never answers: left out
                found, late = extras_left(p, self.w)  # at most PER_APP_S each
                if late:
                    self._tries[p] = self._tries.get(p, 0) + 1  # read again on the next pass
                    continue
                self._extras[p] = found  # (None: it has no status item)
                known = [x for x in self._extras.values() if x is not None]
                self._set(status_left=min(known) if known else None)
        screen = AppKit.NSScreen.screens()[0]
        vf, f = screen.visibleFrame(), screen.frame()
        self._set(menu_bar_shown=vf.origin.y + vf.size.height < f.size.height - 1 or screen.safeAreaInsets().top > 0)
        if trusted:
            window, bars = front_window_bars()
            full = window if window is not None and window[2] >= self.w - 1 and window[3] >= self.h - 1 else None
            self._set(window=window, bars=bars, fullscreen=full)
        if self.camera is not None:
            from .place import desktop_only

            self._set(desktop_under_camera=desktop_only(self.camera, windows_on_screen(self._me)))
