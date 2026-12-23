"""What running the Organizer on real video files and a real Retro TV Emulator HUB found (2026-12-07), kept so it can't
come back: other parts were taken for extra copies, straight-numbered shows were read as season+episode, converted
originals were kept, the emulator lost show folders and extra copies' schedule rows."""
import os, json, sqlite3, time
import config as C


def _touch(p, data=b"x"):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f: f.write(data)
    return str(p)


# ---------------------------------------------------------------- extra copies: never another part or episode
def _items(paths, key):
    return [{"src": p, "kind": "movie", "dest": key + ".mkv", "final": key + ".mkv", "_key": key, "label": os.path.basename(p)}
            for p in paths]

def test_two_halves_of_a_film_are_never_extra_copies(tmp_path, monkeypatch):
    from tools import tidy
    monkeypatch.setattr(tidy, "_length", lambda p: 3600.0); monkeypatch.setattr(tidy, "_height", lambda p: 480)
    a = _touch(tmp_path / "Titanic" / "Titanic.1997.DVDRip.XviD-CD1.avi"); b = _touch(tmp_path / "Titanic" / "Titanic.1997.DVDRip.XviD-CD2.avi")
    items = _items([a, b], str(tmp_path / "Movies" / "Titanic" / "Titanic"))
    tidy.mark_duplicates(items)
    assert all(i["kind"] == "movie" for i in items)

def test_a_and_b_halves_are_never_extra_copies(tmp_path, monkeypatch):
    from tools import tidy
    monkeypatch.setattr(tidy, "_length", lambda p: 660.0); monkeypatch.setattr(tidy, "_height", lambda p: 480)
    a = _touch(tmp_path / "Rugrats" / "Rugrats S01E01A Tommy's First Birthday.mkv"); b = _touch(tmp_path / "Rugrats" / "Rugrats S01E01b Waiter.mkv")
    items = _items([a, b], "RR S01E01")
    tidy.mark_duplicates(items)
    assert all(i["kind"] == "movie" for i in items)

def test_other_numbers_in_one_folder_are_other_episodes(tmp_path, monkeypatch):
    from tools import tidy
    monkeypatch.setattr(tidy, "_length", lambda p: 1320.0); monkeypatch.setattr(tidy, "_height", lambda p: 480)
    a = _touch(tmp_path / "Pokemon" / "Pokemon - 001 - Episode.mkv"); b = _touch(tmp_path / "Pokemon" / "Pokemon - 101 - Episode.mkv")
    items = _items([a, b], "PK S01E01")
    tidy.mark_duplicates(items)
    assert all(i["kind"] == "movie" for i in items)

def test_a_real_extra_copy_still_goes_and_remembers_the_kept_one(tmp_path, monkeypatch):
    from tools import tidy
    monkeypatch.setattr(tidy, "_length", lambda p: 1320.0)
    monkeypatch.setattr(tidy, "_height", lambda p: 1080 if "Avatar" + os.sep + "101" in p else 240)
    good = _touch(tmp_path / "Avatar" / "101.mkv"); low = _touch(tmp_path / "old stuff" / "Avatar 101 (low quality).mp4")
    items = _items([good, low], "Av S01E01")
    tidy.mark_duplicates(items)
    extra = next(i for i in items if i["src"] == low)
    assert extra["kind"] == "junk" and extra["copy_of"] == good
    assert next(i for i in items if i["src"] == good)["kind"] == "movie"

def test_another_length_is_another_video(tmp_path, monkeypatch):
    from tools import tidy
    monkeypatch.setattr(tidy, "_length", lambda p: 1300.0 if "x" in os.path.basename(p) else 2600.0)
    monkeypatch.setattr(tidy, "_height", lambda p: 480)
    a = _touch(tmp_path / "A" / "Show x.mkv"); b = _touch(tmp_path / "B" / "Show.mkv")
    items = _items([a, b], "Show S01E01")
    tidy.mark_duplicates(items)
    assert all(i["kind"] == "movie" for i in items)


# ---------------------------------------------------------------- straight-numbered shows
def test_a_folder_numbered_straight_through_is_read_as_episode_counts(tmp_path):
    from tools import media as M
    d = tmp_path / "Pokemon Complete"
    for n in (1, 2, 99, 100, 101, 1000): _touch(d / f"Pokemon - {n:03d} - Episode.mkv")
    M.forget_parsed()
    assert M.counts_straight(str(d / "Pokemon - 101 - Episode.mkv"))
    p = M.parse(str(d / "Pokemon - 101 - Episode.mkv"))
    assert p["kind"] == "absolute" and p["episodes"] == [101] and p.get("season") is None
    assert M.parse(str(d / "Pokemon - 1000 - Episode.mkv"))["episodes"] == [1000]

def test_season_style_numbers_stay_season_and_episode(tmp_path):
    from tools import media as M
    d = tmp_path / "Avatar"
    for n in (101, 102, 103, 120, 201): _touch(d / f"{n}.mkv")
    M.forget_parsed()
    assert not M.counts_straight(str(d / "101.mkv"))
    p = M.parse(str(d / "101.mkv")); assert p["season"] == 1 and p["episodes"] == [1]

def test_show_folder_drops_complete_and_collection():
    from tools import media as M
    for folder, want in (("Pokemon Complete", "Pokemon"), ("Dragon Ball Collection", "Dragon Ball"),
                         ("The Office (Complete Series)", "The Office"), ("Complete Savages", "Complete Savages")):
        assert M.show_folder(os.path.join("X", folder, "a.mkv")) == want, folder

def test_without_guessit_the_number_only_episodes_are_still_read(tmp_path, monkeypatch):
    import sys
    from tools import media as M
    monkeypatch.setitem(sys.modules, "guessit", None)
    M.forget_parsed()
    p = M.parse(_touch(tmp_path / "Dragon Ball" / "Episode 97 Final Match.mkv"))
    assert p and p["kind"] == "absolute" and p["episodes"] == [97] and p["title"] == "Dragon Ball"
    M.forget_parsed()


# ---------------------------------------------------------------- converting: convert, check, delete the original, put the copy there
def test_a_checked_copy_replaces_its_original_and_the_original_is_deleted(tmp_path, monkeypatch):
    from tools import convert as V
    src = _touch(tmp_path / "Videos" / "Show" / "Show S01E01.mkv", b"original")
    order = []
    def fake_convert(job, s, to, q, share=None, dst=None, height=None):
        order.append("convert"); _touch(dst, b"copy"); return dst, "ok"
    def fake_check(a, b, h=None):
        order.append("check"); assert os.path.exists(a), "the original must still be there while the copy is checked"; return True, "ok"
    monkeypatch.setattr(V, "convert_one", fake_convert); monkeypatch.setattr(V, "check_copy", fake_check)
    out, _how = V.replace_one(None, src, "mp4", root=str(tmp_path / "Videos"), delete_to=str(tmp_path / "Delete"))
    assert order == ["convert", "check"]
    assert out.endswith("Show S01E01.mp4") and open(out, "rb").read() == b"copy"
    assert not os.path.exists(src) and not os.path.exists(tmp_path / "Delete")          # deleted, not kept in a delete folder

def test_a_copy_that_fails_its_check_is_removed_and_the_original_stays(tmp_path, monkeypatch):
    from tools import convert as V
    src = _touch(tmp_path / "Videos" / "Film.avi", b"original")
    monkeypatch.setattr(V, "convert_one", lambda job, s, to, q, share=None, dst=None, height=None: (_touch(dst, b"bad"), "ok"))
    monkeypatch.setattr(V, "check_copy", lambda a, b, h=None: (False, "✗ shorter than the original"))
    try: V.replace_one(None, src, "mp4", root=str(tmp_path / "Videos")); raise AssertionError("should have refused")
    except V.ConvertError: pass
    assert open(src, "rb").read() == b"original" and not os.path.exists(tmp_path / "Videos" / "Film.mp4")

def test_same_type_shrinking_puts_the_copy_at_the_original_name(tmp_path, monkeypatch):
    from tools import convert as V
    src = _touch(tmp_path / "Videos" / "Iron Man 3.mp4", b"1080p")
    monkeypatch.setattr(V, "convert_one", lambda job, s, to, q, share=None, dst=None, height=None: (_touch(dst, b"720p"), "ok"))
    monkeypatch.setattr(V, "check_copy", lambda a, b, h=None: (True, "ok"))
    out, _ = V.replace_one(None, src, "mp4", height=720, root=str(tmp_path / "Videos"))
    assert out == src and open(src, "rb").read() == b"720p"
    assert sorted(os.listdir(tmp_path / "Videos")) == ["Iron Man 3.mp4"]                # no ".new" copy left behind


# ---------------------------------------------------------------- the emulator follows show folders and extra copies
def test_a_show_folder_split_into_season_folders_follows_the_show(tmp_path):
    from tools import tidy
    j = os.path.join
    went = {j("D", "Avatar", "101.mkv"): j("TV", "Avatar", "Avatar Season 1", "a.mkv"),
            j("D", "Avatar", "Season 2", "205.mkv"): j("TV", "Avatar", "Avatar Season 2", "b.mkv"),
            j("D", "DB", "97.mkv"): j("TV", "DB", "DB Season 3", "c.mkv"), j("D", "DB", "153.mkv"): j("TV", "DB", "DB Season 5", "d.mkv")}
    fm = dict(tidy._folder_moves(went, [j("D", "Avatar", "Season 2"), j("D", "Avatar"), j("D", "DB")]))
    assert fm[j("D", "Avatar")] == j("TV", "Avatar") and fm[j("D", "DB")] == j("TV", "DB")

def test_two_different_shows_in_one_folder_are_not_followed(tmp_path):
    from tools import tidy
    j = os.path.join
    went = {j("D", "Mixed", "a.mkv"): j("TV", "Shows A", "A Season 1", "a.mkv"), j("D", "Mixed", "b.mkv"): j("TV", "Shows B", "B Season 1", "b.mkv")}
    assert dict(tidy._folder_moves(went, [j("D", "Mixed")])) == {}

def test_a_folder_holding_only_an_extra_copy_follows_the_kept_copy(tmp_path):
    from tools import tidy
    j = os.path.join
    went = {j("D", "Avatar", "101.mkv"): j("TV", "Av", "Av Season 1", "a.mkv"), j("D", "old", "x.mp4"): j("Delete", "old", "x.mp4")}
    fm = dict(tidy._folder_moves(went, [j("D", "old")], copies=[(j("D", "old", "x.mp4"), j("D", "Avatar", "101.mkv"))],
                                 binned=[j("D", "old", "x.mp4")]))
    assert fm[j("D", "old")] == j("TV", "Av", "Av Season 1")

def test_an_extra_copys_schedule_rows_play_the_kept_copy(tmp_path, monkeypatch):
    from tools import retro_tv_link as R
    emu = tmp_path / "RetroTV"; data = emu / "assets" / "data" / "media_library"; data.mkdir(parents=True)
    (emu / "retro_tv_emulator.py").write_text("")
    v = tmp_path / "Videos"
    kept_old, kept_new = str(v / "Avatar" / "101.mkv"), str(v / "TV" / "Av S01E01.mkv")
    extra_old, extra_bin = str(v / "old" / "Avatar 101 low.mp4"), str(tmp_path / "Delete" / "Avatar 101 low.mp4")
    _touch(kept_new); _touch(extra_bin)
    json.dump({"channels": {"5": {"files": [kept_old, extra_old]}}}, open(emu / "retro_config.json", "w"))
    db = str(data / "library.sqlite3")
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE path_keys (norm_path TEXT PRIMARY KEY, size INTEGER, mtime REAL, content_key TEXT, updated_at REAL)")
        c.execute("CREATE TABLE library (content_key TEXT PRIMARY KEY, size INTEGER)")
        c.execute("CREATE TABLE hub_schedule_row (channel TEXT, slot_key TEXT, position INTEGER, path_key TEXT, path TEXT, kind TEXT, updated_at REAL)")
        for i, p in enumerate((kept_old, extra_old)):
            c.execute("INSERT INTO path_keys VALUES (?,?,?,?,?)", (os.path.normpath(p).lower(), 1, os.path.getmtime(kept_new if i == 0 else extra_bin), f"k{i}", 0))
            c.execute("INSERT INTO hub_schedule_row VALUES ('5','sat',?,?,?,'episode',0)", (i, os.path.normpath(p).lower(), p))
    C.set("retro_tv.project", str(emu))
    monkeypatch.setattr(R, "_pending_path", lambda: str(tmp_path / "pending.json")); monkeypatch.setattr(R, "running", lambda: False)
    R.follow([[kept_old, kept_new], [extra_old, extra_bin], [extra_old, kept_new, "copy"]])
    with sqlite3.connect(db) as c:
        assert [r[0] for r in c.execute("SELECT path FROM hub_schedule_row ORDER BY position")] == [kept_new, kept_new]
        keyed = {r[0] for r in c.execute("SELECT norm_path FROM path_keys")}
    assert keyed == {os.path.normpath(kept_new).lower(), os.path.normpath(extra_bin).lower()}   # the HUB knows where each file is
    assert json.load(open(emu / "retro_config.json"))["channels"]["5"]["files"] == [kept_new, kept_new]


# ---------------------------------------------------------------- converting faster on the Arc A380 (2026-12-08)
def _film(**k):
    return dict({"duration": 7560.0, "video": "h264", "width": 1920, "height": 1080, "fps": 23.976, "audio": ["aac"],
                 "channels": [2], "subs": [], "cover": False, "bitrate": 8000, "ten_bit": False}, **k)

def test_shrinking_to_720p_stays_on_the_graphics_card(monkeypatch):
    from tools import convert as V
    monkeypatch.setitem(V._QSV, "scale", None)
    tries = V.plans("in.mp4", "out.mp4", "mp4", _film(), gpu=True, height=720)
    first = " ".join(tries[0][0] + tries[0][1])
    assert "-hwaccel qsv" in first and "scale_qsv=w=1280:h=720" in first and "h264_qsv" in first and "lanczos" not in first
    assert any("scale=-2:720" in " ".join(a) for _p, a in tries[1:])                 # the old way stays as the fallback
    assert "libx264" in " ".join(tries[-1][1])                                       # and the processor last

def test_ten_bit_films_become_eight_bit_on_the_card(monkeypatch):
    from tools import convert as V
    monkeypatch.setitem(V._QSV, "scale", None)
    first = " ".join(V.plans("in.mkv", "out.mp4", "mp4", _film(video="hevc", ten_bit=True), gpu=True, height=720)[0][1])
    assert "scale_qsv=w=1280:h=720:format=nv12" in first

def test_after_the_card_cant_resize_once_it_isnt_asked_again(monkeypatch):
    from tools import convert as V
    monkeypatch.setitem(V._QSV, "scale", False)
    tries = V.plans("in.mp4", "out.mp4", "mp4", _film(), gpu=True, height=720)
    assert not any("scale_qsv" in " ".join(a) for _p, a in tries)

def test_time_left_from_the_last_films():
    from tools import tidy as T
    assert T._time_left([], 10) == ""
    assert T._time_left([240, 240], 250) == " · about 4 min each, about 17 h left"
    assert T._time_left([30], 1) == " · about 30 s each, about under a minute left" or "30 s" in T._time_left([30], 1)

def test_renames_happen_before_the_conversions(tmp_path, monkeypatch):
    from tools import tidy as T, convert as V
    order = []
    a = _touch(tmp_path / "v" / "big.mkv"); b = _touch(tmp_path / "v" / "small.mkv")
    monkeypatch.setattr(V, "replace_one", lambda job, src, *x, **k: (order.append(("convert", os.path.basename(src))), (src, "ok"))[1])
    real_move = T.shutil.move
    monkeypatch.setattr(T.shutil, "move", lambda s, d: (order.append(("move", os.path.basename(s))), real_move(s, d))[1])
    C.set("tools.allowed_folders", [str(tmp_path)])
    items = [{"src": a, "dest": str(tmp_path / "v" / "Big.mkv"), "kind": "movie", "convert": "mp4", "height": 720, "label": "big"},
             {"src": b, "dest": str(tmp_path / "v" / "Small.mkv"), "kind": "movie", "label": "small"}]
    import jobs
    job = jobs.Job("t", lambda j: None); job.check = lambda: None
    T.run({"items": items, "root": str(tmp_path / "v"), "library": str(tmp_path / "v"), "opts": dict(T.OPTIONS, recycle=False),
           "unknown": [], "report": [], "id": "t1"}, job)
    assert order.index(("move", "small.mkv")) < order.index(("convert", "Big.mkv"))


def test_a_failed_start_up_resize_test_doesnt_stop_real_films_trying_the_card(monkeypatch):
    """the Arc A380 case: the test picture failed (resizes: false) but real films resize on the card fine"""
    from tools import convert as V, gpu as G
    monkeypatch.setitem(V._QSV, "scale", None)
    monkeypatch.setattr(G, "_caps", {"families": {"qsv": {"works": True, "resizes": False, "codecs": ["h264"], "decoders": ["h264", "hevc"]}}})
    first = " ".join(V.plans("in.mp4", "out.mp4", "mp4", _film(), gpu=True, height=720)[0][1])
    assert "scale_qsv" in first                                                     # tried on the card first
    G.forget("qsv", "resizes")                                                       # ...until a real film shows it can't
    assert not any("scale_qsv" in " ".join(a) for _p, a in V.plans("in.mp4", "out.mp4", "mp4", _film(), gpu=True, height=720))


def test_originals_can_go_to_the_delete_folder_instead_of_being_deleted(tmp_path, monkeypatch):
    from tools import convert as V
    src = _touch(tmp_path / "Videos" / "Show" / "Show S01E01.mkv", b"original")
    monkeypatch.setattr(V, "convert_one", lambda job, s, to, q, share=None, dst=None, height=None: (_touch(dst, b"copy"), "ok")[1:] and (dst, "ok"))
    monkeypatch.setattr(V, "check_copy", lambda a, b, h=None: (True, "ok"))
    out, _ = V.replace_one(None, src, "mp4", root=str(tmp_path / "Videos"), delete_to=str(tmp_path / "Delete"), originals="move")
    binned = [f for _b, _d, fs in os.walk(tmp_path / "Delete") for f in fs]
    assert not os.path.exists(src) and binned == ["Show S01E01.mkv"] and open(out, "rb").read() == b"copy"

def test_films_in_a_collection_folder_keep_their_own_names(tmp_path):
    """Owner 2026-12-22: "its searching all young guns movies inside the young guns movies folder as young guns movies, instead of young guns and young guns II like it says for the file names in the folder"."""
    from tools import media as M
    M.forget_parsed()
    for folder in ("Young Guns Movies (1988-1990)", "Young Guns Movies (1988)", "Young Guns Collection 1988-1990"):
        assert M.parse(str(tmp_path / folder / "Young Guns.mkv"))["title"] == "Young Guns"
        assert M.parse(str(tmp_path / folder / "Young Guns II.mkv"))["title"] == "Young Guns II"
    for name in ("movie.mkv", "title_t00.mkv", "Arrival.mkv"):
        p = M.parse(str(tmp_path / "Arrival (2016)" / name))
        assert (p["title"], p["year"]) == ("Arrival", 2016), name
