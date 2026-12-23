"""What the strip says: each step as something being done, and trouble in plain words.
In English; russian.py turns it into what is shown."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from ..core.protocol import CHROME_PROFILE
from ..core.types import Action, ActionKind

_KEY_SYMBOLS = {
    "cmd": "⌘", "command": "⌘", "shift": "⇧", "alt": "⌥", "option": "⌥", "ctrl": "⌃",
    "control": "⌃", "enter": "↩", "return": "↩", "escape": "esc", "tab": "⇥", "space": "space",
    "backspace": "⌫", "delete": "⌦", "up": "↑", "down": "↓", "left": "←", "right": "→",
}
_CLICKING = {
    ActionKind.CLICK: "Clicking", ActionKind.DOUBLE_CLICK: "Double-clicking",
    ActionKind.RIGHT_CLICK: "Right-clicking", ActionKind.MOVE: "Pointing at", ActionKind.POINT: "Clicking",
    ActionKind.DRAG: "Dragging",
}
_SITES = {
    "mail.google.com": "Gmail", "maps.google.com": "Google Maps", "docs.google.com": "Google Docs",
    "calendar.google.com": "Google Calendar", "drive.google.com": "Google Drive", "youtube": "YouTube",
    "github": "GitHub", "linkedin": "LinkedIn", "chatgpt": "ChatGPT", "x": "X", "bbc": "BBC",
    "stackoverflow": "Stack Overflow", "imdb": "IMDb", "ebay": "eBay", "paypal": "PayPal",
}


def clip(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def site_name(url: str) -> str:
    """"https://www.youtube.com/watch?v=..." -> "YouTube"."""
    host = (urlsplit(url if "://" in url else f"https://{url}").hostname or url).removeprefix("www.")
    if host in _SITES:
        return _SITES[host]
    parts = host.split(".")
    name = parts[-3] if len(parts) > 2 and len(parts[-2]) <= 3 else parts[-2] if len(parts) > 1 else host
    return _SITES.get(name, name.capitalize())


def describe(action: Action, label: str = "") -> str:
    """What is being done, in the user's words rather than the planner's."""
    k = action.kind
    if k in _CLICKING:
        return f"{_CLICKING[k]} {clip(label, 40)}".strip() if label or k != ActionKind.MOVE else "Pointing"
    if k == ActionKind.TYPE:
        if "password" in label.lower():
            return "Typing in the password field"
        return f"Typing “{clip(action.text, 48)}”"
    if k == ActionKind.KEY:
        parts = [_KEY_SYMBOLS.get(p.strip().lower(), p.strip().upper() if len(p.strip()) == 1 else p.strip())
                 for p in action.text.split("+")]
        return "Pressing " + ("" if all(len(p) == 1 for p in parts) else " ").join(parts)
    if k == ActionKind.OPEN and action.text.startswith(CHROME_PROFILE):
        return f"Opening Chrome as {clip(action.text.removeprefix(CHROME_PROFILE), 40)}"
    if k == ActionKind.SCREENSHOT:
        # a bare `screenshot` is TezDive looking for itself: nothing to show on screen
        return "Saving a screenshot" if action.text.strip() else ""
    if k == ActionKind.OPEN:
        if "://" in action.text or re.fullmatch(r"[\w-]+(\.[\w-]+)+(/\S*)?", action.text):
            return f"Going to {clip(site_name(action.text), 48)}"
        return f"Opening {clip(action.text, 48)}"
    if k == ActionKind.QUIT:
        return f"Quitting {clip(action.text, 48)}" if action.text else "Quitting the app"
    if k == ActionKind.SCROLL:
        return f"Scrolling {action.direction or 'down'}"
    if k == ActionKind.VOLUME:
        return "Changing the volume"
    if k == ActionKind.PLAYBACK:
        return "Pausing" if action.text == "pause" else "Playing"
    if k == ActionKind.WAIT:
        return "Waiting for the page"
    if k == ActionKind.FIND:
        return f"Looking for “{clip(action.text, 40)}”"
    if k == ActionKind.SHOW:
        return clip(action.text, 160)
    if k == ActionKind.WINDOW:
        return "Minimising the window" if action.shape == "minimize" else "Moving the window"
    if k == ActionKind.REMEMBER:
        return "I'll remember that"
    if k == ActionKind.FACES:
        return "Looking for faces"
    return ""


_LISTED = re.compile(r"^\s*(?:[-•*]|\(?\d[.)])\s+(.+?)\s*$")
_ASKS_WHICH = re.compile(r"^[^?:]*\b(?:which|what|who|whom|where|when)\b[^?:]*[?:]", re.IGNORECASE)
_NOT_A_CHOICE = re.compile(r"^(?:say|tell|let|if|i|please|you|and|but|it|this|that|there|they|we)\b", re.IGNORECASE)


def choices_in(text: str) -> tuple[str, list[str]]:
    """"Which Sam? Sam Okafor, Sam Reyes or Samira." as the question and its two to four answers.
    Anything less plain than that stays one text."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    listed = [m.group(1) for ln in lines if (m := _LISTED.match(ln))]
    if 2 <= len(listed) <= 4 and not _LISTED.match(lines[0]):
        return " ".join(ln.strip() for ln in lines if not _LISTED.match(ln)), listed
    whole = " ".join(text.split())
    m = _ASKS_WHICH.match(whole)
    if m is None:
        return whole, []
    parts = [p.strip(" .?!") for p in re.split(r"\s*[,;]\s*(?:or\s+)?|\s+or\s+", whole[m.end():].strip())]
    if 2 <= len(parts) <= 4 and all(p and len(p) <= 60 and "?" not in p and not _NOT_A_CHOICE.match(p) for p in parts):
        return m.group(0).rstrip(":?").strip() + "?", parts
    return whole, []


def trouble_for(message: str, last_step: str = "") -> dict[str, Any]:
    """A task that failed, as {"title", "text", "buttons"}."""
    again = [{"label": "Try again", "do": "say", "value": "try again"}]
    low = message.lower()
    if "no planner configured" in low:
        return {"title": "No AI is connected.", "text": "Choose one in TezDive's settings."}
    if "planner kept failing" in low:
        return {"title": "The AI stopped answering.", "text": "It may be them, not you.", "buttons": again}
    if "limit reached" in low or "no runnable commands" in low or not message:
        after = f" after {last_step[0].lower()}{last_step[1:]}" if last_step else ""
        return {"title": f"I got stuck{after}.", "text": "Want me to try again?", "buttons": again}
    if re.match(r"^\w*(?:Error|Exception|Timeout)\b", message) or message.startswith("blocked:"):
        return {"title": "I couldn't finish that.", "text": "Tell me another way to do this, or try again.",
                "buttons": again}
    return {"title": "I couldn't finish that.", "text": message}
