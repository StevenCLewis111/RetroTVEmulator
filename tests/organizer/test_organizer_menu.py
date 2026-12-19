"""The Organizer as one of the program's menus (organizer_menu.py, organizer_organize.py, organizer_scrapers.py): drawn with pygame,
mouse driven, its work on threads taken in by tick(). Owner 2026-12-14: "i would like the organizer finally properly merged into our
project with no leftovers or sign it use to be its own app. and work as it should like very other menu. (it is mouse only bc its more
like a file explorer)"."""
import io, json, os, queue, time
import pytest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
pygame = pytest.importorskip("pygame")

from tools import rename_like as R

REGION = (0, 0, 1036, 680)


# ---------------------------------------------------------------- the names (no menu)
@pytest.mark.parametrize("name, want", [
    ("aarm_101_the_switch.avi", (1, [1])), ("Show.S02E05.720p.mkv", (2, [5])), ("show s1e3.mp4", (1, [3])),
    ("Show 3x07 Title.avi", (3, [7])), ("Show S01E01E02.mkv", (1, [1, 2])), ("Show Season 2 Episode 4.mkv", (2, [4])),
    ("Movie 1080p.mkv", None), ("Movie (2001).mkv", None), ("Clip 720.mp4", None)])
def test_season_and_episode_from_any_name(name, want):
    assert R.code_of(name) == want


def test_the_rest_follow_your_pattern():
    p = R.pattern_of("aarm_101_the_switch.avi", "Aaahh!!! Real Monsters S01E01 - The Switch.avi")
    assert R.rename_like(p, "aarm_102_monsters_hide.avi", "Monsters Hide") == "Aaahh!!! Real Monsters S01E02 - Monsters Hide.avi"
    assert R.rename_like(p, "aarm_103_x.avi") == "Aaahh!!! Real Monsters S01E03.avi"
    q = R.pattern_of("rm 101.avi", "Real Monsters S01E01.avi")
    assert R.rename_like(q, "rm 214.mkv") == "Real Monsters S02E14.mkv"


def test_season_folder_follows_each_episode():
    p = R.pattern_of(os.path.join("in", "aarm_101.avi"), os.path.join("TV", "RM", "RM Season 1", "RM S01E01.avi"))
    assert R.rename_like(p, os.path.join("in", "aarm_203.avi")) == os.path.join("TV", "RM", "RM Season 2", "RM S02E03.avi")


def test_no_code_in_your_new_name_means_no_offer():
    assert R.pattern_of("aarm_101.avi", "The Switch.avi") is None


def test_folders_left_empty_are_removed_but_yours_stay(isolated, tmp_path):
    from tools import tidy
    root = tmp_path / "Cartoons"
    (root / "Old Show" / "Season 1").mkdir(parents=True); (root / "Old Show" / "Season 1" / "Thumbs.db").write_bytes(b"x")
    (root / "Old Show" / "desktop.ini").write_text("x"); (root / "Old Show" / "poster.jpg").write_bytes(b"x")
    (root / "Keep Me").mkdir(); (root / "Has Video").mkdir(); (root / "Has Video" / "a.mkv").write_bytes(b"x")
    binned = []
    gone = tidy.empty_folders_out(str(root), keep=[str(root / "Keep Me")], junk_to=lambda p: (binned.append(os.path.basename(p)), os.remove(p)))
    assert not (root / "Old Show").exists() and (root / "Keep Me").exists() and (root / "Has Video" / "a.mkv").exists()
    assert binned == ["poster.jpg"] and len(gone) == 2


def test_names_sort_like_file_explorer():
    import organizer_organize as OO
    names = ["Episode 10", "Episode 2", "Episode 1", "episode 11", "Episode 20"]
    assert sorted(names, key=OO.natural) == ["Episode 1", "Episode 2", "Episode 10", "episode 11", "Episode 20"]


def test_season_folder_choices_still_name_folders():
    import steps
    q = next(x for x in steps.QUESTIONS["sort"] if x[1] == "media.season_folders")
    assert [v for v, _t in q[3]] == ["show", "plain", "padded", "short"]


def test_a_song_is_artist_song_or_artist_album_song_with_no_number(isolated):
    # owner 2026-12-14: "the song options are only two and lose the number. artist - song or artist - album - song"
    import steps, config as C
    from tools import tidy
    q = next(x for x in steps.QUESTIONS["rename"] if x[1] == "media.music_name")
    assert q[3] == (("artist_song", "Artist - Song"), ("artist_album_song", "Artist - Album - Song"))
    assert not any(x[1] == "media.track_numbers" for x in steps.QUESTIONS["rename"]), "no track number question"
    s = {"track": 3}
    assert tidy._song_name(s, "Blur", "Parklife", "Girls", "album") == "Blur - Girls", "the default: Artist - Song, no number"
    C.set("media.music_name", "artist_album_song")
    assert tidy._song_name(s, "Blur", "Parklife", "Girls", "album") == "Blur - Parklife - Girls"
    assert tidy._song_name(s, "Blur", "Singles", "Girls", "album") == "Blur - Girls"


# ---------------------------------------------------------------- the menu itself
@pytest.fixture
def menu(isolated, monkeypatch):
    pygame.init()
    pygame.display.set_mode((1036, 680))
    import organizer_menu as M
    picks = {}
    M._menu.update(open=True, tab="Organize", pages={}, popup=None, focus=None, drag=None, q=queue.Queue(), waiting=[],
                   db=None, pointer=(0, 0), hooks={}, last_click=None)
    closed = []
    M.set_hooks(pick_folder=lambda title, done: picks.setdefault("folder", []).append((title, done)),
                pick_file=lambda title, exts, done: picks.setdefault("file", []).append((title, exts, done)),
                wheel_frames=lambda h, c: [], closed=lambda: closed.append(True))
    M.picks, M.closed_calls = picks, closed
    yield M
    M._menu.update(open=False, pages={}, popup=None, focus=None, drag=None, waiting=[])


def frame(M):
    s = pygame.Surface((1036, 680), pygame.SRCALPHA)
    M.tick()
    M.render(s, REGION)
    return s


def settle(M, page, wait=15):
    """runs the work the page's threads hand back until nothing is left to do"""
    end = time.time() + wait
    while time.time() < end:
        M.tick()
        busy = getattr(page, "running", False) or getattr(page, "_refreshing", False) or getattr(page, "busy", False)
        if not busy and M._menu["q"].empty():
            time.sleep(0.05); M.tick()
            if M._menu["q"].empty():
                return
        time.sleep(0.02)


def shown(M, label):
    """(enabled, active) of the button drawn with this label last frame"""
    return next((e, a) for t, _r, e, a in M._menu["shown"] if t == label)


def click(M, pos, double=False, mods=0, button=1):
    M.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=button, pos=pos), pos)
    M.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=button, pos=pos), pos)


def press_label(M, label):
    rect = next(r for t, r, e, _a in M._menu["shown"] if t == label and e)
    click(M, rect.center)


@pytest.fixture
def organize(menu, isolated, tmp_path):
    M = menu
    import config as C
    folder = isolated / "Videos" / "Cartoons"; (folder / "Real Monsters").mkdir(parents=True)
    C.set("tools.allowed_folders", [str(isolated / "Videos")])
    for n in ("aarm_101_the_switch.avi", "aarm_102_x.avi", "aarm_103_y.avi", "notes.txt"):
        (folder / "Real Monsters" / n).write_bytes(b"x" * 10)
    pg = M._page("Organize")
    pg.del_box.set(str(isolated / "Videos" / "Delete"))
    pg.open_folder(str(folder))
    frame(M)
    return M, pg, folder


def vals(pg, path):
    import organizer_organize as OO
    return dict(zip([c[0] for c in OO.COLS], pg._values(str(path), os.path.isdir(str(path)))))


def open_row(pg, path):
    pg.nodes[str(path)]["open"] = True
    pg._rows_again()


def test_the_menu_is_drawn_by_the_program_and_has_its_two_tabs(menu):
    M = menu
    frame(M)
    labels = [t for t, *_ in M._menu["shown"]]
    assert labels[:2] == ["ORGANIZE", "SCRAPERS"] and "CLOSE" in labels
    import organizer_menu, inspect
    src = inspect.getsource(organizer_menu)
    assert "tkinter" not in src and "Toplevel" not in src, "no window of its own"


def test_close_and_esc_go_back_to_the_menu_it_came_from(menu):
    M = menu
    frame(M)
    press_label(M, "CLOSE")
    assert not M.is_open() and M.closed_calls == [True]
    M._menu["open"] = True
    M.sheet("A NOTE", "words")
    M.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0, unicode=""), None)
    assert M.is_open() and M._menu["popup"] is None, "ESC closes a sub menu first"
    M.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0, unicode=""), None)
    assert not M.is_open() and M.closed_calls == [True, True]


def test_everything_in_the_folder_shows_with_its_details(organize):
    M, pg, folder = organize
    show = folder / "Real Monsters"
    v = vals(pg, show)
    assert v["type"] == "Folder" and "4 items" in v["note"]
    open_row(pg, show)
    names = [os.path.basename(p) for p, _d in pg.rows]
    assert names == ["Real Monsters", "aarm_101_the_switch.avi", "aarm_102_x.avi", "aarm_103_y.avi", "notes.txt"]
    v = vals(pg, show / "aarm_101_the_switch.avi")
    assert v["type"] == "AVI video" and v["size"].endswith("KB")


def test_rename_one_then_the_rest_and_start_without_asking(organize):
    M, pg, folder = organize
    import jobs
    show = folder / "Real Monsters"; first = str(show / "aarm_101_the_switch.avi")
    open_row(pg, show)
    pg._set_typed(first, "Aaahh!!! Real Monsters S01E01 - The Switch")
    assert os.path.basename(pg.changes[os.path.normcase(first)]) == "Aaahh!!! Real Monsters S01E01 - The Switch.avi"
    sh = M._menu["popup"]
    assert sh["title"] == "RENAME THE OTHERS THE SAME WAY?"
    assert ("aarm_103_y.avi", "Aaahh!!! Real Monsters S01E03.avi") in sh["pairs"], "each fixed name whole under its file"
    frame(M); press_label(M, next(t for t, *_ in M._menu["shown"] if t.startswith("THIS FOLDER")))
    assert os.path.basename(pg.changes[os.path.normcase(str(show / "aarm_103_y.avi"))]) == "Aaahh!!! Real Monsters S01E03.avi"
    pg.set_change(str(show / "notes.txt"), pg._delete_path(str(show / "notes.txt")))
    assert vals(pg, show / "notes.txt")["will"] == "-> Delete folder"
    pg.do_it(); job = pg.job; jobs.wait(job, 60)
    settle(M, pg)
    assert sorted(os.listdir(show)) == ["Aaahh!!! Real Monsters S01E01 - The Switch.avi", "Aaahh!!! Real Monsters S01E02.avi", "Aaahh!!! Real Monsters S01E03.avi"]
    assert not pg.changes and pg.job is None
    assert os.path.exists(folder.parent / "Delete" / "Cartoons" / "Real Monsters" / "notes.txt")
    assert M._menu["popup"]["title"] == "FINISHED"


def test_clean_up_files_are_not_counted_as_rename_or_move(organize):
    M, pg, folder = organize
    notes = str(folder / "Real Monsters" / "notes.txt")
    pg._got_plan({"items": [{"src": notes, "kind": "junk", "label": "text file", "cleanup": True}], "unknown": []}, None)
    assert pg.status.startswith("0 rename or move suggestions, 1 to clean up"), pg.status


def test_starts_bar_begins_at_one_percent_and_never_goes_back(organize, monkeypatch):
    M, pg, folder = organize
    seen = []
    real = pg._say
    monkeypatch.setattr(pg, "_say", lambda text, pct=None: (seen.append(pct), real(text, pct)))
    pg.start_conv, pg.start_bar, pg.n_items = 3, 1.0, 100
    class J: status, message, percent, overall, active = "running", "moving a.avi", 14.0, None, []
    pg.job = J(); pg._progress()
    J.message = "converting b.avi · 1 of 3"; pg._progress()
    J.overall = 40.0; pg._progress()
    J.overall = 30.0; pg._progress()
    pg.job = None
    assert seen == [1.0, 1.0, 40.0, 40.0], seen


def test_a_folder_rename_carries_its_files(organize):
    M, pg, folder = organize
    import jobs, config as C
    from tools import tidy
    show = str(folder / "Real Monsters")
    pg._set_typed(show, "Aaahh!!! Real Monsters")
    assert pg.dest_of(os.path.join(show, "notes.txt"))[0] == os.path.join(str(folder), "Aaahh!!! Real Monsters", "notes.txt")
    p = pg.build()
    assert len(p["items"]) == 1 and p["items"][0]["kind"] == "dir"
    C.set("tools.allowed_folders", [str(folder.parent)])
    j = jobs.submit("t", lambda job: tidy.run(p, job), kind="tidy"); jobs.wait(j, 30)
    assert sorted(os.listdir(folder / "Aaahh!!! Real Monsters")) == ["aarm_101_the_switch.avi", "aarm_102_x.avi", "aarm_103_y.avi", "notes.txt"]


def test_start_says_why_when_there_is_nothing_to_do(organize):
    M, pg, folder = organize
    pg.do_it()
    assert "column is empty" in pg.status and pg.job is None
    pg.busy = True; pg.do_it(); assert "waits for the suggestions" in pg.status; pg.busy = False


def test_right_click_leave_alone_and_back(organize):
    M, pg, folder = organize
    from tools import tidy
    show = str(folder / "Real Monsters")
    pg.changes[os.path.normcase(os.path.normpath(os.path.join(show, "aarm_101_the_switch.avi")))] = "x"
    pg._leave_alone([show], True)
    assert tidy.kept_by_you(os.path.join(show, "aarm_102_x.avi")) and not pg.changes
    pg._leave_alone([show], False)
    assert not tidy.kept_by_you(os.path.join(show, "aarm_102_x.avi"))


def test_the_right_click_menu_opens_on_a_row_and_runs_its_item(organize):
    M, pg, folder = organize
    show = folder / "Real Monsters"; open_row(pg, show); frame(M)
    f = str(show / "aarm_102_x.avi")
    rect = next(r for r, p in pg._row_rects if p == f)
    click(M, rect.center, button=3)
    assert pg.ctx and [t for t, _a in pg.ctx["items"]][:3] == ["RENAME / MOVE...", "SEND TO THE DELETE FOLDER", "KEEP AS IT IS"]
    frame(M)
    r = next(r for r, a, lvl, _c in pg.ctx["rects"] if lvl == 0 and a is not None and not isinstance(a, list) and r.y == pg.ctx["rects"][1][0].y)
    click(M, r.center)
    assert pg.ctx is None and pg.changes[os.path.normcase(f)].startswith(str(folder.parent / "Delete"))


def test_nothing_runs_until_a_step_is_on(organize):
    M, pg, folder = organize
    for k in ("rename", "convert", "sort", "cleanup"):
        pg._set_on(k, False)
    pg.suggest()
    assert "Nothing is switched on" in pg.status


def test_each_step_button_opens_its_own_questions(organize):
    M, pg, folder = organize
    import steps, config as C
    for step in steps.STEPS:
        pg._open_step(step)
        assert M._menu["popup"]["title"] == steps.TITLES[step].upper()
        M.close_sheet()
    pg._open_step("rename")
    sh = M._menu["popup"]
    do_it = sh["rows"][0]
    do_it[4](True)
    genre = next(r for r in sh["rows"] if r[0] == "choice" and r[1] == "Genre in the name?")
    genre[4](True)
    assert C.get("media.rename") is True and C.get("media.movie_genre_in_name") is True and genre[3]() is True
    M.close_sheet(); frame(M)
    assert shown(M, "RENAME: ON") == (True, True)


def test_convert_rows_show_what_they_become(organize):
    M, pg, folder = organize
    import organizer_organize as OO
    f = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    pg.plan[OO._n(f)] = {"src": f, "kind": "episode", "dest": f, "convert": "mp4", "height": 720}
    pg.steps["convert"] = True; pg._repaint()
    v = vals(pg, f)
    assert v["type"] == "AVI video" and v["type2"] == "MP4 video" and v["res2"] == "720p"
    assert v["will"].startswith("aarm_101_the_switch.mp4") and "converted from .avi" in v["will"]
    assert "1 to convert" in vals(pg, folder / "Real Monsters")["note"]


def test_drag_several_selected_rows_into_a_folder(organize):
    M, pg, folder = organize
    (folder / "Box").mkdir(); pg.reload()
    rm = folder / "Real Monsters"; open_row(pg, rm); frame(M)
    files = [str(rm / n) for n in ("aarm_101_the_switch.avi", "aarm_102_x.avi", "aarm_103_y.avi")]
    pg.sel = list(files)
    at = dict((p, r) for r, p in pg._row_rects)
    box = str(folder / "Box")
    start = (at[files[1]].x + 60, at[files[1]].centery)
    M.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=start), start)
    assert set(pg.sel) == set(files), "pressing one of several keeps them all"
    end = (at[box].x + 60, at[box].centery)
    M.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(0, 0), buttons=(1, 0, 0)), end)
    M.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=end), end)
    assert all(os.path.dirname(pg.changes[os.path.normcase(os.path.normpath(f))]) == box for f in files)


def test_click_the_name_changes_box_and_type(organize):
    M, pg, folder = organize
    rm = folder / "Real Monsters"; open_row(pg, rm); frame(M)
    f = str(rm / "aarm_101_the_switch.avi")
    rect = next(r for r, p in pg._row_rects if p == f)
    x = pg.layout["inner"].x + pg.layout["widths"][0] + 20
    click(M, (x, rect.centery))
    click(M, (x, rect.centery))
    assert pg.editing is not None and pg.editing[1].text == "aarm_101_the_switch.avi", "just the name, no location"
    box = pg.editing[1]
    box.set("")
    for ch in "Switch.avi":
        M.handle_event(pygame.event.Event(pygame.TEXTINPUT, text=ch), None)
    M.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN, mod=0, unicode="\r"), None)
    assert pg.editing is None and vals(pg, f)["will"] == "Switch.avi"


def test_tab_keeps_the_name_and_drops_to_the_next_file(organize):
    M, pg, folder = organize
    rm = folder / "Real Monsters"; open_row(pg, rm); frame(M)
    a, b = str(rm / "aarm_101_the_switch.avi"), str(rm / "aarm_102_x.avi")
    pg.edit(a); pg.editing[1].set("One.avi")
    M.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_TAB, mod=0, unicode="\t"), None)
    assert vals(pg, a)["will"] == "One.avi" and pg.editing and pg.editing[0] == b
    assert M._menu["popup"] is None, "Tab learns quietly: no question until you stop"


def test_typing_on_a_picked_row_starts_its_new_name_once(organize):
    M, pg, folder = organize
    rm = folder / "Real Monsters"; open_row(pg, rm)
    f = str(rm / "aarm_102_x.avi"); pg.sel, pg.focus = [f], f
    M.handle_event(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_q, mod=0, unicode="q"), None)
    M.handle_event(pygame.event.Event(pygame.TEXTINPUT, text="q"), None)
    assert pg.editing and pg.editing[1].text == "q", "the letter is typed once"


def test_convert_to_from_the_menu(organize):
    M, pg, folder = organize
    f = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    pg._convert_to([f], "mp4")
    v = vals(pg, f)
    assert v["type"] == "AVI video" and v["type2"] == "MP4 video" and v["will"].startswith("aarm_101_the_switch.mp4")
    assert pg.build()["items"][0]["convert"] == "mp4"
    assert M._menu["popup"]["title"] == "CONVERT THE OTHERS TOO?"


def test_clicking_a_heading_sorts_and_again_reverses(organize):
    M, pg, folder = organize
    for n, size in (("a.mkv", 30), ("b.mkv", 10), ("c.mkv", 20)):
        (folder / n).write_bytes(b"x" * size * 2048)
    pg.reload(); pg._heading_click("size")
    files = [os.path.basename(p) for p, _d in pg.rows if not pg.nodes[p]["dir"]]
    assert files == ["b.mkv", "c.mkv", "a.mkv"]
    pg._heading_click("size")
    assert [os.path.basename(p) for p, _d in pg.rows if not pg.nodes[p]["dir"]] == ["a.mkv", "c.mkv", "b.mkv"]
    assert os.path.basename(pg.rows[0][0]) == "Real Monsters", "folders stay first"


def test_dragging_a_divider_resizes_its_column_and_it_is_remembered(organize):
    M, pg, folder = organize
    import config as C
    frame(M)
    edge = pg.layout["edges"][1]
    y = pg.layout["inner"].y + 40
    M._menu["pointer"] = (edge, y)
    assert M.divider_pointer_wanted(), "the double arrow shows on a divider"
    was = pg.widths["will"]
    M.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(edge, y)), (edge, y))
    M.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=(edge + 50, y), rel=(50, 0), buttons=(1, 0, 0)), (edge + 50, y))
    M.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(edge + 50, y)), (edge + 50, y))
    assert pg.widths["will"] == was + 50 and C.get("organize.col_widths")["will"] == was + 50


def test_start_is_greyed_until_something_is_ready_and_scan_after_a_scan(organize):
    M, pg, folder = organize
    frame(M)
    assert shown(M, "START")[0] is False
    f = str(folder / "Real Monsters" / "aarm_102_x.avi")
    pg.set_change(f, os.path.join(os.path.dirname(f), "y.avi")); frame(M)
    assert shown(M, "START")[0] is True
    pg._got_plan({"items": [], "unknown": []}, None); frame(M)
    assert shown(M, "SCAN")[0] is False, "SCAN greys out after a scan"
    pg._set_choice("media.movie_genre_in_name", True); frame(M)
    assert shown(M, "SCAN")[0] is True, "until a choice changes"


def test_start_asks_proceed_when_files_will_be_converted(organize):
    M, pg, folder = organize
    f = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    pg._convert_to([f], "mp4"); M.close_sheet()
    pg.do_it()
    sh = M._menu["popup"]
    assert sh["title"] == "PROCEED?" and "deleted after the new copy is confirmed good" in sh["text"] and pg.job is None
    pg.keep_originals = True; M.close_sheet(); pg.do_it()
    assert "moved to the delete folder" in M._menu["popup"]["text"]


def test_while_it_runs_you_can_look_but_not_change(organize):
    M, pg, folder = organize
    class J: status, message, percent = "running", "x", 1.0
    pg.job = J()
    f = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    pg._to_delete([f])
    assert not pg.changes and "you can look around" in pg.status
    pg.job = None


def test_every_film_converting_at_once_shows_its_own_bar(organize):
    M, pg, folder = organize
    rm = folder / "Real Monsters"
    a, b = str(rm / "aarm_101_the_switch.avi"), str(rm / "aarm_102_x.avi")
    class J: status, message, percent, overall = "running", "converting x · 1 of 2", 10.0, 20.0
    J.active = [{"src": a, "pct": 30.0}, {"src": b, "pct": 60.0}]
    pg.job = J(); pg._progress()
    assert pg.nodes[str(rm)]["open"], "converting opens the folders down to the film"
    assert pg.run_pct[os.path.normcase(a)] == 30.0 and vals(pg, b)["will"] == "CONVERTING 60%"
    pg.job = None


def test_changes_not_started_come_back_after_a_close(organize):
    M, pg, folder = organize
    import organizer_organize as OO
    f = str(folder / "Real Monsters" / "aarm_102_x.avi")
    pg.set_change(f, os.path.join(os.path.dirname(f), "kept.avi"))
    pg.flush_draft()
    M._menu["pages"] = {}
    again = M._page("Organize")
    assert again.changes.get(OO._n(f)) == os.path.join(os.path.dirname(f), "kept.avi")
    assert "from last time" in M._menu["popup"]["text"]


def test_refresh_clears_everything(organize):
    M, pg, folder = organize
    f = str(folder / "Real Monsters" / "aarm_102_x.avi")
    pg.set_change(f, os.path.join(os.path.dirname(f), "y.avi"))
    pg.refresh_all()
    assert M._menu["popup"]["title"] == "REFRESH EVERYTHING?"
    frame(M); press_label(M, "YES, REFRESH")
    assert not pg.changes and not pg.root_dir and not pg.rows and not any(pg.steps.values())


def test_a_new_folder_is_made_from_its_sub_menu(organize):
    M, pg, folder = organize
    pg._new_folder()
    sh = M._menu["popup"]
    assert sh["title"] == "NEW FOLDER" and sh["box"].focused()
    sh["box"].set("Box Set")
    frame(M); press_label(M, "MAKE IT")
    assert (folder / "Box Set").is_dir() and str(folder / "Box Set") in pg.nodes


def test_open_and_the_delete_folder_use_the_programs_file_explorer(organize):
    M, pg, folder = organize
    other = folder.parent / "Other"; other.mkdir()
    pg._browse()
    title, done = M.picks["folder"][-1]
    done([str(other)])
    assert pg.root_dir == str(other) and pg.del_box.text == os.path.join(str(folder.parent), "Delete")


# ---------------------------------------------------------------- Scrapers
def _project(tmp_path, monkeypatch):
    (tmp_path / "assets").mkdir(exist_ok=True)
    (tmp_path / "retro_config.json").write_text(json.dumps({"config": {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    import found_media
    monkeypatch.setattr(found_media, "search_roots", lambda main_dir, player: ([], []))


def _look_in(monkeypatch, *roots):
    import found_media
    monkeypatch.setattr(found_media, "search_roots", lambda main_dir, player: ([str(r) for r in roots], []))


def scrapers(M, part="Games"):
    M._menu["tab"] = "Scrapers"
    pg = M._page("Scrapers")
    pg.show(part)
    settle(M, pg)
    frame(M)
    return pg


def test_a_game_not_found_has_a_red_change_and_can_be_scraped_by_a_name_typed(menu, tmp_path, monkeypatch):
    M = menu
    (tmp_path / "assets" / "roms" / "A2600").mkdir(parents=True)
    for n in ("Pitfall", "Adventure"):
        (tmp_path / "assets" / "roms" / "A2600" / (n + ".a26")).write_text("x")
    _project(tmp_path, monkeypatch)
    import cover_art
    monkeypatch.setattr(cover_art, "box_art_names", lambda main, console: ["Pitfall! (USA)"])
    monkeypatch.setattr(cover_art, "fetch_cover", lambda main, console, game, pick: False)
    pg = scrapers(M)
    pg.sc.scan_games(["A2600"], current=lambda c, g: None)
    pg._show_covers(); settle(M, pg); frame(M)
    changes = [(e, a) for t, _r, e, a in M._menu["shown"] if t == "CHANGE"]
    assert len(changes) == 2 and not any(pg.flags.values()), "a red CHANGE on each game with no cover"
    pg._select([g[1] for g in pg.items].index("Pitfall"))
    assert pg.name_box.text == "Pitfall" and pg.mode == "notfound"
    got = []
    real_give = pg.sc.give_game_cover
    monkeypatch.setattr(pg.sc, "give_game_cover", lambda console, game, name=None, **k: got.append((game, name)) or True)
    pg.name_box.set("Pitfall!")
    pg._scrape_named()
    assert pg.mode == "busy"
    settle(M, pg)
    assert got == [("Pitfall", "Pitfall! (USA)")]
    from PIL import Image
    pic = tmp_path / "mine.png"; Image.new("RGB", (40, 60), (200, 30, 30)).save(pic)
    monkeypatch.setattr(pg.sc, "give_game_cover", real_give)
    pg._change_cover([g[1] for g in pg.items].index("Adventure"))
    title, exts, done = M.picks["file"][-1]
    assert ".png" in exts
    done(str(pic)); settle(M, pg)
    cover = pg.sc.game_cover("A2600", "Adventure")
    assert cover and os.path.dirname(cover).endswith(os.path.join("boxart", "shared"))
    assert pg.flags.get(("A2600", "Adventure", str(tmp_path / "assets" / "roms" / "A2600" / "Adventure.a26")))


def test_videos_and_music_list_what_they_find_and_hide_hides_it_here_and_in_retro_tv(menu, tmp_path, monkeypatch):
    M = menu
    import ignored_media
    _project(tmp_path, monkeypatch)
    vids = tmp_path / "vids"
    for rel in ("Show/Season 1/Show S01E01.mp4", "Flubber (1997).mkv", "Old Movie/VIDEO_TS/VTS_01_1.VOB", "notes.txt", "Music/Album/01 Song.mp3"):
        (vids / rel).parent.mkdir(parents=True, exist_ok=True); (vids / rel).write_text("x")
    _look_in(monkeypatch, vids)
    pg = scrapers(M, "Videos")
    assert sorted(g[1] for g in pg.items) == ["Flubber (1997)", "Old Movie", "Show S01E01"]
    i = [g[1] for g in pg.items].index("Flubber (1997)"); pg._select(i); frame(M)
    assert shown(M, "HIDE")[0] and not shown(M, "UNHIDE")[0]
    pg._hide(); settle(M, pg)
    flubber = next(g for g in pg.items if g[1] == "Flubber (1997)")
    assert flubber in pg.hidden and "Flubber (1997)" not in [x[1] for x in pg.sc.video_items()]
    assert ignored_media.path_ignored(str(tmp_path / "assets"), str(vids / "Flubber (1997).mkv"))
    pg._select(pg.items.index(flubber)); frame(M)
    assert shown(M, "UNHIDE")[0], "UNHIDE is lit for a row hidden itself"
    pg._unhide(); settle(M, pg)
    assert flubber not in pg.hidden
    pg.show("Music"); settle(M, pg)
    assert [g[1] for g in pg.items] == ["Album"]


def test_one_console_and_the_arrows(menu, tmp_path, monkeypatch):
    M = menu
    from PIL import Image
    for console, game in (("NES", "Zelda.nes"), ("SNES", "Mario.sfc")):
        (tmp_path / "assets" / "roms" / console).mkdir(parents=True); (tmp_path / "assets" / "roms" / console / game).write_text("x")
        box = tmp_path / "assets" / "images" / "boxart" / console; box.mkdir(parents=True)
        Image.new("RGB", (60, 90), (10, 80, 120)).save(box / (os.path.splitext(game)[0] + ".png"))
    _project(tmp_path, monkeypatch)
    pg = scrapers(M)
    assert pg.consoles == ["NES", "SNES"] and pg.scope_one is None and shown(M, "ALL CONSOLES")[1]
    assert [g[1] for g in pg.items] == ["Zelda"] and len(pg.pictures) == 1, "the console shown: its games and its cover only"
    pg._step_console(1); settle(M, pg)
    assert pg.scope_one is None and [g[1] for g in pg.items] == ["Mario"], "the arrows change only what is shown"
    pg._pick_console(pg.console_i); settle(M, pg); frame(M)
    assert pg.scope_one == "SNES" and shown(M, "ONE CONSOLE")[1]
    pg._step_console(1); settle(M, pg)
    assert pg.scope_one == "SNES", "browsing keeps the one picked for SCRAPE ALL"


def test_scrape_one_shows_the_wheel_then_the_ones_found_to_pick_from(menu, tmp_path, monkeypatch):
    M = menu
    import cover_art
    from PIL import Image
    (tmp_path / "assets" / "roms" / "NES").mkdir(parents=True); (tmp_path / "assets" / "roms" / "NES" / "Zelda.nes").write_text("x")
    def png(c):
        out = io.BytesIO(); Image.new("RGB", (60, 90), c).save(out, "PNG"); return out.getvalue()
    monkeypatch.setattr(cover_art, "box_art_names", lambda main, console: ["Zelda II (USA)", "Zelda (Japan)", "Legend of Zelda, The (USA)"])
    monkeypatch.setattr(cover_art, "sure_match", lambda names, words: (None, []))
    monkeypatch.setattr(cover_art, "best_matches", lambda names, words: list(names))
    monkeypatch.setattr(cover_art, "box_art_bytes", lambda console, name: png((len(name) * 7 % 255, 30, 30)))
    _project(tmp_path, monkeypatch)
    pg = scrapers(M)
    pg._select([g[1] for g in pg.items].index("Zelda"))
    assert pg.mode == "nocover", "owner 2026-12-17: a game no scrape has looked for has No Cover Yet, not Not Found"
    pg._scrape_named(); assert pg.mode == "busy"
    settle(M, pg); frame(M)
    assert pg.mode == "choose" and len(pg.choices) == 3 and shown(M, "SELECT")[0]
    pg._step_choice(1); assert pg.choice_i == 1
    pg._select_choice(); settle(M, pg)
    assert os.path.isfile(pg.sc.game_cover("NES", "Zelda")) and pg.mode == "picture"


def test_add_folder_uses_the_programs_explorer_and_remove_folder_takes_off_a_main_folder(menu, tmp_path, monkeypatch):
    M = menu
    import media_folders
    from tools import scrapers as SC
    _project(tmp_path, monkeypatch)
    main = tmp_path / "main"; (main / "data").mkdir(parents=True)
    movies = tmp_path / "Movies" / "Kids"; movies.mkdir(parents=True); (movies / "Film.mkv").write_text("x")
    shows = tmp_path / "Shows"; shows.mkdir(); (shows / "Monk.mkv").write_text("x")
    monkeypatch.setattr(SC, "main_dir", lambda: str(main))
    pg = scrapers(M, "Videos")
    found = []
    monkeypatch.setattr(pg, "_find", lambda part: found.append(part))
    pg._add_folder()
    M.picks["folder"][-1][1]([str(tmp_path / "Movies"), str(shows)])
    want = [os.path.normpath(str(tmp_path / "Movies")), os.path.normpath(str(shows))]
    assert media_folders.folders(str(main), "DVD") == want and found == ["Videos"]
    pg.roots = SC.part_folders("Videos")
    pg.group_pick = want[1]
    assert pg._row_state()[2], "an added folder's own row lights REMOVE FOLDER"
    pg.group_pick = os.path.join(want[0], "Kids")
    assert not pg._row_state()[2]
    pg.group_pick = want[1]; pg._remove_folder()
    assert media_folders.folders(str(main), "DVD") == want[:1]


def test_the_list_draws_only_the_rows_in_sight_and_its_edge_is_dragged(menu, tmp_path, monkeypatch):
    M = menu
    import config as C
    (tmp_path / "assets" / "roms" / "NES").mkdir(parents=True)
    for i in range(80):
        (tmp_path / "assets" / "roms" / "NES" / ("Game %02d.nes" % i)).write_text("x")
    _project(tmp_path, monkeypatch)
    pg = scrapers(M)
    assert len(pg.items) == 80 and pg.layout["rows_shown"] < 80
    changes = [t for t, *_ in M._menu["shown"] if t == "CHANGE"]
    assert len(changes) <= pg.layout["rows_shown"], "only the rows in sight are drawn"
    grip = pg.layout["grip"]
    M._menu["pointer"] = grip.center
    assert M.divider_pointer_wanted()
    was = pg.list_w
    M.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=grip.center), grip.center)
    to = (grip.centerx + 40, grip.centery)
    M.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=to, rel=(40, 0), buttons=(1, 0, 0)), to)
    M.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=to), to)
    assert pg.list_w == was + 40 and C.get("scrapers.view_widths")["list"] == was + 40


def test_clear_cover_art_asks_first(menu, tmp_path, monkeypatch):
    M = menu
    _project(tmp_path, monkeypatch)
    pg = scrapers(M)
    cleared = []
    monkeypatch.setattr(pg.sc, "clear_game_covers", lambda: cleared.append(1) or 0)
    press_label(M, "CLEAR COVER ART")
    assert M._menu["popup"]["title"] == "ARE YOU SURE?" and not cleared
    frame(M); press_label(M, "YES"); settle(M, pg)
    assert cleared == [1]


def test_add_folder_and_scan_for_roms_sort_with_the_same_code():
    import inspect
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "modules", "game_deck.py"), encoding="utf-8").read()
    assert "_game_library.find_roms_by_console(" in src and "def _iter_matched_folders" not in src
    from tools import scrapers as SC
    assert "game_library.find_roms_by_console(" in inspect.getsource(SC.sort_folder)


def test_videos_and_captions_fold_series_like_the_file_explorer_and_share_one_list(menu, tmp_path, monkeypatch):
    # owner 2026-12-10: "captions should be pulling the same list as videos. and they should resemble the file explorer from organizer so that the series are not just a big open list of names"
    M = menu
    _project(tmp_path, monkeypatch)
    vids = tmp_path / "v"
    for rel in ["TV/Aladdin/Aladdin Season 1/Aladdin S01E01.mkv", "TV/Aladdin/Aladdin Season 1/Aladdin S01E02.mkv", "TV/Aladdin/Aladdin Season 2/Aladdin S02E01.mkv",
                "TV/Aladdin/Aladdin Season 10/Aladdin S10E01.mkv", "Flubber (1997).mkv", "Hook (1991).mkv"]:
        (vids / rel).parent.mkdir(parents=True, exist_ok=True); (vids / rel).write_text("x")
    _look_in(monkeypatch, vids)
    pg = scrapers(M, "Videos")
    assert [r[0] for r in pg.rows] == ["group", "item", "item"], "a folder is closed until it is opened"
    area = pg.layout["rows_area"]
    click(M, (area.x + 20, area.y + M.ROW_PX // 2))
    assert [r[0] for r in pg.rows] == ["group", "group", "item", "item"], "opened: what is in it"
    pg._select(next(i for i, g in enumerate(pg.items) if g[1] == "Aladdin S02E01"))
    assert pg.picked()[1] == "Aladdin S02E01" and str(vids / "TV" / "Aladdin" / "Aladdin Season 2") in pg.open_folders, "a pick opens its folders"
    pg.show("Captions"); settle(M, pg); frame(M)
    assert sorted(g[1] for g in pg.items) == sorted(g[1] for g in pg.sc.video_items())
    assert not [t for t, *_ in M._menu["shown"] if t == "CHANGE"], "no cover buttons for captions"
    assert "HIDE" not in [t for t, *_ in M._menu["shown"]], "Captions is the Videos list: no HIDE of its own"


def test_a_flat_folder_stays_one_list_and_games_and_cds_show_their_folders(isolated):
    from tools import scrapers as S
    flat = [("NES", "Zelda", "/roms/NES/Zelda.nes"), ("NES", "Metroid", "/roms/NES/Metroid.nes")]
    assert S.folder_tree(flat) == [("item", flat[1]), ("item", flat[0])]
    nested = flat + [("NES", "Mario Hack", "/roms/NES/Hacks/Mario Hack.nes")]
    tree = S.folder_tree(nested)
    assert [r[0] for r in tree] == ["folder", "item", "item"] and tree[0][2] == "Hacks" and tree[0][4] == 1


def test_the_drive_walk_leaves_out_windows_and_the_programs(isolated, tmp_path):
    from tools import scrapers as S
    for rel in ("Windows/System32/clip.mp4", "Program Files/App/intro.mp4", "Users/me/AppData/Local/x.mp4", "Users/me/Videos/Hook (1991).mkv",
                "ProgramData/a.mp4", "$Recycle.Bin/b.mp4", "Music/Windows/Album/01.mp3", "Music/Album/01.mp3"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True); (tmp_path / rel).write_text("x")
    assert [os.path.basename(p) for p in S.find_videos(roots=[str(tmp_path)])] == ["Hook (1991).mkv"]
    assert [os.path.basename(p) for p in S.find_cds(roots=[str(tmp_path)])] == ["Album"]


def test_while_the_tray_carries_out_a_run_start_is_grey_and_says_why(organize, monkeypatch):
    M, pg, folder = organize
    import engine
    show = folder / "Real Monsters"; first = str(show / "aarm_101_the_switch.avi")
    open_row(pg, show)
    pg.set_change(first, str(show / "RM S01E01.avi"))
    monkeypatch.setattr(engine, "run_held_elsewhere", lambda: 4242)
    pg._tray_seen = (False, -1e9)
    assert not pg._start_on()
    frame(M)                                              # the page draws the tray's line in place of its status
    pg.do_it(); assert pg.job is None
    monkeypatch.setattr(engine, "run_held_elsewhere", lambda: 0)
    pg._tray_seen = (True, -1e9)
    assert pg._start_on()


def test_videos_about_shows_tmdbs_logo_and_notice(menu, tmp_path, monkeypatch):
    """owner 2026-12-18: "just add an about button to that page that shows just their stuff required" (TMDB's logo and notice)."""
    M = menu
    import organizer_scrapers as OS
    sc = scrapers(M, "Videos")
    frame(M)
    logo = tmp_path / "tmdb_logo.png"
    import pygame
    pygame.image.save(pygame.Surface((300, 60)), str(logo))
    monkeypatch.setattr(OS, "tmdb_logo_path", lambda: str(logo))
    press_label(M, "ABOUT")
    sh = M._menu["popup"]
    assert sh["title"] == "ABOUT TMDB" and sh["image"] == str(logo)
    assert sh["text"] == "This program uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB."
    frame(M)
    shipped = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "images", "credits", "tmdb_logo.png")
    assert os.path.isfile(shipped), "TMDB's own logo ships with the app"


def test_the_scrapers_bar_is_always_there_and_captions_have_a_key_box():
    # owner 2026-12-18 (send_logs47): "the scraper page load bar being stalled at 0"; the Captions scrape had ended at once: "NO SUBDL KEY"
    import inspect, organizer_scrapers as S
    src = inspect.getsource(S)
    assert "M.load_bar(s, (body.x, y, body.w, 10), (self.fraction if self.fraction is not None else M.SWEEP) if self.running and not choosing else 0)" in src
    assert '("KEY", self._subdl_key, "button", not self.running)' in src
    assert 'self._key_sheet("SUBDL", "SUBDL_API_KEY",' in src and 'self._key_sheet("TMDB", "TMDB_API_KEY",' in src


def _one_game_picked(M, tmp_path, monkeypatch):
    (tmp_path / "assets" / "roms" / "A2600").mkdir(parents=True)
    (tmp_path / "assets" / "roms" / "A2600" / "Pitfall.a26").write_text("x")
    _project(tmp_path, monkeypatch)
    import cover_art
    monkeypatch.setattr(cover_art, "box_art_names", lambda main, console: ["Pitfall! (USA)"])
    monkeypatch.setattr(cover_art, "fetch_cover", lambda main, console, game, pick: False)
    pg = scrapers(M)
    pg.sc.scan_games(["A2600"], current=lambda c, g: None)
    pg._show_covers(); settle(M, pg); frame(M)
    pg._select(0)
    pg.name_box.set("Pitfall!")
    return pg


def test_while_a_titles_picture_choices_load_the_wheel_spins_in_the_picture_box_and_the_bar_stays_away(menu, tmp_path, monkeypatch):
    # owner 2026-12-18: "the buffer happened in the load bar instead of the buffer wheel in the far right image area"; "wheel is for buffering image choices ... just video buffering in the right box"
    import threading
    M = menu
    pg = _one_game_picked(M, tmp_path, monkeypatch)
    go = threading.Event()
    monkeypatch.setattr(pg.sc, "scrape_choices", lambda item, words, sources, stop: go.wait(10) and ("none", []))
    wheels, bars = [], []
    M.set_hooks(wheel_frames=lambda h, c: wheels.append(h) or [pygame.Surface((h, h))])
    real_bar = M.load_bar
    monkeypatch.setattr(M, "load_bar", lambda *a: bars.append(a) or real_bar(*a))
    pg._scrape_named()
    assert pg.mode == "busy" and pg.running and pg.loading_choices
    frame(M)
    assert wheels, "the wheel spins in the picture box"
    assert bars and all(b[2] == 0 for b in bars), "the load bar stays, empty, while the choices load"
    go.set(); settle(M, pg)
    assert not pg.loading_choices and pg.mode == "notfound"


def test_other_scrapers_work_still_shows_the_bar_and_no_wheel(menu, tmp_path, monkeypatch):
    import threading
    M = menu
    pg = _one_game_picked(M, tmp_path, monkeypatch)
    go = threading.Event()
    wheels, bars = [], []
    M.set_hooks(wheel_frames=lambda h, c: wheels.append(h) or [])
    real_bar = M.load_bar
    monkeypatch.setattr(M, "load_bar", lambda *a: bars.append(a) or real_bar(*a))
    pg._run(lambda p, s: go.wait(10), lambda r: None)
    frame(M)
    assert bars and not wheels and not pg.loading_choices
    go.set(); settle(M, pg)


def test_a_choices_search_that_fails_says_why_in_the_picture_box_instead_of_spinning(menu, tmp_path, monkeypatch):
    M = menu
    pg = _one_game_picked(M, tmp_path, monkeypatch)

    def broken(item, words, sources, stop):
        raise RuntimeError("THE LIST COULD NOT BE READ")
    monkeypatch.setattr(pg.sc, "scrape_choices", broken)
    pg._scrape_named(); settle(M, pg)
    assert pg.mode == "problem" and pg.problem_text == "THE LIST COULD NOT BE READ" and not pg.loading_choices


def test_the_organizer_window_gives_the_scrapers_page_the_programs_wheel():
    import inspect, organizer_window as W, buffer_wheel
    assert "wheel_frames=lambda height, colour: buffer_wheel.frames(assets, height, colour)" in inspect.getsource(W._window_loop)
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert os.path.isfile(os.path.join(root, "assets", "images", "controls", buffer_wheel.WHEEL_FILE))


def test_ctrl_v_pastes_a_key_and_ctrl_c_and_ctrl_x_copy_and_cut(menu, monkeypatch):
    # owner 2026-12-18: "cant copy paste in API code"
    M = menu
    held = {"text": "  abc123KEY\r\n"}
    monkeypatch.setattr(M, "clipboard_text", lambda: held["text"])
    monkeypatch.setattr(M, "set_clipboard_text", lambda t: held.update(text=t) or True)
    box = M.TextBox()
    box.focus()
    ctrl = lambda k: box.key(pygame.event.Event(pygame.KEYDOWN, key=k, mod=pygame.KMOD_LCTRL))
    ctrl(pygame.K_v)
    assert box.text == "abc123KEY" and box.caret == 9, "line breaks and spaces at the ends are left off"
    box.set("old key"); ctrl(pygame.K_a); ctrl(pygame.K_v)
    assert box.text == "abc123KEY", "a picked text is replaced"
    ctrl(pygame.K_c); assert held["text"] == "abc123KEY" and box.text == "abc123KEY"
    box.set("cut me"); ctrl(pygame.K_x); assert held["text"] == "cut me" and box.text == ""
    held["text"] = ""; box.set("stays"); ctrl(pygame.K_v); assert box.text == "stays"


def test_a_new_titles_choices_never_show_the_last_titles_picture(menu, tmp_path, monkeypatch):
    # owner 2026-12-18: "instead of it clearing the last images in the far right and only provide the new ones for that title, it starts on the image from the last scrape"
    M = menu
    pg = _one_game_picked(M, tmp_path, monkeypatch)
    red, blue = pygame.Surface((30, 40)), pygame.Surface((30, 40))
    red.fill((255, 0, 0)); blue.fill((0, 0, 255))
    import io as _io
    def png(surf):
        out = _io.BytesIO(); pygame.image.save(surf, out, "x.png"); return out.getvalue()
    answers = [("choose", [("A", png(red)), ("B", png(red))]), ("choose", [("C", png(blue)), ("D", png(blue))])]
    monkeypatch.setattr(pg.sc, "scrape_choices", lambda item, words, sources, stop: answers.pop(0))
    pg._scrape_named(); settle(M, pg); frame(M)
    assert pg.mode == "choose" and pg._choice_img.get_at((pg._choice_img.get_width() // 2, pg._choice_img.get_height() // 2))[:3] == (255, 0, 0)
    pg._scrape_named()
    assert pg._choice_img is None, "the last title's picture is let go as the search starts"
    settle(M, pg); frame(M)
    assert pg._choice_img.get_at((pg._choice_img.get_width() // 2, pg._choice_img.get_height() // 2))[:3] == (0, 0, 255)


def test_each_tab_keeps_its_own_picture_box(menu, tmp_path, monkeypatch):
    # owner 2026-12-18: "video image to right side, when switching to music tab, is showing up in the musics image spot"
    import threading
    M = menu
    pg = _one_game_picked(M, tmp_path, monkeypatch)
    go = threading.Event()
    pic = pygame.Surface((10, 10)); import io as _io; out = _io.BytesIO(); pygame.image.save(pic, out, "x.png")
    monkeypatch.setattr(pg.sc, "scrape_choices", lambda item, words, sources, stop: go.wait(10) and ("choose", [("A", out.getvalue()), ("B", out.getvalue())]))
    pg._scrape_named()
    pg.show("Music"); settle_q = M.tick
    assert pg.mode == "picture" and pg.sel is None and not pg.choices, "Music starts with its own empty box"
    go.set(); settle(M, pg)
    assert pg.mode != "choose" and not pg.choices, "the Games search's answer goes to the Games box, not Music's"
    pg.show("Games")
    assert pg.mode == "choose" and len(pg.choices) == 2, "back on Games its choices are waiting"


def test_the_choice_and_console_arrows_are_the_chrome_console_arrow(menu, tmp_path, monkeypatch):
    # owner 2026-12-18: "missing proper arrow UI" (console_arrow.png)
    M = menu
    pg = _one_game_picked(M, tmp_path, monkeypatch)
    drawn = []
    real = M.arrow_button
    monkeypatch.setattr(M, "arrow_button", lambda s, r, d, fn, enabled=True: drawn.append(d) or real(s, r, d, fn, enabled))
    frame(M)
    assert drawn.count("left") >= 1 and drawn.count("right") >= 1, "the console arrows"
    assert M._arrow_picture("left", 40, "normal") is not None, "the picture is found"
    pic = pygame.Surface((10, 10)); import io as _io; out = _io.BytesIO(); pygame.image.save(pic, out, "x.png")
    monkeypatch.setattr(pg.sc, "scrape_choices", lambda item, words, sources, stop: ("choose", [("A", out.getvalue()), ("B", out.getvalue())]))
    pg._scrape_named(); settle(M, pg)
    drawn.clear(); frame(M)
    assert drawn.count("left") == 2 and drawn.count("right") == 2, "the console arrows and the choice arrows"
    right = [r for t, r, e, _a in M._menu["shown"] if t == ">" and e][-1]
    click(M, right.center)
    assert pg.choice_i == 1


def test_the_step_sheets_close_with_close_at_the_bottom_right(menu, tmp_path, monkeypatch):
    # owner 2026-12-18: "rename,convert,sort, etc should say close at bottom right like every other sub menu, not a green done button bottom center"
    M = menu
    _project(tmp_path, monkeypatch)
    M._menu["tab"] = "Organize"
    pg = M._page("Organize")
    frame(M)
    pg._open_step("rename")
    frame(M)
    sh = M._menu["popup"]
    assert sh["buttons"] == [("CLOSE", None, "close")]
    closes = [r for t, r, e, _a in M._menu["shown"] if t == "CLOSE" and e]
    assert len(closes) == 2, "the page's CLOSE and the sheet's"
    close = closes[-1]
    assert close.right > 1036 // 2 + 150, "the sheet's CLOSE sits at the bottom right"
    assert not any(t == "DONE" for t, *_ in M._menu["shown"])
    click(M, close.center)
    assert M._menu["popup"] is None


def test_a_folder_of_console_folders_sorts_each_to_its_own_console(tmp_path):
    # owner 2026-12-18: "i selected a folder full of folders full of roms and it only selected one of them"
    import game_library as g
    for rel in ("Nintendo/NES/Mario.nes", "Nintendo/Zelda.nes", "Nintendo/Super Nintendo/Mario World.sfc", "Nintendo/Nintendo 64/Mario 64.z64",
                "Nintendo/Nintendo DS/Skip.nds", "Sega/Genesis/Sonic.md", "Nintendo - Super Nintendo Entertainment System/F-Zero.sfc", "NES/Games/Contra.nes"):
        p = tmp_path / "Roms" / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b"x")
    found, _gone = g.find_roms_by_console(str(tmp_path / "Roms"))
    names = {c: sorted(os.path.basename(p) for p in ps) for c, ps in found.items()}
    assert names == {"NES": ["Contra.nes", "Mario.nes", "Zelda.nes"], "SNES": ["F-Zero.sfc", "Mario World.sfc"], "N64": ["Mario 64.z64"], "GENESIS": ["Sonic.md"]}
    assert g.match_console_for_folder_name("Nintendo DS") is None and g.match_console_for_folder_name("Nintendo") == "NES"
    assert g.match_console_for_folder_name("Nintendo - Super Nintendo Entertainment System") == "SNES"


def test_a_held_arrow_or_backspace_keeps_going_in_a_text_box_and_stops_when_let_go(menu, monkeypatch):
    # owner 2026-12-18: "i cant hold down the arrow and it move steady, have to click every time"
    import time as _t
    M = menu
    box = M.TextBox()
    box.focus()
    box.set("Super Mario Bros")
    held = {"key": pygame.K_LEFT}

    class Pressed:
        def __getitem__(self, key):
            return key == held["key"]
    monkeypatch.setattr(pygame.key, "get_pressed", lambda: Pressed())
    start = _t.monotonic()
    box.key(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_LEFT, mod=0))
    assert box.caret == 15, "the press itself moves once"
    box.repeat_held(start + M.TEXT_REPEAT_DELAY_S / 2)
    assert box.caret == 15, "nothing more before the delay"
    box.repeat_held(start + M.TEXT_REPEAT_DELAY_S + M.TEXT_REPEAT_EVERY_S * 4.5)
    assert 9 <= box.caret <= 11, box.caret
    moved = box.caret
    held["key"] = None
    box.repeat_held(start + 5)
    assert box.caret == moved, "let go, it stops"
    held["key"] = pygame.K_BACKSPACE
    box.set("Zelda")
    t0 = _t.monotonic()
    box.key(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_BACKSPACE, mod=0))
    box.repeat_held(t0 + M.TEXT_REPEAT_DELAY_S + M.TEXT_REPEAT_EVERY_S * 10)
    assert box.text == "", "a held Backspace keeps deleting"
    held["key"] = pygame.K_RIGHT
    box.set("ab"); box.caret = 0
    box.key(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RIGHT, mod=0))
    M._menu["focus"] = None
    box.repeat_held(_t.monotonic() + 5)
    assert box.caret == 1, "a box that lost the focus does not repeat"


def test_a_load_bar_with_no_count_is_a_block_going_end_to_end(menu):
    # WARNING: owner 2026-12-19: "its suppose to be a block that goes back and forth from end to end not it load back and forth from empty to full".
    M = menu
    bar = pygame.Rect(10, 0, 300, 10)
    p = M.LOAD_BLOCK_PERIOD_S
    start, middle, end, back = (M.sweep_block(bar, t) for t in (0.0, p / 4, p / 2, p * 3 / 4))
    assert start.w == middle.w == end.w == back.w == int(300 * M.LOAD_BLOCK_FRAC)
    assert start.left == bar.left and end.right == bar.right
    assert bar.left < middle.left < end.left and back.left == middle.left
    surf = pygame.Surface((320, 10))
    M.load_bar(surf, bar, M.SWEEP)


def test_the_organizer_pages_use_the_block_while_nothing_is_counted():
    import inspect
    import organizer_organize
    import organizer_scrapers
    for mod in (organizer_organize, organizer_scrapers):
        src = inspect.getsource(mod)
        assert "M.SWEEP" in src and "def _sweep(" not in src


def test_the_tray_organizer_window_has_its_own_taskbar_icon():
    # WARNING: owner 2026-12-19: "if retro tv emulator and the exteranal oranizer are open together they have different icons".
    import inspect
    import organizer_window as W
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(W.__file__))))
    main_src = open(os.path.join(root, "retro_tv_emulator.py"), encoding="utf-8").read()
    assert W.TASKBAR_ID and '"%s"' % W.TASKBAR_ID not in main_src and '"retro.tv.emulator.app"' in main_src
    src = inspect.getsource(W._window_loop)
    made = src.index("pygame.display.set_mode(")
    assert src.index("SetCurrentProcessExplicitAppUserModelID(TASKBAR_ID)") < made and src.index("pygame.display.set_icon(") < made
    loading = os.path.join(root, "assets", "images", "loading")
    ours = open(os.path.join(loading, W.ICON_NAME), "rb").read()
    assert ours != open(os.path.join(loading, "icon.png"), "rb").read()
    assert os.path.isfile(os.path.join(loading, "organizer_icon.ico"))


def test_folder_rows_draw_the_chrome_arrow_right_when_closed_and_down_when_open(menu):
    # WARNING: owner 2026-12-19: "add the right arrows to the explorer in the organizer and scrapers".
    M = menu
    right = M._arrow_picture("right", M.TREE_ARROW_PX, "normal")
    down = M._arrow_picture("down", M.TREE_ARROW_PX, "normal")
    assert right is not None and down is not None
    assert right.get_height() > right.get_width() and down.get_width() > down.get_height()
    surf = pygame.Surface((40, 20))
    assert M.tree_arrow(surf, (2, 10), M.TREE_ARROW_PX, False) == M.TREE_ARROW_PX
    assert M.tree_arrow(surf, (2, 10), M.TREE_ARROW_PX, True) == M.TREE_ARROW_PX


def test_the_organize_and_scrapers_trees_use_the_chrome_arrow():
    import inspect
    import organizer_organize
    import organizer_scrapers
    for mod in (organizer_organize, organizer_scrapers):
        src = inspect.getsource(mod)
        assert "M.tree_arrow(" in src and 'else ">", True' not in src


def _red_shown(s):
    w, h = s.get_size()
    return any(c[0] > 150 and c[1] < 40 and c[2] < 40 for c in (s.get_at((x, y)) for x in range(0, w, 3) for y in range(0, h, 3)))


def test_changing_tab_clears_the_picture_box_of_the_tab_left(menu, tmp_path, monkeypatch):
    # WARNING: owner 2026-12-19: "the right image area between games and videos holds the game image on the video page and video on the game page ... its not going away until forced to by changing the image".
    M = menu
    from PIL import Image
    (tmp_path / "assets" / "roms" / "NES").mkdir(parents=True); (tmp_path / "assets" / "roms" / "NES" / "Zelda.nes").write_text("x")
    box = tmp_path / "assets" / "images" / "boxart" / "NES"; box.mkdir(parents=True)
    Image.new("RGB", (60, 90), (200, 0, 0)).save(box / "Zelda.png")
    vids = tmp_path / "vids"; vids.mkdir(); (vids / "Flubber (1997).mkv").write_text("x")
    _project(tmp_path, monkeypatch); _look_in(monkeypatch, vids)
    pg = scrapers(M)
    settle(M, pg)
    pg._select(0)
    settle(M, pg)
    shown = False
    for _ in range(50):
        if _red_shown(frame(M)):
            shown = True
            break
        time.sleep(0.02)
    assert pg.sel and shown
    pg.show("Videos"); settle(M, pg)
    assert pg.sel is None and not _red_shown(frame(M)), "the game's picture is gone from the Videos tab"
    pg._sel, pg._sel_part = pg._tab_pictures.get("Games", (None, None))[1] or str(box / "Zelda.png"), "Games"
    assert not _red_shown(frame(M)), "a picture picked on another tab is never drawn here"


def test_a_search_still_loading_comes_back_with_its_tab(menu, tmp_path, monkeypatch):
    import threading
    M = menu
    pg = _one_game_picked(M, tmp_path, monkeypatch)
    go = threading.Event()
    monkeypatch.setattr(pg.sc, "scrape_choices", lambda item, words, sources, stop: go.wait(10) and ("none", []))
    pg._scrape_named()
    pg.show("Videos")
    assert pg.mode == "picture" and pg.sel is None
    pg.show("Games")
    assert pg.mode == "busy", "the search still loading on Games is shown again there"
    go.set(); settle(M, pg)


def test_the_scrapers_bar_is_drawn_empty_while_nothing_runs(menu, tmp_path, monkeypatch):
    # WARNING: owner 2026-12-19: "it should stay there like in the organizer".
    M = menu
    _project(tmp_path, monkeypatch)
    bars = []
    real_bar = M.load_bar
    monkeypatch.setattr(M, "load_bar", lambda *a: bars.append(a) or real_bar(*a))
    pg = scrapers(M)
    assert not pg.running and bars and bars[-1][2] == 0


def test_a_scroll_bar_is_full_until_it_can_scroll_and_shrinks_the_more_there_is(menu):
    # WARNING: owner 2026-12-19: "it should be a full highlight until it can scroll and the highlight get smaller the more you can scroll, they should all do it that way".
    M = menu
    surf = pygame.Surface((20, 200))
    bar = pygame.Rect(0, 0, 14, 200)
    M._menu["buttons"] = []
    assert M.scrollbar(surf, bar, 0, 10, 4, "list") is None
    assert not M._menu["buttons"], "nothing to drag or click while all fits"
    some = M.scrollbar(surf, bar, 0, 10, 20, "list")
    more = M.scrollbar(surf, bar, 0, 10, 80, "list")
    inner = bar.inflate(-2 * M.SCROLL_INSET_PX, -2 * M.SCROLL_INSET_PX)
    arrow_h = round(inner.w * M.SCROLL_ARROW_OF_WIDTH)
    assert some.top == inner.y + arrow_h and inner.h - 2 * arrow_h > some.h > more.h and bar.contains(some)


def test_the_scroll_bars_use_the_owners_pictures_and_their_arrows_move_one_row(menu, tmp_path, monkeypatch):
    # WARNING: owner 2026-12-19: "make these match our button color and use these".
    M = menu
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(M.__file__))))
    for name in ("up", "down", "thumb", "track"):
        assert os.path.isfile(os.path.join(root, "assets", "images", "controls", "scroll_%s.png" % name))
        assert M._scroll_picture(name, M.SCROLL_W, 60) is not None
    moved = []
    page = type("P", (), {"first_of": lambda self, k: 3, "scroll_to": lambda self, k, f: moved.append((k, f))})()
    monkeypatch.setattr(M, "_page", lambda tab: page)
    M._step_scroll("list", 1, 10); M._step_scroll("list", -1, 10)
    assert moved == [("list", 4), ("list", 2)]
