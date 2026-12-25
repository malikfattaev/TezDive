"""What this user calls programs and sites, learned from use: no name is written into the code.

The first time a name is said ("открой ютуб"), the planner works out what to open. The pair is kept
in one readable file, and from then on the rules open it at once, with no model: whatever the site
or program, whatever they call it."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from pathlib import Path

from . import private_file
from .types import now_ms

log = logging.getLogger(__name__)

DEFAULT_PATH = Path.home() / "Library/Application Support/TezDive/names.json"
_AGAIN_MS = 20_000  # asked for again this soon after it was opened from here: it was the wrong thing
_ENDING = re.compile(r"(?:ами|ями|ах|ях|ов|ев|ом|ем|ой|ей|ую|а|я|у|ю|е|ы|и|о)$")  # "телегу", "телега"


def _key(said: str) -> str:
    words = " ".join(re.sub(r"[^\w\s]", " ", said.lower().replace("ё", "е")).split())
    return _ENDING.sub("", words) if re.search(r"[а-я]", words) and len(words) > 3 else words


class Names:
    """`path`: where the pairs are kept (None: only while this runs)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self._known: dict[str, str] = {}
        self._served: dict[str, float] = {}  # when each was last opened from here
        if self.path is not None and self.path.exists():
            try:
                self._known = {str(k): str(v) for k, v in json.loads(self.path.read_text("utf-8")).items()}
            except (OSError, ValueError, AttributeError) as e:
                log.warning("names not read (%s): starting with none", e)

    def find(self, said: str) -> str | None:
        """The program or address they mean by this name, when it has been learned."""
        return self._known.get(_key(said))

    def sounding(self, heard: set[str], sound: Callable[[str], str]) -> str | None:
        """What was learned under a name that sounds just so, in whichever alphabet it was written."""
        meant = {target for said, target in self._known.items() if len(own := sound(said)) > 3 and own in heard}
        return meant.pop() if len(meant) == 1 else None

    def learn(self, said: str, target: str) -> None:
        key = _key(said)
        if key and target and self._known.get(key) != target:
            self._known[key] = target
            self._save()

    def asked(self, said: str) -> None:
        """They ask to open this now. Asked again right after it was opened from here, it was not
        what they meant: it is forgotten, and the planner finds out anew."""
        key = _key(said)
        if key not in self._known:
            return
        if now_ms() - self._served.get(key, float("-inf")) < _AGAIN_MS:
            del self._known[key], self._served[key]
            self._save()
        else:
            self._served[key] = now_ms()

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            private_file.save(self.path, dict(sorted(self._known.items())))
        except OSError as e:
            log.warning("names not saved: %s", e)
