# TezDive: notes for Claude Code and other coding agents

TezDive is an open-source voice and text computer-use agent for the Mac. It reads the focused app's
accessibility tree, plans with any LLM, and clicks and types, running each planner line the moment it
is complete.

Read these first:
- [AGENTS.md](AGENTS.md): the rules for everyone working in this repo.
- [DEVELOPERS.md](DEVELOPERS.md): architecture, layout, building and testing.
- `docs/notes/*.md`: design notes, measurements and decisions per workstream.

## Layout
tezdive/core (contracts: types, platform ABC, line protocol, events, interfaces, keys) ·
tezdive/platforms/{macos,linux,fake.py} · tezdive/decide (planners, prompt, router, runner, settle) ·
tezdive/hear · tezdive/live · tezdive/overlay · tezdive/safety · tezdive/metrics · tezdive/pointer ·
tezdive/interface (MCP, CLI) · tezdive/agent.py (orchestrator, build_agent/build_platform) ·
app/macos (TezDive.app, Swift).

## Conventions
- Contracts in `tezdive/core` are additive-only; list additions in `docs/CONTRACT_CHANGES.md`.
- Optional dependencies are imported lazily, inside the function or class that needs them.
- Async everywhere; blocking OS or model calls go through `asyncio.to_thread`.
- No fixed sleeps: wait for a condition. Time everything with `tezdive.core.types.now_ms()`.
- Tests run without a Mac, GPU, microphone, API keys or network. Mark anything that needs more with
  `@pytest.mark.macos`, `@pytest.mark.xvfb` or `@pytest.mark.network`.
- `ruff check .` and `pytest -q` must be clean before committing.
- Keep the safety guards: risky actions (send, pay, delete, post) need the countdown in live mode or
  an explicit yes elsewhere, and a guessed recipient is always asked about first.
- Unattended test runs that drive a real desktop must wrap the platform in `GuardedPlatform`
  (`tezdive/safety/guard.py`): no mail, chat, social or payment apps or pages.
- Logs and traces can hold private text the agent read on screen. Never commit them or quote them in
  issues, docs or tests; use made-up names and `example.com` addresses in fixtures.
