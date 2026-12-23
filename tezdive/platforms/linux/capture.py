"""Changed-frame capture for X11 (ticket OS-06, Linux): mss grab of the root window,
Pillow downscale + PNG encode, change detection on a small grayscale thumbnail.

mss and Pillow are imported lazily. Pure helpers (`scaled_size`, `changed_fraction`)
are unit-tested without an X server.
"""
# ruff: noqa: BLE001, S110 - X calls are best effort: a failing window or property must
# not take the agent down; errors surface as ActionResult.error or a smaller snapshot.


from __future__ import annotations

import io
import threading
from typing import Any

from ...core.types import Frame, now_ms

THUMB_WIDTH = 320  # 4x4 screen pixels per thumbnail pixel on a 1280-wide screen
PIXEL_THRESHOLD = 12  # grey-level difference (0..255) that counts a thumbnail pixel as changed


def scaled_size(width: int, height: int, max_width: int) -> tuple[int, int, float]:
    """Downscaled (w, h) and the scale (screen points per frame pixel). Never upscales."""
    if width <= 0 or height <= 0:
        raise ValueError("empty screen")
    if max_width <= 0 or width <= max_width:
        return width, height, 1.0
    w = max_width
    h = max(1, round(height * max_width / width))
    return w, h, width / w


def changed_fraction(a: Any, b: Any, threshold: int = PIXEL_THRESHOLD) -> float:
    """Share of pixels whose grey level differs by more than `threshold` between two
    same-size "L" mode Pillow images. Different sizes count as a full change."""
    from PIL import ImageChops

    if a.size != b.size:
        return 1.0
    diff = ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0)
    hist = diff.histogram()
    total = a.size[0] * a.size[1]
    return hist[255] / total if total else 0.0


def thumbnail(img: Any, width: int = THUMB_WIDTH) -> Any:
    """Grayscale thumbnail used for change detection. Box filter = area average, so a small
    change still moves the mean of its block."""
    from PIL import Image

    w, h, _ = scaled_size(img.size[0], img.size[1], width)
    return img.convert("L").resize((w, h), Image.Resampling.BOX)


class ScreenCapturer:
    """Holds the thumbnail of the last returned frame. Thread-safe; mss instances are
    created per thread because mss's X connection must stay on the thread that opened it."""

    def __init__(self, display: str | None = None, png_compress_level: int = 1) -> None:
        self.display = display
        self.png_compress_level = png_compress_level
        self._local = threading.local()
        self._lock = threading.Lock()
        self._last_thumb: Any = None
        self.last_timings: dict[str, float] = {}

    def _mss(self) -> Any:
        sct = getattr(self._local, "sct", None)
        if sct is None:
            import mss

            factory = getattr(mss, "MSS", None) or mss.mss  # mss >= 10.2 prefers mss.MSS
            kwargs = {"display": self.display} if self.display else {}
            sct = factory(**kwargs)
            self._local.sct = sct
            with self._lock:
                self._all = getattr(self, "_all", [])
                self._all.append(sct)
        return sct

    def warm(self) -> None:
        """Open this thread's mss connection now rather than on the first capture."""
        self._mss()

    def grab(self) -> Any:
        """The whole root window as an RGB Pillow image."""
        from PIL import Image

        sct = self._mss()
        mon = sct.monitors[0]  # the whole X root window (all monitors)
        shot = sct.grab(mon)
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    def capture(self, max_width: int = 1280, min_change: float = 0.002,
                image: Any = None) -> Frame | None:
        """Blocking. `image` lets tests feed a Pillow image instead of grabbing."""
        t0 = now_ms()
        img = image if image is not None else self.grab()
        t1 = now_ms()
        thumb = thumbnail(img)
        with self._lock:
            last = self._last_thumb
            frac = 1.0 if last is None else changed_fraction(last, thumb)
            if last is not None and frac < min_change:
                self.last_timings = {"grab": t1 - t0, "compare": now_ms() - t1}
                return None
            self._last_thumb = thumb
        t2 = now_ms()
        w, h, scale = scaled_size(img.size[0], img.size[1], max_width)
        if (w, h) != img.size:
            from PIL import Image

            img = img.resize((w, h), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=self.png_compress_level)
        t3 = now_ms()
        self.last_timings = {"grab": t1 - t0, "compare": t2 - t1, "encode": t3 - t2}
        return Frame(taken_ms=t0, width=w, height=h, png=buf.getvalue(), scale=scale,
                     changed_fraction=frac)

    def reset(self) -> None:
        with self._lock:
            self._last_thumb = None

    def close(self) -> None:
        with self._lock:
            for sct in getattr(self, "_all", []):
                try:
                    sct.close()
                except Exception:
                    pass
            self._all = []
        self._local = threading.local()
