"""The Organize tab: the folder stays open, Changes next to each item, rename one episode and the rest follow, Do it."""
import os, queue, time, pytest
from tools import rename_like as R

@pytest.mark.parametrize("name, want", [
    ("aarm_101_the_switch.avi", (1, [1])), ("Show.S02E05.720p.mkv", (2, [5])), ("show s1e3.mp4", (1, [3])),
    ("Show 3x07 Title.avi", (3, [7])), ("Show S01E01E02.mkv", (1, [1, 2])), ("Show Season 2 Episode 4.mkv", (2, [4])),
    ("Movie 1080p.mkv", None), ("Movie (2001).mkv", None), ("Clip 720.mp4", None)])
def test_season_and_episode_from_any_name(name, want):
    assert R.code_of(name) == want

def test_the_rest_follow_your_pattern():
    p = R.pattern_of("aarm_101_the_switch.avi", "Aaahh!!! Real Monsters S01E01 - The Switch.avi")
    assert R.rename_like(p, "aarm_102_monsters_hide.avi", "Monsters Hide") == "Aaahh!!! Real Monsters S01E02 - Monsters Hide.avi"
    assert R.rename_like(p, "aarm_103_x.avi") == "Aaahh!!! Real Monsters S01E03.avi"                 # no title known: no title
    q = R.pattern_of("rm 101.avi", "Real Monsters S01E01.avi")
    assert R.rename_like(q, "rm 214.mkv") == "Real Monsters S02E14.mkv"                              # its own type stays

def test_season_folder_follows_each_episode():
    p = R.pattern_of(os.path.join("in", "aarm_101.avi"), os.path.join("TV", "RM", "RM Season 1", "RM S01E01.avi"))
    assert R.rename_like(p, os.path.join("in", "aarm_203.avi")) == os.path.join("TV", "RM", "RM Season 2", "RM S02E03.avi")

def test_no_code_in_your_new_name_means_no_offer():
    assert R.pattern_of("aarm_101.avi", "The Switch.avi") is None

def _settle(pg, root, wait=10):
    """runs the Scrapers page's posted work (its scans and its list, worked out on threads) until nothing is left to do"""
    end = time.time() + wait
    while time.time() < end:
        while not pg.win.q.empty():
            kind, (fn,) = pg.win.q.get(); fn()
        root.update()
        if not pg.running and not pg._refreshing and pg.win.q.empty(): return
        time.sleep(0.02)

# ---------------------------------------------------------------- the tab itself (needs a screen; skipped without one)
@pytest.fixture
def page(isolated, tmp_path, tk_root):
    import tkinter as tk, theme as T
    root = tk_root
    import organize_page
    class Win:
        def __init__(self): self.root, self.q, self.said, self.visible = root, queue.Queue(), [], True
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
        def note(self, text): self.said.append(text)
        def show(self): pass
    w = Win(); frame = tk.Frame(root); frame.pack(fill="both", expand=True)
    pg = organize_page.OrganizePage(frame, w)
    folder = isolated / "Videos" / "Cartoons"; (folder / "Real Monsters").mkdir(parents=True)
    import config as C; C.set("tools.allowed_folders", [str(isolated / "Videos")])
    pg.del_e.delete(0, "end"); pg.del_e.insert(0, str(isolated / "Videos" / "Delete"))
    for n in ("aarm_101_the_switch.avi", "aarm_102_x.avi", "aarm_103_y.avi", "notes.txt"): (folder / "Real Monsters" / n).write_bytes(b"x" * 10)
    pg.open_folder(str(folder))
    yield pg, folder, w
    import sheet
    for sh in list(sheet._stack): sh.close()
    frame.destroy()

def test_everything_in_the_folder_shows_with_its_details(page):
    pg, folder, _ = page
    show = str(folder / "Real Monsters")
    assert pg.tree.exists(show) and pg.tree.set(show, "type") == "Folder" and "4 items" in pg.tree.set(show, "note")
    pg.tree.item(show, open=True); pg._fill_node(show)
    f = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    assert pg.tree.exists(f) and pg.tree.set(f, "type") == "AVI video" and pg.tree.set(f, "size").endswith("KB")
    assert pg.tree.exists(str(folder / "Real Monsters" / "notes.txt"))                     # not only media: everything

def test_rename_one_then_the_rest_and_do_it_without_asking(page):
    pg, folder, w = page
    import sheet, jobs
    show = folder / "Real Monsters"; first = str(show / "aarm_101_the_switch.avi")
    pg.tree.item(str(show), open=True); pg._fill_node(str(show))
    pg._set_typed(first, "Aaahh!!! Real Monsters S01E01 - The Switch")
    assert os.path.basename(pg.changes[os.path.normcase(first)]) == "Aaahh!!! Real Monsters S01E01 - The Switch.avi"   # its type kept
    s = list(sheet._stack)[-1]                                                          # "Rename the others the same way?"
    btn = next(b for b in s.buttons.winfo_children() if "This folder" in str(b.cget("text")))
    btn.command()
    assert os.path.basename(pg.changes[os.path.normcase(str(show / "aarm_103_y.avi"))]) == "Aaahh!!! Real Monsters S01E03.avi"
    pg.set_change(str(show / "notes.txt"), pg._delete_path(str(show / "notes.txt")))
    assert pg.tree.set(str(show / "notes.txt"), "will") == "→ Delete folder"
    pg.do_it(); job = pg._job; jobs.wait(job, 60); print("JOB", job.status, job.message)
    while not w.q.empty():
        k, v = w.q.get()
        if k == "call":
            for fn in v: fn()
    names = sorted(os.listdir(show))
    assert names == ["Aaahh!!! Real Monsters S01E01 - The Switch.avi", "Aaahh!!! Real Monsters S01E02.avi", "Aaahh!!! Real Monsters S01E03.avi"]
    assert not pg.changes                                                                 # done: the list is clear again
    assert os.path.exists(folder.parent / "Delete" / "Cartoons" / "Real Monsters" / "notes.txt")     # in the delete folder, in its place

def test_the_rename_the_same_way_list_is_a_sub_menu_with_whole_names(page):
    import tkinter as tk
    # owner 2026-12-11: "make the pop up that suggests names be a sub menu not a pop up. a lot of long names get cut off"
    pg, folder, w = page
    import sheet
    w.body = tk.Frame(pg.win.root if hasattr(pg.win, "root") else w.root); w.body.pack(fill="both", expand=True)
    show = folder / "Real Monsters"; first = str(show / "aarm_101_the_switch.avi")
    pg.tree.item(str(show), open=True); pg._fill_node(str(show))
    long = "Aaahh!!! Real Monsters S01E01 - The Switch And A Very Long Title That Runs Well Past The Edge Of Any Pop Up"
    pg._set_typed(first, long)
    s = list(sheet._stack)[-1]
    assert s.inline, "a sub-menu inside the window, not a pop up"
    lst = next(c for c in s.body.winfo_children()[1].winfo_children() if isinstance(c, tk.Text))
    assert lst.cget("wrap") == "word"
    text = lst.get("1.0", "end")
    assert "aarm_103_y.avi\n→  Aaahh!!! Real Monsters S01E03" in text, "each fixed name whole, on its own line under its file"
    s.close(); w.body.destroy(); del w.body

def test_clean_up_files_are_not_counted_as_rename_or_move(page):
    # owner 2026-12-11: "renaming is off. its still counting deleting clean up files as rename or move files ... that should say 0"
    pg, folder, w = page
    notes = str(folder / "Real Monsters" / "notes.txt")
    pg._got_plan({"items": [{"src": notes, "kind": "junk", "label": "text file", "cleanup": True}], "unknown": []}, None)
    said = pg.status.cget("text")
    assert said.startswith("0 rename or move suggestions, 1 to clean up"), said

def test_the_note_column_reaches_the_lists_edge_and_its_end_is_not_dragged(page, monkeypatch):
    # owner 2026-12-11: "the blue to the right of that text should just be background the text goes on top of not another column"
    import organize_page as OP
    pg, folder, w = page
    top = pg.tree.winfo_toplevel(); top.geometry("1500x700"); top.deiconify()
    for _ in range(8): pg.tree.update(); time.sleep(0.03)
    pg._lines(); pg.tree.update()
    ids = ["#0"] + [c[0] for c in OP.COLS]
    total = sum(int(pg.tree.column(c, "width")) for c in ids)
    assert abs(pg.tree.winfo_width() - 4 - getattr(pg, "_edge_pad", 0) - total) <= 2, "no space left past Note"
    assert int(pg.tree.column("note", "width")) > OP.COLS[-1][2]
    monkeypatch.setattr(pg.tree, "identify_region", lambda x, y: "separator")
    monkeypatch.setattr(pg.tree, "identify_column", lambda x: "#%d" % len(OP.COLS))
    class E: x, y = 5, 5
    assert pg._separator_grab(E()) == "break"

def test_starts_bar_begins_at_one_percent_and_never_goes_back(page, monkeypatch):
    # owner 2026-12-11: "it started the load bar at 14% and then dropped to 2% before anything started. it should just start on 1%"
    pg, folder, w = page
    seen = []
    real = pg._say
    monkeypatch.setattr(pg, "_say", lambda text, pct=None: (seen.append(pct), real(text, pct)))
    monkeypatch.setattr(pg.page, "after", lambda *a, **k: None)
    pg._start_conv, pg._start_bar, pg._n_items = 3, 1.0, 100
    class J: status, message, percent, overall, active = "running", "moving a.avi", 14.0, None, []
    pg._job = J(); pg._progress()
    J.message = "converting b.avi · 1 of 3"; J.percent = 14.0; pg._progress()
    J.overall = 40.0; pg._progress()
    J.overall = 30.0; pg._progress()
    pg._job = None
    assert seen == [1.0, 1.0, 40.0, 40.0], seen
    src = open(__import__("organize_page").__file__, encoding="utf-8").read()
    assert "+ \"…\", 1)" in src, "Start's first line fills 1%"

def test_a_folder_rename_carries_its_files(page):
    pg, folder, _ = page
    show = str(folder / "Real Monsters")
    pg._set_typed(show, "Aaahh!!! Real Monsters")
    assert pg.dest_of(os.path.join(show, "notes.txt"))[0] == os.path.join(str(folder), "Aaahh!!! Real Monsters", "notes.txt")
    p = pg.build()
    assert len(p["items"]) == 1 and p["items"][0]["kind"] == "dir"                 # one folder rename, not a copy of each file
    import jobs
    from tools import tidy
    import config as C; C.set("tools.allowed_folders", [str(folder.parent)])
    j = jobs.submit("t", lambda job: tidy.run(p, job), kind="tidy"); jobs.wait(j, 30)
    assert sorted(os.listdir(folder / "Aaahh!!! Real Monsters")) == ["aarm_101_the_switch.avi", "aarm_102_x.avi", "aarm_103_y.avi", "notes.txt"]
    assert not (folder / "Real Monsters").exists(), j.message


def test_do_it_says_why_when_there_is_nothing_to_do(page):
    pg, folder, w = page
    pg.do_it()
    assert "Changes column is empty" in pg.status.cget("text") and getattr(pg, "_job", None) is None
    pg._busy = True; pg.do_it(); assert "waits for the suggestions" in pg.status.cget("text"); pg._busy = False

def test_folders_left_empty_are_removed_but_yours_stay(isolated, tmp_path):
    from tools import tidy
    root = tmp_path / "Cartoons"
    (root / "Old Show" / "Season 1").mkdir(parents=True); (root / "Old Show" / "Season 1" / "Thumbs.db").write_bytes(b"x")
    (root / "Old Show" / "desktop.ini").write_text("x"); (root / "Old Show" / "poster.jpg").write_bytes(b"x")
    (root / "Keep Me").mkdir(); (root / "Has Video").mkdir(); (root / "Has Video" / "a.mkv").write_bytes(b"x")
    binned = []
    gone = tidy.empty_folders_out(str(root), keep=[str(root / "Keep Me")], junk_to=lambda p: (binned.append(os.path.basename(p)), os.remove(p)))
    assert not (root / "Old Show").exists() and (root / "Keep Me").exists() and (root / "Has Video" / "a.mkv").exists()
    assert binned == ["poster.jpg"] and len(gone) == 2                         # Season 1, then Old Show



def test_names_sort_like_file_explorer():
    pytest.importorskip("tkinter")
    import organize_page as OP
    names = ["Episode 10", "Episode 2", "Episode 1", "episode 11", "Episode 20"]
    assert sorted(names, key=OP.natural) == ["Episode 1", "Episode 2", "Episode 10", "episode 11", "Episode 20"]

def _press(sh, text):
    next(b for b in sh.buttons.winfo_children() if text in str(b.cget("text"))).command()


def test_right_click_leave_alone_and_back(page):
    pg, folder, w = page
    import config as C
    from tools import tidy
    show = str(folder / "Real Monsters")
    pg.changes[os.path.normcase(os.path.normpath(show + os.sep + "aarm_101_the_switch.avi"))] = "x"
    pg._leave_alone([show], True)
    assert tidy.kept_by_you(show + os.sep + "aarm_102_x.avi") and not pg.changes
    pg._leave_alone([show], False)
    assert not tidy.kept_by_you(show + os.sep + "aarm_102_x.avi")


def _all_buttons(w):
    import theme as T
    out = []
    for c in w.winfo_children():
        if hasattr(c, "set_active") and hasattr(c, "active"): out.append(c)
        out += _all_buttons(c)
    return out


def test_nothing_runs_until_a_step_is_on(page, monkeypatch):
    pg, folder, w = page
    pg.root_dir = str(folder); pg._set_on("rename", False); pg._set_on("convert", False); pg._set_on("sort", False)
    pg.suggest()
    assert "Nothing is switched on" in pg.status.cget("text")

def test_each_step_button_opens_its_own_questions(page):
    pg, folder, w = page
    import sheet, steps_panel as SP, config as C
    for step in SP.STEPS:
        pg._open_step(step); sh = sheet._stack[-1]
        assert sh.title.cget("text") == SP.TITLES[step]
        sh.close()
    pg._set_on("rename", True); pg._set_choice("media.movie_genre_in_name", True)
    assert C.get("media.rename") is True and C.get("media.movie_genre_in_name") is True
    assert pg.step_btns["rename"].cget("text").startswith("Rename: on")


def test_the_status_line_counts_what_converts_and_what_is_skipped(page):
    pg, folder, w = page
    import tools.tidy as tidy
    f = str(folder / "Real Monsters" / "aarm_101_the_switch.avi"); g = str(folder / "Real Monsters" / "aarm_102_x.avi")
    pg._set_on("convert", True); pg._pick_conv("bigger", save=False); pg._pick_size("720p", save=False)
    items = [{"src": f, "kind": "movie", "dest": f, "final": f[:-4] + ".mp4", "convert": "mp4", "label": "x", "height": 720, "kept": True},
             {"src": g, "kind": "movie", "dest": g, "final": g, "convert": None, "label": "y", "kept": True}]
    p = {"items": items, "unknown": [], "report": [], "convert_info": {"which": "bigger", "videos": 2, "to": "mp4", "height": 720, "other": 2,
                                                                         "converting": 1, "skipped": 1}}
    pg._got_plan(p, None)
    text = pg.status.cget("text")
    assert "0 rename or move suggestions" in text and "1 to convert" in text and "1 already right" in text and "choose All" in text


def test_convert_rows_show_will_be_columns(page):
    """a file that only converts (no rename) still says what it becomes: type, resolution, and the Will be text"""
    import organize_page as OP
    pg, folder, _ = page
    f = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    pg.plan[OP._n(f)] = {"src": f, "kind": "episode", "dest": f, "convert": "mp4", "height": 720}
    pg.steps["convert"] = True
    pg._converting = lambda: True
    v = dict(zip([c[0] for c in OP.COLS], pg._values(f, False)))
    assert v["type"] == "AVI video" and v["type2"] == "MP4 video" and v["res2"] == "720p"
    assert v["will"].startswith("aarm_101_the_switch.mp4") and "converted from .avi" in v["will"]
    d = dict(zip([c[0] for c in OP.COLS], pg._values(str(folder / "Real Monsters"), True)))
    assert "1 to convert" in d["note"]


def _ev(tree, iid, col="#1", state=0, dy=0):
    tree.winfo_toplevel().deiconify(); tree.see(iid); tree.update()
    x, y, w, h = tree.bbox(iid, col)
    return type("E", (), {"x": x + 5, "y": y + h // 2 + dy, "state": state, "widget": tree, "char": ""})()

def test_drag_several_selected_rows_into_a_folder(page):
    pg, folder, _ = page
    (folder / "Box").mkdir(); pg.reload()
    rm = folder / "Real Monsters"; pg.tree.item(str(rm), open=True); pg._fill_node(str(rm))
    files = [str(rm / n) for n in ("aarm_101_the_switch.avi", "aarm_102_x.avi", "aarm_103_y.avi")]
    pg.tree.selection_set(files); pg.tree.update_idletasks()
    assert pg._press(_ev(pg.tree, files[1], "#0")) == "break"                # pressing one of several keeps them all
    assert set(pg.tree.selection()) == set(files)
    box = str(folder / "Box")
    pg._motion(_ev(pg.tree, box, "#0", dy=0))
    pg._release(_ev(pg.tree, box, "#0"))
    assert all(os.path.dirname(pg.changes[os.path.normcase(os.path.normpath(f))]) == box for f in files)

def test_click_the_will_be_box_and_type(page):
    pg, folder, _ = page
    rm = folder / "Real Monsters"; pg.tree.item(str(rm), open=True); pg._fill_node(str(rm))
    f = str(rm / "aarm_101_the_switch.avi")
    pg.tree.selection_set(f); pg.tree.focus(f)
    pg._press(_ev(pg.tree, f)); pg._release(_ev(pg.tree, f))                  # one click: the box is there
    assert pg._editor is not None and pg._editor.get() == "aarm_101_the_switch.avi"      # just the name, no location
    pg._editor.delete(0, "end"); pg._editor.insert(0, "Switch.avi")
    pg._editor.focus_force(); pg.tree.update(); pg._editor.event_generate("<Return>"); pg.tree.update()
    assert pg.tree.set(f, "will") == "Switch.avi"

def test_convert_to_from_the_menu(page):
    pg, folder, _ = page
    rm = folder / "Real Monsters"; pg.tree.item(str(rm), open=True); pg._fill_node(str(rm))
    f = str(rm / "aarm_101_the_switch.avi")
    pg._convert_to([f], "mp4")
    assert pg.tree.set(f, "type") == "AVI video" and pg.tree.set(f, "type2") == "MP4 video"
    assert pg.tree.set(f, "will").startswith("aarm_101_the_switch.mp4")
    assert pg.build()["items"][0]["convert"] == "mp4"
    import sheet
    for sh in list(sheet._stack): sh.close()          # (the 'convert the others too?' question)

def test_themed_menu_opens_and_closes(page):
    import popup_menu as PM
    pg, folder, _ = page
    hit = []
    m = PM.PopupMenu(pg.tree); m.add_command(label="One", command=lambda: hit.append(1)); m.add_separator()
    sub = PM.PopupMenu(pg.tree); sub.add_command(label="Deep", command=lambda: hit.append(2)); m.add_cascade(label="More", menu=sub)
    m.tk_popup(100, 100); pg.tree.update_idletasks()
    assert m.top is not None and len(m.rows) == 2
    PM.close_all(); assert m.top is None


def test_side_to_side_scroll_bar(page):
    pg, folder, _ = page
    assert pg.hsb is not None and str(pg.tree.cget("xscrollcommand"))
    assert not int(pg.tree.column("note", "stretch"))                          # no column grows or shrinks to make room for another


def test_click_with_no_suggested_name_highlights_the_existing_one(page):
    pg, folder, _ = page
    rm = folder / "Real Monsters"; pg.tree.item(str(rm), open=True); pg._fill_node(str(rm))
    f = str(rm / "aarm_102_x.avi"); pg.tree.selection_set(f); pg.tree.focus(f)
    pg._press(_ev(pg.tree, f)); pg._release(_ev(pg.tree, f))
    e = pg._editor
    assert e.get() == "aarm_102_x.avi" and e.selection_present() and e.selection_get() == "aarm_102_x.avi"
    pg._close_editor()
    pg.set_change(f, str(rm / "Monsters Hide.avi"))                                # a suggested name: the cursor goes where you click
    pg._press(_ev(pg.tree, f)); pg._release(_ev(pg.tree, f))
    assert pg._editor.get() == "Monsters Hide.avi" and not pg._editor.selection_present()


def test_delete_folder_is_made_inside_the_folder_you_open_unless_you_pick_another(page, tmp_path):
    pg, folder, _ = page
    pg.del_e.delete(0, "end"); pg.open_folder(str(folder))                   # (the fixture set its own; none set yet)
    assert pg.del_e.get() == str(folder / "Delete")                          # follows the folder you opened
    other = folder / "Real Monsters"
    pg.open_folder(str(other))
    assert pg.del_e.get() == str(other / "Delete")
    pg.del_e.delete(0, "end"); pg.del_e.insert(0, str(tmp_path / "Elsewhere"))      # your own place stays
    pg.open_folder(str(folder))
    assert pg.del_e.get() == str(tmp_path / "Elsewhere")


def test_season_folder_choices_still_name_folders():
    import config as C
    from tools import retro_tv
    for style, want in (("padded", "Season 03"), ("plain", "Season 3"), ("short", "S03")):
        C.set("media.season_folders", style)
        assert retro_tv.season_folder("Show", 3) == want


def test_no_more_options_button_and_nothing_is_asked_twice(page):
    import steps_panel as SP
    pg, folder, w = page
    def walk(x):
        for c in x.winfo_children():
            yield c; yield from walk(c)
    assert not any(str(getattr(c, "cget", lambda k: "")("text") if "text" in c.keys() else "") == "More options…" for c in walk(pg.page))
    keys = [q[1] for s in SP.STEPS for q in SP.QUESTIONS[s]]
    assert len(keys) == len(set(keys))
    assert {"media.group_series", "media.number_series"} <= {q[1] for q in SP.QUESTIONS["sort"]}


def test_tab_keeps_the_name_and_drops_to_the_next_file(page):
    pg, folder, w = page
    show = folder / "Real Monsters"; a = str(show / "aarm_101_the_switch.avi"); b = str(show / "aarm_102_x.avi")
    pg.tree.item(str(show), open=True); pg._fill_node(str(show)); pg.tree.update()
    pg.tree.winfo_toplevel().geometry("1100x700"); pg.tree.winfo_toplevel().deiconify(); pg.tree.update()
    pg.edit(a); pg.tree.update()
    pg._editor.delete(0, "end"); pg._editor.insert(0, "First One")
    pg._editor.event_generate("<Tab>"); pg.tree.update(); pg.tree.update()
    assert os.path.basename(pg.changes[os.path.normcase(a)]) == "First One.avi"
    for _ in range(5): pg.tree.update()
    assert pg._editor is not None and pg.tree.selection() == (pg._visible_rows()[pg._visible_rows().index(a) + 1],)


def test_clicking_a_heading_sorts_and_again_reverses(page):
    pg, folder, w = page
    show = folder / "Real Monsters"
    pg.tree.item(str(show), open=True); pg._fill_node(str(show))
    names = lambda: [os.path.basename(c) for c in pg.tree.get_children(str(show))]
    pg._heading_click("#0"); assert names() == sorted(names())
    pg._heading_click("#0"); assert names() == sorted(names(), reverse=True)
    pg._heading_click("size"); assert len(names()) == 4


def test_clean_up_lists_pictures_captions_metadata_and_text(page):
    pg, folder, w = page
    import tools.tidy as tidy
    show = folder / "Real Monsters"
    for n in ("poster.jpg", "aarm_101_the_switch.srt", "info.nfo", "readme.txt"): (show / n).write_bytes(b"x")
    (show / "metadata").mkdir(); (show / "metadata" / "a.xml").write_bytes(b"x")
    items = tidy.cleanup_items(str(folder), {"images": True, "captions": True, "metadata": True, "text": True})
    names = sorted(os.path.basename(i["src"]) for i in items)
    assert names == ["aarm_101_the_switch.srt", "info.nfo", "metadata", "notes.txt", "poster.jpg", "readme.txt"]       # nothing inside the metadata folder again
    only = tidy.cleanup_items(str(folder), {"text": True})
    assert sorted(os.path.basename(i["src"]) for i in only) == ["notes.txt", "readme.txt"]


def test_clean_up_step_scan_then_start_sends_them_to_the_delete_folder(page):
    pg, folder, w = page
    import jobs, time
    show = folder / "Real Monsters"
    (show / "poster.jpg").write_bytes(b"x"); (show / "metadata").mkdir(); (show / "metadata" / "a.xml").write_bytes(b"x")
    pg._set_on("cleanup", True)
    for k in ("images", "captions", "metadata"): pg._set_choice("cleanup." + k, True, quiet=True)
    pg._set_choice("cleanup.text", False, quiet=True)
    pg.suggest(); t = time.time()
    while pg._busy and time.time() - t < 60:
        pg.tree.update()
        while not w.q.empty():
            k, v = w.q.get()
            if k == "call":
                for fn in v: fn()
        time.sleep(0.05)
    keys = {os.path.basename(pg.src_of[k]) for k in pg.changes}
    assert {"poster.jpg", "metadata"} <= keys and "notes.txt" not in keys
    import sheet
    pg.keep_v.set(True)                                                    # "Keep deleted files here": they go to the delete folder
    pg.do_it(); ask = list(sheet._stack)[-1]; assert ask.title.cget("text") == "Proceed?"
    next(b for b in ask.buttons.winfo_children() if "proceed" in str(b.cget("text")).lower()).command(); jobs.wait(pg._job, 60)
    assert not (show / "poster.jpg").exists() and not (show / "metadata").exists() and (show / "notes.txt").exists()
    assert (folder.parent / "Delete" / "Cartoons" / "Real Monsters" / "poster.jpg").exists()


def test_clean_up_with_keep_off_deletes_for_good(page):
    pg, folder, w = page
    import jobs, time, sheet
    show = folder / "Real Monsters"
    (show / "poster.jpg").write_bytes(b"x"); (show / "metadata").mkdir(); (show / "metadata" / "a.xml").write_bytes(b"x")
    pg._set_on("cleanup", True)
    for k in ("images", "captions", "metadata"): pg._set_choice("cleanup." + k, True, quiet=True)
    pg._set_choice("cleanup.text", False, quiet=True)
    pg.suggest(); t = time.time()
    while pg._busy and time.time() - t < 60:
        pg.tree.update()
        while not w.q.empty():
            k, v = w.q.get()
            if k == "call":
                for fn in v: fn()
        time.sleep(0.05)
    pg.keep_v.set(False)
    pg.do_it(); ask = list(sheet._stack)[-1]
    assert "deleted" in " ".join(str(c.cget("text")) for c in ask.body.winfo_children())
    next(b for b in ask.buttons.winfo_children() if "proceed" in str(b.cget("text")).lower()).command(); jobs.wait(pg._job, 60)
    assert not (show / "poster.jpg").exists() and not (show / "metadata").exists()
    assert not os.path.exists(folder.parent / "Delete")                  # nothing kept


def test_the_three_places_line_up_and_the_buttons_stay_on_screen(page):
    pg, folder, w = page
    top = pg.tree.winfo_toplevel(); top.geometry("820x700"); top.deiconify()
    for _ in range(6): pg.tree.update()
    xs = {pg.folder_e.winfo_rootx(), pg.del_e.winfo_rootx()}
    assert len(xs) == 1                                                     # the two boxes start in the same place
    right = pg.tree.winfo_rootx() + pg.tree.winfo_width()
    for b in (pg.suggest_btn, pg.do_btn, *pg.step_btns.values()):
        assert b.winfo_rootx() + b.winfo_width() <= right + 30, b.cget("text")    # nothing runs off the right edge


def test_closed_mid_conversion_carries_on_by_itself_without_asking(page, monkeypatch):
    # owner 2026-12-11: "it auto picks back up its tasks when it comes back up vs asking you to confirm"
    pg, folder, w = page
    import sheet
    from tools import tidy
    show = folder / "Real Monsters"; a = show / "aarm_101_the_switch.avi"
    p = {"id": "x", "root": str(folder), "library": str(folder), "opts": {}, "unknown": [], "notes": [], "report": [],
         "items": [{"src": str(a), "dest": str(a), "kind": "episode", "convert": "mp4", "label": "x"}]}
    tidy.save_pending(p)
    launched = []
    monkeypatch.setattr(pg, "_launch", lambda plan, resumed=False: launched.append((len(plan["items"]), resumed)))
    before = len(sheet._stack)
    pg.carry_on_unfinished()
    for _ in range(60):
        pg.page.update(); time.sleep(0.05)
        if launched: break
    assert launched == [(1, True)]
    assert len(sheet._stack) == before


def test_a_file_closed_mid_move_still_gets_its_conversion_and_a_mid_rename_is_put_back(page):
    pg, folder, w = page
    from tools import tidy
    show = folder / "Real Monsters"
    moved = show / "moved.avi"; moved.write_bytes(b"x")
    lost = show / "lost.avi.renaming"; lost.write_bytes(b"x")
    p = {"id": "x", "root": str(folder), "library": str(folder), "opts": {}, "unknown": [], "notes": [], "report": [],
         "items": [{"src": str(show / "orig.avi"), "dest": str(moved), "kind": "episode", "convert": "mp4"},
                   {"src": str(show / "lost.avi"), "dest": str(show / "lost2.avi"), "kind": "episode"}]}
    tidy.save_pending(p)
    got, total = tidy.load_pending()
    assert (show / "lost.avi").exists()                            # put back
    assert {os.path.basename(i["src"]) for i in got["items"]} == {"moved.avi", "lost.avi"}


def test_changes_not_started_come_back_after_a_close(page):
    pg, folder, w = page
    show = folder / "Real Monsters"; a = str(show / "aarm_101_the_switch.avi")
    pg._set_typed(a, "Typed Name", offer=False)
    pg._restoring = False; pg.flush_draft()
    pg.changes.clear(); pg.src_of.clear()
    pg._restore_draft()
    assert os.path.basename(pg.changes[os.path.normcase(a)]) == "Typed Name.avi"


def test_refresh_clears_everything_but_the_retro_tv_link(page):
    pg, folder, w = page
    import sheet, config as C
    show = folder / "Real Monsters"; a = str(show / "aarm_101_the_switch.avi")
    C.set("retro_tv.project", "C:/Emu")
    pg._set_on("sort", True); pg._set_typed(a, "Typed Name", offer=False)
    pg.refresh_all()
    s = list(sheet._stack)[-1]; assert s.title.cget("text") == "Refresh everything?"
    next(b for b in s.buttons.winfo_children() if "refresh" in str(b.cget("text")).lower()).command()
    assert not pg.changes and not pg.plan and pg.folder_e.get() == "" and pg.del_e.get() == "" and not pg.root_dir
    assert not any(pg.steps.values()) and not pg.tree.get_children("")
    assert C.get("retro_tv.project") == "C:/Emu"                          # the program's folder stays


def test_tabs_are_hidden_while_a_sub_menu_covers_the_page(page):
    pg, folder, w = page
    import sheet
    seen = []
    w.set_tabs = lambda v: seen.append(v); w.body = pg.tree.master.master          # (the page's own frame stands in for the window's body)
    s = sheet.Sheet(w, "Test", inline=True)
    assert seen == [False]
    s.close()
    assert seen == [False, True]


def test_start_is_greyed_out_until_something_is_ready(page):
    pg, folder, w = page
    assert not pg.do_btn.enabled
    a = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    pg._set_typed(a, "Typed Name", offer=False)
    assert pg.do_btn.enabled
    pg.changes.clear(); pg._count()
    assert not pg.do_btn.enabled


def test_scan_greys_out_after_a_scan_until_a_choice_changes(page):
    pg, folder, w = page
    import time
    assert pg.suggest_btn.enabled                                    # a folder is open and nothing is scanned yet
    pg._set_on("rename", True)
    pg.suggest(); t = time.time()
    while pg._busy and time.time() - t < 60:
        pg.tree.update()
        while not w.q.empty():
            k, v = w.q.get()
            if k == "call":
                for fn in v: fn()
        time.sleep(0.05)
    assert not pg.suggest_btn.enabled                                # scanned: greyed out
    pg._set_choice("media.movie_years", "always")
    assert pg.suggest_btn.enabled                                    # a choice that changes the plan: Scan again
    pg._scanned = True; pg._update_scan(); assert not pg.suggest_btn.enabled
    pg._refresh_now()
    assert not pg.suggest_btn.enabled                                # nothing open after Refresh
    pg.open_folder(str(folder)); assert pg.suggest_btn.enabled       # the same media can be scanned again


def test_start_asks_proceed_when_files_will_be_converted(page):
    pg, folder, w = page
    import sheet
    a = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    pg.plan[os.path.normcase(a)] = {"src": a, "dest": a, "kind": "episode", "convert": "mp4", "manual": True}
    pg.src_of[os.path.normcase(a)] = a
    pg._count()
    pg.do_it()
    s = list(sheet._stack)[-1]
    assert s.title.cget("text") == "Proceed?" and not getattr(pg, "_job", None)           # nothing starts until you say yes
    next(b for b in s.buttons.winfo_children() if str(b.cget("text")) == "No").command()
    assert not getattr(pg, "_job", None)


def test_the_proceed_question_says_what_happens_to_the_originals(page):
    pg, folder, w = page
    import sheet
    a = str(folder / "Real Monsters" / "aarm_101_the_switch.avi")
    pg.plan[os.path.normcase(a)] = {"src": a, "dest": a, "kind": "episode", "convert": "mp4", "manual": True}
    pg.src_of[os.path.normcase(a)] = a; pg._count()
    for keep, word in ((False, "deleted"), (True, "moved to the delete folder")):
        pg.keep_v.set(keep); pg.do_it()
        s = list(sheet._stack)[-1]
        assert word in " ".join(str(c.cget("text")) for c in s.body.winfo_children())
        s.close()


def test_while_it_runs_you_can_look_but_not_change_and_rows_show_progress(page):
    pg, folder, w = page
    show = folder / "Real Monsters"; a = str(show / "aarm_101_the_switch.avi"); b = str(show / "aarm_102_x.avi")
    pg.tree.item(str(show), open=True); pg._fill_node(str(show)); pg.tree.update()
    assert pg.tree.heading("will", "text").startswith("Name Changes")
    class J:                                                              # a running job
        status = "running"; message = "converting x.avi → MP4 · 1 of 2"; now_src = a; file_pct = 40.0; percent = 10
    pg._job = J()
    pg._mark_running(pg._job, pg._job.message)
    assert "40%" in pg.tree.set(a, "will")                                # the explorer shows what is happening to it
    J.now_src = b; pg._mark_running(pg._job, pg._job.message)
    assert "done" in pg.tree.set(a, "will") and "converting" in pg.tree.set(b, "will")
    pg.edit(a); assert pg._editor is None                                 # no typing in it now
    pg._set_typed(b, "x", offer=False) if False else None
    pg._to_delete([a]); assert not pg.changes                             # and no deleting
    assert "task is running" in pg.status.cget("text")
    pg._job = None


def test_every_film_converting_at_once_has_its_own_bar_in_type_changes(page):
    pg, folder, w = page
    show = folder / "Real Monsters"; a = str(show / "aarm_101_the_switch.avi"); b = str(show / "aarm_102_x.avi")
    pg.tree.item(str(show), open=True); pg._fill_node(str(show)); pg.tree.update()
    class J:
        status = "running"; message = "converting 2 at once: x → MP4 · 1 of 2"; percent = 10
        active = [{"src": a, "pct": 50.0}, {"src": b, "pct": 12.0}]; done_srcs = []
    pg._job = J(); pg._mark_running(pg._job, pg._job.message)
    ta, tb = pg.tree.set(a, "type2"), pg.tree.set(b, "type2")
    assert "50%" in ta and "▰▰▰▰▱▱▱▱" in ta and "12%" in tb and ta != tb
    J.active = [{"src": b, "pct": 30.0}]; pg._mark_running(pg._job, pg._job.message)
    assert "%" not in pg.tree.set(a, "type2") and "30%" in pg.tree.set(b, "type2")   # a finished film's bar goes
    pg._job = None


def test_converting_opens_the_folders_and_shows_the_bar_even_when_collapsed(page):
    pg, folder, w = page
    show = folder / "Real Monsters"; a = str(show / "aarm_101_the_switch.avi")
    assert not pg.tree.item(str(show), "open")                           # collapsed, never opened
    class J:
        status = "running"; message = "converting x → MP4 · 1 of 2"; percent = 10
        active = [{"src": a, "pct": 25.0}]; done_srcs = []
    pg._job = J(); pg._mark_running(pg._job, pg._job.message)
    assert pg.tree.item(str(show), "open") and "25%" in pg.tree.set(a, "type2")
    pg._job = None


def test_folders_opened_for_a_film_close_again_when_it_is_done(page):
    pg, folder, w = page
    show = folder / "Real Monsters"; a = str(show / "aarm_101_the_switch.avi"); b = str(show / "aarm_102_x.avi")
    class J:
        status = "running"; message = "converting x → MP4 · 1 of 2"; percent = 10; done_srcs = []
        active = [{"src": a, "pct": 25.0}]
    pg._job = J(); pg._mark_running(pg._job, pg._job.message)
    assert pg.tree.item(str(show), "open")
    J.active = [{"src": a, "pct": 90.0}, {"src": b, "pct": 5.0}]; pg._mark_running(pg._job, pg._job.message)
    assert pg.tree.item(str(show), "open")                              # a film in it is still converting
    J.active = []; J.now_src = None; pg._mark_running(pg._job, pg._job.message)
    pg._close_finished([]); assert not pg.tree.item(str(show), "open")   # nothing left in it: closed behind
    pg._job = None


def test_the_line_under_the_headings_sits_right_under_them_even_with_an_empty_list(page):
    pg, folder, w = page
    pg.page.master.geometry("1270x760"); pg.tree.update()
    for k in pg.tree.get_children(""): pg.tree.delete(k)                  # nothing in the list
    pg.tree.update(); pg._lines(); pg.tree.update()
    y = 0
    while pg.tree.identify_region(6, y) != "heading": y += 1
    while pg.tree.identify_region(6, y) == "heading": y += 1               # the first pixel row below the headings
    assert pg._dividers[len(__import__('organize_page').COLS)].winfo_y() == y


def test_the_progress_display_keeps_refreshing_while_films_convert(page):
    pg, folder, w = page
    class J:
        status = "running"; message = "converting x.avi → MP4 · 1 of 2"; percent = 10; file_pct = 5.0; active = []
    pg._job = J(); calls = []
    real = pg.page.after; pg.page.after = lambda ms, fn=None, *a: calls.append(ms)
    try: pg._progress()
    finally: pg.page.after = real; pg._job = None
    assert calls == [1000]                                              # it asks to be run again (else the screen freezes at "1 of 535")


def test_carrying_on_skips_files_whose_conversion_already_finished(page, monkeypatch):
    pg, folder, w = page
    from tools import tidy
    show = folder / "Real Monsters"
    done = show / "done.mp4"; done.write_bytes(b"x"); todo = show / "todo.mp4"; todo.write_bytes(b"x")
    monkeypatch.setattr(tidy, "_height", lambda p: 480 if p.endswith("done.mp4") else 1080)
    p = {"id": "x", "root": str(folder), "library": str(folder), "opts": {}, "unknown": [], "notes": [], "report": [],
         "items": [{"src": str(done), "dest": str(done), "kind": "episode", "convert": "mp4", "height": 720},
                   {"src": str(todo), "dest": str(todo), "kind": "episode", "convert": "mp4", "height": 720}]}
    tidy.save_pending(p)
    got, total = tidy.load_pending()
    assert total == 2 and [os.path.basename(i["src"]) for i in got["items"]] == ["todo.mp4"]      # the shrunk one isn't redone


def test_a_themed_line_sits_between_every_pair_of_columns(page):
    import theme as T
    pg, folder, w = page
    top = pg.tree.winfo_toplevel(); top.geometry("1400x700"); top.deiconify()
    for _ in range(8): pg.tree.update(); time.sleep(0.03)
    pg._lines(); pg.tree.update()
    shown = [d for d in pg._dividers if d.winfo_ismapped()]
    assert len(pg._dividers) == len(__import__("organize_page").COLS) + 1 and len(shown) >= 5          # one per gap, and one under the headings
    assert all(d.cget("bg") == T.PALETTE["border"] for d in shown)


def test_dragging_a_line_resizes_its_column_and_it_is_remembered(page):
    import config as C
    pg, folder, w = page
    top = pg.tree.winfo_toplevel(); top.geometry("1400x700"); top.deiconify()
    for _ in range(8): pg.tree.update(); time.sleep(0.03)
    pg._lines(); pg.tree.update()
    before = int(pg.tree.column("will", "width"))
    class E: x_root = 500
    class E2: x_root = 560
    pg._drag_start(1, E); pg._drag_to(1, E2); pg._drag_end()                 # the line after "Name Changes"
    assert int(pg.tree.column("will", "width")) == before + 60
    assert C.get("organize.col_widths")["will"] == before + 60


def test_the_colours_are_the_retro_tv_emulators_theme_and_follow_it(isolated, tk_root, monkeypatch, tmp_path):
    # owner 2026-12-10: "remove the theme from the media organizer. it should just match the retro tv emulators theme"
    import theme as T, json, colorsys
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    cfg = tmp_path / "retro_config.json"
    cfg.write_text(json.dumps({"config": {"theme_bg_hue": 0, "theme_ui_hue": 120}}), encoding="utf-8")
    seen = []; T.on_change(lambda: seen.append(T.PALETTE["border"]))
    T._followed["stamp"] = None
    T.follow_emulator_theme(tk_root)
    hexc = lambda h, s, v: "#%02x%02x%02x" % tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h, s, v))
    assert T.PALETTE["border"] == hexc(120 / 360, 0.9, 1.0) and T.PALETTE["panel"] == hexc(0.0, 0.6, 0.15)
    cfg.write_text(json.dumps({"config": {"theme_bg_hue": 240, "theme_ui_hue": 300}}), encoding="utf-8")
    end = time.time() + 5
    while T.PALETTE["border"] != hexc(300 / 360, 0.9, 1.0) and time.time() < end:
        tk_root.update(); time.sleep(0.05)
    assert T.PALETTE["border"] == hexc(300 / 360, 0.9, 1.0) and T.PALETTE["panel"] == hexc(240 / 360, 0.6, 0.15)
    assert seen, "the open window is told"
    assert not hasattr(T, "THEME_FILE") and not hasattr(T, "HueSlider")


def test_grabbing_a_heading_edge_lets_the_column_get_narrower(page):
    pg, folder, w = page
    class E: x = 0; y = 5
    top = pg.tree.winfo_toplevel(); top.geometry("1400x700"); top.deiconify()
    for _ in range(8): pg.tree.update(); time.sleep(0.03)
    pg.tree.identify_region = lambda x, y: "separator"; pg.tree.identify_column = lambda x: "#1"
    pg._separator_grab(E)
    assert int(pg.tree.column("will", "minwidth")) == 40 and not int(pg.tree.column("will", "stretch"))


def test_resizing_one_column_never_moves_the_others_and_the_total_can_grow(page):
    pg, folder, w = page
    ids = ["#0"] + [c[0] for c in __import__("organize_page").COLS]
    top = pg.tree.winfo_toplevel(); top.geometry("1400x700"); top.deiconify()
    for _ in range(8): pg.tree.update(); time.sleep(0.03)
    before = {c: int(pg.tree.column(c, "width")) for c in ids}
    class E: x_root = 500
    class E2: x_root = 700
    pg._drag_start(2, E); pg._drag_to(2, E2); pg._drag_end()                       # the Resolution column, 200 wider
    for _ in range(10): pg.tree.update(); time.sleep(0.03)
    after = {c: int(pg.tree.column(c, "width")) for c in ids}
    assert after["res"] == before["res"] + 200 and all(after[c] == before[c] for c in ids if c not in ("res", "note"))
    top.geometry("900x700"); top.update(); time.sleep(0.1); pg.tree.update()      # a narrower window doesn't squeeze them either
    assert {c: int(pg.tree.column(c, "width")) for c in ids if c != "note"} == {c: w for c, w in after.items() if c != "note"}


def test_a_line_can_be_grabbed_from_a_few_pixels_away(page):
    pg, folder, w = page
    top = pg.tree.winfo_toplevel(); top.geometry("1400x700"); top.deiconify()
    for _ in range(8): pg.tree.update(); time.sleep(0.03)
    pg._lines(); pg.tree.update()
    x = pg._dividers[1].winfo_x()
    assert pg._edge_at(x + 5) == 1 and pg._edge_at(x - 5) == 1 and pg._edge_at(x + 40) is None
    before = int(pg.tree.column("will", "width"))
    class E: x_root = 500; x = 0
    class M: x_root = 530; x = 0
    pg._drag_start(1, E); pg._edge_move(M); pg._edge_release(M)
    assert int(pg.tree.column("will", "width")) == before + 30




def test_converting_shows_only_the_big_bar_and_says_how_many_run_at_once(page):
    pg, folder, w = page
    assert not hasattr(pg, "now_row") and not hasattr(pg, "_show_films")
    class J:
        status, message, percent, speed, file_pct, file_started = "running", "converting a.avi · 3 of 9", 33.0, 4.0, 40.0, None
        overall = 33.0; done_srcs = []
        active = [{"src": "/x/a.avi", "dest": "/x/a.mp4", "pct": 40.0, "lane": "Arc"}, {"src": "/x/b.avi", "dest": "/x/b.mp4", "pct": 10.0, "lane": "UHD"}]
    pg._job = J(); pg._busy = True; pg._n_items = 9
    pg._progress()
    assert "2 at once" in pg.status.cget("text") and "a.avi" not in pg.status.cget("text")
    pg._busy = False; pg._job = None

def test_correcting_a_wrong_mass_rename_teaches_the_rest(page):
    """the suggestions got 103 wrong (S01E103): you type the right name once, the other wrong ones are fixed from it, yours stays"""
    pg, folder, w = page
    import sheet
    show = folder / "Real Monsters"
    for n in ("Show 104.avi", "Show 105.avi", "Show 206.avi"): (show / n).write_bytes(b"x" * 10)
    pg.tree.item(str(show), open=True); pg._fill_node(str(show))
    wrong = {n: f"Show S01E{n[5:8]}.avi" for n in ("Show 104.avi", "Show 105.avi", "Show 206.avi")}   # the mass rename's mistakes
    for n, bad in wrong.items(): pg.set_change(str(show / n), str(show / bad))
    a = str(show / "aarm_101_the_switch.avi")
    pg._set_typed(a, "Show (1994) S01E01")
    s = list(sheet._stack)[-1]
    next(b for b in s.buttons.winfo_children() if "This folder" in str(b.cget("text"))).command()
    got = {n: os.path.basename(pg.changes[os.path.normcase(str(show / n))]) for n in wrong}
    assert got == {"Show 104.avi": "Show (1994) S01E04.avi", "Show 105.avi": "Show (1994) S01E05.avi", "Show 206.avi": "Show (1994) S02E06.avi"}
    assert os.path.basename(pg.changes[os.path.normcase(a)]) == "Show (1994) S01E01.avi"               # what you typed stays

def test_tab_learns_quietly_and_the_ask_comes_when_you_stop(page):
    pg, folder, w = page
    import sheet
    show = folder / "Real Monsters"
    for n in ("Show 104.avi", "Show 105.avi"): (show / n).write_bytes(b"x" * 10)
    pg.tree.item(str(show), open=True); pg._fill_node(str(show))
    a, b = str(show / "aarm_101_the_switch.avi"), str(show / "aarm_102_x.avi")
    before = len(sheet._stack)
    pg._set_typed(a, "Show S01E01", offer=False)                       # Tab on: no pop-up yet
    assert len(sheet._stack) == before
    pg._set_typed(b, "Show S01E02")                                    # stop: it asks, having learned from both
    s = list(sheet._stack)[-1]
    assert "2 renames" in " ".join(str(c.cget("text")) for c in s.body.winfo_children() if hasattr(c, "cget") and "text" in c.keys())


def test_dragging_a_file_onto_a_folder_with_the_mouse_posts_the_change_and_lets_start_run(page):
    """owner 2026-12-10: "i should be able to drag a file to a new folder, it get highlighted, post the change in name change (for name of location
    and name of file) and make start no longer greyed out". Real mouse events through every binding (the column-edge ones run first): letting go
    of a dragged file was taken for the end of a column resize, so its move never reached the Changes column and Start stayed greyed out."""
    pg, folder, _ = page
    show = str(folder / "Real Monsters")
    target = folder / "TV Shows"; target.mkdir()
    pg.reload(); pg.tree.update()
    pg.tree.item(show, open=True); pg._fill_node(show); pg.tree.update()
    f = str(folder / "Real Monsters" / "aarm_102_x.avi")
    pg.tree.see(f); pg.tree.see(str(target)); pg.tree.update()
    fx, fy, fw, fh = pg.tree.bbox(f, "#0"); tx, ty, tw, th = pg.tree.bbox(str(target), "#0")
    x0, y0, x1, y1 = fx + 40, fy + fh // 2, tx + 40, ty + th // 2
    assert not pg.do_btn.enabled, "nothing to start yet: greyed out"
    pg.tree.event_generate("<ButtonPress-1>", x=x0, y=y0); pg.tree.update()
    for k in range(1, 9):
        pg.tree.event_generate("<B1-Motion>", x=x0, y=y0 + (y1 - y0) * k // 8, state=0x100); pg.tree.update()
    assert "drop" in pg.tree.item(str(target), "tags"), "the folder under the mouse is highlighted"
    assert set(pg.tree.selection()) == {f}, "dragging over other rows does not select them"
    pg.tree.event_generate("<ButtonRelease-1>", x=x1, y=y1, state=0x100); pg.tree.update()
    assert pg.changes.get(os.path.normcase(f)) == os.path.join(str(target), "aarm_102_x.avi")
    assert pg.tree.set(f, "will") == os.path.join("TV Shows", "aarm_102_x.avi"), "the Changes column says where it goes and its name"
    assert "drop" not in pg.tree.item(str(target), "tags")
    assert f in pg.tree.selection(), "the moved file stays highlighted"
    assert pg.do_btn.enabled, "Start can be pressed"


def test_the_buttons_are_the_retro_tv_emulators_colours(isolated, tk_root):
    # owner 2026-12-10: "update the buttons to match the retro tv emulator"
    import skin, theme as T
    import performance_governor as G
    from PIL import Image
    cols = skin.emulator_colours()
    assert cols["button"] == tuple(G.COLOR_MENU_BUTTON) and cols["go"] == tuple(G.COLOR_MENU_ON_GREEN) and cols["danger"] == tuple(G.COLOR_BUTTON_CLOSE)
    pic = skin.stretch(skin.src("button"), 200, 40, False, 0.42)
    def mean(im):
        px = [p for p in im.getdata() if p[3] > 200]
        return tuple(sum(p[i] for p in px) / len(px) for i in range(3))
    blue, red, picked = mean(skin._tint(pic, ("button",))), mean(skin._tint(pic, ("danger",))), mean(skin._tint(pic, ("tab", T.PALETTE["border"])))
    assert blue[2] > blue[0] and red[0] > red[2], "blue buttons, red danger buttons"
    assert sum(picked) < sum(blue) / 2, "the picked tab is the near-black button"
    b = T.Button(tk_root, "X", kind="tab"); b.set_active(True)
    assert b.cget("fg") == "#ffffff"


def test_the_scrapers_tab_shows_the_covers_of_the_part_picked(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "space out the scraper buttons some and add a viewing window to see the images"
    import scrapers_page as SP, queue, theme as T, tkinter as tk
    from PIL import Image
    main = tmp_path / "assets" / "images" / "boxart"
    for d, n in (("DVDs", 3), ("CDs", 2)):
        (main / d).mkdir(parents=True)
        for i in range(n): Image.new("RGB", (60, 90), (40 * i, 80, 120)).save(main / d / ("c%d.png" % i))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    f = tk.Frame(tk_root); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win())
        monkeypatch.setattr(pg.sc, "main_dir", lambda: str(tmp_path / "assets"))
        pg.show("Videos"); _settle(pg, tk_root)
        assert len(pg.viewer.paths) == 3 and pg.viewer.winfo_manager()
        assert pg.viewer._sel in pg.viewer.paths and pg.viewer._big is not None
        pg.show("Music"); _settle(pg, tk_root)
        assert len(pg.viewer.paths) == 2
        pg.show("Captions"); _settle(pg, tk_root)
        assert not pg.viewer.holder.winfo_manager() and not pg.viewer.big_frame.winfo_manager(), "captions have no pictures: only the list"
        texts = [w.cget("text") for w in pg.viewer.winfo_children() if "text" in w.keys()]
        assert all(not t for t in texts), "the viewing window adds no words"
        assert SP.BUTTON_GAP == 12 and SP.ROW_GAP == 8
    finally:
        f.destroy()


def test_add_folder_sorts_the_folders_roms_at_once_and_scrape_fetches_the_covers(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "it only shows consoles for the roms it finds ... so if a console is off but it finds roms for it, they will show up", "add folder should be first option", "adding a folder would scrap roms for each console to scrape for images. should use the same as when add roms sorts the roms", then "if we have a start scan to scan the folder for roms, which should be greyed out if the folder is preselected bc it has that info, where is the scrap button"; owner 2026-12-12: "make add folder scan, make on open scan"
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json, sheet
    (tmp_path / "assets" / "roms" / "A2600").mkdir(parents=True)
    (tmp_path / "assets" / "roms" / "A2600" / "Pitfall.a26").write_text("x")
    old = tmp_path / "old roms"; old.mkdir()
    (tmp_path / "retro_config.json").write_text(json.dumps({"config": {"consoles_enabled": {"SNES": True}, "fe_last_cwd": {"scan_for_roms": str(old)}}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    drop = tmp_path / "drop"
    for sub, name in (("Nintendo NES", "Zelda.nes"), ("Genesis", "Sonic.md"), ("Genesis/saves", "skip.md"), ("Junk", "readme.txt")):
        (drop / sub).mkdir(parents=True, exist_ok=True); (drop / sub / name).write_text("x")
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    f = tk.Frame(tk_root); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win()); _settle(pg, tk_root)
        assert pg.consoles == ["A2600"], "only consoles with ROMs, on or off (SNES is on but has none)"
        remove = pg._folder_rows["Games"]
        assert not remove.enabled, "owner 2026-12-12: REMOVE FOLDER is lit only while an added folder's own row is picked"
        assert pg.scrape_btn.cget("text") == "SCRAPE ALL" and pg.scrape_btn.enabled
        monkeypatch.setattr(sheet, "choose_folders", lambda win, title, got, start=None: got([str(drop)]))
        pg._add_folder("Games")
        assert pg.sc.part_folders("Games") == [str(drop)] and pg.running, "ADD FOLDER puts the folder on the list and looks through it at once"
        end = time.time() + 10
        while pg.running and time.time() < end:
            while not pg.win.q.empty():
                kind, (fn,) = pg.win.q.get(); fn()
            tk_root.update(); time.sleep(0.02)
        while not pg.win.q.empty():
            kind, (fn,) = pg.win.q.get(); fn()
        assert pg.consoles == ["A2600", "NES", "GENESIS"], pg.consoles
        assert sorted(g[1] for g in pg.sc.games(["GENESIS"])) == ["Sonic"], "never a ROM inside a skipped folder"
        scraped = []
        monkeypatch.setattr(pg.sc, "scan_games", lambda scope, p, s, *a: scraped.append(sorted(scope)) or (0, 0, {}))
        _settle(pg, tk_root)
        pg._pick_console(1); pg.scrape_btn._click()
        end = time.time() + 5
        while not scraped and time.time() < end:
            tk_root.update(); time.sleep(0.02)
        assert scraped == [["NES"]], "SCRAPE fetches the covers of the console picked"
    finally:
        f.destroy()


def test_add_folder_and_scan_for_roms_sort_with_the_same_code():
    import game_library, inspect
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "modules", "game_deck.py"), encoding="utf-8").read()
    assert "_game_library.find_roms_by_console(" in src and "def _iter_matched_folders" not in src
    from tools import scrapers as SC
    assert "game_library.find_roms_by_console(" in inspect.getsource(SC.sort_folder)


def test_games_source_and_consoles_share_a_row_and_the_four_buttons_are_centred(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-13 (a picture): "make the buttons in the order you see in the image. make the text bigger to match the image for the Source:, Consoles:, type title text for the options. after making all the console, source, location, etc 2 rows instead of 3"
    import scrapers_page as SP, queue, theme as T, tkinter as tk
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry("1400x600")
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win())
        for _ in range(10): top.update(); time.sleep(0.02)
        loc, con = pg._folder_rows["Games"].master, pg.all_btn.master
        src, scr = pg.r_libretro.master, pg.scrape_btn.master
        texts = lambda g: [c.cget("text") for c in g.winfo_children()]
        assert texts(loc) == ["Location:", "ADD FOLDER", "REMOVE FOLDER"]
        assert texts(con)[:3] == ["Consoles:", "ALL CONSOLES", "ONE CONSOLE"] and len(texts(con)) == 6, "then the arrows round the console"
        assert texts(src) == ["Source:", "LIBRETRO THUMBNAILS", "SCREENSCRAPER"]
        assert texts(scr) == ["Scrape:", "SCRAPE ALL", "HIDE", "UNHIDE"], "owner 2026-12-10: no SEARCH BY HAND; owner 2026-12-12: HIDE and UNHIDE for START SCAN and IGNORE"
        for g in (loc, con, src, scr):
            name = g.winfo_children()[0]
            assert name.kind == "heading" and name.cget("fg") == T.PALETTE["title"], "gold, bigger than a button's words"
        assert T.Label.SIZES["heading"] > 11
        assert loc.master is con.master and src.master is scr.master and loc.master is not src.master, "two rows"
        assert abs(loc.winfo_rooty() + loc.winfo_height() // 2 - con.winfo_rooty() - con.winfo_height() // 2) <= 3 and con.winfo_rootx() > loc.winfo_rootx() + loc.winfo_width()
        assert src.winfo_rooty() > loc.winfo_rooty() + loc.winfo_height() - 2, "Source and Scrape under Location and Consoles"
        assert len([c for c in pg.parts["Games"].winfo_children() if getattr(c, "_groups", None)]) == 2, "owner 2026-12-13: 2 rows instead of 3 (CLEAR COVER ART is at the window's bottom left; this stand-in window has no bottom row)"
        # owner 2026-12-12: "they should have the same gap on the left, right and inbetween them. its called evenly spaced out"
        for a, b in ((loc, con), (src, scr)):
            row = a.master
            left_gap = a.winfo_rootx() - row.winfo_rootx()
            right_gap = row.winfo_rootx() + row.winfo_width() - (b.winfo_rootx() + b.winfo_width())
            between = b.winfo_rootx() - (a.winfo_rootx() + a.winfo_width())
            assert abs(left_gap - right_gap) <= 3 and abs(between - left_gap) <= 3, (left_gap, between, right_gap)
        top.geometry("1150x600")
        for _ in range(10): top.update(); time.sleep(0.02)
        a, b = src, scr; row = a.master
        left_gap = a.winfo_rootx() - row.winfo_rootx(); right_gap = row.winfo_rootx() + row.winfo_width() - (b.winfo_rootx() + b.winfo_width())
        assert abs(left_gap - right_gap) <= 3 and right_gap >= 0, "narrower: still evenly spaced, nothing cut off"
        top.geometry("1400x600")
        for _ in range(10): top.update(); time.sleep(0.02)
        row = pg.parts["Games"].winfo_children()[-1]
        # owner 2026-12-10: "move clear cover art to the right side and add our standard, yes/no are you sure pop up from retro tv emulator"
        clear = pg.clear_btn
        assert clear.cget("text") == "CLEAR COVER ART" and abs((clear.winfo_rootx() + clear.winfo_width()) - (row.winfo_rootx() + row.winfo_width())) <= 2, "at the row's right end"
        import sheet
        asked = []
        monkeypatch.setattr(sheet, "yes_no", lambda win, title, on_yes, on_no=None: asked.append(title))
        clear._click()
        assert asked == ["ARE YOU SURE?"]
    finally:
        top.destroy()


def test_the_left_and_right_buttons_are_the_retro_tv_emulators_page_arrow(isolated, tk_root, monkeypatch):
    # owner 2026-12-10: "those left and right arrows should be our arrows from the retro tv emulator. see the channels tab, the button that reveals more channels"
    import skin, theme as T, glob
    app = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    monkeypatch.setenv("RTVE_PROJECT", app); skin._arrow_raw.clear()
    assert skin.arrow_picture() is not None, "assets/images/controls/console_arrow.png"
    b = T.Button(tk_root, "", arrow="right"); assert b.arrow == "right" and b.cget("image")
    plain = skin.button_image(("button",), 60, 38); arrowed = skin.arrow_button_image(("button",), 60, 38, "right")
    assert plain is not arrowed
    src = open(os.path.join(app, "scripts", "organizer", "ui", "scrapers_page.py"), encoding="utf-8").read()
    assert '"◄"' not in src and '"►"' not in src and src.count('arrow="left"') == 2 and src.count('arrow="right"') == 2, "the consoles and the big picture's pick of several"
    skin._arrow_raw.clear()



def test_a_game_not_found_is_tagged_and_can_be_scraped_again_by_a_name_typed_above_the_list(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "add a spot above the list where the name selected or being scrapped lives. with a tag next to it in the list below that says to the right of it in red text not found. you can click on it and rename it right above the list and hit a button to the right of that name that says scrape"
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json
    (tmp_path / "assets" / "roms" / "A2600").mkdir(parents=True)
    for n in ("Pitfall", "Adventure"): (tmp_path / "assets" / "roms" / "A2600" / (n + ".a26")).write_text("x")
    (tmp_path / "retro_config.json").write_text(json.dumps({"config": {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry("1200x700")
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win())
        import cover_art
        monkeypatch.setattr(cover_art, "box_art_names", lambda main, console: ["Pitfall! (USA)"])
        monkeypatch.setattr(cover_art, "fetch_cover", lambda main, console, game, pick: False)
        r = pg.sc.scan_games(["A2600"], current=lambda c, g: None)
        assert pg.sc.not_found("A2600", "Adventure") and pg.sc.not_found("A2600", "Pitfall")
        pg._show_covers(); _settle(pg, top)
        cv = pg.viewer.games_cv
        texts = [cv.itemcget(i, "text") for i in cv.find_all() if cv.type(i) == "text"]
        # owner 2026-12-10: "change not found red button in the scraper to a red change button instead, so they know to click it", "make all unscanned names that show up start with the red change button"
        assert texts.count("CHANGE") == 2 and "NOT FOUND" not in texts, "a red CHANGE button on each game with no cover"
        assert not any(pg.viewer._flags.values())
        i = [g[1] for g in pg.viewer._games].index("Pitfall"); pg.viewer._select(i)
        assert pg.viewer.name_e.get() == "Pitfall", "the game picked is in the box above the list"
        # owner 2026-12-10: "if i click on the name and it dont have an image, it should show no image in the right single image , blank box that says \"Not Found\""
        assert pg.viewer._mode == "notfound" and pg.viewer.box.winfo_manager()
        assert [pg.viewer.box.itemcget(k, "text") for k in pg.viewer.box.find_all() if pg.viewer.box.type(k) == "text"] == ["Not Found"]
        got = []; real_give = pg.sc.give_game_cover
        monkeypatch.setattr(pg.sc, "give_game_cover", lambda console, game, name=None, **k: got.append((game, name)) or True)
        pg.viewer.name_e.delete(0, "end"); pg.viewer.name_e.insert(0, "Pitfall!")
        pg.viewer._scrape_named()
        assert pg.viewer._mode == "busy", "the buffer wheel turns on the black box while it is scraped"
        end = time.time() + 5
        while pg.running and time.time() < end:
            while not pg.win.q.empty():
                kind, (fn,) = pg.win.q.get(); fn()
            top.update(); time.sleep(0.02)
        while not pg.win.q.empty():
            kind, (fn,) = pg.win.q.get(); fn()
        assert got == [("Pitfall", "Pitfall! (USA)")], "the cover is looked up by the name typed and kept as the game's own"
        assert not pg.sc.not_found("A2600", "Pitfall") and pg.sc.not_found("A2600", "Adventure")
        # owner 2026-12-10: "for successful ones should be a change button that is green and the not found is a red button. they can be clicked on to open a shared file explorer ... and selected a saved image that gets copied over to the right folder"
        from PIL import Image
        pic = tmp_path / "mine.png"; Image.new("RGB", (40, 60), (200, 30, 30)).save(pic)
        import sheet
        monkeypatch.setattr(sheet, "choose_files", lambda win, title, got, patterns=(), **k: got(str(pic)))
        monkeypatch.setattr(pg.sc, "give_game_cover", real_give)
        i = [g[1] for g in pg.viewer._games].index("Adventure")
        x0, y0, x1, y1, j = next(b for b in pg.viewer._buttons_at if b[4] == i)
        class E: pass
        e = E(); e.x, e.y = (x0 + x1) // 2, (y0 + y1) // 2 - int(pg.viewer.games_cv.canvasy(0))
        pg.viewer._click_game(e)
        end = time.time() + 5
        while pg.running and time.time() < end:
            while not pg.win.q.empty():
                kind, (fn,) = pg.win.q.get(); fn()
            top.update(); time.sleep(0.02)
        while not pg.win.q.empty():
            kind, (fn,) = pg.win.q.get(); fn()
        _settle(pg, top)
        cover = pg.sc.game_cover("A2600", "Adventure")
        assert cover and os.path.dirname(cover).endswith(os.path.join("boxart", "shared")), "kept once in boxart/shared (owner 2026-12-12)"
        assert os.path.isfile(str(tmp_path / "assets" / "images" / "boxart" / "A2600" / "Adventure.same")), "the game's cover folder points at it"
        assert not pg.sc.not_found("A2600", "Adventure")
        assert pg.viewer._flags.get(("A2600", "Adventure", str(tmp_path / "assets" / "roms" / "A2600" / "Adventure.a26"))), "a green CHANGE button once it has a cover"
    finally:
        top.destroy()



def test_videos_and_music_list_what_they_find_and_hide_hides_it_here_and_in_retro_tv(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "it should list all those videos it finds in the scrapper automaticly. you can then ignore the ones you dont want to show up in your dvd list", "music will work the same way", "the hide is to hide it from this list and the retro tv emulator list", found on "Every drive"
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json, ignored_media
    (tmp_path / "assets").mkdir(); (tmp_path / "retro_config.json").write_text(json.dumps({"config": {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    vids = tmp_path / "vids"
    for rel in ("Show/Season 1/Show S01E01.mp4", "Flubber (1997).mkv", "Old Movie/VIDEO_TS/VTS_01_1.VOB", "Old Movie/VIDEO_TS/VTS_01_2.VOB", "notes.txt", "Music/Album/01 Song.mp3", "Music/Album/02 Song.mp3"):
        (vids / rel).parent.mkdir(parents=True, exist_ok=True); (vids / rel).write_text("x")
    _look_in(monkeypatch, vids)
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry("1200x700")
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win())
        pg.sc.find_videos(roots=[str(vids)]); pg.sc.find_cds(roots=[str(vids)])
        names = sorted(i[1] for i in pg.sc.video_items())
        assert names == ["Flubber (1997)", "Old Movie", "Show S01E01"], "videos and a DVD backup as one, nothing else"
        assert [i[1] for i in pg.sc.cd_items()] == ["Album"]
        pg.show("Videos"); _settle(pg, top)
        assert sorted(g[1] for g in pg.viewer._games) == names and pg.viewer.list_box.winfo_manager()
        texts = [b.cget("text") for b in pg.parts["Videos"].winfo_children()[-1].winfo_children()[0].winfo_children()]
        assert texts == ["Scrape:", "SCRAPE ALL", "HIDE", "UNHIDE"]
        pg.viewer.pick_named("DVD", "Flubber (1997)"); pg._hide(); _settle(pg, top)
        flubber = next(g for g in pg.viewer._games if g[1] == "Flubber (1997)")
        assert flubber in pg.viewer._hidden, "owner 2026-12-12: HIDE greys it out in this list with HIDDEN in place of CHANGE"
        assert "Flubber (1997)" not in [i[1] for i in pg.sc.video_items()], "and SCRAPE passes it over"
        pg.show("Videos"); _settle(pg, top)
        assert flubber in pg.viewer._hidden, "opening Videos looks again and leaves it hidden"
        assert ignored_media.path_ignored(str(tmp_path / "assets"), str(vids / "Flubber (1997).mkv")), "and Retro TV's DVD list reads the same list"
        pg.show("Music"); _settle(pg, top)
        pg.viewer.pick_named("CD", "Album"); pg._hide(); _settle(pg, top)
        assert pg.viewer._hidden == set(pg.viewer._games) and ignored_media.path_ignored(str(tmp_path / "assets"), str(vids / "Music" / "Album"))
    finally:
        top.destroy()


def test_hide_in_games_hides_the_game_here_and_from_retro_tvs_game_list(isolated, tk_root, tmp_path, monkeypatch):
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json, game_library
    (tmp_path / "assets" / "roms" / "A2600").mkdir(parents=True)
    for n in ("Pitfall", "Adventure"): (tmp_path / "assets" / "roms" / "A2600" / (n + ".a26")).write_text("x")
    (tmp_path / "retro_config.json").write_text(json.dumps({"config": {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry("1200x700")
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win()); _settle(pg, top)
        pg.viewer.pick_named("A2600", "Pitfall"); pg.game_hide_btn._click(); _settle(pg, top)
        assert [g[1] for g in pg.viewer._games if g not in pg.viewer._hidden] == ["Adventure"], "owner 2026-12-12: it stays in this list, greyed"
        assert [g[1] for g in game_library.games(str(tmp_path / "assets"), ["A2600"])] == ["Adventure"], "Retro TV's list leaves it out too"
    finally:
        top.destroy()


def test_the_sliders_have_borders_the_name_row_a_line_under_it_and_the_list_a_line_by_its_buttons(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "did you add the border lines from my image to border he sliders, so you can adjust the second slider not to go so low or so high going outside its border", "and border in where you type in the name and its button"
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json
    (tmp_path / "assets" / "roms" / "A2600").mkdir(parents=True); (tmp_path / "assets" / "roms" / "A2600" / "Pitfall.a26").write_text("x")
    (tmp_path / "retro_config.json").write_text(json.dumps({"config": {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry("1270x700")
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win())
        _settle(pg, top)
        for _ in range(15): top.update(); time.sleep(0.02)
        v = pg.viewer
        name_box = v.name_e.master
        # owner 2026-12-11 (a screenshot): the name box and its SCRAPE have no box of their own; one line runs under them from the window's edge to the slider's
        assert int(name_box.cget("highlightthickness")) == 0, "no box round the name and its SCRAPE"
        line = v.name_line
        assert line.cget("bg") == T.PALETTE["border"] and line.winfo_height() == 1
        assert abs(line.winfo_rootx() - v.list_box.winfo_rootx()) <= 1, "it reaches the window's edge"
        assert abs(line.winfo_rootx() + line.winfo_width() - v.list_slider.winfo_rootx()) <= 1, "and the slider's line"
        assert line.winfo_rooty() > name_box.winfo_rooty() + name_box.winfo_height() - 1, "under the name row"
        assert not hasattr(SP.Viewer, "_bordered")
        # and a line left of the CHANGE buttons, the names going behind it
        v.set_games([("game", "A Really Long Game Name That Runs Right Into The Buttons", "/x")], {}, kind="Games")
        for _ in range(5): top.update(); time.sleep(0.02)
        cv = v.games_cv
        lines = [i for i in cv.find_all() if cv.type(i) == "line" and cv.itemcget(i, "fill") == T.PALETTE["border"]]
        assert len(lines) == 1, "one line down the list"
        x = cv.coords(lines[0])[0]
        x0 = v._buttons_at[0][0]
        assert x < x0, "left of the CHANGE buttons"
        name = [i for i in cv.find_all() if cv.type(i) == "text" and cv.itemcget(i, "text").startswith("A Really")][0]
        covers = [i for i in cv.find_all() if cv.type(i) == "rectangle" and cv.coords(i)[0] >= x]
        assert covers and all(i > name for i in covers), "the column is painted over the name: it goes behind the line"
        # owner 2026-12-10, then: "the top of the slicer border is the top and bottom of the border it already sits on. you moved the left slider under scrape button, should be beside it. then they should stretch to the top and bottom with border on each side"
        for place in (v.list_slider, v.covers_slider):
            assert abs(place.winfo_rooty() - v.winfo_rooty()) <= 2 and abs(place.winfo_height() - v.winfo_height()) <= 3, "the window's whole height"
            lines = [w for w in place.winfo_children() if w.cget("bg") == T.PALETTE["border"]] + [w for g in place.winfo_children() for w in g.winfo_children() if w.cget("bg") == T.PALETTE["border"]]
            assert len(lines) == 2, "a line down each side"
        assert v.list_slider.winfo_rootx() > name_box.winfo_rootx() + name_box.winfo_width() - 2, "beside the name box, not under it"
    finally:
        top.destroy()


def test_only_the_list_is_dragged_wider_or_narrower_by_the_line_right_of_its_slider(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "then they should stretch to the top and bottom with border on each side", "then add dragging it open and closed more for each area"
    # owner 2026-12-12: "make it not be able to be dragged. only the left side can be dragged"
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json, config as C
    from PIL import Image
    (tmp_path / "assets" / "roms" / "A2600").mkdir(parents=True); (tmp_path / "assets" / "roms" / "A2600" / "Pitfall.a26").write_text("x")
    box = tmp_path / "assets" / "images" / "boxart" / "A2600"; box.mkdir(parents=True)
    for i in range(9): Image.new("RGB", (60, 90), (20 * i, 80, 120)).save(box / ("c%d.png" % i))
    (tmp_path / "retro_config.json").write_text(json.dumps({"config": {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry("1270x700")
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win())
        for _ in range(15): top.update(); time.sleep(0.02)
        _settle(pg, top)
        v = pg.viewer
        for slider_area in (v.list_box, v.holder):
            assert slider_area.winfo_height() >= v.winfo_height() - 4, "the slider's place is the window's whole height"
        class E: pass
        def drag(area, dx):
            e = E(); e.x_root = 500; v._drag_start(area, e); e2 = E(); e2.x_root = 500 + dx; v._drag_to(area, e2); v._drag_end(area)
            for _ in range(5): top.update()
        before = v.list_box.winfo_width(); drag(v.list_box, 120)
        assert v.list_box.winfo_width() == before + 120 and C.get("scrapers.view_widths")["list"] == before + 120
        cols = lambda: len({round(x0) for x0, *_r in v._spots})
        assert cols() == SP.COVERS_COLUMNS, "the covers area is always this many covers wide"
        _left, grip = v.covers_slider.winfo_children()[:2]                      # (the slider's left line and the grip with its right line)
        assert not grip.bind("<ButtonPress-1>") and not any(c.bind("<ButtonPress-1>") for c in grip.winfo_children()), "its line is not dragged"
        lgrip = v.list_slider.winfo_children()[1]
        assert lgrip.bind("<ButtonPress-1>"), "the list's line still drags"
        drag(v.list_box, -5000)
        assert v.list_box.winfo_width() == SP.AREA_LIMITS["list"][0], "never narrower than its least"
    finally:
        top.destroy()


def test_the_games_videos_music_and_captions_tabs_are_centred(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "center the game, videos, music, and captions tabs"
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json
    (tmp_path / "assets").mkdir(); (tmp_path / "retro_config.json").write_text(json.dumps({"config": {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry("1200x600")
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win())
        for _ in range(10): top.update(); time.sleep(0.02)
        tabs = pg.part_btns["Games"].master; row = tabs.master
        assert [b.cget("text") for b in tabs.winfo_children()] == ["Games", "Videos", "Music", "Captions"]
        left = tabs.winfo_rootx() - row.winfo_rootx(); right = row.winfo_rootx() + row.winfo_width() - (tabs.winfo_rootx() + tabs.winfo_width())
        assert abs(left - right) <= 3, (left, right)
    finally:
        top.destroy()


def _look_in(monkeypatch, *roots):
    """the look on opening Videos, Captions or Music goes through these folders only (never the test computer's drives)"""
    from tools import scrapers as S
    monkeypatch.setattr(S, "_search_roots", lambda player: ([str(r) for r in roots], []))


def _page(tk_root, tmp_path, monkeypatch, geometry="1400x760", config=None):
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json
    (tmp_path / "assets").mkdir(exist_ok=True)
    (tmp_path / "retro_config.json").write_text(json.dumps({"config": config or {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    _look_in(monkeypatch)
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry(geometry)
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    pg = SP.ScrapersPage(f, Win()); _settle(pg, top)
    return pg, top


def test_the_list_is_worked_out_away_from_the_window_and_draws_only_the_rows_in_sight(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "it went not responding and never recovered": the window never waits for the list, and thousands of items draw only the rows in sight
    import config as C
    pg, top = _page(tk_root, tmp_path, monkeypatch)
    try:
        vids = tmp_path / "v"; vids.mkdir()
        paths = []
        for k in range(3000):
            p = vids / ("Film %04d (1990).mkv" % k); p.write_text("x"); paths.append(str(p))
        C.set("scrapers.found_videos", paths); _look_in(monkeypatch, vids)
        slow = pg.sc.video_items
        monkeypatch.setattr(pg.sc, "video_items", lambda with_hidden=False: (time.sleep(0.6), slow())[1])
        t = time.time(); pg.show("Videos"); took = time.time() - t
        assert took < 0.3, "show() came back at once (%.2f s)" % took
        _settle(pg, top)
        assert len(pg.viewer._games) == 3000
        cv = pg.viewer.games_cv
        drawn = [cv.itemcget(k, "text") for k in cv.find_all() if cv.type(k) == "text" and cv.itemcget(k, "text") != "CHANGE"]
        assert 0 < len(drawn) < 60, "only the rows in sight are drawn (%d)" % len(drawn)
        cv.yview_moveto(0.5); top.update(); top.update_idletasks(); top.update()
        later = [cv.itemcget(k, "text") for k in cv.find_all() if cv.type(k) == "text" and cv.itemcget(k, "text") != "CHANGE"]
        assert later and later != drawn and any("15" in t for t in later), "scrolled: the rows there are drawn"
    finally:
        top.destroy()


def test_videos_and_captions_fold_series_like_the_file_explorer_and_share_one_list(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "captions should be pulling the same list as videos. and they should resemble the file explorer from organizer so that the series are not just a big open list of names"
    # owner 2026-12-12: "i want the list to run like the file explorer in organizer like requested so that the names are not just one long list unless thats how the folder is setup"
    vids = tmp_path / "v"
    files = ["TV/Aladdin/Aladdin Season 1/Aladdin S01E01.mkv", "TV/Aladdin/Aladdin Season 1/Aladdin S01E02.mkv", "TV/Aladdin/Aladdin Season 2/Aladdin S02E01.mkv",
             "TV/Aladdin/Aladdin Season 10/Aladdin S10E01.mkv", "Flubber (1997).mkv", "Hook (1991).mkv"]
    for rel in files: (vids / rel).parent.mkdir(parents=True, exist_ok=True); (vids / rel).write_text("x")
    pg, top = _page(tk_root, tmp_path, monkeypatch)
    try:
        pg.sc.find_videos(roots=[str(vids)]); _look_in(monkeypatch, vids)
        tree = pg.sc.folder_tree(pg.sc.video_items())
        assert [r[0] for r in tree] == ["folder", "item", "item"] and tree[0][2] == "TV" and tree[0][4] == 4, "the folders on disk, folders first"
        aladdin = tree[0][3][0]
        assert aladdin[2] == "Aladdin" and [r[2] for r in aladdin[3]] == ["Aladdin Season 1", "Aladdin Season 2", "Aladdin Season 10"], "2 before 10"
        pg.show("Videos"); _settle(pg, top)
        v = pg.viewer
        assert [r[0] for r in v._rows] == ["group", "item", "item"], "a folder is closed until it is opened"
        class E: pass
        e = E(); e.x, e.y = 20, SP_ROW() // 2; v._click_game(e); top.update()
        assert [r[0] for r in v._rows] == ["group", "group", "item", "item"], "opened: what is in it"
        v.pick_named("DVD", "Aladdin S02E01"); top.update()
        assert v.picked()[1] == "Aladdin S02E01" and str(vids / "TV/Aladdin/Aladdin Season 2") in v._open, "a pick opens its folders"
        pg.show("Captions"); _settle(pg, top)
        assert sorted(g[1] for g in v._games) == sorted(g[1] for g in pg.sc.video_items()), "the same list as Videos"
        assert all(g[0] == "CAPTIONS" for g in v._games) and not v._buttons_at, "no cover buttons for captions"
        texts = [b.cget("text") for b in pg.parts["Captions"].winfo_children()[-1].winfo_children()[1].winfo_children()]
        assert texts == ["Scrape:", "SCRAPE ALL"], "owner 2026-12-12: no START SCAN; Captions is the Videos list, so it has no HIDE of its own"
    finally:
        top.destroy()


def test_a_flat_folder_stays_one_list_and_games_and_cds_show_their_folders(isolated):
    # owner 2026-12-12: "... so that the names are not just one long list unless thats how the folder is setup"
    from tools import scrapers as S
    flat = [("NES", "Zelda", "/roms/NES/Zelda.nes"), ("NES", "Metroid", "/roms/NES/Metroid.nes")]
    assert S.folder_tree(flat) == [("item", flat[1]), ("item", flat[0])], "one folder on disk: one list, by name"
    nested = flat + [("NES", "Mario Hack", "/roms/NES/Hacks/Mario Hack.nes")]
    tree = S.folder_tree(nested)
    assert [r[0] for r in tree] == ["folder", "item", "item"] and tree[0][2] == "Hacks" and tree[0][4] == 1
    cds = [("CD", "Abbey Road", "/music/Beatles/Abbey Road"), ("CD", "Help", "/music/Beatles/Help"), ("CD", "Thriller", "/music/Jackson/Thriller"), ("CD", "Audio CD", os.sep)]
    tree = S.folder_tree(cds)
    assert [(r[0], r[2] if r[0] == "folder" else r[1][1]) for r in tree] == [("folder", "Beatles"), ("folder", "Jackson"), ("item", "Audio CD")], "a CD in its artist's folder, a disc in a drive loose"


def SP_ROW():
    import scrapers_page as SP
    return SP.GAME_ROW_PX


def test_the_drive_walk_leaves_out_windows_and_the_programs(isolated, tmp_path):
    from tools import scrapers as S
    for rel in ("Windows/System32/clip.mp4", "Program Files/App/intro.mp4", "Users/me/AppData/Local/x.mp4", "Users/me/Videos/Hook (1991).mkv",
                "ProgramData/a.mp4", "$Recycle.Bin/b.mp4", "Music/Windows/Album/01.mp3", "Music/Album/01.mp3"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True); (tmp_path / rel).write_text("x")
    assert [os.path.basename(p) for p in S.find_videos(roots=[str(tmp_path)])] == ["Hook (1991).mkv"]
    assert [os.path.basename(p) for p in S.find_cds(roots=[str(tmp_path)])] == ["Album"]


def test_one_console_and_the_arrows(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "add a button next to all consoles named one console. make the console names a button to select if that one console is selected. so you can still navigate and look at other consoles with the arrows and not stop the scrapping process", "the middle area with the images in them, should not be ever image, just the images of the console listed above"
    from PIL import Image
    for console, game in (("NES", "Zelda.nes"), ("SNES", "Mario.sfc")):
        (tmp_path / "assets" / "roms" / console).mkdir(parents=True); (tmp_path / "assets" / "roms" / console / game).write_text("x")
        box = tmp_path / "assets" / "images" / "boxart" / console; box.mkdir(parents=True)
        Image.new("RGB", (60, 90), (10, 80, 120)).save(box / (os.path.splitext(game)[0] + ".png"))
    pg, top = _page(tk_root, tmp_path, monkeypatch)
    try:
        assert pg.consoles == ["NES", "SNES"] and pg.scope_one is None and pg.all_btn.active
        assert [b.cget("text") for b in pg._console_part.winfo_children()][:3] == ["Consoles:", "ALL CONSOLES", "ONE CONSOLE"]
        assert [g[1] for g in pg.viewer._games] == ["Zelda"] and [os.path.basename(p) for p in pg.viewer.paths] == ["Zelda.png"], "the console shown: its games and covers only"
        pg._step_console(1); _settle(pg, top)
        assert pg.scope_one is None and pg._scope() == ["NES", "SNES"], "the arrows change only what is shown"
        assert [g[1] for g in pg.viewer._games] == ["Mario"] and [os.path.basename(p) for p in pg.viewer.paths] == ["Mario.png"]
        pg.console_btn._click(); _settle(pg, top)
        assert pg._scope() == ["SNES"] and pg.one_btn.active and pg.console_btn.active
        pg._step_console(1); _settle(pg, top)
        assert pg._scope() == ["SNES"] and not pg.console_btn.active, "browsing keeps the one picked for SCRAPE"
        pg.one_btn._click(); assert pg._scope() == ["NES"]
        pg.all_btn._click(); assert pg._scope() == ["NES", "SNES"]
    finally:
        top.destroy()


def test_scrape_one_shows_the_wheel_then_the_ones_found_to_pick_from(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "if more then one show up there, it adds our left and right arrows from above to each side of the image and a select button below the image so you can pick one", "while it scraps that single image. use our buffer circle from the retro tv emulator on the black image before it shows not found"
    import io, cover_art
    from PIL import Image
    (tmp_path / "assets" / "roms" / "NES").mkdir(parents=True); (tmp_path / "assets" / "roms" / "NES" / "Zelda.nes").write_text("x")
    ctrl = tmp_path / "assets" / "images" / "controls"; ctrl.mkdir(parents=True)
    Image.new("RGBA", (64, 64), (200, 200, 200, 255)).save(ctrl / "Glossy_Chrome_Loading_Spinner.png")
    def png(c):
        out = io.BytesIO(); Image.new("RGB", (60, 90), c).save(out, "PNG"); return out.getvalue()
    monkeypatch.setattr(cover_art, "box_art_names", lambda main, console: ["Zelda II (USA)", "Zelda (Japan)", "Legend of Zelda, The (USA)"])
    monkeypatch.setattr(cover_art, "sure_match", lambda names, words: (None, []))
    monkeypatch.setattr(cover_art, "best_matches", lambda names, words: list(names))
    monkeypatch.setattr(cover_art, "box_art_bytes", lambda console, name: png((len(name) * 7 % 255, 30, 30)))
    pg, top = _page(tk_root, tmp_path, monkeypatch)
    try:
        v = pg.viewer; v.pick_named("NES", "Zelda")
        assert v._mode == "notfound"
        v._scrape_named()
        assert v._mode == "busy" and v.box.find_withtag("wheel"), "the program's buffer wheel on the black box"
        _settle(pg, top)
        assert v._mode == "choose" and len(v._choices) == 3
        assert v.prev_btn.winfo_manager() and v.next_btn.winfo_manager() and v.select_btn.winfo_manager()
        v._step_choice(1); assert v._choice_i == 1
        v._select_choice(); _settle(pg, top)
        assert os.path.isfile(pg.sc.game_cover("NES", "Zelda")), "SELECT gave it the one shown"
        assert v._mode == "picture" and v._sel == pg.sc.game_cover("NES", "Zelda")
        monkeypatch.setattr(cover_art, "best_matches", lambda names, words: [])
        v._scrape_named(); _settle(pg, top)
        assert v._mode == "picture", "nothing found for a game that has a cover: its cover stays"
        os.remove(pg.sc.game_cover("NES", "Zelda")); pg._show_covers(); _settle(pg, top)
        v.pick_named("NES", "Zelda"); v._scrape_named(); _settle(pg, top)
        assert v._mode == "notfound", "nothing found: Not Found"
    finally:
        top.destroy()


def test_the_yes_no_popup_is_the_programs(isolated, tk_root):
    import sheet, theme as T
    class Win:
        def __init__(self): self.root = tk_root
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    said = []
    s = sheet.yes_no(Win(), "ARE YOU SURE?", lambda: said.append("yes"))
    buttons = s.buttons.winfo_children()
    assert [b.cget("text") for b in buttons] == ["NO", "YES"], "packed from the right: YES shows on the left, NO on the right"
    buttons[1]._click(); assert said == ["yes"]


def test_the_organizer_opens_on_the_tab_the_program_asked_for(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-10: "that opens the organizer to the tab you needed ... but once open you have access to all of it"
    import instance, socket, threading
    monkeypatch.setattr(instance, "tab_wanted", [""])
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(2)
    threading.Thread(target=instance._serve, args=(s,), daemon=True).start()
    instance.show_wanted.clear()
    with socket.create_connection(s.getsockname(), timeout=3) as c:
        c.sendall(b"show Scrapers:Music\n"); c.recv(64)
    assert instance.show_wanted.is_set() and instance.tab_wanted == ["Scrapers:Music"], "a second start passes its tab to the copy open"
    s.close(); instance.show_wanted.clear()
    src = open(os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "organizer", "ui", "app_window.py"), encoding="utf-8").read()
    assert "if instance.tab_wanted[0]: w.open_tab(instance.tab_wanted[0])" in src
    import app_window
    opened = []
    fake = type("W", (), {"pages": {"Organize": 1, "Scrapers": 2}, "show_page": lambda self, n: opened.append(n),
                          "scrapers": type("S", (), {"parts": {"Games": 1, "Music": 1}, "show": lambda self, p: opened.append(p)})()})()
    app_window.AppWindow.open_tab(fake, "Scrapers:Music")
    assert opened == ["Scrapers", "Music"]


def test_add_folder_adds_to_the_list_remove_folder_takes_off_a_main_folder(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-12: "make sure add folder has a remove folder next to it. and each time folder is added unless its already in a folder thats on the list, is added to the list, not replacing the list"; "each folder added is a main folder with drop down to its folders and files. to remove a folder, click on the main added folder and the remove folder will ungrey"; "when remove folder comes up, it should be red"; with none added, every drive
    import scrapers_page as SP, queue, theme as T, tkinter as tk, sheet, media_folders
    from tools import scrapers as SC
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    main = tmp_path / "main"; (main / "data").mkdir(parents=True)
    movies = tmp_path / "Movies" / "Kids"; movies.mkdir(parents=True); (movies / "Film.mkv").write_text("x")
    (tmp_path / "Movies" / "Windows").mkdir(); (tmp_path / "Movies" / "Windows" / "Hidden.mkv").write_text("x")
    shows = tmp_path / "Shows"; shows.mkdir(); (shows / "Monk.mkv").write_text("x")
    monkeypatch.setattr(SC, "main_dir", lambda: str(main))
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    f = tk.Frame(tk_root); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win()); _settle(pg, tk_root)
        remove = pg._folder_rows["Videos"]
        assert not remove.enabled and remove.kind == "danger"
        found = []
        monkeypatch.setattr(pg, "_find", lambda part: found.append(part))
        monkeypatch.setattr(sheet, "choose_folders", lambda win, title, got, start=None: got([str(tmp_path / "Movies"), str(shows)]))
        pg._add_folder("Videos")
        monkeypatch.setattr(sheet, "choose_folders", lambda win, title, got, start=None: got([str(movies)]))
        pg._add_folder("Videos")
        want = [os.path.normpath(str(tmp_path / "Movies")), os.path.normpath(str(shows))]
        assert media_folders.folders(str(main), "DVD") == want, "added to the list, not replacing it; one inside a folder on it is not added"
        assert found == ["Videos"], "owner 2026-12-12: ADD keeps each folder, DONE adds them all and they are looked through at once; one inside a folder on the list adds nothing"
        monkeypatch.setattr(SC, "drives", lambda: (["C:\\"], ["E:\\"]))
        import media as app_media
        monkeypatch.setattr(app_media, "get_disc_info", lambda root: {"has_video_ts": True})
        assert sorted(SC.find_videos()) == sorted([str(movies / "Film.mkv"), str(shows / "Monk.mkv"), "E:\\"]), "only the folders added (never Windows), and the disc in the drive"
        tree = SC.folder_tree(SC.video_items(), SC.part_folders("Videos"))
        assert [(r[0], r[2]) for r in tree if r[0] == "folder"] == [("folder", "Movies"), ("folder", "Shows")], "each added folder is a main folder"
        pg.part = "Videos"; pg.viewer._group_pick = want[1]; pg._pick_changed()
        assert remove.enabled, "an added folder's own row lights REMOVE FOLDER"
        pg.viewer._group_pick = os.path.join(want[0], "Kids"); pg._pick_changed()
        assert not remove.enabled, "a folder inside one is hidden, not removed"
        pg.viewer._group_pick = want[1]; pg._remove_folder("Videos")
        assert media_folders.folders(str(main), "DVD") == want[:1] and found[-1] == "Videos"
        pg.viewer._group_pick = want[0]; pg._remove_folder("Videos")
        assert media_folders.folders(str(main), "DVD") == [], "none left: every drive again"
    finally:
        f.destroy()


def test_the_folder_chooser_has_this_pc_above_the_drives(isolated, tk_root):
    import sheet, queue, theme as T
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    got = []
    b = sheet.choose_folder(Win(), "DVD FOLDER", got.append, this_pc=True)
    try:
        assert b.this_pc and b.tree.item(b.this_pc, "text").strip() == "This PC"
        assert all(b.tree.parent(i) == b.this_pc for i in b._paths if i != b.this_pc), "the drives sit under This PC"
        b.tree.selection_set(b.this_pc); b._picked() if hasattr(b, "_picked") else None
        b.addr.delete(0, "end"); b._ok()
        assert got == [""], "This PC answers every drive"
    finally:
        try: b.s.close()
        except Exception: pass


def test_the_scan_bar_shows_only_its_newest_step(page, tk_root, monkeypatch):
    # owner 2026-12-11: "organizer scan buffer bar is laggy" (13114 videos: one queued line per file)
    pg, folder, w = page
    from tools import tidy
    import organize_page as OP
    said = []
    monkeypatch.setattr(pg, "_say", lambda text, pct=None: said.append(pct))
    monkeypatch.setattr(pg, "_got_plan", lambda p, err: said.append("done"))
    def plan(root, o, progress):
        for i in range(1, 5001): progress("file %d" % i, i / 50.0)
        return None
    monkeypatch.setattr(tidy, "plan", plan)
    with pg.win.q.mutex: pg.win.q.queue.clear()
    pg.steps["rename"] = True
    pg.suggest()
    end = time.time() + 10
    while "done" not in said and time.time() < end:
        while not pg.win.q.empty():
            kind, (fn,) = pg.win.q.get(); fn()
        tk_root.update(); time.sleep(0.01)
    tk_root.after(OP._progress_show_ms() + 50, lambda: None); end = time.time() + 1
    while time.time() < end: tk_root.update(); time.sleep(0.01)
    shown = [p for p in said if isinstance(p, float)]
    assert len(shown) < 100, "a handful of updates, not one per file (%d)" % len(shown)
    assert shown and shown[-1] == 100.0, "the newest step is the one shown"


def test_a_start_that_ends_with_the_window_hidden_does_not_bring_it_up(page, monkeypatch):
    # owner 2026-12-11: "this happens in the background. bc it now runs in the background with it hidden"
    pg, folder, w = page
    import sheet
    shown = []
    monkeypatch.setattr(w, "show", lambda: shown.append(1))
    monkeypatch.setattr(w, "visible", False)
    before = len(sheet._stack)
    pg.show_done(True, "Done: 3 converted.")
    assert len(sheet._stack) == before and not shown


def test_unhide_is_lit_only_for_a_row_hidden_itself_and_runs_never_move_the_list(isolated, tk_root, tmp_path, monkeypatch):
    # owner 2026-12-12: "replace it with a hind and unhide button"; "click on a folder or file and hide it. it will become greyed out with a hidden tag instead of change button";
    # "i cant actually adjust anything in the list bc it keeps jumping around to what its working on"
    import scrapers_page as SP, queue, theme as T, tkinter as tk, json, config as C
    (tmp_path / "assets" / "roms" / "A2600").mkdir(parents=True)
    for n in ("Pitfall", "Adventure"): (tmp_path / "assets" / "roms" / "A2600" / (n + ".a26")).write_text("x")
    (tmp_path / "retro_config.json").write_text(json.dumps({"config": {}}))
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path)); _look_in(monkeypatch)
    class Win:
        def __init__(self): self.root, self.q = tk_root, queue.Queue()
        def _bg(self, w, inner=False): w.configure(bg=T.PALETTE["panel"])
    top = tk.Toplevel(tk_root); top.geometry("1270x700")
    f = tk.Frame(top); f.pack(fill="both", expand=True)
    try:
        pg = SP.ScrapersPage(f, Win())
        _settle(pg, top)
        btns = pg._row_btns()
        assert set(btns) == {"Games", "Videos", "Music"}
        hide, unhide = btns["Games"]
        assert not hide.enabled and not unhide.enabled, "nothing picked: both greyed"
        pg.viewer.pick_named("A2600", "Pitfall")
        assert hide.enabled and not unhide.enabled
        pg._hide(); _settle(pg, top)
        pg.viewer.pick_named("A2600", "Pitfall")
        assert unhide.enabled and not hide.enabled, "a hidden row lights UNHIDE"
        pg.running = True; pg._pick_changed()
        assert not unhide.enabled, "greyed while a look or scrape runs"
        pg.running = False; pg._pick_changed()
        unhide._click(); _settle(pg, top)
        assert not pg.viewer._hidden and sorted(g[1] for g in pg.viewer._games) == ["Adventure", "Pitfall"], "UNHIDE lists it again"
        src = open(SP.__file__, encoding="utf-8").read()
        assert "self.viewer.pick(item))" not in src and "self.viewer.pick_named(console, game))" not in src, "a run never picks in the list"
        assert src.count("def current(item): pass") == 2 and "def current(console, game): pass" in src
    finally:
        top.destroy()
