"""The three steps (Rename, Convert, Sort) work on their own: a step that is off does nothing, and each one's questions decide
what happens. Looked-up facts are faked, so these never touch the internet."""
import os, time
import config as C
from tools import tidy


def _make(d, name):
    p = d / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b"x" * 1000)
    os.utime(p, (time.time() - 9999,) * 2); return str(p)

def _docs(tmp_path):
    d = tmp_path / "home" / "Documents"; d.mkdir(exist_ok=True); return d

def _arrival(monkeypatch, rating="PG-13"):
    info = {"kind": "movie", "title": "Arrival", "name": "Arrival", "year": 2016, "genre": "Drama", "show": None, "ep_title": "",
            "related": [], "quality": ""}
    monkeypatch.setattr(tidy, "video", lambda path: dict(info))
    monkeypatch.setattr(tidy, "_rating_of", lambda i: rating)

def _plan(d, **o):
    base = {"convert_which": "off", "genres": False, "video_to_mp4": False, "music_to_mp3": False, "duplicates": False}
    return tidy.plan(str(d), dict(base, **o))


def test_with_every_step_off_nothing_changes(tmp_path, monkeypatch):
    d = _docs(tmp_path); _arrival(monkeypatch); a = _make(d, "arrival.2016.1080p.avi")
    p = _plan(d, rename=False, sort=False)
    assert [(i["src"], i["dest"], i["convert"]) for i in p["items"]] == [(a, a, None)]


def test_sort_alone_moves_but_never_renames(tmp_path, monkeypatch):
    d = _docs(tmp_path); _arrival(monkeypatch); a = _make(d, "arrival.2016.1080p.avi")
    for mode, folder in (("genre", "Drama"), ("rating", "PG-13"), ("year", "2016")):
        p = _plan(d, rename=False, sort=True, sort_movies=mode, movie_folders=True)
        assert p["items"][0]["dest"] == os.path.join(str(d), "Movies", folder, "Arrival", "arrival.2016.1080p.avi")
    p = _plan(d, rename=False, sort=True, sort_movies="flat", movie_folders=False)
    assert p["items"][0]["dest"] == os.path.join(str(d), "Movies", "arrival.2016.1080p.avi")
    assert p["items"][0]["src"] == a


def test_an_unrated_movie_goes_in_unrated(tmp_path, monkeypatch):
    d = _docs(tmp_path); _arrival(monkeypatch, rating=None); _make(d, "arrival.avi")
    p = _plan(d, rename=False, sort=True, sort_movies="rating")
    assert os.path.join("Movies", "Unrated", "Arrival") in p["items"][0]["dest"]


def test_rename_alone_renames_in_place_with_what_you_picked(tmp_path, monkeypatch):
    d = _docs(tmp_path); _arrival(monkeypatch); _make(d, "Old/arrival.2016.1080p.avi")
    C.set("media.movie_genre_in_name", True); C.set("media.movie_rating_in_name", True); C.set("media.movie_years", "always")
    p = _plan(d, rename=True, sort=False)
    assert p["items"][0]["dest"] == os.path.join(str(d), "Old", "Arrival (2016) [Drama] [PG-13].avi")      # same folder, new name
    C.set("media.movie_genre_in_name", False); C.set("media.movie_rating_in_name", False)
    p = _plan(d, rename=True, sort=False)
    assert os.path.basename(p["items"][0]["dest"]) == "Arrival (2016).avi"


def test_rename_and_sort_together(tmp_path, monkeypatch):
    d = _docs(tmp_path); _arrival(monkeypatch); _make(d, "arrival.avi"); C.set("media.movie_years", "never")
    p = _plan(d, rename=True, sort=True, sort_movies="genre", movie_folders=True)
    assert p["items"][0]["dest"] == os.path.join(str(d), "Movies", "Drama", "Arrival", "Arrival.avi")


def test_convert_to_the_format_you_picked_keeps_the_name(tmp_path, monkeypatch):
    d = _docs(tmp_path); a = _make(d, "Mine/My Holiday.avi"); b = _make(d, "Mine/Clip.mp4")
    p = _plan(d, rename=False, sort=False, convert_which="all", video_to_mp4=True, video_to="mkv")
    got = {i["src"]: i for i in p["items"]}
    assert got[a]["convert"] == "mkv" and got[a]["final"] == os.path.join(str(d), "Mine", "My Holiday.mkv") and got[a]["dest"] == a
    assert got[b]["convert"] == "mkv" and got[b]["dest"] == b                 # (all: every video becomes the chosen format)
    p = _plan(d, rename=False, sort=False, convert_which="all", video_to_mp4=True, video_to="mp4")
    assert {os.path.basename(i["src"]): i["convert"] for i in p["items"]} == {"My Holiday.avi": "mp4", "Clip.mp4": None}


def _song(monkeypatch):
    monkeypatch.setattr(tidy, "song", lambda path: {"artist": "Daft Punk", "title": "Around the World", "album": "Homework",
                                                    "track": 5, "genre": "Electronic", "sure": True})

def test_song_names_follow_the_rename_questions(tmp_path, monkeypatch):
    d = _docs(tmp_path); _song(monkeypatch); a = _make(d, "Mix/track05.mp3")
    for mode, name in (("song", "05 - Around the World.mp3"), ("artist_song", "05 - Daft Punk - Around the World.mp3"),
                       ("artist_album_song", "05 - Daft Punk - Homework - Around the World.mp3")):
        C.set("media.music_name", mode)
        p = _plan(d, rename=True, sort=False)
        assert p["items"][0]["dest"] == os.path.join(str(d), "Mix", name)          # Rename alone: the song stays in its folder
    C.set("media.track_numbers", False); C.set("media.music_name", "song")
    assert os.path.basename(_plan(d, rename=True, sort=False)["items"][0]["dest"]) == "Around the World.mp3"


def test_sort_alone_puts_songs_in_artist_and_album_folders_with_their_own_name(tmp_path, monkeypatch):
    d = _docs(tmp_path); _song(monkeypatch); _make(d, "track05.mp3")
    p = _plan(d, rename=False, sort=True, sort_music_genre=True)
    assert p["items"][0]["dest"] == os.path.join(str(d), "Music", "Electronic", "Daft Punk", "Homework", "track05.mp3")
    C.set("media.music_layout", "artist")
    p = _plan(d, rename=False, sort=True, sort_music_genre=False)
    assert p["items"][0]["dest"] == os.path.join(str(d), "Music", "Daft Punk", "track05.mp3")


def test_the_new_settings_start_switched_off():
    d = C._upgrade(C._merge(C.DEFAULTS, {"media": {"rename": True, "sort": True}, "upgraded": ["steve-names", "hands-off"]}))
    assert d["media"]["rename"] is False and d["media"]["sort"] is False
    assert d["organize"]["steps"] == {"rename": False, "convert": False, "sort": False}


def test_the_questions_are_all_real_settings():
    import sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "scripts", "organizer", "ui"))
    import steps_panel as SP
    for step, qs in SP.QUESTIONS.items():
        for section, key, label, choices, hint in qs:
            assert len(choices) >= 2 and label
            if key.startswith("media."): assert key.split(".", 1)[1] in C.DEFAULTS["media"], key


# ---------------------------------------------------------------- "clearly files that need converting, but it says 0"
def test_a_small_avi_is_not_converted_by_only_big_ones_and_the_plan_says_why(tmp_path, monkeypatch):
    d = _docs(tmp_path); a = _make(d, "Avatar Movies/Avatar Part 1.avi"); _make(d, "Avatar Movies/Avatar Part 2.avi")
    monkeypatch.setattr(tidy, "_height", lambda path: 386)                       # the screenshot: 386p AVI files
    p = _plan(d, rename=False, sort=False, convert_which="bigger", video_to_mp4=True, height=720)
    assert not [i for i in p["items"] if i["convert"]]
    note = tidy.convert_note(p["convert_info"])
    assert "Only big ones" in note and "720p" in note and "2 of the 2 videos aren't .mp4" in note and "choose All" in note

def test_all_converts_the_same_avi_to_mp4_and_keeps_its_name(tmp_path, monkeypatch):
    d = _docs(tmp_path); a = _make(d, "Avatar Movies/Avatar Part 1.avi")
    monkeypatch.setattr(tidy, "_height", lambda path: 386)
    p = _plan(d, rename=False, sort=False, convert_which="all", video_to_mp4=True, height=720)
    i = p["items"][0]
    assert i["convert"] == "mp4" and i["dest"] == a and i["final"].endswith("Avatar Part 1.mp4") and i["height"] is None   # (never made bigger)
    assert tidy.convert_note(p["convert_info"]) == ""

def test_the_note_for_each_choice(tmp_path, monkeypatch):
    d = _docs(tmp_path); _make(d, "a.mp4")
    c = lambda **k: dict({"which": "all", "videos": 5, "other": 0, "to": "mp4", "height": None, "converting": 0}, **k)
    assert "already .mp4" in tidy.convert_note(c())
    assert "Retro TV can play all 5" in tidy.convert_note(c(which="unplayable", other=3))
    assert "needs a size" in tidy.convert_note(c(which="bigger"))
    assert "skips videos bigger than 480p" in tidy.convert_note(c(which="smaller", height=480))
    assert tidy.convert_note(c(converting=2)) == "" and tidy.convert_note(c(which="off")) == ""


def test_some_convert_and_the_small_avi_is_named_as_skipped(tmp_path, monkeypatch):
    d = _docs(tmp_path); big = _make(d, "M/Big.mkv"); small = _make(d, "M/Avatar Part 1.avi"); _make(d, "M/Done.mp4")
    monkeypatch.setattr(tidy, "_height", lambda path: 1080 if path == big else 386)
    p = _plan(d, rename=False, sort=False, convert_which="bigger", video_to_mp4=True, height=720)
    c = p["convert_info"]
    assert c["converting"] == 1 and c["skipped"] == 1 and c["videos"] == 3
    note = tidy.convert_note(c)
    assert "1 video will be converted" in note and "1 more video isn't .mp4" in note and "bigger than 720p" in note and "choose All" in note
    p = _plan(d, rename=False, sort=False, convert_which="all", video_to_mp4=True, height=720)
    assert p["convert_info"]["converting"] == 2 and p["convert_info"]["skipped"] == 0 and tidy.convert_note(p["convert_info"]) == ""

def test_only_big_ones_is_changed_to_all_once():
    d = C._upgrade(C._merge(C.DEFAULTS, {"organize": {"convert_which": "bigger", "size": "720p"}, "upgraded": ["steve-names", "hands-off", "steps-v1"]}))
    assert d["organize"]["convert_which"] == "all" and "convert-all-v1" in d["upgraded"]
    d = C._upgrade(C._merge(C.DEFAULTS, {"organize": {"convert_which": "bigger"}, "upgraded": ["steve-names", "hands-off", "steps-v1", "convert-all-v1"]}))
    assert d["organize"]["convert_which"] == "bigger"                              # a later choice of yours is never changed again
