"""Helpers for the countdown that replaces "wait for a yes" in live mode (see gate.py).

What the ring says it will do, whether the recipient on the card came from the user's own words,
and whether VoiceOver is on (then nobody sees a ring, and the explicit yes stays).

`voiceover_on()` reads NSWorkspace.isVoiceOverEnabled (macOS 10.13+) and, as a second source, the
`voiceOverOnOffKey` of com.apple.universalaccess. Tested here only with VoiceOver off: turning it
on makes sound."""

from __future__ import annotations

import re
import subprocess
import sys
from typing import Any

from .answer import plain
from .card import category

# Words of a card's "To" or "In" row that say nothing about who it goes to
_NOT_NAMES = {"new", "message", "messages", "mail", "email", "inbox", "draft", "chat", "chats", "com", "net", "org",
              "gmail", "outlook", "yahoo", "icloud", "example", "the", "and", "can", "see", "address", "who", "this",
              "goes", "read", "check", "window", "whatsapp", "slack", "telegram", "signal", "teams", "discord"}


def voiceover_on() -> bool:
    """True when VoiceOver is running. False when it cannot be told (not a Mac)."""
    if sys.platform != "darwin":
        return False
    try:
        from AppKit import NSWorkspace

        if bool(NSWorkspace.sharedWorkspace().isVoiceOverEnabled()):
            return True
    except Exception:  # noqa: BLE001, S110 - fall back to the preference
        pass
    try:
        out = subprocess.run(["/usr/bin/defaults", "read", "com.apple.universalaccess", "voiceOverOnOffKey"],
                             check=False, capture_output=True, text=True, timeout=2)
        return out.stdout.strip() == "1"
    except Exception:  # noqa: BLE001
        return False


def _row(card: dict[str, Any], label: str) -> str:
    return next((str(r[1]) for r in card.get("rows", []) if r and r[0] == label), "")


def what(card: dict[str, Any], reason: str, preview: str) -> str:
    """In full, what will be done: "Send to Maya <maya@example.com>, about Lunch"."""
    kind = category(reason)
    if kind == "send":
        to = _row(card, "To") or _row(card, "In")
        about = _row(card, "About")
        return f"Send to {to}" + (f", about {about}" if about else "") if to else (preview or "Send")
    if kind in ("purchase", "transfer", "confirm_payment"):
        return f"Pay {_row(card, 'Amount')}"
    if kind in ("delete", "trash", "erase", "discard", "uninstall") and card.get("title"):
        where = _row(card, "In")
        return str(card["title"]).rstrip("?") + (f": {where}" if where else "")
    return preview or str(card.get("title", "")).rstrip("?")


def _names(text: str) -> set[str]:
    words = re.split(r"[^\w]+|_|\d", plain(text.replace("@", " ").replace(".", " ")))
    return {w for w in words if len(w) >= 3 and w not in _NOT_NAMES}


def needs_a_yes(card: dict[str, Any], reason: str, said: str) -> str:
    """Why a countdown is not enough here ("" when it is): sending to somebody the user never
    named (the planner guessed), or to somebody that cannot be read, or an amount that cannot be
    read."""
    kind = category(reason)
    if kind in ("purchase", "transfer", "confirm_payment") and "can't read" in _row(card, "Amount"):
        return "the amount cannot be read"
    if kind != "send":
        return ""
    to = _row(card, "To") or _row(card, "In")
    if not to or "can't read" in to:
        return "who it goes to cannot be read"
    if _names(to).isdisjoint(_names(said)):
        return "the recipient was not named by the user"
    return ""
