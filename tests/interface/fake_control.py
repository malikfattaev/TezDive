"""A scriptable AgentControl for interface tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from tezdive.core.interfaces import AgentControl, TaskOutcome
from tezdive.core.types import now_ms


class FakeControl(AgentControl):
    """Tasks finish according to `script(instruction)`:
    ("done", "msg") finishes at once, ("running", "") stays running until `finish()`,
    ("needs_input", "question?") pauses until `steer()` (then finishes "done")."""

    def __init__(self, script: Callable[[str], tuple[str, str]] | None = None) -> None:
        self.script = script or (lambda text: ("done", f"did: {text}"))
        self.tasks: dict[str, TaskOutcome] = {}
        self.instructions: dict[str, str] = {}
        self.steered: list[str] = []
        self.stopped: list[str | None] = []
        self.waits: list[tuple[str, float | None]] = []
        self.screen = "app: Notes | window: Untitled\n#e2 textfield 'Title'\n#e3 button 'Save'"
        self._changed: dict[str, asyncio.Event] = {}
        self._n = 0

    def _set(self, task_id: str, state: str, message: str = "", steps: int | None = None) -> None:
        o = self.tasks[task_id]
        o.state, o.message = state, message
        if steps is not None:
            o.steps = steps
        if state not in ("running", "needs_input"):
            o.finished_ms = now_ms()
        self._changed[task_id].set()

    def finish(self, task_id: str, state: str = "done", message: str = "finished", steps: int = 3) -> None:
        self._set(task_id, state, message, steps)

    async def start_task(self, instruction: str) -> str:
        self._n += 1
        task_id = f"t{self._n}"
        self.instructions[task_id] = instruction
        self.tasks[task_id] = TaskOutcome(task_id, "running", started_ms=now_ms())
        self._changed[task_id] = asyncio.Event()
        state, message = self.script(instruction)
        if state != "running":
            self._set(task_id, state, message, 2)
        return task_id

    async def wait(self, task_id: str, timeout_s: float | None = None) -> TaskOutcome:
        self.waits.append((task_id, timeout_s))
        o = self.tasks[task_id]
        ev = self._changed[task_id]
        if o.state == "running":
            ev.clear()
            try:
                await asyncio.wait_for(ev.wait(), timeout_s)
            except TimeoutError:
                pass
        return self.tasks[task_id]

    def status(self, task_id: str) -> TaskOutcome:
        return self.tasks[task_id]

    async def steer(self, text: str) -> None:
        self.steered.append(text)
        for tid, o in self.tasks.items():
            if o.state == "needs_input":
                self._set(tid, "done", f"answered: {text}", o.steps + 1)

    async def stop(self, task_id: str | None = None) -> None:
        if task_id is not None and task_id not in self.tasks:
            raise KeyError(task_id)
        self.stopped.append(task_id)
        for tid, o in self.tasks.items():
            if (task_id is None or tid == task_id) and o.state in ("running", "needs_input"):
                self._set(tid, "stopped", "stopped by request")

    async def observe(self) -> str:
        return self.screen
