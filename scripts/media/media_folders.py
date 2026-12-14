"""media_folders.py: the folders the Games, the DVD player and the CD player look in, shared by the Retro TV Emulator and the Media Organizer.

Owner 2026-12-10: "we are going to need select folder for dvd, cd ... and in the organzier. so that they can limit the folder used to
search for movies and music"; 2026-12-12: "make sure add folder has a remove folder next to it. and each time folder is added unless its
already in a folder thats on the list, is added to the list, not replacing the list. these games, videos, etc show up in those folder in
the app unless you hide or unhide them"; "picking there adds to the folder in organizer adding limiting all media across all drives to
what you added. adding more does not remove media".

One file, assets/data/media_folders.json:
    {"DVD": ["<folder>", ...], "CD": [...], "GAMES": [...], "GAME_ROMS": {"<CONSOLE>": ["<ROM path>", ...]}}
An empty DVD or CD list is every drive. The Organizer's ADD FOLDER and REMOVE FOLDER (each part of its Scrapers tab) and the program's
DVD FOLDER and CD FOLDER (they only add) write the lists; GAME_ROMS is what the Organizer sorted out of the GAMES folders, the way
Scan For Roms sorts, so the program lists those games under their consoles. A file of an older copy holds one folder per player as a
string (empty for every drive): it is read as a list of that one folder.
"""
import json
import logging
import os
import threading

log = logging.getLogger(__name__)

FILE_NAME = "media_folders.json"
PARTS = ("DVD", "CD", "GAMES")
_lock = threading.Lock()

# WARNING: owner 2026-12-10 ("it went not responding and never recovered"): a look through every drive leaves out the folders that never hold a viewer's videos or CDs (Windows and the programs' folders), with the folders whose name starts with . or $; the Organizer's START SCAN and the program's Cover Art list use the same list.
DRIVE_WALK_SKIP = {"windows", "windows.old", "program files", "program files (x86)", "programdata", "appdata", "system volume information", "recovery",
                   "msocache", "perflogs", "intel", "amd", "nvidia", "drivers", "_internal", "node_modules", "site-packages", "__pycache__"}


def walk_skips(name):
    """True for a folder a look through every drive leaves out."""
    import game_library
    low = str(name).lower()
    return low.startswith((".", "$")) or low in DRIVE_WALK_SKIP or game_library.scan_skips_folder(name)


def file_for(main_dir):
    """assets/data/media_folders.json of the install whose main folder is main_dir."""
    return os.path.join(main_dir, "data", FILE_NAME)


def _read(main_dir):
    path = file_for(main_dir)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        # WARNING: the normal end: no folder has been picked on this PC yet, every drive is looked in.
        return {}
    except (OSError, ValueError) as read_error:
        log.warning("[MEDIA FOLDERS] %s could not be read, every drive is looked in meanwhile: %s", path, read_error)
        return {}


def has_folder_saved(main_dir, part):
    """True when the file holds an answer for the part (a list, or an older copy's one folder or empty)."""
    return str(part) in _read(main_dir)


def _as_list(value):
    if isinstance(value, str):
        return [os.path.normpath(value)] if value else []
    return [os.path.normpath(str(v)) for v in value or [] if v]


def folders(main_dir, part):
    """The folders the part (DVD, CD or GAMES) looks in, in the order they were added; empty is every drive (DVD, CD) or none (GAMES)."""
    if not main_dir:
        return []
    return _as_list(_read(main_dir).get(str(part)))


def _key(path):
    return os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")


def inside(path, folder):
    """True when path is folder or inside it."""
    p, f = _key(path), _key(folder)
    return p == f or p.startswith(f + os.sep)


def _write(main_dir, data, what):
    path = file_for(main_dir)
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, path)
        return True
    except OSError as write_error:
        log.warning("[MEDIA FOLDERS] %s could not be saved in %s: %s", what, path, write_error)
        return False


def add_folder(main_dir, part, chosen):
    """ADD FOLDER (and the program's DVD FOLDER and CD FOLDER): the folder joins the part's list; "inside" when it is already in a folder of the list (nothing changes), "added" when it joined, "" when it could not be saved. A folder that holds folders of the list takes their place."""
    if not main_dir or str(part) not in PARTS or not chosen:
        return ""
    chosen = os.path.normpath(str(chosen))
    with _lock:
        data = _read(main_dir)
        listed = _as_list(data.get(str(part)))
        holder = next((f for f in listed if inside(chosen, f)), None)
        if holder is not None:
            log.info("[MEDIA FOLDERS] %s is in %s, already on the %s list; nothing added", chosen, holder, part)
            return "inside"
        covered = [f for f in listed if inside(f, chosen)]
        data[str(part)] = [f for f in listed if f not in covered] + [chosen]
        if not _write(main_dir, data, "the %s folders" % part):
            return ""
    log.info("[MEDIA FOLDERS] %s added to the %s list (%d folder(s)%s)", chosen, part, len(data[str(part)]),
             "; it holds %s, which it takes the place of" % ", ".join(covered) if covered else "")
    return "added"


def remove_folder(main_dir, part, chosen):
    """REMOVE FOLDER: the folder leaves the part's list (and for GAMES, the games sorted out of it); True when it was on the list and the list was saved."""
    if not main_dir or str(part) not in PARTS or not chosen:
        return False
    with _lock:
        data = _read(main_dir)
        listed = _as_list(data.get(str(part)))
        kept = [f for f in listed if _key(f) != _key(chosen)]
        if len(kept) == len(listed):
            return False
        data[str(part)] = kept
        if str(part) == "GAMES":
            data["GAME_ROMS"] = {c: [p for p in paths if not inside(p, chosen)] for c, paths in (data.get("GAME_ROMS") or {}).items()}
        if not _write(main_dir, data, "the %s folders" % part):
            return False
    log.info("[MEDIA FOLDERS] %s removed from the %s list (%d left%s)", chosen, part, len(kept), "; every drive is looked in" if not kept and part != "GAMES" else "")
    return True


def game_roms(main_dir):
    """{console: [ROM path, ...]}: the games the Organizer sorted out of the GAMES folders."""
    if not main_dir:
        return {}
    held = _read(main_dir).get("GAME_ROMS") or {}
    return {str(c): [str(p) for p in paths or []] for c, paths in held.items()} if isinstance(held, dict) else {}


def set_game_roms(main_dir, found):
    """Saves the games sorted out of the GAMES folders ({console: [ROM path, ...]}), only those still in a folder of the list."""
    if not main_dir:
        return False
    with _lock:
        data = _read(main_dir)
        listed = _as_list(data.get("GAMES"))
        data["GAME_ROMS"] = {str(c): sorted({str(p) for p in paths if any(inside(p, f) for f in listed)}) for c, paths in (found or {}).items()}
        data["GAME_ROMS"] = {c: p for c, p in data["GAME_ROMS"].items() if p}
        return _write(main_dir, data, "the games of the GAMES folders")
