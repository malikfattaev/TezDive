"""Anthropic Messages API planner.

Streams with `client.messages.stream(...)`. Images go as base64 image blocks. The system
prompt carries `cache_control: ephemeral`, and by default the newest user message does too,
so each turn reuses the cached prefix (system + earlier turns) and time-to-first-token drops.
Anthropic allows 4 cache breakpoints; this uses at most 3. Prefixes shorter than the model's
minimum cacheable length are simply not cached (no error).

The `anthropic` SDK is imported lazily (the `llm` extra).
"""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import AsyncIterator, Callable
from typing import Any

from ...core.interfaces import ChatMessage, Planner
from .base import image_media_type, png_b64, system_text

_EPHEMERAL = {"type": "ephemeral"}
_FOR_AN_HOUR = {"type": "ephemeral", "ttl": "1h"}  # dearer to write, but people pause for longer than 5 min

log = logging.getLogger(__name__)


def to_anthropic(
    messages: list[ChatMessage], *, cache_system: bool = True, cache_last_user: bool = True
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Returns (system_blocks, messages). Merges consecutive same-role messages (the API
    needs alternating roles) and makes sure the conversation starts with a user turn."""
    sys = system_text(messages)
    system: list[dict[str, Any]] = []
    if sys:
        block: dict[str, Any] = {"type": "text", "text": sys}
        if cache_system:
            block["cache_control"] = dict(_FOR_AN_HOUR)
        system.append(block)

    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            continue
        # The screen and its picture first: they are read and kept while the user is still speaking, and
        # what they have said by then follows.
        blocks: list[dict[str, Any]] = []
        if m.screen:
            blocks.append({"type": "text", "text": m.screen})
        for img in m.images if m.role == "user" else []:
            blocks.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": image_media_type(img), "data": png_b64(img)},
                }
            )
        if m.text:
            blocks.append({"type": "text", "text": m.text})
        if not blocks:
            blocks.append({"type": "text", "text": "(empty)"})
        if out and out[-1]["role"] == m.role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": m.role, "content": blocks})
    if not out or out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(start)"}]})
    if cache_last_user:
        for msg in reversed(out):
            if msg["role"] == "user":
                # After the screen, for the words that follow while they are still speaking, and at the
                # end, for the next turn. (With a picture there is none at the end: the runner drops a
                # picture once it is old, so what came after it would never be read again.)
                pictures = [b for b in msg["content"] if b["type"] == "image"]
                for block in (msg["content"][0], pictures[-1] if pictures else msg["content"][-1]):
                    block["cache_control"] = dict(_EPHEMERAL)
                break
    return system, out


def speed_settings(model: str, effort: str = "", fast: bool = False) -> dict[str, Any]:
    """Request settings for the quickest answer. Current models think silently before they
    write, at "high" unless told otherwise: in a real session one click cost 258 hidden tokens
    and the median wait for the first word was 2.2 s. A planner step needs little of that, and
    the next turn sees the result anyway."""
    kw: dict[str, Any] = {}
    if model.startswith("claude-sonnet-5-5"):
        # Replaying 32 turns of that session: 80 s as it was, 30 s with no hidden thinking. Effort
        # made no difference to speed then, and "high" was less ready to call a task done early.
        effort = effort if effort in ("low", "medium", "high") else "high"
        kw["thinking"] = {"type": "between_tools"}  # this model's name for "no thinking"
    current = re.match(r"claude-(?:opus|sonnet|haiku|fable|mythos)-5", model)
    if current:
        kw["output_config"] = {"effort": effort or "low"}
    if fast:
        kw["speed"] = "fast"
    return kw


class AnthropicPlanner(Planner):
    """Example: `AnthropicPlanner("claude-sonnet-5-5")` (key from ANTHROPIC_API_KEY)."""

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        name: str | None = None,
        temperature: float | None = None,
        cache_conversation: bool = True,
        extra: dict[str, Any] | None = None,
        timeout_s: float = 60.0,
        client: Any = None,
        http_client: Any = None,
    ) -> None:
        """`http_client`: an `httpx`-style client for the SDK (tests)."""
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.name = name or f"anthropic:{model}"
        self.temperature = temperature
        self.cache_conversation = cache_conversation
        self.extra = dict(extra or {})
        self.timeout_s = timeout_s
        self._client = client
        self.http_client = http_client

    def _get_client(self) -> Any:
        if self._client is None:
            import anthropic  # lazy: optional `llm` extra

            kw: dict[str, Any] = {"api_key": self.api_key, "timeout": self.timeout_s, "max_retries": 1}
            if self.base_url:
                kw["base_url"] = self.base_url
            if self.http_client is not None:
                kw["http_client"] = self.http_client
            self._client = anthropic.AsyncAnthropic(**kw)
        return self._client

    def request_kwargs(self, messages: list[ChatMessage], max_tokens: int) -> dict[str, Any]:
        system, msgs = to_anthropic(messages, cache_last_user=self.cache_conversation)
        kw: dict[str, Any] = {"model": self.model, "max_tokens": max_tokens, "messages": msgs}
        if system:
            kw["system"] = system
        if self.temperature is not None:
            kw["temperature"] = self.temperature
        kw.update(self.extra)
        return kw

    async def stream(self, messages: list[ChatMessage], *, max_tokens: int = 800) -> AsyncIterator[str]:
        client = self._get_client()
        # Leaving the `async with` (normal end, aclose() or task.cancel()) closes the HTTP stream.
        self.last_usage = None
        kw = self.request_kwargs(messages, max_tokens)
        wrote = 0
        async with client.messages.stream(**kw) as s:
            try:
                async for text in s.text_stream:
                    if text:
                        wrote += len(text)
                        yield text
            finally:  # also on cancel: a cut-off stream is still billed for what it read
                message = None
                with contextlib.suppress(AssertionError, AttributeError):  # cut off before it began
                    message = s.current_message_snapshot
                self.last_usage = usage = _usage(message, wrote)
                if usage and self.on_usage:
                    self.on_usage(self.model, usage)

    last_usage: dict[str, int] | None = None  # tokens of the newest stream() call
    on_usage: Callable[[str, dict[str, int]], None] | None = None  # told the model and the tokens of every call

    async def warm(self) -> None:
        """Build the client and open the pooled HTTPS connection with a cheap GET /v1/models
        (limit 1). Best effort: errors are ignored. It does not warm the prompt cache; the
        first real turn writes it."""
        client = self._get_client()
        try:
            await client.models.list(limit=1)
        except Exception as e:  # noqa: BLE001 - best effort
            log.debug("anthropic warm-up failed: %s", e)


def _usage(message: Any, wrote: int = 0) -> dict[str, int] | None:
    """Token counts from a (possibly partial) streamed message, or None. The count of written tokens
    comes last: for a message cut off before that it is worked out from the `wrote` characters."""
    u = getattr(message, "usage", None)
    if u is None:
        return None
    def n(name: str) -> int:
        return int(getattr(u, name, 0) or 0)
    cut_off = getattr(message, "stop_reason", None) is None
    for_an_hour = int(getattr(getattr(u, "cache_creation", None), "ephemeral_1h_input_tokens", 0) or 0)
    return {
        "input": n("input_tokens"),
        "cache_read": n("cache_read_input_tokens"),
        "cache_write": n("cache_creation_input_tokens") - for_an_hour,
        "cache_write_1h": for_an_hour,
        "output": max(n("output_tokens"), wrote // 3 if cut_off else 0),
    }
