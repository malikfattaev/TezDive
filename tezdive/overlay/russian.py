"""The overlay's own words in Russian: what style.py and wording.py say in English, put into Russian
just before it is drawn. The user's words, the planner's answers and names pass through unchanged."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import overload

from .style import Card

_WORDS = {
    # the capsule
    "Getting ready": "Запускаюсь", "I'm listening": "Слушаю", "I'm listening. Just talk.": "Слушаю. Просто говори.",
    "Thinking": "Думаю", "Waiting for your yes": "Жду твоё «да»", "You've got it": "Дальше ты", "You've got it.": "Дальше ты.",
    "· say carry on": "· скажи «продолжай»", "Stopped": "Остановился", "Stopped.": "Остановился.",
    "Stopped. Nothing else will happen.": "Остановился. Больше ничего не делаю.", "Off": "Не слушаю",
    "Off. Press ⌃⌥Space when you need me.": "Не слушаю. Включить: ⌃⌥Пробел", "· ⌃⌥Space": "· ⌃⌥Пробел",
    "Paused": "Пауза", "· say go or cancel": "· скажи «давай» или «отмена»", "· say cancel": "· скажи «отмена»",
    # steps
    "Pointing": "Показываю", "Typing in the password field": "Ввожу пароль", "Saving a screenshot": "Сохраняю снимок экрана",
    "Changing the volume": "Меняю громкость", "Pausing": "Ставлю на паузу", "Playing": "Включаю",
    "Waiting for the page": "Жду загрузку", "Minimising the window": "Сворачиваю окно", "Moving the window": "Двигаю окно",
    "I'll remember that": "Запомнил", "Looking for faces": "Ищу лица", "Scrolling down": "Листаю вниз",
    "Scrolling up": "Листаю вверх", "Scrolling left": "Листаю влево", "Scrolling right": "Листаю вправо",
    "That didn't work. Trying another way": "Не вышло, пробую по-другому", "Clicking": "Нажимаю",
    # questions and cards
    "Say it, or click one.": "Скажи или нажми.", "Say yes or no": "Скажи «да» или «нет»",
    "Answer yes or no where you asked.": "Ответь «да» или «нет» там, где просил.",
    "Send this email?": "Отправить письмо?", "Send this message?": "Отправить сообщение?", "Send it": "Отправить",
    "Don't send": "Не отправлять", "Post this?": "Опубликовать?", "Submit this?": "Отправить форму?", "Post it": "Опубликовать",
    "Submit it": "Отправить", "Don't": "Нет", "Throw away the changes?": "Не сохранять изменения?",
    "Uninstall this?": "Удалить программу?", "Erase this?": "Стереть?", "Delete this?": "Удалить?", "Throw away": "Не сохранять",
    "Uninstall": "Удалить", "Erase it": "Стереть", "Delete it": "Удалить", "Keep it": "Оставить", "Pay this?": "Оплатить?",
    "Pay": "Оплатить", "Don't pay": "Не платить", "Go ahead": "Да", "OK to type this?": "Напечатать это?",
    "OK to open this?": "Открыть это?", "To": "Кому", "Cc": "Копия", "Bcc": "Скрытая копия", "About": "Тема", "Says": "Текст",
    "In": "Где", "Amount": "Сумма", "Text": "Текст", "Open": "Открыть",
    "I can't read who this goes to. Check it in the window.": "Не вижу, кому это уйдёт. Проверь в окне.",
    "I can't read the amount. Check it in the window.": "Не вижу сумму. Проверь в окне.",
    # trouble
    "No AI is connected.": "Нет ключа API.", "Choose one in TezDive's settings.": "Добавь его: значок TezDive, «Настройки».",
    "The AI stopped answering.": "Нет ответа от ИИ.", "It may be them, not you.": "Похоже, сбой у них, не у тебя.",
    "Want me to try again?": "Попробовать ещё раз?", "Try again": "Ещё раз", "I couldn't finish that.": "Не получилось.",
    "Tell me another way to do this, or try again.": "Скажи, как сделать иначе, или попробуй ещё раз.",
    "I can't hear anything: the microphone is silent.": "Не слышу: микрофон молчит.",
    "I can't hear: the microphone is silent.": "Не слышу: микрофон молчит.",
    "Open the lid or allow TezDive to use it: I will start listening by myself.":
        "Открой крышку или разреши микрофон: начну слушать сам.",
    "Open Settings": "Настройки",
    "I can't hear you right now.": "Сейчас не слышу тебя.",
    "The speech service dropped out. I am trying to get it back.": "Распознавание речи прервалось, поднимаю его снова.",
    "The speech service dropped out. Press ⌃⌥Space to try again.": "Распознавание речи прервалось. Нажми ⌃⌥Пробел.",
    "Okay, I'll do that next.": "Хорошо, сделаю следом.",
    "Not sent.": "Не отправил.", "Not submitted.": "Не отправил.", "Not posted.": "Не опубликовал.", "Not deleted.": "Не удалил.",
    "Not paid.": "Не оплатил.", "Not done.": "Не сделал.",
    # the countdown
    "Paused. Go ahead?": "Пауза. Продолжать?", "Say “go” or “cancel”": "Скажи «давай» или «отмена»",
    "Say “cancel” to stop": "Скажи «отмена», чтобы остановить", "Resume": "Продолжить", "Cancel": "Отмена",
    "Sent": "Отправил", "Paid": "Оплатил", "Bought": "Купил", "Ordered": "Заказал", "Deleted": "Удалил", "Removed": "Убрал",
    "Posted": "Опубликовал", "Published": "Опубликовал", "Done": "Готово", "Didn't send": "Не отправил", "Didn't pay": "Не оплатил",
    "Didn't buy": "Не купил", "Didn't order": "Не заказал", "Didn't delete": "Не удалил", "Didn't remove": "Не убрал",
    "Didn't post": "Не опубликовал", "Didn't publish": "Не опубликовал", "It's still in the message.": "Текст остался в поле.",
    "It's still in the draft.": "Осталось в черновике.", "Nothing was paid.": "Деньги не списаны.",
    "Nothing was deleted.": "Всё на месте.", "Nothing was removed.": "Всё на месте.", "Nothing was published.": "Ничего не вышло в свет.",
    "Nothing was done.": "Ничего не сделано.", "Send Now": "Отправить", "Pay Now": "Оплатить", "Buy Now": "Купить",
    "Delete Now": "Удалить", "Remove Now": "Убрать", "Post Now": "Опубликовать", "Publish Now": "Опубликовать", "Go Now": "Давай",
    "Sending": "Отправляю", "Paying": "Оплачиваю", "Buying": "Покупаю", "Ordering": "Заказываю", "Deleting": "Удаляю",
    "Removing": "Убираю", "Posting": "Публикую", "Publishing": "Публикую", "Going ahead": "Делаю",
}
_CHOICES = {"one": "«один»", "two": "«два»", "three": "«три»", "four": "«четыре»"}


def _joined(m: re.Match[str]) -> str:
    return " или ".join(_CHOICES[w] for w in re.findall(r"“(\w+)”", m.group(1))) + ". Можно нажать."


_PATTERNS: list[tuple[re.Pattern[str], object]] = [(re.compile(p, re.DOTALL), r) for p, r in (
    (r"Say ((?:“(?:one|two|three|four)”(?: or )?)+), or click one\.", lambda m: "Скажи " + _joined(m)),
    (r"(.+)\. Say “stop” if not", lambda m: f"{say(m.group(1))}. Скажи «стоп», если не надо"),
    (r"(.+) in (\d+) seconds\. Say go or cancel\.", lambda m: f"{say(m.group(1))} через {m.group(2)}. Скажи «давай» или «отмена»."),
    (r"(Sending|Paying|Buying|Ordering|Deleting|Removing|Posting|Publishing|Going ahead) in (\d+)",
     lambda m: f"{_WORDS[m.group(1)]} через {m.group(2)}"),
    (r"(Sending|Paying|Buying|Ordering|Deleting|Removing|Posting|Publishing) (?:to )?(.+)", lambda m: f"{_WORDS[m.group(1)]}: {m.group(2)}"),
    (r"(Didn't \w+)\. (.+)", lambda m: f"{say(m.group(1))}. {say(m.group(2))}"),
    (r"Clicking (.+)", r"Нажимаю «\1»"), (r"Double-clicking ?(.*)", r"Двойной клик \1"),
    (r"Right-clicking ?(.*)", r"Правый клик \1"), (r"Pointing at (.+)", r"Показываю «\1»"), (r"Dragging ?(.*)", r"Тащу \1"),
    (r"Typing “(.*)”", r"Печатаю «\1»"), (r"Pressing (.+)", r"Жму \1"), (r"Opening Chrome as (.+)", r"Открываю Chrome: \1"),
    (r"Check: (\d+) of (\d+), (\S+) s and (\S+) cents a task", r"Проверка: \1 из \2. В среднем \3 с и \4 цента на задачу"),
    (r"Quitting the app", "Завершаю программу"), (r"Quitting (.+)", r"Завершаю \1"), (r"Opening (.+)", r"Открываю \1"), (r"Going to (.+)", r"Иду на \1"), (r"Looking for “(.+)”", r"Ищу «\1»"),
    (r"I got stuck.*", "Застрял."), (r"Pay (.+)\?", r"Оплатить \1?"),
    (r"(.+) \(I can't see the address\)", r"\1 (адреса не видно)"),
    (r"Saved the screenshot as (.+)", r"Сохранил снимок: \1"),
    (r"OK to (?:click|press|double-click) (.+)\?", lambda m: f"Нажать {_where(m.group(1))}?"),
    (r"OK to (.+)\?", "Сделать это?"),
    (r"(Not \w+): the screen changed while you were deciding\.", lambda m: f"{say(m.group(1) + '.')} Пока ты решал, экран изменился."),
)]


def _where(text: str) -> str:
    return re.sub(r"' in (\w.*)$", r"» в \1", text).replace("'", "«", 1).replace("'", "»")


def say(text: str) -> str:
    """One text of the overlay in Russian; anything that is not the overlay's own stays as it is."""
    if (known := _WORDS.get(text)) is not None:
        return known
    for pattern, russian in _PATTERNS:
        if m := pattern.fullmatch(text):
            return (russian(m) if callable(russian) else m.expand(russian)).strip()  # type: ignore[arg-type]
    return text


@overload
def card(spec: Card) -> Card: ...
@overload
def card(spec: None) -> None: ...
def card(spec: Card | None) -> Card | None:
    if spec is None:
        return None
    return replace(
        spec, title=say(spec.title), body=say(spec.body), detail=say(spec.detail), hint=say(spec.hint),
        facts=[(say(label), say(value)) for label, value in spec.facts],
        buttons=[b if b.get("row") else {**b, "label": say(str(b.get("label") or ""))} for b in spec.buttons])
