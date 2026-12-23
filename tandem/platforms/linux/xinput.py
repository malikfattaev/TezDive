"""Synthetic input through the XTEST extension (ticket OS-04, Linux). Blocking; the
platform calls these from `asyncio.to_thread`.

Every fake event is first recorded in a `SelfInputLedger` so the input watcher can drop
it (see ledger.py). Each public method ends with `display.sync()`: when it returns, the X
server has processed (and dispatched) every event of the action.

Typing arbitrary Unicode: each character maps to a keysym (keymap.char_to_keysym). If the
current keyboard map has it on level 0/1 of some keycode we press that (plus Shift).
Otherwise we temporarily bind the keysym to a *spare* keycode (one with no symbols in the
current map; Xvfb's default "us" map has ~18) with ChangeKeyboardMapping, then press it.
Binding stays in place (LRU) and is undone in `close()`: undoing it right after the press
would race with clients that look the keycode up only when they process the event
(they first see the MappingNotify, then refetch the map). When a text needs more distinct
unmapped characters than there are spare keycodes, we type in batches and wait
`remap_settle_ms` before re-binding a keycode that was just used.
"""
# ruff: noqa: BLE001, S110 - X calls are best effort: a failing window or property must
# not take the agent down; errors surface as ActionResult.error or a smaller snapshot.


from __future__ import annotations

import threading
import time
from typing import Any

from ...core.types import now_ms
from .keymap import (
    KeyStroke,
    SpareKeycodes,
    XK_Shift_L,
    combo_keysyms,
    plan_text,
    resolve,
)
from .ledger import (
    BUTTON_PRESS,
    BUTTON_RELEASE,
    KEY_PRESS,
    KEY_RELEASE,
    MOTION_NOTIFY,
    SelfInputLedger,
)

SCROLL_BUTTONS = {"up": 4, "down": 5, "left": 6, "right": 7}


class XTestInjector:
    def __init__(self, display: Any, ledger: SelfInputLedger, *, cmd_as_ctrl: bool = False,
                 drag_steps: int = 12, drag_step_ms: float = 4.0,
                 remap_settle_ms: float = 60.0) -> None:
        from Xlib.ext import xtest  # noqa: F401  (loads the extension methods)

        if not display.has_extension("XTEST"):
            raise PermissionError("X server has no XTEST extension: synthetic input unavailable")
        self.d = display
        self.ledger = ledger
        self.cmd_as_ctrl = cmd_as_ctrl
        self.drag_steps = drag_steps
        self.drag_step_ms = drag_step_ms
        self.remap_settle_ms = remap_settle_ms
        self.lock = threading.RLock()
        self.root = display.screen().root
        g = self.root.get_geometry()
        self.width, self.height = g.width, g.height
        info = display.display.info
        self._min_kc, self._max_kc = info.min_keycode, info.max_keycode
        self._spare = SpareKeycodes(self._find_spare_keycodes())
        self._spare_set = frozenset(self._spare.spare)
        self._last_use: dict[int, float] = {}  # keycode -> last press time (ms)
        self._original: dict[int, list[int]] = {}

    # ------------------------------------------------------------ low level
    def _fake(self, type: int, detail: int = 0, x: int = 0, y: int = 0) -> None:
        from Xlib import X

        if type == MOTION_NOTIFY:
            self.ledger.expect(type, 0, x, y)
            self.d.xtest_fake_input(X.MotionNotify, x=x, y=y)
        else:
            self.ledger.expect(type, detail)
            self.d.xtest_fake_input(type, detail)

    def _clamp(self, x: float, y: float) -> tuple[int, int]:
        return (min(max(round(x), 0), self.width - 1),
                min(max(round(y), 0), self.height - 1))

    def _move(self, x: float, y: float) -> tuple[int, int]:
        px, py = self._clamp(x, y)
        self._fake(MOTION_NOTIFY, 0, px, py)
        return px, py

    def _button(self, button: int) -> None:
        self._fake(BUTTON_PRESS, button)
        self._fake(BUTTON_RELEASE, button)

    def _lookup(self, keysym: int) -> list[tuple[int, int]]:
        # Spare keycodes are only reached through _bind, so the LRU knows they are in use.
        return [(kc, i) for kc, i in self.d.keysym_to_keycodes(keysym) if kc not in self._spare_set]

    def _keycode(self, keysym: int) -> KeyStroke:
        stroke = resolve(keysym, self._lookup)
        if stroke is not None:
            return stroke
        mapping = self._bind([keysym])
        return KeyStroke(mapping[keysym])

    # ------------------------------------------------------------ actions
    def move(self, x: float, y: float) -> tuple[int, int]:
        with self.lock:
            p = self._move(x, y)
            self.d.sync()
            return p

    def click(self, x: float, y: float, button: int = 1, count: int = 1) -> tuple[int, int]:
        with self.lock:
            p = self._move(x, y)
            for _ in range(count):
                self._button(button)
            self.d.sync()
            return p

    def drag(self, x0: float, y0: float, x1: float, y1: float) -> None:
        with self.lock:
            self._move(x0, y0)
            self._fake(BUTTON_PRESS, 1)
            self.d.sync()
            n = max(1, self.drag_steps)
            for i in range(1, n + 1):
                self._move(x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n)
                self.d.sync()
                if self.drag_step_ms:
                    time.sleep(self.drag_step_ms / 1000)  # pacing: toolkits ignore instant drags
            self._fake(BUTTON_RELEASE, 1)
            self.d.sync()

    def scroll(self, direction: str, amount: int, at: tuple[float, float] | None = None) -> None:
        button = SCROLL_BUTTONS[direction]
        with self.lock:
            if at is not None:
                self._move(*at)
            for _ in range(max(1, amount)):
                self._button(button)
            self.d.sync()

    def key(self, combo: str) -> None:
        mods, keysym = combo_keysyms(combo, cmd_as_ctrl=self.cmd_as_ctrl)
        with self.lock:
            mod_codes = [self._keycode(m).keycode for m in mods]
            stroke = self._keycode(keysym)
            if stroke.shift and XK_Shift_L not in mods:  # e.g. "ctrl++" needs Shift on US maps
                mod_codes.append(self._keycode(XK_Shift_L).keycode)
            for kc in mod_codes:
                self._fake(KEY_PRESS, kc)
            self._fake(KEY_PRESS, stroke.keycode)
            self._fake(KEY_RELEASE, stroke.keycode)
            for kc in reversed(mod_codes):
                self._fake(KEY_RELEASE, kc)
            self._last_use[stroke.keycode] = now_ms()
            self.d.sync()

    def type_text(self, text: str) -> None:
        if not text:
            return
        with self.lock:
            steps, _missing = plan_text(text, self._lookup)
            shift = self._keycode(XK_Shift_L).keycode
            i = 0
            while i < len(steps):
                # bind as many of the still-needed unmapped keysyms as fit, then type
                # until we reach one that is not bound
                need = list(dict.fromkeys(s for s in steps[i:] if isinstance(s, int)))
                mapping = self._bind(need) if need else {}
                if need and not mapping:
                    raise RuntimeError("no spare keycodes available for unmapped characters")
                while i < len(steps):
                    s = steps[i]
                    if isinstance(s, int):
                        if s not in mapping:
                            break
                        s = KeyStroke(mapping[s])
                    if s.shift:
                        self._fake(KEY_PRESS, shift)
                    self._fake(KEY_PRESS, s.keycode)
                    self._fake(KEY_RELEASE, s.keycode)
                    if s.shift:
                        self._fake(KEY_RELEASE, shift)
                    self._last_use[s.keycode] = now_ms()
                    i += 1
                self.d.sync()

    # ------------------------------------------------------------ spare keycodes
    def _find_spare_keycodes(self) -> list[int]:
        first = max(self._min_kc, 9)  # skip keycode 8: XKB treats it specially
        rows = self.d.get_keyboard_mapping(first, self._max_kc - first + 1)
        return [first + i for i, row in enumerate(rows) if all(ks == 0 for ks in row)]

    def _bind(self, keysyms: list[int]) -> dict[int, int]:
        """Bind keysyms to spare keycodes; returns keysym -> keycode for those bound."""
        mapping, changes = self._spare.assign(keysyms)
        if not changes:
            return mapping
        # Re-binding a keycode we pressed a moment ago could change what a slow client
        # reads for that press: give clients a short moment first.
        recent = max((self._last_use.get(kc, -1e18) for kc in changes), default=-1e18)
        wait = self.remap_settle_ms - (now_ms() - recent)
        if wait > 0:
            time.sleep(wait / 1000)
        for kc, ks in sorted(changes.items()):
            if kc not in self._original:
                self._original[kc] = [0]
            # same keysym on the plain and shifted level, so Shift state doesn't matter
            self.d.change_keyboard_mapping(kc, [(ks, ks)])
        self.d.sync()
        # Our own cache: python-xlib only refreshes it on MappingNotify, which we may never
        # read on this connection.
        lo, hi = min(changes), max(changes)
        self.d._update_keymap(lo, hi - lo + 1)
        return mapping

    def close(self) -> None:
        """Undo every temporary keycode binding."""
        with self.lock:
            if not self._original:
                return
            try:
                for kc in sorted(self._original):
                    self.d.change_keyboard_mapping(kc, [(0, 0)])
                self.d.sync()
            except Exception:
                pass
            self._original.clear()
            self._spare.assigned.clear()
