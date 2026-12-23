"""The conductor passes canvas signals on: not when nothing is on the overlay, not after a
stop or a clear, not more than one a second."""

from tezdive.core.events import CanvasSignal, Drawing, EventBus, TaskStatus
from tezdive.live.conductor import Conductor


class Agent:
    def __init__(self):
        self.running = "play"
        self.got = []
        self.calls = []

    def running_instruction(self):
        return self.running

    async def signal(self, ev):
        self.got.append(ev.name)
        return bool(self.running)

    async def stop(self, task_id=None):
        self.calls.append("stop")
        self.running = ""

    async def steer(self, text):
        self.calls.append(("steer", text))


def sig(name, at, widget="rps"):
    return CanvasSignal(name, widget=widget, at_ms=at)


async def test_signals_need_a_canvas_and_come_at_most_once_a_second():
    agent = Agent()
    c = Conductor(agent, EventBus())
    assert (await c.signalled(sig("a", 0))).startswith("dropped")  # nothing on the overlay
    await c.on_event(Drawing("canvas", "rps", text="<b>3</b>"))
    assert await c.signalled(sig("b", 10_000)) == "passed on"
    assert (await c.signalled(sig("c", 10_400))).startswith("dropped: too soon")
    assert await c.signalled(sig("d", 11_100)) == "passed on"
    assert (await c.signalled(sig("e", 20_000, widget="other"))).startswith("dropped")  # not one of ours
    assert agent.got == ["b", "d"]


async def test_no_signals_after_canvas_clear_or_stop():
    agent = Agent()
    c = Conductor(agent, EventBus())
    await c.on_event(Drawing("canvas", "rps", text="x"))
    await c.on_event(Drawing("canvas_clear", "rps"))
    assert (await c.signalled(sig("a", 5_000))).startswith("dropped")
    await c.on_event(Drawing("canvas", "rps", text="x"))
    assert await c.signalled(sig("b", 10_000)) == "passed on"
    assert await c.hear("stop") == "stop"
    assert (await c.signalled(sig("c", 20_000))).startswith("dropped")
    await c.on_event(Drawing("canvas", "rps", text="x"))  # a new game
    agent.running = "play again"
    await c.on_event(TaskStatus("t2", "stopped", "stopped by user"))  # stopped from the menu
    assert (await c.signalled(sig("d", 30_000))).startswith("dropped")
    assert agent.got == ["b"]


async def test_a_session_at_rest_takes_new_words_directly_and_gets_what_was_queued():
    agent = Agent()
    agent.rest = False
    agent.at_rest = lambda: agent.rest
    c = Conductor(agent, EventBus())
    c.queue.append("open the notes")  # said while it was answering a signal
    agent.rest = True
    await c.on_event(TaskStatus("t1", "armed", "waiting for the canvas or the user (1)"))
    assert ("steer", "open the notes") in agent.calls and not c.queue
    assert await c.hear("next round please") == "start"  # not queued behind a task that never ends
    assert agent.calls[-1] == ("steer", "next round please")


async def test_taking_one_drawing_down_leaves_the_canvas_able_to_signal():
    agent = Agent()
    c = Conductor(agent, EventBus())
    await c.on_event(Drawing("canvas", "rps", text="x"))
    await c.on_event(Drawing("clear", "d4"))  # one arrow, say
    assert await c.signalled(sig("a", 5_000)) == "passed on"
