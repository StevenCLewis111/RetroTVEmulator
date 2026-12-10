"""Taught by Steve's own renames (moves.jsonl, 2026-12-08: 13,114 moves, most of them typed by hand). Each case is a real
download name from his library and the name he gave it. The default now keeps each show where it lives and tidies the names
around it: Series\\<Genre>\\<Show>\\<Show> Season N\\<Show> SxxEyy (no episode titles, halves as A and B)."""
import os, pytest
import config as C
from tools import tidy as T, media as M, lookup as L, in_place as IP

CASES = [  # (where it was, under the folder you opened)  ->  (where Steve put it)
    (r"Adult\Reno 911 S01-S06 (2003-)\Reno 911 S01 (360p re-dvdrip)\Reno 911 S01E01 The Pilot.mp4",
     r"Adult\Reno 911\Reno 911 Season 1\Reno 911 S01E01.mp4"),
    (r"Fantasy\Supernatural 2005, Series #78901\Supernatural Season 6\Supernatural S06E20 - The Man Who Would Be King.mkv",
     r"Fantasy\Supernatural\Supernatural Season 6\Supernatural S06E20.mkv"),
    (r"Cop or Legal Dramas\Castle Season 1\Castle [1x01] Flowers for Your Grave.mkv",
     r"Cop or Legal Dramas\Castle\Castle Season 1\Castle S01E01.mkv"),
    (r"Cop or Legal Dramas\Monk\Monk Season 1\Monk S01E03 Mr. Monk and the Psychic.mp4",
     r"Cop or Legal Dramas\Monk\Monk Season 1\Monk S01E03.mp4"),
    (r"Horror\The Walking Dead\Dead City\Dead City Season 1\The.Walking.Dead.Dead.City.S01E01.1080p.WEB.h264-ETHEL[TGx]"
     r"\The.Walking.Dead.Dead.City.S01E01.1080p.WEB.h264-ETHEL.mkv",
     r"Horror\The Walking Dead\Dead City\Dead City Season 1\Dead City S01E01.mkv"),
    (r"Horror\The Walking Dead\The Walking Dead Daryl Dixon\The Walking Dead Daryl Dixon Season 1\The.Walking.Dead.Daryl.Dixon.S01E02.mkv",
     r"Horror\The Walking Dead\Daryl Dixon\Daryl Dixon Season 1\Daryl Dixon S01E02.mkv"),
    (r"Horror\The Walking Dead\Fear the Walking Dead\Fear.The.Walking.Dead.S05.COMPLETE.720p.AMZN.WEBRip.x264-GalaxyTV[TGx]\Fear.the.Walking.Dead.S05E01.mkv",
     r"Horror\The Walking Dead\Fear the Walking Dead\Fear the Walking Dead Season 5\Fear the Walking Dead S05E01.mkv"),
    (r"Family\Ben 10\4. Ben 10 Omniverse\Season 1\Ben 10 Omniverse S01E01 The More Things Change.mkv",
     r"Family\Ben 10\4. Omniverse\Omniverse Season 1\Omniverse S01E01.mkv"),
    (r"Family\Ben 10\2. Alien Force\Season 1\Ben 10- Alien Force S01 Episode 03 - Everybody Talks About the Weather.mp4",
     r"Family\Ben 10\2. Alien Force\Alien Force Season 1\Alien Force S01E03.mp4"),
    (r"Adult\Spartacus\2. Spartacus - Gods of the Arena\Gods of the Arena1.mp4",
     r"Adult\Spartacus\2. Spartacus - Gods of the Arena\Spartacus S02E01.mp4"),
    (r"Adult\Spartacus\3. Spartacus - Vengeance\Spartacus S02E01.mp4",
     r"Adult\Spartacus\3. Spartacus - Vengeance\Spartacus S03E01.mp4"),
    (r"Family\Quack Pack\Quack Pack S01E01.mp4", r"Family\Quack Pack\Quack Pack Season 1\Quack Pack S01E01.mp4"),
    (r"Reality\Henry Danger\Henry Danger Season 3\04 - Henry Danger - The Secret Gets Out.mp4",
     r"Reality\Henry Danger\Henry Danger Season 3\Henry Danger S03E04.mp4"),
    (r"Reality\Henry Danger\Henry Danger Season 1\04 - Henry Danger - Something Else.mp4",
     r"Reality\Henry Danger\Henry Danger Season 1\Henry Danger S01E04.mp4"),
    (r"Adult\The Office\The Office Season 1\The Office S01E01 Pilot.mp4", r"Adult\The Office\The Office Season 1\The Office S01E01.mp4"),
    (r"Adult\The Office\The Office Season 1\The Office S01X01 The Accountants.mp4",
     r"Adult\The Office\The Office Season 1\The Office S01X01.mp4"),               # an extra: never episode 1's name
    (r"Reality\Home Improvement\Home Improvement Season 5\Home Improvement 5-01 A Taylor Runs Through It.avi",
     r"Reality\Home Improvement\Home Improvement Season 5\Home Improvement S05E01.avi"),
    (r"Cop or Legal Dramas\Grimm\Grimm Season 5\Grimm.S05E21-22.HDTV.x264-FLEET[eztv].mkv",
     r"Cop or Legal Dramas\Grimm\Grimm Season 5\Grimm S05E21.mkv"),
    (r"Fantasy\Stargate Series\1. Stargate SG-1\Stargate SG-1 Season 7\stargate.sg-1.s07e21e22.dvdrip.xvid-sfm.avi",
     r"Fantasy\Stargate Series\1. Stargate SG-1\Stargate SG-1 Season 7\Stargate SG-1 S07E21E22.avi"),
    (r"Fantasy\Stargate Series\1. Stargate SG-1\Season10\Stargate.SG-1.S10E01.avi",
     r"Fantasy\Stargate Series\1. Stargate SG-1\Stargate SG-1 Season 10\Stargate SG-1 S10E01.avi"),
    (r"Family\Digimon\Digimon Season 3\22 - The Boar Wars.mp4", r"Family\Digimon\Digimon Season 3\Digimon S03E22A.mp4"),
    (r"Family\Digimon\Digimon Season 3\22 - Two Tails.mp4", r"Family\Digimon\Digimon Season 3\Digimon S03E22B.mp4"),
    (r"Reality\Xena Warrior Princess\Xena Season 1\Xena 1x1 Sins of the Past.mp4", r"Reality\Xena\Xena Season 1\Xena S01E01.mp4"),
    (r"Adult\Bob's Burgers\Bob's Burgers Season 01\Bob's Burgers S01E01 Human Flesh.mp4",
     r"Adult\Bob's Burgers\Bob's Burgers Season 01\Bob's Burgers S01E01.mp4"),    # a tidy season folder stays as it is
    (r"Adult\Family Guy\Family Guy Season 11\Family Guy - S11E16 - 12 And A Half Angry Men [1080p Web x265][AAC 5.1].mkv",
     r"Adult\Family Guy\Family Guy Season 11\Family Guy S11E16.mkv"),
    (r"Adult\Freaks and Geeks\Freaks and Geeks Season 1\Episode 1 - Pilot.mkv",
     r"Adult\Freaks and Geeks\Freaks and Geeks Season 1\Freaks and Geeks S01E01.mkv"),
    (r"Adult\Trailer Park Boys\Trailer Park Boys Season 7\Season 7, Episode 1 I Miss Cory and Trevor.avi",
     r"Adult\Trailer Park Boys\Trailer Park Boys Season 7\Trailer Park Boys S07E01.avi"),
    (r"Adult\Parks and Recreation\Parks and Recreation Season 6\Parks and Recreation S06E01+E02 London Pt 1 + Pt 2.mp4",
     r"Adult\Parks and Recreation\Parks and Recreation Season 6\Parks and Recreation S06E01.mp4"),
    (r"Reality\Bob Ross\Bob Ross - The Joy of Painting - Season 16\s16-01 - Two Seasons.avi",
     r"Reality\Bob Ross\Bob Ross Season 16\Bob Ross S16E01.avi"),
    (r"Reality\Practical Jokers\S01E01.avi", r"Reality\Practical Jokers\Practical Jokers Season 1\Practical Jokers S01E01.avi"),
    (r"Family\Invader Zim\Invader_Zim_02A_Bestest_Friend_[sNeK][eb152003].avi", r"Family\Invader Zim\Invader Zim Season 1\Invader Zim S01E02A.avi"),
    (r"Family\Invader Zim\Invader_Zim_02B_Dark_Harvest_[sNeK][8c6c84d5].avi", r"Family\Invader Zim\Invader Zim Season 1\Invader Zim S01E02B.avi"),
]
LEFT_ALONE = [r"Adult\Tales from the Crypt\Tales From The Crypt Season 7\tftc.7.extras.dvdrip-dimension.avi"]


def _p(root, rel): return os.path.join(str(root), *rel.split("\\"))


@pytest.fixture
def library(isolated, monkeypatch, tmp_path):
    root = tmp_path / "Videos" / "Series"
    old = 1_700_000_000
    for rel, _ in CASES:
        p = _p(root, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f: f.write(rel.encode())                       # each file its own content
        os.utime(p, (old, old))
    for rel in LEFT_ALONE:
        p = _p(root, rel); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "wb").write(b"x"); os.utime(p, (old, old))
    monkeypatch.setattr(M, "show_info", lambda *a, **k: None)                  # TVmaze down, like that evening
    monkeypatch.setattr(L, "series", lambda *a, **k: None); monkeypatch.setattr(L, "film", lambda *a, **k: None)
    monkeypatch.setattr(M, "movie_info", lambda *a, **k: None)
    monkeypatch.setattr(T, "_length", lambda p: 1300.0)                        # (every test file is the same "length")
    C.set("tools.allowed_folders", [str(tmp_path)])
    IP._cat.clear()
    return root


def test_his_library_gets_his_names(library):
    p = T.plan(str(library), dict(T.OPTIONS, video_to_mp4=False, music_to_mp3=False, convert_which="off", recycle=True))
    got = {os.path.normcase(i["src"]): i for i in p["items"]}
    wrong = []
    for src, want in CASES:
        it = got.get(os.path.normcase(_p(library, src)))
        dest = os.path.relpath(it["dest"], library) if it and it.get("dest") else ("(delete)" if it else "(nothing)")
        if dest.replace(os.sep, "\\") != want: wrong.append(f"{src}\n   want {want}\n   got  {dest}")
    assert not wrong, f"{len(wrong)} of {len(CASES)} wrong:\n" + "\n".join(wrong)
    for rel in LEFT_ALONE:
        it = got.get(os.path.normcase(_p(library, rel)))
        assert not it or not it.get("dest") or os.path.normcase(it["dest"]) == os.path.normcase(_p(library, rel)), rel


def test_nothing_of_his_goes_to_delete(library):
    p = T.plan(str(library), dict(T.OPTIONS, video_to_mp4=False, music_to_mp3=False, convert_which="off", duplicates=True))
    assert not [i["src"] for i in p["items"] if i.get("kind") == "junk" and i["src"].endswith((".mkv", ".mp4", ".avi"))]


def test_show_folder_names_lose_what_the_download_added():
    for raw, want in (("Reno 911 S01-S06 (2003-)", "Reno 911"), ("Supernatural 2005, Series #78901", "Supernatural"),
                      ("iZombie S01-S05 (2015-)", "iZombie"), ("Ancient Aliens - Season 1-11 - 720p x265 - Dr3adLoX", "Ancient Aliens"),
                      ("Shark Tank Season 1-5", "Shark Tank"), ("Survivor S01-S21", "Survivor"), ("naked and afraid", "Naked and Afraid"),
                      ("Bones Complete Season 1,2,3,4,5,6,7,8,9,10,11 + English Subs (MP4)", "Bones"),
                      ("Everybody Hates Chris (2005) Season 1-4 S01-S04 (1080p WEB-DL x265 HEVC 10bit EAC3 5.1 Silence)", "Everybody Hates Chris"),
                      ("Julie.And.The.Phantoms.S01.COMPLETE.720p.NF.WEBRip.x264-GalaxyTV[TGx]", "Julie And The Phantoms"),
                      ("The Good Place Season 1 to 4 Mp4 1080p", "The Good Place"), ("Reno 911", "Reno 911"), ("2. Alien Force", "2. Alien Force")):
        assert IP.clean_show(raw) == want, raw


def test_season_folders_are_read_whatever_the_download_called_them():
    for raw, n in (("Reno 911 S01 (360p re-dvdrip)", 1), ("Season10", 10), ("SEASON-1", 1), ("Season 1 (PCOK WEB-DL)", 1),
                   ("Shark.Tank.Season.2", 2), ("Pimp My Ride - Season 1", 1), ("S01. Survivor Borneo 2000", 1),
                   ("Charmed.S01.1080p.BluRay.x265-KONTRAST", 1), ("Mythbusters Season 7 (2009)", 7), ("S01", 1),
                   ("Avatar - The Last Airbender Book Three - Fire", 3), ("wheel-of-fortune-season-30episodes", 30)):
        assert IP.season_of(raw) == n, raw
    for raw in ("Season 1-11", "Reno 911 S01-S06 (2003-)", "Survivor S01-S21", "Tales of the Walking Dead S01E01", "Adult"):
        assert IP.season_of(raw) is None, raw


def test_a_half_past_d_is_part_five_not_a_crash():
    from tools import retro_tv as RT
    C.set("media.segments", "letter")
    assert RT.episode_name("Show", 1, [1], segment=5).endswith("S01E01 Part 5")
    assert RT.episode_name("Show", 1, [1], segment=[1, 2]).endswith("S01E01A")


def test_a_show_whose_next_episode_has_no_number_doesnt_stop_the_suggestions():
    out = T.report({"x": {"name": "Show", "info": {"status": "Running", "episodes": [[1, 1, "a", "2020-01-01"]],
                                                   "next": [None, None, "TBA", "2027-01-01"]}, "have": {(1, 1)}, "movies": [], "genre": ""}},
                   [], {}, [], "/x")
    assert any("Next" in line for line in out)


def test_a_site_that_isnt_answering_is_left_alone(monkeypatch):
    calls = []
    import urllib.request, urllib.error
    def fail(*a, **k): calls.append(1); raise urllib.error.URLError("502 Bad Gateway")
    monkeypatch.setattr(urllib.request, "urlopen", fail); monkeypatch.setattr(L.time, "sleep", lambda s: None)
    L._strikes.clear(); L._down_until.clear()
    for _ in range(10): L._get("https://api.tvmaze.com/singlesearch/shows?q=x")
    assert len(calls) <= L.STRIKES + 1 and "api.tvmaze.com" in L.down_hosts()
    L._strikes.clear(); L._down_until.clear()
