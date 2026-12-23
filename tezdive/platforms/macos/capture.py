"""macOS screen capture: ScreenCaptureKit screenshots (macOS 14+) with a CoreGraphics fallback.

UNTESTED: written in a Linux sandbox without PyObjC (imports are lazy). The sizing, change
detection and Frame construction are pure (frames.py) and tested. API names to double-check
are listed in docs/notes/macos.md.

Flow per capture: grab a CGImage already scaled to the target size (SCK scales on the GPU),
draw it into a 64x40 grayscale bitmap (CoreGraphics), compare with the last returned frame's
thumbnail, and only PNG-encode (ImageIO) when the screen changed enough.
"""

from __future__ import annotations

import threading
from typing import Any

from ...core.types import now_ms
from . import constants as C
from .frames import THUMB_SIZE, Grab, downscale_size, strip_row_padding


def _quartz() -> Any:
    import Quartz

    return Quartz


def cg_gray_thumbnail(image: Any, size: tuple[int, int] = THUMB_SIZE) -> bytes:
    """Draw a CGImage into a small 8-bit gray bitmap and return its packed bytes."""
    Q = _quartz()
    tw, th = size
    cs = Q.CGColorSpaceCreateDeviceGray()
    ctx = Q.CGBitmapContextCreate(None, tw, th, 8, 0, cs, C.kCGImageAlphaNone)
    Q.CGContextSetInterpolationQuality(ctx, C.kCGInterpolationHigh)  # ~box filter when shrinking
    Q.CGContextDrawImage(ctx, Q.CGRectMake(0, 0, tw, th), image)
    img = Q.CGBitmapContextCreateImage(ctx)
    data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(img))
    return strip_row_padding(bytes(data), tw, th, int(Q.CGImageGetBytesPerRow(img)))


def cg_resize(image: Any, w: int, h: int) -> Any:
    Q = _quartz()
    if int(Q.CGImageGetWidth(image)) == w and int(Q.CGImageGetHeight(image)) == h:
        return image
    cs = Q.CGColorSpaceCreateDeviceRGB()
    ctx = Q.CGBitmapContextCreate(None, w, h, 8, 0, cs, C.kCGImageAlphaNoneSkipLast)
    Q.CGContextSetInterpolationQuality(ctx, C.kCGInterpolationHigh)
    Q.CGContextDrawImage(ctx, Q.CGRectMake(0, 0, w, h), image)
    return Q.CGBitmapContextCreateImage(ctx)


def cg_png(image: Any) -> bytes:
    Q = _quartz()
    from Foundation import NSMutableData

    data = NSMutableData.data()
    dest = Q.CGImageDestinationCreateWithData(data, "public.png", 1, None)
    Q.CGImageDestinationAddImage(dest, image, None)
    if not Q.CGImageDestinationFinalize(dest):
        raise RuntimeError("PNG encoding failed")
    return bytes(data)


def cg_jpeg(image: Any, quality: float = 0.8) -> bytes:
    """What the planner gets: a fifth of the size of a PNG, so it is sent that much sooner."""
    Q = _quartz()
    from Foundation import NSMutableData

    data = NSMutableData.data()
    dest = Q.CGImageDestinationCreateWithData(data, "public.jpeg", 1, None)
    Q.CGImageDestinationAddImage(dest, image, {Q.kCGImageDestinationLossyCompressionQuality: quality})
    if not Q.CGImageDestinationFinalize(dest):
        raise RuntimeError("JPEG encoding failed")
    return bytes(data)


def main_display() -> tuple[int, float, float, int, int]:
    """(display id, width pt, height pt, width px, height px) of the main display."""
    Q = _quartz()
    did = Q.CGMainDisplayID()
    b = Q.CGDisplayBounds(did)
    mode = Q.CGDisplayCopyDisplayMode(did)
    px_w = int(Q.CGDisplayModeGetPixelWidth(mode)) if mode is not None else int(b.size.width)
    px_h = int(Q.CGDisplayModeGetPixelHeight(mode)) if mode is not None else int(b.size.height)
    return int(did), float(b.size.width), float(b.size.height), px_w, px_h


def _wait(start: Any, timeout_s: float) -> tuple[Any, Any]:
    """Call `start(handler)` (an async ObjC API taking a completion block) and wait for it."""
    done = threading.Event()
    box: list[Any] = [None, None]

    def handler(result: Any, error: Any) -> None:
        box[0], box[1] = result, error
        done.set()

    start(handler)
    if not done.wait(timeout_s):
        raise TimeoutError("ScreenCaptureKit did not answer in time")
    return box[0], box[1]


class SCKGrabber:
    """SCScreenshotManager.captureImageWithFilter (macOS 14+)."""

    def __init__(self, thumb_size: tuple[int, int] = THUMB_SIZE, timeout_s: float = 2.0) -> None:
        self.thumb_size = thumb_size
        self.timeout_s = timeout_s
        self._display: Any = None
        self._display_id: int | None = None
        self._apps: list[Any] = []  # SCRunningApplication objects from the same content fetch
        self.exclude_pids: set[int] = set()  # apps never shown in captures (our own overlay)
        self._excluded_for: frozenset[int] = frozenset()

    def exclude(self, pid: int) -> None:
        """Leave this process's windows out of every capture from now on."""
        self.exclude_pids.add(int(pid))
        self._display = None  # refetch the content list so the new app is in it

    def _excluded_apps(self) -> list[Any]:
        return [a for a in self._apps if int(a.processID()) in self.exclude_pids]

    @staticmethod
    def available() -> bool:
        try:
            import ScreenCaptureKit as sck
        except ImportError:
            return False
        return hasattr(sck, "SCScreenshotManager")

    def _sc_display(self, did: int) -> Any:
        if self._display is not None and self._display_id == did:
            return self._display
        import ScreenCaptureKit as sck

        content, err = _wait(
            lambda h: sck.SCShareableContent
            .getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                False, True, h),
            self.timeout_s,
        )
        if content is None:
            raise RuntimeError(f"SCShareableContent failed: {err}")
        displays = list(content.displays())
        if not displays:
            raise RuntimeError("no displays from ScreenCaptureKit")
        self._display = next((d for d in displays if int(d.displayID()) == did), displays[0])
        self._display_id = did
        self._apps = list(content.applications() or [])
        return self._display

    def grab(self, max_width: int) -> Grab:
        import ScreenCaptureKit as sck

        Q = _quartz()
        did, pt_w, _pt_h, px_w, px_h = main_display()
        w, h = downscale_size(px_w, px_h, max_width)
        display = self._sc_display(did)
        hidden = self._excluded_apps() if self.exclude_pids else []
        if hidden:
            flt = sck.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
                display, hidden, [])
        else:
            flt = sck.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
        cfg = sck.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(w)
        cfg.setHeight_(h)
        cfg.setShowsCursor_(False)
        taken = now_ms()
        try:
            image, err = _wait(
                lambda hnd: sck.SCScreenshotManager
                .captureImageWithFilter_configuration_completionHandler_(flt, cfg, hnd),
                self.timeout_s,
            )
        except Exception:
            self._display = None  # display set may have changed: refetch next time
            raise
        if image is None:
            self._display = None
            raise RuntimeError(f"SCScreenshotManager failed: {err}")
        fw, fh = int(Q.CGImageGetWidth(image)), int(Q.CGImageGetHeight(image))
        return Grab(width=fw, height=fh, points_width=pt_w,
                    thumb=cg_gray_thumbnail(image, self.thumb_size),
                    encode=lambda: cg_jpeg(image), taken_ms=taken, image=image)


class LegacyGrabber:
    """CGDisplayCreateImage / CGWindowListCreateImage (deprecated in macOS 14, may be missing
    or warn on 15+). Captures full resolution, then downscales with CoreGraphics."""

    def __init__(self, thumb_size: tuple[int, int] = THUMB_SIZE) -> None:
        self.thumb_size = thumb_size

    def grab(self, max_width: int) -> Grab:
        Q = _quartz()
        did, pt_w, _pt_h, _px_w, _px_h = main_display()
        taken = now_ms()
        image = None
        create = getattr(Q, "CGDisplayCreateImage", None)
        if create is not None:
            image = create(did)
        if image is None:
            image = Q.CGWindowListCreateImage(Q.CGDisplayBounds(did), 1, 0, 0)  # on-screen only
        if image is None:
            raise RuntimeError("screen capture returned nothing (Screen Recording permission?)")
        src_w, src_h = int(Q.CGImageGetWidth(image)), int(Q.CGImageGetHeight(image))
        w, h = downscale_size(src_w, src_h, max_width)
        small = cg_resize(image, w, h)
        return Grab(width=w, height=h, points_width=pt_w,
                    thumb=cg_gray_thumbnail(small, self.thumb_size),
                    encode=lambda: cg_jpeg(small), taken_ms=taken)


class MacCapture:
    """ScreenCaptureKit when available; falls back to CoreGraphics after repeated failures."""

    def __init__(self, thumb_size: tuple[int, int] = THUMB_SIZE, prefer_sck: bool = True,
                 max_sck_failures: int = 3) -> None:
        self._sck = SCKGrabber(thumb_size) if prefer_sck and SCKGrabber.available() else None
        self._legacy = LegacyGrabber(thumb_size)
        self._failures = 0
        self.max_sck_failures = max_sck_failures
        self.last_error = ""

    @property
    def backend(self) -> str:
        return "screencapturekit" if self._sck is not None else "coregraphics"

    def exclude(self, pid: int) -> None:
        """Keep a process's windows out of captures (ScreenCaptureKit only; the CoreGraphics
        fallback relies on the window's own sharing type)."""
        if self._sck is not None:
            self._sck.exclude(pid)

    def grab(self, max_width: int) -> Grab:
        if self._sck is not None:
            try:
                g = self._sck.grab(max_width)
                self._failures = 0
                return g
            except Exception as e:  # noqa: BLE001 - fall back below
                self.last_error = f"{type(e).__name__}: {e}"
                self._failures += 1
                if self._failures >= self.max_sck_failures:
                    self._sck = None
        return self._legacy.grab(max_width)
