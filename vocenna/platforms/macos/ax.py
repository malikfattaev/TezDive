"""macOS accessibility glue: implements tree.TreeSource over AXUIElementRefs.

The decisions (what to keep, ids, roles) live in tree.py / roles.py and are tested; this file
only reads attributes.

PyObjC conventions relied on:
- Out-parameters are passed as None and returned: `err, value = AXUIElementCopyAttributeValue(el,
  "AXRole", None)`.
- AXUIElementRef proxies compare equal (CFEqual) and hash consistently (CFHash) across reads, so
  the ref itself is the registry key.
"""

from __future__ import annotations

import contextlib
from collections.abc import Hashable
from typing import Any

from . import constants as C
from .tree import RawNode

# Read in one IPC with AXUIElementCopyMultipleAttributeValues. Order matters (indexes below).
ATTRS = (
    "AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXHelp",
    "AXPlaceholderValue", "AXEnabled", "AXFocused", "AXPosition", "AXSize", "AXChildren",
)
_I = {a: i for i, a in enumerate(ATTRS)}
# Containers whose AXChildren can be huge; prefer what is visible.
_BIG_CONTAINERS = frozenset({"AXTable", "AXOutline", "AXList", "AXBrowser", "AXGrid"})
_BIG_CHILD_COUNT = 50


# Apple's iWork apps leave the slide, page or sheet itself out of the tree until an assistive app
# asks (measured: Keynote 47 -> 64 elements, and only then are the slide titles there; Pages only
# then has the page text). Browsers do the same with the web page: macOS says which programs those are.
_IWORK = frozenset({
    "com.apple.iWork.Keynote", "com.apple.iWork.Pages", "com.apple.iWork.Numbers",
    "com.apple.Keynote", "com.apple.Pages", "com.apple.Numbers",
})


def asks_first(running: Any, web: tuple[str, ...]) -> bool:
    """This program tells what it shows only when asked: a browser (`web`: their names) or iWork."""
    url = running.bundleURL()
    file = str(url.lastPathComponent() or "").removesuffix(".app") if url is not None else ""
    return file in web or str(running.bundleIdentifier() or "") in _IWORK


class AXSource:
    """TreeSource over the live accessibility API (blocking: call from a worker thread)."""

    def __init__(self, *, messaging_timeout_s: float = 0.25, enable_electron_ax: bool = True,
                 include_context_menus: bool = True, enable_browser_ax: bool = True,
                 include_menu_bar: bool = True) -> None:
        self.messaging_timeout_s = messaging_timeout_s
        self.enable_electron_ax = enable_electron_ax
        self.enable_browser_ax = enable_browser_ax
        self.include_menu_bar = include_menu_bar
        self.include_context_menus = include_context_menus
        self._hs: Any = None  # ApplicationServices module
        self._system: Any = None
        self._apps: dict[int, Any] = {}
        self._ax_value_type_id: int | None = None

    # ------------------------------------------------------------ helpers
    def _mod(self) -> Any:
        if self._hs is None:
            import ApplicationServices as hs

            self._hs = hs
            self._system = hs.AXUIElementCreateSystemWide()
            if self.messaging_timeout_s:
                # On the system-wide element this sets the global timeout for our process.
                hs.AXUIElementSetMessagingTimeout(self._system, float(self.messaging_timeout_s))
        return self._hs

    def warm(self) -> None:
        """Import PyObjC and set the messaging timeout now, not on the first read. Also ask the
        browsers that are already running for their page contents: they need a few seconds to
        build them, so it is done before the first request rather than during it."""
        self._mod()
        if self.enable_browser_ax:
            with contextlib.suppress(Exception):  # an optimisation only
                from AppKit import NSWorkspace

                from .input import browsers

                web = browsers()
                for running in NSWorkspace.sharedWorkspace().runningApplications():
                    if asks_first(running, web):
                        self._app_element(int(running.processIdentifier()))

    @staticmethod
    def _asks_first(pid: int) -> bool:
        try:
            from AppKit import NSRunningApplication

            from .input import browsers

            running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            return running is not None and asks_first(running, browsers())
        except Exception:  # noqa: BLE001
            return False

    def _copy(self, el: Any, attr: str) -> Any:
        err, value = self._mod().AXUIElementCopyAttributeValue(el, attr, None)
        return value if err == C.kAXErrorSuccess else None

    def _app_element(self, pid: int) -> Any:
        app = self._apps.get(pid)
        if app is None:
            hs = self._mod()
            app = hs.AXUIElementCreateApplication(pid)
            if self.enable_electron_ax:
                # Electron/Chromium apps only build their AX tree when asked. Harmless elsewhere.
                hs.AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)
            if self.enable_browser_ax and self._asks_first(pid):
                # Verified on a Mac (Chrome, a Gmail tab): without this the window has 85
                # elements and no web page at all; with it, 5,742 after a few seconds. The call
                # reports "not implemented" and works anyway. Known cost: some window managers
                # misplace a browser window while it is set.
                hs.AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface", True)
            if len(self._apps) > 32:
                self._apps.clear()
            self._apps[pid] = app
        return app

    def _is_ax_value(self, v: Any) -> bool:
        if v is None:
            return False
        try:
            from CoreFoundation import CFGetTypeID

            if self._ax_value_type_id is None:
                self._ax_value_type_id = int(self._mod().AXValueGetTypeID())
            return int(CFGetTypeID(v)) == self._ax_value_type_id
        except Exception:  # noqa: BLE001 - not a CF object (str, number, list)
            return type(v).__name__.startswith("AXValue")

    def _is_error(self, v: Any) -> bool:
        return self._is_ax_value(v) and self._mod().AXValueGetType(v) == C.kAXValueAXErrorType

    def _point(self, v: Any) -> tuple[float, float] | None:
        if not self._is_ax_value(v):
            return None
        ok, p = self._mod().AXValueGetValue(v, C.kAXValueCGPointType, None)
        return (float(p.x), float(p.y)) if ok else None

    def _size(self, v: Any) -> tuple[float, float] | None:
        if not self._is_ax_value(v):
            return None
        ok, s = self._mod().AXValueGetValue(v, C.kAXValueCGSizeType, None)
        return (float(s.width), float(s.height)) if ok else None

    # ------------------------------------------------------------ TreeSource
    def frontmost(self) -> tuple[int, str] | None:
        """(pid, name) of the frontmost app.

        Verified on a Mac (2026-12-15): the two obvious sources are both unreliable from a
        Python process with no main run loop. NSWorkspace.frontmostApplication() never updates
        after the process starts, and the system-wide AXFocusedApplication often fails with
        kAXErrorCannotComplete. So the window server is asked first: the owner of the topmost
        normal window is the app the user is looking at, and the answer is always fresh.
        """
        front = self._front_window_owner()
        if front is not None:
            return front
        hs = self._mod()
        app_el = self._copy(self._system, "AXFocusedApplication")
        if app_el is not None:
            err, p = hs.AXUIElementGetPid(app_el, None)
            if err == C.kAXErrorSuccess:
                return int(p), self._app_name(int(p))
        from AppKit import NSWorkspace

        app = NSWorkspace.sharedWorkspace().frontmostApplication()  # last resort: may be stale
        if app is None:
            return None
        return int(app.processIdentifier()), str(app.localizedName() or "")

    def keyboard_owner(self) -> int | None:
        """The program that gets what is typed. Mostly that of the front window, but a program whose last
        window was minimised or closed keeps the keyboard (26 Dec: a message went to a minimised browser)."""
        import ctypes

        lib = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        psn, pid = (ctypes.c_uint32 * 2)(), ctypes.c_int32(0)
        # (NSWorkspace stands still in a process with no run loop; the window server's answer is always fresh)
        ok = lib.GetFrontProcess(psn) == 0 and lib.GetProcessPID(psn, ctypes.byref(pid)) == 0
        return pid.value if ok and pid.value > 0 else None

    def shows_something(self, pid: int) -> bool:
        """It has a window or a panel on the screen, on any level."""
        import Quartz

        return any(w.get("kCGWindowOwnerPID") == pid and w["kCGWindowBounds"]["Height"] >= 40 for w in
                   Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or ())

    def activate(self, pid: int) -> None:
        from AppKit import NSRunningApplication

        self._mod().AXUIElementSetAttributeValue(self._app_element(pid), "AXFrontmost", True)
        running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if running is not None:
            running.activateWithOptions_(2)

    @staticmethod
    def _app_name(pid: int) -> str:
        from AppKit import NSRunningApplication

        running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        return str(running.localizedName() or "") if running is not None else ""

    def _front_window_owner(self) -> tuple[int, str] | None:
        """Owner of the topmost on-screen window in the normal layer (front to back order).
        Needs no permission: only window titles are gated by Screen Recording."""
        try:
            import Quartz

            windows = Quartz.CGWindowListCopyWindowInfo(
                Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                Quartz.kCGNullWindowID,
            )
        except Exception:  # noqa: BLE001 - fall back to the accessibility API
            return None
        for w in windows or []:
            if w.get("kCGWindowLayer") != 0 or not w.get("kCGWindowAlpha", 1):
                continue
            bounds = w.get("kCGWindowBounds") or {}
            if bounds.get("Width", 0) < 40 or bounds.get("Height", 0) < 40:
                continue  # helper slivers some apps keep on screen
            pid = w.get("kCGWindowOwnerPID")
            if pid is None:
                continue
            return int(pid), str(w.get("kCGWindowOwnerName") or "") or self._app_name(int(pid))
        return None

    def window_root(self, pid: int) -> Any | None:
        app = self._app_element(pid)
        # One read of the app's real keyboard focus per snapshot. Some apps report AXFocused=True
        # on many elements at once (Finder sets it on every sidebar cell), so read() trusts this
        # element over each node's own AXFocused when it is available.
        self._focused_el = self._copy(app, "AXFocusedUIElement")
        for attr in ("AXFocusedWindow", "AXMainWindow"):
            w = self._copy(app, attr)
            if w is not None:
                return w
        windows = self._copy(app, "AXWindows")
        return windows[0] if windows else None

    def extra_roots(self, pid: int) -> list[Any]:
        """Open context menus are children of the application element, not of the window. The
        menu bar is added too (see read(): its titles always, a menu's items only while open)."""
        if not self.include_context_menus:
            return []
        app = self._app_element(pid)
        kids = self._copy(app, "AXChildren") or []
        roots = [k for k in kids if self._copy(k, "AXRole") == "AXMenu"]
        if self.include_menu_bar:
            bar = self._copy(app, "AXMenuBar")
            if bar is not None:
                roots.append(bar)
        return roots

    def key(self, node: Any) -> Hashable:
        return node

    def read(self, node: Any) -> RawNode:
        hs = self._mod()
        err, vals = hs.AXUIElementCopyMultipleAttributeValues(node, list(ATTRS), 0, None)
        if err == C.kAXErrorInvalidUIElement:
            return RawNode(key=node, valid=False)
        if err != C.kAXErrorSuccess or vals is None:
            vals = [self._copy(node, a) for a in ATTRS]
        vals = [None if self._is_error(v) else v for v in vals]

        def s(attr: str) -> str:
            v = vals[_I[attr]]
            return str(v) if isinstance(v, str) else ""

        role = s("AXRole")
        children = list(vals[_I["AXChildren"]] or [])
        if role == "AXMenuBarItem":
            # A closed menu still lists every item it has (hundreds across the bar). Show the
            # titles (File, Edit, Format...) always, and a menu's items only while it is open,
            # which is when the planner or the user has clicked its title.
            if not self._copy(node, "AXSelected"):
                children = []
            if s("AXTitle") == "Apple":
                return RawNode(key=node, valid=False)  # the  menu: shut down, log out... not ours
        if role in _BIG_CONTAINERS and len(children) > _BIG_CHILD_COUNT:
            for attr in ("AXVisibleRows", "AXVisibleChildren"):
                visible = self._copy(node, attr)
                if visible:
                    children = list(visible)
                    break
        enabled = vals[_I["AXEnabled"]]
        value = vals[_I["AXValue"]]
        if not isinstance(value, (str, int, float, bool)):  # element refs, AXValue ranges, ...
            value = None
        return RawNode(
            key=node, role=role, subrole=s("AXSubrole"), title=s("AXTitle"),
            description=s("AXDescription"), value=value, help=s("AXHelp"),
            placeholder=s("AXPlaceholderValue"),
            enabled=True if enabled is None else bool(enabled),
            focused=self._is_focused(node, vals[_I["AXFocused"]]),
            position=self._point(vals[_I["AXPosition"]]), size=self._size(vals[_I["AXSize"]]),
            children=children,
        )

    def _is_focused(self, node: Any, flag: Any) -> bool:
        focused_el = getattr(self, "_focused_el", None)
        if focused_el is not None:
            return bool(node == focused_el)  # PyObjC compares AXUIElementRefs with CFEqual
        return bool(flag)

    def actions(self, node: Any) -> list[str]:
        err, names = self._mod().AXUIElementCopyActionNames(node, None)
        return [str(n) for n in names] if err == C.kAXErrorSuccess and names else []

    def element_at(self, x: float, y: float) -> Any | None:
        hs = self._mod()
        err, el = hs.AXUIElementCopyElementAtPosition(self._system, float(x), float(y), None)
        return el if err == C.kAXErrorSuccess else None

    def parent(self, node: Any) -> Any | None:
        return self._copy(node, "AXParent")

    # ------------------------------------------------------------ actions on elements
    def list_windows(self) -> list[dict[str, Any]]:
        """Normal windows on screen, front first: number, pid, app, title, (x, y, w, h)."""
        try:
            import Quartz

            infos = Quartz.CGWindowListCopyWindowInfo(
                Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                Quartz.kCGNullWindowID)
        except Exception:  # noqa: BLE001
            return []
        out = []
        for w in infos or []:
            b = w.get("kCGWindowBounds") or {}
            if w.get("kCGWindowLayer") != 0 or not w.get("kCGWindowAlpha", 1) \
                    or b.get("Width", 0) < 120 or b.get("Height", 0) < 80:
                continue
            out.append({"number": int(w.get("kCGWindowNumber", 0)), "pid": int(w.get("kCGWindowOwnerPID", 0)),
                        "app": str(w.get("kCGWindowOwnerName") or ""), "title": str(w.get("kCGWindowName") or ""),
                        "bounds": (float(b["X"]), float(b["Y"]), float(b["Width"]), float(b["Height"]))})
        return out

    def running_apps(self) -> list[str]:
        """Programs with a Dock icon, also those whose windows are minimised or hidden."""
        import Quartz
        from AppKit import NSRunningApplication

        # (NSWorkspace's own list stands still in a process with no run loop; the window list does not)
        pids = {int(w["kCGWindowOwnerPID"]) for w in
                Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID) or ()}
        apps = map(NSRunningApplication.runningApplicationWithProcessIdentifier_, sorted(pids))
        return [str(a.localizedName()) for a in apps if a is not None and a.activationPolicy() == 0]

    @staticmethod
    def _window_number(node: Any) -> int:
        """The window server's number for an accessibility window (0 when it cannot be had).
        The call is not in the public headers, but every window manager relies on it."""
        try:
            import ctypes

            import objc

            lib = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            fn = lib._AXUIElementGetWindow
            fn.argtypes, fn.restype = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int32
            out = ctypes.c_uint32(0)
            return int(out.value) if fn(objc.pyobjc_id(node), ctypes.byref(out)) == 0 else 0
        except Exception:  # noqa: BLE001
            return 0

    def window_node(self, info: dict[str, Any]) -> Any | None:
        """The accessibility element of a window from list_windows()."""
        near = []
        for node in self._copy(self._app_element(info["pid"]), "AXWindows") or []:
            number = self._window_number(node)
            if number:
                if number == info["number"]:
                    return node
                continue
            # no number to go by: match the frame, and the title when windows lie on each other
            pos, size = self._point(self._copy(node, "AXPosition")), self._size(self._copy(node, "AXSize"))
            if pos and size and all(abs(a - b) <= 3 for a, b in zip((*pos, *size), info["bounds"], strict=True)):
                near.append(node)
        same = [n for n in near if str(self._copy(n, "AXTitle") or "").startswith(info["title"][:40])]
        return (same or near or [None])[0]

    def raise_window(self, node: Any) -> bool:
        hs = self._mod()
        ok = hs.AXUIElementPerformAction(node, "AXRaise") == C.kAXErrorSuccess
        hs.AXUIElementSetAttributeValue(node, "AXMain", True)
        return ok

    def close_window(self, node: Any) -> tuple[bool, str]:
        button = self._copy(node, "AXCloseButton")
        ok = button is not None and self.press(button)
        return ok, "" if ok else "that window has no close button"

    def place_window(self, pid: int, rect: tuple[float, float, float, float] | None,
                     node: Any = None) -> tuple[bool, str]:
        """Move and resize the app's front window (screen points, top-left origin), or minimise
        it when `rect` is None. Instant, where dragging a window by mouse takes a planner turn
        per try and cannot resize it."""
        hs = self._mod()
        win = node if node is not None else self.window_root(pid)
        if win is None:
            return False, "that app has no window"
        if rect is None:
            ok = hs.AXUIElementSetAttributeValue(win, "AXMinimized", True) == C.kAXErrorSuccess
            return ok, "" if ok else "that window cannot be minimised"
        x, y, w, h = rect
        size = hs.AXValueCreate(hs.kAXValueCGSizeType, (w, h))
        pos = hs.AXValueCreate(hs.kAXValueCGPointType, (x, y))
        # size, place, size: a window first shrunk fits where it is going, and one that came
        # from another display is only allowed its full size once it has arrived
        # An app asked for its full tree (Chrome) glides into place over half a second, and the
        # next command would find the window half way. Without that flag it simply moves.
        app = self._app_element(pid)
        rich = bool(self._copy(app, "AXEnhancedUserInterface"))
        if rich:
            hs.AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface", False)
        try:
            hs.AXUIElementSetAttributeValue(win, "AXSize", size)
            moved = hs.AXUIElementSetAttributeValue(win, "AXPosition", pos) == C.kAXErrorSuccess
            hs.AXUIElementSetAttributeValue(win, "AXSize", size)
        finally:
            if rich:
                hs.AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface", True)
        return moved, "" if moved else "that window cannot be moved"

    def press(self, node: Any) -> bool:
        return self._mod().AXUIElementPerformAction(node, "AXPress") == C.kAXErrorSuccess

    def scroll_to(self, node: Any) -> bool:
        return self._mod().AXUIElementPerformAction(node, "AXScrollToVisible") == C.kAXErrorSuccess

    def set_focused(self, node: Any) -> bool:
        return self._mod().AXUIElementSetAttributeValue(node, "AXFocused", True) == C.kAXErrorSuccess

    def set_value(self, node: Any, text: str) -> bool:
        return self._mod().AXUIElementSetAttributeValue(node, "AXValue", text) == C.kAXErrorSuccess

    def is_focused(self, node: Any) -> bool:
        return bool(self._copy(node, "AXFocused"))
