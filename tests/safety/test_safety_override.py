import asyncio

from vocenna.core.events import EventBus, StopRequested, UserInterrupted
from vocenna.core.interfaces import SafetyDecision
from vocenna.core.platform import UserInputEvent
from vocenna.core.protocol import parse_line
from vocenna.core.types import Risk
from vocenna.platforms.fake import FakePlatform
from vocenna.safety import HumanOverride, RuleSafetyGate


def drain(q: asyncio.Queue) -> list:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


async def _settle(p: FakePlatform) -> None:
    while not p._input.empty():
        await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_input_publishes_user_interrupted_via_fake_platform():
    p, bus = FakePlatform(), EventBus()
    q = bus.subscribe(UserInterrupted, StopRequested)
    ov = HumanOverride(p, bus)
    task = asyncio.create_task(ov.run())
    p.push_user_input("mouse")
    await _settle(p)
    p.push_user_input("key", "a")
    await _settle(p)
    task.cancel()
    evs = drain(q)
    assert [type(e) for e in evs] == [UserInterrupted, UserInterrupted]
    assert [e.kind for e in evs] == ["mouse", "key"]


def test_debounce_per_kind():
    bus = EventBus()
    q = bus.subscribe(UserInterrupted)
    ov = HumanOverride(FakePlatform(), bus, debounce_ms=250)
    for t in (0, 10, 100, 249, 250, 260, 600):
        ov.handle(UserInputEvent("mouse", t))
    ov.handle(UserInputEvent("key", 20, "a"))  # other kind is not suppressed by mouse
    kinds = [e.kind for e in drain(q)]
    assert kinds == ["mouse", "mouse", "mouse", "key"]  # at 0, 250, 600 + key


def test_double_escape_within_window_stops():
    bus = EventBus()
    q = bus.subscribe(StopRequested)
    ov = HumanOverride(FakePlatform(), bus)
    ov.handle(UserInputEvent("key", 1000, "escape"))
    ov.handle(UserInputEvent("key", 1900, "Escape"))
    (ev,) = drain(q)
    assert ev.reason == "double_escape"


def test_escapes_too_far_apart_do_not_stop():
    bus = EventBus()
    q = bus.subscribe(StopRequested)
    ov = HumanOverride(FakePlatform(), bus)
    ov.handle(UserInputEvent("key", 0, "escape"))
    ov.handle(UserInputEvent("key", 1001, "escape"))  # just over 1.0 s: becomes the new first
    assert drain(q) == []
    ov.handle(UserInputEvent("key", 1500, "esc"))  # pairs with the one at 1001
    assert len(drain(q)) == 1


def test_triple_escape_stops_once_and_other_keys_dont_count():
    bus = EventBus()
    q = bus.subscribe(StopRequested)
    ov = HumanOverride(FakePlatform(), bus)
    for t in (0, 100, 200):
        ov.handle(UserInputEvent("key", t, "escape"))
    assert len(drain(q)) == 1
    ov.handle(UserInputEvent("key", 5000, "escape"))
    ov.handle(UserInputEvent("key", 5100, "a"))
    ov.handle(UserInputEvent("mouse", 5150))
    assert drain(q) == []
    ov.handle(UserInputEvent("key", 5200, "escape"))  # still within 1 s of the 5000 one
    assert len(drain(q)) == 1


async def test_double_escape_via_fake_platform_cancels_a_pause():
    p, bus = FakePlatform(), EventBus()
    gate = RuleSafetyGate(bus, pause_s=5.0, cancel_on_interrupt=False)
    ov = HumanOverride(p, bus)
    runner = asyncio.create_task(ov.run())
    task = asyncio.create_task(
        gate.confirm(parse_line("click #e4"), SafetyDecision(Risk.CONFIRM, "", "Delete"))
    )
    while not gate.pending:
        await asyncio.sleep(0)
    p.push_user_input("key", "escape")
    p.push_user_input("key", "escape")
    assert await asyncio.wait_for(task, 1.0) is False
    assert gate.last_outcome == "stopped"
    runner.cancel()


async def test_any_click_cancels_a_pause_by_default():
    p, bus = FakePlatform(), EventBus()
    gate = RuleSafetyGate(bus, pause_s=5.0)
    runner = asyncio.create_task(HumanOverride(p, bus).run())
    task = asyncio.create_task(
        gate.confirm(parse_line("click #e4"), SafetyDecision(Risk.CONFIRM, "", "Delete"))
    )
    while not gate.pending:
        await asyncio.sleep(0)
    p.push_user_input("mouse")
    assert await asyncio.wait_for(task, 1.0) is False
    assert gate.last_outcome == "interrupted"
    runner.cancel()


def test_counters():
    bus = EventBus()
    ov = HumanOverride(FakePlatform(), bus, debounce_ms=0)
    ov.handle(UserInputEvent("key", 0, "escape"))
    ov.handle(UserInputEvent("key", 10, "escape"))
    assert ov.interrupts == 2 and ov.stops == 1


def test_small_pointer_drift_is_not_a_takeover_but_a_real_move_is():
    # First real-voice run: every spoken task was cancelled at once by a hand on the trackpad.
    from vocenna.core.events import EventBus, UserInterrupted
    from vocenna.core.platform import UserInputEvent
    from vocenna.platforms.fake import FakePlatform
    from vocenna.safety.override import HumanOverride

    bus = EventBus()
    q = bus.subscribe(UserInterrupted)
    ov = HumanOverride(FakePlatform(), bus)
    for i in range(10):  # 10 moves of 3 pt each: a resting hand
        ov.handle(UserInputEvent("mouse", 1000.0 + i * 50, action="move", x=500.0 + i * 3, y=400.0))
    assert q.empty()
    for i in range(6):  # 6 moves of 40 pt each inside half a second: reaching for the mouse
        ov.handle(UserInputEvent("mouse", 3000.0 + i * 50, action="move", x=500.0 + i * 40, y=400.0))
    assert q.qsize() == 1

    for action in ("click", "scroll", "drag", ""):
        ov2 = HumanOverride(FakePlatform(), bus)
        ov2.handle(UserInputEvent("mouse", 9000.0, action=action, x=1.0, y=1.0))
    assert q.qsize() == 5  # each of these is deliberate straight away


def test_slow_drift_over_a_long_time_never_adds_up():
    from vocenna.core.events import EventBus, UserInterrupted
    from vocenna.core.platform import UserInputEvent
    from vocenna.platforms.fake import FakePlatform
    from vocenna.safety.override import HumanOverride

    bus = EventBus()
    q = bus.subscribe(UserInterrupted)
    ov = HumanOverride(FakePlatform(), bus)
    for i in range(100):  # 5 pt every 400 ms: 500 pt in total, but never 140 pt within 0.7 s
        ov.handle(UserInputEvent("mouse", 1000.0 + i * 400, action="move", x=100.0 + i * 5, y=100.0))
    assert q.empty()



def test_while_talking_scrolls_and_drift_do_not_take_over_but_clicks_and_keys_do():
    """16 Dec: scrolls and drift while giving an instruction cancelled it six times in one session."""
    bus = EventBus()
    q = bus.subscribe(UserInterrupted)
    talking = [True]
    ov = HumanOverride(FakePlatform(), bus, speaking=lambda: talking[0])
    ov.handle(UserInputEvent(kind="mouse", action="scroll", at_ms=0))
    for i in range(5):  # 200 pt of drift: more than the normal 140, less than while talking
        ov.handle(UserInputEvent(kind="mouse", action="move", at_ms=10 + i * 50, x=100 + i * 50, y=100))
    assert drain(q) == []
    ov.handle(UserInputEvent(kind="mouse", action="click", at_ms=400, x=300, y=100))
    ov.handle(UserInputEvent(kind="key", key="a", at_ms=500))
    assert [e.kind for e in drain(q)] == ["mouse", "key"]
    talking[0] = False  # long after they stopped talking, a scroll takes over again
    ov.handle(UserInputEvent(kind="mouse", action="scroll", at_ms=5000))
    assert [e.detail for e in drain(q)] == ["scroll"]


def test_moving_vocennas_flower_is_not_taking_over():
    bus = EventBus()
    q = bus.subscribe(UserInterrupted)
    ov = HumanOverride(FakePlatform(), bus, ours=lambda x, y: x < 50)
    mouse = lambda at, what, x: ov.handle(UserInputEvent("mouse", at, action=what, x=x, y=0))
    mouse(0, "click", 10)
    for i in range(1, 40):
        mouse(i * 20, "drag", 10 + 20 * i)
    mouse(1000, "click", 800)  # the button goes up far from where the flower was
    assert drain(q) == []
    mouse(2000, "click", 800)  # and the next one is theirs again
    assert [e.detail for e in drain(q)] == ["click"]
