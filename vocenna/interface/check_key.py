"""Does the API key work? `vocenna check-key` for the app's setup window.

One smallest possible real request, because listing models also succeeds for an account with no
credit. The answer is a reason the app has its own words for: the provider quotes parts of the key
in its messages.
"""

from __future__ import annotations

import asyncio
from typing import Any

LIMIT_S = 4.2  # the app is promised an answer within 5 s, starting Python included
URL = "https://api.anthropic.com/v1/messages"
# A model that no longer exists is answered with 404, after the key has been accepted, so an old
# name here does not turn a good key into a bad one.
HELLO = {"model": "claude-sonnet-5-5", "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]}


def _reason(status: int, text: str) -> str:
    """"" when the key was accepted, whatever else the provider thought of the request."""
    if status == 401:
        return "wrong-key"
    if status == 402 or "credit balance" in text:
        return "no-credit"
    return "other" if status == 403 or status >= 500 else ""


async def check(key: str, *, transport: Any = None) -> dict[str, Any]:
    """{"ok": bool, "reason": "" | "wrong-key" | "no-credit" | "offline" | "other"}. `transport`
    (httpx) is injected in tests."""
    import httpx

    key = key.strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        return {"ok": False, "reason": "wrong-key"}
    try:
        async with asyncio.timeout(LIMIT_S), httpx.AsyncClient(transport=transport, timeout=LIMIT_S) as client:
            r = await client.post(URL, headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, json=HELLO)
        reason = _reason(r.status_code, r.text)
    except (TimeoutError, OSError, httpx.TransportError):
        reason = "offline"
    except Exception:  # noqa: BLE001 - the text of the error could quote the request
        reason = "other"
    return {"ok": not reason, "reason": reason}
