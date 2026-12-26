"""streaming speech-to-text: mic -> VAD -> endpointing -> transcriber -> EventBus.

    speech = StreamingSpeech(MicSource(), GigaamTranscriber(), bus)
    await speech.run()      # publishes SpeechPartial / SpeechFinal until cancelled

Per utterance:
  * VoiceActivity(True) at the onset, before any word is known; VoiceActivity(False) at the end.
  * Onset: the VAD switches on; `preroll_ms` of audio from before the onset is kept so
    the first phoneme isn't clipped. An utterance only counts once it has
    `min_speech_ms` of voiced audio (filters clicks and coughs).
  * Partials: every `partial_interval_ms` of audio while speaking (less often in a long
    monologue: a command is short, and each partial decodes it all again), if the transcriber is
    idle (latest-wins: never queue partials behind each other), the uncommitted audio
    is transcribed and SpeechPartial(text = whole utterance so far) is published if the
    text changed. Its `stable` part is what two decodes in a row agree on, or all of it once a
    pause has been decoded: those words may be acted on before the end.
  * Speculative final: once a pause reaches `speculative_after_ms`, the audio so far is
    transcribed with final quality. If the speaker stays silent until the endpoint,
    that result *is* the final, so SpeechFinal comes out right at the endpoint instead
    of endpoint + one more decode. If they resume, it was just another partial.
  * Endpoint: `endpoint_ms` of silence ends the utterance. SpeechFinal.speech_end_ms is
    when the voice actually stopped (the VAD's last voiced frame, before hangover and
    endpoint wait), so the time from the end of speech to the first action includes the endpointing
    delay honestly.
  * Long utterances: a partial never transcribes more than `max_window_s` of audio.
    When the uncommitted audio gets longer, the oldest part (cut at the quietest frame
    in the window, to avoid splitting a word) is transcribed once with
    final quality and its text committed; later partials and the final only decode the
    audio after the cut, with the committed text passed as the prompt. Trade-off: the
    cost of each partial stays bounded (O(window), not O(utterance)), at the price of
    a possible word error at the cut and no re-correction of committed text. The cut
    is the quietest frame between 40% and 90% of the uncommitted audio.

All transcriber calls are serialized (one at a time) and run in a worker thread, so
the audio loop never blocks on a model (unless `inline=True`, used for deterministic
tests, where calls run in the loop).
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field

from ..core.events import EventBus, SpeechFinal, SpeechPartial, UserInterrupted, VoiceActivity
from ..core.interfaces import LatencyRecorder, SpeechSource
from ..core.types import now_ms
from .audio import AudioFrame, AudioSource, rms_dbfs
from .playing import Playing
from .transcribe import Transcriber, clean_text, join_text
from .vad import EnergyVad, Vad


@dataclass
class SpeechConfig:
    endpoint_ms: float = 500.0  # silence that ends an utterance
    partial_interval_ms: float = 400.0  # audio time between partial launches, at least
    partial_share: float = 0.15  # and at least this part of the audio they decode again
    min_speech_ms: float = 150.0  # voiced audio before an utterance counts
    preroll_ms: float = 240.0  # audio kept from before the VAD onset
    tail_ms: float = 150.0  # audio kept after the speech end for the final decode
    max_window_s: float = 10.0  # longest audio one partial decodes (see module doc)
    max_utterance_s: float = 60.0  # force an endpoint after this much audio
    speculative_final: bool = True  # decode once a pause starts; reuse it at the endpoint
    speculative_after_ms: float = 120.0  # pause length that triggers it (skips word gaps)
    publish_voice_interrupt: bool = False  # publish UserInterrupted("voice") at onset
    inline: bool = False  # run decodes inside the frame loop (deterministic tests)


@dataclass
class UtteranceStats:
    utterance_id: int
    speech_start_ms: float
    speech_end_ms: float = 0.0
    endpoint_ms: float = 0.0  # when the endpoint was detected (frame time)
    final_ms: float = 0.0  # when SpeechFinal was published (now_ms)
    text: str = ""
    partials: int = 0
    reused_speculative: bool = False
    commits: int = 0
    commit_cuts_ms: list[float] = field(default_factory=list)  # start time of each cut frame
    decode_ms: list[float] = field(default_factory=list)


def agreed(before: str, now: str) -> str:
    """The words `now` begins with that were there already, whatever their capitals and marks."""
    def bare(word: str) -> str:
        return "".join(c for c in word.lower() if c.isalnum())

    words, count = now.split(), 0
    for old, new in zip(before.split(), words, strict=False):
        if bare(old) != bare(new):
            break
        count += 1
    return " ".join(words[:count])


@dataclass
class _Best:
    audio_end_ms: float
    commit_gen: int
    text: str
    final_quality: bool


class _Utterance:
    def __init__(self, uid: int, frames: list[AudioFrame], start_ms: float) -> None:
        self.id = uid
        self.frames = frames
        self.energies = [rms_dbfs(f.pcm) for f in frames]
        self.start_ms = start_ms
        self.voiced_ms = 0.0
        self.voiced_end_ms = start_ms  # end of real voice (before hangover)
        self.silence_ms = 0.0
        self.commit_idx = 0
        self.committed = ""
        self.commit_gen = 0
        self.committing = False
        self.last_launch_ms = start_ms  # audio time of the last partial launch
        self.last_launch_voiced_end = -1.0
        self.speculated = False
        self.best: _Best | None = None
        self.last_partial_text = ""
        self.last_stable = ""
        self.ended = False
        self.inflight: set[asyncio.Task[None]] = set()
        self.confirmed = False  # has min_speech_ms of voice
        self.skipped = False  # nobody wants to know what is said in it
        self.prev_final: asyncio.Task[None] | None = None
        self.stats = UtteranceStats(uid, start_ms)

    def audio_end_ms(self) -> float:
        return self.frames[-1].end_ms if self.frames else self.start_ms

    def uncommitted_ms(self) -> float:
        return sum(f.duration_ms for f in self.frames[self.commit_idx :])


class StreamingSpeech(SpeechSource):
    def __init__(
        self,
        source: AudioSource,
        transcriber: Transcriber,
        bus: EventBus,
        *,
        vad: Vad | None = None,
        config: SpeechConfig | None = None,
        latency: LatencyRecorder | None = None,
        playing: Playing | None = None,  # what this Mac plays: words of it are left out
    ) -> None:
        self.source = source
        self.transcriber = transcriber
        self.bus = bus
        self.vad = vad or EnergyVad()
        self.config = config or SpeechConfig()
        self.latency = latency
        self.playing = playing
        self.utterances: list[UtteranceStats] = []
        self._next_id = 0
        self._preroll: list[AudioFrame] = []
        self._utt: _Utterance | None = None
        self._tx_lock = asyncio.Lock()
        self._jobs: set[asyncio.Task[None]] = set()
        self._prev_final: asyncio.Task[None] | None = None  # finals publish in order

    # ------------------------------------------------------------ main loop

    async def run(self) -> None:
        try:
            frames = self.source.frames()
            try:
                async for frame in frames:
                    await self.feed(frame)
            finally:
                aclose = getattr(frames, "aclose", None)
                if aclose is not None:  # release the mic now, not at garbage collection
                    await aclose()
            await self.flush()
        finally:
            if self._utt is not None:  # cut off in the middle of it
                self.bus.publish(VoiceActivity(False))
            for t in list(self._jobs):
                t.cancel()
            if self._jobs:
                await asyncio.gather(*self._jobs, return_exceptions=True)

    async def feed(self, frame: AudioFrame) -> None:
        """Process one frame (public so callers can push frames themselves)."""
        cfg = self.config
        speech = self.vad.is_speech(frame)
        v = self.vad.last_voiced_end_ms
        # raw voice in this frame (speech=True also covers the VAD's hangover frames)
        voiced = speech and (v is None or v >= frame.end_ms - 1e-6)
        utt = self._utt
        if utt is None:
            self._preroll.append(frame)
            max_pre = max(1, int(cfg.preroll_ms / max(frame.duration_ms, 1e-6)) + 1)
            if len(self._preroll) > max_pre:
                del self._preroll[: len(self._preroll) - max_pre]
            if not speech:
                return
            # onset (the VAD's onset smoothing means voice began a frame or two ago;
            # the preroll covers that)
            self._next_id += 1
            utt = self._utt = _Utterance(self._next_id, list(self._preroll), frame.start_ms)
            utt.prev_final = self._prev_final
            self._preroll = []
            self._mark_voiced(utt, frame)
            self.bus.publish(VoiceActivity(True))
        else:
            utt.frames.append(frame)
            utt.energies.append(rms_dbfs(frame.pcm))
            if voiced:
                if utt.silence_ms > 0:
                    utt.speculated = False  # speech resumed: the next pause gets a new one
                utt.silence_ms = 0.0
                self._mark_voiced(utt, frame)
            else:
                # silence measured from the real end of voice, hangover included
                utt.silence_ms = max(frame.duration_ms, frame.end_ms - utt.voiced_end_ms)

        if not utt.confirmed and utt.voiced_ms >= cfg.min_speech_ms:
            utt.confirmed = True
            if cfg.publish_voice_interrupt:
                self.bus.publish(UserInterrupted(kind="voice"))

        too_long = utt.audio_end_ms() - utt.frames[0].start_ms >= cfg.max_utterance_s * 1000
        if (not speech and utt.silence_ms >= cfg.endpoint_ms) or too_long:
            await self._endpoint(utt, frame.end_ms)
            return
        if utt.confirmed and not utt.skipped:
            await self._schedule(utt)

    def skip(self) -> None:
        """What is being said now need not be recognised any further."""
        if self._utt is not None:
            self._utt.skipped = True

    async def flush(self) -> None:
        """End of input: finish the current utterance (if any) and wait for all decodes."""
        utt = self._utt
        if utt is not None:
            await self._endpoint(utt, utt.audio_end_ms())
        while self._jobs:
            await asyncio.gather(*list(self._jobs), return_exceptions=True)

    def _mark_voiced(self, utt: _Utterance, frame: AudioFrame) -> None:
        utt.voiced_ms += frame.duration_ms
        v = self.vad.last_voiced_end_ms
        end = v if v is not None else frame.end_ms - self.vad.hangover_ms
        utt.voiced_end_ms = max(utt.voiced_end_ms, end, utt.start_ms)

    # ------------------------------------------------------------ scheduling

    def _busy(self) -> bool:
        return any(not t.done() for t in self._jobs) or self._tx_lock.locked()

    async def _launch(self, coro, utt: _Utterance) -> None:  # type: ignore[no-untyped-def]
        if self.config.inline:
            await coro
            return
        task = asyncio.create_task(coro)
        self._jobs.add(task)
        utt.inflight.add(task)
        task.add_done_callback(self._jobs.discard)
        task.add_done_callback(utt.inflight.discard)

    async def _schedule(self, utt: _Utterance) -> None:
        cfg = self.config
        if utt.committing or self._busy():
            return
        if utt.uncommitted_ms() > cfg.max_window_s * 1000:
            cut = self._cut_index(utt)
            if cut > utt.commit_idx:
                utt.committing = True
                await self._launch(self._commit_job(utt, cut), utt)
                return
        now_audio = utt.audio_end_ms()
        if utt.silence_ms > 0:
            if (
                cfg.speculative_final
                and not utt.speculated
                and utt.silence_ms >= cfg.speculative_after_ms
            ):
                utt.speculated = True
                await self._launch_partial(utt, final_quality=True)
            return
        if (
            now_audio - utt.last_launch_ms >= max(cfg.partial_interval_ms, cfg.partial_share * utt.uncommitted_ms())
            and utt.voiced_end_ms > utt.last_launch_voiced_end
        ):
            await self._launch_partial(utt, final_quality=False)

    def _cut_index(self, utt: _Utterance) -> int:
        """Quietest frame between 40% and 90% of the uncommitted audio, so a commit
        rarely cuts a word in two and the remaining tail keeps some context."""
        lo, n = utt.commit_idx, len(utt.frames)
        span = n - lo
        start = lo + max(1, int(span * 0.4))
        stop = max(start + 1, lo + int(span * 0.9))
        stop = min(stop, n)
        if start >= stop:
            return n
        return min(range(start, stop), key=lambda i: utt.energies[i])

    async def _launch_partial(self, utt: _Utterance, *, final_quality: bool) -> None:
        utt.last_launch_ms = utt.audio_end_ms()
        utt.last_launch_voiced_end = utt.voiced_end_ms
        frames = utt.frames[utt.commit_idx :]
        await self._launch(
            self._partial_job(utt, frames, utt.committed, utt.commit_gen, utt.audio_end_ms(), final_quality),
            utt,
        )

    # ------------------------------------------------------------ jobs

    async def _decode(self, utt: _Utterance, frames: list[AudioFrame], final: bool, prompt: str) -> str:
        pcm = b"".join(f.pcm for f in frames)

        def read() -> str:
            text = self.transcriber.transcribe(pcm, final=final, prompt=prompt)
            return text if self.playing is None else self.playing.without(text, frames[0].start_ms, frames[-1].end_ms)

        async with self._tx_lock:
            t0 = now_ms()
            text = read() if self.config.inline else await asyncio.to_thread(read)
            utt.stats.decode_ms.append(now_ms() - t0)
        return clean_text(text)

    async def _partial_job(
        self, utt: _Utterance, frames: list[AudioFrame], prompt: str, gen: int, audio_end: float, final_quality: bool
    ) -> None:
        text = await self._decode(utt, frames, final_quality, prompt)
        if gen != utt.commit_gen or utt.skipped:
            return  # a commit happened meanwhile: this text overlaps the committed part
        await self._after_previous_final(utt)
        full = join_text(prompt, text)
        if utt.best is None or audio_end >= utt.best.audio_end_ms:
            utt.best = _Best(audio_end, gen, full, final_quality)
        stable = full if final_quality else agreed(utt.last_partial_text, full)
        paused = final_quality and utt.silence_ms > 0  # (they may have gone on while it was being read)
        if full and (paused or (full, stable) != (utt.last_partial_text, utt.last_stable)) and not utt.stats.final_ms:
            utt.last_partial_text, utt.last_stable = full, stable
            utt.stats.partials += 1
            self.bus.publish(SpeechPartial(text=full, utterance_id=utt.id, stable=stable, paused=paused))

    async def _commit_job(self, utt: _Utterance, cut: int) -> None:
        try:
            text = await self._decode(utt, utt.frames[utt.commit_idx : cut], True, utt.committed)
            utt.committed = join_text(utt.committed, text)
            utt.commit_idx = cut
            utt.commit_gen += 1
            utt.stats.commits += 1
            utt.stats.commit_cuts_ms.append(utt.frames[cut].start_ms)
        finally:
            utt.committing = False

    async def _endpoint(self, utt: _Utterance, at_ms: float) -> None:
        utt.ended = True
        self._utt = None
        self.bus.publish(VoiceActivity(False))
        self._preroll = []
        # the VAD is not reset: its noise floor stays valid across utterances
        utt.stats.endpoint_ms = at_ms
        utt.stats.speech_end_ms = utt.voiced_end_ms
        if not utt.confirmed or utt.skipped:
            return  # (too short: a click or a cough)
        self.utterances.append(utt.stats)
        if self.config.inline:
            await self._final_job(utt)
            return
        task = asyncio.create_task(self._final_job(utt))
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)
        self._prev_final = task

    async def _after_previous_final(self, utt: _Utterance) -> None:
        """Events of utterance N+1 must not overtake utterance N's SpeechFinal."""
        prev = utt.prev_final
        if prev is not None and not prev.done():
            await asyncio.wait({prev})

    async def _final_job(self, utt: _Utterance) -> None:
        cfg = self.config
        if utt.inflight:
            await asyncio.gather(*list(utt.inflight), return_exceptions=True)
        speech_end = utt.voiced_end_ms
        best = utt.best
        if (
            cfg.speculative_final
            and best is not None
            and best.final_quality
            and best.commit_gen == utt.commit_gen
            and best.audio_end_ms >= utt.voiced_end_ms
        ):
            text = best.text
            utt.stats.reused_speculative = True
        else:
            end = speech_end + cfg.tail_ms
            frames = [f for f in utt.frames[utt.commit_idx :] if f.start_ms < end]
            tail = await self._decode(utt, frames, True, utt.committed) if frames else ""
            text = join_text(utt.committed, tail)
        await self._after_previous_final(utt)
        utt.stats.text = text
        utt.stats.final_ms = now_ms()
        if not text:
            return
        self.bus.publish(SpeechFinal(text=text, utterance_id=utt.id, speech_end_ms=speech_end,
                                     speech_start_ms=utt.start_ms))
        if self.latency is not None:
            with contextlib.suppress(Exception):
                self.latency.mark("stt_speech_end_to_final", utt.stats.final_ms - speech_end,
                                  utterance=utt.id)
                if utt.stats.decode_ms:
                    self.latency.mark("stt_decode", utt.stats.decode_ms[-1], utterance=utt.id)
