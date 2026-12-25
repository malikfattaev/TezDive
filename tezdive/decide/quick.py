"""The quick look: what to click or bring to the front, for a request that takes no more than that.

Jev (TypeSafe) writes nothing, it only chooses, in about 0.25 s. It is shown the words while they are
still being said, so that its answer is there when they end: the one thing to click, or the first of several
steps, each of which it chooses in turn until it says that all is done. Unless it is sure of all of it, the
planner is asked, as without it, and goes on from there. What it is sent: the words, what was done for them,
and the names of what the front window shows, of the open windows and of the programs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import subprocess
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..core.protocol import format_action
from ..core.types import Action, ActionKind, AXSnapshot, Target, UIElement
from .prompt import element_score, worth_listing

log = logging.getLogger(__name__)

URL = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-1.16.0"
_MOST = 250  # it chooses out of 255 at most
_WAIT_S = 0.6  # then the planner is asked
_STEP_WAIT_S = 0.7  # for a later step, which is not asked for ahead
_WINDOWS = 12  # open windows it may choose from
_REST_S = 3.0  # after a failure, twice as long after each one more...
_LONG_REST_S = 60.0  # ...up to this; at once when the key or the credit is no good
_NAME, _VALUE, _PLACE = 90, 40, 60  # characters of each

_SURE, _FITS, _NOT = 0.8, 0.6, 0.35
_HALF = 0.5
_PLAINLY = 0.95  # said so far, it is plainly nothing for one click ("открой чат про" is not yet: 0.87)...
_ENOUGH = 3  # ...once there are so many words of it
_SAME_SPEECH_S = 10.0
# (measured on 204 steps of Russian requests on made-up screens: 130 taken, none of them wrong where it was not
# told of a click that had done nothing; "finished" 32 times, all of them right)
_NEXT_SURE, _ELEMENT_SURE = 0.9, 0.85


_SEEN = 0.6


def _ask(question: str, yes: str, no: str) -> dict[str, Any]:
    return {"type": "noul", "instructions": question, "criteria": {"true": yes, "false": no}}


_NEXT_STEP = {
    "type": "choice",
    "instructions": "An assistant operates this Mac to do the whole of `task` (Russian speech, written down by a recogniser "
                    "that spells names by their sound), step by step. After the steps in `already_done`, what is the very "
                    "next step, with the window in `elements` in front?",
    "criteria": {
        "click": "one click on something in `elements`: to open, choose, press or switch it",
        "open": "bring another window of `open_windows` or a program of `programs` to the front",
        "write": "words, a number, a name or a search must be typed now",
        "finished": "everything that `task` asks for has been done by the steps in `already_done`, and the window shows "
                    "it: nothing is left",
        "other": "something else: a right click, a shortcut, scrolling, closing, waiting for something to load, telling "
                 "the user something, or what is needed is not there"}}
_STEP_TARGET = ("Which element should be clicked next to go on with `task`, after what is in `already_done`? Not one that "
                "has been clicked for it already. Names may be in English or shortened.")
_STEP_PLACE = "Which open window or program does `task` want in front next? An open window rather than its program."
_STEP_QUESTIONS = {
    "right": _ask("Is there an element in `elements` whose click is plainly the next step of `task`?",
                  "yes: that element is there, and it is not done yet",
                  "no: it is not there, or it is unclear, or all is done"),
    "there": _ask("Is the window or program that `task` wants next in `open_windows` or `programs`?",
                  "yes: it is there, maybe spelled by its sound or shortened",
                  "no: another one is named, or none, or the one wanted is in front already"),
    "writes": _ask("To do all that `task` asks, must some words, a number or a search be typed at some point?",
                   "yes: write, answer, tell somebody something, search for something, set a value, name something",
                   "no: pressing, opening, choosing or switching things is enough"),
    "asks": _ask("Does `task` ask to be told something in words?",
                 "yes: a question to answer, such as what is in it, when, what he said",
                 "no: it asks to open, press, choose, show, turn on or off something, even when it is said as a question"),
    "left": _ask("After the steps in `already_done`, is something that `task` asks for still left to do?",
                 "yes: a part of it is not done yet, or nothing is done yet",
                 "no: all of it has been done, the window shows it; a further click would be one that nobody asked for"),
    "goes": _ask("Does `task` ask to open, show, start or go to a window or a program, or to do something in it?",
                 "yes: open it, start it, go to it, go back to it, show it, do something in it",
                 "no: it asks to close, quit, hide, minimise, move, resize or delete it, or it names none"),
    "more": _ask("After one single click on an element of `elements`, is something that `task` asks for still left to do?",
                 "yes: it asks for two things, for something to be done to several things, or for something that takes a "
                 "menu, a dialog or a choice after the click",
                 "no: that one click is all of it, or it asks for one thing to be opened, chosen, pressed or switched"),
    "twice": _ask("Is the next step to open a file, a folder, a disk or a song of a list in a program where one click only "
                  "selects it and a double click opens it?",
                  "yes: a file manager, the desktop, a list of songs or of documents to open",
                  "no: a web page, a chat, a letter, a setting, a tab, a menu, a button, or nothing is opened"),
}


@dataclass
class Step:
    """One step of a request that takes only clicking and opening."""

    kind: str  # "click", "open", or "finished": all of it is done
    element: str = ""  # what to click, its id
    name: str = ""  # that, or the window or program, as it was put to the question
    twice: bool = False
    line: str = ""  # the command that brings the window or program to the front


@dataclass
class Answer:
    step: Step | None = None  # what to do first, when it is sure of it
    alone: bool = False  # that is a click, and all they ask for
    plainly_not: bool = False  # it is not for clicking, and more words will not change that
    several: bool = False  # it takes several steps, and on this screen it is not sure of the first


def _key(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


_Asked = tuple[str, str, str]  # the words, and the window they are about


def _question(text: str, snap: AXSnapshot) -> _Asked:
    return _key(text), snap.app, snap.window


def _within(a: UIElement, b: UIElement) -> bool:
    return a.bounds is not None and b.bounds is not None and b.bounds.contains(a.bounds.center)


def choices(snap: AXSnapshot) -> list[UIElement]:
    """What can be clicked and has a name. A thing and the text in it are one choice."""
    frame, seen, out = snap.frame, {}, []
    for el in worth_listing(snap).elements.values():
        if not (el.name or el.value) or not el.enabled or el.role in ("window", "group", "menubar") or el.bounds is None \
                or el.bounds.sliver or frame is not None and el.role != "menuitem" and el.bounds.overlap(frame) is None:
            continue
        same = seen.setdefault((el.name or el.value).strip().lower(), [])
        if any(_within(el, other) or _within(other, el) for other in same):
            continue
        same.append(el)
        out.append(el)
    if len(out) > _MOST:
        best = {e.id for e in sorted(out, key=element_score, reverse=True)[:_MOST]}
        out = [e for e in out if e.id in best]
    return out


def _line(el: UIElement) -> str:
    value = "" if el.role == "securetextfield" else " ".join(el.value.split())[:_VALUE]
    return f'{el.role} "{" ".join(el.name.split())[:_NAME]}"' + (f" {value}" if value and value != el.name else "")


def _lines(snap: AXSnapshot, els: list[UIElement]) -> list[str]:
    """One line for each. Those that read the same are told apart by what they are in (two chats called
    "General", each in its project)."""
    lines = [_line(e) for e in els]
    often = Counter(lines)
    for i, el in enumerate(els):
        if often[lines[i]] < 2:
            continue
        up = snap.elements.get(el.parent or "")
        while up is not None and (up.role == "window" or not up.name.strip()):
            up = snap.elements.get(up.parent or "")
        if up is not None:
            lines[i] += f' in "{" ".join(up.name.split())[-_PLACE:]}"'
    return lines


def _nth(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def told(el: UIElement, snap: AXSnapshot, twice: bool = False) -> str:
    """A click, as the question about the next step is told of it: with its place among its like, since "the
    second one" can no longer be counted once the screen has changed. (Without it, half of such steps were not
    taken, and one in twelve went on to a click nobody asked for.)"""
    same = [e.id for e in choices(snap) if e.role == el.role]
    place = f" (the {_nth(same.index(el.id) + 1)} {el.role} of {len(same)})" if el.id in same and len(same) > 1 else ""
    return f'{"double_click" if twice else "click"} "{" ".join(el.name.split())[:_NAME]}"{place}'


def told_step(action: Action, snap: AXSnapshot | None) -> str:
    """Any step, as the questions are told of it. Not the words that were typed: only how many."""
    el = snap.elements.get(action.target.element or "") if snap is not None and action.target is not None else None
    if snap is not None and el is not None and action.kind in (ActionKind.CLICK, ActionKind.DOUBLE_CLICK):
        return told(el, snap, action.kind == ActionKind.DOUBLE_CLICK)
    if action.kind == ActionKind.TYPE:
        return f"type {len(action.text)} characters" + (f' into {el.role} "{el.name[:_NAME]}"' if el is not None else "")
    return format_action(action)


# (measured on 38 steps, four of them on real screens: 16 to 18 of the 18 finished ones seen, none of the 20 others
# taken for finished)
_CHECK_QUESTIONS = {
    "left": _ask("After the steps in `already_done`, is something that `task` asks for still left to do?",
                 "yes: a part of it is not done yet, what was typed is not sent or saved, or another step is needed",
                 "no: all that it asks for has been done by those steps"),
    "waits": _ask("Does the window now want something from the user before what `task` asks for is really done?",
                  "yes: a question to answer, a confirmation, a form to fill in or to save, a sign-in, an error, or it is "
                  "still loading",
                  "no: nothing in it holds up what was asked for"),
    "shows": _ask("Does the window now look the way it does when what `task` asks for has been done?",
                  "yes: what was opened, sent, switched, found or changed can be seen there, or what was closed or deleted "
                  "is gone",
                  "no: it looks as before, or shows something else, or it cannot be told"),
    "asks": _STEP_QUESTIONS["asks"],
}


def check_request(task: str, done: list[str], snap: AXSnapshot) -> dict[str, Any]:
    return {"model": MODEL, "questions": _CHECK_QUESTIONS,
            "state": {"task": task, "already_done": done, "front_app": snap.app, "window": snap.window[:_NAME],
                      "elements": _lines(snap, choices(snap))}}


def read_check(answers: dict[str, Any]) -> str:
    yes = {k: float(answers[k]["noul"]) for k in _CHECK_QUESTIONS}
    if yes["waits"] > _NOT:
        return "held up"
    return "yes" if max(yes["left"], yes["asks"]) <= _NOT and yes["shows"] >= _SEEN else ""


def places(snap: AXSnapshot, programs: list[str]) -> list[tuple[str, str]]:
    """The windows and programs that can be brought to the front: what each is called, and the command that does it."""
    out = [(f'window "{w.app}: {" ".join(w.title.split())[:_NAME]}"', f"window front #{w.id}") for w in snap.windows[:_WINDOWS]]
    names = [n for n in dict.fromkeys([*snap.running, *programs]) if '"' not in n]
    return out + [(f'program "{n}"', f'open "{n}"') for n in names[:_MOST - len(out)]]


def _in_front(snap: AXSnapshot) -> set[str]:
    front = {f'open "{snap.app}"'}
    if snap.windows and snap.windows[0].app == snap.app:
        front.add(f"window front #{snap.windows[0].id}")
    return front


def step_request(task: str, done: list[str], snap: AXSnapshot, els: list[UIElement], where: list[tuple[str, str]]) -> dict[str, Any]:
    lines, called = _lines(snap, els), [name for name, _line_ in where]
    questions: dict[str, Any] = {"next": _NEXT_STEP, **_STEP_QUESTIONS}
    if lines:
        questions["target"] = {"type": "choice", "instructions": _STEP_TARGET, "criteria": {f"e{i}": ln for i, ln in enumerate(lines)}}
    if called:
        questions["place"] = {"type": "choice", "instructions": _STEP_PLACE, "criteria": {f"o{i}": n for i, n in enumerate(called)}}
    return {"model": MODEL, "questions": questions,
            "state": {"task": task, "already_done": done or ["nothing yet"], "front_app": snap.app, "window": snap.window[:_NAME],
                      "elements": lines, "open_windows": [n for n in called if n.startswith("window")],
                      "programs": [n for n in called if n.startswith("program")]}}


def read_step(answers: dict[str, Any], els: list[UIElement], where: list[tuple[str, str]], snap: AXSnapshot) -> Step | None:
    """The step it is sure of, or None: then the planner is asked."""
    yes = {k: float(answers[k]["noul"]) for k in _STEP_QUESTIONS}
    kind = answers["next"]["choice"]
    if max(yes["writes"], yes["asks"]) > _NOT or float(answers["next"]["probabilities"][kind]) < _NEXT_SURE:
        return None
    if kind == "finished":
        return Step("finished") if yes["left"] <= _NOT else None
    if yes["left"] < _FITS:
        return None
    if kind == "click" and "target" in answers:
        if max(answers["target"]["probabilities"].values()) < _ELEMENT_SURE or yes["right"] < _FITS:
            return None
        el = els[int(answers["target"]["choice"][1:])]
        return Step("click", el.id, el.name, yes["twice"] >= _HALF)
    if kind == "open" and "place" in answers:
        name, line = where[int(answers["place"]["choice"][1:])]
        if max(answers["place"]["probabilities"].values()) < _SURE or min(yes["there"], yes["goes"]) < _FITS or line in _in_front(snap):
            return None
        return Step("open", name=name, line=line)
    return None


def _things(snap: AXSnapshot) -> frozenset[str]:
    return frozenset(e.id for e in choices(snap))


def _still(answer: Answer, things: frozenset[str], snap: AXSnapshot) -> bool:
    """An answer about an earlier look at this window holds: what it chose is there, or nothing has come or gone."""
    step = answer.step
    if step is not None and step.kind == "click":
        el = snap.elements.get(step.element)
        return el is not None and el.enabled and el.name == step.name
    if step is not None and step.kind == "open":  # (a playing video changes its page all the time)
        return not step.line.startswith("window front #") or step.line.rpartition("#")[2] in {w.id for w in snap.windows}
    return things == _things(snap)


def read(answers: dict[str, Any], els: list[UIElement], where: list[tuple[str, str]], snap: AXSnapshot) -> Answer:
    """The answer about the first step."""
    yes = {k: float(answers[k]["noul"]) for k in _STEP_QUESTIONS}
    step = read_step(answers, els, where, snap)
    return Answer(step, step is not None and step.kind == "click" and yes["more"] <= _HALF,
                  step is None and max(yes["writes"], yes["asks"]) >= _PLAINLY, step is None and yes["more"] >= _PLAINLY)


class Quick:
    def __init__(self, key: str, client: Any = None) -> None:
        if client is None:
            import httpx

            # (kept open: a new connection costs as much as the answer)
            client = httpx.AsyncClient(timeout=3.0, limits=httpx.Limits(keepalive_expiry=300.0))
        self._client, self._auth = client, {"Authorization": f"Bearer {key}"}
        self.on_usage: Callable[[str, dict[str, int]], object] | None = None
        self.programs: list[str] = []  # that are installed: it may open them
        self._asking: dict[_Asked, asyncio.Task[Answer | None]] = {}  # the questions under way
        self._next: tuple[str, AXSnapshot] | None = None  # words that came in meanwhile
        self._waited: _Asked | None = None  # the question whose answer did not come in time
        self._last: tuple[str, Answer, float] | None = None
        # answers of this speech, by their question, with the screen they were about
        self._known: dict[_Asked, tuple[Answer, float, frozenset[str]]] = {}
        self._off_until, self._failures = 0.0, 0

    @property
    def on(self) -> bool:
        return time.monotonic() >= self._off_until

    async def _ask(self, body: dict[str, Any], read_it: Callable[[dict[str, Any]], Any]) -> Any:
        """What `read_it` makes of the answers; None when there are none."""
        t0 = time.monotonic()
        try:
            r = await self._client.post(URL, json=body, headers=self._auth)
            r.raise_for_status()
            reply = r.json()
            if self.on_usage is not None:
                self.on_usage(MODEL, {"input": reply.get("usage", {}).get("input_tokens", 0)})
            made = read_it(reply["answers"])
        except Exception as e:  # noqa: BLE001 - the planner is asked instead
            code = getattr(getattr(e, "response", None), "status_code", 0)
            rest = _LONG_REST_S if code in (401, 402, 403) else min(_REST_S * 2**self._failures, _LONG_REST_S)
            self._failures += 1
            log.warning("no quick look for %.0f s: %s after %.1f s", rest, code or type(e).__name__, time.monotonic() - t0)
            self._off_until = time.monotonic() + rest
            return None
        self._failures = 0
        return made

    async def _first(self, text: str, snap: AXSnapshot) -> Answer | None:
        els, where, t0 = choices(snap), places(snap, self.programs), time.monotonic()
        answer: Answer | None = await self._ask(step_request(text, [], snap, els, where), lambda a: read(a, els, where, snap))
        if answer is None:
            return None
        log.info("quick look: %.0f ms, %d things, %s", (time.monotonic() - t0) * 1000, len(els),
                 f"first {answer.step.kind}" if answer.step is not None else "not sure")
        self._last = (_key(text), answer, time.monotonic())
        # (a step is done as soon as it has been said, while they go on speaking: its words were asked about earlier)
        self._known = {k: v for k, v in self._known.items() if time.monotonic() - v[1] < _SAME_SPEECH_S}
        self._known[_question(text, snap)] = (answer, time.monotonic(), _things(snap))
        return answer

    def _begin(self, text: str, snap: AXSnapshot) -> asyncio.Task[Answer | None]:
        asked, self._next = _question(text, snap), None
        task = self._asking[asked] = asyncio.create_task(self._first(text, snap))

        def over(_task: asyncio.Task[Answer | None]) -> None:
            if self._asking.get(asked) is _task:
                del self._asking[asked]
            if not self._asking and self._next is not None:
                self.hear(*self._next)
        task.add_done_callback(over)
        return task

    def _answered(self, text: str, snap: AXSnapshot) -> Answer | None:
        known = self._known.get(_question(text, snap))
        return known[0] if known is not None and time.monotonic() - known[1] < _SAME_SPEECH_S \
            and _still(known[0], known[2], snap) else None

    def hear(self, text: str, snap: AXSnapshot) -> None:
        """The words so far. One question at a time: of what comes in meanwhile only the newest is asked."""
        if not self.on or _question(text, snap) in self._asking or self._answered(text, snap) is not None:
            self._next = None
        elif self._asking:
            self._next = (text, snap)
        else:
            self._begin(text, snap)

    def plainly_not(self, text: str, here: bool = False) -> bool:
        """What was heard of these words before is enough to know that the planner is needed. `here`: on the
        screen as it is; another one may show what to begin with."""
        if self._last is None:
            return False
        said, answer, at = self._last
        return (answer.plainly_not or here and answer.several) and time.monotonic() - at < _SAME_SPEECH_S and (
            _key(text) == said or len(said.split()) >= _ENOUGH and _key(text).startswith(said))

    async def look(self, text: str, snap: AXSnapshot) -> Answer | None:
        """The answer for these words in this window; None when there is none in time. It is asked at once,
        whatever is still being asked about fewer words."""
        if self.plainly_not(text):
            return None
        if (known := self._answered(text, snap)) is not None:
            return known
        if not self.on:
            return None
        wanted = _question(text, snap)
        task = self._asking.get(wanted)
        if task is not None and self._waited == wanted:
            return None  # (it was waited for once)
        try:
            async with asyncio.timeout(_WAIT_S):
                return await asyncio.shield(task or self._begin(text, snap))
        except TimeoutError:
            self._waited = wanted
            return None

    async def step(self, task: str, done: list[str], snap: AXSnapshot) -> Step | None:
        """The next step of a request that takes only clicking and opening, after those in `done`. None: the
        planner is to be asked."""
        if not done:
            answer = await self.look(task, snap)
            return answer.step if answer is not None else None
        if not self.on:
            return None
        els, where, t0 = choices(snap), places(snap, self.programs), time.monotonic()
        step = None
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_STEP_WAIT_S):
                step = await self._ask(step_request(task, done, snap, els, where), lambda a: read_step(a, els, where, snap))
        log.info("quick look: %.0f ms, %d things, step %d: %s", (time.monotonic() - t0) * 1000, len(els), len(done) + 1,
                 step.kind if step is not None else "not sure")
        return step

    async def finished(self, task: str, done: list[str], snap: AXSnapshot) -> str:
        """"yes": it is sure that these steps were all of it and that the window shows it, so the planner need not
        look. "held up": the window wants something first. "" otherwise."""
        if not self.on or not done:
            return ""
        t0, how = time.monotonic(), None
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_STEP_WAIT_S):
                how = await self._ask(check_request(task, done, snap), read_check)
        log.info("quick look: %.0f ms, finished: %s", (time.monotonic() - t0) * 1000, how or "not sure")
        return how or ""

    async def click(self, text: str, snap: AXSnapshot) -> Action | None:
        """The one click that is all they ask for."""
        answer = await self.look(text, snap)
        if answer is None or answer.step is None or not answer.alone:
            return None
        el = snap.elements.get(answer.step.element)
        if el is None or el.name != answer.step.name or not el.enabled:
            return None  # the screen has changed since
        return Action(ActionKind.DOUBLE_CLICK if answer.step.twice else ActionKind.CLICK, target=Target(element=el.id))

    async def close(self) -> None:
        for task in list(self._asking.values()):
            task.cancel()
        await self._client.aclose()


def saved_key() -> str:
    """The key, from the environment or the keychain ("" when there is none: all goes to the planner)."""
    import os

    if key := os.environ.get("TYPESAFE_API_KEY", "").strip():
        return key
    try:
        return subprocess.run(["/usr/bin/security", "find-generic-password", "-s", "TypeSafe", "-w"], capture_output=True,
                              text=True, timeout=3, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
