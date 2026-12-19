"""
Owns: what a game is to the program, shared by Channel 03 (game_deck.py), the program's cover scans and the Media Organizer (owner 2026-12-09: the scrapers move to the Organizer, which reads the games the same way the program does, R27): the game consoles in their order, their names, the file types each takes, a game's display name from its file name, each console's ROM folder, and the list of every game of some consoles.
Does not own: drawing, playing or scanning for games (game_deck.py), covers (cover_art.py), the DVD player's file types (game_deck.py adds them, they come from the video types).
"""
import logging
import os
import re

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: The consoles
# ============================================================================

# WARNING: owner 2026-11-28: the Games tab lists the consoles in the order of the README's console list (P1): home consoles, handhelds, arcade, then the heavier consoles; game_deck puts MENU and DVD in front of them.
GAME_CONSOLES = ("A2600", "A7800", "NES", "MASTERSYSTEM", "GENESIS", "SEGACD", "SNES", "JAGUAR", "32X", "PSX", "N64",
                 "GB", "LYNX", "GG", "GBC", "NGP", "NGPC", "GBA",
                 "ARCADE",
                 "SATURN", "DREAMCAST", "PS2", "GAMECUBE", "PSP")

CONSOLE_LABELS = {
    "GB":      "GAME BOY",
    "GBC":     "GAME BOY COLOR",
    "GBA":     "GAME BOY ADVANCE",
    "NES":     "NINTENDO ENTERTAINMENT SYSTEM",
    "SNES":    "SUPER NINTENDO",
    "GENESIS": "SEGA GENESIS",
    "N64":     "NINTENDO 64",
    "PSX":     "PLAYSTATION",
    "GG":      "GAME GEAR",
    "NGP":     "NEO GEO POCKET",
    "DVD":     "DVD VIDEO INTERACTIVE",
    "CD":      "COMPACT DISC",
    "MENU":    "MENU OPTIONS",
    "A2600":        "ATARI 2600",
    "NGPC":         "NEO GEO POCKET COLOR",
    "32X":          "SEGA 32X",
    "MASTERSYSTEM": "SEGA MASTER SYSTEM",
    "A7800":        "ATARI 7800",
    "SEGACD":       "SEGA CD",
    "JAGUAR":       "ATARI JAGUAR",
    "LYNX":         "ATARI LYNX",
    "ARCADE":       "ARCADE",
    "SATURN":       "SEGA SATURN",
    "DREAMCAST":    "SEGA DREAMCAST",
    "PS2":          "PLAYSTATION 2",
    "GAMECUBE":     "NINTENDO GAMECUBE",
    "PSP":          "PLAYSTATION PORTABLE",
}

ROM_EXTENSIONS = {
    "GB":      [".gb", ".zip", ".7z", ".rar"],
    "GBC":     [".gbc", ".gb", ".zip", ".7z", ".rar"],
    "GBA":     [".gba", ".zip", ".7z", ".rar"],
    "NES":     [".nes", ".zip", ".7z", ".rar"],
    "SNES":    [".smc", ".sfc", ".zip", ".7z", ".rar"],
    "GENESIS": [".md", ".gen", ".bin", ".smd", ".zip", ".7z", ".rar"],
    "N64":     [".n64", ".z64", ".v64", ".zip", ".7z", ".rar"],
    "PSX":     [".cue", ".bin", ".iso", ".chd", ".pbp", ".img", ".zip", ".7z", ".rar"],
    "GG":      [".gg", ".zip", ".7z", ".rar"],
    "NGP":     [".ngp", ".zip", ".7z", ".rar"],
    "A2600":        [".a26", ".bin", ".zip", ".7z", ".rar"],
    "NGPC":         [".ngc", ".zip", ".7z", ".rar"],
    "32X":          [".32x", ".bin", ".smd", ".md", ".zip", ".7z", ".rar"],
    "MASTERSYSTEM": [".sms", ".zip", ".7z", ".rar"],
    "A7800":        [".a78", ".bin", ".zip", ".7z", ".rar"],
    "SEGACD":       [".cue", ".chd", ".iso", ".m3u", ".zip", ".7z", ".rar"],
    "JAGUAR":       [".j64", ".jag", ".rom", ".abs", ".cof", ".zip", ".7z", ".rar"],
    "LYNX":         [".lnx", ".o", ".zip", ".7z", ".rar"],
    # WARNING: an arcade game is its whole romset zip; with no other ending listed here the zip is handed to the core as it is, never unpacked.
    "ARCADE":       [".zip", ".7z"],
    "SATURN":       [".cue", ".chd", ".iso", ".ccd", ".mds", ".m3u"],
    "DREAMCAST":    [".gdi", ".chd", ".cdi", ".cue", ".m3u"],
    "PS2":          [".iso", ".chd", ".cso", ".bin", ".cue"],
    "GAMECUBE":     [".iso", ".gcm", ".rvz", ".ciso", ".gcz"],
    "PSP":          [".iso", ".cso", ".pbp", ".chd"],
}

# WARNING: a "(Disc 2)" note is kept, so the discs of one game stay apart; every other bracketed or parenthesised note (region, version, dump tags) is left out of the name.
ROM_TAG_RE = re.compile(
    r"\s*[\(\[](?!\s*(?:disc|disk|cd)\s*\d)[^\(\)\[\]]*[\)\]]",
    re.IGNORECASE,
)
# WARNING: the folders a console's ROM folder holds that are never games (its bezels and borders).
NOT_GAME_FOLDERS = ("bezel", "border")
ROM_FOLDER_DEPTH = 4


# ============================================================================
# SECTION: Games
# ============================================================================

def clean_rom_name(name):
    """A game's display name from its file name (no type): its region, version and dump notes left out, spaces tidied."""
    cleaned = ROM_TAG_RE.sub("", name).strip(" -_")
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned if cleaned else name


def rom_dir(main_dir, console, folder_overrides=None):
    """The console's ROM folder: the one picked for it (the settings' console_rom_dir) when it exists, else assets/roms/<console>."""
    override = (folder_overrides or {}).get(console, "")
    if override and os.path.isdir(override):
        return override
    return os.path.join(main_dir, "roms", console)


def _game_ignored(main_dir, console, name):
    try:
        import ignored_media
        return ignored_media.game_ignored(main_dir, console, name)
    except Exception as ignore_error:
        log.warning("[GAMES] the ignored games could not be read: %s", ignore_error)
        return False


def games(main_dir, consoles, folder_overrides=None, added_by_hand=None, with_ignored=False):
    """(console, game name, ROM path) of every game of the consoles: the files of each console's types in its ROM folder (and its folders a few deep, never its bezels), then the ROMs added by hand (the settings' console_roms_manual); one entry per game name a console; the ignored ones only with with_ignored. Never raises."""
    found = []
    for console in consoles:
        exts = tuple(e.lower() for e in ROM_EXTENSIONS.get(console, []))
        seen = set()
        paths = []
        try:
            root = rom_dir(main_dir, console, folder_overrides)
            if os.path.isdir(root):
                base_depth = root.rstrip("\\/").count(os.sep)
                for folder, dirs, files in os.walk(root):
                    if folder.count(os.sep) - base_depth >= ROM_FOLDER_DEPTH:
                        dirs[:] = []
                    dirs[:] = [d for d in dirs if d.lower() not in NOT_GAME_FOLDERS]
                    paths.extend(os.path.join(folder, f) for f in sorted(files) if f.lower().endswith(exts))
        except OSError as read_error:
            log.warning("[GAMES] %s's ROM folder could not be read, its games there are not listed: %s", console, read_error)
        paths.extend((added_by_hand or {}).get(console, []) or [])
        for path in paths:
            name = clean_rom_name(os.path.splitext(os.path.basename(path))[0])
            # WARNING: owner 2026-12-10: a game the Media Organizer was told to IGNORE is left out (ignored_media).
            if not with_ignored and _game_ignored(main_dir, console, name):
                continue
            if name.lower() not in seen:
                seen.add(name.lower())
                found.append((console, name, path))
    return found



# ============================================================================
# SECTION: Sorting a folder's ROMs to their consoles (Scan For Roms, the Media Organizer's ADD FOLDER)
# ============================================================================

CONSOLE_FOLDER_ALIASES = {
    "GB":           ["gb", "gameboy", "game boy"],
    "GBC":          ["gbc", "gameboy color", "game boy color", "gb color"],
    "GBA":          ["gba", "gameboy advance", "game boy advance"],
    "NES":          ["nes", "nintendo", "nintendo entertainment system", "famicom"],
    "SNES":         ["snes", "super nintendo", "super nintendo entertainment system", "super nes", "super famicom", "sfc"],
    "GENESIS":      ["genesis", "sega genesis", "megadrive", "mega drive", "sega md", "md"],
    "N64":          ["n64", "nintendo64", "nintendo 64"],
    "PSX":          ["psx", "playstation", "playstation1", "playstation 1",
                      "ps1", "psone", "ps one", "sony playstation"],
    "GG":           ["gg", "gamegear", "game gear", "sega game gear"],
    "NGP":          ["ngp", "neogeopocket", "neo geo pocket"],
    "NGPC":         ["ngpc", "neogeopocketcolor", "neo geo pocket color"],
    "DVD":          ["dvd", "dvds", "dvd video", "movies", "movie"],
    "A2600":        ["a2600", "atari2600", "atari 2600", "2600"],
    "32X":          ["32x", "sega32x", "sega 32x"],
    "MASTERSYSTEM": ["mastersystem", "master system", "sega master system", "sms"],
    "A7800":        ["a7800", "atari7800", "atari 7800", "7800"],
    "SEGACD":       ["segacd", "sega cd", "megacd", "mega cd", "sega mega cd"],
    "JAGUAR":       ["jaguar", "atari jaguar"],
    "LYNX":         ["lynx", "atari lynx"],
    "ARCADE":       ["arcade", "mame", "fbneo", "finalburn neo"],
    "SATURN":       ["saturn", "sega saturn"],
    "DREAMCAST":    ["dreamcast", "sega dreamcast"],
    "PS2":          ["ps2", "playstation2", "playstation 2", "sony playstation 2"],
    "GAMECUBE":     ["gamecube", "game cube", "nintendo gamecube"],
    "PSP":          ["psp", "playstation portable"],
}


def _normalize_folder_name(name):
    """Lowercase and collapse every run of non-alphanumeric characters into a single space, e.g."""
    return re.sub(r"[^a-z0-9]+", " ", str(name).lower()).strip()


_CONSOLE_ALIAS_PAIRS = sorted(
    (
        (_normalize_folder_name(alias), _normalize_folder_name(alias).replace(" ", ""), console)
        for console, aliases in CONSOLE_FOLDER_ALIASES.items()
        for alias in aliases
    ),
    key=lambda pair: len(pair[1]),
    reverse=True,
)


# WARNING: owner 2026-12-18 ("i selected a folder full of folders full of roms and it only selected one of them"): a maker's name alone is that console only when it is the folder's whole name; "Nintendo DS" or "Nintendo Wii" is not the NES.
WHOLE_NAME_ONLY_ALIASES = {"nintendo"}


def match_console_for_folder_name(name):
    """Return the console key whose folder-name aliases best match `name`, or None."""
    norm = _normalize_folder_name(name)
    if not norm:
        return None
    joined = norm.replace(" ", "")
    padded_norm = f" {norm} "
    for alias_norm, alias_joined, console in _CONSOLE_ALIAS_PAIRS:
        if not alias_joined:
            continue
        if alias_norm in WHOLE_NAME_ONLY_ALIASES:
            if norm == alias_norm:
                return console
            continue
        if f" {alias_norm} " in padded_norm:
            return console
        if " " in alias_norm and alias_joined in joined:
            return console
    return None

# WARNING: owner 2026-11-28 ("the cores grabbed random other folders and files"): the folder scans never walk into these folders, which hold RetroArch's own files or the app's saves, caches and bezels, never cores or games; matched by name, any case.
SCAN_SKIP_FOLDERS = {"assets", "autoconfig", "cheats", "config", "database", "downloads", "filters", "info", "layouts", "logs",
                     "overlays", "playlists", "recordings", "screenshots", "shaders", "thumbnails", "saves", "states",
                     "system", "bezel", "border", ".extracted_cache"}


def scan_skips_folder(name):
    """True for a folder the Scan For ROMs, Cores and BIOS walks never go into (SCAN_SKIP_FOLDERS)."""
    return str(name).lower() in SCAN_SKIP_FOLDERS


def find_roms_by_console(parent_folder, max_depth=4, progress_cb=None, cancel_cb=None, responsive=None, archive_ok=None, drive_root_of=None):
    """The ROMs under parent_folder sorted to their consoles, the Scan For Roms way: every folder named like a console (CONSOLE_FOLDER_ALIASES, up to max_depth deep) gives that console the files of its types (ROM_EXTENSIONS), never walking into SCAN_SKIP_FOLDERS; an archive is kept only when archive_ok(path, console) says it holds that console's files. Returns ({console: [paths]}, [drive roots that did not answer]); ({}, []) when cancelled."""
    responsive = responsive or (lambda _p: True)
    archive_ok = archive_ok or (lambda _p, _c: True)
    drive_root_of = drive_root_of or (lambda p: (os.path.splitdrive(str(p))[0] + "\\") if os.path.splitdrive(str(p))[0] else "/")
    matches, unresponsive = {}, set()

    def _candidate_files(folder, console, top_only=False):
        exts = set(ROM_EXTENSIONS.get(console, []))
        found = []
        if not responsive(folder):
            unresponsive.add(drive_root_of(folder))
            return found
        for root, dirs, files in os.walk(folder):
            if not responsive(root):
                unresponsive.add(drive_root_of(root))
                dirs[:] = []
                continue
            if top_only:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if not scan_skips_folder(d)]
            for fn in files:
                if fn.startswith(".") or fn.startswith("$"):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                if not exts or ext in exts:
                    found.append(os.path.join(root, fn))
        return found

    def _matched_folders(folder, depth):
        if depth > max_depth:
            return
        if not responsive(folder):
            unresponsive.add(drive_root_of(folder))
            return
        console = match_console_for_folder_name(os.path.basename(folder.rstrip("\\/")))
        try:
            entries = list(os.scandir(folder))
        except OSError as scan_error:
            log.warning("[GAMES] %s could not be listed while sorting ROMs: %s", folder, scan_error)
            if console:
                yield (folder, console, False)
            return
        if console:
            # WARNING: owner 2026-12-18 ("a folder full of folders full of roms ... only selected one of them"): a console's folder that holds other consoles' folders (a "Nintendo" folder with SNES and N64 in it) is looked into, each folder sorted to its own console, instead of all of it going to the first.
            others = False
            for entry in entries:
                try:
                    if entry.is_dir() and match_console_for_folder_name(entry.name) not in (None, console):
                        others = True
                        break
                except OSError:
                    continue
            if not others:
                yield (folder, console, False)
                return
            # WARNING: the ROMs lying in that console's folder itself stay that console's.
            yield (folder, console, True)
        for entry in entries:
            try:
                if entry.is_dir() and not entry.name.startswith((".", "$")) and not scan_skips_folder(entry.name):
                    if console and match_console_for_folder_name(entry.name) in (None, console):
                        # WARNING: the opened console folder's own sub folders (its games in folders) stay that console's, as before.
                        yield (entry.path, console, False)
                        continue
                    yield from _matched_folders(entry.path, depth + 1)
            except OSError as entry_error:
                log.warning("[GAMES] %s could not be read while sorting ROMs: %s", entry.path, entry_error)

    by_folder, total = [], 0
    for folder, console, top_only in _matched_folders(parent_folder, 0):
        if cancel_cb is not None and cancel_cb():
            return {}, []
        files = _candidate_files(folder, console, top_only)
        if files:
            by_folder.append((console, files))
            total += len(files)
    if progress_cb:
        progress_cb(0, total)
    done = 0
    for console, files in by_folder:
        kept = []
        for path in files:
            if cancel_cb is not None and cancel_cb():
                return {}, []
            if os.path.splitext(path)[1].lower() not in (".zip", ".7z", ".rar") or archive_ok(path, console):
                kept.append(path)
            done += 1
            if progress_cb:
                progress_cb(done, total)
        if kept:
            matches.setdefault(console, []).extend(kept)
    return matches, sorted(r for r in unresponsive if r)

__all__ = ["GAME_CONSOLES", "CONSOLE_LABELS", "ROM_EXTENSIONS", "ROM_TAG_RE", "clean_rom_name", "rom_dir", "games", "CONSOLE_FOLDER_ALIASES",
           "match_console_for_folder_name", "SCAN_SKIP_FOLDERS", "scan_skips_folder", "find_roms_by_console"]
