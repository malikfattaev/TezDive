import asyncio
import io
import json
import threading
import time

import pytest

from tezdive.core.interfaces import LAYERS, LatencyRecorder
from tezdive.metrics import LatencyLog, NullLatency, percentile, slowest_layer, summarize

# ---------------------------------------------------------------- percentile math


@pytest.mark.parametrize(
    "values,q,expected",
    [
        ([5], 50, 5.0),
        ([5], 95, 5.0),
        ([1, 2], 50, 1.5),
        ([1, 2, 3, 4], 50, 2.5),
        ([1, 2, 3, 4, 5], 50, 3.0),
        ([3, 1, 2], 50, 2.0),  # unsorted input
        ([1, 2, 3, 4, 5], 0, 1.0),
        ([1, 2, 3, 4, 5], 100, 5.0),
        ([1, 2, 3, 4, 5], 25, 2.0),
        # rank = (n-1)*q = 4*0.95 = 3.8 -> 4 + 0.8*(5-4)
        ([1, 2, 3, 4, 5], 95, 4.8),
        # 1..20: rank = 19*0.95 = 18.05 -> 19 + 0.05*(20-19)
        (list(range(1, 21)), 95, 19.05),
        # 10,20,...,100: rank 9*0.95 = 8.55 -> 90 + 0.55*10
        ([10 * i for i in range(1, 11)], 95, 95.5),
        ([10 * i for i in range(1, 11)], 50, 55.0),
    ],
)
def test_percentile_hand_computed(values, q, expected):
    assert percentile(values, q) == pytest.approx(expected)


def test_percentile_matches_numpy_linear():
    np = pytest.importorskip("numpy")
    rng = np.random.default_rng(7)
    for n in (1, 2, 3, 7, 50, 333):
        xs = rng.lognormal(5, 1, n).tolist()
        for q in (0, 1, 25, 50, 90, 95, 99, 100):
            assert percentile(xs, q) == pytest.approx(float(np.percentile(xs, q)))


def test_percentile_errors():
    with pytest.raises(ValueError):
        percentile([], 50)
    with pytest.raises(ValueError):
        percentile([1, 2], 101)
    with pytest.raises(ValueError):
        percentile([1, 2], -1)


# ---------------------------------------------------------------- spans and marks


def test_is_a_latency_recorder():
    assert isinstance(LatencyLog(), LatencyRecorder)
    assert isinstance(NullLatency(), LatencyRecorder)


def test_span_records_elapsed_time():
    log = LatencyLog(task_id="t1")
    with log.span("a1", "inference"):
        time.sleep(0.02)
    (rec,) = log.records()
    assert rec.kind == "span"
    assert rec.layer == "inference"
    assert rec.action_id == "a1"
    assert rec.task_id == "t1"
    assert 15 <= rec.ms < 1000


def test_span_records_even_when_block_raises():
    log = LatencyLog()
    with pytest.raises(RuntimeError), log.span("a1", "dispatch"):
        raise RuntimeError("boom")
    (rec,) = log.records()
    assert rec.layer == "dispatch"
    assert rec.tags == {"error": "RuntimeError"}


def test_unknown_layer_rejected_when_strict():
    log = LatencyLog()
    with pytest.raises(ValueError), log.span("a1", "inferense"):
        pass
    with pytest.raises(ValueError):
        log.record("a1", "nope", 3.0)
    lax = LatencyLog(strict=False)
    lax.record("a1", "custom_layer", 3.0)
    assert lax.report()["custom_layer"]["n"] == 1


def test_report_p50_p95_n_per_layer_and_mark():
    log = LatencyLog()
    for i, ms in enumerate([10, 20, 30, 40, 50]):
        log.record(f"a{i}", "observation", ms)
    for ms in range(1, 21):
        log.record("a", "inference", ms)
    log.mark("speech_to_first_action", 800.0)
    log.mark("speech_to_first_action", 900.0)
    rep = log.report()
    assert list(rep) == ["observation", "inference", "speech_to_first_action"]
    assert rep["observation"]["p50"] == 30
    assert rep["observation"]["p95"] == pytest.approx(48.0)
    assert rep["observation"]["n"] == 5
    assert rep["inference"]["p95"] == pytest.approx(19.05)
    assert rep["speech_to_first_action"] == pytest.approx(
        {"p50": 850.0, "p95": 895.0, "n": 2, "mean": 850.0, "max": 900.0, "total": 1700.0}
    )


def test_report_orders_layers_in_pipeline_order():
    log = LatencyLog()
    for layer in reversed(LAYERS):
        log.record("a1", layer, 1.0)
    log.mark("zeta", 1.0)
    log.mark("alpha", 1.0)
    assert list(log.report()) == [*LAYERS, "alpha", "zeta"]


def test_mark_tags_and_task_override():
    log = LatencyLog(task_id="default")
    log.mark("speech_end_to_final", 420.0, utterance=3, task_id="t9", action_id="a2")
    (rec,) = log.records()
    assert rec.kind == "mark"
    assert rec.task_id == "t9"
    assert rec.action_id == "a2"
    assert rec.tags == {"utterance": 3}


def test_task_context_manager_and_report_by_task():
    log = LatencyLog(task_id="t0")
    log.record("a1", "inference", 100)
    with log.task("t1"):
        log.record("a2", "inference", 300)
        log.record("a2", "dispatch", 5)
    log.record("a3", "inference", 200)
    assert log.report(task_id="t1")["inference"]["n"] == 1
    by = log.report_by_task()
    assert set(by) == {"t0", "t1"}
    assert by["t0"]["inference"]["p50"] == 150
    assert by["t1"]["dispatch"]["n"] == 1


async def test_task_context_is_per_asyncio_task():
    log = LatencyLog()

    async def work(task_id: str, ms: float) -> None:
        with log.task(task_id):
            await asyncio.sleep(0.01)
            log.record("a", "inference", ms)

    await asyncio.gather(work("A", 1), work("B", 2))
    by = {r.task_id: r.ms for r in log.records()}
    assert by == {"A": 1, "B": 2}


def test_thread_safety_no_lost_records(tmp_path):
    path = tmp_path / "lat.jsonl"
    log = LatencyLog(path)
    n_threads, per_thread = 8, 250

    def worker(k: int) -> None:
        for i in range(per_thread):
            with log.span(f"a{k}-{i}", LAYERS[i % len(LAYERS)]):
                pass
            log.mark("m", float(i))

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    log.close()
    total = n_threads * per_thread * 2
    assert len(log.records()) == total
    lines = path.read_text().splitlines()
    assert len(lines) == total
    for line in lines:  # no interleaved/corrupted lines
        json.loads(line)
    rep = log.report()
    assert sum(rep[layer]["n"] for layer in LAYERS) == n_threads * per_thread


def test_jsonl_sink_record_shape(tmp_path):
    path = tmp_path / "sub" / "lat.jsonl"
    with LatencyLog(path, task_id="t1") as log:
        with log.span("a7", "observation"):
            pass
        log.mark("first_token", 123.456789, model="x")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0]["kind"] == "span"
    assert {"task_id", "action_id", "layer", "ms", "timestamp", "t_ms"} <= set(rows[0])
    assert rows[0]["task_id"] == "t1" and rows[0]["action_id"] == "a7"
    assert rows[0]["layer"] == "observation"
    assert abs(rows[0]["timestamp"] - time.time()) < 60
    assert rows[1] == {
        **rows[1],
        "kind": "mark",
        "layer": "first_token",
        "ms": 123.457,
        "tags": {"model": "x"},
    }


def test_sink_appends_across_logs(tmp_path):
    path = tmp_path / "lat.jsonl"
    for _ in range(2):
        with LatencyLog(path) as log:
            log.record("a", "feedback", 1)
    assert len(path.read_text().splitlines()) == 2


def test_stream_sink_not_closed():
    buf = io.StringIO()
    log = LatencyLog(buf)
    log.record("a", "transport", 2)
    log.close()
    assert not buf.closed
    assert json.loads(buf.getvalue())["layer"] == "transport"


def test_max_records_drops_oldest():
    log = LatencyLog(max_records=3)
    for i in range(5):
        log.record("a", "inference", i)
    assert [r.ms for r in log.records()] == [2, 3, 4]


def test_clear():
    log = LatencyLog()
    log.mark("x", 1)
    log.clear()
    assert log.report() == {}


def test_summarize_ignores_bad_records_and_slowest_layer():
    rep = summarize(
        [
            {"layer": "inference", "ms": 500},
            {"layer": "inference", "ms": 700},
            {"layer": "observation", "ms": 40},
            {"layer": "app_response", "ms": "fast"},
            {"ms": 3},
            {"layer": "x", "ms": True},
        ]
    )
    assert set(rep) == {"inference", "observation"}
    name, stats = slowest_layer(rep)
    assert name == "inference" and stats["p50"] == 600
    assert slowest_layer({"mark_only": rep["inference"]}) is None


def test_null_latency_is_noop():
    n = NullLatency()
    with n.span("a", "anything"):
        pass
    n.mark("x", 1.0, a=1)
    n.record("a", "x", 1.0)
    assert n.report() == {}
