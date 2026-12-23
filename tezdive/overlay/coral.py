"""TezDive's look, third version: direction A in Coral (docs/design/overlay-v3.md section 0, which
wins over everything else there; behaviour from overlay-v2.md). Pure Python: the colours, sizes
and words the Mac drawing code uses, worked out from the overlay messages, so they can be tested
without a Mac. Colours are (r, g, b, a) with every part from 0 to 1."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


def _hex(code: str, a: float = 1.0) -> tuple[float, float, float, float]:
    code = code.lstrip("#")
    return (int(code[0:2], 16) / 255, int(code[2:4], 16) / 255, int(code[4:6], 16) / 255, a)


def _rgba(r: int, g: int, b: int, a: float) -> tuple[float, float, float, float]:
    return (r / 255, g / 255, b / 255, a)


# ------------------------------------------------------------ 0.1 colour
LIGHT: dict[str, tuple[float, float, float, float]] = {
    "coral": _hex("E8603C"),
    "coralText": _hex("B8401F"),  # coral used as text (5.5:1 on white)
    "onCoral": _hex("1D1D1F"),  # text on a coral fill: never white
    "glass": _rgba(252, 250, 249, 0.80),
    "solidGlass": _hex("FAF8F7"),  # Reduce Transparency
    "edgeIn": _rgba(255, 255, 255, 0.80),
    "edgeOut": _rgba(0, 0, 0, 0.07),
    "shadow": _rgba(0, 0, 0, 0.13),
    "orb": _rgba(255, 255, 255, 0.86),
    "orbEdge": _rgba(255, 255, 255, 0.70),
    "text": _hex("1D1D1F"),
    "text2": _rgba(60, 60, 67, 0.66),
    "buttonOther": _rgba(0, 0, 0, 0.06),
    "buttonOtherText": _hex("1D1D1F"),
    "stop": _hex("1D1D1F"),
    "stopSquare": _hex("FFFFFF"),
    "halo": _rgba(255, 255, 255, 0.95),
    "track": _rgba(0, 0, 0, 0.16),
    "hairline": _rgba(0, 0, 0, 0.08),
    "badge": _rgba(0, 0, 0, 0.06),
}
DARK: dict[str, tuple[float, float, float, float]] = {
    **LIGHT,
    "coral": _hex("FF7A5A"),
    "coralText": _hex("FF7A5A"),
    "onCoral": _hex("2A0C04"),
    "glass": _rgba(44, 41, 40, 0.78),
    "solidGlass": _hex("2C2928"),
    "edgeIn": _rgba(255, 255, 255, 0.14),
    "edgeOut": _rgba(0, 0, 0, 0.0),
    "shadow": _rgba(0, 0, 0, 0.38),
    "orb": _rgba(58, 58, 60, 0.86),
    "orbEdge": _rgba(255, 255, 255, 0.70),
    "text": _hex("F5F5F7"),
    "text2": _rgba(235, 235, 245, 0.62),
    "buttonOther": _rgba(255, 255, 255, 0.12),
    "buttonOtherText": _hex("F5F5F7"),
    "stop": _hex("F5F5F7"),
    "stopSquare": _hex("1D1D1F"),
    "hairline": _rgba(255, 255, 255, 0.10),
    "badge": _rgba(255, 255, 255, 0.12),
}


def colours(dark: bool, *, solid: bool = False, contrast: bool = False) -> dict[str, tuple[float, float, float, float]]:
    """The palette for the Mac's settings: Reduce Transparency makes the glass solid; Increase
    Contrast strengthens the edges and the second text."""
    c = dict(DARK if dark else LIGHT)
    if solid:
        c["glass"] = c["solidGlass"]
    if contrast:
        c["edgeOut"] = (1.0, 1.0, 1.0, 0.40) if dark else (0.0, 0.0, 0.0, 0.30)
        c["text2"] = (*c["text2"][:3], 0.80)
    return c


# ------------------------------------------------------------ sizes (points)
POINTER = [(5, 3.2), (5, 19.2), (9.3, 15.2), (12.2, 21.4), (15, 20.1), (12.2, 14.1), (18.2, 14.1)]
TIP = (5.0, 3.2)  # the tip of the pointer on its 24 grid
REAR_SHIFT = (-3.2, -2.6)  # your pointer, outlined behind TezDive's
REAR_FROM = 18.0  # the rear outline is drawn only for pointers this tall or taller
SCREEN_POINTER = 28.0  # TezDive's pointer on the screen (its box, as the boards draw it)

CAPSULE_H, CAPSULE_ORB, CAPSULE_STOP = 29.0, 23.0, 18.0
NO_NOTCH_H, NO_NOTCH_ORB = 22.0, 18.0
FLOAT_ORB, FLOAT_H, FLOAT_STOP = 34.0, 30.0, 20.0
DROP_H = 30.0
FROM_CAMERA = 8.0  # the capsules keep this far from the camera housing
CARD_RADIUS, HEADER_ORB = 18.0, 18.0
WIDTHS = {"answer": 420.0, "question": 400.0, "yes": 380.0, "trouble": 380.0,
          "send": 340.0, "pay": 360.0, "delete": 380.0, "post": 340.0, "act": 340.0, "history": 440.0}
MOST_IN_CAPSULE = 40  # characters of a question or trouble in the capsule
ANSWER_IN_CAPSULE = 48  # an answer this short goes in the capsule, if it fits the room
ANSWER_LINES = 4
HISTORY_REST_S = 0.35  # the pointer rests this long on the capsule: the history opens


# ------------------------------------------------------------ the capsule
@dataclass
class Capsule:
    """What the menu-bar capsule shows. `words`: your words as (word, role) with role text, text2
    (not picked up yet) or coral (being acted on); `glyph`: the orb's pointer pose ("" no orb)."""

    words: list[tuple[str, str]] = field(default_factory=list)
    caret: bool = False
    glyph: str = ""
    text: str = ""
    hint: str = ""
    stop: bool = False
    breathe: bool = False

    @property
    def empty(self) -> bool:
        return not (self.words or self.glyph or self.text)


def clip(text: str, most: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= most else text[: most - 1].rstrip(" ,.;:") + "…"


def first_words(text: str, most: int = 28) -> str:
    """The start of a long answer for the capsule, cut at a word."""
    text = " ".join(text.split())
    if len(text) <= most:
        return text
    cut = text[:most].rsplit(" ", 1)[0] or text[:most]
    return cut.rstrip(" ,.;:") + "…"


def word_roles(text: str, marks: list[list[Any]]) -> list[tuple[str, str]]:
    """Each word with how it is drawn: being acted on (coral), done or plain (text), and the
    words after the last picked-up part while something is picked up (text2)."""
    out, at = [], 0
    spans = [(int(a), int(b), str(s)) for a, b, s, *_ in marks or []]
    last = max((b for _a, b, _s in spans), default=-1)
    for word in text.split():
        start = text.index(word, at)
        end = at = start + len(word)
        role = "text2" if spans and start >= last else "text"
        for a, b, s in spans:
            if a <= start < b or a < end <= b:
                role = "coral" if s == "now" else "text"
        out.append((word, role))
    return out


@dataclass
class Act:
    """How a risky action is said, from the first word of what it does."""

    doing: str  # Sending
    done: str  # Sent
    not_done: str  # Didn't send
    still: str  # It's still in the message.
    button: str  # Send Now
    kind: str  # send | pay | delete | post | act (picks the card's width)


_ACTS = {
    "send": Act("Sending", "Sent", "Didn't send", "It's still in the message.", "Send Now", "send"),
    "reply": Act("Sending", "Sent", "Didn't send", "It's still in the message.", "Send Now", "send"),
    "pay": Act("Paying", "Paid", "Didn't pay", "Nothing was paid.", "Pay Now", "pay"),
    "buy": Act("Buying", "Bought", "Didn't buy", "Nothing was paid.", "Buy Now", "pay"),
    "order": Act("Ordering", "Ordered", "Didn't order", "Nothing was paid.", "Pay Now", "pay"),
    "delete": Act("Deleting", "Deleted", "Didn't delete", "Nothing was deleted.", "Delete Now", "delete"),
    "remove": Act("Removing", "Removed", "Didn't remove", "Nothing was removed.", "Remove Now", "delete"),
    "post": Act("Posting", "Posted", "Didn't post", "It's still in the draft.", "Post Now", "post"),
    "publish": Act("Publishing", "Published", "Didn't publish", "Nothing was published.", "Publish Now", "post"),
}
_GENERIC = Act("Going ahead", "Done", "Stopped", "Nothing was done.", "Go Now", "act")


def act_of(what: str) -> Act:
    first = (what.split() or [""])[0].lower().strip(".,:")
    return _ACTS.get(first, _GENERIC)


def doing_text(what: str) -> tuple[str, str]:
    """The label's title and second line: "Send to maya@x.com" -> ("Sending to maya@x.com", "").
    A second line of `what` (after a newline) is the detail. Nothing is ever cut."""
    head, _, detail = what.strip().partition("\n")
    act = act_of(head)
    words = head.split(" ", 1)
    title = f"{act.doing} {words[1]}" if act is not _GENERIC and len(words) > 1 else head
    return title, " ".join(detail.split())


def seconds(left: float) -> int:
    return max(0, math.ceil(left - 1e-6))


def capsule(msg: dict[str, Any], *, answer_fits: bool = True) -> Capsule:
    """The capsule for one overlay message (bridge.py). `answer_fits`: a short answer's measured
    width fits the room beside the camera now."""
    state = msg.get("state") or "none"
    text = str(msg.get("text") or "")
    if state == "none":
        return Capsule()
    if state == "listening":
        return Capsule(glyph="normal", breathe=True)
    if state == "hello":
        return Capsule(glyph="normal", text="Getting ready" if text.startswith("Getting ready") else "I'm listening")
    if state == "words":
        step = str(msg.get("step") or "")
        return Capsule(words=word_roles(text, msg.get("marks") or []), caret=bool(msg.get("speaking")),
                       glyph="normal", text=step, stop=bool(step))
    if state == "step":
        return Capsule(glyph="normal", text=text, stop=True)
    if state == "answer":
        short = len(text) <= ANSWER_IN_CAPSULE and answer_fits
        return Capsule(glyph="normal" if not short else "", text=" ".join(text.split()) if short else first_words(text),
                       stop=not short)
    if state == "question":
        return Capsule(glyph="normal", text=clip(text, MOST_IN_CAPSULE), stop=True)
    if state == "yes":
        return Capsule(glyph="normal", text="Waiting for your yes")
    if state == "took_over":
        return Capsule(glyph="hollow", text="You've got it", hint="· say carry on")
    if state == "trouble":
        return Capsule(glyph="fallen", text=clip(str(msg.get("title") or text), MOST_IN_CAPSULE))
    if state == "stopped":
        return Capsule(glyph="normal", text=clip(text, MOST_IN_CAPSULE) if text.startswith("Not ") else "Stopped")
    if state == "off":
        return Capsule(glyph="hollow", text="Off", hint="· ⌃⌥Space")
    if state == "countdown":
        act, phase = act_of(str(msg.get("what") or "")), msg.get("phase")
        if phase == "paused":
            return Capsule(glyph="normal", text="Paused", hint="· say go or cancel")
        if phase == "done":
            return Capsule(glyph="normal", text=act.done)
        if phase == "cancelled":
            return Capsule(glyph="normal", text=act.not_done)
        return Capsule(glyph="normal", text=f"{act.doing} in {seconds(float(msg.get('left') or 0))}",
                       hint="· say cancel", stop=True)
    return Capsule(glyph="normal", text=clip(text, MOST_IN_CAPSULE))


# ------------------------------------------------------------ cards
@dataclass
class Card:
    """One card. `kind` picks its width; `buttons` are dicts {label, do, value, main}; a card
    without buttons goes see-through under the mouse and closes on Esc (`light`)."""

    kind: str
    title: str = ""
    body: str = ""  # 15/21, at most ANSWER_LINES lines, the last ending "… more"
    detail: str = ""  # 13/18 text2, in full, wrapping, never cut
    hint: str = ""  # 12.5 text2
    rows: list[tuple[str, str]] = field(default_factory=list)  # choices: (name, second line)
    facts: list[tuple[str, str]] = field(default_factory=list)  # the yes card: (label, value) in full
    buttons: list[dict[str, Any]] = field(default_factory=list)
    number: str = ""  # the seconds left, at the right of the title
    glyph: str = "normal"  # the header orb's pose
    padding: tuple[float, float, float] = (16.0, 18.0, 16.0)  # top, sides, bottom
    hold: float = 0.0  # seconds it stays by itself (0: until it is answered or replaced)
    ring: str = ""  # countdown: counting | paused | done | cancelled

    @property
    def width(self) -> float:
        return WIDTHS.get(self.kind, 400.0)

    @property
    def light(self) -> bool:
        return not self.buttons


def _say_choices(n: int) -> str:
    names = ["one", "two", "three", "four"]
    if 2 <= n <= 4:
        return "Say " + " or ".join(f"“{w}”" for w in names[:n]) + ", or click one."
    return "Say it, or click one."


def card(msg: dict[str, Any], *, answer_fits: bool = True) -> Card | None:
    """The card for one overlay message, or None (the capsule says it all)."""
    state = msg.get("state") or "none"
    text = " ".join(str(msg.get("text") or "").split())
    ref = str(msg.get("ref") or "")
    typed = bool(msg.get("typed"))
    if state == "answer":
        if len(text) <= ANSWER_IN_CAPSULE and answer_fits:
            return None
        return Card("answer", body=text, hold=float(msg.get("hold") or 0.0))
    if state == "question":
        choices = [] if typed else list(msg.get("choices") or [])
        rows = []
        for choice in choices:
            name, _, more = str(choice).partition(", ")
            rows.append((name, more))
        return Card("question", title=text, rows=rows, hint=_say_choices(len(rows)) if rows else "",
                    buttons=[{"label": c, "do": "choose", "value": c, "ref": ref, "row": True} for c in choices])
    if state == "yes":
        buttons = [] if typed else [
            {"label": str(msg.get("no") or "Don't"), "do": "no", "ref": ref},
            {"label": str(msg.get("yes") or "Go ahead"), "do": "yes", "ref": ref, "main": True}]
        return Card("yes", title=str(msg.get("title") or ""), facts=[(str(a), str(b)) for a, b in msg.get("rows") or []],
                    hint="Answer yes or no where you asked." if typed else "Say yes or no", buttons=buttons)
    if state == "trouble":
        buttons = [] if typed else [dict(b, ref=ref) for b in list(msg.get("buttons") or [])[:2]]
        if buttons:
            buttons[-1]["main"] = True
        return Card("trouble", title=str(msg.get("title") or ""), detail=text, buttons=buttons, glyph="fallen",
                    hold=float(msg.get("hold") or 0.0))
    if state == "countdown":
        return countdown_card(msg)
    return None


def countdown_card(msg: dict[str, Any]) -> Card:
    """The label beside the ring (0.5): the whole of what will happen, never cut."""
    what, phase, ref = str(msg.get("what") or ""), msg.get("phase"), str(msg.get("ref") or "")
    act = act_of(what)
    title, detail = doing_text(what)
    pad = (12.0, 16.0, 14.0)
    if phase == "paused":
        heard = " ".join(str(msg.get("heard") or "").split())
        return Card(act.kind, title="Paused. Go ahead?", detail=" · ".join(t for t in (title, detail) if t),
                    hint=f"Heard “{heard}”" if heard else "Say “go” or “cancel”", padding=pad, ring="paused",
                    buttons=[{"label": "Resume", "do": "resume", "ref": ref, "quiet": True},
                             {"label": "Cancel", "do": "cancel", "ref": ref},
                             {"label": act.button, "do": "go_now", "ref": ref, "main": True}])
    if phase == "done":
        return Card(act.kind, title=act.done, detail=title.split(" ", 1)[1] if act is not _GENERIC and " " in title else "",
                    padding=pad, hold=1.5, ring="done")
    if phase == "cancelled":
        return Card(act.kind, title=f"{act.not_done}. {act.still}", padding=pad, hold=3.0, ring="cancelled")
    return Card(act.kind, title=title, detail=detail, hint="Say “cancel” to stop", padding=pad, ring="counting",
                number=str(seconds(float(msg.get("left") or 0))),
                buttons=[{"label": "Cancel", "do": "cancel", "ref": ref},
                         {"label": act.button, "do": "go_now", "ref": ref, "main": True}])


def announcement(msg: dict[str, Any]) -> str:
    """What VoiceOver says when something new appears ("" for nothing)."""
    state = msg.get("state")
    if state == "countdown" and msg.get("phase") == "counting":
        title, _ = doing_text(str(msg.get("what") or ""))
        return f"{title} in {seconds(float(msg.get('total') or 10))} seconds. Say go or cancel."
    if state in ("words", "step", "hello", "listening", "none", "countdown"):
        return ""
    rows = " ".join(f"{a}: {b}." for a, b in msg.get("rows") or [])
    return " ".join(t for t in (msg.get("title"), msg.get("text"), rows) if t) or "You've got it."
