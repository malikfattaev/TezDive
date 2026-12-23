"""Planner adapters (ticket OS-10). All implement `tezdive.core.interfaces.Planner`.

SDKs are imported lazily inside the adapters, so this package imports with the base install.
"""

from .anthropic_api import AnthropicPlanner
from .base import PlannerConfigError, ThinkFilter
from .chatgpt import ChatGPTPlanner
from .claude_code import ClaudeCodeError, ClaudeCodePlanner
from .factory import PROVIDERS, PlannerSpec, make_planner, parse_planner_spec
from .fake import FakePlanner
from .openai_compat import OpenAICompatiblePlanner
from .openai_responses import OpenAIResponsesPlanner

__all__ = [
    "PROVIDERS",
    "AnthropicPlanner",
    "ChatGPTPlanner",
    "ClaudeCodeError",
    "ClaudeCodePlanner",
    "FakePlanner",
    "OpenAICompatiblePlanner",
    "OpenAIResponsesPlanner",
    "PlannerConfigError",
    "PlannerSpec",
    "ThinkFilter",
    "make_planner",
    "parse_planner_spec",
]
