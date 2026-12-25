"""Whole utterances, streamed word by word as a recogniser writes them, through the real LiveMode, Conductor, Agent and
TaskRunner. No mic, no model, no Mac. Time runs faster than speech, so only the order of things is checked here."""

from __future__ import annotations

import asyncio

import pytest
from scripted import speak_text

from vocenna.agent import Agent
from vocenna.core.events import ActionStarted, EventBus, SpeechFinal, SpeechPartial
from vocenna.core.types import Rect
from vocenna.decide.settle import NoSettler
from vocenna.live.conductor import Conductor
from vocenna.live.mode import LiveMode
from vocenna.platforms.fake import FakePlatform

PACE = 0.06  # of real speed


class Planner:
    """Answers with the first reply whose key is in the newest message."""

    def __init__(self, replies=()):
        self.replies, self.seen = list(replies), []

    async def warm(self):
        pass

    async def stream(self, messages, max_tokens=800):
        text = messages[-1].text
        self.seen.append(text)
        await asyncio.sleep(0.7 * PACE)
        yield next((reply for key, reply in self.replies if key in text), "done\n")


class Session:
    def __init__(self, planner, safety=None):
        self.bus, self.platform, self.planner = EventBus(), FakePlatform(), planner
        self.agent = Agent(self.platform, planner, bus=self.bus, safety=safety)
        self.agent.conversation = True
        make = self.agent._make_runner

        def quick_runner():
            runner = make()
            runner.settler = NoSettler()
            return runner
        self.agent._make_runner = quick_runner
        self.conductor = Conductor(self.agent, self.bus, safety=safety)
        self.mode = LiveMode(self.agent, self.conductor, lambda: None)
        self.mode.on = True
        self.did = []  # (words said when it ran, line)
        self.words = 0

    async def __aenter__(self):
        heard = self.bus.subscribe(SpeechPartial, SpeechFinal)
        acts = self.bus.subscribe(ActionStarted)
        self.tasks = [asyncio.create_task(t) for t in (
            self.mode._listen(heard), self.conductor.watch(), self._record(acts))]
        await self.agent.start()
        return self

    async def __aexit__(self, *exc):
        await self.agent.close()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def _record(self, q):
        while True:
            ev = await q.get()
            if ev.action.kind.value not in ("wait", "done", "ignore"):
                self.did.append((self.words, ev.action.raw))

    async def say(self, text, n=1, **kw):
        def spoken(i, _word):
            self.words = i
        await speak_text(self.bus, text, n, pace=PACE, on_word=spoken, **kw)
        async with asyncio.timeout(3):
            await asyncio.sleep(0.02)
            while self.agent.running_instruction():
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)

    @property
    def lines(self):
        return [line for _, line in self.did]


async def test_a_request_is_asked_about_while_it_is_said_and_done_after_its_last_word():
    planner = Planner([("before seeing", "done\n"), ("the report from Ana.", "click #e3\ndone\n"), ("", "click #e4\ndone\n")])
    async with Session(planner) as s:
        text = "Now open the report from Ana."
        asked = []
        hear = s.conductor.hear

        async def last(*args, **kw):
            asked.extend(planner.seen)
            return await hear(*args, **kw)
        s.conductor.hear = last
        await s.say(text)
        assert s.did == [(len(text.split()), "click #e3")]  # nothing of what the unfinished words led to
        assert f"Task: {text}" in asked


async def test_two_requests_are_one_conversation():
    async with Session(planner := Planner()) as s:
        await s.say("Open the notes.", 1)
        await s.say("Now the second one.", 2)
        assert planner.seen[-1] == "User: Now the second one."
        assert [m.text for m in s.agent._session.messages if m.role == "user"] == ["Task: Open the notes.", planner.seen[-1]]


async def test_talk_with_someone_else_does_nothing():
    async with Session(Planner([("", "ignore\n")])) as s:
        await s.say("Did you see the window, it was open, all night, I think it was the cat")
        assert s.lines == [] and s.agent._tasks["t1"].outcome.message == ""


async def test_what_is_said_while_it_works_reaches_it_and_stop_ends_it_at_once():
    planner = Planner([("also", "wait 5000\nclick #e4\n"), ("", "wait 100\nclick #e3\n")])
    async with Session(planner) as s:
        s.bus.publish(SpeechFinal("save it", 1))
        await asyncio.sleep(0.08)
        s.bus.publish(SpeechFinal("and also close it", 2))
        async with asyncio.timeout(3):
            while not any("also" in seen for seen in planner.seen):
                await asyncio.sleep(0.01)
        assert s.lines == ["click #e3"] and len(s.agent._tasks) == 1
        s.bus.publish(SpeechPartial("Стоп", 3))
        await asyncio.sleep(0.1)
        assert not s.agent.running_instruction() and s.lines == ["click #e3"]
        s.bus.publish(SpeechFinal("Стоп.", 3))
        await asyncio.sleep(0.05)
        assert len(s.agent._tasks) == 1  # it has been acted on


async def test_an_utterance_that_never_ends_starts_nothing():
    async with Session(Planner([("", "click #e3\n")])) as s:
        s.mode.silence_s = 0.2
        s.bus.publish(SpeechPartial("Open the report, the", 7, paused=True))
        await asyncio.sleep(0.4)
        assert not s.agent.running_instruction() and s.lines == [] and not s.agent._speaking


def asks_first(action_kind):
    from vocenna.core.interfaces import SafetyDecision
    from vocenna.core.types import Risk
    from vocenna.safety.gate import RuleSafetyGate

    class Gate(RuleSafetyGate):
        def assess(self, action, snapshot=None):
            risky = action.kind.value == action_kind
            return SafetyDecision(Risk.CONFIRM if risky else Risk.SAFE, "send", "Send the mail")
    return Gate(None, mode="approve", approve_timeout_s=3)


@pytest.mark.parametrize("first, then", [
    ("No, don't send it.", "Okay."), ("No, not that one.", "Yeah."), ("Hmm, never send that.", "Yes."),
])
async def test_a_spoken_refusal_ends_the_question_so_a_later_yes_is_not_an_answer(first, then):
    gate = asks_first("key")
    async with Session(Planner([("", 'key enter\ndone "Sent"')]), safety=gate) as s:
        gate.bus = s.bus
        s.planner.replies.insert(0, ("DECLINED", 'done "Not sent."'))
        s.bus.publish(SpeechFinal("write to Ana that I am late", 1))
        await asyncio.sleep(0.2)
        assert gate.pending
        s.bus.publish(SpeechFinal(first, 2))
        await asyncio.sleep(0.1)
        assert not gate.pending
        s.bus.publish(SpeechFinal(then, 3))
        await asyncio.sleep(0.2)
        assert s.lines == []


async def test_a_refused_action_is_not_asked_again_by_a_planner_that_insists():
    gate = asks_first("key")
    async with Session(Planner([("", 'key enter\ndone "Sent"')]), safety=gate) as s:
        gate.bus = s.bus
        s.bus.publish(SpeechFinal("write to Ana that I am late", 1))
        await asyncio.sleep(0.2)
        s.bus.publish(SpeechFinal("No, don't send it.", 2))
        await asyncio.sleep(0.2)
        assert not gate.pending and s.agent._tasks["t1"].outcome.state == "stopped"
        s.bus.publish(SpeechFinal("Okay.", 3))
        await asyncio.sleep(0.1)
        assert s.lines == []


async def test_one_yes_heard_twice_approves_one_thing():
    gate = asks_first("key")
    async with Session(Planner([("", 'key enter\nkey cmd+d\ndone "Sent"')]), safety=gate) as s:
        gate.bus = s.bus
        s.bus.publish(SpeechFinal("write to Ana that I am late", 1))
        await asyncio.sleep(0.2)
        await asyncio.sleep(0.32)
        s.bus.publish(SpeechPartial("Yes", 2))
        s.bus.publish(SpeechPartial("Yes", 3))
        s.bus.publish(SpeechFinal("Yes.", 2))
        await asyncio.sleep(0.05)
        s.bus.publish(SpeechFinal("Yes.", 3))
        await asyncio.sleep(0.1)
        assert s.lines == ["key enter"] and gate.pending
        await asyncio.sleep(0.32)
        s.bus.publish(SpeechFinal("Yes.", 4))  # said after the second question
        await asyncio.sleep(0.1)
        assert s.lines == ["key enter", "key cmd+d"]


async def test_a_message_is_sent_only_after_its_countdown():
    from vocenna.core.events import Countdown
    from vocenna.core.types import UIElement
    from vocenna.safety.gate import RuleSafetyGate

    gate = RuleSafetyGate(None, mode="countdown", countdown_s=0.3, approve_timeout_s=30)
    gate.voiceover = lambda: False
    planner = Planner([("before seeing", "done\n"), ("", "click #e4\ndone\n")])
    async with Session(planner, safety=gate) as s:
        gate.bus, s.agent._clickable = s.bus, True  # (the overlay's ring is on the screen)
        counts = s.bus.subscribe(Countdown)
        s.platform.app, s.platform.window = "Mail", "Lunch"
        s.platform.elements = {el.id: el for el in (
            UIElement("e1", "textfield", "To", "Ana <ana@example.com>"),
            UIElement("e2", "textfield", "Subject", "Lunch"),
            UIElement("e3", "textarea", "Body", "See you at one", focused=True),
            UIElement("e4", "button", "Send", bounds=Rect(300, 500, 70, 24)))}
        text = "Now click the Send button for the lunch mail to Ana, she is waiting for it"
        await s.say(text)
        assert s.did and all(words == len(text.split()) for words, _ in s.did)  # not before the end
        seen = []
        while not counts.empty():
            seen.append(counts.get_nowait().state)
        assert seen[0] == "counting" and seen[-1] == "done"
