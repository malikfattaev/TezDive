"""The conductor: what the user says goes to the planner, which decides what it means, except for the few things
that must work at once and without a model:

    "stop"               -> stop now
    "yes" / "no"         -> answer a question that waits for a yes
    buttons and signals  -> the same for what is clicked, and for what a canvas page tells

It only talks to the agent through `AgentControl`-style methods and to the user through
`AgentSaid` events, so it can be tested with fakes.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..core import russian as ru
from ..core.called import unaddressed
from ..core.events import (
    ActionStarted,
    AgentSaid,
    CanvasSignal,
    Drawing,
    EventBus,
    NeedsConfirmation,
    StripClicked,
    TaskStatus,
)
from ..decide.runner import is_stop_phrase
from ..safety.answer import Question

log = logging.getLogger("tezdive.live")

_NO = {"no", "nope", "dont", "do not", "cancel", "no dont", "not now", "no thanks", "deny",
       "nahi", "nahin", "mat bhejo", "nahi mat bhejo", "ruko", "rehne do", "band karo", "chhodo"} | ru.NO
_LISTEN_NO_MORE = re.compile(r"^(?:(?:ok|okay|now|please|thanks|you can) )*(?:stop listening|go to sleep)(?: (?:to me|now|please|thanks))*$")


def normalise(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", unaddressed(text).lower().replace("ё", "е")).split())


def listen_no_more(text: str) -> bool:
    """They want it to stop listening ("хватит слушать"), not only to stop what it is doing."""
    words = normalise(text)
    return bool(ru.LISTEN_NO_MORE.match(words) or _LISTEN_NO_MORE.match(words))


class Conductor:
    def __init__(self, agent: Any, bus: EventBus, *, safety: Any = None) -> None:
        """`safety` needs approve() / cancel() for spoken yes / no."""
        self.agent, self.bus, self.safety = agent, bus, safety
        self._confirming = False
        self._question = Question()  # what has been said about it, when `safety` does not keep that
        self._paused = False  # the user took over
        self._asked_by = ""  # the task whose question is waiting
        self._canvases: set[str] = set()  # canvas widgets on the overlay now
        self._signals_on = False  # a canvas may wake TezDive (not after a stop, nor once cleared)
        self._signal_ms = float("-inf")  # when the last signal was passed on
        self.signal_gap_ms = 1000.0  # at most one a second; faster ones are dropped
        self._q = bus.subscribe(TaskStatus, ActionStarted, NeedsConfirmation, Drawing, StripClicked, CanvasSignal)

    # ------------------------------------------------------------ what TezDive is doing
    async def watch(self) -> None:
        """Follow task events (run as a background task)."""
        while True:
            await self.on_event(await self._q.get())

    async def on_event(self, ev: Any) -> None:
        if isinstance(ev, NeedsConfirmation):
            self._confirming, self._question = True, Question((), ev.at_ms)
        elif isinstance(ev, StripClicked):
            await self.clicked(ev)
        elif isinstance(ev, CanvasSignal):
            await self.signalled(ev)
        elif isinstance(ev, Drawing):
            if ev.op == "canvas":
                self._canvases.add(ev.id)
                self._signals_on = True
            elif ev.op == "canvas_js":
                self._signals_on = bool(self._canvases)
            elif ev.op == "canvas_clear" and ev.id:
                self._canvases.discard(ev.id)
            elif ev.op in ("clear", "canvas_clear") and not ev.id:  # everything
                self._canvases.clear()
            if not self._canvases:
                self._signals_on = False
        elif isinstance(ev, ActionStarted):
            self._confirming = False
        elif isinstance(ev, TaskStatus):
            self._confirming = ev.state == "waiting_confirmation"
            if self._confirming:
                self._question = Question((), ev.at_ms)
            self._asked_by = ev.task_id if ev.state == "needs_input" else ""
            if ev.state in ("done", "failed", "stopped", "needs_input"):
                self._signals_on = False  # nobody is there to answer a canvas any more
            self._paused = ev.state == "stopped" and "user took over" in (ev.message or "")

    async def signalled(self, ev: CanvasSignal) -> str:
        """A canvas page called TezDive.signal(): a turn for the task that made it, unless the
        canvas is gone, TezDive was stopped, or it signals faster than once a second. Returns
        what was done (for logs and tests)."""
        if not self._signals_on or ev.widget and ev.widget not in self._canvases:
            done = "dropped: no canvas to answer"
        elif ev.at_ms - self._signal_ms < self.signal_gap_ms:
            done = "dropped: too soon after the last"
        elif await self.agent.signal(ev):
            self._signal_ms = ev.at_ms
            done = "passed on"
        else:
            done = "dropped: nothing running"
        log.info("canvas signal %r -> %s", ev.name, done)
        return done

    async def clicked(self, ev: StripClicked) -> str:
        """A button of the strip: the same as saying it, but only for what it was shown for."""
        done = ""
        if ev.do in ("yes", "no", "go_now", "cancel", "resume"):  # (the last three: the countdown's ring)
            if self.safety is not None and ev.ref and ev.ref == str(getattr(self.safety, "asking", 0)):
                if ev.do == "resume":
                    done = "resume" if self.safety.resume() else ""
                else:
                    yes = ev.do in ("yes", "go_now")
                    (self.safety.approve if yes else self.safety.cancel)()
                    self._confirming = False
                    done = "approve" if yes else "deny"
        elif ev.do == "carry_on":
            if self._paused:
                self._paused = False
                await self.agent.resume()
                done = "continue"
        elif ev.do == "choose":
            if self._asked_by and ev.ref == self._asked_by:
                done = await self.hear(ev.value)
        elif ev.do == "say" and not self.agent.running_instruction() and not self._confirming:
            done = await self.hear(ev.value)
        if not done and self._counting():
            self.safety.pause("")  # a hand on the overlay: wait for it
        log.info("clicked %s -> %s", ev.do, done or "too late")
        return done

    # ------------------------------------------------------------ what the user is saying
    def speaking(self, on: bool) -> None:
        """Called as words come in and when the utterance is over."""
        self.agent.set_speaking(on)

    def _counting(self) -> bool:
        """A countdown to a risky action is under way (see safety/gate.py)."""
        return self.safety is not None and bool(getattr(self.safety, "counting", False))

    def _asking(self) -> Question | None:
        """The question that waits for a yes."""
        if self.safety is None:
            return None
        return getattr(self.safety, "question", None) or (self._question if self._confirming else None)

    def overheard(self, utterance: int, text: str) -> None:
        """Words of this utterance have come in."""
        if (question := self._asking()) is not None:
            question.overheard(utterance, text)
        if text.strip() and self._counting():
            self.safety.pause(text)  # any speech stops the count until a go word

    async def hear(self, text: str, *, began_ms: float | None = None, utterance: int | None = None) -> str:
        """Act on one finished utterance. Returns what became of it (for logs and tests). `began_ms`: when they
        began to say it (default: just now)."""
        text = text.strip()
        decision = await self._answer(text, began_ms, utterance)
        if not decision and is_stop_phrase(text):
            self._signals_on = False
            await self.agent.stop()
            self.bus.publish(Drawing("canvas_js", text="TezDive.halt && TezDive.halt()"))  # its timers too
            self.bus.publish(AgentSaid("Stopped."))
            decision = "stop"
        if not decision:
            decision = "added" if self.agent.running_instruction() else "start"
            await self.agent.add(text)
        log.info("heard %r -> %s", text, decision)
        return decision

    async def _answer(self, text: str, began_ms: float | None, utterance: int | None) -> str:
        """What this means for the question that waits for a yes, when it decides all there is to
        do about it. A refusal that says more ("no, to Bob") also goes on to the planner."""
        question = self._asking()
        if question is None:
            return ""
        if self._counting():
            go = question.go(text, began_ms)
            means = {"go": "yes"}.get(go, go)
            if not means:
                self.safety.pause(text)  # (and the words go on to be acted on as usual)
        else:
            means = question.answer(text, utterance, began_ms)
        if means == "no":
            self.safety.cancel()  # it must not stay waiting, or the next "okay" would approve it
            self._confirming = False
            return "deny" if normalise(text) in _NO else ""
        if means == "unclear":
            return "ignore"  # not a yes to this question
        if not means:
            return ""
        await self.agent.clear_strip()  # its buttons must not be in the way of the click this allows
        if self._asking() is not question:
            return "ignore"  # answered already (by a click meanwhile)
        self.safety.approve()
        self._confirming = False
        return "approve"
