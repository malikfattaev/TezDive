"""Client for llama-omni-server's WebSocket protocol (`/backend`), turn-based mode.

One request at a time: a message made of text, an image and/or audio goes in; text, and speech
when asked for, comes back. Measured on an M5 Pro: a screenshot question answers in about
0.7 s, and a sentence starts sounding after about 1 s (docs/notes/live.md).

Audio in is 16 kHz mono float32, audio out is 24 kHz mono float32, both base64.
"""

from __future__ import annotations

import array
import asyncio
import base64
import contextlib
import json
import logging
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..core.types import now_ms

log = logging.getLogger("tezdive.live")

OUT_SAMPLE_RATE = 24_000


def pcm16_to_f32_b64(pcm16: bytes) -> str:
    """16-bit PCM -> base64 float32, the format the server takes for audio."""
    a = array.array("h")
    a.frombytes(pcm16[: len(pcm16) // 2 * 2])
    return base64.b64encode(struct.pack(f"<{len(a)}f", *(x / 32768.0 for x in a))).decode()


@dataclass
class OmniReply:
    text: str = ""
    audio: bytes = b""  # float32 mono at OUT_SAMPLE_RATE
    first_text_ms: float | None = None
    first_audio_ms: float | None = None
    total_ms: float = 0.0

    @property
    def audio_seconds(self) -> float:
        return len(self.audio) / 4 / OUT_SAMPLE_RATE


class OmniSession:
    """A lazily opened session. The model keeps earlier turns in its context, which makes later
    answers drift, so the session is reopened every `max_turns` requests."""

    def __init__(
        self,
        url: str = "ws://127.0.0.1:9060/backend",
        *,
        use_tts: bool = True,
        system_prompt: str = "",
        max_turns: int = 8,
        timeout_s: float = 30.0,
    ) -> None:
        self.url, self.use_tts, self.system_prompt = url, use_tts, system_prompt
        self.max_turns, self.timeout_s = max_turns, timeout_s
        self._ws: Any = None
        self._turns = 0
        self._lock = asyncio.Lock()

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    async def _open(self) -> Any:
        import websockets  # lazy: optional `live` extra

        ws = await websockets.connect(self.url, max_size=None)
        await ws.send(json.dumps({"type": "session.init", "payload": {
            "mode": "turn_based", "use_tts": self.use_tts, "system_prompt": self.system_prompt}}))
        first = json.loads(await asyncio.wait_for(ws.recv(), self.timeout_s))
        if first.get("type") != "session.created":
            await ws.close()
            raise RuntimeError(f"omni session not created: {first}")
        return ws

    async def _drop(self) -> None:
        ws, self._ws, self._turns = self._ws, None, 0
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()

    async def close(self) -> None:
        async with self._lock:
            await self._drop()

    async def ask(
        self,
        content: list[dict[str, Any]],
        *,
        speak: bool = False,
        max_new_tokens: int = 48,
        on_audio: Callable[[bytes], None] | None = None,
    ) -> OmniReply:
        """Send one user message (content parts: {"type": "text" | "image" | "audio", ...})."""
        async with self._lock:
            if self._ws is not None and self._turns >= self.max_turns:
                await self._drop()
            try:
                if self._ws is None:
                    self._ws = await self._open()
                self._turns += 1
                return await asyncio.wait_for(
                    self._turn(self._ws, content, speak, max_new_tokens, on_audio), self.timeout_s)
            except BaseException:
                await self._drop()  # a half-finished turn leaves the session unusable
                raise

    async def _turn(self, ws: Any, content: list[dict[str, Any]], speak: bool, max_new_tokens: int,
                    on_audio: Callable[[bytes], None] | None) -> OmniReply:
        t0 = now_ms()
        await ws.send(json.dumps({"type": "input.append", "input": {
            "messages": [{"role": "user", "content": content}], "streaming": True,
            "generation": {"max_new_tokens": max_new_tokens}, "tts": {"enabled": speak}}}))
        out = OmniReply()
        text: list[str] = []
        audio: list[bytes] = []
        while True:
            ev = json.loads(await ws.recv())
            kind = ev.get("type")
            if kind == "response.output.delta":
                if ev.get("kind") == "text" and ev.get("text"):
                    if out.first_text_ms is None:
                        out.first_text_ms = now_ms() - t0
                    text.append(ev["text"])
                elif ev.get("kind") == "audio" and ev.get("audio"):
                    if out.first_audio_ms is None:
                        out.first_audio_ms = now_ms() - t0
                    chunk = base64.b64decode(ev["audio"])
                    audio.append(chunk)
                    if on_audio is not None:
                        on_audio(chunk)
            elif kind == "response.done":
                if ev.get("audio"):
                    chunk = base64.b64decode(ev["audio"])
                    audio.append(chunk)
                    if on_audio is not None:
                        on_audio(chunk)
                out.text = (ev.get("text") or "".join(text)).strip()
                break
            elif kind == "session.closed":
                raise RuntimeError(f"omni session closed: {ev.get('reason')}")
        out.audio = b"".join(audio)
        out.total_ms = now_ms() - t0
        return out

    # ------------------------------------------------------------ the two things TezDive asks for
    async def speak(self, sentence: str) -> OmniReply:
        """The sentence as speech, in the model's voice."""
        words = max(8, len(sentence.split()))
        return await self.ask(
            [{"type": "text", "text": f"Read this aloud exactly, with no other words: {sentence}"}],
            speak=True, max_new_tokens=min(120, words * 3))

    async def describe(self, image: bytes, question: str, max_new_tokens: int = 40) -> OmniReply:
        """Answer a question about one image (PNG or JPEG bytes).

        Two turns on purpose. Measured: when the question travels with the image the model
        ignores it and describes the picture in Chinese; sent as a second, text-only turn it is
        followed, in English, for about 0.5 s more."""
        seen = await self.ask([{"type": "image", "data": base64.b64encode(image).decode()}],
                              max_new_tokens=1)
        reply = await self.ask(
            [{"type": "text", "text": "Answer in English only, about the screenshot I just sent. " + question}],
            max_new_tokens=max_new_tokens)
        reply.total_ms += seen.total_ms
        return reply
