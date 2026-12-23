"""The `tezdive` CLI and its configuration, with a fake `tezdive.agent` module."""

from __future__ import annotations

import sys
import types

import pytest
from fake_control import FakeControl

from tezdive.interface import cli
from tezdive.interface.config import ENV_KEYS, ConfigError, config_path, load_config
from tezdive.platforms.fake import FakePlatform


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for var in [*ENV_KEYS.values(), "TEZDIVE_CONFIG", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"]:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("TEZDIVE_CONFIG", str(tmp_path / "config.toml"))
    return tmp_path


@pytest.fixture
def agent(monkeypatch):
    """Install a fake tezdive.agent whose build_agent returns a FakeControl."""
    state = types.SimpleNamespace(kwargs=None, control=FakeControl())

    def build_agent(platform="auto", planner=None, voice=False, latency_log=None):
        state.kwargs = {"platform": platform, "planner": planner, "voice": voice, "latency_log": latency_log}
        return state.control

    mod = types.ModuleType("tezdive.agent")
    mod.build_agent = build_agent
    monkeypatch.setitem(sys.modules, "tezdive.agent", mod)
    return state


# ---------------------------------------------------------------- run


def test_run_done(agent, capsys, monkeypatch):
    monkeypatch.setenv("TEZDIVE_PLATFORM", "fake")
    code = cli.main(["run", "open Notes", "--planner", "openai:gpt-4.1"])
    assert code == 0
    assert "did: open Notes" in capsys.readouterr().out
    assert agent.kwargs == {"platform": "fake", "planner": "openai:gpt-4.1", "voice": False, "latency_log": None}


def test_run_uses_config_file(agent, clean_env):
    (clean_env / "config.toml").write_text('planner = "anthropic:claude-x"\nlatency_log = "/tmp/l.jsonl"\n')
    assert cli.main(["run", "x", "--platform", "fake"]) == 0
    assert agent.kwargs["planner"] == "anthropic:claude-x"
    assert agent.kwargs["latency_log"] == "/tmp/l.jsonl"


def test_run_failed_and_usage(agent, capsys):
    agent.control.script = lambda text: ("failed", "no such app")
    assert cli.main(["run", "open Nope"]) == cli.EXIT_FAILED
    assert "no such app" in capsys.readouterr().err
    assert cli.main(["run"]) == cli.EXIT_USAGE


def test_run_needs_input_non_interactive_stops(agent, capsys):
    agent.control.script = lambda text: ("needs_input", "Delete 3 files?")
    assert cli.main(["run", "clean up"]) == cli.EXIT_NEEDS_INPUT
    assert "Delete 3 files?" in capsys.readouterr().err
    assert agent.control.stopped == ["t1"]


async def test_run_task_answers_question():
    fc = FakeControl(lambda text: ("needs_input", "Send it?"))
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return "yes"

    out = types.SimpleNamespace(lines=[], write=lambda s: out.lines.append(s), flush=lambda: None)
    code = await cli.run_task(fc, "send", ask=ask, poll_s=0.01, out=out)
    assert code == 0 and fc.steered == ["yes"] and "Send it?" in asked[0]
    assert "answered: yes" in "".join(out.lines)


async def test_run_task_reports_progress_until_done():
    fc = FakeControl(lambda text: ("running", ""))
    import asyncio

    asyncio.get_running_loop().call_later(0.05, fc.finish, "t1", "done", "all set")
    out = types.SimpleNamespace(lines=[], write=lambda s: out.lines.append(s), flush=lambda: None)
    assert await cli.run_task(fc, "x", poll_s=0.01, out=out) == 0
    assert "all set" in "".join(out.lines)


def test_missing_orchestrator(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "tezdive.agent", None)  # import fails
    assert cli.main(["run", "x"]) == cli.EXIT_FAILED
    assert "tezdive.agent.build_agent" in capsys.readouterr().err


def test_build_agent_permission_error(monkeypatch, capsys):
    mod = types.ModuleType("tezdive.agent")

    def build_agent(**kw):
        raise PermissionError("Accessibility")

    mod.build_agent = build_agent
    monkeypatch.setitem(sys.modules, "tezdive.agent", mod)
    assert cli.main(["observe"]) == cli.EXIT_FAILED
    assert "missing permission: Accessibility" in capsys.readouterr().err


def test_observe(agent, capsys):
    assert cli.main(["observe"]) == 0
    assert "#e3 button 'Save'" in capsys.readouterr().out


# ---------------------------------------------------------------- mcp


def test_mcp_builds_lazily_and_serves(agent, monkeypatch):
    pytest.importorskip("mcp")
    from tezdive.interface import mcp_server

    seen = {}

    async def fake_serve(server, *, http_port=None, host="127.0.0.1"):
        seen.update(server=server, http_port=http_port, host=host)
        assert agent.kwargs is None  # the agent is not built until a tool needs it
        assert await server.tezdive_tools.observe() == agent.control.screen

    monkeypatch.setattr(mcp_server, "serve", fake_serve)
    assert cli.main(["mcp", "--http", "8123", "--planner", "p:q"]) == 0
    assert seen["http_port"] == 8123 and seen["host"] == "127.0.0.1"
    assert agent.kwargs["planner"] == "p:q"


# ---------------------------------------------------------------- doctor


def test_doctor_reports(monkeypatch, capsys):
    fake_sd = types.ModuleType("sounddevice")
    fake_sd.query_devices = lambda kind=None: {"name": "Test Mic"}
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    code = cli.main(["doctor", "--platform", "fake", "--planner", "anthropic:claude-x"])
    out = capsys.readouterr().out
    assert code == cli.EXIT_FAILED  # no ANTHROPIC_API_KEY
    assert "set ANTHROPIC_API_KEY" in out
    assert "fake: permissions OK, screen 800x600 pt" in out
    assert "Test Mic" in out
    assert "TEZDIVE_DEXTER_URL not set" in out

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert cli.main(["doctor", "--platform", "fake", "--planner", "anthropic:claude-x"]) == 0
    out = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY is set" in out and "sk-test" not in out


def test_doctor_platform_permission_failure(monkeypatch):
    class NoPerm(FakePlatform):
        async def start(self):
            raise PermissionError("Screen Recording is off for Terminal")

    monkeypatch.setattr(cli, "load_platform", lambda name: NoPerm())
    import asyncio

    check = asyncio.run(cli.check_platform("macos"))
    assert check.status == "fail" and "Screen Recording" in check.detail


def test_planner_checks():
    assert cli.check_planner(None, {}).status == "warn"
    assert cli.check_planner("ollama:llama3", {}).status == "ok"
    assert cli.check_planner("gemini:2.5", {"GOOGLE_API_KEY": "x"}).status == "ok"
    assert cli.check_planner("mystery:model", {}).status == "warn"


async def test_dexter_check_unreachable_and_skipped():
    assert (await cli.check_dexter(None, None)).status == "skip"
    c = await cli.check_dexter("ws://127.0.0.1:9/ws", None)
    assert c.status == "fail" and "cannot reach" in c.detail


def test_microphone_missing_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    assert cli.check_microphone().status == "skip"


def test_load_platform():
    assert isinstance(cli.load_platform("fake"), FakePlatform)
    assert cli.resolve_platform("linux") == "linux"


# ---------------------------------------------------------------- latency


def test_latency_missing_report(monkeypatch, tmp_path, capsys):
    log = tmp_path / "l.jsonl"
    log.write_text("")
    monkeypatch.setitem(sys.modules, "tezdive.metrics.report", None)
    assert cli.main(["latency", str(log)]) == cli.EXIT_USAGE
    assert "not available" in capsys.readouterr().err
    assert cli.main(["latency", str(tmp_path / "missing.jsonl")]) == cli.EXIT_USAGE


def test_latency_delegates(monkeypatch, tmp_path):
    log = tmp_path / "l.jsonl"
    log.write_text("{}\n")
    mod = types.ModuleType("tezdive.metrics.report")
    seen = []
    mod.main = lambda argv: seen.append(argv) or 0
    monkeypatch.setitem(sys.modules, "tezdive.metrics.report", mod)
    assert cli.main(["latency", str(log)]) == 0
    assert seen == [[str(log)]]


# ---------------------------------------------------------------- config


def test_config_precedence_and_export(clean_env, monkeypatch):
    path = clean_env / "config.toml"
    path.write_text('planner = "file:p"\ndexter_url = "ws://gpu:8765/ws"\nbogus = 1\n')
    env = {"TEZDIVE_CONFIG": str(path), "TEZDIVE_PLANNER": "env:p"}
    cfg = load_config(env)
    assert cfg.planner == "env:p" and cfg.sources["planner"] == "env"
    assert cfg.dexter_url == "ws://gpu:8765/ws" and cfg.sources["dexter_url"] == "file"
    assert cfg.platform == "auto" and cfg.path == path
    cfg.apply_to_env(env)
    assert env["TEZDIVE_PLANNER"] == "env:p"  # not overridden
    assert env["TEZDIVE_DEXTER_URL"] == "ws://gpu:8765/ws"


def test_config_errors_and_paths(clean_env):
    (clean_env / "config.toml").write_text('platform = "windows"\n')
    with pytest.raises(ConfigError):
        load_config({"TEZDIVE_CONFIG": str(clean_env / "config.toml")})
    (clean_env / "config.toml").write_text("not = [toml")
    with pytest.raises(ConfigError):
        load_config({"TEZDIVE_CONFIG": str(clean_env / "config.toml")})
    assert str(config_path({"XDG_CONFIG_HOME": "/x"})) == "/x/tezdive/config.toml"


def test_bad_config_file_exits_cleanly(clean_env, capsys):
    (clean_env / "config.toml").write_text('platform = "windows"\n')
    assert cli.main(["doctor"]) == cli.EXIT_USAGE
    assert "config error" in capsys.readouterr().err


def test_live_without_a_key_ends_with_one_line(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("ANTHROPIC_API_KEY", "SONIOX_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    code = cli.main(["live", "--start-off", "--no-overlay", "--planner", "anthropic:claude-sonnet-5-5"])
    err = capsys.readouterr().err
    assert code == cli.EXIT_USAGE and len(err.strip().splitlines()) == 1 and "ANTHROPIC_API_KEY" in err


async def test_mcp_starts_without_a_planner_key(monkeypatch):
    """A configured planner with no key does not stop `tezdive mcp`: the eyes-and-hands tools
    need none, and do_task says what is missing."""
    from tezdive.interface.mcp_server import TezDiveTools

    monkeypatch.setenv("TEZDIVE_PLANNER", "anthropic:claude-sonnet-5-5")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("TEZDIVE_CHATGPT_TOKEN", raising=False)
    with pytest.raises(cli.AgentUnavailable):
        cli.make_agent(platform="fake", planner=None, voice=False, latency_log=None)
    agent = cli.make_mcp_agent(platform="fake", planner=None, voice=False, latency_log=None)
    assert agent.planner is None and "ANTHROPIC_API_KEY" in agent.planner_problem
    d = await TezDiveTools(agent).do_task("open Notes")
    assert d["state"] == "unavailable"
    assert "needs TezDive's own planner" in d["message"] and "act(" in d["message"]
    assert "ANTHROPIC_API_KEY" in d["message"]
    await agent.close()


async def test_mcp_with_no_planner_at_all(monkeypatch):
    monkeypatch.delenv("TEZDIVE_PLANNER", raising=False)
    monkeypatch.delenv("TEZDIVE_CHATGPT_TOKEN", raising=False)
    agent = cli.make_mcp_agent(platform="fake", planner=None, voice=False, latency_log=None)
    assert agent.planner is None and not getattr(agent, "planner_problem", "")
    await agent.close()


def test_other_build_failures_are_not_hidden(monkeypatch):
    def broken(**kw):
        raise cli.AgentUnavailable("missing permission: Accessibility")

    monkeypatch.setattr(cli, "make_agent", broken)
    with pytest.raises(cli.AgentUnavailable, match="Accessibility"):
        cli.make_mcp_agent(platform="fake")
