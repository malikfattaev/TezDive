"""The Claude Code planner against a fake `claude` (tests/decide/fake_claude.py): streaming over
one long-lived process, screenshots, usage, the process dying, cut-off answers, a missing program,
and `tezdive check-key claude-code`. Nothing here runs the real Claude Code."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path

import pytest

from tezdive.core.interfaces import ChatMessage
from tezdive.decide.planners import make_planner
from tezdive.decide.planners.claude_code import (
    LIMIT,
    NOT_INSTALLED,
    NOT_SIGNED_IN,
    ClaudeCodeError,
    ClaudeCodePlanner,
    find_claude,
)
from tezdive.interface import check_key, cli

FAKE = Path(__file__).with_name("fake_claude.py")
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
SYSTEM = ChatMessage("system", "You are TezDive.")


@pytest.fixture
def fake(tmp_path):
    """A `claude` program in tmp_path, its log, and the env that selects it. Planners are made
    without the spare process (its start is not in step with the test) unless `spare=True`."""
    binary = tmp_path / "claude"
    binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    binary.chmod(0o755)
    logfile = tmp_path / "log.jsonl"

    def make(mode: str = "ok", **kw) -> ClaudeCodePlanner:
        env = {"PATH": "/usr/bin:/bin", "TEZDIVE_CLAUDE_BIN": str(binary), "FAKE_CLAUDE_MODE": mode,
               "FAKE_CLAUDE_LOG": str(logfile), "FAKE_CLAUDE_STATE": str(tmp_path / "died"),
               "ANTHROPIC_API_KEY": "sk-ant-not-for-claude-code"}
        kw.setdefault("spare", False)
        p = ClaudeCodePlanner(kw.pop("model", "sonnet"), env=env, workdir=str(tmp_path / "work"), **kw)
        made.append(p)
        return p

    def log() -> list[dict]:
        return [json.loads(line) for line in logfile.read_text().splitlines()] if logfile.exists() else []

    made: list[ClaudeCodePlanner] = []
    (tmp_path / "work").mkdir()
    make.log = log  # type: ignore[attr-defined]
    make.binary = binary  # type: ignore[attr-defined]
    yield make
    for p in made:
        p.close()  # (a failed test must not leave processes behind)


async def collect(planner, messages) -> str:
    return "".join([c async for c in planner.stream(messages)])


def starts(log: list[dict]) -> list[dict]:
    return [e for e in log if "argv" in e]


def users(log: list[dict]) -> list[dict]:
    return [e for e in log if e.get("type") == "user"]


async def test_streams_turns_over_one_process_sending_only_what_is_new(fake):
    p = fake()
    conv = [SYSTEM, ChatMessage("user", "open notes please")]
    chunks = [c async for c in p.stream(conv)]
    assert len(chunks) > 1 and "".join(chunks) == 'say "turn 1: 0 images: open notes please"\n'
    conv += [ChatMessage("assistant", "say ok"), ChatMessage("user", "now close it")]
    assert await collect(p, conv) == 'say "turn 2: 0 images: now close it"\n'
    log = fake.log()
    assert len(starts(log)) == 1  # one long-lived process
    argv = starts(log)[0]["argv"]
    for flag in ("-p", "--include-partial-messages", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in argv
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--tools") + 1] == "" and argv[argv.index("--setting-sources") + 1] == ""
    assert argv[argv.index("--effort") + 1] == "low"
    assert "--system-prompt-file" in argv  # the help text says the file form exists
    assert not starts(log)[0]["has_api_key"]  # Claude Code uses its own sign-in, not TezDive's key
    second = users(log)[1]["message"]["content"]
    assert [b["text"] for b in second] == ["now close it"]  # not the whole history again
    assert p.resolved_model == "claude-sonnet-5-5"
    await p.aclose()


async def test_screenshots_go_as_base64_image_blocks(fake):
    p = fake()
    assert "1 images" in await collect(p, [SYSTEM, ChatMessage("user", "what is this", [PNG])])
    block = users(fake.log())[0]["message"]["content"][1]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/png"
    assert block["source"]["type"] == "base64" and block["source"]["data"]
    await p.aclose()


async def test_usage_comes_from_the_result_event(fake):
    p = fake()
    await collect(p, [SYSTEM, ChatMessage("user", "hi")])
    assert p.last_usage == {"input": 3, "cache_read": 4000, "cache_write": 50, "output": 12}
    await p.aclose()


async def test_a_history_that_does_not_continue_starts_a_new_process_with_all_of_it(fake):
    p = fake()
    await collect(p, [SYSTEM, ChatMessage("user", "first task")])
    trimmed = [SYSTEM, ChatMessage("user", "second task")]  # e.g. a new conversation
    await collect(p, trimmed + [ChatMessage("assistant", "say a"), ChatMessage("user", "and more")])
    log = fake.log()
    assert len(starts(log)) == 2
    texts = [b["text"] for b in users(log)[1]["message"]["content"] if b["type"] == "text"]
    assert any("Earlier in this conversation" in t for t in texts)
    assert "You wrote:\nsay a" in texts and texts[-1] == "and more"
    await p.aclose()


async def test_another_system_prompt_gets_its_own_process(fake):
    p = fake()
    await collect(p, [SYSTEM, ChatMessage("user", "a")])
    await collect(p, [ChatMessage("system", "You are the talker."), ChatMessage("user", "b")])
    await collect(p, [SYSTEM, ChatMessage("user", "a"), ChatMessage("assistant", "x"), ChatMessage("user", "c")])
    assert len(starts(fake.log())) == 2
    await p.aclose()


async def test_process_death_before_any_text_restarts_once(fake):
    p = fake("die-once")
    assert "turn 1" in await collect(p, [SYSTEM, ChatMessage("user", "hello")])
    assert len(starts(fake.log())) == 2
    await p.aclose()


async def test_process_that_keeps_dying_is_a_plain_error(fake):
    p = fake("die-always")
    with pytest.raises(ClaudeCodeError, match="stopped while answering"):
        await collect(p, [SYSTEM, ChatMessage("user", "hello")])
    assert len(starts(fake.log())) == 2  # one restart, no more
    await p.aclose()


async def test_death_after_text_is_not_retried(fake):
    p = fake("die-mid")
    got: list[str] = []
    with pytest.raises(ClaudeCodeError, match="stopped while answering"):
        async for c in p.stream([SYSTEM, ChatMessage("user", "hello")]):
            got.append(c)
    assert "".join(got) == 'say "half' and len(starts(fake.log())) == 1
    await p.aclose()


async def test_a_cut_off_answer_is_interrupted_and_the_process_kept(fake):
    p = fake("slow")
    conv = [SYSTEM, ChatMessage("user", "count")]
    agen = p.stream(conv)
    got = [await agen.__anext__() for _ in range(3)]
    await agen.aclose()
    assert got == ["0\n", "1\n", "2\n"]
    # The next turn waits for the interrupted one to finish, then continues the same process.
    conv += [ChatMessage("assistant", "0\n1\n2"), ChatMessage("user", "go on")]
    agen = p.stream(conv)
    assert await agen.__anext__() == "0\n"
    await agen.aclose()
    assert any(e.get("type") == "control_request" and e["request"]["subtype"] == "interrupt"
               for e in fake.log())
    assert len(starts(fake.log())) == 1
    assert users(fake.log())[1]["message"]["content"][0]["text"] == "go on"
    await p.aclose()


async def until(cond, s: float = 5.0) -> None:
    for _ in range(int(s / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition never came true")


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_a_spare_process_waits_and_a_conversation_that_does_not_continue_takes_it(fake):
    p = fake(spare=True)
    await collect(p, [SYSTEM, ChatMessage("user", "first task")])
    await until(lambda: len(starts(fake.log())) == 2)  # started after the turn, and idle
    first, spare = starts(fake.log())
    assert len(users(fake.log())) == 1
    same = [a for a in first["argv"] if not a.endswith(".txt")]
    assert [a for a in spare["argv"] if not a.endswith(".txt")] == same  # same flags
    system_file = next(a for a in spare["argv"] if a.endswith(".txt"))
    assert Path(system_file).read_text() == SYSTEM.text  # same system prompt
    # A new conversation: the spare answers it, with all of it, and another spare is started.
    conv = [SYSTEM, ChatMessage("user", "second task"), ChatMessage("assistant", "say a"),
            ChatMessage("user", "and more")]
    assert "turn 1" in await collect(p, conv)
    assert users(fake.log())[1]["pid"] == spare["pid"]
    texts = [b["text"] for b in users(fake.log())[1]["message"]["content"] if b["type"] == "text"]
    assert "You wrote:\nsay a" in texts and texts[-1] == "and more"
    await until(lambda: len(starts(fake.log())) == 3)
    await until(lambda: not running(first["pid"]))  # the old conversation's process was stopped
    await p.aclose()


async def test_a_new_turn_does_not_wait_for_an_answer_still_being_read(fake):
    """A draft answer nobody closed: the next turn interrupts it, takes the spare at once, and
    the draft's process stops when its reader is done with it."""
    p = fake("slow", spare=True)
    conv = [SYSTEM, ChatMessage("user", "count")]
    agen = p.stream(conv)
    await agen.__anext__()
    await agen.aclose()
    await until(lambda: len(starts(fake.log())) == 2)
    old, spare = (e["pid"] for e in starts(fake.log()))
    conv += [ChatMessage("assistant", "0"), ChatMessage("user", "draft: open the")]
    draft = p.stream(conv)
    assert await draft.__anext__() == "0\n"  # it is answering, and nobody closes it
    conv += [ChatMessage("assistant", "wait 0"), ChatMessage("user", "open the mail")]
    final = p.stream(conv)
    assert await asyncio.wait_for(final.__anext__(), 1.0) == "0\n"
    await final.aclose()
    log = fake.log()
    assert users(log)[-1]["pid"] == spare and users(log)[-1]["message"]["content"][-1]["text"] == "open the mail"
    assert any(e.get("type") == "control_request" and e["pid"] == old for e in log)  # interrupted
    rest = [c async for c in draft]  # its reader sees it end, without an error
    assert len(rest) < 199
    await until(lambda: not running(old))
    await p.aclose()


async def test_stopping_leaves_no_process_behind(fake):
    p = fake(spare=True)
    await collect(p, [SYSTEM, ChatMessage("user", "a")])
    await collect(p, [ChatMessage("system", "You are the talker."), ChatMessage("user", "b")])
    await until(lambda: len(starts(fake.log())) == 4)  # two conversations, a spare for each
    await p.aclose()
    pids = [e["pid"] for e in starts(fake.log())]
    assert not [pid for pid in pids if running(pid)]
    assert not p._sessions and not p._spares and not p._refills
    assert not list(Path(p.workdir).glob("system-*"))  # their system prompt files are gone


async def test_a_spare_starting_while_it_stops_is_not_kept(fake):
    p = fake(spare=True)
    await collect(p, [SYSTEM, ChatMessage("user", "a")])  # (the spare is starting now)
    await p.aclose()
    await asyncio.sleep(0.3)
    assert not [e["pid"] for e in starts(fake.log()) if running(e["pid"])]


async def test_task_cancel_also_interrupts(fake):
    p = fake("slow")
    first = asyncio.Event()

    async def consume():
        async for _ in p.stream([SYSTEM, ChatMessage("user", "count")]):
            first.set()

    task = asyncio.create_task(consume())
    await first.wait()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert p._sessions and next(iter(p._sessions.values())).dirty  # interrupt sent, result awaited
    await p.aclose()


async def test_no_answer_within_the_timeout_is_a_plain_error(fake):
    p = fake("hang", timeout_s=0.5)
    with pytest.raises(ClaudeCodeError, match="did not answer within"):
        await collect(p, [SYSTEM, ChatMessage("user", "hello")])
    assert not p._sessions  # the hung process was stopped
    await p.aclose()


@pytest.mark.parametrize(("mode", "message"), [("signed-out", NOT_SIGNED_IN), ("limit", LIMIT)])
async def test_claude_code_errors_are_plain_sentences(fake, mode, message):
    p = fake(mode)
    got: list[str] = []
    with pytest.raises(ClaudeCodeError) as e:
        async for c in p.stream([SYSTEM, ChatMessage("user", "hello")]):
            got.append(c)
    assert str(e.value) == message and got == []  # "Not logged in" never reaches the runner
    await p.aclose()


async def test_missing_program(tmp_path):
    env = {"PATH": str(tmp_path), "TEZDIVE_CLAUDE_BIN": str(tmp_path / "nope")}
    assert find_claude(env) is None
    p = ClaudeCodePlanner("sonnet", env=env, workdir=str(tmp_path))
    with pytest.raises(ClaudeCodeError) as e:
        await collect(p, [SYSTEM, ChatMessage("user", "hello")])
    assert str(e.value) == NOT_INSTALLED


def test_factory_specs():
    assert make_planner("claude-code", env={}).model == "sonnet"
    p = make_planner("claude-code:opus", env={"TEZDIVE_EFFORT": "medium"})
    assert isinstance(p, ClaudeCodePlanner) and p.name == "claude-code:opus" and p.effort == "medium"
    assert make_planner("claude-code:claude-haiku-5-5", env={}).model == "claude-haiku-5-5"


# ---------------------------------------------------------------- check-key claude-code


async def test_check_reports_the_model(fake):
    env = {"TEZDIVE_CLAUDE_BIN": str(fake.binary), "FAKE_CLAUDE_MODE": "ok", "PATH": "/usr/bin:/bin"}
    result = await check_key.check("claude-code", "", env=env)
    assert result == {"ok": True, "model": "claude-sonnet-5-5"}
    result = await check_key.check("claude-code:haiku", "", env=env)
    assert result == {"ok": True, "model": "claude-haiku-5-5"}


async def test_check_not_signed_in_and_not_installed(fake, tmp_path):
    env = {"TEZDIVE_CLAUDE_BIN": str(fake.binary), "FAKE_CLAUDE_MODE": "signed-out", "PATH": "/usr/bin:/bin"}
    result = await check_key.check("claude-code", "", env=env)
    assert result == {"ok": False, "reason": "not-signed-in", "message": NOT_SIGNED_IN}
    result = await check_key.check("claude-code", "", env={"TEZDIVE_CLAUDE_BIN": str(tmp_path / "x"),
                                                            "PATH": str(tmp_path)})
    assert result == {"ok": False, "reason": "not-installed", "message": NOT_INSTALLED}


def test_check_key_command_needs_no_key_on_stdin(monkeypatch, capsys, fake):
    monkeypatch.setenv("TEZDIVE_CLAUDE_BIN", str(fake.binary))
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "ok")
    monkeypatch.setattr("sys.stdin.readline", lambda: pytest.fail("read stdin"), raising=False)
    monkeypatch.setattr("getpass.getpass", lambda *a: pytest.fail("asked for a key"))
    assert cli.main(["check-key", "claude-code"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "model": "claude-sonnet-5-5"}
