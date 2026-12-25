"""From a morning's log: a screenshot kept in a file."""

from __future__ import annotations

import asyncio
import json

import pytest

from tezdive.core.events import EventBus
from tezdive.core.protocol import ParseError, format_action, parse_line
from tezdive.core.types import ActionKind, Rect
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.runner import TaskRunner
from tezdive.decide.settle import NoSettler
from tezdive.platforms.fake import FakePlatform


@pytest.mark.parametrize("line, kind, text, back", [
    ("screenshot", ActionKind.SCREENSHOT, "", "screenshot"),
    ('screenshot "~/Desktop/bill.png"', ActionKind.SCREENSHOT, "~/Desktop/bill.png", 'screenshot "~/Desktop/bill.png"'),
    ("screenshot ~/Desktop/my bill.png", ActionKind.SCREENSHOT, "~/Desktop/my bill.png", 'screenshot "~/Desktop/my bill.png"'),
    ('screenshot "desktop" #e12', ActionKind.SCREENSHOT, "desktop", 'screenshot "desktop" #e12'),
    ("screenshot #e12", ActionKind.SCREENSHOT, "desktop", 'screenshot "desktop" #e12'),
    ('screenshot "desktop" @40,60 to @500,380', ActionKind.SCREENSHOT, "desktop", 'screenshot "desktop" @40,60 to @500,380'),
])
def test_the_new_lines(line, kind, text, back):
    a = parse_line(line)
    assert (a.kind, a.text, format_action(a)) == (kind, text, back)


async def runner_with(planner, platform):
    bus = EventBus()
    return TaskRunner(platform, planner, bus=bus, settler=NoSettler()), bus


async def test_a_screenshot_goes_to_the_desktop_named_by_the_time_and_the_planner_is_told_where():
    platform = FakePlatform()
    planner = FakePlanner(['screenshot "desktop"\n', 'done "ok"'])
    runner, _bus = await runner_with(planner, platform)
    await asyncio.wait_for(runner.run("take a screenshot and send it to Ana", "t1"), 5)
    [path] = platform.screenshots
    assert "/Desktop/Screenshot " in path and path.endswith(".png") and not path.startswith("~")
    told = "\n".join(m.text for m in planner.calls[1].messages)
    assert f"screenshot saved: {json.dumps(path)}" in told


@pytest.mark.parametrize("named, part", [
    ("", None),
    (" #e4", Rect(540, 40, 120, 30)),
    (" @500,380 to @40,60", Rect(40, 60, 460, 320)),  # (corners in any order)
])
async def test_a_part_of_the_screen(named, part):
    platform = FakePlatform()
    runner, _bus = await runner_with(FakePlanner([f'screenshot "desktop"{named}\n', 'done']), platform)
    await asyncio.wait_for(runner.run("save only this button as a picture", "t1"), 5)
    assert len(platform.screenshots) == 1 and platform.screenshot_part == part


@pytest.mark.parametrize("named", ["#e99", "@40,60 to @40,60", "@40,60 to #e4"])
async def test_a_part_that_is_not_there_saves_nothing_and_the_planner_is_told(named):
    platform = FakePlatform()
    planner = FakePlanner([f'screenshot "desktop" {named}\n', 'done'])
    runner, _bus = await runner_with(planner, platform)
    await asyncio.wait_for(runner.run("save only this button as a picture", "t1"), 5)
    assert platform.screenshots == [] and "FAILED: screenshot" in "\n".join(m.text for m in planner.calls[1].messages)


def test_one_corner_is_no_part():
    with pytest.raises(ParseError):
        parse_line('screenshot "desktop" @40,60')


async def test_a_bare_screenshot_from_the_planner_only_looks_and_saves_nothing():
    """16 Dec: mid-task the planner wrote `screenshot` to look, a second file was saved, the wrong one sent."""
    platform = FakePlatform()
    planner = FakePlanner(["screenshot\n", 'done "ok"'])
    runner, _bus = await runner_with(planner, platform)
    await asyncio.wait_for(runner.run("share that screenshot in the chat", "t1"), 5)
    assert platform.screenshots == []
    assert any("nothing was saved" in str(m.text) for m in runner.messages)

