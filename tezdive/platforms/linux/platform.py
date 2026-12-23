"""LinuxPlatform: the X11 backend (tickets OS-04 input, OS-06 capture; best-effort AT-SPI).

Used for CI (Xvfb), running the agent end-to-end in a Linux sandbox, and OSWorld (Ubuntu VMs).
Wayland is not supported (XTEST/RECORD are X11-only; under XWayland only X clients see our
input). All Xlib / mss / Pillow / gi imports are lazy, so `import tezdive.platforms.linux`
works with only the base install. Blocking X calls run in `asyncio.to_thread` (capture: one
dedicated thread, see capture_frame).

Screen points == X pixels (the core X protocol has no HiDPI scaling).
"""
# ruff: noqa: BLE001, S110, S112 - X calls are best effort: a failing window or property must
# not take the agent down; errors surface as ActionResult.error or a smaller snapshot.


from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import subprocess
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from ...core.platform import Platform, UserInputEvent
from ...core.types import (
    Action,
    ActionKind,
    ActionResult,
    AXSnapshot,
    Frame,
    Point,
    Target,
    now_ms,
)
from .ledger import SelfInputLedger

_URL = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|mailto:|www\.)", re.IGNORECASE)
_DESKTOP_DIRS = (
    "~/.local/share/applications",
    "/usr/share/applications",
    "/usr/local/share/applications",
    "/var/lib/flatpak/exports/share/applications",
    "/var/lib/snapd/desktop/applications",
)


class LinuxPlatform(Platform):
    name = "linux"

    def __init__(self, display: str | None = None, *, cmd_as_ctrl: bool = True,
                 input_watch: str = "auto", use_atspi: bool | None = None) -> None:
        """display: X display name (default $DISPLAY). cmd_as_ctrl: send Control for "cmd"
        (default True: on Linux, "cmd+c" means copy; set False to send the literal Super
        key). The planner prompt tells the model which modifier this platform uses.
        input_watch: "auto" (RECORD, else polling),
        "record", "poll" or "off". use_atspi: None = use it when importable."""
        self.display_name = display or os.environ.get("DISPLAY")
        self.cmd_as_ctrl = cmd_as_ctrl
        self.input_watch = input_watch
        self.use_atspi = use_atspi
        self.ledger = SelfInputLedger()
        self.input_backend = "none"  # record | poll | none, after start()
        self.tree_backend = "x11"  # atspi | x11
        self._lock = threading.Lock()
        self._d: Any = None  # input connection
        self._td: Any = None  # tree-reading connection (keeps input off its queue)
        self._inj: Any = None
        self._cap: Any = None
        self._xtree: Any = None
        self._atspi: Any = None
        self._watcher: Any = None
        self._snapshot: AXSnapshot | None = None
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[UserInputEvent]]] = set()
        self._size: tuple[int, int] | None = None
        self._cap_exec: Any = None

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        await asyncio.to_thread(self._open)
        # warm the capture thread's mss connection so the first real frame is fast
        await asyncio.get_running_loop().run_in_executor(self._capture_thread(), self._cap.warm)
        if self.input_watch != "off":
            await asyncio.to_thread(self._start_watcher)

    def _open(self) -> None:
        with self._lock:
            if self._d is not None:
                return
            try:
                from Xlib import display as xdisplay
                from Xlib import error as xerror
            except ImportError as e:
                raise RuntimeError("python-xlib missing: pip install 'tezdive-agent[linux]'") from e
            try:
                d = xdisplay.Display(self.display_name)
                td = xdisplay.Display(self.display_name)
            except (xerror.DisplayError, OSError) as e:
                raise PermissionError(
                    f"cannot connect to X display {self.display_name!r}: {e}. Set DISPLAY, "
                    "and allow this user on the X server (xhost / XAUTHORITY)."
                ) from e
            from .capture import ScreenCapturer
            from .tree import IdAllocator, XTreeReader
            from .xinput import XTestInjector

            self._inj = XTestInjector(d, self.ledger, cmd_as_ctrl=self.cmd_as_ctrl)
            g = d.screen().root.get_geometry()
            self._size = (g.width, g.height)
            ids = IdAllocator()
            self._xtree = XTreeReader(td, ids)
            self._cap = ScreenCapturer(self.display_name)
            want_atspi = self.use_atspi
            if want_atspi is None or want_atspi:
                from .tree import AtspiTreeReader, atspi_available

                if atspi_available():
                    try:
                        self._atspi = AtspiTreeReader(IdAllocator())
                        self.tree_backend = "atspi"
                    except Exception:
                        self._atspi = None
                elif want_atspi:
                    raise RuntimeError("AT-SPI requested but gi.repository.Atspi is unavailable")
            self._d, self._td = d, td

    def _start_watcher(self) -> None:
        if self._watcher is not None:
            return
        from .watch import PollWatcher, RecordWatcher

        mode = self.input_watch
        if mode in ("auto", "record") and RecordWatcher.supported(self._d):
            w = RecordWatcher(self.display_name, self.ledger, self._emit)
            try:
                w.start()
                self._watcher, self.input_backend = w, "record"
                return
            except Exception:
                if mode == "record":
                    raise
        elif mode == "record":
            raise RuntimeError("X server has no RECORD extension")
        w2 = PollWatcher(self.display_name, self.ledger, self._emit)
        w2.start()
        self._watcher, self.input_backend = w2, "poll"

    async def stop(self) -> None:
        await asyncio.to_thread(self._close)

    def _close(self) -> None:
        with self._lock:
            if self._watcher is not None:
                self._watcher.stop()
                self._watcher = None
            if self._inj is not None:
                self._inj.close()
            if self._cap is not None:
                cap = self._cap
                if self._cap_exec is not None:  # close mss on the thread that opened it
                    self._cap_exec.submit(cap.close).result(timeout=5)
                    self._cap_exec.shutdown(wait=False)
                    self._cap_exec = None
                else:
                    cap.close()
            for d in (self._d, self._td):
                if d is not None:
                    try:
                        d.close()
                    except Exception:
                        pass
            self._d = self._td = self._inj = self._cap = self._xtree = self._atspi = None
            self.input_backend = "none"

    def _ensure(self) -> None:
        if self._d is None:
            self._open()

    # ------------------------------------------------------------ perception
    async def read_tree(self, max_elements: int = 400) -> AXSnapshot:
        snap = await asyncio.to_thread(self._read_tree, max_elements)
        self._snapshot = snap
        return snap

    def _read_tree(self, max_elements: int) -> AXSnapshot:
        self._ensure()
        if self._atspi is not None:
            try:
                snap = self._atspi.read(max_elements)
                if snap.elements:
                    return snap
            except Exception:
                pass
        return self._xtree.read(max_elements)

    async def capture_frame(self, max_width: int = 1280, min_change: float = 0.002) -> Frame | None:
        def run() -> Frame | None:
            self._ensure()
            return self._cap.capture(max_width, min_change)

        return await asyncio.get_running_loop().run_in_executor(self._capture_thread(), run)

    def _capture_thread(self) -> Any:
        # One dedicated thread (not asyncio.to_thread's pool): mss keeps a per-thread X
        # connection + shared-memory segment, and setting one up costs ~60 ms.
        if self._cap_exec is None:
            from concurrent.futures import ThreadPoolExecutor

            self._cap_exec = ThreadPoolExecutor(1, thread_name_prefix="tezdive-x11-capture")
        return self._cap_exec

    def screen_size(self) -> tuple[int, int]:
        if self._size is None:
            self._ensure()
        assert self._size is not None
        return self._size

    async def element_at(self, point: Point) -> str | None:
        snap = self._snapshot or await self.read_tree()
        return element_at(snap, point)

    # ------------------------------------------------------------ action
    async def perform(self, action: Action, snapshot: AXSnapshot | None = None) -> ActionResult:
        start = now_ms()
        try:
            point = await asyncio.to_thread(self._perform, action, snapshot or self._snapshot)
        except Exception as e:  # report to the planner rather than crash the runner
            return ActionResult(False, action.id, f"{type(e).__name__}: {e}", None, start, now_ms())
        return ActionResult(True, action.id, resolved_point=point, started_ms=start,
                            finished_ms=now_ms())

    def _point(self, target: Target | None, snapshot: AXSnapshot | None) -> Point:
        if target is None:
            raise ValueError("action needs a target")
        if target.point is not None:
            return target.point
        if target.element:
            el = snapshot.elements.get(target.element) if snapshot else None
            if el is None:
                raise LookupError(f"no element #{target.element} in the current snapshot")
            if el.bounds is None:
                raise LookupError(f"element #{target.element} has no on-screen bounds")
            return el.bounds.center
        raise ValueError("described targets are resolved by the pointer model, not the platform")

    def _perform(self, a: Action, snap: AXSnapshot | None) -> Point | None:
        self._ensure()
        inj = self._inj
        k = a.kind
        if k in (ActionKind.CLICK, ActionKind.DOUBLE_CLICK, ActionKind.RIGHT_CLICK, ActionKind.MOVE):
            p = self._point(a.target, snap)
            if k == ActionKind.MOVE:
                x, y = inj.move(p.x, p.y)
            else:
                button = 3 if k == ActionKind.RIGHT_CLICK else 1
                count = 2 if k == ActionKind.DOUBLE_CLICK else 1
                x, y = inj.click(p.x, p.y, button=button, count=count)
            return Point(x, y)
        if k == ActionKind.DRAG:
            p0, p1 = self._point(a.target, snap), self._point(a.to, snap)
            inj.drag(p0.x, p0.y, p1.x, p1.y)
            return p1
        if k == ActionKind.SCROLL:
            direction = a.direction or ("down" if a.amount >= 0 else "up")
            if direction not in ("up", "down", "left", "right"):
                raise ValueError(f"bad scroll direction {direction!r}")
            p = self._point(a.target, snap) if a.target else None
            inj.scroll(direction, abs(a.amount) or 3, (p.x, p.y) if p else None)
            return p
        if k == ActionKind.TYPE:
            p = None
            if a.target:
                p = self._point(a.target, snap)
                inj.click(p.x, p.y)
            inj.type_text(a.text)
            return p
        if k == ActionKind.KEY:
            inj.key(a.text)
            return None
        if k == ActionKind.OPEN:
            self._open_target(a.text)
            return None
        raise ValueError(f"{k.value} is handled by the core, not the platform")

    # ------------------------------------------------------------ open
    def _open_target(self, text: str) -> None:
        t = text.strip()
        if not t:
            raise ValueError("open needs an app name or URL")
        if _URL.match(t) or Path(os.path.expanduser(t)).exists():
            url = "https://" + t if t.lower().startswith("www.") else os.path.expanduser(t)
            if not shutil.which("xdg-open"):
                raise FileNotFoundError("xdg-open not installed")
            _spawn(["xdg-open", url], self.display_name)
            return
        if self._focus_window(t):
            return
        try:
            argv = shlex.split(t)
        except ValueError:
            argv = [t]
        for cand in (argv, [t.lower().replace(" ", "-")], [t.lower().replace(" ", "")]):
            if cand and shutil.which(cand[0]):
                _spawn(cand, self.display_name)
                return
        exec_argv = desktop_exec(t)
        if exec_argv:
            _spawn(exec_argv, self.display_name)
            return
        raise LookupError(f"no window, command or .desktop entry matches {t!r}")

    def _focus_window(self, name: str) -> bool:
        """Raise + focus an existing top-level window whose class or title matches."""
        from Xlib import X
        from Xlib.protocol import event as xevent

        d, root = self._d, self._d.screen().root
        want = name.lower()
        tree = self._xtree
        for top in reversed(root.query_tree().children):
            try:
                if top.get_attributes().map_state != X.IsViewable:
                    continue
                client = tree._client(top)
                if client is None:
                    continue
                cls = client.get_wm_class() or ("", "")
                title = tree._name(client)
            except Exception:
                continue
            if want in (cls[0] or "").lower() or want in (cls[1] or "").lower() or want in title.lower():
                net_active = d.intern_atom("_NET_ACTIVE_WINDOW")
                ev = xevent.ClientMessage(window=client, client_type=net_active,
                                          data=(32, [2, X.CurrentTime, 0, 0, 0]))
                root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
                top.configure(stack_mode=X.Above)
                try:
                    client.set_input_focus(X.RevertToParent, X.CurrentTime)
                except Exception:
                    pass
                d.sync()
                return True
        return False

    # ------------------------------------------------------------ the human
    def _emit(self, ev: UserInputEvent) -> None:
        for loop, q in list(self._subs):
            try:
                loop.call_soon_threadsafe(_put_drop_oldest, q, ev)
            except RuntimeError:  # loop closed
                self._subs.discard((loop, q))

    async def user_input(self) -> AsyncIterator[UserInputEvent]:  # type: ignore[override]
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[UserInputEvent] = asyncio.Queue(maxsize=256)
        entry = (loop, q)
        self._subs.add(entry)
        try:
            if self.input_watch != "off" and self._watcher is None:
                await asyncio.to_thread(self._ensure)
                await asyncio.to_thread(self._start_watcher)
            while True:
                yield await q.get()
        finally:
            self._subs.discard(entry)


def element_at(snapshot: AXSnapshot, point: Point) -> str | None:
    """Smallest element whose bounds contain the point (ties: the later, deeper one)."""
    best: tuple[float, str] | None = None
    for el in snapshot.elements.values():
        if el.bounds and el.bounds.contains(point):
            area = el.bounds.w * el.bounds.h
            if best is None or area <= best[0]:
                best = (area, el.id)
    return best[1] if best else None


def _put_drop_oldest(q: asyncio.Queue[UserInputEvent], ev: UserInputEvent) -> None:
    if q.full():
        q.get_nowait()
    q.put_nowait(ev)


def _spawn(argv: list[str], display: str | None) -> None:
    env = dict(os.environ)
    if display:
        env["DISPLAY"] = display
    subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def desktop_exec(name: str, dirs: tuple[str, ...] = _DESKTOP_DIRS) -> list[str] | None:
    """argv from the Exec= line of the .desktop entry whose Name (or file stem) matches."""
    want = name.strip().lower()
    for base in dirs:
        root = Path(os.path.expanduser(base))
        if not root.is_dir():
            continue
        for f in sorted(root.glob("*.desktop")):
            try:
                text = f.read_text(errors="replace")
            except OSError:
                continue
            entry: dict[str, str] = {}
            section = ""
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("["):
                    section = line
                elif section == "[Desktop Entry]" and "=" in line:
                    k, v = line.split("=", 1)
                    entry.setdefault(k.strip(), v.strip())
            names = {entry.get("Name", "").lower(), f.stem.lower(), f.stem.lower().split(".")[-1]}
            if want in names and entry.get("Exec"):
                try:
                    argv = shlex.split(entry["Exec"])
                except ValueError:
                    continue
                argv = [a for a in argv if not re.fullmatch(r"%[a-zA-Z]", a)]
                return argv or None
    return None
