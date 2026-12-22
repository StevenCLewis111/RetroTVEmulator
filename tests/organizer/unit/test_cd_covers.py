"""The Scrapers tab's Music part (owner 2026-12-09: "a scrap for cd cover art for those albums" for the CD player on Channel 03)."""
import io, os, struct
from PIL import Image


def _png():
    out = io.BytesIO(); Image.new("RGB", (8, 8), (200, 30, 30)).save(out, "PNG"); return out.getvalue()


def _album(root, name, songs=("01 One.mp3", "02 Two.mp3")):
    folder = os.path.join(root, name); os.makedirs(folder)
    for s in songs: open(os.path.join(folder, s), "w").close()
    return folder


def test_a_backed_up_cd_is_named_from_its_folder_and_takes_the_one_sure_album(tmp_path, monkeypatch):
    from tools import scrapers as S
    music = tmp_path / "Music"
    folder = _album(str(music / "Queen"), "A Night at the Opera")
    assert S.what_cd(folder) == ("Queen", "A Night at the Opera"), "no tags: the folder above is the artist"
    assert S.what_cd(_album(str(music), "Pink Floyd - The Wall")) == ("Pink Floyd", "The Wall")
    asked = []
    monkeypatch.setattr(S, "_mb", lambda path: asked.append(path) or {"release-groups": [
        {"id": "rg1", "title": "A Night at the Opera", "first-release-date": "1975-11-21", "artist-credit": [{"name": "Queen"}]},
        {"id": "rg2", "title": "A Night at the Opera Live", "artist-credit": [{"name": "Queen"}]}]})
    found = S.search_cds("A Night at the Opera", "Queen")
    assert 'releasegroup%3A%22A%20Night%20at%20the%20Opera%22%20AND%20artist%3A%22Queen%22' in asked[0]
    assert found[0] == {"title": "A Night at the Opera", "artist": "Queen", "year": 1975, "picture": "https://coverartarchive.org/release-group/rg1/front-500"}
    assert S.sure_cd(found, "Queen", "A Night at the Opera") is found[0]
    assert S.sure_cd(found, "Queen", "Jazz") is None
    monkeypatch.setattr(S, "main_dir", lambda: str(tmp_path / "assets"))
    monkeypatch.setattr(S, "cd_picture", lambda r: _png())
    assert S.give_cd_cover(folder, found[0])
    import cover_art
    assert cover_art.picture_file(str(tmp_path / "assets" / "images" / "boxart" / "CDs" / "A Night at the Opera.png")), "kept once in boxart/shared, the CD's name pointing at it"


def test_a_real_cd_is_looked_up_by_its_disc_id_and_written_down(tmp_path, monkeypatch):
    from tools import scrapers as S
    import cd_audio
    monkeypatch.setattr(cd_audio, "disc_id_for", lambda root: "nljDXdC8B_pDwbdY1vZJvdrAZI4-")
    monkeypatch.setattr(S, "_mb", lambda path: {"releases": [{"artist-credit": [{"name": "Artist", "joinphrase": ""}],
                                                              "release-group": {"id": "rg9", "title": "Album", "first-release-date": "1999"},
                                                              "media": [{"discs": [{"id": "nljDXdC8B_pDwbdY1vZJvdrAZI4-"}],
                                                                         "tracks": [{"position": 2, "title": "Second"}, {"position": 1, "title": "First"}]}]}]})
    found = S.lookup_disc("D:\\")
    assert [(r["artist"], r["title"], r["year"]) for r in found] == [("Artist", "Album", 1999)]
    monkeypatch.setattr(S, "main_dir", lambda: str(tmp_path / "assets"))
    monkeypatch.setattr(S, "cd_picture", lambda r: _png())
    assert S.give_cd_cover("D:\\", found[0])
    assert found[0]["tracks"] == ["First", "Second"], "the song names, for the CD player's title"
    assert cd_audio.read_discs(str(tmp_path / "assets")) == {"nljDXdC8B_pDwbdY1vZJvdrAZI4-": {"name": "Artist - Album", "artist": "Artist", "album": "Album", "tracks": ["First", "Second"]}}
    assert cd_audio.cover_path_for(str(tmp_path / "assets"), "D:") == str(tmp_path / "assets" / "images" / "boxart" / "CDs" / "Artist - Album.png")


def test_a_cds_cover_follows_its_songs_to_a_renamed_folder(tmp_path, monkeypatch):
    from tools import retro_tv_link as L
    import cd_audio
    main = tmp_path / "main"
    monkeypatch.setattr(L, "_main_dir", lambda base: str(main))
    old = str(tmp_path / "Music" / "Old Name")
    new = str(tmp_path / "Music" / "New Name")
    cover = cd_audio.album_cover_path(str(main), old)
    os.makedirs(os.path.dirname(cover)); open(cover, "wb").write(_png())
    n = L.follow_covers([[os.path.join(old, "01.mp3"), os.path.join(new, "01.mp3")], [os.path.join(old, "02.mp3"), os.path.join(new, "02.mp3")]], base=str(tmp_path))
    assert n == 1
    assert os.path.isfile(cd_audio.album_cover_path(str(main), new)) and not os.path.exists(cover)


def test_the_music_part_is_on_the_scrapers_page():
    page = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "scripts", "modules", "organizer_scrapers.py"), encoding="utf-8").read()
    assert 'PARTS = ("Games", "Videos", "Music", "Captions")' in page
    for words in ('"MUSICBRAINZ"', 'self._find(name)', 'self.sc.cd_items'):
        assert words in page
    assert '"CD:"' not in page, "Search By Hand's CD: row went with it (owner 2026-12-10: \"remove search by hand button\", README 522hv)"


def test_the_best_match_of_the_same_name_is_taken_for_videos_and_music():
    # WARNING: owner 2026-12-20: 4829 videos were left "with more than one match to pick"; "yes, music should too".
    from tools import scrapers as S
    shows = [{"source": "tmdb", "title": "The Simpsons", "year": 1989}, {"source": "tvmaze", "title": "Simpsons", "year": 1989},
             {"source": "tmdb", "title": "Monk", "year": 2002}, {"source": "tmdb", "title": "Monk", "year": 2011}]
    assert S.sure_video(shows, "Simpsons") is shows[0]
    assert S.sure_video(shows, "Monk") is shows[2], "no year in the file: TMDB's best match"
    assert S.sure_video(shows, "Monk", 2011) is shows[3]
    assert S.sure_video(shows, "Monk", 2012) is shows[3], "a year off by one"
    assert S.sure_video(shows, "Monk", 1990) is None
    assert S.sure_video(shows, "Psych") is None
    albums = [{"title": "Greatest Hits", "artist": "Queen"}, {"title": "Greatest Hits", "artist": "ABBA"}, {"title": "Abbey Road", "artist": "The Beatles"}]
    assert S.sure_cd(albums, "", "Greatest Hits") is albums[0]
    assert S.sure_cd(albums, "ABBA", "Greatest Hits") is albums[1]
    assert S.sure_cd(albums, "Beatles", "Abbey Road") is albums[2]
    assert S.sure_cd(albums, "Elvis", "Greatest Hits") is None
