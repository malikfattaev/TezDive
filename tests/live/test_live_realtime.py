"""Acting while the user is still speaking: wordings from real sessions, streamed word by word
as a recogniser writes them, through the real LiveMode, Conductor, Agent and TaskRunner. No mic,
no model, no Mac. Time runs faster than speech, so only the order of things is checked here."""

from __future__ import annotations

import asyncio

import pytest
from scripted import speak_text

from tezdive.agent import Agent
from tezdive.core.events import ActionStarted, EventBus, SpeechFinal, SpeechPartial
from tezdive.core.russian import AppNames
from tezdive.core.types import Rect, UIElement
from tezdive.decide.router import RuleRouter
from tezdive.decide.settle import NoSettler
from tezdive.live.conductor import Conductor
from tezdive.live.mode import LiveMode
from tezdive.platforms.fake import FakePlatform

PACE = 0.06  # of real speed
INSTALLED = ["Chrome", "Safari", "Notes"]  # the programs on the Mac of these tests
LOOK = "You wrote done before seeing"  # the turn that checks what came of the last command


class Planner:
    """Answers with the first reply whose key is in the newest message."""

    def __init__(self, replies=()):
        self.replies, self.seen, self.active, self.most = list(replies), [], 0, 0
        self.agent = None  # whose requests these are
        self.pictures = []  # which of them came with one

    async def warm(self):
        pass

    async def stream(self, messages, max_tokens=800):
        text = messages[-1].text
        self.seen.append(text)
        self.pictures.append(bool(messages[-1].images))
        speaking = "STILL SPEAKING" in text or self.agent is not None and self.agent._session._gated
        self.active += 1
        self.most = max(self.most, self.active)
        try:
            await asyncio.sleep(0.7 * PACE)
            for key, while_speaking, reply in self.replies:
                if key in text and while_speaking == speaking:
                    yield reply
                    return
            yield "wait 0\n" if speaking else 'done "ok"\n'
        finally:
            self.active -= 1


class Session:
    def __init__(self, planner, safety=None):
        self.bus, self.platform, self.planner = EventBus(), FakePlatform(), planner
        self.platform.name = "macos"
        router = RuleRouter("macos")
        router.apps = AppNames(INSTALLED)
        for name, opened in (("youtube", "https://www.youtube.com"), ("gmail", "https://mail.google.com")):
            router.apps.learned.learn(name, opened)  # sites this user has opened before: the code knows none
        self.agent = Agent(self.platform, planner, router=router, bus=self.bus, safety=safety)
        self.agent.conversation, planner.agent = True, self.agent
        make = self.agent._make_runner

        def quick_runner():
            runner = make()
            runner.settler = NoSettler()
            return runner
        self.agent._make_runner = quick_runner
        self.conductor = Conductor(self.agent, self.bus, safety=safety, apps=INSTALLED)
        self.mode = LiveMode(self.agent, self.conductor, lambda: None)
        self.mode.on = True
        self.mode.unfinished_s = 0.2
        self.did = []  # (words said when it ran, line)
        self.words = 0

    async def __aenter__(self):
        heard = self.bus.subscribe(SpeechPartial, SpeechFinal)
        acts = self.bus.subscribe(ActionStarted)
        self.tasks = [asyncio.create_task(t) for t in (
            self.mode._listen(heard), self.conductor.watch(), self._record(acts))]
        await self.agent.start()
        return self

    async def __aexit__(self, *exc):
        await self.agent.close()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def _record(self, q):
        while True:
            ev = await q.get()
            if ev.action.kind.value not in ("wait", "done", "ignore"):
                self.did.append((self.words, ev.action.raw))

    async def say(self, text, n=1, **kw):
        def spoken(i, _word):
            self.words = i
        await speak_text(self.bus, text, n, pace=PACE, on_word=spoken, **kw)
        for _ in range(300):
            await asyncio.sleep(0.01)
            if not self.agent.running_instruction() and not self.conductor.queue:
                break
        else:
            raise AssertionError("still running")
        await asyncio.sleep(0.02)

    @property
    def lines(self):
        return [line for _, line in self.did]


YT, GM = 'open "https://www.youtube.com"', 'open "https://mail.google.com"'


@pytest.mark.parametrize("text, lines, first_by", [
    # (what is said, what runs in order, how many words may have been said when the first one runs)
    ("Open Chrome, start YouTube.", ['open "Chrome"', YT], 4),
    ("Open Chrome. Start YouTube.", ['open "Chrome"', YT], 4),
    ("open Chrome start YouTube", ['open "Chrome"', YT], 4),
    ("Open Chrome and start YouTube.", ['open "Chrome"', YT], 4),
    ("open Chrome and then Gmail", ['open "Chrome"', GM], 4),
    ("Okay, can you open Safari, open Gmail, and then open YouTube?", ['open "Safari"', GM, YT], 6),
    ("So let's do one thing, open my notes, um, and scroll down.", ['open "Notes"', "scroll down 8"], 10),
    ("Open Chrome, please.", ['open "Chrome"'], 3),
])
async def test_simple_steps_run_by_rule_while_the_rest_is_said(text, lines, first_by):
    async with Session(planner := Planner()) as s:
        await s.say(text)
        assert s.lines == lines
        assert s.did[0][0] <= first_by
        assert planner.seen == []


@pytest.mark.parametrize("text, line", [
    ("Close the tab.", "key cmd+w"),
    ("Scroll down.", "scroll down 8"),
    ("Open YouTube.", YT),
    ("Type hello there.", 'type "hello there"'),
    ("type open the door and go home", 'type "open the door and go home"'),
])
async def test_one_command_runs_once_however_the_recogniser_rewrites_it(text, line):
    async with Session(Planner()) as s:
        await s.say(text, final=text.lower().replace(".", "") + " .", endpoint_s=2.0)
        assert s.lines == [line]


async def test_typing_and_closing_wait_for_the_end():
    async with Session(Planner()) as s:
        for n, text in enumerate(("Type hello", "Close the tab", "Press enter"), 1):
            s.bus.publish(SpeechPartial(text, n, stable=text))
            await asyncio.sleep(0.1)
        assert s.lines == []


FOUR_TABS = ("Open 4 tabs of Chrome, one in left, one in right, one in bottom left, one in bottom right. "
             "In first tab, open the map. Okay, in second, open Pixabay, in third the train status and in "
             "fourth the weather.")
MAP, PIX = 'window front "Google Chrome"\nopen "https://maps.google.com"', 'open "https://pixabay.com"'
PLACES = 'window left "https://a.com"\nwindow right "https://b.com"'


async def test_the_planner_starts_on_a_long_request_while_it_is_spoken():
    planner = Planner([
        ("before seeing what came of it", False, "done"),
        ("the weather", False, 'open "https://weather.com"\ndone "All four are open."'),
        ("train status", True, PIX),  # it writes the last part again
        ("Pixabay", True, PIX),
        ("open the map", True, MAP),
        ("bottom right", True, PLACES),
    ])
    async with Session(planner) as s:
        await s.say(FOUR_TABS)
        total = len(FOUR_TABS.split())
        at = {line: words for words, line in reversed(s.did)}
        assert at['window left "https://a.com"'] < 30 < total
        assert at['open "https://maps.google.com"'] < total
        opened = [line for line in s.lines if not line.startswith("window front")]
        assert len(opened) == len(set(opened)) == 5  # nothing twice
        assert opened[-1] == 'open "https://weather.com"'
        assert planner.most == 1
        assert s.agent._tasks["t1"].outcome.message == "All four are open." and len(s.agent._tasks) == 1


EAGER = 'open "Mail"\ntype "hello"\nclick #e3\nwindow close\nkey enter\ndone "Sent"'
TRICKY = [
    "Open a letter to the bank, hmm, the one about the loan, I mean the old one",
    "Find the file called report, no wait, the other file, the one from June",
    "Open the website of the, what is it called, Indian railways",
    "Search for flights to Goa, or maybe, let me think, to Kochi",
    "Put my notes on the left, the mail on the right, then, hmm, that is all",
    "Open the chat with Ana, but do not write anything, only look at it",
    "Show me the photos from last week, the ones at the beach",
    "Go to the page with the order, the big one, not the small one",
    "I think we should open the thing, you know, the one Sam sent",
    "Open the door, said the man, so we went in, it was dark",
    "Place this window on the right, sorry, on the left side",
    "Open the settings of the mail app, the signature part, I will read it",
    "Look at the top of the page, there is a number, what is it",
    "Play the song from yesterday, the slow one, if it is still there",
    "Find the cheapest one, not from that shop, from the other one",
    "The window is open, it is cold here, can someone see to it",
    "Open the last message from Ana, not the one before it",
    "Take me to my bank, the page with the cards, only to look",
    "Go back to the first tab, the one with the map, and the river",
    "Put the two windows side by side, the report, and the table",
    "Show me how the left one looks, the chart, not the numbers",
    "Open the thing we had yesterday, the list, hmm, with the names",
    "Find out when the shop closes, the one on the right, near us",
    "Move the window a little, not so far, yes, like that",
    "Scroll to the part about money, slowly, I am reading",
    "Switch to the other account, the work one, if that is possible",
    "We can go left or right, she said, and then it began to rain",
    "Search my photos for the dog, the brown one, at the lake",
    "Bring the report to the front, the second one, with the red line",
    "Open whatever Sam sent, the last thing, I forgot its name",
]


# Begin as a whole command ("Search for flights to Goa", "Open the settings of the mail app"): what
# the planner writes about them may run before the hedge that follows: a search may type into its
# box. Closing a window, and Enter after it, never run on unfinished words.
CLEAR_FIRST = {
    "Find the file called report, no wait, the other file, the one from June": "search",
    "Search for flights to Goa, or maybe, let me think, to Kochi": "search",
    "Find the cheapest one, not from that shop, from the other one": "search",
    "Find out when the shop closes, the one on the right, near us": "search",
    "Search my photos for the dog, the brown one, at the lake": "search",
}


@pytest.mark.parametrize("text", TRICKY)
async def test_only_harmless_lines_run_before_the_end_whatever_the_planner_writes(text):
    async with Session(Planner([("", True, EAGER), ("", False, 'done "ok"')])) as s:
        await s.say(text)
        early = [line for words, line in s.did if words < len(text.split())]
        allowed = {'open "Mail"'}
        if CLEAR_FIRST.get(text) == "search":
            allowed |= {'type "hello"', "click #e3"}  # (the window close after them waits, and Enter with it)
        if text.startswith("Go back"):
            allowed.add("key cmd+[")  # "go back" is done when heard: a guess, harmless, not undone
        assert set(early) <= allowed
        assert "window close" not in early and "key enter" not in early
        assert s.lines.count('open "Mail"') <= 1


async def test_what_was_held_back_runs_once_the_words_turn_out_to_be_all():
    async with Session(planner := Planner([("", True, EAGER), (LOOK, False, "done")])) as s:
        await s.say("Open the report from Ana", endpoint_s=2.5)
        assert s.lines == ['open "Mail"', 'type "hello"', "click #e3", "window close", "key enter"]
        assert s.agent._tasks["t1"].outcome.message == "Sent"
        assert [LOOK in t for t in planner.seen if "STILL SPEAKING" not in t] == [False, True]  # and what came of it


async def test_waiting_for_more_words_is_not_an_answer_when_there_are_none():
    """23 Dec: "Чётко. Ладно, заверши Telegram" was whole already, "wait 0" was taken for done."""
    async with Session(Planner([("", True, "wait 0"), ("", False, 'quit "Mail"\ndone')])) as s:
        await s.say("So the thing with the mail program is that it has to go away")
        assert s.lines == ['quit "Mail"']


async def test_held_lines_are_dropped_when_more_is_said():
    planner = Planner([("not write", True, "wait 0"), ("the report", True, 'open "Mail"\ntype "hello"'),
                       ("", False, 'done "It is open."')])
    async with Session(planner) as s:
        await s.say("Open the report from Ana, but do not write anything")
        assert s.lines == ['open "Mail"']
        assert any("NOT RUN" in t and "type" in t for t in planner.seen)


@pytest.mark.parametrize("line", [
    'open "tel:+911234567890"', 'open "shortcuts://run-shortcut?name=x"', 'open "~/Documents/a.command"',
    "window close #w2", "key cmd+q", 'quit "Mail"', "click #e4", 'remember "x"',
])
async def test_lines_that_wait_for_the_end_of_the_step(line):
    async with Session(Planner([("", True, line), ("", False, 'done "ok"')])) as s:
        await s.say("Open the one on the left, the small one, over there by the side")
        assert all(words == 14 for words, _ in s.did), s.did


async def test_a_correction_stops_the_work_before_it_is_finished_saying():
    planner = Planner([("", True, "wait 0"), ("do not send", False, 'done "Not sent."'),
                       ("", False, "wait 400\nwait 400\nwait 400\nclick #e3\ndone \"Sent\"")])
    async with Session(planner) as s:
        await s.say("write to Ana that I am late and then no, wait, do not send it, please do not send it at all")
        assert s.lines == [] and s.agent._tasks["t1"].outcome.message == "Not sent."


async def test_a_question_waits_until_they_stop_and_is_dropped_if_they_answer_it():
    from tezdive.core.events import AgentSaid

    planner = Planner([("left", False, 'done "On the left."'), ("", True, "wait 0"), ("", False, 'ask "Where?"')])
    async with Session(planner) as s:
        said = s.bus.subscribe(AgentSaid)
        await s.say("arrange the notes window and then put it, let me see, on the left, yes there")
        assert said.empty()


async def test_talk_with_someone_else_does_nothing():
    async with Session(Planner([("", True, "ignore"), ("", False, "ignore")])) as s:
        await s.say("Did you see the window, it was open, all night, I think it was the cat")
        assert s.lines == [] and s.agent._tasks["t1"].outcome.message == ""


async def test_an_utterance_that_never_ends_does_not_leave_a_task_waiting():
    async with Session(Planner([("", True, 'open "Mail"\nclick #e3')])) as s:
        s.mode.silence_s = 0.3
        s.bus.publish(SpeechPartial("Open the report, the", 7, stable="Open the report, the"))
        await asyncio.sleep(0.2)
        # ("Open the report" is a whole command: its click need not wait for the final words)
        assert s.lines == ['open "Mail"', "click #e3"] and s.agent.running_instruction()
        await asyncio.sleep(0.4)
        assert not s.agent.running_instruction() and s.lines == ['open "Mail"', "click #e3"]


def asks_first(action_kind):
    from tezdive.core.interfaces import SafetyDecision
    from tezdive.core.types import Risk
    from tezdive.safety.gate import RuleSafetyGate

    class Gate(RuleSafetyGate):
        def assess(self, action, snapshot=None):
            risky = action.kind.value == action_kind
            return SafetyDecision(Risk.CONFIRM if risky else Risk.SAFE, "send", "Send the mail")
    return Gate(None, mode="approve", approve_timeout_s=3)


@pytest.mark.parametrize("first, then", [
    ("No, don't send it.", "Okay."), ("No, not that one.", "Yeah."), ("Hmm, never send that.", "Yes."),
])
async def test_a_spoken_refusal_ends_the_question_so_a_later_yes_is_not_an_answer(first, then):
    gate = asks_first("key")
    async with Session(Planner([("", False, 'key enter\ndone "Sent"')]), safety=gate) as s:
        gate.bus = s.bus
        s.planner.replies.insert(0, ("DECLINED", False, 'done "Not sent."'))
        s.bus.publish(SpeechFinal("write to Ana that I am late", 1))
        await asyncio.sleep(0.2)
        assert gate.pending
        s.bus.publish(SpeechFinal(first, 2))
        await asyncio.sleep(0.1)
        assert not gate.pending
        s.bus.publish(SpeechFinal(then, 3))
        await asyncio.sleep(0.2)
        assert s.lines == []


async def test_a_refused_action_is_not_asked_again_by_a_planner_that_insists():
    gate = asks_first("key")
    async with Session(Planner([("", False, 'key enter\ndone "Sent"')]), safety=gate) as s:
        gate.bus = s.bus
        s.bus.publish(SpeechFinal("write to Ana that I am late", 1))
        await asyncio.sleep(0.2)
        s.bus.publish(SpeechFinal("No, don't send it.", 2))
        await asyncio.sleep(0.2)
        assert not gate.pending and s.agent._tasks["t1"].outcome.state == "stopped"
        s.bus.publish(SpeechFinal("Okay.", 3))
        await asyncio.sleep(0.1)
        assert s.lines == [] and len(s.planner.seen) == 2


async def test_one_yes_heard_twice_approves_one_thing():
    gate = asks_first("key")
    async with Session(Planner([("", False, 'key enter\nkey cmd+d\ndone "Sent"')]), safety=gate) as s:
        gate.bus = s.bus
        s.bus.publish(SpeechFinal("write to Ana that I am late", 1))
        await asyncio.sleep(0.2)
        await asyncio.sleep(0.32)
        s.bus.publish(SpeechPartial("Yes", 2))
        s.bus.publish(SpeechPartial("Yes", 3))
        s.bus.publish(SpeechFinal("Yes.", 2))
        await asyncio.sleep(0.05)
        s.bus.publish(SpeechFinal("Yes.", 3))
        await asyncio.sleep(0.1)
        assert s.lines == ["key enter"] and gate.pending
        await asyncio.sleep(0.32)
        s.bus.publish(SpeechFinal("Yes.", 4))  # said after the second question
        await asyncio.sleep(0.1)
        assert s.lines == ["key enter", "key cmd+d"]


class InTurn(Planner):
    """Gives its answers one after the other."""

    async def stream(self, messages, max_tokens=800):
        self.seen.append(messages[-1].text)
        await asyncio.sleep(0.02)
        yield self.replies[min(len(self.seen), len(self.replies)) - 1]


async def test_going_back_to_a_page_is_not_a_repeat():
    planner = InTurn([GM, 'open "https://www.amazon.in"\nfind "x"', GM + '\ntype "my note"\nkey enter\ndone "ok"'])
    async with Session(planner) as s:
        text = "Open the report from Ana, the left one,"
        s.bus.publish(SpeechPartial(text, 1, stable=text))
        await asyncio.sleep(0.2)
        s.bus.publish(SpeechFinal(text + " with the price on Amazon in it", 1))
        await asyncio.sleep(0.4)
        assert s.lines == [GM, 'open "https://www.amazon.in"', 'find "x"', GM, 'type "my note"', "key enter"]


async def test_nothing_is_typed_after_an_open_that_was_skipped():
    async with Session(InTurn([GM, GM + '\nscroll down 8', "wait 0"])) as s:
        said = "Open the report from Ana, the left one"
        for text in (said, said + ", on the right side", said + ", on the right side, at the top"):
            s.bus.publish(SpeechPartial(text, 1, stable=text))
            await asyncio.sleep(0.15)
        assert s.lines == [GM]
        assert any("ALREADY DONE" in t and "NOT RUN: scroll" in t for t in s.planner.seen)


@pytest.mark.parametrize("change", [{"app": "Slack"}, {"window": "Another note"}])
async def test_held_lines_do_not_run_in_another_window(change):
    async with Session(Planner([("", True, 'open "Mail"\ntype "hello"\nkey enter\ndone "Sent"')])) as s:
        text = "Open the report from Ana, the left one"
        s.bus.publish(SpeechPartial(text, 1, stable=text))
        await asyncio.sleep(0.2)
        assert s.lines == ['open "Mail"']
        vars(s.platform).update(change)
        s.bus.publish(SpeechFinal(text + ".", 1))
        await asyncio.sleep(0.2)
        assert s.lines == ['open "Mail"'] and "NOT RUN, another window" in s.planner.seen[-1]
        assert s.agent._tasks["t1"].outcome.message == "ok"  # the planner looked again


async def unheard_end(s, text):
    s.mode.silence_s = 0.3
    s.bus.publish(SpeechPartial(text, 2, stable=text))
    for _ in range(300):
        await asyncio.sleep(0.01)
        if s.agent._tasks["t1"].outcome.state != "running":
            break
    return s.agent._tasks["t1"].outcome


async def test_nothing_is_called_done_when_the_end_was_never_heard():
    async with Session(Planner([("", True, 'open "Mail"\nclick #e3\ndone "I sent it to Ana."')])) as s:
        out = await unheard_end(s, "Open the mail from Ana, and answer it")
        assert s.lines == ['open "Mail"'] and out.state == "stopped" and "sent" not in out.message
    async with Session(Planner([("", True, 'open "Mail"\ndone "I sent it to Ana."')])) as s:
        out = await unheard_end(s, "Open the mail from Ana, and answer it")
        assert out.state == "done" and out.message == ""


async def test_interrupted_work_goes_on_when_the_interruption_came_to_nothing():
    planner = Planner([("", True, "ignore"), (LOOK, False, "done"), ("They broke in", False, 'click #e3\ndone "Booked"'),
                       ("", False, "wait 200\nwait 200\nwait 200\nclick #e4")])
    async with Session(planner) as s:
        s.bus.publish(SpeechFinal("book the table for two at eight", 1))
        await asyncio.sleep(0.1)
        out = await unheard_end(s, "no wait, put it on the left")
        assert s.lines == ["click #e3"] and out.message == "Booked"


async def test_a_dropped_line_is_not_covered_by_a_later_done():
    planner = Planner([("left", True, 'done "Sent"'), ("", True, 'type "hello"'), ("", False, 'done "Not sent yet."')])
    async with Session(planner) as s:
        await s.say("Open the report from Ana, or rather the one on the left", endpoint_s=2.5)
        assert s.lines == [] and s.agent._tasks["t1"].outcome.message == "Not sent yet."


# ---------------------------------------------------------------- talk that is for somebody else


class Counting(Planner):
    def __init__(self, reply):
        super().__init__([("", True, reply), ("", False, reply)])


@pytest.mark.parametrize("text", [
    "Haan mummy, I will open YouTube and show you that recipe in the evening, okay, bye.",
    "Haan bolo, I was just telling Amit to open Chrome and check the map, he never listens.",
    "She said they will open Chrome, and then we are going home"])
async def test_talk_about_opening_something_opens_nothing_and_costs_one_look(text):
    async with Session(Counting("ignore")) as s:
        await s.say(text)
        assert s.lines == [] and len(s.planner.seen) == 1


async def test_after_ignore_the_planner_is_left_alone_for_eight_words():
    async with Session(Counting("ignore")) as s:
        await s.say("Arre Dev, just open the window na, it is too hot in here, and open the door also, "
                    "and put the fan on, then bring the tea, and show him the left room, the big one")
        assert s.lines == [] and len(s.planner.seen) <= 4


async def test_an_utterance_that_leads_to_nothing_gets_six_looks_at_most():
    async with Session(Counting("wait 0")) as s:
        words = ("the map on the left side of the window " * 14).split()
        for i in range(6, len(words), 6):
            part = " ".join(words[:i])
            s.bus.publish(SpeechPartial(part, 1, stable=part))
            await asyncio.sleep(0.06)
        assert len(s.planner.seen) == 6 and s.lines == []


async def test_a_late_answer_to_unfinished_words_starts_nothing(monkeypatch):
    from tezdive.decide import runner
    monkeypatch.setattr(runner, "_EARLY_FOR_MS", 5.0)
    async with Session(Planner([("", True, 'open "Mail"')])) as s:
        text = "Open the report from Ana, the left one"
        s.bus.publish(SpeechPartial(text, 1, stable=text))
        await asyncio.sleep(0.2)
        assert s.lines == []
        s.bus.publish(SpeechFinal(text + ".", 1))
        await asyncio.sleep(0.2)
        assert s.lines == ['open "Mail"']  # confirmed by the end


@pytest.mark.parametrize("text, is_one", [
    ("Open Chrome", True), ("Okay, um, can you please open Chrome", True), ("and then open Gmail", True),
    ("Hey TezDive, open Chrome", True), ("I will open YouTube", False), ("telling Amit to open Chrome", False),
    ("Haan mummy, I will open YouTube", False), ("They open Chrome", False), ("Gmail", False)])
def test_what_reads_as_a_command(text, is_one):
    from tezdive.live.clauses import is_command
    assert is_command(text) is is_one


# ---- acting on words the recogniser has not finalised (partials first, the final ~1 s later)

async def _partials(s, *texts, n=1, gap=0.03):
    for text in texts:
        s.bus.publish(SpeechPartial(text, n, stable=""))  # nothing settled yet
        await asyncio.sleep(gap)


async def _settled(s):
    for _ in range(200):
        await asyncio.sleep(0.01)
        if not s.agent.running_instruction() and not s.conductor.queue:
            return
    raise AssertionError("still running")


@pytest.mark.parametrize("texts", [
    ("open", "open Chrome", "open Chrome"),  # the same in two versions in a row
    ("open", "open Chrome"),  # or unchanged for a quarter of a second
])
async def test_open_chrome_runs_before_its_final_words_arrive(texts, caplog):
    caplog.set_level("INFO", logger="tezdive.live")
    async with Session(planner := Planner()) as s:
        await _partials(s, *texts)
        await asyncio.sleep(0.35)
        assert s.lines == ['open "Chrome"']  # no SpeechFinal yet
        assert 'early "open Chrome" -> open "Chrome"' in caplog.text
        s.bus.publish(SpeechFinal("Open Chrome.", 1))
        await _settled(s)
        assert s.lines == ['open "Chrome"'] and planner.seen == []  # not again


async def test_a_wrong_guess_is_followed_by_what_was_really_said():
    async with Session(Planner()) as s:
        await _partials(s, "open", "open Notes", "open Notes")
        await asyncio.sleep(0.05)
        assert s.lines == ['open "Notes"']
        s.bus.publish(SpeechFinal("Open Notion.", 1))
        await _settled(s)
        assert s.lines == ['open "Notes"', 'open "Notion"']


async def test_a_guess_that_more_words_extend_is_corrected():
    async with Session(Planner([("", False, 'open "https://www.youtube.com"\ndone "ok"')])) as s:
        await _partials(s, "open Chrome", "open Chrome", "open Chrome Canary")
        s.bus.publish(SpeechFinal("Open Chrome Canary.", 1))
        await _settled(s)
        assert s.lines[0] == 'open "Chrome"' and s.lines[1:] == ['open "Chrome Canary"']


@pytest.mark.parametrize("texts", [
    ("type", "type hello"), ("close", "close the tab"), ("press", "press enter"), ("open the", "open the report"),
    ("go", "go left"),
])
async def test_what_is_not_harmless_on_a_guess_waits_for_the_final_words(texts):
    async with Session(Planner()) as s:
        await _partials(s, *texts, texts[-1])
        await asyncio.sleep(0.35)
        assert s.lines == []


async def test_a_clear_search_types_while_it_is_still_being_said():
    planner = Planner([("thanks", True, 'done "ok"'), ("population of Tokyo", True, 'click #e2\ntype "population of Tokyo"\nkey enter'),
                       ("", False, 'done "ok"')])
    async with Session(planner) as s:
        text = "Search for the population of Tokyo, the one from the census, thanks"
        await s.say(text)
        total = len(text.split())
        at = {line: words for words, line in s.did}
        assert at['type "population of Tokyo"'] < total and at["key enter"] < total


async def test_a_dictated_email_body_is_typed_only_after_the_last_word():
    text = "Open my mail from Ana and reply that I will be late for the meeting today"
    planner = Planner([("late", True, 'click #e3\ntype "I will be late for the meeting today"'),
                       ("late", False, 'click #e3\ntype "I will be late for the meeting today"\ndone "ok"'),
                       ("", True, 'open "Mail"'), ("", False, 'open "Mail"')])
    async with Session(planner) as s:
        await s.say(text, endpoint_s=1.5)
        typed = [words for words, line in s.did if line.startswith("type")]
        assert typed and all(words == len(text.split()) for words in typed)


async def test_a_send_on_unfinished_words_still_counts_down():
    from tezdive.core.events import Countdown
    from tezdive.core.types import UIElement
    from tezdive.safety.gate import RuleSafetyGate

    gate = RuleSafetyGate(None, mode="countdown", countdown_s=0.3, approve_timeout_s=30)
    gate.voiceover = lambda: False
    planner = Planner([("", True, "click #e4"), ("", False, 'click #e4\ndone "Sent"')])
    async with Session(planner, safety=gate) as s:
        gate.bus, s.agent._clickable = s.bus, True  # (the overlay's ring is on the screen)
        counts = s.bus.subscribe(Countdown)
        s.platform.app, s.platform.window = "Mail", "Lunch"
        s.platform.elements = {el.id: el for el in (
            UIElement("e1", "textfield", "To", "Ana <ana@example.com>"),
            UIElement("e2", "textfield", "Subject", "Lunch"),
            UIElement("e3", "textarea", "Body", "See you at one", focused=True),
            UIElement("e4", "button", "Send", bounds=Rect(300, 500, 70, 24)))}
        text = "Now click the Send button for the lunch mail to Ana, she is waiting for it"
        await s.say(text)
        assert s.did and all(words == len(text.split()) for words, _ in s.did)  # not before the end
        seen = []
        while not counts.empty():
            seen.append(counts.get_nowait().state)
        assert seen[0] == "counting" and seen[-1] == "done"


async def test_the_planner_is_not_asked_again_while_nothing_new_is_heard():
    planner = Planner([("", True, 'click #e3\ntype "x"')])
    async with Session(planner) as s:
        text = "Show the last report from Ana in the big window, the"
        for _ in range(5):
            s.bus.publish(SpeechPartial(text, 1, stable=text))
            await asyncio.sleep(0.05)
        assert sum("STILL SPEAKING" in t for t in planner.seen) == 1


async def test_talk_near_the_mac_costs_nothing_until_something_is_asked():
    planner = Planner([("писем", True, 'done "Два."\n'), ("было пять", True, "ignore\n")])
    async with Session(planner) as s:
        await s.say("Она вчера звонила, у них всё хорошо.", 1)
        assert not planner.seen  # said to somebody else
        await s.say("Сколько у меня непрочитанных писем?", 2)
        assert len(planner.seen) == 1 and "Она вчера звонила" in planner.seen[0]  # in case it refers to it
        await s.say("А вчера было пять.", 3)
        assert len(planner.seen) == 2  # soon after an answer it is likely to be about it
        await s.say("Мы потом поехали домой.", 4)
        assert len(planner.seen) == 2  # it was not


async def test_one_click_on_a_name_costs_no_call():
    async with Session(Planner()) as s:
        s.platform.elements["e30"] = UIElement("e30", "button", "Marketing Idle", bounds=Rect(20, 20, 90, 20))
        opened = s.platform.perform

        async def perform(action, snapshot=None):
            s.platform.elements["e31"] = UIElement("e31", "text", "Messages", bounds=Rect(200, 20, 90, 20))
            return await opened(action, snapshot)
        s.platform.perform = perform
        await s.say("Зайди в чат маркетинг")
        assert s.lines == ["click #e30"] and not s.planner.seen
        await s.say("Зайди в чат бухгалтерия", 2)  # there is none: the planner is asked as before
        assert s.planner.seen


async def test_the_screen_is_read_once_before_a_click():
    async with Session(Planner()) as s:
        s.platform.elements["e30"] = UIElement("e30", "button", "Marketing Idle", bounds=Rect(20, 20, 90, 20))
        read, before = s.platform.read_tree, []

        async def read_tree(*a, **kw):
            if not s.platform.performed:
                before.append(1)
            return await read(*a, **kw)
        s.platform.read_tree = read_tree
        assert await s.agent.one_click("Зайди в чат маркетинг")
        await s.agent.start_task("Зайди в чат маркетинг")
        for _ in range(100):
            if s.lines:
                break
            await asyncio.sleep(0.01)
        assert s.lines == ["click #e30"] and len(before) == 1


async def test_a_misheard_program_to_go_back_to_costs_no_call():
    async with Session(Planner()) as s:
        read = s.platform.read_tree

        async def read_tree(*a, **kw):
            snap = await read(*a, **kw)
            snap.running = ["Atox", "ChatGPT", "Discord"]
            return snap
        s.platform.read_tree = read_tree
        await s.say("Вернись в Латекс")
        assert s.lines == ['open "Atox"'] and not s.planner.seen


class Chooser:
    """In place of the service that chooses: it says `steps[n]` after n of them are done, for a task with `about`
    in it. `sees`: what it says to whether the planner's work is finished."""

    def __init__(self, steps, about="", sees=False):
        self.steps, self.about, self.sees, self.asked, self.checked = steps, about, sees, 0, []

    async def post(self, _url, json, headers):
        self.asked += 1
        questions, yes = json["questions"], {"noul": 1.0}
        if "waits" in questions:
            self.checked.append(json["state"]["already_done"])
            answers = {"left": {"noul": float(not self.sees)}, "waits": {"noul": 0.0}, "asks": {"noul": 0.0}}
        else:
            done = [d for d in json["state"]["already_done"] if d != "nothing yet"]
            kind, name = self.steps[len(done)] if self.about in json["state"]["task"].lower() else ("other", "")
            chosen = next((k for k, v in questions["target"]["criteria"].items() if f'"{name}"' in v), "e0")
            answers = {"next": {"choice": kind, "probabilities": {kind: 1.0}}, "target": {"choice": chosen, "probabilities": {chosen: 1.0}},
                       **{k: {"noul": 0.0} for k in ("writes", "asks", "twice")}, "right": yes, "there": yes, "goes": yes,
                       "more": {"noul": float(len(self.steps) > 2)},
                       "left": {"noul": float(kind != "finished")}}

        class Reply:
            raise_for_status = staticmethod(lambda: None)
            json = staticmethod(lambda: {"answers": answers})
        return Reply

    async def aclose(self):
        pass


async def test_steps_of_clicking_cost_no_call():
    from tezdive.decide.quick import Quick

    async with Session(Planner()) as s:
        s.agent.quick = Quick("k", Chooser([("click", "Save"), ("click", "Saved"), ("finished", "")]))
        pressed = s.platform.perform

        async def perform(action, snapshot=None):
            n = len(s.platform.performed)
            s.platform.elements[f"n{n}"] = UIElement(f"n{n}", "button", "Saved" if n == 0 else "Closed", bounds=Rect(200, 20 + 30 * n, 90, 20))
            return await pressed(action, snapshot)
        s.platform.perform = perform
        await s.say("Сохрани эту заметку в ту папку что появится")
        assert s.lines == ["click #e3", "click #n0"] and not s.planner.seen


# ---------------------------------------------------------------- a pause may be the end


async def test_a_sure_click_is_done_at_the_first_pause():
    from tezdive.decide.quick import Quick
    from tezdive.safety.gate import RuleSafetyGate

    async with Session(Planner(), safety=RuleSafetyGate(None, mode="approve", approve_timeout_s=3)) as s:
        s.agent.quick = Quick("k", Chooser([("click", "Save"), ("finished", "")]))
        pressed = s.platform.perform

        async def perform(action, snapshot=None):
            s.platform.elements["n0"] = UIElement("n0", "text", "Saved", bounds=Rect(200, 20, 90, 20))
            return await pressed(action, snapshot)
        s.platform.perform = perform
        heard(s, "Сохрани эту заметку")
        await asyncio.sleep(0.2)
        assert s.lines == ["click #e3"] and not s.planner.seen  # they have not been heard out yet
        s.bus.publish(SpeechFinal("Сохрани эту заметку", 1))
        await asyncio.sleep(0.2)
        assert s.lines == ["click #e3"] and not s.planner.seen  # and it is not done again at the end


async def test_what_the_planner_did_is_checked_without_it():
    from tezdive.decide.quick import Quick

    for sees, calls in ((True, 1), (False, 2)):
        chooser = Chooser([], "сохран", sees)
        async with Session(planner := Planner([(LOOK, False, "done"), ("", False, 'type "привет" into #e2\nkey enter\ndone')])) as s:
            s.agent.quick = Quick("k", chooser)
            await s.say("Напиши в заголовке привет")
            assert s.lines == ['type "привет" into #e2', "key enter"] and len(planner.seen) == calls
            assert chooser.checked[0] == ['type 6 characters into textfield "Title"', "key enter"]  # (not the words themselves)


@pytest.mark.parametrize("wait", [0.0, 0.3, 0.9])
async def test_what_is_said_while_the_planner_works_is_still_done_without_it(wait):
    """It was all given to the planner for as long as one of its tasks was open: nine requests in a row (26 Dec)."""
    from tezdive.decide.quick import Quick

    async with Session(planner := Planner([("", False, 'type "привет" into #e2\ndone'), ("", True, "wait 0")])) as s:
        s.agent.quick = Quick("k", Chooser([("click", "Save"), ("finished", "")], "сохран", sees=True))
        pressed = s.platform.perform

        async def perform(action, snapshot=None):
            if action.kind.value == "click":
                s.platform.elements["n0"] = UIElement("n0", "text", "Saved", bounds=Rect(200, 20, 90, 20))
            return await pressed(action, snapshot)
        s.platform.perform = perform
        first = asyncio.create_task(s.say("Напиши в заголовке привет"))
        while not planner.seen:
            await asyncio.sleep(0.01)
        await asyncio.sleep(wait * PACE)
        await s.say("Сохрани эту заметку", 2)
        await first
        assert s.lines == ['type "привет" into #e2', "click #e3"]
        assert len(planner.seen) == 1


async def test_a_new_request_does_not_wait_for_the_look_at_the_last_one():
    """"Вернись в Атокс" was done 2 s late: the planner was looking whether its click had worked (26 Dec)."""
    from tezdive.decide.quick import Quick

    class Slow(Planner):
        async def stream(self, messages, max_tokens=800):
            async for line in super().stream(messages, max_tokens):
                if LOOK in messages[-1].text:
                    await asyncio.sleep(60)
                yield line

    async with Session(planner := Slow([(LOOK, False, "done"), ("", False, 'type "привет" into #e2\ndone')])) as s:
        s.agent.quick = Quick("k", Chooser([("click", "Save"), ("finished", "")], "сохран"))
        pressed = s.platform.perform

        async def perform(action, snapshot=None):
            if action.kind.value == "click":
                s.platform.elements["n0"] = UIElement("n0", "text", "Saved", bounds=Rect(200, 20, 90, 20))
            return await pressed(action, snapshot)
        s.platform.perform = perform
        first = asyncio.create_task(s.say("Напиши в заголовке привет"))
        while len(planner.seen) < 2:
            await asyncio.sleep(0.005)
        await s.agent.add("Сохрани эту заметку")
        await first
        assert s.lines[-1] == "click #e3" and len(planner.seen) == 2


async def test_what_deletes_waits_for_the_end_of_it():
    from tezdive.decide.quick import Quick
    from tezdive.safety.gate import RuleSafetyGate

    async with Session(Planner(), safety=RuleSafetyGate(None, mode="approve", approve_timeout_s=3)) as s:
        s.agent.quick = Quick("k", Chooser([("click", "Delete note"), ("finished", "")]))
        heard(s, "Убери эту заметку")
        await asyncio.sleep(0.2)
        assert s.lines == []


def heard(s, text, stable=None, n=1):
    s.bus.publish(SpeechPartial(text, n, stable=text if stable is None else stable, paused=stable is None))


@pytest.mark.parametrize("text", ["Сколько у меня непрочитанных писем?", "Открой последние изменения в проекте"])
async def test_at_a_pause_the_planner_is_asked_as_if_it_were_all(text):
    async with Session(planner := Planner([("", True, 'click #e4\nsay "Two"\ndone "Two"'), (LOOK, False, "done")])) as s:
        heard(s, text)
        await asyncio.sleep(0.15)
        assert len(planner.seen) == 1 and planner.seen[0].startswith(f"User: {text.rstrip('?')}")
        assert "SPEAKING" not in planner.seen[0] and planner.pictures == [True]
        assert s.lines == []  # what cannot be undone waits for the end
        s.bus.publish(SpeechFinal(text, 1))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if not s.agent.running_instruction():
                break
        assert s.lines[:2] == ["click #e4", 'say "Two"'] and not s.agent.running_instruction()
        assert [LOOK in t for t in planner.seen] == [False, True]  # it was not asked the same twice


async def test_going_on_after_a_pause_drops_the_guess_and_costs_two_calls_at_most():
    first, more, still = ("Сколько у меня непрочитанных писем", "Сколько у меня непрочитанных писем от банка",
                          "Сколько у меня непрочитанных писем от банка за эту неделю")
    whole = still + " и за прошлую"
    async with Session(planner := Planner([("прошлую", False, 'done "Three"'), ("", True, "click #e4\ndone")])) as s:
        for text in (first, more, still, whole):
            heard(s, text)
            await asyncio.sleep(0.1)
        assert len(planner.seen) == 2 and s.lines == []
        s.bus.publish(SpeechFinal(whole, 1))
        await asyncio.sleep(0.3)
        assert s.lines == [] and len(planner.seen) == 3 and f"User: {whole}" in planner.seen[2]
        assert f'only paused after "{more}"' in planner.seen[2]
        assert planner.pictures == [True] * 3  # the finished words get their own look at the screen


@pytest.mark.parametrize("text,stable", [
    ("Напиши ему, что я приду завтра", None),  # dictated: more is likely to follow
    ("А потом напиши ей про встречу", None), ("Сколько у меня писем от", None),  # not its end
    ("Сколько у меня непрочитанных писем", "Сколько у меня непрочитанных"),  # still coming in
    ("Ну да, вот так", None), ("Она вчера звонила, у них всё хорошо", None),  # nothing is asked
])
async def test_what_is_surely_no_whole_request_is_not_guessed_at(text, stable):
    async with Session(planner := Planner()) as s:
        heard(s, text, stable)
        await asyncio.sleep(0.15)
        assert not planner.seen


async def test_what_needs_no_planner_does_not_wake_it_at_a_pause():
    async with Session(planner := Planner()) as s:
        s.conductor._marks = 1  # something of ours is on the overlay
        heard(s, "Убери это с экрана")
        await asyncio.sleep(0.15)
        assert not planner.seen


async def test_a_click_never_runs_on_a_pause():
    async with Session(Planner([("", True, "click #e4\ndone")])) as s:
        heard(s, "Open the report from June")  # a whole command, as far as its words go
        await asyncio.sleep(0.2)
        assert s.lines == []
