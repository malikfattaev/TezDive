"""Pure-logic tests for the Linux backend: no X server needed."""

from __future__ import annotations

import subprocess
import sys

import pytest

from tezdive.core.platform import UserInputEvent
from tezdive.core.types import AXSnapshot, Point, Rect, UIElement
from tezdive.platforms.linux.keymap import (
    KeyStroke,
    SpareKeycodes,
    XK_Alt_L,
    XK_Control_L,
    XK_Return,
    XK_Shift_L,
    XK_Super_L,
    char_to_keysym,
    combo_keysyms,
    keysym_name,
    keysym_to_char,
    plan_text,
    resolve,
)
from tezdive.platforms.linux.ledger import (
    BUTTON_PRESS,
    BUTTON_RELEASE,
    KEY_PRESS,
    KEY_RELEASE,
    MOTION_NOTIFY,
    SelfInputLedger,
)
from tezdive.platforms.linux.platform import desktop_exec, element_at
from tezdive.platforms.linux.tree import IdAllocator, normalise_role

# ------------------------------------------------------------------ import hygiene


def test_import_does_not_pull_optional_deps():
    code = (
        "import sys, tezdive.platforms.linux as m; m.LinuxPlatform();"
        "bad = [k for k in ('Xlib', 'mss', 'PIL', 'gi') if k in sys.modules];"
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


# ------------------------------------------------------------------ keysyms


@pytest.mark.parametrize(
    "ch,ks",
    [("a", 0x61), ("A", 0x41), (" ", 0x20), ("~", 0x7E), ("é", 0xE9), ("ÿ", 0xFF),
     ("₹", 0x10020B9), ("€", 0x10020AC), ("α", 0x10003B1), ("\n", XK_Return), ("\t", 0xFF09)],
)
def test_char_to_keysym(ch, ks):
    assert char_to_keysym(ch) == ks
    if ch not in "\t\n":
        assert keysym_to_char(ks) == ch


def test_char_to_keysym_rejects_strings():
    with pytest.raises(ValueError):
        char_to_keysym("ab")


def test_keysym_name():
    assert keysym_name(0xFF1B) == "escape"
    assert keysym_name(0x41) == "a"
    assert keysym_name(0xE9) == "é"
    assert keysym_name(XK_Control_L) == "ctrl"
    assert keysym_name(0xFFFFFE).startswith("0x")


@pytest.mark.parametrize(
    "combo,cmd_as_ctrl,mods,key",
    [
        ("ctrl+shift+t", False, [XK_Control_L, XK_Shift_L], 0x74),
        ("cmd+c", False, [XK_Super_L], 0x63),
        ("cmd+c", True, [XK_Control_L], 0x63),
        ("alt+f4", False, [XK_Alt_L], 0xFFC1),
        ("enter", False, [], XK_Return),
        ("pageup", False, [], 0xFF55),
        ("f12", False, [], 0xFFC9),
        ("cmd++", False, [XK_Super_L], 0x2B),
        ("fn+left", False, [], 0xFF51),  # fn has no X keysym: dropped
    ],
)
def test_combo_keysyms(combo, cmd_as_ctrl, mods, key):
    assert combo_keysyms(combo, cmd_as_ctrl=cmd_as_ctrl) == (mods, key)


def _lookup(table):
    return lambda ks: table.get(ks, [])


def test_resolve_prefers_plain_level_and_ignores_altgr():
    table = {0x61: [(38, 2), (38, 0)], 0x41: [(38, 1), (38, 3)], 0xE9: [(26, 2)]}
    assert resolve(0x61, _lookup(table)) == KeyStroke(38, shift=False)
    assert resolve(0x41, _lookup(table)) == KeyStroke(38, shift=True)
    assert resolve(0xE9, _lookup(table)) is None  # only on AltGr: use a spare keycode
    assert resolve(0x10020B9, _lookup(table)) is None


def test_plan_text_marks_missing_once():
    table = {0x68: [(43, 0)], 0x6C: [(46, 0)], 0x6F: [(32, 0)], 0x20: [(65, 0)]}
    steps, missing = plan_text("héllo ₹é", _lookup(table))
    assert missing == [0xE9, 0x10020B9]
    assert steps[0] == KeyStroke(43) and steps[1] == 0xE9 and steps[-1] == 0xE9
    assert len(steps) == 8


def test_spare_keycodes_lru_and_batches():
    sp = SpareKeycodes([93, 97, 103])
    m, ch = sp.assign([1, 2])
    assert m == {1: 93, 2: 97} and ch == {93: 1, 97: 2}
    m, ch = sp.assign([2])  # already bound: no change, refreshed in LRU
    assert m == {2: 97} and ch == {}
    m, ch = sp.assign([3, 4])  # 3 takes the free one, 4 evicts the LRU (1)
    assert m == {3: 103, 4: 93} and ch == {103: 3, 93: 4}
    # a batch larger than the pool binds what fits, in order, never evicting itself
    m, ch = sp.assign([5, 6, 7, 8])
    assert list(m) == [5, 6, 7] and len(set(m.values())) == 3


# ------------------------------------------------------------------ self-input ledger


def test_ledger_drops_own_events_and_keeps_human():
    led = SelfInputLedger()
    led.expect(MOTION_NOTIFY, 0, 10, 20)
    led.expect(BUTTON_PRESS, 1)
    led.expect(BUTTON_RELEASE, 1)
    assert led.is_ours(MOTION_NOTIFY, 0, 10, 20)
    assert not led.is_ours(MOTION_NOTIFY, 0, 11, 20)  # human jiggle in between
    assert led.is_ours(BUTTON_PRESS, 1)
    assert not led.is_ours(KEY_PRESS, 38)  # human key
    assert led.is_ours(BUTTON_RELEASE, 1)
    assert led.pending() == 0
    assert not led.is_ours(BUTTON_PRESS, 1)  # a later human click is not ours


def test_ledger_skipped_motion_is_discarded_on_later_match():
    led = SelfInputLedger()
    led.expect(MOTION_NOTIFY, 0, 5, 5)  # pointer already there: server sends no event
    led.expect(KEY_PRESS, 38)
    led.expect(KEY_RELEASE, 38)
    assert led.is_ours(KEY_PRESS, 38)
    assert led.pending() == 1  # the motion entry is gone with it
    assert not led.is_ours(MOTION_NOTIFY, 0, 5, 5)  # now a human motion there counts
    assert led.is_ours(KEY_RELEASE, 38)


def test_ledger_ttl():
    led = SelfInputLedger(ttl_ms=100)
    led.expect(KEY_PRESS, 38)
    t = led._pending[0].at_ms
    assert not led.is_ours(KEY_PRESS, 38, at_ms=t + 500)  # expired: treated as human
    assert led.pending() == 0


def test_record_watcher_handle_filters_and_throttles():
    from tezdive.platforms.linux.watch import RecordWatcher

    got: list[UserInputEvent] = []
    led = SelfInputLedger()
    w = RecordWatcher(None, led, got.append, motion_interval_ms=10_000)
    led.expect(KEY_PRESS, 38)
    w.handle(KEY_PRESS, 38, 0, 0)  # ours
    w.handle(KEY_PRESS, 40, 0, 0)  # human
    w.handle(KEY_RELEASE, 40, 0, 0)  # releases never reported
    w.handle(MOTION_NOTIFY, 0, 1, 1)
    w.handle(MOTION_NOTIFY, 0, 2, 2)  # throttled
    w.handle(BUTTON_PRESS, 1, 2, 2)
    assert [e.kind for e in got] == ["key", "mouse", "mouse"]
    assert w.dropped == 1


# ------------------------------------------------------------------ capture math


@pytest.mark.parametrize(
    "w,h,maxw,expected",
    [
        (2560, 1600, 1280, (1280, 800, 2.0)),
        (1280, 800, 1280, (1280, 800, 1.0)),
        (1280, 800, 1920, (1280, 800, 1.0)),  # never upscale
        (1920, 1080, 1280, (1280, 720, 1.5)),
        (1366, 768, 1000, (1000, 562, 1.366)),
        (1280, 800, 0, (1280, 800, 1.0)),
    ],
)
def test_scaled_size(w, h, maxw, expected):
    from tezdive.platforms.linux.capture import scaled_size

    got = scaled_size(w, h, maxw)
    assert got[:2] == expected[:2]
    assert got[2] == pytest.approx(expected[2])
    # a frame pixel at the far edge maps back to the screen edge
    assert got[0] * got[2] == pytest.approx(w)


def test_changed_fraction_and_capturer_with_fed_images():
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw, PngImagePlugin  # noqa: F401

    from tezdive.platforms.linux.capture import ScreenCapturer, changed_fraction, thumbnail

    a = Image.new("RGB", (1280, 800), (200, 200, 200))
    b = a.copy()
    ImageDraw.Draw(b).rectangle([100, 100, 219, 139], fill=(30, 80, 190))  # a 120x40 button
    ta, tb = thumbnail(a), thumbnail(b)
    assert ta.size == (320, 200)
    assert changed_fraction(ta, ta) == 0.0
    frac = changed_fraction(ta, tb)
    assert frac == pytest.approx(120 * 40 / (1280 * 800), rel=0.25)
    assert changed_fraction(ta, thumbnail(Image.new("RGB", (640, 400)))) == 1.0

    cap = ScreenCapturer()
    f1 = cap.capture(640, 0.002, image=a)
    assert f1 is not None and (f1.width, f1.height) == (640, 400) and f1.scale == 2.0
    assert f1.changed_fraction == 1.0 and f1.png.startswith(b"\x89PNG")
    assert cap.capture(640, 0.002, image=a.copy()) is None
    # a tiny change (one character-sized blob) stays below the threshold...
    c = a.copy()
    ImageDraw.Draw(c).rectangle([500, 500, 507, 511], fill=(0, 0, 0))
    assert cap.capture(640, 0.002, image=c) is None
    # ...a button-sized one does not, and the comparison is against the last *returned* frame
    f2 = cap.capture(640, 0.002, image=b)
    assert f2 is not None and f2.changed_fraction > 0.002
    import io

    assert Image.open(io.BytesIO(f2.png)).size == (640, 400)


# ------------------------------------------------------------------ tree helpers


def test_roles_and_ids():
    assert normalise_role("push button") == "button"
    assert normalise_role("Entry") == "textfield"
    assert normalise_role("page tab") == "tab"
    assert normalise_role("something new") == "other"
    ids = IdAllocator()
    assert ids.get(("x", 5)) == "e1" and ids.get(("x", 9)) == "e2" and ids.get(("x", 5)) == "e1"


def test_element_at_picks_smallest():
    els = [
        UIElement("e1", "window", "W", bounds=Rect(0, 0, 600, 400)),
        UIElement("e2", "other", "OK", bounds=Rect(20, 20, 120, 40), parent="e1"),
        UIElement("e3", "other", "nobounds"),
    ]
    snap = AXSnapshot("A", "W", {e.id: e for e in els})
    assert element_at(snap, Point(30, 30)) == "e2"
    assert element_at(snap, Point(300, 300)) == "e1"
    assert element_at(snap, Point(900, 900)) is None


def test_desktop_exec(tmp_path):
    (tmp_path / "org.example.Text-Editor.desktop").write_text(
        "[Desktop Entry]\nName=Text Editor\nExec=gnome-text-editor --new-window %U\n"
        "[Desktop Action new]\nName=Other\nExec=nope\n"
    )
    assert desktop_exec("text editor", (str(tmp_path),)) == ["gnome-text-editor", "--new-window"]
    assert desktop_exec("Text-Editor", (str(tmp_path),)) == ["gnome-text-editor", "--new-window"]
    assert desktop_exec("calculator", (str(tmp_path),)) is None
