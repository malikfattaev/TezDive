"""The quick look: who is asked, when it counts, and that the planner gets the rest."""

import asyncio

import pytest

from tezdive.core.types import ActionKind, AXSnapshot, Rect, UIElement, WindowInfo
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.quick import (
    _STEP_QUESTIONS,
    Quick,
    choices,
    places,
    read,
    read_step,
    step_request,
)
from tezdive.decide.router import RuleRouter
from tezdive.decide.runner import TaskRunner
from tezdive.decide.settle import NoSettler
from tezdive.platforms.fake import FakePlatform

STEP_SURE = {"more": 0.0, "right": 1.0, "there": 1.0, "writes": 0.0, "asks": 0.0, "left": 1.0, "goes": 1.0, "twice": 0.0}


def step_answers(kind, name="", yes=None, p=1.0, questions=None):
    """What the service says of the next step: `kind` with the element or the place called `name`."""
    answers = {"next": {"choice": kind, "probabilities": {kind: p}},
               **{k: {"noul": v} for k, v in {**STEP_SURE, "left": float(kind != "finished"), **(yes or {})}.items()}}
    for q in ("target", "place"):
        if q in (questions or {}):
            options = questions[q]["criteria"]
            chosen = next((k for k, v in options.items() if f'"{name}' in v), next(iter(options)))
            answers[q] = {"choice": chosen, "probabilities": {chosen: 1.0}}
    return answers


class Jev:
    """In place of the service. `says(text)` gives one click: (its name, sureness, the yes-and-noes);
    `steps(task, done)` gives (the kind of the next step, a name, the yes-and-noes), or nothing sure."""

    def __init__(self, says, delay=0.0, fails=False, steps=None):
        self.says, self.delay, self.fails, self.asked, self.sent = says, delay, fails, [], []
        self.steps, self.stepped = steps or self._the_same, []
        self.over = lambda _done: True  # whether the check finds that these steps were all of it

    def _the_same(self, task, _done):
        name, p, yes = self.says(task)
        return "click", name, yes, p

    async def post(self, _url, json, headers):
        if "waits" in json["questions"]:
            answers = {k: {"noul": 0.0} for k in json["questions"]}
            answers["left"] = {"noul": float(not self.over(json["state"]["already_done"]))}
            return type("Reply", (), {"raise_for_status": staticmethod(lambda: None), "json": staticmethod(lambda: {"answers": answers})})
        task, done = json["state"]["task"], [d for d in json["state"]["already_done"] if d != "nothing yet"]
        self.stepped.append((task, done))
        if not done:
            self.asked.append(task)
        self.sent.append(json)
        await asyncio.sleep(self.delay)
        if self.fails:
            raise ConnectionError
        answers = step_answers(*(self.steps(task, done) or ("other",)), questions=json["questions"])
        if self.steps != self._the_same:
            answers["more"] = {"noul": 1.0}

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
    (1.0, {}, True), (0.7, {}, False), (1.0, {"right": 0.4}, False), (1.0, {"writes": 0.6}, False), (1.0, {"asks": 0.6}, False),
    (1.0, {"more": 0.7}, False), (1.0, {"left": 0.3}, False)])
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
    assert "hunter2" not in str(step_request("x", [], snap, els, []))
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
    assert await asyncio.wait_for(q.click("нажми", snap), 2) is not None and len(jev.asked) == 2  # a step they have gone on from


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
    jev = Jev(lambda _t: ("Save", 1.0, {}), delay=5)
    slow = Quick("k", jev)
    assert await asyncio.wait_for(slow.click("сохрани", snap), 0.5) is None
    monkeypatch.setattr("tezdive.decide.quick._WAIT_S", 5)
    assert await asyncio.wait_for(slow.step("сохрани", [], snap), 0.5) is None  # (not waited for a second time)
    monkeypatch.setattr("tezdive.decide.quick._STEP_WAIT_S", 0.02)
    assert await asyncio.wait_for(slow.step("сохрани", ['click "Save"'], snap), 0.5) is None


def test_every_question_is_read():
    snap = screen(("button", "Save"))
    body = step_request("сохрани", [], snap, choices(snap), [])
    for more, alone in ((0.0, True), (0.9, False)):
        answer = read(step_answers("click", "Save", {"more": more}, questions=body["questions"]), choices(snap), [], snap)
        assert answer.step.element == "x0" and answer.alone == alone


async def test_the_finished_words_do_not_wait_for_the_answer_about_fewer():
    """They stood in line behind it, and that took longer than the answer itself (26 Dec)."""
    jev = Jev(lambda _t: ("Save", 1.0, {}), delay=0.1)
    q, snap = Quick("k", jev), screen(("button", "Save"))
    q.hear("сохрани", snap)
    await asyncio.sleep(0.02)
    q.hear("сохрани эту", snap)
    t0 = asyncio.get_running_loop().time()
    assert await q.click("сохрани эту заметку", snap) is not None
    assert asyncio.get_running_loop().time() - t0 < 0.18 and jev.asked == ["сохрани", "сохрани эту заметку"]


async def test_what_to_open_is_not_asked_again_because_the_page_moves():
    jev = Jev(None, steps=lambda _t, _d: ("open", "Mail"))
    q = Quick("k", jev)
    q.programs = ["Mail"]
    assert (await q.look("открой почту", screen(("text", "0:01")))).step.line == 'open "Mail"'
    assert (await q.look("открой почту", screen(("text", "0:01"), ("text", "0:02")))).step.line == 'open "Mail"'
    assert len(jev.asked) == 1


@pytest.mark.parametrize("kind, yes, p, sure", [
    ("click", {}, 1.0, True), ("click", {}, 0.85, False), ("click", {"right": 0.4}, 1.0, False), ("click", {"left": 0.4}, 1.0, False),
    ("click", {"writes": 0.5}, 1.0, False), ("click", {"asks": 0.5}, 1.0, False), ("open", {}, 1.0, True),
    ("open", {"there": 0.4}, 1.0, False), ("open", {"goes": 0.4}, 1.0, False), ("finished", {}, 1.0, True),
    ("finished", {"left": 0.5}, 1.0, False), ("write", {}, 1.0, False), ("other", {}, 1.0, False)])
def test_a_step_counts_only_when_it_is_sure_of_all_of_it(kind, yes, p, sure):
    snap = screen(("button", "Open"), ("button", "Save"))
    els, where = choices(snap), places(snap, ["Mail", "Notes"])
    body = step_request("сохрани и открой почту", [], snap, els, where)
    assert set(body["questions"]) == {"next", "target", "place", *_STEP_QUESTIONS}
    step = read_step(step_answers(kind, "Mail" if kind == "open" else "Save", yes, p, body["questions"]), els, where, snap)
    assert (step is not None) == sure
    if sure:
        assert (step.kind, step.element, step.line) == (kind, "x1" if kind == "click" else "", 'open "Mail"' if kind == "open" else "")


def test_what_reads_the_same_is_told_apart_by_what_it_is_in():
    snap = screen(("group", "Garden"), ("group", "Kitchen"), ("button", "Plans"), ("button", "Plans"), ("button", "Save"))
    snap.elements["x2"].parent, snap.elements["x3"].parent = "x0", "x1"
    body = step_request("открой планы на кухне", [], snap, choices(snap), [])
    assert body["state"]["elements"] == ['button "Plans" in "Garden"', 'button "Plans" in "Kitchen"', 'button "Save"']


async def test_an_answer_about_a_page_that_was_loading_is_not_kept():
    answers = [None, ("click", "Save")]
    q = Quick("k", jev := Jev(lambda _t: ("Save", 0.1, {}), steps=lambda _t, _d: answers[min(len(jev.stepped), 2) - 1]))
    assert (await q.look("сохрани", screen(("button", "Open")))).step is None
    later = screen(("button", "Open"), ("button", "Save"))
    assert (await q.look("сохрани", later)).step.element == "x1"
    assert (await q.look("сохрани", later)).step.element == "x1" and len(jev.stepped) == 2


def test_what_is_in_front_is_not_opened_again():
    snap = screen(("button", "Save"))
    snap.windows = [WindowInfo("w1", "Notes", "Notes"), WindowInfo("w2", "Mail", "Inbox 3")]
    snap.running = ["Notes", "Mail"]
    where = places(snap, ["Mail", "Maps"])
    assert where == [('window "Notes: Notes"', "window front #w1"), ('window "Mail: Inbox 3"', "window front #w2"),
                     ('program "Notes"', 'open "Notes"'), ('program "Mail"', 'open "Mail"'), ('program "Maps"', 'open "Maps"')]
    body = step_request("открой почту", [], snap, choices(snap), where)
    read_it = lambda name: read_step(step_answers("open", name, questions=body["questions"]), choices(snap), where, snap)
    assert read_it("Mail: Inbox").line == "window front #w2" and read_it("Maps").line == 'open "Maps"'
    assert read_it("Notes: Notes") is None and read_it('Notes"') is None
    assert "target" not in step_request("открой почту", [], AXSnapshot("Notes", "Notes", {}), [], where)["questions"]


async def test_several_steps_put_off_the_planner_only_when_it_is_sure_of_the_first():
    snap = screen(("button", "Open"), ("button", "Save"))
    unsure = Quick("k", Jev(lambda _t: ("Save", 1.0, {"more": 0.99}), steps=lambda _t, _d: None))
    assert (await unsure.look("сохрани и закрой окно", snap)).step is None
    assert unsure.plainly_not("сохрани и закрой окно", here=True) and not unsure.plainly_not("сохрани и закрой окно")
    jev = Jev(lambda _t: ("Save", 1.0, {"more": 0.99}), steps=lambda _t, _d: ("click", "Save"))
    sure = Quick("k", jev)
    assert (await sure.look("сохрани и открой", snap)).step.element == "x1" and not sure.plainly_not("сохрани и открой")
    assert (await sure.step("сохрани и открой", [], snap)).element == "x1" and len(jev.stepped) == 1  # (it was asked already)
    other = Quick("k", Jev(lambda _t: ("Save", 1.0, {"writes": 0.99}), steps=lambda _t, _d: ("open", "Mail")))
    other.programs = ["Mail"]
    assert (await other.look("открой почту", snap)).step.line == 'open "Mail"'  # what is not in the window is not for one click
    assert (await sure.step("сохрани и открой", ['click "Save"'], snap)).kind == "click"
    assert jev.stepped[-1] == ("сохрани и открой", ['click "Save"'])


async def run(says, said, planner, platform=None, steps=None):
    platform = platform or FakePlatform()
    jev = Jev(says, steps=steps)
    runner = TaskRunner(platform, planner, settler=NoSettler(), router=RuleRouter("macos"), quick=Quick("k", jev))
    runner.conversation = True
    out = await asyncio.wait_for(runner.run(said, "t"), 5)
    platform.jev, platform.runner = jev, runner
    return platform, out


def changing():
    """A platform where each step shows something new."""
    platform = FakePlatform()
    perform = platform.perform

    async def press(action, snapshot=None):
        n = len(platform.performed)
        platform.elements[f"n{n}"] = UIElement(f"n{n}", "button", f"Step {n}", bounds=Rect(20, 500 + 20 * n, 50, 10), parent="e1")
        return await perform(action, snapshot)
    platform.perform = press
    return platform


NOT_ONE = lambda _t: ("Save", 1.0, {"more": 0.99})


async def test_steps_of_clicking_and_opening_never_reach_the_planner():
    planner = FakePlanner([])
    steps = lambda _t, done: [("click", "Save"), ("open", "Mail"), ("click", "Step 0"), ("finished",)][len(done)]
    platform = changing()
    platform.jev_programs = ["Mail"]
    quick = Quick("k", Jev(NOT_ONE, steps=steps))
    quick.programs = ["Mail"]
    runner = TaskRunner(platform, planner, settler=NoSettler(), router=RuleRouter("macos"), quick=quick)
    out = await asyncio.wait_for(runner.run("сохрани, открой почту и нажми там первое", "t"), 5)
    assert out.state == "done" and not planner.calls
    assert [(a.kind, a.text or a.target.element) for a in platform.performed] == [
        (ActionKind.CLICK, "e3"), (ActionKind.OPEN, "Mail"), (ActionKind.CLICK, "n0")]
    assert runner.messages[-1].text == 'click #e3\nopen "Mail"\nclick #n0'  # the planner knows of it later
    assert quick._client.stepped[-1][1] == ['click "Save" (the 1st button of 2)', 'open program "Mail"', 'click "Step 0" (the 3rd button of 4)']


async def test_where_it_is_not_sure_the_planner_goes_on_and_knows_what_was_done():
    planner = FakePlanner(["click #e4\ndone", "done"])
    steps = lambda _t, done: [("click", "Save"), None][len(done)]
    platform, out = await run(NOT_ONE, "сохрани и удали заметку", planner, changing(), steps)
    assert out.state == "done" and [a.target.element for a in platform.performed] == ["e3", "e4"]
    assert 'click "Save" (the 1st button of 2): done directly' in planner.calls[0].messages[-1].text
    assert len(platform.jev.stepped) == 2  # and it is not asked again in this task


async def test_a_step_that_changed_nothing_goes_to_the_planner():
    planner = FakePlanner(["done"])
    platform, out = await run(NOT_ONE, "сохрани и удали заметку", planner, steps=lambda _t, _d: ("click", "Save"))
    assert out.state == "done" and len(platform.performed) == 1 and len(planner.calls) == 1
    assert "nothing changed" in planner.calls[0].messages[-1].text


async def test_that_nothing_is_to_be_done_is_for_the_planner_to_see():
    planner = FakePlanner(["done"])
    platform, out = await run(NOT_ONE, "включи тёмную тему и закрой", planner, steps=lambda _t, _d: ("finished",))
    assert out.state == "done" and not platform.performed and len(planner.calls) == 1


async def test_what_they_add_meanwhile_is_the_planners():
    planner = FakePlanner(["done"])
    platform = changing()
    quick = Quick("k", Jev(NOT_ONE, steps=lambda _t, _d: ("click", "Save")))
    runner = TaskRunner(platform, planner, settler=NoSettler(), router=RuleRouter("macos"), quick=quick)
    perform = platform.perform

    async def press(action, snapshot=None):
        await runner.steer("и ещё удали её")
        return await perform(action, snapshot)
    platform.perform = press
    out = await asyncio.wait_for(runner.run("сохрани и открой", "t"), 5)
    assert out.state == "done" and len(platform.performed) == 1 and len(planner.calls) == 1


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


@pytest.mark.parametrize("sure_of_the_chat", [True, False])
async def test_a_project_that_was_pressed_is_not_the_chat_in_it(sure_of_the_chat):
    """"Open the chat Plans in the project Garden" pressed the project, and that was called done (26 Dec)."""
    planner, platform = FakePlanner(["click #e9\ndone", "done"]), FakePlatform()
    platform.elements["e8"] = UIElement("e8", "button", "Garden", bounds=Rect(20, 500, 50, 10), parent="e1")
    perform = platform.perform

    async def press(action, snapshot=None):
        n = "e9" if action.target.element == "e8" else "e10"
        platform.elements[n] = UIElement(n, "button", "Plans" if n == "e9" else "Hello", bounds=Rect(20, 520 + len(n), 50, 10), parent="e1")
        return await perform(action, snapshot)
    platform.perform = press
    steps = lambda _t, done: ("click", "Garden") if not done else ("click", "Plans") if sure_of_the_chat else None
    jev = Jev(lambda _t: ("Garden", 1.0, {}), steps=steps)
    jev.over = lambda done: "Plans" in done[-1]
    runner = TaskRunner(platform, planner, settler=NoSettler(), router=RuleRouter("macos"), quick=Quick("k", jev))
    runner.conversation = True
    out = await asyncio.wait_for(runner.run("открой чат планы в проекте гарден", "t"), 5)
    assert out.state == "done" and [a.target.element for a in platform.performed][:2] == ["e8", "e9"]
    if not sure_of_the_chat:
        assert 'click "Garden"' in planner.calls[0].messages[-1].text


async def test_a_click_that_changed_nothing_goes_to_the_planner():
    planner = FakePlanner(["done"])
    platform, out = await run(lambda _t: ("Save", 1.0, {}), "сохрани это дело", planner)
    assert out.state == "done" and len(platform.performed) == 1 and len(planner.calls) == 1
    assert "nothing changed" in planner.calls[0].messages[-1].text


async def test_the_rest_goes_to_the_planner():
    planner = FakePlanner(['type "привет" into #e2\ndone'])
    platform, _out = await run(lambda _t: ("Save", 1.0, {"writes": 1.0}), "напиши привет в заголовок", planner)
    assert [a.kind for a in platform.performed] == [ActionKind.TYPE]
