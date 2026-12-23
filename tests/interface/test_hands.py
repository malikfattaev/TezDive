"""The eyes-and-hands MCP tools (screen, act, confirm, find, screenshot) on FakePlatform, with
the real Agent, safety gate and human-override watcher, and no planner."""

from __future__ import annotations

import asyncio
import json

import pytest

from tezdive.agent import Agent
from tezdive.core.events import EventBus, NeedsConfirmation
from tezdive.core.types import AXSnapshot, Rect, WindowInfo
from tezdive.interface.control import LazyControl
from tezdive.interface.hands import Hands
from tezdive.platforms.fake import FakePlatform
from tezdive.safety.gate import RuleSafetyGate


class WindowsPlatform(FakePlatform):
    async def read_tree(self, max_elements: int = 400) -> AXSnapshot:
        snap = await super().read_tree(max_elements)
        snap.windows = [WindowInfo("w1", "Notes", "Untitled", Rect(0, 0, 800, 600), "full"),
                        WindowInfo("w2", "Safari", "Maps", Rect(0, 0, 400, 300), "top-left")]
        return snap


def make_agent(platform: FakePlatform | None = None, *, mode: str = "countdown", safety: bool = True) -> Agent:
    bus = EventBus()
    gate = RuleSafetyGate(bus, mode=mode, pause_s=0.01) if safety else None
    return Agent(platform or FakePlatform(), None, safety=gate, bus=bus)


@pytest.fixture
async def rig():
    agent = make_agent()

    async def get():
        return agent

    hands = Hands(get, poll_s=0.01)
    yield agent, hands, agent.platform
    await hands.stop()
    await agent.close()


async def test_screen_lists_elements_and_windows():
    agent = make_agent(WindowsPlatform())

    async def get():
        return agent

    hands = Hands(get)
    try:
        text = await hands.screen()
    finally:
        await agent.close()
    assert "App: Notes" in text
    assert "#e3" in text and "Save" in text
    assert "#w2 Safari" in text


async def test_act_runs_lines_and_returns_the_changes(rig):
    _agent, hands, plat = rig
    await hands.screen()
    out = await hands.act('type "Groceries" into #e2\nclick #e3')
    assert out["state"] == "done"
    assert out["results"] == ['ok: type "Groceries" into #e2', "ok: click #e3"]
    assert [a.kind.value for a in plat.performed] == ["type", "click"]
    assert out["screen"].startswith("Changes.") and "Groceries" in out["screen"]


async def test_a_bad_line_runs_nothing(rig):
    _, hands, plat = rig
    with pytest.raises(ValueError, match="nothing was run"):
        await hands.act("click #e3\nclick the save button")
    with pytest.raises(ValueError, match="talk to your user"):
        await hands.act('ask "which one?"')
    with pytest.raises(ValueError, match="no command"):
        await hands.act("   \n// just a comment")
    assert plat.performed == []


async def test_a_gone_id_is_not_run_and_the_rest_is_skipped(rig):
    _, hands, plat = rig
    out = await hands.act("click #e99\nclick #e3")
    assert out["state"] == "failed"
    assert "NOT RUN" in out["results"][0] and out["not_run"] == ["click #e3"]
    assert plat.performed == []


async def test_risky_action_waits_for_the_users_yes(rig):
    agent, hands, plat = rig
    out = await hands.act("click #e4")  # "Delete note"
    assert out["state"] == "needs_input"
    assert out["confirm_id"].startswith("c")
    assert "Delete" in out["description"] and "Delete note" in out["action"]
    assert "Show your user" in out["next"] and "Never answer it yourself" in out["next"]
    assert plat.performed == []
    assert agent.safety.mode == "approve"  # MCP keeps the explicit yes (not the live countdown)
    with pytest.raises(ValueError, match="still waiting"):
        await hands.act("click #e3")
    with pytest.raises(ValueError, match="no confirmation"):
        await hands.confirm("c999", True)
    done = await hands.confirm(out["confirm_id"], True)
    assert done["state"] == "done" and done["results"] == ["ok: click #e4"]
    assert [a.raw for a in plat.performed] == ["click #e4"]


async def test_no_means_not_done(rig):
    _, hands, plat = rig
    out = await hands.act("click #e4\nclick #e3")
    no = await hands.confirm(out["confirm_id"], False)
    assert no["state"] == "declined" and "DECLINED" in no["results"][0]
    assert no["not_run"] == ["click #e3"] and "do not retry" in no["next"]
    assert plat.performed == []
    with pytest.raises(ValueError, match="no confirmation"):
        await hands.confirm(out["confirm_id"], True)  # an answer counts once


async def test_typing_the_answer_is_not_a_takeover(rig):
    _, hands, plat = rig
    out = await hands.act("click #e4")
    plat.push_user_input("key")  # the user types "yes" to Claude Code in the terminal
    await asyncio.sleep(0.05)
    done = await hands.confirm(out["confirm_id"], True)
    assert done["state"] == "done" and len(plat.performed) == 1


async def test_the_users_own_input_stops_an_act(rig):
    _, hands, plat = rig
    await hands.screen()
    task = asyncio.create_task(hands.act("wait 3000\nclick #e3"))
    await asyncio.sleep(0.1)
    plat.push_user_input("mouse")
    out = await asyncio.wait_for(task, 2)
    assert out["state"] == "stopped" and "took over" in out["stopped"]
    assert out["not_run"] == ["wait 3000", "click #e3"]
    assert plat.performed == []


async def test_stop_cancels_a_waiting_confirmation(rig):
    agent, hands, plat = rig
    await hands.act("click #e4")
    assert hands.busy and agent.safety.needs_yes
    assert await hands.stop()
    assert not hands.busy and not agent.safety.pending
    assert plat.performed == []


async def test_no_safety_gate_no_acting():
    agent = make_agent(safety=False)

    async def get():
        return agent

    try:
        with pytest.raises(ValueError, match="safety gate"):
            await Hands(get).act("click #e3")
    finally:
        await agent.close()
    assert agent.platform.performed == []


async def test_find_and_screenshot(rig):
    _, hands, _ = rig
    found = await hands.find("delete")
    assert found["matches"] and "Delete note" in found["matches"][0]
    assert "next" in await hands.find("zebra")
    text, png = await hands.screenshot(5000)
    assert png.startswith(b"\x89PNG") and "800x600" in text and "@" in text
    _text2, png2 = await hands.screenshot()  # unchanged screen: the same picture again
    assert png2 == png


async def test_overlay_events_are_published(rig):
    agent, hands, _ = rig
    from tezdive.core.events import ActionStarted, TaskStatus

    q = agent.bus.subscribe(ActionStarted, TaskStatus)
    await hands.act("click #e3")
    seen = []
    while not q.empty():
        seen.append(q.get_nowait())
    started = [e for e in seen if isinstance(e, ActionStarted)]
    assert started and started[0].point is not None and started[0].bounds is not None
    assert [e.state for e in seen if isinstance(e, TaskStatus)][-1] == "done"


async def test_confirm_id_names_the_question(rig):
    """The id is the one the gate published, so a late answer cannot approve something else."""
    agent, hands, _plat = rig
    q = agent.bus.subscribe(NeedsConfirmation)
    out = await hands.act("click #e4")
    ev = q.get_nowait()
    assert out["confirm_id"] == f"c{ev.id}"
    await hands.confirm(out["confirm_id"], False)


# ---------------------------------------------------------------- through MCP

mcp = pytest.importorskip("mcp")


async def test_tools_through_an_mcp_session():
    from test_mcp_server import Session

    from tezdive.interface.mcp_server import build_server

    agent = make_agent()
    server = build_server(LazyControl(lambda: agent))
    try:
        async with Session(server) as s:
            tools = await s.tools()
            assert {"screen", "act", "confirm", "find", "screenshot"} <= set(tools)
            assert "START HERE" in tools["screen"].description
            assert "ask your user" in tools["confirm"].description.lower()
            err, text, _ = await s.call("screen")
            assert not err and "#e3" in text
            err, text, st = await s.call("act", {"lines": "click #e4"})
            d = st if isinstance(st, dict) else json.loads(text)
            assert not err and d["state"] == "needs_input"
            err, text, st = await s.call("confirm", {"confirm_id": d["confirm_id"], "yes": False})
            d = st if isinstance(st, dict) else json.loads(text)
            assert d["state"] == "declined"
            err, text, _ = await s.call("act", {"lines": "click the save button"})
            assert err and "nothing was run" in text
            r = await s.client.call_tool("screenshot", {})
            kinds = [c.type for c in r.content]
            assert kinds == ["text", "image"]
            assert r.content[1].mime_type == "image/png" if hasattr(r.content[1], "mime_type") \
                else r.content[1].mimeType == "image/png"
            err, text, st = await s.call("do_task", {"instruction": "open Notes"})
            d = st if isinstance(st, dict) else json.loads(text)
            assert not err and d["state"] == "unavailable" and "screen()" in d["message"]
    finally:
        await agent.close()
