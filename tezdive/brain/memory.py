"""What TezDive remembers between sessions, in one readable file on this Mac.

Four kinds, as in Mode:
    fact   about the user, in their own words: "Asha: message her on WhatsApp"
    usual  what they usually get or do, exactly, so "my usual" needs no question
    skill  a route that worked for one kind of request
    tip    a short note about one app's layout or behaviour

Looking things up needs no model call: facts always, the rest by the words of the request.
Nothing that looks like a password, code, card or ID number is ever saved. Nothing leaves the
Mac except the lines that go into a request's prompt.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

KINDS = ("fact", "usual", "skill", "tip")
DEFAULT_PATH = Path.home() / "Library/Application Support/TezDive/memory.json"

_SECRET = re.compile(
    r"\b(?:pass\s?(?:word|code|phrase)|pin|otp|one[- ]time|cvv|cvc|secret|api[ _-]?key|token|aadhaar|"
    r"pan (?:card|number)|passport|ssn|social security|account number|ifsc|card number)\b"
    r"|\d(?:[ -]?\d){7,}|\b(?:sk|pk|ghp|xox[abp])[-_]\w{8,}",
    re.IGNORECASE,
)
_STOP = {
    "a", "an", "the", "and", "or", "to", "of", "in", "on", "at", "for", "with", "my", "me", "i", "is", "are",
    "was", "it", "this", "that", "please", "can", "you", "could", "open", "go", "do", "what", "how", "show",
    "tell", "from", "up", "some", "new", "then", "now", "just", "want",
}
_VAGUE = re.compile(r"\b(?:usual|same as|like last time|again|as always|the normal)\b", re.IGNORECASE)


def words_of(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w not in _STOP and len(w) > 1:
            out.add(w[:-1] if len(w) > 3 and w.endswith("s") else w)
    return out


def looks_secret(text: str) -> bool:
    return bool(_SECRET.search(text))


@dataclass
class MemoryItem:
    id: str
    kind: str
    text: str
    subject: str = ""  # the app for a tip, the kind of request for a skill or usual
    keywords: str = ""
    created: float = 0.0
    used: float = 0.0
    uses: int = 0


class Memory:
    def __init__(self, path: Path | str | None = None, *, max_items: int = 300) -> None:
        self.path = Path(path) if path is not None else DEFAULT_PATH
        self.max_items = max_items
        self.items: list[MemoryItem] = []
        self._mtime = 0.0
        self.load()

    # ------------------------------------------------------------ the file
    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            fields = MemoryItem.__dataclass_fields__
            self.items = [MemoryItem(**{k: v for k, v in d.items() if k in fields}) for d in raw["items"]]
            self._mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            self.items = []
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("memory file not readable, left alone: %s", e)

    def _fresh(self) -> None:
        """The user may have edited the file since."""
        try:
            if self.path.stat().st_mtime != self._mtime:
                self.load()
        except OSError:
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        body = {"about": "What TezDive remembers about you. Edit or delete anything.",
                "items": [asdict(i) for i in self.items]}
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(body, f, indent=2, ensure_ascii=False)
        tmp.replace(self.path)
        self._mtime = self.path.stat().st_mtime

    # ------------------------------------------------------------ writing
    def remember(self, text: str, kind: str = "fact", subject: str = "", keywords: str = "") -> str:
        """Save one thing. Returns "added", "updated", "known" or "refused"."""
        text = " ".join(text.split())[:600] if kind != "skill" else text.strip()[:900]
        if not text or kind not in KINDS or looks_secret(f"{subject} {text}"):
            return "refused"
        self._fresh()
        mine = words_of(f"{subject} {text}")
        for it in self.items:
            if it.kind != kind:
                continue
            if it.text.casefold() == text.casefold():
                return "known"
            theirs = words_of(f"{it.subject} {it.text}")
            same_thing = kind in ("skill", "usual") and bool(subject) and it.subject.casefold() == subject.casefold()
            if same_thing or (mine and len(mine & theirs) / max(1, len(mine | theirs)) >= 0.7):
                it.text, it.keywords = text, keywords or it.keywords  # the newer wording wins
                self._save()
                return "updated"
        now = time.time()
        n = max((int(i.id[1:]) for i in self.items if i.id[1:].isdigit()), default=0) + 1
        self.items.append(MemoryItem(f"m{n}", kind, text, subject, keywords, now, now))
        if len(self.items) > self.max_items:  # the least used tip or skill makes room; facts stay
            old = min((i for i in self.items if i.kind != "fact"), key=lambda i: (i.uses, i.used), default=None)
            if old is not None:
                self.items.remove(old)
        self._save()
        return "added"

    def forget(self, about: str) -> list[str]:
        """Remove what matches best; returns the removed texts. "everything" clears it all."""
        self._fresh()
        if about.strip().lower() in ("everything", "all", "it all"):
            gone, self.items = [i.text for i in self.items], []
        else:
            want = words_of(about)
            scored = [(len(want & words_of(f"{i.subject} {i.text}")), i) for i in self.items]
            best = max((s for s, _ in scored), default=0)
            if not want or best == 0 or best / len(want) < 0.5:
                return []
            gone = [i.text for s, i in scored if s == best]
            self.items = [i for s, i in scored if s != best]
        self._save()
        return gone

    # ------------------------------------------------------------ reading
    def for_request(self, request: str, app: str = "", *, max_facts: int = 25) -> str:
        """The lines worth having for this request, or "" when nothing is known."""
        self._fresh()
        ask = words_of(f"{request} {app}")
        vague = bool(_VAGUE.search(request))

        def score(i: MemoryItem) -> int:
            return len(ask & words_of(f"{i.subject} {i.keywords}"))

        def rank(i: MemoryItem) -> tuple[int, int, float]:
            return score(i), i.uses, i.used

        facts = sorted((i for i in self.items if i.kind == "fact"),
                       key=lambda i: (len(ask & words_of(i.text)), i.created), reverse=True)[:max_facts]
        usuals = sorted((i for i in self.items if i.kind == "usual" and (vague or score(i))), key=rank, reverse=True)[:4]
        skills = sorted((i for i in self.items if i.kind == "skill" and score(i) >= 2), key=rank, reverse=True)[:1]
        tips = sorted((i for i in self.items if i.kind == "tip" and words_of(i.subject) & ask), key=rank, reverse=True)[:5]
        out = [f"- {i.text}" for i in facts]
        out += [f"- Usual, {i.subject}: {i.text}" for i in usuals]
        out += [f"- What worked before for \"{i.subject}\": {i.text}" for i in skills]
        out += [f"- {i.subject}: {i.text}" for i in tips]
        for i in (*usuals, *skills, *tips):
            i.uses, i.used = i.uses + 1, time.time()  # kept in memory; written with the next change
        return "\n".join(out)
