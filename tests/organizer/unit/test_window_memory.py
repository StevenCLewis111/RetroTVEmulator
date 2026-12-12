"""the window's size and place, and the file list's column widths, start sensible and are remembered"""
import types
import config as C
import app_window as W
import organize_page as OP


def _win(screen=(1920, 1080)):
    w = types.SimpleNamespace()
    w.root = types.SimpleNamespace(winfo_screenwidth=lambda: screen[0], winfo_screenheight=lambda: screen[1])
    w._locked_size = lambda: W.AppWindow._locked_size(w)
    return w


def test_first_time_it_opens_at_the_programs_size_in_the_middle(isolated):
    # owner 2026-12-12: "make the windowed version of the organizer to work the same way my app does. share/pipeline the locked size, how it full screens"
    assert W.AppWindow._saved_geometry(_win()) == "1280x720+320+180", "the Retro TV Emulator's own window size (window_shape)"
    assert W.AppWindow._saved_geometry(_win((1280, 1024))).startswith("1024x768"), "a 4:3 screen: the program's 4:3 size"


def test_it_comes_back_where_you_left_it_at_the_locked_size(isolated):
    C.set("ui.window", "1400x900+120+60")
    assert W.AppWindow._saved_geometry(_win()) == "1280x720+120+60", "its size is locked; only the place is kept"


def test_a_place_that_is_off_the_screen_now_goes_to_the_middle(isolated):
    C.set("ui.window", "1400x900+3000+60")                   # the second monitor is gone
    assert W.AppWindow._saved_geometry(_win()) == "1280x720+320+180"


def test_nonsense_falls_back_to_the_middle(isolated):
    C.set("ui.window", "garbage")
    assert W.AppWindow._saved_geometry(_win()) == "1280x720+320+180"


def test_esc_brings_full_screen_back_to_the_window_and_closes_otherwise():
    # owner 2026-12-12: "esc button can just bring it to windowed version, it dont need the esc plus enter or a popup"
    did = []
    w = types.SimpleNamespace(fullscreen=True, go_fullscreen=lambda on: did.append(("full", on)), close=lambda: did.append("close"))
    W.AppWindow._escape(w); w.fullscreen = False; W.AppWindow._escape(w)
    assert did == [("full", False), "close"]


def test_starting_column_widths_are_the_ones_chosen():
    assert OP.NAME_WIDTH == 330
    assert [c[2] for c in OP.COLS] == [163, 96, 105, 65, 76, 92, 156, 107]
