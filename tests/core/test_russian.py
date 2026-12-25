"""Russian speech: names of programs, stop, yes and no."""

import pytest

from tezdive.core.russian import AppNames, sound
from tezdive.decide.runner import is_stop_phrase
from tezdive.safety.answer import Question

APPS = AppNames(["Telegram", "Atox", "Figma", "Google Chrome", "Dia", "Discord", "Slack", "Postman", "Notion", "Spotify",
                 "Docker", "Zoom", "Xcode", "Safari", "Notes", "Roblox", "Steam", "Obsidian", "System Settings"], {"Заметки": "Notes"})


@pytest.mark.parametrize("said, name", [
    ("телеграм", "Telegram"), ("атокс", "Atox"), ("фигму", "Figma"),
    ("фигме", "Figma"), ("дискорд", "Discord"), ("слак", "Slack"), ("постман", "Postman"),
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

