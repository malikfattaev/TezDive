"""It reads answers aloud, and is silent as soon as somebody speaks."""

from __future__ import annotations

import asyncio
import contextlib

from tezdive.core.events import (
    AnswerReady,
    EventBus,
    LiveState,
    SettingsChanged,
    SpeechFinal,
    VoiceActivity,
)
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
        bus.publish(AnswerReady("Нашёл 2 письма. Открыть?"))
        bus.publish(AnswerReady("Нашёл 2 письма. Открыть?"))  # the end of the task shows it again
        bus.publish(AnswerReady("Готово."))
        await until(lambda: "Готово." in voice.did)
        assert voice.did == ["Нашёл два письма.", "Открыть?", "Готово."]


async def test_voice_or_text_counts_at_once(monkeypatch):
    monkeypatch.setenv("TEZDIVE_ANSWERS", "text")
    async with speaking() as (bus, voice):
        bus.publish(AnswerReady("Первое."))
        monkeypatch.setenv("TEZDIVE_ANSWERS", "voice")
        await asyncio.sleep(0.01)
        bus.publish(SettingsChanged())
        bus.publish(AnswerReady("Второе."))
        await until(lambda: voice.did)
        assert voice.did == ["Второе."]


async def test_it_is_silent_when_somebody_speaks_and_does_not_go_on():
    async with speaking() as (bus, voice):
        voice.lasts_s = 60
        bus.publish(AnswerReady("Первое. Второе."))
        bus.publish(AnswerReady("Третье."))
        await until(lambda: voice.did)
        bus.publish(VoiceActivity(True))
        await until(lambda: "<stop>" in voice.did)
        voice.lasts_s = 0
        bus.publish(SpeechFinal("Подожди", 1))
        bus.publish(VoiceActivity(False))
        await asyncio.sleep(0.05)
        assert [d for d in voice.did if d != "<stop>"] == ["Первое."]
        bus.publish(AnswerReady("Первое. Второе."))  # asked again: said again
        await until(lambda: voice.did[-1] == "Второе.")
        assert [d for d in voice.did if d != "<stop>"] == ["Первое.", "Первое.", "Второе."]


async def test_an_answer_that_a_noise_broke_off_is_said_once_more():
    """"Do you hear me?" was answered, and nobody heard it (26 Dec)."""
    async with speaking() as (bus, voice):
        voice.lasts_s = 60
        bus.publish(AnswerReady("Да, слышу."))
        for n in (1, 2, 2):
            await until(lambda n=n: voice.did.count("Да, слышу.") == n)
            bus.publish(VoiceActivity(True))
            await until(lambda n=n: voice.did.count("<stop>") == n)
            bus.publish(VoiceActivity(False))
        await asyncio.sleep(0.05)
        assert voice.did.count("Да, слышу.") == 2  # not for as long as it is noisy


async def test_words_that_come_in_after_all_keep_it_silent():
    async with speaking() as (bus, voice):
        voice.lasts_s = 60
        bus.publish(AnswerReady("Первое."))
        await until(lambda: voice.did)
        bus.publish(VoiceActivity(True))
        bus.publish(VoiceActivity(False))
        bus.publish(SpeechFinal("Стоп", 1))
        await asyncio.sleep(0.05)
        assert voice.did == ["Первое.", "<stop>"]


async def test_an_answer_waits_while_somebody_speaks():
    async with speaking() as (bus, voice):
        bus.publish(VoiceActivity(True))
        bus.publish(AnswerReady("Готово."))
        await asyncio.sleep(0.05)
        assert voice.did == []
        bus.publish(VoiceActivity(False))
        await until(lambda: voice.did == ["Готово."])


async def test_pause_silences_it():
    async with speaking() as (bus, voice):
        voice.lasts_s = 60
        bus.publish(AnswerReady("Первое. Второе."))
        await until(lambda: voice.did)
        bus.publish(LiveState("off"))
        await until(lambda: voice.did == ["Первое.", "<stop>"])
        bus.publish(AnswerReady("Готово."))
        await asyncio.sleep(0.05)
        assert voice.did == ["Первое.", "<stop>"]


async def test_a_voice_that_fails_does_not_end_anything():
    async with speaking() as (bus, voice):
        voice.play = lambda sound: 1 / 0
        bus.publish(AnswerReady("Первое."))
        await asyncio.sleep(0.05)
        del voice.play
        bus.publish(AnswerReady("Второе."))
        await until(lambda: voice.did == ["Второе."])
