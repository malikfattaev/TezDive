import asyncio
import contextlib
import math
import os
import subprocess
import sys
import textwrap
import wave

import pytest
import synth

from vocenna.core.types import now_ms
from vocenna.hear import (
    ArraySource,
    AudioFrame,
    MicSource,
    WavFileSource,
    read_wav,
    rms_dbfs,
    to_pcm16,
    write_wav,
)
from vocenna.hear.audio import pcm_samples, split_frames


def test_frame_properties():
    f = AudioFrame(b"\x00\x00" * 480, 1000.0)
    assert f.n_samples == 480 and f.duration_ms == 30.0 and f.end_ms == 1030.0


def test_to_pcm16_from_python_sequences():
    assert to_pcm16(b"\x01\x00\x02") == b"\x01\x00"  # odd byte dropped
    assert list(pcm_samples(to_pcm16([0, 1000, -1000, 40000]))) == [0, 1000, -1000, 32767]
    assert list(pcm_samples(to_pcm16([0.0, 0.5, -1.0, 2.0]))) == [0, 16384, -32767, 32767]


def test_to_pcm16_from_numpy():
    np = pytest.importorskip("numpy")
    assert list(pcm_samples(to_pcm16(np.array([0.0, 0.5, -0.5], dtype=np.float32)))) == [0, 16384, -16384]
    assert list(pcm_samples(to_pcm16(np.array([1, -2, 3], dtype=np.int16)))) == [1, -2, 3]
    stereo = np.array([[0.5, -0.5], [0.25, 0.25]], dtype=np.float64)
    assert list(pcm_samples(to_pcm16(stereo))) == [0, 8192]
    stereo_int = np.array([[100, 300], [-10, -20]], dtype=np.int16)
    assert list(pcm_samples(to_pcm16(stereo_int))) == [200, -15]


def test_rms_dbfs():
    assert rms_dbfs(synth.silence(30)) == -100.0
    assert rms_dbfs(b"") == -100.0
    full = synth.tone(300, 1000, amp=1.0, ramp_ms=0)
    assert rms_dbfs(full) == pytest.approx(-3.01, abs=0.05)
    tenth = synth.tone(300, 1000, amp=0.1, ramp_ms=0)
    assert rms_dbfs(tenth) == pytest.approx(-23.01, abs=0.05)


def test_split_frames_pads_last():
    pcm = b"\x01\x00" * 1000
    frames = split_frames(pcm, 16000, 30)
    assert len(frames) == 3 and all(len(f) == 960 for f in frames)
    assert frames[-1].endswith(b"\x00\x00" * (1440 - 1000))


def test_synth_lengths_and_mix():
    assert len(synth.tone(100)) == 3200
    assert len(synth.silence(30)) == 960
    a = synth.tone(100, amp=0.5, ramp_ms=0)
    m = synth.mix(a, a)
    assert max(pcm_samples(m)) == 32767  # clipped
    assert len(synth.mix(a, synth.silence(10))) == len(a)
    n = synth.noise(100, amp=0.01)
    assert rms_dbfs(n) == pytest.approx(20 * math.log10(0.01 / math.sqrt(3)), abs=1.0)


async def test_array_source_frames_and_timestamps():
    src = ArraySource(synth.tone(100), start_ms=500.0, frame_ms=20)
    frames = [f async for f in src.frames()]
    assert len(frames) == 5
    assert [f.start_ms for f in frames] == [500, 520, 540, 560, 580]
    assert all(f.duration_ms == 20 for f in frames)
    assert src.duration_ms == 100


async def test_array_source_default_start_is_now():
    t = now_ms()
    frames = [f async for f in ArraySource(synth.silence(60)).frames()]
    assert abs(frames[0].start_ms - t) < 100


async def test_array_source_realtime_pacing():
    src = ArraySource(synth.silence(300), realtime=True)
    t0 = now_ms()
    frames = [f async for f in src.frames()]
    elapsed = now_ms() - t0
    assert len(frames) == 10
    assert 280 <= elapsed < 800
    fast = ArraySource(synth.silence(300), realtime=True, speed=10)
    t0 = now_ms()
    _ = [f async for f in fast.frames()]
    assert now_ms() - t0 < 200


async def test_wav_roundtrip(tmp_path):
    p = str(tmp_path / "a.wav")
    pcm = synth.tone(200, 440)
    write_wav(p, pcm)
    assert read_wav(p) == pcm
    frames = [f async for f in WavFileSource(p, start_ms=0).frames()]
    assert b"".join(f.pcm for f in frames)[: len(pcm)] == pcm


def test_wav_conversion_resample_and_downmix(tmp_path):
    np = pytest.importorskip("numpy")
    p = str(tmp_path / "b.wav")
    sr = 44100
    t = np.arange(int(sr * 0.5)) / sr
    left = 0.5 * np.sin(2 * np.pi * 440 * t)
    stereo = np.stack([left, left], axis=1)
    with wave.open(p, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((stereo * 32767).astype("<i2").tobytes())
    pcm = read_wav(p)
    assert len(pcm) // 2 == pytest.approx(8000, abs=2)
    assert rms_dbfs(pcm) == pytest.approx(20 * math.log10(0.5 / math.sqrt(2)), abs=0.3)
    from vocenna.hear.transcribe import dominant_tone_hz

    assert dominant_tone_hz(pcm)[0] == pytest.approx(440, rel=0.05)


async def test_mic_source_with_fake_sounddevice(fake_sounddevice):
    fake_sounddevice.data = synth.tone(300, 440) + synth.silence(300)
    fake_sounddevice.speed = 20.0
    fake_sounddevice.status_every = 3
    mic = MicSource(frame_ms=30, device="test-mic")
    frames = []
    t0 = now_ms()
    async with contextlib.aclosing(mic.frames()) as it:
        async for f in it:
            frames.append(f)
            if len(frames) == 20:
                break
    stream = fake_sounddevice.instances[0]
    assert stream.blocksize == 480 and stream.samplerate == 16000 and stream.device == "test-mic"
    assert stream.latency == "low"
    assert stream.started and stream.stopped and stream.closed  # cleaned up on break
    assert b"".join(f.pcm for f in frames) == fake_sounddevice.data
    assert all(f.duration_ms == 30 for f in frames)
    assert all(t0 - 50 <= f.start_ms <= now_ms() for f in frames)
    assert frames == sorted(frames, key=lambda f: f.start_ms)
    assert mic.overflows > 0


async def test_mic_source_drops_oldest_when_consumer_lags(fake_sounddevice):
    fake_sounddevice.data = synth.tone(600, 440)  # 20 frames
    fake_sounddevice.speed = 1000.0
    mic = MicSource(max_queue_frames=5)
    it = mic.frames().__aiter__()
    first = await it.__anext__()
    await asyncio.sleep(0.3)  # producer runs ahead
    rest = []
    while True:
        try:
            rest.append(await asyncio.wait_for(it.__anext__(), 0.2))
        except TimeoutError:
            break
    await it.aclose()
    assert first is not None
    assert len(rest) <= 5
    assert mic.dropped >= 10


def test_import_without_numpy_and_full_pipeline():
    """vocenna.hear imports and the default pipeline runs with numpy unavailable."""
    code = textwrap.dedent(
        """
        import sys
        sys.modules["numpy"] = None  # any `import numpy` now raises ImportError
        import asyncio
        import synth
        import vocenna.hear
        from vocenna.core.events import EventBus, SpeechFinal
        from vocenna.hear import ArraySource, FakeTranscriber, StreamingSpeech

        async def main():
            bus = EventBus()
            q = bus.subscribe(SpeechFinal)
            audio = synth.silence(300) + synth.tone(800, 440) + synth.silence(700)
            s = StreamingSpeech(ArraySource(audio), FakeTranscriber({440: "hello there"}), bus)
            await s.run()
            print(q.get_nowait().text)

        asyncio.run(main())
        """
    )
    out = subprocess.run(
        [sys.executable, "-c", code], check=False, capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONPATH": os.path.dirname(__file__)})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "hello there"
