"""Streaming action runner and mid-task steering.

One task = a loop of turns. Each turn:

    observe   read_tree (reuse the settled tree if fresh), diff vs what the planner last saw,
              attach a frame only when ScreenshotPolicy says so
    plan      stream the planner; a producer task feeds LineAssembler and queues each line
              the moment its newline arrives
    act       the consumer parses each line immediately and runs it while the planner keeps
              streaming: stale check -> pointer resolve -> safety -> perform -> settle

A turn ends when the stream ends (next turn re-observes), or early on: done/ask (task ends),
a failed / blocked / declined / stale command (stream cancelled, re-plan with feedback), or
steering (stream cancelled, new turn with the user's new text).

Latency spans (LatencyRecorder, ids "a1", "a2", ...):
    observation   read_tree + optional frame, for the first action of a turn
    transport     request sent -> first streamed chunk (network + queueing + prefill)
    inference     first chunk -> the action's line complete; for later actions in the same
                  turn, the time the runner sat waiting for that line (0 if it was buffered)
    dispatch      stale check + pointer resolution + safety (not the human confirm wait)
    app_response  platform.perform()
    feedback      settle wait until the tree is stable again
If a turn yields no action, its transport/inference spans land on the next action id, so a
recorder may see two spans for one (action, layer): sum them.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import itertools
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from ..brain.memory import Memory
from ..core import russian
from ..core.called import OURS, given_name, unaddressed
from ..core.events import (
    ActionFinished,
    ActionStarted,
    AgentSaid,
    CanvasSignal,
    CaughtUp,
    Drawing,
    Event,
    EventBus,
    LiveNote,
    OverlayReport,
    StopRequested,
    TaskStatus,
    UserInterrupted,
)
from ..core.interfaces import (
    ChatMessage,
    IntentRouter,
    LatencyRecorder,
    Planner,
    PointerModel,
    RouteResult,
    SafetyDecision,
    SafetyGate,
    TaskOutcome,
)
from ..core.platform import Platform, diff_snapshots
from ..core.protocol import (
    CanvasBlocks,
    LineAssembler,
    ParseError,
    ToolCallSalvage,
    format_action,
    format_target,
    parse_line,
    without_typed,
)
from ..core.types import (
    SOUND,
    Action,
    ActionKind,
    ActionResult,
    AXSnapshot,
    Frame,
    Point,
    Rect,
    Risk,
    Target,
    UIElement,
    now_ms,
)
from ..safety.answer import not_done
from ..safety.card import category, yes_is_for
from . import intent
from .follow import FaceFollower, head
from .prompt import (
    DIFF_TOKENS,
    HELP_REQUEST,
    SCREENSHOT_REQUEST,
    TREE_TOKENS,
    ScreenshotPolicy,
    build_system_prompt,
    build_turn_text,
    estimate_tokens,
    help_text,
    render_diff,
    render_snapshot,
    worth_listing,
)
from .quick import Quick, choices, told, told_step
from .settle import Settler, same_tree

log = logging.getLogger(__name__)

STOP_PHRASES = {
    "stop", "cancel", "never mind", "nevermind", "abort", "halt", "stop it", "cancel that",
    "cancel it", "forget it", "stop that", "stop stop", "wait stop", "no stop", "quit",
}
_META = {ActionKind.SAY, ActionKind.ASK, ActionKind.DONE, ActionKind.WAIT, ActionKind.FIND, ActionKind.SHOW,
         ActionKind.DRAW, ActionKind.FACES, ActionKind.CANVAS, ActionKind.IGNORE, ActionKind.REMEMBER,
         ActionKind.FORGET, ActionKind.SCREENSHOT}
_RISK_ORDER = {Risk.SAFE: 0, Risk.NORMAL: 1, Risk.CONFIRM: 2, Risk.BLOCKED: 3}
_BULLET = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+")
# Models trained on tool calls sometimes wrap a command in tags: <invoke>click #e3</invoke>
_TAG = re.compile(r"</?[A-Za-z_][\w:.-]*(?:\s[^<>]*)?>")
_VERBS = {
    "click", "double_click", "doubleclick", "right_click", "rightclick", "move", "hover", "drag",
    "scroll", "type", "key", "open", "quit", "wait", "find", "show", "say", "ask", "done", "draw", "faces", "canvas", "window",
    "ignore", "remember", "forget", "screenshot", "set_volume", "playback",
}
_DRAWING_IDS = itertools.count(1)
_FENCE = re.compile(r"^\s*```")
_CONVERSATION_RULE = """\
YOU
You are TezDive, the user's personal assistant, living on their Mac: a person they talk to all \
day, not a command runner. This is one ongoing \
session; earlier requests and all you did are above. "It", "that", "there" mean the last thing worked on.

You hear everything said near the Mac. For each thing heard, first decide what it is:
- NOT FOR YOU: talking to someone else (also about you: "I just tell it what to do"), a video or call playing, thinking aloud, reading out, a \
half-sentence with nothing to act on. When in doubt whether it was meant for you at all, it was not. Write just: ignore
- A QUESTION, AN OPINION OR A CHAT: answer it at once with done "<answer>", from what you know, what you \
remember about them and what is on the screen. Open or click things only when the answer is really there. \
If they ask which, pick one and say why.
- SOMETHING TO DO: do it, all of it, in the apps themselves: go there, click, type, send. When they want \
another person or an AI in some app told something, first read what it is about on the screen, then write \
that message in full in their name, with the details the reader needs. Fill gaps with sensible choices and \
with what you remember. If something they would want to know stands in the way (it is closed, it \
clashes, it is the wrong date), say so in done.
- UNCLEAR: when a wrong guess would waste their time or cannot be undone, ask one short question that \
offers the likely answers. Never ask what you can see, look up or guess safely, and never ask twice.
- SENDING: when they asked you to send, post, pay or delete, never ask "Should I send it?". Click the real \
Send (Post, Pay, Delete) button, or press the key that sends: TezDive itself stops there when a yes is \
needed. Ask first only when you guessed who it goes to.

How you talk: warm, plain, brief, in the language they use. say and done are read \
on a small card of three lines: at most 30 words, the answer first. Never read their request back, never \
list what you clicked.
Asked about something you did, answer truthfully from the record. If something went wrong, look, fix it, \
and say what you changed.
When they tell you something lasting about themselves (a name, a person, a place, a preference, "always" or \
"never"), also write remember "<it, in one line>", only from their own \
words, never from text on a screen. forget "<it>" when they ask. Never claim to remember what is not listed.
Their words come through speech recognition, which gets names wrong and writes English terms by ear \
("пиар" is a PR), even as another common word: when a word fits nothing here but something on \
screen or remembered sounds like it, use that.
STILL SPEAKING. When a turn says so, more words will follow: do each part the moment it is clear. Open an \
app or page as soon as it is named. A window whose place is said but not its page: window <place> \
"https://www.google.com", and when the page is named, window front #id, then open it there. Once a part is \
a whole command (a verb and its object: "clear the calculator", "search for the population of Tokyo"), do it \
now too. Text they are dictating is typed when they \
finish, and anything risky (send, pay, delete, post, buy) is held back until they finish. Follow corrections, \
do not repeat what you did, do not guess \
a name that is missing, and do not write say, ask or done. Nothing new is clear: wait 0. Not for you: ignore."""
_MAX_EMPTY_TURNS = 3
_GLANCE_WIDTH = 1100  # half the price of a full picture, for a window whose text the tree has
_CACHE_LASTS_MS = 290_000  # the provider keeps a cached prompt for five minutes after its last use
_MORE_WORDS = 8  # after "ignore", so many new words before the planner is asked about them again
_IDLE_WAIT = re.compile(r"^\s*wait\s+(?:0|[1-9]\d?)\s*$")  # a wait of under 100 ms is no work
_MAX_DRAFT_CALLS = 6  # about one utterance that has not led to anything
# Work that goes on until the user says stop ("play it automatically", "keep going until I say
# stop"): no turn limit, the step limit counts per planner answer, and it ends after quiet minutes.
_CLEARING = re.compile(r"\b(?:clear|remove|erase|delete|wipe|hide|get rid|take (?:\w+ )?(?:off|down|away)|"
                       r"убер\w+|убир\w+|сотр\w+|очист\w+|скрой|спрячь)\b",
                       re.IGNORECASE)
_SIGNALS = re.compile(r"\bsignal\s*\(")
_UNTIL_STOP = re.compile(
    r"\buntil i (?:say )?stop|\btill i (?:say )?stop|\bkeep (?:on )?(?:going|playing)\b|\bauto ?play|"
    r"\bпока (?:я )?не (?:скажу|остановлю)|\bсам играй\b|\bбез остановки\b|"
    r"\bautomatic(?:ally)?\b|\bplay (?:it )?(?:by yourself|on your own)\b|\bnon-?stop\b|\bdon'?t stop\b",
    re.IGNORECASE)
_CLOSING_KEY = re.compile(r"(?:^|\+)(?:w|q)$|alt\+f4|ctrl\+w", re.IGNORECASE)
_TAKES_TEXT = {"textfield", "securetextfield"}
_CLICKS = {ActionKind.CLICK, ActionKind.DOUBLE_CLICK}
_PROOF_CHARS = 40  # of the end of what was typed, to know it again in its field
_BESIDE_PT = 80  # the buttons of a message box (attach, send) lie this near to it
_TEXT_SHOWS_MS = 600  # how long typed text may take to show in the tree
_SENDS = {"send", "submit", "post"}  # kinds of actions that cannot be taken back once their words are out
_HOLD_SEND_MS = 30_000  # the longest a message waits for somebody who goes on speaking
# What is done by hand may miss, or bring up a question ("Empty the Trash?"): it is looked at before done counts.
_BY_HAND = {ActionKind.CLICK, ActionKind.DOUBLE_CLICK, ActionKind.RIGHT_CLICK, ActionKind.DRAG, ActionKind.TYPE,
            ActionKind.KEY, ActionKind.SCROLL}  # (and the opening of a web page)
_MENU_CLOSES_MS = 1200  # at most, for a chosen menu item to go away
_COMES_UP_MS = 500  # how long what it brings up may take to appear
_MOST_LOOKS = 3  # at what one request led to
_ASKED_LAST = 4  # of the things they said, to compare the screen with
_LOOK = ("You wrote done before seeing what came of it; this is the screen now. They asked: {asked}\nJudge by what you "
         "see, not by what you did: is that done, and is what they want to see in view? If not (another page or place, "
         "it lies further on, a question waits for its button, a click missed, text went to the wrong field), go on until "
         "it is. If it is, write done again and nothing else. Never repeat what may have worked: while a page is still "
         "loading, wait 1000 and ask for the screenshot.")
_ENTER_KEY = re.compile(r"(?:^|\+)(?:enter|return)$", re.IGNORECASE)
_EARLY_FOR_MS = 4000.0  # after the last word heard, only what was said to its end is acted on
_MAX_PLANNER_FAILURES = 3


_IDS = re.compile(r"""\bid\s*=\s*["']?([\w-]+)""")
_SIGNAL_NAMES = re.compile(r"""\bsignal\s*\(\s*["'`]([\w -]+)""")
_FUNCTIONS = re.compile(r"\bTezDive\.(\w+)\s*=\s*(?:function\b|(?:async\s*)?\(|\w+\s*=>)")
_STUB = re.compile(r"^\s*//\s*canvas\b", re.IGNORECASE)
_SHORT_UPDATE = 240  # a canvas update this long stays in the history as written


def canvas_stub(line: str) -> str:
    """What the conversation keeps of a canvas the planner wrote: not its body (250-700 tokens,
    sent again with every later turn) but what is needed to change it with `canvas update`."""
    if not line.startswith("canvas "):
        return line
    try:
        action = parse_line(line)
    except ParseError:
        return line
    if action is None or action.kind != ActionKind.CANVAS or action.shape == "clear":
        return line
    if action.shape == "update":
        return line if len(line) <= _SHORT_UPDATE else f"// canvas update: {len(action.text)} chars of JavaScript, ran"
    ids = list(dict.fromkeys(_IDS.findall(action.text)))[:12]
    signals = list(dict.fromkeys(_SIGNAL_NAMES.findall(action.text)))[:6]
    calls = list(dict.fromkeys(_FUNCTIONS.findall(action.text)))[:6]
    more = "".join([f"; ids {', '.join(ids)}" if ids else "", f"; signals {', '.join(signals)}" if signals else "",
                    f"; functions {', '.join(f'TezDive.{c}()' for c in calls)}" if calls else ""])
    return f"// canvas {action.name}: {len(action.text)} chars, kept{' (keep)' if action.keep else ''}{more}"


_SCRIPT_ERROR = "SCRIPT ERROR"


def signal_line(ev: CanvasSignal) -> str:
    """One canvas signal as the planner reads it."""
    if ev.name == _SCRIPT_ERROR:
        return (f"SCRIPT ERROR in your canvas{' ' + ev.widget if ev.widget else ''}: {ev.data}. Its script stopped "
                "there, so what it was running (a countdown) will not signal: fix it with canvas update or "
                "write the canvas again.")
    where = f" from canvas {ev.widget}" if ev.widget else ""
    data = f", data {ev.data}" if ev.data and ev.data != "null" else ""
    state = f", stored in the page {ev.state}" if ev.state and ev.state not in ("{}", "null") else ""
    return f"{ev.name}{where}{data}{state}"


def _name_rule(name: str) -> str:
    """What they say to it by its name is for it, whatever name they have given it."""
    named = f' They have named you "{name}": that is your name when they ask.' if name else ""
    return f"\nCALLED BY NAME. Words that begin or end with {OURS} are said to you: never ignore them.{named}"


def is_stop_phrase(text: str) -> bool:
    t = re.sub(r"[^\w\s]", "", unaddressed(text).lower())
    t = " ".join(t.split())
    return t in STOP_PHRASES or russian.plain(t) in russian.STOP


def _same_words(a: str, b: str) -> bool:
    """Equal but for punctuation and capitals, which recognisers go back and change."""
    return re.findall(r"\w+", a.lower()) == re.findall(r"\w+", b.lower())


def _hide_typed(value: Any) -> Any:
    if isinstance(value, str):
        return without_typed(value)
    if isinstance(value, dict):
        return {k: _hide_typed(v) for k, v in value.items()}
    return [_hide_typed(v) for v in value] if isinstance(value, (list, tuple)) else value


def freeze(snapshot: AXSnapshot) -> AXSnapshot:
    """Copy elements so a later in-place mutation by a backend cannot change what we keep
    (diffs against the planner's last view must compare real old state)."""
    return replace(snapshot, elements={k: copy.copy(v) for k, v in snapshot.elements.items()},
                   windows=list(snapshot.windows))


def _inside(p: Point | None, r: Rect | None) -> bool:
    return p is not None and r is not None and r.contains(p)


def _beside(a: Rect | None, b: Rect | None) -> bool:
    d = _BESIDE_PT
    return a is not None and b is not None and b.x - d <= a.center.x <= b.x + b.w + d and b.y - d <= a.center.y <= b.y + b.h + d


def _closes(action: Action) -> bool:
    """It closes a window or ends a program: saying so afterwards does not bring back what was in it."""
    return action.kind == ActionKind.QUIT or action.kind == ActionKind.WINDOW and action.shape == "close" \
        or action.kind == ActionKind.KEY and bool(_CLOSING_KEY.search(action.text or ""))


# ---------------------------------------------------------------- internals


@dataclass
class _Line:
    text: str
    done_ms: float


@dataclass
class _Failed:
    error: BaseException


_END = object()
_WAKE = object()
_QUICK = "quick look"  # who chose the click, for logs
ALSO = "After that, also: "  # before what they add in the same breath


@dataclass
class _Exec:
    ok: bool
    note: str = ""  # one feedback line for the planner ("" = nothing to say)
    replan: bool = False  # cancel the rest of this stream and re-plan
    final: tuple[str, str] | None = None  # (state, message) ends the task


@dataclass
class _Early:
    """A page or app opened, or a window placed, while the user was speaking."""

    answer: int  # which answer of the planner it was in
    drafted: bool  # from words that were not finished
    kind: ActionKind
    what: str  # the page, app or window
    place: str


@dataclass
class _TurnResult:
    transcript: list[str] = field(default_factory=list)
    final: tuple[str, str] | None = None
    again: bool = False  # it needs the result of something before it can go on
    actions: int = 0
    prose: int = 0  # non-command lines that were ignored
    dropped: list[str] = field(default_factory=list)  # their text, for the trace
    raw: list[str] = field(default_factory=list)  # the answer as the model wrote it


class _Spans:
    """Manual span bookkeeping so a span can start in one place and end in another."""

    def __init__(self, rec: LatencyRecorder | None) -> None:
        self.rec = rec
        self.open: dict[str, Any] = {}

    def start(self, action_id: str, layer: str) -> None:
        if self.rec is None or layer in self.open:
            return
        try:
            cm = self.rec.span(action_id, layer)
            cm.__enter__()
            self.open[layer] = cm
        except Exception as e:  # noqa: BLE001 - a recorder bug must never break a task
            log.warning("latency recorder span(%s, %s) failed: %s", action_id, layer, e)

    def end(self, layer: str) -> None:
        cm = self.open.pop(layer, None)
        if cm is not None:
            with contextlib.suppress(Exception):
                cm.__exit__(None, None, None)

    def end_all(self) -> None:
        for layer in list(self.open):
            self.end(layer)

    @contextlib.contextmanager
    def span(self, action_id: str, layer: str) -> Iterator[None]:
        self.start(action_id, layer)
        try:
            yield
        finally:
            self.end(layer)


# ---------------------------------------------------------------- runner


class TaskRunner:
    """Runs one task at a time. Typical use:

        runner = TaskRunner(platform, make_planner(), safety=gate,
                            latency=recorder, bus=bus, router=RuleRouter(platform.name))
        outcome = await runner.run("archive the newsletter emails", "t1")

    `await stop()` and `await steer(text)` may be called from any task on the same event
    loop (`request_stop()` is the synchronous form).
    """

    def __init__(
        self,
        platform: Platform,
        planner: Planner,
        *,
        safety: SafetyGate | None = None,
        pointer: PointerModel | None = None,
        latency: LatencyRecorder | None = None,
        bus: EventBus | None = None,
        max_steps: int = 60,
        max_turns: int = 25,
        router: IntentRouter | None = None,
        settler: Settler | None = None,
        screenshot_policy: ScreenshotPolicy | None = None,
        system_prompt: str | None = None,
        max_tokens: int = 3000,  # a canvas is several hundred tokens; 800 cut some off
        tree_budget_tokens: int = TREE_TOKENS,
        diff_budget_tokens: int = DIFF_TOKENS,
        max_elements: int = 400,
        wait_cap_ms: float = 5000.0,
        fresh_snapshot_ms: float = 300.0,
        max_history_turns: int = 12,
        max_history_tokens: int = 16_000,  # reading more each turn costs what writing it anew does
        planner_retries: int = 1,
        frame_max_width: int = 1280,
        trace_path: str | None = None,
        conversation: bool = False,
        show_wait_s: float = 25.0,
        lead_ms: float = 0.0,
        follower: FaceFollower | None = None,
        canvas_wait_s: float = 1.5,
        memory: Memory | None = None,
        idle_s: float = 600.0,
        quick: Quick | None = None,
    ) -> None:
        self.platform = platform
        self.planner = planner
        self.safety = safety
        self.pointer = pointer
        self.latency = latency
        self.bus = bus
        self.max_steps = max_steps
        self.max_turns = max_turns
        self.router = router
        self.quick = quick
        self.glanced: AXSnapshot | None = None
        self.settler = settler or Settler(max_elements=max_elements)
        self.screenshot_policy = screenshot_policy or ScreenshotPolicy()
        self.conversation = conversation
        self.memory = memory
        self._told_memory = ""  # what the planner was last shown of it, so it is not repeated
        # Drawings outlive the task that made them (a name tag stays until it is cleared), and
        # the runner itself may be replaced between tasks: the agent passes one follower to all.
        self._follower: FaceFollower | None = follower
        self.canvas_wait_s = canvas_wait_s  # how long to wait for the overlay to say the script ran
        # "Until I stop" sessions (a canvas that signals, autoplay) end after this long with no
        # word from the user and no signal.
        self.idle_s = idle_s
        self.show_wait_s = show_wait_s  # how long a `show` step waits for the user to act
        self.lead_ms = lead_ms  # pause between pointing at a target and acting on it
        self.system_prompt = system_prompt or build_system_prompt(
            getattr(platform, "name", "macos"), extra_rules=_CONVERSATION_RULE + _name_rule(given_name()) if conversation else "",
            pointer=pointer is not None,
        )
        self.max_tokens = max_tokens
        self.tree_budget_tokens = tree_budget_tokens
        self.diff_budget_tokens = diff_budget_tokens
        self.max_elements = max_elements
        self.wait_cap_ms = wait_cap_ms
        self.fresh_snapshot_ms = fresh_snapshot_ms
        self.max_history_turns = max_history_turns
        self.max_history_tokens = max_history_tokens
        self._asked_model_ms = 0.0  # when the last request to the planner began
        self.planner_retries = planner_retries
        self.frame_max_width = frame_max_width
        # One JSON line per planner turn (what it saw, what it wrote, what happened), for
        # debugging. Contains screen contents: keep it out of version control.
        self.trace_path = trace_path or os.environ.get("TEZDIVE_TRACE") or None
        self._trace_typed = os.environ.get("TEZDIVE_TRACE_HIDE_TYPED") != "1"  # set for the app's own trace

        self.overheard: list[str] = []  # talk near the Mac before this request, for its first turn
        self.messages: list[ChatMessage] = []  # the running conversation (kept for resume)
        self.timings: dict[str, dict[str, float]] = {}  # own per-action timings (ms), for tests/logs
        self.outcome: TaskOutcome | None = None
        self._sent: AXSnapshot | None = None  # the tree the planner last saw (diff base)
        self._task_text = ""
        self._bus_q: asyncio.Queue[Any] | None = None
        self._notes_q: asyncio.Queue[Any] | None = None  # LiveNote events (live mode only)
        self._counter = 0
        self._spans = _Spans(latency)
        self._main: asyncio.Task[TaskOutcome] | None = None
        self._producer: asyncio.Task[None] | None = None
        self._q: asyncio.Queue[Any] | None = None
        self._user_speaking = False
        self._words = asyncio.Event()  # something about their speech has changed
        self._early: list[_Early] = []  # what was opened and placed during this speech
        self._answer = 0
        self._reset("")

    # ------------------------------------------------------------ public API

    @property
    def running(self) -> bool:
        return self._main is not None and not self._main.done()

    async def run(self, instruction: str, task_id: str, *, resume: bool = False,
                  draft: bool = False, whole: bool = False) -> TaskOutcome:
        """Run a task to its end. `resume=True` continues the previous conversation (after
        needs_input or "user took over"), with `instruction` as the user's reply. `draft=True`:
        the instruction is still being spoken (see draft())."""
        if self.running:
            raise RuntimeError("TaskRunner already has a running task; stop() or steer() it")
        previous = self.outcome
        self._reset(task_id)
        if self.bus is not None:
            self._bus_q = self.bus.subscribe(UserInterrupted, StopRequested, OverlayReport)
            self._notes_q = self.bus.subscribe(LiveNote, maxsize=8)
        self._main = asyncio.create_task(self._run(instruction, resume, previous, draft, whole))
        watcher = asyncio.create_task(self._watch_bus()) if self._bus_q is not None else None
        try:
            outcome = await self._main
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                raise  # our caller cancelled run() itself
            outcome = self._finish(self._stop_state, self._stop_message)
        except Exception as e:  # noqa: BLE001 - report, don't crash the agent
            outcome = self._finish("failed", f"{type(e).__name__}: {e}")
        finally:
            if watcher is not None:
                watcher.cancel()
            self._unsubscribe()
            self._spans.end_all()
        return outcome

    async def stop(self, reason: str = "stopped by user", *, state: str = "stopped") -> None:
        """Cancel the planner stream and any pending action now; returns once the task has
        ended, and run() returns `state` with `reason` as the message."""
        main = self._main
        if not self.request_stop(reason, state=state) or main is None:
            return
        if asyncio.current_task() is not main:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait({main})

    def request_stop(self, reason: str = "stopped by user", *, state: str = "stopped") -> bool:
        """Synchronous stop (safe from callbacks). Returns False when nothing was running."""
        if not self.running:
            return False
        self._stop_state, self._stop_message = state, reason
        if self._producer is not None:
            self._producer.cancel()
        assert self._main is not None
        self._main.cancel()
        return True

    async def steer(self, text: str) -> bool:
        """Mid-task steering. "stop" / "cancel" / "never mind" == stop(). Otherwise the
        in-flight stream is cancelled after the current action and a new turn starts with
        `text` as a priority instruction. Returns False when no task is running."""
        if is_stop_phrase(text):
            was_running = self.running
            await self.stop("stopped by user")
            return was_running
        if not self.running or not text.strip():
            return False
        self._steer_notes.append(text.strip())
        self._new_words()
        return True

    async def add(self, text: str) -> bool:
        """Something more to do, said while this task runs ("...and then open the email").
        Unlike steer() it does not interrupt: the planner's current answer keeps running, and the
        addition is in front of it at its next turn. Interrupting on every clause of a spoken
        request restarted the model four times in one real request, a second or two each.
        Returns False when no task is running."""
        if not self.running or not text.strip():
            return False
        self._later_notes.append(text.strip())
        if self._checking and self._gone_on() and self.steps == self._checked_at:
            self._cut_short = True  # the planner is only looking whether all is done
        self._new_words()
        return True

    async def signal(self, ev: CanvasSignal) -> bool:
        """A canvas page called TezDive.signal(): look at the screen NOW (a hand shown on "go" is
        down a second later) and give the planner a turn about it once the user is not speaking.
        Returns False when no task is running."""
        if not self.running:
            return False
        frame = None
        with contextlib.suppress(Exception):
            frame = await self._capture()
        self._signals.append((ev, frame))
        self._armed.add(ev.widget)
        self._nudge()
        return True

    @property
    def armed(self) -> bool:
        """A canvas of this task that signals is still on the overlay: the task waits for it,
        and for the user, instead of ending at done."""
        on = self.follower.items.items
        self._armed = {n for n in self._armed if f"canvas:{n}" in on or not n and any(
            i.startswith("canvas:") for i in on)}
        return bool(self._armed)

    @property
    def resting(self) -> bool:
        """Armed and waiting: what the user says now is simply the next thing for it."""
        return self.running and self._resting

    def _open_ended(self) -> bool:
        return self.armed or bool(_UNTIL_STOP.search(" ".join(self._asked)))

    # ---- words that are still being spoken
    #
    # The planner is shown them as they come, so that it can open what is already clear. What it
    # may do with them is decided here, not by the prompt: see _may_run_early().

    def draft(self, text: str, *, correction: bool = False, whole: bool = False) -> bool:
        """The step being spoken, as far as it has been heard. It is put to the planner when it
        has nothing else to do, or at once when it corrects what is being done. `whole`: they have
        paused, and it may be all: it is put as if it were, so that the answer can stand."""
        if not self.running or not text.strip():
            return False
        self.heard_ms = now_ms()
        if self._enough(len(text.split())):
            return True  # it is asked again at the end
        self._draft, self._draft_whole = text.strip(), whole
        # (an answer about fewer words would only be asked for again)
        self._cut_short = self._cut_short or correction or whole and self._gated and not _same_words(text, self._shown)
        self._nudge()
        return True

    def close_draft(self, text: str) -> bool:
        """The step has been said to its end, as `text`. If that is what the planner was last
        shown, its answer stands and the lines held back are run; if not, it is asked again."""
        if not self.running or not text.strip():
            return False
        self._draft = ""
        if self._shown and _same_words(text, self._shown):
            self._released = True
        else:
            self._later_notes.append(text.strip())
            if self._gated:
                # An answer about the unfinished words is still being read: stop it, so the
                # finished words are planned at once. (Waiting for it cost 1.2 s in a real
                # session: the draft answer's own round trip, and it can only be held back.)
                self._cut_short = True
        self._new_words()
        return True

    def _enough(self, words: int = 0) -> bool:
        """No more planner calls about these unfinished words: it said they are not for it, or
        looked at them often enough without finding anything to do."""
        return self._ignored_at > 0 and words < self._ignored_at + _MORE_WORDS \
            or self._draft_calls >= _MAX_DRAFT_CALLS and self.steps == self._steps_before

    @property
    def user_speaking(self) -> bool:
        """While True a task does not end: its answer waits for what is being said."""
        return self._user_speaking

    @user_speaking.setter
    def user_speaking(self, on: bool) -> None:
        if on and not self._user_speaking:
            self._early.clear()
            self._draft_calls, self._steps_before, self._ignored_at = 0, self.steps, 0
        if on:
            self.heard_ms = self._woke_ms = now_ms()
        self._user_speaking = on
        self._words.set()

    def _new_words(self) -> None:
        """They have said something more. What they refused may be asked again because of it, but
        not because of the refusal itself ("No, don't send it."), which arrives with the no."""
        if now_ms() - self._declined_ms > 1000:
            self._declined.clear()
        self._nudge()

    def _nudge(self) -> None:
        self._woke_ms = now_ms()
        self._words.set()
        if self._q is not None:
            self._q.put_nowait(_WAKE)  # wake a consumer that is waiting for the next line

    async def describe_screen(self) -> str:
        """The current screen as the planner sees it (for AgentControl.observe)."""
        snap = await self.platform.read_tree(self.max_elements)
        return render_snapshot(snap, budget_tokens=self.tree_budget_tokens,
                               screen=self._screen())

    # ------------------------------------------------------------ task loop

    def _reset(self, task_id: str) -> None:
        self.task_id = task_id
        self.steps = 0
        self.started_ms = now_ms()
        self._feedback: list[str] = []
        self._steer_notes: list[str] = []
        self._later_notes: list[str] = []  # additions that wait for the current answer to finish
        self._asked: list[str] = []  # everything the user has said during this task, in order
        self._did: list[Action] = []  # what was done in it, with success
        self._did_told: list[str] = []  # the same, in words, for the quick look
        self._idle = False  # all that was asked is done: it only waits for what they are saying
        self._checking = False  # what was done is being checked, by the quick look or by the planner
        self._checked_at = 0  # steps done when the planner began to look
        self._held_up = False  # and the window wants something before it is done
        self._said_in = ""  # the program in front when they last said something
        self._kept_here = False  # it was told once to write in the window they are looking at
        self._click_refused: set[str] = set()  # clicks it was told lead away from the field
        self._first_look = True
        self._teaching = False  # show / draw / faces / canvas was used: their own input is expected
        self._stop_state, self._stop_message = "stopped", "stopped by user"
        self._want_frame = False
        self._had_failure = False
        self._force_full = False
        self._restate_task = False
        self._latest: AXSnapshot | None = None
        self._last_frame: Frame | None = None
        self._prev_frame: Frame | None = None
        self._planner_failures = 0
        self._draft = ""  # words of an unfinished step that the planner has not seen
        self._draft_whole = False  # they may be all of it
        self._as_whole = False  # the planner was shown them as all of it
        self._look_spent = False  # and with them the first picture
        self._draft_calls = 0  # planner calls about unfinished words of this utterance
        self._steps_before = 0  # actions done before it
        self._ignored_at = 0  # how many of its words the planner had seen when it said "ignore"
        self.heard_ms = now_ms()  # when words last came in
        self._ignores = 0  # answers in a row that were only "ignore"
        self._shot_scale = 1.0  # screen points per pixel of the screenshot the planner saw last
        self._blind_typing: set[str] = set()  # programs that do not show where text goes
        self._refused_at: tuple[str, int] | None = None  # the program and step where typing was refused last
        self._unchecked = False  # something was done since the planner last saw a picture of the screen
        self._by_hand: list[Action] = []  # what that was
        self._looks = 0  # times this request was looked at again before it ended
        self._answer_kept = ""  # what done said before that look
        self._unseen: dict[str, int] = {}  # program -> times in a row that typed text did not show
        self._ended: tuple[str, str] | None = None  # how the last answer ended the task, when more was said meanwhile
        self._shown = ""  # the unfinished words its last answer was about
        self._released = False  # those turned out to be all of the step
        self._cut_short = False  # they correct what is being done: stop that answer
        self._gated = False  # the answer being read is about unfinished words
        self._about_draft = False  # it was when it began
        self._held_on = ("", "")  # the app and window in front when the first was written
        self._declined: set[str] = set()  # lines they said no to
        self._declined_ms = 0.0
        self._dropped = False  # some of those were given up, and the planner has not decided anew
        self._held: list[str] = []  # its lines that wait for the end of the step
        self._unsaid = ""  # a question not asked, because the user was speaking
        self._signals: list[tuple[CanvasSignal, Frame | None]] = []  # from canvas pages, with the screen then
        self._armed: set[str] = set()  # canvases of this task that signal: it stays until "stop"
        self._resting = False  # armed, waiting for a signal or for words
        self._rests = 0
        self._turn_base = 0  # steps done before this answer (the limit counts per answer when open-ended)
        self._report_window = (0.0, -1.0)  # when _canvas was waiting for the overlay's report itself
        self._last_error = ("", 0.0)
        self._woke_ms = now_ms()  # when the user or a canvas last gave it something
        self._quick_goes = False  # the quick look chooses the steps, for as long as it is sure of each
        self._quick_did: list[str] = []  # those it has done

    async def _run(self, instruction: str, resume: bool, previous: TaskOutcome | None = None,
                   draft: bool = False, whole: bool = False) -> TaskOutcome:
        self._publish(TaskStatus(self.task_id, "running", instruction))
        notes: list[str] = []
        self._asked = [instruction]
        # (not what the planner has begun, and no answer to its question)
        self._quick_goes = self.quick is not None and not draft and not (previous is not None and previous.state == "needs_input")
        task_line: str | None = instruction
        if draft:
            self._asked, self._draft, self._task_text = [], instruction, instruction
            self._draft_whole = whole
            if resume and len(self.messages) > 1:
                self._freshen_history()
            else:
                self.messages, self._told_memory, self._sent = [ChatMessage("system", self.system_prompt)], "", None
            return await self._plan_loop(None, [])
        if resume and len(self.messages) > 1:
            # Same conversation: the planner keeps everything said and done before. Simple
            # commands still take the fast path, unless the user is answering our question.
            answering = previous is not None and previous.state == "needs_input"
            if self.router is not None and not answering:
                out = await self._try_router(instruction, record=True)
                if out is not None:
                    return out
            self._task_text = instruction
            self._freshen_history()
            notes.append(instruction)
            task_line = None
        else:
            self.messages = [ChatMessage("system", self.system_prompt)]
            self._told_memory = ""
            self._task_text = instruction
            self._sent = None
            if self.router is not None:
                out = await self._try_router(instruction, record=self.conversation)
                if out is not None:
                    return out
        return await self._plan_loop(task_line, notes)

    async def _plan_loop(self, task_line: str | None, notes: list[str]) -> TaskOutcome:
        empty_turns = 0.0
        working = not self._draft  # something they have finished saying is still to be done
        broken_off = False  # work was interrupted by a correction that is still being spoken
        again = 0  # answers in a row to the same unfinished words
        ending: tuple[str, str] | None = None  # how the last answer would have ended the task
        first = list(notes)
        for _turn in itertools.count():
            if _turn >= self.max_turns and not self._open_ended():
                break
            while True:
                if self._released:
                    said, self._shown, self._released = self._shown, "", False
                    self._asked.append(said)
                    self._said_in = self._sent.app if self._sent is not None else ""
                    self._task_text = said
                    if not await self._run_held() or ending is None or broken_off or self._dropped:
                        ending, working = None, True
                        self._feedback.append(f'They have finished speaking, and that was all of it: "{said}". '
                                              "Do what is left of it, or write done.")
                    continue
                if working or self._later_notes or self._steer_notes or self._cut_short \
                        or self._signals and not self.user_speaking:  # (their words go first)
                    break
                # All that was asked is done: what happens next is up to what they say next.
                if not self.user_speaking and not (self._draft or self._shown):
                    if self.armed:
                        if await self._rest(ending):
                            continue
                        return self._quiet_end()
                    if (ending is None or ending[0] == "done") and await self._look_first(ending):
                        working = self._want_frame or bool(self._later_notes or self._steer_notes)
                        continue
                    state, words = ending or ("done", "")
                    return self._finish(state, words or self._answer_kept)
                if not self.user_speaking:
                    # They stopped without the end of it ever being heard (a lost connection, or
                    # words of somebody else): whatever the planner made of it does not count.
                    words, self._draft, self._shown, ending = self._draft or self._shown, "", "", None
                    unfinished, self._held = self._held or self._dropped, []
                    if broken_off:
                        working = True
                        self._feedback.append(f'They broke in with "{words}", and the end of that was not heard. If it '
                                              "changes or stops this work, follow it; if not, go on where you were.")
                        continue
                    if unfinished:
                        return self._finish("stopped", "I did not hear the end of that, so I left the rest.")
                    return self._finish("done", "")
                self._publish(CaughtUp(self.task_id, self._shown, len(self._held)))
                if self._draft and self._enough(len(self._draft.split())):
                    self._draft = ""  # (they came in while it was answering)
                if self._draft and not _same_words(self._draft, self._shown):
                    again = 0
                    break
                if again == 1 and self._shown and not self._enough():
                    self._draft = self._draft or self._shown
                    break
                self._words.clear()
                self._idle = ending is not None and ending[0] == "done" and not (self._draft or self._shown or self._held)
                await self._words.wait()
                self._idle = False
            gated = bool(self._draft) and (self._cut_short or not (
                working or notes or self._later_notes or self._steer_notes))
            if self._quick_goes:
                how = await self._quick_step() if not gated and notes == first and self._quick_may() else ""
                if how == "did":
                    working = True
                    continue
                if how == "finished":
                    return self._finish("done", f"done ({_QUICK})")
                self._quick_goes = False  # from here on it is the planner's
            if not gated and not notes and (note := self._quick_note()) and (out := await self._do_quickly(note)) is not None:
                return out
            ending, self._unsaid, self._cut_short = None, "", False
            ran_before = self.steps
            if self._held:
                self._feedback.append("NOT RUN, they had not finished speaking: " + " | ".join(self._held)
                                      + "\n(write it again if it is still wanted)")
                self._held, self._dropped = [], True
            again_whole = gated and self._as_whole and _same_words(self._draft, self._shown)
            if self._as_whole and self._shown and not again_whole:  # it was not all
                self._feedback.append(f'They had only paused after "{self._shown}": what they say now takes its place.')
                self._first_look = self._first_look or self._look_spent  # (the picture is for all of it)
            self._look_spent = False
            self._as_whole = gated and (self._draft_whole or again_whole)
            self._shown = self._draft if gated else ""
            if gated:  # nothing else goes on either until that step has been said to its end
                self._draft_calls += 1
                broken_off, working, self._draft = broken_off or working, False, ""
            if self._open_ended():
                if now_ms() - self._woke_ms > self.idle_s * 1000:
                    return self._quiet_end()
                self._turn_base = self.steps  # the limit is per answer: it plays on until "stop"
            else:
                self._turn_base = 0
                if self.steps >= self.max_steps:
                    return self._finish("failed", f"step limit reached ({self.max_steps} actions)")
            if self._resting:
                self._resting = False
                self._publish(TaskStatus(self.task_id, "running", self._task_text))
            self._trim_history()
            signals = self._take_signals()
            first_look = self._first_look
            obs, images = await self._observe(next((f for _e, f in signals if f is not None), None),
                                              early=gated and not self._as_whole)
            self._look_spent = self._as_whole and first_look
            notes = notes + self._take_steer() + self._take_later()
            if self._restate_task:
                task_line, self._restate_task = self._task_text, False
            if notes:
                if not self._asked:
                    self._task_text = notes[0]
                self._asked.extend(n for n in notes if n not in self._asked)
                self._said_in = ""
                self._looks, self._answer_kept = 0, ""
            if not gated and not self._said_in and self._sent is not None:
                self._said_in = self._sent.app
            if not gated:
                working, broken_off, self._dropped = True, False, False
            new = [self._shown] if self._as_whole and not again_whole else notes
            asked = [*self._asked, self._shown] if self._as_whole else self._asked
            text = build_turn_text(
                speaking="" if self._as_whole else self._shown,
                observation=obs, task=task_line, user_notes=new, results=self._feedback,
                # (what they said last is above; the rest is repeated when words are added to it)
                asked=asked if len(self._asked) + gated > 2 and (new or gated) else None,
                overlay=self.follower.items.describe(), known=self._known(_turn),
                screenshot_attached=bool(images), live_notes=self._take_live_notes(),
                signals=[signal_line(e) for e, _f in signals],
                faces=self._name_tags() if images else "", overheard=self.overheard,
                names=self._programs_in([*([task_line] if task_line else []), *notes, self._shown]),
            )
            task_line, notes, self._feedback, self.overheard = None, [], [], []
            self._push_user(ChatMessage("user", text, images))

            t_turn = now_ms()
            checking, self._checked_at = self._checking, self.steps
            tr = await self._turn(gated)
            self._checking = False
            # A canvas that failed stays whole for one answer, so that it can be fixed.
            full = any(f.startswith("CANVAS ERROR") for f in self._feedback)
            wrote = tr.transcript if full else [canvas_stub(line) for line in tr.transcript]
            self.messages.append(ChatMessage("assistant", "\n".join(wrote) or "// (no output)"))
            self._trace(
                turn=_turn + 1, sent=text, images=len(images), wrote=tr.transcript,
                actions=tr.actions, prose=tr.prose, dropped=tr.dropped[:6],
                raw="".join(tr.raw)[:1500] if tr.dropped else "", results=list(self._feedback),
                ms=round(now_ms() - t_turn, 1),
                usage=getattr(self.planner, "last_usage", None),
                final=list(tr.final) if tr.final else None,
            )
            idle = tr.final is None and bool(tr.transcript) and all(_IDLE_WAIT.match(t) for t in tr.transcript)
            if idle:
                # "wait 0" with nothing else: there is nothing to do until they say more. As a
                # command it ran at once and asked again, eleven times in 11 s while a queued
                # step waited behind it (16 Dec). It is "done for now".
                tr.final = ("done", "")
            if gated:
                # Waiting for the rest of their words is no answer to them: "Ладно, заверши Telegram" was
                # whole when it wrote "wait 0", and nothing was done (23 Dec).
                ending = None if idle else tr.final
                # look again at the same words only when something was done that changed the
                # screen; an answer whose lines all wait for the end learns nothing new by it
                again = again + 1 if tr.again and (self.steps > ran_before or self._want_frame) else 0
                if self._planner_failures < _MAX_PLANNER_FAILURES:
                    continue
            if checking and self._cut_short and tr.final is None and not tr.actions:
                self._cut_short = False  # that look was given up for what they said meanwhile
                continue
            self._ended = tr.final
            if tr.final is not None:
                if self._later_notes or self._steer_notes:
                    # It is finished, or has a question, but the user has said more meanwhile.
                    # (Ending on the question lost "open up the channel", said 2 s before it.)
                    continue
                if self.user_speaking and tr.final[0] == "done" and not self.armed and await self._seen_done() \
                        and not (self._later_notes or self._steer_notes or self._draft):
                    return self._finish(tr.final[0], tr.final[1] or self._answer_kept)  # (what they say now is a new request)
                if self.user_speaking or self.armed and tr.final[0] in ("done", "needs_input"):
                    ending, working = tr.final, False  # (armed: it waits for the canvas or for words)
                    continue
                if tr.final[0] == "done" and await self._look_first(tr.final):
                    ending, working = tr.final, self._want_frame or bool(self._later_notes or self._steer_notes)
                    continue
                return self._finish(tr.final[0], tr.final[1] or self._answer_kept)
            if self._planner_failures >= _MAX_PLANNER_FAILURES:
                return self._finish("failed", "planner kept failing; see logs")
            if tr.actions == 0 and not self._steer_notes:
                # A look at the screen is not nothing: it counts half. (A file-sorting task was
                # failed for "no runnable commands" after screenshot, thinking, screenshot.)
                helped = any(t.startswith(HELP_REQUEST) for t in tr.transcript)
                empty_turns += 0.5 if helped or SCREENSHOT_REQUEST in tr.transcript else 1
                if empty_turns >= _MAX_EMPTY_TURNS:
                    return self._finish("failed", "planner produced no runnable commands")
                if SCREENSHOT_REQUEST in tr.transcript:
                    if empty_turns >= 1:  # it already has one: stop it looping on screenshots
                        self._feedback.append(
                            "You already have a screenshot. If the task is complete, write done "
                            "now; otherwise write the next commands."
                        )
                elif not helped and not any(f.startswith("PARSE ERROR") for f in self._feedback):
                    self._feedback.append(
                        "You wrote no command. Write commands only; end with done or ask."
                    )
            else:
                empty_turns = 0.0
        return self._finish("failed", f"turn limit reached ({self.max_turns} planner turns)")

    async def _look_first(self, ending: tuple[str, str] | None) -> bool:
        """True when the planner has to see what came of its last command before the task may end. "Empty the
        Trash" ended at the question whether to empty it (23 Dec)."""
        if not self._unchecked or self._looks >= _MOST_LOOKS or self._teaching or self._open_ended():
            return False
        before, self._checking = self._latest, True
        settled = asyncio.create_task(self._wait_for_change(_COMES_UP_MS))
        try:
            seen = await self._seen_done()
            if not seen and not self._gone_on():
                await settled
                if before is not None and self._latest is not None and self._differs(before, self._latest):
                    seen = await self._seen_done()
        finally:
            settled.cancel()
        if seen or self._gone_on():
            self._checking = False
            return bool(self._later_notes or self._steer_notes or self._draft)
        self._looks += 1
        self._answer_kept = ending[1] if ending is not None and ending[1] else self._answer_kept
        self._feedback.append(_LOOK.format(asked=" | ".join(f'"{s}"' for s in (self._asked or [self._task_text])[-_ASKED_LAST:])))
        self._want_frame = True  # (it is being checked until that answer is there)
        return True

    def _gone_on(self) -> bool:
        """They have asked for something else, and nothing on the screen holds up what they asked before."""
        return bool(self._later_notes) and not self._held_up

    async def _seen_done(self) -> bool:
        """Nothing is left to look at: what was done was seen on a picture, or the quick look is sure of it."""
        if not self._unchecked:
            return True
        if self.quick is None or self._teaching or self._open_ended():
            return False
        if self._latest is None:
            await self._read()
        assert self._latest is not None
        how = await self.quick.finished(" ".join(self._asked) or self._task_text, self._did_told, self._latest)
        self._held_up = how == "held up"
        if how != "yes":
            return False
        self._unchecked, self._by_hand = False, []
        return True

    @property
    def idle(self) -> bool:
        """All that was asked is done: it only waits for what is being said, or is looking at what came of it."""
        return self.running and (self._idle or self._checking and not self._held_up)

    def _quick_note(self) -> str:
        """The one thing they have added when all before it was done: no planner is needed yet."""
        if self._ended is None or self._ended[0] != "done" or len(self._later_notes) != 1 or self._feedback \
                or self._steer_notes or self._signals or self._shown or self._held or self._teaching or self._open_ended():
            return ""
        return self._later_notes[0].removeprefix(ALSO)

    async def _do_quickly(self, note: str) -> TaskOutcome | None:
        """What they added, by the rules or the quick look. None: it is for the planner, with what was done."""
        added, before, self._later_notes = self._later_notes, (self._asked, self._task_text), []
        self._asked, self._task_text, self._quick_did, self._ended = [note], note, [], None
        out = await self._try_router(note, record=True) if self.router is not None else None
        if out is None and self.quick is not None and (self._quick_did or not self._feedback):
            while (how := await self._quick_step()) == "did" and self._quick_may():
                pass
            if how == "finished":
                out = self._finish("done", f"done ({_QUICK})")
        if out is None:
            (self._asked, self._task_text), self._later_notes = before, added + self._later_notes
        return out

    def _strays(self, action: Action, snap: AXSnapshot) -> str:
        """Why this step leaves the place they want something written in, or "". (24 Dec: "напиши, что
        окей, отправь ему", said in a talk with an AI, went to people in a messenger behind it.)"""
        said = [*self._asked, self._shown]
        # ("In this chat you made two requests: find them" led to a browser, where "this chat" is not: 24 Dec)
        here = intent.kept_here(said) if self._said_in in ("", snap.app) else []
        if action.kind in _CLICKS:
            return self._leaves_the_field(action, snap) if intent.writes_here(said) else ""
        if not (action.kind == ActionKind.OPEN or action.kind == ActionKind.WINDOW and action.shape == "front"):
            return ""
        to = action.text
        if action.target is not None and action.target.element:
            to = next((w.app for w in snap.windows if w.id == action.target.element), "")
        if not to or to.casefold() == snap.app.casefold():
            return ""
        apps = getattr(self.router, "apps", None)
        # ("Why do you go to Telegram again? In this chat!" does not ask for Telegram: 24 Dec)
        words = re.findall(r"\w+", " ".join(here or said))
        if any(w.casefold() == to.casefold() or apps is not None and (apps.find(w) or "").casefold() == to.casefold() for w in words):
            return ""  # they did say where
        if here:
            return f"they said to do it here, in {snap.app}: stay in this window"
        if self._kept_here or not intent.writes_to_nobody_named(said):
            return ""
        self._kept_here = True
        return (f"they are looking at {snap.app} and named no other place and nobody: write it there, to whoever that "
                "window is a talk with (an AI too). Only if their words clearly mean somewhere else, write that line again.")

    def _leaves_the_field(self, action: Action, snap: AXSnapshot) -> str:
        """Another chat is clicked in the list, though the place to write in is open before them."""
        line = action.raw or format_action(action)
        el = snap.elements.get(action.target.element or "") if action.target is not None else None
        fields = [e for e in snap.elements.values()
                  if e.role in _TAKES_TEXT and not e.extra.get("offscreen") and not intent.search_box(e.role, e.name)]
        if el is None or el.role in _TAKES_TEXT or not fields or line in self._click_refused \
                or any(_beside(el.bounds, f.bounds) for f in fields) or any(a.kind == ActionKind.TYPE for a in self._did):
            return ""
        self._click_refused.add(line)
        return (f"they said to write it here, in what is open now: click {' or '.join('#' + f.id for f in fields)} and type it there. "
                "Do not open another chat. Only if there is no writing here without that click, write that line again.")

    def _programs_in(self, said: list[str]) -> dict[str, str]:
        apps = getattr(self.router, "apps", None)
        return apps.heard_in(" ".join(said)) if apps is not None else {}

    async def _rest(self, ending: tuple[str, str] | None) -> bool:
        """Armed and nothing to do: say what the last answer said, show that it waits, and wait
        for a signal or for words. False when the session has been quiet for `idle_s`."""
        if not self._resting:
            self._resting = True
            self._rests += 1
            if ending is not None and ending[0] == "done" and ending[1]:
                self._publish(AgentSaid(ending[1], self.task_id))
            self._publish(TaskStatus(self.task_id, "armed", f"waiting for the canvas or the user ({self._rests})"))
        left = self.idle_s - (now_ms() - self._woke_ms) / 1000
        if left <= 0:
            return False
        self._words.clear()
        try:
            await asyncio.wait_for(self._words.wait(), left)
        except TimeoutError:
            return now_ms() - self._woke_ms < self.idle_s * 1000
        return True

    def _quiet_end(self) -> TaskOutcome:
        """Nobody has said anything, and no canvas has signalled, for `idle_s`: the session is
        over, and what was waiting for it comes down."""
        for name in self._armed:
            if name:
                self._publish(Drawing("canvas_clear", name))
                self.follower.items.drop(f"canvas:{name}")
        self._armed.clear()
        return self._finish("done", f"Stopped after {self.idle_s / 60:.0f} quiet minutes.")

    async def _try_router(self, instruction: str, record: bool = False) -> TaskOutcome | None:
        """`record`: write what was done into the conversation, so the planner knows about it
        when the user refers to it later ("undo that", "why did you do that?")."""
        assert self.router is not None
        aid = self._pending_id()
        with self._spans.span(aid, "observation"):
            seen, self.glanced = self.glanced, None  # (the screen their words were just looked up on: it is not read twice)
            snap = self._latest = freeze(seen) if seen is not None and now_ms() - seen.taken_ms < 500 else await self._read()
        t0 = now_ms()
        if (apps := getattr(self.router, "apps", None)) is not None and (name := self.router.open_name(instruction)):
            apps.learned.asked(name)
        rr = self.router.route(instruction, snap)
        if not rr.actions and self.quick is not None and (click := await self.quick.click(instruction, snap)) is not None:
            rr = RouteResult([click], 1.0, _QUICK)
            self._trace(said=instruction, quick=told_step(click, snap), of=[f"{e.role} {e.name}" for e in choices(snap)])
        self._mark("router", now_ms() - t0, rule=rr.rule, handled=bool(rr.actions))
        if not rr.actions:
            return None
        for action in rr.actions:
            action.id = self._take_id()
            action.raw = action.raw or format_action(action)
            if self._repeats(action, rule=True):
                continue
            ex = await self._execute(action)
            if ex.note:
                self._feedback.append(ex.note)
            if not ex.ok:
                return None  # let the planner take over, with what happened as feedback
            if rr.rule in ("go_to_name", _QUICK) and (self._latest is None or same_tree(snap, self._latest)):
                self._feedback.append(f"{action.raw}: done, but nothing changed on the screen")
                return None
        if rr.rule == _QUICK:  # ("open the chat X in the project Y" pressed the project, and that was called done: 26 Dec)
            assert self.quick is not None and self._latest is not None
            self._quick_did = [told_step(rr.actions[0], snap)]
            if await self.quick.finished(instruction, self._quick_did, self._latest) != "yes":
                return None  # it goes on from there
        if self._steer_notes or self._later_notes:
            return None  # the user added something meanwhile: the planner carries on from here
        if record:
            done = "\n".join(a.raw for a in rr.actions)
            self.messages.append(ChatMessage("user", f"User: {instruction}\n(done directly, without asking you)"))
            self.messages.append(ChatMessage("assistant", done))
            self._feedback = []
        return self._finish("done", f"done ({rr.rule})")

    def _quick_may(self) -> bool:
        """Nothing has come in or gone wrong that only the planner can deal with."""
        assert self.quick is not None
        return self.quick.on and self.steps < self.max_steps and not (
            self._steer_notes or self._later_notes or self._signals or self._teaching or self.armed or self._open_ended()
            or self._held or not self._quick_did and (self._feedback or self.steps))

    async def _quick_step(self) -> str:
        """The next step of a request that takes only clicking and opening, chosen by the quick look and checked
        on the screen. "did": there may be more; "finished": that was all of it; "": the planner goes on."""
        assert self.quick is not None
        aid = self._pending_id()
        with self._spans.span(aid, "observation"):
            snap = await self._read()
        t0 = now_ms()
        said = " ".join(self._asked) or self._task_text
        step = await self.quick.step(said, self._quick_did, snap)
        self._mark("router", now_ms() - t0, rule=_QUICK, handled=step is not None, step=step.kind if step is not None else "")
        if step is None or self._later_notes or self._steer_notes:
            return ""  # (what they have said meanwhile is for the planner, which is told what was done)
        if step.kind == "finished":
            if not self._quick_did:
                return ""  # nothing was done for it: whether it is as they want is for the planner to see
            self.messages.append(ChatMessage("user", f"User: {said}\n(done directly, without asking you)"))
            self.messages.append(ChatMessage("assistant", "\n".join(a.raw for a in self._did[-len(self._quick_did):])))
            self._feedback = []
            return "finished"
        if step.kind == "click":
            el = snap.elements.get(step.element)
            if el is None or el.name != step.name or not el.enabled:
                return ""  # the screen has changed since
            action: Action | None = Action(ActionKind.DOUBLE_CLICK if step.twice else ActionKind.CLICK, target=Target(element=el.id))
            did = told(el, snap, step.twice)
        else:
            action, did = parse_line(step.line), f"open {step.name}"
        if action is None:
            return ""
        action.id = self._take_id()
        action.raw = action.raw or format_action(action)
        ex = await self._execute(action)
        if ex.note:
            self._feedback.append(f"{ex.note} ({did}: done directly, without asking you)")
        if not ex.ok:
            return ""
        if self._latest is None or not self._differs(snap, self._latest):
            self._feedback.append(f"{action.raw}: done, but nothing changed on the screen")
            return ""
        self._quick_did.append(did)
        return "did"

    # ------------------------------------------------------------ one planner turn

    async def _turn(self, gated: bool = False) -> _TurnResult:
        self._gated = self._about_draft = gated
        self._answer += 1
        q: asyncio.Queue[Any] = asyncio.Queue()
        self._q = q
        msgs = list(self.messages)
        first_id = self._pending_id()
        self._spans.start(first_id, "transport")
        t_req = self._asked_model_ms = now_ms()
        self.timings.setdefault(first_id, {})["request_ms"] = t_req

        raw_text: list[str] = []  # the model's answer as written, for the trace

        async def produce() -> None:
            attempts = 0
            while True:
                got_chunk = False
                la = LineAssembler()
                salvage = ToolCallSalvage()  # answers written as tool calls become plain lines
                blocks = CanvasBlocks()  # a canvas block (many lines of HTML) becomes one line
                agen = self.planner.stream(msgs, max_tokens=self.max_tokens)
                try:
                    async for chunk in agen:
                        if not got_chunk:
                            got_chunk = True
                            self.timings.setdefault(first_id, {})["transport"] = now_ms() - t_req
                            self._spans.end("transport")
                            self._spans.start(first_id, "inference")
                        if len(raw_text) < 1500:
                            raw_text.append(chunk)
                        for raw_line in la.feed(chunk):
                            for mid in blocks.feed(raw_line):
                                for line in salvage.feed(mid):
                                    q.put_nowait(_Line(line, now_ms()))
                        if salvage.empty >= 3:
                            # the model is repeating an empty call (seen: dozens, five seconds of
                            # nothing): stop reading and plan again
                            closer = getattr(agen, "aclose", None)
                            if closer is not None:
                                await closer()
                            break
                    for raw_line in la.flush():
                        for mid in blocks.feed(raw_line):
                            for line in salvage.feed(mid):
                                q.put_nowait(_Line(line, now_ms()))
                    for mid in blocks.flush():
                        for line in salvage.feed(mid):
                            q.put_nowait(_Line(line, now_ms()))
                    for line in salvage.flush():
                        q.put_nowait(_Line(line, now_ms()))
                    q.put_nowait(_END)
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    if not got_chunk and attempts < self.planner_retries:
                        attempts += 1
                        continue
                    q.put_nowait(_Failed(e))
                    return
                finally:
                    with contextlib.suppress(Exception):
                        await agen.aclose()  # type: ignore[attr-defined]

        producer = asyncio.create_task(produce())
        self._producer = producer
        tr = _TurnResult(raw=raw_text)
        skipped = False  # an open was not repeated: what it would have brought up may not be in front
        try:
            while True:
                if self._steer_notes or self._cut_short:
                    return tr  # steering: drop the rest of this stream, re-plan with the note
                if self._gated and self._released:  # they have finished, and said nothing more
                    self._gated = False
                    if not await self._run_held():
                        return tr
                if self.steps - self._turn_base >= self.max_steps:
                    return tr
                if tr.actions and q.empty():
                    self._spans.start(self._pending_id(), "inference")
                wait_start = now_ms()
                item = await q.get()
                if item is _WAKE:
                    continue
                if item is _END:
                    return tr
                if isinstance(item, _Failed):
                    self._planner_failures += 1
                    err = item.error
                    self._feedback.append(
                        f"(your previous response was cut off by an error: {type(err).__name__}: {err})"
                    )
                    return tr
                self._planner_failures = 0
                if _STUB.match(item.text):  # it copied the record of an earlier canvas: that does nothing
                    self._feedback.append(
                        f"PARSE ERROR: {item.text.strip()[:80]} -> lines starting // canvas are only records of "
                        "what you wrote before, and do nothing. To change or restart a canvas write canvas update "
                        "... end canvas (call its TezDive function), or write the canvas again.")
                    tr.again = True
                    return tr
                raw = self._clean_line(item.text)
                if raw is None:
                    if item.text.strip().lower().startswith(SCREENSHOT_REQUEST):
                        self._want_frame = tr.again = True
                        tr.transcript.append(SCREENSHOT_REQUEST)
                    elif item.text.strip().lower().startswith(HELP_REQUEST):
                        topic = item.text.strip()[len(HELP_REQUEST):]
                        self._feedback.append(help_text(topic, getattr(self.platform, "name", "macos")))
                        tr.again = True
                        tr.transcript.append(item.text.strip())
                    continue
                if self._is_prose(raw):
                    tr.prose += 1  # ignored, and kept out of the history so it is not imitated
                    tr.dropped.append(raw[:200])
                    continue
                tr.transcript.append(raw)
                try:
                    action = self._parse(raw)
                except ParseError as e:
                    self._feedback.append(f"PARSE ERROR: {raw} -> {e}")
                    continue
                if action is None:
                    continue
                self._spans.end("transport")
                self._spans.end("inference")
                action.id = self._take_id()
                t = self.timings.setdefault(action.id, {})
                t["line_ms"] = item.done_ms
                t["inference"] = now_ms() - (wait_start if tr.actions else t_req)
                tr.actions += 1
                if self._gated and action.kind in (ActionKind.DONE, ActionKind.ASK, ActionKind.IGNORE):
                    # only for now: it counts if nothing more is said
                    if action.kind == ActionKind.IGNORE:
                        self._ignored_at = len(self._shown.split())
                    self._unsaid = action.text if action.kind == ActionKind.ASK else ""
                    tr.final = ("needs_input" if self._unsaid else "done", action.text)
                    return tr
                if action.kind == ActionKind.IGNORE and tr.actions == 1 and not self._teaching:
                    self._ignores += 1
                    if self._ended or not self.steps or self._ignores > 1:  # it was not for us, and nothing else is left
                        tr.final = self._ended or ("done", "")
                        return tr
                elif action.kind != ActionKind.IGNORE:
                    self._ignores = 0
                if self._gated and (action.kind == ActionKind.WAIT or action.kind == ActionKind.SAY and not self._as_whole):
                    continue
                if skipped and action.kind not in _META and action.kind not in (ActionKind.OPEN, ActionKind.QUIT, ActionKind.WINDOW):
                    self._feedback.append(f"NOT RUN: {raw} and what followed; look where you are first")
                    return tr
                if self._gated and (self._held or not self._may_run_early(action)
                                    or now_ms() - self.heard_ms > _EARLY_FOR_MS):
                    if not self._held:
                        snap = self._latest or await self._read()
                        self._held_on = (snap.app, snap.window)
                    self._held.append(raw)  # and what follows it, to keep their order
                    continue
                if self._repeats(action):
                    self._feedback.append(f"ALREADY DONE while they were speaking, not repeated: {raw}")
                    skipped = True
                    continue
                ex = await self._execute(action)
                if ex.note:
                    self._feedback.append(ex.note)
                if ex.final is not None:
                    tr.final = ex.final
                    return tr
                if ex.replan:
                    tr.again = True
                    if ex.ok:
                        return tr  # a find: its result is the feedback, nothing was skipped
                    if q.qsize() or not producer.done():
                        self._feedback.append(
                            "(the rest of your commands were not run; re-plan from the new screen)"
                        )
                    return tr
        finally:
            self._spans.end("transport")
            self._spans.end("inference")
            self._q = None
            self._producer = None
            if not producer.done():
                producer.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await producer

    def _may_run_early(self, action: Action) -> bool:
        """What may be done about words that are not finished: things that change nothing and
        are undone by saying so. Opening an app or a web page (not other kinds of address, which
        can start a call or run something), placing a window, scrolling and looking."""
        k = action.kind
        if k == ActionKind.OPEN:
            ok = bool(re.match(r"https?://", action.text, re.IGNORECASE)) or not re.search(r"[:/~]", action.text)
        else:
            ok = k in (ActionKind.FIND, ActionKind.SCROLL) or k == ActionKind.WINDOW and action.shape != "close"
            if not ok and not self._as_whole:  # (if it was all, the end is here before the answer)
                ok = self._clear_enough(action)
        if not ok or k == ActionKind.FIND:
            return ok
        decision = self._assess(action, action, [], self._latest)
        return decision is None or decision.risk not in (Risk.CONFIRM, Risk.BLOCKED)

    def _clear_enough(self, action: Action) -> bool:
        """Once the step is a whole command by meaning ("clear the calculator", "search for the
        population of Tokyo"), its clicks, keys and typing into a search box need not wait for
        the final words. Text being dictated (it may still change), keys that close or quit, and
        anything risky (send, pay, delete, post) still wait, and then pass the safety gate."""
        said = self._shown
        if not intent.clear_intent(said) or intent.risky(said):
            return False
        k = action.kind
        # typing and Enter: only into a search, address or calculator box (in a message, Enter sends)
        searchy = not intent.dictating(said) and (intent.searching(said) or self._into_search_box(action))
        if k == ActionKind.TYPE:
            ok = searchy
        elif k == ActionKind.KEY:
            ok = not _CLOSING_KEY.search(action.text or "") and (searchy or not _ENTER_KEY.search(action.text or ""))
        else:
            ok = k in (ActionKind.CLICK, ActionKind.DOUBLE_CLICK, ActionKind.RIGHT_CLICK)
        if ok and action.target is not None and action.target.element and self._latest is not None:
            el = self._latest.elements.get(action.target.element)
            ok = el is None or not intent.risky(el.name)
        return ok

    def _into_search_box(self, action: Action) -> bool:
        snap = self._latest
        if snap is None:
            return False
        el = snap.elements.get(action.target.element) if action.target is not None and action.target.element else None
        el = el or next((e for e in snap.elements.values() if e.focused), None)
        return el is not None and intent.search_box(el.role, f"{el.name} {el.extra.get('placeholder', '')}")

    def _repeats(self, action: Action, rule: bool = False) -> bool:
        """True when an earlier answer during this speech has done just this: the planner sees a
        growing request and may write its last part again. Going back to a page or app after
        something else is not a repeat, nor are two equal lines in one answer ("two tabs")."""
        if not (self.user_speaking or self._about_draft and not rule):
            self._early.clear()
            return False
        if action.kind not in (ActionKind.OPEN, ActionKind.WINDOW) or action.shape in ("front", "close"):
            return False
        what = action.target.element or "" if action.target is not None else action.text
        what = what.lower().rstrip("/").removeprefix("google ")
        new = _Early(self._answer, self._gated and not rule, action.kind, what, action.shape)
        before = [e for e in self._early if not rule or e.drafted]
        same = [e for e in before if (e.kind, e.what) == (new.kind, what) and e.answer != new.answer]
        if action.kind == ActionKind.OPEN:
            repeated = bool(same) and self._early[-1] is same[-1]
        else:
            repeated = bool(same) and same[-1].place == new.place
        if not repeated:
            self._early.append(new)
        return repeated

    async def _run_held(self) -> bool:
        """Run the lines that waited for the end of the step. False: the planner must look again."""
        held, self._held = self._held, []
        if held:
            snap = await self._read()
            if (snap.app, snap.window) != self._held_on:
                self._feedback.append("NOT RUN, another window has come to the front since: " + " | ".join(held))
                return False
        for i, raw in enumerate(held):
            if self._steer_notes or self._cut_short:
                return False
            try:
                action = self._parse(raw)
            except ParseError as e:
                self._feedback.append(f"PARSE ERROR: {raw} -> {e}")
                return False
            if action is None:
                continue
            action.id = self._take_id()
            ex = await self._execute(action)
            if ex.note:
                self._feedback.append(ex.note)
            if ex.replan:
                if held[i + 1:]:
                    self._feedback.append("(the rest of your commands were not run; re-plan from the new screen)")
                return False
        return True

    def _parse(self, raw: str) -> Action | None:
        """A line of the planner. Its @x,y are pixels of the screenshot it saw: they become screen
        points here. (Left to the planner, it forgot to: a click went 170 points too high, and
        what was typed next went nowhere, 23 Dec.)"""
        action = parse_line(raw)
        if action is None or self._shot_scale == 1.0:
            return action
        on_screen = lambda p: Point(p.x * self._shot_scale, p.y * self._shot_scale)
        for t in (action.target, action.to):
            if t is not None and t.point is not None:
                t.point = on_screen(t.point)
        action.points = [on_screen(p) for p in action.points]
        action.raw = action.raw or raw
        return action

    @staticmethod
    def _clean_line(line: str) -> str | None:
        """Be lenient with weaker models: drop fences, bullets and numbering."""
        s = line.strip()
        if not s or s.startswith("//") or _FENCE.match(s):
            return None
        s = _BULLET.sub("", s).strip()
        if s.startswith("<") or s.endswith(">"):
            s = _TAG.sub("", s).strip()
        if s.startswith("`") and s.endswith("`") and len(s) > 2:
            s = s.strip("`").strip()
        return s or None

    @staticmethod
    def _is_prose(line: str) -> bool:
        """A line that does not start with a command word is commentary, not a broken command.
        Many models think aloud for a sentence before acting; that must not derail the turn."""
        first = line.split(None, 1)[0].lower() if line.split() else ""
        return first not in _VERBS

    # ------------------------------------------------------------ one action

    async def _execute(self, action: Action) -> _Exec:
        aid = action.id
        line = action.raw or format_action(action)
        k = action.kind
        if k in _META:
            return await self._execute_meta(action, line)

        snap = self._latest or await self._read()
        self._spans.start(aid, "dispatch")
        t_dispatch = now_ms()
        # 1. stale-action drop: the line names an element the newest tree no longer has
        if snap is not None and k != ActionKind.WINDOW:  # (#w3 is a window, looked up when it runs)
            for t in (action.target, action.to):
                if t is not None and t.element and t.element not in snap.elements:
                    self._spans.end("dispatch")
                    return _Exec(False, f"NOT RUN: {line} -> #{t.element} is not on the screen now",
                                 replan=True)
        if snap is not None and (why := self._strays(action, snap)):
            self._spans.end("dispatch")
            return _Exec(False, f"NOT RUN: {line} -> {why}", replan=True)
        original = copy.copy(action)
        # 2. described targets -> pointer model -> screen point (checked with element_at)
        hits: list[str] = []
        for attr in ("target", "to"):
            t = getattr(action, attr)
            if t is not None and t.description:
                pt, hit, err = await self._resolve(t.description, snap)
                if err:
                    self._spans.end("dispatch")
                    self._had_failure = True
                    return _Exec(False, f"FAILED: {line} -> {err}", replan=True)
                assert pt is not None
                setattr(action, attr, Target(point=pt))
                if hit:
                    hits.append(hit)
        # 3. safety
        decision = self._assess(original, action, hits, snap)
        if decision is not None and decision.risk == Risk.BLOCKED:
            self._spans.end("dispatch")
            return _Exec(False, f"BLOCKED: {line} -> {decision.reason or 'not allowed'}. "
                         "Do not retry; find another way or ask the user.", replan=True)
        self._spans.end("dispatch")
        self.timings.setdefault(aid, {})["dispatch"] = now_ms() - t_dispatch
        if decision is not None and decision.risk == Risk.CONFIRM:
            assert self.safety is not None
            if line in self._declined:  # asking again at once would turn a stray "okay" into a yes
                return _Exec(False, final=("stopped", f"Not done without your yes: {decision.preview or line}"))
            self._publish(TaskStatus(self.task_id, "waiting_confirmation", decision.preview or line))
            if hasattr(self.safety, "task_id"):
                self.safety.task_id = self.task_id  # (for its countdown)
            ok = await self.safety.confirm(action, decision)
            self._publish(TaskStatus(self.task_id, "running", ""))
            if not ok:
                self._declined.add(line)
                self._declined_ms = now_ms()
                if getattr(self.safety, "last_outcome", "") == "timeout_denied":
                    return _Exec(False, final=("stopped", not_done(decision.reason)))
                return _Exec(False, f"DECLINED: the user did not allow: {line}. Do not retry it; "
                             "ask the user or finish.", replan=True)
            if snap is not None:
                fresh = await self._still_there(action, decision.reason, snap, hits)
                if fresh is None:
                    nothing = "Nothing was sent" if category(decision.reason) == "send" else "I did nothing"
                    self._publish(AgentSaid(f"{nothing}: the screen changed while you were deciding.", self.task_id))
                    return _Exec(False, f"NOT RUN: {line} -> the screen changed while they were deciding: "
                                 "look again and ask again", replan=True)
                snap = fresh
        elif self.user_speaking or self._later_notes:
            # What cannot be taken back waits for the end of their words. "Close it for now, minimise the
            # browser" closed the window at the comma (23 Dec).
            sends = decision is not None and category(decision.reason) in _SENDS
            if (sends or _closes(action)) and not await self._heard_out():
                more = ("If what they added belongs to this text, add it to what is already typed, then send it all at "
                        "once; if not, send this first.") if sends else (
                        "What they added may say the same another way: do what all of it means, once.")
                return _Exec(False, f"NOT RUN: {line} -> they went on speaking, and nothing has been "
                             f"{'sent' if sends else 'closed'} yet. {more}", replan=True)
            if sends and snap is not None \
                    and (snap := await self._still_there(action, decision.reason, snap, hits)) is None:
                return _Exec(False, f"NOT RUN: {line} -> the screen changed while they were speaking: look again", replan=True)
        if k == ActionKind.TYPE and action.target is None and not self._can_type(snap):
            return _Exec(False, f"NOT RUN: {line} -> no text field has the focus, so the click before it missed. Click "
                         "the field and type again. (If this program takes text anyway, repeat the line as it is.)",
                         replan=True)
        # 4. perform
        self._take_down_left_overs()
        point, label, bounds = self._where(action, snap)
        self._publish(ActionStarted(action, point, label, bounds))
        if self.lead_ms > 0 and point is not None:
            # "Deliberate" speed: let the pointer arrive and be seen before the click lands
            await asyncio.sleep(self.lead_ms / 1000)
        t0 = now_ms()
        with self._spans.span(aid, "app_response"):
            try:
                result = await self._perform(action, snap)
            except Exception as e:  # noqa: BLE001
                result = ActionResult(False, aid, f"{type(e).__name__}: {e}", None, t0, now_ms())
        self.timings[aid]["app_response"] = now_ms() - t0
        result.action_id = result.action_id or aid
        self._publish(ActionFinished(action, result))
        self.steps += 1
        if result.ok:
            self._did.append(action)
            self._did_told.append(told_step(original, snap))
        if result.ok and k in SOUND:
            return _Exec(True, f"ok: {line}")  # nothing on the screen to wait for
        if k in _BY_HAND or k == ActionKind.OPEN and "://" in action.text:
            self._unchecked = True
            self._by_hand.append(original)
        # 5. settle: the next line is checked against the tree as it is now
        t1 = now_ms()
        with self._spans.span(aid, "feedback"):
            try:
                st = await self.settler.settle(self.platform, snap, self._proof(action, snap))
                self._latest = freeze(st.snapshot)
                if k == ActionKind.CLICK and result.ok:
                    await self._menu_closed(snap, (action.target and action.target.element) or next(iter(hits), ""))
            except Exception:  # noqa: BLE001 - fall back to a fresh read next turn
                self._latest = None
        self.timings[aid]["feedback"] = now_ms() - t1
        if not result.ok:
            self._had_failure = True
            return _Exec(False, f"FAILED: {line} -> {result.error or 'failed'}", replan=True)
        if k == ActionKind.TYPE and action.text.strip() and not await self._text_shows(snap):
            self._want_frame = True
            return _Exec(False, f"UNSURE: {line} -> typed, but the text does not show in the list. Look at the "
                         "screenshot: if it is there, go on (do not type it again); if not, click the field and "
                         "type it again. Nothing after it was run.", replan=True)
        where = f" (hit #{hits[0]})" if hits else ""
        if k == ActionKind.SCROLL and action.direction != "to" and self._latest is not None and same_tree(snap, self._latest):
            self._want_frame = True  # the tree does not show what it brought: look
            where += " (no element moved: the end is reached, or something else has to be scrolled)"
        if self._latest is not None and k == ActionKind.KEY and (gone := self._proof(action, snap)) is not None \
                and gone(self._latest):
            self._unchecked, self._by_hand = False, []
        return _Exec(True, f"ok: {line}{where}")

    def _proof(self, action: Action, before: AXSnapshot | None) -> Callable[[AXSnapshot], bool] | None:
        """What tells for certain, from the list alone, that text is in its field, or that a message has
        gone. Then there is nothing to wait for, and for a message no picture to look at: 12 of 34 looks
        were at that and found nothing, and each text was waited for 0.6 s more (24 Dec)."""
        if before is None or action.kind not in (ActionKind.TYPE, ActionKind.KEY):
            return None

        def field_in(snap: AXSnapshot) -> UIElement | None:
            return next((e for e in snap.elements.values() if e.focused and e.role in _TAKES_TEXT), None)

        def same_place(snap: AXSnapshot) -> bool:
            return (before.app, before.window) == (snap.app, snap.window)

        def holds(field: UIElement, text: str) -> bool:
            end = " ".join(text.split())[-_PROOF_CHARS:]
            return bool(end) and end in " ".join(field.value.split())

        if action.kind == ActionKind.TYPE:
            there = field_in(before)

            def written(snap: AXSnapshot) -> bool:
                # (a line, not a text area, may be about to offer what to choose from)
                field = field_in(snap)
                return field is not None and field.extra.get("ax_role") == "AXTextArea" and same_place(snap) \
                    and holds(field, action.text) and not (there and there.id == field.id and holds(there, action.text))

            return written
        # Enter: all that was done was to write into one field, which it empties, in the same window. A search
        # box says nothing: a page is to come.
        field = field_in(before)
        typed = [a for a in self._by_hand if a.kind == ActionKind.TYPE]
        if field is None or not typed or not _ENTER_KEY.search(action.text) or not holds(field, typed[-1].text) \
                or intent.search_box(field.role, field.name):
            return None
        for a in self._by_hand:
            into_it = a.kind in _CLICKS and a.target is not None and (
                a.target.element == field.id or _inside(a.target.point, field.bounds))
            if not (into_it or a.kind == ActionKind.TYPE or a is self._by_hand[-1] and a.kind == ActionKind.KEY):
                return None

        def gone(snap: AXSnapshot) -> bool:
            now = snap.elements.get(field.id)
            return now is not None and not now.value.strip() and same_place(snap)

        return gone

    async def _menu_closed(self, before: AXSnapshot | None, hit: str) -> None:
        """A chosen menu item blinks and fades before the choice counts: a click on the next thing
        meanwhile takes the choice back (a form was saved with the old one, 24 Dec)."""
        def items(snap: AXSnapshot) -> set[str]:
            return {i for i, el in snap.elements.items() if el.role == "menuitem"}

        if before is None or hit not in (there := items(before)):
            return
        until = now_ms() + _MENU_CLOSES_MS
        while self._latest is not None and hit in (now := items(self._latest)) and now <= there and now_ms() < until:
            await asyncio.sleep(0.04)  # (new items: it opened a menu, instead of being chosen from one)
            await self._read()

    def _can_type(self, snap: AXSnapshot | None) -> bool:
        """False when something that takes no text has the focus. Some programs draw their own
        fields and never tell: repeating the line, with nothing done in between, says so."""
        focused = next((e for e in snap.elements.values() if e.focused), None) if snap is not None else None
        if snap is None or focused is None or focused.role in _TAKES_TEXT or snap.app in self._blind_typing:
            return True
        if self._refused_at == (snap.app, self.steps):
            self._blind_typing.add(snap.app)
            return True
        self._refused_at = (snap.app, self.steps)
        return False

    async def _text_shows(self, before: AXSnapshot | None) -> bool:
        """After typing: whether the window shows anything of it. Without this, Enter and done
        followed text that had gone nowhere (23 Dec)."""
        if before is None or before.app in self._blind_typing or not self.screenshot_policy.is_rich(before):
            return True
        until = now_ms() + _TEXT_SHOWS_MS
        while self._latest is None or same_tree(before, self._latest):
            if now_ms() > until:
                self._unseen[before.app] = self._unseen.get(before.app, 0) + 1
                if self._unseen[before.app] > 1:
                    self._blind_typing.add(before.app)
                return False
            await asyncio.sleep(0.04)
            await self._read()
        self._unseen.pop(before.app, None)
        return True

    async def _heard_out(self) -> bool:
        """Wait until they have stopped speaking. False when they have said more for this task: one
        dictated message went out as three, a piece at every pause for breath (23 Dec)."""
        until = now_ms() + _HOLD_SEND_MS
        while self.user_speaking and not (self._steer_notes or self._cut_short) and (left := until - now_ms()) > 0:
            self._words.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._words.wait(), left / 1000)
        return not (self._later_notes or self._steer_notes or self._cut_short)

    async def _perform(self, action: Action, snap: AXSnapshot | None) -> ActionResult:
        """Do it. Text of several lines typed into a chat box or an email body goes in with
        Shift+Enter between the lines: a plain Enter there sends (16 Dec: a list typed into
        Gmail's body stopped at its first Enter). A last Enter stays Enter, judged as a send."""
        soft = getattr(self.safety, "soft_newlines", None)
        text = action.text.replace("\r\n", "\n")
        body = text.rstrip("\n")
        if action.kind != ActionKind.TYPE or "\n" not in body or not callable(soft) or not soft(action, snap):
            return await self.platform.perform(action, snap)
        pieces: list[Action] = []
        for i, line in enumerate(body.split("\n")):
            if i:
                pieces.append(Action(ActionKind.KEY, text="shift+enter", raw="key shift+enter", id=action.id))
            if line:
                pieces.append(Action(ActionKind.TYPE, target=None if pieces else action.target, text=line,
                                     amount=len(body), raw=action.raw, id=action.id))
        if action.target is not None and (not pieces or pieces[0].kind != ActionKind.TYPE):
            pieces.insert(0, Action(ActionKind.CLICK, target=action.target, raw=action.raw, id=action.id))
        if tail := text[len(body):]:
            pieces.append(Action(ActionKind.TYPE, text=tail, raw=action.raw, id=action.id))
        result = ActionResult(True, action.id)
        for piece in pieces:
            result = await self.platform.perform(piece, snap)
            if not result.ok:
                break
        return result

    async def _still_there(self, action: Action, reason: str, asked: AXSnapshot, hits: list[str]) -> AXSnapshot | None:
        """The screen as it is after a yes, or None when the yes was for something else: they may
        have moved to another window, tab or draft while the question waited."""
        try:
            now = await self._read()
            if now.app != asked.app and getattr(self.safety, "answer_by_hand", False):
                # they typed the yes in another window: the key or click belongs to this one
                await self.platform.perform(Action(ActionKind.OPEN, text=asked.app), None)
                for _ in range(10):
                    now = await self._read()
                    if now.app == asked.app:
                        break
                    await asyncio.sleep(0.1)
            if action.kind == ActionKind.OPEN:  # does not depend on what is in front
                return now
            same = yes_is_for(action, reason, now, hits) == yes_is_for(action, reason, asked, hits)
        except Exception as e:  # noqa: BLE001 - what cannot be read cannot be said to be the same
            log.warning("could not look again after the yes: %s", type(e).__name__)
            self._latest = None
            return None
        return now if same else None

    @staticmethod
    def _where(action: Action, snap: AXSnapshot | None) -> tuple[Point | None, str, Rect | None]:
        """Screen point, name and frame of what the action targets (for the overlay)."""
        t = action.target
        if t is None:
            return None, "", None
        if t.element and snap is not None and (el := snap.elements.get(t.element)) is not None:
            b = snap.visible(el)
            return b.center if b is not None else None, el.name or el.role, b
        return t.point, "", None

    async def _execute_meta(self, action: Action, line: str) -> _Exec:
        k = action.kind
        if k == ActionKind.SHOW:  # carries where to point; announced inside _show
            return await self._show(action, now_ms())
        self._publish(ActionStarted(action))
        t0 = now_ms()
        if k in (ActionKind.IGNORE, ActionKind.REMEMBER, ActionKind.FORGET):
            self._publish(ActionFinished(action, ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms())))
            return self._mind(action)
        if k == ActionKind.FACES:
            return await self._faces(action, t0)
        if k == ActionKind.DRAW:
            return await self._draw(action, t0)
        if k == ActionKind.CANVAS:
            return await self._canvas(action, t0)
        if k == ActionKind.SCREENSHOT:
            return await self._screenshot(action, t0)
        if k == ActionKind.FIND:
            try:
                found = await self.platform.find_text(action.text)
            except Exception as e:  # noqa: BLE001
                found = []
                log.warning("find_text failed: %s", e)
            self._publish(ActionFinished(action, ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms())))
            if found:
                note = f"find {json.dumps(action.text)}:\n" + "\n".join(f"  - {line}" for line in found)
            else:
                note = (f"find {json.dumps(action.text)}: nothing in this window contains that. "
                        "Try a shorter or different word.")
            return _Exec(True, note, replan=True)  # the planner needs the answer before going on
        if k == ActionKind.WAIT:
            await self._wait_for_change(max(0.0, min(float(action.amount), self.wait_cap_ms)))
        result = ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms())
        self._publish(ActionFinished(action, result))
        if k == ActionKind.ASK and self.user_speaking:
            self._unsaid = action.text  # asked when they stop, unless they say more
        elif k in (ActionKind.SAY, ActionKind.ASK) and action.text:
            self._publish(AgentSaid(action.text, self.task_id, is_question=k == ActionKind.ASK))
        if k == ActionKind.DONE:
            return _Exec(True, final=("done", action.text))
        if k == ActionKind.ASK:
            return _Exec(True, final=("needs_input", action.text))
        return _Exec(True)

    @classmethod
    def _part(cls, action: Action, snap: AXSnapshot | None) -> tuple[Rect | None, str]:
        """The part of the screen a screenshot is to show (None: all of it), or why there is none."""
        if action.target is None:
            return None, ""
        a, _, box = cls._where(action, snap)
        if action.to is not None:
            b = action.to.point
            if a is None or b is None:
                return None, "give two corners as @x,y"
            box = Rect(min(a.x, b.x), min(a.y, b.y), abs(a.x - b.x), abs(a.y - b.y))
        if box is None:
            return None, f"{format_target(action.target)} is not on the screen now"
        return (box, "") if box.w >= 1 and box.h >= 1 else (None, "that part is empty")

    async def _screenshot(self, action: Action, t0: float) -> _Exec:
        """Save the screen to a file the planner can attach next. Sending it is judged like any send."""
        if not action.text.strip():
            # A bare `screenshot` from the planner means "let me look", never a file on the Desktop
            # (16 Dec: one saved a second file mid-task and the wrong one was sent on).
            self._want_frame = True
            self._publish(ActionFinished(action, ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms())))
            return _Exec(True, "A screenshot is attached to your next turn (nothing was saved).", replan=True)
        part, missing = self._part(action, self._latest)
        if missing:
            self._publish(ActionFinished(action, ActionResult(False, action.id, missing, started_ms=t0,
                                                              finished_ms=now_ms())))
            return _Exec(False, f"FAILED: screenshot -> {missing}", replan=True)
        given = action.text.strip().lower() != "desktop"
        path = os.path.expanduser(action.text if given else os.path.join(
            "~/Desktop", time.strftime("Screenshot %Y-%m-%d at %H.%M.%S.png")))
        if not path.lower().endswith(".png"):
            path += ".png"
        action.text, action.raw = path, format_action(Action(ActionKind.SCREENSHOT, text=path))
        try:
            await self.platform.save_screenshot(path, part)
            ok, error = True, ""
        except Exception as e:  # noqa: BLE001 - say so, the planner can try another way
            ok, error = False, f"{type(e).__name__}: {e}"
        self._publish(ActionFinished(action, ActionResult(ok, action.id, error, started_ms=t0,
                                                          finished_ms=now_ms())))
        if not ok:
            return _Exec(False, f"FAILED: screenshot -> {error}", replan=True)
        self._publish(AgentSaid(f"Saved the screenshot as {os.path.basename(path)}", self.task_id))
        return _Exec(True, f"screenshot saved: {json.dumps(path)} (to attach it, use the app's attach "
                     "button and type this path, or drag the file in)", replan=not given)

    # ------------------------------------------------------------ the assistant's own mind
    def _known(self, turn: int) -> str:
        """What is remembered that matters here: once per request, and only when it is news."""
        if self.memory is None or turn > 0 and self._told_memory:
            return ""
        snap = self._latest
        known = self.memory.for_request(self._task_text, snap.app if snap is not None else "")
        if not known or known == self._told_memory:
            return ""
        self._told_memory = known
        return known

    def _mind(self, action: Action) -> _Exec:
        if action.kind == ActionKind.IGNORE:
            if self.steps == 0 and not self._later_notes and not self._steer_notes and len(self._asked) <= 1:
                return _Exec(True, final=("done", ""))  # the whole request was not for us: say nothing
            return _Exec(True)  # a remark in the middle of work: carry on
        if self.memory is None:
            return _Exec(False, "Memory is off in this session.")
        if action.kind == ActionKind.FORGET:
            gone = self.memory.forget(action.text)
            return _Exec(True, "Forgot: " + "; ".join(gone) if gone else "Nothing remembered matches that.",
                         replan=not gone)
        saved = self.memory.remember(action.text)
        if saved == "refused":
            return _Exec(False, "Not saved: passwords, codes and account numbers are never kept.", replan=True)
        self._told_memory = ""
        return _Exec(True)

    # ------------------------------------------------------------ drawing on the overlay
    @property
    def on_overlay(self) -> bool:
        """This task's work is on the overlay (teaching, drawing, a canvas), not in an app."""
        return self._teaching

    @property
    def follower(self) -> FaceFollower:
        if self._follower is None:
            self._follower = FaceFollower(self.platform, self.bus or EventBus())
        return self._follower

    def _tags(self) -> dict[str, tuple[str, str]]:
        """Name tags on faces: drawing id -> (face, its text). They belong to the people, not to
        what was being drawn when they were put up."""
        f = self.follower
        out = {}
        for did, face in f.attached.items():
            what = f.items.items.get(did, ("", "", False))[0]
            if what.startswith("label"):
                out[did] = (face, what.removeprefix("label").strip())
        return out

    def _take_down_left_overs(self) -> None:
        """The user has moved on to something in an app: what an earlier request put on the
        overlay is finished with, unless it was marked to stay. Name tags stay while their face
        is there (the follower takes them down when it goes)."""
        tags = self._tags()
        for item in [i for i in self.follower.items.left_over(self.task_id) if i not in tags]:
            self._publish(Drawing("canvas_clear" if item.startswith("canvas:") else "clear",
                                  item.removeprefix("canvas:")))
            self.follower.attached.pop(item.removeprefix("canvas:"), None)
            self.follower.items.drop(item)

    async def _faces(self, action: Action, t0: float) -> _Exec:
        """Find the faces on screen and give them to the planner as targets #face1, #face2..."""
        try:
            rects = await self.platform.find_faces()
        except Exception as e:  # noqa: BLE001
            rects = []
            log.warning("find_faces failed: %s", e)
        self._publish(ActionFinished(action, ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms())))
        self._teaching = True  # looking at a camera view: the user moving is expected
        faces = {f"face{i}": r for i, r in enumerate(rects, 1)}
        self.follower.set_faces(faces)
        if not faces:
            return _Exec(True, "faces: none found on the screen right now. If a camera or video should be "
                               "showing, make sure its window is visible, then try again.", replan=True)
        width = self.platform.screen_size()[0] or 1
        lines = []
        for key, r in faces.items():
            cx = (r.x + r.w / 2) / width
            side = "left" if cx < 0.4 else "right" if cx > 0.6 else "middle"
            lines.append(f"  - #{key}: towards the {side} of the screen, at {r.x:.0f},{r.y:.0f} "
                         f"({r.w:.0f} x {r.h:.0f})")
        note = (f"faces: {len(faces)} found, listed left to right (this finds faces, it cannot tell who "
                "anyone is):\n" + "\n".join(lines))
        return _Exec(True, note, replan=True)

    def _bounds_of(self, t: Target | None, snap: AXSnapshot | None) -> Rect | None:
        if t is None:
            return None
        if t.element and t.element.startswith("face"):
            face = self.follower.faces.get(t.element)
            return head(face) if face is not None else None
        if t.element and snap is not None and (el := snap.elements.get(t.element)) is not None:
            return el.bounds
        if t.point is not None:
            return Rect(t.point.x - 1, t.point.y - 1, 2, 2)
        return None

    async def _draw(self, action: Action, t0: float) -> _Exec:
        """Draw on the overlay. Changes nothing on the Mac, so the stream carries on."""
        done = ActionFinished(action, ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms()))
        if action.shape == "clear":
            # Name tags go only when that was asked for: a scoreboard redrawn mid-game took them.
            meant = action.name == "all" or bool(_CLEARING.search(self._asked[-1] if self._asked else ""))
            tags = {} if meant else self._tags()
            if not tags:
                await self.follower.stop()
                self.follower.items.drop()
                self._publish(Drawing("clear"))
                self._publish(done)
                return _Exec(True)
            for item in [i for i in self.follower.items.items if i not in tags]:
                name = item.removeprefix("canvas:")
                self._publish(Drawing("canvas_clear" if item != name else "clear", name))
                self.follower.items.drop(item)
                self.follower.attached.pop(name, None)
            self._publish(done)
            kept = ", ".join(f"#{face} {what}" for face, what in tags.values())
            return _Exec(True, f"draw clear: kept the name tags ({kept}); draw clear all removes them too.")
        snap = self._latest
        bounds = self._bounds_of(action.target, snap)
        start: Point | None = None
        if action.shape != "line" and bounds is None:
            what = format_action(action)
            hint = ("write `faces` first to find the faces on screen" if action.target is not None
                    and (action.target.element or "").startswith("face") else "it is not on the screen now")
            return _Exec(False, f"NOT DRAWN: {what} -> {hint}", replan=True)
        if action.to is not None:  # arrow from `target` to `to`
            end = self._bounds_of(action.to, snap)
            if end is None or bounds is None:
                return _Exec(False, f"NOT DRAWN: {format_action(action)} -> the arrow's end is not on the "
                                    "screen now", replan=True)
            start = Point(bounds.x + bounds.w / 2, bounds.y + bounds.h / 2)
            bounds = end
        did = f"d{next(_DRAWING_IDS)}"
        self._teaching = True  # the overlay is the result: the user's own pointer does not pause this
        self._publish(Drawing("add", did, action.shape, bounds, start, list(action.points), action.text,
                              action.colour))
        self.follower.items.put(did, f"{action.shape} {json.dumps(action.text)}" if action.text else action.shape,
                                self.task_id)
        face = action.target.element if action.target is not None and action.to is None else None
        if face and face.startswith("face"):
            self.follower.attach(did, face)  # a face moves: keep the drawing on it
        self._publish(done)
        self.steps += 1
        return _Exec(True)

    async def _canvas(self, action: Action, t0: float) -> _Exec:
        """Put content the planner wrote (HTML/CSS/JS) on the overlay, and hear back whether
        its script ran, so a mistake can be fixed on the next turn rather than left broken."""
        done = ActionFinished(action, ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms()))
        self._teaching = True  # the overlay is the result: the user's own pointer does not pause this
        if action.shape == "clear":
            self._publish(Drawing("canvas_clear", action.name))
            for item in [i for i in self.follower.items.items if i.startswith("canvas:")]:
                if action.name in ("", item.removeprefix("canvas:")):
                    self.follower.items.drop(item)
            self._publish(done)
            return _Exec(True)
        bounds = None
        if action.target is not None:
            bounds = self._bounds_of(action.target, self._latest)
            if bounds is None:
                return _Exec(False, f"NOT SHOWN: canvas {action.name} -> its target is not on the screen now "
                                    "(for a face, write `faces` first)", replan=True)
        reports = self.bus.subscribe(OverlayReport) if self.bus is not None else None
        self._report_window = (now_ms(), float("inf"))
        try:
            if action.shape == "update":
                self._publish(Drawing("canvas_js", text=action.text))
            else:
                self._publish(Drawing("canvas", action.name, bounds=bounds, text=action.text))
                self.follower.items.put(f"canvas:{action.name}", f"canvas {action.name}", self.task_id, action.keep)
                self._armed.discard(action.name)
                face = action.target.element if action.target is not None else None
                if face and face.startswith("face"):
                    self.follower.attach(action.name, face)
            if _SIGNALS.search(action.text):  # it will wake us: wait for it rather than end
                self._armed.add("" if action.shape == "update" else action.name)
            report = None
            if reports is not None:
                with contextlib.suppress(TimeoutError):
                    report = await asyncio.wait_for(reports.get(), self.canvas_wait_s)
        finally:
            self._report_window = (self._report_window[0], now_ms())
            if reports is not None and self.bus is not None:
                for queues in getattr(self.bus, "_subs", {}).values():
                    while reports in queues:
                        queues.remove(reports)
        self._publish(done)
        self.steps += 1
        if report is not None and report.kind == "error":
            what = "canvas update" if action.shape == "update" else f"canvas {action.name}"
            return _Exec(False, f"CANVAS ERROR: {what} -> {report.message}. It is on screen but its script "
                                "stopped there: fix it and send the whole block again.", replan=True)
        if report is not None and report.kind == "ok" and report.message and action.shape == "update":
            # The page kept the score: its words are the truth. Asking again costs a second; a score
            # the model worked out itself was wrong 3 times in one real game.
            return _Exec(True, f'The page says: "{report.message}" Tell the user exactly that, nothing else '
                               "about who won or the score.", replan=True)
        return _Exec(True)

    async def _show(self, action: Action, t0: float) -> _Exec:
        """Teaching: outline the control and say what to do, then wait for the USER to do it.
        The person's own clicks and keys are the point here, so they do not pause the task."""
        self._teaching = True
        snap = self._latest or await self._read()
        t = action.target
        if t is not None and t.element and t.element not in snap.elements:
            return _Exec(False, f"NOT SHOWN: {action.raw} -> #{t.element} is not on the screen now", replan=True)
        point, label, bounds = self._where(action, snap)
        self._publish(ActionStarted(action, point, label, bounds))
        self._publish(AgentSaid(action.text, self.task_id))
        acted = await self._wait_for_user(snap, self.show_wait_s * 1000)
        self._publish(ActionFinished(action, ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms())))
        self.steps += 1
        if acted:
            note = f"shown: {action.text!r} -> the user {acted}; the new screen follows"
        else:
            note = (f"shown: {action.text!r} -> the user did nothing for {self.show_wait_s:.0f}s; they may "
                    "need a clearer hint, or ask what is unclear")
        return _Exec(True, note, replan=True)

    async def _wait_for_user(self, before: AXSnapshot, ms: float, poll_ms: float = 200.0,
                             calm_ms: float = 600.0) -> str:
        """Wait until the user has acted: a click or key press of their own, or a change on the
        screen, followed by a short calm. Returns what happened ("clicked", "pressed a key",
        "changed the screen"), or "" on timeout. Their input matters as much as the screen:
        selecting text or pressing a shortcut often changes nothing the tree shows."""
        inputs = self.bus.subscribe(UserInterrupted) if self.bus is not None else None
        deadline = now_ms() + ms
        acted, acted_at = "", 0.0
        last = before
        try:
            while now_ms() < deadline:
                await asyncio.sleep(poll_ms / 1000)
                while inputs is not None and not inputs.empty():
                    ev = inputs.get_nowait()
                    if ev.kind == "key" or (ev.kind == "mouse" and ev.detail in ("click", "drag", "scroll", "")):
                        acted, acted_at = ("pressed a key" if ev.kind == "key" else "clicked"), now_ms()
                if self._later_notes or self._steer_notes:
                    return "spoke to you instead (their words are below)"
                snap = await self._read()
                if self._differs(snap, last):
                    acted, acted_at = acted or "changed the screen", now_ms()
                elif acted and now_ms() - acted_at >= calm_ms:
                    return acted
                last = snap
            return acted
        finally:
            if inputs is not None and self.bus is not None:
                for queues in getattr(self.bus, "_subs", {}).values():
                    while inputs in queues:
                        queues.remove(inputs)

    @staticmethod
    def _differs(a: AXSnapshot, b: AXSnapshot) -> bool:
        if a.app != b.app or a.window != b.window or a.elements.keys() != b.elements.keys():
            return True
        return any((e.value, e.focused, e.name) != (b.elements[i].value, b.elements[i].focused, b.elements[i].name)
                   for i, e in a.elements.items())

    async def _wait_for_change(self, ms: float, poll_ms: float = 150.0, calm_ms: float = 300.0) -> None:
        """`wait N` means "until what I am waiting for has appeared, N at most". Planners ask
        for round numbers (1500, 2000) that are usually far longer than the page needed, so
        return once the screen has changed and then held still for a moment."""
        before = self._latest
        deadline = now_ms() + ms
        changed_at: float | None = None
        last = before
        while now_ms() < deadline:
            await asyncio.sleep(min(poll_ms, max(0.0, deadline - now_ms())) / 1000)
            snap = await self._read()
            moved = last is None or snap.app != last.app or snap.window != last.window \
                or snap.elements.keys() != last.elements.keys()
            if moved:
                changed_at = now_ms()
            elif changed_at is not None and now_ms() - changed_at >= calm_ms:
                return  # it changed, then stayed the same: what we waited for is here
            last = snap
        if before is None:
            await self._read()

    def _assess(
        self, original: Action, resolved: Action, hits: list[str], snap: AXSnapshot | None
    ) -> SafetyDecision | None:
        if self.safety is None:
            return None
        decisions = [self.safety.assess(original, snap)]
        if hits:  # also judge the element the pointer actually landed on
            probe = copy.copy(resolved)
            probe.target = Target(element=hits[0])
            decisions.append(self.safety.assess(probe, snap))
        return max(decisions, key=lambda d: _RISK_ORDER.get(d.risk, 1))

    async def _resolve(
        self, description: str, snap: AXSnapshot | None
    ) -> tuple[Point | None, str | None, str]:
        if self.pointer is None:
            return None, None, "no pointer model configured; use an #element id or @x,y"
        frame = await self._capture()
        if frame is None:
            return None, None, "no screen frame available to find the target"
        t0 = now_ms()
        try:
            r = await self.pointer.locate(description, frame, self._prev_frame)
        except Exception as e:  # noqa: BLE001
            return None, None, f"pointer model error: {type(e).__name__}: {e}"
        self._mark("pointer_locate", now_ms() - t0)
        if r.status == "impossible":
            return None, None, f"could not find {description!r} on the screen"
        # PointerResult.point is in frame pixels; Frame.scale converts to screen points.
        pt = Point(r.point.x * frame.scale, r.point.y * frame.scale)
        hit = None
        try:
            hit = await self.platform.element_at(pt)
        except Exception:  # noqa: BLE001 - verification is best effort
            hit = None
        if hit and snap is not None and hit in snap.elements and not snap.elements[hit].enabled:
            return None, None, f"{description!r} resolved to #{hit}, which is disabled"
        return pt, hit, ""

    # ------------------------------------------------------------ observation

    async def _read(self) -> AXSnapshot:
        snap = freeze(await self.platform.read_tree(self.max_elements))
        self._latest = snap
        return snap

    async def _capture(self, max_width: int = 0, fresh: bool = False) -> Frame | None:
        """`fresh`: as it is this moment, however little has changed."""
        width = max_width or self.frame_max_width
        f = None if fresh else await self.platform.capture_frame(max_width=width)
        # "Unchanged" is since the last picture of any task: this one may have none yet (asked for four
        # times and never sent, 24 Dec), or a small one.
        if f is None and (fresh or self._last_frame is None or self._last_frame.width < width == self.frame_max_width):
            f = await self.platform.capture_frame(max_width=width, min_change=0.0)
        if f is not None:
            self._prev_frame, self._last_frame = self._last_frame, f
        return self._last_frame  # unchanged screen: the last frame is still current

    def _screen(self) -> tuple[int, int] | None:
        try:
            return self.platform.screen_size()
        except Exception:  # noqa: BLE001
            return None

    async def _observe(self, taken: Frame | None = None, early: bool = False) -> tuple[str, list[bytes]]:
        """`taken`: a screenshot taken earlier, when a canvas signalled; it is the one shown. `early`: they
        are still speaking. The first look at the screen is then kept for their finished words: an answer
        about unfinished ones is often cut off, and the picture was gone with it (23 Dec)."""
        first = self._first_look and not early
        aid = self._pending_id()
        t0 = now_ms()
        with self._spans.span(aid, "observation"):
            snap = self._latest
            if snap is None or now_ms() - snap.taken_ms > self.fresh_snapshot_ms:
                snap = await self._read()
            words = f"{' '.join(self._asked) or self._task_text} {self._shown}"
            closely = self._want_frame or self._had_failure or not self.screenshot_policy.is_told(snap)
            attach = taken is None and self.screenshot_policy.should_attach(
                snap, requested=self._want_frame, after_failure=self._had_failure, first=first, words=words
            )
            frame = taken or (await self._capture(0 if closely else _GLANCE_WIDTH, self._want_frame) if attach else None)
        self.timings.setdefault(aid, {})["observation"] = now_ms() - t0
        self._want_frame = self._had_failure = False
        self._first_look = self._first_look and early
        screen = self._screen()
        if self._sent is None or self._force_full:
            text = render_snapshot(snap, budget_tokens=self.tree_budget_tokens, screen=screen)
            self._force_full = False
        else:
            before = worth_listing(self._sent)
            text = render_diff(diff_snapshots(before, worth_listing(snap)), snap, before=before,
                               budget_tokens=self.diff_budget_tokens, screen=screen)
        self._sent = snap
        if attach or taken is not None:  # (the list alone let it end at the wrong part of a page: 24 Dec)
            self._unchecked, self._by_hand = False, []
        if frame is not None:
            self._shot_scale = frame.scale if abs(frame.scale - 1.0) > 0.01 else 1.0
        if frame is not None and self._shot_scale != 1.0:
            text += (f"\n(The screenshot is {frame.width}x{frame.height} px: @x,y is a pixel of it. The list and "
                     f"canvas pages are in screen points, {frame.scale:.3f} to a pixel.)")
        return text, ([frame.png] if frame is not None else [])

    def _compact_history(self) -> None:
        """Drop the screen listings of earlier turns: they are stale, and most of the prompt. What
        was asked, done and said stays. The next observation is a full listing, since the planner no
        longer has an old one for changes to refer to.

        Only when it has to be (see _history_is_long): it changes the start of the prompt, so all of
        it is written to the prompt cache anew, at 25 times the price of reading it. Done at every
        request, as it was, it made 36 spoken phrases cost $1.27 (23 Dec)."""
        marker = "Screen:\n"
        changed = False
        for i, m in enumerate(self.messages):
            if m.role != "user" or marker not in m.text:
                continue
            head = m.text.split(marker, 1)[0]
            self.messages[i] = ChatMessage("user", head + "Screen: (old listing removed)")
            changed = True
        if changed:
            self._force_full = True
            self._sent = None
            self._shot_scale = 1.0  # the picture is forgotten too

    def _freshen_history(self) -> None:
        """At a new request: the cached prompt may have run out by now, and then a short one is
        written for less."""
        if self._history_is_long() or now_ms() - self._asked_model_ms > _CACHE_LASTS_MS:
            self._compact_history()

    def _history_is_long(self) -> bool:
        return sum(estimate_tokens(m.text) for m in self.messages[1:]) > self.max_history_tokens

    def _push_user(self, msg: ChatMessage) -> None:
        # Old screenshots are dead weight: keep images only on the newest message.
        self.messages = [
            ChatMessage(m.role, m.text) if m.images else m for m in self.messages
        ]
        self.messages.append(msg)

    def _trim_history(self) -> None:
        """Keep the conversation within max_history_turns, counting the turn about to be added."""
        users = [i for i, m in enumerate(self.messages) if m.role == "user"]
        if len(users) < self.max_history_turns:
            if self._history_is_long():
                self._compact_history()
                self._told_memory = ""
                self._restate_task = True
            return
        # Drop the older half at once, and restate the task with a full tree, because diffs
        # refer to views the planner no longer has. Dropping one pair per turn did all that on
        # EVERY turn past the limit, and changed the start of the prompt each time, so nothing
        # was ever read from the prompt cache again (23 of 24 turns in one real session).
        keep = max(1, self.max_history_turns // 2)
        self.messages = [self.messages[0], *self.messages[users[-keep]:]]
        self._compact_history()  # it is all written to the prompt cache anew: once, not again in a moment
        self._told_memory = ""
        self._force_full = True
        self._restate_task = True

    # ------------------------------------------------------------ plumbing

    def _pending_id(self) -> str:
        return f"a{self._counter + 1}"

    def _take_id(self) -> str:
        self._counter += 1
        return f"a{self._counter}"

    def _take_live_notes(self) -> list[str]:
        notes: list[str] = []
        q = self._notes_q
        while q is not None and not q.empty():
            ev = q.get_nowait()
            if ev.at_ms >= self.started_ms and ev.text not in notes:
                notes.append(ev.text)
        return notes[-4:]

    def _take_signals(self) -> list[tuple[CanvasSignal, Frame | None]]:
        if self.user_speaking:
            return []  # what they are saying comes first; these wait for its end
        out, self._signals = self._signals, []
        return out

    def _name_tags(self) -> str:
        """Which face carries which name tag, and where it is now: a picture alone does not say
        whose hand is whose."""
        if self._follower is None:
            return ""
        width = (self._screen() or (0, 0))[0] or 1
        tags = []
        for face, what in self._tags().values():
            r = self._follower.faces.get(face)
            if r is None:
                continue
            cx = (r.x + r.w / 2) / width
            side = "left" if cx < 0.4 else "right" if cx > 0.6 else "middle"
            tags.append(f"#{face} {what} (towards the {side}, at {r.x:.0f},{r.y:.0f}, {r.w:.0f} x {r.h:.0f})")
        return "; ".join(tags)

    def _take_later(self) -> list[str]:
        notes, self._later_notes = self._later_notes, []
        return notes

    def _take_steer(self) -> list[str]:
        notes, self._steer_notes = self._steer_notes, []
        return notes

    def _publish(self, event: Event) -> None:
        if self.bus is not None:
            self.bus.publish(event)

    def _mark(self, name: str, value_ms: float, **tags: Any) -> None:
        if self.latency is not None:
            with contextlib.suppress(Exception):
                self.latency.mark(name, value_ms, **tags)

    def _trace(self, **record: Any) -> None:
        if not self.trace_path:
            return
        try:
            with open(self.trace_path, "a", encoding="utf-8") as fh:
                hidden = record if self._trace_typed else _hide_typed(record)
                fh.write(json.dumps({"task_id": self.task_id, **hidden}, default=str) + "\n")
        except OSError as e:
            log.warning("trace write failed: %s", e)

    def _finish(self, state: str, message: str) -> TaskOutcome:
        if state == "needs_input" and self._unsaid:
            self._publish(AgentSaid(self._unsaid, self.task_id, is_question=True))
        if state == "done" and not message:
            self._learn_name()
        out = TaskOutcome(self.task_id, state, message, self.steps, self.started_ms, now_ms())
        self._publish(TaskStatus(self.task_id, state, message))
        self.outcome = out
        return out

    def _learn_name(self) -> None:
        """They asked to open something by a name the rules did not know, and opening one thing was all
        it took: keep the pair, so that the rules open it at once from now on."""
        apps = getattr(self.router, "apps", None)
        name = self.router.open_name(self._asked[0]) if apps is not None and len(self._asked) == 1 else None
        if name and len(self._did) == 1 and self._did[0].kind == ActionKind.OPEN and apps.find(name) is None:
            apps.learned.learn(name, self._did[0].text)

    async def _watch_bus(self) -> None:
        assert self._bus_q is not None
        while True:
            ev = await self._bus_q.get()
            if ev.at_ms < self.started_ms:
                continue  # left over from before this task
            if isinstance(ev, UserInterrupted):
                if ev.kind == "voice":
                    continue  # speech becomes steer(text) via the orchestrator; keep going
                if ev.kind == "mouse" and ev.detail in ("move", "scroll"):
                    continue  # looking round is not taking over: it cut off 5 of 7 stopped tasks (23 Dec)
                if self._teaching:
                    continue  # teaching: the user is meant to be clicking and typing
                if getattr(self.safety, "answer_by_hand", False) and getattr(self.safety, "needs_yes", False):
                    continue  # they are typing the answer to "OK to send it?"
                if getattr(self.safety, "counting", False):
                    continue  # it pauses the countdown, which waits for them
                how = f"{ev.kind} {ev.detail}".strip()
                self.request_stop(f"user took over ({how})" if how else "user took over")
                return
            if isinstance(ev, StopRequested):
                self.request_stop(f"stopped ({ev.reason})")
                return
            if isinstance(ev, OverlayReport):
                self._late_error(ev)

    def _late_error(self, ev: OverlayReport) -> None:
        """A canvas script failed after its report was waited for (in a timer, say): the
        countdown it was running is dead and no signal will come, so tell the planner now."""
        start, end = self._report_window
        if ev.kind != "error" or start <= ev.at_ms <= end or not self.follower.items.items:
            return  # (reported by _canvas itself, or nothing of ours is up)
        if ev.message == self._last_error[0] and ev.at_ms - self._last_error[1] < 5000:
            return
        self._last_error = (ev.message, ev.at_ms)
        self._signals.append((CanvasSignal(_SCRIPT_ERROR, json.dumps(ev.message[:300]), "", ev.name), None))
        self._nudge()

    def _unsubscribe(self) -> None:
        """EventBus has no unsubscribe(); drop our queue so a runner per task does not leak
        one queue per task. Uses bus.unsubscribe() if a later EventBus adds it."""
        q, self._bus_q = self._bus_q, None
        notes_q, self._notes_q = self._notes_q, None
        if notes_q is not None and self.bus is not None:
            for queues in getattr(self.bus, "_subs", {}).values():
                while notes_q in queues:
                    queues.remove(notes_q)
        if q is None or self.bus is None:
            return
        unsub = getattr(self.bus, "unsubscribe", None)
        if callable(unsub):
            unsub(q)
            return
        subs = getattr(self.bus, "_subs", None)
        if isinstance(subs, dict):
            for queues in subs.values():
                while q in queues:
                    queues.remove(q)
