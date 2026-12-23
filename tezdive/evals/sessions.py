"""Complex, multi-app sessions: several requests in one conversation, each checked.

    python -m tezdive.evals.sessions --planner anthropic:claude-sonnet-5-5 --out sessions.jsonl

Unlike `tezdive eval` (one short task each), a session is a string of requests the way a person
talks to an agent: a multi-step task across apps, then "which is biggest?", "change it to…",
"why did you do that?". Requests are fed as text to the same conductor live mode uses, so the
conversation, router and planner paths are the real ones; only the microphone is skipped.

It drives the real mouse and keyboard for several minutes: hands off while it runs. Side
effects: files only in ~/tezdive-eval, TextEdit documents closed without saving, Calculator quit,
new Safari tabs. Nothing is sent, bought or deleted outside that folder (the safety gate is in
approve mode and nobody approves).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import statistics
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from ..core.events import ActionStarted, AgentSaid, TaskStatus
from ..core.types import ActionKind
from .mac_tasks import (
    WORKDIR,
    _close_textedit_docs,
    _document_text,
    _fresh_workdir,
    _osascript,
    _quit,
    _setup_safari,
    _sh,
    _texts,
    _tree_of,
)

Check = Callable[[Any, "TurnResult"], Awaitable[tuple[bool, str]]]


@dataclass
class Turn:
    say: str
    check: Check
    note: str = ""  # what kind of request this is


@dataclass
class Session:
    id: str
    setup: Callable[[], Awaitable[None]]
    turns: list[Turn]


@dataclass
class TurnResult:
    session: str
    turn: int
    said: str
    passed: bool = False
    detail: str = ""
    state: str = ""
    first_action_s: float | None = None
    seconds: float = 0.0
    actions: int = 0
    planner_turns: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    reply: str = ""
    steps: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- checks


def _answer_has(*words: str) -> Check:
    async def check(_platform: Any, r: TurnResult) -> tuple[bool, str]:
        text = r.reply.lower()
        return all(w.lower() in text for w in words), f"reply: {r.reply[:140]!r}"

    return check


async def _names_a_city(_platform: Any, r: TurnResult) -> tuple[bool, str]:
    low = r.reply.lower()
    return any(c in low for c in ("tokyo", "delhi", "são paulo", "sao paulo")), f"reply: {r.reply[:160]!r}"


async def _answered(_platform: Any, r: TurnResult) -> tuple[bool, str]:
    return len(r.reply.split()) >= 4 and r.state == "done", f"reply: {r.reply[:160]!r}"


def _doc_has(*words: str, absent: tuple[str, ...] = ()) -> Check:
    async def check(platform: Any, _r: TurnResult) -> tuple[bool, str]:
        text = _document_text(await _tree_of(platform, "TextEdit"))
        low = text.lower()
        ok = all(w.lower() in low for w in words) and not any(w.lower() in low for w in absent)
        return ok, f"document: {' / '.join(text.split(chr(10)))[:150]!r}"

    return check


def _doc_first_line(expected: str) -> Check:
    async def check(platform: Any, _r: TurnResult) -> tuple[bool, str]:
        lines = [ln.strip() for ln in _document_text(await _tree_of(platform, "TextEdit")).splitlines() if ln.strip()]
        return bool(lines) and expected.lower() in lines[0].lower(), f"first lines: {lines[:3]}"

    return check


async def _doc_populations(platform: Any, _r: TurnResult) -> tuple[bool, str]:
    import re

    text = _document_text(await _tree_of(platform, "TextEdit"))
    low = text.lower()
    cities = all(c in low for c in ("tokyo", "delhi")) and ("são paulo" in low or "sao paulo" in low)
    numbers = re.findall(r"\d[\d,.\s]{5,}\d|\d+(?:\.\d+)?\s*million", low)
    return cities and len(numbers) >= 3, f"document: {' / '.join(text.split(chr(10)))[:170]!r}"


def _paths(present: tuple[str, ...], absent: tuple[str, ...] = ()) -> Check:
    async def check(_platform: Any, _r: TurnResult) -> tuple[bool, str]:
        ok = all((WORKDIR / p).is_dir() for p in present) and not any((WORKDIR / p).exists() for p in absent)
        tree = sorted(str(p.relative_to(WORKDIR)) for p in WORKDIR.rglob("*") if p.name != ".DS_Store")
        return ok, f"folder: {tree}"

    return check


def _front_window_bounds(owner: str) -> tuple[float, float, float, float] | None:
    import Quartz

    windows = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID)
    for w in windows or []:
        b = w.get("kCGWindowBounds") or {}
        if w.get("kCGWindowOwnerName") == owner and w.get("kCGWindowLayer") == 0 and b.get("Width", 0) > 200:
            return float(b["X"]), float(b["Y"]), float(b["Width"]), float(b["Height"])
    return None


async def _side_by_side(platform: Any, _r: TurnResult) -> tuple[bool, str]:
    sw = platform.screen_size()[0]
    left, right = _front_window_bounds("Safari"), _front_window_bounds("TextEdit")
    if left is None or right is None:
        return False, f"Safari {left}, TextEdit {right}"
    tol = sw * 0.12
    ok = (left[0] < tol and abs(left[2] - sw / 2) < tol
          and abs(right[0] - sw / 2) < tol and abs(right[2] - sw / 2) < tol)
    return ok, f"screen {sw} wide; Safari x={left[0]:.0f} w={left[2]:.0f}; TextEdit x={right[0]:.0f} w={right[2]:.0f}"


async def _safari_shows_turing(platform: Any, r: TurnResult) -> tuple[bool, str]:
    snap = await _tree_of(platform, "Safari")
    return "alan turing" in (snap.window or "").lower() and "1912" in r.reply, \
        f"window: {snap.window!r}; reply: {r.reply[:100]!r}"


async def _calc_then_doc(platform: Any, _r: TurnResult) -> tuple[bool, str]:
    return await _doc_has("tip", "441")(platform, _r)


async def _numbers_table(platform: Any, r: TurnResult) -> tuple[bool, str]:
    """Numbers draws its cells itself, so their contents are not in the accessibility tree.
    The run's own steps are checked instead, and a screenshot is saved for a person to look at."""
    snap = await _tree_of(platform, "Numbers")
    typed = " ".join(r.steps).lower()
    ok = all(w in typed for w in ("apples", "bananas", "cherries", "sum")) and snap.app == "Numbers"
    shot = str(WORKDIR.parent / "tezdive-eval-numbers.png")
    await _sh("screencapture", "-x", "-t", "png", shot)
    return ok, f"window: {snap.window!r}; typed the three rows and a SUM: {ok}; screenshot for checking: {shot}"


# ---------------------------------------------------------------- setups


async def _setup_docs() -> None:
    await _close_textedit_docs()
    await _quit("Calculator")
    await _setup_safari()


async def _setup_files() -> None:
    await _fresh_workdir()
    await _sh("open", str(WORKDIR))
    await asyncio.sleep(1.0)


async def _setup_two_apps() -> None:
    await _close_textedit_docs()
    await _sh("osascript", "-e", 'tell application "TextEdit" to make new document')
    await _setup_safari()


async def _setup_numbers() -> None:
    await _quit("Numbers")


SESSIONS: list[Session] = [
    Session("research-to-doc", _setup_docs, [
        Turn("Look up the populations of Tokyo, Delhi and São Paulo on Wikipedia, then write them as a "
             "three-line list in a new TextEdit document, one city per line with its population.",
             _doc_populations, "multi-app research"),
        Turn("Which of the three is the biggest, going by the numbers you wrote?", _names_a_city,
             "question about its own work"),
        Turn("Add a title line at the very top that says City populations.",
             _doc_first_line("city populations"), "edit what it made"),
    ]),
    Session("calculate-and-write", _setup_docs, [
        Turn("Use Calculator to work out 18 percent of 2450, then write Tip: and the result in a new "
             "TextEdit document.", _calc_then_doc, "two apps, carry a value across"),
        Turn("Actually make it 20 percent and update the document.", _doc_has("490", absent=("441",)),
             "correction"),
        Turn("Why did you use Calculator for that?", _answered, "question about its own actions"),
    ]),
    Session("files", _setup_files, [
        Turn("In the Finder window showing the tezdive-eval folder, create a folder called reports, and "
             "inside it another folder called 2026.", _paths(("reports", "reports/2026")), "nested file work"),
        Turn("Rename reports to archive.", _paths(("archive", "archive/2026"), ("reports",)),
             "follow-up that says 'reports' only"),
    ]),
    Session("web-question", _setup_docs, [
        Turn("In Safari, open the Wikipedia article about Alan Turing and tell me the year he was born.",
             _safari_shows_turing, "navigate and read"),
        Turn("And where was he born?", _answer_has("london"), "follow-up with 'he'"),
    ]),
    Session("arrange-windows", _setup_two_apps, [
        Turn("Put Safari on the left half of the screen and TextEdit on the right half, side by side.",
             _side_by_side, "window management"),
    ]),
    Session("spreadsheet", _setup_numbers, [
        Turn("Open Numbers and make a new blank spreadsheet. In the table put apples 3, bananas 5 and "
             "cherries 7, one per row with the name in the first column and the number in the second, "
             "then add a total of the numbers underneath.", _numbers_table, "a new app, data entry, a formula"),
    ]),
]


# ---------------------------------------------------------------- the hard set

_ESSAY = (
    "The colour of the sky changes through the day. At dawn the colour is pale, and by noon the "
    "colour deepens. Painters study colour for years. A colour wheel helps, and so does a colour "
    "chart. In the evening the colour turns to gold."
)  # "colour" appears 7 times


async def _setup_sort_files() -> None:
    await _fresh_workdir()
    for name in ("beach.png", "portrait.jpg", "notes.txt", "report.pdf", "budget.csv", "sales.xlsx"):
        (WORKDIR / name).write_bytes(b"tezdive eval file\n")
    await _sh("open", str(WORKDIR))
    await asyncio.sleep(1.0)


async def _check_sorted_files(_platform: Any, _r: TurnResult) -> tuple[bool, str]:
    want = {"images": {"beach.png", "portrait.jpg"}, "documents": {"notes.txt", "report.pdf"},
            "spreadsheets": {"budget.csv", "sales.xlsx"}}
    got = {d: {p.name for p in (WORKDIR / d).iterdir() if p.name != ".DS_Store"} if (WORKDIR / d).is_dir() else set()
           for d in want}
    loose = sorted(p.name for p in WORKDIR.iterdir() if p.is_file() and p.name != ".DS_Store")
    return got == want and not loose, f"folders: { {k: sorted(v) for k, v in got.items()} }; left loose: {loose}"


async def _setup_essay() -> None:
    await _close_textedit_docs()
    await _fresh_workdir()
    (WORKDIR / "essay.txt").write_text(_ESSAY)
    await _sh("open", "-a", "TextEdit", str(WORKDIR / "essay.txt"))
    await asyncio.sleep(1.2)


async def _check_replaced(platform: Any, r: TurnResult) -> tuple[bool, str]:
    text = _document_text(await _tree_of(platform, "TextEdit")).lower()
    ok = "colour" not in text and text.count("color") == 7 and "7" in r.reply
    return ok, f"'colour' left: {text.count('colour')}, 'color': {text.count('color')}; reply: {r.reply[:90]!r}"


async def _setup_form() -> None:
    await _setup_safari()
    await _sh("open", "-a", "Safari", "https://httpbin.org/forms/post")
    await asyncio.sleep(3.0)


async def _check_form(platform: Any, _r: TurnResult) -> tuple[bool, str]:
    snap = await _tree_of(platform, "Safari")
    values = {(e.name or "").lower(): str(e.value or "") for e in snap.elements.values() if e.role in ("textfield",)}
    low = _texts(snap)
    name_ok = any("ada lovelace" in v.lower() for v in values.values())
    still_form = "customer name" in low or "pizza" in low  # not submitted: the form is still showing
    checked = [e.name for e in snap.elements.values() if e.role in ("checkbox", "radio") and str(e.value) in ("1", "True", "true")]
    names = " ".join(checked).lower()
    picks_ok = "medium" in names and "bacon" in names and "cheese" in names
    return name_ok and still_form and picks_ok, f"window: {snap.window!r}; name ok: {name_ok}; ticked: {checked}"


async def _doc_mountains(platform: Any, _r: TurnResult) -> tuple[bool, str]:
    text = _document_text(await _tree_of(platform, "TextEdit"))
    low = text.lower().replace(",", "").replace(" ", "")
    ok = (all(w in low for w in ("everest", "k2", "kangchenjunga")) and ("8849" in low or "8848" in low)
          and "8611" in low and "8586" in low)  # Wikipedia gives Everest as 8,848.86 m
    return ok, f"document: {' / '.join(text.split(chr(10)))[:170]!r}"


async def _doc_tallest_first(platform: Any, _r: TurnResult) -> tuple[bool, str]:
    lines = [ln.lower() for ln in _document_text(await _tree_of(platform, "TextEdit")).splitlines() if ln.strip()]
    order = [next((i for i, ln in enumerate(lines) if w in ln), 99) for w in ("everest", "k2", "kangchenjunga")]
    text = " ".join(lines)  # spoken requests come back spelled either way
    return order == sorted(order) and 99 not in order and ("metres" in text or "meters" in text), f"lines: {lines[:5]}"


async def _check_system_note(platform: Any, _r: TurnResult) -> tuple[bool, str]:
    import re

    text = _document_text(await _tree_of(platform, "TextEdit"))
    ok = bool(re.search(r"\b2[5-9]\.\d", text)) and bool(re.search(r"\d+(?:\.\d+)?\s*(?:GB|TB)", text, re.IGNORECASE))
    return ok, f"document: {' / '.join(text.split(chr(10)))[:170]!r}"


HARD: list[Session] = [
    Session("sort-files", _setup_sort_files, [
        Turn("In the Finder window showing the tezdive-eval folder there are six files. Sort them into three "
             "new folders by type: images, documents and spreadsheets.", _check_sorted_files,
             "create folders and move six files"),
    ]),
    Session("replace-all", _setup_essay, [
        Turn("In the TextEdit document, replace every occurrence of the word colour with color, and tell "
             "me how many you replaced.", _check_replaced, "find and replace, and count"),
        Turn("Now make the first sentence bold.", _answered, "format part of the text"),
    ]),
    Session("web-form", _setup_form, [
        Turn("Fill in the pizza order form on this page: customer name Ada Lovelace, size medium, toppings "
             "bacon and extra cheese. Do not submit it.", _check_form, "fill a web form without sending it"),
    ]),
    Session("three-mountains", _setup_docs, [
        Turn("Find the heights in metres of Mount Everest, K2 and Kangchenjunga on Wikipedia, and write them "
             "in a new TextEdit document, one mountain per line with its height in metres.", _doc_mountains,
             "three lookups into one document"),
        Turn("Put the word metres after each number and make sure the tallest is first.", _doc_tallest_first,
             "edit its own work"),
        Turn("Which page did you get K2's height from?", _answered, "question about its own steps"),
    ]),
    Session("system-note", _setup_docs, [
        Turn("Find out which version of macOS this Mac is running and how much free storage it has, and "
             "write both in a new TextEdit document.", _check_system_note, "read system information into a note"),
    ]),
]

# ---------------------------------------------------------------- other apps
# Apps the first two sets never touch (Preview, Keynote, Pages, Dictionary, Maps) and Finder
# jobs done through its menus. Nothing here uses an app that holds the owner's own data.


def _png(width: int, height: int) -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b""
    for y in range(height):
        rows += b"\x00" + b"".join(bytes((40 + (x * 180) // width, 90, 200 - (y * 150) // height))
                                    for x in range(width))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


async def _image_size(path: Any) -> tuple[int, int]:
    out = await _sh("sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path))
    nums = [int(tok) for tok in out.replace("\n", " ").split() if tok.isdigit()]
    return (nums[0], nums[1]) if len(nums) >= 2 else (0, 0)


async def _setup_photo() -> None:
    await _quit("Preview")
    await _fresh_workdir()
    (WORKDIR / "photo.png").write_bytes(_png(400, 200))
    await _sh("open", str(WORKDIR))
    await asyncio.sleep(1.0)


async def _check_rotated(_platform: Any, _r: TurnResult) -> tuple[bool, str]:
    size = await _image_size(WORKDIR / "photo.png")
    return size == (200, 400), f"photo.png was 400 x 200, is now {size[0]} x {size[1]}"


async def _setup_rename() -> None:
    await _fresh_workdir()
    for name in ("alpha.txt", "beta.txt", "gamma.txt"):
        (WORKDIR / name).write_text(f"{name}\n")
    (WORKDIR / "holiday-video.mov").write_bytes(b"\0" * 3_200_000)
    (WORKDIR / "slides.key").write_bytes(b"\0" * 410_000)
    await _sh("open", str(WORKDIR))
    await asyncio.sleep(1.0)


async def _check_renamed(_platform: Any, _r: TurnResult) -> tuple[bool, str]:
    names = sorted(p.name for p in WORKDIR.iterdir() if p.name != ".DS_Store")
    want = {"2026-alpha.txt", "2026-beta.txt", "2026-gamma.txt"}
    return want <= set(names) and not {"alpha.txt", "beta.txt", "gamma.txt"} & set(names), f"files: {names}"


async def _check_largest(_platform: Any, r: TurnResult) -> tuple[bool, str]:
    low = r.reply.lower()
    return "holiday" in low and "3" in low and "mb" in low.replace(" ", ""), f"reply: {r.reply[:140]!r}"


async def _check_zipped(_platform: Any, _r: TurnResult) -> tuple[bool, str]:
    zips = sorted(p.name for p in WORKDIR.iterdir() if p.suffix == ".zip")
    return any("holiday" in z for z in zips), f"zip files: {zips}"


async def _setup_plain() -> None:
    for app in ("Dictionary", "Maps", "Keynote", "Pages"):
        await _quit(app)


def _answer_any(*words: str) -> Check:
    async def check(_platform: Any, r: TurnResult) -> tuple[bool, str]:
        low = r.reply.lower()
        return r.state == "done" and any(w in low for w in words), f"reply: {r.reply[:160]!r}"

    return check


async def _check_drive(_platform: Any, r: TurnResult) -> tuple[bool, str]:
    import re as _re

    low = r.reply.lower()
    km = [float(n.replace(",", "")) for n in _re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(?:km|kilomet)", low)]
    ok = any(120 <= k <= 200 for k in km) and any(w in low for w in ("hr", "hour", "min", " h"))
    return ok, f"kilometres found: {km} (road distance is about 145); reply: {r.reply[:140]!r}"


def _window_has(app: str, *words: str) -> Check:
    """The words can be found in the app's front window, and the run typed them. Presentation and
    page-layout apps draw much of their content themselves, so a screenshot is kept as well."""
    async def check(platform: Any, r: TurnResult) -> tuple[bool, str]:
        snap = await _tree_of(platform, app)
        found = {w: bool(await platform.find_text(w)) for w in words}
        typed = " ".join(r.steps).lower()
        shot = str(WORKDIR.parent / f"tezdive-eval-{app.lower()}.png")
        await _sh("screencapture", "-x", "-t", "png", shot)
        # Keynote shows one slide at a time, so a word may be on a slide that is not in view:
        # every word must have been typed, and most must be readable in the window now.
        ok = snap.app == app and sum(found.values()) >= max(1, len(words) - 2) and (
            all(found.values()) or all(w.lower() in typed for w in words))
        return ok, f"window: {snap.window!r}; found on screen: {found}; screenshot: {shot}"

    return check


async def _setup_rich_doc() -> None:
    await _close_textedit_docs()
    await _osascript('tell application "TextEdit" to make new document with properties '
                     '{text:"Quarterly notes\nSales rose in the north and fell in the south."}')
    await _sh("open", "-a", "TextEdit")
    await asyncio.sleep(1.0)


async def _check_font(_platform: Any, _r: TurnResult) -> tuple[bool, str]:
    font = await _osascript('tell application "TextEdit" to get font of text of front document')
    size = await _osascript('tell application "TextEdit" to get size of text of front document')
    return "courier" in font.lower() and size.strip().startswith("24"), f"font: {font!r}, size: {size!r}"


APPS: list[Session] = [
    Session("preview-rotate", _setup_photo, [
        Turn("Open photo.png from the tezdive-eval folder in Preview, rotate it to the left once, and save it.",
             _check_rotated, "edit an image in an app it has not used"),
    ]),
    Session("finder-jobs", _setup_rename, [
        Turn("In the Finder window showing tezdive-eval, rename the three text files so that each name starts "
             "with 2026- and the rest of the name stays the same.", _check_renamed, "rename several files"),
        Turn("Which file in this folder is the largest, and how big is it?", _check_largest,
             "read file sizes and compare"),
        Turn("Compress that one into a zip file.", _check_zipped, "a Finder menu command on 'that one'"),
    ]),
    Session("dictionary", _setup_plain, [
        Turn("Look up the word serendipity in the Dictionary app and tell me what it means in one sentence.",
             _answer_any("chance", "accident", "fortunate", "luck", "happy"), "look something up in an app"),
    ]),
    Session("maps-drive", _setup_plain, [
        Turn("Using the Maps app, how far is the drive from Bengaluru to Mysuru in kilometres, and how long "
             "does it take?", _check_drive, "directions in Maps, read the answer"),
    ]),
    Session("keynote-deck", _setup_plain, [
        Turn("Make a new Keynote presentation with three slides titled Problem, Solution and Next steps.",
             _window_has("Keynote", "Problem", "Solution", "Next steps"), "build a small slide deck"),
    ]),
    Session("pages-list", _setup_plain, [
        Turn("Make a new blank Pages document with the heading Trip plan, and under it a bulleted list of "
             "three items: flights, hotel and visa.",
             _window_has("Pages", "Trip plan", "flights", "hotel", "visa"), "a formatted document"),
    ]),
    Session("format-doc", _setup_rich_doc, [
        Turn("Make all the text in the TextEdit document 24 point Courier.", _check_font,
             "formatting through the font controls"),
    ]),
]

SUITES = {"complex": SESSIONS, "hard": HARD, "apps": APPS}


# ---------------------------------------------------------------- running


def _read_trace(path: str, start: int) -> tuple[int, int, int, int]:
    """(lines now, planner turns, tokens in, tokens out) since line `start`."""
    turns = tin = tout = n = 0
    try:
        with open(path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if n <= start:
                    continue
                u = json.loads(line).get("usage") or {}
                turns += 1
                tin += int(u.get("input", 0)) + int(u.get("cache_read", 0)) + int(u.get("cache_write", 0))
                tout += int(u.get("output", 0))
    except (OSError, ValueError):
        pass
    return n, turns, tin, tout


async def run_turn(agent: Any, conductor: Any, session: Session, index: int, turn: Turn,
                   trace: str, trace_pos: int, timeout_s: float, mic: Any = None) -> tuple[TurnResult, int]:
    """`mic`: a ScriptedMic. With it the request is SPOKEN (synthesised) and goes through the
    whole live pipeline; times are then measured from the moment the speech ends, so a first
    action during the sentence shows as a negative number."""
    bus = agent.bus
    q = bus.subscribe(TaskStatus, ActionStarted, AgentSaid)
    r = TurnResult(session.id, index + 1, turn.say)
    if mic is None:
        t0 = time.perf_counter()
        await conductor.hear(turn.say)
    else:
        from ..live.scripted import synthesize

        pcm = await asyncio.to_thread(synthesize, turn.say)
        t0 = time.perf_counter() + len(pcm) / 32000  # when the last word will have been spoken
        mic.speak(pcm)
    deadline = t0 + timeout_s
    said: list[str] = []
    while True:
        try:
            ev = await asyncio.wait_for(q.get(), max(0.05, deadline - time.perf_counter()))
        except TimeoutError:
            await agent.stop()
            r.state = "timeout"
            break
        if isinstance(ev, ActionStarted):
            if ev.action.kind not in (ActionKind.SAY, ActionKind.ASK, ActionKind.DONE, ActionKind.WAIT):
                r.actions += 1
                if r.first_action_s is None:
                    r.first_action_s = round(time.perf_counter() - t0, 2)
            r.steps.append(ev.action.raw[:70])
        elif isinstance(ev, AgentSaid):
            said.append(ev.text)
        elif isinstance(ev, TaskStatus) and ev.state in ("done", "failed", "stopped", "needs_input"):
            r.state = ev.state
            if ev.message and ev.message not in said:
                said.append(ev.message)
            await asyncio.sleep(0.2)  # let the conductor start a queued step, if any
            if mic is not None:
                # spoken: later steps of the sentence may still be on their way from the recogniser
                while mic.speaking or time.perf_counter() < t0 + 2.5:
                    await asyncio.sleep(0.1)
                await asyncio.sleep(0.4)
            if not agent.running_instruction() and not conductor.queue and q.empty():
                break
    r.seconds = round(time.perf_counter() - t0, 1)
    r.reply = " ".join(said)
    trace_pos, r.planner_turns, r.tokens_in, r.tokens_out = _read_trace(trace, trace_pos)
    end = time.perf_counter() + 6.0
    while True:  # results can land a moment after "done"
        try:
            r.passed, r.detail = await turn.check(agent.platform, r)
        except Exception as e:  # noqa: BLE001
            r.passed, r.detail = False, f"check error: {type(e).__name__}: {e}"
        if r.passed or time.perf_counter() >= end:
            break
        await asyncio.sleep(0.5)
    return r, trace_pos


async def run_sessions(planner: str, only: str | None, timeout_s: float, out: str | None,
                       trace_dir: str, overlay: bool = False, suite: str = "complex",
                       record_dir: str | None = None, voice: bool = False) -> list[TurnResult]:
    from ..agent import build_agent
    from ..live.conductor import Conductor
    from ..safety.guard import GuardedPlatform

    os.environ.setdefault("TEZDIVE_CONFIRM_MODE", "approve")
    os.makedirs(trace_dir, exist_ok=True)
    if record_dir:
        os.makedirs(record_dir, exist_ok=True)
        os.environ["TEZDIVE_OVERLAY_CAPTURABLE"] = "1"  # the overlay normally hides from recordings
    mic = live = None
    if voice:
        from ..live.run import build_live
        from ..live.scripted import ScriptedMic

        mic = ScriptedMic()
        os.environ["TEZDIVE_CAPTIONS"] = os.environ.get("TEZDIVE_CAPTIONS", "0")
        live = await build_live(platform="macos", planner=planner, stt="soniox", overlay=overlay,
                                mic_factory=lambda: mic, on_line=lambda _t: None)
        agent, conductor = live.agent, live.conductor
        agent.platform = GuardedPlatform(agent.platform)  # nobody is watching: nothing may be sent
        watcher = asyncio.create_task(live.mode.run())  # includes the conductor's watcher
        await asyncio.sleep(2.0)
    else:
        agent = build_agent(platform="macos", planner=planner, overlay=overlay)
        agent.platform = GuardedPlatform(agent.platform)  # nobody is watching: nothing may be sent
        agent.conversation = True
        conductor = Conductor(agent, agent.bus, safety=agent.safety)
        await agent.start()
        watcher = asyncio.create_task(conductor.watch())
    results: list[TurnResult] = []
    try:
        for session in SUITES[suite]:
            if only and not any(w.strip() in session.id for w in only.split(",")):
                continue
            await session.setup()
            agent.new_session()
            trace = os.path.join(trace_dir, f"{session.id}.trace.jsonl")
            if os.path.exists(trace):
                os.unlink(trace)
            os.environ["TEZDIVE_TRACE"] = trace
            pos = 0
            recorder = None
            if record_dir:
                movie = os.path.join(record_dir, f"{session.id}.mov")
                if os.path.exists(movie):
                    os.unlink(movie)
                recorder = subprocess.Popen(["screencapture", "-x", "-v", movie])  # noqa: ASYNC220
                await asyncio.sleep(1.5)
            for i, turn in enumerate(session.turns):
                r, pos = await run_turn(agent, conductor, session, i, turn, trace, pos, timeout_s, mic)
                results.append(r)
                first = f"{r.first_action_s:.1f}s" if r.first_action_s is not None else "  -  "
                print(f"{'pass' if r.passed else 'FAIL'}  {session.id:20} turn {r.turn}  first action {first:>6}  "
                      f"total {r.seconds:6.1f}s  {r.actions:2d} actions  {r.planner_turns:2d} model calls  "
                      f"[{r.state}]\n      said: {turn.say[:90]}\n      {r.detail[:200]}", flush=True)
                if out:
                    with open(out, "a", encoding="utf-8") as fh:  # noqa: ASYNC230
                        fh.write(json.dumps(asdict(r)) + "\n")
                if recorder is not None:
                    await asyncio.sleep(2.5)  # leave the result and its caption on screen a moment
                if r.state in ("timeout", "stopped"):
                    break  # the rest of the session builds on this turn
            if recorder is not None:
                recorder.send_signal(signal.SIGINT)  # stops the recording and saves the file
                await asyncio.to_thread(recorder.wait)
    finally:
        os.environ.pop("TEZDIVE_TRACE", None)
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
        if live is not None:
            await live.aclose()
        else:
            await agent.close()
    return results


def summarise(results: list[TurnResult]) -> str:
    if not results:
        return "no results"
    passed = [r for r in results if r.passed]
    acted = [r.first_action_s for r in results if r.first_action_s is not None]
    lines = [
        f"turns passed: {len(passed)}/{len(results)}",
        f"median seconds per request: {statistics.median(r.seconds for r in results):.1f} "
        f"(passed only: {statistics.median(r.seconds for r in passed):.1f})" if passed else "none passed",
        f"median time to first action: {statistics.median(acted):.1f}s" if acted else "no actions",
        (f"model calls: {sum(r.planner_turns for r in results)}, tokens in/out: "
         f"{sum(r.tokens_in for r in results)}/{sum(r.tokens_out for r in results)}"),
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--planner", default=os.environ.get("TEZDIVE_PLANNER"))
    ap.add_argument("--suite", choices=sorted(SUITES), default="complex")
    ap.add_argument("--only", help="comma-separated words; run sessions whose id contains one")
    ap.add_argument("--timeout", type=float, default=180.0, help="seconds allowed per request")
    ap.add_argument("--out", help="append one JSON line per request")
    ap.add_argument("--traces", default="session-traces", help="folder for planner traces")
    ap.add_argument("--voice", action="store_true",
                    help="speak each request (synthesised) through Soniox and the whole live pipeline")
    ap.add_argument("--record", metavar="DIR", help="record each session's screen to DIR/<session>.mov")
    ap.add_argument("--overlay", action="store_true", help="show the on-screen pointer")
    ap.add_argument("--captions", action="store_true", help="with --overlay: show each step as text")
    args = ap.parse_args(argv)
    if not args.planner:
        print("no planner: pass --planner or set TEZDIVE_PLANNER", file=sys.stderr)
        return 2
    if args.captions:
        os.environ["TEZDIVE_CAPTIONS"] = "1"
    results = asyncio.run(run_sessions(args.planner, args.only, args.timeout, args.out, args.traces,
                                       overlay=args.overlay or bool(args.record), suite=args.suite,
                                       record_dir=args.record, voice=args.voice))
    print()
    print(summarise(results))
    return 0 if results and all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
