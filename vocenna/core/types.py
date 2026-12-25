"""Shared data types. This module is a contract: every layer imports from it.

Change it only by adding fields with defaults, so other layers keep working.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


def now_ms() -> float:
    """Monotonic clock in milliseconds. Use it for every latency timing."""
    return time.monotonic() * 1000.0


# ---------------------------------------------------------------- geometry


@dataclass(frozen=True)
class Point:
    x: float
    y: float


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def center(self) -> Point:
        return Point(self.x + self.w / 2, self.y + self.h / 2)

    def contains(self, p: Point) -> bool:
        return self.x <= p.x <= self.x + self.w and self.y <= p.y <= self.y + self.h

    def overlap(self, other: Rect) -> Rect | None:
        x, y = max(self.x, other.x), max(self.y, other.y)
        w, h = min(self.x + self.w, other.x + other.w) - x, min(self.y + self.h, other.y + other.h) - y
        return Rect(x, y, w, h) if w > 0 and h > 0 else None

    @property
    def sliver(self) -> bool:
        """Chromium's way of saying "scrolled out of view": the edge it went past, one point thick."""
        return 0 < self.w <= 1 or 0 < self.h <= 1


# ---------------------------------------------------------------- perception


@dataclass
class UIElement:
    """One node of an accessibility tree, flattened.

    `id` is stable for the life of a snapshot series: the same on-screen element keeps
    its id across reads while it exists, so a diff can say what changed.
    Ids are short strings like "e12" so the planner can write `click #e12`.
    """

    id: str
    role: str  # normalised role: button, textfield, securetextfield, link, menuitem, checkbox, radio, tab, list, row, text, window, group, other
    name: str = ""  # label / title / description, whichever is best
    value: str = ""  # current value for inputs, checkboxes, sliders
    bounds: Rect | None = None  # screen coordinates, points (not pixels)
    parent: str | None = None
    enabled: bool = True
    focused: bool = False
    actions: list[str] = field(default_factory=list)  # e.g. ["press", "focus"]
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class WindowInfo:
    """One open window, of any app. Only the front one's contents are in the tree."""

    id: str  # "w3", the same for as long as the window is open
    app: str
    title: str = ""
    bounds: Rect | None = None
    where: str = ""  # "top-left", "full", "other display", or "" when it is none of the places


@dataclass
class AXSnapshot:
    """A read of the focused window's accessibility tree."""

    app: str  # app name, e.g. "Safari"
    window: str  # window title
    elements: dict[str, UIElement]  # id -> element, in reading order (dicts keep insertion order)
    taken_ms: float = field(default_factory=now_ms)
    pid: int | None = None
    windows: list[WindowInfo] = field(default_factory=list)  # every window on screen, front first
    running: list[str] = field(default_factory=list)  # programs with a Dock icon, whether or not a window shows

    @property
    def frame(self) -> Rect | None:
        """The front window."""
        return next((el.bounds for el in self.elements.values() if el.role == "window" and el.bounds), None)

    def visible(self, el: UIElement) -> Rect | None:
        """The part of `el` inside the window: a chat's list is as long as all its messages, and its
        middle can lie far above the screen. All of it when none is inside (a menu beside the window)."""
        frame = self.frame
        return el.bounds if el.bounds is None or frame is None else el.bounds.overlap(frame) or el.bounds


@dataclass
class AXDiff:
    """What changed between two snapshots of the same app."""

    added: list[UIElement] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)  # ids
    changed: list[UIElement] = field(default_factory=list)  # new state of changed elements
    app_changed: bool = False  # focus moved to another app or window: send a full snapshot

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.changed or self.app_changed)


@dataclass
class Frame:
    """A captured screen frame. Only captured when the screen changed."""

    taken_ms: float
    width: int  # pixels after downscaling
    height: int
    png: bytes  # PNG-encoded, downscaled
    scale: float = 1.0  # screen points per frame pixel: point = pixel * scale
    changed_fraction: float = 1.0  # share of pixels that changed since the last kept frame


# ---------------------------------------------------------------- actions


SCROLL_SCREEN = 8  # tenths of the visible height: the next screenful, with a little of the last one
SCROLL_TO_END = 1000  # further than nearly any page is long
VOLUME_STEP = 20  # percent: a change that is heard


class ActionKind(str, Enum):
    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    RIGHT_CLICK = "right_click"
    MOVE = "move"
    DRAG = "drag"
    SCROLL = "scroll"
    TYPE = "type"
    KEY = "key"
    OPEN = "open"  # open / focus an app or URL
    QUIT = "quit"  # end an app (text: its name; "" = the one in front)
    VOLUME = "set_volume"  # the computer's own volume (direction: up, down, mute, unmute, or "" for exactly `amount`)
    PLAYBACK = "playback"  # of whatever is playing (text: play, pause, next, previous)
    POINT = "point"  # ask the pointer model to find and act on a described target
    WAIT = "wait"
    SHOW = "show"  # point something out to the user, who does the step themselves (teaching)
    FIND = "find"  # search all the text in the window and get the matches back (no screen change)
    DRAW = "draw"  # draw on the overlay: circle, box, arrow, underline, label, line; or clear
    FACES = "faces"  # find the faces visible on screen (camera, video, photo): targets #face1...
    IGNORE = "ignore"  # what was heard was not meant for Vocenna: do and say nothing
    REMEMBER = "remember"  # keep something the user said about themselves
    FORGET = "forget"
    WINDOW = "window"  # put a window in a half, quarter or the whole of the main screen, or minimise it
    CANVAS = "canvas"  # put HTML/CSS/JS the planner wrote on the overlay (a timer, a score, a game)
    SCREENSHOT = "screenshot"  # save the screen, or the part at `target` (`to`: the other corner), to the file `text`
    SAY = "say"  # tell the user something (overlay / transcript)
    ASK = "ask"  # ask the user a question and pause
    DONE = "done"  # task finished


SOUND = frozenset({ActionKind.VOLUME, ActionKind.PLAYBACK})  # no window is touched, nothing to look at after


@dataclass
class Target:
    """Where an action lands. Exactly one of element / point / description is set."""

    element: str | None = None  # accessibility id, e.g. "e12"
    point: Point | None = None  # screen point
    description: str | None = None  # natural-language target for the pointer model


@dataclass
class Action:
    kind: ActionKind
    target: Target | None = None
    to: Target | None = None  # drag destination
    text: str = ""  # TYPE text, KEY combo ("cmd+shift+t"), OPEN app/url, SAY/ASK/DONE message
    amount: int = 0  # SCROLL tenths of the visible height, WAIT milliseconds, VOLUME percent, or
    # TYPE: how long the whole text is, when this is one line of it
    direction: str = ""  # SCROLL: up/down/left/right, or "to" (the target or the text); VOLUME: up/down/mute/unmute
    raw: str = ""  # the planner line this came from
    id: str = ""  # set by the runner, e.g. "a17"
    shape: str = ""  # DRAW: circle | box | arrow | underline | label | line | clear; CANVAS: set | update | clear
    name: str = ""  # CANVAS: which widget
    keep: bool = False  # CANVAS: stays when the user moves on to something else (a timer)
    colour: str = ""  # DRAW: a colour name, or "" for the default
    points: list[Point] = field(default_factory=list)  # DRAW line: the points it goes through


class Risk(str, Enum):
    SAFE = "safe"  # read-only, navigation, scrolling
    NORMAL = "normal"  # typing, clicking ordinary controls
    CONFIRM = "confirm"  # send, delete, buy, pay, password, system settings: pause with preview
    BLOCKED = "blocked"  # never run without explicit user permission (shell, credentials export)


@dataclass
class ActionResult:
    ok: bool
    action_id: str = ""
    error: str = ""
    resolved_point: Point | None = None  # where a click actually landed
    started_ms: float = 0.0
    finished_ms: float = 0.0
