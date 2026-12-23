"""Which words are picked up while someone speaks, and answers by click: real LiveMode, Conductor, Agent,
TaskRunner and safety gate, with a scripted recogniser and planner."""

from __future__ import annotations

import asyncio

import pytest
from test_live_realtime import Planner, Session
from words import Words

from tezdive.core.events import (
    NeedsConfirmation,
    SpeechFinal,
    SpeechPartial,
    StepHeard,
    StripClicked,
    TaskStatus,
    UserInterrupted,
)
from tezdive.core.interfaces import SafetyDecision
from tezdive.core.types import Action, ActionKind, Risk
from tezdive.live.clauses import ClauseCutter, lead_words
from tezdive.overlay.bridge import OverlayBridge
from tezdive.safety.gate import RuleSafetyGate


class Watched(Session):
    """A session that keeps which of the words were being worked on, each time that changed."""

    async def __aenter__(self):
        self.shown = []  # {"text", "marks": [[start, end, state, step]], "speaking"}
        self.bridge = OverlayBridge(self.bus, self, live=True)
        await super().__aenter__()
        q = self.bus.subscribe(SpeechPartial, SpeechFinal, StepHeard)
        self.tasks += [asyncio.create_task(self.bridge.run()), asyncio.create_task(self._watch(q))]
        return self

    async def _watch(self, q):
        words, speaking = Words(-1), False
        while True:
            ev = await q.get()
            if isinstance(ev, StepHeard):
                if ev.utterance_id == words.utterance:
                    words.mark(ev.step, ev.first, ev.last, ev.state)
            else:
                if ev.utterance_id != words.utterance:
                    words = Words(ev.utterance_id)
                words.set_text(ev.text)
                speaking = isinstance(ev, SpeechPartial)
            self.shown.append({"text": words.text, "marks": words.spans(), "speaking": speaking})

    def send(self, msg):
        pass

    def stages(self):
        """Each different set of marks, as [(words, state), ...]."""
        out = []
        for m in self.shown:
            now = [(m["text"][a:b].lower().strip(".,"), s) for a, b, s, _ in m["marks"]]
            if now and (not out or out[-1] != now):
                out.append(now)
        return out


async def test_each_part_is_marked_while_it_is_done_and_underlined_after():
    async with Watched(Planner()) as s:
        await s.say("Open Chrome and go to YouTube, then open my notes.")
        stages = s.stages()
        assert [("open chrome", "now")] in stages or [("open chrome", "done")] in stages
        assert stages[-1] == [("open chrome", "done"), ("go to youtube", "done"), ("open my notes", "done")]
        # some of it was marked while there were words still to come
        early = next(m for m in s.shown if m["marks"])
        assert "notes" not in early["text"]


async def test_marks_are_right_when_the_recogniser_rewrites_what_it_sent():
    async with Watched(Planner()) as s:
        await s.say("open chrome start you tube and then open notes",
                    final="Open Chrome, start YouTube, and then open Notes.")
        last = [m for m in s.shown if m["marks"]][-1]
        assert last["text"] == "Open Chrome, start YouTube, and then open Notes."
        assert next(last["text"][a:b].strip(".,") for a, b, _, _ in last["marks"]) == "Open Chrome"
        assert last["text"][last["marks"][-1][0]:].startswith("open Notes")


async def test_a_planned_request_is_marked_as_the_planner_takes_it_and_done_when_it_has_caught_up():
    planner = Planner([("second tab", True, 'open "https://maps.google.com"\n')])
    async with Watched(planner) as s:
        await s.say("In the second tab open the map of Brighton, and then make a list of the trains to it.")
        states = [dict(st) for st in s.stages()]
        assert states, "nothing was marked"
        assert any("now" in st.values() for st in states)
        ends = [st for _, st in s.stages()[-1]]
        assert ends[0] == "done"


async def test_the_parts_of_one_long_request_are_underlined_one_by_one_while_it_is_spoken():
    maps, pix = 'open "https://maps.google.com"', 'open "https://pixabay.com"'
    planner = Planner([("the weather", False, 'done "All open."'), ("Pixabay", True, f"{maps}\n{pix}"),
                       ("open the map", True, maps)])
    async with Watched(planner) as s:
        await s.say("In the first tab open the map. In the second, the weather for Saturday, and in the third one "
                    "open Pixabay, and then put all of them side by side.")
        first = ("in the first tab open the map", "done")
        while_speaking = [m for m in s.shown if m["speaking"] and len(m["marks"]) > 1]
        assert any(m["marks"][0][2] == "done" and m["marks"][1][2] == "now" for m in while_speaking), s.stages()
        assert any(stage[0] == first for stage in s.stages())
        assert {st for _, st in s.stages()[-1]} == {"done"}


@pytest.mark.parametrize("clause, lead", [
    ("and then go to YouTube", 2), ("go to YouTube", 0), ("um, can you please open Safari", 4), ("then Gmail", 1)])
def test_joining_words_are_not_marked(clause, lead):
    assert lead_words(clause) == lead


def test_the_cutter_knows_where_its_steps_were():
    text = "Okay, open Chrome and then go to YouTube and find a video on bikes."
    cutter = ClauseCutter()
    cutter.finish(text)
    words = text.split()
    assert [" ".join(words[a:b]) for a, b in cutter.spans] == ["open Chrome", "go to YouTube", "find a video on bikes."]
    assert len(cutter.spans) == len(cutter.given)


# ---------------------------------------------------------------- yes by click


SEND = SafetyDecision(Risk.CONFIRM, "send: 'Send' matches 'send'", "Click 'Send' in Mail")


async def asked(s, safety):
    q = s.bus.subscribe(NeedsConfirmation)
    task = asyncio.create_task(safety.confirm(Action(ActionKind.CLICK), SEND))
    return task, await asyncio.wait_for(q.get(), 2)


async def test_a_click_answers_only_the_request_it_was_shown_for():
    async with Watched(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        first, ev1 = await asked(s, safety)
        s.bus.publish(StripClicked("no", ref=str(ev1.id)))
        assert await asyncio.wait_for(first, 2) is False
        second, ev2 = await asked(s, safety)
        for late in (str(ev1.id), "", "0"):
            s.bus.publish(StripClicked("yes", ref=late))  # a second click on the old card
        await asyncio.sleep(0.05)
        assert not second.done()
        s.bus.publish(StripClicked("yes", ref=str(ev2.id)))
        assert await asyncio.wait_for(second, 2) is True
        assert s.conductor.decisions == []  # it went straight to the gate


async def test_with_the_strip_the_hand_on_the_mouse_is_not_a_no_and_the_card_waits():
    """The way to the button is a mouse move, which used to count as taking over."""
    safety = RuleSafetyGate(mode="approve")
    async with Watched(Planner(), safety=safety) as s:
        safety.bus = s.bus
        s.agent._clickable = True
        await s.agent.start_task("open Notes")
        assert safety.answer_by_hand and safety.approve_timeout_s == 300
        task, ev = await asked(s, safety)
        s.bus.publish(UserInterrupted("mouse", "move"))
        await asyncio.sleep(0.05)
        assert not task.done()
        s.bus.publish(StripClicked("yes", ref=str(ev.id)))
        assert await asyncio.wait_for(task, 2) is True


async def test_a_correction_takes_the_request_away_instead_of_waiting_for_ever():
    async with Watched(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        s.agent.running_instruction = lambda: "write to Maya"

        async def steer(text):
            s.told = text
        s.agent.steer = steer
        task, ev = await asked(s, safety)
        await s.conductor.on_event(ev)
        await s.conductor.hear("No, send it to Bob instead")
        assert await asyncio.wait_for(task, 2) is False and "Bob" in s.told
        del s.agent.running_instruction


async def test_a_spoken_yes_takes_the_buttons_away_before_it_lets_the_click_through():
    async with Watched(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        order = []

        async def clear():
            order.append(("cleared", safety.pending))
        s.agent.clear_strip = clear
        task, ev = await asked(s, safety)
        await s.conductor.on_event(ev)
        await asyncio.sleep(0.32)
        assert await s.conductor.hear("yes") == "approve"
        assert order == [("cleared", True)] and await task is True


@pytest.mark.parametrize("said, allowed", [
    ("Yes.", True), ("Go ahead.", True), ("Go ahead and stop it.", False), ("Do it, and then close it. No.", False),
    ("No, don't.", False), ("Don't do it.", False), ("No. Okay.", False), ("yes no", False), ("not okay", False)])
async def test_a_refusal_never_counts_as_a_yes(said, allowed):
    async with Watched(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        task, _ev = await asked(s, safety)
        await asyncio.sleep(0.32)
        await s.say(said)
        await asyncio.sleep(0.05)
        assert (task.done() and task.result()) is allowed
        task.cancel()


async def test_a_click_on_a_choice_is_the_same_as_saying_it_and_only_once():
    async with Watched(Planner()) as s:
        said = []

        async def steer(text):
            said.append(text)
        s.agent.steer = steer
        await s.conductor.on_event(TaskStatus("t9", "needs_input", "Which Sam? Sam Okafor or Sam Reyes"))
        await s.conductor.on_event(StripClicked("choose", "Sam Reyes", "t8"))
        assert said == []
        await s.conductor.on_event(StripClicked("choose", "Sam Reyes", "t9"))
        await s.conductor.on_event(TaskStatus("t10", "running", "Sam Reyes"))
        await s.conductor.on_event(StripClicked("choose", "Sam Okafor", "t9"))
        assert said == ["Sam Reyes"]


async def test_carry_on_works_only_after_they_took_over():
    async with Watched(Planner()) as s:
        calls = []

        async def resume(note="continue"):
            calls.append(note)
        s.agent.resume = resume
        await s.conductor.on_event(StripClicked("carry_on"))
        assert calls == []
        await s.conductor.on_event(TaskStatus("t1", "stopped", "user took over"))
        await s.conductor.on_event(StripClicked("carry_on"))
        assert calls == ["continue"]


async def test_words_that_are_for_nobody_are_never_marked():
    async with Watched(Planner()) as s:
        s.bus.publish(SpeechPartial("thank you", 1, stable=""))
        s.bus.publish(SpeechFinal("Thank you.", 1))
        await asyncio.sleep(0.1)
        assert s.stages() == []


# ---------------------------------------------------------------- marks and acting before the end, together


def test_a_step_cut_early_keeps_its_place_when_its_words_are_rewritten():
    moves = []
    cutter = ClauseCutter(moved=lambda old, new: moves.append((old, new)))
    early = "so open um Chrome, start"
    cutter.take_words(*cutter.open_clause(early, lambda c: c == "open Chrome"), early)
    assert cutter.spans == [(1, 4)]
    final = "So open Chrome, start YouTube."
    assert cutter.finish(final) == ["start YouTube"]
    assert [" ".join(final.split()[a:b]) for a, b in cutter.spans] == ["open Chrome,", "start YouTube."]
    assert moves == [((1, 4), (1, 3))]


def test_a_step_given_back_leaves_its_words_to_the_step_they_turn_out_to_be():
    moves = []
    cutter = ClauseCutter(moved=lambda old, new: moves.append((old, new)))
    early = "open Chrome, don't"
    cutter.take_words(*cutter.open_clause(early, lambda c: c == "open Chrome"), early)
    final = "Open Chromium don't close the tab."
    assert cutter.finish(final) == ["Open Chromium don't close the tab"]
    assert moves == [((0, 2), None)]
    assert cutter.spans == [(0, 0), (0, 6)] and len(cutter.given) == 2


async def test_the_mark_goes_with_a_step_that_moved_and_away_when_it_is_given_back():
    async with Watched(Planner()) as s:
        q = s.bus.subscribe(StepHeard)
        c = s.conductor
        c._picked_up((1, 1, 4), "next", "open Chrome")
        c.moved(1, (1, 4), (1, 3))
        c.moved(1, (1, 3), None)
        c.moved(1, (1, 3), (2, 5))  # nobody's any more
        got = [q.get_nowait() for _ in range(q.qsize())]
        assert [(e.first, e.last, e.state) for e in got] == [(1, 4, "waiting"), (1, 3, "waiting"), (1, 3, "plain")]
        assert len({e.step for e in got}) == 1


async def test_a_yes_begun_before_the_question_neither_approves_nor_takes_the_buttons_away():
    async with Watched(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        cleared = []

        async def clear():
            cleared.append(1)
        s.agent.clear_strip = clear
        s.bus.publish(SpeechPartial("Yes", 1))
        await asyncio.sleep(0.02)
        task, _ev = await asked(s, safety)
        s.bus.publish(SpeechFinal("Yes.", 1))
        await asyncio.sleep(0.05)
        assert not task.done() and not cleared
        await asyncio.sleep(0.3)
        s.bus.publish(SpeechFinal("Yes. Send it.", 2))  # one answer in two sentences
        assert await asyncio.wait_for(task, 2) is True and cleared == [1]


async def test_a_no_clicked_while_a_yes_is_being_acted_on_wins_and_the_yes_goes_to_nothing_else():
    async with Watched(Planner()) as s:
        s.conductor.safety = safety = RuleSafetyGate(s.bus, mode="approve")
        first, ev1 = await asked(s, safety)
        later = []

        async def clear():
            await s.conductor.clicked(StripClicked("no", ref=str(ev1.id)))
            later.append(await asked(s, safety))
        s.agent.clear_strip = clear
        await s.conductor.on_event(ev1)
        await asyncio.sleep(0.32)
        assert await s.conductor.hear("yes") == "ignore"
        await asyncio.sleep(0.02)
        assert first.result() is False and not later[0][0].done()
        later[0][0].cancel()


async def test_words_whose_end_was_never_heard_are_not_underlined_as_done():
    async with Watched(Planner([("", True, "ignore")])) as s:
        s.mode.silence_s = 0.2
        text = "Open the report from Ana, the left one"
        s.bus.publish(SpeechPartial(text, 1, stable=text))
        await asyncio.sleep(0.6)
        assert not s.agent.running_instruction()
        assert any(st == "now" for stage in s.stages() for _, st in stage)
        assert not any(st == "done" for stage in s.stages() for _, st in stage)
