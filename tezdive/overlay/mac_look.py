"""Every state of the accent overlay as pictures, drawn off screen: nothing appears on the screen
and nothing is read from it. `python -m tezdive.overlay.mac_look DIR [NAME ...]`.

For each state and each of light and dark it writes `{light,dark}-{state}.png` (the whole
screen, a stand-in desktop of a 14-inch MacBook Pro, 1 point = 1 pixel) and
`{light,dark}-{state}-bar-2x.png` (the menu bar round the camera, twice the size, as the boards'
detail) and `{light,dark}-{state}-2x.png` (cards, the ring, drawings: twice the size).
Not in the pictures: the blur behind the glass (the tint is), motion, the canvas (a web view).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import AppKit
import Quartz

from .mac_app import Overlay
from .mac_draw import Sheet

HEARD = "reply to Maya that Friday at ten works for me"
SEND = (1235.0, 262.0, 28.0, 28.0)  # a round Send button
ORDER = (604.0, 259.0, 150.0, 26.0)  # a wide Place order button
DELETE = (698.0, 520.0, 58.0, 22.0)


def marks(text: str, *parts: tuple[str, str]) -> list[list[Any]]:
    return [[text.index(p), text.index(p) + len(p), state, i] for i, (p, state) in enumerate(parts)]


def countdown(phase: str, what: str, target: tuple[float, ...], left: float = 7.0, **more: Any) -> dict[str, Any]:
    return {"t": "strip", "on": True, "state": "countdown", "phase": phase, "ref": "t1", "left": left, "total": 10.0,
            "what": what, "target": list(target), "heard": "", **more}


SEND_WHAT = "Send to Maya Chen\nmaya.chen@example.com"
PAY_WHAT = "Pay ₹1,240.00 to FreshCart\nVisa ending 4242 · 6 items · today, 6 to 7 pm"
DELETE_WHAT = ("Delete 6 files for good\nInvoice 0911.pdf, Invoice 0912.pdf, Invoice 0913.pdf, Scan 001.jpg, "
               "Scan 002.jpg, Scan 003.jpg · 14.2 MB, not to the Bin")

# name -> (messages, what else: a dict of options)
STATES: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {
    "listening": ([{"state": "listening"}], {}),
    "hello": ([{"state": "hello", "text": "I'm listening. Just talk."}], {}),
    "getting-ready": ([{"state": "hello", "text": "Getting ready"}], {}),
    "hearing": ([{"state": "words", "text": HEARD, "speaking": True, "step": "Opening Mail",
                  "marks": marks(HEARD, ("reply to", "done"), ("Maya that Friday at ten", "now"))}], {}),
    "hearing-one-piece": ([{"state": "words", "text": HEARD, "speaking": True, "step": "Opening Mail",
                            "marks": marks(HEARD, ("reply to", "done"), ("Maya that Friday at ten", "now"))}],
                          {"menus": "mail"}),
    "working": ([{"state": "step", "text": "Replying to Maya"},
                 {"t": "outline", "x": 776.0, "y": 240.0, "w": 40.0, "h": 22.0},
                 {"t": "point", "x": 796.0, "y": 251.0}], {"window": "mail"}),
    "thinking": ([{"state": "step", "text": "Thinking"}], {}),
    "answer-short": ([{"state": "answer", "text": "It's 18° and sunny", "hold": 4}], {}),
    "answer-long": ([{"state": "answer", "hold": 9, "text": "Your next meeting is Design review at 3:30 with Priya "
                      "and Tom, in Room 4. The agenda is in the invite."}], {}),
    "answer-more": ([{"state": "answer", "hold": 12, "text": "The 8:14 gets you to Brighton at 9:32. It's direct, "
                      "and it leaves from platform 12. The next one is the 8:44, which changes at Gatwick and gets "
                      "in at 10:05. Both take a railcard. Tickets are cheaper if you buy them before 8, and the "
                      "8:14 is usually quiet in the front carriages."}], {}),
    "question": ([{"state": "question", "text": "Which Sam?", "ref": "t1",
                   "choices": ["Sam Okafor, +1 415 555 0199", "Sam Lee, sam.lee@example.com"]}], {}),
    "yes": ([{"state": "yes", "ref": "1", "title": "Send this email?", "yes": "Send", "no": "Don't Send",
              "rows": [["To", "maya.chen-wetherington.the.third+rides@mail.department.of.very.long.names.example.com"],
                       ["About", "Thursday's ride"]]}], {}),
    "took-over": ([{"state": "took_over"}, {"t": "pose", "pose": "hollow"}, {"t": "point", "x": 700.0, "y": 400.0}],
                  {}),
    "trouble": ([{"state": "trouble", "title": "Can't find Save", "hold": 10,
                  "text": "I couldn't find a Save button here. Point at it, or tell me another way."}], {}),
    "fix": ([{"state": "trouble", "title": "Claude stopped answering.",
              "text": "Your plan's limit resets at 3:00. I can use another AI until then.",
              "buttons": [{"label": "Wait", "do": "say"}, {"label": "Choose Another AI", "do": "say"}]}], {}),
    "stopped": ([{"state": "stopped", "text": "Stopped. Nothing else will happen.", "hold": 2}], {}),
    "off": ([{"state": "off", "text": "Off. Press ⌃⌥Space when you need me.", "hold": 1.6}], {}),
    "send-counting": ([countdown("counting", SEND_WHAT, SEND), {"t": "point", "x": 1249.0, "y": 276.0}],
                      {"window": "send"}),
    "send-paused": ([countdown("paused", SEND_WHAT, SEND, 6.0, heard="hang on, is that the right Maya"),
                     {"t": "point", "x": 1249.0, "y": 276.0}], {"window": "send"}),
    "send-done": ([countdown("done", SEND_WHAT, SEND, 0.0), {"t": "point", "x": 1249.0, "y": 276.0}],
                  {"window": "send"}),
    "send-cancelled": ([countdown("cancelled", SEND_WHAT, SEND, 4.0)], {"window": "send"}),
    "send-reduce-motion": ([countdown("counting", SEND_WHAT, SEND), {"t": "point", "x": 1249.0, "y": 276.0}],
                           {"window": "send", "reduce_motion": True}),
    "pay-counting": ([countdown("counting", PAY_WHAT, ORDER, 6.0), {"t": "point", "x": 679.0, "y": 272.0}],
                     {"window": "pay"}),
    "delete-counting": ([countdown("counting", DELETE_WHAT, DELETE, 8.0), {"t": "point", "x": 727.0, "y": 531.0}],
                        {"window": "delete"}),
    "history": ([{"state": "step", "text": "Opening Calendar"},
                 {"t": "history", "items": [
                     {"said": "what's the weather on Saturday", "reply": "It's 18° and sunny"},
                     {"said": "reply to Maya that Friday at ten works for me", "reply": "Sent to Maya Chen"},
                     {"said": "what's next on my calendar",
                      "reply": "Your next meeting is Design review at 3:30 with Priya and Tom, in Room 4."}]}],
                {"history": True}),
    "drawings": ([{"state": "step", "text": "Round 4 · show your hands"},
                  {"t": "draw", "id": "a", "shape": "label", "x": 420, "y": 470, "w": 110, "h": 110, "text": "Asha"},
                  {"t": "draw", "id": "b", "shape": "label", "x": 760, "y": 480, "w": 110, "h": 110, "text": "Sam"},
                  {"t": "draw", "id": "c", "shape": "circle", "x": 1100, "y": 600, "w": 90, "h": 90,
                   "text": "The front wheel"},
                  {"t": "draw", "id": "d", "shape": "arrow", "x": 300, "y": 760, "w": 30, "h": 20, "from": [180, 700],
                   "text": "Aim for the top"}], {}),
    "teaching": ([{"state": "step", "text": "Step 2 · your turn"},
                  {"t": "teach", "x": 600, "y": 300, "w": 66, "h": 30, "text": "Click Share. I'll wait.", "step": 2}],
                 {"window": "mail"}),
    "float": ([{"state": "step", "text": "Opening Mail"}], {"room": {"desktop_under_camera": True}}),
    "drop": ([{"state": "question", "text": "Which Sam?", "ref": "t1", "choices": ["Sam Okafor, work", "Sam Lee"]}],
             {"room": {"menus_right": 650.0, "status_left": 900.0}}),
    "no-notch": ([{"state": "words", "text": HEARD, "speaking": True, "step": "Opening Mail",
                   "marks": marks(HEARD, ("reply to", "done"), ("Maya that Friday at ten", "now"))}],
                 {"screen": "plain", "room": {"status_left": 1198.0}}),
    "no-notch-full-screen": ([{"state": "step", "text": "Pressing →"}],
                             {"screen": "plain", "room": {"status_left": 1198.0, "menu_bar_shown": False}}),
}


FINDER = ["Finder", "File", "Edit", "View", "Go", "Window", "Help"]
MAIL = ["Mail", "File", "Edit", "View", "Mailbox", "Message", "Format", "Window", "Help"]


def menus_end(menus: list[str]) -> float:
    from .mac_draw import width_of

    return 22.0 + sum(width_of(w, 13.5, 700 if i == 0 else 400) + 19 for i, w in enumerate(menus)) - 19


def desktop(o: Overlay, dark: bool, window: str, menus: list[str]) -> Any:
    """A quiet stand-in desktop: wallpaper, menu bar, camera housing, a window, the Dock."""
    w, h, s = o.w, o.h, Sheet(o.scale)
    s.rect(0, 0, w, h, (0.11, 0.12, 0.17, 1) if dark else (0.87, 0.90, 0.93, 1))
    s.rect(0, h * 0.45, w, h * 0.55, (0.13, 0.11, 0.17, 1) if dark else (0.91, 0.89, 0.86, 1))
    s.rect(0, 0, w, o.menu_h, (1, 1, 1, 0.06) if dark else (1, 1, 1, 0.35))
    ink = (1, 1, 1, 0.86) if dark else (0, 0, 0, 0.86)
    x = 22.0
    for i, word in enumerate(menus):
        x += s.text(word, x, o.menu_h / 2, 13.5, 700 if i == 0 else 400, ink) + 19
    s.text("Wed 16 Dec 9:41", w - 18 - 104, o.menu_h / 2, 13.5, 400, ink)
    if o.notch:
        s.rect(o.notch[0], -12, o.notch[1] - o.notch[0], o.menu_h + 12 - 4, (0, 0, 0, 1), 12)
    page = (0.12, 0.12, 0.13, 1) if dark else (1, 1, 1, 1)
    bar = (0.17, 0.17, 0.18, 1) if dark else (0.97, 0.97, 0.98, 1)
    line = (1, 1, 1, 0.08) if dark else (0, 0, 0, 0.09)
    text = (0.96, 0.96, 0.97, 1) if dark else (0.11, 0.11, 0.12, 1)
    if window in ("mail", "send"):
        s.rect(200, 205, 820, 400, page, 12, line)
        s.rect(200, 205, 820, 30, bar, 12)
        s.text("Inbox", 270, 220, 13, 600, text)
        s.text("Friday plan", 380, 252, 15, 700, text)
        s.rect(776, 240, 40, 22, (0.5, 0.5, 0.5, 0.12), 11)
        s.text("Reply", 782, 251, 12, 400, text)
        if window == "send":
            s.rect(560, 250, 720, 300, page, 12, line)
            s.text("To:  maya.chen@example.com", 590, 300, 13, 400, text)
            s.text("Friday at 10:00 works for me. See you in the studio.", 590, 360, 14, 400, text)
            s.rect(*SEND, (0.04, 0.52, 1.0, 1), 14)
    if window == "pay":
        s.rect(250, 160, 650, 390, page, 12, line)
        s.text("Checkout", 280, 240, 15, 700, text)
        s.rect(*ORDER, (0.11, 0.11, 0.12, 1) if not dark else (1, 1, 1, 1), 13)
        s.text("Place order", 645, 272, 13, 600, (1, 1, 1, 1) if not dark else (0, 0, 0, 1))
    if window == "delete":
        s.rect(260, 170, 520, 390, page, 12, line)
        for i, name in enumerate(["Invoice 0911.pdf", "Invoice 0912.pdf", "Invoice 0913.pdf", "Scan 001.jpg"]):
            s.text(name, 380, 214 + 18 * i, 12, 400, text)
        s.rect(*DELETE, (1.0, 0.23, 0.19, 1), 11)
        s.text("Delete", 708, 531, 12, 600, (1, 1, 1, 1))
    s.rect(w / 2 - 300, h - 70, 600, 62, (1, 1, 1, 0.38) if not dark else (1, 1, 1, 0.08), 22)
    return s.layer(w, h)


def render(o: Overlay, back: Any, path: Path, box: tuple[float, float, float, float] | None, zoom: float) -> None:
    x, y, w, h = box or (0.0, 0.0, o.w, o.h)
    ctx = Quartz.CGBitmapContextCreate(None, int(w * zoom), int(h * zoom), 8, 0,
                                       Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
                                       Quartz.kCGImageAlphaPremultipliedLast)
    Quartz.CGContextScaleCTM(ctx, zoom, zoom)
    Quartz.CGContextTranslateCTM(ctx, -x, -(o.h - y - h))
    back.renderInContext_(ctx)
    o.paper_root.renderInContext_(ctx)
    for piece in (o.right, o.left, o.float_orb, o.card, o.history_piece):
        if piece.shown and piece.layer is not None:
            px, py, _pw, ph = piece.frame
            Quartz.CGContextSaveGState(ctx)
            Quartz.CGContextTranslateCTM(ctx, px, o.h - py - ph)
            piece.layer.renderInContext_(ctx)
            Quartz.CGContextRestoreGState(ctx)
    o.root.renderInContext_(ctx)
    rep = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(ctx))
    rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, None).writeToFile_atomically_(str(path), True)


def detail(o: Overlay) -> tuple[float, float, float, float] | None:
    """The part worth seeing twice the size, apart from the menu bar: the card, the ring, the
    pointer, drawings, tags. None: nothing but the capsule."""
    boxes = [p.frame for p in (o.card, o.history_piece) if p.shown]
    if o._count.get("ring") is not None:
        boxes.append(o._count["ring"].box)
    boxes += [d["box"] for d in o.drawings.values()]
    if o._tag_box:
        boxes.append(o._tag_box)
    if o.out:
        boxes.append((o.pos[0] - 10, o.pos[1] - 10, 40, 40))
    if o.float_orb.shown:
        boxes += [o.float_orb.frame, o.right.frame]
    if o.bar.mode == "drop" and o.right.shown:
        boxes.append(o.right.frame)
    if not boxes:
        return None
    x0 = max(0.0, min(b[0] for b in boxes) - 40)
    y0 = max(0.0, min(b[1] for b in boxes) - 30)
    x1 = min(o.w, max(b[0] + b[2] for b in boxes) + 40)
    y1 = min(o.h, max(b[1] + b[3] for b in boxes) + 30)
    return (x0, y0, x1 - x0, y1 - y0)


def bar_box(o: Overlay) -> tuple[float, float, float, float]:
    """The menu bar round the camera (or the middle of it), as the boards' detail."""
    shown = [p.frame for p in (o.left, o.right) if p.shown] or [((o.w - 400) / 2, 0.0, 400.0, o.menu_h)]
    x0 = max(0.0, min(f[0] for f in shown) - 60)
    x1 = min(o.w, max(f[0] + f[2] for f in shown) + 60)
    return (x0, 0.0, x1 - x0, o.menu_h + 14)


def main(folder: str, names: list[str]) -> int:
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    AppKit.NSApplication.sharedApplication().setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    for name, (msgs, opts) in STATES.items():
        if names and name not in names:
            continue
        for dark in (False, True):
            o = Overlay(look=True)
            look = {"t": "look", "dark": dark, "reduce_motion": bool(opts.get("reduce_motion")), "contrast": False}
            if opts.get("screen"):
                look["screen"] = opts["screen"]
            menus = MAIL if opts.get("window") in ("mail", "send") or opts.get("menus") == "mail" else FINDER
            room = {"menus_right": menus_end(menus), "status_left": o.w - 18 - 104 - 120, **(opts.get("room") or {})}
            look["room"] = room
            o.handle(look)
            for m in msgs:
                o.handle({"t": "strip", "on": True, **m} if "t" not in m else m)
            if opts.get("history"):
                o._show_history()
            back = desktop(o, dark, str(opts.get("window") or ""), menus)
            mode = "dark" if dark else "light"
            render(o, back, out / f"{mode}-{name}.png", None, 1.0)
            render(o, back, out / f"{mode}-{name}-bar-2x.png", bar_box(o), 2.0)
            if (box := detail(o)) is not None:
                render(o, back, out / f"{mode}-{name}-2x.png", box, 2.0)
    print(f"wrote {len(list(out.glob('*.png')))} pictures to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2:]))
