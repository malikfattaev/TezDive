"""Keeping a drawing attached to a face that moves (a name tag on a camera view).

Faces are followed by POSITION only: each new set of face rectangles is matched to the tracked
ones by nearest centre. Nothing here recognises anyone, so if two people swap places quickly
their tags can swap too. The names always come from the user.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from ..core.events import Drawing, EventBus, LiveState
from ..core.platform import Platform
from ..core.types import Rect

log = logging.getLogger(__name__)


def _centre(r: Rect) -> tuple[float, float]:
    return r.x + r.w / 2, r.y + r.h / 2


def match_faces(tracked: dict[str, Rect], seen: list[Rect], reach: float = 1.6) -> dict[str, Rect]:
    """Where each tracked face is now: the nearest seen face, each used once, and only within
    `reach` face-widths of where it was. A face that is not found keeps its last place."""
    pairs = []
    for key, old in tracked.items():
        ox, oy = _centre(old)
        for i, new in enumerate(seen):
            nx, ny = _centre(new)
            d = ((nx - ox) ** 2 + (ny - oy) ** 2) ** 0.5
            if d <= reach * max(old.w, new.w, 1.0):
                pairs.append((d, key, i))
    out = dict(tracked)
    used: set[int] = set()
    done: set[str] = set()
    for _d, key, i in sorted(pairs):
        if key in done or i in used:
            continue
        out[key] = seen[i]
        done.add(key)
        used.add(i)
    return out


def head(face: Rect) -> Rect:
    """The detector's box runs from the brows to the chin. Drawings look right on the whole
    head: a name tag above the hair, a circle around the head, not across the forehead."""
    return Rect(face.x - 0.12 * face.w, face.y - 0.45 * face.h, face.w * 1.24, face.h * 1.55)


def moved(a: Rect, b: Rect, by: float = 2.0) -> bool:
    return abs(a.x - b.x) > by or abs(a.y - b.y) > by or abs(a.w - b.w) > by or abs(a.h - b.h) > by


class OverlayItems:
    """What is on the overlay now, and which task put it there. Things shown for one request
    come down when a later request starts working in an app; a game's score board once covered
    the top of the screen for the rest of a session. `keep` is for what should stay (a timer)."""

    def __init__(self) -> None:
        self.items: dict[str, tuple[str, str, bool]] = {}  # id -> (what it is, task, keep)

    def put(self, item_id: str, what: str, task_id: str, keep: bool = False) -> None:
        self.items[item_id] = (what, task_id, keep)

    def drop(self, item_id: str = "") -> None:
        if item_id:
            self.items.pop(item_id, None)
        else:
            self.items.clear()

    def left_over(self, task_id: str) -> list[str]:
        return [i for i, (_w, t, keep) in self.items.items() if t != task_id and not keep]

    def describe(self) -> str:
        return ", ".join(w + (" (keep)" if k else "") for w, _t, k in self.items.values())


class FaceFollower:
    """While any drawing is attached to a face, look for the faces a few times a second and
    publish a move for each drawing whose face has moved. Stops when live mode is switched off:
    off means nothing is being captured."""

    def __init__(self, platform: Platform, bus: EventBus, *, interval_s: float = 0.1,
                 gone_after: int = 15) -> None:
        self.gone_after = gone_after  # about 2.5 s without a face
        self.platform, self.bus, self.interval_s = platform, bus, interval_s
        self.faces: dict[str, Rect] = {}  # "face1" -> where it was last seen
        self.attached: dict[str, str] = {}  # drawing id -> face key
        self.items = OverlayItems()
        self._unseen = 0  # looks in a row that found no face at all
        self._task: asyncio.Task[None] | None = None
        self._live: asyncio.Queue[LiveState] | None = None  # listened to once something follows

    def set_faces(self, faces: dict[str, Rect]) -> None:
        self.faces = dict(faces)

    def attach(self, drawing_id: str, face: str) -> None:
        self.attached[drawing_id] = face
        if self._live is None:
            self._live = self.bus.subscribe(LiveState)
        self._unseen = 0
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self.attached.clear()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def step(self) -> None:
        """One look: update the tracked faces and publish moves (split out for tests)."""
        seen = await self.platform.find_faces()
        self._unseen = 0 if seen else self._unseen + 1
        if self._unseen >= self.gone_after:
            # the camera or video was closed: a name tag over nothing is just litter
            for drawing_id in list(self.attached):
                self.bus.publish(Drawing("clear", drawing_id))
                self.bus.publish(Drawing("canvas_clear", drawing_id))
                self.items.drop(drawing_id)
                self.items.drop(f"canvas:{drawing_id}")
            self.attached.clear()
            return
        now = match_faces(self.faces, seen)
        for drawing_id, face in list(self.attached.items()):
            new, old = now.get(face), self.faces.get(face)
            if new is not None and old is not None and moved(old, new):
                self.bus.publish(Drawing("move", drawing_id, bounds=head(new)))
        self.faces = now

    async def _run(self) -> None:
        while self.attached:
            while self._live is not None and not self._live.empty():
                if self._live.get_nowait().state == "off":
                    self.attached.clear()
                    return
            try:
                await self.step()
            except Exception as e:  # noqa: BLE001 - a failed look is skipped, not fatal
                log.debug("face follow step failed: %s", e)
            await asyncio.sleep(self.interval_s)
