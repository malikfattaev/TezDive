import io
import json
import subprocess
import sys

from tezdive.metrics import LatencyLog
from tezdive.metrics.report import build, format_table, load_records, main


def _write_log(path):
    with LatencyLog(path) as log:
        with log.task("t1"):
            for i, ms in enumerate([40, 50, 60]):
                log.record(f"a{i}", "observation", ms)
                log.record(f"a{i}", "inference", 10 * ms)
                log.record(f"a{i}", "dispatch", 5)
            log.mark("speech_to_first_action", 900)
        with log.task("t2"):
            log.record("a9", "observation", 30)
            log.record("a9", "app_response", 2000)


def test_cli_table(tmp_path):
    path = tmp_path / "lat.jsonl"
    _write_log(path)
    out = io.StringIO()
    assert main([str(path)], out=out) == 0
    text = out.getvalue()
    assert "observation" in text and "inference" in text and "speech_to_first_action" in text
    # overall: app_response p50 2000 > inference p50 500
    assert "slowest layer: app_response" in text
    assert "no data for: transport, feedback" in text
    # layers listed before marks, in pipeline order
    assert text.index("observation") < text.index("inference") < text.index("dispatch")
    assert text.index("app_response") < text.index("speech_to_first_action")


def test_cli_by_task(tmp_path):
    path = tmp_path / "lat.jsonl"
    _write_log(path)
    out = io.StringIO()
    assert main([str(path), "--by", "task"], out=out) == 0
    text = out.getvalue()
    assert "Task t1" in text and "Task t2" in text
    t1 = text[text.index("Task t1") : text.index("Task t2")]
    assert "slowest layer: inference (p50 500.0 ms" in t1


def test_cli_json(tmp_path):
    path = tmp_path / "lat.jsonl"
    _write_log(path)
    out = io.StringIO()
    assert main([str(path), "--json", "--by", "task"], out=out) == 0
    data = json.loads(out.getvalue())
    assert data["all"]["observation"]["n"] == 4
    assert data["by_task"]["t1"]["inference"]["p50"] == 500


def test_cli_skips_malformed_lines(tmp_path, capsys):
    path = tmp_path / "lat.jsonl"
    path.write_text('{"layer": "inference", "ms": 5}\nnot json\n[1,2]\n\n{"layer": "x"}\n')
    records, skipped = load_records(str(path))
    assert len(records) == 1 and skipped == 3
    out = io.StringIO()
    assert main([str(path)], out=out) == 0
    assert "skipped 3 malformed" in capsys.readouterr().err


def test_cli_missing_file(tmp_path, capsys):
    assert main([str(tmp_path / "nope.jsonl")]) == 2
    assert "cannot read" in capsys.readouterr().err


def test_empty_report_table():
    assert "(no records)" in format_table(build([], None)["all"], "x")


def test_module_entry_point(tmp_path):
    path = tmp_path / "lat.jsonl"
    _write_log(path)
    proc = subprocess.run(
        [sys.executable, "-m", "tezdive.metrics.report", str(path), "--by", "task"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "slowest layer" in proc.stdout
    assert "RuntimeWarning" not in proc.stderr
