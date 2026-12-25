"""safety gate: classify every action before it runs, pause on risky ones.

`RuleSafetyGate.assess()` is pure, fast (no model call, ~tens of microseconds) and uses
only the action, the snapshot it will run against and the data table in `rules.py`:

    SAFE     scroll, move, wait, say, ask, done (nothing changes)
    NORMAL   ordinary clicks, typing, keys, opening ordinary apps
    CONFIRM  send / submit / post / delete / trash / erase / buy / pay / transfer /
             sign / approve / uninstall / discard / sign out everywhere; Enter in a
             message field; typing into a password or card field; opening System
             Settings, Keychain, Terminal and similar; risky key combos (cmd+enter, ...)
    BLOCKED  destructive shell commands typed into a terminal; typing text that looks
             like a secret (private key, API token, credential assignment)

`confirm()` publishes NeedsConfirmation and waits a pause window. Three modes:

    "approve" proceed only on an explicit `approve()`; give up after `approve_timeout_s`. What
              every agent uses unless TEZDIVE_CONFIRM_MODE says otherwise: after a three-second
              pause a test email once went to a misheard address
    "pause"   (Skydive's behaviour) proceed after `pause_s` unless cancelled
    "countdown" live mode with the overlay (the owner's choice, 2026-12-16): publish Countdown
              with what will be done and the button, count `countdown_s` (10 s), then do it. A go
              word or the ring's "go_now" acts at once; a refusal, "cancel" or StopRequested
              cancels; anything else heard (pause()), a mouse move of a few points, a click or a
              key pauses it, and a paused count never runs out: only a go word or "resume"
              continues it (after `approve_timeout_s` paused, it gives up, nothing done). It
              falls back to the explicit yes when nobody sees the ring (`seen` False: no
              overlay), when VoiceOver is on, for BLOCKED actions, and when the recipient was not
              named by the user or the recipient or amount cannot be read (countdown.needs_a_yes).
              The runner looks at the screen again before acting, as after a yes.

Cancel = StopRequested or UserInterrupted on the bus, or `cancel()`. `approve()` also
ends a "pause" window early. BLOCKED actions always need an explicit approve, in either
mode. The result of the last confirm is in `last_outcome`.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
from collections import Counter
from typing import Any

from ..core.events import Countdown, EventBus, NeedsConfirmation, StopRequested, UserInterrupted
from ..core.interfaces import SafetyDecision, SafetyGate
from ..core.keys import KeyCombo, parse_combo
from ..core.types import Action, ActionKind, AXSnapshot, Point, Risk, Target, UIElement, now_ms
from .answer import Question, verbs_for
from .card import card_for, category, recipients
from .countdown import needs_a_yes, voiceover_on, what
from .rules import DEFAULT_TABLE, SafetyTable, normalize

_ORDER = {Risk.SAFE: 0, Risk.NORMAL: 1, Risk.CONFIRM: 2, Risk.BLOCKED: 3}
_SAFE_KINDS = {ActionKind.SCROLL, ActionKind.MOVE, ActionKind.WAIT, ActionKind.SAY,
               ActionKind.ASK, ActionKind.DONE, ActionKind.VOLUME, ActionKind.PLAYBACK}
# Shortcuts that open an address or search box: Enter there goes somewhere, it does not send.
_BOX_KEYS = ("cmd+l", "cmd+t", "cmd+f", "cmd+k", "cmd+space", "cmd+shift+g", "cmd+shift+p", "cmd+p", "ctrl+l", "ctrl+f")
_CLICK_KINDS = {ActionKind.CLICK, ActionKind.DOUBLE_CLICK, ActionKind.POINT}
# What the user can turn the question off for, and the categories of rules.py it covers
_ASKED_AS = {"send": "send", "submit": "send", "post": "send", "delete": "delete", "trash": "delete", "erase": "delete",
             "discard": "delete", "uninstall": "delete", "purchase": "pay", "transfer": "pay", "confirm_payment": "pay"}
_TOKEN = re.compile(r"[A-Za-z0-9+/=_\-]+")


def _max(a: tuple[Risk, str], b: tuple[Risk, str]) -> tuple[Risk, str]:
    return b if _ORDER[b[0]] > _ORDER[a[0]] else a


def _shannon_bits(s: str) -> float:
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values())


def _quote(s: str, limit: int = 40) -> str:
    s = " ".join(s.split())
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    return s


def _combo_str(c: KeyCombo) -> str:
    return "+".join((*c.modifiers, c.key))


def _not_asked() -> set[str]:
    """Kinds of risky actions the user does not want to be asked about now: "send", "delete", "pay"."""
    return {w.strip() for w in os.environ.get("TEZDIVE_DONT_ASK", "").split(",") if w.strip()}


def _app_name(text: str) -> str:
    """Normalised app name from an OPEN argument: path basename without .app/.exe."""
    t = normalize(text).rstrip("/")
    if "://" not in t:
        t = t.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    for ext in (".app", ".exe", ".desktop", ".lnk"):
        t = t.removesuffix(ext)
    return t.strip()


def _in_names(name: str, names: tuple[str, ...]) -> bool:
    n = normalize(name)
    return any(n == normalize(x) or n.startswith(normalize(x) + " ") for x in names)


class RuleSafetyGate(SafetyGate):
    def __init__(
        self,
        bus: EventBus | None = None,
        *,
        mode: str = "pause",
        pause_s: float = 3.0,
        approve_timeout_s: float = 60.0,
        cancel_on_interrupt: bool = True,
        table: SafetyTable = DEFAULT_TABLE,
        countdown_s: float = 10.0,
    ) -> None:
        if mode not in ("pause", "approve", "countdown"):
            raise ValueError(f"mode must be 'pause', 'approve' or 'countdown', not {mode!r}")
        self.bus = bus
        self.mode = mode
        self.pause_s = pause_s
        self.approve_timeout_s = approve_timeout_s
        self.cancel_on_interrupt = cancel_on_interrupt
        self.answer_by_hand = False  # the yes is typed or clicked: their input is not a refusal
        self.countdown_s = countdown_s
        self.seen = True  # countdown mode: somebody can see the ring (else the explicit yes)
        self.voiceover: Any = voiceover_on  # () -> bool, asked at each countdown
        self.task_id = ""  # the task asking, for Countdown events (set by the runner)
        self.said: list[str] = []  # what the user said lately (a recipient must come from it)
        self.countdown: Countdown | None = None  # the count under way, as last published
        self._poked: asyncio.Event | None = None
        self._must_approve = False
        self.asking = 0  # id of the NeedsConfirmation that is waiting (0: none)
        self.question: Question | None = None  # what has been said about it
        self._judged: AXSnapshot | None = None  # the window the last action was judged against
        self._sent_to: dict[str, str] = {}  # a draft's Subject field id -> who its To field said
        self._typed = ""  # what was typed since the last click: Enter now may send it
        self._box = False  # it went into a box a shortcut opened: an address, a search
        self.table = table
        self.last_outcome = ""  # approved | timeout_proceed | timeout_denied | cancelled | stopped | interrupted
        self._lock = asyncio.Lock()
        self._pending: asyncio.Future[str] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[Any] | None = None

    # ================================================================ assess

    def risk(self, action: Action, snapshot: AXSnapshot | None) -> Risk:
        """What it is in itself, whatever the user has said needs no question."""
        return self._classify(action, snapshot)[0]

    def assess(self, action: Action, snapshot: AXSnapshot | None) -> SafetyDecision:
        risk, reason = self._classify(action, snapshot)
        if risk == Risk.CONFIRM and _ASKED_AS.get(category(reason), "") in _not_asked():
            risk = Risk.NORMAL  # the user said once that this needs no question
        self._note_typing(action)
        self._judged = snapshot
        if snapshot is not None:
            self._note_recipients(snapshot)
        return SafetyDecision(risk=risk, reason=reason, preview=self.preview(action, snapshot))

    def _note_typing(self, action: Action) -> None:
        if action.kind == ActionKind.TYPE:
            self._typed = action.text
        elif action.kind == ActionKind.KEY and action.text.lower().replace(" ", "") in _BOX_KEYS:
            self._typed, self._box = "", True
        elif action.kind in _CLICK_KINDS or action.kind in (ActionKind.OPEN, ActionKind.QUIT, ActionKind.WINDOW):
            self._typed, self._box = "", False

    def _note_recipients(self, snap: AXSnapshot) -> None:
        """Who each draft goes to, while its To field can be read: Gmail folds the field away once
        the Subject is typed, and the card would then say it cannot tell, which asks for the
        explicit yes instead of the count on the Send button (16 Dec, the owner's demo)."""
        try:
            ids, who = recipients(snap)
        except Exception:  # noqa: BLE001 - a window that cannot be read is simply not noted
            return
        for i in ids:
            self._sent_to.pop(i, None)
            self._sent_to[i] = who
        while len(self._sent_to) > 32:
            self._sent_to.pop(next(iter(self._sent_to)))

    def _classify(self, action: Action, snap: AXSnapshot | None) -> tuple[Risk, str]:
        k = action.kind
        if k in _SAFE_KINDS:
            return Risk.SAFE, f"{k.value} changes nothing"
        if k in _CLICK_KINDS:
            return self._click(action.target, snap)
        if k == ActionKind.RIGHT_CLICK:
            return Risk.NORMAL, "right-click opens a menu"
        if k == ActionKind.DRAG:
            r = self._click(action.to, snap)
            if r[0] != Risk.NORMAL:
                return r[0], "drag onto " + r[1]
            return Risk.NORMAL, "drag"
        if k == ActionKind.TYPE:
            return self._type(action, snap)
        if k == ActionKind.KEY:
            return self._key(action, snap)
        if k == ActionKind.OPEN or (k == ActionKind.WINDOW and "://" in action.text):
            return self._open(action.text)
        return Risk.NORMAL, f"{k.value}"

    # -- element helpers ---------------------------------------------------
    def _resolve(self, target: Target | None, snap: AXSnapshot | None) -> UIElement | None:
        if target is None or snap is None:
            return None
        if target.element:
            return snap.elements.get(target.element)
        if target.point:
            return self._element_at(target.point, snap)
        return None

    @staticmethod
    def _element_at(p: Point, snap: AXSnapshot) -> UIElement | None:
        hit = None
        for el in snap.elements.values():  # reading order: later = deeper / on top
            if el.bounds and el.bounds.contains(p):
                hit = el
        return hit

    @staticmethod
    def _focused(snap: AXSnapshot | None) -> UIElement | None:
        if snap is None:
            return None
        focused = [el for el in snap.elements.values() if el.focused]
        return focused[-1] if focused else None

    def _is_control(self, el: UIElement) -> bool:
        role = normalize(el.role)
        if role in self.table.control_roles:
            return True
        if role in self.table.editable_roles or role in ("window", "group", "list", "row", "document"):
            return False
        # pressable "other"/"text" nodes (web divs acting as buttons) with a short label
        return "press" in el.actions and len(el.name.split()) <= 6

    def _is_editable(self, el: UIElement) -> bool:
        return normalize(el.role) in self.table.editable_roles or bool(el.extra.get("editable"))

    def _labels(self, el: UIElement) -> list[str]:
        out = [el.name]
        for key in ("title", "description", "help", "identifier"):
            v = el.extra.get(key)
            if isinstance(v, str):
                out.append(v)
        # a control's value is sometimes its visible label (popup buttons, some web buttons)
        if el.value and len(el.value) <= 60:
            out.append(el.value)
        return [s for s in out if s]

    def _field_texts(self, el: UIElement) -> list[str]:
        out = [el.name]
        for key in ("placeholder", "description", "title", "help", "identifier", "label"):
            v = el.extra.get(key)
            if isinstance(v, str):
                out.append(v)
        return [s for s in out if s]

    def _match_label(self, text: str, role: str | None) -> tuple[Risk, str] | None:
        """Control rules against one label. role None = pointer description (any role)."""
        if not text.strip():
            return None
        if self.table.phrases("neutral_words").find(text):
            return None
        norm = normalize(text).strip(" .!?…:'\"")
        best: tuple[Risk, str] | None = None
        for rule, words, exact in self.table.compiled_rules():
            if role is not None and rule.roles and normalize(role) not in rule.roles:
                continue
            hit = words.find(text)
            if hit is None and norm in exact:
                hit = norm
            if hit is not None:
                cand = (rule.risk, f"{rule.category}: '{_quote(text)}' matches '{hit}'")
                best = cand if best is None else _max(best, cand)
        return best

    def _control_risk(self, el: UIElement) -> tuple[Risk, str] | None:
        if not self._is_control(el):
            return None
        best: tuple[Risk, str] | None = None
        for label in self._labels(el):
            r = self._match_label(label, el.role)
            if r is not None:
                best = r if best is None else _max(best, r)
        return best

    # -- clicks ------------------------------------------------------------
    def _click(self, target: Target | None, snap: AXSnapshot | None) -> tuple[Risk, str]:
        if target is None:
            return Risk.NORMAL, "click at the pointer"
        if target.description:
            r = self._match_label(target.description, None)
            return r if r else (Risk.NORMAL, "pointer target")
        el = self._resolve(target, snap)
        if el is None:
            return Risk.NORMAL, "target not in snapshot"
        r = self._control_risk(el)
        return r if r else (Risk.NORMAL, f"{el.role} '{_quote(el.name)}'")

    # -- typing ------------------------------------------------------------
    def _is_secure_field(self, el: UIElement) -> bool:
        sub = str(el.extra.get("subrole", "")) + " " + str(el.extra.get("role_raw", ""))
        if "secure" in sub.lower() or el.extra.get("secure") or el.extra.get("protected"):
            return True
        if normalize(el.role) in ("passwordfield", "securetextfield"):
            return True
        ps = self.table.phrases("secure_field_words")
        return any(ps.find(t) for t in self._field_texts(el))

    def _is_message_field(self, el: UIElement | None, snap: AXSnapshot | None) -> bool:
        if el is None or not self._is_editable(el):
            return False
        texts = self._field_texts(el)
        if normalize(el.role) == "searchfield" or any(
            self.table.phrases("search_field_words").find(t) for t in texts
        ):
            return False
        if snap is not None and _in_names(snap.app, self.table.chat_apps):
            return True
        ps = self.table.phrases("message_field_words")
        return any(ps.find(t) for t in texts)

    def _enter_sends(self, el: UIElement | None, snap: AXSnapshot | None, text: str) -> bool:
        """Enter after typing `text` sends it to somebody, as far as can be told in a program nobody
        has described: the field is not a search, an address, a password, a terminal or a document,
        and the text reads like a message, or the field lies at the bottom of the window as chat
        boxes do. (23 Dec: a box named "Ask me anything", and one not in the snapshot yet, were sent
        without the yes.)"""
        if self._is_message_field(el, snap):
            return not self._is_mail_body(el, snap)
        if not text.strip() or self._is_terminal(el, snap):
            return False
        message = len(text.split()) >= 4
        if el is None or normalize(el.role) in ("group", "window", "other"):  # not known where it went
            return message and not self._box
        if not self._is_editable(el) or self._is_secure_field(el) or normalize(el.role) == "searchfield":
            return False
        if any(self.table.phrases(kind).find(t) for t in self._field_texts(el)
               for kind in ("search_field_words", "address_field_words", "document_field_words")):
            return False
        if self._is_mail_body(el, snap) or el.bounds is not None and el.bounds.h >= 200:
            return False
        return message or self._at_the_bottom(el, snap)

    @staticmethod
    def _at_the_bottom(el: UIElement, snap: AXSnapshot | None) -> bool:
        boxes = [e.bounds for e in snap.elements.values() if e.bounds is not None] if snap is not None else []
        if el.bounds is None or el.bounds.w < 200 or len(boxes) < 2:
            return False
        top, bottom = min(b.y for b in boxes), max(b.y + b.h for b in boxes)
        return bottom - top > 300 and el.bounds.y + el.bounds.h / 2 > top + 0.75 * (bottom - top)

    @staticmethod
    def _multiline(el: UIElement) -> bool:
        """It holds several lines: a text area (Gmail's body is one in Chrome), a document, or a
        field at least three lines tall."""
        return (str(el.extra.get("ax_role", "")) == "AXTextArea" or normalize(el.role) in ("textarea", "document")
                or bool(el.extra.get("multiline")) or el.bounds is not None and el.bounds.h >= 60)

    def _is_mail_body(self, el: UIElement | None, snap: AXSnapshot | None) -> bool:
        """The body of an email being written (Gmail, Mail, Outlook): Enter there starts a new
        line, it does not send. A chat box sends on Enter, however tall it is: never one in a chat
        app, and only a field called a body or lying just below a Subject line. (16 Dec: Enter for
        a new line in Gmail's body was taken for a send, and the email was never finished.)"""
        if el is None or not self._is_editable(el) or not self._multiline(el):
            return False
        if snap is not None and _in_names(snap.app, self.table.chat_apps):
            return False
        if any(self.table.phrases("mail_body_words").find(t) for t in self._field_texts(el)):
            return True
        if snap is None or el.bounds is None:
            return False
        subject = self.table.phrases("subject_field_words")
        b = el.bounds
        for other in snap.elements.values():
            o = other.bounds
            if other is el or o is None or not self._is_editable(other) or self._multiline(other) \
                    or not any(subject.find(t) for t in self._field_texts(other)):
                continue
            overlap = min(b.x + b.w, o.x + o.w) - max(b.x, o.x)
            gap = b.y - (o.y + o.h)
            if overlap >= 0.5 * min(b.w, o.w) and -4 <= gap <= 200:
                return True
        return False

    def soft_newlines(self, action: Action, snap: AXSnapshot | None) -> bool:
        """New lines typed here must be Shift+Enter: a chat box or an email body, where a plain
        Enter sends (or may send). The runner types the lines of such text with Shift+Enter
        between them; a last Enter stays Enter, and is judged as a send where it is one."""
        el = self._resolve(action.target, snap) or self._focused(snap)
        return self._is_message_field(el, snap) or self._is_mail_body(el, snap)

    def _is_terminal(self, el: UIElement | None, snap: AXSnapshot | None) -> bool:
        if snap is not None and _in_names(snap.app, self.table.terminal_apps):
            return True
        if el is not None:
            ps = self.table.phrases("terminal_field_words")
            return any(ps.find(t) for t in [*self._field_texts(el), el.role])
        return False

    def secret_risk(self, text: str) -> tuple[Risk, str] | None:
        """Does `text` look like a secret? Specific formats are BLOCKED; a generic
        high-entropy token gets `table.entropy_risk` (CONFIRM by default)."""
        for pat, rx in self.table.compiled_patterns("secret_patterns"):
            if rx.search(text):
                return pat.risk, f"looks like a secret ({pat.reason})"
        t = self.table
        for tok in _TOKEN.findall(text):
            if (
                len(tok) >= t.entropy_min_len
                and any(c.isdigit() for c in tok)
                and any(c.islower() for c in tok)
                and any(c.isupper() for c in tok)
                and _shannon_bits(tok) >= t.entropy_bits_per_char
            ):
                return t.entropy_risk, "looks like a secret (high-entropy token)"
        return None

    def shell_risk(self, text: str) -> tuple[Risk, str] | None:
        best: tuple[Risk, str] | None = None
        for pat, rx in self.table.compiled_patterns("shell_patterns"):
            if rx.search(text):
                cand = (pat.risk, f"shell: {pat.reason}")
                best = cand if best is None else _max(best, cand)
        return best

    def _type(self, action: Action, snap: AXSnapshot | None) -> tuple[Risk, str]:
        el = self._resolve(action.target, snap) or self._focused(snap)
        result: tuple[Risk, str] = (Risk.NORMAL, "typing")
        if r := self.secret_risk(action.text):
            result = _max(result, r)
        if self._is_terminal(el, snap) and (r := self.shell_risk(action.text)):
            result = _max(result, r)
        if el is not None and self._is_secure_field(el):
            result = _max(result, (Risk.CONFIRM, f"typing into secure field '{_quote(el.name)}'"))
        if action.text.endswith(("\n", "\r")) and self._enter_sends(el, snap, action.text):
            result = _max(result, (Risk.CONFIRM, "send: typed text ends with Enter in a message field"))
        return result

    # -- keys --------------------------------------------------------------
    def _key(self, action: Action, snap: AXSnapshot | None) -> tuple[Risk, str]:
        try:
            combo = parse_combo(action.text)
        except ValueError:
            return Risk.NORMAL, f"unparsed key {action.text!r}"
        cs = _combo_str(combo)
        el = self._resolve(action.target, snap) or self._focused(snap)
        result: tuple[Risk, str] = (Risk.NORMAL, f"key {cs}")
        for rule in self.table.key_rules:
            try:
                if _combo_str(parse_combo(rule.combo)) != cs:
                    continue
            except ValueError:
                continue
            hit: tuple[Risk, str] | None = None
            if rule.when == "always":
                hit = (rule.risk, f"{rule.category}: key {cs}")
            elif rule.when == "no_text_focus":
                if el is not None and not self._is_editable(el):
                    hit = (rule.risk, f"{rule.category}: key {cs} with {el.role} focused")
            elif rule.when == "message_focus":
                if self._enter_sends(el, snap, self._typed) if cs == "enter" else self._is_message_field(el, snap):
                    hit = (rule.risk, f"{rule.category}: key {cs} in a message field")
            elif rule.when == "control_focus" and el is not None and (r := self._control_risk(el)):
                hit = (r[0], f"key {cs} activates {r[1]}")
            if hit:
                result = _max(result, hit)
        return result

    # -- open --------------------------------------------------------------
    def _open(self, text: str) -> tuple[Risk, str]:
        t = normalize(text)
        for prefix in self.table.sensitive_url_prefixes:
            if t.startswith(prefix):
                return Risk.CONFIRM, f"opens sensitive location '{_quote(text)}'"
        if "://" in t:
            return Risk.NORMAL, "open url"
        name = _app_name(text)
        if any(name == normalize(a) for a in self.table.sensitive_apps):
            return Risk.CONFIRM, f"opens sensitive app '{_quote(text)}'"
        return Risk.NORMAL, "open app"

    # ================================================================ preview

    def _target_label(self, target: Target | None, snap: AXSnapshot | None) -> str:
        if target is None:
            return "the pointer position"
        if target.description:
            return f"'{_quote(target.description)}'"
        el = self._resolve(target, snap)
        if el is not None:
            label = el.name or (el.value if not self._is_editable(el) else "") or el.extra.get("placeholder", "")
            if label:
                return f"'{_quote(str(label))}'"
            return f"{el.role} #{el.id}"
        if target.element:
            return f"#{target.element}"
        if target.point:
            return f"point ({target.point.x:g}, {target.point.y:g})"
        return "?"

    def preview(self, action: Action, snapshot: AXSnapshot | None = None) -> str:
        """One line for a human: "Click 'Send' in Mail"."""
        k = action.kind
        where = f" in {snapshot.app}" if snapshot is not None and snapshot.app else ""
        tl = self._target_label(action.target, snapshot)
        if k == ActionKind.CLICK or k == ActionKind.POINT:
            return f"Click {tl}{where}"
        if k == ActionKind.DOUBLE_CLICK:
            return f"Double-click {tl}{where}"
        if k == ActionKind.RIGHT_CLICK:
            return f"Right-click {tl}{where}"
        if k == ActionKind.MOVE:
            return f"Move the pointer to {tl}{where}"
        if k == ActionKind.DRAG:
            return f"Drag {tl} to {self._target_label(action.to, snapshot)}{where}"
        if k == ActionKind.SCROLL:
            n = f" {action.amount}" if action.amount else ""
            on = f" on {tl}" if action.target else ""
            return f"Scroll {action.direction or 'down'}{n}{on}{where}"
        if k == ActionKind.TYPE:
            el = self._resolve(action.target, snapshot) or self._focused(snapshot)
            text = action.text
            masked = (el is not None and self._is_secure_field(el)) or self.secret_risk(text)
            shown = f"{'•' * 8} ({len(text)} chars)" if masked else json.dumps(_quote(text, 60), ensure_ascii=False)
            into = ""
            if action.target is not None:
                into = f" into {tl}"
            elif el is not None:
                into = f" into {self._target_label(Target(element=el.id), snapshot)}"
            return f"Type {shown}{into}{where}"
        if k == ActionKind.KEY:
            try:
                c = parse_combo(action.text)
                pretty = "+".join(p.capitalize() if len(p) > 1 else p.upper() for p in (*c.modifiers, c.key))
            except ValueError:
                pretty = action.text
            return f"Press {pretty}{where}"
        if k == ActionKind.OPEN:
            return f"Open '{_quote(action.text)}'"
        if k == ActionKind.QUIT:
            return f"Quit '{_quote(action.text)}'" if action.text else f"Quit the app{where}"
        if k == ActionKind.WAIT:
            return f"Wait {action.amount} ms"
        if k == ActionKind.SAY:
            return f"Say {json.dumps(_quote(action.text, 60), ensure_ascii=False)}"
        if k == ActionKind.ASK:
            return f"Ask {json.dumps(_quote(action.text, 60), ensure_ascii=False)}"
        if k == ActionKind.DONE:
            return f"Finish: {json.dumps(_quote(action.text, 60), ensure_ascii=False)}"
        return action.raw or k.value

    # ================================================================ confirm

    @property
    def pending(self) -> bool:
        return self._pending is not None and not self._pending.done()

    @property
    def needs_yes(self) -> bool:
        """Something is waiting that will not happen without approve()."""
        return self.pending and self._must_approve

    def _resolve_pending(self, outcome: str) -> bool:
        fut = self._pending
        if fut is None or fut.done():
            return False
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and running is not loop:  # called from another thread
            def _set() -> None:
                if not fut.done():
                    fut.set_result(outcome)

            loop.call_soon_threadsafe(_set)
        else:
            fut.set_result(outcome)
        return True

    def approve(self) -> bool:
        """Approve the pending confirmation. Returns False if nothing was pending."""
        return self._resolve_pending("approved")

    def cancel(self) -> bool:
        """Cancel the pending confirmation. Returns False if nothing was pending."""
        return self._resolve_pending("cancelled")

    async def _watch_bus(self, q: asyncio.Queue[Any], since_ms: float, fut: asyncio.Future[str]) -> None:
        while not fut.done():
            ev = await q.get()
            if ev.at_ms < since_ms:
                continue  # left over from before this pause
            outcome = None
            if isinstance(ev, StopRequested):
                outcome = "stopped"
            elif isinstance(ev, UserInterrupted) and self.counting:
                self.pause("")  # a hand on the mouse or the keys: wait for them
            elif isinstance(ev, UserInterrupted) and self.cancel_on_interrupt \
                    and not (self.answer_by_hand and self._must_approve):
                outcome = "interrupted"
            if outcome and not fut.done():
                fut.set_result(outcome)

    def _card(self, action: Action, decision: SafetyDecision, preview: str) -> dict[str, Any]:
        snap = self._judged
        el = self._resolve(action.target, snap) or self._focused(snap)
        secret = bool(self.secret_risk(action.text)) or (el is not None and self._is_secure_field(el))
        try:
            return card_for(action, decision.reason, preview, snap, secret=secret, known=self._sent_to)
        except Exception:  # noqa: BLE001 - the question must be asked whatever the window looks like
            return {}

    # ================================================================ countdown

    @property
    def counting(self) -> bool:
        """A countdown is under way, counting or paused."""
        return self.pending and self.countdown is not None

    def heard_from_user(self, text: str) -> None:
        """Words the user said to TezDive: a recipient on a card must be named in them."""
        if text.strip():
            self.said = [*self.said[-30:], text.strip()]

    def _poke(self, change: Any) -> bool:
        """Run `change` on the loop the countdown waits on (callers may be on other threads)."""
        loop, poked = self._loop, self._poked
        if not self.counting or loop is None or poked is None:
            return False
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            change()
            poked.set()
        else:
            loop.call_soon_threadsafe(lambda: (change(), poked.set()))
        return True

    def pause(self, heard: str) -> bool:
        """Something was heard, or the user's hand moved: the count stops until a go or resume."""
        cd = self.countdown
        if cd is None or cd.state not in ("counting", "paused") or cd.state == "paused" and not heard.strip():
            return False

        def change() -> None:
            cd.state, cd.heard = "paused", heard.strip() or cd.heard
        return self._poke(change)

    def resume(self) -> bool:
        """The ring's "resume": count on from where it stopped."""
        cd = self.countdown
        if cd is None or cd.state != "paused":
            return False

        def change() -> None:
            cd.state, cd.heard = "counting", ""
        return self._poke(change)

    def _publish_count(self, **change: Any) -> None:
        cd = self.countdown
        if cd is None:
            return
        for k, v in change.items():
            setattr(cd, k, v)
        if self.bus is not None:
            self.bus.publish(Countdown(cd.task_id, cd.state, round(max(cd.seconds_left, 0.0), 2), cd.total, cd.what,
                                       cd.target, cd.heard))

    async def _count(self, fut: asyncio.Future[str]) -> str:
        """Count down; the outcome when it ends."""
        cd = self.countdown
        assert cd is not None and self._poked is not None
        poked = self._poked
        last, shown = now_ms(), cd.state
        paused_since = last
        self._publish_count()
        while not fut.done():
            if cd.state == "counting":
                wait = min(cd.seconds_left, 1.0)
            else:
                wait = self.approve_timeout_s - (now_ms() - paused_since) / 1000
            poked.clear()
            waiter = asyncio.ensure_future(poked.wait())
            try:
                await asyncio.wait({fut, waiter}, timeout=max(wait, 0.0), return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiter.cancel()
            now = now_ms()
            if shown == "counting":
                cd.seconds_left -= (now - last) / 1000
            last = now
            if fut.done():
                break
            if cd.state != shown:
                shown = cd.state
                paused_since = now
                self._publish_count()
                continue
            if poked.is_set():
                self._publish_count()  # what paused it, heard in full
            if cd.state == "paused":
                if (now - paused_since) / 1000 >= self.approve_timeout_s:
                    return "timeout_denied"
                continue
            if cd.seconds_left <= 0.005:
                return "countdown_done"
            self._publish_count()  # about once a second
        return fut.result()

    async def _countdown(self, action: Action, decision: SafetyDecision, card: dict[str, Any],
                         preview: str) -> Countdown | None:
        """The countdown for this action, or None when it needs the explicit yes."""
        if self.mode != "countdown" or not self.seen or decision.risk == Risk.BLOCKED:
            return None
        if needs_a_yes(card, decision.reason, " ".join(self.said)):
            return None
        try:
            if await asyncio.to_thread(self.voiceover):
                return None
        except Exception:  # noqa: BLE001 - cannot tell: ask
            return None
        el = self._resolve(action.target, self._judged) or self._focused(self._judged)
        return Countdown(self.task_id, "counting", self.countdown_s, self.countdown_s,
                         what(card, decision.reason, preview), el.bounds if el is not None else None)

    # ================================================================ confirm

    async def confirm(self, action: Action, decision: SafetyDecision) -> bool:
        async with self._lock:  # one pause at a time
            loop = asyncio.get_running_loop()
            self._loop = loop
            start = now_ms()
            # Opening a sensitive app (System Settings, Terminal...) changes nothing by itself:
            # it gets the short pause even in approve mode. What is done inside it (deleting,
            # typing a password, sending) is judged again, and those need the explicit yes.
            # (An unattended run sat 60 s on "open System Settings" and then gave up.)
            only_opening = decision.reason.startswith("opens sensitive")
            preview = decision.preview or self.preview(action)
            card = self._card(action, decision, preview)
            count = None if only_opening else await self._countdown(action, decision, card, preview)
            must_approve = decision.risk == Risk.BLOCKED or (
                self.mode != "pause" and not only_opening and count is None)
            self._must_approve = must_approve
            window = self.approve_timeout_s if must_approve else count.total if count else self.pause_s
            fut: asyncio.Future[str] = loop.create_future()
            self._pending = fut
            self.countdown, self._poked = count, asyncio.Event()
            self.question = Question(verbs_for(action, decision.reason), start)
            watcher = None
            if self.bus is not None:
                if self._queue is None:  # one long-lived subscription (the bus has no unsubscribe)
                    self._queue = self.bus.subscribe(StopRequested, UserInterrupted)
                while not self._queue.empty():
                    self._queue.get_nowait()
                watcher = asyncio.create_task(self._watch_bus(self._queue, start, fut))
                ask = NeedsConfirmation(
                    action=action,
                    preview=preview,
                    deadline_ms=start + window * 1000.0,
                    must_approve=must_approve,
                    card=card,
                )
                self.asking = ask.id
                self.question.asked_ms = ask.at_ms
                self.bus.publish(ask)
            outcome = "cancelled"
            try:
                if count is not None:
                    outcome = await self._count(fut)
                else:
                    try:
                        outcome = await asyncio.wait_for(asyncio.shield(fut), timeout=max(window, 0.0))
                    except TimeoutError:
                        outcome = "timeout_denied" if must_approve else "timeout_proceed"
            finally:
                if watcher is not None:
                    watcher.cancel()
                if not fut.done():
                    fut.cancel()
                if count is not None:
                    went = outcome in ("approved", "countdown_done")
                    self._publish_count(state="done" if went else "cancelled")
                self._pending = None
                self.asking, self.question = 0, None
                self.countdown = None
            self.last_outcome = outcome
            return outcome in ("approved", "timeout_proceed", "countdown_done")
