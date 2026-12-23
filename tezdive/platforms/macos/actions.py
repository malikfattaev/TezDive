"""Pure helpers for perform(): target resolution, scroll deltas, drag paths, typing plans and
OPEN classification. No PyObjC."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from ...core.protocol import CHROME_PROFILE
from ...core.types import AXSnapshot, Point, Rect, Target, UIElement

# Element roles where an accessibility press beats a synthetic click (faster, works in background).
PRESSABLE_ROLES = frozenset({"button", "checkbox", "menuitem", "tab", "link"})

TYPE_MODES = ("keys", "set_value")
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


def scroll_steps(total: int, step: int = 50, most: int = 100) -> list[int]:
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
    kind: str  # "url" | "file" | "app" | "profile" (a Chrome profile, by name)
    value: str


_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_HOST_PORT = re.compile(r"^[a-zA-Z0-9.-]+:\d+(/\S*)?$")
_DOMAIN = re.compile(r"^(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}(:\d+)?(/\S*)?$", re.IGNORECASE)


def classify_open(text: str) -> OpenTarget:
    """'Safari' -> app; 'https://x.com' / 'mailto:a@b' / 'example.com/x' -> url; '/tmp/a.txt' or
    '~/a.txt' -> file; 'chrome-profile:Work' -> profile. App names with a dot ('Foo.app') stay apps."""
    t = text.strip()
    if not t:
        raise ValueError("open needs an app name or URL")
    if t.startswith(CHROME_PROFILE):
        return OpenTarget("profile", t.removeprefix(CHROME_PROFILE).strip())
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


# ---- Chrome profiles: names from Chrome's own "Local State" file

CHROME_LOCAL_STATE = "~/Library/Application Support/Google/Chrome/Local State"
_MAIN = {"main", "default", "my", "mine", "personal", "primary", "first", "usual", "normal", "own", "my own"}


def chrome_profiles(path: str = CHROME_LOCAL_STATE) -> list[tuple[str, str]]:
    """(directory, name) of each Chrome profile, in Chrome's own order. [] when there is no Chrome."""
    import json
    import os

    try:
        with open(os.path.expanduser(path), encoding="utf-8") as fh:
            info = json.load(fh).get("profile", {})
    except (OSError, ValueError, AttributeError):
        return []
    cache = info.get("info_cache") or {}
    order = [d for d in info.get("profiles_order") or [] if d in cache] + sorted(
        d for d in cache if d not in (info.get("profiles_order") or []))
    return [(d, str(cache[d].get("name") or cache[d].get("gaia_name") or d)) for d in order]


def pick_profile(wanted: str, profiles: list[tuple[str, str]]) -> str | None:
    """The directory of the profile `wanted` names, when exactly one fits: its name, its first word,
    or "main" (and the like) for the Default one. None when none or several fit."""
    import difflib

    w = " ".join(re.sub(r"[^\w\s]", " ", wanted.lower()).split())
    w = re.sub(r"^(?:my|the)\s+(?=\S)", "", w).removesuffix(" profile").strip()
    if not profiles or not w:
        return None
    named = [d for d, n in profiles if n.lower() == w or d.lower() == w]
    if len(named) == 1:
        return named[0]
    words = [d for d, n in profiles if w in n.lower().split() or n.lower().startswith(w + " ")]
    if len(words) == 1:
        return words[0]
    if w in _MAIN:
        return next((d for d, _ in profiles if d == "Default"), profiles[0][0])
    score = sorted(((difflib.SequenceMatcher(None, w, n.lower()).ratio(), d) for d, n in profiles), reverse=True)
    if score[0][0] >= 0.75 and (len(score) == 1 or score[0][0] - score[1][0] >= 0.15):
        return score[0][1]
    return None
