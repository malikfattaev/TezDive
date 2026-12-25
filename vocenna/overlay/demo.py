"""`vocenna overlay --demo`: play the overlay through a made-up task, with no model and no real
clicks, so its look can be checked on its own."""

from __future__ import annotations

import asyncio

from ..core.events import (
    ActionStarted,
    AgentSaid,
    EventBus,
    LiveState,
    SpeechFinal,
    SpeechPartial,
    TaskStatus,
)
from ..core.types import Action, ActionKind, Point
from .bridge import OverlayBridge, OverlayProcess


async def run_demo() -> int:
    bus = EventBus()
    proc = OverlayProcess(bus)
    await proc.start()
    bridge = asyncio.create_task(OverlayBridge(bus, proc, live=True).run())
    await asyncio.sleep(1.0)

    script: list[tuple[float, object]] = [
        (0.8, LiveState("listening")),
        (0.5, SpeechPartial("open the report")),
        (0.5, SpeechPartial("open the report and save it")),
        (0.9, SpeechFinal("open the report and save it as a PDF")),
        (0.9, TaskStatus("t1", "running", "")),
        (1.0, ActionStarted(Action(ActionKind.OPEN, text="Pages"))),
        (1.0, ActionStarted(Action(ActionKind.CLICK), Point(260, 180), "File")),
        (1.0, ActionStarted(Action(ActionKind.CLICK), Point(320, 420), "Export To PDF…")),
        (1.0, ActionStarted(Action(ActionKind.TYPE, text="Quarterly report"), Point(700, 360), "Save As")),
        (0.9, ActionStarted(Action(ActionKind.KEY, text="cmd+s"))),
        (1.0, TaskStatus("t1", "waiting_confirmation", "replace the existing file")),
        (1.6, ActionStarted(Action(ActionKind.CLICK), Point(980, 610), "Replace")),
        (1.0, AgentSaid("Saved the report as a PDF on your Desktop.", "t1")),
        (0.2, TaskStatus("t1", "done", "Saved the report as a PDF on your Desktop.")),
        (3.2, TaskStatus("t2", "stopped", "user took over")),
        (2.5, LiveState("off")),
    ]
    for wait, event in script:
        bus.publish(event)  # type: ignore[arg-type]
        await asyncio.sleep(wait)
    bridge.cancel()
    await proc.stop()
    return 0
