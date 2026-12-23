"""DexterProtocol, the msgpack fallback codec and StaticPointer (no sockets)."""

from __future__ import annotations

import pytest

from tezdive.core.interfaces import PointerResult
from tezdive.core.types import Frame, Point
from tezdive.pointer import (
    CaptureRect,
    DexterProtocol,
    DexterProtocolError,
    StaticPointer,
    _msgpack,
)
from tezdive.pointer.protocol import ServerConfig, ServerMessage


def _roundtrip(obj):
    out = bytearray()
    _msgpack._pack(obj, out)
    value, end = _msgpack._unpack(memoryview(bytes(out)), 0)
    assert end == len(out)
    return value


@pytest.mark.parametrize(
    "obj",
    [
        None, True, False, 0, 127, 128, 255, 256, 65536, 2**33, -1, -32, -33, -200, -40000, -2**40,
        0.5, -1.25e9, "", "hi", "x" * 40, "y" * 300, "z" * 70000, b"", b"\x00" * 300, b"j" * 70000,
        [], [1, "a", None], list(range(20)), {"type": "obs", "state": [0.5, 0.25, 0.0, 0.0, 0.0]},
        {str(i): i for i in range(20)},
    ],
)
def test_msgpack_fallback_roundtrip(obj):
    assert _roundtrip(obj) == obj


def test_msgpack_fallback_known_bytes():
    # spec examples: fixmap{"a": fixint 1}, bin8, str8
    out = bytearray()
    _msgpack._pack({"a": 1}, out)
    assert bytes(out) == b"\x81\xa1a\x01"
    out = bytearray()
    _msgpack._pack(b"ab", out)
    assert bytes(out) == b"\xc4\x02ab"
    out = bytearray()
    _msgpack._pack(1.5, out)
    assert bytes(out) == b"\xcb\x3f\xf8\x00\x00\x00\x00\x00\x00"


def test_msgpack_rejects_garbage():
    with pytest.raises(_msgpack.MsgpackError):
        _msgpack._unpack(memoryview(b"\xc1"), 0)
    with pytest.raises(_msgpack.MsgpackError):
        _msgpack._unpack(memoryview(b"\xa5ab"), 0)


def test_decode_rejects_text_frames_and_unknown_types():
    proto = DexterProtocol()
    with pytest.raises(DexterProtocolError):
        proto.decode("text")
    with pytest.raises(DexterProtocolError):
        proto.decode(_msgpack.packb({"type": "obs"}))  # a client message
    with pytest.raises(DexterProtocolError):
        proto.decode(_msgpack.packb([1, 2]))


def test_encoded_obs_matches_reference_schema():
    proto = DexterProtocol()
    raw = _msgpack.unpackb(proto.obs("s1", b"jpg", (0.5, 0.5, 0.0, 0.0, 0.0), 3, 0.1, True))
    assert raw == {
        "type": "obs", "session_id": "s1", "frame": b"jpg", "state": [0.5, 0.5, 0.0, 0.0, 0.0],
        "frame_id": 3, "t": 0.1, "request": True,
    }
    cfg = _msgpack.unpackb(proto.config("tezdive", "windows"))
    assert cfg == {"type": "config", "protocol_version": 106, "package_version": "tezdive",
                   "platform": "macos", "features": []}
    with pytest.raises(ValueError):
        proto.session_begin("bad id!")


def _server_config(**over):
    fields = {
        "protocol_version": 106, "control_hz": 30,
        "image_schedule": {"request_stride": 4, "images_per_request": 1, "image_stride": 6,
                           "image_on_every_capture": True},
        "play": {"button_threshold": 0.5, "cursor_deadzone": 0.0, "scroll_threshold": 0.5,
                 "scroll_gain": 1.0},
        "combine": {"name": "play_steps", "numbers": {}}, "allowed_features": [],
    }
    fields.update(over)
    return ServerMessage("server_config", fields)


def test_server_config_parsing_and_checks():
    proto = DexterProtocol()
    cfg = proto.server_config(_server_config(model="dexter-1-0.8b"))
    assert cfg.control_hz == 30 and cfg.model == "dexter-1-0.8b"
    proto.require_step_model(cfg)
    with pytest.raises(DexterProtocolError, match="protocol"):
        proto.server_config(_server_config(protocol_version=105))
    with pytest.raises(DexterProtocolError):
        proto.server_config(_server_config(play={}))
    with pytest.raises(DexterProtocolError):
        proto.require_step_model(proto.server_config(_server_config(combine={"name": "replace", "numbers": {}})))


def test_capture_rect_conversions():
    cap = CaptureRect(320, 140, 1280, 800)
    assert cap.from_norm(0.5, 0.5) == Point(960, 540)
    assert cap.from_norm(1.5, -1) == Point(1600, 140)  # clamped
    assert cap.to_norm(Point(0, 0)) == (0.0, 0.0)
    with pytest.raises(DexterProtocolError):
        CaptureRect.from_map({"x": 0, "y": 0, "w": 0, "h": 1})


def test_interpret_hold_states():
    proto = DexterProtocol()
    cfg = ServerConfig(control_hz=30)
    cap = CaptureRect(0, 0, 100, 100)
    down, up = [0.3, 0.3, 1.0, 0.0, 0.0], [0.3, 0.3, 0.0, 0.0, 0.0]
    held = proto.interpret([down] * 4, "none", cap, cfg, left_held=True)
    assert held.result.gesture == "hold" and held.left_held_after
    rel = proto.interpret([down, up, up, up], None, cap, cfg, left_held=True)
    assert rel.result.gesture == "move" and rel.releases_hold
    assert rel.result.point == Point(30, 30)
    small = proto.interpret([[0.3, 0.3, 0.0, 0.0, 0.2]] * 4, "none", cap, cfg)
    assert small.result.gesture == "move"  # below the scroll threshold


async def test_static_pointer():
    f = Frame(taken_ms=0, width=10, height=10, png=b"")
    a = PointerResult(Point(1, 2), "move")
    b = PointerResult(Point(3, 4), "click", "done")
    p = StaticPointer([a, b], answers={"Save": PointerResult(Point(9, 9), "click")})
    await p.warm()
    assert p.warmed
    assert await p.locate("x", f) == a
    assert await p.locate("x", f) == b
    assert await p.locate("x", f) == b
    assert (await p.locate("save", f)).point == Point(9, 9)
    assert len(p.calls) == 4
    assert (await StaticPointer(point=Point(5, 5)).locate("q", f)).gesture == "click"
