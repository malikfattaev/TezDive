import sys
import threading
import time
import types
from typing import ClassVar

import pytest


class _FakeRawInputStream:
    """Stands in for sounddevice.RawInputStream: a thread calls `callback` with int16
    blocks of the configured `data`, paced at `speed` x real time."""

    instances: ClassVar[list["_FakeRawInputStream"]] = []
    data: bytes = b""
    speed: float = 1.0
    status_every: int = 0

    def __init__(self, *, samplerate, blocksize, channels, dtype, latency, device, callback):
        assert channels == 1 and dtype == "int16"
        self.samplerate = samplerate
        self.blocksize = blocksize
        self.callback = callback
        self.latency = latency
        self.device = device
        self.started = self.stopped = self.closed = False
        self._thread = None
        _FakeRawInputStream.instances.append(self)

    def start(self):
        self.started = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        n = self.blocksize * 2
        dur = self.blocksize / self.samplerate
        for i in range(0, len(self.data) - n + 1, n):
            if self.stopped:
                return
            status = "input overflow" if self.status_every and (i // n) % self.status_every == 1 else ""
            self.callback(self.data[i : i + n], self.blocksize, None, status)
            time.sleep(dur / self.speed)

    def stop(self):
        self.stopped = True
        if self._thread is not None:
            self._thread.join(timeout=2)

    def close(self):
        self.closed = True


@pytest.fixture
def fake_sounddevice(monkeypatch):
    mod = types.ModuleType("sounddevice")
    _FakeRawInputStream.instances = []
    _FakeRawInputStream.data = b""
    _FakeRawInputStream.speed = 1.0
    _FakeRawInputStream.status_every = 0
    mod.RawInputStream = _FakeRawInputStream
    monkeypatch.setitem(sys.modules, "sounddevice", mod)
    return _FakeRawInputStream
