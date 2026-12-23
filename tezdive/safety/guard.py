"""A hard guard for unattended runs (a real desktop driven while nobody is watching).

Wraps a platform and refuses any action that could reach another person or spend money: it will
not open mail, chat or social apps and sites, and it will not click, type or press keys while
one of them is the window in front. This is on top of the safety gate, not instead of it: the
gate asks before sending; the guard never lets an unattended run get near the send button.
"""

from __future__ import annotations

import re
from typing import Any

from ..core.types import Action, ActionKind, ActionResult, AXSnapshot, now_ms

DENIED_APPS = {
    "whatsapp", "messages", "mail", "slack", "telegram", "signal", "discord", "microsoft teams", "teams",
    "zoom", "zoom.us", "facetime", "microsoft outlook", "outlook", "spark", "superhuman", "messenger",
    "skype", "wechat", "line", "viber", "linkedin", "x", "twitter", "instagram", "facebook", "threads",
    "phone", "contacts", "wallet", "app store",
}
_DENIED_TEXT = re.compile(
    r"gmail|mail\.google|inbox|outlook|whatsapp|web\.whatsapp|slack\.com|discord\.com|messenger\.com|"
    r"telegram|linkedin\.com|twitter\.com|\bx\.com|facebook\.com|instagram\.com|threads\.net|reddit\.com/submit|"
    r"\bcompose\b|new message|checkout|/cart|\bpayment\b|paypal|\bpay\.google|razorpay|net ?banking",
    re.IGNORECASE,
)


def refusal(action: Action, snapshot: AXSnapshot | None) -> str:
    """Why this action is not allowed in an unattended run, or "" if it is."""
    if action.kind in (ActionKind.OPEN, ActionKind.QUIT) or (action.kind == ActionKind.WINDOW and (action.text or action.target)):
        target = action.text.strip()
        if action.target is not None and snapshot is not None:
            win = next((w for w in snapshot.windows if w.id == action.target.element), None)
            if win is not None:
                target = win.app if win.app.lower() in DENIED_APPS else f"{win.app} {win.title}"
        if target.lower() in DENIED_APPS or _DENIED_TEXT.search(target):
            return f"unattended run: opening {target!r} is not allowed (mail, chat, social or payment)"
        return ""
    if snapshot is not None:
        where = f"{snapshot.app} {snapshot.window}"
        if snapshot.app.lower() in DENIED_APPS or _DENIED_TEXT.search(where):
            return (f"unattended run: no input is allowed while {snapshot.app!r} ({snapshot.window[:40]!r}) "
                    "is in front; open a different app or page")
    return ""


class GuardedPlatform:
    """Delegates to a real platform; `perform` refuses what `refusal` rejects."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.refused: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def perform(self, action: Action, snapshot: AXSnapshot | None = None) -> ActionResult:
        current = snapshot
        if action.kind != ActionKind.OPEN:
            try:  # judge by what is in front now, not by a snapshot from before the last action
                current = await self._inner.read_tree(1)
            except Exception:  # noqa: BLE001
                current = snapshot
        why = refusal(action, current)
        if why:
            self.refused.append(f"{action.raw or action.kind.value}: {why}")
            t = now_ms()
            return ActionResult(False, action.id, f"BLOCKED by the unattended-run guard: {why}", None, t, t)
        return await self._inner.perform(action, snapshot)
