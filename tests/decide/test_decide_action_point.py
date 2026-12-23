from tezdive.core.types import Action, ActionKind, AXSnapshot, Point, Rect, Target, UIElement
from tezdive.decide.runner import TaskRunner


def snap():
    el = UIElement("e3", "button", "Save", bounds=Rect(100, 40, 80, 30))
    return AXSnapshot("Notes", "Untitled", {"e3": el})


def test_where_gives_the_element_centre_and_name():
    action = Action(ActionKind.CLICK, target=Target(element="e3"))
    assert TaskRunner._where(action, snap()) == (Point(140.0, 55.0), "Save", Rect(100, 40, 80, 30))


def test_where_passes_points_through_and_handles_no_target():
    assert TaskRunner._where(Action(ActionKind.CLICK, target=Target(point=Point(5, 6))), snap()) == (Point(5, 6), "", None)
    assert TaskRunner._where(Action(ActionKind.KEY, text="cmd+n"), snap()) == (None, "", None)
    assert TaskRunner._where(Action(ActionKind.CLICK, target=Target(element="e99")), snap()) == (None, "", None)
