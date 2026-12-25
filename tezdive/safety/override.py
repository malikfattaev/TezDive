"""Human override: the human's own mouse/keyboard always wins.

Consumes `platform.user_input()` (real human events only; backends filter out our own
injected events) and publishes on the EventBus:

  * UserInterrupted(kind) for a click, drag, scroll or key press, debounced per kind: at most
    one per `debounce_ms` (leading edge), so a mouse drag doesn't flood the bus.
    A bare mouse move only counts once the pointer has travelled `move_takeover_pt` within
    `move_window_ms`: people talk to the agent with a hand resting on the trackpad, and every
    small drift used to cancel the task they had just asked for (seen on the first real-voice
    run). Backends that cannot tell moves from clicks report action "" and keep the old rule.
    While `close_watch()` is true (a countdown to a risky action is on screen) a move of
    `close_move_pt` is enough: any movement then pauses the count.
    While `speaking()` is true (and `after_speech_ms` after), the person is giving an
    instruction, not taking over: a scroll is ignored and a bare move needs `speaking_move_pt`.
    Clicks and keys still stop the task (16 Dec: drifts and scrolls while talking cancelled the
    very steps being asked for, six times in one session).
  * StopRequested("double_escape") when Escape is pressed twice within `double_escape_ms`
    (default 1.0 s). A third press starts a new pair.

Timing uses the events' own `at_ms` (stamped by the backend with now_ms()), so the
decision does not depend on how quickly this loop gets scheduled.
"""

from __future__ import annotations

from collections.abc import Callable

from ..core.events import EventBus, StopRequested, UserInterrupted
from ..core.platform import Platform, UserInputEvent

_ESCAPE = {"escape", "esc"}


class HumanOverride:
    def __init__(
        self,
        platform: Platform,
        bus: EventBus,
        *,
        debounce_ms: float = 250.0,
        double_escape_ms: float = 1000.0,
        move_takeover_pt: float = 140.0,
        move_window_ms: float = 700.0,
        close_watch: Callable[[], bool] | None = None,
        close_move_pt: float = 6.0,
        speaking: Callable[[], bool] | None = None,
        speaking_move_pt: float = 450.0,
        after_speech_ms: float = 1500.0,
        ours: Callable[[float, float], bool] = lambda x, y: False,
    ) -> None:
        self.platform = platform
        self.bus = bus
        self.debounce_ms = debounce_ms
        self.double_escape_ms = double_escape_ms
        self.move_takeover_pt = move_takeover_pt
        self.move_window_ms = move_window_ms
        self.close_watch = close_watch
        self.close_move_pt = close_move_pt
        self.speaking = speaking
        self.speaking_move_pt = speaking_move_pt
        self.after_speech_ms = after_speech_ms
        self.ours = ours  # TezDive's own flower is there: pressing or moving it is not taking over
        self._on_ours = False  # the button went down there and is not up yet
        self._spoke_at: float | None = None
        self._moves: list[tuple[float, float, float]] = []  # (at_ms, x, y) inside the window
        self._last_interrupt: dict[str, float] = {}
        self._last_escape: float | None = None
        self.interrupts = 0
        self.stops = 0

    async def run(self) -> None:
        """Run until cancelled (or the platform's input stream ends)."""
        async for ev in self.platform.user_input():
            self.handle(ev)

    def _deliberate_move(self, ev: UserInputEvent) -> bool:
        """True once the pointer has travelled far enough, recently, to mean "I'm taking over"."""
        if ev.x is None or ev.y is None:
            return True  # no position to judge by
        self._moves = [m for m in self._moves if ev.at_ms - m[0] <= self.move_window_ms]
        self._moves.append((ev.at_ms, ev.x, ev.y))
        travelled = sum(
            ((b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2) ** 0.5
            for a, b in zip(self._moves, self._moves[1:], strict=False)
        )
        try:
            close = bool(self.close_watch and self.close_watch())
        except Exception:  # noqa: BLE001
            close = False
        need = self.close_move_pt if close else (
            self.speaking_move_pt if self._talking(ev.at_ms) else self.move_takeover_pt)
        if travelled < need:
            return False
        self._moves.clear()
        return True

    def _talking(self, at_ms: float) -> bool:
        """The person is giving an instruction (or just finished one)."""
        try:
            on = bool(self.speaking and self.speaking())
        except Exception:  # noqa: BLE001
            on = False
        if on:
            self._spoke_at = at_ms
            return True
        return self._spoke_at is not None and at_ms - self._spoke_at <= self.after_speech_ms

    def handle(self, ev: UserInputEvent) -> None:
        kind = ev.kind or "key"
        if kind == "mouse" and ev.action == "click":  # down, then up
            if self._on_ours:
                self._on_ours = False
                return
            if ev.x is not None and ev.y is not None and self.ours(ev.x, ev.y):
                self._on_ours = True
                return
        if self._on_ours and ev.action == "drag":
            return
        if kind == "mouse" and ev.action == "scroll" and self._talking(ev.at_ms):
            try:
                counting = bool(self.close_watch and self.close_watch())
            except Exception:  # noqa: BLE001
                counting = False
            if not counting:
                return  # scrolling to look while talking is not taking over
        if kind == "mouse" and ev.action == "move" and not self._deliberate_move(ev):
            return
        last = self._last_interrupt.get(kind)
        if last is None or ev.at_ms - last >= self.debounce_ms:
            self._last_interrupt[kind] = ev.at_ms
            self.interrupts += 1
            self.bus.publish(UserInterrupted(kind=kind, detail=ev.action))
        if kind == "key" and ev.key.strip().lower() in _ESCAPE:
            if self._last_escape is not None and ev.at_ms - self._last_escape <= self.double_escape_ms:
                self._last_escape = None
                self.stops += 1
                self.bus.publish(StopRequested(reason="double_escape"))
            else:
                self._last_escape = ev.at_ms
