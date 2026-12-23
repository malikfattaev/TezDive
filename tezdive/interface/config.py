"""TezDive configuration: environment variables, then ~/.config/tezdive/config.toml.

Precedence: command-line flag > environment variable > config file > default.

| config.toml key | Environment variable  | Meaning                                                      |
| --------------- | --------------------- | ------------------------------------------------------------ |
| planner         | TEZDIVE_PLANNER        | planner spec, e.g. "anthropic:claude-sonnet-5-5", "openai:gpt-6.1-terra" |
| dexter_url      | TEZDIVE_DEXTER_URL     | Dexter-1 server, e.g. "ws://gpu-box:8765/ws" (unset = no pointer model) |
| dexter_key      | TEZDIVE_DEXTER_KEY     | bearer key if the server runs with DEXTER_SERVER_KEY          |
| platform        | TEZDIVE_PLATFORM       | auto, macos, linux or fake                                    |
| latency_log     | TEZDIVE_LATENCY_LOG    | path of the per-action latency log (JSONL)                    |
| confirm_mode    | TEZDIVE_CONFIRM_MODE   | how risky actions are confirmed (values owned by tezdive/safety) |

The file location is $TEZDIVE_CONFIG, else $XDG_CONFIG_HOME/tezdive/config.toml, else
~/.config/tezdive/config.toml. Values from the file are exported to the process
environment (without overriding variables that are already set) so every layer reads
one source: the environment.
"""

from __future__ import annotations

import logging
import os
import sys
import tomllib
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

ENV_KEYS: dict[str, str] = {
    "planner": "TEZDIVE_PLANNER",
    "dexter_url": "TEZDIVE_DEXTER_URL",
    "dexter_key": "TEZDIVE_DEXTER_KEY",
    "platform": "TEZDIVE_PLATFORM",
    "latency_log": "TEZDIVE_LATENCY_LOG",
    "confirm_mode": "TEZDIVE_CONFIRM_MODE",
}

PLATFORMS = ("auto", "macos", "linux", "fake")


@dataclass
class TezDiveConfig:
    planner: str | None = None
    dexter_url: str | None = None
    dexter_key: str | None = None
    platform: str = "auto"
    latency_log: str | None = None
    confirm_mode: str | None = None
    path: Path | None = None  # the config file that was read, if any
    sources: dict[str, str] = field(default_factory=dict)  # key -> "env" | "file"

    def as_env(self) -> dict[str, str]:
        return {var: str(getattr(self, key)) for key, var in ENV_KEYS.items() if getattr(self, key) is not None}

    def apply_to_env(self, env: MutableMapping[str, str] | None = None) -> None:
        """Export file values into the environment without overriding what is set."""
        env = os.environ if env is None else env
        for var, value in self.as_env().items():
            env.setdefault(var, value)


def config_path(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("TEZDIVE_CONFIG"):
        return Path(env["TEZDIVE_CONFIG"]).expanduser()
    base = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base).expanduser() / "tezdive" / "config.toml"


class ConfigError(ValueError):
    pass


def load_config(env: Mapping[str, str] | None = None, path: Path | None = None) -> TezDiveConfig:
    env = os.environ if env is None else env
    path = path or config_path(env)
    cfg = TezDiveConfig()
    file_values: dict[str, object] = {}
    if path.is_file():
        try:
            with path.open("rb") as fh:
                file_values = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ConfigError(f"cannot read {path}: {e}") from e
        cfg.path = path
        unknown = sorted(set(file_values) - set(ENV_KEYS))
        if unknown:
            print(f"tezdive: ignoring unknown keys in {path}: {', '.join(unknown)}", file=sys.stderr)
    for key, var in ENV_KEYS.items():
        if env.get(var):
            setattr(cfg, key, env[var])
            cfg.sources[key] = "env"
        elif file_values.get(key) not in (None, ""):
            setattr(cfg, key, str(file_values[key]))
            cfg.sources[key] = "file"
    if cfg.platform not in PLATFORMS:
        raise ConfigError(f"platform must be one of {', '.join(PLATFORMS)}, got {cfg.platform!r}")
    return cfg
