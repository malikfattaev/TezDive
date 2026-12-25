import pytest
import synth

from vocenna.hear import (
    FakeTranscriber,
    GigaamTranscriber,
    clean_text,
)
from vocenna.hear.transcribe import dominant_tone_hz, join_text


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


def test_gigaam_gives_floats_and_keeps_the_full_stop_for_the_end():
    np = pytest.importorskip("numpy")

    class Model:
        def recognize(self, audio, sample_rate):
            assert audio.dtype == np.float32 and len(audio) == 8000 and sample_rate == 16000
            assert abs(float(np.abs(audio).max()) - 0.3) < 0.01
            return "Открой телеграм."

    tx = GigaamTranscriber()
    assert tx._model is None  # nothing is loaded until it is needed
    tx._model = Model()
    pcm = synth.tone(500, 440, amp=0.3, ramp_ms=0)
    assert tx.transcribe(pcm, final=False) == "Открой телеграм"
    assert tx.transcribe(pcm, final=True) == "Открой телеграм."
