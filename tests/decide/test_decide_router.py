import statistics
import time

import pytest

from tezdive.core.protocol import parse_line
from tezdive.core.russian import AppNames
from tezdive.core.types import ActionKind, AXSnapshot, Rect, UIElement
from tezdive.decide.router import RuleRouter, natural_combo, parse_amount
from tezdive.platforms.fake import demo_elements


def snap() -> AXSnapshot:
    els = demo_elements()
    els["e6"] = UIElement("e6", "link", "Help", bounds=Rect(10, 580, 40, 15), parent="e1")
    els["e7"] = UIElement("e7", "checkbox", "Pinned", bounds=Rect(10, 560, 40, 15), parent="e1")
    els["e8"] = UIElement("e8", "button", "Archive", enabled=False, parent="e1")
    els["e9"] = UIElement("e9", "button", "Share", parent="e1")
    els["e10"] = UIElement("e10", "menuitem", "Share", parent="e1")
    return AXSnapshot("Notes", "Untitled", els)


MAC = RuleRouter("macos")
MAC.apps = AppNames(["Settings", "System Settings"])  # installed: a common word is a program only then


@pytest.mark.parametrize("text, app", [
    ("вернись в латекс", "Atox"), ("перейди, пожалуйста, в атекс", "Atox"),
    # words that only sound a little like a program, a place inside one, and a press on something
    ("вернись в чат", None), ("зайди в диск", None), ("вернись в чат латекс", None), ("нажми на латекс", None),
])
def test_a_running_program_to_go_to_is_known_by_its_sound(text, app):
    snap = AXSnapshot("Finder", "", {}, running=["Atox", "ChatGPT", "Discord", "Telegram"])
    assert [a.text for a in MAC.route(text, snap).actions] == ([app] if app else [])
LINUX = RuleRouter("linux")


def lines(router: RuleRouter, utterance: str) -> list[str]:
    return [a.raw for a in router.route(utterance, snap()).actions]


@pytest.mark.parametrize(
    "utterance,expected",
    [
        # scroll
        ("scroll down", ["scroll down 8"]),
        ("Scroll up.", ["scroll up 8"]),
        ("scroll down a lot", ["scroll down 25"]),
        ("scroll down a little bit", ["scroll down 3"]),
        ("scroll up a bit", ["scroll up 3"]),
        ("scroll down 5", ["scroll down 40"]),
        ("scroll down by 7", ["scroll down 56"]),
        ("scroll up 4 times", ["scroll up 32"]),
        ("scroll down five", ["scroll down 40"]),
        ("scroll the page down", ["scroll down 8"]),
        ("scroll right", ["scroll right 8"]),
        ("swipe left twice", ["scroll left 16"]),
        ("scroll down more", ["scroll down 8"]),
        ("please scroll down, thanks", ["scroll down 8"]),
        ("Hey TezDive, scroll down.", ["scroll down 8"]),
        ("can you scroll up please", ["scroll up 8"]),
        ("page down", ["key pagedown"]),
        ("Page up", ["key pageup"]),
        ("scroll to the top", ["scroll up 1000"]),
        ("go to the bottom of the page", ["scroll down 1000"]),
        # navigation
        ("go back", ["key cmd+["]),
        ("Go back a page", ["key cmd+["]),
        ("back", ["key cmd+["]),
        ("go forward", ["key cmd+]"]),
        ("navigate forward", ["key cmd+]"]),
        # apps / urls
        ("open Slack", ['open "Slack"']),
        ("open slack", ['open "Slack"']),
        ("launch Visual Studio Code", ['open "Visual Studio Code"']),
        ("switch to Safari", ['open "Safari"']),
        ("switch to the Finder app", ['open "Finder"']),
        ("open system settings", ['open "System Settings"']),
        ("open settings", ['open "Settings"']),
        ("bring up Terminal", ['open "Terminal"']),
        ("open google.com", ['open "google.com"']),
        ("go to https://news.ycombinator.com/news", ['open "https://news.ycombinator.com/news"']),
        # typing
        ("type hello world", ['type "hello world"']),
        ("type Hello, World", ['type "Hello, World"']),
        ('type "rock and roll"', ['type "rock and roll"']),
        ("type now and then", ['type "now and then"']),
        ('write "see you at 5"', ['type "see you at 5"']),
        ("type in 42", ['type "42"']),
        # keys
        ("press enter", ["key enter"]),
        ("hit escape", ["key escape"]),
        ("hit the return key", ["key enter"]),
        ("press tab", ["key tab"]),
        ("press shift tab", ["key shift+tab"]),
        ("press command shift t", ["key cmd+shift+t"]),
        ("command shift t", ["key cmd+shift+t"]),
        ("press control c", ["key ctrl+c"]),
        ("press cmd+s", ["key cmd+s"]),
        ("cmd+s", ["key cmd+s"]),
        ("press option-left arrow", ["key alt+left"]),
        ("press the down arrow", ["key down"]),
        ("press enter twice", ["key enter", "key enter"]),
        ("press tab 3 times", ["key tab", "key tab", "key tab"]),
        ("press space", ["key space"]),
        ("escape", ["key escape"]),
        ("press delete", ["key delete"]),
        ("press page down", ["key pagedown"]),
        # click by name
        ("click Save", ["click #e3"]),
        ("click on save", ["click #e3"]),
        ("click the Save button", ["click #e3"]),
        ("press Save", ["click #e3"]),
        ("tap help", ["click #e6"]),
        ("click the help link", ["click #e6"]),
        ("click delete", ["click #e4"]),  # unique prefix of "Delete note"
        ("double click Title", ["double_click #e2"]),
        ("right-click notes list", ["right_click #e5"]),
        ("click notes", ["click #e5"]),  # the window "Notes" is skipped; unique prefix wins
        ("check pinned", ["click #e7"]),
        ("click the share button", ["click #e9"]),  # two "Share"s; the role word picks one
        # shortcuts
        ("select all", ["key cmd+a"]),
        ("select everything", ["key cmd+a"]),
        ("copy", ["key cmd+c"]),
        ("copy that", ["key cmd+c"]),
        ("cut", ["key cmd+x"]),
        ("paste", ["key cmd+v"]),
        ("paste it here", ["key cmd+v"]),
        ("undo", ["key cmd+z"]),
        ("undo that", ["key cmd+z"]),
        ("redo", ["key cmd+shift+z"]),
        ("save", ["key cmd+s"]),
        ("save the file", ["key cmd+s"]),
        ("new tab", ["key cmd+t"]),
        ("open a new tab", ["key cmd+t"]),
        ("close tab", ["key cmd+w"]),
        ("close this tab", ["key cmd+w"]),
        ("reopen closed tab", ["key cmd+shift+t"]),
        ("new window", ["key cmd+n"]),
        ("reload the page", ["key cmd+r"]),
        ("refresh", ["key cmd+r"]),
        ("zoom in", ["key cmd+="]),
        ("find", ["key cmd+f"]),
        # compounds
        ("type hello then press enter", ['type "hello"', "key enter"]),
        ("select all, then copy", ["key cmd+a", "key cmd+c"]),
        ("click Title and then type groceries", ["click #e2", 'type "groceries"']),
    ],
)
def test_routes(utterance, expected):
    assert lines(MAC, utterance) == expected
    for line in expected:  # every routed action is a valid protocol line
        assert parse_line(line) is not None


@pytest.mark.parametrize(
    "utterance,expected",
    [
        ("select all", ["key ctrl+a"]),
        ("redo", ["key ctrl+y"]),
        ("go back", ["key alt+left"]),
        ("go forward", ["key alt+right"]),
        ("new tab", ["key ctrl+t"]),
        ("scroll to the top", ["scroll up 1000"]),
        ("save", ["key ctrl+s"]),
    ],
)
def test_linux_uses_ctrl(utterance, expected):
    assert lines(LINUX, utterance) == expected


@pytest.mark.parametrize(
    "utterance",
    [
        "",
        "   ",
        "what's on my screen",
        "scroll down to the comments section",
        "scroll down on the sidebar",
        "scroll until you see the pricing table",
        "go back to the inbox",
        "go to the settings page",
        "switch to dark mode",
        "switch to the next tab",
        "open the file report.pdf",
        "open my email",
        "open a new document in Pages",
        "open whatsapp and message mom",
        "open it",
        "type a reply to John saying I'll be late",
        "type an email to the team about the outage",
        "type my password",
        "type hello into the search box",
        "click the blue button on the left",
        "click share",  # two elements named Share, no role word
        "click archive",  # only match is disabled
        "click e",  # prefix too short to trust
        "press the big red button",
        "save the file as report.pdf",
        "copy the link to the second article",
        "paste it into the email",
        "find the cheapest flight to Goa",
        "reply to the last message",
        "archive all newsletters from last week",
        "click Save then do something clever",
        "press banana",
        "press enter fifty-ish times",
        "check Title",  # not a checkbox
    ],
)
def test_goes_to_planner(utterance):
    r = MAC.route(utterance, snap())
    assert r.actions == [], (utterance, [a.raw for a in r.actions])


def test_click_needs_a_snapshot():
    assert MAC.route("click Save", None).actions == []
    assert MAC.route("scroll down", None).actions[0].kind == ActionKind.SCROLL


def test_known_apps_makes_open_strict():
    r = RuleRouter("macos", known_apps={"Slack", "Google Chrome"})
    assert lines(r, "open google chrome") == ['open "Google Chrome"']
    assert r.route("open Tetris", snap()).actions == []


def test_helpers():
    assert parse_amount(None) == 8 and parse_amount("a lot") == 25 and parse_amount("by 2") == 16
    assert parse_amount("to the end") is None
    assert natural_combo("command shift t") == "cmd+shift+t"
    assert natural_combo("the enter key") == "enter"
    assert natural_combo("save") is None


def test_rule_names_and_confidence():
    r = MAC.route("type hello then press enter", snap())
    assert r.rule == "type+key" and 0 < r.confidence <= 1
    assert MAC.route("scroll down", snap()).rule == "scroll"


def test_router_is_fast():
    """Acceptance: well under 5 ms per utterance, including the click-by-name scan of a
    400-element tree."""
    els = {f"e{i}": UIElement(f"e{i}", "button", f"Button {i}") for i in range(1, 401)}
    big = AXSnapshot("App", "W", els)
    utterances = ["scroll down a lot", "click button 399", "type hello then press enter",
                  "open Slack", "what's on my screen", "archive all newsletters from last week",
                  "press command shift t", "click the blue button on the left"]
    times = []
    for _ in range(50):
        for u in utterances:
            t0 = time.perf_counter()
            MAC.route(u, big)
            times.append((time.perf_counter() - t0) * 1000)
    times.sort()
    p99 = times[int(len(times) * 0.99) - 1]
    print(f"router: p50 {statistics.median(times):.3f} ms, p99 {p99:.3f} ms, max {times[-1]:.3f} ms")
    assert p99 < 5.0


def test_asking_for_writing_is_not_dictation():
    # Found in the first live voice run: this was typed out word for word.
    r = RuleRouter()
    for said in ("type a poem about the sea, twelve lines long", "type a short story",
                 "type three sentences about cricket", "write out a list of fruit"):
        assert r.route(said, None).actions == [], said
    assert r.route("type hello from tezdive", None).actions  # plain dictation still routes


@pytest.mark.parametrize(
    ("said", "combo"),
    [
        ("Make the selected text bold.", "cmd+b"),
        ("make it bold", "cmd+b"),
        ("bold", "cmd+b"),
        ("Make the text italic to.", "cmd+i"),  # as Whisper wrote "too" in a live run
        ("underline that", "cmd+u"),
        ("Make a new document", "cmd+n"),
        ("create a new file", "cmd+n"),
        ("Close this window.", "cmd+w"),
        ("minimize the window", "cmd+m"),
        ("next tab", "ctrl+tab"),
        ("go to the previous tab", "ctrl+shift+tab"),
    ],
)
def test_one_key_spoken_commands_need_no_model(said, combo):
    actions = MAC.route(said, None).actions
    assert [a.text for a in actions] == [combo], said


def test_requests_with_conditions_still_go_to_the_planner():
    for said in ("close this window without saving", "make the heading bold", "make a new document about cricket"):
        assert MAC.route(said, None).actions == [], said



@pytest.mark.parametrize(
    ("said", "url"),
    [
        ("open YouTube", "https://www.youtube.com"),
        ("go on YouTube homepage", "https://www.youtube.com"),
        ("open YouTube again", "https://www.youtube.com"),
        ("go to Gmail", "https://mail.google.com"),
        ("open my Gmail", "https://mail.google.com"),
        ("take me to Wikipedia", "https://www.wikipedia.org"),
        ("visit github.com", "github.com"),
    ],
)
def test_a_site_they_have_opened_before_opens_without_a_model(said, url):
    taught = RuleRouter("macos")  # no site is written into the code: the planner opened each once
    for name, opened in (("youtube", "https://www.youtube.com"), ("gmail", "https://mail.google.com"),
                         ("wikipedia", "https://www.wikipedia.org")):
        taught.apps.learned.learn(name, opened)
    assert [a.text for a in taught.route(said, None).actions] == [url], said
    if "." not in said:
        assert [a.text for a in MAC.route(said, None).actions] != [url]  # and not before that


def test_site_routing_leaves_apps_and_vague_places_alone():
    assert [a.text for a in MAC.route("open Slack", None).actions] == ["Slack"]
    assert MAC.route("go to the settings page", None).actions == []
    assert MAC.route("go on YouTube and play some music", None).actions == []


def test_moves_in_reads_only_directions():
    from tezdive.decide.router import moves_in

    assert moves_in("Left.") == ["left"] and moves_in("go up, then right right") == ["up", "right", "right"]
    assert moves_in("down twice") == ["down", "down"] and moves_in("Top") == ["up"]
    for other in ("open the left window", "right now", "", "okay then", "scroll down"):
        assert moves_in(other) == []
