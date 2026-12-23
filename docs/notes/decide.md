# Decide workstream notes (OS-09, OS-10, OS-11, OS-12, OS-14)

Owner folders: `tezdive/decide/` (with `planners/`), `tests/decide/`. No changes to `tezdive/core/`.

## Files

| File | What |
| --- | --- |
| `tezdive/decide/planners/openai_compat.py` | `OpenAICompatiblePlanner`: streaming chat completions for OpenAI, OpenRouter, Gemini (OpenAI-compatible endpoint), Ollama, vLLM, LM Studio. Images go as `data:` URLs. Strips `<think>…</think>` that local reasoning models stream inline. |
| `tezdive/decide/planners/anthropic_api.py` | `AnthropicPlanner`: `messages.stream`, base64 image blocks, `cache_control: ephemeral` on the system prompt **and** on the newest user message (the cached prefix grows each turn; 2 of the 4 allowed breakpoints). |
| `tezdive/decide/planners/fake.py` | `FakePlanner`: scripted responses, chunking, per-chunk delays `(ms, text)`, callable scripts, one-shot errors; records each call's timing and whether it was cancelled. |
| `tezdive/decide/planners/factory.py` | `make_planner("provider:model")`, `parse_planner_spec()`. |
| `tezdive/decide/prompt.py` | System prompt, tree/diff rendering with a token budget, `ScreenshotPolicy`, `build_turn_text`. |
| `tezdive/decide/router.py` | `RuleRouter` (implements `IntentRouter`). |
| `tezdive/decide/settle.py` | `Settler` (poll until stable; replaceable in Stage 2) and `NoSettler`. |
| `tezdive/decide/runner.py` | `TaskRunner`: streaming runner, stop, steering, user takeover. |

## Design

**Streaming.** In each turn a producer task reads `planner.stream()`, feeds `LineAssembler` and
queues every complete line. A consumer parses and runs each line while the planner keeps writing.
The test `test_first_action_runs_before_planner_finishes` asserts that the first click starts more
than 100 ms before the planner's stream ends.

**Per line:** clean the line → `parse_line` → stale check → pointer → safety → `perform` → settle.
- Lenient cleaning for weaker models: code fences, `- ` / `1. ` bullets and backticks are removed,
  and `//` comments are skipped. Anything else that fails to parse is reported back as
  `PARSE ERROR: <line> -> <why>` in the next turn, and the stream continues.
- **Stale-action drop:** a line whose `#eN` (target or drag destination) is missing from the
  newest settled tree is not run. The stream is cancelled and the planner re-plans from the diff.
- **Failure, BLOCKED or user-declined CONFIRM:** the rest of the stream is cancelled and the
  planner re-plans with the result. The spec says "skip + tell planner"; I chose to also cancel
  the stream, because the planner's later lines usually depend on the step that did not run
  (Question 2 below).
- **Described targets** (`click "the blue Save button"`): capture a frame (or reuse the last one
  if the screen is unchanged) → `pointer.locate` → convert to screen points → `element_at`.
  The action is refused if the point lands on a disabled element. Safety judges both the
  described action and the element actually hit, and the stricter verdict wins.
- **Meta verbs:** `say` publishes `ActionStarted`/`ActionFinished` with `kind=SAY` (no new event
  type). `wait` sleeps for at most `wait_cap_ms` (5 s) and then re-reads the tree. `ask` ends the
  task with `needs_input`; `done` ends it with `done`.
- **Settle, no fixed sleeps:** after each action, `Settler` polls `read_tree` until two reads in a
  row match, or until 1500 ms pass. A tree that still matches the pre-action tree only counts as
  settled after `min_wait_unchanged_ms` (150 ms), because apps often react a frame or two late.
  Set `use_frames=True` to also require `capture_frame() is None`.

**Observation.** On the first turn the planner gets the full tree. After that it gets a diff
against **what the planner last saw**, not the last read. The runner falls back to the full tree
when the app or window changes, when the diff touches more than 60 % of the tree, or after
history trimming. The settled tree is reused if it is less than 300 ms old. Snapshots are
`freeze()`-copied, because a backend may mutate its elements in place, as `FakePlatform` does.

**Rendering.** Each element is one line: `#e12 button "Save" [440,40 80x30] value="…" focused disabled`.
Lines are indented one space per parent level (capped at 8). Names are clipped to 80 characters
and values to 60. Under the token budget (chars/4 estimate; tree 3000, diff 1500) the
lowest-scoring lines are dropped first, and reading order is kept. Scoring favours, in order:
focused elements, interactive roles, the window, containers, text, named elements, values.
Disabled, off-screen and zero-size elements score lower.

**Screenshots** go only (a) when the tree has fewer than 6 meaningful elements (canvas apps),
(b) when the planner writes `// screenshot` (a protocol comment, so no grammar change), or (c)
right after a failure. Only the newest message keeps its image.

**System prompt** (~820 tokens): lists every verb with an example (a test checks that every
example parses), the target forms, key names, the rules and
`Platform: <platform.name>. Shortcuts use cmd|ctrl (…)`. That last line is per the lead's note:
`cmd` on macOS, `ctrl` everywhere else, the same mapping the router uses.

**History:** keeps the running conversation. When there are more than `max_history_turns` (12)
user turns, the oldest pair is dropped, and the next turn restates the task and sends a full tree.

**Stop / steer / takeover (OS-14).**
- `await stop()` cancels the producer, which closes the HTTP stream, and the main task, including
  a pending `safety.confirm`. It returns once the task has ended. `request_stop()` is the sync form.
- `await steer(text)`: stop phrases ("stop", "cancel", "never mind", …) do the same as `stop()`.
  Any other text is queued, and the consumer is woken. After the current action finishes, the
  stream is cancelled and a new turn starts with `User (new instruction, takes priority): <text>`.
- `UserInterrupted(kind="mouse"|"key")` on the bus ends the task with state `stopped` and message
  `user took over`. `kind="voice"` is ignored, because speech reaches the runner as `steer(text)`.
  `StopRequested` stops the task. Events stamped before the run started are ignored.
- `run(text, id, resume=True)` continues the same conversation with `text` as the user's reply,
  so an answer to `ask`, or a resume after a takeover, keeps its context.

**Router fast path.** `TaskRunner(router=RuleRouter(...))` runs the routed actions through the
same safety, settle and latency path with no model call. If a routed action fails, the planner
takes over with the failure as feedback.

**Latency spans** (ids `a1`, `a2`, …):
- `observation`: the turn's first read.
- `transport`: request sent to first chunk (TTFT, which includes prefill; the API cannot split
  network time from prefill).
- `inference`: first chunk to the action's line being complete. For later lines it is the time the
  runner actually waited for the line, which is 0 if the line was already buffered.
- `dispatch`: stale check, pointer and safety, not counting the human confirm wait.
- `app_response`: `perform`.
- `feedback`: settle.

Marks: `router` and `pointer_locate`. `runner.timings` keeps the same numbers per action.

## Router (OS-09)

Rules cover:
- scroll `up|down|left|right` with an optional amount (`n`, `by n`, `n times`, number words,
  "a lot" = 10, "a bit" = 1), `scroll to the top/bottom`, `page up/down`
- `go back/forward`
- `open|launch|switch to|bring up <app>` and `open|go to <url>`
- `type <text>`
- `press|hit <combo>` in natural words, with "twice" or "n times"
- bare combos: `command shift t`, `cmd+s`, `escape`
- click / double-click / right-click / check `<name>`, when exactly one enabled non-window
  element matches exactly, or as a unique prefix of 3+ characters; a trailing role word ("the
  Share button") narrows the match
- `select all`, `copy`, `cut`, `paste`, `undo`, `redo`, `save`, `new tab`, `close tab`,
  `reopen closed tab`, `new window`, `reload`, `zoom in/out`, `find`

Compounds joined by "then" route only if every part routes, and the compound form is tried first
("type hello then press enter" becomes 2 actions, "type now and then" becomes 1).

Being conservative is deliberate. These go to the planner:
- composing ("type a reply to John…")
- typing into a target ("type x into the search box")
- non-app objects ("switch to dark mode", "open the file …")
- `go to <non-url>`
- ambiguous or disabled click targets

`known_apps=` makes open/switch strict.

## Plugging in a model

```bash
export TEZDIVE_PLANNER="anthropic:<model>"     # ANTHROPIC_API_KEY
export TEZDIVE_PLANNER="openai:<model>"        # OPENAI_API_KEY (OPENAI_BASE_URL honoured)
export TEZDIVE_PLANNER="gemini:<model>"        # GEMINI_API_KEY or GOOGLE_API_KEY
export TEZDIVE_PLANNER="openrouter:<org/model>"  # OPENROUTER_API_KEY
export TEZDIVE_PLANNER="ollama:qwen3:8b"       # OLLAMA_HOST overrides localhost:11434
export TEZDIVE_PLANNER="vllm:<model>"          # VLLM_BASE_URL, VLLM_API_KEY optional
export TEZDIVE_PLANNER="lmstudio:<model>"      # LMSTUDIO_BASE_URL
export TEZDIVE_PLANNER="compat:<model>" TEZDIVE_PLANNER_BASE_URL=http://host:port/v1
```

In code: `make_planner(spec, extra={"reasoning_effort": "minimal"})`. Any extra kwargs go to the
adapter (`temperature`, `extra` merged into each request, `strip_think`, `timeout_s`).
OpenAI uses `max_completion_tokens`; the other providers use `max_tokens`. A missing key raises
`PlannerConfigError` and names the env var. No default model ids are hard-coded.

`warm()` builds the client and sends one cheap `GET /models` (Anthropic: `limit=1`), so the
pooled connection's DNS, TCP and TLS setup is done before the first real turn. Errors are
ignored. It does not warm the prompt cache; the first real turn writes it.

A new adapter only needs `stream(messages, max_tokens) -> AsyncIterator[str]`, and it must
close the HTTP stream when the generator is cancelled or closed.

## Measured overheads (Linux sandbox, fake platform)

| What | Result |
| --- | --- |
| Router, 8 utterances × 50 runs, 400-element tree | p50 **0.024 ms**, p99 **0.21 ms**, max 0.36 ms (budget: 5 ms) |
| `render_snapshot`, 400 elements | 1.2 ms. 5.2k tokens are trimmed to the 3k budget. |
| Diff + render, 400 elements | 0.23 ms |
| `freeze`, 400 elements | 0.5 ms |
| Runner overhead per action (parse, events, ids, spans), `NoSettler` | **0.04 ms** |
| Default `Settler` on an action that changes nothing | ~160 ms (the 150 ms `min_wait_unchanged_ms` guard) |
| Streaming test: first click vs planner end | the click starts more than 100 ms before the stream ends (by construction) |

These measurements do not include real AX reads (OS-04) or network. Real per-read cost on macOS
will dominate the settle loop. Measure it with OS-03.

## Tests

`python -m pytest -q tests/decide` gives **225 passed in ~1.4 s**: router 142, planners 32,
runner 32, prompt 13, settle 6. The suite was run 5 times with no flakes, and
`ruff check tezdive/decide tests/decide` is clean. Tests use `FakePlatform` and `FakePlanner`
plus fake safety, pointer and latency (`tests/decide/decide_fakes.py`), with no network or keys.
The OpenAI and Anthropic adapters are tested against fake SDK clients: payload shape, streaming,
closing on cancel, warm-up. **Not tested here:** real API calls (no keys or network in the
sandbox). The SDK call shapes were checked against the installed `openai 3.69.1` and
`anthropic 2.21.0` signatures only.

## Integration notes for `tezdive/agent.py` (not my file)

1. `agent.py` runs its own router path, which skips settle, latency spans and the
   "fall back to the planner on failure" behaviour. Passing `router=` to `TaskRunner` gives all
   three.
2. `agent.py` builds a new `TaskRunner` per task, and `steer()` with no running task starts a
   **new** task. The answer to an `ask` (`needs_input`) therefore loses the conversation. Keep
   one runner and call `run(answer, id, resume=True)` instead.
3. `stop()`/`steer()` are `async`, which matches `agent.py`'s `await runner.steer/stop`.

## Requests to other workstreams (recorded here, since I may not edit `docs/REQUESTS.md`)

- **Pointer (OS-13):** I assume `PointerResult.point` is in **frame pixels**, and multiply it by
  `Frame.scale` to get screen points. Please confirm, or return screen points and say so in the
  interface docstring.
- **Metrics (OS-03):** rarely, one (action, layer) gets two spans (a turn with no runnable line
  carries its transport/inference over to the next action). Please sum them rather than
  overwrite.
- **Core:** `EventBus` has no `unsubscribe()`. The runner removes its queue from `bus._subs`
  defensively, and uses `bus.unsubscribe(q)` if one is added.

## Questions for owner (defaults chosen meanwhile)

1. **User takeover:** the task ends `stopped` / "user took over", and `run(..., resume=True)`
   can continue it. Do you want an automatic resume after N seconds of human idle? (Default: no.)
2. **BLOCKED / declined / failed / stale:** should the rest of the planner's batch be cancelled
   and re-planned (current behaviour), or only that line skipped?
3. **Declined confirmation:** currently the planner is told "do not retry; ask or finish" and
   the task continues. Should a decline end the task instead?
4. **SAY:** published as `ActionStarted`/`ActionFinished` with `kind=SAY`. Do you want a
   dedicated `AgentSaid` event in `core/events.py`?
5. **Defaults to tune with real data:**
   - settle: 1500 ms timeout, 40 ms poll, 150 ms no-change guard
   - screenshot when fewer than 6 meaningful elements
   - tree / diff budgets: 3000 / 1500 tokens
   - planner `max_tokens`: 800
   - history: 12 turns
   - one silent planner retry if the stream fails before its first chunk
6. **Router `click <name>` by unique prefix** ("click delete" → "Delete note"): keep it, or
   require exact names? Safety still assesses every routed action.

## Decisions (lead, 2026-12-15)

- The orchestrator now passes `router=` into `TaskRunner`, so routed commands get settle-waiting and latency spans. The orchestrator's own router path is used only when no planner is configured.
- An answer to the agent's `ask` resumes the same runner with `run(..., resume=True)`, so context is kept.
- Pointer coordinates: frame pixels × `Frame.scale` = screen points (as assumed). With a pointer model configured, frames are captured at full screen width in points.
- A declined confirmation does not end the task: the batch is dropped and the planner is told the user declined, so it can choose another route or `ask`.
- `AgentSaid` event added to core and published for `say`/`ask`.

## Provider plugins (2026-12-16)

`tezdive/decide/planners/plugins.py`: a folder with `provider.json` (and optionally `planner.py`)
in `~/Library/Application Support/TezDive/providers/<id>/` adds a provider; spec
`plugin:<id>[:<model>]`; credential from `TEZDIVE_PROVIDER_TOKEN_<ID>` or the manifest's
`auth.key_env`. Formats reuse the Anthropic and OpenAI chat adapters (new `headers=` option, a
None value drops a header the SDK would add) plus a new streaming Responses API adapter
(`openai_responses.py`). `tezdive providers [--json]` lists them; `tezdive check-key plugin:<id>`
and `tezdive doctor` understand them. Format for plugin authors: docs/providers/README.md.
Tested only with in-memory HTTP transports and made-up tokens; never run against a real provider.
The Mac app still has to list plugins, run OAuth (PKCE, localhost callback) and keep tokens in
the Keychain.
