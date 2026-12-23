"""Pure key logic for the X11 backend: key names and characters -> X keysyms, and the plan
for pressing them given a keysym -> keycode lookup. No Xlib import, so it is unit-testable
without an X server.

Keysym values come from X11/keysymdef.h:
- Latin-1 characters (U+0020..U+007E, U+00A0..U+00FF) have keysym == code point.
- Any other Unicode character U+XXXX has keysym 0x01000000 | XXXX (the X "Unicode keysym").
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ...core.keys import KeyCombo, parse_combo

XK_Shift_L = 0xFFE1
XK_Control_L = 0xFFE3
XK_Alt_L = 0xFFE9
XK_Super_L = 0xFFEB
XK_Return = 0xFF0D
XK_Tab = 0xFF09
XK_BackSpace = 0xFF08

NAMED_KEYSYMS: dict[str, int] = {
    "enter": XK_Return,
    "tab": XK_Tab,
    "space": 0x0020,
    "backspace": XK_BackSpace,
    "delete": 0xFFFF,
    "escape": 0xFF1B,
    "up": 0xFF52,
    "down": 0xFF54,
    "left": 0xFF51,
    "right": 0xFF53,
    "home": 0xFF50,
    "end": 0xFF57,
    "pageup": 0xFF55,  # Prior
    "pagedown": 0xFF56,  # Next
    **{f"f{i}": 0xFFBE + i - 1 for i in range(1, 13)},
}
# Reverse map for reporting real key presses (user_input) with core key names.
KEYSYM_NAMES: dict[int, str] = {v: k for k, v in NAMED_KEYSYMS.items()}
KEYSYM_NAMES.update({
    0xFF8D: "enter",  # KP_Enter
    XK_Shift_L: "shift", 0xFFE2: "shift",
    XK_Control_L: "ctrl", 0xFFE4: "ctrl",
    XK_Alt_L: "alt", 0xFFEA: "alt", 0xFE03: "alt",  # ISO_Level3_Shift (AltGr)
    XK_Super_L: "cmd", 0xFFEC: "cmd",
})


def modifier_keysym(mod: str, *, cmd_as_ctrl: bool = False) -> int | None:
    """Core modifier name -> keysym. "fn" has no X equivalent and returns None."""
    if mod == "cmd":
        return XK_Control_L if cmd_as_ctrl else XK_Super_L
    return {"ctrl": XK_Control_L, "alt": XK_Alt_L, "shift": XK_Shift_L}.get(mod)


def char_to_keysym(ch: str) -> int:
    """One character -> keysym. Newline and tab map to Return and Tab."""
    if len(ch) != 1:
        raise ValueError(f"expected one character, got {ch!r}")
    if ch in "\n\r":
        return XK_Return
    if ch == "\t":
        return XK_Tab
    if ch == "\b":
        return XK_BackSpace
    cp = ord(ch)
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    return 0x01000000 | cp


def keysym_to_char(keysym: int) -> str:
    """Inverse of char_to_keysym for printable keysyms; "" for function keys etc."""
    if 0x20 <= keysym <= 0x7E or 0xA0 <= keysym <= 0xFF:
        return chr(keysym)
    if keysym & 0xFF000000 == 0x01000000:
        return chr(keysym & 0x00FFFFFF)
    if keysym in (XK_Return, 0xFF8D):
        return "\n"
    if keysym == XK_Tab:
        return "\t"
    return ""


def keysym_name(keysym: int) -> str:
    """A core-style name for a keysym (for UserInputEvent.key): "escape", "a", "é"."""
    if keysym in KEYSYM_NAMES:
        return KEYSYM_NAMES[keysym]
    ch = keysym_to_char(keysym)
    if ch:
        return ch.lower() if ch.isascii() else ch
    return f"0x{keysym:x}"


def combo_keysyms(combo: KeyCombo | str, *, cmd_as_ctrl: bool = False) -> tuple[list[int], int]:
    """("ctrl+shift+t") -> ([Control_L, Shift_L], keysym of "t")."""
    if isinstance(combo, str):
        combo = parse_combo(combo)
    mods = [k for m in combo.modifiers if (k := modifier_keysym(m, cmd_as_ctrl=cmd_as_ctrl))]
    key = combo.key
    keysym = NAMED_KEYSYMS.get(key) if len(key) > 1 else char_to_keysym(key)
    if keysym is None:  # pragma: no cover - parse_combo already validated the name
        raise ValueError(f"no keysym for {key!r}")
    return mods, keysym


# ------------------------------------------------------------------ press plans

# lookup(keysym) -> [(keycode, index)] as python-xlib's Display.keysym_to_keycodes returns.
# Index 0 is the plain level, 1 the shifted level; 2+ need Mode_switch/AltGr, which we
# avoid by remapping a spare keycode instead.
Lookup = Callable[[int], Iterable[tuple[int, int]]]


@dataclass(frozen=True)
class KeyStroke:
    keycode: int
    shift: bool = False  # hold Shift while pressing


def resolve(keysym: int, lookup: Lookup) -> KeyStroke | None:
    """Best keycode for a keysym in the current map, or None if it needs a spare keycode."""
    best: tuple[int, int] | None = None
    for keycode, index in lookup(keysym):
        if index in (0, 1) and (best is None or (index, keycode) < (best[1], best[0])):
            best = (keycode, index)
    if best is None:
        return None
    return KeyStroke(best[0], shift=best[1] == 1)


def plan_text(text: str, lookup: Lookup) -> tuple[list[int | KeyStroke], list[int]]:
    """Plan typing `text`. Returns (steps, missing): each step is a KeyStroke, or a bare
    keysym (int) that has no keycode in the current map and must be typed via a temporarily
    remapped spare keycode; `missing` lists those keysyms once each, in first-use order."""
    steps: list[int | KeyStroke] = []
    missing: list[int] = []
    cache: dict[int, KeyStroke | None] = {}
    for ch in text:
        ks = char_to_keysym(ch)
        if ks not in cache:
            cache[ks] = resolve(ks, lookup)
        stroke = cache[ks]
        if stroke is None:
            steps.append(ks)
            if ks not in missing:
                missing.append(ks)
        else:
            steps.append(stroke)
    return steps, missing


class SpareKeycodes:
    """Assigns unmapped keysyms to spare (empty) keycodes, LRU, so that a keysym typed
    recently keeps its keycode. Pure bookkeeping; the backend does the X calls."""

    def __init__(self, spare: list[int]) -> None:
        self.spare = list(spare)
        self.assigned: dict[int, int] = {}  # keysym -> keycode, oldest first

    def assign(self, keysyms: list[int]) -> tuple[dict[int, int], dict[int, int]]:
        """Map as many of `keysyms` as fit. Returns (mapping for those keysyms, newly
        assigned keycode -> keysym changes the backend must apply). Keysyms that did
        not fit are absent from the mapping; call again after typing the first batch."""
        result: dict[int, int] = {}
        changes: dict[int, int] = {}
        pinned = {ks for ks in keysyms if ks in self.assigned}
        for ks in keysyms:
            if ks in self.assigned:  # refresh LRU position
                result[ks] = self.assigned.pop(ks)
                self.assigned[ks] = result[ks]
                continue
            used = set(self.assigned.values())
            free = [kc for kc in self.spare if kc not in used]
            if free:
                kc = free[0]
            else:
                victim = next((k for k in self.assigned if k not in pinned and k not in result), None)
                if victim is None:
                    break  # every spare keycode is needed by this batch
                kc = self.assigned.pop(victim)
            self.assigned[ks] = kc
            result[ks] = kc
            changes[kc] = ks
        return result, changes
