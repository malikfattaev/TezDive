"""Everyday macOS tasks with automatic pass/fail checks.

Each task has a setup (put the Mac in a known state), an instruction (what the agent is told)
and a check (did it really happen). Checks read the accessibility tree or the file system, never
the agent's own "done" message, so an agent that claims success without doing the work fails.

Side effects, on purpose small: files live only in ~/tezdive-eval, TextEdit documents are closed
WITHOUT saving before TextEdit tasks (save your own TextEdit work first), Calculator and System
Settings are quit, and Safari is left open on the last page.
"""

from __future__ import annotations

import asyncio
import random
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from ..core.platform import Platform
from ..core.protocol import parse_line
from ..core.types import AXSnapshot

WORKDIR = Path.home() / "tezdive-eval"

Check = Callable[[Platform], Awaitable[tuple[bool, str]]]


@dataclass
class EvalTask:
    id: str
    instruction: str
    setup: Callable[[], Awaitable[str | None]]  # may return the instruction for this run
    check: Check
    apps: tuple[str, ...] = ()


# ---------------------------------------------------------------- helpers


async def _sh(*cmd: str, timeout: float = 15.0) -> str:
    def run() -> str:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return r.stdout.strip()

    return await asyncio.to_thread(run)


async def _osascript(script: str) -> str:
    return await _sh("osascript", "-e", script)


async def _quit(app: str) -> None:
    await _sh("pkill", "-x", app)
    await asyncio.sleep(0.4)


async def _fresh_workdir() -> None:
    WORKDIR.mkdir(exist_ok=True)
    for child in WORKDIR.iterdir():
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


async def _close_textedit_docs() -> None:
    if await _sh("pgrep", "-x", "TextEdit"):
        await _osascript('tell application "TextEdit" to close every document saving no')


async def _tree_of(platform: Platform, app: str) -> AXSnapshot:
    """Bring `app` to the front and read its window (the check must not depend on which app the
    agent left in front)."""
    await platform.perform(parse_line(f'open "{app}"'))
    await asyncio.sleep(0.5)
    return await platform.read_tree(400)


def _texts(snap: AXSnapshot) -> str:
    """Every name and value in the snapshot, lower-cased, one per line."""
    parts: list[str] = [snap.window or ""]
    for el in snap.elements.values():
        parts.append(el.name or "")
        parts.append(str(el.value or ""))
    return "\n".join(p for p in parts if p).lower()


def _document_text(snap: AXSnapshot) -> str:
    """The value of the biggest text field: the document body in TextEdit."""
    fields = [e for e in snap.elements.values() if e.role == "textfield"]
    if not fields:
        return ""
    body = max(fields, key=lambda e: e.bounds.w * e.bounds.h)
    return str(body.value or "")


# ---------------------------------------------------------------- tasks


async def _setup_textedit_empty() -> None:
    await _close_textedit_docs()


async def _check_textedit_hello(platform: Platform) -> tuple[bool, str]:
    text = _document_text(await _tree_of(platform, "TextEdit"))
    return "hello from tezdive" in text.lower(), f"document: {text[:80]!r}"


async def _setup_textedit_fox() -> None:
    await _close_textedit_docs()
    await _fresh_workdir()
    (WORKDIR / "fox.txt").write_text("The quick brown fox jumps over the lazy dog.")
    await _sh("open", "-a", "TextEdit", str(WORKDIR / "fox.txt"))
    await asyncio.sleep(1.0)


async def _check_textedit_fox(platform: Platform) -> tuple[bool, str]:
    text = _document_text(await _tree_of(platform, "TextEdit"))
    ok = "slow brown fox" in text.lower() and "quick" not in text.lower() and "lazy dog" in text.lower()
    return ok, f"document: {text[:80]!r}"


async def _check_textedit_list(platform: Platform) -> tuple[bool, str]:
    text = _document_text(await _tree_of(platform, "TextEdit"))
    lines = [ln.strip().lower().lstrip("-•* ").strip() for ln in text.splitlines() if ln.strip()]
    return lines == ["milk", "eggs", "bread"], f"lines: {lines[:6]}"


async def _setup_finder_folder() -> None:
    await _fresh_workdir()
    await _sh("open", str(WORKDIR))
    await asyncio.sleep(1.0)


async def _check_finder_folder(_platform: Platform) -> tuple[bool, str]:
    return (WORKDIR / "inbox").is_dir(), f"contents: {sorted(p.name for p in WORKDIR.iterdir())}"


async def _setup_finder_rename() -> None:
    await _fresh_workdir()
    (WORKDIR / "draft.txt").write_text("draft")
    await _sh("open", str(WORKDIR))
    await asyncio.sleep(1.0)


async def _check_finder_rename(_platform: Platform) -> tuple[bool, str]:
    names = sorted(p.name for p in WORKDIR.iterdir())
    return "final.txt" in names and "draft.txt" not in names, f"contents: {names}"


async def _setup_safari() -> None:
    """Open a blank page in a new tab, so the task never navigates a tab the user was using."""
    WORKDIR.mkdir(exist_ok=True)
    blank = WORKDIR / "blank.html"
    blank.write_text("<title>TezDive eval start page</title>")
    await _sh("open", "-a", "Safari", str(blank))
    await asyncio.sleep(1.5)


async def _check_safari_example(platform: Platform) -> tuple[bool, str]:
    snap = await _tree_of(platform, "Safari")
    return "example domain" in _texts(snap), f"window: {snap.window!r}"


async def _check_safari_wikipedia(platform: Platform) -> tuple[bool, str]:
    snap = await _tree_of(platform, "Safari")
    return "alan turing" in (snap.window or "").lower(), f"window: {snap.window!r}"


_calc_answer = ""


async def _setup_calculator() -> str:
    """New numbers every run: Calculator restores its last display, so a fixed sum could pass
    on a stale result. Returns the instruction."""
    global _calc_answer
    a, b = random.randint(12, 49), random.randint(12, 49)
    _calc_answer = str(a * b)
    await _quit("Calculator")
    return f"Open Calculator and work out {a} times {b}"


async def _check_calculator(platform: Platform) -> tuple[bool, str]:
    snap = await _tree_of(platform, "Calculator")
    shown = [
        "".join(ch for ch in str(e.value or e.name or "") if ch.isdigit() or ch == ".")
        for e in snap.elements.values()
        if e.role == "text"
    ]
    return _calc_answer in shown, f"want {_calc_answer}, display texts: {shown[:6]}"


async def _setup_settings() -> None:
    await _quit("System Settings")


async def _check_settings_displays(platform: Platform) -> tuple[bool, str]:
    snap = await _tree_of(platform, "System Settings")
    return "displays" in (snap.window or "").lower(), f"window: {snap.window!r}"


TASKS: list[EvalTask] = [
    EvalTask(
        "textedit-type",
        "Open TextEdit, make a new document and type: hello from tezdive",
        _setup_textedit_empty, _check_textedit_hello, ("TextEdit",),
    ),
    EvalTask(
        "textedit-edit-word",
        "In the TextEdit document that is open, change the word quick to slow. Change nothing else.",
        _setup_textedit_fox, _check_textedit_fox, ("TextEdit",),
    ),
    EvalTask(
        "textedit-list",
        "Open TextEdit, make a new document and type a shopping list with one item per line: "
        "milk, eggs, bread",
        _setup_textedit_empty, _check_textedit_list, ("TextEdit",),
    ),
    EvalTask(
        "finder-new-folder",
        "In the Finder window showing the tezdive-eval folder, create a new folder named inbox",
        _setup_finder_folder, _check_finder_folder, ("Finder",),
    ),
    EvalTask(
        "finder-rename",
        "In the Finder window showing the tezdive-eval folder, rename the file draft.txt to final.txt",
        _setup_finder_rename, _check_finder_rename, ("Finder",),
    ),
    EvalTask(
        "safari-open-url",
        "Open Safari and go to example.com",
        _setup_safari, _check_safari_example, ("Safari",),
    ),
    EvalTask(
        "safari-wikipedia",
        "In Safari, go to en.wikipedia.org and open the article about Alan Turing",
        _setup_safari, _check_safari_wikipedia, ("Safari",),
    ),
    EvalTask(
        "calculator-multiply",
        "Open Calculator and work out A times B (new numbers each run)",
        _setup_calculator, _check_calculator, ("Calculator",),
    ),
    EvalTask(
        "settings-displays",
        "Open System Settings and show the Displays settings",
        _setup_settings, _check_settings_displays, ("System Settings",),
    ),
]


def select(only: str | None = None) -> list[EvalTask]:
    """All tasks, or those whose id contains one of the comma-separated `only` words."""
    if not only:
        return list(TASKS)
    words = [w.strip() for w in only.split(",") if w.strip()]
    return [t for t in TASKS if any(w in t.id for w in words)]
