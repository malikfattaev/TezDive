"""Does an API key work? `tezdive check-key <provider>` for the app's setup window.

`chatgpt` is not a key but the access token of a ChatGPT sign-in (TezDive.app's "Continue with
ChatGPT"): it lists the plan's models, picks one, sends the smallest request and answers with the
model too, so the app can set the planner.

One smallest possible real request per provider, because listing models also succeeds for an
account with no credit. The answers are our own sentences: providers quote parts of the key in
theirs. OpenAI and OpenRouter "no credit" follow their documentation and were not seen live.

`claude-code[:<model>]` needs no key: it checks that the `claude` program is there and signed in
with one tiny real request through the Claude Code planner, and answers with the model it used.

`plugin:<id>` checks a provider plugin's credential (docs/providers/README.md) the same way: one
smallest request in the plugin's own format, with its own headers. A "python" plugin is asked
for one short answer through its planner. A plugin that cannot be used answers "bad-plugin".
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

LIMIT_S = 4.2  # the app is promised an answer within 5 s, starting Python included

NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "openrouter": "OpenRouter", "soniox": "Soniox",
         "chatgpt": "ChatGPT", "claude-code": "Claude Code"}
CHATGPT_LIMIT_S = 12.0  # two requests and a model's first event; the app waits 15 s
CLAUDE_CODE_LIMIT_S = 20.0  # starting Claude Code (~0.5 s) and one short answer (1-3 s), with room
PROVIDERS = tuple(NAMES)

_HELLO = [{"role": "user", "content": "hi"}]
# provider -> (url, body). A model that no longer exists is answered with 404, after the key
# has been accepted, so an old name here does not turn a good key into a bad one.
_REQUESTS: dict[str, tuple[str, dict[str, Any]]] = {
    "anthropic": ("https://api.anthropic.com/v1/messages",
                  {"model": "claude-haiku-5-5", "max_tokens": 1, "messages": _HELLO}),
    "openai": ("https://api.openai.com/v1/chat/completions",
               {"model": "gpt-5.4-mini", "max_completion_tokens": 16, "messages": _HELLO}),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions",
                   {"model": "openrouter/auto", "max_tokens": 1, "messages": _HELLO}),
}


def _result(provider: str, reason: str | None) -> dict[str, Any]:
    return _named_result(NAMES[provider], reason)


def _named_result(name: str, reason: str | None) -> dict[str, Any]:
    if reason is None:
        return {"ok": True}
    message = {
        "wrong-key": f"{name} did not accept this key. Copy the whole key and paste it again.",
        "no-credit": f"The key is right, but this {name} account has no credit. Add credit and try again.",
        "offline": f"Could not reach {name}. Check your internet connection and try again.",
        "other": f"{name} could not check this key right now. Try again in a minute.",
    }[reason]
    return {"ok": False, "reason": reason, "message": message}


def _reason(status: int, text: str) -> str | None:
    """None when the key was accepted, whatever else the provider thought of the request."""
    if status == 401:
        return "wrong-key"
    if status == 402 or "insufficient_quota" in text or "credit balance" in text:
        return "no-credit"
    if status == 403 or status >= 500:
        return "other"
    return None


async def _ask_http(provider: str, key: str, transport: Any) -> str | None:
    import httpx

    url, body = _REQUESTS[provider]
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"} if provider == "anthropic" \
        else {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(transport=transport, timeout=LIMIT_S) as client:
        r = await client.post(url, headers=headers, json=body)
    return _reason(r.status_code, r.text)


async def _ask_soniox(key: str, connect: Callable[..., Any] | None) -> str | None:
    """Open a stream, send no audio: the first message already says whether the key is good."""
    from ..hear.soniox import URL, build_config

    if connect is None:
        from websockets import connect
    async with connect(URL, additional_headers={"Authorization": f"Bearer {key}"}, close_timeout=0.2) as ws:
        await ws.send(json.dumps(build_config(sample_rate=16000, language_hints=["en"], terms=[])))
        await ws.send("")
        first = json.loads(await ws.recv())
    return _reason(int(first.get("error_code") or 200), str(first.get("error_message") or ""))


async def _ask_chatgpt(token: str, transport: Any) -> dict[str, Any]:
    """The plan's models, then one tiny streamed request with the chosen one: admitted (its first
    event is not a failure) means the plan can be used. Nothing is stored at OpenAI (store false)."""
    import httpx

    from ..decide.planners import chatgpt as plan

    async with httpx.AsyncClient(transport=transport, timeout=CHATGPT_LIMIT_S) as client:
        model = plan.choose_model(await plan.list_models(client, token))
        if model is None:
            return {"ok": False, "reason": "other", "message": "Your ChatGPT plan lists no models TezDive can use."}
        body = {"model": model, "input": [{"type": "message", "role": "user",
                                           "content": [{"type": "input_text", "text": "hi"}]}],
                "store": False, "stream": True}
        headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
        async with client.stream("POST", f"{plan.API}/responses", headers=headers, json=body) as r:
            if r.status_code != 200:
                raise plan.failure(r.status_code, (await r.aread()).decode("utf-8", "replace"))
            async for line in r.aiter_lines():
                for event in plan.events([line]):
                    if event.get("type") in ("response.failed", "error"):
                        raise plan.failure(0, json.dumps(event))
                    return {"ok": True, "model": model}  # admitted: no need to wait for the answer
    return {"ok": False, "reason": "other", "message": "ChatGPT ended the answer without a word."}


def _chatgpt_result(e: Exception) -> dict[str, Any]:
    from ..decide.planners.chatgpt import LIMIT, NOT_ELIGIBLE, SIGN_IN_AGAIN, ChatGPTError

    if not isinstance(e, ChatGPTError):
        return {"ok": False, "reason": "other", "message": "ChatGPT could not be checked right now. Try again in a minute."}
    reason = {SIGN_IN_AGAIN: "wrong-key", NOT_ELIGIBLE: "not-eligible", LIMIT: "limit"}.get(str(e), "other")
    return {"ok": False, "reason": reason, "message": str(e)}


def _not_a_key(key: str) -> bool:
    return not key or not key.isascii() or not key.isprintable() or " " in key


async def check_claude_code(model: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Is `claude` installed and signed in? One tiny real request on the owner's Claude plan."""
    from ..core.interfaces import ChatMessage
    from ..decide.planners import claude_code as cc

    if cc.find_claude(env) is None:
        return {"ok": False, "reason": "not-installed", "message": cc.NOT_INSTALLED}
    planner = cc.ClaudeCodePlanner(model, env=env, timeout_s=CLAUDE_CODE_LIMIT_S, spare=False)
    reasons = {cc.NOT_INSTALLED: "not-installed", cc.NOT_SIGNED_IN: "not-signed-in", cc.LIMIT: "limit"}
    try:
        async with asyncio.timeout(CLAUDE_CODE_LIMIT_S):
            async for _ in planner.stream([ChatMessage("system", "Reply with one word."),
                                           ChatMessage("user", "hi")]):
                pass
        return {"ok": True, "model": planner.resolved_model or model}
    except TimeoutError:
        return {"ok": False, "reason": "offline", "message": f"Claude Code did not answer within "
                f"{CLAUDE_CODE_LIMIT_S:.0f} s. Check your internet connection and try again."}
    except cc.ClaudeCodeError as e:
        return {"ok": False, "reason": reasons.get(str(e), "other"), "message": str(e)}
    finally:
        await planner.aclose()


async def check(provider: str, key: str, *, transport: Any = None,
                connect: Callable[..., Any] | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    """`transport` (httpx), `connect` (websockets) and `env` (Claude Code) are injected in tests."""
    import httpx

    if provider == "claude-code" or provider.startswith("claude-code:"):
        return await check_claude_code(provider.partition(":")[2].strip() or "sonnet", env)
    key = key.strip()
    if provider.startswith("plugin:"):
        return await _check_plugin(provider.partition(":")[2], key, transport)
    if _not_a_key(key):
        return _result(provider, "wrong-key")
    if provider == "chatgpt":
        try:
            async with asyncio.timeout(CHATGPT_LIMIT_S):
                return await _ask_chatgpt(key, transport)
        except (TimeoutError, OSError, httpx.TransportError):
            return _result(provider, "offline")
        except Exception as e:  # noqa: BLE001 - our own sentences only
            return _chatgpt_result(e)
    try:
        async with asyncio.timeout(LIMIT_S):
            if provider == "soniox":
                return _result(provider, await _ask_soniox(key, connect))
            return _result(provider, await _ask_http(provider, key, transport))
    except (TimeoutError, OSError, httpx.TransportError):
        return _result(provider, "offline")
    except Exception:  # noqa: BLE001 - the text of the error could quote the request
        return _result(provider, "other")


# ---------------------------------------------------------------- provider plugins


def _bad_plugin(message: str) -> dict[str, Any]:
    return {"ok": False, "reason": "bad-plugin", "message": message}


def plugin_request(plugin: Any, key: str) -> tuple[str, dict[str, str], dict[str, Any]]:
    """(url, headers, body) of the smallest request in the plugin's format. The URLs are the
    ones the SDKs build from the same base_url."""
    from ..decide.planners.plugins import plugin_headers

    spec = plugin.planner
    base = (spec.base_url or "").rstrip("/")
    headers = {k: v for k, v in plugin_headers(plugin, key).items() if v is not None}
    hello = [{"role": "user", "content": "hi"}]
    if spec.format == "anthropic-messages":
        if not any(k.lower() == "anthropic-version" for k in headers):
            headers["anthropic-version"] = "2023-06-01"
        url, body = f"{base}/v1/messages", {"model": spec.model, "max_tokens": 1, "messages": hello}
    elif spec.format == "openai-chat":
        limit = 16 if spec.max_tokens_param == "max_completion_tokens" else 1
        url, body = f"{base}/chat/completions", {"model": spec.model, spec.max_tokens_param: limit,
                                                 "messages": hello}
    else:
        url, body = f"{base}/responses", {"model": spec.model, "input": "hi", "max_output_tokens": 16,
                                          "store": False}
    return url, headers, {**spec.params, **body}


async def _check_plugin(plugin_id: str, key: str, transport: Any) -> dict[str, Any]:
    import httpx

    from ..decide.planners import plugins

    try:
        plugin = plugins.load_plugin(plugin_id.strip().lower())
    except plugins.PluginError as e:
        return _bad_plugin(str(e))
    name = plugin.title
    if plugin.auth.kind == "none":
        key = ""
    elif _not_a_key(key):
        return _named_result(name, "wrong-key")
    fmt = plugin.planner.format
    if fmt != "python" and not plugin.planner.model:
        return _bad_plugin(f'provider plugin "{plugin.id}" names no model in its planner section, '
                           "so its key cannot be checked")
    try:
        async with asyncio.timeout(LIMIT_S):
            if fmt == "python":
                planner = plugins.build_planner(plugin, plugin.planner.model or "", key)
                return _named_result(name, await _ask_planner(planner))
            url, headers, body = plugin_request(plugin, key)
            async with httpx.AsyncClient(transport=transport, timeout=LIMIT_S) as client:
                r = await client.post(url, headers=headers, json=body)
            return _named_result(name, _reason(r.status_code, r.text))
    except plugins.PluginError as e:
        return _bad_plugin(str(e))
    except (TimeoutError, OSError, httpx.TransportError):
        return _named_result(name, "offline")
    except Exception:  # noqa: BLE001 - the text of the error could quote the request
        return _named_result(name, "other")


async def _ask_planner(planner: Any) -> str | None:
    """One short answer through a plugin's own planner. Errors that carry an HTTP status are
    read like a direct request; connection errors mean offline."""
    from ..core.interfaces import ChatMessage

    stream = planner.stream([ChatMessage("user", "hi")], max_tokens=16)
    try:
        async for _ in stream:
            break
    except Exception as e:  # noqa: BLE001
        status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
        if isinstance(status, int):
            return _reason(status, str(getattr(e, "body", "") or ""))
        if isinstance(e, OSError) or type(e).__name__ in ("APIConnectionError", "APITimeoutError"):
            return "offline"
        return "other"
    finally:
        close = getattr(stream, "aclose", None)
        if close is not None:
            await close()
    return None
