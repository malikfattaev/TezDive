"""Where the overlay's pieces go. Plain sums, top-left origin, points.

- `homes` and `choose_home`: a free place for a card, off TezDive's own things, faces, the mouse
  and the bottom of a full-screen video; the home of the last card is kept for 30 s.
- `ring` and `label_place`: the countdown on the real button and the label beside it.
"""

from __future__ import annotations

from dataclasses import dataclass

Box = tuple[float, float, float, float]  # x, y, w, h

CLEAR = 24.0  # a card grown by this much on every side must touch nothing
SEAT_GAP = 20.0  # between the flower and the edges
OVER_FLOWER = 14.0  # between the flower and what it says
STICKY_S = 30.0  # the next card goes to the last card's home within this long


# ------------------------------------------------------------ cards
def _touch(a: Box, b: Box, grow: float) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax - grow < bx + bw and bx < ax + aw + grow and ay - grow < by + bh and by < ay + ah + grow


def _overlap(a: Box, b: Box, grow: float) -> float:
    ax, ay, aw, ah = a[0] - grow, a[1] - grow, a[2] + 2 * grow, a[3] + 2 * grow
    w = min(ax + aw, b[0] + b[2]) - max(ax, b[0])
    h = min(ay + ah, b[1] + b[3]) - max(ay, b[1])
    return max(0.0, w) * max(0.0, h)


def seat(size: float, visible: Box, screen: tuple[float, float]) -> tuple[float, float]:
    """Where TezDive's flower sits: at the bottom right, beside the Dock when that is along the
    bottom, so that it lies over nobody's window; else in the corner."""
    vx, vy, vw, vh = visible
    dock = screen[1] - (vy + vh)
    if dock >= size + 8.0:
        gap = (dock - size) / 2
        return vx + vw - max(gap, SEAT_GAP) - size, vy + vh + gap
    return vx + vw - SEAT_GAP - size, vy + vh - SEAT_GAP - size


def homes(w: float, h: float, visible: Box, flower: Box, *, window: Box | None = None,
          bars: list[float] | None = None) -> list[tuple[str, Box]]:
    """The homes in order: over the flower, sill, top, bottom left, top right, top left. `visible`:
    the screen without the menu bar and the Dock; `window` and `bars`: the front window and the
    bottom edges of its tab bars and toolbars (top uses them when the card lies across it)."""
    vx, vy, vw, vh = visible
    cx = vx + (vw - w) / 2
    bottom = vy + vh - 16.0 - h
    top = vy + 10.0
    if window is not None and bars and window[0] <= cx and cx + w <= window[0] + window[2]:
        near = [b for b in bars if window[1] <= b <= window[1] + 160.0]
        if near:
            top = max(top, max(near) + 10.0)
    return [("flower", over(w, h, flower, visible)), ("sill", (cx, bottom, w, h)), ("top", (cx, top, w, h)),
            ("bottom left", (vx + 16.0, bottom, w, h)),
            ("top right", (vx + vw - 16.0 - w, top, w, h)), ("top left", (vx + 16.0, top, w, h))]


def over(w: float, h: float, flower: Box, visible: Box) -> Box:
    """Just above the flower, their right edges in line."""
    x, y, fw, _fh = flower
    return (x + fw - w, min(y - OVER_FLOWER, visible[1] + visible[3] - 16.0) - h, w, h)


def blockers(*, things: list[Box], faces: list[Box] = (), mouse: tuple[float, float] | None = None,
             fullscreen: Box | None = None, focused: Box | None = None) -> list[Box]:
    """What a card must keep off: TezDive's target, outline, tags, drawings and canvas widgets
    (`things`); faces and the 60 above each, where name tags go; a 24 box at the mouse; the
    bottom 22% of a full-screen front window; the focused text field."""
    out = list(things)
    out += [(x, y - 60.0, w, h + 60.0) for x, y, w, h in faces]
    if mouse is not None:
        out.append((mouse[0] - 12.0, mouse[1] - 12.0, 24.0, 24.0))
    if fullscreen is not None:
        x, y, w, h = fullscreen
        out.append((x, y + h * 0.78, w, h * 0.22))
    if focused is not None:
        out.append(focused)
    return out


def choose_home(options: list[tuple[str, Box]], blocked_by: list[Box], *, last: str = "", last_at: float = -1e9,
                now: float = 0.0, avoid: tuple[float, float] | None = None) -> tuple[str, Box]:
    """The sticky home if it is free, else the first free one, else the least covered (ties to
    the earlier). `avoid`: a point no home may contain (a card with buttons never goes under the
    pointer)."""
    usable = [(n, b) for n, b in options
              if avoid is None or not (b[0] <= avoid[0] <= b[0] + b[2] and b[1] <= avoid[1] <= b[1] + b[3])] or options
    free = [(n, b) for n, b in usable if not any(_touch(b, k, CLEAR) for k in blocked_by)]
    if last and now - last_at < STICKY_S:
        for n, b in free:
            if n == last:
                return n, b
    if free:
        return free[0]
    return min(usable, key=lambda nb: sum(_overlap(nb[1], k, 0.0) for k in blocked_by))


# ------------------------------------------------------------ the countdown
@dataclass
class Ring:
    """round: a circle of diameter `d` round the button's centre; wide: a capsule 5 outside it."""

    shape: str
    box: Box  # the ring's own box (the circle's square, or the capsule)

    @property
    def radius(self) -> float:
        return min(self.box[2], self.box[3]) / 2


def ring(target: Box) -> Ring:
    x, y, w, h = target
    if w <= 2 * h:
        d = max(max(w, h) + 22.0, 52.0)
        return Ring("round", (x + w / 2 - d / 2, y + h / 2 - d / 2, d, d))
    return Ring("wide", (x - 5.0, y - 5.0, w + 10.0, h + 10.0))


def label_place(r: Ring, w: float, h: float, screen: Box, *, top_limit: float, focused: Box | None = None) -> Box:
    """The label: right edge on the ring's right edge, 12 above it; below when there is no room
    above or above would cover the focused text field. Kept on the screen."""
    sx, sy, sw, sh = screen
    rx, ry, rw, rh = r.box
    x = min(max(sx + 8.0, rx + rw - w), sx + sw - 8.0 - w)
    above = (x, ry - 12.0 - h, w, h)
    below = (x, ry + rh + 12.0, w, h)
    fits_above = above[1] >= top_limit
    fits_below = below[1] + h <= sy + sh - 8.0
    if fits_above and (focused is None or not _touch(above, focused, 0.0)):
        return above
    if fits_below and (focused is None or not _touch(below, focused, 0.0)):
        return below
    return above if fits_above else below
