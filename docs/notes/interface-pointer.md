# Workstream notes: interface (OS-17) and pointer (OS-13)

Owner folders: `tezdive/interface/`, `tezdive/pointer/`, `tests/interface/`, `tests/pointer/`,
this file, `docs/mcp-setup.md`. No changes to `tezdive/core/` (nothing added to
`docs/CONTRACT_CHANGES.md`).

## Done

**Dexter-1 client (`tezdive/pointer/`)**
- `protocol.py`: `DexterProtocol`, the one class that knows the wire format (encode client
  messages, decode/validate server messages, parse `server_config`, turn action rows into a
  `PointerResult`). `CaptureRect`, `ServerConfig`.
- `_msgpack.py`: uses `msgpack` if installed, otherwise a small pure-Python codec (msgpack
  is not a TezDive dependency).
- `frames.py`: `PillowEncoder` turns a TezDive `Frame` (downscaled PNG) into the JPEG
  Dexter wants: resized to screen points using `Frame.scale`, cropped to the capture rect.
- `dexter.py`: `DexterPointer(PointerModel)`: persistent WebSocket, bearer key,
  reconnect with backoff, retry of a `locate` once when the connection drops (safe: no
  input was sent), per-step timeouts, `warm()` (optionally with a frame or `display_size`
  so the long first warm-up happens before the first task), `check()` (for `doctor`),
  `locate()` / `locate_step()` (one prediction, with server inference time and round
  trip), `stream()` and `locate_until(max_steps=...)` (closed loop in one session until a
  click-type gesture, the end of a drag, or done/impossible). `build_pointer_from_env()`.
- `static.py`: `StaticPointer` for tests.

**MCP server (`tezdive/interface/mcp_server.py`)**: `build_server(control)` with tools
`do_task`, `task_status` (with optional `wait_seconds` long-poll), `steer`, `stop`,
`observe`; server instructions and tool descriptions written for coding agents; errors
come back as MCP tool errors with readable text. Works with mcp SDK 2.x (`MCPServer`,
installed here: 2.3.0) and is written to work with 1.x (`FastMCP`) but 1.x is untested.
`serve()` runs stdio or streamable HTTP.

**CLI (`tezdive/interface/cli.py`)**: `run`, `mcp`, `observe`, `doctor`, `latency`.
`LazyControl` (`control.py`) builds the agent on the first MCP tool call so a missing
permission shows up as a tool error rather than a dead server. Config in `config.py`.

**Docs**: `docs/mcp-setup.md` (Copilot CLI, Claude Code, Codex, HTTP, troubleshooting).

Tests: `tests/pointer` 69, `tests/interface` 31 (100 total), ruff clean. Also smoke-tested
by hand with the lead's real `build_agent` on the fake platform: `tezdive doctor`,
`tezdive observe`, `tezdive run "open Slack"`, and `tezdive mcp` driven over real stdio by the
SDK's client (list tools, observe, do_task -> done).

## Dexter protocol: verified from source, not from a live server

`git clone --depth 1 https://github.com/Steelman-Labs/dexter` worked. I read (did not
run) `interfaces/src/vla_protocol/{messages,config}.py`, `server/src/dexter_server/
{server,session,config,runner}.py`, `interfaces/src/vla_client/{session,screen}.py` and
`server/src/dexter_model/{episode,policy}.py`. The message schema, the handshake, session
flow, close codes, auth header, capture sizes and timeouts in `protocol.py` come from that
code (protocol_version 106). The brief's description differs from the code in three ways:

1. Messages are **binary msgpack maps**, not JSON.
2. There is **no explicit gesture** on the wire. The server sends chunks of rows
   `[x, y, left, right, scroll]` (x, y normalised to the capture rect) and the gesture is
   encoded in the button/scroll columns. `DexterProtocol.interpret` decodes it by
   mirroring `decode_step_buttons` in `policy.py`.
3. The client sends **no zoomed crop**: it sends full capture frames plus the cursor
   state; the server builds the fovea crop itself. The "frame from ~200 ms earlier" is
   just an earlier `obs` in the same session.

Inferred, to verify against a real server:
- Scroll sign: positive = scroll up (from `SCROLL_UP_MODEL = +1` in policy.py; I did not
  trace the action un-normalisation end to end).
- Rows arrive already un-normalised to 0..1 / 0-1 buttons / +-1 scroll (the reference
  client thresholds them at 0.5, which only makes sense in that range).
- Pipelining `session_begin`, `instruction` and `obs` without waiting for
  `session_ready` relies on the server handling one connection's messages in order (it
  does in `session.py`'s `receive` loop).
- One prediction from a 1-2 frame session (no earlier history) is good enough. The
  reference client instead streams frames at `control_hz` for the whole action; for best
  accuracy use `locate_until` / `stream`, or pass `previous`.
- Gesture vocabulary: after a `hold`, the model's "up" plays as a release on the first
  row; we report it as `move` with `DexterStep.releases_hold = True` (end of drag).

## Untested

- No real Dexter-1 server (no GPU or network here): only the fake server in
  `tests/pointer/fake_dexter.py`, written from the server code.
- No real Copilot CLI, Claude Code or Codex session; their config formats come from their
  docs (links in `docs/mcp-setup.md`); open points are marked there.
- mcp SDK 1.x code path (only 2.3.0 is installed).
- `tezdive run --voice` (only the code path; no microphone here) and `doctor` on a real Mac.
- `--http` transport was not started in tests (needs uvicorn and a port; the code path is
  the SDK's).

## Notes for other workstreams (not edited by me)

- **lead / `tezdive/agent.py`**: `build_agent` creates `DexterPointer(url)` without the key;
  `build_pointer_from_env()` also reads `TEZDIVE_DEXTER_KEY`. It also lets
  `TEZDIVE_PLATFORM` override the `platform` argument; the CLI works around this by
  setting `TEZDIVE_PLATFORM` when `--platform` is given. `doctor` uses `agent._make_platform`
  (private); a public `build_platform(name)` would be cleaner.
- **lead**: `TaskOutcome.state` for a pending confirmation: I assume `needs_input` with the
  preview or question in `message`, answered by `steer(text)`. If confirmations are
  answered another way, the MCP tool descriptions and `tezdive run` need adjusting.
- **lead**: for Dexter to be useful the platform should capture at point resolution (a
  1280-wide frame of a 1512-pt screen is upscaled before it is sent). Calling
  `pointer.warm(frame)` at start-up avoids a slow first locate.
- **metrics**: `tezdive latency` calls `tezdive.metrics.report.main([path, *rest])`, which
  exists. `DexterStep.inference_ms` / `round_trip_ms` can feed the inference/transport
  layers.

## Questions for owner (defaults chosen meanwhile)

1. `do_task` refuses to start a task while another one started through the MCP server is
   running or waiting for input. Default: refuse, telling the agent to wait, steer or stop.
2. Default `wait_seconds` 120 is longer than Codex's default 60 s tool timeout. Default:
   keep 120 (as specified) and tell Codex users to set `tool_timeout_sec = 660`. Should
   the default be 50?
3. HTTP transport has no auth and binds to 127.0.0.1. OK for now?
4. `tezdive run` on a non-interactive terminal stops the task on `needs_input` (exit 3);
   interactive terminals prompt and pass the answer via `steer`. OK?
5. `DexterPointer` uses `proxy=None`: it never goes through an HTTP proxy from the
   environment. Default: direct connection (local or RunPod TCP port).
6. Dexter serves one client at a time; the Steelman Mac client/MCP plugin would make
   TezDive's connection fail as busy. We report `DexterBusy` with that reason.

## Decisions (lead, 2026-12-15)

1. `do_task` refuses a second task while one is running or waiting; the caller uses `steer` or `stop`. Kept.
2. `wait_seconds` default is **50 s** so one call fits under Codex's 60 s default tool timeout; longer tasks return `running` and are polled.
3. HTTP mode stays unauthenticated and bound to 127.0.0.1 for now; it must not be exposed beyond localhost. Token auth is a follow-up before any remote use.
4. Pending confirmations: handled in the orchestrator during integration (see tezdive/agent.py).
5. Dexter frames: when the pointer model is used, the runner captures at full point resolution (max_width = screen width in points), not 1280 px. Wired during integration.
6. `build_agent` now uses `build_pointer_from_env()` (reads TEZDIVE_DEXTER_KEY) and exposes a public `build_platform(name)`; an explicit `platform` argument beats `TEZDIVE_PLATFORM`.
