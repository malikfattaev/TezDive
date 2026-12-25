"""The quick look: who is asked, when it counts, and that the planner gets the rest."""

import asyncio

import pytest

from tezdive.core.types import ActionKind, AXSnapshot, Rect, UIElement
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.quick import _QUESTIONS, Quick, choices, read, request
from tezdive.decide.router import RuleRouter
from tezdive.decide.runner import TaskRunner
from tezdive.decide.settle import NoSettler
from tezdive.platforms.fake import FakePlatform

SURE = {"writes": 0.0, "asks": 0.0, "fits": 1.0, "more": 0.0, "ready": 0.0, "twice": 0.0}


class Jev:
    """In place of the service: `says(text)` gives (the name to click, sureness, the yes-and-noes)."""

    def __init__(self, says, delay=0.0, fails=False):
        self.says, self.delay, self.fails, self.asked, self.sent = says, delay, fails, [], []

    async def post(self, _url, json, headers):
        self.asked.append(json["state"]["user_said"])
        self.sent.append(json)
        await asyncio.sleep(self.delay)
        if self.fails:
            raise ConnectionError
        name, p, yes = self.says(json["state"]["user_said"])
        options = json["questions"]["target"]["criteria"]
        chosen = next((k for k, v in options.items() if f'"{name}"' in v), "e0")
        answers = {"target": {"choice": chosen, "probabilities": {chosen: p}},
                   **{k: {"noul": v} for k, v in {**SURE, **yes}.items()}}

        class Reply:
            raise_for_status = staticmethod(lambda: None)
            json = staticmethod(lambda: {"answers": answers, "usage": {"input_tokens": 1700}})
        return Reply

    async def aclose(self):
        pass


def screen(*els, window="Notes"):
    d = {"w": UIElement("w", "window", window, bounds=Rect(0, 0, 800, 600))}
    for i, (role, name, *more) in enumerate(els):
        d[f"x{i}"] = UIElement(f"x{i}", role, name, bounds=Rect(10, 10 + 30 * i, 100, 20), parent="w", **(more[0] if more else {}))
    return AXSnapshot("Notes", window, d)


@pytest.mark.parametrize("p, yes, clicks", [
    (1.0, {}, True), (0.7, {}, False), (1.0, {"fits": 0.4}, False), (1.0, {"writes": 0.6}, False), (1.0, {"asks": 0.6}, False),
    (1.0, {"more": 0.7}, False), (1.0, {"ready": 0.9}, False)])
async def test_it_clicks_only_when_it_is_sure_of_all_of_it(p, yes, clicks):
    q = Quick("k", Jev(lambda _t: ("Save", p, yes)))
    action = await q.click("сохрани", screen(("button", "Open"), ("button", "Save")))
    assert (action is not None) == clicks
    if clicks:
        assert action.kind == ActionKind.CLICK and action.target.element == "x1"


async def test_what_it_costs_is_counted():
    q, told = Quick("k", Jev(lambda _t: ("Save", 1.0, {}))), []
    q.on_usage = lambda model, usage: told.append((model, usage))
    await q.click("сохрани", screen(("button", "Save")))
    assert told == [("jev-1.16.0", {"input": 1700})]


async def test_a_file_is_opened_with_two_clicks():
    q = Quick("k", Jev(lambda _t: ("bill.pdf", 1.0, {"twice": 0.9})))
    assert (await q.click("открой счёт", screen(("text", "bill.pdf")))).kind == ActionKind.DOUBLE_CLICK


def test_what_can_be_clicked():
    snap = screen(("button", "Save"), ("button", "Off", {"enabled": False}), ("text", ""), ("securetextfield", "Password", {"value": "hunter2"}))
    snap.elements["in"] = UIElement("in", "text", "Save", bounds=Rect(20, 12, 30, 10), parent="x0")  # the text of the button
    snap.elements["far"] = UIElement("far", "button", "Below", bounds=Rect(10, 5000, 30, 10), parent="w")
    snap.elements["two"] = UIElement("two", "button", "Save", bounds=Rect(500, 300, 30, 10), parent="w")  # another one
    els = choices(snap)
    assert [e.id for e in els] == ["x0", "x3", "two"]
    assert "hunter2" not in str(request("x", snap, els))
    assert len(choices(screen(*[("button", f"b{i}") for i in range(19)]))) == 19


async def test_no_more_than_it_can_choose_from():
    snap = screen(*[("button", f"b{i}") for i in range(400)])
    snap.elements["w"].bounds = Rect(0, 0, 800, 20_000)
    assert len(choices(snap)) == 250


async def test_the_words_are_asked_while_they_are_said_and_the_answer_is_there_at_the_end():
    jev = Jev(lambda _t: ("Save", 1.0, {}), delay=0.03)
    q, snap = Quick("k", jev), screen(("button", "Save"))
    for said in ("нажми", "нажми со", "нажми сохра", "нажми сохранить"):
        q.hear(said, snap)
    await asyncio.sleep(0.3)
    assert jev.asked == ["нажми", "нажми сохранить"]  # one at a time, and then the newest
    jev.delay = 10
    assert await asyncio.wait_for(q.click("Нажми сохранить.", snap), 2) is not None and len(jev.asked) == 2


async def test_another_window_is_another_question():
    jev = Jev(lambda _t: ("Save", 1.0, {}))
    q = Quick("k", jev)
    await q.click("сохрани", screen(("button", "Save")))
    await q.click("сохрани", screen(("button", "Save"), window="Other"))
    assert len(jev.asked) == 2


async def test_what_is_plainly_not_a_click_is_not_waited_for():
    jev = Jev(lambda _t: ("Save", 1.0, {"writes": 0.99}))
    q, snap = Quick("k", jev), screen(("button", "Save"))
    assert await q.click("напиши маме что", snap) is None
    assert q.plainly_not("Напиши маме, что я скоро буду") and not q.plainly_not("открой чат")
    jev.delay = 10
    assert await asyncio.wait_for(q.click("напиши маме что я скоро буду", snap), 2) is None
    assert len(jev.asked) == 1
    q._last = ("открой", q._last[1], q._last[2])
    assert not q.plainly_not("открой чат с мамой")  # one word is too little to tell


async def test_when_it_fails_or_is_slow_the_planner_is_asked_and_it_rests(monkeypatch):
    jev = Jev(lambda _t: ("Save", 1.0, {}), fails=True)
    q, snap = Quick("k", jev), screen(("button", "Save"))
    assert await q.click("сохрани", snap) is None and not q.on
    assert await q.click("сохрани это", snap) is None and len(jev.asked) == 1
    q._off_until, jev.fails = 0.0, False
    assert await q.click("сохрани это", snap) is not None and q._failures == 0  # and it is back
    monkeypatch.setattr("tezdive.decide.quick._WAIT_S", 0.02)
    slow = Quick("k", Jev(lambda _t: ("Save", 1.0, {}), delay=5))
    assert await asyncio.wait_for(slow.click("сохрани", snap), 0.5) is None


def test_every_question_is_read():
    answers = {"target": {"choice": "e0", "probabilities": {"e0": 1.0}}, **{k: {"noul": SURE[k]} for k in _QUESTIONS}}
    assert read(answers, choices(screen(("button", "Save")))).element == "x0"


async def run(says, said, planner, platform=None):
    platform = platform or FakePlatform()
    runner = TaskRunner(platform, planner, settler=NoSettler(), router=RuleRouter("macos"), quick=Quick("k", Jev(says)))
    runner.conversation = True
    return platform, await asyncio.wait_for(runner.run(said, "t"), 5)


async def test_a_task_of_one_click_never_reaches_the_planner():
    planner = FakePlanner([])
    platform = FakePlatform()
    perform = platform.perform

    async def press(action, snapshot=None):
        platform.elements["e9"] = UIElement("e9", "text", "Saved", bounds=Rect(20, 580, 50, 10), parent="e1")
        return await perform(action, snapshot)
    platform.perform = press
    platform, out = await run(lambda _t: ("Save", 1.0, {}), "сохрани это дело", planner, platform)
    assert out.state == "done" and [a.target.element for a in platform.performed] == ["e3"] and not planner.calls


async def test_a_click_that_changed_nothing_goes_to_the_planner():
    planner = FakePlanner(["done"])
    platform, out = await run(lambda _t: ("Save", 1.0, {}), "сохрани это дело", planner)
    assert out.state == "done" and len(platform.performed) == 1 and len(planner.calls) == 1
    assert "nothing changed" in planner.calls[0].messages[-1].text


async def test_the_rest_goes_to_the_planner():
    planner = FakePlanner(['type "привет" into #e2\ndone'])
    platform, _out = await run(lambda _t: ("Save", 1.0, {"writes": 1.0}), "напиши привет в заголовок", planner)
    assert [a.kind for a in platform.performed] == [ActionKind.TYPE]
