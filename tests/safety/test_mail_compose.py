"""The owner's demo of 16 Dec 2026, an email from Gmail in live mode, as tests.

1. Enter in an email body is a new line, not a send; lines typed into a chat box or an email body
   go in with Shift+Enter between them (a last Enter stays a send where it is one).
2. (prompt) The planner does not ask before a send the user asked for.
3. (test_countdown.py) "Cool, yeah, go ahead, send it" during the count sends it.
4. Gmail folds the To field away once the Subject is typed: the count on the Send button (and its
   ring) must still be shown, not the card that waits for an explicit yes."""

from __future__ import annotations

import asyncio

import pytest

from tezdive.core.events import Countdown, EventBus, LiveState, NeedsConfirmation, TaskStatus
from tezdive.core.protocol import parse_line
from tezdive.core.types import Action, ActionKind, AXSnapshot, Rect, Risk, UIElement
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.prompt import build_system_prompt
from tezdive.decide.runner import _CONVERSATION_RULE, TaskRunner
from tezdive.decide.settle import NoSettler
from tezdive.overlay.bridge import OverlayBridge
from tezdive.platforms.fake import FakePlatform
from tezdive.safety.gate import RuleSafetyGate

N, C = Risk.NORMAL, Risk.CONFIRM
SEND = Rect(1007, 917, 72, 36)  # where Gmail's Send button was in the demo


def gmail(*, to: bool = True, subject_id: str = "e51", focused: str = "e56") -> dict[str, UIElement]:
    """Gmail's compose box in Chrome, as read in the demo (the body is an AXTextArea)."""
    els = [
        UIElement("e37", "button", "Compose: city population", bounds=Rect(991, 508, 450, 40)),
        UIElement("e46", "textfield", "To recipients", "demo@gmail.com", bounds=Rect(1031, 550, 344, 36),
                  extra={"ax_role": "AXComboBox"}) if to else None,
        UIElement(subject_id, "textfield", "Subject", "city population", bounds=Rect(1007, 592, 418, 20),
                  extra={"ax_role": "AXTextField"}),
        UIElement("e56", "textfield", "Message Body", "City populations", bounds=Rect(1007, 630, 418, 266),
                  extra={"ax_role": "AXTextArea"}),
        UIElement("e57", "button", "Send (⌘Enter)", bounds=SEND),
    ]
    out = {el.id: el for el in els if el is not None}
    for el in out.values():
        el.focused = el.id == focused
    return out


def snap(app: str = "Google Chrome", **kw) -> AXSnapshot:
    return AXSnapshot(app, "Inbox (102) - Gmail", gmail(**kw))


def chat(app: str = "Google Chrome", name: str = "Type a message") -> AXSnapshot:
    box = UIElement("e9", "textfield", name, "", focused=True, bounds=Rect(400, 800, 600, 64),
                    extra={"ax_role": "AXTextArea"})
    return AXSnapshot(app, "WhatsApp", {"e9": box, "e10": UIElement("e10", "button", "Send", bounds=Rect(1010, 810, 40, 40))})


def risk(gate: RuleSafetyGate, line: str | Action, s: AXSnapshot) -> Risk:
    return gate.assess(parse_line(line) if isinstance(line, str) else line, s).risk


# ------------------------------------------------------------------ 1. a new line is not a send

def test_enter_in_an_email_body_is_a_new_line_but_cmd_enter_still_sends():
    g = RuleSafetyGate()
    assert risk(g, "key enter", snap()) == N
    assert risk(g, Action(ActionKind.TYPE, text="Tokyo: 33.3 million\n"), snap()) == N
    assert risk(g, "key cmd+enter", snap()) == C
    assert risk(g, "click #e57", snap()) == C


def test_a_tall_field_just_below_a_subject_line_is_an_email_body_whatever_its_name():
    g = RuleSafetyGate()
    s = snap()
    s.elements["e56"].name = "Message"
    assert risk(g, "key enter", s) == N
    s.elements["e51"].bounds = Rect(1007, 200, 418, 20)  # a subject far above: some other thing's
    assert risk(g, "key enter", s) == C


@pytest.mark.parametrize("s", [chat(), chat("Slack", "Message #general"), chat("WhatsApp", "Message body")],
                         ids=["web chat box", "Slack", "chat app"])
def test_enter_in_a_chat_box_still_counts_as_a_send(s):
    g = RuleSafetyGate()
    assert risk(g, "key enter", s) == C
    assert risk(g, Action(ActionKind.TYPE, text="see you\n"), s) == C
    assert risk(g, Action(ActionKind.TYPE, text="see you\nat one"), s) == N
    assert g.soft_newlines(Action(ActionKind.TYPE, text="a\nb"), s)


def test_soft_new_lines_only_where_enter_could_send():
    g = RuleSafetyGate()
    assert g.soft_newlines(Action(ActionKind.TYPE, text="a\nb"), snap())
    notes = AXSnapshot("Notes", "n", {"e1": UIElement("e1", "textfield", "Body", focused=True,
                                                      bounds=Rect(0, 0, 500, 400), extra={"ax_role": "AXTextArea"})})
    assert not g.soft_newlines(Action(ActionKind.TYPE, text="a\nb"), notes)


def platform_with(s: AXSnapshot) -> FakePlatform:
    p = FakePlatform()
    p.app, p.window, p.elements = s.app, s.window, dict(s.elements)
    return p


def typed(platform: FakePlatform) -> list[tuple[str, str, str | None]]:
    return [(a.kind.value, a.text, a.target.element if a.target else None) for a in platform.performed]


async def test_lines_typed_into_the_email_body_go_in_with_shift_enter_and_nothing_is_asked():
    g = RuleSafetyGate(mode="approve", approve_timeout_s=0.2)
    p = platform_with(snap())
    lines = 'type "Tokyo: 33.3 million\\nDelhi: 30.4 million\\n\\nBye" into #e56\nkey enter\ndone "written"'
    out = await asyncio.wait_for(TaskRunner(p, FakePlanner([lines]), safety=g, settler=NoSettler()).run("write", "t1"), 5)
    assert out.state == "done" and g.last_outcome == ""  # nothing was asked
    assert typed(p) == [("type", "Tokyo: 33.3 million", "e56"), ("key", "shift+enter", None),
                        ("type", "Delhi: 30.4 million", None), ("key", "shift+enter", None),
                        ("key", "shift+enter", None), ("type", "Bye", None), ("key", "enter", None)]


async def test_in_a_chat_box_the_lines_are_soft_and_a_last_enter_is_still_the_send_that_is_asked_about():
    g = RuleSafetyGate(mode="approve", approve_timeout_s=0.2)
    p = platform_with(chat())
    planner = FakePlanner(['type "see you\\nat one\\n" into #e9\n', 'done "not sent"'])
    await asyncio.wait_for(TaskRunner(p, planner, safety=g, settler=NoSettler()).run("tell her", "t1"), 5)
    assert g.last_outcome == "timeout_denied" and p.performed == []  # no yes, nothing typed
    g = RuleSafetyGate(mode="pause", pause_s=0.01)
    p = platform_with(chat())
    planner = FakePlanner(['type "see you\\nat one\\n" into #e9\ndone "sent"'])
    await asyncio.wait_for(TaskRunner(p, planner, safety=g, settler=NoSettler()).run("tell her", "t1"), 5)
    assert typed(p) == [("type", "see you", "e9"), ("key", "shift+enter", None), ("type", "at one", None),
                        ("type", "\n", None)]


# ------------------------------------------------------------------ 2. no asking before the send

def test_the_planner_is_told_how_to_write_new_lines_and_not_to_ask_before_sending():
    prompt = build_system_prompt("macos")
    assert "shift+enter" in prompt and "\\n in the quotes" in prompt
    assert 'never ask "Should I send it?"' in _CONVERSATION_RULE and "guessed who it goes to" in _CONVERSATION_RULE


# ------------------------------------------------------------------ 4. the count, when Gmail folds the To field

def countdown_gate(bus: EventBus, total: float = 0.3) -> RuleSafetyGate:
    g = RuleSafetyGate(bus, mode="countdown", countdown_s=total, approve_timeout_s=30)
    g.voiceover = lambda: False
    g.heard_from_user("send this population information to my demo@gmail.com")
    return g


async def test_once_gmail_folds_the_to_field_the_send_still_counts_down_on_the_send_button():
    bus = EventBus()
    counts, asks = bus.subscribe(Countdown), bus.subscribe(NeedsConfirmation)
    g = countdown_gate(bus)
    p = platform_with(snap(focused="e51"))

    def fold(action: Action, platform: FakePlatform) -> None:
        if action.kind == ActionKind.TYPE and action.target and action.target.element == "e56":
            platform.elements.pop("e46", None)  # typing in the body folds the To field away

    perform = p.perform

    async def performed(action, snapshot=None):
        res = await perform(action, snapshot)
        fold(action, p)
        return res
    p.perform = performed  # type: ignore[method-assign]
    planner = FakePlanner(['type "City populations" into #e56\n', "click #e57\n", 'done "sent"'])
    out = await asyncio.wait_for(TaskRunner(p, planner, safety=g, bus=bus, settler=NoSettler()).run("send it", "t1"), 5)
    assert out.state == "done" and "e46" not in p.elements
    ask = asks.get_nowait()
    assert ask.must_approve is False and ["To", "demo@gmail.com"] in ask.card["rows"]
    seen = []
    while not counts.empty():
        seen.append(counts.get_nowait())
    assert seen[0].state == "counting" and seen[0].target == SEND and seen[0].seconds_left == 0.3
    assert seen[0].what == "Send to demo@gmail.com, about city population"
    assert seen[-1].state == "done" and g.last_outcome == "countdown_done"  # the full count, then the click
    assert [a.target.element for a in p.performed if a.kind == ActionKind.CLICK] == ["e57"]


async def test_a_to_field_never_seen_or_seen_on_another_draft_still_needs_the_yes():
    for seen_first in (None, snap(subject_id="e99")):
        bus = EventBus()
        asks = bus.subscribe(NeedsConfirmation)
        g = countdown_gate(bus)
        g.approve_timeout_s = 0.05
        if seen_first is not None:
            g.assess(parse_line('type "x" into #e99'), seen_first)  # another draft, with its own Subject
        folded = snap(to=False)
        d = g.assess(parse_line("click #e57"), folded)
        assert await g.confirm(parse_line("click #e57"), d) is False
        ask = asks.get_nowait()
        assert ask.must_approve is True and "can't read who" in str(ask.card["rows"])


async def test_the_overlay_is_told_to_draw_the_ring_round_the_send_button_and_point_at_it():
    class Sink:
        def __init__(self):
            self.sent = []

        def send(self, message):
            self.sent.append(message)

    bus, sink = EventBus(), Sink()
    bridge = OverlayBridge(bus, sink, live=True)
    bridge.handle(LiveState("listening"))
    g = countdown_gate(bus, total=0.2)
    g.task_id = "t21"
    g.assess(parse_line('type "x" into #e56'), snap())  # the To field, while it shows
    events = bus.subscribe(Countdown, TaskStatus)
    click = parse_line("click #e57")
    assert await g.confirm(click, g.assess(click, snap(to=False))) is True
    while not events.empty():
        bridge.handle(events.get_nowait())
    rings = [m for m in sink.sent if m.get("t") == "strip" and m.get("state") == "countdown"]
    assert rings and rings[0]["phase"] == "counting" and rings[0]["target"] == [1007, 917, 72, 36]
    assert {"t": "point", "x": 1043.0, "y": 935.0, "press": False} in sink.sent


# ------------------------------------------------------------------ 3. an answer said over a held question

async def test_a_go_word_said_over_a_held_question_reaches_the_planner_at_once():
    """16 Dec: the planner asked "Should I send it?" while the owner was talking; the question
    was held until they stopped, and their "Now you can send it." must still be acted on."""
    bus = EventBus()
    said = bus.subscribe(TaskStatus)
    planner = FakePlanner(['ask "The email is ready. Should I send it now?"\n', 'click #e57\n', 'done "Sent."\n'])
    g = RuleSafetyGate(mode="pause", pause_s=0.01)
    p = platform_with(snap())
    runner = TaskRunner(p, planner, safety=g, bus=bus, settler=NoSettler(), conversation=True)
    runner.user_speaking = True
    task = asyncio.create_task(runner.run("send it to demo@gmail.com", "t1"))
    for _ in range(600):
        if len(planner.calls) == 1 and runner._unsaid:
            break
        await asyncio.sleep(0.005)
    assert runner._unsaid  # held: they are talking
    assert await runner.add("Well, sounds good. Now you can send it.")
    runner.user_speaking = False
    out = await asyncio.wait_for(task, 5)
    assert out.state == "done" and "Now you can send it" in [m for m in planner.calls[1].messages if m.role == "user"][-1].text
    assert [a.target.element for a in p.performed] == ["e57"]
    states = []
    while not said.empty():
        states.append(said.get_nowait().state)
    assert "needs_input" not in states  # the held question was never put to them: it was answered
