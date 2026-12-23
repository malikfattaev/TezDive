"""macOS input: CGEvent mouse/keyboard posting and NSWorkspace app/URL opening.

The pure parts (key codes, scroll deltas, drag paths, typing plans, OPEN classification) are in
keymap.py and actions.py and are tested.

Every event is stamped with kCGEventSourceUserData = TEZDIVE_EVENT_MARKER (both via the event
source's user data and per event) so the input tap can drop our own events.
"""

from __future__ import annotations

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
    chrome_profiles,
    drag_path,
    drag_steps,
    pick_profile,
    plan_typing,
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

    def __init__(self, own: OwnEventFilter, *, marker: int = C.TEZDIVE_EVENT_MARKER,
                 drag_step_ms: float = 8.0, scroll_step_ms: float = 8.0, type_chunk_delay_ms: float = 0.0,
                 flags_changed_for_modifiers: bool = True,
                 clock: Callable[[], float] = now_ms) -> None:
        self.own = own
        self.marker = marker
        self.drag_step_ms = drag_step_ms
        self.scroll_step_ms = scroll_step_ms  # one screen refresh: seen as a movement, not a jump
        self.type_chunk_delay_ms = type_chunk_delay_ms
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
        """Layout-independent typing: Unicode chunks on keycode 0; newlines/tabs as real keys."""
        Q = self._q()
        for kind, val in plan_typing(text):
            if kind == "key":
                self.key(val, pid)
                continue
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(self._src, 0, down)
                Q.CGEventSetFlags(ev, 0)  # don't inherit modifiers the human is holding
                Q.CGEventKeyboardSetUnicodeString(ev, utf16_len(val), val)
                self._post(ev, pid=pid)
            if self.type_chunk_delay_ms:
                time.sleep(self.type_chunk_delay_ms / 1000)


BROWSERS = frozenset({
    "Safari", "Google Chrome", "Chromium", "Arc", "Brave Browser", "Microsoft Edge", "Firefox",
    "Vivaldi", "Opera", "Dia", "Orion", "Safari Technology Preview", "Google Chrome Canary",
})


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

    def __init__(self, frontmost_name: Callable[[], str], *, poll_ms: float = 20.0) -> None:
        self.frontmost_name = frontmost_name
        self.poll_ms = poll_ms

    def _wait_front(self, name: str, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while True:  # condition wait: poll the frontmost app until it matches
            if app_name_matches(name, self.frontmost_name()):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self.poll_ms / 1000)

    def _profile(self, wanted: str, timeout_s: float) -> tuple[bool, str]:
        """Chrome as one of the user's profiles. A window of that profile opens (or comes forward)."""
        profiles = chrome_profiles()
        if not profiles:
            return False, "no Chrome profiles found (is Google Chrome installed?)"
        folder = pick_profile(wanted, profiles)
        if folder is None:
            names = ", ".join(f'"{n}"' for _, n in profiles)
            return False, f"no single Chrome profile matches {wanted!r}; the profiles are {names}"
        r = subprocess.run(["open", "-na", "Google Chrome", "--args", f"--profile-directory={folder}"],
                           check=False, capture_output=True, text=True, timeout=timeout_s)
        if r.returncode != 0:
            return False, r.stderr.strip() or "Chrome did not open"
        name = next(n for d, n in profiles if d == folder)
        if self._wait_front("Google Chrome", timeout_s):
            return True, f"Chrome profile {name!r}"
        return False, f"Chrome did not come to the front within {timeout_s:g}s"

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
            if front in BROWSERS:
                r = subprocess.run(["open", "-a", front, target.value], check=False, capture_output=True)
                if r.returncode == 0:
                    return True, ""
            return (True, "") if ws.openURL_(url) else (False, f"could not open {target.value}")
        if target.kind == "profile":
            return self._profile(target.value, timeout_s)
        if target.kind == "file":
            path = os.path.expanduser(target.value)
            ok = ws.openURL_(NSURL.fileURLWithPath_(path))
            return (True, "") if ok else (False, f"could not open {path}")

        name = target.value
        if app_name_matches(name, self.frontmost_name()):
            return True, ""
        app, how = _running(name), ["-a", name]
        if app is not None:
            name = str(app.localizedName())
            how = [str(app.bundleURL().path())] if app.bundleURL() is not None else ["-a", name]
            # 1 = NSApplicationActivateAllWindows, 2 = ...IgnoringOtherApps (ignored on 14+)
            activated = _has_window(int(app.processIdentifier())) and bool(app.activateWithOptions_(1 | 2))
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
            return True, ""
        return False, f"{name} did not come to the front within {timeout_s:g}s"
