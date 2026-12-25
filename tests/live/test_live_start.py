"""A start that fails ends the program at once and says why, also when the app holds stdin open."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

PROGRAM = """
import asyncio, os, sys
from types import SimpleNamespace
from tezdive.core.events import EventBus
from tezdive.live import run
from tezdive.say.voice import Voice

class Mode:
    silence_s = 6.0
    async def run(self, *, start_on):
        assert os.environ["TEZDIVE_TRACE_HIDE_TYPED"] == "1"  # the app's own trace
        await asyncio.sleep(0.1)  # (the thread that reads stdin is waiting by now)
        if sys.argv[1] == "fails":
            raise OSError("no event tap\\nfor you")
        await asyncio.Event().wait()

async def build(**kwargs):
    return SimpleNamespace(mode=Mode(), agent=SimpleNamespace(bus=EventBus()), aclose=close, expect_sound=None)

async def close():
    if sys.argv[1] == "fails":
        await asyncio.sleep(60)  # half started: does not close either

run.build_live = build
Voice.load = lambda self: print("voice loaded", file=sys.stderr, flush=True)
os.environ.pop("TEZDIVE_TRACE", None)
print("ready", file=sys.stderr, flush=True)
sys.exit(asyncio.run(run.run_live(start_on=False, control=True)))
"""


@pytest.mark.parametrize(("what", "code", "answers"), [("fails", 1, "voice"), ("works", 0, "voice"), ("works", 0, "text")])
def test_a_failed_start_is_said_and_ends_the_program(tmp_path, what, code, answers):
    p = subprocess.Popen([sys.executable, "-c", PROGRAM, what], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env={**os.environ, "HOME": str(tmp_path), "TEZDIVE_ANSWERS": answers})
    try:
        while p.stderr.readline() != "ready\n":
            assert p.poll() is None
        began = time.monotonic()
        if what == "works":
            p.stdin.write("quit\n")  # stdin stays open, as the app keeps it
            p.stdin.flush()
        assert p.wait(5) == code
        assert time.monotonic() - began < 2  # (0.1 s to fail, 0.5 s to close; the rest is a busy Mac)
    finally:
        p.kill()
    sent = [json.loads(x) for x in p.stdout.read().splitlines()]
    errors = p.stderr.read()
    assert ("voice loaded" in errors) == (answers == "voice")  # text needs no voice
    assert "Traceback" not in errors and "Fatal" not in errors
    stopped = [m["text"] for m in sent if m.get("state") == "stopped"]
    assert stopped == (["TezDive could not go on: no event tap for you"] if what == "fails" else [])
    assert len([x for x in errors.splitlines() if "no event tap for you" in x]) == len(stopped)
