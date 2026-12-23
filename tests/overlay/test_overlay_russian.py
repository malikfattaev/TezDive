"""Everything the overlay says by itself is in Russian; what others said passes through."""

import re

import pytest

from tezdive.core.types import Action, ActionKind
from tezdive.overlay import style
from tezdive.overlay.russian import capsule, card, say
from tezdive.overlay.wording import describe, trouble_for
from tezdive.safety.card import card_for

LATIN = re.compile(r"[A-Za-z]{2,}")


@pytest.mark.parametrize("action, label, said", [
    (Action(ActionKind.CLICK), "Отправить", "Нажимаю «Отправить»"),
    (Action(ActionKind.TYPE, text="привет"), "", "Печатаю «привет»"),
    (Action(ActionKind.OPEN, text="Telegram"), "", "Открываю Telegram"),
    (Action(ActionKind.OPEN, text="https://www.youtube.com"), "", "Иду на YouTube"),
    (Action(ActionKind.KEY, text="cmd+s"), "", "Жму ⌘S"),
    (Action(ActionKind.SCROLL, direction="down"), "", "Листаю вниз"),
    (Action(ActionKind.FIND, text="цена"), "", "Ищу «цена»"),
    (Action(ActionKind.WAIT), "", "Жду загрузку"),
])
def test_steps(action, label, said):
    assert say(describe(action, label)) == said


@pytest.mark.parametrize("msg", [
    {"state": "hello", "text": "Getting ready"}, {"state": "hello", "text": "I'm listening. Just talk."},
    {"state": "step", "text": "Thinking"}, {"state": "yes", "title": "Send this message?"}, {"state": "took_over"},
    {"state": "stopped", "text": "Stopped. Nothing else will happen."}, {"state": "off"},
    *({"state": "countdown", "what": what, "phase": phase, "left": 5} for what in (
        "Send", "Pay", "Buy", "Order", "Delete", "Remove", "Post", "Publish") for phase in ("counting", "paused", "done", "cancelled")),
])
def test_the_capsule_has_no_english_left(msg):
    cap = capsule(style.capsule(msg))
    assert not LATIN.search(f"{cap.text} {cap.hint}"), cap


@pytest.mark.parametrize("reason", ["send: x", "submit: x", "post: x", "delete: x", "trash: x", "erase: x", "discard: x",
                                    "uninstall: x", "purchase: x", "transfer: x", "open"])
def test_the_yes_card_has_no_english_left(reason):
    asked = card_for(Action(ActionKind.CLICK), reason, "Click 'Да' in Почта", None)
    spec = card(style.card({"state": "yes", "ref": "1", **asked}))
    texts = [spec.title, spec.hint, *(b["label"] for b in spec.buttons), *(a for a, _b in spec.facts)]
    assert not LATIN.search(" ".join(texts)), texts


@pytest.mark.parametrize("message", ["planner kept failing: x", "step limit reached", "", "ValueError: x"])
def test_trouble_has_no_english_left(message):
    t = trouble_for(message, "Clicking Save")
    assert not LATIN.search(" ".join([say(t["title"]), say(t["text"]), *(say(b["label"]) for b in t["buttons"])]).replace("TezDive", ""))


def test_answers_and_names_are_not_touched():
    for text in ("Встреча в 15:30", "Sam Okafor", "Готово, PR открыт"):
        assert say(text) == text
    asked = card(style.card({"state": "question", "text": "Какой Саша?", "choices": ["Саша К", "Саша Л"], "ref": "1"}))
    assert [b["label"] for b in asked.buttons] == ["Саша К", "Саша Л"]
    assert asked.hint == "Скажи «один» или «два». Можно нажать."
