"""The name the user gives the assistant in the settings, and calls it by."""

import pytest

from vocenna.core.called import Called, addressed, given_name, unaddressed
from vocenna.decide.runner import _name_rule, is_stop_phrase
from vocenna.hear.transcribe import FakeTranscriber, NamedTranscriber
from vocenna.live.conductor import normalise
from vocenna.safety.answer import Question


@pytest.mark.parametrize(("name", "heard", "written"), [
    ("Jarvis", "Джарвис, открой почту.", "Vocenna, открой почту."),
    ("Jarvis", "Джарвиз открой почту", "Vocenna открой почту"),
    ("Джарвис", "Слушай, Джарвис, сделай потише", "Слушай, Vocenna, сделай потише"),
    ("Jarvis", "Открой почту, Джарвис.", "Открой почту, Vocenna."),
    ("Jarvis", "Эй, Джарвис!", "Эй, Vocenna!"),
    ("Jarvis", "Джарвис, да", "Vocenna, да"),
    ("Jarvis", "Да Джарвис", "Да Vocenna"),
    ("Jarvis", "Джарвис да", "Vocenna да"),
    ("Jarvis", "Hey Jarvis, open the mail", "Hey Vocenna, open the mail"),
    ("Маша", "Маш, открой почту", "Vocenna, открой почту"),
    ("Макс", "Макс, стоп", "Vocenna, стоп"),
    ("Железный друг", "Железный друг, открой почту", "Vocenna, открой почту"),
    ("Старвей", "Стар вей, открой почту", "Vocenna, открой почту"),
    # nobody is called
    ("Jarvis", "Напиши Джарвису, что я приду", "Напиши Джарвису, что я приду"),
    ("Jarvis", "Напиши письмо Джарвис", "Напиши письмо Джарвис"),
    ("Макс", "Мак, открой почту", "Мак, открой почту"),
    ("Jarvis", "Сервис открой", "Сервис открой"),
    ("", "Джарвис, открой почту", "Джарвис, открой почту"),
    ("", "Воченна, открой почту", "Vocenna, открой почту"),  # as it is heard
    ("", "Вочена, открой почту", "Vocenna, открой почту"),
    ("", "Очень хочу послушать музыку", "Очень хочу послушать музыку"),
    ("Jarvis", "", ""),
])
def test_the_name_is_known_by_its_sound_where_somebody_is_called(name, heard, written):
    assert Called(name)(heard) == written


def test_the_call_is_no_part_of_a_stop_or_a_yes():
    for said in ("Vocenna, стоп", "Стоп, Vocenna.", "Эй, Vocenna, стоп", "Vocenna stop"):
        assert is_stop_phrase(said) and addressed(said)
    question = Question(verbs=("send",))
    assert question.meaning("Vocenna, да") == question.meaning("да") != ""
    assert question.meaning("Vocenna, нет") == question.meaning("нет, Vocenna") == "no"
    assert normalise("Vocenna, дальше") == "дальше"
    assert unaddressed("Vocenna?") == "Vocenna?" and addressed("Vocenna?")
    assert unaddressed("close Vocenna") == "close Vocenna" and not addressed("close Vocenna")


def test_the_name_comes_from_the_settings(monkeypatch):
    assert given_name() == "" and "named you" not in _name_rule("")
    monkeypatch.setenv("VOCENNA_NAME", '  Железный "друг"\n')
    assert given_name() == "Железный друг" and '"Железный друг"' in _name_rule(given_name())
    monkeypatch.setenv("VOCENNA_NAME", "x" * 100)
    assert len(given_name()) == 40


def test_it_is_written_as_ours_as_soon_as_it_is_heard():
    named = NamedTranscriber(FakeTranscriber(fn=lambda pcm, final, prompt: "Джарвис, открой почту"), "Jarvis")
    assert named.transcribe(b"") == "Vocenna, открой почту"
    assert named.transcribe(b"", prompt="напиши, что") == "Джарвис, открой почту"  # the middle of a sentence
