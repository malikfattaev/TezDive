"""AI-provider plugins: add a provider (how to sign in, how to talk to it) without changing
TezDive's code. The format is documented for plugin authors in docs/providers/README.md.

A plugin is a folder `<providers dir>/<id>/` holding `provider.json` (and, for the "python"
format, a `planner.py`). The providers dir is `TEZDIVE_PROVIDERS_DIR`, else
`~/Library/Application Support/TezDive/providers` on macOS and `~/.config/tezdive/providers`
elsewhere. The planner spec is `plugin:<id>` or `plugin:<id>:<model>`.

The credential is never stored here: it comes from the environment, `TEZDIVE_PROVIDER_TOKEN_<ID>`
(the Mac app sets it from the Keychain after a sign-in) or the env named by `auth.key_env`.
Signing in (OAuth with PKCE, a pasted key) is the app's job; this module only reads the result.

Listing and validating plugins never runs plugin code. `planner.py` runs only when a planner
is built from it.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...core.interfaces import Planner
from .base import PlannerConfigError

FORMATS = ("anthropic-messages", "openai-chat", "openai-responses", "python")
AUTH_KINDS = ("key", "oauth", "none")
TOKEN_STYLES = ("form", "json")
MANIFEST = "provider.json"
PLACEHOLDER = "{token}"

_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
# The SDKs write these headers with this exact spelling; using it lets a plugin's value replace
# the SDK's instead of going out next to it.
_CANONICAL = {"authorization": "Authorization", "x-api-key": "X-Api-Key",
              "anthropic-version": "anthropic-version"}
# Headers an SDK adds by itself from its own environment variables or key. A plugin's server is
# not that SDK's company, so they are left out unless the plugin sets them.
_SDK_OWN = {"anthropic-messages": ("Authorization", "X-Api-Key"),
            "openai-chat": ("Authorization", "OpenAI-Organization", "OpenAI-Project"),
            "openai-responses": ("Authorization", "OpenAI-Organization", "OpenAI-Project")}
_DEFAULT_AUTH_HEADER = {"anthropic-messages": "x-api-key: {token}"}  # others: Bearer


class PluginError(PlannerConfigError):
    """A plugin that cannot be used. The message says which plugin and what to fix."""


@dataclass(frozen=True)
class AuthSpec:
    kind: str  # key | oauth | none
    key_label: str = "API key"
    key_url: str | None = None
    key_env: str | None = None
    # oauth
    authorize_url: str | None = None
    token_url: str | None = None
    client_id: str | None = None
    client_secret: str | None = None  # some providers want one even for apps; it is not secret there
    scopes: tuple[str, ...] = ()
    redirect_port: int | None = None
    redirect_path: str = "/callback"
    redirect_host: str = "127.0.0.1"  # or "localhost", whichever the provider registered
    pkce: bool = True
    extra_authorize_params: dict[str, str] = field(default_factory=dict)
    token_style: str = "form"


@dataclass(frozen=True)
class PlannerFormat:
    format: str
    base_url: str | None = None
    model: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    auth_header: str | None = None
    python: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    max_tokens_param: str = "max_tokens"


@dataclass(frozen=True)
class ProviderPlugin:
    id: str
    title: str
    subtitle: str
    experimental: bool
    auth: AuthSpec
    planner: PlannerFormat
    folder: Path | None = None

    @property
    def token_env(self) -> str:
        return token_env_name(self.id)

    def summary(self) -> dict[str, Any]:
        """What the app needs to show the plugin and sign in. No header values."""
        auth = {k: v for k, v in self.auth.__dict__.items() if v not in (None, (), {})}
        if "scopes" in auth:
            auth["scopes"] = list(auth["scopes"])
        return {"id": self.id, "title": self.title, "subtitle": self.subtitle,
                "experimental": self.experimental, "auth": auth, "token_env": self.token_env,
                "planner": {"format": self.planner.format, "base_url": self.planner.base_url,
                            "model": self.planner.model}}


@dataclass(frozen=True)
class PluginEntry:
    """One folder in the providers dir: a plugin, or why it is not one."""

    id: str
    folder: Path
    plugin: ProviderPlugin | None = None
    error: str | None = None


# ---------------------------------------------------------------- where plugins live


def providers_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("TEZDIVE_PROVIDERS_DIR"):
        return Path(env["TEZDIVE_PROVIDERS_DIR"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "TezDive" / "providers"
    return Path.home() / ".config" / "tezdive" / "providers"


def token_env_name(plugin_id: str) -> str:
    """`my-co` -> `TEZDIVE_PROVIDER_TOKEN_MY_CO`."""
    return "TEZDIVE_PROVIDER_TOKEN_" + re.sub(r"[^A-Za-z0-9]", "_", plugin_id).upper()


# ---------------------------------------------------------------- validation


class _Problems:
    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, where: str, what: str) -> None:
        self.items.append(f"{where}: {what}")

    def text(self, obj: Mapping[str, Any], key: str, where: str, *, required: bool = False,
             default: str | None = None) -> str | None:
        v = obj.get(key)
        if v is None:
            if required:
                self.add(where + key, "missing")
            return default
        if not isinstance(v, str) or not v.strip():
            self.add(where + key, "must be a non-empty string")
            return default
        return v.strip()

    def url(self, obj: Mapping[str, Any], key: str, where: str, *, required: bool = False) -> str | None:
        v = self.text(obj, key, where, required=required)
        if v is None:
            return None
        local = re.match(r"^http://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(/|$)", v)
        if not (v.startswith("https://") or local):
            self.add(where + key, f"{v!r} must start with https:// (http:// only for localhost)")
            return None
        return v

    def unknown(self, obj: Mapping[str, Any], allowed: set[str], where: str) -> None:
        for k in obj:
            if k not in allowed and not k.startswith("_"):  # "_comment" and the like are fine
                self.add(where + k, f"unknown field (known: {', '.join(sorted(allowed))})")


_TOP = {"id", "title", "subtitle", "experimental", "auth", "planner"}
_AUTH = {"kind", "key_label", "key_url", "key_env", "authorize_url", "token_url", "client_id",
         "client_secret", "scopes", "redirect_port", "redirect_path", "redirect_host", "pkce",
         "extra_authorize_params", "token_style"}
_PLANNER = {"format", "base_url", "model", "headers", "auth_header", "python", "params", "max_tokens_param"}


def parse_header(line: str) -> tuple[str, str]:
    """`"Authorization: Bearer {token}"` -> ("Authorization", "Bearer {token}")."""
    name, sep, value = line.partition(":")
    name = name.strip()
    if not sep or not _HEADER_NAME.match(name):
        raise ValueError(f'{line!r} is not "Header-Name: value"')
    return name, value.strip()


def validate_manifest(data: Any, folder: Path | None = None) -> ProviderPlugin:
    """Check a parsed provider.json. Raises PluginError listing every problem found."""
    label = folder.name if folder is not None else "?"
    if not isinstance(data, dict):
        raise PluginError(f'provider plugin "{label}": provider.json must hold a JSON object')
    p = _Problems()
    p.unknown(data, _TOP, "")

    pid = data.get("id")
    if not isinstance(pid, str) or not _ID.match(pid):
        p.add("id", "must be 1-40 characters: lower-case letters, digits, - and _, starting with a "
                    "letter or digit")
        pid = label
    elif folder is not None and folder.name != pid:
        p.add("id", f"{pid!r} must match the folder name {folder.name!r}")
    title = p.text(data, "title", "", required=True) or pid
    subtitle = p.text(data, "subtitle", "", default="") or ""
    experimental = data.get("experimental", False)
    if not isinstance(experimental, bool):
        p.add("experimental", "must be true or false")
        experimental = False

    auth = _validate_auth(data.get("auth"), p)
    planner = _validate_planner(data.get("planner"), auth, folder, p)
    if p.items:
        raise PluginError(f'provider plugin "{pid}": ' + "; ".join(p.items))
    return ProviderPlugin(pid, title, subtitle, experimental, auth, planner, folder)


def _validate_auth(raw: Any, p: _Problems) -> AuthSpec:
    if not isinstance(raw, dict):
        p.add("auth", "missing (an object with \"kind\": " + " | ".join(AUTH_KINDS) + ")")
        return AuthSpec("none")
    p.unknown(raw, _AUTH, "auth.")
    kind = raw.get("kind")
    if kind not in AUTH_KINDS:
        p.add("auth.kind", f"must be one of {', '.join(AUTH_KINDS)}")
        return AuthSpec("none")
    kw: dict[str, Any] = {"kind": kind}
    kw["key_label"] = p.text(raw, "key_label", "auth.", default="API key")
    kw["key_url"] = p.url(raw, "key_url", "auth.")
    key_env = p.text(raw, "key_env", "auth.")
    if key_env and not _ENV.match(key_env):
        p.add("auth.key_env", f"{key_env!r} is not an environment variable name")
        key_env = None
    kw["key_env"] = key_env
    if kind != "oauth":
        for k in _AUTH - {"kind", "key_label", "key_url", "key_env"}:
            if k in raw:
                p.add("auth." + k, 'only used with "kind": "oauth"')
        return AuthSpec(**kw)

    kw["authorize_url"] = p.url(raw, "authorize_url", "auth.", required=True)
    kw["token_url"] = p.url(raw, "token_url", "auth.", required=True)
    kw["client_id"] = p.text(raw, "client_id", "auth.", required=True)
    kw["client_secret"] = p.text(raw, "client_secret", "auth.")
    scopes = raw.get("scopes", [])
    if not isinstance(scopes, list) or not all(isinstance(s, str) and s and " " not in s for s in scopes):
        p.add("auth.scopes", 'must be a list of scope strings, e.g. ["openid", "offline_access"]')
        scopes = []
    kw["scopes"] = tuple(scopes)
    port = raw.get("redirect_port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        p.add("auth.redirect_port", "must be a whole number from 1024 to 65535 (the app listens on "
                                    "http://<redirect_host>:<port><redirect_path>)")
        port = None
    kw["redirect_port"] = port
    path = p.text(raw, "redirect_path", "auth.", default="/callback") or "/callback"
    if not path.startswith("/"):
        p.add("auth.redirect_path", 'must start with "/"')
    kw["redirect_path"] = path
    host = raw.get("redirect_host", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost"):
        p.add("auth.redirect_host", 'must be "127.0.0.1" or "localhost"')
        host = "127.0.0.1"
    kw["redirect_host"] = host
    pkce = raw.get("pkce", True)
    if not isinstance(pkce, bool):
        p.add("auth.pkce", "must be true or false")
        pkce = True
    elif not pkce and not kw["client_secret"]:
        p.add("auth.pkce", "can be false only with a client_secret (an app cannot keep a secret; "
                           "keep PKCE on)")
    kw["pkce"] = pkce
    extra = raw.get("extra_authorize_params", {})
    if not isinstance(extra, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in extra.items()):
        p.add("auth.extra_authorize_params", "must be an object of string values")
        extra = {}
    kw["extra_authorize_params"] = dict(extra)
    style = raw.get("token_style", "form")
    if style not in TOKEN_STYLES:
        p.add("auth.token_style", f"must be one of {', '.join(TOKEN_STYLES)}")
        style = "form"
    kw["token_style"] = style
    return AuthSpec(**kw)


def _validate_planner(raw: Any, auth: AuthSpec, folder: Path | None, p: _Problems) -> PlannerFormat:
    if not isinstance(raw, dict):
        p.add("planner", "missing (an object with \"format\": " + " | ".join(FORMATS) + ")")
        return PlannerFormat("python")
    p.unknown(raw, _PLANNER, "planner.")
    fmt = raw.get("format")
    if fmt not in FORMATS:
        p.add("planner.format", f"must be one of {', '.join(FORMATS)}")
        return PlannerFormat("python")
    base_url = p.url(raw, "base_url", "planner.", required=fmt != "python")
    model = p.text(raw, "model", "planner.")

    headers: dict[str, str] = {}
    raw_headers = raw.get("headers", {})
    if not isinstance(raw_headers, dict):
        p.add("planner.headers", 'must be an object, e.g. {"HTTP-Referer": "https://example.com"}')
    else:
        for name, value in raw_headers.items():
            if not _HEADER_NAME.match(str(name)) or not isinstance(value, str):
                p.add(f"planner.headers.{name}", "needs a plain header name and a string value")
            else:
                headers[name] = value
    auth_header = p.text(raw, "auth_header", "planner.")
    if auth_header is not None:
        try:
            parse_header(auth_header)
        except ValueError as e:
            p.add("planner.auth_header", str(e))
        if PLACEHOLDER not in auth_header:
            p.add("planner.auth_header", f"must contain {PLACEHOLDER} where the credential goes")
    uses_token = PLACEHOLDER in (auth_header or "") or any(PLACEHOLDER in v for v in headers.values())
    if auth.kind == "none" and uses_token:
        p.add("planner", f'{PLACEHOLDER} is used but "auth.kind" is "none", so there is no token')

    python = p.text(raw, "python", "planner.", required=fmt == "python")
    if python is not None:
        rel = Path(python)
        if rel.is_absolute() or ".." in rel.parts or rel.suffix != ".py":
            p.add("planner.python", "must be a .py file inside the plugin folder, e.g. \"planner.py\"")
            python = None
        elif folder is not None and not (folder / rel).is_file():
            p.add("planner.python", f"{python} not found in {folder}")
    params = raw.get("params", {})
    if not isinstance(params, dict):
        p.add("planner.params", "must be an object (extra fields for every request)")
        params = {}
    mtp = raw.get("max_tokens_param", "max_tokens")
    if mtp not in ("max_tokens", "max_completion_tokens"):
        p.add("planner.max_tokens_param", "must be max_tokens or max_completion_tokens")
        mtp = "max_tokens"
    return PlannerFormat(fmt, base_url, model, headers, auth_header, python, dict(params), mtp)


# ---------------------------------------------------------------- loading


def load_plugin(plugin_id: str, env: Mapping[str, str] | None = None) -> ProviderPlugin:
    root = providers_dir(env)
    if not _ID.match(plugin_id):
        raise PluginError(f"{plugin_id!r} is not a provider plugin id (lower-case letters, digits, - and _)")
    folder = root / plugin_id
    path = folder / MANIFEST
    if not path.is_file():
        known = ", ".join(e.id for e in discover(env)) or "none"
        raise PluginError(f'no provider plugin "{plugin_id}": {path} not found (installed: {known})')
    return _read(path)


def _read(path: Path) -> ProviderPlugin:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        raise PluginError(f'provider plugin "{path.parent.name}": cannot read {MANIFEST}: {e}') from None
    except json.JSONDecodeError as e:
        raise PluginError(f'provider plugin "{path.parent.name}": {MANIFEST} is not valid JSON '
                          f"(line {e.lineno}, column {e.colno}: {e.msg})") from None
    return validate_manifest(data, path.parent)


def discover(env: Mapping[str, str] | None = None) -> list[PluginEntry]:
    """Every folder with a provider.json, valid or not, sorted by id. Runs no plugin code."""
    root = providers_dir(env)
    if not root.is_dir():
        return []
    out: list[PluginEntry] = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or not (folder / MANIFEST).is_file():
            continue
        try:
            out.append(PluginEntry(folder.name, folder, _read(folder / MANIFEST)))
        except PluginError as e:
            out.append(PluginEntry(folder.name, folder, error=str(e)))
    return out


# ---------------------------------------------------------------- credentials and headers


def find_token(plugin: ProviderPlugin, env: Mapping[str, str] | None = None) -> str:
    """The credential from the environment; "" for a plugin with no sign-in."""
    env = os.environ if env is None else env
    names = [plugin.token_env] + ([plugin.auth.key_env] if plugin.auth.key_env else [])
    for name in names:
        if (env.get(name) or "").strip():
            return env[name].strip()
    if plugin.auth.kind == "none":
        return ""
    how = "sign in from TezDive's Settings" if plugin.auth.kind == "oauth" else "add the key in TezDive's Settings"
    raise PluginError(f'provider plugin "{plugin.id}" needs a credential: {how}, or set '
                      f"{' or '.join(names)}")


def render(template: str, token: str) -> str:
    """Put the credential where `{token}` is. No other placeholder is read."""
    return template.replace(PLACEHOLDER, token)


def plugin_headers(plugin: ProviderPlugin, token: str) -> dict[str, str | None]:
    """The HTTP headers for a built-in format, credential filled in. A None value leaves out a
    header the SDK would send by itself (see `_SDK_OWN`)."""
    fmt = plugin.planner.format
    out: dict[str, str | None] = {}
    for name, value in plugin.planner.headers.items():
        out[_CANONICAL.get(name.lower(), name)] = render(value, token)
    auth_line = plugin.planner.auth_header
    if auth_line is None and plugin.auth.kind != "none":
        auth_line = _DEFAULT_AUTH_HEADER.get(fmt, "Authorization: Bearer {token}")
    if auth_line is not None:
        name, value = parse_header(auth_line)
        out[_CANONICAL.get(name.lower(), name)] = render(value, token)
    present = {k.lower() for k in out}
    for name in _SDK_OWN.get(fmt, ()):
        if name.lower() not in present:
            out[name] = None
    return out


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "***") if token else text


# ---------------------------------------------------------------- building a planner


@dataclass(frozen=True)
class ResolvedPlugin:
    plugin: ProviderPlugin
    model: str
    token: str


def resolve(rest: str, env: Mapping[str, str] | None = None) -> ResolvedPlugin:
    """`rest` is what follows "plugin:" in a spec: `<id>` or `<id>:<model>` (the model may hold
    colons). Checks the manifest, the model and the credential; builds nothing."""
    plugin_id, _, model = rest.strip().partition(":")
    if not plugin_id:
        raise PluginError('planner spec "plugin:" needs a plugin id: "plugin:<id>" or "plugin:<id>:<model>"')
    plugin = load_plugin(plugin_id.strip().lower(), env)
    model = model.strip() or (plugin.planner.model or "")
    if not model and plugin.planner.format != "python":
        raise PluginError(f'provider plugin "{plugin.id}" names no model: use "plugin:{plugin.id}:<model>" '
                          'or add "model" to its planner section')
    return ResolvedPlugin(plugin, model, find_token(plugin, env))


def make_plugin_planner(rest: str, *, env: Mapping[str, str] | None = None, **kwargs: Any) -> Planner:
    r = resolve(rest, env)
    return build_planner(r.plugin, r.model, r.token, env=env, **kwargs)


def build_planner(plugin: ProviderPlugin, model: str, token: str, *,
                  env: Mapping[str, str] | None = None, **kwargs: Any) -> Planner:
    """Extra kwargs go to the adapter (e.g. `http_client` in tests, `temperature`)."""
    spec = plugin.planner
    name = f"plugin:{plugin.id}:{model}" if model else f"plugin:{plugin.id}"
    if spec.format == "python":
        return _python_planner(plugin, model, token)
    headers = plugin_headers(plugin, token)
    # The SDKs read their company's key from the environment when given none; a placeholder
    # stops that, and plugin_headers() keeps the placeholder off the wire.
    api_key = token or "tezdive-plugin-no-key"
    # params go in the JSON body as they are, whatever the SDK knows about
    extra = {**({"extra_body": dict(spec.params)} if spec.params else {}), **(kwargs.pop("extra", None) or {})}
    if spec.format == "anthropic-messages":
        from .anthropic_api import AnthropicPlanner, speed_settings

        effort = ((env if env is not None else os.environ).get("TEZDIVE_EFFORT") or "").lower()
        extra = {**speed_settings(model, effort), **extra}
        return AnthropicPlanner(model, api_key=api_key, base_url=spec.base_url, name=name,
                                headers=headers, extra=extra, **kwargs)
    if spec.format == "openai-chat":
        from .openai_compat import OpenAICompatiblePlanner

        kwargs.setdefault("max_tokens_param", spec.max_tokens_param)
        return OpenAICompatiblePlanner(model, base_url=spec.base_url, api_key=api_key, name=name,
                                       headers=headers, extra=extra, **kwargs)
    from .openai_responses import OpenAIResponsesPlanner

    return OpenAIResponsesPlanner(model, base_url=spec.base_url, api_key=api_key, name=name,
                                  headers=headers, extra=extra, **kwargs)


def _python_planner(plugin: ProviderPlugin, model: str, token: str) -> Planner:
    """Load planner.py under its own module name and call make_planner(token, config)."""
    assert plugin.folder is not None and plugin.planner.python is not None
    path = plugin.folder / plugin.planner.python
    module_name = "tezdive_provider_" + re.sub(r"\W", "_", plugin.id)
    config = {
        "id": plugin.id, "title": plugin.title, "model": model or None,
        "base_url": plugin.planner.base_url, "params": dict(plugin.planner.params),
        "headers": {k: render(v, token) for k, v in plugin.planner.headers.items()},
        "folder": str(plugin.folder),
    }
    where = f'provider plugin "{plugin.id}"'
    sys.modules.pop(module_name, None)  # a fresh copy each time: edits to planner.py take effect
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module  # dataclasses and pickling look it up there
        spec.loader.exec_module(module)
    except Exception as e:  # noqa: BLE001 - plugin code can raise anything
        sys.modules.pop(module_name, None)
        raise PluginError(f"{where}: {plugin.planner.python} failed to load: "
                          f"{type(e).__name__}: {_scrub(str(e), token)}") from None
    factory = getattr(module, "make_planner", None)
    if not callable(factory):
        raise PluginError(f"{where}: {plugin.planner.python} has no make_planner(token, config) function")
    try:
        planner = factory(token, config)
    except Exception as e:  # noqa: BLE001
        raise PluginError(f"{where}: make_planner failed: {type(e).__name__}: {_scrub(str(e), token)}") from None
    if not isinstance(planner, Planner):
        raise PluginError(f"{where}: make_planner returned {type(planner).__name__}, not a "
                          "tezdive.core.interfaces.Planner")
    if getattr(planner, "name", "abstract") == "abstract":
        planner.name = f"plugin:{plugin.id}" + (f":{model}" if model else "")
    return planner
