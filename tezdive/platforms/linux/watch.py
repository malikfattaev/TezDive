"""Watching the human's real input on X11, without seeing our own XTEST events.

RecordWatcher (default): the X RECORD extension on two dedicated display connections
(control + data, as RECORD requires), in a daemon thread. Every device event (key/button
press/release, motion) goes through the SelfInputLedger in server order; events that match
our own pending fake input are dropped (see ledger.py for why content+order matching and
not device ids).

PollWatcher (fallback when RECORD is missing): polls pointer position, button mask and the
keymap every `poll_ms`. It cannot see event order, so it attributes a change to us when the
pointer sits exactly where we last put it or when we injected anything in the last
`quiet_ms`; human input during our own actions can be missed. Coarse but safe.
"""
# ruff: noqa: BLE001, S110, S112 - X calls are best effort: a failing window or property must
# not take the agent down; errors surface as ActionResult.error or a smaller snapshot.


from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from ...core.platform import UserInputEvent
from ...core.types import now_ms
from .keymap import keysym_name
from .ledger import BUTTON_PRESS, KEY_PRESS, MOTION_NOTIFY, SelfInputLedger

Emit = Callable[[UserInputEvent], None]


class RecordWatcher:
    def __init__(self, display_name: str | None, ledger: SelfInputLedger, emit: Emit,
                 motion_interval_ms: float = 100.0) -> None:
        self.display_name = display_name
        self.ledger = ledger
        self.emit = emit
        self.motion_interval_ms = motion_interval_ms
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._thread: threading.Thread | None = None
        self._ctrl: Any = None
        self._rec: Any = None
        self._ctx: Any = None
        self._last_motion_ms = -1e18
        self.dropped = 0  # our own events filtered out (for tests/metrics)

    @staticmethod
    def supported(display: Any) -> bool:
        return bool(display.has_extension("RECORD"))

    def start(self, timeout_s: float = 3.0) -> None:
        from Xlib import X, display
        from Xlib.ext import record

        self._ctrl = display.Display(self.display_name)
        self._rec = display.Display(self.display_name)
        if not self._rec.has_extension("RECORD"):
            raise RuntimeError("X server has no RECORD extension")
        self._ctx = self._ctrl.record_create_context(0, [record.AllClients], [{
            "core_requests": (0, 0), "core_replies": (0, 0),
            "ext_requests": (0, 0, 0, 0), "ext_replies": (0, 0, 0, 0),
            "delivered_events": (0, 0), "device_events": (X.KeyPress, X.MotionNotify),
            "errors": (0, 0), "client_started": False, "client_died": False,
        }])
        self._ctrl.sync()
        self._thread = threading.Thread(target=self._run, name="tezdive-x11-record", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout_s) or self._error is not None:
            self.stop()
            raise RuntimeError(f"RECORD did not start: {self._error!r}")

    def _run(self) -> None:
        try:
            self._rec.record_enable_context(self._ctx, self._on_reply)  # blocks until disabled
        except Exception as e:  # reported via start()
            self._error = e
        finally:
            self._ready.set()

    def _on_reply(self, reply: Any) -> None:
        from Xlib.ext import record
        from Xlib.protocol import rq

        if reply.category == record.StartOfData:
            self._ready.set()
            return
        if reply.category != record.FromServer or reply.client_swapped:
            return
        data = reply.data
        field = rq.EventField(None)
        while len(data):
            ev, data = field.parse_binary_value(data, self._rec.display, None, None)
            try:
                self.handle(ev.type & 0x7F, ev.detail, ev.root_x, ev.root_y)
            except Exception:
                pass

    def handle(self, type: int, detail: int, x: int, y: int) -> None:
        """One raw device event. Separated from RECORD parsing for testing."""
        if self.ledger.is_ours(type, detail if type != MOTION_NOTIFY else 0, x, y):
            self.dropped += 1
            return
        t = now_ms()
        if type == KEY_PRESS:
            name = ""
            try:
                name = keysym_name(self._rec.keycode_to_keysym(detail, 0)) if self._rec else ""
            except Exception:
                pass
            self.emit(UserInputEvent("key", t, key=name))
        elif type == BUTTON_PRESS:
            self.emit(UserInputEvent("mouse", t))
        elif type == MOTION_NOTIFY and t - self._last_motion_ms >= self.motion_interval_ms:
            self._last_motion_ms = t
            self.emit(UserInputEvent("mouse", t))

    def stop(self) -> None:
        if self._ctrl is None:
            return
        try:
            self._ctrl.record_disable_context(self._ctx)
            self._ctrl.sync()
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        for d in (self._rec, self._ctrl):
            try:
                if d is self._ctrl:
                    d.record_free_context(self._ctx)
                    d.sync()
                d.close()
            except Exception:
                pass
        self._ctrl = self._rec = self._thread = None


class PollWatcher:
    def __init__(self, display_name: str | None, ledger: SelfInputLedger, emit: Emit,
                 poll_ms: float = 25.0, quiet_ms: float = 250.0) -> None:
        self.display_name = display_name
        self.ledger = ledger
        self.emit = emit
        self.poll_ms = poll_ms
        self.quiet_ms = quiet_ms
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._d: Any = None

    def start(self) -> None:
        from Xlib import display

        self._d = display.Display(self.display_name)
        self._thread = threading.Thread(target=self._run, name="tezdive-x11-poll", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        root = self._d.screen().root
        p = root.query_pointer()
        last_pos, last_mask = (p.root_x, p.root_y), p.mask & 0x1F00
        last_keys = bytes(self._d.query_keymap())
        while not self._stop.wait(self.poll_ms / 1000):
            try:
                p = root.query_pointer()
                keys = bytes(self._d.query_keymap())
            except Exception:
                continue
            pos, mask = (p.root_x, p.root_y), p.mask & 0x1F00
            ours_recent = self.ledger.recently_injected(self.quiet_ms)
            t = now_ms()
            if (pos != last_pos or mask & ~last_mask) and not (
                ours_recent or pos == self.ledger.last_pointer and mask == last_mask
            ):
                self.emit(UserInputEvent("mouse", t))
            new = [i * 8 + b for i in range(32) for b in range(8)
                   if keys[i] >> b & 1 and not last_keys[i] >> b & 1]
            if new and not ours_recent:
                name = ""
                try:
                    name = keysym_name(self._d.keycode_to_keysym(new[0], 0))
                except Exception:
                    pass
                self.emit(UserInputEvent("key", t, key=name))
            last_pos, last_mask, last_keys = pos, mask, keys

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        if self._d is not None:
            try:
                self._d.close()
            except Exception:
                pass
        self._d = self._thread = None
