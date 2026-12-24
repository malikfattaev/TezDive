"""What somebody's words mean for a question that waits for a yes ("Send this mail?").

A mail cannot be taken back, so a yes is one of a few whole utterances and nothing else: no
politeness is taken off first, and nothing is guessed. Cleverer rules read "Please delete it" as
"please", and sent the mail."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from ..core import russian
from ..core.called import unaddressed
from ..core.types import Action, ActionKind, now_ms
from .card import category

BARE_S = 60.0  # how long a bare "okay" can still be about the question
SOONEST_MS = 300.0  # nobody reads a question and begins to answer it sooner

_BARE = {"yes", "yeah", "yep", "yes please", "okay", "ok", "go ahead", "yes go ahead", "do it", "yes do it", "haan", "haan ji", "theek hai",
         "हाँ", "हां", "हाँ जी", "हां जी", "ठीक है"}
_FILLER = {"okay", "ok", "theek hai", "ठीक है"}
# More ways to say "now" to a countdown, for any action and for sending
_GO = {"go", "go now", "go go", "do it now", "yes now", "haan karo", "kar do", "haan kar do"}
_SEND_NOW = {"send now", "send it now", "send", "yes send", "okay send", "ok send", "bhejo", "bhej do", "haan bhej do",
             "abhi bhejo", "भेजो", "भेज दो"}
# Agreement that may come before a "go ahead and send it": it says nothing against it. (16 Dec: "Cool.
# yeah, go ahead, send it." and "Well, sounds good. Now you can send it." were heard as other words.)
_AGREE = (r"(?:(?:cool|yeah|yes|yep|okay|ok|well|sounds good|looks good|good|great|perfect|alright|all right|fine|"
          r"so|now|right|haan|theek hai) )*")
_GO_AHEAD = r"(?:go ahead (?:and )?|you can (?:go ahead and )?|now you can |yes |please )*"
# The verbs that say what each kind of question is about, as on its card
_VERBS = {
    "send": ("send",), "submit": ("submit",), "post": ("post",), "delete": ("delete",), "trash": ("delete", "trash"),
    "erase": ("erase",), "discard": ("discard",), "uninstall": ("uninstall",), "purchase": ("buy", "pay"),
    "transfer": ("transfer", "pay"), "confirm_payment": ("pay",), "sign_approve": ("sign", "approve")}
_REFUSES = re.compile(
    r"(?<!\w)(?:no|nope|nah|not|dont|never|cancel|stop|wait|hold|leave it|forget it|nahi|nahin|nahee|mat|ruko|ruk|rukiye|"
    r"rehne do|rehne de|rahne do|band karo|band kar do|chhodo|chodo|chhod do|chod do|"
    r"नहीं|नही|मत|रुको|रुकिए|रहने दो|बंद करो|छोड़ो|छोड़ दो)(?!\w)")
_PUTS_AWAY = re.compile(r"\b(delete|remove|close|trash|discard|erase|throw away) (?:it|that|this|them)\b")


def plain(text: str) -> str:
    """Lower case words without punctuation ("Don't!" -> "dont"), in any script."""
    s = re.sub(r"['’`]", "", unicodedata.normalize("NFC", text).lower())
    return " ".join("".join(" " if unicodedata.category(c)[0] in "PS" else c for c in s).split())


def verbs_for(action: Action, reason: str) -> tuple[str, ...]:
    """What the question asks leave to do: "send it" is a yes only when it is to send."""
    kind = {ActionKind.OPEN: ("open",), ActionKind.TYPE: ("type",)}
    return _VERBS.get(category(reason), ()) or kind.get(action.kind, ())


@dataclass
class Question:
    verbs: tuple[str, ...] = ()
    asked_ms: float = field(default_factory=now_ms)
    _heard: set[Any] = field(default_factory=set)  # the utterances heard since

    def overheard(self, utterance: Any, text: str) -> None:
        """Words that came in. The same yes heard twice is not "other words"."""
        if self.meaning(text) not in ("full", "bare"):
            self._heard.add(utterance)

    def meaning(self, text: str) -> str:
        """"full" (a yes that says to what), "bare" (a yes), "no", or "" (none of these)."""
        said = plain(unaddressed(text))
        if (means := russian.yes_to(said, self.verbs)):
            return means
        verbs = "|".join(self.verbs)
        if verbs and re.fullmatch(rf"(?:yes|yeah|yep|okay|ok|haan) (?:please )?(?:{verbs}) it", said) \
                or "send" in self.verbs and said in ("haan bhejo", "हाँ भेजो", "हां भेजो"):
            return "full"
        if said in _BARE or verbs and re.fullmatch(rf"(?:{verbs}) it", said):
            return "bare"
        if verbs and re.fullmatch(rf"{_AGREE}{_GO_AHEAD}(?:{verbs}) it(?: now| please)*", said):
            return "full"  # "cool, yeah, go ahead, send it": it says what, and nothing else
        if _REFUSES.search(said):
            return "no"
        away = _PUTS_AWAY.search(said)
        about_deleting = not {"delete", "erase", "discard", "uninstall"}.isdisjoint(self.verbs)
        if away and away[1] not in self.verbs and (away[1] == "close" or not about_deleting):
            return "no"
        return ""

    def go(self, text: str, began_ms: float | None = None, *, whole: bool = True) -> str:
        """For a countdown: "go" (do it now), "no" (cancel), or "" (anything else, which pauses it).
        A go is one of a few whole utterances, begun after the count was shown; unlike answer(),
        it may follow other words, since those paused the count and only a go starts it again."""
        means = self.meaning(text)
        if means == "no":
            return "no"
        said = plain(unaddressed(text))
        if said in _FILLER or said in russian.YES_FILLER:
            return ""  # "okay" is said to everybody; the count acts by itself anyway
        goes = means in ("full", "bare") or said in _GO or "send" in self.verbs and said in _SEND_NOW
        after = (now_ms() if began_ms is None else began_ms) - self.asked_ms
        return "go" if goes and whole and after >= SOONEST_MS else ""

    def answer(self, text: str, utterance: Any = None, began_ms: float | None = None, *, whole: bool = True) -> str:
        """"yes", "no", "unclear" (a yes that does not count: too early, too late, or after other
        words), or "" (something else). `began_ms`: when they began to say it (default: now)."""
        utterance = object() if utterance is None else utterance
        first = self._heard <= {utterance}
        self.overheard(utterance, text)
        means = self.meaning(text)
        if means in ("", "no"):
            return means
        now = now_ms()
        after = (now if began_ms is None else began_ms) - self.asked_ms
        if not whole or after < SOONEST_MS:
            return "unclear"
        return "yes" if means == "full" or first and now - self.asked_ms <= BARE_S * 1000 else "unclear"


def not_done(reason: str) -> str:
    """What to say when nobody answered."""
    return {"send": "Not sent.", "submit": "Not submitted.", "post": "Not posted.", "delete": "Not deleted.",
            "trash": "Not deleted.", "purchase": "Not paid.", "transfer": "Not paid.",
            "confirm_payment": "Not paid."}.get(category(reason), "Not done.")
