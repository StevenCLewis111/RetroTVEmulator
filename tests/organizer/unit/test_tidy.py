import time
"""Tidy media, end to end with real (generated) files: names and tags read, looked up (faked here), short clean names,
Show > Season folders (S01M01 at the end of season 1), genre folders, converted to mp4/mp3, checked, originals recycled,
missing episodes and related movies reported, nothing done until run()."""
import os, shutil, subprocess
import pytest
import config as C, jobs
from tools import convert as V, media as M, lookup as L, tidy as T


@pytest.fixture(autouse=True)
def _sorted_layout_with_titles(isolated, monkeypatch):
    """these tests describe the 'Sort into TV Shows and Movies' layout with episode titles and 'Part 1' halves (Options and
    Naming…); the default since 1.1.2 keeps each show where it is, named 'Show S01E05' (tests/test_steve_library.py)"""
    import config as C
    from tools import tidy as T
    monkeypatch.setitem(T.OPTIONS, "layout", "sorted")
    C.set("media.episode_titles", True); C.set("media.segments", "part")


pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") or __import__("importlib").util.find_spec("imageio_ffmpeg")), reason="needs ffmpeg")

def ff(*args): subprocess.run([V.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args], check=True)

POKEMON = {"id": 1, "name": "Pokémon", "genres": ["Anime", "Adventure"], "status": "Ended", "next": None,
           "episodes": [[1, 1, "Pokémon - I Choose You!", "1997-04-01"], [1, 2, "Pokémon Emergency!", "1997-04-08"],
                        [1, 3, "Ash Catches a Pokémon", "1997-04-15"], [2, 1, "Pallet Party Panic", "1999-01-28"]]}

@pytest.fixture
def library(isolated, monkeypatch):
    d = isolated / "Videos" / "Downloads stuff"; d.mkdir(parents=True)
    C.set("tools.allowed_folders", [str(isolated / "Videos")])
    vid = lambda name, secs=2: ff("-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={secs}", "-f", "lavfi", "-i",
                                  f"sine=duration={secs}", "-c:v", "mpeg4", "-c:a", "mp3", str(d / name))
    vid("Pokemon.S01E01.DVDRip.XviD-GROUP.avi"); vid("Pokemon.S01E03.480p.DVDrip.avi"); vid("Pokemon S01M01.avi")
    ff("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2", "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "libx264",
       "-c:a", "aac", str(d / "The.Matrix.1999.1080p.BluRay.x264-RARBG.mkv"))
    vid("kids birthday party.avi")
    (d / "Pokemon.S01E01.DVDRip.XviD-GROUP.srt").write_text("1\n00:00:00,500 --> 00:00:01,000\nHi\n")
    (d / "RARBG.txt").write_text("junk")
    ff("-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(d / "01 - daft punk - one more time (Official Video) [320kbps].flac"))
    ff("-f", "lavfi", "-i", "sine=frequency=550:duration=3", "-metadata", "artist=Queen", "-metadata", "title=Bohemian Rhapsody", str(d / "track07.wav"))
    import time
    for f in d.iterdir(): os.utime(f, (time.time() - 3600, time.time() - 3600))          # not "still downloading"
    monkeypatch.setattr(M, "show_info", lambda t, y=None: POKEMON if "pokemon" in t.lower() else None)
    monkeypatch.setattr(M, "movie_info", lambda t, y=None: None)
    monkeypatch.setattr(L, "series", lambda t: None)
    films = {"the matrix": {"name": "The Matrix", "year": 1999, "genres": ["Sci-Fi", "Action"], "series": "The Matrix",
                            "related": [("The Matrix", 1999), ("The Matrix Reloaded", 2003), ("The Matrix Revolutions", 2003)]}}
    monkeypatch.setattr(L, "film", lambda t, y=None: films.get(t.lower()))
    songs = {("daft punk", "one more time"): {"artist": "Daft Punk", "title": "One More Time", "album": "Discovery", "genre": "Electronic"},
             ("queen", "bohemian rhapsody"): {"artist": "Queen", "title": "Bohemian Rhapsody", "album": "A Night at the Opera", "genre": "Rock"}}
    monkeypatch.setattr(L, "song", lambda a, t: songs.get((a.lower(), t.lower())))
    monkeypatch.setattr(L, "album_details", lambda a, b: None)                               # (no network in tests)
    binned = []; monkeypatch.setattr(T, "recycle", lambda p, lib, plan=None: (binned.append(os.path.basename(p)), os.remove(p), "Recycle Bin")[2])
    return d, binned

def test_plan_then_run(library, isolated):
    d, binned = library
    p = T.plan(str(d), {"only_unplayable": False})                                         # (convert everything, to test it)
    assert os.path.exists(d / "Pokemon S01M01.avi")                                        # planning moves nothing
    where = {os.path.basename(i["src"]): T.O._rel(p["library"], i.get("final") or i["dest"]) for i in p["items"] if i["kind"] != "junk"}
    sep = os.sep
    assert where["Pokemon.S01E01.DVDRip.XviD-GROUP.avi"] == sep.join(["TV Shows", "Anime", "Pokémon", "Pokémon Season 1", "Pokémon S01E01 - Pokémon - I Choose You!.mp4"])
    assert where["Pokemon S01M01.avi"] == sep.join(["TV Shows", "Anime", "Pokémon", "Pokémon Season 1", "Pokémon S01M01.mp4"])
    assert where["The.Matrix.1999.1080p.BluRay.x264-RARBG.mkv"] == sep.join(["Movies", "Sci-Fi", "The Matrix Movies", "01. The Matrix.mp4"])
    assert "kids birthday party.avi" not in where and any("birthday" in u for u in p["unknown"])
    report = "\n".join(p["report"])
    assert "Season 1 is missing E02" in report and "season 2" in report.lower() and "S01M01" in report
    assert "The Matrix Reloaded (2003)" in report and "The Matrix Revolutions (2003)" in report
    # sorting: the season's movie comes after its episodes
    s1 = sorted(n for n in where.values() if "Pokémon Season 1" in n and n.endswith(".mp4")); assert s1[-1].endswith("S01M01.mp4")

    job = jobs.submit("tidy test", lambda job: T.run(p, job), kind="tidy"); jobs.wait(job, 180)
    assert job.status == "done", job.message
    lib = p["library"]
    ep1 = os.path.join(lib, "TV Shows", "Anime", "Pokémon", "Pokémon Season 1", "Pokémon S01E01 - Pokémon - I Choose You!.mp4")
    assert os.path.exists(ep1) and V.probe(ep1)["duration"] > 1.8
    assert os.path.exists(os.path.join(lib, "TV Shows", "Anime", "Pokémon", "Pokémon Season 1", "Pokémon S01E01 - Pokémon - I Choose You!.srt"))
    assert os.path.exists(os.path.join(lib, "Movies", "Sci-Fi", "The Matrix Movies", "01. The Matrix.mp4"))
    song = os.path.join(lib, "Music", "Electronic", "Daft Punk", "Discovery", "Daft Punk - One More Time.mp3")
    assert os.path.exists(song) and os.path.exists(os.path.join(lib, "Music", "Rock", "Queen", "A Night at the Opera", "Queen - Bohemian Rhapsody.mp3"))
    import mutagen; tags = mutagen.File(song, easy=True).tags
    assert tags["artist"] == ["Daft Punk"] and tags["genre"] == ["Electronic"]
    assert "Pokemon S01M01.avi" not in os.listdir(d) and os.path.exists(d / "kids birthday party.avi")      # unknown stays
    in_bin = {f for _b, _d, fs in os.walk(d.parent / "Delete") for f in fs}
    assert not {"Pokémon S01M01.avi", "01. The Matrix.mkv", "01 - One More Time.flac"} & in_bin  # converted: originals deleted
    assert not any(os.path.exists(os.path.join(lib, "Movies", "Sci-Fi", "The Matrix Movies", "01. The Matrix." + e)) for e in ("mkv",))
    assert "original deleted" in job.message and os.path.exists(p["report_file"])

def test_keep_originals_and_quality(library):
    d, binned = library
    p = T.plan(str(d), {"recycle": False, "keep_quality": True, "music": False, "genres": False, "only_unplayable": False})
    where = {os.path.basename(i["src"]): i["final"] for i in p["items"] if i["kind"] in ("episode", "movie")}
    assert where["The.Matrix.1999.1080p.BluRay.x264-RARBG.mkv"].endswith(os.path.join("Movies", "The Matrix Movies", "01. The Matrix [1080p].mp4"))
    job = jobs.submit("tidy", lambda job: T.run(p, job), kind="tidy"); jobs.wait(job, 180)
    assert job.status == "done" and not binned

def test_song_names():
    assert T._from_name("x/01 - daft punk - one more time (Official Video) [320kbps].flac") == ("daft punk", "one more time")
    assert T._from_name("Music/Queen/A Night at the Opera/11 Bohemian Rhapsody.mp3") == ("Queen", "Bohemian Rhapsody")



def test_only_what_the_emulator_cant_play_is_converted(library):
    d, _ = library
    p = T.plan(str(d), {"video_to_mp4": True, "music_to_mp3": True})                     # (only_unplayable is on by default)
    conv = {os.path.basename(i["src"]): i.get("convert") for i in p["items"] if i["kind"] in ("episode", "movie", "song", "seriesmovie")}
    assert not any(conv.values()), conv                                                    # avi, mkv, flac, wav all play there


def test_size_shrinks_bigger_videos_and_originals_go_to_your_delete_folder(library, isolated, tmp_path, monkeypatch):
    d, binned = library
    from tools import convert as V
    real = V.probe
    monkeypatch.setattr(V, "probe", lambda p: dict(real(p), height=1080) if p.endswith(".mkv") else real(p))
    o = dict(T.opts_of({"height": 720, "video_to_mp4": True, "convert_which": "all", "delete_to": str(tmp_path / "Delete")}))
    p = T.plan(str(d), dict(o, recycle=True))
    m = next(i for i in p["items"] if i["src"].endswith(".mkv"))
    assert m["convert"] == "mp4" and m["height"] == 720
    ok = [i for i in p["items"] if i["src"].endswith(".avi") and i.get("kind") != "junk"]
    assert all(i.get("height") is None for i in ok)                      # smaller ones stay their size




# ---------------------------------------------------------------- owner 2026-12-11: "tried to convert files but it stalled out trying to scan the files"
def test_a_file_that_never_answers_is_not_known_instead_of_holding_the_scan(monkeypatch):
    def slow(*a, **k): raise subprocess.TimeoutExpired(a[0], k.get("timeout"))
    monkeypatch.setattr(V.subprocess, "run", slow)
    info = V.probe("F:/sleeping drive/Show S01E01.mkv")
    assert (info["duration"], info["height"], info["video"]) == (0.0, 0, None)


def test_the_sizes_are_read_once_several_at_once_with_how_far_it_is(monkeypatch):
    import threading, time
    seen, at_once, lock = [], [0, 0], threading.Lock()
    def fake(p):
        with lock: at_once[0] += 1; at_once[1] = max(at_once[1], at_once[0])
        time.sleep(0.05)
        with lock: at_once[0] -= 1
        seen.append(p); return {"height": 1080, "duration": 60.0}
    monkeypatch.setattr(V, "probe", fake)
    with T._probed_lock: T._probed.clear()
    shown = []
    vids = ["v%d.mkv" % i for i in range(8)]
    T._read_sizes(vids, lambda text, pct: shown.append(pct))
    assert sorted(seen) == sorted(vids) and at_once[1] > 1, "every file once, several at a time"
    assert shown and max(shown) == 100
    assert T._height("v3.mkv") == 1080 and len(seen) == 8, "a second ask is not read again"


def test_the_scan_shows_and_logs_its_naming_and_reads_each_folder_once(tmp_path, monkeypatch):
    # owner 2026-12-11: "its still buffering/scanning to get ready for me to hit start for converting, it never finishes"
    from tools import in_place as IP
    (tmp_path / "Show" / "Show Season 1").mkdir(parents=True)
    reads = []
    real = os.scandir
    monkeypatch.setattr(IP.os, "scandir", lambda p: reads.append(p) or real(p))
    IP.forget()
    for _ in range(3): IP._has_seasons(str(tmp_path / "Show"))
    assert len(reads) == 1, "a folder is read once per Scan"
    IP.forget(); IP._has_seasons(str(tmp_path / "Show"))
    assert len(reads) == 2, "a new Scan reads it again"
    src = open(T.__file__, encoding="utf-8").read()
    assert 'log.info("Scan: %d of %d videos named (%.0f s)"' in src and "_read_sizes(twice," in src


def test_with_rename_and_sort_off_the_sizes_are_still_read_several_at_once(tmp_path, monkeypatch):
    # owner 2026-12-11: "tell me if only clean up and convert were running just the scan ... bc naming and sorting was off"
    tmp_path = tmp_path / "home" / "Documents"; tmp_path.mkdir(parents=True, exist_ok=True)
    for n in ("Show S01E01.avi", "Show S01E02.avi", "Show S01E03.avi"): (tmp_path / n).write_bytes(b"x" * 2048); os.utime(tmp_path / n, (time.time() - 9999,) * 2)
    read = []
    monkeypatch.setattr(T, "_read_sizes", lambda vids, progress: read.extend(vids))
    monkeypatch.setattr(T, "_height", lambda p: 480)
    p = T.plan(str(tmp_path), {"rename": False, "sort": False, "height": 720, "convert_which": "bigger"})
    assert all(i.get("kept") for i in p["items"] if i["kind"] != "junk")
    assert len(read) == 3, "every kept video's size is read together, before the naming loop"


def test_the_duplicate_check_says_the_owners_words():
    # owner 2026-12-11: "checking for duplicates: Monk S04E11.avi"
    said = []
    import unittest.mock as um
    with um.patch.object(T, "_probe_once", lambda p: None):
        T._read_sizes(["/x/Monk S04E11.avi"], lambda text, pct: said.append(text), says="checking for duplicates: ")
    assert said == ["checking for duplicates: Monk S04E11.avi"]
    assert 'says="checking for duplicates: "' in open(T.__file__, encoding="utf-8").read()


def test_clean_ups_duplicates_finds_copies_by_name_and_makes_them_clean_up_files(tmp_path, monkeypatch):
    # owner 2026-12-11: "add a remove duplicate option to clean up so if its not on or ran, it works for rename or move but if the clean up option is turned on, it doesnt and gets cleaned up"
    tmp_path = tmp_path / "home" / "Documents"; tmp_path.mkdir(parents=True, exist_ok=True)
    for n, size in (("Monk S04E11.avi", 3000), ("Monk S04E11 720p.mkv", 9000), ("Monk S04E12.avi", 3000)):
        (tmp_path / n).write_bytes(b"x" * size); os.utime(tmp_path / n, (time.time() - 9999,) * 2)
    monkeypatch.setattr(T, "_read_sizes", lambda vids, progress, says="": None)
    monkeypatch.setattr(T, "_height", lambda p: 720 if p.endswith(".mkv") else 480)
    monkeypatch.setattr(T, "_length", lambda p: 2600)
    base = {"rename": False, "sort": False, "convert_which": "off", "duplicates": False}
    off = T.plan(str(tmp_path), dict(base, cleanup={"images": True, "duplicates": False}))
    assert not [i for i in off["items"] if i["kind"] == "junk"], "Duplicates off: nothing is a copy"
    on = T.plan(str(tmp_path), dict(base, cleanup={"images": True, "duplicates": True}))
    junk = [i for i in on["items"] if i["kind"] == "junk"]
    assert len(junk) == 1 and junk[0]["src"].endswith("Monk S04E11.avi") and junk[0]["cleanup"] and junk[0]["copy_of"].endswith(".mkv")
    src = open(T.__file__, encoding="utf-8").read()
    assert 'cleaned += 1\n                # WARNING: an extra copy: the emulator plays the kept one\n                if i.get("copy_of"): copies.append((src, i["copy_of"]))' in src, "a copy deleted for good still sends its channels to the kept one"


def test_clean_up_and_every_one_of_its_settings_start_off():
    # owner 2026-12-11: "clean up is default off and all its settings are default leave it"
    import steps as SP
    assert any(k == "cleanup.duplicates" and label == "Duplicates" for _, k, label, _, _ in SP.QUESTIONS["cleanup"])
    assert dict(next(c for _, k, _, c, _ in SP.QUESTIONS["cleanup"] if k == "cleanup.duplicates"))[True] == "Clean up: the extra copies (the best one stays)"
    page = open(os.path.join(os.path.dirname(SP.__file__), "..", "modules", "organizer_organize.py"), encoding="utf-8").read()
    assert 'if key.startswith("cleanup."):\n            return self.C.get(key, False)' in page and 'C.get("cleanup." + k, False)' in page
    assert '"cleanup": bool(st.get("cleanup", False))' in page


def test_a_starts_conversions_are_passed_on_as_they_finish_and_after_a_shut_down(tmp_path, monkeypatch):
    # owner 2026-12-11: "make sure the file currently being change to mp4 files, are being updated in the hub as they go along"
    import json
    from tools import retro_tv_link as RTL
    told = []
    monkeypatch.setattr(RTL, "follow", lambda moves: told.append([list(m) for m in moves]) or "")
    src = tmp_path / "Show S01E01.mkv"; done = tmp_path / "Show S01E01.mp4"; done.write_bytes(b"x")
    left = tmp_path / "Show S01E02.mkv"; left.write_bytes(b"x")
    plan = {"id": "b", "root": str(tmp_path), "opts": {}, "items": [
        {"src": str(src), "dest": str(src), "kind": "episode", "convert": "mp4"},
        {"src": str(left), "dest": str(left), "kind": "episode", "convert": "mp4"}]}
    with open(T.pending_path(), "w", encoding="utf-8") as f: json.dump(plan, f)
    p, total = T.load_pending(check=False)
    assert total == 2 and [i["src"] for i in p["items"]] == [str(left)]
    assert p["finished_before"] == [[str(src), str(done)]], "the conversion finished before the shut-down is kept to be passed on"
    src_text = open(T.__file__, encoding="utf-8").read()
    assert 'converted += 1; recycled += 1; went[src] = out\n            follow_now()' in src_text, "each finished conversion is passed on (every ORGANIZER_FOLLOW_EVERY_S)"
    assert 'if p.get("finished_before"):' in src_text and "# WARNING: the renames and moves, before the conversions start\n    follow_now(force=True)" in src_text
    import performance_governor as G
    assert G.ORGANIZER_FOLLOW_EVERY_S == 30.0
