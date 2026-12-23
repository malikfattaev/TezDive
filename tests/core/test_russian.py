"""Russian speech: commands, names of programs, yes and no, and cutting a request into steps."""

import pytest

from tezdive.core.names import Names
from tezdive.core.russian import AppNames, asks_for_something, sound, to_english
from tezdive.core.types import ActionKind, AXSnapshot, WindowInfo
from tezdive.decide.intent import clear_intent, dictating, risky
from tezdive.decide.router import RuleRouter
from tezdive.decide.runner import is_stop_phrase
from tezdive.live.clauses import (
    ClauseCutter,
    is_command,
    looks_unfinished,
    strip_fillers,
    talks_about_it,
    tidy,
)
from tezdive.live.conductor import is_correction, is_dismissal, is_got_it, is_noise, is_remark
from tezdive.safety.answer import Question

TAUGHT = Names()  # what this user calls things, as the planner once opened them: nothing of it is in the code
for said, opened in {"тг": "Telegram", "телега": "Telegram", "хром": "Google Chrome", "заметки": "Notes",
                     "настройки": "System Settings", "ютуб": "https://www.youtube.com"}.items():
    TAUGHT.learn(said, opened)
APPS = AppNames(["Telegram", "Atox", "Figma", "Google Chrome", "Dia", "Discord", "Slack", "Postman", "Notion", "Spotify",
                 "Docker", "Zoom", "Xcode", "Safari", "Notes", "Roblox", "Steam", "Obsidian", "System Settings"], TAUGHT)


def router() -> RuleRouter:
    r = RuleRouter("macos")
    r.apps = APPS
    return r


@pytest.mark.parametrize("said, name", [
    ("телеграм", "Telegram"), ("тг", "Telegram"), ("телегу", "Telegram"), ("атокс", "Atox"), ("фигму", "Figma"),
    ("фигме", "Figma"), ("хром", "Google Chrome"), ("дискорд", "Discord"), ("слак", "Slack"), ("постман", "Postman"),
    ("спотифай", "Spotify"), ("докер", "Docker"), ("зум", "Zoom"), ("сафари", "Safari"), ("роблокс", "Roblox"),
    ("Atox", "Atox"), ("заметки", "Notes"), ("диа", "Dia"), ("стим", "Steam"), ("обсидиан", "Obsidian"),
])
def test_a_program_is_known_by_how_its_name_sounds(said, name):
    assert APPS.find(said) == name


@pytest.mark.parametrize("said", ["дверь", "чат", "файл", "последнее сообщение", "отчет", "папку с фото", "переписку", "дом"])
def test_other_words_are_not_programs(said):
    assert APPS.find(said) is None


def test_the_same_sound_in_both_alphabets():
    assert sound("Атокс") == sound("Atox")
    assert sound("докер") == sound("Docker")


@pytest.mark.parametrize("said, raw", [
    ("листай вниз", "scroll down 8"), ("пролистай чуть-чуть вверх", "scroll up 3"), ("Прокрути вниз сильно.", "scroll down 25"),
    ("ниже", "scroll down 8"), ("полистай ещё", "scroll down 8"), ("листай вниз пять раз", "scroll down 40"),
    ("листай в самый конец", "scroll down 1000"), ("промотай в начало", "scroll up 1000"),
    ("назад", "key cmd+["), ("вернись назад", "key cmd+["), ("обнови страницу", "key cmd+r"),
    ("Скопируй это", "key cmd+c"), ("вставь сюда", "key cmd+v"), ("выдели всё", "key cmd+a"),
    ("новая вкладка", "key cmd+t"), ("закрой вкладку, пожалуйста", "key cmd+w"), ("нажми энтер", "key enter"),
    ("нажми команд шифт т", "key cmd+shift+t"), ("Ну давай, открой телегу", 'open "Telegram"'),
    ("зайди в тг", 'open "Telegram"'), ("можешь открыть фигму?", 'open "Figma"'), ("перейди в Atox", 'open "Atox"'),
    ("открой ютуб", 'open "https://www.youtube.com"'), ("открой настройки", 'open "System Settings"'),
])
def test_simple_commands_need_no_model(said, raw):
    assert [a.raw for a in router().route(said, None).actions] == [raw]


@pytest.mark.parametrize("said, ends", [
    ("Чётко. Ладно, заверши Telegram.", "Telegram"), ("Заверши Telegram, пожалуйста.", "Telegram"), ("закрой телегу", "Telegram"),
    ("заверши приложение телеграм полностью", "Telegram"), ("закрой калькулятор", "Калькулятор"),
    ("закрой хром", None), ("закрой фото", None), ("закрой это", None),  # not open now: for the planner
])
def test_a_program_with_a_window_is_ended_at_once(said, ends):
    screen = AXSnapshot("Telegram", "", {}, windows=[WindowInfo("w1", "\u200eTelegram"), WindowInfo("w2", "Калькулятор")])
    assert [(a.kind, a.text) for a in router().route(said, screen).actions] == ([(ActionKind.QUIT, ends)] if ends else [])


def test_typing_keeps_the_words_as_they_were_said():
    action, = router().route("напечатай Привет, как дела", None).actions
    assert (action.kind, action.text) == (ActionKind.TYPE, "Привет, как дела")
    action, = router().route("напечатай «Привет, как дела»", None).actions
    assert action.text == "Привет, как дела"
    assert [a.raw for a in router().route("напечатай купить молоко и сохрани", None).actions][1:] == ["key cmd+s"]


@pytest.mark.parametrize("said", [
    "открой последнее сообщение от Саши", "напиши ему что я приду", "листай до комментариев", "напечатай ответ на письмо",
    "объясни этот баг", "зайди в чат с Мишей", "открой дверь", "введи имя в поле поиска", "посмотри эту переписку",
    "напечатай здесь «Купить молоко» и сохрани", "введи Иван и нажми войти",
])
def test_the_rest_goes_to_the_planner(said):
    assert router().route(said, None).actions == []


def test_two_commands_in_one_breath():
    assert [a.raw for a in router().route("открой хром и потом новая вкладка", None).actions] == [
        'open "Google Chrome"', "key cmd+t"]
    assert router().route("зайди в телегу и посмотри последнее сообщение", None).actions == []


@pytest.mark.parametrize("said", ["стоп", "Стой!", "хватит", "Отмена.", "остановись"])
def test_stop(said):
    assert is_stop_phrase(said)


def test_stop_inside_a_sentence_is_not_a_stop():
    assert not is_stop_phrase("остановись на второй вкладке")


@pytest.mark.parametrize("said, means", [
    ("да", "bare"), ("Да.", "bare"), ("давай", "bare"), ("да, отправляй", "full"), ("отправляй", "full"),
    ("ага, можешь отправить", "full"), ("отлично, отправь это", "full"), ("нет", "no"), ("не отправляй", "no"),
    ("да нет, не надо", "no"), ("подожди", "no"), ("да, удаляй", ""), ("да, но сначала поправь тему", ""), ("что там написано", ""),
])
def test_yes_and_no_to_sending(said, means):
    assert Question(("send",)).meaning(said) == means


def test_a_request_is_cut_where_the_next_step_begins():
    cutter = ClauseCutter()
    text = "Зайди в тг, посмотри эту переписку и объясни клоду в Atox вот этот баг, пусть поработает и откроет PR"
    assert [*cutter.feed(text), *cutter.finish(text)] == [
        "Зайди в тг", "посмотри эту переписку", "объясни клоду в Atox вот этот баг, пусть поработает и откроет PR"]


@pytest.mark.parametrize("text, steps", [
    ("открой хром а потом открой почту", ["открой хром", "открой почту"]),
    ("найди рецепт борща и салата", ["найди рецепт борща и салата"]),
    ("напиши Саше привет и открой дверь", ["напиши Саше привет и открой дверь"]),
    ("напиши Саше привет и отправь", ["напиши Саше привет", "отправь"]),
])
def test_cutting(text, steps):
    cutter = ClauseCutter(min_words=1)
    assert [*cutter.feed(text), *cutter.finish(text)] == steps


def test_what_is_said_around_a_request_is_taken_off():
    assert tidy("ну короче, можешь пожалуйста открыть телегу.") == "открыть телегу"
    assert strip_fillers("открой эээ телегу") == "открой телегу"
    assert is_command("слушай, открой телегу")
    assert not is_command("я вчера открыл телегу")
    assert talks_about_it("я сейчас открою ютуб")
    assert not talks_about_it("открой ютуб")


def test_unfinished_words_wait_for_the_rest():
    assert looks_unfinished("открой папку с")
    assert not looks_unfinished("открой папку")


def test_intent_while_it_is_said():
    assert clear_intent("открой телеграм")
    assert not clear_intent("открой мне")
    assert not clear_intent("открой телеграм, нет, подожди")
    assert dictating("напиши Саше что я приду")
    assert risky("отправь это") and risky("удали файл") and not risky("открой файл")


def test_remarks_and_corrections():
    assert is_noise("ну") and is_noise("Спасибо.")
    assert is_remark("о, отлично") and is_remark("супер, спасибо")
    assert not is_remark("отлично, теперь закрой")
    assert is_correction("нет, не этот") and is_correction("подожди, лучше второй")
    assert not is_correction("открой второй")
    assert is_dismissal("убери это с экрана") and not is_dismissal("убери третий пункт")
    assert is_got_it("всё, понял, спасибо")


def test_english_is_left_alone():
    assert to_english("open Telegram") is None


@pytest.mark.parametrize("text", [
    "Телеграм открой", "Сколько сейчас времени?", "Ну что там пишут в чате?", "Ты меня слышишь?", "Скинь ему фотку",
    "Мне надо, чтобы ты нашёл то сообщение", "Как думаешь, какой лучше взять?", "Громче"])
def test_words_that_ask_for_something(text):
    assert asks_for_something(text)


@pytest.mark.parametrize("text", [
    "Ты уже обедал?", "Она вчера звонила, всё нормально.", "Почему? Не успеваю я.", "Надо будет завтра купить молоко",
    "Ну я ему сказал, чтобы он это сделал", "Мы вчера ходили в кино", "А я говорю, что он не придёт"])
def test_talk_with_somebody_else_asks_for_nothing(text):
    assert not asks_for_something(text)
