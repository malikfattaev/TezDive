import asyncio
import base64
from types import SimpleNamespace

import pytest

from tezdive.core.interfaces import ChatMessage
from tezdive.decide.planners import (
    AnthropicPlanner,
    FakePlanner,
    OpenAICompatiblePlanner,
    PlannerConfigError,
    ThinkFilter,
    make_planner,
    parse_planner_spec,
)
from tezdive.decide.planners.anthropic_api import to_anthropic
from tezdive.decide.planners.openai_compat import to_openai_messages

PNG = b"\x89PNG\r\n\x1a\nfake"
MSGS = [
    ChatMessage("system", "SYS"),
    ChatMessage("user", "turn 1"),
    ChatMessage("assistant", "click #e1"),
    ChatMessage("user", "turn 2", images=[PNG]),
]


async def collect(agen) -> str:
    return "".join([c async for c in agen])


# ---------------------------------------------------------------- ThinkFilter


@pytest.mark.parametrize(
    "chunks",
    [
        ["<think>plan it</think>\nclick #e1\n"],
        ["<thi", "nk>pl", "an it</th", "ink>\nclick", " #e1\n"],
        ["<", "t", "h", "i", "n", "k", ">", "x", "<", "/", "think>", "\n", "click #e1\n"],
    ],
)
def test_think_filter_streaming(chunks):
    f = ThinkFilter()
    out = "".join(f.feed(c) for c in chunks) + f.flush()
    assert out == "click #e1\n"


def test_think_filter_passes_lookalikes():
    f = ThinkFilter()
    assert f.feed('type "a < b"\n') + f.flush() == 'type "a < b"\n'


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


# ---------------------------------------------------------------- OpenAI-compatible


class FakeOpenAIStream:
    def __init__(self, texts, delay=0.0):
        self.texts, self.delay, self.closed = texts, delay, False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        yield SimpleNamespace(choices=[])  # e.g. a usage-only chunk
        for t in self.texts:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=t))])
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None))])

    async def close(self):
        self.closed = True


class FakeOpenAIClient:
    def __init__(self, texts, delay=0.0, models_error=None):
        self.kwargs = None
        self.streams = []
        self.models_listed = 0
        self.texts, self.delay, self.models_error = texts, delay, models_error
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.models = SimpleNamespace(list=self._list)

    async def _create(self, **kw):
        self.kwargs = kw
        s = FakeOpenAIStream(self.texts, self.delay)
        self.streams.append(s)
        return s

    async def _list(self, **kw):
        self.models_listed += 1
        if self.models_error:
            raise self.models_error
        return []


def test_openai_message_conversion_uses_data_urls():
    out = to_openai_messages(MSGS)
    assert out[0] == {"role": "system", "content": "SYS"}
    assert out[2] == {"role": "assistant", "content": "click #e1"}
    parts = out[3]["content"]
    assert parts[0] == {"type": "text", "text": "turn 2"}
    url = parts[1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,") and base64.b64decode(url.split(",", 1)[1]) == PNG


async def test_openai_planner_streams_and_closes():
    client = FakeOpenAIClient(["<think>hmm</think>click", " #e1\n", "done\n"])
    p = OpenAICompatiblePlanner("m1", client=client, max_tokens_param="max_completion_tokens",
                                temperature=0.0, extra={"reasoning_effort": "minimal"})
    assert await collect(p.stream(MSGS, max_tokens=123)) == "click #e1\ndone\n"
    kw = client.kwargs
    assert kw["model"] == "m1" and kw["stream"] is True and kw["max_completion_tokens"] == 123
    assert kw["temperature"] == 0.0 and kw["reasoning_effort"] == "minimal"
    assert client.streams[0].closed


async def test_openai_planner_cancel_closes_http_stream():
    client = FakeOpenAIClient(["x"] * 100, delay=0.005)
    p = OpenAICompatiblePlanner("m1", client=client)

    async def consume():
        async for _ in p.stream(MSGS):
            pass

    t = asyncio.create_task(consume())
    await asyncio.sleep(0.03)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert client.streams[0].closed
    assert "temperature" not in client.kwargs and client.kwargs["max_tokens"] == 800


async def test_openai_warm_is_best_effort():
    client = FakeOpenAIClient([], models_error=RuntimeError("404"))
    await OpenAICompatiblePlanner("m", client=client).warm()
    assert client.models_listed == 1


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
    assert system == [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    last = msgs[-1]["content"]
    # the cache mark sits before the screenshot, which is dropped from later turns
    assert last[0] == {"type": "text", "text": "turn 2", "cache_control": {"type": "ephemeral"}}
    assert last[1]["type"] == "image"
    assert last[1]["source"] == {"type": "base64", "media_type": "image/png",
                                 "data": base64.b64encode(PNG).decode()}
    assert "cache_control" not in last[1]
    assert "cache_control" not in msgs[0]["content"][-1]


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
    assert client.kwargs["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert client.streams[0].exited
    await p.warm()
    assert client.listed == {"limit": 1}


# ---------------------------------------------------------------- factory

ENV = {"OPENAI_API_KEY": "sk-o", "ANTHROPIC_API_KEY": "sk-a", "GEMINI_API_KEY": "g",
       "OPENROUTER_API_KEY": "or"}


@pytest.mark.parametrize(
    "spec,provider,model,base_url,key",
    [
        ("openai:gpt-5.4-mini", "openai", "gpt-5.4-mini", None, "sk-o"),
        ("anthropic:claude-sonnet-5-5", "anthropic", "claude-sonnet-5-5", None, "sk-a"),
        ("claude:claude-sonnet-5-5", "anthropic", "claude-sonnet-5-5", None, "sk-a"),
        ("ollama:qwen3:8b", "ollama", "qwen3:8b", "http://localhost:11434/v1", "ollama"),
        ("gemini:gemini-3.5-flash", "gemini", "gemini-3.5-flash",
         "https://generativelanguage.googleapis.com/v1beta/openai/", "g"),
        ("openrouter:qwen/qwen3-vl:free", "openrouter", "qwen/qwen3-vl:free",
         "https://openrouter.ai/api/v1", "or"),
        ("vllm:Qwen/Qwen3-VL-8B", "vllm", "Qwen/Qwen3-VL-8B", "http://localhost:8000/v1", "EMPTY"),
        ("LMStudio:qwen3-8b", "lmstudio", "qwen3-8b", "http://localhost:1234/v1", "lm-studio"),
    ],
)
def test_parse_spec(spec, provider, model, base_url, key):
    s = parse_planner_spec(spec, ENV)
    assert (s.provider, s.model, s.base_url, s.api_key) == (provider, model, base_url, key)


def test_spec_from_env_and_overrides():
    s = parse_planner_spec(None, {"TEZDIVE_PLANNER": "ollama:llama4", "OLLAMA_HOST": "10.0.0.2:11434"})
    assert s.model == "llama4" and s.base_url == "http://10.0.0.2:11434/v1"
    s = parse_planner_spec("openai:m", {"OPENAI_API_KEY": "k", "TEZDIVE_PLANNER_BASE_URL": "http://x/v1"})
    assert s.base_url == "http://x/v1"
    s = parse_planner_spec("gemini:m", {"GOOGLE_API_KEY": "gk"})
    assert s.api_key == "gk"
    s = parse_planner_spec("compat:m", {"TEZDIVE_PLANNER_BASE_URL": "http://h:9/v1"})
    assert s.base_url == "http://h:9/v1" and s.api_key == "none"


@pytest.mark.parametrize(
    "spec,env,msg",
    [
        (None, {}, "TEZDIVE_PLANNER"),
        ("openai:m", {}, "OPENAI_API_KEY"),
        ("anthropic:m", {}, "ANTHROPIC_API_KEY"),
        ("gemini:m", {}, "GEMINI_API_KEY or GOOGLE_API_KEY"),
        ("nope:m", ENV, "unknown planner provider"),
        ("openai", ENV, "needs a model"),
        ("openai:", ENV, "needs a model"),
        ("compat:m", {}, "TEZDIVE_PLANNER_BASE_URL"),
    ],
)
def test_spec_errors(spec, env, msg):
    with pytest.raises(PlannerConfigError, match=msg):
        parse_planner_spec(spec, env)


def test_make_planner_builds_adapters_without_network():
    p = make_planner("openai:gpt-5.4-mini", env=ENV)
    assert isinstance(p, OpenAICompatiblePlanner) and p.max_tokens_param == "max_completion_tokens"
    assert p._client is None and p.name == "openai:gpt-5.4-mini"
    p = make_planner("ollama:qwen3:8b", env={})
    assert isinstance(p, OpenAICompatiblePlanner) and p.base_url == "http://localhost:11434/v1"
    assert p.max_tokens_param == "max_tokens" and p.model == "qwen3:8b"
    p = make_planner("anthropic:claude-sonnet-5-5", env=ENV, temperature=0.0)
    assert isinstance(p, AnthropicPlanner) and p.temperature == 0.0 and p._client is None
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
