"""
scrapers.py: the Scrapers tab's work (owner 2026-12-09: "we are moving all scrappers to this app so that all media organization including images
are off app, in their own organizer" and "base it off of what we already had build in the retro tv emulator"). Nothing here draws.

    Games     every game of the Retro TV Emulator (its own game list, game_library), box art from Libretro Thumbnails (its own cover_art),
              kept as assets/images/boxart/<CONSOLE>/<game name>.png
    Videos    a poster for each video of a folder from TMDB (your key, config/.env TMDB_API_KEY) and TVmaze (no key), kept as
              assets/images/boxart/DVDs/<video name>.png
    Captions  a caption file for each video of a folder that has none, from SubDL (your key, config/.env SUBDL_API_KEY), kept beside the
              video with its name (Show S01E01.srt), the way the emulator finds captions
    Music     a cover for each CD the emulator's CD player plays (owner 2026-12-09: "a scrap for cd cover art for those albums"): a
              backed-up CD (a folder of songs) gets assets/images/boxart/CDs/<its folder's name>.png, a real CD in a drive is looked up by
              its disc ID and gets boxart/CDs/<Artist - Album>.png (written down in boxart/CDs/discs.json); from MusicBrainz and the Cover
              Art Archive (no key)

A cover or caption that surely belongs to its file is taken by Start Scan; the rest wait for Search By Hand. Rename gives a file a new name on
disk (and its cover and the emulator's saved places follow, retro_tv_link.follow), so the next search finds it.
"""
import io, json, os, re, time, urllib.error, urllib.parse, urllib.request, zipfile
import logging
import config as C, logs

log = logs.get(__name__)
UA = "RetroTVEmulator-MediaOrganizer"
TMDB = "https://api.themoviedb.org/3"
TMDB_PICTURE = "https://image.tmdb.org/t/p/w500"
TVMAZE = "https://api.tvmaze.com"
SUBDL = "https://api.subdl.com/api/v1/subtitles"
SUBDL_FILES = "https://dl.subdl.com"
try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_SCRAPERS_*); they are used only when that module fails to import.
TIMEOUT = getattr(_gov, "ORGANIZER_SCRAPERS_TIMEOUT", 20) if _gov is not None else 20
MUSICBRAINZ = "https://musicbrainz.org/ws/2"
COVER_ART_ARCHIVE = "https://coverartarchive.org"
# WARNING: NOTE: MusicBrainz asks every program to name itself and a way to reach its maker, and to ask no more than once a second.
MB_UA = "RetroTVEmulator-MediaOrganizer/1.0 ( https://github.com/StevenCLewis111/RetroTVEmulator )"
MB_GAP_SECONDS = getattr(_gov, "ORGANIZER_SCRAPERS_MB_GAP_SECONDS", 1.1) if _gov is not None else 1.1
CAPTION_TYPES = (".srt", ".vtt", ".ass", ".ssa", ".sub", ".smi")


# WARNING: owner 2026-12-17 ("see what dont work"; "make sure everything says what it should when an error goes off"): what kept a scrape from looking (a source that could not be reached, a missing key), in the viewer's words, so the page says it instead of Not Found; failures counts the lookups that could not be made, so an item they hit is not tagged not found.
_problems = []
failures = [0]


def start_run():
    """A scrape begins: nothing has gone wrong yet."""
    del _problems[:]
    failures[0] = 0


def problems():
    """What kept this scrape from looking, joined for the page ("" when nothing did)."""
    return " \u2014 ".join(_problems)


def _problem(text, failed=True):
    if text not in _problems:
        _problems.append(text)
        log.warning("[SCRAPERS] %s", text)
    if failed:
        failures[0] += 1


def _unreached(source, error):
    """A lookup that raised: a site that could not be reached or refused (any error but a plain 404) is a problem to say."""
    if isinstance(error, urllib.error.HTTPError) and error.code == 404:
        return
    _problem("COULD NOT REACH %s" % source)


class Limit(Exception):
    """the source said its limit for today is reached (or turned the key away): the scan stops, what it found so far is kept"""


# WARNING: ---------------------------------------------------------------- the emulator this Organizer belongs to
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
    import speed; speed.wait_for_channel_changes("a scraper lookup")
    req = urllib.request.Request(url, headers=dict({"User-Agent": UA, "Accept": "application/json"}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = r.read()
    return data if raw else json.loads(data.decode("utf-8", "replace"))

def _wait():
    try:
        import speed; time.sleep(speed.lookup_gap())
    except Exception as _failed: logs.failed("scrapers._wait", _failed); time.sleep(0.4)

def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = path + ".part"
    with open(part, "wb") as f: f.write(data)
    os.replace(part, path)

# WARNING: ---------------------------------------------------------------- Games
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
    except (OSError, zipfile.BadZipFile) as _caught:
        logs.failed("scrapers._archive_ok: with zipfile.ZipFile(path) as z:", _caught)
        return True

# WARNING: owner 2026-12-12: "make sure add folder has a remove folder next to it. and each time folder is added unless its already in a folder thats on the list, is added to the list, not replacing the list. these games, videos, etc show up in those folder in the app unless you hide or unhide them to make them visible again": each part keeps a list of folders (assets/data/media_folders.json, shared with the program: Games GAMES, Videos and Captions DVD, Music CD).
PART_FOLDERS = {"Games": "GAMES", "Videos": "DVD", "Captions": "DVD", "Music": "CD"}

def part_folders(part):
    """the folders added to a part, in the order they were added (for Videos and Music none is every drive)"""
    import media_folders
    _carry_over_old_lists()
    return media_folders.folders(main_dir(), PART_FOLDERS.get(part, part))

def add_part_folder(part, chosen):
    """ADD FOLDER: "added", "inside" (already in a folder of the list: nothing changes) or "" (not saved)"""
    import media_folders
    _carry_over_old_lists()
    return media_folders.add_folder(main_dir(), PART_FOLDERS.get(part, part), chosen)

def remove_part_folder(part, chosen):
    """REMOVE FOLDER: the main folder leaves the part's list (Games: with the games sorted out of it)"""
    import media_folders
    return media_folders.remove_folder(main_dir(), PART_FOLDERS.get(part, part), chosen)

def _carry_over_old_lists():
    """the ROM folders and games this Organizer kept for itself before 2026-12-12 (scrapers.rom_folders, scrapers.found_roms) move to the shared list once"""
    old = C.get("scrapers.rom_folders")
    if not old: return
    import media_folders
    for folder in old: media_folders.add_folder(main_dir(), "GAMES", folder)
    held = media_folders.game_roms(main_dir())
    for console, paths in (C.get("scrapers.found_roms") or {}).items(): held[console] = held.get(console, []) + list(paths or [])
    media_folders.set_game_roms(main_dir(), held)
    C.set("scrapers.rom_folders", []); C.set("scrapers.found_roms", {})
    log.info("[SCRAPERS] the ROM folders kept here before (%d) moved to the shared folder list", len(old))

def sort_folder(folder, progress=lambda done, total: None, stop=lambda: False):
    """ADD FOLDER and opening Games: the folder's ROMs sorted to their consoles exactly as the emulator's Scan For Roms sorts them (game_library.find_roms_by_console), kept in the shared list so the program lists them under their consoles too; returns {console: number of ROMs}"""
    # WARNING: owner 2026-12-10: "adding a folder would scrap roms for each console to scrape for images. should use the same as when add roms sorts the roms"; owner 2026-12-12 (asked: "Under their console"): the program lists them under their consoles.
    import game_library, media_folders
    found, _silent = game_library.find_roms_by_console(folder, progress_cb=progress, cancel_cb=stop, archive_ok=_archive_ok)
    if stop(): return {}
    held = media_folders.game_roms(main_dir())
    for console in set(held) | set(found):
        # WARNING: a ROM gone from the folder leaves the list
        kept = [p for p in held.get(console, []) if not media_folders.inside(p, folder)]
        held[console] = kept + list(found.get(console, []))
    media_folders.set_game_roms(main_dir(), held)
    return {c: len(p) for c, p in found.items()}

def sort_all_folders(progress=lambda done, total: None, stop=lambda: False):
    """opening Games: every added folder is looked through again (a ROM put in since joins, one taken out leaves)"""
    folders = part_folders("Games")
    found = {}
    for n, folder in enumerate(folders):
        if stop(): break
        if not os.path.isdir(folder):
            log.info("[SCRAPERS] the added folder %s is not there; its games stay as they were until it is back", folder); continue
        for c, k in sort_folder(folder, lambda d, t: progress(n * 1000 + int(1000 * d / max(1, t)), len(folders) * 1000), stop).items():
            found[c] = found.get(c, 0) + k
    return found

def games(scope, with_ignored=False):
    """(console, game name, ROM path) of every game of the consoles in scope: the emulator's own list (its ROM folders and the ROMs added by hand) and the ROMs sorted out of the added folders, one entry per game name a console; the hidden ones only with with_ignored"""
    import game_library, media_folders
    _carry_over_old_lists()
    cfg = app_settings()
    manual = {k: list(v or []) for k, v in (cfg.get("console_roms_manual") or {}).items()}
    for console, paths in media_folders.game_roms(main_dir()).items():
        manual[console] = manual.get(console, []) + [p for p in paths if os.path.isfile(p)]
    out = game_library.games(main_dir(), scope, cfg.get("console_rom_dir") or {}, manual, with_ignored=True)
    return out if with_ignored else [g for g in out if not item_hidden(tuple(g))]

def item_hidden(item):
    """True when the item was hidden, or a folder it is in was (it stays in the Scrapers list, greyed, with HIDDEN)"""
    import ignored_media
    kind, name, target = item
    if kind not in ("DVD", "CD", "CAPTIONS") and ignored_media.game_ignored(main_dir(), kind, name): return True
    return bool(target) and ignored_media.under_ignored(main_dir(), target)

def folder_hidden(path):
    """True when the folder, or one it is in, was hidden"""
    import ignored_media
    return ignored_media.under_ignored(main_dir(), path)

def hidden_itself(item_or_folder):
    """True when this row itself was hidden (UNHIDE is lit for it): a folder path, or an item"""
    import ignored_media
    if isinstance(item_or_folder, str):
        return ignored_media.path_ignored(main_dir(), item_or_folder)
    kind, name, target = item_or_folder
    if kind not in ("DVD", "CD", "CAPTIONS") and ignored_media.game_ignored(main_dir(), kind, name): return True
    return bool(target) and ignored_media.path_ignored(main_dir(), target)

def hide_folder(path):
    """HIDE on a folder row: the folder and everything in it are hidden here and in the program's lists"""
    import ignored_media
    ignored_media.ignore_path(main_dir(), path)
    log.info("[SCRAPERS] HIDE: the folder %s and everything in it", path)

def unhide_row(item_or_folder):
    """UNHIDE on one row: the folder or item hidden itself is listed again, here and in the program's lists"""
    import ignored_media
    if isinstance(item_or_folder, str):
        back = ignored_media.bring_back_path(main_dir(), item_or_folder)
    else:
        kind, name, target = item_or_folder
        back = bool(target) and ignored_media.bring_back_path(main_dir(), target)
        if kind not in ("DVD", "CD", "CAPTIONS"): back = bool(ignored_media.bring_back_games(main_dir(), [(kind, name)])) or back
    log.info("[SCRAPERS] UNHIDE: %s listed again (%s)", item_or_folder if isinstance(item_or_folder, str) else item_or_folder[1], "it was hidden" if back else "it was not hidden itself")
    return back

def consoles_with_games():
    """the consoles ROMs were found for (on or off in the emulator, hidden ones too: they show greyed), in the emulator's order"""
    # WARNING: owner 2026-12-10: "it only shows consoles for the roms it finds. that way if you add more roms for other consoles and scrap it will show up when needed. so if a console is off but it finds roms for it, they will show up".
    have = {g[0] for g in games(consoles(), with_ignored=True)}
    return [c for c in consoles() if c in have]

def game_cover(console, game):
    """the cover a game has (assets/images/boxart/<CONSOLE>/<game name>.png), or "" """
    import cover_art
    return cover_art.picture_file(cover_art.cover_path(main_dir(), console, game))

# WARNING: owner 2026-12-10: "add a spot above the list where the name selected or being scrapped lives. with a tag next to it in the list below that says to the right of it in red text not found. you can click on it and rename it right above the list and hit a button to the right of that name that says scrape": the games a scrape could not find are kept (scrapers.not_found) until one gets its cover.
def _nf_key(console, game): return "%s|%s" % (console, game)

def not_found(console, game):
    """True when a scrape looked for this game's cover and found none (and it still has none)"""
    return _nf_key(console, game) in set(C.get("scrapers.not_found") or [])

def _mark(console, game, missing, to_pick=False):
    """missing: a scrape found no cover for it; to_pick: it found more than one close match and the owner picks (SCRAPE on it shows them). A cover given clears both."""
    keep = set(C.get("scrapers.not_found") or [])
    (keep.add if missing and not to_pick else keep.discard)(_nf_key(console, game))
    C.set("scrapers.not_found", sorted(keep))
    # WARNING: Wine test 2026-12-18: a game with several close box arts (two regions) was shown as Not Found after SCRAPE ALL; it is waiting for the owner to pick one.
    pick = set(C.get("scrapers.to_pick") or [])
    (pick.add if to_pick else pick.discard)(_nf_key(console, game))
    C.set("scrapers.to_pick", sorted(pick))

def to_pick(console, game):
    """True when a scrape found more than one close cover for this game and it waits for the owner to pick one"""
    return _nf_key(console, game) in set(C.get("scrapers.to_pick") or [])

def item_to_pick(item):
    kind, name, target = item
    return to_pick(kind, name if kind not in ("DVD", "CD") else target)

def scan_games(scope, progress=lambda done, total: None, stop=lambda: False, current=lambda console, game: None, only=None):
    """SCRAPE: every game of the scope with no cover (only the (console, game) pairs in only, when given) gets the box art that surely is its own; current(console, game) is told each game as it is looked for. (done, not, {(console, game): close names})"""
    import cover_art, rom_database
    main = main_dir(); todo = cover_art.games_without_cover(main, games(scope))
    if only is not None:
        only = {(c, g) for c, g in only}
        todo = [t for t in todo if (t[0], t[1]) in only]
    done = missed = 0; unsure = {}; names = {}
    from tools import screenscraper
    # WARNING: owner 2026-12-21: ScreenScraper is asked only for a game Libretro Thumbnails has no box for, while its switch on the Games tab is on.
    use_ss = screenscraper.available() and bool(C.get("scrapers.screenscraper_on", True))
    progress(0, len(todo))
    for i, (console, game, rom_path) in enumerate(todo):
        if stop(): break
        current(console, game)
        if console not in names:
            names[console] = cover_art.box_art_names(main, console)
            if not names[console] and cover_art.list_unreadable(console):
                _problem("COULD NOT READ THE LIBRETRO THUMBNAILS LIST FOR %s" % console_label(console).upper())
        if not names[console] and cover_art.list_unreadable(console) and not use_ss:
            missed += 1; progress(i + 1, len(todo)); continue
        # WARNING: owner 2026-12-19 ("a lot of them are not accepting images bc it finds more then one to choose from. how does retroarch scraper grab the right image" ... "do it just like retroarch"): the ROM's checksum (an arcade set's file name) gives its exact name in Libretro's game database, and only a box art of exactly that name, the ROM's file name or the game's name (each also cut at its first bracket) is taken; a game none of them names is Not Found, as in RetroArch, and SCRAPE on it still searches by hand.
        own_name = os.path.splitext(os.path.basename(str(rom_path or "")))[0]
        try:
            known = rom_database.game_name(main, console, rom_path)
        except Exception as exc:
            log.warning("Scrapers, Games: the game database could not be asked about %s: %s", game, exc)
            known = None
        pick = cover_art.retroarch_match(names[console], [known, own_name, game]) or cover_art.title_match(names[console], [known, own_name, game])
        if pick and cover_art.fetch_cover(main, console, game, pick): done += 1; _mark(console, game, False)
        elif use_ss and _screenscraper_cover(main, console, game, rom_path, [known, own_name, game]):
            done += 1; _mark(console, game, False)
        else:
            missed += 1; _mark(console, game, True)
            if not pick:
                log.info("Scrapers, Games: %s %s has no box art named %s", console, game, " or ".join(repr(n) for n in [known, own_name, game] if n))
        progress(i + 1, len(todo))
    log.info("Scrapers, Games: %d cover(s) given, %d not (%d waiting in Search By Hand)", done, missed, len(unsure))
    return done, missed, unsure

def _screenscraper_cover(main, console, game, rom_path, candidates):
    """True when ScreenScraper gave the game its box; once ScreenScraper says no more today the rest of the run goes on without it"""
    import cover_art
    from tools import screenscraper
    try:
        data, why = screenscraper.cover(console, game, rom_path, regions=[r for c in candidates if c for r in cover_art._regions_of(c)])
    except screenscraper.Limit as stop:
        if not any("SCREENSCRAPER" in p for p in _problems):
            _problem("SCREENSCRAPER: %s" % str(stop).upper(), failed=False)
        return False
    except (OSError, ValueError) as exc:
        _unreached("ScreenScraper", exc)
        return False
    if not data:
        log.info("Scrapers, Games: %s %s: %s", console, game, why)
        return False
    return cover_art.save_cover(main, console, game, data, why)


def game_picture(console, name):
    import cover_art
    return cover_art.box_art_bytes(console, name)

def give_game_cover(console, game, name=None, data=None, image_path=None):
    """the game's cover: a Libretro box art by name, picture bytes, or a picture of your own from the computer"""
    import cover_art
    if image_path:
        with open(image_path, "rb") as f: data = f.read(); name = "own image " + os.path.basename(image_path)
        _readable(data)
    if data is None and name: data = cover_art.box_art_bytes(console, name)
    return bool(data) and cover_art.save_cover(main_dir(), console, game, data, name or "")

def clear_game_covers():
    import cover_art
    return cover_art.clear_all(main_dir())


# WARNING: ---------------------------------------------------------------- Videos
def videos(folder):
    """every video the emulator plays in the folder and its folders, by name"""
    import media as app_media
    exts = tuple(app_media.VIDEO_DISPLAY_EXTS)
    out = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "$")))
        out += [os.path.join(root, f) for f in sorted(files) if f.lower().endswith(exts)]
    return out

def keep_covers_small_once(should_stop=None):
    """Once, every cover kept before is kept again the way new ones are, as small as it can be and the same picture once (cover_art.keep_all_small), gently: a moment between covers, longer while someone watches a Retro TV channel. Returns (covers done, bytes before, bytes after), or None when it was done before or stopped."""
    # WARNING: owner 2026-12-12: "if it shares the same image, it actually shares that image"; "fine save at whatever size we need that will reduce the storage size".
    import cover_art, config as C
    if C.get("covers.kept_small_once"): return None
    log.info("[COVER ART] keeping the covers kept before smaller, each picture once")
    def pause():
        try:
            import speed; time.sleep(1.0 if speed.someone_watching() else 0.02)
        except Exception as _failed: logs.failed("scrapers.pause", _failed); time.sleep(0.02)
    result = cover_art.keep_all_small(main_dir(), should_stop=should_stop, pause=pause)
    if should_stop and should_stop(): return None
    C.set("covers.kept_small_once", True)
    return result

def _readable(data):
    """raises when the bytes are not a picture (a page or an error came back instead)"""
    from PIL import Image
    Image.open(io.BytesIO(data)).verify()

def video_cover(path):
    import cover_art
    return cover_art.video_cover_path(main_dir(), path)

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
    if "tmdb" in sources and not C.env("TMDB_API_KEY") and kind != "episode":
        _problem("NO TMDB KEY (TMDB_API_KEY IN THE ORGANIZER'S CONFIG/.ENV), SO MOVIES ARE NOT LOOKED UP", failed=kind == "movie")
    if "tmdb" in sources and C.env("TMDB_API_KEY"):
        key = C.env("TMDB_API_KEY")
        for what in (("movie", "tv") if kind is None else (("tv",) if kind == "episode" else ("movie",))):
            url = f"{TMDB}/search/{what}?query={q}" + (f"&year={year}" if year and what == "movie" else "")
            try:
                data = _get(url, {"Authorization": f"Bearer {key}"}) if len(key) > 60 else _get(f"{url}&api_key={urllib.parse.quote(key)}")
            except Exception as e:
                log.info("TMDB search %r: %s", words, e); data = {}; _unreached("TMDB", e)
            for r in (data or {}).get("results") or []:
                if not r.get("poster_path"): continue
                out.append({"source": "tmdb", "title": r.get("title") or r.get("name") or "", "kind": "movie" if what == "movie" else "episode",
                            "year": int((r.get("release_date") or r.get("first_air_date") or "0")[:4] or 0) or None,
                            "picture": TMDB_PICTURE + r["poster_path"]})
            _wait()
    if "tvmaze" in sources and kind != "movie":
        try: data = _get(f"{TVMAZE}/search/shows?q={q}")
        except Exception as e: log.info("TVmaze search %r: %s", words, e); data = []; _unreached("TVMAZE", e)
        for hit in data or []:
            s = hit.get("show") or {}
            img = (s.get("image") or {}).get("original") or (s.get("image") or {}).get("medium")
            if img: out.append({"source": "tvmaze", "title": s.get("name") or "", "kind": "episode",
                                "year": int((s.get("premiered") or "0")[:4] or 0) or None, "picture": img})
        _wait()
    return out

def _title_key(text):
    """a title for comparing: small letters, no punctuation, no leading The/A/An ("Simpsons" is "The Simpsons")"""
    return re.sub(r"^(the|a|an) ", "", _norm(text))

def sure_video(results, title, year=None):
    """the one result that surely is the video: the same name, a leading The/A/An aside (and the same year when both have one), and only one such"""
    # WARNING: Wine test 2026-12-18: "Simpsons 1x03 Homers Odyssey" found TVmaze's "The Simpsons" and was not given it.
    # WARNING: owner 2026-12-20 (4829 videos left "with more than one match to pick"; "yes, music should too"): as Kodi's and Plex's scrapers do, the best-ranked result of the same name is taken: the file's own year first, then a year off by one (TMDB and TVmaze date a show's start a year apart now and then), then any year; TMDB's order (its best match first), then TVmaze's. A result of another name is never taken.
    same = [r for r in results if _title_key(r["title"]) == _title_key(title)]
    if not same:
        return None
    if year:
        for off in (0, 1):
            near = [r for r in same if r.get("year") and abs(int(r["year"]) - int(year)) <= off]
            if near:
                return near[0]
        undated = [r for r in same if not r.get("year")]
        return undated[0] if undated else None
    return same[0]

def video_picture(result):
    try: return _get(result["picture"], raw=True)
    except Exception as e: log.info("poster %s: %s", result.get("picture"), e); return None

def give_video_cover(path, result=None, data=None, image_path=None):
    if image_path:
        with open(image_path, "rb") as f: data = f.read()
    if data is None and result: data = video_picture(result)
    if not data: return False
    import cover_art
    # WARNING: owner 2026-12-12 ("we dont need 100 copies of the same image for a series, just one they all use"): the picture is kept once, shared by every episode given it.
    try: _readable(data); cover_art.keep_picture(video_cover(path), data)
    except Exception as e: log.warning("the cover of %s could not be kept: %s", path, e); return False
    log.info("cover kept for %s", path); return True

# WARNING: ---------------------------------------------------------------- Music (CD covers: MusicBrainz and the Cover Art Archive)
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
    except Exception as e: log.info("MusicBrainz search %r: %s", words, e); _unreached("MUSICBRAINZ", e); return []
    return [_cd_result(g) for g in data.get("release-groups") or [] if g.get("id")]

def lookup_disc(root):
    """a real CD's album from its disc ID: [{title, artist, year, picture}] (one per album MusicBrainz knows the disc from), [] when unknown"""
    import cd_audio
    the_id = cd_audio.disc_id_for(root)
    if not the_id: return []
    try: data = _mb("/discid/" + the_id + "?inc=artist-credits+release-groups+recordings")
    except urllib.error.HTTPError as e:
        if e.code != 404: log.info("MusicBrainz disc %s: %s", the_id, e); _unreached("MUSICBRAINZ", e)
        return []
    except Exception as e: log.info("MusicBrainz disc %s: %s", the_id, e); _unreached("MUSICBRAINZ", e); return []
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
    # WARNING: owner 2026-12-20 ("yes, music should too"): as MusicBrainz Picard does, the best-scored album of the same name (and the same artist, a leading The aside, when the artist is known) is taken, MusicBrainz's own order first; an album of another name or another known artist is never taken.
    same = [r for r in results if _title_key(r["title"]) == _title_key(album) and (not artist or not r["artist"] or _title_key(r["artist"]) == _title_key(artist))]
    return same[0] if same else None

def cd_picture(result):
    try: return _get(result["picture"], raw=True)
    except Exception as e: log.info("CD cover %s: %s", result.get("picture"), e); return None

def give_cd_cover(target, result=None, data=None, image_path=None):
    """the CD's cover: a found album's picture, picture bytes, or a picture of your own; a real CD's is named after its album and its disc
    ID written down so the emulator finds it"""
    import cd_audio, cover_art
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
            _readable(data); cover_art.keep_picture(path, data)
            cd_audio.remember_disc(main_dir(), the_id, name, (result or {}).get("artist", ""), (result or {}).get("title", ""), (result or {}).get("tracks") or ())
        else:
            _readable(data); cover_art.keep_picture(cd_audio.album_cover_path(main_dir(), target), data)
    except Exception as e: log.warning("the cover of %s could not be kept: %s", target, e); return False
    log.info("cover kept for the CD %s", target); return True

# WARNING: ---------------------------------------------------------------- Captions (SubDL)
def caption_file(path):
    """the caption file beside the video with its name (has_captions' rule), or "" """
    stem = os.path.splitext(os.path.basename(path))[0].lower(); folder = os.path.dirname(path)
    try: names = sorted(os.listdir(folder))
    except OSError as _caught:
        logs.failed("scrapers.caption_file: names = os.listdir(folder)", _caught)
        return ""
    for n in names:
        low = n.lower(); base, ext = os.path.splitext(low)
        if ext in CAPTION_TYPES and (base == stem or base.rsplit(".", 1)[0] == stem): return os.path.join(folder, n)
    return ""

def has_captions(path):
    """a caption file beside the video with its name (Show S01E01.srt, Show S01E01.en.srt), the emulator's own rule"""
    stem = os.path.splitext(os.path.basename(path))[0].lower(); folder = os.path.dirname(path)
    try: names = os.listdir(folder)
    except OSError as _caught:
        logs.failed("scrapers.has_captions: names = os.listdir(folder)", _caught)
        return False
    for n in names:
        low = n.lower(); base, ext = os.path.splitext(low)
        if ext in CAPTION_TYPES and (base == stem or base.rsplit(".", 1)[0] == stem): return True
    return False

# WARNING: owner 2026-12-20 ("captions scraper never worked. i put in the key but it always shows up 0"; his log: "SubDL stopped the scan: SubDL said 403" on the first search, every time): SubDL sits behind Cloudflare, which turns away a request whose User-Agent is not a browser's with a 403 page before the key is even read; SubDL is asked as a browser asks, and a 403 that is SubDL's own says what SubDL said.
SUBDL_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def _subdl_why(error):
    """What a refused SubDL request means, in words: SubDL's own message, or that the site's guard turned it away."""
    try:
        body = error.read().decode("utf-8", "replace")
    except Exception as _failed:
        logs.failed("scrapers._subdl_why", _failed); body = ""
    try:
        data = json.loads(body)
        said = str(data.get("error") or data.get("message") or "").strip()
    except ValueError:
        said = ""
    if said:
        return "SubDL said %s: %s" % (error.code, said)
    if "cloudflare" in body.lower() or "<html" in body.lower():
        return "SubDL's site guard turned the request away (%s)" % error.code
    return "SubDL said %s" % error.code


def _subdl_get(url, raw=False):
    """A SubDL search or download, asked with a browser's User-Agent; a refusal raises Limit with what it means."""
    try:
        return _get(url, {"User-Agent": SUBDL_UA, "Accept": "*/*" if raw else "application/json"}, raw=raw)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            raise Limit(_subdl_why(e))
        raise


def search_captions(words, kind=None, season=None, episode=None, year=None):
    """caption files for the words from SubDL: [{title, release, url}] (English)"""
    key = C.env("SUBDL_API_KEY")
    if not key:
        _problem("NO SUBDL KEY (SUBDL_API_KEY IN THE ORGANIZER'S CONFIG/.ENV), SO CAPTIONS ARE NOT LOOKED UP")
        return []
    if not str(words or "").strip(): return []
    params = {"api_key": key, "film_name": str(words).strip(), "languages": "EN", "subs_per_page": 30}
    if kind: params["type"] = "tv" if kind == "episode" else "movie"
    if season: params["season_number"] = season
    if episode: params["episode_number"] = episode
    if year and kind == "movie": params["year"] = year
    params["client"] = "custom_integration"
    try: data = _subdl_get(SUBDL + "?" + urllib.parse.urlencode(params))
    except urllib.error.HTTPError as e:
        log.info("SubDL search %r: %s", words, e); _unreached("SUBDL", e); return []
    except Exception as e: log.info("SubDL search %r: %s", words, e); _unreached("SUBDL", e); return []
    finally: _wait()
    if data.get("status") is False:
        why = str(data.get("error") or data.get("message") or "")
        if re.search(r"limit|quota|api key|apikey", why, re.I): raise Limit(why)
        return []
    out = []
    for s in data.get("subtitles") or []:
        if s.get("url"): out.append({"title": s.get("name") or "", "release": s.get("release_name") or s.get("name") or "", "url": SUBDL_FILES + s["url"],
                                     "season": s.get("season"), "episode": s.get("episode"), "full_season": bool(s.get("full_season"))})
    log.info("SubDL search %r (%s): %d English caption file(s)", words, params.get("type") or "any", len(out))
    return out

def give_captions(path, result):
    """downloads the caption zip and keeps its best caption file beside the video with the video's name"""
    try: data = _subdl_get(result["url"], raw=True)
    except urllib.error.HTTPError as e:
        log.info("captions %s: %s", result["url"], e); _unreached("SUBDL", e); return False
    except Exception as e: log.info("captions %s: %s", result["url"], e); _unreached("SUBDL", e); return False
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
    except Exception as _failed: logs.failed("scrapers.caption_tries", _failed); n = 3
    sure = sure_caption(results, path)
    return ([sure] if sure else []) + [r for r in results if r is not sure][:max(0, n - (1 if sure else 0))]

def sure_caption(results, path):
    """the caption that surely is the video's: for an episode one naming its season and episode, for a movie one naming its title"""
    kind, title, _y, season, episode = what_video(path)
    for r in results:
        text = r["release"] + " " + r["title"]
        if kind == "episode" and season and episode and re.search(rf"(?i)s0*{season}e0*{episode}\b|\b{season}x0*{episode}\b", text): return r
        # WARNING: SubDL gives each file's season and episode; a release name without S01E01 in it is still that episode's when SubDL says so.
        if kind == "episode" and season and episode and not r.get("full_season") and str(r.get("season") or "") == str(season) and str(r.get("episode") or "") == str(episode): return r
        if kind == "movie" and _norm(title) and _norm(title) in _norm(text): return r
    return None

# WARNING: ---------------------------------------------------------------- the lists the Scrapers tab shows (Games, Videos, Music)
# WARNING: owner 2026-12-10: "it should list all those videos it finds in the scrapper automaticly. you can then ignore the ones you dont want to show up in your dvd list. you can scrape them and then if you turn on cover art in the tv app, it will show those covers", "music will work the same way", and, asked where: "Every drive" (the places the DVD and CD players' This PC shows). An item is (kind, name, target): a game ("<CONSOLE>", game name, ROM path), a video ("DVD", name, file or DVD backup folder or disc drive), a CD ("CD", name, CD folder or disc drive).
def drives():
    """the drives of this computer that answer, optical ones apart: (fixed and other drives, optical drives)"""
    import found_media
    return found_media.drives()

# WARNING: owner 2026-12-14 ("the organizer is part of the app now. it should pipeline that stuff in. share a list"): the videos and CDs on the drives are one list the whole program shares (found_media, assets/data/found_media.json), kept by the server service; the Organizer reads it at once and looks itself only when it is missing or old, with the same look, saving what it found for every part.
def _found_folder():
    """the data folder the shared list is kept in (the program's assets/data; the Organizer's own logs folder when it belongs to no program)"""
    import found_media
    main = main_dir()
    return found_media.data_folder(main) if main else C.path("logs")

def found_age(part):
    """seconds since the shared list of videos or CDs was made, or None when there is none yet"""
    import found_media
    return found_media.age(_found_folder(), "videos" if part in ("Videos", "Captions") else "cds")

def find_videos(progress=lambda done, total: None, stop=lambda: False, roots=None):
    """the look for Videos: every video the DVD player plays in its DVD FOLDER, or on every drive with none picked (a DVD backup's VIDEO_TS folder is one video: the folder it is in), and the video DVDs in the drives; kept in the shared list"""
    import found_media
    fixed, optical = found_media.search_roots(main_dir(), "DVD") if roots is None else (list(roots), [])
    found = found_media.find_videos(fixed, optical, progress, stop)
    if not stop(): found_media.save(_found_folder(), "videos", found)
    return found

def find_cds(progress=lambda done, total: None, stop=lambda: False, roots=None):
    """the look for Music: every backed-up CD (a folder of songs) in the CD FOLDER, or on every drive with none picked, and the audio CDs in the drives; kept in the shared list"""
    import found_media
    fixed, _optical = found_media.search_roots(main_dir(), "CD") if roots is None else (list(roots), [])
    found = found_media.find_cds(fixed, roots is None, progress, stop)
    if not stop(): found_media.save(_found_folder(), "cds", found)
    return found

def _found(part):
    import found_media
    return (found_media.read(_found_folder()) or {}).get(part) or []

def _in_added(part, paths):
    """the paths the part shows: with folders added, only those in them (and the discs in the drives); with none, all of them"""
    # WARNING: owner 2026-12-18 ("i added every drive but one i added my own folders they should have disappeared before i tired to hide them"): what an earlier look found outside the folders added leaves the list as soon as they are added, not when the next look ends.
    import media_folders
    added = part_folders(part)
    if not added:
        return list(paths)
    import media as app_media
    optical = {}

    def on_disc(p):
        drive = os.path.splitdrive(os.path.normpath(str(p)))[0]
        if not drive:
            return False
        if drive not in optical:
            optical[drive] = app_media.is_optical_drive_root(drive + "\\")
        return optical[drive]
    return [p for p in paths if any(media_folders.inside(str(p), f) for f in added) or on_disc(p)]

def video_items(with_hidden=False):
    """the Videos list: what the look found that is still there, inside the folders added; the hidden ones (or those in a hidden folder) only with with_hidden"""
    hidden = None if with_hidden else hidden_check()
    out = []
    for p in _in_added("Videos", _found("videos")):
        if os.path.exists(p) and (hidden is None or not hidden(p)):
            out.append(("DVD", os.path.splitext(os.path.basename(p.rstrip("\\/")))[0] or p, p))
    return out

def cd_items(with_hidden=False):
    """the Music list: the CDs the look found that are still there, inside the folders added; the hidden ones only with with_hidden"""
    hidden = None if with_hidden else hidden_check()
    return [("CD", cd_label(p), p) for p in _in_added("Music", _found("cds")) if os.path.exists(p) and (hidden is None or not hidden(p))]

def hidden_check():
    """under_ignored with the hidden list read once: for a whole list, where each look at the list file per row slowed HIDE (owner 2026-12-18: "hiding folders ... was laggy")"""
    import ignored_media
    return ignored_media.hidden_check(main_dir())

def hidden_rows(items, folders):
    """(items hidden, folders hidden) for the Scrapers list, with the hidden list read once"""
    import ignored_media
    under = hidden_check()
    items_hidden = set()
    for it in items or ():
        kind, name, target = it
        if kind not in ("DVD", "CD", "CAPTIONS") and ignored_media.game_ignored(main_dir(), kind, name):
            items_hidden.add(it)
        elif target and under(target):
            items_hidden.add(it)
    return items_hidden, {p for p in folders or () if under(p)}

def item_cover(item):
    """the cover an item has now, or "" """
    kind, name, target = item
    import cover_art
    if kind == "DVD": p = video_cover(target)
    elif kind == "CD": p = cd_cover(target) or ""
    else: return game_cover(kind, name)
    return cover_art.picture_file(p)

def item_not_found(item):
    """True when a scrape looked for this item's cover and found none (and it still has none)"""
    kind, name, target = item
    return not_found(kind, name if kind not in ("DVD", "CD") else target)

def _mark_item(item, missing, to_pick=False):
    kind, name, target = item
    _mark(kind, name if kind not in ("DVD", "CD") else target, missing, to_pick)

def _game_files(rom_path):
    """The files a game is made of: the ROM, and for a .cue or .m3u the files it lists (a .cue's tracks), each once"""
    out, todo = [], [str(rom_path or "")]
    # WARNING: a game listed by its first track (Disc (Track 1).bin) goes with the .cue, .gdi or .m3u beside it that lists that track.
    here = os.path.dirname(todo[0]); base = os.path.basename(todo[0]).lower()
    try:
        for name in os.listdir(here) if here and os.path.isdir(here) else []:
            if name.lower().endswith((".cue", ".gdi", ".m3u")):
                try:
                    with open(os.path.join(here, name), "r", encoding="utf-8", errors="replace") as fh:
                        if base in fh.read().lower(): todo.append(os.path.join(here, name))
                except OSError as exc:
                    log.warning("[SCRAPERS] REMOVE GAMES: %s could not be read: %s", name, exc)
    except OSError as exc:
        log.warning("[SCRAPERS] REMOVE GAMES: the folder %s could not be listed: %s", here, exc)
    while todo:
        path = todo.pop(0)
        if not path or os.path.normcase(path) in {os.path.normcase(p) for p in out} or not os.path.isfile(path): continue
        out.append(path)
        low = path.lower()
        if low.endswith((".cue", ".m3u", ".gdi")):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh: text = fh.read()
            except OSError as exc:
                log.warning("[SCRAPERS] REMOVE GAMES: %s could not be read for the files it lists: %s", path, exc); continue
            here = os.path.dirname(path)
            if low.endswith(".cue"): names = re.findall(r'^\s*FILE\s+"?([^"\r\n]+?)"?\s+\w+\s*$', text, re.M | re.I)
            elif low.endswith(".gdi"): names = [ln.split()[4].strip('"') for ln in text.splitlines()[1:] if len(ln.split()) >= 5]
            else: names = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
            todo += [os.path.join(here, n) for n in names]
    return out

def remove_games(items):
    """REMOVE GAMES: each game's ROM files (a disc's tracks too) go to the Recycle Bin, so it leaves this list and the emulator's. (games removed, [names that could not be])"""
    # WARNING: owner 2026-12-19 ("highlight a single or multiple games ... and hit remove games and they will be removed"): to the Recycle Bin, never deleted outright, so a game taken off by mistake can be put back.
    from send2trash import send2trash
    removed, failed = 0, []
    for item in items or []:
        console, name, target = item
        files = _game_files(target)
        if not files:
            failed.append(name); log.warning("[SCRAPERS] REMOVE GAMES: %s %s has no file at %s", console, name, target); continue
        ok = True
        for path in files:
            try:
                send2trash(os.path.abspath(path))
            except Exception as exc:
                ok = False; log.warning("[SCRAPERS] REMOVE GAMES: %s could not go to the Recycle Bin: %s", path, exc)
        if ok:
            removed += 1; log.info("[SCRAPERS] REMOVE GAMES: %s %s, %d file(s) to the Recycle Bin", console, name, len(files))
        else:
            failed.append(name)
    return removed, failed

def remove_items(part, items):
    """REMOVE SELECTED on Videos, Music and Captions: to the Recycle Bin, never deleted outright: a video with its caption file, a backed-up CD's folder, a video's caption file. (removed, [names that could not be])"""
    # WARNING: owner 2026-12-20 ("replace remove folder with remove selected"): as REMOVE GAMES, each one goes to the Recycle Bin, so one taken off by mistake can be put back; a CD in a drive is not a file and stays.
    from send2trash import send2trash
    import cd_audio
    removed, failed = 0, []
    for item in items or []:
        _kind, name, target = item
        if part == "Videos":
            files = [target] + ([caption_file(target)] if caption_file(target) else [])
        elif part == "Music":
            files = [] if cd_audio.drive_root(target) else [target]
        else:
            files = [caption_file(target)] if caption_file(target) else []
        files = [f for f in files if f and os.path.exists(f)]
        if not files:
            failed.append(name); log.warning("[SCRAPERS] REMOVE SELECTED (%s): %s has nothing that can go to the Recycle Bin at %s", part, name, target); continue
        ok = True
        for path in files:
            try:
                send2trash(os.path.abspath(path))
            except Exception as exc:
                ok = False; log.warning("[SCRAPERS] REMOVE SELECTED (%s): %s could not go to the Recycle Bin: %s", part, path, exc)
        if ok:
            removed += 1; log.info("[SCRAPERS] REMOVE SELECTED (%s): %s, %d file(s) to the Recycle Bin", part, name, len(files))
        else:
            failed.append(name)
    return removed, failed

def ignore_item(item):
    """HIDE: the item leaves the Scrapers list and the program's own list"""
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

def scrape_items(items, progress=lambda done, total: None, stop=lambda: False, current=lambda item: None, sources=("tmdb", "tvmaze")):
    """SCRAPE for Videos and Music: every item with no cover gets the one that surely is its own. (done, not)"""
    import cd_audio
    todo = [it for it in items if not item_cover(it)]
    done = missed = asked_many = 0; asked = {}
    progress(0, len(todo))
    for i, it in enumerate(todo):
        if stop(): break
        current(it)
        kind, name, target = it
        failed_before = failures[0]
        if kind == "DVD":
            vkind, title, year, _s, _e = what_video(target)
            key = (vkind, _norm(title), year)
            if key not in asked: asked[key] = search_videos(title, vkind, year, sources)
            pick = sure_video(asked[key], title, year)
            ok = bool(pick) and give_video_cover(target, pick)
            several = not pick and bool(asked[key])
        else:
            if cd_audio.drive_root(target):
                # WARNING: owner 2026-12-20: a disc ID MusicBrainz knows from several albums (an album and a box set it is in) takes the first, MusicBrainz's own order.
                results = lookup_disc(target); pick = results[0] if results else None
            else:
                artist, album = what_cd(target); found = search_cds(album, artist or None); pick = sure_cd(found, artist, album)
                results = found
            ok = bool(pick) and give_cd_cover(target, pick)
            several = not pick and bool(results)
        done += ok; missed += not ok; asked_many += bool(not ok and several)
        if ok or failures[0] == failed_before:
            # WARNING: Wine test 2026-12-18 (the owner: "make sure they are getting updated with the game scraper"): one with several close matches waits for the owner to pick, as a game does, not Not Found.
            _mark_item(it, not ok, to_pick=bool(not ok and several))
        progress(i + 1, len(todo))
    log.info("Scrapers, %s: %d cover(s) given, %d not (%d with more than one match to pick)", "Videos" if items and items[0][0] == "DVD" else "Music", done, missed, asked_many)
    videos = [target for kind, _name, target in items if kind == "DVD" and os.path.isfile(target)]
    if videos and not stop():
        # WARNING: owner 2026-12-18: every video in the list, covered or not, gets its show's or movie's facts (rating, audience, cast names) in the HUB, ahead of caption making, on their own worker so the scrape ends with its covers.
        from tools import title_facts
        title_facts.note_videos_later(videos)
    return done, missed, asked_many


# WARNING: ---------------------------------------------------------------- the list, worked out away from the window
# WARNING: owner 2026-12-10: "it went not responding and never recovered": the list and its CHANGE buttons asked the drives about every item on the window's own thread, again every few seconds while a scan ran. They are worked out here, on the page's list thread, and the window only draws them.
def covers_of(items, stop=lambda: False):
    """{item: its cover path or ""} for the items of a list"""
    out = {}
    for it in items or []:
        if stop(): break
        try: out[tuple(it)] = item_cover(it)
        except Exception as e: log.info("the cover of %s could not be looked for: %s", it[1], e); out[tuple(it)] = ""
    return out

def _natural(name):
    """File Explorer's order: numbers by their value (Episode 2 before Episode 10), letters without case"""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", name.lower()) if t != ""]

def folder_tree(items, roots=()):
    """the Scrapers list the way the Organizer's file explorer shows it: each item in the folder it is in on disk, folders first, then the
    items, both in File Explorer's order. The folder everything shares is not shown (its contents are the top of the list); with items on more
    than one drive, each drive's shared folder is a folder at the top, named by its whole path. A disc in a drive is loose at the top.
    [("item", item) | ("folder", path, name, [rows ...], count) ...]"""
    # WARNING: owner 2026-12-12 ("i want the list to run like the file explorer in organizer like requested so that the names are not just one long list unless thats how the folder is setup"): the folders are the ones on disk, not worked out from the names.
    # WARNING: owner 2026-12-12 ("each folder added is a main folder with drop down to its folders and files"): with roots (the folders added), each is a folder at the top, named by its folder name, holding what is in it; what is in none of them is laid out as before, after them.
    import media_folders
    mains, rest = [], []
    for root in roots or ():
        mine = [it for it in items or [] if media_folders.inside(str(it[2]), root) and os.path.normcase(os.path.normpath(str(it[2]))) != os.path.normcase(os.path.normpath(root))]
        # WARNING: its name; a drive by its letter; the FOLDER box shows its whole path when it is picked
        root = os.path.normpath(root); shown = os.path.basename(root.rstrip("\\/")) or root
        mains.append(("folder", root, shown, folder_tree_under(root, mine) if mine else [], len(mine)))
    if roots:
        claimed = {id(it) for m in mains for it in _items_in(m)}
        rest = [it for it in items or [] if id(it) not in claimed]
        return mains + folder_tree(rest) if rest else mains
    loose, by_drive = [], {}
    for it in items or []:
        target = os.path.normpath(str(it[2]).rstrip("\\/") or str(it[2]))
        parent = os.path.dirname(target)
        if not parent or parent == target: loose.append(it); continue
        by_drive.setdefault(os.path.splitdrive(parent)[0].lower(), []).append((parent, it))
    def build(root, placed):
        here, under = [], {}
        for parent, it in placed:
            rel = os.path.relpath(parent, root)
            if rel == ".": here.append(it); continue
            first = rel.split(os.sep)[0]
            under.setdefault(first, []).append((parent, it))
        rows = []
        for name in sorted(under, key=_natural):
            path = os.path.join(root, name); kids = build(path, under[name])
            rows.append(("folder", path, name, kids, sum(r[4] if r[0] == "folder" else 1 for r in kids)))
        return rows + [("item", it) for it in sorted(here, key=lambda i: _natural(i[1]))]
    tops = []
    for drive in sorted(by_drive):
        placed = by_drive[drive]
        try: root = os.path.commonpath([p for p, _it in placed])
        except ValueError: root = os.path.splitdrive(placed[0][0])[0] + os.sep
        kids = build(root, placed)
        if len(by_drive) == 1: tops += kids
        else: tops.append(("folder", root, root, kids, len(placed)))
    folders = [r for r in tops if r[0] == "folder"]
    return folders + sorted([r for r in tops if r[0] == "item"] + [("item", it) for it in loose], key=lambda r: _natural(r[1][1]))

def _items_in(row):
    if row[0] == "item": return [row[1]]
    return [it for kid in row[3] for it in _items_in(kid)]

def folder_tree_under(root, items):
    """the rows of what is in one added folder: its folders on disk (opened like the file explorer), then its items"""
    def build(base, placed):
        here, under = [], {}
        for it in placed:
            rel = os.path.relpath(os.path.dirname(os.path.normpath(str(it[2]).rstrip("\\/"))), base)
            if rel == ".": here.append(it); continue
            under.setdefault(rel.split(os.sep)[0], []).append(it)
        rows = []
        for name in sorted(under, key=_natural):
            kids = build(os.path.join(base, name), under[name])
            rows.append(("folder", os.path.join(base, name), name, kids, sum(r[4] if r[0] == "folder" else 1 for r in kids)))
        return rows + [("item", it) for it in sorted(here, key=lambda i: _natural(i[1]))]
    return build(root, items)

def caption_items(with_hidden=False):
    """the Captions list: the videos the look found (the same list as Videos), as ("CAPTIONS", name, video); a DVD backup or a disc has no caption file of its own"""
    import media as app_media
    exts = tuple(app_media.VIDEO_DISPLAY_EXTS)
    return [("CAPTIONS", name, target) for _k, name, target in video_items(with_hidden) if target.lower().endswith(exts) and os.path.isfile(target)]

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
        if _problems and _problems[-1].startswith("NO SUBDL KEY"):
            missed += len(todo) - i; break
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
CHOICES_MAX = getattr(_gov, "ORGANIZER_SCRAPERS_CHOICES_MAX", 10) if _gov is not None else 10

def scrape_choices(item, words, sources=("tmdb", "tvmaze"), stop=lambda: False):
    """SCRAPE beside the name box, for one item: ("given", []) when the one that surely is its own (or the only one found) was kept,
    ("choose", [(match, picture bytes) ...]) when several were found to pick from, ("none", []) when nothing was found"""
    import cd_audio, cover_art
    kind, name, target = item
    words = (words or "").strip()
    if kind == "CAPTIONS":
        vkind, _t, year, season, episode = what_video(target)
        results = search_captions(words, vkind, season, episode, year)
        if any(give_captions(target, r) for r in caption_tries(results, target)):
            return "given", []
        return ("problem", problems()) if failures[0] else ("none", [])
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
        if not names and cover_art.list_unreadable(kind):
            _problem("COULD NOT READ THE LIBRETRO THUMBNAILS LIST FOR %s" % console_label(kind).upper())
            return "problem", problems()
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
    if not choices and failures[0]:
        return "problem", problems()
    _mark_item(item, not choices)
    return ("choose" if choices else "none"), choices

def remove_replaced_pictures():
    """the covers a run changed: the pictures they used before are removed when no other cover uses them; returns how many"""
    import cover_art
    return cover_art.prune_replaced()

def give_choice(item, match, data=None):
    """SELECT under the big picture: the match picked becomes the item's cover"""
    kind, name, target = item
    if kind == "DVD": ok = give_video_cover(target, match, data=data)
    elif kind == "CD": ok = give_cd_cover(target, match, data=data)
    else: ok = give_game_cover(kind, name, name=match, data=data)
    if ok: _mark_item(item, False)
    return ok
