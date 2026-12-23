# Evals: success rate and time, together

`tezdive eval` runs everyday tasks on the real desktop and checks the real result (the
accessibility tree or the file system, never the agent's own "done"). Code: `tezdive/evals/`.

```bash
tezdive eval --list
tezdive eval --planner anthropic:claude-sonnet-5-5 --repeat 2 --out eval.jsonl --traces eval-traces
```

It drives the real mouse and keyboard, so keep your hands off while it runs; a run you interrupt
is reported as "interrupted" and not counted. Side effects: files only in `~/tezdive-eval`,
TextEdit documents are closed without saving, Calculator and System Settings are quit, Safari
gets a new tab.

## Results on macOS (2026-12-15, M5 Pro, 2 runs per task)

| Planner | Passed | Median s per task | Median planner turns |
| --- | --- | --- | --- |
| anthropic:claude-sonnet-5-5 | 18/18 | 7.0 | 2 |
| anthropic:claude-haiku-5-5 | 18/18 | 8.4 | 3 |

Nine tasks: TextEdit (type, edit a word, three-line list), Finder (new folder, rename), Safari
(open a URL, find a Wikipedia article), Calculator (multiply, new numbers each run), System
Settings (open Displays). These are short tasks: 18 runs per model is a smoke test, not a
benchmark. OSWorld-Verified (OS-23) is still the real comparison.

## What the first runs found (all fixed)

- **Stale frontmost app.** The tree kept naming the app that was in front when TezDive started.
  Fixing it took the TextEdit task from 41.5 s and 10 turns to under 10 s.
- **Prose and tool tags.** Models sometimes write a sentence, or wrap a command in
  `<invoke>...</invoke>`. These were fed back as parse errors and derailed the turn; they are
  now ignored and kept out of the history.
- **Screenshot loops.** After finishing, a model could keep asking for screenshots. A
  screenshot-only turn now gets a nudge to finish, and the prompt says to write `done` as soon
  as the screen text shows the task is complete.
- **Screenshot scale.** Screenshots were 1280 px wide on a 1512 pt screen, so points read off
  them missed. They are now one pixel per point (up to 1568 px).
- **False pass.** Calculator restores its last display, so a fixed sum passed on a stale
  result. The task now uses new numbers each run.

## Known gaps

- Text typed into TextEdit gets auto-capitalised; models sometimes spend turns undoing it.
- Menus opened from the menu bar are not in the tree (see macos.md, risk 15).
- No task yet uses drag, right-click, scrolling or an Electron app.
- Token counts are recorded per run; cost in money is not computed.

## Complex sessions (2026-12-15)

`python -m tezdive.evals.sessions --planner anthropic:claude-sonnet-5-5` runs six multi-app
sessions, twelve requests in all, each session one conversation with follow-ups ("which is
biggest?", "actually make it 20 percent", "why did you use Calculator?"). Requests enter through
the live-mode conductor as text; checks read the real result.

| | First run | After fixes |
| --- | --- | --- |
| Requests passed | 7 of 10 run (two sessions cut short) | 11 of 12 |
| Median seconds per request | 11.4 | 6.9 |
| Median time to first action | 1.8 s | 1.5 s |
| Model calls | 66 | 40 |
| Tokens in / out | 2,080,371 / 11,149 | 469,737 / 5,740 |

Per request, second run (Sonnet 5.5): research three populations on Wikipedia into a TextEdit
list 33.7 s; Calculator result into a document 17.4 s; nested folders in Finder 18.9 s, rename
14.2 s; open an article and report a fact 4.7 s; two windows side by side 9.2 s; a Numbers
table with a SUM 27.4 s (checked by screenshot: Numbers draws its cells itself, so they are not
in the accessibility tree); follow-up questions and corrections 1.2 to 2.2 s.

What the first run found:

- **Reading from long pages.** The research task failed after 25 model calls (120 s): the
  figures were not in the capped screen list, so the planner scrolled and took screenshots.
  Fixed with `find "<text>"`, a deep search of all the text in the window: 10 calls, 33.7 s.
- **Web pages opened in the default browser**, not the one asked for. They now open in the
  browser that is in front.
- **One session stopped with "user took over"** during fast repeated clicks in Calculator; it
  did not recur on the second run and the cause is not established.
- Still failing: "add a title at the very top" typed the title at the end, because the planner
  pressed cmd+home, which does nothing in a Mac text view. The prompt now lists the Mac keys;
  not re-run yet.

One spoken version through Soniox with a synthesised voice (13.5 s sentence, four steps): the
first action came 2.1 s after speech began and steps ran during the sentence, but the name
"Ada Lovelace" was heard as "Adala Valleys", and the agent stopped to ask rather than guess.
Names remain the weak point of the voice path.

## Unattended runs on 2026-12-15 (evening): hard set, voice, recordings

All of these ran with `GuardedPlatform` (`tezdive/safety/guard.py`): no mail, chat, social or
payment app or page may be opened, and no input is allowed while one is in front.

| Run (Sonnet 5.5) | Passed | Median s per request | Median to first action |
| --- | --- | --- | --- |
| Complex set, typed, after the day's fixes | 12 of 12 | 8.9 | 1.5 s |
| Complex set, spoken (`--voice`: synthesised speech through Soniox and live mode) | 12 of 12 | 7.0 after the last word | 1.2 s; up to 12 s before the sentence ended on long requests |
| Hard set, typed, run 1 | 7 of 8 | 11.2 | 1.6 s |
| Hard set, typed, run 2 | 7 of 8 | 12.7 | 4.9 s (slow model responses that run) |
| Hard set, spoken | 6 of 8 by the checks; 7 of 8 counting "meters" for "metres" | 13.2 | 2.0 s |

Hard set: sort six files into folders by type (50-84 s, the slowest task: one drag at a time);
replace every "colour" with "color" and say how many (9-16 s); bold the first sentence
(8-25 s); fill a web form without submitting (2-6 s); three heights from Wikipedia into a
document (20-40 s) and two follow-ups; macOS version and free storage into a note (14-20 s).

Failures and what they were:

- File sorting failed once in three runs ("no runnable commands" after screenshot, thinking,
  screenshot). A screenshot-only turn now counts half toward that limit.
- The system-information task sat 60 s waiting for a yes to open System Settings and gave up.
  Opening a sensitive app now only pauses; what is done inside it still needs the yes.
- By voice, "Ada Lovelace" typed into a form came out as a different name: speech recognition,
  with nothing on screen to correct it against.
- Variance is real: the same task can take 9 or 16 s, 50 or 84 s, and pass twice and fail once.
  These are single runs per configuration, not averages.

Recordings (overlay visible, captions on): `~/Movies/TezDive/three-mountains.mov`,
`sort-files.mov`, `teach-bold.mov`, `teach-menus.mov`. Made with
`python -m tezdive.evals.sessions --record DIR` and a small teaching script.

## Later on 2026-12-15: other apps, wasted model calls, a local model

**A third set, `--suite apps`** (apps the first two never touch; nothing that holds the owner's
own data). First run, Sonnet 5.5, typed, guarded: 7 of 9 by the checks, 9 of 9 on screen.

| Request | Result | Seconds | Model calls |
| --- | --- | --- | --- |
| Open an image in Preview, rotate it left, save | pass (file is 200 x 400) | 17.6 | 10 |
| Rename three files to start with 2026- | pass | 18.4 | 4 |
| Which file is the largest, and how big? | pass | 1.7 | 1 |
| "Compress that one into a zip file" | pass | 7.6 | 3 |
| Look up a word in Dictionary, one-sentence meaning | pass | 4.0 | 3 |
| Maps: drive from Bengaluru to Mysuru, km and time | pass (145 km, 2 h 8 min) | 18.4 | 9 |
| Keynote: three slides titled Problem, Solution, Next steps | done on screen; check could not read it | 47.7 | 14 |
| Pages: heading and a three-item bulleted list | done on screen (heading typed as plain text, not a heading style); check could not read it | 25.3 | 10 |
| TextEdit: all text 24 point Courier | pass | 12.2 | 5 |

The two "could not read" rows were a real gap, not only a check problem: Keynote, Pages and
Numbers leave the slide, page or sheet out of the accessibility tree until an assistive app
asks, the same as Chromium. Setting `AXEnhancedUserInterface` on them (now done, see
`CHROMIUM_BROWSERS` in `tezdive/platforms/macos/ax.py`) makes the slide titles and page text
appear. Before that, TezDive was working in those apps from screenshots.

**Where model calls go** (207 calls from the typed and spoken runs above): 53% produced
actions, 17% only `done` (answers and confirmations), 10% nothing usable, 8% only `find`,
6% only a screenshot request, 5% actions and `done` together. The 10% was mostly the model
answering in tool-call tags (`<invoke name="click"><parameter ...>#e12`), which were stripped
to a bare `#e12` and dropped; three in a row failed a task. `ToolCallSalvage`
(`tezdive/core/protocol.py`) now turns such an answer into protocol lines. The trace records
what was dropped (`dropped`, `raw`).

**A local model as the planner** (first real run of the OpenAI-compatible adapter):
`ollama:qwen3-vl:8b` passed 0 of 3 real tasks. It reasons before answering and could not be
told not to (`think: false`, `reasoning_effort: none` and `/no_think` were all ignored through
Ollama); with 800 and with 3,000 tokens the whole budget went to reasoning, 18-40 s a call,
and no command was written. The adapter now reports this plainly. A non-reasoning local model
is still untested.

**Names in speech.** Soniox hint words work: with them "Adala Vallese" became "Ada Lovelace"
and a person's name used as a Chrome profile name was heard right; two unusual folder names ("Kovalevskaya papers",
"Ramanujan Xiaolong drafts") were heard exactly with on-screen hints and garbled without.
Sources: `~/.config/tezdive/vocabulary.txt` (the user's own list) and, opt-in,
`TEZDIVE_SCREEN_HINTS=1` (short labels of the front window; off by default because it sends
words from the screen to the speech service).

