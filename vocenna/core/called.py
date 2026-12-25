"""The name the user has given the assistant, and what they say to it by that name.

The recogniser writes a name as it hears it ("Джарвис" for Jarvis), so it is known by its sound. Said to
us, it is written as OURS, once, where the words come in: every rule after that knows one name only."""

from __future__ import annotations

import difflib
import os
import re

from . import russian

OURS = "Vocenna"
_AS_SAID = "Воченна"
_LONGEST = 40
_CALLS = rf"(?:{russian.OPENERS}|hey|hi|hello|okay|so|please|эй|хей|алло|а|и)"  # may stand before the name
_WORD = re.compile(r"\w+(?:[-'’]\w+)*")
_OURS = r"(?:vocenna|воченн?а)"
_ADDRESS = re.compile(rf"^\W*(?:(?:hey|эй)[\s,]+)?{_OURS}\b\W*|(?<=[,.!?])\s*{_OURS}\s*(?:[,.!?]\s*|$)", re.IGNORECASE)

_FIRST = re.compile(rf"^\W*(?:{_CALLS}\W+){{0,2}}{_OURS}\b(\W*)(.*)$", re.IGNORECASE | re.DOTALL)


def given_name() -> str:
    """The name from the settings, or ""."""
    return " ".join(re.sub(r"[^\w\s'’-]", " ", os.environ.get("VOCENNA_NAME", "")).split())[:_LONGEST]


def addressed(text: str) -> bool:
    """They call us by name: "Vocenna, stop", "stop, Vocenna"; not "close Vocenna"."""
    return bool(_ADDRESS.search(text))


def unaddressed(text: str) -> str:
    """The same words without the call ("Vocenna, stop" is "stop"); the name alone stays."""
    return _ADDRESS.sub("", text) or text


def called_first(text: str) -> tuple[str, str] | None:
    """The marks after the name and the words after them, when a text begins with calling us."""
    m = _FIRST.match(text)
    return None if m is None else (m[1], m[2])


class Called:
    """Writes OURS for the name where somebody is called by it: `Called("Jarvis")("Слушай, Джарвис,
    открой почту")` is "Слушай, Vocenna, открой почту". In "напиши Джарвису" nobody is called."""

    def __init__(self, name: str) -> None:
        self._words = len(_WORD.findall(name or _AS_SAID))
        own = russian.sound(name or _AS_SAID)
        self._sounds = {own, re.sub(r"[aeiou]$", "", own)} - {""}  # ("Маш", for Маша)
        self._first = own[:1]
        self._need = 0.8 if len(own) >= 5 else 1.0  # a short name must sound exactly so

    def __call__(self, text: str) -> str:
        if not self._sounds:
            return text
        words, sizes = list(_WORD.finditer(text)), range(1, self._words + 2)
        before = 0  # words that may stand before the name
        while before < min(len(words), 3) and re.fullmatch(_CALLS, words[before].group(), re.IGNORECASE):
            before += 1
        first = [(at, at + n) for at in range(before + 1) for n in sizes]
        last = [(len(words) - n, len(words)) for n in sizes
                if n < len(words) and re.search(r"[,.!?]\s*$", text[:words[-n].start()])]
        span = self._best(text, words, first) or self._best(text, words, last)
        return text if span is None else text[:span[0]] + OURS + text[span[1]:]

    def _best(self, text: str, words: list[re.Match[str]], runs: list[tuple[int, int]]) -> tuple[int, int] | None:
        """The run of words that sounds like the name (it may be heard as more or fewer words than it has)."""
        best: tuple[float, tuple[int, int] | None] = (0.0, None)
        for a, b in runs:
            if b > len(words):
                continue
            start, end = words[a].start(), words[b - 1].end()
            if re.search(r"[^\w\s'’-]", text[start:end]):
                continue  # a comma ends the name
            heard = russian.sound(text[start:end])
            if not heard.startswith(self._first):
                continue  # ("очень" is not Воченна)
            score = max(difflib.SequenceMatcher(None, heard, own).ratio() for own in self._sounds)
            if score >= self._need and score - 0.1 * (b - a != self._words) > best[0]:
                best = (score - 0.1 * (b - a != self._words), (start, end))
        return best[1]
