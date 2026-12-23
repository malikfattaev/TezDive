import asyncio
import itertools

import pytest
from decide_fakes import (
    FakeLatency,
    FakePointer,
    FakeSafety,
    ScriptedPlatform,
    fast_settler,
    remove_on_click,
)

from tezdive.core.events import (
    ActionFinished,
    ActionStarted,
    AgentSaid,
    EventBus,
    StopRequested,
    TaskStatus,
    UserInterrupted,
)
from tezdive.core.interfaces import LAYERS
from tezdive.core.types import (
    Action,
    ActionKind,
    AXSnapshot,
    Point,
    Risk,
    UIElement,
    WindowInfo,
    now_ms,
)
from tezdive.decide.planners import FakePlanner
from tezdive.decide.prompt import ScreenshotPolicy
from tezdive.decide.router import RuleRouter
from tezdive.decide.runner import TaskRunner, is_stop_phrase
from tezdive.platforms.fake import FakePlatform
from tezdive.safety.card import yes_is_for


def make(planner, platform=None, **kw):
    platform = platform or ScriptedPlatform()
    kw.setdefault("settler", fast_settler())
    kw.setdefault("screenshot_policy", ScreenshotPolicy(min_elements=0))
    return TaskRunner(platform, planner, **kw), platform


def user_texts(planner, call):
    return [m.text for m in planner.calls[call].messages if m.role == "user"]


def drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


# ---------------------------------------------------------------- streaming


async def test_first_action_runs_before_planner_finishes():
    bus = EventBus()
    started = bus.subscribe(ActionStarted)
    planner = FakePlanner(
        [["click #e2\n", (60, 'type "milk"\n'), (60, "key enter\n"), (60, 'done "added"\n')]]
    )
    runner, platform = make(planner, bus=bus)
    out = await runner.run("add milk", "t1")
    assert out.state == "done" and out.message == "added" and out.steps == 3
    call = planner.calls[0]
    events = drain(started)
    first = events[0]
    assert first.action.kind == ActionKind.CLICK
    # the click ran ~120+ ms before the planner finished streaming
    assert first.at_ms < call.finished_ms - 100
    assert platform.performed_ms[0] < call.finished_ms - 100
    # each action started right after its own line completed
    assert [e.action.kind for e in events] == [ActionKind.CLICK, ActionKind.TYPE, ActionKind.KEY,
                                               ActionKind.DONE]
    assert platform.elements["e2"].value == "milk"


async def test_line_split_across_chunks_runs_once_complete():
    planner = FakePlanner([["cli", "ck #", "e3", "\n", 'done "ok"']])
    runner, platform = make(planner)
    out = await runner.run("save", "t")
    assert out.state == "done" and [a.target.element for a in platform.performed] == ["e3"]


async def test_lenient_lines_fences_bullets_comments():
    planner = FakePlanner(['```\n- click #e3\n2. key enter\n// thinking aloud\n```\ndone "ok"\n'])
    runner, platform = make(planner)
    out = await runner.run("x", "t")
    assert out.state == "done" and len(platform.performed) == 2


# ---------------------------------------------------------------- feedback


async def test_parse_errors_are_fed_back():
    # A line that starts with a command word but is malformed is a real error.
    planner = FakePlanner(["click the save button\nclick #e3\n", 'done "saved"\n'])
    runner, platform = make(planner)
    out = await runner.run("save it", "t")
    assert out.state == "done" and len(platform.performed) == 1
    second = user_texts(planner, 1)[-1]
    assert "PARSE ERROR: click the save button" in second
    assert "ok: click #e3" in second


async def test_prose_and_tool_tags_are_ignored_not_errors():
    # Seen with a real model on a Mac: a sentence of thinking, then <invoke>-wrapped commands.
    planner = FakePlanner(
        ["I will now click save.\n<invoke>click #e3</invoke>\n<invoke>\n</invoke>\n", 'done "saved"\n']
    )
    runner, platform = make(planner)
    out = await runner.run("save it", "t")
    assert out.state == "done" and len(platform.performed) == 1
    second = user_texts(planner, 1)[-1]
    assert "PARSE ERROR" not in second and "ok: click #e3" in second
    # the thinking line is kept out of the history, so the model does not imitate it
    assert all("I will now" not in m.text for m in runner.messages if m.role == "assistant")


async def test_screenshot_only_turns_get_a_nudge_not_an_error():
    planner = FakePlanner(["// screenshot\n", "// screenshot\n", 'done "ok"\n'])
    runner, _platform = make(planner)
    out = await runner.run("check it", "t")
    assert out.state == "done"
    assert "You wrote no command" not in user_texts(planner, 1)[-1]
    assert "You already have a screenshot" in user_texts(planner, 2)[-1]


async def test_failed_action_stops_stream_and_reports():
    planner = FakePlanner(["click #e3\nkey enter\n", 'done "ok"'], chunk_size=100)
    runner, platform = make(planner, platform=ScriptedPlatform(fail_on={"e3"}))
    out = await runner.run("x", "t")
    assert out.state == "done"
    assert [a.kind for a in platform.performed] == [ActionKind.CLICK]  # key enter dropped
    second = user_texts(planner, 1)[-1]
    assert "FAILED: click #e3 -> element did not respond" in second
    assert "were not run" in second
    assert planner.calls[1].messages[-1].images  # screenshot after a failure


async def test_second_turn_gets_diff_not_full_tree():
    planner = FakePlanner(['type "hi" into #e2\n', 'done "ok"'])
    runner, _ = make(planner)
    await runner.run("x", "t")
    first, second = user_texts(planner, 0)[-1], user_texts(planner, 1)[-1]
    assert first.startswith("Task: x") and '#e3 button "Save"' in first
    assert "Changes." in second and 'value="hi"' in second and '"Save"' not in second


async def test_stale_element_is_dropped_and_replanned():
    # clicking Save (e3) removes "Delete note" (e4); the planner already queued click #e4
    platform = ScriptedPlatform(on_perform=remove_on_click("e3", "e4"))
    planner = FakePlanner(["click #e3\nclick #e4\n", 'done "ok"'], chunk_size=100)
    runner, _ = make(planner, platform=platform)
    out = await runner.run("x", "t")
    assert out.state == "done"
    assert [a.target.element for a in platform.performed] == ["e3"]
    second = user_texts(planner, 1)[-1]
    assert "NOT RUN: click #e4 -> #e4 is not on the screen now" in second
    assert "- #e4" in second  # the diff shows it is gone


# ---------------------------------------------------------------- done / ask / limits


async def test_ask_then_resume():
    planner = FakePlanner(['ask "Which note?"\nclick #e3\n', 'click #e3\ndone "saved"'])
    runner, platform = make(planner)
    out = await runner.run("save the note", "t")
    assert out.state == "needs_input" and out.message == "Which note?" and platform.performed == []
    out = await runner.run("the first one", "t", resume=True)
    assert out.state == "done" and len(platform.performed) == 1
    last = user_texts(planner, 1)[-1]
    assert "User (new instruction, takes priority): the first one" in last
    assert len(planner.calls[1].messages) == 4  # system, user, assistant, user


async def test_say_and_wait_are_handled_by_the_runner():
    bus = EventBus()
    q = bus.subscribe(ActionFinished)
    planner = FakePlanner(['say "Looking"\nwait 60000\ndone "ok"'])
    runner, platform = make(planner, bus=bus, wait_cap_ms=20)
    t0 = now_ms()
    out = await runner.run("x", "t")
    assert out.state == "done" and platform.performed == [] and now_ms() - t0 < 1000
    kinds = [e.action.kind for e in drain(q)]
    assert kinds == [ActionKind.SAY, ActionKind.WAIT, ActionKind.DONE]


async def test_step_and_turn_limits():
    runner, _ = make(FakePlanner(["scroll down\n"] * 10), max_steps=3)
    out = await runner.run("x", "t")
    assert out.state == "failed" and "step limit" in out.message and out.steps == 3
    runner, _ = make(FakePlanner(["scroll down\n"] * 10), max_turns=2)
    out = await runner.run("x", "t")
    assert out.state == "failed" and "turn limit" in out.message


async def test_planner_that_writes_nothing_fails_after_three_turns():
    runner, _ = make(FakePlanner(["// hmm\n"] * 5))
    out = await runner.run("x", "t")
    assert out.state == "failed" and "no runnable commands" in out.message


async def test_planner_error_is_retried_then_reported():
    planner = FakePlanner(['done "ok"'], error=ConnectionError("reset"))
    runner, _ = make(planner)
    out = await runner.run("x", "t")
    assert out.state == "done" and len(planner.calls) == 2  # one silent retry


# ---------------------------------------------------------------- stop / steer / takeover


async def test_stop_cancels_stream_and_pending_actions():
    planner = FakePlanner([["click #e3\n"] + [(30, "scroll down\n")] * 50])
    runner, platform = make(planner)
    task = asyncio.create_task(runner.run("x", "t"))
    await asyncio.sleep(0.1)
    t0 = now_ms()
    await runner.stop()
    out = await task
    assert now_ms() - t0 < 50
    assert out.state == "stopped" and out.message == "stopped by user"
    assert planner.calls[0].cancelled
    n = len(platform.performed)
    await asyncio.sleep(0.1)
    assert len(platform.performed) == n < 10


async def test_stop_during_confirmation():
    safety = FakeSafety({"#e4": Risk.CONFIRM}, confirm_delay_ms=5000)
    runner, platform = make(FakePlanner(["click #e4\n"]), safety=safety)
    task = asyncio.create_task(runner.run("delete it", "t"))
    await asyncio.sleep(0.05)
    assert safety.confirmed  # waiting for the human
    await runner.stop()
    out = await task
    assert out.state == "stopped" and platform.performed == []


async def test_steer_cancels_stream_and_adds_instruction():
    planner = FakePlanner([["click #e2\n"] + [(30, "scroll down\n")] * 50, 'done "used red"'])
    runner, platform = make(planner)
    task = asyncio.create_task(runner.run("pick a color", "t"))
    await asyncio.sleep(0.08)
    assert await runner.steer("actually use the red one")
    out = await task
    assert out.state == "done" and out.message == "used red"
    assert planner.calls[0].cancelled
    second = user_texts(planner, 1)[-1]
    assert "User (new instruction, takes priority): actually use the red one" in second
    assert len(platform.performed) < 10


async def test_steer_stop_words_equal_stop():
    for phrase in ["stop", "Cancel!", "never mind", "Nevermind."]:
        assert is_stop_phrase(phrase)
    assert not is_stop_phrase("stop the music")
    planner = FakePlanner([[(30, "scroll down\n")] * 50])
    runner, _ = make(planner)
    task = asyncio.create_task(runner.run("x", "t"))
    await asyncio.sleep(0.05)
    assert await runner.steer("never mind")
    out = await task
    assert out.state == "stopped"
    assert not await runner.steer("anything")  # nothing running


async def test_user_takeover_from_bus_stops_task():
    bus = EventBus()
    status = bus.subscribe(TaskStatus)
    planner = FakePlanner([[(30, "scroll down\n")] * 50])
    runner, _ = make(planner, bus=bus)
    task = asyncio.create_task(runner.run("x", "t"))
    await asyncio.sleep(0.05)
    bus.publish(UserInterrupted(kind="voice"))  # speech steers, it does not stop
    await asyncio.sleep(0.03)
    assert not task.done()
    bus.publish(UserInterrupted(kind="mouse"))
    out = await task
    assert out.state == "stopped" and out.message.startswith("user took over")
    assert [s.state for s in drain(status)][-1] == "stopped"


async def test_stop_requested_event_and_stale_events_ignored():
    bus = EventBus()
    planner = FakePlanner([[(20, "scroll down\n")] * 5 + ['done "ok"'], [(30, "scroll down\n")] * 50])
    runner, _ = make(planner, bus=bus)
    bus.publish(StopRequested(reason="old"))  # queued before the task started: ignored
    await asyncio.sleep(0.002)
    out = await runner.run("x", "t")
    assert out.state == "done"
    task = asyncio.create_task(runner.run("y", "t2"))
    await asyncio.sleep(0.03)
    bus.publish(StopRequested(reason="hotkey"))
    out = await task
    assert out.state == "stopped" and "hotkey" in out.message


# ---------------------------------------------------------------- safety + pointer


async def test_blocked_action_is_skipped_and_reported():
    safety = FakeSafety({"#e4": Risk.BLOCKED})
    planner = FakePlanner(["click #e4\nclick #e3\n", 'done "ok"'], chunk_size=100)
    runner, platform = make(planner, safety=safety)
    out = await runner.run("x", "t")
    assert out.state == "done" and platform.performed == []
    assert "BLOCKED: click #e4 -> rule #e4" in user_texts(planner, 1)[-1]


async def test_confirm_allowed_and_declined():
    bus = EventBus()
    status = bus.subscribe(TaskStatus)
    safety = FakeSafety({"#e4": Risk.CONFIRM}, allow=True)
    runner, platform = make(FakePlanner(['click #e4\ndone "deleted"']), safety=safety, bus=bus)
    out = await runner.run("delete", "t")
    assert out.state == "done" and len(platform.performed) == 1 and len(safety.confirmed) == 1
    assert "waiting_confirmation" in [s.state for s in drain(status)]

    safety = FakeSafety({"#e4": Risk.CONFIRM}, allow=False)
    planner = FakePlanner(['click #e4\n', 'done "not deleted"'])
    runner, platform = make(planner, safety=safety)
    out = await runner.run("delete", "t")
    assert platform.performed == [] and "DECLINED" in user_texts(planner, 1)[-1]


async def test_described_target_goes_through_pointer_and_safety_sees_hit():
    pointer = FakePointer(Point(480, 55))  # inside Save (e3)
    safety = FakeSafety({"e3": Risk.CONFIRM})
    runner, platform = make(FakePlanner(['click "the save button"\ndone "ok"']),
                            pointer=pointer, safety=safety)
    out = await runner.run("x", "t")
    assert out.state == "done"
    assert pointer.calls[0][0] == "the save button"
    assert platform.performed[0].target.point == Point(480, 55)
    assert len(safety.confirmed) == 1  # judged by the element the pointer landed on


async def test_described_target_without_pointer_or_not_found():
    planner = FakePlanner(['click "the save button"\n', 'done "ok"'])
    runner, platform = make(planner)
    await runner.run("x", "t")
    assert platform.performed == [] and "no pointer model" in user_texts(planner, 1)[-1]

    planner = FakePlanner(['click "a unicorn"\n', 'done "ok"'])
    runner, platform = make(planner, pointer=FakePointer(status="impossible"))
    await runner.run("x", "t")
    assert platform.performed == [] and "could not find 'a unicorn'" in user_texts(planner, 1)[-1]


# ---------------------------------------------------------------- screenshots, latency, router


async def test_screenshot_request_and_policy():
    planner = FakePlanner(["// screenshot\n", 'done "ok"'])
    runner, _ = make(planner, screenshot_policy=ScreenshotPolicy(min_elements=0, first_look=False))
    await runner.run("x", "t")
    assert planner.calls[0].messages[-1].images == []
    assert planner.calls[1].messages[-1].images == [b"\x89PNG-fake"]
    # a new request comes with a look at the screen; later turns only when something calls for it
    planner = FakePlanner(["click #e3\n", "scroll down\n", 'done "ok"'])
    runner, _ = make(planner, screenshot_policy=ScreenshotPolicy(min_elements=0))
    await runner.run("x", "t")
    # a scroll is made to see something, so its picture comes unasked, and so does "nothing moved"
    assert [bool(c.messages[-1].images) for c in planner.calls] == [True, False, True]
    assert "no element moved" in planner.calls[2].messages[-1].text
    # canvas-like app: few elements -> frame on the first turn
    planner = FakePlanner(['done "ok"'])
    runner, _ = make(planner, screenshot_policy=ScreenshotPolicy(min_elements=10, first_look=False))
    await runner.run("x", "t")
    assert planner.calls[0].messages[-1].images


async def test_old_screenshots_are_dropped_from_history():
    planner = FakePlanner(["scroll down\n", "scroll down\n", 'done "ok"'])
    runner, _ = make(planner, screenshot_policy=ScreenshotPolicy(always=True))
    await runner.run("x", "t")
    msgs = planner.calls[2].messages
    assert [bool(m.images) for m in msgs if m.role == "user"] == [False, False, True]


async def test_history_is_trimmed_and_task_restated():
    planner = FakePlanner(["scroll down\n"] * 5 + ['done "ok"'])
    runner, _ = make(planner, max_history_turns=3)
    await runner.run("find the thing", "t")
    sent = [c.messages for c in planner.calls]
    assert max(sum(m.role == "user" for m in ms) for ms in sent) <= 3
    trimmed = [i for i in range(1, len(sent)) if sent[i][1].text != sent[i - 1][1].text]
    assert trimmed  # the oldest turns went
    for i in trimmed:  # the turn that lost its history gets the task and the whole screen
        assert sent[i][-1].text.startswith("Task: find the thing") and "Changes." not in sent[i][-1].text


async def test_a_long_task_does_not_change_the_start_of_the_prompt_every_turn():
    planner = FakePlanner(["scroll down\n"] * 30 + ['done "ok"'])
    runner, _ = make(planner, max_history_turns=12)
    await runner.run("find the thing", "t")
    firsts = [c.messages[1].text for c in planner.calls]
    changes = sum(a != b for a, b in itertools.pairwise(firsts))
    assert changes <= 4  # it was one per turn after the limit, which defeats the prompt cache


async def test_words_said_just_before_a_question_are_not_lost():
    planner = FakePlanner(['ask "What next?"\n', 'done "Opened it."\n'])
    runner, _ = make(planner)
    real = planner.stream

    def stream(messages, **kw):
        if len(planner.calls) == 0:
            runner._later_notes.append("open the channel")
        return real(messages, **kw)

    planner.stream = stream
    out = await runner.run("help me", "t")
    assert out.state == "done"
    last = user_texts(planner, 1)[-1]
    assert "open the channel" in last and "1. help me\n2. open the channel" in last


async def test_what_one_request_drew_comes_down_when_the_next_one_works_in_an_app():
    from tezdive.core.events import Drawing

    bus = EventBus()
    shown = bus.subscribe(Drawing)
    planner = FakePlanner([
        'canvas game\n<b>0 - 0</b>\nend canvas\ncanvas clock keep\n<b>9:59</b>\nend canvas\ndone "Ready."\n',
        'click #e3\ndone "Saved."\n'])
    runner, _ = make(planner, bus=bus, conversation=True, canvas_wait_s=0.01)
    await runner.run("start a game and a timer", "t1")
    assert runner.follower.items.describe() == "canvas game, canvas clock (keep)"
    await runner.run("now save the note", "t2", resume=True)
    ops = []
    while not shown.empty():
        ev = shown.get_nowait()
        ops.append((ev.op, ev.id))
    assert ops == [("canvas", "game"), ("canvas", "clock"), ("canvas_clear", "game")]
    assert "On your overlay now: canvas game, canvas clock (keep)" in user_texts(planner, 1)[-1]


async def test_latency_spans_cover_all_layers():
    lat = FakeLatency()
    planner = FakePlanner([[(20, "click #e3\n"), (20, "scroll down\n"), 'done "ok"']])
    runner, _ = make(planner, latency=lat)
    await runner.run("x", "t")
    assert lat.layers_for("a1") == set(LAYERS)
    assert {"inference", "dispatch", "app_response", "feedback"} <= lat.layers_for("a2")
    transport = next(e - s for a, layer, s, e in lat.spans if a == "a1" and layer == "transport")
    assert transport >= 15  # the first chunk was delayed 20 ms
    assert runner.timings["a1"]["transport"] >= 15


async def test_router_fast_path_skips_the_planner():
    lat = FakeLatency()
    planner = FakePlanner([])
    runner, platform = make(planner, router=RuleRouter("fake"), latency=lat)
    out = await runner.run("select all then copy", "t")
    assert out.state == "done" and planner.calls == []
    assert [a.text for a in platform.performed] == ["ctrl+a", "ctrl+c"]
    assert any(name == "router" for name, _, _ in lat.marks)
    # not routable -> planner
    planner = FakePlanner(['done "planned"'])
    runner, _ = make(planner, router=RuleRouter("fake"))
    out = await runner.run("archive old notes", "t")
    assert out.message == "planned" and len(planner.calls) == 1


async def test_router_failure_falls_back_to_planner_with_feedback():
    planner = FakePlanner(['done "handled"'])
    runner, _ = make(planner, platform=ScriptedPlatform(fail_on={"e3"}), router=RuleRouter("fake"))
    out = await runner.run("click save", "t")
    assert out.message == "handled"
    assert "FAILED: click #e3" in user_texts(planner, 0)[-1]


async def test_system_prompt_follows_platform_name():
    planner = FakePlanner(['done "ok"'])
    runner, _ = make(planner, platform=FakePlatform())
    await runner.run("x", "t")
    assert "Platform: fake. Shortcuts use ctrl" in planner.calls[0].messages[0].text


async def test_describe_screen():
    runner, _ = make(FakePlanner([]))
    text = await runner.describe_screen()
    assert text.splitlines()[0] == 'App: Notes | Window: "Untitled"'


async def test_runner_per_task_does_not_leak_bus_queues():
    bus = EventBus()
    for i in range(3):
        runner, _ = make(FakePlanner(['done "ok"']), bus=bus)
        await runner.run("x", f"t{i}")
    assert all(len(qs) == 0 for qs in bus._subs.values())


async def test_stop_returns_after_the_task_ended():
    runner, _ = make(FakePlanner([[(30, "scroll down\n")] * 50]))
    task = asyncio.create_task(runner.run("x", "t"))
    await asyncio.sleep(0.05)
    await runner.stop("enough")
    assert not runner.running
    out = await task
    assert out.state == "stopped" and out.message == "enough"
    await runner.stop()  # idempotent when idle


async def test_wait_returns_once_the_screen_has_changed_and_settled():
    # Real planners write "wait 2000" after opening a page; the page is usually there sooner.
    import asyncio

    from tezdive.core.types import now_ms

    planner = FakePlanner(["wait 3000\n", 'done "ok"\n'])
    runner, platform = make(planner)

    async def change_soon():
        await asyncio.sleep(0.25)
        platform.elements["e99"] = type(next(iter(platform.elements.values())))("e99", "button", "New")

    t0 = now_ms()
    changer = asyncio.create_task(change_soon())
    out = await runner.run("wait for it", "t")
    await changer
    assert out.state == "done"
    assert now_ms() - t0 < 2000  # far less than the 3 s that was asked for


async def test_a_resumed_run_continues_the_conversation_and_remembers_routed_commands():
    # Live mode keeps one runner for the session: a follow-up must see what came before.
    planner = FakePlanner(['done "It was cmd+a, to select everything."\n'])
    runner, _platform = make(planner, router=RuleRouter("macos"), conversation=True)
    first = await runner.run("select all", "t1")
    assert first.state == "done" and planner.calls == []  # routed: no model call
    again = await runner.run("copy", "t2", resume=True)
    assert again.state == "done" and planner.calls == []  # still routed in the same conversation
    answer = await runner.run("what did you just do?", "t3", resume=True)
    assert answer.state == "done" and "cmd+a" in answer.message
    seen = "\n".join(m.text for m in planner.calls[0].messages)
    assert "User: select all" in seen and "key cmd+a" in seen and "User: copy" in seen
    assert "what did you just do?" in seen
    assert "one ongoing session" in planner.calls[0].messages[0].text


async def test_an_answer_to_the_agents_question_is_not_routed():
    planner = FakePlanner(['ask "Which one should I copy?"\n', 'done "Copied the first."\n'])
    runner, _platform = make(planner, router=RuleRouter("macos"), conversation=True)
    q = await runner.run("copy the right paragraph into the note", "t1")
    assert q.state == "needs_input"
    out = await runner.run("copy", "t2", resume=True)  # a reply, even though it looks like a command
    assert out.state == "done" and len(planner.calls) == 2


async def test_find_returns_matching_text_to_the_planner_and_ends_the_turn():
    class Page(ScriptedPlatform):
        async def find_text(self, query, limit=8):
            return ["Population (2023) | then: 14,094,034"] if "pop" in query.lower() else []

    planner = FakePlanner(['find "Population"\nclick #e3\n', 'find "zebra"\n', 'done "14,094,034"\n'])
    runner, platform = make(planner, platform=Page())
    out = await runner.run("what is the population?", "t")
    assert out.state == "done" and out.message == "14,094,034"
    assert platform.performed == []  # the click after find was not run: the answer comes first
    second, third = user_texts(planner, 1)[-1], user_texts(planner, 2)[-1]
    assert 'find "Population":' in second and "14,094,034" in second
    assert "not run" not in second
    assert "nothing in this window contains that" in third


async def test_a_new_request_adds_to_the_conversation_and_changes_nothing_before_it():
    """What is unchanged from its start is read from the provider's cache at a 25th of the price.
    23 Dec: old listings were taken out at every request, and 36 phrases cost $1.27."""
    planner = FakePlanner(['click #e3\ndone "saved"\n', 'click #e2\n', 'done "It was the Save button."\n'])
    runner, _platform = make(planner, conversation=True, screenshot_policy=ScreenshotPolicy(min_elements=0))
    await runner.run("save the note", "t1")
    await runner.run("what did you click?", "t2", resume=True)
    sent = [[(m.role, m.text) for m in c.messages] for c in planner.calls]
    for before, after in itertools.pairwise(sent):
        assert after[:len(before)] == before
    assert "#e3 button" in sent[0][-1][1] and "Changes." in sent[1][-1][1]  # the window once, then what changed


@pytest.mark.parametrize("why", ["long", "cold"])
async def test_old_screen_listings_go_when_the_conversation_is_long_or_no_longer_cached(why):
    planner = FakePlanner(['click #e3\ndone "saved"\n', 'done "It was the Save button."\n'])
    runner, _platform = make(planner, conversation=True, **({"max_history_tokens": 50} if why == "long" else {}))
    await runner.run("save the note", "t1")
    if why == "cold":
        runner._asked_model_ms -= 300_000
    await runner.run("what did you click?", "t2", resume=True)
    sent = planner.calls[-1].messages
    users = [m.text for m in sent if m.role == "user"]
    assert "Screen: (old listing removed)" in users[0] and "#e3 button" not in users[0]
    assert "Task: save the note" in users[0]  # what was asked stays
    assert "#e3 button" in users[-1] and "what did you click?" in users[-1]  # a fresh full listing
    assert any(m.role == "assistant" and "click #e3" in m.text for m in sent)  # what was done stays


async def test_an_addition_waits_for_the_current_answer_instead_of_interrupting_it():
    # Real session: each clause of a spoken request cancelled the planner's answer in progress.
    planner = FakePlanner(
        [[(0, "click #e3\n"), (80, "key enter\n"), (0, 'done "saved"\n')], 'click #e4\ndone "saved and deleted"\n'])
    runner, platform = make(planner)
    task = asyncio.create_task(runner.run("save the note", "t"))
    await asyncio.sleep(0.03)
    assert await runner.add("After that, also: delete it")
    out = await task
    assert out.state == "done" and out.message == "saved and deleted"
    assert [a.raw for a in platform.performed] == ["click #e3", "key enter", "click #e4"]  # nothing cut short
    assert not planner.calls[0].cancelled
    assert "After that, also: delete it" in user_texts(planner, 1)[-1]



async def test_show_outlines_a_control_and_waits_for_the_user_to_act():
    # Teaching: the planner must not click; it points, and the user does the step.
    planner = FakePlanner(['show #e3 "Click Save to keep your note"\nclick #e4\n', 'done "You saved it yourself."\n'])
    runner, platform = make(planner, show_wait_s=2.0)
    bus = EventBus()
    runner.bus = bus
    started = bus.subscribe(ActionStarted)

    async def user_clicks_save():
        await asyncio.sleep(0.3)
        bus.publish(UserInterrupted("mouse"))  # the user's own click must not stop a teaching task
        platform.elements["e2"].value = "saved by the user"

    helper = asyncio.create_task(user_clicks_save())
    out = await runner.run("show me how to save this note", "t")
    await helper
    assert out.state == "done" and out.message == "You saved it yourself."
    assert platform.performed == []  # TezDive itself touched nothing, and the click after show was dropped
    ev = started.get_nowait()
    assert ev.action.kind == ActionKind.SHOW and ev.label == "Save" and ev.bounds is not None
    assert "the user clicked" in user_texts(planner, 1)[-1]


async def test_show_reports_when_the_user_does_nothing():
    planner = FakePlanner(['show #e3 "Click Save"\n', 'done "ok"\n'])
    runner, _platform = make(planner, show_wait_s=0.4)
    await runner.run("show me how to save", "t")
    assert "the user did nothing" in user_texts(planner, 1)[-1]


async def test_a_key_press_counts_as_the_user_acting_even_if_the_screen_does_not_change():
    planner = FakePlanner(['show #e2 "Press Cmd+A to select the text"\n', 'done "ok"\n'])
    runner, _platform = make(planner, show_wait_s=3.0)
    bus = EventBus()
    runner.bus = bus

    async def press():
        await asyncio.sleep(0.3)
        bus.publish(UserInterrupted("mouse", detail="move"))  # reaching for the keyboard: not yet
        bus.publish(UserInterrupted("key"))

    helper = asyncio.create_task(press())
    t0 = now_ms()
    await runner.run("show me how to select everything", "t")
    await helper
    assert "the user pressed a key" in user_texts(planner, 1)[-1]
    assert now_ms() - t0 < 2500  # did not wait out the full 3 s


async def test_faces_become_targets_and_a_label_drawn_on_one_follows_it():
    from tezdive.core.events import Drawing
    from tezdive.core.types import Rect

    class Camera(ScriptedPlatform):
        async def find_faces(self):
            return [Rect(100, 200, 80, 80), Rect(900, 210, 70, 70)]

    second = ('draw label #face1 "Sam"\ndraw label #face2 "Ana" blue\n'
              'draw circle #e3 "Save" red\ndone "Tagged both."\n')
    planner = FakePlanner(["faces\n", second, 'draw clear\ndone "Cleared."\n'])
    bus = EventBus()
    runner, platform = make(planner, platform=Camera(), conversation=True, bus=bus)
    drawings = bus.subscribe(Drawing)
    out = await runner.run("tag me as Sam and my friend as Ana", "t1")
    assert out.state == "done" and platform.performed == []  # drawing touches nothing on the Mac
    told = user_texts(planner, 1)[-1]
    assert "faces: 2 found" in told and "#face1" in told and "cannot tell who" in told
    got = [drawings.get_nowait() for _ in range(3)]
    assert [(d.op, d.shape, d.text, d.colour) for d in got] == [
        ("add", "label", "Sam", ""), ("add", "label", "Ana", "blue"), ("add", "circle", "Save", "red")]
    assert got[0].bounds.x < 100 < got[0].bounds.x + got[0].bounds.w and got[1].bounds.x > 800
    assert set(runner.follower.attached.values()) == {"face1", "face2"}  # the two labels follow faces
    await runner.run("clear that", "t2", resume=True)
    assert not runner.follower.attached
    cleared = [d for d in iter(lambda: drawings.get_nowait() if not drawings.empty() else None, None)
               if d.op == "clear"]
    assert cleared


async def test_drawing_on_a_face_before_looking_for_faces_is_explained():
    planner = FakePlanner(['draw label #face1 "Sam"\n', 'done "ok"\n'])
    runner, _platform = make(planner)
    await runner.run("tag me", "t")
    assert "NOT DRAWN" in user_texts(planner, 1)[-1] and "faces" in user_texts(planner, 1)[-1]


async def test_a_canvas_script_error_comes_back_to_the_planner_to_fix():
    from tezdive.core.events import Drawing, OverlayReport

    planner = FakePlanner([
        'canvas timer\n<div id="t">3</div>\n<script>boom()</script>\nend canvas\ndone "Timer is up."\n',
        'canvas timer\n<div id="t">3</div>\nend canvas\ndone "Timer is up."\n',
    ])
    bus = EventBus()
    runner, platform = make(planner, bus=bus)
    shown = bus.subscribe(Drawing)

    async def overlay():  # stands in for the overlay helper: the first script fails, the second runs
        first = await shown.get()
        bus.publish(OverlayReport("error", first.id, "Can't find variable: boom"))
        second = await shown.get()
        bus.publish(OverlayReport("ok", second.id))
        return first, second

    helper = asyncio.create_task(overlay())
    out = await runner.run("start a timer", "t")
    first, second = await helper
    assert out.state == "done" and platform.performed == []
    assert (first.op, first.id) == ("canvas", "timer") and "boom()" in first.text and "boom" not in second.text
    assert "CANVAS ERROR" in user_texts(planner, 1)[-1] and "boom" in user_texts(planner, 1)[-1]


async def test_speaking_ends_a_teaching_wait_at_once():
    planner = FakePlanner(['show #e3 "Click Save"\n', 'done "No problem."\n'])
    runner, _platform = make(planner, show_wait_s=30)
    task = asyncio.create_task(runner.run("show me how to save", "t"))
    for _ in range(100):
        await asyncio.sleep(0.02)
        if runner.on_overlay:
            break
    await asyncio.sleep(0.1)
    t0 = asyncio.get_running_loop().time()
    await runner.add("actually, what does this button do?")
    out = await asyncio.wait_for(task, 5)
    assert out.state == "done" and asyncio.get_running_loop().time() - t0 < 3  # not the 30 s wait
    assert "what does this button do" in user_texts(planner, 1)[-1]


async def test_words_not_meant_for_tezdive_end_without_a_sound(tmp_path):
    from tezdive.brain import Memory

    memory = Memory(tmp_path / "m.json")
    planner = FakePlanner(["ignore\n", 'remember "Always use Chrome"\ndone "Got it."\n', 'done "Hi."\n'])
    runner, platform = make(planner, conversation=True, memory=memory)
    out = await runner.run("no mummy, I will eat later", "t1")
    assert (out.state, out.message) == ("done", "") and platform.performed == []
    await runner.run("I always want Chrome", "t2", resume=True)
    assert [i.text for i in memory.items] == ["Always use Chrome"]
    await runner.run("hello", "t3", resume=True)
    assert "What you remember that may help:\n- Always use Chrome" in user_texts(planner, 2)[-1]
    assert "What you remember" not in user_texts(planner, 0)[-1]


async def test_ignore_in_the_middle_of_work_does_not_end_it():
    planner = FakePlanner(["click #e3\n", "ignore\nscroll down\n", 'done "ok"\n'])
    runner, _ = make(planner, conversation=True)
    out = await runner.run("save it", "t")
    assert out.message == "ok" and len(planner.calls) == 3


async def test_the_planner_is_told_which_windows_are_open():
    from tezdive.core.types import WindowInfo

    class Two(FakePlatform):
        async def read_tree(self, max_elements=400):
            snap = await super().read_tree(max_elements)
            snap.windows = [WindowInfo("w1", "Notes", "Untitled"), WindowInfo("w2", "Google Chrome", "Google Maps")]
            return snap

    planner = FakePlanner(['done "ok"'])
    await TaskRunner(Two(), planner).run("go to the map", "t1")
    assert '#w2 Google Chrome "Google Maps"' in planner.calls[0].messages[-1].text


def a_draft(to: str = "ann@example.com", about: str = "Lunch") -> dict[str, UIElement]:
    return {el.id: el for el in (
        UIElement("e1", "textfield", "To", to), UIElement("e2", "textfield", "Subject", about),
        UIElement("e3", "textarea", "Body", "See you at one", focused=True), UIElement("e4", "button", "Send"))}


def unreadable(platform):
    async def broken(max_elements=400):
        raise RuntimeError("no window")
    platform.read_tree = broken


@pytest.mark.parametrize("line", ["click #e4", "key cmd+enter"])
@pytest.mark.parametrize(("change", "acts"), [
    (lambda p: None, True),
    (lambda p: setattr(p, "window", "(2) Draft"), True),  # only a count in the title
    (lambda p: setattr(p, "window", "Another tab"), False),
    (lambda p: setattr(p, "elements", a_draft(about="Salary")), False),  # another draft, same window
    (lambda p: setattr(p, "elements", a_draft(to="bob@example.com")), False),
    (lambda p: setattr(p, "elements", a_draft(to="")), False),  # can no longer be read
    (unreadable, False),
])
async def test_a_yes_is_only_for_the_screen_it_was_asked_about(line, change, acts):
    class Waits(FakeSafety):
        async def confirm(self, action, decision):
            change(platform)
            return await super().confirm(action, decision)

    bus = EventBus()
    said = bus.subscribe(AgentSaid)
    planner = FakePlanner([f"{line}\n", 'done "ok"'])
    runner, platform = make(planner, safety=Waits({line: Risk.CONFIRM}), bus=bus)
    platform.window, platform.elements = "Draft", a_draft()
    await asyncio.wait_for(runner.run("send it", "t"), 5)
    assert len(platform.performed) == (1 if acts else 0)
    told = [s.text for s in drain(said) if "the screen changed while you were deciding" in s.text]
    assert len(told) == (0 if acts else 1)
    if not acts and change is not unreadable:
        assert "look again and ask again" in user_texts(planner, 1)[-1]


def test_two_windows_with_one_title_are_not_the_same():
    def asked(window):
        return yes_is_for(Action(ActionKind.KEY, text="enter"), "", AXSnapshot(
            "Mail", "New Message", {}, windows=[WindowInfo("w9", "Other"), WindowInfo(window, "Mail")]), [])
    assert asked("w1") == asked("w1") != asked("w2")
