"""The name the user gives the assistant in the settings, and calls it by."""

import pytest

from tezdive.core.called import Called, addressed, given_name, unaddressed
from tezdive.core.russian import asks_for_something
from tezdive.decide import intent
from tezdive.decide.runner import _name_rule, is_stop_phrase
from tezdive.hear.transcribe import FakeTranscriber, NamedTranscriber
from tezdive.live.conductor import is_correction, normalise
from tezdive.safety.answer import Question


@pytest.mark.parametrize(("name", "heard", "written"), [
    ("Jarvis", "Джарвис, открой почту.", "TezDive, открой почту."),
    ("Jarvis", "Джарвиз открой почту", "TezDive открой почту"),
    ("Джарвис", "Слушай, Джарвис, сделай потише", "Слушай, TezDive, сделай потише"),
    ("Jarvis", "Открой почту, Джарвис.", "Открой почту, TezDive."),
    ("Jarvis", "Эй, Джарвис!", "Эй, TezDive!"),
    ("Jarvis", "Джарвис, да", "TezDive, да"),
    ("Jarvis", "Да Джарвис", "Да TezDive"),
    ("Jarvis", "Джарвис да", "TezDive да"),
    ("Jarvis", "Hey Jarvis, open the mail", "Hey TezDive, open the mail"),
    ("Маша", "Маш, открой почту", "TezDive, открой почту"),
    ("Макс", "Макс, стоп", "TezDive, стоп"),
    ("Железный друг", "Железный друг, открой почту", "TezDive, открой почту"),
    ("Старвей", "Стар вей, открой почту", "TezDive, открой почту"),
    # nobody is called
    ("Jarvis", "Напиши Джарвису, что я приду", "Напиши Джарвису, что я приду"),
    ("Jarvis", "Напиши письмо Джарвис", "Напиши письмо Джарвис"),
    ("Макс", "Мак, открой почту", "Мак, открой почту"),
    ("Jarvis", "Сервис открой", "Сервис открой"),
    ("", "Джарвис, открой почту", "Джарвис, открой почту"),
    ("", "Тестдайв, открой почту", "TezDive, открой почту"),  # as it is heard
    ("", "Тест-драйв, запиши на пятницу", "Тест-драйв, запиши на пятницу"),
    ("Jarvis", "", ""),
])
def test_the_name_is_known_by_its_sound_where_somebody_is_called(name, heard, written):
    assert Called(name)(heard) == written


def test_the_call_is_no_part_of_a_stop_or_a_yes():
    for said in ("TezDive, стоп", "Стоп, TezDive.", "Эй, TezDive, стоп", "TezDive stop"):
        assert is_stop_phrase(said) and addressed(said)
    question = Question(verbs=("send",))
    assert question.meaning("TezDive, да") == question.meaning("да") != ""
    assert question.meaning("TezDive, нет") == question.meaning("нет, TezDive") == "no"
    assert is_correction("TezDive, нет, не туда") and normalise("TezDive, дальше") == "дальше"
    assert unaddressed("TezDive?") == "TezDive?" and addressed("TezDive?")
    assert unaddressed("close TezDive") == "close TezDive" and not addressed("close TezDive")


def test_what_is_said_to_it_by_name_is_for_it():
    assert not asks_for_something("Она вчера звонила") and asks_for_something("TezDive, она вчера звонила")
    assert intent.writes_to_nobody_named(["Слушай, TezDive, напиши, что окей"])
    assert not intent.writes_to_nobody_named(["TezDive, напиши Мише, что окей"])


def test_the_name_comes_from_the_settings(monkeypatch):
    assert given_name() == "" and "named you" not in _name_rule("")
    monkeypatch.setenv("TEZDIVE_NAME", '  Железный "друг"\n')
    assert given_name() == "Железный друг" and '"Железный друг"' in _name_rule(given_name())
    monkeypatch.setenv("TEZDIVE_NAME", "x" * 100)
    assert len(given_name()) == 40


def test_it_is_written_as_ours_as_soon_as_it_is_heard():
    named = NamedTranscriber(FakeTranscriber(fn=lambda pcm, final, prompt: "Джарвис, открой почту"), "Jarvis")
    assert named.transcribe(b"") == "TezDive, открой почту"
    assert named.transcribe(b"", prompt="напиши, что") == "Джарвис, открой почту"  # the middle of a sentence
