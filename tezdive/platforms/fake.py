"""An in-memory platform for tests. Behaves like a tiny app with a few controls."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from ..core.platform import Platform, UserInputEvent
from ..core.types import (
    Action,
    ActionKind,
    ActionResult,
    AXSnapshot,
    Frame,
    Point,
    Rect,
    UIElement,
    now_ms,
)


def demo_elements() -> dict[str, UIElement]:
    els = [
        UIElement("e1", "window", "Notes", bounds=Rect(0, 0, 800, 600)),
        UIElement("e2", "textfield", "Title", value="", bounds=Rect(20, 40, 400, 30), parent="e1"),
        UIElement("e3", "button", "Save", bounds=Rect(440, 40, 80, 30), parent="e1"),
        UIElement("e4", "button", "Delete note", bounds=Rect(540, 40, 120, 30), parent="e1"),
        UIElement("e5", "list", "Notes list", bounds=Rect(20, 90, 760, 480), parent="e1"),
    ]
    return {e.id: e for e in els}


class FakePlatform(Platform):
    name = "fake"

    def __init__(self, *, action_delay_ms: float = 0.0) -> None:
        self.app = "Notes"
        self.window = "Untitled"
        self.elements = demo_elements()
        self.performed: list[Action] = []
        self.screenshots: list[str] = []  # paths save_screenshot() was given (nothing is written)
        self.screenshot_part: Rect | None = None  # the part of the screen in the last one
        self.focused: str | None = None
        self.action_delay_ms = action_delay_ms
        self._input: asyncio.Queue[UserInputEvent] = asyncio.Queue()
        self._frame_counter = 0
        self._last_frame_counter = -1

    # perception
    async def read_tree(self, max_elements: int = 400) -> AXSnapshot:
        els = {k: v for k, v in list(self.elements.items())[:max_elements]}
        return AXSnapshot(self.app, self.window, els)

    async def capture_frame(self, max_width: int = 1280, min_change: float = 0.002) -> Frame | None:
        if self._frame_counter == self._last_frame_counter and min_change > 0:
            return None
        self._last_frame_counter = self._frame_counter
        return Frame(taken_ms=now_ms(), width=800, height=600, png=b"\x89PNG-fake")

    def screen_size(self) -> tuple[int, int]:
        return (800, 600)

    async def save_screenshot(self, path: str, part: Rect | None = None) -> None:
        self.screenshots.append(path)
        self.screenshot_part = part

    async def element_at(self, point: Point) -> str | None:
        hit = None
        for el in self.elements.values():
            if el.bounds and el.bounds.contains(point):
                hit = el.id  # last (innermost) wins
        return hit

    # action
    async def perform(self, action: Action, snapshot: AXSnapshot | None = None) -> ActionResult:
        start = now_ms()
        if self.action_delay_ms:
            await asyncio.sleep(self.action_delay_ms / 1000)
        self.performed.append(action)
        self._frame_counter += 1
        point = None
        if action.target and action.target.element:
            el = self.elements.get(action.target.element)
            if el is None:
                return ActionResult(False, action.id, f"no element {action.target.element}", None, start, now_ms())
            point = el.bounds.center if el.bounds else None
            if action.kind in (ActionKind.CLICK, ActionKind.TYPE):
                self.focused = el.id
        elif action.target and action.target.point:
            point = action.target.point
        if action.kind == ActionKind.TYPE:
            fid = (action.target.element if action.target and action.target.element else self.focused)
            if fid and fid in self.elements:
                self.elements[fid].value += action.text
        if action.kind == ActionKind.OPEN:
            self.app = action.text
        if action.kind == ActionKind.QUIT:
            self.app = "Finder"
        return ActionResult(True, action.id, resolved_point=point, started_ms=start, finished_ms=now_ms())

    # the human
    def push_user_input(self, kind: str = "mouse", key: str = "") -> None:
        self._input.put_nowait(UserInputEvent(kind, now_ms(), key))

    async def user_input(self) -> AsyncIterator[UserInputEvent]:  # type: ignore[override]
        while True:
            yield await self._input.get()
