"""Paused, it can be called by name, and "stop listening" pauses it."""

import asyncio

import pytest

from tezdive.core.events import (
    EventBus,
    LiveState,
    SettingsChanged,
    SpeechFinal,
    SpeechPartial,
    VoiceActivity,
)
from tezdive.live.conductor import listen_no_more
from tezdive.live.ear import Ear, calls
from tezdive.live.mode import LiveMode


@pytest.mark.parametrize(("text", "by"), [
    ("TezDive, открой почту", "pause"), ("Эй, TezDive, открой почту", "pause"),
    ("TezDive, какая сегодня погода?", "pause"), ("Слушай, TezDive, ты тут?", "pause"),
    ("TezDive.", "end"), ("Эй, TezDive!", "end"),
    # they talk about somebody with the same name, or call it by the way
    ("TezDive вчера звонил и сказал открыть", ""), ("TezDive открой почту", ""),
    ("Открой почту, TezDive", ""), ("Я говорил, что TezDive открыт", ""), ("Открой почту", ""), ("", ""),
])
def test_when_it_is_called(text, by):
    moments = {"word": (False, False), "pause": (True, False), "end": (True, True)}
    heard = [m for m, (paused, ended) in moments.items() if calls(text, paused=paused, ended=ended)]
    assert heard == (list(moments)[list(moments).index(by):] if by else [])


@pytest.mark.parametrize("text", [
    "Хватит слушать.", "TezDive, хватит слушать", "Спасибо, не слушай меня больше", "Больше не слушай", "Перестань меня слушать",
    "Всё, можешь не слушать", "Отключись, пожалуйста", "Усни", "stop listening", "Okay, go to sleep now"])
def test_stop_listening_is_understood(text):
    assert listen_no_more(text)


@pytest.mark.parametrize("text", [
    "Хватит", "Стоп", "Слушай", "Хватит слушать музыку", "Перестань слушать его", "Выключи музыку", "Спи спокойно",
    "Не слушай этот трек", "Слушай меня", "Отключи звук", "stop", "stop listening to music"])
def test_other_things_are_not_stop_listening(text):
    assert not listen_no_more(text)


class Agent:
    def __init__(self):
        self.bus = EventBus()
        self.stopped = 0

    async def start(self):
        pass

    async def stop(self):
        self.stopped += 1

    def running_instruction(self):
        return ""

    def hearing(self, *_a, **_k):
        pass

    async def _time_speech_to_action(self, _q):
        pass


class Conductor:
    def __init__(self):
        self.heard = []

    async def watch(self):
        await asyncio.Event().wait()

    def __getattr__(self, name):
        return lambda *a, **k: False

    async def hear(self, text, *_a, **_k):
        self.heard.append(text)
        return "start"


class Microphone:
    """Each `run` is one opening of the microphone; what it hears goes to the ear."""

    opened, closed = 0, 0

    async def run(self):
        type(self).opened += 1
        try:
            await asyncio.Event().wait()
        finally:
            type(self).closed += 1


async def until(true):
    async with asyncio.timeout(2):
        while not true():
            await asyncio.sleep(0.002)


async def test_called_by_name_it_listens_and_does_what_was_said_with_it():
    Microphone.opened = Microphone.closed = 0
    agent, conductor = Agent(), Conductor()
    ear, seen = Ear(agent.bus), agent.bus.subscribe(LiveState, VoiceActivity, SpeechPartial, SpeechFinal)
    skipped = []
    ear.skip = lambda: skipped.append(True)
    mode = LiveMode(agent, conductor, Microphone, ear=ear)
    run = asyncio.create_task(mode.run(start_on=False))
    events = lambda: [seen.get_nowait() for _ in range(seen.qsize())]
    try:
        await until(lambda: Microphone.opened == 1)
        assert [(e.state, e.by_name) for e in events()] == [("off", True)]
        # people talk near it: nothing gets out, and it does not go on listening to them
        ear.publish(VoiceActivity(True))
        ear.publish(SpeechPartial("Открой мне дверь пожалуйста Маша", 1, stable="Открой"))
        ear.publish(VoiceActivity(False))
        ear.publish(SpeechFinal("Открой мне дверь пожалуйста Маша", 1))
        assert events() == [] and skipped == [True] and not mode.on

        ear.publish(VoiceActivity(True))
        ear.publish(SpeechPartial("TezDive, от", 2, stable="TezDive,"))
        assert not mode.on
        ear.publish(SpeechPartial("TezDive, открой почту", 2, stable="TezDive, открой", paused=True))
        assert mode.on
        ear.publish(VoiceActivity(False))
        ear.publish(SpeechFinal("TezDive, открой почту", 2))
        got = events()
        assert isinstance(got[0], LiveState) and got[0].state == "listening"
        assert [e.active for e in got if isinstance(e, VoiceActivity)] == [True, False]  # the flower turns blue
        await until(lambda: conductor.heard == ["TezDive, открой почту"])
        assert Microphone.opened == 1  # the same microphone: no word is lost in between

        ear.publish(SpeechFinal("Спасибо, хватит слушать", 3))
        await until(lambda: Microphone.opened == 2)
        assert not mode.on and Microphone.closed == 1 and agent.stopped and events()[-1].state == "off"
        ear.publish(SpeechFinal("Закрой почту", 4))
        assert events() == [] and conductor.heard == ["TezDive, открой почту"]
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
    assert Microphone.closed == 2  # the end closes it


async def test_the_name_alone_opens_it_and_is_no_request():
    agent, conductor = Agent(), Conductor()
    ear = Ear(agent.bus)
    mode = LiveMode(agent, conductor, Microphone, ear=ear)
    run = asyncio.create_task(mode.run(start_on=False))
    try:
        await asyncio.sleep(0.01)
        ear.publish(SpeechPartial("TezDive", 1, stable="TezDive", paused=True))
        assert not mode.on  # "Марк... который из бухгалтерии"
        ear.publish(SpeechFinal("TezDive.", 1))
        assert mode.on
        ear.publish(SpeechFinal("Открой почту", 2))
        await until(lambda: conductor.heard == ["Открой почту"])
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)


async def test_without_the_setting_the_microphone_is_closed_while_paused():
    Microphone.opened = Microphone.closed = 0
    agent = Agent()
    mode = LiveMode(agent, Conductor(), Microphone)
    run = asyncio.create_task(mode.run(start_on=True))
    try:
        await until(lambda: Microphone.opened == 1)
        agent.bus.publish(SpeechFinal("Хватит слушать", 1))
        await until(lambda: not mode.on and Microphone.closed == 1)
        await asyncio.sleep(0.02)
        assert Microphone.opened == 1
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)


async def test_the_setting_opens_and_closes_the_microphone_and_nothing_else_happens():
    Microphone.opened = Microphone.closed = 0
    agent = Agent()
    ear, seen = Ear(agent.bus, by_name=False), agent.bus.subscribe(LiveState)
    mode = LiveMode(agent, Conductor(), Microphone, ear=ear)
    run = asyncio.create_task(mode.run(start_on=False))

    def choose(by_name):
        ear.by_name = by_name
        agent.bus.publish(SettingsChanged())
    try:
        await asyncio.sleep(0.01)
        assert Microphone.opened == 0
        choose(True)
        await until(lambda: Microphone.opened == 1)
        choose(True)  # another setting changed
        choose(False)
        await until(lambda: Microphone.closed == 1)
        assert [e.by_name for e in (seen.get_nowait() for _ in range(seen.qsize()))] == [False, True, False]

        await mode.turn_on()
        await until(lambda: Microphone.opened == 2)
        choose(True)  # while it listens: it goes on listening, and waits for its name after that
        await asyncio.sleep(0.01)
        assert mode.on and Microphone.closed == 1
        await mode.turn_off()
        await until(lambda: Microphone.opened == 3)
        ear.publish(SpeechFinal("TezDive.", 1))
        assert mode.on and agent.stopped == 1
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)


async def test_no_trouble_is_shown_while_it_only_waits_for_the_name():
    from tezdive.core.events import Trouble

    class Broken:
        tries = 0

        async def run(self):
            type(self).tries += 1
            raise RuntimeError("no microphone")

    agent = Agent()
    trouble = agent.bus.subscribe(Trouble)
    mode = LiveMode(agent, Conductor(), Broken, ear=Ear(agent.bus))
    mode.retry_s = mode.retry_most_s = mode.trouble_s = mode.give_up_s = 0.01
    run = asyncio.create_task(mode.run(start_on=False))
    try:
        await until(lambda: Broken.tries >= 3)  # and it goes on trying
        assert trouble.empty() and not mode.on
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
