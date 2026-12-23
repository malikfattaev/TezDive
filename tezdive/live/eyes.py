"""The live screen watcher: when the screen changes a lot, ask the live model what is there now
and publish a short note (`LiveNote`). The planner and the conductor read those notes.

Accessibility text stays the main source of truth; the notes cover what it cannot show: canvas
apps, video, images, and dialogs that apps draw themselves.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from ..core.events import EventBus, LiveNote
from ..core.platform import Platform
from ..core.types import now_ms
from .omni_ws import OmniSession

log = logging.getLogger("tezdive.live")

QUESTION = (
    "In one sentence of at most 20 words: which app is in front, and is a dialog, popup, error "
    "message, loading indicator or playing video showing? If nothing needs attention, say so."
)
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")


def clean_note(text: str, max_words: int = 28) -> str:
    """One plain English sentence, or "" when the model's answer is not usable."""
    text = " ".join(text.replace("\\n", " ").split()).strip("\"' ")
    if not text or _CJK.search(text):
        return ""  # the model sometimes answers in Chinese despite the request: skip those
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    words = first.split()
    return " ".join(words[:max_words]) + ("…" if len(words) > max_words else "")


class Eyes:
    def __init__(
        self,
        platform: Platform,
        bus: EventBus,
        omni: OmniSession,
        *,
        period_s: float = 1.0,  # how often the screen is sampled
        min_change: float = 0.12,  # share of the screen that must change to be worth a look
        min_interval_s: float = 3.0,  # at most one model call this often
        max_width: int = 1280,
        paused: Callable[[], bool] | None = None,  # e.g. while TezDive is speaking
    ) -> None:
        self.platform, self.bus, self.omni = platform, bus, omni
        self.period_s, self.min_change, self.min_interval_s = period_s, min_change, min_interval_s
        self.max_width = max_width
        self.paused = paused or (lambda: False)
        self.notes: list[dict[str, Any]] = []  # timings, for logs and evals
        self._last_call_ms = 0.0
        self._last_note = ""

    async def run(self) -> None:
        """Sample the screen until cancelled."""
        pending = None  # a changed frame waiting for the model to be free
        while True:
            await asyncio.sleep(self.period_s)
            try:
                frame = await self.platform.capture_for("live", self.max_width, self.min_change)
            except Exception as e:  # noqa: BLE001 - e.g. the display went to sleep
                log.debug("live capture failed: %s", e)
                continue
            if frame is not None:
                pending = frame
            if pending is None or self.paused() or self.omni.busy:
                continue
            if now_ms() - self._last_call_ms < self.min_interval_s * 1000:
                continue
            frame, pending = pending, None
            await self.look(frame.png)

    async def look(self, image: bytes) -> str:
        """Ask the model about one frame and publish the note. Returns the note ("" if none)."""
        self._last_call_ms = t0 = now_ms()
        try:
            reply = await self.omni.describe(image, QUESTION)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - the watcher is optional
            log.warning("screen watcher call failed: %s", e)
            return ""
        note = clean_note(reply.text)
        self.notes.append({"note": note, "raw": reply.text[:120], "ms": round(now_ms() - t0)})
        if note and note != self._last_note:
            self._last_note = note
            self.bus.publish(LiveNote(note))
        return note
