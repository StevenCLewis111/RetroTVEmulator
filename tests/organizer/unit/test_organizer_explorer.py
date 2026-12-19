"""The Organizer window's File Explorer: a copy of the program's File Explorer that looks and works the same (owner 2026-12-18)."""
import inspect
import json
import os
import time

import pygame
import pytest

import organizer_explorer as E

FRAME = (12, 12, 1256, 696)


@pytest.fixture(autouse=True)
def _screen():
    pygame.init()
    pygame.display.set_mode((1280, 720))
    yield


def _tree(tmp_path):
    # WARNING: the Organizer tests' own setup puts a home folder in tmp_path; each test picks inside its own folder.
    tmp_path = tmp_path / "pick"
    tmp_path.mkdir(exist_ok=True)
    for n in ("Movies", "TV Shows", "Kids"):
        (tmp_path / n).mkdir()
    (tmp_path / "Movies" / "Alien (1979).mkv").write_text("x")
    (tmp_path / "cover.png").write_text("x")
    (tmp_path / "notes.txt").write_text("x")
    return tmp_path


def _open(ex, path):
    ex.navigate(str(path))
    end = time.time() + 5
    while ex.reading and time.time() < end:
        time.sleep(0.01)
    ex.draw(pygame.Surface((1280, 720)), FRAME, (0, 0))


def _press(ex, key):
    rect = next(r for r, k in ex.button_rects() if k == key)
    ex.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center), rect.center)


def _row_pos(ex, i):
    p = ex._parts()
    return (p["right_x"] + 60, p["items_y"] + i * E.ROW_H + E.ROW_H // 2)


def test_a_folder_pick_lists_folders_only_and_hands_back_every_folder_added(tmp_path):
    got = []
    ex = E.Explorer("PICK THE FOLDER TO ORGANIZE", "folder", None, got.append)
    tmp_path = _tree(tmp_path)
    _open(ex, tmp_path)
    assert [i["name"] for i in ex.items] == ["Kids", "Movies", "TV Shows"], "folders only, as the program's folder pick"
    for i in (1, 2):
        pos = _row_pos(ex, i)
        ex.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos), pos)
        ex.handle(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=pos), pos)
        _press(ex, "add_sel")
    _press(ex, "done")
    assert got == [[str(tmp_path / "Movies"), str(tmp_path / "TV Shows")]] and not ex.open


def test_done_with_nothing_added_hands_back_the_open_folder_and_cancel_and_escape_hand_back_nothing(tmp_path):
    got = []
    ex = E.Explorer("ADD FOLDER", "folder", None, got.append)
    tmp_path = _tree(tmp_path)
    _open(ex, tmp_path)
    _press(ex, "done")
    ex2 = E.Explorer("ADD FOLDER", "folder", None, got.append)
    _open(ex2, tmp_path)
    _press(ex2, "cancel")
    ex3 = E.Explorer("ADD FOLDER", "folder", None, got.append)
    ex3.handle(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0), None)
    assert got == [[str(tmp_path)], [], []]


def test_remove_selected_takes_back_what_was_added(tmp_path):
    got = []
    ex = E.Explorer("ADD FOLDER", "folder", None, got.append)
    tmp_path = _tree(tmp_path)
    _open(ex, tmp_path)
    ex.sel = {0}; _press(ex, "add_sel")
    assert ex.checked == [str(tmp_path / "Kids")]
    _press(ex, "remove_sel")
    assert ex.checked == []


def test_a_file_pick_lists_its_kinds_and_hands_back_the_file_added(tmp_path):
    got = []
    ex = E.Explorer("WHICH PICTURE?", "file", {".png", "jpg"}, got.append)
    tmp_path = _tree(tmp_path)
    _open(ex, tmp_path)
    kinds = [(i["type"], os.path.basename(i["path"])) for i in ex.items]
    assert ("file", "cover.png") in kinds and ("file", "notes.txt") not in kinds
    ex.sel = {[os.path.basename(i["path"]) for i in ex.items].index("cover.png")}
    _press(ex, "add_sel")
    _press(ex, "done")
    assert got == [os.path.normpath(str(tmp_path / "cover.png"))]


def test_a_double_click_opens_a_folder_and_up_goes_back(tmp_path):
    ex = E.Explorer("ADD FOLDER", "folder", None, lambda r: None)
    tmp_path = _tree(tmp_path)
    _open(ex, tmp_path)
    pos = _row_pos(ex, 1)
    for _ in range(2):
        ex.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=pos), pos)
        ex.handle(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=pos), pos)
    assert ex.cwd == str(tmp_path / "Movies")
    up = ex._parts()["up"].center
    ex.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=up), up)
    assert ex.cwd == str(tmp_path)


def test_a_folder_that_cannot_be_read_goes_up_with_the_programs_banner(tmp_path):
    ex = E.Explorer("ADD FOLDER", "folder", None, lambda r: None)
    _open(ex, tmp_path / "gone" / "deeper")
    end = time.time() + 5
    while ex.cwd != str(tmp_path) and time.time() < end:
        time.sleep(0.01)
    assert ex.cwd == str(tmp_path) and ex.banner == "FOLDER NOT FOUND"


def test_saved_locations_are_the_programs_and_adding_one_changes_only_that_setting(tmp_path):
    tmp_path = _tree(tmp_path)
    cfg_path = tmp_path / "retro_config.json"
    cfg_path.write_text(json.dumps({"config": {"theme_ui_hue": 30, "fe_saved_locations": []}, "other": 1}))
    config = {"theme_ui_hue": 30, "fe_saved_locations": []}
    ex = E.Explorer("ADD FOLDER", "folder", None, lambda r: None, config, str(cfg_path))
    _open(ex, tmp_path)
    ex.sel = {1}
    add = ex._addloc_rect(ex._parts()["rp_x"], ex._parts()["rp_w"], ex._parts()["content_y"], ex._parts()["content_h"]).center
    ex.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=add), add)
    whole = json.loads(cfg_path.read_text())
    assert whole["config"]["fe_saved_locations"] == [os.path.normpath(str(tmp_path / "Movies"))]
    assert whole["config"]["theme_ui_hue"] == 30 and whole["other"] == 1
    ex.remove_saved_location(str(tmp_path / "Movies"))
    assert json.loads(cfg_path.read_text())["config"]["fe_saved_locations"] == []


def test_it_draws_like_the_programs_explorer(tmp_path):
    ex = E.Explorer("PICK THE FOLDER TO ORGANIZE", "folder", None, lambda r: None)
    tmp_path = _tree(tmp_path)
    _open(ex, tmp_path)
    s = pygame.Surface((1280, 720))
    ex.draw(s, FRAME, (400, 200))
    assert [k for _r, k in ex.button_rects()] == ["cancel", "remove_sel", "add_sel", "done"]
    assert E.BUTTON_LABELS == {"cancel": "CANCEL", "remove_sel": "REMOVE SELECTED", "add_sel": "ADD SELECTED", "done": "DONE"}
    import performance_governor as G
    assert (E.FOOTER_H, E.LEFT_W, E.ROW_H, E.TITLE_H) == (G.FE_FOOTER_H, G.FE_LEFT_W, G.FE_ROW_H, G.FILE_EXPLORER_TITLE_H)


def test_the_window_opens_this_explorer_not_windows_chooser():
    import organizer_window as W
    src = inspect.getsource(W)
    assert "SHBrowseForFolder" not in src and "GetOpenFileName" not in src
    assert 'organizer_explorer.Explorer(title, "folder", None, on_done' in src and 'organizer_explorer.Explorer(title, "file", exts, on_done' in src
    assert "explorer.handle(event, pos)" in src and "explorer.draw(design," in src
