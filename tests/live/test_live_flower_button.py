"""Play in the flower on the screen turns listening on, pause turns it off, and Vocenna goes on running."""

import asyncio

from vocenna.core.events import EventBus, LiveState, StripClicked
from vocenna.live.mode import LiveMode
from vocenna.live.run import _flower_button


class Agent:
    def __init__(self):
        self.bus = EventBus()
        self.starting = asyncio.Event()

    async def start(self):
        await self.starting.wait()

    async def stop(self):
        pass

    async def _time_speech_to_action(self, _q):
        pass


class Conductor:
    def __init__(self):
        self.queue = []

    async def watch(self):
        await asyncio.Event().wait()

    def speaking(self, _on):
        pass


class Speech:
    async def run(self):
        await asyncio.Event().wait()


async def test_play_listens_pause_does_not_and_nothing_ends():
    agent = Agent()
    states = agent.bus.subscribe(LiveState)
    mode = LiveMode(agent, Conductor(), Speech)
    button, run = asyncio.create_task(_flower_button(agent.bus)), asyncio.create_task(mode.run(start_on=False))

    async def state():
        return (await asyncio.wait_for(states.get(), 1)).state

    try:
        agent.starting.set()
        assert await state() == "off" and not mode.on
        agent.bus.publish(StripClicked("go_now", "", "t1"))  # another button
        for expected in ("listening", "off", "listening"):
            agent.bus.publish(StripClicked("toggle", "", ""))
            assert await state() == expected and mode.on == (expected == "listening")
        assert not run.done() and not button.done()
    finally:
        for t in (button, run):
            t.cancel()
        await asyncio.gather(button, run, return_exceptions=True)


async def test_play_pressed_while_it_is_starting_counts():
    agent = Agent()
    states = agent.bus.subscribe(LiveState)
    mode = LiveMode(agent, Conductor(), Speech)
    button, run = asyncio.create_task(_flower_button(agent.bus)), asyncio.create_task(mode.run(start_on=False))
    try:
        await asyncio.sleep(0.01)
        agent.bus.publish(StripClicked("toggle", "", ""))
        await asyncio.sleep(0.01)
        agent.starting.set()
        assert [(await asyncio.wait_for(states.get(), 1)).state for _ in range(2)] == ["off", "listening"]
    finally:
        for t in (button, run):
            t.cancel()
        await asyncio.gather(button, run, return_exceptions=True)
