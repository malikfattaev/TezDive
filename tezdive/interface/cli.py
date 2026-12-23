"""The `tezdive` command line.

    tezdive live                      # talk to it (what the app runs, with --control)
    tezdive run "<instruction>"       # one typed task
    tezdive observe                   # print the screen as the planner sees it
    tezdive doctor                    # check permissions, the key, the microphone and the speech model
    tezdive check-key                 # does the API key given on stdin work? (one JSON line)
    tezdive overlay                   # play the overlay by itself
    tezdive latency <log.jsonl>       # p50/p95 per layer

Configuration: environment variables and ~/.config/tezdive/config.toml (config.py).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ..core.interfaces import AgentControl, TaskOutcome
from .config import PLATFORMS, ConfigError, TezDiveConfig, load_config

log = logging.getLogger("tezdive.cli")

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_NEEDS_INPUT, EXIT_INTERRUPTED = 0, 1, 2, 3, 130


class AgentUnavailable(RuntimeError):
    """The agent could not be built (the message says why and how to fix it)."""


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tezdive",
        description="Open computer-use agent: talk or type, it reads the app you're in and clicks and types for you.",
    )
    p.add_argument("-v", "--verbose", action="count", default=0, help="more logging on stderr (-vv for debug)")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    def agent_opts(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--planner", help="planner spec, e.g. anthropic:claude-sonnet-5-5 (env TEZDIVE_PLANNER)")
        sp.add_argument("--platform", choices=PLATFORMS, help="OS backend (env TEZDIVE_PLATFORM, default auto)")
        sp.add_argument("--latency-log", help="write the per-action latency log here (env TEZDIVE_LATENCY_LOG)")
        sp.add_argument("--overlay", action="store_true",
                        help="show the on-screen pointer and caption (macOS; env TEZDIVE_OVERLAY=1)")

    run = sub.add_parser("run", help="do one task on this computer")
    run.add_argument("instruction", nargs="?", help='what to do, e.g. "open Notes and start a new note"')
    agent_opts(run)
    run.set_defaults(func=cmd_run)

    obs = sub.add_parser("observe", help="print the current screen as compact accessibility text")
    agent_opts(obs)
    obs.set_defaults(func=cmd_observe)

    doc = sub.add_parser("doctor", help="check permissions, the key, the microphone and the speech model")
    doc.add_argument("--planner", help="planner spec to check (env TEZDIVE_PLANNER)")
    doc.add_argument("--platform", choices=PLATFORMS, help="OS backend to check (env TEZDIVE_PLATFORM)")
    doc.set_defaults(func=cmd_doctor)

    ck = sub.add_parser("check-key", help="read an API key from stdin and say, as JSON, whether it works")
    ck.set_defaults(func=cmd_check_key)

    live = sub.add_parser("live", help="live mode: talk to it while it works (hotkey: double-tap Right Option)")
    agent_opts(live)
    live.add_argument("--talker", help="fast model that handles what you say mid-task "
                      "(env TEZDIVE_TALKER; default: the planner)")
    live.add_argument("--start-off", action="store_true", help="start with the microphone off")
    live.add_argument("--control", action="store_true",
                      help="for the menu-bar app: commands on stdin (toggle, quit), JSON state on stdout")
    live.add_argument("--no-overlay", action="store_true", help="no on-screen pointer and caption")
    live.add_argument("--captions", action="store_true",
                      help="show what it heard and each step on screen (for demos and teaching); "
                           "confirmations, questions and failures are always shown")
    live.set_defaults(func=cmd_live)

    ovl = sub.add_parser("overlay", help="play a short scripted sequence of the overlay")
    ovl.set_defaults(func=cmd_overlay)

    lat = sub.add_parser("latency", help="summarise a latency log (p50/p95 per layer)")
    lat.add_argument("log", help="path of a latency log (JSONL)")
    lat.add_argument("rest", nargs=argparse.REMAINDER, help="extra arguments for the report")
    lat.set_defaults(func=cmd_latency)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    level = logging.WARNING - 10 * min(args.verbose, 2)
    logging.basicConfig(level=level, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = load_config()
    except ConfigError as e:
        _err(f"config error: {e}")
        return EXIT_USAGE
    if getattr(args, "platform", None):
        # a flag beats env and file; build_agent also reads TEZDIVE_PLATFORM, so set it
        os.environ["TEZDIVE_PLATFORM"] = args.platform
        cfg.platform = args.platform
    cfg.apply_to_env()
    if getattr(args, "overlay", False):
        os.environ["TEZDIVE_OVERLAY"] = "1"  # read by build_agent
    try:
        return int(args.func(args, cfg) or 0)
    except KeyboardInterrupt:
        _err("interrupted")
        return EXIT_INTERRUPTED


def _err(msg: str) -> None:
    print(f"tezdive: {msg}", file=sys.stderr)


# ---------------------------------------------------------------- building the agent


def _agent_kwargs(args: argparse.Namespace, cfg: TezDiveConfig) -> dict[str, object]:
    return {
        "platform": getattr(args, "platform", None) or cfg.platform or "auto",
        "planner": getattr(args, "planner", None) or cfg.planner,
        "latency_log": getattr(args, "latency_log", None) or cfg.latency_log,
    }


def make_agent(**kwargs: object) -> AgentControl:
    """`tezdive.agent.build_agent(**kwargs)`; raises AgentUnavailable with a clear message."""
    from ..agent import build_agent

    try:
        return build_agent(**kwargs)
    except PermissionError as e:
        raise AgentUnavailable(f"missing permission: {e}. Run `tezdive doctor` for details.") from e
    except Exception as e:
        raise AgentUnavailable(f"could not start the TezDive agent: {type(e).__name__}: {e}") from e


# ---------------------------------------------------------------- run


def cmd_run(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    if not args.instruction:
        _err('say what to do: tezdive run "open Notes and start a new note"')
        return EXIT_USAGE
    try:
        control = make_agent(**_agent_kwargs(args, cfg))
    except AgentUnavailable as e:
        _err(str(e))
        return EXIT_FAILED
    return asyncio.run(run_task(control, args.instruction))


async def run_task(
    control: AgentControl,
    instruction: str,
    *,
    ask: Callable[[str], str] | None = None,
    poll_s: float = 1.0,
    out=None,
) -> int:
    """Run one task, printing progress; answer needs_input on an interactive terminal."""
    out = out or sys.stdout
    if ask is None and sys.stdin.isatty():
        ask = input
    task_id: str | None = None
    try:
        task_id = await control.start_task(instruction)
        return await _follow(control, task_id, ask, poll_s, out)
    except asyncio.CancelledError:  # Ctrl-C under asyncio.run
        await control.stop(task_id)
        raise


async def _follow(
    control: AgentControl, task_id: str, ask: Callable[[str], str] | None, poll_s: float, out
) -> int:
    last_steps = -1
    asked: str | None = None
    while True:
        o: TaskOutcome = await control.wait(task_id, poll_s)
        if o.steps != last_steps and o.state == "running":
            print(f"  ... {o.steps} step{'s' if o.steps != 1 else ''}", file=sys.stderr, flush=True)
            last_steps = o.steps
        if o.state == "running":
            asked = None  # the answer was taken: the same question later is a new one
            continue
        if o.state == "done":
            print(o.message or "Done.", file=out, flush=True)
            return EXIT_OK
        if o.state == "failed":
            _err(f"task failed: {o.message}")
            return EXIT_FAILED
        if o.state == "stopped":
            _err(f"task stopped{': ' + o.message if o.message else ''}")
            return EXIT_INTERRUPTED
        if o.state == "needs_input":
            if o.message == asked:  # already answered; give the agent time to pick it up
                await asyncio.sleep(poll_s)
                continue
            if ask is None:
                _err(f"task needs input and this terminal is not interactive: {o.message}")
                await control.stop(task_id)
                return EXIT_NEEDS_INPUT
            answer = (await asyncio.to_thread(ask, f"TezDive asks: {o.message}\n> ")).strip()
            asked = o.message
            if not answer:
                await control.stop(task_id)
                _err("no answer, task stopped")
                return EXIT_INTERRUPTED
            await control.steer(answer)
            continue
        _err(f"unexpected task state {o.state!r}: {o.message}")
        return EXIT_FAILED


# ---------------------------------------------------------------- observe


def cmd_observe(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    try:
        control = make_agent(**_agent_kwargs(args, cfg))
    except AgentUnavailable as e:
        _err(str(e))
        return EXIT_FAILED
    print(asyncio.run(control.observe()))
    return EXIT_OK


# ---------------------------------------------------------------- doctor


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail | skip
    detail: str


async def check_platform(name: str) -> Check:
    try:
        from ..agent import build_platform

        plat = build_platform(name)
    except Exception as e:  # noqa: BLE001
        return Check("platform", "fail", f"{name}: {type(e).__name__}: {e}")
    try:
        await plat.start()
    except PermissionError as e:
        return Check("platform", "fail", f"{plat.name}: permission missing: {e}")
    except Exception as e:  # noqa: BLE001
        return Check("platform", "fail", f"{plat.name}: start failed: {type(e).__name__}: {e}")
    try:
        w, h = plat.screen_size()
        detail = f"{plat.name}: permissions OK, screen {w}x{h} pt"
    except Exception:  # noqa: BLE001
        detail = f"{plat.name}: permissions OK"
    finally:
        try:
            await plat.stop()
        except Exception as e:  # noqa: BLE001
            log.debug("platform stop failed: %s", e)
    return Check("platform", "ok", detail)


def check_planner(spec: str | None, env: dict[str, str] | None = None) -> Check:
    from ..decide.planners import PlannerConfigError, make_planner

    if not spec:
        return Check("planner", "warn", "TEZDIVE_PLANNER not set: only simple commands work (no model)")
    try:
        make_planner(spec, env=env)
    except PlannerConfigError as e:
        return Check("planner", "fail", str(e))
    return Check("planner", "ok", f"{spec}: the key is set")


def check_speech() -> Check:
    try:
        from ..hear.models import ready

        here = ready()
    except ImportError as e:
        return Check("speech", "fail", f"not installed: {e}")
    return Check("speech", "ok", "the speech model is on this Mac" if here else "the speech model comes with the first start")


def check_microphone() -> Check:
    try:
        import sounddevice  # type: ignore[import-not-found]
    except ImportError:
        return Check("microphone", "skip", "sounddevice is not installed (pip install 'tezdive[mac]')")
    except OSError as e:  # PortAudio missing
        return Check("microphone", "warn", f"audio library unavailable: {e}")
    try:
        dev = sounddevice.query_devices(kind="input")
    except Exception as e:  # noqa: BLE001 - PortAudioError and friends
        return Check("microphone", "warn", f"no input device: {e}")
    name = dev.get("name", "input device") if isinstance(dev, dict) else str(dev)
    return Check("microphone", "ok", f"{name} (macOS asks for microphone permission on first use)")


async def run_doctor(platform: str, planner: str | None) -> list[Check]:
    return [
        await check_platform(platform),
        check_planner(planner),
        check_microphone(),
        check_speech(),
    ]


def cmd_doctor(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    platform = args.platform or cfg.platform or "auto"
    planner = args.planner or cfg.planner
    checks = asyncio.run(run_doctor(platform, planner))
    if cfg.path:
        print(f"config: {cfg.path}")
    width = max(len(c.name) for c in checks)
    for c in checks:
        print(f"  {c.status:<4}  {c.name:<{width}}  {c.detail}")
    failed = [c for c in checks if c.status == "fail"]
    print("all good" if not failed else f"{len(failed)} problem{'s' if len(failed) > 1 else ''} found")
    return EXIT_FAILED if failed else EXIT_OK


def cmd_check_key(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    import getpass
    import json

    from . import check_key

    logging.disable(logging.CRITICAL)  # with -vv the HTTP libraries log headers, and so the key
    key = getpass.getpass("API key: ") if sys.stdin.isatty() else sys.stdin.readline()
    result = asyncio.run(check_key.check(key))
    print(json.dumps(result))
    return EXIT_OK if result["ok"] else EXIT_FAILED


# ---------------------------------------------------------------- live


def cmd_live(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    from ..decide.planners.base import PlannerConfigError
    from ..live.run import run_live

    kwargs = _agent_kwargs(args, cfg)
    if not kwargs["planner"]:
        _err("no planner: pass --planner or set TEZDIVE_PLANNER")
        return EXIT_USAGE
    os.environ["TEZDIVE_CAPTIONS"] = "1" if args.captions else "0"
    try:
        return asyncio.run(run_live(
            platform=str(kwargs["platform"]), planner=str(kwargs["planner"]),
            talker=args.talker or os.environ.get("TEZDIVE_TALKER"),
            latency_log=kwargs["latency_log"], overlay=not args.no_overlay,  # type: ignore[arg-type]
            start_on=not args.start_off, control=args.control,
        ))
    except PermissionError as e:
        _err(f"missing permission: {e}")
        return EXIT_USAGE
    except (PlannerConfigError, RuntimeError) as e:  # no key, no speech model: say so, in one line
        _err(str(e))
        return EXIT_USAGE


def cmd_overlay(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    from ..overlay.demo import run_demo

    return asyncio.run(run_demo())


def cmd_latency(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    if not os.path.exists(args.log):
        _err(f"no such file: {args.log}")
        return EXIT_USAGE
    from ..metrics.report import main as report

    return int(report([args.log, *args.rest]) or 0)


if __name__ == "__main__":
    sys.exit(main())
