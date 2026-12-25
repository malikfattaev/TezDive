"""Turns TezDive's events into overlay messages. Pure Python: the drawing lives in a separate
helper process (`mac/window.py`) and this module only decides what to show.

Messages (one JSON object per line to the helper):

    {"t": "strip", "state", "on", ...}               the strip, whole: what it says replaces what
                                                     it said before, so late ones can be skipped.
        none | listening                             nothing hangs down
        step: text                                   one line: what is being done
        hello | off | stopped: text, hold            one line for `hold` seconds
        answer: text, hold
        question: text, choices, ref, hold
        yes: title, rows [[label, text]], yes, no, ref
        took_over
        trouble: title, text, buttons [{"label", "do", "value"}], hold
        countdown: phase (counting | paused | done | cancelled), ref (the task), left, total,
                   what (in full), target [x, y, w, h] or null, hold (done, cancelled)
    {"t": "level", "v": 0.4}                         how loud the voice is: the flower follows it
    {"t": "mood", "mood": "hearing"}                 the flower's colour: idle | hearing | working
    {"t": "point", "x", "y", "press": true}          the second pointer goes there (screen points)
    {"t": "pose", "pose": "normal"}                  normal | hollow (you took over) | fallen
    {"t": "outline", "x","y","w","h"}                a brief line round what is being acted on
    {"t": "teach", "x","y","w","h", "text", "step"}  outline a control, say what to do, and wait
    {"t": "pointer", "on": false}                    it goes on pause, and comes back after it
    {"t": "teach_off"}
    {"t": "draw", "id", "shape", "x","y","w","h", "from", "points", "text", "colour"}
                                                     circle | box | arrow | underline | label |
                                                     line | highlight
    {"t": "draw_move", "id", "x","y","w","h"}        what it is attached to moved (a face)
    {"t": "draw_clear"[, "id"]}                      remove one drawing, or all
    {"t": "canvas", "id", "html"[, "x","y","w","h"]}  a widget of HTML/CSS/JS the planner wrote
    {"t": "canvas_js", "code"}                       run JavaScript in the canvas page
    {"t": "canvas_clear"[, "id"]}                    remove one widget, or all
    {"t": "hands_off", "n"}                          take the buttons away now, and say so
    {"t": "look", "dark", "reduce_motion", "contrast"}  for tests: instead of the Mac's settings
    {"t": "quit"}

The helper sends back {"t": "hotkey"} when the live-mode hotkey is pressed, {"t": "click", "do",
"value", "ref"} when a button of the strip is (do "toggle": the flower's play and pause; "go_now",
"cancel", "resume": a countdown's buttons, ref = its task), {"t": "hands_off", "n"} when the buttons are gone,
{"t": "canvas", "event": "ok" | "error", "name", "message"} after canvas content has run, {"t": "flower", "x","y","w","h"} when the flower has a new place, and
{"t": "signal", "name", "data", "state", "widget"} when a canvas page calls TezDive.signal().
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
from collections.abc import Callable
from typing import Any, Protocol

from ..core.events import (
    ActionFinished,
    ActionStarted,
    AgentSaid,
    AnswerReady,
    CanvasSignal,
    Countdown,
    Drawing,
    EventBus,
    HotkeyPressed,
    LiveState,
    NeedsConfirmation,
    OverlayReport,
    SpeechFinal,
    SpeechPartial,
    StripClicked,
    TaskStatus,
    Trouble,
    VoiceActivity,
    VoiceLevel,
)
from ..core.types import ActionKind, Point, Rect
from .strip import TO_ITSELF, Strip
from .wording import clip, describe

__all__ = ["OverlayBridge", "OverlayProcess", "describe"]

log = logging.getLogger("tezdive.overlay")

_PRESSES = (ActionKind.CLICK, ActionKind.DOUBLE_CLICK, ActionKind.RIGHT_CLICK, ActionKind.POINT)


def _box(b: Rect) -> dict[str, float]:
    return {"x": round(b.x, 1), "y": round(b.y, 1), "w": round(b.w, 1), "h": round(b.h, 1)}


class Sink(Protocol):
    def send(self, message: dict[str, Any]) -> None: ...


class OverlayBridge:
    """Subscribes to the bus and tells the overlay what to show."""

    def __init__(self, bus: EventBus, sink: Sink, *, stand_up_s: float = 2.5,
                 captions: bool = True, live: bool = False,
                 aloud: Callable[[], bool] = lambda: False) -> None:
        """`captions`: show each step on the strip; without it only what the
        person must see. `live`: live mode, where the strip's buttons are listened to.
        `aloud`: answers and questions are heard now, so they are not shown."""
        self.bus, self.sink = bus, sink
        self.stand_up_s = stand_up_s  # after a failure the pointer lies fallen this long
        self.live, self.aloud = live, aloud
        self.strip = Strip(self._later, steps=captions, buttons=live)
        self._sent: dict[str, Any] = {}  # the last strip message
        self._told = 0  # the last answer or question
        self._mood = "idle"  # the last one sent
        self._pointed = ""  # the countdown the pointer was sent to
        self._stand_up: asyncio.TimerHandle | None = None
        self._pose = "normal"
        self._paused: bool | None = None  # (None: not told yet)
        self._showing = False  # a teaching step is on screen
        self._taught = 0  # teaching steps in this task
        self._q = bus.subscribe(VoiceActivity, SpeechPartial, SpeechFinal, ActionStarted, ActionFinished, AgentSaid,
                                TaskStatus, NeedsConfirmation, LiveState, Drawing, Trouble, VoiceLevel,
                                Countdown)

    async def run(self) -> None:
        if self.live:
            self.strip.starting()
            self._flush()
        while True:
            self._handle(await self._q.get())
            while not self._q.empty():  # events come many times a second: send only where it ends up
                self._handle(self._q.get_nowait())
            self._flush()

    def handle(self, ev: Any) -> None:
        """One event -> zero or more messages (split out so tests can call it directly)."""
        self._handle(ev)
        self._flush()

    def _flush(self) -> None:
        msg = self.strip.message()
        if msg["state"] in ("answer", "question"):
            if msg["n"] != self._told:
                self._told = msg["n"]
                question = self.strip.question  # (shown as a title and buttons, and said whole)
                self.bus.publish(AnswerReady(question["said"] if question is not None else msg["text"]))
            if self.aloud():
                msg = {"t": "strip", "on": msg["on"], "state": "listening"}
        if msg != self._sent:
            self._sent = msg
            self.sink.send(msg)
        if self.strip.mood != self._mood:
            self._mood = self.strip.mood
            self.sink.send({"t": "mood", "mood": self._mood})

    def _later(self, seconds: float, what: Callable[[], None]) -> asyncio.TimerHandle | None:
        def then() -> None:
            what()
            self._flush()
        try:
            return asyncio.get_running_loop().call_later(seconds, then)
        except RuntimeError:
            return None

    def _handle(self, ev: Any) -> None:
        send = self.sink.send
        if isinstance(ev, VoiceLevel):
            send({"t": "level", "v": round(min(max(ev.level, 0.0), 1.0), 2)})
            return
        if isinstance(ev, Drawing):
            self._drawing(ev)
            return
        if isinstance(ev, AgentSaid) and self._showing:
            return  # the teaching step's tag already says it
        self.strip.handle(ev)
        if isinstance(ev, LiveState):
            if ev.state == "off":
                self._teach_off()
                send({"t": "draw_clear"})  # on pause only the flower stays on the screen
                self._set_pose("normal")
            if self._paused != (ev.state == "off"):
                self._paused = ev.state == "off"
                send({"t": "pointer", "on": not self._paused})
        elif isinstance(ev, ActionStarted):
            self._acting(ev)
        elif isinstance(ev, Countdown):
            # the pointer rests with its tip on the button it will press, once per countdown
            if ev.state == "counting" and ev.target is not None and self._pointed != ev.task_id:
                self._pointed = ev.task_id
                self._keep_pose()
                c = ev.target
                send({"t": "point", "x": round(c.x + c.w / 2, 1), "y": round(c.y + c.h / 2, 1), "press": False})
            elif ev.state in ("done", "cancelled"):
                self._pointed = ""
        elif isinstance(ev, ActionFinished):
            if ev.action.kind == ActionKind.SHOW:
                self._teach_off()
        elif isinstance(ev, TaskStatus):
            if ev.state == "running":
                self._keep_pose()
                self._set_pose("normal")
            elif ev.state == "stopped" and "user took over" in (ev.message or ""):
                self._keep_pose()
                self._set_pose("hollow")  # it stays where it stopped until they say "carry on"
            elif ev.state != "waiting_confirmation":
                # it stays on the screen, where it finished
                self._keep_pose()
                self._set_pose("fallen" if ev.state == "failed" else "normal")
                if ev.state == "failed":
                    self._stand_up = self._later(self.stand_up_s, lambda: self._set_pose("normal"))
                self._taught = 0

    def _acting(self, ev: ActionStarted) -> None:
        send, kind = self.sink.send, ev.action.kind
        if kind == ActionKind.SHOW:
            # teaching: outline the control and keep it outlined until the user has acted
            self._keep_pose()
            self._taught += 1
            self._showing = True
            place = ev.bounds or (Rect(ev.point.x, ev.point.y, 0, 0) if ev.point is not None else None)
            send({"t": "teach", **(_box(place) if place is not None else {}), "text": clip(ev.action.text, 160),
                  "step": self._taught})
            return
        if kind in TO_ITSELF:
            return
        self._keep_pose()
        self._set_pose("normal")
        # (no outline box round the target: the pointer shows it, and on a page still loading the
        # box framed an empty patch, 16 Dec; teaching keeps its outline)
        if ev.point is not None:
            send({"t": "point", "x": round(ev.point.x, 1), "y": round(ev.point.y, 1), "press": kind in _PRESSES})

    def _teach_off(self) -> None:
        if self._showing:
            self._showing = False
            self.sink.send({"t": "teach_off"})

    def _set_pose(self, pose: str) -> None:
        if pose != self._pose:
            self._pose = pose
            self.sink.send({"t": "pose", "pose": pose})

    def _drawing(self, ev: Drawing) -> None:
        """Drawings were asked for by the user, so they are never filtered like captions."""
        if ev.op == "clear":
            self.sink.send({"t": "draw_clear", "id": ev.id} if ev.id else {"t": "draw_clear"})
            if not ev.id and self._showing:  # a teaching outline counts as "everything" too
                self._teach_off()
            return
        if ev.op == "canvas":  # content the planner wrote, sent whole
            msg = {"t": "canvas", "id": ev.id or "main", "html": ev.text}
            if ev.bounds is not None:
                c = ev.bounds
                msg.update(x=round(c.x, 1), y=round(c.y, 1), w=round(c.w, 1), h=round(c.h, 1))
            self.sink.send(msg)
            return
        if ev.op == "canvas_js":
            self.sink.send({"t": "canvas_js", "code": ev.text})
            return
        if ev.op == "canvas_clear":
            self.sink.send({"t": "canvas_clear", "id": ev.id})
            return
        b = ev.bounds
        if ev.op == "move":
            if b is not None:
                self.sink.send({"t": "draw_move", "id": ev.id, "x": round(b.x, 1), "y": round(b.y, 1),
                                "w": round(b.w, 1), "h": round(b.h, 1)})
            return
        msg: dict[str, Any] = {"t": "draw", "id": ev.id, "shape": ev.shape, "text": clip(ev.text, 80),
                               "colour": ev.colour}
        if b is not None:
            msg.update(x=round(b.x, 1), y=round(b.y, 1), w=round(b.w, 1), h=round(b.h, 1))
        if ev.start is not None:
            msg["from"] = [round(ev.start.x, 1), round(ev.start.y, 1)]
        if ev.points:
            msg["points"] = [[round(pt.x, 1), round(pt.y, 1)] for pt in ev.points]
        self.sink.send(msg)

    def _keep_pose(self) -> None:
        if self._stand_up is not None:
            self._stand_up.cancel()
            self._stand_up = None


class OverlayProcess:
    """Runs the drawing helper as a child process and talks to it over its stdin/stdout."""

    def __init__(self, bus: EventBus | None = None, *, argv: list[str] | None = None,
                 on_message: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.bus = bus
        self.argv = argv or [sys.executable, "-m", "tezdive.overlay.mac.window"]
        self.on_message = on_message
        self.proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._clears: dict[int, asyncio.Future[None]] = {}
        self._flower: Rect | None = None

    def is_flower(self, x: float, y: float) -> bool:
        return self._flower is not None and self._flower.contains(Point(x, y))

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc is not None else None

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        self._reader = asyncio.create_task(self._read())

    def send(self, message: dict[str, Any]) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            return
        try:
            proc.stdin.write((json.dumps(message) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError, RuntimeError):
            log.debug("overlay helper is gone")

    async def clear(self, timeout_s: float = 0.2) -> None:
        """Take the strip's buttons off the screen and wait until they are, so that they do not
        catch a click that TezDive is about to make."""
        if self.proc is None or self.proc.returncode is not None:
            return
        n = max(self._clears, default=0) + 1
        done = self._clears[n] = asyncio.get_running_loop().create_future()
        self.send({"t": "hands_off", "n": n})
        try:
            await asyncio.wait_for(done, timeout_s)
        except TimeoutError:
            log.warning("the overlay did not answer in %.0f ms", timeout_s * 1000)
        finally:
            self._clears.pop(n, None)

    async def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        async for raw in self.proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if self.on_message is not None:
                self.on_message(msg)
            if msg.get("t") == "hotkey" and self.bus is not None:
                self.bus.publish(HotkeyPressed(str(msg.get("name") or "toggle")))
            elif msg.get("t") == "click" and self.bus is not None:
                self.bus.publish(StripClicked(str(msg.get("do") or ""), str(msg.get("value") or ""),
                                              str(msg.get("ref") or "")))
            elif msg.get("t") == "flower":
                self._flower = Rect(*(float(msg[k]) for k in "xywh"))
            elif msg.get("t") == "hands_off":
                waiting = self._clears.get(int(msg.get("n") or 0))
                if waiting is not None and not waiting.done():
                    waiting.set_result(None)
            elif msg.get("t") == "canvas" and self.bus is not None:
                self.bus.publish(OverlayReport(str(msg.get("event") or ""), str(msg.get("name") or ""),
                                               str(msg.get("message") or "")))
            elif msg.get("t") == "signal" and self.bus is not None:
                self.bus.publish(CanvasSignal(str(msg.get("name") or "signal"), str(msg.get("data") or ""),
                                              str(msg.get("state") or ""), str(msg.get("widget") or "")))

    async def stop(self) -> None:
        proc, self.proc = self.proc, None
        if self._reader is not None:
            self._reader.cancel()
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(Exception):
            assert proc.stdin is not None
            proc.stdin.write(b'{"t": "quit"}\n')
            proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 2.0)
        except TimeoutError:
            proc.kill()
