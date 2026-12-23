"""OS-03 latency log: per-action timings for the six layers, free-form marks, p50/p95.

`LatencyLog` implements `core.interfaces.LatencyRecorder`:

    log = LatencyLog("runs/latency.jsonl", task_id="t1")
    with log.span("a3", "inference"):
        ...                                  # one timing for layer "inference" of action a3
    log.record("a3", "app_response", 41.5)   # a timing measured elsewhere (e.g. from event times)
    log.mark("speech_to_first_action", 812.0, utterance=4)
    log.report()  # {"inference": {"p50": .., "p95": .., "n": .., "mean": .., "max": ..}, ...}

Every span and mark becomes one JSONL record (if a sink is given):

    {"kind": "span", "task_id": "t1", "action_id": "a3", "layer": "inference",
     "ms": 812.4, "timestamp": 1765790000.123, "t_ms": 123456.7}

`layer` holds the mark name for marks, so a report can group both the same way.
`timestamp` is wall-clock epoch seconds (for humans and joining logs); `t_ms` is the
monotonic `now_ms()` at the start of the span (for ordering within a run).

Thread-safe: one lock guards the in-memory samples and the sink, so spans can be recorded
from worker threads (`asyncio.to_thread`) and the event loop at the same time.
"""

from __future__ import annotations

import contextvars
import json
import math
import os
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import IO, Any, Self

from ..core.interfaces import LAYERS, LatencyRecorder
from ..core.types import now_ms

__all__ = [
    "LatencyLog",
    "LatencyRecord",
    "NullLatency",
    "percentile",
    "slowest_layer",
    "summarize",
]


def percentile(values: Iterable[float], q: float) -> float:
    """The q-th percentile (0..100) with linear interpolation between closest ranks.

    Same definition as NumPy's default (`method="linear"`), Excel's PERCENTILE.INC and
    R's type 7: rank = (n - 1) * q / 100, interpolated between the two neighbouring
    sorted values. Raises ValueError for no values or q outside [0, 100].
    """
    xs = sorted(float(v) for v in values)
    if not xs:
        raise ValueError("percentile of no values")
    if not 0.0 <= q <= 100.0:
        raise ValueError(f"q must be in [0, 100], got {q}")
    rank = (len(xs) - 1) * q / 100.0
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (rank - lo)


def _stats(values: list[float]) -> dict[str, float]:
    return {
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "n": float(len(values)),
        "mean": sum(values) / len(values),
        "max": max(values),
        "total": sum(values),
    }


def _order_key(name: str) -> tuple[int, str]:
    # the six layers first, in pipeline order, then marks alphabetically
    return (LAYERS.index(name), "") if name in LAYERS else (len(LAYERS), name)


def summarize(records: Iterable[dict[str, Any] | LatencyRecord]) -> dict[str, dict[str, float]]:
    """Group records by layer/mark name -> {"p50", "p95", "n", "mean", "max", "total"}.

    Accepts LatencyRecord objects or the dicts read back from a JSONL log. Keys come out
    with the six layers first (pipeline order), then marks sorted by name.
    """
    groups: dict[str, list[float]] = {}
    for r in records:
        d = r.to_dict() if isinstance(r, LatencyRecord) else r
        name = d.get("layer")
        ms = d.get("ms")
        if not isinstance(name, str) or not isinstance(ms, (int, float)) or isinstance(ms, bool):
            continue
        groups.setdefault(name, []).append(float(ms))
    return {k: _stats(groups[k]) for k in sorted(groups, key=_order_key)}


def slowest_layer(report: dict[str, dict[str, float]]) -> tuple[str, dict[str, float]] | None:
    """The slowest of the six layers by p50 (ties broken by p95), or None if no layer data."""
    layers = [(k, v) for k, v in report.items() if k in LAYERS]
    if not layers:
        return None
    return max(layers, key=lambda kv: (kv[1]["p50"], kv[1]["p95"]))


@dataclass
class LatencyRecord:
    kind: str  # "span" | "mark"
    layer: str  # one of LAYERS for spans; the mark name for marks
    ms: float
    task_id: str = ""
    action_id: str = ""
    timestamp: float = field(default_factory=time.time)  # wall clock, epoch seconds
    t_ms: float = field(default_factory=now_ms)  # monotonic, start of the span
    tags: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "kind": self.kind,
            "task_id": self.task_id,
            "action_id": self.action_id,
            "layer": self.layer,
            "ms": round(self.ms, 3),
            "timestamp": round(self.timestamp, 3),
            "t_ms": round(self.t_ms, 3),
        }
        if self.tags:
            d["tags"] = self.tags
        return d


class LatencyLog(LatencyRecorder):
    """In-memory latency log with an optional JSONL sink.

    sink: a path (opened in append mode, one JSON object per line, flushed per record) or
          an open text stream (not closed by `close()`); None keeps records in memory only.
    task_id: default task id for records; override per block with `with log.task("t2"):`
          (a context variable, so concurrent asyncio tasks keep their own) or per call
          with `task_id=` as a tag.
    strict: if True (default), `span()`/`record()` reject layers not in LAYERS so typos
          don't silently create new series. Use `mark()` for anything else.
    max_records: cap on records kept in memory (oldest dropped); None = unbounded.
    """

    def __init__(
        self,
        sink: str | os.PathLike[str] | IO[str] | None = None,
        *,
        task_id: str = "",
        strict: bool = True,
        max_records: int | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._records: list[LatencyRecord] = []
        self._max = max_records
        self._strict = strict
        self._default_task = task_id
        self._task: contextvars.ContextVar[str | None] = contextvars.ContextVar(
            f"tezdive_latency_task_{id(self)}", default=None
        )
        self._owns_sink = False
        self._sink: IO[str] | None = None
        if sink is not None:
            if isinstance(sink, (str, os.PathLike)):
                path = os.fspath(sink)
                parent = os.path.dirname(path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                self._sink = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
                self._owns_sink = True
            else:
                self._sink = sink

    # -- task context -------------------------------------------------------
    @property
    def task_id(self) -> str:
        cur = self._task.get()
        return self._default_task if cur is None else cur

    @task_id.setter
    def task_id(self, value: str) -> None:
        self._default_task = value

    @contextmanager
    def task(self, task_id: str) -> Iterator[None]:
        """Records inside this block (in this thread / asyncio task) carry `task_id`."""
        token = self._task.set(task_id)
        try:
            yield
        finally:
            self._task.reset(token)

    # -- recording ----------------------------------------------------------
    def _check_layer(self, layer: str) -> None:
        if self._strict and layer not in LAYERS:
            raise ValueError(f"unknown layer {layer!r}; expected one of {LAYERS} (use mark())")

    @contextmanager
    def span(self, action_id: str, layer: str, **tags: Any) -> Iterator[None]:  # type: ignore[override]
        """Time the block as one `layer` timing for `action_id`. Recorded even if the block
        raises (tagged with error=<exception type>), since slow failures matter too."""
        self._check_layer(layer)
        wall = time.time()
        start = now_ms()
        try:
            yield
        except BaseException as e:
            tags = {**tags, "error": type(e).__name__}
            raise
        finally:
            self._add("span", layer, now_ms() - start, action_id, tags, wall, start)

    def record(self, action_id: str, layer: str, ms: float, **tags: Any) -> None:
        """Record a layer timing measured elsewhere (e.g. app_response from event times)."""
        self._check_layer(layer)
        self._add("span", layer, float(ms), action_id, tags, time.time(), now_ms() - float(ms))

    def mark(self, name: str, value_ms: float, **tags: Any) -> None:
        action_id = str(tags.pop("action_id", ""))
        self._add("mark", name, float(value_ms), action_id, tags, time.time(), now_ms())

    def _add(
        self,
        kind: str,
        layer: str,
        ms: float,
        action_id: str,
        tags: dict[str, Any],
        wall: float,
        t_ms: float,
    ) -> None:
        task_id = str(tags.pop("task_id", self.task_id))
        rec = LatencyRecord(kind, layer, ms, task_id, action_id, wall, t_ms, tags)
        line = None
        if self._sink is not None:
            line = json.dumps(rec.to_dict(), ensure_ascii=False, default=str)
        with self._lock:
            self._records.append(rec)
            if self._max is not None and len(self._records) > self._max:
                del self._records[: len(self._records) - self._max]
            if line is not None and self._sink is not None and not self._sink.closed:
                self._sink.write(line + "\n")
                self._sink.flush()

    # -- reading ------------------------------------------------------------
    def records(self) -> list[LatencyRecord]:
        with self._lock:
            return list(self._records)

    def report(self, *, task_id: str | None = None) -> dict[str, dict[str, float]]:
        """{layer_or_mark: {"p50", "p95", "n", "mean", "max", "total"}} (all ms, n a count).

        The contract only promises p50/p95/n; mean/max/total are extras for the CLI.
        """
        recs = self.records()
        if task_id is not None:
            recs = [r for r in recs if r.task_id == task_id]
        return summarize(recs)

    def report_by_task(self) -> dict[str, dict[str, dict[str, float]]]:
        by: dict[str, list[LatencyRecord]] = {}
        for r in self.records():
            by.setdefault(r.task_id, []).append(r)
        return {t: summarize(rs) for t, rs in by.items()}

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def close(self) -> None:
        with self._lock:
            if self._sink is not None and self._owns_sink and not self._sink.closed:
                self._sink.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class NullLatency(LatencyRecorder):
    """Records nothing. Use where latency logging is off; costs ~nothing per call."""

    def span(self, action_id: str, layer: str, **tags: Any) -> AbstractContextManager[None]:  # type: ignore[override]
        return nullcontext()

    def record(self, action_id: str, layer: str, ms: float, **tags: Any) -> None:
        pass

    def mark(self, name: str, value_ms: float, **tags: Any) -> None:
        pass

    def report(self) -> dict[str, dict[str, float]]:
        return {}
