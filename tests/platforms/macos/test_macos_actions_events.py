import pytest

from vocenna.core.types import AXSnapshot, Point, Rect, Target, UIElement
from vocenna.platforms.macos import constants as C
from vocenna.platforms.macos.actions import (
    OpenTarget,
    TargetError,
    app_name_matches,
    can_set_value,
    chunk_utf16,
    classify_open,
    drag_path,
    drag_steps,
    letters,
    plan_typing,
    plan_writing,
    resolve_point,
    scroll_area,
    scroll_deltas,
    scroll_steps,
    utf16_len,
)
from vocenna.platforms.macos.eventfilter import (
    InputEventMapper,
    MoveThrottle,
    OwnEventFilter,
    event_kind,
)
from vocenna.platforms.macos.tap import TAP_EVENT_TYPES, event_mask


def snap():
    els = [
        UIElement("e1", "window", "W", bounds=Rect(0, 0, 800, 600)),
        UIElement("e2", "button", "Save", bounds=Rect(100, 50, 80, 20)),
        UIElement("e3", "text", "No bounds"),
    ]
    return AXSnapshot("App", "W", {e.id: e for e in els})


def test_resolve_point():
    s = snap()
    assert resolve_point(Target(element="e2"), s) == Point(140, 60)
    assert resolve_point(Target(point=Point(3, 4)), None) == Point(3, 4)
    with pytest.raises(TargetError, match="no element"):
        resolve_point(Target(element="e99"), s)
    with pytest.raises(TargetError, match="no bounds"):
        resolve_point(Target(element="e3"), s)
    with pytest.raises(TargetError, match="snapshot"):
        resolve_point(Target(element="e2"), None)
    with pytest.raises(TargetError, match="pointer model"):
        resolve_point(Target(description="the blue button"), s)
    with pytest.raises(TargetError):
        resolve_point(None, s)


@pytest.mark.parametrize(
    "direction,amount,expected",
    [("up", 3, (300, 0)), ("down", 8, (-800, 0)), ("left", 2, (0, 80)), ("right", 1, (0, -40)),
     ("DOWN", 0, (-100, 0)), ("down", -4, (-100, 0))],
)
def test_scroll_deltas(direction, amount, expected):
    assert scroll_deltas(direction, amount, Rect(0, 0, 400, 1000)) == expected


@pytest.mark.parametrize("total", [0, 7, -49, 790, -792, 20_001])
def test_a_scroll_is_many_small_steps_that_add_up(total):
    steps = scroll_steps(total)
    assert sum(steps) == total and len(steps) <= 200
    assert abs(total) > 10_000 or max(map(abs, steps)) <= 50


def test_where_the_wheel_is_turned():
    """23 Dec: a chat's list was 3829 points long, its middle 941 above the screen: nothing moved."""
    snap = AXSnapshot("Чат", "Чат", {
        "w": UIElement("w", "window", bounds=Rect(0, 34, 1710, 990)),
        "l": UIElement("l", "list", bounds=Rect(611, -2856, 1099, 3829)),
        "row": UIElement("row", "row", bounds=Rect(611, 300, 1099, 40), parent="l"),
        "gone": UIElement("gone", "text", bounds=Rect(611, -900, 1099, 40))})
    on = lambda name: scroll_area(Target(element=name), snap, Point(5, 5), (1710, 1107))
    point, area = on("l")
    assert area == Rect(611, 34, 1099, 939) and area.contains(point)
    assert resolve_point(Target(element="l"), snap) == point
    assert on("row") == (Point(1160.5, 320), area)  # turned over the row, as far as its list goes
    assert on("gone")[1] == Rect(0, 34, 1710, 990)
    # with no target: the part of the window under the pointer, or the window when it is elsewhere
    assert scroll_area(None, snap, Point(300, 500), (1710, 1107))[0] == Point(300, 500)
    assert scroll_area(None, snap, Point(300, 5), (1710, 1107))[0] == Point(855, 529)
    assert scroll_area(None, None, Point(300, 5), (1710, 1107)) == (Point(300, 5), Rect(0, 0, 1710, 1107))


def test_scroll_bad_direction():
    with pytest.raises(ValueError):
        scroll_deltas("sideways", 1, Rect(0, 0, 10, 10))


def test_drag_path():
    path = drag_path(Point(0, 0), Point(100, 50), 4)
    assert path == [Point(25, 12.5), Point(50, 25), Point(75, 37.5), Point(100, 50)]
    assert drag_path(Point(1, 1), Point(1, 1), 0) == [Point(1, 1)]
    assert drag_steps(Point(0, 0), Point(10, 0)) == 4
    assert drag_steps(Point(0, 0), Point(240, 0)) == 10
    assert drag_steps(Point(0, 0), Point(5000, 0)) == 40


def test_chunk_utf16_respects_surrogates():
    assert chunk_utf16("abcdef", 4) == ["abcd", "ef"]
    emoji = "\U0001F600"
    assert utf16_len(emoji) == 2
    chunks = chunk_utf16("abc" + emoji + "d", 4)
    assert chunks == ["abc", emoji + "d"]
    assert all(utf16_len(c) <= 4 for c in chunks)
    assert "".join(chunk_utf16("x" * 45)) == "x" * 45
    assert [len(c) for c in chunk_utf16("x" * 45)] == [20, 20, 5]
    assert chunk_utf16("") == []


def test_a_letter_made_of_several_characters_is_typed_as_one():
    family, thumb, flag, accent = "👨\u200d👩\u200d👧", "👍🏽", "🇺🇿", "и\u0306"
    assert letters(f"a{family}{thumb}{flag}{flag}{accent}b") == ["a", family, thumb, flag, flag, accent, "b"]


def test_watched_typing_goes_letter_by_letter_and_never_takes_long():
    pieces, gap = plan_writing("Привет, я еду\n")
    assert pieces == [*(("text", c) for c in "Привет, я еду"), ("key", "enter")] and gap == 15
    for size in (99, 101, 450, 3000, 20_000):
        pieces, gap = plan_writing("x" * size)
        assert "".join(c for _, c in pieces) == "x" * size and max(len(c) for _, c in pieces) <= 20
        assert len(pieces) * gap <= 1600
    line, _ = plan_writing("x" * 50, whole=1000)  # one line of a long text goes at the speed of the whole
    assert len(line) == 5
    assert plan_writing("")[0] == []


def test_plan_typing():
    assert plan_typing("hello") == [("text", "hello")]
    assert plan_typing("a\nb\tc") == [("text", "a"), ("key", "enter"), ("text", "b"),
                                      ("key", "tab"), ("text", "c")]
    assert plan_typing("x\r\ny") == [("text", "x"), ("key", "enter"), ("text", "y")]
    assert plan_typing("\n") == [("key", "enter")]
    assert plan_typing("Grüße ü") == [("text", "Grüße ü")]
    assert plan_typing("y" * 25) == [("text", "y" * 20), ("text", "y" * 5)]


def test_can_set_value():
    tf = UIElement("e1", "textfield")
    assert can_set_value(tf, "plain text")
    assert not can_set_value(tf, "two\nlines")
    assert not can_set_value(UIElement("e2", "securetextfield"), "pw")
    assert not can_set_value(UIElement("e3", "button"), "x")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Safari", OpenTarget("app", "Safari")),
        ("Google Chrome", OpenTarget("app", "Google Chrome")),
        ("Visual Studio Code.app", OpenTarget("app", "Visual Studio Code")),
        ("https://example.com/a?b=1", OpenTarget("url", "https://example.com/a?b=1")),
        ("mailto:a@b.com", OpenTarget("url", "mailto:a@b.com")),
        ("example.com", OpenTarget("url", "https://example.com")),
        ("www.github.com/x/y", OpenTarget("url", "https://www.github.com/x/y")),
        ("localhost:3000", OpenTarget("url", "http://localhost:3000")),
        ("127.0.0.1:8080/x", OpenTarget("url", "http://127.0.0.1:8080/x")),
        ("/tmp/a.txt", OpenTarget("file", "/tmp/a.txt")),
        ("~/notes.md", OpenTarget("file", "~/notes.md")),
        ("System Settings", OpenTarget("app", "System Settings")),
    ],
)
def test_classify_open(text, expected):
    assert classify_open(text) == expected


def test_classify_open_empty():
    with pytest.raises(ValueError):
        classify_open("  ")


def test_app_name_matches():
    assert app_name_matches("safari", "Safari")
    assert app_name_matches("Safari.app", "Safari")
    assert not app_name_matches("Safari", "")
    assert not app_name_matches("chrome", "Google Chrome")
    assert app_name_matches("chrome", "Google Chrome", fuzzy=True)
    assert not app_name_matches("go", "Google Chrome", fuzzy=True)  # too short
    assert not app_name_matches("rome", "Google Chrome", fuzzy=True)  # not a whole word


# ---------------------------------------------------------------- user input filtering


def test_event_kind():
    assert event_kind(C.kCGEventLeftMouseDown) == "mouse"
    assert event_kind(C.kCGEventScrollWheel) == "mouse"
    assert event_kind(C.kCGEventKeyDown) == "key"
    assert event_kind(C.kCGEventKeyUp) is None
    assert event_kind(C.kCGEventFlagsChanged) is None


def test_marker_value():
    assert C.VOCENNA_EVENT_MARKER == int.from_bytes(b"TAND", "big")


def test_own_event_filter_marker_and_grace():
    f = OwnEventFilter(grace_ms=50, radius=2)
    assert f.is_own(C.VOCENNA_EVENT_MARKER, "key", None, 0)
    assert not f.is_own(0, "key", None, 0)
    assert not f.is_own(0, "mouse", (10, 10), 0)  # nothing posted yet
    f.note_posted((100, 100), 1000)
    assert f.is_own(0, "mouse", (101, 99), 1020)  # derived event near our post
    assert not f.is_own(0, "mouse", (150, 100), 1020)  # human elsewhere
    assert not f.is_own(0, "mouse", (100, 100), 1100)  # after the grace window
    assert not f.is_own(0, "key", (100, 100), 1010)  # key events need the marker
    f.note_posted(None, 2000)  # key post: keeps last point, refreshes time
    assert f.is_own(0, "mouse", (100, 100), 2010)


def test_move_throttle():
    t = MoveThrottle(50)
    assert t.allow(0)
    assert not t.allow(10)
    assert t.allow(50)
    assert not t.allow(99)


def test_mapper():
    m = InputEventMapper(OwnEventFilter(), MoveThrottle(50))
    ev = m.map(C.kCGEventKeyDown, user_data=0, keycode=0x35, at_ms=1.0)
    assert ev is not None and ev.kind == "key" and ev.key == "escape" and ev.at_ms == 1.0
    assert m.map(C.kCGEventKeyDown, user_data=C.VOCENNA_EVENT_MARKER, keycode=0x35, at_ms=2) is None
    assert m.map(C.kCGEventKeyUp, user_data=0, keycode=0x35, at_ms=3) is None
    click = m.map(C.kCGEventLeftMouseDown, user_data=0, point=(5, 5), at_ms=4)
    assert click is not None and click.kind == "mouse" and click.key == ""
    assert m.map(C.kCGEventMouseMoved, user_data=0, point=(5, 5), at_ms=100) is not None
    assert m.map(C.kCGEventMouseMoved, user_data=0, point=(6, 5), at_ms=120) is None  # throttled
    assert m.map(C.kCGEventLeftMouseUp, user_data=0, point=(6, 5), at_ms=121) is not None  # clicks never


def test_event_mask():
    mask = event_mask()
    for t in TAP_EVENT_TYPES:
        assert mask & (1 << t)
    assert not mask & (1 << C.kCGEventKeyUp)
    assert event_mask((1, 10)) == 0b10000000010
