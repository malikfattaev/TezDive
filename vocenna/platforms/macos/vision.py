"""Finding faces in a screen capture with Apple's Vision framework, on this Mac only.

This is face DETECTION (where the faces are), not recognition (whose they are): nothing here
can tell one person from another, and nothing is stored. Names come from the user.

Vision has no PyObjC wrapper installed with the `macos` extra, so the framework is loaded by
path; that needs one piece of metadata (the error out-parameter) declared by hand.
"""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_ns: dict[str, Any] | None = None


def _vision() -> dict[str, Any]:
    global _ns
    with _lock:
        if _ns is None:
            import objc

            ns: dict[str, Any] = {}
            objc.loadBundle("Vision", ns, bundle_path="/System/Library/Frameworks/Vision.framework",
                            scan_classes=False)
            for name in ("VNImageRequestHandler", "VNDetectFaceRectanglesRequest"):
                ns[name] = objc.lookUpClass(name)
            objc.registerMetaDataForSelector(
                b"VNImageRequestHandler", b"performRequests:error:",
                {"arguments": {3: {"type_modifier": b"o"}}})
            _ns = ns
        return _ns


def detect_faces(image: Any) -> list[tuple[float, float, float, float]]:
    """Faces in a CGImage as (x, y, w, h) fractions of the image, origin at the TOP left,
    ordered left to right. Blocking (tens of milliseconds): call from a worker thread."""
    ns = _vision()
    request = ns["VNDetectFaceRectanglesRequest"].alloc().init()
    import Foundation
    import Quartz

    # (a Python dict for the options is rejected by Vision; an NSDictionary is not)
    # through a CIImage: both ends are ordinary objects, which needs no hand-written metadata
    handler = ns["VNImageRequestHandler"].alloc().initWithCIImage_options_(
        Quartz.CIImage.imageWithCGImage_(image), Foundation.NSDictionary.dictionary())
    ok, _err = handler.performRequests_error_([request], None)
    if not ok:
        return []
    out: list[tuple[float, float, float, float]] = []
    for obs in request.results() or []:
        box = obs.boundingBox()  # normalised, origin bottom left
        x, y, w, h = box.origin.x, box.origin.y, box.size.width, box.size.height
        out.append((float(x), float(1.0 - y - h), float(w), float(h)))
    return sorted(out)
