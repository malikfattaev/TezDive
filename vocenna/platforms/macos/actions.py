"""Pure helpers for perform(): target resolution, scroll deltas, drag paths, typing plans and
OPEN classification. No PyObjC."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

from ...core.types import AXSnapshot, Point, Rect, Target, UIElement

# Element roles where an accessibility press beats a synthetic click (faster, works in background).
PRESSABLE_ROLES = frozenset({"button", "checkbox", "menuitem", "tab", "link"})

TYPE_MODES = ("keys", "set_value")
LETTER_MS, WRITING_MS = 15.0, 1500.0  # typing that is watched: between two letters, and in all at most
MAX_UNICODE_CHUNK = 20  # UTF-16 units per key event; longer strings get truncated by some apps


class TargetError(ValueError):
    pass


def element_for(target: Target | None, snapshot: AXSnapshot | None) -> UIElement | None:
    if target is None or not target.element:
        return None
    if snapshot is None:
        raise TargetError(f"#{target.element} needs a snapshot to resolve")
    el = snapshot.elements.get(target.element)
    if el is None:
        raise TargetError(f"no element #{target.element} in the last tree")
    return el


def resolve_point(target: Target | None, snapshot: AXSnapshot | None) -> Point:
    """Screen point for a target: a point as-is, an element's bounds centre."""
    if target is None:
        raise TargetError("action needs a target")
    if target.point is not None:
        return target.point
    if target.element:
        el = element_for(target, snapshot)
        assert el is not None
        bounds = snapshot.visible(el) if snapshot is not None else el.bounds
        if bounds is None:
            raise TargetError(f"#{el.id} has no bounds")
        return bounds.center
    raise TargetError("description targets are resolved by the pointer model, not the platform")


def scroll_area(target: Target | None, snapshot: AXSnapshot | None, pointer: Point,
                screen: tuple[int, int]) -> tuple[Point, Rect]:
    """Where to turn the wheel, and what is seen there. With no target: under the pointer when it is
    over the front window, else in the middle of that window."""
    whole = Rect(0, 0, *screen)
    frame = snapshot.frame if snapshot is not None else None
    area = (frame.overlap(whole) if frame else None) or whole
    if target is None:
        return (pointer if area.contains(pointer) else area.center), area
    if snapshot is None or not target.element:
        return resolve_point(target, snapshot), area
    el, point = element_for(target, snapshot), None
    while el is not None:  # a row or a button does not scroll: what it lies in does
        seen = el.bounds.overlap(area) if el.bounds is not None else None
        point = point or (seen.center if seen else None)
        if seen is not None and seen.h >= area.h / 4:
            return point or seen.center, seen
        el = snapshot.elements.get(el.parent or "")
    return point or area.center, area


def scroll_deltas(direction: str, amount: int, area: Rect) -> tuple[int, int]:
    """(wheel1, wheel2) in points for CGEventCreateScrollWheelEvent.

    wheel1 is vertical (positive = scroll up / content moves down), wheel2 horizontal
    (positive = scroll left). `amount` is in tenths of `area`; non-positive amounts become 1.
    """
    size = area.h if direction.lower() in ("up", "down") else area.w
    n = round(max(1, int(amount or 0)) * size / 10)
    d = direction.lower()
    if d == "up":
        return n, 0
    if d == "down":
        return -n, 0
    if d == "left":
        return 0, n
    if d == "right":
        return 0, -n
    raise ValueError(f"bad scroll direction {direction!r}")


def scroll_steps(total: int, step: int = 50, most: int = 200) -> list[int]:
    """`total` in small pieces, like a finger on the trackpad: a program may count one event as one
    notch of the wheel however much it asks for (Telegram moved by 66 points for 3 and for 15)."""
    n = min(most, max(1, math.ceil(abs(total) / step)))
    return [round(total * (i + 1) / n) - round(total * i / n) for i in range(n)]


def drag_path(a: Point, b: Point, steps: int) -> list[Point]:
    """Intermediate drag points from a (exclusive) to b (inclusive), evenly spaced."""
    steps = max(1, steps)
    return [Point(a.x + (b.x - a.x) * i / steps, a.y + (b.y - a.y) * i / steps)
            for i in range(1, steps + 1)]


def drag_steps(a: Point, b: Point, px_per_step: float = 24.0, lo: int = 4, hi: int = 40) -> int:
    dist = ((b.x - a.x) ** 2 + (b.y - a.y) ** 2) ** 0.5
    return max(lo, min(hi, round(dist / px_per_step)))


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def chunk_utf16(text: str, max_units: int = MAX_UNICODE_CHUNK) -> list[str]:
    """Split text into chunks of at most max_units UTF-16 code units, never splitting a
    surrogate pair."""
    chunks: list[str] = []
    cur: list[str] = []
    units = 0
    for ch in text:
        u = 2 if ord(ch) > 0xFFFF else 1
        if cur and units + u > max_units:
            chunks.append("".join(cur))
            cur, units = [], 0
        cur.append(ch)
        units += u
    if cur:
        chunks.append("".join(cur))
    return chunks


def letters(text: str) -> list[str]:
    """The text in what is seen as one letter each: an accent, or an emoji made of several, is not split."""
    out: list[str] = []
    for ch in text:
        joins = unicodedata.category(ch) in ("Mn", "Mc", "Me", "Cf") or "\U0001F3FB" <= ch <= "\U0001F3FF"
        flag = "\U0001F1E6" <= ch <= "\U0001F1FF"
        if out and (joins or out[-1][-1] == "\u200d" or flag and len(out[-1]) == 1 and "\U0001F1E6" <= out[-1] <= "\U0001F1FF"):
            out[-1] += ch
        else:
            out.append(ch)
    return out


def plan_writing(text: str, whole: int = 0) -> tuple[list[tuple[str, str]], float]:
    """(as plan_typing, ms between two pieces) for text whose typing is watched: letter by letter, or
    several at a time when it is long. `whole`: how long all of it is, when this is one line of it."""
    whole = max(whole, len(text), 1)
    n = min(math.ceil(whole * LETTER_MS / WRITING_MS), MAX_UNICODE_CHUNK)
    out: list[tuple[str, str]] = []
    for kind, val in plan_typing(text, max_units=len(text) * 2 or 1):
        if kind == "key":
            out.append((kind, val))
            continue
        ls = letters(val)
        for i in range(0, len(ls), n):
            out.extend(("text", c) for c in chunk_utf16("".join(ls[i:i + n])))
    return out, min(LETTER_MS, WRITING_MS * n / whole)


_SPECIAL_TYPED_KEYS = {"\n": "enter", "\r": "enter", "\t": "tab"}


def plan_typing(text: str, max_units: int = MAX_UNICODE_CHUNK) -> list[tuple[str, str]]:
    """[("text", chunk) | ("key", name)]: newlines and tabs become real key presses (so they
    submit / move focus like a human's would), everything else Unicode chunks."""
    out: list[tuple[str, str]] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            out.extend(("text", c) for c in chunk_utf16("".join(buf), max_units))
            buf.clear()

    i = 0
    while i < len(text):
        ch = text[i]
        if ch in _SPECIAL_TYPED_KEYS:
            flush()
            out.append(("key", _SPECIAL_TYPED_KEYS[ch]))
            if ch == "\r" and i + 1 < len(text) and text[i + 1] == "\n":
                i += 1
        else:
            buf.append(ch)
        i += 1
    flush()
    return out


def can_set_value(el: UIElement, text: str) -> bool:
    """True if TYPE may set AXValue directly: a plain (non-secure) text field and text with no
    keys that need real presses."""
    return el.role == "textfield" and not any(c in text for c in _SPECIAL_TYPED_KEYS)


@dataclass(frozen=True)
class OpenTarget:
    kind: str  # "url" | "file" | "app"
    value: str


_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_HOST_PORT = re.compile(r"^[a-zA-Z0-9.-]+:\d+(/\S*)?$")
_DOMAIN = re.compile(r"^(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}(:\d+)?(/\S*)?$", re.IGNORECASE)


def classify_open(text: str) -> OpenTarget:
    """'Safari' -> app; 'https://x.com' / 'mailto:a@b' / 'example.com/x' -> url; '/tmp/a.txt' or
    '~/a.txt' -> file. App names with a dot ('Foo.app') stay apps."""
    t = text.strip()
    if not t:
        raise ValueError("open needs an app name or URL")
    if t.startswith(("/", "~/")):
        return OpenTarget("file", t)
    if t.lower().endswith(".app"):
        return OpenTarget("app", t[:-4])
    if _HOST_PORT.match(t):  # "localhost:3000" is a host, not a "localhost:" scheme
        return OpenTarget("url", "http://" + t)
    if _SCHEME.match(t) and not re.match(r"^[a-zA-Z]:\\", t):
        return OpenTarget("url", t)
    if " " not in t and _DOMAIN.match(t):
        return OpenTarget("url", "https://" + t)
    return OpenTarget("app", t)


def app_name_matches(wanted: str, actual: str, *, fuzzy: bool = False) -> bool:
    """Exact (case-insensitive) app-name match; with fuzzy, 'chrome' also matches
    'Google Chrome' (whole-word containment, at least 3 characters)."""
    w = wanted.strip().lower().removesuffix(".app")
    a = (actual or "").strip().lower()
    if not a or not w:
        return False
    if w == a:
        return True
    return fuzzy and len(w) >= 3 and re.search(rf"(^|\s){re.escape(w)}(\s|$)", a) is not None
