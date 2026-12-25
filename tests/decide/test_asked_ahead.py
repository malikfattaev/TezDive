"""The planner is asked while they are still speaking, and its answer is there soon after they stop."""

from __future__ import annotations

import asyncio

import pytest

from vocenna.core.types import now_ms
from vocenna.decide.planners.fake import FakePlanner
from vocenna.decide.runner import TaskRunner
from vocenna.decide.settle import NoSettler
from vocenna.platforms.fake import FakePlatform

SLOW = 300  # ms until an answer begins


class Counts(FakePlatform):
    reads = 0

    async def read_tree(self, max_elements=400):
        self.reads += 1
        return await super().read_tree(max_elements)


def answer(messages):
    """What to press depends on the last word that was heard."""
    last = messages[-1].text.lower()
    if "before seeing" in last:
        return "done\n"
    return [(SLOW, 'key cmd+s\ndone\n' if "save" in last else "ignore\n")]


@pytest.fixture
def made():
    platform, planner = Counts(), FakePlanner([], when_exhausted=answer)
    return platform, planner, TaskRunner(platform, planner, settler=NoSettler(), conversation=True)


async def until(true):
    async with asyncio.timeout(3):
        while not true():
            await asyncio.sleep(0.005)


async def test_the_answer_was_asked_for_before_they_stopped(made):
    platform, planner, runner = made
    runner.hear("Save it", 1)
    await until(lambda: planner.calls)
    runner.hear("Save it.", 1, paused=True)
    await asyncio.sleep(SLOW / 1000)
    start = now_ms()
    task = asyncio.create_task(runner.run("Save it.", "t1"))
    await until(lambda: platform.performed)
    assert now_ms() - start < SLOW and [a.raw for a in platform.performed] == ["key cmd+s"]
    assert (await task).state == "done"
    first = planner.calls[0].messages[-1]
    assert first.text == "Task: Save it" and "#e3 button" in first.screen
    assert next(m.text for m in runner.messages if m.role == "user") == first.text


async def test_nothing_is_done_before_they_have_finished(made):
    platform, planner, runner = made
    runner.hear("Save it", 1, paused=True)
    await asyncio.sleep(2 * SLOW / 1000)
    assert planner.calls and platform.performed == [] and not runner.running
    out = await runner.run("Save it, no, wait, leave it", "t1")  # they went on
    assert "leave it" in planner.calls[-1].messages[-1].text and out.state == "done"


async def test_while_the_screen_is_being_read_by_the_model_only_the_newest_words_wait(made):
    platform, planner, runner = made
    for words in ("Go", "Go and", "Go and find", "Go and find the save"):
        runner.hear(words, 1)
        await asyncio.sleep(0.02)
    await until(lambda: len(planner.calls) == 2)
    assert [c.messages[-1].text for c in planner.calls] == ["Task: Go", "Task: Go and find the save"]
    assert platform.reads == 1
    await runner.close()


async def test_somebody_who_talks_on_and_on_is_not_asked_about_at_every_word(made):
    _platform, planner, runner = made
    planner.when_exhausted = "ignore\n"
    for i in range(20):
        runner.hear("word " * (i + 1), 1)
        await asyncio.sleep(0.01)
    assert len(planner.calls) <= 6
    runner.hear("word " * 20 + "save", 1, paused=True)
    await until(lambda: planner.calls[-1].messages[-1].text.endswith("save"))
    await runner.close()


async def test_another_window_since_then_is_looked_at_anew(made):
    platform, planner, runner = made
    runner.hear("Save it", 1, paused=True)
    await until(lambda: planner.calls)
    platform.app = "Mail"
    out = await runner.run("Save it", "t1")
    assert out.state == "done" and "App: Mail" in planner.calls[-1].messages[-1].screen


async def test_a_title_that_keeps_changing_is_the_same_window(made):
    platform, planner, runner = made
    runner.hear("Save it", 1, paused=True)
    await until(lambda: planner.calls)
    platform.window = "(3) Untitled"
    await runner.run("Save it", "t1")
    assert [c.messages[-1].text for c in planner.calls if "before seeing" not in c.messages[-1].text] == ["Task: Save it"]


async def test_speech_that_led_to_nothing_leaves_no_trace(made):
    platform, planner, runner = made
    await runner.run("Save it", "t1")
    before = [m.whole for m in runner.messages]
    runner.hear("some talk", 5, paused=True)
    calls = len(planner.calls)
    await until(lambda: len(planner.calls) > calls)
    platform.elements["e3"].name = "Store"
    runner.hear("Save again", 6, paused=True)
    await runner.run("Save again", "t2", resume=True)
    assert [m.whole for m in runner.messages][:len(before)] == before and "some talk" not in str(runner.messages)
    asked = next(c.messages[-1] for c in planner.calls if c.messages[-1].text == "User: Save again")
    assert "Store" in asked.screen  # told what changed since it last looked


async def test_the_first_of_two_answers_is_taken(made):
    platform, planner, runner = made
    planner.when_exhausted = "done\n"
    planner.responses = [[(5000, "ignore\n")], [(10, "key cmd+s\n"), (0, "done\n")]]
    runner.hear("Save it", 1)
    await until(lambda: planner.calls)
    runner.hear("Save it", 1, paused=True)
    await asyncio.wait_for(runner.run("Save it", "t1"), 2)
    assert [a.raw for a in platform.performed] == ["key cmd+s"]
    await runner.close()


async def test_an_answer_that_fails_is_asked_for_again(made):
    platform, planner, runner = made
    planner.error = RuntimeError("down")
    runner.hear("Save it", 1, paused=True)
    await until(lambda: planner.calls)
    out = await runner.run("Save it", "t1")
    assert out.state == "done" and [a.raw for a in platform.performed] == ["key cmd+s"]
