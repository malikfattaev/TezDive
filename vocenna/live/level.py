"""How loud the microphone is, for the caret on the strip."""

from __future__ import annotations

import math
from array import array
from collections.abc import AsyncIterator

from ..core.events import EventBus, VoiceLevel
from ..hear.audio import AudioFrame, AudioSource

EVERY_MS = 80.0


def loudness(pcm: bytes) -> float:
    """0 (silence, or a quiet room) to 1 (speaking up) from 16-bit samples. Every fourth one is
    enough to move a caret by."""
    samples = array("h", pcm[: len(pcm) // 2 * 2])[::4]
    if not samples:
        return 0.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return min(1.0, max(0.0, (20 * math.log10(rms / 32768 + 1e-9) + 50) / 35))


class WithLevel(AudioSource):
    """Wraps a microphone and says how loud it is, at most twelve times a second."""

    def __init__(self, source: AudioSource, bus: EventBus) -> None:
        self.source, self.bus = source, bus

    async def frames(self) -> AsyncIterator[AudioFrame]:
        due, peak, last = 0.0, 0.0, -1.0
        async for frame in self.source.frames():
            peak = max(peak, loudness(frame.pcm))
            if frame.start_ms >= due:
                if abs(peak - last) > 0.04:
                    self.bus.publish(VoiceLevel(peak))
                    last = peak
                due, peak = frame.start_ms + EVERY_MS, 0.0
            yield frame
