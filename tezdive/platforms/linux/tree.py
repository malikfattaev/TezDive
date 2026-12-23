"""Reading "the focused window's accessibility tree" on X11.

1. AT-SPI (gi.repository.Atspi), when importable and a desktop bus is running: real roles,
   names, values and states. NOT TESTED in the development sandbox (no gi for the venv's
   Python, no at-spi2 registry); written against the Atspi 2.x GObject API.
2. Fallback, always available: the X window hierarchy. The active window comes from
   _NET_ACTIVE_WINDOW (or the input focus, or the topmost viewable window when there is
   no window manager); elements are that window ("window") and its viewable descendant X
   windows that have a name ("other"). Modern toolkits (GTK3+/Qt5+/Chromium/Electron) draw
   widgets inside one X window, so for real apps this usually yields just the window: the
   planner must lean on frames + the pointer model there.

Ids are "e<N>", allocated once per X window id (or AT-SPI node key) for the life of the
reader, so they stay stable across reads.
"""
# ruff: noqa: BLE001, S110, S112 - X calls are best effort: a failing window or property must
# not take the agent down; errors surface as ActionResult.error or a smaller snapshot.


from __future__ import annotations

import os
from typing import Any

from ...core.types import AXSnapshot, Rect, UIElement, now_ms

# AT-SPI role name -> core role (UIElement docs)
_ATSPI_ROLES = {
    "push button": "button", "toggle button": "button", "button": "button",
    "radio button": "checkbox", "check box": "checkbox", "check menu item": "menuitem",
    "radio menu item": "menuitem", "menu item": "menuitem", "menu": "menuitem",
    "text": "textfield", "entry": "textfield", "password text": "textfield",
    "spin button": "textfield", "editbar": "textfield", "combo box": "textfield",
    "link": "link", "page tab": "tab", "list": "list", "list box": "list", "tree": "list",
    "tree table": "list", "table": "list", "list item": "row", "table row": "row",
    "tree item": "row", "table cell": "row", "label": "text", "static": "text",
    "heading": "text", "paragraph": "text", "frame": "window", "window": "window",
    "dialog": "window", "alert": "window", "panel": "group", "filler": "group",
    "section": "group", "tool bar": "group", "page tab list": "group", "menu bar": "group",
    "scroll pane": "group", "split pane": "group", "document web": "group",
}
_INTERACTIVE = {"button", "textfield", "link", "menuitem", "checkbox", "tab", "row"}


def normalise_role(atspi_role_name: str) -> str:
    return _ATSPI_ROLES.get(atspi_role_name.strip().lower(), "other")


class IdAllocator:
    def __init__(self) -> None:
        self._ids: dict[Any, str] = {}

    def get(self, key: Any) -> str:
        eid = self._ids.get(key)
        if eid is None:
            eid = self._ids[key] = f"e{len(self._ids) + 1}"
        return eid


# ------------------------------------------------------------------ X windows


class XTreeReader:
    def __init__(self, display: Any, ids: IdAllocator | None = None) -> None:
        self.d = display
        self.root = display.screen().root
        self.ids = ids or IdAllocator()
        self._atom_cache: dict[str, int] = {}

    def _atom(self, name: str) -> int:
        a = self._atom_cache.get(name)
        if a is None:
            a = self._atom_cache[name] = self.d.intern_atom(name)
        return a

    def _name(self, win: Any) -> str:
        from Xlib import X, Xatom

        try:
            p = win.get_full_property(self._atom("_NET_WM_NAME"), self._atom("UTF8_STRING"))
            if p and p.value:
                v = p.value
                return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
            p = win.get_full_property(Xatom.WM_NAME, X.AnyPropertyType)
            if p and p.value:
                v = p.value
                return v.decode("latin-1") if isinstance(v, bytes) else str(v)
        except Exception:
            pass
        return ""

    def _app(self, win: Any, title: str) -> tuple[str, int | None]:
        from Xlib import Xatom

        pid = None
        try:
            p = win.get_full_property(self._atom("_NET_WM_PID"), Xatom.CARDINAL)
            if p and len(p.value):
                pid = int(p.value[0])
        except Exception:
            pass
        try:
            cls = win.get_wm_class()
            if cls and cls[1]:
                return cls[1], pid
        except Exception:
            pass
        if pid:
            try:
                with open(f"/proc/{pid}/comm") as f:
                    return f.read().strip(), pid
            except OSError:
                pass
        return title, pid

    def active_window(self) -> Any | None:
        """The focused top-level client window, or None."""
        from Xlib import X

        win = None
        try:
            p = self.root.get_full_property(self._atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
            if p and len(p.value) and p.value[0]:
                win = self.d.create_resource_object("window", int(p.value[0]))
        except Exception:
            win = None
        if win is None:
            focus = self.d.get_input_focus().focus
            if not isinstance(focus, int) and focus.id != self.root.id:
                win = focus
        if win is not None:
            win = self._toplevel(win)
        if win is None:
            win = self._topmost_viewable()
        return self._client(win) if win is not None else None

    def _toplevel(self, win: Any) -> Any | None:
        try:
            while True:
                parent = win.query_tree().parent
                if parent is None or parent == 0 or parent.id == self.root.id:
                    return win
                win = parent
        except Exception:
            return None

    def _topmost_viewable(self) -> Any | None:
        from Xlib import X

        for w in reversed(self.root.query_tree().children):  # stacking order: last = top
            try:
                attrs = w.get_attributes()
                if (attrs.map_state == X.IsViewable and not attrs.override_redirect
                        and self._client(w) is not None):
                    return w
            except Exception:
                continue
        return None

    def _client(self, win: Any) -> Any | None:
        """The window carrying the title: the top-level itself or (under a reparenting
        window manager) the first named descendant."""
        queue = [win]
        while queue:
            w = queue.pop(0)
            if self._name(w):
                return w
            try:
                queue.extend(w.query_tree().children)
            except Exception:
                pass
        return None

    def read(self, max_elements: int = 400) -> AXSnapshot:
        from Xlib import X

        win = self.active_window()
        if win is None:
            return AXSnapshot(app="", window="", elements={})
        title = self._name(win)
        app, pid = self._app(win, title)
        try:
            focus = self.d.get_input_focus().focus
            focus_id = None if isinstance(focus, int) else focus.id
        except Exception:
            focus_id = None
        elements: dict[str, UIElement] = {}
        # BFS over the window and its descendants
        queue: list[tuple[Any, str | None, bool]] = [(win, None, True)]
        while queue and len(elements) < max_elements:
            w, parent_eid, is_top = queue.pop(0)
            try:
                attrs = w.get_attributes()
                if attrs.map_state != X.IsViewable:
                    continue
                geom = w.get_geometry()
                origin = self.root.translate_coords(w, 0, 0)
                bounds = Rect(origin.x, origin.y, geom.width, geom.height)
                children = w.query_tree().children
            except Exception:
                continue
            name = title if is_top else self._name(w)
            eid = parent_eid
            if is_top or name:
                eid = self.ids.get(("x", w.id))
                elements[eid] = UIElement(
                    id=eid, role="window" if is_top else "other", name=name, bounds=bounds,
                    parent=parent_eid, focused=w.id == focus_id,
                    actions=["press"] if not is_top else [],
                    extra={"xid": w.id},
                )
            queue.extend((c, eid, False) for c in children)
        return AXSnapshot(app=app, window=title, elements=elements, taken_ms=now_ms(), pid=pid)


# ------------------------------------------------------------------ AT-SPI (untested here)


def atspi_available() -> bool:
    if os.environ.get("TEZDIVE_NO_ATSPI"):
        return False
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi  # noqa: F401
    except Exception:
        return False
    return True


class AtspiTreeReader:
    """Focused window via AT-SPI. Any failure raises; the platform then falls back to X."""

    def __init__(self, ids: IdAllocator | None = None) -> None:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        self.A = Atspi
        Atspi.init()
        self.ids = ids or IdAllocator()

    def _active_window(self) -> tuple[Any, Any] | None:
        A = self.A
        desktop = A.get_desktop(0)
        for i in range(desktop.get_child_count()):
            app = desktop.get_child_at_index(i)
            if app is None:
                continue
            for j in range(app.get_child_count()):
                win = app.get_child_at_index(j)
                if win is not None and win.get_state_set().contains(A.StateType.ACTIVE):
                    return app, win
        return None

    def read(self, max_elements: int = 400) -> AXSnapshot:
        A = self.A
        found = self._active_window()
        if found is None:
            raise LookupError("no active AT-SPI window")
        app, win = found
        app_name = app.get_name() or ""
        title = win.get_name() or ""
        try:
            pid = app.get_process_id()
        except Exception:
            pid = None
        interactive: list[UIElement] = []
        others: list[UIElement] = []
        # DFS; key = path of (role, index) pairs from the window: stable while the
        # layout is stable, which is what diffs need.
        stack: list[tuple[Any, tuple, str | None]] = [(win, (app_name, title), None)]
        budget = max_elements * 6
        while stack and budget > 0:
            node, key, parent = stack.pop()
            budget -= 1
            try:
                role = normalise_role(node.get_role_name() or "")
                states = node.get_state_set()
                if not states.contains(A.StateType.SHOWING) and node is not win:
                    continue
                name = node.get_name() or node.get_description() or ""
                ext = node.get_extents(A.CoordType.SCREEN)
                bounds = Rect(ext.x, ext.y, ext.width, ext.height) if ext.width > 0 else None
                value = ""
                text_iface = node.get_text_iface()
                if text_iface is not None and role == "textfield":
                    value = text_iface.get_text(0, text_iface.get_character_count()) or ""
                actions: list[str] = []
                act = node.get_action_iface()
                if act is not None:
                    actions = [act.get_action_name(k) for k in range(act.get_n_actions())]
                eid = self.ids.get(("atspi",) + key)
                el = UIElement(
                    id=eid, role=role, name=name, value=value, bounds=bounds, parent=parent,
                    enabled=states.contains(A.StateType.ENABLED),
                    focused=states.contains(A.StateType.FOCUSED), actions=actions,
                )
                if role in _INTERACTIVE or name or node is win:
                    (interactive if role in _INTERACTIVE else others).append(el)
                n = node.get_child_count()
                for k in reversed(range(min(n, 500))):
                    child = node.get_child_at_index(k)
                    if child is not None:
                        stack.append((child, key + ((role, k),), eid))
            except Exception:
                continue
        ordered = (interactive + others)[:max_elements]
        return AXSnapshot(app=app_name, window=title, elements={e.id: e for e in ordered},
                          taken_ms=now_ms(), pid=pid)
