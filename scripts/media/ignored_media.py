"""ignored_media.py: the games, videos and CDs the Media Organizer was told to IGNORE.

They are left out of the Organizer's Scrapers lists and out of the program's own lists (the Games tab's ROM lists, the DVD
player's and the CD player's lists). One file, assets/data/ignored_media.json:
    {"games": {"<CONSOLE>": ["<game name>", ...]}, "paths": ["<video, DVD backup folder, CD folder, game file or any folder>", ...]}
A folder in "paths" hides everything in it (under_ignored).
Game names are matched without regard to capital letters; paths by their normalised form.
"""
import json
import logging
import os
import threading

log = logging.getLogger(__name__)

FILE_NAME = "ignored_media.json"
_lock = threading.Lock()
_cache = {"path": None, "stamp": None, "games": {}, "paths": set()}


def file_for(main_dir):
    """assets/data/ignored_media.json of the install whose main folder is main_dir."""
    return os.path.join(main_dir, "data", FILE_NAME)


def _norm(path):
    return os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")


def _load(main_dir):
    path = file_for(main_dir)
    try:
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        # WARNING: the normal end: nothing has been ignored on this PC yet.
        stamp = None
    except OSError as stat_error:
        log.warning("[IGNORED] %s could not be read: %s", path, stat_error)
        stamp = None
    with _lock:
        if _cache["path"] == path and _cache["stamp"] == stamp:
            return _cache["games"], _cache["paths"]
    games, paths = {}, set()
    if stamp is not None:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh) or {}
            for console, names in (data.get("games") or {}).items():
                games[str(console)] = {str(n).lower() for n in names or []}
            paths = {_norm(p) for p in data.get("paths") or []}
        except (OSError, ValueError, AttributeError) as read_error:
            log.warning("[IGNORED] %s could not be read, nothing is ignored meanwhile: %s", path, read_error)
    with _lock:
        _cache.update(path=path, stamp=stamp, games=games, paths=paths)
    return games, paths


def game_ignored(main_dir, console, game):
    """True when the game (its name as the program lists it) of the console was ignored."""
    games, _paths = _load(main_dir)
    return str(game).lower() in games.get(str(console), ())


def path_ignored(main_dir, path):
    """True when the video, DVD backup folder or CD folder was ignored."""
    _games, paths = _load(main_dir)
    return bool(paths) and _norm(path) in paths


def under_ignored(main_dir, path):
    """True when the path, or a folder it is in, was hidden (a hide above a folder added for the Games, the DVD or the CD player does not reach into it)."""
    # WARNING: owner 2026-12-12: "click on a folder or file and hide it"
    return hidden_check(main_dir)(path)


def hidden_check(main_dir):
    """under_ignored with the hidden list and the added folders read once, for a whole list."""
    # WARNING: owner 2026-12-18 ("i added every drive but one i added my own folders"): a drive hidden from an earlier every-drive list (F:\\) hides what is on it, but not inside a folder added on it: adding the folder says its media is wanted.
    _games, paths = _load(main_dir)
    paths = set(paths or ())
    added = _added_folders(main_dir) if paths else set()

    def under(path):
        if not paths or not path:
            return False
        here = _norm(path)
        while True:
            key = here.rstrip("\\/")
            if key in paths:
                return True
            if key in added:
                return False
            up = os.path.dirname(here)
            if not up or up == here:
                return False
            here = up
    return under


def _added_folders(main_dir):
    """Every folder added for the Games, the DVD and the CD player, as _norm keys."""
    try:
        import media_folders
        return {_norm(f) for part in media_folders.PARTS for f in media_folders.folders(main_dir, part)}
    except Exception as read_error:
        log.warning("[IGNORED] the added folders could not be read, so a hide above one reaches into it: %s", read_error)
        return set()


def bring_back_path(main_dir, path):
    """UNHIDE on one row: the video, CD, game file or folder hidden itself is listed again; True when it was hidden."""
    games, paths = _load(main_dir)
    if _norm(path) not in paths:
        return False
    _write(main_dir, {c: set(n) for c, n in games.items()}, set(paths) - {_norm(path)})
    return True


def _write(main_dir, games, paths):
    path = file_for(main_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"games": {c: sorted(n) for c, n in sorted(games.items()) if n}, "paths": sorted(paths)}, fh, indent=1)
    os.replace(tmp, path)


def ignore_game(main_dir, console, game):
    """HIDE: the game leaves the Scrapers list and the program's ROM list."""
    games, paths = _load(main_dir)
    games = {c: set(n) for c, n in games.items()}
    games.setdefault(str(console), set()).add(str(game).lower())
    _write(main_dir, games, paths)


def ignore_path(main_dir, path):
    """HIDE: the video, DVD backup folder or CD folder leaves the Scrapers list and the DVD or CD player's list."""
    games, paths = _load(main_dir)
    _write(main_dir, {c: set(n) for c, n in games.items()}, set(paths) | {_norm(path)})


def bring_back_games(main_dir, found):
    """UNHIDE: of these games ((console, game name) pairs), the ignored ones are listed again; returns how many came back."""
    # WARNING: owner 2026-12-10: "if you ignore one, and decide you want it back, you should see start scan be not grey anymore ... that way start scan can grab it again".
    games, paths = _load(main_dir)
    games = {c: set(n) for c, n in games.items()}
    back = 0
    for console, name in found or ():
        held = games.get(str(console))
        if held and str(name).lower() in held:
            held.discard(str(name).lower())
            back += 1
    if back:
        _write(main_dir, games, paths)
    return back


__all__ = ["FILE_NAME", "file_for", "game_ignored", "path_ignored", "ignore_game", "ignore_path", "bring_back_games", "under_ignored", "bring_back_path"]
