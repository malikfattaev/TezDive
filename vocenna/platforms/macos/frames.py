"""Pure frame math: downscale sizes, grayscale thumbnails, change detection, PNG encoding,
and the capture gate that decides whether a grab becomes a Frame.

No PyObjC. numpy is optional (imported lazily) and only speeds up `gray_thumbnail` on
full-resolution buffers; on the Mac the thumbnail is drawn by CoreGraphics instead.
"""

from __future__ import annotations

import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ...core.types import Frame, now_ms

THUMB_SIZE = (64, 40)
DEFAULT_PIXEL_THRESHOLD = 8  # a thumbnail pixel "changed" if its gray level moved by more than this


def downscale_size(src_w: int, src_h: int, max_width: int) -> tuple[int, int]:
    """Target size for a src_w x src_h image no wider than max_width, keeping aspect ratio.
    Never upscales; never returns a zero dimension."""
    if src_w <= 0 or src_h <= 0:
        raise ValueError(f"bad source size {src_w}x{src_h}")
    if max_width <= 0 or src_w <= max_width:
        return int(src_w), int(src_h)
    w = int(max_width)
    h = max(1, round(src_h * w / src_w))
    return w, h


def frame_scale(points_w: float, frame_w: int) -> float:
    """Screen points per frame pixel (Frame.scale): point = pixel * scale."""
    return float(points_w) / float(frame_w)


def strip_row_padding(data: bytes, width: int, height: int, bytes_per_row: int, bpp: int = 1) -> bytes:
    """Drop per-row padding from a bitmap buffer (CoreGraphics may align rows)."""
    row = width * bpp
    if bytes_per_row == row:
        return bytes(data[: row * height])
    return b"".join(bytes(data[y * bytes_per_row : y * bytes_per_row + row]) for y in range(height))


_ORDERS = {"RGBA": (0, 1, 2), "RGBX": (0, 1, 2), "BGRA": (2, 1, 0), "BGRX": (2, 1, 0),
           "ARGB": (1, 2, 3), "RGB": (0, 1, 2), "BGR": (2, 1, 0), "L": (0, 0, 0)}


def gray_thumbnail(
    pixels: bytes,
    width: int,
    height: int,
    *,
    order: str = "RGBA",
    bytes_per_row: int | None = None,
    size: tuple[int, int] = THUMB_SIZE,
    samples: int = 8,
    use_numpy: bool | None = None,
) -> bytes:
    """Box-average a packed 8-bit image down to a size[0] x size[1] grayscale thumbnail.

    `order` names the channel layout ("RGBA", "BGRA", "RGB", "L", ...). With numpy the block
    mean is exact; the pure-Python path averages up to samples x samples points per cell.
    """
    if order not in _ORDERS:
        raise ValueError(f"unknown pixel order {order}")
    bpp = 1 if order == "L" else len(order)
    bpr = bytes_per_row or width * bpp
    tw, th = size
    if use_numpy is not False:
        try:
            import numpy as np  # optional
        except ImportError:
            if use_numpy:
                raise
        else:
            return _gray_thumbnail_np(np, pixels, width, height, order, bpp, bpr, tw, th)
    ri, gi, bi = _ORDERS[order]
    out = bytearray(tw * th)
    for ty in range(th):
        y0 = ty * height // th
        y1 = max(y0 + 1, (ty + 1) * height // th)
        ys = _sample_range(y0, y1, samples)
        for tx in range(tw):
            x0 = tx * width // tw
            x1 = max(x0 + 1, (tx + 1) * width // tw)
            xs = _sample_range(x0, x1, samples)
            total = 0
            n = 0
            for y in ys:
                base = y * bpr
                for x in xs:
                    o = base + x * bpp
                    total += (299 * pixels[o + ri] + 587 * pixels[o + gi] + 114 * pixels[o + bi])
                    n += 1
            out[ty * tw + tx] = min(255, round(total / (1000 * n)))
    return bytes(out)


def _sample_range(a: int, b: int, samples: int) -> list[int]:
    n = b - a
    if n <= samples:
        return list(range(a, b))
    return [a + (i * n) // samples + n // (2 * samples) for i in range(samples)]


def _gray_thumbnail_np(np, pixels, width, height, order, bpp, bpr, tw, th) -> bytes:
    buf = np.frombuffer(pixels, dtype=np.uint8, count=bpr * height).reshape(height, bpr)
    img = buf[:, : width * bpp].reshape(height, width, bpp).astype(np.float32)
    ri, gi, bi = _ORDERS[order]
    gray = 0.299 * img[:, :, ri] + 0.587 * img[:, :, gi] + 0.114 * img[:, :, bi]
    ys = (np.arange(th + 1) * height) // th
    xs = (np.arange(tw + 1) * width) // tw
    # integral image -> exact block means even when blocks have unequal sizes
    ii = np.zeros((height + 1, width + 1), dtype=np.float64)
    ii[1:, 1:] = gray.cumsum(0).cumsum(1)
    y0, y1 = ys[:-1], np.maximum(ys[1:], ys[:-1] + 1)
    x0, x1 = xs[:-1], np.maximum(xs[1:], xs[:-1] + 1)
    sums = ii[np.ix_(y1, x1)] - ii[np.ix_(y0, x1)] - ii[np.ix_(y1, x0)] + ii[np.ix_(y0, x0)]
    area = np.outer(y1 - y0, x1 - x0)
    return np.clip(np.rint(sums / area), 0, 255).astype(np.uint8).tobytes()


def changed_fraction(a: bytes, b: bytes, threshold: int = DEFAULT_PIXEL_THRESHOLD) -> float:
    """Share of thumbnail pixels whose gray level differs by more than `threshold`.
    Different lengths (resolution change) count as a full change."""
    if len(a) != len(b) or not a:
        return 1.0
    changed = sum(1 for x, y in zip(a, b, strict=True) if abs(x - y) > threshold)
    return changed / len(a)


class ChangeDetector:
    """Remembers the thumbnail of the last frame we returned."""

    def __init__(self, threshold: int = DEFAULT_PIXEL_THRESHOLD) -> None:
        self.threshold = threshold
        self.last: bytes | None = None

    def fraction(self, thumb: bytes) -> float:
        return 1.0 if self.last is None else changed_fraction(self.last, thumb, self.threshold)

    def accept(self, thumb: bytes) -> None:
        self.last = thumb

    def reset(self) -> None:
        self.last = None


# ---------------------------------------------------------------- gate


@dataclass
class Grab:
    """One raw capture, already downscaled by the OS. PNG encoding is deferred so unchanged
    frames cost only the thumbnail."""

    width: int  # frame pixels
    height: int
    points_width: float  # the captured display's width in points
    thumb: bytes  # gray thumbnail (THUMB_SIZE unless stated otherwise)
    encode: Callable[[], bytes]  # -> PNG bytes
    taken_ms: float = 0.0
    image: Any = None  # the CGImage itself, for on-device image analysis (face finding)


class FrameGate:
    """Turns grabs into Frames, dropping those that changed less than min_change."""

    def __init__(self, threshold: int = DEFAULT_PIXEL_THRESHOLD) -> None:
        self.detector = ChangeDetector(threshold)

    def process(self, grab: Grab, min_change: float) -> Frame | None:
        frac = self.detector.fraction(grab.thumb)
        if self.detector.last is not None and frac < min_change:
            return None
        png = grab.encode()
        self.detector.accept(grab.thumb)
        return Frame(
            taken_ms=grab.taken_ms or now_ms(), width=grab.width, height=grab.height, png=png,
            scale=frame_scale(grab.points_width, grab.width), changed_fraction=frac,
        )

    def reset(self) -> None:
        self.detector.reset()


# ---------------------------------------------------------------- PNG


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


def encode_png(width: int, height: int, pixels: bytes, mode: str = "RGB", level: int = 3) -> bytes:
    """Minimal PNG encoder (8-bit L, RGB or RGBA, no filtering). Used for tests and as a
    fallback; on the Mac, ImageIO encodes."""
    channels = {"L": 1, "RGB": 3, "RGBA": 4}[mode]
    color_type = {"L": 0, "RGB": 2, "RGBA": 6}[mode]
    row = width * channels
    if len(pixels) < row * height:
        raise ValueError("pixel buffer too small")
    raw = b"".join(b"\x00" + bytes(pixels[y * row : (y + 1) * row]) for y in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(raw, level)) + _chunk(b"IEND", b""))
