"""The check runs general tasks and counts how many came out right. Fakes only: no model, Mac or browser."""

import asyncio
import json

from tezdive.agent import Agent
from tezdive.bench import PAGES, TASKS, OwnWindowsOnly, TaskCheck, run
from tezdive.bench.pages import heading, page
from tezdive.core.events import EventBus
from tezdive.core.types import Action, ActionKind, Point, Target, UIElement
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.router import RuleRouter
from tezdive.platforms.fake import FakePlatform
from tezdive.safety.guard import GuardedPlatform


async def test_each_task_is_judged_by_what_came_of_it(tmp_path):
    plat = FakePlatform()
    plat.window = "TZB:saved:wait"
    agent = Agent(plat, FakePlanner(['click #e3\ndone', "done", 'done "Стоит 1 490 рублей"', "done"]),
                  router=RuleRouter(platform_name="fake"), bus=EventBus())
    seen, tidied = [], []

    async def before(place):
        seen.append(isinstance(agent.platform, GuardedPlatform))  # nothing can be sent while it runs

    async def after(place):
        tidied.append(place.folder.is_dir())

    tasks = [TaskCheck("saved", "сохрани заметку", before=before, after=after, done=lambda place: len(plat.performed) == 1),
             TaskCheck("price", "сколько стоит тариф Про?", answer="1490"),
             TaskCheck("lost", "сделай то, чего не выйдет", done=lambda place: False)]
    report = await run(agent, tasks=tasks, results=tmp_path)
    assert [(r.task, r.ok) for r in report.results] == [("saved", True), ("price", True), ("lost", False)]
    assert report.results[1].said == "Стоит 1 490 рублей" and report.summary().startswith("Check: 2 of 3, ")
    assert seen == [True] and tidied == [True] and agent.platform is plat  # and all is put back after it
    kept = json.loads(next(tmp_path.glob("*.json")).read_text("utf-8"))
    assert [r["ok"] for r in kept["results"]] == [True, True, False] and kept["summary"] == report.summary()
    await agent.close()


def test_every_page_task_has_its_page_and_says_how_it_stands():
    for task in TASKS:
        if task.page:
            assert task.name in PAGES and f"<title>TZB:{task.name}:wait</title>" in page(task.name)
    assert len({t.name for t in TASKS}) == len(TASKS)


def test_the_summary_is_shown_in_russian():
    from tezdive.overlay.russian import say

    assert say("Check: 9 of 10, 6 s and 1.3 cents a task") == "Проверка: 9 из 10. В среднем 6 с и 1.3 цента на задачу"


class Tabs(FakePlatform):
    """A browser that closes a tab a moment after it is asked to: whichever is then in front."""

    def __init__(self):
        super().__init__()
        self.tabs, self.asked = [], 0

    async def read_tree(self, max_elements=400):
        snap = await super().read_tree(max_elements)
        snap.window = self.tabs[-1] if self.tabs else ""
        if self.tabs:  # the page comes a moment after its title
            self.asked += 1
            if self.asked > 3:
                snap.elements["h1"] = UIElement("h1", "text", heading(self.tabs[-1].split(":")[1]))
        return snap

    async def perform(self, action, snapshot=None):
        if action.text.endswith(".html"):
            self.tabs.append(f"TZB:{action.text.rsplit('/', 1)[1][:-5]}:ok")
        elif action.text == "cmd+w":
            asyncio.get_running_loop().call_later(0.3, lambda: self.tabs.pop())
        return await super().perform(action, snapshot)


async def test_a_page_is_gone_before_the_next_one_opens(tmp_path):
    plat, planner = Tabs(), FakePlanner(["done", "done"])
    agent = Agent(plat, planner, router=RuleRouter(platform_name="fake"), bus=EventBus())
    report = await run(agent, tasks=[t for t in TASKS if t.name in ("pr", "scroll")], results=tmp_path)
    assert [(r.task, r.state) for r in report.results] == [("pr", "done"), ("scroll", "done")]
    assert plat.tabs == []
    await agent.close()


async def test_nothing_is_asked_when_the_page_did_not_open(tmp_path, monkeypatch):
    monkeypatch.setattr("tezdive.bench._LOADS_S", 0.1)
    planner = FakePlanner(["done"])
    agent = Agent(FakePlatform(), planner, router=RuleRouter(platform_name="fake"), bus=EventBus())
    report = await run(agent, tasks=[t for t in TASKS if t.name == "pr"], results=tmp_path)
    assert report.results[0].state == "not_started" and planner.calls == []
    await agent.close()


async def test_the_check_touches_no_window_but_its_own():
    click, wait = Action(ActionKind.CLICK, target=Target(point=Point(5, 5))), Action(ActionKind.KEY, text="a")
    for window, ok in (("TZB:pr:wait", True), ("My notes", False)):
        plat = FakePlatform()
        plat.window = window
        own = OwnWindowsOnly(plat, "TZB:")
        assert [(await own.perform(a)).ok for a in (click, wait)] == [ok, ok] and len(plat.performed) == 2 * ok
        assert not (await own.perform(Action(ActionKind.QUIT, text="Notes"))).ok
