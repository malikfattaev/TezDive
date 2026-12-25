"""The quick look: which one thing on the screen to click, for a request that takes no more than that.

Jev (TypeSafe) writes nothing, it only chooses, in about 0.25 s. It is shown the words while they are
still being said, so that its answer is there when they end. Unless it is sure of all of it, the planner is
asked, as without it. What it is sent: the words, and the names of what the front window shows."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..core.types import Action, ActionKind, AXSnapshot, Target, UIElement
from .prompt import element_score, worth_listing

log = logging.getLogger(__name__)

URL = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-1.16.0"
_MOST = 250  # it chooses out of 255 at most
_WAIT_S = 0.5  # then the planner is asked
_REST_S = 3.0  # after a failure, twice as long after each one more...
_LONG_REST_S = 60.0  # ...up to this; at once when the key or the credit is no good
_NAME, _VALUE = 90, 40  # characters of each

# (measured on 145 Russian requests on made-up screens: 79 clicked, none of them wrong)
_SURE, _FITS, _NOT = 0.8, 0.6, 0.35
_HALF = 0.5
_PLAINLY = 0.95  # said so far, it is plainly nothing for one click ("открой чат про" is not yet: 0.87)...
_ENOUGH = 3  # ...once there are so many words of it
_SAME_SPEECH_S = 10.0


def _ask(question: str, yes: str, no: str) -> dict[str, Any]:
    return {"type": "noul", "instructions": question, "criteria": {"true": yes, "false": no}}


_QUESTIONS = {
    "writes": _ask("To do what `user_said` asks, must some words, a number or a search be typed?",
                   "yes: write, answer, tell somebody something, search for something, set a value, create an event with details",
                   "no: pressing, opening, choosing or switching something that is already in `elements` is enough"),
    "asks": _ask("Does `user_said` ask to be told something in words?",
                 "yes: a question to answer, such as what is in it, when, what he said",
                 "no: it asks to open, press, choose, show, turn on or off something, even when it is said as a question"),
    "fits": _ask("Is there one element in `elements` whose click does what `user_said` asks?",
                 "yes: such an element is there",
                 "no: the person, thing or button they name is not in `elements`, or the words are talk with another person"),
    "more": _ask("After one single click on an element of `elements`, is something that `user_said` asks for still left to do?",
                 "yes: it asks for two things, for something to be done to several things, or for something that takes a menu, "
                 "a dialog or a choice after the click",
                 "no: that one click is all of it, or it asks for one thing to be opened, chosen, pressed or switched"),
    "ready": _ask("Is it already as `user_said` asks, so that a click would undo it?",
                  "yes: they ask to turn on what is on, to turn off what is off, or to pause what is not playing",
                  "no: it is not so yet, or it cannot be told"),
    "twice": _ask("Do they ask to open a file, a folder, a disk or a song of a list in a program where one click only selects it "
                  "and a double click opens it?",
                  "yes: a file manager, the desktop, a list of songs or of documents to open",
                  "no: a web page, a chat, a letter, a setting, a tab, a menu, a button, or they do not ask to open it"),
}
_TARGET = ("`user_said` is Russian speech to a voice assistant that operates this Mac window. Which one element should be "
           "clicked to do it? Names may be in English or shortened.")


@dataclass
class Answer:
    element: str = ""  # its id, "" when it is nothing for one click
    name: str = ""
    twice: bool = False
    plainly_not: bool = False  # and more words will not change that


def _key(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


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


def request(text: str, snap: AXSnapshot, els: list[UIElement]) -> dict[str, Any]:
    lines = [_line(e) for e in els]
    target = {"type": "choice", "instructions": _TARGET, "criteria": {f"e{i}": ln for i, ln in enumerate(lines)}}
    return {"model": MODEL, "questions": {"target": target, **_QUESTIONS},
            "state": {"front_app": snap.app, "window": snap.window[:_NAME], "user_said": text, "elements": lines}}


def read(answers: dict[str, Any], els: list[UIElement]) -> Answer:
    yes = {k: float(answers[k]["noul"]) for k in _QUESTIONS}
    if max(yes["writes"], yes["asks"], yes["more"]) >= _PLAINLY:
        return Answer(plainly_not=True)
    sure = max(answers["target"]["probabilities"].values())
    if sure < _SURE or yes["fits"] < _FITS or max(yes["writes"], yes["asks"]) > _NOT or max(yes["more"], yes["ready"]) > _HALF:
        return Answer()
    el = els[int(answers["target"]["choice"][1:])]
    return Answer(el.id, el.name, yes["twice"] >= _HALF)


class Quick:
    def __init__(self, key: str, client: Any = None) -> None:
        if client is None:
            import httpx

            # (kept open: a new connection costs as much as the answer)
            client = httpx.AsyncClient(timeout=3.0, limits=httpx.Limits(keepalive_expiry=300.0))
        self._client, self._auth = client, {"Authorization": f"Bearer {key}"}
        self.on_usage: Callable[[str, dict[str, int]], object] | None = None
        self._asked = ("", "", "")  # the words and the window of the last question
        self._answer: asyncio.Task[Answer | None] | None = None
        self._next: tuple[str, AXSnapshot] | None = None  # words that came in meanwhile
        self._last: tuple[str, Answer, float] | None = None
        self._off_until, self._failures = 0.0, 0

    @property
    def on(self) -> bool:
        return time.monotonic() >= self._off_until

    async def _post(self, text: str, snap: AXSnapshot) -> Answer | None:
        els = choices(snap)
        if not els:
            return None
        t0 = time.monotonic()
        try:
            r = await self._client.post(URL, json=request(text, snap, els), headers=self._auth)
            r.raise_for_status()
            reply = r.json()
            if self.on_usage is not None:
                self.on_usage(MODEL, {"input": reply.get("usage", {}).get("input_tokens", 0)})
            answer = read(reply["answers"], els)
        except Exception as e:  # noqa: BLE001 - the planner is asked instead
            code = getattr(getattr(e, "response", None), "status_code", 0)
            rest = _LONG_REST_S if code in (401, 402, 403) else min(_REST_S * 2**self._failures, _LONG_REST_S)
            self._failures += 1
            log.warning("no quick look for %.0f s: %s after %.1f s", rest, code or type(e).__name__, time.monotonic() - t0)
            self._off_until = time.monotonic() + rest
            return None
        self._failures = 0
        log.info("quick look: %.0f ms, %d things, %s", (time.monotonic() - t0) * 1000, len(els),
                 "a click" if answer.element else "not a click")
        self._last = (_key(text), answer, time.monotonic())
        return answer

    def _begin(self, text: str, snap: AXSnapshot) -> None:
        self._asked, self._next = (_key(text), snap.app, snap.window), None
        self._answer = asyncio.create_task(self._post(text, snap))
        self._answer.add_done_callback(self._go_on)

    def _go_on(self, done: asyncio.Task[Answer | None]) -> None:
        if done is self._answer and self._next is not None:
            self._begin(*self._next)

    def hear(self, text: str, snap: AXSnapshot) -> None:
        """The words so far. One question at a time: of what comes in meanwhile only the newest is asked."""
        if not self.on or self._asked == (_key(text), snap.app, snap.window):
            return
        if self._answer is not None and not self._answer.done():
            self._next = (text, snap)
        else:
            self._begin(text, snap)

    def plainly_not(self, text: str) -> bool:
        """What was heard of these words before is enough to know that the planner is needed."""
        if self._last is None:
            return False
        said, answer, at = self._last
        return answer.plainly_not and time.monotonic() - at < _SAME_SPEECH_S and (
            _key(text) == said or len(said.split()) >= _ENOUGH and _key(text).startswith(said))

    async def look(self, text: str, snap: AXSnapshot) -> Answer | None:
        """The answer for these words in this window; None when there is none in time."""
        if self.plainly_not(text):
            return None
        self.hear(text, snap)
        wanted = (_key(text), snap.app, snap.window)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_WAIT_S):
                while self._answer is not None and (self._asked == wanted or self._next is not None):
                    asked, answer = self._asked, await asyncio.shield(self._answer)
                    if asked == wanted:
                        return answer
                    await asyncio.sleep(0)  # (the next question begins)
        return None

    async def click(self, text: str, snap: AXSnapshot) -> Action | None:
        answer = await self.look(text, snap)
        if answer is None or not answer.element:
            return None
        el = snap.elements.get(answer.element)
        if el is None or el.name != answer.name or not el.enabled:
            return None  # the screen has changed since
        return Action(ActionKind.DOUBLE_CLICK if answer.twice else ActionKind.CLICK, target=Target(element=el.id))

    async def close(self) -> None:
        if self._answer is not None:
            self._answer.cancel()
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
