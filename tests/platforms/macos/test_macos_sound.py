"""The volume script; nothing is run: it would change the owner's sound."""

import pytest

from tezdive.platforms.macos import sound


@pytest.mark.parametrize("direction, amount, first_line", [
    ("", 10, "set volume output volume (10) without output muted"),
    ("down", 20, "set volume output volume ((output volume of (get volume settings)) - 20) without output muted"),
    ("up", 20, "set volume output volume ((output volume of (get volume settings)) + 20) without output muted"),
    ("mute", 0, "set volume output muted true"), ("unmute", 0, "set volume output muted false"),
])
def test_the_volume_script(direction, amount, first_line):
    assert sound.volume_script(direction, amount).split("\n")[0] == first_line


@pytest.mark.parametrize("said, ok", [("40\n", True), ("missing value\n", False)])
def test_a_device_without_a_volume_is_said_to_have_none(monkeypatch, said, ok):
    monkeypatch.setattr(sound.subprocess, "run", lambda *a, **k: sound.subprocess.CompletedProcess(a, 0, said, ""))
    assert sound.set_volume("", 40)[0] is ok
