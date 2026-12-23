"""The MCP server, through a real in-memory MCP client session where the SDK offers one,
and through TezDiveTools directly."""

from __future__ import annotations

import asyncio
import json

import pytest
from fake_control import FakeControl

pytest.importorskip("mcp")

from tezdive.interface.control import LazyControl
from tezdive.interface.mcp_server import MAX_WAIT_S, TezDiveTools, build_server

TOOLS = {"do_task", "task_status", "steer", "stop", "observe", "screen", "act", "confirm", "find", "screenshot"}


class Session:
    """Minimal wrapper over the SDK's in-process client (mcp 2.x `Client`, or 1.x's
    `create_connected_server_and_client_session`)."""

    def __init__(self, server) -> None:
        self.server = server
        self._cm = None

    async def __aenter__(self):
        try:
            from mcp import Client

            self._cm = Client(self.server, mode="legacy")  # full JSON-RPC path
        except ImportError:  # mcp 1.x
            from mcp.shared.memory import create_connected_server_and_client_session

            self._cm = create_connected_server_and_client_session(self.server._mcp_server)
        self.client = await self._cm.__aenter__()
        if hasattr(self.client, "initialize") and not hasattr(self.client, "session"):
            await self.client.initialize()
        return self

    async def __aexit__(self, *exc):
        await self._cm.__aexit__(*exc)

    async def tools(self):
        r = await self.client.list_tools()
        return {t.name: t for t in (r.tools if hasattr(r, "tools") else r)}

    async def call(self, name: str, args: dict | None = None):
        r = await self.client.call_tool(name, args or {})
        is_error = getattr(r, "is_error", None)
        if is_error is None:
            is_error = getattr(r, "isError", False)
        text = "".join(getattr(c, "text", "") for c in r.content)
        structured = getattr(r, "structured_content", None) or getattr(r, "structuredContent", None)
        if structured and set(structured) == {"result"}:
            structured = structured["result"]
        return bool(is_error), text, structured


def _data(text: str, structured):
    if isinstance(structured, dict):
        return structured
    return json.loads(text)


def _hint(annotations, name: str):
    snake = "".join("_" + c.lower() if c.isupper() else c for c in name)
    return getattr(annotations, snake, getattr(annotations, name, None))


async def test_tools_listed_with_descriptions_and_annotations():
    async with Session(build_server(FakeControl())) as s:
        tools = await s.tools()
    assert set(tools) == TOOLS
    assert "real desktop" in tools["do_task"].description
    assert "needs_input" in tools["do_task"].description
    assert _hint(tools["do_task"].annotations, "destructiveHint") is True
    assert _hint(tools["observe"].annotations, "readOnlyHint") is True
    schema = getattr(tools["do_task"], "input_schema", None) or tools["do_task"].inputSchema
    assert schema["required"] == ["instruction"]
    assert schema["properties"]["wait_seconds"]["default"] == 50.0


async def test_do_task_done():
    fc = FakeControl()
    async with Session(build_server(fc)) as s:
        err, text, st = await s.call("do_task", {"instruction": "open Notes"})
    assert not err
    d = _data(text, st)
    assert d["state"] == "done" and d["message"] == "did: open Notes"
    assert d["task_id"] == "t1" and d["steps"] == 2 and "next" not in d
    assert fc.waits == [("t1", 50.0)]


async def test_running_task_can_be_polled_with_wait():
    fc = FakeControl(lambda text: ("running", ""))
    async with Session(build_server(fc)) as s:
        err, text, st = await s.call("do_task", {"instruction": "long job", "wait_seconds": 0.05})
        d = _data(text, st)
        assert not err and d["state"] == "running" and "task_status" in d["next"]
        asyncio.get_running_loop().call_later(0.05, fc.finish, "t1")
        err, text, st = await s.call("task_status", {"task_id": "t1", "wait_seconds": 5})
        d = _data(text, st)
    assert d["state"] == "done" and d["steps"] == 3


async def test_needs_input_answered_with_steer():
    fc = FakeControl(lambda text: ("needs_input", "Send the email to Bob?"))
    async with Session(build_server(fc)) as s:
        _, text, st = await s.call("do_task", {"instruction": "email Bob"})
        d = _data(text, st)
        assert d["state"] == "needs_input" and "Ask your user" in d["next"]
        err, text, st = await s.call("steer", {"text": "yes, send it"})
        d = _data(text, st)
    assert not err and d["ok"] and d["state"] == "done"
    assert fc.steered == ["yes, send it"]


async def test_second_task_refused_while_one_runs():
    fc = FakeControl(lambda text: ("running", ""))
    async with Session(build_server(fc)) as s:
        await s.call("do_task", {"instruction": "a", "wait_seconds": 0})
        err, text, _ = await s.call("do_task", {"instruction": "b", "wait_seconds": 0})
        assert err and "still running" in text
        err, text, st = await s.call("stop", {})
        assert not err and _data(text, st)["state"] == "stopped"
        err, _, _ = await s.call("do_task", {"instruction": "c", "wait_seconds": 0})
    assert not err
    assert fc.stopped == [None]


async def test_errors_are_readable():
    async with Session(build_server(FakeControl())) as s:
        err, text, _ = await s.call("task_status", {"task_id": "nope"})
        assert err and "unknown task_id" in text
        err, text, _ = await s.call("do_task", {"instruction": "   "})
        assert err and "empty" in text
        err, text, _ = await s.call("stop", {"task_id": "nope"})
        assert err and "unknown task_id" in text


async def test_observe_and_stop_one():
    fc = FakeControl(lambda text: ("running", ""))
    async with Session(build_server(fc)) as s:
        err, text, _ = await s.call("observe")
        assert not err and "#e3 button 'Save'" in text
        await s.call("do_task", {"instruction": "x", "wait_seconds": 0})
        err, text, st = await s.call("stop", {"task_id": "t1"})
    assert _data(text, st) == {"ok": True, "stopped": "t1", "state": "stopped"}


async def test_lazy_control_build_failure_is_a_tool_error():
    calls = []

    def factory():
        calls.append(1)
        raise PermissionError("Accessibility access is off for Terminal")

    async with Session(build_server(LazyControl(factory))) as s:
        err, text, _ = await s.call("observe")
        assert err and "Accessibility access is off" in text
        err, text, _ = await s.call("stop", {})  # nothing built, nothing running
        assert not err


async def test_lazy_control_builds_once():
    built = []

    def factory():
        built.append(FakeControl())
        return built[-1]

    lc = LazyControl(factory)
    tools = TezDiveTools(lc)
    with pytest.raises(KeyError):
        lc.status("t1")
    await tools.do_task("a")
    await tools.do_task("b")
    assert len(built) == 1 and lc.built


async def test_wait_is_clamped():
    fc = FakeControl()
    tools = TezDiveTools(fc)
    await tools.do_task("a", wait_seconds=10_000)
    await tools.do_task("b", wait_seconds=-5)
    assert [w for _, w in fc.waits] == [MAX_WAIT_S, 0.0]
