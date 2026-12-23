"""DexterPointer against a fake Dexter-1 server on 127.0.0.1 (no real network, no GPU)."""

from __future__ import annotations

import asyncio
import io

import pytest
from fake_dexter import FakeDexterServer, FakeEncoder, click_rows, move_rows

from tezdive.core.types import Frame, Point
from tezdive.pointer import (
    DexterAuthError,
    DexterBusy,
    DexterPointer,
    DexterTimeout,
    DexterUnavailable,
    DexterViewRefused,
    build_pointer_from_env,
)


def frame(w: int = 1512, h: int = 982, scale: float = 1.0, at: float = 1000.0) -> Frame:
    return Frame(taken_ms=at, width=w, height=h, png=b"png", scale=scale)


def pointer(server: FakeDexterServer, **kw) -> DexterPointer:
    kw.setdefault("encoder", FakeEncoder())
    kw.setdefault("reconnect_backoff_s", 0.01)
    return DexterPointer(server.url, **kw)


def rows_for(gesture: str, x: float = 0.5, y: float = 0.5) -> list[list[float]]:
    up = [x, y, 0.0, 0.0, 0.0]
    down = [x, y, 1.0, 0.0, 0.0]
    return {
        "click": [down, up, up, up],
        "double_click": [down, up, down, up],
        "hold": [down, down, down, down],
        "right_click": [[x, y, 0.0, 1.0, 0.0], up, up, up],
        "scroll_up": [[x, y, 0.0, 0.0, 1.0], up, up, up],
        "scroll_down": [[x, y, 0.0, 0.0, -1.0], up, up, up],
        "move": [up, up, up, up],
        "release": [down, up, up, up],  # what the model sends for "up" while left is held
    }[gesture]


async def test_locate_returns_screen_point_and_follows_protocol(dexter_server):
    async with pointer(dexter_server) as p:
        r = await p.locate("the blue Save button", frame())
    assert r.point == Point(0.5 * 1512, 0.25 * 982)
    assert r.gesture == "click"
    assert r.status == "in_progress"
    assert dexter_server.types() == [
        "config", "view", "warmup", "session_begin", "instruction", "obs", "session_end",
    ]
    instr = dexter_server.received[4]
    assert instr["text"] == "the blue Save button" and instr["frame_id"] == 0
    obs = dexter_server.received[5]
    assert obs["request"] is True
    assert obs["state"] == [0.5, 0.5, 0.0, 0.0, 0.0]  # cursor defaults to the centre
    view = dexter_server.received[1]
    assert view["display"] == view["wanted"] == {"x": 0, "y": 0, "w": 1512, "h": 982}


async def test_retina_frame_converts_with_scale(dexter_server):
    enc = FakeEncoder()
    async with pointer(dexter_server, encoder=enc) as p:
        r = await p.locate("x", frame(756, 491, scale=2.0))
    # display is 1512x982 points; the answer comes back in points, not frame pixels
    assert r.point == Point(756.0, 245.5)
    assert enc.encoded[-1][1].w == 1512


async def test_large_display_uses_centred_capture(dexter_server):
    dexter_server.respond = lambda text, obs, n: (click_rows(0.0, 1.0), "none")
    async with pointer(dexter_server, cursor=lambda: Point(320 + 640, 140 + 200)) as p:
        r = await p.locate("x", frame(1920, 1080))
    assert r.point == Point(320, 140 + 800)
    obs = next(m for m in dexter_server.received if m["type"] == "obs")
    assert obs["state"][:2] == [0.5, 0.25]


async def test_previous_frame_sent_first_with_increasing_frame_ids(dexter_server):
    async with pointer(dexter_server) as p:
        await p.locate("x", frame(at=1200.0), previous=frame(at=1000.0))
    obs = [m for m in dexter_server.received if m["type"] == "obs"]
    assert [o["request"] for o in obs] == [False, True]
    assert obs[0]["frame_id"] == 0 and obs[1]["frame_id"] == 6  # 200 ms at 30 Hz
    assert obs[1]["t"] == pytest.approx(0.2)


@pytest.mark.parametrize(
    "gesture", ["click", "double_click", "hold", "right_click", "scroll_up", "scroll_down", "move"]
)
async def test_gestures_decoded_from_rows(dexter_server, gesture):
    dexter_server.respond = lambda text, obs, n: (rows_for(gesture), "none")
    async with pointer(dexter_server) as p:
        r = await p.locate("x", frame())
    assert r.gesture == gesture


@pytest.mark.parametrize("wire,status", [("complete", "done"), ("impossible", "impossible"), ("none", "in_progress")])
async def test_status_mapping(dexter_server, wire, status):
    dexter_server.respond = lambda text, obs, n: (move_rows(0.1, 0.1), wire)
    async with pointer(dexter_server) as p:
        r = await p.locate("x", frame())
    assert r.status == status


async def test_connection_and_warmup_are_reused(dexter_server):
    async with pointer(dexter_server) as p:
        await p.locate("a", frame())
        await p.locate("b", frame())
        step = p.last_step
    assert dexter_server.connections == 1
    assert dexter_server.types().count("warmup") == 1
    assert dexter_server.types().count("view") == 1
    assert dexter_server.types().count("session_begin") == 2
    assert step is not None and step.inference_ms == 42.0 and step.round_trip_ms >= 0


async def test_reconnects_and_retries_when_server_drops(dexter_server):
    dexter_server.drop_on_request = {0}
    async with pointer(dexter_server) as p:
        r = await p.locate("x", frame())
        assert p.connects == 2
    assert r.gesture == "click"
    assert dexter_server.connections == 2
    assert dexter_server.types().count("warmup") == 2  # re-warmed on the new connection


async def test_key_is_sent_as_bearer(dexter_server):
    dexter_server.key = "s3cret"
    async with pointer(dexter_server, api_key="s3cret") as p:
        assert (await p.locate("x", frame())).gesture == "click"
    with pytest.raises(DexterAuthError):
        async with pointer(dexter_server) as p:
            await p.locate("x", frame())


async def test_busy_server(dexter_server):
    from websockets.asyncio.client import connect

    async with connect(dexter_server.url, proxy=None) as other:  # occupies the server
        from tezdive.pointer import _msgpack

        await other.send(_msgpack.packb({"type": "config", "protocol_version": 106,
                                         "package_version": "x", "platform": "macos", "features": []}))
        await other.recv()
        with pytest.raises(DexterBusy):
            async with pointer(dexter_server, reconnect_attempts=2) as p:
                await p.check()


async def test_unreachable():
    p = DexterPointer("ws://127.0.0.1:9/ws", encoder=FakeEncoder(), reconnect_attempts=1, connect_timeout_s=2)
    with pytest.raises(DexterUnavailable):
        await p.check()


async def test_timeout_then_recovers(dexter_server):
    dexter_server.silent = True
    async with pointer(dexter_server, answer_timeout_s=0.2) as p:
        with pytest.raises(DexterTimeout):
            await p.locate("x", frame())
        dexter_server.silent = False
        r = await p.locate("y", frame())
    assert r.gesture == "click"
    assert dexter_server.types().count("session_end") == 2


async def test_view_refused(dexter_server):
    async with pointer(dexter_server) as p:
        with pytest.raises(DexterViewRefused):
            await p.locate("x", frame(800, 600))


async def test_warm_with_display_size_prewarms(dexter_server):
    async with pointer(dexter_server, display_size=(1280, 800)) as p:
        await p.warm()
        assert p.config is not None and p.config.control_hz == 30
        await p.locate("x", frame(1280, 800))
    assert dexter_server.types()[:3] == ["config", "view", "warmup"]
    assert dexter_server.types().count("warmup") == 1


async def test_warm_without_size_only_connects(dexter_server):
    async with pointer(dexter_server) as p:
        await p.warm()
        assert p.connected
    assert dexter_server.types() == ["config"]


async def test_locate_until_streams_until_click(dexter_server):
    def respond(text, obs, n):
        return (move_rows(0.1 * (n + 1), 0.5), "none") if n < 2 else (click_rows(0.4, 0.5), "none")

    dexter_server.respond = respond
    frames = [frame(at=1000.0), None, frame(at=1300.0)]
    moved: list[Point] = []

    async def next_frame():
        return frames.pop(0) if frames else None

    async def on_step(step):
        moved.append(step.result.point)

    async with pointer(dexter_server) as p:
        r = await p.locate_until("open the menu", next_frame, max_steps=10, on_step=on_step)
    assert r.gesture == "click" and r.point == Point(0.4 * 1512, 0.5 * 982)
    assert moved == [Point(0.1 * 1512, 491), Point(0.2 * 1512, 491)]
    obs = [m for m in dexter_server.received if m["type"] == "obs"]
    assert len(obs) == 3 and all(o["request"] for o in obs)
    fids = [o["frame_id"] for o in obs]
    assert fids == sorted(set(fids))
    # the cursor state follows the last prediction when no cursor source is given
    assert obs[1]["state"][0] == pytest.approx(0.1)
    assert dexter_server.types().count("session_begin") == 1
    assert dexter_server.types()[-1] == "session_end"


async def test_stream_stops_on_done_and_on_max_steps(dexter_server):
    dexter_server.respond = lambda text, obs, n: (move_rows(0.5, 0.5), "complete" if n == 1 else "none")

    async def same():
        return frame()

    async with pointer(dexter_server) as p:
        r = await p.locate_until("x", same, max_steps=10)
        assert r.status == "done"
        assert dexter_server.requests == 2
        dexter_server.respond = lambda text, obs, n: (move_rows(0.5, 0.5), "none")
        r = await p.locate_until("y", same, max_steps=3)
        assert r.status == "in_progress" and dexter_server.requests == 5


async def test_stream_drag_ends_on_release(dexter_server):
    seq = ["hold", "hold", "release"]
    dexter_server.respond = lambda text, obs, n: (rows_for(seq[n], 0.2 + 0.1 * n, 0.5), "none")

    async def same():
        return frame()

    async with pointer(dexter_server) as p:
        steps = [s async for s in p.stream("drag the file to the trash", same, max_steps=10)]
    assert [s.result.gesture for s in steps] == ["hold", "hold", "move"]
    assert steps[-1].releases_hold and steps[-1].terminal
    obs = [m for m in dexter_server.received if m["type"] == "obs"]
    assert [o["state"][2] for o in obs] == [0.0, 1.0, 1.0]  # left reported held after "hold"


async def test_stream_closed_early_ends_session(dexter_server):
    dexter_server.respond = lambda text, obs, n: (move_rows(0.5, 0.5), "none")

    async def same():
        return frame()

    from contextlib import aclosing

    async with pointer(dexter_server) as p:
        async with aclosing(p.stream("x", same, max_steps=10)) as steps:
            async for _ in steps:
                break
        r = await asyncio.wait_for(p.locate("y", frame()), 5)  # lock was released
    assert r.gesture == "move"
    assert dexter_server.types().count("session_end") == 2


async def test_pillow_encoder_end_to_end(dexter_server):
    Image = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    Image.new("RGB", (960, 540), (10, 200, 30)).save(buf, format="PNG")
    f = Frame(taken_ms=1.0, width=960, height=540, png=buf.getvalue(), scale=2.0)  # 1920x1080 pt
    p = DexterPointer(dexter_server.url)  # default PillowEncoder
    try:
        r = await p.locate("x", f)
    finally:
        await p.close()
    assert r.point == Point(320 + 0.5 * 1280, 140 + 0.25 * 800)
    # the fake server decoded the JPEGs and checked they were 1280x800


def test_build_pointer_from_env():
    assert build_pointer_from_env({}) is None
    p = build_pointer_from_env({"TEZDIVE_DEXTER_URL": "ws://gpu:8765/ws", "TEZDIVE_DEXTER_KEY": "k"})
    assert p is not None and p.url == "ws://gpu:8765/ws" and p.api_key == "k"


async def test_blank_instruction_rejected(dexter_server):
    p = pointer(dexter_server)
    with pytest.raises(ValueError):
        await p.locate("  ", frame())
