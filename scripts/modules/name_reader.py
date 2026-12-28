"""The one reader of what a media file's own name says (season, episode, a show's movie tag, an extra): the TV app's grouping (media.py) and the Media Organizer (tools/media.py, tidy.py, lanes.py) both read names here, so they always give the same answer for the same name."""
# WARNING: owner 2026-12-27 ("Create one that feeds both locations properly so they get the same answers"): the TV app read S01X01 (an extra) as episode 1 and the Organizer read S01E11M01 as a film called "Pokemon S01E11M01"; every name is now read by this one module.
import re

# WARNING: owner 2026-12-03: a movie's tag says where it belongs: S04M02 is season 4's second movie (after the season), S01E11M01 the first movie after season 1 episode 11, and a bare M01 / M02 ties films named differently in one folder together in that order.
_MOVIE_TAG = re.compile(r"(?i)(?:^|[^a-z0-9])(?:s(\d+)[\s._-]*(?:e(\d+)[\s._-]*)?m(\d+)|m(\d{2,3}))(?:$|[^a-z0-9])")
# WARNING: S01X01, S07E17X01: an extra of that season (or of that episode), never episode 1.
_EXTRA = re.compile(r"(?i)(?:^|[^a-z0-9])s(\d{1,2})[\s._-]*(?:e(\d{1,3})[\s._-]*)?x(\d{1,3})(?:$|[^a-z0-9])")
_SXE = re.compile(r"(?i)\bs(\d+)[\s._-]*e[\s._-]*(\d+)\b")
_NXN = re.compile(r"(?i)\b(\d{1,2})[\s._-]*x[\s._-]*(\d{1,3})\b")
_WORDS = re.compile(r"(?i)\bseason[\s._-]*(\d+).*?\bepisode[\s._-]*(\d+)\b")
_EP_ONLY = re.compile(r"(?i)\bep(?:isode)?[\s._-]*(\d+)\b")


def movie_tag(text):
    """(season or None, the episode it airs after or 0 for the season's end, movie number) a name's movie tag carries, or None: S04M02 -> (4, 0, 2), S01E11M01 -> (1, 11, 1), M02 -> (None, 0, 2)."""
    m = _MOVIE_TAG.search(str(text))
    if not m:
        return None
    if m.group(4) is not None:
        return None, 0, int(m.group(4))
    return int(m.group(1)), int(m.group(2) or 0), int(m.group(3))


def extra_tag(text):
    """(season, episode or None, extra number) of an extra's tag (S01X01, S07E17X01), or None."""
    m = _EXTRA.search(str(text))
    if not m:
        return None
    return int(m.group(1)), (int(m.group(2)) if m.group(2) else None), int(m.group(3))


def extra_start(text):
    """Where an extra's tag starts in the text (its leading separator skipped), or None."""
    m = _EXTRA.search(str(text))
    if not m:
        return None
    return m.start() + (1 if m.group(0)[:1] and not m.group(0)[:1].isalnum() else 0)


def movie_tag_text(season, after_episode, movie):
    """The tag a show's movie is written with: S04M02, S01E11M01 (after episode 11) or M02 (after the whole series)."""
    if season and after_episode:
        return "S%02dE%02dM%02d" % (int(season), int(after_episode), int(movie))
    if season:
        return "S%02dM%02d" % (int(season), int(movie))
    return "M%02d" % int(movie)


def read(text):
    """What a file name says, in one dict: kind is "seriesmovie" (a show's movie: season (None for a bare M01), after, movie), "extra" (season, episode, extra), "episode" (season, episode), "episode_number" (an episode number with no season: season None) or None. A movie tag is read first (S01E11M01 would otherwise read as episode 11), then an extra (S01X01 would otherwise read as 1x01)."""
    low = str(text).lower()
    tag = movie_tag(low)
    if tag:
        return {"kind": "seriesmovie", "season": tag[0], "after": tag[1], "movie": tag[2], "episode": None, "extra": None}
    extra = extra_tag(low)
    if extra:
        return {"kind": "extra", "season": extra[0], "episode": extra[1], "extra": extra[2], "after": None, "movie": None}
    for pattern in (_SXE, _NXN, _WORDS):
        m = pattern.search(low)
        if m:
            return {"kind": "episode", "season": int(m.group(1)), "episode": int(m.group(2)), "after": None, "movie": None, "extra": None}
    m = _EP_ONLY.search(low)
    if m:
        return {"kind": "episode_number", "season": None, "episode": int(m.group(1)), "after": None, "movie": None, "extra": None}
    return {"kind": None, "season": None, "episode": None, "after": None, "movie": None, "extra": None}
