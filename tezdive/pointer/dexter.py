"""Dexter-1 pointer client (OS-13).

`DexterPointer` keeps one WebSocket to a Dexter-1 server (``uv run dexter-server serve
--host 0.0.0.0 --port 8765 --device cuda:0``; URL ``ws://<host>:8765/ws``) and turns a
described target ("the blue Save button") plus the current screen frame into a
`PointerResult` in screen points.

Two ways to use it:

* ``await pointer.locate(instruction, frame, previous)`` -- one model call, one answer
  (what `PointerModel` promises). Opens a short server session, sends the previous frame
  (if any) and the current one, waits for the first chunk of rows, ends the session.
  Messages are pipelined, so a locate costs one network round trip plus inference
  (~133 ms on a 4090-class GPU, 700 ms+ with the MLX server on Apple silicon).
* ``await pointer.locate_until(instruction, frames, max_steps=..., on_step=...)`` (or the
  lower-level ``pointer.stream(...)``) -- closed loop in one session: capture, predict,
  let the caller move the cursor, repeat until a click-type gesture, the end of a drag,
  or the model's done/impossible status.

Protocol details live in `protocol.DexterProtocol`. Tested only against a fake local
server (tests/pointer/); never against a real Dexter-1 server in this sandbox.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Self

from ..core.interfaces import PointerModel, PointerResult
from ..core.types import Frame, Point, now_ms
from .frames import FrameEncoder, PillowEncoder, display_size
from .protocol import (
    ACTIONS,
    CLICK_GESTURES,
    CLOSE_BUSY,
    CLOSE_KEY_REFUSED,
    CLOSE_NOT_FOUND,
    CLOSE_REFUSED,
    KEEPALIVE,
    OBS_ACK,
    SERVER_CONFIG,
    SESSION_ENDED,
    SESSION_READY,
    VIEW_REFUSED,
    VIEW_SET,
    WARMUP_DONE,
    CaptureRect,
    DexterProtocol,
    DexterProtocolError,
    ServerConfig,
    ServerMessage,
)

log = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 16 * 1024 * 1024
DEFAULT_URL = "ws://127.0.0.1:8765/ws"
CLIENT_VERSION = "tezdive-0.1.0"

# ---------------------------------------------------------------- errors


class DexterError(RuntimeError):
    """Base class for every Dexter client failure."""


class DexterUnavailable(DexterError):
    """The server cannot be reached (network, wrong URL, server restarting)."""


class DexterBusy(DexterUnavailable):
    """Another client holds the server (it serves one client at a time)."""


class DexterAuthError(DexterError):
    """The server refused the key (set TEZDIVE_DEXTER_KEY to its DEXTER_SERVER_KEY)."""


class DexterTimeout(DexterError, TimeoutError):
    pass


class DexterViewRefused(DexterError):
    """The server cannot serve a capture of this screen size."""


@dataclass(frozen=True)
class CloseInfo:
    code: int | None
    reason: str = ""
    fatal: bool = False

    @property
    def reconnects(self) -> bool:
        return not self.fatal and self.code not in (CLOSE_REFUSED, CLOSE_KEY_REFUSED, CLOSE_NOT_FOUND)

    def __str__(self) -> str:
        code = "no close code" if self.code is None else f"code {self.code}"
        return f"{code}: {self.reason}" if self.reason else code


class DexterConnectionLost(DexterError):
    def __init__(self, info: CloseInfo) -> None:
        super().__init__(f"connection to the Dexter server lost ({info})")
        self.info = info

    @property
    def reconnects(self) -> bool:
        return self.info.reconnects


@dataclass(frozen=True)
class _Closed:
    info: CloseInfo


# ---------------------------------------------------------------- results


@dataclass
class DexterStep:
    """One prediction: the PointerResult plus what the latency log wants."""

    result: PointerResult
    index: int = 0
    inference_ms: float = 0.0  # model time reported by the server
    round_trip_ms: float = 0.0  # from sending the request obs to receiving the rows
    releases_hold: bool = False  # a "move" that ends a drag started by a "hold"
    rows: list[tuple[float, ...]] = field(default_factory=list)

    @property
    def terminal(self) -> bool:
        r = self.result
        return r.gesture in CLICK_GESTURES or r.status != "in_progress" or self.releases_hold


CursorSource = Callable[[], Point | None]
FrameSource = Callable[[], Awaitable[Frame | None]]


# ---------------------------------------------------------------- client


class DexterPointer(PointerModel):
    def __init__(
        self,
        url: str = DEFAULT_URL,
        *,
        api_key: str | None = None,
        encoder: FrameEncoder | None = None,
        cursor: CursorSource | None = None,
        display_size: tuple[int, int] | None = None,
        connect_timeout_s: float = 10.0,
        reply_timeout_s: float = 10.0,
        warmup_timeout_s: float = 300.0,
        answer_timeout_s: float = 10.0,
        reconnect_attempts: int = 3,
        reconnect_backoff_s: float = 0.5,
        platform_name: str = "macos",
        protocol: DexterProtocol | None = None,
    ) -> None:
        self.url = url
        self.api_key = api_key
        self.encoder: FrameEncoder = encoder or PillowEncoder()
        self.cursor = cursor
        self.display_size = display_size  # screen size in points, lets warm() pre-warm
        self.connect_timeout_s = connect_timeout_s
        self.reply_timeout_s = reply_timeout_s
        self.warmup_timeout_s = warmup_timeout_s
        self.answer_timeout_s = answer_timeout_s
        self.reconnect_attempts = max(1, reconnect_attempts)
        self.reconnect_backoff_s = reconnect_backoff_s
        self.platform_name = platform_name
        self.protocol = protocol or DexterProtocol()

        self._ws = None  # websockets ClientConnection
        self._reader: asyncio.Task[None] | None = None
        self._inbox: asyncio.Queue[ServerMessage | _Closed] = asyncio.Queue()
        self._session_id: str | None = None
        self._session_q: asyncio.Queue[ServerMessage | _Closed] | None = None
        self._config: ServerConfig | None = None
        self._capture: CaptureRect | None = None
        self._view_for: tuple[int, int] | None = None
        self._warmed: set[tuple[int, int]] = set()
        self._lock = asyncio.Lock()
        self.connects = 0  # how many times a connection was opened (tests, diagnostics)
        self.last_step: DexterStep | None = None

    # ------------------------------------------------------------ public

    @property
    def config(self) -> ServerConfig | None:
        return self._config

    @property
    def connected(self) -> bool:
        return self._ws is not None

    async def warm(self, frame: Frame | None = None) -> None:
        """Connect, and if a frame or `display_size` is known, set the view and warm the
        model up for that capture size (the first warm-up on a server can take minutes)."""
        async with self._lock:
            await self._ensure_connected()
            if frame is not None:
                await self._ensure_view_for(frame)
            elif self.display_size is not None:
                await self._ensure_view(self.display_size, None)

    async def check(self) -> ServerConfig:
        """Connect and return the server's config (used by `tezdive doctor`)."""
        async with self._lock:
            await self._ensure_connected()
            assert self._config is not None
            return self._config

    async def locate(
        self,
        instruction: str,
        frame: Frame,
        previous: Frame | None = None,
        *,
        cursor: Point | None = None,
    ) -> PointerResult:
        return (await self.locate_step(instruction, frame, previous, cursor=cursor)).result

    async def locate_step(
        self,
        instruction: str,
        frame: Frame,
        previous: Frame | None = None,
        *,
        cursor: Point | None = None,
    ) -> DexterStep:
        """`locate`, returning timings too. Retries once if the connection drops (safe:
        nothing has been clicked yet)."""
        if not instruction.strip():
            raise ValueError("the instruction is blank")
        async with self._lock:
            for attempt in (0, 1):
                try:
                    return await self._locate_once(instruction, frame, previous, cursor)
                except DexterConnectionLost as e:
                    if attempt or not e.reconnects:
                        raise
                    log.warning("Dexter connection dropped during locate, retrying: %s", e)
        raise AssertionError("unreachable")

    async def stream(
        self,
        instruction: str,
        frames: FrameSource,
        *,
        max_steps: int = 20,
        cursor: CursorSource | None = None,
        previous: Frame | None = None,
    ) -> AsyncIterator[DexterStep]:
        """Closed-loop predictions in one session. Each iteration captures a frame via
        `frames()` (None = unchanged, the last frame is re-sent), asks for a prediction
        and yields it; act on it (move the cursor) before asking for the next one. Stops
        after a terminal step (click-type gesture, end of drag, done/impossible) or
        `max_steps`. Use as ``async with contextlib.aclosing(p.stream(...)) as steps``
        so the session ends even if you stop early."""
        if not instruction.strip():
            raise ValueError("the instruction is blank")
        async with self._lock:
            await self._ensure_connected()
            frame = await frames()
            if frame is None:
                raise DexterError("the frame source returned no first frame")
            capture = await self._ensure_view_for(frame)
            size = display_size(frame)
            sid = await self._begin(instruction)
            try:
                clock = _FrameClock(self._hz(), (previous or frame).taken_ms)
                if previous is not None and previous is not frame:
                    await self._send_obs(sid, capture, previous, clock, self._state(capture, cursor, None, False), False)
                left_held = False
                last_point: Point | None = None
                taken_ms = frame.taken_ms
                for index in range(max_steps):
                    if index:
                        nxt = await frames()
                        if nxt is None:  # unchanged screen: same pixels, observed now
                            taken_ms = now_ms()
                        else:
                            if display_size(nxt) != size:
                                raise DexterError("the screen size changed during a pointer stream")
                            frame, taken_ms = nxt, nxt.taken_ms
                    state = self._state(capture, cursor, last_point, left_held)
                    step = await self._request(sid, capture, frame, clock, state, left_held, taken_ms)
                    step.index = index
                    left_held = step.result.gesture == "hold"
                    last_point = step.result.point
                    yield step
                    if step.terminal:
                        return
            finally:
                await self._end(sid)

    async def locate_until(
        self,
        instruction: str,
        frames: FrameSource,
        *,
        max_steps: int = 20,
        on_step: Callable[[DexterStep], Awaitable[None]] | None = None,
        cursor: CursorSource | None = None,
    ) -> PointerResult:
        """Stream predictions until a terminal one (or `max_steps`) and return the last.
        `on_step` runs for every non-terminal step, e.g. to move the cursor there."""
        last: DexterStep | None = None
        async with aclosing(self.stream(instruction, frames, max_steps=max_steps, cursor=cursor)) as steps:
            async for step in steps:
                last = step
                if on_step is not None and not step.terminal:
                    await on_step(step)
        if last is None:
            raise DexterError("no prediction")
        return last.result

    async def close(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception as e:  # noqa: BLE001 - closing is best effort
                log.debug("close failed: %s", e)
        if self._reader is not None:
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, Exception) as e:  # noqa: BLE001
                log.debug("reader ended: %r", e)
            self._reader = None
        self._reset_link()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ------------------------------------------------------------ one locate

    async def _locate_once(
        self, instruction: str, frame: Frame, previous: Frame | None, cursor: Point | None
    ) -> DexterStep:
        await self._ensure_connected()
        capture = await self._ensure_view_for(frame)
        sid = await self._begin(instruction)
        try:
            clock = _FrameClock(self._hz(), (previous or frame).taken_ms)
            state = self._state(capture, None, cursor, False)
            if previous is not None and previous is not frame and display_size(previous) == display_size(frame):
                await self._send_obs(sid, capture, previous, clock, state, False)
            step = await self._request(sid, capture, frame, clock, state, False)
            self.last_step = step
            return step
        finally:
            await self._end(sid)

    async def _request(
        self,
        sid: str,
        capture: CaptureRect,
        frame: Frame,
        clock: _FrameClock,
        state: tuple[float, float, float, float, float],
        left_held: bool,
        taken_ms: float | None = None,
    ) -> DexterStep:
        sent = now_ms()
        fid = await self._send_obs(sid, capture, frame, clock, state, True, taken_ms)
        msg = await self._await_actions(fid)
        rtt = now_ms() - sent
        assert self._config is not None
        rows = self.protocol.rows(msg)
        interp = self.protocol.interpret(
            rows, msg.fields.get("step_status"), capture, self._config, left_held=left_held
        )
        inference = msg.fields.get("inference_ms", 0.0)
        step = DexterStep(
            interp.result,
            inference_ms=float(inference) if isinstance(inference, int | float) else 0.0,
            round_trip_ms=rtt,
            releases_hold=interp.releases_hold,
            rows=rows,
        )
        self.last_step = step
        return step

    # ------------------------------------------------------------ connection

    async def _ensure_connected(self) -> None:
        if self._ws is not None:
            return
        last: DexterError | None = None
        for attempt in range(self.reconnect_attempts):
            try:
                await self._open()
                return
            except (DexterUnavailable, DexterTimeout) as e:
                last = e
                if attempt + 1 < self.reconnect_attempts:
                    delay = self.reconnect_backoff_s * (2**attempt)
                    log.info("Dexter connect failed (%s), retrying in %.2fs", e, delay)
                    await asyncio.sleep(delay)
        assert last is not None
        raise last

    async def _open(self) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

        kwargs: dict[str, object] = {
            "compression": None,
            "open_timeout": self.connect_timeout_s,
            "max_size": MAX_MESSAGE_BYTES,
        }
        if self.api_key:
            kwargs["additional_headers"] = {"Authorization": f"Bearer {self.api_key}"}
        if "proxy" in inspect.signature(connect).parameters:
            kwargs["proxy"] = None  # a Dexter server is local or a raw TCP port: no HTTP proxy
        try:
            ws = await connect(self.url, **kwargs)  # type: ignore[arg-type]
        except InvalidStatus as e:
            status = e.response.status_code
            if status in (401, 403):
                raise DexterAuthError(f"the Dexter server refused the key (HTTP {status})") from e
            raise DexterUnavailable(f"Dexter server at {self.url} answered HTTP {status}") from e
        except (OSError, InvalidHandshake, TimeoutError) as e:
            raise DexterUnavailable(f"cannot reach the Dexter server at {self.url}: {e or type(e).__name__}") from e

        try:
            await ws.send(self.protocol.config(CLIENT_VERSION, self.platform_name))
            data = await asyncio.wait_for(ws.recv(), self.reply_timeout_s)
            msg = self.protocol.decode(data)
            if msg.type != SERVER_CONFIG:
                raise DexterProtocolError(f"expected server_config, got {msg.type}")
            cfg = self.protocol.server_config(msg)
            self.protocol.require_step_model(cfg)
            if cfg.allowed_features:
                raise DexterProtocolError(f"server granted features this client did not ask for: {cfg.allowed_features}")
        except ConnectionClosed as e:
            info = _close_info(e)
            if info.code == CLOSE_BUSY:
                raise DexterBusy(f"the Dexter server is busy with another client ({info.reason})") from e
            if info.code == CLOSE_KEY_REFUSED:
                raise DexterAuthError(f"the Dexter server refused the key ({info.reason})") from e
            if info.code == CLOSE_NOT_FOUND:
                raise DexterError(f"wrong Dexter URL path, the server speaks on /ws only ({info.reason})") from e
            if info.reconnects:
                raise DexterUnavailable(f"the Dexter server closed the connection ({info})") from e
            raise DexterError(f"the Dexter server refused the connection ({info})") from e
        except TimeoutError as e:
            await ws.close()
            raise DexterTimeout(f"no server_config within {self.reply_timeout_s:g} s") from e
        except DexterProtocolError:
            await ws.close()
            raise

        self._reset_link()
        self._ws = ws
        self._config = cfg
        self.connects += 1
        self._reader = asyncio.create_task(self._read_loop(ws), name="dexter-reader")
        log.info("connected to Dexter server %s (model %s, %d Hz)", self.url, cfg.model, cfg.control_hz)

    def _reset_link(self) -> None:
        self._inbox = asyncio.Queue()
        self._capture = None
        self._view_for = None
        self._warmed = set()

    async def _read_loop(self, ws) -> None:
        from websockets.exceptions import ConnectionClosed

        info = CloseInfo(None, "closed")
        try:
            async for data in ws:
                msg = self.protocol.decode(data)
                if msg.type == ACTIONS:
                    sid = msg.fields.get("session_id")
                    if self._session_q is not None and sid == self._session_id:
                        self._session_q.put_nowait(msg)
                    else:
                        log.debug("dropped actions of ended session %s", sid)
                elif msg.type in (OBS_ACK, SESSION_READY, SESSION_ENDED, KEEPALIVE):
                    continue
                else:
                    self._inbox.put_nowait(msg)
            info = CloseInfo(ws.close_code, ws.close_reason or "")
        except ConnectionClosed as e:
            info = _close_info(e)
        except DexterProtocolError as e:
            info = CloseInfo(None, f"the server sent a bad message: {e}", fatal=True)
            await ws.close()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("Dexter reader failed")
            info = CloseInfo(None, f"reader failed: {type(e).__name__}: {e}", fatal=True)
        self._on_closed(ws, info)

    def _on_closed(self, ws, info: CloseInfo) -> None:
        if ws is not self._ws:
            return
        log.warning("Dexter connection closed: %s", info)
        self._ws = None
        closed = _Closed(info)
        self._inbox.put_nowait(closed)
        if self._session_q is not None:
            self._session_q.put_nowait(closed)

    async def _send(self, data: bytes) -> None:
        from websockets.exceptions import ConnectionClosed

        ws = self._ws
        if ws is None:
            raise DexterConnectionLost(CloseInfo(None, "not connected"))
        try:
            await ws.send(data)
        except ConnectionClosed as e:
            raise DexterConnectionLost(_close_info(e)) from e

    async def _expect(self, types: set[str], what: str, timeout_s: float) -> ServerMessage:
        try:
            item = await asyncio.wait_for(self._inbox.get(), timeout_s)
        except TimeoutError:
            raise DexterTimeout(f"no {what} from the Dexter server within {timeout_s:g} s") from None
        if isinstance(item, _Closed):
            raise DexterConnectionLost(item.info)
        if item.type not in types:
            raise DexterProtocolError(f"expected {what}, got {item.type}")
        return item

    # ------------------------------------------------------------ view and warm-up

    async def _ensure_view_for(self, frame: Frame) -> CaptureRect:
        async def jpeg(capture: CaptureRect) -> bytes:
            return await asyncio.to_thread(self.encoder.encode, frame, capture)

        return await self._ensure_view(display_size(frame), jpeg)

    async def _ensure_view(
        self,
        size: tuple[int, int],
        warm_jpeg: Callable[[CaptureRect], Awaitable[bytes]] | None,
    ) -> CaptureRect:
        if self._capture is not None and self._view_for == size:
            return self._capture
        display = CaptureRect(0, 0, size[0], size[1])
        await self._send(self.protocol.view(display, display))
        msg = await self._expect({VIEW_SET, VIEW_REFUSED}, "view_set", self.reply_timeout_s)
        if msg.type == VIEW_REFUSED:
            raise DexterViewRefused(f"Dexter cannot serve a {size[0]}x{size[1]} screen: {msg.fields.get('reason')}")
        capture = CaptureRect.from_map(msg.fields.get("capture"))
        if (capture.w, capture.h) not in self._warmed:
            if warm_jpeg is None:
                jpeg = await asyncio.to_thread(self.encoder.blank, capture.w, capture.h)
            else:
                jpeg = await warm_jpeg(capture)
            await self._send(self.protocol.warmup(jpeg))
            await self._expect({WARMUP_DONE}, "warmup_done", self.warmup_timeout_s)
            self._warmed.add((capture.w, capture.h))
        self._capture, self._view_for = capture, size
        return capture

    # ------------------------------------------------------------ sessions

    def _hz(self) -> int:
        assert self._config is not None
        return self._config.control_hz

    async def _begin(self, instruction: str) -> str:
        sid = uuid.uuid4().hex
        self._session_q = asyncio.Queue()
        self._session_id = sid
        # Pipelined: the server handles messages in order, so no need to wait for
        # session_ready before sending the instruction and the first obs.
        await self._send(self.protocol.session_begin(sid))
        await self._send(self.protocol.instruction(sid, instruction.strip(), 0))
        return sid

    async def _end(self, sid: str) -> None:
        self._session_q = None
        self._session_id = None
        if self._ws is None:
            return
        try:
            await self._send(self.protocol.session_end(sid))
        except DexterConnectionLost:
            pass

    async def _send_obs(
        self,
        sid: str,
        capture: CaptureRect,
        frame: Frame,
        clock: _FrameClock,
        state: tuple[float, float, float, float, float],
        request: bool,
        taken_ms: float | None = None,
    ) -> int:
        fid, t = clock.tick(frame.taken_ms if taken_ms is None else taken_ms)
        jpeg = await asyncio.to_thread(self.encoder.encode, frame, capture)
        await self._send(self.protocol.obs(sid, jpeg, state, fid, t, request))
        return fid

    async def _await_actions(self, request_fid: int) -> ServerMessage:
        q = self._session_q
        assert q is not None
        deadline = now_ms() + self.answer_timeout_s * 1000
        while True:
            remaining = (deadline - now_ms()) / 1000
            try:
                item = await asyncio.wait_for(q.get(), max(remaining, 0.0))
            except TimeoutError:
                raise DexterTimeout(f"Dexter gave no prediction within {self.answer_timeout_s:g} s") from None
            if isinstance(item, _Closed):
                raise DexterConnectionLost(item.info)
            read = item.fields.get("read_frame_id")
            if isinstance(read, int) and read < request_fid:
                continue  # an answer to an earlier request
            return item

    def _state(
        self,
        capture: CaptureRect,
        cursor_source: CursorSource | None,
        fallback: Point | None,
        left_held: bool,
    ) -> tuple[float, float, float, float, float]:
        p = None
        source = cursor_source or self.cursor
        if source is not None:
            p = source()
        if p is None:
            p = fallback
        if p is None:
            p = Point(capture.x + capture.w / 2, capture.y + capture.h / 2)
        x, y = capture.to_norm(p)
        return (x, y, 1.0 if left_held else 0.0, 0.0, 0.0)


class _FrameClock:
    """Frame ids at the server's control rate, strictly increasing, from frame times."""

    def __init__(self, hz: int, origin_ms: float) -> None:
        self.hz = hz
        self.origin_ms = origin_ms
        self.last_fid = -1
        self.last_t = -1.0

    def tick(self, taken_ms: float) -> tuple[int, float]:
        t = max((taken_ms - self.origin_ms) / 1000.0, 0.0)
        fid = max(self.last_fid + 1, int(t * self.hz))
        t = max(t, fid / self.hz, self.last_t + 1e-3)
        self.last_fid, self.last_t = fid, t
        return fid, t


def _close_info(e: BaseException) -> CloseInfo:
    rcvd = getattr(e, "rcvd", None)
    if rcvd is not None:
        return CloseInfo(rcvd.code, rcvd.reason)
    return CloseInfo(None, str(e))


def build_pointer_from_env(env: Mapping[str, str] | None = None, **kwargs: object) -> DexterPointer | None:
    """A DexterPointer from TEZDIVE_DEXTER_URL / TEZDIVE_DEXTER_KEY, or None if no URL."""
    env = os.environ if env is None else env
    url = env.get("TEZDIVE_DEXTER_URL", "").strip()
    if not url:
        return None
    key = env.get("TEZDIVE_DEXTER_KEY") or env.get("DEXTER_API_KEY") or None
    return DexterPointer(url, api_key=key, **kwargs)  # type: ignore[arg-type]
