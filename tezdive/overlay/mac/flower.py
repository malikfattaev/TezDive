"""TezDive's sign at the bottom right of the screen: six round petals of glass and a button in the
middle: play while it does not listen, pause while it does. Grey while it waits, blue while it hears
somebody, green while it works. The app draws the same petals in app/Sources/App/Flower.swift.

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
TURN_S = 9.0  # one turn while it works
CALM_AFTER_S = 0.35  # it goes grey only when nothing follows: from hearing straight to working

# mood -> (the glass from the top to the bottom, the shine at its top left, the light around it)
MOODS: dict[str, tuple[list[int], int, int]] = {
    "idle": ([0x6C7280, 0x434856, 0x2C303B], 0xC9D3E6, 0x000000),
    "hearing": ([0x63D0FF, 0x2389FF, 0x3A47EE], 0xC9F3FF, 0x2F8CFF),
    "working": ([0x7DF0A8, 0x22C46B, 0x0B8F66], 0xDCFFE6, 0x27D977),
    "trouble": ([0xFFC46B, 0xFF8A1F, 0xE2560F], 0xFFEBC4, 0xFF8A1F),
}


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
    """A layer with the flower's path, that turns about its middle."""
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
    glint = Quartz.CAGradientLayer.layer()
    glint.setType_(Quartz.kCAGradientLayerRadial)
    glint.setFrame_(group.bounds())
    glint.setColors_([_rgb(shine, 0.75), _rgb(shine, 0.0)])
    glint.setStartPoint_(at(0.29, 0.86))
    glint.setEndPoint_(at(0.79, 0.36))
    group.addSublayer_(glint)
    return group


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
    """The button in the middle: it also says when the mouse is over it."""

    on_hover: Any = None

    def updateTrackingAreas(self) -> None:
        objc.super(_Hand, self).updateTrackingAreas()
        for old in list(self.trackingAreas()):
            self.removeTrackingArea_(old)
        self.addTrackingArea_(AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            self.bounds(), AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveAlways, self, None))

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
        self._token = 0
        self._turning = False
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
        side = FLOWER * 0.56
        self.hand = panel(level + 1, share=share)
        self.hand.setContentSize_(AppKit.NSMakeSize(side, side))
        b = _Hand.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, side, side))
        b.setTransparent_(True)
        b.setBordered_(False)
        b.setTitle_("Слушать")
        b.setAccessibilityLabel_("Слушать")
        b.on_press, b.on_hover = self._pressed, self._hover
        b.setTarget_(b)
        b.setAction_("pressed:")
        self.hand.contentView().addSubview_(b)
        self.button = b

    # ------------------------------------------------------------ how it looks
    def _build(self) -> Any:
        full, mid = FLOWER + 2 * ROOM, FLOWER / 2 + ROOM
        root = Quartz.CALayer.layer()
        root.setFrame_(Quartz.CGRectMake(0, 0, full, full))
        self.body = Quartz.CALayer.layer()  # all of it but the button: it swells with the voice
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
        turning = [shade]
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
            turning.append(light)
        cut = Quartz.CALayer.layer()
        cut.setFrame_(root.bounds())
        mask = _shape(FLOWER, ROOM)
        cut.setMask_(mask)
        for mood in ("idle", "hearing", "working"):
            g = self.glasses[mood] = _glass(FLOWER, ROOM, mood)
            g.setOpacity_(1.0 if mood == "idle" else 0.0)
            cut.addSublayer_(g)
        self.body.addSublayer_(cut)
        rim = _shape(FLOWER, ROOM)
        rim.setFillColor_(None)
        rim.setStrokeColor_(col((1, 1, 1), 0.42))
        rim.setLineWidth_(1.0)
        self.body.addSublayer_(rim)
        self.petals = [*turning, mask, rim]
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
            self.middle.setOpacity_(WHITE)  # (a press dims it until TezDive has answered)
            if on == self.listening:
                return
            self.listening = on
            self._show_button()
        if self.win is not None:
            self.button.setAccessibilityLabel_("Пауза" if on else "Слушать")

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
        seconds = HEARD_S if mood == "hearing" else SOFT_S
        with moving(seconds if self.win is not None else 0, gently=True):
            # the new colour comes up over the old one, which goes only then: never a dark moment
            for name, g in self.glasses.items():
                g.setOpacity_(1.0 if name in ("idle", mood) else 0.0)
            for name, light in self.lights.items():
                light.setOpacity_(0.75 if name == mood else 0.0)
            self.body.setTransform_(Quartz.CATransform3DIdentity)
        if mood == "working":
            self._turn()
        else:
            self._rest()

    def level(self, loud: float) -> None:
        """How loud the voice is: it swells and glows with it."""
        if self.mood != "hearing" or not self.shown:
            return
        with moving(0.22, gently=True):
            self.lights["hearing"].setOpacity_(0.6 + 0.4 * loud)
            if not self.still:
                self.body.setTransform_(Quartz.CATransform3DMakeScale(1 + 0.12 * loud, 1 + 0.12 * loud, 1))

    def _turn(self) -> None:
        if self.still or self._turning or self.win is None:
            return
        self._turning = True
        now = self._angle()
        for p in self.petals:
            a = Quartz.CABasicAnimation.animationWithKeyPath_("transform.rotation.z")
            a.setFromValue_(now)
            a.setToValue_(now - 2 * math.pi)
            a.setDuration_(TURN_S)
            a.setRepeatCount_(1e9)
            p.addAnimation_forKey_(a, "turn")
        breathe = Quartz.CABasicAnimation.animationWithKeyPath_("shadowRadius")
        breathe.setFromValue_(9.0)
        breathe.setToValue_(16.0)
        breathe.setDuration_(1.3)
        breathe.setAutoreverses_(True)
        breathe.setRepeatCount_(1e9)
        breathe.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithName_("easeInEaseOut"))
        self.lights["working"].addAnimation_forKey_(breathe, "breathe")

    def _angle(self) -> float:
        seen = self.petals[0].presentationLayer()
        return float(seen.valueForKeyPath_("transform.rotation.z") or 0.0) if seen is not None else 0.0

    def _rest(self) -> None:
        """The petals run on to the next place where the flower looks the same, and stop there."""
        if not self._turning:
            return
        self._turning = False
        now = self._angle()
        step = 2 * math.pi / PETALS
        end = (math.floor(now / step) - (1 if now % step < step * 0.35 else 0)) * step
        speed = 2 * math.pi / TURN_S
        for p in self.petals:
            a = Quartz.CABasicAnimation.animationWithKeyPath_("transform.rotation.z")
            a.setFromValue_(now)
            a.setToValue_(end)
            a.setDuration_(2.0 * (now - end) / speed)  # starts as fast as it was turning
            a.setTimingFunction_(Quartz.CAMediaTimingFunction.functionWithControlPoints____(0.33, 0.66, 0.66, 1.0))
            p.addAnimation_forKey_(a, "turn")  # (it looks the same at `end` as unturned, which is what follows)
        self.lights["working"].removeAnimationForKey_("breathe")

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
        """TezDive is about to click: its hand must not catch that."""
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
