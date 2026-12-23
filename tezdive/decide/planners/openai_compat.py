"""OpenAI-compatible chat-completions planner (ticket OS-10).

One adapter for every server that speaks the OpenAI chat-completions API with streaming:
OpenAI, OpenRouter, Gemini's OpenAI-compatible endpoint, Ollama (http://localhost:11434/v1),
vLLM, LM Studio. Images go as `data:image/png;base64,...` URLs.

The `openai` SDK is imported lazily (the `llm` extra), so importing this module is free.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from ...core.interfaces import ChatMessage, Planner
from .base import ThinkFilter, image_media_type, png_b64, split_headers

log = logging.getLogger(__name__)


def to_openai_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.images and m.role == "user":
            content: list[dict[str, Any]] = [{"type": "text", "text": m.text}]
            for img in m.images:
                url = f"data:{image_media_type(img)};base64,{png_b64(img)}"
                content.append({"type": "image_url", "image_url": {"url": url}})
            out.append({"role": m.role, "content": content})
        else:
            out.append({"role": m.role, "content": m.text})
    return out


def openai_client(api_key: str | None, base_url: str | None, timeout_s: float,
                  headers: dict[str, str] | None = None, http_client: Any = None) -> Any:
    import openai  # lazy: optional `llm` extra

    kw: dict[str, Any] = {"api_key": api_key, "base_url": base_url, "timeout": timeout_s, "max_retries": 1}
    if headers:
        kw["default_headers"] = headers
    if http_client is not None:
        kw["http_client"] = http_client
    return openai.AsyncOpenAI(**kw)


def omitted_headers(names: list[str]) -> dict[str, Any]:
    """`extra_headers` that leave out these headers (the SDK's own marker for it)."""
    if not names:
        return {}
    import openai

    return {"extra_headers": {name: openai.Omit() for name in names}}


class OpenAICompatiblePlanner(Planner):
    """Streaming planner over any OpenAI-compatible endpoint.

    Example: `OpenAICompatiblePlanner("gpt-5.4-mini")`, or for Ollama
    `OpenAICompatiblePlanner("qwen3:8b", base_url="http://localhost:11434/v1", api_key="ollama")`.

    - `max_tokens_param`: OpenAI's newer models want "max_completion_tokens"; most other servers
      want "max_tokens". The factory picks per provider.
    - `temperature`: not sent when None (some reasoning models reject it).
    - `extra`: merged into every create() call, e.g. {"reasoning_effort": "minimal"} to cut
      time-to-first-token on reasoning models, or {"extra_body": {...}} for server options.
    - `strip_think`: drop <think>...</think> blocks that local reasoning models stream inline.
    - `client`: inject a prebuilt (or fake) AsyncOpenAI-like client.
    - `headers`: extra HTTP headers on every request; a None value leaves out one the SDK
      would send itself (e.g. `{"Authorization": None}` for a server that wants `api-key`).
    - `http_client`: an `httpx.AsyncClient` for the SDK (tests).
    """

    def __init__(
        self,
        model: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        name: str | None = None,
        max_tokens_param: str = "max_tokens",
        temperature: float | None = None,
        extra: dict[str, Any] | None = None,
        strip_think: bool = True,
        timeout_s: float = 60.0,
        client: Any = None,
        min_max_tokens: int = 0,
        headers: dict[str, str | None] | None = None,
        http_client: Any = None,
    ) -> None:
        self.model = model
        self.base_url = base_url
        self.api_key = api_key
        self.name = name or f"openai-compatible:{model}"
        self.max_tokens_param = max_tokens_param
        self.temperature = temperature
        self.extra = dict(extra or {})
        self.strip_think = strip_think
        self.timeout_s = timeout_s
        self._client = client
        # Reasoning models served locally spend tokens thinking before they answer, and some
        # cannot be told not to (seen with qwen3-vl in Ollama: an 800-token budget was all
        # thinking and the answer came back empty). Such providers get a higher floor.
        self.min_max_tokens = min_max_tokens
        self.last_reasoning_chars = 0
        self.headers, self._omit_headers = split_headers(headers)
        self.http_client = http_client

    def _get_client(self) -> Any:
        if self._client is None:
            self._client = openai_client(self.api_key, self.base_url, self.timeout_s, self.headers,
                                         self.http_client)
        return self._client

    def _omitted(self) -> dict[str, Any]:
        return omitted_headers(self._omit_headers)

    def request_kwargs(self, messages: list[ChatMessage], max_tokens: int) -> dict[str, Any]:
        kw: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages),
            "stream": True,
            self.max_tokens_param: max(max_tokens, self.min_max_tokens),
        }
        if self.temperature is not None:
            kw["temperature"] = self.temperature
        kw.update(self.extra)
        return kw

    async def stream(self, messages: list[ChatMessage], *, max_tokens: int = 800) -> AsyncIterator[str]:
        client = self._get_client()
        kw = {**self.request_kwargs(messages, max_tokens), **self._omitted()}
        resp = await client.chat.completions.create(**kw)
        think = ThinkFilter() if self.strip_think else None
        self.last_usage = None
        self.last_reasoning_chars = 0
        wrote = False
        try:
            async for chunk in resp:
                u = getattr(chunk, "usage", None)
                if u is not None:  # sent by servers that report usage in the stream
                    self.last_usage = {
                        "input": int(getattr(u, "prompt_tokens", 0) or 0),
                        "output": int(getattr(u, "completion_tokens", 0) or 0),
                    }
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                delta = choices[0].delta
                thinking = getattr(delta, "reasoning", None) or getattr(delta, "reasoning_content", None)
                if thinking:
                    self.last_reasoning_chars += len(thinking)
                text = getattr(delta, "content", None)
                if not text:
                    continue
                wrote = True
                if think is not None:
                    text = think.feed(text)
                if text:
                    yield text
            if think is not None and (rest := think.flush()):
                yield rest
            if not wrote and self.last_reasoning_chars:
                log.warning("%s used its whole answer budget on reasoning (%d characters) and wrote "
                            "nothing; raise max tokens or use a non-reasoning model", self.name,
                            self.last_reasoning_chars)
        finally:
            # Runs on normal end, on aclose() and on task.cancel(): closes the HTTP stream so
            # the server stops generating (and billing) immediately.
            close = getattr(resp, "close", None)
            if close is not None:
                await close()

    last_usage: dict[str, int] | None = None  # tokens of the newest stream() call, if reported

    async def warm(self) -> None:
        """Build the client and open the pooled HTTP connection with a cheap GET /models,
        so the first real request skips DNS + TCP + TLS. Errors are ignored: warm-up is an
        optimisation and a missing /models route (some local servers) must not fail a task."""
        client = self._get_client()
        try:
            await client.models.list(**self._omitted())
        except Exception as e:  # noqa: BLE001 - best effort
            log.debug("warm-up GET /models failed: %s", e)
