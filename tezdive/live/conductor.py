"""The conductor: decides what each thing the user says means while TezDive may be working.

    nothing running      -> start a task (no model call)
    "stop", "never mind" -> stop now (no model call)
    "continue"           -> carry on after the user took over (no model call)
    "yes" / "no"         -> answer a pending confirmation (no model call)
    a task is running    -> ask a fast model: is this a change to the task, a second request to
                            queue, a question to answer, or not for us?

It only talks to the agent through `AgentControl`-style methods and to the user through
`AgentSaid` events, so it can be tested with fakes.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ..brain.memory import looks_secret
from ..core import rules
from ..core import russian as ru
from ..core.called import addressed, unaddressed
from ..core.events import (
    ActionStarted,
    AgentSaid,
    CanvasSignal,
    CaughtUp,
    Drawing,
    EventBus,
    LiveNote,
    NeedsConfirmation,
    StepHeard,
    StripClicked,
    TaskStatus,
)
from ..core.interfaces import ChatMessage, Planner
from ..core.types import SOUND, Action, ActionKind, now_ms
from ..decide.router import moves_in
from ..decide.runner import ALSO, is_stop_phrase
from ..overlay.bridge import describe
from ..overlay.wording import choices_in
from ..safety.answer import Question
from .clauses import is_command, needs_context, talks_about_it, tidy

log = logging.getLogger("tezdive.live")

_NO = {"no", "nope", "dont", "do not", "cancel", "no dont", "not now", "no thanks", "deny",
       "nahi", "nahin", "mat bhejo", "nahi mat bhejo", "ruko", "rehne do", "band karo", "chhodo"} | ru.NO
_CONTINUE = {"continue", "carry on", "go on", "resume", "keep going", "go ahead", "continue please"} | ru.CONTINUE
# What speech recognisers write for silence, breathing or background noise.
_NOISE = {"", "you", "thank you", "thanks", "thanks for watching", "bye", "okay", "ok", "hmm", "um",
          "uh", "so", "the", "i", "oh", "and", "but", "well", "like", "then", "also", "or", "hi",
          "hello", "hey", "and then", "and also", "so yeah", "yeah", "please", "now", "for me"} | ru.NOISE
# Remarks that are not requests: "looks good", "yeah, interesting", "oh nice". Each used to
# cost a model call and hold up the next real request.
_ACK_WORDS = {
    "oh", "ah", "yeah", "yep", "yes", "ok", "okay", "alright", "right", "good", "great", "nice", "cool",
    "perfect", "awesome", "amazing", "excellent", "interesting", "fine", "wow", "lovely", "super",
    "looks", "look", "sounds", "seems", "this", "that", "it", "its", "thats", "is", "so", "very",
    "really", "pretty", "well", "done", "thanks", "thank", "you", "got", "i", "see", "hmm", "cheers",
} | ru.ACK_WORDS
_ACK_CORE = {"good", "great", "nice", "cool", "perfect", "awesome", "amazing", "excellent", "interesting",
             "fine", "wow", "lovely", "super", "thanks", "thank", "see", "alright", "done"} | ru.ACK_CORE
# keys that only move about: page and scroll ends, back and forward, tabs, zoom
_HARMLESS_KEYS = {"pageup", "pagedown", "cmd+up", "cmd+down", "ctrl+home", "ctrl+end",
                  "ctrl+tab", "ctrl+shift+tab", "cmd+=", "cmd+-", "ctrl+=", "ctrl+-"}
_HEAVY_KEY = re.compile(r"(?:^|\+)(?:enter|delete|backspace|w|q|x)$")
# Words without which an unfinished request has nothing in it that may be done early, and the
# beginnings of requests whose words are for someone else ("type open the door").
_EARLY = re.compile(
    r"\b(?:open|start|launch|visit|play|go|take|bring|show|find|search|look|google|put|place|move|arrange|split|switch|"
    r"tabs?|windows?|side|scroll|maps?|left|right|top|bottom|website|page|" + ru.EARLY + r")\b", re.IGNORECASE)
_DICTATED = re.compile(r"(?:type|write|dictate|say|reply|tell|send|message|text|email|mail|post|note|ask|" + ru.DICTATED + r")\b", re.IGNORECASE)
_TURNS_BACK = re.compile(r"[,.;]\s+(?:no|wait|stop|actually|don'?t|not|sorry)\b", re.IGNORECASE)
_MOST_WHOLES = 2
_TALKING_MS = 45_000  # after a request that led to something, what is said is likely to be about it
_LISTEN_NO_MORE = re.compile(r"^(?:(?:ok|okay|now|please|thanks|you can) )*(?:stop listening|go to sleep)(?: (?:to me|now|please|thanks))*$")
_BRACKETED = re.compile(r"^\s*[\[(][^\])]*[\])]\s*$")  # [BLANK_AUDIO], (music)

TALKER_SYSTEM = """\
You are the dispatcher of a voice assistant that is operating the user's computer right now. \
The user just said something while a task is running. Decide what it means and reply with \
EXACTLY ONE line, starting with one of these words:

change <the new instruction>   the user is correcting or adding to the task that is running
queue <a new task>             a separate request to do after the current task
answer <one short sentence>    a question you can answer from the information below
stop                           the user wants everything to stop
ignore                         not addressed to the assistant (talking to someone else, noise)

Write the instruction or answer in plain words. No quotes, no explanations, one line only."""


def normalise(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", unaddressed(text).lower().replace("ё", "е")).split())


def listen_no_more(text: str) -> bool:
    """They want it to stop listening ("хватит слушать"), not only to stop what it is doing."""
    words = normalise(text)
    return bool(ru.LISTEN_NO_MORE.match(words) or _LISTEN_NO_MORE.match(words))


def is_noise(text: str) -> bool:
    """True for recogniser artefacts that should never start a task."""
    return bool(_BRACKETED.match(text)) or normalise(text) in _NOISE


def is_remark(text: str) -> bool:
    """True for a short comment that asks for nothing ("oh, good, looks good")."""
    words = normalise(text).split()
    return 0 < len(words) <= 7 and all(w in _ACK_WORDS for w in words) and any(w in _ACK_CORE for w in words)


_CORRECTION = re.compile(
    r"^(?:no|nope|not|wait|hold on|hang on|actually|sorry|instead|wrong|dont|do not|cancel|undo|never mind|"
    r"thats wrong|thats not|i said|i meant|i mean)\b|\b(?:instead|wrong|not that|not this|i said|i meant)\b"
)


def is_correction(text: str) -> bool:
    """True when the user is redirecting what is being done now, which should interrupt it."""
    words = normalise(text)
    return bool(_CORRECTION.search(words) or ru.CORRECTION.search(words))


_DISMISS = re.compile(
    r"^(?:(?:got it|i got it|understood|ok|okay|alright|all right|thanks|thank you|great|perfect|good|cool|"
    r"nice|yes|yeah|now|and|so|please) )*"
    r"(?:(?:you can|can you|could you|please|now|just|i said|i asked you to|i told you to|i said to) )*"
    r"(?:remove|close|clear|hide|erase|dismiss|stop showing|get rid of|turn off|take off|take away|clean up|wipe|"
    r"take (?:it|that|this|them|everything) (?:off|away|down))"
    r"(?: (?:it|that|this|them|those|these|all|everything|off|away|of|(?:the |my |your |all the |this |that )?"
    r"(?:tags?|labels?|name tags?|names?|drawings?|marks?|highlights?|outlines?|overlays?|arrows?|circles?|"
    r"box(?:es)?|lines?|timers?|countdown|scores?|score ?card|games?|canvas|captions?|text|steps?|pointer)))*"
    r"(?: (?:now|please|already|(?:(?:from|off|on) )?(?:the|my) screen))*$"
)
_GOT_IT = re.compile(
    r"^(?:(?:ok|okay|yes|yeah|oh|ah|alright|great) )*(?:(?:got it|i got it|understood|i understand|"
    r"thats enough|that is enough|i can do it|i know how) ?)+(?:(?:now|thanks|thank you) ?)*$"
)


def is_dismissal(text: str) -> bool:
    """True for "take that off the screen" in any of the ways people say it. Only meaningful
    while something of TezDive's is on the overlay; "close this window" is not one."""
    words = normalise(text)
    if ru.DISMISS.match(words):
        return True
    if not _DISMISS.match(words):
        return False
    # "close" or "remove" alone could mean anything; "clear it", "take that off" could not
    return not re.fullmatch(r"(?:.* )?(?:remove|close|clear|hide|erase|turn off|take off|take away|wipe|clean up)", words)


def is_got_it(text: str) -> bool:
    """True when the user says they can manage from here (ends a teaching walkthrough)."""
    return bool(_GOT_IT.match(normalise(text)) or ru.GOT_IT.match(normalise(text)))


def closest_choice(said: str, choices: list[str]) -> str | None:
    """The choice a short answer meant ("Oscar" -> "Oskar"), when exactly one is clearly the
    closest; None when it names one already, is not short, or is not clearly closer to one."""
    words = normalise(said)
    if not words or len(words.split()) > 3 or len(choices) < 2:
        return None
    names = [normalise(c) for c in choices]
    if any(words == n or re.search(rf"\b{re.escape(words)}\b", n) for n in names):
        return None  # it says which already
    def score(name: str) -> float:
        parts = [name, *(w for w in name.split() if len(w) >= 3)]
        return max(difflib.SequenceMatcher(None, words, p).ratio() for p in parts)
    ranked = sorted(((score(n), c) for n, c in zip(names, choices, strict=True)), reverse=True)
    if ranked[0][0] >= 0.6 and ranked[0][0] - ranked[1][0] >= 0.15:
        return ranked[0][1]
    return None


def parse_decision(line: str) -> tuple[str, str]:
    """('change' | 'queue' | 'answer' | 'stop' | 'ignore', argument) from the talker's reply."""
    for raw in line.splitlines():
        s = raw.strip().strip("`").strip()
        if not s:
            continue
        word, _, rest = s.partition(" ")
        word = word.lower().rstrip(":")
        if word in ("change", "queue", "answer", "stop", "ignore"):
            return word, rest.strip().strip('"').strip()
    return "", ""


_INVITES_MOVES = re.compile(r"\b(?:arrow|which way|direction|swipe|your move|2048|game)\b", re.IGNORECASE)


Words = tuple[int, int, int]  # utterance, first word, one past the last word


@dataclass
class _Step:
    """A step of what was said, so the overlay can mark its words while it is done."""

    id: int
    words: Words
    state: str = "plain"  # plain | waiting | now | done
    text: str = ""  # as it stands in the queue, while it waits
    since_ms: float = 0.0
    draft: bool = False  # still being spoken
    shown: list[tuple[str, int]] = field(default_factory=list)  # draft: each text the planner saw, up to which word
    acted: bool = False  # draft: something was done about it


class Conductor:
    def __init__(
        self,
        agent: Any,  # AgentControl plus resume()/running_instruction(), see tezdive/agent.py
        bus: EventBus,
        *,
        talker: Planner | None = None,
        safety: Any = None,  # needs approve() / cancel() for spoken yes / no
        max_queue: int = 12,
        talker_timeout_s: float = 6.0,
        apps: Iterable[str] = (),  # names of installed apps: opening one need not wait
        own_words: rules.Rules | None = None,  # what the user's own words stand for
    ) -> None:
        self._known = {a.lower() for a in apps}
        self.agent, self.bus, self.talker, self.safety = agent, bus, talker, safety
        self.queue: deque[str] = deque(maxlen=max_queue)
        self.talker_timeout_s = talker_timeout_s
        self.rules = own_words or rules.Rules()
        self.decisions: list[tuple[str, str, str]] = []  # (heard, decision, argument) for logs
        self._turned = False  # they have corrected themselves in it: said to the planner once
        self.drafting = False  # the planner has been shown words of the step being spoken
        self._wholes = 0  # times in this utterance that it was shown them as all of it
        self._guessed = False  # only because they paused: nothing in them could be done early
        self._confirming = False
        self._question = Question()  # what has been said about it, when `safety` does not keep that
        self._paused = False
        self._asked = False  # the agent asked something and is waiting for the answer
        self._recent_steps: deque[str] = deque(maxlen=6)
        self._notes: deque[str] = deque(maxlen=6)
        self._last_end_ms = float("-inf")  # when a task last ended: a conversation is going on
        self._arrows_ms = 0.0  # when an arrow key was last pressed, by the user's words or the planner
        self._task_arrows = False  # the running task has pressed arrow keys
        self._marks = 0  # drawings and canvas widgets on the overlay
        self._guiding = False  # the running task is teaching, step by step
        self._steps: list[_Step] = []
        self._step_ids = 0
        self._drafted = ""  # the unfinished words last shown to the planner
        self._done_to = (-1, 0)  # utterance, word: the part of a draft that is done
        self._came_of_it = False  # the running task has done or said something
        self._useful_end_ms = float("-inf")  # when a task that did or said something ended
        self._ended = ""  # the task that ended last (its end is announced twice)
        self._asked_by = ""  # the task whose question is waiting
        self._canvases: set[str] = set()  # canvas widgets on the overlay now
        self._signals_on = False  # a canvas may wake TezDive (not after a stop, nor once cleared)
        self._signal_ms = float("-inf")  # when the last signal was passed on
        self.signal_gap_ms = 1000.0  # at most one a second; faster ones are dropped
        self._choices: list[str] = []  # what the agent's waiting question offered
        self._q = bus.subscribe(TaskStatus, ActionStarted, NeedsConfirmation, LiveNote, Drawing, CaughtUp,
                                StripClicked, AgentSaid, CanvasSignal)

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
        elif isinstance(ev, AgentSaid):
            self._came_of_it = True
            if ev.is_question:
                self._choices = list(ev.choices) or choices_in(ev.text)[1]
        elif isinstance(ev, CaughtUp):
            self._settle("done", ev.at_ms)
            self._part_done(ev)
        elif isinstance(ev, CanvasSignal):
            await self.signalled(ev)
        elif isinstance(ev, Drawing):
            if ev.op in ("add", "canvas"):
                self._marks += 1
            elif ev.op in ("clear", "canvas_clear"):
                self._marks = 0 if not ev.id else max(0, self._marks - 1)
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
            if ev.action.kind not in (ActionKind.WAIT, ActionKind.IGNORE):
                self._came_of_it = True
            if ev.action.kind not in (ActionKind.WAIT, ActionKind.IGNORE, ActionKind.SAY):
                for s in self._steps:
                    s.acted = s.acted or s.draft
            if ev.action.kind == ActionKind.SHOW:
                self._guiding = True
            if ev.action.kind == ActionKind.KEY and ev.action.text in ("left", "right", "up", "down"):
                self._arrows_ms, self._task_arrows = now_ms(), True
            step = describe(ev.action, ev.label)
            if step:
                self._recent_steps.append(step)
        elif isinstance(ev, LiveNote):
            self._notes.append(ev.text)
        elif isinstance(ev, TaskStatus):
            self._guiding = False
            self._task_arrows = False
            if _INVITES_MOVES.search(ev.message or ""):
                self._arrows_ms = now_ms()
            if ev.state in ("running", "done", "failed", "stopped"):
                self._asked, self._choices = False, []
            elif ev.state == "needs_input":
                self._asked, self._asked_by = True, ev.task_id
            if ev.state == "running":
                self._paused = False
                self._confirming = False
            elif ev.state == "waiting_confirmation":
                self._confirming, self._question = True, Question((), ev.at_ms)
            if ev.state in ("done", "failed", "stopped", "needs_input"):
                self._signals_on = False  # nobody is there to answer a canvas any more
            if ev.state == "armed":  # waiting for a canvas or for words: what waits can go to it now
                self._last_end_ms = now_ms()
                if self.queue:
                    self._recent_steps.clear()
                    await self.agent.steer(self.queue.popleft())
            elif ev.state in ("done", "failed", "stopped", "needs_input"):
                if ev.state in ("failed", "stopped"):
                    self.queue.clear()  # don't plough on
                if ev.state != "needs_input" and ev.task_id != self._ended:
                    self._settle("done" if ev.state == "done" else "plain", ev.at_ms, drafts=True)
                    self._ended = ev.task_id
                    # ("ignore" ends a task with nothing done or said: they are talking to somebody else)
                    self._useful_end_ms = now_ms() if (
                        self._came_of_it or ev.state == "failed" or ev.state == "done" and ev.message) else float("-inf")
                    self._came_of_it = False
                self._last_end_ms = now_ms()
                self._confirming = False
                self._paused = ev.state == "stopped" and "user took over" in (ev.message or "")
                if ev.state == "needs_input":
                    pass  # the steps behind the question wait for its answer
                elif ev.state != "done":
                    self.queue.clear()  # a step failed or was stopped: don't plough on
                elif not self._busy():
                    await self._start_next()

    async def signalled(self, ev: CanvasSignal) -> str:
        """A canvas page called TezDive.signal(): a turn for the task that made it, unless the
        canvas is gone, TezDive was stopped, or it signals faster than once a second. Returns
        what was done (for logs and tests)."""
        if not self._signals_on or ev.widget and ev.widget not in self._canvases:
            done = "dropped: no canvas to answer"
        elif ev.at_ms - self._signal_ms < self.signal_gap_ms:
            done = "dropped: too soon after the last"
        else:
            tell = getattr(self.agent, "signal", None)
            ok = tell is not None and await tell(ev)
            if ok:
                self._signal_ms = ev.at_ms
            done = "passed on" if ok else "dropped: nothing running"
        log.info("canvas signal %r -> %s", ev.name, done)
        return done

    async def _start_next(self) -> None:
        if self.queue and not self._busy():
            self._recent_steps.clear()
            text = self.queue.popleft()
            await self.agent.start_task(text)
            waiting = next((s for s in self._steps if s.state == "waiting" and s.text == text), None)
            if waiting is not None:
                self._mark(waiting, "now")

    # ------------------------------------------------------------ whose words are being worked on
    def _mark(self, step: _Step, state: str) -> None:
        step.state, step.since_ms = state, now_ms()
        self.bus.publish(StepHeard(*step.words[:1], step.id, *step.words[1:], state))

    def _step_for(self, words: Words) -> _Step:
        """The step these words belong to: the one being drafted, now said in full, or a new one."""
        if words[0] == self._done_to[0] and words[1] < self._done_to[1] < words[2]:
            words = (words[0], self._done_to[1], words[2])  # the first part is done already
        for s in reversed(self._steps):
            if s.draft and s.words[0] == words[0] and s.words[1] < words[2]:
                s.words = words
                return s
        self._step_ids += 1
        self._steps = [s for s in self._steps[-30:] if s.state != "done"]
        self._steps.append(_Step(self._step_ids, words))
        return self._steps[-1]

    def drafted(self, words: Words) -> None:
        """The planner has been shown these words of a step that is still being spoken."""
        step = self._step_for(words)
        step.draft = True
        step.shown.append((self._drafted, words[2]))
        self._mark(step, "now")

    def moved(self, utterance: int, old: tuple[int, int], new: tuple[int, int] | None) -> None:
        """The recogniser rewrote its words: the step it was given at `old` stands at `new`, or
        its words are handed out again (None), and the mark belongs to that step."""
        for s in self._steps:
            if s.words == (utterance, *old):
                if new is None:
                    self._mark(s, "plain")
                    self._steps.remove(s)
                else:
                    s.words = (utterance, *new)
                    self.bus.publish(StepHeard(utterance, s.id, *new, s.state))
                return

    def _part_done(self, ev: CaughtUp) -> None:
        """"In the first tab open the map. In the second...": the planner has opened the map, and
        nothing else it was shown is left to do. Those words are done though the step goes on."""
        for s in [s for s in self._steps if s.draft and s.acted and not ev.held]:
            upto = next((last for text, last in reversed(s.shown) if text == ev.shown), 0)
            if upto <= s.words[1]:
                continue
            rest, shown = (s.words[0], upto, s.words[2]), [x for x in s.shown if x[1] > upto]
            s.words, s.draft = (*s.words[:2], upto), False
            self._mark(s, "done")
            self._done_to = (s.words[0], upto)
            if rest[1] < rest[2]:
                more = self._step_for(rest)
                more.draft, more.shown = True, shown
                self._mark(more, "now")

    def _picked_up(self, words: Words | None, decision: str, arg: str) -> None:
        """A step was said to its end and this was decided about it."""
        if words is None or words[0] == self._done_to[0] and words[2] <= self._done_to[1]:
            return
        step = self._step_for(words)
        was, step.draft, step.text = step.state, False, ""
        if decision in ("start", "move", "told", "added", "change"):
            self._mark(step, "now")
        elif decision in ("next", "queue"):
            step.text = arg
            self._mark(step, "waiting")
        elif decision in ("dismiss", "approve", "continue", "did"):
            self._mark(step, "done")
        elif was != "plain":
            self._mark(step, "plain")

    def _settle(self, state: str, at_ms: float, *, drafts: bool = False) -> None:
        """Everything picked up before `at_ms` is done, or was given up. A draft still open when
        the task ends was never heard to its end: done only if something was done about it."""
        for s in self._steps:
            if s.state == "now" and s.since_ms <= at_ms and (drafts or not s.draft) \
                    or s.state == "waiting" and state == "plain" and not self.queue:
                self._mark(s, state if s.acted or not s.draft else "plain")

    async def clicked(self, ev: StripClicked) -> str:
        """A button of the strip: the same as saying it, but only for what it was shown for."""
        done = ""
        if ev.do in ("yes", "no"):
            if self.safety is not None and ev.ref and ev.ref == str(getattr(self.safety, "asking", 0)):
                (self.safety.approve if ev.do == "yes" else self.safety.cancel)()
                self._confirming = False
                done = "approve" if ev.do == "yes" else "deny"
        elif ev.do in ("go_now", "cancel", "resume"):  # the countdown's ring
            if self.safety is not None and ev.ref and ev.ref == str(getattr(self.safety, "asking", 0)):
                if ev.do == "resume":
                    done = "resume" if self.safety.resume() else ""
                else:
                    (self.safety.approve if ev.do == "go_now" else self.safety.cancel)()
                    self._confirming = False
                    done = "approve" if ev.do == "go_now" else "deny"
        elif ev.do == "carry_on":
            if self._paused:
                done = await self.hear("carry on")
        elif ev.do == "choose":
            if self._asked and ev.ref == self._asked_by:
                done = await self.hear(ev.value)
        elif ev.do == "say" and not self._busy() and not self._confirming:
            done = await self.hear(ev.value)
        if not done and self._counting():
            self.safety.pause("")  # a hand on the overlay: wait for it
        log.info("clicked %s -> %s", ev.do, done or "too late")
        return done

    def _busy(self) -> bool:
        rest = getattr(self.agent, "at_rest", None)  # a session waiting for a canvas or for words
        return bool(self.agent.running_instruction()) and not (callable(rest) and rest())

    # ------------------------------------------------------------ the user's own rules
    def waits_for_end(self, text: str) -> bool:
        """A rule, being made or used, or asked about: nothing in it may be done before it has been said to
        its end."""
        return rules.about_making(text) or rules.lists(text) or self.rules.find(text) is not None \
            or rules.drops(text) and bool(self.rules.all())

    def by_rule(self, text: str) -> str:
        """What this stands for, when it is the words of a rule and no answer to a question; else as it is."""
        if self._asked or self._asking() is not None or (said := self.rules.find(text)) is None:
            return text
        log.info("by the rule %r", said)
        return self.rules.all()[said]

    def keeps_rules(self, text: str) -> str:
        """Makes, tells or forgets a rule: "rule". "" when they ask for something else, "more" when it is a
        rule without a request in it yet."""
        if (rule := rules.made(text, is_command)) is not None:
            said, do = rule
            if self._means_something(said):
                self._say(f"Слово «{said}» уже занято, выбери другое.")
            elif looks_secret(do):
                self._say("Пароли и номера я не запоминаю.")
            elif self.rules.add(said, do):
                self._say(f"Запомнил. Когда скажешь «{said}»: {do}.")
            else:
                self._say("Не получилось запомнить. Возьми слово покороче.")
        elif rules.lists(text):
            known = self.rules.all()
            self._say("\n".join(f"«{said}»: {do}." for said, do in known.items()) or "Правил пока нет.")
        elif (gone := self.rules.drop(text)) is not None:
            self._say("Забыл: " + ", ".join(f"«{said}»" for said in gone) + ".")
        else:
            return "more" if rules.about_making(text) else ""
        return "rule"

    def _means_something(self, said: str) -> bool:
        """"Да", "стоп", "вверх": these are never free."""
        return is_noise(said) or is_remark(said) or is_stop_phrase(said) or listen_no_more(said) or bool(moves_in(said)) \
            or normalise(said) in _NO | _CONTINUE | ru.YES

    # ------------------------------------------------------------ what the user is saying
    def speaking(self, on: bool) -> None:
        """Called as words come in and when the utterance is over. A task under way does not end
        meanwhile, unless steps wait for it to end."""
        if not on:
            self.drafting, self._wholes = False, 0
        tell = getattr(self.agent, "set_speaking", None)
        if tell is not None:
            tell(on and not self.queue)

    async def unfinished(self, text: str, new: str = "", whole: bool = False) -> bool:
        """Show the planner a step that is still being spoken, so that it can open and place
        what is already clear. `new`: the words it has not been shown. Returns False when it was
        not shown: each time costs a call, so there must be something in it to act on. `whole`: they
        have paused, and it may be all: the planner is asked as if it were, whatever it is about. Twice in an
        utterance at most: a pause to think costs a call."""
        whole = whole and self._wholes < _MOST_WHOLES
        if not getattr(self.agent, "conversation", False) or not hasattr(self.agent, "draft") \
                or getattr(self.agent, "planner", None) is None \
                or self._confirming or self._asked or self.queue or talks_about_it(text) or not self._for_us(text):
            return False
        correction = is_correction(text) or bool(_TURNS_BACK.search(text) or ru.TURNS_BACK.search(text))
        if self.drafting:
            if not correction and not whole and (self._guessed or len(new.split()) < 5) and not self._names_something(new):
                return False  # "Okay, in second,": wait for the rest of it
            correction, self._turned = correction and not self._turned, self._turned or correction
        else:
            self._turned = correction
            doing = self.agent.running_instruction()
            if doing and self._routable(doing):
                return False  # done in a moment, without the planner
            self._guessed = not self._names_something(text)
            if not (doing and correction) and (
                    len(text.split()) < 3 or self._guessed and (doing or not whole or self._needs_no_planner(text))
                    or (_DICTATED.search if self._guessed else _DICTATED.match)(text) or self._surely_routable(text)):
                return False  # nothing in it that could be done early: not worth a call
            if not (doing and correction) and hasattr(self.agent, "one_click") and await self.agent.one_click(text, whole):
                return False
        self._wholes += whole
        self.drafting, self._drafted = await self.agent.draft(text, correction=correction, whole=whole), text.strip()
        return self.drafting

    def glance(self, text: str) -> None:
        """The words so far, for the quick look: only what is said to TezDive, and is not done by the rules."""
        if len(text.split()) > 1 and getattr(self.agent, "quick", None) is not None and not (
                self.drafting or self._confirming or self._asked or self.queue
                or talks_about_it(text) or self._needs_no_planner(text) or self._surely_routable(text)) and self._for_us(text):
            self.agent.glance(text)

    async def sure(self, text: str) -> bool:
        """These words, said to TezDive and followed by a pause, can be done now: see Agent.sure_at_a_pause."""
        return bool(text) and hasattr(self.agent, "sure_at_a_pause") and not (
            self.drafting or self._confirming or self._asked or self.queue
            or self._busy() and not getattr(self.agent, "idle", lambda: False)() or talks_about_it(text)
            or self._needs_no_planner(text)) and self._for_us(text) and await self.agent.sure_at_a_pause(text)

    def _needs_no_planner(self, text: str) -> bool:
        """What _decide() deals with by itself, or drops."""
        return is_noise(text) or is_remark(text) or is_stop_phrase(text) or listen_no_more(text) or bool(moves_in(text)) \
            or self._paused and normalise(text) in _CONTINUE \
            or bool(self._marks or self._guiding) and (is_dismissal(text) or self._guiding and is_got_it(text))

    def _names_something(self, text: str) -> bool:
        return bool(_EARLY.search(text)) or not self._known.isdisjoint(normalise(text).split())

    async def _close_draft(self, text: str) -> bool:
        if not self.drafting:
            return False
        self.drafting = False
        return not is_stop_phrase(text) and await self.agent.close_draft(tidy(text))

    def _enqueue(self, text: str) -> None:
        self.queue.append(text)
        self.speaking(True)  # (the task under way need not wait for more words now)

    # ------------------------------------------------------------ what the user said
    def is_answer(self, text: str) -> bool:
        """True when this is a yes to the question that is waiting (it may come too late)."""
        question = self._asking()
        return question is not None and question.meaning(text) in ("full", "bare")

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

    async def hear(self, text: str, words: Words | None = None, *, began_ms: float | None = None,
                   whole: bool = True, utterance: int | None = None) -> str:
        """Act on one finished utterance. Returns the decision (for logs and tests).
        `words`: where it stands in what was said, so that the overlay can mark it. `began_ms`:
        when they began to say it (default: just now). `whole`: it is all they said; only then
        can it be a yes ("go ahead and stop it" is not one). `utterance`: which one it is."""
        text = text.strip()
        if whole and rules.about_making(text):  # (and never do now what is meant for later)
            self._say("Не понял правило. Скажи так: когда говорю «фокус», закрой почту.")
            return "rule"
        decision, arg = await self._answer(text, began_ms, whole, words[0] if words else utterance) \
            or await self._decide(text)
        self._picked_up(words, decision, arg)
        self.decisions.append((text, decision, arg))
        log.info("heard %r -> %s %s", text, decision, arg)
        return decision

    async def hear_more(self, clause: str, earlier: list[str], words: Words | None = None) -> str:
        """A later step of a request that is still being spoken ("...and then open Gmail").
        It is the same speaker continuing, so no model is asked what it means: the step runs
        when the one before it has finished."""
        clause = clause.strip()
        if (answer := await self._answer(clause, None, False, words[0] if words else None)) is not None:
            decision, arg = answer
        elif await self._close_draft(clause):
            decision, arg = "told", clause
        elif await self._dismissed(clause):
            decision, arg = "dismiss", "overlay cleared"
        elif is_noise(clause) or earlier and self.opens_something(clause) and self._route(clause) == self._route(earlier[-1]):
            decision, arg = "ignore", "noise"  # (or the same page named twice in one breath)
        elif is_stop_phrase(clause) or self.is_move(clause):
            decision, arg = await self._decide(clause)
        else:
            text = clause
            if earlier and needs_context(clause) and not self._routable(clause):
                # "send it to him" means nothing alone: say what came before
                text = f'{clause} (I had just asked: "{"; ".join(earlier[-3:])}", which is done)'
            if self._busy() and not self.queue and getattr(self.agent, "conversation", False) \
                    and not self._routable(clause):
                # the planner is mid-task and this needs it too: add it to what it is doing
                await self._add(f"{ALSO}{clause}")
                decision, arg = "added", clause
            elif self._busy() or self.queue:
                self._enqueue(text)  # in order, after the step that is running
                decision, arg = "next", text
            else:
                self._recent_steps.clear()
                await self.agent.steer(text)
                decision, arg = "start", text
        self._picked_up(words, decision, arg)
        self.decisions.append((clause, decision, arg))
        log.info("heard (continuing) %r -> %s", clause, decision)
        return decision

    def opens_something(self, clause: str) -> bool:
        """True when the router can do this and all it does is open pages or apps known to
        exist (not "open the door"): instant, visible, and harmless if the speaker goes on to
        say something different."""
        actions = self._route(clause) if is_command(clause) else []
        return bool(actions) and all(
            a.kind == ActionKind.OPEN and ("." in a.text or a.text.lower() in self._known) for a in actions)

    def harmless(self, clause: str) -> bool:
        """True when the rules can do this and it is harmless to do on a guess, while the words
        may still change: opening an app or page known to exist, scrolling, going back or
        forward, another tab, zooming. Nothing that types, sends, closes or deletes."""
        if len(clause.split()) < 2 or not is_command(clause) or talks_about_it(clause):
            return False
        actions = self._route(clause)
        if not actions:
            return False
        if any(a.kind == ActionKind.OPEN for a in actions):
            # ("open the settings" goes on as "...of the mail app" more often than not)
            return all(a.kind == ActionKind.OPEN for a in actions) and self.opens_something(clause) \
                and not re.search(r"\bthe\s+\w+$", clause, re.IGNORECASE)
        return all(a.kind == ActionKind.SCROLL or a.kind == ActionKind.KEY and a.text in _HARMLESS_KEYS
                   for a in actions)

    def quick(self, clause: str) -> bool:
        """True when the rules can do this at the first pause, before the speaker has certainly
        finished: not typing (more words may follow), nor keys that send, delete or close, nor
        opening something not known to exist ("open the last", of "open the last message")."""
        actions = self._route(clause)
        if actions and all(a.kind in SOUND for a in actions):
            return True  # ("ещё потише" begins with no verb)
        if len(clause.split()) < 2 or not is_command(clause) and not moves_in(clause):
            return False
        if actions and all(a.kind == ActionKind.OPEN for a in actions):
            return self.opens_something(clause)
        return bool(actions) and not any(
            a.kind == ActionKind.TYPE or a.kind == ActionKind.KEY and _HEAVY_KEY.search(a.text) for a in actions)

    async def _add(self, text: str) -> None:
        add = getattr(self.agent, "add", None)
        await (add(text) if add is not None else self.agent.steer(text))

    def _routable(self, clause: str) -> bool:
        """True when the rule router can do this without a model (it must get the bare words)."""
        return bool(self._route(clause))

    def _surely_routable(self, clause: str) -> bool:
        """Not "open the report", which the rules would take for an app called Report."""
        actions = self._route(clause)
        return bool(actions) and (actions[0].kind != ActionKind.OPEN or self.opens_something(clause))

    def _route(self, clause: str) -> list[Action]:
        router = getattr(self.agent, "router", None)
        if router is None:
            return []
        try:
            return router.route(clause, None).actions
        except Exception:  # noqa: BLE001
            return []

    async def _dismissed(self, text: str) -> bool:
        """"Remove it", "you can close it", "got it": take TezDive's things off the screen now,
        without asking a model. In a real session this waited behind a teaching step for 20
        seconds while the user said it three times."""
        if not (is_dismissal(text) or (self._guiding and is_got_it(text))):
            return False
        if not (self._marks or self._guiding) or not hasattr(self.agent, "dismiss"):
            return False
        self._marks, self._guiding = 0, False
        await self.agent.dismiss()
        return True

    def is_move(self, text: str) -> bool:
        """"Left", "up", "right right": arrow keys, to be pressed now. In a real session every
        one was thrown away as too short to mean anything. "Right" alone is also how people
        agree, so it counts only while there is something to steer."""
        moves = moves_in(text)
        if not moves or self._asked or self._confirming:
            return False
        return set(moves) != {"right"} or now_ms() - self._arrows_ms < 180_000

    async def _answer(self, text: str, began_ms: float | None, whole: bool, utterance: int | None) -> tuple[str, str] | None:
        """What this means for the question that waits for a yes, when it decides all there is to
        do about it. A refusal that says more ("no, to Bob") also goes on to the planner."""
        question = self._asking()
        if question is None:
            return None
        if self._counting():
            go = question.go(text, began_ms, whole=whole)
            means = {"go": "yes"}.get(go, go)
            if not means:
                self.safety.pause(text)  # (and the words go on to be acted on as usual)
        else:
            means = question.answer(text, utterance, began_ms, whole=whole)
        if means == "no" or not means and is_correction(text):
            self.safety.cancel()  # it must not stay waiting, or the next "okay" would approve it
            self._confirming = False
            return ("deny", "") if normalise(text) in _NO else None
        if means == "unclear":
            return "ignore", "not a yes to this question"
        if not means:
            return None
        clear = getattr(self.agent, "clear_strip", None)
        if clear is not None:
            await clear()  # its buttons must not be in the way of the click this allows
            if self._asking() is not question:
                return "ignore", "answered already"  # (by a click meanwhile)
        self.safety.approve()
        self._confirming = False
        return "approve", ""

    async def _decide(self, text: str) -> tuple[str, str]:
        words = normalise(text)
        if await self._close_draft(text):
            return "told", text
        if self.is_move(text):
            if self._busy() and self._task_arrows and not moves_in(self.agent.running_instruction()):
                await self.agent.stop()  # the planner is playing by itself: the user's move wins
            if self._busy() or self.queue:
                self._enqueue(text)  # straight after the move or page load under way
                return "next", text
            await self.agent.steer(text)
            return "move", text
        if set(moves_in(text)) == {"right"} and not self._asked:
            return "ignore", "agreement"
        if not self._confirming and await self._dismissed(text):
            return "dismiss", "overlay cleared"
        if not self._asked:  # a reply to the agent's own question can be one word: let it through
            if is_noise(text) or is_remark(text):
                return "ignore", "noise"
            talking = getattr(self.agent, "conversation", False) and now_ms() - self._last_end_ms < _TALKING_MS
            if len(words.split()) <= 1 and not talking and not is_stop_phrase(text) and not addressed(text) \
                    and words not in _CONTINUE and not self._routable(text):
                return "ignore", "fragment"  # "It's.", "Uh.": the start of something unsaid
        if is_stop_phrase(text):
            self.queue.clear()
            self._signals_on = False
            await self.agent.stop()
            self.bus.publish(Drawing("canvas_js", text="TezDive.halt && TezDive.halt()"))  # its timers too
            self._say("Stopped.")
            return "stop", ""
        if self._paused and words in _CONTINUE:
            self._paused = False
            await self.agent.resume()
            return "continue", ""
        if not self._for_us(text):
            self.agent.overheard(text)
            return "ignore", "said to somebody else"
        if not self._busy():
            self._recent_steps.clear()
            if self._asked and (chosen := closest_choice(text, self._choices)):
                text = f'{chosen} (heard as "{text}")'  # "Oscar", to "Oskar or Ana?"
            await self.agent.steer(text)  # starts a task, or answers the agent's own question
            return "start", text
        return await self._while_running(text)

    def _for_us(self, text: str) -> bool:
        """False for people talking near the Mac. Each such phrase used to be a paid request that
        came back as "ignore": 13 of 13 in one real quarter of an hour (23 Dec). Whatever is said while
        something is being done, or soon after, is about that, and is let through."""
        if not getattr(self.agent, "conversation", False) or not hasattr(self.agent, "overheard") or not ru.is_russian(text):
            return True
        return self._asked or self._confirming or self._came_of_it or bool(self.queue) \
            or now_ms() - self._useful_end_ms < _TALKING_MS or is_command(text) or is_correction(text) and self._busy() \
            or self._routable(text) or ru.asks_for_something(text) or self._names_learned(text)

    def _names_learned(self, text: str) -> bool:
        """They mention something by the name they have for it ("есть новое в телеге?")."""
        apps = getattr(getattr(self.agent, "router", None), "apps", None)
        return apps is not None and any(apps.learned.find(word) for word in ru.plain(text).split())

    async def _while_running(self, text: str) -> tuple[str, str]:
        if getattr(self.agent, "conversation", False):
            # One conversation: hand the words to the planner that is doing the work. It knows
            # what it is in the middle of, so it can tell a correction from a question from a
            # new request better than a second model guessing from outside, and a second.
            actions = self._route(text)
            beside = getattr(self.agent, "beside", None)
            if actions and beside is not None and all(a.kind in SOUND for a in actions):
                await beside(actions)  # the sound is no part of the task: it need not wait for it
                return "did", text
            if actions:
                self._enqueue(text)  # one key press: do it right after the current step
                return "next", text
            if is_correction(text):
                if self._confirming and self.safety is not None:
                    self.safety.cancel()  # "no, to Bob": the yes it waits for will not come
                    self._confirming = False
                await self.agent.steer(text)  # "no, not that one": interrupt what it is doing
                return "told", text
            await self._add(text)  # more to do, or a question: let the current step finish
            return "added", text
        decision, arg = "change", text  # without a talker, anything said mid-task steers it
        if self.talker is not None:
            try:
                reply = await asyncio.wait_for(self._ask_talker(text), self.talker_timeout_s)
                d, a = parse_decision(reply)
                if d:
                    decision, arg = d, a or text
            except Exception as e:  # noqa: BLE001 - a slow or broken talker must not lose the request
                log.warning("talker failed (%s); treating the utterance as a change", e)
        if decision == "stop":
            self.queue.clear()
            self._signals_on = False
            await self.agent.stop()
            self._say("Stopped.")
        elif decision == "queue":
            self.queue.append(arg)
            self._say("Okay, I'll do that next.")
        elif decision == "answer":
            self._say(arg)
        elif decision == "change":
            await self.agent.steer(arg)
        return decision, arg if decision != "ignore" else ""

    async def _ask_talker(self, text: str) -> str:
        assert self.talker is not None
        screen = ""
        try:
            screen = "\n".join((await self.agent.observe()).splitlines()[:45])
        except Exception:  # noqa: BLE001 - answering without the screen is still useful
            screen = "(screen not available)"
        info = [
            f"Task running: {self.agent.running_instruction()}",
            "Steps so far: " + ("; ".join(self._recent_steps) or "none yet"),
        ]
        if self.queue:
            info.append("Queued next: " + "; ".join(self.queue))
        if self._notes:
            info.append("Seen on screen recently: " + "; ".join(self._notes))
        info.append("Screen now:\n" + screen)
        info.append(f'The user just said: "{text}"')
        messages = [ChatMessage("system", TALKER_SYSTEM), ChatMessage("user", "\n".join(info))]
        t0 = now_ms()
        out: list[str] = []
        async for chunk in self.talker.stream(messages, max_tokens=80):
            out.append(chunk)
            if "\n" in chunk and "".join(out).strip():
                break  # one line is all we need: stop paying for more
        log.debug("talker answered in %.0f ms", now_ms() - t0)
        return "".join(out)

    def _say(self, text: str) -> None:
        self.bus.publish(AgentSaid(text))
