"""The user's words and which of them are being worked on, to check what the conductor hears.

Steps arrive as positions of words. Recognisers go back and rewrite words they already sent
("You Tube" becomes "YouTube,"), so each mark is moved along with its own words when the text in
front of it or inside it changes, and is never dropped."""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher


def _plain(word: str) -> str:
    return "".join(c for c in word.lower() if c.isalnum()) or word


@dataclass
class _Mark:
    first: int
    last: int
    state: str
    said: tuple[int, int]  # the positions it was announced with


class Words:
    def __init__(self, utterance: int = 0) -> None:
        self.utterance = utterance
        self.words: list[str] = []
        self.marks: dict[int, _Mark] = {}

    def set_text(self, text: str) -> None:
        new = text.split()
        old, self.words = self.words, new
        upto = max((m.last for m in self.marks.values()), default=0)
        if not upto or old[:upto] == new[:upto]:
            return
        a, b = [_plain(w) for w in old], [_plain(w) for w in new]
        if a[:upto] == b[:upto]:
            return  # only punctuation and capitals changed
        starts, ends = list(range(len(a) + 1)), list(range(len(a) + 1))
        for _tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            for i in range(i1, i2):
                # inside a rewritten stretch keep the distance from its start
                starts[i] = j1 if i == i1 else min(j1 + i - i1, j2)
                ends[i + 1] = min(j1 + i + 1 - i1, j2)
            if i2 > i1:
                # where the stretch ends now: after the same letters ("you tube" / "YouTube"), or
                # before the next word that did not change; at the end of what was heard, after as
                # many words as before (what follows them is new)
                said = "".join(a[i1:i2])
                same = next((j for j in range(j1 + 1, j2 + 1) if "".join(b[j1:j]) == said), None)
                ends[i2] = same or (j2 if i2 < len(a) else min(j1 + i2 - i1, j2))
        for m in self.marks.values():
            if m.first < len(a):
                m.first = starts[m.first]
            m.last = max(m.first + 1, ends[min(m.last, len(a))])

    def mark(self, step: int, first: int, last: int, state: str) -> None:
        m = self.marks.get(step)
        if m is not None and m.said == (first, last):
            m.state = state  # the same words, wherever they are by now
        else:
            self.marks[step] = _Mark(first, max(last, first + 1), state, (first, last))

    @property
    def waiting(self) -> bool:
        """A step has been heard whose turn has not come."""
        return any(m.state == "waiting" for m in self.marks.values())

    @property
    def text(self) -> str:
        return " ".join(self.words)

    def spans(self) -> list[list[object]]:
        """[start, end, "now" | "done", step] in characters of `text`, in order, not overlapping."""
        at, n = [], 0
        for w in self.words:
            at.append((n, n + len(w)))
            n += len(w) + 1
        out: list[list[object]] = []
        free = 0
        for step, m in sorted(self.marks.items(), key=lambda kv: (kv[1].first, kv[0])):
            first, last = max(m.first, free), min(m.last, len(at))
            while last - first > 1 and _plain(self.words[first]) in ("and", "then", "also", "next"):
                first += 1  # joining words belong to neither step
            if m.state not in ("now", "done") or first >= last:
                continue
            out.append([at[first][0], at[last - 1][1], m.state, step])
            free = last
        return out
