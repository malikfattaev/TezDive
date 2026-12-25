"""Helpers shared by planner adapters."""

from __future__ import annotations

import base64

from ...core.interfaces import ChatMessage


class PlannerConfigError(ValueError):
    """Bad planner spec or a missing API key. The message says what to set."""


def png_b64(png: bytes) -> str:
    return base64.b64encode(png).decode("ascii")


def image_media_type(data: bytes) -> str:
    """What the bytes really are: screenshots go out as JPEG, other frames as PNG."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def system_text(messages: list[ChatMessage]) -> str:
    return "\n\n".join(m.text for m in messages if m.role == "system")
