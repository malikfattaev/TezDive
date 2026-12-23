"""Integration tests for LinuxPlatform under a private Xvfb, against tests/apps/x11_probe.py.

Probe window at (100, 100), 600x400: "OK" (120,120)-(240,160), "Cancel" (260,120)-(380,160),
"Text field" (120,200)-(520,240), all in screen coordinates. Latencies go to the table printed
at the end of the run ("dispatch" = perform() wall time, "app" = action start until the probe
logged the event).
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import signal
import sys
import time
from pathlib import Path

import pytest

from tezdive.core.protocol import parse_line
from tezdive.core.types import Point, now_ms

PROBE = Path(__file__).resolve().parents[2] / "apps" / "x11_probe.py"
pytestmark = pytest.mark.xvfb


async def act(platform, line, latency, snapshot=None):
    action = parse_line(line)
    r = await platform.perform(action, snapshot)
    assert r.ok, r.error
    latency(f"dispatch {action.kind.value}", r.finished_ms - r.started_ms)
    return r


def app_latency(latency, name, r, recs):
    latency(f"app response {name}", recs[-1]["t_ms"] - r.started_ms)


def of(recs, type_):
    return [e for e in recs if e["type"] == type_]


async def test_read_tree_finds_probe(platform, latency):
    t0 = now_ms()
    snap = await platform.read_tree()
    latency("read_tree (x11 fallback)", now_ms() - t0)
    assert snap.window == "TezDive X11 Probe"
    assert snap.app == "X11Probe"
    assert snap.pid and snap.pid > 0
    by_name = {e.name: e for e in snap.elements.values()}
    assert by_name["TezDive X11 Probe"].role == "window"
    ok = by_name["OK"]
    assert ok.role == "other" and ok.parent == by_name["TezDive X11 Probe"].id
    assert (ok.bounds.x, ok.bounds.y, ok.bounds.w, ok.bounds.h) == (120, 120, 120, 40)
    assert "Text field" in by_name and "Cancel" in by_name
    again = await platform.read_tree()
    assert list(again.elements) == list(snap.elements)  # ids stable across reads


async def test_click_lands_at_point(platform, probe, latency):
    m = probe.mark()
    r = await act(platform, "click @180,140", latency)
    recs = probe.wait(lambda r: of(r, "release"), m)
    b = of(recs, "button")
    assert [(e["button"], e["x"], e["y"], e["target"]) for e in b] == [(1, 180, 140, "OK")]
    app_latency(latency, "click", r, b)
    assert r.resolved_point == Point(180, 140)


async def test_click_element_from_tree(platform, probe, latency):
    snap = await platform.read_tree()
    cancel = next(e for e in snap.elements.values() if e.name == "Cancel")
    m = probe.mark()
    await act(platform, f"click #{cancel.id}", latency, snap)
    b = of(probe.wait(lambda r: of(r, "release"), m), "button")
    assert (b[0]["x"], b[0]["y"], b[0]["target"]) == (320, 140, "Cancel")
    r = await platform.perform(parse_line("click #e999"), snap)
    assert not r.ok and "e999" in r.error


async def test_double_and_right_click(platform, probe, latency):
    m = probe.mark()
    await act(platform, "double_click @400,300", latency)
    b = of(probe.wait(lambda r: len(of(r, "release")) == 2, m), "button")
    assert [(e["button"], e["x"], e["y"]) for e in b] == [(1, 400, 300)] * 2
    assert b[1]["time"] - b[0]["time"] < 50  # well inside any double-click interval
    m = probe.mark()
    await act(platform, "right_click @410,310", latency)
    b = of(probe.wait(lambda r: of(r, "release"), m), "button")
    assert [(e["button"], e["x"], e["y"]) for e in b] == [(3, 410, 310)]


async def test_scroll(platform, probe, latency):
    for line, button, n in [("scroll down 3 on @400,300", 5, 3), ("scroll up 2", 4, 2),
                            ("scroll left 1", 6, 1), ("scroll right 1", 7, 1)]:
        m = probe.mark()
        r = await act(platform, line, latency)
        recs = probe.wait(lambda r, n=n: len(of(r, "release")) == n, m)
        b = of(recs, "button")
        assert [e["button"] for e in b] == [button] * n, line
        assert (b[0]["x"], b[0]["y"]) == (400, 300)
    app_latency(latency, "scroll", r, b)


async def test_drag(platform, probe, latency):
    m = probe.mark()
    await act(platform, "drag @150,300 to @450,350", latency)
    recs = probe.wait(lambda r: of(r, "release"), m)
    assert (of(recs, "button")[0]["x"], of(recs, "button")[0]["y"]) == (150, 300)
    assert (of(recs, "release")[0]["x"], of(recs, "release")[0]["y"]) == (450, 350)


async def test_key_combos(platform, probe, latency):
    m = probe.mark()
    r = await act(platform, "key ctrl+shift+t", latency)
    keys = of(probe.wait(lambda r: any(e["text"] == "T" for e in of(r, "key")), m), "key")
    t = next(e for e in keys if e["text"] == "T")
    assert set(t["mods"]) == {"ctrl", "shift"}
    app_latency(latency, "key", r, keys)
    for combo, keysym, mods in [("key enter", "0xff0d", []), ("key escape", "0xff1b", []),
                                ("key alt+f4", "0xffc1", ["alt"]), ("key cmd+c", "0x63", ["ctrl"]),
                                ("key ctrl++", "0x2b", ["ctrl", "shift"])]:
        m = probe.mark()
        await act(platform, combo, latency)
        keys = of(probe.wait(lambda r, k=keysym: any(e["keysym"] == k for e in of(r, "key")), m), "key")
        hit = next(e for e in keys if e["keysym"] == keysym)
        assert sorted(hit["mods"]) == sorted(mods), combo


def typed(recs):
    return "".join(e["text"] for e in of(recs, "key") if not set(e["mods"]) & {"ctrl", "alt", "super"})


@pytest.mark.parametrize("text", ["Hello, World! 123 ~_+{}", "héllo ₹", "naïve café – 東京 😀"])
async def test_type_text(platform, probe, latency, text):
    snap = await platform.read_tree()
    field = next(e for e in snap.elements.values() if e.name == "Text field")
    m = probe.mark()
    r = await act(platform, f'type "{text}" into #{field.id}', latency, snap)
    recs = probe.wait(lambda r: typed(r) == text, m)
    assert of(recs, "button")[0]["target"] == "Text field"  # "into" clicked the field first
    latency(f"type per char ({'ascii' if text.isascii() else 'unicode'})",
            (r.finished_ms - r.started_ms) / len(text))
    app_latency(latency, "type", r, recs)


async def test_type_more_unmapped_chars_than_spare_keycodes(platform, probe, latency):
    text = "αβγδεζηθικλμνξοπρστυφχψω ΑΒΓΔ"  # 28 distinct unmapped chars > ~18 spare keycodes
    m = probe.mark()
    r = await act(platform, f'type "{text}"', latency)
    probe.wait(lambda r: typed(r) == text, m)
    latency("type 29 chars, needs remap batches", r.finished_ms - r.started_ms)


async def test_capture_frame_change_detection(platform, probe, latency):
    platform._cap.reset()
    t0 = now_ms()
    f = await platform.capture_frame(max_width=1280)
    latency("capture_frame first call after start()", now_ms() - t0)
    assert f is not None and (f.width, f.height, f.scale) == (1280, 800, 1.0)
    assert f.png.startswith(b"\x89PNG")
    for _ in range(3):
        platform._cap.reset()
        t0 = now_ms()
        assert await platform.capture_frame(max_width=1280) is not None
        latency("capture_frame changed (1280 px, PNG)", now_ms() - t0)
        for k, v in platform._cap.last_timings.items():
            latency(f"  capture part: {k}", v)
    for _ in range(3):
        t0 = now_ms()
        assert await platform.capture_frame() is None
        latency("capture_frame unchanged (returns None)", now_ms() - t0)
    m = probe.mark()
    await act(platform, "click @180,140", latency)  # toggles the OK button colour
    probe.wait(lambda r: of(r, "release"), m)
    t0 = now_ms()
    deadline = time.monotonic() + 3
    f = None
    while f is None and time.monotonic() < deadline:
        f = await platform.capture_frame(max_width=640)
    assert f is not None, "button colour change not detected"
    latency("click -> changed frame captured", now_ms() - t0)
    assert (f.width, f.height, f.scale) == (640, 400, 2.0)
    assert 0.002 < f.changed_fraction < 0.05


async def test_element_at(platform):
    snap = await platform.read_tree()
    by_name = {e.name: e.id for e in snap.elements.values()}
    assert await platform.element_at(Point(130, 130)) == by_name["OK"]
    assert await platform.element_at(Point(110, 110)) == by_name["TezDive X11 Probe"]
    assert await platform.element_at(Point(5, 5)) is None


def _human():
    """A separate X client injecting input: stands in for a person (or a VNC viewer)."""
    from Xlib import X, display

    d = display.Display(os.environ["DISPLAY"])

    def send(*events):
        for ev in events:
            d.xtest_fake_input(*ev[:2], **({"x": ev[2], "y": ev[3]} if len(ev) > 2 else {}))
        d.sync()

    return d, send, X


async def _collect(platform):
    got = []

    async def run():
        async for ev in platform.user_input():
            got.append(ev)

    task = asyncio.create_task(run())
    await asyncio.sleep(0)  # let it subscribe
    return got, task


async def _until(cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.005)
    return True


async def test_user_input_ignores_own_actions_and_sees_human(platform, probe, latency):
    assert platform.input_backend == "record"
    got, task = await _collect(platform)
    try:
        watcher = platform._watcher
        dropped0 = watcher.dropped
        for line in ["click @600,450", "double_click @610,450", "right_click @620,450",
                     "scroll down 2", "key ctrl+shift+t", 'type "aé₹ Z"', "move @50,50"]:
            await act(platform, line, latency)
        # condition, not sleep: every event we injected has come back through RECORD
        assert await _until(lambda: platform.ledger.pending() == 0)
        assert watcher.dropped - dropped0 > 20
        assert got == [], got

        d, send, X = _human()
        t0 = now_ms()
        send((X.MotionNotify, 0, 700, 500))
        assert await _until(lambda: len(got) >= 1)
        latency("human input -> UserInputEvent", now_ms() - t0)
        send((X.KeyPress, d.keysym_to_keycode(0xFF1B)), (X.KeyRelease, d.keysym_to_keycode(0xFF1B)))
        send((X.ButtonPress, 1), (X.ButtonRelease, 1))
        assert await _until(lambda: [e.kind for e in got][-2:] == ["key", "mouse"])
        assert got[0].kind == "mouse"
        assert any(e.kind == "key" and e.key == "escape" for e in got)
        d.close()
    finally:
        task.cancel()


async def test_user_input_poll_fallback(xvfb, probe, latency):
    from tezdive.platforms.linux import LinuxPlatform

    plat = LinuxPlatform(xvfb, input_watch="poll")
    await plat.start()
    try:
        assert plat.input_backend == "poll"
        got, task = await _collect(plat)
        await act(plat, "click @620,460", latency)
        await act(plat, 'type "x"', latency)
        await asyncio.sleep(0.15)  # several poll periods: nothing may be reported
        assert got == []
        await asyncio.sleep(plat._watcher.quiet_ms / 1000)
        d, send, X = _human()
        t0 = now_ms()
        send((X.MotionNotify, 0, 10, 700))
        assert await _until(lambda: len(got) >= 1)
        latency("human input -> UserInputEvent (poll)", now_ms() - t0)
        assert got[0].kind == "mouse"
        d.close()
        task.cancel()
    finally:
        await plat.stop()


async def test_open(platform, probe, launch_probe, tmp_path, latency):
    # focus an existing window by WM_CLASS / title
    r = await platform.perform(parse_line('open "x11probe"'))
    assert r.ok, r.error
    # launch a command line
    log = tmp_path / "second.jsonl"
    cmd = shlex.join([sys.executable, str(PROBE), str(log), "--x", "760", "--y", "380"])
    t0 = now_ms()
    r = await platform.perform(parse_line(f"open {json.dumps(cmd)}"))
    assert r.ok, r.error
    ready = type(probe)(log).wait(lambda r: of(r, "ready"), timeout=10)
    latency("open command -> window ready", now_ms() - t0)
    os.kill(of(ready, "ready")[0]["pid"], signal.SIGTERM)
    r = await platform.perform(parse_line('open "no-such-app-zzz"'))
    assert not r.ok and "no-such-app-zzz" in r.error


async def test_second_probe_and_focus(platform, launch_probe, tmp_path):
    """A second window: read_tree follows the input focus."""
    proc, _plog = launch_probe(tmp_path / "p2.jsonl", x=700, y=120)
    try:
        snap = await platform.read_tree()
        win = next(e for e in snap.elements.values() if e.role == "window")
        assert (win.bounds.x, win.bounds.y) == (700, 120)
    finally:
        proc.terminate()
        proc.wait(5)
    # focus back to the session probe for the other tests
    r = await platform.perform(parse_line('open "TezDive X11 Probe"'))
    assert r.ok
