"""Cover art for ROMs (F1): front box art from Libretro Thumbnails.

Owns: where a game's cover is kept (assets/images/boxart/<console>/<game>/cover.png),
whether a game has one, the list of box art names Libretro Thumbnails has for a
console (read from the Libretro Thumbnails repositories on GitHub and kept for a while in assets/data/cover art),
finding the names that best match a search, and fetching one cover into place.
Does not own: the popups (ui.py, the main script) or which ROMs a console has
(the game deck; the main script hands the list in).

WARNING: owner 2026-11-28/29: front box art only, from Libretro Thumbnails;
ScreenScraper is for later.
"""
import hashlib
import io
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
# WARNING: the fallback numbers below must match COVER_ART_MAX_PX and COVER_ART_JPEG_QUALITY in performance_governor.py; they are used only when that module fails to import.
MAX_PX = getattr(_gov, "COVER_ART_MAX_PX", 1000) if _gov is not None else 1000
JPEG_QUALITY = getattr(_gov, "COVER_ART_JPEG_QUALITY", 92) if _gov is not None else 92
# WARNING: the fallback must match COVER_ART_PART_WORD_MIN in performance_governor.py; it is used only when that module fails to import.
PART_WORD_MIN = _gov.COVER_ART_PART_WORD_MIN if _gov is not None else 2

BOXART_FOLDER = ("images", "boxart")
LIST_FOLDER = ("data", "cover art")
COVER_FILE = "cover.png"
# WARNING: owner 2026-12-09: "cover art holds games folder, dvd folder and cd folder ... im fine with game name.png video name.png"; a game's cover is assets/images/boxart/<CONSOLE>/<game name>.png, a video's assets/images/boxart/DVDs/<video name>.png.
COVER_EXT = ".png"
VIDEO_COVER_FOLDER = "DVDs"
MUSIC_COVER_FOLDER = "CDs"
# WARNING: owner 2026-12-12 ("find out why my project is 34 gbs ... image folder is 23gb ... if it shares the same image, it actually shares that image. we dont need 100 copies of the same image for a series, just one they all use"): each picture is kept once in boxart/shared, named by its content; a cover that is the same picture as another is a small pointer file (<cover name>.same) holding that name.
SHARED_FOLDER = "shared"
POINTER_EXT = ".same"
NOT_CONSOLE_FOLDERS = (VIDEO_COVER_FOLDER, MUSIC_COVER_FOLDER, SHARED_FOLDER)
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
    """Where a game's cover is kept: assets/images/boxart/<console>/<game name>.png."""
    return os.path.join(main_dir, *BOXART_FOLDER, _safe_folder_name(console), _safe_folder_name(game) + COVER_EXT)


def video_cover_path(main_dir, video_path):
    """Where a video's cover is kept: assets/images/boxart/DVDs/<the video's file name without its type>.png."""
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


def _pointer(path):
    return os.path.splitext(str(path))[0] + POINTER_EXT


def _shared_dir(path):
    """boxart/shared for a cover anywhere under boxart (two folders up from <console or DVDs or CDs>/<name>.png)"""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(str(path)))), SHARED_FOLDER)


def picture_file(path):
    """The picture a cover kept at `path` is: the file itself, or the shared picture its pointer names; "" when it has none."""
    if not path:
        return ""
    if os.path.isfile(path):
        return path
    try:
        with open(_pointer(path), encoding="utf-8") as fh:
            name = fh.read().strip()
    except FileNotFoundError:
        # WARNING: the normal end: the cover has no own file and no pointer, it has no cover yet.
        return ""
    except OSError as exc:
        log.warning("[COVER ART] the pointer of %s could not be read: %s", path, exc)
        return ""
    shared = os.path.join(_shared_dir(path), os.path.basename(name))
    return shared if name and os.path.isfile(shared) else ""


def fit_picture(data):
    """(bytes, file type) a cover is kept as: no larger than MAX_PX on its longest side, a JPEG at JPEG_QUALITY unless it has see-through parts (then PNG); a picture already a JPEG of that size or smaller is kept exactly as it came. The picture as it was when it cannot be read as one."""
    # WARNING: owner 2026-12-12 ("fine save at whatever size we need that will reduce the storage size"): covers came at up to about 2000 px and were all turned into PNGs; the largest the program draws one is about 760 px.
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)); im.load()
    except Exception as exc:
        log.info("[COVER ART] a picture could not be read to keep it smaller, it is kept as it came: %s", exc)
        return data, COVER_EXT
    came_as = im.format
    big = max(im.size) > MAX_PX
    see_through = im.mode in ("RGBA", "LA", "P") and im.convert("RGBA").getextrema()[3][0] < 255
    if not big and not see_through and came_as == "JPEG":
        return data, ".jpg"
    if big:
        scale = MAX_PX / float(max(im.size))
        im = im.resize((max(1, round(im.size[0] * scale)), max(1, round(im.size[1] * scale))), Image.LANCZOS)
    out = io.BytesIO()
    if see_through:
        im.convert("RGBA").save(out, "PNG", optimize=True)
        kept = (out.getvalue(), COVER_EXT)
    else:
        im.convert("RGB").save(out, "JPEG", quality=int(JPEG_QUALITY), optimize=True)
        kept = (out.getvalue(), ".jpg")
    if big or len(kept[0]) < len(data) or came_as not in ("PNG", "JPEG"):
        return kept
    # WARNING: already as small as it gets: kept exactly as it came
    return data, (COVER_EXT if came_as == "PNG" else ".jpg")


# WARNING: owner 2026-12-18 ("make sure ... its deleting them if they were downloaded"): the shared pictures a cover change let go of, looked at by prune_replaced once the work that changed them ends.
_replaced = set()
_replaced_lock = threading.Lock()


def _note_replaced(path, new_name):
    """Notes the shared picture the cover at `path` pointed at before it points at new_name."""
    try:
        with open(_pointer(path), encoding="utf-8") as fh:
            old = os.path.basename(fh.read().strip())
    except OSError:
        return
    if old and old != new_name:
        with _replaced_lock:
            _replaced.add(os.path.join(_shared_dir(path), old))


def prune_replaced():
    """Removes the shared pictures a cover change let go of (since the last call) that no other cover points at; returns how many were removed."""
    with _replaced_lock:
        looked = set(_replaced)
        _replaced.clear()
    if not looked:
        return 0
    removed = 0
    by_shared = {}
    for path in looked:
        by_shared.setdefault(os.path.dirname(path), set()).add(os.path.basename(path))
    for shared_root, names in by_shared.items():
        root = os.path.dirname(shared_root)
        used = set()
        for folder, dirs, files in os.walk(root):
            if os.path.abspath(folder) == os.path.abspath(shared_root):
                dirs[:] = []
                continue
            for f in files:
                if f.endswith(POINTER_EXT):
                    try:
                        with open(os.path.join(folder, f), encoding="utf-8") as fh:
                            used.add(os.path.basename(fh.read().strip()))
                    except OSError as exc:
                        # WARNING: a pointer that cannot be read may point at one of these, so none of them is removed.
                        log.info("[COVER ART] the pointer %s could not be read, so the replaced pictures stay: %s", f, exc)
                        used |= names
        for name in names - used:
            try:
                os.remove(os.path.join(shared_root, name))
                removed += 1
            except OSError as exc:
                log.info("[COVER ART] the replaced picture %s stays: %s", name, exc)
    if removed:
        log.info("[COVER ART] %d replaced cover picture(s) no cover uses any more were removed", removed)
    return removed


def keep_picture(path, data):
    """Keeps the picture bytes `data` as the cover at `path`: made as small as it can be kept (fit_picture), once in boxart/shared (named by its content, so the same picture is never kept twice) and a pointer at the cover's name; a full copy kept there before is removed. Raises OSError when it cannot be written."""
    data, ext = fit_picture(data)
    name = hashlib.sha1(data).hexdigest()[:20] + ext
    shared = os.path.join(_shared_dir(path), name)
    os.makedirs(os.path.dirname(shared), exist_ok=True)
    if not os.path.isfile(shared):
        with open(shared + ".part", "wb") as fh:
            fh.write(data)
        os.replace(shared + ".part", shared)
    os.makedirs(os.path.dirname(os.path.abspath(str(path))), exist_ok=True)
    _note_replaced(path, name)
    with open(_pointer(path) + ".part", "w", encoding="utf-8") as fh:
        fh.write(name)
    os.replace(_pointer(path) + ".part", _pointer(path))
    if os.path.isfile(path):
        os.remove(path)


def move_picture(old, new):
    """A cover takes a new name (its game, video or CD was renamed): its file or its pointer moves; never over a cover already there. True when it moved."""
    if picture_file(new) or not picture_file(old):
        return False
    if os.path.isfile(old):
        os.makedirs(os.path.dirname(os.path.abspath(str(new))), exist_ok=True)
        os.replace(old, new)
    else:
        os.makedirs(os.path.dirname(os.path.abspath(str(new))), exist_ok=True)
        os.replace(_pointer(old), _pointer(new))
    return True


def keep_all_small(main_dir, should_stop=None, pause=None):
    """Once: every cover kept as its own file, and every shared picture larger than it needs to be, is kept again the way new ones are (fit_picture, then shared: the same result is kept once). Each cover's own file is removed only after its shared picture and its pointer are written, so a stop at any point loses no cover. pause() is called between covers. Returns (covers done, bytes before, bytes after)."""
    root = os.path.join(main_dir, *BOXART_FOLDER)
    shared_root = os.path.join(root, SHARED_FOLDER)
    before = after = done = 0
    for folder, dirs, files in os.walk(root):
        if os.path.abspath(folder) == os.path.abspath(shared_root):
            dirs[:] = []
            continue
        for f in sorted(files):
            if should_stop and should_stop():
                return done, before, after
            path = os.path.join(folder, f)
            try:
                if f.lower().endswith(COVER_EXT):
                    with open(path, "rb") as fh:
                        data = fh.read()
                    before += len(data)
                elif f.endswith(POINTER_EXT):
                    cover = os.path.splitext(path)[0] + COVER_EXT
                    shared = picture_file(cover)
                    if not shared:
                        continue
                    with open(shared, "rb") as fh:
                        data = fh.read()
                    if fit_picture(data)[0] == data:
                        continue
                    path = cover
                else:
                    continue
                keep_picture(path, data)
                done += 1
            except OSError as exc:
                log.warning("[COVER ART] %s stays as it was: %s", path, exc)
            if pause:
                pause()
    freed = prune_shared(main_dir)
    try:
        after = sum(os.path.getsize(os.path.join(shared_root, f)) for f in os.listdir(shared_root))
    except OSError as exc:
        log.info("[COVER ART] the shared pictures could not be measured: %s", exc)
    log.info("[COVER ART] %d cover(s) kept smaller and shared: their own files came to %.2f GB; every shared picture together is %.2f GB now (old shared pictures freed %.2f GB)",
             done, before / 1e9, after / 1e9, freed / 1e9)
    return done, before, after


def prune_shared(main_dir):
    """Removes the shared pictures no cover points at (a cover changed or was cleared); returns the bytes freed."""
    root = os.path.join(main_dir, *BOXART_FOLDER)
    shared_root = os.path.join(root, SHARED_FOLDER)
    if not os.path.isdir(shared_root):
        return 0
    used = set()
    for folder, dirs, files in os.walk(root):
        if os.path.abspath(folder) == os.path.abspath(shared_root):
            dirs[:] = []
            continue
        for f in files:
            if f.endswith(POINTER_EXT):
                try:
                    with open(os.path.join(folder, f), encoding="utf-8") as fh:
                        used.add(os.path.basename(fh.read().strip()))
                except OSError as exc:
                    log.info("[COVER ART] the pointer %s could not be read: %s", f, exc)
                    return 0
    freed = 0
    for f in os.listdir(shared_root):
        if f.lower().endswith((COVER_EXT, ".jpg")) and f not in used:
            try:
                freed += os.path.getsize(os.path.join(shared_root, f))
                os.remove(os.path.join(shared_root, f))
            except OSError as exc:
                log.info("[COVER ART] the unused shared picture %s stays: %s", f, exc)
    return freed


def has_cover(main_dir, console, game):
    """True when the game already has its cover."""
    return bool(picture_file(cover_path(main_dir, console, game)))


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
    # WARNING: owner 2026-12-15: cover downloads wait while a channel change holds background work, like every other scan.
    if _gov is not None:
        _gov.wait_while_tuning(None, "a cover art download")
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
        if not _kept:
            with _lists_lock:
                _unread[console] = str(exc)
        return list(_kept) if _kept else []
    with _lists_lock:
        _unread.pop(console, None)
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


# WARNING: owner 2026-12-17 ("make sure everything says what it should when an error goes off"): the consoles whose box art list could not be read the last time (GitHub refusing it, no network) and none is kept, so a scrape says the list could not be read, not that the game has no cover.
_unread = {}


def list_unreadable(console):
    """Why the console's box art list could not be read the last time it was asked for, with none kept on this PC; "" when it was read."""
    with _lists_lock:
        return _unread.get(console, "")


def _fold(text):
    """The text in small letters with its accents taken off (Pok\u00e9mon reads as pokemon)."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c)).lower()


def _words(text):
    return _WORD_RE.findall(_fold(text))


# WARNING: owner 2026-12-13 ("the image scraper is for english cover art only and they are all the same size. this image does not belong": Donkey Kong's Japanese Famicom box among the NES boxes): a box art is English when its name carries an English region or an En language tag; one tagged only with other regions or languages is never matched. A name with no tag at all is kept.
ENGLISH_REGIONS = ("usa", "europe", "world", "uk", "australia", "canada", "ireland", "new zealand", "en")
_TAG_RE = re.compile(r"\(([^)]*)\)")


def is_english_box_art(name):
    """True when a Libretro box art's name is for an English release: one of its tags (the parts in round brackets) names an English region or the En language, or it has no tags."""
    tags = _TAG_RE.findall(str(name))
    if not tags:
        return True
    parts = [p.strip().lower() for tag in tags for p in tag.split(",")]
    return any(p in ENGLISH_REGIONS for p in parts)


def _title_only(name):
    """A game's name without its tags in round or square brackets ((Japan), (Rev 1), [!]), so a ROM named for one region finds the English box of the same game."""
    return re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", str(name)).strip() or str(name)


def best_matches(names, search, limit=None):
    """The English box art names (is_english_box_art) that best match the search words, best first: the most search words found whole, then the most found as part of a word (zeld in zelda), then the fewest words left over, then the shortest; accents do not count; [] for an empty search."""
    limit = SEARCH_RESULTS if limit is None else limit
    names = [n for n in names if is_english_box_art(n)]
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
        # WARNING: Wine test 2026-12-18: the words left over are the title's own, not its tags; "Super Metroid (Japan, USA) (En,Ja)" lost to the hack "Super Metroid - Redux (USA)" because its region tags counted as four more words.
        scored.append((-hit, -part, len([w for w in _words(_title_only(name)) if w not in wanted]), len(name), name))
    scored.sort()
    return [s[4] for s in scored[:limit]]


def retroarch_match(names, candidates):
    """The box art named exactly like one of the candidates, tried in order, as RetroArch asks for thumbnails (owner 2026-12-19: "do it just like retroarch"): the name from the game database, the ROM's file name, the game's name, then each of those cut at its first bracket; None when no box art has one of those names."""
    exact = {libretro_file_name(n): n for n in names}
    folded = {}
    for n in names:
        folded.setdefault(libretro_file_name(n).lower(), n)
    tried = []
    for c in [c for c in candidates if c] + [re.split(r"\s*[\(\[]", str(c), maxsplit=1)[0].strip() for c in candidates if c]:
        if c and c not in tried:
            tried.append(c)
    for c in tried:
        file = libretro_file_name(c)
        if file in exact:
            return exact[file]
    for c in tried:
        found = folded.get(libretro_file_name(c).lower())
        if found:
            return found
    return None


# WARNING: owner 2026-12-20 ("i see the image when i scrape it but its still showing up not found bc its grabbing more then one image instead of checking it the way we said it should work like retroarch does it"): Libretro Thumbnails' names often differ from the game database's ("Ghostbusters (World) (v1.1)" has the box "Ghostbusters (USA, Europe) (En,Ja)"), and a disc has no checksum; when no box has the exact name, the English box of the same title is taken, of the ROM's own region when its name gives one, else USA, then World, then Europe.
_DEFAULT_REGIONS = ("usa", "world", "europe", "uk", "australia", "canada")
_EXTRA_TAGS = ("beta", "proto", "demo", "sample", "virtual console", "unl", "pirate", "hack", "aftermarket", "kiosk")


def _regions_of(name):
    """The regions a name's tags give, in order ((USA, Europe) -> usa, europe; (U) -> usa, world)."""
    out = []
    for tag in _TAG_RE.findall(str(name)) + re.findall(r"\[([^\]]*)\]", str(name)):
        for part in (p.strip().lower() for p in tag.split(",")):
            for r in _ROM_REGIONS.get(part, (part,) if part in ENGLISH_REGIONS + ("japan",) else ()):
                if r not in out:
                    out.append(r)
    return out


def title_match(names, candidates):
    """The English box of the same title as one of the candidates (the database name, the ROM's file name, the game's name), its region the ROM's own when a candidate's tags give one, else USA, World, Europe; its disc the ROM's disc; the plain release before a Beta, Proto or other extra one. None when no English box has that title."""
    english = [n for n in names if is_english_box_art(n)]
    wanted = []
    for c in candidates:
        for r in _regions_of(c or ""):
            if r not in wanted:
                wanted.append(r)
    order = [r for r in wanted if r != "japan"] + [r for r in _DEFAULT_REGIONS if r not in wanted]
    disc = next((m.group(1) for c in candidates if c for m in [re.search(r"disc\s*(\d+)", str(c), re.I)] if m), None)
    # WARNING: a second look takes the candidate's title before " - " ("Columns III - Revenge of Columns" has the box "Columns III (USA)"), for titles of two words or more, so one word ("Pitfall!") never takes another game's box.
    keys = [_words(_title_only(c or "")) for c in candidates] + [_words(_title_only(c or "").split(" - ")[0]) for c in candidates if " - " in _title_only(c or "")]
    for key in keys:
        if not key or (key not in keys[:len(candidates)] and len(key) < 2):
            continue
        same = [n for n in english if _words(_title_only(n)) == key]
        if not same:
            continue

        def rank(n):
            regions = _regions_of(n)
            low = n.lower()
            return (min((order.index(r) for r in regions if r in order), default=len(order)),
                    0 if disc is None or re.search(r"disc\s*%s\b" % disc, low) else 1,
                    sum(1 for t in _EXTRA_TAGS if t in low), len(n), n)
        return sorted(same, key=rank)[0]
    return None


def sure_match(names, game):
    """Only English box art counts (is_english_box_art), and the game's own tags are left out of its words. (name, []) when one box art surely is the game's: the same name as the game, or the only one holding every word of the game's name with the fewest words left over; (None, the closest names) when more than one could be it; (None, []) when none is near."""
    names = [n for n in names if is_english_box_art(n)]
    target = libretro_file_name(game).lower()
    for name in names:
        if libretro_file_name(name).lower() == target:
            return name, []
    own_tags = [p.strip().lower() for tag in _TAG_RE.findall(str(game)) + re.findall(r"\[([^\]]*)\]", str(game)) for p in tag.split(",")]
    game = _title_only(game)
    found = best_matches(names, game)
    if not found:
        return None, []
    wanted = _words(game)
    # WARNING: Wine test 2026-12-18 (the Organizer test the owner asked for): "Pitfall!" was given Pitfall II's box (fewer words left over than "Pitfall! - Pitfall Harry's Jungle Adventure"); a box whose own title, before " - ", is the game's name is the game, and a sequel never is.
    for title_of in (_title_only, lambda n: _title_only(n).split(" - ")[0]):
        same_title = [n for n in names if _words(title_of(n)) == wanted]
        if same_title:
            one = _one_release(same_title, own_tags)
            if one is not None:
                return one, []
            break

    def _fit(name):
        have = _words(_title_only(name))
        return sum(1 for w in wanted if w in have), len([w for w in have if w not in wanted])
    best = _fit(found[0])
    if best[0] == len(wanted) and (len(found) == 1 or _fit(found[1]) != best):
        return found[0], []
    return None, found


# WARNING: a ROM's own region tag ((U), (USA), (E) ...) and the box art regions that stand for it (a World box is the USA release too).
_ROM_REGIONS = {"u": ("usa", "world"), "usa": ("usa", "world"), "us": ("usa", "world"), "e": ("europe",), "europe": ("europe",), "eu": ("europe",),
                "w": ("world",), "world": ("world",), "uk": ("uk", "europe"), "a": ("australia",), "australia": ("australia",)}
_EXTRA_FREE = ("en", "ja", "fr", "de", "es", "it")


def _one_release(same_title, own_tags):
    """The one box that surely is the game among boxes of its title: the only one; or, when the ROM's name gives its region ((U), (USA), (E)), the box of that region (USA first, then World), the plain release before a Beta, Proto, Virtual Console or other extra tag. None when it is a choice: boxes of more than one title, or more than one region and the ROM names none (owner 2026-11-30: "if there is a question about which image, it asks you to pick")."""
    if len(same_title) == 1:
        return same_title[0]
    if len({tuple(_words(_title_only(n))) for n in same_title}) != 1:
        return None
    wanted = next((_ROM_REGIONS[t] for t in own_tags if t in _ROM_REGIONS), None)
    if wanted is None:
        return None

    def parts(name):
        return [p.strip().lower() for tag in _TAG_RE.findall(name) for p in tag.split(",")]
    fits = [n for n in same_title if any(r in parts(n) for r in wanted)]
    if not fits:
        return None
    return sorted(fits, key=lambda n: (min(wanted.index(r) for r in parts(n) if r in wanted),
                                       len([p for p in parts(n) if p not in ENGLISH_REGIONS and p not in _EXTRA_FREE]), len(n), n))[0]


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
    """Keeps the picture `data` as the game's cover (once, shared with every cover that is the same picture); True when it was saved."""
    path = cover_path(main_dir, console, game)
    try:
        keep_picture(path, data)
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
                count += 1 if f.endswith((COVER_EXT, POINTER_EXT)) else 0
            except OSError as _swallowed_error:
                _log_swallowed("cover_art.clear_all: deleting a cover", _swallowed_error)
        try:
            if folder != root:
                os.rmdir(folder)
        except OSError as _swallowed_error:
            _log_swallowed("cover_art.clear_all: removing an empty folder", _swallowed_error)
    prune_shared(main_dir)
    return count


__all__ = ["picture_file", "fit_picture", "keep_picture", "move_picture", "keep_all_small", "prune_shared", "prune_replaced", "SHARED_FOLDER", "POINTER_EXT", "cover_path", "video_cover_path", "move_old_covers", "has_cover", "games_without_cover", "libretro_file_name", "box_art_names", "best_matches", "is_english_box_art", "ENGLISH_REGIONS", "box_art_bytes", "save_cover", "fetch_cover", "clear_all",
           "LIBRETRO_SYSTEMS", "COVER_FILE", "retroarch_match", "title_match"]
