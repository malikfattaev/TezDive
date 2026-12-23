"""OpenAI Responses API planner (`POST {base_url}/responses`, streamed).

For servers that speak the Responses API rather than chat completions; provider plugins use it
with `"format": "openai-responses"`. The system prompt goes in `instructions`, screenshots as
`input_image` parts with a data URL, earlier planner turns as assistant messages. Nothing is
stored on the server (`store: false`) unless `extra` says otherwise.

Text comes from `response.output_text.delta` events; token counts from the final
`response.completed` (or `response.incomplete`) event. A `response.failed` or `error` event
raises RuntimeError with the server's message.

The `openai` SDK is imported lazily (the `llm` extra). Not yet run against a real server.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from ...core.interfaces import ChatMessage, Planner
from .base import image_media_type, png_b64, split_headers, system_text
from .openai_compat import omitted_headers, openai_client

log = logging.getLogger(__name__)


def to_responses_input(messages: list[ChatMessage]) -> tuple[str, list[dict[str, Any]]]:
    """Returns (instructions, input items)."""
    items: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            continue
        if m.role == "user":
            parts: list[dict[str, Any]] = [{"type": "input_text", "text": m.text or "(empty)"}]
            for img in m.images:
                url = f"data:{image_media_type(img)};base64,{png_b64(img)}"
                parts.append({"type": "input_image", "image_url": url})
            items.append({"role": "user", "content": parts})
        else:
            items.append({"role": m.role, "content": m.text or "(empty)"})
    return system_text(messages), items


class OpenAIResponsesPlanner(Planner):
    """Example: `OpenAIResponsesPlanner("gpt-5.4-mini", base_url="https://api.example.com/v1",
    api_key=token)`. `headers`, `http_client`, `client` and `extra` work as in
    OpenAICompatiblePlanner (`extra` is merged into every request body)."""

    def __init__(
        self,
        model: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        name: str | None = None,
        temperature: float | None = None,
        extra: dict[str, Any] | None = None,
        timeout_s: float = 60.0,
        client: Any = None,
        headers: dict[str, str | None] | None = None,
        http_client: Any = None,
    ) -> None:
        self.model = model
        self.base_url = base_url
        self.api_key = api_key
        self.name = name or f"openai-responses:{model}"
        self.temperature = temperature
        self.extra = dict(extra or {})
        self.timeout_s = timeout_s
        self._client = client
        self.headers, self._omit_headers = split_headers(headers)
        self.http_client = http_client

    last_usage: dict[str, int] | None = None  # tokens of the newest stream() call, if reported

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = openai_client(self.api_key, self.base_url, self.timeout_s, self.headers,
                                         self.http_client)
        return self._client

    def request_kwargs(self, messages: list[ChatMessage], max_tokens: int) -> dict[str, Any]:
        instructions, items = to_responses_input(messages)
        kw: dict[str, Any] = {
            "model": self.model,
            "input": items,
            "stream": True,
            "store": False,
            "max_output_tokens": max(16, max_tokens),  # OpenAI refuses fewer than 16
        }
        if instructions:
            kw["instructions"] = instructions
        if self.temperature is not None:
            kw["temperature"] = self.temperature
        kw.update(self.extra)
        return kw

    async def stream(self, messages: list[ChatMessage], *, max_tokens: int = 800) -> AsyncIterator[str]:
        client = self._get_client()
        kw = {**self.request_kwargs(messages, max_tokens), **omitted_headers(self._omit_headers)}
        resp = await client.responses.create(**kw)
        self.last_usage = None
        try:
            async for event in resp:
                kind = getattr(event, "type", "")
                if kind == "response.output_text.delta":
                    if text := getattr(event, "delta", ""):
                        yield text
                elif kind in ("response.completed", "response.incomplete"):
                    self.last_usage = _usage(getattr(getattr(event, "response", None), "usage", None))
                    if kind == "response.incomplete":
                        details = getattr(event.response, "incomplete_details", None)
                        log.warning("%s stopped early: %s", self.name, getattr(details, "reason", "unknown"))
                elif kind == "response.failed":
                    err = getattr(getattr(event, "response", None), "error", None)
                    raise RuntimeError(f"{self.name}: {getattr(err, 'message', None) or 'the response failed'}")
                elif kind == "error":
                    raise RuntimeError(f"{self.name}: {getattr(event, 'message', None) or 'server error'}")
        finally:  # normal end, aclose() or cancel: close the HTTP stream so generation stops
            close = getattr(resp, "close", None)
            if close is not None:
                await close()

    async def warm(self) -> None:
        """Build the client and open the pooled connection with GET /models (best effort)."""
        client = self._get_client()
        try:
            await client.models.list(**omitted_headers(self._omit_headers))
        except Exception as e:  # noqa: BLE001 - best effort
            log.debug("warm-up GET /models failed: %s", e)


def _usage(u: Any) -> dict[str, int] | None:
    if u is None:
        return None
    details = getattr(u, "input_tokens_details", None)
    return {
        "input": int(getattr(u, "input_tokens", 0) or 0),
        "cache_read": int(getattr(details, "cached_tokens", 0) or 0),
        "output": int(getattr(u, "output_tokens", 0) or 0),
    }
