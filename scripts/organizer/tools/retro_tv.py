"""
retro_tv.py: what Steve's Retro TV Emulator (github.com/StevenCLewis111/RetroTVEmulator) expects from the media she
organizes. Her naming, folders and converting follow this, and her instructions include GUIDE.

How the emulator reads a library (from its README and scripts/media/media.py):
  - TV:  TV Shows\\<Show>\\Season 1\\<Show> S01E01.mkv. "Season 1", "Season 01" and "<Show> Season 1" folders all work, and
         S01E01 or "Season 1 Episode 1" in the name. Folders like Cartoons, Comedy, Anime above the shows are fine (they
         are never taken for a show's name).
         A show's movies: S04M02 (season 4's 2nd movie, after its episodes), S01E11M01 (plays after S01E11), M01 (after
         the whole series).
  - Movies: anything under a folder named Movies is a movie. A folder whose name has "Movie"/"Movies" in it is a
         collection (Iron Man Movies): it plays in random order unless the channel is on Marathon. Files in it can be
         numbered "1. Name" / "01. Name" (the number is dropped in the guide). A film in parts needs "Part 1" / "Part 2".
  - It rejects two files with the same name and different types (Show S01E01.avi beside Show S01E01.mp4), and skips
         files tagged sample, trailer, featurette, extras, bonus or unaired.
  - Captions: beside the video with the same name (Show S01E01.srt, Show S01E01.en.srt); SRT VTT ASS SSA SUB SMI.
  - Video it plays: MP4 MKV AVI MOV WEBM M4V WMV FLV MPG MPEG TS M2TS. Music: MP3 WAV OGG FLAC M4A AAC WMA.
  - Commercials and bumpers: clips of 5 minutes or less (anything longer is rejected as a commercial).
  - The guide drops years, release tags and episode markers from what it shows, but clean names work best.
"""
import os, re
import logging
# WARNING: logs.failed: a failure carried past is written down once
import logs

NAME = "Retro TV Emulator"
VIDEO_OK = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".m2ts"}
MUSIC_OK = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".wma"}
CAPTIONS_OK = {".srt", ".vtt", ".ass", ".ssa", ".sub", ".smi"}
try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_RETRO_TV_*, COMMERCIAL_MAX_SECONDS); they are used only when that module fails to import.
COMMERCIAL_MAX_SECONDS = getattr(_gov, "COMMERCIAL_MAX_SECONDS", 300) if _gov is not None else 300
SKIPPED_WORDS = re.compile(r"(?i)(?:^|[ ._()\[\]-])(?:unaired[ ._-]*pilot|unaired|bonus|extras?|featurette|trailer|sample)(?:$|[ ._()\[\]-])")


def needs_converting(path):
    """only what the emulator can't play (.vob .divx .ogm .rmvb .3gp, .opus .ape .aiff .alac .wv .mka…): everything else stays as it is"""
    e = os.path.splitext(path)[1].lower()
    from tools import media as M
    if e in M.VIDEO or e in {".vob", ".divx", ".ogm", ".rmvb", ".rm", ".3gp", ".asf", ".f4v", ".mts", ".dv"}: return e not in VIDEO_OK
    if e in {".mp3", ".flac", ".m4a", ".wav", ".ogg", ".opus", ".wma", ".aac", ".aiff", ".aif", ".ape", ".alac", ".wv", ".mka"}:
        return e not in MUSIC_OK
    return False

def _naming(key, default):
    try: return __import__("config").get(f"media.{key}", default)
    except Exception as _failed: logs.failed("retro_tv._naming", _failed); return default

def season_folder(show, season):
    """'The Simpsons Season 1' (inside a folder named 'The Simpsons'), or 'Season 1' / 'Season 01' (Naming…)"""
    style = _naming("season_folders", "show")
    return (f"Season {int(season):02d}" if style == "padded" else f"S{int(season):02d}" if style == "short"
            else f"Season {int(season)}" if style == "plain" else f"{show} Season {int(season)}")

def episode_name(show, season, episodes, title="", segment=None, extra=None):
    """'The Simpsons S01E02 - Bart the Genius' (two-parters: S01E01E02); a half-episode (segment 1 or 2, the a and b of a
    half-hour): 'Rugrats S01E01 Part 1 - Tommy's First Birthday', or 'Rugrats S01E01A - …' (Naming: Half-episodes)"""
    eps = list(episodes) if isinstance(episodes, (list, tuple)) else ([episodes] if episodes is not None else [])
    # WARNING: a two-episode file: S05E21E22 (or
    if len(eps) > 1 and _naming("multi_episode", "both") == "first": eps = eps[:1]
    # WARNING: its first number, Naming)
    eps = "".join(f"E{int(e):02d}" for e in eps)
    # WARNING: an extra: S01X01, S07E17X01
    if extra: eps += f"X{int(extra):02d}"
    seg = ""
    if segment:
        n = int(segment[0] if isinstance(segment, (list, tuple)) else segment)
        seg = "ABCD"[n - 1] if _naming("segments", "part") == "letter" and 1 <= n <= 4 else f" Part {n}"
    return f"{show} S{int(season):02d}{eps}{seg}" + (f" - {title}" if title and _naming("episode_titles", True) else "")

def season_movie_name(show, season, number, after_episode=None, title=""):
    """a show's movie: 'Pokemon S01M01 - Mewtwo Strikes Back', or S01E11M01 to play after episode 11, or M01 after the series"""
    tag = (f"S{int(season):02d}E{int(after_episode):02d}M{int(number):02d}" if season and after_episode else
           f"S{int(season):02d}M{int(number):02d}" if season else f"M{int(number):02d}")
    return f"{show} {tag}" + (f" - {title}" if title else "")

# WARNING: ---------------------------------------------------------------- a movie's name: the year only when it's needed
SHARED_NAMES = {"the lion king", "the fly", "dune", "total recall", "robocop", "the thing", "scarface", "psycho", "halloween",
                "the little mermaid", "aladdin", "mulan", "the jungle book", "cinderella", "beauty and the beast", "pinocchio"}

def year_wanted(title, year=None, others=()):
    """Steve's rule (Settings: media.movie_years): no year, unless two movies share the name (remakes) — then the year tells
    them apart. 'always' / 'never' too. others: other titles in the same plan or library."""
    mode = str(__import__("config").get("media.movie_years") or "remakes").lower()
    if mode == "always": return bool(year)
    if mode == "never" or not year: return False
    t = title.strip().lower()
    # WARNING: two in your library
    if sum(1 for o in others if o.strip().lower() == t) >= 2: return True
    try:
        from tools import title_index as TI
        if TI.ready():
            same = [c for c in TI.match(title, None, "movie", limit=12) if c["exact"] and (c["votes"] or 0) >= 300]
            return len({c["year"] for c in same}) >= 2
    except Exception as _failed: logs.failed("retro_tv.year_wanted", _failed)
    from tools import title_index as TI
    return TI.norm(title) in {TI.norm(s) for s in SHARED_NAMES}

def movie_name(title, year=None, others=()):
    """'Shrek' / 'The Lion King (1994)'"""
    return f"{title} ({year})" if year_wanted(title, year, others) else title

def numbered(n, name):
    """a movie in a collection, in release order: '01. Iron Man (2008)'"""
    return f"{int(n):02d}. {name}"



GUIDE = (
    "Everything you organize is for {user}'s Retro TV Emulator, which turns the library into TV channels. It expects:\n"
    "- TV: TV Shows\\<Show>\\<Show> Season 1\\<Show> S01E01 - <Episode title>.mkv (\"Season 1\" folders work too; genre "
    "folders such as Comedy above the shows are fine). A show's movies are tagged S04M02 (season 4's 2nd movie), "
    "S01E11M01 (plays after episode 11) or M01 (after the whole series).\n"
    "- Movies: under a Movies folder. A series goes together in '<Series> Movies' with each film numbered in release order: "
    "'01. Iron Man (2008)', '02. Iron Man 2 (2010)'. A film in parts needs 'Part 1' / 'Part 2'.\n"
    "- Music: Music\\<Artist>\\<Album>\\01 - <Song>.mp3, with proper artist, album and song names.\n"
    "- Captions sit beside the video with the same name (Show S01E01.srt or .en.srt).\n"
    "- It plays MP4 MKV AVI MOV WEBM M4V WMV FLV MPG MPEG TS M2TS and MP3 WAV OGG FLAC M4A AAC WMA: only convert other "
    "types. Never leave two files with the same name and different types in one folder: the emulator rejects them.\n"
    "- Files named sample, trailer, featurette, extras, bonus or unaired are skipped by it. Commercials and bumpers are "
    "clips of 5 minutes or less.")


