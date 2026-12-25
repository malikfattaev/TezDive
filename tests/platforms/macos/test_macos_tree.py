import copy

import pytest

from vocenna.core.platform import diff_snapshots
from vocenna.core.types import Rect
from vocenna.platforms.macos.tree import (
    DictAdapter,
    ElementRegistry,
    RawNode,
    clean_text,
    element_priority,
    find_element_id,
    flatten,
    format_value,
    name_and_value,
    read_snapshot,
)


def node(role, key=None, children=(), pos=(0, 0), size=(10, 10), **kw):
    d = {"role": role, "position": pos, "size": size, "children": list(children), **kw}
    if key is not None:
        d["key"] = key
    return d


def notes_window():
    return node("AXWindow", "win", title="Notes", pos=(0, 0), size=(800, 600), children=[
        node("AXGroup", "g1", children=[  # empty layout group: skipped, children kept
            node("AXTextField", "title", title="Title", value="hello", pos=(20, 40), size=(400, 30),
                 actions=["AXConfirm"]),
            node("AXButton", "save", title="Save", pos=(440, 40), size=(80, 30), actions=["AXPress"]),
            node("AXButton", "icon", pos=(530, 40), size=(30, 30), actions=["AXPress"], children=[
                node("AXImage", "icon-img", description="Share"),
            ]),
        ]),
        node("AXScrollArea", "scroll", children=[
            node("AXTable", "table", description="Notes list", pos=(20, 90), size=(760, 480), children=[
                node("AXRow", "row1", pos=(20, 90), size=(760, 20), children=[
                    node("AXStaticText", "row1-text", value="Shopping"),
                ]),
            ]),
        ]),
        node("AXStaticText", "empty-text", value=""),
        node("AXTextField", "pw", subrole="AXSecureTextField", title="Password", value="hunter2",
             pos=(20, 580), size=(200, 20)),
    ])


def by_key(registry, res):
    return {registry.node_for(eid): el for eid, el in res.elements.items()}


def test_flatten_basic_structure():
    reg = ElementRegistry()
    reg.begin_read("ctx")
    res = flatten([notes_window()], DictAdapter(), reg)
    els = by_key(reg, res)
    assert set(els) == {"win", "title", "save", "icon", "table", "row1", "row1-text", "pw"}
    assert els["win"].role == "window" and els["win"].name == "Notes" and els["win"].parent is None
    # layout groups skipped: children attach to the window
    assert els["title"].parent == els["win"].id
    assert els["table"].parent == els["win"].id
    assert els["row1"].parent == els["table"].id
    assert els["row1-text"].parent == els["row1"].id
    assert els["row1-text"].role == "text" and els["row1-text"].name == "Shopping"
    assert els["title"].role == "textfield" and els["title"].value == "hello"
    assert els["title"].actions == ["confirm", "focus"]
    assert els["save"].actions == ["press"]
    assert els["save"].bounds == Rect(440, 40, 80, 30)
    assert els["save"].extra["ax_role"] == "AXButton"
    # image inside an unnamed button supplies its name and is not listed
    assert els["icon"].name == "Share"
    # secure fields never expose their value
    assert els["pw"].role == "securetextfield" and els["pw"].value == ""
    assert not res.truncated
    assert res.root_names == ["Notes"]


def test_reading_order_and_ids_sequential():
    reg = ElementRegistry()
    reg.begin_read("ctx")
    res = flatten([notes_window()], DictAdapter(), reg)
    keys = [reg.node_for(eid) for eid in res.elements]
    assert keys == ["win", "title", "save", "icon", "table", "row1", "row1-text", "pw"]
    assert list(res.elements) == [f"e{i}" for i in range(1, 9)]


def test_text_folded_into_web_link():
    tree = node("AXWindow", "w", size=(100, 100), children=[
        node("AXWebArea", "web", children=[
            node("AXLink", "link", actions=["AXPress"], children=[
                node("AXStaticText", "t1", value="Read"),
                node("AXGroup", "inner", children=[node("AXStaticText", "t2", value="more")]),
            ]),
            node("AXGroup", "div", actions=["AXPress"], children=[  # clickable div
                node("AXStaticText", "t3", value="Buy now"),
            ]),
        ]),
    ])
    reg = ElementRegistry()
    reg.begin_read(1)
    els = by_key(reg, flatten([tree], DictAdapter(), reg))
    assert els["link"].name == "Read more"
    assert "t1" not in els and "t2" not in els
    assert els["div"].role == "button" and els["div"].name == "Buy now"


def test_a_page_that_takes_clicks_anywhere_is_no_button():
    """24 Dec: a whole chat was one button, named by the first 200 letters of it."""
    tree = node("AXWindow", "w", size=(100, 100), children=[
        node("AXWebArea", "web", size=(100, 100), children=[
            node("AXGroup", "chat", size=(80, 100), actions=["AXPress"], children=[
                node("AXStaticText", "t1", value="The PR is open: #7"), node("AXStaticText", "t2", value="Tests pass")])])])
    reg = ElementRegistry()
    reg.begin_read(1)
    els = by_key(reg, flatten([tree], DictAdapter(), reg))
    assert "chat" not in els and [els[k].name for k in ("t1", "t2")] == ["The PR is open: #7", "Tests pass"]


def test_group_actions_ignored_outside_web():
    tree = node("AXWindow", "w", children=[
        node("AXGroup", "div", actions=["AXPress"], children=[node("AXButton", "b", title="OK")]),
    ])
    reg = ElementRegistry()
    reg.begin_read(1)
    els = by_key(reg, flatten([tree], DictAdapter(), reg))
    assert "div" not in els  # actions not fetched for groups outside web areas -> layout
    assert els["b"].parent == els["w"].id


def test_named_button_keeps_name_over_child_text():
    tree = node("AXWindow", "w", children=[
        node("AXButton", "b", title="Send", actions=["AXPress"], children=[
            node("AXStaticText", "t", value="Send message")]),
    ])
    reg = ElementRegistry()
    reg.begin_read(1)
    els = by_key(reg, flatten([tree], DictAdapter(), reg))
    assert els["b"].name == "Send" and "t" not in els


def test_ids_stable_across_reads_with_fresh_trees():
    reg = ElementRegistry()
    reg.begin_read(("pid", "win"))
    first = flatten([notes_window()], DictAdapter(), reg)
    reg.end_read()
    # a second read returns new node objects but the same keys (like AXUIElementRefs)
    tree2 = notes_window()
    tree2["children"][0]["children"].insert(0, node("AXButton", "new", title="New",
                                                    actions=["AXPress"]))
    tree2["children"][0]["children"][1]["value"] = "hello world"
    assert reg.begin_read(("pid", "win")) is False
    second = flatten([tree2], DictAdapter(), reg)
    reg.end_read()
    a, b = by_key(reg, first), by_key(reg, second)
    for k in a:
        assert a[k].id == b[k].id
    assert b["new"].id == "e9"  # new elements get fresh ids
    from vocenna.core.types import AXSnapshot
    diff = diff_snapshots(AXSnapshot("Notes", "Notes", first.elements),
                          AXSnapshot("Notes", "Notes", second.elements))
    assert [e.id for e in diff.added] == ["e9"]
    assert [e.id for e in diff.changed] == [a["title"].id]
    assert diff.removed == []


def test_registry_resets_on_context_change_without_reusing_ids():
    reg = ElementRegistry()
    reg.begin_read(("p1", "w1"))
    first = flatten([notes_window()], DictAdapter(), reg)
    assert reg.begin_read(("p2", "w1")) is True
    second = flatten([notes_window()], DictAdapter(), reg)
    assert not set(first.elements) & set(second.elements)
    assert reg.node_for("e1") is None


def test_registry_prunes_unseen_entries():
    reg = ElementRegistry(ttl_reads=2)
    reg.begin_read("c")
    eid = reg.id_for("gone")
    reg.end_read()
    reg.begin_read("c")
    reg.end_read()
    assert reg.node_for(eid) == "gone"  # seen 1 read ago
    reg.begin_read("c")
    reg.end_read()
    assert reg.node_for(eid) is None and reg.peek("gone") is None
    reg.begin_read("c")
    assert reg.id_for("gone") != eid


def test_registry_unhashable_keys_get_fresh_ids():
    reg = ElementRegistry()
    reg.begin_read("c")
    assert reg.id_for(["x"]) != reg.id_for(["x"])
    assert reg.peek(["x"]) is None


def test_registry_context_eq_errors_reset():
    class Weird:
        def __eq__(self, other):
            raise RuntimeError("boom")

        __hash__ = object.__hash__

    reg = ElementRegistry()
    reg.begin_read("c")
    reg.id_for("k")
    assert reg.begin_read(Weird()) is True


def test_cap_prefers_interactive_and_named_keeps_order():
    children = [node("AXStaticText", f"t{i}", value=f"text {i}") for i in range(10)]
    children += [node("AXButton", f"b{i}", title=f"B{i}", actions=["AXPress"]) for i in range(3)]
    children.insert(2, node("AXTextField", "focused", title="F", focused=True))
    tree = node("AXWindow", "w", title="Win", size=(1000, 1000), children=children)
    reg = ElementRegistry()
    reg.begin_read(1)
    res = flatten([tree], DictAdapter(), reg, max_elements=6)
    keys = [reg.node_for(e) for e in res.elements]
    assert keys == ["w", "t0", "focused", "b0", "b1", "b2"]


def test_offscreen_elements_rank_lower_and_are_flagged():
    tree = node("AXWindow", "w", pos=(0, 0), size=(100, 100), children=[
        node("AXButton", "far", title="Far", pos=(500, 500), size=(10, 10), actions=["AXPress"]),
        node("AXStaticText", "near", value="Near", pos=(10, 10), size=(10, 10)),
    ])
    reg = ElementRegistry()
    reg.begin_read(1)
    res = flatten([tree], DictAdapter(), reg, max_elements=2)
    els = by_key(reg, res)
    assert set(els) == {"w", "near"}
    res = flatten([tree], DictAdapter(), reg)
    assert by_key(reg, res)["far"].extra["offscreen"] is True


def test_what_is_scrolled_out_of_view_is_read_last_but_listed_in_its_place():
    """23 Dec: the old links of a long chat used the time up, and its message box was not read."""
    old = [node("AXGroup", f"m{i}", title=f"Message {i}", pos=(10, 10), size=(80, 1), children=[
        node("AXLink", f"l{i}", title=f"Link {i}", pos=(10, 10), size=(20, 1), actions=["AXPress"])]) for i in range(20)]
    tree = node("AXWindow", "w", pos=(0, 0), size=(100, 100), children=[
        *old, node("AXTextArea", "box", description="Message", pos=(10, 80), size=(80, 15))])
    reg = ElementRegistry()
    reg.begin_read(1)
    res = flatten([tree], DictAdapter(), reg, max_visit=25)
    assert res.truncated and "box" in by_key(reg, res)
    res = flatten([tree], DictAdapter(), reg)
    keys = [reg.node_for(e) for e in res.elements]
    assert keys[:3] == ["w", "m0", "l0"] and keys[-2:] == ["l19", "box"]
    assert res.elements[reg.peek("l0")].parent == reg.peek("m0")
    res = flatten([tree], DictAdapter(), reg, max_elements=2)
    assert set(by_key(reg, res)) == {"w", "box"}


@pytest.mark.parametrize("pressed", [[], ["AXPress"]])  # (a page may take clicks anywhere in the chat)
def test_unnamed_groups_scrolled_out_of_view_are_read_last_too(pressed):
    """24 Dec: 1100 of them held the old messages of a chat, and its message box was not read."""
    old = [node("AXGroup", f"g{i}", pos=(10, 10), size=(80, 1), children=[
        node("AXGroup", f"h{i}", pos=(10, 10), size=(80, 1), children=[
            node("AXButton", f"b{i}", title=f"Button {i}", pos=(10, 10), size=(20, 1), actions=["AXPress"])])])
        for i in range(20)]
    tree = node("AXWindow", "w", pos=(0, 0), size=(100, 100), children=[
        node("AXGroup", "chat", pos=(0, 0), size=(100, 70), actions=pressed, children=old),
        node("AXTextArea", "box", description="Message", pos=(10, 80), size=(80, 15))])
    reg = ElementRegistry()
    reg.begin_read(1)
    res = flatten([tree], DictAdapter(), reg, max_visit=25)
    assert res.truncated and "box" in by_key(reg, res)
    keys = [reg.node_for(e) for e in flatten([tree], DictAdapter(), reg).elements]
    assert [k for k in keys if k != "chat"] == ["w", *[f"b{i}" for i in range(20)], "box"]


def test_dropped_parent_relinks_to_kept_ancestor():
    tree = node("AXWindow", "w", children=[
        node("AXList", "list", description="L", children=[
            node("AXButton", "b", title="B", actions=["AXPress"]),
        ]),
        *[node("AXStaticText", f"t{i}", value="x") for i in range(5)],
    ])
    reg = ElementRegistry()
    reg.begin_read(1)
    els = by_key(reg, flatten([tree], DictAdapter(), reg, max_elements=2))
    assert set(els) == {"w", "b"}
    assert els["b"].parent == els["w"].id


def test_zero_size_and_invalid_nodes_skipped():
    tree = node("AXWindow", "w", children=[
        node("AXButton", "hidden", title="Hidden", size=(0, 0), children=[
            node("AXButton", "inner", title="Inner", actions=["AXPress"])]),
        node("AXButton", "dead", title="Dead", valid=False),
    ])
    reg = ElementRegistry()
    reg.begin_read(1)
    els = by_key(reg, flatten([tree], DictAdapter(), reg))
    assert set(els) == {"w", "inner"}


def test_cycles_do_not_loop():
    a = node("AXGroup", "a", title="A")
    b = node("AXGroup", "b", title="B", children=[a])
    a["children"].append(b)
    tree = node("AXWindow", "w", children=[a])
    reg = ElementRegistry()
    reg.begin_read(1)
    res = flatten([tree], DictAdapter(), reg)
    assert len(res.elements) == 3


def test_max_visit_and_deadline_truncate():
    tree = node("AXWindow", "w", children=[node("AXButton", f"b{i}", title=str(i)) for i in range(50)])
    reg = ElementRegistry()
    reg.begin_read(1)
    res = flatten([tree], DictAdapter(), reg, max_visit=10)
    assert res.truncated and res.visited == 10 and len(res.elements) == 10
    assert next(iter(res.elements.values())).extra["truncated"] is True

    t = iter(range(1000))
    res = flatten([tree], DictAdapter(), reg, deadline_ms=5, clock=lambda: next(t))
    assert res.truncated and res.visited == 6


def test_what_is_in_view_is_read_whole_and_what_is_not_may_wait():
    far = node("AXGroup", "far", pos=(0, -900), size=(50, 50), title="old", children=[
        node("AXButton", f"o{i}", title=f"o{i}", pos=(0, -900)) for i in range(20)])
    tree = node("AXWindow", "w", size=(800, 600), children=[
        far, *(node("AXButton", f"b{i}", title=str(i)) for i in range(20)), node("AXTextArea", "box", title="Message")])
    reg, t = ElementRegistry(), iter(range(1000))
    reg.begin_read(1)
    res = flatten([tree], DictAdapter(), reg, deadline_ms=10, view_deadline_ms=40, clock=lambda: next(t))
    names = {e.name for e in res.elements.values()}
    assert res.truncated and {"0", "19", "Message"} <= names and "o0" not in names


def test_value_truncation_and_formatting():
    raw = RawNode(key=1, role="AXTextArea", value="x" * 50)
    _name, value, trunc = name_and_value(raw, "textfield", max_value=10)
    assert value == "x" * 10 + "…" and trunc
    assert format_value(True) == "1" and format_value(0) == "0" and format_value(0.5) == "0.5"
    assert format_value(object()) == "" and format_value(None) == ""
    assert clean_text("  a\n  b  ", 10) == "a b" and clean_text(None, 5) == ""


def test_name_fallbacks():
    assert name_and_value(RawNode(1, placeholder="Search"), "textfield")[0] == "Search"
    assert name_and_value(RawNode(1, help="Close tab"), "button")[0] == "Close tab"
    assert name_and_value(RawNode(1, title="T", description="D"), "button")[0] == "T"
    assert name_and_value(RawNode(1, description="D"), "button")[0] == "D"


def test_element_priority_order():
    kw = {"focused": False, "offscreen": False, "is_root": False}
    assert element_priority("window", "", "", [], focused=False, offscreen=False, is_root=True) == 0
    assert element_priority("button", "", "", [], **kw) == 1
    assert element_priority("text", "hi", "", [], **kw) == 2
    assert element_priority("list", "", "", [], **kw) == 3
    assert element_priority("button", "", "", [], focused=False, offscreen=True, is_root=False) == 4


# ---------------------------------------------------------------- orchestration with a fake source


class FakeSource(DictAdapter):
    def __init__(self, app="Notes", pid=42, window=None, menus=(), hit=None, parents=None):
        self.app, self.pid = app, pid
        self.window = window
        self.menus = list(menus)
        self.hit = hit
        self.parents = parents or {}

    def frontmost(self):
        return None if self.app is None else (self.pid, self.app)

    def window_root(self, pid):
        return self.window

    def extra_roots(self, pid):
        return self.menus

    def element_at(self, x, y):
        return self.hit

    def parent(self, n):
        return self.parents.get(self.key(n))


def test_read_snapshot_includes_context_menus():
    menu = node("AXMenu", "menu", pos=(900, 100), size=(100, 50), children=[
        node("AXMenuItem", "copy", title="Copy", pos=(900, 100), size=(100, 20), actions=["AXPress"])])
    src = FakeSource(window=notes_window(), menus=[menu])
    reg = ElementRegistry()
    snap = read_snapshot(src, reg)
    assert snap.app == "Notes" and snap.window == "Notes" and snap.pid == 42
    names = {e.name: e for e in snap.elements.values()}
    assert names["Copy"].role == "menuitem"
    assert "offscreen" not in names["Copy"].extra  # clipped to its own root (the menu)


def test_read_snapshot_stable_then_reset_on_window_change():
    src = FakeSource(window=notes_window())
    reg = ElementRegistry()
    s1 = read_snapshot(src, reg)
    src.window = copy.deepcopy(src.window)  # same keys, new objects
    s2 = read_snapshot(src, reg)
    assert list(s1.elements) == list(s2.elements)
    src.window = node("AXWindow", "other-win", title="Other", size=(100, 100))
    s3 = read_snapshot(src, reg)
    assert s3.window == "Other" and not set(s3.elements) & set(s1.elements)
    assert diff_snapshots(s2, s3).app_changed


def test_read_snapshot_no_frontmost_or_window():
    reg = ElementRegistry()
    snap = read_snapshot(FakeSource(app=None), reg)
    assert snap.app == "" and snap.elements == {}
    snap = read_snapshot(FakeSource(window=None), reg)
    assert snap.app == "Notes" and snap.window == "" and snap.elements == {}


def test_find_element_id_walks_up_to_registered_ancestor():
    win = notes_window()
    src = FakeSource(window=win)
    reg = ElementRegistry()
    snap = read_snapshot(src, reg)
    save_id = next(e.id for e in snap.elements.values() if e.name == "Save")
    src.hit = {"key": "save"}
    assert find_element_id(src, reg, 1, 1) == save_id
    # hit an unregistered child (the image folded into the icon button) -> its parent
    icon_id = next(e.id for e in snap.elements.values() if e.name == "Share")
    src.hit = {"key": "icon-img"}
    src.parents = {"icon-img": {"key": "icon"}}
    assert find_element_id(src, reg, 1, 1) == icon_id
    src.hit = {"key": "elsewhere"}
    src.parents = {}
    assert find_element_id(src, reg, 1, 1) is None
    src.hit = None
    assert find_element_id(src, reg, 1, 1) is None


def test_window_buttons_named_from_subrole():
    # Found on a real Mac: Finder's traffic lights have no title or description.
    assert name_and_value(RawNode(1, subrole="AXCloseButton"), "button")[0] == "close window"
    assert name_and_value(RawNode(1, subrole="AXMinimizeButton"), "button")[0] == "minimize window"
    zoom = RawNode(1, subrole="AXFullScreenButton", help="this button also has an action to zoom the window")
    assert name_and_value(zoom, "button")[0] == "full screen"
    assert name_and_value(RawNode(1, title="Save", subrole="AXCloseButton"), "button")[0] == "Save"
