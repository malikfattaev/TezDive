# Workstream notes: hear (OS-08), safety (OS-07), metrics (OS-03)

Owner folders: `tezdive/hear/`, `tezdive/safety/`, `tezdive/metrics/`, `tests/{hear,safety,metrics}/`.
No changes to `tezdive/core/`. All three only need the base install; numpy and the speech
backends are imported lazily (a test runs the whole speech pipeline with `numpy` blocked).

Test status here: 338 tests (hear 71, safety 228, metrics 39); 1 skipped (real
whisper.cpp, needs `-m network` and `TEZDIVE_STT_WAV`). Repeated runs and a run with a CPU
hog alongside were all green. `ruff check` is clean.

---

## A. Latency log (OS-03), `tezdive/metrics/`

- `LatencyLog(sink=None, *, task_id="", strict=True, max_records=None)` implements
  `LatencyRecorder`.
  - `span(action_id, layer, **tags)`: a context manager. It records even if the block
    raises (tag `error=<ExcType>`). With `strict` on, it rejects layers that are not in
    `LAYERS`, so typos fail loudly.
  - `record(action_id, layer, ms)`: for timings measured elsewhere, e.g. `app_response`
    taken from event timestamps.
  - `mark(name, ms, **tags)`: free-form timings. `task_id=` and `action_id=` tags are
    lifted into the record.
  - `with log.task("t1"):` sets the task through a contextvar, so concurrent asyncio
    tasks keep their own task id.
  - `report()` returns p50/p95/n per layer or mark, plus mean/max/total. `report_by_task()`
    breaks it down per task.
- Percentiles use linear interpolation between closest ranks. This is NumPy's default
  and the same as Excel PERCENTILE.INC and R type 7. They are checked against hand-worked
  values and against `numpy.percentile`.
- JSONL record, one per span or mark, flushed on each write:
  `{"kind","task_id","action_id","layer","ms","timestamp"(epoch s),"t_ms"(monotonic),"tags"?}`.
  For marks, `layer` holds the mark name.
- Thread-safe: one lock covers the memory list and the sink. A test runs 8 threads ×
  500 records and checks that no lines are lost or interleaved.
- CLI: `python -m tezdive.metrics.report log.jsonl [--by task] [--json]`. It prints a table
  with layers first in pipeline order, then marks. Each layer gets a share of total layer
  time. The table names the slowest layer by p50 and lists layers with no data.
  Malformed lines are skipped and counted on stderr.
- `NullLatency`: a no-op recorder.

## B. Safety gate (OS-07), `tezdive/safety/`

### Classification (`RuleSafetyGate.assess`)
All keyword lists and patterns are in **one data table**, `rules.py` (`DEFAULT_TABLE`).
To extend it, use `dataclasses.replace(DEFAULT_TABLE, control_rules=... + (ControlRule(...),))`.
Matching is NFKC + casefold, with straight apostrophes. Scripts that use spaces match on
whole words; CJK matches as a substring. Keywords are listed in en, de, fr, es, pt, it,
nl, ru, ja, zh, ko and hi.

| Risk | When |
| --- | --- |
| SAFE | scroll, move, wait, say, ask, done |
| NORMAL | everything else |
| CONFIRM | click / double-click / pointer target whose **control label** matches send, submit, post/publish, delete/remove, trash (buttons/menu items only), erase/empty trash/format disk, discard/don't save, buy/pay/checkout/place order, transfer, confirm payment, approve/authorize/sign, uninstall, sign out of all; Enter/Space on such a focused control; Enter (or typed `\n`) in a message/reply/compose field or any field of a chat app (not search fields); cmd/ctrl+Enter, cmd+shift+D, empty-trash and log-out combos; Delete/Backspace/cmd+Backspace when focus is known and not editable text (Finder, Mail list); typing into secure/password/card fields (AX subrole, `extra["secure"]`, or field name/placeholder); opening System Settings, Keychain, Passwords, Terminal-like apps, Disk Utility, settings URLs; dragging onto Trash; generic high-entropy tokens; `rm file`, recursive chmod, killall in a terminal |
| BLOCKED | typing into a terminal (app name or a field named terminal/console/shell): `rm -r/-f`, sudo/su/doas, mkfs/fdisk/diskutil erase, `dd of=`, curl/wget piped into a shell, fork bomb, shutdown, `kill -9 -1`, force-push, `git reset --hard`, `git clean -f`, DROP TABLE, crontab -r, `find -delete`, keychain dumps, reading `~/.ssh/id_*`, Windows format/del /s/Remove-Item -Recurse/iex. Typing secrets anywhere: private key blocks, AWS/GitHub/GitLab/OpenAI-style/Anthropic/Stripe/Slack/Google/HF/npm tokens, JWTs, `password=…`-style assignments, URLs with embedded passwords |

False-positive guards:
- Only control labels count. Text fields, documents, static text, rows, windows and
  groups never match, so "Delete" in a word processor's body is NORMAL. A pressable
  `text`/`other` node counts as a control only if its label is 6 words or fewer.
- Whole-word matching keeps "Sent", "Sender", "Deleted Items", "PayPal" and "Posts" out.
- "Format" alone (the menu) is NORMAL. Only "format disk/drive/volume" counts.
- Neutral words ("Undo", "Restore", "Put back", …) suppress a match.
- Delete keys inside text fields are NORMAL. With unknown focus they are also NORMAL.

Each decision carries `reason` (category, label and matching keyword) and `preview`.
Secrets and password-field typing are masked in the preview (`Type •••••••• (7 chars) into 'Password' in Safari`).
`assess` measured ~0.04 ms per call on a 300-element snapshot here (the test bound is < 2 ms).

### Confirmation (`confirm`)
- It publishes `NeedsConfirmation(action, preview, deadline_ms)` and then waits.
- `mode="pause"` (default, Skydive-like): proceed after `pause_s` = **3.0 s** unless
  cancelled. `approve()` ends the window early.
- `mode="approve"`: proceed only on `approve()`. Give up (False) after
  `approve_timeout_s` = **60 s**.
- **BLOCKED always needs an explicit `approve()`, in either mode.**
- Cancel triggers: `StopRequested`; `UserInterrupted` (on by default; turn off with
  `cancel_on_interrupt=False`); `cancel()`. Events stamped before the pause started are
  ignored.
- `approve()` and `cancel()` are thread-safe and return False if nothing is pending.
  Pauses are serialized. `last_outcome` holds one of approved | timeout_proceed |
  timeout_denied | cancelled | stopped | interrupted.
- The bus has no unsubscribe, so the gate keeps one long-lived subscription and drains
  it at the start of each pause.

### Human override (`HumanOverride`)
- It consumes `platform.user_input()`.
- Any event publishes `UserInterrupted(kind)`, at most once per `debounce_ms` = 250 ms
  for each kind (leading edge).
- Escape twice within `double_escape_ms` = 1.0 s publishes `StopRequested("double_escape")`.
  A third press starts a new pair.
- It uses the events' own `at_ms` timestamps, so it is deterministic. It is tested with
  `FakePlatform.push_user_input`.

## C. Streaming speech-to-text (OS-08), `tezdive/hear/`

```
AudioSource ──frames(16 kHz mono int16, 30 ms)──▶ Vad ──▶ StreamingSpeech ──▶ Transcriber (1 at a time, worker thread)
 MicSource / ArraySource / WavFileSource      EnergyVad (default)      endpointing, partial        WhisperCpp (default) / FasterWhisper / Fake
                                              WebRtcVad / SileroVad    scheduling, windowing   ──▶ SpeechPartial / SpeechFinal on the EventBus
```

### Defaults (`SpeechConfig`)
| Setting | Default | Why |
| --- | --- | --- |
| frame | 30 ms | webrtcvad-compatible; fine resolution for endpointing |
| `endpoint_ms` | 500 | middle of the 400–600 ms range; measured from the **real** end of voice (VAD hangover excluded) |
| `partial_interval_ms` | 400 | ~2.5 partials/s; latest-wins (never queues a partial behind a running decode) |
| `min_speech_ms` | 150 | drops clicks/coughs |
| `preroll_ms` | 240 | keeps the first phoneme despite VAD onset smoothing |
| `tail_ms` | 150 | audio kept after speech end for the final decode (whisper hallucinates on long silence) |
| `speculative_final` / `speculative_after_ms` | on / 120 ms | final-quality decode starts after a 120 ms pause and is reused at the endpoint if no voice follows |
| `max_window_s` | 10 s | caps the audio per decode (see below) |
| `max_utterance_s` | 60 s | forced endpoint (stuck VAD guard) |
| EnergyVad | +12 dB start / +7 dB stay over adaptive floor, ≥ −55 dBFS, onset 2 frames, hangover 120 ms, 150 ms calibration | dependency-free; floor follows background down fast, up slowly (absorbs a +30 dB noise step in seconds) |

**Gate 1 timing.** `SpeechFinal.speech_end_ms` is the end of the VAD's last voiced frame
(frame-quantized, within 30 ms). It uses the same `now_ms()` clock as actions, so
"end of speech → first action" includes the endpoint wait honestly. Because of the
speculative decode, the final arrives at about `endpoint_ms` after speech end, as long as
one decode takes no more than about `endpoint_ms − speculative_after_ms` (~380 ms). The
real-time test measures 480–650 ms with a 40 ms fake decode. When `latency=` is given,
the streamer records the marks `stt_speech_end_to_final` and `stt_decode`.

**Long utterances (windowing).** A partial never decodes more than `max_window_s`.
Beyond that, the oldest part is cut at the quietest frame between 40% and 90% of the
uncommitted audio, decoded once at final quality and committed. Later decodes only
cover the audio after the cut, with the committed text as the prompt.
- Benefit: decode cost per partial is O(window), not O(utterance).
- Cost: a possible word error at the cut, and committed text is never re-corrected.
- Tests check that cuts land in pauses and that the committed chunks plus the tail cover
  the utterance with no gap or overlap.

**Ordering and concurrency.**
- Only one decode runs at a time. whisper contexts aren't re-entrant, and on 2–8 cores
  two concurrent decodes are each slower than one.
- Events of utterance N+1 never overtake N's `SpeechFinal`.
- `inline=True` runs decodes in the frame loop, which makes unit tests deterministic.

### What is NOT tested here (sandbox: Linux, 2 CPU cores, no mic, no models)
- **Real microphone.** `MicSource` is only exercised through a fake `sounddevice` module:
  framing, timestamps, overflow counting, drop-oldest and stream close are covered. Real
  PortAudio latency and macOS mic permission are not.
- **Real whisper.cpp / faster-whisper.** The wrappers are tested against fake modules
  (params, prompt, float32 conversion, cleanup). Model loading, accuracy and speed are
  untested. To run against a real clip: `pytest -m network` with
  `TEZDIVE_STT_WAV=clip.wav:expected words`.
- **webrtcvad / Silero.** Only the wrapper logic is tested (frame sizes, 512-sample
  buffering), with fake modules.
- **EnergyVad on real speech.** It is tested on synthetic tones, noise and noise steps.
  Real rooms (hum, keyboard clatter, music) will need tuning; Silero is the
  likely upgrade.

### Recommended model and latency trade-offs (open items to MEASURE on a Mac)
- **Default: whisper.cpp `base.en`, quantized (q5_1 or q8_0), Metal.** Partials and
  finals use the same model.
  - `small.en` (quantized) is the candidate if accuracy is short, finals only, as long as
    its decode fits in the ~380 ms speculative budget.
  - `tiny.en` for partials only, if `base.en` partials are too slow.
- **Whisper pads every input to a 30 s window.** Encoder cost is therefore nearly
  constant per call, whatever the clip length, which is why partials are latest-wins
  and windowed.
  - `WhisperCppTranscriber(audio_ctx_partials=True)` shrinks the encoder context for
    partials. That can be several times faster on short clips at some accuracy cost.
    It is off until measured.
- To measure on M1/M2/M3:
  - decode ms for 1, 3, 6 and 10 s clips (base.en vs small.en, q5_1 vs q8_0, with and
    without audio_ctx);
  - p50/p95 of `stt_speech_end_to_final`;
  - word error rate on ~50 recorded commands;
  - CPU while idle-listening (EnergyVad measured ~0.02 ms per 30 ms frame in pure Python here).
- Alternatives worth a benchmark:
  - Moonshine (variable-length encoder, made for short commands);
  - NVIDIA Parakeet (streaming);
  - Apple's on-device speech APIs on macOS.

## Requests to other workstreams (not filed in docs/REQUESTS.md: outside my folders)
1. **Platforms (macOS/Linux):** set `UIElement.focused`, and fill `extra["subrole"]`
   (e.g. `AXSecureTextField`) or `extra["secure"]=True`, `extra["placeholder"]`
   (AXPlaceholderValue) and `extra["description"]`. The gate uses all of these for the
   password-field and message-field rules.
2. **Platforms:** `user_input()` must exclude our own injected events, as the contract
   already says. Clicks on TezDive's own confirmation overlay will count as
   `UserInterrupted` and cancel the pause. Either the overlay calls `gate.approve()` /
   `gate.cancel()` and we use `cancel_on_interrupt=False`, or backends tag events on our
   own windows (would need a new optional field on `UserInputEvent`).
3. **Decide/runner:**
   - Call `assess()` on every action, and `confirm()` on CONFIRM/BLOCKED.
   - Publish `TaskStatus("waiting_confirmation")`.
   - Wrap layers in `latency.span(action_id, layer)`.
   - Mark `speech_to_first_action = first ActionStarted.at_ms − SpeechFinal.speech_end_ms`.
4. **Orchestrator:** run `HumanOverride.run()` and `StreamingSpeech.run()` as background
   tasks.
5. **pyproject owner:** consider extras `hear-webrtc = ["webrtcvad-wheels"]`,
   `hear-silero = ["silero-vad", "onnxruntime"]` and `hear-fw = ["faster-whisper"]`.

## Questions for owner (defaults chosen meanwhile)
1. **Endpoint 500 ms.** Is 400 ms (snappier, risks cutting off slow speakers) better?
   Should the intent router act early on a stable partial? *Default: 500.*
2. **Should any mouse or key input during a pause cancel it (Skydive-like), or only
   Escape / explicit cancel?** *Default: any input cancels.*
3. **BLOCKED:** is it confirmable with explicit approve (current behaviour), or refused
   outright? *Default: explicit approve only, 60 s timeout.*
4. **Barge-in:** should voice onset publish `UserInterrupted("voice")`? It would also
   cancel a pause when the user says "yes". *Default: off (`publish_voice_interrupt`).*
5. **Scope of CONFIRM:** plain "Sign out", "Archive", "Reply all", "Share" and toggles
   *inside* System Settings are NORMAL now. Only opening Settings confirms. Tighten?
6. **Generic high-entropy tokens:** CONFIRM (current) or BLOCKED? Specific secret
   formats are always BLOCKED.
7. **Model:** English-only `base.en`, or multilingual `base` / `small` from day one? This
   changes speed and accuracy.
8. **Mark names:** OK to use `stt_speech_end_to_final` / `stt_decode`, with Gate 1 as
   `speech_to_first_action`?

## Decisions (lead, 2026-12-15)

1. Endpoint stays **500 ms**; re-tune to 400 ms only if Gate 1 (OS-18) misses.
2. **Any** input during a confirmation pause cancels it. Cancelling a risky action is the safe failure.
3. BLOCKED actions run **only with an explicit approve()**; never on a timeout.
4. Starting to speak does **not** count as an interruption (speech steers instead).
5. Plain sign-out and archive stay NORMAL (reversible). Toggles inside System Settings: follow-up, once the macOS tree is verified on a Mac.
6. Random-looking tokens stay **CONFIRM**, not BLOCKED (fewer false blocks on order or tracking numbers).
7. Default model **whisper.cpp base.en** (fastest for English). Set `TEZDIVE_WHISPER_MODEL=base` or `small` for multilingual or Hinglish; `TEZDIVE_LANGUAGE` sets the language (default auto).
8. Clicks on TezDive's own overlay must not count as human input: handled when the overlay exists (OS-16).
9. Platform requests (focused flag, secure subrole, placeholder, description) passed on: macOS fills focused and secure; the rest are follow-ups.
