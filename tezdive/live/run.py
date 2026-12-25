"""`tezdive live`: wire the agent, the microphone, the recogniser and the conductor together."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
_APP_FOLDERS = ("/Applications/", "/System/Applications/", str(Path.home() / "Applications") + "/")


def app_names() -> tuple[list[str], dict[str, str]]:
    """The programs on this Mac, to know which one is meant ("открой фигму"), and what else the system
    itself calls each of them: its name in the user's language ("Заметки" for Notes) and its other names
    ("Settings"), as `other name -> name`. Both come from Spotlight, so no name is written in here."""
    try:
        found = subprocess.run(["mdfind", 'kMDItemContentType == "com.apple.application-bundle"'],
                               capture_output=True, text=True, timeout=5, check=False).stdout.splitlines()
        paths = sorted(p for p in found if p.startswith(_APP_FOLDERS) and p.endswith(".app") and ".app/" not in p)
        # (-raw gives each file's attributes in alphabetical order, NUL between them)
        told = subprocess.run(["mdls", "-raw", "-nullMarker", "", "-name", "kMDItemAlternateNames", "-name",
                               "kMDItemDisplayName", *paths], capture_output=True, text=True, timeout=5, check=False)
        told = re.sub(r"\\U([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), told.stdout).split("\0")
    except (OSError, subprocess.SubprocessError):
        paths, told = [], []
    if not paths or len(told) != 2 * len(paths):  # Spotlight is off: the folders say at least the names
        folders = [Path(f) for f in _APP_FOLDERS]
        return list(dict.fromkeys(p.stem for f in folders if f.is_dir() for p in sorted(f.glob("*.app")))), {}
    names, other = [], {}
    for i, path in enumerate(paths):
        name = Path(path).stem
        names.append(name)
        for said in (*re.findall(r'^\s*"?([^"\n]+?)"?,?$', told[2 * i], re.MULTILINE), told[2 * i + 1]):
            said = said.strip().removesuffix(".app")
            if said and said not in "()" and said.lower() != name.lower():
                other.setdefault(said, name)
    return list(dict.fromkeys(names)), other


DOWNLOADING = "speech: downloading the model (215 MB, once)"
SILENT_MIC = (
    "the microphone is delivering pure silence. macOS does this, without asking, when the lid is "
    "shut, or when the app this runs in is not allowed to use the microphone: allow it in System Settings > Privacy & "
    "Security > Microphone, or (for an app signed with the hardened runtime) add the "
    "com.apple.security.device.audio-input entitlement. Or run tezdive from Apple's Terminal."
)


def is_digital_silence(pcm: bytes) -> bool:
    """True when every sample is zero. A real microphone always has some noise."""
    return len(pcm) > 0 and not any(pcm)


async def mic_problem(patience_s: float = 4.0) -> str | None:
    """Open the default microphone and wait for its first sound (even a quiet room is never all
    zeros); return what is wrong, or None. A microphone that has just been opened may give zeros for
    a second or more: 0.6 s of them was taken for a blocked one at every start (23 Dec)."""
    loop, sound = asyncio.get_running_loop(), asyncio.Event()

    def heard(data: Any, _frames: int, _time: Any, _status: Any) -> None:
        if not is_digital_silence(bytes(data)):
            loop.call_soon_threadsafe(sound.set)

    def listen() -> Any:
        import sounddevice as sd

        # PortAudio lists the devices once, when it starts: after headphones came or went, every try failed on
        # the old list (24 Dec). Nothing of it is open here: listening is off while the microphone is checked.
        sd._terminate()
        sd._initialize()
        stream = sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", blocksize=480, callback=heard)
        stream.start()
        return stream

    try:
        stream = await asyncio.to_thread(listen)
    except Exception as e:  # noqa: BLE001 - no device, PortAudio missing, ...
        return f"the microphone could not be opened: {type(e).__name__}: {e}"
    try:
        await asyncio.wait_for(sound.wait(), patience_s)
        return None
    except TimeoutError:
        return SILENT_MIC
    finally:
        await asyncio.to_thread(stream.close)


@dataclass
class LiveRuntime:
    """Everything `tezdive live` runs, so a test can drive the same setup."""

    agent: Any
    mode: Any
    conductor: Any
    mic: Any = None  # the microphone helper in use
    on_usage: Callable[[str, dict[str, int]], object] | None = None  # counts what an answer has cost
    programs: list[str] = field(default_factory=list)  # that are installed

    def expect_sound(self) -> None:
        if self.mic is not None:
            self.mic.expect_sound()

    async def aclose(self) -> None:
        await self.agent.close()


async def build_live(
    *,
    platform: str,
    planner: str,
    talker: str | None = None,
    latency_log: str | None = None,
    overlay: bool = True,
    mic_factory: Callable[[], Any] | None = None,  # default: the real microphone
    on_line: Callable[[str], None] | None = None,
    remember: bool = False,  # read and keep the user's memory file, and the names learned from them
    spend: str | None = None,  # the file that keeps what the model has cost
) -> LiveRuntime:
    from ..agent import build_agent
    from ..core.called import given_name
    from ..core.names import DEFAULT_PATH as NAMES_PATH
    from ..core.names import Names
    from ..core.rules import DEFAULT_PATH as RULES_PATH
    from ..core.rules import Rules
    from ..core.russian import AppNames
    from ..decide.planners import make_planner
    from ..hear.audio import MicSource
    from ..hear.models import ready
    from ..hear.stream import SpeechConfig, StreamingSpeech
    from ..hear.transcribe import GigaamTranscriber, NamedTranscriber
    from ..hear.vad import SileroVad
    from .conductor import Conductor
    from .ear import Ear
    from .mode import LiveMode

    line = on_line or (lambda text: print(text, file=sys.stderr, flush=True))
    agent = build_agent(platform=platform, planner=planner, latency_log=latency_log, overlay=overlay)
    agent.conversation = True  # every request continues one conversation
    installed, other_names = await asyncio.to_thread(app_names)
    if hasattr(agent.router, "apps"):
        # "атокс" is the Atox on this Mac; what else they call things is learned and kept
        agent.router.apps = AppNames(installed, Names(NAMES_PATH if remember else None), other_names)
    if remember:
        from ..brain import Memory

        agent.memory = Memory()
    if not await asyncio.to_thread(ready):
        line(DOWNLOADING)
    transcriber, vad = NamedTranscriber(GigaamTranscriber(), given_name()), SileroVad()
    await asyncio.gather(asyncio.to_thread(transcriber.warm), asyncio.to_thread(vad.warm))
    talk = make_planner(talker) if talker else agent.planner
    on_usage = None
    if spend:
        from ..metrics.spend import Spend

        loop, add = asyncio.get_running_loop(), Spend(spend).add
        on_usage = lambda model, usage: loop.run_in_executor(None, add, model, usage)
        for p in (agent.planner, talk):
            p.on_usage = on_usage
    with contextlib.suppress(Exception):
        await talk.warm()
    conductor = Conductor(agent, agent.bus, talker=talk, safety=agent.safety, apps=installed,
                          own_words=Rules(RULES_PATH if remember else None))
    rt = LiveRuntime(agent, None, conductor, on_usage=on_usage, programs=installed)

    def default_mic() -> Any:
        helper = os.environ.get("TEZDIVE_MIC_HELPER", "")
        if helper and os.access(helper, os.X_OK):
            from ..hear.audio import HelperMicSource

            rt.mic = HelperMicSource(helper)  # echo-cancelled: does not hear the Mac's own sound
            return rt.mic
        return MicSource()

    # chosen in the panel: while it is paused it can be called by name
    ear = Ear(agent.bus) if os.environ.get("TEZDIVE_CALL_BY_NAME") == "1" else None
    bus = ear or agent.bus

    def make_speech() -> Any:
        mic = (mic_factory or default_mic)()
        if overlay:
            from .level import WithLevel

            mic = WithLevel(mic, bus)
        vad.reset()
        speech = StreamingSpeech(mic, transcriber, bus, vad=vad, latency=agent.latency, config=SpeechConfig(
            endpoint_ms=650, partial_interval_ms=240, speculative_after_ms=200))
        if ear is not None:
            ear.skip = speech.skip
        return speech

    rt.mode = LiveMode(agent, conductor, make_speech, on_line=line,
                       mic_check=mic_problem if mic_factory is None else None, ear=ear)
    return rt


def _stdin_lines() -> asyncio.Queue[str]:
    """Lines from stdin; "" at its end. Read by a daemon thread, from the file descriptor: a thread
    of the event loop's pool, or one inside `sys.stdin`, would keep the process from ending."""
    loop, lines = asyncio.get_running_loop(), asyncio.Queue[str]()

    def read() -> None:
        rest = b""
        with contextlib.suppress(RuntimeError):  # the loop has ended
            while True:
                try:
                    got = os.read(sys.stdin.fileno(), 4096)
                except (OSError, ValueError):
                    got = b""
                *whole, rest = (rest + got).split(b"\n")
                for raw in whole:
                    loop.call_soon_threadsafe(lines.put_nowait, raw.decode("utf-8", "replace") + "\n")
                if not got:
                    loop.call_soon_threadsafe(lines.put_nowait, "")
                    return

    threading.Thread(target=read, name="stdin", daemon=True).start()
    return lines


async def _control(rt: LiveRuntime, stop: asyncio.Event) -> None:
    """Commands from the app that started us, one word per line on stdin: toggle, quit."""
    from ..core.events import HotkeyPressed

    lines = _stdin_lines()
    while True:
        raw = await lines.get()
        word = raw.strip().lower()
        if not raw or word == "quit":  # EOF: the app went away
            stop.set()
            return
        if word == "toggle":
            rt.agent.bus.publish(HotkeyPressed("toggle"))


async def _flower_button(bus: Any) -> None:
    """Play and pause in the flower on the screen turn listening on and off."""
    from ..core.events import HotkeyPressed, StripClicked

    q = bus.subscribe(StripClicked)
    while True:
        if (await q.get()).do == "toggle":
            bus.publish(HotkeyPressed("toggle"))


async def _report(rt: LiveRuntime) -> None:
    """State for the app, one JSON object per line on stdout. "timing", once for a request made while
    nothing was running: ms from its first word to its last, and to the first thing done."""
    from ..core.events import (
        ActionStarted,
        AgentSaid,
        LiveState,
        SpeechFinal,
        SpeechPartial,
        TaskStatus,
    )
    from ..core.types import ActionKind

    def emit(**msg: Any) -> None:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()

    q = rt.agent.bus.subscribe(LiveState, TaskStatus, AgentSaid, SpeechPartial, SpeechFinal, ActionStarted)
    listening = False
    doing = "off"
    utterance, first, last, acted = -1, 0.0, 0.0, 0.0  # the request being timed (first 0: none)

    def state(now: str, **more: Any) -> None:
        nonlocal doing
        doing = now
        emit(t="state", state=now, **more)

    while True:
        ev = await q.get()
        if isinstance(ev, LiveState):
            if ev.state in ("listening", "off"):
                listening = ev.state == "listening"
            state(ev.state)
        elif isinstance(ev, TaskStatus):
            if ev.state == "running":
                state("working", text=ev.message[:120])
            elif ev.state == "waiting_confirmation":
                state("confirm", text=ev.message[:120])
            else:
                state("listening" if listening else "off", text=ev.message[:160], ended=ev.state)
        elif isinstance(ev, AgentSaid):
            emit(t="said", text=ev.text[:200])
        elif isinstance(ev, SpeechPartial):
            if not listening or not ev.text.strip():
                continue
            if ev.utterance_id != utterance:
                utterance, last, acted = ev.utterance_id, 0.0, 0.0
                first = ev.at_ms if doing == "listening" else 0.0
        elif isinstance(ev, SpeechFinal):
            if ev.utterance_id == utterance:
                last = ev.speech_end_ms or ev.at_ms
        elif first and not acted and ev.action.kind not in (
                ActionKind.WAIT, ActionKind.IGNORE, ActionKind.SAY, ActionKind.ASK, ActionKind.DONE):
            acted = ev.at_ms
        if first and last and acted:
            emit(t="timing", text=f"{max(0.0, last - first):.0f} {acted - first:.0f}")
            first = 0.0


async def run_live(*, start_on: bool = True, control: bool = False, **kwargs: Any) -> int:
    """`control=True`: driven by the menu-bar app (commands on stdin, JSON state on stdout)."""
    def line(text: str) -> None:
        stamp = time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
        print(f"{stamp}  {text}", file=sys.stderr, flush=True)
        if control:
            sys.stdout.write(json.dumps({"t": "log", "text": text}) + "\n")
            if text == DOWNLOADING:
                sys.stdout.write(json.dumps({"t": "state", "state": "starting", "text": "download"}) + "\n")
            sys.stdout.flush()

    if control:
        # Started by the app: keep the per-stage timings and the planner trace beside the log,
        # so "why was that slow?" can be answered from numbers. Both stay on this machine.
        # What is typed may be a password: only a developer who sets TEZDIVE_TRACE gets it in the trace.
        if not os.environ.get("TEZDIVE_TRACE"):
            os.environ["TEZDIVE_TRACE_HIDE_TYPED"] = "1"
        logs = Path.home() / "Library/Logs/TezDive"
        logs.mkdir(parents=True, exist_ok=True)
        for name, env in (("latency.jsonl", "TEZDIVE_LATENCY_LOG"), ("trace.jsonl", "TEZDIVE_TRACE")):
            path = logs / name
            path.unlink(missing_ok=True)
            os.environ.setdefault(env, str(path))
        kwargs.setdefault("latency_log", os.environ["TEZDIVE_LATENCY_LOG"])
    kwargs.setdefault("remember", True)
    kwargs.setdefault("spend", os.environ.get("TEZDIVE_SPEND"))
    from ..decide.quick import Quick, saved_key
    from ..say.speaker import Speaker
    from ..say.voice import Voice

    rt = await build_live(on_line=line, **kwargs)
    if key := await asyncio.to_thread(saved_key):
        rt.agent.quick = Quick(key)
        rt.agent.quick.on_usage, rt.agent.quick.programs = rt.on_usage, rt.programs
        line("quick clicks: on")
    line("double-tap Right Option to turn listening on or off; Ctrl-C to quit")
    stop = asyncio.Event()
    side = [asyncio.create_task(_flower_button(rt.agent.bus))]
    if os.environ.get("TEZDIVE_ANSWERS") != "text":  # chosen in the panel
        speaker = Speaker(rt.agent.bus, Voice(), rt.expect_sound)
        rt.agent.aloud = lambda: speaker.speaks
        side.append(asyncio.create_task(speaker.run()))
    if control:
        side += [asyncio.create_task(_control(rt, stop)), asyncio.create_task(_report(rt))]
    main = asyncio.create_task(rt.mode.run(start_on=start_on))
    waiter = asyncio.create_task(stop.wait())
    problem: BaseException | None = None
    try:
        await asyncio.wait({main, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if main.done() and not main.cancelled():
            problem = main.exception()
        if problem is not None:
            text = " ".join(f"TezDive could not go on: {problem or type(problem).__name__}".split())
            line(text)
            if control:
                sys.stdout.write(json.dumps({"t": "state", "state": "stopped", "text": text}) + "\n")
                sys.stdout.flush()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        for t in (main, waiter, *side):
            t.cancel()
        await asyncio.gather(main, waiter, *side, return_exceptions=True)
        if problem is None:
            await rt.aclose()
        else:  # what did not start may not close either
            with contextlib.suppress(Exception):
                await asyncio.wait_for(rt.aclose(), 0.5)
    return 0 if problem is None else 1
