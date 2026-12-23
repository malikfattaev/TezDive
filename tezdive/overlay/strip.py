"""What the strip shows, worked out from TezDive's events. Pure Python, no drawing.

The strip never shows one event: it shows the state of things. Facts are kept (the words being
said, the step under way, a question, a request for a yes...) and `message()` picks what matters
most. So the words and the step are on it at the same time, and nothing has to push anything off.

    a countdown  >  needs a yes  >  a question  >  the words, with the step under them  >  a notice  >  the step

It also keeps the last few exchanges (what was said, and the answer or the last step) for the
history that opens when the pointer rests on the capsule.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..core.events import (
    ActionFinished,
    ActionStarted,
    AgentSaid,
    Countdown,
    LiveState,
    NeedsConfirmation,
    SpeechFinal,
    SpeechPartial,
    StepHeard,
    TaskStatus,
    Trouble,
)
from ..core.types import ActionKind
from .wording import choices_in, describe, trouble_for
from .words import Words

THINKING_S = 1.2  # nothing to show for this long: say "Thinking"
WORDS_STAY_S = 0.4  # after the last word, once all of them have been picked up
STEP_STAYS_S = 1.0  # after the work is done
HISTORY = 10  # exchanges kept for the history panel
COUNTDOWN_ENDS_S = {"done": 2.0, "cancelled": 3.0}  # how long the end of a countdown is said
TO_ITSELF = (ActionKind.SAY, ActionKind.ASK, ActionKind.DONE, ActionKind.IGNORE, ActionKind.SHOW)

Later = Callable[[float, Callable[[], None]], Any]  # returns something with cancel(), or None


class Strip:
    def __init__(self, later: Later, *, steps: bool = True, buttons: bool = True) -> None:
        """`steps`: show words and steps, not only what must be seen. `buttons`: somebody
        listens to clicks (live mode); elsewhere the yes is typed where the task was started."""
        self._later, self.steps, self.buttons = later, steps, buttons
        self.on = False
        self._greeted = False
        self.words: Words | None = None
        self.speaking = False
        self.confirm: dict[str, Any] | None = None
        self.question: dict[str, Any] | None = None
        self.notice: dict[str, Any] | None = None
        self._held: dict[str, Any] | None = None  # an answer that waits until they stop talking
        self.step = ""
        self._last_step = ""
        self.busy = False
        self._secret: set[str] = set()  # ids of actions whose text must not be shown
        self._n = 0
        self._ended: tuple[str, str, str] | None = None
        self._timers: dict[str, Any] = {}
        self.countdown: dict[str, Any] | None = None
        self.history: list[dict[str, str]] = []  # [{"said", "reply"}], oldest first
        self._said_in = -1  # the utterance the last history entry came from

    # ------------------------------------------------------------ timers
    def _after(self, name: str, seconds: float, what: Callable[[], None]) -> None:
        self._cancel(name)
        self._timers[name] = self._later(seconds, what)

    def _cancel(self, name: str) -> None:
        timer = self._timers.pop(name, None)
        if timer is not None:
            timer.cancel()

    def _set_step(self, text: str) -> None:
        self._cancel("step")
        self.step = text

    def _think_soon(self) -> None:
        self._after("think", THINKING_S, lambda: self._set_step("Thinking") if self.busy else None)

    # ------------------------------------------------------------ facts
    def _say(self, state: str, **more: Any) -> None:
        self._n += 1
        self.notice = {"state": state, "n": self._n, **more}

    def _remember(self, said: str, utterance: int) -> None:
        if not said:
            return
        if self.history and self._said_in == utterance:
            self.history[-1] = {**self.history[-1], "said": said}
            return
        self._said_in = utterance
        self.history = [*self.history, {"said": said, "reply": ""}][-HISTORY:]

    def _reply(self, text: str) -> None:
        if self.history:
            self.history = [*self.history[:-1], {**self.history[-1], "reply": text}]

    def _count(self, ev: Countdown) -> None:
        """A risky action that goes by itself when the count runs out: drawn on its button."""
        self._cancel("countdown")
        t = ev.target
        self.countdown = {
            "state": "countdown", "phase": ev.state, "ref": ev.task_id, "left": round(ev.seconds_left, 1),
            "total": ev.total, "what": ev.what, "heard": ev.heard,
            "target": [t.x, t.y, t.w, t.h] if t is not None else None}
        if ev.state in COUNTDOWN_ENDS_S:
            self.countdown["hold"] = COUNTDOWN_ENDS_S[ev.state]
            self._after("countdown", COUNTDOWN_ENDS_S[ev.state], self._count_gone)

    def _count_gone(self) -> None:
        self.countdown = None

    def _answer(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self._reply(text)
        # long enough to read: about 14 characters a second
        self._say("answer", text=text, hold=round(min(15.0, 3.0 + len(text) / 14), 1))
        if self.speaking:  # their words stay up while they speak
            self._held, self.notice = self.notice, None

    def _words_leave(self) -> None:
        """The words go once they have all been said and picked up."""
        if self.words is not None and not self.speaking and not (self.busy and self.words.waiting):
            self._after("words", WORDS_STAY_S, self._drop_words)

    def _drop_words(self) -> None:
        if not self.speaking:
            self.words = None
            if self._held is not None:
                self.notice, self._held = self._held, None

    def _heard(self, ev: Any, final: bool) -> None:
        if self.words is None or self.words.utterance != ev.utterance_id:
            self.words = Words(ev.utterance_id)
        self.words.set_text(ev.text)
        self.speaking = not final
        self._cancel("words")
        if self.notice is not None and self.notice["state"] != "took_over":
            self.notice = None
        if final:
            self._remember(ev.text.strip(), ev.utterance_id)
            # what it is for is decided in a moment; words for nobody leave by themselves
            self._words_leave()
        else:
            self._after("quiet", 7.0, self._gone_quiet)  # a lost connection: the end never came

    def _gone_quiet(self) -> None:
        self.speaking = False
        self._words_leave()

    def handle(self, ev: Any) -> None:
        if isinstance(ev, SpeechPartial):
            if ev.text.strip():
                self._heard(ev, final=False)
        elif isinstance(ev, SpeechFinal):
            if ev.text.strip():
                self._heard(ev, final=True)
        elif isinstance(ev, StepHeard):
            if self.words is not None and self.words.utterance == ev.utterance_id:
                self.words.mark(ev.step, ev.first, ev.last, ev.state)
                self._cancel("words")
                self._words_leave()
        elif isinstance(ev, LiveState):
            self._live(ev.state)
        elif isinstance(ev, ActionStarted):
            self._cancel("think")
            self.confirm = None
            if ev.action.kind not in TO_ITSELF:
                text = "Typing in the password field" if ev.action.id and ev.action.id in self._secret \
                    else describe(ev.action, ev.label)
                if text:
                    self._set_step(text)
                    self._last_step = text
                    self._reply(text)
        elif isinstance(ev, ActionFinished):
            if not ev.result.ok and ev.result.error:
                self._set_step("That didn't work. Trying another way")
            if self.busy:
                self._think_soon()
        elif isinstance(ev, AgentSaid):
            if ev.is_question:
                self._ask(ev.text, ev.task_id, ev.choices)
            else:
                self._answer(ev.text)
        elif isinstance(ev, NeedsConfirmation):
            self._needs_yes(ev)
        elif isinstance(ev, Countdown):
            self._count(ev)
        elif isinstance(ev, Trouble):
            self._held = None
            self._say("trouble", title=ev.title, text=ev.detail, buttons=list(ev.buttons),
                      hold=0.0 if ev.buttons else 10.0)
        elif isinstance(ev, TaskStatus):
            self._task(ev)

    def _live(self, state: str) -> None:
        if state == "off":
            was_on, self.on = self.on, False
            for name in list(self._timers):
                self._cancel(name)
            self.words = self.confirm = self.question = self.notice = self._held = self.countdown = None
            self.history = []
            self.speaking = self.busy = False
            self._set_step("")
            if was_on:
                self._say("off", text="Off. Press ⌃⌥Space when you need me.", hold=1.6)
        elif state == "listening":
            if not self.on:
                self.notice = None
                self._set_step("")
                if not self._greeted:
                    self._say("hello", text="I'm listening. Just talk.", hold=3.0)
            self.on = self._greeted = True
            self._words_leave()

    def starting(self) -> None:
        self._say("hello", text="Getting ready", hold=0.0)

    def _ask(self, text: str, task: str, choices: list[str]) -> None:
        if self.question is not None and self.question["ref"] == task and self.question["said"] == text:
            return  # said by `ask`, and again by the end of the task
        title, found = (" ".join(text.split()), choices[:4]) if choices else choices_in(text)
        self._n += 1
        self.question = {"state": "question", "n": self._n, "text": title, "choices": found, "ref": task, "said": text}
        self.notice = self._held = None

    def _needs_yes(self, ev: NeedsConfirmation) -> None:
        card = ev.card
        if card.get("secret") and ev.action.id:
            self._secret.add(ev.action.id)
        if not ev.must_approve:  # it goes ahead by itself in a moment: a step, not a question
            self._set_step(f"{describe(ev.action)}. Say “stop” if not")
            return
        self.confirm = {
            "state": "yes", "ref": str(ev.id), "title": card.get("title") or f"OK to {ev.preview}?",
            "rows": card.get("rows") or [], "yes": card.get("yes") or "Go ahead", "no": card.get("no") or "Don't",
        }

    def _task(self, ev: TaskStatus) -> None:
        msg = ev.message or ""
        if ev.state == "running":
            self.busy = True
            self.confirm = self.question = None
            self.notice = None
            self._cancel("step")
            self._think_soon()
            return
        if ev.state == "waiting_confirmation":
            self._cancel("think")
            return  # NeedsConfirmation brings the card
        if (ev.task_id, ev.state, msg) == self._ended:
            return  # the runner and the agent both announce the end of a task
        self._ended = (ev.task_id, ev.state, msg)
        self.busy, self.confirm = False, None
        if self.countdown is not None and self.countdown["phase"] in ("counting", "paused"):
            self.countdown = None  # its task is over: nothing will be pressed
        self._cancel("think")
        self._words_leave()
        if ev.state == "done":
            if self.step:
                self._after("step", STEP_STAYS_S, lambda: self._set_step("") if not self.busy else None)
            if msg and not msg.startswith(("done (", "ran directly (")):  # (a simple command, done by rule)
                self._answer(msg)
        elif ev.state == "needs_input":
            self._set_step("")
            self._ask(msg, ev.task_id, [])
        elif ev.state == "stopped":
            self._set_step("")
            self.question = self._held = None
            if "user took over" in msg:
                self.words = None
                self._say("took_over")
            else:
                self._say("stopped", text=msg if msg.startswith("Not ") else "Stopped. Nothing else will happen.", hold=2.0)
        elif ev.state == "failed":
            self._set_step("")
            t = trouble_for(msg, self._last_step)
            self._say("trouble", title=t["title"], text=t["text"], buttons=t.get("buttons", []),
                      hold=0.0 if t.get("buttons") else 10.0)

    # ------------------------------------------------------------ what to show
    def message(self) -> dict[str, Any]:
        """The strip as one message: everything it shows, so any message can be skipped."""
        out: dict[str, Any] = {"t": "strip", "on": self.on}
        notice = self.notice
        if self.countdown is not None:
            out.update(self.countdown)
        elif self.confirm is not None:
            out.update(self.confirm)
        elif self.question is not None:
            out.update({k: v for k, v in self.question.items() if k != "said"})
        elif self.steps and self.words is not None and self.words.words:
            out.update(state="words", text=self.words.text, marks=self.words.spans(), step=self.step,
                       speaking=self.speaking)
        elif notice is not None:
            out.update(notice)
        elif self.steps and self.step:
            out.update(state="step", text=self.step)
        else:
            out["state"] = "listening" if self.on else "none"
        if not self.buttons and out["state"] in ("yes", "question", "trouble", "took_over"):
            out["buttons"] = []
            out["typed"] = True  # answered where the task was started, not here
        return out
