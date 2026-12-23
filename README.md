# Tandem: the open-source Skydive alternative for Mac

**You steer. Tandem pedals.**

<p align="center">
  <a href="https://www.producthunt.com/products/tandem-for-mac?embed=true&utm_source=badge-featured&utm_medium=badge&utm_campaign=badge-tandem-for-mac">
    <img alt="Tandem for Mac - Open-source Skydive alternative: a voice agent for your Mac | Product Hunt" width="250" height="54" src="https://api.producthunt.com/widgets/embed-image/v1/featured.svg?post_id=1365455&theme=light">
  </a>
</p>

Tandem is an open-source Skydive alternative for Mac: a voice computer-use agent that
acts while you are still speaking, with the AI you choose. Press a shortcut, say what you want, and
it clicks and types in your own apps on macOS.

<p align="center">
  <img src="docs/media/hero.png" width="900"
       alt="Open-source Skydive alternative for Mac: Tandem's app icon, the tagline 'You steer. Tandem pedals.', your words in the menu bar while Tandem opens Mail, and a 10-second countdown before it sends an email">
</p>

<!-- The demo: add docs/media/demo.mp4 and docs/media/demo.gif (about 1200 px wide, under 10 MB) and
this shows the GIF, which opens the video when clicked. -->
<p align="center">
  <a href="docs/media/demo.mp4">
    <img src="docs/media/demo.gif" width="800"
         alt="Demo: Tandem, a voice AI agent for macOS, opening Chrome while the sentence 'Open Chrome, start YouTube' is still being spoken">
  </a>
</p>

<p align="center">
  <a href="#what-it-does">What it does</a> ·
  <a href="#how-fast">How fast</a> ·
  <a href="#works-with">Works with</a> ·
  <a href="#safe-by-design">Safe by design</a> ·
  <a href="#install">Install</a> ·
  <a href="#faq">FAQ</a>
</p>

Tandem is new: days old, used by one person on one Mac. It is free, MIT-licensed and not affiliated
with OpenAI.

## What it does

Press **Control-Option-Space** and talk. Your words appear at the top of the screen as you say them,
and Tandem starts on the first part while you are still saying the rest.

<p align="center">
  <img src="docs/media/overlay-hearing-light.png" width="760"
       alt="Tandem in the macOS menu bar, light mode: the words being heard on the left, with the part it is acting on in coral, and 'Opening Mail' with a stop button on the right">
  <img src="docs/media/overlay-hearing-dark.png" width="760"
       alt="The same menu-bar capsules in dark mode: Tandem hearing the rest of the sentence while it opens Mail">
</p>

**It does the clicking.** Tandem's coral pointer goes to the control it is using and outlines it, so
you always see what it is about to touch. Move your mouse and it steps back.

<p align="center">
  <img src="docs/media/overlay-working.png" width="640"
       alt="Tandem's pointer clicking Reply in a Mail window, with 'Replying to Maya' in the menu bar">
</p>

**It answers, and asks when it should.** Questions about what is on your screen get a short answer
card. When a name could mean two people, it asks instead of guessing.

<p align="center">
  <img src="docs/media/overlay-answer.png" width="440"
       alt="Tandem's answer card: 'Your next meeting is Design review at 3:30 with Priya and Tom, in Room 4.'">
  <img src="docs/media/overlay-question.png" width="420"
       alt="Tandem asking 'Which Sam?' with two numbered choices; say 'one' or 'two', or click one">
</p>

Things to try first:

- "Open Notes and write hello from the back seat."
- "Open Chrome, start YouTube."
- "Put Wikipedia on the left and YouTube on the right."
- "Open Calculator and multiply 48 by 17."
- "Which of these files is the biggest?" and then "compress that one into a zip."
- "Show me how to make text bold in TextEdit." It points, and you do the clicking.

It can also look things up and write them into a document, rename files, arrange windows, answer a
follow-up, and draw a timer or an arrow on the screen. Say "stop", or press Escape twice, to end
whatever it is doing.

**How it works.** Tandem turns the window in front into a short text list of its buttons, fields and
text, sends that with your words to the AI you chose, and runs each step the AI writes the moment it
is complete. Today Tandem reads the screen through the accessibility tree and screenshots; live screen
streaming with an open-source vision model is in progress. More in [DEVELOPERS.md](DEVELOPERS.md).

**Setup takes a few minutes.** A six-step window walks you through it: pick an AI, pick how it
hears you, allow the macOS permissions one at a time, choose the shortcut, and try one sentence.

<table>
  <tr>
    <td><img src="docs/media/setup-welcome.png" width="400"
             alt="Tandem setup, step 1: 'Hello, I'm Tandem.' Before it sends, pays or deletes anything it counts down from 10"></td>
    <td><img src="docs/media/setup-ai-chatgpt.png" width="400"
             alt="Setup step 2, 'Who does the thinking?': ChatGPT plan, Claude API key, Claude Code, OpenAI or OpenRouter"></td>
  </tr>
  <tr>
    <td><img src="docs/media/setup-permissions.png" width="400"
             alt="Setup step 4: macOS permissions one at a time: Microphone, Accessibility, Screen Recording, and optional Input Monitoring"></td>
    <td><img src="docs/media/setup-try-it.png" width="400"
             alt="Setup step 6, 'Let's go round the block': press Control-Option-Space and say 'Open Notes and write hello from the back seat'"></td>
  </tr>
</table>

## How fast

Speed is the point of Tandem, so here is what has actually been measured. All of it is on one Mac
(Apple M5 Pro), with Claude Sonnet 5.5 as the AI. Every voice number used a **synthesised voice**
(macOS `say`), not a person.

| What | Result | How it was measured | Date |
| --- | --- | --- | --- |
| "Open Chrome, start YouTube" (2.0 s sentence) | Chrome opens **about 1.3 s** after speech starts, before "YouTube" is said; YouTube at 2.4-2.5 s | Synthesised voice streamed to Soniox speech-to-text, real AI, a stand-in desktop (real apps add their own opening time). With Apple's on-device speech: Chrome at 1.6 s. One run each; word times estimated from the sound file | 16 Dec 2026 |
| Four windows with a page in each (a 40-word, 14.7 s request) | **First page at 11.1-11.8 s, before the sentence ends**; last page at 17.1-17.7 s | Same set-up; three runs (Soniox twice, Apple's speech once). Before this change nothing opened until 18.4 s | 16 Dec 2026 |
| One-step commands (scroll, open an app, select all, make it bold, new document) | First action **0.3-0.5 s** after the words end | Synthesised voice through the real live pipeline on the Mac, 8 commands | 15 Dec 2026 |
| "Stop" while a task runs | About 0.5 s | Same | 15 Dec 2026 |
| The AI's first word, when a step needs planning | **Median 0.66 s, 90% under 0.80 s** with thinking off | Replay of 32 recorded turns to Sonnet 5.5, no screen involved. It was 1.95 s with thinking on | 15 Dec 2026 |
| Short everyday tasks (TextEdit, Finder, Safari, Calculator, System Settings) | **18 of 18** passed, median 7.0 s per task | 9 tasks run twice, typed, real apps; a pass is checked from the real file or screen, not the agent's word | 15 Dec 2026 |
| Complex requests across several apps (12 requests in 6 conversations, with follow-ups) | **12 of 12** typed (median 8.9 s); **12 of 12** spoken (median 7.0 s after the last word) | Spoken = synthesised voice through Soniox and live mode | 15 Dec 2026 |
| Harder requests (sorting files, find-and-replace, forms, research into a document) | 7 of 8 typed, 6 of 8 spoken | Same; one run each, so variance is real | 15 Dec 2026 |

**Not measured yet:** any timing with a real person's voice and microphone; any Mac other than this
one; ChatGPT, OpenAI or OpenRouter as the AI; Intel Macs and macOS 14 to 26; a standard benchmark
such as OSWorld; long sessions. The task evals were run before the planner's thinking was turned off
and have not been repeated since. Method and failures are in [docs/notes/evals.md](docs/notes/evals.md)
and [docs/notes/live.md](docs/notes/live.md).

## Works with

Tandem is free. You bring the AI: any model you can reach through one of these.

| AI | How you connect | Status |
| --- | --- | --- |
| **ChatGPT** | "Continue with ChatGPT" signs in with your ChatGPT plan. No key, nothing to pay Tandem | Built to OpenAI's Sign in with ChatGPT rules for open-source apps; tested against a stand-in server, not yet a real account |
| **Claude** | An Anthropic API key, kept in your Mac's keychain | What Tandem is built and measured with (Sonnet 5.5; Haiku 5.5 also passed 18 of 18) |
| **Claude Code** | Uses your Claude Pro or Max plan: Claude Code drives Tandem over MCP and Tandem needs no key. Typed, not spoken | [Steps](docs/mcp-setup.md#use-your-claude-plan-let-claude-code-drive); setup has a row that copies the command |
| **OpenRouter** | An API key, then any model OpenRouter offers | In setup; not yet run on a real task |
| **OpenAI** | An API key | In setup; not yet run on a real task |
| **Anything else** | Any OpenAI-compatible server, or your own [provider plugin](docs/providers/README.md) | One local reasoning model was tried and did not work: it spent its whole budget thinking |

For hearing you choose **On this Mac** (Apple's speech recognition, free, macOS 26 or later; your
voice stays on the Mac) or **Soniox** (streaming, with your own key; better with accents and names).

## Safe by design

A misheard name or address must never turn into a sent message. These rules exist for that.

<p align="center">
  <img src="docs/media/overlay-countdown.png" width="420"
       alt="Tandem counting down before sending an email: 'Sending to Maya Chen, 7, say cancel to stop', with Cancel and Send Now buttons and a ring around the Send button">
  <img src="docs/media/overlay-paused-dark.png" width="420"
       alt="Dark mode: the countdown paused after Tandem heard 'hang on, is that the right Maya', with Resume, Cancel and Send Now">
</p>

- **A 10 s countdown before anything risky.** Before it sends, posts, pays or deletes, Tandem puts
  its pointer on the real button and counts down from 10, saying exactly what will happen and to
  whom. Say "send now" to go at once, or "no" or "cancel" to stop it.
- **It pauses on any speech or mouse movement.** Anything else you say, a mouse move, a click or a
  key pauses the countdown, and a paused countdown never runs out by itself. Before it acts, it
  reads the screen again; if the recipient, amount or window changed, it asks again. If it had to
  guess who you meant, it asks first.
- **VoiceOver and the terminal keep an explicit yes.** With VoiceOver on, from the command line, and
  when another app drives Tandem over MCP, nothing risky happens without a clear yes.
- **You can always take over.** Move the mouse and it stops. Escape twice, or "stop", ends it.
- **It stays on your Mac**, except what goes to your AI and speech provider. Tandem has no server
  and no analytics, and it neither listens nor looks while it is off. While it is on:

| Who gets it | What |
| --- | --- |
| The AI you picked | Your words, the text and controls of the window in front, the titles of your other windows (not chat apps), sometimes a picture of the screen, and remembered notes that fit the request |
| Soniox, only if you chose it | Your microphone audio, your installed apps' names, and your own list of words it gets wrong |
| Nobody | Your voice, if you use hearing on this Mac. What Tandem remembers about you (you can read and delete it in Settings). Your keys, which stay in the keychain |

It is not a guarantee. Tandem decides what is risky from the names of buttons and fields, so an oddly
named button can slip past, and text on a web page could try to trick the AI; that has not been
tested. Don't use it for banking, and don't leave it working alone.

## Install

You need a Mac with Apple silicon. Tandem is built for macOS 14 and later but has only been run on
macOS 27.

<!-- DOWNLOAD: switch this on only after the DMG is notarized and attached to a release, and delete
the "There is no download yet" line below.
### Download

1. Download Tandem from [Releases](https://github.com/Piyusinha/open-skydive-alternative/releases)
   and drag it to Applications.
2. Open it. The setup window takes it from there.
-->

There is no download yet, so build it from source. You need Xcode's command line tools and
[uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/Piyusinha/open-skydive-alternative tandem && cd tandem
uv venv --python 3.12 && . .venv/bin/activate
uv pip install -e ".[macos,live,llm,mcp]"
app/macos/build.sh            # builds Tandem and puts it in /Applications
open /Applications/Tandem.app
```

Keep the folder: this build runs from it. The setup window does the rest.

## FAQ

**Is Tandem affiliated with OpenAI?**
No. Skydive is OpenAI's product, announced on 14 December 2026 for ChatGPT on the Mac. Tandem is an
independent project that does a similar job: a Skydive open source alternative for people who want
to pick their own AI or read the code.

**How is it different from Skydive, Freefall or Clicky?**
Skydive is OpenAI's own agent, part of ChatGPT and its models. [Freefall](https://github.com/walidboulanouar/freefall)
is another open-source Skydive alternative, and [Clicky](https://github.com/farzaa/clicky) is an
open-source companion pointer; Tandem's design learned from both. What Tandem focuses on: it starts
acting while you are still speaking, it reads apps through macOS accessibility (buttons and text, with
a screenshot only when that is not enough), it works with any model through the providers above or a
plugin, coding agents can drive it over MCP, and its speed is measured and published.

**Which models does it use?**
Whichever you choose: your ChatGPT plan, Claude with an API key, Claude Code with your Claude plan,
any model on OpenRouter, OpenAI, or an OpenAI-compatible server. Only Claude Sonnet 5.5 and Haiku 5.5
have been measured.

**What does it cost?**
Tandem is free. You pay your AI provider as usual, or use your ChatGPT or Claude plan. As a guide, 12
requests across several apps used about 470,000 input tokens and 5,700 output tokens with Sonnet 5.5,
before caching discounts. Hearing on this Mac is free; Soniox charges by the hour. Set a spending
limit with your provider first.

**What about privacy?**
While Tandem is off it does not listen or look. While it is on, only your AI provider (and Soniox, if
you chose it) gets anything, as listed in [Safe by design](#safe-by-design). The local log of the last
session can hold private text from your screen; read it before sharing it anywhere.

**Does it run on Intel Macs?**
No. It needs Apple silicon. On-device hearing needs macOS 26 or later.

**Is there a Windows or Linux version?**
Not yet. macOS comes first. The core is Python and has a Linux X11 back end that is used for tests;
Windows is planned, with no date.

**Does it work with my voice and accent?**
One person has used it with a real voice, but no timings were recorded that way, and names are
often misheard. Soniox does better with accents than on-device hearing; you can add your own words under
Help in the menu.

## Not good yet

- Every step that needs planning waits for the AI, often a second or more.
- It sees the main display only.
- It may act on talk that was meant for someone else in the room.
- Sorting files by dragging is slow and failed once in three tries.

---

[Developers](DEVELOPERS.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) ·
[MCP setup](docs/mcp-setup.md) · [Provider plugins](docs/providers/README.md) · [Evals](docs/notes/evals.md)

Tandem is not affiliated with, endorsed by or sponsored by OpenAI. Skydive and ChatGPT are OpenAI's
products; Claude is Anthropic's.

[MIT License](LICENSE)
