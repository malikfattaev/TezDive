from tezdive.core.platform import diff_snapshots
from tezdive.core.protocol import parse_line
from tezdive.core.types import AXDiff, AXSnapshot, Rect, UIElement
from tezdive.decide.prompt import (
    SCREENSHOT_REQUEST,
    TOPICS,
    VERB_EXAMPLES,
    ScreenshotPolicy,
    build_system_prompt,
    build_turn_text,
    estimate_tokens,
    format_element,
    help_text,
    render_diff,
    render_snapshot,
    worth_listing,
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
    assert len(build_system_prompt()) < 7500


def test_what_is_seldom_needed_is_told_when_asked_for():
    text = build_system_prompt("macos")
    for name, topic in TOPICS.items():
        assert f"    {name}: {topic.about}" in text
        assert topic.text[:40] not in text and topic.text[:40] in help_text(f" {name.upper()} ")
        for _, example in topic.verbs:
            assert parse_line(example) is not None
    assert "key cmd+shift+g" in help_text("files") and "key ctrl+shift+g" in help_text("files", "linux")
    assert help_text("cooking") == "Help topics: teach, draw, canvas, files"


def test_a_description_is_offered_as_a_target_only_when_something_can_find_it():
    assert "the blue Save button" in build_system_prompt() and "the blue Save button" not in build_system_prompt(pointer=False)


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
    out = render_snapshot(AXSnapshot("A", "W", els), budget_tokens=55, screen=(800, 600))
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


def chat(first=0, unread=1):
    """A chat 3000 points long in a window of 600, with `first` points of it above the window."""
    els = [UIElement("e1", "window", "Chat", bounds=Rect(0, 34, 800, 600)),
           UIElement("e2", "list", "Messages", bounds=Rect(200, 34 - first, 600, 3000), parent="e1"),
           UIElement("e3", "text", "Ana, see you, 10:05", bounds=Rect(0, 40, 200, 60), parent="e1"),
           UIElement("e4", "other", "Ana", bounds=Rect(0, 40, 200, 60), parent="e3")]
    els += [UIElement(f"e{10 + i}", "text", f"message {i}", bounds=Rect(200, 34 - first + 100 * i, 600, 90), parent="e2")
            for i in range(30)]
    els.append(UIElement("e90", "button", "Load more", bounds=Rect(200, 2900 - first, 600, 90), parent="e2"))
    return AXSnapshot("Chat", f"Ana ({unread})", {e.id: e for e in els})


def test_what_cannot_be_seen_or_is_said_twice_is_not_listed():
    out = render_snapshot(chat())
    assert '"message 5"' in out and '"message 6"' not in out  # scrolled out of the window
    assert '"Load more"' in out  # but what can be pressed can be pressed from here
    assert "#e3 " in out and "#e4 " not in out  # "Ana" is in the name of the row above it


def test_scrolling_lists_what_came_into_view_and_counts_what_moved():
    old, new = worth_listing(chat()), worth_listing(chat(first=300))
    out = render_diff(diff_snapshots(old, new), chat(first=300), before=old)
    assert '"message 6"' in out and '"message 8"' in out and '"message 4"' not in out
    assert "elements only moved" in out and "- #e10 #e11" in out


def test_another_number_in_the_title_is_not_another_window():
    """23 Dec: the title of a chat program counts unread messages; the whole window was sent again for each."""
    diff = diff_snapshots(chat(unread=1), chat(unread=2))
    assert not diff.app_changed and diff.empty
    assert diff_snapshots(chat(), AXSnapshot("Chat", "Settings", {"e200": UIElement("e200", "button", "OK")})).app_changed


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
        "Task: do it\n\nUser: use the red one\n\n"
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
    text = help_text("canvas")
    assert "never write a scoreboard or a score yourself" in text and "TezDive.rps(" in text


def test_a_picture_comes_with_a_request_only_when_the_list_does_not_tell():
    def window(*boxes):
        els = {"w": UIElement("w", "window", "W", bounds=Rect(0, 0, 800, 800))}
        els |= {f"e{i}": UIElement(f"e{i}", "text", f"T{i}", bounds=Rect(*b)) for i, b in enumerate(boxes)}
        return AXSnapshot("A", "W", els)

    policy = ScreenshotPolicy()
    chat = window(*((300, 50 * i, 400, 40) for i in range(16)))
    browser = window(*((40 * i, 0, 40, 40) for i in range(20)))  # its own buttons, and nothing of the page
    camera = window(*((100 * i, 740, 80, 50) for i in range(8)))  # a row of buttons under a live picture
    assert policy.is_told(chat) and not policy.is_told(browser) and not policy.is_told(camera)
    assert not policy.should_attach(chat, first=True, words="ответь ему, что я еду")
    assert policy.should_attach(chat, first=True, words="что там на фотографии?")
    assert policy.should_attach(browser, first=True, words="ответь ему, что я еду")
    assert policy.should_attach(camera, first=True, words="начинай по слову «давай»")
    assert not policy.should_attach(browser, words="что там на фотографии?")  # it has seen it by now
