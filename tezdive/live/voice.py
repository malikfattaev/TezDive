"""TezDive's voice: speaks what the agent says (`AgentSaid`) and how a task ended.

Speech comes from MiniCPM-o when its server is running, otherwise from the macOS system voice.
While TezDive speaks, `speaking` is true so the microphone can be muted (it would hear itself).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from ..core.events import AgentSaid, EventBus, SpeechPartial, TaskStatus
from ..core.types import now_ms
from ..hear.audio import AudioFrame, AudioSource
from .omni_ws import OUT_SAMPLE_RATE, OmniSession

log = logging.getLogger("tezdive.live")

Synth = Callable[[str], Awaitable[bytes]]  # sentence -> float32 mono PCM at OUT_SAMPLE_RATE
Player = Callable[[bytes], Awaitable[None]]


def spoken_form(text: str, max_chars: int = 160) -> str:
    """What to say aloud for a message: its first sentence or two, without symbols that read
    badly."""
    text = " ".join(re.sub(r"[`*_#>|]", "", text).split())
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[: end + 1] if end > 40 else cut.rsplit(" ", 1)[0] + "."


async def play_f32(pcm: bytes, sample_rate: int = OUT_SAMPLE_RATE) -> None:
    """Play float32 mono PCM on the default output and wait until it has finished."""
    import numpy as np
    import sounddevice as sd

    data = np.frombuffer(pcm[: len(pcm) // 4 * 4], dtype="<f4")

    def run() -> None:
        sd.play(data, samplerate=sample_rate, blocking=True)

    try:
        await asyncio.to_thread(run)
    except asyncio.CancelledError:
        sd.stop()
        raise


async def system_say(text: str) -> None:
    """The macOS system voice (used when the live model is not available)."""
    proc = await asyncio.create_subprocess_exec("say", text)
    try:
        await proc.wait()
    except asyncio.CancelledError:
        proc.terminate()
        raise


class Voice:
    def __init__(
        self,
        bus: EventBus,
        *,
        omni: OmniSession | None = None,
        player: Player = play_f32,
        fallback: Callable[[str], Awaitable[None]] | None = system_say,
        speak_done: bool = True,
        tail_ms: float = 250.0,
    ) -> None:
        self.bus, self.omni, self.player, self.fallback = bus, omni, player, fallback
        self.speak_done = speak_done
        self.tail_ms = tail_ms  # room echo: keep the microphone muted a moment longer
        self._until_ms = 0.0
        self._active = False
        self._pending: deque[str] = deque(maxlen=2)  # newest wins: never a backlog of speech
        self._wake = asyncio.Event()
        self._current: asyncio.Task[None] | None = None
        self.spoken: list[dict[str, Any]] = []  # timings, for logs and evals
        self._q = bus.subscribe(AgentSaid, TaskStatus, SpeechPartial)
        self._last_said = ""

    @property
    def speaking(self) -> bool:
        return self._active or now_ms() < self._until_ms

    async def run(self) -> None:
        worker = asyncio.create_task(self._speak_loop())
        try:
            while True:
                ev = await self._q.get()
                if isinstance(ev, AgentSaid):
                    self._queue(ev.text)
                elif isinstance(ev, TaskStatus):
                    if ev.state == "done" and self.speak_done and ev.message or ev.state in ("failed", "needs_input") and ev.message:
                        self._queue(ev.message)
                elif isinstance(ev, SpeechPartial) and self._current is not None:
                    self._pending.clear()
                    self._current.cancel()  # the user is talking: stop talking over them
        finally:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await worker

    def _queue(self, text: str) -> None:
        text = spoken_form(text)
        if not text or text == self._last_said:
            return  # e.g. a `say` line repeated as the done summary
        self._last_said = text
        self._pending.append(text)
        self._wake.set()

    async def _speak_loop(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._pending:
                text = self._pending.popleft()
                self._current = asyncio.create_task(self._speak(text))
                try:
                    await self._current
                except asyncio.CancelledError:
                    if not self._current.cancelled():
                        raise  # we are being shut down, not interrupted by the user
                except Exception as e:  # noqa: BLE001 - never let speech break the agent
                    log.warning("could not speak: %s", e)
                finally:
                    self._current = None
                    self._active = False
                    self._until_ms = now_ms() + self.tail_ms

    async def _speak(self, text: str) -> None:
        t0 = now_ms()
        self._active = True  # mute the microphone from now: generation is quick, playback follows
        record: dict[str, Any] = {"text": text, "voice": "system"}
        if self.omni is not None:
            try:
                reply = await self.omni.speak(text)
                if reply.audio:
                    record.update(voice="minicpm", ready_ms=round(now_ms() - t0),
                                  audio_s=round(reply.audio_seconds, 2))
                    self.spoken.append(record)
                    await self.player(reply.audio)
                    return
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - fall back to the system voice
                log.warning("live model voice failed (%s); using the system voice", e)
        self.spoken.append(record)
        if self.fallback is not None:
            await self.fallback(text)


class MutedWhile(AudioSource):
    """Wraps a microphone: frames become silence while `muted()` is true (TezDive speaking)."""

    def __init__(self, source: AudioSource, muted: Callable[[], bool]) -> None:
        self.source, self.muted = source, muted

    async def frames(self) -> AsyncIterator[AudioFrame]:
        async for frame in self.source.frames():
            if self.muted():
                frame = AudioFrame(b"\x00" * len(frame.pcm), frame.start_ms, frame.sample_rate)
            yield frame
