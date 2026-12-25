"""Rules through the real LiveMode, Conductor and Agent, word by word: none of it asks the model."""

import asyncio

import pytest
from test_live_realtime import GM, Planner, Session

from tezdive.core.events import AgentSaid
from tezdive.live.ear import Ear
from tezdive.live.mode import LiveMode


@pytest.fixture
async def session():
    async with Session(Planner()) as s:
        s.said = s.bus.subscribe(AgentSaid)
        s.told = lambda: [s.said.get_nowait().text for _ in range(s.said.qsize())]
        yield s


async def test_a_rule_is_kept_and_used_with_no_model(session):
    s = session
    await s.say("Когда говорю фокус, открой Chrome и открой Notes.", 1)
    assert s.lines == [] and s.told() == ["Запомнил. Когда скажешь «фокус»: открой Chrome и открой Notes."]
    await s.say("Я сегодня потерял фокус.", 3)  # the word in the middle of talk
    assert s.lines == []
    s.planner.seen.clear()  # said right after a rule was made, it may be for TezDive: the model tells
    await s.say("Фокус.", 2)
    assert s.lines == ['open "Chrome"', 'open "Notes"']
    await s.say("TezDive, фокус", 4)
    assert s.lines == ['open "Chrome"', 'open "Notes"'] * 2 and s.planner.seen == []
    s.told()
    await s.say("Какие у меня правила?", 5)
    await s.say("Удали правило фокус", 6)
    assert s.told() == ["«фокус»: открой Chrome и открой Notes.", "Забыл: «фокус»."]
    await s.say("Какие у меня правила?", 7)
    assert s.told() == ["Правил пока нет."] and s.planner.seen == []


async def test_a_pause_in_the_middle_of_a_rule(session):
    s = session
    s.mode.unfinished_s = 5
    await s.say("Когда говорю фокус", 1)
    assert s.told() == []
    await s.say("Открой YouTube.", 2)
    assert s.lines == [] and s.conductor.rules.all() == {"фокус": "Открой YouTube"}
    await s.say("Открой Gmail.", 3)  # and that was the end of it
    assert s.lines == [GM] and s.planner.seen == []


async def test_what_it_does_not_understand_is_asked_for_and_not_done(session):
    s = session
    await s.say("Когда говорю фокус, пусть YouTube откроется", 1)
    async with asyncio.timeout(2):
        assert (await s.said.get()).text.startswith("Не понял правило")
    assert s.lines == [] and s.planner.seen == []


@pytest.mark.parametrize(("text", "answer"), [
    ("Когда говорю стоп, открой YouTube", "уже занято"), ("Когда говорю да, открой YouTube", "уже занято"),
    ("Когда говорю вход, введи пароль 12345", "Пароли и номера")])
async def test_what_cannot_be_a_rule(session, text, answer):
    s = session
    await s.say(text, 1)
    assert answer in s.told()[0] and s.conductor.rules.all() == {} and s.lines == []


async def test_a_question_is_answered_not_a_rule_set_off(session):
    s = session
    s.conductor.rules.add("первый", "открой YouTube")
    s.conductor._asked = True
    assert s.conductor.by_rule("Первый") == "Первый"
    s.conductor._asked = False
    assert s.conductor.by_rule("Первый") == "открой YouTube"


async def test_the_ear_knows_them(session):
    s, ear = session, Ear(session.bus)
    s.conductor.rules.add("фокус", "открой Notes")
    LiveMode(s.agent, s.conductor, lambda: None, ear=ear)
    assert ear.own("Фокус.") and not ear.own("Я потерял фокус.")
