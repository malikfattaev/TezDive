"""On the Mac: a long address among the choices of a question, and a countdown's whole file
list, are wrapped on the card, never cut; the card's buttons sit where they are drawn."""

from __future__ import annotations

import importlib.util
import subprocess
import sys

import pytest

# in its own process: other tests check that nothing has imported the Mac's drawing code
DRAW = """
from tezdive.overlay.mac.window import Overlay
from tezdive.overlay.mac import draw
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
from tezdive.overlay.mac.window import Overlay
o = Overlay(look=True)
o.handle({"t": "strip", "on": True, "state": "listening"})
assert o.on
o.handle({"t": "history", "items": ["Открыл заметки", "Готово"]})
o._show_history()
assert o.history_piece.shown
o.history_piece.hide()
o.handle({"t": "strip", "on": False, "state": "off", "text": "Off.", "hold": 1.6})
assert not o.on
o._expire(o._token)  # the goodbye's time is up
assert o.msg["state"] == "none" and not (o.right.shown or o.float_orb.shown)
print("ok")
"""


def test_after_off_the_goodbye_leaves_nothing_in_the_menu_bar():
    """16 Dec: the 'Off' goodbye switched the capsule back on, and its end left the orb breathing."""
    if importlib.util.find_spec("AppKit") is None:
        pytest.skip("needs the Mac's AppKit")
    done = subprocess.run([sys.executable, "-c", OFF], check=False, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "ok" in done.stdout, done.stderr[-2000:]
