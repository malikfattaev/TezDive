"""macOS backend: accessibility reader, CGEvent input, ScreenCaptureKit capture.

Importing this package never imports PyObjC; that happens lazily when a MacPlatform first
touches the OS.

    from vocenna.platforms.macos import MacPlatform
    platform = MacPlatform()
    await platform.start()          # raises PermissionError naming what to enable
    snap = await platform.read_tree()
"""

from .platform import MacPlatform

__all__ = ["MacPlatform"]
