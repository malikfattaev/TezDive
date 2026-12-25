"""Russian speech: the few whole utterances that must work at once and without a model (stop, yes and no to a question,
"stop listening"), and how a name sounds.

Everything else that is said is for the planner to understand. Programs are known by the names installed on this Mac:
`AppNames` compares how a word sounds ("атокс" -> Atox, "фигму" -> Figma); nothing is listed here for any program or site.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Mapping

CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)


def is_russian(text: str) -> bool:
    return bool(CYRILLIC.search(text))


def plain(text: str) -> str:
    """Lower case words without punctuation, with ё as е."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower().replace("ё", "е")).split())


# ------------------------------------------------------------ whole utterances
STOP = {
    "стоп", "стой", "остановись", "хватит", "прекрати", "отмена", "отмени", "отмени это", "стоп стоп", "стоп хватит",
    "все стоп", "все хватит", "нет стоп", "остановить", "прекрати это", "замри", "забей", "не надо", "отбой",
    "стой стой", "стоп машина", "перестань", "ладно стоп",
}
NO = {"нет", "неа", "не", "не надо", "не нужно", "отмена", "отмени", "стоп", "не отправляй", "нет не надо",
      "нет не отправляй", "не сейчас", "нет спасибо", "не удаляй", "нет не удаляй", "нет не нужно", "пока нет"}
_POLITELY = r"(?:все|ладно|ок|окей|хорошо|спасибо|ну|пожалуйста|теперь|можешь|больше|меня|нас|пока|сейчас)"
LISTEN_NO_MORE = re.compile(
    rf"^(?:{_POLITELY} )*(?:(?:(?:хватит|перестань|прекрати|прекращай|кончай|заканчивай) (?:меня |нас )?слушать"
    r"|не (?:надо |нужно )?(?:больше )?(?:меня |нас )?слуша(?:й|ть))|отключись|отключайся|выключись|выключайся|"
    rf"усни|засыпай|спи|иди спать)(?: {_POLITELY})*$")
OPENERS = (r"ну|так|четко|чётко|круто|класс|супер|отлично|понятно|ясно|норм(?:ально)?|слушай|смотри|короче|блин|типа|значит|окей|ок|хорошо|ладно|да|привет|давай(?:те)?|пожалуйста|будь\s+добр|"
            r"теперь|сейчас|быстро|быстренько|просто|тездайв|тез\s+дайв|tezdive|вот|э+|эм+|братан|брат|бро")

# ------------------------------------------------------------ yes and no to a question that waits
YES = {"да", "ага", "угу", "да да", "да да да", "давай", "да давай", "ну давай", "ну да", "конечно", "да конечно", "делай",
       "да делай", "ок", "окей", "хорошо", "да хорошо", "подтверждаю", "да подтверждаю", "да пожалуйста", "да можно",
       "можно", "да верно", "верно", "все верно", "да все верно", "да все правильно", "согласен", "согласна", "давай делай",
       "разрешаю", "да разрешаю", "я разрешаю", "да я разрешаю"}
YES_FILLER = {"ок", "окей", "хорошо", "ага", "угу"}  # said to everybody: does not hurry a countdown
_AGREE = r"(?:(?:да|ага|угу|ок|окей|хорошо|отлично|супер|ладно|ну|все|верно|правильно|конечно|можешь|можно|давай|теперь) )*"
_IT = r"(?: (?:это|его|ее|их|все|письмо|сообщение|сейчас|уже|пожалуйста|смело))*"
VERBS = {
    "send": r"отправ(?:ляй|ь|ить|лять)|отсылай|отошли|шли|пошли|посылай",
    "submit": r"отправ(?:ляй|ь|ить|лять)|подавай|подай",
    "post": r"публикуй|опубликуй|опубликовать|выкладывай|выложи|пости|запости",
    "delete": r"удал(?:яй|и|ить|ять)|стирай|сотри|сноси|снеси",
    "trash": r"удал(?:яй|и|ить|ять)|в корзину|выкинь|выбрасывай",
    "erase": r"стирай|сотри|стереть|удаляй|удали",
    "discard": r"не сохраняй|выбрасывай|выкидывай",
    "uninstall": r"удал(?:яй|и|ить|ять)|сноси|снеси",
    "buy": r"покупай|купи|купить|бери|заказывай|закажи",
    "pay": r"плати|заплати|оплачивай|оплати|оплатить|покупай|купи|переводи|переведи",
    "transfer": r"переводи|переведи|перевести",
    "sign": r"подписывай|подпиши|подписать",
    "approve": r"одобряй|одобри|одобрить|подтверждай|подтверди",
    "open": r"открывай|открой|открыть",
    "type": r"печатай|напечатай|пиши|вводи|введи",
}
REFUSES = re.compile(r"(?<!\w)(?:нет|неа|не|стоп|стой|подожди|погоди|постой|отмена|отмени|отменяй|хватит|остановись|оставь|"
                     r"прекрати|никогда|потом|позже|рано|забей)(?!\w)")


def yes_to(said: str, verbs: tuple[str, ...]) -> str:
    """"full" (a yes that says to what: "да, отправляй"), "bare" (a yes), "no" or "", for the
    words of plain()."""
    said = said.replace("ё", "е")
    if not is_russian(said):
        return ""
    forms = "|".join(VERBS[v] for v in verbs if v in VERBS)
    if forms and re.fullmatch(rf"{_AGREE}(?:{forms}){_IT}", said):
        return "full"
    if said in YES:
        return "bare"
    return "no" if REFUSES.search(said) else ""


# ------------------------------------------------------------ names of programs
_LATIN = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "iu", "я": "ia",
}
_SOUNDS = [("tion", "shen"), ("ph", "f"), ("ck", "k"), ("sch", "sh"), ("chr", "hr"), ("oo", "u"), ("ou", "u"), ("ee", "i"),
           ("ea", "i"), ("qu", "kv"), ("x", "ks"), ("w", "v"), ("j", "dzh"), ("y", "i"), ("q", "k")]
_CASES = re.compile(r"(?:ами|ями|ах|ях|ов|ев|ом|ем|ой|ей|ую|а|я|у|ю|е|ы|и|о)$")


def sound(name: str) -> str:
    """How a name sounds, roughly, whichever alphabet it is written in ("Атокс", "Atox": "atoks")."""
    s = "".join(_LATIN.get(c, c) for c in name.lower())
    for a, b in _SOUNDS:
        s = s.replace(a, b)
    s = re.sub(r"c(?=[eiy])", "s", s)
    s = re.sub(r"c(?!h)", "k", s)
    s = re.sub(r"[^a-z0-9]", "", s)
    s = re.sub(r"(.)\1+", r"\1", s)  # double letters are not heard
    return re.sub(r"(?<=[^aeiou])e$", "", s)  # nor a last e ("Chrome")


class AppNames:
    """Finds the installed program somebody means by the sound of what they said."""

    def __init__(self, names: Iterable[str] = (),
                 other: Mapping[str, str] | None = None) -> None:
        """`other`: what else the system calls a program (its name in the user's language), as
        `other name -> name`."""
        self._names = list(dict.fromkeys(names))
        called = [(n, n) for n in self._names] + [(n, said) for said, n in (other or {}).items()]
        self._exact = {said.lower(): n for n, said in called}
        self._sounds = [(n, sound(said)) for n, said in called]

    def find(self, said: str, need: float = 0.8) -> str | None:
        words = plain(said)
        if not words:
            return None
        if not is_russian(words):
            return self._exact.get(words)
        stem = _CASES.sub("", words)
        heard = {sound(words), sound(stem)} - {""}
        best: tuple[float, str] = (0.0, "")
        second = 0.0
        for name, own in self._sounds:
            if not own or abs(len(own) - len(sound(words))) > 3:
                continue
            forms = {own, re.sub(r"[aeiou]$", "", own)}
            score = max(difflib.SequenceMatcher(None, h, f).ratio() for h in heard for f in forms)
            if name == best[1]:
                best = (max(score, best[0]), name)  # (its other name)
            elif score > best[0]:
                best, second = (score, name), best[0]
            else:
                second = max(second, score)
        need = need if len(sound(stem)) >= 5 else 0.99  # a short word must sound exactly so
        return best[1] if best[0] >= need and (best[0] == 1.0 or best[0] - second >= 0.05) else None

    def heard_in(self, text: str) -> dict[str, str]:
        """Names in a sentence (a capital letter, not at its start) that sound like a program."""
        names = [m.group() for m in re.finditer(r"\b[А-ЯЁ][а-яё]{2,}", text)
                 if re.search(r"[^\s.?!…]\s*$", text[:m.start()])]
        return {said: name for said in names if (name := self.find(said)) is not None}
