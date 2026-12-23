import sys
import types

import pytest

from tezdive.hear import ArraySource, EnergyVad, SileroVad, WebRtcVad, synth
from tezdive.hear.audio import AudioFrame, split_frames


def frames(pcm: bytes, frame_ms: int = 30, start_ms: float = 0.0) -> list[AudioFrame]:
    return [AudioFrame(c, start_ms + i * frame_ms) for i, c in enumerate(split_frames(pcm, 16000, frame_ms))]


def decisions(vad, pcm: bytes, frame_ms: int = 30) -> list[bool]:
    return [vad.is_speech(f) for f in frames(pcm, frame_ms)]


def first_true_ms(ds: list[bool], frame_ms: int = 30) -> float | None:
    return next((i * frame_ms for i, d in enumerate(ds) if d), None)


def last_true_end_ms(ds: list[bool], frame_ms: int = 30) -> float | None:
    idx = [i for i, d in enumerate(ds) if d]
    return (idx[-1] + 1) * frame_ms if idx else None


@pytest.mark.parametrize("background", ["silence", "noise"])
def test_energy_vad_detects_burst_with_onset_and_hangover(background):
    bg = synth.silence if background == "silence" else (lambda ms: synth.noise(ms, 0.005))
    pcm = bg(600) + synth.tone(900, 440) + bg(900)
    vad = EnergyVad(hangover_ms=120, onset_frames=2)
    ds = decisions(vad, pcm)
    on = first_true_ms(ds)
    off = last_true_end_ms(ds)
    assert 600 <= on <= 600 + 2 * 30  # onset needs 2 loud frames
    # hangover: stays on 120 ms (4 frames) after the last loud frame (ends at 1500)
    assert off == pytest.approx(1500 + 120, abs=30)
    assert vad.last_voiced_end_ms == pytest.approx(1500, abs=30)
    assert not any(ds[: 600 // 30])  # nothing before the burst
    assert not any(ds[(off // 30) + 1 :])


def test_brief_dip_bridged_by_hangover():
    pcm = synth.silence(300) + synth.tone(400, 440) + synth.silence(90) + synth.tone(400, 440) + synth.silence(500)
    ds = decisions(EnergyVad(hangover_ms=150), pcm)
    on, off = first_true_ms(ds), last_true_end_ms(ds)
    assert all(ds[on // 30 : off // 30])  # one continuous run


def test_calibration_frames_are_never_speech():
    vad = EnergyVad(calibration_ms=150)
    ds = decisions(vad, synth.tone(600, 440))
    assert ds[:5] == [False] * 5


def test_min_db_guard_ignores_quiet_hiss():
    pcm = synth.silence(300) + synth.noise(1500, 0.0015, seed=3) + synth.silence(300)  # ~ -61 dBFS
    assert not any(decisions(EnergyVad(), pcm))


def test_noise_floor_adapts_to_louder_background():
    vad = EnergyVad()
    quiet = synth.noise(600, 0.003, seed=1)
    loud = synth.noise(14000, 0.1, seed=2)  # +30 dB step, e.g. a fan turns on
    ds = decisions(vad, quiet + loud)
    loud_ds = ds[600 // 30 :]
    assert any(loud_ds[:10])  # the step itself looks like speech at first
    assert not any(loud_ds[-40:])  # ...but is absorbed into the floor within seconds
    assert vad.floor_db == pytest.approx(-25.8, abs=3)
    # speech over the new, louder background is still detected
    after = decisions(vad, synth.mix(synth.noise(900, 0.1, seed=4), synth.tone(900, 440, amp=0.6)))
    assert sum(after) >= 20


def test_floor_drops_quickly_when_background_gets_quieter():
    vad = EnergyVad()
    decisions(vad, synth.noise(1500, 0.05, seed=1))
    decisions(vad, synth.noise(600, 0.002, seed=2))
    assert vad.floor_db < -55
    ds = decisions(vad, synth.tone(600, 440, amp=0.05))  # quiet speaker now detectable
    assert sum(ds) >= 10


def test_reset():
    vad = EnergyVad()
    decisions(vad, synth.silence(300) + synth.tone(300, 440))
    vad.reset()
    assert vad.floor_db is None and vad.last_voiced_end_ms is None and not vad.active


async def test_vad_on_array_source_frames():
    vad = EnergyVad()
    src = ArraySource(synth.silence(300) + synth.tone(300, 440) + synth.silence(300), start_ms=0)
    ds = [vad.is_speech(f) async for f in src.frames()]
    assert any(ds)


# ---------------------------------------------------------------- optional wrappers (faked)


def test_webrtc_wrapper_with_fake_module(monkeypatch):
    calls = []

    class FakeVad:
        def __init__(self, mode):
            calls.append(("mode", mode))

        def is_speech(self, pcm, sr):
            calls.append(("frame", len(pcm), sr))
            return max(abs(int.from_bytes(pcm[i : i + 2], "little", signed=True)) for i in range(0, len(pcm), 2)) > 1000

    monkeypatch.setitem(sys.modules, "webrtcvad", types.SimpleNamespace(Vad=FakeVad))
    vad = WebRtcVad(aggressiveness=3, onset_frames=1, hangover_ms=0)
    ds = decisions(vad, synth.silence(90) + synth.tone(90, 440) + synth.silence(90))
    assert ds == [False] * 3 + [True] * 3 + [False] * 3
    assert calls[0] == ("mode", 3) and calls[1] == ("frame", 960, 16000)
    with pytest.raises(ValueError):
        vad.is_speech(AudioFrame(b"\x00\x00" * 400, 0))  # 25 ms


def test_silero_wrapper_buffers_512_sample_windows(monkeypatch):
    np = pytest.importorskip("numpy")
    seen = []

    class FakeModel:
        def __call__(self, x, sr):
            seen.append(len(x))
            return types.SimpleNamespace(item=lambda: float(np.abs(x).max() > 0.1))

        def reset_states(self):
            seen.append("reset")

    monkeypatch.setitem(sys.modules, "silero_vad", types.SimpleNamespace(load_silero_vad=lambda onnx: FakeModel()))
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(from_numpy=lambda a: a))
    vad = SileroVad(onset_frames=1, hangover_ms=0)
    ds = decisions(vad, synth.silence(300) + synth.tone(300, 440) + synth.silence(300))
    assert {n for n in seen if n != "reset"} == {512}
    assert len(seen) == (900 * 16) // 512
    assert any(ds) and not ds[0] and not ds[-1]
    vad.reset()
    assert seen[-1] == "reset"


def test_optional_vads_import_lazily():
    WebRtcVad()
    SileroVad()  # constructing needs nothing installed
