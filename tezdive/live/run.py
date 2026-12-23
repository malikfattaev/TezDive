"""`tezdive live`: wire the agent, the microphone, Whisper, the conductor and (when its server
and model files are present) the live model for the voice and the screen watcher."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_OMNI_SERVER = "~/Projects/third_party/llama.cpp-omni/build/bin/llama-omni-server"
DEFAULT_OMNI_MODEL = "~/models/MiniCPM-o-4_5-gguf/MiniCPM-o-4_5-Q4_K_M.gguf"


def find_omni() -> tuple[str, str] | None:
    """Paths of the llama-omni-server binary and the MiniCPM-o model, if both exist."""
    server = Path(os.environ.get("TEZDIVE_OMNI_SERVER", DEFAULT_OMNI_SERVER)).expanduser()
    model = Path(os.environ.get("TEZDIVE_OMNI_MODEL", DEFAULT_OMNI_MODEL)).expanduser()
    return (str(server), str(model)) if server.is_file() and model.is_file() else None


def app_names(limit: int = 150) -> list[str]:
    """Names of installed apps, given to the recogniser as words to expect ("open Figma")."""
    names: list[str] = []
    for folder in ("/Applications", "/System/Applications", str(Path.home() / "Applications")):
        try:
            names += sorted(p.stem for p in Path(folder).glob("*.app"))
        except OSError:
            continue
    extra = ["TezDive", "Gmail", "Google Chrome", "Chrome", "YouTube", "WhatsApp", "LinkedIn", "GitHub"]
    return list(dict.fromkeys(extra + names))[:limit]


VOCABULARY = Path.home() / ".config/tezdive/vocabulary.txt"


def vocabulary() -> list[str]:
    """Words the user wants recognised (names, products), one per line in
    ~/.config/tezdive/vocabulary.txt. They are sent to the speech service as hint words."""
    try:
        lines = VOCABULARY.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")][:200]


_NOT_NAMES = {"window", "group", "list"}  # containers: their labels are not things people ask for


def names_in(snapshot: Any, limit: int = 120) -> list[str]:
    """Short labels from a window (a profile, a contact, a file name): what the user is likely
    to say out loud when asking for something on this screen."""
    out: list[str] = [snapshot.app] if snapshot.app else []
    for el in snapshot.elements.values():
        if el.role in _NOT_NAMES:
            continue
        # a file's name in a Finder list is the VALUE of a small text field, not its label
        for label in (el.name, el.value if el.role in ("textfield", "text", "row") else ""):
            name = " ".join(str(label or "").split())
            if not (2 <= len(name) <= 40) or len(name.split()) > 4:
                continue
            if not any(c.isalpha() for c in name) or not name[0].isupper():
                continue
            out.append(name)
    return list(dict.fromkeys(out))[:limit]


SILENT_MIC = (
    "the microphone is delivering pure silence. macOS does this, without asking, when the app "
    "this runs in is not allowed to use the microphone: allow it in System Settings > Privacy & "
    "Security > Microphone, or (for an app signed with the hardened runtime) add the "
    "com.apple.security.device.audio-input entitlement. Or run tezdive from Apple's Terminal."
)


def is_digital_silence(pcm: bytes) -> bool:
    """True when every sample is zero. A real microphone always has some noise."""
    return len(pcm) > 0 and not any(pcm)


async def mic_problem(seconds: float = 0.6) -> str | None:
    """Record a moment from the default microphone; return what is wrong, or None."""
    def record() -> bytes:
        import sounddevice as sd

        data = sd.rec(int(seconds * 16000), samplerate=16000, channels=1, dtype="int16")
        sd.wait()
        return bytes(data)

    try:
        pcm = await asyncio.to_thread(record)
    except Exception as e:  # noqa: BLE001 - no device, PortAudio missing, ...
        return f"the microphone could not be opened: {type(e).__name__}: {e}"
    return SILENT_MIC if is_digital_silence(pcm) else None


@dataclass
class LiveRuntime:
    """Everything `tezdive live` runs, so evals and demos can drive the same setup."""

    agent: Any
    mode: Any
    conductor: Any
    speaker: Any = None
    watcher: Any = None
    omni: Any = None
    server: Any = None
    extras: list[asyncio.Task[None]] = field(default_factory=list)

    async def aclose(self) -> None:
        for t in self.extras:
            t.cancel()
        await asyncio.gather(*self.extras, return_exceptions=True)
        if self.omni is not None:
            with contextlib.suppress(Exception):
                await self.omni.close()
        if self.server is not None:
            await asyncio.to_thread(self.server.stop)
        await self.agent.close()


async def choose_speech(stt: str, line: Callable[[str], None]) -> str:
    """"soniox", "apple" or "whisper" for what was asked for ("auto": Apple's recogniser when this
    Mac has it, as Mac dictation does; else Soniox when there is a key; else Whisper). Says where
    the sound goes."""
    from ..hear.apple import problem

    if stt == "auto" and os.environ.get("SONIOX_API_KEY"):
        # Apple's recogniser, tried as the default for a day, misheard Indian English far more than
        # Soniox ("Caesar together", "Amma score", "Kula Do Van Ta Naav"): the key wins.
        stt = "soniox"
    if stt in ("apple", "auto"):
        why = await problem()
        if why is None:
            line("speech: Apple's recogniser (your microphone audio stays on this Mac)")
            return "apple"
        if stt == "apple":
            raise RuntimeError(f"Apple's speech recognition cannot be used: {why}")
        line(f"speech: not Apple's recogniser: {why}")
    if stt == "soniox" or (stt == "auto" and os.environ.get("SONIOX_API_KEY")):
        if not os.environ.get("SONIOX_API_KEY"):
            raise PermissionError("SONIOX_API_KEY is not set (create a key at console.soniox.com)")
        line("speech: Soniox streaming (your microphone audio goes to Soniox while listening is on)")
        return "soniox"
    return "whisper"


async def build_live(
    *,
    platform: str,
    planner: str,
    talker: str | None = None,
    whisper: str = "base.en",
    latency_log: str | None = None,
    overlay: bool = True,
    voice: str = "off",  # off | minicpm | system (auto = minicpm when its files are present)
    eyes: bool = False,
    mic_factory: Callable[[], Any] | None = None,  # default: the real microphone
    on_line: Callable[[str], None] | None = None,
    remember: bool = False,  # read and keep the user's memory file
    stt: str = "auto",  # auto | soniox | apple | whisper: see choose_speech
) -> LiveRuntime:
    from ..agent import build_agent
    from ..decide.planners import make_planner
    from ..hear.audio import MicSource
    from ..hear.stream import StreamingSpeech
    from ..hear.transcribe import WhisperCppTranscriber
    from .conductor import Conductor
    from .mode import LiveMode

    line = on_line or (lambda text: print(text, file=sys.stderr, flush=True))
    agent = build_agent(platform=platform, planner=planner, latency_log=latency_log, overlay=overlay)
    agent.conversation = True  # every request continues one conversation
    if not os.environ.get("TEZDIVE_CONFIRM_MODE") and hasattr(agent.safety, "countdown_s"):
        # The owner's choice (2026-12-16): a risky step is done after a 10 s count on the overlay
        # that any word, hand movement or "no" stops. Without the overlay, with VoiceOver on, or
        # for a recipient the user did not name, the gate still asks for the yes.
        agent.safety.mode = "countdown"
    if remember:
        from ..brain import Memory

        agent.memory = Memory()
    heard_by = await choose_speech(stt, line)
    transcriber = None
    if heard_by == "whisper":
        language = "en" if whisper.endswith(".en") else "auto"
        transcriber = WhisperCppTranscriber(whisper, language=language)
        line(f"speech: local Whisper, loading {whisper} ... (your microphone audio stays on this Mac)")
        await asyncio.to_thread(transcriber.warm)
    talk = make_planner(talker) if talker else agent.planner
    with contextlib.suppress(Exception):
        await talk.warm()
    conductor = Conductor(agent, agent.bus, talker=talk, safety=agent.safety, apps=app_names(400))
    rt = LiveRuntime(agent, None, conductor)

    want_omni = voice in ("auto", "minicpm") or eyes
    found = find_omni() if want_omni else None
    if found is not None:
        from .omni_http import OmniServer
        from .omni_ws import OmniSession

        port = int(os.environ.get("TEZDIVE_OMNI_PORT", "9060"))
        server = OmniServer(found[0], found[1], port=port)
        line("starting the live model (MiniCPM-o) ...")
        try:
            await asyncio.to_thread(server.start)
            rt.server = server
            rt.omni = OmniSession(f"ws://127.0.0.1:{port}/backend", use_tts=voice in ("auto", "minicpm"))
        except Exception as e:  # noqa: BLE001 - live mode still works without it
            line(f"live model not available: {e}")
    elif want_omni:
        line("live model not found (set TEZDIVE_OMNI_SERVER and TEZDIVE_OMNI_MODEL): "
             "using the system voice, no screen watcher")

    if voice != "off":
        from .voice import Voice

        rt.speaker = Voice(agent.bus, omni=rt.omni if voice in ("auto", "minicpm") else None)
        rt.extras.append(asyncio.create_task(rt.speaker.run()))
    if eyes and rt.omni is not None:
        from .eyes import Eyes

        rt.watcher = Eyes(agent.platform, agent.bus, rt.omni,
                          paused=lambda: bool(rt.speaker and rt.speaker.speaking))
        rt.extras.append(asyncio.create_task(rt.watcher.run()))

    echo = os.environ.get("TEZDIVE_ECHO", "mute")  # "none" with headphones: allows talking over it

    def default_mic() -> Any:
        helper = os.environ.get("TEZDIVE_MIC_HELPER", "")
        if helper and os.access(helper, os.X_OK):
            from ..hear.audio import HelperMicSource

            return HelperMicSource(helper)  # echo-cancelled: does not hear the Mac's own sound
        return MicSource()

    def make_speech() -> Any:
        mic = (mic_factory or default_mic)()
        if overlay:
            from .level import WithLevel

            mic = WithLevel(mic, agent.bus)
        if rt.speaker is not None and echo != "none":
            from .voice import MutedWhile

            mic = MutedWhile(mic, lambda: rt.speaker.speaking)
        if heard_by == "apple":
            from ..hear.apple import AppleSpeech

            return AppleSpeech(mic, agent.bus, terms=[*vocabulary(), *app_names()], latency=agent.latency)
        if heard_by == "soniox":
            from ..hear.soniox import SonioxSpeech

            hints = [h.strip() for h in os.environ.get("TEZDIVE_LANGUAGES", "en").split(",") if h.strip()]
            more = None
            if os.environ.get("TEZDIVE_SCREEN_HINTS", "").lower() in ("1", "true", "yes", "on"):
                # Opt-in: the short labels of the window in front go to the speech service as
                # hint words, so names on screen are heard correctly. Off by default because it
                # sends words from the screen, not only the microphone, to that service.
                async def more() -> list[str]:
                    return names_in(await agent.platform.read_tree(250))
            return SonioxSpeech(mic, agent.bus, language_hints=hints, terms=[*vocabulary(), *app_names()],
                                latency=agent.latency, more_terms=more)
        return StreamingSpeech(mic, transcriber, agent.bus, latency=agent.latency)

    rt.mode = LiveMode(agent, conductor, make_speech, on_line=line,
                       mic_check=mic_problem if mic_factory is None else None)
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


async def _report(rt: LiveRuntime) -> None:
    """State for the app, one JSON object per line on stdout. "hearing" is sent while words come
    in; the state from before follows when they end. "timing", once for a request made while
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
    listening = hearing = False
    now: dict[str, Any] = {"state": "off"}  # what it is doing, apart from hearing
    utterance, first, last, acted = -1, 0.0, 0.0, 0.0  # the request being timed (first 0: none)

    def state(ended: str = "", **msg: Any) -> None:
        nonlocal now, hearing
        now, hearing = msg, False
        emit(t="state", **msg, **({"ended": ended} if ended else {}))

    while True:
        try:
            ev = await asyncio.wait_for(q.get(), rt.mode.silence_s if hearing else None)
        except TimeoutError:  # the end of it never came
            state(**now)
            continue
        if isinstance(ev, LiveState):
            if ev.state in ("listening", "off"):
                listening = ev.state == "listening"
            state(state=ev.state)
        elif isinstance(ev, TaskStatus):
            if ev.state == "running":
                state(state="working", text=ev.message[:120])
            elif ev.state == "waiting_confirmation":
                state(state="confirm", text=ev.message[:120])
            else:
                state(ev.state, state="listening" if listening else "off", text=ev.message[:160])
        elif isinstance(ev, AgentSaid):
            emit(t="said", text=ev.text[:200])
        elif isinstance(ev, SpeechPartial):
            if not listening or not ev.text.strip():
                continue
            if ev.utterance_id != utterance:
                utterance, last, acted = ev.utterance_id, 0.0, 0.0
                first = ev.at_ms if now["state"] == "listening" else 0.0
            if not hearing:
                hearing = True
                emit(t="state", state="hearing")
        elif isinstance(ev, SpeechFinal):
            if hearing:
                state(**now)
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
    rt = await build_live(on_line=line, **kwargs)
    line("double-tap Right Option to turn listening on or off; Ctrl-C to quit")
    stop = asyncio.Event()
    side = [asyncio.create_task(_control(rt, stop)), asyncio.create_task(_report(rt))] if control else []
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
