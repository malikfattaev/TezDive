"""A microphone stand-in that plays prepared speech on request, in real time. Used for voice
evals and demos: the rest of live mode cannot tell it from a real microphone."""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
from collections import deque
from collections.abc import AsyncIterator, Callable

from ..core.events import EventBus, SpeechFinal, SpeechPartial
from ..core.types import now_ms
from ..hear.audio import FRAME_MS, SAMPLE_RATE, AudioFrame, AudioSource, read_wav


def synthesize(text: str, voice: str | None = None) -> bytes:
    """Speech for `text` as 16 kHz mono PCM, from the macOS `say` command."""
    with tempfile.TemporaryDirectory(prefix="tezdive-say-") as d:
        aiff, wav = os.path.join(d, "say.aiff"), os.path.join(d, "say.wav")
        cmd = ["say", "-o", aiff, *(["-v", voice] if voice else []), text]
        subprocess.run(cmd, check=True)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{SAMPLE_RATE}", "-c", "1", aiff, wav],
                       check=True)
        return read_wav(wav)


class ScriptedMic(AudioSource):
    """Yields silence at the pace of a real microphone; `speak()` queues audio to play next."""

    def __init__(self, *, sample_rate: int = SAMPLE_RATE, frame_ms: int = FRAME_MS) -> None:
        self.sample_rate, self.frame_ms = sample_rate, frame_ms
        self._frame_bytes = int(sample_rate * frame_ms / 1000) * 2
        self._pending: deque[bytes] = deque()
        self.last_speech_end_ms = 0.0  # when the newest queued speech finished playing

    def speak(self, pcm: bytes) -> None:
        for i in range(0, len(pcm), self._frame_bytes):
            chunk = pcm[i:i + self._frame_bytes]
            self._pending.append(chunk + b"\x00" * (self._frame_bytes - len(chunk)))

    @property
    def speaking(self) -> bool:
        return bool(self._pending)

    async def frames(self) -> AsyncIterator[AudioFrame]:
        quiet = b"\x00" * self._frame_bytes
        period = self.frame_ms / 1000
        loop = asyncio.get_running_loop()
        due = loop.time()
        while True:
            due += period
            delay = due - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            start = now_ms() - self.frame_ms
            if self._pending:
                pcm = self._pending.popleft()
                if not self._pending:
                    self.last_speech_end_ms = now_ms()
            else:
                pcm = quiet
            yield AudioFrame(pcm, start, self.sample_rate)


async def speak_text(
    bus: EventBus, text: str, utterance_id: int = 1, *, final: str | None = None, pace: float = 1.0,
    word_s: float = 0.36, heard_s: float = 0.25, settle_s: float = 0.45, endpoint_s: float = 1.0,
    on_word: Callable[[int, str], None] | None = None,
) -> None:
    """`text` as a streaming recogniser would report it, with no sound at all: each word
    `heard_s` after it was said, settled `settle_s` later, the end `endpoint_s` after the last
    word. `final`: the last version, when it differs. `pace` scales every time; `on_word(i, word)`
    is called as word i (from 1) is said."""
    loop = asyncio.get_running_loop()
    words, start, t = text.split(), loop.time(), 0.0
    said: list[float] = []
    for w in words:
        t += word_s
        said.append(t * pace)
        t += 0.25 if w[-1] in ",.;?!" else 0.0
    done, seen = 0, ("", "")
    while (now := loop.time() - start) < (t + endpoint_s) * pace:
        while done < len(words) and said[done] <= now:
            done += 1
            if on_word is not None:
                on_word(done, words[done - 1])
        heard = " ".join(w for w, at in zip(words, said, strict=True) if at + heard_s * pace <= now)
        firm = " ".join(w for w, at in zip(words, said, strict=True) if at + (heard_s + settle_s) * pace <= now)
        if heard and (heard, firm) != seen:
            seen = (heard, firm)
            bus.publish(SpeechPartial(heard, utterance_id, stable=firm))
        await asyncio.sleep(0.03 * pace)
    bus.publish(SpeechFinal(final or text, utterance_id))
