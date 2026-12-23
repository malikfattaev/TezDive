"""End to end on a real X server: orchestrator + streaming runner + Linux backend + probe app.

The planner is scripted, but it reads element ids from the observation the runner sends,
exactly as a real model would.
"""

import re

import pytest

pytestmark = pytest.mark.xvfb


def _id_of(name: str, messages) -> str:
    text = "\n".join(m.text for m in messages)
    m = re.search(r'#(e\d+)\s+\w+\s+"' + re.escape(name) + '"', text)
    assert m, f"{name!r} not in observation:\n{text[:2000]}"
    return m.group(1)


async def test_agent_types_and_clicks_on_real_x(platform, probe, latency):
    from tezdive.agent import Agent
    from tezdive.core.events import EventBus
    from tezdive.decide.planners.fake import FakePlanner
    from tezdive.decide.router import RuleRouter
    from tezdive.metrics.log import LatencyLog
    from tezdive.safety.gate import RuleSafetyGate

    def plan(messages):
        field, ok = _id_of("Text field", messages), _id_of("OK", messages)
        return f'type "tezdive" into #{field}\nclick #{ok}\ndone "typed and confirmed"'

    bus = EventBus()
    lat = LatencyLog()
    agent = Agent(
        platform,
        FakePlanner([plan], chunk_size=8, chunk_delay_ms=20),  # streamed like a real model
        router=RuleRouter(platform_name="linux"),
        safety=RuleSafetyGate(bus, pause_s=0.05),
        latency=lat,
        bus=bus,
    )
    agent._started = True  # the session fixture already started the platform
    mark = probe.mark()
    tid = await agent.start_task("type tezdive in the field and press OK")
    out = await agent.wait(tid, 15)
    assert out.state == "done", out
    recs = probe.wait(lambda r: any(e.get("type") == "button" and e.get("target") == "OK" for e in r), mark)
    typed = "".join(e.get("text", "") for e in recs if e.get("type") == "key")
    assert "tezdive" in typed
    rep = lat.report()
    for layer in ("observation", "dispatch"):
        assert layer in rep
        latency(f"e2e {layer} p50", rep[layer]["p50"])
    latency("e2e task total", out.finished_ms - out.started_ms)


async def test_router_command_on_real_x(platform, probe, latency):
    from tezdive.agent import Agent
    from tezdive.decide.planners.fake import FakePlanner
    from tezdive.decide.router import RuleRouter

    planner = FakePlanner([])
    agent = Agent(platform, planner, router=RuleRouter(platform_name="linux"))
    agent._started = True
    mark = probe.mark()
    tid = await agent.start_task("press enter")
    out = await agent.wait(tid, 10)
    assert out.state == "done" and planner.calls == []
    probe.wait(lambda r: any(e.get("keysym") == "0xff0d" for e in r), mark)
    latency("e2e router task total", out.finished_ms - out.started_ms)
