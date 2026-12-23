"""Cuts a request into steps while it is still being spoken.

"Open Chrome and then open Gmail and send a mail to Ana" becomes "Open Chrome" (dispatched as
soon as "and then" is heard), "open Gmail", "send a mail to Ana". Only text the recogniser has
marked final is cut, and only at words that separate two commands, never at an "and" inside
one ("type bread and butter").
"""

from __future__ import annotations

import re
from collections.abc import Callable

from ..core import russian as ru

_VERBS = (
    "open|close|go|click|press|type|write|send|search|find|make|create|start|stop|scroll|select|"
    "copy|paste|cut|save|delete|remove|switch|play|pause|reply|compose|download|upload|launch|"
    "show|hide|move|rename|add|turn|set|run|check|read|tell|look|navigate|visit|zoom|quit|"
    "minimize|maximise|maximize|share|attach|forward|archive|mute|unmute|call|join|book|order|put|"
    "take|get|give|do|try|use|change|fix|undo|redo|drag|resize|arrange|summari[sz]e|translate|"
    "explain|list|count|compare|fill|enter|insert|schedule|draft|post|like|follow|subscribe|"
) + ru.COMMAND
# A separator, in order of preference: a sequencing phrase, a sentence end followed by more
# words, or a bare "and" that is followed by a command verb.
_SEPARATOR = re.compile(
    r"(?:[,;.]?\s+(?:and\s+then|and\s+after\s+that|after\s+that|and\s+also|and\s+next|then|next)\s+)"
    # a sentence end counts only when what follows starts like a request: recognisers put full
    # stops after fragments too ("In Safari. Open the article..." is one request, not two)
    rf"|(?:[.?!]\s+(?=(?:{_VERBS}|and|then|also|next|now|please|can|could|would|what|which|why|how|where|who|when)\b))"
    rf"|(?:,?\s+and\s+(?:also\s+|then\s+)?(?=(?:{_VERBS})\b))"
    rf"|{ru.SEPARATOR}",
    re.IGNORECASE,
)
_STARTS_WITH_VERB = re.compile(rf"^(?:{_VERBS})\b", re.IGNORECASE)
_LEADING = re.compile(
    rf"^(?:(?:and\s+then|and\s+also|and|then|also|next|after\s+that)\b[\s,]*|(?:(?:{ru.LEADING})\b[\s,]*)+)", re.IGNORECASE)
_POLITE = re.compile(
    r"^(?:(?:hi|hey|hello|yes|ok|okay|so|um|uh|please|(?:let'?s\s+)?(?:just\s+)?do\s+(?:one|a)\s+thing)(?:[\s,.!:]+|$))*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|please\s+|i\s+want\s+you\s+to\s+|i\s+need\s+you\s+to\s+)?"
    + ru.POLITE,
    re.IGNORECASE,
)
_PRONOUN = re.compile(r"\b(?:it|that|this|them|those|him|her|there|one|" + ru.PRONOUN + r")\b", re.IGNORECASE)


_FILLER = re.compile(r"(?:(?<=^)|(?<=[\s,.;!?—-]))(?:uh+|um+|erm+|hmm+|uhm+|mm+|" + ru.FILLER + r")(?:[,.…—-]+|\b)\s*", re.IGNORECASE)


def strip_fillers(text: str) -> str:
    """Remove "uh", "um" and the like, which streaming recognisers write down faithfully."""
    out = _FILLER.sub("", text)
    out = re.sub(r"\s+([,.;!?])", r"\1", out)
    out = re.sub(r"^[\s,.;—-]+", "", out)
    return " ".join(out.split())


def tidy(clause: str) -> str:
    """A clause as an instruction: no leading "and then", no "can you please", no trailing dot."""
    s = _LEADING.sub("", strip_fillers(clause).strip())
    s = _POLITE.sub("", s, count=1).strip()
    return s.rstrip(" ,;.").strip()


_CALLED = re.compile(r"^(?:(?:hi|hey|hello|ok|okay|so|um|uh|please|just|now|arre|yaar|and|then)[\s,.!]+)*(?:tezdive[\s,.!]+)?"
                     r"(?:(?:just|now|please|let'?s|quickly)\s+)*", re.IGNORECASE)


def is_command(clause: str) -> bool:
    """"Okay, can you please open YouTube", not "I will open YouTube" or "I was telling Amit to
    open Chrome": it begins with what is to be done, after politeness or our name at most."""
    return bool(_STARTS_WITH_VERB.match(tidy(_CALLED.sub("", strip_fillers(clause), count=1))))


_TALKS_ABOUT_IT = re.compile(
    r"\b(?:i|we|he|she|they)(?:['’](?:ll|m|re|s|ve|d)|\s+(?:will|was|were|am|is|are|had|have|has|would|can|could|should|"
    r"just))\b(?!\s+like\s+you\b)[^,.;!?]*\b(?:open|start|launch|visit|show|play|put|go)\w*\b"
    r"|\b(?:telling|told|asking|asked)\s+\w+\s+to\b", re.IGNORECASE)


def talks_about_it(text: str) -> bool:
    """"I will open YouTube", "I was telling Amit to open Chrome": about doing it, to somebody
    else. Such words may still be a request, but not one to act on before the end is heard."""
    return bool(_TALKS_ABOUT_IT.search(text) or ru.TALKS_ABOUT_IT.search(text))


def _letters(text: str) -> str:
    return re.sub(r"\W", "", text.lower())


def lead_words(clause: str) -> int:
    """How many words tidy() takes off the front ("and then go to YouTube": 2)."""
    rest = _POLITE.sub("", _LEADING.sub("", clause.strip()), count=1)
    return len(clause.split()) - len(rest.split())


def needs_context(clause: str) -> bool:
    """True when the clause points back at something said before ("send it to him")."""
    return bool(_PRONOUN.search(clause))


# Where "open Chrome" may end: a comma or full stop with a word after it, a joining word, or the
# next command word when the recogniser wrote no punctuation ("open Chrome start YouTube").
# Words that are as often nouns ("open Notes list") are left out.
_NEXT_WORDS = (r"and|then|next|after\s+that|open|close|go|start|launch|search|find|make|create|"
               r"type|write|play|switch|show|click|press|scroll|send|put|take|turn|tell|read|navigate|visit|" + ru.NEXT_WORDS)
_OPEN_END = re.compile(rf"[,.;:!?]+\s+(?=\S)|\s+(?=(?:{_NEXT_WORDS})\b)", re.IGNORECASE)
_NEXT = re.compile(rf"(?:{_NEXT_WORDS}|please|now|for\s+me|пожалуйста|сейчас)\b", re.IGNORECASE)


def _ends_at(words: list[str], end: int) -> bool:
    """A step may end after word `end` - 1: the text ends there, or a mark or a new step follows."""
    return end >= len(words) or words[end - 1][-1:] in ",.;:!?" or bool(_NEXT.match(" ".join(words[end:end + 3])))
_DICTATING = re.compile(rf"^(?:type|write|{ru.DICTATING})\b", re.IGNORECASE)
_AFTER_DICTATION = re.compile(
    r"(?:press|hit|click|select|copy|cut|save|send|submit|delete|undo|make|close|" + ru.AFTER_DICTATION + r")\b", re.IGNORECASE)


_OPEN_ENDINGS = {
    "and", "or", "but", "so", "then", "also", "because", "if", "when", "while", "until", "which", "who", "to",
    "for", "of", "with", "without", "on", "in", "at", "from", "into", "about", "by", "as", "than", "the", "a",
    "an", "my", "your", "our", "his", "her", "their", "these", "those", "some", "any", "is", "are", "was", "be",
    "can", "could", "should", "would", "will", "want", "need", "lets", "um", "uh", "er", "like",
} | ru.OPEN_ENDINGS


def looks_unfinished(text: str) -> bool:
    """The words stop where a sentence cannot end ("what about the"): the speaker is thinking,
    not finished. Punctuation proves nothing: recognisers add a full stop at every pause."""
    words = re.sub(r"[^\w\s']", " ", text.lower()).replace("'", "").split()
    return len(words) >= 2 and words[-1] in _OPEN_ENDINGS


Span = tuple[int, int]  # first word, one past the last


class ClauseCutter:
    """Feed it the growing text of one utterance; it returns each step once.

    Its place in the text is kept as a number of WORDS, not characters: streaming recognisers
    go back and change punctuation and capitals in words they already sent, which shifts every
    character after them (first real run: steps arrived with their first letters cut off and the
    cutter stalled for 17 seconds)."""

    def __init__(self, min_words: int = 2, moved: Callable[[Span, Span | None], None] | None = None) -> None:
        """`moved`: told when a step turns out to stand at other words than when it was given
        (old span, new span), or at none because its words are to be handed out again (None)."""
        self.min_words = min_words
        self._moved = moved
        self._done = 0  # words of the text already handed out
        self.shown = 0  # words the planner has seen of it, finished or not
        self.given: list[str] = []
        # Steps cut from words that had not settled. Those words can still change ("open um
        # Chrome, don't" became "Open Chrome, don't ..."), and counting them lost the "don't":
        # until they settle, their place is found again in each version by what they say.
        self._ahead: list[str] = []
        self._loose: list[bool] = []  # each of them was guessed at the end of the words heard
        self._before_ahead = 0  # _done without them
        self._rewritten = False  # they became something else: cut no more ahead in this utterance
        self.spans: list[Span] = []  # which words each given step came from; none: (n, n)

    @property
    def started(self) -> bool:
        return bool(self.given)

    def _rest(self, text: str) -> str:
        return " ".join(text.split()[self._done:])

    def _find(self, words: list[str], start: int, clause: str) -> int | None:
        """Where `clause` ends in `words`, when it is what they begin with."""
        want = _letters(clause)
        for end in range(start + 1, min(len(words), start + 14) + 1):
            if _letters(tidy(" ".join(words[start:end]))) == want:
                return end
        return None

    def _sync(self, text: str, settled: bool = True, last: bool = False) -> None:
        """Put the place right for this version of the text. When a step cut ahead is not in it,
        all of it is still to be handed out: better an app opened twice than half a sentence."""
        if not self._ahead:
            return
        words, at = text.split(), self._before_ahead
        first = len(self.spans) - len(self._ahead)  # (they are always the newest steps)
        for i, (clause, loose) in enumerate(zip(self._ahead, self._loose, strict=True), first):
            end = self._find(words, at, clause)
            if end is not None and loose and not _ends_at(words, end):
                end = None  # "open Notes" was the start of "open Notes app settings": not that step
            if end is None:
                if not last and len(_letters(tidy(" ".join(words[at:])))) < len(_letters(clause)):
                    self._done = len(words)  # not there yet
                    return
                self._done, self._rewritten = self._before_ahead, True
                if settled:  # (until then the words may still come back)
                    for n in range(first, len(self.spans)):
                        self._place(n, None)
                break
            self._place(i, self._span(" ".join(words[at:end]), at))
            at = end
        else:
            self._done = at
        if settled:
            self._ahead, self._loose = [], []

    @staticmethod
    def _span(raw: str, start: int) -> Span:
        """The words of a step made of the words `raw`, without the joining words before it."""
        n = len(raw.split())
        return start + min(lead_words(raw), max(0, n - 1)), start + n

    def _place(self, i: int, span: Span | None) -> None:
        old, self.spans[i] = self.spans[i], span or (self._before_ahead, self._before_ahead)
        if self._moved is not None and span != old:
            self._moved(old, span)

    def _give(self, step: str, raw: str) -> None:
        """Record a step, made of the next words `raw`. Call before moving on past them."""
        self.given.append(step)
        self.spans.append(self._span(raw, self._done))

    @property
    def open_from(self) -> int:
        """Where the words that have not been handed out begin."""
        return self._done

    def _take(self, rest: str, upto: int) -> None:
        self._done += len(rest[:upto].split())

    def feed(self, stable: str) -> list[str]:
        """Steps that are now complete: each ends at a separator that is itself settled and is
        followed by the start of the next step."""
        out: list[str] = []
        self._sync(stable)
        while True:
            rest = self._rest(stable)
            m = _SEPARATOR.search(rest)
            while m is not None and _DICTATING.match(tidy(rest[:m.start()])) and m.end() < len(rest) \
                    and re.fullmatch(r",?\s+(?:and|и)\s+|,\s+", m.group(0), re.IGNORECASE) \
                    and not _AFTER_DICTATION.match(rest, m.end()):
                m = _SEPARATOR.search(rest, m.end())  # "type open the door and go home": one text
            if m is None or m.end() >= len(rest):
                break  # nothing after the separator yet: the speaker may still change course
            step = tidy(rest[:m.start()])
            # after a full stop, a step that does not begin with a command word ("In Safari.")
            # needs more to stand alone than one that does ("Open Safari.")
            need = self.min_words
            if m.group(0).lstrip()[:1] in ".?!" and not _STARTS_WITH_VERB.match(step):
                need = 4
            if len(step.split()) < need:
                if not step:
                    self._take(rest, m.end())  # the utterance began with "and then ...": skip it
                    continue
                # too short to stand alone ("Hi."): keep it attached to what follows
                nxt = _SEPARATOR.search(rest, m.end())
                if nxt is None or nxt.end() >= len(rest):
                    break
                step = tidy(rest[:nxt.start()])
                m = nxt
            if step:
                out.append(step)
                self._give(step, rest[:m.start()])
            self._take(rest, m.end())
        return out

    def open_clause(self, text: str, known: Callable[[str], bool]) -> tuple[str, int] | None:
        """"open Chrome" as soon as it is followed by anything that ends it, with how many words
        that is. Works on text that has not settled yet, so `known` must accept only the opening
        of apps and pages that exist: instant, and harmless if the speaker changes course."""
        self._sync(text, settled=False)
        if self._rewritten:
            return None
        rest = self._rest(text)
        for m in _OPEN_END.finditer(rest):
            clause = tidy(rest[:m.start()])
            if len(clause.split()) > 6:
                return None
            if clause and known(clause):
                return clause, len(rest[:m.start()].split())
        return None

    def eager_clause(self, text: str, harmless: Callable[[str], bool]) -> tuple[str, int] | None:
        """The step under way, when all that has been heard of it is already a command that is
        harmless to run on a guess ("open Chrome", "scroll down"), with how many words it takes.
        Nothing need follow it: the caller waits only until its words hold still."""
        self._sync(text, settled=False)
        if self._rewritten:
            return None
        rest = self._rest(text)
        clause = tidy(rest)
        if not clause or len(clause.split()) > 6 or looks_unfinished(rest) or rest.rstrip()[-1:] == "-":
            return None
        return (clause, len(rest.split())) if harmless(clause) else None

    def unfinished(self, stable: str, paused: bool) -> tuple[str, str, int] | None:
        """The step under way as far as it makes sense by itself, when there is more of it than
        before: up to the last comma or full stop, all of it when the speaker has paused, or
        every eight words when neither comes. Returns that, the part of it that is new, and how
        many words of the text it takes."""
        self._sync(stable)
        words = stable.split()
        end, seen = len(words), max(self.shown, self._done)
        if not paused or looks_unfinished(stable):
            marks = [i for i, w in enumerate(words, 1) if w[-1] in ",.;:?!"]
            if marks and marks[-1] - seen >= 2:
                end = marks[-1]
            elif end - seen < 8:
                return None
        if end - seen < 2:
            return None
        step = tidy(" ".join(words[self._done:end]))
        return (step, " ".join(words[seen:end]), end) if step else None

    def draft_span(self, text: str, end: int) -> Span:
        """The words of the step under way, up to `end`."""
        return self._span(" ".join(text.split()[self._done:end]), self._done)

    def take_words(self, clause: str, words: int, text: str = "", *, loose: bool = False) -> None:
        """Mark the next `words` words (of `text`), which may not have settled, as handed out as
        the step `clause`. `loose`: nothing came after them yet, so the step holds only if the
        words that come next begin another one (else all of them are handed out again)."""
        if not self._ahead:
            self._before_ahead = self._done
        self._ahead.append(clause)
        self._loose.append(loose)
        self._give(clause, " ".join(text.split()[self._done:self._done + words]) or " ".join(["-"] * words))
        self._done += words

    def pending(self, text: str) -> str:
        """The words heard so far that have not been handed out as a step."""
        self._sync(text)
        return tidy(self._rest(text))

    def take_pending(self, text: str) -> str:
        """Hand out the rest of `text` as a step now, without waiting for what comes next."""
        step = self.pending(text)
        if step:
            self._give(step, self._rest(text))
        self._done = len(text.split())
        return step

    def finish(self, final: str) -> list[str]:
        """The remaining steps, once the utterance is over (it may end with several: "select
        all and make it bold")."""
        self._sync(final, last=True)
        out = self.feed(final + " .")  # a closing mark lets the last separators count
        rest = tidy(self._rest(final))
        if rest:
            self._give(rest, self._rest(final))
            out.append(rest)
        self._done = len(final.split())
        return out
