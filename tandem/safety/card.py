"""What the person is shown when something needs their yes: a title, rows of facts, and the words
on the two buttons.

The facts are read from the window the action is about, never from what the planner says it is
doing: a mail once went to a misheard address, and the address is the one thing that would have
shown it. What cannot be read is said to be unread, not left out. Nothing here is cut short."""

from __future__ import annotations

import re
from typing import Any

from ..core.types import Action, ActionKind, AXSnapshot, UIElement

ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
_AMOUNT = re.compile(
    r"(?:(?:US|A|C|NZ|HK|S)?[$£€₹¥₩]|(?:USD|EUR|GBP|INR|CHF|AUD|CAD|Rs\.?)\s?)\s?\d[\d.,  ]*\d|"
    r"(?:[$£€₹¥₩])\s?\d|\d[\d.,]*\s?(?:€|kr|zł|USD|EUR|GBP|INR|CHF)\b")
_CATEGORY = re.compile(r"\b(send|submit|post|delete|trash|erase|discard|purchase|transfer|confirm_payment|"
                       r"sign_approve|uninstall|sign_out_everywhere): ")
_FIELD = re.compile(r"^(to|cc|bcc|subject)\b[\s:]*(?:recipients?|field|line)?[\s:]*$|^(recipients?)[\s:]*$", re.IGNORECASE)
_TOTAL = re.compile(r"\b(?:order total|grand total|total|amount due|to pay|you pay|amount)\b", re.IGNORECASE)
_EDITABLE = {"textfield", "textarea", "combobox", "searchfield", "document"}


def category(reason: str) -> str:
    found = _CATEGORY.findall(reason)
    return found[-1] if found else ""


def _fields(snap: AXSnapshot) -> dict[str, list[UIElement]]:
    out: dict[str, list[UIElement]] = {}
    for el in snap.elements.values():
        for label in (el.name, str(el.extra.get("placeholder") or "")):
            if m := _FIELD.match(label.strip()):
                key = (m.group(1) or "to").lower()
                out.setdefault(key, []).append(el)
                break
    return out


def _inside(el: UIElement, box: UIElement, snap: AXSnapshot) -> bool:
    up: str | None = el.parent
    for _ in range(12):
        if up is None:
            break
        if up == box.id:
            return True
        parent = snap.elements.get(up)
        up = parent.parent if parent is not None else None
    if el.bounds is None or box.bounds is None:
        return False
    middle = el.bounds.y + el.bounds.h / 2
    return box.bounds.y <= middle <= box.bounds.y + box.bounds.h and el.bounds.x >= box.bounds.x - 4


def _people(boxes: list[UIElement], snap: AXSnapshot) -> str:
    """Everyone in a To, Cc or Bcc field, with every address that can be read there."""
    found: list[str] = []
    for box in boxes:
        texts = [box.value]
        texts += [t for el in snap.elements.values() if el is not box and _inside(el, box, snap)
                  for t in (el.name, el.value) if ADDRESS.search(t)]
        for text in (" ".join(t.split()) for t in texts):
            if text and not any(text in f for f in found):
                found = [f for f in found if f not in text] + [text]
    return ", ".join(found)


def recipients(snap: AXSnapshot) -> tuple[list[str], str]:
    """(the ids of the draft's Subject fields, everyone in its To field), when both can be read.
    Gmail folds the To field away once the Subject is typed in: what it said is kept by these ids,
    which belong to that one draft (see RuleSafetyGate.assess)."""
    fields = _fields(snap)
    if "to" not in fields or "subject" not in fields:
        return [], ""
    who = _people(fields["to"], snap)
    return ([el.id for el in fields["subject"]], who) if ADDRESS.search(who) else ([], "")


def _mail(snap: AXSnapshot, known: dict[str, str] | None = None) -> tuple[str, list[list[str]]]:
    fields = _fields(snap)
    rows: list[list[str]] = []
    if "to" not in fields and "subject" not in fields:
        rows.append(["In", f"{snap.window or snap.app}"])
    else:
        for key, label in (("to", "To"), ("cc", "Cc"), ("bcc", "Bcc")):
            who = _people(fields.get(key, []), snap)
            if key == "to" and "to" not in fields and known:
                # folded away: what this draft's To field said when it could last be read
                who = next((known[el.id] for el in fields.get("subject", []) if el.id in known), "")
            if who and not ADDRESS.search(who):
                who += " (I can't see the address)"
            if key == "to" and not who:
                who = "I can't read who this goes to. Check it in the window."
            if who:
                rows.append([label, who])
        about = next((el.value for el in fields.get("subject", []) if el.value.strip()), "")
        if about:
            rows.append(["About", about])
    body = [el for el in snap.elements.values() if el.role in ("textarea", "document") and el.value.strip()
            and not _FIELD.match(el.name.strip())]
    focused = [el for el in snap.elements.values() if el.focused and el.role in _EDITABLE and el.value.strip()
               and not _FIELD.match(el.name.strip())]
    if focused or body:
        says = (focused or [max(body, key=lambda el: len(el.value))])[-1].value
        rows.append(["Says", f"“{' '.join(says.split())[:400]}”"])
    return ("email" if "subject" in fields or "to" in fields else "message"), rows


def _total(snap: AXSnapshot) -> str:
    """The amount next to the word "total", when there is exactly one."""
    els = list(snap.elements.values())
    found: list[str] = []
    for i, el in enumerate(els):
        text = f"{el.name} {el.value}"
        if not _TOTAL.search(text) or re.search(r"\bsub-?total\b", text, re.IGNORECASE):
            continue
        near = _AMOUNT.findall(text) or [a for e in els[i + 1:i + 3] for a in _AMOUNT.findall(f"{e.name} {e.value}")]
        found += [" ".join(a.split()) for a in near[:1]]
    return found[0] if len(set(found)) == 1 else ""


def yes_is_for(action: Action, reason: str, snap: AXSnapshot, hits: list[str]) -> tuple[Any, ...]:
    """What a yes is about, to compare the screen when it was asked with the screen when it was
    given: the window, what the action lands on (`hits`: the elements under a point; the focused one
    when it names none), and the facts on the card. Counts in a title ("Inbox (3)") do not matter."""
    window = next((w.id for w in snap.windows if w.app == snap.app), "")
    title = re.sub(r"\(\d[\d,+]*\)|^\W+", "", snap.window).strip()
    named = [t.element for t in (action.target, action.to) if t is not None and t.element]
    lands = []
    for i in named or hits or [el.id for el in snap.elements.values() if el.focused]:
        el = snap.elements.get(i)
        b = el.bounds if el is not None and not named and hits else None  # a point: it must not have moved
        lands.append((i, el and (el.role, el.name), b and (round(b.x), round(b.y), round(b.w), round(b.h))))
    what, fields, rows = category(reason), _fields(snap), []
    if what in ("send", "submit", "post") or "to" in fields or "subject" in fields:
        rows = [r for r in _mail(snap)[1] if r[0] != "In" and (r[0] != "Says" or action.kind != ActionKind.TYPE)]
    elif what in ("purchase", "transfer", "confirm_payment"):
        rows = [["Amount", _total(snap)]]
    return snap.app, window, title, lands, rows


def card_for(action: Action, reason: str, preview: str, snap: AXSnapshot | None, *, secret: bool = False,
             known: dict[str, str] | None = None) -> dict[str, Any]:
    """{"title", "rows": [[label, text], ...], "yes", "no"} for one risky action. `known`: who each
    draft (by its Subject field's id) was last seen going to, for a To field folded away since."""
    card = _card(action, reason, preview, snap, secret=secret, known=known)
    return {**card, "secret": True} if secret else card


def _card(action: Action, reason: str, preview: str, snap: AXSnapshot | None, *, secret: bool,
          known: dict[str, str] | None = None) -> dict[str, Any]:
    what = category(reason)
    where = [["In", " · ".join(dict.fromkeys(s for s in (snap.window, snap.app) if s))]] if snap is not None and (
        snap.window or snap.app) else []
    if what in ("send", "submit", "post") and snap is not None:
        kind, rows = _mail(snap, known)
        if what == "send":
            if action.kind == ActionKind.TYPE and not secret:  # typed and sent in one go
                rows = [r for r in rows if r[0] != "Says"] + [["Says", f"“{action.text.strip()}”"]]
            return {"title": f"Send this {kind}?", "rows": rows, "yes": "Send it", "no": "Don't send"}
        return {"title": "Post this?" if what == "post" else "Submit this?", "rows": rows or where,
                "yes": "Post it" if what == "post" else "Submit it", "no": "Don't"}
    if what in ("delete", "trash", "erase", "uninstall", "discard"):
        return {"title": {"discard": "Throw away the changes?", "uninstall": "Uninstall this?",
                          "erase": "Erase this?"}.get(what, "Delete this?"),
                "rows": where, "yes": {"discard": "Throw away", "uninstall": "Uninstall", "erase": "Erase it"}.get(
                    what, "Delete it"), "no": "Keep it"}
    if what in ("purchase", "transfer", "confirm_payment"):
        total = _total(snap) if snap is not None else ""
        rows = [["Amount", total or "I can't read the amount. Check it in the window."], *where]
        return {"title": f"Pay {total}?" if total else "Pay this?", "rows": rows, "yes": "Pay", "no": "Don't pay"}
    rows = list(where)
    if action.kind == ActionKind.TYPE and not secret:
        rows.insert(0, ["Text", action.text])
    elif action.kind == ActionKind.OPEN:
        rows = [["Open", action.text]]
    doing = preview[:1].lower() + preview[1:] if preview else "do this"
    if action.kind == ActionKind.TYPE:
        doing = "type this"
    elif action.kind == ActionKind.OPEN:
        doing = "open this"
    return {"title": f"OK to {doing}?", "rows": rows, "yes": "Go ahead", "no": "Don't"}
