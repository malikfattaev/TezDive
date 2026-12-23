"""`make_planner("provider:model")` (ticket OS-10).

Specs (the model id is everything after the FIRST colon, so "ollama:qwen3:8b" works):

    openai:gpt-5.4-mini                OPENAI_API_KEY      (OPENAI_BASE_URL honoured)
    anthropic:claude-sonnet-5-5        ANTHROPIC_API_KEY   (alias: claude)
    gemini:gemini-3.5-flash            GEMINI_API_KEY or GOOGLE_API_KEY (alias: google)
    openrouter:qwen/qwen3-vl-235b      OPENROUTER_API_KEY
    chatgpt:gpt-6.1-terra[@low]        TEZDIVE_CHATGPT_TOKEN (the user's ChatGPT plan; TezDive.app signs in
                                       and passes a short-lived access token). "chatgpt" alone, or no
                                       spec at all while the token is set: TEZDIVE_CHATGPT_MODEL or
                                       gpt-6.1-terra
    claude-code:sonnet                 no key: the Claude Code installed and signed in on this Mac
                                       (your Claude plan). Models: sonnet, opus, haiku or a full id;
                                       "claude-code" alone is sonnet. TEZDIVE_CLAUDE_BIN names the program
    ollama:qwen3:8b                    no key; OLLAMA_HOST overrides http://localhost:11434
    vllm:Qwen/Qwen3-VL-8B              VLLM_API_KEY optional; VLLM_BASE_URL (default :8000/v1)
    lmstudio:qwen3-8b                  no key; LMSTUDIO_BASE_URL (default :1234/v1)
    compat:my-model                    any OpenAI-compatible server; needs TEZDIVE_PLANNER_BASE_URL
    plugin:<id>[:<model>]              a provider plugin (plugins.py, docs/providers/README.md);
                                       TEZDIVE_PROVIDER_TOKEN_<ID> or the plugin's key env
    fake:                              FakePlanner (tests, demos)

The model ids above are examples only. With no spec, `TEZDIVE_PLANNER` is read.
`TEZDIVE_PLANNER_BASE_URL` overrides the base URL of any OpenAI-compatible provider.
Nothing here touches the network or imports an SDK; clients are built on first use.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from ...core.interfaces import Planner
from .base import PlannerConfigError


@dataclass(frozen=True)
class ProviderInfo:
    kind: str  # "openai" (chat-completions compatible) | "anthropic" | "chatgpt" | "claude-code" | "fake"
    base_url: str | None = None
    key_envs: tuple[str, ...] = ()  # first one set wins
    key_required: bool = True
    default_key: str | None = None  # placeholder for local servers that ignore keys
    base_url_env: str | None = None
    max_tokens_param: str = "max_tokens"
    min_max_tokens: int = 0  # floor for the answer budget (local reasoning models think first)


PROVIDERS: dict[str, ProviderInfo] = {
    "openai": ProviderInfo("openai", None, ("OPENAI_API_KEY",), base_url_env="OPENAI_BASE_URL",
                           max_tokens_param="max_completion_tokens"),
    "anthropic": ProviderInfo("anthropic", None, ("ANTHROPIC_API_KEY",),
                              base_url_env="ANTHROPIC_BASE_URL"),
    "gemini": ProviderInfo("openai", "https://generativelanguage.googleapis.com/v1beta/openai/",
                           ("GEMINI_API_KEY", "GOOGLE_API_KEY")),
    "openrouter": ProviderInfo("openai", "https://openrouter.ai/api/v1", ("OPENROUTER_API_KEY",)),
    "ollama": ProviderInfo("openai", "http://localhost:11434/v1", ("OLLAMA_API_KEY",),
                           key_required=False, default_key="ollama", base_url_env="OLLAMA_HOST",
                           min_max_tokens=3000),
    "vllm": ProviderInfo("openai", "http://localhost:8000/v1", ("VLLM_API_KEY",),
                         key_required=False, default_key="EMPTY", base_url_env="VLLM_BASE_URL"),
    "lmstudio": ProviderInfo("openai", "http://localhost:1234/v1", ("LMSTUDIO_API_KEY",),
                             key_required=False, default_key="lm-studio",
                             base_url_env="LMSTUDIO_BASE_URL"),
    "compat": ProviderInfo("openai", None, ("TEZDIVE_PLANNER_API_KEY", "OPENAI_API_KEY"),
                           key_required=False, default_key="none"),
    "chatgpt": ProviderInfo("chatgpt", None, ("TEZDIVE_CHATGPT_TOKEN",), base_url_env="TEZDIVE_CHATGPT_BASE_URL"),
    "claude-code": ProviderInfo("claude-code", key_required=False),
    "fake": ProviderInfo("fake", key_required=False),
}
CHATGPT_MODEL = "gpt-6.1-terra"  # with a ChatGPT sign-in and no model named (TezDive.app names the one it checked)
ALIASES = {"claude": "anthropic", "claudecode": "claude-code", "claude_code": "claude-code", "google": "gemini", "lm-studio": "lmstudio",
           "openai-compatible": "compat", "openai_compatible": "compat"}


@dataclass(frozen=True)
class PlannerSpec:
    provider: str
    model: str
    kind: str
    base_url: str | None
    api_key: str | None
    max_tokens_param: str = "max_tokens"


def _ollama_url(host: str) -> str:
    host = host.strip().rstrip("/")
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    return host if host.endswith("/v1") else host + "/v1"


def parse_planner_spec(spec: str | None = None, env: dict[str, str] | None = None) -> PlannerSpec:
    """Resolve a spec against the environment. Raises PlannerConfigError with a fix-it hint."""
    env = dict(os.environ) if env is None else env
    spec = (spec or env.get("TEZDIVE_PLANNER", "")).strip()
    if not spec and env.get("TEZDIVE_CHATGPT_TOKEN"):
        spec = "chatgpt"  # signed in with ChatGPT and nothing else chosen: the plan is the planner
    if spec.lower().rstrip(":") in ("claude-code", "claudecode", "claude_code"):
        spec = "claude-code:sonnet"
    if spec.lower() in ("chatgpt", "chatgpt:"):
        spec = f"chatgpt:{env.get('TEZDIVE_CHATGPT_MODEL') or CHATGPT_MODEL}"
    if not spec:
        raise PlannerConfigError(
            'no planner configured: pass "provider:model" or set TEZDIVE_PLANNER, '
            'e.g. TEZDIVE_PLANNER="anthropic:<model>" or "ollama:qwen3:8b"'
        )
    provider, sep, model = spec.partition(":")
    provider = ALIASES.get(provider.strip().lower(), provider.strip().lower())
    model = model.strip()
    if provider == "plugin":
        from .plugins import resolve

        r = resolve(model, env)
        return PlannerSpec(f"plugin:{r.plugin.id}", r.model, "plugin", r.plugin.planner.base_url, r.token)
    if provider not in PROVIDERS:
        known = ", ".join(sorted(PROVIDERS))
        raise PlannerConfigError(f"unknown planner provider {provider!r} in {spec!r}; known: {known}")
    info = PROVIDERS[provider]
    if info.kind != "fake" and (not sep or not model):
        raise PlannerConfigError(f'planner spec {spec!r} needs a model: "{provider}:<model id>"')

    base_url = info.base_url
    if info.base_url_env and env.get(info.base_url_env):
        base_url = env[info.base_url_env]
        if provider == "ollama":
            base_url = _ollama_url(base_url)
    if info.kind == "openai" and env.get("TEZDIVE_PLANNER_BASE_URL"):
        base_url = env["TEZDIVE_PLANNER_BASE_URL"]
    if provider == "compat" and not base_url:
        raise PlannerConfigError("compat:<model> needs TEZDIVE_PLANNER_BASE_URL (e.g. http://host:8000/v1)")

    api_key = next((env[k] for k in info.key_envs if env.get(k)), None)
    if api_key is None:
        if info.kind == "chatgpt":
            raise PlannerConfigError("chatgpt planner needs a ChatGPT sign-in: use Continue with ChatGPT in "
                                     "TezDive.app (it sets TEZDIVE_CHATGPT_TOKEN)")
        if info.key_required:
            raise PlannerConfigError(
                f"{provider} planner needs an API key: set {' or '.join(info.key_envs)}"
            )
        api_key = info.default_key
    return PlannerSpec(provider, model, info.kind, base_url, api_key, info.max_tokens_param)


def make_planner(spec: str | None = None, *, env: dict[str, str] | None = None, **kwargs: Any) -> Planner:
    """Build a planner from "provider:model" (or TEZDIVE_PLANNER). Extra kwargs go to the
    adapter, e.g. `make_planner("openai:gpt-5.4-mini", extra={"reasoning_effort": "minimal"})`."""
    resolved = (spec or (env if env is not None else os.environ).get("TEZDIVE_PLANNER", "")).strip()
    if resolved.partition(":")[0].strip().lower() == "plugin":
        from .plugins import make_plugin_planner

        return make_plugin_planner(resolved.partition(":")[2], env=env, **kwargs)
    s = parse_planner_spec(spec, env)
    if s.kind == "fake":
        from .fake import FakePlanner

        return FakePlanner(**kwargs)
    if s.kind == "anthropic":
        from .anthropic_api import AnthropicPlanner, speed_settings

        # "anthropic:claude-opus-5-5@fast" asks for fast mode (quicker, dearer)
        model, _, mode = s.model.partition("@")
        effort = ((env if env is not None else os.environ).get("TEZDIVE_EFFORT") or "").lower()
        kwargs["extra"] = {**speed_settings(model, effort, mode == "fast"), **(kwargs.get("extra") or {})}
        return AnthropicPlanner(model, api_key=s.api_key, base_url=s.base_url,
                                name=f"{s.provider}:{s.model}", **kwargs)
    if s.kind == "claude-code":
        from .claude_code import ClaudeCodePlanner

        e = env if env is not None else os.environ
        kwargs.setdefault("effort", (e.get("TEZDIVE_EFFORT") or "low").lower())
        return ClaudeCodePlanner(s.model, env=dict(e), name=f"{s.provider}:{s.model}", **kwargs)
    if s.kind == "chatgpt":
        from .chatgpt import ChatGPTPlanner

        return ChatGPTPlanner(s.model, token=s.api_key, base_url=s.base_url, name=f"{s.provider}:{s.model}",
                              **kwargs)
    from .openai_compat import OpenAICompatiblePlanner

    kwargs.setdefault("max_tokens_param", s.max_tokens_param)
    if PROVIDERS[s.provider].min_max_tokens:
        kwargs.setdefault("min_max_tokens", PROVIDERS[s.provider].min_max_tokens)
    return OpenAICompatiblePlanner(s.model, base_url=s.base_url, api_key=s.api_key,
                                   name=f"{s.provider}:{s.model}", **kwargs)
