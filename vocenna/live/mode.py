"""Live mode: Vocenna listens while it is on, acts, and can be talked to while it works.

    hotkey ──► on / off
    microphone ──► StreamingSpeech ──► SpeechPartial / SpeechFinal
    SpeechPartial ──► the planner is asked ahead; nothing is done yet
    SpeechFinal ──► Conductor ──► stop / answer a question / everything else to the planner

Off means the microphone is closed and nothing runs, or, when the user has chosen to call it by name, that
nothing but the name is listened for (see ear.py). The overlay shows which it is.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine
from functools import partial
from typing import Any

from ..core.events import (
    ActionStarted,
    AgentSaid,
    EventBus,
    HotkeyPressed,
    LiveState,
    SettingsChanged,
    SpeechFinal,
    SpeechPartial,
    TaskStatus,
    Trouble,
)
from ..core.interfaces import SpeechSource
from ..core.protocol import without_typed
from ..core.types import ActionKind, now_ms
from ..decide.runner import is_stop_phrase
from .conductor import Conductor, listen_no_more
from .ear import Ear

log = logging.getLogger("vocenna.live")

MIC_SETTINGS = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"


class LiveMode:
    def __init__(
        self,
        agent: Any,
        conductor: Conductor,
        make_speech: Callable[[], SpeechSource],
        *,
        on_line: Callable[[str], None] | None = None,
        mic_check: Callable[[], Any] | None = None,  # async () -> problem text or None
        ear: Ear | None = None,  # what `make_speech` hears goes through it: while off, it may wait for the name
    ) -> None:
        self.agent, self.conductor, self.make_speech = agent, conductor, make_speech
        self.bus: EventBus = agent.bus
        self.on_line = on_line or (lambda _line: None)
        self.mic_check = mic_check
        self.ear = ear
        if ear is not None:
            ear.called = self._called
        self._by_name = ear is not None and ear.by_name
        self.on = False
        self.silence_s = 6.0  # no words for this long: nobody is speaking, whatever was heard last
        self.retry_s, self.retry_most_s = 0.3, 5.0  # speech dropped out: the first wait, the longest
        self.steady_s = 2.0  # a new connection that lasts this long is a good one
        self.trouble_s, self.give_up_s = 3.0, 60.0  # without speech: say so, and stop trying
        self._open_words: SpeechPartial | None = None  # heard, and not finished yet
        self._next_utterance = 0
        self._speech: asyncio.Task[None] | None = None
        self._mic_wait: asyncio.Task[None] | None = None  # for a silent microphone to give sound
        self._tasks: list[asyncio.Task[Any]] = []

    async def run(self, *, start_on: bool = True) -> None:
        """Run until cancelled."""
        # first: play may be pressed, or a setting changed, while the rest is starting
        hot = self.bus.subscribe(HotkeyPressed, SettingsChanged)
        await self.agent.start()
        heard = self.bus.subscribe(SpeechPartial, SpeechFinal)
        log_q = self.bus.subscribe(TaskStatus, AgentSaid, ActionStarted)
        timing = self.bus.subscribe(SpeechFinal, ActionStarted)
        self._tasks = [
            asyncio.create_task(self._follow(self.bus.subscribe(SpeechPartial, SpeechFinal))),
            asyncio.create_task(self._keep_going("conductor", self.conductor.watch)),
            asyncio.create_task(self._keep_going("listening", partial(self._listen, heard))),
            asyncio.create_task(self._log(log_q)),
            # end of speech -> first action
            asyncio.create_task(self.agent._time_speech_to_action(timing)),
        ]
        try:
            if start_on:
                await self.turn_on()
            else:
                self.bus.publish(LiveState("off", self._by_name))
                self._wait_for_name()
            while True:
                if isinstance(await hot.get(), SettingsChanged):
                    await self._settle()
                else:
                    await (self.turn_off() if self.on else self.turn_on())
        finally:
            await self.turn_off(announce=False)
            for t in self._tasks:
                t.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def turn_on(self) -> None:
        if self.on:
            return
        self._wait_no_more()
        await self._stop_speech()
        if self.mic_check is not None and (problem := await self.mic_check()):
            # never claim to be listening when nothing can be heard
            self.on_line(f"NOT listening: {problem}")
            self.bus.publish(LiveState("off", self._by_name))
            self.bus.publish(AgentSaid("I can't hear anything: the microphone is silent."))
            self.bus.publish(Trouble("I can't hear: the microphone is silent.", "Open the lid or allow Vocenna to use "
                                     "it: I will start listening by myself.",
                                     [{"label": "Open Settings", "do": "open", "value": MIC_SETTINGS}]))
            self._mic_wait = asyncio.create_task(self._on_when_heard())
            return
        self._listen_now()

    def _listen_now(self) -> None:
        self.on = True
        if self.ear is not None:
            self.ear.open = True
        self._speech = asyncio.create_task(self._run_speech())
        self.bus.publish(LiveState("listening"))
        self.on_line("live mode ON: listening")

    async def _settle(self) -> None:
        """To wait for the name while it is off, or no more: the microphone opens or closes, and all else stays."""
        by_name = self.ear is not None and self.ear.by_name
        if by_name == self._by_name:
            return
        self._by_name = by_name
        if self.on or self._mic_wait is not None:
            return  # from the next pause on
        await self._stop_speech()
        self.bus.publish(LiveState("off", by_name))
        self._wait_for_name()

    def _wait_for_name(self) -> None:
        if self._by_name:
            self._speech = asyncio.create_task(self._run_speech())

    def _called(self) -> None:
        """They said the name while it was off. The words go on coming from the same microphone."""
        self.on = self.ear.open = True  # type: ignore[union-attr]
        self.bus.publish(LiveState("listening"))
        self.on_line("live mode ON: called by name")

    async def _on_when_heard(self) -> None:
        """The lid was shut (a Mac turns its microphone off then) or the microphone not allowed yet:
        listen as soon as it gives sound, with nothing for them to press."""
        while await self.mic_check():  # type: ignore[misc]
            await asyncio.sleep(self.retry_most_s)
        self._mic_wait = None
        self._listen_now()

    def _wait_no_more(self) -> None:
        if self._mic_wait is not None:
            self._mic_wait.cancel()
            self._mic_wait = None

    async def turn_off(self, *, announce: bool = True) -> None:
        was_on, self.on = self.on, False
        if self.ear is not None:
            self.ear.open = False
        self._wait_no_more()
        await self._stop_speech()
        self._open_words = None
        self.conductor.speaking(False)
        with contextlib.suppress(Exception):
            await self.agent.stop()
        if announce:
            self.bus.publish(LiveState("off", self._by_name))
            if was_on:
                self.on_line(f"live mode OFF: {'waiting for the name' if self._by_name else 'microphone closed'}")
            self._wait_for_name()

    async def _stop_speech(self) -> None:
        if self._speech is not None:
            self._speech.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._speech
            self._speech = None

    async def _run_speech(self) -> None:
        """Hear until cancelled. When the source ends or fails, connect again after a short,
        growing delay; say so when that takes long, and give up in the end."""
        clock = asyncio.get_running_loop().time
        lost: float | None = None  # since when nothing is heard (None: all is well)
        said = False  # the trouble has been shown
        delay = self.retry_s
        again = 0.0  # when to connect
        source: Any = None
        run: asyncio.Task[None] | None = None
        up: float | None = None  # since when this connection is open
        try:
            while True:
                if run is None:
                    if (left := again - clock()) > 0:
                        await asyncio.sleep(min(left, 0.1))
                    else:
                        run, up = asyncio.create_task(self._hear_once(made := [])), None
                        await asyncio.sleep(0)
                        source = made[0] if made else None
                else:
                    await asyncio.wait({run}, timeout=None if lost is None else min(0.1, self.steady_s))
                    if run.done():
                        e = run.exception()
                        if isinstance(e, (PermissionError, ImportError)):  # trying again cannot help
                            return self._deaf(e)
                        log.warning("speech dropped out: %s", f"{type(e).__name__}: {e}" if e else "it ended")
                        self._keep_words()
                        run, up, problem = None, None, e
                        lost = clock() if lost is None else lost
                        again, delay = clock() + delay, min(delay * 2, self.retry_most_s)
                    elif getattr(source, "connected", True):
                        up = clock() if up is None else up
                        if lost is not None and clock() - up >= self.steady_s:
                            log.info("hearing again after %.1f s", clock() - lost)
                            if said:
                                self.bus.publish(LiveState("listening"))
                                self.on_line("hearing again")
                            lost, said, delay = None, False, self.retry_s
                if lost is None or up is not None:
                    continue
                if not self.on:
                    continue  # only its name is waited for: try on, in silence
                if clock() - lost >= self.give_up_s:
                    return self._deaf(problem)
                if not said and clock() - lost >= self.trouble_s:
                    said = True
                    self.on_line("microphone problem: the speech service dropped out; trying again")
                    self.bus.publish(Trouble("I can't hear you right now.",
                                             "The speech service dropped out. I am trying to get it back."))
        finally:
            if run is not None:
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)

    async def _hear_once(self, made: list[Any]) -> None:
        source = self.make_speech()
        if hasattr(source, "_next_id"):  # every source counts from 0: its words would pass for old ones
            source._next_id = self._next_utterance
        made.append(source)
        await source.run()

    def _deaf(self, e: BaseException | None) -> None:
        log.error("microphone stopped: %s", e)
        if not self.on:
            return
        self.on_line(f"microphone problem: {f'{type(e).__name__}: {e}' if e else 'the speech service ended'}")
        self.on = False
        self.bus.publish(LiveState("off", self._by_name))
        self.bus.publish(Trouble("I can't hear you right now.",
                                 "The speech service dropped out. Press ⌃⌥Space to try again."))

    async def _follow(self, q: asyncio.Queue[Any]) -> None:
        """Remember what was heard last, at once (`_listen` may be busy with earlier words)."""
        while True:
            ev = await q.get()
            self._next_utterance = max(self._next_utterance, ev.utterance_id + 1)
            self._open_words = ev if isinstance(ev, SpeechPartial) else None

    def _keep_words(self) -> None:
        """The connection went in the middle of a sentence: what was heard of it is what was said."""
        words, self._open_words = self._open_words, None
        if words is not None and words.text.strip() and now_ms() - words.at_ms < self.silence_s * 1000:
            self.bus.publish(SpeechFinal(words.text.strip(), words.utterance_id))

    async def _keep_going(self, name: str, work: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """Run `work` again when it fails: one bad event must not leave Vocenna deaf."""
        while True:
            try:
                return await work()
            except Exception:
                log.exception("%s failed; going on", name)
                self.conductor.speaking(False)
                await asyncio.sleep(0.05)

    async def _listen(self, q: asyncio.Queue[Any]) -> None:
        stopped = -1  # the utterance that said "stop"
        began = (-1, 0.0)  # the utterance, and when its first words came
        speaking = False
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), self.silence_s if speaking else None)
            except TimeoutError:  # the end never came (a lost connection)
                speaking = False
                self.conductor.speaking(False)
                continue
            text = ev.text.strip()
            if not self.on or not text or ev.utterance_id == stopped:
                continue
            if ev.utterance_id != began[0]:
                began = ev.utterance_id, ev.at_ms
            self.conductor.overheard(ev.utterance_id, text)
            if isinstance(ev, SpeechPartial):
                # "stop" must not wait for the end-of-speech pause: act on the first hearing
                if is_stop_phrase(text) and self.agent.running_instruction():
                    stopped, speaking = ev.utterance_id, False
                    await self.conductor.hear(text)
                    self.conductor.speaking(False)
                    self.on_line(f'heard "{text}" -> stop (while still listening)')
                else:
                    speaking = True
                    self.conductor.speaking(True)
                    self.agent.hearing(text, ev.utterance_id, paused=ev.paused)
                continue
            speaking = False
            if listen_no_more(text):
                self.on_line(f'heard "{text}" -> off')
                await self.turn_off()
                continue
            decision = await self.conductor.hear(text, began_ms=ev.speech_start_ms or began[1], utterance=ev.utterance_id)
            self.conductor.speaking(False)
            self.on_line(f'heard "{text}" -> {decision}')
            if decision == "ignore":
                self.bus.publish(LiveState("listening"))  # back from "thinking"

    async def _log(self, q: asyncio.Queue[Any]) -> None:
        last_end: tuple[str, str] | None = None
        while True:
            ev = await q.get()
            if isinstance(ev, TaskStatus):
                key = (ev.task_id, ev.state)
                if key == last_end:
                    continue  # the runner and the agent both announce the end of a task
                last_end = key
            if isinstance(ev, AgentSaid):
                self.on_line(f"vocenna: {ev.text}")
            elif isinstance(ev, TaskStatus) and ev.state in ("done", "failed", "stopped", "needs_input"):
                self.on_line(f"[{ev.state}] {without_typed(ev.message)}")
            elif isinstance(ev, ActionStarted) and ev.action.raw:
                typed = ev.action.kind == ActionKind.TYPE  # (may be a password)
                self.on_line(f"  type ({len(ev.action.text)} characters)" if typed else f"  {ev.action.raw}")
