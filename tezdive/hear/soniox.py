"""Streaming speech-to-text through Soniox's real-time WebSocket API.

Unlike the local Whisper pipeline, words come back while the user is still speaking and each
one is marked final once it will not change, so the rest of TezDive can start on the first part
of a request before the sentence is over (`SpeechPartial.stable`).

The microphone audio leaves this machine while listening is on. Key: SONIOX_API_KEY
(https://console.soniox.com). Protocol facts are from docs.soniox.com, December 2026:
the key goes in the Authorization header, the first message is the config, audio follows as
binary frames, final tokens are sent once, non-final tokens replace the previous tail, and an
`<end>` token closes each utterance.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from ..core.events import EventBus, SpeechFinal, SpeechPartial
from ..core.interfaces import LatencyRecorder, SpeechSource
from ..core.types import now_ms
from .audio import AudioSource

log = logging.getLogger("tezdive.hear")

URL = "wss://stt-rt.soniox.com/transcribe-websocket"
MODEL = "stt-rt-v6"
_MARKERS = {"<end>", "<fin>"}


class SonioxError(RuntimeError):
    pass


def build_config(*, sample_rate: int, language_hints: Iterable[str], terms: Iterable[str],
                 model: str = MODEL) -> dict[str, Any]:
    config: dict[str, Any] = {
        "model": model,
        "audio_format": "pcm_s16le",
        "sample_rate": sample_rate,
        "num_channels": 1,
        "language_hints": list(dict.fromkeys(language_hints)) or ["en"],
        "enable_endpoint_detection": True,
        # each word comes back with its language, so speech in other languages (a song, a
        # video playing nearby) can be told apart from the user and dropped
        "enable_language_identification": True,
        # the service's own "lower latency" starting point, with a tighter upper bound
        "endpoint_latency_adjustment_level": 2,
        "endpoint_sensitivity": 0.3,
        "max_endpoint_delay_ms": 1200,
    }
    words = [t for t in dict.fromkeys(terms) if t][:300]
    if words:
        config["context"] = {
            "general": [{"key": "domain", "value": "voice commands to control a computer"}],
            "terms": words,
        }
    return config


def common_word_prefix(a: str, b: str) -> str:
    """The longest prefix the two texts share, cut back to the end of a whole word."""
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    if n < len(a) and n < len(b):  # stopped inside the texts: drop the word that differs
        n = a.rfind(" ", 0, n) + 1
    elif n < max(len(a), len(b)):  # one text simply continues the other
        longer = a if len(a) > len(b) else b
        if not longer[n].isspace():
            n = a.rfind(" ", 0, n) + 1
    return a[:n].rstrip()


class Utterance:
    """Collects the tokens of one utterance. Pure logic, so it is tested without a network."""

    def __init__(self, settle_ms: float = 350.0) -> None:
        self.final = ""  # text the service has marked final
        self.tail = ""  # the current guess at what follows
        self.last_end_ms: float | None = None  # audio time of the last final word
        self.first_start_ms: float | None = None  # and of the beginning of the first
        self.settle_ms = settle_ms
        self._seen: list[tuple[float, str]] = []  # (time, whole text) of recent responses
        self._settled = ""
        self.languages: dict[str, int] = {}  # language -> words heard in it (final and not)
        self._final_languages: dict[str, int] = {}

    def foreign(self, allowed: set[str]) -> bool:
        """True when most of the words are in a language the user is not expected to speak."""
        total = sum(self.languages.values())
        if not allowed or total == 0:
            return False
        ours = sum(n for lang, n in self.languages.items() if lang in allowed)
        return ours * 2 < total

    def stable(self, at_ms: float) -> str:
        """Text that can be acted on now: what the service has finalised, or what has stayed
        the same in every response for `settle_ms`. The service finalises words a second or
        more after they are spoken (measured), which is too late to act while the user is
        still talking; a guess that has not moved for half a second almost never changes."""
        text = self.final + self.tail
        self._seen.append((at_ms, text))
        old = [t for t in self._seen if at_ms - t[0] >= self.settle_ms]
        if old:
            base = old[-1]
            self._seen = [t for t in self._seen if t[0] >= base[0]]
            prefix = base[1]
            for _, later in self._seen:
                prefix = common_word_prefix(prefix, later)
            # The service sometimes rewrites earlier punctuation, so the new prefix need not
            # start with the old one; what matters is that it is longer (the cutter counts
            # words, so such rewrites do not move its place).
            if len(prefix) > len(self._settled):
                self._settled = prefix
        best = self.final if len(self.final) >= len(self._settled) else self._settled
        return best

    @property
    def text(self) -> str:
        return (self.final + self.tail).strip()

    def feed(self, tokens: list[dict[str, Any]]) -> bool:
        """Apply one response. Returns True when the utterance ended (`<end>` or `<fin>`)."""
        ended = False
        tail: list[str] = []
        counted = dict(self._final_languages)
        for tok in tokens:
            text = tok.get("text") or ""
            if text in _MARKERS:
                ended = ended or bool(tok.get("is_final", True))
                continue
            lang = tok.get("language")
            if lang and text.strip():
                counted[lang] = counted.get(lang, 0) + 1
                if tok.get("is_final"):
                    self._final_languages[lang] = self._final_languages.get(lang, 0) + 1
            if tok.get("is_final"):
                self.final += text
                if text.strip() and tok.get("end_ms") is not None:
                    self.last_end_ms = float(tok["end_ms"])
                    if self.first_start_ms is None and tok.get("start_ms") is not None:
                        self.first_start_ms = float(tok["start_ms"])
            else:
                tail.append(text)
        self.tail = "".join(tail)
        self.languages = counted
        return ended


class SonioxSpeech(SpeechSource):
    def __init__(
        self,
        source: AudioSource,
        bus: EventBus,
        *,
        api_key: str | None = None,
        language_hints: Iterable[str] = ("en",),
        terms: Iterable[str] = (),
        latency: LatencyRecorder | None = None,
        url: str = URL,
        send_ms: float = 90.0,  # audio per WebSocket message
        tick_s: float = 0.12,  # how often to re-check what has settled when no words arrive
        more_terms: Callable[[], Awaitable[list[str]]] | None = None,  # e.g. names on screen now
        refresh_idle_s: float = 2.5,  # quiet time before reconnecting with fresh hint words
        connect: Callable[..., Awaitable[Any]] | None = None,  # injected in tests
    ) -> None:
        self.source, self.bus, self.latency = source, bus, latency
        self.api_key = api_key or os.environ.get("SONIOX_API_KEY", "")
        self.language_hints, self.terms = list(language_hints), list(terms)
        self.url, self.send_ms, self.tick_s = url, send_ms, tick_s
        self.more_terms, self.refresh_idle_s = more_terms, refresh_idle_s
        self._extra: list[str] = []  # the hint words from more_terms() the open stream was given
        self._connected_ms = 0.0
        self._checked_ms = 0.0
        self._last_words_ms = 0.0
        self.reconnects = 0
        self._connect = connect
        self._audio_start_ms: float | None = None  # wall-clock time of the first sample sent
        self._next_id = 0
        self.allowed = set(self.language_hints)  # words in other languages are not the user
        self.dropped = 0

    @property
    def connected(self) -> bool:
        return self._connected_ms > 0

    async def _open(self) -> Any:
        if not self.api_key:
            raise SonioxError("SONIOX_API_KEY is not set")
        if self._connect is not None:
            return await self._connect(self.url)
        import websockets  # lazy: optional dependency

        return await websockets.connect(
            self.url, additional_headers={"Authorization": f"Bearer {self.api_key}"}, max_size=None)

    async def run(self) -> None:
        """Stream until cancelled. The hint words can only be set when a stream opens, so when
        `more_terms` offers different ones (the user moved to another window) and nobody has
        spoken for a moment, the stream is reopened; the microphone itself is read without a
        break, so nothing said during the switch is lost."""
        audio: asyncio.Queue[bytes] = asyncio.Queue()
        pump = asyncio.create_task(self._pump(audio))
        try:
            while True:
                if self.more_terms is not None:
                    self._extra = await self._safe_more_terms()
                ws = await self._open()
                self._connected_ms = self._last_words_ms = now_ms()
                sender: asyncio.Task[None] | None = None
                try:
                    sample_rate = getattr(self.source, "sample_rate", 16000)
                    await ws.send(json.dumps(build_config(
                        sample_rate=sample_rate, language_hints=self.language_hints,
                        terms=[*self._extra, *self.terms])))
                    sender = asyncio.create_task(self._send(ws, audio))
                    again = await self._receive(ws, sender, pump)
                finally:
                    if sender is not None:
                        sender.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await sender
                    with contextlib.suppress(Exception):
                        await ws.send("")  # end of audio
                    with contextlib.suppress(Exception):
                        await ws.close()
                if not again:
                    return
                self.reconnects += 1
                self._audio_start_ms = None  # token times are relative to each stream's own audio
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pump

    async def _safe_more_terms(self) -> list[str]:
        assert self.more_terms is not None
        try:
            return [t for t in await self.more_terms() if t]
        except Exception as e:  # noqa: BLE001 - hints are an extra, never a reason to stop hearing
            log.debug("could not collect hint words: %s", e)
            return self._extra

    async def _pump(self, audio: asyncio.Queue[bytes]) -> None:
        """Read the microphone into ~send_ms pieces, whatever connection is open."""
        pending: list[bytes] = []
        pending_ms = 0.0
        first = True
        async for frame in self.source.frames():
            if first:  # the first connection's audio starts with the first sample read
                first, self._audio_start_ms = False, frame.start_ms
            pending.append(frame.pcm)
            pending_ms += frame.duration_ms
            if pending_ms >= self.send_ms:
                audio.put_nowait(b"".join(pending))
                pending, pending_ms = [], 0.0

    async def _send(self, ws: Any, audio: asyncio.Queue[bytes]) -> None:
        while True:
            chunk = await audio.get()
            if self._audio_start_ms is None:  # a reopened stream: its clock starts with this piece
                self._audio_start_ms = now_ms() - self.send_ms
            await ws.send(chunk)

    async def _receive(self, ws: Any, sender: asyncio.Task[None], pump: asyncio.Task[None]) -> bool:
        """Handle one connection. Returns True when it should be reopened with new hint words."""
        utt = Utterance()
        last_partial = ""
        last_stable = ""
        messages = ws.__aiter__()
        waiting: asyncio.Future[Any] | None = None
        while True:
            # The next message is awaited as its own task and never cancelled on a timeout:
            # cancelling a read part-way closes the connection's message iterator for good
            # (seen live: the stream went silent after the first pause).
            if waiting is None:
                waiting = asyncio.ensure_future(messages.__anext__())
            try:
                done, _ = await asyncio.wait({waiting}, timeout=self.tick_s)
            except asyncio.CancelledError:
                waiting.cancel()
                raise
            if pump.done() and pump.exception() is not None:
                waiting.cancel()
                raise pump.exception()  # type: ignore[misc]  # e.g. the microphone failed
            if not done:
                # Nothing new from the service: the speaker has paused. Words settle with time,
                # not with new messages, so look again and say so if more of the text is firm.
                if utt.text and not utt.foreign(self.allowed):
                    stable = utt.stable(now_ms())
                    if len(stable) > len(last_stable):
                        last_stable = stable
                        self.bus.publish(SpeechPartial(utt.text, self._next_id, stable=stable))
                elif not utt.text and await self._hints_are_stale():
                    waiting.cancel()
                    return True
                continue
            try:
                raw = waiting.result()
            except StopAsyncIteration:
                return False
            finally:
                waiting = None
            if sender.done() and sender.exception() is not None:
                raise sender.exception()  # type: ignore[misc]
            if isinstance(raw, bytes):
                continue
            msg = json.loads(raw)
            if msg.get("error_code"):
                raise SonioxError(f"{msg.get('error_type') or msg['error_code']}: {msg.get('error_message')}")
            ended = utt.feed(msg.get("tokens") or [])
            text = utt.text
            if text:
                self._last_words_ms = now_ms()
            other = utt.foreign(self.allowed)
            if text and text != last_partial and not ended and not other:
                last_partial = text
                last_stable = utt.stable(now_ms())
                self.bus.publish(SpeechPartial(text, self._next_id, stable=last_stable))
            if ended:
                if other:
                    self.dropped += 1
                    log.info("ignored speech in another language (%s): %r", utt.languages, utt.final[:60])
                elif utt.final.strip():
                    self._publish_final(utt)
                    self._next_id += 1
                utt, last_partial, last_stable = Utterance(), "", ""
            if msg.get("finished"):
                return False

    async def _hints_are_stale(self) -> bool:
        """True when it is quiet and the hint words on offer differ enough from the ones this
        stream was opened with (checked at most about once a second)."""
        now = now_ms()
        if self.more_terms is None or now - self._last_words_ms < self.refresh_idle_s * 1000 \
                or now - self._connected_ms < 4000 or now - self._checked_ms < 1000:
            return False
        self._checked_ms = now
        fresh = set(await self._safe_more_terms())
        have = set(self._extra)
        return len(fresh - have) >= max(3, len(fresh) // 5)

    def _publish_final(self, utt: Utterance) -> None:
        end_ms = 0.0
        if self._audio_start_ms is not None and utt.last_end_ms is not None:
            end_ms = self._audio_start_ms + utt.last_end_ms
        ev = SpeechFinal(utt.final.strip(), self._next_id, speech_end_ms=end_ms)
        if self._audio_start_ms is not None and utt.first_start_ms is not None:
            ev.speech_start_ms = self._audio_start_ms + utt.first_start_ms
        if self.latency is not None and end_ms:
            with contextlib.suppress(Exception):
                self.latency.mark("speech_end_to_final", now_ms() - end_ms, engine="soniox")
        self.bus.publish(ev)
