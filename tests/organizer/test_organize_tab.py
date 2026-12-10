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
    xs = {pg.folder_e.winfo_rootx(), pg.del_e.winfo_rootx(), pg.rtv_e.winfo_rootx()}
    assert len(xs) == 1                                                     # the three boxes start in the same place
    right = pg.tree.winfo_rootx() + pg.tree.winfo_width()
    for b in (pg.suggest_btn, pg.do_btn, *pg.step_btns.values()):
        assert b.winfo_rootx() + b.winfo_width() <= right + 30, b.cget("text")    # nothing runs off the right edge


def test_closed_mid_conversion_asks_to_carry_on_and_no_removes_the_half_made_copy(page):
    pg, folder, w = page
    import sheet, json
    from tools import tidy
    show = folder / "Real Monsters"; a = show / "aarm_101_the_switch.avi"
    half = show / "aarm_101_the_switch.converting.mp4"; half.write_bytes(b"half")
    p = {"id": "x", "root": str(folder), "library": str(folder), "opts": {}, "unknown": [], "notes": [], "report": [],
         "items": [{"src": str(a), "dest": str(a), "kind": "episode", "convert": "mp4", "label": "x"}]}
    tidy.save_pending(p)
    pg.offer_unfinished()
    for _ in range(60):                                          # (it checks what's already finished off to the side first)
        pg.page.update(); time.sleep(0.05)
        if list(sheet._stack): break
    s = list(sheet._stack)[-1]
    assert s.title.cget("text") == "Pick up where it left off?"
    next(b for b in s.buttons.winfo_children() if str(b.cget("text")) == "No").command()
    assert not half.exists() and a.exists()                       # the half-made copy is gone, the original untouched
    assert tidy.load_pending()[0] is None                          # and it doesn't ask again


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
    pg.rtv_e.delete(0, "end"); pg.rtv_e.insert(0, "C:/Emu"); C.set("retro_tv.project", "C:/Emu")
    pg._set_on("sort", True); pg._set_typed(a, "Typed Name", offer=False)
    pg.refresh_all()
    s = list(sheet._stack)[-1]; assert s.title.cget("text") == "Refresh everything?"
    next(b for b in s.buttons.winfo_children() if "refresh" in str(b.cget("text")).lower()).command()
    assert not pg.changes and not pg.plan and pg.folder_e.get() == "" and pg.del_e.get() == "" and not pg.root_dir
    assert not any(pg.steps.values()) and not pg.tree.get_children("")
    assert pg.rtv_e.get() == "C:/Emu"                                     # the Retro TV folder stays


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


def test_the_heading_color_carries_on_past_the_last_column(page):
    pg, folder, w = page
    pg.page.master.geometry("1600x500"); pg.tree.update()
    for c in ["#0"] + [c[0] for c in __import__("organize_page").COLS]: pg.tree.column(c, width=60)       # columns far narrower than the list
    pg.tree.update(); pg._lines(); pg.tree.update()
    f = pg._head_fill
    assert f.winfo_ismapped() and f.winfo_x() > 0 and f.winfo_width() > 100                      # a heading-colored strip fills the rest of the heading row
    assert f.cget("bg") == __import__("organize_page")._mix(__import__("theme").PALETTE["panel"], __import__("theme").PALETTE["border"], 0.22)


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


def test_an_update_stops_a_running_start_but_keeps_it_for_the_pick_up_question(page):
    pg, folder, w = page
    import jobs
    from tools import tidy
    a = folder / "Real Monsters" / "aarm_101_the_switch.avi"
    tidy.save_pending({"id": "x", "root": str(folder), "library": str(folder), "opts": {}, "unknown": [], "notes": [], "report": [],
                       "items": [{"src": str(a), "dest": str(a), "kind": "episode", "convert": "mp4"}]})
    release = __import__("threading").Event()
    def work(job):
        release.wait(10)
        if getattr(job, "stop_after", False): job.cancelled = True      # stops after the file it was on
        job.check()
    pg._job = jobs.submit("test", work, kind="tidy"); pg._busy = True
    time = __import__("time"); time.sleep(0.2)
    pg.stop_for_update()
    release.set(); jobs.wait(pg._stopping_job, 10)
    pg._job_ended(pg._stopping_job)
    assert pg._job is None and tidy.load_pending()[0] is not None          # still written down: it asks to pick up again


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


def test_theme_colors_are_remembered_without_pressing_save(isolated, tk_root, monkeypatch, tmp_path):
    import app_window as W, theme as T, tkinter as tk, json
    monkeypatch.setattr(T, "THEME_FILE", str(tmp_path / "theme.json"))
    class Fake: pass
    w = Fake(); w.root = tk_root
    w._apply_theme = W.AppWindow._apply_theme.__get__(w); w._save_theme = W.AppWindow._save_theme.__get__(w)
    w.hue_b, w.hue_bg, w.opac = tk.DoubleVar(value=0.1), tk.DoubleVar(value=0.7), tk.DoubleVar(value=0.5)
    w._apply_theme()
    for _ in range(40): tk_root.update(); time.sleep(0.02)
    assert json.load(open(tmp_path / "theme.json"))["border_hue"] == 0.1
    T.reset()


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
    assert after["res"] == before["res"] + 200 and all(after[c] == before[c] for c in ids if c != "res")
    top.geometry("900x700"); top.update(); time.sleep(0.1); pg.tree.update()      # a narrower window doesn't squeeze them either
    assert {c: int(pg.tree.column(c, "width")) for c in ids} == after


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
