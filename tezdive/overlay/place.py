"""Where the overlay's pieces go. Plain sums, top-left origin, points.

- `seat`, `dropped` and `beside`: the flower's place, the one they gave it, and the pointer's beside it.
- `over` and `room`: the place of all it says, just above it (below it near the top), and how tall that may be.
- `ring` and `label_place`: the countdown on the real button and the label beside it.
"""

from __future__ import annotations

from dataclasses import dataclass

Box = tuple[float, float, float, float]  # x, y, w, h

SEAT_GAP = 20.0  # between the flower and the edges
OVER_FLOWER = 14.0  # between the flower and what it says


def _touch(a: Box, b: Box, grow: float) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax - grow < bx + bw and bx < ax + aw + grow and ay - grow < by + bh and by < ay + ah + grow


def seat(size: float, visible: Box, screen: tuple[float, float]) -> tuple[float, float]:
    """Where TezDive's flower sits: at the bottom right, beside the Dock when that is along the
    bottom, so that it lies over nobody's window; else in the corner."""
    vx, vy, vw, vh = visible
    dock = screen[1] - (vy + vh)
    if dock >= size + 8.0:
        gap = (dock - size) / 2
        return vx + vw - max(gap, SEAT_GAP) - size, vy + vh + gap
    return vx + vw - SEAT_GAP - size, vy + vh - SEAT_GAP - size


def dropped(x: float, y: float, size: float, visible: Box, screen: tuple[float, float]) -> tuple[float, float]:
    """Where the flower stays when they move it to (x, y): whole on the screen, under the menu bar."""
    return min(max(x, 0.0), screen[0] - size), min(max(y, visible[1]), screen[1] - size)


def beside(flower: Box) -> tuple[float, float]:
    """The pointer's tip while it has nothing to do: left of the flower, or right of it at the screen's edge."""
    x, y, w, h = flower
    return (x - 34.0 if x >= 44.0 else x + w + 12.0), y + h / 2 - 10.0


def _sides(flower: Box, visible: Box) -> tuple[float, float]:
    """The end of the room above the flower, and the beginning of the room below it."""
    _x, y, _w, h = flower
    return min(y - OVER_FLOWER, visible[1] + visible[3] - 16.0), y + h + OVER_FLOWER


def room(flower: Box, visible: Box) -> float:
    """How tall something over the flower may be."""
    above, below = _sides(flower, visible)
    return max(above - visible[1], visible[1] + visible[3] - below) - 10.0


def over(w: float, h: float, flower: Box, visible: Box) -> Box:
    """Just above the flower, their right edges in line; below it when only there is room. Never past the
    sides of the screen."""
    vx, vy, vw, vh = visible
    above, below = _sides(flower, visible)
    x = max(min(flower[0] + flower[2], vx + vw - 8.0) - w, vx + 8.0)
    under = above - h < vy + 8.0 and vy + vh - below > above - vy
    return (x, below if under else above - h, w, h)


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
