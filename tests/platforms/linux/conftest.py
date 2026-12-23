"""Fixtures for the Linux X11 backend: a private Xvfb server, the x11_probe test app, a
started LinuxPlatform, and a latency table printed at the end of the run."""
# ruff: noqa: BLE001 - test harness: any failure to open X/fonts just means skip/fallback


from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

import pytest

PROBE = Path(__file__).resolve().parents[2] / "apps" / "x11_probe.py"
LATENCIES: dict[str, list[float]] = defaultdict(list)


def record_latency(name: str, ms: float) -> None:
    LATENCIES[name].append(ms)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if not LATENCIES:
        return
    tr = terminalreporter
    tr.section("Linux X11 backend latency (ms)")
    tr.write_line(f"{'measure':44s} {'n':>3s} {'p50':>8s} {'max':>8s}")
    for name in sorted(LATENCIES):
        v = sorted(LATENCIES[name])
        tr.write_line(f"{name:44s} {len(v):3d} {v[len(v) // 2]:8.2f} {v[-1]:8.2f}")


def _free_display() -> int | None:
    for n in range(91, 200):
        if not (Path(f"/tmp/.X11-unix/X{n}").exists() or Path(f"/tmp/.X{n}-lock").exists()):
            return n
    return None


def _can_connect(name: str) -> bool:
    try:
        from Xlib import display

        d = display.Display(name)
        d.close()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def xvfb():
    """Start `Xvfb :N -screen 0 1280x800x24` on a free display; skip if impossible."""
    pytest.importorskip("Xlib")
    pytest.importorskip("mss")
    pytest.importorskip("PIL")
    exe = shutil.which("Xvfb")
    if not exe:
        pytest.skip("Xvfb not installed")
    n = _free_display()
    if n is None:
        pytest.skip("no free X display number")
    name = f":{n}"
    proc = subprocess.Popen([exe, name, "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 10
    while not _can_connect(name):
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            pytest.skip(f"Xvfb {name} did not start")
        time.sleep(0.02)
    old = os.environ.get("DISPLAY")
    os.environ["DISPLAY"] = name
    yield name
    if old is None:
        os.environ.pop("DISPLAY", None)
    else:
        os.environ["DISPLAY"] = old
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


class ProbeLog:
    """Reads the probe's JSON-lines log; waits on conditions instead of sleeping."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass  # half-written last line
        return out

    def mark(self) -> int:
        return len(self.records())

    def wait(self, pred, since: int = 0, timeout: float = 5.0) -> list[dict]:
        """Wait until pred(new_records) is true; return the new records."""
        deadline = time.monotonic() + timeout
        while True:
            new = self.records()[since:]
            if pred(new):
                return new
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out waiting for probe; got {new}")
            time.sleep(0.005)


def start_probe(xvfb: str, log: Path, x: int = 100, y: int = 100) -> tuple[subprocess.Popen, ProbeLog]:
    env = dict(os.environ, DISPLAY=xvfb)
    proc = subprocess.Popen([sys.executable, str(PROBE), str(log), "--x", str(x), "--y", str(y)],
                            env=env)
    plog = ProbeLog(log)
    plog.wait(lambda r: any(e["type"] == "ready" for e in r), timeout=10)
    return proc, plog


@pytest.fixture(scope="session")
def probe(xvfb, tmp_path_factory):
    log = tmp_path_factory.mktemp("probe") / "probe.jsonl"
    proc, plog = start_probe(xvfb, log)
    yield plog
    proc.terminate()
    proc.wait(5)


@pytest.fixture(scope="session")
def platform(xvfb, probe):
    from tezdive.platforms.linux import LinuxPlatform

    plat = LinuxPlatform(xvfb)
    asyncio.run(plat.start())
    yield plat
    asyncio.run(plat.stop())


@pytest.fixture
def latency():
    """latency(name, ms): record a timing for the end-of-run table."""
    return record_latency


@pytest.fixture
def launch_probe(xvfb):
    """launch_probe(log_path, x=, y=) -> (Popen, ProbeLog) for an extra probe window."""
    return lambda log, x=100, y=100: start_probe(xvfb, log, x, y)
