"""Turning TezDive `Frame`s (downscaled PNG) into the JPEG crops Dexter-1 reads.

Dexter-1 wants one JPEG pixel per screen point, cropped to the capture rect the server
chose. A TezDive frame is `width x height` pixels with `scale` screen points per pixel,
so the screen is `round(width * scale) x round(height * scale)` points: the encoder
resizes the frame to that size (a no-op when the platform captured at point
resolution), crops the capture rect and encodes JPEG.

Pillow is imported lazily (it comes with the `linux` extra; the macOS backend may
provide its own encoder later).
"""

from __future__ import annotations

import io
from typing import Protocol

from ..core.types import Frame
from .protocol import CaptureRect

JPEG_QUALITY = 50  # what the reference client uses


def display_size(frame: Frame) -> tuple[int, int]:
    """Screen size in points covered by this frame."""
    return (max(1, round(frame.width * frame.scale)), max(1, round(frame.height * frame.scale)))


class FrameEncoder(Protocol):
    def encode(self, frame: Frame, capture: CaptureRect) -> bytes:
        """JPEG of `capture` (screen points), one pixel per point."""
        ...

    def blank(self, width: int, height: int) -> bytes:
        """A plain JPEG of the given size (used to warm the server up without a frame)."""
        ...


class PillowEncoder:
    def __init__(self, quality: int = JPEG_QUALITY) -> None:
        self.quality = quality

    def encode(self, frame: Frame, capture: CaptureRect) -> bytes:
        from PIL import Image  # lazy: optional dependency

        with Image.open(io.BytesIO(frame.png)) as img:
            img = img.convert("RGB")
            size = display_size(frame)
            if img.size != size:
                img = img.resize(size, Image.Resampling.BILINEAR)
            crop = img.crop((capture.x, capture.y, capture.x + capture.w, capture.y + capture.h))
            buf = io.BytesIO()
            crop.save(buf, format="JPEG", quality=self.quality)
            return buf.getvalue()

    def blank(self, width: int, height: int) -> bytes:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (width, height), (128, 128, 128)).save(buf, format="JPEG", quality=self.quality)
        return buf.getvalue()
