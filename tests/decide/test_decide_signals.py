"""Canvas pages that wake TezDive (TezDive.signal) and sessions that last until "stop".
Fakes only: FakePlanner, a fake platform whose screenshots say what the camera shows, and the
bus standing in for the overlay helper."""

import asyncio

from decide_fakes import ScriptedPlatform, fast_settler

from tezdive.core.events import (
    AgentSaid,
    CanvasSignal,
    Drawing,
    EventBus,
    OverlayReport,
    TaskStatus,
)
from tezdive.core.types import Frame, now_ms
from tezdive.decide.planners import FakePlanner
from tezdive.decide.prompt import ScreenshotPolicy
from tezdive.decide.runner import TaskRunner

COUNTDOWN = ('canvas rps keep\n<div id="n">3</div>\n'
             '<script>setTimeout(() => signal("countdown_end", {round: 1}), 3000)</script>\nend canvas\n')


class Camera(ScriptedPlatform):
    """Each screenshot is new, and its bytes say what is in front of the camera right then."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.showing = "nothing"
        self.shots = 0

    async def capture_frame(self, max_width=1280, min_change=0.002):
        self.shots += 1
        return Frame(taken_ms=now_ms(), width=800, height=600, png=f"shows:{self.showing}".encode())


def make(planner, platform=None, **kw):
    platform = platform or Camera()
    kw.setdefault("settler", fast_settler())
    kw.setdefault("screenshot_policy", ScreenshotPolicy(min_elements=0))
    kw.setdefault("canvas_wait_s", 0.01)
    return TaskRunner(platform, planner, **kw), platform


def user_msgs(planner, call):
    return [m for m in planner.calls[call].messages if m.role == "user"]


async def until(cond, s=3.0):
    for _ in range(int(s / 0.005)):
        if cond():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition never came true")


async def test_a_signal_said_over_speech_waits_and_keeps_the_screenshot_of_its_moment():
    bus = EventBus()
    planner = FakePlanner([COUNTDOWN + 'done "Show your hand at zero."\n', 'done "Score kept."\n', 'done "Rock wins."\n'])
    runner, cam = make(planner, bus=bus, conversation=True)
    runner.user_speaking = True  # they are talking: the task waits for their words
    task = asyncio.create_task(runner.run("play rock paper scissors", "t1"))
    await until(lambda: len(planner.calls) == 1 and not runner._q)
    cam.showing = "rock"
    assert await runner.signal(CanvasSignal("countdown_end", '{"round":1}', '{"mine":"paper"}', "rps"))
    cam.showing = "hand down"
    await runner.add("and keep the score")  # said while the signal waits
    await until(lambda: len(planner.calls) >= 2 and not runner._q)
    assert len(planner.calls) == 2
    second = user_msgs(planner, 1)[-1].text
    assert "keep the score" in second and "signalled" not in second  # speech first, signal held
    runner.user_speaking = False
    await until(lambda: len(planner.calls) == 3 and runner.resting)  # the canvas still signals: it waits
    await runner.stop()
    assert (await asyncio.wait_for(task, 3)).state == "stopped"
    third = user_msgs(planner, 2)[-1]
    assert "countdown_end from canvas rps" in third.text and '"mine":"paper"' in third.text
    assert '{"round":1}' in third.text
    assert third.images == [b"shows:rock"]  # taken when it came, not when the turn began


def last_user(messages):
    return [m for m in messages if m.role == "user"][-1].text


async def test_thirty_signals_play_on_without_a_step_or_turn_limit_until_stop():
    def planner_script(messages):
        if "signalled" in last_user(messages):
            return ('canvas update\ndocument.getElementById("n").textContent = "3"\nend canvas\n'
                    'canvas update\nTezDive.state.round = 1\nend canvas\ndone "Next round."\n')
        return COUNTDOWN + 'done "Go!"\n'

    bus = EventBus()
    status = bus.subscribe(TaskStatus)
    planner = FakePlanner([], when_exhausted=planner_script)
    planner.responses = [planner_script] * 40
    runner, _ = make(planner, bus=bus, conversation=True, max_steps=5, max_turns=25)
    task = asyncio.create_task(runner.run("let's play, keep score", "t1"))
    for i in range(30):
        await until(lambda i=i: runner.resting and runner._rests == i + 1)
        assert await runner.signal(CanvasSignal("countdown_end", widget="rps"))
    await until(lambda: runner.resting and runner._rests == 31)
    assert runner.running and runner.steps == 1 + 2 * 30  # far past max_steps=5 in all
    await runner.steer("stop")
    out = await asyncio.wait_for(task, 3)
    assert out.state == "stopped" and len(planner.calls) == 31  # past max_turns=25 too
    states = []
    while not status.empty():
        states.append(status.get_nowait().state)
    assert "failed" not in states and states.count("armed") == 31
    assert not await runner.signal(CanvasSignal("countdown_end", widget="rps"))  # none after stop


async def test_an_armed_session_ends_after_quiet_minutes_and_takes_its_canvas_down():
    bus = EventBus()
    shown, said = bus.subscribe(Drawing), bus.subscribe(AgentSaid)
    planner = FakePlanner([COUNTDOWN + 'done "Show your hand at zero."\n'])
    runner, _ = make(planner, bus=bus, conversation=True, idle_s=0.2)
    out = await asyncio.wait_for(runner.run("rock paper scissors", "t1"), 3)
    assert out.state == "done" and "quiet" in out.message
    assert said.get_nowait().text == "Show your hand at zero."  # said when it began to wait
    ops = []
    while not shown.empty():
        e = shown.get_nowait()
        ops.append((e.op, e.id))
    assert ops == [("canvas", "rps"), ("canvas_clear", "rps")]


async def test_a_canvas_without_signals_still_ends_at_done():
    planner = FakePlanner(['canvas score\n<b>0 - 0</b>\nend canvas\ndone "Score is up."\n'])
    runner, _ = make(planner, conversation=True)
    out = await asyncio.wait_for(runner.run("show a score", "t1"), 3)
    assert out.state == "done" and out.message == "Score is up."


async def test_clearing_the_signalling_canvas_lets_the_task_end():
    planner = FakePlanner([COUNTDOWN + 'done "Go!"\n', 'canvas clear rps\ndone "Game over."\n'])
    runner, _ = make(planner, conversation=True)
    task = asyncio.create_task(runner.run("play", "t1"))
    await until(lambda: runner.resting)
    await runner.steer("that's enough, take it down")
    out = await asyncio.wait_for(task, 3)
    assert out.state == "done" and out.message == "Game over."


async def test_2048_on_autoplay_makes_150_moves_until_stop():
    moves = []

    def on_perform(action, _p):
        if action.kind.value == "key":
            moves.append(action.text)
            if len(moves) == 150:
                asyncio.get_running_loop().create_task(runner.steer("stop"))

    planner = FakePlanner([], when_exhausted="key left\nkey up\nkey right\nkey down\nkey left\n")
    runner, _ = make(planner, ScriptedPlatform(on_perform=on_perform), conversation=True, max_steps=60, max_turns=25)
    out = await asyncio.wait_for(runner.run("play 2048 automatically", "t1"), 10)
    assert out.state == "stopped" and 150 <= len(moves) <= 155
    assert len(planner.calls) >= 30  # more answers than max_turns, more moves than max_steps


async def test_without_until_stop_words_the_old_limits_hold():
    planner = FakePlanner([], when_exhausted="key left\nkey up\n")
    runner, _ = make(planner, conversation=True, max_steps=10, max_turns=25)
    out = await asyncio.wait_for(runner.run("play 2048", "t1"), 5)
    assert out.state == "failed" and "step limit" in out.message


# ---------------------------------------------------------------- rock paper scissors, end to end


class FakePage:
    """Stands in for the overlay helper's canvas page: it answers each script with ok, keeps
    what the planner stores in TezDive.state, and signals the way a countdown would."""

    def __init__(self, bus):
        self.bus, self.state, self.canvases, self.rounds = bus, {}, set(), 0
        self.q = bus.subscribe(Drawing)
        self.cleared = []  # ids of single drawings taken down

    async def run(self):
        import re

        while True:
            ev = await self.q.get()
            if ev.op == "canvas":
                self.canvases.add(ev.id)
            elif ev.op == "canvas_js":
                self.state.update(re.findall(r'TezDive\.state\.(\w+) = "(\w+)"', ev.text))
            elif ev.op == "clear" and ev.id:
                self.cleared.append(ev.id)
            elif ev.op == "clear":
                self.cleared.append("ALL")
                self.state, self.canvases = {}, set()
            if ev.op in ("canvas", "canvas_js"):
                self.bus.publish(OverlayReport("ok", ev.id))

    def fire(self, at_ms):
        import json

        self.rounds += 1
        self.bus.publish(CanvasSignal("countdown_end", json.dumps({"round": self.rounds}),
                                      json.dumps(self.state), "rps", at_ms=at_ms))


class RunnerAgent:
    """The conductor's view of one runner (what tezdive/agent.py does for the real one)."""

    def __init__(self, runner):
        self.runner = runner

    def running_instruction(self):
        return self.runner._task_text if self.runner.running else ""

    def at_rest(self):
        return self.runner.resting

    async def signal(self, ev):
        return await self.runner.signal(ev)

    async def steer(self, text):
        await self.runner.steer(text)

    async def stop(self, task_id=None):
        await self.runner.stop()


BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}


class RpsPlanner:
    """A planner that plays by the rules it is given: its move is fixed in the page before the
    reveal, and it judges from what the signal hands back, the picture and the name tags."""

    MOVES = ("rock", "paper", "scissors", "paper", "rock", "scissors")

    def __init__(self):
        self.judged = []  # (round, my move as read back, each person's hand)

    def __call__(self, messages):
        import json
        import re

        text = last_user(messages)
        if "Your canvas signalled" not in text:
            if "faces: 2 found" not in text:
                return "faces\n"
            return ('draw label #face1 "Sam"\ndraw label #face2 "Maya"\n'
                    "draw clear\n"  # (it meant the old scoreboard: the tags must stay)
                    'canvas score keep\n<div id="s">0 0 0</div>\nend canvas\n' + COUNTDOWN
                    + f'canvas update\nTezDive.state.mine = "{self.MOVES[0]}"\nend canvas\n'
                    'done "Show your hands when it hits zero."\n')
        stored = json.loads(re.search(r"stored in the page (\{.*\})", text).group(1))
        rnd = json.loads(re.search(r"data (\{.*?\})", text).group(1))["round"]
        image = [m for m in messages if m.role == "user"][-1].images[0].decode()
        hands = dict(pair.split("=") for pair in image.removeprefix("shows:").split(","))
        tags = re.findall(r'#face\d "(\w+)" \(towards the (\w+)', text)
        assert dict(tags) == {"Sam": "left", "Maya": "right"}, text
        mine = stored["mine"]
        self.judged.append((rnd, mine, hands))
        wins = [who for who, hand in hands.items() if BEATS[hand] == mine]
        return (f'canvas update\ndocument.getElementById("s").textContent = "{rnd}"\n'
                f'TezDive.state.mine = "{self.MOVES[rnd]}"\nend canvas\n'
                f'done "Round {rnd}: I had {mine}. {", ".join(wins) or "Nobody"} beat me."\n')


async def test_rock_paper_scissors_with_two_faces_five_rounds_move_and_judgement_agree():
    from tezdive.core.types import Rect
    from tezdive.live.conductor import Conductor

    bus = EventBus()
    said = bus.subscribe(AgentSaid)

    class TwoFaces(Camera):
        async def find_faces(self):
            return [Rect(150, 200, 120, 120), Rect(550, 200, 120, 120)]

    brain = RpsPlanner()
    planner = FakePlanner([brain] * 20)
    runner, cam = make(planner, TwoFaces(), bus=bus, conversation=True)
    page = FakePage(bus)
    conductor = Conductor(RunnerAgent(runner), bus)
    helpers = [asyncio.create_task(page.run()), asyncio.create_task(conductor.watch())]
    hands = [("paper", "scissors"), ("paper", "paper"), ("scissors", "rock"), ("rock", "rock"), ("paper", "scissors")]
    try:
        task = asyncio.create_task(runner.run("I'm Sam on the left, Maya's on the right. Play rock "
                                              "paper scissors with us and keep score", "t1"))
        stored = []
        t0 = now_ms()
        for i, (p, m) in enumerate(hands):
            await until(lambda i=i: runner.resting and runner._rests == i + 1)
            stored.append(page.state["mine"])
            cam.showing = f"Sam={p},Maya={m}"
            shots = cam.shots
            page.fire(t0 + 1500 * i)
            await until(lambda shots=shots: cam.shots > shots)  # the screenshot of that moment
            cam.showing = "Sam=rock,Maya=rock"  # hands down a moment later: must not be what is judged
        await until(lambda: runner.resting and runner._rests == 6)
        assert conductor.decisions == [] and len(brain.judged) == 5
        for (rnd, mine, seen), want, (p, m) in zip(brain.judged, stored, hands, strict=True):
            assert mine == want  # what it judged with is the move it stored before the reveal
            assert seen == {"Sam": p, "Maya": m}
        assert [r for r, _m, _h in brain.judged] == [1, 2, 3, 4, 5]
        assert page.cleared == []  # draw clear did not take the name tags (nothing else was up)
        assert await conductor.hear("stop") == "stop"
        assert (await asyncio.wait_for(task, 3)).state == "stopped"
        page.fire(t0 + 20_000)
        await asyncio.sleep(0.05)
        assert page.rounds == 6 and len(brain.judged) == 5  # nothing after stop
        texts = []
        while not said.empty():
            texts.append(said.get_nowait().text)
        assert texts[0] == "Show your hands when it hits zero." and texts[1] == "Round 1: I had rock. Sam beat me."
    finally:
        for h in helpers:
            h.cancel()
        await runner.follower.stop()


async def test_draw_clear_keeps_name_tags_and_draw_clear_all_takes_them():
    from tezdive.core.protocol import format_action, parse_line
    from tezdive.core.types import Rect

    assert format_action(parse_line("draw clear all")) == "draw clear all"
    assert format_action(parse_line("draw clear")) == "draw clear"

    class TwoFaces(Camera):
        async def find_faces(self):
            return [Rect(150, 200, 120, 120), Rect(550, 200, 120, 120)]

    bus = EventBus()
    shown = bus.subscribe(Drawing)
    planner = FakePlanner(["faces\n", ('draw label #face1 "Sam"\ndraw circle #e3\n'
                                        'canvas score\n<b>0</b>\nend canvas\ndraw clear\ndone "Redrawn."\n'),
                           'click #e3\ndone "Saved."\n', "done\n", 'draw clear all\ndone "All gone."\n'])
    runner, _ = make(planner, TwoFaces(), bus=bus, conversation=True)
    try:
        assert (await runner.run("tag me and put up a score", "t1")).state == "done"
        ops = []
        while not shown.empty():
            e = shown.get_nowait()
            ops.append((e.op, e.id))
        assert ops == [("add", ops[0][1]), ("add", ops[1][1]), ("canvas", "score"),
                       ("clear", ops[1][1]), ("canvas_clear", "score")]  # the circle and the canvas, not the tag
        await runner.run("now save", "t2", resume=True)  # work in an app: the tag stays on its face
        assert 'On your overlay now: label "Sam"' in user_texts_last(planner)
        assert runner.follower.items.describe() == 'label "Sam"'
        await runner.run("start over with a fresh board", "t3", resume=True)  # (all: it meant them too)
        assert shown.get_nowait().op == "clear" and runner.follower.items.describe() == ""
    finally:
        await runner.follower.stop()


def user_texts_last(planner):
    return [m.text for m in planner.calls[-1].messages if m.role == "user"][-1]


async def test_the_history_keeps_a_short_stub_of_each_canvas_not_its_body():
    big = "<style>" + "#s{color:#fff}" * 40 + "</style>"
    planner = FakePlanner([
        (f'canvas score keep\n{big}\n<div id="s">0</div><div id="n">3</div>\n'
         '<script>setTimeout(() => signal("countdown_end"), 3000)</script>\nend canvas\ndone "Up."\n'),
        'canvas update\ndocument.getElementById("s").textContent = "1"\nend canvas\ndone "1 point."\n',
        'done "ok"\n'])
    runner, _ = make(planner, conversation=True)
    task = asyncio.create_task(runner.run("keep score", "t1"))
    await until(lambda: runner.resting)
    await runner.steer("give me a point")
    await until(lambda: runner.resting and runner._rests == 2)
    await runner.steer("thanks")
    await until(lambda: len(planner.calls) == 3)
    await runner.stop()
    await task
    said = [m.text for m in planner.calls[2].messages if m.role == "assistant"]
    assert said[0].startswith("// canvas score: ") and "chars, kept (keep); ids s, n; signals countdown_end" in said[0]
    assert "color:#fff" not in "\n".join(said) and len(said[0]) < 120
    assert said[1].startswith("canvas update") and "textContent" in said[1]  # short updates stay as written


async def test_a_failed_canvas_stays_whole_for_the_fix():
    from tezdive.decide.runner import canvas_stub

    assert canvas_stub('canvas t "<b id=\\"x\\">1</b>"') == "// canvas t: 15 chars, kept; ids x"
    assert canvas_stub("click #e3") == "click #e3" and canvas_stub("canvas clear t") == "canvas clear t"
    assert canvas_stub("canvas update " + '"' + "x" * 300 + '"').startswith("// canvas update: 300 chars")

    bus = EventBus()
    shown = bus.subscribe(Drawing)
    planner = FakePlanner(['canvas t\n<b id="x">1</b><script>boom()</script>\nend canvas\n', 'done "Fixed."\n'])
    runner, _ = make(planner, bus=bus, canvas_wait_s=1.0)

    async def overlay():
        await shown.get()
        bus.publish(OverlayReport("error", "t", "Can't find variable: boom"))

    helper = asyncio.create_task(overlay())
    await runner.run("show it", "t1")
    await helper
    assert "boom()" in next(m.text for m in planner.calls[1].messages if m.role == "assistant")


async def test_a_copied_canvas_record_is_refused_and_the_planner_is_told():
    from tezdive.decide.runner import canvas_stub

    line = 'canvas rps "<b id=\\"n\\">3</b><script>TezDive.start = () => signal(\\"go\\")</script>"'
    assert canvas_stub(line).endswith("; ids n; signals go; functions TezDive.start()")
    planner = FakePlanner(['say "Round 2"\n// canvas rps: 900 chars, kept; ids n\ndone "Counting down."\n',
                           'canvas update\nTezDive.start()\nend canvas\ndone "Counting down."\n'])
    runner, _ = make(planner, conversation=True)
    out = await runner.run("next round", "t1")
    assert out.state == "done" and len(planner.calls) == 2
    told = user_texts_last(planner)
    assert "only records of what you wrote before" in told and "You wrote no command" not in told


async def test_a_script_that_fails_later_wakes_the_planner_instead_of_leaving_it_waiting():
    bus = EventBus()
    planner = FakePlanner([COUNTDOWN + 'done "Go!"\n',
                           'canvas update\nTezDive.state.mine = "rock"\nTezDive.start()\nend canvas\ndone "Fixed."\n'])
    runner, _ = make(planner, bus=bus, conversation=True)
    task = asyncio.create_task(runner.run("play", "t1"))
    await until(lambda: runner.resting)
    bus.publish(OverlayReport("error", "", "TypeError: undefined is not an object (evaluating 'TezDive.state.mine.x')"))
    bus.publish(OverlayReport("error", "", "TypeError: undefined is not an object (evaluating 'TezDive.state.mine.x')"))
    await until(lambda: len(planner.calls) == 2 and runner.resting)
    told = user_texts_last(planner)
    assert "SCRIPT ERROR in your canvas: \"TypeError" in told and "will not signal" in told
    await runner.stop()
    await task
    assert len(planner.calls) == 2  # the same error twice is one turn


def test_canvas_name_update_is_read_as_an_update_block():
    from tezdive.core.protocol import CanvasBlocks, parse_line

    b = CanvasBlocks()
    out = [line for raw in ("canvas rps update", "TezDive.start(2)", "end canvas") for line in b.feed(raw)]
    assert out == ['canvas update "TezDive.start(2)"']
    assert parse_line(out[0]).shape == "update"


async def test_finished_words_cut_off_the_answer_about_the_unfinished_ones():
    """The answer about "open notes and" is still coming when the step ends differently: it is
    dropped at once and the finished words are planned, not queued behind it (1.2 s live)."""
    planner = FakePlanner([[(5000, "wait 0\n")], 'done "Typed."\n'])
    runner, _cam = make(planner, conversation=True)
    runner.user_speaking = True
    task = asyncio.create_task(runner.run("open notes and", "t1", draft=True))
    await until(lambda: len(planner.calls) == 1)
    said = now_ms()
    assert runner.close_draft("open notes and type hello")
    runner.user_speaking = False
    await until(lambda: len(planner.calls) == 2)
    assert planner.calls[1].started_ms - said < 1000
    assert planner.calls[0].cancelled
    assert "type hello" in user_msgs(planner, 1)[-1].text
    assert (await asyncio.wait_for(task, 3)).state == "done"
