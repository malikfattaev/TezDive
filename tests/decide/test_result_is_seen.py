"""23 Dec: "empty the Trash" ended at the question whether to empty it, turning the volume down pressed F11
sixteen times (which shows the desktop), a pause said twice played on, and moving the mouse ended the work."""

from __future__ import annotations

import asyncio

import pytest

from tezdive.core.events import EventBus, UserInterrupted
from tezdive.core.protocol import ParseError, format_action, parse_line
from tezdive.core.russian import AppNames
from tezdive.core.types import ActionKind, AXSnapshot, Rect, UIElement, WindowInfo, now_ms
from tezdive.decide import intent
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.prompt import render_diff, render_snapshot
from tezdive.decide.router import RuleRouter
from tezdive.decide.runner import TaskRunner, freeze
from tezdive.decide.settle import NoSettler, Settler
from tezdive.platforms.fake import FakePlatform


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


def runner_for(platform, *answers, bus=None, router=None):
    planner = FakePlanner(list(answers))
    return planner, TaskRunner(platform, planner, settler=NoSettler(), bus=bus, router=router, conversation=True)


def newest(planner, call):
    return planner.calls[call].messages[-1].text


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


@pytest.mark.parametrize("said, line", [
    ("Сделай потише, пожалуйста. На 10% громкости поставь.", "set_volume 10"),
    ("Сделай чуть-чуть потише.", "set_volume down 10"), ("Ещё потише.", "set_volume down 20"),
    ("Сильно тише сделай, пожалуйста.", "set_volume down 40"), ("Громче!", "set_volume up 20"),
    ("Убавь громкость на 15", "set_volume down 15"), ("Убавь до 15", None), ("Громкость на максимум", "set_volume 100"),
    ("Выключи звук", "set_volume mute"), ("Включи звук", "set_volume unmute"),
    ("Поставь на паузу.", "playback pause"), ("На паузу поставь, я сказал.", "playback pause"),
    ("Останови видео", "playback pause"), ("Сними с паузы", "playback play"), ("Продолжи видео", "playback play"),
    ("Включи следующий трек", "playback next"), ("Pause the video", "playback pause"),
    ("Не ставь на паузу", None), ("Поставь трейлер", None), ("Включи музыку", None), ("Поставь звук уведомления", None),
])
def test_sound_is_changed_without_the_planner(said, line):
    actions = RuleRouter("macos").route(said, None).actions
    assert [a.raw for a in actions] == ([line] if line else [])
    if line:
        assert format_action(parse_line(line)) == line


def test_sound_commands_that_mean_nothing_are_refused():
    for line in ("set_volume", "set_volume loud", "set_volume mute 3", "playback", "playback stop"):
        with pytest.raises(ParseError):
            parse_line(line)
    assert parse_line("set_volume 30%").amount == 30 and parse_line("playback pause").kind == ActionKind.PLAYBACK


def test_a_program_is_found_by_its_name_whatever_is_said_around_it():
    router = RuleRouter("macos")
    router.apps = AppNames(["Atox", "Dia", "Finder", "Telegram"])
    for said in ("Зайди обратно в Атукс.", "Перейди сейчас в Атокс", "Открой Атакс"):
        assert [a.raw for a in router.route(said, None).actions] == ['open "Atox"']
    assert router.route("Зайди к нему в профиль", None).actions == []
    assert router.apps.heard_in("Это Атукс. Он там, где Финдер") == {"Атукс": "Atox", "Финдер": "Finder"}
    assert router.apps.heard_in("Атукс") == {}  # any sentence begins with a capital


async def test_the_planner_is_told_which_program_a_name_sounds_like():
    router = RuleRouter("macos")
    router.apps = AppNames(["Atox"])
    planner, runner = runner_for(FakePlatform(), "done\n", router=router)
    await runner.run("Глянь, что пишут в Атукс", "t1")
    assert '"Атукс" sounds like the program Atox' in newest(planner, 0)


def test_programs_without_a_window_are_listed_once():
    from tezdive.core.platform import diff_snapshots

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


async def test_the_first_picture_is_kept_for_their_finished_words():
    class Sidebar(FakePlatform):  # the list names a corner of the window only: the rest has to be looked at
        async def capture_frame(self, max_width=1280, min_change=0.002):
            self._frame_counter += 1
            return await super().capture_frame(max_width, min_change)

    platform = Sidebar()
    platform.elements = {"e1": platform.elements["e1"], **{
        f"b{i}": UIElement(f"b{i}", "button", f"Chat {i}", bounds=Rect(10, 40 + 20 * i, 90, 18)) for i in range(14)}}
    planner, runner = runner_for(platform, "wait 0\n", "done\n")
    runner.user_speaking = True
    task = asyncio.create_task(runner.run("write to him that", "t1", draft=True))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if planner.calls:
            break
    await asyncio.sleep(0.05)
    runner.close_draft("write to him that I am late")
    runner.user_speaking = False
    await asyncio.wait_for(task, 5)
    assert [bool(c.messages[-1].images) for c in planner.calls] == [False, True]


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


class TwoWindows(FakePlatform):
    """They are looking at a talk with an AI; a messenger is open behind it."""

    async def read_tree(self, max_elements=400):
        snap = await super().read_tree(max_elements)
        snap.app = "Atox"
        snap.windows = [WindowInfo("w1", "Atox", "Atox"), WindowInfo("w2", "Telegram", "")]
        return snap


@pytest.mark.parametrize(("said", "stays"), [
    ("Напиши, что окей, тогда лучше не надо. Отправь ему", True),
    ("Напиши, что Миша придёт", True),
    ("reply that it is fine", True),
    ("Напиши Мише, что я приду", False),
    ("Напиши в телеграм, что я приду", False),
    ("Напиши ему в телеге, что я приду", False),
    ("Посмотри, что он ответил", False),
])
async def test_what_is_written_to_nobody_named_stays_in_the_window_they_look_at(said, stays):
    router = RuleRouter("macos")
    router.apps = AppNames(["Atox", "Telegram"])
    router.apps.learned.learn("телега", "Telegram")
    platform = TwoWindows()
    planner, runner = runner_for(platform, 'window front #w2\ntype "x"\ndone\n', "done\n", "done\n", router=router)
    await asyncio.wait_for(runner.run(said, "t1"), 5)
    assert ([a.raw for a in platform.performed] == []) == stays
    assert ("they are looking at Atox" in newest(planner, 1)) == stays


async def test_the_planner_may_insist_that_another_place_is_meant():
    platform = TwoWindows()
    _, runner = runner_for(platform, "window front #w2\n", "window front #w2\ndone\n", "done\n")
    await asyncio.wait_for(runner.run("напиши маме, что я приду", "t1"), 5)
    assert [a.raw for a in platform.performed] == ["window front #w2"]


@pytest.mark.parametrize(("said", "here"), [
    (["Спроси вот тут у него, что проверить"], True),
    (["Спроси тут у Миши, что проверить"], True),
    (["Спроси у него, что проверить", "Вот в этот чат"], True),
    (["Никуда не переходи, напиши сюда"], True),
    (["ask him here what to check"], True),
    (["don't open anything, write it in this chat"], True),
    (["Спроси тут у него", "Ни сюда"], False),
    (["Напиши тут", "Нет, не в этот чат, в другой"], False),
    (["Зайди в рабочий чат и спроси там"], False),
    (["Открой этот чат и ответь"], False),
    (["Что тут написано?"], False),
    (["Скажи мне, что тут написано"], False),
    (["Спроси у него, что проверить"], False),
])
def test_writing_here_is_understood(said, here):
    assert intent.writes_here(said) == here


@pytest.mark.parametrize(("said", "since"), [
    (["Вот скриншот в этом чате прикрепи, пожалуйста"], 0),
    (["Прикрепи сюда скриншот"], 0),
    (["attach it to this same chat"], 0),
    (["Зачем ты опять в Telegram переходишь?", "Вот в этом же окне", "Прикрепи"], 1),
    (["Тут начальник написал, посмотри"], None),  # (only a way of speaking)
    (["Прикрепи сюда", "Открой почту"], None),
    (["Прикрепи скриншот"], None),
])
def test_anything_asked_for_in_this_chat_is_understood(said, since):
    assert intent.kept_here(said) == ([] if since is None else said[since:])


class Chats(TwoWindows):
    """The list of chats beside the open one, and its message box."""

    def __init__(self, box=True):
        super().__init__()
        self.elements = {"e1": self.elements["e1"], "e50": UIElement("e50", "button", "Other chat", bounds=Rect(10, 60, 90, 20))}
        if box:
            self.elements["e51"] = UIElement("e51", "textfield", "Message", bounds=Rect(200, 500, 300, 30), focused=True)


@pytest.mark.parametrize("said", ["спроси тут у него, что проверить", "Вот скриншот в этом чате прикрепи"])
async def test_asked_for_here_never_goes_to_another_window(said):
    platform = Chats()
    planner, runner = runner_for(platform, "window front #w2\n", 'open "Telegram"\n', "window front #w2\n", "done\n")
    await asyncio.wait_for(runner.run(said, "t1"), 5)
    assert platform.performed == []
    assert "stay in this window" in newest(planner, 3)


async def test_written_here_does_not_go_to_another_chat():
    platform = Chats()
    planner, runner = runner_for(platform, 'click #e50\ntype "x"\n', 'type "x" into #e51\nclick #e50\ndone\n', "done\n")
    await asyncio.wait_for(runner.run("спроси тут у него, что проверить", "t1"), 5)
    assert "click #e51 and type it there" in newest(planner, 1)
    assert [a.raw for a in platform.performed] == ['type "x" into #e51', "click #e50"]


@pytest.mark.parametrize(("box", "said"), [(False, "ответь тут, что я приду"), (True, "зайди в другой чат и ответь"), (True, "что тут?")])
async def test_other_clicks_are_left_alone(box, said):
    platform = Chats(box)
    _, runner = runner_for(platform, "click #e50\ndone\n", "done\n")
    await asyncio.wait_for(runner.run(said, "t1"), 5)
    assert [a.raw for a in platform.performed] == ["click #e50"]


async def test_the_buttons_of_the_message_box_may_be_clicked():
    platform = Chats()
    platform.elements["e52"] = UIElement("e52", "button", "Attach", bounds=Rect(205, 535, 20, 20))
    _, runner = runner_for(platform, "click #e52\ndone\n", "done\n")
    await asyncio.wait_for(runner.run("прикрепи сюда скриншот и напиши, что готово", "t1"), 5)
    assert [a.raw for a in platform.performed] == ["click #e52"]


class Messenger(FakePlatform):
    """Enter sends what is in the message box (`goes`), and empties it."""

    def __init__(self, goes=True, name="Message", then=None):
        super().__init__()
        self.goes, self.then, self.focused = goes, then, "e60"
        self.elements["e60"] = UIElement("e60", "textfield", name, bounds=Rect(200, 500, 300, 30), focused=True)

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
    (Messenger(name="Search"), 'type "hello there" into #e60\nkey enter\ndone\n', 2),  # a page is to come
    (Messenger(then="Error"), 'type "hello there" into #e60\nkey enter\ndone\n', 2),
    (Messenger(), 'type "hello there" into #e60\nkey enter\nclick #e3\ndone\n', 2),
    (Messenger(), "key enter\ndone\n", 2),
])
async def test_a_message_that_has_surely_gone_needs_no_look(platform, answer, calls):
    planner, runner = runner_for(platform, answer, "done\n", "done\n")
    assert (await asyncio.wait_for(runner.run("write hello there", "t1"), 10)).state == "done"
    assert len(planner.calls) == calls


async def test_here_means_the_window_it_was_said_in():
    """24 Dec: "in this chat you made two requests, find them" went to a browser, and could not open them there."""
    platform = TwoWindows()

    async def read_tree(max_elements=400):
        snap = await FakePlatform.read_tree(platform, max_elements)
        snap.app = "Dia" if any(a.raw == "click #e3" for a in platform.performed) else "Atox"
        return snap

    platform.read_tree = read_tree
    _, runner = runner_for(platform, "click #e3\n", 'open "https://example.com/pull/7"\ndone\n', "done\n", "done\n")
    await asyncio.wait_for(runner.run("в этом чате вы делали два запроса, покажи их", "t1"), 10)
    assert [a.raw for a in platform.performed] == ["click #e3", 'open "https://example.com/pull/7"']


class Busy(Messenger):
    """Something on the screen changes all the time, so it never settles."""

    def __init__(self, role="AXTextArea", **kw):
        super().__init__(**kw)
        self.elements["e60"].extra["ax_role"] = role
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
