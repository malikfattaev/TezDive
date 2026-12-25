"""23 Dec: "empty the Trash" ended at the question whether to empty it, turning the volume down pressed F11
sixteen times (which shows the desktop), a pause said twice played on, and moving the mouse ended the work."""

from __future__ import annotations

import asyncio

import pytest

from vocenna.core.events import EventBus, UserInterrupted
from vocenna.core.protocol import ParseError, parse_line
from vocenna.core.russian import AppNames
from vocenna.core.types import ActionKind, AXSnapshot, Rect, UIElement, WindowInfo, now_ms
from vocenna.decide.planners.fake import FakePlanner
from vocenna.decide.prompt import render_diff, render_snapshot
from vocenna.decide.runner import TaskRunner, freeze
from vocenna.decide.settle import NoSettler, Settler
from vocenna.platforms.fake import FakePlatform


class Asks(FakePlatform):
    """Emptying asks first, and the question takes a moment to come up."""

    emptied = False

    async def perform(self, action, snapshot=None):
        r = await super().perform(action, snapshot)
        if action.raw == "click #e4":
            asyncio.get_running_loop().call_later(0.2, self.ask)
        elif action.raw == "click #e99":
            self.emptied = True
            del self.elements["e99"]
        return r

    def ask(self):
        self.elements["e99"] = UIElement("e99", "button", "Empty Trash", bounds=Rect(300, 300, 90, 30))


def runner_for(platform, *answers, bus=None, apps=None):
    planner = FakePlanner(list(answers))
    return planner, TaskRunner(platform, planner, settler=NoSettler(), bus=bus, apps=apps, conversation=True)


def newest(planner, call):
    return planner.calls[call].messages[-1].whole


async def test_a_question_that_came_up_is_answered_before_the_task_ends():
    platform = Asks()
    planner, runner = runner_for(platform, 'click #e4\ndone "Emptied"\n', "click #e99\ndone\n", "done\n")
    out = await asyncio.wait_for(runner.run("empty the trash", "t1"), 10)
    assert '#e99 button "Empty Trash"' in newest(planner, 1) and "before seeing" in newest(planner, 1)
    assert platform.emptied and len(planner.calls) == 3
    assert out.message == "Emptied"  # what it said is kept when the looks find nothing to add


async def test_what_was_only_read_or_done_by_the_system_is_not_looked_at_again():
    for answer in ('done "Four"\n', 'open "Notes"\ndone\n', "set_volume 10\ndone\n"):
        planner, runner = runner_for(FakePlatform(), answer)
        assert (await runner.run("x", "t1")).state == "done"
        assert len(planner.calls) == 1, answer


async def test_only_what_needs_the_screen_waits_for_it_to_rest():
    """26 Dec: a minimised window was waited for 1.2 s before another one was brought to the front."""
    did = []

    class Mac(FakePlatform):
        async def perform(self, action, snapshot=None):
            did.append(action.raw)
            return await super().perform(action, snapshot)

    class Rests(NoSettler):
        async def settle(self, *a, **k):
            did.append("<rest>")
            return await super().settle(*a, **k)

    _planner, runner = runner_for(Mac(), 'window minimize "Dia"\nopen "Notes"\nclick #e3\ndone\n', "done\n")
    runner.settler = Rests()
    assert (await asyncio.wait_for(runner.run("x", "t1"), 10)).state == "done"
    assert did[:4] == ['window minimize "Dia"', 'open "Notes"', "<rest>", "click #e3"]


async def test_a_pause_that_is_not_certain_is_looked_at_and_does_not_stop_the_rest():
    class Mac(FakePlatform):
        async def perform(self, action, snapshot=None):
            r = await super().perform(action, snapshot)
            r.error = "not seen to stop" if action.kind == ActionKind.PLAYBACK else ""
            return r

    planner, runner = runner_for(Mac(), 'playback pause\nset_volume 10\ndone\n', "done\n")
    assert (await asyncio.wait_for(runner.run("pause it", "t1"), 10)).state == "done"
    assert len(planner.calls) == 2 and "ok: playback pause (not seen to stop)" in newest(planner, 1)
    assert planner.calls[1].messages[-1].images and "ok: set_volume 10" in newest(planner, 1)


@pytest.mark.parametrize("line", ["scroll down 8", 'scroll to "Checks"', 'open "https://example.com/pull/7"', "click #e3"])
async def test_done_counts_only_once_the_result_was_seen_in_a_picture(line):
    """24 Dec: "scroll down so that I see the checks" ended at the comments above them."""
    planner, runner = runner_for(FakePlatform(), f"{line}\ndone\n", "scroll down 8\ndone\n", "done\n")
    assert (await asyncio.wait_for(runner.run("show me the checks", "t1"), 10)).state == "done"
    looks = [c.messages[-1] for c in planner.calls if "before seeing" in c.messages[-1].text]
    assert len(looks) == 2 and all(m.images and 'They asked: "show me the checks"' in m.text for m in looks)
    assert len(planner.calls) == 3  # (it was not there yet: it went on, and looked again)


async def test_a_picture_that_is_asked_for_comes_though_nothing_changed():
    """24 Dec: asked for four times in a new task and never sent, as the last task had seen that screen."""
    platform = FakePlatform()
    await platform.capture_frame()
    planner, runner = runner_for(platform, "// screenshot\n", "// screenshot\n", "done\n")
    await asyncio.wait_for(runner.run("which PR is it?", "t1"), 10)
    assert [bool(c.messages[-1].images) for c in planner.calls][1:] == [True, True]


async def test_looking_again_has_an_end():
    planner, runner = runner_for(FakePlatform(), *["click #e3\ndone\n"] * 9)
    assert (await asyncio.wait_for(runner.run("save", "t1"), 10)).state == "done"
    assert len(planner.calls) == 4


@pytest.mark.parametrize("detail, state", [("move", "done"), ("scroll", "done"), ("click", "stopped")])
async def test_only_a_click_or_a_key_of_theirs_takes_over(detail, state):
    bus = EventBus()
    _, runner = runner_for(FakePlatform(), "wait 200\ndone\n", bus=bus)
    task = asyncio.create_task(runner.run("x", "t1"))
    await asyncio.sleep(0.05)
    bus.publish(UserInterrupted(kind="mouse", detail=detail))
    assert (await asyncio.wait_for(task, 5)).state == state


def test_sound_commands_that_mean_nothing_are_refused():
    for line in ("set_volume", "set_volume loud", "set_volume mute 3", "playback", "playback stop"):
        with pytest.raises(ParseError):
            parse_line(line)
    assert parse_line("set_volume 30%").amount == 30 and parse_line("playback pause").kind == ActionKind.PLAYBACK


def test_a_program_is_found_by_its_name_whatever_is_said_around_it():
    apps = AppNames(["Atox", "Dia", "Finder", "Telegram"])
    assert apps.heard_in("Это Атукс. Он там, где Финдер") == {"Атукс": "Atox", "Финдер": "Finder"}
    assert apps.heard_in("Атукс") == {}  # any sentence begins with a capital


async def test_the_planner_is_told_which_program_a_name_sounds_like():
    planner, runner = runner_for(FakePlatform(), "done\n", apps=AppNames(["Atox"]))
    await runner.run("Глянь, что пишут в Атукс", "t1")
    assert '"Атукс" sounds like the program Atox' in newest(planner, 0)


def test_programs_without_a_window_are_listed_once():
    from vocenna.core.platform import diff_snapshots

    def screen(*running):
        return AXSnapshot("Dia", "Page", {"e1": UIElement("e1", "window", "Page", bounds=Rect(0, 0, 9, 9))},
                          windows=[WindowInfo("w1", "Dia", "Page")], running=list(running))

    before, after = screen("Dia", "Atox"), screen("Dia", "Atox", "Mail")
    assert "no window on the screen (open brings one back): Atox" in render_snapshot(before)
    assert "Atox" not in render_diff(diff_snapshots(before, before), before, before=before)
    assert "Atox, Mail" in render_diff(diff_snapshots(before, after), after, before=before)


async def test_programs_without_a_window_reach_the_planner():
    class Minimised(FakePlatform):
        async def read_tree(self, max_elements=400):
            snap = await super().read_tree(max_elements)
            snap.running = ["Notes", "Atox"]
            return snap

    planner, runner = runner_for(Minimised(), "done\n")
    await runner.run("go back to it", "t1")
    assert "no window on the screen (open brings one back): Atox" in newest(planner, 0)


@pytest.mark.parametrize("line", ["window close", 'quit "Notes"', "key cmd+w"])
async def test_nothing_is_closed_while_they_are_still_saying_what_they_mean(line):
    platform = FakePlatform()
    planner, runner = runner_for(platform, [(80, f"{line}\n"), (0, "done\n")], "window minimize\ndone\n")
    task = asyncio.create_task(runner.run("close it for now", "t1"))
    await asyncio.sleep(0.03)
    assert await runner.add("minimise the browser")  # said while the first answer was on its way
    assert (await asyncio.wait_for(task, 5)).state == "done"
    assert [a.raw for a in platform.performed] == ["window minimize"]
    assert "nothing has been closed yet" in newest(planner, 1) and "minimise the browser" in newest(planner, 1)


async def test_closing_does_not_wait_when_they_have_said_all():
    platform = FakePlatform()
    _, runner = runner_for(platform, "key cmd+w\ndone\n", "done\n")
    assert (await asyncio.wait_for(runner.run("close the tab", "t1"), 5)).state == "done"
    assert [a.raw for a in platform.performed] == ["key cmd+w"]


class Fades(FakePlatform):
    """A chosen menu item counts only once its menu has faded away."""

    chosen = saved_with = None

    async def perform(self, action, snapshot=None):
        r = await super().perform(action, snapshot)
        if action.raw == "click #e90":
            asyncio.get_running_loop().call_later(0.3, self.close)
        elif action.raw == "click #e3":
            self.saved_with = self.chosen
        return r

    def close(self):
        self.chosen = self.elements.pop("e90").name


async def test_the_next_click_waits_until_a_chosen_menu_item_counts():
    platform = Fades()
    platform.elements["e90"] = UIElement("e90", "menuitem", "Pro", bounds=Rect(300, 300, 90, 30))
    _planner, runner = runner_for(platform, "click #e90\nclick #e3\ndone\n", "done\n")
    await asyncio.wait_for(runner.run("choose Pro and save", "t1"), 10)
    assert platform.saved_with == "Pro"


class Messenger(FakePlatform):
    """Enter sends what is in the message box (`goes`), and empties it."""

    def __init__(self, goes=True, ax_role="AXTextArea", then=None):
        super().__init__()
        self.goes, self.then, self.focused = goes, then, "e60"
        self.elements["e60"] = UIElement("e60", "textfield", "Message", bounds=Rect(200, 500, 300, 30), focused=True,
                                         extra={"ax_role": ax_role})

    async def perform(self, action, snapshot=None):
        r = await super().perform(action, snapshot)
        if action.raw == "key enter":
            if self.goes:
                self.elements["e61"] = UIElement("e61", "text", self.elements["e60"].value, bounds=Rect(200, 400, 300, 30))
                self.elements["e60"].value = ""
            if self.then:
                self.window = self.then
        return r


@pytest.mark.parametrize(("platform", "answer", "calls"), [
    (Messenger(), 'type "hello there" into #e60\nkey enter\ndone\n', 1),
    (Messenger(), 'click #e60\ntype "hello there"\nkey enter\ndone\n', 1),
    (Messenger(), 'click @300,515\ntype "hello there"\nkey enter\ndone\n', 1),
    (Messenger(goes=False), 'type "hello there" into #e60\nkey enter\ndone\n', 2),  # it is still in the box
    (Messenger(), 'click #e3\ntype "hello there" into #e60\nkey enter\ndone\n', 2),  # what did that click do?
    (Messenger(ax_role="AXComboBox"), 'type "hello there" into #e60\nkey enter\ndone\n', 2),  # a page is to come
    (Messenger(then="Error"), 'type "hello there" into #e60\nkey enter\ndone\n', 2),
    (Messenger(), 'type "hello there" into #e60\nkey enter\nclick #e3\ndone\n', 2),
    (Messenger(), "key enter\ndone\n", 2),
])
async def test_a_message_that_has_surely_gone_needs_no_look(platform, answer, calls):
    planner, runner = runner_for(platform, answer, "done\n", "done\n")
    assert (await asyncio.wait_for(runner.run("write hello there", "t1"), 10)).state == "done"
    assert len(planner.calls) == calls


class Busy(Messenger):
    """Something on the screen changes all the time, so it never settles."""

    def __init__(self, role="AXTextArea", **kw):
        super().__init__(ax_role=role, **kw)
        self.elements["e70"] = UIElement("e70", "text", "0", bounds=Rect(0, 0, 50, 10))

    async def read_tree(self, max_elements=400):
        self.elements["e70"].name = str(int(self.elements["e70"].name) + 1)
        return freeze(await super().read_tree(max_elements))


@pytest.mark.parametrize(("platform", "waits"), [
    (Busy(), 0),  # the text is in the box, and then the box is empty: nothing is left to wait for
    (Busy(role="AXTextField"), 1),  # it may be about to offer addresses
    (Busy(goes=False), 1),
])
async def test_nothing_is_waited_for_once_the_screen_proves_it(platform, waits):
    planner = FakePlanner(['type "hello there"\nkey enter\ndone\n', "done\n", "done\n"])
    runner = TaskRunner(platform, planner, settler=Settler(poll_ms=5, timeout_ms=400), conversation=True)
    took = []
    settle = runner.settler.settle

    async def timed(*args):
        start = now_ms()
        r = await settle(*args)
        took.append(now_ms() - start)
        return r

    runner.settler.settle = timed
    assert (await asyncio.wait_for(runner.run("write hello there", "t1"), 10)).state == "done"
    assert sum(ms >= 390 for ms in took) == waits and len(took) == 2
