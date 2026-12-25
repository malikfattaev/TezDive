"""Answers by click: real LiveMode, Conductor, Agent, TaskRunner and safety gate, with a scripted recogniser and planner."""

from __future__ import annotations

import asyncio

import pytest
from test_live_realtime import Planner, Session

from vocenna.core.events import (
    NeedsConfirmation,
    SpeechFinal,
    SpeechPartial,
    StripClicked,
    TaskStatus,
    UserInterrupted,
)
from vocenna.core.interfaces import SafetyDecision
from vocenna.core.types import Action, ActionKind, Risk
from vocenna.safety.gate import RuleSafetyGate

SEND = SafetyDecision(Risk.CONFIRM, "send: 'Send' matches 'send'", "Click 'Send' in Mail")


async def asked(s, safety):
    q = s.bus.subscribe(NeedsConfirmation)
    task = asyncio.create_task(safety.confirm(Action(ActionKind.CLICK), SEND))
    return task, await asyncio.wait_for(q.get(), 2)


async def test_a_click_answers_only_the_request_it_was_shown_for():
    async with Session(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        first, ev1 = await asked(s, safety)
        s.bus.publish(StripClicked("no", ref=str(ev1.id)))
        assert await asyncio.wait_for(first, 2) is False
        second, ev2 = await asked(s, safety)
        for late in (str(ev1.id), "", "0"):
            s.bus.publish(StripClicked("yes", ref=late))  # a second click on the old card
        await asyncio.sleep(0.05)
        assert not second.done()
        s.bus.publish(StripClicked("yes", ref=str(ev2.id)))
        assert await asyncio.wait_for(second, 2) is True
        assert s.planner.seen == []  # it went straight to the gate


async def test_with_the_strip_the_hand_on_the_mouse_is_not_a_no_and_the_card_waits():
    """The way to the button is a mouse move, which used to count as taking over."""
    safety = RuleSafetyGate(mode="approve")
    async with Session(Planner(), safety=safety) as s:
        safety.bus = s.bus
        s.agent._clickable = True
        await s.agent.start_task("open Notes")
        assert safety.answer_by_hand and safety.approve_timeout_s == 300
        task, ev = await asked(s, safety)
        s.bus.publish(UserInterrupted("mouse", "move"))
        await asyncio.sleep(0.05)
        assert not task.done()
        s.bus.publish(StripClicked("yes", ref=str(ev.id)))
        assert await asyncio.wait_for(task, 2) is True


async def test_a_correction_takes_the_request_away_instead_of_waiting_for_ever():
    async with Session(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        s.agent.running_instruction = lambda: "write to Maya"

        async def add(text):
            s.told = text
        s.agent.add = add
        task, ev = await asked(s, safety)
        await s.conductor.on_event(ev)
        await s.conductor.hear("No, send it to Bob instead")
        assert await asyncio.wait_for(task, 2) is False and "Bob" in s.told
        del s.agent.running_instruction


async def test_a_spoken_yes_takes_the_buttons_away_before_it_lets_the_click_through():
    async with Session(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        order = []

        async def clear():
            order.append(("cleared", safety.pending))
        s.agent.clear_strip = clear
        task, ev = await asked(s, safety)
        await s.conductor.on_event(ev)
        await asyncio.sleep(0.32)
        assert await s.conductor.hear("yes") == "approve"
        assert order == [("cleared", True)] and await task is True


@pytest.mark.parametrize("said, allowed", [
    ("Yes.", True), ("Go ahead.", True), ("Go ahead and stop it.", False), ("Do it, and then close it. No.", False),
    ("No, don't.", False), ("Don't do it.", False), ("No. Okay.", False), ("yes no", False), ("not okay", False)])
async def test_a_refusal_never_counts_as_a_yes(said, allowed):
    async with Session(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        task, _ev = await asked(s, safety)
        await asyncio.sleep(0.32)
        await s.say(said)
        await asyncio.sleep(0.05)
        assert (task.done() and task.result()) is allowed
        task.cancel()


async def test_a_click_on_a_choice_is_the_same_as_saying_it_and_only_once():
    async with Session(Planner()) as s:
        said = []

        async def add(text):
            said.append(text)
        s.agent.add = add
        await s.conductor.on_event(TaskStatus("t9", "needs_input", "Which Sam? Sam Okafor or Sam Reyes"))
        await s.conductor.on_event(StripClicked("choose", "Sam Reyes", "t8"))
        assert said == []
        await s.conductor.on_event(StripClicked("choose", "Sam Reyes", "t9"))
        await s.conductor.on_event(TaskStatus("t10", "running", "Sam Reyes"))
        await s.conductor.on_event(StripClicked("choose", "Sam Okafor", "t9"))
        assert said == ["Sam Reyes"]


async def test_carry_on_works_only_after_they_took_over():
    async with Session(Planner()) as s:
        calls = []

        async def resume(note="continue"):
            calls.append(note)
        s.agent.resume = resume
        await s.conductor.on_event(StripClicked("carry_on"))
        assert calls == []
        await s.conductor.on_event(TaskStatus("t1", "stopped", "user took over"))
        await s.conductor.on_event(StripClicked("carry_on"))
        assert calls == ["continue"]



async def test_a_yes_begun_before_the_question_neither_approves_nor_takes_the_buttons_away():
    async with Session(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        cleared = []

        async def clear():
            cleared.append(1)
        s.agent.clear_strip = clear
        s.bus.publish(SpeechPartial("Yes", 1))
        await asyncio.sleep(0.02)
        task, _ev = await asked(s, safety)
        s.bus.publish(SpeechFinal("Yes.", 1))
        await asyncio.sleep(0.05)
        assert not task.done() and not cleared
        await asyncio.sleep(0.3)
        s.bus.publish(SpeechFinal("Yes. Send it.", 2))  # one answer in two sentences
        assert await asyncio.wait_for(task, 2) is True and cleared == [1]


async def test_a_no_clicked_while_a_yes_is_being_acted_on_wins_and_the_yes_goes_to_nothing_else():
    async with Session(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        first, ev1 = await asked(s, safety)
        later = []

        async def clear():
            await s.conductor.clicked(StripClicked("no", ref=str(ev1.id)))
            later.append(await asked(s, safety))
        s.agent.clear_strip = clear
        await s.conductor.on_event(ev1)
        await asyncio.sleep(0.32)
        assert await s.conductor.hear("yes") == "ignore"
        await asyncio.sleep(0.02)
        assert first.result() is False and not later[0][0].done()
        later[0][0].cancel()

