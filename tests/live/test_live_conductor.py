"""The conductor decides what an utterance means. Fakes only: no model, mic or Mac."""

import asyncio

import pytest

from tezdive.core.events import AgentSaid, EventBus, NeedsConfirmation, TaskStatus
from tezdive.core.types import Action, ActionKind
from tezdive.decide.planners.fake import FakePlanner
from tezdive.live.conductor import Conductor, is_noise, parse_decision


class FakeAgent:
    def __init__(self, running=""):
        self.running = running
        self.calls = []

    def running_instruction(self):
        return self.running

    async def steer(self, text):
        self.calls.append(("steer", text))
        if not self.running:
            self.running = text

    async def start_task(self, text):
        self.calls.append(("start", text))
        self.running = text
        return "t9"

    async def stop(self, task_id=None):
        self.calls.append(("stop",))
        self.running = ""

    async def add(self, text):
        self.calls.append(("add", text))

    async def dismiss(self):
        self.calls.append(("dismiss",))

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


def make(running="", talker=None):
    bus = EventBus()
    said = bus.subscribe(AgentSaid)
    agent, gate = FakeAgent(running), FakeGate()
    return Conductor(agent, bus, talker=talker, safety=gate), agent, gate, said


def test_noise_and_parse_helpers():
    assert is_noise("[BLANK_AUDIO]") and is_noise(" Thank you. ") and is_noise("(music)")
    assert is_noise("and...") and is_noise("Hi.")  # a trailing fragment after a pause, a greeting
    assert not is_noise("open Slack")
    assert parse_decision("change type goodbye instead\n") == ("change", "type goodbye instead")
    assert parse_decision('answer "TextEdit is open."') == ("answer", "TextEdit is open.")
    assert parse_decision("Queue: open Slack") == ("queue", "open Slack")
    assert parse_decision("I think the user wants...") == ("", "")


async def test_idle_utterance_starts_a_task_without_a_model_call():
    talker = FakePlanner(["ignore"])
    c, agent, _gate, _said = make(talker=talker)
    assert await c.hear("Open TextEdit and type hello.") == "start"
    assert agent.calls == [("steer", "Open TextEdit and type hello.")]
    assert talker.calls == []


async def test_noise_is_ignored():
    c, agent, _gate, _said = make()
    assert await c.hear("[BLANK_AUDIO]") == "ignore"
    assert await c.hear("Thank you.") == "ignore"
    assert agent.calls == []


async def test_stop_needs_no_model_and_clears_the_queue():
    talker = FakePlanner(["ignore"])
    c, agent, _gate, said = make(running="write a poem", talker=talker)
    c.queue.append("open Slack")
    assert await c.hear("Stop!") == "stop"
    assert agent.calls == [("stop",)] and not c.queue and talker.calls == []
    assert said.get_nowait().text == "Stopped."


@pytest.mark.parametrize(
    ("reply", "decision", "call"),
    [
        ("change make it about cricket", "change", ("steer", "make it about cricket")),
        ("stop", "stop", ("stop",)),
        ("ignore", "ignore", None),
    ],
)
async def test_talker_decides_while_a_task_runs(reply, decision, call):
    c, agent, _gate, _said = make(running="write a poem in TextEdit", talker=FakePlanner([reply]))
    assert await c.hear("actually make it about cricket") == decision
    assert agent.calls == ([call] if call else [])


async def test_talker_sees_the_task_the_screen_and_the_words():
    talker = FakePlanner(["answer TextEdit is open."])
    c, _agent, _gate, said = make(running="write a poem in TextEdit", talker=talker)
    assert await c.hear("what app is open?") == "answer"
    assert said.get_nowait().text == "TextEdit is open."
    prompt = talker.calls[0].messages[-1].text
    assert "write a poem in TextEdit" in prompt and "App: TextEdit" in prompt
    assert 'The user just said: "what app is open?"' in prompt


async def test_queued_request_starts_when_the_task_ends():
    c, agent, _gate, said = make(running="write a poem", talker=FakePlanner(["queue open Slack"]))
    assert await c.hear("and after that open Slack") == "queue"
    assert list(c.queue) == ["open Slack"] and agent.calls == []
    assert "next" in said.get_nowait().text
    agent.running = ""
    await c.on_event(TaskStatus("t1", "done", "wrote it"))
    assert agent.calls == [("start", "open Slack")] and not c.queue


async def test_broken_talker_falls_back_to_changing_the_task():
    c, agent, _gate, _said = make(running="write a poem", talker=FakePlanner([], error=RuntimeError("down")))
    assert await c.hear("make it shorter") == "change"
    assert agent.calls == [("steer", "make it shorter")]


async def test_user_took_over_then_continue_resumes():
    c, agent, _gate, _said = make(running="write a poem")
    agent.running = ""
    await c.on_event(TaskStatus("t1", "stopped", "user took over"))
    assert await c.hear("continue") == "continue"
    assert agent.calls == [("resume",)]


async def test_a_plain_stop_does_not_leave_it_paused():
    c, _agent, _gate, _said = make()
    await c.on_event(TaskStatus("t1", "stopped", "stopped by user"))
    assert await c.hear("continue") == "start"  # nothing to resume: treated as a request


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
    from tezdive.core.events import LiveState
    from tezdive.live.mode import LiveMode
    from tezdive.live.run import is_digital_silence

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



async def test_later_steps_of_one_request_wait_their_turn_without_asking_a_model():
    talker = FakePlanner(["ignore"])
    c, agent, _gate, _said = make(running="open Chrome", talker=talker)
    assert await c.hear_more("open Gmail", ["open Chrome"]) == "next"
    assert await c.hear_more("type hello", ["open Chrome", "open Gmail"]) == "next"
    assert agent.calls == [] and talker.calls == [] and list(c.queue) == ["open Gmail", "type hello"]
    agent.running = ""
    await c.on_event(TaskStatus("t1", "done", "opened"))
    assert agent.calls == [("start", "open Gmail")] and list(c.queue) == ["type hello"]


async def test_a_failed_step_drops_the_steps_queued_behind_it():
    c, agent, _gate, _said = make(running="open Chrome")
    await c.hear_more("open Gmail", ["open Chrome"])
    agent.running = ""
    await c.on_event(TaskStatus("t1", "failed", "Chrome is not installed"))
    assert not c.queue and agent.calls == []


async def test_a_later_step_when_idle_starts_a_task_and_carries_context_for_pronouns():
    c, agent, _gate, _said = make()
    assert await c.hear_more("open Gmail", ["open Chrome"]) == "start"
    agent.running = ""
    assert await c.hear_more("send it to Ana", ["open Chrome", "write a note"]) == "start"
    assert agent.calls[0] == ("steer", "open Gmail")
    assert agent.calls[1][1].startswith("send it to Ana (I had just asked:") and "write a note" in agent.calls[1][1]


async def test_a_step_the_router_can_do_keeps_its_bare_words():
    from tezdive.decide.router import RuleRouter

    c, agent, _gate, _said = make()
    agent.router = RuleRouter("macos")
    assert await c.hear_more("make it bold", ["type hello"]) == "start"
    assert agent.calls == [("steer", "make it bold")]  # no context added: one key press, no model


async def test_in_a_conversation_words_said_mid_task_go_to_the_planner_not_a_second_model():
    from tezdive.decide.router import RuleRouter

    talker = FakePlanner(["ignore"])
    c, agent, _gate, _said = make(running="write an email in Gmail", talker=talker)
    agent.conversation = True
    agent.router = RuleRouter("macos")
    assert await c.hear("that's the wrong address, use the other one") == "told"  # a correction interrupts
    assert await c.hear("select all") == "next"  # one key press: queued for right after
    assert agent.calls == [("steer", "that's the wrong address, use the other one")]
    assert list(c.queue) == ["select all"] and talker.calls == []
    assert await c.hear_more("attach the report", ["write an email"]) == "next"  # after it, in order
    c.queue.clear()
    assert await c.hear_more("attach the report", ["write an email"]) == "added"
    assert agent.calls[-1] == ("add", "After that, also: attach the report")  # does not interrupt
    assert await c.hear("why is it taking so long") == "added"
    assert agent.calls[-1] == ("add", "why is it taking so long")


async def test_remarks_and_fragments_do_not_become_tasks():
    from tezdive.live.conductor import is_remark

    assert is_remark("Oh, good, looks good") and is_remark("yeah, interesting, this looks good")
    assert is_remark("Nice.") and not is_remark("looks good, now open Slack") and not is_remark("make it good")
    c, agent, _gate, _said = make()
    for said in ("Oh, good, looks good", "yeah, interesting, this looks good", "It's.", "Uh."):
        assert await c.hear(said) == "ignore", said
    assert agent.calls == []
    assert await c.hear("Stop") == "stop"  # one word, but a command


async def test_a_one_word_reply_to_the_agents_question_goes_through():
    c, agent, _gate, _said = make()
    await c.on_event(TaskStatus("t1", "needs_input", "Which profile: Home, Sam or Work?"))
    assert await c.hear("Sam.") == "start"
    assert agent.calls == [("steer", "Sam.")]
    await c.on_event(TaskStatus("t2", "running", ""))
    agent.running = ""
    await c.on_event(TaskStatus("t2", "done", "switched"))
    assert await c.hear("Nice.") == "ignore"  # no question pending any more


async def test_okay_approves_a_pending_confirmation_even_though_it_is_otherwise_noise():
    c, _agent, gate, _said = make(running="send the email")
    await c.on_event(NeedsConfirmation(Action(ActionKind.CLICK), "send the email to Ana"))
    await asyncio.sleep(0.32)
    assert await c.hear("Okay.") == "approve" and gate.calls == ["approve"]


def test_corrections_are_told_apart_from_additions():
    from tezdive.live.conductor import is_correction

    for said in ("No, not that one", "wait, use the other profile", "actually make it blue", "that's wrong",
                 "I said the second email", "use the work account instead"):
        assert is_correction(said), said
    for said in ("open the email", "take a screenshot of it", "why is it slow", "and send it to me on WhatsApp"):
        assert not is_correction(said), said


def test_only_commands_that_just_open_things_may_run_before_the_words_settle():
    from tezdive.decide.router import RuleRouter

    c, agent, _gate, _said = make()
    agent.router = RuleRouter("macos")
    assert not c.opens_something("open Gmail")  # no site is known until they have opened it once
    agent.router.apps.learned.learn("gmail", "https://mail.google.com")
    assert c.opens_something("open Gmail")
    assert not c.opens_something("open Slack") and not c.opens_something("open the door")  # not known to exist
    c = Conductor(agent, c.bus, apps=["Slack"])
    assert c.opens_something("open Slack")
    assert not c.opens_something("type bread")  # "type bread and butter" must not be cut short
    assert not c.opens_something("select all") and not c.opens_something("search for the Uber email")


async def test_remove_it_clears_the_overlay_at_once_but_only_when_something_is_there():
    from tezdive.core.events import ActionStarted, Drawing
    from tezdive.core.types import Action, ActionKind

    conductor, agent, *_ = make(running="teach me to create a project")
    # nothing of ours on screen: "close it" is about the user's own window, so the planner gets it
    await conductor.hear("You can close it.")
    assert ("dismiss",) not in agent.calls
    # a teaching step is up: every way of saying it works, without a model
    for said in ("Got it, got it. You can remove it.", "I asked you to close it.", "Got it."):
        await conductor.on_event(ActionStarted(Action(ActionKind.SHOW, text="Click New project")))
        agent.calls.clear()
        assert await conductor.hear(said) == "dismiss" and agent.calls == [("dismiss",)]
    # the same for a drawing or a canvas, and mid-sentence
    await conductor.on_event(Drawing("canvas", "timer", text="<b>3</b>"))
    agent.calls.clear()
    assert await conductor.hear_more("close the timer", []) == "dismiss" and agent.calls == [("dismiss",)]
    # what names something else is never swallowed
    await conductor.on_event(Drawing("add", "d1", "circle"))
    agent.calls.clear()
    assert await conductor.hear("Close this window please") != "dismiss"


async def test_spoken_moves_press_keys_and_right_alone_needs_something_to_steer():
    from tezdive.core.events import ActionStarted
    from tezdive.core.types import Action, ActionKind

    conductor, agent, *_ = make()
    assert await conductor.hear("Right.") == "ignore"  # "right", as in "yes"
    assert await conductor.hear("Down.") == "move" and agent.calls == [("steer", "Down.")]
    agent.running = ""
    await conductor.on_event(ActionStarted(Action(ActionKind.KEY, text="down")))
    assert await conductor.hear("Right.") == "move"
    # a move said while another is being made waits its turn
    assert await conductor.hear("Left.") == "next" and list(conductor.queue) == ["Left."]
    # the planner playing by itself gives way to the user
    conductor, agent, *_ = make(running="play 2048")
    await conductor.on_event(ActionStarted(Action(ActionKind.KEY, text="up")))
    assert await conductor.hear("left, down") == "move"
    assert agent.calls == [("stop",), ("steer", "left, down")]


async def test_the_sound_does_not_wait_for_the_task_under_way():
    from tezdive.decide.router import RuleRouter

    c, agent, _gate, _said = make(running="write an email in Gmail")
    agent.conversation, agent.router, done = True, RuleRouter("macos"), []

    async def beside(actions):
        done.extend(actions)

    agent.beside = beside
    assert await c.hear("сделай потише") == "did" and await c.hear("поставь на паузу") == "did"
    assert [a.kind for a in done] == [ActionKind.VOLUME, ActionKind.PLAYBACK]
    assert not c.queue and agent.calls == []  # the email goes on being written


def test_a_name_they_have_for_something_makes_the_words_theirs():
    from tezdive.decide.router import RuleRouter

    c, agent, _gate, _said = make()
    agent.conversation, agent.router, agent.overheard = True, RuleRouter("macos"), lambda text: None
    assert not c._for_us("Есть новое в телеге?")  # could be said to anybody
    agent.router.apps.learned.learn("телега", "Telegram")
    assert c._for_us("Есть новое в телеге?")


@pytest.mark.parametrize(("said", "decision"), [
    ("TezDive?", "start"), ("TezDive, она вчера звонила", "start"), ("TezDive, стоп", "stop"), ("Она вчера звонила", "ignore")])
async def test_called_by_name_it_answers(said, decision):
    agent = FakeAgent()
    agent.conversation, agent.overheard = True, lambda text: None
    assert await Conductor(agent, EventBus()).hear(said) == decision
