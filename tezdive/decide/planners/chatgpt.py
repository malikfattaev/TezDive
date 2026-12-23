"""The user's ChatGPT plan as the planner ("Continue with ChatGPT" in TezDive.app).

OpenAI's Sign in with ChatGPT for open-source, locally run apps
(developers.openai.com/siwc/token-sharing-open-source): the app signs the user in, keeps the
tokens in the Keychain, refreshes them, and gives this process only a short-lived access token,
through the environment (`TEZDIVE_CHATGPT_TOKEN`). Nothing here refreshes, stores or logs it.

The Responses API on this route has its own rules (models-and-inference, preview-limitations):
`store` false and `stream` true on every request; the whole conversation in `input`; system text
in `instructions` (a message with role "system" is refused); none of `max_output_tokens`,
`temperature`, `top_p`, `user`, `metadata`... ; a request counts only once `response.completed`
arrives. Images go as `input_image` data URLs. Errors carry `subscription_sharing_*` codes,
turned into our own sentences here (errors-and-recovery).

Plain httpx, no SDK: the base install has it. Not run against the real service by the team
(no one signed in); the request and event shapes follow OpenAI's pages and Mode's working client.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from ...core.interfaces import ChatMessage, Planner
from .base import image_media_type, png_b64, system_text

log = logging.getLogger(__name__)

API = "https://api.openai.com/v1"
TOKEN_ENV = "TEZDIVE_CHATGPT_TOKEN"
USAGE_PAGE = "https://chatgpt.com/settings/usage"

SIGN_IN_AGAIN = "ChatGPT needs you to sign in again: open TezDive's Settings, AI."
NOT_ELIGIBLE = "Your ChatGPT plan can't be used with TezDive. Use an API key in Settings instead."
LIMIT = "TezDive's share of your ChatGPT plan is used up for now. Review your plan or this app's limit in ChatGPT settings."
BUSY = "ChatGPT can't take requests from TezDive right now. Try again in a minute."


class ChatGPTError(RuntimeError):
    """A plain sentence for the user; `code` is OpenAI's error code when it sent one."""

    def __init__(self, message: str, *, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status, self.code = status, code


def _code(body: str) -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    err = data.get("error") or (data.get("response") or {}).get("error") or data
    return str(err.get("code") or "") if isinstance(err, dict) else ""


def failure(status: int, body: str) -> ChatGPTError:
    """Our sentence for an answer that is not a stream. The body is never quoted: it can echo
    the request."""
    code = _code(body)
    if code in ("subscription_sharing_usage_limit_exceeded",) or (status == 429 and not code):
        return ChatGPTError(LIMIT, status=status, code=code)
    if code == "subscription_sharing_user_not_eligible":
        return ChatGPTError(NOT_ELIGIBLE, status=status, code=code)
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable") or status == 503:
        return ChatGPTError(BUSY, status=status, code=code)
    if code == "subscription_sharing_invalid_user" or status == 401:
        return ChatGPTError(SIGN_IN_AGAIN, status=status, code=code)
    if code == "subscription_sharing_unsupported_capability":
        return ChatGPTError("ChatGPT refused part of TezDive's request (an unsupported option).", status=status, code=code)
    detail = f"HTTP {status}" + (f", {code}" if code else "")
    return ChatGPTError(f"ChatGPT could not answer ({detail}).", status=status, code=code)


def split_model(spec: str) -> tuple[str, str]:
    """"gpt-6.1-terra@low": the model and the reasoning effort to ask for ("" for the model's own)."""
    model, _, effort = spec.partition("@")
    return model.strip(), effort.strip().lower() if effort.strip().isalpha() else ""


def to_responses_input(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    """TezDive's turns as Responses input items. System messages are left out (they go in
    `instructions`); a user's screenshots ride along as input_image data URLs."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            continue
        role = "assistant" if m.role == "assistant" else "user"
        content: list[dict[str, Any]] = []
        if m.text:
            content.append({"type": "output_text" if role == "assistant" else "input_text", "text": m.text})
        if role == "user":
            for img in m.images:
                content.append({"type": "input_image",
                                "image_url": f"data:{image_media_type(img)};base64,{png_b64(img)}"})
        if not content:
            content.append({"type": "output_text" if role == "assistant" else "input_text", "text": "(empty)"})
        out.append({"type": "message", "role": role, "content": content})
    return out


def request_body(model: str, messages: list[ChatMessage]) -> dict[str, Any]:
    name, effort = split_model(model)
    body: dict[str, Any] = {"model": name, "input": to_responses_input(messages), "store": False, "stream": True}
    if instructions := system_text(messages):
        body["instructions"] = instructions
    if effort:
        body["reasoning"] = {"effort": effort}
    return body


def usage(response: dict[str, Any]) -> dict[str, int] | None:
    """Tokens in the shape the other planners use. OpenAI counts cached input inside
    input_tokens; here it is split out, as Anthropic reports it."""
    u = response.get("usage")
    if not isinstance(u, dict):
        return None
    cached = int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    return {"input": max(0, int(u.get("input_tokens") or 0) - cached), "cache_read": cached,
            "cache_write": 0, "output": int(u.get("output_tokens") or 0)}


def events(lines: list[str]) -> list[dict[str, Any]]:
    """`data:` lines of a server-sent event stream, parsed (for tests and the check)."""
    out = []
    for line in lines:
        if line.startswith("data:") and (data := line[5:].strip()) and data != "[DONE]":
            try:
                out.append(json.loads(data))
            except ValueError:
                continue
    return out


class ChatGPTPlanner(Planner):
    """Streams the planner's text from the user's ChatGPT plan.

    `token` is the access token the app gave this process; `transport` (httpx) is for tests.
    `max_tokens` is ignored: this route refuses an output limit."""

    def __init__(self, model: str, *, token: str | None, base_url: str | None = None, name: str | None = None,
                 timeout_s: float = 60.0, transport: Any = None) -> None:
        self.model = model
        self._token = token or ""
        self.base_url = (base_url or API).rstrip("/")
        self.name = name or f"chatgpt:{model}"
        self.timeout_s = timeout_s
        self._transport = transport
        self._client: Any = None

    def __repr__(self) -> str:  # never the token
        return f"ChatGPTPlanner({self.name!r})"

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.AsyncClient(transport=self._transport, timeout=self.timeout_s)
        return self._client

    def _headers(self) -> dict[str, str]:
        if not self._token:
            raise ChatGPTError(SIGN_IN_AGAIN)
        return {"Authorization": f"Bearer {self._token}", "Accept": "text/event-stream"}

    last_usage: dict[str, int] | None = None  # tokens of the newest stream() call

    async def stream(self, messages: list[ChatMessage], *, max_tokens: int = 800) -> AsyncIterator[str]:
        self.last_usage = None
        client = self._get_client()
        body = request_body(self.model, messages)
        async with client.stream("POST", f"{self.base_url}/responses", headers=self._headers(), json=body) as r:
            if r.status_code != 200:
                raise failure(r.status_code, (await r.aread()).decode("utf-8", "replace"))
            finished = False
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                for event in events([line]):
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        if text := event.get("delta"):
                            yield str(text)
                    elif kind in ("response.completed", "response.incomplete"):
                        response = event.get("response") or {}
                        self.last_usage = usage(response)
                        if kind == "response.incomplete":
                            log.warning("%s: answer incomplete (%s)", self.name,
                                        (response.get("incomplete_details") or {}).get("reason", "no reason given"))
                        finished = True
                    elif kind in ("response.failed", "error"):
                        raise failure(0, json.dumps(event))
                if finished:
                    break
            if not finished:
                raise ChatGPTError("ChatGPT stopped before finishing its answer.")

    async def warm(self) -> None:
        """Open the pooled HTTPS connection with the plan's model list. Best effort."""
        try:
            await self._get_client().get(f"{self.base_url}/models", headers=self._headers())
        except Exception as e:  # noqa: BLE001 - an optimisation only; the message has no token
            log.debug("chatgpt warm-up failed: %s", type(e).__name__)


async def list_models(client: Any, token: str, base_url: str = API) -> list[str]:
    """The plan's models, in the server's order, as `model` slugs (only those to be listed)."""
    r = await client.get(f"{base_url}/models", headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        raise failure(r.status_code, r.text)
    data = r.json()
    entries = (data.get("models") or data.get("data") or []) if isinstance(data, dict) else []
    out = []
    for e in entries:
        if not isinstance(e, dict) or e.get("visibility", "list") != "list":
            continue
        slug = e.get("slug") or e.get("id")
        if isinstance(slug, str) and slug:
            out.append(slug)
    return out


PREFERRED = ("gpt-6.1-terra",)  # what TezDive uses with an OpenAI key; quick enough for steps


def choose_model(slugs: list[str]) -> str | None:
    for want in PREFERRED:
        if want in slugs:
            return want
    return next((s for s in slugs if "terra" in s), None) or (slugs[0] if slugs else None)
