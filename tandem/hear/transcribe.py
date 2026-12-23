"""Speech-to-text backends behind one small, blocking interface.

    text = transcriber.transcribe(pcm, final=False, prompt="already committed words")

`pcm` is int16 LE mono at `sample_rate` (16 kHz). Calls are blocking: the streamer runs
them with asyncio.to_thread and never runs two at once (whisper contexts are not
re-entrant, and on 2-8 cores two concurrent decodes are each slower than one).

  WhisperCppTranscriber    whisper.cpp via pywhispercpp (lazy import). Default.
  FasterWhisperTranscriber CTranslate2 via faster-whisper (lazy import). Alternative.
  FakeTranscriber          tests: maps synthetic audio (tone frequency) or a callable
                           to scripted text, with optional simulated compute time.

Neither real backend is exercised in the sandbox (no model downloads, 2 CPU cores);
tests that would need them are marked `network`.
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .audio import SAMPLE_RATE, pcm_samples

_NON_SPEECH = re.compile(r"\[[^\]]*\]|\([^)]*\)|♪+|\*[^*]*\*")


def clean_text(text: str) -> str:
    """Drop whisper's non-speech tags ([BLANK_AUDIO], (music), ♪, *laughs*), squeeze spaces."""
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


# ---------------------------------------------------------------- whisper.cpp


class WhisperCppTranscriber(Transcriber):
    """whisper.cpp through pywhispercpp (`pip install pywhispercpp`; Metal on Apple silicon
    when built with it). `model` is a ggml model name pywhispercpp knows ("base.en",
    "small.en", quantized variants such as "base.en-q5_1") or a path to a ggml .bin file.
    pywhispercpp downloads named models on first use.

    Partials use single_segment + no_context (faster, no carry-over); finals use the
    defaults. `audio_ctx_partials` (experimental, off) shrinks the encoder window to the
    clip length for partials, which can make short clips several times faster at some
    accuracy cost. MEASURE before enabling.
    UNTESTED HERE: no whisper.cpp build or models in the sandbox.
    """

    def __init__(
        self,
        model: str = "base.en",
        *,
        models_dir: str | None = None,
        n_threads: int | None = None,
        language: str = "en",
        audio_ctx_partials: bool = False,
        extra_params: dict[str, Any] | None = None,
    ) -> None:
        self.model_name = model
        self.models_dir = models_dir
        self.n_threads = n_threads or max(1, min(8, (os.cpu_count() or 2) - 1))
        self.language = language
        self.audio_ctx_partials = audio_ctx_partials
        self.extra_params = extra_params or {}
        self._model: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        if self._model is None:
            from pywhispercpp.model import Model

            kwargs: dict[str, Any] = {
                "n_threads": self.n_threads,
                "print_progress": False,
                "print_realtime": False,
                "print_timestamps": False,
            }
            if self.models_dir:
                kwargs["models_dir"] = self.models_dir
            self._model = Model(self.model_name, **kwargs)
        return self._model

    def transcribe(self, pcm: bytes, *, final: bool = True, prompt: str = "") -> str:
        audio = pcm_to_float32(pcm)
        params: dict[str, Any] = {"language": self.language, **self.extra_params}
        if prompt:
            params["initial_prompt"] = prompt[-400:]
        if not final:
            params.update(single_segment=True, no_context=True)
            if self.audio_ctx_partials:
                # encoder frames: 1500 per 30 s; keep a margin, whisper misbehaves when tight
                params["audio_ctx"] = min(1500, int(len(audio) / self.sample_rate * 50) + 64)
        with self._lock:
            segments = self._load().transcribe(audio, **params)
        return clean_text("".join(getattr(s, "text", str(s)) for s in segments))


# ---------------------------------------------------------------- faster-whisper


class FasterWhisperTranscriber(Transcriber):
    """faster-whisper (CTranslate2; `pip install faster-whisper`). On a Mac it runs on CPU
    only (int8). Greedy decoding (beam 1) for partials and, by default, for finals too:
    beam 5 is a little more accurate and noticeably slower. UNTESTED HERE."""

    def __init__(
        self,
        model: str = "base.en",
        *,
        device: str = "auto",
        compute_type: str = "int8",
        language: str = "en",
        beam_size_final: int = 1,
        cpu_threads: int = 0,
    ) -> None:
        self.model_name = model
        self.device = device
        self.compute_type = compute_type
        self.language = language
        self.beam_size_final = beam_size_final
        self.cpu_threads = cpu_threads
        self._model: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        if self._model is None:
            from faster_whisper import WhisperModel

            self._model = WhisperModel(
                self.model_name, device=self.device, compute_type=self.compute_type,
                cpu_threads=self.cpu_threads,
            )
        return self._model

    def transcribe(self, pcm: bytes, *, final: bool = True, prompt: str = "") -> str:
        audio = pcm_to_float32(pcm)
        with self._lock:
            segments, _info = self._load().transcribe(
                audio,
                language=self.language,
                beam_size=self.beam_size_final if final else 1,
                initial_prompt=prompt[-400:] or None,
                condition_on_previous_text=False,
                vad_filter=False,
                without_timestamps=True,
            )
            text = "".join(s.text for s in segments)
        return clean_text(text)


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
