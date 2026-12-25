"""A text as it is read aloud. The voice misreads half of the numbers written in digits and none
written in words (24 and 0 of 48, 25 Dec), so here they become words. The screen keeps the digits."""

from __future__ import annotations

import re

# these words before a number change it: "из пяти", "к трём", "о двух"
_CASES = {"g": "из от до с без около после для у более менее больше меньше свыше", "d": "к ко", "p": "о об при"}
_CASE = {word: case for case, words in _CASES.items() for word in words.split()}
_MONTHS = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
_YEAR = {"год": "n", "года": "g", "году": "p", "годом": "i"}
_ENDINGS = {"й": ("n", "m"), "я": ("n", "f"), "е": ("n", "n"), "го": ("g", "m"), "му": ("d", "m"), "м": ("p", "m")}
_SIGNS = {"%": ("процент", "процента", "процентов"), "₽": ("рубль", "рубля", "рублей"),
          "$": ("доллар", "доллара", "долларов"), "€": ("евро", "евро", "евро"),
          "°": ("градус", "градуса", "градусов")}
_ONE_BY_ONE = 10  # a number this long is a telephone or a code


def sentences(text: str) -> list[str]:
    """What is read one after another, so that the first sound does not wait for the whole text."""
    return [s for s in (part.strip() for part in re.split(r"(?<=[.!?…])\s+|\n+", spoken(text)))
            if re.search(r"\w", s)]


def spoken(text: str) -> str:
    russian = is_russian(text)
    text = re.sub(r"https?://(?:www\.)?([^\s/]+)\S*", r"\1", text)
    text = re.sub(r"[*`]+", "", text)
    text = re.sub(r"\+\d[\d\s()-]{7,}\d", lambda m: re.sub(r"\D", "", m[0]), text)  # a telephone
    text = re.sub(r"(?<!\d)\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)", lambda m: re.sub(r"\D", "", m[0]), text)
    text = re.sub(r"([$€₽])\s?(\d+(?:[.,]\d+)?)", r"\2\1", text)
    text = re.sub(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", " ", text)
    return _russian(text) if russian else _number(text, "en")


def is_russian(text: str) -> bool:
    return re.search("[а-яё]", text, re.IGNORECASE) is not None


def _russian(text: str) -> str:
    text = re.sub(r"№\s*(?=\d)", "номер ", text)
    text = re.sub(r"(?<![\w.,:])[-−](?=\d)", "минус ", text)
    text = re.sub(r"(?<![\d:.])(\d{1,2}):([0-5]\d)(?![\d:])", lambda m: _time(m[1], m[2]), text)
    text = re.sub(rf"(?<![\d.,])(\d{{1,2}})(?= (?:{_MONTHS})\b)", lambda m: _nth(m[1], "g", "n"), text)
    text = re.sub(rf"\b([12]\d{{3}})(?= ({'|'.join(_YEAR)})\b)", lambda m: _nth(m[1], _YEAR[m[2]], "m"), text)
    text = re.sub(rf"\b(\d{{1,9}})-({'|'.join(_ENDINGS)})\b", lambda m: _nth(m[1], *_ENDINGS[m[2]]), text)
    text = re.sub(rf"(\d+(?:[.,]\d+)?)\s?([{''.join(_SIGNS)}])", lambda m: f"{m[1]} {_unit(m[1], m[2])}", text)
    return _number(text, "ru")


def _number(text: str, lang: str) -> str:
    """The numbers that are left. Two dots or more are a date or a version: each part by itself."""
    from num2words import num2words

    text = re.sub(r"(?<![\d.,])(\d{1,9})[.,](\d{1,3})(?![.,]?\d)",
                  lambda m: num2words(f"{m[1]}.{m[2]}", lang=lang), text)
    text = re.sub(r"(?<=\d)\.(?=\d)", " ", text)

    def whole(m: re.Match[str]) -> str:
        digits = m[2]
        if len(digits) >= _ONE_BY_ONE or (len(digits) > 1 and digits[0] == "0"):
            return m[1] + " ".join(num2words(int(d), lang=lang) for d in digits)
        if lang != "ru":
            return m[1] + num2words(int(digits), lang=lang)
        before, after = m[1].strip().lower(), text[m.end():]
        return m[1] + _count(int(digits), _CASE.get(before, "n"), after)

    return re.sub(r"((?:\b[^\W\d]+ )?)(\d+)", whole, text)


def _count(n: int, case: str, after: str) -> str:
    """How many: "две встречи", "два файла", "одно письмо", "из пяти писем". The end of the next word
    tells its gender, for the only two numbers that have one."""
    from num2words import num2words

    word = re.match(r" ([а-яё]+)", after, re.IGNORECASE)
    end, gender = word[1][-1].lower() if word else "", "m"
    if n % 10 == 1 and n % 100 != 11:
        gender = "f" if end in tuple("аяуюыи") else "n" if end in tuple("ое") else "m"
        if case == "n" and end in tuple("ую"):
            case = "a"
    elif n % 10 == 2 and n % 100 != 12 and end in tuple("ыи"):
        gender = "f"
    return str(num2words(n, lang="ru", case=case, gender=gender))


def _nth(digits: str, case: str, gender: str) -> str:
    from num2words import num2words

    return str(num2words(int(digits), lang="ru", to="ordinal", case=case, gender=gender))


def _time(hours: str, minutes: str) -> str:
    from num2words import num2words

    zero = "ноль " if minutes[0] == "0" else ""
    return f"{num2words(int(hours), lang='ru')} {zero}{num2words(int(minutes), lang='ru')}"


def _unit(number: str, sign: str) -> str:
    one, few, many = _SIGNS[sign]
    if not number.isdigit():
        return few
    n = int(number)
    if n % 100 in range(11, 15):
        return many
    return one if n % 10 == 1 else few if n % 10 in (2, 3, 4) else many
