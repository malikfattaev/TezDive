"""23 Dec: at every start the microphone gave zeros for its first moments, and Vocenna said it was blocked."""

import sys
import threading
import time
from types import SimpleNamespace

import pytest

from vocenna.live.run import SILENT_MIC, mic_problem


def sounddevice(stream, reread=lambda: None):
    return SimpleNamespace(RawInputStream=stream, _terminate=lambda: None, _initialize=reread)


def fake(monkeypatch, zeros_s: float):
    closed = []

    class Stream:
        def __init__(self, *, callback, **_):
            self.callback, self.on = callback, True

        def start(self):
            threading.Thread(target=self.feed, daemon=True).start()

        def feed(self):
            began = time.monotonic()
            while self.on:
                self.callback(bytes(960) if time.monotonic() - began < zeros_s else b"\1\0" * 480, 480, None, None)
                time.sleep(0.01)

        def close(self):
            self.on = False
            closed.append(True)
    monkeypatch.setitem(sys.modules, "sounddevice", sounddevice(Stream))
    return closed


@pytest.mark.parametrize("zeros_s, patience_s, problem", [(0.0, 1.0, None), (0.2, 1.0, None), (9.0, 0.2, SILENT_MIC)])
async def test_a_microphone_that_wakes_up_slowly_is_not_blocked(monkeypatch, zeros_s, patience_s, problem):
    closed = fake(monkeypatch, zeros_s)
    began = time.monotonic()
    assert await mic_problem(patience_s) == problem
    assert closed and time.monotonic() - began < 0.6  # it goes on at the first sound


async def test_no_microphone_at_all_is_said(monkeypatch):
    def none(**_):
        raise OSError("no device")
    monkeypatch.setitem(sys.modules, "sounddevice", sounddevice(none))
    assert "could not be opened" in (await mic_problem(0.2) or "")


async def test_headphones_that_came_or_went_do_not_leave_it_deaf(monkeypatch):
    fake(monkeypatch, 0.0)
    works, known = sys.modules["sounddevice"].RawInputStream, []

    def stream(**kw):
        if not known:
            raise OSError("Internal PortAudio error [PaErrorCode -9986]")  # the devices as they were at the start
        return works(**kw)
    monkeypatch.setitem(sys.modules, "sounddevice", sounddevice(stream, lambda: known.append("the devices as they are now")))
    assert await mic_problem(1.0) is None
