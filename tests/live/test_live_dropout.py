"""Vocenna must not say Listening while it is deaf: a speech source that ends is started again."""

from __future__ import annotations

import asyncio
import contextlib

from test_live_conductor import FakeAgent

from vocenna.core.events import (
    EventBus,
    LiveState,
    SpeechFinal,
    SpeechPartial,
    TaskStatus,
    Trouble,
)
from vocenna.live.conductor import Conductor
from vocenna.live.mode import LiveMode


class Agent(FakeAgent):
    def __init__(self):
        super().__init__()
        self.bus = EventBus()

    async def start(self):
        pass

    async def _time_speech_to_action(self, q):
        pass


class Source:
    """Plays one entry of the script per connection: what it says, then how it ends."""

    def __init__(self, test):
        self.test, self._next_id, self.connected = test, 0, True

    async def run(self):
        self.test.connections += 1
        says, end = self.test.script.pop(0) if self.test.script else ([], "stays")
        for kind, text in says:
            self.test.bus.publish(kind(text, self._next_id))
        await asyncio.sleep(0.01)
        if end == "stays":
            await asyncio.Event().wait()
        if end is not None:
            raise end


class Live:
    def __init__(self, *script):
        self.script, self.connections = list(script), 0
        agent = Agent()
        self.bus, self.lines = agent.bus, []
        self.mode = LiveMode(agent, Conductor(agent, agent.bus), lambda: Source(self), on_line=self.lines.append)
        m = self.mode
        m.retry_s, m.retry_most_s, m.steady_s, m.trouble_s, m.give_up_s = 0.01, 0.05, 0.05, 0.2, 0.6
        self.got = self.bus.subscribe(LiveState, Trouble, SpeechFinal)

    async def run(self, seconds):
        task = asyncio.create_task(self.mode.run())
        await asyncio.sleep(seconds)
        on = self.mode.on
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        events = []
        while not self.got.empty():
            events.append(self.got.get_nowait())
        return on, events


async def test_a_clean_end_and_a_network_error_are_dropouts_nobody_notices():
    live = Live(([], None), ([], ConnectionError("reset")))
    on, events = await live.run(0.4)
    assert on and live.connections == 3
    assert not [e for e in events if isinstance(e, Trouble)]


async def test_words_heard_before_the_dropout_are_kept_and_new_ones_are_new():
    live = Live(([(SpeechPartial, "open the")], None), ([(SpeechFinal, "Open Notes.")], "stays"))
    _, events = await live.run(0.3)
    assert [(e.text, e.utterance_id) for e in events if isinstance(e, SpeechFinal)] == [
        ("open the", 0), ("Open Notes.", 1)]


async def test_trouble_shows_while_it_lasts_and_goes_when_it_is_back():
    live = Live(*[([], OSError("no network"))] * 6)
    live.mode.retry_most_s, live.mode.trouble_s = 0.05, 0.1
    on, events = await live.run(0.6)
    assert on and len([e for e in events if isinstance(e, Trouble)]) == 1
    after = events[[isinstance(e, Trouble) for e in events].index(True) + 1:]
    assert next(e.state for e in after if isinstance(e, LiveState)) == "listening"


async def test_it_gives_up_and_says_so():
    live = Live(*[([], OSError("no network"))] * 500)
    on, events = await live.run(1.2)
    assert not on
    assert [e.state for e in events if isinstance(e, LiveState)][:2] == ["listening", "off"]
    told = [e.detail for e in events if isinstance(e, Trouble)]
    assert len(told) == 2 and "Press" in told[-1]


async def test_one_bad_event_does_not_end_listening_or_the_conductor():
    live = Live(([(SpeechFinal, "Open Notes.")], "stays"))
    mode, heard, followed = live.mode, [], []

    async def hear(text, *a, **k):
        heard.append(text)
        if len(heard) == 1:
            raise ValueError("bad")
        return "start"

    async def on_event(ev):
        followed.append(ev)
        raise ValueError("bad")

    mode.conductor.hear, mode.conductor.on_event = hear, on_event
    task = asyncio.create_task(mode.run())
    await asyncio.sleep(0.15)
    live.bus.publish(SpeechFinal("Open Mail.", 7))
    live.bus.publish(TaskStatus("t", "running", "a"))
    live.bus.publish(TaskStatus("t", "done", "b"))
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert heard == ["Open Notes.", "Open Mail."]
    assert len([e for e in followed if isinstance(e, TaskStatus)]) == 2
