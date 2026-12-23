"""From a morning's log: a screenshot kept in a file, Chrome opened as a named profile, and a short
answer to TezDive's own question matched to the closest choice it offered."""

from __future__ import annotations

import asyncio
import json

import pytest

from tezdive.core.events import AgentSaid, EventBus, TaskStatus
from tezdive.core.protocol import format_action, parse_line
from tezdive.core.types import ActionKind
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.router import RuleRouter
from tezdive.decide.runner import TaskRunner
from tezdive.decide.settle import NoSettler
from tezdive.live.conductor import Conductor, closest_choice
from tezdive.platforms.fake import FakePlatform
from tezdive.platforms.macos.actions import chrome_profiles, classify_open, pick_profile
from tezdive.platforms.macos.input import AppOpener


@pytest.mark.parametrize("line, kind, text, back", [
    ("screenshot", ActionKind.SCREENSHOT, "", "screenshot"),
    ('screenshot "~/Desktop/bill.png"', ActionKind.SCREENSHOT, "~/Desktop/bill.png", 'screenshot "~/Desktop/bill.png"'),
    ('profile "Work"', ActionKind.OPEN, "chrome-profile:Work", 'profile "Work"'),
    ("profile main", ActionKind.OPEN, "chrome-profile:main", 'profile "main"'),
])
def test_the_new_lines(line, kind, text, back):
    a = parse_line(line)
    assert (a.kind, a.text, format_action(a)) == (kind, text, back)


@pytest.mark.parametrize("said, rule, line", [
    ("take a screenshot", "screenshot", "screenshot \"desktop\""),
    ("Take a screenshot and save it on the desktop.", "screenshot", "screenshot \"desktop\""),
    ("save a screenshot to my desktop", "screenshot", "screenshot \"desktop\""),
    ("open my main profile", "chrome_profile", 'profile "main"'),
    ("Open my main profile.", "chrome_profile", 'profile "main"'),
    ("open Chrome with my work profile", "chrome_profile", 'profile "work"'),
    ("switch to the profile called Office", "chrome_profile", 'profile "Office"'),
    ("take a screenshot and send it to Ana", "", None),  # the planner: it has to attach it
    ("open my LinkedIn profile", "", None),  # a page, not a Chrome profile
])
def test_the_rules(said, rule, line):
    r = RuleRouter("macos").route(said, None)
    assert r.rule == rule and [a.raw for a in r.actions] == ([line] if line else [])


async def runner_with(planner, platform):
    bus = EventBus()
    return TaskRunner(platform, planner, bus=bus, settler=NoSettler(), router=RuleRouter("macos")), bus


async def test_a_screenshot_goes_to_the_desktop_named_by_the_time_and_the_planner_is_told_where():
    platform = FakePlatform()
    planner = FakePlanner(['screenshot "desktop"\n', 'done "ok"'])
    runner, _bus = await runner_with(planner, platform)
    await asyncio.wait_for(runner.run("take a screenshot and send it to Ana", "t1"), 5)
    [path] = platform.screenshots
    assert "/Desktop/Screenshot " in path and path.endswith(".png") and not path.startswith("~")
    told = "\n".join(m.text for m in planner.calls[1].messages)
    assert f"screenshot saved: {json.dumps(path)}" in told


async def test_a_spoken_screenshot_is_kept_in_the_conversation_with_its_path():
    platform = FakePlatform()
    runner, _bus = await runner_with(FakePlanner([]), platform)
    runner.conversation = True
    out = await asyncio.wait_for(runner.run("take a screenshot", "t1"), 5)
    assert out.state == "done" and len(platform.screenshots) == 1
    assert any(platform.screenshots[0] in m.text for m in runner.messages if m.role == "assistant")


def test_chrome_profiles_by_name(tmp_path):
    state = tmp_path / "Local State"
    state.write_text(json.dumps({"profile": {"profiles_order": ["Default", "Profile 1", "Profile 2"], "info_cache": {
        "Default": {"name": "Person 1"}, "Profile 1": {"name": "Work"}, "Profile 2": {"name": "Work Travel"}}}}))
    profiles = chrome_profiles(str(state))
    assert profiles == [("Default", "Person 1"), ("Profile 1", "Work"), ("Profile 2", "Work Travel")]
    assert pick_profile("main", profiles) == "Default"
    assert pick_profile("my main profile", profiles) == "Default"
    assert pick_profile("work", profiles) == "Profile 1"
    assert pick_profile("travel", profiles) == "Profile 2"
    assert pick_profile("Wrok", profiles) == "Profile 1"
    assert pick_profile("school", profiles) is None
    assert chrome_profiles(str(tmp_path / "none")) == []
    assert classify_open("chrome-profile:Work").kind == "profile"


def test_chrome_opens_as_the_profile_or_says_which_there_are(monkeypatch):
    import tezdive.platforms.macos.input as inp

    ran = []
    monkeypatch.setattr(inp, "chrome_profiles", lambda: [("Default", "Person 1"), ("Profile 1", "Work")])
    monkeypatch.setattr(inp.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or type("R", (), {"returncode": 0})())
    opener = AppOpener(lambda: "Google Chrome")
    assert opener.open(classify_open("chrome-profile:work"))[0]
    assert ran[-1] == ["open", "-na", "Google Chrome", "--args", "--profile-directory=Profile 1"]
    ok, why = opener.open(classify_open("chrome-profile:school"))
    assert not ok and '"Person 1", "Work"' in why and len(ran) == 1


@pytest.mark.parametrize("said, choices, meant", [
    ("Oscar", ["Oskar", "Ana"], "Oskar"),
    ("Oscar", ["Oskar Lee", "Ana Rao"], "Oskar Lee"),
    ("Anna", ["Oskar", "Ana"], "Ana"),
    ("Oscar", ["Oskar", "Oskari"], None),  # both as close: ask again, do not guess
    ("Oskar", ["Oskar", "Ana"], None),  # says which already
    ("the second one", ["Oskar", "Ana"], None),
    ("Bob", ["Oskar", "Ana"], None),  # close to none
    ("Oscar", ["Oskar"], None),  # nothing to choose between
    ("send it to Oscar right now please", ["Oskar", "Ana"], None),  # not a short answer
])
def test_a_short_answer_is_the_closest_choice_only_when_clearly_so(said, choices, meant):
    assert closest_choice(said, choices) == meant


async def test_the_answer_to_its_own_question_goes_on_as_the_choice():
    bus = EventBus()

    class Agent:
        conversation = True

        def __init__(self):
            self.told = []

        def running_instruction(self):
            return ""

        async def steer(self, text):
            self.told.append(text)
    agent = Agent()
    c = Conductor(agent, bus)
    await c.on_event(AgentSaid("Who should I send it to: Oskar or Ana?", "t1", is_question=True))
    await c.on_event(TaskStatus("t1", "needs_input", "Which one?"))
    assert await c.hear("Oscar.") == "start"
    assert agent.told == ['Oskar (heard as "Oscar.")']


async def test_a_bare_screenshot_from_the_planner_only_looks_and_saves_nothing():
    """16 Dec: mid-task the planner wrote `screenshot` to look, a second file was saved, the wrong one sent."""
    platform = FakePlatform()
    planner = FakePlanner(["screenshot\n", 'done "ok"'])
    runner, _bus = await runner_with(planner, platform)
    await asyncio.wait_for(runner.run("share that screenshot in the chat", "t1"), 5)
    assert platform.screenshots == []
    assert any("nothing was saved" in str(m.text) for m in runner.messages)


async def test_a_bare_wait_while_they_talk_is_done_for_now_not_a_loop():
    """16 Dec: with nothing left to do the planner wrote `wait 0` eleven times in 11 s while the
    user spoke, and the step they had queued waited behind it."""
    platform = FakePlatform()
    planner = FakePlanner(['open "https://youtube.com"\n', "wait 0\n", "wait 0\n", "wait 0\n", 'done "ok"'])
    runner, _bus = await runner_with(planner, platform)
    runner.user_speaking = True
    task = asyncio.create_task(runner.run("go to youtube.com", "t1"))
    await asyncio.sleep(0.3)
    calls = len(planner.calls) if hasattr(planner, "calls") else None
    runner.user_speaking = False
    out = await asyncio.wait_for(task, 5)
    assert out.state == "done"
    if calls is not None:
        assert calls <= 3, calls
