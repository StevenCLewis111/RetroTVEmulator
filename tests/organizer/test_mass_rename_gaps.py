"""mass renaming with no learned names: manual settings only (Rename / Sort), reading messy names like 103 = S01E03"""
import os, io, contextlib, pytest
import config as C
from tools import tidy as T, media as M, lookup as L, in_place as IP


def _run(tmp_path, monkeypatch, rels, rename, sort):
    for f in (lambda *a, **k: None,):
        monkeypatch.setattr(M, "show_info", f); monkeypatch.setattr(L, "series", f)
        monkeypatch.setattr(L, "film", f); monkeypatch.setattr(M, "movie_info", f)
    monkeypatch.setattr(T, "_length", lambda p: 1300.0)
    root = str(tmp_path); C.set("tools.allowed_folders", [root]); C.set("tools.access", "listed"); C.set("media.my_names", {})
    for rel in rels:
        p = os.path.join(root, *rel.split("/")); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "wb").write(rel.encode()); os.utime(p, (1_700_000_000,) * 2)
    IP._cat.clear()
    with contextlib.redirect_stderr(io.StringIO()):
        plan = T.plan(root, dict(T.OPTIONS, video_to_mp4=False, music_to_mp3=False, convert_which="off", recycle=True, rename=rename, sort=sort))
    got = {os.path.normcase(i["src"]): i for i in plan["items"]}
    return {r: (os.path.relpath(got[os.path.normcase(os.path.join(root, *r.split("/")))]["dest"], root).replace(os.sep, "/")
                if os.path.normcase(os.path.join(root, *r.split("/"))) in got and got[os.path.normcase(os.path.join(root, *r.split("/")))].get("dest") else None) for r in rels}


NAMES = {"Show/Season 1/Show 103.mkv": "S01E03", "Show/Season 1/Show 1-05.mkv": "S01E05", "Show/Season 1/Show E07.mkv": "S01E07",
         "Show/Season 1/Show Episode 9.mkv": "S01E09", "Show/Season 1/Show 1x12.mkv": "S01E12", "Show/Season 2/Show 201.mkv": "S02E01",
         "Show/Season 2/03.mkv": "S02E03", "Show/Season 2/Show 0216.mkv": "S02E16", "Show/Season 3/Show 308.mkv": "S03E08"}


def test_rename_reads_composite_and_odd_numbers(tmp_path, monkeypatch):
    out = _run(tmp_path, monkeypatch, list(NAMES), True, False)
    for rel, code in NAMES.items(): assert code in (out[rel] or ""), (rel, out[rel])


def test_one_padded_number_does_not_turn_the_season_into_absolute_numbers(tmp_path, monkeypatch):
    rels = ["Show/Season 2/Show 201.mkv", "Show/Season 2/Show 0216.mkv", "Show/Season 2/Show 208.mkv", "Show/Season 2/Show 213.mkv"]
    out = _run(tmp_path, monkeypatch, rels, True, False)
    assert [("S02E%02d" % n) in (out[r] or "") for r, n in zip(rels, (1, 16, 8, 13))] == [True] * 4, out


def test_sort_only_reads_the_files_and_keeps_their_names(tmp_path, monkeypatch):
    rels = ["Unsorted/Show 205 wrongly placed.mkv", "Show/Season 1/104 - Title Four.avi", "Show/Season 3/Show S01E15.mkv"]
    out = _run(tmp_path, monkeypatch, rels, False, True)
    assert out[rels[1]] and "Show" in out[rels[1]] and "Title Four" in os.path.basename(out[rels[1]]) and "Season 1" in out[rels[1]], out
    assert "Season 2" in (out[rels[0]] or ""), out
    assert "Season 1" in (out[rels[2]] or ""), out
    assert os.path.basename(out[rels[0]]) == os.path.basename(rels[0])          # sorting alone never renames
