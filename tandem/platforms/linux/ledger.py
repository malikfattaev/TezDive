"""Telling our own XTEST input apart from the human's (pure logic, no Xlib).

Approach: an *expected-event ledger*. Every time the backend sends a fake event through
XTEST it first appends (type, detail, x, y) to the ledger. The RECORD watcher sees every
device event in server order; an event that matches a pending ledger entry is ours and is
dropped, together with any older pending entries (the server processes our requests in
order, so an older entry that was skipped will never arrive, e.g. a motion to the point
where the pointer already was). Anything else is the human.

Why not filter by input device? XI2 can say an event came from the "Virtual core XTEST"
device, but so does every other XTEST user: VNC servers (how people watch OSWorld VMs),
xdotool, remote desktops. Matching by content and order keeps a human typing through VNC
visible while still hiding our own events. Pending entries expire after `ttl_ms` so a lost
event can never desynchronise the ledger for long.

Known limit: if the human produces an event identical to one of ours while it is pending
(same key, or a motion to the exact same pixel) within the TTL, one of the two is
misattributed. In practice that yields at most one spurious or one missed pause.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass

from ...core.types import now_ms

# X core event type codes (X.h); duplicated so this module needs no Xlib.
KEY_PRESS, KEY_RELEASE, BUTTON_PRESS, BUTTON_RELEASE, MOTION_NOTIFY = 2, 3, 4, 5, 6


@dataclass(frozen=True)
class Expected:
    type: int
    detail: int = 0  # keycode or button; 0 for motion
    x: int = -1  # root coords, motion only
    y: int = -1
    at_ms: float = 0.0


class SelfInputLedger:
    def __init__(self, ttl_ms: float = 1500.0, max_pending: int = 4096) -> None:
        self.ttl_ms = ttl_ms
        self._pending: deque[Expected] = deque(maxlen=max_pending)
        self._lock = threading.Lock()
        self.last_injected_ms: float = -1e18
        self.last_pointer: tuple[int, int] | None = None

    def expect(self, type: int, detail: int = 0, x: int = -1, y: int = -1) -> None:
        """Call just before sending a fake event."""
        t = now_ms()
        with self._lock:
            self._pending.append(Expected(type, detail, x, y, t))
            self.last_injected_ms = t
            if type == MOTION_NOTIFY:
                self.last_pointer = (x, y)

    def is_ours(self, type: int, detail: int = 0, x: int = -1, y: int = -1,
                at_ms: float | None = None) -> bool:
        """Call for every observed device event, in server order. True = drop it."""
        t = now_ms() if at_ms is None else at_ms
        with self._lock:
            while self._pending and t - self._pending[0].at_ms > self.ttl_ms:
                self._pending.popleft()
            for i, e in enumerate(self._pending):
                if e.type != type:
                    continue
                if type == MOTION_NOTIFY:
                    if (e.x, e.y) != (x, y):
                        continue
                elif e.detail != detail:
                    continue
                for _ in range(i + 1):
                    self._pending.popleft()
                return True
            return False

    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def recently_injected(self, within_ms: float) -> bool:
        return now_ms() - self.last_injected_ms <= within_ms
