"""found by running the whole program on a made-up library with the brain off"""
import os
import pytest
import config as C
from tools import tidy, in_place as IP, title_index as TI


def _cand(title, year, exact, score, votes=1000):
    return {"title": title, "year": year, "exact": exact, "score": score, "votes": votes, "kind": "movie"}


def test_exact_name_beats_lookalike_sequels():
    how, top = TI.decide([_cand("Iron Man 2", 2010, True, 1.15), _cand("Iron Man 3", 2013, False, 1.05)])
    assert how == "sure" and top["title"] == "Iron Man 2"


def test_accents_dont_make_a_new_show_folder():
    assert IP._like("Pokemon", "Pokémon")


def _lib(tmp_path):
    a = tmp_path / "Movies" / "Lone Film"; (a / "extras").mkdir(parents=True)
    for n in ("Shrek 2.mkv", "Shrek 2.en.srt", "Shrek 2.nfo", "poster.jpg", "notes.txt"): (a / n).write_bytes(b"x")
    (a / "extras" / "info.xml").write_bytes(b"x")
    return tmp_path, a


def test_a_films_own_folder_goes_with_it(tmp_path):
    root, a = _lib(tmp_path)
    d = str(root / "Movies" / "Shrek 2")
    items = tidy._companions(str(a / "Shrek 2.mkv"), d, "Shrek Two", set(), set(), str(root), str(root), True)
    dest = {os.path.basename(i["src"]): os.path.relpath(i["dest"], d).replace("\\", "/") for i in items}
    assert dest["Shrek 2.en.srt"] == "Shrek Two.en.srt" and dest["Shrek 2.nfo"] == "Shrek Two.nfo"
    assert dest["poster.jpg"] == "poster.jpg" and dest["notes.txt"] == "notes.txt" and dest["info.xml"] == "extras/info.xml"


def test_a_shared_folder_keeps_its_loose_files(tmp_path):
    m = tmp_path / "Movies"; m.mkdir()
    for n in ("Shrek.2001.DVDRip.mkv", "Shrek.2001.nfo", "poster.jpg"): (m / n).write_bytes(b"x")
    items = tidy._companions(str(m / "Shrek.2001.DVDRip.mkv"), str(m / "Shrek"), "Shrek", set(), set(), str(tmp_path), str(tmp_path), True)
    assert [os.path.basename(i["dest"]) for i in items] == ["Shrek.nfo"]


def test_typing_one_name_fills_the_rest_by_each_ones_own_number():
    from tools import rename_like as RL
    pat = RL.pattern_of("Pokemon - 001 - I Choose You.avi", "Pokémon S01E01 - I Choose You.avi")
    assert os.path.basename(RL.rename_like(pat, "Pokemon - 002 - Emergency.avi", "Emergency")) == "Pokémon S01E02 - Emergency.avi"
    assert os.path.basename(RL.rename_like(pat, "Pokemon - 150 - Mewtwo.avi")) == "Pokémon S01E150.avi"
    pat = RL.pattern_of("Rugrats S01E01a Tommys First Birthday.mp4", "Rugrats S01E01A Tommy's First Birthday.mp4")
    assert os.path.basename(RL.rename_like(pat, "Rugrats S01E02a Real or Robots.mp4", "Real or Robots")) == "Rugrats S01E02A Real or Robots.mp4"
    pat = RL.pattern_of("Show.101.avi", "Show S01E01.avi")
    assert os.path.basename(RL.rename_like(pat, "Show.203.avi")) == "Show S02E03.avi"
