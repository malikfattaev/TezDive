"""What counts as a yes to "Send this mail?", through speech and through steer()."""

from __future__ import annotations

import asyncio

import pytest

from tezdive.agent import Agent
from tezdive.core.events import EventBus, NeedsConfirmation, SpeechFinal, SpeechPartial
from tezdive.core.interfaces import SafetyDecision
from tezdive.core.types import Action, ActionKind, Risk, now_ms
from tezdive.live.conductor import Conductor
from tezdive.live.mode import LiveMode
from tezdive.platforms.fake import FakePlatform
from tezdive.safety.answer import Question
from tezdive.safety.gate import RuleSafetyGate

YES = ["Yes.", "Yeah", "Yep!", "Yes, please.", "Okay.", "OK", "Go ahead.", "Do it.", "Haan.", "Haan, bhejo.", "Haan ji.",
       "Theek hai.", "Yes, send it.", "Okay, send it.", "Send it.", "हाँ।"]
NO = ["No.", "No, don't send it.", "Don\u2019t.", "Stop.", "Cancel.", "Wait, wait.", "Not now.", "Please delete it.",
      "Okay, delete that.", "Please remove it.", "Okay, close it.", "Nahi, mat bhejo.", "Nahin.", "Ruko.", "Rehne do.",
      "Band karo.", "Chhodo.", "Yes, no.", "Yes. Stop.", "Hmm, not yet.", "Okay, don't.", "Leave it, yaar.", "नहीं।", "रुको"]
NEITHER = ["Please.", "Please, please.", "Yes, open it.", "Okay, pay it.", "Sure.", "Sure, if he is free.", "Okay, go on.",
           "Yes mummy, I am coming.", "Yes, yes, one minute.", "Okay, so who is it going to?", "Yes, and then open Gmail.",
           "Yes, send it to Sam.", "Yes, but change the time first.", "Go ahead and send the other one.", "Hello.", "Send."]
TABLE = [(t, "yes") for t in YES] + [(t, "no") for t in NO] + [(t, "") for t in NEITHER]
SEND = SafetyDecision(Risk.CONFIRM, "send: 'Send' matches 'send'", "Click 'Send' in Mail")


class Asked:
    """A question on the screen, `ago` seconds old."""

    def __init__(self, live, ago=1.0, reason=SEND):
        self.bus, self.live, self.ago, self.reason = EventBus(), live, ago, reason
        self.gate = RuleSafetyGate(self.bus, mode="approve", approve_timeout_s=30)
        self.agent = Agent(FakePlatform(), None, bus=self.bus, safety=self.gate)
        self.agent.conversation = live
        self.went_on = []
        self.n = 0

    async def __aenter__(self):
        async def start(text, **_kw):
            self.went_on.append(text)
        self.agent.start_task = start
        self.conductor = Conductor(self.agent, self.bus, safety=self.gate)
        self.mode = LiveMode(self.agent, self.conductor, lambda: None)
        self.mode.on, self.mode.unfinished_s = True, 0.05
        q, heard = self.bus.subscribe(NeedsConfirmation), self.bus.subscribe(SpeechPartial, SpeechFinal)
        self.tasks = [asyncio.create_task(t) for t in (self.conductor.watch(), self.mode._listen(heard))]
        self.answer = asyncio.create_task(self.gate.confirm(Action(ActionKind.CLICK), self.reason))
        await q.get()
        self.gate.question.asked_ms -= self.ago * 1000
        return self

    async def __aexit__(self, *exc):
        for t in (*self.tasks, self.answer):
            t.cancel()
        await asyncio.gather(*self.tasks, self.answer, return_exceptions=True)

    async def say(self, text, began_ago=0.0):
        """`began_ago`: seconds before now that they began."""
        if not self.live:
            await self.agent.steer(text)
        else:
            self.n += 1
            words = text.split()
            for i in range(1, len(words) + 1):
                self.bus.publish(SpeechPartial(" ".join(words[:i]), self.n, stable=" ".join(words[:i - 1])))
            self.bus.publish(SpeechPartial(text, self.n, stable=text))
            self.bus.publish(SpeechFinal(text, self.n, speech_end_ms=now_ms(), speech_start_ms=now_ms() - began_ago * 1000))
        await asyncio.sleep(0.09 if self.live else 0.01)
        return self.state

    @property
    def state(self):
        return "waits" if not self.answer.done() else "sent" if self.answer.result() else "cancelled"


def test_the_table_is_long_enough():
    assert len(TABLE) >= 40


@pytest.mark.parametrize("text, means", TABLE)
def test_meaning(text, means):
    assert {"full": "yes", "bare": "yes"}.get(got := Question(("send",)).meaning(text), got) == means


@pytest.mark.parametrize("text, means", TABLE)
async def test_spoken(text, means):
    async with Asked(live=True) as a:
        assert await a.say(text) == {"yes": "sent", "no": "cancelled", "": "waits"}[means]
        if not means:  # other words have been said: a bare yes is no longer about this
            assert await a.say("Okay.") == "waits"
            assert await a.say("Yes, send it.") == "sent"
        elif means == "no":
            assert await a.say("Okay.") == "cancelled"


@pytest.mark.parametrize("text, means", TABLE)
async def test_through_steer(text, means):
    async with Asked(live=False) as a:
        a.agent.stop = lambda: asyncio.sleep(0, a.gate.cancel())  # ("stop" ends the whole task)
        assert await a.say(text) == ("sent" if means == "yes" else "cancelled")


@pytest.mark.parametrize("live", [True, False])
async def test_a_bare_yes_is_for_the_first_minute_and_a_full_one_for_as_long_as_it_waits(live):
    async with Asked(live, ago=61) as a:
        assert await a.say("Okay.") == "waits"
        assert await a.say("Yes, send it.") == "sent"


@pytest.mark.parametrize("text", ["Yes.", "Yes, send it."])
async def test_a_yes_begun_before_or_just_as_it_appeared_is_for_something_else(text):
    async with Asked(True, ago=1.0) as a:
        assert await a.say(text, began_ago=1.5) == "waits"
        assert await a.say(text, began_ago=0.8) == "waits"
        assert await a.say(text, began_ago=0.2) == "sent"
    async with Asked(False, ago=0.0) as a:
        assert await a.say(text) == "waits"


async def test_the_verb_must_be_that_of_the_question():
    delete = SafetyDecision(Risk.CONFIRM, "delete: 'Delete' matches 'delete'", "Click 'Delete'")
    async with Asked(True, reason=delete) as a:
        assert await a.say("Yes, send it.") == "waits"
        assert await a.say("Yes, delete it.") == "sent"
    async with Asked(True, reason=delete) as a:
        assert await a.say("Okay, close it.") == "cancelled"


def test_a_go_ahead_that_says_send_it_is_a_yes_even_after_other_words():
    """16 Dec 2026: "Cool. yeah, go ahead, send it." was other words, so the "Yes." after it did not count."""
    q = Question(("send",), now_ms() - 2000)
    q.overheard(1, "hmm let me look")
    for i, text in enumerate(["Cool. yeah, go ahead, send it.", "Well, sounds good. Now you can send it.",
                              "Okay, yes, send it now please."]):
        assert q.answer(text, 10 + i) == "yes", text
    assert q.answer("Yes.", 20) == "unclear"  # a bare yes after other words still does not count
    assert q.answer("Cool, but don't send it.", 21) == "no"
    assert Question(("delete",)).meaning("Go ahead and send it.") == ""  # it says to do something else
