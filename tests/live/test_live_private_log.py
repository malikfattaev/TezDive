"""What TezDive types may be a password: the logs the app keeps say only how long it was."""

from __future__ import annotations

import asyncio

import pytest

from tezdive.core.events import ActionStarted, EventBus, TaskStatus
from tezdive.core.protocol import without_typed
from tezdive.core.types import Action, ActionKind
from tezdive.decide.planners import FakePlanner
from tezdive.decide.runner import TaskRunner
from tezdive.live.mode import LiveMode
from tezdive.platforms.fake import FakePlatform


async def test_the_log_says_how_long_the_typed_text_was():
    lines = []
    mode = LiveMode(type("Agent", (), {"bus": EventBus()})(), None, lambda: None, on_line=lines.append)
    q = mode.bus.subscribe(ActionStarted, TaskStatus)
    task = asyncio.create_task(mode._log(q))
    mode.bus.publish(ActionStarted(Action(ActionKind.TYPE, text="hunter2 \"x\"", raw='type "hunter2 \\"x\\""')))
    mode.bus.publish(ActionStarted(Action(ActionKind.OPEN, text="Mail", raw='open "Mail"')))
    mode.bus.publish(TaskStatus("t", "stopped", 'Not done without your yes: type "hunter2"'))
    await asyncio.sleep(0.02)
    task.cancel()
    assert lines == ["  type (11 characters)", '  open "Mail"',
                     "[stopped] Not done without your yes: type (7 characters)"]


@pytest.mark.parametrize("line", ['type "hunter2"', 'type "hunter2" into #e4', 'ok: type "hunter2"', 'type #e4 "hunter2"',
                                  'type "hunter2', "type hunter2", 'open "x"\ntype "hunter2"\nkey enter'])
def test_every_form_is_hidden(line):
    assert "hunter2" not in without_typed(line) and "(7 characters)" in without_typed(line)
    assert without_typed('click "type of file"') == 'click "type of file"'


@pytest.mark.parametrize("hide", [True, False])
async def test_the_trace_hides_it_unless_a_developer_asked_for_the_trace(tmp_path, monkeypatch, hide):
    monkeypatch.setenv("TEZDIVE_TRACE", str(tmp_path / "trace.jsonl"))
    monkeypatch.setenv("TEZDIVE_TRACE_HIDE_TYPED", "1" if hide else "0")
    runner = TaskRunner(FakePlatform(), FakePlanner(['type "hunter2"\ndone "ok"']))
    await runner.run("log in", "t")
    trace = (tmp_path / "trace.jsonl").read_text()
    assert ("hunter2" in trace) != hide and "type " in trace
