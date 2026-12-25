"""The Mac's volume, and whatever is playing on it (a video in a browser, music): both without
touching a window. Function keys do neither when a program presses them: F11 shows the desktop."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import time

from ...core.types import now_ms

_MEDIA = "/System/Library/PrivateFrameworks/MediaRemote.framework/MediaRemote"
_LEVEL = "output volume of (get volume settings)"
_TAKES_MS = 600  # how long a device may take to show its new volume
# Not a switch between the two: "pause" said twice stays a pause.
_STOPS_MS = 300  # how long a player may take to fall silent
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


def _numbers(thing: int, what: bytes) -> list[int]:
    """A property of Core Audio (its four letters)."""
    lib = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    address = (ctypes.c_uint32 * 3)(int.from_bytes(what, "big"), int.from_bytes(b"glob", "big"), 0)
    size = ctypes.c_uint32(0)
    if lib.AudioObjectGetPropertyDataSize(thing, address, 0, None, ctypes.byref(size)):
        return []
    found = (ctypes.c_uint32 * (size.value // 4))()
    return [] if lib.AudioObjectGetPropertyData(thing, address, 0, None, ctypes.byref(size), found) else list(found)


def playing() -> set[int]:
    """The programs whose sound is heard now, but for this one."""
    return {pid for p in _numbers(1, b"prs#") if any(_numbers(p, b"piro")) for pid in _numbers(p, b"ppid")} - {os.getpid()}


def playback(command: str) -> tuple[bool, str]:
    """The system says yes to it also when no player listens, so a pause is certain only when a sound has stopped.
    It proves nothing when it has not: a browser goes on playing silence for a while (26 Dec). Then it is said."""
    before = playing() if command == "pause" else set()
    ok, why = _send(command)
    until = now_ms() + _STOPS_MS
    while ok and before and before <= playing():
        if now_ms() > until:
            return True, "not seen to stop: only if it still plays, press pause in the player itself"
        time.sleep(0.04)
    return ok, why


def _send(command: str) -> tuple[bool, str]:
    send = ctypes.CDLL(_MEDIA).MRMediaRemoteSendCommand
    send.argtypes, send.restype = [ctypes.c_int, ctypes.c_void_p], ctypes.c_bool
    return (True, "") if send(PLAYBACK[command], None) else (False, "nothing on this Mac takes that")
