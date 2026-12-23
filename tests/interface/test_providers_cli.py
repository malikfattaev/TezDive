"""`tezdive providers` and `tezdive check-key plugin:<id>`. No network: an httpx mock transport
answers, and every token is made up."""

from __future__ import annotations

import io
import json
import logging

import httpx
import pytest

from tezdive.interface import check_key, cli

TOKEN = "tok-test-not-real-42"

ROUTER = {
    "id": "router", "title": "Router", "auth": {"kind": "key"},
    "planner": {"format": "openai-chat", "base_url": "https://router.example.test/api/v1",
                "model": "vendor/model-a", "params": {"provider": {"sort": "latency"}}},
}
ACME = {
    "id": "acme", "title": "Acme AI", "experimental": True,
    "auth": {"kind": "oauth", "authorize_url": "https://auth.acme.test/authorize",
             "token_url": "https://auth.acme.test/token", "client_id": "tezdive-app",
             "scopes": ["openid"], "redirect_port": 53682},
    "planner": {"format": "anthropic-messages", "base_url": "https://api.acme.test", "model": "acme-large",
                "auth_header": "Authorization: Bearer {token}"},
}
RESP = {
    "id": "resp", "title": "Resp", "auth": {"kind": "key"},
    "planner": {"format": "openai-responses", "base_url": "https://resp.example.test/v1", "model": "m",
                "auth_header": "api-key: {token}"},
}


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "providers"
    for m in (ROUTER, ACME, RESP):
        (r / m["id"]).mkdir(parents=True)
        (r / m["id"] / "provider.json").write_text(json.dumps(m))
    (r / "broken").mkdir()
    (r / "broken" / "provider.json").write_text(json.dumps({"id": "broken", "title": "B"}))
    monkeypatch.setenv("TEZDIVE_PROVIDERS_DIR", str(r))
    monkeypatch.setenv("TEZDIVE_CONFIG", str(tmp_path / "none.toml"))
    return r


def test_providers_table(root, capsys):
    assert cli.main(["providers"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == f"provider plugins in {root}"
    acme = next(line for line in lines if line.strip().startswith("acme"))
    assert "Acme AI" in acme and "oauth" in acme and "anthropic-messages" in acme and "ok (experimental)" in acme
    broken = next(line for line in lines if line.strip().startswith("broken"))
    assert "invalid:" in broken and "auth: missing" in broken


def test_providers_json_for_the_app(root, capsys):
    assert cli.main(["providers", "--json"]) == cli.EXIT_OK
    data = json.loads(capsys.readouterr().out)
    by_id = {p["id"]: p for p in data["providers"]}
    assert data["dir"] == str(root) and set(by_id) == {"acme", "broken", "resp", "router"}
    acme = by_id["acme"]
    assert acme["valid"] and acme["token_env"] == "TEZDIVE_PROVIDER_TOKEN_ACME"
    assert acme["auth"]["pkce"] is True and acme["auth"]["redirect_path"] == "/callback"
    assert not by_id["broken"]["valid"] and "planner: missing" in by_id["broken"]["error"]


def test_no_plugins(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TEZDIVE_PROVIDERS_DIR", str(tmp_path / "none"))
    monkeypatch.setenv("TEZDIVE_CONFIG", str(tmp_path / "none.toml"))
    assert cli.main(["providers"]) == cli.EXIT_OK
    assert "no provider plugins in" in capsys.readouterr().out


def answers(status: int, body: str = "{}"):
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, text=body)

    return httpx.MockTransport(handle), seen


@pytest.mark.parametrize(("plugin", "url", "auth"), [
    ("router", "https://router.example.test/api/v1/chat/completions", ("authorization", f"Bearer {TOKEN}")),
    ("acme", "https://api.acme.test/v1/messages", ("authorization", f"Bearer {TOKEN}")),
    ("resp", "https://resp.example.test/v1/responses", ("api-key", TOKEN)),
])
async def test_check_key_sends_the_plugins_own_request(root, plugin, url, auth):
    transport, seen = answers(200)
    assert await check_key.check(f"plugin:{plugin}", TOKEN + "\n", transport=transport) == {"ok": True}
    req = seen[0]
    assert str(req.url) == url and req.headers[auth[0]] == auth[1]
    body = json.loads(req.content)
    assert body["model"] in ("vendor/model-a", "acme-large", "m")
    if plugin == "router":
        assert body["max_tokens"] == 1 and body["provider"] == {"sort": "latency"}
    if plugin == "acme":
        assert req.headers["anthropic-version"] and "x-api-key" not in req.headers


async def test_check_key_answers_in_the_plugins_name(root):
    transport, _ = answers(401, f'{{"error": "bad key {TOKEN}"}}')
    result = await check_key.check("plugin:router", TOKEN, transport=transport)
    assert result["reason"] == "wrong-key" and result["message"].startswith("Router did not accept")
    assert TOKEN not in json.dumps(result)
    transport, _ = answers(402)
    assert (await check_key.check("plugin:acme", TOKEN, transport=transport))["reason"] == "no-credit"


async def test_check_key_bad_plugin_and_not_a_key(root):
    transport, seen = answers(200)
    result = await check_key.check("plugin:broken", TOKEN, transport=transport)
    assert result["reason"] == "bad-plugin" and "auth: missing" in result["message"]
    assert (await check_key.check("plugin:nope", TOKEN, transport=transport))["reason"] == "bad-plugin"
    assert (await check_key.check("plugin:router", "two words", transport=transport))["reason"] == "wrong-key"
    assert not seen


async def test_check_key_python_plugin_uses_its_planner(root):
    d = root / "py"
    d.mkdir()
    (d / "provider.json").write_text(json.dumps({
        "id": "py", "title": "Py", "auth": {"kind": "key"},
        "planner": {"format": "python", "python": "planner.py"}}))
    (d / "planner.py").write_text(
        "from tezdive.decide.planners.fake import FakePlanner\n"
        "class Refused(Exception):\n    status_code = 401\n"
        "def make_planner(token, config):\n"
        "    if token != 'good-token':\n        return FakePlanner(error=Refused())\n"
        "    return FakePlanner(['done\\n'])\n")
    assert await check_key.check("plugin:py", "good-token") == {"ok": True}
    assert (await check_key.check("plugin:py", TOKEN))["reason"] == "wrong-key"


def test_command_accepts_plugin_ids(root, monkeypatch, capsys):
    got = []

    async def fake(provider, key):
        got.append((provider, key.strip()))
        return {"ok": True}

    monkeypatch.setattr(check_key, "check", fake)
    monkeypatch.setattr("sys.stdin", io.StringIO(TOKEN + "\n"))
    try:
        assert cli.main(["check-key", "plugin:router"]) == cli.EXIT_OK
    finally:
        logging.disable(logging.NOTSET)
    out, err = capsys.readouterr()
    assert got == [("plugin:router", TOKEN)] and json.loads(out) == {"ok": True} and TOKEN not in out + err
    with pytest.raises(SystemExit):
        cli.main(["check-key", "plugin:"])


def test_doctor_checks_plugin_specs(root):
    env = {"TEZDIVE_PROVIDERS_DIR": str(root)}
    assert cli.check_planner("plugin:router", env).status == "fail"
    ok = cli.check_planner("plugin:router", {**env, "TEZDIVE_PROVIDER_TOKEN_ROUTER": TOKEN})
    assert ok.status == "ok" and "vendor/model-a" in ok.detail and TOKEN not in ok.detail
