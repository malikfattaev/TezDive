import asyncio
import itertools

import pytest
import synth

from vocenna.core.events import EventBus, SpeechFinal, SpeechPartial, UserInterrupted, VoiceActivity
from vocenna.core.interfaces import SpeechSource
from vocenna.core.types import now_ms
from vocenna.hear import (
    ArraySource,
    FakeTranscriber,
    MicSource,
    SpeechConfig,
    StreamingSpeech,
)
from vocenna.hear.stream import agreed
from vocenna.metrics import LatencyLog

S = synth.silence
TEXT = "open slack and send hello to the team"  # 8 words


def drain(q: asyncio.Queue) -> list:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


async def run(audio, tx, *, realtime=False, start_ms=0.0, latency=None, vad=None, **cfg):
    bus = EventBus()
    q = bus.subscribe(SpeechPartial, SpeechFinal, UserInterrupted, VoiceActivity)
    sp = StreamingSpeech(
        ArraySource(audio, start_ms=start_ms, realtime=realtime),
        tx,
        bus,
        vad=vad,
        config=SpeechConfig(**cfg),
        latency=latency,
    )
    await sp.run()
    return sp, drain(q)


def finals(evs):
    return [e for e in evs if isinstance(e, SpeechFinal)]


def partials(evs):
    return [e for e in evs if isinstance(e, SpeechPartial)]


def voice(evs):
    return [e.active for e in evs if isinstance(e, VoiceActivity)]


def test_is_a_speech_source():
    sp = StreamingSpeech(ArraySource(b""), FakeTranscriber({1: "x"}), EventBus())
    assert isinstance(sp, SpeechSource)


# ---------------------------------------------------------------- one utterance


async def test_single_utterance_partials_then_final():
    tx = FakeTranscriber({440: TEXT}, words_per_second=4)
    audio = S(300) + synth.tone(2000, 440) + S(800)
    sp, evs = await run(audio, tx, inline=True)
    (fin,) = finals(evs)
    ps = partials(evs)
    assert fin.text == TEXT and fin.utterance_id == 1
    assert fin.speech_end_ms == pytest.approx(2300, abs=30)  # when the tone stopped
    assert evs[-1] is fin  # nothing after the final
    assert len(ps) >= 3
    words = TEXT.split()
    prev = 0
    for p in ps:  # each partial is the whole utterance so far, growing
        pw = p.text.split()
        assert pw == words[: len(pw)] and len(pw) >= prev
        prev = len(pw)
    stats = sp.utterances[0]
    assert stats.speech_start_ms == pytest.approx(300, abs=60)
    assert stats.endpoint_ms - stats.speech_end_ms == pytest.approx(500, abs=31)


async def test_a_voice_is_told_at_once_before_any_word_and_when_it_stops():
    """23 Dec: the light waited for the first recognised word, up to a second after the voice."""
    tx = FakeTranscriber({440: TEXT})
    _, evs = await run(S(400) + synth.tone(1200, 440) + S(900), tx, inline=True)
    assert voice(evs) == [True, False]
    assert evs[0] == VoiceActivity(True, at_ms=evs[0].at_ms) and isinstance(evs[-1], SpeechFinal)


async def test_a_voice_cut_off_by_turning_it_off_has_stopped():
    bus = EventBus()
    q = bus.subscribe(VoiceActivity)
    sp = StreamingSpeech(ArraySource(S(100) + synth.tone(5000, 440), realtime=True), FakeTranscriber({440: TEXT}), bus)
    task = asyncio.create_task(sp.run())
    assert (await asyncio.wait_for(q.get(), 2)).active
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert voice(drain(q)) == [False]


async def test_partial_cadence_follows_interval():
    tx = FakeTranscriber({440: TEXT}, words_per_second=4)
    await run(S(300) + synth.tone(3000, 440) + S(800), tx, inline=True, partial_interval_ms=400)
    durs = [c.duration_ms for c in tx.calls if not c.final]
    assert len(durs) >= 6
    steps = [b - a for a, b in itertools.pairwise(durs)]
    assert all(390 <= s <= 450 for s in steps), steps


async def test_partials_come_less_often_in_a_long_monologue():
    tx = FakeTranscriber({440: TEXT}, words_per_second=4)
    await run(S(300) + synth.tone(8000, 440) + S(800), tx, inline=True, partial_interval_ms=240, partial_share=0.15)
    durs = [c.duration_ms for c in tx.calls if not c.final]
    steps = [b - a for a, b in itertools.pairwise(durs)]
    assert steps[0] <= 270 and steps[-1] >= 900


async def test_speculative_final_is_reused_at_endpoint():
    tx = FakeTranscriber({440: TEXT})
    sp, evs = await run(S(300) + synth.tone(1500, 440) + S(800), tx, inline=True)
    assert finals(evs)[0].text == TEXT
    assert sp.utterances[0].reused_speculative
    assert sum(c.final for c in tx.calls) == 1  # no second decode at the endpoint


async def test_without_speculation_final_decodes_trimmed_audio_with_preroll():
    tx = FakeTranscriber({440: TEXT})
    sp, evs = await run(
        S(600) + synth.tone(1500, 440) + S(900), tx, inline=True, speculative_final=False,
        preroll_ms=240, tail_ms=150,
    )
    assert finals(evs)[0].text == TEXT
    assert not sp.utterances[0].reused_speculative
    (final_call,) = [c for c in tx.calls if c.final]
    # ~240 ms preroll + 1500 ms speech + 150 ms tail, not the 500 ms endpoint silence
    assert final_call.duration_ms == pytest.approx(240 + 1500 + 150, abs=90)


async def test_speech_resuming_after_a_pause_invalidates_speculation():
    tx = FakeTranscriber({440: TEXT})
    audio = S(300) + synth.tone(700, 440) + S(300) + synth.tone(700, 440) + S(800)
    sp, evs = await run(audio, tx, inline=True)
    (fin,) = finals(evs)
    assert fin.speech_end_ms == pytest.approx(300 + 700 + 300 + 700, abs=30)
    final_quality = [c for c in tx.calls if c.final]
    assert len(final_quality) == 2  # one per pause
    assert final_quality[-1].duration_ms >= 1700  # the reused one covers both halves
    assert sp.utterances[0].reused_speculative


# ---------------------------------------------------------------- endpointing


@pytest.mark.parametrize("gap,endpoint,n", [(300, 500, 1), (700, 500, 2), (300, 250, 2), (450, 600, 1)])
async def test_endpoint_splits_utterances(gap, endpoint, n):
    tx = FakeTranscriber(fn=lambda pcm, final, prompt: "some words")
    audio = S(300) + synth.tone(600, 440) + S(gap) + synth.tone(600, 880) + S(900)
    _, evs = await run(audio, tx, inline=True, endpoint_ms=endpoint)
    fs = finals(evs)
    assert len(fs) == n
    assert [f.utterance_id for f in fs] == list(range(1, n + 1))


async def test_short_click_is_ignored():
    tx = FakeTranscriber({440: "x"})
    sp, evs = await run(S(400) + synth.tone(60, 440) + S(900), tx, inline=True, min_speech_ms=150)
    assert finals(evs) == partials(evs) == [] and sp.utterances == [] and tx.calls == []


async def test_background_noise_alone_produces_nothing():
    tx = FakeTranscriber({440: "x"})
    _, evs = await run(synth.noise(3000, 0.01, seed=5), tx, inline=True)
    assert evs == []


async def test_speech_in_noise():
    tx = FakeTranscriber({440: TEXT})
    speech = S(400) + synth.tone(1200, 440, amp=0.3) + S(900)
    audio = synth.mix(speech, synth.noise(len(speech) // 32, 0.03, seed=9))
    _, evs = await run(audio, tx, inline=True)
    (fin,) = finals(evs)
    assert fin.text == TEXT
    assert fin.speech_end_ms == pytest.approx(1600, abs=60)


async def test_end_of_input_flushes_the_utterance():
    tx = FakeTranscriber({440: TEXT})
    _, evs = await run(S(300) + synth.tone(800, 440), tx, inline=True)  # no trailing silence
    assert finals(evs)[0].text == TEXT


async def test_max_utterance_forces_endpoint():
    tx = FakeTranscriber({440: "go"})
    sp, evs = await run(S(300) + synth.tone(3500, 440) + S(800), tx, inline=True, max_utterance_s=1.0)
    assert len(finals(evs)) >= 3
    for u in sp.utterances:
        assert u.endpoint_ms - u.speech_start_ms <= 1300


async def test_empty_transcript_publishes_no_final():
    tx = FakeTranscriber(fn=lambda pcm, final, prompt: "[BLANK_AUDIO]")
    sp, evs = await run(S(300) + synth.tone(800, 440) + S(800), tx, inline=True)
    assert finals(evs) == partials(evs) == []
    assert sp.utterances[0].text == ""


async def test_identical_partials_are_not_republished():
    tx = FakeTranscriber({440: "go"}, words_per_second=100)
    _, evs = await run(S(300) + synth.tone(2500, 440) + S(800), tx, inline=True)
    assert len([c for c in tx.calls if not c.final]) >= 4
    # once as heard, once more when a second decode agrees and it can be acted on, and at the pause
    assert [(p.text, p.stable, p.paused) for p in partials(evs)] == [("go", "", False), ("go", "go", False), ("go", "go", True)]


@pytest.mark.parametrize("before,now,both", [
    ("", "Открой", ""),
    ("Открой теле", "Открой телеграм", "Открой"),
    ("открой телеграм", "Открой телеграм, и", "Открой телеграм,"),
    ("Лист", "Стоп", ""),
])
def test_only_what_two_decodes_agree_on_is_stable(before, now, both):
    assert agreed(before, now) == both


async def test_voice_interrupt_option():
    tx = FakeTranscriber({440: "x"})
    audio = S(300) + synth.tone(600, 440) + S(800) + synth.tone(600, 440) + S(800)
    _, evs = await run(audio, tx, inline=True, publish_voice_interrupt=True)
    ints = [e for e in evs if isinstance(e, UserInterrupted)]
    assert [e.kind for e in ints] == ["voice", "voice"]
    _, evs = await run(audio, tx, inline=True)
    assert not any(isinstance(e, UserInterrupted) for e in evs)


# ---------------------------------------------------------------- long utterances


async def test_long_utterance_windowing_commits_at_quiet_frames():
    def fn(pcm, final, prompt):
        return f"d{round(len(pcm) / 32)}"  # one token per call: the audio length in ms

    tx = FakeTranscriber(fn=fn)
    # 8 "words" of 900 ms with 90 ms pauses (shorter than the endpoint and the speculation trigger)
    word, gap = 900, 90
    audio = S(300) + b"".join(synth.tone(word, 440) + S(gap) for _ in range(8)) + S(800)
    sp, evs = await run(audio, tx, inline=True, max_window_s=2.0)
    (fin,) = finals(evs)
    st = sp.utterances[0]
    assert st.commits >= 3
    # every decode is bounded by the window (+ one partial interval of growth)
    for c in tx.calls:
        assert c.duration_ms <= 2000 + 400 + 60, c
    # cuts land in the pauses between words
    for cut in st.commit_cuts_ms:
        pos = (cut - 300) % (word + gap)
        assert pos >= word - 30, (cut, pos)
    # final = committed chunks + tail, contiguous: lengths add up to the whole utterance
    toks = fin.text.split()
    assert len(toks) == st.commits + 1
    total = sum(int(t[1:]) for t in toks)
    first_frame = st.speech_start_ms - 240
    assert total == pytest.approx(st.speech_end_ms - first_frame, abs=400)
    # the prompt of each call is the text committed so far
    for c in tx.calls:
        assert fin.text.startswith(c.prompt)
    # partials stay whole-utterance: each starts with the committed prefix at the time
    texts = [p.text for p in partials(evs)]
    assert texts and all(fin.text.startswith(" ".join(t.split()[:-1])) for t in texts)


# ---------------------------------------------------------------- concurrency & ordering


async def test_decodes_never_overlap_and_finals_keep_order():
    tx = FakeTranscriber({440: "first one", 660: "second one", 880: "third one"}, delay_ms=120)
    audio = (S(300) + synth.tone(900, 440) + S(650) + synth.tone(900, 660) + S(650)
             + synth.tone(900, 880) + S(800))
    _, evs = await run(audio, tx)  # as fast as possible: decodes lag far behind the audio
    assert tx.max_concurrent == 1
    assert [f.text for f in finals(evs)] == ["first one", "second one", "third one"]
    words = [e for e in evs if not isinstance(e, VoiceActivity)]
    ids = [e.utterance_id for e in words]
    assert ids == sorted(ids)  # no word of N+1 before N's final
    seen_final = set()
    for e in words:
        if isinstance(e, SpeechFinal):
            seen_final.add(e.utterance_id)
        else:
            assert e.utterance_id not in seen_final


async def test_latency_marks_recorded():
    log = LatencyLog()
    tx = FakeTranscriber({440: TEXT})
    await run(S(300) + synth.tone(800, 440) + S(800), tx, latency=log, inline=True)
    rep = log.report()
    assert rep["stt_speech_end_to_final"]["n"] == 1
    assert "stt_decode" in rep


async def test_cancel_run_cleans_up():
    tx = FakeTranscriber({440: TEXT}, delay_ms=50)
    bus = EventBus()
    src = ArraySource(S(200) + synth.tone(5000, 440), realtime=True)
    sp = StreamingSpeech(src, tx, bus)
    task = asyncio.create_task(sp.run())
    await asyncio.sleep(0.8)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not sp._jobs


# ---------------------------------------------------------------- real-time behaviour


async def test_realtime_gate1_timing_and_partial_cadence():
    """Paced like a live mic: the final comes ~endpoint_ms after the speech really ended
    (the speculative decode finished during the endpoint wait), partials ~every 400 ms."""
    tx = FakeTranscriber({440: TEXT}, words_per_second=4, delay_ms=40)
    bus = EventBus()
    q = bus.subscribe(SpeechPartial, SpeechFinal)
    t0 = now_ms()
    src = ArraySource(S(300) + synth.tone(2000, 440) + S(800), realtime=True, start_ms=t0)
    sp = StreamingSpeech(src, tx, bus)
    await sp.run()
    evs = drain(q)
    (fin,) = finals(evs)
    assert fin.text == TEXT
    assert fin.speech_end_ms == pytest.approx(t0 + 2300, abs=40)
    lag = fin.at_ms - fin.speech_end_ms
    assert 480 <= lag <= 650, lag  # endpoint 500 ms + < 1 frame + scheduling
    assert sp.utterances[0].reused_speculative
    ps = partials(evs)
    assert len(ps) >= 3
    gaps = [b.at_ms - a.at_ms for a, b in itertools.pairwise(ps)]
    assert all(300 <= g <= 900 for g in gaps), gaps
    assert ps[0].at_ms - (t0 + 300) < 700  # first words show up quickly


async def test_mic_source_end_to_end(fake_sounddevice):
    fake_sounddevice.data = S(200) + synth.tone(600, 440) + S(800)
    fake_sounddevice.speed = 1.0  # MicSource stamps frames with wall-clock time
    tx = FakeTranscriber({440: "hello mic"})
    bus = EventBus()
    q = bus.subscribe(SpeechFinal)
    sp = StreamingSpeech(MicSource(), tx, bus)
    task = asyncio.create_task(sp.run())
    fin = await asyncio.wait_for(q.get(), 5.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fin.text == "hello mic"
    assert fake_sounddevice.instances[0].closed


async def test_what_nobody_wants_to_know_is_not_recognised_any_further():
    bus = EventBus()
    q = bus.subscribe(SpeechPartial, SpeechFinal)
    tx = FakeTranscriber({440: TEXT})
    sp = StreamingSpeech(ArraySource(S(400) + synth.tone(2500, 440) + S(900)), tx, bus, config=SpeechConfig(inline=True))
    transcribe = tx.transcribe

    def once(pcm, **kw):
        sp.skip()  # its first words tell them that it is not for them
        return transcribe(pcm, **kw)

    tx.transcribe = once
    await sp.run()
    assert len(tx.calls) == 1 and q.empty()
