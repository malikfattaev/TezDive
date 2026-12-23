"""The Responses API adapter and the `headers` option of the SDK adapters. The SDKs run for
real against an in-memory HTTP transport: no network, and what goes on the wire is checked."""

from __future__ import annotations

import json

import pytest

from tezdive.core.interfaces import ChatMessage
from tezdive.decide.planners.openai_responses import OpenAIResponsesPlanner, to_responses_input

pytest.importorskip("openai")
httpx = pytest.importorskip("httpx")

PNG = b"\x89PNG\r\n\x1a\nfake"
MSGS = [
    ChatMessage("system", "SYS"),
    ChatMessage("user", "turn 1"),
    ChatMessage("assistant", "click #e1"),
    ChatMessage("user", "turn 2", images=[PNG]),
]
TOKEN = "tok-test-not-real-42"


def sse(events: list[dict]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def recording(body: bytes, status: int = 200):
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, content=body, headers={"content-type": "text/event-stream"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handle)), seen


def test_input_conversion():
    instructions, items = to_responses_input(MSGS)
    assert instructions == "SYS"
    assert items[0] == {"role": "user", "content": [{"type": "input_text", "text": "turn 1"}]}
    assert items[1] == {"role": "assistant", "content": "click #e1"}
    image = items[2]["content"][1]
    assert image["type"] == "input_image" and image["image_url"].startswith("data:image/png;base64,")


async def test_streams_text_and_usage_with_custom_headers():
    body = sse([
        {"type": "response.created", "sequence_number": 0, "response": {"id": "r", "status": "in_progress"}},
        {"type": "response.output_text.delta", "sequence_number": 1, "delta": "click #e", "item_id": "i",
         "output_index": 0, "content_index": 0, "logprobs": []},
        {"type": "response.output_text.delta", "sequence_number": 2, "delta": "1\ndone\n", "item_id": "i",
         "output_index": 0, "content_index": 0, "logprobs": []},
        {"type": "response.completed", "sequence_number": 3, "response": {
            "id": "r", "status": "completed",
            "usage": {"input_tokens": 50, "output_tokens": 7, "total_tokens": 57,
                      "input_tokens_details": {"cached_tokens": 30},
                      "output_tokens_details": {"reasoning_tokens": 0}}}},
    ])
    http, seen = recording(body)
    p = OpenAIResponsesPlanner("m1", base_url="https://llm.example.test/v1", api_key=TOKEN,
                               headers={"api-key": TOKEN, "Authorization": None}, http_client=http,
                               extra={"reasoning": {"effort": "low"}})
    out = "".join([c async for c in p.stream(MSGS, max_tokens=5)])
    assert out == "click #e1\ndone\n"
    assert p.last_usage == {"input": 50, "cache_read": 30, "output": 7}
    req = seen[0]
    assert str(req.url) == "https://llm.example.test/v1/responses"
    assert req.headers["api-key"] == TOKEN and "authorization" not in req.headers
    sent = json.loads(req.content)
    assert sent["model"] == "m1" and sent["stream"] is True and sent["store"] is False
    assert sent["instructions"] == "SYS" and sent["max_output_tokens"] == 16
    assert sent["reasoning"] == {"effort": "low"} and len(sent["input"]) == 3


async def test_failed_response_raises_the_server_message():
    body = sse([{"type": "response.failed", "sequence_number": 0, "response": {
        "id": "r", "status": "failed", "error": {"code": "server_error", "message": "model is busy"}}}])
    http, _ = recording(body)
    p = OpenAIResponsesPlanner("m1", base_url="https://llm.example.test/v1", api_key=TOKEN, http_client=http)
    with pytest.raises(RuntimeError, match="model is busy"):
        _ = [c async for c in p.stream(MSGS)]
