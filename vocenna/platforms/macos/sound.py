"""The Mac's volume, and whatever is playing on it (a video in a browser, music): both without
touching a window. Function keys do neither when a program presses them: F11 shows the desktop."""

from __future__ import annotations

import ctypes
import re
import subprocess

from ...core.types import now_ms

_MEDIA = "/System/Library/PrivateFrameworks/MediaRemote.framework/MediaRemote"
_LEVEL = "output volume of (get volume settings)"
_TAKES_MS = 600  # how long a device may take to show its new volume
# Not a switch between the two: "pause" said twice stays a pause.
PLAYBACK = {"play": 0, "pause": 1, "next": 4, "previous": 5}


def volume_script(direction: str, amount: int) -> str:
    """AppleScript that sets the volume and returns what it was and what it was to become."""
    was = "set was to output volume of (get volume settings)\n"
    if direction in ("mute", "unmute"):
        return f"{was}set volume output muted {str(direction == 'mute').lower()}\n(was as text) & \" \" & was"
    level = {"up": f"was + {amount}", "down": f"was - {amount}"}.get(direction, str(amount))
    return f"{was}set want to {level}\nset volume output volume want without output muted\n(was as text) & \" \" & want"


def _ask(script: str) -> str:
    done = subprocess.run(["/usr/bin/osascript", "-e", script], check=False, capture_output=True, text=True, timeout=5)
    return done.stdout.strip() if done.returncode == 0 else ""


def set_volume(direction: str, amount: int) -> tuple[bool, str]:
    told = re.fullmatch(r"(\d+) (-?\d+)", _ask(volume_script(direction, amount)))
    if told is None:
        return False, "the sound device in use has no volume of its own; use the player's own control"
    was, want = int(told.group(1)), min(100, max(0, int(told.group(2))))
    until = now_ms() + _TAKES_MS
    while was != want and _ask(_LEVEL) == str(was):  # headphones that are not worn say yes and stay as they were
        if now_ms() > until:
            return False, "the sound device in use did not take it: its volume is as it was"
    return True, ""


def playback(command: str) -> tuple[bool, str]:
    send = ctypes.CDLL(_MEDIA).MRMediaRemoteSendCommand
    send.argtypes, send.restype = [ctypes.c_int, ctypes.c_void_p], ctypes.c_bool
    return (True, "") if send(PLAYBACK[command], None) else (False, "nothing on this Mac takes that")
