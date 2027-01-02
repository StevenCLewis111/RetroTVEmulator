"""
tidy.py: the whole media job in one go, used by the Organize page. It needs no AI: names come from the files and from lookups.

    1. scan a folder for videos and music
    2. find out what each one is: the file name (Show.S01E05.DVDrip.mkv, Pokemon S01M01.avi, Movie (2016).mp4,
       01 - Artist - Song [320kbps].flac), the music file's own tags, and lookups online (TVmaze, Wikidata, MusicBrainz;
       TMDB too if you've added a key)
    3. plan short, clean names and folders:
         TV Shows\\<Genre>\\<Show>\\Season 01\\<Show> - S01E05 - <Episode title>.mp4
         TV Shows\\<Genre>\\<Show>\\Season 01\\<Show> - S01M01.mp4          (a show's movie, after that season's episodes)
         Movies\\<Genre>\\<Title (Year)>\\<Title (Year)>.mp4
         Music\\<Genre>\\<Artist>\\<Artist> - <Song>.mp3
    4. after you press Do it: move and rename, convert to mp4 / mp3, check each new file plays the whole length,
       and only then send the original to the Recycle Bin (nothing is deleted for good)
    5. a report: missing episodes and seasons, a show's movies, other movies in the same series, what wasn't recognised

    p = plan(folder, opts, progress)      opts: see OPTIONS
    run(p, job)                           does it (inside a background job)
"""
import os, time, re, json, shutil
import config as C, logs
from tools.safe_paths import resolve, NotAllowed
from tools import media as M, in_place as IP, organize as O, lookup as L, retro_tv as RT
# WARNING: owner 2026-12-27: what a file's own name says is read by name_reader, the TV app's reader too.
import name_reader

log = logs.get(__name__)
MUSIC = {".mp3", ".flac", ".m4a", ".wav", ".ogg", ".opus", ".wma", ".aac", ".aiff", ".aif", ".ape", ".alac", ".wv", ".mka"}
OPTIONS = {"videos": True, "music": True, "genres": True, "video_to_mp4": True, "music_to_mp3": True, "recycle": True,
           # WARNING: convert only what the Retro TV Emulator can't play (retro_tv.py)
           "only_unplayable": True,
           "keep_quality": False, "library": "",
           # WARNING: 720 etc.: videos bigger than this are made this size (never bigger)
           "height": None,
           # WARNING: off | unplayable | bigger | smaller | all ("" = the old switches decide)
           "convert_which": "",
           # WARNING: extra copies of the same episode or film: the best is kept, the rest
           "duplicates": True,
           # WARNING: after a checked conversion: delete the original, or move it to the delete folder
           "delete_to": "", "originals": "delete",
           # WARNING: the Clean up step: {"images","captions","metadata","text"} each True/False (None: off)
           "cleanup": None,
           # WARNING: the Rename and Sort steps: True/False from the Organize tab; None = the settings decide
           "rename": None, "sort": None,
           # WARNING: None = the settings decide
           "sort_movies": None, "sort_tv": None, "sort_music_genre": None, "movie_folders": None,
           # WARNING: what the Convert step makes
           "video_to": "mp4", "music_to": "mp3",
           # WARNING: in_place: shows stay where they live, names made tidy around them
           "layout": "in_place"}
                                                          # WARNING: (tools/in_place.py); sorted: into TV Shows\… and Movies\…                               #   go to the delete folder                               # originals go to this folder instead of the Recycle Bin
# WARNING: the show's name before a show's movie tag; the tag itself is read by name_reader.read.
SERIES_MOVIE = re.compile(r"^(.*?)[ ._-]+S\d{1,2}[ ._-]?(?:E\d{1,3}[ ._-]?)?M\d{1,3}(?![0-9])", re.I)
JUNKWORDS = re.compile(r"[\[(](?:official\s*(?:music\s*)?video|official\s*audio|lyrics?(?:\s*video)?|audio|hd|hq|4k|\d{3}\s*kbps|"
                       r"explicit|clean|visualizer|remaster(?:ed)?(?:\s*\d{4})?|\d{4}\s*remaster(?:ed)?)[\])]", re.I)

def opts_of(o): return dict(OPTIONS, **(o or {}))

# WARNING: ---------------------------------------------------------------- hands off: what must never be renamed or moved
def _np(p): return os.path.normcase(os.path.normpath(p))

def _on(o, key, setting, default):
    v = (o or {}).get(key)
    return bool(C.get(setting, default) if v is None else v)

def kept_by_you(path):
    """True when you told the Organizer to leave this file (or the folder it's in) alone"""
    p = _np(path)
    if any(_np(k) == p for k in (C.get("media.keep_names") or []) if k): return True
    for d in (C.get("media.leave_alone") or []):
        n = _np(d) if d else ""
        if n and (p == n or p.startswith(n + os.sep)): return True
    return False


def _tmdb_rating(tm):
    """TMDB's US certification for a film ('PG-13'), remembered"""
    if not tm or not tm.get("id"): return None
    key = f"tmdb:cert:{tm['id']}"
    if key in M.cache(): return M.cache()[key]
    d = M._tmdb(f"/movie/{tm['id']}/release_dates") or {}
    cert = None
    for r in d.get("results") or []:
        if r.get("iso_3166_1") == "US":
            cert = next((L._rating_from(x.get("certification")) for x in r.get("release_dates") or [] if L._rating_from(x.get("certification"))), None)
    M.cache()[key] = cert; M.save_cache()
    return cert

def _rating_of(info):
    """'PG-13' / 'R' / … for a movie (TMDB's US certification, else Wikidata's), or None when nobody says"""
    try:
        tm = M.movie_info(info["name"], info.get("year"))
        r = _tmdb_rating(tm) if tm else None
        return r or (L.film_facts(info["name"], info.get("year")) or {}).get("rating")
    except Exception as e:
        log.info("rating of %r: not found (%s)", info.get("name"), e); return None

def _movie_dirs(mode, info):
    """the folders between Movies and the movie: none, its genre, its rating, or its year"""
    if mode == "genre": return [M.clean(info.get("genre") or "Unsorted")]
    if mode == "rating": return [M.clean(info.get("rating") or "Unrated")]
    if mode == "year": return [str(info["year"]) if info.get("year") else "Unknown year"]
    return []

def _movie_tags(info):
    """' [Drama] [PG-13]' for the Rename step's genre and rating choices (each only when it was asked for and is known)"""
    t = ""
    if C.get("media.movie_genre_in_name", False) and info.get("genre"): t += f" [{M.clean(info['genre'])}]"
    if C.get("media.movie_rating_in_name", False) and info.get("rating"): t += f" [{info['rating']}]"
    return t

def _song_name(s, artist, album, title, layout):
    """the file name (no extension): 'Artist - Song' or 'Artist - Album - Song' (Rename step: Music)"""
    # WARNING: owner 2026-12-14 ("the song options are only two and lose the number. artist - song or artist - album - song"): no track number, and no name of the song alone.
    if C.get("media.music_name") == "artist_album_song" and album != "Singles": return f"{artist} - {album} - {title}"
    return f"{artist} - {title}"

def _kept_item(path, ext, o, kind="movie"):
    """a file that keeps its name: only converted (and the original replaced) when you asked for conversion"""
    conv, shrink = convert_choice(path, ext, o)
    return {"src": path, "kind": kind, "dest": path, "final": (os.path.splitext(path)[0] + "." + conv) if conv else path,
            "convert": conv, "label": os.path.basename(path), "height": shrink, "kept": True}

# WARNING: ---------------------------------------------------------------- what is this video?
def _show(title, year=None):
    """TVmaze's show (from the cache when it has it), or None when it can't be reached: the file is then named from its own name and folder."""
    # WARNING: while TVmaze was down, every lookup that failed left the file with no suggestion at all.
    try: return M.show_info(title, year)
    except Exception as e:
        log.info("show lookup for %r didn't work (%s): named from the file and its folder", title, e); return None

def in_movies(path):
    """True when the file sits inside a movie folder (Movies, Films, 'The Jungle Book Movies' …)"""
    parts = [x.lower() for x in os.path.normpath(os.path.dirname(path)).replace("\\", "/").split("/") if x]
    return any(x in ("movie", "movies", "film", "films") or x.endswith(" movies") or x.endswith(" films") for x in parts)

def _title_is_episode_title(path, p):
    """an episode known only by its number ("104 - Title Four.avi", "E07 - Seven.mkv") in its show's folder: the words in the name are the
    episode's title, and the show is the folder's. A name that already carries the show ("Show - 04 - Four") is left as it is."""
    try:
        d = os.path.dirname(os.path.normpath(path))
        for _ in range(3):
            if not M._SEASONISH.match(os.path.basename(d).strip()): break
            d = os.path.dirname(d)
        folder = M.show_folder(path)
        if not folder or IP.is_category(d) or IP._like(folder, p["title"]) or IP._like(p["title"], folder): return p
        # WARNING: the name carries the show's name
        if IP._norm(folder) in IP._norm(os.path.splitext(os.path.basename(path))[0]): return p
        return dict(p, title=folder, ep_title_hint=p.get("ep_title_hint") or p["title"])
    except Exception as _failed: logs.failed("tidy._title_is_episode_title", _failed); return p

def video(path):
    """dict(kind=episode|seriesmovie|movie, name, year, season, episodes, ep_title, genre, show, related, quality) or None"""
    base = os.path.splitext(os.path.basename(path))[0]
    # WARNING: owner 2026-12-27 ("Create one that feeds both locations properly so they get the same answers"): a show's movie tag is read by name_reader, as the TV app reads it: S04M01, and S01E11M01 (it plays after episode 11), which this read as a film called "... S01E11M01" before.
    said = name_reader.read(base.replace("_", " "))
    m = SERIES_MOVIE.match(base.replace("_", " ")) if said["kind"] == "seriesmovie" and said["season"] is not None else None
    if m:
        p = {"kind": "seriesmovie", "title": re.sub(r"[._]", " ", m.group(1)).strip(" -"), "year": None, "season": said["season"],
             "episodes": [said["movie"]], "after": said["after"] or None,
             "quality": (M.QUALITY.search(base).group(1).lower() if M.QUALITY.search(base) else "")}
    else:
        p = M.parse(path)
        if not p: return None
        # WARNING: "02 Iron Man 2": the folder's number isn't the title
        if p["kind"] == "movie": p = dict(p, title=re.sub(r"^0\d[\s.]+(?=[^\d\s])", "", p["title"]))
        if p["kind"] == "episode" and not re.search(r"(?i)(?<![a-z0-9])s\d{1,2}[ ._-]?e\d|(?<!\d)\d{1,2}x\d{2}", base):
            # WARNING: "104 - Title Four": numbered only, so "Title Four" isn't the show
            p = _title_is_episode_title(path, p)
    # WARNING: a name you typed for it before
    mine = str((C.get("media.my_names") or {}).get(str(p.get("title") or "").lower()) or "").strip(" -_.:")
    if mine: p = dict(p, title=mine, yours=True)
    # WARNING: only a number: the show's own seasons decide
    if p["kind"] == "absolute" or p.get("absolute_guess"):
        s = _show(p["title"], p["year"])
        p = dict(p, kind="episode")
        if s:
            # WARNING: season 0 = specials: left out
            order = sorted([e for e in s["episodes"] if e[0] and e[1]], key=lambda e: (e[0], e[1]))
            have = {(e[0], e[1]) for e in order}
            # WARNING: "101" really is 1x01
            if p.get("absolute_guess") and (p["season"], p["episodes"][0]) in have: pass
            else:
                n = p["absolute_guess"] if p.get("absolute_guess") else p["episodes"][0]
                if 1 <= n <= len(order): p["season"], p["episodes"] = order[n - 1][0], [order[n - 1][1]] + \
                    [order[min(len(order), n - 1 + k)][1] for k in range(1, len(p["episodes"])) if n - 1 + k < len(order)]
                elif p["season"] is None: return None
        # WARNING: unknown show: one long season, numbered as found
        elif p["season"] is None: p["season"] = 1
    if p["kind"] in ("episode", "seriesmovie"):
        s = _show(p["title"], p["year"])
        # WARNING: "aarm_101": the file's own name is too short to say
        if not s:
            folder = M.show_folder(path)
            if folder and folder.lower() != p["title"].lower():
                s = _show(folder)
                if s: p = dict(p, title=folder)
        if s:
            ep = ""
            if p["kind"] == "episode" and len(p["episodes"]) == 1:
                ep = next((e[2] for e in s["episodes"] if e[0] == p["season"] and e[1] == p["episodes"][0]), "") or ""
            # WARNING: a half's own title wins
            ep = (p.get("ep_title_hint") if p.get("segment") else "") or ep or p.get("ep_title_hint") or ""
            return dict(p, name=p["title"] if p.get("yours") else s["name"], genre=M.nice_genre(s["genres"]), show=s, ep_title=ep, related=[])
        w = L.series(p["title"])
        # WARNING: a film in a Movies folder that only looks like an episode: never made a season
        if not w and in_movies(path): return None
        name = (w or {}).get("name") or (p["title"].title() if p["title"].islower() else p["title"])
        return dict(p, name=name, genre=M.nice_genre((w or {}).get("genres")), show=None, ep_title=p.get("ep_title_hint") or "", related=[], unknown=not w)
    # WARNING: "Part 2": a sequel with that title, or half of the film?
    if p.get("part"):
        b, n = p.get("base_title") or p["title"], p["part"]
        for t2 in (f"{b} Part {n}", f"{b} Part {ROMAN.get(n, n)}", f"{b}: Part {n}", f"{b} Part {WORDS.get(n, n)}"):
            if M.movie_info(t2, p["year"]) or L.film(t2, p["year"]): p = dict(p, title=t2); break
        # WARNING: no film by that name: the film comes in parts
        else: p = dict(p, title=b, split=n)
    # WARNING: TMDB, if there's a key
    t = M.movie_info(p["title"], p["year"])
    # WARNING: Wikidata: genres and the rest of its series
    w = L.film(p["title"], p["year"])
    if not t and not w:
        # WARNING: the folder may say what the file doesn't
        folder = M.show_folder(path)
        if folder and folder.lower() != p["title"].lower():
            fy = re.search(r"\b(19|20)\d{2}\b", os.path.basename(os.path.dirname(path)))
            t = M.movie_info(folder, p["year"]); w = L.film(folder, p["year"] or (int(fy.group(0)) if fy else None))
            if t or w: p = dict(p, title=folder)
    # WARNING: no key, no net: the offline title list still knows it
    if not t and not w:
        w = _indexed_film(p["title"], p["year"])
        if not w:
            folder = M.show_folder(path)
            if folder and folder.lower() != p["title"].lower():
                w = _indexed_film(folder, p["year"])
                if w: p = dict(p, title=folder)
    # WARNING: not a movie anyone knows: a home video
    if not t and not w: return None
    genres = (t or {}).get("genres") or (w or {}).get("genres")
    return dict(p, name=p["title"] if p.get("yours") else (t["title"] if t else w["name"]), year=(t or {}).get("year") or (w or {}).get("year") or p["year"],
                genre=M.nice_genre(genres), show=None, ep_title="", related=(w or {}).get("related") or [], series=(w or {}).get("series"))

def _indexed_film(title, year):
    """the offline title list (IMDb) as a last word on a film: only when it is sure, never a guess"""
    try:
        from tools import title_index as TI
        how, top = TI.decide(TI.match(title, year, kind="movie"), year)
        # WARNING: "Iron Man 1": the first film is just "Iron Man"
        if how != "sure":
            m = re.match(r"^(.+?)\s+(?:1|i)$", title, re.I)
            if m: how, top = TI.decide(TI.match(m.group(1), year, kind="movie"), year)
        if how == "sure" and top.get("kind") == "movie":
            related, series = [], None
            base = top["title"]
            # WARNING: the first film: are "<name> 2", "<name> 3" there too?
            if not re.search(r"\s(?:\d+|[ivx]+)$", base, re.I):
                subs = [c for c in TI.starting(base, kind="movie") if re.match(r"^(?:[2-9]|1\d)$", c["rest"])]
                if subs: series, related = base, [(top["title"], top.get("year"))] + [(c["title"], c.get("year")) for c in sorted(subs, key=lambda c: c["rest"])]
            else:
                m = re.match(r"^(.+?)\s+(?:\d+|[ivx]+)$", base, re.I)
                first = TI.decide(TI.match(m.group(1), None, kind="movie"))[1] if m else None
                if isinstance(first, dict):
                    subs = [c for c in TI.starting(first["title"], kind="movie") if re.match(r"^(?:[2-9]|1\d)$", c["rest"])]
                    if subs: series, related = first["title"], [(first["title"], first.get("year"))] + [(c["title"], c.get("year")) for c in sorted(subs, key=lambda c: c["rest"])]
            return {"name": top["title"], "year": top.get("year"), "genres": top.get("genres") or [], "related": related, "series": series}
    except Exception as _failed: logs.failed("tidy._indexed_film", _failed)
    return None

# WARNING: ---------------------------------------------------------------- what is this song?
def _tags(path):
    """the song's own tags (artist, title, album, genre): mutagen first, FFmpeg for anything it can't read (wav, wma…)"""
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
        if f and f.tags:
            g = lambda k: (f.tags.get(k) or [""])[0].strip()
            t = {"artist": g("albumartist") or g("artist"), "title": g("title"), "album": g("album"), "genre": g("genre"),
                 "track": g("tracknumber")}
            if t["title"]: return t
    except Exception as _failed: logs.failed("tidy._tags", _failed)
    try:
        import subprocess
        from tools import convert as V
        # WARNING: owner 2026-12-11 ("it stalled out trying to scan the files"): every read has the Organizer's time limit (convert._probe_timeout); owner 2026-12-27 (audit): this one had none.
        r = subprocess.run([V.ffmpeg(), "-hide_banner", "-i", path], capture_output=True, text=True, errors="replace", creationflags=V.NO_WINDOW,
                           timeout=V._probe_timeout())
        if "Input #0" not in (r.stderr or ""):
            _said = [line.strip() for line in (r.stderr or "").splitlines() if line.strip()]
            log.warning("ffmpeg could not read the tags of %s: exit %s, %s", path, r.returncode, _said[-1][:200] if _said else "no error text")
        meta = {}
        for line in r.stderr.splitlines():
            m = re.match(r"\s{4}(\w+)\s*:\s*(.+)$", line)
            if m: meta.setdefault(m.group(1).lower(), m.group(2).strip())
        return {"artist": meta.get("album_artist") or meta.get("artist", ""), "title": meta.get("title", ""), "album": meta.get("album", ""), "genre": meta.get("genre", "")}
    except Exception as _failed: logs.failed("tidy._tags", _failed); return {}

def _from_name(path):
    """'01 - Artist - Song (Official Video) [320kbps]' -> (artist, song); the folder names help when the file name is just a song"""
    base = os.path.splitext(os.path.basename(path))[0].replace("_", " ")
    base = JUNKWORDS.sub("", base); base = re.sub(r"\s+", " ", base).strip(" -.")
    from tools.name_tags import strip_release
    # WARNING: 320kbps, FLAC, 24bit, (Radio Edit)…
    base = strip_release(base, kind="music")
    # WARNING: disc-track: "1-05 - "
    base = re.sub(r"^\d{1,2}\s*[-.]\s*\d{1,3}\s*[-.)]\s*(?=\D)", "", base)
    # WARNING: track numbers
    base = re.sub(r"^\d{1,3}\s*[-.)]\s*|^\d{1,3}\s+(?=\D)", "", base).strip()
    parts = [x.strip() for x in re.split(r"\s+[-–—]\s+", base) if x.strip()]
    if len(parts) >= 2: return parts[0], " - ".join(parts[1:])
    parent = os.path.basename(os.path.dirname(path)); grand = os.path.basename(os.path.dirname(os.path.dirname(path)))
    artist = grand if parent and grand and grand.lower() not in ("music", "downloads", "desktop", "documents") else ""
    return artist, base

def song(path):
    """dict(artist, title, album, genre, sure) for a music file"""
    t = _tags(path); a2, t2 = _from_name(path)
    artist, title = t.get("artist") or a2, t.get("title") or t2
    found = L.song(artist, title) if title else None
    track = _track_no(t.get("track"), path)
    out = ({"artist": found["artist"], "title": found["title"], "album": found.get("album") or t.get("album"),
            "genre": found.get("genre") or L.music_genre([t.get("genre", "")]) or "Unsorted", "sure": True} if found else
           {"artist": artist or "Unknown Artist", "title": title, "album": t.get("album"),
            "genre": L.music_genre([t.get("genre", "")]) or "Unsorted", "sure": False})
    alb = None
    # WARNING: the album's proper name and this song's number on it
    if out.get("album"):
        try: alb = L.album_details(out["artist"], out["album"])
        except Exception as _failed: logs.failed("tidy.song", _failed); alb = None
    if alb:
        out["album"] = alb["album"]
        hit = next((n for _, n, tt in alb["tracks"] if _same_song(tt, out["title"])), None)
        if hit: track = hit
        name = next((tt for _, n, tt in alb["tracks"] if _same_song(tt, out["title"])), None)
        if name: out["title"] = name
        out["cover_url"] = alb.get("cover_url")
    out["track"] = track
    return out

def _same_song(a, b):
    n = lambda x: re.sub(r"[^a-z0-9]+", "", (x or "").lower())
    return bool(n(a)) and n(a) == n(b)

def _track_no(tag, path):
    """the track number: the tag ('5' or '5/12'), else a number at the start of the file name ('05 - Song.mp3')"""
    m = re.match(r"\s*(\d{1,3})", str(tag or ""))
    if m and int(m.group(1)): return int(m.group(1))
    m = re.match(r"\s*(?:\d-)?(\d{1,3})\s*[-.)\s]", os.path.basename(path))
    return int(m.group(1)) if m and 0 < int(m.group(1)) < 200 else None

# WARNING: ---------------------------------------------------------------- a film series: which number is this one (release order)
SERIES_WORDS = re.compile(r"\s*(?:\((?:film\s+series|franchise|series|films)\)|film\s+series|franchise|trilogy|tetralogy|"
                          r"saga|collection|series|films|cinematic\s+universe)\s*$", re.I)

def _name_key(it):
    """a video that keeps its name (Rename and Sort off): what its own file name says it is, so two copies are found anyway"""
    if not it.get("kept") or it.get("kind") not in ("episode", "movie", "seriesmovie"): return None
    try: g = M.parse(it["src"])
    except Exception as _failed: logs.failed("tidy._name_key", _failed); return None
    if not g or not g.get("title"): return None
    t = re.sub(r"[^a-z0-9]+", "", g["title"].lower())
    if g["kind"] == "episode" and g.get("season") is not None and g.get("episodes"):
        return ("episode", t, int(g["season"]), tuple(int(e) for e in g["episodes"]))
    if g["kind"] == "movie": return ("movie", t, g.get("year"))
    return None

def mark_duplicates(items, progress=lambda text, pct: None, cleanup=False):
    """the same episode or film more than once: the best copy (most lines, then the biggest file) keeps the name; the others,
    and their captions, go to the delete folder. With Clean Up's Duplicates on (cleanup=True) they are Clean Up files, and
    copies that keep their names are found by their file names too. Returns notes."""
    groups, notes = {}, []
    for it in items:
        key = it.get("_key") or (_name_key(it) if cleanup else None)
        if key and it["kind"] in ("episode", "movie", "seriesmovie"): groups.setdefault(key, []).append(it)
    twice = [it["src"] for its in groups.values() if len(its) > 1 for it in its]
    if twice:
        # WARNING: owner 2026-12-11 ("it never finishes"): every copy's length and size were read one at a time with nothing shown; they are read several at once first, with how far it is.
        log.info("Scan: %d videos look like the same episode or film as another; their lengths and sizes are read", len(twice))
        # WARNING: the owner's words, 2026-12-11
        _read_sizes(twice, progress, says="checking for duplicates: ")
    # WARNING: never copies of each other: another part, half, disc
    real = {}
    # WARNING: or episode by the file's own name; two files in one
    for key, its in groups.items():
        # WARNING: folder whose names carry other numbers; or another
        if len(its) < 2: continue
        # WARNING: length (more than a tenth apart)
        for it in its:
            ln, bucket = _length(it["src"]), real.setdefault((key, _part_mark(it["src"])), [])
            same = next((b for b in bucket if (not ln or not b[0] or abs(ln - b[0]) <= 0.1 * max(ln, b[0]))
                         and not any(_other_number(it["src"], x["src"]) or _other_title(it["src"], x["src"]) for x in b[1])), None)
            if same: same[1].append(it)
            else: bucket.append([ln, [it]])
    groups = [(key, b[1]) for (key, _m), buckets in real.items() for b in buckets]
    for key, its in groups:
        if len(its) < 2: continue
        def score(it):
            try: size = os.path.getsize(it["src"])
            except OSError as _caught:
                logs.failed("tidy.score: size = os.path.getsize(it['src'])", _caught)
                size = 0
            return (_height(it["src"]), size)
        its.sort(key=score, reverse=True)
        keep = its[0]
        keep["dest"] = next((i["dest"] for i in its if isinstance(key, str) and os.path.normcase(os.path.splitext(i["dest"])[0]) == key), keep["dest"])
        if isinstance(key, str) and os.path.normcase(os.path.splitext(keep["dest"])[0]) == key and os.path.splitext(keep["dest"])[1].lower() != os.path.splitext(keep["src"])[1].lower():
            # WARNING: its own type
            keep["dest"] = os.path.splitext(keep["dest"])[0] + os.path.splitext(keep["src"])[1]
        keep["final"] = os.path.splitext(keep["dest"])[0] + "." + keep["convert"] if keep.get("convert") else keep["dest"]
        for extra in its[1:]:
            stem = os.path.splitext(extra["src"])[0].lower()
            # WARNING: its captions go with it
            for it in items:
                if it is extra or (it["kind"] == "subtitle" and it["src"].lower().startswith(stem)):
                    it.update(kind="junk", label=f"extra copy of {os.path.basename(keep['src'])}", dest=None, convert=None, height=None,
                              copy_of=keep["src"] if it is extra else None)
                    # WARNING: Clean Up's Duplicates: counted and deleted as Clean Up files
                    if cleanup: it["cleanup"] = True
            notes.append(f"duplicate: kept {os.path.basename(keep['src'])}, {os.path.basename(extra['src'])} goes to the delete folder")
    return notes

_PART_MARK = re.compile(r"(?i)(?:^|[\s._\-\[(])(?:cd|dis[ck]|dvd|part|pt)[\s._-]*(\d{1,2}|[ivx]{1,4})(?=$|[\s._\-\])])"
                        r"|(?:s\d{1,2}[\s._-]?e|\d{1,2}x|e)(\d{1,3})([ab])(?=$|[\s._\-\])])")
def _part_mark(path):
    """which part of something a file's own name says it is: "cd2", "Part II", "S01E01b" ... ("" when it says none)"""
    marks = []
    for m in _PART_MARK.finditer(os.path.splitext(os.path.basename(path))[0]):
        if m.group(1): marks.append("p" + m.group(1).lower())
        else: marks.append(f"e{int(m.group(2))}{m.group(3).lower()}")
    return ",".join(marks)

def _numbers(path):
    # WARNING: "… (2)": a copy, not a number
    n = re.sub(r"\s*[(\[]\d{1,2}[)\]]$", "", os.path.splitext(os.path.basename(path))[0])
    n = re.sub(r"(?i)\b(?:19|20)\d{2}\b|\b\d{3,4}p\b|[xh]\.?26[45]|\b(?:480|576|720|1080|2160)\b|\b[25]\.1\b|\b(?:10|8)bit\b|\bac3\b", " ", n)
    return {int(x) for x in re.findall(r"\d+", n)}

_NOT_TITLE = re.compile(r"(?i)^(?:s\d+e\d+.*|\d+x\d+|\d+|e\d+|episode|ep|part|pt|new|proper|repack|complete|web|dl|webrip|"
                        r"bluray|hdtv|dvdrip|xvid|divx|x264|x265|h264|h265|hevc|aac|ac3|\d{3,4}p|mp4|mkv|avi|the|and|of|a)$")
def _title_words(path):
    from tools import in_place as IP
    stem = os.path.splitext(os.path.basename(path))[0]
    show = {w for w in IP._norm(M.show_folder(path) or "").split()}
    return {w for w in IP._norm(stem).split() if len(w) > 2 and w not in show and not _NOT_TITLE.match(w)}

def _other_title(a, b):
    """two files in one folder with the same number but clearly other titles ('22 - The Boar Wars', '22 - …'): the two
    halves of a half-hour, not copies. ('They Boldly Go' and 'They Boldly Go NEW' are copies.)"""
    if os.path.normcase(os.path.dirname(a)) != os.path.normcase(os.path.dirname(b)): return False
    wa, wb = _title_words(a), _title_words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) < 0.5

def _halves(items):
    """two episodes that would get one name (other titles, one number): S03E22A and S03E22B, never '(2)'"""
    groups = {}
    for it in items:
        if it.get("kind") == "episode" and it.get("_key") and it.get("dest"): groups.setdefault(it["_key"], []).append(it)
    for key, its in groups.items():
        if len(its) < 2: continue
        its.sort(key=lambda i: os.path.basename(i["src"]).lower())
        for n, it in enumerate(its):
            ext = os.path.splitext(it["dest"])[1]
            stem = os.path.basename(os.path.splitext(it["dest"])[0])
            stem = re.sub(r" \(\d+\)$", "", stem)
            tag = "ABCD"[n] if RT._naming("segments", "part") == "letter" and n < 4 else f" Part {n + 1}"
            it["dest"] = os.path.join(os.path.dirname(it["dest"]), stem + tag + ext)
            if it.get("final"): it["final"] = os.path.splitext(it["dest"])[0] + os.path.splitext(it["final"])[1]

def _time_left(times, left):
    """' · about 4 min each, about 16 h left' once a few are done (from how long the last ones took)"""
    if not times or left <= 0: return ""
    recent = times[-5:]; each = sum(recent) / len(recent); rest = each * left
    each_t = f"{each / 60:.0f} min" if each >= 90 else f"{each:.0f} s"
    rest_t = (f"{rest / 3600:.0f} h" if rest >= 5400 else f"{rest / 60:.0f} min") if rest >= 60 else "under a minute"
    return f" · about {each_t} each, about {rest_t} left"

def _other_number(a, b):
    """two files in the same folder whose names carry other numbers ("Pokemon - 001", "Pokemon - 101") are other episodes"""
    if os.path.normcase(os.path.dirname(a)) != os.path.normcase(os.path.dirname(b)): return False
    na, nb = _numbers(a), _numbers(b)
    return bool(na and nb and na != nb)

# WARNING: one read per file per Scan (plan clears it)
_probed, _probed_lock = {}, __import__("threading").Lock()

# WARNING: path -> the HUB's reading of what this Scan read (saved after it)
_hub_facts = {}

# WARNING: the files too damaged to convert (convert.damaged_files), read fresh by each Scan
_damaged_known = {}

def _probe_once(path):
    """what convert.probe found in the file, read once per Scan; {} when it could not be read. A file the HUB already read is
    not read again, and what is read is kept for the HUB (retro_tv_link.save_scan_facts)."""
    with _probed_lock:
        if path in _probed: return _probed[path]
    from tools import retro_tv_link as RTL
    info = RTL.hub_known(path)
    if info is None:
        try:
            from tools import convert as V
            info = V.probe(path)
        except Exception as e: log.warning("reading %s: %s", path, e); info = {}
        text = info.pop("header_text", "")
        if text:
            try:
                import media_library
                r = media_library.parse_header(text)
                if r.ok:
                    with _probed_lock: _hub_facts[path] = r
            except Exception as e: log.debug("HUB reading of %s: %s", path, e)
    with _probed_lock: _probed[path] = info
    return info

def _save_hub_facts():
    """what this Scan read goes to the HUB, away from the Scan so it is not slower"""
    with _probed_lock:
        facts = dict(_hub_facts); _hub_facts.clear()
    if not facts: return None
    from tools import retro_tv_link as RTL
    t = __import__("threading").Thread(target=RTL.save_scan_facts, args=(facts,), name="hub-save", daemon=True)
    t.start()
    return t

def _length(path):
    return _probe_once(path).get("duration") or 0

def _height(path):
    return _probe_once(path).get("height") or 0

def _gov(name, fallback):
    try:
        import performance_governor as G
        return getattr(G, name)
    except (ImportError, AttributeError) as e:
        # WARNING: the fallbacks must match ORGANIZER_PROBE_WORKERS and ORGANIZER_SCAN_LOG_EVERY in performance_governor.py; they are used only when it cannot be read.
        log.warning("the program's settings file could not be read for %s, %s is used: %s", name, fallback, e)
        return fallback

def _read_sizes(vids, progress, says="reading the size of "):
    """the Scan's size check: every video's lines read, several at once (ORGANIZER_PROBE_WORKERS), with how far it is shown and written to the log"""
    # WARNING: owner 2026-12-11: "tried to convert files but it stalled out trying to scan the files": the sizes were read one file at a time after the lookups, with nothing shown or written while it went on, so a big folder looked stuck.
    from concurrent.futures import ThreadPoolExecutor
    every = max(1, int(_gov("ORGANIZER_SCAN_LOG_EVERY", 100)))
    done, lock, started = [0], __import__("threading").Lock(), time.time()
    def one(path):
        _probe_once(path)
        with lock:
            done[0] += 1; n = done[0]
        progress(says + os.path.basename(path), 100 * n / max(1, len(vids)))
        if n % every == 0 or n == len(vids):
            log.info("Scan: %d of %d videos' sizes read (%.0f s)", n, len(vids), time.time() - started)
    with ThreadPoolExecutor(max_workers=max(1, int(_gov("ORGANIZER_PROBE_WORKERS", 4))), thread_name_prefix="sizes") as ex:
        list(ex.map(one, vids))

def convert_which(o):
    return o.get("convert_which") or ("unplayable" if o["video_to_mp4"] and o["only_unplayable"] else "all" if o["video_to_mp4"] else
                                      "bigger" if o.get("height") else "off")

def convert_note(c):
    """why nothing is being converted, in plain words, when Convert is on and nothing came of it ('' when something converts)"""
    if not c or c["which"] == "off" or not c["videos"]: return ""
    n, other, to, H = c["videos"], c["other"], c["to"], c["height"]
    k, skipped = c["converting"], c.get("skipped", 0)
    # WARNING: something converts: still say what is being left alone, and why
    if k:
        if not skipped or c["which"] == "all": return ""
        why = {"unplayable": "Retro TV can already play them",
               "bigger": f"they are {H}p or smaller, and \"Only big ones\" only converts videos bigger than {H}p" if H else "\"Only big ones\" needs a size",
               "smaller": f"they are bigger than {H}p, and \"Only small ones\" skips those" if H else "\"Only small ones\" needs a size"}[c["which"]]
        return (f"{k} video{'s' * (k != 1)} will be converted. {skipped} more {'video isn' if skipped == 1 else 'videos aren'}'t .{to} but "
                f"{'stays' if skipped == 1 else 'stay'} as {'it is' if skipped == 1 else 'they are'} because {why}. "
                f"To turn {'it' if skipped == 1 else 'those'} into .{to} too, choose All in Convert" + (f" (bigger ones are still shrunk to {H}p)." if H else "."))
    others = f"{other} of the {n} videos aren't .{to}" if other else f"all {n} videos are already .{to}"
    if c["which"] == "unplayable":
        return (f"Nothing needs converting: Retro TV can play all {n} videos as they are ({others}). "
                f"To make the ones that aren't .{to} into .{to} anyway, choose All in Convert.")
    if c["which"] == "bigger":
        return ((f"Nothing was converted: \"Only big ones\" only shrinks videos bigger than {H}p, and none of the {n} videos is. " if H else
                 "Nothing was converted: \"Only big ones\" needs a size, and none is picked. ") +
                (f"{others}, and those are left as they are. To make them .{to}, choose All in Convert." if other else f"({others}.)"))
    if c["which"] == "smaller":
        return (f"Nothing was converted: \"Only small ones\" skips videos bigger than {H}p, and every .{to}-or-not video here is bigger. " if H else
                "Nothing was converted: \"Only small ones\" needs a size, and none is picked. ") + f"({others}.)"
    return f"Nothing needs converting: {others}" + (f" and none is bigger than {H}p." if H else ".")

def convert_choice(path, ext, o):
    """(convert to, make this many lines tall) for one video, from what you picked:
        off         nothing is converted
        unplayable  only what Retro TV can't play (avi stays avi, .vob/.divx/… become mp4)
        bigger      only videos bigger than the size you picked are made that size (and what Retro TV can't play)
        smaller     only videos the size you picked or smaller become mp4 (bigger ones are left alone)
        all         every video becomes mp4; bigger ones are made the size you picked; none is ever made bigger"""
    which = convert_which(o)
    if which == "off": return None, None
    from tools import convert as V
    if V.damaged_note(path, _damaged_known): return None, None
    # WARNING: what it becomes (Convert step: mp4 | mkv | m4v)
    to = (o.get("video_to") or "mp4").lower().lstrip(".")
    # WARNING: Retro TV can't play it at all
    must = RT.needs_converting(path)
    H = o.get("height")
    if which == "unplayable": return (to if must else None), None
    h = _height(path) if H else 0
    if which == "bigger":
        if H and h > H: return to, H
        return (to if must else None), None
    if which == "smaller":
        if H and h > H: return None, None
        return (to if (ext != "." + to or must) else None), None
    # WARNING: all
    return (to if ext != "." + to or (H and h > H) else None), (H if H and h > H else None)

ROMAN = {1: "I", 2: "II", 3: "III", 4: "IV", 5: "V", 6: "VI", 7: "VII", 8: "VIII", 9: "IX", 10: "X"}
WORDS = {1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five"}

def series_number(info):
    """(n, series name) for a film in a series of two or more, numbered by release order; (None, None) otherwise"""
    rel = info.get("related") or []
    if not info.get("series") or len(rel) < 2 or not C.get("media.number_series", True): return None, None
    me = (info.get("name") or "").lower()
    order = sorted(rel, key=lambda r: (r[1] or 9999, r[0].lower()))
    for i, (n, y) in enumerate(order, 1):
        if n.lower() == me or (info.get("year") and y == info.get("year") and _same_song(n, info.get("name"))):
            name = SERIES_WORDS.sub("", info["series"]).strip() or info["series"]
            return i, name
    return None, None

# WARNING: ---------------------------------------------------------------- the plan
def _unique(dest, taken):
    root, ext = os.path.splitext(dest); n, d = 2, dest
    while os.path.normcase(d) in taken or (os.path.exists(d)):
        d = f"{root} ({n}){ext}"; n += 1
    taken.add(os.path.normcase(d)); return d

def _companions(path, d, base, taken, claimed, root, lib, is_movie):
    """what travels with a video: its captions, .nfo and pictures that share its name (renamed to match), and - when it is
    the only film in its folder and the folder is going away - the rest of that folder (poster, notes, a metadata folder).
    Clean up (when on) deletes the kinds you picked afterwards; everything else you didn't pick comes along."""
    out = []
    here = os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    try: entries = list(os.scandir(here))
    except OSError as _caught:
        logs.failed("tidy._companions: entries = list(os.scandir(here))", _caught)
        return out
    vids = [e for e in entries if e.is_file() and os.path.splitext(e.name)[1].lower() in M.VIDEO]
    vstems = [os.path.splitext(e.name)[0].lower() for e in vids]
    def mine(e):
        cs = os.path.splitext(e.name)[0].lower()
        if cs.startswith(stem) and (cs == stem or cs[len(stem)] in ". -_[(") and not [v for v in vstems if len(v) > len(stem) and cs.startswith(v)]:
            return len(stem)
        # WARNING: 'Shrek.2001.nfo' by 'Shrek.2001.DVDRip.mkv'
        if len(cs) >= 3 and stem.startswith(cs) and stem[len(cs):len(cs) + 1] in (".", " ", "-", "_") and \
           not [v for v in vstems if v != stem and v.startswith(cs)]: return len(cs)
        return 0
    for e in entries:
        if not e.is_file() or os.path.splitext(e.name)[1].lower() in M.VIDEO or e.name.lower().endswith((".part", ".partial")): continue
        if os.path.normcase(e.path) in claimed: continue
        n = mine(e)
        if not n: continue
        claimed.add(os.path.normcase(e.path))
        sub = os.path.splitext(e.name)[1].lower() in M.SUBS
        out.append({"src": e.path, "kind": "subtitle" if sub else "extra", "dest": _unique(os.path.join(d, base + e.name[n:]), taken),
                    "label": "subtitles" if sub else "goes with it"})
    norm = lambda x: os.path.normcase(os.path.normpath(x))
    top = (norm(root), norm(os.path.join(lib, "Movies")), norm(os.path.join(lib, "TV Shows")))
    if is_movie and len(vids) == 1 and norm(here) not in top and norm(d) != norm(here) \
       and os.path.basename(here).lower() not in ("movies", "films", "downloads", "videos", "tv shows"):
        # WARNING: the rest of its own folder goes with it
        for e in entries:
            if os.path.normcase(e.path) in claimed or e.path == path: continue
            if e.is_file() and os.path.splitext(e.name)[1].lower() not in M.VIDEO:
                claimed.add(os.path.normcase(e.path))
                out.append({"src": e.path, "kind": "extra", "dest": _unique(os.path.join(d, e.name), taken), "label": "goes with it"})
            elif e.is_dir():
                files = [os.path.join(r, f) for r, _, fs in os.walk(e.path) for f in fs]
                if not files or any(os.path.splitext(f)[1].lower() in M.VIDEO for f in files): continue
                for f in files:
                    claimed.add(os.path.normcase(f))
                    out.append({"src": f, "kind": "extra", "dest": _unique(os.path.join(d, e.name, os.path.relpath(f, e.path)), taken), "label": "goes with it"})
    return out

def plan(folder, opts=None, progress=lambda text, pct: None):
    # WARNING: names read fresh each time you ask
    M.forget_parsed()
    # WARNING: and the files' sizes and lengths
    with _probed_lock: _probed.clear(); _hub_facts.clear()
    from tools import convert as _V
    _damaged_known.clear(); _damaged_known.update(_V.damaged_files())
    # WARNING: and the folders' shapes
    IP.forget()
    started = time.time()
    o = opts_of(opts)
    folder = resolve(folder)
    lib = resolve(o["library"]) if o["library"] else folder
    # WARNING: the Rename step
    renaming = _on(o, "rename", "media.rename", True)
    # WARNING: the Sort step (None: the old layout option decides)
    sorting = o.get("sort")
    if sorting is None: sorting = o.get("layout") == "sorted"
    else: o["layout"] = "sorted" if sorting else "in_place"
    sorting = bool(sorting)
    # WARNING: Movies: flat | genre | rating | year
    mv_mode = o.get("sort_movies") or ("genre" if o["genres"] else "flat")
    # WARNING: TV Shows: flat | genre
    tv_mode = o.get("sort_tv") or ("genre" if o["genres"] else "flat")
    mu_genre = o["genres"] if o.get("sort_music_genre") is None else o["sort_music_genre"]
    mv_folders = C.get("media.movie_folders", True) if o.get("movie_folders") is None else o["movie_folders"]
    want_rating = mv_mode == "rating" or (renaming and C.get("media.movie_rating_in_name", False))
    mto = (o.get("music_to") or "mp3").lower().lstrip(".")
    def hands(path): return kept_by_you(path) or not (renaming or sorting)
    items, notes, unknown, taken, claimed = [], [], [], set(), set()
    # WARNING: half-made by a conversion
    fresh = [0]
    files = [f for f in O.all_files(folder, skip_dirs=(O.TO_DELETE,), new=fresh)]
    vids = [f for f in files if os.path.splitext(f)[1].lower() in M.VIDEO] if o["videos"] else []
    songs = [f for f in files if os.path.splitext(f)[1].lower() in MUSIC] if o["music"] else []
    total = max(1, len(vids) + len(songs)); done = 0
    log.info("Scan: %d videos and %d songs in %s", len(vids), len(songs), folder)
    every = max(1, int(_gov("ORGANIZER_SCAN_LOG_EVERY", 100)))
    shows, movies, series_genre = {}, [], {}
    # WARNING: every different movie here (two the same name: years)
    seen_films = set()
    for path in vids:
        try:
            g = M.parse(path)
            if g and g["kind"] == "movie": seen_films.add((g["title"].lower(), g.get("year")))
        except Exception as _failed: logs.failed("tidy.plan", _failed)
    # WARNING: two halves of one film count once
    plan_titles = [t for t, _ in seen_films]
    # WARNING: every file is looked up at the same time (several at once; each show or film only once, it's remembered), then named
    from concurrent.futures import ThreadPoolExecutor
    infos, count, lock = {}, [0], __import__("threading").Lock()
    def look(path):
        if "sample" in os.path.basename(path).lower() and os.path.getsize(path) < 300 * 2**20: return path, "sample"
        # WARNING: keeps its name and place: nothing to look up
        if hands(path): return path, "kept"
        try:
            r = video(path)
            if r and want_rating and r["kind"] == "movie": r["rating"] = _rating_of(r)
        except Exception as e: log.warning("lookup %s: %s", path, e); r = None
        with lock:
            count[0] += 1; progress(f"looking up {os.path.basename(path)}", 100 * count[0] / total)
            if count[0] % every == 0: log.info("Scan: %d of %d videos looked up (%.0f s)", count[0], len(vids), time.time() - started)
        return path, r
    # WARNING: one file per show first, so its lookup is shared
    by_show = {}
    for v in vids:
        g = None
        try: g = M.parse(v)
        except Exception as _failed: logs.failed("tidy.plan", _failed)
        by_show.setdefault(((g or {}).get("title") or v).lower(), []).append(v)
    firsts = [fs[0] for fs in by_show.values()]; rest = [f for fs in by_show.values() for f in fs[1:]]
    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="lookup") as ex:
        for path, r in ex.map(look, firsts): infos[path] = r
        for path, r in ex.map(look, rest): infos[path] = r
    done = len(vids)
    if renaming or sorting: log.info("Scan: every video looked up (%.0f s)", time.time() - started)
    else: log.info("Scan: Rename and Sort are off, so no video is looked up; each keeps its name and place (%.0f s)", time.time() - started)
    # WARNING: the size picked in Convert: every video's own size is read first
    if o.get("height") and convert_which(o) not in ("off", "unplayable"):
        # WARNING: owner 2026-12-11 ("naming and sorting was off"): the videos that keep their names were left out here, so with Rename and Sort off all 13114 sizes were read one at a time, with nothing shown.
        _read_sizes([v for v in vids if isinstance(infos.get(v), dict) or infos.get(v) == "kept"], progress)
    for n_named, path in enumerate(vids, 1):
        # WARNING: owner 2026-12-11: "its still buffering/scanning to get ready for me to hit start for converting, it never finishes": after "every video looked up" nothing was shown or written while every video was named and placed; it is now.
        if n_named % every == 0 or n_named == len(vids):
            progress(f"naming {os.path.basename(path)}", 100 * n_named / max(1, len(vids)))
            log.info("Scan: %d of %d videos named (%.0f s)", n_named, len(vids), time.time() - started)
        info = infos.get(path)
        if info == "sample":
            items.append({"src": path, "kind": "junk", "label": "sample clip"}); continue
        if info == "kept":
            items.append(_kept_item(path, os.path.splitext(path)[1].lower(), o)); continue
        if not info: unknown.append(path); continue
        ext = os.path.splitext(path)[1].lower()
        conv, shrink = convert_choice(path, ext, o)
        q = f" [{info['quality']}]" if o["keep_quality"] and info.get("quality") else ""
        genre = [M.clean(info["genre"] or "Unsorted")] if tv_mode == "genre" else []
        # WARNING: the file's own name (kept when Rename is off)
        own = os.path.splitext(os.path.basename(path))[0]
        # WARNING: the emulator's layout: Show\Show Season 1\Show S01E05 - Title
        if info["kind"] in ("episode", "seriesmovie"):
            show = M.clean(info["name"]); season = info["season"]
            # WARNING: Sort alone never renames a show's folder ("Pokemon" stays, not "Pokémon")
            if not renaming:
                own_folder = M.show_folder(path)
                if own_folder and IP._like(own_folder, show): show = M.clean(own_folder)
            code = name_reader.movie_tag_text(season, info.get("after"), info["episodes"][0]) if info["kind"] == "seriesmovie" else M.ep_code(season, info["episodes"]) + (f"X{info['extra']:02d}" if info.get("extra") else "")
            ep_title = M.clean(info["ep_title"]) if info.get("ep_title") else ""
            base = (RT.season_movie_name(show, season, info["episodes"][0], info.get("after"), title=ep_title) if info["kind"] == "seriesmovie"
                    else RT.episode_name(show, season, info["episodes"], ep_title, info.get("segment"), info.get("extra"))) + q
            if o.get("layout") == "in_place":
                d, show, season = IP.place(path, show, season, folder, official=(info.get("show") or {}).get("name"))
                code = name_reader.movie_tag_text(season, info.get("after"), info["episodes"][0]) if info["kind"] == "seriesmovie" else M.ep_code(season, info["episodes"]) + (f"X{info['extra']:02d}" if info.get("extra") else "")
                base = (RT.season_movie_name(show, season, info["episodes"][0], info.get("after"), title=ep_title) if info["kind"] == "seriesmovie"
                        else RT.episode_name(show, season, info["episodes"], ep_title, info.get("segment"), info.get("extra"))) + q
            else:
                d = os.path.join(lib, "TV Shows", *genre, show, RT.season_folder(show, season))
            # WARNING: Sort alone: only where it goes, never what it's called
            # WARNING: owner 2026-12-25 (screenshot "converting [AnimeRG] One Piece - 106 [1080p] [Dual-Audio] [Multi-Sub] [x265] [pseudo].mkv → MP4": "make that name the name of the file. whats the point of changing the file name if your going to use the long name anyways"): a file being converted becomes a new file, so it takes its clean name even when Rename is off.
            if not renaming and not conv: base = own
            sh = shows.setdefault(show.lower(), {"name": show, "info": info.get("show"), "have": set(), "movies": [], "genre": info["genre"]})
            if info["kind"] == "seriesmovie": sh["movies"].append((season, info["episodes"][0]))
            else: sh["have"].update((season, e) for e in info["episodes"])
            label = f"{show} {code}"
        else:
            # WARNING: the year only when two share the name
            title = RT.movie_name(info["name"], info.get("year"), plan_titles)
            n, series = series_number(info)
            mdirs = _movie_dirs(mv_mode, info)
            # WARNING: a film series: '<Series> Movies\01. Title (Year)', in release order
            if n:
                # WARNING: the whole series in one genre folder
                g = series_genre.setdefault(series.lower(), mdirs)
                d = os.path.join(lib, "Movies", *g, M.clean(f"{series} Movies")); base = RT.numbered(n, M.clean(title)) + q
            else:
                # WARNING: owner 2026-12-27 ("so they get the same answers"): a bare M01 / M02 is the order the TV app plays films of one folder in (name_reader.read); a rename keeps it.
                _said = name_reader.read(own)
                order_tag = " " + name_reader.movie_tag_text(None, 0, _said["movie"]) if _said["kind"] == "seriesmovie" and _said["season"] is None else ""
                base = M.clean(title) + order_tag + _movie_tags(info) + q
                d = os.path.join(lib, "Movies", *mdirs, *([M.clean(title)] if mv_folders else []))
            # WARNING: Sort alone: only where it goes, never what it's called
            # WARNING: owner 2026-12-25 (screenshot "converting [AnimeRG] One Piece - 106 [1080p] [Dual-Audio] [Multi-Sub] [x265] [pseudo].mkv → MP4": "make that name the name of the file. whats the point of changing the file name if your going to use the long name anyways"): a file being converted becomes a new file, so it takes its clean name even when Rename is off.
            if not renaming and not conv: base = own
            # WARNING: a film stays in its own folder too
            if o.get("layout") == "in_place":
                d = os.path.dirname(path)
            label = title
            # WARNING: one film in parts
            if info.get("split") and (renaming or conv): base += f" Part {int(info['split'])}"; label = f"{title} Part {int(info['split'])}"
            movies.append(info)
        dest = os.path.join(d, base + ext)
        final = os.path.join(d, base + "." + conv) if conv else dest
        # WARNING: two files that would get this name are the same thing
        key = os.path.normcase(os.path.join(d, base))
        if os.path.normcase(dest) != os.path.normcase(path): dest = _unique(dest, taken)
        items.append({"src": path, "kind": info["kind"], "dest": dest, "final": final, "convert": conv, "label": label, "height": shrink,
                      "_key": key})
        items += _companions(path, d, base, taken, claimed, folder, lib, info["kind"] == "movie")
    artists = {}
    for path in songs:
        done += 1; progress(f"looking up {os.path.basename(path)}", 100 * done / total)
        # WARNING: keeps its name and place: only converted, if you asked
        if hands(path):
            ext = os.path.splitext(path)[1].lower()
            conv = mto if o["music_to_mp3"] and ext != "." + mto and (not o["only_unplayable"] or RT.needs_converting(path)) else None
            items.append({"src": path, "kind": "song", "dest": path, "final": (os.path.splitext(path)[0] + "." + conv) if conv else path,
                          "convert": conv, "label": os.path.basename(path), "kept": True}); continue
        try: s = song(path)
        except Exception as e: log.warning("lookup %s: %s", path, e); s = None
        if not s or not s["title"]: unknown.append(path); continue
        ext = os.path.splitext(path)[1].lower()
        conv = mto if o["music_to_mp3"] and ext != "." + mto and (not o["only_unplayable"] or RT.needs_converting(path)) else None
        artist = M.clean(s["artist"]) or "Unknown Artist"; title = M.clean(s["title"])
        album = M.clean(s.get("album") or "") or "Singles"
        layout = C.get("media.music_layout", "album")
        gdir = [M.clean(s["genre"])] if mu_genre else []
        own = os.path.splitext(os.path.basename(path))[0]
        # WARNING: owner 2026-12-25 (screenshot "converting [AnimeRG] One Piece - 106 [1080p] [Dual-Audio] [Multi-Sub] [x265] [pseudo].mkv → MP4": "make that name the name of the file. whats the point of changing the file name if your going to use the long name anyways"): a file being converted becomes a new file, so it takes its clean name even when Rename is off.
        base = _song_name(s, artist, album, title, layout) if renaming or conv else own
        # WARNING: Rename alone: the song stays in its own folder
        if o.get("sort") is False and renaming:
            d = os.path.dirname(path)
        # WARNING: Artist\Song (no album folders)
        elif layout == "artist": d = os.path.join(lib, "Music", *gdir, artist)
        # WARNING: Artist\Album\Song
        else: d = os.path.join(lib, "Music", *gdir, artist, album)
        dest = os.path.join(d, base + ext)
        if os.path.normcase(dest) != os.path.normcase(path): dest = _unique(dest, taken)
        items.append({"src": path, "kind": "song", "dest": dest, "convert": conv, "label": f"{artist} - {title}", "tags": s})
        artists.setdefault(s["genre"], set()).add(artist)
        if not s["sure"]: notes.append(f"guessed: {os.path.basename(path)} -> {artist} - {title}")
    if o.get("cleanup") and any(o["cleanup"].values()):
        gone = cleanup_items(folder, o["cleanup"], skip=(o.get("delete_to"),))
        gone_src = {_np(g["src"]) for g in gone}
        # WARNING: a caption that was going along with its video goes to the delete folder instead
        items[:] = [i for i in items if _np(i["src"]) not in gone_src]
        items += gone
    # WARNING: owner 2026-12-11: "add a remove duplicate option to clean up so if its not on or ran, it works for rename or move but if the clean up option is turned on, it doesnt and gets cleaned up"; asked, he picked: deleted the Clean Up way, and found by file names when Rename and Sort are off.
    clean_dups = bool((o.get("cleanup") or {}).get("duplicates"))
    if o.get("duplicates", True) or clean_dups:
        progress("looking for the same video twice", 100)
        notes += mark_duplicates(items, progress, cleanup=clean_dups)
    log.info("Scan: done in %.0f s", time.time() - started)
    _save_hub_facts()
    _halves([i for i in items if i.get("kind") != "junk"])
    hurt = [os.path.basename(v) for v in vids if _V.damaged_note(v, _damaged_known)] if _damaged_known and convert_which(o) != "off" else []
    damaged_says = (f"{len(hurt)} damaged file{'s' * (len(hurt) != 1)} can't be converted and need{'s' * (len(hurt) == 1)} a new copy (each one's Note says what is missing): " + ", ".join(hurt)) if hurt else ""
    vto = (o.get("video_to") or "mp4").lower().lstrip(".")
    cinfo = {"which": convert_which(o), "videos": len(vids), "to": vto, "height": o.get("height"),
             "other": sum(1 for v in vids if os.path.splitext(v)[1].lower() != "." + vto),
             "converting": sum(1 for i in items if i.get("convert") and i.get("kind") not in ("song", "subtitle"))}
    done_src = {i["src"] for i in items if i.get("convert")}
    cinfo["skipped"] = sum(1 for v in vids if os.path.splitext(v)[1].lower() != "." + vto and v not in done_src
                           and not any(i["src"] == v and i.get("kind") == "junk" for i in items))
    return {"id": time.strftime("%Y%m%d-%H%M%S"), "root": folder, "library": lib, "opts": o, "items": items, "unknown": unknown, "convert_info": cinfo,
            "notes": notes, "report": ([damaged_says] if damaged_says else []) + ([f"{' and '.join(L.down_hosts())} wasn't answering, so names came from the files, their folders and what was looked up before (nothing was left out because of it)."] if L.down_hosts() else []) +
                                      _fresh_note(fresh[0]) + report(shows, movies, artists, unknown, folder)}

def _fresh_note(n):
    """the report line for files left out because they changed moments ago (still being copied or saved); [] when there are none"""
    if not n: return []
    wait = int(O._new_file_wait())
    return [f"{n} file{'s' * (n != 1)} changed in the last {wait // 60 if wait >= 120 else wait} {'minutes' if wait >= 120 else 'seconds'} "
            f"(still being copied or saved?) {'were' if n != 1 else 'was'} left out. Press SCAN again once {'they are' if n != 1 else 'it is'} done."]

# WARNING: ---------------------------------------------------------------- the Clean up step
IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tbn", ".ico"}
CAPTIONS = set(M.SUBS) | {".sup", ".smi", ".sbv"}
METADATA_DIRS = {"metadata", ".metadata", "extrafanart", "extrathumbs", ".actors", "@eadir", ".@__thumb", "featurettes_metadata"}
METADATA_FILES = {".nfo"}
CLEAN_LABELS = {"images": "picture", "captions": "caption file", "metadata": "metadata", "text": "text file"}

def cleanup_items(root, which, skip=()):
    """what the Clean up step would remove under root: pictures, caption files, metadata folders (and .nfo files), .txt files.
    Each is a plan item the Changes column shows as going to the delete folder. Nothing inside a folder that's going is listed again."""
    which = which or {}
    skip = [os.path.normcase(os.path.normpath(s)) for s in skip if s]
    out = []
    def label(kind, name): return f"{CLEAN_LABELS[kind]}: {name}"
    for d, dirs, files in os.walk(root):
        keep = []
        for n in sorted(dirs):
            p = os.path.join(d, n); np_ = os.path.normcase(os.path.normpath(p))
            if n == O.TO_DELETE or any(np_ == s or np_.startswith(s + os.sep) for s in skip): continue
            if which.get("metadata") and n.lower() in METADATA_DIRS: out.append({"src": p, "kind": "junk", "label": label("metadata", n + " (folder)"), "cleanup": True}); continue
            keep.append(n)
        dirs[:] = keep
        for n in sorted(files):
            p = os.path.join(d, n); e = os.path.splitext(n)[1].lower()
            kind = ("images" if e in IMAGES and which.get("images") else "captions" if e in CAPTIONS and which.get("captions")
                    else "metadata" if e in METADATA_FILES and which.get("metadata") else "text" if e == ".txt" and which.get("text") else None)
            if kind: out.append({"src": p, "kind": "junk", "label": label(kind, n), "cleanup": True})
    return out

SYSTEM_LEFTOVERS = {"desktop.ini", "thumbs.db", ".ds_store", "ehthumbs.db", "ehthumbs_vista.db"}

def empty_folders_out(root, keep=(), junk_to=None, skip=""):
    """every folder under root that's empty now (or holds only Windows' own thumbs.db / desktop.ini, or only leftovers like
    .nfo and poster pictures, which go to the delete folder) is removed, deepest first. Folders in `keep` (ones you made on
    the Organize tab) and the delete folder stay. Returns the removed folders."""
    keep = {os.path.normcase(os.path.normpath(k)) for k in keep}
    skip = os.path.normcase(os.path.normpath(skip)) if skip else ""
    removed = []
    for d, dirs, files in sorted(os.walk(root), key=lambda w: len(w[0]), reverse=True):
        nd = os.path.normcase(os.path.normpath(d))
        if nd == os.path.normcase(os.path.normpath(root)) or nd in keep or (skip and (nd == skip or nd.startswith(skip + os.sep))): continue
        try:
            rest = os.listdir(d)
            if any(os.path.isdir(os.path.join(d, x)) for x in rest): continue
            sysfiles = [x for x in rest if x.lower() in SYSTEM_LEFTOVERS]
            others = [x for x in rest if x.lower() not in SYSTEM_LEFTOVERS]
            if others and not (junk_to and all(os.path.splitext(x)[1].lower() in M.JUNK for x in others)): continue
            for x in others: junk_to(os.path.join(d, x))
            for x in sysfiles:
                fp = os.path.join(d, x)
                try: os.chmod(fp, 0o666)
                except OSError as _caught:
                    logs.failed("tidy.empty_folders_out: os.chmod(fp, 438)", _caught)
                os.remove(fp)
            os.rmdir(d); removed.append(d)
        except OSError as e: log.info("left %s: %s", d, e)
    return removed

def _folder_moves(went, removed, copies=(), binned=()):
    """a folder that is gone now, whose files all went to one show's or film's folder, moved there too (channels can point at
    folders): one new folder, or one show's season folders (then the show's folder). An extra copy counts as its kept copy."""
    out = {}
    nc = os.path.normcase
    # WARNING: what went to the delete folder doesn't take its folder along
    binned = {nc(x) for x in binned}
    pairs = [(a, b) for a, b in went.items() if nc(a) not in binned] + [(a, went.get(b, b)) for a, b in copies]
    for d in sorted(removed, key=len, reverse=True):
        dests = {os.path.dirname(b) for a, b in pairs if nc(os.path.dirname(a)) == nc(d)}
        # WARNING: (a folder holding a moved
        dests |= {os.path.dirname(v) for k, v in out.items() if nc(os.path.dirname(k)) == nc(d)}
                                                                                                   # WARNING: folder: its new parent)
        if not dests: continue
        if len(dests) == 1: out[d] = dests.pop(); continue
        try: common = os.path.commonpath(list(dests))
        except ValueError:
            # WARNING: the normal end: the paths are on different drives.
            continue
        top = os.path.basename(common)
        if top.lower() in ("tv shows", "movies", "music", "videos", ""): continue
        if all(nc(x) == nc(common) or (nc(os.path.dirname(x)) == nc(common) and
                                       (os.path.basename(x).lower().startswith(top.lower()) or re.search(r"(?i)season|specials", os.path.basename(x))))
               for x in dests):
            out[d] = common
    return list(out.items())

# WARNING: ---------------------------------------------------------------- the report
def report(shows, movies, artists, unknown, folder):
    today = time.strftime("%Y-%m-%d"); lines = []
    for sh in sorted(shows.values(), key=lambda s: s["name"].lower()):
        info = sh["info"]; head = f"{sh['name']} ({sh['genre'] or 'Unsorted'})"
        if not info: lines.append(f"{head}: not on TVmaze, so its missing episodes can't be checked."); continue
        aired = {(e[0], e[1]) for e in info["episodes"] if e[3] and e[3] <= today and (e[0] or 0) > 0}
        missing = sorted(aired - sh["have"]); seasons = sorted({s for s, _ in aired}); have_s = {s for s, _ in sh["have"]}
        whole = [s for s in seasons if s not in have_s]
        part = {}
        for s, e in missing:
            if s not in whole: part.setdefault(s, []).append(e)
        status = "ended" if info.get("status") == "Ended" else "still running"
        msg = f"{head}, {status}: you have {len(sh['have'])} of {len(aired)} episodes."
        if whole: msg += " Missing whole season" + ("s " if len(whole) > 1 else " ") + ", ".join(str(s) for s in whole) + "."
        for s, eps in sorted(part.items()): msg += f" Season {s} is missing {M.ranges(eps)}."
        if not aired: msg = f"{head}, {status}: you have {len(sh['have'])} episode{'s' * (len(sh['have']) != 1)} (TVmaze lists no air dates, so missing ones can't be checked)."
        elif not missing: msg += " Complete!"
        if sh["movies"]: msg += " Its movies you have: " + ", ".join(f"S{s:02d}M{n:02d}" for s, n in sorted(sh["movies"])) + "."
        nx = info.get("next") or []
        # WARNING: the next episode may not have a number yet
        if len(nx) > 3 and nx[3]:
            code = f"S{nx[0]:02d}E{nx[1]:02d}" if isinstance(nx[0], int) and isinstance(nx[1], int) else "a new episode"
            msg += f" Next: {code} on {nx[3]}."
        lines.append(msg)
    have = {(m["name"].lower(), m.get("year")) for m in movies}; done_series = set()
    for m in sorted(movies, key=lambda m: (m["name"].lower(), m.get("year") or 0)):
        ser = m.get("series")
        if not ser or ser in done_series or not m.get("related"): continue
        done_series.add(ser)
        others = [(n, y) for n, y in m["related"] if (n.lower(), y) not in have and n.lower() not in {h[0] for h in have}]
        if others: lines.append(f"{ser}: you have {m['name']}; also in the series: " + ", ".join(f"{n} ({y})" if y else n for n, y in others) + ".")
    if artists: lines.append("Music: " + ", ".join(f"{g or 'Unsorted'} ({len(a)} artist{'s' * (len(a) != 1)})" for g, a in sorted(artists.items(), key=lambda x: str(x[0]))) + ".")
    if unknown: lines.append(f"{len(unknown)} file{'s' * (len(unknown) != 1)} not recognised (left where they are): "
                             + ", ".join(os.path.basename(u) for u in unknown))
    return lines

def summary(p):
    """the plan in words, for showing before anything happens"""
    it = p["items"]; o = p["opts"]
    n = lambda k: sum(1 for i in it if i["kind"] == k)
    conv = sum(1 for i in it if i.get("convert"))
    many = lambda k, one, more: f"{n(k)} {one if n(k) == 1 else more}"
    out = ["Found " + ", ".join([many("episode", "episode", "episodes"), many("seriesmovie", "show movie", "show movies"),
                                   many("movie", "movie", "movies")]) + " and " + many("song", "song", "songs") + "."]
    if conv: out.append(f"{conv} file{'s' * (conv != 1)} will be converted to mp4 / mp3" + "; each copy is checked, then its original is deleted and the copy put in its place.")
    if n("junk"): out.append(f"{n('junk')} sample clip{'s' * (n('junk') != 1)} go to the Recycle Bin." if o["recycle"] else "")
    if p["unknown"]: out.append(f"{len(p['unknown'])} file{'s' * (len(p['unknown']) != 1)} not recognised stay where they are.")
    out.append(f"Everything goes into {p['library']}.")
    return " ".join(x for x in out if x)

def lines(p, limit=None):
    """'old name -> new place' for each file"""
    out = []
    for i in p["items"][:limit]:
        if i["kind"] == "junk": out.append(f"{os.path.basename(i['src'])}  ->  Recycle Bin (sample)"); continue
        new = i.get("final") or (os.path.splitext(i["dest"])[0] + "." + i["convert"] if i.get("convert") else i["dest"])
        out.append(f"{os.path.basename(i['src'])}  ->  {O._rel(p['library'], new)}")
    return out

# WARNING: ---------------------------------------------------------------- doing it

def recycle(path, lib, p=None):
    """to your delete folder if you picked one; else the Recycle Bin (Send2Trash); without it, into a 'To delete' folder"""
    to = (p or {}).get("opts", {}).get("delete_to")
    if to:
        to = resolve(to); root = (p or {}).get("root") or lib
        rel = os.path.relpath(path, os.path.dirname(root)) if os.path.normcase(path).startswith(os.path.normcase(root)) else os.path.basename(path)
        dest = O.unique(os.path.join(to, rel)); os.makedirs(os.path.dirname(dest), exist_ok=True); shutil.move(path, dest); return to
    try:
        from send2trash import send2trash
        send2trash(os.path.abspath(path)); return "Recycle Bin"
    except ImportError as _caught:
        logs.failed("tidy.recycle: from send2trash import send2trash", _caught)
    except Exception as e: log.warning("recycle %s: %s", path, e)
    dest = O.unique(os.path.join(lib, O.TO_DELETE, os.path.basename(path)))
    os.makedirs(os.path.dirname(dest), exist_ok=True); shutil.move(path, dest); return O.TO_DELETE

def _write_tags(path, s):
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
        if f is None: return
        if f.tags is None: f.add_tags()
        for k, v in (("artist", s.get("artist")), ("title", s.get("title")), ("album", s.get("album")), ("genre", s.get("genre"))):
            if v and v != "Unsorted": f.tags[k] = [v]
        f.save()
    except Exception as e: log.info("tags for %s: %s", path, e)

# WARNING: ---------------------------------------------------------------- Start that was cut off (the app closed, the computer shut down)
def pending_path(): return C.path("logs", "organize_pending.json")

def save_pending(p):
    """the plan being carried out is written down first, so a shut-down part way can carry on from where it stopped"""
    try:
        os.makedirs(os.path.dirname(pending_path()), exist_ok=True)
        with open(pending_path(), "w", encoding="utf-8") as f: json.dump(dict(p, saved=time.strftime("%Y-%m-%d %H:%M:%S")), f)
    except OSError: log.warning("couldn't write down the plan", exc_info=True)

# WARNING: owner 2026-12-20 ("stop scans ... all scans related to the organzier"): STOP SCANS leaves this word; a run the tray carries on stops on it and is not carried on again until START or REFRESH takes the word away.
def stop_path(): return C.path("logs", "organize_stopped.json")

def ask_stop():
    try:
        os.makedirs(os.path.dirname(stop_path()), exist_ok=True)
        with open(stop_path(), "w", encoding="utf-8") as f: json.dump({"at": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
    except OSError as _caught:
        logs.failed("tidy.ask_stop", _caught)

def stop_asked(): return os.path.exists(stop_path())

def clear_stop():
    try: os.remove(stop_path())
    except FileNotFoundError:
        # WARNING: the normal end: no stop was asked.
        return
    except OSError as _caught:
        logs.failed("tidy.clear_stop: os.remove(stop_path())", _caught)

def draft_path(): return C.path("logs", "organize_draft.json")

def save_draft(root, changes, plan, src_of, folders=None):
    """what's in the Changes column but not started yet: written down as it changes, so closing never loses it"""
    try:
        if not changes and not any(i.get("manual") for i in plan.values()):
            try: os.remove(draft_path())
            except FileNotFoundError:
                # WARNING: the normal end: no draft was kept.
                return
            except OSError as _caught:
                logs.failed("tidy.save_draft: os.remove(draft_path())", _caught)
            return
        os.makedirs(os.path.dirname(draft_path()), exist_ok=True)
        tmp = draft_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: json.dump({"root": root, "folders": list(folders or ([root] if root else [])), "changes": changes, "plan": plan, "src_of": src_of}, f)
        os.replace(tmp, draft_path())
    except (OSError, TypeError, ValueError): log.warning("couldn't write down the changes", exc_info=True)

def load_draft():
    try: return json.load(open(draft_path(), encoding="utf-8"))
    except FileNotFoundError:
        # WARNING: the normal end: no draft is kept.
        return None
    except (OSError, ValueError) as _caught:
        logs.failed("tidy.load_draft: return json.load(open(draft_path(), encoding='utf-8'))", _caught)
        return None

def clear_draft():
    try: os.remove(draft_path())
    except FileNotFoundError:
        # WARNING: the normal end: no draft was kept.
        return
    except OSError as _caught:
        logs.failed("tidy.clear_draft: os.remove(draft_path())", _caught)

def clear_pending():
    try: os.remove(pending_path())
    except FileNotFoundError:
        # WARNING: the normal end: nothing was left to do.
        return
    except OSError as _caught:
        logs.failed("tidy.clear_pending: os.remove(pending_path())", _caught)

def _already_converted(path, i):
    """a file that is already the wanted type (and no bigger than the wanted height): converting it again would only redo work"""
    if os.path.splitext(path)[1].lower() != "." + str(i["convert"]).lower(): return False
    if not i.get("height"): return True
    try: h = _height(path)
    except Exception as _failed: logs.failed("tidy._already_converted", _failed); return False
    return 0 < h <= i["height"]

def load_pending(check=True):
    """(plan with only what's still to do, how many were in it) or (None, 0): items whose original is gone are done"""
    try: p = json.load(open(pending_path(), encoding="utf-8"))
    except FileNotFoundError:
        # WARNING: the normal end: nothing was left to do.
        return None, 0
    except (OSError, ValueError) as _caught:
        logs.failed("tidy.load_pending: p = json.load(open(pending_path(), encoding='utf-8'))", _caught)
        return None, 0
    items = p.get("items") or []
    left = []
    for i in items:
        src = i.get("src")
        if not src: continue
        # WARNING: closed in the middle of a rename: the file is put back first
        if not os.path.exists(src) and os.path.exists(src + ".renaming"):
            try: os.rename(src + ".renaming", src)
            except OSError as _caught:
                logs.failed("tidy.load_pending: os.rename(src + '.renaming', src)", _caught)
        if os.path.exists(src):
            # WARNING: its conversion finished before the shut-down
            if check and i.get("convert") and _already_converted(src, i):
                if os.path.normcase(os.path.normpath(src)) == os.path.normcase(os.path.normpath(i.get("dest") or src)): continue
                # WARNING: only its move is left
                i = {k: v for k, v in i.items() if k not in ("convert", "height")}
            left.append(i)
        elif i.get("convert") and i.get("dest") and os.path.exists(i["dest"]) and os.path.splitext(i["dest"])[1].lower() != "." + i["convert"].lower():
            # WARNING: it was already moved; only the conversion is left
            left.append(dict(i, src=i["dest"], dest=i["dest"]))
    # WARNING: conversions done before the shut-down: passed on when it carries on
    finished = []
    for i in items:
        src, dest, to = i.get("src"), i.get("dest") or i.get("src"), i.get("convert")
        if src and to and not os.path.exists(src):
            final = os.path.splitext(dest)[0] + "." + str(to)
            if os.path.exists(final) and os.path.normcase(final) != os.path.normcase(src): finished.append([src, final])
    if not left:
        if finished:
            try:
                from tools import retro_tv_link
                retro_tv_link.follow(finished)
                log.info("Start: %d conversion(s) finished before the shut-down passed on to the Retro TV Emulator and its HUB", len(finished))
            except Exception: log.exception("retro tv link")
        clear_pending(); return None, len(items)
    return dict(p, items=left, finished_before=finished), len(items)

def skip_finished(p):
    """the plan without the files whose conversion already finished (this looks inside each file, so it takes a while:
    run it off the screen's thread)"""
    left = []
    for i in p.get("items") or []:
        if i.get("convert") and os.path.exists(i["src"]) and _already_converted(i["src"], i):
            if os.path.normcase(os.path.normpath(i["src"])) == os.path.normcase(os.path.normpath(i.get("dest") or i["src"])): continue
            i = {k: v for k, v in i.items() if k not in ("convert", "height")}
        left.append(i)
    return dict(p, items=left)

def discard_partials(p):
    """the half-made copy a conversion was writing when the app closed (it only ever has a temporary name, the original is
    untouched). Returns the files removed."""
    dirs = {p.get("root") or ""}
    for i in p.get("items") or []:
        for k in ("dest", "src"):
            if i.get(k): dirs.add(os.path.dirname(i[k]))
    gone, seen = [], set()
    for d in dirs:
        if not d or not os.path.isdir(d): continue
        walk = os.walk(d) if d == p.get("root") else [(d, [], os.listdir(d))]
        for folder, _, names in walk:
            for n in names:
                fp = os.path.join(folder, n)
                if ".converting." in n.lower() and fp not in seen and os.path.isfile(fp):
                    seen.add(fp)
                    try: os.remove(fp); gone.append(fp)
                    except OSError: log.warning("couldn't remove %s", fp)
    return gone

def run(p, job):
    from tools import convert as V
    o, lib = p["opts"], p["library"]
    moved, problems, converted, recycled = [], [], 0, 0
    # WARNING: files in use: how many wait (in_use.py) until nothing has them open
    from tools import in_use
    in_wait = [0]
    def wait_for(path, final="", **more):
        """a rename, move or deletion Windows refused because the file is open: done once nothing has it open"""
        ok = in_use.wait_for(path, final=final, originals=o.get("originals", "delete") if final else more.pop("originals", "delete"), delete_to=o.get("delete_to") or "", root=root_of(p, path), **more)
        in_wait[0] += bool(ok)
        return ok
    # WARNING: src -> where it is now (for the Retro TV Emulator)
    went = {}
    # WARNING: old files left in place while the emulator is open
    kept_old = []
    try:
        from tools import retro_tv_link; live = retro_tv_link.live()
    except Exception as _failed: logs.failed("tidy.run", _failed); live = False
    # WARNING: owner 2026-12-11 ("make sure the file currently being change to mp4 files, are being updated in the hub as they go along"): the program, its profiles and the HUB were told of a Start's moves and conversions only when the whole Start ended; his 9213-item Start converted 432 files (each original deleted) and told nobody, so channels and the server kept the deleted .mkv files (404, Static). Every few seconds (ORGANIZER_FOLLOW_EVERY_S) what was done since is passed on now, and a Start closed in the middle loses nothing (finished conversions are passed on when it carries on).
    followed, follow_lock, follow_at = set(), __import__("threading").Lock(), [0.0]
    def follow_now(force=False):
        with follow_lock:
            new = [[a, b] for a, b in list(went.items()) if a not in followed]
            if not new or (not force and time.time() - follow_at[0] < _gov("ORGANIZER_FOLLOW_EVERY_S", 30.0)): return
            follow_at[0] = time.time()
            try:
                from tools import retro_tv_link
                said = retro_tv_link.follow(new)
                followed.update(a for a, _b in new)
                log.info("Start: %d file(s) done so far passed on to the Retro TV Emulator and its HUB%s", len(new), said and (":" + said))
            except Exception: log.exception("retro tv link")
    # WARNING: conversions a closed Start finished: passed on first
    if p.get("finished_before"):
        went.update({a: b for a, b in p["finished_before"]})
        follow_now(force=True)
    # WARNING: every rename and move first (seconds), then the
    work = ([i for i in p["items"] if not i.get("convert")]
            # WARNING: conversions (minutes each): the folders are tidy at once
            + [i for i in p["items"] if i.get("convert")])
    n = max(1, len(work)); binned = binned_moved = cleaned = 0; copies = []; binned_srcs = []
    todo = []
    # WARNING: folders renamed so far: (old, new)
    remap = []
    def moved_by_folder(path):
        for a, b in remap:
            if os.path.normcase(path) == os.path.normcase(a) or os.path.normcase(path).startswith(os.path.normcase(a) + os.sep):
                return b + path[len(a):]
        return path
    started_at = time.time()
    for k, i in enumerate(work):
        # WARNING: an update is waiting: the file that just finished was the last
        if getattr(job, "stop_after", False): job.cancelled = True
        job.check()
        # WARNING: the Organize page shows which row this is
        job.now_src = i.get("src")
        # WARNING: owner 2026-12-20 ("showing how many are left and expected time to finish"): a rename or move says which one of how many it is, and the time left once a few are done.
        if not i.get("convert"):
            job.percent = 100 * k / n
            _did = time.time() - started_at
            job.message = (i.get("label") or os.path.basename(i["src"])) + f" · {k + 1} of {n}" + (_time_left([_did / k], n - k) if k >= 5 else "")
        i["src"], i["dest"] = moved_by_folder(i["src"]), moved_by_folder(i["dest"]) if i.get("dest") else i.get("dest")
        src = i["src"]
        # WARNING: Clean up files, with "keep deleted files" off: deleted for good
        if i.get("cleanup") and o.get("originals", "delete") == "delete":
            try:
                resolve(src)
                if os.path.isdir(src): shutil.rmtree(src)
                elif os.path.exists(src):
                    try: os.chmod(src, 0o666)
                    except OSError as _caught:
                        logs.failed("tidy.run: os.chmod(src, 438)", _caught)
                    os.remove(src)
                cleaned += 1
                # WARNING: an extra copy: the emulator plays the kept one
                if i.get("copy_of"): copies.append((src, i["copy_of"]))
            except NotAllowed: problems.append(f"{os.path.basename(src)} (outside the folders I may use)")
            except OSError as e:
                # WARNING: in use: it goes once nothing has it open
                if not (os.path.isfile(src) and in_use.refused_as_in_use(e) and wait_for(src)): problems.append(f"{os.path.basename(src)} ({e.strerror or e})")
                elif i.get("copy_of"): copies.append((src, i["copy_of"]))
            continue
        # WARNING: a whole folder: one rename, instant on the same drive
        if i.get("kind") == "dir":
            try:
                if not os.path.isdir(src): problems.append(f"{os.path.basename(src)} (gone)"); continue
                resolve(src); resolve(i["dest"])
                dest = i["dest"]
                if os.path.exists(dest) and os.path.normcase(dest) != os.path.normcase(src):
                    # WARNING: it already exists: what's inside goes into it
                    for name in os.listdir(src):
                        a, b = os.path.join(src, name), os.path.join(dest, name)
                        if os.path.exists(b): b = O.unique(b)
                        shutil.move(a, b); moved.append([a, b]); went[a] = b
                    try: os.rmdir(src)
                    except OSError as _caught:
                        logs.failed("tidy.run: os.rmdir(src)", _caught)
                else:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    # WARNING: only the case changed: Windows needs two steps
                    if os.path.normcase(src) == os.path.normcase(dest):
                        tmp = src + ".renaming"; os.rename(src, tmp); os.rename(tmp, dest)
                    else: shutil.move(src, dest)
                    moved.append([src, dest]); went[src] = dest
                remap.append((src, dest))
            except NotAllowed: problems.append(f"{os.path.basename(src)} (outside the folders I may use)")
            except PermissionError: problems.append(f"{os.path.basename(src)} (something has a file in it open: close it and try again)")
            except Exception as e: log.exception("rename folder %s", src); problems.append(f"{os.path.basename(src)} ({e})")
            continue
        try:
            if not os.path.exists(src): problems.append(f"{os.path.basename(src)} (gone)"); continue
            if i["kind"] == "junk":
                if o["recycle"]:
                    if os.path.isfile(src) and not in_use.free(src): raise PermissionError(13, "in use", src)
                    recycle(src, lib, p); binned += 1
                    if i.get("copy_of"): copies.append((src, i["copy_of"]))
                continue
            resolve(src); resolve(i["dest"])
            dest = i["dest"]
            if os.path.normcase(src) != os.path.normcase(dest):
                os.makedirs(os.path.dirname(dest), exist_ok=True); dest = O.unique(dest)
                to_bin = bool(o.get("delete_to") and os.path.normcase(dest).startswith(os.path.normcase(o["delete_to"])))
                # WARNING: the emulator may be playing it: copy, the old one waits
                if live and not to_bin:
                    shutil.copy2(src, dest); kept_old.append(src)
                else:
                    # WARNING: shutil.move copies a file it can't rename and then can't delete the old one: two full files
                    if not in_use.free(src): raise PermissionError(13, "in use", src)
                    shutil.move(src, dest); moved.append([src, dest])
                if not to_bin: went[src] = dest
                else:
                    # WARNING: where it is now, for the HUB's keys
                    binned += 1; binned_moved += 1; went[src] = dest; binned_srcs.append(src)
                    # WARNING: the emulator plays the kept copy instead
                    if i.get("copy_of"): copies.append((src, i["copy_of"]))
            # WARNING: a resumed Start: this one was finished before the shut-down
            if i.get("convert") and _already_converted(dest, i):
                pass
            # WARNING: after every move: checked, then it takes the original's place
            elif i.get("convert"):
                todo.append((i, src, dest))
            elif i["kind"] == "song": _write_tags(dest, i.get("tags") or {})
        except NotAllowed: problems.append(f"{os.path.basename(src)} (outside the folders I may use)")
        except PermissionError as e:
            waits = in_use.refused_as_in_use(e) and os.path.isfile(src)
            if waits and i["kind"] == "junk":
                # WARNING: an extra copy in use: the program plays the kept one from now on, and this one goes once it is let go
                waits = wait_for(src, originals="move" if o.get("delete_to") else "bin")
                if waits and i.get("copy_of"): copies.append((src, i["copy_of"]))
            elif waits and i.get("convert"): i["_final"] = os.path.splitext(i["dest"])[0] + "." + i["convert"]; todo.append((i, src, src))
            elif waits: waits = wait_for(src, i["dest"])
            if not waits: problems.append(f"{os.path.basename(src)} (Windows doesn't allow it: {e.strerror or e})")
        except Exception as e:
            log.exception("tidy %s", src); problems.append(f"{os.path.basename(src)} ({e})")
    # WARNING: the renames and moves, before the conversions start
    follow_now(force=True)
    # WARNING: the conversions: as many at once as this computer handles
    if todo:
        from tools import lanes as L
        def work_one(sub, i, dest, lane):
            home = root_of(p, i.get("src") or dest)
            return V.replace_one(sub, dest, i["convert"], "normal", i.get("height"), root=home, originals=o.get("originals", "delete"), **({"final": i["_final"]} if i.get("_final") else {}),
                                 delete_to=o.get("delete_to") or V.delete_folder_for(home), share=(0, 1), wait_if_playing=False, lane=lane)
        def ok(i, src, dest, res):
            nonlocal converted, recycled
            out, how = res
            if in_use.is_waiting(src if i.get("_final") else dest):
                in_wait[0] += 1
                if out is None: return
            if i["kind"] == "song": _write_tags(out, i.get("tags") or {})
            converted += 1; recycled += 1; went[src] = out
            follow_now()
        def bad(i, src, dest, e):
            if isinstance(e, V.ConvertError):
                log.warning("[ORGANIZER KEPT] %s was not converted: %s", dest, e)
                problems.append(f"{os.path.basename(dest)} (kept as it was: {e})")
            else: log.error("convert %s", dest, exc_info=e); problems.append(f"{os.path.basename(dest)} ({e})")
        L.run_phase(job, todo, work_one, L.discover(), ok, bad, heights=_height, to=todo[0][0]["convert"])
    removed = []
    for home in roots_of(p):
        removed += empty_folders_out(home, keep=p.get("keep_dirs") or (), junk_to=(lambda x: recycle(x, lib, p)) if o["recycle"] else None,
                                     skip=o.get("delete_to") or "") or []
    if moved:
        os.makedirs(os.path.dirname(O._log_path()), exist_ok=True)
        with open(O._log_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps({"batch": p["id"], "at": time.strftime("%Y-%m-%d %H:%M:%S"), "title": "Tidy media", "root": p["root"],
                                "moves": moved, "removed_dirs": removed}) + "\n")
    path = save_report(p)
    where = (f"moved to {o['delete_to']}" if o.get("delete_to") else "sent to the Recycle Bin")
    msg = (f"Done: {len(moved) - binned_moved} moved and renamed"
           + (f", {converted} converted" if converted else "") + (" (each copy checked, then its original " + ("moved to the delete folder)" if o.get("originals") == "move" else "deleted)") if converted else "")
           + (f", {in_wait[0]} in use right now: {'each takes its' if in_wait[0] != 1 else 'it takes its'} new place by itself as soon as nothing has the old file open" if in_wait[0] else "")
           + (f", {binned} extra cop{'ies' if binned != 1 else 'y'} and leftovers {where}" if binned else "")
           + (f", {cleaned} clean-up file{'s' * (cleaned != 1)} deleted" if cleaned else "") + ".")
    try:
        from tools import retro_tv_link
        if kept_old: retro_tv_link.hold(kept_old, o.get("delete_to") or "", root_of(p, kept_old[0]))
        msg += retro_tv_link.follow(list(went.items()) + _folder_moves(went, removed, copies, binned_srcs)
                                    + [[a, went.get(b, b), "copy"] for a, b in copies])
    except Exception: log.exception("retro tv link")
    try:
        # WARNING: owner 2026-12-18: every video the run named or moved has its show's or movie's facts (rating, audience, cast names) in the HUB before captions are made for it.
        from tools import title_facts
        title_facts.note_videos_later([b for b in went.values() if os.path.splitext(b)[1].lower() in M.VIDEO and os.path.isfile(b)])
    except Exception: log.exception("title facts")
    if problems: msg += f" {len(problems)} problem{'s' * (len(problems) != 1)}: " + "; ".join(problems)
    job.percent = 100; job.message = msg; p["result"] = msg; p["report_file"] = path
    return msg + f" Report: {path}"

def roots_of(p):
    """The folders a run organizes: its "roots" (owner 2026-12-20, several folders added on the Organize page), or its one "root"."""
    out = [r for r in (p.get("roots") or []) if r]
    return out or ([p["root"]] if p.get("root") else [])

def root_of(p, path):
    """The folder of the run that holds `path` (the deepest one), else the run's first folder."""
    best = ""
    n = os.path.normcase(os.path.normpath(str(path or "")))
    for r in roots_of(p):
        rn = os.path.normcase(os.path.normpath(r))
        if (n == rn or n.startswith(rn.rstrip("\\/") + os.sep)) and len(rn) > len(best):
            best = r
    return best or p.get("root") or ""

def save_report(p):
    out = os.path.join(os.path.expanduser("~"), "Documents", "Retro TV Organizer Reports")
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, f"Tidy media {time.strftime('%Y-%m-%d %H%M')}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("Tidy media: " + p["root"] + "\n\n" + summary(p) + "\n\n" + "\n\n".join(p["report"]) + "\n\nWhat went where:\n" + "\n".join(lines(p)) + "\n")
        if p.get("result"): f.write("\n" + p["result"] + "\n")
    return path


B = lambda d: {"type": "boolean", "description": d}
