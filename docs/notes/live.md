# Live mode: design, measurements, decisions

The plan below was approved by the owner on 2026-12-15. Measurements and the decisions they
led to are added at the end as each phase finishes.


## Context

TezDive today is a "doer": you type a task, it reads the app's accessibility text, a model plans,
and it clicks and types. It works on the Mac (18/18 on the 9-task suite, about 7 s per task), but
it is not live: no voice, no continuous view of the screen, nothing on screen showing what it is
doing, and you can't talk to it while it works.

The goal is the Skydive / Clicky experience on ordinary models: you turn TezDive on with a hotkey,
talk to it, and it acts while it keeps listening and watching. You can interrupt, change the task
or ask a question mid-task. A buddy cursor flies to what it is about to click and a caption shows
what it heard and what it is doing.

Decisions already made by the owner:
- Live streaming for **both** voice and screen, combined with accessibility data.
- Live model: **MiniCPM-o 4.5** running locally (llama.cpp-omni engine). The "brain" that plans
  stays **any model** (Claude, OpenAI, OpenRouter, local).
- Listening: **one hotkey turns live mode on and off**. Off = no mic, no capture.
- Replies: spoken in **MiniCPM-o's own voice** (plus the caption).
- Overlay: **buddy cursor + caption bubble**, like Clicky.
- If MiniCPM-o is too slow on this Mac (M5 Pro, 24 GB): **stop, show numbers, decide together**.

## Shape of the system

```
 hotkey ─► LIVE SESSION (on/off)
 mic 1 s chunks ─┐
                 ├─► MiniCPM-o (llama-omni-server, local) ─► heard "…"   (your words)
 screen frames ──┘                                         see "…"     (popup, page loaded, video…)
                                                              │
 task state + accessibility summary ─► CONDUCTOR (rules, then a fast model)
                                         start / change / stop / queue / answer / continue
                                                              │
 accessibility text + live notes ─► DOER (existing runner, any model) ─► clicks, keys
                                                              │
 OVERLAY (buddy cursor, caption, state) ◄── events ──┴──► VOICE (MiniCPM-o speech)
```

Why MiniCPM-o outputs text lines and does not talk freely: in its two-way mode everything it
writes is spoken, so it cannot both speak and emit hidden signals, and it does not know what the
doer is doing. So it runs as the ears and eyes (text out), the conductor decides every reply, and
the reply is spoken through MiniCPM-o's speech parts. One coherent voice, no contradictions.

## Facts the plan rests on (from the engine's docs; to be confirmed in Phase 0)

- `llama-omni-server` is an HTTP server: `/v1/stream/omni_init`, `/prefill` (paths of a 16 kHz
  WAV chunk and a PNG frame), `/decode` (SSE text with `is_listen`), `/break`.
- It works in 1-second steps: one audio chunk and at most one frame per step. "Live" therefore
  means about one decision per second, not smooth video.
- Full model set is about 8.3 GB on disk, about 8.5 GB of memory at Q4_K_M. Speech output is
  optional (`use_tts`).
- Reported on an M4 Max: first audio under 650 ms, about 12 ms per token. The docs conflict on
  whether an M-Pro with 24 GB can run two-way mode in real time.
- Not documented, must be tested: injecting text into a running session, and speaking a given
  sentence on demand.
- Needs `cmake` (not installed), and the server may only exist on the `feat/web-demo` branch.

## Phase 0 — Measure before building (spike)

Nothing in the product depends on guesses after this phase.

1. Setup (each needs the owner's OK at the time): `brew install cmake`; clone
   `tc-mb/llama.cpp-omni` to `~/Projects/third_party/llama.cpp-omni` and build it; download the
   MiniCPM-o 4.5 GGUF set (about 8.3 GB, exact file list shown first) to `~/models/`; install the
   `hear` extra (for the mic); grant Terminal Manager microphone access.
2. Write `tezdive/live/bench.py` (kept in the repo, run as `tezdive live-bench`). It drives the
   server with recorded speech (made with the Mac's `say` command, so runs are repeatable) and
   real screen frames, and measures:
   - **U1 Real time:** does each 1 s step finish in under 1 s, text-only and with speech, with
     and without a frame per step? Memory used.
   - **U2 Ears:** with our system prompt, does it output `heard "<words>"` for 20 spoken commands
     and stay silent otherwise? Word accuracy, and delay from end of speech to the line.
   - **U3 Voice:** can it speak a sentence we give it, and how long until sound starts?
   - **U4 Context:** can text (task state, accessibility summary) be injected mid-session?
   - **U5 Eyes:** for 6 scripted screen events (popup, page load, video playing, dialog, app
     switch, error banner), does it emit a correct `see` line, full screen vs cropped to the
     focused window, and how late?
3. Write results to `docs/notes/live.md` and stop for a decision:

| Result | Then |
| --- | --- |
| U1 fails (not real time) | Owner chooses: Gemini Live backend, or lighter local setup |
| U2 fails (words unreliable) | Words come from the existing Whisper stream (`tezdive/hear/`); MiniCPM-o keeps eyes and voice |
| U3 fails (can't speak given text) | Replies use the macOS system voice until a way is found |
| U4 fails | Conductor keeps all task state itself (already the default design) |
| U5 weak | Live notes limited to what it gets right; accessibility diffs cover the rest |

## Phase 1 — Overlay (buddy cursor + caption)

Independent of Phase 0's outcome, so it is built right after the spike is running.

- **Helper process** `tezdive/overlay/mac_app.py` (PyObjC, same toolchain as the Mac backend):
  transparent, click-through, always-on-top, non-activating full-screen window; Core Animation
  layers for the buddy (eased flight to a point, idle bob), a caption bubble that follows it, and
  a state colour (off, listening, hearing, thinking, acting, speaking, paused, needs OK).
- **Bridge** `tezdive/overlay/bridge.py` (pure Python, unit-tested with a fake sink): subscribes
  to the existing `EventBus` (`SpeechPartial/Final`, `ActionStarted/Finished`, `AgentSaid`,
  `TaskStatus`, `NeedsConfirmation`) and sends JSON lines to the helper: `state`, `heard`,
  `point {x,y,label}`, `caption`, `confirm`, `hide`. The helper sends back `hotkey`.
- **Exact pointing from accessibility:** add `point: Point | None = None` to `ActionStarted`
  (`tezdive/core/events.py`, additive). The runner fills it from the element's bounds centre
  (`tezdive/decide/runner.py::_execute`). The click is not delayed by default
  (`TEZDIVE_OVERLAY_LEAD_MS=0`; a small lead can be set for demos).
- **Hotkey** in the helper: double-tap Right Option by default (`TEZDIVE_HOTKEY` to change).
  Modifier-only, so it types nothing and does not trigger "user took over".
- **Never seen by TezDive itself:** window `sharingType = none`, and
  `SCKGrabber.grab` (`tezdive/platforms/macos/capture.py`) excludes the helper's windows instead
  of the current empty list. The frontmost-app check already ignores non-normal window layers.
- `tezdive overlay --demo` plays a scripted sequence so the look can be checked without a model.

## Phase 2 — Live layer

New package `tezdive/live/`:

- `backend.py`: `LiveBackend` interface: `open(config)`, `step(audio_wav, frame_png | None)
  -> AsyncIterator[LiveText]`, `say(text) -> audio`, `interrupt()`, `close()`. A `FakeLiveBackend`
  for tests.
- `minicpm.py`: `MiniCpmOmniBackend`: starts or attaches to `llama-omni-server`, does
  `omni_init`, then one `prefill` + `decode` per second with a running counter; writes each
  chunk and frame to a private temp folder and deletes it after the step; `break` on interrupt.
- `session.py`: `LiveSession(SpeechSource)`: owns the loop. Reuses `MicSource`, `AudioFrame`,
  `write_wav` and `EnergyVad` from `tezdive/hear/` (the VAD gives the exact end-of-speech time,
  which the 1 s steps cannot). Parses the model's lines and publishes the **existing**
  `SpeechPartial` / `SpeechFinal` events for `heard`, so `Agent`'s Gate-1 timing
  (`speech_to_first_action`) works unchanged, plus new additive events `LiveNote(text, kind)` and
  `LiveState(state)`.
- **Frames:** new non-abstract `Platform.capture_for(consumer, max_width, min_change, region)`
  in `tezdive/core/platform.py` (default calls `capture_frame`). `MacPlatform` keeps one change
  gate per consumer, so the live feed and the runner's screenshots do not disturb each other, and
  crops to the focused window's bounds from the accessibility tree so text is larger for the
  model. A frame is sent only when it changed.
- **Echo:** while TezDive speaks, the mic chunk is replaced with silence (`TEZDIVE_ECHO=mute`,
  default) so it does not hear itself; `none` for headphones.

## Phase 3 — Conductor (talk while it works)

`tezdive/live/conductor.py` replaces the simple rule in `Agent._listen` (`tezdive/agent.py`:
running → steer, else start):

1. **Rules first, no model:** stop phrases (`is_stop_phrase` in `tezdive/decide/runner.py`),
   "continue", "yes/no" for a pending confirmation, and simple commands via the existing
   `RuleRouter` (`tezdive/decide/router.py`).
2. **Idle:** any other utterance starts a task immediately, with no extra model call.
3. **Task running:** a fast model (`TEZDIVE_TALKER`, default the planner; uses the existing
   `Planner` interface) gets the utterance, the task, the last steps and recent live notes, and
   writes one line: `change "…"`, `queue "…"`, `answer "…"`, `stop` or `ignore`. These map to the
   existing `Agent.steer`, a new small queue, `AgentSaid`, and `Agent.stop`.
4. **"User took over" becomes pause:** `Agent` keeps the stopped runner so "continue" calls
   `runner.run(..., resume=True)` (already supported by the runner).
5. **Live notes reach the doer:** `build_turn_text` (`tezdive/decide/prompt.py`) gets an optional
   `live_notes` list, shown as "Seen on screen since your last turn"; the runner drains
   `LiveNote`s each turn.

## Phase 4 — Voice out

`tezdive/live/voice.py`: speaks `AgentSaid` text and done summaries through the backend's `say`
(MiniCPM-o voice, or the Phase 0 fallback), plays the audio, sets `LiveState("speaking")`, and
cuts off when the user starts talking or presses the hotkey. Replies are kept to one short
sentence.

## Phase 5 — Entry point, measurements, records

- `tezdive live [--planner …] [--live minicpm|none] [--no-overlay] [--no-voice]` in
  `tezdive/interface/cli.py`; `build_agent(live=…)` in `tezdive/agent.py`; config keys in
  `tezdive/interface/config.py`; `live` extra in `pyproject.toml`.
- **Voice evals** in `tezdive/evals/`: `tezdive eval --voice` speaks each of the 9 instructions
  from a generated WAV (fed through `WavFileSource`, so no human is needed) and reports pass
  rate, seconds, end-of-speech → heard, and end-of-speech → first action. Three new live tasks:
  **stop** mid-task (stopped within a time limit), **change** mid-task ("actually type goodbye
  instead", check the document), **question** mid-task (answered while the task keeps running).
- Docs: `docs/notes/live.md` (design, numbers, decisions), README and `CLAUDE.md` status.
- Tickets sheet: re-scope OS-15/OS-16 to the overlay, add tickets for the spike, live layer,
  conductor, voice out and voice evals.

## What to expect (stated up front)

- Simple spoken commands ("scroll down", "open Slack") should act about 1 s after you stop
  talking. Planned tasks will take about 2.5–4.5 s to the first action, because the brain's own
  start-up time (1–3 s) is unchanged. Skydive's 1.31 s median is not reachable for planned tasks
  with this design.
- The live model sees the gist of the screen (popups, loading, video), not small text. Text and
  exact positions still come from accessibility.
- Live mode keeps a 9B model running: roughly 8.5 GB of memory and noticeable battery use while
  it is on.
- You cannot talk over TezDive while it is speaking unless you use headphones; you can always
  interrupt while it is acting, and the hotkey and double-Escape always stop it.

## Privacy and safety

- Live mode off: no mic, no capture, model idle. The overlay always shows when it is on.
- With MiniCPM-o everything stays on the Mac. Audio chunks and frames are temp files deleted
  after each step. A cloud live backend would only ever be opt-in.
- The safety gate is unchanged: send, delete, buy and password actions still pause; in live mode
  "yes" or "no" answers the prompt.

## Verification

- Each phase keeps `pytest -q` and `ruff check .` clean; new logic is tested with
  `FakeLiveBackend`, a fake overlay sink and `WavFileSource` (no Mac, mic or model needed).
- Phase 0: `tezdive live-bench` prints the U1–U5 table; results saved in `docs/notes/live.md`.
- Phase 1: `tezdive overlay --demo`; a live test captures the screen while the overlay shows a
  full-screen colour and asserts the colour is absent from the frame.
- Phases 2–4, on the Mac with hands off: `tezdive live`, then the scripted voice evals; the
  existing typed suite (`tezdive eval`) must still pass 18/18 so live mode costs no accuracy.
- Final demo, done by the owner by voice: "write a short poem in TextEdit" → interrupt with
  "make it about cricket" → ask "what app is open?" while it types → "stop".

## Order and checkpoints

Phase 0 → **decision with the owner** → Phase 1 → Phase 2 → Phase 3 → Phase 4 → Phase 5.
Commit and push after each phase. Downloads, the `cmake` install and the mic permission are each
confirmed with the owner when reached.

## Phase 0 results (2026-12-15, M5 Pro, 24 GB, MiniCPM-o 4.5 Q4_K_M, llama.cpp-omni 76819dd)

Setup that worked: `cmake -B build && cmake --build build --target llama-omni-server`, model set
in `~/models/MiniCPM-o-4_5-gguf` (8.87 GB, checksums verified), server bound to 127.0.0.1 (its
default is every interface). Measured with `tezdive live-bench` (speech from `say`, real screen
frames) and a WebSocket probe of the server's `/backend` protocol.

| Question | Result |
| --- | --- |
| U1 real time | **Yes.** Two-way mode: 0.2 s per 1 s step with silence, 0.3-0.4 s with a frame. Memory 7.9 GB text-only, 9.7 GB with speech. Server start 11 s cold, session start 3-5 s. |
| U2 ears, two-way mode | **No.** With the engine's own prompt it restated 3 of 6 commands (paraphrased, within 1 s of the end of speech) and stayed silent on the rest; with our instructions it stayed silent on 15 of 16. |
| U2 ears, turn-based mode | It understood 8 of 8 commands (first text after 0.5 s) but answers them as a chatbot. Exact words come out only with a second question ("quote what I said"): correct on 4 of 4, about 1.0 s per utterance, no partial text while speaking. |
| U3 voice | **Works, slower than real time.** It speaks a given sentence word for word. First sound after 0.9-1.5 s; 3.4-4.6 s to produce 2.2 s of audio. |
| U4 text into a session | Two-way mode: no (the engine ignores text there). Turn-based mode: yes (text, image and audio parts in one message). |
| U5 eyes, two-way mode | On the engine's bundled recording it comments live as the video changes (0.4 s per step). It does not follow our "write see lines" instructions. |
| U5 eyes, turn-based mode | A 1280 px screenshot plus a question: first text after 0.6-0.75 s, app identified correctly, but it ignored the format asked for (answered in Chinese, long). |

Findings that change the design:

- The two-way mode is real time on this Mac but behaves as the chat persona it was trained as;
  it cannot be turned into a silent observer that writes structured lines by prompt alone.
- The turn-based mode over WebSocket (`session.init` / `input.append`, base64 float32 audio,
  JPEG frames, in-band audio out) is fast and takes text, so it can describe a frame, quote
  speech and speak a sentence on request. The live loop (microphone, voice activity, changed
  frames) then has to be ours, calling the model per event.
- The legacy HTTP endpoints need an explicit step 0 (system turn) after `omni_init`, contrary to
  the engine's README; without it the second step hangs.
- The window's own "hide from capture" flag does not hide the overlay from ScreenCaptureKit on
  macOS 27; excluding the helper app in the capture filter does.

## What was built and decided after Phase 0 (2026-12-15)

Owner's decisions, in order: Whisper for the words; then, after hearing the first full run,
**no voice, no captions and no screen watcher by default: just do what is said, fast.** Those
three are opt-in (`--voice minicpm|system`, `--captions`, `--eyes`).

`tezdive live` as it runs by default:

    hotkey (double-tap Right Option, from the overlay helper) -> listening on / off
    microphone -> Whisper base.en, streaming -> words 0.3 s after you stop
    words -> conductor: start / stop / continue / yes / no by rule; while a task runs a fast
             model picks change / queue / answer / stop / ignore
    task -> the existing runner (router first, then the planner)
    overlay: pointer and state only; confirmations, questions and failures are always written

Measured on the Mac with synthesised speech through `tezdive/live/scripted.py` (the rest of the
pipeline is the real one), time from the end of speech to the first action:

| Command | First action after |
| --- | --- |
| One-step, handled by the router (scroll, select all, press keys, type X, open an app, make it bold, new document, close this window) | 0.31-0.46 s |
| Needs the planner (Sonnet 5.5 or Haiku 5.5) | 0.9-2.6 s, of which the model's time to first token is 0.8-1.3 s |
| "stop" while a task runs | about 0.5 s (acts on the first partial hearing) |
| A question asked mid-task | answered 1.0 s after it ends, task keeps running |

Median over the 8-command set: 0.56 s (Gate 1 asks for under 1.31 s over 20 real spoken
commands; not yet run with a real voice).

Not yet done or verified:

- **A real microphone and a real voice.** Everything above used synthesised speech. Whisper
  base.en got 7 of 8 test phrases exactly; it wrote "sea" as "C" once.
- Voice evals as a `tezdive eval --voice` command (the scripted microphone exists; the eval
  wrapper does not).
- Voice out is buffered, not streamed: a sentence starts about as many seconds late as it is
  long. Generation is close to real time, so streaming playback should bring that near 1.5 s.
- Memory and speed with the opt-in parts: MiniCPM-o takes 7.9 GB (9.4 GB with speech), and with
  it busy the first action slowed from 1.7 s to about 3 s in one run.
- The speed lever that is left for planned commands is the planner's time to first token.
  Ideas not built: replaying a remembered plan for a request heard before, starting the request
  as soon as a pause begins, and putting the screen before the task so the prompt cache is warm
  while the user is still speaking.

## First real-voice runs through TezDive.app (2026-12-15) and what they changed

- **Microphone blocked in the terminal.** A terminal signed with the hardened runtime and no
  audio-input entitlement gets pure silence, with no prompt. Hence TezDive.app (`app/macos`), and
  live mode now refuses to "listen" to digital silence.
- **Whisper base.en misheard the owner badly**; the owner chose Soniox streaming
  (`tezdive/hear/soniox.py`, about $0.12 per hour, audio leaves the Mac while listening is on).
- **Pointer drift cancelled every task** ("user took over"). A bare mouse move now needs 140 pt
  of travel within 0.7 s; clicks, scrolls and keys still pause at once.
- **Chrome pages were invisible** (85 elements, no web area). See macos.md.
- **A 3 s safety pause was too weak for sends**: a misheard recipient could slip through. Live mode
  now runs the safety gate in `approve` mode: a spoken yes is required. Do not relax this.
- **Nothing happened until the sentence ended**: Soniox finalises words a second or more late.
  Words unchanged for 450 ms now count as settled (`Utterance.stable`), and the clause cutter
  dispatches each step when the next begins. With real Soniox and synthesised speech: first of
  five steps 2.5 s into a 6.4 s sentence, all done 2.8 s after it.
- **It obeyed a song.** With music playing on YouTube, Soniox transcribed the lyrics and
  TezDive ran them as commands. Two defences: the microphone now comes from `tezdive-mic`
  (AVAudioEngine with voice processing), and Soniox utterances whose words are mostly in a
  language outside `TEZDIVE_LANGUAGES` (default `en`) are dropped. Measured at full speaker
  volume, level at the microphone during playback: 3,294 raw, 26 with voice processing (room
  noise alone: 41 to 99).
- Still open: the recogniser mishears uncommon personal names; adding them as hint words sends them
  to Soniox, so that is the user's choice.

## Long real-voice session (2026-12-15, evening): what it showed

- Two steps arriving in the same instant crashed the second ("TaskRunner already has a running
  task"): `Agent.steer` now waits for the first task's runner.
- Remarks ("looks good", "yeah, interesting") and one-word fragments were run as tasks. The
  conductor ignores them unless the agent is waiting for an answer.
- The conversation got slower as it grew (requests 2-5 s): every old screen listing was still in
  the prompt. `TaskRunner._compact_history` drops them at each new request. Measured after, on
  an eight-request browsing conversation: median first response 1.2 s and median completion
  2.4 s with Sonnet 5.5, prompt size steady at 8-9k tokens. Haiku 5.5 was not faster (1.7 s).
- Well-known sites ("open YouTube", "go on YouTube homepage") are routed without a model call.
- Not resolved: in Photo Booth the agent reported clicking "take photo" and no photo was taken.
- The log (`~/Library/Logs/TezDive/tezdive.log`) records what the agent says, which can include
  private content it was asked to read. It is local only, and is overwritten at each start.

## Overlay and teaching (2026-12-15, evening)

What Skydive's overlay does, from press coverage of the launch: it draws on top of the app (text,
simple drawings, a circle around the control to click next) so people can be shown how to do
something themselves; asked "can you do it for me?" it acts with its own cursor instead; it has
three speeds (Deliberate, Balanced, Fast); the user's own input always takes priority. Clicky is
the same idea as a "teacher" that sits by the cursor and points at things.

TezDive's version:

- **Teaching.** "Show me how…", "teach me…", "how do I…": the planner writes
  `show <target> "<what to do>"` instead of acting. The overlay outlines that control (held,
  pulsing) with the caption; the runner waits for the user's own click or key press, or a change
  on screen, then the planner shows the next step. The user's input does not pause a teaching
  task. Verified with a simulated user: bold via the toolbar (2 steps), convert to plain text via
  Format ▸ Make Plain Text ▸ OK (3 steps), each next step about 1.5 s after the click.
- **Acting.** The pointer flies to the target and the element is outlined briefly.
- **Menu bar.** Its titles are in the snapshot; a menu's items appear while it is open. Needed
  for teaching, and it gives the planner another way to do things.
- **Speeds.** `TEZDIVE_SPEED=deliberate` (or the app's Speed menu) holds the pointer on a target
  for 0.45 s before acting; balanced and fast do not wait.
- The overlay hides from screen recordings by default (`screencapture` honours the window's
  sharing type; ScreenCaptureKit does not, hence the capture filter). Set
  `TEZDIVE_OVERLAY_CAPTURABLE=1` to record demos.
- Not built: changing overlay colours by request, free-form drawings, a walkthrough that
  explains without waiting ("tour this app").

## Free drawing and name tags on people (2026-12-15, night)

Asked for by the owner: draw anywhere on request, and on a camera view tag people by name.

- **`draw` line** (`tezdive/core/protocol.py`): `draw circle|box|arrow|underline|label <target>
  "text" [colour]`, `draw arrow <target> to <target>`, `draw line @x,y @x,y ...` (freehand),
  `draw clear`. Targets are `#e12` (a control), `@x,y` (a point), or `#face1` (below). Several
  drawings stay up at once until cleared, or until live mode is switched off. Nine colours.
- **`faces` line**: finds the faces on screen with Apple's Vision framework, on this Mac
  (`tezdive/platforms/macos/vision.py`, about 70 ms a look) and gives them to the planner as
  `#face1`, `#face2` ... from left to right. The Vision framework is loaded by path (no new
  package), and a Python dict for its options is rejected: pass an NSDictionary.
- **This is detection, not recognition.** TezDive can find where faces are; it cannot tell who
  anyone is and stores nothing about them. Names come from the user ("tag me as Sam and the
  other person as Ana"). The planner is told to ask which face is which when that is unclear;
  on a page whose caption named the two people the other way round, it stopped and asked.
- **Following** (`tezdive/decide/follow.py`): a drawing on a face follows it. Ten times a second
  the faces are found again and matched to the tracked ones by nearest position. Two people who
  swap places quickly can swap tags. The follower belongs to the agent (runners come and go) and
  stops when live mode is switched off, since off means nothing is captured.
- While a task draws or looks for faces, the user's own mouse and keyboard do not pause it
  (same as teaching): nothing is being clicked, and people move while on camera.
- Verified: every shape drawn and photographed; two portraits on a web page tagged by voice-style
  request in 5.4 s (two model calls), and the tags followed when the page was scrolled. Not yet
  tried on a live camera (left for the owner: it shows their face).
- Not built: drawings attached to a control do not follow it when the window scrolls or moves;
  freehand lines need coordinates from a screenshot, so they are rough.

## The canvas: anything the planner can write (2026-12-15, late)

Two real sessions by the owner showed the limit of fixed shapes. Asked to start a timer and play
rock paper scissors, the planner answered "I can't run a timer on screen". A special timer shape
was started and dropped: the owner asked why it needs something custom for each thing, and they
were right. The general answer is the **canvas**:

    canvas timer
    <div id="t" style="...">10</div>
    <script>let n = 10; setInterval(() => { ... }, 1000)</script>
    end canvas

- The planner writes HTML, CSS and JavaScript as a block (no escaping; `CanvasBlocks` in
  `tezdive/core/protocol.py` folds it into one command). It runs in a transparent page over the
  whole screen, in screen points, by itself: the model is too slow (1-3 s a call) to tick a clock.
- `canvas update` ... `end canvas` runs JavaScript in the page (a new score is one short line).
  Widgets are named; the same name replaces; `canvas <name> at #face1` follows a face.
- If a script fails, the error goes back to the planner, which fixes it on its next turn.
- **It can only draw.** The page is `about:blank` in a WKWebView with a content security policy
  and a content rule list that refuse every network load, including navigation (checked: fetch,
  images and `location.href` all blocked), has no file access and receives no clicks. If the
  network block cannot be installed, the canvas does not start.
- WebKit, like Vision, is loaded by path: no new package.
- Measured live with Sonnet 5.5: "start a 10 second timer" on screen 2.3 s after the request,
  a scoreboard in 3 s, "give me one point" in about 1 s.
- The simple shapes and face tags stay: they are one short line and instant.

**"You can close it" took 20 seconds and three tries.** During a teaching step the runner waited
up to 25 s for the user's click, and anything said meanwhile waited behind it. Now speaking ends
the wait at once, and phrases that mean "take that off the screen" (`is_dismissal` in
`tezdive/live/conductor.py`: remove it, you can close it, clear the timer, got it...) clear the
overlay immediately without a model, but only while something of TezDive's is on it. "Close this
window" is not one of them.

**A five second stall** opening Photo Booth: the model repeated an empty `<invoke name="open">`
about forty times. Empty calls are now dropped, and after three the answer is cut off and the
planner asked again.

Not yet tried: a full rock paper scissors round on camera. The planner is told to fix its own
move first and then read the hand from a screenshot, which adds one to three seconds a round.

## The big session of 2026-12-15 (70 planner calls): why it was slow, what went missing

**Speed.** 180 of 237 s was waiting for the planner's first word (median 2.2 s). Three causes:

1. Hidden thinking. Sonnet 5.5 thinks silently at effort "high" unless told otherwise, and TezDive
   never said. One click cost 258 tokens. Now off (`speed_settings` in
   `tezdive/decide/planners/anthropic_api.py`; `TEZDIVE_EFFORT` overrides the effort).
2. The prompt cache was never read after turn 24. Past the history limit one old pair was dropped
   every turn, which changed the start of the prompt each time and resent the whole screen. Half
   the history now goes at once.
3. The cache mark sat on the screenshot, which is removed on the next turn. It is now before it.

Replay of 32 recorded turns with whole history (no screen involved):

| Setting | First word, median | p90 | 32 answers |
| --- | --- | --- | --- |
| Sonnet 5.5 as it was | 1.95 s | 4.35 s | 80 s |
| Sonnet 5.5, thinking off, effort low | 0.68 s | 0.84 s | 32 s |
| **Sonnet 5.5, thinking off, effort high (now the default)** | 0.66 s | 0.80 s | 30 s |
| Opus 5.5 fast mode, low (`anthropic:claude-opus-5-5@fast`) | 1.00 s | 1.29 s | 36 s |
| Opus 5.5, low | 1.58 s | 2.74 s | 63 s |

Effort low called a task done early once where high went on. 13 turns were compared by eye only;
the evals on the Mac have **not** been run again since this change.

**Things that stayed on the overlay.** The game board was never removed. Now: what one request
drew comes down when a later request works in an app, or 60 s after the last task, unless written
as `canvas <name> keep`; name tags go about 2.5 s after the last face does; the planner is told
what is on its overlay each turn. A caption also stayed for good if its 6 s ran out while a new
request was being worked on.

**Missing steps.** Pixabay and Notes were never opened and a channel was forgotten. Words said
while the planner was writing a question were thrown away; they now continue the task. A long
spoken request arrives in pieces over many turns, so every turn now carries the list of all that
was said in this task. Steps queued behind a question wait instead of being dropped.

**Windows.** Four windows were arranged by dragging title bars, a turn per try. `window top-left`
(halves, quarters, full, center, minimize, optionally an app) sets the frame directly in about
5 ms and can be written for all four in one answer.

**Rock paper scissors.** The hand was down before the screenshot was asked for. With a camera app
in front, the first turn of a request now has a screenshot already.

Still open: TezDive acts on everything it hears, so talk meant for other people becomes part of
the task.


## The assistant's own mind, the card, windows by id (2026-12-16)

**A 47-call session** showed three faults. (1) "Left", "Right", "Down" while playing 2048 were
all dropped as one-word noise. Directions now press the arrow keys at once by rule (`moves_in`
in the router, `is_move` in the conductor), also in the middle of speech; "right" alone counts
only while something is being steered, since people also say it to agree; the planner stops
playing by itself when the user gives a move. (2) The planner saw only the front window, so a
page for Maps was opened in another window, and Pixabay could not be found to close. Every turn
now lists all windows on screen with an id, and `window front|close|<place> #w3` goes straight
there (titles of chat apps are left out). (3) Every page in a new window had an empty tab beside
it. `window top-left "https://..."` opens a window for that page and types the address: one tab,
0.15-0.35 s (Chrome's --new-window took 4.3 s). Windows are matched by window-server number
(`_AXUIElementGetWindow`), and placed with AXEnhancedUserInterface off for a moment, because
with it on Chrome glides for half a second and the next step saw it half way.

**Brain** (`tezdive/brain/`, `_CONVERSATION_RULE` in the runner), modelled on an earlier assistant design:

| Earlier design | Here |
| --- | --- |
| Quick model writes the first spoken line | The planner itself decides what each thing heard is: `ignore` (not for me), an answer, work, or one question. One call, so no added wait (0.6-1.0 s) |
| Memory: facts, usuals, skills, tips | The same, in `~/Library/Application Support/TezDive/memory.json` (0600, editable; menu: What TezDive Remembers) |
| Matching by words, no model call | The same; shown once per request when it is news |
| Reflection after a task | The same, in the background, for tasks of 5+ actions. It may save only skills, usuals and tips |
| Never stores secrets | The same filter. Facts come only from the user's own words (`remember`), never from a screen |
| Waits when words stop mid-sentence | `looks_unfinished`: "what about the" waits 2.5 s for the rest |

Not brought over: proactive offers from the calendar, the recovery ladder, verification of
orders and sends.

**Card** (`Card` in `tezdive/overlay/mac_app.py`): a pill at the top centre with a turning orb. The
words appear as they are spoken (the newest three lines), then the step under way, then the
answer; then it shrinks to the orb. On in live mode (`TEZDIVE_CARD=0` turns it off); the bubble
beside the pointer is now only used for teaching.

Tested: 1,046 automated tests; the card photographed in each state; windows opened, moved and
closed for real; the brain on 17 sentences without a screen. Not yet a spoken session.

## Acting while the user is still speaking (2026-12-16)

**Why it waited.** Commas never ended a step and "Okay, in second..." is not a request word, so a
33 s request was one step; Soniox writes words about 1.2 s after they are said; and "open 4 tabs"
needs the planner anyway. Also found on the way: a command done at a pause ran again at the end
("Close the tab." closed two), "type hello" typed at the first pause, and the runner's copy of the
screen dropped the list of windows, so the planner had never been given a window id.

**How it works now.**

1. Opening an app or site known to exist is cut out of unsettled words at a comma, a full stop or the
   next command word (`ClauseCutter.open_clause`). Typing, closing and Enter wait for the end.
2. Other words go to the planner as they come (`Conductor.unfinished` -> `Agent.draft` ->
   `TaskRunner.draft`), one call at a time, marked STILL SPEAKING, and only when there is something in
   them that could be done early.
3. Code, not the prompt, decides what may run (`TaskRunner._may_run_early`): opening apps and web pages,
   placing windows, scroll, find. The rest is held. If the step ends with the words the planner saw, the
   held lines run, unless another window has come to the front; if more was said, they are dropped and it is asked again. A step closed by "and then"
   has full rights, as before. Writing the last open again is skipped; going
   back to an earlier page is not.
4. done and ask do not end a task while the user speaks. A correction stops the work under way at once.

**Measured** with `python -m tezdive.live.timeline --soniox` (speech from `say` into a file, sent to
Soniox and never played; real planner, Sonnet 5.5; a pretend desktop, so real windows add their own
time). One run each, chrome-youtube four. Word times are estimated from the length of the file.

| Said | Speech ends | Before: what ran, when | Now |
| --- | --- | --- | --- |
| Open Chrome, start YouTube | 2.0 s | Chrome 1.3, YouTube 3.1 | Chrome 1.3, YouTube 2.4 |
| open Chrome and then Gmail | 1.7 s | Chrome 2.1, Gmail 2.8 | Chrome 2.0, Gmail 2.1 |
| Open 4 tabs of Chrome, one in left... (40 words) | 14.7 s | Chrome 3.4, then nothing until 18.4 | Chrome 3.6, windows 9.2-9.6, map 11.1, Pixabay 13.8, trains 16.3, weather 17.6 |
| So let's do one thing, open my notes, um, and make a new one | 4.7 s | typed "My Notes" into a search field; Notes 8.5 | Notes 4.1, new note 6.1 |
| Put Wikipedia on the left, and YouTube on the right, and then search... | 5.9 s | 6.5, 6.6 | 4.0, 5.7 |
| Open Safari, no, the other one, Chrome, and search for flights to Goa | 5.4 s | Safari 1.4, Chrome 6.0 | Safari 1.4, Chrome 5.2, search 8.5 |

"Open Chrome" is late in the second row because Soniox had not written it yet; only a faster
recogniser can change that. A stream that opened less than two seconds ago answers about a second later.

Endpoint level 3 with a 700 ms limit was tried and not kept: ends came 0.2-1.4 s sooner, but "Goa" was
heard as "go" in 4 of 4 runs (0 of 4 as it is).

Costs: the four-tabs wording takes 11 planner calls instead of 5.

Not tested: a spoken session on the real Mac, real windows, background talk over a long time, and
Whisper, whose partials have no settled part.

## Apple's recogniser (2026-12-16)

`tezdive-ear` (app/macos/Speech/main.swift) runs Apple's DictationTranscriber from macOS 26: PCM in, JSON
lines out, no microphone of its own. `tezdive/hear/apple.py` turns that into the same events as Soniox and
replaces a helper that dies without losing the words so far. `--stt auto` is Soniox with a key, else Apple
when the language model is on this Mac, else Whisper. Nothing is downloaded unless
`tezdive-ear --install --locale en-IN` is run. Language: TEZDIVE_APPLE_LOCALE, else the first of
TEZDIVE_LANGUAGES with this Mac's country.

The newer SpeechTranscriber wrote words in bursts about a second apart, so it is not used.

Measured with `python -m tezdive.live.timeline --apple` / `--soniox`: default `say` voice, sound files never
played, pretend desktop, one run each.

| Said | | Apple | Soniox |
| --- | --- | --- | --- |
| Open Chrome, start YouTube (ends 2.0 s) | Chrome / YouTube | 1.6 / 2.7 s | 1.3 / 2.5 s |
| | wrong words | 0 of 4 | 0 of 4 |
| Four tabs (ends 14.7 s) | first action / map / Pixabay | 3.6 / 11.8 / 13.7 s | 3.6 / 11.7 / 16.3 s |
| | trains / weather | 17.0 / 17.1 s | 16.5 / 17.7 s |
| | wrong words | 4 of 40 ("first tab" as "first time") | 0 of 40 |

With an Indian English voice (Aman), Apple heard "So let's do one thing" as "the second the kitchen the one
thing"; the rest of that sentence was right. Soniox was not tried on that file.

Not tested: a real microphone, the recogniser started from the installed app, the model download, whether hint
words help. Speech recognition permission was "not determined" and the helper worked from a terminal without
asking. A second ear (Apple beside Soniox, to open things sooner) was not built.

## A countdown instead of "wait for a yes" (2026-12-16)

The owner's decision: in live mode a send, delete or payment now happens by itself after a 10 s
count on the overlay (`Countdown` event: what it will do in full, the button's frame). "Send now",
"go", "yes", "haan bhejo", "do it" or the ring's go button act at once; any refusal (answer.py's
English and Hindi list) or the cancel button stops it. Any other speech, a mouse move of 6 points,
a click or a key pauses it (`heard` = the words); a paused count never acts by itself: only a go
word or "resume" continues it, and after 300 s it gives up with nothing done. "Okay" is not a go
word (it is said to everybody). Before acting the screen is read again as after a yes; if the
window, field, recipient or amount changed, nothing is done and it asks again.

The explicit yes stays: with VoiceOver on (NSWorkspace.isVoiceOverEnabled, or the
`voiceOverOnOffKey` preference), without the overlay, in `tezdive run` and MCP (nobody sees a ring),
for BLOCKED actions, and when the recipient on the card was not named by the user (a guess), or the
recipient or amount cannot be read. `TEZDIVE_CONFIRM_MODE=approve` brings the old rule back.

Tested: tests/safety/test_countdown.py (a table of 40 utterances said during a count, hands, the
ring's buttons, the screen read again) and QA's safe.py scenario script, 50 of 50 as expected.
Not tested: VoiceOver actually on (it speaks), the real overlay drawing the ring (team/overlay3),
a real microphone.

## Mac dictation first, and a shorter pause (2026-12-16)

`--stt auto` is now Apple's recogniser when this Mac has it (like Mac dictation), else Soniox with
a key, else Whisper. The app's Settings and setup show "On this Mac" unless Soniox was chosen.
An utterance now ends after 0.5 s without new words (was 0.8 s); `looks_unfinished` still holds a
half sentence. Found while measuring: Apple sometimes marks the last words final by itself, and then
the helper never says "end", so "Open Chrome, start YouTube" waited for the 2 s fallback. apple.py
now ends the utterance 0.25 s after the pause when every word is final.

Measured silently (speech written by `say -o`, streamed to tezdive-ear, never played), 4 sentences,
default voice and Aman (en-IN), two runs each (seconds; "final" = after the speech ended):

| | first word | final, median (range) | wrong words |
| --- | --- | --- | --- |
| before (0.8 s) | 0.73-0.94 | 1.45 (1.21-1.64) | 12 of 96 |
| 0.5 s alone | 0.72-0.95 | 1.25 (0.90-2.14; Chrome 1.9-2.1) | 25 of 185 (same rate) |
| after (0.5 s + final words end it) | 0.72-0.94 | 1.09 (0.73-1.35) | 12 of 96 |

The wrong words are the same in all three ("Ana" as "a nurse"/"Anna", "Put" as "Would", "and" as
"on"/"hand"). No sentence was cut in two. Not tested: a real microphone, real pauses in speech
(synthesised speech has short ones), the app build itself (Swift type-checked and its logic check run).

## Small fixes from a session log (2026-12-16)

- "Take a screenshot" (router) or `screenshot ["path"]` (planner) saves the whole screen with
  `screencapture -x` to `~/Desktop/Screenshot <date> at <time>.png`; the planner is told the path
  and attaches it through the app's file dialog. Sending it is a send like any other: countdown.
- "Open my main profile", "open Chrome with the Work profile" (router) or `profile "<name>"`
  (planner) open Chrome with `--profile-directory`, the profile found by name in Chrome's Local
  State ("main", "my", "default" = the Default one; one clear match or none). When none fits,
  the planner is told the names there are.
- A short answer (up to 3 words) to TezDive's own question is taken as the choice it offered that
  it is clearly closest to ("Oscar" to "Oskar or Ana?" -> Oskar); not when two are as close.

Not tested for real: the screenshot on this Mac (it would photograph the owner's screen), reading
the real Local State (this session may not read Chrome's folder) and opening a profile.

## Canvas wake-ups and "until I stop" sessions (2026-12-16)

A real game of rock paper scissors failed: the planner drew a scoreboard and countdown and wrote `done`, and
nothing brought it back when the countdown ended; its own move was never stored, so it contradicted itself;
`draw clear` took the name tags; each score change sent the whole board again. 2048 on autoplay stopped at
60 actions after 14 s.

- **Wake-ups.** A canvas script calls `signal("what happened", data)` (or `TezDive.signal` in `canvas
  update` code). The helper relays it; `OverlayProcess` publishes `CanvasSignal`; the conductor passes it on
  (not when no canvas is up, not after `canvas clear`, a clear-all or a stop, at most one a second); the
  runner takes a screenshot at once and gives the planner a turn with the data, what the page stored
  (`TezDive.state`, data-* attributes of the widget) and who carries which name tag. What the user is saying
  goes first. Nothing here is about games: any canvas can wake TezDive (a timer, a quiz, a watcher).
- **Sessions.** A task whose canvas signals does not end at `done`: it says the answer, reports
  `TaskStatus("armed")`, and waits for a signal or words, until "stop", a dismissal, the canvas being
  cleared, or 10 quiet minutes (`TaskRunner.idle_s`; the canvas then comes down). While it waits, the
  conductor hands new words straight to it. In such a session, and when the user asked for open-ended work
  ("automatically", "until I say stop", "keep going"), the step limit counts per answer and the turn limit
  does not apply.
- **Name tags** stay through `draw clear` unless the user's latest words ask to clear; `draw clear all`
  takes them. Work in an app no longer removes a tag while its face is there.
- **History.** A canvas body is kept in the conversation as one record line (`// canvas score: 412 chars,
  kept; ids ...; signals ...; functions TezDive.start()`); a copied record is refused with a parse error.

- **Late script errors** (in a timer, after the 1.5 s report wait) wake the session like a signal, as
  SCRIPT ERROR: a dead countdown otherwise left it waiting, and the planner then claimed all rounds played.
  `canvas <name> update` is read as `canvas update`.

Silent runs with the real planner (Sonnet 5.5): a fake camera app whose screenshots are still pictures of
two emoji faces and hands, the real page script in node with a stub DOM as the overlay helper, the real
bridge, conductor and runner; "next round" said when nothing happened for 9 s. Three runs, fixes between:

| Run | Rounds signalled of 5 | Move judged = move stored | Hands read right | "Next round" without a countdown | Tokens out per round |
| --- | --- | --- | --- | --- | --- |
| 1 | 4 | 4 of 4 | 4 of 4 | 3 of 6 (it only said "three, two, one") | 270-530 (whole canvas again) |
| 2 | 1 (its timer script threw; nobody was told) | 1 of 1 | 1 of 1 | 0 | 56-61 (`canvas update`, `TezDive.start(n)`) |
| 3 | 5 | 5 of 5 | 5 of 5 | 0 | 51-146, one rewrite |

Who-beats-whom was still wrong in 2 sentences of 10 (run 1: "Maya scissors, I win" against paper; run 3:
"Maya scores" after saying she lost) and the final tally of run 3 was wrong: the model's arithmetic, not
the plumbing. The prompt now tells the planner to leave the rules and the score to the page's script
and only read the hands; not yet tried with the real planner.
Not tested: the page in WebKit itself (only in node), a real camera, a spoken session, 2048 for real, the
late-error wake-up with the real planner (no script failed in run 3).
