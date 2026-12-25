"""macOS input: CGEvent mouse/keyboard posting and NSWorkspace app/URL opening.

The pure parts (key codes, scroll deltas, drag paths, typing plans, OPEN classification) are in
keymap.py and actions.py and are tested.

Every event is stamped with kCGEventSourceUserData = VOCENNA_EVENT_MARKER (both via the event
source's user data and per event) so the input tap can drop our own events.
"""

from __future__ import annotations

import functools
import os
import subprocess
import time
from collections.abc import Callable
from typing import Any

from ...core.types import Point, now_ms
from . import constants as C
from .actions import (
    OpenTarget,
    app_name_matches,
    drag_path,
    drag_steps,
    plan_typing,
    plan_writing,
    scroll_steps,
    utf16_len,
)
from .eventfilter import OwnEventFilter
from .keymap import KeyStroke, combo_to_keystroke, modifier_sequence

_BUTTONS = {
    "left": (C.kCGEventLeftMouseDown, C.kCGEventLeftMouseUp, C.kCGMouseButtonLeft),
    "right": (C.kCGEventRightMouseDown, C.kCGEventRightMouseUp, C.kCGMouseButtonRight),
}


class InputDriver:
    """Posts CGEvents (blocking; call from a worker thread)."""

    def __init__(self, own: OwnEventFilter, *, marker: int = C.VOCENNA_EVENT_MARKER,
                 drag_step_ms: float = 8.0, scroll_step_ms: float = 8.0,
                 flags_changed_for_modifiers: bool = True,
                 clock: Callable[[], float] = now_ms) -> None:
        self.own = own
        self.marker = marker
        self.drag_step_ms = drag_step_ms
        self.scroll_step_ms = scroll_step_ms  # one screen refresh: seen as a movement, not a jump
        self.flags_changed_for_modifiers = flags_changed_for_modifiers
        self.clock = clock
        self._Q: Any = None
        self._src: Any = None

    # ------------------------------------------------------------ plumbing
    def _q(self) -> Any:
        if self._Q is None:
            import Quartz as Q

            src = Q.CGEventSourceCreate(C.kCGEventSourceStateHIDSystemState)
            if src is not None:
                Q.CGEventSourceSetUserData(src, self.marker)
                # Default 0.25 s suppresses the human's own mouse/keys after each of our events.
                Q.CGEventSourceSetLocalEventsSuppressionInterval(src, 0.0)
            self._Q, self._src = Q, src
        return self._Q

    def warm(self) -> None:
        """Import Quartz and create the event source now, not on the first action."""
        self._q()

    def _post(self, ev: Any, point: Point | None = None, pid: int | None = None) -> None:
        Q = self._q()
        Q.CGEventSetIntegerValueField(ev, C.kCGEventSourceUserData, self.marker)
        # Note before posting so the tap sees the grace window even if it runs first.
        self.own.note_posted((point.x, point.y) if point else None, self.clock())
        if pid:
            Q.CGEventPostToPid(int(pid), ev)
        else:
            Q.CGEventPost(C.kCGHIDEventTap, ev)

    def _mouse(self, etype: int, p: Point, button: int, click_state: int = 1) -> None:
        Q = self._q()
        ev = Q.CGEventCreateMouseEvent(self._src, etype, Q.CGPointMake(p.x, p.y), button)
        Q.CGEventSetIntegerValueField(ev, C.kCGMouseEventClickState, click_state)
        self._post(ev, p)

    def location(self) -> Point:
        Q = self._q()
        loc = Q.CGEventGetLocation(Q.CGEventCreate(None))
        return Point(float(loc.x), float(loc.y))

    # ------------------------------------------------------------ mouse
    def move(self, p: Point) -> None:
        self._mouse(C.kCGEventMouseMoved, p, C.kCGMouseButtonLeft, 0)

    def click(self, p: Point, button: str = "left", count: int = 1) -> None:
        down, up, btn = _BUTTONS[button]
        self.move(p)
        for state in range(1, max(1, count) + 1):  # double click: states 1 then 2
            self._mouse(down, p, btn, state)
            self._mouse(up, p, btn, state)

    def drag(self, a: Point, b: Point) -> None:
        self.move(a)
        self._mouse(C.kCGEventLeftMouseDown, a, C.kCGMouseButtonLeft, 1)
        for p in drag_path(a, b, drag_steps(a, b)):
            # Apps sample drags over time; back-to-back events are often seen as a jump.
            if self.drag_step_ms:
                time.sleep(self.drag_step_ms / 1000)
            self._mouse(C.kCGEventLeftMouseDragged, p, C.kCGMouseButtonLeft, 1)
        self._mouse(C.kCGEventLeftMouseUp, b, C.kCGMouseButtonLeft, 1)

    def scroll(self, wheel1: int, wheel2: int, at: Point) -> None:
        """Points, not lines: how far a line goes is up to each program."""
        Q = self._q()
        self.move(at)
        for i, step in enumerate(scroll_steps(wheel1 or wheel2)):
            if i and self.scroll_step_ms:
                time.sleep(self.scroll_step_ms / 1000)
            ev = Q.CGEventCreateScrollWheelEvent2(self._src, C.kCGScrollEventUnitPixel, 2,
                                                  step if wheel1 else 0, 0 if wheel1 else step, 0)
            Q.CGEventSetLocation(ev, Q.CGPointMake(at.x, at.y))
            self._post(ev, at)

    # ------------------------------------------------------------ keyboard
    def key(self, stroke: KeyStroke | str, pid: int | None = None) -> None:
        Q = self._q()
        ks = combo_to_keystroke(stroke) if isinstance(stroke, str) else stroke
        seq = modifier_sequence(ks)
        n_mods = len(ks.modifiers)
        for i, (code, flags, down) in enumerate(seq):
            ev = Q.CGEventCreateKeyboardEvent(self._src, code, down)
            is_modifier = i < n_mods or i >= n_mods + 2
            if is_modifier and self.flags_changed_for_modifiers:
                Q.CGEventSetType(ev, C.kCGEventFlagsChanged)
            Q.CGEventSetFlags(ev, flags)
            if not is_modifier and ks.char:
                Q.CGEventKeyboardSetUnicodeString(ev, utf16_len(ks.char), ks.char)
            self._post(ev, pid=pid)

    def type_text(self, text: str, pid: int | None = None) -> None:
        """Layout-independent typing, at once: Unicode chunks on keycode 0; newlines/tabs as real keys."""
        for kind, val in plan_typing(text):
            self._put(kind, val, pid)

    def write(self, text: str, go_on: Callable[[], bool], *, whole: int = 0, pid: int | None = None) -> bool:
        """Type it as they watch, letter by letter. `go_on` is asked before each: once it says no, the
        rest is not typed, and this returns False. `whole`: see plan_writing."""
        pieces, gap_ms = plan_writing(text, whole)
        due = time.monotonic()
        for kind, val in pieces:
            time.sleep(max(0.0, due - time.monotonic()))
            if not go_on():
                return False
            self._put(kind, val, pid)
            due += gap_ms / 1000
        return True

    def _put(self, kind: str, val: str, pid: int | None) -> None:
        if kind == "key":
            return self.key(val, pid)
        Q = self._q()
        for down in (True, False):
            ev = Q.CGEventCreateKeyboardEvent(self._src, 0, down)
            Q.CGEventSetFlags(ev, 0)  # don't inherit modifiers the human is holding
            Q.CGEventKeyboardSetUnicodeString(ev, utf16_len(val), val)
            self._post(ev, pid=pid)


@functools.cache
def browsers() -> tuple[str, ...]:
    """The programs on this Mac that open web addresses, the usual one first, as macOS itself lists them."""
    from AppKit import NSWorkspace
    from Foundation import NSURL

    ws, page = NSWorkspace.sharedWorkspace(), NSURL.URLWithString_("https://example.com")
    usual = ws.URLForApplicationToOpenURL_(page)
    paths = ([usual] if usual is not None else []) + list(ws.URLsForApplicationsToOpenURL_(page) or [])
    return tuple(dict.fromkeys(os.path.basename(str(p.path())).removesuffix(".app") for p in paths))


def _names_of(app: Any) -> list[str]:
    """What an app is called: on this Mac ("Калькулятор") and by its file ("Calculator")."""
    url = app.bundleURL()
    file = str(url.lastPathComponent() or "").removesuffix(".app") if url is not None else ""
    return [n for n in (str(app.localizedName() or "").strip("\u200e "), file) if n]


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _running(name: str) -> Any:
    """The running program somebody means by `name`, or None."""
    import Quartz as Q
    from AppKit import NSRunningApplication

    # NSWorkspace's list stands still in a process with no run loop; the window list does not
    pids = {int(w["kCGWindowOwnerPID"]) for w in Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionAll, 0) or ()}
    apps = [a for a in map(NSRunningApplication.runningApplicationWithProcessIdentifier_, pids) if a is not None]
    apps.sort(key=lambda a: int(a.activationPolicy()))  # programs with a Dock icon first
    return next((a for fuzzy in (False, True) for a in apps if any(
        app_name_matches(name, n, fuzzy=fuzzy) for n in _names_of(a))), None)


def _has_window(pid: int) -> bool:
    """False when its windows are minimised, hidden or closed."""
    import Quartz as Q

    return any(int(w["kCGWindowOwnerPID"]) == pid and w.get("kCGWindowLayer") == 0
               for w in Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly, 0) or ())


class AppOpener:
    """OPEN and QUIT: activate/launch an app by name, open a URL or file, end an app (blocking)."""

    def __init__(self, frontmost_name: Callable[[], str], *, activate: Callable[[int], None] = lambda pid: None,
                 poll_ms: float = 20.0) -> None:
        """`activate`: brings a program to the front with the accessibility permission. Without it macOS refuses
        a background process and says nothing, and that was waited for."""
        self.frontmost_name, self.activate = frontmost_name, activate
        self.poll_ms = poll_ms

    def _wait_front(self, name: str, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while True:  # condition wait: poll the frontmost app until it matches
            if app_name_matches(name, self.frontmost_name()):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self.poll_ms / 1000)

    def _wait_window(self, pid: int, timeout_s: float) -> None:
        """Until its window is back on the screen; some programs have none to show."""
        deadline = time.monotonic() + timeout_s
        while not _has_window(pid) and time.monotonic() < deadline:
            time.sleep(self.poll_ms / 1000)

    def quit(self, name: str = "", timeout_s: float = 2.0) -> tuple[bool, str]:
        """End an app the way "Quit" in the Dock does: it may still ask about unsaved work. Pressing
        cmd+q is not enough: Telegram did nothing with it three times (23 Dec)."""
        name = name.strip() or self.frontmost_name()
        app = _running(name)
        if app is None:
            return False, f"{name} is not running"
        if str(app.bundleIdentifier()) == "com.apple.finder":
            return False, "the Finder always runs; close its windows instead"
        pid = int(app.processIdentifier())
        app.terminate()
        deadline = time.monotonic() + timeout_s
        while _is_running(pid):
            if time.monotonic() >= deadline:
                return False, f"{name} was told to quit and is still open: it may be asking something"
            time.sleep(self.poll_ms / 1000)
        return True, ""

    def open(self, target: OpenTarget, timeout_s: float = 5.0) -> tuple[bool, str]:
        from AppKit import NSURL, NSWorkspace

        ws = NSWorkspace.sharedWorkspace()
        if target.kind == "url":
            url = NSURL.URLWithString_(target.value)
            if url is None:
                return False, f"bad URL {target.value!r}"
            # Open it in the browser the user is looking at, not whichever is the default
            # (asked to use Safari, a session opened the page in Chrome and reported it).
            front = self.frontmost_name()
            if front in browsers():
                r = subprocess.run(["open", "-a", front, target.value], check=False, capture_output=True)
                if r.returncode == 0:
                    return True, ""
            return (True, "") if ws.openURL_(url) else (False, f"could not open {target.value}")
        if target.kind == "file":
            path = os.path.expanduser(target.value)
            ok = ws.openURL_(NSURL.fileURLWithPath_(path))
            return (True, "") if ok else (False, f"could not open {path}")

        name = target.value
        app, how = _running(name), ["-a", name]
        # A program whose only window was minimised is still the front one: that is not open yet (24 Dec).
        unseen = app is not None and not _has_window(int(app.processIdentifier()))
        if not unseen and app_name_matches(name, self.frontmost_name()):
            return True, ""
        if app is not None:
            name = str(app.localizedName())
            how = [str(app.bundleURL().path())] if app.bundleURL() is not None else ["-a", name]
            # 1 = NSApplicationActivateAllWindows, 2 = ...IgnoringOtherApps (ignored on 14+)
            if not unseen:
                self.activate(int(app.processIdentifier()))
            activated = not unseen and bool(app.activateWithOptions_(1 | 2))
        else:
            activated = bool(ws.launchApplication_(name))
        if activated and self._wait_front(name, min(1.0, timeout_s)):
            return True, ""
        # macOS 14+ cooperative activation can refuse a background process; LaunchServices won't. It also
        # brings back a minimised window, as a click in the Dock does.
        r = subprocess.run(["open", *how], check=False, capture_output=True, text=True,
                           timeout=timeout_s)
        if r.returncode != 0:
            return False, (r.stderr.strip() or f"no app named {name!r}")
        if self._wait_front(name, timeout_s):
            if unseen:
                self._wait_window(int(app.processIdentifier()), min(1.0, timeout_s))
            return True, ""
        return False, f"{name} did not come to the front within {timeout_s:g}s"
