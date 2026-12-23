import asyncio
import threading

import pytest

from tezdive.core.events import (
    EventBus,
    NeedsConfirmation,
    StopRequested,
    UserInterrupted,
)
from tezdive.core.interfaces import SafetyDecision
from tezdive.core.protocol import parse_line
from tezdive.core.types import Risk, now_ms
from tezdive.safety import RuleSafetyGate

ACTION = parse_line("click #e4")
DEC = SafetyDecision(Risk.CONFIRM, "delete", "Click 'Delete note' in Notes")
PAUSE = 0.15


async def _wait_pending(gate: RuleSafetyGate) -> None:
    while not gate.pending:
        await asyncio.sleep(0)


async def test_pause_mode_proceeds_after_window_and_publishes():
    bus = EventBus()
    q = bus.subscribe(NeedsConfirmation)
    gate = RuleSafetyGate(bus, pause_s=PAUSE)
    t0 = now_ms()
    assert await gate.confirm(ACTION, DEC) is True
    elapsed = now_ms() - t0
    assert elapsed >= PAUSE * 1000 - 5
    assert gate.last_outcome == "timeout_proceed"
    ev = q.get_nowait()
    assert ev.preview == "Click 'Delete note' in Notes"
    assert ev.action is ACTION
    assert ev.deadline_ms == pytest.approx(t0 + PAUSE * 1000, abs=20)
    assert not gate.pending


async def test_default_window_is_three_seconds():
    assert RuleSafetyGate().pause_s == 3.0
    assert RuleSafetyGate().mode == "pause"


@pytest.mark.parametrize(
    "event,outcome",
    [(StopRequested(), "stopped"), (UserInterrupted(kind="mouse"), "interrupted"),
     (UserInterrupted(kind="key"), "interrupted")],
)
async def test_bus_events_cancel(event, outcome):
    bus = EventBus()
    gate = RuleSafetyGate(bus, pause_s=5.0)
    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    t0 = now_ms()
    event.at_ms = now_ms()
    bus.publish(event)
    assert await task is False
    assert now_ms() - t0 < 500  # decided promptly, not at the end of the window
    assert gate.last_outcome == outcome


async def test_cancel_and_approve_calls():
    gate = RuleSafetyGate(None, pause_s=5.0)  # works without a bus too
    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    assert gate.cancel() is True
    assert await task is False and gate.last_outcome == "cancelled"
    assert gate.cancel() is False  # nothing pending

    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    t0 = now_ms()
    assert gate.approve() is True
    assert await task is True and gate.last_outcome == "approved"
    assert now_ms() - t0 < 500  # approve ends the pause early


async def test_stale_events_before_confirm_are_ignored():
    bus = EventBus()
    gate = RuleSafetyGate(bus, pause_s=PAUSE)
    # first confirm creates the subscription; then a stale interrupt arrives between pauses
    assert await gate.confirm(ACTION, DEC) is True
    bus.publish(UserInterrupted(kind="mouse"))
    assert await gate.confirm(ACTION, DEC) is True
    assert gate.last_outcome == "timeout_proceed"


async def test_event_with_old_timestamp_ignored():
    bus = EventBus()
    gate = RuleSafetyGate(bus, pause_s=PAUSE)
    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    bus.publish(UserInterrupted(kind="mouse", at_ms=now_ms() - 10_000))
    assert await task is True


async def test_interrupt_can_be_ignored():
    bus = EventBus()
    gate = RuleSafetyGate(bus, pause_s=PAUSE, cancel_on_interrupt=False)
    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    bus.publish(UserInterrupted(kind="mouse"))
    assert await task is True
    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    bus.publish(StopRequested())  # stop always cancels
    assert await task is False


async def test_approve_mode_requires_explicit_approve():
    bus = EventBus()
    q = bus.subscribe(NeedsConfirmation)
    gate = RuleSafetyGate(bus, mode="approve", pause_s=0.01, approve_timeout_s=PAUSE)
    assert await gate.confirm(ACTION, DEC) is False
    assert gate.last_outcome == "timeout_denied"
    t0 = now_ms()
    ev = q.get_nowait()
    assert ev.deadline_ms > t0 - PAUSE * 1000 - 50

    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    gate.approve()
    assert await task is True


async def test_blocked_needs_approve_even_in_pause_mode():
    gate = RuleSafetyGate(None, pause_s=0.01, approve_timeout_s=PAUSE)
    blocked = SafetyDecision(Risk.BLOCKED, "shell", "Type ••••")
    assert await gate.confirm(ACTION, blocked) is False
    assert gate.last_outcome == "timeout_denied"


async def test_approve_from_another_thread():
    gate = RuleSafetyGate(None, pause_s=5.0)
    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    result: list[bool] = []
    th = threading.Thread(target=lambda: result.append(gate.approve()))
    th.start()
    th.join()
    assert result == [True]
    assert await asyncio.wait_for(task, 1.0) is True


async def test_confirms_are_serialized():
    gate = RuleSafetyGate(None, pause_s=5.0)
    t1 = asyncio.create_task(gate.confirm(ACTION, DEC))
    t2 = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    gate.cancel()
    assert await t1 is False
    await _wait_pending(gate)  # second pause starts only now
    gate.approve()
    assert await t2 is True


async def test_confirm_task_cancellation_cleans_up():
    bus = EventBus()
    gate = RuleSafetyGate(bus, pause_s=5.0)
    task = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not gate.pending
    # usable again
    t2 = asyncio.create_task(gate.confirm(ACTION, DEC))
    await _wait_pending(gate)
    gate.approve()
    assert await t2 is True


def test_bad_mode():
    with pytest.raises(ValueError):
        RuleSafetyGate(mode="yolo")


async def test_zero_window_proceeds_immediately():
    gate = RuleSafetyGate(None, pause_s=0.0)
    assert await gate.confirm(ACTION, DEC) is True


async def test_opening_a_sensitive_app_only_pauses_even_in_approve_mode():
    from tezdive.core.events import EventBus
    from tezdive.core.interfaces import SafetyDecision
    from tezdive.core.protocol import parse_line
    from tezdive.core.types import Risk
    from tezdive.safety.gate import RuleSafetyGate

    gate = RuleSafetyGate(EventBus(), mode="approve", pause_s=0.05, approve_timeout_s=5.0)
    action = parse_line('open "System Settings"')
    decision = gate.assess(action, None)
    assert decision.risk == Risk.CONFIRM and decision.reason.startswith("opens sensitive")
    assert await gate.confirm(action, decision) is True  # went ahead after the short pause
    send = SafetyDecision(Risk.CONFIRM, "sends a message", "send the email")
    gate2 = RuleSafetyGate(EventBus(), mode="approve", pause_s=0.05, approve_timeout_s=0.2)
    assert await gate2.confirm(parse_line("click #e3"), send) is False  # no yes: not sent
