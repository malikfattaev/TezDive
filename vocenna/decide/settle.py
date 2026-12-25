"""Settle-waiting after an action, instead of fixed sleeps.

`Settler.settle()` polls `read_tree` (and optionally `capture_frame`) until two consecutive
reads are the same, or `timeout_ms` passes. A tree that still equals the pre-action tree is
not trusted as "settled" until `min_wait_unchanged_ms` has passed, because many apps react a
frame or two after the input event. Stage 2 can swap in an event-driven settler (AX
notifications, ScreenCaptureKit dirty rects) by implementing the same `settle()` method.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from ..core.platform import Platform, diff_snapshots
from ..core.types import AXSnapshot, now_ms


@dataclass
class SettleResult:
    snapshot: AXSnapshot
    waited_ms: float
    stable: bool  # two equal reads in a row (False = timed out)
    changed: bool  # differs from the snapshot before the action
    reads: int = 0


def same_tree(a: AXSnapshot | None, b: AXSnapshot) -> bool:
    return a is not None and diff_snapshots(a, b).empty


class Settler:
    def __init__(
        self,
        *,
        timeout_ms: float = 1500.0,
        poll_ms: float = 40.0,
        min_wait_unchanged_ms: float = 150.0,
        use_frames: bool = False,
        max_elements: int = 400,
    ) -> None:
        self.timeout_ms = timeout_ms
        self.poll_ms = poll_ms
        self.min_wait_unchanged_ms = min_wait_unchanged_ms
        self.use_frames = use_frames  # also require "no new frame" (capture_frame -> None)
        self.max_elements = max_elements

    async def settle(self, platform: Platform, before: AXSnapshot | None,
                     enough: Callable[[AXSnapshot], bool] | None = None) -> SettleResult:
        """`enough`: the screen shows for certain what the action was for, so nothing is left to wait for."""
        start = now_ms()
        prev = await platform.read_tree(self.max_elements)
        reads = 1
        if enough is not None and enough(prev):
            return SettleResult(prev, now_ms() - start, True, True, reads)
        while True:
            elapsed = now_ms() - start
            if elapsed >= self.timeout_ms:
                return SettleResult(prev, elapsed, False, not same_tree(before, prev), reads)
            await asyncio.sleep(self.poll_ms / 1000)  # a poll interval, not a fixed delay
            cur = await platform.read_tree(self.max_elements)
            reads += 1
            if enough is not None and enough(cur):
                return SettleResult(cur, now_ms() - start, True, True, reads)
            frame_quiet = True
            if self.use_frames:
                frame_quiet = await platform.capture_frame() is None
            elapsed = now_ms() - start
            if same_tree(prev, cur) and frame_quiet:
                changed = not same_tree(before, cur)
                if changed or before is None or elapsed >= self.min_wait_unchanged_ms:
                    return SettleResult(cur, elapsed, True, changed, reads)
            prev = cur


class NoSettler(Settler):
    """Reads the tree once and returns (for tests and for apps that never settle)."""

    async def settle(self, platform: Platform, before: AXSnapshot | None,
                     enough: Callable[[AXSnapshot], bool] | None = None) -> SettleResult:
        start = now_ms()
        snap = await platform.read_tree(self.max_elements)
        return SettleResult(snap, now_ms() - start, True, not same_tree(before, snap), 1)
