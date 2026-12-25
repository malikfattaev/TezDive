"""Pure-Python accessibility tree flattening with stable ids.

Nothing here imports PyObjC. The macOS glue (ax.py) implements `TreeSource` over real
AXUIElementRefs; tests implement it over plain dicts (`DictAdapter`). Everything that decides
*what* goes into a snapshot (role mapping, skipping layout groups, folding text into buttons,
the element cap, priorities, stable ids) lives here and is unit-tested.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from ...core.types import AXSnapshot, Rect, UIElement, now_ms
from .roles import (
    FOLDING_ROLES,
    INTERACTIVE_ROLES,
    LAYOUT_ROLES,
    TEXT_INPUT_ROLES,
    normalize_actions,
    normalize_role,
    should_fetch_actions,
)

# ---------------------------------------------------------------- node access


@dataclass
class RawNode:
    """Attributes of one accessibility node, as read from the OS (AX role names)."""

    key: Hashable  # identity of the node: equal + same hash across reads for the same element
    role: str = ""  # e.g. "AXButton"
    subrole: str = ""
    title: str = ""
    description: str = ""
    value: Any = None
    help: str = ""
    placeholder: str = ""
    enabled: bool = True
    focused: bool = False
    position: tuple[float, float] | None = None  # top-left, screen points
    size: tuple[float, float] | None = None
    children: Sequence[Any] = field(default_factory=list)
    valid: bool = True  # False if the element vanished while reading


class TreeAdapter(Protocol):
    def read(self, node: Any) -> RawNode: ...

    def actions(self, node: Any) -> list[str]:  # AX action names, e.g. ["AXPress"]
        ...


class TreeSource(TreeAdapter, Protocol):
    """Everything read_snapshot / find_element_id need from the OS."""

    def frontmost(self) -> tuple[int, str] | None: ...  # (pid, app name)

    def window_root(self, pid: int) -> Any | None: ...  # focused (else main) window

    def extra_roots(self, pid: int) -> list[Any]: ...  # e.g. open context menus

    def key(self, node: Any) -> Hashable: ...

    def element_at(self, x: float, y: float) -> Any | None: ...

    def parent(self, node: Any) -> Any | None: ...


class DictAdapter:
    """TreeAdapter over plain dicts, for tests and fixtures.

    A node is {"role": "AXButton", "title": "Save", "position": (x, y), "size": (w, h),
    "actions": ["AXPress"], "children": [...], "key": "save"}; every field is optional.
    Without "key", the dict's identity is the key.
    """

    def read(self, node: Any) -> RawNode:
        return RawNode(
            key=self.key(node),
            role=node.get("role", ""),
            subrole=node.get("subrole", ""),
            title=node.get("title", ""),
            description=node.get("description", ""),
            value=node.get("value"),
            help=node.get("help", ""),
            placeholder=node.get("placeholder", ""),
            enabled=node.get("enabled", True),
            focused=node.get("focused", False),
            position=node.get("position"),
            size=node.get("size"),
            children=node.get("children", []),
            valid=node.get("valid", True),
        )

    def actions(self, node: Any) -> list[str]:
        return list(node.get("actions", []))

    def key(self, node: Any) -> Hashable:
        return node.get("key", id(node))


# ---------------------------------------------------------------- stable ids


def _hashable(key: Any) -> bool:
    try:
        hash(key)
    except TypeError:
        return False
    return True


class ElementRegistry:
    """Maps node keys to short ids ("e1", "e2", ...) that stay stable across reads.

    - `begin_read(context)` resets the mapping when the context (pid, window) changes.
    - Ids are never reused within one registry, even after a reset, so a stale `#e5` from an
      old window can't hit a different element in the new one.
    - Entries not seen for `ttl_reads` reads are pruned (bounded memory; an element that
      reappears later gets a new id).
    Thread-safe: element_at() runs concurrently with read_tree().
    """

    def __init__(self, prefix: str = "e", ttl_reads: int = 3) -> None:
        self.prefix = prefix
        self.ttl_reads = max(1, ttl_reads)
        self._lock = threading.RLock()
        self._by_key: dict[Hashable, str] = {}
        self._by_id: dict[str, Hashable] = {}
        self._seen: dict[str, int] = {}
        self._next = 1
        self._gen = 0
        self.context: Any = None

    def begin_read(self, context: Any) -> bool:
        """Start a read. Returns True if the context changed and the registry was reset."""
        with self._lock:
            self._gen += 1
            try:
                same = context == self.context
            except Exception:  # noqa: BLE001 - foreign __eq__ (PyObjC) must never break a read
                same = False
            if same:
                return False
            self._by_key.clear()
            self._by_id.clear()
            self._seen.clear()
            self.context = context
            return True

    def id_for(self, key: Hashable) -> str:
        with self._lock:
            ok = _hashable(key)
            eid = self._by_key.get(key) if ok else None
            if eid is None:
                eid = f"{self.prefix}{self._next}"
                self._next += 1
                if ok:
                    self._by_key[key] = eid
                    self._by_id[eid] = key
            self._seen[eid] = self._gen
            return eid

    def peek(self, key: Hashable) -> str | None:
        with self._lock:
            if not _hashable(key):
                return None
            return self._by_key.get(key)

    def node_for(self, eid: str) -> Hashable | None:
        with self._lock:
            return self._by_id.get(eid)

    def end_read(self) -> None:
        with self._lock:
            stale = [eid for eid, g in self._seen.items() if self._gen - g >= self.ttl_reads]
            for eid in stale:
                self._seen.pop(eid, None)
                key = self._by_id.pop(eid, None)
                if key is not None:
                    self._by_key.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._by_key.clear()
            self._by_id.clear()
            self._seen.clear()
            self.context = None

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_id)


# ---------------------------------------------------------------- formatting


def format_value(v: Any) -> str:
    """AXValue -> display string. Non-scalar values (element refs, ranges) become ""."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(int(v))
    if isinstance(v, float):
        return f"{float(v):g}"
    if isinstance(v, str):
        return str(v)
    return ""


def clean_text(s: Any, limit: int) -> str:
    if not isinstance(s, str):
        return ""
    s = " ".join(str(s).split())
    return s[:limit]


def _rect(raw: RawNode) -> Rect | None:
    if raw.position is None or raw.size is None:
        return None
    (x, y), (w, h) = raw.position, raw.size
    return Rect(float(x), float(y), float(w), float(h))


def _intersects(a: Rect, b: Rect) -> bool:
    return a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h


# The traffic-light buttons have no title or description, only a subrole (and Zoom a long help
# text). Name them so the planner can say "click #e3" for "close the window".
_WINDOW_BUTTON_NAMES = {
    "AXCloseButton": "close window",
    "AXMinimizeButton": "minimize window",
    "AXZoomButton": "zoom window",
    "AXFullScreenButton": "full screen",
}


def name_and_value(
    raw: RawNode, role: str, *, max_name: int = 200, max_value: int = 1000
) -> tuple[str, str, bool]:
    """Best label and value for a node. Returns (name, value, value_truncated)."""
    title = clean_text(raw.title, max_name)
    desc = clean_text(raw.description, max_name)
    if role == "text":
        name = clean_text(format_value(raw.value), max_name) or title or desc
        return name, "", False
    name = title or desc or _WINDOW_BUTTON_NAMES.get(raw.subrole, "")
    if not name and role in TEXT_INPUT_ROLES:
        name = clean_text(raw.placeholder, max_name)
    if not name:
        name = clean_text(raw.help, max_name)
    if role == "securetextfield":
        return name, "", False  # never read secrets
    value = format_value(raw.value)
    truncated = len(value) > max_value
    if truncated:
        value = value[:max_value] + "…"
    return name, value, truncated


def element_priority(
    role: str, name: str, value: str, actions: list[str], *, focused: bool, offscreen: bool,
    is_root: bool,
) -> int:
    """Lower = kept first when the tree is larger than max_elements."""
    if is_root or focused:
        return 0
    if role in INTERACTIVE_ROLES or "press" in actions:
        p = 1
    elif name or value:
        p = 2
    else:
        p = 3
    return p + (3 if offscreen else 0)


# ---------------------------------------------------------------- flatten


_IN_VIEW = 4  # times the time for a read, for what is in view
_PAGE_ROLES = {"AXGroup", "AXUnknown", ""}


@dataclass
class _Rec:
    path: tuple[int, ...]  # sorts in reading order
    raw: RawNode
    role: str
    name: str
    value: str
    value_truncated: bool
    actions: list[str]
    rect: Rect | None
    parent: int | None
    is_root: bool
    offscreen: bool
    name_from_children: bool
    priority: int = 0


@dataclass
class FlattenResult:
    elements: dict[str, UIElement]
    truncated: bool = False  # hit max_visit or the time budget before the whole tree was read
    visited: int = 0
    root_names: list[str] = field(default_factory=list)


def flatten(
    roots: Sequence[Any],
    adapter: TreeAdapter,
    registry: ElementRegistry,
    *,
    max_elements: int = 400,
    deadline_ms: float | None = None,
    view_deadline_ms: float | None = None,
    max_visit: int | None = None,
    max_depth: int = 64,
    max_name: int = 200,
    max_value: int = 1000,
    all_of_it: bool = False,
    clock: Callable[[], float] = now_ms,
) -> FlattenResult:
    """Depth-first walk (reading order) of `roots`, returning at most `max_elements` elements.

    Rules:
    - Unnamed layout groups (and zero-size or empty text nodes) are skipped; their children
      attach to the nearest kept ancestor.
    - Plain descendants of buttons/links/menu items/checkboxes/tabs are folded into the
      control (they supply its name if it has none) instead of being listed. Not those of a group
      as large as a page, though it takes clicks: a whole chat was one button of 200 letters (24 Dec).
    - If more than max_elements remain, roots, focused and interactive elements win, then
      named ones, then the rest; off-window elements rank lower. Output stays in reading order.
    - What lies in something scrolled out of view is read last, so that when the time runs out it
      is that which is missing. (A long chat's old links used it up, and the message box below
      them was not read: 23 Dec. The same with the unnamed groups that hold them: 24 Dec.)
    - What lies below the part of a page that is seen may have no height at all; so has what is folded
      away. It is listed only with `all_of_it`, to search the whole page.
    - Stops early (truncated=True) at max_visit nodes or when clock() passes deadline_ms; what is in view
      has until view_deadline_ms. (A busy chat was cut off above its message box, and the box was "not on
      the screen": 26 Dec.)
    """
    recs: list[_Rec] = []
    seen: set[Hashable] = set()
    visited = 0
    truncated = False
    # stack entries: (node, parent_rec, path, in_web_area, fold_into_rec, clip_rect, is_root)
    stack: list[tuple[Any, int | None, tuple[int, ...], bool, int | None, Rect | None, bool]] = [
        (r, None, (i,), False, None, None, True) for i, r in reversed(list(enumerate(roots)))
    ]
    later: list[tuple[Any, int | None, tuple[int, ...], bool, int | None, Rect | None, bool]] = []
    in_view = True
    while stack or later:
        if not stack:
            if len(recs) >= max_elements:
                break  # what is in view fills the list: more of what is not would be left out of it
            stack, later = later[::-1], []
            in_view = False
        until = view_deadline_ms if in_view and view_deadline_ms is not None else deadline_ms
        if (max_visit is not None and visited >= max_visit) or (until is not None and clock() > until):
            truncated = True
            break
        node, parent, path, in_web, fold_into, clip, is_root = stack.pop()
        raw = adapter.read(node)
        visited += 1
        if not raw.valid:
            continue
        if _hashable(raw.key):
            if raw.key in seen:  # cycles / duplicate children in buggy apps
                continue
            seen.add(raw.key)
        ax_actions = adapter.actions(node) if should_fetch_actions(raw.role, in_web) else []
        rect = _rect(raw)
        if raw.role in _PAGE_ROLES and clip is not None and rect is not None and rect.w * rect.h > clip.w * clip.h / 4:
            ax_actions = []  # a page that takes clicks anywhere is no button: its text is not its name
        role = normalize_role(raw.role, raw.subrole, ax_actions)
        actions = normalize_actions(ax_actions, role)
        name, value, vtrunc = name_and_value(raw, role, max_name=max_name, max_value=max_value)
        child_in_web = in_web or raw.role == "AXWebArea"
        children = [(c, (*path, i)) for i, c in enumerate(raw.children)] if len(path) <= max_depth else []

        interactive = role in INTERACTIVE_ROLES or "press" in actions
        if fold_into is not None and not interactive and not raw.focused:
            target = recs[fold_into]
            text = name or value
            if text and target.name_from_children and len(target.name) < max_name:
                target.name = (target.name + " " + text).strip()[:max_name]
            below = [(c, parent, at, child_in_web, fold_into, clip, False) for c, at in children]
            if rect is not None and rect.sliver:
                later.extend(below)
            else:
                stack.extend(reversed(below))
            continue

        flat = rect is not None and (rect.w > 0) != (rect.h > 0)
        zero_area = rect is not None and (rect.w <= 0 or rect.h <= 0) and not (flat and all_of_it)
        transparent = not is_root and not raw.focused and (
            (role in LAYOUT_ROLES and not name and not value and not actions)
            or (role == "text" and not name)
            or zero_area
        )
        offscreen = bool(not is_root and rect and (rect.sliver or flat or clip and not _intersects(rect, clip)))
        if transparent:
            below = [(c, parent, at, child_in_web, None, clip, False) for c, at in children]
            if offscreen and (flat or not zero_area):
                later.extend(below)
            else:
                stack.extend(reversed(below))
            continue

        rec = _Rec(
            path=path, raw=raw, role=role, name=name, value=value, value_truncated=vtrunc,
            actions=actions, rect=rect, parent=parent, is_root=is_root, offscreen=offscreen,
            name_from_children=not name,
        )
        idx = len(recs)
        recs.append(rec)
        next_clip = rect if is_root else clip
        next_fold = idx if role in FOLDING_ROLES else None
        below = [(c, idx, at, child_in_web, next_fold, next_clip, False) for c, at in children]
        if offscreen:
            later.extend(below)
        else:
            stack.extend(reversed(below))
    if stack or later:
        truncated = True

    for r in recs:
        r.priority = element_priority(
            r.role, r.name, r.value, r.actions, focused=r.raw.focused, offscreen=r.offscreen,
            is_root=r.is_root,
        )
    if len(recs) > max_elements:
        keep = sorted(range(len(recs)), key=lambda i: (recs[i].priority, recs[i].path))[: max(0, max_elements)]
    else:
        keep = list(range(len(recs)))
    keep.sort(key=lambda i: recs[i].path)
    kept = set(keep)

    elements: dict[str, UIElement] = {}
    ids: dict[int, str] = {}
    for i in keep:  # reading order: parents come before children
        r = recs[i]
        p = r.parent
        while p is not None and p not in kept:
            p = recs[p].parent
        eid = registry.id_for(r.raw.key)
        ids[i] = eid
        extra: dict[str, Any] = {"ax_role": r.raw.role}
        if r.raw.subrole:
            extra["ax_subrole"] = r.raw.subrole
        if r.offscreen:
            extra["offscreen"] = True
        if r.value_truncated:
            extra["value_truncated"] = True
        help_text = clean_text(r.raw.help, max_name)
        if help_text and help_text != r.name:
            extra["help"] = help_text
        elements[eid] = UIElement(
            id=eid, role=r.role, name=r.name, value=r.value, bounds=r.rect,
            parent=ids.get(p) if p is not None else None, enabled=bool(r.raw.enabled),
            focused=bool(r.raw.focused), actions=r.actions, extra=extra,
        )
    if truncated and elements:
        first = next(iter(elements.values()))
        first.extra["truncated"] = True
    root_names = [r.name for r in recs if r.is_root]
    return FlattenResult(elements, truncated, visited, root_names)


# ---------------------------------------------------------------- orchestration


def read_snapshot(
    source: TreeSource,
    registry: ElementRegistry,
    *,
    max_elements: int = 400,
    budget_ms: float = 250.0,
    max_visit: int | None = None,
    include_extra_roots: bool = True,
    all_of_it: bool = False,
    clock: Callable[[], float] = now_ms,
) -> AXSnapshot:
    """Read the frontmost app's focused window into a snapshot (blocking; run in a thread)."""
    start = clock()
    front = source.frontmost()
    if front is None:
        registry.begin_read(None)
        return AXSnapshot(app="", window="", elements={}, taken_ms=start)
    pid, app = front
    window = source.window_root(pid)
    context = (pid, source.key(window) if window is not None else None)
    registry.begin_read(context)
    roots: list[Any] = [window] if window is not None else []
    if include_extra_roots:
        roots += source.extra_roots(pid)
    if max_visit is None:
        max_visit = max(200, max_elements * 6)
    res = flatten(
        roots, source, registry, max_elements=max_elements, deadline_ms=start + budget_ms,
        view_deadline_ms=start + budget_ms * _IN_VIEW, max_visit=max_visit, all_of_it=all_of_it, clock=clock,
    )
    registry.end_read()
    title = res.root_names[0] if (window is not None and res.root_names) else ""
    return AXSnapshot(app=app, window=title, elements=res.elements, taken_ms=start, pid=pid)


def find_element_id(
    source: TreeSource, registry: ElementRegistry, x: float, y: float, *, max_up: int = 12
) -> str | None:
    """Id of the element under (x, y): the hit element or its nearest registered ancestor."""
    node = source.element_at(x, y)
    steps = 0
    while node is not None and steps <= max_up:
        eid = registry.peek(source.key(node))
        if eid is not None:
            return eid
        node = source.parent(node)
        steps += 1
    return None
