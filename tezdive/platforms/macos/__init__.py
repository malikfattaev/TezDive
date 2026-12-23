"""macOS backend: accessibility reader, CGEvent input, ScreenCaptureKit capture.

Importing this package never imports PyObjC; that happens lazily when a MacPlatform first
touches the OS. The PyObjC glue (ax.py, input.py, capture.py, tap.py, permissions.py) was
written in a Linux sandbox and has NOT been run on a Mac yet: see docs/notes/macos.md.

    from tezdive.platforms.macos import MacPlatform
    platform = MacPlatform()
    await platform.start()          # raises PermissionError naming what to enable
    snap = await platform.read_tree()
"""

from .platform import MacPlatform

__all__ = ["MacPlatform"]
