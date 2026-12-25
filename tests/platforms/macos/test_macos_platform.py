"""MacPlatform orchestration with fake OS layers (no PyObjC)."""

import asyncio
import sys
import threading
from typing import ClassVar

import pytest

from vocenna.core.platform import Platform, UserInputEvent
from vocenna.core.protocol import parse_line
from vocenna.core.types import Action, ActionKind, Point
from vocenna.platforms.macos import MacPlatform
from vocenna.platforms.macos import constants as C
from vocenna.platforms.macos.actions import OpenTarget
from vocenna.platforms.macos.frames import Grab
from vocenna.platforms.macos.keymap import KeyStroke
from vocenna.platforms.macos.tree import DictAdapter


def node(role, key, children=(), pos=(0, 0), size=(10, 10), **kw):
    return {"role": role, "key": key, "position": pos, "size": size, "children": list(children), **kw}


def window():
    return node("AXWindow", "win", title="Doc", size=(800, 600), children=[
        node("AXButton", "save", title="Save", pos=(100, 50), size=(80, 20), actions=["AXPress"]),
        node("AXTextField", "field", title="Name", pos=(10, 10), size=(200, 20)),
        node("AXStaticText", "label", value="Hello", pos=(10, 40), size=(50, 10)),
        node("AXRow", "row", pos=(10, 100), size=(500, 20), children=[
            node("AXStaticText", "rowtext", value="Item")]),
    ])


class FakeSource(DictAdapter):
    def __init__(self):
        self.win = window()
        self.calls = []
        self.press_ok = self.scrolls = True
        self.focus_ok = True
        self.focused_after = True
        self.value_ok = True
        self.hit = None
        self.has_keyboard, self.other_shows, self.gives_keyboard = None, False, True  # (None: the front program)

    def frontmost(self):
        return (77, "TextEdit")

    def keyboard_owner(self):
        return self.has_keyboard or self.frontmost()[0]

    def shows_something(self, pid):
        return self.other_shows

    def activate(self, pid):
        self.calls.append(("activate", pid))
        self.has_keyboard = pid if self.gives_keyboard else self.has_keyboard

    def list_windows(self):
        return []

    def window_root(self, pid):
        return self.win

    def extra_roots(self, pid):
        return []

    def element_at(self, x, y):
        return self.hit

    def parent(self, n):
        return None

    def press(self, key):
        self.calls.append(("press", key))
        return self.press_ok

    def scroll_to(self, key):
        self.calls.append(("scroll_to", key))
        return self.scrolls

    def set_focused(self, key):
        self.calls.append(("focus", key))
        return self.focus_ok

    def is_focused(self, key):
        return self.focused_after

    def set_value(self, key, text):
        self.calls.append(("set_value", key, text))
        return self.value_ok


class FakeDriver:
    def __init__(self):
        self.calls = []

    def click(self, p, button="left", count=1):
        self.calls.append(("click", p, button, count))

    def move(self, p):
        self.calls.append(("move", p))

    def drag(self, a, b):
        self.calls.append(("drag", a, b))

    def location(self):
        return Point(7, 7)

    def scroll(self, w1, w2, at):
        self.calls.append(("scroll", w1, w2, at))

    def key(self, ks, pid=None):
        self.calls.append(("key", ks, pid))

    def type_text(self, text, pid=None):
        self.calls.append(("type", text, pid))

    def write(self, text, go_on, whole=0, pid=None):
        if not go_on():
            return False
        self.calls.append(("type", text, pid))
        return True


class FakeOpener:
    def __init__(self, result=(True, "")):
        self.calls = []
        self.result = result

    def open(self, target, timeout_s):
        self.calls.append(target)
        return self.result

    def quit(self, name=""):
        self.calls.append(("quit", name))
        return self.result


class FakeCapture:
    def __init__(self):
        self.thumb = bytes(2560)
        self.encoded = 0

    def grab(self, max_width):
        def enc():
            self.encoded += 1
            return b"PNG"
        return Grab(width=min(max_width, 2880), height=1800 * min(max_width, 2880) // 2880,
                    points_width=1440.0, thumb=self.thumb, encode=enc, taken_ms=1.0)


class FakeTap:
    instances: ClassVar[list] = []

    def __init__(self, mapper, on_event):
        self.mapper, self.on_event = mapper, on_event
        self.started = self.stopped = False
        FakeTap.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def emit(self, etype, **kw):
        """Simulate the tap thread."""
        ev = self.mapper.map(etype, **kw)
        if ev is not None:
            t = threading.Thread(target=self.on_event, args=(ev,))
            t.start()
            t.join()


@pytest.fixture
def mac():
    src, drv, opn = FakeSource(), FakeDriver(), FakeOpener()
    p = MacPlatform(source=src, driver=drv, opener=opn, capture=FakeCapture(),
                    tap_factory=FakeTap, screen_size=(1440, 900),
                    check_permissions_fn=lambda **kw: [])
    return p, src, drv, opn


async def ids(p):
    snap = await p.read_tree()
    return snap, {e.name: e.id for e in snap.elements.values()}


def test_is_a_platform_and_imports_without_pyobjc():
    assert issubclass(MacPlatform, Platform)
    assert "Quartz" not in sys.modules and "ApplicationServices" not in sys.modules
    MacPlatform()  # constructing touches no OS API
    assert "Quartz" not in sys.modules


def test_bad_type_mode():
    with pytest.raises(ValueError):
        MacPlatform(type_mode="telepathy")


async def test_read_tree(mac):
    p, *_ = mac
    snap, names = await ids(p)
    assert snap.app == "TextEdit" and snap.window == "Doc" and snap.pid == 77
    assert set(names) == {"Doc", "Save", "Name", "Hello", "", "Item"}
    _snap2, names2 = await ids(p)
    assert names == names2
    assert p.screen_size() == (1440, 900)


async def test_click_button_uses_ax_press(mac):
    p, src, drv, _ = mac
    snap, n = await ids(p)
    r = await p.perform(parse_line(f"click #{n['Save']}"), snap)
    assert r.ok and r.resolved_point == Point(140, 60)
    assert src.calls == [("press", "save")] and drv.calls == []


async def test_click_falls_back_when_press_fails_or_disabled(mac):
    p, src, drv, _ = mac
    snap, n = await ids(p)
    src.press_ok = False
    r = await p.perform(parse_line(f"click #{n['Save']}"), snap)
    assert r.ok and drv.calls == [("click", Point(140, 60), "left", 1)]
    p.prefer_ax_press = False
    src.calls.clear()
    await p.perform(parse_line(f"click #{n['Save']}"), snap)
    assert src.calls == []


async def test_click_non_pressable_and_unknown_registry_entry(mac):
    p, src, drv, _ = mac
    snap, n = await ids(p)
    await p.perform(parse_line(f"click #{n['Item']}"), snap)  # a row: always a mouse click
    assert src.calls == [] and drv.calls[-1][0] == "click"
    p.registry.reset()  # e.g. ids from an older window: press impossible, click the bounds
    r = await p.perform(parse_line(f"click #{n['Save']}"), snap)
    assert r.ok and src.calls == [] and drv.calls[-1] == ("click", Point(140, 60), "left", 1)


async def test_pointer_actions(mac):
    p, _, drv, _ = mac
    snap, n = await ids(p)
    await p.perform(parse_line("double_click @10,20"), snap)
    await p.perform(parse_line(f"right_click #{n['Hello']}"), snap)
    await p.perform(parse_line("move @5,5"), None)
    await p.perform(parse_line(f"drag #{n['Save']} to @300,300"), snap)
    await p.perform(parse_line("scroll down 5"), None)
    await p.perform(parse_line(f"scroll right 2 on #{n['Name']}"), snap)
    assert drv.calls == [
        ("click", Point(10, 20), "left", 2),
        ("click", Point(35, 45), "right", 1),
        ("move", Point(5, 5)),
        ("drag", Point(140, 60), Point(300, 300)),
        ("scroll", -450, 0, Point(7, 7)),
        ("scroll", 0, -160, Point(110, 20)),
    ]


async def test_a_program_is_ended_by_the_system_not_by_the_keys(mac):
    p, _, drv, opn = mac
    for line in ('quit "Telegram"', "quit", "key cmd+q"):
        assert (await p.perform(parse_line(line), None)).ok
    assert opn.calls == [("quit", "Telegram"), ("quit", ""), ("quit", "")] and drv.calls == []
    opn.result = (False, "Notes was told to quit and is still open")
    r = await p.perform(parse_line("key cmd+q"), None)
    assert not r.ok and "still open" in r.error


async def test_key(mac):
    p, _, drv, _ = mac
    snap, _ = await ids(p)
    r = await p.perform(parse_line("key cmd+shift+t"), snap)
    assert r.ok
    kind, ks, pid = drv.calls[0]
    assert kind == "key" and isinstance(ks, KeyStroke) and ks.keycode == 0x11 and pid is None
    r = await p.perform(Action(ActionKind.KEY, text="cmd+banana"), snap)
    assert not r.ok and "banana" in r.error


async def test_background_keyboard_posts_to_pid(mac):
    p, _, drv, _ = mac
    p.background_keyboard = True
    snap, _ = await ids(p)
    await p.perform(parse_line("key enter"), snap)
    await p.perform(parse_line('type "hi"'), snap)
    assert drv.calls[0][2] == 77 and drv.calls[1] == ("type", "hi", 77)


async def test_type_into_element_focuses_via_ax(mac):
    p, src, drv, _ = mac
    snap, n = await ids(p)
    r = await p.perform(parse_line(f'type "hello" into #{n["Name"]}'), snap)
    assert r.ok and src.calls == [("focus", "field")]
    assert drv.calls == [("type", "hello", None)]


@pytest.mark.parametrize(("line", "other_shows", "taken"), [
    ('type "да"', False, True), ('key enter', False, True), ('type "да" into #{field}', False, True),
    # a panel over the window (a search bar, a password) has it: only what names a field takes it away
    ('type "да"', True, False), ('key enter', True, False), ('type "да" into #{field}', True, True)])
async def test_a_minimised_program_does_not_get_what_is_typed(mac, monkeypatch, line, other_shows, taken):
    p, src, drv, _ = mac
    snap, n = await ids(p)
    src.has_keyboard, src.other_shows = 5, other_shows
    action = parse_line(line.format(field=n["Name"]))
    assert (await p.perform(action, snap)).ok and drv.calls
    assert (("activate", 77) in src.calls) is taken
    if taken:  # it does not give it back: then nothing is typed, and the planner is told
        monkeypatch.setattr("vocenna.platforms.macos.platform._KEYBOARD_MS", 20)
        src.has_keyboard, src.gives_keyboard = 5, False
        drv.calls.clear()
        done = await p.perform(action, snap)
        assert not done.ok and "keeps the keyboard" in done.error and not drv.calls


async def test_type_clicks_when_ax_focus_fails(mac):
    p, src, drv, _ = mac
    snap, n = await ids(p)
    src.focused_after = False  # app accepted the set but focus didn't move
    await p.perform(parse_line(f'type "x" into #{n["Name"]}'), snap)
    assert drv.calls == [("click", Point(110, 20), "left", 1), ("type", "x", None)]


async def test_type_set_value_mode(mac):
    p, src, drv, _ = mac
    p.type_mode = "set_value"
    snap, n = await ids(p)
    await p.perform(parse_line(f'type "plain" into #{n["Name"]}'), snap)
    assert src.calls == [("set_value", "field", "plain")] and drv.calls == []
    src.calls.clear()
    await p.perform(Action(ActionKind.TYPE, text="a\nb", target=parse_line(
        f'click #{n["Name"]}').target), snap)  # newline: needs real keys
    assert src.calls == [("focus", "field")] and drv.calls == [("type", "a\nb", None)]
    src.calls.clear()
    drv.calls.clear()
    src.value_ok = False
    await p.perform(parse_line(f'type "z" into #{n["Name"]}'), snap)
    assert src.calls == [("set_value", "field", "z"), ("focus", "field")]
    assert drv.calls == [("type", "z", None)]


async def test_type_at_point_and_without_target(mac):
    p, _, drv, _ = mac
    await p.perform(parse_line('type "a" into @1,2'), None)
    await p.perform(parse_line('type "b"'), None)
    assert drv.calls == [("click", Point(1, 2), "left", 1), ("type", "a", None), ("type", "b", None)]


async def test_open(mac):
    p, _, _, opn = mac
    assert (await p.perform(parse_line('open "Slack"'))).ok
    assert (await p.perform(parse_line('open "example.com"'))).ok
    assert opn.calls == [OpenTarget("app", "Slack"), OpenTarget("url", "https://example.com")]
    opn.result = (False, "no app named 'Nope'")
    r = await p.perform(parse_line('open "Nope"'))
    assert not r.ok and "Nope" in r.error


async def test_errors_are_results_not_exceptions(mac):
    p, _, drv, _ = mac
    snap, _ = await ids(p)
    r = await p.perform(parse_line("click #e999"), snap)
    assert not r.ok and "e999" in r.error
    r = await p.perform(parse_line('click "the blue button"'), snap)
    assert not r.ok and "pointer model" in r.error
    for line in ("wait 100", 'say "hi"', 'done "ok"'):
        r = await p.perform(parse_line(line), snap)
        assert not r.ok and "core" in r.error

    def boom(*a, **k):
        raise OSError("event post failed")
    drv.click = boom
    r = await p.perform(parse_line("click @1,1"), snap)
    assert not r.ok and "OSError" in r.error
    assert r.finished_ms >= r.started_ms > 0


async def test_action_id_is_echoed(mac):
    p, *_ = mac
    a = parse_line("move @1,1")
    a.id = "a7"
    assert (await p.perform(a)).action_id == "a7"


async def test_element_at(mac):
    p, src, _, _ = mac
    _, n = await ids(p)
    src.hit = {"key": "save"}
    assert await p.element_at(Point(140, 60)) == n["Save"]
    src.hit = {"key": "unknown"}
    assert await p.element_at(Point(1, 1)) is None


async def test_capture_frame(mac):
    p, *_ = mac
    f = await p.capture_frame(max_width=1280)
    assert f is not None and f.png == b"PNG" and f.width == 1280 and f.height == 800
    assert f.scale == pytest.approx(1440 / 1280)
    assert await p.capture_frame() is None  # unchanged
    p.capture.thumb = bytes([255] * 100) + bytes(2460)
    f = await p.capture_frame()
    assert f is not None and f.changed_fraction == pytest.approx(100 / 2560)
    assert p.capture.encoded == 2


async def test_start_raises_permission_error_naming_missing():
    p = MacPlatform(check_permissions_fn=lambda **kw: ["Accessibility", "Screen Recording"])
    with pytest.raises(PermissionError) as e:
        await p.start()
    msg = str(e.value)
    assert "Accessibility" in msg and "Screen Recording" in msg
    assert "Privacy & Security" in msg


async def test_start_ok_warms_up(mac):
    p, src, *_ = mac
    src.warm = lambda: src.calls.append("warm")
    await p.start()
    assert src.calls == ["warm"]
    await p.stop()
    assert len(p.registry) == 0


async def test_user_input_filters_own_events_and_fans_out(mac):
    p, *_ = mac
    FakeTap.instances.clear()
    got1, got2 = [], []

    async def consume(out, n):
        async for ev in p.user_input():
            out.append(ev)
            if len(out) == n:
                return

    t1 = asyncio.create_task(consume(got1, 2))
    t2 = asyncio.create_task(consume(got2, 2))
    while not FakeTap.instances or not FakeTap.instances[0].started or len(p._subs) < 2:
        await asyncio.sleep(0.001)
    assert len(FakeTap.instances) == 1  # one tap for all subscribers
    tap = FakeTap.instances[0]
    tap.emit(C.kCGEventKeyDown, user_data=C.VOCENNA_EVENT_MARKER, keycode=0x00, at_ms=1)  # ours
    tap.emit(C.kCGEventKeyDown, user_data=0, keycode=0x35, at_ms=2)
    tap.emit(C.kCGEventLeftMouseDown, user_data=0, point=(3, 3), at_ms=3)
    await asyncio.wait_for(asyncio.gather(t1, t2), 2)
    for got in (got1, got2):
        assert [(e.kind, e.key) for e in got] == [("key", "escape"), ("mouse", "")]
        assert all(isinstance(e, UserInputEvent) for e in got)
    for _ in range(100):
        if tap.stopped:
            break
        await asyncio.sleep(0.01)
    assert tap.stopped  # last subscriber gone -> tap released


def test_a_window_is_found_by_the_page_it_shows():
    from vocenna.platforms.macos.platform import find_window

    def win(n, app, title):
        return {"number": n, "app": app, "title": title}

    wins = [
        win(1, "WhatsApp", "weather.com talk"), win(2, "Notes", "Maps of weather.com"),
        win(3, "Google Chrome", "New Tab - Google Chrome - Ana"),
        win(4, "Google Chrome", "Google Maps - Google Chrome - Ana"),
        win(5, "Google Chrome", "Weather Forecast and Conditions - The Weather Channel | Weather.com - Google Chrome"),
        win(6, "Google Chrome", "Inbox (3) - Gmail - Google Chrome"), win(7, "Safari", "Pixabay: 5 million free pictures"),
    ]

    def found(want):
        return (find_window(wins, want, ("Google Chrome", "Safari")) or {}).get("number")

    assert found("https://maps.google.com") == 4 and found("https://www.google.com/maps") == 4
    assert found("https://weather.com/today") == 5 and found("weather.com") == 5
    assert found("https://mail.google.com/mail/u/0") == 6
    assert found("https://pixabay.com") == 7 and found("pixabay") == 7
    assert found("notes") == 2 and found("Safari") == 7
    assert found("https://www.youtube.com") is None and found("https://www.google.com") is None
    assert found("https://drive.google.com") is None and found("") is None


def test_a_browser_is_asked_for_its_page_whatever_it_is_called():
    from vocenna.platforms.macos.ax import asks_first

    class Running:
        def __init__(self, file, ident):
            self.file, self.ident = file, ident

        def bundleURL(self):
            return self if self.file else None

        def lastPathComponent(self):
            return self.file

        def bundleIdentifier(self):
            return self.ident

    web = ("Any Browser", "Safari")  # what macOS lists as opening web pages
    assert asks_first(Running("Any Browser.app", "org.example.browser"), web)
    assert asks_first(Running("Keynote.app", "com.apple.iWork.Keynote"), web)
    assert not asks_first(Running("Notes.app", "com.apple.Notes"), web)
    assert not asks_first(Running("", None), web)


def test_a_minimised_program_is_brought_back_although_it_is_the_front_one(monkeypatch):
    from types import SimpleNamespace

    from vocenna.platforms.macos import input as mac_input
    from vocenna.platforms.macos.actions import classify_open

    seen, ran = [False], []

    class Running:
        def processIdentifier(self):
            return 7

        def localizedName(self):
            return "Notes"

        def bundleURL(self):
            return SimpleNamespace(path=lambda: "/Applications/Notes.app")

    def run(args, **_kw):
        ran.append(args)
        seen[0] = True
        return SimpleNamespace(returncode=0, stderr="")

    workspace = SimpleNamespace(sharedWorkspace=lambda: None)
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSURL=None, NSWorkspace=workspace))
    monkeypatch.setattr(mac_input, "_running", lambda _name: Running())
    monkeypatch.setattr(mac_input, "_has_window", lambda _pid: seen[0])
    monkeypatch.setattr(mac_input.subprocess, "run", run)
    opener = mac_input.AppOpener(lambda: "Notes")
    assert opener.open(classify_open("Notes"))[0] and ran == [["open", "/Applications/Notes.app"]]
    assert opener.open(classify_open("Notes"))[0] and len(ran) == 1  # it is on the screen now: nothing to do


class SlowDriver(FakeDriver):
    """Types a letter at a time; `at` is called before each."""

    def __init__(self, at):
        super().__init__()
        self.at, self.typed = at, ""

    def write(self, text, go_on, whole=0, pid=None):
        for ch in text:
            self.at(self.typed)
            if not go_on():
                return False
            self.typed += ch
        return True


async def test_the_rest_is_not_typed_into_a_window_that_comes_to_the_front():
    src = FakeSource()

    def at(typed):
        if typed == "при":
            src.frontmost = lambda: (88, "Telegram")

    drv = SlowDriver(at)
    r = await MacPlatform(source=src, driver=drv).perform(Action(ActionKind.TYPE, text="привет"))
    assert not r.ok and "not typed" in r.error and drv.typed == "при"


async def test_a_clicked_window_may_take_a_moment_to_come_to_the_front():
    src = FakeSource()
    src.list_windows = lambda: [{"pid": 88, "bounds": (0, 0, 500, 500)}]

    def at(typed):
        if typed == "п":
            src.frontmost = lambda: (88, "Atox")

    drv = SlowDriver(at)
    r = await MacPlatform(source=src, driver=drv).perform(parse_line('type "привет" into @5,5'))
    assert r.ok and drv.typed == "привет"


async def test_typing_ends_at_once_when_it_is_stopped():
    begun, stopped = threading.Event(), threading.Event()

    def at(typed):
        if typed == "при":
            begun.set()
            stopped.wait(2)

    drv = SlowDriver(at)
    task = asyncio.create_task(MacPlatform(source=FakeSource(), driver=drv).perform(Action(ActionKind.TYPE, text="привет")))
    await asyncio.to_thread(begun.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    stopped.set()
    await asyncio.sleep(0.05)
    assert drv.typed == "при"


class Page(FakeSource):
    """A long page: a tab and a section of the same name, both out of view."""

    def __init__(self, lands=None):
        super().__init__()
        self.lands = lands
        self.section = node("AXGroup", "section", description="Checks", pos=(0, 0), size=(700, 1))
        self.win["children"] = [
            node("AXLink", "tab", title="Checks (5)", pos=(0, 0), size=(60, 1), actions=["AXPress"]),
            node("AXLink", "price", title="Pricing", pos=(0, 0), size=(60, 1), actions=["AXPress"]),
            node("AXStaticText", "tabtext", value="Checks", pos=(0, 0), size=(50, 1)),
            node("AXStaticText", "talk", value="all the checks have passed here", pos=(0, 30), size=(700, 20)), self.section]

    def scroll_to(self, key):
        if self.lands is not None:
            self.section.update(position=self.lands, size=(700, 90))
        return super().scroll_to(key)

    def read(self, n):
        return super().read(self.section if n == "section" else n)  # (on a Mac a node is its own key)


def make(source):
    driver = FakeDriver()
    return MacPlatform(source=source, driver=driver, opener=FakeOpener(), capture=FakeCapture(), tap_factory=FakeTap,
                       screen_size=(1440, 900), check_permissions_fn=lambda **kw: []), driver


@pytest.mark.parametrize("said", ["checks", "CI checks"])
async def test_a_part_of_the_page_is_scrolled_to_by_its_name(said):
    p, driver = make(source := Page(lands=(0, 100)))
    r = await p.perform(parse_line(f'scroll to "{said}"'), await p.read_tree())
    assert r.ok and source.calls == [("scroll_to", "section")] and driver.calls == []


async def test_what_lies_below_the_part_that_is_seen_is_found_too():
    source = Page(lands=(0, 100))
    source.section["size"] = (700, 0)  # a browser gives it no height, 24 Dec
    p, _ = make(source)
    assert "Checks" not in {e.name for e in (await p.read_tree()).elements.values() if e.role == "group"}
    assert (await p.perform(parse_line('scroll to "checks"'), await p.read_tree())).ok
    assert source.calls == [("scroll_to", "section")]


async def test_what_comes_in_at_the_bottom_edge_is_brought_up():
    p, driver = make(Page(lands=(0, 500)))
    assert (await p.perform(parse_line('scroll to "checks"'), await p.read_tree())).ok
    assert driver.calls == [("scroll", -380, 0, Point(350, 300))]


async def test_a_place_that_cannot_be_scrolled_to_is_reported():
    p, _ = make(source := Page())
    snap = await p.read_tree()
    assert "is called" in (await p.perform(parse_line('scroll to "reviews"'), snap)).error
    assert "did not come into view" in (await p.perform(parse_line('scroll to "checks"'), snap)).error
    source.scrolls = False
    assert "cannot scroll to it" in (await p.perform(parse_line('scroll to "checks"'), snap)).error
