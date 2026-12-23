"""Key combos -> macOS virtual key codes + CGEventFlags, and back (for user_input key names).

Pure Python; no PyObjC. Key codes are the ANSI (US) physical positions from
HIToolbox/Events.h (kVK_*). On other layouts, KEY combos with a character key press the key at
the US position (cmd+z on a German layout presses the key labelled Y). TYPE does not have this
problem: it sends Unicode strings. See docs/notes/macos.md, "Questions for owner".
"""

from __future__ import annotations

from dataclasses import dataclass

from ...core.keys import KeyCombo, parse_combo
from . import constants as C

# kVK_ANSI_* codes for characters (unshifted).
CHAR_KEYCODES: dict[str, int] = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07,
    "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10,
    "t": 0x11, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "=": 0x18,
    "9": 0x19, "7": 0x1A, "-": 0x1B, "8": 0x1C, "0": 0x1D, "]": 0x1E, "o": 0x1F, "u": 0x20,
    "[": 0x21, "i": 0x22, "p": 0x23, "l": 0x25, "j": 0x26, "'": 0x27, "k": 0x28, ";": 0x29,
    "\\": 0x2A, ",": 0x2B, "/": 0x2C, "n": 0x2D, "m": 0x2E, ".": 0x2F, "`": 0x32,
}

# Characters typed with shift on a US keyboard -> their unshifted key.
SHIFTED_CHARS: dict[str, str] = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9",
    ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";", '"': "'", "<": ",",
    ">": ".", "?": "/", "~": "`",
}

# Every name in tezdive.core.keys.NAMED_KEYS.
NAMED_KEYCODES: dict[str, int] = {
    "enter": 0x24, "tab": 0x30, "space": 0x31, "backspace": 0x33, "escape": 0x35,
    "delete": 0x75,  # forward delete
    "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
    "home": 0x73, "end": 0x77, "pageup": 0x74, "pagedown": 0x79,
    "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61, "f7": 0x62,
    "f8": 0x64, "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
}

MODIFIER_KEYCODES: dict[str, int] = {"cmd": 0x37, "shift": 0x38, "alt": 0x3A, "ctrl": 0x3B, "fn": 0x3F}
# Right-hand modifiers and caps lock, only for naming user key events.
_EXTRA_NAMES: dict[int, str] = {0x36: "cmd", 0x3C: "shift", 0x3D: "alt", 0x3E: "ctrl", 0x39: "capslock"}

MODIFIER_FLAGS: dict[str, int] = {
    "cmd": C.kCGEventFlagMaskCommand,
    "shift": C.kCGEventFlagMaskShift,
    "alt": C.kCGEventFlagMaskAlternate,
    "ctrl": C.kCGEventFlagMaskControl,
    "fn": C.kCGEventFlagMaskSecondaryFn,
}

# Flags real hardware sets on these keys; some apps check them (arrows carry fn + numpad).
_ARROWS = {"left", "right", "up", "down"}
_FN_KEYS = {"home", "end", "pageup", "pagedown", "delete"} | {f"f{i}" for i in range(1, 13)}


@dataclass(frozen=True)
class KeyStroke:
    """One key to press with the given flags. `char` is set when the key has no key code on
    the US layout: the backend then sends it as a Unicode string on keycode 0."""

    keycode: int
    flags: int
    modifiers: tuple[str, ...] = ()  # modifier keys to hold (pressed before, released after)
    char: str = ""


def flags_for(modifiers: tuple[str, ...] | list[str]) -> int:
    f = 0
    for m in modifiers:
        f |= MODIFIER_FLAGS[m]
    return f


def combo_to_keystroke(combo: KeyCombo | str) -> KeyStroke:
    """Map a parsed (or raw) combo to a key code + flags."""
    if isinstance(combo, str):
        combo = parse_combo(combo)
    mods = list(combo.modifiers)
    key = combo.key
    hw_flags = 0
    char = ""
    if key in NAMED_KEYCODES:
        code = NAMED_KEYCODES[key]
        if key in _ARROWS:
            hw_flags = C.kCGEventFlagMaskSecondaryFn | C.kCGEventFlagMaskNumericPad
        elif key in _FN_KEYS:
            hw_flags = C.kCGEventFlagMaskSecondaryFn
    elif key in CHAR_KEYCODES:
        code = CHAR_KEYCODES[key]
    elif key in SHIFTED_CHARS:
        code = CHAR_KEYCODES[SHIFTED_CHARS[key]]
        if "shift" not in mods:
            mods.append("shift")
    elif key.isalpha() and key.lower() in CHAR_KEYCODES:  # parse_combo lowercases, but be safe
        code = CHAR_KEYCODES[key.lower()]
        if "shift" not in mods:
            mods.append("shift")
    else:
        code, char = 0, key  # e.g. "é": no US key code, send as Unicode
    ordered = tuple(m for m in ("cmd", "ctrl", "alt", "shift", "fn") if m in mods)
    return KeyStroke(code, flags_for(ordered) | hw_flags, ordered, char)


def modifier_sequence(ks: KeyStroke) -> list[tuple[int, int, bool]]:
    """The full event list for a keystroke: (keycode, flags, key_down).

    Modifiers go down one by one (flags accumulate), then the key, then modifiers up in reverse.
    """
    events: list[tuple[int, int, bool]] = []
    held = 0
    for m in ks.modifiers:
        held |= MODIFIER_FLAGS[m]
        events.append((MODIFIER_KEYCODES[m], held, True))
    events.append((ks.keycode, ks.flags, True))
    events.append((ks.keycode, ks.flags, False))
    for m in reversed(ks.modifiers):
        held &= ~MODIFIER_FLAGS[m]
        events.append((MODIFIER_KEYCODES[m], held, False))
    return events


_KEYCODE_NAMES: dict[int, str] = {}
for _name, _code in CHAR_KEYCODES.items():
    _KEYCODE_NAMES[_code] = _name
for _name, _code in NAMED_KEYCODES.items():
    _KEYCODE_NAMES[_code] = _name
for _name, _code in MODIFIER_KEYCODES.items():
    _KEYCODE_NAMES[_code] = _name
_KEYCODE_NAMES.update(_EXTRA_NAMES)
_KEYCODE_NAMES[0x4C] = "enter"  # keypad enter
_KEYCODE_NAMES[0x47] = "clear"


def keycode_name(code: int) -> str:
    """Name for a key code in a user key event, e.g. 0x35 -> "escape"."""
    return _KEYCODE_NAMES.get(code, f"keycode:{code}")
