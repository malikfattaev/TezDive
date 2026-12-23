"""23 Dec: one dictated message went out as three, a piece at every pause for breath; and words of
somebody else, said over a task, cost a request more than they had to."""

from __future__ import annotations

import asyncio

import pytest

from tezdive.core.types import AXSnapshot, Rect, UIElement
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.runner import TaskRunner
from tezdive.decide.settle import NoSettler
from tezdive.platforms.fake import FakePlatform
from tezdive.safety.gate import RuleSafetyGate


def chat(name: str = "Message", window: str = "Chat") -> AXSnapshot:
    box = UIElement("e9", "textfield", name, "", focused=True, bounds=Rect(400, 800, 600, 64),
                    extra={"ax_role": "AXTextArea"})
    return AXSnapshot("Telegram", window, {"e9": box})


def show(platform: FakePlatform, snap: AXSnapshot) -> None:
    platform.app, platform.window, platform.elements = snap.app, snap.window, dict(snap.elements)


def setup(monkeypatch, answers: list[str], snap: AXSnapshot | None = None) -> tuple[TaskRunner, FakePlatform, FakePlanner]:
    monkeypatch.setenv("TEZDIVE_DONT_ASK", "send")
    platform, planner = FakePlatform(), FakePlanner(answers)
    show(platform, snap or chat())
    return TaskRunner(platform, planner, safety=RuleSafetyGate(), settler=NoSettler(), conversation=True), platform, planner


def did(platform: FakePlatform) -> list[str]:
    return [a.text for a in platform.performed]


async def until(true) -> None:
    for _ in range(600):
        if true():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("it never came to that")


async def test_a_message_waits_for_the_rest_of_it_and_goes_out_once(monkeypatch):
    runner, platform, planner = setup(monkeypatch, [
        'type "one"\nkey enter\ndone\n', 'type " and two"\nkey enter\ndone\n'])
    runner.user_speaking = True
    task = asyncio.create_task(runner.run("write one", "t1"))
    await until(lambda: did(platform) == ["one"])
    await asyncio.sleep(0.1)
    assert did(platform) == ["one"]  # they are still talking: not sent
    await runner.add("and two")
    runner.user_speaking = False
    out = await asyncio.wait_for(task, 5)
    assert out.state == "done" and did(platform) == ["one", " and two", "enter"]
    told = [m for m in planner.calls[1].messages if m.role == "user"][-1].text
    assert "and two" in told and "nothing has been sent yet" in told


async def test_it_is_sent_as_soon_as_they_are_quiet_when_nothing_was_added(monkeypatch):
    runner, platform, planner = setup(monkeypatch, ['type "one"\nkey enter\ndone\n', "done\n"])
    runner.user_speaking = True
    task = asyncio.create_task(runner.run("write one", "t1"))
    await until(lambda: did(platform) == ["one"])
    runner.user_speaking = False  # (somebody else was talking)
    assert (await asyncio.wait_for(task, 5)).state == "done"
    assert did(platform) == ["one", "enter"] and len(planner.calls) == 2


async def test_it_is_not_sent_into_another_window_that_came_up_meanwhile(monkeypatch):
    runner, platform, _planner = setup(monkeypatch, ['type "one"\nkey enter\ndone\n', "done\n"])
    runner.user_speaking = True
    task = asyncio.create_task(runner.run("write one", "t1"))
    await until(lambda: did(platform) == ["one"])
    show(platform, chat(window="Another chat"))
    runner.user_speaking = False
    await asyncio.wait_for(task, 5)
    assert did(platform) == ["one"]


async def test_a_search_does_not_wait_for_them(monkeypatch):
    runner, platform, _planner = setup(monkeypatch, ['type "cats"\nkey enter\ndone\n'], chat("Search"))
    runner.user_speaking = True
    task = asyncio.create_task(runner.run("find cats", "t1"))
    await until(lambda: did(platform) == ["cats", "enter"])
    runner.user_speaking = False
    await asyncio.wait_for(task, 5)


@pytest.mark.parametrize("ending, state, message", [
    ("done\n", "done", ""), ('done "At ten."\n', "done", "At ten."), ('ask "Which one?"\n', "needs_input", "Which one?")])
async def test_an_ignore_after_the_work_is_over_ends_it_as_it_was(monkeypatch, ending, state, message):
    runner, platform, planner = setup(monkeypatch, ["wait 200\n" + 'type "x"\nwait 200\n' + ending, "ignore\n", "ignore\n"])
    task = asyncio.create_task(runner.run("do it", "t1"))
    await until(lambda: did(platform) == ["x"])
    await runner.add("something said to somebody else")
    out = await asyncio.wait_for(task, 5)
    assert (out.state, out.message) == (state, message) and len(planner.calls) == 2


async def test_an_ignore_in_the_middle_of_the_work_does_not_end_it(monkeypatch):
    runner, platform, planner = setup(monkeypatch, ['type "x"\nwait 200\n', "ignore\n", 'type "y"\ndone\n', "done\n"])
    task = asyncio.create_task(runner.run("do it", "t1"))
    await until(lambda: did(platform) == ["x"])
    await runner.add("something said to somebody else")
    await asyncio.wait_for(task, 5)
    assert did(platform) == ["x", "y"] and len(planner.calls) == 4
