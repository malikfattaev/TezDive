"""The ChatGPT-plan planner and its check: request shape, streaming, usage and errors, against
a fake server (httpx.MockTransport). The event and error shapes follow OpenAI's Sign in with
ChatGPT pages; nothing here reached OpenAI."""

from __future__ import annotations

import json
import logging

import httpx
import pytest

from tezdive.core.interfaces import ChatMessage
from tezdive.decide.planners import PlannerConfigError, make_planner
from tezdive.decide.planners.chatgpt import (
    LIMIT,
    NOT_ELIGIBLE,
    SIGN_IN_AGAIN,
    ChatGPTError,
    ChatGPTPlanner,
    choose_model,
    request_body,
)
from tezdive.interface import check_key

TOKEN = "eyJ-pretend-access-token-never-printed"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


def sse(*events: dict) -> str:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def completed(input_tokens=120, cached=100, output=9) -> dict:
    return {"type": "response.completed", "response": {"usage": {
        "input_tokens": input_tokens, "input_tokens_details": {"cached_tokens": cached}, "output_tokens": output}}}


def server(*answers: httpx.Response):
    seen: list[httpx.Request] = []
    queue = list(answers)

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return httpx.MockTransport(handle), seen


def stream_ok(*deltas: str, end: dict | None = None) -> httpx.Response:
    body = sse({"type": "response.created", "response": {}},
               *({"type": "response.output_text.delta", "delta": d} for d in deltas),
               end or completed())
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


CONVO = [ChatMessage("system", "You are TezDive."), ChatMessage("system", "Rules."),
         ChatMessage("user", "open Notes", [PNG]), ChatMessage("assistant", "open Notes"),
         ChatMessage("user", "")]


def test_request_follows_the_plans_rules():
    body = request_body("gpt-6.1-terra@low", CONVO)
    assert body["store"] is False and body["stream"] is True
    assert body["instructions"] == "You are TezDive.\n\nRules."
    assert body["reasoning"] == {"effort": "low"} and body["model"] == "gpt-6.1-terra"
    roles = [i["role"] for i in body["input"]]
    assert "system" not in roles and roles == ["user", "assistant", "user"]
    first = body["input"][0]["content"]
    assert first[0] == {"type": "input_text", "text": "open Notes"}
    assert first[1]["type"] == "input_image" and first[1]["image_url"].startswith("data:image/png;base64,")
    assert body["input"][1]["content"] == [{"type": "output_text", "text": "open Notes"}]
    assert body["input"][2]["content"] == [{"type": "input_text", "text": "(empty)"}]
    for refused in ("max_output_tokens", "temperature", "top_p", "user", "metadata", "previous_response_id"):
        assert refused not in body
    assert "reasoning" not in request_body("gpt-6.1-terra", CONVO)


async def test_streams_text_and_counts_tokens():
    transport, seen = server(stream_ok("open ", "Notes\n", "done"))
    planner = make_planner("chatgpt:gpt-6.1-terra", env={"TEZDIVE_CHATGPT_TOKEN": TOKEN}, transport=transport)
    assert isinstance(planner, ChatGPTPlanner) and TOKEN not in repr(planner)
    out = [t async for t in planner.stream(CONVO, max_tokens=50)]
    assert "".join(out) == "open Notes\ndone"
    assert planner.last_usage == {"input": 20, "cache_read": 100, "cache_write": 0, "output": 9}
    req = seen[0]
    assert req.url == "https://api.openai.com/v1/responses"
    assert req.headers["authorization"] == f"Bearer {TOKEN}" and req.headers["accept"] == "text/event-stream"
    assert "max_output_tokens" not in json.loads(req.content)


async def test_a_stream_without_completed_is_a_failure():
    cut = httpx.Response(200, text=sse({"type": "response.output_text.delta", "delta": "open"}))
    planner = ChatGPTPlanner("m", token=TOKEN, transport=server(cut)[0])
    with pytest.raises(ChatGPTError, match="before finishing"):
        _ = [t async for t in planner.stream(CONVO)]


@pytest.mark.parametrize(("status", "body", "words"), [
    (401, '{"detail": "nope"}', SIGN_IN_AGAIN),
    (401, '{"error": {"code": "subscription_sharing_invalid_user"}}', SIGN_IN_AGAIN),
    (403, '{"error": {"code": "subscription_sharing_user_not_eligible"}}', NOT_ELIGIBLE),
    (429, '{"error": {"code": "subscription_sharing_usage_limit_exceeded"}}', LIMIT),
    (503, '{"detail": "down"}', "right now"),
    (400, '{"error": {"code": "subscription_sharing_unsupported_capability", "param": "x"}}', "unsupported"),
])
async def test_errors_are_our_own_sentences(status, body, words, caplog):
    echoed = {**json.loads(body), "echo": f"Bearer {TOKEN}"}  # a server may quote the request
    planner = ChatGPTPlanner("m", token=TOKEN, transport=server(httpx.Response(status, json=echoed))[0])
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ChatGPTError) as e:
        _ = [t async for t in planner.stream(CONVO)]
    assert words in str(e.value) and TOKEN not in str(e.value) and TOKEN not in caplog.text


async def test_a_limit_reached_mid_stream():
    failed = {"type": "response.failed",
              "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}}
    planner = ChatGPTPlanner("m", token=TOKEN, transport=server(stream_ok(end=failed))[0])
    with pytest.raises(ChatGPTError, match="used up"):
        _ = [t async for t in planner.stream(CONVO)]


def test_no_token_says_how_to_sign_in():
    with pytest.raises(PlannerConfigError, match="Continue with ChatGPT"):
        make_planner("chatgpt:gpt-6.1-terra", env={})


def test_signed_in_selects_the_plan_by_itself():
    from tezdive.decide.planners import parse_planner_spec

    s = parse_planner_spec(None, env={"TEZDIVE_CHATGPT_TOKEN": TOKEN})
    assert (s.provider, s.model, s.kind, s.api_key) == ("chatgpt", "gpt-6.1-terra", "chatgpt", TOKEN)
    s = parse_planner_spec("chatgpt", env={"TEZDIVE_CHATGPT_TOKEN": TOKEN, "TEZDIVE_CHATGPT_MODEL": "gpt-6.2-terra@low"})
    assert s.model == "gpt-6.2-terra@low"
    p = make_planner("chatgpt:gpt-6.1-terra", env={"TEZDIVE_CHATGPT_TOKEN": TOKEN})
    assert isinstance(p, ChatGPTPlanner) and TOKEN not in repr(p)
    # a planner the user chose still wins over the sign-in
    assert parse_planner_spec(None, env={"TEZDIVE_CHATGPT_TOKEN": TOKEN, "TEZDIVE_PLANNER": "fake"}).kind == "fake"


def test_which_model():
    assert choose_model(["gpt-6.1-sol", "gpt-6.1-terra"]) == "gpt-6.1-terra"
    assert choose_model(["gpt-6.1-sol", "gpt-6.3-terra"]) == "gpt-6.3-terra"
    assert choose_model(["gpt-6.1-sol"]) == "gpt-6.1-sol" and choose_model([]) is None


MODELS = httpx.Response(200, json={"models": [
    {"slug": "gpt-reserve", "display_name": "x", "visibility": "hide"},
    {"slug": "gpt-6.1-sol", "display_name": "Sol", "visibility": "list"},
    {"slug": "gpt-6.1-terra", "display_name": "Terra", "visibility": "list"}]})


async def test_check_lists_models_and_sends_the_smallest_request():
    transport, seen = server(MODELS, stream_ok("hi"))
    result = await check_key.check("chatgpt", TOKEN, transport=transport)
    assert result == {"ok": True, "model": "gpt-6.1-terra"}
    assert seen[0].method == "GET" and seen[0].url.path == "/v1/models"
    sent = json.loads(seen[1].content)
    assert sent["store"] is False and sent["stream"] is True and sent["model"] == "gpt-6.1-terra"


@pytest.mark.parametrize(("answer", "reason"), [
    (httpx.Response(401, text="{}"), "wrong-key"),
    (httpx.Response(403, json={"error": {"code": "subscription_sharing_user_not_eligible"}}), "not-eligible"),
    (httpx.Response(429, json={"error": {"code": "subscription_sharing_usage_limit_exceeded"}}), "limit"),
])
async def test_check_says_why_the_plan_cannot_be_used(answer, reason):
    result = await check_key.check("chatgpt", TOKEN, transport=server(MODELS, answer)[0])
    assert result["ok"] is False and result["reason"] == reason and TOKEN not in json.dumps(result)


async def test_check_offline():
    def down(request):
        raise httpx.ConnectError("no route")

    result = await check_key.check("chatgpt", TOKEN, transport=httpx.MockTransport(down))
    assert result["reason"] == "offline"
