"""found_media.py: the one list of the videos, DVD backups and backed-up CDs on this computer that every part of the program shares.

The server service keeps it (FoundMediaKeeper: at its start and every FOUND_MEDIA_LOOK_EVERY_SECONDS, gently while someone watches); the
Media Organizer's Videos, Captions and Music read it at once; a part that finds it missing or old looks itself, with the same look, and
saves what it found for the others. It is assets/data/found_media.json, so a moved file or a moved project is followed by the program's
one path rewrite (project_move) like every other saved path.
"""
import json
import logging
import os
import string
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import time

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: Settings
# ============================================================================
try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    log.warning("[FAILURE] found_media: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)

# WARNING: the fallback values below must match FOUND_MEDIA_LOOK_EVERY_SECONDS, FOUND_MEDIA_STALE_SECONDS, FOUND_MEDIA_WATCHED_PAUSE_SECONDS and FOUND_MEDIA_KEEPER_CHECK_SECONDS in performance_governor.py; they are used only when that module fails to import.
LOOK_EVERY_S = _gov.FOUND_MEDIA_LOOK_EVERY_SECONDS if _gov is not None else 3600.0
KEEPER_CHECK_S = _gov.FOUND_MEDIA_KEEPER_CHECK_SECONDS if _gov is not None else 60.0
STALE_S = _gov.FOUND_MEDIA_STALE_SECONDS if _gov is not None else 7200.0
WATCHED_PAUSE_S = _gov.FOUND_MEDIA_WATCHED_PAUSE_SECONDS if _gov is not None else 0.05
FILE_NAME = "found_media.json"
PARTS = ("videos", "cds")
_write_lock = threading.Lock()


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


# ============================================================================
# SECTION: The list on disk
# ============================================================================


def path_in(folder):
    """The list's file in a data folder."""
    return os.path.join(folder, FILE_NAME)


def data_folder(main_dir):
    """The data folder (assets/data) of the install whose main folder is main_dir."""
    import media
    return os.path.join(main_dir, media.SCAN_DATA_FOLDER_NAME)


def read(folder):
    """{"videos": [...], "cds": [...], "at": {part: epoch}} as kept in folder, or None when nothing was kept yet."""
    try:
        with open(path_in(folder), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        # WARNING: the normal end: no part has looked yet.
        return None
    except (OSError, ValueError) as read_error:
        _log_swallowed("found_media.read: %s" % path_in(folder), read_error)
        return None
    if not isinstance(data, dict):
        return None
    data.setdefault("at", {})
    return data


def age(folder, part):
    """Seconds since the part was last looked for, or None when it never was."""
    data = read(folder) or {}
    at = (data.get("at") or {}).get(part)
    return None if not isinstance(at, (int, float)) else max(0.0, time.time() - float(at))


def save(folder, part, found):
    """Keeps what a look found for one part (videos or cds); the other part is left as it was."""
    if part not in PARTS:
        raise ValueError("no such part: %r" % (part,))
    with _write_lock:
        data = read(folder) or {"at": {}}
        data[part] = list(found)
        data.setdefault("at", {})[part] = time.time()
        os.makedirs(folder, exist_ok=True)
        tmp = path_in(folder) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, path_in(folder))


# ============================================================================
# SECTION: The look
# ============================================================================


def drives():
    """The drives of this computer that answer: (fixed and other drives, optical drives)."""
    import media
    fixed, optical = [], []
    for letter in string.ascii_uppercase[2:]:
        root = letter + ":\\"
        if not os.path.exists(root):
            continue
        (optical if media.is_optical_drive_root(root) else fixed).append(root)
    return fixed, optical


def search_roots(main_dir, player):
    """(folders to look through, optical drives to read) for DVD or CD: the folders added for the player, else every drive; the discs in the drives always."""
    import media_folders
    added = media_folders.folders(main_dir, player) if main_dir else []
    fixed, optical = drives()
    if not added:
        return fixed, optical
    there = [f for f in added if os.path.isdir(f)]
    for f in added:
        if f not in there:
            log.warning("[FOUND MEDIA] the added %s folder %s is not there; it is not looked through until it is back", player, f)
    return there, optical


def _steps(roots, skips):
    """[(root, top folder or None)] to look through one at a time, so the look can say how far it is inside a drive; None stands for the files at the root itself. A junction or link is not followed (cd_audio.is_link)."""
    import cd_audio
    steps = []
    for root in roots:
        steps.append((root, None))
        try:
            with os.scandir(root) as it:
                tops = sorted(e.path for e in it if e.is_dir() and not cd_audio.is_link(e) and not skips(e.name))
        except OSError as read_error:
            log.info("[FOUND MEDIA] %s could not be read: %s", root, read_error)
            continue
        steps += [(root, top) for top in tops]
    return steps


def _is_link_path(path):
    """True for a junction or a symbolic link, which the look through the drives does not follow (see cd_audio.is_link)."""
    try:
        return os.path.islink(path) or bool(getattr(os.path, "isjunction", lambda _p: False)(path))
    except OSError:
        # WARNING: the normal end: a folder that can not even be looked at is passed over.
        return True


def _pause(watched):
    if watched is not None and watched():
        time.sleep(WATCHED_PAUSE_S)


def find_videos(roots, optical=(), progress=None, stop=None, watched=None):
    """Every video the DVD player plays under the roots (a DVD backup's VIDEO_TS folder is one video: the folder it is in), and the optical drives that hold a video DVD; progress(done, total) after each top folder."""
    import media
    from media_folders import walk_skips
    exts = set(media.VIDEO_DISPLAY_EXTS) | {".iso", ".vob"}
    progress = progress or (lambda done, total: None)
    stop = stop or (lambda: False)

    def plays(folder, name):
        # WARNING: owner 2026-12-11: "why is the dvd player registering a ps2 game as a video": an .iso that is a game disc is left off (media.dvd_player_plays).
        return os.path.splitext(name)[1].lower() in exts and not name.startswith((".", "$")) and media.dvd_player_plays(os.path.join(folder, name))

    steps = _steps(roots, walk_skips)
    found = []
    for n, (root, top) in enumerate(steps):
        if stop():
            break
        progress(n, len(steps))
        _pause(watched)
        if top is None:
            try:
                with os.scandir(root) as it:
                    names = [e.name for e in it if e.is_file()]
            except OSError as read_error:
                log.info("[FOUND MEDIA] %s could not be read: %s", root, read_error)
                continue
            found += [os.path.join(root, f) for f in names if plays(root, f)]
            continue
        if os.path.basename(top).upper() == "VIDEO_TS":
            found.append(os.path.dirname(top))
            continue
        for folder, dirs, files in os.walk(top):
            if stop():
                break
            if os.path.basename(folder).upper() == "VIDEO_TS":
                found.append(os.path.dirname(folder))
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not walk_skips(d) and not _is_link_path(os.path.join(folder, d))]
            if any(d.upper() == "VIDEO_TS" for d in dirs):
                continue
            found += [os.path.join(folder, f) for f in files if plays(folder, f)]
    for root in optical:
        try:
            if media.get_disc_info(root).get("has_video_ts"):
                found.append(root)
        except Exception as e:
            log.info("[FOUND MEDIA] the disc in %s could not be read: %s", root, e)
    progress(len(steps), len(steps))
    return sorted(set(found), key=lambda p: os.path.basename(p.rstrip("\\/")).lower())


def audio_cd_drives():
    """The drives that hold an audio CD now (Track01.cda and on)."""
    import cd_audio
    return [letter + ":\\" for letter in string.ascii_uppercase[2:] if os.path.exists(letter + ":\\") and cd_audio.disc_tracks(letter + ":\\")]


def find_cds(roots, with_discs=False, progress=None, stop=None, watched=None):
    """Every backed-up CD (a folder of songs) under the roots, and with with_discs the audio CDs in the drives; progress(done, total) after each top folder."""
    import cd_audio
    from media_folders import walk_skips
    progress = progress or (lambda done, total: None)
    stop = stop or (lambda: False)
    steps = _steps(roots, walk_skips)
    found = []
    for n, (root, top) in enumerate(steps):
        if stop():
            break
        progress(n, len(steps))
        _pause(watched)
        try:
            # WARNING: the root itself is looked at alone (limit 1); each top folder is looked through on its own.
            found += list(cd_audio.albums_under(root, limit=1) if top is None else cd_audio.albums_under(top, skip=walk_skips))
        except Exception as e:
            log.info("[FOUND MEDIA] the CDs in %s could not be listed: %s", top or root, e)
    if with_discs:
        found += audio_cd_drives()
    progress(len(steps), len(steps))
    return sorted(set(found), key=lambda p: (os.path.basename(p.rstrip("\\/")) or p).lower())


def look(main_dir, parts=PARTS, progress=None, stop=None, watched=None):
    """Looks for the parts (videos, cds) where the DVD and CD players look, saves each part that was looked for to the end, and returns {part: found}."""
    folder = data_folder(main_dir)
    out = {}
    for part in parts:
        if stop is not None and stop():
            break
        t0 = time.monotonic()
        if part == "videos":
            roots, optical = search_roots(main_dir, "DVD")
            found = find_videos(roots, optical, progress, stop, watched)
        else:
            roots, _optical = search_roots(main_dir, "CD")
            found = find_cds(roots, not media_folders_added(main_dir, "CD"), progress, stop, watched)
        if stop is not None and stop():
            break
        save(folder, part, found)
        out[part] = found
        log.info("[FOUND MEDIA] %s: %d found in %s in %.0f s; every part of the program reads this list", part, len(found), ", ".join(roots) or "no folder", time.monotonic() - t0)
    return out


def media_folders_added(main_dir, player):
    """True when folders were added for the player (then only those are looked through, and the discs in the drives are not added)."""
    import media_folders
    return bool(media_folders.folders(main_dir, player)) if main_dir else False


# ============================================================================
# SECTION: The service's keeper
# ============================================================================


class FoundMediaKeeper:
    """Service thread: looks for the videos and CDs at the service's start, again every LOOK_EVERY_S, and again when the DVD or CD FOLDER is changed; gently while someone watches a channel."""

    def __init__(self, main_dir_fn, watched_fn=None):
        self.main_dir_fn = main_dir_fn
        self.watched_fn = watched_fn
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = job_manager.thread("FoundMediaKeeper", self._run, lane="misc", loop=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _folders_stamp(self, main_dir):
        import media_folders
        try:
            st = os.stat(media_folders.file_for(main_dir))
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            # WARNING: the normal end: no DVD or CD FOLDER was picked yet.
            return None

    def _run(self):
        last_look, last_stamp = None, None
        while not self._stop.is_set():
            try:
                main_dir = self.main_dir_fn()
                stamp = self._folders_stamp(main_dir) if main_dir else None
                due = last_look is None or time.monotonic() - last_look >= LOOK_EVERY_S or stamp != last_stamp
                if main_dir and due:
                    look(main_dir, stop=self._stop.is_set, watched=self.watched_fn)
                    last_look, last_stamp = time.monotonic(), stamp
            except Exception as look_error:
                log.warning("[FOUND MEDIA] the look for videos and CDs failed; tried again in %.0f s: %s", LOOK_EVERY_S, look_error)
                last_look = time.monotonic()
            self._stop.wait(KEEPER_CHECK_S)


__all__ = ["FoundMediaKeeper", "look", "read", "save", "age", "data_folder", "find_videos", "find_cds", "search_roots", "drives", "STALE_S"]
