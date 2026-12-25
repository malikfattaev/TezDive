"""It reads answers aloud, and is silent as soon as somebody speaks."""

from __future__ import annotations

import asyncio
import contextlib

from tezdive.core.events import AnswerShown, EventBus, LiveState, VoiceActivity
from tezdive.say.speaker import Speaker


class FakeVoice:
    ready = True
    lasts_s = 0.0

    def __init__(self):
        self.did = []

    def load(self):
        pass

    def read(self, sentence):
        return sentence

    def play(self, sound):
        self.did.append(sound)
        return self.lasts_s

    def stop(self):
        self.did.append("<stop>")


async def until(true):
    async with asyncio.timeout(3):
        while not true():
            await asyncio.sleep(0.002)


@contextlib.asynccontextmanager
async def speaking(on=True):
    bus, voice = EventBus(), FakeVoice()
    task = asyncio.create_task(Speaker(bus, voice).run())
    await asyncio.sleep(0)
    if on:
        bus.publish(LiveState("listening"))
    try:
        yield bus, voice
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_an_answer_is_read_sentence_by_sentence_and_once():
    async with speaking() as (bus, voice):
        bus.publish(AnswerShown("Нашёл 2 письма. Открыть?"))
        bus.publish(AnswerShown("Нашёл 2 письма. Открыть?"))  # the end of the task shows it again
        bus.publish(AnswerShown("Готово."))
        await until(lambda: "Готово." in voice.did)
        assert voice.did == ["Нашёл два письма.", "Открыть?", "Готово."]


async def test_it_is_silent_when_somebody_speaks_and_does_not_go_on():
    async with speaking() as (bus, voice):
        voice.lasts_s = 60
        bus.publish(AnswerShown("Первое. Второе."))
        bus.publish(AnswerShown("Третье."))
        await until(lambda: voice.did)
        bus.publish(VoiceActivity(True))
        await until(lambda: "<stop>" in voice.did)
        voice.lasts_s = 0
        bus.publish(VoiceActivity(False))
        bus.publish(AnswerShown("Первое. Второе."))  # asked again: said again
        await until(lambda: voice.did[-1] == "Второе.")
        assert [d for d in voice.did if d != "<stop>"] == ["Первое.", "Первое.", "Второе."]


async def test_an_answer_waits_while_somebody_speaks():
    async with speaking() as (bus, voice):
        bus.publish(VoiceActivity(True))
        bus.publish(AnswerShown("Готово."))
        await asyncio.sleep(0.05)
        assert voice.did == []
        bus.publish(VoiceActivity(False))
        await until(lambda: voice.did == ["Готово."])


async def test_pause_silences_it():
    async with speaking() as (bus, voice):
        voice.lasts_s = 60
        bus.publish(AnswerShown("Первое. Второе."))
        await until(lambda: voice.did)
        bus.publish(LiveState("off"))
        await until(lambda: voice.did == ["Первое.", "<stop>"])
        bus.publish(AnswerShown("Готово."))
        await asyncio.sleep(0.05)
        assert voice.did == ["Первое.", "<stop>"]


async def test_a_voice_that_fails_does_not_end_anything():
    async with speaking() as (bus, voice):
        voice.play = lambda sound: 1 / 0
        bus.publish(AnswerShown("Первое."))
        await asyncio.sleep(0.05)
        del voice.play
        bus.publish(AnswerShown("Второе."))
        await until(lambda: voice.did == ["Второе."])
