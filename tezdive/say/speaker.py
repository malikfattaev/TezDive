"""When TezDive speaks: it reads each answer aloud, and is silent the moment somebody else begins
to speak. What it reads is not on the screen."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Callable
from typing import Any

from ..core.events import (
    AnswerReady,
    EventBus,
    LiveState,
    SettingsChanged,
    SpeechFinal,
    SpeechPartial,
    VoiceActivity,
)
from .words import sentences

log = logging.getLogger(__name__)


class Speaker:
    def __init__(self, bus: EventBus, voice: Any, expect_sound: Callable[[], None] = lambda: None) -> None:
        """`expect_sound`: told a moment before it speaks, so that the microphone does not hear it."""
        self.voice, self.expect_sound = voice, expect_sound
        self._q = bus.subscribe(AnswerReady, VoiceActivity, SpeechPartial, SpeechFinal, LiveState, SettingsChanged)
        self._on = False
        self._aloud = False  # chosen in the panel
        self._loading: threading.Thread | None = None
        self._quiet = asyncio.Event()  # nobody is speaking
        self._quiet.set()
        self._last = ""
        self._saying: list[asyncio.Task[None]] = []  # one after another
        self._cut, self._again = "", False  # what a sound broke off, and whether that is being said once more

    @property
    def speaks(self) -> bool:
        """An answer would be heard now. (Until the model is here, answers are shown.)"""
        return self._on and self._aloud and self.voice.ready

    async def run(self) -> None:
        self._settle()
        try:
            while True:
                ev = await self._q.get()
                if isinstance(ev, AnswerReady):
                    # (the end of a task often says again what has just been said)
                    if self.speaks and ev.text != self._last:
                        self._again = False
                        self._begin(ev.text)
                elif isinstance(ev, VoiceActivity) and not ev.active:
                    self._quiet.set()
                    if self._cut:  # it was a noise, unless words of it come in yet
                        self._again = True
                        self._begin(self._cut)
                elif isinstance(ev, VoiceActivity):
                    self._quiet.clear()
                    self._cut = self._last if not self._again and any(not t.done() for t in self._saying) else ""
                    self._hush()
                elif isinstance(ev, (SpeechPartial, SpeechFinal)):
                    self._cut = ""
                    if self._again:
                        self._again = False
                        self._hush()
                elif isinstance(ev, SettingsChanged):
                    self._settle()
                elif isinstance(ev, LiveState):
                    self._on = ev.state != "off"
                    if not self._on:
                        self._quiet.set()
                        self._cut = ""
                        self._hush()
        finally:
            self._hush()

    def _settle(self) -> None:
        """Aloud or in text, as the settings say. Text needs no voice."""
        self._aloud = os.environ.get("TEZDIVE_ANSWERS") != "text"
        if not self._aloud:
            self._cut = ""
            self._hush()
        elif not self.voice.ready and (self._loading is None or not self._loading.is_alive()):
            # (a thread of the event loop's pool would keep the program from ending while it downloads)
            self._loading = threading.Thread(target=self._load, name="voice", daemon=True)
            self._loading.start()

    def _load(self) -> None:
        try:
            self.voice.load()
        except Exception as e:  # noqa: BLE001 - no network the first time, ...: the answers are shown
            log.warning("no voice: %s: %s", type(e).__name__, e)

    def _begin(self, text: str) -> None:
        self._last, self._cut = text, ""
        self._saying = [t for t in self._saying if not t.done()]
        self._saying.append(asyncio.create_task(self._say(text, self._saying[-1:])))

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
