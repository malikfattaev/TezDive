"""Asks the planner while the user is still speaking.

An answer takes the model about a second, and that second need not begin when they stop. Their words are sent as they
come, and nothing is done about the answer: it waits here. When they have finished, the answer to exactly those words is
used, and any other is dropped. The same words may be asked about twice (as they came in, and again at the pause): the
first answer is taken, because now and then one is a second late.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from typing import Any

from ..core.interfaces import ChatMessage, Planner

_COPIES = 2
_END = object()


class _Answer:
    """One answer, kept as it comes."""

    def __init__(self, planner: Planner, messages: list[ChatMessage], max_tokens: int, began: Callable[[], None]) -> None:
        self.chunks: list[Any] = []
        self.came = asyncio.Event()  # something new has come in
        self._began, self._left = began, False
        self.task = asyncio.create_task(self._read(planner, messages, max_tokens))

    async def _read(self, planner: Planner, messages: list[ChatMessage], max_tokens: int) -> None:
        stream = planner.stream(messages, max_tokens=max_tokens)
        try:
            async for chunk in stream:
                self._add(chunk)
                if self._left:
                    return
            self._add(_END)
        except Exception as e:  # noqa: BLE001 - whoever reads the answer deals with it
            self._add(e)
        finally:
            with contextlib.suppress(Exception):
                await stream.aclose()  # type: ignore[attr-defined]

    def _add(self, item: Any) -> None:
        self.chunks.append(item)
        self.came.set()
        if len(self.chunks) == 1 and not self._left:
            self._began()

    def leave(self) -> None:
        """Nobody wants it. One that has not begun is paid for all the same: what it cost is known when it begins."""
        self._left = True
        if self.chunks:
            self.task.cancel()


class Ahead:
    def __init__(self, planner: Planner) -> None:
        self.planner = planner
        self._about: ChatMessage | None = None  # the message being answered
        self._answers: list[_Answer] = []
        self._waits: Callable[[], None] | None = None  # asks about the newest words
        self._leaving: set[asyncio.Task[None]] = set()

    def ask(self, messages: list[ChatMessage], *, max_tokens: int, paused: bool = False) -> None:
        """`paused`: they may have finished, so it cannot wait. Else it waits until the last question is being
        answered: the model has then read the screen, and need not be paid for reading it again."""
        if messages[-1] is not self._about:
            if not paused and any(not a.chunks for a in self._answers):
                self._waits = lambda: self.ask(messages, max_tokens=max_tokens)
                return
            self.drop()
            self._about = messages[-1]
        if len(self._answers) < _COPIES:
            self._answers.append(_Answer(self.planner, messages, max_tokens, self._began))

    def _began(self) -> None:
        waits, self._waits = self._waits, None
        if waits is not None:
            waits()

    def drop(self) -> None:
        self._leave(self._answers)
        self._about, self._answers, self._waits = None, [], None

    def _leave(self, answers: list[_Answer]) -> None:
        for a in answers:
            a.leave()
            self._leaving.add(a.task)
            a.task.add_done_callback(self._leaving.discard)

    async def stream(self, messages: list[ChatMessage], *, max_tokens: int) -> AsyncIterator[str]:
        """The answer: one that was asked for ahead, else a new one."""
        if messages[-1] is not self._about:
            self.drop()
            self.ask(messages, max_tokens=max_tokens)
        answers, self._about, self._answers, self._waits = self._answers, None, [], None
        try:
            answer = await self._first(answers)
            self._leave([a for a in answers if a is not answer])
            at = 0
            while True:
                while at == len(answer.chunks):
                    answer.came.clear()
                    await answer.came.wait()
                item, at = answer.chunks[at], at + 1
                if item is _END:
                    return
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            self._leave(answers)
            if done := [a.task for a in answers if a.chunks]:
                await asyncio.wait(done)  # (their connection is closed when this returns)

    @staticmethod
    async def _first(answers: list[_Answer]) -> _Answer:
        """The one that begins first. One that failed counts only when all have."""
        while True:
            for a in answers:
                if a.chunks and not isinstance(a.chunks[0], Exception):
                    return a
            if all(a.chunks for a in answers):
                return answers[0]
            waits = [asyncio.ensure_future(a.came.wait()) for a in answers if not a.chunks]
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waits:
                    w.cancel()

    async def close(self) -> None:
        self.drop()
        for task in self._leaving:
            task.cancel()
        await asyncio.gather(*self._leaving, return_exceptions=True)
