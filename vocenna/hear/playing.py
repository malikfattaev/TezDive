"""What this Mac plays (a video, music, our own voice), so that words of it are not taken for the user's.

macOS takes most of that sound out of what the microphone hears, but pieces get through, and they are words as
good as any. So the sound itself is had from the system, read by the same recogniser, and what both have said
is not the user's. Only while something plays, only on this Mac, and only the last minute is kept."""

from __future__ import annotations

import difflib
from collections import deque

from .audio import SAMPLE_RATE
from .transcribe import Transcriber

_KEEP_MS = 65_000.0  # the longest utterance, and a little
_MARGIN_MS = 300.0  # the two do not arrive at quite the same time
_LOUD = 60  # of 32768: quieter than this is silence
_ALIKE = 0.6  # how much of a differently heard piece must be the same


def _bare(word: str) -> str:
    return "".join(c for c in word.lower().replace("ё", "е") if c.isalnum())


def unplayed(heard: str, played: str) -> str:
    """`heard` without what is in `played` too. One word in both may be chance, unless nothing else is left."""
    words = [w for w in heard.split() if _bare(w)]
    mine, theirs = [_bare(w) for w in words], [b for w in played.split() if (b := _bare(w))]
    left, chance = [], 0
    for tag, a, b, c, d in difflib.SequenceMatcher(None, mine, theirs, autojunk=False).get_opcodes():
        if tag == "equal" and b - a > 1:
            continue
        if tag == "replace" and difflib.SequenceMatcher(None, " ".join(mine[a:b]), " ".join(theirs[c:d])).ratio() >= _ALIKE:
            continue
        left += words[a:b]
        chance += b - a if tag == "equal" else 0
    return " ".join(left) if len(left) > chance else ""


class Playing:
    def __init__(self, transcriber: Transcriber) -> None:
        self.transcriber = transcriber
        self._sound: deque[tuple[float, float, bytes]] = deque()  # from, to, samples

    def put(self, start_ms: float, pcm: bytes) -> None:
        end = start_ms + len(pcm) / 2 * 1000 / SAMPLE_RATE
        self._sound.append((start_ms, end, pcm))
        while self._sound[0][1] < end - _KEEP_MS:
            self._sound.popleft()

    def without(self, heard: str, start_ms: float, end_ms: float) -> str:
        """What was heard between the two times without what was played then. Blocking."""
        if not heard:
            return heard
        pcm = b"".join(p for a, b, p in list(self._sound) if b > start_ms - _MARGIN_MS and a < end_ms + _MARGIN_MS)
        if max(memoryview(pcm).cast("h"), default=0) < _LOUD:
            return heard
        return unplayed(heard, self.transcriber.transcribe(pcm, final=True))
