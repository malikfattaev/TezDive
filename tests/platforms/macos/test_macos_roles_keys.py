import pytest

from tezdive.core.keys import NAMED_KEYS, KeyCombo, parse_combo
from tezdive.platforms.macos import constants as C
from tezdive.platforms.macos.keymap import (
    CHAR_KEYCODES,
    NAMED_KEYCODES,
    combo_to_keystroke,
    flags_for,
    keycode_name,
    modifier_sequence,
)
from tezdive.platforms.macos.roles import (
    normalize_actions,
    normalize_role,
    should_fetch_actions,
)

# ---------------------------------------------------------------- roles


@pytest.mark.parametrize(
    "role,subrole,expected",
    [
        ("AXButton", "", "button"),
        ("AXPopUpButton", "", "button"),
        ("AXTextField", "", "textfield"),
        ("AXTextField", "AXSecureTextField", "securetextfield"),
        ("AXTextField", "AXSearchField", "textfield"),
        ("AXTextArea", "", "textfield"),
        ("AXComboBox", "", "textfield"),
        ("AXLink", "", "link"),
        ("AXMenuItem", "", "menuitem"),
        ("AXMenuBarItem", "", "menuitem"),
        ("AXCheckBox", "", "checkbox"),
        ("AXCheckBox", "AXSwitch", "checkbox"),
        ("AXRadioButton", "", "radio"),
        ("AXRadioButton", "AXTabButton", "tab"),
        ("AXTable", "", "list"),
        ("AXOutline", "", "list"),
        ("AXList", "", "list"),
        ("AXRow", "", "row"),
        ("AXRow", "AXOutlineRow", "row"),
        ("AXStaticText", "", "text"),
        ("AXHeading", "", "text"),
        ("AXWindow", "AXStandardWindow", "window"),
        ("AXSheet", "", "window"),
        ("AXGroup", "", "group"),
        ("AXScrollArea", "", "group"),
        ("AXWebArea", "", "group"),
        ("AXImage", "", "other"),
        ("AXSlider", "", "other"),
        ("AXSomethingNew", "", "other"),
        ("", "", "other"),
    ],
)
def test_normalize_role(role, subrole, expected):
    assert normalize_role(role, subrole) == expected


def test_clickable_group_becomes_button():
    assert normalize_role("AXGroup", "", ["AXPress", "AXShowMenu"]) == "button"
    assert normalize_role("AXImage", "", ["AXPress"]) == "button"
    assert normalize_role("AXGroup", "", ["AXShowMenu"]) == "group"
    assert normalize_role("AXStaticText", "", ["AXPress"]) == "text"


def test_normalize_actions():
    assert normalize_actions(["AXPress", "AXShowMenu", "AXWeird", "AXPress"], "button") == [
        "press", "menu"]
    assert normalize_actions([], "textfield") == ["focus"]
    assert normalize_actions(None, "securetextfield") == ["focus"]


def test_should_fetch_actions():
    assert should_fetch_actions("AXButton", False)
    assert not should_fetch_actions("AXGroup", False)
    assert should_fetch_actions("AXGroup", True)
    assert not should_fetch_actions("AXScrollArea", True)


# ---------------------------------------------------------------- keys


def test_every_named_key_has_a_keycode():
    assert set(NAMED_KEYS) <= set(NAMED_KEYCODES)


def test_letters_and_digits_have_keycodes():
    for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
        assert ch in CHAR_KEYCODES
    assert len(set(CHAR_KEYCODES.values())) == len(CHAR_KEYCODES)  # no duplicates


@pytest.mark.parametrize(
    "combo,code,flags,mods",
    [
        ("cmd+c", 0x08, C.kCGEventFlagMaskCommand, ("cmd",)),
        ("cmd+shift+t", 0x11, C.kCGEventFlagMaskCommand | C.kCGEventFlagMaskShift, ("cmd", "shift")),
        ("ctrl+alt+delete", 0x75,
         C.kCGEventFlagMaskControl | C.kCGEventFlagMaskAlternate | C.kCGEventFlagMaskSecondaryFn,
         ("ctrl", "alt")),
        ("enter", 0x24, 0, ()),
        ("escape", 0x35, 0, ()),
        ("backspace", 0x33, 0, ()),
        ("tab", 0x30, 0, ()),
        ("space", 0x31, 0, ()),
        ("f5", 0x60, C.kCGEventFlagMaskSecondaryFn, ()),
        ("cmd++", 0x18, C.kCGEventFlagMaskCommand | C.kCGEventFlagMaskShift, ("cmd", "shift")),
        ("cmd+=", 0x18, C.kCGEventFlagMaskCommand, ("cmd",)),
        ("cmd+/", 0x2C, C.kCGEventFlagMaskCommand, ("cmd",)),
        ("?", 0x2C, C.kCGEventFlagMaskShift, ("shift",)),
    ],
)
def test_combo_to_keystroke(combo, code, flags, mods):
    ks = combo_to_keystroke(combo)
    assert (ks.keycode, ks.flags, ks.modifiers, ks.char) == (code, flags, mods, "")


def test_arrow_keys_carry_hardware_flags():
    ks = combo_to_keystroke("shift+left")
    assert ks.keycode == 0x7B
    assert ks.flags == (C.kCGEventFlagMaskShift | C.kCGEventFlagMaskSecondaryFn
                        | C.kCGEventFlagMaskNumericPad)


def test_non_us_char_falls_back_to_unicode():
    ks = combo_to_keystroke(KeyCombo(("cmd",), "é"))
    assert ks.char == "é" and ks.keycode == 0 and ks.flags == C.kCGEventFlagMaskCommand


def test_accepts_parsed_combo():
    assert combo_to_keystroke(parse_combo("Command+Option+Esc")) == combo_to_keystroke("cmd+alt+escape")


def test_flags_for():
    assert flags_for(("cmd", "ctrl", "alt", "shift", "fn")) == 0x00100000 | 0x00040000 | 0x00080000 | 0x00020000 | 0x00800000


def test_modifier_sequence_accumulates_and_releases():
    seq = modifier_sequence(combo_to_keystroke("cmd+shift+t"))
    cmd, shift = C.kCGEventFlagMaskCommand, C.kCGEventFlagMaskShift
    assert seq == [
        (0x37, cmd, True),
        (0x38, cmd | shift, True),
        (0x11, cmd | shift, True),
        (0x11, cmd | shift, False),
        (0x38, cmd, False),
        (0x37, 0, False),
    ]


def test_modifier_sequence_plain_key():
    assert modifier_sequence(combo_to_keystroke("enter")) == [(0x24, 0, True), (0x24, 0, False)]


def test_keycode_names():
    assert keycode_name(0x35) == "escape"
    assert keycode_name(0x24) == "enter"
    assert keycode_name(0x00) == "a"
    assert keycode_name(0x37) == "cmd"
    assert keycode_name(0x36) == "cmd"  # right command
    assert keycode_name(0x7E) == "up"
    assert keycode_name(0xEE) == "keycode:238"
