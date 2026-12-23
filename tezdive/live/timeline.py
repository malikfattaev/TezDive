"""How soon does TezDive act while somebody is still speaking? Prints, for each wording, every
action with the word that was being said when it ran. Silent, and touches nothing: the desktop is
a stand-in, and speech is either timed text or a sound file streamed to a recogniser without being played.

    python -m tezdive.live.timeline --planner anthropic:claude-sonnet-5-5 [--soniox | --apple] [name ...]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re

from ..agent import Agent
from ..core.events import ActionStarted, EventBus, SpeechFinal, SpeechPartial, TaskStatus
from ..core.types import (
    Action,
    ActionKind,
    ActionResult,
    AXSnapshot,
    Rect,
    UIElement,
    WindowInfo,
    now_ms,
)
from ..decide.router import RuleRouter
from ..platforms.fake import FakePlatform
from ..safety.gate import RuleSafetyGate
from .conductor import Conductor
from .mode import LiveMode
from .scripted import ScriptedMic, speak_text, synthesize

# Wordings from real sessions, and some that must not be acted on too early.
WORDINGS = {
    "chrome-youtube": "Open Chrome, start YouTube.",
    "chrome-gmail": "open Chrome and then Gmail",
    "four-tabs": "Open 4 tabs of Chrome, one in left, one in right, one in bottom left, one in bottom right. "
                 "In first tab, open the map. Okay, in second, open Pixabay, in third the train status and in "
                 "fourth the weather.",
    "notes": "So let's do one thing, open my notes, um, and make a new one.",
    "correction": "Open Safari, no, the other one, Chrome, and search for flights to Goa.",
    "side-by-side": "Put Wikipedia on the left, and YouTube on the right, and then search for lo-fi music there.",
    "do-not-send": "Open Gmail, write a mail to Ana, saying I am late, actually don't send it, just keep it.",
    "not-for-us": "Did you open the window, it was so cold last night, I think the cat did it.",
}


class Desk(FakePlatform):
    """A pretend Mac with windows that open, move and change their titles."""

    def __init__(self) -> None:
        super().__init__()
        self.name = "macos"
        self.wins: list[WindowInfo] = []
        self._n = 0
        self._add("Finder", "Documents")

    def _add(self, app: str, title: str, where: str = "") -> None:
        self._n += 1
        self.wins.insert(0, WindowInfo(f"w{self._n}", app, title, Rect(0, 0, 900, 600), where))

    def _front(self, win: WindowInfo) -> None:
        self.wins.remove(win)
        self.wins.insert(0, win)

    def screen_size(self) -> tuple[int, int]:
        return (1512, 982)

    async def read_tree(self, max_elements: int = 400) -> AXSnapshot:
        w = self.wins[0] if self.wins else WindowInfo("w0", "Finder")
        elements = {"e1": UIElement("e1", "window", w.title, bounds=Rect(0, 0, 900, 600)),
                    "e2": UIElement("e2", "textfield", "Search", bounds=Rect(200, 60, 400, 30), parent="e1")}
        for i, name in enumerate(("Back", "Forward", "Reload", "New", "Share", "Menu", "Bookmarks", "Help"), 3):
            elements[f"e{i}"] = UIElement(f"e{i}", "button", name, bounds=Rect(80 * i, 10, 70, 24), parent="e1")
        return AXSnapshot(w.app, w.title, elements, windows=list(self.wins))

    async def capture_frame(self, max_width: int = 1280, min_change: float = 0.002) -> None:
        return None  # there is no picture of it

    async def perform(self, action: Action, snapshot: AXSnapshot | None = None) -> ActionResult:
        t0 = now_ms()
        self.performed.append(action)
        text, browser = action.text, next((w for w in self.wins if w.app in ("Google Chrome", "Safari")), None)
        page = re.sub(r"^https?://(?:www\.)?", "", text).split("?")[0].strip("/") if "://" in text else ""
        if action.kind == ActionKind.OPEN and page:
            if browser is None:
                self._add("Google Chrome", page)
            else:
                self._front(browser)
                browser.title = page
        elif action.kind == ActionKind.OPEN:
            app = {"chrome": "Google Chrome"}.get(text.lower(), text)
            win = next((w for w in self.wins if w.app == app), None)
            self._front(win) if win is not None else self._add(app, "New Tab" if app in ("Google Chrome", "Safari") else app)
        elif action.kind == ActionKind.WINDOW:
            if page and action.shape != "front":
                self._add(browser.app if browser else "Google Chrome", page, action.shape)
            else:
                which = action.target.element if action.target else ""
                win = next((w for w in self.wins if w.id == which or not which and text.lower() in
                            (w.app.lower(), "")), None)
                if win is None:
                    return ActionResult(False, action.id, "no such window", None, t0, now_ms())
                self._front(win)
                if action.shape == "close":
                    self.wins.remove(win)
                elif action.shape != "front":
                    win.where = action.shape
        elif action.kind == ActionKind.KEY and text == "cmd+n" and self.wins:
            self._add(self.wins[0].app, "New Tab" if browser is self.wins[0] else "Untitled")
        elif action.kind == ActionKind.KEY and text == "cmd+t" and self.wins:
            self.wins[0].title = "New Tab"
        return ActionResult(True, action.id, started_ms=t0, finished_ms=now_ms())


async def run(name: str, text: str, planner: object, soniox: bool, apple: bool = False) -> tuple[float, list[tuple[float, str]]]:
    """Print the timeline; returns when the speech ended and what happened when."""
    bus, desk = EventBus(), Desk()
    agent = Agent(desk, planner, router=RuleRouter("macos"), bus=bus,  # type: ignore[arg-type]
                  safety=RuleSafetyGate(bus, mode="approve", approve_timeout_s=3.0))
    agent.conversation = True
    conductor = Conductor(agent, bus, safety=agent.safety)
    mode = LiveMode(agent, conductor, lambda: None)  # type: ignore[arg-type, return-value]
    mode.on = True
    heard, events = bus.subscribe(SpeechPartial, SpeechFinal), bus.subscribe(ActionStarted, TaskStatus, SpeechFinal)
    await agent.start()
    tasks = [asyncio.create_task(t) for t in (mode._listen(heard), conductor.watch())]
    words, rows, said, ends = text.split(), [], [0.0], 0.0
    if soniox or apple:
        from ..hear.apple import AppleSpeech
        from ..hear.soniox import SonioxSpeech
        from .run import app_names

        pcm = await asyncio.to_thread(synthesize, text)  # written to a file, never played
        mic = ScriptedMic()
        tasks.append(asyncio.create_task((AppleSpeech if apple else SonioxSpeech)(mic, bus, terms=app_names()).run()))
        await asyncio.sleep(5.0)  # as in real use: a stream that has just opened answers later
        ends = len(pcm) / 32000 - 0.2
        start = now_ms()
        mic.speak(pcm)
        # no word times in the file: share its length out by the length of the words
        size = sum(len(w) + 2 for w in words)
        for w in words:
            said.append(said[-1] + ends * (len(w) + 2) / size)
        await asyncio.sleep(ends + 1.5)
    else:
        start = now_ms()
        await speak_text(bus, text, on_word=lambda _i, _w: said.append((now_ms() - start) / 1000))
        ends = said[-1]
    idle = 0
    while idle < 8 and now_ms() - start < (ends + 25) * 1000:
        await asyncio.sleep(0.1)
        idle = 0 if agent.running_instruction() or conductor.queue else idle + 1
    while not events.empty():
        ev = events.get_nowait()
        at = (ev.at_ms - start) / 1000
        if isinstance(ev, ActionStarted) and ev.action.kind not in (ActionKind.WAIT, ActionKind.DONE, ActionKind.IGNORE):
            rows.append((at, ev.action.raw))
        elif isinstance(ev, SpeechFinal):
            rows.append((at, f"-- heard to the end: {ev.text}"))
        elif isinstance(ev, TaskStatus) and ev.state != "running" and ev.message:
            rows.append((at, f"-- {ev.state}: {ev.message}"))
    print(f"\n{name}: {text}\n  speech ends at {ends:.1f} s; {len(getattr(planner, 'calls', []))} planner calls")
    for at, line in dict.fromkeys(rows):
        n = sum(1 for t in said[1:] if t <= at)
        when = f"word {n}/{len(words)} {words[n - 1] if n else ''!r}" if at < ends else "after the end"
        print(f"  {at:5.1f} s  {when:26s} {line}")
    await agent.close()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return ends, rows


class Counted:
    """A planner that keeps count of its calls."""

    def __init__(self, inner: object) -> None:
        self.inner, self.calls = inner, []  # type: ignore[var-annotated]

    async def warm(self) -> None:
        await self.inner.warm()  # type: ignore[attr-defined]

    async def stream(self, messages, max_tokens=800):  # type: ignore[no-untyped-def]
        self.calls.append(messages[-1].text)
        async for chunk in self.inner.stream(messages, max_tokens=max_tokens):  # type: ignore[attr-defined]
            yield chunk


async def main() -> None:
    from ..decide.planners import make_planner

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--planner", default=os.environ.get("TEZDIVE_PLANNER", "anthropic:claude-sonnet-5-5"))
    p.add_argument("--soniox", action="store_true", help="speech made into a file and sent to Soniox")
    p.add_argument("--apple", action="store_true", help="the same file through Apple's recogniser on this Mac")
    p.add_argument("names", nargs="*", default=[], help=", ".join(WORDINGS))
    args = p.parse_args()
    inner = make_planner(args.planner)
    for name in args.names or WORDINGS:
        await run(name, WORDINGS[name], Counted(inner), args.soniox, args.apple)


if __name__ == "__main__":
    asyncio.run(main())
