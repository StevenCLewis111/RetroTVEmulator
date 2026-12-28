"""
media.py: what a video file is: names read, shows and movies looked up.

The Organizer reads each video's file name (guessit understands "The.Expanse.S02E05.1080p.mkv", "Arrival (2016).mp4", "3x07" ...),
looks the title up online, and can then
    - sort them by genre:  Movies\\<Genre>\\<Title (Year)>\\<Title (Year)>.mkv
                           TV Shows\\<Genre>\\<Show>\\Season 01\\<Show> - S01E05 - <Episode title>.mkv
      (subtitles move with their video; samples and leftover .nfo/.txt files go to "To delete")
    - write a library report: missing episodes, complete and ended shows, episodes coming up, duplicate copies,
      low-quality files worth upgrading, movie collections you're part-way through, biggest files, and anything unrecognised.

Lookups
    TV shows   TVmaze (free, no key)
    Movies     TMDB (free key: themoviedb.org > Settings > API; paste it into Settings > Movie lookup key).
               With no key the genre comes from the offline title list, and collections are skipped.
Results are kept in logs/media_cache.json (TV refreshed weekly, so new episodes show up).
"""
import sys
import os, re, json, time, threading, urllib.request, urllib.parse, urllib.error
import config as C, logs

log = logs.get(__name__)
TVMAZE = "https://api.tvmaze.com"
TMDB = "https://api.themoviedb.org/3"
VIDEO = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts", ".webm", ".flv", ".divx"}
SUBS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt"}
JUNK = {".nfo", ".txt", ".url", ".sfv", ".jpg", ".jpeg", ".png", ".md5", ".srr", ".htm", ".html", ".website", ".lnk", ".svg", ".exe", ".torrent"}
GENRE_ORDER = ["Anime", "Animation", "Documentary", "Horror", "Sci-Fi", "Fantasy", "Comedy", "Crime", "Action", "Thriller",
               "Mystery", "Romance", "Family", "Children", "Western", "War", "History", "Music", "Sports", "Adventure",
               "Reality", "Talk Show", "Drama"]
GENRE_NAMES = {"Science-Fiction": "Sci-Fi", "Science Fiction": "Sci-Fi", "Action & Adventure": "Action", "Sci-Fi & Fantasy": "Sci-Fi",
               "War & Politics": "War", "Kids": "Children", "TV Movie": "Drama", "Musical": "Music", "Supernatural": "Fantasy",
               "Espionage": "Thriller", "Legal": "Crime", "Medical": "Drama", "Food": "Reality", "Travel": "Documentary",
               "Nature": "Documentary", "Game Show": "Reality"}
BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

_cache, _cache_lock, _last_call = None, threading.Lock(), [0.0]

def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


# WARNING: ---------------------------------------------------------------- cache + web
def _cache_path(): return C.path("logs", "media_cache.json")

def cache():
    global _cache
    if _cache is None:
        try:
            with open(_cache_path(), encoding="utf-8") as f: _cache = json.load(f)
        except FileNotFoundError:
            # WARNING: the normal end: nothing has been looked up yet.
            _cache = {}
        except (OSError, ValueError) as _caught:
            logs.failed("media.cache: with open(_cache_path(), encoding='utf-8') as f:", _caught)
            _cache = {}
    return _cache

def save_cache():
    with _cache_lock:
        os.makedirs(os.path.dirname(_cache_path()), exist_ok=True)
        tmp = _cache_path() + ".tmp"
        # WARNING: a copy: other threads keep adding while it's written
        snap = dict(cache())
        with open(tmp, "w", encoding="utf-8") as f: json.dump(snap, f)
        os.replace(tmp, _cache_path())

def web_json(url, headers=None):
    """GET JSON politely (TVmaze asks for at most ~20 calls per 10 s: we wait 0.5 s between calls). None = not found."""
    wait = 0.5 - (time.time() - _last_call[0])
    if wait > 0: time.sleep(wait)
    _last_call[0] = time.time()
    from tools import lookup as L
    host = urllib.parse.urlparse(url).netloc
    # WARNING: not answering: not asked again for a while (lookup.note)
    if L.is_down(host): raise LookupDown(host)
    req = urllib.request.Request(url, headers={"User-Agent": "RetroTVEmulator-MediaOrganizer/1.0 ( https://github.com/StevenCLewis111/RetroTVEmulator )", "Accept": "application/json", **(headers or {})})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=_wait_s("WAIT_ORGANIZER_MEDIA_WEB_JSON_TIMEOUT", 8)) as r:
                out = json.load(r); L.note(host, True); return out
        except urllib.error.HTTPError as e:
            if e.code == 404: L.note(host, True); return None
            if e.code == 429: time.sleep(2 + attempt * 3); continue
            if e.code >= 500: L.note(host, False)
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            L.note(host, False); raise
    return None

class LookupDown(OSError):
    """a site that isn't answering right now"""

def nice_genre(genres):
    """the one genre folder for a title: the most specific of its genres (Sci-Fi beats Drama)"""
    names = [GENRE_NAMES.get(g, g) for g in genres or []]
    order = C.get("media.genre_order") or GENRE_ORDER
    for g in order:
        if g in names: return g
    return names[0] if names else "Unsorted"

RESERVED = re.compile(r"^(?:con|prn|aux|nul|clock\$|com[0-9¹²³]|lpt[0-9¹²³])$", re.I)

def clean(name):
    """a name Windows will accept: no <>:"/\\|?* , no trailing dot or space, not a device name (CON, AUX, NUL, COM1…),
    and not so long it breaks Explorer (a part of a path stays under 180 characters)"""
    # WARNING: "Spider-Man: Into…" -> "Spider-Man - Into…"
    s = re.sub(r"\s*:\s*", " - ", name or "")
    s = re.sub(r"\s+", " ", BAD.sub("", s)).strip().rstrip(". ")
    stem = s.split(".")[0].strip()
    if RESERVED.match(stem): s = stem + "_" + s[len(s.split(".")[0]):]
    if len(s) > 180:
        base, dot, ext = s.rpartition(".")
        s = (base[:180 - len(ext) - 1].rstrip(" .") + "." + ext) if dot and len(ext) <= 5 else s[:180].rstrip(" .")
    return s

# WARNING: ---------------------------------------------------------------- reading file names
_MULTI_EP = re.compile(r"(?i)(s\d{1,2}[ ._-]?e\d{1,3})\s*(?:[+&]|and|-)\s*e?(\d{1,3})(?!\d)")
# WARNING: owner 2026-12-27 ("Create one that feeds both locations properly so they get the same answers"): an extra's tag (S01X01, S07E17X01) and a show's movie tag (S04M01, S01E11M01, M01) are read by name_reader, the TV app's reader too.
import name_reader
_GLUED = re.compile(r"(?i)(s\d{1,2}e\d{1,3})(?=[a-z]{2})")
_SEASON_EPISODE = re.compile(r"(?i)\bseason[\s._-]*(\d{1,2})[\s._,-]*episodes?[\s._-]*(\d{1,3})(?!\d)")
_BOTH = re.compile(r"(?i)e\d{1,3}e\d{1,3}")
_EPCODE_ANY = re.compile(r"(?i)s\d{1,2}[\s._-]?e\d{1,3}|\b\d{1,2}x\d{2,3}\b")
_BONUS = re.compile(r"(?i)(?:^|[\s._\-\[(])(?:extras|featurettes?|behind[\s._-]the[\s._-]scenes|deleted[\s._-]scenes|bloopers|"
                    r"gag[\s._-]reel)(?:$|[\s._\-\])])")
_HALF = re.compile(r"(?i)(?:s\d{1,2}e\d{1,3}|\d{1,2}x\d{2,3})[\s._-]*(?:part|pt)[\s._-]*\d")
_parsed = {}
def parse(path):
    """what a video file is: dict(kind='episode'|'movie', title, year, season, episodes[], quality) or None (read once per
    file name: a big folder is read in one pass, not three)"""
    hit = _parsed.get(path, False)
    if hit is not False: return dict(hit) if hit else None
    out = _parse(path)
    if len(_parsed) > 50000: _parsed.clear()
    _parsed[path] = dict(out) if out else None
    return out

def forget_parsed(): _parsed.clear(); _straight.clear()

_NO_NAME_OF_ITS_OWN = re.compile(r"(?i)^(?:movie|film|video|main|feature|untitled|title[\s._-]*t?\d*|\d{1,3})$")


def _same_film_name(a, b):
    """True when two titles are the same film's name (small letters, punctuation and a leading The/A/An aside)."""
    def key(t):
        return re.sub(r"^(the|a|an) ", "", re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip())
    return bool(key(a)) and key(a) == key(b)


def _parse(path):
    name = os.path.basename(path); parent_name = os.path.basename(os.path.dirname(path))
    try:
        from guessit import guessit
    except ImportError:
        return _parse_simple(name, parent_name, path)
    from tools import in_place as IP
    # WARNING: "The Office S01X01 The Accountants": an
    x = name_reader.extra_tag(name)
    # WARNING: extra, never taken for episode 1
    if x:
        g = dict(guessit(name[:name_reader.extra_start(name)].strip(" ._-") + os.path.splitext(name)[1]))
        show = str(g.get("title") or "").strip() or show_folder(path)
        if show:
            return {"kind": "episode", "title": show, "year": g.get("year"), "season": x[0],
                    "episodes": [x[1]] if x[1] is not None else [], "extra": x[2], "quality": "", "source": ""}
    # WARNING: extras: left where they are
    if _BONUS.search(os.path.splitext(name)[0]) and not _EPCODE_ANY.search(name): return None
    # WARNING: written S07E21E22 (before the rewrites below)
    both = bool(_BOTH.search(name))
    # WARNING: "Season 03, Episode 09"
    name = _SEASON_EPISODE.sub(lambda m: f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}", name)
    # WARNING: "s16-01"
    name = re.sub(r"(?i)(?<![a-z0-9])s(\d{1,2})-(\d{2})(?!\d)", lambda m: f"S{int(m.group(1)):02d}E{m.group(2)}", name)
    # WARNING: "S03E14HDTV" -> "S03E14 HDTV"
    name = _GLUED.sub(r"\1 ", name)
    # WARNING: "S06E01+E02", "S03E10&E11" -> S06E01E02
    name = _MULTI_EP.sub(lambda m: m.group(1) + "E" + m.group(2), name)
    # WARNING: the season folder it's in
    sn = IP.season_of(parent_name)
    # WARNING: '2. Spartacus - Gods of the Arena'
    nm = None if sn else re.match(r"^(\d{1,2})\.\s*.+?\s+-\s+.+$", parent_name)
    if nm: sn = int(nm.group(1))
    # WARNING: "Home Improvement 5-01" in Season 5
    if sn:
        name = re.sub(rf"(?<![\d-])0?{sn}-(\d{{2}})(?![\d-])", lambda m: f"S{sn:02d}E{m.group(1)}", name, count=1)
    # WARNING: "S01E01A" -> "S01E01" + half 1
    name, segment = split_segment(name)
    g = dict(guessit(name))
    code = re.search(r"(?i)(?<![a-z0-9])s(\d{1,2})[\s._-]?e(\d{1,3})(?!\d)", name)
    # WARNING: "S11E16 - 12 And A Half Angry Men": the code
    if code and (g.get("season") is None or g.get("episode") in (None, [])):
        # WARNING: wins over numbers in the title
        g.update(type="episode", season=int(code.group(1)), episode=int(code.group(2)))
        if not g.get("title") or re.match(r"^\d", str(g.get("title"))): g["title"] = name[:code.start()].strip(" ._-") or None
    # WARNING: "s16-01 - Two Seasons": the name starts
    if code and code.start() <= 1 or re.match(r"(?i)^\d{1,2}x\d{2}", name):
        # WARNING: with its code, the show is the folder's
        g["title"] = show_folder(path) or g.get("title")
    # WARNING: "S05E21-22", "Episode 21 & 22", "3x11-12":
    if isinstance(g.get("episode"), list) and not both:
        # WARNING: its first number (you kept both only for
        g["episode"] = g["episode"][0]
                                                                                 # WARNING: S07E21E22 written that way)
    if g.get("type") == "episode" and g.get("season") is None and sn and not counts_straight(path):
        # WARNING: "04 - Henry Danger - …" in "Henry Danger Season 3" is S03E04
        g["season"] = sn
        if not g.get("title"): g["title"] = show_folder(path)
    # WARNING: "Gods of the Arena1", "S01E01" alone
    if g.get("type") != "episode" and sn:
        tail = re.search(r"(?<![\d])(\d{1,2})$", os.path.splitext(name)[0].strip())
        if tail: g.update(type="episode", episode=int(tail.group(1)), season=sn)
    if g.get("type") == "episode" and (not g.get("title") or re.match(r"(?i)^(?:episode|ep)[\s._-]*\d", name)):
        # WARNING: "S01E01.avi" in Practical Jokers, "Episode 1 - Pilot" in Freaks and Geeks
        g["title"] = show_folder(path) or g.get("title")
    if segment is None and g.get("type") == "episode" and isinstance(g.get("part"), int) and _HALF.search(name):
        # WARNING: "S01E01 Part 2" (a half); not "S01E01 Pilot Pt 1" (part of a story told
        segment = g["part"]
                                                # WARNING: over two episodes) and not the parts of a two-episode file
    ep = _episode_by_number(name, path, g)
    if ep and segment: ep["segment"] = segment
    # WARNING: "Episode 97", "101", "Pilot" in a show's folder
    if ep: return ep
    if g.get("type") != "episode" and (not g.get("title") or not g.get("year")):
        # WARNING: "Arrival (2016)\\movie.mkv"
        par = dict(guessit(parent_name))
        # WARNING: owner 2026-12-22 ("its searching all young guns movies inside the young guns movies folder as young guns movies, instead of young guns and young guns II like it says for the file names"): a file with a title of its own keeps it; the folder's title is taken only for a file with no name of its own (movie.mkv, title_t00.mkv), the folder's year only when the folder names the same film, and a range of years (1988-1990) is a collection's, never one film's.
        if par.get("type") != "episode" and par.get("title") and isinstance(par.get("year"), int):
            if not g.get("title") or _NO_NAME_OF_ITS_OWN.match(str(g.get("title")).strip()):
                g["title"], g["year"] = par["title"], par["year"]
            elif _same_film_name(g.get("title"), par.get("title")):
                g["year"] = par["year"]
    eps = g.get("episode"); eps = eps if isinstance(eps, list) else ([eps] if eps is not None else [])
    season = g.get("season"); season = season[0] if isinstance(season, list) else season
    kind = "episode" if g.get("type") == "episode" and season is not None and eps else "movie"
    title = str(g.get("title") or "").strip()
    if title:
        from tools.name_tags import strip_release
        # WARNING: anything guessit left in (IMAX, DV…)
        title = strip_release(title)
    if not title: return None
    # WARNING: a sequel called "Part 2", or half of a film:
    part = g.get("part") if kind == "movie" else None
    base_title = title
    # WARNING: "Dune Part 2"; tidy.video checks which it is
    if part: title = f"{title} Part {part}"
    # WARNING: "Kill Bill Vol. 1"
    if kind == "movie" and g.get("volume"): title = f"{title} Vol. {g['volume']}"
    # WARNING: the lookup decides (tidy.video); CD1/Disc 2: a half
    split = g.get("cd") or g.get("disc") if kind == "movie" else None
    m = re.search(r"(?i)[ ._-](?:disc|disk|cd|dvd)[ ._-]?(\d)\b", name) if kind == "movie" and not split else None
    if m: split = int(m.group(1)); title = re.sub(r"(?i)[ ._-](?:disc|disk|cd|dvd)[ ._-]?\d\b.*$", "", title).strip(" -")
    if kind == "episode" and g.get("country") is not None: title += f" {getattr(g['country'], 'alpha2', g['country'])}"
    return {"kind": kind, "title": title, "year": g.get("year"), "season": season, "episodes": eps,
            "quality": str(g.get("screen_size") or ""), "source": str(g.get("source") or ""),
            "part": part, "split": split, "base_title": base_title,
            "segment": segment if kind == "episode" else None,
            "ep_title_hint": str(g.get("episode_title") or "") if kind == "episode" and segment else ""}

QUALITY = re.compile(r"(2160p|1080p|720p|576p|480p)", re.I)

_SEGMENT = re.compile(r"(?i)(s\d{1,2}[ ._-]?e\d{1,3}|\b\d{1,2}x\d{1,3}|(?<![\d])\d{3}(?![\d])|\bep(?:isode)?[ ._-]?\d{1,3}|\be\d{1,3}|"
                      # WARNING: … and Invader_Zim_02A_
                      r"(?<=[ ._-])\d{2}(?=[ab][ ._-]))([ab])(?![a-z0-9])")

def split_segment(name):
    """(name without the half-episode letter, 1 or 2): 'Rugrats S01E01A …' / '1x01b' / '101a' / 'Episode 1a'. (name, None) if none"""
    m = _SEGMENT.search(name)
    if not m: return name, None
    return name[:m.start()] + m.group(1) + name[m.end():], "ab".index(m.group(2).lower()) + 1

_SEASONISH = re.compile(r"^(?:season|series|s|staffel|saison|temporada|disc|disk|dvd|cd|part|vol(?:ume)?|episodes?|extras?|specials?)[\s._-]*\d*$", re.I)

def show_folder(path):
    """the show's own folder name for a file inside it: Dragon Ball\\Season 2\\x.mkv -> "Dragon Ball" (a "Season 2", "Disc 1"
    or "Episodes" folder is skipped, and so is a "Show Season 2" folder's season part)"""
    d = os.path.dirname(os.path.normpath(path))
    for _ in range(3):
        n = os.path.basename(d)
        if not n: return ""
        if _SEASONISH.match(n.strip()): d = os.path.dirname(d); continue
        # WARNING: "Avatar Season 1" -> "Avatar"
        n = re.sub(r"[\s._-]+(?:season|series)[\s._-]*\d+.*$", "", n, flags=re.I)
        n = re.sub(r"(?i)[\s._-]*[(\[]?\b(?:the\s+)?(?:complete|full|whole|entire)?[\s._-]*(?:series|collection|show|anthology|box[\s._-]*set)?"
                   r"[\s._-]*(?:complete|collection|box[\s._-]*set|all[\s._-]+episodes|episodes)\b[)\]]?.*$", "", n).strip() or n
                                                                                     # WARNING: "Pokemon Complete" -> "Pokemon"
        from tools.name_tags import strip_release
        return strip_release(re.sub(r"[._]", " ", n)).strip(" -")
    return ""

_straight = {}
def counts_straight(path):
    """does this file's folder number its episodes straight through (001 … 276), rather than season and episode (101 = 1x01)?
    Yes when a number is written with a leading zero (001, 097) or the numbers run past a hundred (… 98, 99, 100, 101 …)."""
    folder = os.path.dirname(path)
    try: stamp = os.stat(folder).st_mtime
    except OSError as _caught:
        logs.failed("media.counts_straight: stamp = os.stat(folder).st_mtime", _caught)
        return False
    hit = _straight.get(folder)
    if hit and hit[0] == stamp: return hit[1]
    nums, padded = set(), False
    try: names = [os.path.splitext(n)[0] for n in os.listdir(folder)]
    except OSError as _caught:
        logs.failed("media.counts_straight: names = [os.path.splitext(n)[0] for n in os.listdir(folder)]", _caught)
        names = []
    try:
        from tools import in_place as _IP
        # WARNING: "Season 2": a 201, 208 or 0216 in it is season 2, not episode 201
        fs = _IP.season_of(os.path.basename(folder))
    except Exception as _failed: logs.failed("media.counts_straight", _failed); fs = None
    for n in names:
        # WARNING: these say their season themselves
        if re.search(r"(?i)\bs\d{1,2}[ ._-]?e\d|\b\d{1,2}x\d{2}", n): continue
        n = re.sub(r"(?i)\b(?:19|20)\d{2}\b|\b\d{3,4}p\b|[xh]\.?26[45]|\b(?:480|576|720|1080|2160)\b", " ", n)
        for m in re.finditer(r"(?<![\d])(\d{2,4})(?![\d])", n):
            # WARNING: 201 / 0216 in the Season 2 folder: season 2's own numbers
            if fs and re.fullmatch(r"0?%d\d{2}" % fs, m.group(1)): continue
            nums.add(int(m.group(1))); padded = padded or (m.group(1).startswith("0") and len(m.group(1)) >= 3)
    run = any(h in nums and h - 1 in nums and h - 2 in nums for h in range(100, max(nums or {0}) + 1, 100))
    out = padded or run
    _straight[folder] = (stamp, out)
    return out

def _episode_by_number(name, path, g):
    """episodes that only have a number (or are the pilot), named after the folder they're in:
         Avatar\\101.mkv                         -> Avatar, season 1 episode 1 (checked against the show later)
         Dragon Ball\\Episode 97 Final Match.mkv -> Dragon Ball, episode 97 counted from the start (absolute)
         Dragon Ball\\Dragon Ball 097.avi         -> the same
         The Office\\Pilot.mkv                   -> The Office S01E00 (a pilot without a number)"""
    stem = os.path.splitext(name)[0]
    show = show_folder(path)
    title = str(g.get("title") or "").strip()
    eps = g.get("episode"); eps = eps if isinstance(eps, list) else ([eps] if eps is not None else [])
    season = g.get("season"); season = season[0] if isinstance(season, list) else season
    q = str(g.get("screen_size") or "")
    if not eps and re.search(r"(?:^|[\s._-])pilot(?:$|[\s._-])", stem, re.I):
        who = re.split(r"[\s._]+-[\s._]+|[\s._-]+pilot", stem, flags=re.I)[0].strip(" ._-")
        who = who if who and who.lower() != "pilot" else show
        if who: return {"kind": "episode", "title": who, "year": g.get("year"), "season": 1, "episodes": [0], "quality": q, "source": "",
                        "ep_title_hint": "Pilot"}
        return None
    if g.get("type") != "episode" or not eps: return None
    try:
        from tools import in_place as _IP
        fs = _IP.season_of(os.path.basename(os.path.dirname(path)))
    except Exception as _failed: logs.failed("media._episode_by_number", _failed); fs = None
    if fs and not re.search(r"(?i)\bs\d{1,2}[ ._-]?e\d|\b\d{1,2}x\d{2}|season[ ._-]*\d", stem):
        # WARNING: "Show 0216" in Season 2: episode 16
        z = re.search(r"(?<![\d])0%d(\d{2})(?![\d])" % fs, stem)
        if z and int(z.group(1)):
            return {"kind": "episode", "title": title or show, "year": g.get("year"), "season": fs, "episodes": [int(z.group(1))], "quality": q,
                    "source": "", "ep_title_hint": str(g.get("episode_title") or "")}
    said_season = re.search(r"(?i)\bs\d{1,2}[ ._-]?e\d|\b\d{1,2}x\d{2}|season[ ._-]*\d", stem)
    # WARNING: a real special (S00E01): read as usual
    if season == 0 and said_season: return None
    if season not in (None, 0):
        num = None if said_season else re.search(r"(?<![\d])(\d)(\d{2})(?![\d])", stem)
        # WARNING: "1000" too
        if not said_season and counts_straight(path):
            num = next((m for m in re.finditer(r"(?<![\d])(\d{3,4})(?![\d])", stem)
                        if not re.fullmatch(r"(?:19|20)\d{2}|480|576|720|1080|2160", m.group(1))), None) or num
        # WARNING: "Pokemon - 101" among 001 … 276:
        if num and counts_straight(path):
            # WARNING: episode 101, not 1x01
            return {"kind": "absolute", "title": title or show, "year": g.get("year"), "season": None,
                    "episodes": [int(num.group(0))], "quality": q, "source": "", "ep_title_hint": str(g.get("episode_title") or "")}
        # WARNING: "101" / "Show - 153": 1x01, or number 153?
        if num and int(num.group(1)) == season and int(num.group(2)) == eps[0]:
            return {"kind": "episode", "title": title or show, "year": g.get("year"), "season": season, "episodes": eps, "quality": q,
                    "source": "", "absolute_guess": int(num.group(0)), "ep_title_hint": str(g.get("episode_title") or "")}
        return None
    # WARNING: no season: counted from the first episode
    looks_like_show = title and show and (title.lower() == show.lower() or show.lower().startswith(title.lower()) or len(title) <= 3)
    who = show if (not title or looks_like_show or g.get("episode_title") is None and show) else title
    if not who: return None
    ep_title = g.get("episode_title") or (title if title and not looks_like_show and who == show else "")
    return {"kind": "absolute", "title": who, "year": g.get("year"), "season": None, "episodes": eps, "quality": q, "source": "",
            "ep_title_hint": str(ep_title or "")}

def _parse_simple(name, parent_name, path=None):
    """a fallback when guessit isn't installed: SxxEyy / 1x02 episodes, 'Title (Year)' movies, and the number-only episodes
    ("Episode 97", "101", "Show - 153", "Pilot") the same way as with guessit"""
    q = QUALITY.search(name); q = q.group(1).lower() if q else ""
    m = re.search(r"^(.*?)[ ._-]+s(\d{1,2})[ ._-]?e(\d{1,3})", name, re.I) or re.search(r"^(.*?)[ ._-]+(\d{1,2})x(\d{2,3})", name, re.I)
    if m: return {"kind": "episode", "title": re.sub(r"[._]", " ", m.group(1)).strip(" -"), "year": None, "season": int(m.group(2)),
                  "episodes": [int(m.group(3))], "quality": q, "source": ""}
    for text in (os.path.splitext(name)[0], parent_name):
        y = re.search(r"^(.*?)[ ._(\[]+((?:19|20)\d{2})(?:[ ._)\]]|$)", text)
        if y: return {"kind": "movie", "title": re.sub(r"[._]", " ", y.group(1)).strip(" -"), "year": int(y.group(2)), "season": None,
                      "episodes": [], "quality": q, "source": ""}
    if path:
        stem = os.path.splitext(name)[0]
        n = (re.search(r"(?i)(?:^|[\s._-])(?:episode|ep)[\s._-]*(\d{1,4})(?!\d)", stem) or re.match(r"^(\d{2,4})(?!\d)", stem)
             or re.search(r"[\s._-](\d{2,4})(?:[\s._-]|$)", stem))
        if n:
            title = re.sub(r"[._]", " ", stem[:n.start()]).strip(" -")
            rest = re.sub(r"[._]", " ", stem[n.end():]).strip(" -")
            num = int(n.group(1)); g = {"type": "episode", "episode": num, "title": title or None, "episode_title": rest or None}
            if num >= 100 and re.match(r"^\d{3,4}$", n.group(1)) and not re.search(r"(?i)episode|ep", stem[:n.end()]):
                # WARNING: "101" reads as 1x01, checked against the show
                g.update(season=num // 100, episode=num % 100)
            for k, v in (("episode", g["episode"]),): g[k] = v
            return _episode_by_number(name, path, g)
        # WARNING: a pilot
        return _episode_by_number(name, path, {})
    return None

# WARNING: ---------------------------------------------------------------- looking titles up
def show_info(title, year=None):
    """a TV show from TVmaze (cached a week): name, genres, status, episodes [(season, number, title, airdate)], next episode"""
    key = f"tv:{title.lower()}|{year or ''}"
    hit = cache().get(key)
    if hit and time.time() - hit.get("_at", 0) < 7 * 86400: return hit.get("show")
    q = urllib.parse.quote(f"{title} {year}" if year else title)
    data = web_json(f"{TVMAZE}/singlesearch/shows?q={q}&embed[]=episodes&embed[]=nextepisode")
    show = None
    if data:
        emb = data.get("_embedded") or {}
        nxt = emb.get("nextepisode")
        show = {"id": data["id"], "name": data["name"], "genres": data.get("genres") or [], "status": data.get("status"),
                "premiered": data.get("premiered"), "ended": data.get("ended"), "url": data.get("url"),
                "episodes": [[e.get("season"), e.get("number"), e.get("name"), e.get("airdate")] for e in emb.get("episodes") or []
                             if e.get("number") is not None],
                "next": [nxt.get("season"), nxt.get("number"), nxt.get("name"), nxt.get("airdate")] if nxt else None}
    cache()[key] = {"_at": time.time(), "show": show}; save_cache()
    return show

def _tmdb(path):
    key = C.env("TMDB_API_KEY")
    if not key: return None
    # WARNING: a read access token
    if len(key) > 60: return web_json(f"{TMDB}{path}", {"Authorization": f"Bearer {key}"})
    # WARNING: a v3 API key
    return web_json(f"{TMDB}{path}{'&' if '?' in path else '?'}api_key={urllib.parse.quote(key)}")

def tmdb_genres():
    hit = cache().get("tmdb:genres")
    if hit: return {int(k): v for k, v in hit.items()}
    data = _tmdb("/genre/movie/list?language=en-US") or {}
    g = {x["id"]: x["name"] for x in data.get("genres", [])}
    if g: cache()["tmdb:genres"] = g; save_cache()
    return g

def movie_info(title, year=None):
    """a movie from TMDB (cached): title, year, genres, id. None when there's no key or no match."""
    key = f"movie:{title.lower()}|{year or ''}"
    if key in cache(): return cache()[key]
    if not C.env("TMDB_API_KEY"): return None
    q = f"/search/movie?query={urllib.parse.quote(title)}" + (f"&year={year}" if year else "")
    res = (_tmdb(q) or {}).get("results") or []
    if not res and year: res = (_tmdb(f"/search/movie?query={urllib.parse.quote(title)}") or {}).get("results") or []
    info = None
    if res:
        m = res[0]; names = tmdb_genres()
        info = {"id": m["id"], "title": m.get("title") or title, "year": int((m.get("release_date") or "0")[:4] or 0) or year,
                "genres": [names.get(i, "") for i in m.get("genre_ids") or [] if names.get(i)]}
    cache()[key] = info; save_cache()
    return info


def ep_code(season, eps):
    return f"S{season:02d}" + "-".join(f"E{e:02d}" for e in eps) if len(eps) <= 2 else f"S{season:02d}E{eps[0]:02d}-E{eps[-1]:02d}"

# WARNING: ---------------------------------------------------------------- sorting into folders


# WARNING: ---------------------------------------------------------------- the library report
def ranges(nums):
    nums = sorted(nums); out, start = [], None
    for i, n in enumerate(nums):
        if start is None: start = n
        if i == len(nums) - 1 or nums[i + 1] != n + 1:
            out.append(f"E{start:02d}" if start == n else f"E{start:02d}–E{n:02d}"); start = None
    return ", ".join(out)

def RES(q):
    m = re.match(r"(\d+)", q or ""); return int(m.group(1)) if m else 0


# WARNING: ---------------------------------------------------------------- subtitle names (Plex / Jellyfin / Kodi: Movie (2001).en.forced.srt)
LANGS = {"en": "english eng en", "es": "spanish español espanol spa es esp castellano latino", "fr": "french français francais fre fra fr",
         "de": "german deutsch ger deu de", "it": "italian italiano ita it", "pt": "portuguese português portugues por pt brazilian ptbr pt-br",
         "ja": "japanese jpn ja jp", "zh": "chinese chi zho zh chs cht mandarin cantonese", "ko": "korean kor ko",
         "ru": "russian rus ru", "nl": "dutch nederlands dut nld nl", "sv": "swedish svenska swe sv", "no": "norwegian norsk nor nob no",
         "da": "danish dansk dan da", "fi": "finnish suomi fin fi", "pl": "polish polski pol pl", "ar": "arabic ara ar",
         "hi": "hindi hin", "tr": "turkish türkçe tur tr", "el": "greek gre ell el", "he": "hebrew heb he", "cs": "czech cze ces cs",
         "hu": "hungarian hun hu", "ro": "romanian rum ron ro", "uk": "ukrainian ukr uk", "vi": "vietnamese vie vi", "th": "thai tha th",
         "id": "indonesian ind id", "ms": "malay may msa ms"}
_WORD_LANG = {w: code for code, words in LANGS.items() for w in words.split()}

