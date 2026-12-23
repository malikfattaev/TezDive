"""The Dexter-1 wire protocol, isolated in one adapter (`DexterProtocol`).

Source: read (not executed) from github.com/Steelman-Labs/dexter at the commit cloned on
2026-12-15 -- `interfaces/src/vla_protocol/{messages,config}.py` (message schema),
`server/src/dexter_server/session.py` (server state machine) and
`interfaces/src/vla_client/{session,screen}.py` (how the reference client plays rows).
See docs/notes/interface-pointer.md for what was verified and what was inferred.

Summary of the protocol (protocol_version 106):

* One WebSocket at ``ws://<host>:<port>/ws``; every frame is a **binary msgpack map**
  with a ``"type"`` key. Optional ``Authorization: Bearer <key>`` header. The server
  takes **one client at a time** (a second one is closed with 1008 "busy").
* Handshake: client ``config`` -> server ``server_config`` (control_hz, image schedule,
  play thresholds, combine rule, model name).
* ``view`` {display, wanted} (screen-point rects) -> ``view_set`` {capture} or
  ``view_refused`` {reason}. The capture rect has one JPEG pixel per screen point and
  is one of the sizes the model serves (1366x768, 1280x800, 1512x982, 1024x768); a larger
  display gets a centred crop.
* ``warmup`` {frame: JPEG of the capture size} -> ``warmup_done`` (needed once per
  capture size before a session).
* ``session_begin`` {session_id} -> ``session_ready``; ``instruction`` {session_id, text,
  frame_id}; then ``obs`` {session_id, frame: JPEG, state: [x, y, left, right, scroll],
  frame_id, t, request} -> ``obs_ack``; an obs with ``request: true`` makes the server
  run the model and answer ``actions`` {session_id, rows: [[x, y, left, right, scroll]...],
  first_frame_id, read_frame_id, inference_ms, step_status: none|complete|impossible}.
  ``session_end`` -> ``session_ended``. ``keepalive`` has no reply.
* x, y are normalised (0..1) to the capture rect; left/right are pressed when above
  ``play.button_threshold``; scroll counts when ``abs >= play.scroll_threshold``.
* There is no explicit gesture on the wire: the model's step gesture is encoded into the
  button/scroll columns of the rows (see `interpret_rows`). The "zoomed crop around the
  cursor" is built by the server from the frames and the cursor state; the client does
  not send it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..core.interfaces import PointerResult
from ..core.types import Point
from . import _msgpack

PROTOCOL_VERSION = 106
STATE_WIDTH = 5
ROW_WIDTH = 5
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# WebSocket close codes the server uses.
CLOSE_REFUSED = 4400  # bad message / protocol misuse: do not retry blindly
CLOSE_KEY_REFUSED = 4401  # wrong or missing key
CLOSE_NOT_FOUND = 4404  # wrong path (not /ws)
CLOSE_SESSION_OVER = 4410  # server stopping
CLOSE_MODEL_FAILED = 1011
CLOSE_RESTART = 1012
CLOSE_BUSY = 1008  # another client holds the server
RECONNECTABLE_CLOSES = frozenset({CLOSE_MODEL_FAILED, CLOSE_RESTART, CLOSE_BUSY})

# Message types.
CONFIG = "config"
SERVER_CONFIG = "server_config"
VIEW = "view"
VIEW_SET = "view_set"
VIEW_REFUSED = "view_refused"
WARMUP = "warmup"
WARMUP_DONE = "warmup_done"
SESSION_BEGIN = "session_begin"
SESSION_READY = "session_ready"
SESSION_END = "session_end"
SESSION_ENDED = "session_ended"
INSTRUCTION = "instruction"
OBS = "obs"
OBS_ACK = "obs_ack"
ACTIONS = "actions"
KEEPALIVE = "keepalive"

SERVER_TYPES = frozenset(
    {SERVER_CONFIG, VIEW_SET, VIEW_REFUSED, WARMUP_DONE, SESSION_READY, SESSION_ENDED, OBS_ACK,
     ACTIONS, KEEPALIVE}
)

CLICK_GESTURES = frozenset({"click", "double_click", "right_click"})


class DexterProtocolError(ValueError):
    """The server sent something this adapter does not understand."""


@dataclass(frozen=True)
class CaptureRect:
    """A rect in screen points (the protocol's `Rect`, integers)."""

    x: int
    y: int
    w: int
    h: int

    def to_map(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}

    @classmethod
    def from_map(cls, raw: Any) -> CaptureRect:
        if not isinstance(raw, dict):
            raise DexterProtocolError(f"expected a rect map, got {raw!r}")
        try:
            vals = [raw[k] for k in ("x", "y", "w", "h")]
        except KeyError as e:
            raise DexterProtocolError(f"rect is missing {e}") from None
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
            raise DexterProtocolError(f"rect fields must be integers: {raw!r}")
        rect = cls(*vals)
        if rect.w < 1 or rect.h < 1:
            raise DexterProtocolError(f"rect needs a positive size: {raw!r}")
        return rect

    def to_norm(self, p: Point) -> tuple[float, float]:
        x = (p.x - self.x) / self.w
        y = (p.y - self.y) / self.h
        return (min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0))

    def from_norm(self, x: float, y: float) -> Point:
        x = min(max(x, 0.0), 1.0)
        y = min(max(y, 0.0), 1.0)
        return Point(self.x + x * self.w, self.y + y * self.h)


@dataclass(frozen=True)
class ServerConfig:
    control_hz: int
    request_stride: int = 1
    images_per_request: int = 1
    image_stride: int = 1
    image_on_every_capture: bool = True
    button_threshold: float = 0.5
    cursor_deadzone: float = 0.0
    scroll_threshold: float = 0.5
    scroll_gain: float = 1.0
    combine: str = "play_steps"
    model: str | None = None
    protocol_version: int = PROTOCOL_VERSION
    allowed_features: tuple[str, ...] = ()


@dataclass(frozen=True)
class ServerMessage:
    type: str
    fields: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Interpretation:
    result: PointerResult
    releases_hold: bool = False  # a "move" that lets go of a held left button (end of drag)
    left_held_after: bool = False  # left button still down at the end of the chunk


class DexterProtocol:
    """Encodes and decodes Dexter-1 messages. Everything protocol-specific lives here,
    so a protocol bump only touches this class."""

    version = PROTOCOL_VERSION

    # ------------------------------------------------------------ encode

    @staticmethod
    def _encode(type_: str, **fields: Any) -> bytes:
        return _msgpack.packb({"type": type_, **fields})

    def config(self, package_version: str, platform: str = "macos") -> bytes:
        # The server only accepts platforms it knows ("macos", "linux") and logs them.
        return self._encode(
            CONFIG,
            protocol_version=self.version,
            package_version=package_version,
            platform=platform if platform in ("macos", "linux") else "macos",
            features=[],
        )

    def view(self, display: CaptureRect, wanted: CaptureRect) -> bytes:
        return self._encode(VIEW, display=display.to_map(), wanted=wanted.to_map())

    def warmup(self, jpeg: bytes) -> bytes:
        return self._encode(WARMUP, frame=bytes(jpeg))

    def session_begin(self, session_id: str) -> bytes:
        return self._encode(SESSION_BEGIN, session_id=_session_id(session_id))

    def session_end(self, session_id: str) -> bytes:
        return self._encode(SESSION_END, session_id=_session_id(session_id))

    def instruction(self, session_id: str, text: str, frame_id: int) -> bytes:
        if not text.strip():
            raise ValueError("the instruction is blank")
        return self._encode(
            INSTRUCTION, session_id=_session_id(session_id), text=text, frame_id=int(frame_id)
        )

    def obs(
        self,
        session_id: str,
        jpeg: bytes | None,
        state: tuple[float, float, float, float, float],
        frame_id: int,
        t: float,
        request: bool,
    ) -> bytes:
        if len(state) != STATE_WIDTH:
            raise ValueError(f"state must have {STATE_WIDTH} values")
        return self._encode(
            OBS,
            session_id=_session_id(session_id),
            frame=None if jpeg is None else bytes(jpeg),
            state=[float(v) for v in state],
            frame_id=int(frame_id),
            t=float(t),
            request=bool(request),
        )

    def keepalive(self) -> bytes:
        return self._encode(KEEPALIVE)

    # ------------------------------------------------------------ decode

    def decode(self, data: bytes | str) -> ServerMessage:
        if not isinstance(data, bytes | bytearray):
            raise DexterProtocolError("expected a binary WebSocket frame")
        try:
            raw = _msgpack.unpackb(bytes(data))
        except _msgpack.MsgpackError as e:
            raise DexterProtocolError(f"not msgpack: {e}") from e
        if not isinstance(raw, dict):
            raise DexterProtocolError("a message must be a map")
        type_ = raw.pop("type", None)
        if type_ not in SERVER_TYPES:
            raise DexterProtocolError(f"unexpected message type {type_!r}")
        return ServerMessage(type_, raw)

    def server_config(self, msg: ServerMessage) -> ServerConfig:
        f = msg.fields
        version = f.get("protocol_version")
        if version != self.version:
            raise DexterProtocolError(
                f"server speaks protocol {version!r}, this client speaks {self.version}"
            )
        try:
            sched = f["image_schedule"]
            play = f["play"]
            combine = f["combine"]
            return ServerConfig(
                control_hz=int(f["control_hz"]),
                request_stride=int(sched["request_stride"]),
                images_per_request=int(sched["images_per_request"]),
                image_stride=int(sched["image_stride"]),
                image_on_every_capture=bool(sched.get("image_on_every_capture", False)),
                button_threshold=float(play["button_threshold"]),
                cursor_deadzone=float(play["cursor_deadzone"]),
                scroll_threshold=float(play["scroll_threshold"]),
                scroll_gain=float(play["scroll_gain"]),
                combine=str(combine["name"]),
                model=f.get("model"),
                protocol_version=version,
                allowed_features=tuple(f.get("allowed_features") or ()),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise DexterProtocolError(f"bad server_config: {e!r}") from e

    @staticmethod
    def require_step_model(cfg: ServerConfig) -> None:
        """Mirror of the reference client's check: this client plays step models only."""
        if cfg.combine != "play_steps":
            raise DexterProtocolError(f"unsupported combine rule {cfg.combine!r}")
        if not cfg.image_on_every_capture:
            raise DexterProtocolError("server model does not read an image every capture")
        if cfg.control_hz < 1:
            raise DexterProtocolError("control_hz must be positive")

    @staticmethod
    def rows(msg: ServerMessage) -> list[tuple[float, ...]]:
        rows = msg.fields.get("rows")
        if not isinstance(rows, list) or not rows:
            raise DexterProtocolError("actions carry no rows")
        out = []
        for row in rows:
            if not isinstance(row, list) or len(row) != ROW_WIDTH:
                raise DexterProtocolError(f"each row must have {ROW_WIDTH} values: {row!r}")
            out.append(tuple(float(v) for v in row))
        return out

    # ------------------------------------------------------------ interpret

    @staticmethod
    def status(step_status: str | None) -> str:
        return {"complete": "done", "impossible": "impossible"}.get(step_status or "", "in_progress")

    def interpret(
        self,
        rows: list[tuple[float, ...]],
        step_status: str | None,
        capture: CaptureRect,
        cfg: ServerConfig,
        *,
        left_held: bool = False,
    ) -> Interpretation:
        """Turn one chunk of rows into a point (screen points) and a gesture.

        Mirrors `decode_step_buttons` in the server's policy.py: the cursor is the same on
        every row; CLICK presses left on row 0 only, DOUBLE_CLICK on rows 0 and 2, HOLD on
        every row, RIGHT_CLICK presses right on row 0, SCROLL_UP/DOWN put +1/-1 in the
        scroll column of row 0, UP (move) presses nothing -- or, while left is held, presses
        on row 0 only, which plays as "release after the first row" (end of a drag).
        """
        thr = cfg.button_threshold
        x, y = rows[0][0], rows[0][1]
        left = [r[2] > thr for r in rows]
        right = [r[3] > thr for r in rows]
        scroll = rows[0][4]
        presses = sum(1 for before, now in zip([left_held, *left[:-1]], left) if now and not before)
        releases_hold = False
        if any(right):
            gesture = "right_click"
        elif presses >= 2 or (left_held and presses >= 1):
            gesture = "double_click"
        elif all(left):
            gesture = "hold"
        elif left_held and left[0] and not left[-1]:
            gesture, releases_hold = "move", True
        elif presses == 1:
            gesture = "click"
        elif left_held and not left[0]:
            gesture, releases_hold = "move", True
        elif abs(scroll) >= cfg.scroll_threshold:
            gesture = "scroll_up" if scroll > 0 else "scroll_down"
        else:
            gesture = "move"
        result = PointerResult(capture.from_norm(x, y), gesture, self.status(step_status))
        return Interpretation(result, releases_hold, left_held_after=left[-1])


def _session_id(session_id: str) -> str:
    if not SESSION_ID_PATTERN.match(session_id):
        raise ValueError(f"bad session id {session_id!r}")
    return session_id
