"""Key-combo parsing shared by every backend: "cmd+shift+t" -> KeyCombo(("cmd","shift"), "t").

Backends map the normalised names below to their own key codes.
"""

from __future__ import annotations

from dataclasses import dataclass

MODIFIERS = ("cmd", "ctrl", "alt", "shift", "fn")
_MOD_ALIASES = {
    "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "⌘": "cmd",
    "control": "ctrl", "ctl": "ctrl", "^": "ctrl",
    "option": "alt", "opt": "alt", "⌥": "alt",
    "⇧": "shift",
}
# Named keys every backend must support. Single characters (a-z, 0-9, punctuation) are also valid.
NAMED_KEYS = {
    "enter", "tab", "space", "backspace", "delete", "escape", "up", "down", "left", "right",
    "home", "end", "pageup", "pagedown",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
}
_KEY_ALIASES = {
    "return": "enter", "esc": "escape", "del": "delete", "forwarddelete": "delete",
    "bksp": "backspace", "arrowup": "up", "arrowdown": "down", "arrowleft": "left",
    "arrowright": "right", "pgup": "pageup", "pgdn": "pagedown", "spacebar": "space",
    "plus": "+", "minus": "-",
}


@dataclass(frozen=True)
class KeyCombo:
    modifiers: tuple[str, ...]  # subset of MODIFIERS, in MODIFIERS order
    key: str  # a NAMED_KEYS entry or a single character


def parse_combo(text: str) -> KeyCombo:
    raw = text.strip().lower()
    if not raw:
        raise ValueError("empty key combo")
    # allow a literal "+" as the key: "cmd++" or "cmd+plus"
    parts = raw.split("+")
    if raw.endswith("++"):
        parts = raw[:-2].split("+") + ["+"]
    parts = [p for p in parts if p != ""] or ["+"]
    *mods, key = parts
    norm_mods = []
    for m in mods:
        m = _MOD_ALIASES.get(m, m)
        if m not in MODIFIERS:
            raise ValueError(f"unknown modifier {m!r} in {text!r}")
        norm_mods.append(m)
    key = _MOD_ALIASES.get(key, key)
    key = _KEY_ALIASES.get(key, key)
    if key not in NAMED_KEYS and len(key) != 1:
        raise ValueError(f"unknown key {key!r} in {text!r}")
    ordered = tuple(m for m in MODIFIERS if m in norm_mods)
    return KeyCombo(ordered, key)
