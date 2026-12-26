"""What a video says is not the user's, though the microphone hears it too (26 Dec: "Музыка." was asked about)."""

import asyncio
import sys

import pytest

from vocenna.hear.audio import HelperMicSource
from vocenna.hear.playing import Playing, unplayed

VIDEO = "Сегодня одни из вас будут смеяться, а другим станет стыдно."


@pytest.mark.parametrize(("heard", "played", "left"), [
    ("Сегодня одни из вас будут", VIDEO, ""),
    ("Музыка.", "Музыка играет, а мы продолжаем.", ""),
    ("Todai we are goin to look", "Today we are going to look at it", ""),  # heard a little differently
    # the user speaks over it
    ("Поставь на паузу.", VIDEO, "Поставь на паузу."),
    ("Если вы хотите... Напиши Максу, что я согласен. Поставьте лайк.", "Если вы хотите поддержать канал, поставьте лайк и",
     "Напиши Максу, что я согласен."),
    # one word in both is chance
    ("Закрой это видео", "Напишите под этим, что это было", "Закрой это видео"),
    ("Поставь на паузу", "Он вышел на улицу", "Поставь на паузу"),
    ("", VIDEO, ""), ("Стоп.", "", "Стоп."),
])
def test_only_what_the_mac_has_not_said_is_left(heard, played, left):
    assert unplayed(heard, played) == left


class Reads:
    """Says what it was given: how much, and how loud."""

    sample_rate = 16000

    def __init__(self):
        self.read = []

    def transcribe(self, pcm, *, final=True, prompt=""):
        self.read.append(len(pcm) // 960)
        return VIDEO


def test_only_what_was_played_at_that_time_counts():
    reads = Reads()
    playing = Playing(reads)
    assert playing.without("Сегодня одни из вас", 0, 1000) == "Сегодня одни из вас"  # nothing plays
    for i in range(4000):  # two minutes
        playing.put(i * 30.0, (b"\x00\x04" if i >= 3900 else b"\x00\x00") * 480)
    assert len(playing._sound) * 30 < 70_000
    assert playing.without("Сегодня одни из вас", 100_000, 101_000) == "Сегодня одни из вас" and not reads.read  # silence
    assert playing.without("Сегодня одни из вас", 118_000, 119_000) == ""
    assert 50 <= reads.read[0] <= 56  # that second, and a little on both sides


async def test_the_helper_gives_both_sounds():
    helper = """
import os, sys, time
played = int(sys.argv[sys.argv.index("--played") + 1])
while True:
    os.write(1, b"\\1\\0" * 480); os.write(played, b"\\2\\0" * 480); time.sleep(0.01)
"""
    got = []
    mic = HelperMicSource(sys.executable, "-c", helper, played=lambda at, pcm: got.append(pcm))
    frames = mic.frames()
    async with asyncio.timeout(5):
        async for frame in frames:
            assert frame.pcm == b"\1\0" * 480
            if len(got) >= 3:
                break
    await frames.aclose()
    assert set(got) == {b"\2\0" * 480} and mic._proc.returncode is not None
