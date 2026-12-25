"""A tiny async event bus. Layers publish and subscribe without importing each other."""

from __future__ import annotations

import asyncio
import itertools
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .types import Action, ActionResult, Point, Rect, now_ms


@dataclass
class Event:
    at_ms: float = field(default_factory=now_ms, kw_only=True)


@dataclass
class SpeechPartial(Event):
    text: str  # the whole utterance so far, not just the new words
    utterance_id: int = 0
    # The leading part of `text` that will not change any more (streaming recognisers mark
    # words final one by one). "" when the recogniser cannot tell: then nothing may be acted on
    # before SpeechFinal.
    stable: str = ""
    paused: bool = False  # they have stopped for a moment: this is all of it, unless they go on


@dataclass
class SpeechFinal(Event):
    text: str
    utterance_id: int = 0
    speech_end_ms: float = 0.0  # when the speaker stopped (to time the first action)
    speech_start_ms: float = 0.0  # when they began, if the recogniser says (0: it does not)


@dataclass
class VoiceActivity(Event):
    """Somebody has begun to speak, or has stopped. It comes before any word is recognised."""

    active: bool


@dataclass
class UserInterrupted(Event):
    kind: str  # "mouse" | "key" | "voice"
    detail: str = ""  # for the mouse: "move" | "click" | "drag" | "scroll" ("" = unknown)


@dataclass
class StopRequested(Event):
    reason: str = "user"


@dataclass
class ActionStarted(Event):
    action: Action
    point: Point | None = None  # where on screen it will act (screen points), for the overlay
    label: str = ""  # the target's name, e.g. "Save"
    bounds: Rect | None = None  # the target element's frame, so the overlay can outline it


@dataclass
class Drawing(Event):
    """Something to draw on the overlay, move, or remove. Screen points, top-left origin."""

    op: str  # "add" | "move" | "clear" | "canvas" (text = HTML) | "canvas_js" (text = JavaScript) | "canvas_clear"
    id: str = ""  # "" with clear: remove everything
    shape: str = ""  # circle | box | arrow | underline | label | line
    bounds: Rect | None = None  # what the shape is drawn around or points at
    start: Point | None = None  # arrow: where it starts (otherwise chosen beside the target)
    points: list[Point] = field(default_factory=list)  # line: the points it goes through
    text: str = ""
    colour: str = ""


@dataclass
class OverlayReport(Event):
    """What the overlay says back about canvas content: it ran, or its script failed."""

    kind: str  # "ok" | "error"
    name: str = ""
    message: str = ""


@dataclass
class CanvasSignal(Event):
    """A canvas page called `TezDive.signal(name, data)`: something happened there that TezDive
    should look at now (a countdown ended, a value crossed a line). `data` and `state` are JSON
    text, cut short; `state` is what the planner stored in the page (`TezDive.state`, and the
    widget's data-* attributes)."""

    name: str
    data: str = ""
    state: str = ""
    widget: str = ""  # the canvas it came from ("" when called outside one)


@dataclass
class ActionFinished(Event):
    action: Action
    result: ActionResult


@dataclass
class NeedsConfirmation(Event):
    action: Action
    preview: str  # what the user is shown
    deadline_ms: float = 0.0
    # An answer given by a click names the request it was shown for, so that a late one can
    # never approve something else.
    id: int = field(default_factory=itertools.count(1).__next__)
    must_approve: bool = True  # False: it goes ahead by itself after a short pause
    card: dict[str, Any] = field(default_factory=dict)  # title, rows, yes, no (see safety/card.py)


@dataclass
class Countdown(Event):
    """A risky action that happens by itself when the count runs out (see safety/gate.py).
    Published when it starts, about once a second, and at each change of state."""

    task_id: str
    state: str  # "counting" | "paused" | "done" | "cancelled"
    seconds_left: float = 0.0
    total: float = 10.0
    what: str = ""  # in full: "Send to maya@example.com"
    target: Rect | None = None  # the button TezDive will press
    heard: str = ""  # the words that paused it


@dataclass
class AgentSaid(Event):
    """Text for the person (from `say` or `ask`), for the overlay, transcript or voice."""

    text: str
    task_id: str = ""
    is_question: bool = False
    choices: list[str] = field(default_factory=list)  # answers to choose from, if it has any


@dataclass
class AnswerReady(Event):
    """The moment to read an answer or a question aloud: it is their turn to listen."""

    text: str


@dataclass
class TaskStatus(Event):
    task_id: str
    state: str  # running | waiting_confirmation | done | failed | stopped
    message: str = ""


@dataclass
class LiveNote(Event):
    """Something the live model noticed on screen ("a dialog opened", "the page loaded")."""

    text: str
    kind: str = "see"


@dataclass
class LiveState(Event):
    """What live mode is doing, for the overlay: off | listening | hearing | thinking |
    acting | speaking | paused | confirm."""

    state: str
    by_name: bool = False  # off, but it comes when it is called by its name


@dataclass
class HotkeyPressed(Event):
    """The live-mode hotkey (pressed in the overlay helper)."""

    name: str = "toggle"


@dataclass
class StepHeard(Event):
    """Which words of an utterance a step came from, and how it is going. Positions count the
    words of the text split at spaces: they survive a recogniser that rewrites punctuation."""

    utterance_id: int
    step: int  # the same step keeps its number while its words and state change
    first: int
    last: int  # one past the last word
    state: str  # "waiting" (for its turn) | "now" (being done) | "done" | "plain" (given up)


@dataclass
class CaughtUp(Event):
    """The planner has done everything it was asked so far and waits for more words."""

    task_id: str
    shown: str = ""  # the unfinished words it was shown last
    held: int = 0  # lines it wrote that must wait until that step has been said to its end


@dataclass
class Trouble(Event):
    """Something is wrong that the person should know or fix, in plain words."""

    title: str
    detail: str = ""
    buttons: list[dict[str, str]] = field(default_factory=list)  # {"label", "do", "value"}


@dataclass
class StripClicked(Event):
    """A button or a row of the strip was clicked: the same as saying it."""

    do: str  # "yes" | "no" | "choose" | "carry_on" | "say"
    value: str = ""  # choose, say: the words
    ref: str = ""  # what it was shown for: the id of a NeedsConfirmation, or a task


@dataclass
class VoiceLevel(Event):
    """How loud the microphone is, 0 to 1."""

    level: float


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[type, list[asyncio.Queue[Any]]] = defaultdict(list)

    def subscribe(self, *types: type[Event], maxsize: int = 256) -> asyncio.Queue[Any]:
        q: asyncio.Queue[Any] = asyncio.Queue(maxsize=maxsize)
        for t in types:
            self._subs[t].append(q)
        return q

    def publish(self, event: Event) -> None:
        for t, queues in self._subs.items():
            if isinstance(event, t):
                for q in queues:
                    if q.full():  # drop the oldest: never block the publisher
                        q.get_nowait()
                    q.put_nowait(event)
