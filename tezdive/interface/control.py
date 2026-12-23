"""Helpers around `AgentControl` for the interface layer (MCP server, CLI).

`LazyControl` builds the real agent on first use, so `tezdive mcp` starts instantly and a
build failure (missing permission, no planner key) comes back as a readable tool error
instead of a server that dies before the coding agent can see why.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from ..core.interfaces import AgentControl, TaskOutcome


class AgentUnavailable(RuntimeError):
    """The agent could not be built (the message says why and how to fix it)."""


def import_build_agent() -> Callable[..., AgentControl]:
    """`tezdive.agent.build_agent`, imported lazily (the orchestrator may not exist yet)."""
    try:
        from tezdive.agent import build_agent  # type: ignore[import-not-found]
    except ImportError as e:
        raise AgentUnavailable(
            "the TezDive orchestrator (tezdive.agent.build_agent) is not available in this "
            f"install: {e}. Reinstall tezdive-agent, or use a release that includes it."
        ) from e
    return build_agent


class LazyControl(AgentControl):
    def __init__(self, factory: Callable[[], AgentControl]) -> None:
        self._factory = factory
        self._control: AgentControl | None = None
        self._error: BaseException | None = None
        self._lock = asyncio.Lock()

    @property
    def built(self) -> bool:
        return self._control is not None

    async def get(self) -> AgentControl:
        if self._control is not None:
            return self._control
        async with self._lock:
            if self._control is None:
                try:
                    self._control = self._factory()
                except AgentUnavailable:
                    raise
                except Exception as e:
                    raise AgentUnavailable(f"could not start the TezDive agent: {type(e).__name__}: {e}") from e
        return self._control

    async def start_task(self, instruction: str) -> str:
        return await (await self.get()).start_task(instruction)

    async def wait(self, task_id: str, timeout_s: float | None = None) -> TaskOutcome:
        return await (await self.get()).wait(task_id, timeout_s)

    def status(self, task_id: str) -> TaskOutcome:
        if self._control is None:
            raise KeyError(task_id)
        return self._control.status(task_id)

    async def steer(self, text: str) -> None:
        await (await self.get()).steer(text)

    async def stop(self, task_id: str | None = None) -> None:
        if self._control is None:
            return  # nothing can be running
        await self._control.stop(task_id)

    async def observe(self) -> str:
        return await (await self.get()).observe()
