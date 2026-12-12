"""Owner 2026-12-12: "the right image has too much spare room on both sides and does not need to adjust after we remove the massive gap on
both sides ... your not using folder icons i just gave you to make sure we are using anywhere ti shows a folder, video file, music file,
video/music backup or disc in drive and .txt (and all other files for now with .txt icon)"."""
import os, time
import pytest


@pytest.fixture(scope="module")
def viewer(tk_root):
    import tkinter as tk
    root = tk.Toplevel(tk_root)
    root.geometry("1385x753+0+0")
    import app_window as W, scrapers_page as SP
    w = W.AppWindow(root); w.show_page("Scrapers")
    for _ in range(20): root.update(); time.sleep(0.02)
    v = w.scrapers.viewer
    yield SP, v, root
    root.destroy()


def test_the_big_area_is_as_wide_as_a_cover_of_its_height(viewer):
    SP, v, root = viewer
    v._kind = "Videos"; v._fit_big(); root.update()
    h = max(60, v.winfo_height() - 2 * SP.BIG_GAP_PX)
    assert int(v.big_frame.cget("width")) == max(120, min(int(h * 0.72) + 8, int(v.winfo_width() * SP.BIG_SHARE)))
    v._fit_big("Music"); root.update()
    assert int(v.big_frame.cget("width")) > int(h * 0.72) + 8, "a CD cover is square, so wider than a standing box"


def test_the_big_area_does_not_grow_when_the_window_widens(viewer):
    SP, v, root = viewer
    v._kind = "Games"; v._fit_big(); root.update()
    before = int(v.big_frame.cget("width"))
    root.geometry("1585x753+0+0")
    for _ in range(10): root.update(); time.sleep(0.02)
    h = max(60, v.winfo_height() - 2 * SP.BIG_GAP_PX)
    assert int(v.big_frame.cget("width")) == int(h * 0.72) + 8, "it follows its height only; the left side takes the extra width"
    assert abs(int(v.big_frame.cget("width")) - before) < 40


def test_each_list_row_has_its_own_picture(viewer, tmp_path):
    viewer[1].__dict__.pop("_icon_kinds", None)
    SP, v, root = viewer
    for kind in ("folder", "file", "video", "music", "disc"):
        assert os.path.isfile(os.path.join(os.path.dirname(SP.__file__), "assets", kind + ".png")), kind
    v._kind = "Games"; assert v._item_icon_kind(("NES", "Zelda", "/roms/NES/Zelda.nes")) == "disc", "owner 2026-12-12: a game has the disc too"
    v._kind = "Music"; assert v._item_icon_kind(("CD", "Thriller", "/CDs/Thriller")) == "disc"
    v._kind = "Videos"
    movie = tmp_path / "Hook.mkv"; movie.write_bytes(b"x")
    backup = tmp_path / "Jaws"; (backup / "VIDEO_TS").mkdir(parents=True)
    assert v._item_icon_kind(("DVD", "Hook", str(movie))) == "video"
    assert v._item_icon_kind(("DVD", "Jaws", str(backup))) == "disc", "a DVD backup folder"
    assert v._item_icon_kind(("DVD", "Alien", str(tmp_path / "Alien.iso"))) == "disc", "a disc image"


def test_the_organize_tab_shows_a_dvd_backup_folder_as_a_disc(tmp_path):
    import organize_page as OP
    (tmp_path / "Jaws" / "VIDEO_TS").mkdir(parents=True); (tmp_path / "Plain").mkdir()
    assert OP._is_dvd_backup(str(tmp_path / "Jaws"))
    assert OP._is_dvd_backup(str(tmp_path / "Jaws" / "VIDEO_TS"))
    assert not OP._is_dvd_backup(str(tmp_path / "Plain"))
