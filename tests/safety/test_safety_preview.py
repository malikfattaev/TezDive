import pytest

from vocenna.core.protocol import parse_line
from vocenna.core.types import AXSnapshot, Rect, UIElement
from vocenna.safety import RuleSafetyGate


def _snap():
    els = [
        UIElement("e1", "button", "Send", bounds=Rect(0, 0, 50, 20)),
        UIElement("e2", "textfield", "To", focused=True),
        UIElement("e3", "button", ""),
        UIElement("e4", "textfield", "", extra={"placeholder": "Subject"}),
    ]
    return AXSnapshot("Mail", "New Message", {e.id: e for e in els})


@pytest.mark.parametrize(
    "line,expected",
    [
        ("click #e1", "Click 'Send' in Mail"),
        ("double_click #e1", "Double-click 'Send' in Mail"),
        ("right_click #e1", "Right-click 'Send' in Mail"),
        ("click @10,10", "Click 'Send' in Mail"),
        ("click @500,500", "Click point (500, 500) in Mail"),
        ('click "the blue Send button"', "Click 'the blue Send button' in Mail"),
        ("click #e3", "Click button #e3 in Mail"),
        ("click #e77", "Click #e77 in Mail"),
        ('type "bob@example.com"', "Type \"bob@example.com\" into 'To' in Mail"),
        ('type "Hi" into #e4', "Type \"Hi\" into 'Subject' in Mail"),
        ("key cmd+shift+d", "Press Cmd+Shift+D in Mail"),
        ("key enter", "Press Enter in Mail"),
        ('open "Terminal"', "Open 'Terminal'"),
        ("scroll down 5", "Scroll down 5 in Mail"),
        ("scroll up 2 on #e2", "Scroll up 2 on 'To' in Mail"),
        ("drag #e1 to @300,300", "Drag 'Send' to point (300, 300) in Mail"),
        ("wait 500", "Wait 500 ms"),
        ('say "Sending now"', 'Say "Sending now"'),
        ('done "Sent"', 'Finish: "Sent"'),
        ("move #e1", "Move the pointer to 'Send' in Mail"),
    ],
)
def test_preview(line, expected):
    assert RuleSafetyGate().preview(parse_line(line), _snap()) == expected


def test_preview_without_snapshot_and_long_text():
    g = RuleSafetyGate()
    assert g.preview(parse_line("click #e1")) == "Click #e1"
    p = g.preview(parse_line('type "' + "word " * 40 + '"'))
    assert p.startswith('Type "word word') and p.endswith('…"') and len(p) < 80


def test_decision_carries_preview():
    d = RuleSafetyGate().assess(parse_line("click #e1"), _snap())
    assert d.preview == "Click 'Send' in Mail"
