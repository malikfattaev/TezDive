"""Streaming speech-to-text with the recogniser that is part of macOS 26 and later, through the
small helper `tezdive-ear` (app/macos/Speech/main.swift). Free, no key, and the microphone audio
stays on this Mac.

It publishes the same events as `SonioxSpeech`: words while the user is still speaking, the part
of them that has stopped changing (`SpeechPartial.stable`), and the whole sentence at the end.

The tests here use a stand-in for the helper. The real one was run on sound files (never a real
microphone) with `python -m tezdive.live.timeline --apple`; results in docs/notes/live.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..core.events import EventBus, SpeechFinal, SpeechPartial
from ..core.interfaces import LatencyRecorder, SpeechSource
from ..core.types import now_ms
from .audio import AudioSource
from .soniox import Utterance

log = logging.getLogger("tezdive.hear")

HELPER = "tezdive-ear"
# reasons the helper gives that trying again will not change
_HOPELESS = {"arguments", "unavailable", "not-installed", "not-allowed"}


class AppleSpeechError(RuntimeError):
    def __init__(self, message: str, reason: str = "failed") -> None:
        super().__init__(message)
        self.reason = reason


def find_helper() -> str | None:
    """The helper program: TEZDIVE_EAR_HELPER, or beside the microphone helper in TezDive.app, or
    as built by app/macos/build.sh."""
    mic = os.environ.get("TEZDIVE_MIC_HELPER", "")
    places = [os.environ.get("TEZDIVE_EAR_HELPER", ""), str(Path(mic).with_name(HELPER)) if mic else "",
              str(Path(__file__).parents[2] / "app/macos/build" / HELPER)]
    return next((p for p in places if p and os.path.isfile(p) and os.access(p, os.X_OK)), None)


def language() -> str:
    """The language to listen for: TEZDIVE_APPLE_LOCALE ("en-IN"), else the first of
    TEZDIVE_LANGUAGES; a language with no country gets this Mac's country from the helper."""
    first = os.environ.get("TEZDIVE_LANGUAGES", "").split(",")[0].strip()
    return os.environ.get("TEZDIVE_APPLE_LOCALE", "").strip() or first or "en"


async def problem(helper: str | None = None, locale: str | None = None, timeout_s: float = 5.0) -> str | None:
    """Why Apple's recogniser cannot be used here, as a sentence, or None when it can. Downloads
    nothing and asks for nothing."""
    helper = helper or find_helper()
    if helper is None:
        return f"the helper {HELPER} is not here (app/macos/build.sh builds it)"
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            helper, "--check", "--locale", locale or language(), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
        answer = json.loads(out.decode().strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, TimeoutError) as e:
        if proc is not None and proc.returncode is None:
            proc.kill()
        return f"{HELPER} did not answer ({type(e).__name__})"
    if answer.get("t") == "error":
        return str(answer.get("message"))
    if not answer.get("installed"):
        name = answer.get("locale")
        return f"Apple's speech model for {name} is not on this Mac yet ({helper} --install --locale {name} gets it)"
    return None


class AppleSpeech(SpeechSource):
    def __init__(
        self,
        source: AudioSource,
        bus: EventBus,
        *,
        helper: str | None = None,
        locale: str | None = None,
        terms: Iterable[str] = (),
        latency: LatencyRecorder | None = None,
        pause_s: float = 0.5,  # no new words for this long ends it (looks_unfinished keeps half sentences)
        settle_ms: float = 350.0,
        tick_s: float = 0.1,  # how often to re-check what has settled when no words arrive
        max_restarts: int = 5,  # in a row, with nothing heard in between
    ) -> None:
        self.source, self.bus, self.latency = source, bus, latency
        self.helper, self.locale = helper or find_helper(), locale or language()
        self.terms = [t for t in dict.fromkeys(terms) if t][:300]
        self.pause_s, self.settle_ms, self.tick_s = pause_s, settle_ms, tick_s
        self.max_restarts, self.restarts = max_restarts, 0
        self._in_a_row = 0
        self._audio_start_ms: float | None = None  # wall-clock time of the helper's first sample
        self._next_id = 0
        self._utt = Utterance(settle_ms)
        self._shown = ("", "")
        self._changed_ms = 0.0

    async def run(self) -> None:
        """Listen until cancelled. The microphone is read without a break, so what is said while
        a helper that died is being replaced is not lost."""
        if self.helper is None:
            raise AppleSpeechError(f"{HELPER} was not found", "unavailable")
        audio: asyncio.Queue[tuple[bytes, float] | None] = asyncio.Queue()
        pump = asyncio.create_task(self._pump(audio))
        try:
            while not await self._listen(audio, pump):
                self.restarts += 1
                self._in_a_row += 1
                if self._in_a_row > self.max_restarts:
                    raise AppleSpeechError(f"{HELPER} keeps stopping")
                log.warning("%s stopped; starting it again", HELPER)
                await asyncio.sleep(min(2.0, 0.1 * 2 ** (self._in_a_row - 1)))
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pump

    async def _pump(self, audio: asyncio.Queue[tuple[bytes, float] | None]) -> None:
        try:
            async for frame in self.source.frames():
                audio.put_nowait((frame.pcm, frame.start_ms))
        finally:
            audio.put_nowait(None)

    async def _listen(self, audio: asyncio.Queue[tuple[bytes, float] | None], pump: asyncio.Task[None]) -> bool:
        """One helper process. True when the sound itself ended, False when the helper died."""
        assert self.helper is not None
        proc = await asyncio.create_subprocess_exec(
            self.helper, "--locale", self.locale, "--pause", str(self.pause_s), "--hints",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=1 << 20)
        assert proc.stdin is not None and proc.stdout is not None
        self._audio_start_ms = None
        ended = False
        sender = asyncio.create_task(self._send(proc.stdin, audio))
        line: asyncio.Future[bytes] | None = None
        try:
            while True:
                if line is None:
                    line = asyncio.ensure_future(proc.stdout.readline())
                done, _ = await asyncio.wait({line}, timeout=self.tick_s)
                if pump.done() and not pump.cancelled() and pump.exception() is not None:
                    raise pump.exception()  # type: ignore[misc]  # e.g. the microphone failed
                if not done:
                    self._tick()
                    continue
                raw, line = line.result(), None
                if not raw:
                    ended = sender.done() and not sender.cancelled() and sender.exception() is None
                    break
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                self._message(msg)
        finally:
            for task in (sender, line):
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), 2.0)
        # keep what was heard: the next helper carries on from here
        self._utt.final, self._utt.tail, self._utt.last_end_ms = self._utt.final + self._utt.tail, "", None
        if ended:
            self._finish()
        return ended

    async def _send(self, stdin: asyncio.StreamWriter, audio: asyncio.Queue[tuple[bytes, float] | None]) -> None:
        """Ends normally only when the sound has ended."""
        stdin.write(json.dumps(self.terms).encode() + b"\n")
        while (item := await audio.get()) is not None:
            if self._audio_start_ms is None:
                self._audio_start_ms = item[1]
            try:
                stdin.write(item[0])
                await stdin.drain()
            except (ConnectionError, RuntimeError):
                await asyncio.Event().wait()  # it died: the reader sees that and stops us
        stdin.close()

    def _message(self, msg: dict[str, Any]) -> None:
        kind = msg.get("t")
        if kind == "error":
            reason = str(msg.get("reason"))
            if reason in _HOPELESS:
                raise AppleSpeechError(str(msg.get("message")), reason)
            log.warning("%s: %s", HELPER, msg.get("message"))
        elif kind in ("partial", "final"):
            text, final = str(msg.get("text") or ""), kind == "final"
            if final and self._utt.final and text and not text[0].isspace():
                text = " " + text
            ends = [w[2] for w in msg.get("words") or [] if w[2] >= 0 and str(w[0]).strip()]
            self._utt.feed([{"text": text, "is_final": final, "end_ms": ends[-1] if ends else None}])
            self._in_a_row = 0
            self._tick()
        elif kind == "end":
            self._finish()

    def _tick(self) -> None:
        """Say what has been heard, if that or the part of it that has settled is new."""
        text, now = self._utt.text, now_ms()
        if not text:
            return
        stable = self._utt.stable(now).strip()
        if text != self._shown[0]:
            self._changed_ms = now
        elif not self._utt.tail and now - self._changed_ms > (self.pause_s + 0.25) * 1000:
            # Apple marked every word final by itself, and the helper's "end" will not come: it
            # only says that when its own request to finish brings the last words
            self._finish()
            return
        elif now - self._changed_ms > (self.pause_s + 1.5) * 1000:
            self._finish()  # the helper never said it was over (it was replaced half way)
            return
        if text != self._shown[0] or len(stable) > len(self._shown[1]):
            self._shown = (text, stable)
            self.bus.publish(SpeechPartial(text, self._next_id, stable=stable))

    def _finish(self) -> None:
        utt, self._utt, self._shown = self._utt, Utterance(self.settle_ms), ("", "")
        if not utt.text:
            return
        end_ms = 0.0
        if self._audio_start_ms is not None and utt.last_end_ms is not None:
            end_ms = self._audio_start_ms + utt.last_end_ms
        if self.latency is not None and end_ms:
            with contextlib.suppress(Exception):
                self.latency.mark("speech_end_to_final", now_ms() - end_ms, engine="apple")
        self.bus.publish(SpeechFinal(utt.text, self._next_id, speech_end_ms=end_ms))
        self._next_id += 1
