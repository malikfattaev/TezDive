"""The user's own words for a request: "Когда говорю «фокус», закрой Telegram". Kept in one readable
file, as {"фокус": "закрой Telegram"}. From then on "фокус", and nothing else said with it, is the same as
saying the request. No model is asked, neither to keep a rule nor to find it."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from pathlib import Path

from . import private_file, russian
from .called import unaddressed

log = logging.getLogger(__name__)

DEFAULT_PATH = Path.home() / "Library/Application Support/TezDive/rules.json"
_LONGEST = 5  # words that stand for a request

_SAY = r"(?:говорю|скажу|сказал|сказала|говорить|произношу|произнесу|услышишь)"
_MAKES = re.compile(
    r"^\W*(?:(?:запомни|сделай\s+так|давай\s+так|новое\s+правило|правило|слушай|и|а)[\s,:.—-]+(?:что\s+|чтобы\s+)?)*"
    rf"(?:(?:когда|если|как\s+только|(?:каждый|всякий)\s+раз,?\s+(?:когда|как))\s+(?:(?:я|ты|от\s+меня|тебе|буду|просто)\s+)*{_SAY}"
    r"(?:\s+тебе)?(?:\s+(?:слов\w+|фраз\w+))?|(?:по|на)\s+слов(?:о|у|ам|а))\b[\s:,—-]*(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL)
_QUOTED = re.compile(r"^[«\"“„'](?P<said>[^»\"”“']+)[»\"”“'][\s,:.—-]*(?P<do>.*)$", re.DOTALL)
_THEN = re.compile(r"^(?:(?:то|тогда|ты|сразу|надо|нужно|должен|должна|можешь)[\s,]+)+", re.IGNORECASE)
_LISTS = re.compile(r"^(?:какие|покажи|перечисли|назови|скажи|расскажи|есть|что)(?: (?:у меня|у тебя|мне|мои|есть|все|свои|за|сейчас|ли))*"
                    r" правила(?: (?:у меня|у тебя|есть|сейчас|ты знаешь|ты помнишь))*$")
_DROPS = re.compile(r"^(?:удали|убери|забудь|сотри|отмени) (?:(?P<all>все(?: мои)? правила)|правило(?: (?:про|для|со словом|по слову|на слово|слово))? (?P<said>.+))$")


def about_making(text: str) -> bool:
    """They have begun to say a rule: what it is to do must not be done now."""
    return _MAKES.match(unaddressed(text)) is not None


def made(text: str, is_command: Callable[[str], bool]) -> tuple[str, str] | None:
    """The words and the request of a rule; None when it is not clear where one ends and the other begins."""
    if (m := _MAKES.match(unaddressed(text))) is None:
        return None
    rest = m["rest"].strip()
    if quoted := _QUOTED.match(rest):
        cuts = [(quoted["said"], quoted["do"])]
    else:  # at a comma, else before the first word that begins a request
        cuts = [(rest[: c.start()], rest[c.end():]) for c in re.finditer(r"\s*[,:.—]\s+|\s+-\s+", rest)]
        cuts += [(rest[: c.start()], rest[c.end():]) for c in re.finditer(r"\s+", rest) if not re.search(r"[,:.]", rest[: c.start()])]
    for said, do in cuts:
        do = _THEN.sub("", do).strip().rstrip(".!,")
        if russian.plain(said) and is_command(do):
            return " ".join(re.sub(r"[^\w\s-]", " ", said).split()), do
    return None


def lists(text: str) -> bool:
    return _LISTS.match(russian.plain(unaddressed(text))) is not None


def drops(text: str) -> bool:
    return _DROPS.match(russian.plain(unaddressed(text))) is not None


class Rules:
    """`path`: where they are kept (None: only while this runs)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self._rules: dict[str, str] = {}
        self._read_at = 0.0  # the time of the file that was read

    def all(self) -> dict[str, str]:
        """Read again when the file has changed: they may edit it."""
        if self.path is not None:
            try:
                if (changed := self.path.stat().st_mtime) != self._read_at:
                    self._read_at = changed
                    self._rules = {str(k): str(v) for k, v in json.loads(self.path.read_text("utf-8")).items()}
            except FileNotFoundError:
                self._rules = {}
            except (OSError, ValueError, AttributeError) as e:
                log.warning("rules not read, left alone: %s", e)
        return self._rules

    def find(self, text: str) -> str | None:
        """The words of the rule that this is, to the letter: not "я потерял фокус"."""
        heard = russian.sound(unaddressed(text))
        return next((said for said in self.all() if heard and russian.sound(said) == heard), None)

    def add(self, said: str, do: str) -> bool:
        if len(said.split()) > _LONGEST:
            return False
        old = self.find(said)
        return self._save({**{k: v for k, v in self.all().items() if k != old}, said: do})

    def drop(self, text: str) -> list[str] | None:
        """Forgets the rules they ask to forget; None when this is no such request, or there is no such rule
        (a mail program has rules, too)."""
        if (m := _DROPS.match(russian.plain(unaddressed(text)))) is None:
            return None
        gone = list(self.all()) if m["all"] else [s for s in (self.find(m["said"]),) if s is not None]
        if not gone:
            return None
        return gone if self._save({k: v for k, v in self.all().items() if k not in gone}) else None

    def _save(self, rules: dict[str, str]) -> bool:
        if self.path is not None:
            try:
                private_file.save(self.path, rules)
                self._read_at = self.path.stat().st_mtime
            except OSError as e:
                log.warning("rules not saved: %s", e)
                return False
        self._rules = rules
        return True
