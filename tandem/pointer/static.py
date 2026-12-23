"""A pointer model with canned answers, for tests and dry runs."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..core.interfaces import PointerModel, PointerResult
from ..core.types import Frame, Point

ORIGIN = Point(0, 0)


@dataclass
class PointerCall:
    instruction: str
    frame: Frame
    previous: Frame | None


class StaticPointer(PointerModel):
    """Returns `results` in order (the last one repeats), or a click at `point`.

    `answers` maps an instruction (case-insensitive) to a fixed result, checked first.
    Every call is recorded in `calls`.
    """

    def __init__(
        self,
        results: Sequence[PointerResult] | None = None,
        *,
        point: Point = ORIGIN,
        gesture: str = "click",
        answers: dict[str, PointerResult] | None = None,
    ) -> None:
        self.results = list(results or [PointerResult(point, gesture, "done")])
        self.answers = {k.lower(): v for k, v in (answers or {}).items()}
        self.calls: list[PointerCall] = []
        self.warmed = False

    async def warm(self) -> None:
        self.warmed = True

    async def locate(self, instruction: str, frame: Frame, previous: Frame | None = None) -> PointerResult:
        self.calls.append(PointerCall(instruction, frame, previous))
        hit = self.answers.get(instruction.lower())
        if hit is not None:
            return hit
        i = min(len(self.calls) - 1, len(self.results) - 1)
        return self.results[i]
