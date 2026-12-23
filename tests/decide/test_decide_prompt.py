from tezdive.core.platform import diff_snapshots
from tezdive.core.protocol import parse_line
from tezdive.core.types import AXDiff, AXSnapshot, Rect, UIElement
from tezdive.decide.prompt import (
    SCREENSHOT_REQUEST,
    VERB_EXAMPLES,
    ScreenshotPolicy,
    build_system_prompt,
    build_turn_text,
    estimate_tokens,
    format_element,
    render_diff,
    render_snapshot,
)
from tezdive.platforms.fake import demo_elements


def demo_snapshot() -> AXSnapshot:
    return AXSnapshot("Notes", "Untitled", demo_elements())


# ---------------------------------------------------------------- system prompt


def test_system_prompt_lists_every_verb_with_parseable_example():
    text = build_system_prompt("macos")
    for verb in ["click", "double_click", "right_click", "move", "drag", "scroll", "type", "key",
                 "open", "wait", "say", "ask", "done"]:
        assert f"\n  {verb} " in text, verb
    for _, example in VERB_EXAMPLES:
        assert parse_line(example.format(mod="cmd")) is not None
    assert SCREENSHOT_REQUEST in text
    assert "ONE COMMAND PER LINE" in text
    assert "macOS" in text and "key cmd+a" in text
    assert "Platform: macos. Shortcuts use cmd (cmd+c copy" in text


def test_system_prompt_uses_ctrl_off_mac_and_extra_rules():
    text = build_system_prompt("linux", extra_rules="In Excel, use F2 to edit a cell.")
    assert "key ctrl+shift+t" in text and "key cmd+" not in text
    assert "Platform: linux. Shortcuts use ctrl (ctrl+c copy, ctrl+v paste, ctrl+t new tab)." in text
    assert text.rstrip().endswith("In Excel, use F2 to edit a cell.")


def test_system_prompt_is_small():
    # it is sent (cached) every turn: keep it small (cached: drawing, faces, canvas, windows took it past 1.5k)
    assert estimate_tokens(build_system_prompt()) < 2900


# ---------------------------------------------------------------- rendering


def test_render_snapshot_exact():
    assert render_snapshot(demo_snapshot()) == (
        'App: Notes | Window: "Untitled"\n'
        '#e1 window "Notes" [0,0 800x600]\n'
        ' #e2 textfield "Title" [20,40 400x30]\n'
        ' #e3 button "Save" [440,40 80x30]\n'
        ' #e4 button "Delete note" [540,40 120x30]\n'
        ' #e5 list "Notes list" [20,90 760x480]'
    )


def test_format_element_flags():
    el = UIElement("e9", "textfield", "To", value="ana@x.com\nmore", bounds=Rect(1.4, 2.6, 30, 10),
                   focused=True, enabled=False)
    assert format_element(el) == '#e9 textfield "To" [1,3 30x10] value="ana@x.com more" focused disabled'
    assert format_element(UIElement("e1", "group")) == "#e1 group"
    long = UIElement("e2", "text", "x" * 200)
    assert len(format_element(long)) < 100 and format_element(long).endswith('…"')


def test_indent_follows_parent_depth():
    els = {
        "e1": UIElement("e1", "window", "W"),
        "e2": UIElement("e2", "group", "", parent="e1"),
        "e3": UIElement("e3", "button", "OK", parent="e2"),
    }
    lines = render_snapshot(AXSnapshot("A", "W", els)).splitlines()
    assert lines[1].startswith("#e1") and lines[2].startswith(" #e2") and lines[3].startswith("  #e3")


def test_budget_drops_least_useful_first_and_keeps_order():
    els = {"e1": UIElement("e1", "window", "Big")}
    for i in range(2, 300):
        els[f"e{i}"] = UIElement(f"e{i}", "group", "", bounds=Rect(0, 0, 10, 10), parent="e1")
    els["e300"] = UIElement("e300", "button", "Send", bounds=Rect(5, 5, 10, 10), parent="e1")
    els["e301"] = UIElement("e301", "textfield", "Body", focused=True, parent="e1")
    out = render_snapshot(AXSnapshot("Mail", "New", els), budget_tokens=200)
    assert estimate_tokens(out) <= 220
    assert '#e300 button "Send"' in out and "#e301 textfield" in out and "#e1 window" in out
    assert "less important elements not shown" in out
    body = [ln.strip() for ln in out.splitlines()[1:-1]]
    ids = [int(ln.split()[0][2:]) for ln in body]
    assert ids == sorted(ids)  # reading order kept


def test_offscreen_and_zero_size_rank_lower():
    els = {
        "e1": UIElement("e1", "button", "Visible", bounds=Rect(10, 10, 50, 20)),
        "e2": UIElement("e2", "button", "Offscreen", bounds=Rect(5000, 10, 50, 20)),
        "e3": UIElement("e3", "button", "Zero", bounds=Rect(10, 10, 0, 0)),
    }
    out = render_snapshot(AXSnapshot("A", "W", els), budget_tokens=40, screen=(800, 600))
    assert "Visible" in out and "Offscreen" not in out and "Zero" not in out


def test_render_diff_exact():
    old = demo_snapshot()
    new_els = demo_elements()
    new_els["e2"].value = "Groceries"
    new_els["e2"].focused = True
    del new_els["e4"]
    new_els["e6"] = UIElement("e6", "button", "Done", bounds=Rect(700, 40, 60, 30), parent="e1")
    new = AXSnapshot("Notes", "Untitled", new_els)
    assert render_diff(diff_snapshots(old, new), new) == (
        'Changes. App: Notes | Window: "Untitled"\n'
        '+  #e6 button "Done" [700,40 60x30]\n'
        '~  #e2 textfield "Title" [20,40 400x30] value="Groceries" focused\n'
        "- #e4"
    )


def test_render_diff_empty_mentions_focus():
    snap = demo_snapshot()
    snap.elements["e2"].focused = True
    out = render_diff(AXDiff(), snap)
    assert "(no change in the accessibility tree)" in out


def test_render_diff_falls_back_to_full_tree():
    snap = demo_snapshot()
    out = render_diff(AXDiff(added=list(snap.elements.values()), app_changed=True), snap)
    assert out.startswith("(screen changed a lot: full tree)") and "#e5 list" in out


# ---------------------------------------------------------------- screenshots + turn text


def test_screenshot_policy():
    pol = ScreenshotPolicy(min_elements=3)
    rich = demo_snapshot()
    canvas = AXSnapshot("Figma", "Design", {"e1": UIElement("e1", "window", "Design"),
                                             "e2": UIElement("e2", "group")})
    assert not pol.should_attach(rich)
    assert pol.should_attach(canvas)
    assert pol.should_attach(rich, requested=True)
    assert pol.should_attach(rich, after_failure=True)
    assert not ScreenshotPolicy(min_elements=3, after_failure=False).should_attach(rich, after_failure=True)
    assert pol.should_attach(None)


def test_build_turn_text():
    t = build_turn_text(observation="App: X", task="do it", user_notes=["use the red one"],
                        results=["ok: click #e1"], screenshot_attached=True)
    assert t == (
        "Task: do it\n\nUser (new instruction, takes priority): use the red one\n\n"
        "Results of your last commands:\nok: click #e1\n\nScreen:\nApp: X\n\n"
        "A screenshot of the screen is attached."
    )


def test_all_open_windows_are_listed_in_both_kinds_of_view():
    from tezdive.core.types import AXDiff, AXSnapshot, UIElement, WindowInfo
    from tezdive.decide.prompt import render_diff, render_snapshot

    snap = AXSnapshot("Google Chrome", "Maps", {"e1": UIElement("e1", "button", "Go")}, windows=[
        WindowInfo("w1", "Google Chrome", "Maps", where="top-left"),
        WindowInfo("w2", "Google Chrome", "Pixabay", where="top-right")])
    for text in (render_snapshot(snap), render_diff(AXDiff(), snap)):
        assert '#w1 Google Chrome "Maps" (top-left)' in text and '#w2 Google Chrome "Pixabay" (top-right)' in text


def test_the_page_keeps_the_rules_and_the_score():
    # a real run got who-beats-whom wrong in 2 of 10 rounds: the model reads hands, the page does the rest
    text = build_system_prompt()
    assert "never write a scoreboard or a score yourself" in text and "TezDive.rps(" in text
