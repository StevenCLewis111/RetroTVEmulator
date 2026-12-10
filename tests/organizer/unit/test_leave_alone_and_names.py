"""Films in a Movies folder never become episodes, and names you typed for movies are remembered."""
import os, time
import config as C
from tools import tidy, media as M


def _make(d, name):
    p = d / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b"x" * 1000)
    os.utime(p, (time.time() - 9999,) * 2); return str(p)


def test_a_film_that_looks_like_an_episode_in_a_movies_folder_is_left_alone(tmp_path, monkeypatch):
    d = tmp_path / "home" / "Documents"; d.mkdir(exist_ok=True)
    a = _make(d, "Movies/Cartoons/The Jungle Book Movies/The Jungle Book Movies S01E15.avi")
    monkeypatch.setattr(tidy, "_show", lambda *x, **k: None)
    monkeypatch.setattr(tidy.L, "series", lambda t: None)
    assert tidy.in_movies(a) and tidy.video(a) is None
    p = tidy.plan(str(d), {"convert_which": "off", "rename": True, "sort": False})
    assert a in p["unknown"] and not p["items"]                      # not renamed, not given a season


def test_the_same_name_outside_movies_is_still_an_episode(tmp_path, monkeypatch):
    d = tmp_path / "home" / "Documents"; d.mkdir(exist_ok=True)
    a = _make(d, "Shows/Some Show/Some Show S01E15.avi")
    monkeypatch.setattr(tidy, "_show", lambda *x, **k: None)
    monkeypatch.setattr(tidy.L, "series", lambda t: None)
    assert not tidy.in_movies(a) and tidy.video(a)["kind"] == "episode"


def test_a_folder_number_is_not_part_of_a_movie_title(tmp_path, monkeypatch):
    d = tmp_path / "home" / "Documents"; d.mkdir(exist_ok=True)
    a = _make(d, "Movies/Iron Man Movies/02. Iron Man 2 (2010)/Iron Man 2.mkv")
    monkeypatch.setattr(tidy.M, "movie_info", lambda t, y=None: {"title": t, "year": y, "genres": []})
    monkeypatch.setattr(tidy.L, "film", lambda t, y=None: None)
    assert tidy.video(a)["name"] == "Iron Man 2"


def test_a_name_you_typed_for_a_movie_is_used_next_time(tmp_path, monkeypatch):
    d = tmp_path / "home" / "Documents"; d.mkdir(exist_ok=True)
    a = _make(d, "Movies/wall.e.2008.avi")
    C.set("media.my_names", {"wall e": "WALL-E"})
    monkeypatch.setattr(tidy.M, "movie_info", lambda t, y=None: {"title": "Wall E", "year": 2008, "genres": []})
    monkeypatch.setattr(tidy.L, "film", lambda t, y=None: None)
    assert tidy.video(a)["name"] == "WALL-E"


def test_kept_by_you(tmp_path):
    d = tmp_path / "Mine"; f = str(d / "x.avi")
    C.set("media.leave_alone", [str(d)])
    assert tidy.kept_by_you(f) and not tidy.kept_by_you(str(tmp_path / "Other" / "y.avi"))
