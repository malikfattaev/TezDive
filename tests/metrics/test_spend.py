"""What the model has cost: counted for every answer, also one cut short, and kept as one sum for each provider."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest

from tezdive.core.interfaces import ChatMessage
from tezdive.decide import quick
from tezdive.decide.planners.anthropic_api import AnthropicPlanner
from tezdive.metrics import spend

httpx = pytest.importorskip("httpx2")  # what the anthropic package uses

MODEL = "claude-sonnet-5-5"
QUICK = quick.MODEL
USAGE = {"input": 1000, "cache_read": 10_000, "cache_write": 2000, "output": 100}  # 0.002 + 0.001 + 0.005 + 0.001


def test_the_price_of_an_answer():
    assert spend.cost(MODEL, USAGE) == pytest.approx(0.009)
    assert spend.cost(MODEL, {"cache_write_1h": 1000}) == pytest.approx(0.004)
    assert spend.cost("another-model", USAGE) is None
    for day, dollars in ((datetime(2026, 12, 31, 23, 59, tzinfo=UTC), 0.021), (datetime(2027, 1, 1, tzinfo=UTC), 0.042)):
        assert spend.cost(QUICK, {"input": 1_000_000}, day) == pytest.approx(dollars)


def test_it_adds_up_and_a_broken_file_is_survived(tmp_path):
    path = tmp_path / "new folder" / "spend.json"
    for _ in range(2):  # the second is a new start of the program
        spend.Spend(path).add(MODEL, USAGE)
    spend.Spend(path).add("another-model", USAGE)
    spend.Spend(path).add(QUICK, {"input": 1_000_000})
    assert json.loads(path.read_text()) == {"anthropic": pytest.approx(0.018), "jev": pytest.approx(spend.cost(QUICK, {"input": 1_000_000}))}
    path.write_text("{not json")
    spend.Spend(path).add(MODEL, USAGE)
    assert json.loads(path.read_text()) == {"anthropic": pytest.approx(0.009), "jev": 0}


def test_what_was_kept_by_day_is_not_lost(tmp_path):
    path = tmp_path / "spend.json"
    path.write_text('{"2026-12-23": 2.5, "2026-12-24": 7.5}')
    spend.Spend(path).add(MODEL, USAGE)
    assert json.loads(path.read_text()) == {"anthropic": pytest.approx(10.009), "jev": 0}


def _event(kind: str, **data) -> bytes:
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode()


START = _event("message_start", message={
    "id": "m", "type": "message", "role": "assistant", "model": MODEL, "content": [], "stop_reason": None,
    "stop_sequence": None, "usage": {"input_tokens": 50, "cache_read_input_tokens": 7000,
                                     "cache_creation_input_tokens": 300, "output_tokens": 1,
                                     "cache_creation": {"ephemeral_1h_input_tokens": 200, "ephemeral_5m_input_tokens": 100}}})
WORDS = [_event("content_block_start", index=0, content_block={"type": "text", "text": ""}),
         _event("content_block_delta", index=0, delta={"type": "text_delta", "text": "x" * 300})]
END = [_event("content_block_stop", index=0),
       _event("message_delta", delta={"stop_reason": "end_turn", "stop_sequence": None}, usage={"output_tokens": 42}),
       _event("message_stop")]


class _Body(httpx.AsyncByteStream):
    def __init__(self, parts, hang):
        self.parts, self.hang = parts, hang

    async def __aiter__(self):
        for part in self.parts:
            yield part
        if self.hang:
            await asyncio.sleep(30)


def _planner(parts, hang=False):
    told = []
    transport = httpx.MockTransport(lambda _request: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=_Body(parts, hang)))
    planner = AnthropicPlanner(MODEL, api_key="k", http_client=httpx.AsyncClient(transport=transport))
    planner.on_usage = lambda model, usage: told.append((model, usage))
    return planner, told


async def _read(planner):
    async for _ in planner.stream([ChatMessage("user", "hi")]):
        pass


async def _cut_short(planner):
    task = asyncio.create_task(_read(planner))
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_whole_answer_is_counted_as_the_provider_says():
    planner, told = _planner([START, *WORDS, *END])
    await _read(planner)
    assert told == [(MODEL, {"input": 50, "cache_read": 7000, "cache_write": 100, "cache_write_1h": 200, "output": 42})]


async def test_an_answer_cut_short_is_counted_by_what_was_written():
    planner, told = _planner([START, *WORDS], hang=True)
    await _cut_short(planner)
    assert [u["output"] for _m, u in told] == [100]


async def test_a_request_cancelled_before_the_answer_begins_stays_cancelled():
    planner, told = _planner([], hang=True)
    await _cut_short(planner)
    assert told == []
