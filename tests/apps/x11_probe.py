#!/usr/bin/env python3
"""A tiny X11 test app (python-xlib only, no toolkit) used to check that synthetic input lands.

    python tests/apps/x11_probe.py LOG.jsonl [--x 100 --y 100]

Opens a 600x400 window titled "TezDive X11 Probe" (WM_CLASS x11_probe/X11Probe) with three
named child windows drawn as filled rectangles:

    "OK" button      at window (20, 20)  120x40, blue  (toggles to green when clicked)
    "Cancel" button  at window (160, 20) 120x40, red   (toggles to green when clicked)
    "Text field"     at window (20, 100) 400x40, white (shows typed text if a font exists)

Each ButtonPress / ButtonRelease / KeyPress is appended to LOG as one JSON line, flushed immediately:

    {"type": "button", "button": 1, "x": root_x, "y": root_y, "wx": .., "wy": .., "target": "OK", ...}
    {"type": "release", "button": 1, "x": root_x, "y": root_y, ...}
    {"type": "key", "keycode": 38, "keysym": "0x61", "text": "a", "mods": ["ctrl"], "buffer": "..."}

plus {"type": "ready"} once the window is mapped, focused and exposed. "t_ms" is
CLOCK_MONOTONIC in ms (same clock as tezdive.core.types.now_ms) for latency measurements.
"""
# ruff: noqa: BLE001 - test harness: any failure to open X/fonts just means skip/fallback


from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time

from Xlib import XK, X, Xatom, display

BUTTONS = [("OK", 20, 20, 120, 40, 0x2050C0), ("Cancel", 160, 20, 120, 40, 0xC03030)]
FIELD = ("Text field", 20, 100, 400, 40, 0xFFFFFF)
TOGGLED = 0x30B040
MODS = [(X.ShiftMask, "shift"), (X.ControlMask, "ctrl"), (X.Mod1Mask, "alt"), (X.Mod4Mask, "super")]


def keysym_to_text(ks: int) -> str:
    if 0x20 <= ks <= 0x7E or 0xA0 <= ks <= 0xFF:
        return chr(ks)
    if ks & 0xFF000000 == 0x01000000:
        return chr(ks & 0xFFFFFF)
    if ks in (0xFF0D, 0xFF8D):
        return "\n"
    if ks == 0xFF09:
        return "\t"
    return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("--x", type=int, default=100)
    ap.add_argument("--y", type=int, default=100)
    args = ap.parse_args()
    out = open(args.log, "a", buffering=1, encoding="utf-8")  # noqa: SIM115 - lives until exit

    def log(**rec) -> None:
        rec["t_ms"] = time.monotonic() * 1000.0
        out.write(json.dumps(rec, ensure_ascii=False) + "\n")
        out.flush()

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    d = display.Display()
    screen = d.screen()
    root = screen.root
    win = root.create_window(
        args.x, args.y, 600, 400, 0, screen.root_depth, X.InputOutput, X.CopyFromParent,
        background_pixel=0xD8D8D8,
        event_mask=(X.ExposureMask | X.ButtonPressMask | X.ButtonReleaseMask | X.KeyPressMask
                    | X.StructureNotifyMask),
    )
    title = "TezDive X11 Probe"
    win.set_wm_name(title)
    win.change_property(d.intern_atom("_NET_WM_NAME"), d.intern_atom("UTF8_STRING"), 8,
                        title.encode())
    win.set_wm_class("x11_probe", "X11Probe")
    win.change_property(d.intern_atom("_NET_WM_PID"), Xatom.CARDINAL, 32, [os.getpid()])

    children = {}
    colors = {}
    for name, x, y, w, h, color in BUTTONS + [FIELD]:
        c = win.create_window(x, y, w, h, 0, screen.root_depth, X.InputOutput, X.CopyFromParent,
                              background_pixel=color, event_mask=X.ExposureMask)
        c.set_wm_name(name)
        children[c.id] = (c, name)
        colors[c.id] = color
    field_win = next(c for c, n in children.values() if n == "Text field")
    try:
        font = d.open_font("fixed")
        gc = field_win.create_gc(foreground=0x000000, background=0xFFFFFF, font=font)
    except Exception:
        gc = None
    win.map_sub_windows()
    win.map()
    d.sync()

    buffer = ""
    mapped = exposed = ready = False
    while True:
        ev = d.next_event()
        if ev.type == X.MappingNotify:
            d.refresh_keyboard_mapping(ev)
        elif ev.type == X.MapNotify and ev.window.id == win.id:
            mapped = True
            win.set_input_focus(X.RevertToParent, X.CurrentTime)
            d.sync()
        elif ev.type == X.Expose:
            exposed = True
            if gc is not None and ev.window.id == field_win.id:
                field_win.clear_area()
                field_win.draw_text(gc, 6, 25, buffer[-60:].encode("latin-1", "replace"))
        elif ev.type == X.ButtonPress:
            target = children.get(ev.child.id, (None, None))[1] if ev.child else None
            log(type="button", button=ev.detail, x=ev.root_x, y=ev.root_y, wx=ev.event_x,
                wy=ev.event_y, target=target, time=ev.time)
            if ev.detail == 1 and target in ("OK", "Cancel"):
                c = children[ev.child.id][0]
                orig = next(col for n, *_r, col in BUTTONS if n == target)
                colors[c.id] = TOGGLED if colors[c.id] == orig else orig
                c.change_attributes(background_pixel=colors[c.id])
                c.clear_area()
            win.set_input_focus(X.RevertToParent, X.CurrentTime)
            d.flush()
        elif ev.type == X.ButtonRelease:
            log(type="release", button=ev.detail, x=ev.root_x, y=ev.root_y, time=ev.time)
        elif ev.type == X.KeyPress:
            shifted = bool(ev.state & X.ShiftMask)
            ks = d.keycode_to_keysym(ev.detail, 1 if shifted else 0)
            if not ks:
                ks = d.keycode_to_keysym(ev.detail, 0)
            text = keysym_to_text(ks)
            mods = [n for m, n in MODS if ev.state & m]
            if ks == 0xFF08:
                buffer = buffer[:-1]
            elif text and not set(mods) & {"ctrl", "alt", "super"}:
                buffer += text
            log(type="key", keycode=ev.detail, keysym=hex(ks), name=XK.keysym_to_string(ks) or "",
                text=text, mods=mods, buffer=buffer, time=ev.time)
            if gc is not None:
                field_win.clear_area()
                field_win.draw_text(gc, 6, 25, buffer[-60:].encode("latin-1", "replace"))
                d.flush()
        if mapped and exposed and not ready:
            ready = True
            log(type="ready", pid=os.getpid(), window=win.id, x=args.x, y=args.y, w=600, h=400)


if __name__ == "__main__":
    main()
