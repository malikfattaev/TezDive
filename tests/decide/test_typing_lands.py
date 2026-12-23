"""23 Dec: a click worked out from the screenshot without its scale landed above the message box, the
text went nowhere, and Enter and done followed as if it had been sent."""

from __future__ import annotations

import asyncio

from tezdive.core.types import ActionKind, Frame, Point, Rect, UIElement, now_ms
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.prompt import element_score, render_snapshot
from tezdive.decide.runner import TaskRunner
from tezdive.decide.settle import NoSettler
from tezdive.platforms.fake import FakePlatform

BOX = Rect(736, 774, 754, 174)


class Window(FakePlatform):
    """A chat: a click gives the focus to what lies there, and only the box takes text."""

    shows = True  # the tree tells what the box holds
    pictures = False

    def __init__(self) -> None:
        super().__init__()
        self.app, self.window, self.typed = "Chat", "Chat", ""
        self.look("page")

    def look(self, focus: str) -> None:
        self.focus = focus
        els = [UIElement("page", "group", "Chat", bounds=Rect(0, 30, 1920, 967)),
               UIElement("e1", "textfield", "Message", self.typed if self.shows else "", bounds=BOX),
               *(UIElement(f"b{i}", "button", f"Chat {i}", bounds=Rect(20, 60 + 40 * i, 260, 32)) for i in range(20))]
        for el in els:
            el.focused = el.id == focus
        self.elements = {el.id: el for el in els}

    async def capture_frame(self, max_width: int = 0, min_change: float = 0.0) -> Frame | None:
        return Frame(now_ms(), 1568, 882, b"x", scale=1.2245) if self.pictures else None

    async def perform(self, action, snapshot=None):
        r = await super().perform(action, snapshot)
        t = action.target
        if action.kind == ActionKind.CLICK and t is not None:
            self.look("e1" if t.element == "e1" or t.point is not None and BOX.contains(t.point) else "page")
        elif action.kind == ActionKind.TYPE and self.focus == "e1":
            self.typed += action.text
            self.look("e1")
        return r


async def run(platform: FakePlatform, *answers: str) -> tuple[FakePlanner, list[str]]:
    planner = FakePlanner(list(answers))
    runner = TaskRunner(platform, planner, settler=NoSettler(), conversation=True)
    await asyncio.wait_for(runner.run("write hi", "t1"), 10)
    return planner, [a.kind.value + (f" {a.text}" if a.text else "") for a in platform.performed]


def told(planner: FakePlanner, call: int) -> str:
    return [m for m in planner.calls[call].messages if m.role == "user"][-1].text


async def test_a_pixel_of_the_screenshot_becomes_a_point_of_the_screen():
    p = Window()
    p.pictures = True
    planner, _ = await run(p, "// screenshot\n", 'click @930,765\ntype "hi"\nkey enter\ndone\n', "done\n")
    at = p.performed[0].target.point
    assert (round(at.x), round(at.y)) == (1139, 937) and p.typed == "hi"
    assert len(planner.calls) == 3 and "Multiply" not in told(planner, 1)


async def test_without_a_screenshot_a_point_is_taken_as_it_is():
    p = Window()
    await run(p, "click @1000,800\ndone\n")
    assert p.performed[0].target.point == Point(1000, 800)


async def test_nothing_is_typed_or_sent_when_the_click_missed_the_field():
    p = Window()
    miss = 'click @1000,700\ntype "hi"\nkey enter\ndone\n'
    planner, did = await run(p, miss, miss, 'click #e1\ntype "hi"\nkey enter\ndone\n')
    assert did == ["click", "click", "click", "type hi", "key enter"]  # a second miss is caught as well
    assert "no text field has the focus" in told(planner, 1) and p.typed == "hi"


async def test_a_program_that_draws_its_own_fields_can_be_typed_into():
    p = Window()
    _, did = await run(p, 'type "hi"\ndone\n', 'type "hi"\n', 'type "ho"\ndone\n', "done\n")
    assert did[0] == "type hi" and "type ho" in did


async def test_enter_does_not_follow_text_that_does_not_show():
    p = Window()
    p.shows, p.pictures = False, True
    p.look("e1")
    planner, did = await run(p, 'type "hi"\nkey enter\ndone\n', "key enter\ndone\n")
    assert did == ["type hi", "key enter"] and "does not show" in told(planner, 1)
    assert planner.calls[1].messages[-1].images  # it can look


def test_what_is_scrolled_out_of_view_gives_way_to_the_message_box():
    p = Window()
    old = {f"o{i}": UIElement(f"o{i}", "link", f"an old link {i}", bounds=Rect(729, 86, 120, 1)) for i in range(400)}
    p.elements = {**old, **p.elements}
    text = render_snapshot(asyncio.run(p.read_tree(1000)), budget_tokens=900)
    assert "#e1 " in text and "#b19" in text
    assert element_score(old["o1"]) < element_score(p.elements["page"])
