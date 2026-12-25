"""What Vocenna remembers and how it learns. No model and no Mac needed."""

from vocenna.brain import Memory
from vocenna.brain.reflect import parse, reflect
from vocenna.decide.planners.fake import FakePlanner


def test_memory_keeps_updates_finds_and_forgets(tmp_path):
    path = tmp_path / "t" / "memory.json"
    m = Memory(path)
    assert m.remember("Always open things in Chrome, never Safari") == "added"
    assert m.remember("Always open things in Chrome, never Safari") == "known"
    assert m.remember("Always open things in Chrome and never Safari") == "updated"
    m.remember("maps, weather and notes in the corners", "usual", "morning windows", "corners setup")
    m.remember("the menu button is top right", "tip", "Photo Booth")
    assert oct(path.stat().st_mode)[-3:] == "600"
    again = Memory(path)  # another session
    assert again.for_request("play some music") == "- Always open things in Chrome and never Safari"
    assert "corners" in again.for_request("set up my usual") and "corners" in again.for_request("morning windows please")
    assert "menu button" in again.for_request("take a photo", "Photo Booth")
    assert again.forget("the purple elephant") == []
    assert again.forget("Chrome and Safari") == ["Always open things in Chrome and never Safari"]
    assert "Chrome" not in Memory(path).for_request("anything")


def test_secrets_are_never_kept(tmp_path):
    m = Memory(tmp_path / "m.json")
    for s in ("my password is hunter2", "card 4111 1111 1111 1111", "OTP for the bank is 4821", "api key sk-abcdef123456",
              "мой пароль зима", "пин-код от карты"):
        assert m.remember(s) == "refused"
    assert m.remember("wakes up at 7, flat 12, Asha is the sister") == "added" and len(m.items) == 1


def test_a_damaged_file_is_left_alone(tmp_path):
    path = tmp_path / "m.json"
    path.write_text("{broken")
    assert Memory(path).items == [] and path.read_text() == "{broken"


async def test_reflection_saves_routes_and_tips_but_not_facts(tmp_path):
    reply = ("skill :: train search :: train rail station :: open the search page, type both cities, press Search\n"
             "tip :: Google Chrome :: the profile menu is top right\nfact :: lives in Indiranagar\nchatter\n")
    assert [p[0] for p in parse(reply)] == ["skill", "tip"]
    m = Memory(tmp_path / "m.json")
    saved = await reflect(FakePlanner([reply]), m, "find trains", ["click #e1"], "done: found 4")
    assert saved == ["skill: train search", "tip: Google Chrome"] and {i.kind for i in m.items} == {"skill", "tip"}
    assert await reflect(FakePlanner(["nothing"]), m, "x", [], "done") == []
