"""media_folders.py: the folder the DVD player and the CD player look in, shared by the Retro TV Emulator and the Media Organizer.

Owner 2026-12-10: "we are going to need select folder for dvd, cd ... and in the organzier. so that they can limit the folder used to
search for movies and music"; "if the folder is not selected it looks everywhere for files, each one has its own folder selection in
each of its menus. if selected in either menu thats where it pulls from"; and This PC picked means every drive again.

One file, main/data/media_folders.json:
    {"DVD": "<folder, or empty for every drive>", "CD": "<folder, or empty for every drive>"}
The program's DVD FOLDER and CD FOLDER (Games tab, the DVD and CD players' Customize sub menu) and the Organizer's Videos and
Music parts of its Scrapers tab read and write the same file, so a folder picked in one is the one the other uses.
"""
import json
import logging
import os
import threading

log = logging.getLogger(__name__)

FILE_NAME = "media_folders.json"
PLAYERS = ("DVD", "CD")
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
    """main/data/media_folders.json of the install whose main folder is main_dir."""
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


def has_folder_saved(main_dir, player):
    """True when the file holds an answer for the player (a folder, or empty for every drive)."""
    return str(player) in _read(main_dir)


def folder(main_dir, player):
    """The folder the player (DVD or CD) looks in, or "" for every drive."""
    if not main_dir:
        return ""
    return str(_read(main_dir).get(str(player)) or "")


def set_folder(main_dir, player, chosen):
    """Saves the folder the player looks in ("" for every drive); True when it was written."""
    if not main_dir or str(player) not in PLAYERS:
        return False
    path = file_for(main_dir)
    with _lock:
        data = _read(main_dir)
        data[str(player)] = os.path.normpath(str(chosen)) if chosen else ""
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, path)
        except OSError as write_error:
            log.warning("[MEDIA FOLDERS] the %s folder could not be saved in %s: %s", player, path, write_error)
            return False
    log.info("[MEDIA FOLDERS] the %s player now looks in %s", player, data[str(player)] or "every drive")
    return True
