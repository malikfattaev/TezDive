"""A fake Dexter-1 server on 127.0.0.1 that speaks the real wire protocol (msgpack over
binary WebSocket frames, protocol 106) closely enough to exercise DexterPointer.

It follows server/src/dexter_server/session.py from github.com/Steelman-Labs/dexter:
config -> server_config, view -> view_set/view_refused, warmup -> warmup_done,
session_begin -> session_ready, obs -> obs_ack (+ actions when request is true),
session_end -> session_ended, one client at a time (1008 when busy), optional key.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tezdive.core.types import Frame
from tezdive.pointer import _msgpack
from tezdive.pointer.protocol import CaptureRect

SERVED = [(1366, 768), (1280, 800), (1512, 982), (1024, 768)]

# rows for a step: x, y normalised; buttons 0/1; scroll +-1 (after the server unnormalises)
Rows = list[list[float]]


def click_rows(x: float, y: float) -> Rows:
    return [[x, y, 1.0, 0.0, 0.0]] + [[x, y, 0.0, 0.0, 0.0]] * 3


def move_rows(x: float, y: float) -> Rows:
    return [[x, y, 0.0, 0.0, 0.0]] * 4


class FakeEncoder:
    """Stands in for Pillow: the 'JPEG' just names its size so the server can check it."""

    def __init__(self) -> None:
        self.encoded: list[tuple[Frame, CaptureRect]] = []

    def encode(self, frame: Frame, capture: CaptureRect) -> bytes:
        self.encoded.append((frame, capture))
        return f"JPEG:{capture.w}x{capture.h}".encode()

    def blank(self, width: int, height: int) -> bytes:
        return f"JPEG:{width}x{height}".encode()


def jpeg_size(data: bytes) -> tuple[int, int]:
    if data.startswith(b"JPEG:"):
        w, h = data[5:].decode().split("x")
        return int(w), int(h)
    import io

    from PIL import Image  # real JPEG from PillowEncoder

    with Image.open(io.BytesIO(data), formats=["JPEG"]) as img:
        return img.size


@dataclass
class FakeDexterServer:
    key: str | None = None
    control_hz: int = 30
    # (session instruction, request obs fields, request index) -> (rows, step_status)
    respond: Callable[[str, dict[str, Any], int], tuple[Rows, str]] = (
        lambda text, obs, n: (click_rows(0.5, 0.25), "none")
    )
    answer_delay_s: float = 0.0
    drop_on_request: set[int] = field(default_factory=set)  # close 1011 on these requests
    silent: bool = False  # never answer requests
    received: list[dict[str, Any]] = field(default_factory=list)
    errors: list[BaseException] = field(default_factory=list)  # protocol violations seen
    connections: int = 0
    requests: int = 0
    port: int = 0
    _server: Any = None
    _occupant: Any = None
    _checked: set[tuple[int, int]] = field(default_factory=set)

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    def types(self) -> list[str]:
        return [m["type"] for m in self.received]

    async def start(self) -> None:
        from websockets.asyncio.server import serve

        self._server = await serve(self._handle, "127.0.0.1", 0, compression=None)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _send(self, ws: Any, type_: str, **fields: Any) -> None:
        await ws.send(_msgpack.packb({"type": type_, **fields}))

    async def _handle(self, ws: Any) -> None:
        req = ws.request
        if self.key is not None:
            auth = req.headers.get("Authorization")
            if auth != f"Bearer {self.key}":
                await ws.close(4401, "wrong or missing key")
                return
        if req.path != "/ws":
            await ws.close(4404, "the server speaks on /ws only")
            return
        if self._occupant is not None:
            await ws.close(1008, "another client is connected to this server")
            return
        self._occupant = ws
        self.connections += 1
        from websockets.exceptions import ConnectionClosed

        try:
            await self._serve(ws)
        except ConnectionClosed:
            pass
        except Exception as e:  # noqa: BLE001 - a protocol violation by the client
            self.errors.append(e)
            await ws.close(4400, f"bad message: {e}"[:120])
        finally:
            if self._occupant is ws:
                self._occupant = None

    async def _serve(self, ws: Any) -> None:
        first = _msgpack.unpackb(await ws.recv())
        self.received.append(first)
        assert first["type"] == "config" and first["protocol_version"] == 106
        await self._send(
            ws,
            "server_config",
            protocol_version=106,
            control_hz=self.control_hz,
            image_schedule={
                "request_stride": 4, "images_per_request": 1, "image_stride": 6,
                "image_on_every_capture": True,
            },
            play={"button_threshold": 0.5, "cursor_deadzone": 0.0, "scroll_threshold": 0.5, "scroll_gain": 1.0},
            combine={"name": "play_steps", "numbers": {}},
            model="dexter-1-0.8b",
            allowed_features=[],
        )
        capture: CaptureRect | None = None
        session: str | None = None
        text = ""
        last_fid = -1
        async for data in ws:
            assert isinstance(data, bytes), "the protocol is binary only"
            msg = _msgpack.unpackb(data)
            self.received.append(msg)
            t = msg["type"]
            if t == "view":
                d = msg["display"]
                w, h = d["w"], d["h"]
                if (w, h) in SERVED:
                    capture = CaptureRect(d["x"], d["y"], w, h)
                    await self._send(ws, "view_set", capture=capture.to_map())
                elif w >= 1280 and h >= 800:
                    capture = CaptureRect((w - 1280) // 2, (h - 800) // 2, 1280, 800)
                    await self._send(ws, "view_set", capture=capture.to_map())
                else:
                    await self._send(ws, "view_refused", reason=f"a {w}x{h} capture fits none of the served grids")
            elif t == "warmup":
                assert capture is not None, "warmup needs a view"
                assert jpeg_size(msg["frame"]) == (capture.w, capture.h)
                self._checked.add((capture.w, capture.h))
                await self._send(ws, "warmup_done")
            elif t == "session_begin":
                assert capture is not None and (capture.w, capture.h) in self._checked
                assert session is None, "session still active"
                session, text, last_fid = msg["session_id"], "", -1
                await self._send(ws, "session_ready", session_id=session)
            elif t == "instruction":
                assert msg["session_id"] == session
                text = msg["text"]
            elif t == "obs":
                assert msg["session_id"] == session and text, "obs needs an instruction"
                assert isinstance(msg["frame"], bytes)
                assert jpeg_size(msg["frame"]) == (capture.w, capture.h)
                assert len(msg["state"]) == 5
                assert msg["frame_id"] > last_fid, "frame ids must increase"
                last_fid = msg["frame_id"]
                await self._send(ws, "obs_ack", session_id=session, frame_id=msg["frame_id"])
                if msg["request"]:
                    n = self.requests
                    self.requests += 1
                    if n in self.drop_on_request:
                        await ws.close(1011, "the model call failed: boom")
                        return
                    if self.silent:
                        continue
                    if self.answer_delay_s:
                        await asyncio.sleep(self.answer_delay_s)
                    rows, status = self.respond(text, msg, n)
                    await self._send(
                        ws,
                        "actions",
                        session_id=session,
                        rows=rows,
                        first_frame_id=msg["frame_id"] + 1,
                        read_frame_id=msg["frame_id"],
                        inference_ms=42.0,
                        step_status=status,
                    )
            elif t == "session_end":
                assert msg["session_id"] == session
                session = None
                await self._send(ws, "session_ended", session_id=msg["session_id"])
            elif t == "keepalive":
                continue
            else:
                await ws.close(4400, f"unexpected message {t}")
                return
