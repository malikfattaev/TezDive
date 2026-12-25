"""Names of programs and sites are learned from use: the code lists none."""

from tezdive.agent import Agent
from tezdive.core.events import EventBus
from tezdive.core.names import Names
from tezdive.core.types import ActionKind
from tezdive.decide.planners.fake import FakePlanner
from tezdive.decide.router import RuleRouter
from tezdive.platforms.fake import FakePlatform

SITE = "https://www.youtube.com"


def test_a_name_is_kept_in_its_file_in_every_form_they_say_it(tmp_path):
    path = tmp_path / "names.json"
    names = Names(path)
    assert names.find("телега") is None
    names.learn("телегу", "Telegram")
    assert Names(path).find("Телега") == "Telegram" and Names(path).find("телеге") == "Telegram"
    assert Names(path).find("телевизор") is None


def test_asked_for_again_at_once_it_was_the_wrong_thing(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("tezdive.core.names.now_ms", lambda: clock[0])
    names = Names()
    names.learn("ютуб", "https://example.com/wrong")
    names.asked("ютуб")  # opened from here
    clock[0] += 60_000
    names.asked("ютуб")  # a minute later: they simply want it again
    assert names.find("ютуб")
    clock[0] += 5_000
    names.asked("ютуб")  # and again straight away: not what they meant
    assert names.find("ютуб") is None


async def test_what_the_planner_opened_once_the_rules_open_from_then_on():
    bus, plat = EventBus(), FakePlatform()
    planner = FakePlanner([f'open "{SITE}"\ndone', "done", 'click #e3\ndone "Сохранил"', "done"])
    agent = Agent(plat, planner, router=RuleRouter(platform_name="fake"), bus=bus)
    assert (await agent.wait(await agent.start_task("открой ютуб"), 5)).state == "done"
    assert len(planner.calls) == 2 and [a.text for a in plat.performed] == [SITE]  # (it looks at the page that came)
    assert (await agent.wait(await agent.start_task("Открой ютуб."), 5)).state == "done"
    assert len(planner.calls) == 2 and [a.text for a in plat.performed] == [SITE, SITE]  # no model this time
    # more than opening one thing is not a name for it
    assert (await agent.wait(await agent.start_task("открой сохранение"), 5)).state == "done"
    assert agent.router.apps.learned.find("сохранение") is None
    assert [a.kind for a in plat.performed][-1] == ActionKind.CLICK
    await agent.close()


def test_a_program_answers_to_what_the_system_calls_it():
    from tezdive.core.russian import AppNames

    apps = AppNames(["Notes", "System Settings", "Mail"], other={"Заметки": "Notes", "Почта": "Mail", "Settings": "System Settings"})
    assert apps.find("заметки") == "Notes" and apps.find("почту") == "Mail"  # its name in their language
    assert apps.find("settings") == "System Settings" and apps.find("Notes") == "Notes"
    assert apps.find("погоду") is None


def test_a_learned_name_is_known_in_the_other_alphabet_and_with_a_please():
    from tezdive.core.names import Names
    from tezdive.core.russian import AppNames
    from tezdive.decide.router import RuleRouter

    router = RuleRouter("macos")
    router.apps = AppNames((), Names())
    router.apps.learned.learn("youtube", "https://www.youtube.com")
    for said in ("Открой Ютуб, пожалуйста.", "Открой, пожалуйста, ютуб", "Открой пожалуйста YouTube", "Зайди на Ютуб"):
        assert [a.text for a in router.route(said, None).actions] == ["https://www.youtube.com"], said
    assert not router.route("Открой Рутуб", None).actions
    assert router.open_name("Открой, пожалуйста, ютуб") == "ютуб"  # (it was learned with the please in it)
