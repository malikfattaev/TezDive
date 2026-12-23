# macOS backend (OS-04 input, OS-05 accessibility, OS-06 capture)

Code: `tezdive/platforms/macos/`. Tests: `tests/platforms/macos/`.

> **Honesty note.** This was written in a Linux sandbox where PyObjC can't be installed. All
> the *decisions* (roles, flattening, stable ids, key codes, scroll signs, typing plans,
> downscale and change-detection math, own-event filtering, perform() dispatch) are pure
> Python and unit-tested here (152 tests). The PyObjC glue that talks to the OS (`ax.py`,
> `input.py`, `capture.py`, `tap.py`, `permissions.py`) has **never been run**. Treat it as a
> careful first draft and run the checklist below on a Mac before relying on it.

```python
from tezdive.platforms.macos import MacPlatform
plat = MacPlatform()                 # options below
await plat.start()                   # PermissionError naming what to enable, and where
snap = await plat.read_tree(400)
await plat.perform(parse_line(f"click #{some_id}"), snap)
```

Options: `type_mode="keys"|"set_value"`, `prefer_ax_press=True`, `background_keyboard=False`,
`tree_budget_ms=250`, `ax_timeout_s=0.25`, `require_screen_capture=True`,
`include_context_menus=True`, `enable_electron_ax=True`, `prompt_permissions=True`,
`open_timeout_s=5`, `thumb_size=(64, 40)`, `pixel_threshold=8`. The `source`, `driver`,
`capture`, `opener`, `tap_factory`, `screen_size`, `check_permissions_fn` arguments inject fakes.

## Layout

| File | Pure? | What |
| --- | --- | --- |
| `constants.py` | yes | CGEvent/AX numeric constants (so pure code needs no Quartz), the `'TAND'` marker `0x54414E44`. |
| `roles.py` | yes | AX role/subrole -> normalised role, AX action -> normalised action, which roles get an action-name fetch. |
| `tree.py` | yes | `RawNode`, `TreeSource` protocol, `DictAdapter`, `ElementRegistry` (stable ids), `flatten()`, `read_snapshot()`, `find_element_id()`. |
| `keymap.py` | yes | combo -> US-ANSI virtual key code + `CGEventFlags`; modifier down/up sequence; key code -> name for user events. |
| `actions.py` | yes | target -> point, scroll deltas, drag path, UTF-16 chunking, typing plan, `set_value` eligibility, OPEN classification. |
| `frames.py` | yes | downscale size, `Frame.scale`, gray thumbnail (numpy optional), change fraction, `FrameGate`, minimal PNG encoder. |
| `eventfilter.py` | yes | own-event filter (marker + grace window), mouse-move throttle, tap event -> `UserInputEvent`. |
| `platform.py` | yes (with fakes) | `MacPlatform`: async wrappers (`asyncio.to_thread`), perform() dispatch, subscriber fan-out. |
| `ax.py` | **no** | `AXSource`: frontmost app, focused window, batched attribute reads, actions, hit test, press/focus/set value. |
| `input.py` | **no** | `InputDriver` (CGEvent mouse/keys/scroll/typing), `AppOpener` (NSWorkspace + `open -a`). |
| `capture.py` | **no** | `SCKGrabber` (ScreenCaptureKit), `LegacyGrabber` (CGDisplayCreateImage / CGWindowListCreateImage), CG thumbnail, ImageIO PNG. |
| `tap.py` | **no** | `InputTap`: listen-only `CGEventTap` on its own thread + CFRunLoop. |
| `permissions.py` | message pure, check not | Accessibility / Screen Recording / Input Monitoring checks and the error text. |

## What's implemented

**Accessibility reader (OS-05).** Frontmost app -> `AXUIElementCreateApplication(pid)` ->
`AXFocusedWindow`, else `AXMainWindow`, else first of `AXWindows`. Open context menus
(`AXMenu` children of the application element) are added as extra roots. Depth-first walk in
reading order; each node is one `AXUIElementCopyMultipleAttributeValues` call for
`AXRole, AXSubrole, AXTitle, AXDescription, AXValue, AXHelp, AXPlaceholderValue, AXEnabled,
AXFocused, AXPosition, AXSize, AXChildren`. `AXUIElementCopyActionNames` is a second call made
only for roles that can act (buttons, fields, menu items, rows, ...) and, inside an
`AXWebArea`, for groups/images/static text (clickable divs). Big tables/lists (>50 children)
use `AXVisibleRows`/`AXVisibleChildren`. A global AX messaging timeout (0.25 s) stops a hung app
from stalling us. Electron apps get `AXManualAccessibility = true` once per pid.
Limits: `max_elements` (kept), `max(200, 6 x max_elements)` nodes visited, and
`tree_budget_ms` (250 ms). When truncated, the first element gets `extra["truncated"] = True`.

Flattening rules (`tree.flatten`):
- Unnamed, valueless, actionless layout nodes (`group`, `other`), empty text and zero-size
  nodes are skipped; their children attach to the nearest kept ancestor.
- Descendants of `button/link/menuitem/checkbox/tab` that are not themselves interactive are
  folded into the control: they give it a name if it has none (`<a><span>Read</span> more</a>`
  -> one link "Read more"), and are not listed.
- Name = title, else description, else (text fields) placeholder, else help. For static text
  the value is the name. Values are truncated to 1000 chars (`extra["value_truncated"]`).
  **Secure text fields never have their value read into the snapshot.**
- Over the cap: roots and focused element first, then interactive (or `press`-able), then
  named, then the rest; elements outside their root's bounds (scrolled away) rank 3 lower and
  get `extra["offscreen"] = True`. Output stays in reading order; parents re-link to the
  nearest kept ancestor.
- `extra` always has `ax_role` (and `ax_subrole` / `help` when useful).

Role mapping (see `roles.py`): `AXButton/AXPopUpButton/AXMenuButton/AXDisclosureTriangle` ->
button; `AXTextField/AXTextArea/AXComboBox` and subrole `AXSearchField` -> textfield; subrole
`AXSecureTextField` -> **`securetextfield`** (new role value, see requests below); `AXLink` ->
link; `AXMenuItem/AXMenuBarItem` -> menuitem; `AXCheckBox`, subroles `AXSwitch/AXToggle`, and
**`AXRadioButton` -> checkbox** (value 1 = selected); `AXRadioButton`+`AXTabButton` -> tab;
`AXList/AXTable/AXOutline/AXBrowser/AXGrid` -> list; `AXRow` (+`AXOutlineRow`) -> row;
`AXStaticText/AXHeading` -> text; `AXWindow/AXSheet/AXDrawer` and dialog subroles -> window;
containers -> group; everything else (`AXImage`, `AXSlider`, `AXCell`, ...) -> other; a
group/image with `AXPress` (clickable div) -> button.

**Stable ids.** `ElementRegistry` maps the node key (the `AXUIElementRef` itself: PyObjC
compares CF objects with `CFEqual` and hashes with `CFHash`) to `eN`. It resets when
`(pid, window ref)` changes. Ids are **never reused** after a reset (a stale `#e5` from the
previous window can't hit a new element). Entries unseen for 3 reads are pruned. The registry
also maps ids back to refs for AXPress / AXFocused / AXValue. Thread-safe.

**Input (OS-04).** Every event is created from a private `CGEventSource` (HID state) with
`CGEventSourceSetUserData(marker)` *and* `CGEventSetIntegerValueField(kCGEventSourceUserData,
marker)`, and `CGEventSourceSetLocalEventsSuppressionInterval(0)` so the human's mouse isn't
frozen for 250 ms after each of our events.
- click: mouse-moved to the point, then down/up. Double click: down/up with click state 1, then
  2. Right click: right button. Move: mouse-moved.
- drag: move, left down, 4-40 interpolated `LeftMouseDragged` events 8 ms apart (apps sample
  drags over time; without spacing many see a jump), left up.
- scroll: line units, `CGEventCreateScrollWheelEvent2` (macOS 13+) else the variadic one,
  wheel1 vertical (+ = up), wheel2 horizontal (+ = left); moves to the target first.
- KEY: `parse_combo` -> key code + flags; modifiers go down as `FlagsChanged` events with
  accumulating flags, then the key, then modifiers up. Arrows carry fn + numpad flags, nav/F
  keys carry fn (as real hardware does). Shifted punctuation adds shift (`cmd++` = cmd+shift+=).
- TYPE: `CGEventKeyboardSetUnicodeString` on key code 0 in chunks of <= 20 UTF-16 units (never
  splitting surrogate pairs), flags cleared so held modifiers don't leak; `\n` / `\t` become
  real Return / Tab presses. With an element target: set `AXFocused`, read it back, and click
  the bounds centre if focus didn't take. `type_mode="set_value"` sets `AXValue` directly for
  plain text fields when the text has no newline/tab (**replaces** the content; falls back to
  focus + keys if the set fails).
- CLICK on button/checkbox/menuitem/tab/link offering `press` -> `AXUIElementPerformAction(
  AXPress)`; falls back to a mouse click if the element isn't in the registry or the press fails.
- OPEN: `classify_open` -> URL (`scheme:`, bare domains get `https://`, `host:port` gets
  `http://`), file (`/...`, `~/...`), else app. App: activate a running app (exact name, then
  whole-word fuzzy: "chrome" -> "Google Chrome"), else `launchApplication_`; wait up to 1 s for
  it to be frontmost (polling the frontmost app every 20 ms); if not, `open -a <name>` and wait
  up to `open_timeout_s`.
- `background_keyboard=True`: KEY/TYPE go to `snapshot.pid` with `CGEventPostToPid`. Mouse
  always goes through the HID tap.

**Capture (OS-06).** ScreenCaptureKit `SCScreenshotManager.captureImageWithFilter_
configuration_completionHandler_` (macOS 14+) with `SCStreamConfiguration` width/height set to
the *target* size (the GPU downscales), cursor hidden. The `SCDisplay` is cached; refetched on
error. After 3 consecutive SCK failures it falls back to `CGDisplayCreateImage` /
`CGWindowListCreateImage` + a CoreGraphics resize. The CGImage is drawn into a 64x40 8-bit gray
bitmap (CoreGraphics, high interpolation ~ box filter); the share of thumbnail pixels whose gray
level moved by > 8 is the change fraction vs the **last returned** frame. Below `min_change` ->
`None` and no PNG work. Otherwise PNG via ImageIO. `Frame.scale = display width in points /
frame width in pixels`, so `point = pixel * scale`. Main display only.

**user_input.** One listen-only `CGEventTap` (session tap, head insert) for mouse down/up/
moved/dragged/scroll and keyDown, on a daemon thread with its own CFRunLoop, started when the
first subscriber appears and stopped when the last leaves. Events with our marker are dropped;
so are mouse events within 60 ms and 2 pt of our last posted event (derived events the window
server may emit without our user data). Moves are throttled to one per 50 ms. Key names come
from `keymap.keycode_name` (`0x35` -> "escape"). Each subscriber gets its own queue via
`loop.call_soon_threadsafe` (drop-oldest at 256). A tap disabled by timeout is re-enabled.

**element_at.** `AXUIElementCopyElementAtPosition` on the system-wide element, then walks
`AXParent` (up to 12 levels) until it finds a registered element; `None` otherwise (e.g. the
point is over another app).

**start().** `AXIsProcessTrustedWithOptions({AXTrustedCheckOptionPrompt: True})`,
`CGPreflightScreenCaptureAccess` (+ `CGRequestScreenCaptureAccess`), and a non-fatal
`CGPreflightListenEventAccess` / `CGRequestListenEventAccess` prompt. Raises `PermissionError`
naming each missing permission, the System Settings path, and the host app (from
`TERM_PROGRAM`: Terminal, iTerm, VS Code, ...). Then imports PyObjC and creates the event
source so the first action isn't slower. If the tap can't be created later, `user_input()`
raises `PermissionError` naming Input Monitoring.

## Tests

`python -m pytest -q tests/platforms/macos` -> 152 passed, 8 skipped (the live tests).
`ruff check tezdive/platforms/macos tests/platforms/macos` -> clean.

- `test_macos_roles_keys.py`: role/subrole mapping, clickable groups, action names, every core
  named key has a key code, combo -> code + flags, modifier sequences, key code names.
- `test_macos_tree.py`: flattening with fake dict trees (skips, folding, secure values, cap
  priorities, off-window, re-linking, cycles, truncation), stable ids across fresh trees,
  `diff_snapshots` on two reads, reset on window change without id reuse, pruning,
  `read_snapshot` with context menus, `find_element_id` walking up.
- `test_macos_frames.py`: downscale math, scale, row padding, thumbnails (numpy and pure paths
  agree), change fraction, `FrameGate` (drops small changes, compares with last *returned*
  frame, encodes lazily), PNG round trip (and through Pillow if installed).
- `test_macos_actions_events.py`: target resolution, scroll signs, drag path, UTF-16 chunks,
  typing plan, OPEN classification, app-name matching, own-event filter, throttle, mapper, mask.
- `test_macos_platform.py`: `MacPlatform` with fake source/driver/capture/opener/tap: AXPress
  preference + fallbacks, every action kind, set_value mode, background pid, errors returned as
  `ActionResult`, element_at, capture gate, start() permission errors, user_input fan-out and
  filtering through a thread, tap released after the last subscriber. Also checks that importing
  and constructing `MacPlatform` doesn't import PyObjC.
- `test_live.py` (`@pytest.mark.macos`, skipped unless on macOS with `-m macos` or
  `TEZDIVE_MACOS_LIVE=1`; see `tests/platforms/macos/conftest.py`).

## Manual test checklist (on a Mac)

Setup: `uv pip install -e ".[dev,macos]"`. Grant the terminal **Accessibility**, **Screen &
System Audio Recording** and **Input Monitoring**, then restart the terminal.

1. `pytest -m macos tests/platforms/macos -s` (hands off the mouse/keyboard while it runs).
   `test_constants_match_quartz` verifies every numeric constant in `constants.py` against
   Quartz/ApplicationServices.
2. Permissions: revoke each permission in turn; `await MacPlatform().start()` must raise a
   `PermissionError` naming it (Input Monitoring only fails at `user_input()`).
3. Tree: in TextEdit, Safari (a web page with links and buttons), Finder, System Settings,
   Slack or VS Code (Electron), Mail. Check: roles look right, buttons named, links named from
   their text, secure fields show no value, ids unchanged across two reads, ids change after
   switching windows, a right-click context menu's items appear.
4. Each action: click (AXPress on a button; mouse click on a row), double_click (select a word
   in TextEdit), right_click, move (hover tooltip), drag (move a Finder icon; select text),
   scroll up/down/left/right (Safari page, Finder list), key (`cmd+n`, `cmd+shift+t` in Safari,
   `escape`, arrows with shift to select), type (ASCII, `Grüße`, emoji, multi-line, into a
   field by id, with `set_value`), open (`"Safari"`, `"chrome"`, `"https://example.com"`,
   `"example.com"`, `"~/Desktop"`), background_keyboard into a non-frontmost TextEdit.
5. user_input: run `async for ev in plat.user_input(): print(ev)`; press Escape (-> key
   "escape"), click, scroll; then run a perform() loop and confirm none of our events appear.
   Hold a key down for a few seconds (tap must stay enabled).
6. Capture: first call returns a PNG of the main screen at <= 1280 px wide; a second call with
   nothing moving returns `None`; typing a word in a large font returns a frame. Check
   `frame.width * frame.scale == screen_size()[0]` on Retina and non-Retina displays.

Timings to record (p50/p95 over 20 runs, M-series and Intel if possible):

| What | Target (guess) |
| --- | --- |
| `read_tree(400)` TextEdit / Safari page / Slack | < 50 / < 150 / < 250 ms |
| `perform(click)` AXPress vs mouse click | < 5 ms / < 5 ms to return |
| `perform(type "hello world")`, 200-char text | < 10 ms, < 30 ms |
| `capture_frame` changed (SCK) / unchanged | < 60 ms / < 30 ms |
| `capture_frame` legacy path | record |
| user_input latency (key press -> event in queue) | < 10 ms |
| `element_at` | < 5 ms |
| `open "Safari"` already running / cold | < 300 ms / record |

## Verified on a real Mac (2026-12-15, Apple silicon, 1512x982 pt display)

- `TEZDIVE_MACOS_LIVE=1 pytest -m macos`: all 8 live tests pass (constants match Quartz,
  permissions, tree read + type + verify in TextEdit, set_value mode, element_at + stable ids,
  capture, own events filtered, open app and URL). So risks 1-3, 5-6, 9-11 and 13 below held up.
- `tezdive doctor --platform macos`: platform and planner OK.
- First real task with `anthropic:claude-sonnet-5-5`: "open TextEdit, make a new document and
  type hello from tezdive" succeeded in 41.5 s over 10 planner turns. Model time to first token
  (transport) was 74% of the time, p50 2.9 s per turn.
- Fixed after reading a live Finder tree: Finder reports `AXFocused = true` on every sidebar
  cell, so `AXSource` now reads the app's `AXFocusedUIElement` once per snapshot and trusts it
  over each node's own flag. The traffic-light buttons (no title/description) are named from
  their subrole ("close window", "minimize window", "full screen").
- Any human mouse movement stops a task ("user took over"), and macOS refuses to bring an app
  to the front while the user is active, so live runs need hands off the mouse.

## Risks and assumptions to verify (PyObjC API names I wasn't sure of)

1. **Out-parameter style.** Assumed `err, value = AXUIElementCopyAttributeValue(el, attr, None)`
   and the same for `AXUIElementCopyMultipleAttributeValues(el, attrs, 0, None)`,
   `AXUIElementCopyActionNames(el, None)`, `AXUIElementCopyElementAtPosition(sys, x, y, None)`,
   `AXUIElementGetPid(el, None)`.
2. **`AXValueGetValue(v, kAXValueCGPointType, None)`** returning `(ok, CGPoint)`; detection of
   AXValue objects via `CFGetTypeID(v) == AXValueGetTypeID()` (fallback: type name starts with
   `AXValue`). Errors inside the multi-attribute array are AXValues of type
   `kAXValueAXErrorType` (5) when options = 0.
3. **CF equality/hash of `AXUIElementRef` proxies** across reads (the whole stable-id scheme and
   the window-change reset depend on it). If it fails, every read will reset ids: the live test
   `test_element_at_and_stable_ids` will catch it.
4. **`AXUIElementSetMessagingTimeout` on the system-wide element** applies globally to our
   process (Apple docs say so); per-app-element timeouts are not set.
5. **Frontmost app.** I use the system-wide `AXFocusedApplication` first, falling back to
   `NSWorkspace.frontmostApplication()`, because NSWorkspace updates through main-run-loop
   notifications that a plain Python process may never process (stale value). Verify both.
6. **`CGEventKeyboardSetUnicodeString(ev, utf16_len, str)`**: PyObjC must convert a Python `str`
   to `UniChar*`; unverified for non-BMP characters (emoji) and whether the 20-unit chunk is
   right for all apps (some Electron/terminal apps drop chunked strings: then pass
   `InputDriver(type_chunk_delay_ms=...)` or a smaller chunk).
7. **Modifier events**: I set `CGEventSetType(ev, kCGEventFlagsChanged)` on modifier key events
   (`flags_changed_for_modifiers=True`). If shortcuts misbehave, try False (plain keyDown/keyUp
   for modifiers) or skip modifier events (flags only).
8. **`CGEventCreateScrollWheelEvent2`** availability in PyObjC (macOS 13+); the variadic
   fallback `CGEventCreateScrollWheelEvent(src, units, 2, w1, w2)`. Scroll sign assumption:
   positive wheel1 = up/away regardless of "natural scrolling" (I believe synthetic events
   aren't inverted, unverified).
9. **ScreenCaptureKit selectors**: `SCShareableContent.getShareableContentExcludingDesktopWindows_
   onScreenWindowsOnly_completionHandler_`, `SCContentFilter.alloc().initWithDisplay_
   excludingWindows_`, `SCStreamConfiguration.setWidth_/setHeight_/setShowsCursor_`,
   `SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_`. Completion
   blocks are awaited with a `threading.Event` (2 s timeout) from the worker thread; assumed SCK
   needs no main run loop. A CLI process might need CoreGraphics initialised first (I call
   `CGMainDisplayID()` before SCK in `main_display()`).
10. **SCK output size**: assumed setting config width/height in pixels gives an image of exactly
    that size; I read the actual `CGImageGetWidth/Height` anyway.
11. **ImageIO from `Quartz`**: `CGImageDestinationCreateWithData(NSMutableData, "public.png", 1,
    None)` and `bytes(NSMutableData)`; `bytes(CGDataProviderCopyData(...))`.
12. **Legacy capture**: `CGDisplayCreateImage` / `CGWindowListCreateImage` are obsoleted in the
    macOS 15 SDK; PyObjC may not export them or they may log a warning. Only used if SCK fails.
13. **Event tap callback signature** `(proxy, type, event, refcon) -> event`, tap-disabled types
    arriving as 0xFFFFFFFE/0xFFFFFFFF (masked to 32 bits), `CFMachPortCreateRunLoopSource` etc.
    imported from `CoreFoundation`. Listen-only taps need Input Monitoring on 10.15+.
14. **App activation on macOS 14+** is cooperative; `activateWithOptions_` from a background
    process may be refused, hence the `open -a` fallback. `launchApplication_` is deprecated
    but still present.
15. **Context menus** are found as `AXMenu` children of the application element; menu-bar menus
    (opened from the menu bar) hang off `AXMenuBarItem`s and are **not** read (the menu bar is
    not part of the snapshot).
16. Huge `AXTextArea` values are copied in full over IPC before truncation (slow for very long
    documents).

## Questions for owner (defaults chosen)

1. **`type "x" into #e2` semantics**: append at the caret (default `type_mode="keys"`, like the
   fake platform) or replace the field (`set_value`, faster)? Default: keys.
2. **Non-US keyboard layouts**: KEY combos use US-ANSI physical key codes, so `cmd+z` on German
   QWERTZ presses the key labelled Y. Fix = build the char -> key code map at runtime with
   `TISCopyCurrentKeyboardLayoutInputSource` + `UCKeyTranslate`. Default: US positions; TYPE is
   unaffected.
3. **`AXRadioButton` role**: mapped to `checkbox` (no `radio` in the core list). Add `radio`?
4. **Menu bar**: include the app's menu bar (`File`, `Edit`, ...) in snapshots? It costs ~10-20
   elements per read but lets the planner use menus without shortcuts. Default: no.
5. **Cursor in frames**: hidden (`showsCursor=False`) so it doesn't trigger change detection.
   The pointer model may want it. Default: hidden.
6. **Chrome / Safari full trees**: Chrome needs `AXEnhancedUserInterface=true` for a full web
   tree, which has side effects (breaks window animations and some window managers). Default:
   only Electron's `AXManualAccessibility` is set.

## Requests for the lead (files outside my folders)

- `securetextfield` is a new normalised role value; please note it in the `UIElement.role`
  comment in `tezdive/core/types.py` and `docs/CONTRACT_CHANGES.md` (I changed nothing in core).
- Nothing in the repo skips `@pytest.mark.macos` tests by default; I added
  `tests/platforms/macos/conftest.py` for mine. A root `tests/conftest.py` doing the same for
  `macos`/`xvfb`/`network` would cover every workstream.
- The macOS CI job runs `pytest` (live tests are skipped there by my conftest). Adding
  `pytest tests/platforms/macos -k constants` is not possible without permissions, but
  `python -c "import Quartz, ApplicationServices, ScreenCaptureKit"` plus
  `pytest -m macos -k constants_match_quartz` (needs no permissions) would catch wrong
  constants on CI.

## Decisions (lead, 2026-12-15)

1. `type ... into` **appends at the cursor** (keystrokes). The planner prompt says to send `key cmd+a` first to replace a field's contents.
2. Shortcuts use **US key positions** for now. Follow-up ticket: layout-aware letters via `UCKeyTranslate` for non-US layouts.
3. Radio buttons get their own role, **`radio`** (added to core and the role maps).
4. Menu bar **not included** in snapshots for now (keeps them small); follow-up: add top-level menu titles only.
5. Cursor **hidden** in frames; the Dexter server takes the cursor position separately.
6. `AXEnhancedUserInterface` stays **off**. Follow-up (needed for browser tasks): set `AXManualAccessibility = true` on Chromium/Electron apps, which exposes the web tree without the window-animation side effects.
7. Requests done: `securetextfield`/`radio` recorded in core + CONTRACT_CHANGES; root `tests/conftest.py` gates `network` tests; macOS CI runs the Quartz constants check.

## Chromium browsers need AXEnhancedUserInterface (2026-12-15, reverses decision 6)

First real-voice run: asked to write an email in Gmail in Chrome, the planner said "the page
contents aren't visible to me" and typed into the wrong fields by coordinates. Measured on the
Gmail tab: 85 elements and no `AXWebArea` by default; 5,742 elements with three web areas a few
seconds after `AXEnhancedUserInterface = true` (the call returns -25208 "not implemented" and
works anyway; `AXManualAccessibility` returns -25205 and does nothing in Chrome). `AXSource` now
sets it for Chromium-family browsers, at start-up for those already running, because building
the tree takes a few seconds. With it, `tezdive observe` on Gmail lists Compose, Search mail,
links and message rows. The window-manager side effect noted in decision 6 is accepted for
browsers; `AXSource(enable_browser_ax=False)` turns it off.

