"""Run an eval suite and report success rate and time together.

    tezdive eval --planner anthropic:claude-sonnet-5-5 --repeat 3 --out results.jsonl

One JSON line per run goes to --out; a table per task and a total are printed. A run the human
interrupted (mouse or keyboard) is reported as "interrupted" and left out of the rates.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import statistics
import tempfile
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from .mac_tasks import EvalTask, select

CHECK_WAIT_S = 6.0  # how long a check may keep polling for the expected result


@dataclass
class RunResult:
    task: str
    planner: str
    passed: bool
    state: str  # the agent's own outcome: done / failed / stopped / needs_input / timeout
    seconds: float
    turns: int = 0
    actions: int = 0
    tokens: dict[str, int] = field(default_factory=dict)
    detail: str = ""
    message: str = ""
    interrupted: bool = False


def _read_trace(path: str) -> tuple[int, int, dict[str, int]]:
    turns = actions = 0
    tokens: dict[str, int] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                rec = json.loads(line)
                turns += 1
                actions += int(rec.get("actions") or 0)
                for k, v in (rec.get("usage") or {}).items():
                    tokens[k] = tokens.get(k, 0) + int(v or 0)
    except (OSError, ValueError):
        pass
    return turns, actions, tokens


def _append(path: str, r: RunResult) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(r)) + "\n")


async def run_one(
    agent: Any, task: EvalTask, planner: str, timeout_s: float, trace_dir: str | None = None
) -> RunResult:
    instruction = await task.setup() or task.instruction
    keep = bool(trace_dir)
    if trace_dir:
        os.makedirs(trace_dir, exist_ok=True)
        trace = os.path.join(trace_dir, f"{task.id}-{int(time.time())}.trace.jsonl")
    else:
        fd, trace = tempfile.mkstemp(prefix="tezdive-eval-", suffix=".trace.jsonl")
        os.close(fd)
    os.environ["TEZDIVE_TRACE"] = trace  # read by the TaskRunner made for this task
    t0 = time.perf_counter()
    try:
        task_id = await agent.start_task(instruction)
        outcome = await agent.wait(task_id, timeout_s)
        state, message = outcome.state, outcome.message or ""
        if state == "running":
            await agent.stop(task_id)
            state, message = "timeout", f"not finished after {timeout_s:.0f}s"
        seconds = time.perf_counter() - t0
        turns, actions, tokens = _read_trace(trace)
    finally:
        os.environ.pop("TEZDIVE_TRACE", None)
        if not keep:
            with contextlib.suppress(OSError):
                os.unlink(trace)
    interrupted = state == "stopped" and "user took over" in message
    passed, detail = False, ""
    if not interrupted:
        # Pages load and files appear a moment after the agent says done: poll, don't sleep.
        deadline = time.perf_counter() + CHECK_WAIT_S
        while True:
            try:
                passed, detail = await task.check(agent.platform)
            except Exception as e:  # noqa: BLE001 - a broken check is a failed run, with the reason
                detail = f"check error: {type(e).__name__}: {e}"
            if passed or time.perf_counter() >= deadline:
                break
            await asyncio.sleep(0.5)
    return RunResult(task.id, planner, passed, state, round(seconds, 2), turns, actions, tokens,
                     detail, message[:200], interrupted)


async def run_suite(
    planner: str,
    *,
    only: str | None = None,
    repeat: int = 1,
    timeout_s: float = 120.0,
    out: str | None = None,
    platform: str = "auto",
    trace_dir: str | None = None,
    echo: Any = print,
) -> list[RunResult]:
    from ..agent import build_agent

    tasks = select(only)
    if not tasks:
        raise ValueError(f"no eval task matches {only!r}")
    agent = build_agent(platform=platform, planner=planner)
    await agent.start()
    results: list[RunResult] = []
    try:
        for task in tasks:
            for i in range(repeat):
                r = await run_one(agent, task, planner, timeout_s, trace_dir)
                results.append(r)
                mark = "INTERRUPTED" if r.interrupted else ("pass" if r.passed else "FAIL")
                echo(f"{mark:11} {task.id:22} run {i + 1}/{repeat}  {r.seconds:6.1f}s  "
                     f"{r.turns} turns  [{r.state}] {r.detail}")
                if out:
                    _append(out, r)
    finally:
        await agent.close()
    return results


def summarise(results: list[RunResult]) -> str:
    """Success rate and median seconds per task, then the total. Interrupted runs excluded."""
    lines = [f"{'task':22} {'pass':>7} {'median s':>9} {'turns':>6} {'tokens in/out':>16}"]
    counted = [r for r in results if not r.interrupted]
    by_task: dict[str, list[RunResult]] = {}
    for r in counted:
        by_task.setdefault(r.task, []).append(r)

    def row(name: str, rs: list[RunResult]) -> str:
        ok = sum(r.passed for r in rs)
        secs = statistics.median(r.seconds for r in rs)
        turns = statistics.median(r.turns for r in rs)
        tin = sum(r.tokens.get("input", 0) + r.tokens.get("cache_read", 0) + r.tokens.get("cache_write", 0)
                  for r in rs)
        tout = sum(r.tokens.get("output", 0) for r in rs)
        return f"{name:22} {ok:>3}/{len(rs):<3} {secs:>9.1f} {turns:>6.0f} {tin:>9}/{tout:<6}"

    for name, rs in by_task.items():
        lines.append(row(name, rs))
    if counted:
        lines.append("-" * 64)
        lines.append(row("ALL", counted))
        passed = [r for r in counted if r.passed]
        if passed:
            lines.append(f"median seconds over passed runs: {statistics.median(r.seconds for r in passed):.1f}")
    skipped = len(results) - len(counted)
    if skipped:
        lines.append(f"{skipped} run(s) interrupted by the user and not counted")
    return "\n".join(lines)


def main(planner: str, **kwargs: Any) -> int:
    results = asyncio.run(run_suite(planner, **kwargs))
    print()
    print(summarise(results))
    counted = [r for r in results if not r.interrupted]
    return 0 if counted and all(r.passed for r in counted) else 1
