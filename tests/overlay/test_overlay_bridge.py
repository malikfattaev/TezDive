"""The overlay bridge is pure Python: these run without a Mac or the helper process."""

import asyncio

import pytest

from tezdive.core.events import (
    ActionFinished,
    ActionStarted,
    AgentSaid,
    Countdown,
    Drawing,
    EventBus,
    LiveState,
    NeedsConfirmation,
    SpeechFinal,
    SpeechPartial,
    StepHeard,
    StopRequested,
    StripClicked,
    TaskStatus,
    Trouble,
    VoiceLevel,
)
from tezdive.core.types import Action, ActionKind, ActionResult, Point, Rect
from tezdive.overlay.bridge import OverlayBridge, OverlayProcess, describe
from tezdive.overlay.wording import choices_in, trouble_for
from tezdive.overlay.words import Words


class Sink:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def kinds(self):
        return [m["t"] for m in self.sent]

    @property
    def strip(self):
        return next(m for m in reversed(self.sent) if m["t"] == "strip")


class Clock:
    """Timers that go off when the test says so."""

    def __init__(self):
        self.now, self.due = 0.0, []

    def later(self, seconds, what):
        entry = [self.now + seconds, what, True]
        self.due.append(entry)

        class Timer:
            def cancel(self):
                entry[2] = False
        return Timer()

    def pass_(self, seconds):
        end = self.now + seconds
        while ready := sorted((e for e in self.due if e[2] and e[0] <= end), key=lambda e: e[0]):
            ready[0][2] = False
            self.now = ready[0][0]
            ready[0][1]()
        self.now = end


def make(**kw):
    sink, clock = Sink(), Clock()
    bridge = OverlayBridge(EventBus(), sink, **{"live": True, **kw})

    def later(seconds, what):
        return clock.later(seconds, lambda: (what(), bridge._flush()))
    bridge.strip._later = later
    bridge.handle(LiveState("listening"))
    bridge.clock = clock
    return bridge, sink


def marked(strip):
    return [(strip["text"][a:b], state) for a, b, state, _ in strip["marks"]]


@pytest.mark.parametrize("action, label, text", [
    (Action(ActionKind.CLICK), "Share", "Clicking Share"),
    (Action(ActionKind.CLICK), "", "Clicking"),
    (Action(ActionKind.DOUBLE_CLICK), "Plan", "Double-clicking Plan"),
    (Action(ActionKind.TYPE, text="hello"), "", "Typing “hello”"),
    (Action(ActionKind.TYPE, text="hunter2"), "Password", "Typing in the password field"),
    (Action(ActionKind.KEY, text="cmd+shift+t"), "", "Pressing ⌘⇧T"),
    (Action(ActionKind.KEY, text="escape"), "", "Pressing esc"),
    (Action(ActionKind.OPEN, text="TextEdit"), "", "Opening TextEdit"),
    (Action(ActionKind.OPEN, text="https://www.youtube.com/results?q=x"), "", "Going to YouTube"),
    (Action(ActionKind.OPEN, text="https://mail.google.com"), "", "Going to Gmail"),
    (Action(ActionKind.OPEN, text="bbc.co.uk"), "", "Going to BBC"),
    (Action(ActionKind.SCROLL, direction="up"), "", "Scrolling up"),
    (Action(ActionKind.FIND, text="Saturday"), "", "Looking for “Saturday”"),
    (Action(ActionKind.WINDOW, shape="minimize"), "", "Minimising the window"),
    (Action(ActionKind.WAIT), "", "Waiting for the page"),
])
def test_steps_are_written_as_doing(action, label, text):
    assert describe(action, label) == text


# ---------------------------------------------------------------- words and marks


def test_words_and_the_step_are_shown_together_while_they_speak():
    bridge, sink = make()
    bridge.handle(SpeechPartial("Open Chrome and go to", 1))
    bridge.handle(StepHeard(1, 1, 0, 2, "now"))
    bridge.handle(ActionStarted(Action(ActionKind.OPEN, text="Chrome")))
    # right after a heard word, where steps used to be dropped for 1.2 s
    bridge.handle(SpeechPartial("Open Chrome and go to YouTube, then find", 1))
    assert sink.strip["state"] == "words" and sink.strip["step"] == "Opening Chrome"
    bridge.handle(StepHeard(1, 1, 0, 2, "done"))
    bridge.handle(StepHeard(1, 2, 3, 6, "now"))
    assert marked(sink.strip) == [("Open Chrome", "done"), ("go to YouTube,", "now")]
    assert sink.strip["text"] == "Open Chrome and go to YouTube, then find"


@pytest.mark.parametrize("before, after, marks", [
    ("open chrome and go to youtube", "Open Chrome, and go to YouTube. Then", ["Open Chrome,", "go to YouTube."]),
    ("open chrome and go to you tube", "Open Chrome and go to YouTube then", ["Open Chrome", "go to YouTube"]),
    ("open crow and go to youtube", "Open Google Chrome and go to YouTube", ["Open Google Chrome", "go to YouTube"]),
    ("uh open chrome and go to youtube", "Open Chrome and go to YouTube", ["Open Chrome", "go to YouTube"]),
    ("open chrome and go to youtube", "So open Chrome and go to YouTube and", ["open Chrome", "go to YouTube"]),
])
def test_marks_stay_on_their_words_when_earlier_ones_are_rewritten(before, after, marks):
    words = Words()
    words.set_text(before)
    at = before.split()
    words.mark(1, at.index("open"), at.index("and"), "done")
    words.mark(2, at.index("go"), len(at), "now")
    words.set_text(after)
    assert [words.text[a:b] for a, b, _, _ in words.spans()] == marks
    # its state changes later, announced with the old positions: the mark stays where it is
    words.mark(2, at.index("go"), len(at), "done")
    assert [words.text[a:b] for a, b, _, _ in words.spans()] == marks
    assert [s for _, _, s, _ in words.spans()] == ["done", "done"]


def test_a_mark_survives_a_shorter_rewrite_and_grows_with_its_step():
    words = Words()
    words.set_text("look up the train times")
    words.mark(1, 0, 5, "now")
    words.set_text("look up")  # taken back for a moment
    assert len(words.spans()) == 1
    words.set_text("look up the train times to Brighton")
    words.mark(1, 0, 7, "now")
    assert words.spans() == [[0, 35, "now", 1]]


def test_a_cancelled_step_goes_back_to_plain_and_words_of_an_older_sentence_are_left_alone():
    bridge, sink = make()
    bridge.handle(SpeechPartial("open the report", 1))
    bridge.handle(StepHeard(1, 1, 0, 3, "now"))
    bridge.handle(StepHeard(1, 1, 0, 3, "plain"))
    assert sink.strip["marks"] == []
    bridge.handle(SpeechPartial("close it", 2))
    bridge.handle(StepHeard(1, 1, 0, 3, "done"))
    assert sink.strip["text"] == "close it" and sink.strip["marks"] == []


def test_words_leave_once_all_are_picked_up_and_the_step_remains():
    bridge, sink = make()
    bridge.handle(SpeechPartial("open Notes and then make a list", 1))
    bridge.handle(TaskStatus("t1", "running", "open Notes"))
    bridge.handle(ActionStarted(Action(ActionKind.OPEN, text="Notes")))
    bridge.handle(StepHeard(1, 1, 0, 2, "now"))
    bridge.handle(SpeechFinal("Open Notes and then make a list.", 1))
    bridge.handle(StepHeard(1, 2, 4, 7, "waiting"))
    bridge.clock.pass_(1.0)
    assert sink.strip["state"] == "words"  # the list has not been picked up yet
    bridge.handle(StepHeard(1, 2, 4, 7, "now"))
    assert sink.strip["state"] == "words"
    bridge.clock.pass_(0.5)
    assert sink.strip["state"] == "step" and sink.strip["text"] == "Opening Notes"


def test_thinking_is_said_after_a_while_without_a_step():
    bridge, sink = make()
    bridge.handle(TaskStatus("t1", "running", "when is the train"))
    bridge.clock.pass_(1.1)
    assert sink.strip["state"] != "step"
    bridge.clock.pass_(0.2)
    assert (sink.strip["state"], sink.strip["text"]) == ("step", "Thinking")
    bridge.handle(ActionStarted(Action(ActionKind.FIND, text="08:14")))
    assert sink.strip["text"] == "Looking for “08:14”"


async def test_many_partials_at_once_are_sent_as_one_message():
    bus, sink = EventBus(), Sink()
    bridge = OverlayBridge(bus, sink, live=True)
    bus.publish(LiveState("listening"))
    for i in range(1, 60):
        bus.publish(SpeechPartial(" ".join(["word"] * i), 1))
    task = asyncio.create_task(bridge.run())
    for _ in range(5):
        await asyncio.sleep(0)
    task.cancel()
    said = [m for m in sink.sent if m["t"] == "strip"]
    assert len(said) <= 2 and said[-1]["text"].count("word") == 59
    bridge._cancel_home()


# ---------------------------------------------------------------- answers, questions, yes


def test_an_answer_waits_until_they_stop_talking_and_holds_long_enough_to_read():
    bridge, sink = make()
    bridge.handle(SpeechPartial("and what about", 1))
    bridge.handle(AgentSaid("It is 9 km away.", "t1"))
    assert sink.strip["state"] == "words"
    bridge.handle(SpeechFinal("and what about", 1))
    bridge.clock.pass_(0.5)
    assert sink.strip["state"] == "answer" and sink.strip["text"] == "It is 9 km away."
    assert sink.strip["hold"] == pytest.approx(3 + 16 / 14, abs=0.1)
    bridge.handle(AgentSaid("x" * 900, "t1"))
    assert sink.strip["hold"] == 15.0


def test_the_end_of_a_task_is_announced_twice_but_shown_once():
    bridge, sink = make()
    for _ in range(2):
        bridge.handle(TaskStatus("t1", "done", "Typed the text"))
    assert len([m for m in sink.sent if m["t"] == "strip" and m["state"] == "answer"]) == 1
    before = len(sink.sent)
    bridge.handle(TaskStatus("t2", "done", "done (open_app)"))  # done by rule: no answer to give
    assert sink.sent[before:] == []


def test_a_question_waits_with_its_choices():
    bridge, sink = make()
    bridge.handle(TaskStatus("t3", "running", "write to Sam"))
    bridge.handle(AgentSaid("Which Sam? Sam Okafor, Sam Reyes or Samira.", "t3", is_question=True))
    bridge.handle(TaskStatus("t3", "needs_input", "Which Sam? Sam Okafor, Sam Reyes or Samira."))
    q = sink.strip
    assert (q["state"], q["text"], q["choices"], q["ref"]) == (
        "question", "Which Sam?", ["Sam Okafor", "Sam Reyes", "Samira"], "t3")
    bridge.clock.pass_(120)
    assert sink.strip["state"] == "question"
    bridge.handle(TaskStatus("t4", "running", "Sam Reyes"))
    assert sink.strip["state"] != "question"


@pytest.mark.parametrize("text, choices", [
    ("Which folder?", []),
    ("What should I call it: Plan, Ride plan or Thursday?", ["Plan", "Ride plan", "Thursday"]),
    ("Which one?\n1. The blue one\n2. The red one", ["The blue one", "The red one"]),
    ("Shall I send it? Say yes, or tell me what to change.", []),
    ("What time? I can do three, or we leave it.", []),
    ("Do you want tea or coffee?", []),
])
def test_only_plain_lists_become_choices(text, choices):
    assert choices_in(text)[1] == choices


def test_the_yes_card_shows_everything_has_no_timer_and_leaves_only_on_an_answer():
    bridge, sink = make()
    to = "a.very.long.name.indeed.that.would.not.fit@subdomain.of.a.long.example.com"
    ask = NeedsConfirmation(Action(ActionKind.CLICK), "Click 'Send' in Mail", card={
        "title": "Send this email?", "rows": [["To", to]], "yes": "Send it", "no": "Don't send"})
    bridge.handle(TaskStatus("t1", "running", "write to Maya"))
    bridge.handle(SpeechPartial("and then", 4))  # they are still speaking
    bridge.handle(TaskStatus("t1", "waiting_confirmation", "Click 'Send' in Mail"))
    bridge.handle(ask)
    assert sink.strip["state"] == "yes" and sink.strip["rows"] == [["To", to]]
    assert sink.strip["ref"] == str(ask.id) and "hold" not in sink.strip
    card = sink.strip
    bridge.handle(SpeechPartial("and then open", 4))
    bridge.handle(AgentSaid("By the way", "t1"))
    bridge.clock.pass_(600)
    assert sink.strip == card
    bridge.handle(TaskStatus("t1", "running", ""))
    assert sink.strip["state"] != "yes"


def test_what_goes_ahead_by_itself_is_a_step_not_a_question():
    bridge, sink = make()
    bridge.handle(TaskStatus("t1", "running", "open the settings"))
    bridge.handle(NeedsConfirmation(Action(ActionKind.OPEN, text="System Settings"), "Open", must_approve=False))
    assert sink.strip["state"] == "step" and sink.strip["text"].startswith("Opening System Settings")


def test_outside_live_mode_there_are_no_buttons_nobody_listens_to():
    bridge, sink = make(live=False)
    bridge.handle(NeedsConfirmation(Action(ActionKind.CLICK), "Click 'Pay'"))
    assert sink.strip["state"] == "yes" and sink.strip["typed"] is True


# ---------------------------------------------------------------- took over, trouble, off


def test_you_took_over_stays_until_they_carry_on_and_the_pointer_goes_hollow():
    bridge, sink = make()
    bridge.handle(TaskStatus("t1", "running", "x"))
    bridge.handle(TaskStatus("t1", "stopped", "user took over"))
    assert sink.strip["state"] == "took_over"
    assert {"t": "pose", "pose": "hollow"} in sink.sent
    bridge.handle(SpeechPartial("hmm", 5))
    bridge.handle(SpeechFinal("hmm", 5))
    bridge.clock.pass_(1.0)
    assert sink.strip["state"] == "took_over"  # that was not for TezDive
    bridge.handle(TaskStatus("t2", "running", "continue"))
    assert sink.strip["state"] != "took_over"
    assert [m for m in sink.sent if m["t"] == "pose"][-1]["pose"] == "normal"


def test_trouble_says_what_happened_and_what_to_do():
    bridge, sink = make()
    bridge.handle(ActionStarted(Action(ActionKind.OPEN, text="Notes")))
    bridge.handle(TaskStatus("t1", "failed", "turn limit reached (40 planner turns)"))
    assert sink.strip["title"] == "I got stuck after opening Notes."
    assert sink.strip["buttons"][0]["label"] == "Try again" and sink.strip["hold"] == 0
    assert {"t": "pose", "pose": "fallen"} in sink.sent
    bridge.handle(Trouble("No internet.", "I'll carry on when it's back."))
    assert sink.strip["title"] == "No internet." and sink.strip["hold"] == 10
    assert "Error" not in str(trouble_for("TimeoutError: boom"))


def test_listening_stopped_and_off():
    bridge, sink = make()
    assert sink.strip["text"] == "I'm listening. Just talk."
    bridge.handle(TaskStatus("t1", "stopped", "stopped by user"))
    assert sink.strip["text"] == "Stopped. Nothing else will happen." and sink.strip["hold"] == 2
    bridge.handle(LiveState("off"))
    assert sink.strip["state"] == "off" and sink.strip["hold"] == 1.6
    assert {"t": "draw_clear"} in sink.sent  # nothing stays on screen when TezDive is off
    bridge.handle(LiveState("listening"))
    assert sink.strip["state"] == "listening"  # the greeting is only for the first time


def test_a_failed_action_is_said_calmly():
    bridge, sink = make()
    bridge.handle(TaskStatus("t1", "running", "x"))
    bridge.handle(ActionFinished(Action(ActionKind.CLICK), ActionResult(False, error="element gone")))
    assert sink.strip["text"] == "That didn't work. Trying another way"


def test_without_captions_only_what_must_be_seen_is_written():
    bridge, sink = make(captions=False, live=False)
    bridge.handle(SpeechFinal("open TextEdit"))
    bridge.handle(TaskStatus("t1", "running", "open TextEdit"))
    bridge.handle(ActionStarted(Action(ActionKind.CLICK), Point(10, 10), "Save"))
    assert sink.strip["state"] in ("hello", "listening")
    assert {"t": "point", "x": 10, "y": 10, "press": True} in sink.sent  # the pointer still moves
    bridge.handle(NeedsConfirmation(Action(ActionKind.CLICK), "Click 'Send'"))
    assert sink.strip["state"] == "yes"


# ---------------------------------------------------------------- pointer, teaching, drawings


def test_an_action_is_pointed_at_without_a_box_round_it():
    bridge, sink = make()
    bridge.handle(ActionStarted(Action(ActionKind.CLICK), Point(140.26, 55), "Save", Rect(100, 40, 80, 30)))
    assert "outline" not in sink.kinds()
    assert {"t": "point", "x": 140.3, "y": 55, "press": True} in sink.sent
    sink.sent.clear()
    bridge.handle(ActionStarted(Action(ActionKind.KEY, text="cmd+n")))
    assert "point" not in sink.kinds()


def test_teaching_steps_are_numbered_and_said_once():
    bridge, sink = make()
    show = Action(ActionKind.SHOW, text="Click Share. I'll wait.")
    for n in (1, 2):
        bridge.handle(ActionStarted(show, Point(140, 55), "Share", Rect(100, 40, 80, 30)))
        assert sink.sent[-1] == {"t": "teach", "x": 100, "y": 40, "w": 80, "h": 30,
                                 "text": "Click Share. I'll wait.", "step": n}
        bridge.handle(AgentSaid("Click Share. I'll wait.", "t1"))
        assert sink.strip["state"] != "answer"
        bridge.handle(ActionFinished(show, ActionResult(True)))
        assert sink.sent[-1] == {"t": "teach_off"}


def test_drawings_reach_the_overlay():
    bridge, sink = make(captions=False)
    sink.sent.clear()
    bridge.handle(Drawing("add", "d1", "label", Rect(100, 50, 60, 60), text="Sam", colour="blue"))
    bridge.handle(Drawing("add", "d2", "arrow", Rect(300, 300, 40, 20), start=Point(10, 20)))
    bridge.handle(Drawing("move", "d1", bounds=Rect(120, 70, 60, 60)))
    bridge.handle(Drawing("clear", "d2"))
    assert sink.sent[0] == {"t": "draw", "id": "d1", "shape": "label", "text": "Sam", "colour": "blue",
                            "x": 100, "y": 50, "w": 60, "h": 60}
    assert sink.sent[1]["from"] == [10, 20] and sink.sent[1]["shape"] == "arrow"
    assert sink.sent[2] == {"t": "draw_move", "id": "d1", "x": 120, "y": 70, "w": 60, "h": 60}
    assert sink.sent[3] == {"t": "draw_clear", "id": "d2"}


def test_canvas_content_is_passed_on_whole():
    bridge, sink = make(captions=False)
    sink.sent.clear()
    html = "<div>" + "x" * 5000 + "</div>"
    bridge.handle(Drawing("canvas", "score", text=html))
    bridge.handle(Drawing("canvas", "tag", bounds=Rect(10, 20, 30, 40), text="<b>Ana</b>"))
    bridge.handle(Drawing("canvas_js", text="a.textContent='1'"))
    bridge.handle(Drawing("canvas_clear", "score"))
    assert sink.sent == [
        {"t": "canvas", "id": "score", "html": html},
        {"t": "canvas", "id": "tag", "html": "<b>Ana</b>", "x": 10, "y": 20, "w": 30, "h": 40},
        {"t": "canvas_js", "code": "a.textContent='1'"},
        {"t": "canvas_clear", "id": "score"},
    ]


def test_the_voice_level_is_passed_on():
    bridge, sink = make()
    bridge.handle(VoiceLevel(1.7))
    assert sink.sent[-1] == {"t": "level", "v": 1.0}


async def test_clicks_come_back_and_the_buttons_can_be_taken_away_first():
    """A stand-in for the helper: it reports a click, and says when its buttons are gone."""
    import sys

    helper = ("import sys, json\nprint(json.dumps({'t':'click','do':'yes','ref':'7'}), flush=True)\n"
              "for l in sys.stdin:\n    m = json.loads(l)\n"
              "    if m['t'] == 'hands_off': print(json.dumps(m), flush=True)\n    if m['t'] == 'quit': break\n")
    bus = EventBus()
    clicks = bus.subscribe(StripClicked)
    proc = OverlayProcess(bus, argv=[sys.executable, "-c", helper])
    await proc.start()
    try:
        ev = await asyncio.wait_for(clicks.get(), 5)
        assert (ev.do, ev.ref) == ("yes", "7")
        await asyncio.wait_for(proc.clear(timeout_s=5), 5)
    finally:
        await proc.stop()


async def test_a_canvas_signal_from_the_helper_reaches_the_bus():
    import sys

    from tezdive.core.events import CanvasSignal

    helper = ("import json\nprint(json.dumps({'t':'signal','name':'countdown_end','data':'{\"round\":2}',"
              "'state':'{\"mine\":\"rock\"}','widget':'rps'}), flush=True)\nimport sys\nsys.stdin.read()\n")
    bus = EventBus()
    signals = bus.subscribe(CanvasSignal)
    proc = OverlayProcess(bus, argv=[sys.executable, "-c", helper])
    await proc.start()
    try:
        ev = await asyncio.wait_for(signals.get(), 5)
        assert (ev.name, ev.data, ev.state, ev.widget) == ("countdown_end", '{"round":2}', '{"mine":"rock"}', "rps")
    finally:
        await proc.stop()


# ---------------------------------------------------------------- the countdown on a risky button


def test_a_countdown_is_shown_whole_points_at_the_button_and_wins_over_everything_else():
    bridge, sink = make()
    bridge.handle(TaskStatus("t1", "running", "reply to Maya"))
    bridge.handle(SpeechPartial("and also", 3))  # they are still talking
    what = "Send to maya.chen-wetherington@mail.department.of.very.long.names.example.com"
    bridge.handle(Countdown("t1", "counting", 10.0, 10.0, what, Rect(1200, 260, 28, 28)))
    s = sink.strip
    assert s["state"] == "countdown" and s["phase"] == "counting" and s["ref"] == "t1"
    assert s["what"] == what and s["left"] == 10.0 and s["total"] == 10.0
    assert s["target"] == [1200, 260, 28, 28] and "hold" not in s
    assert {"t": "point", "x": 1214.0, "y": 274.0, "press": False} in sink.sent
    points = sum(m["t"] == "point" for m in sink.sent)
    bridge.handle(Countdown("t1", "counting", 7.0, 10.0, what, Rect(1200, 260, 28, 28)))
    assert sink.strip["left"] == 7.0
    assert sum(m["t"] == "point" for m in sink.sent) == points  # pointed once, not every second


def test_a_paused_countdown_shows_what_paused_it_and_never_goes_by_itself():
    bridge, sink = make()
    bridge.handle(Countdown("t1", "counting", 10.0, 10.0, "Pay ₹1,240.00 to FreshCart"))
    bridge.handle(Countdown("t1", "paused", 6.0, 10.0, "Pay ₹1,240.00 to FreshCart", heard="hang on a sec"))
    assert sink.strip["phase"] == "paused" and sink.strip["heard"] == "hang on a sec"
    bridge.clock.pass_(600)
    assert sink.strip["phase"] == "paused"


@pytest.mark.parametrize("phase, stays", [("done", 2.0), ("cancelled", 3.0)])
def test_the_end_of_a_countdown_is_said_for_a_moment(phase, stays):
    bridge, sink = make()
    bridge.handle(Countdown("t1", "counting", 3.0, 10.0, "Send to Sam"))
    bridge.handle(Countdown("t1", phase, 0.0, 10.0, "Send to Sam"))
    assert sink.strip["phase"] == phase and sink.strip["hold"] == stays
    bridge.clock.pass_(stays + 0.1)
    assert sink.strip["state"] != "countdown"


def test_a_countdown_goes_when_its_task_ends_and_when_tezdive_is_off():
    bridge, sink = make()
    bridge.handle(Countdown("t1", "counting", 9.0, 10.0, "Delete 6 files"))
    bridge.handle(TaskStatus("t1", "failed", "the window closed"))
    assert sink.strip["state"] == "trouble"
    bridge.handle(Countdown("t2", "paused", 9.0, 10.0, "Delete 6 files"))
    bridge.handle(LiveState("off"))
    assert sink.strip["state"] in ("off", "none")


def test_what_was_said_and_answered_is_kept_for_the_history():
    bridge, sink = make()
    bridge.handle(SpeechFinal("what's next on my calendar", 1))
    bridge.handle(TaskStatus("t1", "running", "x"))
    bridge.handle(ActionStarted(Action(ActionKind.OPEN, text="Calendar")))
    history = [m for m in sink.sent if m["t"] == "history"][-1]["items"]
    assert history == [{"said": "what's next on my calendar", "reply": "Opening Calendar"}]
    bridge.handle(TaskStatus("t1", "done", "Design review at 3:30 with Priya and Tom, in Room 4."))
    history = [m for m in sink.sent if m["t"] == "history"][-1]["items"]
    assert history[-1]["reply"] == "Design review at 3:30 with Priya and Tom, in Room 4."
    for i in range(14):
        bridge.handle(SpeechFinal(f"thing {i}", 10 + i))
    history = [m for m in sink.sent if m["t"] == "history"][-1]["items"]
    assert len(history) == 10 and history[-1]["said"] == "thing 13"
    bridge.handle(LiveState("off"))
    assert [m for m in sink.sent if m["t"] == "history"][-1]["items"] == []


async def test_the_stop_button_stops_and_the_countdown_buttons_come_back_as_clicks():
    import sys

    helper = ("import sys, json\n"
              "print(json.dumps({'t':'click','do':'stop'}), flush=True)\n"
              "print(json.dumps({'t':'click','do':'go_now','ref':'t1'}), flush=True)\n"
              "for l in sys.stdin:\n    if json.loads(l)['t'] == 'quit': break\n")
    bus = EventBus()
    clicks, stops = bus.subscribe(StripClicked), bus.subscribe(StopRequested)
    proc = OverlayProcess(bus, argv=[sys.executable, "-c", helper])
    await proc.start()
    try:
        assert (await asyncio.wait_for(stops.get(), 5)).reason == "overlay"
        ev = await asyncio.wait_for(clicks.get(), 5)
        assert (ev.do, ev.ref) == ("go_now", "t1")
    finally:
        await proc.stop()


def test_looking_at_the_screen_shows_nothing_but_saving_one_is_said():
    from tezdive.core.types import Action, ActionKind
    from tezdive.overlay.wording import describe
    assert describe(Action(ActionKind.SCREENSHOT, text="")) == ""
    assert describe(Action(ActionKind.SCREENSHOT, text="desktop")) == "Saving a screenshot"
