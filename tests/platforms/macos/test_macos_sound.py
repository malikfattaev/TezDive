"""The volume script and what is made of its answer; nothing is run: it would change the owner's sound."""

import pytest

from vocenna.platforms.macos import sound


@pytest.mark.parametrize("direction, amount, line", [
    ("", 10, "set want to 10"), ("down", 20, "set want to was - 20"), ("up", 20, "set want to was + 20"),
    ("mute", 0, "set volume output muted true"), ("unmute", 0, "set volume output muted false"),
])
def test_the_volume_script(direction, amount, line):
    assert sound.volume_script(direction, amount).split("\n")[1] == line


@pytest.mark.parametrize("answers, ok", [
    (["50 30", "30"], True), (["50 30", "50", "50", "31"], True),  # at once, or a moment later
    (["10 -10", "0"], True), (["0 -20"], True), (["50 50"], True),  # as low as it goes, already so, or muted
    (["50 30", *["50"] * 99], False),  # headphones that are not worn say yes and stay as they were (24 Dec)
    (["missing value 30"], False), ([""], False)])
def test_the_volume_is_done_only_when_it_has_changed(monkeypatch, answers, ok):
    clock = iter(range(0, 100_000, 50))
    monkeypatch.setattr(sound, "now_ms", lambda: next(clock))
    left = iter(answers)
    monkeypatch.setattr(sound, "_ask", lambda script: next(left))
    assert sound.set_volume("down", 20)[0] is ok


@pytest.mark.parametrize("heard, certain", [
    ([{7}, {7}, set()], True), ([{7, 8}, {8}], True),  # what else plays is not what was paused
    ([set()], True), ([{7}] * 99, False)])
def test_a_pause_is_certain_only_when_the_sound_stops(monkeypatch, heard, certain):
    clock, left = iter(range(0, 100_000, 50)), iter(heard)
    monkeypatch.setattr(sound, "now_ms", lambda: next(clock))
    monkeypatch.setattr(sound, "playing", lambda: next(left))
    monkeypatch.setattr(sound, "_send", lambda command: (True, ""))
    monkeypatch.setattr(sound.time, "sleep", lambda s: None)
    done, why = sound.playback("pause")
    assert done and ("still plays" in why) is not certain
