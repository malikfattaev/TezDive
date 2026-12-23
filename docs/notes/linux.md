# Linux X11 backend (OS-04 input, OS-06 capture, best-effort accessibility)

Code: `tezdive/platforms/linux/`. Tests: `tests/platforms/linux/`. Test app: `tests/apps/x11_probe.py`.
Used for CI, for running the agent end to end in a Linux sandbox, and later for OSWorld (Ubuntu VMs).

```python
from tezdive.platforms.linux import LinuxPlatform
plat = LinuxPlatform()          # $DISPLAY; options: display=":1", cmd_as_ctrl=False,
await plat.start()              #   input_watch="auto"|"record"|"poll"|"off", use_atspi=None
```

## What's implemented

| Piece | File | How |
| --- | --- | --- |
| Input (OS-04) | `xinput.py`, `keymap.py` | XTEST `fake_input`: absolute motion, buttons 1/3, double click (2 press/release pairs), drag (press, 12 interpolated motions 4 ms apart, release), scroll = buttons 4/5/6/7 repeated `amount` times (default 3) at the target if given. Keys: `core.keys.parse_combo` -> keysyms -> keycodes (Shift added when the key sits on the shifted level, e.g. `ctrl++`). `display.sync()` at the end of every action, so when `perform()` returns the server has dispatched everything. |
| Unicode typing | `xinput.py`, `keymap.py` | Char -> keysym (Latin-1 = code point, else `0x01000000 + code point`). If it's on level 0/1 of a keycode, press it (+Shift). Otherwise bind it to a **spare keycode** (no symbols in the current map; Xvfb's "us" map has 18) with `ChangeKeyboardMapping(kc, [(ks, ks)])`, then press. Bindings are LRU-cached and only undone in `stop()`: undoing right after the press races with clients, which refetch the map on MappingNotify and only then decode the key. Texts with more distinct unmapped characters than spare keycodes are typed in batches, waiting `remap_settle_ms` (60 ms) before re-binding a keycode that was just pressed. Verified with "héllo ₹", "naïve café – 東京 😀" and 28 distinct Greek letters. |
| Open | `platform.py` | URL (`scheme://`, `mailto:`, `www.`) or existing path -> `xdg-open`. Else focus an existing top-level window whose WM_CLASS or title contains the name (`_NET_ACTIVE_WINDOW` client message + raise + `SetInputFocus`). Else run it as a command line (`shlex`), also trying `google chrome` -> `google-chrome`; else the `Exec=` of a `.desktop` entry whose `Name=` or file stem matches. Fails with a clear error otherwise. |
| Capture (OS-06) | `capture.py` | mss grab of the whole root window (XShmGetImage), 320-px-wide grayscale BOX thumbnail, compared with the thumbnail of the **last returned** frame: share of thumbnail pixels whose grey level moved by > 12. Below `min_change` -> `None` (no resize/encode work). Else bilinear downscale to `max_width`, PNG at `compress_level=1`. `Frame.scale = screen_width / frame_width` (points per frame pixel; X points == pixels). |
| Tree | `tree.py` | AT-SPI reader (`gi.repository.Atspi`) when importable, roles normalised to the core list, ids keyed by role/index path. **Fallback (what runs here):** active window from `_NET_ACTIVE_WINDOW`, else the input focus, else the topmost viewable window (no WM); app = WM_CLASS class (else `/proc/<_NET_WM_PID>/comm`), window = `_NET_WM_NAME`/`WM_NAME`; elements = the window (`window`) + viewable descendant X windows with a name (`other`), absolute bounds. Ids `eN` allocated per X window id for the platform's lifetime, so they are stable across reads. Tree reads use their own X connection so they never queue in front of input. |
| element_at | `platform.py` | Smallest element in the last snapshot whose bounds contain the point. |
| user_input | `watch.py`, `ledger.py` | X **RECORD** (two dedicated connections, daemon thread) for KeyPress..MotionNotify device events. Reports key presses (with core key name, e.g. `escape`), button presses, and motion throttled to one event per 100 ms. Each subscriber gets its own asyncio queue (drop-oldest). |

### Suppressing our own events (the ledger)

Before each `fake_input` the injector appends `(type, keycode/button, x, y)` to a
`SelfInputLedger`. The RECORD thread checks each observed device event, in server order:
if it matches a pending entry it is ours and is dropped together with any *older* pending
entries (the server processes our requests in order, so an older entry that never arrived,
e.g. a motion to where the pointer already was, never will). Unmatched events are the human.
Entries expire after 1.5 s so a lost event can't desynchronise anything for long.

Why not filter by device (XI2 says "Virtual core XTEST pointer")? Every other XTEST user
looks the same: VNC servers (how people watch and take over OSWorld VMs), xdotool, remote
desktops. Content+order matching keeps a human typing via VNC visible. Limit: a human event
identical to a pending one of ours (same key, or motion to the exact same pixel, within the
TTL) is misattributed; at worst one spurious or one missed pause.

**Polling fallback** (no RECORD; or `input_watch="poll"`): polls pointer, button mask and
keymap every 25 ms; a change is attributed to us if we injected anything in the last 250 ms
or the pointer sits exactly where we put it. Human input *during* our actions can be missed.
Xvfb and Xorg both ship RECORD, so this is only for odd servers.

## Measured latency (Xvfb 1280x800x24 in the sandbox, p50 over the test run)

| Measure | ms |
| --- | --- |
| `perform` click / double / right click | 0.6 / 0.8 / 0.5 |
| `perform` key combo | 0.5 |
| `perform` scroll (3 notches) | 0.5 |
| `perform` move | 0.3-0.7 |
| `perform` type, per character, ASCII / Unicode via remap | 0.1 / 0.2 |
| type 29 chars needing two remap batches | 115 (60 ms settle wait) |
| `perform` drag (paced) | 53-65 |
| action start -> probe app received event (click / key / type) | 0.6 / 1.6 / 3.4 |
| `read_tree` (X fallback, 4 elements) | 2.5-2.7 |
| `capture_frame`, nothing changed (returns None) | 5.5 (grab 2.5 + compare 2.6) |
| `capture_frame`, changed, 1280 px PNG (Xvfb screen: mostly flat colour) | 11 (grab 2.5, compare 2.6, encode 5.6) |
| mss X connection + shared memory setup (paid in `start()`) | 60-80 |
| click -> changed frame captured | 12 |
| human input -> `UserInputEvent` (RECORD / polling) | ~5 / ~6-11 (includes the test's 5 ms polling) |
| `open "<command>"` -> window mapped | 68 |

The Xvfb screen is mostly flat colour, which PNG compresses almost for free. Offline, a
text-heavy synthetic 1280x800 screen takes ~38 ms to encode at `compress_level=1` (370 KB) and
pure noise 130 ms, so expect changed frames of ~45 ms on a busy real desktop: PNG encoding
dominates, and the frame contract requires PNG. Capture runs on one dedicated thread (not
the `asyncio.to_thread` pool) because mss sets up an X connection + shared memory per
thread (~60 ms); `start()` pays that up front.

## Limitations

- **No AT-SPI here**: the venv's Python 3.13 can't import the system `gi` (built for 3.12)
  and there is no at-spi2 registry, so the AT-SPI reader is **untested**. Without it the
  tree is the X window hierarchy, which for GTK3+/Qt5+/Chromium/Electron apps is usually
  just the top-level window: real widgets are invisible and the planner must rely on frames
  + the pointer model. Set `TEZDIVE_NO_ATSPI=1` to force the fallback.
- No "press" accessibility action: element targets are clicked at the centre of their bounds.
- X11 only. Wayland sessions are not supported (XWayland would only see X clients).
- `cmd` maps to Control by default (`cmd_as_ctrl=False` for Super). `fn` has no X keysym and is ignored.
- Spare-keycode remapping sends MappingNotify to every client; toolkits handle it, but a
  client that ignores MappingNotify (rare, ancient Xlib apps) would mis-decode remapped
  characters. Bindings are restored on `stop()`, not after each `type`.
- Uses python-xlib's private `Display._update_keymap` to refresh our own keymap cache after
  remapping (python-xlib only refreshes it when the connection reads a MappingNotify).
- Not tested under a real window manager / GNOME (OSWorld VMs); focusing via
  `_NET_ACTIVE_WINDOW` is written for EWMH WMs but only exercised here without a WM.
- Drag is paced (12 steps x 4 ms) because toolkits ignore instant drags; that is pacing,
  not waiting for a condition.

## Decisions (lead, 2026-12-15)

1. **`cmd` on Linux sends Control** by default (`cmd_as_ctrl=True`): on Linux "cmd+c" means
   copy. `cmd_as_ctrl=False` sends Super. The planner prompt also states the platform's
   primary modifier.
2. **Human mouse motion pauses the agent** (throttled to 10 Hz), matching Skydive: moving the
   mouse takes control.
3. **AT-SPI in the OSWorld image**: yes, but as part of OS-23 (benchmark harness), not now.

## Dependencies

None added: everything uses the `linux` extra (python-xlib, mss, Pillow). Xvfb is needed for
the `xvfb` tests; they start their own server on a free display and skip cleanly if Xvfb is
missing.
