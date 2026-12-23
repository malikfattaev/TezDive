"""The status lines for the menu-bar app: "hearing" while words come in, and "timing"."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from tezdive.core.events import (
    ActionStarted,
    EventBus,
    LiveState,
    SpeechFinal,
    SpeechPartial,
    TaskStatus,
)
from tezdive.core.types import Action, ActionKind
from tezdive.live.run import _report


async def lines(capsys, *events, silence_s=5.0, wait=0.02):
    bus = EventBus()
    task = asyncio.create_task(_report(SimpleNamespace(
        agent=SimpleNamespace(bus=bus), mode=SimpleNamespace(silence_s=silence_s))))
    await asyncio.sleep(0)
    for at, ev in enumerate(events, 1):
        ev.at_ms = at * 1000.0
        bus.publish(ev)
    await asyncio.sleep(wait)
    task.cancel()
    out = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    return [m.get("state") or f"{m['t']} {m['text']}" for m in out], out


OPEN = Action(ActionKind.OPEN, text="Notes")


async def test_hearing_while_words_come_in_then_what_it_was_doing(capsys):
    got, raw = await lines(
        capsys, LiveState("listening"), SpeechPartial("Open", 1), SpeechPartial("Open Notes", 1),
        TaskStatus("t1", "running", "open Notes"), ActionStarted(OPEN), SpeechPartial("Open Notes and", 1),
        SpeechFinal("Open Notes and write.", 1, speech_end_ms=6500.0), TaskStatus("t1", "done", "ok"))
    assert got == ["listening", "hearing", "working", "hearing", "working", "timing 4500 3000", "listening"]
    assert raw[4]["text"] == "open Notes" and raw[-1]["ended"] == "done"


async def test_timing_waits_for_the_first_thing_done_and_is_sent_once(capsys):
    got, _ = await lines(
        capsys, LiveState("listening"), SpeechPartial("Open Notes", 1), SpeechFinal("Open Notes.", 1),
        TaskStatus("t1", "running", "open Notes"), ActionStarted(Action(ActionKind.WAIT)), ActionStarted(OPEN),
        ActionStarted(OPEN), SpeechPartial("and Mail", 2), SpeechFinal("and Mail", 2), ActionStarted(OPEN))
    assert [x for x in got if x.startswith("timing")] == ["timing 1000 4000"]  # the second came mid-task


async def test_hearing_ends_when_the_end_is_never_heard_and_nothing_is_heard_while_off(capsys):
    got, _ = await lines(capsys, LiveState("listening"), SpeechPartial("Open", 1), silence_s=0.03, wait=0.1)
    assert got == ["listening", "hearing", "listening"]
    got, _ = await lines(capsys, LiveState("off"), SpeechPartial("Open", 1))
    assert got == ["off"]
