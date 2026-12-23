"""Synthetic audio for tests and demos: tones ("speech" stand-ins), silence and noise.

Pure Python (no numpy), int16 little-endian mono PCM at 16 kHz. Deterministic: noise
uses a seeded RNG.
"""

from __future__ import annotations

import array
import math
import random

from .audio import SAMPLE_RATE, samples_to_pcm


def _n(ms: float, sr: int) -> int:
    return round(sr * ms / 1000.0)


def silence(ms: float, sr: int = SAMPLE_RATE) -> bytes:
    return b"\x00\x00" * _n(ms, sr)


def tone(ms: float, freq: float = 440.0, amp: float = 0.3, sr: int = SAMPLE_RATE,
         *, ramp_ms: float = 5.0, noise_amp: float = 0.0, seed: int = 0) -> bytes:
    """A sine burst (a stand-in for a stretch of speech), with short fade in/out so the
    edges don't click, optionally with added white noise."""
    n = _n(ms, sr)
    ramp = max(1, _n(ramp_ms, sr))
    rng = random.Random(seed)
    out = array.array("h", bytes(2 * n))
    for i in range(n):
        g = min(1.0, i / ramp, (n - 1 - i) / ramp) if ramp_ms > 0 else 1.0
        v = amp * g * math.sin(2 * math.pi * freq * i / sr)
        if noise_amp:
            v += rng.uniform(-noise_amp, noise_amp)
        out[i] = max(-32768, min(32767, round(v * 32767)))
    return samples_to_pcm(out)


def noise(ms: float, amp: float = 0.01, sr: int = SAMPLE_RATE, seed: int = 1) -> bytes:
    """Uniform white noise with peak `amp` (0.01 is about -45 dBFS RMS)."""
    rng = random.Random(seed)
    n = _n(ms, sr)
    out = array.array("h", (round(rng.uniform(-amp, amp) * 32767) for _ in range(n)))
    return samples_to_pcm(out)


def mix(a: bytes, b: bytes) -> bytes:
    """Sample-wise sum of two PCM clips (the longer one sets the length), clipped."""
    from .audio import pcm_samples

    xa, xb = pcm_samples(a), pcm_samples(b)
    if len(xa) < len(xb):
        xa, xb = xb, xa
    out = array.array("h", xa)
    for i, v in enumerate(xb):
        out[i] = max(-32768, min(32767, out[i] + v))
    return samples_to_pcm(out)
