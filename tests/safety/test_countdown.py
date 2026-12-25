"""The countdown that replaced "wait for a yes" in live mode (the owner's decision, 2026-12-16):
a risky step is done when the count runs out, at once on a go word, never after a refusal, and
anything else heard or any hand movement pauses it until a go word or "resume"."""

from __future__ import annotations

import asyncio

import pytest

from vocenna.agent import Agent
from vocenna.core.events import (
    Countdown,
    EventBus,
    NeedsConfirmation,
    SpeechFinal,
    SpeechPartial,
    StopRequested,
    StripClicked,
    UserInterrupted,
)
from vocenna.core.interfaces import SafetyDecision
from vocenna.core.platform import UserInputEvent
from vocenna.core.protocol import parse_line
from vocenna.core.types import AXSnapshot, Rect, Risk, UIElement, now_ms
from vocenna.live.conductor import Conductor
from vocenna.live.mode import LiveMode
from vocenna.platforms.fake import FakePlatform
from vocenna.safety.gate import RuleSafetyGate
from vocenna.safety.override import HumanOverride

TOTAL = 0.4  # seconds of count, here
CLICK = parse_line("click #e4")


def draft(to: str = "Ana <ana@example.com>") -> AXSnapshot:
    els = {el.id: el for el in (
        UIElement("e1", "textfield", "To", to), UIElement("e2", "textfield", "Subject", "Lunch"),
        UIElement("e3", "textarea", "Body", "See you at one", focused=True),
        UIElement("e4", "button", "Send", bounds=Rect(300, 500, 70, 24)))}
    return AXSnapshot("Mail", "Lunch", els)


def gate(bus=None, *, said="write the mail to Ana and send it", total=TOTAL, to="Ana <ana@example.com>"):
    g = RuleSafetyGate(bus, mode="countdown", countdown_s=total, approve_timeout_s=30)
    g.voiceover = lambda: False
    if said:
        g.heard_from_user(said)
    decision = g.assess(CLICK, draft(to))
    assert decision.risk == Risk.CONFIRM
    return g, decision


async def started(g, decision):
    task = asyncio.create_task(g.confirm(CLICK, decision))
    while not g.pending:
        await asyncio.sleep(0)
    return task


def counts(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


async def test_silence_acts_when_the_count_runs_out_and_the_ring_is_told_everything():
    bus = EventBus()
    q, asks = bus.subscribe(Countdown), bus.subscribe(NeedsConfirmation)
    g, d = gate(bus)
    g.task_id = "t7"
    t0 = now_ms()
    assert await g.confirm(CLICK, d) is True
    assert now_ms() - t0 >= TOTAL * 1000 - 5 and g.last_outcome == "countdown_done"
    seen = counts(q)
    assert seen[0].state == "counting" and seen[0].seconds_left == TOTAL and seen[0].total == TOTAL
    assert seen[-1].state == "done" and seen[0].task_id == "t7"
    assert seen[0].what == "Send to Ana <ana@example.com>, about Lunch"
    assert seen[0].target == Rect(300, 500, 70, 24)
    assert asks.get_nowait().must_approve is False


@pytest.mark.parametrize("why", ["voiceover", "no ring", "guessed", "unreadable", "blocked"])
async def test_the_explicit_yes_stays_where_a_count_is_not_enough(why):
    bus = EventBus()
    q, asks = bus.subscribe(Countdown), bus.subscribe(NeedsConfirmation)
    g, d = gate(bus, said="send the mail to Push" if why == "guessed" else "write the mail to Ana",
                to="" if why == "unreadable" else "Ana <ana@example.com>")
    if why == "voiceover":
        g.voiceover = lambda: True
    elif why == "no ring":
        g.seen = False
    elif why == "blocked":
        d = SafetyDecision(Risk.BLOCKED, d.reason, d.preview)
    g.approve_timeout_s = TOTAL * 2
    assert await g.confirm(CLICK, d) is False
    assert g.last_outcome == "timeout_denied" and counts(q) == []
    assert asks.get_nowait().must_approve is True


@pytest.mark.parametrize("hand", [UserInterrupted("mouse", "move"), UserInterrupted("mouse", "click"),
                                  UserInterrupted("key")])
async def test_a_hand_pauses_it_and_a_paused_count_never_runs_out(hand):
    bus = EventBus()
    q = bus.subscribe(Countdown)
    g, d = gate(bus)
    task = await started(g, d)
    await asyncio.sleep(0.1)
    hand.at_ms = now_ms()
    bus.publish(hand)
    await asyncio.sleep(TOTAL * 2)
    assert not task.done() and g.countdown.state == "paused"
    left = g.countdown.seconds_left
    assert 0 < left < TOTAL - 0.05
    assert g.resume()
    assert await asyncio.wait_for(task, 2) is True and g.last_outcome == "countdown_done"
    states = [c.state for c in counts(q)]
    assert states[0] == "counting" and "paused" in states and states[-1] == "done"
    assert states.index("paused") < len(states) - states[::-1].index("counting") - 1


async def test_stop_and_cancel_end_it_with_nothing_done():
    for end in ("stop", "cancel"):
        bus = EventBus()
        q = bus.subscribe(Countdown)
        g, d = gate(bus)
        task = await started(g, d)
        if end == "stop":
            bus.publish(StopRequested())
        else:
            g.cancel()
        assert await asyncio.wait_for(task, 2) is False
        assert counts(q)[-1].state == "cancelled"


async def test_the_rings_buttons_answer_only_their_own_count():
    bus = EventBus()
    g, d = gate(bus)
    agent = Agent(FakePlatform(), None, bus=bus, safety=g)
    c = Conductor(agent, bus, safety=g)
    task = await started(g, d)
    assert await c.clicked(StripClicked("go_now", ref=str(g.asking - 1))) == ""
    await asyncio.sleep(0.01)
    assert g.countdown.state == "paused"  # a click on an old ring is still a hand: it waits
    g.pause("hmm")
    await asyncio.sleep(0.01)
    assert await c.clicked(StripClicked("resume", ref=str(g.asking))) == "resume"
    await asyncio.sleep(0.01)
    assert g.countdown.state == "counting"
    assert await c.clicked(StripClicked("go_now", ref=str(g.asking))) == "approve"
    assert await asyncio.wait_for(task, 2) is True and g.last_outcome == "approved"
    task = await started(g, d)
    assert await c.clicked(StripClicked("cancel", ref=str(g.asking))) == "deny"
    assert await asyncio.wait_for(task, 2) is False


def test_while_a_count_is_on_a_few_points_of_mouse_movement_pause_it():
    bus = EventBus()
    q = bus.subscribe(UserInterrupted)
    counting = [False]
    hand = HumanOverride(FakePlatform(), bus, close_watch=lambda: counting[0])
    for on in (False, True):
        counting[0] = on
        t = now_ms() + (0 if not on else 5000)
        for i in range(3):
            hand.handle(UserInputEvent("mouse", t + i * 20, action="move", x=100 + i * 4, y=100))
        assert (not q.empty()) is on
        counts(q)


# ------------------------------------------------------------------ 40 utterances, through live mode

GO, NO, WAITS = "sent", "cancelled", "waits"
TABLE = [
    # (what is said, seconds into the count it is said, seconds before saying it that it began, outcome)
    ("Yes.", 0.32, 0, GO), ("Yeah", 0.32, 0, GO), ("Yes, send it.", 0.32, 0, GO), ("Send it.", 0.32, 0, GO),
    ("Send now.", 0.32, 0, GO), ("Send it now.", 0.32, 0, GO), ("Go.", 0.32, 0, GO), ("Go now.", 0.32, 0, GO),
    ("Do it.", 0.32, 0, GO), ("Haan, bhejo.", 0.32, 0, GO), ("Bhejo.", 0.32, 0, GO), ("Okay.", 0.32, 0, WAITS),
    ("Go ahead.", 0.32, 0, GO), ("हाँ।", 0.32, 0, GO),
    ("No.", 0.32, 0, NO), ("Don't send it.", 0.32, 0, NO), ("Stop.", 0.32, 0, NO), ("Cancel.", 0.32, 0, NO),
    ("Wait.", 0.32, 0, NO), ("Nahi, mat bhejo.", 0.32, 0, NO), ("Ruko.", 0.32, 0, NO), ("Rehne do.", 0.32, 0, NO),
    ("Hold on.", 0.32, 0, NO), ("No, send it to Bob instead.", 0.32, 0, NO), ("No.", 0.05, 0, NO),
    ("Hmm.", 0.32, 0, WAITS), ("Yes mummy, I am coming.", 0.32, 0, WAITS),
    ("Okay, so who is it going to?", 0.32, 0, WAITS), ("Please.", 0.32, 0, WAITS), ("Sure.", 0.32, 0, WAITS),
    ("Yes, but change the time first.", 0.32, 0, WAITS), ("Who is Ana?", 0.32, 0, WAITS),
    ("Open Gmail.", 0.32, 0, WAITS), ("Go ahead and send the other one.", 0.32, 0, WAITS),
    ("Yes, and then open Gmail.", 0.32, 0, WAITS), ("Thank you.", 0.32, 0, WAITS),
    ("Yes.", 0.05, 0, WAITS),  # too soon to have read it: a yes to something else
    ("Send now.", 0.32, 0.6, WAITS),  # begun before the count was shown
    ("Yes, yes, one minute.", 0.32, 0, WAITS), ("Yes. Stop.", 0.32, 0, NO),
]


def test_the_table_has_forty_utterances():
    assert len(TABLE) == 40


async def one(text, at_s, began_ago, total=0.5):
    bus = EventBus()
    g, d = gate(bus, total=total)
    agent = Agent(FakePlatform(), None, bus=bus, safety=g)
    agent.conversation = True

    async def start(text, **_kw):
        return "t"
    agent.start_task = start
    c = Conductor(agent, bus, safety=g)
    mode = LiveMode(agent, c, lambda: None)
    mode.on, mode.unfinished_s = True, 0.05
    heard = bus.subscribe(SpeechPartial, SpeechFinal)
    tasks = [asyncio.create_task(t) for t in (c.watch(), mode._listen(heard))]
    asked = bus.subscribe(NeedsConfirmation)
    answer = asyncio.create_task(g.confirm(CLICK, d))
    await asked.get()
    try:
        await asyncio.sleep(at_s)
        words = text.split()
        for i in range(1, len(words) + 1):
            bus.publish(SpeechPartial(" ".join(words[:i]), 1, stable=" ".join(words[:i - 1])))
        bus.publish(SpeechPartial(text, 1, stable=text))
        bus.publish(SpeechFinal(text, 1, speech_end_ms=now_ms(), speech_start_ms=now_ms() - began_ago * 1000))
        await asyncio.sleep(total * 2.5)  # long after the count would have run out
        return GO if answer.done() and answer.result() else NO if answer.done() else WAITS
    finally:
        for t in (*tasks, answer):
            t.cancel()
        await asyncio.gather(*tasks, answer, return_exceptions=True)


async def test_forty_utterances_said_during_a_count():
    got = await asyncio.gather(*(one(text, at, ago) for text, at, ago, _ in TABLE))
    wrong = [(row[0], row[1], row[3], out) for row, out in zip(TABLE, got, strict=True) if out != row[3]]
    assert wrong == []


# What the owner said during the count on 16 Dec 2026: every one of them meant "send it now".
DEMO = [("Well, sounds good. Now you can send it.", GO), ("Cool. yeah, go ahead, send it.", GO),
        ("Okay send.", GO), ("Yes.", GO), ("Send it.", GO), ("Okay, yes, send it now please.", GO),
        ("Cool, but don't send it yet.", NO), ("Yeah, go ahead and send the other one.", WAITS)]


async def test_the_go_words_said_in_the_owners_demo_send_it_at_once():
    got = await asyncio.gather(*(one(text, 0.32, 0) for text, _ in DEMO))
    assert [(text, out) for (text, _), out in zip(DEMO, got, strict=True)] == DEMO


async def test_after_a_pause_a_go_word_sends_it():
    bus = EventBus()
    g, d = gate(bus, total=5.0)
    agent = Agent(FakePlatform(), None, bus=bus, safety=g)
    agent.conversation = True
    c = Conductor(agent, bus, safety=g)

    async def start(text, **_kw):
        return "t"
    agent.start_task = start
    task = await started(g, d)
    await asyncio.sleep(0.32)
    c.overheard(1, "hmm")
    await c.hear("Hmm, let me look.")
    await asyncio.sleep(0.02)
    assert g.countdown.state == "paused" and g.countdown.heard == "Hmm, let me look."
    assert await c.hear("Send now.") == "approve"
    assert await asyncio.wait_for(task, 2) is True


@pytest.mark.parametrize("changes, acts", [(False, True), (True, False)])
async def test_when_the_count_runs_out_the_screen_is_read_again_before_acting(changes, acts):
    from vocenna.decide.planners.fake import FakePlanner
    from vocenna.decide.runner import TaskRunner
    from vocenna.decide.settle import NoSettler

    bus = EventBus()
    g, _d = gate(bus)
    platform = FakePlatform()
    snap = draft()
    platform.app, platform.window, platform.elements = snap.app, snap.window, dict(snap.elements)
    hand = bus.subscribe(Countdown)

    async def meanwhile():
        await hand.get()  # the count has begun
        if changes:
            platform.elements = draft("Bob <bob@example.com>").elements
    side = asyncio.create_task(meanwhile())
    runner = TaskRunner(platform, FakePlanner(["click #e4\n", 'done "ok"']), safety=g, bus=bus, settler=NoSettler())
    await asyncio.wait_for(runner.run("write the mail to Ana and send it", "t1"), 5)
    side.cancel()
    assert len([a for a in platform.performed if a.kind.value == "click"]) == (1 if acts else 0)
