import pytest

from tezdive.core.keys import KeyCombo, parse_combo


@pytest.mark.parametrize(
    "text,expected",
    [
        ("cmd+shift+t", KeyCombo(("cmd", "shift"), "t")),
        ("Shift+Command+T", KeyCombo(("cmd", "shift"), "t")),
        ("enter", KeyCombo((), "enter")),
        ("return", KeyCombo((), "enter")),
        ("ctrl+alt+delete", KeyCombo(("ctrl", "alt"), "delete")),
        ("option+left", KeyCombo(("alt",), "left")),
        ("cmd++", KeyCombo(("cmd",), "+")),
        ("esc", KeyCombo((), "escape")),
    ],
)
def test_parse(text, expected):
    assert parse_combo(text) == expected


@pytest.mark.parametrize("bad", ["", "hyper+x", "cmd+banana"])
def test_bad(bad):
    with pytest.raises(ValueError):
        parse_combo(bad)
