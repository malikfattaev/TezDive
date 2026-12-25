"""What the microphone hears goes through here. While TezDive listens, all of it goes on to the bus.
While it is paused, nothing does: it waits for its name ("Марк, открой почту"), and what it is called
with goes on as if it had been listening all along. All of this happens on this Mac."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ..core.called import called_first
from ..core.events import EventBus, SpeechFinal, SpeechPartial, VoiceActivity
from .clauses import is_command

_NOT_CALLED = 5  # so many words without the name at the start: they talk to somebody else
_TELLS_OF = re.compile(r"(?:\w{1,3}\s+)?котор\w+|who\b|whose\b", re.IGNORECASE)  # "Марк, который вчера звонил"


def calls(text: str, *, paused: bool, ended: bool, own: Callable[[str], bool] = lambda text: False) -> bool:
    """They call it: its name first, then nothing or a request. Not talk about somebody with the same
    name ("Марк вчера звонил"). `paused`: the marks can be trusted, but more may follow ("Марк... который
    из бухгалтерии"). `own`: these are the user's own words for a request."""
    if (found := called_first(text)) is None:
        return False
    marks, rest = found
    if not rest:
        return ended
    return is_command(rest) or paused and (own(rest) or bool(re.search(r"[,.!?]", marks)) and not _TELLS_OF.match(rest))


class Ear:
    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self.open = False  # TezDive listens
        self.called: Callable[[], None] = lambda: None  # opens it
        self.own: Callable[[str], bool] = lambda text: False  # the user's own words for a request
        self.skip: Callable[[], None] = lambda: None  # no need to recognise the rest of what is being said
        self._voice = False  # somebody is speaking now
        self._woke = -1  # the utterance it was called in

    def publish(self, ev: Any) -> None:
        words = isinstance(ev, (SpeechPartial, SpeechFinal))
        if isinstance(ev, VoiceActivity):
            self._voice = ev.active
        if not self.open and words:
            ended = isinstance(ev, SpeechFinal)
            paused = ended or ev.paused
            if calls(ev.text if paused else ev.stable, paused=paused, ended=ended, own=self.own):
                self._woke = ev.utterance_id
                self.called()
                if self._voice:
                    self.bus.publish(VoiceActivity(True))
            elif not ended and len(ev.text.split()) >= _NOT_CALLED and called_first(ev.text) is None:
                self.skip()
        if self.open and not (words and ev.utterance_id == self._woke and self._only_name(ev.text)):
            self.bus.publish(ev)

    @staticmethod
    def _only_name(text: str) -> bool:
        found = called_first(text)
        return found is not None and not found[1]
