"""Live mode counts down before a risky step; everything else still asks for the yes."""

from __future__ import annotations

from tandem.agent import build_agent
from tandem.live import run


async def fake_speech(stt, line):
    return "apple"


async def test_live_mode_counts_down_unless_told_otherwise(monkeypatch):
    monkeypatch.setattr(run, "choose_speech", fake_speech)
    monkeypatch.setattr(run, "app_names", lambda n=0: [])
    for env, mode in (("", "countdown"), ("approve", "approve")):
        if env:
            monkeypatch.setenv("TANDEM_CONFIRM_MODE", env)
        else:
            monkeypatch.delenv("TANDEM_CONFIRM_MODE", raising=False)
        rt = await run.build_live(platform="fake", planner="fake", overlay=False)
        assert rt.agent.safety.mode == mode
        await rt.agent.close()


def test_terminal_and_mcp_keep_the_explicit_yes(monkeypatch):
    monkeypatch.delenv("TANDEM_CONFIRM_MODE", raising=False)
    assert build_agent(platform="fake").safety.mode == "approve"
