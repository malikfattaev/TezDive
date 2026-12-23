"""The check: the same general tasks, done by the real planner on this Mac, with how many came out
right, how long each took and what it cost. It is how a change to the prompt or the loop is judged,
instead of waiting for the user to run into what it broke.

Everything it works on is its own: pages written for it, and a folder made for it. It runs behind the
unattended-run guard, so nothing can be sent or bought whatever the planner does.

    TaskCheck(name, say, ...)   one task: what the user would say, and how to tell it was done
    await run(agent)            do them all; the result is kept in the data folder and returned
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..core.types import SOUND, Action, ActionKind, ActionResult, AXSnapshot, now_ms
from ..safety.guard import GuardedPlatform
from .pages import MARK, PAGES, heading, page

log = logging.getLogger(__name__)

RESULTS = Path.home() / "Library/Application Support/TezDive/bench"
TASK_TIMEOUT_S = 90.0
_LOADS_S = 10.0  # a page or a window of the check comes up within this


class OwnWindowsOnly(GuardedPlatform):
    """Nothing is clicked, typed or closed outside the check's own windows: a page that had not come up
    yet once sent the planner looking for it in the user's other programs (24 Dec)."""

    def __init__(self, inner: Any, *titles: str) -> None:
        super().__init__(inner)
        self._titles = titles

    async def perform(self, action: Action, snapshot: AXSnapshot | None = None) -> ActionResult:
        if action.kind != ActionKind.OPEN and action.kind not in SOUND:
            front = (await self._inner.read_tree(1)).window
            others = action.kind in (ActionKind.QUIT, ActionKind.WINDOW)
            if others or not any(title in front for title in self._titles):
                t = now_ms()
                return ActionResult(False, action.id, "BLOCKED: the check works in its own windows only", None, t, t)
        return await super().perform(action, snapshot)


@dataclass
class Place:
    """Where one run works: its folder, and the platform it acts through."""

    folder: Path
    platform: Any
    volume: tuple[int, bool] = (0, False)  # the Mac's sound as it was
    started: list[str] = field(default_factory=list)  # programs the check started itself

    async def open(self, target: str) -> None:
        await self.platform.perform(Action(ActionKind.OPEN, text=target), None)

    async def titles(self) -> list[str]:
        snap = await self.platform.read_tree(1)
        return [snap.window, *(w.title for w in snap.windows)]

    async def shows(self, text: str, within_s: float | None = None) -> bool:
        """A window with this in its title is on the screen."""
        end = now_ms() + (_LOADS_S if within_s is None else within_s) * 1000
        while not any(text in title for title in await self.titles()):
            if now_ms() > end:
                return False
            await asyncio.sleep(0.2)
        return True

    async def drawn(self, text: str) -> bool:
        """The page itself is there, not only its title."""
        end = now_ms() + _LOADS_S * 1000
        while not any(el.name == text for el in (await self.platform.read_tree()).elements.values()):
            if now_ms() > end:
                return False
            await asyncio.sleep(0.1)
        return True

    async def close_front(self, text: str) -> None:
        """Close the window or tab in front, only if it is the check's own, and wait until it is gone:
        the next page opened meanwhile would be the one that is closed."""
        snap = await self.platform.read_tree(1)
        if text not in snap.window:
            return
        await self.platform.perform(Action(ActionKind.KEY, text="cmd+w"), snap)
        end = now_ms() + _LOADS_S * 1000
        while text in (await self.platform.read_tree(1)).window and now_ms() < end:
            await asyncio.sleep(0.1)


@dataclass
class TaskCheck:
    name: str
    say: str  # the request, as the user would say it
    page: bool = False  # it is done on the page of this name (see pages.py)
    answer: str = ""  # digits its answer must hold, for a question
    before: Callable[[Place], Any] | None = None  # async: put the screen as the task needs it
    done: Callable[[Place], bool] | None = None  # did it come out right
    after: Callable[[Place], Any] | None = None  # async: put back what it changed


@dataclass
class Result:
    task: str
    ok: bool
    state: str  # how the agent ended it: done, failed, stopped, needs_input, running (out of time)
    seconds: float
    steps: int
    dollars: float
    said: str = ""  # its answer, for a question


@dataclass
class Report:
    started: str
    results: list[Result] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(r.ok for r in self.results)

    def summary(self) -> str:
        n = max(1, len(self.results))
        seconds = sum(r.seconds for r in self.results) / n
        cents = sum(r.dollars for r in self.results) / n * 100
        return f"Check: {self.passed} of {len(self.results)}, {seconds:.0f} s and {cents:.1f} cents a task"


# ------------------------------------------------------------ tasks outside the browser
async def _folder_before(place: Place) -> None:
    await place.open(str(place.folder))
    await place.shows(place.folder.name)


async def _folder_after(place: Place) -> None:
    await place.close_front(place.folder.name)


async def _note_before(place: Place) -> None:
    (place.folder / "note.txt").write_text("", "utf-8")
    if "TextEdit" not in (await place.platform.read_tree(1)).running:
        place.started.append("TextEdit")
    await asyncio.to_thread(subprocess.run, ["open", "-a", "TextEdit", str(place.folder / "note.txt")], check=False)
    await place.shows("note.txt")


async def _note_after(place: Place) -> None:
    await place.close_front("note.txt")
    if "TextEdit" in place.started:
        await place.platform.perform(Action(ActionKind.QUIT, text="TextEdit"), None)


def _volume() -> tuple[int, bool]:
    told = subprocess.run(["osascript", "-e", "get volume settings"], capture_output=True, text=True, check=False).stdout
    level = re.search(r"output volume:(\d+)", told)
    return int(level.group(1)) if level else 0, "output muted:true" in told


def _set_volume(level: int, muted: bool) -> None:
    subprocess.run(["osascript", "-e", f"set volume output volume {level} output muted {str(muted).lower()}"], check=False)


async def _quiet_before(place: Place) -> None:
    place.volume = await asyncio.to_thread(_volume)
    await asyncio.to_thread(_set_volume, 50, False)


async def _quiet_after(place: Place) -> None:
    await asyncio.to_thread(_set_volume, *place.volume)


TASKS = [
    TaskCheck("pr", "Открой пул-реквест про тёмную тему", page=True),
    TaskCheck("scroll", "Найди задачу про оплату картой и открой её", page=True),
    TaskCheck("form", "Заполни профиль: имя Иван, город Ташкент, тариф Про, и сохрани", page=True),
    TaskCheck("settings", "Включи тёмную тему в настройках на этой странице", page=True),
    TaskCheck("confirm", "Удали черновик «Старый отчёт»", page=True),
    TaskCheck("price", "Сколько стоит тариф Про на этой странице?", page=True, answer="1490"),
    TaskCheck("check", "Поставь галочку «Получать новости» и выбери язык Русский", page=True),
    TaskCheck("folder", "Создай здесь папку Отчёты", before=_folder_before, after=_folder_after,
              done=lambda place: (place.folder / "Отчёты").is_dir()),
    TaskCheck("note", "Напечатай здесь «Купить молоко» и сохрани", before=_note_before, after=_note_after,
              done=lambda place: "Купить молоко" in (place.folder / "note.txt").read_text("utf-8")),
    TaskCheck("quiet", "Сделай звук потише", before=_quiet_before, after=_quiet_after,
              done=lambda place: _volume()[0] < 50),
]


# ------------------------------------------------------------ the run
def _spent(path: str | None) -> float:
    try:
        return sum(json.loads(Path(path).read_text()).values()) if path else 0.0
    except (OSError, ValueError, AttributeError):
        return 0.0


async def _one(agent: Any, task: TaskCheck, place: Place, spend: str | None) -> Result:
    mark = f"{MARK}:{task.name}:"
    if task.page:
        (place.folder / f"{task.name}.html").write_text(page(task.name), "utf-8")
        await place.open(str(place.folder / f"{task.name}.html"))
        if not (await place.shows(mark) and await place.drawn(heading(task.name))):  # the check's own trouble: nothing is asked of the planner
            return Result(task.name, False, "not_started", 0.0, 0, 0.0)
    elif task.before is not None:
        await task.before(place)
    agent.new_session()  # each task on its own, as the first thing they ask for
    spent, began = _spent(spend), now_ms()
    out = await agent.wait(await agent.start_task(task.say), TASK_TIMEOUT_S)
    seconds = (now_ms() - began) / 1000
    if out.state in ("running", "needs_input"):
        await agent.stop()
    await asyncio.sleep(0.3)  # (what the last answer cost is written off the event loop)
    try:
        if task.answer:
            ok = task.answer in re.sub(r"\D", "", out.message)
        elif task.page:
            ok = await place.shows(mark + "ok", 1.0)
        else:
            ok = bool(task.done and await asyncio.to_thread(task.done, place))
    except OSError:
        ok = False
    try:
        if task.page:
            await place.close_front(mark)
        elif task.after is not None:
            await task.after(place)
    except Exception as e:  # noqa: BLE001 - tidying up must not lose the result
        log.warning("check %s: not tidied up (%s)", task.name, e)
    return Result(task.name, ok and out.state == "done", out.state, round(seconds, 1), out.steps,
                  round(_spent(spend) - spent, 5), out.message if task.answer else "")


async def run(agent: Any, *, spend: str | None = None, tasks: list[TaskCheck] | None = None,
              results: Path | None = RESULTS) -> Report:
    """Do every task with `agent` and return how it went. `spend`: the file that counts what the model costs."""
    report = Report(time.strftime("%Y-%m-%d %H:%M:%S"))
    folder = Path(tempfile.mkdtemp(prefix="tezdive-check-"))
    real, agent.platform = agent.platform, OwnWindowsOnly(agent.platform, f"{MARK}:", folder.name, "note.txt")
    place = Place(folder, GuardedPlatform(real))
    try:
        for task in tasks or TASKS:
            if task.page and task.name not in PAGES:
                continue
            result = await _one(agent, task, place, spend)
            log.info("check %s: %s (%s, %.1f s, %d steps, $%.4f)", result.task, "ok" if result.ok else "NOT DONE",
                     result.state, result.seconds, result.steps, result.dollars)
            report.results.append(result)
    finally:
        agent.platform = real
        agent.new_session()
        shutil.rmtree(folder, ignore_errors=True)
    if results is not None:
        results.mkdir(parents=True, exist_ok=True)
        (results / f"{report.started.replace(':', '').replace(' ', '_')}.json").write_text(
            json.dumps({"started": report.started, "summary": report.summary(),
                        "results": [asdict(r) for r in report.results]}, ensure_ascii=False, indent=1), "utf-8")
    return report
