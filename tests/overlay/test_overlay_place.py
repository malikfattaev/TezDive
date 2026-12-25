"""Where the flower, the cards and the countdown go."""


from tezdive.overlay.place import (
    beside,
    dropped,
    label_place,
    over,
    ring,
    room,
    seat,
)

SCREEN = 1512.0
VISIBLE = (0.0, 33.0, SCREEN, 880.0)  # under the menu bar, above the Dock
FLOWER = (1446.0, 924.0, 46.0, 46.0)


def test_the_flower_sits_beside_the_dock_or_in_the_corner_and_speaks_from_there():
    assert seat(46.0, VISIBLE, (SCREEN, 982.0)) == (1512 - 20 - 46, 913 + (69 - 46) / 2)
    hidden = (0.0, 33.0, SCREEN, 949.0)  # the Dock hides itself
    assert seat(46.0, hidden, (SCREEN, 982.0)) == (1512 - 20 - 46, 982 - 20 - 46)
    right = (0.0, 33.0, 1430.0, 949.0)  # the Dock is on the right
    assert seat(46.0, right, (SCREEN, 982.0))[0] == 1430 - 20 - 46
    x, y, w, h = over(300, 34, FLOWER, VISIBLE)
    assert x + w == FLOWER[0] + FLOWER[2] and y + h <= 913 - 16
    x, y, w, h = over(300, 34, (1446.0, 916.0, 46.0, 46.0), hidden)
    assert y + h == 916 - 14


def test_whatever_it_says_is_just_over_the_flower_however_long():
    for w, h in ((93, 34), (420, 142), (560, 700)):
        x, y, _w, _h = over(w, h, FLOWER, VISIBLE)
        assert (x + w, y + h) == (FLOWER[0] + FLOWER[2], 913 - 16) and y > VISIBLE[1]


def test_the_flower_stays_where_they_put_it_but_whole_on_the_screen():
    screen = (SCREEN, 982.0)
    assert dropped(300, 400, 46.0, VISIBLE, screen) == (300, 400)
    assert dropped(-50, 0, 46.0, VISIBLE, screen) == (0, 33)
    assert dropped(5000, 5000, 46.0, VISIBLE, screen) == (SCREEN - 46, 982 - 46)


def test_what_it_says_stays_on_the_screen_wherever_the_flower_is():
    for x in (0.0, 200.0, 700.0, SCREEN - 46):
        for y in (33.0, 120.0, 450.0, 860.0, 936.0):
            flower = (x, y, 46.0, 46.0)
            for w, h in ((93, 34), (420, 142), (560, 300), (560, room(flower, VISIBLE))):
                left, top, _w, _h = over(w, h, flower, VISIBLE)
                assert left >= 8 and left + w <= SCREEN - 8 and top >= 33 + 8 and top + h <= 913 - 8, (flower, w, h)
                assert top + h <= y or top >= y + 46  # never over the flower itself


def test_the_waiting_pointer_is_beside_the_flower_and_on_the_screen():
    assert beside(FLOWER)[0] < FLOWER[0] - 30
    assert beside((0.0, 400.0, 46.0, 46.0))[0] > 46


def test_the_ring_is_round_on_a_round_button_and_a_capsule_on_a_wide_one():
    r = ring((1235.0, 262.0, 28.0, 28.0))
    assert r.shape == "round" and r.box == (1249 - 26, 276 - 26, 52, 52)
    r = ring((1200.0, 250.0, 60.0, 40.0))
    assert r.shape == "round" and r.box[2] == 82
    r = ring((600.0, 300.0, 260.0, 32.0))
    assert r.shape == "wide" and r.box == (595.0, 295.0, 270.0, 42.0) and r.radius == 21.0


def test_the_label_goes_above_the_ring_or_below_but_never_over_the_text_being_sent():
    screen = (0.0, 0.0, SCREEN, 982.0)
    r = ring((1235.0, 262.0, 28.0, 28.0))
    assert label_place(r, 340, 130, screen, top_limit=40.0) == (1275 - 340, 250 - 12 - 130, 340, 130)
    high = ring((1235.0, 60.0, 28.0, 28.0))
    assert label_place(high, 340, 130, screen, top_limit=40.0)[1] == 48 + 52 + 12
    field = (900.0, 100.0, 400.0, 120.0)  # the message being sent is just above the button
    assert label_place(r, 340, 130, screen, top_limit=40.0, focused=field)[1] == 250 + 52 + 12
    assert label_place(ring((1490.0, 262.0, 28.0, 28.0)), 340, 130, screen, top_limit=40.0)[0] == SCREEN - 8 - 340
