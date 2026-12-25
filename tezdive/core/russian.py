"""Russian speech.

The rules of the router, the conductor and the confirmation are written for English. A short
Russian command is turned into the English one it means ("листай вниз" -> "scroll down", "открой
телеграм" -> "open Telegram") and goes through the same rules. Everything that is not such a command
stays as it was said: the planner reads Russian itself.

Programs are known by the names installed on this Mac: `AppNames` compares how a word sounds
("атокс" -> Atox, "фигму" -> Figma), and a name that does not sound like its program ("телега") is
learned from use (`core/names.py`): nothing is listed here for any program or site.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache

from .names import Names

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
CONTINUE = {"продолжай", "продолжи", "дальше", "давай дальше", "продолжай пожалуйста", "поехали дальше", "поехали",
            "давай продолжай", "делай дальше", "можешь продолжать", "продолжить"}
_POLITELY = r"(?:все|ладно|ок|окей|хорошо|спасибо|ну|пожалуйста|теперь|можешь|больше|меня|нас|пока|сейчас)"
LISTEN_NO_MORE = re.compile(
    rf"^(?:{_POLITELY} )*(?:(?:(?:хватит|перестань|прекрати|прекращай|кончай|заканчивай) (?:меня |нас )?слушать"
    r"|не (?:надо |нужно )?(?:больше )?(?:меня |нас )?слуша(?:й|ть))|отключись|отключайся|выключись|выключайся|"
    rf"усни|засыпай|спи|иди спать)(?: {_POLITELY})*$")
NOISE = {"", "ну", "а", "э", "и", "так", "вот", "это", "эм", "мм", "ммм", "ээ", "хм", "спасибо", "ок", "окей", "ладно",
         "ага", "угу", "привет", "алло", "але", "пока", "да", "пожалуйста", "ну вот", "ну да", "ну так", "значит", "короче",
         "типа", "продолжение следует", "субтитры", "я", "то есть", "ясно", "понятно", "хорошо", "да да", "так так",
         "блин", "щас", "сейчас", "секунду", "я сказал", "я сказала", "я говорю"}
ACK_WORDS = {
    "о", "а", "ага", "угу", "да", "ок", "окей", "ладно", "хорошо", "отлично", "супер", "класс", "круто", "идеально",
    "прекрасно", "замечательно", "интересно", "нормально", "норм", "четко", "красиво", "красава", "молодец", "спасибо",
    "все", "это", "очень", "вот", "ну", "так", "прям", "выглядит", "понял", "поняла", "понятно", "ясно", "вижу", "огонь",
    "бомба", "просто", "большое", "то", "что", "надо", "нужно", "вау", "ничего", "себе", "неплохо", "вообще", "теперь",
}
ACK_CORE = {"хорошо", "отлично", "супер", "класс", "круто", "идеально", "прекрасно", "замечательно", "интересно",
            "нормально", "норм", "четко", "красиво", "красава", "молодец", "спасибо", "понял", "поняла", "понятно", "ясно",
            "огонь", "бомба", "вау", "неплохо", "ладно"}

CORRECTION = re.compile(
    r"^(?:нет|неа|не то|не так|не туда|не этот|не эту|не это|не тот|не ту|не надо|подожди|погоди|постой|стой|стоп|"
    r"вернее|точнее|в смысле|ошибся|ошиблась|извини|сорри|лучше|наоборот|я имел в виду|я имела в виду|я сказал|"
    r"я сказала|я говорю|ты не|отмени|отмена)\b"
    r"|\b(?:вместо этого|не то|не туда|не так|я имел в виду|я имела в виду)\b")
TURNS_BACK = re.compile(r"[,.;]\s+(?:нет|не\s+надо|подожди|погоди|стой|стоп|точнее|вернее|хотя|извини)\b", re.IGNORECASE)
_OURS = (r"(?:это|этот|эту|эти|его|ее|их|все|всё|рамк\w+|стрелк\w+|рисун\w+|подсказк\w+|надпис\w+|пометк\w+|"
         r"выделени\w+|кружк\w+|карточк\w+|окошк\w+|текст)")
DISMISS = re.compile(
    rf"^(?:(?:ок|окей|все|да|ладно|хорошо|спасибо|понял|понятно|ну|теперь|можешь|пожалуйста) )*"
    rf"(?:убери|убирай|убрать|скрой|спрячь|сотри|очисти)(?: {_OURS})+(?: с экрана| уже| пожалуйста| отсюда)*$"
    r"|^(?:убери|очисти) (?:с экрана|экран)$")
GOT_IT = re.compile(r"^(?:(?:ок|окей|да|все|о|а|ага) )*(?:понял|поняла|понятно|разобрался|разобралась|дальше сам|"
                    r"дальше сама|я сам|я сама|ясно)(?: спасибо| дальше сам| все)*$")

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


# ------------------------------------------------------------ cutting a request into steps
# What a request begins with: "ты"-imperatives and the infinitives after "можешь", "надо".
COMMAND = (
    r"откр(?:ой|ывай|ыть)|закр(?:ой|ывай|ыть)|запус(?:ти|кай|тить)|включ(?:и|ай|ить)|выключ(?:и|ай|ить)|"
    r"за(?:йди|ходи|йти)|пере(?:йди|ходи|йти)|пере(?:ключись|ключайся|ключи|ключиться)|верн(?:ись|и|уться)|"
    r"наж(?:ми|имай|ать)|жми|клик(?:ни|ай|нуть)|тапни|ткни|выбер(?:и)|выбрать|выдел(?:и|ить)|"
    r"напиш(?:и)|написать|пиши|напечата(?:й|ть)|печатай|введ(?:и)|ввести|вводи|набер(?:и)|вставь|вставить|"
    r"скопируй|копируй|скопировать|вырежи|отправ(?:ь|ляй|ить)|отошли|перешл(?:и)|переслать|ответь|ответить|"
    r"найд(?:и)|найти|ищи|поищи|загугли|погугли|посмотр(?:и|еть)|глянь|взгляни|проверь|проверить|прочита(?:й|ть)|"
    r"прочти|почитай|читай|покажи|показать|скрой|спрячь|объясни|объяснить|расскажи|рассказать|скаж(?:и)|сказать|"
    r"попроси|попросить|спроси|спросить|сдела(?:й|ть)|делай|созда(?:й|ть)|добав(?:ь|ить)|удал(?:и|яй|ить)|"
    r"убер(?:и)|убрать|сохран(?:и|ить)|скач(?:ай|ать)|загруз(?:и|ить)|прикреп(?:и|ить)|приложи|"
    r"листай|пролистай|полистай|прокрути|крути|скролль|промотай|мотай|переимен(?:уй|овать)|перемест(?:и|ить)|"
    r"перетащ(?:и)|перенес(?:и)|постав(?:ь|ить)|положи|измени|изменить|поменяй|поменять|исправ(?:ь|ить)|обнов(?:и|ить)|"
    r"переведи|перевести|посчитай|сравни|заполн(?:и|ить)|запланируй|запиши|записать|забронируй|закажи|купи|оплати|"
    r"позвони|опублику(?:й)|выложи|запости|подпишись|лайкни|увеличь|уменьши|сверни|разверни|создавай|собери|"
    r"составь|придумай|сгенерируй|останови|поставь|дай|возьми|отметь|сними|подожди|дождись|используй")
_JOIN = r"(?:а|и|ну)?\s*(?:потом|затем|дальше|далее|после\s+этого|после\s+чего|следом)"
SEPARATOR = (
    rf"(?:[,;.]?\s+(?:{_JOIN}|и\s+ещ[её]|и\s+также|а\s+также)[\s,]+)"
    rf"|(?:[.?!]\s+(?=(?:{COMMAND}|а|и|потом|затем|ещ[её]|теперь|также|пожалуйста|можешь|что|какой|какая|какие|почему|зачем|как|где|кто|когда)\b))"
    rf"|(?:,?\s+и\s+(?=(?:{COMMAND})\b))"
    rf"|(?:,\s+(?=(?:{COMMAND})\b))")
LEADING = rf"{_JOIN}|и\s+ещ[её]|и\s+также|а\s+также|также|ещ[её]|и|а"
OPENERS = (r"ну|так|четко|чётко|круто|класс|супер|отлично|понятно|ясно|норм(?:ально)?|слушай|смотри|короче|блин|типа|значит|окей|ок|хорошо|ладно|да|привет|давай(?:те)?|пожалуйста|будь\s+добр|"
            r"теперь|сейчас|быстро|быстренько|просто|тездайв|тез\s+дайв|tezdive|вот|э+|эм+|братан|брат|бро")
POLITE = (rf"(?:(?:{OPENERS})(?:[\s,.!:]+|$))*"
          r"(?:(?:ты\s+)?(?:можешь|сможешь|мог\s+бы|не\s+мог\s+бы)(?:\s+ты)?(?:\s+(?:пожалуйста|мне))?\s+|"
          r"(?:я\s+)?хочу,?\s+чтобы?\s+ты\s+|(?:мне\s+)?(?:надо|нужно)(?:\s+(?:бы|чтобы\s+ты))?\s+|"
          r"пожалуйста,?\s+|попробуй\s+)?")
# Signs that words are meant for the assistant, wherever they stand ("телеграм открой", "ты тут?").
_ORDERS = re.compile(
    rf"\b(?!(?!ответь|отметь)\w*(?:ть|ться|йти)\b)(?:{COMMAND})\b"
    r"|\b(?:запомни|забудь|напомни|подскажи|помоги|переключи|выйди|заверши|закончи|продолж(?:и|ай)|повтори|попробуй|"
    r"скинь|кинь|пришли|вышли|подними|опусти|прибавь|убавь|громче|тише|посоветуй|порекомендуй|подбери|предложи|почини|"
    r"подготовь|оформи|назови|опиши|сократи|перепиши|допиши|продублируй|уточни|переспроси|распечатай|хочу|"
    r"очисти|узнай|выясни|реши|разберись|тез\s*дайв\w*|tezdive)\b"
    r"|\bты\s+(?:меня\s+|нас\s+|там\s+|вообще\s+)?(?:слышишь|видишь|тут|здесь|работаешь|понял|понимаешь|можешь|умеешь|знаешь)\b"
    r"|\bмне\s+(?:надо|нужн[оаы]?|нужен)\b|\bчтобы?\s+ты\b|\b(?:слышишь|видишь)\s+меня\b|\bкак\s+(?:ты\s+)?(?:думаешь|считаешь)\b", re.IGNORECASE)
_QUESTION = re.compile(
    rf"^(?:(?:{OPENERS}|а|и|скажи)(?:[\s,.!:]+|$))*(?:что|чё|как|какой|какая|какое|какие|каких|какую|сколько|где|куда|откуда|"
    r"когда|почему|зачем|кто|чей|можно|есть\s+ли|во\s+сколько|о\s+ч[её]м)\b", re.IGNORECASE)
_PART = re.compile(r"[.?!;]+\s*")


def asks_for_something(text: str) -> bool:
    """False for talk with nothing in it to do or to answer ("ты уже обедал?", "она вчера звонила"):
    said near the Mac, to somebody else. It errs on the side of True."""
    if _ORDERS.search(text):
        return True
    return any(len(part.split()) >= 3 and _QUESTION.match(part) for part in _PART.split(text))


PRONOUN = r"это|этот|эту|этого|этому|этим|этой|эти|то|тот|ту|тому|той|те|его|ему|ее|её|ей|их|им|ним|ней|туда|там|сюда|него|нее|неё"
FILLER = r"э+м*|м{2,}|хм+|а{2,}"
TALKS_ABOUT_IT = re.compile(
    r"\b(?:я|мы|он|она|они)\s+(?:\w+\s+){0,2}?(?:откр|запус|заш|зайд|включ|постав|сдела|напи|отправ|удал)\w*"
    r"|\b(?:сказал|сказала|говорил|говорила|просил|просила|попросил|попросила)\s+(?:\w+\s+){0,2}?"
    r"(?:откр|запус|зай|включ|постав|чтоб)\w*", re.IGNORECASE)
NEXT_WORDS = rf"и|а|потом|затем|после\s+этого|дальше|{COMMAND}"
DICTATING = r"напиш[иу]|пиши|напечатай|печатай|введи|вводи|набери|ответь|скажи|запиши"
AFTER_DICTATION = r"нажми|жми|кликни|выдели|скопируй|вырежи|сохрани|отправь|отправляй|удали|закрой|создай"
OPEN_ENDINGS = {
    "и", "а", "но", "или", "либо", "в", "во", "на", "с", "со", "к", "ко", "у", "о", "об", "обо", "по", "за", "из", "от", "до",
    "для", "про", "без", "под", "над", "при", "через", "между", "что", "чтобы", "чтоб", "если", "когда", "пока", "как",
    "который", "которая", "которое", "которые", "где", "куда", "мой", "мою", "мои", "свой", "свою", "наш", "нашу", "вот",
    "типа", "потом", "надо", "нужно", "хочу", "можешь", "самый", "самую", "этот", "эту", "тот", "ту", "потому", "то", "есть",
    "э", "эм", "ну", "короче", "значит", "давай", "очень", "какой", "какую", "какие", "ли",
}

# ------------------------------------------------------------ intent while it is being said
INTENT_VERB = (
    r"откр(?:ой|ывай|ыть)|закр(?:ой|ыть)|запус(?:ти|тить)|включи|выключи|зайди|зайти|перейди|перейти|переключись|"
    r"нажми|нажать|кликни|жми|выбери|выбрать|найди|найти|ищи|поищи|загугли|погугли|покажи|посмотри|листай|пролистай|"
    r"прокрути|введи|вставь|скопируй|выдели|увеличь|уменьши|сверни|разверни|поставь|перемести|посчитай|очисти|отсортируй")
UNSURE = (r"э+м+|хм+|в\s+смысле|или|может|наверное|дай\s+подумать|подожди|погоди|нет|не|извини|точнее|вернее|как\s+его|как\s+там|"
          r"забыл|кажется|что-то|что-нибудь|где-то|какой-то|какую-то|если|хотя")
COMPOSING = (r"напи\w+|пиши\w*|напеча\w+|печата\w+|ответь\w*|ответи\w+|скаж\w+|объясни\w*|расскаж\w+|попрос\w+|сообщени\w+|"
             r"письм\w+|комментари\w+|пост|заметк\w+|запиш\w+|состав\w+|придума\w+|текст\w*|тем[ау]|переда\w+")
RISKY = (r"отправ\w+|отошл\w+|перешл\w+|оплат\w+|плат\w+|заплат\w+|куп\w+|покупа\w+|закаж\w+|заказ\w+|перевед\w+|перевод\w*|"
         r"удал\w+|сотр\w+|стер\w+|стир\w+|очист\w+|опублик\w+|вылож\w+|запост\w+|поделись|ответь|выйди|выйти|отпиш\w+|отмен\w+|"
         r"брон\w+|забронир\w+|подтверд\w+|установ\w+|снес\w+|формат\w+|закр\w+|заверши|подпиш\w+|одобр\w+")
SEARCH = r"найди|найти|ищи|поищи|загугли|погугли|зайди|зайти|перейди|перейти|посчитай|введи"
SEARCH_BOX = r"поиск|искать|найти|адрес|фильтр|запрос"
EARLY = (r"откр\w+|запус\w+|зайд\w+|зайти|перейд\w+|покаж\w+|найд\w+|поищ\w+|ищи|посмотр\w+|гугл\w*|загугл\w+|постав\w+|включи|"
         r"перемест\w+|листай|прокрут\w+|вкладк\w+|окн\w+|слева|справа|сверху|снизу|сайт\w*|страниц\w+|карт\w+")
DICTATED = r"(?:напиш|пиши|напеча|печата|введи|скаж|ответь|отправ|запиш|спрос|попрос|объясн|передай)\w*"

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

    def __init__(self, names: Iterable[str] = (), learned: Names | None = None,
                 other: Mapping[str, str] | None = None) -> None:
        """`other`: what else the system calls a program (its name in the user's language), as
        `other name -> name`."""
        self.learned = learned or Names()  # what they call things when it is not how the name sounds
        self._names = list(dict.fromkeys(names))
        called = [(n, n) for n in self._names] + [(n, said) for said, n in (other or {}).items()]
        self._exact = {said.lower(): n for n, said in called}
        self._sounds = [(n, sound(said)) for n, said in called]

    def find(self, said: str, need: float = 0.8) -> str | None:
        words = plain(said)
        if not words:
            return None
        if (name := self.learned.find(words)) is not None:
            return name
        if not is_russian(words):
            return self._exact.get(words)
        stem = _CASES.sub("", words)
        heard = {sound(words), sound(stem)} - {""}
        if (name := self.learned.sounding(heard, sound)) is not None:  # ("ютуб", learned as "youtube")
            return name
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


# ------------------------------------------------------------ commands
_POLITE_START = re.compile(rf"^{POLITE}", re.IGNORECASE)
_LEAD_START = re.compile(rf"^(?:(?:{LEADING})\b[\s,]+)+", re.IGNORECASE)
_TAIL = re.compile(r"(?:[\s,]+(?:пожалуйста|плиз|для\s+меня|спасибо|сейчас|быстро|быстренько|давай))+$", re.IGNORECASE)
_NUMBERS = {"один": 1, "одну": 1, "раз": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
            "восемь": 8, "девять": 9, "десять": 10, "пару": 2, "несколько": 3}
_DIRECTIONS = {"вниз": "down", "ниже": "down", "вверх": "up", "наверх": "up", "выше": "up", "влево": "left",
               "налево": "left", "вправо": "right", "направо": "right"}
_WAY = "|".join(_DIRECTIONS)
_SCROLL_VERB = r"(?:про|по|пере|от)?(?:листа?й|листни|листать|крути|крутить|скроль?ль?|скрольни|мотай|мотать|листни)|спустись|опустись|поднимись"
_SCROLL = re.compile(
    rf"^(?:(?:{_SCROLL_VERB})\s+)?(?:страниц\w+\s+|экран\s+|чат\s+)?(?:(?P<before>чуть-чуть|чуть|немного|немножко|еще|сильно)\s+)?"
    rf"(?P<way>{_WAY})(?:\s+(?P<amount>.+))?$")
_SCROLL_ONLY = re.compile(rf"^(?:{_SCROLL_VERB})(?:\s+(?:еще|дальше|страниц\w+))*$")
_TO_END = re.compile(
    rf"^(?:{_SCROLL_VERB}|иди|перейди|перейти)\s+(?:страниц\w+\s+)?(?:до|в|на|к)\s+(?:сам\w+\s+)?(?P<end>конц\w+|конец|низ\w*|начал\w+|верх\w*)"
    r"(?:\s+(?:страниц\w+|чата|экрана))?$|^в\s+(?:самый\s+)?(?P<end2>конец|низ|начало|верх)$")
_GO = r"зайди|заходи|зайти|перейди|переходи|перейти|переключись|переключайся|переключиться|иди"
_OPEN = re.compile(
    r"^(?:(?P<open>открой|открывай|открыть|запусти|запускай|запустить|открой-ка)|"
    rf"(?P<go>{_GO})(?:\s+\w+){{0,2}}?\s+(?:в|во|на|к))\s+(?:мне\s+|мой\s+|мою\s+|мои\s+)?"
    r"(?:приложени\w+\s+|программ\w+\s+|сайт\s+)?(?P<name>.+?)(?:\s+(?:приложение|программу))?$")
_QUIT = re.compile(
    r"^(?:заверши|завершить|завершай|закрой|закрыть|закрывай|выключи|выруби|вырубай)\s+(?:работу\s+)?"
    r"(?:приложени\w+\s+|программ\w+\s+)?(?P<name>.+?)(?:\s+(?:приложение|программу|полностью|совсем))?$")
_CLICK = re.compile(
    r"^(?P<verb>дважды\s+(?:кликни|нажми|щелкни)|двойной\s+клик|(?:кликни|нажми)\s+(?:дважды|два\s+раза)|"
    r"(?:кликни|нажми)\s+правой(?:\s+кнопкой)?|правый\s+клик|нажми|нажимай|нажать|жми|кликни|кликай|кликнуть|щелкни|тапни|ткни)"
    r"\s+(?:на\s+|по\s+|в\s+)?(?:(?P<role>кнопк\w+|ссылк\w+|вкладк\w+|галочк\w+|пункт\w*|пол[ею]|иконк\w+|значо?к\w*)\s+)?(?P<name>.+)$",
    re.IGNORECASE)
_ROLES = {"кнопк": "button", "ссылк": "link", "вкладк": "tab", "галочк": "checkbox", "пункт": "item", "пол": "field",
          "иконк": "icon", "знач": "icon"}
_KEYS = {
    "энтер": "enter", "ентер": "enter", "enter": "enter", "ввод": "enter", "эскейп": "escape", "искейп": "escape",
    "эск": "escape", "esc": "escape", "таб": "tab", "пробел": "space", "бэкспейс": "backspace", "бекспейс": "backspace",
    "делит": "delete", "стрелку вверх": "up arrow", "стрелка вверх": "up arrow", "стрелку вниз": "down arrow",
    "стрелка вниз": "down arrow", "стрелку влево": "left arrow", "стрелка влево": "left arrow",
    "стрелку вправо": "right arrow", "стрелка вправо": "right arrow",
}
_MODIFIERS = {"команд": "command", "команда": "command", "команду": "command", "комманд": "command", "кмд": "command",
              "контрол": "control", "контроль": "control", "шифт": "shift", "опшн": "option", "опшен": "option", "альт": "option",
              "command": "command", "cmd": "command", "control": "control", "shift": "shift", "option": "option"}
_LETTERS = {"а": "a", "эй": "a", "б": "b", "би": "b", "с": "c", "си": "c", "ц": "c", "д": "d", "ди": "d", "ф": "f", "эф": "f",
            "к": "k", "кей": "k", "эл": "l", "л": "l", "н": "n", "эн": "n", "п": "p", "пи": "p", "р": "r", "ар": "r", "эр": "r",
            "эс": "s", "т": "t", "ти": "t", "в": "v", "ви": "v", "вэ": "v", "дабл ю": "w", "дабл": "w", "икс": "x", "х": "x",
            "зет": "z", "зэт": "z", "з": "z", "зи": "z"}
_THE = r"(?:\s+(?:это|его|ее|их|текст|выделенное|сюда|тут|здесь))?"
_PHRASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(f"^(?:{pattern})$"), english) for pattern, english in (
        (r"(?:иди |вернись |вернуться |перейди |верни )?назад(?: на страницу| на одну страницу)?|вернись|(?:на )?предыдущ\w+ страниц\w+", "go back"),
        (r"(?:иди |перейди )?вперед(?: на страницу)?|(?:на )?следующ\w+ страниц\w+", "go forward"),
        (r"выдел(?:и|ить) (?:все|весь текст)(?: текст)?", "select all"),
        (rf"с?копируй{_THE}|скопировать", "copy"),
        (rf"вырежи{_THE}", "cut"),
        (rf"вставь{_THE}|вставить", "paste"),
        (r"отмени последнее(?: действие| изменение)?|верни как было|шаг назад|отмени (?:действие|изменение)", "undo"),
        (r"повтори (?:действие|изменение)|верни (?:действие|изменение)", "redo"),
        (r"сохрани(?: это| файл| документ| изменения)?|сохранить", "save"),
        (r"(?:открой |создай |сделай )?нов\w+ вкладк\w+", "new tab"),
        (r"закрой (?:эту |текущую )?вкладку", "close tab"),
        (r"(?:верни|открой|восстанови) (?:последнюю )?закрытую вкладку|верни вкладку", "reopen closed tab"),
        (r"(?:открой |создай )?ново\w+ окн\w+", "new window"),
        (r"обнови(?: страницу| это| сайт)?|обновить страницу|перезагрузи страницу", "reload"),
        (r"увеличь(?: масштаб| страницу| это)?|приблизь", "zoom in"),
        (r"уменьши(?: масштаб| страницу| это)?|отдали", "zoom out"),
        (r"поиск (?:на|по) странице|найди на странице", "find on page"),
        (r"сделай (?:это |текст )?жирным", "make it bold"),
        (r"сделай (?:это |текст )?курсивом", "make it italic"),
        (r"подчеркни(?: это| текст)?", "underline it"),
        (r"(?:создай|сделай|открой) новый (?:документ|файл)|новый (?:документ|файл)", "new document"),
        (r"закрой (?:это |текущее )?окно", "close window"),
        (r"сверни(?: это)?(?: окно)?", "minimize window"),
        (r"(?:на |перейди на |переключись на )?следующ\w+ вкладк\w+", "next tab"),
        (r"(?:на |перейди на |переключись на )?предыдущ\w+ вкладк\w+", "previous tab"),
        (r"(?:сделай |сними )?скриншот(?: экрана)?(?: на рабочий стол)?", "take a screenshot"),
    )]
# Volume and playback. The words come in any order ("потише сделай", "на 10% громкости поставь"), so it
# is one of these commands when all of them are about the sound or say nothing.
_SAYS_NOTHING = (r"а|и|ну|на|до|в|во|с|по|мне|тут|там|здесь|это|этом?|его|ее|же|ты|я|сказал|сказала|говорю|просил|просила|"
                 r"пожалуйста|давай|теперь|сейчас|только|просто|быстро|алло|блин")
_PLAYED = r"видео|видос\w*|ролик\w*|трейлер\w*|фильм\w*|музык\w*|песн\w*|трек\w*|клип\w*|подкаст\w*"
_SET = r"сделай|сделать|поставь|поставить|установи|выстави"
_LESS = r"тише|потише|убавь|убавить|уменьши|снизь|опусти"
_MORE = r"громче|погромче|прибавь|прибавить|увеличь|подними|добавь"
_BIT = r"чуть|чуточку|немного|немножко|слегка|капельку"
_LOT = r"сильно|намного|гораздо|очень|совсем"
_ENDS = {"максимум": 100, "полную": 100, "половину": 50, "минимум": 10}
_TENS = {"десять": 10, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70,
         "восемьдесят": 80, "девяносто": 90, "сто": 100}
_VOLUME_WORDS = re.compile(
    rf"(?:{_SAYS_NOTHING}|{_PLAYED}|{_SET}|{_LESS}|{_MORE}|{_BIT}|{_LOT}|{'|'.join([*_ENDS, *_TENS])}|\d{{1,3}}|процент\w*|еще|"
    r"громкост\w*|звук\w*|включи|верни|выключи|отключи|убери|заглуши)")
_PLAYBACK_WORDS = re.compile(
    rf"(?:{_SAYS_NOTHING}|{_PLAYED}|{_SET}|пауз\w*|нажми|останови|приостанови|сними|убери|продолж\w+|включи|запусти|обратно|"
    r"снова|дальше|следующ\w+|предыдущ\w+)")
_TYPE = re.compile(r"^(?:напечатай|печатай|введи|вводи|набери)\s+(?P<text>.+)$", re.IGNORECASE | re.DOTALL)
_ASKS_TO_WRITE = re.compile(
    r"^(?:\w+\s+){0,2}?(?:письм|ответ|сообщени|стих|текст|пост|комментари|заметк|список|рассказ|отзыв|описани|пароль|логин|"
    r"адрес|запрос|шутк|поздравлени|план|что-нибудь|что-то|пару|несколько)\w*|\b(?:в|во|на)\s+(?:пол|строк|чат|окн|поиск|форм)\w*"
    r"|\bпро\s", re.IGNORECASE)

# "напечатай здесь «...» и сохрани": where to, or what else to do, is not part of the text
_MORE_THAN_TEXT = re.compile(rf"^(?:здесь|тут|сюда|туда)\b|\bи\s+(?:потом\s+|затем\s+)?(?:{COMMAND}|сохран\w+)\b", re.IGNORECASE)
_ALL_QUOTED = re.compile(r"^[«“\"](?P<text>[^«»“”\"]+)[»”\"]$")


def clean(text: str) -> str:
    """The command without what is said around it ("ну давай открой, пожалуйста" -> "открой")."""
    s = " ".join(text.split())
    s = _LEAD_START.sub("", s)
    s = _POLITE_START.sub("", s, count=1)
    s = re.sub(r"[\s.!?,;…]+$", "", s)
    return _TAIL.sub("", s).strip()


def _amount(text: str | None) -> str | None:
    """"" for the usual, "a bit", "a lot", "3"; None when it is something else ("до комментариев")."""
    if not text:
        return ""
    t = re.sub(r"^(?:на|еще|примерно)\s+|\s+(?:раза?|раз|экран\w*|страниц\w*)$", "", text).strip()
    if t in ("еще", "страницу", "экран", "дальше", ""):
        return ""
    if t in ("чуть-чуть", "чуть чуть", "чуть", "немного", "немножко", "слегка", "капельку"):
        return "a bit"
    if t in ("сильно", "много", "далеко", "побольше", "подальше"):
        return "a lot"
    if t.isdigit():
        return t
    return str(_NUMBERS[t]) if t in _NUMBERS else None


def _combo(text: str) -> str | None:
    """"команд шифт т" -> "command shift t", "энтер" -> "enter"."""
    text = re.sub(r"\s+(?:плюс|и)\s+", " ", text)
    text = re.sub(r"^(?:на\s+)?(?:клавиш\w+|кнопк\w+)\s+", "", text)
    if text in _KEYS:
        return _KEYS[text]
    words, mods = text.replace("+", " ").replace("-", " ").split(), []
    while words and words[0] in _MODIFIERS:
        mods.append(_MODIFIERS[words.pop(0)])
    rest = " ".join(words)
    if not mods or not rest:
        return None
    key = _KEYS.get(rest) or _LETTERS.get(rest) or (rest if re.fullmatch(r"[a-z0-9]", rest) else None)
    return " ".join([*mods, key]) if key else None


def _volume(words: list[str]) -> str | None:
    if not all(_VOLUME_WORDS.fullmatch(w) for w in words):
        return None

    def said(pattern: str) -> bool:
        return any(re.fullmatch(pattern, w) for w in words)

    way = "down" if said(_LESS) else "up" if said(_MORE) else ""
    if not said(r"громкост\w*|звук\w*|(?:по)?(?:тише|громче)|заглуши"):
        return None
    level = next((int(w) if w.isdigit() else _TENS.get(w, _ENDS.get(w)) for w in words
                  if w.isdigit() or w in _TENS or w in _ENDS), None)
    if level is not None:
        by = way and "до" not in words and not said("поставь|поставить|установи|выстави|" + "|".join(_ENDS))
        return f"turn the volume {way} by {level}" if by else f"set the volume to {level}" if level <= 100 else None
    if way:
        return f"turn the volume {way}" + (" a bit" if said(_BIT) else " a lot" if said(_LOT) else "")
    if said("выключи|отключи|убери|заглуши"):
        return "mute the sound"
    return "unmute the sound" if said("включи|верни") else None


def _playback(words: list[str]) -> str | None:
    if not all(_PLAYBACK_WORDS.fullmatch(w) for w in words):
        return None

    def said(pattern: str) -> bool:
        return any(re.fullmatch(pattern, w) for w in words)

    if said(r"пауз\w*"):
        return "resume playback" if said("сними|убери") else "pause playback"
    if not said(_PLAYED):
        return None
    if said("останови|приостанови"):
        return "pause playback"
    if said(r"следующ\w+|предыдущ\w+"):
        return "next track" if said(r"следующ\w+") else "previous track"
    return "resume playback" if said(r"продолж\w+|обратно|снова|дальше") else None


def to_english(text: str, apps: AppNames | None = None) -> str | None:
    """The English command a short Russian one means, or None: then it is not for the rules."""
    if not is_russian(text):
        return None
    said = clean(text)
    low = re.sub(r"[.,!?;:]+(?=\s|$)", "", said.lower().replace("ё", "е"))
    if not low:
        return None
    for pattern, english in _PHRASES:
        if pattern.match(low):
            return english
    words = low.replace("%", " процентов").replace("-", " ").split()
    if (sound := _volume(words) or _playback(words)) is not None:
        return sound
    if m := _TO_END.match(low):
        end = m.group("end") or m.group("end2")
        return "scroll to the bottom" if end.startswith(("кон", "низ")) else "scroll to the top"
    if _SCROLL_ONLY.match(low):
        return "scroll down"
    if m := _SCROLL.match(low):
        amount = _amount(m.group("amount")) or (_amount(m.group("before")) if m.group("amount") is None else None)
        if amount is None and m.group("amount") is None and m.group("before") is None:
            amount = ""
        if amount is None and _amount(m.group("amount")) == "":
            amount = ""
        return None if amount is None else f"scroll {_DIRECTIONS[m.group('way')]} {amount}".strip()
    if (combo := _combo(low)) is not None:
        return f"press {combo}"
    if m := _TYPE.match(said):
        body = m.group("text").strip()
        if quoted := _ALL_QUOTED.match(body):
            return f"type {quoted.group('text')}"
        if _ASKS_TO_WRITE.search(body) or _MORE_THAN_TEXT.search(body) or re.search(r"[«»“”\"]", body):
            return None
        return f"type {body}"
    if m := _CLICK.match(said.replace("ё", "е")):
        verb = m.group("verb").lower()
        if verb.startswith("наж") and (combo := _combo(m.group("name").lower())) is not None and m.group("role") is None:
            return f"press {combo}"
        kind = "right click" if "прав" in verb else "double click" if "два" in verb or "двой" in verb else "click"
        role = next((en for ru, en in _ROLES.items() if (m.group("role") or "").lower().startswith(ru)), "")
        return f"{kind} {m.group('name').strip()} {role}".strip()
    if m := _QUIT.match(low):
        return "quit " + m.group("name").strip(" \"«»“”")  # (which of the open ones is for the router)
    if name := _open_name(low):
        if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?", name):
            return f"open {name}"
        found = (apps or AppNames()).find(name)
        return f"open {found}" if found else None
    return None


def _open_name(low: str) -> str | None:
    m = _OPEN.match(_PLEASE.sub(" ", low))
    return m.group("name").strip(" \"«»“”") if m else None


# What a place on the screen may be called before its name ("чат Работа"): then no program is meant.
_PLACE = r"(?:чат|диалог|переписк|бесед|канал|групп|вкладк|раздел|папк|проект|страниц|меню|список|кнопк|ссылк)\w*"
_GO_TO = re.compile(
    rf"^(?:(?:открой|открывай|открыть|открой-ка|покажи|выбери|нажми|нажать|жми|кликни)\s+(?:на\s+|по\s+)?|"
    rf"(?P<go>{_GO}|зайди-ка|перейди-ка|вернись|вернуться|возвращайся)(?:\s+(?:обратно|назад|сейчас|снова))?\s+(?:в|во|на|к)\s+)"
    rf"(?:(?P<place>{_PLACE})\s+)?(?P<name>.+?)$")


_WHERE = re.compile(r"(?:^|\s)(?:в|во|из|у|от|к)\s")
_PLEASE = re.compile(r"[\s,]+(?:пожалуйста|плиз)[\s,]+", re.IGNORECASE)


def goes_to_program(text: str, running: Iterable[str]) -> str | None:
    """The running program that "вернись в ..." means, also when its name was misheard ("Латекс" for Atox)."""
    said = _PLEASE.sub(" ", clean(text)).lower().replace("ё", "е")
    m = _GO_TO.match(said)
    if m is None or not m.group("go") or m.group("place"):
        return None
    return AppNames(running).find(m.group("name"), need=0.7)


def place_name(text: str) -> tuple[str, bool] | None:
    """What a bare request to go somewhere names, and whether it says that this is a place on the
    screen: "зайди в чат Работа" is ("работа", True), "открой почту" is ("почту", False)."""
    said = _PLEASE.sub(" ", clean(text))
    if not is_russian(text) or re.search(SEPARATOR, said, re.IGNORECASE):  # (more than going there)
        return None
    if (m := _GO_TO.match(re.sub(r"[.,!?;:]+(?=\s|$)", "", said.lower().replace("ё", "е")))) is None:
        return None
    if _WHERE.search(m.group("name")):  # "the chat X in the project Y"
        return None
    return m.group("name").strip(" \"«»“”"), m.group("place") is not None


_SAME = 0.88


@lru_cache(maxsize=8192)
def _word_sounds(word: str) -> tuple[str, str, str]:
    """As written, with a soft g ("General" is heard as "дженерал"), and without its case."""
    return sound(word), sound(re.sub(r"^g(?=[eiy])", "j", word)), sound(_CASES.sub("", word))


def name_sounds(words: Sequence[str]) -> set[str]:
    """How a name may sound; compared with same_sound()."""
    return {"".join(way) for way in zip(*(_word_sounds(w.lower()) for w in words), strict=True)} - {""}


def same_sound(a: set[str], b: set[str]) -> bool:
    """Two names that are one, as far as a recogniser can tell ("воркер", "Worker"); a short one must
    sound exactly so."""
    if not a.isdisjoint(b):
        return True
    return any(min(len(x), len(y)) >= 5 and 2 * min(len(x), len(y)) >= _SAME * (len(x) + len(y)) and _alike(x, y)
               for x in a for y in b)


def _alike(x: str, y: str) -> bool:
    """The letters are counted first: nearly all pairs differ in them already, and comparing the order of the
    letters of a full screen of names took 0.4 s."""
    need = _SAME * (len(x) + len(y))
    return 2 * sum(min(x.count(c), y.count(c)) for c in set(x)) >= need \
        and difflib.SequenceMatcher(None, x, y).ratio() >= _SAME


def open_name(text: str) -> str | None:
    """What a bare request to open something names ("открой ютуб": "ютуб"), or None."""
    return _open_name(re.sub(r"[.,!?;:]+(?=\s|$)", "", clean(text).lower().replace("ё", "е"))) if is_russian(text) else None
