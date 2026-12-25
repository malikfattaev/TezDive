"""Pure logic for user_input(): turning raw tap events into UserInputEvents and dropping the
events Vocenna posted itself. No PyObjC."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from ...core.platform import UserInputEvent
from . import constants as C
from .keymap import keycode_name


def event_kind(event_type: int) -> str | None:
    """"mouse" | "key" | None for a CGEventType."""
    if event_type in C.MOUSE_EVENT_TYPES:
        return "mouse"
    if event_type in C.KEY_EVENT_TYPES:
        return "key"
    return None


class OwnEventFilter:
    """Decides whether a tapped event came from us.

    Primary check: kCGEventSourceUserData == marker (we stamp every event we post).
    Secondary check: the window server sometimes emits derived mouse events (e.g. a mouse-moved
    after we warp the pointer) that don't carry our user data; a mouse event within grace_ms of
    our last post and within radius points of where we posted is treated as ours too.
    """

    def __init__(self, marker: int = C.VOCENNA_EVENT_MARKER, grace_ms: float = 60.0,
                 radius: float = 2.0) -> None:
        self.marker = marker
        self.grace_ms = grace_ms
        self.radius = radius
        self._lock = threading.Lock()
        self._last_ms = float("-inf")
        self._last_point: tuple[float, float] | None = None

    def note_posted(self, point: tuple[float, float] | None, at_ms: float) -> None:
        with self._lock:
            self._last_ms = at_ms
            if point is not None:
                self._last_point = point

    def is_own(self, user_data: int, kind: str, point: tuple[float, float] | None,
               at_ms: float) -> bool:
        if user_data == self.marker:
            return True
        if kind != "mouse" or point is None:
            return False
        with self._lock:
            if at_ms - self._last_ms > self.grace_ms or self._last_point is None:
                return False
            lx, ly = self._last_point
        return abs(point[0] - lx) <= self.radius and abs(point[1] - ly) <= self.radius


class MoveThrottle:
    """At most one mouse-moved/dragged event per interval_ms (they arrive at 60-120 Hz)."""

    def __init__(self, interval_ms: float = 50.0) -> None:
        self.interval_ms = interval_ms
        self._last = float("-inf")

    def allow(self, at_ms: float) -> bool:
        if at_ms - self._last < self.interval_ms:
            return False
        self._last = at_ms
        return True


_MOVE_TYPES = frozenset({C.kCGEventMouseMoved, C.kCGEventLeftMouseDragged,
                         C.kCGEventRightMouseDragged, C.kCGEventOtherMouseDragged})


@dataclass
class InputEventMapper:
    """Raw tap event -> UserInputEvent, or None if it is ours, throttled, or irrelevant."""

    own: OwnEventFilter
    throttle: MoveThrottle

    def map(self, event_type: int, *, user_data: int, keycode: int = 0,
            point: tuple[float, float] | None = None, at_ms: float) -> UserInputEvent | None:
        kind = event_kind(event_type)
        if kind is None:
            return None
        if self.own.is_own(user_data, kind, point, at_ms):
            return None
        if event_type in _MOVE_TYPES and not self.throttle.allow(at_ms):
            return None
        key = keycode_name(keycode) if kind == "key" else ""
        action = ""
        if kind == "mouse":
            if event_type == C.kCGEventMouseMoved:
                action = "move"
            elif event_type in _MOVE_TYPES:
                action = "drag"
            elif event_type == C.kCGEventScrollWheel:
                action = "scroll"
            else:
                action = "click"
        x, y = point if point is not None else (None, None)
        return UserInputEvent(kind=kind, at_ms=at_ms, key=key, action=action, x=x, y=y)
