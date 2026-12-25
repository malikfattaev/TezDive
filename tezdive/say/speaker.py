"""When TezDive speaks: it reads each answer aloud, and is silent the moment somebody else begins
to speak. What it reads is not on the screen."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from typing import Any

from ..core.events import AnswerReady, EventBus, LiveState, VoiceActivity
from .words import sentences

log = logging.getLogger(__name__)


class Speaker:
    def __init__(self, bus: EventBus, voice: Any, expect_sound: Callable[[], None] = lambda: None) -> None:
        """`expect_sound`: told a moment before it speaks, so that the microphone does not hear it."""
        self.voice, self.expect_sound = voice, expect_sound
        self._q = bus.subscribe(AnswerReady, VoiceActivity, LiveState)
        self._on = False
        self._quiet = asyncio.Event()  # nobody is speaking
        self._quiet.set()
        self._last = ""
        self._saying: list[asyncio.Task[None]] = []  # one after another

    @property
    def speaks(self) -> bool:
        """An answer would be heard now. (Until the model is here, answers are shown.)"""
        return self._on and self.voice.ready

    async def run(self) -> None:
        # (a thread of the event loop's pool would keep the program from ending while it downloads)
        threading.Thread(target=self._load, name="voice", daemon=True).start()
        try:
            while True:
                ev = await self._q.get()
                if isinstance(ev, AnswerReady):
                    # (the end of a task often says again what has just been said)
                    if self.speaks and ev.text != self._last:
                        self._last = ev.text
                        self._saying = [t for t in self._saying if not t.done()]
                        self._saying.append(asyncio.create_task(self._say(ev.text, self._saying[-1:])))
                elif isinstance(ev, VoiceActivity) and not ev.active:
                    self._quiet.set()
                elif isinstance(ev, VoiceActivity):
                    self._quiet.clear()
                    self._hush()
                elif isinstance(ev, LiveState):
                    self._on = ev.state != "off"
                    if not self._on:
                        self._quiet.set()
                        self._hush()
        finally:
            self._hush()

    def _load(self) -> None:
        try:
            self.voice.load()
        except Exception as e:  # noqa: BLE001 - no network the first time, ...: the answers are shown
            log.warning("no voice: %s: %s", type(e).__name__, e)

    def _hush(self) -> None:
        self._last = ""
        for saying in self._saying:
            saying.cancel()
        self._saying = []

    async def _say(self, text: str, before: list[asyncio.Task[None]]) -> None:
        parts = sentences(text)
        if not parts:
            return
        starting: asyncio.Future[float] | None = None
        try:
            self.expect_sound()
            following = asyncio.create_task(asyncio.to_thread(self.voice.read, parts[0]))
            if before:
                await asyncio.wait(before)
            for i in range(len(parts)):
                sound = await following
                if i + 1 < len(parts):
                    following = asyncio.create_task(asyncio.to_thread(self.voice.read, parts[i + 1]))
                await self._quiet.wait()
                starting = asyncio.ensure_future(asyncio.to_thread(self.voice.play, sound))
                await asyncio.sleep(await asyncio.shield(starting))
        except asyncio.CancelledError:
            if starting is not None:  # what is just beginning to play can be stopped only once it has begun
                await asyncio.wait({starting})
            await asyncio.to_thread(self.voice.stop)
            raise
        except Exception as e:  # noqa: BLE001 - the next one may work
            log.warning("could not say it: %s: %s", type(e).__name__, e)
