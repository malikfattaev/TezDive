# Provider plugins

A provider plugin adds an AI provider to TezDive without changing TezDive's code: how you sign in
to it, and how TezDive talks to it. It is a folder with one JSON file (and, if you need custom
code, one Python file).

```
~/Library/Application Support/TezDive/providers/      (TEZDIVE_PROVIDERS_DIR overrides this;
  openrouter/                                         ~/.config/tezdive/providers off macOS)
    provider.json
  my-provider/
    provider.json
    planner.py          only for "format": "python"
```

Use it as the planner with `plugin:<id>` (the model from the manifest) or `plugin:<id>:<model>`:

```sh
tezdive providers                                   # list plugins, valid or not, and why
tezdive providers --json                            # the same, for the app
echo "$KEY" | tezdive check-key plugin:openrouter   # does this credential work? (one JSON line)
TEZDIVE_PROVIDER_TOKEN_OPENROUTER=... tezdive run "open Notes" --planner plugin:openrouter
```

Two examples to copy: [`examples/openrouter`](examples/openrouter/provider.json) (an API key)
and [`examples/oauth-template`](examples/oauth-template/provider.json) (sign-in with OAuth;
replace every `YOUR-...` value). OpenRouter is also built in (`openrouter:<model>`); the plugin
shows how the same thing is written as a plugin.

## provider.json

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | 1-40 characters: `a-z`, `0-9`, `-`, `_`. Must equal the folder name. |
| `title` | yes | Name shown in the app, e.g. "OpenRouter". |
| `subtitle` | no | One line under the title. |
| `experimental` | no | `true` shows it as experimental. Default `false`. |
| `auth` | yes | How the user signs in. See below. |
| `planner` | yes | How TezDive talks to the provider. See below. |

Fields whose name starts with `_` (like `_comment`) are ignored, anywhere. Any other unknown
field is an error, so a typo is caught.

### auth

`kind` is one of:

- `"key"`: the user pastes a key. Optional: `key_label` (default "API key"), `key_url` (where
  to get one, https), `key_env` (an environment variable that may also hold the key, e.g.
  `OPENROUTER_API_KEY`, for use outside the app).
- `"none"`: nothing to sign in to (a server on your own machine). `{token}` cannot be used.
- `"oauth"`: the user signs in in the browser. The app runs the flow; TezDive's core only gets
  the resulting access token.

| OAuth field | Required | Meaning |
|---|---|---|
| `authorize_url` | yes | The provider's authorization endpoint (https). |
| `token_url` | yes | The token endpoint (https). |
| `client_id` | yes | The app's client id registered with the provider. |
| `client_secret` | no | Only if the provider insists. A secret shipped in an app is not secret. |
| `scopes` | no | List of scope strings; sent space-separated. |
| `redirect_port` | yes | 1024-65535. The app listens on `http://<redirect_host>:<port><redirect_path>`. |
| `redirect_path` | no | Default `/callback`. |
| `redirect_host` | no | `127.0.0.1` (default) or `localhost`: whichever the provider has registered. |
| `pkce` | no | Default `true` (S256). May be `false` only with a `client_secret`. |
| `extra_authorize_params` | no | Extra query parameters for the authorize URL, e.g. `{"prompt": "consent"}`. |
| `token_style` | no | How the token request body is sent: `form` (default, `application/x-www-form-urlencoded`) or `json`. |

What the app does with these (the contract for the Mac app):

1. Opens `authorize_url?response_type=code&client_id=...&redirect_uri=...&scope=...&state=<random>`
   `&code_challenge=<S256 of verifier>&code_challenge_method=S256` plus `extra_authorize_params`.
2. Waits for the redirect on the local port, checks `state`, and posts to `token_url`:
   `grant_type=authorization_code, code, redirect_uri, client_id, code_verifier`
   (and `client_secret` if given), as `token_style` says.
3. Keeps `access_token`, `refresh_token` and `expires_in` in the Keychain, and refreshes
   (`grant_type=refresh_token`) before starting TezDive when the token is old.
4. Starts TezDive with `TEZDIVE_PROVIDER_TOKEN_<ID>=<access token>` and `--planner plugin:<id>`.

### The credential

TezDive reads the credential from the environment, never from a file:
`TEZDIVE_PROVIDER_TOKEN_<ID>` (the id in capitals, other characters as `_`: `my-co` becomes
`TEZDIVE_PROVIDER_TOKEN_MY_CO`), and if that is not set, the `auth.key_env` variable. For a key
plugin the token is the key; for OAuth it is the access token.

### planner

| Field | Required | Meaning |
|---|---|---|
| `format` | yes | `anthropic-messages`, `openai-chat`, `openai-responses` or `python`. |
| `base_url` | yes (not for python) | https, or http only for localhost. See the table below. |
| `model` | no | Default model id. `plugin:<id>:<model>` overrides it. Needed by one of the two. |
| `auth_header` | no | Where the credential goes, as `"Name: value with {token}"`. |
| `headers` | no | More headers, `{"Name": "value"}`; values may use `{token}`. |
| `params` | no | Extra JSON fields for every request body, e.g. `{"reasoning": {"effort": "low"}}`. |
| `max_tokens_param` | no | openai-chat only: `max_tokens` (default) or `max_completion_tokens`. |
| `python` | python only | The `.py` file in the plugin folder, e.g. `planner.py`. |

`{token}` is the only placeholder; anything else in braces is sent as written.

| format | Request | `base_url` example | Default `auth_header` |
|---|---|---|---|
| `anthropic-messages` | `POST {base_url}/v1/messages`, streamed | `https://api.example.com` | `x-api-key: {token}` |
| `openai-chat` | `POST {base_url}/chat/completions`, streamed | `https://api.example.com/v1` | `Authorization: Bearer {token}` |
| `openai-responses` | `POST {base_url}/responses`, streamed, `store: false` | `https://api.example.com/v1` | `Authorization: Bearer {token}` |

Screenshots are sent in each format's own image form (base64). The Anthropic and OpenAI SDKs
are used underneath, but they never add their own company's credentials: headers such as
`Authorization`, `X-Api-Key` or `OpenAI-Organization` go out only if the plugin sets them, so a
key in `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is never sent to a plugin's server.

### format "python"

For a provider that fits none of the formats. `planner.py` must define:

```python
from tezdive.core.interfaces import Planner


def make_planner(token: str, config: dict) -> Planner:
    ...
```

`config` holds `id`, `title`, `model` (or None), `base_url`, `params`, `headers` (with
`{token}` already filled in) and `folder`. The returned object must subclass
`tezdive.core.interfaces.Planner`: an async `stream(messages, *, max_tokens)` that yields text
as it arrives and stops cleanly when cancelled, and optionally `warm()`. The existing adapters in
`tezdive/decide/planners/` are good starting points; a minimal one:

```python
from tezdive.decide.planners.openai_compat import OpenAICompatiblePlanner


def make_planner(token, config):
    return OpenAICompatiblePlanner(config["model"] or "my-default", base_url=config["base_url"],
                                   api_key=token, headers={"X-Client": "tezdive"})
```

The file is loaded under its own module name (`tezdive_provider_<id>`); other files in the
folder are not importable. If loading it or `make_planner` fails, TezDive shows one plain line,
e.g. `provider plugin "my-provider": make_planner failed: ValueError: ...`, with the token
removed. `tezdive check-key plugin:<id>` asks the plugin's planner for one short answer; an
exception with a `status_code` (as the SDKs raise) is read like an HTTP status (401 = wrong key).

**A python plugin is code that runs with your permissions.** Install only plugins you trust.
`tezdive providers` checks the manifest and that the file exists, but never runs it.

## Checking a plugin

`tezdive providers` says for each folder `ok` or `invalid:` followed by every problem found,
e.g. `planner.base_url: missing; auth.redirect_port: must be a whole number from 1024 to 65535`.

`tezdive check-key plugin:<id>` reads the credential from stdin and prints one JSON line:
`{"ok": true}`, or `{"ok": false, "reason": ..., "message": ...}` with reason `wrong-key`,
`no-credit`, `offline`, `other`, or `bad-plugin` (the plugin itself cannot be used; the message
says why). For the built-in formats it sends the smallest request (`"hi"`, 1-16 output tokens)
to the plugin's `model`.

## Limits

Written and tested against recorded and made-up answers only; no plugin has been run against a
real provider yet. Sign-in (OAuth, Keychain, refresh) is the Mac app's job and lives there.

## Built in: Claude Code as the planner (`claude-code:<model>`)

Not a plugin, but the other way to use a Claude plan instead of an API key: TezDive runs the
official `claude` program that is already installed and signed in on this Mac, in headless mode,
and uses it as its brain. Requests count against **your Claude plan's limits, through Claude
Code**; no API key is needed or used (TezDive does not pass `ANTHROPIC_API_KEY` on to it, and never
reads Claude Code's sign-in or settings).

```sh
tezdive check-key claude-code              # installed? signed in? (one tiny real request; no key on stdin)
tezdive run "open Notes" --planner claude-code:sonnet      # or opus, haiku, or a full model id
```

`check-key` prints `{"ok": true, "model": "claude-sonnet-5-5"}`, or `ok: false` with reason
`not-installed`, `not-signed-in`, `limit`, `offline` or `other` and a plain sentence. The program is
`TEZDIVE_CLAUDE_BIN`, else `claude` on PATH, else `~/.local/bin/claude` and the other usual places.

How it runs (`tezdive/decide/planners/claude_code.py`): one long-lived
`claude -p --input-format stream-json --output-format stream-json --include-partial-messages`
process per conversation, with TezDive's system prompt, no tools, no MCP servers, no settings files,
no saved session, `--effort low` (or `TEZDIVE_EFFORT`), in an empty folder of its own. Each turn
writes one user message (text and screenshots) and streams the text back; later turns send only
what is new. A cut-off answer is interrupted, not left running; a process that dies before writing
anything is restarted once with the whole history; a new task or a trimmed history starts a new
process. Claude Code adds about 500 tokens of its own context (date, environment) and does not
enforce TezDive's `max_tokens`.

Measured on 16 Dec 2026 (Claude Code 2.1.348, Sonnet 5.5, TezDive's real system prompt, three short
turns of one conversation, one run each, so treat as rough):

| time to first text | turn 1 (new process) | turn 2 | turn 3 |
|---|---|---|---|
| `claude-code:sonnet` | 1.33 s | 1.16 s | 1.12 s |
| `anthropic:claude-sonnet-5-5` (API key) | 0.79 s | 0.69 s | 0.67 s |

So Claude Code costs about 0.45 s more per turn than the API, plus ~0.2 s to start on the first
turn. `tezdive check-key claude-code` took 1.7 s.
