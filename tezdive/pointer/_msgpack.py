"""Minimal MessagePack codec for the Dexter-1 wire protocol.

The Dexter server speaks msgpack maps over binary WebSocket frames. `msgpack` is not a
TezDive dependency, so this module uses it when it is installed and otherwise falls back
to a small pure-Python codec covering exactly what the protocol uses: nil, bool, int,
float, str, bin, array and map. Strings are encoded as msgpack `str`, bytes as `bin`
(the server decodes with `raw=False`, so the two must not be mixed up).
"""

from __future__ import annotations

import struct
from typing import Any


class MsgpackError(ValueError):
    pass


def packb(obj: Any) -> bytes:
    try:
        import msgpack  # type: ignore[import-not-found]
    except ImportError:
        out = bytearray()
        _pack(obj, out)
        return bytes(out)
    return msgpack.packb(obj, use_bin_type=True)


def unpackb(data: bytes) -> Any:
    try:
        import msgpack  # type: ignore[import-not-found]
    except ImportError:
        value, end = _unpack(memoryview(data), 0)
        if end != len(data):
            raise MsgpackError(f"{len(data) - end} trailing bytes") from None
        return value
    try:
        return msgpack.unpackb(data, raw=False)
    except Exception as e:  # msgpack raises several unrelated types
        raise MsgpackError(str(e)) from e


# ---------------------------------------------------------------- pure-Python fallback


def _pack(obj: Any, out: bytearray) -> None:
    if obj is None:
        out.append(0xC0)
    elif obj is True:
        out.append(0xC3)
    elif obj is False:
        out.append(0xC2)
    elif isinstance(obj, int):
        _pack_int(obj, out)
    elif isinstance(obj, float):
        out.append(0xCB)
        out += struct.pack(">d", obj)
    elif isinstance(obj, str):
        raw = obj.encode("utf-8")
        n = len(raw)
        if n < 32:
            out.append(0xA0 | n)
        elif n < 0x100:
            out += bytes((0xD9, n))
        elif n < 0x10000:
            out.append(0xDA)
            out += struct.pack(">H", n)
        else:
            out.append(0xDB)
            out += struct.pack(">I", n)
        out += raw
    elif isinstance(obj, bytes | bytearray | memoryview):
        raw = bytes(obj)
        n = len(raw)
        if n < 0x100:
            out += bytes((0xC4, n))
        elif n < 0x10000:
            out.append(0xC5)
            out += struct.pack(">H", n)
        else:
            out.append(0xC6)
            out += struct.pack(">I", n)
        out += raw
    elif isinstance(obj, list | tuple):
        n = len(obj)
        if n < 16:
            out.append(0x90 | n)
        elif n < 0x10000:
            out.append(0xDC)
            out += struct.pack(">H", n)
        else:
            out.append(0xDD)
            out += struct.pack(">I", n)
        for item in obj:
            _pack(item, out)
    elif isinstance(obj, dict):
        n = len(obj)
        if n < 16:
            out.append(0x80 | n)
        elif n < 0x10000:
            out.append(0xDE)
            out += struct.pack(">H", n)
        else:
            out.append(0xDF)
            out += struct.pack(">I", n)
        for k, v in obj.items():
            _pack(k, out)
            _pack(v, out)
    else:
        raise MsgpackError(f"cannot pack {type(obj).__name__}")


def _pack_int(n: int, out: bytearray) -> None:
    if 0 <= n < 0x80:
        out.append(n)
    elif -32 <= n < 0:
        out.append(n & 0xFF)
    elif 0 <= n < 0x100:
        out += bytes((0xCC, n))
    elif 0 <= n < 0x10000:
        out.append(0xCD)
        out += struct.pack(">H", n)
    elif 0 <= n < 0x100000000:
        out.append(0xCE)
        out += struct.pack(">I", n)
    elif 0 <= n < 0x10000000000000000:
        out.append(0xCF)
        out += struct.pack(">Q", n)
    elif -0x80 <= n:
        out.append(0xD0)
        out += struct.pack(">b", n)
    elif -0x8000 <= n:
        out.append(0xD1)
        out += struct.pack(">h", n)
    elif -0x80000000 <= n:
        out.append(0xD2)
        out += struct.pack(">i", n)
    elif -0x8000000000000000 <= n:
        out.append(0xD3)
        out += struct.pack(">q", n)
    else:
        raise MsgpackError(f"integer {n} out of msgpack range")


_FIXED = {
    0xCC: ">B", 0xCD: ">H", 0xCE: ">I", 0xCF: ">Q",
    0xD0: ">b", 0xD1: ">h", 0xD2: ">i", 0xD3: ">q",
    0xCA: ">f", 0xCB: ">d",
}


def _take(buf: memoryview, pos: int, n: int) -> tuple[bytes, int]:
    if pos + n > len(buf):
        raise MsgpackError("truncated message")
    return bytes(buf[pos : pos + n]), pos + n


def _unpack(buf: memoryview, pos: int) -> tuple[Any, int]:
    if pos >= len(buf):
        raise MsgpackError("truncated message")
    b = buf[pos]
    pos += 1
    if b <= 0x7F:
        return b, pos
    if b >= 0xE0:
        return b - 0x100, pos
    if 0x80 <= b <= 0x8F:
        return _unpack_map(buf, pos, b & 0x0F)
    if 0x90 <= b <= 0x9F:
        return _unpack_array(buf, pos, b & 0x0F)
    if 0xA0 <= b <= 0xBF:
        raw, pos = _take(buf, pos, b & 0x1F)
        return raw.decode("utf-8"), pos
    if b == 0xC0:
        return None, pos
    if b == 0xC2:
        return False, pos
    if b == 0xC3:
        return True, pos
    if b in _FIXED:
        fmt = _FIXED[b]
        raw, pos = _take(buf, pos, struct.calcsize(fmt))
        return struct.unpack(fmt, raw)[0], pos
    if b in (0xC4, 0xC5, 0xC6, 0xD9, 0xDA, 0xDB):
        width = {0xC4: 1, 0xC5: 2, 0xC6: 4, 0xD9: 1, 0xDA: 2, 0xDB: 4}[b]
        raw, pos = _take(buf, pos, width)
        n = int.from_bytes(raw, "big")
        raw, pos = _take(buf, pos, n)
        return (raw if b in (0xC4, 0xC5, 0xC6) else raw.decode("utf-8")), pos
    if b in (0xDC, 0xDD):
        raw, pos = _take(buf, pos, 2 if b == 0xDC else 4)
        return _unpack_array(buf, pos, int.from_bytes(raw, "big"))
    if b in (0xDE, 0xDF):
        raw, pos = _take(buf, pos, 2 if b == 0xDE else 4)
        return _unpack_map(buf, pos, int.from_bytes(raw, "big"))
    raise MsgpackError(f"unsupported msgpack type byte 0x{b:02x}")


def _unpack_array(buf: memoryview, pos: int, n: int) -> tuple[list[Any], int]:
    items = []
    for _ in range(n):
        item, pos = _unpack(buf, pos)
        items.append(item)
    return items, pos


def _unpack_map(buf: memoryview, pos: int, n: int) -> tuple[dict[Any, Any], int]:
    out: dict[Any, Any] = {}
    for _ in range(n):
        k, pos = _unpack(buf, pos)
        v, pos = _unpack(buf, pos)
        out[k] = v
    return out, pos
