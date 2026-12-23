"""Contracts between layers. Each layer implements one of these; the orchestrator
(tezdive/agent.py) wires them together. Keep these stable: add, don't change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any

from .types import Action, AXSnapshot, Frame, Point, Risk

# ---------------------------------------------------------------- decide


@dataclass
class ChatMessage:
    role: str  # "system" | "user" | "assistant"
    text: str
    images: list[bytes] = field(default_factory=list)  # PNG bytes, attached to this message


class Planner(ABC):
    """Any LLM behind one interface. Streams raw text so the runner can execute each
    line of the line protocol (core/protocol.py) the moment it is complete."""

    name: str = "abstract"

    @abstractmethod
    def stream(self, messages: list[ChatMessage], *, max_tokens: int = 800) -> AsyncIterator[str]:
        """Yield text chunks as they arrive. Must be cancellable (task.cancel())."""

    async def warm(self) -> None:
        """Open connections / prime caches so the first real call is fast."""


@dataclass
class RouteResult:
    """The intent router's answer for an utterance."""

    actions: list[Action]  # empty = not handled, send to the planner
    confidence: float = 1.0
    rule: str = ""  # which rule matched, for logs


class IntentRouter(ABC):
    @abstractmethod
    def route(self, utterance: str, snapshot: AXSnapshot | None) -> RouteResult:
        """Map simple commands ("scroll down", "open Slack", "type hello") to actions
        with no model call. Must run in well under 5 ms."""


# ---------------------------------------------------------------- act


@dataclass
class PointerResult:
    point: Point
    gesture: str  # move | hold | click | double_click | right_click | scroll_up | scroll_down
    status: str = "in_progress"  # in_progress | done | impossible


class PointerModel(ABC):
    """Fast "hands" (Dexter-1): turns a described target into a screen point."""

    @abstractmethod
    async def locate(self, instruction: str, frame: Frame, previous: Frame | None = None) -> PointerResult:
        ...

    async def warm(self) -> None:
        ...


@dataclass
class SafetyDecision:
    risk: Risk
    reason: str = ""
    preview: str = ""  # human-readable summary shown while paused


class SafetyGate(ABC):
    @abstractmethod
    def assess(self, action: Action, snapshot: AXSnapshot | None) -> SafetyDecision:
        """Classify an action before it runs. Must be fast (no model call by default)."""

    @abstractmethod
    async def confirm(self, action: Action, decision: SafetyDecision) -> bool:
        """For CONFIRM risk: show the preview, wait the pause window, return whether to
        proceed. Returns False if the user cancels or stop is requested."""


# ---------------------------------------------------------------- hear


class SpeechSource(ABC):
    """Streaming speech-to-text. Publishes SpeechPartial / SpeechFinal on the EventBus."""

    @abstractmethod
    async def run(self) -> None:
        """Run until cancelled."""


# ---------------------------------------------------------------- control


@dataclass
class TaskOutcome:
    task_id: str
    state: str  # running | done | failed | stopped | needs_input
    message: str = ""  # done summary, failure reason, or the question for needs_input
    steps: int = 0  # actions performed
    started_ms: float = 0.0
    finished_ms: float = 0.0


class AgentControl(ABC):
    """What the outside world (MCP server, CLI, menu-bar app) can ask the agent to do.
    Implemented by tezdive/agent.py; interface code depends only on this."""

    @abstractmethod
    async def start_task(self, instruction: str) -> str:
        """Start a task in the background; return its task id."""

    @abstractmethod
    async def wait(self, task_id: str, timeout_s: float | None = None) -> TaskOutcome:
        """Wait for a task to finish (or the timeout) and return its outcome so far."""

    @abstractmethod
    def status(self, task_id: str) -> TaskOutcome:
        ...

    @abstractmethod
    async def steer(self, text: str) -> None:
        """Add an instruction to the running task (mid-task steering)."""

    @abstractmethod
    async def stop(self, task_id: str | None = None) -> None:
        """Stop one task, or everything if task_id is None."""

    @abstractmethod
    async def observe(self) -> str:
        """The current screen as the planner sees it (compact accessibility text)."""


# ---------------------------------------------------------------- measure

LAYERS = ("observation", "transport", "inference", "dispatch", "app_response", "feedback")


class LatencyRecorder(ABC):
    """Six timings per action (Freefall's breakdown):
    observation  - reading the tree / capturing the frame
    transport    - getting the request to the model (network, queueing)
    inference    - model time to the complete action line
    dispatch     - parsing + safety + sending OS events
    app_response - until the app visibly reacts
    feedback     - until the agent has observed the result
    """

    @abstractmethod
    def span(self, action_id: str, layer: str) -> AbstractContextManager[None]:
        """`with rec.span("a3", "inference"): ...` records one timing."""

    @abstractmethod
    def mark(self, name: str, value_ms: float, **tags: Any) -> None:
        """Record a free-form timing, e.g. mark("speech_to_first_action", 812.0)."""

    @abstractmethod
    def report(self) -> dict[str, dict[str, float]]:
        """{layer_or_mark: {"p50": ms, "p95": ms, "n": count}}"""
