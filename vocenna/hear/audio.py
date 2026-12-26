"""Audio frames and sources for streaming speech.

The pipeline's unit is an `AudioFrame`: 16-bit little-endian mono PCM (16 kHz by default)
plus the monotonic time (`now_ms()` scale) at which its first sample was captured, so
speech-end times can be compared with action times to measure the latency.

Sources:
  MicSource      live microphone via `sounddevice` (lazy import). The app or the
                 terminal it runs in needs the Microphone permission.
  ArraySource    numpy arrays, bytes or lists, cut into frames; optional real-time pacing
  WavFileSource  a .wav file (stdlib `wave`; numpy only if it must convert/resample)

Nothing here imports numpy at module level.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import math
import os
import sys
import wave
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from ..core.types import now_ms

SAMPLE_RATE = 16_000
FRAME_MS = 30
SILENCE_DB = -100.0


@dataclass(frozen=True)
class AudioFrame:
    pcm: bytes  # int16 little-endian, mono
    start_ms: float  # now_ms() time of the first sample
    sample_rate: int = SAMPLE_RATE

    @property
    def n_samples(self) -> int:
        return len(self.pcm) // 2

    @property
    def duration_ms(self) -> float:
        return self.n_samples * 1000.0 / self.sample_rate

    @property
    def end_ms(self) -> float:
        return self.start_ms + self.duration_ms


# ---------------------------------------------------------------- PCM helpers


def pcm_samples(pcm: bytes) -> array.array:
    """int16 samples of little-endian PCM as an array('h') (native order)."""
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def samples_to_pcm(samples: array.array) -> bytes:
    if sys.byteorder == "big":
        samples = array.array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def rms_dbfs(pcm: bytes) -> float:
    """RMS level in dB relative to full scale (0 dBFS = full-scale square wave).
    Digital silence returns SILENCE_DB (-100)."""
    s = pcm_samples(pcm)
    if not s:
        return SILENCE_DB
    ms = sum(x * x for x in s) / len(s)
    if ms <= 0:
        return SILENCE_DB
    return max(SILENCE_DB, 10.0 * math.log10(ms / (32768.0 * 32768.0)))


def to_pcm16(data: Any) -> bytes:
    """Convert audio to int16 little-endian mono PCM bytes.

    Accepts bytes-like (assumed already int16 LE), numpy arrays (float in [-1, 1] or
    integer; 2-D arrays are averaged to mono over the last axis) and sequences of numbers
    (floats are taken as [-1, 1], ints as int16 values).
    """
    if isinstance(data, (bytes, bytearray, memoryview)):
        b = bytes(data)
        return b[: len(b) // 2 * 2]
    if hasattr(data, "dtype"):  # numpy, imported lazily
        import numpy as np

        arr = np.asarray(data)
        is_float = arr.dtype.kind == "f"
        if arr.ndim == 2:
            arr = arr.astype(np.float64).mean(axis=1)
        arr = np.round(np.clip(arr, -1.0, 1.0) * 32767.0) if is_float else np.round(arr)
        return np.clip(arr, -32768, 32767).astype("<i2").tobytes()
    seq = list(data)
    if any(isinstance(x, float) for x in seq):
        ints = [max(-32768, min(32767, round(max(-1.0, min(1.0, float(x))) * 32767))) for x in seq]
    else:
        ints = [max(-32768, min(32767, int(x))) for x in seq]
    return samples_to_pcm(array.array("h", ints))


def split_frames(pcm: bytes, sample_rate: int, frame_ms: int) -> list[bytes]:
    """Cut PCM into frames of frame_ms; the last one is zero-padded to full length."""
    n = int(sample_rate * frame_ms / 1000) * 2
    if n <= 0:
        raise ValueError("frame too short")
    out = [pcm[i : i + n] for i in range(0, len(pcm), n)]
    if out and len(out[-1]) < n:
        out[-1] = out[-1] + b"\x00" * (n - len(out[-1]))
    return out


# ---------------------------------------------------------------- sources


class AudioSource(ABC):
    sample_rate: int = SAMPLE_RATE
    frame_ms: int = FRAME_MS

    @abstractmethod
    def frames(self) -> AsyncIterator[AudioFrame]:
        """Yield frames as they are captured, in order, until the source ends (files,
        arrays) or the consumer stops iterating (microphone)."""


class ArraySource(AudioSource):
    """Frames from in-memory audio (tests, recorded fixtures).

    realtime=False: frames are yielded as fast as the consumer takes them (with a
    cooperative yield between frames); timestamps are still spaced by frame_ms from
    `start_ms` (default: now_ms() when iteration starts), i.e. they are in audio time.
    realtime=True: each frame is released when it would have finished recording, at
    `speed` times real time.
    """

    def __init__(
        self,
        data: Any,
        *,
        sample_rate: int = SAMPLE_RATE,
        frame_ms: int = FRAME_MS,
        realtime: bool = False,
        speed: float = 1.0,
        start_ms: float | None = None,
    ) -> None:
        self.pcm = to_pcm16(data)
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.realtime = realtime
        self.speed = speed
        self.start_ms = start_ms

    @property
    def duration_ms(self) -> float:
        return len(self.pcm) / 2 * 1000.0 / self.sample_rate

    async def frames(self) -> AsyncIterator[AudioFrame]:
        chunks = split_frames(self.pcm, self.sample_rate, self.frame_ms)
        t0 = now_ms() if self.start_ms is None else self.start_ms
        wall0 = now_ms()
        for i, chunk in enumerate(chunks):
            if self.realtime:
                due = wall0 + (i + 1) * self.frame_ms / self.speed
                delay = due - now_ms()
                await asyncio.sleep(max(0.0, delay) / 1000.0)
            else:
                await asyncio.sleep(0)
            yield AudioFrame(chunk, t0 + i * self.frame_ms, self.sample_rate)


def read_wav(path: str, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Read a .wav file as int16 LE mono PCM at `sample_rate` (numpy only if converting)."""
    with wave.open(path, "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if ch == 1 and width == 2 and rate == sample_rate:
        return raw
    import numpy as np

    if width == 1:
        x = (np.frombuffer(raw, np.uint8).astype(np.float64) - 128.0) / 128.0
    elif width == 2:
        x = np.frombuffer(raw, "<i2").astype(np.float64) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
        v = np.where(v & 0x800000, v - 0x1000000, v)
        x = v.astype(np.float64) / 8388608.0
    elif width == 4:
        x = np.frombuffer(raw, "<i4").astype(np.float64) / 2147483648.0
    else:
        raise ValueError(f"unsupported sample width {width}")
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if rate != sample_rate and len(x):
        # linear interpolation: fine for speech at 16 kHz input to ASR; not audiophile
        n_out = round(len(x) * sample_rate / rate)
        x = np.interp(np.arange(n_out) * rate / sample_rate, np.arange(len(x)), x)
    return to_pcm16(x.astype(np.float32))


class WavFileSource(ArraySource):
    def __init__(
        self,
        path: str,
        *,
        sample_rate: int = SAMPLE_RATE,
        frame_ms: int = FRAME_MS,
        realtime: bool = False,
        speed: float = 1.0,
        start_ms: float | None = None,
    ) -> None:
        self.path = path
        super().__init__(
            read_wav(path, sample_rate),
            sample_rate=sample_rate,
            frame_ms=frame_ms,
            realtime=realtime,
            speed=speed,
            start_ms=start_ms,
        )


def write_wav(path: str, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)


class MicSource(AudioSource):
    """Live microphone via sounddevice (PortAudio), int16 mono, one callback per frame.

    The PortAudio callback runs on its own thread; frames are handed to the event loop
    with call_soon_threadsafe. If the consumer falls behind by more than
    `max_queue_frames`, the oldest frames are dropped (counted in `dropped`) so latency
    never grows without bound. Frame timestamps: callback time minus frame duration.
    """

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        frame_ms: int = FRAME_MS,
        device: int | str | None = None,
        max_queue_frames: int = 100,
    ) -> None:
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.device = device
        self.max_queue_frames = max_queue_frames
        self.dropped = 0
        self.overflows = 0

    async def frames(self) -> AsyncIterator[AudioFrame]:
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        q: asyncio.Queue[AudioFrame] = asyncio.Queue()
        blocksize = int(self.sample_rate * self.frame_ms / 1000)

        def put(frame: AudioFrame) -> None:
            if q.qsize() >= self.max_queue_frames:
                q.get_nowait()
                self.dropped += 1
            q.put_nowait(frame)

        def callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            end = now_ms()
            if status:
                self.overflows += 1
            pcm = bytes(indata)
            if sys.byteorder == "big":  # PortAudio delivers native-endian int16
                native = array.array("h")
                native.frombytes(pcm)
                pcm = samples_to_pcm(native)
            dur = len(pcm) / 2 * 1000.0 / self.sample_rate
            loop.call_soon_threadsafe(put, AudioFrame(pcm, end - dur, self.sample_rate))

        stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            blocksize=blocksize,
            channels=1,
            dtype="int16",
            latency="low",
            device=self.device,
            callback=callback,
        )
        await asyncio.to_thread(stream.start)
        try:
            while True:
                yield await q.get()
        finally:
            try:
                stream.stop()
            finally:
                stream.close()


class HelperMicSource(AudioSource):
    """The microphone through a helper program that writes raw 16 kHz mono 16-bit PCM to its
    stdout. Used with `vocenna-mic` from Vocenna.app, which records with macOS voice processing so
    the Mac's own speaker output (music, a video) is removed from what is heard. That output is written
    to a second pipe in the same form, while there is any, and goes to `played` (its time, its samples)."""

    def __init__(self, helper: str, *args: str, sample_rate: int = SAMPLE_RATE, frame_ms: int = FRAME_MS,
                 played: Callable[[float, bytes], None] | None = None) -> None:
        self.helper, self.args, self.played = helper, list(args), played
        self.sample_rate, self.frame_ms = sample_rate, frame_ms
        self._proc: asyncio.subprocess.Process | None = None

    def expect_sound(self) -> None:
        """Vocenna is about to speak: the helper stops hearing the speakers before that, not a second into it."""
        if self._proc is not None and self._proc.returncode is None and self._proc.stdin is not None:
            with contextlib.suppress(OSError, RuntimeError):
                self._proc.stdin.write(b"speak\n")

    async def frames(self) -> AsyncIterator[AudioFrame]:
        size = int(self.sample_rate * self.frame_ms / 1000) * 2
        ours, theirs = os.pipe()
        try:
            proc = self._proc = await asyncio.create_subprocess_exec(
                self.helper, *self.args, "--played", str(theirs), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, pass_fds=(theirs,))
        except BaseException:
            os.close(ours)
            raise
        finally:
            os.close(theirs)
        assert proc.stdout is not None
        playing = asyncio.create_task(self._read_played(ours, size))
        try:
            while True:
                try:
                    pcm = await proc.stdout.readexactly(size)
                except asyncio.IncompleteReadError as e:
                    raise RuntimeError(f"the microphone helper stopped (exit code {proc.returncode})") from e
                yield AudioFrame(pcm, now_ms() - self.frame_ms, self.sample_rate)
        finally:
            playing.cancel()
            if proc.returncode is None:
                proc.terminate()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), 2.0)

    async def _read_played(self, pipe: int, size: int) -> None:
        reader = asyncio.StreamReader()
        way, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(pipe, "rb", 0))
        try:
            with contextlib.suppress(asyncio.IncompleteReadError):
                while True:
                    pcm = await reader.readexactly(size)
                    if self.played is not None:
                        self.played(now_ms() - self.frame_ms, pcm)
        finally:
            way.close()
