"""What the Coral overlay says in the capsule and on its cards (overlay-v3.md section 0)."""

import pytest

from tezdive.overlay.coral import (
    DARK,
    LIGHT,
    announcement,
    capsule,
    card,
    colours,
    doing_text,
    first_words,
    word_roles,
)


def test_never_white_on_coral_and_coral_means_only_tezdive():
    for c in (LIGHT, DARK):
        assert c["onCoral"][:3] != (1.0, 1.0, 1.0)
    assert colours(False, solid=True)["glass"][3] == 1.0
    assert colours(True, contrast=True)["text2"][3] == 0.8


@pytest.mark.parametrize("msg, text, hint, glyph, stop", [
    ({"state": "listening"}, "", "", "normal", False),
    ({"state": "hello", "text": "I'm listening. Just talk."}, "I'm listening", "", "normal", False),
    ({"state": "hello", "text": "Getting ready"}, "Getting ready", "", "normal", False),
    ({"state": "step", "text": "Opening Mail"}, "Opening Mail", "", "normal", True),
    ({"state": "answer", "text": "It's 18° and sunny"}, "It's 18° and sunny", "", "", False),
    ({"state": "answer", "text": "Your next meeting is Design review at 3:30 with Priya and Tom, in Room 4."},
     "Your next meeting is Design…", "", "normal", True),
    ({"state": "question", "text": "Which Sam?"}, "Which Sam?", "", "normal", True),
    ({"state": "yes", "title": "Pay?"}, "Waiting for your yes", "", "normal", False),
    ({"state": "took_over"}, "You've got it", "· say carry on", "hollow", False),
    ({"state": "trouble", "title": "Can't find Save", "text": "Point at it."}, "Can't find Save", "", "fallen", False),
    ({"state": "stopped", "text": "Stopped. Nothing else will happen."}, "Stopped", "", "normal", False),
    ({"state": "off", "text": "Off."}, "Off", "· ⌃⌥Space", "hollow", False),
    ({"state": "countdown", "phase": "counting", "what": "Send to Maya Chen", "left": 6.2},
     "Sending in 7", "· say cancel", "normal", True),
    ({"state": "countdown", "phase": "counting", "what": "Pay ₹1,240.00 to FreshCart", "left": 6},
     "Paying in 6", "· say cancel", "normal", True),
    ({"state": "countdown", "phase": "paused", "what": "Delete 6 files"}, "Paused", "· say go or cancel", "normal", False),
    ({"state": "countdown", "phase": "done", "what": "Send to Sam"}, "Sent", "", "normal", False),
    ({"state": "countdown", "phase": "cancelled", "what": "Post to @tezdive"}, "Didn't post", "", "normal", False),
])
def test_the_capsule_says_at_most_a_few_words(msg, text, hint, glyph, stop):
    c = capsule(msg)
    assert (c.text, c.hint, c.glyph, c.stop) == (text, hint, glyph, stop)


def test_listening_is_the_orb_alone_breathing_and_nothing_is_shown_when_off():
    assert capsule({"state": "listening"}).breathe and not capsule({"state": "listening"}).text
    assert capsule({"state": "none"}).empty


def test_your_words_show_what_is_being_acted_on_in_coral_and_what_is_not_picked_up_yet_faded():
    text = "reply to Maya that Friday at ten works for me"
    marks = [[0, 8, "done", 0], [9, 32, "now", 1]]
    roles = dict(word_roles(text, marks))
    assert roles["reply"] == "text" and roles["Maya"] == "coral" and roles["ten"] == "coral"
    assert roles["works"] == "text2" and roles["me"] == "text2"
    assert {r for _w, r in word_roles("open mail", [])} == {"text"}
    c = capsule({"state": "words", "text": text, "marks": marks, "speaking": True, "step": "Opening Mail"})
    assert c.caret and c.text == "Opening Mail" and c.stop


def test_a_short_answer_stays_in_the_capsule_unless_it_does_not_fit_the_room():
    short = {"state": "answer", "text": "It's 18° and sunny", "hold": 4}
    assert card(short) is None
    assert card(short, answer_fits=False).body == "It's 18° and sunny"
    assert capsule(short, answer_fits=False).text == "It's 18° and sunny"
    assert first_words("one two three", 28) == "one two three"


def test_a_long_answer_is_a_card_without_buttons_that_goes_by_itself():
    c = card({"state": "answer", "text": "x " * 60, "hold": 7.5})
    assert c.kind == "answer" and c.width == 420 and c.light and c.hold == 7.5


def test_a_question_lists_its_choices_with_their_second_line():
    c = card({"state": "question", "text": "Which Sam?", "ref": "t1",
              "choices": ["Sam Okafor, +1 415 555 0199", "Sam Lee, sam.lee@example.com"]})
    assert c.rows == [("Sam Okafor", "+1 415 555 0199"), ("Sam Lee", "sam.lee@example.com")]
    assert c.hint == "Say “one” or “two”, or click one."
    assert [b["value"] for b in c.buttons] == ["Sam Okafor, +1 415 555 0199", "Sam Lee, sam.lee@example.com"]
    assert not c.light and c.width == 400


def test_the_yes_card_keeps_every_fact_whole_and_has_coral_only_on_its_main_button():
    to = "a.very.long.name.indeed.that.would.not.fit@subdomain.of.a.long.example.com"
    c = card({"state": "yes", "ref": "9", "title": "Send this email?", "rows": [["To", to]], "yes": "Send", "no": "Don't"})
    assert c.facts == [("To", to)]
    assert [(b["label"], b["do"], bool(b.get("main"))) for b in c.buttons] == [("Don't", "no", False), ("Send", "yes", True)]
    typed = card({"state": "yes", "typed": True, "title": "Pay?"})
    assert typed.buttons == [] and "where you asked" in typed.hint


def test_trouble_has_the_fallen_pointer_and_its_buttons_when_it_needs_a_fix():
    c = card({"state": "trouble", "title": "Claude stopped answering.", "text": "Resets at 3:00.",
              "buttons": [{"label": "Wait", "do": "say"}, {"label": "Choose another AI", "do": "open"}]})
    assert c.glyph == "fallen" and c.buttons[-1]["main"] and not c.light
    assert card({"state": "trouble", "title": "x", "text": "y", "hold": 10}).light


def test_the_countdown_label_says_everything_and_its_buttons_go_cancel_and_resume():
    msg = {"state": "countdown", "phase": "counting", "ref": "t1", "left": 6.5, "total": 10,
           "what": "Send to maya.chen@example.com"}
    c = card(msg)
    assert (c.title, c.number, c.hint, c.width) == ("Sending to maya.chen@example.com", "7", "Say “cancel” to stop", 340)
    assert [(b["label"], b["do"], b["ref"]) for b in c.buttons] == [("Cancel", "cancel", "t1"), ("Send Now", "go_now", "t1")]
    paused = card({**msg, "phase": "paused", "heard": "hang on"})
    assert paused.title == "Paused. Go ahead?" and paused.hint == "Heard “hang on”" and paused.number == ""
    assert "maya.chen@example.com" in paused.detail
    assert [b["do"] for b in paused.buttons] == ["resume", "cancel", "go_now"]
    done = card({**msg, "phase": "done"})
    assert (done.title, done.detail, done.hold, done.buttons) == ("Sent", "to maya.chen@example.com", 1.5, [])
    gone = card({**msg, "phase": "cancelled"})
    assert gone.title == "Didn't send. It's still in the message." and gone.hold == 3.0


@pytest.mark.parametrize("what, title, detail, width", [
    ("Pay ₹1,240.00 to FreshCart\nVisa ending 4242 · 6 items · today, 6 to 7 pm",
     "Paying ₹1,240.00 to FreshCart", "Visa ending 4242 · 6 items · today, 6 to 7 pm", 360),
    ("Delete 6 files for good\nInvoice 0911.pdf, Invoice 0912.pdf · 14.2 MB", "Deleting 6 files for good",
     "Invoice 0911.pdf, Invoice 0912.pdf · 14.2 MB", 380),
    ("Post publicly to @tezdive", "Posting publicly to @tezdive", "", 340),
    ("Accept the terms", "Accept the terms", "", 340),
])
def test_every_risky_kind_has_its_own_words(what, title, detail, width):
    assert doing_text(what) == (title, detail)
    assert card({"state": "countdown", "phase": "counting", "what": what, "left": 9}).width == width


def test_voiceover_hears_the_countdown_once_and_never_the_steps():
    msg = {"state": "countdown", "phase": "counting", "what": "Send to Maya Chen", "total": 10, "left": 10}
    assert announcement(msg) == "Sending to Maya Chen in 10 seconds. Say go or cancel."
    assert announcement({**msg, "phase": "paused"}) == ""
    assert announcement({"state": "step", "text": "Opening Mail"}) == ""
    assert announcement({"state": "question", "text": "Which Sam?"}) == "Which Sam?"
