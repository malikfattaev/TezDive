"""Speech-to-text backends behind one small, blocking interface.

    text = transcriber.transcribe(pcm, final=False, prompt="already committed words")

`pcm` is int16 LE mono at `sample_rate` (16 kHz). Calls are blocking: the streamer runs
them with asyncio.to_thread and never runs two at once (two decodes
side by side are each slower than one).

  GigaamTranscriber  Russian speech, on this Mac (needs the `mac` extra).
  FakeTranscriber    tests: maps synthetic audio (tone frequency) or a callable to scripted
                     text, with optional simulated compute time.
"""

from __future__ import annotations

import math
import re
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..core.called import Called
from .audio import SAMPLE_RATE, pcm_samples

_NON_SPEECH = re.compile(r"\[[^\]]*\]|\([^)]*\)|♪+|\*[^*]*\*")


def clean_text(text: str) -> str:
    """Drop tags for what is not speech ([BLANK_AUDIO], (music), ♪), squeeze spaces."""
    return " ".join(_NON_SPEECH.sub(" ", text or "").split())


def join_text(*parts: str) -> str:
    return " ".join(p.strip() for p in parts if p and p.strip())


def pcm_to_float32(pcm: bytes) -> Any:
    import numpy as np

    return np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0


class Transcriber(ABC):
    sample_rate: int = SAMPLE_RATE

    @abstractmethod
    def transcribe(self, pcm: bytes, *, final: bool = True, prompt: str = "") -> str:
        """Blocking. final=False marks a partial (may trade accuracy for speed).
        `prompt` is the text already committed before this audio (context only: it must
        not be repeated in the result)."""

    def warm(self) -> None:
        """Load the model and run it once so the first real call is fast."""
        self.transcribe(b"\x00\x00" * (self.sample_rate // 2), final=True)


class GigaamTranscriber(Transcriber):
    """GigaAM v3 (Russian, with punctuation) on ONNX Runtime. On an M4 a phrase of 3 s takes about
    0.1 s, so it is decoded again and again while it is being said. English names come out as they
    sound ("Атакс"): core/russian.py finds the program, and the planner knows that names may be off."""

    def __init__(self, threads: int = 2) -> None:
        self.threads = threads  # more is a little faster, and costs more in all
        self._model: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        if self._model is None:
            import onnx_asr

            from .models import SPEECH, folder, session_options

            self._model = onnx_asr.load_model("gigaam-v3-e2e-rnnt", folder(SPEECH), quantization="int8",
                                              sess_options=session_options(self.threads),
                                              providers=["CPUExecutionProvider"])
        return self._model

    def transcribe(self, pcm: bytes, *, final: bool = True, prompt: str = "") -> str:
        with self._lock:
            text = str(self._load().recognize(pcm_to_float32(pcm), sample_rate=self.sample_rate))
        # it ends every piece of sound with a full stop, also in the middle of a sentence
        return clean_text(text if final else text.rstrip(" .…"))


class NamedTranscriber(Transcriber):
    """Another transcriber, with the name the user gave the assistant written as ours."""

    def __init__(self, inner: Transcriber, name: str) -> None:
        self.inner, self.called = inner, Called(name)
        self.sample_rate = inner.sample_rate

    def transcribe(self, pcm: bytes, *, final: bool = True, prompt: str = "") -> str:
        text = self.inner.transcribe(pcm, final=final, prompt=prompt)
        return text if prompt else self.called(text)  # (with a prompt it is not the beginning)

    def warm(self) -> None:
        self.inner.warm()


# ---------------------------------------------------------------- fake


@dataclass
class FakeCall:
    duration_ms: float
    final: bool
    prompt: str
    text: str
    started: float = field(default_factory=time.monotonic)


def dominant_tone_hz(pcm: bytes, sample_rate: int = SAMPLE_RATE, frame_ms: int = 30) -> tuple[float, float]:
    """(frequency over the loud frames, seconds of loud audio) from zero crossings with
    hysteresis. Good enough to tell synthetic sine "words" apart, also under mild noise."""
    s = pcm_samples(pcm)
    n = int(sample_rate * frame_ms / 1000)
    frames = [s[i : i + n] for i in range(0, len(s) - n + 1, n)]
    rms = [math.sqrt(sum(x * x for x in f) / len(f)) for f in frames]
    if not rms or max(rms) < 300:  # ~ -40 dBFS: nothing loud
        return 0.0, 0.0
    loud_thr = max(300.0, 0.3 * max(rms))
    cycles, span, loud_frames = 0, 0, 0
    state, first, last, count = 0, -1, -1, 0

    def close_run() -> None:
        nonlocal cycles, span, first, last, count
        if count >= 2:  # frequency = whole cycles between first and last up-crossing
            cycles += count - 1
            span += last - first
        first, last, count = -1, -1, 0

    for k, (f, r) in enumerate(zip(frames, rms, strict=True)):
        if r < loud_thr:
            state = 0  # don't count a crossing across a quiet gap
            close_run()
            continue
        loud_frames += 1
        h = 0.3 * r
        for j, x in enumerate(f):
            if x > h:
                if state < 0:
                    pos = k * n + j
                    first = pos if first < 0 else first
                    last = pos
                    count += 1
                state = 1
            elif x < -h:
                state = -1
    close_run()
    loud_s = loud_frames * n / sample_rate
    return (cycles * sample_rate / span if span else 0.0), loud_s


class FakeTranscriber(Transcriber):
    """Scripted transcriber for tests.

    by_tone: {frequency_hz: "text"}: the segment's dominant sine frequency picks the text
             (within `tolerance`, relative). Finals return all the words; partials reveal
             `words_per_second` x seconds of loud audio (at least one word).
    fn:      fn(pcm, final, prompt) -> text, for anything else (e.g. long-utterance tests).
    delay_ms: simulated compute time per call (time.sleep, so it really blocks a thread).
    Every call is logged in `calls`.
    """

    def __init__(
        self,
        by_tone: dict[float, str] | None = None,
        fn: Callable[[bytes, bool, str], str] | None = None,
        *,
        words_per_second: float = 4.0,
        delay_ms: float = 0.0,
        tolerance: float = 0.1,
    ) -> None:
        if (by_tone is None) == (fn is None):
            raise ValueError("give exactly one of by_tone or fn")
        self.by_tone = by_tone or {}
        self.fn = fn
        self.words_per_second = words_per_second
        self.delay_ms = delay_ms
        self.tolerance = tolerance
        self.calls: list[FakeCall] = []
        self._lock = threading.Lock()
        self.concurrent = 0
        self.max_concurrent = 0

    def transcribe(self, pcm: bytes, *, final: bool = True, prompt: str = "") -> str:
        with self._lock:
            self.concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent)
        try:
            if self.delay_ms:
                time.sleep(self.delay_ms / 1000.0)
            text = self.fn(pcm, final, prompt) if self.fn else self._by_tone(pcm, final)
        finally:
            with self._lock:
                self.concurrent -= 1
        self.calls.append(FakeCall(len(pcm) / 2 * 1000.0 / self.sample_rate, final, prompt, text))
        return text

    def _by_tone(self, pcm: bytes, final: bool) -> str:
        hz, loud_s = dominant_tone_hz(pcm, self.sample_rate)
        if not hz:
            return ""
        best = min(self.by_tone, key=lambda f: abs(f - hz))
        if abs(best - hz) > self.tolerance * best:
            return ""
        words = self.by_tone[best].split()
        if final:
            return " ".join(words)
        k = max(1, min(len(words), round(loud_s * self.words_per_second)))
        return " ".join(words[:k])

    def warm(self) -> None:
        pass
