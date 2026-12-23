"""A risky step waits for the yes, in live mode too; the user can turn the question off by kind."""

from __future__ import annotations

from tezdive.agent import build_agent
from tezdive.core.types import Action, ActionKind, AXSnapshot, Risk, Target, UIElement
from tezdive.live import run
from tezdive.safety.gate import RuleSafetyGate


async def fake_speech(stt, line):
    return "apple"


async def test_live_mode_waits_for_the_yes_unless_told_otherwise(monkeypatch):
    monkeypatch.setattr(run, "choose_speech", fake_speech)
    monkeypatch.setattr(run, "app_names", lambda n=0: [])
    for env, mode in (("", "approve"), ("countdown", "countdown")):
        if env:
            monkeypatch.setenv("TEZDIVE_CONFIRM_MODE", env)
        else:
            monkeypatch.delenv("TEZDIVE_CONFIRM_MODE", raising=False)
        rt = await run.build_live(platform="fake", planner="fake", overlay=False)
        assert rt.agent.safety.mode == mode
        await rt.agent.close()


def test_terminal_and_mcp_keep_the_explicit_yes(monkeypatch):
    monkeypatch.delenv("TEZDIVE_CONFIRM_MODE", raising=False)
    assert build_agent(platform="fake").safety.mode == "approve"


def test_the_question_can_be_turned_off_by_kind(monkeypatch):
    snap = AXSnapshot("Почта", "Письмо", {n: UIElement(n, "button", label) for n, label in (
        ("e1", "Отправить"), ("e2", "Удалить"), ("e3", "Оплатить"))})
    def risks():
        gate = RuleSafetyGate()
        return [gate.assess(Action(ActionKind.CLICK, target=Target(element=e)), snap).risk for e in ("e1", "e2", "e3")]
    monkeypatch.delenv("TEZDIVE_DONT_ASK", raising=False)
    assert risks() == [Risk.CONFIRM] * 3
    monkeypatch.setenv("TEZDIVE_DONT_ASK", "send, delete")
    assert risks() == [Risk.NORMAL, Risk.NORMAL, Risk.CONFIRM]
