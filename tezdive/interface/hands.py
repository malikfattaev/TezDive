"""Eyes and hands without a brain: the low-level MCP tools (screen, screenshot, act, find,
confirm), for a coding agent that plans by itself (Claude Code on the owner's Claude plan).
No planner and no API key are needed.

Every `act` line runs through the same path as a planner's line (`TaskRunner._execute`): the
stale-id check, the pointer model for "described" targets, the safety gate, perform, settle,
and the ActionStarted/ActionFinished events the overlay draws its pointer and outline from.

Safety, as for `tezdive run` and do_task over MCP: the gate is put in "approve" mode, so a risky
action (send, pay, delete, post, passwords) waits for an explicit `approve()`. `act` returns
`needs_input` with the full description and a confirm id; `confirm(id, yes)` answers it. The
person's own mouse or keys stop an act, except while a yes is awaited (they may be typing it).

This module reaches into TaskRunner's private helpers on purpose, so there is one execution path
(docs/REQUESTS.md asks the decide workstream for a public one). tests/interface/test_hands.py
pins the behaviour against FakePlatform.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ..core.events import NeedsConfirmation, StopRequested, TaskStatus, UserInterrupted
from ..core.platform import diff_snapshots
from ..core.protocol import CanvasBlocks, ParseError, parse_line
from ..core.types import ActionKind, AXSnapshot, Frame, now_ms

log = logging.getLogger(__name__)

MAX_LINES = 20
CONFIRM_WAIT_S = 600.0  # how long a risky action waits for the user's answer, then is dropped
_NOT_HERE = {
    ActionKind.ASK: "ask: talk to your user yourself, in the conversation",
    ActionKind.DONE: "done: just tell your user you are finished",
    ActionKind.REMEMBER: "remember: there is no TezDive memory in this mode",
    ActionKind.FORGET: "forget: there is no TezDive memory in this mode",
    ActionKind.IGNORE: "ignore: nothing to ignore here",
}


@dataclass
class _Job:
    id: str
    started_ms: float  # the person's input from before this is not a takeover
    lines: list[str]
    task: asyncio.Task = field(default=None)  # type: ignore[assignment]
    results: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    state: str = "done"
    stopped_by: str = ""  # why it was cut off (the user took over, stop())
    confirm_id: str = ""  # the question waiting for confirm(), if any
    asked: NeedsConfirmation | None = None


class Hands:
    """`get_agent` returns the built `tezdive.agent.Agent` (platform, safety, bus, pointer...)."""

    def __init__(self, get_agent: Callable[[], Awaitable[Any]], *, max_lines: int = MAX_LINES,
                 confirm_wait_s: float = CONFIRM_WAIT_S, poll_s: float = 0.05) -> None:
        self._get_agent = get_agent
        self.max_lines = max_lines
        self.confirm_wait_s = confirm_wait_s
        self.poll_s = poll_s
        self._agent: Any = None
        self._runner: Any = None
        self._seen: AXSnapshot | None = None  # what the coding agent last saw (diff base)
        self._job: _Job | None = None
        self._n = 0
        self._last_frame: Frame | None = None
        self._lock = asyncio.Lock()
        self._input_q: asyncio.Queue[Any] | None = None
        self._ask_q: asyncio.Queue[Any] | None = None

    @property
    def busy(self) -> bool:
        """An act is running or waits for confirm()."""
        return self._job is not None and not self._job.task.done()

    # ------------------------------------------------------------ setup
    async def _ready(self) -> Any:
        if self._runner is not None:
            return self._runner
        agent = await self._get_agent()
        await agent.start()  # platform, the human-override watcher, the overlay when it is on
        from ..agent import speed_lead_ms
        from ..decide.runner import TaskRunner

        width = int(agent.platform.screen_size()[0]) or 1280
        self._runner = TaskRunner(
            agent.platform, agent.planner, safety=agent.safety, pointer=agent.pointer,
            latency=agent.latency, bus=agent.bus, frame_max_width=min(width, 1568),
            lead_ms=speed_lead_ms(), follower=agent.follower,
        )
        self._input_q = agent.bus.subscribe(UserInterrupted, StopRequested)
        self._ask_q = agent.bus.subscribe(NeedsConfirmation)
        self._agent = agent
        return self._runner

    def _explicit_yes(self) -> None:
        """MCP keeps the explicit yes: never a countdown or a pause that runs out into acting."""
        gate = self._agent.safety
        if getattr(gate, "mode", "approve") != "approve":
            gate.mode = "approve"
        if hasattr(gate, "answer_by_hand"):
            gate.answer_by_hand = True  # the yes is typed in the terminal: that typing is no refusal
        if getattr(gate, "approve_timeout_s", self.confirm_wait_s) < self.confirm_wait_s:
            gate.approve_timeout_s = self.confirm_wait_s

    # ------------------------------------------------------------ eyes
    async def screen(self) -> str:
        runner = await self._ready()
        from ..decide.prompt import render_snapshot

        snap = await runner._read()
        self._seen = snap
        return render_snapshot(snap, budget_tokens=runner.tree_budget_tokens, screen=runner._screen())

    async def screenshot(self, max_width: int = 1280) -> tuple[str, bytes]:
        await self._ready()
        width = min(max(int(max_width or 1280), 320), 1568)
        platform = self._agent.platform
        frame = await platform.capture_for("mcp", max_width=width, min_change=0.0)
        if frame is None:  # (a backend without per-reader tracking: unchanged means the last one)
            frame = self._last_frame
        if frame is None:
            raise ValueError("no screenshot available: check Screen Recording permission for the app "
                             "that runs this MCP server (your terminal)")
        self._last_frame = frame
        text = (f"Whole screen, {frame.width}x{frame.height} px. Screen points = pixels x {frame.scale:.3f}: "
                f"to click what you see at pixel (px, py) use click @<px*{frame.scale:.3f}>,<py*{frame.scale:.3f}>. "
                "Prefer #ids from screen() whenever the element is listed there.")
        return text, frame.png

    async def find(self, text: str, limit: int = 8) -> dict[str, Any]:
        text = text.strip()
        if not text:
            raise ValueError("text is empty: say what to look for")
        await self._ready()
        found = await self._agent.platform.find_text(text, limit=max(1, min(int(limit or 8), 30)))
        out: dict[str, Any] = {"query": text, "matches": found}
        if not found:
            out["next"] = "Nothing in the front window contains that. Try a shorter word, scroll, or screen()."
        return out

    # ------------------------------------------------------------ hands
    def parse(self, text: str) -> list[str]:
        """The lines of `text` as protocol lines (canvas blocks folded into one). ValueError
        names the first line that does not parse; nothing runs then."""
        blocks = CanvasBlocks()
        lines: list[str] = []
        for raw in text.splitlines():
            lines += blocks.feed(raw)
        lines += blocks.flush()
        out: list[str] = []
        for line in lines:
            try:
                action = parse_line(line)
            except ParseError as e:
                raise ValueError(f"nothing was run: {e}") from None
            if action is None:
                continue
            if action.kind in _NOT_HERE:
                raise ValueError(f"nothing was run: {_NOT_HERE[action.kind]} ({line.strip()})")
            out.append(line.strip())
        if not out:
            raise ValueError('no command given: e.g. click #e12, type "hello" into #e3, key cmd+n')
        if len(out) > self.max_lines:
            raise ValueError(f"nothing was run: at most {self.max_lines} lines per act; look at the "
                             "screen between steps")
        return out

    async def act(self, text: str) -> dict[str, Any]:
        async with self._lock:
            if self._job is not None and not self._job.task.done():
                raise ValueError(
                    f"act {self._job.id} is still waiting ({self._job.confirm_id or 'running'}): answer it "
                    "with confirm(id, yes) after asking your user, or stop() it, before acting again")
            lines = self.parse(text)
            runner = await self._ready()
            if self._agent.safety is None:
                raise ValueError("TezDive's safety gate is not available in this install, so it will not act")
            busy = getattr(self._agent, "running_instruction", lambda: "")()
            if busy:
                raise ValueError(f"a do_task is running ({busy!r}): stop() it or wait for it first")
            self._explicit_yes()
            self._n += 1
            job_id = f"m{self._n}"
            runner._reset(job_id)
            for q in (self._input_q, self._ask_q):
                while q is not None and not q.empty():
                    q.get_nowait()  # left over from before this act
            job = _Job(job_id, now_ms(), lines)
            job.task = asyncio.create_task(self._run(job, runner))
            self._job = job
        return await self._wait(job)

    async def _run(self, job: _Job, runner: Any) -> None:
        bus = self._agent.bus
        bus.publish(TaskStatus(job.id, "running", "; ".join(job.lines)[:200]))
        try:
            for i, line in enumerate(job.lines):
                action = parse_line(line)
                assert action is not None
                action.id = runner._take_id()
                ex = await runner._execute(action)
                job.results.append(ex.note or (f"ok: {line}" if ex.ok else f"FAILED: {line}"))
                if ex.final is not None and ex.final[0] != "done":
                    job.state = "declined" if ex.final[0] == "stopped" else ex.final[0]
                    if ex.final[1]:
                        job.results.append(ex.final[1])
                elif ex.ok:
                    continue
                elif ex.note.startswith("DECLINED"):
                    job.state = "declined"
                else:
                    job.state = "failed"
                job.skipped = job.lines[i + 1:]
                break
        except asyncio.CancelledError:
            job.state = "stopped"
            raise
        finally:
            with contextlib.suppress(Exception):
                runner._spans.end_all()
            bus.publish(TaskStatus(job.id, job.state, job.stopped_by or "; ".join(job.results)[-200:]))

    async def _wait(self, job: _Job) -> dict[str, Any]:
        gate = self._agent.safety
        while not job.task.done():
            if getattr(gate, "needs_yes", False):
                return self._needs_input(job)
            why = self._taken_over(job)
            if why:
                job.stopped_by = why
                job.task.cancel()
                break
            await asyncio.wait({job.task}, timeout=self.poll_s)
        with contextlib.suppress(asyncio.CancelledError):
            await job.task
        return await self._report(job)

    def _taken_over(self, job: _Job) -> str:
        """The person moved the mouse or pressed a key (or pressed Escape twice): their input wins."""
        q = self._input_q
        while q is not None and not q.empty():
            ev = q.get_nowait()
            if ev.at_ms < job.started_ms:
                continue
            if isinstance(ev, StopRequested):
                return f"stopped ({ev.reason})"
            if ev.kind == "voice" or getattr(self._runner, "_teaching", False):
                continue  # (a `show` step waits for exactly their input)
            if getattr(self._agent.safety, "needs_yes", False):
                continue  # they are typing the answer
            return "the user took over (moved the mouse or pressed a key)"
        return ""

    def _needs_input(self, job: _Job) -> dict[str, Any]:
        q = self._ask_q
        while q is not None and not q.empty():
            job.asked = q.get_nowait()
        ask = job.asked
        cid = f"c{ask.id}" if ask is not None else (job.confirm_id or f"c{job.id}")
        job.confirm_id = cid
        out: dict[str, Any] = {"act": job.id, "state": "needs_input", "confirm_id": cid}
        if ask is not None:
            out["action"] = ask.preview
            out["description"] = describe_card(ask.card, ask.preview)
            line = ask.action.raw
            if line:
                out["line"] = line
        out["done_so_far"] = list(job.results)
        out["next"] = (
            "STOP. Show your user the 'description' and ask whether to do exactly this. "
            f"Only if THEY say yes, call confirm(confirm_id={cid!r}, yes=true); if they say no or anything "
            f"else, confirm(confirm_id={cid!r}, yes=false). Never answer it yourself. It expires after "
            f"{self.confirm_wait_s:.0f} s."
        )
        return out

    async def confirm(self, confirm_id: str, yes: bool) -> dict[str, Any]:
        job = self._job
        gate = self._agent.safety if self._agent is not None else None
        if job is None or job.task.done() or not getattr(gate, "needs_yes", False) \
                or confirm_id.strip() != job.confirm_id:
            raise ValueError(
                f"no confirmation {confirm_id!r} is waiting (answered, expired, stopped, or the screen "
                "changed). Call screen() and act again if your user still wants it.")
        job.started_ms = now_ms()  # their typing of the answer was not a takeover
        while self._input_q is not None and not self._input_q.empty():
            self._input_q.get_nowait()
        if yes:
            gate.approve()
        else:
            gate.cancel()
        job.confirm_id, job.asked = "", None
        return await self._wait(job)

    async def stop(self) -> bool:
        job = self._job
        if job is None or job.task.done():
            return False
        job.stopped_by = "stopped by stop()"
        gate = self._agent.safety
        if getattr(gate, "pending", False):
            gate.cancel()
        job.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await job.task
        return True

    async def _report(self, job: _Job) -> dict[str, Any]:
        runner = self._runner
        from ..decide.prompt import render_diff, render_snapshot

        state = "stopped" if job.stopped_by else job.state
        out: dict[str, Any] = {"act": job.id, "state": state, "results": list(job.results)}
        if job.stopped_by:
            out["stopped"] = job.stopped_by
            ran = len(job.results)
            out["not_run"] = job.lines[ran:]
        elif job.skipped:
            out["not_run"] = list(job.skipped)
        try:
            now = runner._latest if runner._latest is not None else await runner._read()
            before, self._seen = self._seen, now
            screen = runner._screen()
            if before is None:
                out["screen"] = render_snapshot(now, budget_tokens=runner.tree_budget_tokens, screen=screen)
            else:
                out["screen"] = render_diff(diff_snapshots(before, now), now,
                                            budget_tokens=runner.diff_budget_tokens, screen=screen)
        except Exception as e:  # noqa: BLE001 - what was done still counts
            out["screen"] = f"(could not read the screen: {type(e).__name__}: {e})"
        out["next"] = _next(state)
        return out


def describe_card(card: dict[str, Any], preview: str) -> str:
    """The confirmation card in words: "Send this email? To: ... | Subject: ... (Click 'Send' in Mail)"."""
    title = str(card.get("title") or "")
    rows = [f"{k}: {v}" for k, v in (card.get("rows") or []) if v]
    parts = [p for p in (title, " | ".join(rows)) if p]
    return " ".join(parts) + (f" ({preview})" if preview else "") if parts else preview


def _next(state: str) -> str:
    if state == "done":
        return "Check 'screen' (the changes) before the next step. Call screenshot() only if the text is not enough."
    if state == "failed":
        return "The last result says why. Call screen() for fresh #ids, then try a different step."
    if state == "declined":
        return "Your user said no: do not retry it. Ask them what they want instead."
    if state == "stopped":
        return ("The person at the computer took over or it was stopped. Do not continue until your user "
                "tells you to; call screen() first when they do.")
    return ""
