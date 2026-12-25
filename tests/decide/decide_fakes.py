"""Simple fakes for the decide tests (safety, pointer, latency, platform variants)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterator
from typing import Any

from vocenna.core.interfaces import (
    LatencyRecorder,
    PointerModel,
    PointerResult,
    SafetyDecision,
    SafetyGate,
)
from vocenna.core.types import (
    Action,
    ActionKind,
    ActionResult,
    AXSnapshot,
    Frame,
    Point,
    Risk,
    now_ms,
)
from vocenna.decide.settle import Settler
from vocenna.platforms.fake import FakePlatform


def fast_settler() -> Settler:
    return Settler(poll_ms=1, min_wait_unchanged_ms=0, timeout_ms=200)


class FakeSafety(SafetyGate):
    def __init__(self, rules: dict[str, Risk] | None = None, *, allow: bool = True,
                 confirm_delay_ms: float = 0.0) -> None:
        self.rules = rules or {}  # substring of action.raw or element id -> risk
        self.allow = allow
        self.confirm_delay_ms = confirm_delay_ms
        self.assessed: list[Action] = []
        self.confirmed: list[Action] = []

    def assess(self, action: Action, snapshot: AXSnapshot | None) -> SafetyDecision:
        self.assessed.append(action)
        for key, risk in self.rules.items():
            if key in action.raw or (action.target and action.target.element == key):
                return SafetyDecision(risk, reason=f"rule {key}", preview=action.raw)
        return SafetyDecision(Risk.NORMAL)

    async def confirm(self, action: Action, decision: SafetyDecision) -> bool:
        self.confirmed.append(action)
        if self.confirm_delay_ms:
            await asyncio.sleep(self.confirm_delay_ms / 1000)
        return self.allow


class FakePointer(PointerModel):
    def __init__(self, point: Point | None = None, status: str = "done") -> None:
        self.point = point or Point(480, 55)
        self.status = status
        self.calls: list[tuple[str, Frame]] = []

    async def locate(self, instruction: str, frame: Frame, previous: Frame | None = None) -> PointerResult:
        self.calls.append((instruction, frame))
        return PointerResult(self.point or Point(0, 0), "click", self.status)


class FakeLatency(LatencyRecorder):
    def __init__(self) -> None:
        self.spans: list[tuple[str, str, float, float]] = []
        self.marks: list[tuple[str, float, dict[str, Any]]] = []

    @contextlib.contextmanager
    def span(self, action_id: str, layer: str) -> Iterator[None]:
        t0 = now_ms()
        try:
            yield
        finally:
            self.spans.append((action_id, layer, t0, now_ms()))

    def mark(self, name: str, value_ms: float, **tags: Any) -> None:
        self.marks.append((name, value_ms, tags))

    def report(self) -> dict[str, dict[str, float]]:
        return {}

    def layers_for(self, action_id: str) -> set[str]:
        return {layer for aid, layer, _, _ in self.spans if aid == action_id}


class ScriptedPlatform(FakePlatform):
    """FakePlatform plus hooks: `on_perform(action, platform)` mutates the app, and
    `fail_on` makes matching actions fail."""

    def __init__(self, *, on_perform: Callable[[Action, FakePlatform], None] | None = None,
                 fail_on: set[str] | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self.on_perform = on_perform
        self.fail_on = fail_on or set()
        self.performed_ms: list[float] = []

    async def perform(self, action: Action, snapshot: AXSnapshot | None = None) -> ActionResult:
        self.performed_ms.append(now_ms())
        if action.target and action.target.element in self.fail_on:
            self.performed.append(action)
            return ActionResult(False, action.id, "element did not respond")
        res = await super().perform(action, snapshot)
        if self.on_perform is not None:
            self.on_perform(action, self)
        return res


def remove_on_click(trigger: str, removed: str) -> Callable[[Action, FakePlatform], None]:
    def hook(action: Action, p: FakePlatform) -> None:
        if action.kind == ActionKind.CLICK and action.target and action.target.element == trigger:
            p.elements.pop(removed, None)

    return hook
