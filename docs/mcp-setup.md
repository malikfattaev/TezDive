# Using Tandem from a coding agent (MCP)

Tandem ships an MCP server so GitHub Copilot CLI, Claude Code, Codex (or any MCP client)
can operate the desktop: `tandem mcp` speaks MCP over stdio. Everything below registers
that one command.

> **It drives the real desktop.** The coding agent's calls move your mouse and type on
> your screen. Risky actions (sending, deleting, paying, passwords, system settings)
> pause and come back as `needs_input`; the agent is told to ask you, not to approve on
> your behalf. Move the mouse or press a key to take over at any time; `stop()` halts
> everything.

## Use your Claude plan: let Claude Code drive

Claude Code, signed in with your Claude plan (Pro or Max), can be the brain while Tandem gives it
eyes and hands. Tandem needs **no API key and no planner** for this: Claude Code reads the screen
with `screen()`, decides each step itself and sends Tandem's own command lines with `act()`. It is
typed, not spoken: you talk to Claude Code in the terminal.

**1. Add Tandem to Claude Code** (one line, in any terminal):

```bash
claude mcp add --scope user tandem -- /Applications/Tandem.app/Contents/Resources/python/bin/python3 -m tandem.interface.cli mcp --overlay
```

That uses the Python inside the installed Tandem.app. Release builds made from this version on
carry the MCP package (`app/macos/requirements.lock` has the `mcp` extra); an older app answers
"needs the official MCP SDK": update it, or use a checkout as below. From a checkout instead, use the absolute path of its `tandem` executable:

```bash
claude mcp add --scope user tandem -- /Users/you/tandem/.venv/bin/tandem mcp --overlay
```

`--scope user` makes it available in every project. `claude mcp get tandem` shows what was saved;
`claude mcp remove tandem --scope user` takes it out. Tandem.app's Settings has a row, "Use Tandem
from Claude Code", whose button copies the first command.

**2. Permissions.** macOS gives them to the app that started the process, which is the terminal
that runs Claude Code (Terminal, iTerm, Ghostty, VS Code...), not Tandem.app. In System Settings >
Privacy & Security, turn on for that terminal:
- **Accessibility**: to read the window and click and type,
- **Screen Recording**: for `screenshot()` and to see changes,
- **Input Monitoring**: so your own mouse or keys stop Tandem at once.

Then quit and reopen the terminal. If a tool says "missing permission", it names the one.

**3. Use it.** Start `claude`, check `/mcp` shows `tandem` connected, and ask for something on the
desktop. Claude Code asks before each new tool the first time; you can allow `mcp__tandem__screen`,
`find` and `screenshot` for good (they only read), and keep `act` and `confirm` on ask.

Example (shortened):

```text
> In Notes, start a new note that says "Call the plumber", then email it to Maya.

● tandem - screen()
  App: Notes | Window: "Notes"  …  #e14 button "New Note" …
● tandem - act("click #e14")
  {state: done, screen: "Changes. … + #e31 textarea '' (focused)"}
● tandem - act("type \"Call the plumber\" into #e31")
  {state: done, …}
● tandem - act("open \"Mail\"\nkey cmd+n")
  {state: done, screen: "(screen changed a lot: full tree) App: Mail | Window: New Message …"}
● tandem - act("type \"maya@example.com\" into #e5\ntype \"Call the plumber\" into #e9\nclick #e2")
  {state: needs_input, confirm_id: c1,
   description: "Send this email? To: maya@example.com | Says: Call the plumber (Click 'Send' in Mail)"}

  Tandem wants to send this email to maya@example.com, saying "Call the plumber". Send it?

> yes, send it

● tandem - confirm("c1", yes=true)
  {state: done, results: ["ok: type …", "ok: type …", "ok: click #e2"]}
  Sent.
```

How it stays safe and in your hands:
- **Risky actions never just run.** Send, post, delete, pay, typing a password: `act` stops before
  it with `needs_input` and the full description (recipient, text, amount). Only
  `confirm(id, yes=true)` lets it happen, and Claude Code is told to send that only when *you* said
  yes. Anything but a yes is a no. A question nobody answers is dropped after 10 minutes.
- **You can take over at any moment.** Move the mouse or press a key and the act stops; Claude
  Code is told not to go on until you say so. Escape twice stops everything; so does asking Claude
  Code to call `stop()`.
- **Before acting on a yes** Tandem looks at the screen again; if the draft or window changed while
  you were deciding, nothing is done.

The pointer and outline: `--overlay` makes the MCP server start its own overlay, so you see
Tandem's pointer go to each control and a line round it. It cannot use the overlay of the running
Tandem.app (that one is a child of the app and listens only to it), so two overlays may be on screen
at once; leave `--overlay` out to have none. Not checked on a real Mac yet.

What it does not do: speak or listen (that is Tandem.app's live mode), remember things between
sessions, or use Tandem's own planner. `do_task` needs a planner key (sections 3 and 5) and
otherwise answers with a plain message pointing at these tools.

Tools for this mode:

| Tool | What it does |
| --- | --- |
| `screen()` | Read-only: front app and window, the open windows (`#w` ids), and its elements as `#id role 'name' value`. Start here. |
| `act(lines)` | Runs one or more lines of Tandem's command language (`click #e12`, `type "x" into #e3`, `key cmd+n`, `open "Safari"`, `scroll down 5`, `drag #e4 to #e9`, `window top-left "https://…"`, `find "…"`, `draw circle #e3`, `canvas …`). Stops at the first failure. Returns `{state, results, not_run, screen (the changes), next}`. |
| `confirm(confirm_id, yes)` | Answers a `needs_input` from `act`, only with your yes or no. |
| `find(text)` | Read-only: searches all the text in the front window, including what `screen()` leaves out. |
| `screenshot(max_width=1280)` | Read-only: a PNG of the whole screen and how its pixels map to `@x,y` points. Only when the text is not enough. |
| `stop()` | Stops an act (and cancels a waiting question) or a task. |

## 1. Install and check

```bash
uv pip install -e ".[mcp,llm]"      # from a checkout; add ,macos on a Mac
tandem doctor                        # permissions, planner key, Dexter server, mic
```

`tandem doctor` must show `ok` for the platform (on macOS: Accessibility and Screen
Recording for the app that launches Tandem; for MCP that is your terminal or the coding
agent's process) and for the planner key.

Use the **absolute path** of the `tandem` executable in client configs if it is not on
the `PATH` the coding agent sees (`which tandem`, e.g. `/Users/you/tandem/.venv/bin/tandem`).

## 2. Tools the server exposes

| Tool | What it does |
| --- | --- |
| `do_task(instruction, wait_seconds=50)` | Starts a task and waits up to `wait_seconds` (max 600). Returns `{task_id, state, message, steps, elapsed_s, next}`; `state` is `done`, `failed`, `stopped`, `needs_input` or `running`. |
| `task_status(task_id, wait_seconds=0)` | State of a task; with `wait_seconds` it long-polls until the task finishes or pauses. |
| `steer(text)` | Adds an instruction to the running task, or answers a `needs_input` question. |
| `stop(task_id=None)` | Stops one task, or everything. |
| `observe()` | Read-only: the screen as compact accessibility text. |
| `screen`, `act`, `confirm`, `find`, `screenshot` | The tools that need no planner: see the first section. |

Only one task runs at a time; `do_task` refuses to start a second one while the first is
running or waiting for input.

**Tool-call timeouts.** `do_task` waits up to 50 s by default, which fits under Codex's
60 s default tool timeout. A task still running then comes back as `running` with its
`task_id`; poll with `task_status`. Raise the client timeout only if you pass a larger
`wait_seconds`.

## 3. Configuration (environment or config file)

Tandem reads environment variables, then `~/.config/tandem/config.toml`
(`$XDG_CONFIG_HOME/tandem/config.toml`, or the file named by `$TANDEM_CONFIG`).
Environment wins over the file; command-line flags win over both.

| config.toml key | Environment variable | Example |
| --- | --- | --- |
| `planner` | `TANDEM_PLANNER` | `anthropic:claude-sonnet-5-5` |
| `dexter_url` | `TANDEM_DEXTER_URL` | `ws://gpu-box:8765/ws` |
| `dexter_key` | `TANDEM_DEXTER_KEY` | the server's `DEXTER_SERVER_KEY` |
| `platform` | `TANDEM_PLATFORM` | `auto` (default), `macos`, `linux`, `fake` |
| `latency_log` | `TANDEM_LATENCY_LOG` | `~/tandem-latency.jsonl` |
| `confirm_mode` | `TANDEM_CONFIRM_MODE` | `approve` (default): risky actions wait for a yes; `pause`: they go ahead after 3 seconds unless stopped |

```toml
# ~/.config/tandem/config.toml
planner = "anthropic:claude-sonnet-5-5"
dexter_url = "ws://127.0.0.1:8765/ws"
```

Planner API keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...) are read from the
environment. Coding agents usually start MCP servers with a reduced environment, so pass
the keys explicitly in the client config (the `env` entries below) or put everything
except secrets in `config.toml`.

## 4. GitHub Copilot CLI

Source: [GitHub docs, "Adding MCP servers for GitHub Copilot CLI"](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) (read 2026-12-15).

From a terminal:

```bash
copilot mcp add tandem --env ANTHROPIC_API_KEY=sk-... --timeout 660000 -- tandem mcp
# the docs list --env, --timeout MS, --tools; where options go relative to the name is our reading
```

Or inside Copilot CLI run `/mcp add`, pick server type **STDIO**, command `tandem mcp`,
add the environment variables as JSON, keep Tools as `*`, and save with Ctrl+S.

Or edit `~/.copilot/mcp-config.json`:

```json
{
  "mcpServers": {
    "tandem": {
      "type": "local",
      "command": "tandem",
      "args": ["mcp"],
      "env": { "ANTHROPIC_API_KEY": "sk-..." },
      "tools": ["*"]
    }
  }
}
```

Not verified: the docs show `"type": "local"` in the JSON while the `/mcp add` form calls
the option STDIO, and they document a timeout only as `copilot mcp add --timeout MS`; we
do not know the JSON key for it. `copilot mcp list` / `copilot mcp get tandem` show what
was saved. Not tested with a real Copilot CLI.

## 5. Claude Code

Source: [Claude Code docs, "Connect Claude Code to tools via MCP"](https://code.claude.com/docs/en/mcp) (read 2026-12-15).

```bash
claude mcp add tandem --scope user \
  -e TANDEM_PLANNER=anthropic:claude-sonnet-5-5 -e ANTHROPIC_API_KEY=sk-... \
  -- /Users/you/tandem/.venv/bin/tandem mcp
# the name comes first, as in `claude mcp add --help`; `--` ends Claude Code's options.
# --scope user: every project; leave it out for this folder only; --scope project writes .mcp.json
claude mcp get tandem      # shows what was saved
```

Then open Claude Code (`claude`), run `/mcp` to see `tandem` connected, and ask it something like
"use tandem to open Notes and write hello". The first call builds the agent; macOS asks for
Accessibility and Screen Recording for your terminal app (step 1), so allow those and restart it.
Checked on 2026-12-16 with Claude Code's own `claude mcp add` (it saved the command, arguments and
both variables as above); a full session driving the desktop was not run.

Project-scoped `.mcp.json` (checked in, shared with the team; keep keys out of it):

```json
{
  "mcpServers": {
    "tandem": {
      "command": "tandem",
      "args": ["mcp"],
      "env": { "ANTHROPIC_API_KEY": "${ANTHROPIC_API_KEY}" }
    }
  }
}
```

Timeouts: `MCP_TIMEOUT` (server start-up, ms) and `MCP_TOOL_TIMEOUT` (tool calls, ms);
per the docs the tool-call limit is very long when unset, so the default `wait_seconds`
works.

### With a Claude subscription

Use the first section of this page: Claude Code on your plan is the brain and Tandem needs no key.
Tandem.app itself can't sign in with your Claude account: Anthropic doesn't allow other apps to
offer Claude.ai login ([Claude Code legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)).

- **Claude Code itself** runs on your subscription, and so does every step it plans with `act`.
- **Tandem's `do_task`** plans with its own model, so it needs a planner of its own:
  `TANDEM_PLANNER` with an Anthropic API key (as in the command above), an OpenRouter key
  (`TANDEM_PLANNER=openrouter:anthropic/claude-sonnet-5.5` with `OPENROUTER_API_KEY`), or a local
  model (`TANDEM_PLANNER=ollama:<model>`, slow and weaker). Without one, `tandem mcp` still starts
  and `do_task` says so.
- **The app's "Continue with ChatGPT"** doesn't carry over: its sign-in stays inside Tandem.app.

## 6. Codex

Source: [Codex docs, "Model Context Protocol"](https://developers.openai.com/codex/mcp) (read 2026-12-15).

```bash
codex mcp add tandem --env ANTHROPIC_API_KEY=sk-... -- tandem mcp
```

Then raise the tool timeout in `~/.codex/config.toml` (Codex defaults to 60 s, shorter
than `do_task`'s default wait):

```toml
[mcp_servers.tandem]
command = "tandem"
args = ["mcp"]
startup_timeout_sec = 20
tool_timeout_sec = 120

[mcp_servers.tandem.env]
ANTHROPIC_API_KEY = "sk-..."
```

Not tested with a real Codex session.

## 7. HTTP instead of stdio

`tandem mcp --http 8765` serves streamable HTTP at `http://127.0.0.1:8765/mcp` (bound to
localhost; there is no authentication, so do not expose it on a network). Point a client
that supports HTTP MCP servers at that URL, e.g.
`claude mcp add --transport http tandem http://127.0.0.1:8765/mcp`.

## 8. Troubleshooting

* **Tools fail with "missing permission"**: the agent is built on the first tool call;
  the error names the permission. On macOS grant Accessibility and Screen Recording to
  the process that launches `tandem mcp` (usually your terminal app), then restart it.
* **"the Tandem orchestrator ... is not available"**: the install is incomplete;
  reinstall the package.
* **Server starts but the client shows no tools**: something printed to stdout. `tandem
  mcp` logs only to stderr; check wrappers or shell profile scripts.
* **Dexter errors**: `tandem doctor` connects to `TANDEM_DEXTER_URL` and prints the
  model and control rate, or the reason it failed (busy with another client, wrong key,
  unreachable).
