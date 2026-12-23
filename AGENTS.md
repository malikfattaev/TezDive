# Rules for everyone working in this repo (people and agents)

1. **Contracts live in `tezdive/core/`.** Import from there. Don't change existing names or
   signatures. If you need something new, add it (a field with a default, a new optional method)
   and list it in `docs/CONTRACT_CHANGES.md` with one line of why.
2. **Stay in your folder.** Each workstream owns the folders in the Layout table in DEVELOPERS.md. Don't
   edit another workstream's files; write what you need from them in `docs/REQUESTS.md`.
3. **Tests run without a Mac, a GPU, a microphone, API keys or network.** Use
   `tezdive/platforms/fake.py`, fake planners and recorded fixtures. Mark anything that needs more
   with `@pytest.mark.macos`, `@pytest.mark.xvfb` or `@pytest.mark.network` so it is skipped by default.
4. **Optional dependencies are imported lazily**, inside the function or class that needs them, so
   `import tezdive.<anything>` works with only the base install.
5. **Async everywhere.** Blocking OS or model calls run in `asyncio.to_thread`.
6. **Timing matters.** Use `tezdive.core.types.now_ms()` for every timing. Never add a fixed sleep
   where you could wait for a condition.
7. **Be honest in docs.** If something can't be tested here (for example macOS code in a Linux
   sandbox), say so in a comment at the top of the file and in your workstream notes
   (`docs/notes/<workstream>.md`).
