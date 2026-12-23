"""The Mac's volume, and whatever is playing on it (a video in a browser, music): both without
touching a window. Function keys do neither when a program presses them: F11 shows the desktop."""

from __future__ import annotations

import ctypes
import subprocess

_MEDIA = "/System/Library/PrivateFrameworks/MediaRemote.framework/MediaRemote"
# Not a switch between the two: "pause" said twice stays a pause.
PLAYBACK = {"play": 0, "pause": 1, "next": 4, "previous": 5}


def volume_script(direction: str, amount: int) -> str:
    """AppleScript that sets the volume and returns it."""
    if direction in ("mute", "unmute"):
        change = f"set volume output muted {str(direction == 'mute').lower()}"
    else:
        level = {"up": f"(output volume of (get volume settings)) + {amount}",
                 "down": f"(output volume of (get volume settings)) - {amount}"}.get(direction, str(amount))
        change = f"set volume output volume ({level}) without output muted"
    return f"{change}\noutput volume of (get volume settings)"


def set_volume(direction: str, amount: int) -> tuple[bool, str]:
    done = subprocess.run(["/usr/bin/osascript", "-e", volume_script(direction, amount)],
                          check=False, capture_output=True, text=True, timeout=5)
    if done.returncode != 0 or not done.stdout.strip().isdigit():
        return False, "the sound device in use has no volume of its own; use the player's own control"
    return True, ""


def playback(command: str) -> tuple[bool, str]:
    send = ctypes.CDLL(_MEDIA).MRMediaRemoteSendCommand
    send.argtypes, send.restype = [ctypes.c_int, ctypes.c_void_p], ctypes.c_bool
    return (True, "") if send(PLAYBACK[command], None) else (False, "nothing on this Mac takes that")
