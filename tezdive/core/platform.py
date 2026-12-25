"""The platform contract: what every OS backend (the Mac, the stand-in for tests) provides.

The agent core only talks to the OS through this interface, so backends are swappable
and the core is testable with `FakePlatform` (tezdive/platforms/fake.py).
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass

from .types import Action, ActionResult, AXDiff, AXSnapshot, Frame, Point, Rect, UIElement


@dataclass
class UserInputEvent:
    """A real mouse or keyboard event from the human. Any of these pauses the agent."""

    kind: str  # "mouse" | "key"
    at_ms: float
    key: str = ""  # for key events, e.g. "escape"
    # What the mouse did, when the backend can tell: "move" | "click" | "drag" | "scroll".
    # "" = unknown, treated as deliberate. A bare move only counts as taking over once the
    # pointer has travelled some distance (a hand resting on a trackpad moves it a little).
    action: str = ""
    x: float | None = None  # pointer position in screen points, for moves
    y: float | None = None


class Platform(ABC):
    """One OS backend. All methods are async; blocking OS calls run in a thread."""

    name: str = "abstract"

    # -- lifecycle --------------------------------------------------------
    async def start(self) -> None:
        """Acquire permissions, open capture streams. Raise PermissionError with a
        human-readable message naming the missing permission."""

    async def stop(self) -> None:
        """Release everything start() acquired."""

    # -- perception ---------------------------------------------------------
    @abstractmethod
    async def read_tree(self, max_elements: int = 400) -> AXSnapshot:
        """Read the focused window's accessibility tree, flattened, interactive and
        named elements first. Ids must stay stable across reads (see UIElement)."""

    @abstractmethod
    async def capture_frame(self, max_width: int = 1280, min_change: float = 0.002) -> Frame | None:
        """Capture the screen, downscaled to max_width. Return None if less than
        min_change of the pixels changed since the last frame this returned."""

    async def capture_for(self, consumer: str, max_width: int = 1280,
                          min_change: float = 0.002) -> Frame | None:
        """Like capture_frame, but with change detection kept per `consumer`, so two readers
        (the runner's screenshots, the live screen watcher) do not hide changes from each
        other. Backends without separate tracking fall back to the shared one."""
        return await self.capture_frame(max_width, min_change)

    async def find_text(self, query: str, limit: int = 8) -> list[str]:
        """Search ALL the text in the focused window, including what read_tree leaves out to
        stay small (a long web page has thousands of elements). Backends override this with a
        deeper read; the default searches a larger ordinary read."""
        return search_snapshot(await self.read_tree(2000), query, limit=limit)

    async def find_faces(self) -> list[Rect]:
        """Where the faces on screen are (a camera view, a video, a photo), in screen points,
        left to right. Detection only: it cannot tell who anyone is. Backends without on-device
        image analysis return none."""
        return []

    async def save_screenshot(self, path: str, part: Rect | None = None) -> None:
        """Save a picture of the screen (or of `part` of it), as the user sees it, to `path` (PNG). For the user
        to keep or attach; never sent anywhere by this. Backends that cannot, raise."""
        raise NotImplementedError("saving a screenshot is not supported here")

    @abstractmethod
    def screen_size(self) -> tuple[int, int]:
        """Main screen size in points."""

    # -- action -------------------------------------------------------------
    @abstractmethod
    async def perform(self, action: Action, snapshot: AXSnapshot | None = None) -> ActionResult:
        """Run one action. Element targets resolve through `snapshot` (centre of bounds,
        or an accessibility press action where the backend supports it). POINT, SAY,
        ASK, DONE and WAIT are handled by the core, never sent here."""

    @abstractmethod
    async def element_at(self, point: Point) -> str | None:
        """Accessibility id of the element under a point, if any (used to check
        pointer-model clicks before they run)."""

    # -- the human --------------------------------------------------------
    @abstractmethod
    def user_input(self) -> AsyncIterator[UserInputEvent]:
        """Stream of real human input events. Events caused by our own perform()
        calls must NOT appear here."""


def search_snapshot(snapshot: AXSnapshot, query: str, *, limit: int = 8, after: int = 4,
                    max_chars: int = 160) -> list[str]:
    """Lines of text in the snapshot that contain `query` (all of its words, any case), each
    with the few pieces of text that follow it: on a page, the value usually comes right after
    its label ("Population" ... "14,094,034")."""
    words = [w for w in query.lower().split() if w]
    texts: list[str] = []
    for el in snapshot.elements.values():
        for piece in (el.name, el.value):
            piece = " ".join(str(piece or "").split())
            if piece and (not texts or texts[-1] != piece):
                texts.append(piece)
    out: list[str] = []
    last = -10
    for i, text in enumerate(texts):
        low = text.lower()
        if not words or not all(w in low for w in words):
            continue
        if i - last <= after:
            continue  # already shown as context of the previous match
        last = i
        follow = [t[:max_chars] for t in texts[i + 1:i + 1 + after]]
        line = text[:max_chars * 2]
        out.append(line + (" | then: " + " | ".join(follow) if follow else ""))
        if len(out) >= limit:
            break
    return out


def place_of(snapshot: AXSnapshot, query: str) -> UIElement | None:
    """What on the page the words name best: the most of what they say, then a name that says little
    else, then the widest (a section is called like the tab that leads to it, and is wider)."""
    words = re.findall(r"\w+", query.casefold())

    def fit(el: UIElement) -> tuple[int, int, float]:
        name = " ".join(el.name.casefold().split())
        return sum(len(w) for w in words if re.search(rf"\b{w}", name)), -len(name), el.bounds.w if el.bounds else 0

    named = [el for el in snapshot.elements.values() if el.name and el.role != "window"]
    best = max(named, key=fit, default=None)
    return best if best is not None and 2 * fit(best)[0] >= len("".join(words)) > 0 else None


def diff_snapshots(old: AXSnapshot | None, new: AXSnapshot) -> AXDiff:
    """Shared, platform-independent diff. Backends must keep ids stable for this to work.

    Another title alone is not another window: Telegram and web pages count unread messages in it."""
    if old is None or old.app != new.app or old.window != new.window and \
            2 * len(old.elements.keys() & new.elements.keys()) <= len(new.elements):
        return AXDiff(added=list(new.elements.values()), app_changed=True)
    diff = AXDiff()
    for eid, el in new.elements.items():
        prev = old.elements.get(eid)
        if prev is None:
            diff.added.append(el)
        elif (prev.name, prev.value, prev.bounds, prev.enabled, prev.focused, prev.role) != (
            el.name,
            el.value,
            el.bounds,
            el.enabled,
            el.focused,
            el.role,
        ):
            diff.changed.append(el)
    diff.removed = [eid for eid in old.elements if eid not in new.elements]
    return diff
