import pytest

from tezdive.core.platform import diff_snapshots
from tezdive.core.protocol import LineAssembler, ParseError, format_action, parse_line
from tezdive.core.types import ActionKind, AXSnapshot, Point
from tezdive.platforms.fake import demo_elements


@pytest.mark.parametrize(
    "line",
    [
        "click #e12",
        "double_click @120,340",
        'right_click "the blue Save button"',
        "move #e3",
        'drag #e1 to "the trash icon"',
        "scroll down 5",
        'quit "Telegram"',
        "quit",
        "scroll up 3 on #e5",
        "scroll to #e5",
        'scroll to "Failed checks"',
        'type "hello \\"world\\""',
        'type "abc" into #e2',
        "key cmd+shift+t",
        'open "Slack"',
        "wait 250",
        'say "Opening Slack"',
        'ask "Which channel?"',
        'done "Sent the message"',
    ],
)
def test_roundtrip(line):
    a = parse_line(line)
    assert a is not None
    again = parse_line(format_action(a))
    assert again.kind == a.kind and again.target == a.target and again.text == a.text


def test_targets():
    assert parse_line("click #e7").target.element == "e7"
    assert parse_line("click @10.5,20").target.point == Point(10.5, 20)
    assert parse_line('click "Send"').target.description == "Send"


def test_comments_and_blank():
    assert parse_line("") is None
    assert parse_line("   // thinking") is None


@pytest.mark.parametrize("bad", ["click", "fly away", "scroll sideways", "scroll to", "scroll to @1,2", "type hello", "wait soon", "click e12"])
def test_errors(bad):
    with pytest.raises(ParseError):
        parse_line(bad)


def test_scroll_defaults():
    a = parse_line("scroll down")
    assert a.kind == ActionKind.SCROLL and a.amount == 8 and a.direction == "down"


def test_line_assembler_streams():
    la = LineAssembler()
    assert la.feed("click #e") == []
    assert la.feed("1\nty") == ["click #e1"]
    assert la.feed('pe "x"\n') == ['type "x"']
    assert la.feed('done "ok"') == []
    assert la.flush() == ['done "ok"']


def test_diff():
    a = AXSnapshot("Notes", "w", demo_elements())
    els = demo_elements()
    els["e2"].value = "hi"
    del els["e4"]
    b = AXSnapshot("Notes", "w", els)
    d = diff_snapshots(a, b)
    assert [e.id for e in d.changed] == ["e2"] and d.removed == ["e4"] and not d.app_changed
    assert diff_snapshots(None, b).app_changed


def test_find_line_and_search():
    from tezdive.core.platform import search_snapshot
    from tezdive.core.protocol import format_action, parse_line
    from tezdive.core.types import ActionKind, AXSnapshot, UIElement

    a = parse_line('find "Population density"')
    assert a.kind == ActionKind.FIND and a.text == "Population density"
    assert parse_line(format_action(a)).text == "Population density"

    names = ["Tokyo", "Population (2023)", "14,094,034", "Density", "6,363/km2", "Metro", "37,468,000",
             "History", "The population grew quickly"]
    snap = AXSnapshot("Safari", "Tokyo", {f"e{i}": UIElement(f"e{i}", "text", n) for i, n in enumerate(names)})
    found = search_snapshot(snap, "population", after=2)
    assert found[0] == "Population (2023) | then: 14,094,034 | Density"
    assert found[1].startswith("The population grew quickly")
    assert search_snapshot(snap, "POPULATION 2023", after=1) == ["Population (2023) | then: 14,094,034"]
    assert search_snapshot(snap, "zebra") == []


def test_show_line():
    from tezdive.core.protocol import format_action, parse_line
    from tezdive.core.types import ActionKind

    a = parse_line('show #e12 "Click Format to open the text styles"')
    assert a.kind == ActionKind.SHOW and a.target.element == "e12" and a.text.startswith("Click Format")
    assert parse_line(format_action(a)).text == a.text
    b = parse_line('show "Look at the toolbar at the top"')
    assert b.kind == ActionKind.SHOW and b.target is None
    assert format_action(b) == 'show "Look at the toolbar at the top"'


def _salvaged(text: str) -> list[str]:
    from tezdive.core.protocol import ToolCallSalvage

    salvage, out = ToolCallSalvage(), []
    for line in text.splitlines():
        out += salvage.feed(line)
    return out + salvage.flush()


def test_tool_call_syntax_becomes_protocol_lines():
    # What a real model wrote in about one planner call in ten, instead of plain lines.
    text = (
        '<function_calls>\n<invoke name="click">\n<parameter name="target">#e2582</parameter>\n</invoke>\n'
        '<invoke name="type">\n<parameter name="text">Tokyo: 14,254,039\nDelhi: 16</parameter>\n'
        '<parameter name="target">#e7</parameter>\n</invoke>\n'
        '<invoke name="done">\n<parameter name="summary">"Created the list."</parameter>\n</invoke>\n</function_calls>'
    )
    lines = _salvaged(text)
    assert lines[0] == "click #e2582"
    assert lines[1].startswith('type "Tokyo: 14,254,039') and lines[1].endswith("into #e7")
    assert lines[2] == 'done "Created the list."'
    for line in (lines[0], lines[2]):
        parse_line(line)  # each is a valid command


def test_tool_call_on_one_line_cut_off_and_ordinary_lines():
    assert _salvaged('<invoke name="click"><parameter name="target">#e12</parameter></invoke>') == ["click #e12"]
    assert _salvaged('<invoke name="key">\n<parameter name="combo">cmd+n') == ["key cmd+n"]  # stream ended early
    assert _salvaged('<invoke name="drag">\n<parameter name="from">#e1</parameter>\n<parameter name="to">#e9</parameter>\n</invoke>') == ["drag #e1 to #e9"]
    assert _salvaged('click #e3\ntype "a < b" into #e4') == ["click #e3", 'type "a < b" into #e4']
    # a made-up call name wrapping an ordinary line must not swallow it (seen with "// screenshot")
    assert _salvaged('<invoke name="x">// screenshot') == ["// screenshot"]
    # the value on its own line, and a value that runs over several lines
    assert _salvaged('<invoke name="click">\n<parameter name="target">\n#e69\n</parameter>\n</invoke>') == ["click #e69"]
    assert _salvaged('<invoke name="type">\n<parameter name="text">one\ntwo</parameter>\n</invoke>') == ['type "one\\ntwo"']
    assert _salvaged('<invoke name="open">Calculator</invoke>') == ['open "Calculator"']



def test_draw_and_faces_lines_round_trip():
    from tezdive.core.protocol import format_action
    from tezdive.core.types import ActionKind

    for line in ('draw circle #e12 "Click here" red', 'draw label #face1 "Sam"',
                 'draw arrow #e3 to #e9 "this feeds that"', "draw underline #e4 green",
                 "draw line @10,10 @50,80 @120,40 blue", "draw clear", "faces", "draw box @300,200"):
        action = parse_line(line)
        assert action is not None and format_action(action) == line
    tag = parse_line('draw tag #face2 "Ana" in blue')  # everyday words for the same thing
    assert (tag.kind, tag.shape, tag.target.element, tag.text, tag.colour) == (
        ActionKind.DRAW, "label", "face2", "Ana", "blue")
    for bad in ("draw label #face1", "draw blob #e1", "draw line @1,2", "draw"):
        with pytest.raises(ParseError):
            parse_line(bad)


def test_canvas_blocks_become_one_line_and_need_no_escaping():
    from tezdive.core.protocol import CanvasBlocks, format_action
    from tezdive.core.types import ActionKind

    blocks, out = CanvasBlocks(), []
    text = (
        'open "Photo Booth"\ncanvas timer\n```html\n<div id="t" class=\'big\'>3</div>\n'
        '<script>\nlet n = 3;\n// click here is not a command inside a block\n</script>\n```\nend canvas\n'
        'canvas tag at #face1\n<b>Sam</b>\nend canvas\ncanvas update\nt.textContent = "5"\nend canvas\n'
        'canvas clear timer\ndone "ok"'
    )
    for line in text.splitlines():
        out += blocks.feed(line)
    out += blocks.flush()
    actions = [parse_line(line) for line in out]
    assert [(a.kind, a.shape, a.name) for a in actions[1:5]] == [
        (ActionKind.CANVAS, "set", "timer"), (ActionKind.CANVAS, "set", "tag"),
        (ActionKind.CANVAS, "update", ""), (ActionKind.CANVAS, "clear", "timer")]
    assert actions[1].text.startswith('<div id="t" class=\'big\'>3</div>') and "```" not in actions[1].text
    assert actions[2].target.element == "face1" and actions[3].text == 't.textContent = "5"'
    assert all(parse_line(format_action(a)).text == a.text for a in actions)
    # an answer cut off before "end canvas" still shows what there is
    cut = CanvasBlocks()
    assert cut.feed("canvas score") == [] and cut.feed("<b>1 - 0</b>") == []
    assert parse_line(cut.flush()[0]).text == "<b>1 - 0</b>"


def test_empty_tool_calls_are_dropped_and_counted():
    from tezdive.core.protocol import ToolCallSalvage

    salvage = ToolCallSalvage()
    out = []
    for line in ('<invoke name="open">\n</invoke>\n' * 4 + '<invoke name="open">\n<parameter name="app">Photo Booth'
                 '</parameter>\n</invoke>').splitlines():
        out += salvage.feed(line)
    assert out == ['open "Photo Booth"'] and salvage.empty == 4


def test_window_lines():
    from tezdive.core.protocol import format_action
    from tezdive.core.types import ActionKind

    for line in ("window top-left", "window full", 'window minimize "Photo Booth"'):
        a = parse_line(line)
        assert a.kind == ActionKind.WINDOW and format_action(a) == line
    assert parse_line("window maximise").shape == "full"
    for bad in ("window", "window sideways", "window left right"):
        with pytest.raises(ParseError):
            parse_line(bad)
    keep = parse_line('canvas clock keep "<b>9</b>"')
    assert keep.keep and keep.target is None and format_action(keep) == 'canvas clock keep "<b>9</b>"'


def test_windows_by_id_and_pages_in_their_own_window():
    from tezdive.core.protocol import format_action

    for line in ("window front #w3", "window close #w12", 'window top-right "https://pixabay.com"'):
        assert format_action(parse_line(line)) == line
    assert parse_line("window front #w3").target.element == "w3"
