# Contributing to Tandem

Thank you for helping. Tandem is young, so small, well-tested changes are the easiest to take.

## The most useful help right now

- **Your real voice.** Every timing so far used a synthesised voice. Runs with a real microphone,
  especially with accents and names, tell us the most.
- **Another AI.** ChatGPT sign-in, OpenAI and OpenRouter are wired up but not yet run on real tasks.
- **Another Mac.** Anything other than macOS 27 on Apple silicon.
- **A provider plugin** for an AI we don't support: see [docs/providers](docs/providers/README.md).

## Before you open a pull request

1. Read [AGENTS.md](AGENTS.md): contracts in `tandem/core` are additive only, optional
   dependencies are imported lazily, no fixed sleeps, and tests run without a Mac, microphone,
   GPU, keys or network.
2. `ruff check . && pytest -q` must be clean. See [DEVELOPERS.md](DEVELOPERS.md) for setup.
3. Say in the description what you ran for real and what you could not test. Honest notes are
   worth more than a confident summary.
4. Anything that touches sending, paying, deleting or the countdown needs a test in
   `tests/safety/`.

## Reporting a bug

Open an issue with what you said or typed, what you expected and what happened, your macOS
version and which AI you use. Tandem's log and traces can contain private text from your screen:
read them and remove anything private before pasting any part.

Security problems go privately, not in an issue: see [SECURITY.md](SECURITY.md).

By contributing you agree that your work is released under the [MIT License](LICENSE).
