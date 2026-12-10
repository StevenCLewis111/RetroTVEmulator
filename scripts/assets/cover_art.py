"""Cover art for ROMs (F1): front box art from Libretro Thumbnails.

Owns: where a game's cover is kept (main/images/boxart/<console>/<game>/cover.png),
whether a game has one, the list of box art names Libretro Thumbnails has for a
console (read from the Libretro Thumbnails repositories on GitHub and kept for a while in main/data/cover art),
finding the names that best match a search, and fetching one cover into place.
Does not own: the popups (ui.py, the main script) or which ROMs a console has
(the game deck; the main script hands the list in).

WARNING: owner 2026-11-28/29: front box art only, from Libretro Thumbnails;
ScreenScraper is for later.
"""
import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    log.warning("[FAILURE] cover_art: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


# WARNING: the fallback values below must match COVER_ART_LIST_URL, COVER_ART_PICTURE_URL, COVER_ART_LIBRETRO_SYSTEMS, COVER_ART_LIST_KEEP_SECONDS, COVER_ART_FETCH_TIMEOUT_SECONDS and COVER_ART_SEARCH_RESULTS in performance_governor.py; they are used only when that module fails to import.
LIST_URL = _gov.COVER_ART_LIST_URL if _gov is not None else "https://api.github.com/repos/libretro-thumbnails/{repo}/git/trees/master:Named_Boxarts"
PICTURE_URL = _gov.COVER_ART_PICTURE_URL if _gov is not None else "https://raw.githubusercontent.com/libretro-thumbnails/{repo}/master/Named_Boxarts/{file}"
LIBRETRO_SYSTEMS = _gov.COVER_ART_LIBRETRO_SYSTEMS if _gov is not None else {}
LIST_KEEP_SECONDS = _gov.COVER_ART_LIST_KEEP_SECONDS if _gov is not None else 604800.0
FETCH_TIMEOUT_SECONDS = _gov.COVER_ART_FETCH_TIMEOUT_SECONDS if _gov is not None else 20.0
SEARCH_RESULTS = _gov.COVER_ART_SEARCH_RESULTS if _gov is not None else 20
# WARNING: the fallback must match COVER_ART_PART_WORD_MIN in performance_governor.py; it is used only when that module fails to import.
PART_WORD_MIN = _gov.COVER_ART_PART_WORD_MIN if _gov is not None else 2

BOXART_FOLDER = ("images", "boxart")
LIST_FOLDER = ("data", "cover art")
COVER_FILE = "cover.png"
# WARNING: owner 2026-12-09: "cover art holds games folder, dvd folder and cd folder ... im fine with game name.png video name.png"; a game's cover is main/images/boxart/<CONSOLE>/<game name>.png, a video's main/images/boxart/DVDs/<video name>.png.
COVER_EXT = ".png"
VIDEO_COVER_FOLDER = "DVDs"
MUSIC_COVER_FOLDER = "CDs"
NOT_CONSOLE_FOLDERS = (VIDEO_COVER_FOLDER, MUSIC_COVER_FOLDER)
# WARNING: Libretro Thumbnails writes these characters of a game's name as _ in its file names.
_LIBRETRO_BAD_CHARS = '&*/:`<>?\\|"'
# WARNING: a git link (mode 120000) in a Libretro Thumbnails repository holds the name of the picture it stands for, not the picture; a reply this short that names a .png is followed once.
_LINK_MAX_BYTES = 1024
_WORD_RE = re.compile(r"[a-z0-9]+")
_lists = {}
_lists_lock = threading.Lock()


def _safe_folder_name(name):
    """A game's name as a folder name Windows accepts."""
    cleaned = "".join("_" if c in '<>:"/\\|?*' else c for c in str(name)).strip(" .")
    return cleaned or "game"


def cover_path(main_dir, console, game):
    """Where a game's cover is kept: main/images/boxart/<console>/<game name>.png."""
    return os.path.join(main_dir, *BOXART_FOLDER, _safe_folder_name(console), _safe_folder_name(game) + COVER_EXT)


def video_cover_path(main_dir, video_path):
    """Where a video's cover is kept: main/images/boxart/DVDs/<the video's file name without its type>.png."""
    return os.path.join(main_dir, *BOXART_FOLDER, VIDEO_COVER_FOLDER, _safe_folder_name(os.path.splitext(os.path.basename(str(video_path)))[0]) + COVER_EXT)


def move_old_covers(main_dir):
    """Moves each cover kept the old way (boxart/<console>/<game>/cover.png) to boxart/<console>/<game>.png, never over a cover already there, and removes the emptied game folder; returns how many moved. Nothing to do once no old folder is left."""
    root = os.path.join(main_dir, *BOXART_FOLDER)
    moved = 0
    try:
        consoles = [c for c in os.listdir(root) if c not in NOT_CONSOLE_FOLDERS and os.path.isdir(os.path.join(root, c))]
    except FileNotFoundError:
        # WARNING: the normal end: no cover has been kept yet.
        return 0
    except OSError as exc:
        log.warning("[COVER ART] the covers folder %s could not be read to move the old covers: %s", root, exc)
        return 0
    for console in consoles:
        console_dir = os.path.join(root, console)
        for game in os.listdir(console_dir):
            old = os.path.join(console_dir, game, COVER_FILE)
            if not os.path.isfile(old):
                continue
            new = os.path.join(console_dir, game + COVER_EXT)
            try:
                if not os.path.exists(new):
                    os.replace(old, new)
                    moved += 1
                else:
                    os.remove(old)
                if not os.listdir(os.path.join(console_dir, game)):
                    os.rmdir(os.path.join(console_dir, game))
            except OSError as exc:
                log.warning("[COVER ART] the cover of %s (%s) stays where it was: %s", game, console, exc)
    if moved:
        log.info("[COVER ART] %d cover(s) moved to <console>/<game name>.png", moved)
    return moved


def has_cover(main_dir, console, game):
    """True when the game already has its cover."""
    return os.path.isfile(cover_path(main_dir, console, game))


def games_without_cover(main_dir, games):
    """The (console, game, rom path) entries of `games` that have no cover yet, in the order given."""
    return [g for g in games if not has_cover(main_dir, g[0], g[1])]


def libretro_file_name(name):
    """A Libretro Thumbnails name as its file name (its odd characters written as _)."""
    return "".join("_" if c in _LIBRETRO_BAD_CHARS else c for c in str(name)) + ".png"


def _list_file(main_dir, console):
    return os.path.join(main_dir, *LIST_FOLDER, "%s.json" % _safe_folder_name(console))


def _repo(console):
    """The console's Libretro Thumbnails repository on GitHub (its system name with _ for each space), or None when it has no Libretro name."""
    # WARNING: owner 2026-12-02 (send_logs11, "all my games failed when i scrapped for images"): thumbnails.libretro.com answered 404 for every console's folder list, so no game found a cover; the same pictures are read from their GitHub repositories.
    system = LIBRETRO_SYSTEMS.get(console)
    if not system:
        return None
    return system.replace(" ", "_")


def _list_url(console):
    repo = _repo(console)
    return None if repo is None else LIST_URL.format(repo=urllib.parse.quote(repo))


def _picture_url(console, file_name):
    repo = _repo(console)
    return None if repo is None else PICTURE_URL.format(repo=urllib.parse.quote(repo), file=urllib.parse.quote(file_name))


def _read_url(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": "RetroTVEmulator"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def box_art_names(main_dir, console, fetch=None, now=None):
    """Every box art name Libretro Thumbnails has for the console (its file names without .png), kept in memory and on disk for LIST_KEEP_SECONDS; [] when the console has no Libretro name or the list cannot be read. `fetch(url, timeout)` is replaceable for tests."""
    now = time.time() if now is None else now
    with _lists_lock:
        held = _lists.get(console)
    if held is not None and now - held[0] < LIST_KEEP_SECONDS:
        return held[1]
    path = _list_file(main_dir, console)
    saved = None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        if now - float(saved.get("at", 0)) < LIST_KEEP_SECONDS and isinstance(saved.get("names"), list):
            with _lists_lock:
                _lists[console] = (float(saved["at"]), saved["names"])
            return saved["names"]
    except FileNotFoundError:
        # WARNING: the normal case: this console's list was never read on this PC.
        pass
    except Exception as _swallowed_error:
        _log_swallowed("cover_art.box_art_names: reading the kept list", _swallowed_error)
    url = _list_url(console)
    if url is None:
        log.warning("[COVER ART] %s has no Libretro Thumbnails name, so it has no covers to search", console)
        return []
    started = time.monotonic()
    try:
        listing = json.loads((fetch or _read_url)(url, FETCH_TIMEOUT_SECONDS).decode("utf-8", "replace"))
        entries = listing["tree"]
    except Exception as exc:
        # WARNING: owner 2026-12-06: "trying to search new names, nothing ever comes up"; a list that cannot be read now (GitHub refusing it, no network) falls back to the one kept on this PC however old it is, so the search still has names.
        _kept = saved.get("names") if isinstance(saved, dict) and isinstance(saved.get("names"), list) else None
        log.warning("[COVER ART] the Libretro Thumbnails list for %s could not be read (%s): %s; %s", console, url, exc,
                    "the list kept on this PC (%d name(s)) is used" % len(_kept) if _kept else "no list is kept on this PC, so nothing can be searched")
        return list(_kept) if _kept else []
    names = sorted({str(e.get("path", ""))[:-4] for e in entries
                    if isinstance(e, dict) and e.get("type") == "blob" and str(e.get("path", "")).lower().endswith(".png") and "/" not in str(e.get("path", ""))})
    log.info("[COVER ART] read the Libretro Thumbnails list for %s: %d box art name(s) in %.1fs", console, len(names), time.monotonic() - started)
    with _lists_lock:
        _lists[console] = (now, names)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"at": now, "names": names}, fh)
    except OSError as _swallowed_error:
        _log_swallowed("cover_art.box_art_names: keeping the list", _swallowed_error)
    return names


def _fold(text):
    """The text in small letters with its accents taken off (Pok\u00e9mon reads as pokemon)."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c)).lower()


def _words(text):
    return _WORD_RE.findall(_fold(text))


def best_matches(names, search, limit=None):
    """The names that best match the search words, best first: the most search words found whole, then the most found as part of a word (zeld in zelda), then the fewest words left over, then the shortest; accents do not count; [] for an empty search."""
    limit = SEARCH_RESULTS if limit is None else limit
    wanted = _words(search)
    if not wanted:
        return []
    scored = []
    for name in names:
        have = _words(name)
        if not have:
            continue
        hit = sum(1 for w in wanted if w in have)
        part = sum(1 for w in wanted if w not in have and len(w) >= PART_WORD_MIN and any(w in h for h in have))
        if hit + part == 0:
            continue
        scored.append((-hit, -part, len([w for w in have if w not in wanted]), len(name), name))
    scored.sort()
    return [s[4] for s in scored[:limit]]


def sure_match(names, game):
    """(name, []) when one box art surely is the game's: the same name as the game, or the only one holding every word of the game's name with the fewest words left over; (None, the closest names) when more than one could be it; (None, []) when none is near."""
    target = libretro_file_name(game).lower()
    for name in names:
        if libretro_file_name(name).lower() == target:
            return name, []
    found = best_matches(names, game)
    if not found:
        return None, []
    wanted = _words(game)

    def _fit(name):
        have = _words(name)
        return sum(1 for w in wanted if w in have), len([w for w in have if w not in wanted])
    best = _fit(found[0])
    if best[0] == len(wanted) and (len(found) == 1 or _fit(found[1]) != best):
        return found[0], []
    return None, found


def box_art_bytes(console, name, fetch=None):
    """The picture of the box art `name` of the console from Libretro Thumbnails (PNG bytes), or None when it cannot be fetched or is not a picture. `fetch(url, timeout)` is replaceable for tests."""
    url = _picture_url(console, libretro_file_name(name))
    if url is None:
        return None
    try:
        data = (fetch or _read_url)(url, FETCH_TIMEOUT_SECONDS)
        if len(data) <= _LINK_MAX_BYTES and data.strip().lower().endswith(b".png"):
            data = (fetch or _read_url)(_picture_url(console, data.strip().decode("utf-8", "replace").split("/")[-1]), FETCH_TIMEOUT_SECONDS)
    except Exception as exc:
        log.warning("[COVER ART] the box art '%s' (%s) could not be fetched: %s", name, console, exc)
        return None
    if not data.startswith(b"\x89PNG"):
        log.warning("[COVER ART] the box art '%s' (%s) is not a picture", name, console)
        return None
    return data


def save_cover(main_dir, console, game, data, name=""):
    """Keeps the picture `data` as the game's cover; True when it was saved."""
    path = cover_path(main_dir, console, game)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        part = path + ".part"
        with open(part, "wb") as fh:
            fh.write(data)
        os.replace(part, path)
    except OSError as exc:
        log.warning("[COVER ART] the cover for %s could not be saved: %s", game, exc)
        return False
    log.info("[COVER ART] %s (%s) has the cover '%s'", game, console, name)
    return True


def fetch_cover(main_dir, console, game, name, fetch=None):
    """Fetches the box art `name` of the console from Libretro Thumbnails and keeps it as the game's cover; True when it was saved."""
    data = box_art_bytes(console, name, fetch=fetch)
    return bool(data) and save_cover(main_dir, console, game, data, name)


def clear_all(main_dir):
    """Deletes every game cover kept (Clear Cover Art), never the videos' and songs' covers; returns how many were deleted."""
    root = os.path.join(main_dir, *BOXART_FOLDER)
    count = 0
    for folder, _dirs, files in os.walk(root, topdown=False):
        if os.path.relpath(folder, root).split(os.sep)[0] in NOT_CONSOLE_FOLDERS:
            continue
        for f in files:
            try:
                os.remove(os.path.join(folder, f))
                count += 1
            except OSError as _swallowed_error:
                _log_swallowed("cover_art.clear_all: deleting a cover", _swallowed_error)
        try:
            if folder != root:
                os.rmdir(folder)
        except OSError as _swallowed_error:
            _log_swallowed("cover_art.clear_all: removing an empty folder", _swallowed_error)
    return count


__all__ = ["cover_path", "video_cover_path", "move_old_covers", "has_cover", "games_without_cover", "libretro_file_name", "box_art_names", "best_matches", "box_art_bytes", "save_cover", "fetch_cover", "clear_all",
           "LIBRETRO_SYSTEMS", "COVER_FILE"]
