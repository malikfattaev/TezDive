"""Vocenna's sign at the bottom right of the screen: six round petals of glass and a button in the
middle: play while it does not listen, pause while it does. The glass is grey, and one soft wave
swells in it from the middle: blue while it hears somebody, further as the voice is louder, green while it works.
The app draws the same petals in app/Sources/App/Flower.swift.

Everything that moves is a Core Animation the window server runs, and nothing moves while it
waits."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import AppKit
import objc
import Quartz
from PyObjCTools import AppHelper

from ..style import FLOWER, HEARD_S, SOFT_S
from .draw import _Button, col, moving, panel

PETALS, REACH, FILLET = 6, 0.58, 0.12
STOP, STOP_CORNER = 0.50, 0.15
PLAY, PLAY_CORNER = 0.27, 0.06  # from the middle to the triangle's corners, before they are rounded
BAR_W, BAR_H, BAR_APART = 0.16, 0.50, 0.28  # the pause; apart: from middle to middle
WHITE = 0.96
ROOM = 34.0  # round the flower, for its light
CALM_AFTER_S = 0.35  # it goes grey only when nothing follows: from hearing straight to working

# mood -> (the glass from the top to the bottom, the shine at its top left, the light around it)
MOODS: dict[str, tuple[list[int], int, int]] = {
    "idle": ([0x6C7280, 0x434856, 0x2C303B], 0xC9D3E6, 0x000000),
    "hearing": ([0x63D0FF, 0x2389FF, 0x3A47EE], 0xC9F3FF, 0x2F8CFF),
    "working": ([0x7DF0A8, 0x22C46B, 0x0B8F66], 0xDCFFE6, 0x27D977),
    "trouble": ([0xFFC46B, 0xFF8A1F, 0xE2560F], 0xFFEBC4, 0xFF8A1F),
}

# mood -> (the glass behind its wave, from the top to the bottom, and how far it reaches: 1 is the edge)
DEEP: dict[str, tuple[list[int], float]] = {
    "hearing": ([0x4A5F8E, 0x26376A, 0x1A2350], 0.92),
    "working": ([0x4B7A68, 0x1F4F40, 0x12352C], 1.04),
}
SWELL, SWELL_S = (0.82, 1.12), 2.4  # how much the wave draws in and swells, and how long each takes
SWAY_S = 11.0  # it leans to one side, and that side goes round in this time
STILL = 4.0  # the mouse may move this far in a press
VOICE_LIFTS = 0.26


def _rgb(hex_: int, a: float = 1.0) -> Any:
    return col(((hex_ >> 16 & 255) / 255, (hex_ >> 8 & 255) / 255, (hex_ & 255) / 255), a)


def outline(cx: float, cy: float, radius: float) -> Any:
    """Six circles run together, the notches between them softened."""
    half, petal = math.pi / PETALS, 1 - REACH
    # the small circle that touches two petals from outside, on the line between them
    away = REACH * math.cos(half) + math.sqrt((petal + FILLET) ** 2 - (REACH * math.sin(half)) ** 2)
    turn = math.atan2(away * math.sin(half), away * math.cos(half) - REACH)
    path = Quartz.CGPathCreateMutable()
    for i in range(PETALS):
        a = math.pi / 2 + i * 2 * half
        for angle, far, r, start, end, back in (
                (a, REACH, petal, a - turn, a + turn, False),
                (a + half, away, FILLET, a + turn + math.pi, a + 2 * half - turn + math.pi, True)):
            Quartz.CGPathAddArc(path, None, cx + math.cos(angle) * far * radius, cy + math.sin(angle) * far * radius,
                                r * radius, start, end, back)
    Quartz.CGPathCloseSubpath(path)
    return path


def _shape(size: float, room: float) -> Any:
    """A layer with the flower's path."""
    s = Quartz.CAShapeLayer.layer()
    s.setFrame_(Quartz.CGRectMake(0, 0, size + 2 * room, size + 2 * room))
    s.setPath_(outline(room + size / 2, room + size / 2, size / 2))
    return s


def _glass(size: float, room: float, mood: str) -> Any:
    """The colours of one mood, filling the square; the flower is cut out of them by a mask."""
    colours, shine, _light = MOODS[mood]
    full = size + 2 * room
    group = Quartz.CALayer.layer()
    group.setFrame_(Quartz.CGRectMake(0, 0, full, full))
    at = lambda x, y: Quartz.CGPointMake((room + x * size) / full, (room + y * size) / full)
    body = Quartz.CAGradientLayer.layer()
    body.setFrame_(group.bounds())
    body.setColors_([_rgb(c) for c in colours])
    body.setStartPoint_(at(0.32, 1.0))
    body.setEndPoint_(at(0.68, 0.0))
    group.addSublayer_(body)
    group.addSublayer_(_glint(size, room, shine, 0.75))
    return group


def _glint(size: float, room: float, shine: int, strength: float) -> Any:
    """The light on the glass, at its top left."""
    full = size + 2 * room
    at = lambda x, y: Quartz.CGPointMake((room + x * size) / full, (room + y * size) / full)
    glint = Quartz.CAGradientLayer.layer()
    glint.setType_(Quartz.kCAGradientLayerRadial)
    glint.setFrame_(Quartz.CGRectMake(0, 0, full, full))
    glint.setColors_([_rgb(shine, strength), _rgb(shine, 0.0)])
    glint.setStartPoint_(at(0.29, 0.86))
    glint.setEndPoint_(at(0.79, 0.36))
    return glint


class _Wave:
    """The wave of one mood: one soft light with no edge, from the middle of the flower. reach() says how far
    it gets, and at 0 it is gone."""

    def __init__(self, size: float, room: float, mood: str) -> None:
        full, r = size + 2 * room, size / 2
        top, body, _foot = MOODS[mood][0]
        self.layer, self.swells = Quartz.CALayer.layer(), Quartz.CALayer.layer()
        self.sways = Quartz.CALayer.layer()
        for layer in (self.layer, self.swells, self.sways):
            layer.setFrame_(Quartz.CGRectMake(0, 0, full, full))
        self.layer.addSublayer_(self.swells)
        self.swells.addSublayer_(self.sways)
        light = Quartz.CAGradientLayer.layer()
        light.setType_(Quartz.kCAGradientLayerRadial)
        wide, high = 1.42 * r, 1.18 * r
        light.setFrame_(Quartz.CGRectMake(full / 2 + 0.12 * r - wide, full / 2 - high, 2 * wide, 2 * high))
        light.setColors_([_rgb(top, 1.0), _rgb(body, 1.0), _rgb(body, 0.84), _rgb(body, 0.5), _rgb(body, 0.16),
                          _rgb(body, 0.0)])
        light.setLocations_([0.0, 0.42, 0.55, 0.7, 0.86, 1.0])
        light.setStartPoint_(Quartz.CGPointMake(0.5, 0.5))
        light.setEndPoint_(Quartz.CGPointMake(1.0, 1.0))
        self.sways.addSublayer_(light)
        self.reach(0.0)

    def reach(self, far: float) -> None:
        self.layer.setTransform_(Quartz.CATransform3DMakeScale(max(far, 0.02), max(far, 0.02), 1))
        self.layer.setOpacity_(1.0 if far else 0.0)

    def flow(self, on: bool) -> None:
        if not on:
            self.swells.removeAllAnimations()
            self.sways.removeAllAnimations()
        elif self.swells.animationForKey_("swell") is None:
            swell = _forever("transform.scale", *SWELL, SWELL_S)
            swell.setAutoreverses_(True)
            swell.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithName_("easeInEaseOut"))
            self.swells.addAnimation_forKey_(swell, "swell")
            self.sways.addAnimation_forKey_(_forever("transform.rotation.z", 0.0, -2 * math.pi, SWAY_S), "sway")


def _forever(what: str, start: float, end: float, seconds: float) -> Any:
    a = Quartz.CABasicAnimation.animationWithKeyPath_(what)
    a.setFromValue_(start)
    a.setToValue_(end)
    a.setDuration_(seconds)
    a.setRepeatCount_(1e9)
    return a


def _stop(size: float, middle: float) -> Any:
    side = STOP * size / 2
    sq = Quartz.CALayer.layer()
    sq.setBounds_(Quartz.CGRectMake(0, 0, side, side))
    sq.setPosition_(Quartz.CGPointMake(middle, middle))
    sq.setCornerRadius_(STOP_CORNER * size / 2)
    sq.setBackgroundColor_(col((1, 1, 1), WHITE))
    return sq


def _play(size: float, middle: float) -> Any:
    r = size / 2
    path = Quartz.CGPathCreateMutable()
    for i in range(3):
        a = i * 2 * math.pi / 3
        go = Quartz.CGPathAddLineToPoint if i else Quartz.CGPathMoveToPoint
        go(path, None, middle + math.cos(a) * PLAY * r, middle + math.sin(a) * PLAY * r)
    Quartz.CGPathCloseSubpath(path)
    return _white(path, 2 * middle, round_by=PLAY_CORNER * r)


def _pause(size: float, middle: float) -> Any:
    r = size / 2
    w, h = BAR_W * r, BAR_H * r
    path = Quartz.CGPathCreateMutable()
    for side in (-1, 1):
        x = middle + side * BAR_APART * r / 2 - w / 2
        Quartz.CGPathAddRoundedRect(path, None, Quartz.CGRectMake(x, middle - h / 2, w, h), w * 0.4, w * 0.4)
    return _white(path, 2 * middle)


def _white(path: Any, full: float, *, round_by: float = 0.0) -> Any:
    s = Quartz.CAShapeLayer.layer()
    s.setFrame_(Quartz.CGRectMake(0, 0, full, full))
    s.setPath_(path)
    s.setFillColor_(col((1, 1, 1), 1))
    if round_by:  # a line with round joins round it
        s.setStrokeColor_(col((1, 1, 1), 1))
        s.setLineWidth_(2 * round_by)
        s.setLineJoin_(Quartz.kCALineJoinRound)
    return s


def sign(size: float, mood: str = "hearing") -> Any:
    """The flower as a still picture, for the head of a card."""
    layer = _glass(size, 0.0, mood)
    layer.setBounds_(Quartz.CGRectMake(0, 0, size, size))
    layer.setMask_(_shape(size, 0.0))
    layer.addSublayer_(_stop(size, size / 2))
    return layer


class _Hand(_Button):
    """The flower to the mouse: pressed in the middle, moved by any part of it. It also says when the mouse is
    over the middle."""

    on_hover: Any = None
    on_grab: Any = None  # () -> bool: it may be pressed or moved
    on_move: Any = None  # (dx, dy) since it was grabbed, y down
    on_drop: Any = None
    _from: Any = None  # where the mouse went down
    _moved = False

    @objc.python_method
    def _middle(self) -> Any:
        b = self.bounds()
        return AppKit.NSInsetRect(b, b.size.width * 0.22, b.size.height * 0.22)

    def mouseDown_(self, _event: Any) -> None:
        self._from, self._moved = (AppKit.NSEvent.mouseLocation() if self.on_grab() else None), False

    def mouseDragged_(self, _event: Any) -> None:
        if self._from is None:
            return
        at = AppKit.NSEvent.mouseLocation()
        dx, dy = at.x - self._from.x, self._from.y - at.y
        if self._moved or math.hypot(dx, dy) >= STILL:
            self._moved = True
            self.on_move(dx, dy)

    def mouseUp_(self, event: Any) -> None:
        held, self._from = self._from is not None, None
        if held and self._moved:
            self.on_drop()
        elif held and AppKit.NSPointInRect(self.convertPoint_fromView_(event.locationInWindow(), None), self._middle()):
            self.on_press(self)

    def updateTrackingAreas(self) -> None:
        objc.super(_Hand, self).updateTrackingAreas()
        for old in list(self.trackingAreas()):
            self.removeTrackingArea_(old)
        self.addTrackingArea_(AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self._middle(), AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveAlways, self, None))

    def mouseEntered_(self, _event: Any) -> None:
        self.on_hover(True)

    def mouseExited_(self, _event: Any) -> None:
        self.on_hover(False)


class Flower:
    """`frame`: where it is on the screen (top-left origin)."""

    def __init__(self, level: int, *, share: bool, look: bool = False) -> None:
        self.frame = (0.0, 0.0, FLOWER, FLOWER)
        self.shown = False
        self.still = False  # Reduce Motion
        self.mood = "idle"
        self.listening = False
        self.on_press: Callable[[], bool] = lambda: False  # True: the press counts
        self.on_grab: Callable[[], bool] = lambda: False  # True: they may move it
        self.on_move: Callable[[float, float], None] = lambda dx, dy: None
        self.on_drop: Callable[[], None] = lambda: None
        self._token = 0
        self.win: Any = None
        self.hand: Any = None
        self.layer = self._build()
        if look:
            return
        self.layer.setOpacity_(0.0)
        full = FLOWER + 2 * ROOM
        self.win = panel(level, share=share)
        self.win.setContentSize_(AppKit.NSMakeSize(full, full))
        self.win.contentView().layer().addSublayer_(self.layer)
        # A window of its own: this one takes the mouse, and the light round the flower must not.
        side = FLOWER
        self.hand = panel(level + 1, share=share)
        self.hand.setContentSize_(AppKit.NSMakeSize(side, side))
        b = _Hand.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, side, side))
        b.setTransparent_(True)
        b.setBordered_(False)
        b.setTitle_("Listen")
        b.setAccessibilityLabel_("Listen")
        b.on_press, b.on_hover = self._pressed, self._hover
        b.on_grab, b.on_move, b.on_drop = lambda: self.on_grab(), lambda dx, dy: self.on_move(dx, dy), lambda: self.on_drop()
        b.setTarget_(b)
        b.setAction_("pressed:")
        self.hand.contentView().addSubview_(b)
        self.button = b

    # ------------------------------------------------------------ how it looks
    def _build(self) -> Any:
        full, mid = FLOWER + 2 * ROOM, FLOWER / 2 + ROOM
        root = Quartz.CALayer.layer()
        root.setFrame_(Quartz.CGRectMake(0, 0, full, full))
        self.body = Quartz.CALayer.layer()  # all of it but the button
        self.body.setFrame_(root.bounds())
        root.addSublayer_(self.body)
        shade = _shape(FLOWER, ROOM)
        shade.setFillColor_(col((0, 0, 0), 0.5))
        shade.setShadowOpacity_(0.32)
        shade.setShadowRadius_(9.0)
        shade.setShadowOffset_(Quartz.CGSizeMake(0, -4))
        self.body.addSublayer_(shade)
        self.lights: dict[str, Any] = {}
        self.glasses: dict[str, Any] = {}
        self.waves: dict[str, _Wave] = {}
        for mood in ("hearing", "working"):
            light = _shape(FLOWER, ROOM)
            light.setFillColor_(_rgb(MOODS[mood][2]))
            light.setShadowColor_(_rgb(MOODS[mood][2]))
            light.setShadowOpacity_(0.9)
            light.setShadowRadius_(12.0)
            light.setShadowOffset_(Quartz.CGSizeMake(0, 0))
            light.setOpacity_(0.0)
            self.body.addSublayer_(light)
            self.lights[mood] = light
        cut = Quartz.CALayer.layer()
        cut.setFrame_(root.bounds())
        mask = _shape(FLOWER, ROOM)
        cut.setMask_(mask)
        cut.addSublayer_(_glass(FLOWER, ROOM, "idle"))
        for mood, (colours, _high) in DEEP.items():
            g = self.glasses[mood] = Quartz.CAGradientLayer.layer()
            g.setFrame_(root.bounds())
            g.setColors_([_rgb(c) for c in colours])
            g.setLocations_([ROOM / full, 0.5, 1 - ROOM / full])
            g.setStartPoint_(Quartz.CGPointMake(0.42, 1.0))
            g.setEndPoint_(Quartz.CGPointMake(0.58, 0.0))
            g.setOpacity_(0.0)
            cut.addSublayer_(g)
        for mood in DEEP:
            wave = self.waves[mood] = _Wave(FLOWER, ROOM, mood)
            cut.addSublayer_(wave.layer)
        self.shine = _glint(FLOWER, ROOM, 0xFFFFFF, 0.42)
        self.shine.setOpacity_(0.0)
        cut.addSublayer_(self.shine)
        self.body.addSublayer_(cut)
        rim = _shape(FLOWER, ROOM)
        rim.setFillColor_(None)
        rim.setStrokeColor_(col((1, 1, 1), 0.42))
        rim.setLineWidth_(1.0)
        self.body.addSublayer_(rim)
        self.middle = Quartz.CALayer.layer()
        self.middle.setFrame_(root.bounds())
        self.middle.setOpacity_(WHITE)
        self.middle.setShadowOpacity_(0.22)
        self.middle.setShadowRadius_(3.0)
        self.middle.setShadowOffset_(Quartz.CGSizeMake(0, -1))
        self.play, self.pause = _play(FLOWER, mid), _pause(FLOWER, mid)
        self.middle.addSublayer_(self.play)
        self.middle.addSublayer_(self.pause)
        self._show_button()
        root.addSublayer_(self.middle)
        return root

    def _show_button(self) -> None:
        """One sign grows into the place of the other."""
        for sign_, on in ((self.play, not self.listening), (self.pause, self.listening)):
            s = 1.0 if on or self.still else 0.4
            sign_.setOpacity_(1.0 if on else 0.0)
            sign_.setTransform_(Quartz.CATransform3DMakeScale(s, s, 1))

    def set_listening(self, on: bool) -> None:
        with moving(0.2 if self.win is not None else 0, gently=True):
            self.middle.setOpacity_(WHITE)  # (a press dims it until Vocenna has answered)
            if on == self.listening:
                return
            self.listening = on
            self._show_button()
        if self.win is not None:
            self.button.setAccessibilityLabel_("Pause" if on else "Listen")

    def set_mood(self, mood: str) -> None:
        self._token += 1
        if mood == "idle" and self.win is not None:
            AppHelper.callLater(CALM_AFTER_S, self._become, mood, self._token)
        else:
            self._become(mood, self._token)

    def _become(self, mood: str, token: int) -> None:
        if token != self._token or mood == self.mood:
            return
        self.mood = mood
        if mood in self.waves and not self.still and self.win is not None:
            self.waves[mood].flow(True)
        seconds = HEARD_S if mood == "hearing" else SOFT_S
        with moving(seconds if self.win is not None else 0, gently=True):
            for name, g in self.glasses.items():
                g.setOpacity_(1.0 if name == mood else 0.0)
            self.shine.setOpacity_(1.0 if mood in self.waves else 0.0)
            for name, light in self.lights.items():
                light.setOpacity_(0.55 if name == mood else 0.0)
            for name, wave in self.waves.items():  # one comes out of the middle while the other goes back into it
                wave.reach(DEEP[name][1] if name == mood else 0.0)
        if self.win is not None:
            AppHelper.callLater(SOFT_S + 0.1, self._calm)
        self._breathe(mood == "working")

    def _calm(self) -> None:
        """A wave that is gone stops."""
        for name, wave in self.waves.items():
            if name != self.mood:
                wave.flow(False)

    def level(self, loud: float) -> None:
        """How loud the voice is: the wave reaches further with it. Nothing else follows it."""
        if self.mood == "hearing" and self.shown and not self.still:
            with moving(0.4, gently=True):
                self.waves["hearing"].reach(DEEP["hearing"][1] + VOICE_LIFTS * loud)

    def _breathe(self, on: bool) -> None:
        """The light round it, while it works."""
        light = self.lights["working"]
        if not on:
            light.removeAnimationForKey_("breathe")
        elif not self.still and self.win is not None and light.animationForKey_("breathe") is None:
            breathe = _forever("shadowRadius", 9.0, 16.0, 1.3)
            breathe.setAutoreverses_(True)
            breathe.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithName_("easeInEaseOut"))
            light.addAnimation_forKey_(breathe, "breathe")

    # ------------------------------------------------------------ where it is
    def place(self, x: float, y: float, screen_h: float) -> None:
        self.frame = (x, y, FLOWER, FLOWER)
        if self.win is None:
            return
        full = FLOWER + 2 * ROOM
        self.win.setFrame_display_(AppKit.NSMakeRect(x - ROOM, screen_h - y - FLOWER - ROOM, full, full), True)
        side = self.hand.frame().size.width
        self.hand.setFrame_display_(AppKit.NSMakeRect(
            x + (FLOWER - side) / 2, screen_h - y - (FLOWER + side) / 2, side, side), True)

    def show(self) -> None:
        if self.shown:
            return
        self.shown = True
        if self.win is None:
            return
        self.win.setAlphaValue_(1.0)
        self.win.orderFrontRegardless()
        self.hand.orderFrontRegardless()
        self.hand.setIgnoresMouseEvents_(False)
        with moving(0):
            self.layer.setOpacity_(1.0)
        fade = Quartz.CABasicAnimation.animationWithKeyPath_("opacity")
        fade.setFromValue_(0.0)
        fade.setDuration_(0.25)
        self.layer.addAnimation_forKey_(fade, "fade")
        if self.still:
            return
        grow = Quartz.CASpringAnimation.animationWithKeyPath_("transform.scale")
        grow.setDamping_(16.0)
        grow.setStiffness_(210.0)
        grow.setDuration_(grow.settlingDuration())
        grow.setFromValue_(0.4)
        self.layer.addAnimation_forKey_(grow, "grow")

    def step_aside(self, seconds: float) -> None:
        """Out of the way of a click under it, and back."""
        if self.win is None or not self.shown:
            return
        self.hand.setIgnoresMouseEvents_(True)
        with moving(0.12):
            self.layer.setOpacity_(0.0)

        def back() -> None:
            if self.shown:
                self.hand.setIgnoresMouseEvents_(False)
                with moving(0.25):
                    self.layer.setOpacity_(1.0)
        AppHelper.callLater(seconds, back)

    def hands_off(self) -> None:
        """Vocenna is about to click: its hand must not catch that."""
        if self.win is not None and self.shown:
            self.hand.setIgnoresMouseEvents_(True)
            AppHelper.callLater(1.0, lambda: self.hand.setIgnoresMouseEvents_(not self.shown))

    def contains(self, x: float, y: float, margin: float = 0.0) -> bool:
        fx, fy, fw, fh = self.frame
        return self.shown and fx - margin <= x <= fx + fw + margin and fy - margin <= y <= fy + fh + margin

    # ------------------------------------------------------------ the mouse
    def _hover(self, on: bool) -> None:
        s = 1.16 if on and not self.still else 1.0
        with moving(0.25):
            self.middle.setTransform_(Quartz.CATransform3DMakeScale(s, s, 1))

    def _pressed(self, _button: Any) -> None:
        if self.on_press():
            with moving(0.1):
                self.middle.setOpacity_(0.45)
