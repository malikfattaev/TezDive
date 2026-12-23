# Overlay, third version (Coral): what is built

Design: `docs/design/overlay-v3.md` section 0 (A in Coral) with the behaviour of `overlay-v2.md`.
Pictures of every state, light and dark: `python -m tezdive.overlay.mac_look DIR [STATE ...]`.

## Where things are

| File | What |
| --- | --- |
| `tezdive/overlay/coral.py` | colours, sizes, the capsule's words and every card, worked out from the overlay messages (pure, tested) |
| `tezdive/overlay/place.py` | menu-bar room (split, one piece, middle, float, drop), card homes, the blocked test, the sticky home, the ring and its label (pure, tested) |
| `tezdive/overlay/strip.py` | the model: adds the `Countdown` event (above everything else) and the history of exchanges |
| `tezdive/overlay/bridge.py` | sends `{"t": "history"}`; points at a countdown's button once; the capsule's stop button publishes `StopRequested("overlay")`; countdown buttons come back as `StripClicked` go_now / cancel / resume with ref = the task id |
| `tezdive/overlay/mac_room.py` | menu-bar room and the front window, read in a background thread, cached; 0.05 s Accessibility timeout per app; apps that time out are tried again up to 5 passes |
| `tezdive/overlay/mac_draw.py` | text, the two pointers, the orb, glass, buttons, non-activating panels |
| `tezdive/overlay/mac_app.py` | the helper: capsule and cards as small glass windows, pointer/outline/ring in a window over everything, drawings and the canvas in a window recordings capture |

## Decisions (overlay engineer, 16 Dec)

- The countdown label's title comes from `Countdown.what`: its first word picks the verb
  ("Send" -> "Sending", "Pay" -> "Paying", ...), a second line after a newline is the detail. Nothing
  is cut. A first word that is not known keeps `what` as it is, with "Go Now".
- Paused shows three buttons: Resume (quiet), Cancel, the main button. The design shows two; the
  lead's brief asked for resume as well.
- The capsule shows a stop button while working, for a long answer and for a question (as the
  boards do); not for short answers, listening, stopped or off.
- Long-answer card is 420 wide and the question 400, as the Coral boards (the text of v3 section D
  said 360 / 340).
- Drawings: default colour coral; strokes on a white halo; text tags and name tags are glass
  capsules with a dot in the drawing's colour.

## Not tested, or only partly

- Real blur behind the glass is an `NSVisualEffectView` under the tint; only seen in a short run in
  dark mode (photographs of our own windows only). The pictures from `mac_look` show the tint alone,
  and no shadows (`renderInContext` leaves them out).
- Not run with a real `Countdown` from the safety gate (team/fixes has not published it yet).
- Hover-through, Esc, the history after a rest, the drop folding and the stop button were not
  driven by a real mouse or keyboard (no input may be sent on the owner's Mac).
- Recordings: the drawings window is capturable and the rest are `NSWindowSharingNone`; not checked
  with a real screen recording.
- Faces as blockers use the name tags' targets; the focused text field (v2 blocker d) is not read.
- Increase Contrast and Reduce Transparency are wired to the tokens but not photographed.
