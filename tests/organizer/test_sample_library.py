"""A messy, download-style library (tests/sample_names.py) run through Suggest names with a stand-in online catalog:
every file must get exactly the name it should. Add a case there whenever a real name comes out wrong."""
import os, sys, time, pytest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sample_names as S
import config as C
from tools import media as M, lookup as L, tidy as T


@pytest.fixture(autouse=True)
def _sorted_layout_with_titles(isolated, monkeypatch):
    """these tests describe the 'Sort into TV Shows and Movies' layout with episode titles and 'Part 1' halves (Options and
    Naming…); the default since 1.1.2 keeps each show where it is, named 'Show S01E05' (tests/test_steve_library.py)"""
    import config as C
    from tools import tidy as T
    monkeypatch.setitem(T.OPTIONS, "layout", "sorted")
    C.set("media.episode_titles", True); C.set("media.segments", "part")


pytest.importorskip("guessit")
ABBR = {"Dragon Ball": "DB", "Avatar: The Last Airbender": "Av", "Rugrats": "RR", "Invader Zim": "IZ", "The Office": "Of",
        "Aaahh!!! Real Monsters": "RM", "Pokémon": "PK"}
def norm(t): return " ".join("".join(ch if ch.isalnum() else " " for ch in t.lower()).split())

def test_every_sample_gets_the_right_name(isolated, tmp_path, monkeypatch):
    def show_info(title, year=None):
        hit = S.SHOWS.get(norm(title)) or S.SHOWS.get(norm(title).rsplit(" us", 1)[0])
        if not hit: return None
        name, seasons = hit
        return {"id": 1, "name": name, "genres": ["Animation"], "status": "Ended",
                "episodes": [[s, e, f"{ABBR[name]} {s}x{e}", ""] for s, n in seasons.items() for e in range(1, n + 1)]}
    def film(title, year=None):
        hit = S.FILMS.get(norm(title))
        if not hit or (year and hit[1] != year): return None
        return {"name": hit[0], "year": hit[1], "genres": ["Action"], "series": hit[2], "related": hit[3]}
    monkeypatch.setattr(M, "show_info", show_info); monkeypatch.setattr(L, "film", film)
    monkeypatch.setattr(L, "series", lambda t: None); monkeypatch.setattr(M, "movie_info", lambda t, y=None: None)
    root, lib = tmp_path / "Messy", tmp_path / "Library"
    C.set("tools.allowed_folders", [str(root), str(lib)])
    for src, _, _ in S.CASES:
        p = root.joinpath(*src.split("\\")); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b"x")
        os.utime(p, (time.time() - 3600, time.time() - 3600))
    p = T.plan(str(root), dict(T.OPTIONS, genres=False, video_to_mp4=False, music_to_mp3=False, recycle=False, library=str(lib)))
    got = {os.path.relpath(i["src"], root).replace(os.sep, "\\"): os.path.relpath(i.get("final") or i["dest"], lib).replace(os.sep, "\\")
           for i in p["items"] if i.get("dest")}
    wrong = [f"{why}: {src} -> {got.get(src)} (want {want})" for src, want, why in S.CASES if got.get(src) != want]
    assert not wrong, "\n".join(wrong)

def test_extra_copies_go_and_the_best_stays(isolated, tmp_path, monkeypatch):
    monkeypatch.setattr(L, "film", lambda t, y=None: {"name": "Shrek", "year": 2001, "genres": [], "series": None, "related": []} if norm(t) == "shrek" else None)
    monkeypatch.setattr(L, "series", lambda t: None); monkeypatch.setattr(M, "movie_info", lambda t, y=None: None)
    root = tmp_path / "Movies"; C.set("tools.allowed_folders", [str(root)])
    a = root / "Shrek (2001)" / "Shrek.avi"; b = root / "Shrek.2001.1080p.BluRay" / "Shrek.2001.1080p.mkv"; sub = root / "Shrek (2001)" / "Shrek.srt"
    for f, size in ((a, 10), (b, 5000), (sub, 3)):
        f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(b"x" * size); os.utime(f, (time.time() - 3600,) * 2)
    p = T.plan(str(root), dict(T.OPTIONS, genres=False, video_to_mp4=False, music_to_mp3=False, recycle=True))
    by = {os.path.basename(i["src"]): i for i in p["items"]}
    assert by["Shrek.2001.1080p.mkv"]["dest"].endswith(os.path.join("Shrek", "Shrek.mkv"))                # the bigger one keeps the name
    assert by["Shrek.avi"]["kind"] == "junk" and by["Shrek.srt"]["kind"] == "junk"                       # the extra copy and its captions
