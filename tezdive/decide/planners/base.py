"""Helpers shared by planner adapters."""

from __future__ import annotations

import base64

from ...core.interfaces import ChatMessage


class PlannerConfigError(ValueError):
    """Bad planner spec or a missing API key. The message says what to set."""


def png_b64(png: bytes) -> str:
    return base64.b64encode(png).decode("ascii")


def image_media_type(data: bytes) -> str:
    """Frames are PNG by contract, but sniff so a JPEG passed by mistake is labelled right."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def system_text(messages: list[ChatMessage]) -> str:
    return "\n\n".join(m.text for m in messages if m.role == "system")


class ThinkFilter:
    """Removes <think>...</think> blocks from a text stream (Qwen3, DeepSeek-R1 and other
    reasoning models served through Ollama/vLLM put their reasoning in the content).
    Streaming-safe: a tag split across chunks is held back until it is complete."""

    def __init__(self, open_tag: str = "<think>", close_tag: str = "</think>") -> None:
        self.open_tag, self.close_tag = open_tag, close_tag
        self._buf = ""
        self._inside = False
        self._after_close = False  # swallow newlines right after </think>, even across chunks

    @staticmethod
    def _partial_suffix(buf: str, tag: str) -> int:
        """Length of the longest suffix of buf that is a proper prefix of tag."""
        for n in range(min(len(tag) - 1, len(buf)), 0, -1):
            if buf.endswith(tag[:n]):
                return n
        return 0

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        out: list[str] = []
        while True:
            if self._inside:
                i = self._buf.find(self.close_tag)
                if i < 0:
                    keep = self._partial_suffix(self._buf, self.close_tag)
                    self._buf = self._buf[len(self._buf) - keep:] if keep else ""
                    break
                self._buf = self._buf[i + len(self.close_tag):]
                self._inside = False
                self._after_close = True
            else:
                if self._after_close:
                    self._buf = self._buf.lstrip("\n")
                    if not self._buf:
                        break
                    self._after_close = False
                i = self._buf.find(self.open_tag)
                if i < 0:
                    keep = self._partial_suffix(self._buf, self.open_tag)
                    out.append(self._buf[: len(self._buf) - keep])
                    self._buf = self._buf[len(self._buf) - keep:]
                    break
                out.append(self._buf[:i])
                self._buf = self._buf[i + len(self.open_tag):]
                self._inside = True
        return "".join(out)

    def flush(self) -> str:
        rest, self._buf = ("" if self._inside else self._buf), ""
        return rest


def split_headers(headers: dict[str, str | None] | None) -> tuple[dict[str, str], list[str]]:
    """Extra HTTP headers for an SDK client: (headers to send, names to leave out). A None
    value means "do not send this header", for one the SDK would add by itself (provider
    plugins use it to stop an `Authorization` header with a placeholder key going out)."""
    send = {k: v for k, v in (headers or {}).items() if v is not None}
    omit = [k for k, v in (headers or {}).items() if v is None]
    return send, omit
