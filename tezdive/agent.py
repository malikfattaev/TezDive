"""The orchestrator: wires platform, router, planner runner, safety, speech and metrics
into one AgentControl that the CLI and the menu-bar app drive.

Flow for an instruction (typed or spoken):
    1. Intent router: simple commands run directly, no model call.
    2. Otherwise a TaskRunner streams the planner and runs each line as it completes.
Speech: a SpeechFinal starts a task (or steers the running one); "stop" stops it.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
import sys
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .core import russian
from .core.events import (
    ActionFinished,
    ActionStarted,
    Drawing,
    EventBus,
    NeedsConfirmation,
    SpeechFinal,
    StopRequested,
    TaskStatus,
)
from .core.interfaces import (
    AgentControl,
    IntentRouter,
    LatencyRecorder,
    Planner,
    PointerModel,
    SafetyGate,
    SpeechSource,
    TaskOutcome,
)
from .core.platform import Platform
from .core.protocol import parse_line
from .core.types import Action, ActionKind, AXSnapshot, Risk, Target, now_ms

if TYPE_CHECKING:
    from .decide.quick import Quick

log = logging.getLogger("tezdive.agent")

_STOP_WORDS = {"stop", "cancel", "never mind", "nevermind", "abort", "halt"}


@dataclass
class _Task:
    id: str
    instruction: str
    outcome: TaskOutcome
    handle: asyncio.Task | None = None
    runner: object | None = None  # TaskRunner while running


CARD_WAITS_S = 300.0  # a question on the strip that nobody answers closes itself as "Not sent."


class Agent(AgentControl):
    def __init__(
        self,
        platform: Platform,
        planner: Planner | None,
        *,
        router: IntentRouter | None = None,
        safety: SafetyGate | None = None,
        pointer: PointerModel | None = None,
        latency: LatencyRecorder | None = None,
        speech: SpeechSource | None = None,
        bus: EventBus | None = None,
        overlay: bool = False,
    ) -> None:
        self.platform = platform
        self.planner = planner
        self.router = router
        self.safety = safety
        self.pointer = pointer
        self.latency = latency
        self.speech = speech
        self.bus = bus or EventBus()
        self.overlay = overlay
        self._overlay_proc: object | None = None
        self.aloud: Callable[[], bool] = lambda: False  # answers are heard now, not shown
        self._clickable = False  # the overlay has buttons somebody listens to
        self._tasks: dict[str, _Task] = {}
        self._ids = itertools.count(1)
        self._background: list[asyncio.Task] = []
        self._started = False
        self._confirm = ""  # the risky action waiting for a yes, in words
        self._confirm_q = self.bus.subscribe(NeedsConfirmation)
        self._awaiting: object | None = None  # runner whose task ended with `ask`
        self._paused: object | None = None  # runner stopped because the user took over
        # Live mode: one runner for the whole session, so every request continues the same
        # conversation and the planner remembers what was asked and done before.
        self.conversation = False
        self._speaking = False
        self._session: object | None = None
        self._follower: object | None = None
        self.memory: object | None = None  # tezdive.brain.Memory, in live mode
        self.quick: Quick | None = None  # chooses single clicks, when there is a key for it
        self._glanced: tuple[float, AXSnapshot] | None = None  # the screen while they speak
        self._glancing: asyncio.Task | None = None
        self._tidy: asyncio.TimerHandle | None = None
        self._overheard: deque[tuple[float, str]] = deque(maxlen=3)
        self.overlay_idle_s = 60.0  # what a finished request left on the overlay goes after this
        self._session_used_ms = 0.0
        self.session_idle_s = 900.0  # after this long without a request, start afresh

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        await self.platform.start()
        warmups = [w for w in (self.planner, self.pointer) if w is not None and hasattr(w, "warm")]
        await asyncio.gather(*(w.warm() for w in warmups), return_exceptions=True)
        # subscribe before any task runs, so no event published right after start() is lost
        stop_q = self.bus.subscribe(StopRequested)
        self._background.append(asyncio.create_task(self._watch_stop(stop_q)))
        try:
            from .safety.override import HumanOverride  # owned by the safety workstream

            override = HumanOverride(self.platform, self.bus,
                                     close_watch=lambda: bool(getattr(self.safety, "counting", False)),
                                     speaking=lambda: self._speaking, ours=self._on_flower)
            self._background.append(asyncio.create_task(override.run()))
        except Exception as e:  # noqa: BLE001 - optional part; agent runs without it
            log.warning("human override not running: %s", e)
        if self.overlay:
            await self._start_overlay()
        if self.speech is not None:
            listen_q = self.bus.subscribe(SpeechFinal)
            timing_q = self.bus.subscribe(SpeechFinal, ActionStarted)
            self._background.append(asyncio.create_task(self.speech.run()))
            self._background.append(asyncio.create_task(self._listen(listen_q)))
            self._background.append(asyncio.create_task(self._time_speech_to_action(timing_q)))

    async def _start_overlay(self) -> None:
        """Start the on-screen overlay helper (optional: the agent runs without it)."""
        try:
            from .overlay.bridge import OverlayBridge, OverlayProcess

            proc = OverlayProcess(self.bus)
            await proc.start()
            hide = getattr(self.platform, "exclude_from_capture", None)
            if callable(hide) and proc.pid is not None:
                hide(proc.pid)  # the planner must never see our own pointer and captions
            self._overlay_proc = proc
            captions = os.environ.get("TEZDIVE_CAPTIONS", "1").lower() not in ("0", "false", "no", "off")
            card = self.conversation and os.environ.get("TEZDIVE_CARD", "1").lower() not in ("0", "false", "no", "off")
            self._background.append(
                asyncio.create_task(OverlayBridge(
                    self.bus, proc, captions=captions or card, live=self.conversation, aloud=lambda: self.aloud()).run()))
            self._clickable = self.conversation
        except Exception as e:  # noqa: BLE001 - optional part
            log.warning("overlay not running: %s", e)

    def _on_flower(self, x: float, y: float) -> bool:
        there = getattr(self._overlay_proc, "is_flower", None)
        return there is not None and there(x, y)

    async def clear_strip(self) -> None:
        """Take the overlay's buttons away before something is clicked beneath them."""
        clear = getattr(self._overlay_proc, "clear", None)
        if clear is not None:
            await clear()

    async def close(self) -> None:
        await self.stop()
        if self.quick is not None:
            await self.quick.close()
        if self._tidy is not None:
            self._tidy.cancel()
        if self._follower is not None:
            await self._follower.stop()  # type: ignore[attr-defined]
        for t in self._background:
            t.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)
        self._background.clear()
        if self._overlay_proc is not None:
            await self._overlay_proc.stop()  # type: ignore[attr-defined]
            self._overlay_proc = None
        await self.platform.stop()

    # ------------------------------------------------------------ AgentControl
    async def start_task(self, instruction: str) -> str:
        return await self._start(instruction)

    def overheard(self, text: str) -> None:
        """Said near the Mac, to somebody else as far as can be told. It costs nothing; the next
        request brings the last of it along, in case that refers to it."""
        self._overheard.append((now_ms(), text.strip()[:200]))

    def _told(self, text: str) -> None:
        """The user's own words, which a recipient on a countdown must come from."""
        heard = getattr(self.safety, "heard_from_user", None)
        if heard is not None:
            heard(text)

    async def _start(self, instruction: str, *, resume_with: object | None = None, draft: bool = False,
                     whole: bool = False) -> str:
        await self.start()
        self._told(instruction)
        if resume_with is None and self.conversation and self._session is not None:
            if now_ms() - self._session_used_ms <= self.session_idle_s * 1000:
                resume_with = self._session
            else:
                self._session = None
        self._awaiting = None
        if hasattr(self.safety, "answer_by_hand"):
            # live mode: the yes is spoken, or clicked when the strip is there to click on
            self.safety.answer_by_hand = not self.conversation or self._clickable
            if hasattr(self.safety, "seen"):
                self.safety.seen = self._clickable  # a countdown needs a ring somebody sees
            if self._clickable and hasattr(self.safety, "approve_timeout_s"):
                self.safety.approve_timeout_s = CARD_WAITS_S
        task_id = f"t{next(self._ids)}"
        outcome = TaskOutcome(task_id, "running", started_ms=now_ms())
        task = _Task(task_id, instruction, outcome)
        self._tasks[task_id] = task
        task.handle = asyncio.create_task(self._run(task, resume_with=resume_with, draft=draft, whole=whole))
        self.bus.publish(TaskStatus(task_id, "running", instruction))
        return task_id

    async def wait(self, task_id: str, timeout_s: float | None = None) -> TaskOutcome:
        task = self._tasks[task_id]
        deadline = None if timeout_s is None else now_ms() + timeout_s * 1000
        while task.handle is not None and not task.handle.done() and not self._needs_yes():
            left = 0.1 if deadline is None else min(0.1, (deadline - now_ms()) / 1000)
            if left <= 0:
                break
            await asyncio.wait({task.handle}, timeout=left)
        return self.status(task_id)

    def status(self, task_id: str) -> TaskOutcome:
        """A task that waits for a yes to something risky reports needs_input, so whoever
        started it (a terminal, another agent) can ask, and answer with steer()."""
        out = self._tasks[task_id].outcome
        if out.state == "running" and (what := self._needs_yes()):
            return replace(out, state="needs_input", message=f"OK to {what}? (yes or no)")
        return out

    def _needs_yes(self) -> str:
        while not self._confirm_q.empty():
            self._confirm = self._confirm_q.get_nowait().preview
        return (self._confirm or "go on") if getattr(self.safety, "needs_yes", False) else ""

    async def steer(self, text: str) -> None:
        if text.strip().lower().strip(".!") in _STOP_WORDS:
            await self.stop()
            return
        if not self.conversation and self._needs_yes():  # (live mode has its own spoken yes and no)
            question = getattr(self.safety, "question", None)
            means = question.answer(text) if question is not None else ""
            if means == "yes":
                self.safety.approve()  # type: ignore[union-attr]
            if means in ("yes", "unclear"):  # (a bare yes that came too late: it stays waiting)
                return
            self.safety.cancel()  # type: ignore[union-attr]
            if len(text.split()) == 1:
                return  # just "no": the planner is told it was declined
        self._told(text)
        running = self._running()
        if running is not None and (runner := await self._runner_of(running)) is not None:
            await runner.steer(text)  # type: ignore[attr-defined]
            return
        if self._awaiting is not None:  # answer to the agent's `ask`: keep the context
            await self._start(text, resume_with=self._awaiting)
        else:
            await self.start_task(text)

    async def add(self, text: str) -> None:
        """Add to what the running task is doing without interrupting it (see TaskRunner.add).
        With nothing running, it is simply a new request."""
        running = self._running()
        if running is not None:
            runner = await self._runner_of(running)
            if runner is not None and hasattr(runner, "add") and await runner.add(text):
                self._told(text)
                return
        await self.steer(text)

    async def beside(self, actions: list[Action]) -> None:
        """Do these at once, whatever else is running: for what touches no window (the sound)."""
        for action in actions:
            self.bus.publish(ActionStarted(action))
            self.bus.publish(ActionFinished(action, await self.platform.perform(action, None)))

    async def draft(self, text: str, *, correction: bool = False, whole: bool = False) -> bool:
        """The words of a request that is still being spoken. Only what is harmless is done
        about them until close_draft() (see TaskRunner.draft)."""
        running = self._running()
        if running is None:
            await self._start(text, draft=True, whole=whole)
            return True
        runner = await self._runner_of(running)
        return runner is not None and hasattr(runner, "draft") and runner.draft(text, correction=correction, whole=whole)

    def glance(self, text: str) -> None:
        """The words of a request so far: the quick look begins with them, to be done when they end."""
        if self.quick is not None and self.quick.on and (self._glancing is None or self._glancing.done()):
            self._glancing = asyncio.create_task(self._glance(text))

    async def _glance(self, text: str) -> None:
        try:
            self.quick.hear(text, await self._screen_now())  # type: ignore[union-attr]
        except Exception as e:  # noqa: BLE001 - it is asked again at the end
            log.debug("no glance: %s", e)

    async def _screen_now(self) -> AXSnapshot:
        """Read at most twice a second while they speak."""
        if self._glanced is None or now_ms() - self._glanced[0] > 500:
            self._glanced = now_ms(), await self.platform.read_tree()
        return self._glanced[1]

    async def one_click(self, text: str, whole: bool = True) -> bool:
        """These words ask for one click on something that is on the screen now, or for a few steps of clicking
        and opening: that is done without the planner, so it need not be asked. `whole`: they may be all of
        it; if not, it is enough that they still can come to that."""
        try:
            if self.router is not None and russian.place_name(text) is not None:
                found = self.router.route(text, await self._screen_now())
                if found.rule == "go_to_program" or found.actions and found.actions[0].kind == ActionKind.CLICK:
                    return True
            if self.quick is None or not self.quick.on:
                return False
            if not whole:
                return not self.quick.plainly_not(text, here=True)
            answer = await self.quick.look(text, await self._screen_now())
            return answer is not None and answer.step is not None and answer.step.kind != "finished"
        except Exception:  # noqa: BLE001 - then the planner is asked, as for anything else
            return False

    async def sure_at_a_pause(self, text: str) -> bool:
        """The quick look is sure what these words begin with, a click or something brought to the front, and it
        is nothing that sends, deletes or pays: that can be done at their first pause. If they go on, what
        they add is the next step."""
        if self.quick is None or not self.quick.on:
            return False
        try:
            snap = await self._screen_now()
            answer = await self.quick.look(text, snap)
            step = answer.step if answer is not None else None
            if step is not None and step.kind == "click":
                action = Action(ActionKind.CLICK, target=Target(element=step.element))
            elif step is not None and step.kind == "open" and (opened := parse_line(step.line)) is not None:
                action = opened
            else:
                return False
            risk = getattr(self.safety, "risk", None)
            return risk is None or risk(action, snap) in (Risk.SAFE, Risk.NORMAL)
        except Exception:  # noqa: BLE001 - then it waits for the end, as anything else does
            return False

    async def close_draft(self, text: str) -> bool:
        """They have finished that step. False: nobody was working on it, so it is a new request."""
        self._told(text)
        running = self._running()
        runner = await self._runner_of(running) if running is not None else None
        return runner is not None and hasattr(runner, "close_draft") and runner.close_draft(text)

    def idle(self) -> bool:
        """The running task has done all that was asked, and only waits for what is being said."""
        t = self._running()
        return t is not None and bool(getattr(t.runner, "idle", False))

    def at_rest(self) -> bool:
        """The running task is an "until I stop" session waiting for a canvas or for words:
        what the user says now is simply the next thing for it, not something to queue."""
        t = self._running()
        return t is not None and bool(getattr(t.runner, "resting", False))

    async def signal(self, ev: object) -> bool:
        """A canvas page signalled (CanvasSignal): a turn for the running task, which takes a
        screenshot now. False when nothing is running to hear it."""
        running = self._running()
        runner = await self._runner_of(running) if running is not None else None
        return runner is not None and hasattr(runner, "signal") and await runner.signal(ev)  # type: ignore[attr-defined]

    def set_speaking(self, on: bool) -> None:
        """While the user speaks, a task waits for their words instead of ending."""
        self._speaking = on
        if on and self._session is not None and hasattr(self._session, "heard_ms"):
            self._session.heard_ms = now_ms()
        if self._session is not None and getattr(self._session, "user_speaking", on) != on:
            self._session.user_speaking = on  # type: ignore[attr-defined]

    async def _runner_of(self, running: _Task) -> object | None:
        """The runner of a task. The task may have been created an instant ago and not have one
        yet (two steps of one sentence arriving together). Starting a second task then would put
        two tasks on the session's one runner: wait for the first to be under way."""
        for _ in range(200):
            runner = running.runner
            if (runner is not None and getattr(runner, "running", True)) or running.outcome.state != "running":
                break
            await asyncio.sleep(0.01)
        return running.runner if running.outcome.state == "running" else None

    async def dismiss(self) -> None:
        """Take everything of ours off the overlay (drawings, name tags, canvas, a teaching
        outline). A task that was only putting things there is finished, not cut off."""
        if self._follower is not None:
            await self._follower.stop()  # type: ignore[attr-defined]
            self._follower.items.drop()  # type: ignore[attr-defined]
        for t in list(self._tasks.values()):
            runner = t.runner
            if t.outcome.state == "running" and getattr(runner, "on_overlay", False):
                await runner.stop("Okay, cleared.", state="done")  # type: ignore[union-attr]
        self.bus.publish(Drawing("clear"))

    def _tidy_later(self) -> None:
        """Nothing new asked for a while after a task: what it put on the overlay has been seen.
        Things marked to stay, and name tags on a face that is still there, are left."""
        if self._tidy is not None:
            self._tidy.cancel()
        self._tidy = asyncio.get_running_loop().call_later(self.overlay_idle_s, self._tidy_now)

    def _tidy_now(self) -> None:
        follower = self._follower
        if follower is None or self.running_instruction():
            return
        for item in follower.items.left_over(""):  # type: ignore[attr-defined]
            name = item.removeprefix("canvas:")
            if name in follower.attached:  # type: ignore[attr-defined]
                continue
            self.bus.publish(Drawing("canvas_clear" if item != name else "clear", name))
            follower.items.drop(item)  # type: ignore[attr-defined]

    async def stop(self, task_id: str | None = None) -> None:
        targets = [self._tasks[task_id]] if task_id else list(self._tasks.values())
        for t in targets:
            if t.outcome.state != "running":
                continue
            if t.runner is not None and hasattr(t.runner, "stop"):
                await t.runner.stop()  # type: ignore[attr-defined]
            if t.handle is not None and not t.handle.done():
                t.handle.cancel()
                await asyncio.gather(t.handle, return_exceptions=True)
            if t.outcome.state == "running":
                t.outcome.state = "stopped"
                t.outcome.message = t.outcome.message or "stopped"
                t.outcome.finished_ms = now_ms()

    def running_instruction(self) -> str:
        """What the running task was asked to do, or "" when nothing is running."""
        t = self._running()
        if t is None:
            return ""
        # a resumed task's own instruction is just "continue": report the original request
        return getattr(t.runner, "_task_text", "") or t.instruction

    async def resume(self, note: str = "continue") -> str | None:
        """Carry on with the task that paused when the user took over. Returns the new task id,
        or None when there is nothing to resume."""
        runner, self._paused = self._paused, None
        if runner is None or self._running() is not None:
            return None
        return await self._start(note, resume_with=runner)

    async def observe(self) -> str:
        await self.start()
        snap = await self.platform.read_tree()
        try:
            from .decide.prompt import render_snapshot  # owned by the decide workstream

            return render_snapshot(snap)
        except Exception:  # noqa: BLE001 - fall back to a plain listing
            lines = [f"{snap.app} — {snap.window}"]
            for el in snap.elements.values():
                lines.append(f"#{el.id} {el.role} {el.name!r}" + (f" value={el.value!r}" if el.value else ""))
            return "\n".join(lines)

    # ------------------------------------------------------------ internals
    def _running(self) -> _Task | None:
        for t in reversed(list(self._tasks.values())):
            if t.outcome.state == "running":
                return t
        return None

    @property
    def follower(self):
        """Keeps drawings attached to faces that move; one for the agent's whole life."""
        if self._follower is None:
            from .decide.follow import FaceFollower

            self._follower = FaceFollower(self.platform, self.bus)
        return self._follower

    def _make_runner(self):
        from .decide.runner import TaskRunner  # owned by the decide workstream

        # One image pixel per screen point, so a point the planner reads off a
        # screenshot is directly an @x,y target. Capped at the size vision APIs keep unscaled;
        # on wider screens the runner tells the planner the factor.
        width = self.platform.screen_size()[0]
        if self.pointer is None:
            width = min(width, 1568)
        return TaskRunner(
            self.platform,
            self.planner,  # type: ignore[arg-type]
            safety=self.safety,
            pointer=self.pointer,
            latency=self.latency,
            bus=self.bus,
            router=self.router,
            frame_max_width=int(width) or 1280,
            conversation=self.conversation,
            max_history_turns=60 if self.conversation else 12,
            lead_ms=speed_lead_ms(),
            follower=self.follower,
            memory=self.memory,
            quick=self.quick,
        )

    async def _run(self, task: _Task, *, resume_with: object | None = None, draft: bool = False, whole: bool = False) -> None:
        out = task.outcome
        try:
            if self.planner is None:
                if not await self._try_router(task):
                    out.state, out.message = "failed", "no planner configured (set TEZDIVE_PLANNER)"
                return
            runner = resume_with or self._make_runner()
            task.runner = runner
            runner.overheard = [t for at, t in self._overheard if now_ms() - at < 60_000]  # type: ignore[attr-defined]
            self._overheard.clear()
            if self._glanced is not None:
                runner.glanced = self._glanced[1]  # type: ignore[attr-defined]
            if self.conversation:
                self._session, self._session_used_ms = runner, now_ms()
                self.set_speaking(self._speaking)
            result: TaskOutcome = await runner.run(  # type: ignore[attr-defined]
                task.instruction, task.id, resume=resume_with is not None, **({"draft": True, "whole": whole} if draft else {})
            )
            out.state, out.message, out.steps = result.state, result.message, result.steps
            if result.state == "needs_input":
                self._awaiting = runner  # the answer continues this conversation
            # the human's own input pauses a task; resume() picks the conversation up again
            self._paused = runner if (
                result.state == "stopped" and "user took over" in result.message) else None
            self._learn_from(task, runner, result)
        except asyncio.CancelledError:
            out.state = "stopped"
            raise
        except Exception as e:
            log.exception("task %s failed", task.id)
            out.state, out.message = "failed", f"{type(e).__name__}: {e}"
        finally:
            task.runner = self._glanced = None
            out.finished_ms = now_ms()
            self.bus.publish(TaskStatus(task.id, out.state, out.message))
            self._tidy_later()

    def _learn_from(self, task: _Task, runner: object, result: TaskOutcome) -> None:
        """Think the task over afterwards, in the background. Only long work, or work that failed, teaches
        anything (each time costs as much as several requests), and a task the user stopped says little."""
        if self.memory is None or self.planner is None or result.state not in ("done", "failed") \
                or result.steps < (12 if result.state == "done" else 5):
            return
        from .brain.reflect import reflect

        steps = [m.text for m in getattr(runner, "messages", [])[-24:] if m.role == "assistant"]
        request = "; ".join(getattr(runner, "_asked", None) or [task.instruction])

        async def run() -> None:
            try:
                saved = await reflect(self.planner, self.memory, request, steps,  # type: ignore[arg-type]
                                      f"{result.state}: {result.message}")
                if saved:
                    log.info("learned: %s", "; ".join(saved))
            except Exception as e:  # noqa: BLE001 - learning is an extra
                log.debug("reflection failed: %s", e)

        self._background.append(asyncio.create_task(run()))

    async def _try_router(self, task: _Task) -> bool:
        """Run simple commands directly. Returns True if the router handled the task."""
        if self.router is None:
            return False
        snap = await self.platform.read_tree()
        t0 = now_ms()
        routed = self.router.route(task.instruction, snap)
        if not routed.actions:
            return False
        out = task.outcome
        for i, action in enumerate(routed.actions):
            action.id = action.id or f"{task.id}.r{i}"
            if self.safety is not None:
                decision = self.safety.assess(action, snap)
                if decision.risk == Risk.BLOCKED:
                    out.state, out.message = "failed", f"blocked: {decision.reason}"
                    return True
                if decision.risk == Risk.CONFIRM and not await self.safety.confirm(action, decision):
                    out.state, out.message = "stopped", "not confirmed"
                    return True
            if action.kind in (ActionKind.SAY, ActionKind.DONE, ActionKind.ASK, ActionKind.WAIT):
                continue
            self.bus.publish(ActionStarted(action))
            result = await self.platform.perform(action, snap)
            self.bus.publish(ActionFinished(action, result))
            if i == 0 and self.latency is not None:
                self.latency.mark("router_to_first_action", result.finished_ms - t0, rule=routed.rule)
            if not result.ok:
                out.state, out.message = "failed", result.error
                return True
            out.steps += 1
        out.state, out.message = "done", f"ran directly ({routed.rule})"
        return True

    async def _listen(self, q: asyncio.Queue) -> None:
        while True:
            ev: SpeechFinal = await q.get()
            text = ev.text.strip()
            if not text:
                continue
            if self._running() is not None:
                await self.steer(text)
            else:
                await self.start_task(text)

    async def _time_speech_to_action(self, q: asyncio.Queue) -> None:
        """End of speech -> first action started."""
        pending: float | None = None
        while True:
            ev = await q.get()
            if isinstance(ev, SpeechFinal):
                pending = ev.speech_end_ms or ev.at_ms
            elif (
                pending is not None
                and self.latency is not None
                and ev.action.kind not in (ActionKind.SAY, ActionKind.WAIT)
            ):
                self.latency.mark("speech_to_first_action", ev.at_ms - pending)
                pending = None

    async def _watch_stop(self, q: asyncio.Queue) -> None:
        while True:
            await q.get()
            await self.stop()


# ------------------------------------------------------------------ factory


NO_PLANNER = ("none", "off", "no")  # only simple commands, even when TEZDIVE_PLANNER is set

# How long the pointer is shown on a target before acting.
SPEEDS = {"fast": 0.0, "balanced": 0.0, "deliberate": 450.0}


def speed_lead_ms() -> float:
    """TEZDIVE_SPEED (fast | balanced | deliberate), or TEZDIVE_OVERLAY_LEAD_MS for an exact value."""
    exact = os.environ.get("TEZDIVE_OVERLAY_LEAD_MS", "")
    if exact.replace(".", "", 1).isdigit():
        return float(exact)
    return SPEEDS.get(os.environ.get("TEZDIVE_SPEED", "balanced").lower(), 0.0)


def build_platform(name: str = "auto") -> Platform:
    """The Mac, or a stand-in for tests: auto, macos or fake."""
    if name == "auto":
        name = "macos" if sys.platform == "darwin" else "fake"
    if name == "macos":
        from .platforms.macos import MacPlatform

        return MacPlatform()
    if name == "fake":
        from .platforms.fake import FakePlatform

        return FakePlatform()
    raise ValueError(f"unknown platform {name!r}: use auto, macos or fake")


def build_agent(
    platform: str = "auto",
    planner: str | None = None,
    latency_log: str | None = None,
    overlay: bool | None = None,
) -> Agent:
    """Build a fully wired agent from config. Every optional part degrades gracefully."""
    if platform == "auto":  # an explicit argument wins over the environment
        platform = os.environ.get("TEZDIVE_PLATFORM", "auto")
    plat = build_platform(platform)
    bus = EventBus()

    spec = planner or os.environ.get("TEZDIVE_PLANNER")
    plan = None
    if spec and spec.strip().lower() in NO_PLANNER:
        spec = None  # only simple commands
    if spec:
        from .decide.planners import make_planner

        plan = make_planner(spec)

    router = None
    try:
        from .decide.router import RuleRouter

        router = RuleRouter(platform_name=plat.name)
    except Exception as e:  # noqa: BLE001 - optional part; agent runs without it
        log.warning("intent router unavailable: %s", e)

    latency = None
    try:
        from .metrics.log import LatencyLog

        latency = LatencyLog(latency_log or os.environ.get("TEZDIVE_LATENCY_LOG"))
    except Exception as e:  # noqa: BLE001 - optional part; agent runs without it
        log.warning("latency log unavailable: %s", e)

    safety = None
    try:
        from .safety.gate import RuleSafetyGate

        safety = RuleSafetyGate(bus=bus, mode=os.environ.get("TEZDIVE_CONFIRM_MODE", "approve"))
    except Exception as e:  # noqa: BLE001 - optional part; agent runs without it
        log.warning("safety gate unavailable: %s", e)

    if overlay is None:
        overlay = os.environ.get("TEZDIVE_OVERLAY", "").lower() in ("1", "true", "yes", "on")
    return Agent(
        plat, plan, router=router, safety=safety, latency=latency, bus=bus,
        overlay=bool(overlay) and plat.name == "macos",
    )

