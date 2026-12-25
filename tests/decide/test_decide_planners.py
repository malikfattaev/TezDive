import asyncio
import base64
from types import SimpleNamespace

import pytest

from tezdive.core.interfaces import ChatMessage
from tezdive.decide.planners import (
    AnthropicPlanner,
    FakePlanner,
    PlannerConfigError,
    make_planner,
)
from tezdive.decide.planners.anthropic_api import to_anthropic

PNG = b"\x89PNG\r\n\x1a\nfake"
MSGS = [
    ChatMessage("system", "SYS"),
    ChatMessage("user", "turn 1"),
    ChatMessage("assistant", "click #e1"),
    ChatMessage("user", "turn 2", images=[PNG]),
]


async def collect(agen) -> str:
    return "".join([c async for c in agen])


# ---------------------------------------------------------------- FakePlanner


async def test_fake_planner_chunks_delays_and_records():
    p = FakePlanner(["click #e1\ndone\n", [(5, "say "), '"hi"\n']], chunk_size=4)
    chunks = [c async for c in p.stream(MSGS)]
    assert chunks[0] == "clic" and "".join(chunks) == "click #e1\ndone\n"
    assert await collect(p.stream(MSGS)) == 'say "hi"\n'
    assert await collect(p.stream(MSGS)) == 'done "script exhausted"'
    assert len(p.calls) == 3 and p.calls[1].finished_ms - p.calls[1].started_ms >= 4
    assert p.calls[0].messages[3].images == [PNG]


async def test_fake_planner_marks_cancelled_streams():
    p = FakePlanner(["a" * 100], chunk_size=1, chunk_delay_ms=5)

    async def consume():
        async for _ in p.stream(MSGS):
            pass

    t = asyncio.create_task(consume())
    await asyncio.sleep(0.02)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert p.calls[0].cancelled and p.calls[0].finished_ms is None


async def test_fake_planner_callable_script_and_error():
    p = FakePlanner([lambda msgs: f'say "{len(msgs)}"\n'], error=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await collect(p.stream(MSGS))
    assert await collect(p.stream(MSGS)) == 'say "4"\n'


# ---------------------------------------------------------------- Anthropic


class FakeAnthropicStream:
    def __init__(self, texts):
        self.texts = texts
        self.exited = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.exited = True
        return False

    @property
    def text_stream(self):
        async def gen():
            for t in self.texts:
                await asyncio.sleep(0)
                yield t

        return gen()


class FakeAnthropicClient:
    def __init__(self, texts):
        self.texts = texts
        self.kwargs = None
        self.streams = []
        self.listed = None
        self.messages = SimpleNamespace(stream=self._stream)
        self.models = SimpleNamespace(list=self._list)

    def _stream(self, **kw):
        self.kwargs = kw
        s = FakeAnthropicStream(self.texts)
        self.streams.append(s)
        return s

    async def _list(self, **kw):
        self.listed = kw


def test_anthropic_conversion_caches_system_and_last_user():
    system, msgs = to_anthropic(MSGS)
    assert system == [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    last = msgs[-1]["content"]
    mark = {"cache_control": {"type": "ephemeral"}}
    # the screen and its picture come before the words, which change while they are being said
    assert last[0]["type"] == "image" and last[0]["cache_control"] == mark["cache_control"]
    assert last[0]["source"] == {"type": "base64", "media_type": "image/png",
                                 "data": base64.b64encode(PNG).decode()}
    assert last[1] == {"type": "text", "text": "turn 2"}
    assert "cache_control" not in msgs[0]["content"][-1]
    _, [said] = to_anthropic([ChatMessage("user", "open it", screen="Screen: a door")])
    assert said["content"] == [{"type": "text", "text": "Screen: a door"} | mark, {"type": "text", "text": "open it"} | mark]


def test_anthropic_conversion_merges_roles_and_starts_with_user():
    _, msgs = to_anthropic([ChatMessage("assistant", "a"), ChatMessage("user", "u1"),
                            ChatMessage("user", "u2")], cache_last_user=False)
    assert msgs[0]["role"] == "user" and msgs[1]["role"] == "assistant"
    assert [b["text"] for b in msgs[2]["content"]] == ["u1", "u2"]


async def test_anthropic_planner_streams():
    client = FakeAnthropicClient(["click #e", "1\n", "done\n"])
    p = AnthropicPlanner("claude-x", client=client)
    assert await collect(p.stream(MSGS, max_tokens=50)) == "click #e1\ndone\n"
    assert client.kwargs["model"] == "claude-x" and client.kwargs["max_tokens"] == 50
    assert client.kwargs["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert client.streams[0].exited
    await p.warm()
    assert client.listed == {"limit": 1}


# ---------------------------------------------------------------- factory

ENV = {"ANTHROPIC_API_KEY": "sk-a"}


@pytest.mark.parametrize(
    "spec,env,msg",
    [
        (None, {}, "TEZDIVE_PLANNER"),
        ("anthropic:m", {}, "ANTHROPIC_API_KEY"),
        ("nope:m", ENV, "unknown planner provider"),
        ("anthropic", ENV, "needs a model"),
        ("anthropic:", ENV, "needs a model"),
    ],
)
def test_spec_errors(spec, env, msg):
    with pytest.raises(PlannerConfigError, match=msg):
        make_planner(spec, env=env)


def test_make_planner_builds_without_network():
    p = make_planner("anthropic:claude-sonnet-5-5", env=ENV, temperature=0.0)
    assert isinstance(p, AnthropicPlanner) and p.temperature == 0.0 and p._client is None
    assert (p.model, p.api_key, p.name) == ("claude-sonnet-5-5", "sk-a", "anthropic:claude-sonnet-5-5")
    p = make_planner(None, env={**ENV, "TEZDIVE_PLANNER": "anthropic:claude-haiku-5-5"})
    assert p.model == "claude-haiku-5-5"
    assert isinstance(make_planner("fake:", env={}), FakePlanner)


def test_hidden_thinking_is_turned_off_where_the_model_allows_it():
    from tezdive.decide.planners.anthropic_api import speed_settings

    assert speed_settings("claude-sonnet-5-5") == {"thinking": {"type": "between_tools"},
                                                   "output_config": {"effort": "high"}}
    assert speed_settings("claude-sonnet-5-5", "max")["output_config"] == {"effort": "high"}  # max is refused
    # every other model rejects that setting; older ones know no effort at all
    assert speed_settings("claude-opus-5-5", fast=True) == {"output_config": {"effort": "low"}, "speed": "fast"}
    assert speed_settings("claude-haiku-4-5") == {}
    p = make_planner("anthropic:claude-opus-5-5@fast", env={"ANTHROPIC_API_KEY": "k"})
    assert p.model == "claude-opus-5-5" and p.extra["speed"] == "fast"
