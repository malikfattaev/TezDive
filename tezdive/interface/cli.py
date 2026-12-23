"""The `tezdive` command line (OS-17).

    tezdive run "<instruction>" [--planner SPEC] [--platform auto|macos|linux|fake] [--voice]
    tezdive mcp [--http PORT] [--overlay] # MCP server for coding agents (stdio; no planner key needed)
    tezdive observe                       # print the screen as the planner sees it
    tezdive doctor                        # check permissions, keys, Dexter server, microphone
    tezdive check-key <provider>          # does the API key given on stdin work? (one JSON line)
    tezdive check-key claude-code[:model] # is Claude Code installed and signed in? (no key)
                                         # provider: anthropic, openai, ... or plugin:<id>
    tezdive providers [--json]            # provider plugins: id, title, sign-in, format, valid?
    tezdive latency <log.jsonl>           # p50/p95 per layer (tezdive.metrics.report)

Configuration: environment variables and ~/.config/tezdive/config.toml (see
tezdive/interface/config.py and docs/mcp-setup.md). The real agent comes from
`tezdive.agent.build_agent`, imported lazily so this module works without it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib
import inspect
import logging
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ..core.interfaces import AgentControl, TaskOutcome
from .check_key import PROVIDERS
from .config import PLATFORMS, ConfigError, TezDiveConfig, load_config
from .control import AgentUnavailable, LazyControl, import_build_agent

log = logging.getLogger("tezdive.cli")

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_NEEDS_INPUT, EXIT_INTERRUPTED = 0, 1, 2, 3, 130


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
    run.add_argument("--voice", action="store_true", help="also listen to the microphone (keeps running until Ctrl-C)")
    run.set_defaults(func=cmd_run)

    mcp = sub.add_parser("mcp", help="run the MCP server for coding agents (stdio unless --http)")
    mcp.add_argument("--http", type=int, metavar="PORT", help="serve streamable HTTP on PORT (path /mcp) instead of stdio")
    mcp.add_argument("--host", default="127.0.0.1", help="HTTP bind address (default 127.0.0.1; keep it local)")
    agent_opts(mcp)
    mcp.set_defaults(func=cmd_mcp)

    obs = sub.add_parser("observe", help="print the current screen as compact accessibility text")
    agent_opts(obs)
    obs.set_defaults(func=cmd_observe)

    doc = sub.add_parser("doctor", help="check permissions, planner keys, Dexter server and microphone")
    doc.add_argument("--planner", help="planner spec to check (env TEZDIVE_PLANNER)")
    doc.add_argument("--platform", choices=PLATFORMS, help="OS backend to check (env TEZDIVE_PLATFORM)")
    doc.set_defaults(func=cmd_doctor)

    ck = sub.add_parser("check-key", help="read an API key from stdin and say, as JSON, whether it works")
    ck.add_argument("provider", type=_key_provider, metavar="PROVIDER",
                    help=f"one of {', '.join(PROVIDERS)} (claude-code:<model> too), or plugin:<id> for a provider plugin")
    ck.set_defaults(func=cmd_check_key)

    prov = sub.add_parser("providers", help="list the provider plugins (docs/providers/README.md)")
    prov.add_argument("--json", action="store_true", help="one JSON object, for the app")
    prov.set_defaults(func=cmd_providers)

    live = sub.add_parser("live", help="live mode: talk to it while it works (hotkey: double-tap Right Option)")
    agent_opts(live)
    live.add_argument("--talker", help="fast model that handles what you say mid-task "
                      "(env TEZDIVE_TALKER; default: the planner)")
    live.add_argument("--whisper", help="speech model name (env TEZDIVE_WHISPER_MODEL, default base.en)")
    live.add_argument("--stt", choices=["auto", "soniox", "apple", "whisper"], default="auto",
                      help="speech-to-text: Apple's recogniser (macOS 26, on this Mac), Soniox streaming "
                           "(cloud, needs SONIOX_API_KEY) or local Whisper; auto takes the first of these "
                           "that is available")
    live.add_argument("--start-off", action="store_true", help="start with the microphone off")
    live.add_argument("--control", action="store_true",
                      help="for the menu-bar app: commands on stdin (toggle, quit), JSON state on stdout")
    live.add_argument("--no-overlay", action="store_true", help="no on-screen pointer and caption")
    live.add_argument("--captions", action="store_true",
                      help="show what it heard and each step on screen (for demos and teaching); "
                           "confirmations, questions and failures are always shown")
    live.add_argument("--voice", choices=["off", "minicpm", "system"], default="off",
                      help="speak replies aloud: the live model's voice or the macOS voice (default off)")
    live.add_argument("--eyes", action="store_true",
                      help="run the live screen watcher (MiniCPM-o; about 8 GB of memory)")
    live.set_defaults(func=cmd_live)

    ovl = sub.add_parser("overlay", help="show the on-screen overlay by itself (a scripted demo)")
    ovl.add_argument("--demo", action="store_true", help="play a short scripted sequence and exit")
    ovl.set_defaults(func=cmd_overlay)

    lb = sub.add_parser("live-bench", add_help=False,
                        help="measure the live model on this machine (see docs/notes/live.md)")
    lb.add_argument("rest", nargs=argparse.REMAINDER)
    lb.set_defaults(func=cmd_live_bench)

    ev = sub.add_parser("eval", help="run the task suite: success rate and seconds per task")
    agent_opts(ev)
    ev.add_argument("--only", help="comma-separated words; run tasks whose id contains one of them")
    ev.add_argument("--repeat", type=int, default=1, help="runs per task (default 1)")
    ev.add_argument("--timeout", type=float, default=120.0, help="seconds allowed per run (default 120)")
    ev.add_argument("--out", help="append one JSON line per run to this file")
    ev.add_argument("--traces", metavar="DIR", help="keep each run's planner trace in DIR (contains screen text)")
    ev.add_argument("--list", action="store_true", help="list the tasks and exit")
    ev.set_defaults(func=cmd_eval)

    lat = sub.add_parser("latency", help="summarise a latency log (p50/p95 per layer)")
    lat.add_argument("log", help="path of a latency log (JSONL)")
    lat.add_argument("rest", nargs=argparse.REMAINDER, help="extra arguments for the report")
    lat.set_defaults(func=cmd_latency)
    return p


def _key_provider(value: str) -> str:
    if value in PROVIDERS or (value.startswith(("plugin:", "claude-code:")) and value.partition(":")[2].strip()):
        return value
    raise argparse.ArgumentTypeError(f"{value!r}: use one of {', '.join(PROVIDERS)} or plugin:<id>")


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


def _agent_kwargs(args: argparse.Namespace, cfg: TezDiveConfig, *, voice: bool = False) -> dict[str, object]:
    return {
        "platform": getattr(args, "platform", None) or cfg.platform or "auto",
        "planner": getattr(args, "planner", None) or cfg.planner,
        "voice": voice,
        "latency_log": getattr(args, "latency_log", None) or cfg.latency_log,
    }


def make_agent(**kwargs: object) -> AgentControl:
    """`tezdive.agent.build_agent(**kwargs)`; raises AgentUnavailable with a clear message."""
    build_agent = import_build_agent()
    try:
        return build_agent(**kwargs)
    except PermissionError as e:
        raise AgentUnavailable(f"missing permission: {e}. Run `tezdive doctor` for details.") from e
    except AgentUnavailable:
        raise
    except Exception as e:
        raise AgentUnavailable(f"could not start the TezDive agent: {type(e).__name__}: {e}") from e


# ---------------------------------------------------------------- run


def cmd_run(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    if not args.instruction and not args.voice:
        _err('say what to do: tezdive run "open Notes and start a new note" (or use --voice)')
        return EXIT_USAGE
    try:
        control = make_agent(**_agent_kwargs(args, cfg, voice=args.voice))
    except AgentUnavailable as e:
        _err(str(e))
        return EXIT_FAILED
    return asyncio.run(run_task(control, args.instruction, voice=args.voice))


async def run_task(
    control: AgentControl,
    instruction: str | None,
    *,
    voice: bool = False,
    ask: Callable[[str], str] | None = None,
    poll_s: float = 1.0,
    out=None,
) -> int:
    """Run one task, printing progress; answer needs_input on an interactive terminal."""
    out = out or sys.stdout
    if ask is None and sys.stdin.isatty():
        ask = input
    code = EXIT_OK
    task_id: str | None = None
    try:
        if instruction:
            task_id = await control.start_task(instruction)
            code = await _follow(control, task_id, ask, poll_s, out)
        if voice:
            print("Listening. Speak a task; Ctrl-C to quit.", file=out, flush=True)
            await asyncio.Event().wait()
    except asyncio.CancelledError:  # Ctrl-C under asyncio.run
        await control.stop(task_id)
        raise
    return code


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


# ---------------------------------------------------------------- mcp


def cmd_mcp(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    try:
        from .mcp_server import build_server, serve
    except ImportError as e:
        _err(str(e))
        return EXIT_FAILED
    kwargs = _agent_kwargs(args, cfg)
    control = LazyControl(lambda: make_mcp_agent(**kwargs))
    try:
        server = build_server(control)
    except ImportError as e:
        _err(f"{e} (pip install 'tezdive-agent[mcp]')")
        return EXIT_FAILED
    if args.http is not None:
        _err(f"MCP server on http://{args.host}:{args.http}/mcp")
    asyncio.run(serve(server, http_port=args.http, host=args.host))
    return EXIT_OK


def make_mcp_agent(**kwargs: object) -> AgentControl:
    """The agent for `tezdive mcp`. It starts without a planner key: the eyes-and-hands tools
    need none (a coding agent such as Claude Code plans). When the configured planner cannot
    start (no key), it is built without one and do_task says why."""
    try:
        return make_agent(**kwargs)
    except AgentUnavailable as e:
        if not _planner_trouble(e):
            raise
        agent = make_agent(**{**kwargs, "planner": "none"})
        with contextlib.suppress(Exception):
            agent.planner_problem = str(e.__cause__ or e)  # type: ignore[attr-defined]
        log.info("MCP without a planner: %s", e)
        return agent


def _planner_trouble(e: BaseException) -> bool:
    try:
        from ..decide.planners.base import PlannerConfigError
    except ImportError:
        return False
    seen: BaseException | None = e
    while seen is not None:
        if isinstance(seen, PlannerConfigError):
            return True
        seen = seen.__cause__
    return False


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


PLANNER_KEYS: dict[str, tuple[str, ...]] = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "claude": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "gpt": ("OPENAI_API_KEY",),
    "azure": ("AZURE_OPENAI_API_KEY",),
    "google": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "groq": ("GROQ_API_KEY",),
    "chatgpt": ("TEZDIVE_CHATGPT_TOKEN",),
    "claude-code": (),
    "ollama": (),
    "local": (),
    "fake": (),
}


def resolve_platform(name: str) -> str:
    if name != "auto":
        return name
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    raise RuntimeError(f"no TezDive backend for {sys.platform} yet (macOS and Linux only)")


def load_platform(name: str):
    """Instantiate an OS backend by name without knowing its class name."""
    from ..core.platform import Platform

    name = resolve_platform(name)
    if name == "fake":
        from ..platforms.fake import FakePlatform

        return FakePlatform()
    try:
        agent = importlib.import_module("tezdive.agent")
    except ImportError:
        agent = None
    for factory in ("build_platform", "_make_platform"):  # the orchestrator's own mapping
        if agent is not None and callable(getattr(agent, factory, None)):
            return getattr(agent, factory)(name)
    mod = importlib.import_module(f"tezdive.platforms.{name}")
    for factory in ("create_platform", "build_platform", "get_platform"):
        if callable(getattr(mod, factory, None)):
            return getattr(mod, factory)()
    classes = [
        obj for obj in vars(mod).values()
        if inspect.isclass(obj) and issubclass(obj, Platform) and obj is not Platform and not inspect.isabstract(obj)
    ]
    if len(classes) != 1:
        raise RuntimeError(f"cannot find the backend class in tezdive.platforms.{name}")
    return classes[0]()


async def check_platform(name: str) -> Check:
    try:
        plat = load_platform(name)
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
    env = dict(os.environ) if env is None else env
    if not spec:
        return Check("planner", "warn", "TEZDIVE_PLANNER not set: only simple commands work (no model)")
    provider = spec.split(":", 1)[0].strip().lower()
    if provider == "plugin":
        from ..decide.planners import parse_planner_spec
        from ..decide.planners.base import PlannerConfigError

        try:
            s = parse_planner_spec(spec, env)
        except PlannerConfigError as e:
            return Check("planner", "fail", str(e))
        return Check("planner", "ok", f"{spec}: plugin ready, model {s.model or '(chosen by the plugin)'}")
    if provider in ("claude-code", "claudecode", "claude_code"):
        from ..decide.planners.claude_code import NOT_INSTALLED, find_claude

        found = find_claude(env)
        if not found:
            return Check("planner", "fail", NOT_INSTALLED)
        return Check("planner", "ok", f"{spec}: Claude Code at {found} (your Claude plan; "
                     "`tezdive check-key claude-code` checks the sign-in)")
    if provider not in PLANNER_KEYS:
        return Check("planner", "warn", f"{spec}: unknown provider {provider!r}, cannot check its key")
    keys = PLANNER_KEYS[provider]
    if not keys:
        return Check("planner", "ok", f"{spec}: no API key needed")
    present = [k for k in keys if env.get(k)]
    if present:
        return Check("planner", "ok", f"{spec}: {present[0]} is set")
    return Check("planner", "fail", f"{spec}: set {' or '.join(keys)}")


async def check_dexter(url: str | None, key: str | None) -> Check:
    if not url:
        return Check("dexter", "skip", "TEZDIVE_DEXTER_URL not set: pointer model (Dexter-1) disabled")
    from ..pointer import DexterError, DexterPointer

    p = DexterPointer(url, api_key=key, reconnect_attempts=1, connect_timeout_s=5.0, reply_timeout_s=5.0)
    try:
        sc = await p.check()
        return Check("dexter", "ok", f"{url}: {sc.model or 'model'} at {sc.control_hz} Hz, protocol {sc.protocol_version}")
    except DexterError as e:
        return Check("dexter", "fail", f"{url}: {e}")
    except Exception as e:  # noqa: BLE001
        return Check("dexter", "fail", f"{url}: {type(e).__name__}: {e}")
    finally:
        await p.close()


def check_microphone() -> Check:
    try:
        import sounddevice  # type: ignore[import-not-found]
    except ImportError:
        return Check("microphone", "skip", "voice extra not installed (pip install 'tezdive-agent[hear]')")
    except OSError as e:  # PortAudio missing
        return Check("microphone", "warn", f"audio library unavailable: {e}")
    try:
        dev = sounddevice.query_devices(kind="input")
    except Exception as e:  # noqa: BLE001 - PortAudioError and friends
        return Check("microphone", "warn", f"no input device: {e}")
    name = dev.get("name", "input device") if isinstance(dev, dict) else str(dev)
    return Check("microphone", "ok", f"{name} (macOS asks for microphone permission on first use)")


def check_mcp_sdk() -> Check:
    try:
        from importlib.metadata import version

        return Check("mcp sdk", "ok", f"mcp {version('mcp')} installed")
    except Exception:  # noqa: BLE001
        return Check("mcp sdk", "warn", "not installed: `tezdive mcp` needs pip install 'tezdive-agent[mcp]'")


async def run_doctor(platform: str, planner: str | None, dexter_url: str | None, dexter_key: str | None) -> list[Check]:
    return [
        await check_platform(platform),
        check_planner(planner),
        await check_dexter(dexter_url, dexter_key),
        check_microphone(),
        check_mcp_sdk(),
    ]


def cmd_doctor(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    platform = args.platform or cfg.platform or "auto"
    planner = args.planner or cfg.planner
    checks = asyncio.run(run_doctor(platform, planner, cfg.dexter_url, cfg.dexter_key))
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
    if args.provider.startswith("claude-code"):
        key = ""  # Claude Code signs itself in: nothing to read
    else:
        key = getpass.getpass(f"{args.provider} key: ") if sys.stdin.isatty() else sys.stdin.readline()
    result = asyncio.run(check_key.check(args.provider, key))
    print(json.dumps(result))
    return EXIT_OK if result["ok"] else EXIT_FAILED


def cmd_providers(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    import json

    from ..decide.planners import plugins

    root = plugins.providers_dir()
    entries = plugins.discover()
    if args.json:
        out = [{"id": e.id, "folder": str(e.folder), "valid": e.plugin is not None, "error": e.error,
                **(e.plugin.summary() if e.plugin else {})} for e in entries]
        print(json.dumps({"dir": str(root), "providers": out}))
        return EXIT_OK
    if not entries:
        print(f"no provider plugins in {root} (how to write one: docs/providers/README.md)")
        return EXIT_OK
    print(f"provider plugins in {root}")
    rows = [(e.id, e.plugin.title, e.plugin.auth.kind, e.plugin.planner.format,
             "ok" + (" (experimental)" if e.plugin.experimental else ""))
            if e.plugin else (e.id, "-", "-", "-", f"invalid: {e.error}") for e in entries]
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        print("  " + "  ".join(c.ljust(w) for c, w in zip(r[:4], widths, strict=True)) + "  " + r[4])
    return EXIT_OK


# ---------------------------------------------------------------- latency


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
            whisper=args.whisper or os.environ.get("TEZDIVE_WHISPER_MODEL", "base.en"),
            latency_log=kwargs["latency_log"], overlay=not args.no_overlay,  # type: ignore[arg-type]
            start_on=not args.start_off, voice=args.voice, eyes=args.eyes, control=args.control,
            stt=args.stt,
        ))
    except PermissionError as e:
        _err(f"missing permission: {e}")
        return EXIT_USAGE
    except (PlannerConfigError, RuntimeError) as e:  # no key, no recogniser: say so, in one line
        _err(str(e))
        return EXIT_USAGE


def cmd_overlay(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    from ..overlay.demo import run_demo

    return asyncio.run(run_demo())


def cmd_live_bench(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    from ..live import bench

    return bench.main(args.rest)


def cmd_eval(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    from ..evals import run as eval_run
    from ..evals.mac_tasks import select

    if args.list:
        for t in select(args.only):
            print(f"{t.id:22} {t.instruction}")
        return 0
    planner = args.planner or cfg.planner
    if not planner:
        _err("no planner: pass --planner or set TEZDIVE_PLANNER")
        return EXIT_USAGE
    try:
        return eval_run.main(
            planner, only=args.only, repeat=args.repeat, timeout_s=args.timeout, out=args.out,
            platform=args.platform or cfg.platform or "auto", trace_dir=args.traces,
        )
    except (ValueError, PermissionError) as e:
        _err(str(e))
        return EXIT_USAGE


def cmd_latency(args: argparse.Namespace, cfg: TezDiveConfig) -> int:
    if not os.path.exists(args.log):
        _err(f"no such file: {args.log}")
        return EXIT_USAGE
    try:
        report = importlib.import_module("tezdive.metrics.report")
    except ImportError:
        _err("the latency report (tezdive.metrics.report) is not available in this install")
        return EXIT_USAGE
    fn = getattr(report, "main", None)
    if callable(fn):
        result = fn([args.log, *args.rest])
        return int(result or 0)
    for name in ("report_file", "format_report"):
        fn = getattr(report, name, None)
        if callable(fn):
            out = fn(args.log)
            if out is not None:
                print(out)
            return EXIT_OK
    _err("tezdive.metrics.report has no main(argv) or report_file(path) entry point")
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
