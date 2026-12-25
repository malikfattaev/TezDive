"""Live macOS tests: run by a human on a Mac, never in CI.

    pytest -m macos tests/platforms/macos -s

Needs Accessibility, Screen Recording and Input Monitoring for the terminal running pytest.
Opens TextEdit, types into a new document and closes it without saving. Don't touch the mouse
or keyboard while it runs (test_own_events_not_reported checks that our events are filtered).
"""

from __future__ import annotations

import asyncio
import subprocess
import time

import pytest

from vocenna.core.protocol import parse_line
from vocenna.core.types import now_ms

pytestmark = pytest.mark.macos


def osascript(script: str) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
    return r.stdout.strip()


@pytest.fixture
async def mac():
    from vocenna.platforms.macos import MacPlatform

    p = MacPlatform()
    await p.start()
    yield p
    await p.stop()


@pytest.fixture
async def textedit(mac):
    osascript('tell application "TextEdit" to activate')
    osascript('tell application "TextEdit" to make new document')
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snap = await mac.read_tree()
        if snap.app == "TextEdit" and _text_area(snap) is not None:
            break
        await asyncio.sleep(0.05)
    yield mac
    osascript('tell application "TextEdit" to close every document saving no')


def _text_area(snap):
    return next((e for e in snap.elements.values()
                 if e.role == "textfield" and e.extra.get("ax_role") == "AXTextArea"), None)


def test_constants_match_quartz():
    import ApplicationServices as hs
    import Quartz as Q

    from vocenna.platforms.macos import constants as C

    names = [n for n in dir(C) if n.startswith("kCG")]
    mismatched = {n: (getattr(C, n), getattr(Q, n)) for n in names
                  if hasattr(Q, n) and int(getattr(Q, n)) != getattr(C, n)}
    assert not mismatched
    for n in [n for n in dir(C) if n.startswith("kAX")]:
        if hasattr(hs, n):
            assert int(getattr(hs, n)) == getattr(C, n), n


async def test_permissions_and_screen_size(mac):
    w, h = mac.screen_size()
    assert w > 0 and h > 0


async def test_read_tree_type_and_verify(textedit):
    p = textedit
    t0 = now_ms()
    snap = await p.read_tree()
    print(f"\nread_tree: {now_ms() - t0:.1f} ms, {len(snap.elements)} elements")
    assert snap.app == "TextEdit" and snap.pid
    area = _text_area(snap)
    assert area is not None and area.bounds is not None

    t0 = now_ms()
    r = await p.perform(parse_line(f'type "hello vocenna" into #{area.id}'), snap)
    print(f"type into: {now_ms() - t0:.1f} ms")
    assert r.ok, r.error
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        snap2 = await p.read_tree()
        if "hello vocenna" in (snap2.elements.get(area.id).value if area.id in snap2.elements else ""):
            break
        await asyncio.sleep(0.02)
    assert snap2.elements[area.id].value.startswith("hello vocenna")  # same id across reads

    # key combos: select all + delete clears the document
    assert (await p.perform(parse_line("key cmd+a"), snap2)).ok
    assert (await p.perform(parse_line("key backspace"), snap2)).ok
    await asyncio.sleep(0.2)
    assert (await p.read_tree()).elements[area.id].value == ""

    # newline and unicode typing
    assert (await p.perform(parse_line('type "a\\nGrüße \U0001F600"'), snap2)).ok
    await asyncio.sleep(0.2)
    assert (await p.read_tree()).elements[area.id].value == "a\nGrüße \U0001F600"


async def test_set_value_mode(textedit):
    p = textedit
    p.type_mode = "set_value"
    snap = await p.read_tree()
    area = _text_area(snap)
    assert (await p.perform(parse_line(f'type "set directly" into #{area.id}'), snap)).ok
    assert (await p.read_tree()).elements[area.id].value == "set directly"


async def test_element_at_and_stable_ids(textedit):
    p = textedit
    s1 = await p.read_tree()
    s2 = await p.read_tree()
    assert list(s1.elements) == list(s2.elements)
    area = _text_area(s2)
    assert await p.element_at(area.bounds.center) == area.id


async def test_capture_frame(mac):
    t0 = now_ms()
    f = await mac.capture_frame(max_width=1280, min_change=0.002)
    print(f"\ncapture: {now_ms() - t0:.1f} ms via {mac.capture.backend}")
    assert f is not None and f.png[:8] == b"\x89PNG\r\n\x1a\n" and f.width <= 1280
    w, _ = mac.screen_size()
    assert f.width * f.scale == pytest.approx(w, rel=0.01)
    t0 = now_ms()
    again = await mac.capture_frame(max_width=1280, min_change=0.002)
    print(f"unchanged capture: {now_ms() - t0:.1f} ms -> {'None' if again is None else 'frame'}")
    assert again is None  # nothing moved (keep hands off; a clock tick may change pixels)


async def test_own_events_not_reported(textedit):
    p = textedit
    got = []

    async def consume():
        async for ev in p.user_input():
            got.append(ev)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.3)  # tap running
    snap = await p.read_tree()
    area = _text_area(snap)
    await p.perform(parse_line(f"click #{area.id}"), snap)
    await p.perform(parse_line('type "x"'), snap)
    await p.perform(parse_line("scroll down 2"), snap)
    await asyncio.sleep(0.3)
    task.cancel()
    assert got == [], f"our own events leaked into user_input: {got}"


async def test_open_app_and_url(mac):
    r = await mac.perform(parse_line('open "TextEdit"'))
    assert r.ok, r.error
    assert (await mac.read_tree()).app == "TextEdit"


async def test_frontmost_follows_app_switches(mac):
    # Regression (2026-12-15): NSWorkspace.frontmostApplication() is frozen at process start
    # in a process with no main run loop, so the tree kept naming the app that was in front
    # when Vocenna started. Switch twice inside one process to catch it.
    for app in ("Finder", "TextEdit", "Finder"):
        r = await mac.perform(parse_line(f'open "{app}"'))
        assert r.ok, r.error
        assert (await mac.read_tree()).app == app
