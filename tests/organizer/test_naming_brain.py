"""Episodes that only have a number (or are the pilot): named from their folder, and absolute numbers put in the show's
real seasons (Dragon Ball 1-28 is season 1, 29-57 season 2 …)."""
import os, pytest
from tools import media as M, tidy as T


@pytest.fixture(autouse=True)
def _sorted_layout_with_titles(isolated, monkeypatch):
    """these tests describe the 'Sort into TV Shows and Movies' layout with episode titles and 'Part 1' halves (Options and
    Naming…); the default since 1.1.2 keeps each show where it is, named 'Show S01E05' (tests/test_steve_library.py)"""
    import config as C
    from tools import tidy as T
    monkeypatch.setitem(T.OPTIONS, "layout", "sorted")
    C.set("media.episode_titles", True); C.set("media.segments", "part")


pytest.importorskip("guessit")

def _db_show():
    eps, sizes = [], {1: 28, 2: 29, 3: 44, 4: 21}
    for s, n in sizes.items(): eps += [[s, e, f"Ep {s}x{e}", ""] for e in range(1, n + 1)]
    eps.append([0, 1, "Special", ""])                                                     # specials don't count
    return {"id": 1, "name": "Dragon Ball", "genres": ["Anime"], "episodes": eps}

@pytest.fixture
def shows(monkeypatch, isolated):
    known = {"dragon ball": _db_show(),
             "avatar": {"id": 2, "name": "Avatar: The Last Airbender", "genres": ["Animation"],
                        "episodes": [[1, e, f"A1x{e}", ""] for e in range(1, 21)] + [[2, e, f"A2x{e}", ""] for e in range(1, 21)]}}
    monkeypatch.setattr(M, "show_info", lambda title, year=None: known.get(title.lower()))
    monkeypatch.setattr(T.L, "series", lambda t: None)

def test_absolute_number_goes_to_its_real_season(shows):
    i = T.video(os.path.join("F:", "TV", "Dragon Ball", "Episode 97 Final Match Goku vs. Tien.mkv"))
    assert (i["name"], i["season"], i["episodes"]) == ("Dragon Ball", 3, [40])               # 28 + 29 = 57; 97 - 57 = 40
    i = T.video(os.path.join("F:", "TV", "Dragon Ball", "Episode 28 The Final Blow.mkv"))
    assert (i["season"], i["episodes"]) == (1, [28])
    i = T.video(os.path.join("F:", "TV", "Dragon Ball", "Dragon Ball 029.avi"))
    assert (i["season"], i["episodes"]) == (2, [1])

def test_three_digit_numbers_in_a_show_folder(shows):
    i = T.video(os.path.join("F:", "TV", "Avatar", "101.mkv"))
    assert (i["name"], i["season"], i["episodes"]) == ("Avatar: The Last Airbender", 1, [1])
    i = T.video(os.path.join("F:", "TV", "Avatar", "Season 2", "205.mkv"))                  # the season folder is skipped for the name
    assert (i["season"], i["episodes"]) == (2, [5])

def test_pilot_is_episode_zero(shows):
    p = M.parse(os.path.join("F:", "TV", "The Office", "The Office - Pilot.mkv"))
    assert (p["title"], p["season"], p["episodes"]) == ("The Office", 1, [0])
    p = M.parse(os.path.join("F:", "TV", "The Office", "Pilot.mkv"))
    assert (p["title"], p["season"], p["episodes"]) == ("The Office", 1, [0])
    assert M.ep_code(1, [0]) == "S01E00"

def test_show_folder_names():
    j = os.path.join
    assert M.show_folder(j("F:", "TV", "Dragon Ball", "Season 2", "x.mkv")) == "Dragon Ball"
    assert M.show_folder(j("F:", "TV", "Avatar Season 1", "x.mkv")) == "Avatar"
    assert M.show_folder(j("F:", "TV", "Dragon.Ball.1986.DVDRip", "Disc 3", "x.mkv")) == "Dragon Ball"

@pytest.mark.parametrize("name, seg, code", [
    ("Rugrats S01E01A Tommy's First Birthday.mkv", 1, (1, [1])), ("Rugrats S01E01b.mkv", 2, (1, [1])),
    ("Invader Zim 1x01a The Nightmare Begins.avi", 1, (1, [1])), ("Rugrats - 101b - Waiter, There's a Baby in My Soup.mkv", 2, (1, [1])),
    ("Rugrats S01E01 Part 2.mkv", 2, (1, [1]))])
def test_half_episodes_are_read(name, seg, code, isolated):
    p = M.parse(os.path.join("F:", "TV", "Rugrats", name))
    assert p and p["kind"] == "episode" and p["segment"] == seg and (p["season"], p["episodes"]) == code, p

def test_half_episodes_are_named_your_way(isolated):
    import config as C
    from tools import retro_tv as RT
    assert RT.episode_name("Rugrats", 1, [1], "Tommy's First Birthday", 1) == "Rugrats S01E01 Part 1 - Tommy's First Birthday"
    C.set("media.segments", "letter")
    assert RT.episode_name("Rugrats", 1, [1], "", 2) == "Rugrats S01E01B"

def test_a_row_of_folders_follows_your_rename():
    from tools import rename_like as R
    p = R.folder_pattern("Season 1", "Avatar Season 1")
    assert R.folder_rename_like(p, "Season 2") == "Avatar Season 2" and R.folder_rename_like(p, "Season 10") == "Avatar Season 10"
    p = R.folder_pattern("dragon.ball.s01.dvdrip", "Dragon Ball Season 01")
    assert R.folder_rename_like(p, "dragon.ball.s02.dvdrip") == "Dragon Ball Season 02"
    assert R.folder_pattern("Extras", "Bonus") is None
