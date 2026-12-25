"""A setting changed in the panel counts at once: the app sends it, and nothing is started anew."""

import asyncio
import os
from types import SimpleNamespace

from vocenna.core.called import Called
from vocenna.core.events import EventBus, SettingsChanged
from vocenna.live import run
from vocenna.live.ear import Ear


async def test_the_app_sends_the_settings_and_they_count(monkeypatch):
    for name in ("VOCENNA_NAME", "VOCENNA_CALL_BY_NAME"):
        monkeypatch.setenv(name, "")
    lines: asyncio.Queue[str] = asyncio.Queue()
    monkeypatch.setattr(run, "_stdin_lines", lambda: lines)
    bus, renamed, stop = EventBus(), [], asyncio.Event()
    told = bus.subscribe(SettingsChanged)
    rt = run.LiveRuntime(SimpleNamespace(bus=bus, renamed=lambda: renamed.append(True)), None, None,
                         transcriber=SimpleNamespace(called=Called("")), ear=Ear(bus, by_name=False))
    lines.put_nowait('set {"VOCENNA_NAME": "Jarvis", "VOCENNA_CALL_BY_NAME": "1"}\n')
    lines.put_nowait('set {"VOCENNA_NAME": "Jarvis", "VOCENNA_CALL_BY_NAME": "0"}\n')
    lines.put_nowait("quit\n")
    await run._control(rt, stop)
    assert rt.transcriber.called("Джарвис, открой почту") == "Vocenna, открой почту"
    assert renamed == [True] and told.qsize() == 2 and not rt.ear.by_name  # one new name, two changes
    assert os.environ["VOCENNA_NAME"] == "Jarvis" and stop.is_set()
