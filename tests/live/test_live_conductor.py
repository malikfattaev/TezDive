"""What the conductor deals with itself, and what goes to the planner. Fakes only: no model, mic or Mac."""

import asyncio

import pytest

from vocenna.core.events import AgentSaid, EventBus, NeedsConfirmation
from vocenna.core.types import Action, ActionKind
from vocenna.live.conductor import Conductor


class FakeAgent:
    def __init__(self, running=""):
        self.running = running
        self.calls = []

    def running_instruction(self):
        return self.running

    async def stop(self, task_id=None):
        self.calls.append(("stop",))
        self.running = ""

    async def add(self, text):
        self.calls.append(("add", text))

    async def clear_strip(self):
        pass

    def set_speaking(self, on):
        pass

    def hearing(self, text, utterance, *, paused=False):
        pass

    async def resume(self, note="continue"):
        self.calls.append(("resume",))
        self.running = "resumed"
        return "t10"

    async def observe(self):
        return 'App: TextEdit | Window: "Untitled"\n#e1 window "Untitled"'


class FakeGate:
    def __init__(self):
        self.calls = []

    def approve(self):
        self.calls.append("approve")
        return True

    def cancel(self):
        self.calls.append("cancel")
        return True


def make(running=""):
    bus = EventBus()
    said = bus.subscribe(AgentSaid)
    agent, gate = FakeAgent(running), FakeGate()
    return Conductor(agent, bus, safety=gate), agent, gate, said


@pytest.mark.parametrize("said", ["Open TextEdit and type hello.", "Thank you.", "Sam.", "она вчера звонила", "right"])
async def test_whatever_is_said_goes_to_the_planner_as_it_was_said(said):
    c, agent, _gate, _said = make()
    assert await c.hear(said) == "start" and agent.calls == [("add", said)]
    agent.running, agent.calls = "something", []
    assert await c.hear(said) == "added" and agent.calls == [("add", said)]


@pytest.mark.parametrize("words", ["Stop!", "Vocenna, стоп"])
async def test_stop_needs_no_model(words):
    c, agent, _gate, said = make(running="write a poem")
    assert await c.hear(words) == "stop"
    assert agent.calls == [("stop",)] and said.get_nowait().text == "Stopped."


async def test_yes_and_no_answer_a_pending_confirmation():
    c, agent, gate, _said = make(running="send the email")
    await c.on_event(NeedsConfirmation(Action(ActionKind.CLICK), "send the email to Ana"))
    await asyncio.sleep(0.32)
    assert await c.hear("Yes.") == "approve"
    await c.on_event(NeedsConfirmation(Action(ActionKind.CLICK), "send the email to Ana"))
    assert await c.hear("No, don't.") == "deny"
    assert gate.calls == ["approve", "cancel"] and agent.calls == []


async def test_live_mode_refuses_to_listen_to_a_silent_microphone():
    # Found with a real Mac: the host app was not allowed to record, macOS returned zeros and
    # live mode claimed to be listening.
    from vocenna.core.events import LiveState
    from vocenna.live.mode import LiveMode
    from vocenna.live.run import is_digital_silence

    assert is_digital_silence(b"\x00" * 64) and not is_digital_silence(b"\x00\x01" * 32)

    class Agent(FakeAgent):
        bus = EventBus()

        async def start(self):
            pass

        async def _time_speech_to_action(self, q):
            await asyncio.sleep(3600)

    agent = Agent()
    states = agent.bus.subscribe(LiveState)
    lines = []

    silent = [True, True, False]  # the lid is shut at the start, and opened later

    async def blocked():
        return "the microphone is delivering pure silence" if silent.pop(0) else None

    started = []
    mode = LiveMode(agent, Conductor(agent, agent.bus), lambda: started.append(1), on_line=lines.append,
                    mic_check=blocked)
    mode.retry_most_s = 0.1
    task = asyncio.create_task(mode.run())
    await asyncio.sleep(0.05)
    assert not mode.on and not started
    assert states.get_nowait().state == "off"
    assert any("NOT listening" in line for line in lines)
    await asyncio.sleep(0.3)
    assert mode.on and started and states.get_nowait().state == "listening"  # by itself, once it gives sound
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)



async def test_okay_approves_a_pending_confirmation():
    c, _agent, gate, _said = make(running="send the email")
    await c.on_event(NeedsConfirmation(Action(ActionKind.CLICK), "send the email to Ana"))
    await asyncio.sleep(0.32)
    assert await c.hear("Okay.") == "approve" and gate.calls == ["approve"]

