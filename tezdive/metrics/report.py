"""Print a latency table from a JSONL log written by `LatencyLog`.

    python -m tezdive.metrics.report runs/latency.jsonl
    python -m tezdive.metrics.report runs/latency.jsonl --by task
    python -m tezdive.metrics.report runs/latency.jsonl --json

Shows n / p50 / p95 / mean / max per layer (pipeline order) and per mark, the share of
total layer time each layer takes, and names the slowest layer (by p50).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any, TextIO

from ..core.interfaces import LAYERS
from .log import slowest_layer, summarize


def load_records(path: str) -> tuple[list[dict[str, Any]], int]:
    """Read a JSONL log. Returns (records, number of skipped malformed lines)."""
    records: list[dict[str, Any]] = []
    skipped = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if not isinstance(obj, dict) or "layer" not in obj or "ms" not in obj:
                skipped += 1
                continue
            records.append(obj)
    return records, skipped


def format_table(report: dict[str, dict[str, float]], title: str = "") -> str:
    """A fixed-width table, layers first then marks, plus the slowest-layer line."""
    lines: list[str] = []
    if title:
        lines.append(title)
    if not report:
        lines.append("  (no records)")
        return "\n".join(lines)
    layer_total = sum(v["total"] for k, v in report.items() if k in LAYERS)
    width = max(14, *(len(k) for k in report))
    header = f"  {'layer / mark':<{width}} {'n':>6} {'p50 ms':>10} {'p95 ms':>10} {'mean ms':>10} {'max ms':>10} {'share':>6}"
    lines.append(header)
    lines.append("  " + "-" * (len(header) - 2))
    marks_started = False
    for name, s in report.items():
        is_layer = name in LAYERS
        if not is_layer and not marks_started:
            marks_started = True
            if any(k in LAYERS for k in report):
                lines.append("  " + "·" * (len(header) - 2))
        share = f"{100 * s['total'] / layer_total:5.1f}%" if is_layer and layer_total > 0 else ""
        lines.append(
            f"  {name:<{width}} {int(s['n']):>6} {s['p50']:>10.1f} {s['p95']:>10.1f}"
            f" {s['mean']:>10.1f} {s['max']:>10.1f} {share:>6}"
        )
    slow = slowest_layer(report)
    if slow:
        name, s = slow
        share = 100 * s["total"] / layer_total if layer_total > 0 else 0.0
        lines.append(
            f"  slowest layer: {name} (p50 {s['p50']:.1f} ms, p95 {s['p95']:.1f} ms, "
            f"{share:.0f}% of layer time)"
        )
    missing = [layer for layer in LAYERS if layer not in report]
    if slow and missing:
        lines.append(f"  no data for: {', '.join(missing)}")
    return "\n".join(lines)


def build(records: list[dict[str, Any]], by: str | None) -> dict[str, Any]:
    out: dict[str, Any] = {"all": summarize(records)}
    if by == "task":
        groups: dict[str, list[dict[str, Any]]] = {}
        for r in records:
            groups.setdefault(str(r.get("task_id", "") or "(none)"), []).append(r)
        out["by_task"] = {t: summarize(rs) for t, rs in sorted(groups.items())}
    return out


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    p = argparse.ArgumentParser(
        prog="python -m tezdive.metrics.report", description="Latency table from a TezDive JSONL log."
    )
    p.add_argument("log", help="JSONL file written by tezdive.metrics.LatencyLog")
    p.add_argument("--by", choices=["task"], help="also break the table down per task")
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    args = p.parse_args(argv)
    try:
        records, skipped = load_records(args.log)
    except OSError as e:
        print(f"error: cannot read {args.log}: {e.strerror or e}", file=sys.stderr)
        return 2
    if skipped:
        print(f"warning: skipped {skipped} malformed line(s)", file=sys.stderr)
    data = build(records, args.by)
    if args.json:
        json.dump(data, out, indent=2)
        out.write("\n")
        return 0
    n_actions = len({(r.get("task_id"), r.get("action_id")) for r in records if r.get("action_id")})
    n_tasks = len({r.get("task_id") for r in records if r.get("task_id")})
    out.write(format_table(data["all"], f"All records: {len(records)} ({n_actions} actions, {n_tasks} tasks)"))
    out.write("\n")
    for task, rep in data.get("by_task", {}).items():
        out.write("\n" + format_table(rep, f"Task {task}") + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
