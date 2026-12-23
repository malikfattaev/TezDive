"""Apple's recogniser through a stand-in for its helper: a small program with the same output."""

from __future__ import annotations

import asyncio
import sys

import pytest

from tezdive.core.events import EventBus, SpeechFinal, SpeechPartial
from tezdive.hear.apple import AppleSpeech, AppleSpeechError, problem
from tezdive.hear.audio import AudioFrame, AudioSource
from tezdive.live.run import choose_speech


class Mic(AudioSource):
    sample_rate = 16000

    async def frames(self):
        t = 1000.0
        while True:
            yield AudioFrame(b"\x01\x00" * 480, t)
            t += 30.0
            await asyncio.sleep(0.005)


def helper(tmp_path, body):
    path = tmp_path / "tezdive-ear"
    path.write_text(f"""#!{sys.executable}
import json, os, sys, time
def say(**m): print(json.dumps(m), flush=True)
def words(t, text, end): say(t=t, text=text, words=[[text, 0, end]], at=end)
here = {str(tmp_path)!r}
{body}
""")
    path.chmod(0o755)
    return str(path)


async def hear(path, finals=1, **kwargs):
    bus = EventBus()
    q = bus.subscribe(SpeechPartial, SpeechFinal)
    speech = AppleSpeech(Mic(), bus, helper=path, locale="en-IN", **kwargs)
    task = asyncio.create_task(speech.run())
    events = []
    try:
        while sum(isinstance(e, SpeechFinal) for e in events) < finals:
            got = asyncio.create_task(q.get())
            await asyncio.wait({got, task}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
            if not got.done():
                got.cancel()
                if task.done():
                    task.result()
                raise AssertionError(f"nothing more was heard after {events}")
            events.append(got.result())
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return speech, events


async def test_words_settle_while_speaking_and_the_end_gives_the_sentence(tmp_path):
    _, events = await hear(helper(tmp_path, """
open(here + "/seen", "w").write(json.dumps([sys.argv[1:], json.loads(sys.stdin.readline())]))
sys.stdin.buffer.read(960)
words("partial", "Open Chrome", 600)
time.sleep(0.3)
words("partial", "Open Chrome, start", 900)
time.sleep(0.3)
words("final", "Open Chrome, start YouTube.", 1500)
say(t="end", at=2300)
words("partial", " stop", 4000)
words("final", " Stop.", 4000)
say(t="end", at=4800)
sys.stdin.buffer.read()
"""), finals=2, terms=["Gmail", "Gmail", ""], settle_ms=100, tick_s=0.02)
    partials = [e for e in events if isinstance(e, SpeechPartial)]
    finals = [e for e in events if isinstance(e, SpeechFinal)]
    assert (partials[0].text, partials[0].stable) == ("Open Chrome", "")
    assert ("Open Chrome", "Open Chrome") in [(p.text, p.stable) for p in partials]
    assert [(f.text, f.utterance_id) for f in finals] == [("Open Chrome, start YouTube.", 0), ("Stop.", 1)]
    assert finals[0].speech_end_ms == 1000.0 + 1500.0
    seen = (tmp_path / "seen").read_text()
    assert '["Gmail"]' in seen and '"en-IN"' in seen


async def test_a_helper_that_dies_is_replaced_and_nothing_heard_is_lost(tmp_path):
    speech, events = await hear(helper(tmp_path, """
sys.stdin.readline()
if not os.path.exists(here + "/second"):
    open(here + "/second", "w").close()
    words("partial", "Open Chrome and", 600)
    os._exit(9)
words("final", "start YouTube", 500)
say(t="end", at=1300)
sys.stdin.buffer.read()
"""))
    assert speech.restarts == 1
    assert events[-1].text == "Open Chrome and start YouTube" and events[-1].utterance_id == 0


async def test_a_helper_that_cannot_work_is_not_started_again(tmp_path):
    path = helper(tmp_path, """
open(here + "/runs", "a").write("x")
say(t="error", reason="not-installed", message="no model for en-IN")
sys.exit(4)
""")
    with pytest.raises(AppleSpeechError, match="no model"):
        await hear(path)
    assert (tmp_path / "runs").read_text() == "x"


async def test_a_helper_that_keeps_dying_is_given_up(tmp_path):
    with pytest.raises(AppleSpeechError, match="keeps stopping"):
        await hear(helper(tmp_path, "sys.exit(1)"), max_restarts=1)


READY = 'say(t="status", available=True, installed=True, locale="en-IN")'
MISSING = 'say(t="status", available=True, installed=False, locale="en-IN")'


async def test_which_recogniser_and_what_the_user_is_told(tmp_path, monkeypatch):
    lines = []
    monkeypatch.setenv("TEZDIVE_EAR_HELPER", helper(tmp_path, READY))
    monkeypatch.delenv("SONIOX_API_KEY", raising=False)
    assert await choose_speech("auto", lines.append) == "apple"
    assert "stays on this Mac" in lines[-1]
    assert await choose_speech("whisper", lines.append) == "whisper"
    with pytest.raises(PermissionError):
        await choose_speech("soniox", lines.append)
    monkeypatch.setenv("SONIOX_API_KEY", "k")
    assert await choose_speech("auto", lines.append) == "soniox"  # a key wins: Apple mishears accents more
    assert await choose_speech("soniox", lines.append) == "soniox"
    assert "goes to Soniox" in lines[-1]
    assert await choose_speech("apple", lines.append) == "apple"

    helper(tmp_path, MISSING)
    assert await choose_speech("auto", lines.append) == "soniox"  # no Apple model: the key
    monkeypatch.delenv("SONIOX_API_KEY")
    assert await choose_speech("auto", lines.append) == "whisper"
    with pytest.raises(RuntimeError, match="--install"):
        await choose_speech("apple", lines.append)


async def test_a_helper_that_does_not_answer_is_a_reason_not_a_crash(tmp_path):
    assert "did not answer" in await problem(helper(tmp_path, "time.sleep(30)"), "en", timeout_s=0.3)
    assert "did not answer" in await problem(helper(tmp_path, "pass"), "en")


def test_an_utterance_ends_after_half_a_second_without_new_words():
    assert AppleSpeech(None, None).pause_s == 0.5


async def test_words_marked_final_end_the_sentence_after_the_pause_when_the_helper_says_nothing_more(tmp_path):
    """Apple sometimes marks the last words final by itself, and then the helper never says "end"
    (measured: "Open Chrome, start YouTube" waited 2 s instead of half a second)."""
    t0 = __import__("time").monotonic()
    _, events = await hear(helper(tmp_path, """
sys.stdin.readline()
words("partial", "Open Chrome", 600)
words("final", "Open Chrome", 700)
words("final", " start YouTube", 1500)
sys.stdin.buffer.read()
"""), tick_s=0.02)
    took = __import__("time").monotonic() - t0
    assert [e.text for e in events if isinstance(e, SpeechFinal)] == ["Open Chrome start YouTube"]
    assert took < 1.6  # (before: pause + 1.5 s after the last words)
