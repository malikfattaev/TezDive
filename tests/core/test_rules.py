"""The user's own words for a request, and the file they are kept in."""

import json
import os
import stat

import pytest

from tezdive.core.rules import Rules, about_making, lists, made
from tezdive.live.clauses import is_command


@pytest.mark.parametrize(("text", "rule"), [
    ("Когда говорю «фокус», закрой Telegram.", ("фокус", "закрой Telegram")),
    ("Когда я скажу фокус, закрой Telegram.", ("фокус", "закрой Telegram")),
    ("Когда говорю фокус закрой Telegram", ("фокус", "закрой Telegram")),
    ("TezDive, запомни: когда я говорю слово рабочий день, открой почту и календарь.", ("рабочий день", "открой почту и календарь")),
    ("Если я скажу домой, то открой карты", ("домой", "открой карты")),
    ("Когда говорю фокус, то ты должен закрыть телеграм", ("фокус", "закрыть телеграм")),
    ("По слову тишина выключи звук.", ("тишина", "выключи звук")),
    ("Когда я говорю открой работу, открой Slack и почту.", ("открой работу", "открой Slack и почту")),
])
def test_a_rule_as_people_say_it(text, rule):
    assert about_making(text) and made(text, is_command) == rule


@pytest.mark.parametrize("text", ["Когда говорю фокус", "Когда скажу, закрой почту", "Когда говорю фокус, пусть Telegram не мешает"])
def test_a_rule_that_is_not_all_there(text):
    assert about_making(text) and made(text, is_command) is None


@pytest.mark.parametrize("text", [
    "Когда я говорил с Машей, она сказала открыть окно", "Когда придёт письмо, открой его", "Когда у меня встреча?",
    "Открой почту, когда закончишь", "Найди по слову фокус", "Если будет дождь, закрой окно", "Закрой Telegram"])
def test_what_is_no_rule(text):
    assert not about_making(text) and made(text, is_command) is None


def test_only_the_word_itself_sets_it_off():
    rules = Rules()
    assert rules.add("Фокус", "закрой Telegram")
    for said in ("фокус", "Фокус!", "TezDive, фокус", "Focus."):
        assert rules.find(said) == "Фокус", said
    for said in ("я потерял фокус", "фокус группа", "фокусы", "", "TezDive"):
        assert rules.find(said) is None, said
    assert rules.add("фокус", "закрой почту") and rules.all() == {"фокус": "закрой почту"}  # said again: changed
    assert not rules.add("раз два три четыре пять шесть", "закрой почту")


def test_they_are_listed_and_forgotten():
    assert all(map(lists, ["Какие у меня правила?", "TezDive, покажи мои правила", "Есть правила?"]))
    assert not any(map(lists, ["Какие правила у этой игры?", "Покажи правила в почте", "Правила"]))
    rules = Rules()
    for said in ("фокус", "домой", "кофе"):
        rules.add(said, "открой карты")
    assert rules.drop("Удали правило почта") is None and rules.drop("Удали письмо") is None  # not ours to deal with
    assert rules.drop("Забудь правило про фокус") == ["фокус"] and rules.drop("Удали правило домой") == ["домой"]
    assert rules.drop("Удали все правила") == ["кофе"] and rules.all() == {}


def test_the_file_is_theirs_to_read_and_edit(tmp_path):
    path = tmp_path / "new" / "rules.json"
    rules = Rules(path)
    assert rules.all() == {} and rules.add("фокус", "закрой Telegram")
    assert json.loads(path.read_text("utf-8")) == {"фокус": "закрой Telegram"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert Rules(path).find("фокус")  # it is there after a restart
    path.write_text('{"домой": "открой карты"}', "utf-8")
    os.utime(path, (1, 1))
    assert rules.find("домой") and not rules.find("фокус")
    path.write_text("{broken", "utf-8")
    os.utime(path, (2, 2))
    assert rules.find("домой")  # what was known is kept
