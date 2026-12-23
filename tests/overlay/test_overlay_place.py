"""Where the flower, the cards and the countdown go."""


from tezdive.overlay.place import (
    blockers,
    choose_home,
    homes,
    label_place,
    over,
    ring,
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


def test_cards_go_over_the_flower_first_and_keep_off_tezdives_things_the_mouse_and_faces():
    options = homes(420, 120, VISIBLE, FLOWER)
    assert [n for n, _ in options] == ["flower", "sill", "top", "bottom left", "top right", "top left"]
    assert options[0][1] == (1492.0 - 420, 33 + 880 - 16 - 120, 420, 120)
    assert options[1][1] == (546.0, 33 + 880 - 16 - 120, 420, 120)
    assert choose_home(options, [])[0] == "flower"
    mouse = blockers(things=[], mouse=(1300.0, 830.0))
    assert choose_home(options, mouse)[0] == "sill"
    scoreboard = (700.0, 820.0, 120.0, 40.0)  # a canvas widget at the bottom centre
    assert choose_home(options, mouse + blockers(things=[scoreboard]))[0] == "top"
    face = blockers(things=[], faces=[(650.0, 200.0, 200.0, 200.0)])  # name tags go 60 above
    assert choose_home(options, mouse + face + blockers(things=[scoreboard]))[0] == "bottom left"


def test_the_top_home_is_under_the_front_windows_tab_bar_when_the_card_lies_across_it():
    window = (0.0, 33.0, SCREEN, 900.0)
    top = dict(homes(420, 120, VISIBLE, FLOWER, window=window, bars=[74.0, 115.0]))["top"]
    assert top[1] == 125.0
    narrow = (600.0, 40.0, 300.0, 600.0)
    assert dict(homes(420, 120, VISIBLE, FLOWER, window=narrow, bars=[90.0]))["top"][1] == 43.0


def test_the_home_is_sticky_for_30_s_and_a_card_with_buttons_never_goes_under_the_pointer():
    options = homes(420, 120, VISIBLE, FLOWER)
    assert choose_home(options, [], last="bottom left", last_at=100.0, now=120.0)[0] == "bottom left"
    assert choose_home(options, [], last="bottom left", last_at=100.0, now=131.0)[0] == "flower"
    first = options[0][1]
    assert choose_home(options, [], avoid=(first[0] + 10, first[1] + 10))[0] == "sill"
    # everything covered: the least covered home
    everything = [(0.0, 0.0, SCREEN, 982.0)]
    assert choose_home(options, everything)[0] == "flower"


def test_a_full_screen_video_keeps_cards_off_its_bottom():
    options = homes(420, 120, (0.0, 0.0, SCREEN, 982.0), FLOWER)
    assert choose_home(options, blockers(things=[], fullscreen=(0.0, 0.0, SCREEN, 982.0)))[0] == "top"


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
