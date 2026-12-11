"""
scrapers.py: the Scrapers tab's work (owner 2026-12-09: "we are moving all scrappers to this app so that all media organization including images
are off app, in their own organizer" and "base it off of what we already had build in the retro tv emulator"). Nothing here draws.

    Games     every game of the Retro TV Emulator (its own game list, game_library), box art from Libretro Thumbnails (its own cover_art),
              kept as main/images/boxart/<CONSOLE>/<game name>.png
    Videos    a poster for each video of a folder from TMDB (your key, config/.env TMDB_API_KEY) and TVmaze (no key), kept as
              main/images/boxart/DVDs/<video name>.png
    Captions  a caption file for each video of a folder that has none, from SubDL (your key, config/.env SUBDL_API_KEY), kept beside the
              video with its name (Show S01E01.srt), the way the emulator finds captions
    Music     a cover for each CD the emulator's CD player plays (owner 2026-12-09: "a scrap for cd cover art for those albums"): a
              backed-up CD (a folder of songs) gets main/images/boxart/CDs/<its folder's name>.png, a real CD in a drive is looked up by
              its disc ID and gets boxart/CDs/<Artist - Album>.png (written down in boxart/CDs/discs.json); from MusicBrainz and the Cover
              Art Archive (no key)

A cover or caption that surely belongs to its file is taken by Start Scan; the rest wait for Search By Hand. Rename gives a file a new name on
disk (and its cover and the emulator's saved places follow, retro_tv_link.follow), so the next search finds it.
"""
import io, json, os, re, time, urllib.error, urllib.parse, urllib.request, zipfile
import config as C, logs

log = logs.get(__name__)
UA = "RetroTVEmulator-MediaOrganizer"
TMDB = "https://api.themoviedb.org/3"
TMDB_PICTURE = "https://image.tmdb.org/t/p/w500"
TVMAZE = "https://api.tvmaze.com"
SUBDL = "https://api.subdl.com/api/v1/subtitles"
SUBDL_FILES = "https://dl.subdl.com"
TIMEOUT = 20
MUSICBRAINZ = "https://musicbrainz.org/ws/2"
COVER_ART_ARCHIVE = "https://coverartarchive.org"
# NOTE: MusicBrainz asks every program to name itself and a way to reach its maker, and to ask no more than once a second.
MB_UA = "RetroTVEmulator-MediaOrganizer/1.0 ( https://github.com/StevenCLewis111/RetroTVEmulator )"
MB_GAP_SECONDS = 1.1
CAPTION_TYPES = (".srt", ".vtt", ".ass", ".ssa", ".sub", ".smi")


class Limit(Exception):
    """the source said its limit for today is reached (or turned the key away): the scan stops, what it found so far is kept"""


# ---------------------------------------------------------------- the emulator this Organizer belongs to
def project():
    from tools import retro_tv_link
    return retro_tv_link.project()

def main_dir():
    import media
    base = project()
    return media.main_dir_for_base(base) if base else ""

def app_settings():
    """the emulator's saved settings (its config), read only"""
    try:
        with open(os.path.join(project(), "retro_config.json"), encoding="utf-8") as f: return (json.load(f) or {}).get("config") or {}
    except (OSError, ValueError) as e:
        log.info("the emulator's settings could not be read: %s", e); return {}

def _get(url, headers=None, raw=False):
    req = urllib.request.Request(url, headers=dict({"User-Agent": UA, "Accept": "application/json"}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = r.read()
    return data if raw else json.loads(data.decode("utf-8", "replace"))

def _wait():
    try:
        import speed; time.sleep(speed.lookup_gap())
    except Exception: time.sleep(0.4)

def picture_png(data):
    """any picture's bytes as PNG bytes (covers are kept as PNG whatever they came as)"""
    from PIL import Image
    im = Image.open(io.BytesIO(data)); im.load()
    out = io.BytesIO(); im.convert("RGBA").save(out, "PNG"); return out.getvalue()

def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = path + ".part"
    with open(part, "wb") as f: f.write(data)
    os.replace(part, path)

def rename_file(path, new_stem):
    """gives a file a new name (same folder, same type); its cover and the emulator's saved places follow. The new path, or None."""
    new_stem = re.sub(r'[<>:"/\\|?*]', "", str(new_stem)).strip(" .")
    if not new_stem or not os.path.isfile(path): return None
    new = os.path.join(os.path.dirname(path), new_stem + os.path.splitext(path)[1])
    if os.path.normcase(new) == os.path.normcase(path): return path
    if os.path.exists(new): log.info("not renamed: %s is already there", new); return None
    os.rename(path, new)
    log.info("renamed for the scrapers: %s -> %s", path, new)
    try:
        from tools import retro_tv_link; retro_tv_link.follow([[path, new]])
    except Exception: log.exception("the emulator's saved places after a rename")
    return new


# ---------------------------------------------------------------- Games
def consoles():
    """the game consoles that have a Libretro Thumbnails name, in the emulator's order"""
    import game_library, cover_art
    return [c for c in game_library.GAME_CONSOLES if cover_art.LIBRETRO_SYSTEMS.get(c)]

def console_label(console):
    import game_library
    return game_library.CONSOLE_LABELS.get(console, console)

def _archive_ok(path, console):
    """an archive is kept for a console when it holds that console's files (a .zip is looked inside; a .7z or .rar is kept, as the emulator does when it cannot look inside)"""
    import zipfile, game_library
    if not path.lower().endswith(".zip"): return True
    real = [e for e in game_library.ROM_EXTENSIONS.get(console, []) if e not in (".zip", ".7z", ".rar")]
    if not real: return True
    try:
        with zipfile.ZipFile(path) as z: return any(os.path.splitext(n)[1].lower() in real for n in z.namelist())
    except (OSError, zipfile.BadZipFile): return True

def sort_folder(folder, progress=lambda done, total: None, stop=lambda: False):
    """START SCAN: the folder's ROMs sorted to their consoles exactly as the emulator's Scan For Roms sorts them (game_library.find_roms_by_console), kept for the Scrapers tab; returns {console: number of ROMs}"""
    # WARNING: owner 2026-12-10: "adding a folder would scrap roms for each console to scrape for images. should use the same as when add roms sorts the roms"; the emulator's own lists are not changed (its Scan For Roms adds them there).
    import game_library
    found, _silent = game_library.find_roms_by_console(folder, progress_cb=progress, cancel_cb=stop, archive_ok=_archive_ok)
    kept = dict(C.get("scrapers.found_roms") or {})
    for console, paths in found.items():
        kept[console] = sorted(set(kept.get(console, [])) | set(paths))
    C.set("scrapers.found_roms", kept)
    folders = [f for f in (C.get("scrapers.rom_folders") or []) if os.path.normcase(f) != os.path.normcase(folder)] + [folder]
    C.set("scrapers.rom_folders", folders)
    return {c: len(p) for c, p in found.items()}

def folder_known(folder):
    """True when the folder's ROMs are already known: START SCAN found them here, or it is the folder the emulator's Scan For Roms looked in (its ROMs are in the emulator's lists)"""
    if not folder: return False
    n = os.path.normcase(os.path.normpath(folder))
    mine = [os.path.normcase(os.path.normpath(f)) for f in (C.get("scrapers.rom_folders") or [])]
    theirs = str((app_settings().get("fe_last_cwd") or {}).get("scan_for_roms") or "")
    return n in mine or bool(theirs) and n == os.path.normcase(os.path.normpath(theirs))

def last_folder():
    """the folder ADD FOLDER starts with: the last one added here, else the one the emulator's Scan For Roms last looked in, else "" """
    mine = C.get("scrapers.rom_folders") or []
    if mine: return mine[-1]
    return str((app_settings().get("fe_last_cwd") or {}).get("scan_for_roms") or "")

def games(scope, with_ignored=False):
    """(console, game name, ROM path) of every game of the consoles in scope: the emulator's own list (its ROM folders and the ROMs added by hand) and the ROMs ADD FOLDER sorted, one entry per game name a console; the ignored ones only with with_ignored"""
    import game_library
    cfg = app_settings()
    manual = {k: list(v or []) for k, v in (cfg.get("console_roms_manual") or {}).items()}
    for console, paths in (C.get("scrapers.found_roms") or {}).items():
        manual[console] = manual.get(console, []) + [p for p in paths if os.path.isfile(p)]
    return game_library.games(main_dir(), scope, cfg.get("console_rom_dir") or {}, manual, with_ignored=with_ignored)

def games_ignored():
    """True while a game is ignored: Games' START SCAN stays lit so it can list them again"""
    import ignored_media
    return ignored_media.any_ignored(main_dir(), games_only=True)

def bring_back_games():
    """START SCAN: every ignored game still found (in the folders START SCAN sorted, Retro TV's ROM folders or its ROMs added by hand) is listed again here and in Retro TV's list; returns how many came back"""
    import ignored_media
    back = ignored_media.bring_back_games(main_dir(), [(g[0], g[1]) for g in games(consoles(), with_ignored=True)])
    if back: log.info("START SCAN listed %d ignored game(s) again", back)
    return back

def _bring_back_paths(found):
    import ignored_media
    back = ignored_media.bring_back_paths(main_dir(), found)
    if back: log.info("START SCAN listed %d ignored item(s) again", back)
    return back

def consoles_with_games():
    """the consoles ROMs were found for (on or off in the emulator), in the emulator's order"""
    # WARNING: owner 2026-12-10: "it only shows consoles for the roms it finds. that way if you add more roms for other consoles and scrap it will show up when needed. so if a console is off but it finds roms for it, they will show up".
    have = {g[0] for g in games(consoles())}
    return [c for c in consoles() if c in have]

def game_cover(console, game):
    """the cover a game has (main/images/boxart/<CONSOLE>/<game name>.png), or "" """
    import cover_art
    p = cover_art.cover_path(main_dir(), console, game)
    return p if p and os.path.isfile(p) else ""

def game_has_cover(console, game):
    import cover_art
    return cover_art.has_cover(main_dir(), console, game)

def games_for_search(scope):
    """every game of the scope for Search By Hand: the ones with no cover first (so a cover can still be changed)"""
    found = games(scope)
    return [g for g in found if not game_has_cover(g[0], g[1])] + [g for g in found if game_has_cover(g[0], g[1])]

# WARNING: owner 2026-12-10: "add a spot above the list where the name selected or being scrapped lives. with a tag next to it in the list below that says to the right of it in red text not found. you can click on it and rename it right above the list and hit a button to the right of that name that says scrape": the games a scrape could not find are kept (scrapers.not_found) until one gets its cover.
def _nf_key(console, game): return "%s|%s" % (console, game)

def not_found(console, game):
    """True when a scrape looked for this game's cover and found none (and it still has none)"""
    return _nf_key(console, game) in set(C.get("scrapers.not_found") or [])

def _mark(console, game, missing):
    keep = set(C.get("scrapers.not_found") or [])
    (keep.add if missing else keep.discard)(_nf_key(console, game))
    C.set("scrapers.not_found", sorted(keep))

def scrape_one(console, game, words):
    """SCRAPE beside the name box: the cover of one game looked up by the words typed (the game's own name, or one changed to find it); True when it got one"""
    import cover_art
    names = cover_art.box_art_names(main_dir(), console)
    pick, _close = cover_art.sure_match(names, words)
    if not pick:
        best = cover_art.best_matches(names, words)
        pick = best[0] if best else None
    ok = bool(pick) and give_game_cover(console, game, name=pick)
    _mark(console, game, not ok)
    return ok

def own_game_cover(console, game, image_path):
    """CHANGE / NOT FOUND: a saved picture copied in as the game's cover; True when it was"""
    ok = give_game_cover(console, game, image_path=image_path)
    if ok: _mark(console, game, False)
    return ok

def scan_games(scope, progress=lambda done, total: None, stop=lambda: False, current=lambda console, game: None):
    """SCRAPE: every game of the scope with no cover gets the box art that surely is its own; current(console, game) is told each game as it is looked for. (done, not, {(console, game): close names})"""
    import cover_art
    main = main_dir(); todo = cover_art.games_without_cover(main, games(scope))
    done = missed = 0; unsure = {}; names = {}
    progress(0, len(todo))
    for i, (console, game, _path) in enumerate(todo):
        if stop(): break
        current(console, game)
        if console not in names: names[console] = cover_art.box_art_names(main, console)
        pick, close = cover_art.sure_match(names[console], game)
        if pick and cover_art.fetch_cover(main, console, game, pick): done += 1; _mark(console, game, False)
        else:
            missed += 1; _mark(console, game, True)
            if not pick and close: unsure[(console, game)] = close
        progress(i + 1, len(todo))
    log.info("Scrapers, Games: %d cover(s) given, %d not (%d waiting in Search By Hand)", done, missed, len(unsure))
    return done, missed, unsure

def search_games(console, words):
    import cover_art
    return cover_art.best_matches(cover_art.box_art_names(main_dir(), console), words)

def game_picture(console, name):
    import cover_art
    return cover_art.box_art_bytes(console, name)

def give_game_cover(console, game, name=None, data=None, image_path=None):
    """the game's cover: a Libretro box art by name, picture bytes, or a picture of your own from the computer"""
    import cover_art
    if image_path:
        with open(image_path, "rb") as f: data = picture_png(f.read()); name = "own image " + os.path.basename(image_path)
    if data is None and name: data = cover_art.box_art_bytes(console, name)
    return bool(data) and cover_art.save_cover(main_dir(), console, game, data, name or "")

def rename_game(console, game, rom_path, new_name):
    """the ROM gets the new name on disk; its cover takes the new game name. (new path, new game name) or None"""
    import cover_art, game_library
    new = rename_file(rom_path, new_name)
    if not new: return None
    new_game = game_library.clean_rom_name(os.path.splitext(os.path.basename(new))[0])
    old_cover, new_cover = cover_art.cover_path(main_dir(), console, game), cover_art.cover_path(main_dir(), console, new_game)
    if os.path.isfile(old_cover) and not os.path.exists(new_cover):
        try: os.replace(old_cover, new_cover)
        except OSError as e: log.warning("the cover of %s keeps its old name: %s", game, e)
    return new, new_game

def clear_game_covers():
    import cover_art
    return cover_art.clear_all(main_dir())


# ---------------------------------------------------------------- Videos
def videos(folder):
    """every video the emulator plays in the folder and its folders, by name"""
    import media as app_media
    exts = tuple(app_media.VIDEO_DISPLAY_EXTS)
    out = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "$")))
        out += [os.path.join(root, f) for f in sorted(files) if f.lower().endswith(exts)]
    return out

def video_cover(path):
    import cover_art
    return cover_art.video_cover_path(main_dir(), path)

def videos_for_search(folder):
    found = videos(folder)
    return [v for v in found if not os.path.isfile(video_cover(v))] + [v for v in found if os.path.isfile(video_cover(v))]

def what_video(path):
    """(kind 'movie' or 'episode', title, year, season, episode) read from the file name the Organizer's way"""
    from tools import media
    p = media.parse(path) or {}
    eps = p.get("episodes") or []
    return (p.get("kind") or "movie", p.get("title") or os.path.splitext(os.path.basename(path))[0], p.get("year"), p.get("season"),
            eps[0] if eps else None)

def _norm(text): return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()

def search_videos(words, kind=None, year=None, sources=("tmdb", "tvmaze")):
    """posters for the words: [{source, title, year, kind, picture}] (TMDB movies and shows with your key, TVmaze shows)"""
    words = str(words or "").strip(); out = []
    if not words: return out
    q = urllib.parse.quote(words)
    if "tmdb" in sources and C.env("TMDB_API_KEY"):
        key = C.env("TMDB_API_KEY")
        for what in (("movie", "tv") if kind is None else (("tv",) if kind == "episode" else ("movie",))):
            url = f"{TMDB}/search/{what}?query={q}" + (f"&year={year}" if year and what == "movie" else "")
            try:
                data = _get(url, {"Authorization": f"Bearer {key}"}) if len(key) > 60 else _get(f"{url}&api_key={urllib.parse.quote(key)}")
            except Exception as e:
                log.info("TMDB search %r: %s", words, e); data = {}
            for r in (data or {}).get("results") or []:
                if not r.get("poster_path"): continue
                out.append({"source": "tmdb", "title": r.get("title") or r.get("name") or "", "kind": "movie" if what == "movie" else "episode",
                            "year": int((r.get("release_date") or r.get("first_air_date") or "0")[:4] or 0) or None,
                            "picture": TMDB_PICTURE + r["poster_path"]})
            _wait()
    if "tvmaze" in sources and kind != "movie":
        try: data = _get(f"{TVMAZE}/search/shows?q={q}")
        except Exception as e: log.info("TVmaze search %r: %s", words, e); data = []
        for hit in data or []:
            s = hit.get("show") or {}
            img = (s.get("image") or {}).get("original") or (s.get("image") or {}).get("medium")
            if img: out.append({"source": "tvmaze", "title": s.get("name") or "", "kind": "episode",
                                "year": int((s.get("premiered") or "0")[:4] or 0) or None, "picture": img})
        _wait()
    return out

def sure_video(results, title, year=None):
    """the one result that surely is the video: the same name (and the same year when both have one), and only one such"""
    same = [r for r in results if _norm(r["title"]) == _norm(title) and (not year or not r.get("year") or r["year"] == year)]
    return same[0] if len({(r["title"].lower(), r.get("year")) for r in same}) == 1 else None

def video_picture(result):
    try: return _get(result["picture"], raw=True)
    except Exception as e: log.info("poster %s: %s", result.get("picture"), e); return None

def give_video_cover(path, result=None, data=None, image_path=None):
    if image_path:
        with open(image_path, "rb") as f: data = f.read()
    if data is None and result: data = video_picture(result)
    if not data: return False
    try: _write(video_cover(path), picture_png(data))
    except Exception as e: log.warning("the cover of %s could not be kept: %s", path, e); return False
    log.info("cover kept for %s", path); return True

def scan_videos(folder, progress=lambda done, total: None, stop=lambda: False, sources=("tmdb", "tvmaze")):
    """Start Scan: every video of the folder with no cover gets the poster that surely is its own. (done, not, {path: results})"""
    todo = [v for v in videos(folder) if not os.path.isfile(video_cover(v))]
    done = missed = 0; unsure = {}; asked = {}
    progress(0, len(todo))
    for i, path in enumerate(todo):
        if stop(): break
        kind, title, year, _s, _e = what_video(path)
        key = (kind, _norm(title), year)
        if key not in asked: asked[key] = search_videos(title, kind, year, sources)
        pick = sure_video(asked[key], title, year)
        if pick and give_video_cover(path, pick): done += 1
        else:
            missed += 1
            if asked[key]: unsure[path] = asked[key]
        progress(i + 1, len(todo))
    log.info("Scrapers, Videos: %d cover(s) given, %d not", done, missed)
    return done, missed, unsure


# ---------------------------------------------------------------- Music (CD covers: MusicBrainz and the Cover Art Archive)
_mb_last = [0.0]

def _mb(path):
    """one MusicBrainz web service answer (JSON), at most one ask a second"""
    wait = MB_GAP_SECONDS - (time.time() - _mb_last[0])
    if wait > 0: time.sleep(wait)
    try: return _get(MUSICBRAINZ + path + ("&" if "?" in path else "?") + "fmt=json", headers={"User-Agent": MB_UA})
    finally: _mb_last[0] = time.time()

def disc_drives():
    """the drives that hold an audio CD now (Track01.cda and on)"""
    import string, cd_audio
    out = []
    for letter in string.ascii_uppercase[2:]:
        root = letter + ":\\"
        if os.path.exists(root) and cd_audio.disc_tracks(root): out.append(root)
    return out

def cds(folder):
    """every backed-up CD (a folder of songs) under the folder"""
    import cd_audio
    return cd_audio.albums_under(folder)

def cd_cover(target):
    """where a CD's cover is: a folder's boxart/CDs/<folder name>.png; a drive's the one written down for its disc, or None"""
    import cd_audio
    return cd_audio.cover_path_for(main_dir(), target)

def cd_has_cover(target):
    path = cd_cover(target)
    return bool(path) and os.path.isfile(path)

def cds_for_search(folder):
    """the discs in the drives, then the folder's CDs: the ones with no cover first"""
    found = disc_drives() + (cds(folder) if folder else [])
    return [c for c in found if not cd_has_cover(c)] + [c for c in found if cd_has_cover(c)]

def cd_label(target):
    import cd_audio
    root = cd_audio.drive_root(target)
    return ("Audio CD (%s)" % root.rstrip("\\")) if root else cd_audio.album_name(target)

def what_cd(folder):
    """(artist, album) of a backed-up CD: its first song's album artist and album tags, else the folder's name ('Artist - Album', or the
    folder above as the artist)"""
    import cd_audio
    songs = cd_audio.folder_songs(folder)
    try:
        import mutagen
        f = mutagen.File(songs[0], easy=True) if songs else None
        tags = (f.tags if f is not None else None) or {}
        g = lambda k: (tags.get(k) or [""])[0].strip()
        if g("album"): return g("albumartist") or g("artist"), g("album")
    except Exception as e: log.info("the tags of %s could not be read: %s", folder, e)
    name = cd_audio.album_name(folder)
    if " - " in name:
        artist, album = name.split(" - ", 1); return artist.strip(), album.strip()
    parent = os.path.basename(os.path.dirname(str(folder).rstrip("\\/")))
    return (parent if parent.lower() not in ("music", "cds", "cd backups", "albums") else ""), name

def _cd_result(group, artist=None):
    credit = group.get("artist-credit") or []
    who = artist or "".join((c.get("name") or (c.get("artist") or {}).get("name") or "") + (c.get("joinphrase") or "") for c in credit)
    date = group.get("first-release-date") or group.get("date") or ""
    return {"title": group.get("title") or "", "artist": who.strip(), "year": int(date[:4]) if date[:4].isdigit() else None,
            "picture": COVER_ART_ARCHIVE + "/release-group/" + group["id"] + "/front-500"}

def search_cds(words, artist=None):
    """album covers for the words (and the artist, when known): [{title, artist, year, picture}], MusicBrainz's best matches first"""
    words = str(words or "").strip()
    if not words: return []
    q = 'releasegroup:"%s"' % words.replace('"', "")
    if artist: q += ' AND artist:"%s"' % str(artist).replace('"', "")
    try: data = _mb("/release-group?limit=15&query=" + urllib.parse.quote(q))
    except Exception as e: log.info("MusicBrainz search %r: %s", words, e); return []
    return [_cd_result(g) for g in data.get("release-groups") or [] if g.get("id")]

def lookup_disc(root):
    """a real CD's album from its disc ID: [{title, artist, year, picture}] (one per album MusicBrainz knows the disc from), [] when unknown"""
    import cd_audio
    the_id = cd_audio.disc_id_for(root)
    if not the_id: return []
    try: data = _mb("/discid/" + the_id + "?inc=artist-credits+release-groups+recordings")
    except urllib.error.HTTPError as e:
        if e.code != 404: log.info("MusicBrainz disc %s: %s", the_id, e)
        return []
    except Exception as e: log.info("MusicBrainz disc %s: %s", the_id, e); return []
    out, seen = [], set()
    for release in data.get("releases") or []:
        group = release.get("release-group") or {}
        if group.get("id") and group["id"] not in seen:
            seen.add(group["id"]); group = dict(group, **{"artist-credit": release.get("artist-credit") or group.get("artist-credit")})
            result = _cd_result(group)
            # WARNING: owner 2026-12-09: the CD player shows the song's name; a real CD's song names come from the medium this disc is.
            medium = next((m for m in release.get("media") or [] if any(d.get("id") == the_id for d in m.get("discs") or [])),
                          (release.get("media") or [{}])[0])
            result["tracks"] = [t.get("title") or "" for t in sorted(medium.get("tracks") or [], key=lambda t: t.get("position") or 0)]
            out.append(result)
    return out

def sure_cd(results, artist, album):
    """the one result that surely is the CD: the same album name (and artist, when known), and only one such album"""
    same = [r for r in results if _norm(r["title"]) == _norm(album) and (not artist or not r["artist"] or _norm(r["artist"]) == _norm(artist))]
    return same[0] if len({(_norm(r["title"]), _norm(r["artist"])) for r in same}) == 1 else None

def cd_picture(result):
    try: return _get(result["picture"], raw=True)
    except Exception as e: log.info("CD cover %s: %s", result.get("picture"), e); return None

def give_cd_cover(target, result=None, data=None, image_path=None):
    """the CD's cover: a found album's picture, picture bytes, or a picture of your own; a real CD's is named after its album and its disc
    ID written down so the emulator finds it"""
    import cd_audio
    if image_path:
        with open(image_path, "rb") as f: data = f.read()
    if data is None and result: data = cd_picture(result)
    if not data: return False
    root = cd_audio.drive_root(target)
    try:
        if root:
            the_id = cd_audio.disc_id_for(root)
            if not the_id: return False
            name = re.sub(r'[<>:"/\\|?*]', "", ("%s - %s" % (result["artist"], result["title"])) if result else ("Audio CD " + the_id)).strip(" .")
            path = os.path.join(main_dir(), "images", "boxart", cd_audio.COVER_FOLDER, name + ".png")
            _write(path, picture_png(data))
            cd_audio.remember_disc(main_dir(), the_id, name, (result or {}).get("artist", ""), (result or {}).get("title", ""), (result or {}).get("tracks") or ())
        else:
            _write(cd_audio.album_cover_path(main_dir(), target), picture_png(data))
    except Exception as e: log.warning("the cover of %s could not be kept: %s", target, e); return False
    log.info("cover kept for the CD %s", target); return True

def scan_cds(folder, progress=lambda done, total: None, stop=lambda: False):
    """Start Scan: the discs in the drives and every CD of the folder with no cover get the album cover that surely is theirs. (done, not,
    {target: results})"""
    todo = [c for c in disc_drives() + (cds(folder) if folder else []) if not cd_has_cover(c)]
    done = missed = 0; unsure = {}
    progress(0, len(todo))
    import cd_audio
    for i, target in enumerate(todo):
        if stop(): break
        if cd_audio.drive_root(target):
            results = lookup_disc(target); pick = results[0] if len(results) == 1 else None
        else:
            artist, album = what_cd(target); results = search_cds(album, artist or None); pick = sure_cd(results, artist, album)
        if pick and give_cd_cover(target, pick): done += 1
        else:
            missed += 1
            if results: unsure[target] = results
        progress(i + 1, len(todo))
    log.info("Scrapers, Music: %d CD cover(s) given, %d not", done, missed)
    return done, missed, unsure


# ---------------------------------------------------------------- Captions (SubDL)
def has_captions(path):
    """a caption file beside the video with its name (Show S01E01.srt, Show S01E01.en.srt), the emulator's own rule"""
    stem = os.path.splitext(os.path.basename(path))[0].lower(); folder = os.path.dirname(path)
    try: names = os.listdir(folder)
    except OSError: return False
    for n in names:
        low = n.lower(); base, ext = os.path.splitext(low)
        if ext in CAPTION_TYPES and (base == stem or base.rsplit(".", 1)[0] == stem): return True
    return False

def videos_for_captions(folder):
    found = videos(folder)
    return [v for v in found if not has_captions(v)] + [v for v in found if has_captions(v)]

def search_captions(words, kind=None, season=None, episode=None, year=None):
    """caption files for the words from SubDL: [{title, release, url}] (English)"""
    key = C.env("SUBDL_API_KEY")
    if not key or not str(words or "").strip(): return []
    params = {"api_key": key, "film_name": str(words).strip(), "languages": "EN", "subs_per_page": 30}
    if kind: params["type"] = "tv" if kind == "episode" else "movie"
    if season: params["season_number"] = season
    if episode: params["episode_number"] = episode
    if year and kind == "movie": params["year"] = year
    try: data = _get(SUBDL + "?" + urllib.parse.urlencode(params))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429): raise Limit(f"SubDL said {e.code}")
        log.info("SubDL search %r: %s", words, e); return []
    except Exception as e: log.info("SubDL search %r: %s", words, e); return []
    finally: _wait()
    if data.get("status") is False:
        why = str(data.get("error") or data.get("message") or "")
        if re.search(r"limit|quota|api key|apikey", why, re.I): raise Limit(why)
        return []
    out = []
    for s in data.get("subtitles") or []:
        if s.get("url"): out.append({"title": s.get("name") or "", "release": s.get("release_name") or s.get("name") or "", "url": SUBDL_FILES + s["url"]})
    return out

def give_captions(path, result):
    """downloads the caption zip and keeps its best caption file beside the video with the video's name"""
    try: data = _get(result["url"], raw=True)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429): raise Limit(f"SubDL said {e.code}")
        log.info("captions %s: %s", result["url"], e); return False
    except Exception as e: log.info("captions %s: %s", result["url"], e); return False
    finally: _wait()
    try: z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        log.info("captions %s: not a zip", result["url"]); return False
    names = [n for n in z.namelist() if os.path.splitext(n)[1].lower() in CAPTION_TYPES]
    if not names: return False
    _k, _t, _y, season, episode = what_video(path)
    code = re.compile(rf"(?i)s0*{season}e0*{episode}\b|\b{season}x0*{episode}\b") if season and episode else None
    names.sort(key=lambda n: (0 if code and code.search(n) else 1, 0 if n.lower().endswith(".srt") else 1, len(n)))
    best = names[0]
    dest = os.path.join(os.path.dirname(path), os.path.splitext(os.path.basename(path))[0] + os.path.splitext(best)[1].lower())
    if os.path.exists(dest): return False
    _write(dest, z.read(best))
    # WARNING: owner 2026-12-09: "make sure they are the right ones, and line up with the words bc of differences in length of files"; each caption file is heard against its video (caption_check) and turned away, or its times put right.
    verdict = check_captions(path, dest)
    if verdict.get("right") is False:
        try: os.remove(dest)
        except OSError as e: log.warning("the wrong captions %s stay: %s", dest, e)
        log.info("captions turned away for %s (%s): not its words", path, best); return False
    log.info("captions kept for %s (%s)%s", path, best, ", times put right" if verdict.get("fixed") else ""); return True

def check_captions(path, captions_path):
    """the caption file heard against its video (the emulator's caption_check): {"right": True/False/None, "fixed": ...}; None when it cannot be heard"""
    try:
        import caption_check
        from tools import convert
        duration = float((convert.probe(path) or {}).get("duration") or 0)
        return caption_check.check(path, captions_path, duration)
    except Exception as e:
        log.warning("captions %s could not be checked: %s", captions_path, e); return {"right": None}

def caption_tries(results, path):
    """the caption files to try for a video, best first: the one that surely names it, then the rest, CAPTION_CHECK_TRIES of them"""
    try:
        import performance_governor as G; n = G.CAPTION_CHECK_TRIES
    except Exception: n = 3
    sure = sure_caption(results, path)
    return ([sure] if sure else []) + [r for r in results if r is not sure][:max(0, n - (1 if sure else 0))]

def sure_caption(results, path):
    """the caption that surely is the video's: for an episode one naming its season and episode, for a movie one naming its title"""
    kind, title, _y, season, episode = what_video(path)
    for r in results:
        text = r["release"] + " " + r["title"]
        if kind == "episode" and season and episode and re.search(rf"(?i)s0*{season}e0*{episode}\b|\b{season}x0*{episode}\b", text): return r
        if kind == "movie" and _norm(title) and _norm(title) in _norm(text): return r
    return None

def scan_captions(folder, progress=lambda done, total: None, stop=lambda: False):
    """Start Scan: every video of the folder with no captions gets the caption file that surely is its own. (done, not, {path: results}, stopped by the limit)"""
    todo = [v for v in videos(folder) if not has_captions(v)]
    done = missed = 0; unsure = {}; limited = ""
    progress(0, len(todo))
    for i, path in enumerate(todo):
        if stop(): break
        kind, title, year, season, episode = what_video(path)
        try:
            results = search_captions(title, kind, season, episode, year)
            if any(give_captions(path, r) for r in (caption_tries(results, path) if sure_caption(results, path) else [])): done += 1
            else:
                missed += 1
                if results: unsure[path] = results
        except Limit as e:
            limited = str(e) or "limit"; log.info("Scrapers, Captions: SubDL stopped the scan: %s", limited); break
        progress(i + 1, len(todo))
    log.info("Scrapers, Captions: %d caption file(s) kept, %d not", done, missed)
    return done, missed, unsure, limited


# ---------------------------------------------------------------- the lists the Scrapers tab shows (Games, Videos, Music)
# WARNING: owner 2026-12-10: "it should list all those videos it finds in the scrapper automaticly. you can then ignore the ones you dont want to show up in your dvd list. you can scrape them and then if you turn on cover art in the tv app, it will show those covers", "music will work the same way", and, asked where: "Every drive" (the places the DVD and CD players' This PC shows). An item is (kind, name, target): a game ("<CONSOLE>", game name, ROM path), a video ("DVD", name, file or DVD backup folder or disc drive), a CD ("CD", name, CD folder or disc drive).
def drives():
    """the drives of this computer that answer, optical ones apart: (fixed and other drives, optical drives)"""
    import string, media as app_media
    fixed, optical = [], []
    for letter in string.ascii_uppercase[2:]:
        root = letter + ":\\"
        if not os.path.exists(root): continue
        (optical if app_media.is_optical_drive_root(root) else fixed).append(root)
    return fixed, optical

# WARNING: owner 2026-12-10: "the movies and music are not filling up ... and im 100% sure the scraper is broken. it went not responding and never recovered": START SCAN walked every folder of every drive, Windows and the programs' folders on C:\ included. These folders never hold a viewer's videos or CDs and are not walked (with SCAN_SKIP_FOLDERS and the folders whose name starts with . or $); the list is shared with the program's Cover Art list (media_folders.py).
from media_folders import DRIVE_WALK_SKIP, walk_skips as _walk_skips

# WARNING: owner 2026-12-10: "we are going to need select folder for dvd, cd, in the same sub menu and in the organzier. so that they can limit the folder used to search for movies and music": the DVD FOLDER (Videos, and Captions with it) and CD FOLDER (Music) are the program's own (main/data/media_folders.json); none picked (This PC) is every drive.
def player_folder(player):
    """the folder the DVD or CD player looks in, "" for every drive"""
    import media_folders
    return media_folders.folder(main_dir(), player)

def set_player_folder(player, chosen):
    """saves the folder the DVD or CD player looks in ("" for every drive), for this Organizer and the program alike"""
    import media_folders
    return media_folders.set_folder(main_dir(), player, chosen)

def _search_roots(player):
    """(folders to look through, optical drives to read) for START SCAN: the player's folder alone, else every drive; the discs in the drives always (owner 2026-12-11: "my dvd in the optical drive no longer shows up")"""
    picked = player_folder(player)
    fixed, optical = drives()
    if not picked: return fixed, optical
    if os.path.isdir(picked): return [picked], optical
    log.warning("the %s FOLDER %s is not there; nothing is looked through until it is back or another is picked", player, picked)
    return [], optical

def find_videos(progress=lambda done, total: None, stop=lambda: False, roots=None):
    """START SCAN for Videos: every video the DVD player plays in its DVD FOLDER, or on every drive with none picked (a DVD backup's VIDEO_TS folder is one video: the folder it is in), and the video DVDs in the drives; kept for the list (scrapers.found_videos)"""
    import game_library, media as app_media
    exts = set(app_media.VIDEO_DISPLAY_EXTS) | {".iso", ".vob"}              # (the DVD player's types, game_deck ROM_EXTENSIONS["DVD"])
    fixed, optical = _search_roots("DVD") if roots is None else (list(roots), [])
    found = []
    for n, root in enumerate(fixed):
        if stop(): break
        progress(n, len(fixed))
        for folder, dirs, files in os.walk(root):
            if stop(): break
            if os.path.basename(folder).upper() == "VIDEO_TS":
                found.append(os.path.dirname(folder)); dirs[:] = []; continue
            dirs[:] = [d for d in dirs if not _walk_skips(d)]
            if any(d.upper() == "VIDEO_TS" for d in dirs): continue
            # WARNING: owner 2026-12-11: "why is the dvd player registering a ps2 game as a video": an .iso that is a game disc is left off (media.dvd_player_plays).
            found += [os.path.join(folder, f) for f in files if os.path.splitext(f)[1].lower() in exts and not f.startswith((".", "$"))
                      and app_media.dvd_player_plays(os.path.join(folder, f))]
    for root in optical:
        try:
            if app_media.get_disc_info(root).get("has_video_ts"): found.append(root)
        except Exception as e: log.info("the disc in %s could not be read: %s", root, e)
    progress(len(fixed), len(fixed))
    found = sorted(set(found), key=lambda p: os.path.basename(p.rstrip("\\/")).lower())
    if not stop(): C.set("scrapers.found_videos", found); _bring_back_paths(found)
    return found

def find_cds(progress=lambda done, total: None, stop=lambda: False, roots=None):
    """START SCAN for Music: every backed-up CD (a folder of songs) in the CD FOLDER, or on every drive with none picked, and the audio CDs in the drives; kept for the list (scrapers.found_cds)"""
    import cd_audio
    fixed, _optical = _search_roots("CD") if roots is None else (list(roots), [])
    found = []
    for n, root in enumerate(fixed):
        if stop(): break
        progress(n, len(fixed))
        try: found += list(cd_audio.albums_under(root, skip=_walk_skips))
        except Exception as e: log.info("the CDs on %s could not be listed: %s", root, e)
    if roots is None: found += disc_drives()
    progress(len(fixed), len(fixed))
    found = sorted(set(found), key=lambda p: cd_label(p).lower())
    if not stop(): C.set("scrapers.found_cds", found); _bring_back_paths(found)
    return found

def _ignored_path(path):
    import ignored_media
    return ignored_media.path_ignored(main_dir(), path)

def video_items():
    """the Videos list: what START SCAN found that is still there and was not ignored"""
    out = []
    for p in C.get("scrapers.found_videos") or []:
        if os.path.exists(p) and not _ignored_path(p):
            out.append(("DVD", os.path.splitext(os.path.basename(p.rstrip("\\/")))[0] or p, p))
    return out

def cd_items():
    """the Music list: the CDs START SCAN found that are still there and were not ignored"""
    return [("CD", cd_label(p), p) for p in C.get("scrapers.found_cds") or [] if os.path.exists(p) and not _ignored_path(p)]

def item_cover(item):
    """the cover an item has now, or "" """
    kind, name, target = item
    if kind == "DVD": p = video_cover(target)
    elif kind == "CD": p = cd_cover(target) or ""
    else: return game_cover(kind, name)
    return p if p and os.path.isfile(p) else ""

def item_not_found(item):
    kind, name, target = item
    return not_found(kind, name if kind not in ("DVD", "CD") else target)

def _mark_item(item, missing):
    kind, name, target = item
    _mark(kind, name if kind not in ("DVD", "CD") else target, missing)

def ignore_item(item):
    """IGNORE: the item leaves the Scrapers list and the program's own list"""
    import ignored_media
    kind, name, target = item
    if kind in ("DVD", "CD"): ignored_media.ignore_path(main_dir(), target)
    else: ignored_media.ignore_game(main_dir(), kind, name)

def own_item_cover(item, image_path):
    """CHANGE / NOT FOUND: a saved picture copied in as the item's cover"""
    kind, name, target = item
    ok = (give_video_cover(target, image_path=image_path) if kind == "DVD" else give_cd_cover(target, image_path=image_path) if kind == "CD"
          else give_game_cover(kind, name, image_path=image_path))
    if ok: _mark_item(item, False)
    return ok

def scrape_one_item(item, words, sources=("tmdb", "tvmaze")):
    """SCRAPE beside the name box: one item's cover looked up by the words typed"""
    import cd_audio
    kind, name, target = item
    if kind == "DVD":
        vkind, _t, year, _s, _e = what_video(target)
        results = search_videos(words, vkind, None, sources)
        pick = sure_video(results, words, year) or (results[0] if results else None)
        ok = bool(pick) and give_video_cover(target, pick)
    elif kind == "CD":
        results = lookup_disc(target) if cd_audio.drive_root(target) and not words else search_cds(words)
        ok = bool(results) and give_cd_cover(target, results[0])
    else:
        return scrape_one(kind, name, words)
    _mark_item(item, not ok)
    return ok

def scrape_items(items, progress=lambda done, total: None, stop=lambda: False, current=lambda item: None, sources=("tmdb", "tvmaze")):
    """SCRAPE for Videos and Music: every item with no cover gets the one that surely is its own. (done, not)"""
    import cd_audio
    todo = [it for it in items if not item_cover(it)]
    done = missed = 0; asked = {}
    progress(0, len(todo))
    for i, it in enumerate(todo):
        if stop(): break
        current(it)
        kind, name, target = it
        if kind == "DVD":
            vkind, title, year, _s, _e = what_video(target)
            key = (vkind, _norm(title), year)
            if key not in asked: asked[key] = search_videos(title, vkind, year, sources)
            pick = sure_video(asked[key], title, year)
            ok = bool(pick) and give_video_cover(target, pick)
        else:
            if cd_audio.drive_root(target):
                results = lookup_disc(target); pick = results[0] if len(results) == 1 else None
            else:
                artist, album = what_cd(target); pick = sure_cd(search_cds(album, artist or None), artist, album)
            ok = bool(pick) and give_cd_cover(target, pick)
        done += ok; missed += not ok; _mark_item(it, not ok)
        progress(i + 1, len(todo))
    log.info("Scrapers, %s: %d cover(s) given, %d not", "Videos" if items and items[0][0] == "DVD" else "Music", done, missed)
    return done, missed


# ---------------------------------------------------------------- the list, worked out away from the window
# WARNING: owner 2026-12-10: "it went not responding and never recovered": the list and its CHANGE buttons asked the drives about every item on the window's own thread, again every few seconds while a scan ran. They are worked out here, on the page's list thread, and the window only draws them.
def covers_of(items, stop=lambda: False):
    """{item: its cover path or ""} for the items of a list"""
    out = {}
    for it in items or []:
        if stop(): break
        try: out[tuple(it)] = item_cover(it)
        except Exception as e: log.info("the cover of %s could not be looked for: %s", it[1], e); out[tuple(it)] = ""
    return out

def _video_place(path):
    """(show, season) for a video that is an episode, read from its name and folders without looking it up; (None, None) for a film or anything else"""
    from tools import media
    name = os.path.basename(path.rstrip("\\/")); parent = os.path.basename(os.path.dirname(path.rstrip("\\/")))
    try: p = media._parse_simple(name, parent, path) or {}
    except Exception as e: log.info("the name %s could not be read: %s", name, e); p = {}
    if p.get("kind") != "episode": return None, None
    show = media.show_folder(path) or (p.get("title") or "").strip()
    return (show or None), p.get("season")

def video_tree(items):
    """the Videos and Captions list the way the Organizer's file explorer shows it: films loose, each series a folder of its seasons and
    their episodes. [("item", item) | ("show", name, [("season", number or None, [items]) ...], count) ...], by name"""
    # WARNING: owner 2026-12-10: "they should resemble the file explorer from organizer so that the series are not just a big open list of names".
    shows, loose = {}, []
    for it in items or []:
        show, season = _video_place(it[2])
        if show: shows.setdefault(show, {}).setdefault(season, []).append(it)
        else: loose.append(it)
    rows = [("item", it) for it in loose]
    for show, seasons in shows.items():
        parts = [("season", n, sorted(seasons[n], key=lambda i: i[1].lower())) for n in sorted(seasons, key=lambda n: (n is None, n or 0))]
        rows.append(("show", show, parts, sum(len(p[2]) for p in parts)))
    rows.sort(key=lambda r: (r[1][1] if r[0] == "item" else r[1]).lower())
    return rows

def caption_items():
    """the Captions list: the videos START SCAN found (the same list as Videos), as ("CAPTIONS", name, video); a DVD backup or a disc has no caption file of its own"""
    import media as app_media
    exts = tuple(app_media.VIDEO_DISPLAY_EXTS)
    return [("CAPTIONS", name, target) for _k, name, target in video_items() if target.lower().endswith(exts) and os.path.isfile(target)]

def caption_flags(items, stop=lambda: False):
    """{item: True when the video has its caption file}"""
    out = {}
    for it in items or []:
        if stop(): break
        out[tuple(it)] = has_captions(it[2])
    return out

def scrape_captions_list(items, progress=lambda done, total: None, stop=lambda: False, current=lambda item: None):
    """SCRAPE for Captions: every video of the list with no caption file gets the one that surely is its own. (done, not, {}, stopped by the limit)"""
    todo = [it for it in items if not has_captions(it[2])]
    done = missed = 0; limited = ""
    progress(0, len(todo))
    for i, it in enumerate(todo):
        if stop(): break
        current(it)
        kind, title, year, season, episode = what_video(it[2])
        try:
            results = search_captions(title, kind, season, episode, year)
            ok = any(give_captions(it[2], r) for r in (caption_tries(results, it[2]) if sure_caption(results, it[2]) else []))
        except Limit as e:
            limited = str(e) or "limit"; log.info("Scrapers, Captions: SubDL stopped the scan: %s", limited); break
        done += ok; missed += not ok
        progress(i + 1, len(todo))
    log.info("Scrapers, Captions: %d caption file(s) kept, %d not", done, missed)
    return done, missed, {}, limited

# WARNING: owner 2026-12-10: "if more then one show up there, it adds our left and right arrows from above to each side of the image and a select button below the image so you can pick one": at most this many are fetched to pick from.
CHOICES_MAX = 10

def scrape_choices(item, words, sources=("tmdb", "tvmaze"), stop=lambda: False):
    """SCRAPE beside the name box, for one item: ("given", []) when the one that surely is its own (or the only one found) was kept,
    ("choose", [(match, picture bytes) ...]) when several were found to pick from, ("none", []) when nothing was found"""
    import cd_audio, cover_art
    kind, name, target = item
    words = (words or "").strip()
    if kind == "CAPTIONS":
        vkind, _t, year, season, episode = what_video(target)
        results = search_captions(words, vkind, season, episode, year)
        return ("given", []) if any(give_captions(target, r) for r in caption_tries(results, target)) else ("none", [])
    if kind == "DVD":
        vkind, _t, year, _s, _e = what_video(target)
        results = search_videos(words, vkind, None, sources)
        sure = sure_video(results, words, year)
        picture = video_picture
    elif kind == "CD":
        results = lookup_disc(target) if cd_audio.drive_root(target) and not words else search_cds(words)
        sure = None
        picture = cd_picture
    else:
        names = cover_art.box_art_names(main_dir(), kind)
        sure, _close = cover_art.sure_match(names, words)
        results = cover_art.best_matches(names, words)
        picture = lambda m: game_picture(kind, m)
    if sure or len(results) == 1:
        ok = give_choice(item, sure or results[0])
        _mark_item(item, not ok)
        return ("given" if ok else "none"), []
    choices = []
    for m in results[:CHOICES_MAX]:
        if stop(): break
        data = picture(m)
        if data: choices.append((m, data))
    if len(choices) == 1:
        ok = give_choice(item, *choices[0])
        _mark_item(item, not ok)
        return ("given" if ok else "none"), []
    _mark_item(item, not choices)
    return ("choose" if choices else "none"), choices

def give_choice(item, match, data=None):
    """SELECT under the big picture: the match picked becomes the item's cover"""
    kind, name, target = item
    if kind == "DVD": ok = give_video_cover(target, match, data=data)
    elif kind == "CD": ok = give_cd_cover(target, match, data=data)
    else: ok = give_game_cover(kind, name, name=match, data=data)
    if ok: _mark_item(item, False)
    return ok
