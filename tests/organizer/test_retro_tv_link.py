"""Moves the Organizer makes are written into the Retro TV Emulator's saved files, so channels and schedules keep playing."""
import os, time, json, sqlite3
import config as C
from tools import retro_tv_link as L

def _emulator(tmp_path):
    base = tmp_path / "RetroTVEmulator"; data = base / "assets" / "data"; (data / ".json" / "Steve").mkdir(parents=True); (data / "media_library").mkdir()
    (base / "retro_config.json").write_text(json.dumps({"folders": ["F:\\Videos\\Cartoons\\Real Monsters"], "other": "F:\\Videos\\Cartoons\\Real Monsters2"}))
    (data / ".json" / "Steve" / "channel 3.json").write_text(json.dumps({"slots": [{"file": "F:\\Videos\\Cartoons\\Real Monsters\\aarm_101.avi"},
                                                                                     {"file": "f:\\videos\\cartoons\\real monsters\\aarm_102.avi"}]}))
    db = sqlite3.connect(data / "media_library" / "library.sqlite3")
    db.execute("CREATE TABLE files (path TEXT PRIMARY KEY, seconds REAL)"); db.execute("CREATE TABLE hub (key TEXT, played INTEGER)")
    db.execute("INSERT INTO files VALUES ('F:\\Videos\\Cartoons\\Real Monsters\\aarm_101.avi', 660)")
    db.execute("INSERT INTO hub VALUES ('f:\\videos\\cartoons\\real monsters\\aarm_101.avi', 3)"); db.commit(); db.close()
    return base

def test_channels_schedules_and_hub_follow_the_moves(isolated, tmp_path):
    base = _emulator(tmp_path); C.set("retro_tv.project", str(base))
    moves = [("F:\\Videos\\Cartoons\\Real Monsters\\aarm_101.avi", "F:\\Videos\\TV Shows\\RM\\RM Season 1\\RM S01E01.mp4"),
             ("F:\\Videos\\Cartoons\\Real Monsters\\aarm_102.avi", "F:\\Videos\\TV Shows\\RM\\RM Season 1\\RM S01E02.avi"),
             ("F:\\Videos\\Cartoons\\Real Monsters", "F:\\Videos\\TV Shows\\RM")]
    msg = L.follow(moves)
    assert "Updated" in msg
    cfg = json.loads((base / "retro_config.json").read_text())
    assert cfg["folders"] == ["F:\\Videos\\TV Shows\\RM"] and cfg["other"] == "F:\\Videos\\Cartoons\\Real Monsters2"   # only whole names
    ch = json.loads((base / "assets" / "data" / ".json" / "Steve" / "channel 3.json").read_text())
    assert ch["slots"][0]["file"] == "F:\\Videos\\TV Shows\\RM\\RM Season 1\\RM S01E01.mp4"
    assert ch["slots"][1]["file"] == "f:\\videos\\tv shows\\rm\\rm season 1\\rm s01e02.avi"                    # a lower-case HUB key stays lower-case
    db = sqlite3.connect(base / "assets" / "data" / "media_library" / "library.sqlite3")
    assert db.execute("SELECT path FROM files").fetchone()[0] == "F:\\Videos\\TV Shows\\RM\\RM Season 1\\RM S01E01.mp4"
    assert db.execute("SELECT key FROM hub").fetchone()[0] == "f:\\videos\\tv shows\\rm\\rm season 1\\rm s01e01.mp4"

def test_while_it_is_open_paths_are_updated_now_and_again_after(isolated, tmp_path, monkeypatch):
    base = _emulator(tmp_path); C.set("retro_tv.project", str(base))
    monkeypatch.setattr(L, "running", lambda: True)
    assert "Updated" in L.follow([("F:\\Videos\\Cartoons\\Real Monsters", "F:\\Videos\\TV Shows\\RM")])
    assert "TV Shows" in (base / "retro_config.json").read_text() and L._load_pending()      # kept to check again after
    (base / "retro_config.json").write_text(json.dumps({"folders": ["F:\\Videos\\Cartoons\\Real Monsters"]}))   # it saved its old paths
    monkeypatch.setattr(L, "running", lambda: False)
    assert L.apply(L._load_pending()) >= 1 and "TV Shows" in (base / "retro_config.json").read_text()

def test_no_emulator_folder_set_means_nothing_happens(isolated):
    C.set("retro_tv.project", "")
    assert L.follow([("a", "b")]) == ""

def test_folders_that_moved_whole_are_found(isolated):
    from tools import tidy
    j = os.path.join
    went = {j("C", "RM", "S1", "a.avi"): j("TV", "RM", "RM Season 1", "a.avi"), j("C", "RM", "S1", "b.avi"): j("TV", "RM", "RM Season 1", "b.avi")}
    fm = dict(tidy._folder_moves(went, [j("C", "RM", "S1"), j("C", "RM")]))
    assert fm[j("C", "RM", "S1")] == j("TV", "RM", "RM Season 1") and fm[j("C", "RM")] == j("TV", "RM")

def test_there_is_no_retro_tv_folder_to_pick_or_ask_for():
    # owner 2026-12-10: "remove the retro tv folder spot bc its linked to the project now"
    page = open(os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "modules", "organizer_organize.py"), encoding="utf-8").read()
    assert "Retro TV folder" not in page and "rtv_" not in page and "ask_for_emulator" not in page

def test_files_are_moved_never_copied_even_while_it_is_open(isolated, tmp_path, monkeypatch):
    base = _emulator(tmp_path); C.set("retro_tv.project", str(base))
    monkeypatch.setattr(L, "running", lambda: True)
    from tools import tidy
    root = isolated / "Videos" / "Cartoons"; root.mkdir(parents=True); C.set("tools.allowed_folders", [str(isolated / "Videos")])
    old = root / "aarm_101.avi"; old.write_bytes(b"x" * 10)
    new = root / "RM" / "RM S01E01.avi"
    p = {"id": "t", "root": str(root), "library": str(root), "opts": dict(tidy.OPTIONS, recycle=True, delete_to=str(isolated / "Videos" / "Delete")),
         "items": [{"src": str(old), "dest": str(new), "kind": "other", "label": "x"}], "unknown": [], "notes": [], "report": []}
    import jobs
    j = jobs.submit("t", lambda job: tidy.run(p, job), kind="tidy"); jobs.wait(j, 30)
    assert not old.exists() and new.exists() and not (isolated / "Videos" / "Delete").exists()      # renamed, no copy anywhere

def test_old_copies_from_earlier_versions_go_to_the_delete_folder(isolated, tmp_path):
    vids = tmp_path / "Videos"; (vids / "Cartoons").mkdir(parents=True)
    old = vids / "Cartoons" / "aarm_101.avi"; old.write_bytes(b"x")
    L.hold([str(old)], str(vids / "Delete"), str(vids / "Cartoons"))
    said = []; L._old_copies_out(said.append)
    assert not old.exists() and (vids / "Delete" / "Cartoons" / "aarm_101.avi").exists() and "Moved 1 old file" in said[0]

def _hub(base):
    db = sqlite3.connect(base / "assets" / "data" / "media_library" / "library.sqlite3")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS path_keys (norm_path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime REAL NOT NULL, content_key TEXT NOT NULL, updated_at REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS library (content_key TEXT PRIMARY KEY, size INTEGER, duration REAL, width INTEGER, height INTEGER,
        picture_box TEXT, gain REAL, manual_gain_db REAL, audio_track_index INTEGER, header_probed_at REAL, created_at REAL, updated_at REAL);
    CREATE TABLE IF NOT EXISTS context_gain (content_key TEXT NOT NULL, context TEXT NOT NULL, total_db REAL NOT NULL, updated_at REAL NOT NULL,
        PRIMARY KEY (content_key, context));
    CREATE TABLE IF NOT EXISTS hub_schedule_row (channel TEXT, slot_key TEXT, position INTEGER, path_key TEXT, path TEXT, kind TEXT);""")
    return db

def test_a_converted_file_keeps_its_hub_results_in_every_profile(isolated, tmp_path):
    base = _emulator(tmp_path); C.set("retro_tv.project", str(base))
    vids = tmp_path / "Videos"; vids.mkdir()
    old, new = vids / "Show S01E01.avi", vids / "Show S01E01.mp4"
    old.write_bytes(b"a" * 300000)
    db = _hub(base)
    k = L.identity_key(str(old)); st = os.stat(old)
    db.execute("INSERT INTO path_keys VALUES (?,?,?,?,0)", (L._hub_path(str(old)), st.st_size, st.st_mtime, k))
    db.execute("INSERT INTO library VALUES (?,?,1320.5,640,480,'[1,2]',-3.5,2.0,1,99,0,0)", (k, st.st_size))
    db.execute("INSERT INTO context_gain VALUES (?, 'profile:2', -1.0, 0)", (k,))
    db.execute("INSERT INTO hub_schedule_row VALUES ('05','4-8pm',1,?,?,'episode')", (L._hub_path(str(old)), str(old)))
    db.commit(); db.close()
    srv = base / "assets" / "data" / ".json" / "server" / "Kids"; srv.mkdir(parents=True)      # a server profile's channels
    (srv / "retro.config.json").write_text(json.dumps({"channels": {"05": {"files": [str(old)]}}}))
    new.write_bytes(b"b" * 200000); old.unlink()                                             # converted, original gone
    assert "Updated" in L.follow([(str(old), str(new))])
    db = sqlite3.connect(base / "assets" / "data" / "media_library" / "library.sqlite3")
    nk = L.identity_key(str(new))
    assert db.execute("SELECT content_key, size FROM path_keys WHERE norm_path=?", (L._hub_path(str(new)),)).fetchone() == (nk, 200000)
    dur, gain, mine, box, probed = db.execute("SELECT duration, gain, manual_gain_db, picture_box, header_probed_at FROM library WHERE content_key=?", (nk,)).fetchone()
    assert (dur, gain, mine) == (1320.5, -3.5, 2.0) and box is None and probed is None              # kept / scanned again
    assert db.execute("SELECT total_db FROM context_gain WHERE content_key=? AND context='profile:2'", (nk,)).fetchone() == (-1.0,)
    assert db.execute("SELECT path FROM hub_schedule_row").fetchone()[0] == str(new)
    assert json.loads((srv / "retro.config.json").read_text())["channels"]["05"]["files"] == [str(new)]

def test_a_file_converted_in_place_points_to_the_new_type_everywhere(isolated, tmp_path):
    import shutil, subprocess, pytest, jobs
    from tools import tidy, convert as V
    ff = shutil.which("ffmpeg")
    if not ff: pytest.skip("needs ffmpeg")
    base = _emulator(tmp_path); C.set("retro_tv.project", str(base))
    root = isolated / "Videos" / "Cartoons"; root.mkdir(parents=True); C.set("tools.allowed_folders", [str(isolated / "Videos")])
    old = root / "Show S01E01.mkv"
    subprocess.run([ff, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=5", "-f", "lavfi", "-i", "sine", "-t", "3",
                    "-pix_fmt", "yuv420p", "-shortest", str(old)], check=True)
    (base / "retro_config.json").write_text(json.dumps({"channels": {"05": {"files": [str(old)]}}}))
    srv = base / "assets" / "data" / ".json" / "server" / "Kids"; srv.mkdir(parents=True)
    (srv / "retro.config.json").write_text(json.dumps({"channels": {"07": {"files": [str(old).lower()]}}}))
    p = {"id": "t", "root": str(root), "library": str(root),
         "opts": dict(tidy.OPTIONS, recycle=True, delete_to=str(isolated / "Videos" / "Delete"), height=720),
         "items": [{"src": str(old), "dest": str(old), "kind": "episode", "label": "x", "convert": "mp4", "height": 720}],
         "unknown": [], "notes": [], "report": []}
    j = jobs.submit("t", lambda job: tidy.run(p, job), kind="tidy"); jobs.wait(j, 120)
    new = root / "Show S01E01.mp4"
    assert new.exists() and not old.exists() and V.probe(str(new))["height"] == 720, j.message
    assert json.loads((base / "retro_config.json").read_text())["channels"]["05"]["files"] == [str(new)]
    assert json.loads((srv / "retro.config.json").read_text())["channels"]["07"]["files"] == [str(new).lower()]


_HEADER = """Input #0, avi, from 'x.avi':
  Duration: 00:22:05.10, start: 0.000000, bitrate: 1200 kb/s
  Stream #0:0: Video: mpeg4 (Advanced Simple Profile) (XVID / 0x44495658), yuv420p, 640x480 [SAR 1:1 DAR 4:3], 1100 kb/s, 29.97 fps
  Stream #0:1(eng): Audio: mp3 (U[0][0][0] / 0x0055), 48000 Hz, stereo, fltp, 128 kb/s
"""

def _hub_base(tmp_path, monkeypatch):
    base = tmp_path / "RetroTVEmulator"; (base / "assets" / "data" / "media_library").mkdir(parents=True)
    monkeypatch.setattr(L, "project", lambda: str(base)); L._hub_open.clear()
    return base

def test_what_a_scan_reads_goes_into_the_hubs_own_columns_and_is_not_read_again(isolated, tmp_path, monkeypatch):
    # owner 2026-12-11: "just add in what we learn the hub already is looking for and save it where it is needed so we dont have to do it again later"
    import media_library
    from tools import tidy, convert as V
    _hub_base(tmp_path, monkeypatch)
    f = tmp_path / "Show S01E01.avi"; f.write_bytes(os.urandom(300000))
    reads = []
    monkeypatch.setattr(V, "probe", lambda p: reads.append(p) or {"duration": 1325.1, "height": 480, "width": 640, "header_text": _HEADER})
    tidy._probed.clear(); tidy._hub_facts.clear()
    assert tidy._height(str(f)) == 480 and len(reads) == 1
    t = tidy._save_hub_facts(); t.join(30)
    lib = L._hub()
    e = lib.get_entry(lib.lookup_path_key(L._hub_path(str(f)), f.stat().st_size, f.stat().st_mtime))
    assert e["duration"] == 1325.1 and e["duration_source"] == "ffmpeg" and e["height"] == 480 and e["width"] == 640
    assert (e["dar_num"], e["dar_den"]) == (4, 3) and e["audio_streams"][0]["codec"] == "mp3" and e["header_probed_at"] and e["size"] == 300000
    assert e["content_key"] == media_library.compute_identity_key(str(f), growing_check_delay=0), "the program's own key"
    tidy._probed.clear()
    assert tidy._height(str(f)) == 480 and tidy._length(str(f)) == 1325.1 and len(reads) == 1, "the next Scan takes it from the HUB"

def test_a_file_the_program_read_itself_keeps_its_own_record(isolated, tmp_path, monkeypatch):
    import media_library
    _hub_base(tmp_path, monkeypatch)
    f = tmp_path / "Movie.avi"; f.write_bytes(os.urandom(300000))
    lib = L._hub(); key = media_library.compute_identity_key(str(f), growing_check_delay=0)
    lib.store_path_key(L._hub_path(str(f)), f.stat().st_size, f.stat().st_mtime, key)
    lib.upsert_fields(key, size=300000, duration=999.0, duration_source="vlc", header_probed_at=1.0)
    assert L.save_scan_facts({str(f): media_library.parse_header(_HEADER)}) == 0
    assert lib.get_entry(key)["duration"] == 999.0

def test_no_linked_program_means_no_hub(isolated, monkeypatch):
    monkeypatch.setattr(L, "project", lambda: ""); L._hub_open.clear()
    assert L.hub_known(__file__) is None and L.save_scan_facts({__file__: object()}) == 0

def test_a_file_renamed_then_sorted_in_a_later_run_reaches_its_last_place_in_one_pass(isolated, tmp_path):
    base = _emulator(tmp_path); C.set("retro_tv.project", str(base))
    old = "F:\\Videos\\Cartoons\\Real Monsters\\aarm_101.avi"
    renamed = "F:\\Videos\\Cartoons\\Real Monsters\\RM S01E01.avi"
    sorted_to = "F:\\Videos\\TV Shows\\RM\\RM Season 1\\RM S01E01.avi"
    L.apply([(old, renamed), (renamed, sorted_to)])
    ch = json.loads((base / "assets" / "data" / ".json" / "Steve" / "channel 3.json").read_text())
    assert ch["slots"][0]["file"] == sorted_to
    assert L.joined([("a", "b"), ("b", "a")]) == []          # a move undone later is no move

def test_the_organizers_notes_to_the_open_program_are_not_counted_as_its_saved_paths(isolated, tmp_path):
    base = _emulator(tmp_path); C.set("retro_tv.project", str(base))
    data = base / "assets" / "data"
    note = {"moves": [["F:\\Videos\\Elsewhere\\x.avi", "F:\\Videos\\TV Shows\\x.avi"]], "written": 1}
    (data / "organizer_moves.json").write_text(json.dumps(note))
    (data / "organizer_moves_done.json").write_text(json.dumps({"released": ["F:\\Videos\\Elsewhere\\x.avi"]}))
    assert L.apply([("F:\\Videos\\Elsewhere\\x.avi", "F:\\Videos\\TV Shows\\x.avi")]) == 0
    assert json.loads((data / "organizer_moves.json").read_text()) == note    # [old, new] stays [old, new]

def test_a_converted_file_gets_its_own_copy_of_the_saved_captions(isolated, tmp_path):
    # WARNING: owner 2026-12-24: "yes that new mp4 needs access to the captions. the old file is gone at this point"
    import saved_captions
    base = _emulator(tmp_path); C.set("retro_tv.project", str(base))
    vids = tmp_path / "Videos"; vids.mkdir()
    old, new = vids / "Paranormal Witness S01E04.avi", vids / "Paranormal Witness S01E04.mp4"
    old.write_bytes(b"a" * 300000)
    db = _hub(base); db.execute("ALTER TABLE library ADD COLUMN saved_captions_file TEXT")
    k = L.identity_key(str(old)); st = os.stat(old)
    db.execute("INSERT INTO path_keys VALUES (?,?,?,?,0)", (L._hub_path(str(old)), st.st_size, st.st_mtime, k))
    db.execute("INSERT INTO library VALUES (?,?,2577.2,640,480,NULL,-3.5,NULL,NULL,99,0,0,?)", (k, st.st_size, "%s.json" % k))
    db.commit(); db.close()
    caps = base / "assets" / "data" / saved_captions.FOLDER_NAME; caps.mkdir()
    held = {"v": saved_captions.FORMAT_VERSION, "key": k, "length": 2577.2, "covered": [[0.0, 60.0]], "cues": [[1.8, 4.0, "And I picked up the gun."]], "complete": False}
    (caps / ("%s.json" % k)).write_text(json.dumps(held))
    new.write_bytes(b"b" * 200000); old.unlink()
    L.follow([(str(old), str(new))])
    nk = L.identity_key(str(new))
    got = json.loads((caps / ("%s.json" % nk)).read_text())
    assert got["key"] == nk and got["cues"] == held["cues"] and got["covered"] == held["covered"], "the MP4 reads the same captions"
    db = sqlite3.connect(base / "assets" / "data" / "media_library" / "library.sqlite3")
    assert db.execute("SELECT saved_captions_file FROM library WHERE content_key=?", (nk,)).fetchone() == ("%s.json" % nk,)
    assert (caps / ("%s.json" % k)).exists(), "the original's copy is left as it was"
