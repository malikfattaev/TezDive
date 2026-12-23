"""Where the capsule, the cards and the countdown go, and which words stay in the capsule."""


from tezdive.overlay.place import (
    blockers,
    choose_home,
    homes,
    label_place,
    ring,
)

SCREEN = 1512.0
VISIBLE = (0.0, 33.0, SCREEN, 880.0)  # under the menu bar, above the Dock


def test_cards_go_to_the_sill_first_and_keep_off_tezdives_things_the_mouse_and_faces():
    options = homes(420, 120, VISIBLE, 33.0)
    assert [n for n, _ in options] == ["sill", "top", "bottom right", "bottom left", "top right", "top left"]
    sill = options[0][1]
    assert sill == (546.0, 33 + 880 - 16 - 120, 420, 120)
    assert choose_home(options, [])[0] == "sill"
    scoreboard = (700.0, 820.0, 120.0, 40.0)  # a canvas widget at the bottom centre
    assert choose_home(options, blockers(things=[scoreboard]))[0] == "top"
    mouse = blockers(things=[], mouse=(1300.0, 830.0))
    assert choose_home(options, mouse + blockers(things=[scoreboard]))[0] == "top"
    face = blockers(things=[], faces=[(650.0, 200.0, 200.0, 200.0)])  # name tags go 60 above
    assert choose_home(options, face + blockers(things=[scoreboard]))[0] == "bottom right"


def test_the_top_home_is_under_the_front_windows_tab_bar_when_the_card_lies_across_it():
    window = (0.0, 33.0, SCREEN, 900.0)
    top = dict(homes(420, 120, VISIBLE, 33.0, window=window, bars=[74.0, 115.0]))["top"]
    assert top[1] == 125.0
    narrow = (600.0, 40.0, 300.0, 600.0)
    assert dict(homes(420, 120, VISIBLE, 33.0, window=narrow, bars=[90.0]))["top"][1] == 43.0


def test_the_home_is_sticky_for_30_s_and_a_card_with_buttons_never_goes_under_the_pointer():
    options = homes(420, 120, VISIBLE, 33.0)
    assert choose_home(options, [], last="bottom left", last_at=100.0, now=120.0)[0] == "bottom left"
    assert choose_home(options, [], last="bottom left", last_at=100.0, now=131.0)[0] == "sill"
    sill = options[0][1]
    assert choose_home(options, [], avoid=(sill[0] + 10, sill[1] + 10))[0] == "top"
    # everything covered: the least covered home
    everything = [(0.0, 0.0, SCREEN, 982.0)]
    assert choose_home(options, everything)[0] == "sill"


def test_a_full_screen_video_keeps_cards_off_its_bottom():
    options = homes(420, 120, (0.0, 0.0, SCREEN, 982.0), 0.0)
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
