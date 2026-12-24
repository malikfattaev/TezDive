"""Is the intent of words still being spoken already clear? (The draft gate, runner.py.)

"Clear the calculator" or "search for the population of Tokyo" is a whole command even before
the speaker stops: a verb and its object, nothing hedged. The planner may then click, type into a
search box and press keys at once. Words that are still being dictated ("write to Ana that I...")
and anything risky (send, pay, delete, post, buy) wait for the final words, whatever the clause.
"""

from __future__ import annotations

import re

from ..core import russian as ru
from ..core.called import unaddressed

_VERB = re.compile(
    r"^(?:open|go|click|press|hit|tap|search|google|look\s+up|find|select|choose|clear|reset|play|pause|"
    r"switch|show|scroll|zoom|check|uncheck|toggle|start|launch|visit|navigate|enter|fill|pick|sort|"
    r"filter|calculate|compute|add|subtract|multiply|divide|convert|set|turn|mute|unmute|bring|take|"
    r"put|place|move|use|copy|paste|undo|redo|highlight|expand|collapse|close|"
    rf"{ru.INTENT_VERB})\b",
    re.IGNORECASE)
# Parts of what is said before the clause under way ("Open Chrome, search for ...").
_PARTS = re.compile(r"[,;.!?]+\s+|\s+(?:and\s+then|and\s+also|after\s+that|then|(?:а|и)?\s*потом|затем)\s+", re.IGNORECASE)
_POLITE = re.compile(
    r"^(?:(?:hi|hey|ok|okay|so|now|and|also|please|just|tezdive|can\s+you|could\s+you|would\s+you|will\s+you|"
    r"i\s+want\s+you\s+to|i\s+need\s+you\s+to|let'?s)[\s,]+)*"
    + ru.POLITE, re.IGNORECASE)
# The speaker is not sure yet, or turns back on what they said.
_UNSURE = re.compile(
    r"\b(?:hmm+|um+|uh+|erm|i\s+mean|or\s+maybe|maybe|perhaps|let\s+me\s+think|wait|no|not|don'?t|sorry|"
    r"actually|what\s+is\s+it|you\s+know|i\s+forgot|i\s+think|the\s+other|the\s+one|the\s+thing|whatever|"
    rf"something|somewhere|if|or|{ru.UNSURE})\b", re.IGNORECASE)
# Words whose text is content the speaker composes: it may still change, so it is typed at the end.
_DICTATING = re.compile(
    r"\b(?:type|write|dictate|reply|respond|tell|text|message|email|e-mail|mail|compose|draft|note|post|"
    rf"tweet|comment|say|saying|that\s+says|caption|subject|body|{ru.COMPOSING})\b", re.IGNORECASE)
# Anything that cannot be taken back runs on the final words only (and through the safety gate).
RISKY = re.compile(
    r"\b(?:send|sent|submit|pay|payment|purchase|buy|order|checkout|check\s+out|transfer|delete|remove|erase|"
    r"trash|post|publish|share|tweet|reply|forward|sign\s+out|log\s+out|unsubscribe|cancel|book|confirm|"
    rf"install|uninstall|format|empty|quit|close|{ru.RISKY})\b", re.IGNORECASE)
# Requests whose words are what goes into a search, address or calculator box.
_SEARCH = re.compile(
    r"^(?:search|google|look\s+up|find|go\s+to|navigate|visit|calculate|compute|add|subtract|multiply|divide|"
    rf"convert|filter|{ru.SEARCH})\b", re.IGNORECASE)
_SEARCH_BOX = re.compile(rf"search|address|url|find|filter|query|location|{ru.SEARCH_BOX}", re.IGNORECASE)
_OPEN_ENDINGS = {
    "and", "or", "but", "so", "then", "also", "because", "if", "when", "while", "until", "which", "who", "to",
    "for", "of", "with", "without", "on", "in", "at", "from", "into", "about", "by", "as", "than", "the", "a",
    "an", "my", "your", "our", "his", "her", "their", "these", "those", "some", "any", "is", "are", "was", "be",
    "can", "could", "should", "would", "will", "want", "need", "lets", "um", "uh", "er", "like", "this", "that",
} | ru.OPEN_ENDINGS
_ARTICLES = {"the", "a", "an", "my", "this", "that", "some", "for", "on", "to", "in", "up", "it", "me",
             "мне", "мой", "мою", "это", "этот", "эту", "в", "на", "вот"}


def current_clause(text: str) -> str:
    """The part being said now: what follows the last separator."""
    parts = [p.strip() for p in _PARTS.split(text.strip()) if p and p.strip()]
    return _POLITE.sub("", parts[-1]).strip() if parts else ""


def dictating(text: str) -> bool:
    """Some of these words are content being composed (a message, an email, a document)."""
    return bool(_DICTATING.search(text))


_WRITES = re.compile(
    r"\b(?:write|reply|answer|respond|send|text|message|(?:tell|ask)(?!\s+me\b)|"
    r"(?:на|от|до)?пиш(?:и|ите)|написать|ответь|ответить|отвечай|отправ(?:ь|ляй|ить)|отошли|скинь|кинь|перешли|передай|"
    r"спроси(?:те|ть)?|задай(?:те)?|уточни(?:те|ть)?|(?:скажи|сообщи)(?!\s+мне\b))\b", re.IGNORECASE)
_THIS_CHAT = (r"(?:сюда|эт\w+\s+(?:(?:же|сам\w+)\s+)*(?:чат|окн|переписк|бесед|диалог)\w*|"
              r"this\s+(?:same\s+|very\s+)?(?:chat|window|conversation))\b")
_THIS_PLACE = rf"(?:(?:тут|здесь|here)\b|{_THIS_CHAT})"  # (the first three are often said without meaning a place)
_HERE = re.compile(rf"\b{_THIS_PLACE}", re.IGNORECASE)
_IN_THIS_CHAT = re.compile(rf"\b{_THIS_CHAT}", re.IGNORECASE)
_ELSEWHERE = re.compile(
    rf"\b(?:не|ни|not)\s+(?:(?:в|in)\s+)?{_THIS_PLACE}|\b(?:друг\w+\s+(?:чат|окн)\w*|(?:an)?other\s+(?:chat|window))\b|"
    r"(?<!\bне )(?<!\bnot )(?<!n't )\b(?:(?:перей|зай)(?:ди|дите|ти)|(?:пере|за)ходи(?:те)?|вернись|открой(?:те)?|открыть|"
    r"нажми(?:те)?|нажать|кликни|переключись|go|open|click|press|switch)\b", re.IGNORECASE)
_WHAT_TO_WRITE = re.compile(r"\b(?:что|чтобы?|that|saying)\b|[:\"«“]", re.IGNORECASE)
_NAME = re.compile(r"(?<=[^\s.?!…])\s+(?!I\b)[A-ZА-ЯЁ]\w+")  # a capital letter, not at the start of a sentence


def writes_to_nobody_named(said: list[str]) -> bool:
    """They want something written or sent, and named nobody: "напиши, что окей", "отправь ему".
    (A name in what is to be written does not say who it is for.)"""
    said = [unaddressed(s) for s in said]  # (our own name says nothing of who it is for)
    return any(_WRITES.search(s) for s in said) and not any(_NAME.search(_WHAT_TO_WRITE.split(s)[0]) for s in said)


def _since_here(said: list[str]) -> list[str]:
    """What they said from where they pointed at the place they look at, or nothing. What they said
    last about the place counts."""
    for i in range(len(said) - 1, -1, -1):
        if _ELSEWHERE.search(said[i]):
            return []
        if _HERE.search(said[i]):
            return said[i:]
    return []


def writes_here(said: list[str]) -> bool:
    """They want it written in the very place they look at: "спроси тут у него, что..."."""
    return bool(_since_here(said)) and any(_WRITES.search(s) for s in said)


def kept_here(said: list[str]) -> list[str]:
    """What they said since they asked for something in this very window ("прикрепи сюда"), whatever
    it is; nothing if they did not."""
    since = _since_here(said)
    return since if since and (writes_here(said) or any(_IN_THIS_CHAT.search(s) for s in since)) else []


def searching(text: str) -> bool:
    """The step under way asks for a search, a page or a sum: what it types is what was said."""
    return bool(_SEARCH.match(current_clause(text)))


def search_box(role: str, name: str) -> bool:
    return role in ("searchfield", "combobox") or bool(_SEARCH_BOX.search(name))


def risky(text: str) -> bool:
    return bool(RISKY.search(text))


def clear_intent(text: str) -> bool:
    """True when the step being spoken is already a whole command: a verb and its object, with
    nothing hedged in what has been said of it ("clear the calculator", "search for flights to
    Goa"). Not "open the", "find the file called report, no wait", "the one on the left"."""
    if not text.strip() or _UNSURE.search(text):
        return False
    clause = current_clause(text)
    m = _VERB.match(clause)
    if m is None:
        return False
    words = re.sub(r"[^\w\s']", " ", clause.lower()).replace("'", "").split()
    rest = re.sub(r"[^\w\s']", " ", clause[m.end():].lower()).split()
    return bool(words) and words[-1] not in _OPEN_ENDINGS and any(w not in _ARTICLES for w in rest)
