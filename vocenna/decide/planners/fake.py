"""A scripted planner for tests: no network, deterministic, simulates token streaming."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from ...core.interfaces import ChatMessage, Planner
from ...core.types import now_ms

# One scripted response:
#   "click #e3\ndone \"ok\""              -> split into chunks of `chunk_size` characters
#   ["click #e", "3\n", (50, "done")]      -> explicit chunks; (delay_ms, chunk) waits first
#   callable(messages) -> one of the above (decide from what the runner sent)
Chunk = str | tuple[float, str]
Script = str | list[Chunk] | Callable[[list[ChatMessage]], "str | list[Chunk]"]


@dataclass
class FakeCall:
    messages: list[ChatMessage]
    max_tokens: int
    started_ms: float = field(default_factory=now_ms)
    first_chunk_ms: float | None = None
    finished_ms: float | None = None  # set when the whole response was streamed
    cancelled: bool = False  # the consumer stopped the stream early


class FakePlanner(Planner):
    name = "fake"

    def __init__(
        self,
        responses: list[Script] | None = None,
        *,
        chunk_size: int = 6,
        chunk_delay_ms: float = 0.0,
        when_exhausted: str = 'done "script exhausted"',
        error: Exception | None = None,
    ) -> None:
        self.responses: list[Script] = list(responses or [])
        self.chunk_size = chunk_size
        self.chunk_delay_ms = chunk_delay_ms
        self.when_exhausted = when_exhausted
        self.error = error  # raised by the next stream() call (once)
        self.calls: list[FakeCall] = []
        self.warmed = False

    def _chunks(self, script: Script, messages: list[ChatMessage]) -> list[tuple[float, str]]:
        if callable(script):
            script = script(messages)
        if isinstance(script, str):
            n = max(1, self.chunk_size)
            return [(self.chunk_delay_ms, script[i : i + n]) for i in range(0, len(script), n)]
        out: list[tuple[float, str]] = []
        for c in script:
            out.append(c if isinstance(c, tuple) else (self.chunk_delay_ms, c))
        return out

    async def stream(self, messages: list[ChatMessage], *, max_tokens: int = 800) -> AsyncIterator[str]:
        call = FakeCall([ChatMessage(m.role, m.text, list(m.images), m.screen) for m in messages], max_tokens)
        self.calls.append(call)
        if self.error is not None:
            err, self.error = self.error, None
            raise err
        script = self.responses.pop(0) if self.responses else self.when_exhausted
        finished = False
        try:
            for delay_ms, chunk in self._chunks(script, messages):
                if delay_ms:
                    await asyncio.sleep(delay_ms / 1000)
                if call.first_chunk_ms is None:
                    call.first_chunk_ms = now_ms()
                yield chunk
            finished = True
            call.finished_ms = now_ms()
        finally:
            if not finished:
                call.cancelled = True

    async def warm(self) -> None:
        self.warmed = True
