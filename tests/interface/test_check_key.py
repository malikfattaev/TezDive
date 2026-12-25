"""`vocenna check-key`: what the setup window is told about a pasted key. No network here; the
provider answers are the real ones (bodies shortened), recorded in December 2026."""

from __future__ import annotations

import asyncio
import io
import json
import logging

import httpx
import pytest

from vocenna.interface import check_key, cli

KEY = "sk-test-do-not-print-1234"


def answers(status: int, body: str = "{}"):
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text=body)

    return httpx.MockTransport(handle), seen


@pytest.mark.parametrize(("status", "body", "reason"), [
    (200, "{}", ""),
    (401, '{"error": {"type": "authentication_error", "message": "invalid x-api-key"}}', "wrong-key"),
    (400, '{"error": {"message": "Your credit balance is too low to access the Anthropic API."}}',
     "no-credit"),
    (404, '{"error": {"type": "not_found_error", "message": "model: x"}}', ""),  # key was accepted
    (429, '{"error": {"type": "rate_limit_error"}}', ""),
    (403, "{}", "other"),
    (529, "{}", "other"),
])
async def test_what_the_answer_means(status, body, reason):
    transport, seen = answers(status, body)
    result = await check_key.check(KEY, transport=transport)
    assert result == {"ok": not reason, "reason": reason}
    assert len(seen) == 1 and KEY not in str(seen[0].url) and KEY in str(seen[0].headers.raw)


async def test_offline_and_too_slow(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("no route")

    result = await check_key.check(KEY, transport=httpx.MockTransport(refuse))
    assert result["reason"] == "offline"

    async def hang(request):
        await asyncio.sleep(30)

    monkeypatch.setattr(check_key, "LIMIT_S", 0.05)
    result = await check_key.check(KEY, transport=httpx.MockTransport(hang))
    assert result["reason"] == "offline"


@pytest.mark.parametrize("key", ["", "two words", "clé", "a\tb"])
async def test_not_a_key_is_never_sent(key):
    transport, seen = answers(200)
    assert (await check_key.check(key, transport=transport))["reason"] == "wrong-key"
    assert not seen


def test_command_reads_stdin_and_prints_one_json_line(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("VOCENNA_CONFIG", str(tmp_path / "none.toml"))
    got = []

    async def fake(key):
        got.append(key.strip())
        logging.getLogger("httpx").debug("> Authorization: Bearer %s", key)
        return {"ok": False, "reason": "wrong-key"}

    monkeypatch.setattr(check_key, "check", fake)
    monkeypatch.setattr("sys.stdin", io.StringIO(KEY + "\n"))
    try:
        assert cli.main(["-vv", "check-key"]) == cli.EXIT_FAILED
    finally:
        logging.disable(logging.NOTSET)
    out, err = capsys.readouterr()
    assert got == [KEY]
    assert out.count("\n") == 1 and json.loads(out)["reason"] == "wrong-key"
    assert KEY not in out + err


@pytest.mark.network
async def test_the_real_service_refuses_a_made_up_key():
    assert (await check_key.check("sk-not-a-real-key-000"))["reason"] == "wrong-key"
