"""On the Mac: a long address among the choices of a question, and a countdown's whole file
list, are wrapped on the card, never cut; the card's buttons sit where they are drawn."""

from __future__ import annotations

import importlib.util
import subprocess
import sys

import pytest

# in its own process: other tests check that nothing has imported the Mac's drawing code
DRAW = """
from vocenna.overlay.mac.window import Overlay
from vocenna.overlay.mac import draw
wrote = []
real = draw.Sheet.text
def text(self, t, *a, **k):
    wrote.append(t)
    return real(self, t, *a, **k)
draw.Sheet.text = text
o = Overlay(look=True)
long = "priya.raghunathan-venkatasubramanian.accounts@a-very-long-subdomain.example-company.co.in"
o.handle({"t": "strip", "on": True, "state": "question", "ref": "t1", "text": "Which one?",
          "choices": [f"Priya, {long}", "Sam"]})
assert "".join(wrote).count(long) == 1 and not any("\\u2026" in w for w in wrote), wrote
assert o.card.shown and o.card.frame[2] == 400
first, second = (b for _s, b in o.card.buttons) if o.card.buttons else (None, None)
files = ", ".join(f"Scan {i:03}.jpg" for i in range(40))
wrote.clear()
o.handle({"t": "strip", "on": True, "state": "countdown", "phase": "counting", "ref": "t2", "left": 9, "total": 10,
          "what": "Delete 40 files for good\\n" + files, "target": [700, 500, 60, 22]})
assert "".join(wrote).replace(" ", "").count(files.replace(" ", "")) == 1, wrote
x, y, w, h = o.card.frame
assert y + h <= 500 - 5 - 12 + 0.5 or y >= 522  # above the ring, or below it
"""


@pytest.mark.skipif(sys.platform != "darwin" or not importlib.util.find_spec("AppKit"), reason="draws with AppKit")
def test_long_addresses_and_file_lists_are_shown_whole():
    done = subprocess.run([sys.executable, "-c", DRAW], check=False, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


OFF = """
from vocenna.overlay.mac.window import Overlay
o = Overlay(look=True)
o.handle({"t": "strip", "on": True, "state": "listening"})
assert o.on
o.handle({"t": "strip", "on": False, "state": "off", "text": "Off.", "hold": 1.6})
assert not o.on
o._expire(("off", None, None, None))  # the goodbye's time is up
assert o.msg["state"] == "none" and not (o.pill.shown)
print("ok")
"""


HOVER = """
from vocenna.overlay.mac import window
later = []
window.AppHelper.callLater = lambda seconds, what, *args: later.append((seconds, what, args))
o = window.Overlay(look=True)
over = [False]
o._mouse_on = lambda piece, margin=0.0: over[0] and piece.shown
for n, msg in enumerate((
        {"state": "answer", "text": "Short"},
        {"state": "answer", "text": "long " * 30},
        {"state": "question", "text": "Which one?", "choices": ["A", "B"], "ref": "t1"},
        {"state": "trouble", "title": "No", "text": "x", "buttons": [{"label": "Try again", "do": "say"}]})):
    msg = {"t": "strip", "on": True, "n": n, "hold": 3.0, **msg}
    shown = lambda: o.pill.shown or o.card.shown
    later.clear()
    o.handle(msg)
    (seconds, expire, args), = [x for x in later if x[1] == o._expire]
    assert seconds == 3.0 and shown()
    over[0] = True
    later.clear()
    expire(*args)
    assert shown() and later[0][1] == o._expire, msg  # under the mouse it stays
    over[0] = False
    later[0][1](*later[0][2])
    assert not shown(), msg
    o.handle({**msg, "on": False})
    assert not shown() and not o.on, msg  # and does not come back
print("ok")
"""


def test_a_text_goes_by_itself_but_not_from_under_the_mouse():
    if importlib.util.find_spec("AppKit") is None:
        pytest.skip("needs the Mac's AppKit")
    done = subprocess.run([sys.executable, "-c", HOVER], check=False, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "ok" in done.stdout, done.stderr[-2000:]


def test_after_off_the_goodbye_leaves_nothing_in_the_menu_bar():
    """16 Dec: the 'Off' goodbye switched the capsule back on, and its end left the orb breathing."""
    if importlib.util.find_spec("AppKit") is None:
        pytest.skip("needs the Mac's AppKit")
    done = subprocess.run([sys.executable, "-c", OFF], check=False, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "ok" in done.stdout, done.stderr[-2000:]
