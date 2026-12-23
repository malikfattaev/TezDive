import os
import sys
import types

import pytest

from tezdive.hear import (
    FakeTranscriber,
    FasterWhisperTranscriber,
    WhisperCppTranscriber,
    clean_text,
    synth,
)
from tezdive.hear.transcribe import dominant_tone_hz, join_text


@pytest.mark.parametrize(
    "raw,clean",
    [
        (" Hello  world. ", "Hello world."),
        ("[BLANK_AUDIO]", ""),
        ("(music) open Slack ♪♪", "open Slack"),
        ("*laughs* okay [inaudible] go", "okay go"),
        ("", ""),
    ],
)
def test_clean_text(raw, clean):
    assert clean_text(raw) == clean


def test_join_text():
    assert join_text("open", "", " slack ") == "open slack"
    assert join_text("", "") == ""


@pytest.mark.parametrize("hz", [200, 300, 440, 660, 880, 1200, 2000])
def test_dominant_tone(hz):
    f, loud = dominant_tone_hz(synth.silence(200) + synth.tone(600, hz) + synth.silence(200))
    assert f == pytest.approx(hz, rel=0.04)
    assert loud == pytest.approx(0.6, abs=0.07)


def test_dominant_tone_under_noise():
    pcm = synth.mix(synth.tone(900, 660, amp=0.3), synth.noise(900, 0.03))
    assert dominant_tone_hz(pcm)[0] == pytest.approx(660, rel=0.05)
    assert dominant_tone_hz(synth.silence(300)) == (0.0, 0.0)


def test_fake_by_tone_final_partial_and_unknown():
    tx = FakeTranscriber({440: "open slack and say hello", 880: "scroll down"}, words_per_second=4)
    a = synth.tone(1000, 440)
    assert tx.transcribe(a, final=True) == "open slack and say hello"
    assert tx.transcribe(synth.tone(500, 440), final=False) == "open slack"  # 0.5 s * 4 wps = 2
    assert tx.transcribe(synth.tone(100, 440), final=False) == "open"  # at least one word
    assert tx.transcribe(synth.tone(500, 880)) == "scroll down"
    assert tx.transcribe(synth.tone(500, 600)) == ""  # unknown tone
    assert tx.transcribe(synth.silence(500)) == ""
    assert [c.final for c in tx.calls] == [True, False, False, True, True, True]
    assert tx.calls[0].duration_ms == pytest.approx(1000)


def test_fake_fn_mode_and_delay():
    seen = []

    def fn(pcm, final, prompt):
        seen.append((len(pcm), final, prompt))
        return "x"

    tx = FakeTranscriber(fn=fn, delay_ms=30)
    import time

    t = time.monotonic()
    assert tx.transcribe(b"\x00\x00" * 160, final=False, prompt="p") == "x"
    assert time.monotonic() - t >= 0.025
    assert seen == [(320, False, "p")]


def test_fake_requires_exactly_one_mode():
    with pytest.raises(ValueError):
        FakeTranscriber()
    with pytest.raises(ValueError):
        FakeTranscriber({1: "a"}, fn=lambda *a: "")


# ---------------------------------------------------------------- real backends, faked modules


def test_whispercpp_wrapper_params(monkeypatch):
    np = pytest.importorskip("numpy")
    log = {}

    class Seg:
        def __init__(self, t):
            self.text = t

    class Model:
        def __init__(self, name, **kw):
            log["init"] = (name, kw)

        def transcribe(self, audio, **params):
            log.setdefault("calls", []).append(params)
            assert audio.dtype == np.float32 and len(audio) == 8000
            assert abs(float(np.abs(audio).max()) - 0.3) < 0.01
            return [Seg(" open"), Seg(" Slack [BLANK_AUDIO]")]

    pkg = types.ModuleType("pywhispercpp")
    mod = types.ModuleType("pywhispercpp.model")
    mod.Model = Model
    monkeypatch.setitem(sys.modules, "pywhispercpp", pkg)
    monkeypatch.setitem(sys.modules, "pywhispercpp.model", mod)

    tx = WhisperCppTranscriber("base.en-q5_1", n_threads=3, audio_ctx_partials=True)
    pcm = synth.tone(500, 440, ramp_ms=0)
    assert tx.transcribe(pcm, final=False, prompt="hey") == "open Slack"
    assert tx.transcribe(pcm, final=True) == "open Slack"
    name, kw = log["init"]
    assert name == "base.en-q5_1" and kw["n_threads"] == 3 and kw["print_progress"] is False
    partial, final = log["calls"]
    assert partial["single_segment"] and partial["no_context"] and partial["initial_prompt"] == "hey"
    assert partial["audio_ctx"] == int(0.5 * 50) + 64
    assert "single_segment" not in final and "audio_ctx" not in final and final["language"] == "en"


def test_faster_whisper_wrapper_params(monkeypatch):
    pytest.importorskip("numpy")
    log = {}

    class WhisperModel:
        def __init__(self, name, **kw):
            log["init"] = (name, kw)

        def transcribe(self, audio, **kw):
            log.setdefault("calls", []).append(kw)
            return iter([types.SimpleNamespace(text=" scroll"), types.SimpleNamespace(text=" down")]), None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    tx = FasterWhisperTranscriber("small.en", beam_size_final=5)
    assert tx.transcribe(synth.tone(300), final=False) == "scroll down"
    assert tx.transcribe(synth.tone(300), final=True, prompt="go") == "scroll down"
    assert log["init"] == ("small.en", {"device": "auto", "compute_type": "int8", "cpu_threads": 0})
    p, f = log["calls"]
    assert p["beam_size"] == 1 and p["initial_prompt"] is None and p["vad_filter"] is False
    assert f["beam_size"] == 5 and f["initial_prompt"] == "go"


def test_backends_import_lazily():
    WhisperCppTranscriber()
    FasterWhisperTranscriber()


@pytest.mark.network
@pytest.mark.skipif(not os.environ.get("TEZDIVE_STT_WAV"), reason="set TEZDIVE_STT_WAV=path.wav[:expected words]")
def test_real_whispercpp_on_recording():
    """Real model check (downloads a model): TEZDIVE_STT_WAV=/path/clip.wav:open slack"""
    pytest.importorskip("pywhispercpp")
    from tezdive.hear import read_wav

    path, _, expected = os.environ["TEZDIVE_STT_WAV"].partition(":")
    text = WhisperCppTranscriber(os.environ.get("TEZDIVE_STT_MODEL", "base.en")).transcribe(read_wav(path))
    assert text
    for w in expected.lower().split():
        assert w in text.lower()
