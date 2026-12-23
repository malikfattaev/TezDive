"""Provider plugins: manifest checks, credentials from the environment, header templates, the
request each format sends (SDKs against an in-memory transport, no network) and python plugins.
No real provider or account is used; every token here is made up."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tezdive.core.interfaces import ChatMessage
from tezdive.decide.planners import (
    AnthropicPlanner,
    OpenAICompatiblePlanner,
    OpenAIResponsesPlanner,
    PlannerConfigError,
    make_planner,
    parse_planner_spec,
    plugins,
)
from tezdive.decide.planners.plugins import PluginError, validate_manifest

TOKEN = "tok-test-not-real-42"
ENV_SECRET = "env-secret-must-not-leave"

KEY_PLUGIN = {
    "id": "router",
    "title": "Router",
    "subtitle": "Many models, one key",
    "auth": {"kind": "key", "key_label": "Router key", "key_url": "https://router.example.test/keys",
             "key_env": "ROUTER_API_KEY"},
    "planner": {"format": "openai-chat", "base_url": "https://router.example.test/api/v1",
                "model": "vendor/model-a", "headers": {"X-Title": "TezDive"}},
}
OAUTH_PLUGIN = {
    "id": "acme",
    "title": "Acme AI",
    "experimental": True,
    "auth": {"kind": "oauth", "authorize_url": "https://auth.acme.test/authorize",
             "token_url": "https://auth.acme.test/token", "client_id": "tezdive-app",
             "scopes": ["openid", "offline_access"], "redirect_port": 53682,
             "extra_authorize_params": {"prompt": "consent"}, "token_style": "json"},
    "planner": {"format": "anthropic-messages", "base_url": "https://api.acme.test",
                "model": "acme-large", "auth_header": "Authorization: Bearer {token}"},
}


def install(root: Path, manifest: dict, *, folder: str | None = None, files: dict[str, str] | None = None) -> Path:
    d = root / (folder or manifest["id"])
    d.mkdir(parents=True)
    (d / "provider.json").write_text(json.dumps(manifest))
    for name, text in (files or {}).items():
        (d / name).write_text(text)
    return d


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "providers"
    r.mkdir()
    monkeypatch.setenv("TEZDIVE_PROVIDERS_DIR", str(r))
    for name in list(os.environ):
        if name.startswith("TEZDIVE_PROVIDER_TOKEN_"):
            monkeypatch.delenv(name)
    return r


def with_planner(base: dict, **changes) -> dict:
    return {**base, "planner": {**base["planner"], **changes}}


# ---------------------------------------------------------------- manifest validation


def test_valid_manifests_parse(tmp_path):
    p = validate_manifest(KEY_PLUGIN)
    assert (p.id, p.title, p.experimental, p.auth.kind, p.planner.format) == (
        "router", "Router", False, "key", "openai-chat")
    o = validate_manifest(OAUTH_PLUGIN)
    assert o.auth.pkce is True and o.auth.redirect_path == "/callback" and o.auth.scopes == ("openid", "offline_access")
    summary = o.summary()
    assert summary["token_env"] == "TEZDIVE_PROVIDER_TOKEN_ACME"
    assert summary["auth"]["redirect_port"] == 53682 and summary["auth"]["scopes"] == ["openid", "offline_access"]
    assert "headers" not in json.dumps(summary["planner"])
    json.dumps(summary)  # the app reads it as JSON


@pytest.mark.parametrize(("manifest", "expected"), [
    ([], "must hold a JSON object"),
    ({**KEY_PLUGIN, "id": "Bad Id"}, "id: must be 1-40 characters"),
    ({**KEY_PLUGIN, "titel": "x"}, "titel: unknown field"),
    ({k: v for k, v in KEY_PLUGIN.items() if k != "title"}, "title: missing"),
    ({**KEY_PLUGIN, "experimental": "yes"}, "experimental: must be true or false"),
    ({**KEY_PLUGIN, "auth": {"kind": "password"}}, "auth.kind: must be one of key, oauth, none"),
    ({**KEY_PLUGIN, "auth": {"kind": "key", "redirect_port": 5000}}, 'auth.redirect_port: only used with "kind": "oauth"'),
    ({**KEY_PLUGIN, "auth": {"kind": "key", "key_env": "has space"}}, "auth.key_env"),
    (with_planner(KEY_PLUGIN, format="grpc"), "planner.format: must be one of"),
    (with_planner(KEY_PLUGIN, base_url=None), "planner.base_url: missing"),
    (with_planner(KEY_PLUGIN, base_url="http://router.example.test/v1"), "must start with https://"),
    (with_planner(KEY_PLUGIN, auth_header="Bearer {token}"), "is not \"Header-Name: value\""),
    (with_planner(KEY_PLUGIN, auth_header="Authorization: Bearer key"), "must contain {token}"),
    (with_planner(KEY_PLUGIN, headers=["x"]), "planner.headers: must be an object"),
    (with_planner(KEY_PLUGIN, max_tokens_param="limit"), "planner.max_tokens_param"),
    ({**with_planner(KEY_PLUGIN, auth_header="X-Key: {token}"), "auth": {"kind": "none"}},
     '{token} is used but "auth.kind" is "none"'),
    ({**OAUTH_PLUGIN, "auth": {"kind": "oauth"}}, "auth.authorize_url: missing"),
    ({**OAUTH_PLUGIN, "auth": {**OAUTH_PLUGIN["auth"], "redirect_port": 80}}, "auth.redirect_port: must be"),
    ({**OAUTH_PLUGIN, "auth": {**OAUTH_PLUGIN["auth"], "pkce": False}}, "auth.pkce: can be false only"),
    ({**OAUTH_PLUGIN, "auth": {**OAUTH_PLUGIN["auth"], "scopes": "openid email"}}, "auth.scopes"),
    ({**OAUTH_PLUGIN, "auth": {**OAUTH_PLUGIN["auth"], "token_style": "xml"}}, "auth.token_style"),
    ({**KEY_PLUGIN, "planner": {"format": "python", "python": "../evil.py"}}, "must be a .py file inside"),
    ({**KEY_PLUGIN, "planner": {"format": "python"}}, "planner.python: missing"),
])
def test_manifest_errors_say_what_to_fix(manifest, expected):
    with pytest.raises(PluginError) as e:
        validate_manifest(manifest)
    assert expected in str(e.value)


def test_every_problem_is_listed_at_once():
    bad = {"id": "x", "auth": {"kind": "oauth"}, "planner": {"format": "openai-chat"}}
    msg = str(pytest.raises(PluginError, validate_manifest, bad).value)
    for part in ("title: missing", "auth.token_url: missing", "auth.client_id: missing", "planner.base_url: missing"):
        assert part in msg


def test_localhost_http_and_comment_fields_are_fine():
    m = with_planner(KEY_PLUGIN, base_url="http://localhost:8080/v1")
    m["_comment"] = "notes for the author"
    assert validate_manifest(m).planner.base_url == "http://localhost:8080/v1"


def test_folder_must_match_id_and_python_file_must_exist(root):
    d = install(root, KEY_PLUGIN, folder="other")
    with pytest.raises(PluginError, match="must match the folder name 'other'"):
        validate_manifest(KEY_PLUGIN, d)
    py = {**KEY_PLUGIN, "id": "py", "planner": {"format": "python", "python": "planner.py"}}
    with pytest.raises(PluginError, match="planner.py not found"):
        validate_manifest(py, install(root, py))


def test_discover_lists_valid_and_invalid_without_running_code(root, tmp_path):
    install(root, KEY_PLUGIN)
    (install(root, {"id": "broken"}, folder="broken") / "provider.json").write_text("{ not json")
    marker = tmp_path / "ran"
    py = {**KEY_PLUGIN, "id": "pyplug", "planner": {"format": "python", "python": "planner.py"}}
    install(root, py, files={"planner.py": f"open({str(marker)!r}, 'w').write('x')\n"})
    (root / "empty-folder").mkdir()
    entries = plugins.discover()
    assert [(e.id, e.plugin is not None) for e in entries] == [("broken", False), ("pyplug", True), ("router", True)]
    assert "not valid JSON (line 1" in entries[0].error
    assert not marker.exists()


def test_unknown_plugin_names_the_installed_ones(root):
    install(root, KEY_PLUGIN)
    with pytest.raises(PluginError, match=r'no provider plugin "nope".*installed: router'):
        make_planner("plugin:nope", env={"TEZDIVE_PROVIDERS_DIR": str(root)})
    with pytest.raises(PlannerConfigError, match="needs a plugin id"):
        make_planner("plugin:", env={"TEZDIVE_PROVIDERS_DIR": str(root)})


# ---------------------------------------------------------------- credentials


def test_token_env_name():
    assert plugins.token_env_name("my-co.ai") == "TEZDIVE_PROVIDER_TOKEN_MY_CO_AI"


def test_token_from_app_env_beats_key_env_and_missing_token_says_how():
    p = validate_manifest(KEY_PLUGIN)
    assert plugins.find_token(p, {"ROUTER_API_KEY": "k2"}) == "k2"
    assert plugins.find_token(p, {"ROUTER_API_KEY": "k2", "TEZDIVE_PROVIDER_TOKEN_ROUTER": " k1\n"}) == "k1"
    with pytest.raises(PluginError, match="TEZDIVE_PROVIDER_TOKEN_ROUTER or ROUTER_API_KEY"):
        plugins.find_token(p, {"TEZDIVE_PROVIDER_TOKEN_ROUTER": "  "})
    with pytest.raises(PluginError, match="sign in from TezDive's Settings"):
        plugins.find_token(validate_manifest(OAUTH_PLUGIN), {})
    none = {**KEY_PLUGIN, "auth": {"kind": "none"}}
    assert plugins.find_token(validate_manifest(none), {}) == ""


# ---------------------------------------------------------------- header templates


def test_headers_default_to_bearer_and_keep_sdk_headers_off():
    h = plugins.plugin_headers(validate_manifest(KEY_PLUGIN), TOKEN)
    assert h == {"X-Title": "TezDive", "Authorization": f"Bearer {TOKEN}",
                 "OpenAI-Organization": None, "OpenAI-Project": None}


def test_custom_auth_header_drops_the_sdk_authorization():
    m = with_planner(KEY_PLUGIN, format="openai-responses", auth_header="api-key: {token}",
                     headers={"x-session": "s-{token}-{model}"})
    h = plugins.plugin_headers(validate_manifest(m), TOKEN)
    assert h["api-key"] == TOKEN and h["Authorization"] is None
    assert h["x-session"] == f"s-{TOKEN}-{{model}}"  # only {token} is a placeholder


def test_anthropic_default_is_x_api_key_and_names_are_canonical():
    m = with_planner(OAUTH_PLUGIN, auth_header=None)
    h = plugins.plugin_headers(validate_manifest({**m, "auth": {"kind": "key"}}), TOKEN)
    assert h == {"X-Api-Key": TOKEN, "Authorization": None}
    m = with_planner(OAUTH_PLUGIN, auth_header="authorization: Bearer {token}")
    h = plugins.plugin_headers(validate_manifest(m), TOKEN)
    assert h == {"Authorization": f"Bearer {TOKEN}", "X-Api-Key": None}


def test_no_auth_sends_no_credential():
    m = {**KEY_PLUGIN, "auth": {"kind": "none"}}
    assert plugins.plugin_headers(validate_manifest(m), "")["Authorization"] is None


# ---------------------------------------------------------------- specs and adapters


def test_specs_pick_the_adapter_and_model(root):
    install(root, KEY_PLUGIN)
    install(root, OAUTH_PLUGIN)
    install(root, with_planner({**KEY_PLUGIN, "id": "resp"}, format="openai-responses", model=None))
    env = {"TEZDIVE_PROVIDERS_DIR": str(root), "TEZDIVE_PROVIDER_TOKEN_ROUTER": TOKEN,
           "TEZDIVE_PROVIDER_TOKEN_ACME": TOKEN, "TEZDIVE_PROVIDER_TOKEN_RESP": TOKEN}
    p = make_planner("plugin:router", env=env)
    assert isinstance(p, OpenAICompatiblePlanner) and p.model == "vendor/model-a" and p.name == "plugin:router:vendor/model-a"
    assert p.base_url == "https://router.example.test/api/v1" and p._client is None
    p = make_planner("plugin:router:org/model:free", env=env)
    assert p.model == "org/model:free"
    p = make_planner("plugin:acme", env=env)
    assert isinstance(p, AnthropicPlanner) and p.base_url == "https://api.acme.test"
    p = make_planner(None, env={**env, "TEZDIVE_PLANNER": "plugin:resp:m9"})
    assert isinstance(p, OpenAIResponsesPlanner) and p.model == "m9"
    with pytest.raises(PluginError, match='names no model: use "plugin:resp:<model>"'):
        make_planner("plugin:resp", env=env)
    s = parse_planner_spec("plugin:router", env)
    assert (s.provider, s.kind, s.model, s.api_key) == ("plugin:router", "plugin", "vendor/model-a", TOKEN)
    with pytest.raises(PluginError, match="needs a credential"):
        parse_planner_spec("plugin:router", {"TEZDIVE_PROVIDERS_DIR": str(root)})


MSGS = [ChatMessage("system", "SYS"), ChatMessage("user", "open Notes", images=[b"\x89PNG\r\n\x1a\nx"])]


def _sse(events: list[tuple[str, dict]]) -> bytes:
    return "".join(f"event: {t}\ndata: {json.dumps(d)}\n\n" for t, d in events).encode()


def _transport(mod, body: bytes, seen: list):
    def handle(request):
        seen.append(request)
        return mod.Response(200, content=body, headers={"content-type": "text/event-stream"})

    return mod.AsyncClient(transport=mod.MockTransport(handle))


async def test_openai_chat_request_on_the_wire(root, monkeypatch):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("openai")
    monkeypatch.setenv("OPENAI_API_KEY", ENV_SECRET)
    monkeypatch.setenv("OPENAI_ORG_ID", "org-env")
    install(root, with_planner(KEY_PLUGIN, params={"provider": {"sort": "latency"}}))
    monkeypatch.setenv("TEZDIVE_PROVIDER_TOKEN_ROUTER", TOKEN)
    body = (b'data: {"id":"c","object":"chat.completion.chunk","created":1,"model":"m",'
            b'"choices":[{"index":0,"delta":{"content":"done\\n"}}]}\n\ndata: [DONE]\n\n')
    seen: list = []
    p = make_planner("plugin:router", http_client=_transport(httpx, body, seen))
    assert "".join([c async for c in p.stream(MSGS, max_tokens=40)]) == "done\n"
    req = seen[0]
    assert str(req.url) == "https://router.example.test/api/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {TOKEN}" and req.headers["x-title"] == "TezDive"
    assert "openai-organization" not in req.headers and ENV_SECRET not in str(req.headers.raw)
    sent = json.loads(req.content)
    assert sent["model"] == "vendor/model-a" and sent["max_tokens"] == 40 and sent["stream"] is True
    assert sent["provider"] == {"sort": "latency"}
    assert sent["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


async def test_openai_responses_request_on_the_wire(root, monkeypatch):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("openai")
    monkeypatch.setenv("OPENAI_API_KEY", ENV_SECRET)
    install(root, with_planner(KEY_PLUGIN, format="openai-responses", auth_header="api-key: {token}"))
    monkeypatch.setenv("ROUTER_API_KEY", TOKEN)
    body = _sse([("response.output_text.delta", {"type": "response.output_text.delta", "sequence_number": 0,
                  "delta": "done\n", "item_id": "i", "output_index": 0, "content_index": 0, "logprobs": []})])
    seen: list = []
    p = make_planner("plugin:router", http_client=_transport(httpx, body, seen))
    assert "".join([c async for c in p.stream(MSGS)]) == "done\n"
    req = seen[0]
    assert str(req.url) == "https://router.example.test/api/v1/responses"
    assert req.headers["api-key"] == TOKEN and "authorization" not in req.headers
    sent = json.loads(req.content)
    assert sent["instructions"] == "SYS" and sent["input"][0]["content"][1]["type"] == "input_image"


async def test_anthropic_messages_request_on_the_wire(root, monkeypatch):
    pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")  # what this anthropic SDK is built on
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_SECRET)
    install(root, with_planner(OAUTH_PLUGIN, headers={"anthropic-beta": "x-2026"}))
    monkeypatch.setenv("TEZDIVE_PROVIDER_TOKEN_ACME", TOKEN)
    msg = {"id": "m", "type": "message", "role": "assistant", "model": "acme-large", "content": [],
           "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 9, "output_tokens": 1}}
    body = _sse([
        ("message_start", {"type": "message_start", "message": msg}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "done\n"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 2}}),
        ("message_stop", {"type": "message_stop"}),
    ])
    seen: list = []
    p = make_planner("plugin:acme", http_client=_transport(httpx2, body, seen))
    assert "".join([c async for c in p.stream(MSGS)]) == "done\n"
    req = seen[0]
    assert str(req.url) == "https://api.acme.test/v1/messages"
    assert req.headers["authorization"] == f"Bearer {TOKEN}" and req.headers["anthropic-beta"] == "x-2026"
    assert "x-api-key" not in req.headers and ENV_SECRET not in str(req.headers.raw)
    sent = json.loads(req.content)
    assert sent["model"] == "acme-large" and sent["system"][0]["text"] == "SYS"
    assert p.last_usage["output"] == 2


# ---------------------------------------------------------------- python plugins

PY_OK = '''
from tezdive.decide.planners.fake import FakePlanner

def make_planner(token, config):
    p = FakePlanner(["done\\n"])
    p.seen = (token, config)
    return p
'''


def py_manifest(pid: str = "pyplug") -> dict:
    return {"id": pid, "title": "Py", "auth": {"kind": "key"},
            "planner": {"format": "python", "python": "planner.py", "model": "tiny",
                        "headers": {"X-Key": "{token}"}}}


def test_python_plugin_gets_token_and_config(root):
    install(root, py_manifest(), files={"planner.py": PY_OK})
    p = make_planner("plugin:pyplug", env={"TEZDIVE_PROVIDERS_DIR": str(root), "TEZDIVE_PROVIDER_TOKEN_PYPLUG": TOKEN})
    token, config = p.seen
    assert token == TOKEN and config["model"] == "tiny" and config["headers"] == {"X-Key": TOKEN}
    assert config["folder"] == str(root / "pyplug") and p.name == "fake"
    import sys

    assert sys.modules[type(p).__module__]  # FakePlanner's own module, untouched
    assert "tezdive_provider_pyplug" in sys.modules


@pytest.mark.parametrize(("code", "expected"), [
    ("def make_planner(token, config):\n    raise RuntimeError('bad key ' + token)\n",
     "make_planner failed: RuntimeError: bad key ***"),
    (f"raise ValueError('import time {TOKEN}')\n", "planner.py failed to load: ValueError: import time ***"),
    ("def make_planner(:\n", "planner.py failed to load: SyntaxError"),
    ("x = 1\n", "has no make_planner(token, config) function"),
    ("def make_planner(token, config):\n    return object()\n", "returned object, not a"),
])
def test_python_plugin_errors_are_plain_messages(root, code, expected):
    install(root, py_manifest("pybad"), files={"planner.py": code})
    with pytest.raises(PluginError) as e:
        make_planner("plugin:pybad", env={"TEZDIVE_PROVIDERS_DIR": str(root), "TEZDIVE_PROVIDER_TOKEN_PYBAD": TOKEN})
    assert str(e.value).startswith('provider plugin "pybad": ')
    assert expected in str(e.value) and TOKEN not in str(e.value)


# ---------------------------------------------------------------- the documented examples

EXAMPLES = Path(__file__).resolve().parents[2] / "docs" / "providers" / "examples"


@pytest.mark.parametrize("name", ["openrouter", "oauth-template"])
def test_documented_examples_are_valid(name):
    folder = EXAMPLES / name
    p = plugins._read(folder / "provider.json")
    assert p.id == name


def test_redirect_host_is_checked():
    assert validate_manifest(OAUTH_PLUGIN).auth.redirect_host == "127.0.0.1"
    m = {**OAUTH_PLUGIN, "auth": {**OAUTH_PLUGIN["auth"], "redirect_host": "example.com"}}
    with pytest.raises(PluginError, match="auth.redirect_host"):
        validate_manifest(m)
