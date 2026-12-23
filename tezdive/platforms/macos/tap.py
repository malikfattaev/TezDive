"""macOS listen-only CGEventTap on a background thread with its own CFRunLoop.

UNTESTED: written in a Linux sandbox without PyObjC (imports are lazy). The filtering
(our own events, move throttling, key names) is pure (eventfilter.py) and tested.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from ...core.platform import UserInputEvent
from ...core.types import now_ms
from . import constants as C
from .eventfilter import InputEventMapper

log = logging.getLogger(__name__)

TAP_EVENT_TYPES = (
    C.kCGEventLeftMouseDown, C.kCGEventLeftMouseUp, C.kCGEventRightMouseDown,
    C.kCGEventRightMouseUp, C.kCGEventMouseMoved, C.kCGEventLeftMouseDragged,
    C.kCGEventRightMouseDragged, C.kCGEventScrollWheel, C.kCGEventOtherMouseDown,
    C.kCGEventOtherMouseUp, C.kCGEventOtherMouseDragged, C.kCGEventKeyDown,
)


def event_mask(types: tuple[int, ...] = TAP_EVENT_TYPES) -> int:
    """CGEventMaskBit(t) for each t, OR-ed."""
    m = 0
    for t in types:
        m |= 1 << t
    return m


class InputTap:
    """Calls on_event(UserInputEvent) from the tap thread for each human input event."""

    def __init__(self, mapper: InputEventMapper, on_event: Callable[[UserInputEvent], None],
                 clock: Callable[[], float] = now_ms) -> None:
        self.mapper = mapper
        self.on_event = on_event
        self.clock = clock
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error = ""
        self._runloop: Any = None
        self._tap: Any = None
        self._callback: Any = None  # keep a reference: PyObjC must not free the callable

    def start(self, timeout_s: float = 2.0) -> None:
        if self._thread is not None:
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="tezdive-input-tap", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout_s):
            raise RuntimeError("input tap did not start")
        if self._error:
            self._thread = None
            raise PermissionError(self._error)

    def stop(self) -> None:
        if self._runloop is not None:
            from CoreFoundation import CFRunLoopStop

            CFRunLoopStop(self._runloop)
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        self._thread = None
        self._runloop = None

    def _handle(self, Q: Any, etype: int, event: Any) -> None:
        etype = int(etype) & 0xFFFFFFFF
        if etype in (C.kCGEventTapDisabledByTimeout, C.kCGEventTapDisabledByUserInput):
            if self._tap is not None:
                Q.CGEventTapEnable(self._tap, True)  # macOS disables slow taps; turn it back on
            return
        user_data = int(Q.CGEventGetIntegerValueField(event, C.kCGEventSourceUserData))
        keycode = 0
        point = None
        if etype == C.kCGEventKeyDown:
            keycode = int(Q.CGEventGetIntegerValueField(event, C.kCGKeyboardEventKeycode))
        else:
            loc = Q.CGEventGetLocation(event)
            point = (float(loc.x), float(loc.y))
        ev = self.mapper.map(etype, user_data=user_data, keycode=keycode, point=point,
                             at_ms=self.clock())
        if ev is not None:
            self.on_event(ev)

    def _run(self) -> None:
        import Quartz as Q
        from CoreFoundation import (
            CFMachPortCreateRunLoopSource,
            CFRunLoopAddSource,
            CFRunLoopGetCurrent,
            CFRunLoopRun,
            kCFRunLoopCommonModes,
        )

        def callback(proxy: Any, etype: int, event: Any, refcon: Any) -> Any:
            try:
                self._handle(Q, etype, event)
            except Exception:  # never let an exception kill the tap
                log.exception("input tap callback failed")
            return event

        self._callback = callback
        tap = Q.CGEventTapCreate(C.kCGSessionEventTap, C.kCGHeadInsertEventTap,
                                 C.kCGEventTapOptionListenOnly, event_mask(), callback, None)
        if tap is None:
            self._error = (
                "Could not listen to mouse and keyboard events. Enable Input Monitoring for the "
                "app that runs TezDive (System Settings > Privacy & Security > Input Monitoring), "
                "then restart it."
            )
            self._ready.set()
            return
        self._tap = tap
        source = CFMachPortCreateRunLoopSource(None, tap, 0)
        self._runloop = CFRunLoopGetCurrent()
        CFRunLoopAddSource(self._runloop, source, kCFRunLoopCommonModes)
        Q.CGEventTapEnable(tap, True)
        self._ready.set()
        try:
            CFRunLoopRun()
        finally:
            Q.CGEventTapEnable(tap, False)
            self._tap = None
