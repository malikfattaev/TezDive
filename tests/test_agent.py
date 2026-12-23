"""Integration: the orchestrator with real router, safety gate and latency log on the fake platform."""

import asyncio

from tezdive.agent import Agent, build_agent
from tezdive.core.events import AgentSaid, EventBus, SpeechFinal, StopRequested
from tezdive.core.types import Action, ActionKind
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.router import RuleRouter
from tezdive.metrics.log import LatencyLog
from tezdive.platforms.fake import FakePlatform
from tezdive.safety.gate import RuleSafetyGate


def make(responses, **kw):
    bus = EventBus()
    plat = FakePlatform()
    agent = Agent(
        plat,
        FakePlanner(responses, chunk_delay_ms=kw.pop("chunk_delay_ms", 0)),
        router=RuleRouter(platform_name="fake"),
        safety=RuleSafetyGate(bus, pause_s=kw.pop("pause_s", 0.05)),
        latency=LatencyLog(),
        bus=bus,
    )
    return agent, plat, bus


async def test_planner_task_runs_and_logs_latency():
    agent, plat, _ = make(['type "Groceries" into #e2\nclick #e3\ndone "Saved the note"', "done"])
    tid = await agent.start_task("title the note Groceries and save it")
    out = await agent.wait(tid, 5)
    assert out.state == "done" and out.message == "Saved the note"
    assert plat.elements["e2"].value == "Groceries"
    assert [a.kind for a in plat.performed] == [ActionKind.TYPE, ActionKind.CLICK]
    rep = agent.latency.report()
    assert "dispatch" in rep and rep["dispatch"]["n"] >= 2
    await agent.close()


async def test_router_handles_simple_command_without_planner_call():
    agent, plat, _ = make([])
    tid = await agent.start_task("scroll down")
    out = await agent.wait(tid, 5)
    assert out.state == "done"
    assert plat.performed and plat.performed[0].kind == ActionKind.SCROLL
    assert agent.planner.calls == []  # no model call
    await agent.close()


async def test_risky_click_pauses_then_proceeds():
    agent, plat, _bus = make(['click #e4\ndone "Deleted"'], pause_s=0.05)
    tid = await agent.start_task("delete this note")
    out = await agent.wait(tid, 5)
    assert out.state == "done"
    assert any(a.target and a.target.element == "e4" for a in plat.performed)
    await agent.close()


async def test_human_input_cancels_risky_click():
    agent, plat, _bus = make(['click #e4\ndone "Deleted"', 'done "Left it"'], pause_s=1.0)
    tid = await agent.start_task("delete this note")
    await asyncio.sleep(0.2)
    plat.push_user_input("mouse")
    out = await agent.wait(tid, 5)
    assert not any(a.target and a.target.element == "e4" for a in plat.performed)
    assert out.state in {"stopped", "done"}
    await agent.close()


async def test_ask_then_answer_resumes_same_conversation():
    agent, plat, bus = make(['ask "Which title?"', 'type "Ideas" into #e2\ndone "ok"'])
    said = bus.subscribe(AgentSaid)
    t1 = await agent.start_task("rename the note")
    out1 = await agent.wait(t1, 5)
    assert out1.state == "needs_input" and out1.message == "Which title?"
    assert (await asyncio.wait_for(said.get(), 1)).is_question
    await agent.steer("call it Ideas")
    t2 = list(agent._tasks)[-1]
    out2 = await agent.wait(t2, 5)
    assert out2.state == "done" and plat.elements["e2"].value == "Ideas"
    # the resumed planner call saw the earlier question
    last_call = agent.planner.calls[-1]
    assert any("Which title?" in m.text for m in last_call.messages)
    await agent.close()


async def test_the_sound_is_changed_beside_a_running_task():
    agent, plat, _ = make(['wait 300\ndone "x"'])
    tid = await agent.start_task("slow task")
    await asyncio.sleep(0.05)
    await agent.beside([Action(ActionKind.VOLUME, direction="down", amount=20)])
    assert [a.kind for a in plat.performed] == [ActionKind.VOLUME]  # at once, not after the task
    assert (await agent.wait(tid, 3)).state == "done"  # which is not disturbed by it
    await agent.close()


async def test_stop_requested_stops_running_task():
    agent, plat, bus = make(['wait 3000\nclick #e3\ndone "x"'])
    tid = await agent.start_task("slow task")
    await asyncio.sleep(0.1)
    bus.publish(StopRequested("esc esc"))
    out = await agent.wait(tid, 3)
    assert out.state == "stopped"
    assert not any(a.kind == ActionKind.CLICK for a in plat.performed)
    await agent.close()


async def test_spoken_instruction_starts_task_and_is_timed():
    agent, plat, bus = make(['click #e3\ndone "Saved"'])
    agent.speech = _NoopSpeech()
    await agent.start()
    bus.publish(SpeechFinal("save the note", speech_end_ms=0.0))
    for _ in range(100):
        await asyncio.sleep(0.02)
        if agent._tasks and next(iter(agent._tasks.values())).outcome.state == "done":
            break
    assert any(a.kind == ActionKind.CLICK for a in plat.performed)
    assert "speech_to_first_action" in agent.latency.report()
    await agent.close()


async def test_observe_and_build_agent_fake():
    agent = build_agent(platform="fake")
    text = await agent.observe()
    assert "#e3" in text and "Save" in text
    await agent.close()


class _NoopSpeech:
    async def run(self):
        await asyncio.Event().wait()


async def test_two_steps_arriving_together_share_the_session_instead_of_colliding():
    # Real session: "open camera" and "click a picture of me" arrived in the same millisecond;
    # the second started another task on the session's one runner and crashed it.
    agent, plat, _ = make(
        ['type "one" into #e2\n', 'type " two" into #e2\ndone "both"\n', "done\n", 'done "again"\n'], chunk_delay_ms=20)
    agent.conversation = True
    await agent.steer("write one in the title")
    await agent.steer("after that, also write two")  # no runner yet for the first: must not start a second task
    tasks = list(agent._tasks)
    assert len(tasks) == 1
    out = await agent.wait(tasks[0], 5)
    assert out.state == "done"
    assert "two" in plat.elements["e2"].value  # the scripted reply to the added instruction ran
    # the next request continues the same conversation
    tid = await agent.start_task("and what did you write?")
    assert (await agent.wait(tid, 5)).message == "again"
    assert agent._tasks[tid].runner is None and agent._session is not None
    seen = "\n".join(m.text for m in agent.planner.calls[-1].messages)
    assert "write one in the title" in seen and "after that, also write two" in seen
    await agent.close()


async def ask_first(answer, *replies):
    """A risky click with the default way of confirming, answered through steer()."""
    agent, plat, _bus = make(['click #e4\ndone "Deleted"', *replies])
    agent.safety = RuleSafetyGate(agent.bus, mode="approve", approve_timeout_s=5.0)
    tid = await agent.start_task("delete this note")
    out = await agent.wait(tid, 5)
    assert out.state == "needs_input" and "Delete note" in out.message
    assert agent.status(tid).state == "needs_input" and not plat.performed
    plat.push_user_input("key")  # typing the answer is not taking over
    await asyncio.sleep(0.32)  # (nobody answers sooner)
    await agent.steer(answer)
    out = await agent.wait(tid, 5)
    await agent.close()
    return out, [a for a in plat.performed if a.kind == ActionKind.CLICK]


async def test_a_risky_click_waits_for_a_yes_and_runs_after_it():
    out, clicks = await ask_first("yes, delete it")
    assert out.state == "done" and len(clicks) == 1


async def test_a_risky_click_does_not_run_after_anything_else():
    for answer in ("no", "ok but not this one", "which note is it?", "ok stop", "Okay, cancel it", "Yes, cancel",
                   "sure, never delete that", "okay, which one is it?"):
        out, clicks = await ask_first(answer, 'done "Left it"')
        assert out.state == "done" and clicks == []


def test_asking_first_is_the_default_everywhere(monkeypatch):
    monkeypatch.delenv("TEZDIVE_CONFIRM_MODE", raising=False)
    assert build_agent(platform="fake").safety.mode == "approve"
