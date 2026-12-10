"""the window's size and place, and the file list's column widths, start sensible and are remembered"""
import types
import config as C
import app_window as W
import organize_page as OP


def _win(screen=(1920, 1080)):
    w = types.SimpleNamespace(START_SIZE=W.AppWindow.START_SIZE)
    w.root = types.SimpleNamespace(winfo_screenwidth=lambda: screen[0], winfo_screenheight=lambda: screen[1])
    return w


def test_first_time_it_opens_at_the_starting_size(isolated):
    assert W.AppWindow._saved_geometry(_win()) == "1270x760"


def test_it_comes_back_where_and_how_big_you_left_it(isolated):
    C.set("ui.window", "1400x900+120+60")
    assert W.AppWindow._saved_geometry(_win()) == "1400x900+120+60"


def test_a_place_that_is_off_the_screen_now_keeps_only_the_size(isolated):
    C.set("ui.window", "1400x900+3000+60")                   # the second monitor is gone
    assert W.AppWindow._saved_geometry(_win()) == "1400x900"
    C.set("ui.window", "5000x4000+0+0")                      # bigger than this screen
    assert W.AppWindow._saved_geometry(_win()) == "1920x1080+0+0"


def test_nonsense_falls_back_and_never_smaller_than_the_minimum(isolated):
    C.set("ui.window", "garbage")
    assert W.AppWindow._saved_geometry(_win()) == "1270x760"
    C.set("ui.window", "100x100+10+10")
    g = W.AppWindow._saved_geometry(_win()); assert g.startswith(f"{W.MIN_SIZE[0]}x{W.MIN_SIZE[1]}")


def test_starting_column_widths_are_the_ones_chosen():
    assert OP.NAME_WIDTH == 330
    assert [c[2] for c in OP.COLS] == [163, 96, 105, 65, 76, 92, 156, 107]
