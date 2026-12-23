"""The stop in the flower on the screen ends TezDive, and the app is told to go too."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from tezdive.core.events import EventBus, StripClicked
from tezdive.live.run import _quit_button


@pytest.mark.parametrize("control", [True, False])
async def test_the_flowers_stop_ends_it(control, capsys):
    bus, stop = EventBus(), asyncio.Event()
    task = asyncio.create_task(_quit_button(SimpleNamespace(agent=SimpleNamespace(bus=bus)), stop, control=control))
    await asyncio.sleep(0)
    bus.publish(StripClicked("yes", "", "1"))
    await asyncio.sleep(0.01)
    assert not stop.is_set()
    bus.publish(StripClicked("quit", "", ""))
    await asyncio.wait_for(task, 1)
    out = capsys.readouterr().out
    assert stop.is_set() and ([json.loads(x) for x in out.splitlines()] == ([{"t": "quit"}] if control else []))
