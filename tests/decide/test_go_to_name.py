"""Going to something on the screen by its name needs no planner when only one thing can be meant."""

from __future__ import annotations

import asyncio
import time

import pytest

from tezdive.agent import Agent
from tezdive.core.russian import AppNames, name_sounds, place_name, same_sound
from tezdive.core.types import AXSnapshot, Rect, UIElement
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.router import RuleRouter
from tezdive.decide.runner import TaskRunner
from tezdive.decide.settle import NoSettler
from tezdive.platforms.fake import FakePlatform


def router():
    r = RuleRouter("macos")
    r.apps = AppNames(["Notes", "Garden"])
    return r


def at(eid, role, name, **kw):
    return UIElement(eid, role, name, bounds=Rect(10, 20 * int(eid[1:]), 90, 18), **kw)


SIDEBAR = [
    at("e1", "button", "Marketing Idle"), at("e2", "button", "General Working in the background 2 tasks"),
    at("e3", "tab", "Работа"), at("e4", "link", "Roadmap"), at("e5", "button", "Budget 2026"),
    at("e6", "button", "Budget 2027"), at("e7", "button", "Delete drafts"), at("e8", "text", "Marketing"),
    at("e9", "button", "Garden"), at("e10", "button", "Archive", enabled=False),
    at("e11", "button", "Printer", extra={"offscreen": True}), at("e12", "button", "Ask about Holidays"),
]


def clicked(said, elements=SIDEBAR):
    snap = AXSnapshot("Chats", "Chats", {e.id: e for e in elements})
    return [a.raw for a in router().route(said, snap).actions]


@pytest.mark.parametrize("said,line", [
    ("Зайди в чат маркетинг.", "click #e1"), ("зайди-ка в маркетинг", "click #e1"),
    ("Вернись обратно в дженерал", "click #e2"), ("перейди на вкладку работа", "click #e3"),
    ("Открой, пожалуйста, чат маркетинг", "click #e1"), ("открой раздел роадмап", "click #e4"),
])
def test_the_one_thing_called_so_is_clicked(said, line):
    assert clicked(said) == [line]


@pytest.mark.parametrize("said", [
    "зайди в чат бюджет",  # two of them
    "зайди в роадмап",  # a link: a site may be meant
    "зайди в чат делит драфтс",  # it does something
    "зайди в чат архив", "зайди в чат принтер",  # off, out of view
    "зайди в чат холидейс",  # not its name, only a word in it
    "зайди в чат маркетинг и напиши привет", "зайди в чат маркетинг в другом проекте",  # more is asked
    "зайди в чат маркет", "зайди в чат", "зайди в него", "не заходи в чат маркетинг",
])
def test_whatever_is_unclear_is_for_the_planner(said):
    assert not clicked(said)


def test_a_program_goes_first_unless_they_say_it_is_a_place():
    assert clicked("открой гарден") == ['open "Garden"']
    assert clicked("открой чат гарден") == ["click #e9"]


def test_a_link_and_the_button_in_it_are_one():
    inner = UIElement("e2", "button", "Plans", bounds=Rect(12, 22, 50, 12), parent="e1")
    assert clicked("открой раздел планс", [at("e1", "link", "Plans"), inner]) == ["click #e1"]


@pytest.mark.parametrize("a,b,same", [
    ("маркетинг", "Marketing", True), ("отчеты", "Отчет", True), ("дженерал", "General", True),
    ("тест", "Text", False), ("дизайн", "Дизайнер", False), ("воркинг", "Worker", False), ("", "", False),
])
def test_names_are_compared_by_sound(a, b, same):
    assert same_sound(name_sounds(a.split()), name_sounds(b.split())) is same


def test_what_is_named_is_understood():
    assert place_name("зайди в чат работа") == ("работа", True)
    assert place_name("открой почту") == ("почту", False)
    assert place_name("что в чате работа?") is None and place_name("open the chat") is None


class Chats(FakePlatform):
    """`opens`: a click on a chat shows it."""

    def __init__(self, opens=True):
        super().__init__()
        self.opens = opens
        self.elements["e20"] = at("e20", "button", "Marketing Idle")

    async def perform(self, action, snapshot=None):
        r = await super().perform(action, snapshot)
        if self.opens and action.raw == "click #e20":
            self.elements["e21"] = at("e21", "text", "Messages of Marketing")
        return r


@pytest.mark.parametrize("opens,calls", [(True, 0), (False, 1)])
async def test_the_planner_takes_over_when_the_click_changed_nothing(opens, calls):
    platform, planner = Chats(opens), FakePlanner(['done "It is open"\n'] * 3)
    runner = TaskRunner(platform, planner, settler=NoSettler(), router=router(), conversation=True)
    out = await asyncio.wait_for(runner.run("зайди в чат маркетинг", "t1"), 10)
    assert out.state == "done" and min(len(planner.calls), 1) == calls
    if calls:
        assert "nothing changed on the screen" in planner.calls[0].messages[-1].text


async def test_one_click_is_known_before_they_finish():
    agent = Agent(Chats(), FakePlanner([]), router=router())
    assert await agent.one_click("зайди в чат маркетинг")
    for said in ("зайди в чат маркетинг и напиши", "зайди в чат бухгалтерия", "открой гарден", "что нового"):
        assert not await agent.one_click(said), said


def test_a_full_screen_costs_nothing_to_look_through():
    words = [f"w{i}ord{i % 7}" for i in range(900)]
    full = [at(f"e{i}", "button", " ".join(words[i:i + 12])) for i in range(1, 400)]
    t0 = time.perf_counter()
    assert not clicked("зайди в чат большой план работы", full)
    assert time.perf_counter() - t0 < 0.4  # (tens of ms; the rest is for a slow machine)
