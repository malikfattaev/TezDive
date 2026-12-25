import struct
import zlib

import pytest

from vocenna.platforms.macos.frames import (
    ChangeDetector,
    FrameGate,
    Grab,
    changed_fraction,
    downscale_size,
    encode_png,
    frame_scale,
    gray_thumbnail,
    strip_row_padding,
)


@pytest.mark.parametrize(
    "src,max_w,expected",
    [
        ((2880, 1800), 1280, (1280, 800)),
        ((3024, 1964), 1280, (1280, 831)),
        ((1440, 900), 1280, (1280, 800)),
        ((1280, 800), 1280, (1280, 800)),
        ((800, 600), 1280, (800, 600)),  # never upscale
        ((5000, 1), 100, (100, 1)),  # never zero
        ((1000, 500), 0, (1000, 500)),  # 0 = no limit
    ],
)
def test_downscale_size(src, max_w, expected):
    assert downscale_size(*src, max_w) == expected


def test_downscale_size_rejects_empty():
    with pytest.raises(ValueError):
        downscale_size(0, 10, 100)


def test_frame_scale_maps_pixels_to_points():
    # Retina 1440x900 pt display captured at 2880 px, downscaled to 1280 px
    w, _ = downscale_size(2880, 1800, 1280)
    s = frame_scale(1440, w)
    assert s == pytest.approx(1.125)
    assert 1280 * s == pytest.approx(1440)


def test_strip_row_padding():
    data = bytes([1, 2, 3, 0, 4, 5, 6, 0])
    assert strip_row_padding(data, 3, 2, 4) == bytes([1, 2, 3, 4, 5, 6])
    assert strip_row_padding(data, 4, 2, 4) == data
    rgba = bytes(range(16))
    assert strip_row_padding(rgba, 1, 2, 8, bpp=4) == bytes([0, 1, 2, 3, 8, 9, 10, 11])


def solid(w, h, rgb, order="RGBA"):
    r, g, b = rgb
    px = {"RGBA": bytes([r, g, b, 255]), "BGRA": bytes([b, g, r, 255]), "RGB": bytes([r, g, b])}[order]
    return px * (w * h)


@pytest.mark.parametrize("use_numpy", [False, True])
def test_gray_thumbnail_solid_colours(use_numpy):
    if use_numpy:
        pytest.importorskip("numpy")
    white = gray_thumbnail(solid(128, 80, (255, 255, 255)), 128, 80, use_numpy=use_numpy)
    assert len(white) == 64 * 40 and set(white) == {255}
    red = gray_thumbnail(solid(128, 80, (255, 0, 0), "BGRA"), 128, 80, order="BGRA",
                         use_numpy=use_numpy)
    assert set(red) == {76}  # 0.299 * 255
    green = gray_thumbnail(solid(10, 10, (0, 255, 0), "RGB"), 10, 10, order="RGB", size=(5, 5),
                           use_numpy=use_numpy)
    assert set(green) == {150}


def half_white(w, h, order="RGBA"):
    """Left half black, right half white."""
    row = solid(w // 2, 1, (0, 0, 0), order) + solid(w - w // 2, 1, (255, 255, 255), order)
    return row * h


@pytest.mark.parametrize("use_numpy", [False, True])
def test_gray_thumbnail_box_average_and_padding(use_numpy):
    if use_numpy:
        pytest.importorskip("numpy")
    w, h = 130, 82  # not a multiple of the thumbnail
    padded = b"".join(half_white(w, 1) + b"\x00" * 8 for _ in range(h))
    t = gray_thumbnail(padded, w, h, bytes_per_row=w * 4 + 8, size=(4, 2), use_numpy=use_numpy)
    assert t[0] == 0 and t[3] == 255 and t[4] == 0 and t[7] == 255


def test_numpy_and_pure_paths_agree():
    pytest.importorskip("numpy")
    import random

    rnd = random.Random(1)
    w, h = 97, 61
    px = bytes(rnd.randrange(256) for _ in range(w * h * 4))
    a = gray_thumbnail(px, w, h, size=(16, 10), use_numpy=True, samples=1000)
    b = gray_thumbnail(px, w, h, size=(16, 10), use_numpy=False, samples=1000)
    assert max(abs(x - y) for x, y in zip(a, b, strict=True)) <= 1


def test_changed_fraction():
    a = bytes([100] * 100)
    assert changed_fraction(a, a) == 0.0
    b = bytes([100] * 90 + [200] * 10)
    assert changed_fraction(a, b) == pytest.approx(0.1)
    c = bytes([100] * 90 + [105] * 10)  # below the per-pixel threshold (sensor noise, subpixel AA)
    assert changed_fraction(a, c, threshold=8) == 0.0
    assert changed_fraction(a, c, threshold=4) == pytest.approx(0.1)
    assert changed_fraction(a, bytes(50)) == 1.0  # size change = full change
    assert changed_fraction(b"", b"") == 1.0


def test_change_detector():
    d = ChangeDetector()
    t1 = bytes([0] * 2560)
    assert d.fraction(t1) == 1.0  # nothing to compare with
    d.accept(t1)
    t2 = bytes([0] * 2550 + [255] * 10)
    assert d.fraction(t2) == pytest.approx(10 / 2560)
    d.reset()
    assert d.last is None


def make_grab(thumb, calls, w=1280, h=800, points=1440.0):
    def encode():
        calls.append(1)
        return b"png"
    return Grab(width=w, height=h, points_width=points, thumb=thumb, encode=encode, taken_ms=5.0)


def test_frame_gate_drops_small_changes_and_compares_with_last_returned():
    gate = FrameGate()
    calls: list[int] = []
    base = bytes([10] * 2560)
    f = gate.process(make_grab(base, calls), 0.002)
    assert f is not None and f.png == b"png" and f.changed_fraction == 1.0
    assert f.width == 1280 and f.height == 800 and f.scale == pytest.approx(1.125)
    assert f.taken_ms == 5.0
    # 4 of 2560 thumbnail pixels (0.16%) < 0.2%: dropped, and not encoded
    small = bytes([10] * 2556 + [200] * 4)
    assert gate.process(make_grab(small, calls), 0.002) is None
    assert len(calls) == 1
    # still compared against the *returned* frame, so changes accumulate
    more = bytes([10] * 2550 + [200] * 10)
    f2 = gate.process(make_grab(more, calls), 0.002)
    assert f2 is not None and f2.changed_fraction == pytest.approx(10 / 2560)
    assert gate.process(make_grab(more, calls), 0.0) is not None  # min_change 0: keep everything
    gate.reset()
    assert gate.process(make_grab(more, calls), 0.5) is not None  # first frame after reset


def test_frame_gate_min_change_zero_keeps_unchanged_frames():
    gate = FrameGate()
    t = bytes(100)
    assert gate.process(make_grab(t, []), 0.0) is not None
    assert gate.process(make_grab(t, []), 0.0) is not None  # 0.0 < 0.0 is False


def _read_png(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, chunks = 8, {}
    while pos < len(png):
        (n,) = struct.unpack(">I", png[pos:pos + 4])
        tag = png[pos + 4:pos + 8]
        data = png[pos + 8:pos + 8 + n]
        (crc,) = struct.unpack(">I", png[pos + 8 + n:pos + 12 + n])
        assert crc == zlib.crc32(tag + data)
        chunks.setdefault(tag, b"")
        chunks[tag] += data
        pos += 12 + n
    return chunks


def test_encode_png_roundtrip():
    px = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 9, 9, 9])
    chunks = _read_png(encode_png(2, 2, px, "RGB"))
    w, h, depth, ctype, *_ = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    assert (w, h, depth, ctype) == (2, 2, 8, 2)
    raw = zlib.decompress(chunks[b"IDAT"])
    assert raw == b"\x00" + px[:6] + b"\x00" + px[6:]
    assert b"IEND" in chunks


def test_encode_png_with_pillow_if_available():
    Image = pytest.importorskip("PIL.Image")
    import io

    px = bytes(range(48))
    img = Image.open(io.BytesIO(encode_png(4, 3, px, "RGBA")))
    assert img.size == (4, 3) and img.mode == "RGBA"
    assert img.tobytes() == px
    with pytest.raises(ValueError):
        encode_png(4, 3, px[:10], "RGBA")
