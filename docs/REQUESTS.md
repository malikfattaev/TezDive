# Cross-workstream requests


## From Tandem.app's windows (app/macos/Sources/Setup*, Settings*)
- **Core.swift:** pass `--voice system` when UserDefaults `speakAnswers` is true, and the strip a place when
  `stripPlace` is "bottom". Until then Settings has no "Speak answers aloud" or "The strip hangs from" row.

## From the MCP eyes-and-hands tools (tandem/interface/hands.py)
- **decide/runner.py:** a public `TaskRunner.execute_line(line) -> (ok, note, final)` (and a public `reset(id)`
  and `read()`). `Hands.act` calls `_reset`, `_take_id`, `_execute`, `_read`, `_screen` and `_latest` today, so
  an act line goes through exactly the planner's path (stale check, pointer, safety gate, perform, settle,
  overlay events). tests/interface/test_hands.py will catch a rename.
