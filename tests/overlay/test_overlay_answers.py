"""On the Mac: whatever TezDive says is just over its flower, wherever its own things or its pointer are,
and a long answer opens in full at a click."""

from __future__ import annotations

import importlib.util
import subprocess
import sys

import pytest

# in its own process: other tests check that nothing has imported the Mac's drawing code
START = """
from tezdive.overlay.mac import draw, window
from tezdive.overlay.place import over
window.AppHelper.callLater = lambda *a: None
wrote = []
real = draw.Sheet.text
def text(self, t, *a, **k):
    wrote.append(t)
    return real(self, t, *a, **k)
draw.Sheet.text = text
o = window.Overlay(look=True)
words = [f"w{i}" for i in range(120)]
long = {"t": "strip", "on": True, "state": "answer", "text": " ".join(words), "hold": 3.0}
def over_the_flower(piece):
    x, y, w, h = piece.frame
    return piece.shown and (x, y) == over(w, h, o.flower.frame, o.visible)[:2]
"""

PLACE = START + """
said = ({"state": "answer", "text": "Short"}, long,
        {"state": "question", "text": "Which one?", "choices": ["A", "B"], "ref": "t1"},
        {"state": "yes", "ref": "1", "title": "Send this email?", "yes": "Send it", "no": "Don't send", "rows": [["To", "a@example.com"]]},
        {"state": "trouble", "title": "No", "text": "x", "buttons": [{"label": "Try again", "do": "say"}]})
for n, msg in enumerate(said):
    msg = {"t": "strip", "on": True, "hold": 3.0, **msg}
    piece = o.pill if n == 0 else o.card
    o.handle({**msg, "n": n})
    assert over_the_flower(piece), (msg["state"], piece.frame)
    # its own outline, drawing and pointer lie where it speaks: the next thing is said there all the same
    x, y, w, h = piece.frame
    o.handle({"t": "outline", "x": x + 10, "y": y + 10, "w": 60, "h": 20})
    o.handle({"t": "draw", "id": "a", "shape": "circle", "x": x, "y": y, "w": 80, "h": 80, "text": "Here"})
    o.handle({"t": "point", "x": x + w / 2, "y": y + h / 2})
    assert piece.frame == (x, y, w, h), msg["state"]
    o.handle({**msg, "n": 100 + n})
    assert over_the_flower(piece), (msg["state"], piece.frame)
    o.handle({"t": "draw_clear"})
print("ok")
"""

MORE = START + """
more = "\\u2026 more"
def buttons():
    found = [spec for spec, _box in o._card_layer(o.card_spec, unfolded=o._card_key == o._unfolded)[3]]
    wrote.clear()
    return found
def shown():
    return set(" ".join(wrote).split())
o._own_click = lambda: False
o.handle({**long, "n": 1})
assert more in wrote and not set(words) <= shown(), wrote
folded = o.card.frame
(press,) = buttons()
assert press["do"] == "more"
o._shown_at = -10.0  # (its buttons are dead for a moment after it comes up)
o._pressed(press)
assert set(words) <= shown() and more not in wrote, wrote  # all of it
assert o.card.frame[3] > folded[3] and over_the_flower(o.card) and not buttons()
tall = o.card.frame
o.handle({**long, "n": 1})  # the strip says the same again: it stays open
assert o.card.frame == tall
o.handle({**long, "n": 2})  # the next one is short again
assert o.card.frame[3] == folded[3] and len(buttons()) == 1
o.handle({"t": "strip", "on": True, "state": "answer", "n": 3, "hold": 3.0, "text": " ".join(words[:30])})
assert o.card.shown and not buttons()  # nothing to open in what is shown whole
print("ok")
"""


@pytest.mark.parametrize("script", [PLACE, MORE], ids=["place", "more"])
def test_answers_are_over_the_flower_and_long_ones_open(script):
    if sys.platform != "darwin" or importlib.util.find_spec("AppKit") is None:
        pytest.skip("draws with AppKit")
    done = subprocess.run([sys.executable, "-c", script], check=False, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "ok" in done.stdout, done.stderr[-2000:]
