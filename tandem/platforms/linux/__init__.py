"""Linux X11 backend: XTEST input, mss capture, X-window / AT-SPI tree, RECORD input watch.

Importing this package needs no optional dependency; python-xlib, mss and Pillow are
loaded when a LinuxPlatform connects. See docs/notes/linux.md.
"""

from .platform import LinuxPlatform

__all__ = ["LinuxPlatform"]
