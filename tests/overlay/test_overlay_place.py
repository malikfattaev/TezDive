"""Where the capsule, the cards and the countdown go, and which words stay in the capsule."""

import pytest

from tezdive.overlay.place import (
    blockers,
    choose_home,
    desktop_only,
    homes,
    label_place,
    menu_bar,
    newest_lines,
    ring,
)

SCREEN = 1512.0
NOTCH = (663.5, 848.5)  # a 14-inch MacBook Pro
VISIBLE = (0.0, 33.0, SCREEN, 880.0)  # under the menu bar, above the Dock


def test_the_capsule_sits_beside_the_camera_and_never_over_a_menu_or_a_status_item():
    bar = menu_bar(SCREEN, NOTCH, 300.0, 1250.0, words=True)
    assert bar.mode == "split"
    assert bar.left_room == pytest.approx(663.5 - 8 - 316) and bar.right_room == pytest.approx(1234 - 856.5)
    # Chrome's menus reach the camera: one piece on the right, words and all
    bar = menu_bar(SCREEN, NOTCH, 650.0, 1250.0, words=True)
    assert (bar.mode, bar.x) == ("right", 856.5) and bar.right_room >= 280
    # nobody is talking: the left side does not matter
    assert menu_bar(SCREEN, NOTCH, 650.0, 1100.0, words=False).mode == "split"
    # status items up to the camera on the right, menus short: one piece on the left
    bar = menu_bar(SCREEN, NOTCH, 200.0, 900.0, words=True)
    assert (bar.mode, bar.x) == ("left", 216.0)
    assert menu_bar(SCREEN, NOTCH, 650.0, 900.0, words=True).mode == "drop"


def test_it_drops_below_only_with_nothing_but_desktop_there_or_without_a_menu_bar():
    assert menu_bar(SCREEN, NOTCH, 300.0, 1250.0, words=True, desktop_under_camera=True).mode == "float"
    assert menu_bar(SCREEN, None, 300.0, 1250.0, words=True, menu_bar_shown=False).mode == "drop"
    under = (546.0, 33.0, 420.0, 110.0)
    assert desktop_only(under, [(0, 600, 800, 300)])
    assert not desktop_only(under, [(100, 40, 600, 500)])


def test_without_a_notch_it_is_one_piece_in_the_middle_of_the_free_gap():
    bar = menu_bar(1440.0, None, 400.0, 1100.0, words=True)
    assert bar.mode == "middle" and bar.x == pytest.approx((416 + 1084) / 2) and bar.right_room == pytest.approx(668)
    assert menu_bar(1440.0, None, 900.0, 1000.0, words=True).mode == "drop"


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


def test_the_newest_words_stay_and_the_newest_word_is_always_there():
    words = [f"w{i}" for i in range(100)]
    dropped, lines = newest_lines(words, lambda a, b, cut: b - a + cut <= 8)
    assert len(lines) == 3 and lines[0][0] == dropped and lines[-1][1] == 100
    assert 100 - dropped == 23  # "… " takes room on the first line
    assert newest_lines(words[:10], lambda a, b, cut: b - a <= 8) == (0, [(0, 8), (8, 10)])
    assert newest_lines(["long"], lambda a, b, cut: False) == (0, [(0, 1)])
    assert newest_lines(words, lambda a, b, cut: b - a + cut <= 8, most=1) == (93, [(93, 100)])
