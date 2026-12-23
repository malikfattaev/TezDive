"""Drawing pieces of the overlay: text, TezDive's two
pointers, the orb, glass, buttons. Layers only; where they go is in window.py and place.py.

`Sheet` lays things out with y running down from the top (as the boards do) and turns that into
layer frames once the height is known. macOS only; never imported by tests in-process."""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any

import AppKit
import objc
import Quartz

from ..style import POINTER, REAR_FROM, REAR_SHIFT, SOFT_CORNER, SOFT_POINTER

MARKER_FIELD, MARKER = 42, 0x54414E44  # kCGEventSourceUserData of the events TezDive itself makes
DEAD_S = 0.4  # buttons do nothing for this long: a click meant for the app beneath

Colour = tuple[float, float, float, float]


def col(c: Colour | tuple[float, float, float], a: float | None = None) -> Any:
    r, g, b = c[:3]
    alpha = a if a is not None else (c[3] if len(c) > 3 else 1.0)
    return Quartz.CGColorCreateSRGB(r, g, b, alpha)


# ------------------------------------------------------------ text
_WEIGHTS = {400: 0.0, 500: 0.23, 600: 0.3, 700: 0.4}


@lru_cache(maxsize=64)
def font(size: float, weight: int, rounded: bool = False) -> Any:
    """SF Pro (the system font); `rounded`: SF Pro Rounded with tabular numbers, for counts."""
    if not rounded:
        return AppKit.NSFont.systemFontOfSize_weight_(size, _WEIGHTS[weight])
    base = AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(size, _WEIGHTS[weight])
    design = getattr(AppKit, "NSFontDescriptorSystemDesignRounded", "NSCTFontUIFontDesignRounded")
    desc = base.fontDescriptor().fontDescriptorWithDesign_(design)
    return AppKit.NSFont.fontWithDescriptor_size_(desc, size) if desc is not None else base


def styled(text: str, size: float, weight: int, colour: Colour, rounded: bool = False) -> Any:
    return AppKit.NSAttributedString.alloc().initWithString_attributes_(text, {
        AppKit.NSFontAttributeName: font(size, weight, rounded),
        AppKit.NSForegroundColorAttributeName: AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(
            *colour[:3], colour[3] if len(colour) > 3 else 1.0)})


@lru_cache(maxsize=8192)
def width_of(text: str, size: float = 13.0, weight: int = 500, rounded: bool = False) -> float:
    return styled(text, size, weight, (0, 0, 0, 1), rounded).size().width


def cut(text: str, limit: float, size: float, weight: int) -> str:
    """One line; what does not fit loses its end."""
    if width_of(text, size, weight) <= limit:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if width_of(text[:mid].rstrip() + "…", size, weight) <= limit else (lo, mid - 1)
    return text[:lo].rstrip() + "…"


def wrap(text: str, limit: float, size: float, weight: int, most: int = 0, more: str = "…") -> list[str]:
    """Lines no wider than `limit`. A word that is wider (a long address) is broken, never cut.
    `most`: at most so many lines, the last ending in `more` (0: all of it)."""
    out, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if width_of(trial, size, weight) <= limit:
            line = trial
            continue
        if line:
            out.append(line)
        while width_of(word, size, weight) > limit:
            n = next(i for i in range(len(word), 0, -1) if width_of(word[:i], size, weight) <= limit or i == 1)
            out.append(word[:n])
            word = word[n:]
        line = word
    out.append(line)
    if most and len(out) > most:
        last = out[most - 1]
        while last and width_of(last + more, size, weight) > limit:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        out = [*out[: most - 1], last.rstrip(" ,.;:") + more]
    return out


def text_layer(text: str, size: float, weight: int, colour: Colour, scale: float,
               rounded: bool = False) -> tuple[Any, float, float]:
    """One line as a picture: (layer with its size set, ascent, height)."""
    f = font(size, weight, rounded)
    up, down = f.ascender() + 1, -f.descender() + 1
    string = styled(text, size, weight, colour, rounded)
    w, h = string.size().width + 3, up + down
    ctx = Quartz.CGBitmapContextCreate(None, max(1, int(w * scale + 1)), max(1, int(h * scale + 1)), 8, 0,
                                       Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
                                       Quartz.kCGImageAlphaPremultipliedLast)
    Quartz.CGContextScaleCTM(ctx, scale, scale)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(
        AppKit.NSGraphicsContext.graphicsContextWithCGContext_flipped_(ctx, False))
    string.drawWithRect_options_(AppKit.NSMakeRect(1, down, w, h), 0)  # origin: the baseline
    AppKit.NSGraphicsContext.restoreGraphicsState()
    layer = Quartz.CALayer.layer()
    layer.setContents_(Quartz.CGBitmapContextCreateImage(ctx))
    layer.setContentsScale_(scale)
    w, h = int(w * scale + 1) / scale, int(h * scale + 1) / scale
    layer.setBounds_(Quartz.CGRectMake(0, 0, w, h))
    return layer, h - down, h


# ------------------------------------------------------------ motion
def settle() -> Any:
    return Quartz.CAMediaTimingFunction.functionWithControlPoints____(0.2, 0.8, 0.2, 1.0)


class moving:
    """Layer changes inside take this long (0: at once)."""

    def __init__(self, seconds: float) -> None:
        self.s = seconds

    def __enter__(self) -> None:
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(self.s <= 0)
        if self.s > 0:
            Quartz.CATransaction.setAnimationDuration_(self.s)
            Quartz.CATransaction.setAnimationTimingFunction_(settle())

    def __exit__(self, *exc: object) -> None:
        Quartz.CATransaction.commit()


# ------------------------------------------------------------ a top-down layout
class Sheet:
    """Layers placed with y running down from the top; `layer(h)` flips them into place."""

    def __init__(self, scale: float) -> None:
        self.scale = scale
        self.items: list[tuple[Any, float, float, float, float]] = []

    def add(self, layer: Any, x: float, y: float, w: float | None = None, h: float | None = None) -> Any:
        b = layer.bounds().size
        self.items.append((layer, x, y, b.width if w is None else w, b.height if h is None else h))
        return layer

    def text(self, text: str, x: float, middle: float, size: float, weight: int, colour: Colour,
             rounded: bool = False) -> float:
        """A line whose box is centred on `middle`, as a browser would. Returns its width."""
        layer, up, _h = text_layer(text, size, weight, colour, self.scale, rounded)
        f = font(size, weight, rounded)
        baseline = middle + (f.ascender() + f.descender()) / 2
        self.add(layer, x - 1, baseline - up)
        return width_of(text, size, weight, rounded)

    def rect(self, x: float, y: float, w: float, h: float, fill: Colour | None, radius: float = 0.0,
             line: Colour | None = None, width: float = 1.0) -> Any:
        r = Quartz.CALayer.layer()
        r.setBounds_(Quartz.CGRectMake(0, 0, w, h))
        r.setBackgroundColor_(col(fill) if fill else None)
        r.setCornerRadius_(radius)
        if line is not None:
            r.setBorderColor_(col(line))
            r.setBorderWidth_(width)
        return self.add(r, x, y, w, h)

    def layer(self, w: float, h: float) -> Any:
        root = Quartz.CALayer.layer()
        root.setBounds_(Quartz.CGRectMake(0, 0, w, h))
        root.setAnchorPoint_(Quartz.CGPointMake(0, 0))
        for layer, x, y, lw, lh in self.items:
            layer.setFrame_(Quartz.CGRectMake(x, h - y - lh, lw, lh))
            root.addSublayer_(layer)
        return root


# ------------------------------------------------------------ the two pointers
def _pointer_path(scale: float, dx: float, dy: float, box: float) -> Any:
    """The pointer on its 24 grid, drawn into a `box`-sized layer the way the boards' SVG does
    (viewBox -2 -2 26 26), in layer coordinates (y up)."""
    path = Quartz.CGPathCreateMutable()
    for i, (x, y) in enumerate(POINTER):
        put = Quartz.CGPathMoveToPoint if i == 0 else Quartz.CGPathAddLineToPoint
        put(path, None, (x + dx + 2) * scale, box - (y + dy + 2) * scale)
    Quartz.CGPathCloseSubpath(path)
    return path


def _soft_path(scale: float, box: float) -> Any:
    """SOFT_POINTER on the same grid, its corners rounded; the tip stays a little sharper."""
    pts = [((x + 2) * scale, box - (y + 2) * scale) for x, y in SOFT_POINTER]
    path = Quartz.CGPathCreateMutable()
    (x0, y0), (x1, y1) = pts[-1], pts[0]
    Quartz.CGPathMoveToPoint(path, None, (x0 + x1) / 2, (y0 + y1) / 2)
    for i, (x, y) in enumerate(pts):
        nx, ny = pts[(i + 1) % len(pts)]
        Quartz.CGPathAddArcToPoint(path, None, x, y, nx, ny, SOFT_CORNER * scale * (0.6 if i == 0 else 1.0))
    Quartz.CGPathCloseSubpath(path)
    return path


def screen_pointer(box: float, pose: str, c: dict[str, Colour]) -> Any:
    """The pointer that moves over the screen: calm next to what is under it."""
    s = box / 26.0
    layer = Quartz.CALayer.layer()
    layer.setBounds_(Quartz.CGRectMake(0, 0, box, box))
    arrow = Quartz.CAShapeLayer.layer()
    arrow.setPath_(_soft_path(s, box))
    arrow.setLineJoin_("round")
    hollow = pose == "hollow"  # (you took over)
    arrow.setFillColor_(col((1, 1, 1), 0.92) if hollow else col(c["accent"]))
    arrow.setStrokeColor_(col(c["accent"]) if hollow else col((1, 1, 1)))
    arrow.setLineWidth_(1.5 * s)
    arrow.setShadowColor_(col((0, 0, 0)))
    arrow.setShadowOpacity_(0.24)
    arrow.setShadowRadius_(3.0)
    arrow.setShadowOffset_(Quartz.CGSizeMake(0, -1.5))
    layer.addSublayer_(arrow)
    return layer


def pointer_layer(box: float, pose: str, c: dict[str, Colour], *, rear: bool | None = None) -> Any:
    """TezDive's pointer in a `box`-square layer: accent, a 1.5 white edge and a soft shadow; your
    pointer outlined behind it when the pointer is 18 or taller (`rear` forces it). Poses:
    normal | hollow (you took over: outline only) | fallen (trouble: tipped over)."""
    s = box / 26.0
    layer = Quartz.CALayer.layer()
    layer.setBounds_(Quartz.CGRectMake(0, 0, box, box))
    if rear if rear is not None else box >= REAR_FROM:
        back = Quartz.CAShapeLayer.layer()
        back.setPath_(_pointer_path(s, *REAR_SHIFT, box))
        back.setFillColor_(None)
        back.setStrokeColor_(col(c["accent"], 0.6))
        back.setLineWidth_(1.4 * s)
        back.setLineJoin_("round")
        layer.addSublayer_(back)
    front = Quartz.CAShapeLayer.layer()
    front.setPath_(_pointer_path(s, 0, 0, box))
    front.setLineJoin_("round")
    if pose == "hollow":
        front.setFillColor_(col((1, 1, 1), 0.9))
        front.setStrokeColor_(col(c["accent"]))
        front.setLineWidth_(1.6 * s)
    else:
        front.setFillColor_(col(c["accent"]))
        front.setStrokeColor_(col((1, 1, 1)))
        front.setLineWidth_(1.5 * s)
    front.setShadowColor_(col((0, 0, 0)))
    front.setShadowOpacity_(0.3)
    front.setShadowRadius_(1.5 * max(1.0, s) / 2)
    front.setShadowOffset_(Quartz.CGSizeMake(0, -1))
    layer.addSublayer_(front)
    if pose == "fallen":
        layer.setAffineTransform_(Quartz.CGAffineTransformMakeRotation(math.radians(38)))
    return layer


def orb(size: float, pose: str, c: dict[str, Colour]) -> Any:
    """The round glass chip with TezDive's pointer in it (0.2)."""
    layer = Quartz.CALayer.layer()
    layer.setBounds_(Quartz.CGRectMake(0, 0, size, size))
    chip = Quartz.CALayer.layer()
    chip.setFrame_(Quartz.CGRectMake(0, 0, size, size))
    chip.setCornerRadius_(size / 2)
    chip.setBackgroundColor_(col(c["orb"]))
    chip.setBorderColor_(col(c["orbEdge"]))
    chip.setBorderWidth_(0.5)
    chip.setShadowColor_(col((0, 0, 0)))
    chip.setShadowOpacity_(0.14)
    chip.setShadowRadius_(6.0)
    chip.setShadowOffset_(Quartz.CGSizeMake(0, -4))
    chip.setShadowPath_(Quartz.CGPathCreateWithEllipseInRect(Quartz.CGRectMake(0, 0, size, size), None))
    layer.addSublayer_(chip)
    inner = size * (12.0 / 23.0)
    p = pointer_layer(inner, pose, c, rear=False)
    p.setPosition_(Quartz.CGPointMake(size / 2 + inner * 0.08, size / 2 - inner * 0.04))
    layer.addSublayer_(p)
    return layer


def stop_glyph(size: float, c: dict[str, Colour]) -> Any:
    layer = Quartz.CALayer.layer()
    layer.setBounds_(Quartz.CGRectMake(0, 0, size, size))
    layer.setCornerRadius_(size / 2)
    layer.setBackgroundColor_(col(c["stop"]))
    sq = Quartz.CALayer.layer()
    side = size * 0.36
    sq.setFrame_(Quartz.CGRectMake((size - side) / 2, (size - side) / 2, side, side))
    sq.setCornerRadius_(2.0 if size >= 18 else 1.5)
    sq.setBackgroundColor_(col(c["stopSquare"]))
    layer.addSublayer_(sq)
    return layer


# ------------------------------------------------------------ glass
def glass(w: float, h: float, radius: float, c: dict[str, Colour], *, shadow: bool = True) -> Any:
    """A glass shape: the tint, an inner and an outer hairline, the soft shadow (0.1)."""
    layer = Quartz.CALayer.layer()
    layer.setBounds_(Quartz.CGRectMake(0, 0, w, h))
    shape = Quartz.CGPathCreateWithRoundedRect(Quartz.CGRectMake(0, 0, w, h), radius, radius, None)
    if shadow:
        s = Quartz.CALayer.layer()
        s.setFrame_(Quartz.CGRectMake(0, 0, w, h))
        s.setShadowPath_(shape)
        s.setShadowColor_(col((0, 0, 0)))
        s.setShadowOpacity_(c["shadow"][3])
        s.setShadowRadius_(15.0)
        s.setShadowOffset_(Quartz.CGSizeMake(0, -10))
        layer.addSublayer_(s)
    out = Quartz.CALayer.layer()
    out.setFrame_(Quartz.CGRectMake(-0.5, -0.5, w + 1, h + 1))
    out.setCornerRadius_(radius + 0.5)
    out.setBorderColor_(col(c["edgeOut"]))
    out.setBorderWidth_(0.5 if c["edgeOut"][3] < 0.2 else 1.0)
    layer.addSublayer_(out)
    tint = Quartz.CALayer.layer()
    tint.setFrame_(Quartz.CGRectMake(0, 0, w, h))
    tint.setCornerRadius_(radius)
    tint.setBackgroundColor_(col(c["glass"]))
    tint.setBorderColor_(col(c["edgeIn"]))
    tint.setBorderWidth_(0.5)
    layer.addSublayer_(tint)
    return layer


def button_size(label: str) -> float:
    return max(74.0, width_of(label, 13, 600) + 32.0)


def button(sheet: Sheet, label: str, x: float, y: float, kind: str, c: dict[str, Colour]) -> float:
    """A capsule button 30 tall at (x, y): main (accent, `onAccent` text), other or quiet. Returns
    its width."""
    w = button_size(label)
    if kind == "main":
        sheet.rect(x, y, w, 30, c["accent"], 15)
        fg, weight = c["onAccent"], 600
    elif kind == "quiet":
        fg, weight = c["text2"], 500
    else:
        sheet.rect(x, y, w, 30, c["buttonOther"], 15)
        fg, weight = c["buttonOtherText"], 500
    sheet.text(label, x + (w - width_of(label, 13, weight)) / 2, y + 15, 13, weight, fg)
    return w


# ------------------------------------------------------------ windows that never take the keyboard
class _Button(AppKit.NSButton):
    """Invisible: the layers draw it. Pressed only when the mouse goes down and up on it."""

    def acceptsFirstMouse_(self, _event: Any) -> bool:
        return True

    def canBecomeKeyView(self) -> bool:
        return False

    def pressed_(self, _sender: Any) -> None:
        self.on_press(self)

    pressed_ = objc.selector(pressed_, signature=b"v@:@")
    on_press: Any = None
    spec: Any = None


class _Panel(AppKit.NSPanel):
    def canBecomeKeyWindow(self) -> bool:
        return False

    def canBecomeMainWindow(self) -> bool:
        return False


def panel(level: int, *, share: bool, capturable: bool = False) -> Any:
    """A borderless, transparent panel that never becomes key or main and never activates
    TezDive. `capturable`: it shows in screen recordings (drawings, tags, canvas)."""
    p = _Panel.alloc().initWithContentRect_styleMask_backing_defer_(
        AppKit.NSMakeRect(0, 0, 10, 10),
        AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
        AppKit.NSBackingStoreBuffered, False)
    p.setLevel_(level)
    p.setOpaque_(False)
    p.setHasShadow_(False)
    p.setBackgroundColor_(AppKit.NSColor.clearColor())
    p.setHidesOnDeactivate_(False)
    p.setBecomesKeyOnlyIfNeeded_(True)
    p.setIgnoresMouseEvents_(True)
    p.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                             | AppKit.NSWindowCollectionBehaviorStationary
                             | AppKit.NSWindowCollectionBehaviorIgnoresCycle
                             | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
    if not share and not capturable:
        p.setSharingType_(AppKit.NSWindowSharingNone)
    p.contentView().setWantsLayer_(True)
    return p
