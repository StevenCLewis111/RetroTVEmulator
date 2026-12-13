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


def test_the_covers_grid_follows_the_lists_order(tmp_path):
    # owner 2026-12-12: "make the list of images next to the game list in the same order as the files in the list"
    import scrapers_page as SP
    from PIL import Image
    paths = {}
    for n, name in enumerate(("Zelda", "Adventure", "Mario", "Extra")):
        p = tmp_path / (name + ".png"); Image.new("RGB", (4, 4)).save(p); os.utime(p, (1000 + n, 1000 + n)); paths[name] = str(p)
    items = [("NES", "Adventure", "/r/A.nes"), ("NES", "Mario", "/r/sub/M.nes"), ("NES", "Zelda", "/r/Z.nes")]
    tree = [("folder", "/r/sub", "sub", [("item", items[1])], 1), ("item", items[0]), ("item", items[2])]
    flags = {items[0]: paths["Adventure"], items[1]: paths["Mario"], items[2]: paths["Zelda"]}
    order = [flags[it] for it in SP._items_in_order(tree, items)]
    got = [os.path.basename(p) for p, _t in SP.Viewer.pictures([str(tmp_path)], order)]
    assert got == ["Mario.png", "Adventure.png", "Zelda.png", "Extra.png"], "the list's order (a folder's games first, as the list shows them), then the rest"


def test_the_folder_chooser_adds_several_folders_on_done(tk_root, tmp_path):
    # owner 2026-12-12: "it has the add button and done button like adding media. you can add multiple folders at once by clicking add and going to another folder and clicking add then hit done. it adds them from done"
    import sheet, queue, theme as T, tkinter as tk
    a, b = tmp_path / "A", tmp_path / "B"; a.mkdir(); b.mkdir()
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    got = []
    br = sheet.choose_folders(Win(), "Which folder?", got.append, start=str(a))
    for _ in range(10): tk_root.update(); time.sleep(0.02)
    br.go_to(str(a)); br._gather_add(); br.go_to(str(b)); br._gather_add(); br._gather_add(); br._gather_add()
    br._gather_done()
    assert got == [[os.path.normpath(str(a)), os.path.normpath(str(b))]], "ADD again takes one back off; DONE answers every one kept"


def test_the_program_opens_it_as_a_menu_and_the_tray_as_a_window(tk_root):
    # owner 2026-12-12: "so in app button makes it a menu and tray button makes it a window. esc quits it but go ahead and add a close botton at the bottom right"
    import tkinter as tk, app_window as W
    top = tk.Toplevel(tk_root)
    try:
        w = W.AppWindow.__new__(W.AppWindow); w.root, w.menu_mode, w.fullscreen = top, False, False
        w._saved_geometry = lambda: "900x600+10+10"; w._remember_window = lambda force=False: None
        assert w.place_for("Scrapers:Games@menu=0,0,800,600") == "Scrapers:Games" and w.menu_mode
        assert top.overrideredirect()
        w.place_for("")
        assert not w.menu_mode and not top.overrideredirect(), "the tray: its own window again"
        src = open(W.__file__, encoding="utf-8").read()
        assert 'self.root.attributes("-topmost", True)' in src, "over the program's window (Windows keeps it on top; this test screen has no window manager to say so)"
        assert 'T.Button(foot, "CLOSE", self.close, kind="danger")' in src and 'root.bind("<Escape>", self._escape)' in src
    finally:
        top.destroy()


def test_the_part_rows_have_the_viewing_windows_border(viewer):
    # owner 2026-12-12: "put a matching border around the folder: source:, scrape all button rows ... that lines up with the left and right sides of the border below it"
    SP, v, root = viewer
    import theme as T
    body = next(iter(v.master.winfo_children()[i] for i in range(len(v.master.winfo_children())) if int(v.master.winfo_children()[i].cget("highlightthickness") or 0) == 1 and v.master.winfo_children()[i] is not v))
    assert body.cget("highlightbackground") == T.PALETTE["border"] == v.cget("highlightbackground")
    root.update()
    assert abs(body.winfo_rootx() - v.winfo_rootx()) <= 1 and abs(body.winfo_width() - v.winfo_width()) <= 2, "the same left and right sides"


def test_standing_covers_fit_one_more_column(viewer):
    # owner 2026-12-13 (a picture): "if you look in the middle image box, i shifted the images left enough to add another column of image"
    import tkinter as tk
    SP, v, root = viewer
    imgs = [tk.PhotoImage(width=90, height=120) for _ in range(12)]
    paths = ["/c/%d.png" % i for i in range(12)]
    v.paths, v._stamps, v._sel = paths, {}, None
    v._thumbs = {(p, None): im for p, im in zip(paths, imgs)}
    root.update()
    w = v.cv.winfo_width(); cell = SP.THUMB_PX + 8
    v._lay_out()
    lefts = sorted({round(x0) for x0, *_r in v._spots})
    assert len(lefts) == 1 + (w - 16 - 90) // cell and len(lefts) >= (w - 8) // cell, (w, lefts)
    assert 1 + (630 - 16 - 90) // cell == 5 and (630 - 8) // cell == 4, "an area 630 wide (the owner's picture) holds 5 standing covers, it held 4"
    assert lefts[0] == 8, "the first column is shifted left to the edge"
    assert max(x1 for _x0, _y0, x1, *_r in v._spots) <= w - 8, "the last column's covers stay inside the area"
