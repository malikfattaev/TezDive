"""`tezdive check-key`: what the setup window is told about a pasted key. No network here; the
provider answers are the real ones (bodies shortened), recorded in December 2026."""

from __future__ import annotations

import asyncio
import io
import json
import logging

import httpx
import pytest

from tezdive.interface import check_key, cli

KEY = "sk-test-do-not-print-1234"


def answers(status: int, body: str = "{}"):
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text=body)

    return httpx.MockTransport(handle), seen


@pytest.mark.parametrize(("provider", "status", "body", "reason"), [
    ("anthropic", 200, "{}", None),
    ("anthropic", 401, '{"error": {"type": "authentication_error", "message": "invalid x-api-key"}}', "wrong-key"),
    ("anthropic", 400, '{"error": {"message": "Your credit balance is too low to access the Anthropic API."}}',
     "no-credit"),
    ("anthropic", 404, '{"error": {"type": "not_found_error", "message": "model: x"}}', None),  # key was accepted
    ("anthropic", 429, '{"error": {"type": "rate_limit_error"}}', None),
    ("anthropic", 403, "{}", "other"),
    ("anthropic", 529, "{}", "other"),
    ("openai", 200, "{}", None),
    ("openai", 401, f'{{"error": {{"message": "Incorrect API key provided: {KEY}"}}}}', "wrong-key"),
    ("openai", 429, '{"error": {"code": "insufficient_quota"}}', "no-credit"),
    ("openrouter", 401, "{}", "wrong-key"),
    ("openrouter", 402, "{}", "no-credit"),
])
async def test_http_providers(provider, status, body, reason):
    transport, seen = answers(status, body)
    result = await check_key.check(provider, KEY, transport=transport)
    assert result.get("reason") == reason
    assert result["ok"] is (reason is None)
    assert KEY not in json.dumps(result)
    assert (reason is None) or result["message"].endswith(".")
    assert len(seen) == 1 and KEY not in str(seen[0].url) and KEY in str(seen[0].headers.raw)


async def test_offline_and_too_slow(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("no route")

    result = await check_key.check("openai", KEY, transport=httpx.MockTransport(refuse))
    assert result["reason"] == "offline"

    async def hang(request):
        await asyncio.sleep(30)

    monkeypatch.setattr(check_key, "LIMIT_S", 0.05)
    result = await check_key.check("openai", KEY, transport=httpx.MockTransport(hang))
    assert result["reason"] == "offline"


@pytest.mark.parametrize("key", ["", "two words", "clé", "a\tb"])
async def test_not_a_key_is_never_sent(key):
    transport, seen = answers(200)
    assert (await check_key.check("anthropic", key, transport=transport))["reason"] == "wrong-key"
    assert not seen


class FakeSocket:
    def __init__(self, first: dict):
        self.first, self.sent = first, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def send(self, message):
        self.sent.append(message)

    async def recv(self):
        return json.dumps(self.first)


@pytest.mark.parametrize(("first", "reason"), [
    ({"tokens": []}, None),
    ({"error_code": 400, "error_message": "No audio received."}, None),
    ({"error_code": 401, "error_message": "Incorrect API key provided."}, "wrong-key"),
    ({"error_code": 402, "error_message": "Organization balance exhausted."}, "no-credit"),
])
async def test_soniox_opens_a_stream_without_audio(first, reason):
    ws = FakeSocket(first)
    result = await check_key.check("soniox", KEY, connect=lambda url, **kw: ws)
    assert result.get("reason") == reason
    assert KEY not in "".join(ws.sent)


def test_command_reads_stdin_and_prints_one_json_line(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("TEZDIVE_CONFIG", str(tmp_path / "none.toml"))
    got = []

    async def fake(provider, key):
        got.append((provider, key))
        logging.getLogger("websockets.client").debug("> Authorization: Bearer %s", key)
        return {"ok": False, "reason": "wrong-key", "message": "No."}

    monkeypatch.setattr(check_key, "check", fake)
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY + "\n"))
    try:
        assert cli.main(["-vv", "check-key", "soniox"]) == cli.EXIT_FAILED
    finally:
        logging.disable(logging.NOTSET)
    out, err = capsys.readouterr()
    assert [(p, k.strip()) for p, k in got] == [("soniox", KEY)]
    assert out.count("\n") == 1 and json.loads(out)["reason"] == "wrong-key"
    assert KEY not in out + err


@pytest.mark.network
@pytest.mark.parametrize("provider", check_key.PROVIDERS)
async def test_real_services_refuse_a_made_up_key(provider):
    assert (await check_key.check(provider, "sk-not-a-real-key-000"))["reason"] == "wrong-key"
