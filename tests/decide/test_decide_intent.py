"""When the words still being spoken already make a whole command (the draft gate's test)."""

import pytest

from tezdive.decide.intent import clear_intent, dictating, risky, searching


@pytest.mark.parametrize("text", [
    "clear the calculator", "search for the population of Tokyo", "Open Chrome, search for flights to Goa",
    "go to the second tab", "open the report from Ana",
])
def test_whole_commands(text):
    assert clear_intent(text)


@pytest.mark.parametrize("text", [
    "open the", "search for", "Find the file called report, no wait", "the one on the left",
    "I think we should open the thing", "Open whatever Ravi sent", "Search for flights to Goa, or maybe",
    "clear", "",
])
def test_not_yet(text):
    assert not clear_intent(text)


def test_dictation_search_and_risk():
    assert dictating("reply to Ana that I will be late") and dictating("write an email to Ana")
    assert not dictating("search for the population of Tokyo")
    assert searching("Open Chrome, search for cats") and not searching("click the blue button")
    assert risky("send it to Ana") and risky("pay the bill") and risky("delete the note") and not risky("open Chrome")
