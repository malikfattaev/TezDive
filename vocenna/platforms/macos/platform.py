"""MacPlatform: the macOS backend (input, accessibility, capture).

This file only orchestrates and is unit-tested with injected fakes; ax.py, input.py, capture.py,
tap.py and permissions.py talk to the OS through PyObjC.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import threading
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from ...core.platform import Platform, UserInputEvent, place_of, search_snapshot
from ...core.protocol import WINDOW_PLACES
from ...core.types import (
    Action,
    ActionKind,
    ActionResult,
    AXSnapshot,
    Frame,
    Point,
    Rect,
    WindowInfo,
    now_ms,
)
from ...safety.guard import DENIED_APPS
from . import constants as C
from .actions import (
    PRESSABLE_ROLES,
    TYPE_MODES,
    TargetError,
    can_set_value,
    classify_open,
    element_for,
    resolve_point,
    scroll_area,
    scroll_deltas,
)
from .eventfilter import InputEventMapper, MoveThrottle, OwnEventFilter
from .frames import DEFAULT_PIXEL_THRESHOLD, THUMB_SIZE, FrameGate
from .keymap import combo_to_keystroke
from .permissions import check_permissions, permission_error_message
from .sound import playback, set_volume
from .tree import ElementRegistry, find_element_id, read_snapshot

_CORE_KINDS = {ActionKind.POINT, ActionKind.SAY, ActionKind.ASK, ActionKind.DONE, ActionKind.WAIT}


_ADDRESS = re.compile(r"^(?:https?://)?(?P<host>(?:[a-z0-9-]+\.)+[a-z]{2,})(?::\d+)?(?:/(?P<path>[a-z]+))?", re.IGNORECASE)
_TITLES = {"mail.google.com": "gmail", "x.com": " / x"}  # pages whose title does not name the site
_NOT_A_NAME = {"www", "com", "org", "net", "gov", "edu", "co", "in", "uk", "io", "app", "dev", "ai"}


def find_window(wins: list[dict[str, Any]], want: str, web: tuple[str, ...] | None = None) -> dict[str, Any] | None:
    """The window (front first) that shows `want`: an app's name, words of a title, or a page's
    address. A window only tells its title, so an address is looked for by the site's name:
    "https://maps.google.com" is the browser window titled "Google Maps". `web`: the programs that
    show pages (default: those macOS lists)."""
    from .input import browsers

    q = want.strip().casefold()
    if not q:
        return None
    for w in wins:
        if w["app"].casefold() == q:
            return w
    wins = [w for w in wins if w["title"] and w["app"].strip("\u200e ").lower() not in DENIED_APPS]
    address = _ADDRESS.match(q)
    if address is None:
        return next((w for w in wins if q in w["title"].casefold()), None) if "://" not in q else None
    host = address["host"].removeprefix("www.")
    names = [n for n in host.split(".")[:-1] if n not in _NOT_A_NAME]
    if names == ["google"]:  # every page of theirs has the name: the first word of the path tells them apart
        names.append(address["path"] or "")
    for w in wins:
        if w["app"] not in (browsers() if web is None else web):
            continue
        title = re.sub(rf"\s[-\u2013\u2014]\s{re.escape(w['app'])}.*$", "", w["title"]).casefold()
        if names == ["google", ""]:
            if title.strip() == "google":
                return w
        elif host in title or (_TITLES[host] in title if host in _TITLES else
                               bool(names) and all(len(n) > 2 and n in title.replace(" ", "") for n in names)):
            return w
    return None


def _within(bounds: tuple[float, float, float, float], p: Point) -> bool:
    x, y, w, h = bounds
    return x <= p.x < x + w and y <= p.y < y + h

_PLACE_FROM_TOP = 0.2  # of the window: where a place that was scrolled to is put (page headers cover the edge)
_KEYBOARD_MS = 800  # how long a program may take to get the keyboard
_SCROLLED_MS = 800  # how long a page may take to get there


class MacPlatform(Platform):
    """macOS backend.

    Options:
      type_mode            "keys" (default): TYPE into an element focuses it (AXFocused, else a
                           click) and sends Unicode key events. "set_value": for plain text
                           fields and text without newlines/tabs, set AXValue directly, which
                           REPLACES the field's content (fast; some web/React fields ignore it).
      prefer_ax_press      CLICK on buttons/checkboxes/menu items/tabs/links uses AXPress when the
                           element offers it (works in background); falls back to a mouse click.
      background_keyboard  post KEY/TYPE events to the snapshot's app with CGEventPostToPid
                           instead of the global HID stream (the app needn't be frontmost).
      tree_budget_ms       time budget for one read_tree walk.
      ax_timeout_s         per-call AX messaging timeout (a hung app can't stall us longer).
      require_screen_capture  start() fails without Screen Recording permission.
    The source/driver/capture/opener/tap_factory arguments inject fakes for tests.
    """

    name = "macos"

    def __init__(
        self,
        *,
        type_mode: str = "keys",
        prefer_ax_press: bool = True,
        background_keyboard: bool = False,
        tree_budget_ms: float = 250.0,
        ax_timeout_s: float = 0.25,
        require_screen_capture: bool = True,
        include_context_menus: bool = True,
        enable_electron_ax: bool = True,
        prompt_permissions: bool = True,
        open_timeout_s: float = 5.0,
        thumb_size: tuple[int, int] = THUMB_SIZE,
        pixel_threshold: int = DEFAULT_PIXEL_THRESHOLD,
        marker: int = C.VOCENNA_EVENT_MARKER,
        source: Any = None,
        driver: Any = None,
        capture: Any = None,
        opener: Any = None,
        tap_factory: Callable[[InputEventMapper, Callable[[UserInputEvent], None]], Any] | None = None,
        screen_size: tuple[int, int] | None = None,
        check_permissions_fn: Callable[..., list[str]] | None = None,
    ) -> None:
        if type_mode not in TYPE_MODES:
            raise ValueError(f"type_mode must be one of {TYPE_MODES}")
        self.type_mode = type_mode
        self.prefer_ax_press = prefer_ax_press
        self.background_keyboard = background_keyboard
        self.tree_budget_ms = tree_budget_ms
        self.ax_timeout_s = ax_timeout_s
        self.require_screen_capture = require_screen_capture
        self.include_context_menus = include_context_menus
        self.enable_electron_ax = enable_electron_ax
        self.prompt_permissions = prompt_permissions
        self.open_timeout_s = open_timeout_s
        self.thumb_size = thumb_size
        self.marker = marker

        self.registry = ElementRegistry()
        self._window_ids: dict[int, str] = {}  # window server number -> "w3"
        self._window_infos: dict[str, dict[str, Any]] = {}
        self.own_events = OwnEventFilter(marker)
        self.gate = FrameGate(pixel_threshold)
        self._consumer_gates: dict[str, FrameGate] = {}  # capture_for(): one per reader
        self._pixel_threshold = pixel_threshold
        self._gate_lock = threading.Lock()
        self._source = source
        self._driver = driver
        self._capture = capture
        self._opener = opener
        self._tap_factory = tap_factory
        self._screen = screen_size
        self._check_permissions = check_permissions_fn or check_permissions
        self._tap: Any = None
        self._tap_lock = threading.Lock()
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[UserInputEvent]]] = set()

    # ---------------------------------------------------------------- lazy parts
    @property
    def source(self) -> Any:
        if self._source is None:
            from .ax import AXSource

            self._source = AXSource(messaging_timeout_s=self.ax_timeout_s,
                                    enable_electron_ax=self.enable_electron_ax,
                                    include_context_menus=self.include_context_menus)
        return self._source

    @property
    def driver(self) -> Any:
        if self._driver is None:
            from .input import InputDriver

            self._driver = InputDriver(self.own_events, marker=self.marker)
        return self._driver

    @property
    def capture(self) -> Any:
        if self._capture is None:
            from .capture import MacCapture

            self._capture = MacCapture(self.thumb_size)
        return self._capture

    @property
    def opener(self) -> Any:
        if self._opener is None:
            from .input import AppOpener

            def front_name() -> str:
                f = self.source.frontmost()
                return f[1] if f else ""

            self._opener = AppOpener(front_name)
        return self._opener

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        missing = await asyncio.to_thread(
            self._check_permissions, prompt=self.prompt_permissions,
            need_screen=self.require_screen_capture,
        )
        if missing:
            raise PermissionError(permission_error_message(list(missing)))
        # Import PyObjC and create sources now so the first real action isn't slower.
        await asyncio.to_thread(self._warm)

    def _warm(self) -> None:
        for part in (self.source, self.driver):
            warm = getattr(part, "warm", None)
            if warm is not None:
                warm()

    async def stop(self) -> None:
        await asyncio.to_thread(self._stop_tap)
        self.registry.reset()
        with self._gate_lock:
            self.gate.reset()

    # ---------------------------------------------------------------- perception
    async def read_tree(self, max_elements: int = 400) -> AXSnapshot:
        def read() -> AXSnapshot:
            snap = read_snapshot(self.source, self.registry, max_elements=max_elements,
                                 budget_ms=self.tree_budget_ms, include_extra_roots=self.include_context_menus)
            with contextlib.suppress(Exception):  # an extra: never a reason to have no tree
                snap.windows = self.windows()
                snap.running = self.source.running_apps()
            return snap

        return await asyncio.to_thread(read)

    async def find_text(self, query: str, limit: int = 8) -> list[str]:
        """A deep read of the focused window (thousands of elements, a few seconds at most),
        with its own id registry so the ids the planner is using do not move."""
        return search_snapshot(await asyncio.to_thread(self._read_all, ElementRegistry()), query, limit=limit)

    def _read_all(self, registry: ElementRegistry) -> AXSnapshot:
        return read_snapshot(self.source, registry, max_elements=8000, budget_ms=4000.0,
                             max_visit=60000, include_extra_roots=False, all_of_it=True)

    async def find_faces(self) -> list[Rect]:
        """Faces on the main display, in screen points, left to right (Vision, on this Mac)."""
        from .vision import detect_faces

        def run() -> list[Rect]:
            grab = self.capture.grab(1440)
            if grab.image is None:
                return []
            pt_w = grab.points_width
            pt_h = pt_w * grab.height / max(1, grab.width)
            return [Rect(x * pt_w, y * pt_h, w * pt_w, h * pt_h) for x, y, w, h in detect_faces(grab.image)]

        return await asyncio.to_thread(run)

    def exclude_from_capture(self, pid: int) -> None:
        """Never show this process's windows in captured frames (used for the overlay helper)."""
        exclude = getattr(self.capture, "exclude", None)
        if callable(exclude):
            exclude(pid)

    async def capture_frame(self, max_width: int = 1280, min_change: float = 0.002) -> Frame | None:
        return await asyncio.to_thread(self._capture_sync, max_width, min_change)

    def _capture_sync(self, max_width: int, min_change: float) -> Frame | None:
        with self._gate_lock:  # one capture at a time: the gate compares with the last frame
            grab = self.capture.grab(max_width)
            return self.gate.process(grab, min_change)

    async def capture_for(self, consumer: str, max_width: int = 1280,
                          min_change: float = 0.002) -> Frame | None:
        return await asyncio.to_thread(self._capture_for_sync, consumer, max_width, min_change)

    def _capture_for_sync(self, consumer: str, max_width: int, min_change: float) -> Frame | None:
        with self._gate_lock:
            gate = self._consumer_gates.get(consumer)
            if gate is None:
                gate = self._consumer_gates[consumer] = FrameGate(self._pixel_threshold)
            return gate.process(self.capture.grab(max_width), min_change)

    async def save_screenshot(self, path: str, part: Rect | None = None) -> None:
        """The whole screen, or a part of it, as a PNG, with macOS's own tool, silently (-x: no shutter sound).
        Not run in tests: it would photograph the owner's screen."""
        import os
        import subprocess

        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        box = [f"-R{part.x:.0f},{part.y:.0f},{part.w:.0f},{part.h:.0f}"] if part is not None else []
        done = await asyncio.to_thread(subprocess.run, ["/usr/sbin/screencapture", "-x", *box, "-t", "png", path],
                                       check=False, capture_output=True, text=True, timeout=15)
        if done.returncode != 0 or not os.path.isfile(path):
            raise OSError(done.stderr.strip() or "screencapture saved nothing (is Screen Recording allowed?)")

    def screen_size(self) -> tuple[int, int]:
        if self._screen is None:
            from .capture import main_display

            _did, w, h, _pw, _ph = main_display()
            self._screen = (int(w), int(h))
        return self._screen

    async def element_at(self, point: Point) -> str | None:
        return await asyncio.to_thread(find_element_id, self.source, self.registry, point.x, point.y)

    # ---------------------------------------------------------------- action
    async def perform(self, action: Action, snapshot: AXSnapshot | None = None) -> ActionResult:
        stopped = threading.Event()
        try:
            return await asyncio.to_thread(self._perform_sync, action, snapshot, stopped)
        except asyncio.CancelledError:
            stopped.set()  # (the thread goes on by itself: what is left of the text must not be typed)
            raise

    def _kb_pid(self, snapshot: AXSnapshot | None) -> int | None:
        return snapshot.pid if (self.background_keyboard and snapshot is not None) else None

    def _perform_sync(self, action: Action, snapshot: AXSnapshot | None, stopped: threading.Event) -> ActionResult:
        start = now_ms()

        def result(ok: bool, error: str = "", point: Point | None = None) -> ActionResult:
            return ActionResult(ok, action.id, error, point, start, now_ms())

        k = action.kind
        if k in _CORE_KINDS:
            return result(False, f"{k.value} is handled by the core, not the platform")
        try:
            point: Point | None = None
            if k in (ActionKind.CLICK, ActionKind.DOUBLE_CLICK, ActionKind.RIGHT_CLICK,
                     ActionKind.MOVE):
                el = element_for(action.target, snapshot)
                point = resolve_point(action.target, snapshot)
                if k == ActionKind.CLICK and el is not None and self._try_press(el):
                    return result(True, point=point)
                if k == ActionKind.CLICK:
                    self.driver.click(point)
                elif k == ActionKind.DOUBLE_CLICK:
                    self.driver.click(point, count=2)
                elif k == ActionKind.RIGHT_CLICK:
                    self.driver.click(point, button="right")
                else:
                    self.driver.move(point)
            elif k == ActionKind.DRAG:
                a = resolve_point(action.target, snapshot)
                point = resolve_point(action.to, snapshot)
                self.driver.drag(a, point)
            elif k == ActionKind.SCROLL and action.direction == "to":
                point = self._scroll_to(action, snapshot)
            elif k == ActionKind.SCROLL:
                point, area = scroll_area(action.target, snapshot, self.driver.location(), self.screen_size())
                w1, w2 = scroll_deltas(action.direction or "down", action.amount, area)
                self.driver.scroll(w1, w2, point)
            elif k == ActionKind.TYPE:
                point = self._type(action, snapshot, stopped)
            elif k == ActionKind.QUIT or k == ActionKind.KEY and action.text.replace(" ", "") == "cmd+q":
                ok, msg = self.opener.quit(action.text if k == ActionKind.QUIT else "")
                if not ok:
                    return result(False, msg)
            elif k == ActionKind.KEY:
                self._take_keyboard(self._front_pid())
                self.driver.key(combo_to_keystroke(action.text), self._kb_pid(snapshot))
            elif k == ActionKind.OPEN:
                ok, msg = self.opener.open(classify_open(action.text), self.open_timeout_s)
                if not ok:
                    return result(False, msg)
            elif k == ActionKind.WINDOW:
                ok, msg = self._place_window(action)
                if not ok:
                    return result(False, msg)
            elif k in (ActionKind.VOLUME, ActionKind.PLAYBACK):
                ok, msg = set_volume(action.direction, action.amount) if k == ActionKind.VOLUME else playback(action.text)
                if not ok:
                    return result(False, msg)
            else:
                return result(False, f"unsupported action {k.value}")
            return result(True, point=point)
        except (TargetError, ValueError) as e:
            return result(False, str(e))
        except Exception as e:  # noqa: BLE001 - report OS failures to the runner, don't crash it
            return result(False, f"{type(e).__name__}: {e}")

    def _usable(self) -> tuple[float, float, float, float]:
        """The main display without the menu bar and Dock: (x, y, w, h), top-left origin."""
        import AppKit

        screen = AppKit.NSScreen.screens()[0]  # the main display: the one Vocenna sees
        full, v = screen.frame().size.height, screen.visibleFrame()
        return v.origin.x, full - v.origin.y - v.size.height, v.size.width, v.size.height

    def windows(self) -> list[WindowInfo]:
        """Every window on screen, with an id that lasts as long as the window does."""
        ux, uy, uw, uh = self._usable()
        out = []
        self._window_infos.clear()
        for info in self.source.list_windows():
            wid = self._window_ids.setdefault(info["number"], f"w{len(self._window_ids) + 1}")
            self._window_infos[wid] = info
            x, y, w, h = info["bounds"]
            where = next((name for name, f in WINDOW_PLACES.items() if f is not None and max(
                abs(x - ux - f[0] * uw), abs(y - uy - f[1] * uh), abs(w - f[2] * uw), abs(h - f[3] * uh)) <= 14), "")
            if x + w / 2 < 0 or x + w / 2 > ux + uw or y + h / 2 < 0 or y + h / 2 > uy + uh + 120:
                where = "other display"
            # a chat window's title is often who the user is talking to: the planner has no need of it
            private = info["app"].strip("\u200e ").lower() in DENIED_APPS
            out.append(WindowInfo(wid, info["app"], "" if private else info["title"], Rect(x, y, w, h), where))
        return out

    def _place_window(self, action: Action) -> tuple[bool, str]:
        node = info = None
        if action.target is not None:
            self.windows()
            info = self._window_infos.get(action.target.element or "")
            node = self.source.window_node(info) if info else None
            for _ in range(5):  # a browser busy closing or loading may not answer at once
                if node is not None or info is None:
                    break
                time.sleep(0.12)
                node = self.source.window_node(info)
            if node is None:
                return False, f"#{action.target.element} is not open any more"
        elif action.shape == "front" and (info := find_window(self.source.list_windows(), action.text)):
            pass  # the page is open already: go to it
        elif "://" in action.text:
            ok, msg = self._new_browser_window(action.text)
            if not ok:
                return False, msg
            front = self.source.frontmost()
        elif action.text:
            want = action.text.casefold()
            wins = self.source.list_windows()
            info = next((w for w in wins if w["app"].casefold() == want), None) or find_window(wins, action.text)
            if info is None and action.shape == "front" and want in map(str.casefold, self.source.running_apps()):
                return self.opener.open(classify_open(action.text), self.open_timeout_s)
            if info is None:
                return False, f"{action.text} has no window on screen"
        pid = info["pid"] if info else None
        if info is not None and node is None:
            node = self.source.window_node(info)
        if pid is None:
            front = self.source.frontmost()
            if front is None:
                return False, "no window is open"
            pid = front[0]
        if action.shape == "close":
            node = node if node is not None else self.source.window_root(pid)
            return self.source.close_window(node) if node is not None else (False, "no window is open")
        ok, msg = True, ""
        if action.shape != "front":
            f = WINDOW_PLACES[action.shape]
            ux, uy, uw, uh = self._usable()
            rect = None if f is None else (ux + f[0] * uw, uy + f[1] * uh, f[2] * uw, f[3] * uh)
            ok, msg = self.source.place_window(pid, rect, node)
        if ok and node is not None and action.shape != "minimize":
            # come to the front too: what is said next is about this window
            self.source.raise_window(node)
            from AppKit import NSRunningApplication

            running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            front = self.source.frontmost()
            if running is not None and (front is None or front[0] != pid):
                running.activateWithOptions_(2)
                deadline = time.monotonic() + 0.6
                while (front := self.source.frontmost()) and front[0] != pid and time.monotonic() < deadline:
                    time.sleep(0.02)
                if front is None or front[0] != pid:
                    self.opener.open(classify_open(str(running.localizedName())), 2.0)
                self.source.raise_window(node)
        return ok, msg

    def _new_browser_window(self, url: str) -> tuple[bool, str]:
        """Open `url` in a window of its own, in the browser in front (or the first one with a
        window, or Chrome), and wait for that window to exist: the next line will move it.

        A new window starts in its address bar, so the address is typed there. Handing the
        address to the browser instead left an empty tab beside every page, and starting the
        browser with --new-window took four seconds."""
        from .input import browsers

        wins, web = self.source.list_windows(), browsers()
        if not web:
            return False, "no program on this Mac opens web pages"
        app = next((w["app"] for w in wins if w["app"] in web), web[0])
        ok, msg = self.opener.open(classify_open(app), 3.0)
        if not ok:
            return False, msg
        before = {w["number"] for w in self.source.list_windows()}
        self.driver.key(combo_to_keystroke("cmd+n"), None)
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            wins = self.source.list_windows()
            if wins and wins[0]["app"] == app and wins[0]["number"] not in before:
                break
            time.sleep(0.02)
        else:
            return False, f"{app} did not open a new window"
        focus = time.monotonic() + 1.0
        while time.monotonic() < focus:  # until the address bar has the keyboard
            el = self.source._copy(self.source._app_element(wins[0]["pid"]), "AXFocusedUIElement")
            if el is not None and str(self.source._copy(el, "AXRole") or "") in ("AXTextField", "AXComboBox"):
                break
            time.sleep(0.02)
        self.driver.type_text(url, None)
        self.driver.key(combo_to_keystroke("delete"), None)  # drop what the browser completed
        self.driver.key(combo_to_keystroke("enter"), None)
        return True, ""

    def _try_press(self, el: Any) -> bool:
        if not (self.prefer_ax_press and el.role in PRESSABLE_ROLES and "press" in el.actions):
            return False
        node = self.registry.node_for(el.id)
        return node is not None and bool(self.source.press(node))

    def _scroll_to(self, action: Action, snapshot: AXSnapshot | None) -> Point:
        """Bring a place of the page into view, wherever on it that is, and what follows it too."""
        if action.target is not None:
            el, registry = element_for(action.target, snapshot), self.registry
        else:
            registry = ElementRegistry()
            el = place_of(self._read_all(registry), action.text)
        if el is None:
            raise TargetError(f'nothing in this window is called "{action.text}": use a word the page itself has')
        node = registry.node_for(el.id)
        if node is None or not self.source.scroll_to(node):
            raise TargetError("this program cannot scroll to it: use scroll up or down")
        place = self._at_rest(node)
        if place is None:
            raise TargetError("it did not come into view: use scroll up or down")
        _, area = scroll_area(None, snapshot, place.center, self.screen_size())
        lower = place.y - area.y - area.h * _PLACE_FROM_TOP
        if place.y > area.y + area.h / 2:  # it came in at the bottom edge: what follows it is still hidden
            self.driver.scroll(-round(lower), 0, Point(place.center.x, area.center.y))
            place = self._at_rest(node) or place
        return place.center

    def _at_rest(self, node: Any) -> Rect | None:
        """Where it is once it has stopped moving; None if it is still out of view."""
        until, last = now_ms() + _SCROLLED_MS, None
        while now_ms() < until:
            raw = self.source.read(node)
            now = Rect(*raw.position, *raw.size) if raw.position and raw.size else None
            if now is not None and now.w > 1 and now.h > 1 and now == last:
                return now
            last = now
            time.sleep(0.04)
        return last if last is not None and last.w > 1 and last.h > 1 else None

    def _type(self, action: Action, snapshot: AXSnapshot | None, stopped: threading.Event) -> Point | None:
        target = action.target
        point: Point | None = None
        front = self._front_pid()
        el = element_for(target, snapshot) if target is not None else None
        if target is not None and el is None:
            point = resolve_point(target, snapshot)  # a screen point: click it to focus
            front = next((w["pid"] for w in self.source.list_windows() if _within(w["bounds"], point)), front)
            self.driver.click(point)
        elif el is None:
            self._take_keyboard(front)
        else:
            self._take_keyboard(front, always=True)
            point = el.bounds.center if el.bounds else None
            node = self.registry.node_for(el.id)
            if (self.type_mode == "set_value" and node is not None and can_set_value(el, action.text)
                    and self.source.set_value(node, action.text)):
                return point
            focused = (node is not None and self.source.set_focused(node)
                       and self.source.is_focused(node))
            if not focused:
                if point is None:
                    raise TargetError(f"cannot focus #{el.id}: no bounds to click")
                self.driver.click(point)
        pid, there = self._kb_pid(snapshot), False

        def go_on() -> bool:
            nonlocal there
            here = pid is not None or self._front_pid() == front
            there = there or here  # (the window that was clicked may take a moment to come to the front)
            return not stopped.is_set() and (here or not there)

        if not self.driver.write(action.text, go_on, whole=action.amount, pid=pid):
            raise TargetError("another window came to the front, so the rest of the text was not typed")
        return point

    def _take_keyboard(self, front: int | None, *, always: bool = False) -> None:
        """Keys are for the window the planner sees: the keyboard goes there from a program that has nothing on the
        screen any more; with `always`, from any other."""
        has = self.source.keyboard_owner()
        if self.background_keyboard or front is None or has in (None, front) \
                or not always and self.source.shows_something(has):
            return
        self.source.activate(front)
        until = now_ms() + _KEYBOARD_MS
        while self.source.keyboard_owner() != front:
            if now_ms() > until:
                raise TargetError("another program keeps the keyboard, so nothing was typed: click the window first")
            time.sleep(0.01)

    def _front_pid(self) -> int | None:
        front = self.source.frontmost()
        return front[0] if front else None

    # ---------------------------------------------------------------- the human
    def _dispatch(self, ev: UserInputEvent) -> None:
        """Called on the tap thread: hand the event to every subscriber's loop."""
        for loop, q in list(self._subs):
            try:
                loop.call_soon_threadsafe(_put_drop_oldest, q, ev)
            except RuntimeError:  # loop closed
                self._subs.discard((loop, q))

    def _ensure_tap(self) -> None:
        with self._tap_lock:
            if self._tap is not None:
                return
            mapper = InputEventMapper(self.own_events, MoveThrottle())
            if self._tap_factory is not None:
                tap = self._tap_factory(mapper, self._dispatch)
            else:
                from .tap import InputTap

                tap = InputTap(mapper, self._dispatch)
            tap.start()
            self._tap = tap

    def _stop_tap(self) -> None:
        with self._tap_lock:
            if self._tap is not None:
                self._tap.stop()
                self._tap = None

    async def user_input(self) -> AsyncIterator[UserInputEvent]:  # type: ignore[override]
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[UserInputEvent] = asyncio.Queue(maxsize=256)
        sub = (loop, q)
        self._subs.add(sub)
        try:
            await asyncio.to_thread(self._ensure_tap)
            while True:
                yield await q.get()
        finally:
            self._subs.discard(sub)
            if not self._subs:
                # No await here: the generator may be closed outside a running loop.
                try:
                    asyncio.get_running_loop().run_in_executor(None, self._stop_tap)
                except RuntimeError:
                    self._stop_tap()


def _put_drop_oldest(q: asyncio.Queue[UserInputEvent], ev: UserInputEvent) -> None:
    if q.full():
        q.get_nowait()
    q.put_nowait(ev)
