"""The card that asks for a yes: what it says is read from the window, whole, or said to be unread."""

from vocenna.core.types import Action, ActionKind, AXSnapshot, Rect, Target, UIElement
from vocenna.safety.gate import RuleSafetyGate

LONG = "maya.chen-wetherington.the.third+rides@mail.department.of.long.names.example.com"


def snap(*els, app="Mail", window="New Message"):
    return AXSnapshot(app, window, {e.id: e for e in els})


def card(action, s):
    gate = RuleSafetyGate()
    return gate._card(action, d := gate.assess(action, s), d.preview)


SEND = UIElement("e9", "button", "Send", bounds=Rect(0, 0, 40, 20))
CLICK = Action(ActionKind.CLICK, Target(element="e9"))


def test_an_email_shows_who_it_goes_to_in_full():
    c = card(CLICK, snap(
        UIElement("e1", "textfield", "To:", LONG), UIElement("e2", "textfield", "Subject:", "Thursday's ride"),
        UIElement("e3", "textarea", "Message body", "I'll bring the pump."), SEND))
    assert (c["title"], c["yes"], c["no"]) == ("Send this email?", "Send it", "Don't send")
    assert c["rows"] == [["To", LONG], ["About", "Thursday's ride"], ["Says", "“I'll bring the pump.”"]]


def test_addresses_drawn_as_chips_inside_the_field_are_found():
    c = card(CLICK, snap(
        UIElement("e1", "combobox", "To recipients", "", Rect(100, 50, 400, 30)),
        UIElement("e2", "button", "Maya Chen (maya@example.com)", "", Rect(110, 54, 90, 20)),
        UIElement("e3", "button", "Sam (sam@example.com)", "", Rect(210, 54, 90, 20)),
        UIElement("e4", "link", "noreply@example.org", "", Rect(110, 400, 90, 20)), SEND))
    assert c["rows"][0] == ["To", "Maya Chen (maya@example.com), Sam (sam@example.com)"]


def test_what_cannot_be_read_is_said():
    name = card(CLICK, snap(UIElement("e1", "textfield", "To:", "Maya Chen"), SEND))
    assert name["rows"][0] == ["To", "Maya Chen (I can't see the address)"]
    empty = card(CLICK, snap(UIElement("e2", "textfield", "Subject:", "Hi"), SEND))
    assert "can't read who" in empty["rows"][0][1]


def test_a_chat_says_where_and_what():
    c = card(Action(ActionKind.KEY, text="enter"), snap(
        UIElement("e1", "textarea", "Message to general", "lunch?", focused=True), app="Slack", window="general"))
    assert c["title"] == "Send this message?"
    assert c["rows"] == [["In", "general"], ["Says", "“lunch?”"]]


def test_paying_names_the_total_only_when_there_is_one():
    pay = UIElement("e9", "button", "Pay now")
    c = card(CLICK, snap(UIElement("e1", "text", "Subtotal £20.00"), UIElement("e2", "text", "Total"),
                         UIElement("e3", "text", "£24.00"), pay, app="Safari", window="Ride Shop"))
    assert c["title"] == "Pay £24.00?" and ["Amount", "£24.00"] in c["rows"] and c["yes"] == "Pay"
    c = card(CLICK, snap(UIElement("e1", "text", "Total £20.00"), UIElement("e2", "text", "Total $24.00"), pay))
    assert c["title"] == "Pay this?" and "can't read the amount" in c["rows"][0][1]


def test_deleting_and_passwords():
    c = card(CLICK, snap(UIElement("e9", "button", "Delete"), app="Notes", window="Trip notes"))
    assert (c["title"], c["yes"], c["no"]) == ("Delete this?", "Delete it", "Keep it")
    assert c["rows"] == [["In", "Trip notes · Notes"]]
    c = card(Action(ActionKind.TYPE, Target(element="e1"), text="hunter2"),
             snap(UIElement("e1", "securetextfield", "Password")))
    assert "hunter2" not in str(c) and c["secret"] is True
