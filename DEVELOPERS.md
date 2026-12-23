# TezDive for developers

How TezDive is put together, how to build and test it, and where to read more. For what TezDive is and
how to install it, see the [README](README.md). Before changing code, read [AGENTS.md](AGENTS.md).

## Architecture

```
                         TezDive.app (Swift, menu bar)
        shortcut · permissions · keychain · setup window · microphone helper
                                     │ starts and talks to
                                     ▼
 ┌──────────────────────────── TezDive core (Python) ────────────────────────────┐
 │                                                                              │
 │  microphone ─► hearing ─► conductor ─► router ──(one-step command)──┐        │
 │  (tezdive-mic)  Apple /    what is a    no model                     │        │
 │                Soniox /   request, a        │ (needs planning)      ▼        │
 │                Whisper    stop, a yes       ▼                  safety ─► click
 │                                          planner (any AI) ─►   gate      or type
 │                                          one step per line     │          │  │
 │                                               ▲                 ▼          │  │
 │                                               │            overlay: pointer,│  │
 │                                               │            words, countdown │  │
 │                                               └── the screen, read again ◄──┘  │
 │                                                   as text (accessibility)      │
 └──────────────────────────────────────────────────────────────────────────────┘
                 ▲
                 │ MCP (stdio or HTTP): Claude Code, Copilot CLI, Codex drive the same hands
```

- **Reading the screen.** macOS lets assistive apps read the buttons, fields and text of other apps.
  TezDive turns the front window into a short text listing (`#e12 button 'Send'`) and sends that to the
  AI. A screenshot goes along only when the text is not enough.
- **One step per line.** The planner answers in a tiny line protocol (`open "Notes"`, `click #e12`,
  `type "hi" into #e3`, `done`). Each line runs the moment it is complete, so the first click can
  happen while the model is still writing.
- **Acting on unfinished speech.** The conductor cuts "open X" out of words that are still being
  spoken, and sends the rest to the planner marked as unfinished. Code, not the prompt, decides what
  may run early: opening apps and pages, placing windows, scrolling, finding. Everything else waits for
  the end of the sentence.
- **Safety gate.** Every line passes `tezdive/safety/` first. Risky actions (send, post, pay, delete)
  go through the countdown in live mode, or an explicit yes in `tezdive run`, MCP and with VoiceOver on.
- **Memory.** One conversation per session, with short notes kept between sessions that the user can
  read and delete.

More detail, with the decisions and measurements behind them: [docs/notes/live.md](docs/notes/live.md)
(live mode), [docs/notes/macos.md](docs/notes/macos.md) (accessibility on the Mac),
[docs/notes/overlay.md](docs/notes/overlay.md) and [docs/design/overlay-v3.md](docs/design/overlay-v3.md)
(what is drawn on screen).

## Repository layout

| Path | What |
| --- | --- |
| `app/macos/` | The menu-bar app and setup window in Swift, the microphone (`Mic/`) and speech (`Speech/`) helpers, and the [build and release notes](app/macos/README.md) |
| `tezdive/core/` | Contracts shared by everything: types, the platform interface, the line protocol, events. Additive changes only |
| `tezdive/live/`, `tezdive/hear/` | Listening, speech-to-text, and deciding when a step may start |
| `tezdive/decide/` | Prompt, router, runner, and the planner adapters (`planners/`: Anthropic, ChatGPT, OpenAI-compatible, Responses API, plugins) |
| `tezdive/brain/` | Memory and reflection between sessions |
| `tezdive/safety/` | What counts as risky, the countdown, what counts as a yes, the test guard |
| `tezdive/platforms/` | Reading and controlling macOS; a Linux X11 version used for tests; a fake platform |
| `tezdive/overlay/` | Everything drawn on the screen |
| `tezdive/interface/` | Command line, MCP server, key checks, config |
| `tezdive/evals/` | Task and session evals that check the real result |
| `tezdive/metrics/` | Timing log and reports |
| `tezdive/pointer/` | Optional pointing model client (not yet run for real) |
| `tests/` | Unit tests; they run without a Mac, microphone, GPU, keys or network |
| `docs/` | Notes per workstream, design, MCP setup, provider plugins |

## Run from source

Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```bash
uv venv --python 3.12 && . .venv/bin/activate
uv pip install -e ".[macos,live,llm,mcp,dev]"   # on Linux: ".[dev,linux,llm,mcp]"
tezdive doctor                                    # what is missing on this Mac
tezdive run "open TextEdit and type hello"        # one typed task; needs an AI key in the environment
tezdive live                                      # voice mode from the terminal
tezdive overlay --demo                            # the overlay alone
```

The host terminal needs Accessibility, Screen Recording and Input Monitoring (and the microphone for
`tezdive live`). The app is the easier way to get permissions right.

Other commands: `tezdive check-key <provider>` (does a key work), `tezdive providers` (list plugins),
`tezdive observe` (print what TezDive reads from the front window), `tezdive latency <log>` (timing report per layer),
`tezdive mcp` (the MCP server).

## Build the app

```bash
app/macos/build.sh               # builds, signs, installs /Applications/TezDive.app
app/macos/build.sh --no-install  # only builds app/macos/build/TezDive.app
```

A development build runs the core from this checkout's `.venv`, so Python changes need only "Restart
TezDive" from the menu. Release builds, signing and notarizing: [app/macos/README.md](app/macos/README.md).

## Test

```bash
ruff check . && pytest -q        # no microphone, Mac, GPU or key needed
```

Tests that need more are marked `macos`, `xvfb` or `network` and are skipped by default. Both commands
must be clean before a commit.

## MCP

`tezdive mcp` is an MCP server, so a coding agent can read the screen and act through TezDive's hands,
with the same safety gate. With Claude Code it can use your Claude plan and no TezDive key. Setup for
Claude Code, GitHub Copilot CLI and Codex: [docs/mcp-setup.md](docs/mcp-setup.md).

## AI providers and plugins

Built in (`--planner <provider>:<model>`, or `TEZDIVE_PLANNER`): `anthropic`, `chatgpt`, `openai`,
`openrouter`, `gemini`, and OpenAI-compatible servers (`ollama`, `vllm`, `lmstudio`, `compat` with
your own base URL). The list with keys and defaults is at the top of
`tezdive/decide/planners/factory.py`. Only Anthropic models have been measured. Anything
else is a provider plugin, a folder with one JSON file and optionally one Python file:
[docs/providers/README.md](docs/providers/README.md), with examples in
[docs/providers/examples](docs/providers/examples).

## Evals

`tezdive eval` runs everyday tasks on the real desktop and checks the real result (the accessibility
tree or the file system, never the agent's own "done"). It drives the real mouse and keyboard: keep
your hands off while it runs.

```bash
tezdive eval --list
tezdive eval --planner anthropic:claude-sonnet-5-5 --repeat 2 --out eval.jsonl --traces eval-traces
python -m tezdive.evals.sessions --suite complex|hard|apps [--voice] [--record DIR]
python -m tezdive.live.timeline --soniox      # what runs when, against a synthesised sentence
```

Unattended runs must wrap the platform in `GuardedPlatform` (`tezdive/safety/guard.py`): no mail, chat,
social or payment apps or pages. Results, method and failures: [docs/notes/evals.md](docs/notes/evals.md).

## Logs and private data

Traces (`TEZDIVE_TRACE=...`), eval output and the app's log can contain private text that TezDive read
from the screen. They are ignored by git; never commit them, and read them before pasting any part
into an issue.
