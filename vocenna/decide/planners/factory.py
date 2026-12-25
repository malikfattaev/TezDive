"""`make_planner("anthropic:<model>")`: the planner for a spec, with the key from the environment.

    anthropic:claude-sonnet-5-5        ANTHROPIC_API_KEY
    anthropic:claude-opus-5-5@fast     the same in fast mode (quicker, dearer)
    fake:                              FakePlanner (tests, demos)

With no spec, `VOCENNA_PLANNER` is read. Nothing here touches the network or imports the SDK; the
client is built on first use.
"""

from __future__ import annotations

import os
from typing import Any

from ...core.interfaces import Planner
from .base import PlannerConfigError

KEY = "ANTHROPIC_API_KEY"


def make_planner(spec: str | None = None, *, env: dict[str, str] | None = None, **kwargs: Any) -> Planner:
    """Raises PlannerConfigError, which says what to set. Extra kwargs go to the planner."""
    env = dict(os.environ) if env is None else env
    spec = (spec or env.get("VOCENNA_PLANNER", "")).strip()
    if not spec:
        raise PlannerConfigError("no planner configured: pass one or set VOCENNA_PLANNER, "
                                 'e.g. "anthropic:claude-sonnet-5-5"')
    provider, _, model = (part.strip() for part in spec.partition(":"))
    if provider == "fake":
        from .fake import FakePlanner

        return FakePlanner(**kwargs)
    if provider != "anthropic":
        raise PlannerConfigError(f"unknown planner provider {provider!r} in {spec!r}; known: anthropic, fake")
    if not model:
        raise PlannerConfigError(f'planner spec {spec!r} needs a model: "anthropic:<model id>"')
    if not env.get(KEY):
        raise PlannerConfigError(f"the planner needs an API key: set {KEY}")
    from .anthropic_api import AnthropicPlanner, speed_settings

    model, _, mode = model.partition("@")
    effort = (env.get("VOCENNA_EFFORT") or "").lower()
    kwargs["extra"] = {**speed_settings(model, effort, mode == "fast"), **(kwargs.get("extra") or {})}
    return AnthropicPlanner(model, api_key=env[KEY], base_url=env.get("ANTHROPIC_BASE_URL"), name=spec, **kwargs)
