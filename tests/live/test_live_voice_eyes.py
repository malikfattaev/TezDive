"""Voice and screen-watcher logic with fakes: no model server, speaker or screen."""

import asyncio

from tezdive.core.events import AgentSaid, EventBus, LiveNote, SpeechPartial, TaskStatus
from tezdive.core.types import Frame
from tezdive.hear.audio import AudioFrame, AudioSource
from tezdive.live.eyes import Eyes, clean_note
from tezdive.live.omni_ws import OmniReply, pcm16_to_f32_b64
from tezdive.live.voice import MutedWhile, Voice, spoken_form
from tezdive.platforms.fake import FakePlatform


class FakeOmni:
    def __init__(self, text="A dialog asks to save changes.", audio=b"\x00" * 4800, delay=0.0, fail=False):
        self.text, self.audio, self.delay, self.fail = text, audio, delay, fail
        self.spoke, self.described = [], 0
        self.busy = False

    async def speak(self, sentence):
        if self.fail:
            raise RuntimeError("server down")
        await asyncio.sleep(self.delay)
        self.spoke.append(sentence)
        return OmniReply(text=sentence, audio=self.audio)

    async def describe(self, image, question, max_new_tokens=40):
        self.described += 1
        return OmniReply(text=self.text)


def test_spoken_form_keeps_it_short_and_clean():
    assert spoken_form("**Done.** Saved `report.pdf`") == "Done. Saved report.pdf"
    long = "First sentence here is fairly long indeed. " + "More detail follows. " * 20
    assert spoken_form(long, 80).endswith(".") and len(spoken_form(long, 80)) <= 80


def test_float32_audio_encoding():
    import base64
    import struct

    raw = base64.b64decode(pcm16_to_f32_b64(struct.pack("<3h", 0, 16384, -32768)))
    assert struct.unpack("<3f", raw) == (0.0, 0.5, -1.0)


async def run_voice(voice, events, settle=0.05):
    task = asyncio.create_task(voice.run())
    await asyncio.sleep(0)
    for ev in events:
        voice.bus.publish(ev)
    await asyncio.sleep(settle)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_voice_speaks_what_the_agent_says_with_the_model_voice():
    played = []

    async def player(pcm):
        played.append(len(pcm))

    omni = FakeOmni()
    voice = Voice(EventBus(), omni=omni, player=player, fallback=None)
    await run_voice(voice, [AgentSaid("Stopped."), TaskStatus("t1", "done", "Saved the file.")])
    assert omni.spoke == ["Stopped.", "Saved the file."] and played == [4800, 4800]
    assert voice.spoken[0]["voice"] == "minicpm"


async def test_voice_falls_back_to_the_system_voice():
    said = []

    async def fallback(text):
        said.append(text)

    voice = Voice(EventBus(), omni=FakeOmni(fail=True), fallback=fallback)
    await run_voice(voice, [AgentSaid("Stopped.")])
    assert said == ["Stopped."] and voice.spoken[0]["voice"] == "system"


async def test_a_done_summary_that_repeats_what_was_just_said_is_spoken_once():
    omni = FakeOmni()

    async def player(pcm):
        pass

    voice = Voice(EventBus(), omni=omni, player=player, fallback=None)
    await run_voice(voice, [AgentSaid("Saved the file."), TaskStatus("t1", "done", "Saved the file.")])
    assert omni.spoke == ["Saved the file."]


async def test_user_speech_interrupts_tezdive_speaking():
    started = asyncio.Event()

    async def slow_player(pcm):
        started.set()
        await asyncio.sleep(5)

    voice = Voice(EventBus(), omni=FakeOmni(), player=slow_player, fallback=None, tail_ms=0)
    task = asyncio.create_task(voice.run())
    await asyncio.sleep(0)
    voice.bus.publish(AgentSaid("A long answer."))
    await asyncio.wait_for(started.wait(), 1)
    assert voice.speaking
    voice.bus.publish(SpeechPartial("hang on"))
    await asyncio.sleep(0.05)
    assert not voice.speaking
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


class Mic(AudioSource):
    async def frames(self):
        for i in range(4):
            yield AudioFrame(b"\x01\x00" * 480, float(i * 30))


async def test_muted_while_speaking_turns_frames_into_silence():
    muted = [False, True, True, False]
    out = [f async for f in MutedWhile(Mic(), lambda: muted.pop(0)).frames()]
    assert [f.pcm == b"\x00" * 960 for f in out] == [False, True, True, False]
    assert [f.start_ms for f in out] == [0.0, 30.0, 60.0, 90.0]


def test_clean_note():
    assert clean_note('"Finder is in front. Nothing else matters here."') == "Finder is in front."
    assert clean_note("你提供的截图显示的是一个终端") == ""
    assert clean_note("") == ""
    assert clean_note("word " * 40).endswith("…")


async def test_eyes_publish_a_note_once_per_distinct_sight():
    bus = EventBus()
    notes = bus.subscribe(LiveNote)
    omni = FakeOmni(text="A dialog asks whether to save changes. More text.")
    eyes = Eyes(FakePlatform(), bus, omni)
    assert await eyes.look(b"png") == "A dialog asks whether to save changes."
    await eyes.look(b"png")  # same note again: not republished
    assert notes.qsize() == 1 and omni.described == 2
    assert notes.get_nowait().text == "A dialog asks whether to save changes."


async def test_eyes_skip_frames_while_paused_or_unchanged():
    class Plat(FakePlatform):
        def __init__(self):
            super().__init__()
            self.frames = [Frame(0.0, 10, 10, b"a"), None, Frame(0.0, 10, 10, b"b")]

        async def capture_for(self, consumer, max_width=1280, min_change=0.002):
            return self.frames.pop(0) if self.frames else None

    omni = FakeOmni()
    eyes = Eyes(Plat(), EventBus(), omni, period_s=0.01, min_interval_s=0.0, paused=lambda: False)
    task = asyncio.create_task(eyes.run())
    await asyncio.sleep(0.12)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert omni.described == 2  # two changed frames, the unchanged tick asked nothing
