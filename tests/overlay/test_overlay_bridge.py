"""The overlay bridge is pure Python: these run without a Mac or the helper process."""

import asyncio

import pytest

from tezdive.core.events import (
    ActionFinished,
    ActionStarted,
    AgentSaid,
    AnswerReady,
    Countdown,
    Drawing,
    EventBus,
    LiveState,
    NeedsConfirmation,
    SpeechFinal,
    SpeechPartial,
    StripClicked,
    TaskStatus,
    Trouble,
    VoiceActivity,
    VoiceLevel,
)
from tezdive.core.types import Action, ActionKind, ActionResult, Point, Rect
from tezdive.overlay.bridge import OverlayBridge, OverlayProcess, describe
from tezdive.overlay.wording import choices_in, trouble_for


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


@pytest.mark.parametrize("action, label, text", [
    (Action(ActionKind.CLICK), "Share", "Clicking Share"),
    (Action(ActionKind.CLICK), "", "Clicking"),
    (Action(ActionKind.DOUBLE_CLICK), "Plan", "Double-clicking Plan"),
    (Action(ActionKind.TYPE, text="hello"), "", "Typing “hello”"),
    (Action(ActionKind.TYPE, text="hunter2"), "Password", "Typing in the password field"),
    (Action(ActionKind.KEY, text="cmd+shift+t"), "", "Pressing ⌘⇧T"),
    (Action(ActionKind.KEY, text="escape"), "", "Pressing esc"),
    (Action(ActionKind.OPEN, text="TextEdit"), "", "Opening TextEdit"),
    (Action(ActionKind.OPEN, text="https://www.youtube.com/results?q=x"), "", "Going to youtube.com"),
    (Action(ActionKind.OPEN, text="https://mail.google.com"), "", "Going to mail.google.com"),
    (Action(ActionKind.OPEN, text="bbc.co.uk"), "", "Going to bbc.co.uk"),
    (Action(ActionKind.SCROLL, direction="up"), "", "Scrolling up"),
    (Action(ActionKind.FIND, text="Saturday"), "", "Looking for “Saturday”"),
    (Action(ActionKind.WINDOW, shape="minimize"), "", "Minimising the window"),
    (Action(ActionKind.WAIT), "", "Waiting for the page"),
])
def test_steps_are_written_as_doing(action, label, text):
    assert describe(action, label) == text


# ---------------------------------------------------------------- what is under way


def test_what_the_user_says_is_never_sent_to_the_screen():
    bridge, sink = make()
    bridge.handle(SpeechPartial("open the secret garden", 1))
    bridge.handle(TaskStatus("t1", "running", "open the secret garden"))
    bridge.handle(ActionStarted(Action(ActionKind.OPEN, text="Notes")))
    bridge.handle(SpeechPartial("open the secret garden and then", 1))
    assert (sink.strip["state"], sink.strip["text"]) == ("step", "Opening Notes")
    bridge.handle(SpeechFinal("Open the secret garden and then.", 1))
    bridge.handle(Countdown("t1", "paused", 6.0, 10.0, "Send to Sam", heard="the secret garden"))
    bridge.clock.pass_(20)
    assert "garden" not in str(sink.sent)


def test_thinking_is_said_after_a_while_without_a_step():
    bridge, sink = make()
    bridge.handle(TaskStatus("t1", "running", "when is the train"))
    bridge.clock.pass_(1.1)
    assert sink.strip["state"] != "step"
    bridge.clock.pass_(0.2)
    assert (sink.strip["state"], sink.strip["text"]) == ("step", "Thinking")
    bridge.handle(ActionStarted(Action(ActionKind.FIND, text="08:14")))
    assert sink.strip["text"] == "Looking for “08:14”"


async def test_many_events_at_once_are_sent_as_one_message():
    bus, sink = EventBus(), Sink()
    bridge = OverlayBridge(bus, sink, live=True)
    bus.publish(LiveState("listening"))
    bus.publish(TaskStatus("t1", "running", "x"))
    for i in range(1, 60):
        bus.publish(ActionStarted(Action(ActionKind.OPEN, text=f"App {i}")))
    task = asyncio.create_task(bridge.run())
    for _ in range(5):
        await asyncio.sleep(0)
    task.cancel()
    said = [m for m in sink.sent if m["t"] == "strip"]
    assert len(said) <= 2 and said[-1]["text"] == "Opening App 59"


# ---------------------------------------------------------------- answers, questions, yes


def test_an_answer_waits_until_they_stop_talking_and_goes_after_three_seconds():
    bridge, sink = make()
    bridge.handle(SpeechPartial("and what about", 1))
    bridge.handle(AgentSaid("It is 9 km away.", "t1"))
    assert sink.strip["state"] != "answer"
    bridge.handle(SpeechFinal("and what about", 1))
    bridge.clock.pass_(0.5)
    assert sink.strip["state"] == "answer" and sink.strip["text"] == "It is 9 km away."
    assert sink.strip["hold"] == 3
    bridge.handle(AgentSaid("Which one?", "t1", is_question=True))
    assert sink.strip["state"] == "question" and sink.strip["hold"] == 3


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
    assert sink.strip["buttons"][0]["label"] == "Try again" and sink.strip["hold"] == 3
    assert {"t": "pose", "pose": "fallen"} in sink.sent
    bridge.handle(Trouble("No internet.", "I'll carry on when it's back."))
    assert sink.strip["title"] == "No internet." and sink.strip["hold"] == 3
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


def test_the_pointer_goes_on_pause_and_comes_back():
    bridge, sink = make()
    pointer = lambda: [m["on"] for m in sink.sent if m["t"] == "pointer"]
    bridge.handle(LiveState("off"))
    assert pointer()[-1] is False
    n = len(pointer())
    bridge.handle(LiveState("off"))
    assert len(pointer()) == n  # said once
    bridge.handle(LiveState("listening"))
    bridge.handle(ActionStarted(Action(ActionKind.CLICK), Point(10, 10), "Save"))
    assert pointer()[-1] is True
    assert sink.kinds().index("point") > max(i for i, k in enumerate(sink.kinds()) if k == "pointer")


async def test_the_flower_tells_where_it_is():
    import sys

    helper = "print('{\"t\":\"flower\",\"x\":100,\"y\":50,\"w\":46,\"h\":46}', flush=True)\nimport sys\nsys.stdin.read()\n"
    proc = OverlayProcess(argv=[sys.executable, "-c", helper])
    assert not proc.is_flower(120, 70)
    await proc.start()
    try:
        async with asyncio.timeout(5):
            while not proc.is_flower(120, 70):
                await asyncio.sleep(0.01)
        assert not proc.is_flower(99, 70)
    finally:
        await proc.stop()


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


def test_a_paused_countdown_never_goes_by_itself():
    bridge, sink = make()
    bridge.handle(Countdown("t1", "counting", 10.0, 10.0, "Pay ₹1,240.00 to FreshCart"))
    bridge.handle(Countdown("t1", "paused", 6.0, 10.0, "Pay ₹1,240.00 to FreshCart"))
    assert sink.strip["phase"] == "paused"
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


async def test_the_flowers_button_and_the_countdown_buttons_come_back_as_clicks():
    import sys

    helper = ("import sys, json\n"
              "print(json.dumps({'t':'click','do':'toggle'}), flush=True)\n"
              "print(json.dumps({'t':'click','do':'go_now','ref':'t1'}), flush=True)\n"
              "for l in sys.stdin:\n    if json.loads(l)['t'] == 'quit': break\n")
    bus = EventBus()
    clicks = bus.subscribe(StripClicked)
    proc = OverlayProcess(bus, argv=[sys.executable, "-c", helper])
    await proc.start()
    try:
        assert (await asyncio.wait_for(clicks.get(), 5)).do == "toggle"
        ev = await asyncio.wait_for(clicks.get(), 5)
        assert (ev.do, ev.ref) == ("go_now", "t1")
    finally:
        await proc.stop()


def test_looking_at_the_screen_shows_nothing_but_saving_one_is_said():
    from tezdive.core.types import Action, ActionKind
    from tezdive.overlay.wording import describe
    assert describe(Action(ActionKind.SCREENSHOT, text="")) == ""
    assert describe(Action(ActionKind.SCREENSHOT, text="desktop")) == "Saving a screenshot"


# ---------------------------------------------------------------- read aloud
def test_answers_are_read_aloud_and_nothing_else_is():
    bridge, _ = make()
    told = bridge.bus.subscribe(AnswerReady)
    said = lambda: [told.get_nowait().text for _ in range(told.qsize())]
    bridge.handle(TaskStatus("t1", "running", "найди письмо"))
    bridge.handle(ActionStarted(Action(ActionKind.CLICK), Point(1, 1), "Inbox"))
    bridge.handle(Trouble("I can't hear", "Open the lid"))
    bridge.handle(TaskStatus("t1", "stopped", "stopped"))
    assert said() == []
    bridge.handle(AgentSaid("Письмо от Маши.", "t2"))
    assert said() == ["Письмо от Маши."]
    bridge.handle(AgentSaid("Кому отправить?\n- Маше\n- Пете", "t2", is_question=True))
    assert said() == ["Кому отправить?\n- Маше\n- Пете"]
    bridge.handle(TaskStatus("t2", "running", "Маше"))
    bridge.handle(SpeechPartial("И ещё"))  # an answer that comes while they speak waits until they have finished
    bridge.handle(TaskStatus("t2", "done", "Отправлено."))
    assert said() == []
    bridge.handle(SpeechFinal("И ещё"))
    bridge.clock.pass_(1)
    assert said() == ["Отправлено."]


def test_what_is_heard_is_not_shown():
    heard = [True]
    bridge, sink = make(aloud=lambda: heard[0])
    told = bridge.bus.subscribe(AnswerReady)
    bridge.handle(AgentSaid("Письмо от Маши.", "t1"))
    bridge.handle(AgentSaid("Кому отправить?", "t1", is_question=True))
    assert told.qsize() == 2
    assert not any("text" in m for m in sink.sent if m.get("state") in ("answer", "question"))
    assert sink.strip["state"] == "listening"
    bridge.handle(TaskStatus("t1", "running", "Маше"))
    bridge.handle(NeedsConfirmation(Action(ActionKind.CLICK), "delete the file"))
    assert sink.strip["state"] == "yes"  # the buttons are still there
    bridge.handle(Trouble("I can't hear", "Open the lid"))
    bridge.strip.confirm = None
    heard[0] = False  # no voice: then it is read on the screen
    bridge.handle(AgentSaid("Готово.", "t2"))
    assert sink.strip["text"] == "Готово."


# ---------------------------------------------------------------- the flower
def test_the_flower_is_blue_while_it_hears_and_green_while_it_works():
    sink = Sink()
    bridge = OverlayBridge(EventBus(), sink)
    moods = lambda: [m["mood"] for m in sink.sent if m["t"] == "mood"]
    bridge.handle(LiveState("listening"))
    assert moods() == []  # grey from the start
    bridge.handle(VoiceActivity(True))
    assert moods() == ["hearing"]  # before any word is known
    bridge.handle(TaskStatus("t1", "running", "открой заметки"))
    bridge.handle(VoiceActivity(False))
    assert moods() == ["hearing", "working"]
    bridge.handle(VoiceActivity(True))  # it hears them while it works
    bridge.handle(VoiceActivity(False))
    assert moods()[-2:] == ["hearing", "working"]
    bridge.handle(TaskStatus("t1", "done", ""))
    assert moods()[-1] == "idle"
    bridge.handle(VoiceActivity(True))
    bridge.handle(LiveState("off"))  # turned off in the middle of a sentence
    assert moods()[-1] == "idle"


# ---------------------------------------------------------------- the pointer


def test_the_pointer_stays_where_it_finished_until_the_pause():
    bridge, sink = make()
    bridge.handle(TaskStatus("t1", "running", "x"))
    bridge.handle(ActionStarted(Action(ActionKind.CLICK), Point(300, 200), "Save"))
    bridge.handle(TaskStatus("t1", "done", ""))
    sent = len(sink.sent)
    bridge.clock.pass_(60)
    bridge.handle(LiveState("listening"))  # (as after each request)
    assert {m["t"] for m in sink.sent[sent:]} <= {"strip"}  # nothing that moves it or takes it away
    bridge.handle(LiveState("off"))
    assert {"t": "pointer", "on": False} in sink.sent[sent:]


def test_after_a_failure_the_pointer_gets_up_again():
    bridge, sink = make()
    bridge._later = bridge.clock.later
    bridge.handle(TaskStatus("t1", "failed", "no such button"))
    assert [m["pose"] for m in sink.sent if m["t"] == "pose"] == ["fallen"]
    bridge.clock.pass_(3)
    assert [m["pose"] for m in sink.sent if m["t"] == "pose"] == ["fallen", "normal"]
