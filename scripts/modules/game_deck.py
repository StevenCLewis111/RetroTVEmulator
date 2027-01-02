"""External game deck: console carousel, ROM lists, DVD player screen, gamepad input and launchers.

WARNING: surfaces drawn here are filled with (1, 1, 1), never pure black, wherever they can end up
under the game overlay. (0, 0, 0) is the overlay transparency key.
"""
import os
import sys
import re
import json
import time
import shutil
import struct
import threading
import subprocess
import zipfile
import logging
import collections
import copy
import math
import pygame
import pygame.gfxdraw
import menu_nav as _nav
import performance_governor as _gov
# WARNING: owner 2026-12-27: background jobs are started through job_manager (named, in a lane, off the playback processors).
import job_manager
import ui as _ui
import media as _media_listing
import game_library as _game_library
import cd_audio as _cd_audio
import ignored_media as _ignored_media
import media_folders as _media_folders
import dvd_buttons
import dvd_fixes as _dvd_fixes

from media import (SELECTION_BORDER_WIDTH, resolve_main_dir, is_optical_drive_root, get_disc_info, console_splash_file,
                    is_dvd_disc_source, dvd_backup_folder_root,
                    generate_captions_via_asr_chunked, _asr_slot, resolve_caption_source, live_captions_allowed)


# ============================================================================
# SECTION: Logger & optional DVD highlight module
# ============================================================================


log = logging.getLogger(__name__)


# ============================================================================
# SECTION: Swallowed-failure lines
# ============================================================================
try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Archive helpers (7-Zip, zip/7z/rar entries)
# ============================================================================


# WARNING: 7z.exe is a console program; started from the windowed app without this flag Windows flashes a console window for every archive look.
_SEVENZIP_RUN_KW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if sys.platform == "win32" else {}


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _bundled_7zip_candidates():
    """The app's own 7-Zip places, nearest first: 7z.exe (opens .7z, .zip and .rar) before 7za.exe (7-Zip Extra: .7z and .zip, no .rar), each in _internal\\tools\\7zip in the built app, then tools\\7zip beside the main script in the project."""
    # WARNING: owner 2026-11-03: portable, no install needed
    roots = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(meipass)
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    if main_file:
        roots.append(os.path.dirname(os.path.abspath(main_file)))
    # WARNING: owner 2026-12-21: a build with no tools folder of its own finds the one beside the exe.
    if getattr(sys, "frozen", False):
        roots.append(os.path.dirname(os.path.abspath(sys.executable)))
    out = []
    for name in ("7z.exe", "7za.exe"):
        for root in roots:
            path = os.path.join(root, "tools", "7zip", name)
            if path not in out:
                out.append(path)
    return out


def _find_7zip_exe():
    """Return the path to the 7z.exe to use: the app's own copy in tools\\7zip first, then an installed 7-Zip; None when there is none."""
    bundled = _bundled_7zip_candidates()
    candidates = [p for p in bundled if os.path.isfile(p)] + [
        r"C:\Program Files\7-Zip\7z.exe",
        r"C:\Program Files (x86)\7-Zip\7z.exe",
        "7z",
        "7z.exe",
    ]
    for path in candidates:
        if os.path.isabs(path) and not os.path.isfile(path):
            continue
        try:
            r = subprocess.run(
                [path, "i"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=_wait_s("WAIT_GAME_DECK_FIND_7ZIP_EXE_TIMEOUT", 5), **_SEVENZIP_RUN_KW,
            )
            if r.returncode == 0:
                if path in bundled:
                    log.info("[GAMES] 7-Zip: using the app's own copy at %s", path)
                    if os.path.basename(path).lower() == "7za.exe":
                        log.warning("[GAMES] 7-Zip: the app's own copy is 7za.exe (7-Zip Extra), which cannot open .rar; .rar games "
                                    "will not open. For .rar put 7z.exe and 7z.dll from a full 7-Zip in tools\\7zip.")
                else:
                    log.warning("[GAMES] 7-Zip: the app's own copy is missing (%s); using %s, so on a computer without it "
                                ".7z and .rar games cannot open. Put 7z.exe and 7z.dll in tools\\7zip.", bundled[0], path)
                return path
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            # WARNING: the normal end: this 7-Zip is not there or did not answer in time; the next place is tried.
            continue
    log.warning("[GAMES] 7-Zip not found: no 7z.exe at %s and none installed; .7z and .rar games cannot open "
                "(.zip games still do). Put 7z.exe and 7z.dll in tools\\7zip.", bundled[0])
    return None


ARCHIVE_EXTS = (".zip", ".7z", ".rar")


def _touch_extracted_rom(path):
    """Marks an extracted ROM as just used, so the cache manager's size cap removes the ROMs played longest ago first."""
    # WARNING: owner 2026-11-26
    try:
        os.utime(path, None)
    except OSError as touch_error:
        log.warning("[LIBRETRO] could not mark %s as used: %s", path, touch_error)



def _7zip_opens(ext):
    """True when the 7-Zip found at start can open an archive with this ending: 7za.exe (7-Zip Extra) has no RAR."""
    if _7ZIP_EXE is None:
        return False
    return not (ext == ".rar" and str(_7ZIP_EXE).replace("\\", "/").rsplit("/", 1)[-1].lower() == "7za.exe")


def _list_archive_entries(archive_path):
    """List the (entry_name, size) pairs inside a .zip/.7z/.rar without extracting anything."""
    ext = os.path.splitext(archive_path)[1].lower()
    try:
        if ext == ".zip":
            with zipfile.ZipFile(archive_path, "r") as zf:
                return [(info.filename, info.file_size)
                        for info in zf.infolist() if not info.is_dir()]
        elif ext in (".7z", ".rar"):
            if not _7zip_opens(ext):
                return None
            list_r = subprocess.run(
                [_7ZIP_EXE, "l", "-slt", archive_path],
                capture_output=True, text=True, timeout=_wait_s("WAIT_GAME_DECK_LIST_ARCHIVE_ENTRIES_TIMEOUT", 30), **_SEVENZIP_RUN_KW,
            )
            if list_r.returncode != 0:
                log.warning("[GAMES] 7-Zip could not list %s (exit %s): %s", os.path.basename(archive_path), list_r.returncode,
                            ((list_r.stderr or "").strip().splitlines() or ["no error text"])[-1][:200])
                return None
            entries = []
            cur = None
            for line in list_r.stdout.splitlines():
                if line.startswith("Path = "):
                    cur = line[7:].strip()
                elif line.startswith("Size = ") and cur is not None:
                    try:
                        size = int(line[7:].strip())
                    except ValueError as _caught:
                        _log_swallowed("_list_archive_entries: size = int(line[7:].strip())", _caught)
                        size = 0
                    entries.append((cur, size))
                    cur = None
            return entries
    except Exception as e:
        _log_warn_throttled("list_archive_contents", f"Could not list archive contents for "
              f"{os.path.basename(archive_path)}: {e}")
        return None
    return None


_ARCHIVE_CONTENT_CACHE = collections.OrderedDict()
_ARCHIVE_CONTENT_CACHE_LOCK = threading.Lock()
_ARCHIVE_CONTENT_CACHE_MAX_ENTRIES = _gov.GAME_ARCHIVE_CACHE_MAX_ENTRIES


def _archive_matches_console(archive_path, console):
    """Checks that a .zip/.7z/.rar passing the extension filter for `console` contains a file with that console's extension, cached per (path, size, mtime, console)."""
    ext = os.path.splitext(archive_path)[1].lower()
    if ext not in (".zip", ".7z", ".rar"):
        return True

    real_exts = [e for e in ROM_EXTENSIONS.get(console, []) if e not in (".zip", ".7z", ".rar")]
    if not real_exts:
        return True

    cache_key = None
    try:
        st = os.stat(archive_path)
        cache_key = (os.path.abspath(archive_path), st.st_size, st.st_mtime, console)
    except OSError as _swallowed_error:
        _log_swallowed("_archive_matches_console: st = os.stat(archive_path)", _swallowed_error)
        pass

    if cache_key is not None:
        with _ARCHIVE_CONTENT_CACHE_LOCK:
            if cache_key in _ARCHIVE_CONTENT_CACHE:
                _ARCHIVE_CONTENT_CACHE.move_to_end(cache_key)
                return _ARCHIVE_CONTENT_CACHE[cache_key]

    entries = _list_archive_entries(archive_path)
    if entries is None:
        result = True
    else:
        result = any(os.path.splitext(name)[1].lower() in real_exts
                     for name, _size in entries)

    if cache_key is not None:
        with _ARCHIVE_CONTENT_CACHE_LOCK:
            _ARCHIVE_CONTENT_CACHE[cache_key] = result
            _ARCHIVE_CONTENT_CACHE.move_to_end(cache_key)
            while len(_ARCHIVE_CONTENT_CACHE) > _ARCHIVE_CONTENT_CACHE_MAX_ENTRIES:
                _ARCHIVE_CONTENT_CACHE.popitem(last=False)
    return result

# WARNING: importing this module runs _find_7zip_exe() (one subprocess call when the app's own copy is there, up to 4 otherwise).
# WARNING: retro_tv_emulator.py imports game_deck lazily inside functions on purpose; a top-level import moves that cost into app boot.
_7ZIP_EXE = _find_7zip_exe()


# ============================================================================
# SECTION: Shared helpers: throttled log, fonts, drive checks
# ============================================================================


def _log_warn_throttled(_key, msg, *args, **_kwargs):
    """Logs an error at most once per THROTTLED_LOG_INTERVAL_S per _key, through performance_governor's one shared copy."""
    _gov.log_throttled(log, _key, _gov.THROTTLED_LOG_INTERVAL_S, msg, *args, level=logging.ERROR)


_blit_libretro_frame_log_state = {"key": None}

try:
    from libretro_core import (
        build_core_for_console, lr_id_for, _remembered_file,
        RETRO_DEVICE_ID_JOYPAD_UP,     RETRO_DEVICE_ID_JOYPAD_DOWN,
        RETRO_DEVICE_ID_JOYPAD_LEFT,   RETRO_DEVICE_ID_JOYPAD_RIGHT,
        RETRO_DEVICE_INDEX_ANALOG_LEFT, RETRO_DEVICE_INDEX_ANALOG_RIGHT,
        RETRO_DEVICE_ID_ANALOG_X,       RETRO_DEVICE_ID_ANALOG_Y,
        GAME_FRAME_TIMER,
    )
    _LIBRETRO_AVAILABLE = True
    log.info("[GAME DECK] libretro_core loaded OK")
except ImportError as _e:
    class _NoFrameTimer:
        def add(self, *_a):
            pass

        def count(self, *_a):
            pass

        def tick_start(self):
            pass

        def tick_end(self, *_a):
            pass

        def set_pad_stats_source(self, *_a):
            pass

    GAME_FRAME_TIMER = _NoFrameTimer()

    def _remembered_file(_saved, _old_copy_folder):
        """Without libretro_core no game can start, so no remembered core or BIOS file is offered."""
        return None

    _LIBRETRO_AVAILABLE = False
    log.warning(f"[GAME DECK] libretro_core not found — games cannot start: {_e}")

_WIN = sys.platform == "win32"
if _WIN:
    import ctypes
    from ctypes import wintypes

_gd_font_cache = {}
def _cached_font(name, size, bold=False):
    k = (name, size, bold)
    if k not in _gd_font_cache:
        _gd_font_cache[k] = pygame.font.SysFont(name, size, bold=bold)
    return _gd_font_cache[k]

def _gd_is_drive_responsive(path):
    try:
        main_module = sys.modules.get("__main__")
        fn = getattr(main_module, "_is_drive_responsive", None)
        if fn is not None:
            return fn(path)
    except Exception as _swallowed_error:
        _log_swallowed("_gd_is_drive_responsive: main_module = sys.modules.get('__main__')", _swallowed_error)
    return True


def _gd_drive_root_of(path):
    """Return a path's drive root; a local copy of media.py's _drive_root_of()."""
    if not path:
        return None
    if sys.platform == "win32":
        drive, _tail = os.path.splitdrive(str(path))
        return (drive + "\\") if drive else None
    return "/"


# ============================================================================
# SECTION: Console tables & folder matching
# ============================================================================


# WARNING: owner 2026-11-28: the Games tab lists the consoles in the order of the README's console list (P1): home consoles, handhelds, arcade, then the heavier consoles. Owner 2026-12-01: every console shows in every mode (each has its own on/off switch, consoles_enabled, for a PC that cannot run it), but the ones that need a graphics card are left out while the PC draws on the CPU only (GPU_REQUIRED_CONSOLES).
# WARNING: owner 2026-12-09: the CD player sits beside the DVD player (backed-up CDs and real CDs off an optical drive); both are "disc" consoles: no core, no ROM folder, a file explorer list.
CONSOLE_ORDER = ["MENU", "DVD", "CD"] + list(_game_library.GAME_CONSOLES)
DISC_CONSOLES = ("DVD", "CD")
# WARNING: owner 2026-12-12: "make the cd player default off": with no on/off saved for it, the DVD player starts on and the CD player off; every other console only shows once it has a core or ROMs (and is on).
ON_BY_DEFAULT_CONSOLES = ("DVD",)


def console_on_by_default(console):
    """True when a console with no on/off saved for it starts switched on: the DVD player (and the MENU tile, always shown)."""
    return console in ON_BY_DEFAULT_CONSOLES or console == "MENU"
# WARNING: owner 2026-12-12 ("we need a way to show the movies and series in their folders with their images. but also be a grid ... provide a back out spot as well for the first grid spot"): the DVD and CD players' cover list is a folder browser; its first spot is the back card (the owner's chrome back arrow), COVER_LEAVE its place when it leaves the list.
COVER_BACK_ROW = "[BACK]"
COVER_LEAVE = "::leave"


# WARNING: owner 2026-12-01 ("make any game consoles that require a GPU not show up in cpu only mode"): these consoles' cores draw only through a graphics card (Flycast refuses to start without one, LRPS2 falls back to a CPU renderer far too slow to play, Dolphin shows nothing or crawls on its software renderer; with one they draw through libretro_gl.py, S461); the PSP's PPSSPP and the Saturn's Mednafen draw on the CPU and stay.
GPU_REQUIRED_CONSOLES = ("DREAMCAST", "PS2", "GAMECUBE")


def cpu_only_now():
    """True while this PC draws on the CPU only: CPU Only is picked on the GPU/CPU button, or the boot scan found no graphics hardware."""
    try:
        return bool(_gov.cpu_only_picked() or not _gov.has_graphics())
    except Exception as _swallowed_error:
        _log_swallowed("cpu_only_now: asking whether this PC draws on the CPU only", _swallowed_error)
        return False


def games_list_consoles():
    """The Games tab's consoles (CONSOLE_ORDER) the same in every mode, less GPU_REQUIRED_CONSOLES while this PC draws on the CPU only."""
    if cpu_only_now():
        return [c for c in CONSOLE_ORDER if c not in GPU_REQUIRED_CONSOLES]
    return list(CONSOLE_ORDER)


# WARNING: owner 2026-12-09 (R27): the consoles' names and file types live in game_library.py, shared with the Media Organizer; the DVD player's types are added here.
CONSOLE_LABELS = dict(_game_library.CONSOLE_LABELS)

ROM_EXTENSIONS = dict(_game_library.ROM_EXTENSIONS)
# WARNING: owner 2026-12-09: "only shows your video files in DVD player. ignores all other files"; every video type the app plays, plus DVD backups (.iso, .vob), and nothing else.
ROM_EXTENSIONS["DVD"] = sorted(set(_media_listing.VIDEO_DISPLAY_EXTS) | {".iso", ".vob"})
# WARNING: owner 2026-12-09: the CD player lists music files only (cd_audio.AUDIO_EXTS); a real CD is listed by its drive.
ROM_EXTENSIONS["CD"] = sorted(_cd_audio.AUDIO_EXTS)

# WARNING: owner 2026-12-10 ("adding a folder would scrap roms for each console ... should use the same as when add roms sorts the roms"): the console folder names live in game_library.py, shared with the Media Organizer.
from game_library import CONSOLE_FOLDER_ALIASES, match_console_for_folder_name


# ============================================================================
# SECTION: Console capability & option constants
# ============================================================================


HANDHELD_CONSOLES = {"GB", "GBC", "GBA", "GG", "NGP", "NES", "SNES", "GENESIS", "N64", "PSX",
                      "A2600", "NGPC", "32X", "MASTERSYSTEM",
                      "A7800", "SEGACD", "JAGUAR", "LYNX", "ARCADE", "SATURN", "DREAMCAST", "PS2", "GAMECUBE", "PSP"}

# WARNING: these two must match BIOS_REQUIRED_CONSOLES and BIOS_SUBFOLDER in libretro_core.py; a console listed here gets the Change Bios button and a BIOS folder, like the PlayStation.
BIOS_REQUIRED_CONSOLES = {"PSX", "SEGACD", "LYNX", "SATURN", "DREAMCAST", "PS2"}
BIOS_SUBFOLDER = {"DREAMCAST": ("dc",), "PS2": ("pcsx2", "bios")}
# WARNING: owner 2026-11-28 (Scans menu, Scan For BIOS): the BIOS file names a folder scan takes for each console that needs one; a file is matched by its whole name, so a game's own .bin is never taken for a BIOS.
BIOS_FILE_NAMES = {
    "PSX": re.compile(r"^(scph[-_ ]?\d{3,4}[a-z]?|psxonpsp660|ps1_rom|openbios)\.bin$", re.IGNORECASE),
    "SEGACD": re.compile(r"^bios_cd_[uej]\.bin$", re.IGNORECASE),
    "LYNX": re.compile(r"^lynxboot\.img$", re.IGNORECASE),
    # WARNING: owner 2026-12-01 ("add that to the code so each system knows what to grab in the bios search"), from the libretro BIOS pages: Beetle Saturn needs sega_101.bin (JP) and mpr-17933.bin (US/EU), Kronos and Yabause saturn_bios.bin, and two cartridge games need mpr-18811-mx.ic1 (The King of Fighters '95) and mpr-19367-mx.ic1 (Ultraman).
    "SATURN": re.compile(r"^((sega_101|mpr-17933|saturn_bios)\.bin|mpr-(18811|19367)-mx\.ic1)$", re.IGNORECASE),
    "DREAMCAST": re.compile(r"^dc_(boot|flash)\.bin$", re.IGNORECASE),
    # WARNING: owner 2026-12-01 (the same): PCSX2 takes any PS2 BIOS dump in pcsx2/bios whatever its name; the names dumps go by are the console's model (SCPH-70012.bin, scph39001.bin), the BIOS version (ps2-0200a-20040614.bin) or the words PS2 and BIOS.
    "PS2": re.compile(r"^(scph[-_ ]?\d{5}[^.]*|ps2[^.]*bios[^.]*|ps2-\d{4}[a-z]-\d{8}[^.]*)\.bin$", re.IGNORECASE),
}

DVD_SPLASH_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif"}
# WARNING: the splash screen takes every video type the rest of the app plays; the one list lives in media.py.
DVD_SPLASH_VIDEO_EXTS = set(_media_listing.VIDEO_DISPLAY_EXTS)

# WARNING: owner 2026-12-10: "remove the options thats left and right. keep carousel and up and down", then "change the name of up and down (the second option to carousel on game channel) to \"One Cover\"". A copy saved on the old Side To Side ("side") opens as One Cover (scroll_style_of).
# WARNING: owner 2026-12-10: "there is no way we can look at the videos one at a time or in a 3 image wheel. we are going to need a grid choice" (asked: Grid everywhere the Scroll Style is used, 5 across, GAME_GRID_COLUMNS).
# WARNING: owner 2026-12-11 ("console picker has carousel and one console for options on how to see the consoles ... the rom picker page, has its own options carousel or grid ... the dvd player and cd player mimic what the game picker is set to. grid or carousel"): each page has its own two styles.
CONSOLE_SCROLL_STYLES = ["carousel", "updown"]
CONSOLE_SCROLL_STYLE_LABELS = {
    "carousel": "CAROUSEL",
    "updown":   "ONE CONSOLE",
}
# WARNING: owner 2026-12-12 ("remove the option to change the rom picker page. just allow it to change the console picker. the second page is a list with the cover art off, and a grid with cover art on"): the games' list (and the DVD and CD pickers) has no style of its own: a text list with SHOW ROM IMAGES (COVER ART) off, the Grid with it on.


def scroll_style_of(saved):
    """The CONSOLE MENU STYLE a saved value stands for: the old Side To Side and One Cover are One Console, anything else (the console Grid of 2.7.8 and before) Carousel."""
    if saved in ("side", "updown"):
        return "updown"
    return "carousel"


LIST_TEXT_COLOR_NAMES = ["white", "black", "red", "orange", "yellow", "green", "blue", "purple"]
LIST_TEXT_COLOR_RGB = _gov.GAME_LIST_TEXT_COLORS


# ============================================================================
# SECTION: Libretro core matching
# ============================================================================


CORE_NAME_TO_CONSOLES = {
    "fceumm":          ["NES"],
    "nestopia":        ["NES"],
    "mesen":           ["NES"],
    "quicknes":        ["NES"],
    "snes9x":          ["SNES"],
    "snes9x2002":      ["SNES"],
    "snes9x2005plus":  ["SNES"],
    "snes9x2005":      ["SNES"],
    "snes9x2010":      ["SNES"],
    "bsnesmercury":    ["SNES"],
    "bsneshdbeta":     ["SNES"],
    "bsnes2014":       ["SNES"],
    "bsnesjg":         ["SNES"],
    "bsnes":           ["SNES"],
    "mesens":          ["SNES"],
    "genesisplusgxwide": ["GENESIS", "MASTERSYSTEM", "GG", "SEGACD"],
    "genesisplusgx":   ["GENESIS", "MASTERSYSTEM", "GG", "SEGACD"],
    "picodrive":       ["GENESIS", "32X", "MASTERSYSTEM", "SEGACD"],
    "gambatte":        ["GB", "GBC"],
    "gearboy":         ["GB", "GBC"],
    "sameboy":         ["GB", "GBC"],
    "tgbdual":         ["GB", "GBC"],
    "mgba":            ["GBA", "GB", "GBC"],
    "vbanext":         ["GBA"],
    "vbam":            ["GBA"],
    "meteor":          ["GBA"],
    "smsplus":         ["GG", "MASTERSYSTEM"],
    "mednafenngp":     ["NGP", "NGPC"],
    "beetlengp":       ["NGP", "NGPC"],
    "stella2023":      ["A2600"],
    "stella2014":      ["A2600"],
    "stella":          ["A2600"],
    "mupen64plusnext": ["N64"],
    "parallel64":      ["N64"],
    # WARNING: owner 2026-11-29 (Download Cores): libretro names the ParaLLEl core parallel_n64_libretro.dll, which "parallel64" never matched.
    "paralleln64":     ["N64"],
    "mednafenpsxhw":   ["PSX"],
    "mednafenpsx":     ["PSX"],
    "beetlepsx":       ["PSX"],
    "pcsxrearmed":     ["PSX"],
    "swanstation":     ["PSX"],
    "prosystem":       ["A7800"],
    "virtualjaguar":   ["JAGUAR"],
    "handy":           ["LYNX"],
    "mednafenlynx":    ["LYNX"],
    "beetlelynx":      ["LYNX"],
    "fbneo":           ["ARCADE"],
    "fbalpha2012":     ["ARCADE"],
    "mame2003plus":    ["ARCADE"],
    "mame2003":        ["ARCADE"],
    "mame2010":        ["ARCADE"],
    "mame":            ["ARCADE"],
    "mednafensaturn":  ["SATURN"],
    "beetlesaturn":    ["SATURN"],
    "kronos":          ["SATURN"],
    "yabasanshiro":    ["SATURN"],
    "yabause":         ["SATURN"],
    "flycast":         ["DREAMCAST"],
    "lrps2":           ["PS2"],
    "pcsx2":           ["PS2"],
    "dolphin":         ["GAMECUBE"],
    "ppsspp":          ["PSP"],
}


PREFERRED_CORE_ORDER = {
    "NES":          ["fceumm", "mesen", "nestopia", "quicknes"],
    "SNES":         ["snes9x", "bsnesmercury", "bsnes", "mesens",
                      "snes9x2010", "snes9x2005plus", "snes9x2005", "snes9x2002",
                      "bsnes2014balanced", "bsneshdbeta", "bsnesjg"],
    "GENESIS":      ["genesisplusgx", "picodrive", "genesisplusgxwide"],
    "32X":          ["picodrive"],
    "MASTERSYSTEM": ["genesisplusgx", "smsplus", "picodrive", "genesisplusgxwide"],
    "GB":           ["sameboy", "gambatte", "mgba", "gearboy", "tgbdual"],
    "GBC":          ["sameboy", "gambatte", "mgba", "gearboy", "tgbdual"],
    "GBA":          ["mgba", "vbanext", "vbam", "meteor"],
    "GG":           ["genesisplusgx", "smsplus", "genesisplusgxwide"],
    "NGP":          ["mednafenngp", "beetlengp"],
    "NGPC":         ["mednafenngp", "beetlengp"],
    "A2600":        ["stella2023", "stella2014", "stella"],
    "N64":          ["mupen64plusnext", "parallel64"],
    "PSX":          ["mednafenpsx", "beetlepsx", "pcsxrearmed", "swanstation", "mednafenpsxhw"],
    "A7800":        ["prosystem"],
    "SEGACD":       ["genesisplusgx", "picodrive", "genesisplusgxwide"],
    "JAGUAR":       ["virtualjaguar"],
    "LYNX":         ["handy", "mednafenlynx", "beetlelynx"],
    "ARCADE":       ["fbneo", "mame2003plus", "fbalpha2012", "mame2003", "mame2010", "mame"],
    "SATURN":       ["mednafensaturn", "beetlesaturn", "kronos", "yabasanshiro", "yabause"],
    "DREAMCAST":    ["flycast"],
    "PS2":          ["lrps2", "pcsx2"],
    "GAMECUBE":     ["dolphin"],
    "PSP":          ["ppsspp"],
}

_LIBRETRO_LOAD_TAU_MS = _gov.GAME_LOAD_BAR_TAU_MS
_LIBRETRO_LOAD_TAU_MS_DEFAULT = _gov.GAME_LOAD_BAR_TAU_MS_DEFAULT

_LIBRETRO_HOLD_AT_100_MS = _gov.GAME_LOAD_HOLD_AT_100_MS

_LIBRETRO_FIRST_FRAME_GIVEUP_MS = _gov.GAME_FIRST_FRAME_GIVEUP_MS
_LIBRETRO_FIRST_FRAME_GIVEUP_MS_DEFAULT = _gov.GAME_FIRST_FRAME_GIVEUP_MS_DEFAULT

_CORE_NAME_PAIRS = sorted(CORE_NAME_TO_CONSOLES.items(), key=lambda kv: len(kv[0]), reverse=True)


def _normalize_core_key(filename):
    """'Snes9x_2010_libretro.DLL' -> 'snes9x2010'."""
    base = os.path.splitext(str(filename))[0]
    base = re.sub(r"[^a-z0-9]+", "", base.lower())
    if base.endswith("libretro"):
        base = base[: -len("libretro")]
    return base


def match_consoles_for_core_filename(filename):
    """Return the console keys a core .dll plays, or [] if it matches no known RetroArch core name."""
    norm = _normalize_core_key(filename)
    if not norm:
        return []
    for key, consoles in _CORE_NAME_PAIRS:
        if key and key in norm:
            return consoles
    return []


# WARNING: owner 2026-12-10: SCAN_SKIP_FOLDERS and scan_skips_folder live in game_library.py, so the Media Organizer's ADD FOLDER sorts ROMs exactly as Scan For Roms does.
from game_library import scan_skips_folder


def match_consoles_for_bios_filename(filename):
    """Return the console keys a BIOS file belongs to by its name (BIOS_FILE_NAMES), or []."""
    return [console for console, pattern in BIOS_FILE_NAMES.items() if pattern.match(os.path.basename(str(filename)))]


# WARNING: owner 2026-12-18 (the owner's own dumps, "see which consoles you can test with these"): a dump keeps the name its dumper gave it (SAT_1.00-U_E.bin) but the core opens only the name it knows, so a known dump is found by its size and checksum and copied in under the core's name.
KNOWN_BIOS_DUMPS = {
    (524288, "3240872c70984b6cbfda1586cab68dbe"): ("SATURN", "mpr-17933.bin"),
    (524288, "85ec9ca47d8f6807718151cbcca8b964"): ("SATURN", "sega_101.bin"),
}
_KNOWN_BIOS_SIZES = {size for size, _md5 in KNOWN_BIOS_DUMPS}


def known_bios_dump(path):
    """(console, the name its core opens) for a BIOS dump known by its size and checksum whatever its file name, or None."""
    try:
        size = os.path.getsize(path)
        if size not in _KNOWN_BIOS_SIZES:
            return None
        import hashlib
        digest = hashlib.md5()
        with open(path, "rb") as fh:
            for piece in iter(lambda: fh.read(1 << 16), b""):
                digest.update(piece)
    except OSError as _read_error:
        _log_swallowed("known_bios_dump: reading " + str(path), _read_error)
        return None
    return KNOWN_BIOS_DUMPS.get((size, digest.hexdigest()))


def bios_file_matches(path):
    """[(console, the name it is kept under)] for a BIOS file: by its name (BIOS_FILE_NAMES), else by a known dump's checksum (KNOWN_BIOS_DUMPS)."""
    name = os.path.basename(str(path))
    by_name = [(console, name) for console in match_consoles_for_bios_filename(name)]
    if by_name:
        return by_name
    known = known_bios_dump(path)
    return [known] if known else []


def resolve_preferred_core_filename(console, present_filenames):
    """Return the best core filename from a console's core folder: first PREFERRED_CORE_ORDER match, else first alphabetically, else None."""
    if not present_filenames:
        return None
    for pref in PREFERRED_CORE_ORDER.get(console, []):
        for fname in present_filenames:
            if _normalize_core_key(fname) == pref:
                return fname
    return sorted(present_filenames)[0]


def get_bios_dir_for_console(base_dir, console):
    if console not in BIOS_REQUIRED_CONSOLES:
        return None
    return os.path.join(base_dir, "assets", "cores", console, "system", *BIOS_SUBFOLDER.get(console, ()))


def _files_have_same_bytes(first, second):
    """True when both files have the same size and the same bytes, read in pieces."""
    # WARNING: written by hand on purpose; the built app does not carry the filecmp module, and importing it crashed Add BIOS (owner log 2026-11-05).
    try:
        if os.path.getsize(first) != os.path.getsize(second):
            return False
        with open(first, "rb") as one, open(second, "rb") as other:
            while True:
                left, right = one.read(1 << 20), other.read(1 << 20)
                if left != right:
                    return False
                if not left:
                    return True
    except OSError as caught_error:
        _log_swallowed("game_deck: comparing two files byte by byte", caught_error)
        return False


# WARNING: owner 2026-12-01 ("at a text files to each system folder named after the needed bios"): the empty hint files in each console's BIOS folder, one per file its core looks for there; GameCube's Dolphin needs its Sys folder (not a BIOS) in system/dolphin-emu.
BIOS_HINT_FILES = {
    "PSX": ("Add scph5500.bin Here.txt", "Add scph5501.bin Here.txt", "Add scph5502.bin Here.txt"),
    "SEGACD": ("Add bios_CD_U.bin Here.txt", "Add bios_CD_E.bin Here.txt", "Add bios_CD_J.bin Here.txt"),
    "LYNX": ("Add lynxboot.img Here.txt",),
    "SATURN": ("Add sega_101.bin Here.txt", "Add mpr-17933.bin Here.txt"),
    "DREAMCAST": ("Add dc_boot.bin Here.txt", "Add dc_flash.bin Here.txt"),
    "PS2": ("Add PS2 BIOS Here (scph#####.bin).txt",),
    "GAMECUBE": ("Add Dolphin Sys Folder Here.txt",),
    "PSP": ("Add PPSSPP Data Here (ppge_atlas.zim and the rest).txt",),
}
# WARNING: owner 2026-12-27 ("ill leave it as an extra instruction. add bios here then the list of bios"): the general note stays in each BIOS folder and lists the files its core looks for there.
BIOS_NOTE = "Add Bios Here.txt"


def bios_note_text(console):
    """The general note's words for a console: "Add BIOS here." and the BIOS files its core looks for in this folder (BIOS_HINT_FILES)."""
    wanted = [re.sub(r"^Add ", "", hint[:-len(".txt")]).replace(" Here", "", 1) for hint in BIOS_HINT_FILES.get(console, ())]
    return "Add BIOS here.\n\nThis folder needs:\n" + "".join("- %s\n" % name for name in wanted)


def bios_hint_dir(base_dir, console):
    """The folder a console's BIOS hint files go in: its BIOS folder, or GameCube's system/dolphin-emu; None for a console with none."""
    if console == "GAMECUBE":
        return os.path.join(base_dir, "assets", "cores", console, "system", "dolphin-emu")
    if console == "PSP":
        return os.path.join(base_dir, "assets", "cores", console, "system", "PPSSPP")
    return get_bios_dir_for_console(base_dir, console) if console in BIOS_HINT_FILES else None


def _ensure_bios_hints(folder, console):
    """Puts the console's BIOS hint files in its BIOS folder while it holds none of the files they name, and takes away the old general hint; returns True when it wrote one."""
    try:
        names = os.listdir(folder)
    except OSError as _list_error:
        log.warning("[GAMES] could not read the BIOS folder %s: %s", folder, _list_error)
        return False
    if console == "GAMECUBE":
        has_bios = any(n.lower() == "sys" for n in names)
    elif console == "PSP":
        # WARNING: owner 2026-12-04: PPSSPP reads its data files (fonts, ppge_atlas.zim) from <system>/PPSSPP; without them PSP games have no system fonts and some do not start.
        has_bios = any(n.lower() == "ppge_atlas.zim" for n in names)
    else:
        pattern = BIOS_FILE_NAMES.get(console)
        has_bios = bool(pattern) and any(pattern.match(n) for n in names)
    wrote = False
    if not has_bios:
        for hint in BIOS_HINT_FILES[console]:
            if hint not in names:
                try:
                    open(os.path.join(folder, hint), "a").close()
                    wrote = True
                except OSError as _hint_error:
                    log.warning("[GAMES] could not write the BIOS hint %s in %s: %s", hint, folder, _hint_error)
    note = os.path.join(folder, BIOS_NOTE)
    if console in BIOS_FILE_NAMES and (BIOS_NOTE not in names or os.path.getsize(note) == 0):
        try:
            with open(note, "w", encoding="utf-8") as fh:
                fh.write(bios_note_text(console))
            wrote = True
        except OSError as _note_error:
            log.warning("[GAMES] could not write the BIOS note %s: %s", note, _note_error)
    return wrote


def ensure_console_folders(base_dir):
    """Makes every console's folders that are missing, each with its hint file: assets/cores/<console> (Add Core Here), assets/roms/<console> (Add Roms Here), the BIOS folder of a console that needs one (one hint per BIOS file, BIOS_HINT_FILES, kept there while no BIOS is) and a handheld's own bezel folder (Add bezel.png Here); nothing else already there is touched. Returns the folders made."""
    # WARNING: owner 2026-11-28: an update cannot write inside main, so the program makes the folders of new consoles itself at start, and the owner only adds what goes in them.
    made = []
    for console in CONSOLE_ORDER:
        if console == "MENU" or console in DISC_CONSOLES:
            continue
        wanted = [(os.path.join(base_dir, "assets", "cores", console), "Add Core Here.txt"),
                  (os.path.join(base_dir, "assets", "roms", console), "Add Roms Here.txt")]
        _hint_dir = bios_hint_dir(base_dir, console)
        if _hint_dir is not None:
            if not os.path.isdir(_hint_dir):
                try:
                    os.makedirs(_hint_dir, exist_ok=True)
                    made.append(_hint_dir)
                except OSError as _folder_error:
                    log.warning("[GAMES] could not make the console folder %s: %s", _hint_dir, _folder_error)
            if os.path.isdir(_hint_dir):
                _ensure_bios_hints(_hint_dir, console)
        if console in BORDER_CONSOLES_HANDHELD:
            wanted.append((os.path.join(base_dir, "assets", "roms", console, "bezel"), "Add bezel.png Here.txt"))
        for folder, hint in wanted:
            if os.path.isdir(folder):
                continue
            try:
                os.makedirs(folder, exist_ok=True)
                open(os.path.join(folder, hint), "a").close()
                made.append(folder)
            except OSError as _folder_error:
                log.warning("[GAMES] could not make the console folder %s: %s", folder, _folder_error)
    return made


def archive_extract_seconds(entry_bytes):
    """Seconds 7-Zip is given to unpack a game of entry_bytes: GAME_ARCHIVE_EXTRACT_MIN_SECONDS, and GAME_ARCHIVE_EXTRACT_SECONDS_PER_GB more for each gigabyte."""
    least = _gov.GAME_ARCHIVE_EXTRACT_MIN_SECONDS
    return least + _gov.GAME_ARCHIVE_EXTRACT_SECONDS_PER_GB * max(0, int(entry_bytes or 0)) / float(1024 ** 3)


def copy_tool_into(source, dest_dir, name=None):
    """Copies a core or BIOS file into dest_dir, the console's own folder, unless it already sits there; returns (the path to remember, True when this call made a new copy)."""
    # WARNING: the copy is written beside its final name and renamed into place, so one that stops half way never leaves a broken core or BIOS in the folder; the original file is never touched, and a file already in the folder is remembered as it is, so picking another file there just switches the live one.
    import stat
    src = os.path.abspath(str(source))
    dest_dir = os.path.abspath(dest_dir)
    dest = os.path.join(dest_dir, name or os.path.basename(src))
    if os.path.normcase(src) == os.path.normcase(dest):
        return src, False
    os.makedirs(dest_dir, exist_ok=True)
    if os.path.isfile(dest) and _files_have_same_bytes(src, dest):
        return dest, False
    tmp = dest + ".copying"
    try:
        shutil.copy2(src, tmp)
        # WARNING: copy2 carries the source's read-only flag onto the copy, and Windows will not delete a read-only file (rmtree and os.remove stop with Access is denied, which stops a new build from replacing the app folder); a copy the app makes is always writable.
        os.chmod(tmp, stat.S_IREAD | stat.S_IWRITE)
        os.replace(tmp, dest)
    finally:
        if os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError as _swallowed_error:
                _log_swallowed("copy_tool_into: os.remove(tmp)", _swallowed_error)
    return dest, True




def resolve_active_core_path(console, saved, cores_dir):
    """Return the core file a console plays with, from its remembered location in emulator_config.json, else None."""
    return _remembered_file(saved, os.path.join(cores_dir, console) if cores_dir else "")


def resolve_active_bios_path(console, saved, base_dir):
    """Return the BIOS file a console boots with, from its remembered location in the settings, else None."""
    return _remembered_file(saved, get_bios_dir_for_console(base_dir, console) if base_dir else "")


def is_console_core_key(key):
    """Whether an emulator_config.json key holds a console's core (the file also keeps controller maps under other keys)."""
    return key in CONSOLE_ORDER and key != "MENU" and key not in DISC_CONSOLES


# ============================================================================
# SECTION: Borders & bezel availability
# ============================================================================


BORDER_CONSOLES_HANDHELD = {"GB", "GBC", "GBA", "GG", "NGP", "NGPC", "LYNX", "PSP"}
BORDER_CONSOLES_HOME     = {"NES", "SNES", "GENESIS", "N64", "PSX",
                             "A2600", "32X", "MASTERSYSTEM",
                             "A7800", "SEGACD", "JAGUAR", "ARCADE", "SATURN", "DREAMCAST", "PS2", "GAMECUBE"}
BORDER_CONSOLES = BORDER_CONSOLES_HANDHELD | BORDER_CONSOLES_HOME


def _discover_border_style_files(bezel_dir):
    """List the bezel style files in a single console's own border folder."""
    files = []
    if os.path.isdir(bezel_dir):
        exts = (".png", ".jpg", ".jpeg", ".bmp", ".gif")
        unnumbered_path = None
        numbered = {}
        try:
            for f in os.listdir(bezel_dir):
                stem, ext = os.path.splitext(f)
                if ext.lower() not in exts:
                    continue
                if stem.lower() in ("bezel", "border") and unnumbered_path is None:
                    unnumbered_path = os.path.join(bezel_dir, f)
                    continue
                m = re.match(r"^(?:bezel|border)(\d+)$", stem, re.IGNORECASE)
                if m:
                    numbered[int(m.group(1))] = os.path.join(bezel_dir, f)
        except Exception as e:
            log.warning("_discover_border_style_files: could not list %s: %s", bezel_dir, e)

        ordered_numbered = [numbered[n] for n in sorted(numbered.keys())]
        if unnumbered_path is not None:
            files = [unnumbered_path] + ordered_numbered
        else:
            files = ordered_numbered
    return files


def border_available_for_console(console):
    """Whether this console's bezel toggle is reachable at all: a home console always (the CRT TV bezels), a handheld once its own bezel picture is in assets/roms/<console>/bezel (or border)."""
    # WARNING: owner 2026-11-28: a handheld's own bezel row stays away until a bezel picture is put in its folder, then shows by itself.
    if console in BORDER_CONSOLES_HOME:
        return True
    if console not in BORDER_CONSOLES_HANDHELD:
        return False
    rom_dir = os.path.join(resolve_main_dir(), "roms", console)
    for name in ("bezel", "border"):
        try:
            if any(os.path.splitext(f)[1].lower() in (".png", ".jpg", ".jpeg", ".bmp", ".gif") for f in os.listdir(os.path.join(rom_dir, name))):
                return True
        except FileNotFoundError:
            # WARNING: the normal end: this handheld has no bezel folder yet.
            continue
        except OSError as _swallowed_error:
            _log_swallowed("border_available_for_console: listing the bezel folder", _swallowed_error)
    return False


def console_bezel_currently_active(console, db):
    """True when `console`'s own decorative bezel is being composited on screen for its active profile."""
    # WARNING: mirrors the gates _blit_libretro_frame and _outer_tv_bezel_blocks_console_bezel use at render time so it never disagrees with the screen.
    if db is None or console not in BORDER_CONSOLES_HOME:
        return False
    if not border_available_for_console(console):
        return False
    if bool(db.config.get("fake_43_border_enabled", False)):
        return False
    con_prof_cfg = db.config.get("console_profiles", {}).get(console, {})
    try:
        active = int(con_prof_cfg.get("active", 1))
    except (TypeError, ValueError) as _swallowed_error:
        _log_swallowed("console_bezel_currently_active: active = int(con_prof_cfg.get('active', 1))", _swallowed_error)
        active = 1
    profiles_map = con_prof_cfg.get("profiles", {})
    this_prof = profiles_map.get(active, profiles_map.get(str(active), {}))
    return bool(this_prof.get("border_enabled", this_prof.get("gb_border", False)))


# ============================================================================
# SECTION: Players, screen sizes & PSX discs
# ============================================================================


MULTITAP_CONSOLES = {"SNES", "NES", "GENESIS", "PSX"}

CONSOLE_MAX_PLAYERS = {
    "GB": 1, "GBC": 1, "GBA": 1, "GG": 1, "NGP": 1, "NGPC": 1,
    "A2600": 2, "32X": 2, "MASTERSYSTEM": 2,
    "NES": 4, "SNES": 4, "GENESIS": 4, "N64": 4, "PSX": 4,
    "A7800": 2, "SEGACD": 2, "JAGUAR": 2, "LYNX": 1, "ARCADE": 4,
    "SATURN": 2, "DREAMCAST": 4, "PS2": 2, "GAMECUBE": 4, "PSP": 1,
}

_DISC_MARKER_RE = re.compile(
    r'[\(\[\s_\-]*(?:disc|disk|cd)[\s_\-]*(\d+)(?:\s*(?:of|/)\s*\d+)?[\)\]]?',
    re.IGNORECASE
)


def find_psx_disc_siblings(rom_path):
    try:
        folder    = os.path.dirname(rom_path)
        fname     = os.path.basename(rom_path)
        stem, ext = os.path.splitext(fname)
        if not _DISC_MARKER_RE.search(stem):
            return []
        base_key = _DISC_MARKER_RE.sub('', stem).strip().lower()

        discs = []
        for other in os.listdir(folder):
            o_stem, o_ext = os.path.splitext(other)
            if o_ext.lower() != ext.lower():
                continue
            om = _DISC_MARKER_RE.search(o_stem)
            if not om:
                continue
            if _DISC_MARKER_RE.sub('', o_stem).strip().lower() != base_key:
                continue
            try:
                disc_num = int(om.group(1))
            except (TypeError, ValueError) as _swallowed_error:
                _log_swallowed("find_psx_disc_siblings: disc_num = int(om.group(1))", _swallowed_error)
                continue
            discs.append((disc_num, os.path.join(folder, other)))

        discs.sort(key=lambda t: t[0])
        return discs if len(discs) > 1 else []
    except Exception as e:
        log.warning(f"[LIBRETRO] Disc sibling scan failed: {e}")
        return []


# ============================================================================
# SECTION: Gamepad input: XInput, DirectInput & HID (Windows)
# ============================================================================


VK_NAMES = {
    0x08: "Backspace", 0x0D: "Enter",    0x1B: "Escape",
    0x20: "Space",     0x25: "Left",     0x26: "Up",
    0x27: "Right",     0x28: "Down",
    0x30: "0", 0x31: "1", 0x32: "2", 0x33: "3", 0x34: "4",
    0x35: "5", 0x36: "6", 0x37: "7", 0x38: "8", 0x39: "9",
    0x41: "A", 0x42: "B", 0x43: "C", 0x44: "D", 0x45: "E",
    0x46: "F", 0x47: "G", 0x48: "H", 0x49: "I", 0x4A: "J",
    0x4B: "K", 0x4C: "L", 0x4D: "M", 0x4E: "N", 0x4F: "O",
    0x50: "P", 0x51: "Q", 0x52: "R", 0x53: "S", 0x54: "T",
    0x55: "U", 0x56: "V", 0x57: "W", 0x58: "X", 0x59: "Y",
    0x5A: "Z",
}
VK_FROM_NAME = {v: k for k, v in VK_NAMES.items()}

_XI_UP    = 0x0001;  _XI_DOWN  = 0x0002
_XI_LEFT  = 0x0004;  _XI_RIGHT = 0x0008
_XI_START = 0x0010;  _XI_BACK  = 0x0020
_XI_LS    = 0x0040;  _XI_RS    = 0x0080
_XI_LB    = 0x0100;  _XI_RB    = 0x0200
_XI_A     = 0x1000;  _XI_B     = 0x2000
_XI_X     = 0x4000;  _XI_Y     = 0x8000
_XI_LT    = 0x10000;  _XI_RT    = 0x20000

_DI_RAW_BUTTON_BASE = 1 << 24

def _di_raw_button_bit(index):
    return _DI_RAW_BUTTON_BASE << int(index)


def _pad_pressed_bits(gp):
    """Every button bit a pad holds: its buttons (DirectInput's raw buttons included) and, past TRIGGER_PRESS_THRESHOLD, its triggers as _XI_LT and _XI_RT."""
    # WARNING: owner 2026-12-04 ("fix all controllers to work as they should"): an XInput pad's triggers are not in wButtons, so a button mapped to LT or RT (N64 Z, PSX and PS2 L2 and R2, GameCube and Dreamcast L and R, Saturn L and R) was never pressed in a game; the game, the mapping page's lights and the remap all read the triggers this one way.
    bits = int(getattr(gp, "wButtons", 0))
    if getattr(gp, "bLT", 0) >= _gov.TRIGGER_PRESS_THRESHOLD:
        bits |= _XI_LT
    if getattr(gp, "bRT", 0) >= _gov.TRIGGER_PRESS_THRESHOLD:
        bits |= _XI_RT
    return bits

_XI_LABELS = {
    _XI_UP: "Dpad U", _XI_DOWN: "Dpad D", _XI_LEFT: "Dpad L", _XI_RIGHT: "Dpad R",
    _XI_START: "Start", _XI_BACK: "Select",
    _XI_LS: "L-Stick", _XI_RS: "R-Stick",
    _XI_LB: "L", _XI_RB: "R",
    _XI_A: "A", _XI_B: "B", _XI_X: "X", _XI_Y: "Y",
    _XI_LT: "LT", _XI_RT: "RT",
}
for _di_label_index in range(32):
    _XI_LABELS.setdefault(
        _di_raw_button_bit(_di_label_index),
        f"Button {_di_label_index + 1}",
    )
_XI_LEGACY_LABELS = {
    "D-Up": _XI_UP, "D-Down": _XI_DOWN, "D-Left": _XI_LEFT, "D-Right": _XI_RIGHT,
    "LB": _XI_LB, "RB": _XI_RB,
    "A-btn": _XI_A, "B-btn": _XI_B, "X-btn": _XI_X, "Y-btn": _XI_Y,
}
_XI_LABEL_TO_BIT = {label: bit for bit, label in _XI_LABELS.items()}
for _legacy_label, _legacy_bit in _XI_LEGACY_LABELS.items():
    _XI_LABEL_TO_BIT.setdefault(_legacy_label, _legacy_bit)
del _legacy_label, _legacy_bit


_wine_check_done = False
_wine_detected    = False

def _is_running_under_wine():
    global _wine_check_done, _wine_detected
    if _wine_check_done:
        return _wine_detected
    _wine_check_done = True
    try:
        ver_fn = ctypes.windll.ntdll.wine_get_version
        ver_fn.restype = ctypes.c_char_p
        ver = ver_fn()
        _wine_detected = bool(ver)
        if _wine_detected:
            log.info(f"[GAMEPAD] Detected Wine/Proton (wine_get_version={ver}) "
                  f"-- Linux joystick fallback available if XInput finds no pad.")
    except Exception:
        # WARNING: the normal end: the program is not running under Wine.
        _wine_detected = False
    return _wine_detected


class _GPState:
    __slots__ = (
        "wButtons", "bLT", "bRT", "sLX", "sLY", "sRX", "sRY", "rawLX", "rawLY", "rawRX", "rawRY",
        "source", "raw_buttons", "raw_button_count",
    )

    def __init__(self):
        self.wButtons = 0
        self.bLT = 0
        self.bRT = 0
        self.sLX = 0
        self.sLY = 0
        self.sRX = 0
        self.sRY = 0
        self.rawLX = 0
        self.rawLY = 0
        self.rawRX = 0
        self.rawRY = 0
        self.source = "xinput"
        self.raw_buttons = 0
        self.raw_button_count = 0


_xinput_seen_logged = set()
_xinput_last_raw     = {}


# ============================================================================
# SECTION: XInput structures and DLL handle cache
# ============================================================================
class _XI_GP(ctypes.Structure):
    _fields_ = [("wButtons", ctypes.c_ushort),
                ("bLT", ctypes.c_ubyte), ("bRT", ctypes.c_ubyte),
                ("sLX", ctypes.c_short), ("sLY", ctypes.c_short),
                ("sRX", ctypes.c_short), ("sRY", ctypes.c_short)]


class _XI_STATE(ctypes.Structure):
    _fields_ = [("dwPkt", ctypes.c_ulong), ("Gamepad", _XI_GP)]


# WARNING: fallback order must stay newest first; the first DLL that loads is the one used for every later call.
_XI_LIB_NAMES = ("xinput1_4", "xinput1_3", "xinput9_1_0")
_xinput_dll = {"handle": None}


def _xinput_handle():
    xi = _xinput_dll["handle"]
    if xi is not None:
        return xi
    for lib in _XI_LIB_NAMES:
        try:
            xi = ctypes.windll.LoadLibrary(lib)
        except Exception as _swallowed_error:
            _log_swallowed("_xinput_handle: xi = ctypes.windll.LoadLibrary(lib)", _swallowed_error)
            continue
        _xinput_dll["handle"] = xi
        return xi
    return None


# ============================================================================
# SECTION: XInput reads
# ============================================================================
def _try_xinput_read():
    xi = _xinput_handle()
    if xi is None:
        return None
    # WARNING: the state buffer is per call, never module level; the menu-nav thread and the main thread both call this.
    state = _XI_STATE()
    for idx in range(4):
        try:
            rc = xi.XInputGetState(idx, ctypes.byref(state))
            if rc == 0:
                g = _GPState()
                g.wButtons = state.Gamepad.wButtons
                g.bLT = state.Gamepad.bLT
                g.bRT = state.Gamepad.bRT
                g.sLX = state.Gamepad.sLX
                g.sLY = state.Gamepad.sLY
                g.sRX = state.Gamepad.sRX
                g.sRY = state.Gamepad.sRY
                apply_stick_correction(g, idx)
                if idx not in _xinput_seen_logged:
                    _xinput_seen_logged.add(idx)
                snap = (g.wButtons, g.bLT, g.bRT, g.sLX, g.sLY, g.sRX, g.sRY)
                if _xinput_last_raw.get(idx) != snap:
                    _xinput_last_raw[idx] = snap
                return g
        except Exception as _swallowed_error:
            _log_swallowed("_try_xinput_read: rc = xi.XInputGetState(idx, ctypes.byref(state))", _swallowed_error)
            continue
    return None


_xinput_connected_slots = set()


def _try_xinput_read_all():
    global _xinput_connected_slots
    out = {}
    xi = _xinput_handle()
    if xi is None:
        return out
    for idx in range(4):
        state = _XI_STATE()
        try:
            if xi.XInputGetState(idx, ctypes.byref(state)) == 0:
                g = _GPState()
                g.wButtons = state.Gamepad.wButtons
                g.bLT = state.Gamepad.bLT
                g.bRT = state.Gamepad.bRT
                g.sLX = state.Gamepad.sLX
                g.sLY = state.Gamepad.sLY
                g.sRX = state.Gamepad.sRX
                g.sRY = state.Gamepad.sRY
                apply_stick_correction(g, idx)
                out[idx] = g
        except Exception as _swallowed_error:
            _log_swallowed("_try_xinput_read_all: g = _GPState() g.wButtons = state.Gamepad.wButtons g.bLT = s", _swallowed_error)
            continue

    _now_connected = set(out.keys())
    for _idx in _now_connected - _xinput_connected_slots:
        log.info("[CONTROLLER] XInput controller connected at slot %s", _idx)
    for _idx in _xinput_connected_slots - _now_connected:
        log.warning("[CONTROLLER] XInput controller at slot %s disconnected", _idx)
    _xinput_connected_slots = _now_connected
    return out


class _JOYCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.c_ushort), ("wPid", ctypes.c_ushort),
        ("szPname", ctypes.c_wchar * 32),
        ("wXmin", ctypes.c_uint), ("wXmax", ctypes.c_uint),
        ("wYmin", ctypes.c_uint), ("wYmax", ctypes.c_uint),
        ("wZmin", ctypes.c_uint), ("wZmax", ctypes.c_uint),
        ("wNumButtons", ctypes.c_uint),
        ("wPeriodMin", ctypes.c_uint), ("wPeriodMax", ctypes.c_uint),
        ("wRmin", ctypes.c_uint), ("wRmax", ctypes.c_uint),
        ("wUmin", ctypes.c_uint), ("wUmax", ctypes.c_uint),
        ("wVmin", ctypes.c_uint), ("wVmax", ctypes.c_uint),
        ("wCaps", ctypes.c_uint), ("wMaxAxes", ctypes.c_uint),
        ("wNumAxes", ctypes.c_uint), ("wMaxButtons", ctypes.c_uint),
        ("szRegKey", ctypes.c_wchar * 32),
        ("szOEMVxD", ctypes.c_wchar * 260),
    ]


class _JOYINFOEX(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint),
        ("dwXpos", ctypes.c_uint), ("dwYpos", ctypes.c_uint),
        ("dwZpos", ctypes.c_uint), ("dwRpos", ctypes.c_uint),
        ("dwUpos", ctypes.c_uint), ("dwVpos", ctypes.c_uint),
        ("dwButtons", ctypes.c_uint), ("dwButtonNumber", ctypes.c_uint),
        ("dwPOV", ctypes.c_uint),
        ("dwReserved1", ctypes.c_uint), ("dwReserved2", ctypes.c_uint),
    ]


_JOY_RETURNALL_CENTERED = 0xFF | 0x400
_JOYERR_NOERROR = 0
_JOYCAPS_HASPOV = 0x0010

_DI_BUTTON_ORDER = [_XI_A, _XI_B, _XI_X, _XI_Y, _XI_LB, _XI_RB,
                     _XI_BACK, _XI_START, _XI_LS, _XI_RS]

_DI_BUTTON_ORDER_DPAD_EXT = [_XI_UP, _XI_DOWN, _XI_LEFT, _XI_RIGHT]

_dinput_names_logged = set()
_dinput_no_pov_logged = set()
_dinput_diag_logged  = set()
_dinput_last_raw     = {}

_dinput_first_seen_raw = {}
_dinput_ever_live      = set()
_dinput_dpad_latch     = {}

_DINPUT_AXIS_LIVENESS_THRESHOLD = _gov.DINPUT_AXIS_LIVENESS_THRESHOLD

_dinput_signature_of   = {}


_GENERIC_READ  = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ  = 0x1
_FILE_SHARE_WRITE = 0x2
_OPEN_EXISTING = 3
_DIGCF_PRESENT          = 0x02
_DIGCF_DEVICEINTERFACE  = 0x10
_SPDRP_LOCATION_PATHS   = 0x23
_INVALID_HANDLE_VALUE   = ctypes.c_void_p(-1).value if _WIN else None


if _WIN:
    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

    _GUID_DEVINTERFACE_HID = _GUID(
        0x4D1E55B2, 0xF16F, 0x11CF,
        (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00, 0x00, 0x30))

    class _SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong), ("InterfaceClassGuid", _GUID),
                    ("Flags", ctypes.c_ulong),
                    ("Reserved", ctypes.POINTER(ctypes.c_ulong))]

    class _SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong), ("ClassGuid", _GUID),
                    ("DevInst", ctypes.c_ulong),
                    ("Reserved", ctypes.POINTER(ctypes.c_ulong))]

    class _HIDD_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Size", ctypes.c_ulong), ("VendorID", ctypes.c_ushort),
                    ("ProductID", ctypes.c_ushort),
                    ("VersionNumber", ctypes.c_ushort)]

    class _HIDP_CAPS(ctypes.Structure):
        _fields_ = [("Usage", ctypes.c_ushort), ("UsagePage", ctypes.c_ushort),
                    ("Rest", ctypes.c_ushort * 30)]


_HID_USAGE_PAGE_GENERIC_DESKTOP = 0x01
_HID_GAME_CONTROLLER_USAGES = frozenset({0x04, 0x05, 0x08})
_HIDP_STATUS_SUCCESS = 0x00110000
_hid_identity_cache = None
_HID_IDENTITY_CACHE_TTL = _gov.HID_IDENTITY_CACHE_TTL_SECONDS
_HID_SCAN_WAIT = _gov.HID_SCAN_WAIT_SECONDS
_hid_scan_thread = None
_hid_scan_lock = threading.Lock()
_hid_api_cache = None


def _hid_api():
    """Returns (setupapi, hid, kernel32) loaded privately with every function the controller identity scan calls declared, so Windows handles keep all 64 bits."""
    global _hid_api_cache
    if _hid_api_cache is not None:
        return _hid_api_cache
    # WARNING: private copies, not ctypes.windll, so these declarations never change how other code calls the same functions; without them a 64-bit handle is cut to 32 bits and Windows crashes the app (owner crash log 2026-11-01, game_deck.py SetupDiEnumDeviceInterfaces).
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    hid = ctypes.WinDLL("hid", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    HANDLE, PVOID, DWORD, BOOL = ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL
    setupapi.SetupDiGetClassDevsW.restype = HANDLE
    setupapi.SetupDiGetClassDevsW.argtypes = [PVOID, wintypes.LPCWSTR, wintypes.HWND, DWORD]
    setupapi.SetupDiEnumDeviceInterfaces.restype = BOOL
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [HANDLE, PVOID, PVOID, DWORD, PVOID]
    setupapi.SetupDiGetDeviceInterfaceDetailW.restype = BOOL
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [HANDLE, PVOID, PVOID, DWORD, PVOID, PVOID]
    setupapi.SetupDiGetDeviceRegistryPropertyW.restype = BOOL
    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [HANDLE, PVOID, DWORD, PVOID, PVOID, DWORD, PVOID]
    setupapi.SetupDiDestroyDeviceInfoList.restype = BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [HANDLE]
    kernel32.CreateFileW.restype = HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, DWORD, DWORD, PVOID, DWORD, DWORD, HANDLE]
    kernel32.CloseHandle.restype = BOOL
    kernel32.CloseHandle.argtypes = [HANDLE]
    hid.HidD_GetAttributes.restype = ctypes.c_ubyte
    hid.HidD_GetAttributes.argtypes = [HANDLE, PVOID]
    hid.HidD_GetSerialNumberString.restype = ctypes.c_ubyte
    hid.HidD_GetSerialNumberString.argtypes = [HANDLE, PVOID, DWORD]
    hid.HidD_GetPreparsedData.restype = ctypes.c_ubyte
    hid.HidD_GetPreparsedData.argtypes = [HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    hid.HidD_FreePreparsedData.restype = ctypes.c_ubyte
    hid.HidD_FreePreparsedData.argtypes = [PVOID]
    hid.HidP_GetCaps.restype = ctypes.c_long
    hid.HidP_GetCaps.argtypes = [PVOID, PVOID]
    _hid_api_cache = (setupapi, hid, kernel32)
    return _hid_api_cache


def _hid_is_game_controller(hid, handle):
    """True when Windows' own description of the device (no request reaches the device) says it is a joystick, gamepad or multi-axis controller."""
    preparsed = ctypes.c_void_p()
    if not hid.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)) or not preparsed.value:
        return False
    try:
        caps = _HIDP_CAPS()
        if (hid.HidP_GetCaps(preparsed, ctypes.byref(caps)) & 0xFFFFFFFF) != _HIDP_STATUS_SUCCESS:
            return False
        return caps.UsagePage == _HID_USAGE_PAGE_GENERIC_DESKTOP and caps.Usage in _HID_GAME_CONTROLLER_USAGES
    finally:
        hid.HidD_FreePreparsedData(preparsed)


def _scan_hid_identities():
    # WARNING: Windows-only (setupapi, hid.dll). Owner send_logs28, 2026-12-03: HidD_GetSerialNumberString asks the device itself and a device that is not a controller held the scan 11 s and more at every game start ([HEALTH STUCK] HidIdentityScan, with a whole-app stack dump); only game controllers are asked for their serial.
    out = []
    if not _WIN or _is_running_under_wine():
        return out
    try:
        setupapi, hid, kernel32 = _hid_api()
    except Exception as _swallowed_error:
        _log_swallowed("_scan_hid_identities: setupapi, hid, kernel32 = _hid_api()", _swallowed_error)
        return out

    h_devinfo = None
    try:
        h_devinfo = setupapi.SetupDiGetClassDevsW(
            ctypes.byref(_GUID_DEVINTERFACE_HID), None, None,
            _DIGCF_PRESENT | _DIGCF_DEVICEINTERFACE)
        if not h_devinfo or h_devinfo == _INVALID_HANDLE_VALUE:
            return out

        index = 0
        while True:
            iface = _SP_DEVICE_INTERFACE_DATA()
            iface.cbSize = ctypes.sizeof(iface)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                    h_devinfo, None, ctypes.byref(_GUID_DEVINTERFACE_HID),
                    index, ctypes.byref(iface)):
                break
            index += 1

            needed = ctypes.c_ulong(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                h_devinfo, ctypes.byref(iface), None, 0,
                ctypes.byref(needed), None)
            if needed.value == 0:
                continue

            devinfo_data = _SP_DEVINFO_DATA()
            devinfo_data.cbSize = ctypes.sizeof(devinfo_data)
            buf = ctypes.create_string_buffer(needed.value)
            fixed_cbsize = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            ctypes.memmove(buf, ctypes.byref(ctypes.c_ulong(fixed_cbsize)), 4)
            ok = setupapi.SetupDiGetDeviceInterfaceDetailW(
                h_devinfo, ctypes.byref(iface), buf, needed.value,
                ctypes.byref(needed), ctypes.byref(devinfo_data))
            if not ok:
                continue
            device_path = ctypes.wstring_at(ctypes.byref(buf, 4))

            entry = {"vid": None, "pid": None, "serial": None, "location": None}

            try:
                loc_buf = ctypes.create_unicode_buffer(512)
                loc_needed = ctypes.c_ulong(0)
                if setupapi.SetupDiGetDeviceRegistryPropertyW(
                        h_devinfo, ctypes.byref(devinfo_data),
                        _SPDRP_LOCATION_PATHS, None, ctypes.byref(loc_buf),
                        ctypes.sizeof(loc_buf), ctypes.byref(loc_needed)):
                    first = ctypes.wstring_at(loc_buf)
                    entry["location"] = first or None
            except Exception as _swallowed_error:
                _log_swallowed("_scan_hid_identities: loc_buf = ctypes.create_unicode_buffer(512)", _swallowed_error)

            handle = None
            try:
                handle = kernel32.CreateFileW(
                    device_path, _GENERIC_READ | _GENERIC_WRITE,
                    _FILE_SHARE_READ | _FILE_SHARE_WRITE, None,
                    _OPEN_EXISTING, 0, None)
                if handle and handle != _INVALID_HANDLE_VALUE:
                    attrs = _HIDD_ATTRIBUTES()
                    attrs.Size = ctypes.sizeof(attrs)
                    if hid.HidD_GetAttributes(handle, ctypes.byref(attrs)):
                        entry["vid"] = attrs.VendorID
                        entry["pid"] = attrs.ProductID
                    ser_buf = ctypes.create_unicode_buffer(256)
                    if entry["vid"] is not None and _hid_is_game_controller(hid, handle) and hid.HidD_GetSerialNumberString(
                            handle, ser_buf, ctypes.sizeof(ser_buf)):
                        s = (ser_buf.value or "").strip()
                        if s:
                            entry["serial"] = s
            except Exception as _swallowed_error:
                _log_swallowed("_scan_hid_identities: handle = kernel32.CreateFileW(device_path, _GENERIC_READ | _GENERIC_WRITE, _FILE_SHARE_...", _swallowed_error)
            finally:
                if handle and handle != _INVALID_HANDLE_VALUE:
                    try:
                        kernel32.CloseHandle(handle)
                    except Exception as _swallowed_error:
                        _log_swallowed("_scan_hid_identities: kernel32.CloseHandle(handle)", _swallowed_error)

            if entry["vid"] is not None:
                out.append(entry)
    except Exception as _swallowed_error:
        _log_swallowed("_scan_hid_identities: reading the controller identities from Windows", _swallowed_error)
    finally:
        if h_devinfo:
            try:
                setupapi.SetupDiDestroyDeviceInfoList(h_devinfo)
            except Exception as _swallowed_error:
                _log_swallowed("_scan_hid_identities: setupapi.SetupDiDestroyDeviceInfoList(h_devinfo)", _swallowed_error)
    return out


def _hid_scan_worker():
    """Reads the controller identities from Windows on its own thread and stores them in the cache."""
    global _hid_identity_cache
    _hid_t0 = time.perf_counter()
    identities = _scan_hid_identities()
    _hid_identity_cache = (time.monotonic(), identities)
    _PAD_COUNTERS["hid_scans"] += 1
    _PAD_COUNTERS["hid_ms"] += (time.perf_counter() - _hid_t0) * 1000.0


def _get_hid_identities():
    """The controller identities, never waiting on Windows for long: the scan runs on its own thread, the caller waits at most _HID_SCAN_WAIT for a fresh one and otherwise gets the last answer (or none)."""
    # WARNING: this is called from the screen thread; a device that never answers the scan once froze the whole app for 20 seconds, so the scan must never run on the calling thread.
    global _hid_scan_thread
    now = time.monotonic()
    if _hid_identity_cache is not None and now - _hid_identity_cache[0] < _HID_IDENTITY_CACHE_TTL:
        return _hid_identity_cache[1]
    started = None
    with _hid_scan_lock:
        if _hid_scan_thread is None or not _hid_scan_thread.is_alive():
            started = threading.Thread(target=_hid_scan_worker, daemon=True, name="HidIdentityScan")
            _hid_scan_thread = started
            started.start()
    if started is not None:
        started.join(_HID_SCAN_WAIT)
    if _hid_identity_cache is not None:
        return _hid_identity_cache[1]
    return []


def precache_controller_info():
    """Starts the controller identity scan during boot, without waiting, so the answer is already cached when a game or the controller menu asks for it."""
    global _hid_scan_thread
    with _hid_scan_lock:
        if _hid_scan_thread is None or not _hid_scan_thread.is_alive():
            _hid_scan_thread = threading.Thread(target=_hid_scan_worker, daemon=True, name="HidIdentityScan")
            _hid_scan_thread.start()


def _enrich_signature_with_hid_identity(jid, vid, pid, base_sig):
    try:
        identities = _get_hid_identities()
        matches = [h for h in identities if h["vid"] == vid and h["pid"] == pid]
        if not matches:
            return base_sig
        if len(matches) == 1:
            h = matches[0]
        else:
            prefix = f"legacy:{vid:04x}:{pid:04x}:"
            sibling_jids = sorted(
                {j for j, sig in _dinput_signature_of.items() if sig.startswith(prefix)} | {jid}
            )
            matches_sorted = sorted(matches, key=lambda h: (h["location"] or "", h["serial"] or ""))
            pos = sibling_jids.index(jid) if jid in sibling_jids else 0
            h = matches_sorted[min(pos, len(matches_sorted) - 1)]
        if h["serial"]:
            return f"{base_sig}:serial:{h['serial']}"
        if h["location"]:
            return f"{base_sig}:port:{h['location']}"
        return base_sig
    except Exception as _swallowed_error:
        _log_swallowed("_enrich_signature_with_hid_identity: identities = _get_hid_identities()", _swallowed_error)
        return base_sig


def _norm_axis(raw, lo, hi):
    if hi <= lo:
        return 0
    frac = (raw - lo) / float(hi - lo)
    return max(-32768, min(32767, int(frac * 65535) - 32768))


_dinput_frame_cache = None
_DINPUT_FRAME_CACHE_WINDOW = _gov.DINPUT_FRAME_CACHE_WINDOW_SECONDS


def _try_dinput_read_all():
    global _dinput_frame_cache
    now = time.monotonic()
    if _dinput_frame_cache is not None:
        cached_ts, cached_result = _dinput_frame_cache
        if now - cached_ts < _DINPUT_FRAME_CACHE_WINDOW:
            return cached_result
    result = _try_dinput_read_all_impl()
    # WARNING: the cache stamp must be taken AFTER the read, or a read slower than the window is expired the moment it is stored.
    _dinput_frame_cache = (time.monotonic(), result)
    _PAD_COUNTERS["joy_reads"] += 1
    return result


def _try_dinput_read_all_impl():
    if _is_running_under_wine():
        return {}
    out = {}
    try:
        winmm = ctypes.windll.winmm
    except Exception as _swallowed_error:
        _log_swallowed("_try_dinput_read_all_impl: winmm = ctypes.windll.winmm", _swallowed_error)
        return out
    try:
        num_devs = winmm.joyGetNumDevs()
    except Exception as _swallowed_error:
        _log_swallowed("_try_dinput_read_all_impl: num_devs = winmm.joyGetNumDevs()", _swallowed_error)
        return out
    if num_devs == 0 and "num_devs_zero" not in _dinput_diag_logged:
        _dinput_diag_logged.add("num_devs_zero")

    for jid in range(min(int(num_devs), 16)):
        caps = _JOYCAPSW()
        try:
            caps_rc = winmm.joyGetDevCapsW(jid, ctypes.byref(caps), ctypes.sizeof(caps))
        except Exception:
            if (jid, "caps_exc") not in _dinput_diag_logged:
                _dinput_diag_logged.add((jid, "caps_exc"))
            continue
        if caps_rc != _JOYERR_NOERROR:
            if (jid, "caps_rc") not in _dinput_diag_logged:
                _dinput_diag_logged.add((jid, "caps_rc"))
            continue

        name = caps.szPname or ""
        _base_sig = f"legacy:{caps.wMid:04x}:{caps.wPid:04x}:{name.strip()}"
        _dinput_signature_of[jid] = _enrich_signature_with_hid_identity(
            jid, caps.wMid, caps.wPid, _base_sig)
        if (jid, "seen", name) not in _dinput_diag_logged:
            _dinput_diag_logged.add((jid, "seen", name))
        if "xinput" in name.lower():
            continue

        info = _JOYINFOEX()
        info.dwSize = ctypes.sizeof(info)
        info.dwFlags = _JOY_RETURNALL_CENTERED
        try:
            pos_rc = winmm.joyGetPosEx(jid, ctypes.byref(info))
        except Exception:
            if (jid, "pos_exc") not in _dinput_diag_logged:
                _dinput_diag_logged.add((jid, "pos_exc"))
            continue
        if pos_rc != _JOYERR_NOERROR:
            if (jid, "pos_rc") not in _dinput_diag_logged:
                _dinput_diag_logged.add((jid, "pos_rc"))
            continue

        if jid not in _dinput_names_logged:
            _dinput_names_logged.add(jid)
            log.info(f"[GAMEPAD] Legacy joystick API found a non-XInput pad: "
                  f"id={jid} name={name!r} -- available as an extra player slot.")

        raw_snapshot = (info.dwButtons, info.dwPOV, info.dwXpos, info.dwYpos)
        raw_changed_this_frame = _dinput_last_raw.get(jid) != raw_snapshot
        if raw_changed_this_frame:
            _dinput_last_raw[jid] = raw_snapshot
            if jid not in _dinput_first_seen_raw:
                _dinput_first_seen_raw[jid] = raw_snapshot
            elif raw_snapshot != _dinput_first_seen_raw[jid]:
                first_btn, first_pov, first_x, first_y = _dinput_first_seen_raw[jid]
                btn_or_pov_changed = (info.dwButtons != first_btn) or (info.dwPOV != first_pov)
                axis_moved = (
                    abs(info.dwXpos - first_x) > _DINPUT_AXIS_LIVENESS_THRESHOLD
                    or abs(info.dwYpos - first_y) > _DINPUT_AXIS_LIVENESS_THRESHOLD
                )
                if btn_or_pov_changed or axis_moved:
                    _dinput_ever_live.add(jid)

        g = _GPState()
        g.source = "dinput"
        g.raw_buttons = int(info.dwButtons)
        _xlo, _xhi = (caps.wXmin, caps.wXmax) if caps.wXmax > caps.wXmin else (0, 65535)
        _ylo, _yhi = (caps.wYmin, caps.wYmax) if caps.wYmax > caps.wYmin else (0, 65535)
        g.sLX = _norm_axis(info.dwXpos, _xlo, _xhi)
        g.sLY = -_norm_axis(info.dwYpos, _ylo, _yhi)
        if caps.wZmax > caps.wZmin:
            g.sRX = _norm_axis(info.dwZpos, caps.wZmin, caps.wZmax)
        if caps.wRmax > caps.wRmin:
            g.sRY = -_norm_axis(info.dwRpos, caps.wRmin, caps.wRmax)
        apply_stick_correction(g, f"di{jid}")

        _di_btn_count = caps.wNumButtons if caps.wNumButtons else len(_DI_BUTTON_ORDER)
        g.raw_button_count = min(int(_di_btn_count), 32)
        for i in range(g.raw_button_count):
            if info.dwButtons & (1 << i):
                g.wButtons |= _di_raw_button_bit(i)
        for i, bit in enumerate(_DI_BUTTON_ORDER):
            if i >= _di_btn_count:
                break
            if info.dwButtons & (1 << i):
                g.wButtons |= bit
        for j, bit in enumerate(_DI_BUTTON_ORDER_DPAD_EXT):
            i = len(_DI_BUTTON_ORDER) + j
            if i >= _di_btn_count:
                break
            if info.dwButtons & (1 << i):
                g.wButtons |= bit

        has_pov = bool(caps.wCaps & _JOYCAPS_HASPOV)
        if not has_pov and jid not in _dinput_no_pov_logged:
            _dinput_no_pov_logged.add(jid)
        pov = info.dwPOV
        if has_pov and pov != 0xFFFF:
            if pov >= 31500 or pov <= 4500:
                g.wButtons |= _XI_UP
            if 4500 <= pov <= 13500:
                g.wButtons |= _XI_RIGHT
            if 13500 <= pov <= 22500:
                g.wButtons |= _XI_DOWN
            if 22500 <= pov <= 31500:
                g.wButtons |= _XI_LEFT

        _DPAD_AXIS_THRESH = stick_dinput_threshold_raw(stick_player_of_slot(f"di{jid}"))
        _di_latch = _dinput_dpad_latch.setdefault(jid, {})
        _di_up, _di_down, _di_left, _di_right = _stick_to_dpad_hysteresis(
            g.sLX, g.sLY, _DPAD_AXIS_THRESH, _di_latch)
        if _di_up:    g.wButtons |= _XI_UP
        if _di_down:  g.wButtons |= _XI_DOWN
        if _di_left:  g.wButtons |= _XI_LEFT
        if _di_right: g.wButtons |= _XI_RIGHT

        out[jid] = g
    return out


_player_slot_of = {}
_slot_player_of = {}
_known_slots     = set()
_reassign_armed_player = None

_last_player_signature = {}


# ============================================================================
# SECTION: Player slot assignment
# ============================================================================


def _slot_signature(slot):
    if isinstance(slot, str) and slot.startswith("di") and slot[2:].isdigit():
        return _dinput_signature_of.get(int(slot[2:]))
    if isinstance(slot, str) and slot.startswith("js:"):
        reader = _linux_joystick_readers.get(slot[3:])
        return getattr(reader, "signature", None) if reader else None
    return None


# ============================================================================
# SECTION: Background controller reader and per-tick snapshot
# ============================================================================
_PAD_COUNTERS = {"joy_reads": 0, "hid_scans": 0, "hid_ms": 0.0}

_pad_snapshot = {"slots": None, "thread": None}
_pad_poller = None
_pad_poller_lock = threading.Lock()


def _gp_clone(gp):
    out = _GPState()
    for name in _GPState.__slots__:
        try:
            setattr(out, name, getattr(gp, name))
        except AttributeError:
            # WARNING: the normal end: this slot of the pad state has not been set yet, so there is nothing to copy.
            pass
    return out


def _clone_slots(slots):
    return {k: _gp_clone(v) for k, v in slots.items()}


class _PadPoller:
    """Background thread that reads every controller at GAME_PAD_POLL_HZ and keeps the newest result for the game thread."""

    def __init__(self):
        self.period = 1.0 / max(1.0, float(_gov.GAME_PAD_POLL_HZ))
        self.max_age = float(_gov.GAME_PAD_SNAPSHOT_MAX_AGE_SECONDS)
        self.idle_stop = float(_gov.GAME_PAD_POLL_IDLE_STOP_SECONDS)
        self.latest = None
        self.ready = threading.Event()
        self.stop_event = threading.Event()
        self.started_at = time.monotonic()
        self.last_touch = self.started_at
        self.cap_logged = False
        self._stats_lock = threading.Lock()
        self._stats = {"scans": 0, "ms": 0.0, "worst": 0.0, "xinput": 0.0, "joy": 0.0}
        self.thread = threading.Thread(target=self._run, name="GamePadPoller", daemon=True)

    def touch(self):
        self.last_touch = time.monotonic()

    def fresh_slots(self):
        latest = self.latest
        if latest is None or time.monotonic() - latest[1] > self.max_age:
            return None
        return latest[0]

    def stats(self):
        with self._stats_lock:
            out = dict(self._stats)
            self._stats["worst"] = 0.0
        out.update(_PAD_COUNTERS)
        return out

    def _run(self):
        global _pad_poller
        first = True
        while not self.stop_event.is_set():
            if time.monotonic() - self.last_touch > self.idle_stop:
                with _pad_poller_lock:
                    if time.monotonic() - self.last_touch > self.idle_stop:
                        self.stop_event.set()
                        if _pad_poller is self:
                            _pad_poller = None
                        break
            t0 = time.perf_counter()
            parts = {}
            try:
                slots = _player_connected_slots_scan(parts=parts)
            except Exception as e:
                slots = None
                _log_warn_throttled("game_pad_poller_scan", "[GAME PAD] background controller read failed: %s", e)
            ms = (time.perf_counter() - t0) * 1000.0
            if slots is not None:
                self.latest = (slots, time.monotonic())
                with self._stats_lock:
                    st = self._stats
                    st["scans"] += 1
                    st["ms"] += ms
                    st["worst"] = max(st["worst"], ms)
                    st["xinput"] += parts.get("xinput", 0.0)
                    st["joy"] += parts.get("joy", 0.0)
                if first:
                    first = False
                    log.info("[GAME PAD] first controller read finished %.0f ms after the reader started "
                             "(read %.1f ms: xinput %.1f, joystick %.1f)",
                             (time.monotonic() - self.started_at) * 1000.0, ms,
                             parts.get("xinput", 0.0), parts.get("joy", 0.0))
                self.ready.set()
            self.stop_event.wait(max(0.001, self.period - (time.perf_counter() - t0)))


def pad_poller_ensure():
    """Starts the background controller reader if it is not running and returns it, or None when it cannot be used."""
    global _pad_poller
    if _is_running_under_wine():
        return None
    with _pad_poller_lock:
        p = _pad_poller
        if p is not None and not p.stop_event.is_set() and p.thread.is_alive():
            p.touch()
            return p
        try:
            p = _PadPoller()
            _pad_poller = p
            p.thread.start()
        except Exception as e:
            _pad_poller = None
            log.warning("[GAME PAD] could not start the background controller reader: %s", e)
            return None
        return p


def pad_poller_stop():
    """Stops the background controller reader."""
    global _pad_poller
    with _pad_poller_lock:
        p = _pad_poller
        _pad_poller = None
    if p is not None:
        p.stop_event.set()


def pad_warmup_done(elapsed_ms):
    """True once the first background controller read has finished, or the load-bar wait cap has passed."""
    p = _pad_poller
    if p is None or p.ready.is_set():
        return True
    if elapsed_ms >= float(_gov.GAME_PAD_WARMUP_MAX_WAIT_SECONDS) * 1000.0:
        if not p.cap_logged:
            p.cap_logged = True
            log.warning("[GAME PAD] load bar stopped waiting for the first controller read after %d ms", elapsed_ms)
        return True
    return False


_pad_activity = {"at": 0}


def _pad_in_use(gp):
    """True while a controller is being used: a button held, a trigger pressed, or a stick pushed past STICK_SS_ACTIVITY_DEADZONE (the same rule a running game uses for the screen saver)."""
    dz = _gov.STICK_SS_ACTIVITY_DEADZONE
    return bool(getattr(gp, "wButtons", 0) or getattr(gp, "bLT", 0) > _gov.GAME_ANALOG_TRIGGER_DEADZONE or getattr(gp, "bRT", 0) > _gov.GAME_ANALOG_TRIGGER_DEADZONE
                or abs(getattr(gp, "sLX", 0)) > dz or abs(getattr(gp, "sLY", 0)) > dz
                or abs(getattr(gp, "sRX", 0)) > dz or abs(getattr(gp, "sRY", 0)) > dz)


def controller_activity_ticks():
    """The pygame ticks when any connected controller was last in use (any button, trigger or stick), read from the background controller reader, which this keeps running; 0 when none has been. Called every frame while Channel 03 shows, in a game, a menu or the screen saver alike."""
    # WARNING: owner 2026-12-04 ("it should recognize the controller when being used as active and when its not as inactive ... right now its not letting the controller wake up the screen saver, i had to use the keyboard"): the screen saver pauses a game, and a paused game and the menu reader (off while a game is loaded) read no controller, so only this reader sees a controller then.
    p = pad_poller_ensure()
    slots = p.fresh_slots() if p is not None else None
    if slots:
        for gp in slots.values():
            if gp is not None and _pad_in_use(gp):
                _pad_activity["at"] = pygame.time.get_ticks()
                break
    return _pad_activity["at"]


def pad_poller_stats():
    p = _pad_poller
    return p.stats() if p is not None else None


GAME_FRAME_TIMER.set_pad_stats_source(pad_poller_stats)


def _count_served():
    if _pad_snapshot["thread"] == threading.get_ident():
        GAME_FRAME_TIMER.count("pad_served")


def _current_pad_slots():
    """The tick snapshot on the game thread, else the newest background read, else None."""
    if _pad_snapshot["slots"] is not None and _pad_snapshot["thread"] == threading.get_ident():
        return _pad_snapshot["slots"]
    p = _pad_poller
    return p.fresh_slots() if p is not None else None


def pad_snapshot_begin():
    """Pins one controller read for this game tick: the newest background read, or one direct read if none is fresh."""
    _pad_snapshot["slots"] = None
    _pad_snapshot["thread"] = threading.get_ident()
    p = pad_poller_ensure()
    if p is not None:
        slots = p.fresh_slots()
        if slots is not None:
            _pad_snapshot["slots"] = slots
            GAME_FRAME_TIMER.add("pad_age", (time.monotonic() - p.latest[1]) * 1000.0)
            GAME_FRAME_TIMER.count("pad_pinned")
            return
        GAME_FRAME_TIMER.count("pad_stale")
    t0 = time.perf_counter()
    try:
        slots = _player_connected_slots_scan()
    except Exception as _swallowed_error:
        _log_swallowed("pad_snapshot_begin: slots = _player_connected_slots_scan()", _swallowed_error)
        return
    _pad_snapshot["slots"] = slots
    ms = (time.perf_counter() - t0) * 1000.0
    GAME_FRAME_TIMER.add("pad_scan", ms)
    GAME_FRAME_TIMER.add("input", ms)
    GAME_FRAME_TIMER.count("pad_scan")


def pad_snapshot_end():
    """Ends the per-tick controller snapshot."""
    _pad_snapshot["slots"] = None
    _pad_snapshot["thread"] = None


def _player_connected_slots():
    slots = _current_pad_slots()
    if slots is not None:
        _count_served()
        return _clone_slots(slots)
    return _player_connected_slots_scan()


def _snapshot_gamepad_state(slots):
    """First XInput pad, else the first pressed legacy pad, else the first legacy pad, from a snapshot."""
    for key in sorted(k for k in slots if isinstance(k, int)):
        return _gp_clone(slots[key])
    legacy = [gp for k, gp in slots.items() if isinstance(k, str) and k.startswith("di")]
    for gp in legacy:
        if gp.wButtons or gp.bLT > 20 or gp.bRT > 20:
            return _gp_clone(gp)
    return _gp_clone(legacy[0]) if legacy else None


def _player_connected_slots_scan(parts=None):
    out = {}
    _t0 = time.perf_counter()
    try:
        out.update(_try_xinput_read_all())
    except Exception as _swallowed_error:
        _log_swallowed("_player_connected_slots_scan: out.update(_try_xinput_read_all())", _swallowed_error)
    if parts is not None:
        parts["xinput"] = (time.perf_counter() - _t0) * 1000.0
    _t0 = time.perf_counter()
    try:
        for did, gp in _try_dinput_read_all().items():
            # WARNING: treat the common Xbox/XInput aliases as one physical pad, or one controller becomes Player 1 and Player 2.
            sig = _dinput_signature_of.get(did, "") or ""
            sig_lower = sig.lower()
            if out and any(marker in sig_lower for marker in (
                    "xinput", "xbox", "xbox 360", "xbox one",
                    "xbox series", "microsoft")):
                continue
            out[f"di{did}"] = gp
    except Exception as _swallowed_error:
        _log_swallowed("_player_connected_slots_scan: for did, gp in _try_dinput_read_all().items():", _swallowed_error)
    if parts is not None:
        parts["joy"] = (time.perf_counter() - _t0) * 1000.0
    if _is_running_under_wine():
        try:
            for path, reader in _get_all_linux_joystick_readers().items():
                gp = reader.read()
                if gp is not None:
                    out[f"js:{path}"] = gp
        except Exception as _swallowed_error:
            _log_swallowed("_player_connected_slots_scan: for path, reader in _get_all_linux_joystick_readers().items():", _swallowed_error)
    return out


def _ensure_player_slots_assigned():
    global _known_slots
    connected = _player_connected_slots()

    for player, slot in list(_player_slot_of.items()):
        if slot not in connected:
            del _player_slot_of[player]
            _slot_player_of.pop(slot, None)
    _known_slots &= set(connected.keys())

    for slot in sorted(connected.keys(), key=lambda s: (0, s) if isinstance(s, int) else (1, s)):
        if slot in _known_slots:
            continue
        if isinstance(slot, str) and slot.startswith("di") and slot[2:].isdigit():
            if int(slot[2:]) not in _dinput_ever_live:
                continue
        _known_slots.add(slot)
        if slot in _slot_player_of:
            continue

        sig = _slot_signature(slot)

        restored_player = None
        if sig is not None:
            for player in range(1, 5):
                if player not in _player_slot_of and _last_player_signature.get(player) == sig:
                    restored_player = player
                    break

        if restored_player is not None:
            _player_slot_of[restored_player] = slot
            _slot_player_of[slot] = restored_player
            log.info(f"[GAMEDECK MULTIPLAYER] Recognized returning controller ({sig}) -- "
                  f"restored to Player {restored_player}")
            continue

        for player in range(1, 5):
            if player not in _player_slot_of:
                _player_slot_of[player] = slot
                _slot_player_of[slot] = player
                if sig is not None:
                    _last_player_signature[player] = sig
                log.info(f"[GAMEDECK MULTIPLAYER] Auto-assigned controller slot {slot} -> Player {player}")
                break


def _libretro_port_for_player(player_num):
    return player_num - 1


def player_is_connected(player_num):
    return player_num in _player_slot_of


def player_gpstate(player_num):
    slot = _player_slot_of.get(player_num)
    if slot is None:
        return None
    return _player_connected_slots().get(slot)


def player1_gpstate():
    slot = _player_slot_of.get(1)
    if slot is not None:
        gp = _player_connected_slots().get(slot)
        if gp is not None:
            return gp
    return _read_gamepad_state()


def _player_reassign_arm(player_num):
    global _reassign_armed_player
    _reassign_armed_player = player_num
    log.info(f"[GAMEDECK MULTIPLAYER] Reassign armed for Player {player_num} -- press a button on the controller to use")


def _player_reassign_cancel():
    global _reassign_armed_player
    _reassign_armed_player = None


def _player_reassign_poll():
    global _reassign_armed_player
    if _reassign_armed_player is None:
        return None
    player_num = _reassign_armed_player
    connected = _player_connected_slots()
    for slot, gp in connected.items():
        if gp.wButtons or gp.bLT > 40 or gp.bRT > 40:
            old_player = _slot_player_of.get(slot)
            if old_player is not None and old_player != player_num:
                _player_slot_of.pop(old_player, None)
            old_slot = _player_slot_of.get(player_num)
            if old_slot is not None:
                _slot_player_of.pop(old_slot, None)
            _player_slot_of[player_num] = slot
            _slot_player_of[slot] = player_num
            _known_slots.add(slot)
            sig = _slot_signature(slot)
            if sig is not None:
                _last_player_signature[player_num] = sig
            _reassign_armed_player = None
            log.info(f"[GAMEDECK MULTIPLAYER] Player {player_num} reassigned -> controller slot {slot}")
            return player_num
    return None


_menu_nav_slot = None
_menu_reassign_armed = False


def _menu_nav_gpstate():
    if _menu_nav_slot is not None:
        gp = _player_connected_slots().get(_menu_nav_slot)
        if gp is not None:
            return gp
    return _read_gamepad_state()


def menu_nav_connected():
    return _menu_nav_gpstate() is not None


def _menu_reassign_arm():
    global _menu_reassign_armed
    _menu_reassign_armed = True
    log.info("[GAMEDECK MULTIPLAYER] Reassign armed for MENU nav -- press a button on the controller to use")


def _menu_reassign_cancel():
    global _menu_reassign_armed
    _menu_reassign_armed = False


def _menu_reassign_poll():
    global _menu_reassign_armed, _menu_nav_slot
    if not _menu_reassign_armed:
        return False
    connected = _player_connected_slots()
    for slot, gp in connected.items():
        if gp.wButtons or gp.bLT > 40 or gp.bRT > 40:
            _menu_nav_slot = slot
            _menu_reassign_armed = False
            log.info(f"[GAMEDECK MULTIPLAYER] MENU nav reassigned -> controller slot {slot}")
            return True
    return False


# ============================================================================
# SECTION: Gamepad input: Linux joystick
# ============================================================================


_JS_EVENT_FMT    = "<Ihbb"
_JS_EVENT_SIZE   = struct.calcsize(_JS_EVENT_FMT)
_JS_EVENT_BUTTON = 0x01
_JS_EVENT_AXIS   = 0x02
_JS_EVENT_INIT   = 0x80

_JS_BUTTON_MAP = {
    0: _XI_A, 1: _XI_B, 2: _XI_X, 3: _XI_Y,
    4: _XI_LB, 5: _XI_RB, 6: _XI_BACK, 7: _XI_START,
    8: _XI_LS, 9: _XI_RS,
    10: _XI_UP, 11: _XI_DOWN, 12: _XI_LEFT, 13: _XI_RIGHT,
}
_JS_AXIS_MAP         = {0: "sLX", 1: "sLY", 3: "sRX", 4: "sRY"}
_JS_TRIGGER_AXIS_MAP = {2: "bLT", 5: "bRT"}
_JS_HAT_X_AXIS = 6
_JS_HAT_Y_AXIS = 7


_JS_DEAD_TIMEOUT = _gov.JS_DEAD_TIMEOUT_SECONDS

_gamepad_perm_denied_path = None


def gamepad_permission_denied_path():
    return _gamepad_perm_denied_path

def _candidate_joystick_paths():
    try:
        entries = os.listdir("Z:\\dev\\input")
        nodes = sorted(
            (e for e in entries if re.fullmatch(r"js\d+", e)),
            key=lambda e: int(e[2:]),
        )
        if nodes:
            return [f"Z:\\dev\\input\\{n}" for n in nodes]
    except Exception as _swallowed_error:
        _log_swallowed("_candidate_joystick_paths: entries = os.listdir('Z:\\\\dev\\\\input')", _swallowed_error)
    return [f"Z:\\dev\\input\\js{i}" for i in range(8)]


def _linux_js_serial(path):
    try:
        m = re.search(r"js(\d+)$", path)
        if not m:
            return None
        js_num = m.group(1)
        base = f"Z:\\sys\\class\\input\\js{js_num}\\device"
        cur = base
        for _ in range(5):
            try:
                with open(cur + "\\serial", "r") as f:
                    s = f.read().strip()
                    if s:
                        return s
            except Exception as _swallowed_error:
                _log_swallowed("_linux_js_serial: with open(cur + '\\\\serial', 'r') as f:", _swallowed_error)
            cur += "\\.."
        return None
    except Exception as _swallowed_error:
        _log_swallowed("_linux_js_serial: m = re.search(r'js(/d+)$', path)", _swallowed_error)
        return None


def _linux_js_port_path(path):
    try:
        m = re.search(r"js(\d+)$", path)
        if not m:
            return None
        js_num = m.group(1)
        target = os.readlink(f"Z:\\sys\\class\\input\\js{js_num}\\device")
        m2 = re.search(r"/(\d+-[\d.]+)(?::[\d.]+)?/", target.replace("\\", "/") + "/")
        return m2.group(1) if m2 else None
    except Exception as _swallowed_error:
        _log_swallowed("_linux_js_port_path: m = re.search(r'js(/d+)$', path)", _swallowed_error)
        return None


def _linux_js_sysfs_signature(path):
    try:
        m = re.search(r"js(\d+)$", path)
        if not m:
            return None
        js_num = m.group(1)
        base = f"Z:\\sys\\class\\input\\js{js_num}\\device"
        with open(base + "\\id\\vendor", "r") as f:
            vendor = f.read().strip()
        with open(base + "\\id\\product", "r") as f:
            product = f.read().strip()
        name = ""
        try:
            with open(base + "\\name", "r") as f:
                name = f.read().strip()
        except Exception as _swallowed_error:
            _log_swallowed("_linux_js_sysfs_signature: with open(base + '\\\\name', 'r') as f:", _swallowed_error)
        base_sig = f"linux:{vendor}:{product}:{name}"
        serial = _linux_js_serial(path)
        if serial:
            return f"{base_sig}:serial:{serial}"
        port = _linux_js_port_path(path)
        if port:
            return f"{base_sig}:port:{port}"
        return base_sig
    except Exception as _swallowed_error:
        _log_swallowed("_linux_js_sysfs_signature: m = re.search(r'js(/d+)$', path)", _swallowed_error)
        return None


class _LinuxJoystickReader:

    def __init__(self, path):
        self._path          = path
        self._fd            = None
        self._state         = _GPState()
        self._failed        = False
        self._opened_at     = None
        self._last_event_at = None
        self.signature       = _linux_js_sysfs_signature(path)
        self._open()

    def _open(self):
        global _gamepad_perm_denied_path
        try:
            _o_nonblock = getattr(os, "O_NONBLOCK", 0o4000)
            self._fd = os.open(self._path, os.O_RDONLY | _o_nonblock)
            self._opened_at = time.monotonic()
            log.info(f"[GAMEPAD] Linux joystick fallback opened {self._path}")
            _gamepad_perm_denied_path = None
        except PermissionError as e:
            self._fd = None
            self._failed = True
            log.warning("Linux joystick fallback found %s but couldn't read it "
                        "(permission denied: %s)", self._path, e)
            _gamepad_perm_denied_path = self._path
        except Exception as e:
            self._fd = None
            self._failed = True
            log.warning(f"[GAMEPAD] Linux joystick fallback could not open {self._path}: {e}")

    def seems_dead(self, timeout=_JS_DEAD_TIMEOUT):
        if self._fd is None or self._last_event_at is not None:
            return False
        return self._opened_at is not None and (time.monotonic() - self._opened_at) > timeout

    def read(self):
        if self._fd is None:
            return None
        try:
            saw_event = False
            while True:
                try:
                    chunk = os.read(self._fd, _JS_EVENT_SIZE)
                except BlockingIOError:
                    # WARNING: the normal end: the joystick has no more events waiting.
                    break
                except OSError as _swallowed_error:
                    _log_swallowed("_LinuxJoystickReader.read: chunk = os.read(self._fd, _JS_EVENT_SIZE)", _swallowed_error)
                    break
                if len(chunk) < _JS_EVENT_SIZE:
                    break
                saw_event = True
                _t, value, ev_type, number = struct.unpack(_JS_EVENT_FMT, chunk)
                ev_type &= ~_JS_EVENT_INIT
                if ev_type == _JS_EVENT_BUTTON:
                    bit = _JS_BUTTON_MAP.get(number)
                    if bit:
                        if value:
                            self._state.wButtons |= bit
                        else:
                            self._state.wButtons &= ~bit
                elif ev_type == _JS_EVENT_AXIS:
                    if number in _JS_AXIS_MAP:
                        setattr(self._state, _JS_AXIS_MAP[number], value)
                    elif number in _JS_TRIGGER_AXIS_MAP:
                        scaled = max(0, min(255, int((value + 32768) / 65535 * 255)))
                        setattr(self._state, _JS_TRIGGER_AXIS_MAP[number], scaled)
                    elif number == _JS_HAT_X_AXIS:
                        self._state.wButtons &= ~(_XI_LEFT | _XI_RIGHT)
                        if value < -1000: self._state.wButtons |= _XI_LEFT
                        elif value > 1000: self._state.wButtons |= _XI_RIGHT
                    elif number == _JS_HAT_Y_AXIS:
                        self._state.wButtons &= ~(_XI_UP | _XI_DOWN)
                        if value < -1000: self._state.wButtons |= _XI_UP
                        elif value > 1000: self._state.wButtons |= _XI_DOWN
            if saw_event:
                self._last_event_at = time.monotonic()
        except Exception as e:
            _log_warn_throttled("linux_joystick_read", f"[GAMEPAD] Linux joystick fallback read error: {e}")
            return None
        corrected = _GPState()
        for name in _GPState.__slots__:
            setattr(corrected, name, getattr(self._state, name))
        return apply_stick_correction(corrected, f"js:{self._path}")


_linux_joystick_readers    = {}
_linux_joystick_dead_paths = set()
_linux_joystick_none_found_logged = False

def _get_all_linux_joystick_readers():
    global _linux_joystick_none_found_logged

    for path, reader in list(_linux_joystick_readers.items()):
        if reader.seems_dead():
            log.warning(f"[GAMEPAD] {path} opened but produced no events after "
                  f"{_JS_DEAD_TIMEOUT:.0f}s -- likely the wrong device node, dropping it.")
            del _linux_joystick_readers[path]
            _linux_joystick_dead_paths.add(path)

    all_candidates = _candidate_joystick_paths()
    for path in all_candidates:
        if path in _linux_joystick_readers or path in _linux_joystick_dead_paths:
            continue
        candidate = _LinuxJoystickReader(path)
        if candidate._failed:
            _linux_joystick_dead_paths.add(path)
        else:
            _linux_joystick_readers[path] = candidate

    if (not _linux_joystick_readers and not _linux_joystick_none_found_logged
            and all(p in _linux_joystick_dead_paths for p in all_candidates)):
        log.warning("[GAMEPAD] No usable Linux joystick device found under Z:\\dev\\input -- "
              "falling back to keyboard input only for this session. If a controller is "
              "plugged in, check 'ls -l /dev/input/js*' and group membership on the Linux host.")
        _linux_joystick_none_found_logged = True

    return _linux_joystick_readers


def _get_linux_joystick_reader():
    readers = _get_all_linux_joystick_readers()
    return next(iter(readers.values()), None)


# ============================================================================
# SECTION: Stick deadzone settings & maths
# ============================================================================

STICK_MAX = 32767.0
STICK_SETTING_NAMES = ("deadzone", "sensitivity", "axis_threshold")
STICK_PLAYERS = tuple(range(1, _nav.STICK_DZ_PLAYER_COUNT + 1))


class StickSettings(collections.namedtuple("StickSettings", "enabled deadzone sensitivity axis_threshold")):
    """The stick settings in use: the switch, then the deadzone, sensitivity and axis threshold as fractions (1.0 = 100 percent)."""


def stick_config_key(key, player=1):
    """Returns the config key a stick setting is saved under for a player; Player 1 keeps the plain key, Players 2 to 4 add _p2 to _p4."""
    return key if player == 1 else "%s_p%d" % (key, player)


def stick_switch_on(config, player=1):
    """Returns True when the stick deadzone switch is on in the config for a player."""
    return bool(config.get(stick_config_key(_gov.STICK_DZ_ENABLED_KEY, player), _gov.STICK_DZ_ENABLED_DEFAULT))


def _stick_percent(config, name, enabled, player=1):
    key, default, low, high, _step = _gov.STICK_DZ_SPECS[name]
    if not enabled:
        return default
    try:
        value = int(config.get(stick_config_key(key, player), default))
    except (TypeError, ValueError) as _swallowed_error:
        _log_swallowed("_stick_percent: value = int(config.get(stick_config_key(key, player), default))", _swallowed_error)
        value = default
    return max(low, min(high, value))


def stick_settings_from_config(config, player=1):
    """Returns the StickSettings a config holds for a player; with the switch off every value is its default."""
    enabled = stick_switch_on(config, player)
    return StickSettings(
        enabled,
        _stick_percent(config, "deadzone", enabled, player) / 100.0,
        _stick_percent(config, "sensitivity", enabled, player) / 100.0,
        _stick_percent(config, "axis_threshold", enabled, player) / 100.0,
    )


_stick_current = {_player: stick_settings_from_config({}, _player) for _player in STICK_PLAYERS}


def apply_stick_config(config):
    """Makes the settings of a config the ones every pad read uses, for all four players, and returns Player 1's."""
    for player in STICK_PLAYERS:
        _stick_current[player] = stick_settings_from_config(config, player)
    return _stick_current[1]


def current_stick_settings(player=1):
    """Returns the StickSettings in use for a player."""
    return _stick_current.get(player, _stick_current[1])


def stick_player_of_slot(slot):
    """Returns the player a pad slot is assigned to; a pad with no player yet counts as Player 1."""
    for player, assigned in list(_player_slot_of.items()):
        if assigned == slot:
            return player
    return 1


def menu_nav_stick_player():
    """Returns the player whose stick settings the menu navigation pad uses."""
    return stick_player_of_slot(_menu_nav_slot) if _menu_nav_slot is not None else 1


def reset_stick_defaults(config, player=1):
    """Writes every stick setting's default into the config for a player; the switch is left as it is."""
    for name in STICK_SETTING_NAMES:
        key, default, _low, _high, _step = _gov.STICK_DZ_SPECS[name]
        config[stick_config_key(key, player)] = default


def correct_stick_pair(x, y, deadzone, sensitivity):
    """Returns the raw (x, y) of one stick after the circular deadzone with rescale and then the sensitivity, each kept inside -32767..32767."""
    limit = int(STICK_MAX)
    if deadzone <= 0.0 and sensitivity == 1.0:
        return max(-limit, min(limit, int(x))), max(-limit, min(limit, int(y)))
    fx = max(-1.0, min(1.0, x / STICK_MAX))
    fy = max(-1.0, min(1.0, y / STICK_MAX))
    magnitude = math.hypot(fx, fy)
    if deadzone > 0.0:
        if magnitude <= deadzone:
            return 0, 0
        scaled = min(1.0, (magnitude - deadzone) / (1.0 - deadzone))
        factor = scaled / magnitude
        fx *= factor
        fy *= factor
    rx = int(fx * STICK_MAX)
    ry = int(fy * STICK_MAX)
    if sensitivity != 1.0:
        rx = int(rx * sensitivity)
        ry = int(ry * sensitivity)
    return max(-limit, min(limit, rx)), max(-limit, min(limit, ry))


def correct_stick_with_current(x, y, player=1):
    """Returns the raw (x, y) of one stick after the settings in use for a player."""
    settings = current_stick_settings(player)
    return correct_stick_pair(x, y, settings.deadzone, settings.sensitivity)


def apply_stick_correction(g, slot=None):
    """Keeps a pad state's raw stick values in rawLX to rawRY and replaces its sticks with the values after the stick settings of the player the pad slot belongs to; with that player's switch off the sticks are left as read."""
    g.rawLX, g.rawLY, g.rawRX, g.rawRY = g.sLX, g.sLY, g.sRX, g.sRY
    player = stick_player_of_slot(slot) if slot is not None else 1
    if current_stick_settings(player).enabled:
        g.sLX, g.sLY = correct_stick_with_current(g.sLX, g.sLY, player)
        g.sRX, g.sRY = correct_stick_with_current(g.sRX, g.sRY, player)
    return g


def stick_dinput_threshold_raw(player=1):
    """Returns the stick-to-D-pad threshold of a DirectInput pad in raw stick units; with the player's switch off it is the fixed value the app used before the menu."""
    if not current_stick_settings(player).enabled:
        return int(_gov.STICK_DZ_OFF_DINPUT_THRESHOLD)
    return stick_axis_threshold_raw(player)


def stick_axis_threshold_raw(player=1):
    """Returns the stick-to-D-pad threshold in raw stick units; with the player's switch off it is the fixed value the app used before the menu."""
    settings = current_stick_settings(player)
    if not settings.enabled:
        return int(_gov.STICK_DZ_OFF_DPAD_THRESHOLD)
    return int(settings.axis_threshold * STICK_MAX)


def toggle_stick_switch(config, player=1):
    """Flips a player's stick deadzone switch in the config and returns the new state."""
    key = stick_config_key(_gov.STICK_DZ_ENABLED_KEY, player)
    config[key] = not stick_switch_on(config, player)
    return config[key]


def stick_setting_percent(config, name, player=1):
    """Returns the saved percent of one stick setting for a player, repaired and clamped, whatever the switch says."""
    return _stick_percent(config, name, True, player)


def adjust_stick_setting(config, name, direction, player=1):
    """Moves one stick setting of a player a step down (direction -1) or up (direction 1) inside its range, saves it in the config and returns the new percent."""
    key, _default, low, high, step = _gov.STICK_DZ_SPECS[name]
    value = max(low, min(high, stick_setting_percent(config, name, player) + step * (1 if direction > 0 else -1)))
    config[stick_config_key(key, player)] = value
    return value


_stick_test_until = 0.0


def mark_stick_test_open():
    """Marks the Stick Deadzone screen as open for the next few frames; the menu-nav thread ignores the sticks while it is."""
    global _stick_test_until
    _stick_test_until = time.monotonic() + _gov.STICK_DZ_TEST_HOLD_SECONDS


def stick_test_open():
    """Returns True while the Stick Deadzone screen is open."""
    return time.monotonic() < _stick_test_until


def stick_test_sticks(player=1):
    """Returns ((left x, left y), (right x, right y)) of a player's pad, or None when there is no pad."""
    try:
        gp = player1_gpstate() if player == 1 else player_gpstate(player)
    except Exception as _swallowed_error:
        _log_swallowed("stick_test_sticks: gp = player1_gpstate() if player == 1 else player_gpstate(pl", _swallowed_error)
        return None
    if gp is None:
        return None
    return (gp.rawLX, gp.rawLY), (gp.rawRX, gp.rawRY)


def stick_direction_names(x, y, threshold):
    """Returns the names of the D-pad directions a stick pair fires at a threshold."""
    names = []
    if y > threshold:
        names.append("UP")
    if y < -threshold:
        names.append("DOWN")
    if x < -threshold:
        names.append("LEFT")
    if x > threshold:
        names.append("RIGHT")
    return names


# ============================================================================
# SECTION: Stick deadzone screen
# ============================================================================


def _draw_stick_test(panel, center_x, center_y, sticks, ui_color, font, config, player=1):
    radius = int(_gov.STICK_DZ_TEST_RADIUS)
    settings = stick_settings_from_config(config, player)
    threshold = settings.axis_threshold * STICK_MAX if settings.enabled else float(_gov.STICK_DZ_OFF_DPAD_THRESHOLD)
    for index, title in enumerate(("LEFT", "RIGHT")):
        cx = center_x - 350 + radius + index * 360
        raw = sticks[index] if sticks else (0, 0)
        out = correct_stick_pair(raw[0], raw[1], settings.deadzone, settings.sensitivity)
        pygame.draw.circle(panel, _gov.COLOR_GAME_STICK_RING_FILL, (cx, center_y), radius)
        pygame.draw.circle(panel, _gov.COLOR_GAME_STICK_RING_EDGE, (cx, center_y), radius, 1)
        if settings.deadzone > 0.0:
            pygame.draw.circle(panel, _gov.COLOR_GAME_STICK_DEADZONE_RING, (cx, center_y), max(1, int(radius * settings.deadzone)), 1)
        line = int(radius * threshold / STICK_MAX)
        pygame.draw.line(panel, _gov.COLOR_GAME_STICK_THRESHOLD_LINE, (cx - line, center_y - radius), (cx - line, center_y + radius), 1)
        pygame.draw.line(panel, _gov.COLOR_GAME_STICK_THRESHOLD_LINE, (cx + line, center_y - radius), (cx + line, center_y + radius), 1)
        pygame.draw.line(panel, _gov.COLOR_GAME_STICK_THRESHOLD_LINE, (cx - radius, center_y - line), (cx + radius, center_y - line), 1)
        pygame.draw.line(panel, _gov.COLOR_GAME_STICK_THRESHOLD_LINE, (cx - radius, center_y + line), (cx + radius, center_y + line), 1)
        for pair, color, size in ((raw, _gov.COLOR_GAME_STICK_RAW, 4), (out, ui_color, 5)):
            fx, fy = pair[0] / STICK_MAX, pair[1] / STICK_MAX
            magnitude = math.hypot(fx, fy)
            if magnitude > 1.0:
                fx, fy = fx / magnitude, fy / magnitude
            pygame.draw.circle(panel, color, (cx + int(fx * radius), center_y - int(fy * radius)), size)
        text_x = cx + radius + 14
        names = " ".join(stick_direction_names(out[0], out[1], threshold)) or "-"
        for row, (text, color) in enumerate((
                ("%s STICK" % title, _gov.COLOR_GAME_LABEL_GREY),
                ("RAW  %6d %6d" % raw, _gov.COLOR_GAME_STICK_RAW),
                ("OUT  %6d %6d" % out, ui_color),
                ("FIRES  %s" % names, _gov.COLOR_GAME_LABEL_GREY))):
            panel.blit(font.render(text, True, color), (text_x, center_y - radius + 6 + row * 22))


def _mouse_panel_target(real_surface, target, base, rect, state, **kwargs):
    """Registers one mouse button of a page drawn at base size and scaled into `target` on real_surface: rect is in the page's own coordinates."""
    tx, ty, tw, th = target
    sx, sy = tw / float(base[0]), th / float(base[1])
    x, y, w, h = rect
    _ui.mouse_target(real_surface, (tx + x * sx, ty + y * sy, w * sx, h * sy), state, **kwargs)


_core_opts_scroll = {"row": None, "t0": 0.0, "seen": 0.0, "first": 0}


def _core_opts_label(font, text, colour, room, highlighted, now, state=None):
    """One Core Options label no wider than room: a label that fits is drawn whole; a longer one scrolls sideways while its row is highlighted (as Advanced Settings labels do) and ends in "…" otherwise."""
    whole = font.render(text, True, colour)
    over = whole.get_width() - room
    if over <= 0:
        return whole
    if not highlighted:
        while font.size(text)[0] > room and len(text) > 4:
            text = text[:-2].rstrip() + "…"
        return font.render(text, True, colour)
    state = _core_opts_scroll if state is None else state
    offset = _ui._marquee_offset(over, now - state["t0"], _gov.ADVANCED_MENU_SCROLL_SPEED_PX, _gov.ADVANCED_MENU_SCROLL_PAUSE_SECONDS)
    clip = pygame.Surface((room, whole.get_height()), pygame.SRCALPHA)
    clip.blit(whole, (-offset, 0))
    return clip


def render_core_options_ui(surface, rect, ui_color, db, rows, cursor):
    """Draws a console's Core Options page into rect: one row a choice (its name in the core's own words on the left, its value between arrows on the right), then Reset To Defaults and Close; cursor is the row index (len(rows) Reset, len(rows) + 1 Close), rows from the main script's _core_opts_page."""
    import colorsys
    target_x, target_y, target_w, target_h = rect
    base_w, base_h = 996, 525
    panel = pygame.Surface((base_w, base_h), pygame.SRCALPHA)
    config = db.config if db is not None else {}
    hue = config.get("theme_bg_hue", 220) / 360.0
    r, g, b = colorsys.hsv_to_rgb(hue, 0.6, 0.15)
    opacity = int((config.get("menu_opacity", 50) / 100.0) * 255)
    panel.fill((int(r * 255), int(g * 255), int(b * 255), opacity))
    f_title = _cached_font("Courier New", 24, bold=True)
    f_opt = _cached_font("Courier New", 17, bold=True)
    center_x = base_w // 2
    mouse_rects = []
    # WARNING: owner 2026-12-02: "no we are not doing on screen hints to visit a menu"; the page has its title, rows and buttons only (while the core's options are read, only the Renderer row shows).
    title = f_title.render("CORE OPTIONS", True, ui_color)
    panel.blit(title, (center_x - title.get_width() // 2, 16))
    label_x, value_right = 60, base_w - 60
    row_y, row_gap = 66, 30
    label_room = 560
    now = time.time()
    # WARNING: owner 2026-12-03: "it either needs to scroll the text when hovered over or use multiple lines"; the highlighted row's long label scrolls from its start each time the highlight moves to it (a mouse over a row highlights it).
    if cursor != _core_opts_scroll["row"] or now - _core_opts_scroll["seen"] > 0.75:
        _core_opts_scroll["row"], _core_opts_scroll["t0"] = cursor, now
    _core_opts_scroll["seen"] = now
    # WARNING: owner 2026-12-04 (every console got the page; a core may list more rows than the page holds): at most CORE_OPTS_VISIBLE_ROWS rows show, the window moving to keep the highlighted row in it, with an arrow above or below when rows are hidden that way.
    shown = max(1, int(_gov.CORE_OPTS_VISIBLE_ROWS))
    first = min(max(0, _core_opts_scroll.get("first", 0)), max(0, len(rows) - shown))
    if cursor < len(rows):
        if cursor < first:
            first = cursor
        elif cursor >= first + shown:
            first = cursor - shown + 1
    _core_opts_scroll["first"] = first
    if first > 0:
        up = f_opt.render("^", True, _gov.COLOR_GAME_LABEL_GREY)
        panel.blit(up, (center_x - up.get_width() // 2, row_y - row_gap // 2 - 4))
    for i, row in enumerate(rows):
        if not first <= i < first + shown:
            continue
        y = row_y + (i - first) * row_gap
        colour = ui_color if cursor == i else _gov.COLOR_GAME_LABEL_GREY
        panel.blit(_core_opts_label(f_opt, str(row["label"]).upper(), colour, label_room, cursor == i, now), (label_x, y))
        value = f_opt.render("<  %s  >" % row["value"], True, colour)
        panel.blit(value, (value_right - value.get_width(), y))
        if cursor == i:
            pygame.draw.rect(panel, ui_color, (label_x - 10, y - 4, value_right - label_x + 20, f_opt.get_height() + 8), SELECTION_BORDER_WIDTH, border_radius=6)
        mouse_rects.append(((label_x - 10, y - 4, value_right - label_x + 20, f_opt.get_height() + 8),
                            {"menu_layer": "GAMES_CORE_OPTS", "core_opts_cursor": i}, {"slider": True}))
    if first + shown < len(rows):
        down = f_opt.render("v", True, _gov.COLOR_GAME_LABEL_GREY)
        panel.blit(down, (center_x - down.get_width() // 2, row_y + shown * row_gap - 8))
    reset_index = len(rows)
    reset = f_opt.render("[ RESET TO DEFAULTS ]", True, ui_color if cursor == reset_index else _gov.COLOR_GAME_LABEL_GREY)
    reset_y = row_y + min(len(rows), shown) * row_gap + (20 if first + shown < len(rows) else 8)
    panel.blit(reset, (center_x - reset.get_width() // 2, reset_y))
    mouse_rects.append(((center_x - reset.get_width() // 2 - 5, reset_y - 3, reset.get_width() + 10, reset.get_height() + 6),
                        {"menu_layer": "GAMES_CORE_OPTS", "core_opts_cursor": reset_index}, {}))
    close_w, close_h = 110, 40
    close_x, close_y = base_w - close_w - 25, base_h - 52
    pygame.draw.rect(panel, _ui.COLOR_GAME_OFF_RED, (close_x, close_y, close_w, close_h), border_radius=4)
    if cursor == reset_index + 1:
        pygame.draw.rect(panel, ui_color, (close_x, close_y, close_w, close_h), SELECTION_BORDER_WIDTH, border_radius=4)
    close_lbl = f_opt.render("Close", True, _gov.COLOR_TEXT_WHITE)
    panel.blit(close_lbl, (close_x + close_w // 2 - close_lbl.get_width() // 2, close_y + close_h // 2 - close_lbl.get_height() // 2))
    mouse_rects.append(((close_x, close_y, close_w, close_h), {"menu_layer": "GAMES_CORE_OPTS", "core_opts_cursor": reset_index + 1}, {}))
    if target_w > 0 and target_h > 0:
        surface.blit(pygame.transform.smoothscale(panel, (target_w, target_h)), (target_x, target_y))
        for _m_rect, _m_state, _m_kw in mouse_rects:
            _mouse_panel_target(surface, (target_x, target_y, target_w, target_h), (base_w, base_h), _m_rect, _m_state, **_m_kw)


def render_stick_deadzone_ui(surface, rect, ui_color, db, cursor, rows, sticks=None, player=1):
    """Draws the Stick Deadzone screen of one player into rect: the switch, the setting rows and Reset to Defaults while the player's switch is on, the four player squares at the bottom left, and the Close button; cursor is the index into rows and sticks the pair from stick_test_sticks."""
    import colorsys
    target_x, target_y, target_w, target_h = rect
    base_w, base_h = 996, 525
    panel = pygame.Surface((base_w, base_h), pygame.SRCALPHA)
    config = db.config if db is not None else {}
    hue = config.get("theme_bg_hue", 220) / 360.0
    r, g, b = colorsys.hsv_to_rgb(hue, 0.6, 0.15)
    opacity = int((config.get("menu_opacity", 50) / 100.0) * 255)
    bg_layer = pygame.Surface((base_w, base_h), pygame.SRCALPHA)
    bg_layer.fill((int(r * 255), int(g * 255), int(b * 255), opacity))
    panel.blit(bg_layer, (0, 0))

    f_title = _cached_font("Courier New", 24, bold=True)
    f_opt = _cached_font("Courier New", 19, bold=True)
    # WARNING: owner 2026-12-25 ("make sure all new stuff added is respecing our minimum text size for visibility on crt tvs"): no text on this page under MENU_MIN_FONT_PX.
    f_small = _cached_font("Courier New", _gov.MENU_MIN_FONT_PX, bold=True)
    center_x = base_w // 2
    enabled = stick_switch_on(config, player)
    labels = {
        _nav.STICK_DZ_DEADZONE: "ANALOG DEADZONE",
        _nav.STICK_DZ_SENSITIVITY: "ANALOG SENSITIVITY",
        _nav.STICK_DZ_AXIS: "BUTTON AXIS THRESHOLD",
    }
    selected = _nav.stick_dz_cell(rows, cursor)
    mouse_rects = []

    def _mouse_cell(rect, cell, **kwargs):
        if cell in rows:
            mouse_rects.append((rect, {"menu_layer": "GAMES_STICK_DZ", "stick_dz_cursor": rows.index(cell)}, kwargs))

    def option_color(cell):
        return ui_color if selected == cell else _gov.COLOR_GAME_LABEL_GREY

    title = f_title.render("STICK DEADZONE", True, ui_color)
    panel.blit(title, (center_x - title.get_width() // 2, 20))

    row_y = 90
    row_gap = 56
    lbl = f_opt.render("STICK DEADZONE", True, option_color(_nav.STICK_DZ_SWITCH))
    sw_w, sw_h = 55, 24
    group_w = lbl.get_width() + 14 + sw_w
    left = center_x - group_w // 2
    panel.blit(lbl, (left, row_y))
    sw_x, sw_y = left + lbl.get_width() + 14, row_y + lbl.get_height() // 2 - sw_h // 2
    pygame.draw.rect(panel, _ui.COLOR_GAME_SWITCH_ON if enabled else _ui.COLOR_GAME_SWITCH_OFF, (sw_x, sw_y, sw_w, sw_h), border_radius=12)
    pygame.draw.circle(panel, _gov.COLOR_TEXT_WHITE, (sw_x + sw_w - 14 if enabled else sw_x + 14, sw_y + sw_h // 2), 9)
    if selected == _nav.STICK_DZ_SWITCH:
        pygame.draw.rect(panel, ui_color, (sw_x, sw_y, sw_w, sw_h), SELECTION_BORDER_WIDTH, border_radius=12)
    _mouse_cell((left, sw_y - 4, group_w, sw_h + 8), _nav.STICK_DZ_SWITCH)

    if enabled:
        bar_w, bar_h = 260, 10
        label_x = center_x - 330
        bar_x = center_x + 10
        for i, name in enumerate(_nav.STICK_DZ_SETTINGS):
            y_pos = row_y + row_gap * (i + 1)
            _key, _default, low, high, _step = _gov.STICK_DZ_SPECS[name]
            value = stick_setting_percent(config, name, player)
            text = f_opt.render(labels[name], True, option_color(name))
            panel.blit(text, (label_x, y_pos))
            bar_y = y_pos + text.get_height() // 2 - bar_h // 2
            pygame.draw.rect(panel, _ui.COLOR_GAME_SWITCH_OFF, (bar_x, bar_y, bar_w, bar_h), border_radius=5)
            fill = int(bar_w * (value - low) / float(high - low))
            pygame.draw.rect(panel, _ui.COLOR_GAME_SWITCH_ON, (bar_x, bar_y, fill, bar_h), border_radius=5)
            pygame.draw.circle(panel, _gov.COLOR_TEXT_WHITE, (bar_x + fill, bar_y + bar_h // 2), 9)
            if selected == name:
                pygame.draw.circle(panel, ui_color, (bar_x + fill, bar_y + bar_h // 2), 9, SELECTION_BORDER_WIDTH)
            number = f_opt.render("%d%%" % value, True, option_color(name))
            panel.blit(number, (bar_x + bar_w + 22, y_pos))
            _mouse_cell((label_x, y_pos - 6, bar_x + bar_w + 22 + number.get_width() - label_x, text.get_height() + 12), name, enter=False, slider=True)
        reset = f_opt.render("[ RESET TO DEFAULTS ]", True, option_color(_nav.STICK_DZ_RESET))
        _reset_y = row_y + row_gap * (len(_nav.STICK_DZ_SETTINGS) + 1)
        panel.blit(reset, (center_x - reset.get_width() // 2, _reset_y))
        _mouse_cell((center_x - reset.get_width() // 2 - 5, _reset_y - 3, reset.get_width() + 10, reset.get_height() + 6), _nav.STICK_DZ_RESET)
        hint = f_small.render("LEFT / RIGHT change the highlighted value", True, _gov.COLOR_GAME_HINT_TEXT)
        panel.blit(hint, (center_x - hint.get_width() // 2, 54))
        _draw_stick_test(panel, center_x, 408, sticks, ui_color, f_small, config, player)

    sq_size, sq_gap = 34, 8
    sq_x0 = 16
    sq_y = base_h - sq_size - 14
    for p in range(1, _nav.STICK_DZ_PLAYER_COUNT + 1):
        sq_x = sq_x0 + (p - 1) * (sq_size + sq_gap)
        connected = player_is_connected(p) if p > 1 else True
        is_active = (p == player)
        if is_active:
            fill = ui_color
        elif connected:
            fill = _gov.COLOR_GAME_PLAYER_BOX_CONNECTED
        else:
            fill = _gov.COLOR_GAME_PLAYER_BOX_EMPTY
        txt_col = _gov.COLOR_GAME_PLAYER_TEXT_LIT if is_active else (_gov.COLOR_GAME_PLAYER_TEXT_CONNECTED if connected else _gov.COLOR_GAME_PLAYER_TEXT_OFF)
        pygame.draw.rect(panel, fill, (sq_x, sq_y, sq_size, sq_size), border_radius=6)
        _p_rows = _nav.stick_dz_rows(stick_switch_on(config, p))
        mouse_rects.append(((sq_x, sq_y, sq_size, sq_size), {"menu_layer": "GAMES_STICK_DZ", "stick_dz_player": p,
                                                             "stick_dz_cursor": _p_rows.index(_nav.STICK_DZ_PLAYERS)},
                            {"hover_state": {"menu_layer": "GAMES_STICK_DZ", "stick_dz_cursor": rows.index(_nav.STICK_DZ_PLAYERS)}}))
        if selected == _nav.STICK_DZ_PLAYERS and is_active:
            pygame.draw.rect(panel, _gov.COLOR_TEXT_WHITE, (sq_x, sq_y, sq_size, sq_size), 2, border_radius=6)
        num_surf = f_opt.render(str(p), True, txt_col)
        panel.blit(num_surf, (sq_x + sq_size // 2 - num_surf.get_width() // 2, sq_y + sq_size // 2 - num_surf.get_height() // 2))
    squares_right = sq_x0 + _nav.STICK_DZ_PLAYER_COUNT * (sq_size + sq_gap) - sq_gap
    who = f_small.render("PLAYER %d SETTINGS" % player, True, option_color(_nav.STICK_DZ_PLAYERS))
    panel.blit(who, (squares_right + 14, sq_y + sq_size // 2 - who.get_height() // 2))

    off_red = _ui.COLOR_GAME_OFF_RED
    close_w, close_h = 110, 40
    close_x = base_w - close_w - 25
    close_y = base_h - 52
    pygame.draw.rect(panel, off_red, (close_x, close_y, close_w, close_h), border_radius=4)
    _mouse_cell((close_x, close_y, close_w, close_h), _nav.CLOSE)
    if selected == _nav.CLOSE:
        pygame.draw.rect(panel, ui_color, (close_x, close_y, close_w, close_h), SELECTION_BORDER_WIDTH, border_radius=4)
    close_lbl = f_opt.render("Close", True, _gov.COLOR_TEXT_WHITE)
    panel.blit(close_lbl, (close_x + close_w // 2 - close_lbl.get_width() // 2, close_y + close_h // 2 - close_lbl.get_height() // 2))

    if target_w > 0 and target_h > 0:
        surface.blit(pygame.transform.smoothscale(panel, (target_w, target_h)), (target_x, target_y))
        # WARNING: owner 2026-12-02 (the mouse audit): this page had no mouse targets; a player square is pointed at like any button and a click shows that player's settings.
        for _m_rect, _m_state, _m_kw in mouse_rects:
            _mouse_panel_target(surface, (target_x, target_y, target_w, target_h), (base_w, base_h), _m_rect, _m_state, **_m_kw)


# ============================================================================
# SECTION: Stick deadzone & unified gamepad read
# ============================================================================


def _stick_to_dpad_hysteresis(sLX, sLY, dead, latch):
    """Convert raw stick X/Y values into up/down/left/right booleans with hysteresis."""
    release = dead * _gov.STICK_DZ_DPAD_RELEASE_FRACTION
    up    = (sLY >  dead) or (latch.get("up", False)    and sLY >  release)
    down  = (sLY < -dead) or (latch.get("down", False)  and sLY < -release)
    left  = (sLX < -dead) or (latch.get("left", False)  and sLX < -release)
    right = (sLX >  dead) or (latch.get("right", False) and sLX >  release)
    latch["up"], latch["down"], latch["left"], latch["right"] = up, down, left, right
    return up, down, left, right


def _read_gamepad_state():
    if not _is_running_under_wine():
        _slots = _current_pad_slots()
        if _slots is not None:
            _count_served()
            return _snapshot_gamepad_state(_slots)
    gp = _try_xinput_read()
    if gp is not None:
        return gp
    if _is_running_under_wine():
        reader = _get_linux_joystick_reader()
        if reader is not None:
            return reader.read()
    else:
        di = _try_dinput_read_all()
        if di:
            for gp_candidate in di.values():
                if gp_candidate.wButtons or gp_candidate.bLT > 20 or gp_candidate.bRT > 20:
                    return gp_candidate
            return next(iter(di.values()))
    return None


# ============================================================================
# SECTION: Console button definitions & menu-nav mapping
# ============================================================================


CONSOLE_BUTTON_DEFS = {
    "GB": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "Start", "Select"],
        "left_btns":  ["Up", "Left", "Right", "Down", "Select"],
        "right_btns": ["A", "B", "Start"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "A", "B", "Start", "Select"],
        "hotspots": {
            "Up":     (0.237, 0.565),
            "Left":   (0.130, 0.633),
            "Right":  (0.345, 0.633),
            "Down":   (0.237, 0.700),
            "A":      (0.832, 0.613),
            "B":      (0.680, 0.661),
            "Start":  (0.537, 0.789),
            "Select": (0.388, 0.789),
        },
        "default_map": {
            "A":      0x5A,
            "B":      0x58,
            "Start":  0x0D,
            "Select": 0x08,
            "Up":     0x26,  "Down":  0x28,
            "Left":   0x25,  "Right": 0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "B", _XI_B: "A",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },
    "GBC": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "Start", "Select"],
        "left_btns":  ["Up", "Left", "Right", "Down", "Select"],
        "right_btns": ["A", "B", "Start"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "A", "B", "Start", "Select"],
        "hotspots": {
            "Up":     (0.248, 0.560),
            "Down":   (0.248, 0.675),
            "Left":   (0.158, 0.617),
            "Right":  (0.338, 0.617),
            "A":      (0.808, 0.599),
            "B":      (0.649, 0.638),
            "Select": (0.417, 0.761),
            "Start":  (0.563, 0.761),
        },
        "default_map": {
            "A":      0x5A, "B":      0x58,
            "Start":  0x0D, "Select": 0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "B", _XI_B: "A",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "GBA": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "L", "R", "Start", "Select"],
        "left_btns":  ["L", "Up", "Left", "Right", "Down"],
        "right_btns": ["R", "A", "B", "Start", "Select"],
        "btn_seq":    ["Up", "Down", "Left", "Right", "L", "R", "A", "B", "Start", "Select"],
        "hotspots": {
            "Up":     (0.146, 0.345),
            "Down":   (0.146, 0.500),
            "Left":   (0.100, 0.420),
            "Right":  (0.192, 0.420),
            "A":      (0.899, 0.413),
            "B":      (0.812, 0.493),
            "Start":  (0.158, 0.665),
            "Select": (0.158, 0.772),
            "L":      (0.130, 0.130),
            "R":      (0.870, 0.130),
        },
        "default_map": {
            "A":      0x5A, "B":      0x58,
            "L":      0x41, "R":      0x53,
            "Start":  0x0D, "Select": 0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "B", _XI_B: "A",
            _XI_LB: "L", _XI_RB: "R",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "NES": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "Start", "Select"],
        "left_btns":  ["Up", "Left", "Right", "Down", "Select"],
        "right_btns": ["A", "B", "Start"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "A", "B", "Start", "Select"],
        "hotspots": {
            "Up":     (0.280, 0.434),
            "Down":   (0.280, 0.600),
            "Left":   (0.235, 0.515),
            "Right":  (0.325, 0.515),
            "B":      (0.689, 0.575),
            "A":      (0.782, 0.575),
            "Select": (0.457, 0.568),
            "Start":  (0.557, 0.568),
        },
        "default_map": {
            "A":      0x5A, "B":      0x58,
            "Start":  0x0D, "Select": 0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "B", _XI_B: "A",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "SNES": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "X", "Y", "L", "R", "Start", "Select"],
        "left_btns":  ["L", "Up", "Left", "Right", "Down", "Select"],
        "right_btns": ["R", "X", "Y", "A", "B", "Start"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "L", "R", "A", "B", "X", "Y", "Start", "Select"],
        "hotspots": {
            "Up":     (0.251, 0.400),
            "Left":   (0.198, 0.485),
            "Right":  (0.305, 0.485),
            "Down":   (0.251, 0.570),
            "A":      (0.820, 0.546),
            "B":      (0.738, 0.622),
            "X":      (0.779, 0.402),
            "Y":      (0.680, 0.496),
            "L":      (0.260, 0.205),
            "R":      (0.740, 0.205),
            "Start":  (0.537, 0.512),
            "Select": (0.447, 0.512),
        },
        "default_map": {
            "A":      0x58, "B":      0x5A,
            "X":      0x53, "Y":      0x41,
            "L":      0x51, "R":      0x57,
            "Start":  0x0D, "Select": 0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "B", _XI_B: "A", _XI_X: "Y", _XI_Y: "X",
            _XI_LB: "L", _XI_RB: "R",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "GENESIS": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "C", "X", "Y", "Z", "Start"],
        "left_btns":  ["Up", "Left", "Right", "Down", "Start"],
        "right_btns": ["X", "Y", "Z", "A", "B", "C",],
        "btn_seq":    ["Up", "Left", "Right", "Down", "Start", "A", "B", "C", "X", "Y", "Z"],
        "hotspots": {
            "Up":     (0.250, 0.390),
            "Left":   (0.190, 0.483),
            "Right":  (0.310, 0.483),
            "Down":   (0.250, 0.577),
            "A":      (0.697, 0.666),
            "B":      (0.772, 0.607),
            "C":      (0.854, 0.555),
            "X":      (0.635, 0.477),
            "Y":      (0.725, 0.418),
            "Z":      (0.809, 0.363),
            "Start":  (0.500, 0.490),
        },
        "default_map": {
            "A":      0x41, "B":      0x53, "C":      0x45,
            "X":      0x44, "Y":      0x51, "Z":      0x57,
            "Start":  0x0D, "Mode":   0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "B", _XI_X: "C", _XI_Y: "X",
            _XI_LB: "Y", _XI_RB: "Z",
            _XI_START: "Start", _XI_BACK: "Mode",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "N64": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "Z", "L", "R", "CUp", "CDown", "CLeft", "CRight", "Start"],
        "left_btns":  ["L", "Up", "Left", "Right", "Down", "Start", "Z"],
        "right_btns": ["R", "CUp", "CLeft", "CRight", "CDown", "A", "B"],
        "btn_seq":    ["Up", "Down", "Left", "Right", "A", "B", "Z", "L", "R", "CUp", "CDown", "CLeft", "CRight", "Start"],
        "hotspots": {
            "Up":     (0.271, 0.272),
            "Left":   (0.235, 0.321),
            "Right":  (0.307, 0.321),
            "Down":   (0.271, 0.372),
            "A":      (0.676, 0.435),
            "B":      (0.630, 0.360),
            "Z":      (0.380, 0.592),
            "L":      (0.270, 0.147),
            "R":      (0.730, 0.147),
            "CUp":    (0.740, 0.243),
            "CDown":  (0.736, 0.384),
            "CLeft":  (0.691, 0.309),
            "CRight": (0.783, 0.314),
            "Start":  (0.499, 0.339),
        },
        "joy_hotspots": {
            "JoyUp":    (0.499, 0.446),
            "JoyDown":  (0.499, 0.632),
            "JoyLeft":  (0.437, 0.539),
            "JoyRight": (0.561, 0.539),
        },
        "default_map": {
            "A":      0x5A,
            "B":      0x58,
            "Z":      0,
            "L":      0x41,
            "R":      0x53,
            "CUp":    0x49,
            "CDown":  0x4B,
            "CLeft":  0x43,
            "CRight": 0x4C,
            "Start":  0x0D,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_X: "B",
            _XI_LB: "L", _XI_RB: "R", _XI_LT: "Z",
            _XI_START: "Start",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "PSX": {
        "buttons":    ["Up", "Down", "Left", "Right", "Cross", "Circle", "Square", "Triangle", "L1", "L2", "R1", "R2", "Start", "Select", "L3", "R3"],
        "left_btns":  ["L2", "L1", "Up", "Left", "Right", "Down", "Select", "L3", "L Stick"],
        "right_btns": ["R2", "R1", "Triangle", "Circle", "Square", "Cross", "Start", "R3", "R Stick"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "L1", "L2", "R1", "R2", "Cross", "Circle", "Square", "Triangle", "L3", "R3", "Start", "Select"],
        "hotspots": {
            "Up":     (0.283, 0.320),
            "Left":   (0.222, 0.405),
            "Right":  (0.345, 0.405),
            "Down":   (0.283, 0.490),
            "Cross":  (0.720, 0.480),
            "Circle": (0.785, 0.400),
            "Square": (0.660, 0.400),
            "Triangle":(0.720, 0.320),
            "L1":     (0.285, 0.225),
            "L2":     (0.285, 0.188),
            "R1":     (0.716, 0.225),
            "R2":     (0.715, 0.188),
            "Start":  (0.540, 0.408),
            "Select": (0.460, 0.408),
            "L3":     (0.388, 0.553),
            "R3":     (0.612, 0.553),
        },
        "sticks": {"L Stick": ("left", (0.388, 0.553)), "R Stick": ("right", (0.612, 0.553))},
        "default_map": {
            "Cross":    0x58, "Circle":  0x43, "Square":  0x5A, "Triangle": 0x53,
            "L1":       0x41, "L2":      0x51, "R1":      0x44, "R2":       0x45,
            "Start":    0x0D, "Select":  0x08, "L3":      0x46, "R3":       0x47,
            "Up":       0x26, "Down":    0x28,
            "Left":     0x25, "Right":   0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "Cross", _XI_B: "Circle", _XI_X: "Square", _XI_Y: "Triangle",
            _XI_LB: "L1", _XI_RB: "R1",
            _XI_LT: "L2", _XI_RT: "R2",
            _XI_START: "Start", _XI_BACK: "Select", _XI_LS: "L3", _XI_RS: "R3",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    # WARNING: owner 2026-11-30: "psp wire frame for you to add, rename, and hook up to the controller button layout in the controller mapping menu"; the hotspots are the button centres on assets/images/Wireframes/PSP_wireframe.png (1774 x 887). The PSP has one L and one R shoulder (the core's L and R); its analog nub is not on the layout, as on the PSX.
    "PSP": {
        "buttons":    ["Up", "Down", "Left", "Right", "Cross", "Circle", "Square", "Triangle", "L", "R", "Start", "Select"],
        "left_btns":  ["L", "Up", "Left", "Right", "Down", "Stick"],
        "right_btns": ["R", "Triangle", "Circle", "Square", "Cross", "Select", "Start"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "L", "R", "Cross", "Circle", "Square", "Triangle", "Start", "Select"],
        "hotspots": {
            "Up":       (0.131, 0.344),
            "Left":     (0.083, 0.445),
            "Right":    (0.179, 0.445),
            "Down":     (0.131, 0.547),
            "Cross":    (0.874, 0.560),
            "Circle":   (0.930, 0.451),
            "Square":   (0.820, 0.451),
            "Triangle": (0.874, 0.344),
            "L":        (0.165, 0.130),
            "R":        (0.835, 0.130),
            "Start":    (0.772, 0.821),
            "Select":   (0.705, 0.821),
        },
        "sticks": {"Stick": ("left", (0.131, 0.689))},
        "default_map": {
            "Cross":  0x58, "Circle": 0x43, "Square": 0x5A, "Triangle": 0x53,
            "L":      0x41, "R":      0x44,
            "Start":  0x0D, "Select": 0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "Cross", _XI_B: "Circle", _XI_X: "Square", _XI_Y: "Triangle",
            _XI_LB: "L", _XI_RB: "R",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    # WARNING: owner 2026-11-30 (a Lynx wireframe sent with the PSP's): the hotspots are the button centres on assets/images/Wireframes/LYNX_wireframe.png (1774 x 887); Option 1, Option 2 and Pause reach the core as L, R and Start (the libretro Handy core's own mapping). The drawing has no Pause button; Pause points at the third button under Option 2 (labelled RESET in the drawing).
    "LYNX": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "Option 1", "Option 2", "Pause"],
        "left_btns":  ["Up", "Left", "Right", "Down"],
        "right_btns": ["B", "A", "Option 1", "Option 2", "Pause"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "A", "B", "Option 1", "Option 2", "Pause"],
        "hotspots": {
            "Up":       (0.132, 0.378),
            "Left":     (0.083, 0.479),
            "Right":    (0.182, 0.479),
            "Down":     (0.132, 0.581),
            "A":        (0.839, 0.271),
            "B":        (0.904, 0.214),
            "Option 1": (0.776, 0.435),
            "Option 2": (0.776, 0.534),
            "Pause":    (0.776, 0.633),
        },
        "default_map": {
            "A":        0x5A, "B":        0x58,
            "Option 1": 0x41, "Option 2": 0x53,
            "Pause":    0x0D,
            "Up":       0x26, "Down":     0x28,
            "Left":     0x25, "Right":    0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "B", _XI_B: "A",
            _XI_LB: "Option 1", _XI_RB: "Option 2",
            _XI_START: "Pause",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    # WARNING: owner 2026-12-01: "arcade wire frame for button mapping. could probably be used for neo geo, arcade, and MAME"; the hotspots are the button centres on assets/images/Wireframes/ARCADE_wireframe.png (1774 x 887). The six buttons keep the RetroPad names the arcade cores read (top row Y X L, bottom row B A R; FBNeo puts punches on the top row and kicks on the bottom, Neo Geo A B C D on B A Y X); Select (coin) and Start are the two small buttons at the top left; a fight stick's face buttons reach the same places (its RB and RT are the right-hand column).
    "ARCADE": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "X", "Y", "L", "R", "Start", "Select"],
        "left_btns":  ["Select", "Start", "Up", "Left", "Right", "Down"],
        "right_btns": ["Y", "X", "L", "B", "A", "R"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "B", "A", "R", "Y", "X", "L", "Start", "Select"],
        "hotspots": {
            "Up":     (0.228, 0.282),
            "Left":   (0.145, 0.541),
            "Right":  (0.311, 0.541),
            "Down":   (0.228, 0.676),
            "Y":      (0.521, 0.359),
            "X":      (0.651, 0.344),
            "L":      (0.781, 0.344),
            "B":      (0.516, 0.584),
            "A":      (0.653, 0.569),
            "R":      (0.786, 0.569),
            "Select": (0.231, 0.099),
            "Start":  (0.304, 0.099),
        },
        "default_map": {
            "A":      0x58, "B":      0x5A,
            "X":      0x53, "Y":      0x41,
            "L":      0x51, "R":      0x57,
            "Start":  0x0D, "Select": 0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "B", _XI_B: "A", _XI_X: "Y", _XI_Y: "X",
            _XI_RB: "L", _XI_RT: "R",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    # WARNING: owner 2026-12-01 ("hook them up based on their controls"): the hotspots are the button centres on assets/images/Wireframes/GAMECUBE_wireframe.png (1536 x 1024). The names are the GameCube's own; the libretro Dolphin core reads L and R as L2 and R2 and Z as R (CONSOLE_BTN_TO_LIBRETRO_OVERRIDES in libretro_core.py). The drawing shows no shoulders, so L, R and Z point at the top bumps. The two sticks are not on the layout, as on the PSX.
    "GAMECUBE": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "X", "Y", "L", "R", "Z", "Start"],
        "left_btns":  ["L", "Up", "Left", "Right", "Down", "Stick"],
        "right_btns": ["R", "Z", "Y", "X", "A", "B", "Start", "C-Stick"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "A", "B", "X", "Y", "L", "R", "Z", "Start"],
        "hotspots": {
            "Up":     (0.358, 0.518),
            "Left":   (0.317, 0.583),
            "Right":  (0.402, 0.583),
            "Down":   (0.358, 0.645),
            "A":      (0.781, 0.347),
            "B":      (0.677, 0.410),
            "X":      (0.879, 0.298),
            "Y":      (0.741, 0.208),
            "Start":  (0.500, 0.319),
            "L":      (0.215, 0.070),
            "R":      (0.814, 0.068),
            "Z":      (0.749, 0.078),
        },
        "sticks": {"Stick": ("left", (0.228, 0.317)), "C-Stick": ("right", (0.652, 0.595))},
        "default_map": {
            "A":      0x58, "B":      0x5A,
            "X":      0x53, "Y":      0x41,
            "L":      0x51, "R":      0x57, "Z": 0x45,
            "Start":  0x0D,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "B", _XI_X: "X", _XI_Y: "Y",
            _XI_LT: "L", _XI_RT: "R", _XI_RB: "Z",
            _XI_START: "Start",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    # WARNING: owner 2026-12-01 ("hook them up based on their controls"): the hotspots are the button centres on assets/images/Wireframes/DREAMCAST_wireframe.png (1536 x 1024). The names are the Dreamcast's own; the Flycast core reads A, B, X and Y on the RetroPad's B, A, Y and X and the L and R triggers as L2 and R2 (CONSOLE_BTN_TO_LIBRETRO_OVERRIDES in libretro_core.py). The analog stick is not on the layout, as on the PSX.
    "DREAMCAST": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "X", "Y", "L", "R", "Start"],
        "left_btns":  ["L", "Up", "Left", "Right", "Down", "Stick"],
        "right_btns": ["R", "Y", "X", "B", "A", "Start"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "A", "B", "X", "Y", "L", "R", "Start"],
        "hotspots": {
            "Up":     (0.292, 0.488),
            "Left":   (0.242, 0.547),
            "Right":  (0.340, 0.547),
            "Down":   (0.292, 0.607),
            "A":      (0.750, 0.498),
            "B":      (0.814, 0.410),
            "X":      (0.686, 0.408),
            "Y":      (0.749, 0.322),
            "Start":  (0.500, 0.674),
            "L":      (0.251, 0.164),
            "R":      (0.758, 0.171),
        },
        "sticks": {"Stick": ("left", (0.239, 0.317))},
        "default_map": {
            "A":      0x58, "B":      0x43,
            "X":      0x5A, "Y":      0x53,
            "L":      0x51, "R":      0x57,
            "Start":  0x0D,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "B", _XI_X: "X", _XI_Y: "Y",
            _XI_LT: "L", _XI_RT: "R",
            _XI_START: "Start",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    # WARNING: owner 2026-12-01 (the Jaguar drawing, "remove those cords and logos"): the hotspots are the button centres on assets/images/Wireframes/JAGUAR_wireframe.png (1536 x 1024). The libretro Virtual Jaguar core reads A and B as the RetroPad's A and B, C as Y, Pause as Select and Option as Start (CONSOLE_BTN_TO_LIBRETRO_OVERRIDES in libretro_core.py). The controller's number pad is not on the drawing and not on the layout.
    "JAGUAR": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "C", "Pause", "Option"],
        "left_btns":  ["Up", "Left", "Right", "Down", "Pause"],
        "right_btns": ["C", "B", "A", "Option"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "A", "B", "C", "Pause", "Option"],
        "hotspots": {
            "Up":     (0.228, 0.327),
            "Left":   (0.179, 0.397),
            "Right":  (0.285, 0.397),
            "Down":   (0.228, 0.471),
            "A":      (0.669, 0.493),
            "B":      (0.732, 0.400),
            "C":      (0.806, 0.322),
            "Pause":  (0.501, 0.481),
            "Option": (0.501, 0.568),
        },
        "default_map": {
            "A":      0x41, "B":      0x53, "C":      0x44,
            "Pause":  0x08, "Option": 0x0D,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_X: "A", _XI_A: "B", _XI_B: "C",
            _XI_BACK: "Pause", _XI_START: "Option",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    # WARNING: owner 2026-12-01 (the 7800 drawing, "remove those cords and logos"): the hotspots are the button centres on assets/images/Wireframes/A7800_wireframe.png (1536 x 1024). The ProSystem core reads its button 1 (the left one, A in the drawing) on the RetroPad's B and button 2 (B) on A (CONSOLE_BTN_TO_LIBRETRO_OVERRIDES in libretro_core.py); Start and Select are the console's Pause and Select switches, which the pad does not have, so they point at the empty panel at the top.
    "A7800": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "Start", "Select"],
        "left_btns":  ["Up", "Left", "Right", "Down", "Select"],
        "right_btns": ["A", "B", "Start"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "A", "B", "Start", "Select"],
        "hotspots": {
            "Up":     (0.199, 0.474),
            "Left":   (0.135, 0.563),
            "Right":  (0.267, 0.563),
            "Down":   (0.199, 0.654),
            "A":      (0.669, 0.643),
            "B":      (0.857, 0.643),
            "Select": None,
            "Start":  None,
        },
        "default_map": {
            "A":      0x5A, "B":      0x58,
            "Start":  0x0D, "Select": 0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "B",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "MENU": {
        "buttons":    ["Up", "Down", "Left", "Right", "Cross", "Circle", "Square", "Triangle", "L1", "L2", "R1", "R2", "Start", "Select"],
        "left_btns":  ["L2", "L1", "Up", "Left", "Right", "Down", "Select"],
        "right_btns": ["R2", "R1", "Triangle", "Circle", "Square", "Cross", "Start"],
        "btn_seq":    ["Up", "Left", "Right", "Down", "Cross", "Circle",
                        "Square", "Triangle", "L1", "R1", "L2", "R2", "Start", "Select"],
        "hotspots": {
            "Up":     (0.283, 0.320),
            "Left":   (0.222, 0.405),
            "Right":  (0.345, 0.405),
            "Down":   (0.283, 0.490),
            "Cross":  (0.720, 0.480),
            "Circle": (0.785, 0.400),
            "Square": (0.660, 0.400),
            "Triangle":(0.720, 0.320),
            "L1":     (0.285, 0.225),
            "L2":     (0.285, 0.188),
            "R1":     (0.716, 0.225),
            "R2":     (0.715, 0.188),
            "Start":  (0.540, 0.408),
            "Select": (0.460, 0.408),
        },
        "default_map": {
            "Cross":  _nav.action_key(_nav.ACCEPT),
            "Circle": _nav.action_key(_nav.BACK),
            "Up":     _nav.action_key(_nav.UP),
            "Down":   _nav.action_key(_nav.DOWN),
            "Left":   _nav.action_key(_nav.LEFT),
            "Right":  _nav.action_key(_nav.RIGHT),
            "Square": 0, "Triangle": 0, "L1": 0, "L2": 0, "R1": 0, "R2": 0,
            "Start":  0, "Select":  0,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "Cross", _XI_B: "Circle", _XI_X: "Square", _XI_Y: "Triangle",
            _XI_LB: "L1", _XI_RB: "R1",
            _XI_LT: "L2", _XI_RT: "R2",
            _XI_START: "Start", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "GG": {
        "buttons":    ["Up", "Down", "Left", "Right", "1", "2", "Start"],
        "left_btns":  ["Up", "Left", "Right", "Down"],
        "right_btns": ["Start", "2", "1"],
        "btn_seq":    ["Up", "Down", "Left", "Right", "1", "2", "Start"],
        "hotspots": {
            "Up":    (0.235, 0.395),
            "Left":  (0.178, 0.465),
            "Right": (0.285, 0.465),
            "Down":  (0.235, 0.545),
            "1":     (0.740, 0.490),
            "2":     (0.790, 0.425),
            "Start": (0.750, 0.325),
        },
        "default_map": {
            "1":      0x5A, "2":      0x58,
            "Start":  0x0D,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "1", _XI_B: "2", _XI_X: "2", _XI_Y: "1",
            _XI_START: "Start",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "NGP": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "Option"],
        "left_btns":  ["Up", "Left", "Right", "Down"],
        "right_btns": ["Option", "B", "A"],
        "btn_seq":    ["Up", "Down", "Left", "Right", "A", "B", "Option"],
        "hotspots": {
            "Up":     (0.139, 0.264),
            "Left":   (0.049, 0.425),
            "Right":  (0.228, 0.425),
            "Down":   (0.139, 0.582),
            "A":      (0.824, 0.499),
            "B":      (0.891, 0.378),
            "Option": (0.885, 0.174),
        },
        "default_map": {
            "A":      0x5A, "B":      0x58,
            "Option": 0x0D,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "B", _XI_X: "B", _XI_Y: "A",
            _XI_START: "Option",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "A2600": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "Reset", "Select"],
        "left_btns":  ["A", "Left", "Down", "Select"],
        "right_btns": ["Up", "Right", "Reset"],
        "btn_seq":    ["Up", "Down", "Left", "Right", "A", "Reset", "Select"],
        "hotspots": {
            "Up":     (0.500, 0.459),
            "Left":   (0.305, 0.552),
            "Right":  (0.696, 0.552),
            "Down":   (0.500, 0.644),
            "A":      (0.186, 0.512),
            "Reset":  None,
            "Select": None,
        },
        "default_map": {
            "A":      0x5A, "Reset":  0x0D, "Select": 0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "A", _XI_START: "Reset", _XI_BACK: "Select",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "NGPC": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "Option"],
        "left_btns":  ["Up", "Left", "Right", "Down"],
        "right_btns": ["Option", "B", "A"],
        "btn_seq":    ["Up", "Down", "Left", "Right", "A", "B", "Option"],
        "hotspots": {
            "Up":     (0.139, 0.264),
            "Left":   (0.049, 0.425),
            "Right":  (0.228, 0.425),
            "Down":   (0.139, 0.582),
            "A":      (0.824, 0.499),
            "B":      (0.891, 0.378),
            "Option": (0.885, 0.174),
        },
        "default_map": {
            "A":      0x5A, "B":      0x58,
            "Option": 0x0D,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "B", _XI_X: "B", _XI_Y: "A",
            _XI_START: "Option",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "32X": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "C", "X", "Y", "Z", "Start"],
        "left_btns":  ["Up", "Left", "Right", "Down", "Start"],
        "right_btns": ["X", "Y", "Z", "A", "B", "C",],
        "btn_seq":    ["Up", "Left", "Right", "Down", "Start", "A", "B", "C", "X", "Y", "Z"],
        "hotspots": {
            "Up":     (0.249, 0.335),
            "Left":   (0.150, 0.475),
            "Right":  (0.348, 0.475),
            "Down":   (0.249, 0.625),
            "A":      (0.697, 0.666),
            "B":      (0.772, 0.607),
            "C":      (0.854, 0.555),
            "X":      (0.635, 0.477),
            "Y":      (0.725, 0.418),
            "Z":      (0.809, 0.363),
            "Start":  (0.501, 0.525),
        },
        "default_map": {
            "A":      0x41, "B":      0x53, "C":      0x45,
            "X":      0x44, "Y":      0x51, "Z":      0x57,
            "Start":  0x0D, "Mode":   0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "B", _XI_X: "C", _XI_Y: "X",
            _XI_LB: "Y", _XI_RB: "Z",
            _XI_START: "Start", _XI_BACK: "Mode",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },

    "MASTERSYSTEM": {
        "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "C", "X", "Y", "Z", "Start"],
        "left_btns":  ["Up", "Left", "Right", "Down", "Start"],
        "right_btns": ["X", "Y", "Z", "A", "B", "C",],
        "btn_seq":    ["Up", "Left", "Right", "Down", "Start", "A", "B", "C", "X", "Y", "Z"],
        "hotspots": {
            "Up":     (0.249, 0.335),
            "Left":   (0.150, 0.475),
            "Right":  (0.348, 0.475),
            "Down":   (0.249, 0.625),
            "A":      (0.697, 0.666),
            "B":      (0.772, 0.607),
            "C":      (0.854, 0.555),
            "X":      (0.635, 0.477),
            "Y":      (0.725, 0.418),
            "Z":      (0.809, 0.363),
            "Start":  (0.501, 0.525),
        },
        "default_map": {
            "A":      0x41, "B":      0x53, "C":      0x45,
            "X":      0x44, "Y":      0x51, "Z":      0x57,
            "Start":  0x0D, "Mode":   0x08,
            "Up":     0x26, "Down":   0x28,
            "Left":   0x25, "Right":  0x27,
            "stick_as_dpad": False,
        },
        "xinput_map": {
            _XI_A: "A", _XI_B: "B", _XI_X: "C", _XI_Y: "X",
            _XI_LB: "Y", _XI_RB: "Z",
            _XI_START: "Start", _XI_BACK: "Mode",
            _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
        },
    },
}

CONSOLE_BUTTON_DEFS["DVD"] = {
    "buttons":    [],
    "left_btns":  [],
    "right_btns": [],
    "btn_seq":    [],
    "hotspots":   {},
    "default_map": {"stick_as_dpad": False},
    "xinput_map":  {},
}
# WARNING: the CD player runs no core either; it shares the DVD player's keys (owner 2026-12-09: "the dvd player will handle both").
CONSOLE_BUTTON_DEFS["CD"] = CONSOLE_BUTTON_DEFS["DVD"]


# WARNING: owner 2026-11-28: the consoles added from the README's console list (P1) borrow the controller layout and wireframe picture of the console whose pad is most like theirs, until each gets its own; a borrowed layout's hotspots belong to that console's wireframe, so the two always come from the same console.
CONSOLE_LAYOUT_FROM = {
    "NGPC": "NGP", "32X": "GENESIS",
    "SEGACD": "GENESIS", "PS2": "PSX",
}

# WARNING: owner 2026-12-04 ("fix all controllers to work as they should, with the buttons they should", and a Saturn pad drawing): the Saturn has its own pad and picture (assets/images/Wireframes/SATURN_wireframe.png, 1536 x 1024, the dots are the button centres on it); its L and R shoulders were missing while it borrowed the Genesis pad. Beetle Saturn reads A, B, X, Y, L and R on the RetroPad's B, A, Y, X, L2 and R2 (CONSOLE_BTN_TO_LIBRETRO_OVERRIDES).
CONSOLE_BUTTON_DEFS["SATURN"] = {
    "buttons":    ["Up", "Down", "Left", "Right", "A", "B", "C", "X", "Y", "Z", "L", "R", "Start"],
    "left_btns":  ["L", "Up", "Left", "Right", "Down", "Start"],
    "right_btns": ["R", "X", "Y", "Z", "A", "B", "C"],
    "btn_seq":    ["Up", "Left", "Right", "Down", "Start", "A", "B", "C", "X", "Y", "Z", "L", "R"],
    "hotspots": {
        "Up":     (0.241, 0.400),
        "Left":   (0.174, 0.488),
        "Right":  (0.306, 0.488),
        "Down":   (0.241, 0.576),
        "A":      (0.706, 0.640),
        "B":      (0.785, 0.537),
        "C":      (0.885, 0.479),
        "X":      (0.664, 0.493),
        "Y":      (0.738, 0.391),
        "Z":      (0.828, 0.334),
        "L":      (0.260, 0.098),
        "R":      (0.749, 0.098),
        "Start":  (0.499, 0.549),
    },
    "default_map": {
        "A":      0x41, "B":      0x53, "C":      0x45,
        "X":      0x44, "Y":      0x51, "Z":      0x57,
        "L":      0x46, "R":      0x47,
        "Start":  0x0D,
        "Up":     0x26, "Down":   0x28,
        "Left":   0x25, "Right":  0x27,
        "stick_as_dpad": False,
    },
    "xinput_map": {
        _XI_A: "A", _XI_B: "B", _XI_X: "C", _XI_Y: "X",
        _XI_LB: "Y", _XI_RB: "Z",
        _XI_LT: "L", _XI_RT: "R",
        _XI_START: "Start",
        _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
    },
}

# WARNING: owner 2026-12-04 ("master system shares one and if it shouldnt, let me know", then a Master System pad drawing): the Master System pad has a D-pad and buttons 1 and 2 only, on its own picture (assets/images/Wireframes/MASTERSYSTEM_wireframe.png, 1516 x 572, logo and cord taken out and cropped to the pad, the 1 and 2 labels kept); Pause is on the console, so it has no dot. Genesis Plus GX reads 1, 2 and Pause on the RetroPad's B, A and Start.
CONSOLE_BUTTON_DEFS["MASTERSYSTEM"] = {
    "buttons":    ["Up", "Down", "Left", "Right", "1", "2", "Pause"],
    "left_btns":  ["Up", "Left", "Right", "Down", "Pause"],
    "right_btns": ["1", "2"],
    "btn_seq":    ["Up", "Left", "Right", "Down", "1", "2", "Pause"],
    "hotspots": {
        "Up":     (0.210, 0.289),
        "Left":   (0.125, 0.486),
        "Right":  (0.293, 0.486),
        "Down":   (0.210, 0.681),
        "1":      (0.726, 0.620),
        "2":      (0.871, 0.620),
        "Pause":  None,
    },
    "default_map": {
        "1":      0x5A, "2":      0x58, "Pause":  0x0D,
        "Up":     0x26, "Down":   0x28,
        "Left":   0x25, "Right":  0x27,
        "stick_as_dpad": False,
    },
    "xinput_map": {
        _XI_A: "1", _XI_B: "2",
        _XI_START: "Pause",
        _XI_UP: "Up", _XI_DOWN: "Down", _XI_LEFT: "Left", _XI_RIGHT: "Right",
    },
}
for _console, _source in CONSOLE_LAYOUT_FROM.items():
    if _console not in CONSOLE_BUTTON_DEFS:
        CONSOLE_BUTTON_DEFS[_console] = copy.deepcopy(CONSOLE_BUTTON_DEFS[_source])

# WARNING: owner 2026-12-03 ("fix the other game consoles that need it. sticks, ..."): the consoles whose cores read both sticks as analog sticks (read from their source: Dolphin's main stick and C-stick, Flycast's stick, PPSSPP's stick, the PS2's two sticks); the N64 keeps its own one-stick rule.
GAME_ANALOG_STICK_CONSOLES = ("PS2", "PSX", "GAMECUBE", "DREAMCAST", "PSP")


def console_has_stick_switch(console):
    """True when the console's mapping page shows L-STICK AS D-PAD: not for a console whose stick goes to the core as a stick (STICK_SWITCH_LESS_CONSOLES)."""
    return console not in STICK_SWITCH_LESS_CONSOLES and console not in DISC_CONSOLES


# WARNING: owner 2026-12-04 ("obviously remove the turn on joystick toggle from ps2 bc its always on and does its own thing"): these consoles' sticks go to the core as sticks (GAME_ANALOG_STICK_CONSOLES, the N64's own rule), so L-STICK AS D-PAD only made the left stick press the D-pad too; the switch is not shown and a saved one is not used. The PSX keeps it: its games from before the DualShock read only the D-pad.
STICK_SWITCH_LESS_CONSOLES = ("N64", "PS2", "GAMECUBE", "DREAMCAST", "PSP")


def _get_console_def(console):
    """Return the button-def dict for *console*, falling back to GBA."""
    return CONSOLE_BUTTON_DEFS.get(console, CONSOLE_BUTTON_DEFS["GBA"])

DEFAULT_GBA_MAPPING = CONSOLE_BUTTON_DEFS["GBA"]["default_map"]

XINPUT_TO_GBA_BTN = CONSOLE_BUTTON_DEFS["GBA"]["xinput_map"]

GBA_BTN_HOTSPOTS = CONSOLE_BUTTON_DEFS["GBA"]["hotspots"]


_NAV_MAP = {
    _XI_UP:    _nav.action_key(_nav.UP),
    _XI_DOWN:  _nav.action_key(_nav.DOWN),
    _XI_LEFT:  _nav.action_key(_nav.LEFT),
    _XI_RIGHT: _nav.action_key(_nav.RIGHT),
    _XI_A:     _nav.action_key(_nav.ACCEPT),
    _XI_B:     _nav.action_key(_nav.BACK),
}

_MENU_NAV_ACTIONS = [
    ("Up",     _XI_UP,    _nav.UP),
    ("Down",   _XI_DOWN,  _nav.DOWN),
    ("Left",   _XI_LEFT,  _nav.LEFT),
    ("Right",  _XI_RIGHT, _nav.RIGHT),
    ("Cross",  _XI_A,     _nav.ACCEPT),
    ("Circle", _XI_B,     _nav.BACK),
    ("Start",  _XI_START, _nav.ACCEPT),
    ("Select", _XI_BACK,  _nav.BACK),
]


def apply_menu_nav_mapping(bit_by_button):
    _NAV_MAP.clear()
    for btn_name, default_bit, action in _MENU_NAV_ACTIONS:
        bit = bit_by_button.get(btn_name, default_bit)
        _NAV_MAP[bit] = _nav.action_key(action)


# ============================================================================
# SECTION: Controller menu navigation state
# ============================================================================

# WARNING: owner 2026-12-28 ("i dont want shared buttons depending on if a video is playing. bc it causes issues when it cant tell if a video is up"): in the DVD player each controller button does one thing, menu or movie: the D-pad and stick only move, A picks, B goes back, X plays and pauses, L1 rewinds, R1 goes forward, Y is the disc's main menu, and Start and Select together ask to quit (each alone does nothing).
DVD_PAD_DEFAULTS = {_nav.DVD_PLAY_PAUSE: _XI_X, _nav.DVD_REWIND: _XI_LB, _nav.DVD_FAST_FORWARD: _XI_RB, _nav.DVD_RETURN_MENU: _XI_Y}
_DVD_PAD_QUIT = _XI_START | _XI_BACK
# WARNING: the names on the controls page (L1, R1), not the short ones of the games' mapping page.
_DVD_PAD_NAMES = {_XI_LB: "L1", _XI_RB: "R1", _XI_LT: "L2", _XI_RT: "R2", _XI_LS: "L3", _XI_RS: "R3"}
_dvd_pad_bindings = dict(DVD_PAD_DEFAULTS)


def dvd_pad_button_name(bit):
    return _DVD_PAD_NAMES.get(bit) or _XI_LABELS.get(bit, "---")


def set_dvd_pad_bindings(stored):
    """Takes the person's own buttons for the DVD player's four actions from the settings; an action without one keeps its default."""
    for action, default in DVD_PAD_DEFAULTS.items():
        bit = (stored or {}).get(action, default)
        _dvd_pad_bindings[action] = bit if isinstance(bit, int) and bit > 0 else default


def _dvd_pad_menu_keys():
    """The buttons that move, pick and go back in the DVD player, as the person mapped them for the menus: button -> key."""
    pad = {bit: key for bit, key in _NAV_MAP.items() if not bit & _DVD_PAD_QUIT}
    for bit, action in ((_XI_A, _nav.ACCEPT), (_XI_B, _nav.BACK)):
        if _nav.action_key(action) not in pad.values():
            pad[bit] = _nav.action_key(action)
    return pad


def dvd_pad_map():
    """The controller buttons of the DVD player: button -> key."""
    pad = {bit: _nav.dvd_canonical(action) for action, bit in _dvd_pad_bindings.items()}
    pad.update(_dvd_pad_menu_keys())
    return pad


def dvd_pad_button_taken(bit):
    """True for a button the DVD player already uses to move, pick, go back or quit, so it cannot be given another job."""
    return bool(bit & (_DVD_PAD_QUIT | _XI_UP | _XI_DOWN | _XI_LEFT | _XI_RIGHT)) or bit in _dvd_pad_menu_keys()


def dvd_pad_new_press(held):
    """For the DVD button map: the one button that went down since the last call, or 0, and what is held now; a button already down when the mapping starts (held None) does not count."""
    gp = _menu_nav_gpstate()
    now = _pad_pressed_bits(gp) if gp is not None else 0
    fresh = 0 if held is None else now & ~held
    return fresh & -fresh, now


_xi_nav_state = {
    "ch03_active":   False,
    "game_running":  False,
    "browse_mode":   False,
    "dvd_active":    False,
    "dvd_in_menu":   False,
    "dvd_left_held":  False,
    "dvd_right_held": False,
    "running":       True,
}

# ============================================================================
# SECTION: Menu-nav wake signal & sync
# ============================================================================
_xi_nav_wake = threading.Event()

_XI_NAV_POLL_HZ = _gov.XI_NAV_POLL_HZ
_XI_NAV_NO_PAD_INTERVAL = _gov.XI_NAV_NO_PAD_INTERVAL_SECONDS
_XI_NAV_MISSES_BEFORE_SLOW = _gov.XI_NAV_MISSES_BEFORE_SLOW


def _xi_nav_is_active():
    return bool(_xi_nav_state["ch03_active"]) and not _xi_nav_state["game_running"]


def xi_nav_sync(ch03_active, game_running, browse_mode, dvd_active, dvd_in_menu):
    was_active = _xi_nav_is_active()
    _xi_nav_state["ch03_active"]  = bool(ch03_active)
    _xi_nav_state["game_running"] = bool(game_running)
    _xi_nav_state["browse_mode"]  = bool(browse_mode)
    _xi_nav_state["dvd_active"]   = bool(dvd_active)
    _xi_nav_state["dvd_in_menu"]  = bool(dvd_in_menu)
    if _xi_nav_is_active() != was_active:
        _xi_nav_wake.set()


# ============================================================================
# SECTION: Menu-nav gamepad worker
# ============================================================================


def _xi_nav_worker():
    POLL_HZ    = _XI_NAV_POLL_HZ
    _pad_rule  = _nav.HOLD_RULES["gamepad"]

    prev_bits   = 0
    hold_since  = {}
    last_repeat = {}
    held_key    = {}
    stick_dpad_latch = {}

    def _post(key):
        try:
            pygame.event.post(pygame.event.Event(
                pygame.KEYDOWN,
                key=key, mod=0, scancode=0, unicode="", synthetic=True, controller=True
            ))
        except Exception as e:
            log.warning("Failed to post synthetic KEYDOWN for ch03 nav key %s: %s", key, e)

    def _post_up(key):
        try:
            pygame.event.post(pygame.event.Event(
                pygame.KEYUP,
                key=key, mod=0, scancode=0, unicode="", synthetic=True, controller=True
            ))
        except Exception as e:
            log.warning("Failed to post synthetic KEYUP for ch03 nav key %s: %s", key, e)

    def _release_held(bits_to_release):
        for _bit in list(held_key.keys()):
            if bits_to_release & _bit:
                _post_up(held_key.pop(_bit))

    just_resumed = True

    no_pad_streak = 0

    while _xi_nav_state["running"]:
        # WARNING: release every key this worker holds before resetting, or a synthetic key is stranded when ch03 nav ends or a game starts.
        if not _xi_nav_is_active():
            _release_held(prev_bits)
            prev_bits = 0
            hold_since.clear()
            last_repeat.clear()
            _xi_nav_state["dvd_left_held"]  = False
            _xi_nav_state["dvd_right_held"] = False
            just_resumed = True
            no_pad_streak = 0
            _xi_nav_wake.clear()
            # WARNING: re-check after clear() or a wake-up set between the check and the clear is lost
            if not _xi_nav_is_active():
                _xi_nav_wake.wait()
            continue

        buttons = 0
        gp = _menu_nav_gpstate()
        if gp is not None:
            DEAD = stick_axis_threshold_raw(menu_nav_stick_player())
            buttons = _pad_pressed_bits(gp)
            if not stick_test_open():
                up, down, left, right = _stick_to_dpad_hysteresis(gp.sLX, gp.sLY, DEAD, stick_dpad_latch)
                if up:    buttons |= _XI_UP
                if down:  buttons |= _XI_DOWN
                if left:  buttons |= _XI_LEFT
                if right: buttons |= _XI_RIGHT

        now = time.monotonic()

        nav_mask = (_XI_UP | _XI_DOWN | _XI_LEFT | _XI_RIGHT |
                    _XI_A | _XI_B | _XI_START | _XI_BACK)
        dvd_active = bool(_xi_nav_state.get("dvd_active", False))
        active_map = dvd_pad_map() if dvd_active else _NAV_MAP
        for _mapped_bit in active_map:
            nav_mask |= _mapped_bit
        nav_bits = buttons & nav_mask

        _xi_nav_state["dvd_left_held"]  = dvd_active and bool(nav_bits & _dvd_pad_bindings[_nav.DVD_REWIND])
        _xi_nav_state["dvd_right_held"] = dvd_active and bool(nav_bits & _dvd_pad_bindings[_nav.DVD_FAST_FORWARD])

        if just_resumed:
            prev_bits = nav_bits
            just_resumed = False

        _release_held(prev_bits & ~nav_bits)

        just_pressed = nav_bits & ~prev_bits
        if dvd_active and just_pressed & _DVD_PAD_QUIT and nav_bits & _DVD_PAD_QUIT == _DVD_PAD_QUIT:
            _post(_nav.action_key(_nav.BACK))
            _post_up(_nav.action_key(_nav.BACK))
        for bit, key in active_map.items():
            if just_pressed & bit:
                if _nav.is_back(key) and _xi_nav_state.get("browse_mode", False):
                    hold_since.pop(bit, None)
                    last_repeat.pop(bit, None)
                    continue
                _post(key)
                held_key[bit]    = key
                hold_since[bit]  = now
                last_repeat[bit] = now

        if _xi_nav_state.get("dvd_active", False):
            hold_since.clear()
            last_repeat.clear()
        else:
            for bit, key in active_map.items():
                if nav_bits & bit and not (just_pressed & bit):
                    # WARNING: never repeat the back key, and skip it entirely in browse_mode.
                    if _nav.is_back(key):
                        continue
                    since = hold_since.get(bit, now)
                    last  = last_repeat.get(bit, now)
                    if _nav.hold_due(_pad_rule, (now - since) * 1000.0, (now - last) * 1000.0):
                        _post(key)
                        last_repeat[bit] = now
                elif not (nav_bits & bit):
                    hold_since.pop(bit, None)
                    last_repeat.pop(bit, None)

        prev_bits = nav_bits

        if gp is None:
            no_pad_streak += 1
        else:
            no_pad_streak = 0
        if no_pad_streak >= _XI_NAV_MISSES_BEFORE_SLOW:
            _xi_nav_wake.clear()
            _xi_nav_wake.wait(_XI_NAV_NO_PAD_INTERVAL)
        else:
            time.sleep(1.0 / POLL_HZ)


if _WIN:
    threading.Thread(target=_xi_nav_worker, daemon=True, name="XiNavWorker").start()


# ============================================================================
# SECTION: Emulator config path
# ============================================================================


def resolve_emulator_config_path():
    """Return the path to emulator_config.json under <root>/logs/controllers/."""
    root_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
    controllers_dir = os.path.join(root_dir, "logs", "controllers")
    new_path = os.path.join(controllers_dir, "emulator_config.json")
    try:
        os.makedirs(controllers_dir, exist_ok=True)
    except Exception as e:
        log.warning("[CONFIG] Could not create logs/controllers/ folder (%s) -- "
                     "emulator_config.json will fail to save: %s", controllers_dir, e)
        return new_path
    if not os.path.exists(new_path):
        old_path = os.path.join(root_dir, "emulator_config.json")
        if os.path.exists(old_path):
            try:
                shutil.move(old_path, new_path)
                log.info("[CONFIG] Migrated emulator_config.json from %s to %s", old_path, new_path)
            except Exception as e:
                log.warning("[CONFIG] Could not migrate emulator_config.json from %s to %s: %s",
                             old_path, new_path, e)
    return new_path


def read_emulator_config_file(path):
    """The parsed emulator_config.json; when the file is empty or cut short (a power loss in the middle of a write), the last good copy beside it (.bak) is read instead; raises when neither can be read."""
    try:
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        if isinstance(data, dict):
            return data
        raise ValueError("emulator_config.json is not a settings object")
    except Exception as first_error:
        bak = path + ".bak"
        if os.path.exists(bak):
            with open(bak, "r", encoding="utf-8") as fp:
                data = json.load(fp)
            if isinstance(data, dict):
                log.warning("[CONFIG] emulator_config.json could not be read (%s); using the last good copy %s", first_error, bak)
                return data
        raise


def write_emulator_config_file(path, data):
    """Writes emulator_config.json all at once (temp file, flush to disk, rename) and keeps the previous good file as .bak, so a power loss or crash can never leave it empty or cut short."""
    # WARNING: this file holds every console's controller remap and core path; writing it in place (open(path, "w") then dump) left it empty after a hard shutdown and lost all of them (owner 2026-11-08).
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, indent=2)
        fp.flush()
        os.fsync(fp.fileno())
    try:
        if os.path.exists(path) and os.path.getsize(path) > 2:
            shutil.copy2(path, path + ".bak")
    except Exception as bak_error:
        log.warning("[CONFIG] could not keep a backup of %s: %s", path, bak_error)
    os.replace(tmp, path)


# ============================================================================
# SECTION: External game deck
# ============================================================================


_disc_folder_seen = {}


def _is_disc_folder(path):
    """True when a folder row of the DVD or CD picker is a disc: an optical drive's root or a DVD backup folder (it holds VIDEO_TS); kept per path, so a row drawn every frame looks once."""
    key = str(path or "")
    if key in _disc_folder_seen:
        return _disc_folder_seen[key]
    try:
        found = bool(key) and (is_optical_drive_root(key) or dvd_backup_folder_root(key) is not None)
    except (OSError, ValueError) as _disc_folder_error:
        log.info("[DISC] could not tell whether %s is a disc, it has the folder picture: %s", key, _disc_folder_error)
        found = False
    if len(_disc_folder_seen) > 4096:
        _disc_folder_seen.clear()
    _disc_folder_seen[key] = found
    return found


class ExternalGameDeck:

    # ========================================================================
    # SECTION: State & setup
    # ========================================================================

    # WARNING: the columns the ROM grid last drew (its moves follow them)
    _rom_grid_columns = int(_gov.GAME_GRID_COLUMNS)

    def _shape_records(self):
        """(console -> the width-to-height of each cover loaded this visit, console -> the shape the grid lays them out at this visit), made on first use."""
        return self.__dict__.setdefault("_cover_shapes", {}), self.__dict__.setdefault("_cover_shape_kept", {})

    def __init__(self, vlc_engine=None):
        self.base_dir = os.path.dirname(resolve_main_dir())
        self.cores_dir = os.path.join(self.base_dir, "assets", "cores")
        self.roms_dir = os.path.join(self.base_dir, "assets", "roms")
        self.logos_dir = os.path.join(self.base_dir, "assets", "images", "logos")
        _made = ensure_console_folders(self.base_dir)
        if _made:
            log.info("[GAMES] made %d missing console folder(s): %s", len(_made), ", ".join(_made))
        self.config_path = resolve_emulator_config_path()
        self.last_gameplay_input_ticks = 0

        self.mode = "BROWSE"
        self.consoles = []
        self.console_index = 0
        self.roms = []
        self.rom_index = 0
        self.rom_scroll = 0
        self.status_msg = ""

        self.romlist_focus     = "list"
        self.romlist_arrow_sel = "up"

        self._console_arrow_flash_dir   = None
        self._console_arrow_flash_until = 0
        self._CONSOLE_ARROW_FLASH_MS    = _gov.GAME_CONSOLE_ARROW_FLASH_MS

        self._scan_lock          = threading.Lock()
        self._scan_thread        = None
        self._scan_request_id    = 0
        self._scan_pending       = False
        self._scan_started_ticks = 0
        self._scan_timeout_ms    = 6000

        self._scan_is_background   = False
        self._pending_scan_is_background = False
        self._last_live_rescan_ticks = 0
        self._scan_result        = None

        self._romlist_error_msg   = ""
        self._romlist_error_until = 0
        self._drive_launch_failed = {}
        self._scan_revalidating   = False
        self._scan_path           = ""
        self._console_read_ahead_at = -1_000_000
        self._console_warm_done   = set()

        self._rom_hold = _nav.HoldState()

        self._pause_reasons = set()
        self.active_console = None
        self.current_browse_dir = ""

        self.ready_flag = False
        self.ui_color = _gov.DEFAULT_THEME["ui"]
        # WARNING: CONSOLE MENU STYLE: the console page
        self.scroll_style = "carousel"
        self.show_rom_images = False
        self._cover_cache = {}
        self.list_text_color = _gov.COLOR_TEXT_WHITE
        self.emulator_loading  = False
        self.emulator_load_pct = 0
        self.emulator_load_msg = ""


        self._logo_cache = {}
        self._logo_raw_cache = {}
        self._header_logo_raw_cache = {}
        self._boxed_logo_cache = {}
        self._font_big = None
        self._font_mid = None
        self._font_small = None

        self.vlc_engine = vlc_engine
        self.dvd_gain_lookup = None

        self.dvd_last_dir = ""
        self.dvd_file_path = ""
        self.dvd_splash_playing = False
        self.dvd_splash_done = False
        self.dvd_splash_enabled = False
        self.dvd_splash_path = ""
        self._dvd_custom_splash_surf = None
        self._dvd_custom_splash_surf_path = None
        self._dvd_splash_is_video = False
        self._dvd_splash_video_last_frame = None
        self.console_splash_enabled = {}
        self.console_splash_path    = {}
        self.active_bios            = {}
        self._console_splash_surf_cache = {}
        self.menu_bg_path = ""
        self._menu_bg_surf_cache = None
        self._console_splash_is_video = False
        self._console_splash_start_time = 0
        self._console_splash_video_last_frame = None
        self.dvd_playback_active = False
        self.dvd_paused = False
        self.dvd_resume_pending = False
        self.dvd_paused_frame = None
        self.dvd_awaiting_resume = False
        self.dvd_captions = False
        self.dvd_captions_enabled = False
        self.dvd_resume_enabled = False
        self.dvd_beginning_credits = False
        self._dvd_from_beginning = False
        self.dvd_resume_positions = {}
        self._dvd_resume_seek_seconds = 0
        self._dvd_captions_auto_pending = False
        self._dvd_captions_auto_done = True
        self._dvd_captions_auto_deadline = 0
        self._dvd_captions_auto_next_try = 0
        self._dvd_captions_asr_state = "idle"
        self._dvd_captions_asr_srt_path = None
        self._dvd_cap_flow = None
        self._dvd_cap_suppress = None
        self.dvd_exit_confirm = False
        self.dvd_exit_selection = "No"
        self.dvd_exit_confirm_shown_at = 0
        self.dvd_return_menu_confirm = False
        self.dvd_return_menu_selection = "No"
        self.dvd_return_menu_confirm_shown_at = 0
        self.dvd_osd_msg = ""
        self.dvd_osd_until = 0
        # WARNING: owner 2026-12-09: the CD player (backed-up CDs and real CDs); it shares the DVD player's Quit prompt (dvd_exit_confirm) and keys, and keeps its own songs and sound (cd_player.CdPlayer).
        self.cd_playback_active = False
        self.cd_backgrounded = False
        self.cd_player = None
        self.cd_order = None
        self.cd_source = ""
        self.cd_paused = False
        self.cd_screen = _cd_audio.SCREEN_COVER
        self.cd_song_end = _cd_audio.SONG_END_NEXT
        self.cd_shuffle = False
        self.cd_title = _cd_audio.TITLE_ALL
        self.cd_title_text = ""
        self._cd_title_until = 0
        self._cd_disc = {}
        self.cd_last_dir = ""
        self.disc_cover = {"DVD": {"on": False, "folder": ""}, "CD": {"on": False, "folder": ""}}
        self._cd_cover_surface = None
        self._cd_cover_key = None
        self._cd_song_started_at = 0
        self._cd_failed_in_a_row = 0
        self._cd_saver = None

        self.dvd_is_disc_image = False
        self.dvd_in_menu = False
        self._dvd_menu_flip_since = 0
        self._dvd_menu_flip_candidate = None
        self._dvd_end_state_since = None
        self._dvd_menu_manual_override = False
        self._forget_dvd_disc()
        self._dvd_iso_watchdog_armed = False
        self._dvd_iso_watchdog_deadline = 0
        self._dvd_iso_watchdog_armed_at = 0


        self.dvd_iso_backgrounded = False

        self.game_exit_confirm = False
        self.game_exit_selection = "No"
        self._game_exit_prev_buttons = frozenset()
        self._game_exit_toggle_held = False
        self._exit_key_event_at = -1
        self.game_exit_confirm_shown_at = 0
        self._prev_overlay_open = False
        self._auto_save_core_id = None
        self._auto_save_next = 0.0
        self._auto_save_interval = 0.0
        self._auto_save_write_failed_flag = False
        self._libretro_suppress_start_select = False

        self._active_mapping_console = "GBA"
        self.ctrl_mapping = self._load_controller_mapping("GBA")
        self.ctrl_mapping_active_btn = None
        self._wf_surface_cache = {}
        self._wf_tinted_cache  = {}
        self._wf_tint_color_cache = {}
        self._seq_remap_active = False
        self._ctrl_labels = {}
        self._last_xinput_btns = 0
        self._mapping_close_requested = False
        self._ctrl_map_cursor = 0

        self._active_mapping_player = 1
        self._ctrl_map_player_sel = 1
        self._mapping_player_by_console = {}
        self._ctrl_map_on_pick = False
        self._pick_flow_pending_player = None
        self._pick_layout_popup_player = None
        self._gameplay_ctrl_mapping_cache = {}
        self._ctrl_test_lit = set()
        self._ctrl_test_lit_joy = set()

        self.console_rom_dir = {}
        self.console_roms_manual = {}

        self.emulator_config = self._load_emulator_config()
        self._refresh_consoles()

        self._libretro_core           = None
        self._libretro_console        = ""
        self._libretro_run_accum_s    = 0.0
        self._libretro_last_run_wall  = None
        self._prev_libretro_console   = ""

        self._libretro_rom_path       = ""
        self._libretro_loading        = False
        self._libretro_load_start     = 0
        self._libretro_load_min_ms    = 2500
        self._libretro_launch_pending_timeout_ms = 20000
        self._libretro_first_frame_giveup_ms = 20000
        self._libretro_load_tau_ms = 1200
        self._libretro_100_reached_at = None

        self._libretro_launch_lock       = threading.Lock()
        self._libretro_launch_pending    = False
        self._libretro_launch_result     = None
        self._libretro_launch_request_id = 0
        self._libretro_launch_thread     = None
        self._libretro_auto_save      = False
        self._libretro_auto_load      = False
        self._libretro_active_profile = 1
        self._libretro_border_enabled       = False
        self._libretro_border_style         = 1
        self._libretro_border_path          = None
        self._libretro_border_surf          = None
        self._libretro_border_rect_frac     = None
        self._libretro_border_src_key       = None
        self._border_rect_cache             = {}
        self._border_blit_cache             = None
        self._libretro_xinput_map     = {}
        self._libretro_hotkey_cooldown = 0
        self._libretro_osd_msg        = ""
        self._libretro_osd_until      = 0
        self._libretro_prev_connected_players = set()
        self._libretro_disconnect_pause  = False
        self._libretro_disconnect_player = None
        self._libretro_multitap_auto_engaged = False
        self._libretro_multitap_pending = False
        job_manager.start("PreloadLogosAsync", self._preload_logos_async, lane="boot")

    # ========================================================================
    # SECTION: Config, console folders & profile sync
    # ========================================================================

    def _load_emulator_config(self):
        try:
            if os.path.exists(self.config_path):
                return read_emulator_config_file(self.config_path)
        except Exception as e:
            log.warning("Failed to load emulator_config.json, using defaults: %s", e)
        return {}

    def _get_console_rom_dir(self, console):
        override = self.console_rom_dir.get(console, "")
        if override and os.path.isdir(override):
            return override
        return os.path.join(self.roms_dir, console)

    def _console_bezel_dir(self, console):
        if console in BORDER_CONSOLES_HOME:
            return os.path.join(self.base_dir, "assets", "images", "bezel")
        rom_dir = self._get_console_rom_dir(console)
        bezel_dir = os.path.join(rom_dir, "bezel")
        if not os.path.isdir(bezel_dir):
            bezel_dir = os.path.join(rom_dir, "border")
        return bezel_dir

    def console_bezel_style_count(self, console):
        """Return how many border image styles this console's own frame has (see BORDER_CONSOLES)."""
        if console not in BORDER_CONSOLES_HOME:
            return 1
        return max(1, len(_discover_border_style_files(self._console_bezel_dir(console))))

    def _refresh_consoles(self, consoles_enabled=None):
        if consoles_enabled is None:
            consoles_enabled = {}
        found = []
        for c in games_list_consoles():
            if c == "MENU":
                continue
            default_on = console_on_by_default(c)
            if not consoles_enabled.get(c, default_on):
                continue
            if c in DISC_CONSOLES:
                found.append(c)
                continue
            emu_folder = os.path.join(self.cores_dir, c)
            rom_folder = self._get_console_rom_dir(c)
            if (os.path.isdir(emu_folder)
                    or resolve_active_core_path(c, self.emulator_config.get(c), self.cores_dir)
                    or os.path.isdir(rom_folder)
                    or bool(self.console_roms_manual.get(c))):
                found.append(c)
        self.consoles = found if found else ["DVD"]
        if self.console_index >= len(self.consoles):
            self.console_index = 0

    def _preload_logos_async(self):
        for console in CONSOLE_ORDER:
            path = os.path.join(self.logos_dir, f"{console}.png")
            if os.path.exists(path):
                try:
                    self._logo_raw_cache[console] = pygame.image.load(path).convert_alpha()
                except Exception as _swallowed_error:
                    _log_swallowed("ExternalGameDeck._preload_logos_async: self._logo_raw_cache[console] = pygame.image.load(path).convert_alp...", _swallowed_error)
                    self._logo_raw_cache[console] = None
            else:
                self._logo_raw_cache[console] = None

    def sync_profile_from_db(self, console, db_config):
        all_profiles = db_config.get("console_profiles", {})
        con_data     = all_profiles.get(console, {})
        active       = int(con_data.get("active", 1))
        profiles     = con_data.get("profiles", {})
        prof_cfg     = profiles.get(active, profiles.get(str(active), {}))
        self._libretro_active_profile = active
        self._libretro_auto_save      = bool(prof_cfg.get("auto_save", False))
        self._libretro_auto_load      = bool(prof_cfg.get("auto_load", False))
        if border_available_for_console(console):
            self._libretro_border_enabled = bool(
                prof_cfg.get("border_enabled", prof_cfg.get("gb_border", False)))
            try:
                self._libretro_border_style = int(prof_cfg.get("border_style", 1))
            except (TypeError, ValueError) as _swallowed_error:
                _log_swallowed("ExternalGameDeck.sync_profile_from_db: self._libretro_border_style = int(prof_cfg.get('border_style', 1))", _swallowed_error)
                self._libretro_border_style = 1
        else:
            self._libretro_border_enabled = False
            self._libretro_border_style = 1
        self._libretro_border_surf      = None
        self._libretro_border_rect_frac = None
        self._libretro_border_src_key   = None
        self._border_blit_cache         = None
        self._libretro_multitap_enabled = (bool(db_config.get("multitap_enabled_global", False))
                                            if console in MULTITAP_CONSOLES else None)
        self._libretro_multitap_auto_engaged = False
        self._libretro_multitap_pending = False
        if self._libretro_core is not None and hasattr(self._libretro_core, "set_active_profile"):
            self._libretro_core.set_active_profile(active)
        log.info(f"[GAMEDECK PROFILE] {console} → profile {active}, "
              f"auto_save={self._libretro_auto_save}, auto_load={self._libretro_auto_load}")

    # ========================================================================
    # SECTION: Border & multitap live toggles
    # ========================================================================

    def set_border_live(self, enabled):
        if enabled and not border_available_for_console(self._libretro_console):
            enabled = False
        self._libretro_border_enabled = bool(enabled)

    def set_border_style_live(self, style):
        """Apply a new border style number to the running console's own frame (home consoles only)."""
        if self._libretro_console not in BORDER_CONSOLES_HOME:
            return
        n = self.console_bezel_style_count(self._libretro_console)
        try:
            style = int(style)
        except (TypeError, ValueError) as _swallowed_error:
            _log_swallowed("ExternalGameDeck.set_border_style_live: style = int(style)", _swallowed_error)
            style = 1
        self._libretro_border_style     = max(1, min(style, n))
        self._libretro_border_surf      = None
        self._libretro_border_rect_frac = None
        self._libretro_border_src_key   = None
        self._border_blit_cache         = None

    def toggle_multitap_live(self, enabled):
        core = self._libretro_core
        if core is None:
            return None
        self._libretro_multitap_enabled = bool(enabled)
        self._libretro_multitap_auto_engaged = False
        self._libretro_multitap_pending = False
        if enabled:
            if hasattr(core, "enable_multitap") and core.enable_multitap():
                return "ON"
            return "UNSUPPORTED"
        if hasattr(core, "disable_multitap"):
            core.disable_multitap()
        return "OFF"

    def _reconcile_multitap_live(self, prev_bound, bound_players):
        """Keep multitap in sync with controller count while a game is running."""
        core = self._libretro_core
        if core is None or not core.is_loaded:
            return
        if getattr(self, "_libretro_console", None) not in MULTITAP_CONSOLES:
            return
        if not hasattr(core, "multitap_available") or not core.multitap_available():
            return

        crossed_up   = prev_bound < 3 <= bound_players
        crossed_down = prev_bound >= 3 > bound_players
        if not (crossed_up or crossed_down):
            return

        is_active = core.multitap_active() if hasattr(core, "multitap_active") else False
        # WARNING: None (never decided) must not read as an explicit off, or a forced-off decision is re-armed by the next connect/disconnect.
        forced_state = getattr(self, "_libretro_multitap_enabled", None)

        if crossed_up and not is_active and forced_state is not False:
            self._libretro_multitap_pending = True
        elif crossed_down:
            self._libretro_multitap_pending = False
            if is_active and self._libretro_multitap_auto_engaged:
                core.disable_multitap()
                self._libretro_multitap_auto_engaged = False
                log.info(f"[LIBRETRO MULTIPLAYER] Multitap auto-disabled live "
                      f"({bound_players} controllers bound)")
                self._libretro_osd_msg   = "MULTITAP DISABLED"
                self._libretro_osd_until = pygame.time.get_ticks() + _gov.GAME_OSD_MS

    _MULTITAP_ACTIVITY_DZ = _gov.STICK_MULTITAP_ACTIVITY_DEADZONE

    def _gp_has_activity(self, gp):
        if gp is None:
            return False
        dz = self._MULTITAP_ACTIVITY_DZ
        return bool(
            gp.wButtons or gp.bLT or gp.bRT
            or abs(gp.sLX) > dz or abs(gp.sLY) > dz
            or abs(gp.sRX) > dz or abs(gp.sRY) > dz
        )

    def _resolve_pending_multitap(self, player_gps):
        """Commit the deferred multitap enable once player 3/4 shows real input."""
        if not self._libretro_multitap_pending:
            return
        core = self._libretro_core
        if core is None or not core.is_loaded:
            return
        if not any(self._gp_has_activity(player_gps.get(_p)) for _p in (3, 4)):
            return

        self._libretro_multitap_pending = False
        already_active = core.multitap_active() if hasattr(core, "multitap_active") else False
        if already_active:
            return
        if hasattr(core, "enable_multitap") and core.enable_multitap():
            self._libretro_multitap_auto_engaged = True
            log.info("[LIBRETRO MULTIPLAYER] Multitap auto-enabled on player 3/4 input activity")
            self._libretro_osd_msg   = "MULTITAP ENABLED"
            self._libretro_osd_until = pygame.time.get_ticks() + _gov.GAME_OSD_MS

    _BORDER_DEFAULT_RECT_FRAC = (48 / 256, 40 / 224, 160 / 256, 144 / 224)


    _CONFIRM_BURN_IN_MS = int(_gov.CONFIRM_POPUP_IDLE_CLOSE_SECONDS * 1000)
    _LIBRETRO_MAX_CATCHUP_FRAMES = _gov.GAME_MAX_CATCHUP_FRAMES

    # ========================================================================
    # SECTION: Border loading & drawing
    # ========================================================================

    def _detect_border_cutout_frac(self, raw_surf):
        """Return rect_frac, the (x, y, w, h) fraction of the image occupied by the transparent screen cutout, or the SGB-style default."""
        try:
            import numpy as np
            w, h = raw_surf.get_size()
            alpha = pygame.surfarray.array_alpha(raw_surf)
            transparent = alpha < 24
            try:
                import cv2
            except ImportError as _swallowed_error:
                _log_swallowed("ExternalGameDeck._detect_border_cutout_frac: import cv2", _swallowed_error)
                cv2 = None
            if cv2 is not None:
                rect = self._cutout_rect_cv2(transparent, w, h, np, cv2)
            else:
                rect = self._cutout_rect_python(transparent, w, h, np)
            log.info(f"[LIBRETRO] Border cutout auto-detected: {rect}")
            return rect
        except Exception as e:
            log.warning(f"[LIBRETRO] Border cutout auto-detect unavailable ({e}); "
                  f"using default SGB-style proportions")
            return self._BORDER_DEFAULT_RECT_FRAC

    @staticmethod
    def _cutout_rect_cv2(transparent, w, h, np, cv2):
        """Finds the largest transparent region not touching the image edge with OpenCV connected components; the GIL is released while it runs."""
        # WARNING: the array stays indexed [x, y]; transposing it changes which region wins a size tie.
        mask = np.ascontiguousarray(transparent, dtype=np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
        outside = np.zeros(count, dtype=bool)
        outside[labels[0, :]] = True
        outside[labels[-1, :]] = True
        outside[labels[:, 0]] = True
        outside[labels[:, -1]] = True
        outside[0] = True
        areas = stats[:, cv2.CC_STAT_AREA]
        interior_areas = np.where(outside, 0, areas)
        if int(interior_areas.sum()) < (w * h * 0.005):
            raise ValueError("no enclosed transparent cutout found")
        best_size = int(interior_areas.max())
        tied = np.nonzero(interior_areas == best_size)[0]
        if len(tied) == 1:
            best = int(tied[0])
        else:
            flat = labels.ravel()
            best = min((int(t) for t in tied), key=lambda t: int(np.argmax(flat == t)))
        minx = int(stats[best, cv2.CC_STAT_TOP])
        maxx = minx + int(stats[best, cv2.CC_STAT_HEIGHT]) - 1
        miny = int(stats[best, cv2.CC_STAT_LEFT])
        maxy = miny + int(stats[best, cv2.CC_STAT_WIDTH]) - 1
        return (minx / w, miny / h, (maxx - minx + 1) / w, (maxy - miny + 1) / h)

    @staticmethod
    def _cutout_rect_python(transparent, w, h, np):
        """Finds the largest transparent region not touching the image edge with a per-pixel flood fill; used only when OpenCV is missing."""
        visited = np.zeros_like(transparent, dtype=bool)
        edge_mask = np.zeros_like(transparent)
        edge_mask[0, :] = True; edge_mask[-1, :] = True
        edge_mask[:, 0] = True; edge_mask[:, -1] = True
        seed_xs, seed_ys = np.nonzero(transparent & edge_mask)
        stack = list(zip(seed_xs.tolist(), seed_ys.tolist()))
        visited[seed_xs, seed_ys] = True
        while stack:
            x, y = stack.pop()
            if x > 0 and transparent[x - 1, y] and not visited[x - 1, y]:
                visited[x - 1, y] = True; stack.append((x - 1, y))
            if x < w - 1 and transparent[x + 1, y] and not visited[x + 1, y]:
                visited[x + 1, y] = True; stack.append((x + 1, y))
            if y > 0 and transparent[x, y - 1] and not visited[x, y - 1]:
                visited[x, y - 1] = True; stack.append((x, y - 1))
            if y < h - 1 and transparent[x, y + 1] and not visited[x, y + 1]:
                visited[x, y + 1] = True; stack.append((x, y + 1))
        interior = transparent & ~visited
        if interior.sum() < (w * h * 0.005):
            raise ValueError("no enclosed transparent cutout found")
        comp_visited = np.zeros_like(interior, dtype=bool)
        ixs, iys = np.nonzero(interior)
        best_pixels = None
        best_size = 0
        for sx, sy in zip(ixs.tolist(), iys.tolist()):
            if comp_visited[sx, sy]:
                continue
            comp_stack = [(sx, sy)]
            comp_visited[sx, sy] = True
            comp_xs = [sx]; comp_ys = [sy]
            while comp_stack:
                x, y = comp_stack.pop()
                if x > 0 and interior[x - 1, y] and not comp_visited[x - 1, y]:
                    comp_visited[x - 1, y] = True; comp_stack.append((x - 1, y))
                    comp_xs.append(x - 1); comp_ys.append(y)
                if x < w - 1 and interior[x + 1, y] and not comp_visited[x + 1, y]:
                    comp_visited[x + 1, y] = True; comp_stack.append((x + 1, y))
                    comp_xs.append(x + 1); comp_ys.append(y)
                if y > 0 and interior[x, y - 1] and not comp_visited[x, y - 1]:
                    comp_visited[x, y - 1] = True; comp_stack.append((x, y - 1))
                    comp_xs.append(x); comp_ys.append(y - 1)
                if y < h - 1 and interior[x, y + 1] and not comp_visited[x, y + 1]:
                    comp_visited[x, y + 1] = True; comp_stack.append((x, y + 1))
                    comp_xs.append(x); comp_ys.append(y + 1)
            if len(comp_xs) > best_size:
                best_size = len(comp_xs)
                best_pixels = (comp_xs, comp_ys)
        xs, ys = best_pixels
        minx, maxx = min(xs), max(xs)
        miny, maxy = min(ys), max(ys)
        rect = (minx / w, miny / h, (maxx - minx + 1) / w, (maxy - miny + 1) / h)
        return rect

    def _border_source_path(self, console, style):
        """Returns the bezel image path for this console and style number, or None when it has none."""
        bezel_dir = self._console_bezel_dir(console)
        path = None
        style_files = _discover_border_style_files(bezel_dir)
        if style_files:
            if console in BORDER_CONSOLES_HOME:
                n = len(style_files)
                idx = max(1, min(int(style or 1), n)) - 1
            else:
                idx = 0
            path = style_files[idx]
        elif os.path.isdir(bezel_dir):
            exts = (".png", ".jpg", ".jpeg", ".bmp", ".gif")
            try:
                for f in sorted(os.listdir(bezel_dir)):
                    if os.path.splitext(f)[1].lower() in exts:
                        path = os.path.join(bezel_dir, f); break
            except Exception as _swallowed_error:
                _log_swallowed("ExternalGameDeck._border_source_path: for f in sorted(os.listdir(bezel_dir)):", _swallowed_error)
                path = None
        return path

    def _prepare_border_asset(self, console):
        """Finds and loads the bezel image and finds its screen cutout; safe to run off the main thread."""
        # WARNING: no display conversion (convert_alpha) and no draw-state writes may run here; they stay on the main thread.
        style = self._libretro_border_style
        prepared = {"console": console, "style": style, "path": None, "thread": threading.current_thread().name}
        path = self._border_source_path(console, style)
        if path is None:
            return prepared
        try:
            mtime = os.path.getmtime(path)
        except Exception as _swallowed_error:
            _log_swallowed("ExternalGameDeck._prepare_border_asset: mtime = os.path.getmtime(path)", _swallowed_error)
            mtime = 0
        key = (console, path, mtime)
        prepared["path"] = path
        prepared["key"] = key
        if key == self._libretro_border_src_key and self._libretro_border_surf is not None:
            prepared["reuse"] = True
            return prepared
        _t0 = time.perf_counter()
        try:
            raw = pygame.image.load(path)
        except Exception as e:
            prepared["error"] = e
            return prepared
        prepared["load_ms"] = (time.perf_counter() - _t0) * 1000.0
        prepared["raw"] = raw
        prepared["rect"] = self._border_rect_cache.get((path, mtime))
        prepared["rect_cached"] = prepared["rect"] is not None
        prepared["detect_ms"] = 0.0
        _masks = raw.get_masks()
        if prepared["rect"] is None and raw.get_bitsize() == 32 and _masks[3] != 0:
            _t0 = time.perf_counter()
            prepared["rect"] = self._detect_border_cutout_frac(raw)
            prepared["detect_ms"] = (time.perf_counter() - _t0) * 1000.0
            self._border_rect_cache[(path, mtime)] = prepared["rect"]
        return prepared

    def _border_reuse_valid(self, prepared):
        return prepared.get("key") == self._libretro_border_src_key and self._libretro_border_surf is not None

    def _install_prepared_border(self, console, prepared):
        """Main-thread step: converts the prepared bezel image for drawing and makes it the active border; prepares it here when no valid prepared copy was given."""
        if (prepared is None or prepared.get("console") != console
                or prepared.get("style") != self._libretro_border_style
                or (prepared.get("reuse") and not self._border_reuse_valid(prepared))):
            prepared = self._prepare_border_asset(console)

        path = prepared.get("path")
        if path is None:
            self._libretro_border_path      = None
            self._libretro_border_surf      = None
            self._libretro_border_rect_frac = None
            self._libretro_border_src_key   = None
            return
        if prepared.get("reuse"):
            return

        _t0 = time.perf_counter()
        raw_surf = None
        err = prepared.get("error")
        if err is None:
            try:
                raw_surf = prepared["raw"].convert_alpha()
            except Exception as e:
                err = e
        if err is not None:
            log.warning(f"[LIBRETRO] Could not load bezel image '{path}': {err}")
            self._libretro_border_path      = None
            self._libretro_border_surf      = None
            self._libretro_border_rect_frac = None
            self._libretro_border_src_key   = None
            return

        rect = prepared.get("rect")
        detect_ms = prepared.get("detect_ms", 0.0)
        if rect is None:
            _t1 = time.perf_counter()
            rect = self._detect_border_cutout_frac(raw_surf)
            detect_ms = (time.perf_counter() - _t1) * 1000.0
            self._border_rect_cache[(path, prepared["key"][2])] = rect
        self._libretro_border_rect_frac = rect
        self._libretro_border_path      = path
        self._libretro_border_surf      = raw_surf
        self._libretro_border_src_key   = prepared["key"]
        log.info("[LIBRETRO BORDER] %s: prepared on %s (image load %.0f ms, cutout %s %.0f ms); main-thread install %.1f ms",
                 console, prepared.get("thread", "?"), prepared.get("load_ms", 0.0),
                 "from cache" if prepared.get("rect_cached") else "detected", detect_ms,
                 (time.perf_counter() - _t0) * 1000.0)

    def _load_border_surface(self, console):
        """Loads and installs the console's bezel image on the calling thread."""
        self._install_prepared_border(console, None)

    def _start_border_prep(self, console):
        """Starts preparing the console's bezel image on a background thread and returns (thread, holder), or None when the console has no bezel."""
        if not border_available_for_console(console):
            return None
        holder = {}

        def _run():
            try:
                holder["prepared"] = self._prepare_border_asset(console)
            except Exception as e:
                log.warning("[LIBRETRO] Bezel prepare failed for %s: %s", console, e)

        th = job_manager.thread("BorderPrep", _run, lane="misc", loop=True)
        th.start()
        return th, holder

    def _outer_tv_bezel_blocks_console_bezel(self, console):
        """True when the console's own bezel must not be drawn because the outer System Bezel is on."""
        if console not in BORDER_CONSOLES_HOME:
            return False
        try:
            import sys as _sys
            _main = _sys.modules.get("__main__")
            if _main and hasattr(_main, "db") and _main.db:
                return bool(_main.db.config.get("fake_43_border_enabled", False))
        except Exception as _swallowed_error:
            _log_swallowed("ExternalGameDeck._outer_tv_bezel_blocks_console_bezel: import sys as _sys", _swallowed_error)
        return False

    def _blit_libretro_frame(self, screen, surf, dest_rect):
        _gft_t0 = time.perf_counter()
        try:
            self._blit_libretro_frame_impl(screen, surf, dest_rect)
        finally:
            GAME_FRAME_TIMER.add("blit", (time.perf_counter() - _gft_t0) * 1000.0)

    def _blit_libretro_frame_impl(self, screen, surf, dest_rect):
        _in_border_consoles = self._libretro_console in BORDER_CONSOLES
        _border_avail = border_available_for_console(self._libretro_console)
        _outer_blocks = self._outer_tv_bezel_blocks_console_bezel(self._libretro_console)
        _use_bordered = (_in_border_consoles and self._libretro_border_enabled
                          and _border_avail and not _outer_blocks)
        _log_key = (self._libretro_console, _use_bordered, self._libretro_border_enabled, _outer_blocks)
        if _blit_libretro_frame_log_state.get("key") != _log_key:
            _blit_libretro_frame_log_state["key"] = _log_key
            log.info(
                "[GAMEDECK BLIT PATH] console=%s using_console_bezel=%s "
                "(console_bezel_toggle=%s, outer_bezel_blocks_it=%s, "
                "in_border_consoles=%s, border_art_available=%s)",
                self._libretro_console, _use_bordered,
                self._libretro_border_enabled, _outer_blocks,
                _in_border_consoles, _border_avail)
        if _use_bordered:
            if self._libretro_border_surf is None:
                self._load_border_surface(self._libretro_console)
            if self._libretro_border_surf is not None:
                rect_frac = self._libretro_border_rect_frac or self._BORDER_DEFAULT_RECT_FRAC
                self._blit_bordered_cached(screen, surf, self._libretro_border_surf, rect_frac, dest_rect)
                return
        _libretro_blit_scaled(screen, surf, dest_rect, console=self._libretro_console, core_aspect=_core_display_aspect(self._libretro_core))

    def _compute_border_inner_geometry(self, border_surf, rect_frac, dest_rect):
        dw, dh = dest_rect[2], dest_rect[3]
        bw, bh = border_surf.get_size()
        scale   = min(dw / max(bw, 1), dh / max(bh, 1))
        draw_bw = int(bw * scale); draw_bh = int(bh * scale)
        ox = dest_rect[0] + (dw - draw_bw) // 2
        oy = dest_rect[1] + (dh - draw_bh) // 2
        rx, ry, rw, rh = rect_frac
        inner_x = ox + int(draw_bw * rx)
        inner_y = oy + int(draw_bh * ry)
        inner_w = max(1, int(draw_bw * rw))
        inner_h = max(1, int(draw_bh * rh))
        return (ox, oy, draw_bw, draw_bh), (inner_x, inner_y, inner_w, inner_h)

    def get_active_console_bezel_inner_rect(self, dest_rect):
        return None

    def _console_bezel_shader_enabled(self):
        """Whether the console's own bezel warps its picture with the CRT shader, gated on crt_shader_enabled, warp_screen_enabled and the Performance Mode lock."""
        if self._libretro_console in BORDER_CONSOLES_HANDHELD:
            return False
        try:
            import sys as _sys
            _main = _sys.modules.get("__main__")
            if not (_main and hasattr(_main, "db") and _main.db):
                return False
            if not _main.db.config.get("crt_shader_enabled", True):
                return False
            if not _main.db.config.get("warp_screen_enabled", False) or _main._feature_locked("warp_screen_enabled"):
                return False
            return True
        except Exception as _swallowed_error:
            _log_swallowed("_console_bezel_shader_enabled: import sys as _sys", _swallowed_error)
            return False

    def _draw_console_bezel_channel_led(self, screen, border_rect):
        """Draws the live 'CH NN' readout and a black hide-patch over the bezel's baked-in channel number; border_rect is this bezel's drawn (ox, oy, draw_bw, draw_bh)."""
        # WARNING: retro_tv_emulator.py is __main__ and imports this file, so reach it through __main__; never import it here.
        if self._libretro_console in BORDER_CONSOLES_HANDHELD:
            return
        try:
            import sys as _sys
            _main = _sys.modules.get("__main__")
            if not (_main and hasattr(_main, "db") and _main.db
                    and hasattr(_main, "_draw_bezel_channel_led")
                    and hasattr(_main, "_BEZEL_CHANNEL_LED_FRAC")):
                return
            stem = (os.path.splitext(os.path.basename(self._libretro_border_path))[0].lower()
                    if self._libretro_border_path else None)
            frac = _main._BEZEL_CHANNEL_LED_FRAC.get(stem) if hasattr(_main, "_BEZEL_CHANNEL_LED_FRAC") else None
            if frac is None:
                return
            fx, fy, fw, fh = frac
            bx, by, bw, bh = border_rect
            led_rect = pygame.Rect(
                bx + int(bw * fx), by + int(bh * fy),
                max(1, int(bw * fw)), max(1, int(bh * fh)))
            num_text = _main.app_state.get("digit_buffer") or _main.app_state.get("current_channel", "")
            import colorsys as _osd_colorsys
            hue = _main.db.config.get("theme_ui_hue", 140) / 360.0
            r, g, b = _osd_colorsys.hsv_to_rgb(hue, 0.9, 1.0)
            color = (int(r * 255), int(g * 255), int(b * 255))
            _main._draw_bezel_channel_led(screen, led_rect, stem, "CH", str(num_text), color)
        except Exception as e:
            _log_warn_throttled("console_bezel_led", "Console bezel channel-LED draw failed: %s", e)

    def _handheld_game_shape(self, surf):
        """(width, height) the handheld game is drawn in inside its bezel: always its console's own shape."""
        # WARNING: owner 2026-12-24: "when the bezels are on, they do not get affected by the stretch to fit or forced 4:3 options. that would only work inside the consoles crt bezel not handhelds."
        return _game_layout_shape(self._libretro_console, surf.get_width(), surf.get_height(), _core_display_aspect(self._libretro_core), "normal")

    def _blit_bordered_cached(self, screen, surf, border_surf, rect_frac, dest_rect):
        _handheld = self._libretro_console in BORDER_CONSOLES_HANDHELD
        _game_mode_now = _active_game_screen_mode()
        _shape = self._handheld_game_shape(surf) if _handheld else None
        key = (id(border_surf), tuple(dest_rect), tuple(rect_frac), _shape)
        cached = self._border_blit_cache
        if cached is None or cached[0] != key:
            _gft_rebuild_t0 = time.perf_counter()
            try:
                if _handheld:
                    (ox, oy, draw_bw, draw_bh), (inner_x, inner_y, inner_w, inner_h) = \
                        _handheld_bezel_layout(dest_rect, border_surf.get_size(), rect_frac, _shape)
                else:
                    (ox, oy, draw_bw, draw_bh), (inner_x, inner_y, inner_w, inner_h) = \
                        self._compute_border_inner_geometry(border_surf, rect_frac, dest_rect)
                if self._libretro_console in BORDER_CONSOLES_HANDHELD:
                    scaled_border = pygame.transform.scale(border_surf, (draw_bw, draw_bh))
                else:
                    scaled_border = pygame.transform.smoothscale(border_surf, (draw_bw, draw_bh))
                self._border_blit_cache = (key, scaled_border, (ox, oy), (draw_bw, draw_bh), (inner_x, inner_y, inner_w, inner_h))
                cached = self._border_blit_cache
            except Exception as e:
                _log_warn_throttled("libretro_border_cache_build", "Border cache rebuild failed, falling back to plain scaled frame: %s", e)
                self._border_blit_cache = None
                _libretro_blit_scaled(screen, surf, dest_rect, console=self._libretro_console, core_aspect=_core_display_aspect(self._libretro_core))
                return
            finally:
                GAME_FRAME_TIMER.add("cache_rebuild", (time.perf_counter() - _gft_rebuild_t0) * 1000.0)
                GAME_FRAME_TIMER.count("cache_rebuild")

        _key, scaled_border, (ox, oy), (draw_bw, draw_bh), (inner_x, inner_y, inner_w, inner_h) = cached

        _fit_x = _fit_y = _fit_w = _fit_h = 0
        try:
            if _handheld or _game_mode_now == "stretch":
                _fit_x, _fit_y, _fit_w, _fit_h = inner_x, inner_y, inner_w, inner_h
            else:
                _lay_w, _lay_h = _game_layout_shape(self._libretro_console, surf.get_width(), surf.get_height(), _core_display_aspect(self._libretro_core), _game_mode_now)
                _fit_x, _fit_y, _fit_w, _fit_h = _contain_fit_rect(
                    _lay_w, _lay_h, (inner_x, inner_y, inner_w, inner_h))
            if _fit_w < inner_w or _fit_h < inner_h:
                _bezel_bar_color = _gov.COLOR_SCREEN_BLACK
                try:
                    _main_gd = sys.modules.get("__main__")
                    _bezel_bar_fn = getattr(_main_gd, "_video_bar_color", None)
                    if callable(_bezel_bar_fn):
                        _bezel_bar_color = _bezel_bar_fn()
                except Exception as _swallowed_error:
                    _log_swallowed("ExternalGameDeck._blit_bordered_cached: _main_gd = sys.modules.get('__main__')", _swallowed_error)
                screen.fill(_bezel_bar_color, (inner_x, inner_y, inner_w, inner_h))
            if _fit_w > 0 and _fit_h > 0:
                _gft_t0 = time.perf_counter()
                screen.blit(_scale_game_picture(surf, (_fit_w, _fit_h), self._libretro_console), (_fit_x, _fit_y))
                GAME_FRAME_TIMER.add("scale", (time.perf_counter() - _gft_t0) * 1000.0)
                if self._console_bezel_shader_enabled():
                    try:
                        import sys as _sys
                        _main = _sys.modules.get("__main__")
                        if _main and hasattr(_main, "_apply_crt_shader"):
                            _scanlines_on = bool(_main.db.config.get("fake_43_scanlines_enabled", False)) and not _main._feature_locked("fake_43_scanlines_enabled")
                            _stem = (os.path.splitext(os.path.basename(self._libretro_border_path))[0].lower()
                                     if self._libretro_border_path else None)
                            _curv_map = getattr(_main, "_CRT_SHADER_CURVATURE", {})
                            _curv_default = getattr(_main, "_CRT_SHADER_CURVATURE_DEFAULT", 0.20)
                            _curvature = _curv_map.get(_stem, _curv_default) if _stem else _curv_default
                            _gft_t0 = time.perf_counter()
                            _main._apply_crt_shader(
                                screen, pygame.Rect(_fit_x, _fit_y, _fit_w, _fit_h),
                                scanlines=_scanlines_on, curvature=_curvature)
                            GAME_FRAME_TIMER.add("shader", (time.perf_counter() - _gft_t0) * 1000.0)
                    except Exception as _e:
                        _log_warn_throttled("console_bezel_shader", "Console bezel CRT shader failed: %s", _e)
        except Exception:
            log.exception("Console bezel picture blit failed this frame (border/LED still drawn below)")
            if _fit_w <= 0 or _fit_h <= 0:
                _libretro_blit_scaled(screen, surf, dest_rect, console=self._libretro_console, core_aspect=_core_display_aspect(self._libretro_core))

        try:
            _gft_t0 = time.perf_counter()
            screen.blit(scaled_border, (ox, oy))
            self._draw_console_bezel_channel_led(screen, (ox, oy, draw_bw, draw_bh))
            GAME_FRAME_TIMER.add("border", (time.perf_counter() - _gft_t0) * 1000.0)
        except Exception:
            log.exception("Console bezel frame (border art + LED) blit failed this frame")

    # ========================================================================
    # SECTION: Libretro profile save/load & PSX discs
    # ========================================================================

    def profile_actions_ready(self, console):
        """True when a profile's Save Now and Load Now can run for this console: a game of this console is running. The buttons are greyed while it is not."""
        return self._libretro_core is not None and not (console and self._libretro_console and self._libretro_console != console)

    def libretro_slot_list(self, console=None, profile=None):
        """[(slot, time saved or None)] of the running game's GAME_SAVE_SLOTS slots in `profile` (default the active one), or [] when no game of `console` runs."""
        if not self.profile_actions_ready(console):
            return []
        profile = int(profile or self._libretro_active_profile)
        if hasattr(self._libretro_core, "set_active_profile"):
            self._libretro_core.set_active_profile(profile)
        return self._libretro_core.state_slots(_gov.GAME_SAVE_SLOTS)

    def libretro_save_to_profile(self, console=None, profile=None, slot=None):
        """Saves the running game into `slot` of `profile` (default: the empty or oldest slot of the active profile)."""
        if not self.profile_actions_ready(console):
            return False
        profile = int(profile or self._libretro_active_profile)
        if hasattr(self._libretro_core, "set_active_profile"):
            self._libretro_core.set_active_profile(profile)
        slot = int(slot or self._libretro_core.oldest_slot(_gov.GAME_SAVE_SLOTS))
        ok = self._libretro_core.save_state(slot=slot)
        log.info(f"[GAMEDECK PROFILE] Save → profile{profile}/slot{slot}: {'OK' if ok else 'FAILED'}")
        return ok

    def state_failure_text(self, action, slot=None):
        """The banner words for the running game's last failed save or load ("SAVE" or "LOAD"), from its core's reason."""
        _core = self._libretro_core
        return state_failure_words(action, getattr(_core, "state_failure", "") if _core is not None else "no_game", slot)

    def libretro_load_from_profile(self, console=None, profile=None, slot=None):
        """Loads `slot` of `profile` into the running game (default: the newest save of the active profile)."""
        if not self.profile_actions_ready(console):
            return False
        profile = int(profile or self._libretro_active_profile)
        if hasattr(self._libretro_core, "set_active_profile"):
            self._libretro_core.set_active_profile(profile)
        slot = slot or self._libretro_core.newest_slot(_gov.GAME_SAVE_SLOTS)
        if slot is None or not self._libretro_core.has_state(slot=int(slot)):
            log.info(f"[GAMEDECK PROFILE] Load profile{profile}/slot{slot}: no save found")
            self._libretro_core.state_failure = "missing"
            return False
        ok = self._libretro_core.load_state(slot=int(slot))
        log.info(f"[GAMEDECK PROFILE] Load ← profile{profile}/slot{slot}: {'OK' if ok else 'FAILED'}")
        return ok

    def get_psx_disc_info(self):
        if self._libretro_console != "PSX" or not self._libretro_rom_path:
            return [], -1
        discs = find_psx_disc_siblings(self._libretro_rom_path)
        if not discs:
            return [], -1
        cur = os.path.normcase(os.path.abspath(self._libretro_rom_path))
        cur_idx = next((i for i, (_n, p) in enumerate(discs)
                         if os.path.normcase(os.path.abspath(p)) == cur), -1)
        return discs, cur_idx

    def change_psx_disc(self, disc_index):
        discs, _cur_idx = self.get_psx_disc_info()
        if not discs or not (0 <= disc_index < len(discs)):
            self._show_game_message("No other disc of this game found")
            return False

        core = self._libretro_core
        if core is None or not core.is_loaded or not hasattr(core, "change_disc"):
            self._show_game_message("This game's core can't change discs")
            return False

        disc_num, disc_path = discs[disc_index]
        ok = core.change_disc(disc_path)
        if ok:
            self._libretro_rom_path = disc_path
            self._show_game_osd(f"DISC {disc_num} INSERTED")
        else:
            self._show_game_message(f"Disc {disc_num} could not be inserted")
        log.info(f"[GAMEDECK] Change disc → disc {disc_num}: {'OK' if ok else 'FAILED'}")
        return ok

    # ========================================================================
    # SECTION: Pause state
    # ========================================================================

    def set_paused(self, paused, hard=False, reason="", muted=None):
        """Single authoritative pause entry point for the libretro core."""
        core = self._libretro_core
        if core is None or not core.is_loaded:
            return

        if paused:
            self._pause_reasons.add(reason)
            if not core.is_frozen:
                if hard:
                    if self._libretro_auto_save:
                        core.save_state(slot=core.oldest_slot(_gov.GAME_SAVE_SLOTS))
                    core.save_sram()
                core.freeze()
                log.info(f"[GAMEDECK] Paused ({reason})")
        else:
            self._pause_reasons.discard(reason)
            if not self._pause_reasons and core.is_frozen:
                if muted is None:
                    import sys as _sys
                    _main = _sys.modules.get("__main__")
                    muted = False
                    if _main and hasattr(_main, "db") and _main.db:
                        muted = _main.db.config.get("is_muted", False)
                core.unfreeze(muted=muted)
                log.info(f"[GAMEDECK] Resumed (last reason cleared: {reason})")
            elif self._pause_reasons and core.is_frozen:
                _stuck_sig = (reason, tuple(sorted(self._pause_reasons)))
                if getattr(self, "_last_stuck_pause_sig", None) != _stuck_sig:
                    self._last_stuck_pause_sig = _stuck_sig
                    log.info(f"[GAMEDECK] '{reason}' cleared but still frozen -- "
                          f"remaining pause reasons: {sorted(self._pause_reasons)}")

    DVD_LOAD_SCREEN_MS = _gov.DVD_LOAD_SCREEN_MS

    DVD_CUSTOM_SPLASH_MS = _gov.DVD_CUSTOM_SPLASH_MS

    DVD_SPLASH_VIDEO_EXTS = DVD_SPLASH_VIDEO_EXTS
    DVD_SPLASH_IMAGE_EXTS = DVD_SPLASH_IMAGE_EXTS

    DVD_SPLASH_VIDEO_MAX_MS = _gov.DVD_SPLASH_VIDEO_MAX_MS

    DVD_ISO_OPEN_TIMEOUT_MS = _gov.DVD_ISO_OPEN_TIMEOUT_MS

    DVD_ISO_OPEN_FAIL_GRACE_MS = _gov.DVD_ISO_OPEN_FAIL_GRACE_MS

    DVD_MENU_FLIP_DEBOUNCE_MS = _gov.DVD_MENU_FLIP_DEBOUNCE_MS

    DVD_END_STATE_GRACE_MS = _gov.DVD_END_STATE_GRACE_MS

    MEDIA_PLAYER_OPEN_TIMEOUT_MS = _gov.MEDIA_PLAYER_OPEN_TIMEOUT_MS

    # ========================================================================
    # SECTION: Input: key translation, config refresh & events
    # ========================================================================

    def _dvd_translate_key(self, key):
        return _nav.dvd_translate(getattr(self, "dvd_bindings", None), key)

    def refresh_from_config(self, db_config):
        apply_stick_config(db_config)
        self.console_rom_dir = dict(db_config.get("console_rom_dir", {}) or {})
        manual_cfg = db_config.setdefault("console_roms_manual", {})

        ngp_paths = list(manual_cfg.get("NGP", []) or [])
        ngpc_paths = list(manual_cfg.get("NGPC", []) or [])
        migrated_ngp = []
        migrated_ngpc = []
        migration_changed = False
        for owner, paths in (("NGP", ngp_paths), ("NGPC", ngpc_paths)):
            for path in paths:
                ext = os.path.splitext(str(path))[1].lower()
                if ext == ".ngc":
                    target = "NGPC"
                elif ext == ".ngp":
                    target = "NGP"
                else:
                    target = owner
                if target != owner:
                    migration_changed = True
                if target == "NGPC":
                    migrated_ngpc.append(path)
                else:
                    migrated_ngp.append(path)

        def _dedupe_paths(paths):
            result = []
            seen = set()
            for path in paths:
                key = os.path.normcase(os.path.normpath(str(path)))
                if key in seen:
                    continue
                seen.add(key)
                result.append(path)
            return result

        migrated_ngp = _dedupe_paths(migrated_ngp)
        migrated_ngpc = _dedupe_paths(migrated_ngpc)
        if (migrated_ngp != ngp_paths
                or migrated_ngpc != ngpc_paths
                or "NGP" not in manual_cfg
                or "NGPC" not in manual_cfg):
            migration_changed = True
            manual_cfg["NGP"] = migrated_ngp
            manual_cfg["NGPC"] = migrated_ngpc

        self.console_roms_manual = {
            console: list(paths)
            for console, paths in manual_cfg.items()
        }

        self._refresh_consoles(db_config.get("consoles_enabled", {}))
        if self.active_console and self.active_console not in self.consoles:
            self.mode = "BROWSE"
            self.active_console = None
        stored = db_config.get("dvd_bindings", {}) or {}
        self.dvd_bindings = {
            action: stored.get(action, _nav.dvd_default_binding(action))
            for action in _nav.DVD_ACTIONS
        }
        set_dvd_pad_bindings(db_config.get("dvd_pad_bindings"))

        self.dvd_splash_enabled = db_config.get("dvd_splash_enabled", False)
        self.dvd_splash_path = db_config.get("dvd_splash_path", "") or ""

        self.dvd_captions_enabled = db_config.get("dvd_captions_enabled", False)

        self.dvd_resume_enabled = db_config.get("dvd_resume_enabled", False)
        self.dvd_beginning_credits = bool(db_config.get("dvd_beginning_credits", False))
        # WARNING: owner 2026-12-09: the CD menu's SCREEN, SONG END and SHUFFLE, and each disc console's Cover Art switch and folder.
        self.cd_screen = db_config.get("cd_screen", _cd_audio.SCREEN_COVER)
        if self.cd_screen not in _cd_audio.SCREEN_CHOICES:
            self.cd_screen = _cd_audio.SCREEN_COVER
        self.cd_song_end = db_config.get("cd_song_end", _cd_audio.SONG_END_NEXT)
        if self.cd_song_end not in _cd_audio.SONG_END_CHOICES:
            self.cd_song_end = _cd_audio.SONG_END_NEXT
        self.cd_shuffle = bool(db_config.get("cd_shuffle", False))
        self.cd_title = db_config.get("cd_title", _cd_audio.TITLE_ALL)
        if self.cd_title not in _cd_audio.TITLE_CHOICES:
            self.cd_title = _cd_audio.TITLE_ALL
        if self.cd_order is not None:
            self.cd_order.song_end = self.cd_song_end
        _cover_before = {k: dict(v) for k, v in self.disc_cover.items()}
        for _disc in DISC_CONSOLES:
            _key = _disc.lower()
            self.disc_cover[_disc] = {"on": bool(db_config.get(_key + "_cover_art", False)), "folders": self._player_folders(_disc, db_config)}
        if _cover_before != self.disc_cover and hasattr(self, "_cover_cache"):
            self._cover_cache.clear()
            if getattr(self, "mode", "") == "ROMLIST" and getattr(self, "active_console", None) in DISC_CONSOLES:
                self.current_browse_dir = self._disc_start_folder(self.active_console)
                self._scan_roms(self.active_console)
        self.dvd_resume_positions = dict(db_config.get("dvd_resume_positions", {}) or {})

        _scroll_style = db_config.get("console_scroll_style", "carousel")
        self.show_rom_images = bool(db_config.get("rom_images_enabled", False))
        self.scroll_style = scroll_style_of(_scroll_style)
        style_changed = _scroll_style != self.scroll_style
        if style_changed:
            db_config["console_scroll_style"] = self.scroll_style
            log.info("[GAMES] CONSOLE MENU STYLE: the saved %s is %s now (the console page has Carousel and One Console)", _scroll_style, CONSOLE_SCROLL_STYLE_LABELS[self.scroll_style])
        # WARNING: owner 2026-12-12 ("remove the option to change the rom picker page. just allow it to change the console picker. the second page is a list with the cover art off, and a grid with cover art on"): the FILE MENU STYLE kept by an older copy is forgotten once.
        if db_config.pop("file_scroll_style", None) is not None:
            style_changed = True
            log.info("[GAMES] FILE MENU STYLE is gone: the games' list and the DVD and CD pickers are a list with the covers off and a grid with them on")
        _text_color_name = db_config.get("menu_text_color", "white")
        self.list_text_color = LIST_TEXT_COLOR_RGB.get(_text_color_name, _gov.COLOR_TEXT_WHITE)
        if migration_changed:
            log.info("[ROM MIGRATION] Reassigned Neo Geo Pocket files by extension: "
                     "NGP=%d (.ngp), NGPC=%d (.ngc)",
                     len(migrated_ngp), len(migrated_ngpc))

        self.console_splash_enabled = dict(db_config.get("console_splash_enabled", {}) or {})
        self.console_splash_path    = dict(db_config.get("console_splash_path", {}) or {})

        self.active_bios = dict(db_config.get("active_bios", {}) or {})

        self.menu_bg_path = db_config.get("menu_bg_path", "") or ""

        if "MENU" not in self._libretro_xinput_map:
            self._build_default_libretro_xinput_map("MENU")
            self._apply_menu_nav_mapping_from_libretro_map()
        return migration_changed or style_changed

    def handle_event(self, event):
        if self.mode == "GAME":
            return False

        if getattr(self, "cd_playback_active", False) or self.mode == "CD_PLAYER":
            if event.type != pygame.KEYDOWN:
                return False
            self.mode = "CD_PLAYER"
            return self._handle_cd_input(event.key)

        if self.dvd_playback_active or self.mode == "DVD_PLAYER":
            if event.type != pygame.KEYDOWN:
                return False
            self.mode = "DVD_PLAYER"
            return self._handle_dvd_input(event.key, taken=getattr(event, "dvd_key_taken", False))

        action = _nav.joystick_action(event)

        if event.type == pygame.KEYDOWN:
            _key_action = _nav.key_to_action(event.key)
            if _key_action is not None: action = _key_action

        if action is None:
            return False

        if self.mode == "BROWSE":
            _browse_move = _nav.deck_browse_step(self.scroll_style, action)
            if _browse_move is not None:
                self._cycle_console(_browse_move[0])
                self._flash_console_arrow(_browse_move[1])
            elif action == _nav.ACCEPT:    self._enter_romlist()
            return True

        if self.mode == "ROMLIST":
            if self.romlist_focus == "arrows":
                _arrows_move = _nav.deck_arrows_step(self.romlist_arrow_sel, action)
                if _arrows_move == _nav.DECK_ACTIVATE:
                    self._activate_romlist_arrow()
                elif _arrows_move == _nav.DECK_SELECT_UP:
                    self.romlist_arrow_sel = "up"
                elif _arrows_move == _nav.DECK_SELECT_DOWN:
                    self.romlist_arrow_sel = "down"
                elif _arrows_move == _nav.DECK_TO_LIST:
                    self.romlist_focus = "list"
                elif action == _nav.ACCEPT:
                    self._activate_romlist_arrow()
                elif action == _nav.BACK:
                    log.info("[GAMEDECK INFO] Escaped list. Returning to main console selector carousel.")
                    self.mode = "BROWSE"
                    self.romlist_focus = "list"
                return True

            if self._rom_list_is_grid() and action in (_nav.LEFT, _nav.RIGHT):
                _grid_to = _nav.grid_move(self.rom_index, len(self.roms), self._rom_grid_columns, action)
                if _grid_to == _nav.GRID_EDGE:
                    self.romlist_focus = "arrows"
                elif _grid_to is not None:
                    self.rom_index = _grid_to
                return True

            _list_move = _nav.deck_list_step(action)
            if _list_move == _nav.DECK_PREV:
                self._step_rom(-1)
                return True

            elif _list_move == _nav.DECK_NEXT:
                self._step_rom(1)
                return True

            elif _list_move == _nav.DECK_TO_ARROWS:
                self.romlist_focus = "arrows"
                return True

            elif action == _nav.ACCEPT:
                self._launch_selected_rom()
                return True

            elif action == _nav.BACK:
                if (self.active_console in DISC_CONSOLES and self._disc_cover_mode(self.active_console)
                        and not self._cover_top(self.active_console, self.current_browse_dir or "")):
                    # WARNING: owner 2026-12-12: Back inside a folder of the cover list goes up one folder, as its back card does.
                    self._cover_back(self._cover_parent(self.active_console, self.current_browse_dir or ""))
                    return True
                log.info("[GAMEDECK INFO] Escaped list. Returning to main console selector carousel.")
                self.mode = "BROWSE"
                self.romlist_focus = "list"
                return True

        return False

    def _cover_back(self, where):
        """the cover list's back card: up to where (the folder it came from is picked there), or out of the list at its top"""
        if where == COVER_LEAVE:
            log.info("[GAMEDECK INFO] Escaped list. Returning to main console selector carousel.")
            self.mode = "BROWSE"
            self.romlist_focus = "list"
            return
        came_from = self.current_browse_dir
        self.current_browse_dir = where
        self._scan_roms(self.active_console)
        self._snap_rom_cursor_if_scan_landed()
        for k, (_n, p) in enumerate(self.roms):
            if p and came_from and os.path.normcase(os.path.normpath(str(p))) == os.path.normcase(os.path.normpath(str(came_from))):
                self.rom_index = k
                break

    # ========================================================================
    # SECTION: Input: ROM & DVD hold polling
    # ========================================================================

    def _poll_rom_hold(self):
        if not self.roms or self.romlist_focus != "list":
            return

        now  = pygame.time.get_ticks()
        matrix = pygame.key.get_pressed()

        _main_mod = sys.modules.get("__main__")
        _held = getattr(_main_mod, "app_state", {}).get("_held_keys", set()) if _main_mod else set()

        _up_keys   = _nav.action_keys(_nav.UP)
        _down_keys = _nav.action_keys(_nav.DOWN)
        held_up   = any(k in _held for k in _up_keys)
        held_down = any(k in _held for k in _down_keys)

        if held_up and held_down:
            _up_physical   = any(bool(matrix[k]) for k in _up_keys)
            _down_physical = any(bool(matrix[k]) for k in _down_keys)
            _drop = _nav.hold_conflict(_up_physical, _down_physical, both_pressed=_nav.DROP_BOTH)
            if _drop == _nav.DROP_BOTH and not _up_physical and not _down_physical:
                log.warning("[GAMEDECK NAV] SUSPECTED STUCK KEY: rom list saw both "
                            "up and down held via _held_keys with matrix=(up=%s, down=%s) "
                            "-- clearing both and stopping repeat", _up_physical, _down_physical)
            if _drop in (_nav.DROP_FIRST, _nav.DROP_BOTH):
                held_up = False
                for k in _up_keys:
                    _held.discard(k)
            if _drop in (_nav.DROP_SECOND, _nav.DROP_BOTH):
                held_down = False
                for k in _down_keys:
                    _held.discard(k)

        if not held_up and not held_down:
            self._rom_hold.clear()
            return

        direction = -1 if held_up else 1

        _hold_keys = _up_keys if held_up else _down_keys
        _hold_key = _nav.hold_pick(_held, _hold_keys) or _hold_keys[-1]
        _held_ms = now - self._rom_hold.start if self._rom_hold.key == direction else 0
        _step = _nav.hold_step(_nav.HOLD_RULES["rom_list"], self._rom_hold, direction, now,
                               bool(matrix[_hold_key]), False, _nav.HOLD_STUCK_MS["rom_list"])
        if _step == _nav.HOLD_STUCK:
            log.warning("[GAMEDECK NAV] SUSPECTED STUCK KEY: key=%s has been 'held' "
                        "for %sms via _held_keys only (matrix says NOT pressed) -- "
                        "self-healing by releasing it now", pygame.key.name(_hold_key), _held_ms)
            _held.discard(_hold_key)
            return
        if _step != _nav.HOLD_REPEAT:
            return

        self._step_rom(direction)

    def _rom_list_is_grid(self):
        """True when the ROM list (or the DVD or CD picker) shows its covers: they are always the Grid."""
        # WARNING: owner 2026-12-12: "remove the option to change the rom picker page. just allow it to change the console picker. the second page is a list with the cover art off, and a grid with cover art on".
        return self._romlist_shows_covers()

    def _step_rom(self, delta):
        """Moves the highlighted game one step (up or down); the Grid moves a whole row, the text list stops at its ends."""
        n = len(self.roms)
        if n == 0:
            return
        if self._rom_list_is_grid():
            self.rom_index = _nav.grid_move(self.rom_index, n, self._rom_grid_columns, _nav.UP if delta < 0 else _nav.DOWN)
        else:
            self.rom_index = max(0, min(n - 1, self.rom_index + delta))

    def _poll_dvd_hold(self):
        if self.dvd_in_menu or getattr(self, "dvd_exit_confirm", False) or getattr(self, "dvd_return_menu_confirm", False) \
                or self._dvd_disc.fixes & {_dvd_fixes.CLIP_SKIP, _dvd_fixes.PAGE_TURN}:
            # WARNING: on a disc whose skip keys go clip by clip or page by page, a held key must not run on through the clips.
            self._dvd_skip_hold_start = 0
            return

        now = pygame.time.get_ticks()
        keys = pygame.key.get_pressed()
        dir_held = 0

        _b = getattr(self, "dvd_bindings", None) or {}
        _fwd_key = _b.get(_nav.DVD_FAST_FORWARD, _nav.dvd_default_binding(_nav.DVD_FAST_FORWARD))
        _rew_key = _b.get(_nav.DVD_REWIND, _nav.dvd_default_binding(_nav.DVD_REWIND))

        def _held(kc):
            try:
                return bool(keys[kc])
            except (IndexError, TypeError):
                # WARNING: the normal end: a key code outside the keyboard's table is not held.
                return False

        dir_held = _nav.dvd_hold_direction(
            _held(_fwd_key) or _xi_nav_state.get("dvd_right_held", False),
            _held(_rew_key) or _xi_nav_state.get("dvd_left_held", False))

        if dir_held == 0:
            self._dvd_skip_hold_start = 0
            return

        if not getattr(self, "_dvd_skip_hold_start", 0):
            self._dvd_skip_hold_start = now

        held_ms = now - self._dvd_skip_hold_start
        cooldown = getattr(self, "_dvd_skip_cooldown", 0)
        if _nav.dvd_hold_due(held_ms, now, cooldown):
            vlc = self.vlc_engine
            if vlc:
                try:
                    t = vlc.player.get_time()
                    length = vlc.player.get_length()
                    new_t = _nav.dvd_hold_seek(dir_held, t, length)
                    vlc.player.set_time(new_t)
                    self._set_dvd_osd(">>" if dir_held > 0 else "<<")
                except Exception as e:
                    log.warning("DVD seek during held skip failed: %s", e)
            self._dvd_skip_cooldown = now + _nav.DVD_SKIP_COOLDOWN_MS

    # ========================================================================
    # SECTION: DVD on-screen display & input
    # ========================================================================

    def _set_dvd_osd(self, msg, duration_ms=None):
        if duration_ms is None:
            duration_ms = _gov.DVD_OSD_MS
        self.dvd_osd_msg = msg
        self.dvd_osd_until = pygame.time.get_ticks() + duration_ms

    _DVD_OSD_ICON_MAP = {
        "PLAYING":   "PLAY",
        "PAUSED":    "PAUSE",
        "<<":        "RW_FAST",
        ">>":        "FF_FAST",
        "<< -30s":   "RW",
        ">> +30s":   "FF",
        "NEXT SONG": "NEXT",
        "PREVIOUS SONG": "PREV",
    }

    def _draw_dvd_osd_icon(self, screen, cx, cy, icon_key, ui_col, radius=46):
        white = _gov.COLOR_TEXT_WHITE

        pygame.gfxdraw.aacircle(screen, cx, cy, radius, ui_col)
        pygame.gfxdraw.filled_circle(screen, cx, cy, radius, ui_col)

        def _tri(points):
            pts = [(round(px), round(py)) for px, py in points]
            pygame.gfxdraw.aapolygon(screen, pts, white)
            pygame.gfxdraw.filled_polygon(screen, pts, white)

        if icon_key == "PLAY":
            w, h = radius * 0.42, radius * 0.8
            _tri([(cx - w * 0.55, cy - h / 2), (cx - w * 0.55, cy + h / 2), (cx + w * 0.75, cy)])

        elif icon_key == "PAUSE":
            bar_w, bar_h, gap = radius * 0.24, radius * 0.8, radius * 0.16
            for sign in (-1, 1):
                bx = cx + sign * gap - (bar_w if sign < 0 else 0)
                pygame.draw.rect(screen, white,
                                  (round(bx), round(cy - bar_h / 2), round(bar_w), round(bar_h)),
                                  border_radius=3)

        elif icon_key in ("RW", "RW_FAST"):
            n = 2 if icon_key == "RW" else 3
            tri_w, tri_h, spacing = radius * 0.36, radius * 0.56, radius * 0.34
            start_x = cx + spacing * (n - 1) / 2
            for i in range(n):
                tx = start_x - i * spacing
                _tri([(tx + tri_w / 2, cy - tri_h / 2), (tx + tri_w / 2, cy + tri_h / 2), (tx - tri_w / 2, cy)])

        elif icon_key in ("FF", "FF_FAST"):
            n = 2 if icon_key == "FF" else 3
            tri_w, tri_h, spacing = radius * 0.36, radius * 0.56, radius * 0.34
            start_x = cx - spacing * (n - 1) / 2
            for i in range(n):
                tx = start_x + i * spacing
                _tri([(tx - tri_w / 2, cy - tri_h / 2), (tx - tri_w / 2, cy + tri_h / 2), (tx + tri_w / 2, cy)])

        elif icon_key in ("NEXT", "PREV"):
            # WARNING: the CD player's next and previous song: an arrow and a bar, the usual skip mark.
            sign = 1 if icon_key == "NEXT" else -1
            tri_w, tri_h, bar_w = radius * 0.5, radius * 0.7, radius * 0.14
            tip = cx + sign * tri_w * 0.45
            _tri([(cx - sign * tri_w * 0.55, cy - tri_h / 2), (cx - sign * tri_w * 0.55, cy + tri_h / 2), (tip, cy)])
            bx = tip if sign > 0 else tip - bar_w
            pygame.draw.rect(screen, white, (round(bx), round(cy - tri_h / 2), round(bar_w), round(tri_h)))

    def _dvd_clip_played_for(self):
        """Seconds the clip now playing has played: counted from when VLC named it, or asked of VLC for a disc whose fixes say so."""
        state, place = self._dvd_disc_screen, self._dvd_button_place
        counted = time.monotonic() - state.began
        if _dvd_fixes.COUNT_FROM_DISC not in self._dvd_disc.fixes or place is None or place.cell != 1 or place != self._dvd_place_before \
                or self.vlc_engine is None or self._dvd_button_clip != state.clips:
            return counted
        # WARNING: only for a clip VLC named again (a jump in it, or it plays round and round); VLC's time is still that of the clip before for a moment after a new one starts. VLC counts from the start of the title, so only its first clip is told by it.
        return max(counted, self.vlc_engine.player.get_time() / 1000)

    def _dvd_buttons_are_up(self):
        """False while the clip playing has no buttons to move between, on a disc the app reads the buttons of: VLC takes an arrow or Enter there as "go on" and skips. True for every other disc, and for a clip the app cannot tell of."""
        # WARNING: owner 2026-12-28: "dont let other buttons work for stuff it should not. like pressing enter or WASD while a video is up and it cause skipping"
        state, reader = self._dvd_disc_screen, self._dvd_disc_buttons
        if reader is None or _dvd_fixes.BUTTONS_IN_TITLES not in self._dvd_disc.fixes:
            return True
        playing_for = self._dvd_clip_played_for()
        if self._dvd_button_clip != state.clips or self._dvd_button_place is None or not reader.known(self._dvd_button_place):
            return playing_for > _dvd_fixes.SCREEN_LOOK_S
        shown = self._dvd_button_screen
        if shown is None:
            return playing_for > _dvd_fixes.BUTTONS_LOOKED_FOR_S
        return playing_for >= shown.after

    def _handle_dvd_menu_nav(self, key):
        vlc = self.vlc_engine
        if vlc is None:
            return True

        _dir = _nav.key_to_direction(key)
        if _dir is None and _nav.is_accept(key):
            _dir = "activate"

        if _dir is not None:
            _shown = self._dvd_button_screen
            if _dir == "activate" and self._dvd_point_left and _shown is not None and not 1 <= self._dvd_disc_screen.button <= len(_shown.buttons):
                # WARNING: VLC takes Enter on a button the screen does not have as "go on", which answers a question the user has not answered yet.
                return True
            vlc.navigate(_dir)
            if _dir == "activate":
                self._dvd_menu_manual_override = False
                self._note_dvd_button_pressed()
            self._dvd_disc_screen.first_due = 0.0
            if self._dvd_button_screen is not None and 1 <= self._dvd_disc_screen.button <= len(self._dvd_button_screen.buttons):
                self._dvd_point_left = False

        return True

    def _dvd_menu_is_up(self):
        if not self.dvd_is_disc_image:
            return False
        if getattr(self, "_dvd_menu_manual_override", False):
            return True
        return bool(self.dvd_in_menu)

    def _handle_dvd_input(self, key, taken=False):
        """One key for the DVD player; taken says the main program already turned the mapped keys into their actions."""
        vlc = self.vlc_engine

        key = key if taken else self._dvd_translate_key(key)

        _confirm_choice = _nav.deck_confirm_choice(_nav.key_to_direction(key))

        if self.dvd_exit_confirm:
            if _confirm_choice is not None:
                self.dvd_exit_selection = _confirm_choice
                self.dvd_exit_confirm_shown_at = pygame.time.get_ticks()
            elif _nav.is_accept(key):
                if self.dvd_exit_selection == "Yes":
                    if vlc:
                        try:
                            # WARNING: the place is kept whether or not Resume is switched on (owner 2026-11-06), so switching Resume on later finds the last spot; the Resume switch only decides whether a file starts from it.
                            if (self.dvd_file_path
                                    and not self.dvd_in_menu and not self.dvd_splash_playing):
                                _t_ms = vlc.player.get_time()
                                if _t_ms is not None and _t_ms > 0:
                                    self._dvd_save_resume_position(self.dvd_file_path, _t_ms / 1000.0)
                        except Exception as e:
                            log.warning("Failed to capture DVD position before close: %s", e)
                        try: vlc.stop()
                        except Exception as e:
                            log.warning("VLC stop failed while confirming DVD exit: %s", e)
                    self.dvd_exit_confirm = False
                    self.dvd_playback_active = False
                    self.dvd_splash_playing = False
                    self.dvd_splash_done = False
                    self._dvd_splash_is_video = False
                    self.dvd_paused_frame = None
                    self.dvd_in_menu = False
                    self.mode = "ROMLIST"
                    self._scan_is_background = True
                    self._scan_roms("DVD")
                else:
                    self.dvd_exit_confirm = False
            elif _nav.is_back(key):
                self.dvd_exit_confirm = False
            return True

        if self.dvd_return_menu_confirm:
            if _confirm_choice is not None:
                self.dvd_return_menu_selection = _confirm_choice
                self.dvd_return_menu_confirm_shown_at = pygame.time.get_ticks()
            elif _nav.is_accept(key):
                if self.dvd_return_menu_selection == "Yes":
                    self.dvd_return_menu_confirm = False
                    self.dvd_in_menu = True
                    self._dvd_menu_flip_candidate = True
                    self._dvd_menu_flip_since = pygame.time.get_ticks()
                    self._dvd_menu_manual_override = True
                    if vlc:
                        try:
                            vlc.navigate("menu")
                        except Exception as e:
                            log.warning("DVD return-to-menu navigate failed: %s", e)
                else:
                    self.dvd_return_menu_confirm = False
            elif _nav.is_back(key):
                self.dvd_return_menu_confirm = False
            return True

        if self.dvd_splash_playing:
            return True

        is_iso  = self.dvd_is_disc_image
        menu_up = self._dvd_menu_is_up()

        if _nav.is_back(key):
            self.dvd_exit_confirm = True
            self.dvd_exit_selection = "No"
            self.dvd_exit_confirm_shown_at = pygame.time.get_ticks()
            return True

        if _nav.dvd_action(key) == _nav.DVD_RETURN_MENU:
            _return_step = _nav.dvd_return_menu_step(is_iso, menu_up)
            if _return_step == _nav.DVD_RETURN_IGNORE:
                return True
            if _return_step == _nav.DVD_RETURN_REISSUE:
                self.dvd_in_menu = True
                self._dvd_menu_flip_candidate = True
                self._dvd_menu_flip_since = pygame.time.get_ticks()
                self._dvd_menu_manual_override = True
                if vlc:
                    try:
                        vlc.navigate("menu")
                    except Exception as e:
                        log.warning("DVD return-to-menu navigate failed: %s", e)
            else:
                self.dvd_return_menu_confirm = True
                self.dvd_return_menu_selection = "No"
                self.dvd_return_menu_confirm_shown_at = pygame.time.get_ticks()
            return True

        if is_iso and _dvd_fixes.PAGE_TURN in self._dvd_disc.fixes and self._dvd_disc_screen.area == dvd_buttons.TITLES:
            # WARNING: owner 2026-12-28: only the rewind and fast-forward buttons turn a page, never the arrows, the D-pad or Enter.
            _page = {_nav.DVD_FAST_FORWARD: 1, _nav.DVD_REWIND: -1}.get(_nav.dvd_action(key, remote=True))
            if _page is not None:
                if self._dvd_button_screen is None:
                    self._turn_dvd_page(_page)
                return True

        if _nav.key_to_direction(key) is not None or _nav.is_accept(key):
            if is_iso and (menu_up or self.dvd_buttons_in_titles()) and self._dvd_buttons_are_up():
                return self._handle_dvd_menu_nav(key)
            return True

        if is_iso and _dvd_fixes.CLIP_SKIP in self._dvd_disc.fixes and _nav.dvd_action(key, remote=True) == _nav.DVD_FAST_FORWARD:
            self._skip_dvd_clip()
            return True

        if _nav.dvd_swallows_transport(key, is_iso, menu_up):
            return True

        _transport = _nav.dvd_action(key, remote=True)

        if _transport == _nav.DVD_PLAY_PAUSE:
            if vlc:
                try:
                    vlc.player.pause()
                    self.dvd_paused = not self.dvd_paused
                    self._set_dvd_osd("PAUSED" if self.dvd_paused else "PLAYING")
                except Exception as e:
                    log.warning("DVD pause/resume toggle failed: %s", e)
            return True

        if _transport == _nav.DVD_FAST_FORWARD:
            _now_ff = pygame.time.get_ticks()
            if _nav.dvd_skip_blocked(_now_ff, getattr(self, "_dvd_skip_cooldown", 0)):
                return True
            if vlc:
                try:
                    t = vlc.player.get_time()
                    length = vlc.player.get_length()
                    new_t = _nav.dvd_tap_seek(1, t, length)
                    vlc.player.set_time(new_t)
                    self._set_dvd_osd(f">> +{_nav.DVD_SKIP_TAP_MS // 1000}s")
                    self._dvd_skip_hold_start = _now_ff
                    self._dvd_skip_cooldown = _now_ff + _nav.DVD_SKIP_COOLDOWN_MS
                except Exception as e:
                    log.warning("DVD +30s skip failed: %s", e)
            return True

        if _transport == _nav.DVD_REWIND:
            _now_rw = pygame.time.get_ticks()
            if _nav.dvd_skip_blocked(_now_rw, getattr(self, "_dvd_skip_cooldown", 0)):
                return True
            if vlc:
                try:
                    t = vlc.player.get_time()
                    new_t = _nav.dvd_tap_seek(-1, t, 0)
                    vlc.player.set_time(new_t)
                    self._set_dvd_osd(f"<< -{_nav.DVD_SKIP_TAP_MS // 1000}s")
                    self._dvd_skip_hold_start = _now_rw
                    self._dvd_skip_cooldown = _now_rw + _nav.DVD_SKIP_COOLDOWN_MS
                except Exception as e:
                    log.warning("DVD -30s skip failed: %s", e)
            return True

        return True

    # ========================================================================
    # SECTION: Console carousel & ROM list navigation
    # ========================================================================

    def _cycle_console(self, delta):
        if not self.consoles: return
        self.console_index = (self.console_index + delta) % len(self.consoles)

    def _flash_console_arrow(self, direction):
        """Briefly highlight the console-switch arrow for `direction` after it is pressed."""
        self._console_arrow_flash_dir   = direction
        self._console_arrow_flash_until = pygame.time.get_ticks() + self._CONSOLE_ARROW_FLASH_MS

    def _enter_romlist(self):
        if not self.consoles: return
        console = self.consoles[self.console_index]
        self.active_console = console
        if console in DISC_CONSOLES:
            self.current_browse_dir = self._disc_start_folder(console)
        else:
            self.current_browse_dir = self._get_console_rom_dir(console)
        self._scan_roms(console)
        self._snap_rom_cursor_if_scan_landed()
        self.romlist_focus = "list"
        self.mode = "ROMLIST"
        self._cover_cache.clear()
        # WARNING: each visit learns its covers' shape again (art may have been scraped since), and keeps it for the visit so the grid stays put.
        for _record in self._shape_records():
            _record.pop(console, None)

    def _first_content_index(self):
        if not self.roms:
            return 0
        if self.roms[0][0].startswith("[.. ") or self.roms[0][0] == COVER_BACK_ROW:
            return 1 if len(self.roms) > 1 else 0
        return 0

    # ========================================================================
    # SECTION: DVD and CD lists (file explorer, or covers from one folder)
    # ========================================================================

    def _player_folders(self, console, db_config=None):
        """The folders added for the DVD or CD player (assets/data/media_folders.json, shared with the Media Organizer), none for every drive; a copy that saved a Cover Art folder in its settings before starts with that one."""
        # WARNING: owner 2026-12-10: "if the folder is not selected it looks everywhere for files"; owner 2026-12-12: "picking there adds to the folder in organizer adding limiting all media across all drives to what you added. adding more does not remove media".
        main = resolve_main_dir()
        old = str((db_config or {}).get(console.lower() + "_cover_folder", "") or "")
        if old and not _media_folders.has_folder_saved(main, console):
            _media_folders.add_folder(main, console, old)
            log.info("[%s] the Cover Art folder saved before is on the %s folder list now: %s", console, console, old)
        return _media_folders.folders(main, console)

    def _disc_cover_mode(self, console):
        """True when the DVD or CD console's Cover Art switch is on: its list is then the videos or CDs in its DVD FOLDER or CD FOLDER, or on every drive with none picked, as covers."""
        # WARNING: owner 2026-12-09: "in the cover art sub menu ... display the art for the defined videos or music"; 2026-12-10: the folder is optional, "if the folder is not selected it looks everywhere for files".
        if console not in DISC_CONSOLES:
            return False
        picked = (getattr(self, "disc_cover", None) or {}).get(console) or {}
        return bool(picked.get("on"))

    def _disc_folders(self, console):
        """The folders added for the DVD or CD player, none for every drive."""
        return list(((getattr(self, "disc_cover", None) or {}).get(console) or {}).get("folders") or [])

    def _inside_disc_folder(self, console, path):
        """True when path is in one of the player's folders (always, with none added)."""
        added = self._disc_folders(console)
        if not added:
            return True
        return bool(path) and any(_media_folders.inside(path, f) for f in added)

    def _is_added_disc_folder(self, console, path):
        """True when path is one of the folders added for the player itself."""
        return bool(path) and any(_media_folders.inside(f, path) and _media_folders.inside(path, f) for f in self._disc_folders(console))

    def _disc_start_folder(self, console):
        """Where a disc console's list opens: in cover mode its top (""); else the folder it was left in, kept inside the added folders when there are some (\"\" is the top: This PC, or the added folders)."""
        if self._disc_cover_mode(console):
            return ""
        left_in = getattr(self, "dvd_last_dir" if console == "DVD" else "cd_last_dir", "")
        return left_in if self._inside_disc_folder(console, left_in) else ""

    def _disc_top_entries(self, console, discs_only=False):
        """The top of a disc console's list: with folders added, the discs in the drives and each added folder (as a folder to open); with none, This PC (every drive)."""
        # WARNING: owner 2026-12-12 ("each folder added is a main folder"): the folders added are the top of the list, as the drives are with none added; a disc in a drive always shows.
        added = self._disc_folders(console)
        if not added:
            return self._disc_drive_entries(console, discs_only=discs_only)
        rows = self._disc_drive_entries(console, discs_only=True)
        for folder in added:
            rows.append((f"[DIR] {os.path.basename(folder.rstrip(chr(92) + '/')) or folder}", folder))
        return rows

    def _set_disc_last_dir(self, console, folder):
        setattr(self, "dvd_last_dir" if console == "DVD" else "cd_last_dir", folder)

    def _without_ignored(self, console, entries):
        """The list without what the Media Organizer was told to IGNORE: a console's games by name, the DVD player's videos and backup folders and the CD player's CD folders by place; the back and drive rows always stay."""
        # WARNING: owner 2026-12-10: "the hide is to hide it from this list and the retro tv emulator list" (the Organizer's IGNORE, assets/data/ignored_media.json).
        try:
            main = resolve_main_dir()
            hidden = _ignored_media.hidden_check(main)
            kept = []
            for shown, path in entries:
                if not path or str(shown).startswith(("[..", "[DRIVE]", "[DVD]", "[CD]", COVER_BACK_ROW)):
                    kept.append((shown, path))
                elif hidden(path):
                    # WARNING: owner 2026-12-12: a hidden folder hides everything in it
                    continue
                elif console in DISC_CONSOLES or str(shown).startswith("[DIR]"):
                    kept.append((shown, path))
                elif not _ignored_media.game_ignored(main, console, _game_library.clean_rom_name(os.path.splitext(os.path.basename(str(path)))[0])):
                    kept.append((shown, path))
            return kept
        except Exception as ignore_error:
            _log_swallowed("ExternalGameDeck._without_ignored: reading the ignored list", ignore_error)
            return entries

    def _disc_drive_entries(self, console, discs_only=False):
        """This PC for a disc console: each drive, an optical drive by its disc ([DVD] for a video DVD on the DVD player, [CD] for an audio CD on the CD player, its letter as a [DRIVE] to open for a data disc of videos or music, or while Windows is still reading a disc put in); with discs_only just the discs (no [DRIVE] for a data disc in Cover Art mode: its videos or CDs join the cover list)."""
        out = []
        cover = self._disc_cover_mode(console)
        for drive in self._get_windows_drives():
            if is_optical_drive_root(drive):
                info = get_disc_info(drive)
                letter = drive.rstrip("\\")
                if console == "DVD" and info.get("has_video_ts"):
                    out.append((f"[DVD] {info.get('label') or 'DVD Drive'} ({letter})", drive))
                elif console == "CD" and info.get("has_audio"):
                    # WARNING: owner 2026-12-09: "when you put something in a optical drive it has a saved name of some kind ... use those names": the disc's own label, else the album the Media Organizer looked up, else only the drive letter.
                    _name = info.get("label") or info.get("cd_name") or ""
                    out.append((f"[CD] {_name} ({letter})" if _name else f"[CD] ({letter})", drive))
                elif not cover and (info.get("reading") or info.get("has_video_files" if console == "DVD" else "has_music_files")):
                    # WARNING: owner 2026-12-11 ("i would pop in a dvd and it would show up as a drive letter in the dvd channel 03 video picker. no it does not"): a disc being read (Windows took 12 s in send_logs9) or a data disc of videos or music shows by its drive letter, as it did before, and opens like a folder.
                    out.append((f"[DRIVE] {drive}", drive))
            elif not discs_only and self._drive_has_playable(console, drive):
                # WARNING: owner 2026-12-10: "video only needs to find videos, dvd backups, and dvd in optical drive and music only needs to find cd backups or cd in optical drive": an optical drive shows only with its disc ([DVD] or [CD] above), and a drive only when something the player plays was found on it.
                out.append((f"[DRIVE] {drive}", drive))
        return out

    def _drive_has_playable(self, console, drive):
        """True while a drive may hold something the DVD or CD player plays: its last answer (kept DISC_DRIVE_CONTENT_SECONDS), else True while the first look runs in the background; a drive found to hold nothing leaves This PC at once."""
        if not hasattr(self, "_disc_drive_content"):
            self._disc_drive_content, self._disc_drive_looking, self._disc_drives_stale = {}, set(), False
        key = (console, str(drive).upper())
        hit = self._disc_drive_content.get(key)
        if hit is not None and time.monotonic() - hit[1] < float(getattr(_gov, "DISC_DRIVE_CONTENT_SECONDS", 600.0)):
            return hit[0]
        if key not in self._disc_drive_looking:
            self._disc_drive_looking.add(key)
            exts = set(ROM_EXTENSIONS.get(console, []))

            def _look():
                try:
                    found = self._dvd_folder_has_content_live(drive, exts, limit=getattr(_gov, "DISC_DRIVE_LOOK_MAX_ENTRIES", 200000))
                except Exception as look_error:
                    log.info("[%s LIST] %s could not be looked through: %s", console, drive, look_error)
                    found = True
                was = self._disc_drive_content.get(key)
                self._disc_drive_content[key] = (found, time.monotonic())
                self._disc_drive_looking.discard(key)
                if (was is None or was[0]) != found:
                    self._disc_drives_stale = True
            job_manager.start("DiscDriveLook", _look, lane="drive")
        return True if hit is None else hit[0]

    def _cover_top(self, console, folder):
        """True when folder is the top of a disc console's cover list: "" (every drive as folder cards, or the folders added)"""
        return not folder

    def _cover_parent(self, console, folder):
        """where the back card of a cover list folder goes: the list's top leaves it (COVER_LEAVE); an added folder or a drive goes back to the top; any other folder to the one it is in"""
        if self._cover_top(console, folder):
            return COVER_LEAVE
        if self._is_added_disc_folder(console, folder):
            return ""
        parent = os.path.dirname(str(folder).rstrip("\\/"))
        if not parent or parent == str(folder).rstrip("\\/"):
            return ""
        return parent + "\\" if parent.endswith(":") else parent

    def _cover_disc_rows(self, console):
        """the discs in the drives for the cover list's top, shown last: a video DVD or audio CD as itself, a data disc of videos (music on the CD player) as a folder card"""
        rows = self._disc_drive_entries(console, discs_only=True)
        for root in (self._get_windows_drives() if _WIN else []):
            if _media_listing.is_optical_drive_root(root):
                info = get_disc_info(root)
                if not info.get("has_video_ts") and not info.get("has_audio") and info.get("has_video_files" if console == "DVD" else "has_music_files"):
                    rows.append((f"[DIR] {root}", root))
        return rows

    def _cover_level(self, console, folder):
        """one folder of the cover list: its folders that hold something the player plays (a folder of songs is a CD on the CD player), then its videos (CDs), by name"""
        exts = set(ROM_EXTENSIONS[console])
        dirs, items = [], []
        try:
            with os.scandir(folder) as it:
                scanned = sorted(it, key=lambda e: e.name.lower())
        except OSError as read_error:
            log.info("[%s LIST] %s could not be read for the cover list: %s", console, folder, read_error)
            return []
        for entry in scanned:
            if entry.name.startswith((".", "$")):
                continue
            try:
                is_dir = entry.is_dir()
            except OSError:
                # WARNING: the normal end for one entry the drive would not describe: it is passed over.
                continue
            if is_dir:
                if _media_folders.walk_skips(entry.name):
                    continue
                if console == "CD" and self._folder_has_songs(entry.path, exts):
                    items.append((_cd_audio.album_name(entry.path), entry.path))
                elif self._dvd_folder_has_content(entry.path, exts, console):
                    dirs.append((f"[DIR] {entry.name}", entry.path))
            elif console == "DVD" and os.path.splitext(entry.name)[1].lower() in exts and _media_listing.dvd_player_plays(entry.path):
                items.append((os.path.splitext(entry.name)[0], entry.path))
        return dirs + items

    @staticmethod
    def _folder_has_songs(folder, exts):
        """True when music files sit in the folder itself (it is a CD)"""
        try:
            with os.scandir(folder) as it:
                return any(os.path.splitext(e.name)[1].lower() in exts for e in it)
        except OSError:
            # WARNING: the normal end for a folder the drive would not list: it is not a CD.
            return False

    def _disc_cover_entries(self, console, folder):
        """The cover list of one folder: the back card first, then its folders (a folder card each) and its videos or CDs with their covers; at the list's top (the DVD FOLDER or CD FOLDER, or every drive as folder cards with none picked) the discs in the drives come last."""
        rows = [(COVER_BACK_ROW, self._cover_parent(console, folder))]
        if not folder and self._disc_folders(console):
            for added in self._disc_folders(console):
                if _gd_is_drive_responsive(added) and os.path.isdir(added):
                    rows.append((f"[DIR] {os.path.basename(added.rstrip(chr(92) + '/')) or added}", added))
        elif not folder:
            for root in self._get_windows_drives():
                if not _media_listing.is_optical_drive_root(root) and _gd_is_drive_responsive(root) and self._drive_has_playable(console, root):
                    rows.append((f"[DIR] {root}", root))
        else:
            rows += self._cover_level(console, folder)
        if self._cover_top(console, folder):
            rows += self._cover_disc_rows(console)
        return rows

    def _dvd_folder_has_content(self, folder_path, exts, kind=""):
        _memo = _media_listing.listing_dvd_has_content_get(folder_path, kind)
        if _memo is not None:
            return _memo
        _answer = self._dvd_folder_has_content_live(folder_path, exts)
        _media_listing.listing_dvd_has_content_put(folder_path, _answer, kind)
        return _answer

    def _dvd_folder_has_content_live(self, folder_path, exts, limit=None):
        """True when a file the DVD (or CD) player plays sits in the folder or any folder inside it; a folder with none anywhere in it is left off the list."""
        # WARNING: owner 2026-12-09: "ignores all other files and folders without video files in them"; a sub-folder alone no longer counts, only a video somewhere inside it.
        limit = int(limit or getattr(_gov, "LISTING_DVD_LOOK_MAX_ENTRIES", 20000))
        looked = 0
        waiting = [folder_path]
        while waiting:
            folder = waiting.pop()
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        looked += 1
                        if looked > limit:
                            log.info("[DVD LIST] %s: no video in its first %d entries, so it is left off the DVD list", folder_path, limit)
                            return False
                        name = entry.name
                        if name.startswith(("$", ".")):
                            continue
                        try:
                            if entry.is_file():
                                if os.path.splitext(name.lower())[1] in exts and _media_listing.dvd_player_plays(entry.path):
                                    return True
                            elif entry.is_dir() and not scan_skips_folder(name) and not _media_folders.walk_skips(name):
                                # WARNING: owner's logs 2026-12-10: "Access is denied: 'D:\\System Volume Information'", "'C:\\Windows\\WUModels'": the folders that never hold a viewer's videos are not looked in (media_folders.walk_skips, as the Organizer's START SCAN).
                                waiting.append(entry.path)
                        except OSError as _swallowed_error:
                            _log_swallowed("ExternalGameDeck._dvd_folder_has_content_live: reading an entry of %s" % folder, _swallowed_error)
                            continue
            except PermissionError as denied:
                # WARNING: owner's log 2026-12-11: 60 "Access is denied" lines in one second (C:\Windows.old\Users\..., Templates, Start Menu): a folder Windows keeps to itself holds no viewer's videos; it is passed over with a quiet line.
                log.debug("[DVD LIST] %s is Windows' own (access denied), passed over: %s", folder, denied)
                continue
            except OSError as _swallowed_error:
                _log_swallowed("ExternalGameDeck._dvd_folder_has_content_live: os.scandir(%s)" % folder, _swallowed_error)
                continue
        return False

    # ========================================================================
    # SECTION: ROM & core scanning
    # ========================================================================

    def _get_windows_drives(self):
        import ctypes
        drives = []
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            if bitmask & 1:
                drives.append(f"{letter}:\\")
            bitmask >>= 1
        return drives

    def _normalize_rom_title(self, filename):
        """Normalize a rom filename to a duplicate-detection key: strip extension and (region)/[tag] notes, lowercase, collapse whitespace."""
        base = os.path.splitext(os.path.basename(filename))[0]
        key = self._clean_rom_display_name(str(base)).strip().lower()
        disc_match = _DISC_MARKER_RE.search(base)
        if disc_match:
            key = f"{key}|disc{disc_match.group(1)}"
        return key

    def add_manual_roms(self, console, paths):
        """Append file paths to this console's manually-added ROM list."""
        _media_listing.listing_cache_invalidate()
        existing_paths = set(self.console_roms_manual.get(console, []))
        existing_titles = {self._normalize_rom_title(p) for p in existing_paths}

        try:
            rom_dir = self._get_console_rom_dir(console)
            if _gd_is_drive_responsive(rom_dir) and os.path.isdir(rom_dir):
                for entry in os.scandir(rom_dir):
                    if entry.is_file():
                        existing_titles.add(self._normalize_rom_title(entry.name))
        except Exception as _swallowed_error:
            _log_swallowed("ExternalGameDeck.add_manual_roms: rom_dir = self._get_console_rom_dir(console)", _swallowed_error)

        new_paths = []
        skipped = 0
        for p in paths:
            if not p:
                continue
            if p in existing_paths:
                skipped += 1
                continue
            title = self._normalize_rom_title(p)
            if title in existing_titles:
                skipped += 1
                continue
            existing_titles.add(title)
            new_paths.append(p)

        if new_paths:
            self.console_roms_manual.setdefault(console, [])
            self.console_roms_manual[console].extend(new_paths)
        return len(new_paths), skipped

    def bulk_scan_for_roms(self, parent_folder, max_depth=4, progress_cb=None, cancel_cb=None, commit_cb=None):
        """"Scan For Roms": walk `parent_folder` for console-named subfolders and collect their ROMs."""
        # WARNING: owner 2026-12-10 ("adding a folder would scrap roms for each console ... should use the same as when add roms sorts the roms"): the sorting is game_library.find_roms_by_console, the same the Media Organizer's ADD FOLDER uses; only adding them to the consoles' lists is here.
        matches, unresponsive = _game_library.find_roms_by_console(
            parent_folder, max_depth=max_depth, progress_cb=progress_cb, cancel_cb=cancel_cb,
            responsive=_gd_is_drive_responsive, archive_ok=_archive_matches_console, drive_root_of=_gd_drive_root_of)
        if cancel_cb is not None and cancel_cb():
            return {}, []
        if commit_cb is not None and not commit_cb():
            return {}, []
        results = {}
        for console, paths in matches.items():
            n_added, n_skipped = self.add_manual_roms(console, paths)
            if n_added or n_skipped:
                results[console] = (n_added, n_skipped)
        return results, unresponsive

    def bulk_scan_for_bios(self, parent_folder, max_depth=6):
        """"Scan For BIOS": walk `parent_folder` for BIOS files (BIOS_FILE_NAMES) and copy each into its console's BIOS folder (assets/cores/<console>/system); returns ({console: files placed}, unreadable drive roots), and the copies made are left in self.last_scan_copies for the caller to remember."""
        found = {}
        unresponsive_roots = set()

        def _walk(folder, depth):
            if depth > max_depth:
                return
            if not _gd_is_drive_responsive(folder):
                unresponsive_roots.add(_gd_drive_root_of(folder))
                return
            try:
                entries = list(os.scandir(folder))
            except OSError as _swallowed_error:
                _log_swallowed("bulk_scan_for_bios: listing a folder", _swallowed_error)
                return
            for entry in entries:
                try:
                    if entry.is_dir() and not entry.name.startswith((".", "$")):
                        _walk(entry.path, depth + 1)
                    elif entry.is_file():
                        for console, kept_as in bios_file_matches(entry.path):
                            found.setdefault(console, {}).setdefault(kept_as.lower(), (os.path.abspath(entry.path), kept_as))
                except OSError as _swallowed_error:
                    _log_swallowed("bulk_scan_for_bios: reading a folder entry", _swallowed_error)

        _walk(parent_folder, 0)
        self.last_scan_copies = []
        placed = {}
        for console, by_name in found.items():
            for _path, _kept_as in by_name.values():
                try:
                    _kept, _made = copy_tool_into(_path, get_bios_dir_for_console(self.base_dir, console), name=_kept_as)
                except OSError as _copy_error:
                    log.warning(f"[BIOS] {console}: could not copy {_path} into its BIOS folder ({_copy_error})")
                    continue
                placed[console] = placed.get(console, 0) + 1
                if _made:
                    self.last_scan_copies.append(_kept)
        return placed, sorted(r for r in unresponsive_roots if r)

    def _assign_default_cores_after_scan(self, found):
        """Give each console whose remembered core is missing the best core the scan found (PREFERRED_CORE_ORDER), remembered where it sits; returns the consoles set."""
        try:
            cfg = read_emulator_config_file(self.config_path)
        except FileNotFoundError:
            # WARNING: no emulator_config.json yet is normal on a first start; it is written below (owner 2026-11-02: no warning for it).
            cfg = {}
        except Exception as _read_error:
            # WARNING: an unreadable emulator_config.json is never treated as empty here; writing the cores into an empty object replaced every saved controller remap with nothing (owner 2026-11-08).
            log.warning("[CORES] emulator_config.json could not be read, so no core was saved this time: %s", _read_error)
            return set()
        set_now = set()
        for console, paths in found.items():
            if resolve_active_core_path(console, cfg.get(console), self.cores_dir):
                continue
            by_name = {}
            for path in paths:
                by_name.setdefault(os.path.basename(path), path)
            chosen = resolve_preferred_core_filename(console, list(by_name))
            if not chosen:
                continue
            cfg[console] = by_name[chosen]
            set_now.add(console)
            log.info(f"[CORES] {console}: active core set to {by_name[chosen]}")
        changed = bool(set_now)
        if changed:
            try:
                os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
                write_emulator_config_file(self.config_path, cfg)
            except Exception as e:
                log.warning(f"[CORES] Could not save {self.config_path}: {e}")
        return set_now

    def _scan_roms(self, console):
        target_folder = getattr(self, "current_browse_dir", "")

        self._last_live_rescan_ticks = pygame.time.get_ticks()

        is_background = self._scan_is_background
        self._scan_is_background = False

        if console in DISC_CONSOLES and target_folder == "" and not self._disc_cover_mode(console):
            self._set_disc_last_dir(console, "")

        exts = ROM_EXTENSIONS.get(console, [])

        if console in DISC_CONSOLES and target_folder == "" and not self._disc_cover_mode(console):
            self.roms = self._without_failed_drives(self._disc_top_entries(console))
            self.status_msg = ""
            self._scan_pending = False
            if self.roms:
                self.rom_index = min(self.rom_index, len(self.roms) - 1)
            else:
                self.rom_index = 0
            pygame.event.clear(pygame.KEYDOWN)
            return

        self._scan_request_id += 1
        req_id = self._scan_request_id
        with self._scan_lock:
            self._scan_result = None
        self._scan_revalidating = False
        self._scan_path = target_folder
        if not is_background and not _media_listing.is_drive_held(target_folder):
            _cached = _media_listing.listing_cache_get(self._listing_kind(console), target_folder)
            if _cached is not None:
                self.roms = self._without_failed_drives(_cached[0])
                self.status_msg = ""
                self.rom_index = self._first_content_index()
                self.rom_scroll = 0
                self._scan_revalidating = True
                is_background = True
        self._scan_pending = True
        self._scan_started_ticks = pygame.time.get_ticks()
        self._pending_scan_is_background = is_background

        self._scan_thread = job_manager.thread("ScanRomsWorker", self._scan_roms_worker, args=(req_id, console, target_folder, exts), lane="misc", loop=True)
        self._scan_thread.start()

    _ROM_TAG_RE = _game_library.ROM_TAG_RE

    _LIVE_RESCAN_INTERVAL_MS = _gov.GAME_LIVE_RESCAN_INTERVAL_MS

    @classmethod
    def _clean_rom_display_name(cls, name):
        return _game_library.clean_rom_name(name)

    def _listing_kind(self, console):
        """The listing cache's name for a console's lists; a disc console's cover list is kept apart from its file explorer list of the same folder."""
        return "deck:" + str(console) + (":covers" if self._disc_cover_mode(console) else "")

    def _back_entries_for(self, console, target_folder):
        """Returns the way-back line for a folder list (none at the top); it needs no disk access, so a dead folder still has a way out."""
        if console in DISC_CONSOLES:
            if not target_folder or self._disc_cover_mode(console):
                return []
            if self._is_added_disc_folder(console, target_folder):
                # WARNING: owner 2026-12-12: an added folder goes back to the top (the discs and the added folders); nothing above it is looked in.
                return [("[.. BACK TO PREVIOUS FOLDER]", "")]
            if len(os.path.abspath(target_folder).strip("\\")) == 2:
                return [("[.. BACK TO THIS PC]", "")]
            parent_path = os.path.dirname(target_folder.rstrip("\\"))
            if parent_path.endswith(":"):
                parent_path += "\\"
            return [("[.. BACK TO PREVIOUS FOLDER]", parent_path)]
        fallback_root = self._get_console_rom_dir(console)
        if os.path.abspath(target_folder) != os.path.abspath(fallback_root):
            return [("[.. BACK TO PREVIOUS FOLDER]", os.path.dirname(target_folder))]
        return []

    def _manual_entries_for(self, console, target_folder):
        """Returns the manually added ROM entries shown at the top of a console's own ROM folder, then the games sorted out of the folders added in the Media Organizer."""
        manual_entries = []
        if console not in DISC_CONSOLES:
            manual_paths = self.console_roms_manual.get(console, [])
            if manual_paths:
                fallback_root_chk = self._get_console_rom_dir(console)
                if os.path.abspath(target_folder) == os.path.abspath(fallback_root_chk):
                    for p in manual_paths:
                        base_name_only = os.path.splitext(os.path.basename(p))[0]
                        clean_name = self._clean_rom_display_name(str(base_name_only))
                        if not _gd_is_drive_responsive(p):
                            # WARNING: do not call os.path.exists() on an unresponsive drive path (it can block) and do not drop the path from the list.
                            shown = "[OFFLINE] " + clean_name
                            manual_entries.append((shown, p))
                            continue
                        if not os.path.exists(p):
                            shown = "[MISSING] " + clean_name
                            manual_entries.append((shown, p))
                            continue
                        manual_entries.append((clean_name, p))
            # WARNING: owner 2026-12-12 (asked: "Under their console"): the games the Media Organizer sorted out of the folders added there join the console's own list, after the ROMs added by hand.
            fallback_root_chk = self._get_console_rom_dir(console)
            if os.path.abspath(target_folder) == os.path.abspath(fallback_root_chk):
                held = {os.path.normcase(p) for _n, p in manual_entries}
                for p in sorted(_media_folders.game_roms(resolve_main_dir()).get(console, []), key=lambda q: os.path.splitext(os.path.basename(q))[0].lower()):
                    if os.path.normcase(p) in held or os.path.normcase(os.path.dirname(p)) == os.path.normcase(fallback_root_chk):
                        # WARNING: already listed, by hand or from the console's own folder
                        continue
                    held.add(os.path.normcase(p))
                    manual_entries.append((self._clean_rom_display_name(os.path.splitext(os.path.basename(p))[0]), p))
        return manual_entries

    def _one_per_title(self, entries):
        """One row per game title (its file name without its region and dump notes; each disc of a game kept apart), as the Media Organizer lists them: the first one found is kept, and a row whose file is missing or offline gives way to one that is there."""
        # WARNING: owner 2026-12-19 ("i have a bunch of duplicates in my emulator list. one image and one listing per game title with the same name"): the ROMs added by hand, the games sorted out of the Organizer's folders and the console folder's own files were joined by path only, so the same game kept in two places (or as a .zip and a .7z) was listed twice; the Organizer listed it once.
        live = {}
        for shown, path in entries:
            if not str(shown).startswith(("[MISSING] ", "[OFFLINE] ")):
                live.setdefault(self._normalize_rom_title(path), path)
        kept, seen, dropped = [], set(), 0
        for shown, path in entries:
            key = self._normalize_rom_title(path)
            if key in seen or (str(shown).startswith(("[MISSING] ", "[OFFLINE] ")) and key in live):
                dropped += 1
                continue
            seen.add(key)
            kept.append((shown, path))
        # WARNING: the list is made again every few seconds while it is up, so the line is written only when the number left out changes.
        if dropped != getattr(self, "_one_per_title_logged", 0):
            self._one_per_title_logged = dropped
            log.info("[GAMES LIST] %d row(s) left out: another file of the same game title is listed", dropped)
        return kept

    def _scan_roms_worker(self, req_id, console, target_folder, exts):
        roms = []
        status_msg = ""
        status = "ok"

        if self._disc_cover_mode(console):
            # WARNING: owner 2026-12-09: with Cover Art on, the DVD and CD lists are the picked folder's videos or CDs (and the discs in the drives), not a file explorer.
            try:
                if not target_folder:
                    roms = self._disc_cover_entries(console, "")
                    status_msg = "" if roms else f"No files found in: {console}"
                elif _gd_is_drive_responsive(target_folder) and os.path.isdir(target_folder):
                    roms = self._disc_cover_entries(console, target_folder)
                    status_msg = "" if roms else f"No files found in: {console}"
                else:
                    status = "unresponsive" if not _gd_is_drive_responsive(target_folder) else "missing"
                    roms = [(COVER_BACK_ROW, self._cover_parent(console, target_folder))] + self._disc_drive_entries(console, discs_only=True)
                    status_msg = {"unresponsive": "Folder not responding", "missing": "Folder not found"}[status]
                    status = "ok"
            except Exception as cover_list_error:
                log.warning("[%s LIST] the cover list of %s could not be made: %s", console, target_folder, cover_list_error)
                roms, status_msg = [], "Can't read this folder"
            roms = self._without_ignored(console, roms)
            if roms:
                _media_listing.listing_cache_put(self._listing_kind(console), target_folder, roms)
            with self._scan_lock:
                if req_id == self._scan_request_id:
                    self._scan_result = (roms, status_msg, "ok")
            return

        manual_entries = self._manual_entries_for(console, target_folder)

        try:
            if _gd_is_drive_responsive(target_folder) and os.path.exists(target_folder):
                dir_entries = []
                file_entries = []

                if console in DISC_CONSOLES:
                    if self._is_added_disc_folder(console, target_folder):
                        # WARNING: owner 2026-12-12: an added folder goes back to the top
                        dir_entries.append(("[.. BACK TO PREVIOUS FOLDER]", ""))
                    elif len(os.path.abspath(target_folder).strip("\\")) == 2:
                        dir_entries.append(("[.. BACK TO THIS PC]", ""))
                    else:
                        parent_path = os.path.dirname(target_folder.rstrip("\\"))
                        if parent_path.endswith(":"): parent_path += "\\"
                        dir_entries.append(("[.. BACK TO PREVIOUS FOLDER]", parent_path))
                else:
                    fallback_root = self._get_console_rom_dir(console)
                    if os.path.abspath(target_folder) != os.path.abspath(fallback_root):
                        parent_path = os.path.dirname(target_folder)
                        dir_entries.append(("[.. BACK TO PREVIOUS FOLDER]", parent_path))

                with os.scandir(target_folder) as _it:
                    scanned = sorted(_it, key=lambda e: e.name.lower())
                for entry in scanned:
                    name = entry.name
                    full_path = entry.path
                    if name.startswith("$") or name.startswith("."):
                        continue
                    try:
                        is_dir = entry.is_dir()
                    except OSError as _swallowed_error:
                        _log_swallowed("ExternalGameDeck._scan_roms_worker: is_dir = entry.is_dir()", _swallowed_error)
                        continue
                    if is_dir:
                        if console in DISC_CONSOLES:
                            if self._dvd_folder_has_content(full_path, set(exts), console):
                                dir_entries.append((f"[DIR] {name}", full_path))
                        continue
                    base_name_only, ext_only = os.path.splitext(name)
                    ext_str = str(ext_only).lower()
                    if not exts or ext_str in exts:
                        if (console not in DISC_CONSOLES and ext_str in (".zip", ".7z", ".rar")
                                and not _archive_matches_console(full_path, console)):
                            continue
                        _shown_name = (self._clean_rom_display_name(str(base_name_only))
                                       if console not in DISC_CONSOLES else str(base_name_only))
                        file_entries.append((_shown_name, full_path))

                if console == "PSX" and file_entries:
                    cue_stems = {
                        os.path.splitext(os.path.basename(p))[0].lower()
                        for _n, p in file_entries
                        if os.path.splitext(p)[1].lower() == ".cue"
                    }
                    if cue_stems:
                        file_entries = [
                            (n, p) for n, p in file_entries
                            if not (os.path.splitext(p)[1].lower() == ".bin"
                                     and os.path.splitext(os.path.basename(p))[0].lower() in cue_stems)
                        ]

                roms = dir_entries + (self._one_per_title(manual_entries + file_entries) if console not in DISC_CONSOLES else manual_entries + file_entries)
                status_msg = "" if roms else f"No files found in: {console}"
            else:
                status = "unresponsive" if not _gd_is_drive_responsive(target_folder) else "missing"
                roms = self._back_entries_for(console, target_folder) + manual_entries
                status_msg = {"unresponsive": "Folder not responding", "missing": "Folder not found"}[status]
        except Exception as e:
            status = "error"
            roms = self._back_entries_for(console, target_folder) + manual_entries
            status_msg = "Can't read this folder"
            log.warning(f"[GAMEDECK CRITICAL BUG] Directory index scan failed! Error details: {e}")
        else:
            if not os.path.exists(target_folder) and not manual_entries:
                _log_warn_throttled("scan_folder_missing", f"_scan_roms_worker({console}): folder does not exist: "
                      f"{target_folder!r} -- nothing to scan (check the console's ROM folder "
                      f"was actually created / spelled correctly under assets/roms/{console})")

        roms = self._without_ignored(console, roms)
        if status == "ok":
            _media_listing.listing_cache_put(self._listing_kind(console), target_folder, roms)
        with self._scan_lock:
            if req_id == self._scan_request_id:
                self._scan_result = (roms, status_msg, status)

    def _refresh_dvd_root_labels(self):
        """The top of a disc console's list (This PC, or the discs and the folders added): a disc put in or taken out joins or leaves the list (an optical drive is listed only with its disc). The cover list's top shows the discs too: it follows the same way."""
        if self.active_console not in DISC_CONSOLES:
            return
        console = self.active_console
        def _disc_row(row):
            return str(row[0]).startswith(("[DVD] ", "[CD] ")) or (str(row[0]).startswith(("[DRIVE] ", "[DIR] ")) and is_optical_drive_root(row[1]))
        if self._disc_cover_mode(console):
            # WARNING: owner 2026-12-12: the discs in the drives are the last spots of the cover list's top, and nowhere else; one put in or taken out joins or leaves them.
            if not self._cover_top(console, self.current_browse_dir or ""):
                return
            discs = self._cover_disc_rows(console)
            if [row for row in self.roms if _disc_row(row)] != discs:
                self.roms = [row for row in self.roms if not _disc_row(row)] + discs
                self.rom_index = min(self.rom_index, max(0, len(self.roms) - 1))
            return
        if self.current_browse_dir != "":
            return
        # WARNING: owner 2026-12-11: "my dvd in the optical drive no longer shows up"; his log: the drive took over 11 s to answer (GetVolumeInformationW), so the list was made before the disc was known and never took it in.
        fresh = self._without_failed_drives(self._disc_top_entries(console))
        if [row for row in fresh if _disc_row(row)] != [row for row in self.roms if _disc_row(row)]:
            self.roms = fresh
            self.rom_index = min(self.rom_index, max(0, len(self.roms) - 1))

    def _poll_scan_pending(self):
        if getattr(self, "_disc_drives_stale", False):
            self._disc_drives_stale = False
            if (self.active_console in DISC_CONSOLES and getattr(self, "current_browse_dir", "") == ""
                    and not self._disc_cover_mode(self.active_console)):
                self.roms = self._without_failed_drives(self._disc_top_entries(self.active_console))
                self.rom_index = min(self.rom_index, max(0, len(self.roms) - 1))
        if not self._scan_pending:
            return

        with self._scan_lock:
            result = self._scan_result

        if result is not None:
            roms, status_msg, *_rest = result
            status = _rest[0] if _rest else "ok"
            if status != "ok":
                self._scan_pending = False
                self._scan_revalidating = False
                self._push_out_of_list(status, roms)
                return
            roms = self._without_failed_drives(roms)
            is_background = getattr(self, "_pending_scan_is_background", False)
            if self.active_console in DISC_CONSOLES and not self._disc_cover_mode(self.active_console):
                self._set_disc_last_dir(self.active_console, self.current_browse_dir)
            if self._scan_revalidating:
                self._scan_revalidating = False
                self._read_ahead_after_list(roms)

            if is_background:
                old_path = None
                if self.roms and 0 <= self.rom_index < len(self.roms):
                    old_path = self.roms[self.rom_index][1]
                self.roms = roms
                self.status_msg = status_msg
                if not self.roms:
                    self.rom_index = 0
                    self.rom_scroll = 0
                else:
                    new_index = next(
                        (i for i, (_, p) in enumerate(self.roms) if p == old_path),
                        None,
                    )
                    self.rom_index = new_index if new_index is not None \
                        else min(self.rom_index, len(self.roms) - 1)
                    self.rom_scroll = min(self.rom_scroll, max(0, len(self.roms) - 1))
                self._scan_pending = False
                return

            self.roms = roms
            self.status_msg = status_msg
            self.rom_index = self._first_content_index()
            self.rom_scroll = 0
            self._scan_pending = False
            pygame.event.clear(pygame.KEYDOWN)
            return

        elapsed = pygame.time.get_ticks() - self._scan_started_ticks
        if elapsed > self._scan_timeout_ms:
            self._scan_request_id += 1
            self._scan_pending = False
            self._scan_revalidating = False
            pygame.event.clear(pygame.KEYDOWN)
            self._push_out_of_list("unresponsive")

    def _read_ahead_after_list(self, roms):
        """Reads ahead the first sub-folders of the list that just landed."""
        _dirs = [{"type": "dir", "path": p} for (n, p) in roms if p and str(n).startswith("[DIR] ")]
        console = self.active_console
        _media_listing.listing_read_ahead_subfolders(
            self._listing_kind(console), _dirs, lambda path: self._list_for_read_ahead(console, path))

    def _list_for_read_ahead(self, console, path):
        """Builds a folder's list on the read-ahead thread; the same worker the screen uses, run in place."""
        return self._scan_folder_entries(console, path, ROM_EXTENSIONS.get(console, []))

    def _scan_folder_entries(self, console, target_folder, exts):
        """Lists one folder as ROM-list entries and returns (entries, status) without touching the screen's state."""
        if not _gd_is_drive_responsive(target_folder):
            return [], "unresponsive"
        if not os.path.isdir(target_folder):
            return [], "missing"
        entries = self._back_entries_for(console, target_folder)
        file_entries = []
        try:
            with os.scandir(target_folder) as _it:
                scanned = sorted(_it, key=lambda e: e.name.lower())
            for entry in scanned:
                if entry.name.startswith(("$", ".")):
                    continue
                try:
                    is_dir = entry.is_dir()
                except OSError as _swallowed_error:
                    _log_swallowed("ExternalGameDeck._scan_folder_entries: is_dir = entry.is_dir()", _swallowed_error)
                    continue
                if is_dir:
                    if console in DISC_CONSOLES and _media_folders.walk_skips(entry.name):
                        continue
                    if console in DISC_CONSOLES and self._dvd_folder_has_content(entry.path, set(exts), console):
                        entries.append((f"[DIR] {entry.name}", entry.path))
                    continue
                base_name_only, ext_only = os.path.splitext(entry.name)
                if not exts or str(ext_only).lower() in exts:
                    if (console not in DISC_CONSOLES and str(ext_only).lower() in (".zip", ".7z", ".rar")
                            and not _archive_matches_console(entry.path, console)):
                        continue
                    if console == "DVD" and not _media_listing.dvd_player_plays(entry.path):
                        # WARNING: owner 2026-12-11: "why is the dvd player registering a ps2 game as a video": an .iso that is a game disc is left off.
                        continue
                    shown = (self._clean_rom_display_name(str(base_name_only)) if console not in DISC_CONSOLES else str(base_name_only))
                    file_entries.append((shown, entry.path))
        except OSError as e:
            log.warning("[LISTING] _scan_folder_entries(%s): reading %r failed: %s", console, target_folder, e)
            return [], "error"
        if console == "PSX" and file_entries:
            cue_stems = {os.path.splitext(os.path.basename(p))[0].lower() for _n, p in file_entries if os.path.splitext(p)[1].lower() == ".cue"}
            if cue_stems:
                file_entries = [(n, p) for n, p in file_entries
                                if not (os.path.splitext(p)[1].lower() == ".bin" and os.path.splitext(os.path.basename(p))[0].lower() in cue_stems)]
        games = self._manual_entries_for(console, target_folder) + file_entries
        return self._without_ignored(console, entries + (self._one_per_title(games) if console not in DISC_CONSOLES else games)), "ok"

    def _push_out_of_list(self, status, roms=None):
        """A list that did not load: a drive that does not answer is hidden and retested and you are moved out of it; a missing or unreadable folder moves you up one folder; a banner says why."""
        console = self.active_console
        folder = self.current_browse_dir
        if not console:
            return
        if status == "unresponsive":
            _media_listing.hold_drive(folder or self._scan_path)
            self._romlist_error_msg = "Drive not responding"
        else:
            self._romlist_error_msg = "Folder not found" if status == "missing" else "Can't read this folder"
        self._show_game_message(duration_ms=int(float(_gov.LISTING_PUSH_OUT_BANNER_SECONDS) * 1000))
        root_dir = "" if console in DISC_CONSOLES else self._get_console_rom_dir(console)
        if status == "unresponsive" or not folder:
            target = root_dir
        else:
            target = os.path.dirname(folder.rstrip("\\/")) or root_dir
            while (target and target != root_dir and not (_gd_is_drive_responsive(target) and os.path.isdir(target))):
                nxt = os.path.dirname(target)
                if nxt == target:
                    target = root_dir
                    break
                target = nxt
        log.warning("[LISTING] %s list pushed out of %r (%s)", console, folder, status)
        if target == folder:
            _usable_manual = [p for (n, p) in (roms or []) if p and not str(n).startswith(("[..", "[OFFLINE]", "[MISSING]")) and _gd_is_drive_responsive(p)]
            if console not in DISC_CONSOLES and not _usable_manual:
                self.mode = "BROWSE"
                self.roms = []
                self.rom_index = 0
                self.rom_scroll = 0
                return
            self._set_unreadable_list(console, folder, status, roms)
            return
        self.current_browse_dir = target
        self._scan_roms(console)
        self._snap_rom_cursor_if_scan_landed()

    def _set_unreadable_list(self, console, folder, status, roms=None):
        """Keeps a way back, and any manual ROMs the worker found, on screen when there is nowhere higher to go."""
        self.roms = list(roms) if roms else self._back_entries_for(console, folder)
        self.status_msg = {"unresponsive": "Folder not responding", "missing": "Folder not found"}.get(status, "Can't read this folder")
        self.rom_index = 0
        self.rom_scroll = 0

    def _poll_live_rescan(self):
        if self._scan_pending or not self.active_console:
            return
        now = pygame.time.get_ticks()
        if now - self._last_live_rescan_ticks < self._LIVE_RESCAN_INTERVAL_MS:
            return
        self._scan_is_background = True
        self._scan_roms(self.active_console)

    def _activate_romlist_arrow(self):
        if len(self.consoles) > 1:
            delta = -1 if self.romlist_arrow_sel == "up" else 1
            self._cycle_console(delta)
            console = self.consoles[self.console_index]
            self.active_console = console
            self.current_browse_dir = self._disc_start_folder(console) if console in DISC_CONSOLES else self._get_console_rom_dir(console)
            self._scan_roms(console)
            self._snap_rom_cursor_if_scan_landed()

    def _snap_rom_cursor_if_scan_landed(self):
        if not self._scan_pending:
            self.rom_index = self._first_content_index()
            self.rom_scroll = 0

    # ========================================================================
    # SECTION: Launching the selected ROM
    # ========================================================================

    def _launch_selected_rom(self):
        if not self.roms: return
        display_name, full_path = self.roms[self.rom_index]

        if display_name == COVER_BACK_ROW:
            self._cover_back(full_path)
            return

        if display_name == "[.. BACK TO THIS PC]":
            self.current_browse_dir = ""
            self._scan_roms(self.active_console)
            self._snap_rom_cursor_if_scan_landed()
            return

        if display_name == "[.. BACK TO PREVIOUS FOLDER]":
            self.current_browse_dir = full_path
            self._scan_roms(self.active_console)
            self._snap_rom_cursor_if_scan_landed()
            return

        if display_name.startswith("[DVD] "):
            if not self._dvd_launch_blocked_by_drive(full_path):
                self._start_dvd_playback(full_path)
            pygame.event.clear(pygame.KEYDOWN)
            return

        if display_name.startswith("[CD] "):
            if not self._dvd_launch_blocked_by_drive(full_path):
                self._start_cd_playback(full_path)
            pygame.event.clear(pygame.KEYDOWN)
            return

        if (display_name.startswith("[DIR] ") and self.active_console == "DVD"
                and dvd_backup_folder_root(full_path) is not None):
            # WARNING: owner 2026-12-16: a DVD backup (a folder of the disc's files, or folders holding them) opens like a disc in one press and its files are never listed.
            if not self._dvd_launch_blocked_by_drive(full_path):
                self._start_dvd_playback(full_path)
            pygame.event.clear(pygame.KEYDOWN)
            return

        if display_name.startswith("[DRIVE] ") or display_name.startswith("[DIR] "):
            self.current_browse_dir = full_path
            self._scan_roms(self.active_console)
            self._snap_rom_cursor_if_scan_landed()
            return

        console = self.active_console
        if console == "CD":
            if not self._dvd_launch_blocked_by_drive(full_path):
                self._start_cd_playback(full_path)
            pygame.event.clear(pygame.KEYDOWN)
            return
        if console == "DVD":
            if not self._dvd_launch_blocked_by_drive(full_path):
                self._start_dvd_playback(full_path)
            pygame.event.clear(pygame.KEYDOWN)
            return

        if not _gd_is_drive_responsive(full_path):
            self.note_drive_launch_failure(full_path)
            self._romlist_error_msg   = "Drive not responding — can't launch this rom right now"
            self._show_game_message()
            pygame.event.clear(pygame.KEYDOWN)
            return
        if not os.path.exists(full_path):
            self._romlist_error_msg   = "Rom file not found — it may have been moved or deleted"
            self._show_game_message()
            pygame.event.clear(pygame.KEYDOWN)
            return

        _core_dll = self._has_libretro_core(console)
        _use_libretro = bool(_LIBRETRO_AVAILABLE and _core_dll)
        if _use_libretro:
            if (console in BIOS_REQUIRED_CONSOLES and console not in _gov.GAME_BIOS_BUILT_IN_CONSOLES
                    and resolve_active_bios_path(console, self.active_bios.get(console), self.base_dir) is None):
                _blocked = bool(_gov.GAME_NO_BIOS_BLOCKS_LAUNCH)
                log.warning(f"[LIBRETRO] {console}: no BIOS set up -- " + ("not starting the game" if _blocked else "starting with the core's built-in BIOS") + "; pick one with Change Bios")
                self._romlist_error_msg   = (f"No BIOS set up for {console} yet — use Change BIOS" if _blocked
                                             else f"No BIOS set up for {console} yet — using the built-in BIOS, use Change BIOS")
                self._show_game_message()
                if _blocked:
                    pygame.event.clear(pygame.KEYDOWN)
                    return
            self._launch_libretro(console, full_path)
        else:
            if _core_dll and not _LIBRETRO_AVAILABLE:
                log.warning(f"[LIBRETRO DBG] {console}: a core is set up but the game system (libretro_core.py) did not load -- see the log at start-up.")
                self._romlist_error_msg = "The game system did not load — see the log"
            else:
                log.warning(f"[LIBRETRO DBG] {console}: no libretro core -- nothing to launch this ROM with. "
                            f"Check that assets/cores/{console}/ contains a *_libretro.dll (Download Cores puts one there).")
                self._romlist_error_msg = f"No core set up for {console} yet — use Download Cores"
            self._show_game_message()
            pygame.event.clear(pygame.KEYDOWN)

    # ========================================================================
    # SECTION: DVD captions
    # ========================================================================

    def _apply_dvd_captions_state(self, enable, vlc):
        """Turn DVD captions on or off against the given VLC engine, using the subtitle tracks VLC already lists."""
        applied = False
        self.dvd_captions = enable
        if vlc is None:
            return applied
        try:
            if not enable:
                vlc.player.video_set_spu(-1)
                try:
                    vlc._ensure_menu_highlight_spu()
                except Exception as _hl_e:
                    log.warning("DVD captions-off highlight re-check failed: %s", _hl_e)
            else:
                track_ids = self._dvd_caption_spu_ids(vlc)
                if track_ids:
                    vlc.player.video_set_spu(track_ids[0])
                    applied = True
                else:
                    self.dvd_captions = False
        except Exception as e:
            log.warning(f"[DVD CAPTIONS ERROR] {e}")
        return applied

    def _dvd_caption_spu_ids(self, vlc):
        """Ids of the subtitle tracks VLC lists right now, without the off entry."""
        try:
            description = vlc.player.video_get_spu_description()
        except Exception as e:
            log.warning("[DVD CAPTIONS] Could not read VLC's subtitle tracks: %s", e)
            return []
        return [track_id for track_id, _name in (description or []) if track_id != -1]

    def _dvd_caption_flow_new(self, now):
        """Starts the per-title caption state; a video file also starts its caption-source lookup on a thread."""
        flow = {"stage": "fallback", "path": self.dvd_file_path, "started": now,
                "result": None, "slave": None, "deadline": 0, "next": 0, "legacy_tried": False}
        if self.dvd_is_disc_image or not self.dvd_file_path:
            return flow
        flow["stage"] = "lookup"
        job_manager.thread("DVDCaptionsLookup", self._dvd_caption_lookup_job, args=(flow,), lane="caption").start()
        return flow

    @staticmethod
    def _dvd_caption_lookup_job(flow):
        """Thread body: finds where this file's captions come from and stores the answer in the flow."""
        try:
            flow["result"] = resolve_caption_source(flow["path"])
        except Exception as e:
            log.warning("[DVD CAPTIONS] Caption lookup failed for %s: %s", flow["path"], e)
            flow["result"] = {"kind": None, "srt_path": None}

    def _dvd_caption_slave_begin(self, vlc, flow, path, now):
        """Hands a caption file to VLC and starts waiting, without blocking, for its new track to be listed."""
        before = self._dvd_caption_spu_ids(vlc)
        try:
            import vlc as _vlc_mod
            file_uri = 'file:///' + path.replace('\\', '/').lstrip('/')
            vlc.player.add_slave(_vlc_mod.MediaSlaveType.subtitle, file_uri, True)
        except Exception as sub_err:
            _log_warn_throttled("dvd_captions_sidecar", f"[DVD CAPTIONS] Sidecar load error: {sub_err}")
            return False
        flow["slave"] = {"path": path, "before": before,
                         "deadline": now + _gov.DVD_CAPTIONS_TRACK_TIMEOUT_MS,
                         "next": now + _gov.DVD_CAPTIONS_POLL_MS}
        return True

    def _dvd_caption_slave_step(self, vlc, flow, now):
        """Checks once for the track a caption file added; returns "wait", "selected" or "failed"."""
        slave = flow["slave"]
        if now < slave["next"]:
            return "wait"
        slave["next"] = now + _gov.DVD_CAPTIONS_POLL_MS
        added = [t for t in self._dvd_caption_spu_ids(vlc) if t not in slave["before"]]
        if added:
            flow["slave"] = None
            try:
                vlc.player.video_set_spu(added[-1])
            except Exception as e:
                log.warning("[DVD CAPTIONS] Could not select the new track: %s", e)
                flow["stage"] = "fallback"
                return "failed"
            self.dvd_captions = True
            return "selected"
        if now >= slave["deadline"]:
            log.warning("[DVD CAPTIONS] VLC never listed a track for %s; using the old flow",
                        os.path.basename(slave["path"]))
            flow["slave"] = None
            flow["stage"] = "fallback"
            return "failed"
        return "wait"

    def _dvd_caption_source_step(self, vlc, flow, now):
        """Advances the lookup and the choice that follows it; True while it owns the frame, False when the caption search that follows should run."""
        if flow["stage"] == "lookup":
            result = flow["result"]
            if result is None:
                if now - flow["started"] < _gov.DVD_CAPTIONS_LOOKUP_TIMEOUT_MS:
                    return True
                log.warning("[DVD CAPTIONS] Caption lookup for %s took over %d ms; using the old flow",
                            os.path.basename(flow["path"]), _gov.DVD_CAPTIONS_LOOKUP_TIMEOUT_MS)
                flow["stage"] = "fallback"
                return False
            kind = result.get("kind")
            log.info("[DVD CAPTIONS] %s: caption source = %s", os.path.basename(flow["path"]), kind)
            if kind == "baked":
                self._dvd_cap_suppress = {"path": flow["path"],
                                          "until": now + _gov.DVD_CAPTIONS_SUPPRESS_WATCH_MS, "next": 0}
                self.dvd_captions = False
                self._dvd_captions_auto_done = True
                self._dvd_captions_auto_pending = False
                return True
            if kind in ("sidecar", "cache") and result.get("srt_path"):
                if self._dvd_caption_slave_begin(vlc, flow, result["srt_path"], now):
                    flow["stage"] = "sidecar"
                    return True
                flow["stage"] = "fallback"
                return False
            if kind == "embedded":
                flow["stage"] = "embedded"
                flow["deadline"] = now + _gov.DVD_CAPTIONS_TRACK_TIMEOUT_MS
                flow["next"] = 0
            else:
                flow["stage"] = "fallback"
                return False
        if flow["stage"] == "embedded":
            if now < flow["next"]:
                return True
            flow["next"] = now + _gov.DVD_CAPTIONS_POLL_MS
            track_ids = self._dvd_caption_spu_ids(vlc)
            if track_ids:
                try:
                    vlc.player.video_set_spu(track_ids[0])
                except Exception as e:
                    log.warning("[DVD CAPTIONS] Could not select the embedded track: %s", e)
                    flow["stage"] = "fallback"
                    return False
                self.dvd_captions = True
                self._dvd_captions_auto_done = True
                self._dvd_captions_auto_pending = False
                return True
            if now >= flow["deadline"]:
                log.warning("[DVD CAPTIONS] VLC lists no embedded track for %s; using the old flow",
                            os.path.basename(flow["path"]))
                flow["stage"] = "fallback"
                return False
            return True
        return False

    def _dvd_suppress_vlc_subtitles(self, vlc):
        """Keeps VLC's own subtitle track off for a while after a burned-in file starts."""
        state = self._dvd_cap_suppress
        if state is None or vlc is None:
            return
        if not self.dvd_captions_enabled or self.dvd_file_path != state["path"]:
            self._dvd_cap_suppress = None
            return
        now = pygame.time.get_ticks()
        if now > state["until"]:
            self._dvd_cap_suppress = None
            return
        if now < state["next"]:
            return
        state["next"] = now + _gov.DVD_CAPTIONS_SUPPRESS_POLL_MS
        try:
            spu = vlc.player.video_get_spu()
            if spu is not None and spu >= 0:
                vlc.player.video_set_spu(-1)
                log.info("[DVD CAPTIONS] VLC's own subtitle track switched off for %s (burned-in captions)",
                         os.path.basename(state["path"]))
        except Exception as e:
            log.warning("[DVD CAPTIONS] Could not switch VLC's subtitle track off: %s", e)

    def _start_dvd_captions_asr_job(self, video_path):
        """Run background transcription for video_path on a daemon thread and store the result in self._dvd_captions_asr_srt_path and self._dvd_captions_asr_state."""
        # WARNING: never block the render/VLC-callback thread that _maybe_auto_apply_dvd_captions ticks from every frame.
        def _job():
            srt_path = None
            try:
                with _asr_slot(f"dvd_captions({os.path.basename(video_path)})"):
                    srt_path, _reason = generate_captions_via_asr_chunked(
                        video_path, start_sec=getattr(self, "_dvd_resume_seek_seconds", 0) or 0,
                        should_stop=lambda: self.dvd_file_path != video_path,
                    )
            except Exception as e:
                log.warning(f"[DVD CAPTIONS] ASR job failed for {video_path}: {e}")
            finally:
                # WARNING: apply the result only while the same title is still active.
                if self.dvd_file_path == video_path:
                    self._dvd_captions_asr_srt_path = srt_path
                    self._dvd_captions_asr_state = "done"
        job_manager.thread("DVDCaptionsASR", _job, lane="caption").start()

    def _maybe_auto_apply_dvd_captions(self, vlc):
        """Per-frame tick that turns DVD captions on once, shortly after a title starts, when the DVD Captions toggle is on."""
        # WARNING: nothing in this tick may block; it runs every frame on the render thread.
        self._dvd_suppress_vlc_subtitles(vlc)
        if self._dvd_captions_auto_done or not self._dvd_captions_auto_pending:
            self._dvd_cap_flow = None
            return
        if vlc is None or self.dvd_in_menu or not self.dvd_splash_done:
            return
        now = pygame.time.get_ticks()
        flow = self._dvd_cap_flow
        if flow is None:
            flow = self._dvd_cap_flow = self._dvd_caption_flow_new(now)

        if flow["slave"] is not None:
            outcome = self._dvd_caption_slave_step(vlc, flow, now)
            if outcome == "wait":
                return
            if outcome == "selected":
                self._dvd_captions_auto_done = True
                self._dvd_captions_auto_pending = False
                return
        elif self._dvd_caption_source_step(vlc, flow, now):
            return

        if self._dvd_captions_asr_state == "done":
            srt_path = self._dvd_captions_asr_srt_path
            if srt_path and self._dvd_caption_slave_begin(vlc, flow, srt_path, now):
                self._dvd_captions_asr_state = "applying"
                return
            self._dvd_captions_auto_done = True
            self._dvd_captions_auto_pending = False
            return

        # WARNING: owner 2026-11-24: a PC that cannot run live captions still uses a disc's own subtitles and caption files; only captioning from the audio is skipped.
        if (self._dvd_captions_asr_state == "idle"
                and not self.dvd_is_disc_image and self.dvd_file_path and live_captions_allowed()):
            self._dvd_captions_asr_state = "running"
            self._start_dvd_captions_asr_job(self.dvd_file_path)

        if now < self._dvd_captions_auto_next_try:
            return
        if not self._dvd_captions_auto_deadline:
            self._dvd_captions_auto_deadline = now + _gov.DVD_CAPTIONS_TRACK_TIMEOUT_MS
        applied = self._apply_dvd_captions_state(True, vlc)
        if applied:
            self._dvd_captions_auto_done = True
            self._dvd_captions_auto_pending = False
            return
        if not flow["legacy_tried"] and self.dvd_file_path:
            flow["legacy_tried"] = True
            base = os.path.splitext(self.dvd_file_path)[0]
            for sub_ext in ['.srt', '.ass', '.ssa', '.vtt', '.sub', '.smi']:
                candidate = base + sub_ext
                if os.path.exists(candidate):
                    if self._dvd_caption_slave_begin(vlc, flow, candidate, now):
                        return
                    break
        if now >= self._dvd_captions_auto_deadline:
            if self._dvd_captions_asr_state != "running":
                self._dvd_captions_auto_done = True
                self._dvd_captions_auto_pending = False
        else:
            self._dvd_captions_auto_next_try = now + _gov.DVD_CAPTIONS_POLL_MS

    # ========================================================================
    # SECTION: DVD resume position
    # ========================================================================

    def _dvd_resume_save_to_db(self):
        """Persist self.dvd_resume_positions back to db.config + disk."""
        import sys
        main_module = sys.modules.get("__main__")
        db = getattr(main_module, "db", None) if main_module else None
        if db is None:
            return
        db.config["dvd_resume_positions"] = dict(self.dvd_resume_positions)
        try:
            db.save_settings()
        except Exception as e:
            log.warning("Failed to save dvd_resume_positions: %s", e)

    def _dvd_get_resume_seconds(self, video_path):
        """Return the saved resume position in seconds for video_path, or 0 if resume is off, nothing is saved, or it is too close to the start."""
        if not self.dvd_resume_enabled or not video_path:
            return 0
        pos = self.dvd_resume_positions.get(video_path)
        if not pos or pos < 5:
            return 0
        return pos

    def _dvd_save_resume_position(self, video_path, seconds):
        """Record how far video_path got so it can resume; clears any entry when the position is too close to the start."""
        if not video_path:
            return
        if not seconds or seconds < 5:
            self._dvd_clear_resume_position(video_path)
            return
        self.dvd_resume_positions[video_path] = seconds
        self._dvd_resume_save_to_db()

    def _dvd_clear_resume_position(self, video_path):
        if video_path and video_path in self.dvd_resume_positions:
            del self.dvd_resume_positions[video_path]
            self._dvd_resume_save_to_db()

    # ========================================================================
    # SECTION: DVD playback start
    # ========================================================================

    def _start_dvd_playback(self, video_path):
        import sys
        main_module = sys.modules.get("__main__")

        if main_module and hasattr(main_module, "initialize_vlc_on_demand"):
            main_module.initialize_vlc_on_demand()

        vlc = getattr(main_module, "dvd_engine", None)

        if vlc is None:
            log.warning("[GAMEDECK BUG ERROR] Playback blocked: dvd_engine link is currently None!")
            self._romlist_error_msg   = "The video player is not ready yet — try again in a moment"
            self._show_game_message()
            return

        self.vlc_engine = vlc
        self.dvd_file_path = video_path
        self._dvd_resume_seek_seconds = self._dvd_get_resume_seconds(video_path)
        self.mode = "DVD_PLAYER"
        self.dvd_playback_active = True

        self.dvd_paused = False
        self.dvd_paused_frame = None
        self.dvd_captions = False
        _dvd_caps_on = bool(self.dvd_captions_enabled) and not _dvd_captions_locked()
        self._dvd_captions_auto_pending = _dvd_caps_on
        self._dvd_captions_auto_done = not _dvd_caps_on
        self._dvd_captions_auto_deadline = 0
        self._dvd_captions_auto_next_try = 0
        self._dvd_captions_asr_state = "idle"
        self._dvd_captions_asr_srt_path = None
        self._dvd_cap_flow = None
        self._dvd_cap_suppress = None
        self.dvd_exit_selection = "No"
        self.dvd_return_menu_confirm = False
        self.dvd_return_menu_selection = "No"
        self.dvd_osd_msg = ""
        self.dvd_osd_until = 0

        self.dvd_is_disc_image = is_dvd_disc_source(video_path)
        self._dvd_find_disc_fixes(video_path)
        self.dvd_in_menu = self.dvd_is_disc_image
        self._dvd_menu_flip_since = 0
        self._dvd_menu_flip_candidate = None
        self._dvd_menu_manual_override = False
        self._dvd_iso_watchdog_armed = False
        self._dvd_iso_watchdog_deadline = 0

        try: vlc.stop()
        except Exception as e:
            log.warning("VLC stop before DVD load screen failed: %s", e)
        try: vlc.clear_frame_buffer()
        except Exception as e:
            log.warning("VLC clear_frame_buffer before DVD load screen failed: %s", e)

        self._dvd_splash_is_video = False
        _dvd_splash_file = self._get_console_splash_path("DVD") if self.dvd_splash_enabled else ""
        if _dvd_splash_file:
            if self._dvd_path_is_video(_dvd_splash_file):
                try:
                    _handed = vlc.play_file_segmented(_dvd_splash_file, 0, gain=1.0)
                    self._dvd_splash_is_video = bool(_handed)
                    if _handed:
                        log.info(f"[DVD] Playing custom splash video: {os.path.basename(_dvd_splash_file)}")
                    else:
                        log.warning("DVD splash video was not accepted by VLC, falling back to default load screen.")
                except Exception as e:
                    log.warning("Failed to start DVD splash video %s: %s", _dvd_splash_file, e)
                    self._dvd_splash_is_video = False

        self.dvd_splash_playing = True
        self.dvd_splash_done = False
        self._dvd_splash_start_time = pygame.time.get_ticks()
        self._dvd_main_ever_played = False
        log.info("[DVD] Showing load screen before starting playback.")

    def _forget_dvd_disc(self):
        self._dvd_disc = _dvd_fixes.NO_DISC
        self._dvd_disc_screen = _dvd_fixes.DiscScreen()
        self._dvd_disc_buttons = None
        self._dvd_disc_look = None
        self._dvd_disc_look_until = 0
        self._dvd_button_screen = None
        self._dvd_button_place = None
        self._dvd_button_before = self._dvd_place_before = self._dvd_turned_from = None
        self._dvd_button_began = self._dvd_button_shows_at = 0.0
        self._dvd_button_clip = 0
        self._dvd_clip_restarted = -1
        self._dvd_button_look_at = 0.0
        self._dvd_subtitles_look_at = 0.0
        self._end_dvd_subtitles()
        self._dvd_point_left = False
        self._dvd_next_pick = 0
        self._dvd_point_at = 0.0
        self._dvd_button_surface = (None, None)
        self._dvd_picture_rect = None
        self._dvd_stills = {}
        self._dvd_still_surface = (None, None)
        self._dvd_moving_look_at, self._dvd_moving, self._dvd_moving_clip, self._dvd_clips_seen = 0, False, (None, None), set()

    def _dvd_find_disc_fixes(self, video_path):
        """Looks up this disc's entry in the DVD fixes, off the main thread (a disc in a drive can take seconds to answer); a disc without an entry has no fix."""
        # WARNING: owner 2026-12-28: "lets start with not letting the changes we make here effect anything but this dvd"
        self._forget_dvd_disc()
        if not self.dvd_is_disc_image:
            return

        look = self._dvd_disc_look = object()

        def _look():
            disc, buttons = _dvd_fixes.disc_at(video_path), None
            if disc.fixes & {_dvd_fixes.BUTTONS_IN_TITLES, _dvd_fixes.DISC_HIGHLIGHT, _dvd_fixes.WHOLE_OVERLAY, _dvd_fixes.DISC_SUBTITLES, _dvd_fixes.DISC_FIRST_BUTTON, _dvd_fixes.CLIP_SKIP, _dvd_fixes.PAGE_TURN, _dvd_fixes.DRAW_STILLS}:
                try:
                    buttons = dvd_buttons.DiscButtons(video_path, _dvd_fixes.WHOLE_OVERLAY in disc.fixes)
                except (OSError, IndexError) as read_error:
                    log.warning("[DVD FIXES] the disc's own buttons could not be read: %s", read_error)
            # WARNING: a slow look of the disc before must not land on the one playing now.
            if self._dvd_disc_look is look:
                self._dvd_disc_screen = _dvd_fixes.DiscScreen(disc)
                self._dvd_disc_buttons = buttons
                self._dvd_disc = disc
                self._dvd_disc_look_until = 0

        self._dvd_disc_look_until = pygame.time.get_ticks() + _gov.DVD_DISC_LOOK_TIMEOUT_MS
        job_manager.start("DvdDiscFixes", _look, lane="drive", loop=True)

    def dvd_video_is_playing(self):
        """True while the DVD player shows a video: the disc's movie, or a clip in its menu area that has not played before since the last key or button. A still menu, and a menu whose clip plays round and round, are not."""
        # WARNING: owner 2026-12-30 ("i dont want it going off when a video is playing"): everything in a disc's menu area counted as a menu for the screen saver, and many discs play their openings and whole games there.
        if not self.dvd_playback_active or self.dvd_paused or self.vlc_engine is None:
            return False
        if not self.dvd_in_menu:
            return True
        now = pygame.time.get_ticks()
        if now >= self._dvd_moving_look_at:
            self._dvd_moving_look_at = now + _gov.DVD_MOVING_LOOK_EVERY_MS
            player = self.vlc_engine.player
            clip, at = (player.get_title(), player.get_length()), player.get_time()
            before, was_at = self._dvd_moving_clip
            if clip != before or (at is not None and was_at is not None and at < was_at):
                # WARNING: the clip before has ended or started over: it has been seen.
                self._dvd_clips_seen.add(before)
            self._dvd_moving = clip not in self._dvd_clips_seen and at != was_at
            self._dvd_moving_clip = (clip, at)
        return self._dvd_moving

    def dvd_viewer_is_here(self):
        """A key or a button was pressed: every clip of the disc counts as new again for the screen saver."""
        self._dvd_clips_seen.clear()

    def dvd_buttons_in_titles(self):
        """True while a disc whose fixes send the arrows and Enter to it on its movie titles too is playing."""
        return bool(self.dvd_playback_active and self.dvd_is_disc_image and _dvd_fixes.BUTTONS_IN_TITLES in self._dvd_disc.fixes)

    def dvd_note_vlc_line(self, text):
        """One line of the DVD engine's own VLC log, for a disc with a fix that reads it; nothing for every other disc."""
        if self._dvd_disc.fixes:
            self._dvd_disc_screen.note_line(text)

    def _tend_dvd_disc_screen(self):
        """The fixes that ask VLC for something while the disc plays."""
        state, vlc, fixes = self._dvd_disc_screen, self.vlc_engine, self._dvd_disc.fixes
        if vlc is None:
            return
        _dvd_fixes.flush_vlc_log()
        if _dvd_fixes.SHOW_STILLS in fixes:
            arrow = state.still_move()
            if arrow:
                log.info("[DVD FIXES] the disc waits on a still screen after a clip; pressing %s brings it up", arrow)
                vlc.navigate(arrow)
        if _dvd_fixes.FIRST_BUTTON in fixes:
            arrow = state.first_button_move()
            if arrow:
                vlc.navigate(arrow)
        if self._dvd_disc_buttons is not None:
            self._find_dvd_button_screen(state, vlc)
        if _dvd_fixes.DISC_SUBTITLES in fixes:
            self._follow_dvd_subtitles(state, vlc)
        if state.restart_clip and _dvd_fixes.RESTART_CLIPS in fixes:
            self._restart_dvd_clip(state, vlc)
        if self._dvd_disc_buttons is not None:
            self._pick_dvd_first_button(state, vlc)

    def _end_dvd_subtitles(self):
        """Lets go of the disc's subtitles the app was drawing."""
        if getattr(self, "_dvd_subtitles", None) is not None:
            self._dvd_subtitles.close()
        self._dvd_subtitles = self._dvd_subtitles_of = self._dvd_subtitles_part = None
        self._dvd_subtitles_seen = self._dvd_subtitles_now = 0.0
        self._dvd_subtitles_surface = (None, None)

    def _follow_dvd_subtitles(self, state, vlc):
        """Keeps the disc's subtitles read for the title now playing, and the time the picture is at in it."""
        now, place = time.monotonic(), self._dvd_button_place
        if state.area != dvd_buttons.TITLES:
            if self._dvd_subtitles_of is not None:
                self._end_dvd_subtitles()
            return
        if place is None or self._dvd_button_clip != state.clips:
            return
        if now >= self._dvd_subtitles_look_at:
            self._dvd_subtitles_look_at = now + _dvd_fixes.SUBTITLES_LOOK_EVERY_S
            if vlc.player.video_get_spu() >= 0:
                vlc.player.video_set_spu(-1)
        if self._dvd_subtitles_of != (state.clips, place):
            self._end_dvd_subtitles()
            wanted = self._dvd_subtitles_of = (state.clips, place)
            reader = self._dvd_disc_buttons

            def _follow():
                lines = reader.subtitles(place)
                if lines is not None and self._dvd_subtitles_of is wanted:
                    self._dvd_subtitles = lines
                    lines.follow()

            job_manager.start("DvdSubtitles", _follow, lane="drive", loop=True)
        if self._dvd_subtitles is None or self.dvd_paused:
            return
        part = vlc.player.get_position()
        if part != self._dvd_subtitles_part:
            self._dvd_subtitles_part, self._dvd_subtitles_seen = part, now
        at = self._dvd_subtitles.time_at(max(0.0, part))
        if at is not None:
            # WARNING: VLC tells its place in the disc's half-second steps, a moment ahead of the picture.
            self._dvd_subtitles_now = at + min(now - self._dvd_subtitles_seen, _dvd_fixes.SUBTITLES_COUNT_ON_S) - _dvd_fixes.PICTURE_BEHIND_S

    def _draw_dvd_subtitles(self, screen, target):
        """The disc's subtitle that is up now, for a disc whose fixes have the app draw them."""
        lines, state = self._dvd_subtitles, self._dvd_disc_screen
        if lines is None or state.area != dvd_buttons.TITLES or state.subtitles_off or self._dvd_button_clip != state.clips:
            return
        line = lines.line_at(self._dvd_subtitles_now)
        if line is None:
            return
        left, top, width, height = target
        x, y, wide, high, pixels = line[1]
        x_scale, y_scale = width / lines.size[0], height / lines.size[1]
        key = (self._dvd_subtitles_of, line[0], width, height)
        if self._dvd_subtitles_surface[0] != key:
            made = pygame.image.frombuffer(pixels, (wide, high), "RGBA").convert_alpha()
            self._dvd_subtitles_surface = (key, pygame.transform.smoothscale(made, (max(1, round(wide * x_scale)), max(1, round(high * y_scale)))))
        screen.blit(self._dvd_subtitles_surface[1], (round(left + x * x_scale), round(top + y * y_scale)))

    def _restart_dvd_clip(self, state, vlc):
        """Starts the clip now playing again: VLC drops the pictures of a clip that starts its clock over, and sets its own clock anew at a jump."""
        if _dvd_fixes.LET_CLIP_END in self._dvd_disc.fixes and state.clip_before_still_plays():
            return
        reader = self._dvd_disc_buttons
        if state.cell == 1:
            start = 0.0
        elif reader is None or _dvd_fixes.CLIP_SKIP not in self._dvd_disc.fixes:
            start = None
        elif self._dvd_button_place is None or self._dvd_button_clip != state.clips:
            return
        else:
            start = reader.starts_at(self._dvd_button_place)
        state.restart_clip = False
        if start is None:
            return
        self._dvd_clip_restarted = self._dvd_disc_screen.clips
        log.info("[DVD FIXES] VLC was dropping the clip that just started; it starts again")
        vlc.player.set_position(start)

    def _turn_dvd_page(self, turn):
        """Goes to the next (1) or the previous (-1) page of a story disc; several quick presses turn several pages."""
        reader, place, now = self._dvd_disc_buttons, self._dvd_button_place, pygame.time.get_ticks()
        if reader is None or place is None or self.vlc_engine is None or self._dvd_button_clip != self._dvd_disc_screen.clips \
                or _nav.dvd_skip_blocked(now, getattr(self, "_dvd_skip_cooldown", 0)):
            return
        to = reader.page_at(place, turn)
        if to is None:
            return
        self._dvd_skip_cooldown = now + _nav.DVD_SKIP_COOLDOWN_MS
        self._dvd_turned_from = place if _dvd_fixes.START_AFTER_TURN in self._dvd_disc.fixes and turn > 0 else None
        self.vlc_engine.player.set_position(to)

    def _skip_dvd_clip(self):
        """Goes to the end of the clip now playing; the disc then goes on as it does after it. A screen with a choice on it stays (one button alone is a clip's own "press OK to skip")."""
        reader, place, now = self._dvd_disc_buttons, self._dvd_button_place, pygame.time.get_ticks()
        if reader is None or place is None or self.vlc_engine is None or self._dvd_button_clip != self._dvd_disc_screen.clips \
                or _nav.dvd_skip_blocked(now, getattr(self, "_dvd_skip_cooldown", 0)):
            return
        shown = self._dvd_button_screen
        if shown is not None and _dvd_fixes.COUNT_FROM_DISC in self._dvd_disc.fixes and self._dvd_clip_played_for() < shown.after:
            end = reader.buttons_at(place)
        elif shown is not None and len(shown.buttons) > 1:
            return
        else:
            end = reader.ends_at(place)
        if end is None:
            return
        self._dvd_skip_cooldown = now + _nav.DVD_SKIP_COOLDOWN_MS
        # WARNING: the jump names the same clip anew; it is not a new screen.
        self._dvd_clip_restarted = self._dvd_disc_screen.clips
        self.vlc_engine.player.set_position(end)
        self._set_dvd_osd(">> SKIP")

    def _find_dvd_button_screen(self, state, vlc):
        """Finds which of the disc's button screens is up, for a moment after each clip starts (VLC names the clip a little before its chapter), and has it read off the main thread the first time."""
        now = time.monotonic()
        if now < self._dvd_button_look_at or now - state.began > _dvd_fixes.SCREEN_LOOK_S:
            return
        self._dvd_button_look_at = now + _dvd_fixes.SCREEN_LOOK_EVERY_S
        in_titles = state.area == dvd_buttons.TITLES
        place = state.place(vlc.player.get_title() if in_titles else 0, vlc.player.get_chapter() + 1 if in_titles else 0)
        if place is None:
            return
        if state.clips != self._dvd_button_clip:
            # WARNING: a screen that plays round and round starts over with the button the user picked; only another screen starts on its own first button.
            # WARNING: a clip the app itself jumped in is the same screen still; it is told by its number, as the jump can come before this has seen the clip.
            if self._dvd_button_clip != self._dvd_clip_restarted:
                self._dvd_button_before = self._dvd_button_place
            self._dvd_place_before = self._dvd_button_place
            self._dvd_button_shows_at, self._dvd_button_began = self._dvd_button_began, state.began
            self._dvd_button_clip = state.clips
            self._dvd_button_place = None
        if place == self._dvd_button_place:
            return
        # WARNING: VLC names a menu's still screen seconds before the menu's opening clip is over on screen, so the overlay waits for that clip's own length. A screen that was gone to straight away has no clip to wait for.
        before = self._dvd_button_before
        if before is None or before[:3] != place[:3] or before.cell + 1 != place.cell:
            self._dvd_button_shows_at = 0.0
        self._dvd_button_place, self._dvd_button_screen = place, None
        turned_from = self._dvd_turned_from
        if turned_from is not None and place[:3] != turned_from[:3]:
            self._dvd_turned_from = None
            if place.cell == 1 and place.length >= _dvd_fixes._CLIP_MIN_TICKS:
                self._dvd_clip_restarted = state.clips
                log.info("[DVD FIXES] a page was turned to a new title; it starts again so VLC sets its clock by it")
                vlc.player.set_position(0.0)
        elif turned_from is not None and place.cell != turned_from.cell:
            self._dvd_turned_from = None
        self._dvd_point_left = place != self._dvd_button_before and _dvd_fixes.DISC_FIRST_BUTTON in self._dvd_disc.fixes
        if _dvd_fixes.KEEP_PICK in self._dvd_disc.fixes and before is not None and before[:3] == place[:3] and before.cell + 1 == place.cell:
            self._dvd_point_left = False
        reader = self._dvd_disc_buttons

        draws, stills = _dvd_fixes.DRAW_STILLS in self._dvd_disc.fixes, self._dvd_stills

        def _read():
            screen = reader.screen(place)
            if self._dvd_button_place == place:
                self._dvd_button_screen = screen
            if draws and place not in stills:
                size = screen.size if screen is not None else dvd_buttons.PICTURE_SIZE
                made = _dvd_fixes.decode_still(_media_listing._resolve_ffmpeg_path(), reader.still(place), size)
                while len(stills) >= _dvd_fixes.STILLS_KEPT:
                    stills.pop(next(iter(stills)))
                stills[place] = (made, size) if made else None

        if reader.known(place) and (not draws or place in stills):
            _read()
        else:
            job_manager.start("DvdButtonScreen", _read, lane="drive", loop=True)

    def _note_dvd_button_pressed(self):
        """Keeps the button the disc says the next screen starts on, when pressing the picked button names one."""
        shown, button = self._dvd_button_screen, self._dvd_disc_screen.button
        self._dvd_next_pick = shown.buttons[button - 1].picks if shown is not None and 1 <= button <= len(shown.buttons) else 0

    def _pick_dvd_first_button(self, state, vlc):
        """Points at the button this screen of the disc asks for first, until VLC has it picked; a button the user moved to is left alone."""
        shown, now = self._dvd_button_screen, time.monotonic()
        if not self._dvd_point_left or shown is None or self._dvd_button_clip != state.clips or now < self._dvd_point_at \
                or self._dvd_clip_played_for() < shown.after + _dvd_fixes.PICTURE_BEHIND_S:
            return
        if self._dvd_clip_played_for() > shown.after + _dvd_fixes.POINT_FOR_S:
            self._dvd_point_left = False
            return
        there = 1 <= state.button <= len(shown.buttons)
        asked = shown.first or self._dvd_next_pick
        wanted = asked if 1 <= asked <= len(shown.buttons) else 0 if there else 1
        if not wanted or state.button == wanted:
            self._dvd_point_left, self._dvd_next_pick = False, 0
            return
        left, top, right, bottom = shown.buttons[wanted - 1].box
        self._dvd_point_at = now + _dvd_fixes.POINT_EVERY_S
        _dvd_fixes.point_at(vlc.player, (left + right) // 2, (top + bottom) // 2)
        log.info("[DVD FIXES] this screen starts on button %d; VLC had %d of %d", wanted, state.button, len(shown.buttons))

    def _draw_dvd_still(self, screen, target):
        """The still screen the disc waits on, for a disc whose fixes have the app show it. Returns True when it was drawn."""
        state, place = self._dvd_disc_screen, self._dvd_button_place
        if target is None or self._dvd_button_clip != state.clips:
            return False
        # WARNING: a clip of one picture is shown once the clip before it is over on screen, as VLC names it before that.
        if not state.still and (_dvd_fixes.STILL_CLIPS not in self._dvd_disc.fixes or self._dvd_clip_played_for() < state.clip_before_plays):
            return False
        kept = self._dvd_stills.get(place)
        if not kept:
            return False
        left, top, width, height = target
        key = (place, width, height)
        if self._dvd_still_surface[0] != key:
            made = pygame.image.frombuffer(kept[0], kept[1], "RGB").convert()
            self._dvd_still_surface = (key, pygame.transform.smoothscale(made, (max(1, round(width)), max(1, round(height)))))
        screen.blit(self._dvd_still_surface[1], (round(left), round(top)))
        return True

    def _draw_dvd_overlay(self, screen, target, shown, button):
        """The disc's whole overlay with this button picked, for a disc whose fixes have the app draw it."""
        left, top, width, height = target
        key = (self._dvd_button_place, button, width, height)
        if self._dvd_button_surface[0] != key:
            whole = pygame.Surface(shown.size, pygame.SRCALPHA)
            picked = shown.buttons[button - 1].picture if 1 <= button <= len(shown.buttons) else None
            # WARNING: the picked button's picture takes the place of the overlay under it (no blend), as a DVD player shows it.
            for picture in (shown.overlay, picked):
                if picture is not None:
                    whole.fill((0, 0, 0, 0), (picture[:2], picture[2:4]))
                    whole.blit(pygame.image.frombuffer(picture[4], picture[2:4], "RGBA"), picture[:2])
            self._dvd_button_surface = (key, pygame.transform.smoothscale(whole.convert_alpha(), (max(1, round(width)), max(1, round(height)))))
        screen.blit(self._dvd_button_surface[1], (round(left), round(top)))

    def _draw_dvd_disc_highlight(self, screen, target):
        """The picked button, for a disc whose fixes have the app draw it: the disc's own picture of it, or a white frame."""
        if target is None:
            return
        left, top, width, height = target
        state, shown = self._dvd_disc_screen, self._dvd_button_screen
        still = _dvd_fixes.DRAW_STILLS in self._dvd_disc.fixes and self._draw_dvd_still(screen, target)
        in_title = _dvd_fixes.DISC_HIGHLIGHT in self._dvd_disc.fixes and (state.area == dvd_buttons.TITLES or _dvd_fixes.MENU_HIGHLIGHT in self._dvd_disc.fixes)
        up = shown is not None and self._dvd_button_clip == state.clips and (still or self._dvd_clip_played_for() >= shown.after + _dvd_fixes.PICTURE_BEHIND_S)
        if up and self._dvd_button_shows_at:
            up = time.monotonic() >= self._dvd_button_shows_at + shown.before + _dvd_fixes.PICTURE_BEHIND_S
        if up and shown.overlay is not None:
            self._draw_dvd_overlay(screen, target, shown, state.button)
        elif shown is None:
            self._draw_dvd_subtitles(screen, target)
        elif up and (still or in_title) and 1 <= state.button <= len(shown.buttons):
            picture = shown.buttons[state.button - 1].picture
            if picture is not None:
                key = (self._dvd_button_place, state.button, width, height)
                if self._dvd_button_surface[0] != key:
                    x_scale, y_scale = width / shown.size[0], height / shown.size[1]
                    made = pygame.image.frombuffer(picture[4], picture[2:4], "RGBA").convert_alpha()
                    size = (max(1, round(picture[2] * x_scale)), max(1, round(picture[3] * y_scale)))
                    self._dvd_button_surface = (key, pygame.transform.smoothscale(made, size))
                screen.blit(self._dvd_button_surface[1], (round(left + picture[0] * width / shown.size[0]), round(top + picture[1] * height / shown.size[1])))
        box = state.frame() if _dvd_fixes.FRAME_HIGHLIGHT in self._dvd_disc.fixes else None
        if box is None and up and _dvd_fixes.FRAME_FROM_DISC in self._dvd_disc.fixes and len(shown.buttons) > 1 and 1 <= state.button <= len(shown.buttons):
            picked = shown.buttons[state.button - 1]
            if picked.picture is None:
                x0, y0, x1, y1 = picked.box
                box = (x0 / shown.size[0], y0 / shown.size[1], (x1 - x0) / shown.size[0], (y1 - y0) / shown.size[1])
        if box is None:
            return
        frame = pygame.Rect(round(left + box[0] * width), round(top + box[1] * height), round(box[2] * width), round(box[3] * height))
        thick = max(3, round(height * 0.009))
        pygame.draw.rect(screen, _gov.COLOR_TEXT_WHITE, frame.inflate(thick * 2, thick * 2), thick, border_radius=thick * 2)

    def dvd_vlc_options(self, path):
        """The VLC options of the fixes made for this one disc, and of the Beginning Credits switch; an empty list for every other disc."""
        if not self.dvd_is_disc_image or self.dvd_file_path != path:
            return []
        return _dvd_fixes.vlc_options(self._dvd_disc, self._dvd_from_beginning)

    def _play_dvd_main(self, seek_seconds=0):
        vlc = self.vlc_engine
        if vlc is None or not self.dvd_file_path:
            return
        try:
            log.info(f"[DVD] Now playing main video file: {os.path.basename(self.dvd_file_path)}"
                  + (f" (resuming at {seek_seconds:.1f}s)" if seek_seconds else ""))
            # WARNING: a disc that Resume takes back to its saved place goes there, not to its opening.
            self._dvd_from_beginning = self.dvd_beginning_credits and not seek_seconds
            _gain = 1.0
            if callable(self.dvd_gain_lookup):
                try:
                    _gain = self.dvd_gain_lookup(self.dvd_file_path)
                except Exception as e:
                    log.warning("dvd_gain_lookup failed: %s", e)
            _handed_to_vlc = vlc.play_file_segmented(self.dvd_file_path, seek_seconds, gain=_gain)
            try:
                import sys as _sys
                _main = _sys.modules.get("__main__")
                if _main and getattr(_main, "db", None) is not None:
                    vlc.set_volume(_main.db.config.get("global_volume", 70),
                                   _main.db.config.get("is_muted", False))
            except Exception as _ve:
                log.warning("Applying global volume to DVD engine on launch failed: %s", _ve)
            self.mode = "DVD_PLAYER"
            self.dvd_playback_active = True
            if self.dvd_is_disc_image and _handed_to_vlc:
                self._dvd_iso_watchdog_armed = True
                self._dvd_iso_watchdog_armed_at = pygame.time.get_ticks()
                self._dvd_iso_watchdog_deadline = self._dvd_iso_watchdog_armed_at + self.DVD_ISO_OPEN_TIMEOUT_MS
            else:
                self._dvd_iso_watchdog_armed = False
                if self.dvd_is_disc_image:
                    log.warning("[DVD DEBUG] Disc image but play_file_segmented() reported failure -- watchdog NOT armed.")
        except Exception as e:
            log.warning(f"[DVD] Failed to play {self.dvd_file_path}: {e}")

    def _draw_exit_prompt(self, screen, cx, y, h, title):
        """The Yes / No box over the DVD or CD player (EXIT DVD PLAYER? / EXIT CD PLAYER?), in the theme's colours, always fully opaque."""
        import colorsys
        main_module2  = sys.modules.get("__main__")
        theme_bg_hue  = 220
        theme_ui_hue  = 140
        if main_module2 and hasattr(main_module2, "db"):
            theme_bg_hue  = main_module2.db.config.get("theme_bg_hue", 220)
            theme_ui_hue  = main_module2.db.config.get("theme_ui_hue", 140)

        box_w, box_h = 500, 200
        box_x = cx - box_w // 2
        box_y = y + h // 2 - box_h // 2

        r_bg, g_bg, b_bg = colorsys.hsv_to_rgb(theme_bg_hue / 360.0, 0.85, 0.18)
        r_ui, g_ui, b_ui = colorsys.hsv_to_rgb(theme_ui_hue / 360.0, 0.90, 1.00)
        rgb_bg     = (int(r_bg * 255), int(g_bg * 255), int(b_bg * 255))
        accent_col = (int(r_ui * 255), int(g_ui * 255), int(b_ui * 255))

        # WARNING: "Are You Sure" boxes always render fully opaque, regardless of the menu transparency slider.
        overlay   = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
        overlay.fill((rgb_bg[0], rgb_bg[1], rgb_bg[2], 255))
        screen.blit(overlay, (box_x, box_y))
        pygame.draw.rect(screen, accent_col, (box_x, box_y, box_w, box_h), 2, border_radius=4)

        f_title = _cached_font("Courier New", 22, bold=True)
        f_btn   = _cached_font("Courier New", 17, bold=True)
        f_hint2 = _cached_font("Courier New", 17, bold=True)

        lbl_q = f_title.render(title, True, _gov.COLOR_ARCADE_GOLD)
        screen.blit(lbl_q, (cx - lbl_q.get_width() // 2, box_y + 25))

        btn_y = box_y + 85
        _ui.draw_popup_yes_no(screen, cx, btn_y, self.dvd_exit_selection, True, f_btn, accent_col)
        _ui.draw_key_hint_fitted(screen, [("a", "d"), "SELECT", ("enter",), "CONFIRM"], cx,
                                 box_y + box_h - 35 + f_hint2.get_height() // 2, "Courier New", 17,
                                 _gov.COLOR_GAME_POPUP_HINT, box_w - 20)

    # ========================================================================
    # SECTION: The CD player (owner 2026-12-09)
    # ========================================================================

    def _start_cd_playback(self, source):
        """Plays what was picked on the CD player: a real CD (its drive), a backed-up CD (a folder of music files, from its first song) or one song (its folder, from that song)."""
        songs, first = _cd_audio.songs_for(source)
        if not songs:
            self._romlist_error_msg   = "No songs found"
            self._show_game_message()
            log.info("[CD] nothing to play in %s", source)
            return
        main_module = sys.modules.get("__main__")
        if main_module and hasattr(main_module, "initialize_vlc_on_demand"):
            main_module.initialize_vlc_on_demand()
        dvd = getattr(main_module, "dvd_engine", None)
        vlc_module = sys.modules.get("vlc")
        if dvd is None or vlc_module is None:
            log.warning("[CD] no player: the DVD engine is not made yet")
            self._romlist_error_msg   = "The video player is not ready yet — try again in a moment"
            self._show_game_message()
            return
        if self.cd_player is None or self.cd_player.instance is not dvd.instance:
            if self.cd_player is not None:
                self.cd_player.release()
            import cd_player
            self.cd_player = cd_player.CdPlayer(dvd.instance, vlc_module)
        self.cd_source = source
        _root = _cd_audio.drive_root(source)
        self._cd_disc = _cd_audio.disc_entry(resolve_main_dir(), _root) if _root else {}
        self.cd_order = _cd_audio.PlayOrder(songs, first, self.cd_shuffle, self.cd_song_end)
        self.cd_paused = False
        self._cd_failed_in_a_row = 0
        self._cd_cover_surface = None
        self._cd_cover_key = None
        self._cd_saver = None
        self.dvd_exit_confirm = False
        self.dvd_exit_selection = "No"
        self.dvd_osd_msg = ""
        self.mode = "CD_PLAYER"
        self.cd_playback_active = True
        log.info("[CD] %s: %d song(s), from song %d%s", source, len(songs), first + 1, ", shuffled" if self.cd_shuffle else "")
        if main_module and hasattr(main_module, "_cd_started"):
            try:
                main_module._cd_started(songs)
            except Exception as hook_error:
                log.warning("[CD] the main script's start step failed: %s", hook_error)
        self._cd_play_current()

    def _cd_play_current(self):
        song = self.cd_order.song if self.cd_order else None
        if not song or self.cd_player is None:
            return
        self._cd_song_started_at = pygame.time.get_ticks()
        self.cd_player.play(song)
        # WARNING: owner 2026-12-09: the song's title shows on every SCREEN choice, "same as visualizer channel does" (top-left, the card's two lines, for the first CD_TITLE_SHOWN_MS of each song).
        self.cd_title_text = _cd_audio.title_text(_cd_audio.song_info(song, getattr(self, "_cd_disc", {})), getattr(self, "cd_title", _cd_audio.TITLE_ALL)).upper()
        self._cd_title_until = self._cd_song_started_at + int(_gov.CD_TITLE_SHOWN_MS)
        main_module = sys.modules.get("__main__")
        if main_module and hasattr(main_module, "_set_cd_volume_now"):
            main_module._set_cd_volume_now()

    def _cd_stop(self):
        """Stops the CD and goes back to the list it was picked from."""
        if self.cd_player is not None:
            self.cd_player.stop()
        self.cd_playback_active = False
        self.cd_backgrounded = False
        self.cd_paused = False
        self.dvd_exit_confirm = False
        self.mode = "ROMLIST"
        self._scan_is_background = True
        self._scan_roms("CD")
        log.info("[CD] stopped, back to the list")

    def _cd_tick(self):
        """Each frame while a CD plays: a song that has ended is followed by what Song End says; a CD whose every song fails stops."""
        if not self.cd_playback_active or self.cd_paused or self.cd_player is None or self.cd_order is None:
            return
        if pygame.time.get_ticks() - self._cd_song_started_at < int(_gov.CD_END_CHECK_AFTER_MS):
            return
        if not self.cd_player.ended():
            self._cd_failed_in_a_row = 0
            return
        if self.cd_player.failed():
            self._cd_failed_in_a_row += 1
            log.warning("[CD] %s could not be played", self.cd_order.song)
            if self._cd_failed_in_a_row >= len(self.cd_order.songs):
                self._romlist_error_msg   = "Could not play this CD"
                self._show_game_message()
                self._cd_stop()
                return
        nxt = self.cd_order.after_song_end()
        if nxt is None:
            self._cd_stop()
        else:
            self._cd_play_current()

    def _handle_cd_input(self, key):
        key = self._dvd_translate_key(key)
        _confirm_choice = _nav.deck_confirm_choice(_nav.key_to_direction(key))
        if self.dvd_exit_confirm:
            if _confirm_choice is not None:
                self.dvd_exit_selection = _confirm_choice
                self.dvd_exit_confirm_shown_at = pygame.time.get_ticks()
            elif _nav.is_accept(key):
                if self.dvd_exit_selection == "Yes":
                    self._cd_stop()
                else:
                    self.dvd_exit_confirm = False
            elif _nav.is_back(key):
                self.dvd_exit_confirm = False
            return True
        if _nav.is_back(key):
            self.dvd_exit_confirm = True
            self.dvd_exit_selection = "No"
            self.dvd_exit_confirm_shown_at = pygame.time.get_ticks()
            return True
        if self.cd_player is None or self.cd_order is None:
            return True
        _direction = _nav.key_to_direction(key)
        if _direction == _nav.RIGHT or key == _nav.DVD_KEYBOARD_NEXT_TRACK:
            # WARNING: the arrow keys stay the TV's (channels and volume); A and D, and a keyboard's next / previous track keys, step through the songs.
            self.cd_order.next(wrap=True)
            self.cd_paused = False
            self._cd_play_current()
            self._set_dvd_osd("NEXT SONG")
            return True
        if _direction == _nav.LEFT or key == _nav.DVD_KEYBOARD_PREV_TRACK:
            if self.cd_player.time_ms() > _cd_audio.PREVIOUS_RESTARTS_AFTER_MS:
                self.cd_player.seek_ms(0)
            else:
                self.cd_order.previous()
                self._cd_play_current()
            self.cd_paused = False
            self._set_dvd_osd("PREVIOUS SONG")
            return True
        _transport = _nav.dvd_action(key, remote=True)
        if _transport == _nav.DVD_PLAY_PAUSE or _nav.is_accept(key):
            self.cd_paused = not self.cd_paused
            self.cd_player.pause(self.cd_paused)
            self._set_dvd_osd("PAUSED" if self.cd_paused else "PLAYING")
            return True
        if _transport in (_nav.DVD_FAST_FORWARD, _nav.DVD_REWIND):
            _now = pygame.time.get_ticks()
            if _nav.dvd_skip_blocked(_now, getattr(self, "_dvd_skip_cooldown", 0)):
                return True
            step = 1 if _transport == _nav.DVD_FAST_FORWARD else -1
            self.cd_player.seek_ms(_nav.dvd_tap_seek(step, self.cd_player.time_ms(), self.cd_player.length_ms() if step > 0 else 0))
            self._set_dvd_osd(f">> +{_nav.DVD_SKIP_TAP_MS // 1000}s" if step > 0 else f"<< -{_nav.DVD_SKIP_TAP_MS // 1000}s")
            self._dvd_skip_cooldown = _now + _nav.DVD_SKIP_COOLDOWN_MS
            return True
        return True

    def _cd_theme_colour(self):
        try:
            import colorsys as _cs
            _main = sys.modules.get("__main__")
            _hue = _main.db.config.get("theme_ui_hue", 140) if (_main and getattr(_main, "db", None)) else 140
            r, g, b = _cs.hsv_to_rgb(_hue / 360.0, 0.90, 1.00)
            return int(r * 255), int(g * 255), int(b * 255)
        except Exception as _swallowed_error:
            _log_swallowed("ExternalGameDeck._cd_theme_colour", _swallowed_error)
            return getattr(self, "ui_color", _gov.DEFAULT_THEME["ui"])

    def _cd_cover(self, w, h):
        """The CD's cover fitted inside w x h, or the CD logo when it has none; made once per CD and size."""
        key = (self.cd_source, int(w), int(h))
        if self._cd_cover_key == key:
            return self._cd_cover_surface
        import cover_art
        picture = None
        # WARNING: owner 2026-12-12: a cover may be a pointer to the one shared picture (cover_art.picture_file); cover_art is imported here, as _rom_cover does.
        path = cover_art.picture_file(_cd_audio.cover_path_for(resolve_main_dir(), self.cd_source) or "")
        if path:
            try:
                raw = pygame.image.load(path)
                raw = raw.convert_alpha() if pygame.display.get_surface() is not None else raw
                scale = min(w / float(raw.get_width()), h / float(raw.get_height()))
                picture = pygame.transform.smoothscale(raw, (max(1, int(raw.get_width() * scale)), max(1, int(raw.get_height() * scale))))
            except (pygame.error, OSError, ZeroDivisionError) as load_error:
                _log_warn_throttled("cd_cover_load", "[CD] the cover %s could not be loaded, the CD logo is shown: %s", path, load_error)
        if picture is None:
            picture = self._get_logo("CD", int(h * 0.6))
        self._cd_cover_key, self._cd_cover_surface = key, picture
        return picture

    def _cd_draw_saver(self, screen, rect):
        """Screen Saver: the Channel 03 screen saver picture bouncing round the screen (the main script's own steps)."""
        main_module = sys.modules.get("__main__")
        x, y, w, h = rect
        saver = self._cd_saver
        if saver is None or saver["size"] != (w, h):
            path = os.path.join(self.base_dir, "assets", "images", "screensaver", "ScreenSaver.png")
            try:
                raw = pygame.image.load(path)
                raw = raw.convert_alpha() if pygame.display.get_surface() is not None else raw
            except (pygame.error, OSError) as load_error:
                _log_warn_throttled("cd_saver_load", "[CD] ScreenSaver.png could not be loaded: %s", load_error)
                return
            tw = max(80, int(w * 0.40))
            surf = pygame.transform.smoothscale(raw, (tw, max(1, int(tw * raw.get_height() / max(1, raw.get_width())))))
            vis = main_module._screensaver_visible_rect(surf) if main_module and hasattr(main_module, "_screensaver_visible_rect") else surf.get_rect()
            saver = self._cd_saver = {"size": (w, h), "surf": surf, "vis": vis, "x": (w - surf.get_width()) / 2.0, "y": (h - surf.get_height()) / 2.0,
                                      "vx": 0.8, "vy": 0.6, "at": pygame.time.get_ticks()}
        now = pygame.time.get_ticks()
        dt = min(0.1, max(0.0, (now - saver["at"]) / 1000.0))
        saver["at"] = now
        if main_module and hasattr(main_module, "_screensaver_step") and not self.cd_paused:
            saver["x"], saver["y"], saver["vx"], saver["vy"] = main_module._screensaver_step(saver["x"], saver["y"], saver["vx"], saver["vy"], dt, w, h, saver["vis"])
        screen.blit(saver["surf"], (x + int(saver["x"]), y + int(saver["y"])))

    def _render_cd_player(self, screen, rect):
        """The CD player's screen, as SCREEN says: the cover (the CD logo when it has none), the visualizer, the screen saver or black; then the play marks and the Quit prompt."""
        self._cd_tick()
        x, y, w, h = rect
        screen.fill(_gov.COLOR_SCREEN_BLACK, rect)
        if self.mode != "CD_PLAYER":
            return
        cx = x + w // 2
        if self.cd_screen == _cd_audio.SCREEN_COVER:
            cover = self._cd_cover(w * 0.8, h * 0.8)
            if cover is not None:
                screen.blit(cover, (cx - cover.get_width() // 2, y + h // 2 - cover.get_height() // 2))
        elif self.cd_screen == _cd_audio.SCREEN_VISUALIZER:
            main_module = sys.modules.get("__main__")
            if main_module and hasattr(main_module, "_cd_visualizer_frame"):
                try:
                    main_module._cd_visualizer_frame(screen.subsurface(pygame.Rect(rect).clip(screen.get_rect())), self.cd_order.song if self.cd_order else None,
                                                     (self.cd_player.time_ms() / 1000.0) if self.cd_player else 0.0, self.cd_paused)
                except Exception as vis_error:
                    _log_warn_throttled("cd_visualizer", "[CD] the visualizer could not be drawn: %s", vis_error)
        elif self.cd_screen == _cd_audio.SCREEN_SAVER:
            self._cd_draw_saver(screen, rect)
        now = pygame.time.get_ticks()
        if self.dvd_osd_msg and now < self.dvd_osd_until:
            icon_key = self._DVD_OSD_ICON_MAP.get(self.dvd_osd_msg)
            if icon_key:
                self._draw_dvd_osd_icon(screen, cx, y + h - 94, icon_key, self._cd_theme_colour(), radius=46)
            else:
                f_osd   = _cached_font("Courier New", 44, bold=True)
                osd_lbl = f_osd.render(self.dvd_osd_msg, True, self._cd_theme_colour())
                screen.blit(osd_lbl, (cx - osd_lbl.get_width() // 2, y + h - 120))
        if self.cd_title_text and now < getattr(self, "_cd_title_until", 0):
            main_module = sys.modules.get("__main__")
            if main_module and hasattr(main_module, "_show_cd_title"):
                main_module._show_cd_title(self.cd_title_text, self.cd_screen == _cd_audio.SCREEN_VISUALIZER, self.cd_order.song if self.cd_order else None)
        if self.dvd_exit_confirm:
            self._draw_exit_prompt(screen, cx, y, h, "EXIT CD PLAYER?")

    # ========================================================================
    # SECTION: Core settings & running state
    # ========================================================================

    def reload_emulator_config(self):
        self.emulator_config = self._load_emulator_config()

    def is_process_running(self):
        """Returns True while a libretro core is loaded."""
        return bool(self._libretro_core is not None and self._libretro_core.is_loaded)

    # ========================================================================
    # SECTION: Deck lifecycle: boot & shutdown
    # ========================================================================

    def pre_boot_background_deck(self):
        self.ready_flag = True
        return True

    def shutdown_deck(self):
        if getattr(self, "cd_player", None) is not None:
            self.cd_player.stop()
        self.cd_playback_active = False
        self.active_console = None
        self.mode = "BROWSE"
        self.ready_flag = False
        self._libretro_rom_path = ""
        self.dvd_playback_active  = False
        self.dvd_splash_playing   = False
        self.dvd_splash_done      = False
        self._dvd_splash_is_video = False
        self.dvd_exit_confirm     = False
        self.dvd_return_menu_confirm = False
        self.dvd_paused           = False

    # ========================================================================
    # SECTION: Controller mapping: storage & player slots
    # ========================================================================

    @staticmethod
    def _mapping_key(console, player=1):
        if player is None or player <= 1:
            return f"{console}_mapping"
        return f"{console}_mapping_p{player}"

    def _load_controller_mapping(self, console=None, player=1):
        if console is None:
            console = "GBA"
        cdef    = _get_console_def(console)
        default = dict(cdef["default_map"])
        try:
            cfg_path = resolve_emulator_config_path()
            if os.path.exists(cfg_path):
                data = read_emulator_config_file(cfg_path)
                saved = {}
                if player and player > 1:
                    saved = data.get(self._mapping_key(console, player), {})
                if not saved:
                    saved = data.get(f"{console}_mapping", {})
                if not saved and console == "GBA":
                    saved = data.get("GBA_mapping", {})
                mapping = dict(default)
                for k, v in saved.items():
                    if k == "stick_as_dpad":
                        mapping[k] = bool(v)
                    elif isinstance(v, int):
                        mapping[k] = v
                    elif isinstance(v, str) and v in VK_FROM_NAME:
                        mapping[k] = VK_FROM_NAME[v]
                return mapping
        except Exception as e:
            log.warning(f"[GAMEDECK MAPPING] Load failed for {console} player {player} (using defaults): {e}")
        return default

    @staticmethod
    def _serialise_mapping(mapping):
        """Returns a controller mapping as it is written to the config file: button codes by name, the stick switch as it is."""
        return {k: (v if k == "stick_as_dpad" else VK_NAMES.get(v, v)) for k, v in mapping.items()}

    def set_stick_as_dpad_everywhere(self, value):
        """Sets the L-STICK AS D-PAD switch to value for every console that has one, for every player slot of that console, in one write of the config file; used when All Settings is on and the switch is changed."""
        try:
            cfg_path = resolve_emulator_config_path()
            data = {}
            if os.path.exists(cfg_path):
                data = read_emulator_config_file(cfg_path)
            for console in CONSOLE_ORDER:
                if not console_has_stick_switch(console) or "stick_as_dpad" not in _get_console_def(console)["default_map"]:
                    continue
                for player in range(1, CONSOLE_MAX_PLAYERS.get(console, 4) + 1):
                    mapping = self._load_controller_mapping(console, player)
                    mapping["stick_as_dpad"] = bool(value)
                    serialised = self._serialise_mapping(mapping)
                    data[self._mapping_key(console, player)] = serialised
                    if console == "GBA" and player == 1:
                        data["GBA_mapping"] = serialised
            write_emulator_config_file(cfg_path, data)
            self._gameplay_ctrl_mapping_cache.clear()
            if getattr(self, "_active_mapping_console", None) and "stick_as_dpad" in self.ctrl_mapping:
                self.ctrl_mapping["stick_as_dpad"] = bool(value)
        except Exception as e:
            log.warning(f"[GAMEDECK MAPPING] Setting L-stick as D-pad everywhere failed: {e}")

    def _save_controller_mapping(self, console=None, player=None):
        if console is None:
            console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
        if player is None:
            player = getattr(self, "_active_mapping_player", 1) or 1
        try:
            cfg_path = resolve_emulator_config_path()
            data = {}
            if os.path.exists(cfg_path):
                data = read_emulator_config_file(cfg_path)
            serialised = self._serialise_mapping(self.ctrl_mapping)
            data[self._mapping_key(console, player)] = serialised
            if console == "GBA" and (not player or player <= 1):
                data["GBA_mapping"] = serialised
            write_emulator_config_file(cfg_path, data)
            self._gameplay_ctrl_mapping_cache.get(console, {}).pop(player or 1, None)
        except Exception as e:
            log.warning(f"[GAMEDECK MAPPING] Save failed for {console} player {player}: {e}")

    def _gameplay_ctrl_mapping_for_player(self, console, player_num):
        cache = self._gameplay_ctrl_mapping_cache.setdefault(console, {})
        if player_num not in cache:
            cache[player_num] = self._load_controller_mapping(console, player_num)
        return cache[player_num]

    def _switch_mapping_player(self, player_num, console=None):
        if console is None:
            console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
        self._active_mapping_player = player_num
        self._mapping_player_by_console[console] = player_num
        self.ctrl_mapping = self._load_controller_mapping(console, player_num)
        self.ctrl_mapping_active_btn = None
        self._seq_remap_active = False
        self._ctrl_labels = {}
        self._player_reassign_cancel_if_other(player_num)

    def _player_reassign_cancel_if_other(self, player_num):
        if _reassign_armed_player is not None and _reassign_armed_player != player_num:
            _player_reassign_cancel()

    def _player_slot_pickable(self, player_num, console=None):
        if console is None:
            console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
        if player_num > CONSOLE_MAX_PLAYERS.get(console, 4):
            return False
        if player_num <= 1:
            return True
        return player_is_connected(player_num)

    def start_controller_pick(self, player_num):
        self.start_mapping_reassign(player_num)
        self._pick_flow_pending_player = player_num

    def start_menu_controller_pick(self):
        _menu_reassign_arm()

    def _after_controller_picked(self, player_num):
        slot = _player_slot_of.get(player_num)
        console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
        self._switch_mapping_player(player_num, console)
        if isinstance(slot, int):
            cdef = _get_console_def(console)
            per_console = self._libretro_xinput_map.setdefault(console, {})
            fresh_map = {}
            for xi_bit, btn_name in cdef.get("xinput_map", {}).items():
                fresh_map[btn_name] = xi_bit
            per_console[player_num] = fresh_map
            self._save_libretro_xinput_map(console, player_num)
            log.info(f"[GAMEDECK MULTIPLAYER] Player {player_num}: XInput pad picked -- "
                  f"default layout auto-applied for {console}.")
        else:
            self._pick_layout_popup_player = player_num
            log.info(f"[GAMEDECK MULTIPLAYER] Player {player_num}: non-XInput pad picked -- "
                  f"layout unknown, forcing remap for {console}.")

    def confirm_pick_layout_popup(self):
        player_num = getattr(self, "_pick_layout_popup_player", None)
        self._pick_layout_popup_player = None
        if player_num is not None:
            console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
            self._switch_mapping_player(player_num, console)
            self.start_sequential_remap(console)

    def dismiss_pick_layout_popup(self):
        self._pick_layout_popup_player = None

    def skip_current_remap_button(self):
        if not getattr(self, "_seq_remap_active", False) or self.ctrl_mapping_active_btn is None:
            return
        console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
        cdef    = _get_console_def(console)
        BTN_SEQ = cdef["btn_seq"]
        active  = self.ctrl_mapping_active_btn
        self.ctrl_mapping[active] = 0
        remap_player = getattr(self, "_active_mapping_player", 1) or 1
        self._libretro_xinput_map.setdefault(console, {}).setdefault(
            remap_player, {}).pop(active, None)
        if not hasattr(self, "_ctrl_labels"):
            self._ctrl_labels = {}
        self._ctrl_labels[active] = "---"
        if active in BTN_SEQ:
            idx = BTN_SEQ.index(active)
            if idx + 1 < len(BTN_SEQ):
                self.ctrl_mapping_active_btn = BTN_SEQ[idx + 1]
                self._remap_await_release  = True
                self._remap_last_capture_ts = time.monotonic()
                return
        self._seq_remap_active = False
        self.ctrl_mapping_active_btn = None
        self._save_controller_mapping(console)
        self._save_libretro_xinput_map(console)
        if console == "MENU":
            self._apply_menu_nav_mapping_from_libretro_map()

    def poll_controller_test_lights(self, console=None):
        if self.ctrl_mapping_active_btn is not None or getattr(self, "_seq_remap_active", False):
            self._ctrl_test_lit = set()
            self._ctrl_test_lit_joy = set()
            return
        if self.mapping_reassign_pending():
            self._ctrl_test_lit = set()
            self._ctrl_test_lit_joy = set()
            return
        if not _WIN:
            self._ctrl_test_lit = set()
            self._ctrl_test_lit_joy = set()
            return
        if console is None:
            console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
        player = getattr(self, "_active_mapping_player", 1) or 1
        if player > 1 and not player_is_connected(player):
            self._ctrl_test_lit = set()
            self._ctrl_test_lit_joy = set()
            return
        gp = player1_gpstate() if player == 1 else player_gpstate(player)
        if gp is None:
            self._ctrl_test_lit = set()
            self._ctrl_test_lit_joy = set()
            return

        # WARNING: owner 2026-12-04 ("light up the dot when that button is used in mapping menu when mapping isnt happening"): every held bit lights its button (L3 and R3, the triggers and a DirectInput pad's raw buttons included); the left stick lights the D-pad only while L-STICK AS D-PAD is on, as in a game, and each stick lights its own row.
        btns = _pad_pressed_bits(gp)
        pressed_bits = {1 << i for i in range(64) if btns & (1 << i)}

        STICK_LIGHT_THRESH = stick_axis_threshold_raw(player)
        joy_lit = set()
        if not hasattr(self, "_ctrl_test_lit_dpad_latch"):
            self._ctrl_test_lit_dpad_latch = {}
        _lit_up, _lit_down, _lit_left, _lit_right = _stick_to_dpad_hysteresis(
            gp.sLX, gp.sLY, STICK_LIGHT_THRESH, self._ctrl_test_lit_dpad_latch)
        stick_as_dpad = console_has_stick_switch(console) and bool((getattr(self, "ctrl_mapping", None) or {}).get("stick_as_dpad", False))
        for held, bit, joy in ((_lit_up, _XI_UP, "JoyUp"), (_lit_down, _XI_DOWN, "JoyDown"),
                               (_lit_left, _XI_LEFT, "JoyLeft"), (_lit_right, _XI_RIGHT, "JoyRight")):
            if held:
                joy_lit.add(joy)
                if stick_as_dpad:
                    pressed_bits.add(bit)
        self._ctrl_test_lit_joy = joy_lit

        console_map = self._ensure_xi_map(console, player)
        lit = {btn_name for btn_name, xi_bit in console_map.items()
               if xi_bit in pressed_bits}

        for stick_name, (side, _spot) in _get_console_def(console).get("sticks", {}).items():
            sx, sy = (gp.sLX, gp.sLY) if side == "left" else (gp.sRX, gp.sRY)
            if abs(sx) > STICK_LIGHT_THRESH or abs(sy) > STICK_LIGHT_THRESH:
                lit.add(stick_name)

        if console == "N64":
            if not hasattr(self, "_ctrl_test_lit_cstick_latch"):
                self._ctrl_test_lit_cstick_latch = {}
            _c_up, _c_down, _c_left, _c_right = _stick_to_dpad_hysteresis(
                gp.sRX, gp.sRY, STICK_LIGHT_THRESH, self._ctrl_test_lit_cstick_latch)
            if _c_up:    lit.add("CUp")
            if _c_down:  lit.add("CDown")
            if _c_left:  lit.add("CLeft")
            if _c_right: lit.add("CRight")

        self._ctrl_test_lit = lit

    def start_mapping_reassign(self, player_num):
        _player_reassign_arm(player_num)

    def mapping_reassign_pending(self):
        return _reassign_armed_player is not None or _menu_reassign_armed

    def mapping_reassign_pending_player(self):
        return _reassign_armed_player

    def menu_reassign_pending(self):
        return _menu_reassign_armed

    def poll_menu_reassign(self):
        return _menu_reassign_poll()

    def cancel_any_mapping_reassign(self):
        self._player_reassign_cancel_if_other(-1)
        _menu_reassign_cancel()

    def poll_player_reassign(self):
        result = _player_reassign_poll()
        if result is not None and getattr(self, "_pick_flow_pending_player", None) == result:
            self._pick_flow_pending_player = None
            self._after_controller_picked(result)
        return result

    def refresh_player_slots(self):
        _ensure_player_slots_assigned()

    # ========================================================================
    # SECTION: Controller mapping: UI, clicks & sequential remap
    # ========================================================================

    def render_controller_mapping_ui(self, surface, rect, ui_color=_gov.DEFAULT_THEME["ui"], db=None, console=None):
        if console is None:
            console = "GBA"
        console_label = CONSOLE_LABELS.get(console, console)

        _ensure_player_slots_assigned()
        if getattr(self, "_active_mapping_console", None) != console:
            self._active_mapping_console = console
            remembered_player = self._mapping_player_by_console.get(console, 1)
            if (remembered_player > CONSOLE_MAX_PLAYERS.get(console, 4)
                    or (remembered_player > 1 and not player_is_connected(remembered_player))):
                remembered_player = 1
            self._active_mapping_player = remembered_player
            self._ctrl_map_player_sel = remembered_player
            self.ctrl_mapping = self._load_controller_mapping(console, self._active_mapping_player)
            self.ctrl_mapping_active_btn = None
            self._seq_remap_active = False
            self._ctrl_labels = {}
            self._last_xinput_btns = 0
        elif ((getattr(self, "_active_mapping_player", 1) or 1)
              > CONSOLE_MAX_PLAYERS.get(console, 4)
              or ((getattr(self, "_active_mapping_player", 1) or 1) > 1
                  and not player_is_connected(self._active_mapping_player))):
            self._switch_mapping_player(1, console)
            self._ctrl_map_player_sel = 1
        if console not in self._libretro_xinput_map:
            self._build_default_libretro_xinput_map(console)

        cdef       = _get_console_def(console)
        BTN_SEQ    = cdef["btn_seq"]
        LEFT_BTNS  = cdef["left_btns"]
        RIGHT_BTNS = cdef["right_btns"]
        HOTSPOTS   = cdef["hotspots"]

        x, y, w, h = rect

        _target_x, _target_y, _target_w, _target_h = x, y, w, h
        BASE_W, BASE_H = 996, 525
        _real_surface = surface
        surface = pygame.Surface((BASE_W, BASE_H), pygame.SRCALPHA)
        x, y, w, h = 0, 0, BASE_W, BASE_H

        import colorsys
        _bg_hue = db.config.get("theme_bg_hue", 220) / 360.0 if db is not None else 220 / 360.0
        _br, _bg, _bb = colorsys.hsv_to_rgb(_bg_hue, 0.6, 0.15)
        MIDNIGHT_NAVY = (int(_br * 255), int(_bg * 255), int(_bb * 255))
        _slider_val = db.config.get("menu_opacity", 50) if db is not None else 50
        menu_opacity = int((_slider_val / 100.0) * 255)
        bg_layer = pygame.Surface((w, h), pygame.SRCALPHA)
        bg_layer.fill(MIDNIGHT_NAVY + (menu_opacity,))
        surface.blit(bg_layer, (x, y))

        # WARNING: owner 2026-12-25 ("make sure all new stuff added is respecing our minimum text size for visibility on crt tvs"): no text on this page under MENU_MIN_FONT_PX.
        f_label  = _cached_font("Courier New", 17, bold=True)
        f_small  = _cached_font("Courier New", _gov.MENU_MIN_FONT_PX, bold=True)
        f_title  = _cached_font("Courier New", 22, bold=True)
        f_opt    = _cached_font("Courier New", 19, bold=True)

        title_lbl = f_title.render(f"CONTROLLER MAPPING  —  {console}", True, ui_color)
        surface.blit(title_lbl, (x + w // 2 - title_lbl.get_width() // 2, y + 10))

        content_top = y + 4 + title_lbl.get_height() + 6
        logo_h_tgt = max(110, int(h * 0.36))
        if console == "PSX":
            logo_h_tgt = max(90, int(logo_h_tgt * 0.78))
        logo_surf  = self._get_logo(console, logo_h_tgt)
        f_logo_fallback = None
        lbl_fallback = None
        if logo_surf is not None:
            logo_height = logo_surf.get_height()
        else:
            f_logo_fallback = pygame.font.SysFont("Courier New", logo_h_tgt // 3, bold=True)
            lbl_fallback = f_logo_fallback.render(console_label, True, ui_color)
            logo_height = lbl_fallback.get_height()

        if console == "N64":
            _n64_shift = int(h * 0.05)
            img_y_n64_target = content_top - _n64_shift + logo_height - int(h * 0.15)
            logo_top = content_top - int(h * 0.09)
        else:
            _NONN64_CONTENT_SHIFT = int(h * 0.038)
            if console in ("GG", "GB"):
                _NONN64_CONTENT_SHIFT += int(h * 0.03)
            if console == "MENU":
                _NONN64_CONTENT_SHIFT += int(h * 0.05)
            elif console == "PSX":
                _NONN64_CONTENT_SHIFT -= int(h * 0.017)
            logo_top = content_top - _NONN64_CONTENT_SHIFT

        if logo_surf is not None:
            surface.blit(logo_surf, (x + w // 2 - logo_surf.get_width() // 2, logo_top))
            logo_bottom = logo_top + logo_surf.get_height()
        else:
            surface.blit(lbl_fallback, (x + w // 2 - lbl_fallback.get_width() // 2, logo_top))
            logo_bottom = logo_top + lbl_fallback.get_height()

        if console == "MENU":
            wf_path = os.path.join(self.base_dir, "assets", "images", "Wireframes", "PSX_wireframe.png")
        else:
            wf_path = os.path.join(self.base_dir, "assets", "images", "Wireframes", f"{CONSOLE_LAYOUT_FROM.get(console, console)}_wireframe.png")
        if not os.path.exists(wf_path):
            wf_path = os.path.join(self.base_dir, "assets", "images", "Wireframes", "GBA_wireframe.png")
        if console not in self._wf_surface_cache and os.path.exists(wf_path):
            try:
                raw = pygame.image.load(wf_path).convert_alpha()
                self._wf_surface_cache[console] = raw
                self._wf_tinted_cache[console]     = None
                self._wf_tint_color_cache[console] = None
            except Exception as e:
                log.warning(f"[GAMEDECK MAPPING UI] Could not load wireframe for {console}: {e}")
                self._wf_surface_cache[console] = None

        if console == "N64":
            img_area_h = int(h * 0.46)
            img_area_w = int(w * 0.55)
        elif console == "GG":
            img_area_h = int(h * 0.42)
            img_area_w = int(w * 0.60)
        elif console in ("NES", "GBC", "PSX", "MENU"):
            img_area_h = int(h * 0.39)
            img_area_w = int(w * 0.55)
        elif console == "GB":
            img_area_h = int(h * 0.42)
            img_area_w = int(w * 0.60)
        else:
            img_area_h = int(h * 0.35)
            img_area_w = int(w * 0.50)
        img_x = x + (w - img_area_w) // 2
        if console == "N64":
            img_y = img_y_n64_target
        elif console == "NES":
            img_y = logo_bottom - int(h * 0.05) - int(h * 0.04)
        else:
            img_y = logo_bottom - int(h * 0.05)

        _wf_raw = self._wf_surface_cache.get(console)
        if _wf_raw is not None:
            if self._wf_tint_color_cache.get(console) != ui_color:
                raw = _wf_raw
                aspect = raw.get_width() / raw.get_height()
                th = img_area_h
                tw = int(th * aspect)
                if tw > img_area_w:
                    tw = img_area_w
                    th = int(tw / aspect)
                scaled = pygame.transform.smoothscale(raw, (tw, th))
                tinted = pygame.Surface((tw, th), pygame.SRCALPHA)
                tinted.fill((0, 0, 0, 0))
                try:
                    import numpy as np
                    src_arr  = pygame.surfarray.pixels3d(scaled)
                    src_a    = pygame.surfarray.pixels_alpha(scaled) if scaled.get_flags() & pygame.SRCALPHA else None
                    darkness = (255 - src_arr.mean(axis=2)).astype(np.uint8)
                    out_arr  = pygame.surfarray.pixels3d(tinted)
                    out_a    = pygame.surfarray.pixels_alpha(tinted)
                    r_t, g_t, b_t = ui_color
                    out_arr[:,:,0] = (darkness.astype(np.uint16) * r_t // 255).astype(np.uint8)
                    out_arr[:,:,1] = (darkness.astype(np.uint16) * g_t // 255).astype(np.uint8)
                    out_arr[:,:,2] = (darkness.astype(np.uint16) * b_t // 255).astype(np.uint8)
                    if src_a is not None:
                        out_a[:,:] = (src_a.astype(np.uint16) * darkness // 255).astype(np.uint8)
                    else:
                        out_a[:,:] = darkness
                    del out_arr, out_a, src_arr
                    if src_a is not None:
                        del src_a
                except Exception as _te:
                    _log_warn_throttled("mapping_numpy_tint", f"[GAMEDECK MAPPING] numpy tint unavailable, using blend ({_te})")
                    inv = scaled.copy()
                    inv.fill((255, 255, 255, 255), special_flags=pygame.BLEND_RGBA_SUB)
                    tint_ovl = pygame.Surface((tw, th), pygame.SRCALPHA)
                    tint_ovl.fill((ui_color[0], ui_color[1], ui_color[2], 255))
                    inv.blit(tint_ovl, (0, 0), special_flags=pygame.BLEND_MULT)
                    tinted.blit(inv, (0, 0))
                self._wf_tinted_cache[console]     = tinted
                self._wf_tint_color_cache[console] = ui_color

            tinted_surf = self._wf_tinted_cache[console]
            draw_x = img_x + (img_area_w - tinted_surf.get_width())  // 2
            draw_y = img_y + (img_area_h - tinted_surf.get_height()) // 2
            surface.blit(tinted_surf, (draw_x, draw_y))
            iw = tinted_surf.get_width()
            ih = tinted_surf.get_height()
        else:
            draw_x = img_x
            draw_y = img_y
            iw = img_area_w
            ih = img_area_h
            pygame.draw.rect(surface, _gov.COLOR_GAME_WIREFRAME_MISSING_FILL, (draw_x, draw_y, iw, ih))
            pygame.draw.rect(surface, _gov.COLOR_GAME_WIREFRAME_MISSING_EDGE, (draw_x, draw_y, iw, ih), 2)
            if not hasattr(self, '_wf_fallback_fonts'):
                self._wf_fallback_fonts = (
                    pygame.font.SysFont("Courier New", 18, bold=True),
                    pygame.font.SysFont("Courier New", _gov.MENU_MIN_FONT_PX),
                )
            f_nf_big, f_nf_sml = self._wf_fallback_fonts
            lbl_nf1  = f_nf_big.render("IMAGE NOT FOUND", True, _gov.COLOR_GAME_WIREFRAME_MISSING_TEXT)
            lbl_nf2  = f_nf_sml.render(f"Place {console}_wireframe.png in assets/images/Wireframes/", True, _gov.COLOR_GAME_WIREFRAME_MISSING_HINT)
            surface.blit(lbl_nf1, (draw_x + iw // 2 - lbl_nf1.get_width() // 2, draw_y + ih // 2 - 20))
            surface.blit(lbl_nf2, (draw_x + iw // 2 - lbl_nf2.get_width() // 2, draw_y + ih // 2 + 8))

        wireframe_bottom = draw_y + ih

        _N64_C_BTN_DEFAULT_LABELS = {
            "CUp": "R-Joy U", "CDown": "R-Joy D", "CLeft": "R-Joy L", "CRight": "R-Joy R",
        }

        STICKS = cdef.get("sticks", {})

        def _ctrl_label_for_btn(btn):
            if btn in STICKS:
                return "L-Joy" if STICKS[btn][0] == "left" else "R-Joy"
            _label_player = getattr(self, "_active_mapping_player", 1) or 1
            xi_bit = self._ensure_xi_map(console, _label_player).get(btn)
            if xi_bit is not None:
                return _XI_LABELS.get(xi_bit, f"XI{xi_bit:04X}")
            custom = getattr(self, "_ctrl_labels", {}).get(btn)
            if custom:
                return custom
            if console == "N64" and btn in _N64_C_BTN_DEFAULT_LABELS:
                return _N64_C_BTN_DEFAULT_LABELS[btn]
            return "---"

        left_col_right_edge  = x + int(w * _gov.GAME_MAP_LEFT_COLUMN_EDGE_FRAC)
        right_col_left_edge  = x + int(w * _gov.GAME_MAP_RIGHT_COLUMN_EDGE_FRAC)

        label_h         = int(ih * 0.20) if not LEFT_BTNS else max(int(ih * 0.10), int(ih * 0.96 / max(len(LEFT_BTNS), len(RIGHT_BTNS), 1)))
        label_block_top = draw_y + int(ih * 0.02)

        active_btn = self.ctrl_mapping_active_btn
        seq_running = getattr(self, "_seq_remap_active", False)

        def _btn_screen_pos(btn_name):
            """Hotspot fraction → screen px within the drawn image; None for a button with no place on the picture (a console switch)."""
            if btn_name in STICKS:
                spot = STICKS[btn_name][1]
            else:
                spot = HOTSPOTS.get(btn_name, (0.5, 0.5))
            if spot is None:
                return None
            fx, fy = spot
            return (int(draw_x + fx * iw), int(draw_y + fy * ih))

        # WARNING: owner 2026-12-25 (the minimum text size): a value box is as wide as this page's widest value at MENU_MIN_FONT_PX, never narrower than GAME_MAP_VALUE_BOX_W_PX, so no value is drawn smaller to fit; the stick rows use the same width.
        _page_values = ["..."] + [_ctrl_label_for_btn(b) for b in list(LEFT_BTNS) + list(RIGHT_BTNS)]
        if console == "N64":
            _page_values += ["L-Joy U", "L-Joy D", "L-Joy L", "L-Joy R"]
        PAGE_VAL_BOX_W = max(_gov.GAME_MAP_VALUE_BOX_W_PX,
                             max(f_small.size(str(v))[0] for v in _page_values) + 2 * _gov.GAME_MAP_VALUE_BOX_PAD_PX)

        def _draw_btn_label(btn, right_edge, row_y, align_right=True, fixed_box_x=None):
            is_active = (active_btn == btn)
            hotspot = _btn_screen_pos(btn)
            lit_now = (not is_active) and (btn in getattr(self, "_ctrl_test_lit", ()))

            # WARNING: owner 2026-12-04: a button with no place on the picture (the 2600's Reset and Select, the 7800's Select and Pause switches) has no line or dot, so its name lights instead.
            name_col = _gov.COLOR_ARCADE_GOLD if is_active else (_gov.COLOR_GAME_HOTSPOT_DOT if (lit_now and hotspot is None) else _gov.COLOR_GAME_LABEL_GREY)
            name_surf = f_label.render(btn, True, name_col)
            value_text = "..." if is_active else _ctrl_label_for_btn(btn)

            VAL_BOX_W, VAL_BOX_H = PAGE_VAL_BOX_W, name_surf.get_height() + _gov.GAME_MAP_VALUE_BOX_PAD_PX
            BOX_GAP = _gov.GAME_MAP_VALUE_BOX_GAP_PX

            if align_right:
                box_x  = right_edge - VAL_BOX_W
                name_x = box_x - BOX_GAP - name_surf.get_width()
            else:
                if fixed_box_x is not None:
                    box_x  = fixed_box_x
                    name_x = box_x - BOX_GAP - name_surf.get_width()
                else:
                    name_x = right_edge
                    box_x  = name_x + name_surf.get_width() + BOX_GAP

            name_y = row_y - name_surf.get_height() // 2
            box_y  = row_y - VAL_BOX_H // 2

            surface.blit(name_surf, (name_x, name_y))

            box_bg = _ui.COLOR_GAME_VALUE_BOX_ACTIVE if is_active else _gov.COLOR_GAME_VALUE_BOX
            pygame.draw.rect(surface, box_bg, (box_x, box_y, VAL_BOX_W, VAL_BOX_H), border_radius=4)
            box_border = ui_color if is_active else _gov.COLOR_GAME_VALUE_BOX_EDGE
            pygame.draw.rect(surface, box_border, (box_x, box_y, VAL_BOX_W, VAL_BOX_H), SELECTION_BORDER_WIDTH, border_radius=4)

            val_surf = f_small.render(value_text, True, _gov.COLOR_TEXT_WHITE)
            surface.blit(val_surf, (box_x + VAL_BOX_W // 2 - val_surf.get_width() // 2,
                                     box_y + VAL_BOX_H // 2 - val_surf.get_height() // 2))

            if align_right:
                line_anchor = (right_edge + 4, row_y)
            else:
                line_anchor = (name_x - 4, row_y)
            dim = (ui_color[0] // 4, ui_color[1] // 4, ui_color[2] // 4)
            bright = ui_color if is_active else (ui_color[0] // 2, ui_color[1] // 2, ui_color[2] // 2)
            is_lit = lit_now
            if hotspot is None:
                pass
            elif is_lit:
                pygame.draw.line(surface, _gov.COLOR_GAME_HOTSPOT_LINE, line_anchor, hotspot, 2)
                pygame.draw.circle(surface, _gov.COLOR_GAME_HOTSPOT_DOT, hotspot, 6)
                pygame.draw.circle(surface, _gov.COLOR_GAME_HOTSPOT_DOT, hotspot, 6, 1)
            else:
                pygame.draw.line(surface, dim, line_anchor, hotspot, 2)
                pygame.draw.circle(surface, bright, hotspot, 4 if is_active else 3)

            rect_left   = min(name_x, box_x) - 4
            rect_right  = max(name_x + name_surf.get_width(), box_x + VAL_BOX_W) + 4
            rect_top    = min(name_y, box_y) - 2
            rect_bottom = max(name_y + name_surf.get_height(), box_y + VAL_BOX_H) + 2
            return pygame.Rect(rect_left, rect_top, rect_right - rect_left, rect_bottom - rect_top)

        btn_rects = {}

        for i, btn in enumerate(LEFT_BTNS):
            row_y = label_block_top + i * label_h + label_h // 2
            r = _draw_btn_label(btn, left_col_right_edge, row_y, align_right=True)
            btn_rects[btn] = r

        BOX_GAP = _gov.GAME_MAP_VALUE_BOX_GAP_PX
        right_col_max_name_w = max((f_label.render(b, True, (0, 0, 0)).get_width() for b in RIGHT_BTNS), default=0)
        right_col_box_x = right_col_left_edge + right_col_max_name_w + BOX_GAP

        for i, btn in enumerate(RIGHT_BTNS):
            row_y = label_block_top + i * label_h + label_h // 2
            r = _draw_btn_label(btn, right_col_left_edge, row_y, align_right=False,
                                fixed_box_x=right_col_box_x)
            btn_rects[btn] = r

        joy_block_bottom = wireframe_bottom
        if console == "N64":
            joy_hotspots = cdef.get("joy_hotspots", {})
            joy_labels = {"JoyUp": "Joy Up", "JoyDown": "Joy Down",
                          "JoyLeft": "Joy Left", "JoyRight": "Joy Right"}
            joy_defaults = {"JoyUp": "L-Joy U", "JoyDown": "L-Joy D",
                            "JoyLeft": "L-Joy L", "JoyRight": "L-Joy R"}

            sample_h  = f_label.get_height()
            VAL_BOX_W, VAL_BOX_H = PAGE_VAL_BOX_W, sample_h + _gov.GAME_MAP_VALUE_BOX_PAD_PX
            BOX_GAP   = _gov.GAME_MAP_VALUE_BOX_GAP_PX
            f_joy_dim = (ui_color[0] // 4, ui_color[1] // 4, ui_color[2] // 4)

            row_pitch     = VAL_BOX_H + 10
            # WARNING: must match the sq_size/sq_y math further down.
            _joy_anchor_sq_y   = y + h - 34 - 14
            _joy_block_h       = 2 * VAL_BOX_H + 10
            _map_label_gap     = 14
            _map_label_h       = f_opt.get_height()
            _group_bottom_margin = 26
            _group_h = _joy_block_h + _map_label_gap + _map_label_h
            row_area_top  = max(wireframe_bottom + 8,
                                 (_joy_anchor_sq_y - _group_bottom_margin) - _group_h)
            left_cx  = draw_x + int(0.12 * iw)
            right_cx = draw_x + int(0.88 * iw)

            joy_lit_set = getattr(self, "_ctrl_test_lit_joy", ())

            def _draw_joy_row(jkey, cx, row_idx, box_x):
                row_y = row_area_top + row_idx * row_pitch + VAL_BOX_H // 2
                is_lit = jkey in joy_lit_set
                name_surf = f_label.render(joy_labels[jkey], True, _gov.COLOR_GAME_LABEL_GREY)
                name_x  = box_x - BOX_GAP - name_surf.get_width()
                box_y   = row_y - VAL_BOX_H // 2
                name_y  = row_y - name_surf.get_height() // 2
                surface.blit(name_surf, (name_x, name_y))
                pygame.draw.rect(surface, _gov.COLOR_GAME_VALUE_BOX, (box_x, box_y, VAL_BOX_W, VAL_BOX_H), border_radius=4)
                pygame.draw.rect(surface, _gov.COLOR_GAME_VALUE_BOX_EDGE, (box_x, box_y, VAL_BOX_W, VAL_BOX_H), 2, border_radius=4)
                val_surf = f_small.render(joy_defaults[jkey], True, _gov.COLOR_TEXT_WHITE)
                surface.blit(val_surf, (box_x + VAL_BOX_W // 2 - val_surf.get_width() // 2,
                                         box_y + VAL_BOX_H // 2 - val_surf.get_height() // 2))
                fx, fy = joy_hotspots.get(jkey, (0.5, 0.5))
                hotspot = (int(draw_x + fx * iw), int(draw_y + fy * ih))
                line_anchor = (box_x + VAL_BOX_W // 2, box_y)
                if is_lit:
                    pygame.draw.line(surface, _gov.COLOR_GAME_HOTSPOT_LINE, line_anchor, hotspot, 2)
                    pygame.draw.circle(surface, _gov.COLOR_GAME_HOTSPOT_DOT, hotspot, 6)
                    pygame.draw.circle(surface, _gov.COLOR_GAME_HOTSPOT_DOT, hotspot, 6, 1)
                else:
                    pygame.draw.line(surface, f_joy_dim, line_anchor, hotspot, 2)
                    joy_dot_color = (ui_color[0] // 2, ui_color[1] // 2, ui_color[2] // 2)
                    pygame.draw.circle(surface, joy_dot_color, hotspot, 3)
                return name_y, box_y + VAL_BOX_H

            left_max_w  = max(f_label.render(joy_labels["JoyLeft"],  True, (0,0,0)).get_width(),
                               f_label.render(joy_labels["JoyRight"], True, (0,0,0)).get_width())
            right_max_w = max(f_label.render(joy_labels["JoyUp"],   True, (0,0,0)).get_width(),
                               f_label.render(joy_labels["JoyDown"], True, (0,0,0)).get_width())
            left_box_x  = left_cx  - (left_max_w  + BOX_GAP + VAL_BOX_W) // 2 + left_max_w  + BOX_GAP
            right_box_x = right_cx - (right_max_w + BOX_GAP + VAL_BOX_W) // 2 + right_max_w + BOX_GAP

            _draw_joy_row("JoyLeft",  left_cx,  0, left_box_x)
            _, joy_block_bottom_l = _draw_joy_row("JoyRight", left_cx,  1, left_box_x)
            _draw_joy_row("JoyUp",    right_cx, 0, right_box_x)
            _, joy_block_bottom_r = _draw_joy_row("JoyDown",  right_cx, 1, right_box_x)
            joy_block_bottom = max(joy_block_bottom_l, joy_block_bottom_r)

        wireframe_bottom = joy_block_bottom

        sq_size  = 34
        sq_gap   = 8
        sq_y     = y + h - sq_size - 14
        sq_x0    = x + 16
        is_focused_row = (getattr(self, "_ctrl_map_cursor", 0) == 0)

        if console == "MENU":
            lit = menu_nav_connected()
            fill    = ui_color if lit else _gov.COLOR_GAME_PLAYER_BOX_EMPTY
            txt_col = _gov.COLOR_GAME_PLAYER_TEXT_LIT if lit else _gov.COLOR_GAME_PLAYER_TEXT_OFF
            pygame.draw.rect(surface, fill, (sq_x0, sq_y, sq_size, sq_size), border_radius=6)
            if is_focused_row and not getattr(self, "_ctrl_map_on_pick", False):
                pygame.draw.rect(surface, _gov.COLOR_TEXT_WHITE, (sq_x0, sq_y, sq_size, sq_size), 2, border_radius=6)
            num_surf = f_opt.render("1", True, txt_col)
            surface.blit(num_surf, (sq_x0 + sq_size // 2 - num_surf.get_width() // 2,
                                     sq_y + sq_size // 2 - num_surf.get_height() // 2))
            squares_right_edge = sq_x0 + sq_size
            _mouse_rects = []
        else:
            _mouse_rects = []
            active_player = getattr(self, "_active_mapping_player", 1)
            nav_player    = getattr(self, "_ctrl_map_player_sel", active_player)
            reassign_pending_player = self.mapping_reassign_pending_player()
            max_players = CONSOLE_MAX_PLAYERS.get(console, 4)
            for p in range(1, max_players + 1):
                sq_x = sq_x0 + (p - 1) * (sq_size + sq_gap)
                connected = player_is_connected(p) if p > 1 else True
                is_active = (p == active_player)
                is_navved = (is_focused_row and not getattr(self, "_ctrl_map_on_pick", False)
                             and (p == nav_player))
                is_armed  = (reassign_pending_player == p)
                if is_armed:
                    fill = _ui.COLOR_GAME_PLAYER_BOX_ARMED
                elif is_active:
                    fill = ui_color
                elif connected:
                    fill = _gov.COLOR_GAME_PLAYER_BOX_CONNECTED
                else:
                    fill = _gov.COLOR_GAME_PLAYER_BOX_EMPTY
                txt_col = _gov.COLOR_GAME_PLAYER_TEXT_LIT if (is_active or is_armed) else (
                    _gov.COLOR_GAME_PLAYER_TEXT_CONNECTED if connected else _gov.COLOR_GAME_PLAYER_TEXT_OFF)
                pygame.draw.rect(surface, fill, (sq_x, sq_y, sq_size, sq_size), border_radius=6)
                _mouse_rects.append(((sq_x, sq_y, sq_size, sq_size), {"ctrl_map_cursor": 0, "ctrl_map_player_sel": p, "ctrl_map_on_pick": False}))
                if is_navved:
                    pygame.draw.rect(surface, _gov.COLOR_TEXT_WHITE, (sq_x, sq_y, sq_size, sq_size), 2, border_radius=6)
                num_surf = f_opt.render(str(p), True, txt_col)
                surface.blit(num_surf, (sq_x + sq_size // 2 - num_surf.get_width() // 2,
                                         sq_y + sq_size // 2 - num_surf.get_height() // 2))
            squares_right_edge = sq_x0 + max_players * (sq_size + sq_gap) - sq_gap

        pick_x = squares_right_edge + 8 + sq_gap
        _pick_text_w = f_small.size("PICK CONTROLLER")[0]
        pick_w = max(108, _pick_text_w + 20)
        pick_rect = pygame.Rect(pick_x, sq_y, pick_w, sq_size)
        pick_is_navved = is_focused_row and getattr(self, "_ctrl_map_on_pick", False)
        if console == "MENU":
            pick_pickable = True
        else:
            active_player = getattr(self, "_active_mapping_player", 1)
            nav_player     = getattr(self, "_ctrl_map_player_sel", active_player)
            pick_target    = nav_player if is_focused_row else active_player
            pick_pickable  = self._player_slot_pickable(pick_target)
        pick_col = _gov.COLOR_GAME_PLAYER_TEXT_OFF if not pick_pickable else (ui_color if pick_is_navved else _gov.COLOR_GAME_PLAYER_TEXT_CONNECTED)
        pygame.draw.rect(surface, _gov.COLOR_GAME_PICK_BUTTON, pick_rect, border_radius=6)
        _mouse_rects.append((tuple(pick_rect), {"ctrl_map_cursor": 0, "ctrl_map_on_pick": True}))
        pygame.draw.rect(surface, pick_col, pick_rect, SELECTION_BORDER_WIDTH, border_radius=6)
        pick_lbl = f_small.render("PICK CONTROLLER", True, pick_col)
        surface.blit(pick_lbl, (pick_rect.centerx - pick_lbl.get_width() // 2,
                                 pick_rect.centery - pick_lbl.get_height() // 2))

        cursor = getattr(self, "_ctrl_map_cursor", 0)

        opt_gap    = _gov.GAME_MAP_OPTION_GAP_PX
        gap_top    = wireframe_bottom + _gov.GAME_MAP_OPTIONS_TOP_GAP_PX
        if console == "NES":
            gap_top -= int(h * _gov.GAME_MAP_NES_OPTIONS_LIFT_FRAC)
        if console == "N64":
            opt_y = gap_top
        else:
            opt_y = gap_top + _gov.GAME_MAP_OPTIONS_DROP_PX
        center_x   = x + w // 2

        def _draw_option(idx, label, y_pos, extra_right=None, warn=False):
            is_sel = (cursor == idx)
            col    = _gov.COLOR_GAME_WARNING_TEXT if warn else (ui_color if is_sel else _gov.COLOR_GAME_LABEL_GREY)
            lbl    = f_opt.render(label, True, col)
            lx     = center_x - lbl.get_width() // 2
            if extra_right:
                lx = center_x - (lbl.get_width() + 10 + extra_right.get_width()) // 2

            surface.blit(lbl, (lx, y_pos))
            if extra_right:
                surface.blit(extra_right, (lx + lbl.get_width() + 10, y_pos))
            return pygame.Rect(lx - 5, y_pos - 3,
                               lbl.get_width() + 10 + (10 + extra_right.get_width() if extra_right else 0),
                               lbl.get_height() + 6)

        _reject_ts = getattr(self, "_remap_reject_flash", None)
        _reject_active = (active_btn is not None and _reject_ts is not None
                           and (time.monotonic() - _reject_ts) < 1.5)
        if _reject_active:
            _reject_lbl = getattr(self, "_remap_reject_label", "that button")
            map_label = f"{_reject_lbl} ALREADY MAPPED — press a different button"
        elif seq_running and active_btn and active_btn in BTN_SEQ:
            seq_idx  = BTN_SEQ.index(active_btn)
            total_btns = len(BTN_SEQ)
            map_label = f"MAPPING {seq_idx + 1}/{total_btns}  —  press button for: {active_btn}"
        elif seq_running and active_btn:
            map_label = f"MAPPING  —  press button for: {active_btn}"
        else:
            map_label = "[ MAP CONTROLLER ]"
        _mouse_rects.append((tuple(_draw_option(1, map_label, opt_y, warn=_reject_active)), {"ctrl_map_cursor": 1}))

        if console_has_stick_switch(console):
            sad      = self.ctrl_mapping.get("stick_as_dpad", False)
            sw_bg    = _ui.COLOR_GAME_SWITCH_ON if sad else _ui.COLOR_GAME_SWITCH_OFF
            sw_w, sw_h = 55, 24
            sw_surf  = pygame.Surface((sw_w, sw_h), pygame.SRCALPHA)
            pygame.draw.rect(sw_surf, sw_bg, (0, 0, sw_w, sw_h), border_radius=12)
            handle_x = sw_w - 14 if sad else 14
            pygame.draw.circle(sw_surf, _gov.COLOR_TEXT_WHITE, (handle_x, sw_h // 2), 9)
            _mouse_rects.append((tuple(_draw_option(2, "L-STICK AS D-PAD", opt_y + opt_gap, sw_surf)), {"ctrl_map_cursor": 2}))
            close_idx = 3
        else:
            close_idx = 2

        _close_inset, _close_up, close_w, close_h = _gov.MENU_CLOSE_BUTTON_PLACE
        close_x = x + w - close_w - _close_inset
        close_y = y + h - _close_up
        is_close_sel = (cursor == close_idx)
        pygame.draw.rect(surface, _ui.COLOR_BUTTON_CLOSE, (close_x, close_y, close_w, close_h), border_radius=4)
        _mouse_rects.append(((close_x, close_y, close_w, close_h), {"ctrl_map_cursor": close_idx}))
        if is_close_sel:
            pygame.draw.rect(surface, ui_color, (close_x, close_y, close_w, close_h), SELECTION_BORDER_WIDTH, border_radius=4)
        lbl_close = f_opt.render("Close", True, _gov.COLOR_TEXT_WHITE)
        surface.blit(lbl_close, (close_x + close_w // 2 - lbl_close.get_width() // 2,
                                  close_y + close_h // 2 - lbl_close.get_height() // 2))

        if seq_running and active_btn:
            ctrl_bottom = y + h - 6
            # WARNING: the skip key is the Select action, so the hint shows whatever key Select is remapped to (its picture when it is Enter, its name otherwise).
            _skip_bound = _ui._get_remote_binding(db, "enter")
            _skip_name = "enter" if _skip_bound == pygame.K_RETURN else _ui._remote_key_label(_skip_bound).lower()
            _ui.draw_key_hint(surface, [(_skip_name,), "to skip button", ("esc",), "to cancel remap"], center_x,
                              ctrl_bottom - 14 + f_small.get_height() // 2, f_small, _gov.COLOR_GAME_REMAP_HINT, center=True)

        if _target_w > 0 and _target_h > 0:
            _scaled_panel = pygame.transform.smoothscale(surface, (_target_w, _target_h))
            _real_surface.blit(_scaled_panel, (_target_x, _target_y))
            # WARNING: owner 2026-12-02 ("its not working in the controller remapping"): this page had no mouse targets. While a remap, a button reassign or the pick-layout popup is up, Enter skips or confirms, so the page offers none then.
            if not (seq_running or self.mapping_reassign_pending() or getattr(self, "_pick_layout_popup_player", None) is not None):
                for _m_rect, _m_state in _mouse_rects:
                    _mouse_panel_target(_real_surface, (_target_x, _target_y, _target_w, _target_h), (BASE_W, BASE_H), _m_rect,
                                        dict({"menu_layer": "GAMES_CTRL_MAP"}, **_m_state))

    def start_sequential_remap(self, console=None):
        """Begin the auto-advance sequential remap flow (all buttons in order)."""
        if console is None:
            console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
        cdef    = _get_console_def(console)
        BTN_SEQ = cdef["btn_seq"]
        if not BTN_SEQ:
            log.info(f"[GAMEDECK MAPPING] {console} has no mappable buttons.")
            return
        self._seq_remap_active = True
        self.ctrl_mapping_active_btn = BTN_SEQ[0]
        self._remap_await_release  = True
        self._remap_last_capture_ts = time.monotonic()
        if not hasattr(self, "_ctrl_labels"):
            self._ctrl_labels = {}
        self._remap_used_bits = []
        self._remap_reject_flash = None

    def poll_xinput_for_remap(self, console=None):
        """Capture one physical button from any supported controller backend."""
        if self.ctrl_mapping_active_btn is None:
            return

        if console is None:
            console = getattr(self, "_active_mapping_console", "GBA") or "GBA"
        cdef    = _get_console_def(console)
        BTN_SEQ = cdef["btn_seq"]

        TRIGGER_PRESS_THRESHOLD = _gov.TRIGGER_PRESS_THRESHOLD

        remap_player = getattr(self, "_active_mapping_player", 1) or 1
        gp = player1_gpstate() if remap_player == 1 else player_gpstate(remap_player)

        _remap_diag_snap = (gp.wButtons, gp.bLT, gp.bRT) if gp is not None else None
        if _remap_diag_snap != getattr(self, "_remap_diag_last", "unset"):
            self._remap_diag_last = _remap_diag_snap

        if gp is None:
            return

        is_dinput = getattr(gp, "source", "xinput") == "dinput"
        raw_buttons = int(getattr(gp, "raw_buttons", 0)) if is_dinput else 0
        btns   = gp.wButtons
        cur_lt = gp.bLT >= TRIGGER_PRESS_THRESHOLD
        cur_rt = gp.bRT >= TRIGGER_PRESS_THRESHOLD
        fully_released = (
            (raw_buttons == 0 if is_dinput else btns == 0)
            and not cur_lt and not cur_rt
        )

        if getattr(self, "_remap_await_release", False):
            if fully_released:
                self._remap_await_release = False
                self._last_xinput_btns = 0
                self._last_remap_raw_buttons = 0
                self._last_xinput_lt = False
                self._last_xinput_rt = False
            else:
                self._last_remap_raw_buttons = raw_buttons
            return

        last_btns = getattr(self, "_last_xinput_btns", 0)
        last_raw  = getattr(self, "_last_remap_raw_buttons", 0)
        last_lt   = getattr(self, "_last_xinput_lt", False)
        last_rt   = getattr(self, "_last_xinput_rt", False)
        state_unchanged = (
            (raw_buttons == last_raw if is_dinput else btns == last_btns)
            and cur_lt == last_lt and cur_rt == last_rt
        )
        if state_unchanged:
            return
        self._last_xinput_btns = btns
        self._last_remap_raw_buttons = raw_buttons
        self._last_xinput_lt = cur_lt
        self._last_xinput_rt = cur_rt

        if fully_released:
            return

        pressed_bit = None
        if is_dinput and raw_buttons:
            new_raw = raw_buttons & ~last_raw
            if new_raw:
                low_bit = new_raw & -new_raw
                raw_index = low_bit.bit_length() - 1
                pressed_bit = _di_raw_button_bit(raw_index)

        if pressed_bit is None:
            for bit in (
                _XI_UP, _XI_DOWN, _XI_LEFT, _XI_RIGHT, _XI_START, _XI_BACK,
                _XI_LS, _XI_RS, _XI_LB, _XI_RB, _XI_A, _XI_B, _XI_X, _XI_Y,
            ):
                if btns & bit:
                    pressed_bit = bit
                    break

        if pressed_bit is None:
            if cur_lt and not last_lt:
                pressed_bit = _XI_LT
            elif cur_rt and not last_rt:
                pressed_bit = _XI_RT
        if pressed_bit is None:
            return

        REMAP_CAPTURE_COOLDOWN = _gov.GAME_REMAP_CAPTURE_COOLDOWN_SECONDS
        now = time.monotonic()
        if now - getattr(self, "_remap_last_capture_ts", 0.0) < REMAP_CAPTURE_COOLDOWN:
            return

        active = self.ctrl_mapping_active_btn
        xi_label = _XI_LABELS.get(pressed_bit, f"XI{pressed_bit:04X}")
        if pressed_bit in getattr(self, "_remap_used_bits", []):
            self._remap_reject_flash = time.monotonic()
            self._remap_reject_label = xi_label
            self._remap_await_release = True
            self._remap_last_capture_ts = now
            return

        console_default = cdef["default_map"]
        target_vk = console_default.get(active, 0)
        self.ctrl_mapping[active] = target_vk
        remap_player = getattr(self, "_active_mapping_player", 1) or 1
        self._libretro_xinput_map.setdefault(console, {}).setdefault(
            remap_player, {}
        )[active] = pressed_bit

        if not hasattr(self, "_remap_used_bits"):
            self._remap_used_bits = []
        self._remap_used_bits.append(pressed_bit)

        if not hasattr(self, "_ctrl_labels"):
            self._ctrl_labels = {}
        self._ctrl_labels[active] = xi_label

        self._remap_await_release = True
        self._remap_last_capture_ts = now

        seq_running = getattr(self, "_seq_remap_active", False)
        if seq_running:
            if active in BTN_SEQ:
                idx = BTN_SEQ.index(active)
                if idx + 1 < len(BTN_SEQ):
                    next_btn = BTN_SEQ[idx + 1]
                    self.ctrl_mapping_active_btn = next_btn
                else:
                    self._seq_remap_active = False
                    self.ctrl_mapping_active_btn = None
                    self._save_controller_mapping(console)
                    self._save_libretro_xinput_map(console)
                    if console == "MENU":
                        self._apply_menu_nav_mapping_from_libretro_map()
            else:
                self._seq_remap_active = False
                self.ctrl_mapping_active_btn = None
                self._save_controller_mapping(console)
                self._save_libretro_xinput_map(console)
                if console == "MENU":
                    self._apply_menu_nav_mapping_from_libretro_map()
        else:
            self.ctrl_mapping_active_btn = None
            self._save_controller_mapping(console)
            self._save_libretro_xinput_map(console)
            if console == "MENU":
                self._apply_menu_nav_mapping_from_libretro_map()

    # ========================================================================
    # SECTION: Rendering: fonts, logos & legend
    # ========================================================================

    def _ensure_fonts(self):
        if self._font_big is None:
            self._font_big   = pygame.font.SysFont("Arial", 30, bold=True)
            self._font_mid   = pygame.font.SysFont("Arial", 22, bold=True)
            self._font_small = pygame.font.SysFont("Courier New", 19, bold=True)

    def _get_logo(self, console, target_h):
        cache = self._logo_cache.setdefault(console, {})
        if target_h in cache:
            return cache[target_h]
        surf = None
        if console in self._logo_raw_cache:
            raw = self._logo_raw_cache[console]
        else:
            path = os.path.join(self.logos_dir, f"{console}.png")
            raw = pygame.image.load(path).convert_alpha() if os.path.exists(path) else None
        if raw is not None:
            try:
                ratio = target_h / raw.get_height()
                surf  = pygame.transform.smoothscale(
                    raw, (int(raw.get_width() * ratio), int(target_h)))
            except Exception as _swallowed_error:
                _log_swallowed("ExternalGameDeck._get_logo: ratio = target_h / raw.get_height()", _swallowed_error)
                surf = None
        cache[target_h] = surf
        return surf

    def _get_boxed_logo(self, console, box_w, box_h):
        """Fit the console logo into a (box_w, box_h) box with the same crop and fit math as the Games-tab menu buttons."""
        # WARNING: must match ui.py's _crop_logo_to_artwork / _fit_logo_to_box (84% of box width, 76% of box height).
        cache = self._boxed_logo_cache.setdefault(console, {})
        key = (box_w, box_h)
        if key in cache:
            return cache[key]

        if console in self._header_logo_raw_cache:
            raw = self._header_logo_raw_cache[console]
        else:
            path = os.path.join(self.logos_dir, f"{console}.png")
            raw = pygame.image.load(path).convert_alpha() if os.path.exists(path) else None
            if raw is not None:
                try:
                    bounds = raw.get_bounding_rect(min_alpha=10)
                    if (bounds.width > 0 and bounds.height > 0
                            and (bounds.width != raw.get_width() or bounds.height != raw.get_height())):
                        raw = raw.subsurface(bounds).copy()
                except Exception as _swallowed_error:
                    _log_swallowed("ExternalGameDeck._get_boxed_logo: bounds = raw.get_bounding_rect(min_alpha=10)", _swallowed_error)
            self._header_logo_raw_cache[console] = raw

        surf = None
        if raw is not None:
            try:
                raw_w, raw_h = raw.get_width(), raw.get_height()
                if raw_w > 0 and raw_h > 0:
                    target_w = max(1, int(box_w * 0.84))
                    target_h = max(1, int(box_h * 0.76))
                    ratio = min(target_w / raw_w, target_h / raw_h)
                    scaled_w = max(1, int(round(raw_w * ratio)))
                    scaled_h = max(1, int(round(raw_h * ratio)))
                    surf = pygame.transform.smoothscale(raw, (scaled_w, scaled_h))
            except Exception as _swallowed_error:
                _log_swallowed("ExternalGameDeck._get_boxed_logo: raw_w, raw_h = (raw.get_width(), raw.get_height())", _swallowed_error)
                surf = None

        cache[key] = surf
        return surf

    def set_theme(self, ui_color):
        if ui_color: self.ui_color = ui_color

    _LEGEND_CONTROLLER_PICTURES = {"\u2190\u2191\u2193\u2192": ("pad_dpad",), "\u2190/\u2192": ("pad_left", "pad_right"),
                                   "\u2191/\u2193": ("pad_up", "pad_down"), "A": ("pad_a",), "B": ("pad_b",)}
    _LEGEND_KEYBOARD_PICTURES = {"W/A/S/D": ("w", "a", "s", "d"), "A/D": ("a", "d"), "W/S": ("w", "s"),
                                 "Enter": ("enter",), "ESC": ("esc",)}

    def _draw_legend(self, screen, cx, y, h, groups):
        """Draws the legend under a game menu: one section per action, its name centred above its controller button, a slash, then its keyboard key, as pictures (as text when a picture is missing); the sections sit side by side, centred on cx."""
        f     = self._font_small
        key_h = _gov.GAME_LEGEND_KEY_H_PX
        gap   = _gov.GAME_LEGEND_ROW_GAP_PX
        section_gap = _gov.GAME_LEGEND_SECTION_GAP_PX
        # WARNING: owner 2026-11-24: the inner screen border keeps the same gap on all four sides, so the legend sits inside it, GAME_LEGEND_BOTTOM_PAD_PX above its bottom line.
        border, edge = self._screen_border_sizes(h)
        y_title = y + h - edge - border - (f.get_height() + key_h + gap) - _gov.GAME_LEGEND_BOTTOM_PAD_PX
        y_keys  = y_title + f.get_height() + gap + key_h // 2
        tc = self.list_text_color
        title_col = tc
        key_col   = tuple(max(0, c - _gov.GAME_LEGEND_KEY_DARKEN) for c in tc[:3])
        sections = []
        for action, ctrl_key, kb_key in groups:
            ctrl = self._LEGEND_CONTROLLER_PICTURES.get(ctrl_key) or ctrl_key
            kb = self._LEGEND_KEYBOARD_PICTURES.get(kb_key) or kb_key
            parts = [ctrl, ["/"], kb]
            lbl = f.render(action, True, title_col)
            keys_w = _ui.draw_key_hint(None, parts, 0, 0, f, key_col, key_h=key_h)[0]
            sections.append((lbl, parts, max(lbl.get_width(), keys_w)))
        total_w = sum(width for _lbl, _parts, width in sections) + section_gap * max(0, len(sections) - 1)
        left = cx - total_w // 2
        for lbl, parts, width in sections:
            sec_cx = left + width // 2
            screen.blit(lbl, (sec_cx - lbl.get_width() // 2, y_title))
            _ui.draw_key_hint(screen, parts, sec_cx, y_keys, f, key_col, key_h=key_h, center=True)
            left += width + section_gap

    # ========================================================================
    # SECTION: Rendering: console carousel
    # ========================================================================

    def render(self, screen, rect, crt_cfg=None):
        self._ensure_fonts()
        x, y, w, h = rect
        cx = x + w // 2

        bg_surf = self._get_menu_bg_surface()
        if bg_surf is not None:
            try:
                scaled_bg = _scale_to_canvas(bg_surf, w, h)
                # WARNING: owner 2026-12-03 ("when a background image is added, that border should disappear on channel 03"): a background picture replaces the theme colour and its border line; this replaces the owner's 2026-11-23 border over the picture.
                screen.blit(scaled_bg, (x, y))
            except Exception as _swallowed_error:
                _log_swallowed("ExternalGameDeck.render: scaled_bg = _scale_to_canvas(bg_surf, w, h)", _swallowed_error)
                self._draw_theme_backdrop(screen, rect)
        else:
            self._draw_theme_backdrop(screen, rect)

        if self.mode == "GAME":
            if getattr(self, "emulator_loading", False):
                screen.fill((0, 0, 0), rect)

                custom_splash_shown = False
                if self.active_console and self._is_console_splash_enabled(self.active_console):
                    if self._console_splash_is_video:
                        self._render_console_splash_video_frame(screen, rect)
                        return
                    custom_surf = self._get_console_custom_splash_surface(self.active_console)
                    if custom_surf is not None:
                        screen.blit(_scale_to_canvas(custom_surf, w, h), (x, y))
                        custom_splash_shown = True

                pct = getattr(self, "emulator_load_pct", 0)
                msg = getattr(self, "emulator_load_msg", "Loading...")

                logo_target_h = max(1, int(h * 0.32))
                logo_centre_y = y + int(h * 0.28)
                logo_surf = None
                if self.active_console:
                    logo_surf = self._get_logo(self.active_console, logo_target_h)
                if logo_surf is not None:
                    screen.blit(logo_surf,
                                (cx - logo_surf.get_width() // 2,
                                 logo_centre_y - logo_surf.get_height() // 2))
                elif not custom_splash_shown:
                    f_big = self._font_big or self._font_mid
                    lbl_c = f_big.render(
                        CONSOLE_LABELS.get(self.active_console, self.active_console or ""),
                        True, self.ui_color)
                    screen.blit(lbl_c, (cx - lbl_c.get_width() // 2,
                                        logo_centre_y - lbl_c.get_height() // 2))

                if not custom_splash_shown:
                    lbl_m = self._font_mid.render(msg, True, _gov.COLOR_GAME_LOADING_TEXT)
                    screen.blit(lbl_m, (cx - lbl_m.get_width() // 2, y + h // 2 - 30))

                display_pct = pct
                bw = int(w * 0.5); bh = 10
                bx = cx - bw // 2;  by = y + h // 2 + 12
                pygame.draw.rect(screen, _gov.COLOR_GAME_LOADING_BAR_TRACK, (bx, by, bw, bh), border_radius=5)
                filled = int(bw * display_pct / 100)
                if filled > 0:
                    pygame.draw.rect(screen, self.ui_color,
                                     (bx, by, filled, bh), border_radius=5)
                    pygame.draw.circle(screen, self.ui_color,
                                       (bx + filled, by + bh // 2), bh)

                lbl_p = self._font_small.render(f"{display_pct}%", True, _gov.COLOR_GAME_LOADING_PERCENT)
                screen.blit(lbl_p, (cx - lbl_p.get_width() // 2, by + bh + 10))
                self._draw_romlist_error_banner(screen, cx, y + 10)

            else:
                screen.fill((0, 0, 0), rect)

            return

        if self.mode == "CD_PLAYER":
            self._render_cd_player(screen, rect)
            return

        if self.mode == "DVD_PLAYER":
            self._render_dvd_player(screen, rect)
            return

        if self.mode == "BROWSE":
            self._poll_console_read_ahead()
            self._draw_romlist_error_banner(screen, rect[0] + rect[2] // 2, rect[1] + 10)
            if self.scroll_style == "updown":
                self._render_console_updown(screen, rect)
            else:
                self._render_carousel(screen, rect)
        elif self.mode == "ROMLIST": self._render_romlist(screen, rect)

    def _poll_console_read_ahead(self):
        """While the console list shows, reads each console's ROM folder ahead (the governor's count and interval) and builds the console pictures at the sizes already in use, one console per frame."""
        now = pygame.time.get_ticks()
        every = int(float(getattr(_gov, "LISTING_CONSOLE_READ_AHEAD_SECONDS", 30.0)) * 1000)
        if now - self._console_read_ahead_at >= every:
            self._console_read_ahead_at = now
            limit = int(getattr(_gov, "LISTING_CONSOLE_READ_AHEAD_MAX", 24))
            for console in list(self.consoles)[:limit]:
                if console in DISC_CONSOLES:
                    continue
                folder = self._get_console_rom_dir(console)
                _exts = ROM_EXTENSIONS.get(console, [])
                _media_listing.listing_read_ahead(
                    self._listing_kind(console), [folder],
                    lambda path, c=console, e=_exts: self._scan_folder_entries(c, path, e))
        for console in list(self.consoles):
            if console in self._console_warm_done:
                continue
            self._console_warm_done.add(console)
            try:
                for h in list(self._logo_cache.get(next(iter(self._logo_cache), console), {}).keys())[:3]:
                    self._get_logo(console, h)
                for (bw, bh) in list(self._boxed_logo_cache.get(next(iter(self._boxed_logo_cache), console), {}).keys())[:3]:
                    self._get_boxed_logo(console, bw, bh)
            except Exception as e:
                log.warning("[LISTING] _poll_console_read_ahead: warming pictures for %s failed: %s", console, e)
            break

    def _render_carousel(self, screen, rect):
        x, y, w, h = rect
        cx = x + w // 2
        cy = y + h // 2
        n = len(self.consoles)
        if n == 0: return

        if n == 1:
            slots = [(0, cy, int(h * 0.38), _gov.COLOR_TEXT_WHITE)]
        elif n == 2:
            if self.console_index == 0:
                slots = [
                    (0, cy,                 int(h * 0.38), _gov.COLOR_TEXT_WHITE),
                    (1, cy + int(h * 0.22), int(h * 0.22), _gov.COLOR_TEXT_WHITE),
                ]
            else:
                slots = [
                    (-1, cy - int(h * 0.22), int(h * 0.22), _gov.COLOR_TEXT_WHITE),
                    (0,  cy,                 int(h * 0.38), _gov.COLOR_TEXT_WHITE),
                ]
        else:
            slots = [
                (-1, cy - int(h * 0.22), int(h * 0.22), _gov.COLOR_TEXT_WHITE),
                (0,  cy,                 int(h * 0.38), _gov.COLOR_TEXT_WHITE),
                (1,  cy + int(h * 0.22), int(h * 0.22), _gov.COLOR_TEXT_WHITE),
            ]

        for offset, slot_y, logo_h, color in slots:
            idx     = (self.console_index + offset) % n
            console = self.consoles[idx]
            logo    = self._get_logo(console, logo_h)
            if logo is not None:
                screen.blit(logo, (cx - logo.get_width() // 2, slot_y - logo.get_height() // 2))
            else:
                font = self._font_big if offset == 0 else self._font_mid
                lbl  = font.render(CONSOLE_LABELS.get(console, console), True, self.list_text_color)
                screen.blit(lbl, (cx - lbl.get_width() // 2, slot_y - lbl.get_height() // 2))

        self._draw_legend(screen, cx, y, h, [
            ("Navigate", "←↑↓→", "W/A/S/D"),
            ("Select",   "A",   "Enter"),
            ("Back",     "B",   "ESC"),
        ])

    _NAV_ARROW_SIZE = _gov.GAME_NAV_ARROW_SIZE_PX

    _console_arrow_raw = "MISS"
    _console_arrow_cache = {}

    def _console_arrow_picture(self, direction, state, long_px=None):
        """The chrome arrow picture `long_px` across (the governor's size when None) turned to `direction` and drawn for `state` ('normal', 'flash' tinted the theme colour, 'off' see-through), or None when the picture is missing."""
        if ExternalGameDeck._console_arrow_raw == "MISS":
            path = os.path.join(self.base_dir, "assets", "images", "controls", "console_arrow.png")
            try:
                ExternalGameDeck._console_arrow_raw = pygame.image.load(path).convert_alpha() if os.path.exists(path) else None
            except pygame.error as _load_error:
                log.warning("[GAMES] the console arrow picture %s could not be loaded, plain arrows are drawn: %s", path, _load_error)
                ExternalGameDeck._console_arrow_raw = None
        raw = ExternalGameDeck._console_arrow_raw
        if raw is None:
            return None
        tint = tuple(self.ui_color) if state == "flash" else None
        long_px = max(1, int(long_px if long_px else _gov.GAME_NAV_ARROW_IMAGE_LONG_PX))
        key = (direction, state, tint, long_px)
        pic = self._console_arrow_cache.get(key)
        if pic is None:
            if len(self._console_arrow_cache) >= 64:
                self._console_arrow_cache.clear()
            pic = pygame.transform.smoothscale(raw, (long_px, max(1, round(raw.get_height() * long_px / raw.get_width()))))
            pic = pygame.transform.rotate(pic, {"up": 0, "left": 90, "down": 180, "right": -90}[direction])
            if tint is not None:
                pic = pic.copy()
                pic.fill(tint + (255,), special_flags=pygame.BLEND_RGBA_MULT)
            elif state == "off":
                pic = pic.copy()
                pic.fill((255, 255, 255, _gov.GAME_NAV_ARROW_DISABLED_ALPHA), special_flags=pygame.BLEND_RGBA_MULT)
            self._console_arrow_cache[key] = pic
        return pic

    def _draw_console_switch_arrow(self, screen, direction, cx, cy, can_switch, flashed, long_px=None):
        """Draw the chrome arrow picture pointing `direction` ('left'/'right'/'up'/'down') `long_px` across (the governor's size when None), or a filled triangle when the picture is missing."""
        pic = self._console_arrow_picture(direction, "flash" if flashed else ("normal" if can_switch else "off"), long_px)
        if pic is not None:
            screen.blit(pic, (cx - pic.get_width() // 2, cy - pic.get_height() // 2))
            return
        if flashed:
            color = self.ui_color
        elif not can_switch:
            color = _gov.COLOR_GAME_ARROW_DISABLED
        else:
            color = self.list_text_color

        s = self._NAV_ARROW_SIZE
        if long_px:
            s = max(1, int(s * long_px / float(_gov.GAME_NAV_ARROW_IMAGE_LONG_PX)))
        if direction == "left":
            pts = [(cx + s, cy - s), (cx + s, cy + s), (cx - s, cy)]
        elif direction == "right":
            pts = [(cx - s, cy - s), (cx - s, cy + s), (cx + s, cy)]
        elif direction == "up":
            pts = [(cx - s, cy + s), (cx + s, cy + s), (cx, cy - s)]
        else:
            pts = [(cx - s, cy - s), (cx + s, cy - s), (cx, cy + s)]

        pygame.draw.polygon(screen, color, pts)

    def _render_console_single(self, screen, rect):
        """The One Console console-selector style: one centered logo/label with its up and down arrows hugging it."""
        x, y, w, h = rect
        cx = x + w // 2
        cy = y + h // 2
        n = len(self.consoles)
        if n == 0:
            return

        can_switch = n > 1
        console = self.consoles[self.console_index]
        logo_h  = int(h * 0.38)
        logo    = self._get_logo(console, logo_h)
        if logo is not None:
            logo_w, logo_h_actual = logo.get_width(), logo.get_height()
            screen.blit(logo, (cx - logo_w // 2, cy - logo_h_actual // 2))
        else:
            lbl = self._font_big.render(CONSOLE_LABELS.get(console, console), True, self.list_text_color)
            logo_w, logo_h_actual = lbl.get_width(), lbl.get_height()
            screen.blit(lbl, (cx - logo_w // 2, cy - logo_h_actual // 2))

        now = pygame.time.get_ticks()
        flash_active = (self._console_arrow_flash_dir is not None and
                        now < self._console_arrow_flash_until)
        if not flash_active:
            self._console_arrow_flash_dir = None

        ARROW_PAD = _gov.GAME_CONSOLE_ARROW_PAD_PX
        arrow_gap = logo_h_actual // 2 + ARROW_PAD
        self._draw_console_switch_arrow(
            screen, "up", cx, cy - arrow_gap, can_switch,
            flash_active and self._console_arrow_flash_dir == "up")
        self._draw_console_switch_arrow(
            screen, "down", cx, cy + arrow_gap, can_switch,
            flash_active and self._console_arrow_flash_dir == "down")
        nav_hint = ("Navigate", "\u2191/\u2193", "W/S")

        self._draw_legend(screen, cx, y, h, [
            nav_hint,
            ("Select", "A", "Enter"),
            ("Back",   "B", "ESC"),
        ])

    def _render_console_updown(self, screen, rect):
        self._render_console_single(screen, rect)

    @staticmethod
    def _grid_layout(left, right, top, bottom, cell_ratio, gap, arrow_room):
        """(columns, cell width, cell height, rows in sight) of a grid between left and right and top and bottom, less arrow_room above and below
        for the more-rows arrows, for covers cell_ratio wide to their height. A cover aims at GAME_GRID_CELL_HEIGHT_SHARE of the room's height,
        never under GAME_GRID_CELL_MIN_PX nor over GAME_GRID_CELL_MAX_PX on this screen; as many columns and rows of it as fit are laid out, then
        the cells grow to fill the room, so wide or big art gets fewer, small art more, and a bigger screen shows more."""
        # WARNING: owner 2026-12-11: "the grids will have rows depending on the size of the cover art. bigger art gets less rows/columns but it all fits the same space", "adjust for screen resolution too. should decide how many you can see or their size based on canvas area".
        ratio = max(0.2, float(cell_ratio))
        room_w = max(8.0, float(right - left))
        room_h = max(8.0, float(bottom - top - 2 * arrow_room))
        want_h = min(room_h, max(float(_gov.GAME_GRID_CELL_MIN_PX), min(float(_gov.GAME_GRID_CELL_MAX_PX), room_h * float(_gov.GAME_GRID_CELL_HEIGHT_SHARE))))
        want_w = want_h * ratio
        if want_w > room_w:
            want_w, want_h = room_w, room_w / ratio
        columns = max(1, int((room_w + gap) // (want_w + gap)))
        rows = max(1, int((room_h + gap) // (want_h + gap)))
        cell_w = (room_w - gap * (columns - 1)) / float(columns)
        cell_h = cell_w / ratio
        if rows * cell_h + gap * (rows - 1) > room_h:
            cell_h = (room_h - gap * (rows - 1)) / float(rows)
            cell_w = cell_h * ratio
        return columns, max(4.0, cell_w), max(4.0, cell_h), rows

    def _cover_shape(self):
        """How wide the covers of the list shown are to their height: learned from the covers this visit loaded (their middle value, once
        GAME_GRID_SHAPE_LEARN_COVERS have loaded, then kept for the visit so the grid does not move), else the console's usual shape."""
        console = self.active_console
        shapes, kept_all = self._shape_records()
        kept = kept_all.get(console)
        if kept is not None:
            return kept
        seen = sorted(shapes.get(console) or ())
        if len(seen) >= int(_gov.GAME_GRID_SHAPE_LEARN_COVERS):
            shape = seen[len(seen) // 2]
            kept_all[console] = shape
            log.info("[GAMES] %s: the covers are %.2f wide to their height (the middle of %d), so the grid lays them out that shape", console, shape, len(seen))
            return shape
        return float(_gov.GAME_GRID_COVER_SHAPES.get(console, _gov.GAME_ROM_CARD_WIDTH_RATIO))

    def _draw_grid(self, screen, count, index, top_row_attr, left, right, top, bottom, cell_ratio, gap, draw_cell):
        """Draws a Grid page: as many columns and rows as the covers' shape and the room allow (_grid_layout), the rows in sight around the highlighted item (top_row_attr keeps the first one shown between frames), centred, with an arrow above and below whenever there are more rows than fit, the one with nothing more that way dimmed; returns the columns drawn (the moves use them)."""
        arrow_room = self._NAV_ARROW_SIZE * 2 + 16
        columns, cell_w, cell_h, rows = self._grid_layout(left, right, top, bottom, cell_ratio, gap, arrow_room)
        top_row = _nav.grid_top_row(index, columns, rows, getattr(self, top_row_attr, 0))
        total_rows = (count + columns - 1) // columns
        top_row = max(0, min(top_row, max(0, total_rows - rows)))
        setattr(self, top_row_attr, top_row)
        span_w = columns * cell_w + (columns - 1) * gap
        span_h = rows * cell_h + (rows - 1) * gap
        x0 = (left + right) / 2.0 - span_w / 2.0
        y0 = (top + bottom) / 2.0 - span_h / 2.0
        for r in range(rows):
            for c in range(columns):
                i = (top_row + r) * columns + c
                if i >= count:
                    break
                draw_cell(i, x0 + c * (cell_w + gap) + cell_w / 2.0, y0 + r * (cell_h + gap) + cell_h / 2.0, cell_w, cell_h)
        mid = (left + right) / 2.0
        # WARNING: owner 2026-12-11 ("when you reach the bottom row if they are more, use the arrow at bottom or top to scroll down or back up. arrow at top and bottom"): both arrows show while the list is longer than the grid; up and down past the rows in sight scroll it a row.
        if total_rows > rows:
            self._draw_console_switch_arrow(screen, "up", int(mid), int(y0 - arrow_room / 2), top_row > 0, False)
            self._draw_console_switch_arrow(screen, "down", int(mid), int(y0 + span_h + arrow_room / 2), top_row + rows < total_rows, False)
        return columns

    # ========================================================================
    # SECTION: Rendering: ROM list
    # ========================================================================

    def _show_game_osd(self, text):
        """Shows good news (a state saved or loaded, a disc put in) on the game's own screen for GAME_OSD_MS; anything that went wrong goes to the banner bar with _show_game_message instead."""
        self._libretro_osd_msg = text
        self._libretro_osd_until = pygame.time.get_ticks() + _gov.GAME_OSD_MS

    def _show_game_message(self, text=None, duration_ms=None):
        """Puts a game, DVD or CD message (text, or the one already set in self._romlist_error_msg) in the shared banner bar now, whatever screen is up, and keeps it as the list's message for duration_ms (GAME_LIST_ERROR_MS when not given)."""
        # WARNING: owner 2026-12-17 ("make sure everything says what it should when an error goes off"): the message is sent to the banner bar here, not when the list is drawn, so one set as a game starts (no BIOS, using the built-in one) or while a game runs shows too.
        if text is not None:
            self._romlist_error_msg = text
        self._romlist_error_until = pygame.time.get_ticks() + int(_gov.GAME_LIST_ERROR_MS if duration_ms is None else duration_ms)
        self._romlist_error_posted = None
        self._draw_romlist_error_banner(None, 0, 0)

    def _draw_romlist_error_banner(self, screen, cx, top_y):
        """Sends the game menu's warning (no core, no BIOS, drive trouble) to the shared banner bar at the bottom of the screen instead of drawing it in the middle of the page."""
        # WARNING: a game warning must never be drawn inside the page; the banner bar is where every warning lives, so the text is handed over once per message.
        if not self._romlist_error_msg:
            return
        now = pygame.time.get_ticks()
        if self._romlist_error_until - now <= 0:
            self._romlist_error_msg = ""
            return
        key = (self._romlist_error_msg, self._romlist_error_until)
        if getattr(self, "_romlist_error_posted", None) == key:
            return
        self._romlist_error_posted = key
        try:
            _main = sys.modules.get("__main__")
            if _main is not None and hasattr(_main, "post_status_notice"):
                _main.post_status_notice(str(self._romlist_error_msg).upper())
        except Exception as _swallowed_error:
            _log_swallowed("ExternalGameDeck._draw_romlist_error_banner: post_status_notice", _swallowed_error)

    def _draw_romlist_console_arrows(self, screen, x, y, w, h, list_top_offset, groups=None):
        """The Up / Down console arrows on the ROM list, placed by their share of the page so they keep their spot on the background picture at every screen size, and drawn bigger than the arrows that change games."""
        # WARNING: owner 2026-12-04 ("needs moved to the right side ... stay in the same spot of the image and move with it vs getting left off screen"; "make the arrows for console change bigger then the ones for the rom change"): the place and size follow the page (the background is stretched to it), never fixed pixels from the legend.
        arrow_col_x = x + w * float(_gov.GAME_ROMLIST_CONSOLE_ARROW_X_SHARE)
        list_area_mid = y + h * float(_gov.GAME_ROMLIST_CONSOLE_ARROW_Y_SHARE)
        arrow_gap = h * float(_gov.GAME_ROMLIST_CONSOLE_ARROW_GAP_SHARE)
        long_px = max(_gov.GAME_NAV_ARROW_IMAGE_LONG_PX + 1, int(h * float(_gov.GAME_ROMLIST_CONSOLE_ARROW_SIZE_SHARE)))

        focused = (self.romlist_focus == "arrows")
        can_switch = len(self.consoles) > 1

        for direction, cy, is_up in (("up", list_area_mid - arrow_gap, True), ("down", list_area_mid + arrow_gap, False)):
            sel = focused and (self.romlist_arrow_sel == ("up" if is_up else "down"))
            self._draw_console_switch_arrow(screen, direction, int(arrow_col_x), int(cy), can_switch, sel, long_px)

    def _render_romlist(self, screen, rect):
        x, y, w, h = rect
        cx = x + w // 2
        console = self.active_console or ""

        _scale  = w / float(_gov.MENU_CANVAS_W)
        box_w   = _gov.GAME_ROMLIST_LOGO_BOX_W_PX * _scale
        box_h   = _gov.GAME_ROMLIST_LOGO_BOX_H_PX * _scale * _gov.GAME_ROMLIST_LOGO_HEADER_TALLER
        box_x   = cx - box_w / 2
        box_y   = y + _gov.GAME_ROMLIST_LOGO_TOP_PX
        logo_header = self._get_boxed_logo(console, box_w, box_h)

        if logo_header is not None:
            lx = box_x + (box_w - logo_header.get_width()) / 2
            ly = box_y + (box_h - logo_header.get_height()) / 2
            screen.blit(logo_header, (int(lx), int(ly)))
            list_top_offset = 20 + int(box_h) + 20
        else:
            title = self._font_big.render(CONSOLE_LABELS.get(console, console), True, self.list_text_color)
            screen.blit(title, (cx - title.get_width() // 2, y + 24))
            list_top_offset = 90

        _romlist_groups = [
            ("Navigate", "\u2190\u2191\u2193\u2192", "W/A/S/D"),
            ("Launch",   "A",                        "Enter"),
            ("Back",     "B",                        "ESC"),
        ]

        self._poll_scan_pending()
        self._poll_live_rescan()
        self._refresh_dvd_root_labels()

        # WARNING: draw the READING FOLDER box last, at every exit, so it sits on top of the list.
        _busy_due = bool(self._scan_pending and self._scan_started_ticks and
                         (pygame.time.get_ticks() - self._scan_started_ticks) >= 1000)

        self._poll_rom_hold()

        self._draw_romlist_error_banner(screen, cx, y + list_top_offset)

        if not self.roms:
            if not self._scan_pending:
                msg = self._font_mid.render(self.status_msg or "No files found.", True, _gov.COLOR_GAME_NO_FILES_TEXT)
                screen.blit(msg, (cx - msg.get_width() // 2, y + h // 2 - 12))
            self._draw_romlist_console_arrows(screen, x, y, w, h, list_top_offset, groups=_romlist_groups)
            self._draw_legend(screen, cx, y, h, _romlist_groups)
            if _busy_due:
                self._draw_romlist_busy_overlay(screen, x, y, w, h)
            return

        if self._romlist_shows_covers():
            self._render_romlist_covers(screen, rect, list_top_offset)
            self._draw_romlist_console_arrows(screen, x, y, w, h, list_top_offset, groups=_romlist_groups)
            self._draw_legend(screen, cx, y, h, _romlist_groups)
            if _busy_due:
                self._draw_romlist_busy_overlay(screen, x, y, w, h)
            return

        line_h  = 35
        visible = max(3, (h - list_top_offset - 80) // line_h)
        if self.rom_index < self.rom_scroll:
            self.rom_scroll = self.rom_index
        elif self.rom_index >= self.rom_scroll + visible:
            self.rom_scroll = self.rom_index - visible + 1

        list_start_y = y + list_top_offset
        # WARNING: owner 2026-12-12 (a screenshot of the DVD player's folders, each centred on its own: "these folders should all line up and the text follow the folder"): on the DVD and CD pickers the pictures stand in one column, each name right after its picture, the column's left edge set by the list's widest row so the block stays centred and does not move as the list scrolls.
        _disc = console in DISC_CONSOLES
        _gap = int(_gov.DISC_LIST_ICON_GAP_PX * _scale)
        # WARNING: owner 2026-12-29 ("names that are too long on the dvd folders. it goes over the edges. it needs to double line or get cut off and scroll when highlighted"): a row is no wider than the area the cover grid fills; a longer name ends in "…" and scrolls sideways while highlighted.
        _name_room = int(w * (float(_gov.GAME_GRID_RIGHT_SHARE) - float(_gov.GAME_GRID_LEFT_SHARE)))
        _column = self._disc_list_left(cx, _scale, _gap, _name_room) if _disc else None
        _now = time.monotonic()
        _scroll = self.__dict__.setdefault("_disc_name_scroll", {"row": None, "t0": 0.0})
        if _scroll["row"] != self.rom_index:
            _scroll["row"], _scroll["t0"] = self.rom_index, _now
        for row in range(visible):
            i = self.rom_scroll + row
            if i >= len(self.roms): break
            display_name, full_path = self.roms[i]
            selected     = (i == self.rom_index) and self.romlist_focus == "list"
            if display_name.startswith("[MISSING] ") or display_name.startswith("[OFFLINE] "):
                color = _gov.COLOR_GAME_MISSING_ROM_SELECTED if selected else _gov.COLOR_GAME_MISSING_ROM
            else:
                color        = self.ui_color if selected else self.list_text_color
            row_y = list_start_y + row * line_h
            if _disc:
                display_name, icon = self._disc_list_row_icon(display_name, full_path, _scale)
                text_x = _column + ((icon.get_width() + _gap) if icon is not None else 0)
                lbl = _core_opts_label(self._font_mid, display_name, color, max(1, _column + _name_room - text_x), selected, _now, _scroll)
                if icon is not None:
                    screen.blit(icon, (_column, row_y + (lbl.get_height() - icon.get_height()) // 2))
                screen.blit(lbl, (text_x, row_y))
                if selected:
                    left_mark, right_mark = self._font_mid.render("> ", True, color), self._font_mid.render(" <", True, color)
                    screen.blit(left_mark, (_column - left_mark.get_width(), row_y))
                    screen.blit(right_mark, (text_x + lbl.get_width(), row_y))
                continue
            display_str  = f"> {display_name} <" if selected else display_name
            lbl = self._font_mid.render(display_str, True, color)
            screen.blit(lbl, (cx - lbl.get_width() // 2, row_y))

        self._draw_romlist_console_arrows(screen, x, y, w, h, list_top_offset, groups=_romlist_groups)

        self._draw_legend(screen, cx, y, h, _romlist_groups)

        if _busy_due:
            self._draw_romlist_busy_overlay(screen, x, y, w, h)

    def _disc_list_left(self, cx, scale, gap, room=None):
        """the left edge of the DVD or CD picker's picture column: its widest row (picture, gap and name, no wider than room) centred on cx; worked out once per list"""
        key = (id(self.roms), len(self.roms), round(float(scale), 3), id(self._font_mid), room)
        held = self.__dict__.get("_disc_list_left_held")
        if held and held[0] == key:
            return cx - held[1] // 2
        widest = 0
        for name, path in self.roms[:int(_gov.DISC_LIST_WIDEST_ROWS)]:
            shown, icon = self._disc_list_row_icon(name, path, scale)
            widest = max(widest, (icon.get_width() + gap if icon is not None else 0) + self._font_mid.size(shown)[0])
        if room is not None:
            widest = min(widest, int(room))
        self.__dict__["_disc_list_left_held"] = (key, widest)
        return cx - widest // 2

    @staticmethod
    def _disc_list_row_icon(display_name, full_path, scale):
        """(the name to show, its picture) for a row of the DVD or CD picker's list: the Media Organizer's blue folder for a folder or drive (its [DIR] or [DRIVE] tag left off, the picture says it), the disc for a CD or DVD in a drive or a disc image, the clapper for a video file, the note for a music file, its plain file picture for any other file; the back rows keep their words and get no picture."""
        # WARNING: owner 2026-12-10: "update the retro tv emulator file explorer and dvd picker to use the blue folder UI that the media organizer is using".
        name = str(display_name)
        if name.startswith("[.. "):
            return name, None
        size = int(_gov.DISC_LIST_ICON_PX * scale)
        for tag in ("[DIR] ", "[DRIVE] "):
            if name.startswith(tag):
                # WARNING: owner 2026-12-12 ("make sure we are using anywhere ti shows a folder, video file, music file, video/music backup or disc in drive"): an optical drive (a data disc or one still being read) and a DVD backup folder (it holds VIDEO_TS) have the disc.
                return name[len(tag):], _ui.browser_icon("disc" if _is_disc_folder(full_path) else "folder", size)
        if name.startswith(("[DVD] ", "[CD] ")):
            # WARNING: owner 2026-12-12: "the disc ... can be used for optical drive CD or DVD"
            return name, _ui.browser_icon("disc", size)
        return name, _ui.browser_icon(_ui.browser_icon_kind(full_path, False), size)

    # ========================================================================
    # SECTION: Rendering: ROM list as covers
    # ========================================================================

    def _romlist_shows_covers(self):
        """True when the ROM list shows the games as covers: Show ROM Images is on and the console is a game console (not the media player)."""
        if self.active_console in DISC_CONSOLES:
            return bool(self.roms) and self._disc_cover_mode(self.active_console)
        return bool(self.show_rom_images and self.roms and self.active_console not in ("MENU", None, ""))

    def _rom_cover(self, full_path, card_w, card_h):
        """The game's cover stretched or shrunk to card_w x card_h, or None when it has none; kept until the ROM list is entered again."""
        import cover_art
        if self.active_console in DISC_CONSOLES:
            key = (self.active_console, str(full_path), int(card_w), int(card_h))
        else:
            game = self._clean_rom_display_name(os.path.splitext(os.path.basename(str(full_path)))[0])
            key = (self.active_console, game, int(card_w), int(card_h))
        if key in self._cover_cache:
            return self._cover_cache[key]
        picture = None
        if self.active_console == "CD":
            # WARNING: owner 2026-12-09: a CD's cover is boxart/CDs/<its folder's name>.png; a real CD's is the one the Media Organizer wrote down for its disc ID.
            path = _cd_audio.cover_path_for(resolve_main_dir(), full_path) or ""
        elif self.active_console == "DVD":
            path = "" if _cd_audio.drive_root(full_path) else cover_art.video_cover_path(resolve_main_dir(), full_path)
        else:
            path = cover_art.cover_path(resolve_main_dir(), self.active_console, game)
        # WARNING: owner 2026-12-12: a cover may be a pointer to the one shared picture (cover_art.picture_file).
        path = cover_art.picture_file(path)
        if path:
            try:
                raw = pygame.image.load(path)
                raw = raw.convert_alpha() if pygame.display.get_surface() is not None else raw
                if raw.get_height():
                    _shapes = self._shape_records()[0].setdefault(self.active_console, [])
                    if len(_shapes) < 64:
                        _shapes.append(raw.get_width() / float(raw.get_height()))
                # WARNING: owner 2026-12-22 ("pick a size for each games cover art and stick with it. strectch or shrink to fit if its not the same size", "on the game page where you pick roms"): every cover on the page is the card's size, stretched or shrunk to it whatever its file's shape.
                picture = pygame.transform.smoothscale(raw, (max(1, int(card_w)), max(1, int(card_h))))
            except (pygame.error, OSError, ZeroDivisionError) as exc:
                _log_warn_throttled("rom_cover_load", "[GAMES] the cover %s could not be loaded, the game's name is shown: %s", path, exc)
        if len(self._cover_cache) >= _gov.GAME_ROM_COVER_CACHE_MAX:
            self._cover_cache.clear()
        self._cover_cache[key] = picture
        return picture

    def _draw_rom_card(self, screen, index, cx, cy, card_w, card_h, selected):
        """One game as a card card_w x card_h centred on (cx, cy): its cover, or its name on a plain card when it has none; the cover list's back card and folder cards on a light card of the theme colour; the highlighted one gets the theme colour border."""
        display_name, full_path = self.roms[index]
        rect = pygame.Rect(int(cx - card_w / 2), int(cy - card_h / 2), int(card_w), int(card_h))
        if display_name == COVER_BACK_ROW or (display_name.startswith(("[DIR] ", "[DRIVE] ")) and self.active_console in DISC_CONSOLES):
            self._draw_cover_nav_card(screen, rect, display_name, full_path)
            if selected:
                pygame.draw.rect(screen, self.ui_color, rect.inflate(8, 8), SELECTION_BORDER_WIDTH, border_radius=8)
            return
        cover = None if display_name.startswith(("[MISSING] ", "[OFFLINE] ")) else self._rom_cover(full_path, card_w, card_h)
        if cover is not None:
            screen.blit(cover, (cx - cover.get_width() // 2, cy - cover.get_height() // 2))
            edge = pygame.Rect(cx - cover.get_width() // 2, cy - cover.get_height() // 2, cover.get_width(), cover.get_height())
        else:
            pygame.draw.rect(screen, _gov.COLOR_GAME_ROM_CARD, rect, border_radius=8)
            if display_name.startswith(("[MISSING] ", "[OFFLINE] ")):
                colour = _gov.COLOR_GAME_MISSING_ROM_SELECTED if selected else _gov.COLOR_GAME_MISSING_ROM
            else:
                colour = self.ui_color if selected else self.list_text_color
            if self.active_console in DISC_CONSOLES and _ui.browser_icon_kind(full_path, False) == "disc":
                # WARNING: owner 2026-12-29 ("the dvd backup files are also missing the disc icon that should be on them that we use for the file explorer"): a backup file with no cover has the file explorer's disc under its name, laid out as a folder card is.
                self._draw_card_name_over_icon(screen, rect, display_name, "disc", colour)
            else:
                font = _cached_font("Courier New", max(int(_gov.GAME_ROM_CARD_NAME_MIN_PX), min(22, int(card_w / 9))), bold=True)
                lines = self._wrap_card_name(display_name, font, card_w - 16)
                top = cy - len(lines) * font.get_height() // 2
                for n, line in enumerate(lines):
                    lbl = font.render(line, True, colour)
                    screen.blit(lbl, (cx - lbl.get_width() // 2, top + n * font.get_height()))
            edge = rect
        if selected:
            pygame.draw.rect(screen, self.ui_color, edge.inflate(8, 8), SELECTION_BORDER_WIDTH, border_radius=8)

    _back_arrow_raw = "MISS"

    def _draw_cover_nav_card(self, screen, rect, display_name, full_path=""):
        """Draws a navigation card of the cover grid: the back card is the chrome back arrow, a folder card its name with the blue folder under it, each on a dark grey card."""
        # WARNING: owner 2026-12-12: "make the first spot in the cover art for dvd and music this arrow with a background that matches your theme choice for border color but a lighter color so you dont lose the highlight when you go to it. make the folder ones work the same way but use the blue folder icon. it should put the text under the folder".
        # WARNING: owner 2026-12-20 ("change the dvd/cd file explorer folder and back button on channel 03 from a shared theme color to a dark grey"): the cards are one dark grey; the theme colour stays the highlight's border.
        pygame.draw.rect(screen, tuple(_gov.COLOR_GAME_COVER_NAV_CARD), rect, border_radius=8)
        if display_name == COVER_BACK_ROW:
            if ExternalGameDeck._back_arrow_raw == "MISS":
                path = os.path.join(self.base_dir, "assets", "images", "controls", _gov.GAME_COVER_BACK_ARROW_FILE)
                try:
                    ExternalGameDeck._back_arrow_raw = pygame.image.load(path).convert_alpha() if os.path.exists(path) else None
                except pygame.error as _load_error:
                    log.warning("[GAMES] the back arrow picture %s could not be loaded, a plain arrow is drawn: %s", path, _load_error)
                    ExternalGameDeck._back_arrow_raw = None
                if ExternalGameDeck._back_arrow_raw is None:
                    log.warning("[GAMES] the back arrow picture %s is missing, a plain arrow is drawn", path)
            raw = ExternalGameDeck._back_arrow_raw
            room = rect.width * float(_gov.GAME_COVER_BACK_ARROW_SHARE)
            if raw is not None:
                scale = min(room / raw.get_width(), room / raw.get_height())
                pic = pygame.transform.smoothscale(raw, (max(1, int(raw.get_width() * scale)), max(1, int(raw.get_height() * scale))))
                screen.blit(pic, (rect.centerx - pic.get_width() // 2, rect.centery - pic.get_height() // 2))
            else:
                r = room / 2
                pygame.draw.polygon(screen, tuple(_gov.COLOR_GAME_COVER_NAV_CARD_TEXT), [(rect.centerx - r, rect.centery), (rect.centerx + r * 0.6, rect.centery - r * 0.8), (rect.centerx + r * 0.6, rect.centery + r * 0.8)])
            return
        name = display_name.split("] ", 1)[1] if display_name.startswith(("[DIR] ", "[DRIVE] ")) else display_name
        # WARNING: owner 2026-12-22 ("on the game page if a dvd or cd in optical drive shows up as a folder to click on, it has the disk instead of the folder icon"): an optical drive and a DVD backup folder have the disc, as in the list view (_disc_list_row_icon).
        self._draw_card_name_over_icon(screen, rect, name, "disc" if _is_disc_folder(full_path) else "folder", tuple(_gov.COLOR_GAME_COVER_NAV_CARD_TEXT))

    def _draw_card_name_over_icon(self, screen, rect, name, icon_kind, colour):
        """A card's name near its top and the file explorer's picture (icon_kind) in its middle: the folder and disc cards of the DVD and CD pickers' cover grid."""
        size = max(12, int(rect.width * float(_gov.GAME_COVER_FOLDER_ICON_SHARE)))
        icon = _ui.browser_icon(icon_kind, size)
        font = _cached_font("Courier New", max(int(_gov.GAME_ROM_CARD_NAME_MIN_PX), min(22, int(rect.width / 9))), bold=True)
        # WARNING: owner 2026-12-20 ("add the folder symbol below the names on folders") and 2026-12-22 ("put the words more toward the top though so that long names have room for multiple rows of text before it hits the folder icon" ... "no i dont want the folder lower, I DID NOT ASK FOR THAT"): the folder stays where it sits under a one-line name centred on the card; only the name moves up, starting near the card's top, with as many lines as fit above the folder.
        pad = max(6, int(rect.height * float(_gov.GAME_COVER_FOLDER_EDGE_SHARE)))
        icon_h = icon.get_height() if icon is not None else size
        # WARNING: owner 2026-12-22 (screenshot with a line through the back arrow: "move them up to be centered with that line so they line up with the arrow"): the folder's middle is the card's middle, level with the back arrow; the name sits near the card's top.
        icon_top = rect.centery - icon_h // 2
        text_top = rect.y + pad
        most = max(1, (icon_top - 6 - text_top) // max(1, font.get_height()))
        lines = self._wrap_card_name(name, font, rect.width - 12, most=most)
        for n, line in enumerate(lines):
            lbl = font.render(line, True, colour)
            screen.blit(lbl, (rect.centerx - lbl.get_width() // 2, text_top + n * font.get_height()))
        if icon is not None:
            screen.blit(icon, (rect.centerx - icon.get_width() // 2, icon_top))

    @staticmethod
    def _wrap_card_name(name, font, room, most=None):
        """A game's name broken into the lines that fit `room` pixels across, at most GAME_ROM_CARD_NAME_LINES of them (the last ending in … when cut)."""
        words, lines, line = [], [], ""
        for word in str(name).split():
            # WARNING: owner 2026-12-29 ("names that are too long on the dvd folders. it goes over the edges. it needs to double line"): a word wider than the card (a folder name with no spaces) is broken where it fills the line, so no line runs past the card.
            while font.size(word)[0] > room and len(word) > 1:
                cut = len(word) - 1
                while cut > 1 and font.size(word[:cut])[0] > room:
                    cut -= 1
                words.append(word[:cut])
                word = word[cut:]
            words.append(word)
        for word in words:
            trial = (line + " " + word).strip()
            if font.size(trial)[0] <= room or not line:
                line = trial
            else:
                lines.append(line)
                line = word
        if line:
            lines.append(line)
        most = int(_gov.GAME_ROM_CARD_NAME_LINES) if most is None else int(most)
        if len(lines) > most:
            lines = lines[:most]
            while len(lines[-1]) > 1 and font.size(lines[-1].rstrip() + "…")[0] > room:
                lines[-1] = lines[-1][:-1]
            lines[-1] = lines[-1].rstrip() + "…"
        return lines

    def _render_romlist_covers(self, screen, rect, list_top_offset):
        """The ROM list as covers: always the Grid, as many columns and rows as the covers' shape and the room allow (_grid_layout). The DVD and CD pickers in Cover Art mode draw here too."""
        # WARNING: owner 2026-12-12: "remove the option to change the rom picker page ... a grid with cover art on".
        x, y, w, h = rect
        top = y + list_top_offset
        bottom = y + h - _gov.GAME_ROMLIST_BOTTOM_SPACE_PX
        ratio = self._cover_shape()
        n = len(self.roms)
        i = max(0, min(self.rom_index, n - 1))
        selected = self.romlist_focus == "list"
        # WARNING: owner 2026-12-10: "there is no way we can look at the videos one at a time or in a 3 image wheel. we are going to need a grid choice".
        self._rom_grid_columns = self._draw_grid(screen, n, i, "_rom_grid_top",
                        x + w * float(_gov.GAME_GRID_LEFT_SHARE), x + w * float(_gov.GAME_GRID_RIGHT_SHARE), top, bottom, ratio, w * float(_gov.GAME_GRID_GAP_SHARE),
                        lambda j, gx, gy, gw, gh: self._draw_rom_card(screen, j, gx, gy, gw, gh, selected and j == i))

    def _draw_romlist_busy_overlay(self, screen, x, y, w, h):
        import colorsys
        main_module   = sys.modules.get("__main__")
        theme_bg_hue  = 220
        theme_ui_hue  = 140
        if main_module and hasattr(main_module, "db") and main_module.db:
            theme_bg_hue = main_module.db.config.get("theme_bg_hue", 220)
            theme_ui_hue = main_module.db.config.get("theme_ui_hue", 140)

        r_panel, g_panel, b_panel = colorsys.hsv_to_rgb(theme_bg_hue / 360.0, 0.45, 0.16)
        r_track, g_track, b_track = colorsys.hsv_to_rgb(theme_bg_hue / 360.0, 0.55, 0.10)
        r_ui,    g_ui,    b_ui    = colorsys.hsv_to_rgb(theme_ui_hue / 360.0, 0.90, 1.00)
        panel_c = (int(r_panel * 255), int(g_panel * 255), int(b_panel * 255))
        track_c = (int(r_track * 255), int(g_track * 255), int(b_track * 255))
        ui_c    = (int(r_ui * 255),    int(g_ui * 255),    int(b_ui * 255))

        box_w, box_h = 340, 92
        bx = x + (w - box_w) // 2
        by = y + (h - box_h) // 2

        dim = pygame.Surface((w, h), pygame.SRCALPHA)
        dim.fill(_gov.COLOR_GAME_BUSY_DIM)
        screen.blit(dim, (x, y))

        pygame.draw.rect(screen, panel_c, (bx, by, box_w, box_h))
        pygame.draw.rect(screen, ui_c, (bx, by, box_w, box_h), 2)

        f_lbl = _cached_font("Courier New", 18, bold=True)
        lbl   = f_lbl.render("READING FOLDER...", True, ui_c)
        screen.blit(lbl, (bx + (box_w - lbl.get_width()) // 2, by + 16))

        track_w, track_h = box_w - 40, 14
        tx = bx + 20
        ty = by + box_h - 18 - track_h
        pygame.draw.rect(screen, track_c, (tx, ty, track_w, track_h))
        pygame.draw.rect(screen, ui_c, (tx, ty, track_w, track_h), 1)

        chunk_w   = max(30, track_w // 3)
        period_ms = 1100
        t     = (pygame.time.get_ticks() % period_ms) / period_ms
        phase = t * 2
        if phase > 1:
            phase = 2 - phase
        chunk_x = tx + int((track_w - chunk_w) * phase)
        pygame.draw.rect(screen, ui_c, (chunk_x, ty, chunk_w, track_h))

    # ========================================================================
    # SECTION: Splash & DVD load screens
    # ========================================================================

    def _dvd_path_is_video(self, path):
        return os.path.splitext(path)[1].lower() in self.DVD_SPLASH_VIDEO_EXTS

    def _dvd_active_splash_ms(self):
        if self.dvd_splash_enabled and self._get_dvd_custom_splash_surface() is not None:
            return self.DVD_CUSTOM_SPLASH_MS
        return self.DVD_LOAD_SCREEN_MS

    def _get_dvd_custom_splash_surface(self):
        path = self._get_console_splash_path("DVD")
        if not path or self._dvd_path_is_video(path):
            self._dvd_custom_splash_surf = None
            self._dvd_custom_splash_surf_path = None
            return None
        if self._dvd_custom_splash_surf is not None and self._dvd_custom_splash_surf_path == path:
            return self._dvd_custom_splash_surf
        try:
            surf = pygame.image.load(path).convert_alpha()
        except Exception as e:
            log.warning("Failed to load custom DVD splash image %s: %s", path, e)
            self._dvd_custom_splash_surf = None
            self._dvd_custom_splash_surf_path = path
            return None
        self._dvd_custom_splash_surf = surf
        self._dvd_custom_splash_surf_path = path
        return surf

    def _is_console_splash_enabled(self, console_key):
        if console_key == "DVD":
            return self.dvd_splash_enabled
        return bool(self.console_splash_enabled.get(console_key, False))

    def _get_console_splash_path(self, console_key):
        """Returns the splash file for a console: the picked one when it is on disk, else <CONSOLE>SplashScreen.png from its folder, else ''."""
        picked = self.dvd_splash_path if console_key == "DVD" else (self.console_splash_path.get(console_key, "") or "")
        return console_splash_file(console_key, picked)

    def _get_console_custom_splash_surface(self, console_key):
        path = self._get_console_splash_path(console_key)
        if not path or self._dvd_path_is_video(path):
            self._console_splash_surf_cache.pop(console_key, None)
            return None
        cached = self._console_splash_surf_cache.get(console_key)
        if cached is not None and cached[0] == path:
            return cached[1]
        try:
            surf = pygame.image.load(path).convert_alpha()
        except Exception as e:
            log.warning("Failed to load custom splash image for %s (%s): %s", console_key, path, e)
            self._console_splash_surf_cache[console_key] = (path, None)
            return None
        self._console_splash_surf_cache[console_key] = (path, surf)
        return surf

    def _draw_theme_backdrop(self, screen, rect):
        """Channel 03's screen with no background picture of its own: the menus' background colour (the theme's background hue) with the screen border over it."""
        # WARNING: owner 2026-11-23: "we are changing the black to match background color and add a border around the edges of the screen matching border color".
        import colorsys
        x, y, w, h = rect
        main_module = sys.modules.get("__main__")
        config = main_module.db.config if main_module is not None and getattr(main_module, "db", None) else {}
        r, g, b = colorsys.hsv_to_rgb(config.get("theme_bg_hue", 220) / 360.0, 0.6, 0.15)
        screen.fill((int(r * 255), int(g * 255), int(b * 255)), rect)
        self._draw_screen_border(screen, rect)

    @staticmethod
    def _screen_border_sizes(h):
        """(line thickness, gap from the screen's edges) of channel 03's screen borders on a screen h pixels tall."""
        k = h / 680.0
        return max(2, int(round(_gov.CH03_BACKDROP_BORDER_PX * k))), max(4, int(round(_gov.CH03_BACKDROP_EDGE_GAP_PX * k)))

    def _draw_screen_border(self, screen, rect):
        """The two borders round channel 03's screen in the theme's border colour, over the theme colour or the background picture: one on the screen's edges, and one set in from the edges by the same gap on all four sides, so the background shows evenly between them; the control hints sit inside the inner one."""
        # WARNING: owner 2026-11-23: "resort the outside border and keep the new one. i think double borders might look cool." The edge border must stay with the inner one.
        # WARNING: owner 2026-11-24: "keep the same gap on the inner border all the way around. right now its got a huge gap on the bottom and the rest is skinny"; the inner border's bottom no longer stops above the control hints.
        x, y, w, h = rect
        border, edge = self._screen_border_sizes(h)
        pygame.draw.rect(screen, self.ui_color, (x, y, w, h), border)
        pygame.draw.rect(screen, self.ui_color, (x + edge, y + edge, w - 2 * edge, h - 2 * edge), border)

    def _get_menu_bg_surface(self):
        path = self.menu_bg_path
        if not path:
            self._menu_bg_surf_cache = None
            return None
        cached = self._menu_bg_surf_cache
        if cached is not None and cached[0] == path:
            return cached[1]
        try:
            surf = pygame.image.load(path).convert_alpha()
        except Exception as e:
            log.warning("Failed to load custom menu background (%s): %s", path, e)
            self._menu_bg_surf_cache = (path, None)
            return None
        self._menu_bg_surf_cache = (path, surf)
        return surf

    def _render_console_splash_video_frame(self, screen, rect):
        x, y, w, h = rect
        vlc = self.vlc_engine
        if vlc is None:
            screen.fill((0, 0, 0), rect)
            return
        try:
            frame = vlc.get_display_frame()
            if frame:
                surf   = pygame.image.frombuffer(frame, (vlc.width, vlc.height), "BGRA")
                scaled = pygame.transform.smoothscale(surf, (w, h))
                screen.blit(scaled, (x, y))
                self._console_splash_video_last_frame = scaled.copy()
                return
        except Exception as e:
            _log_warn_throttled("console_splash_video_blit", "Console splash video frame grab/blit failed: %s", e)
        if self._console_splash_video_last_frame is not None:
            screen.blit(self._console_splash_video_last_frame, (x, y))
            return
        screen.fill((0, 0, 0), rect)

    def _render_dvd_load_screen(self, screen, rect):
        self._ensure_fonts()
        x, y, w, h = rect
        cx = x + w // 2
        screen.fill((0, 0, 0), rect)

        if self.dvd_splash_enabled:
            custom_surf = self._get_dvd_custom_splash_surface()
            if custom_surf is not None:
                screen.blit(_scale_to_canvas(custom_surf, w, h), (x, y))
                return

        elapsed = pygame.time.get_ticks() - getattr(self, "_dvd_splash_start_time", 0)
        pct = max(0, min(100, int(elapsed * 100 / self.DVD_LOAD_SCREEN_MS)))
        msg = "Loading DVD..."

        logo_target_h = max(1, int(h * 0.32))
        logo_centre_y = y + int(h * 0.28)
        logo_surf = self._get_logo("DVD", logo_target_h)
        if logo_surf is not None:
            screen.blit(logo_surf,
                        (cx - logo_surf.get_width() // 2,
                         logo_centre_y - logo_surf.get_height() // 2))
        else:
            f_big = self._font_big or self._font_mid
            lbl_c = f_big.render(CONSOLE_LABELS.get("DVD", "DVD"), True, self.ui_color)
            screen.blit(lbl_c, (cx - lbl_c.get_width() // 2,
                                logo_centre_y - lbl_c.get_height() // 2))

        lbl_m = self._font_mid.render(msg, True, _gov.COLOR_GAME_LOADING_TEXT)
        screen.blit(lbl_m, (cx - lbl_m.get_width() // 2, y + h // 2 - 30))

        import math as _math
        display_pct = int(_math.sqrt(pct / 100.0) * 100) if pct < 100 else 100
        bw = int(w * 0.5); bh = 10
        bx = cx - bw // 2;  by = y + h // 2 + 12
        pygame.draw.rect(screen, _gov.COLOR_GAME_LOADING_BAR_TRACK, (bx, by, bw, bh), border_radius=5)
        filled = int(bw * display_pct / 100)
        if filled > 0:
            pygame.draw.rect(screen, self.ui_color,
                             (bx, by, filled, bh), border_radius=5)
            pygame.draw.circle(screen, self.ui_color,
                               (bx + filled, by + bh // 2), bh)

        lbl_p = self._font_small.render(f"{display_pct}%", True, _gov.COLOR_GAME_LOADING_PERCENT)
        screen.blit(lbl_p, (cx - lbl_p.get_width() // 2, by + bh + 10))

    def _render_dvd_splash_video_frame(self, screen, rect):
        x, y, w, h = rect
        vlc = self.vlc_engine
        if vlc is None:
            screen.fill((0, 0, 0), rect)
            return
        try:
            frame = vlc.get_display_frame()
            if frame:
                surf = pygame.image.frombuffer(frame, (vlc.width, vlc.height), "BGRA")
                surf = self._dvd_true_content_surf(vlc, surf)
                # WARNING: the splash video uses the DVD Screen Mode, not the global Video-tab setting.
                _dvd_mode = "normal"
                try:
                    import sys as _sys
                    _main = _sys.modules.get("__main__")
                    if _main and getattr(_main, "db", None) is not None:
                        _dvd_mode = _main.db.config.get("dvd_screen_mode", "normal")
                except Exception as _swallowed_error:
                    _log_swallowed("ExternalGameDeck._render_dvd_splash_video_frame: import sys as _sys", _swallowed_error)
                _main_blit = None
                try:
                    import sys as _sys
                    _main = _sys.modules.get("__main__")
                    _main_blit = getattr(_main, "_blit_video_with_screen_mode", None)
                except Exception as _swallowed_error:
                    _log_swallowed("ExternalGameDeck._render_dvd_splash_video_frame: import sys as _sys", _swallowed_error)
                if callable(_main_blit):
                    _sp_target, _sp_pa = self._dvd_video_fit(screen, surf, pygame.Rect(x, y, w, h), _dvd_mode)
                    _sp_kw = {}
                    _sp_fit_a = self._dvd_fit_aspect(surf)
                    if _sp_fit_a:
                        _sp_kw["fit_aspect"] = _sp_fit_a
                    _main_blit(screen, surf, _sp_target, mode=_dvd_mode, pixel_aspect=_sp_pa, **_sp_kw)
                else:
                    _aspect_fit_blit(screen, surf, rect)
                _safe_rect = pygame.Rect(rect).clip(screen.get_rect())
                if _safe_rect.width > 0 and _safe_rect.height > 0:
                    self._dvd_splash_video_last_frame = screen.subsurface(_safe_rect).copy()
                return
        except Exception as e:
            _log_warn_throttled("dvd_splash_video_blit", "DVD splash video frame grab/blit failed: %s", e)
        if self._dvd_splash_video_last_frame is not None:
            screen.blit(self._dvd_splash_video_last_frame, (x, y))
            return
        screen.fill((0, 0, 0), rect)

    # ========================================================================
    # SECTION: DVD player rendering
    # ========================================================================

    def _dvd_true_content_surf(self, vlc, surf):
        """Crop VLC's baked-in letterbox/pillarbox bars out of a decoded DVD frame."""
        try:
            dw, dh = vlc._decode_w, vlc._decode_h
            cw, ch = vlc.width, vlc.height
            if dw <= 0 or dh <= 0 or (dw == cw and dh == ch):
                return surf
            ox, oy = vlc._letterbox_offset_x, vlc._letterbox_offset_y
            if ox < 0 or oy < 0 or ox + dw > cw or oy + dh > ch:
                return surf
            return surf.subsurface((ox, oy, dw, dh)).copy()
        except Exception as e:
            _log_warn_throttled("dvd_true_content_surf", "DVD frame crop failed, using padded canvas: %s", e)
            return surf

    def _dvd_fit_aspect(self, surf):
        """Return the standard shape (PICTURE_STANDARD_ASPECTS) Normal mode lays this DVD picture out as."""
        # WARNING: must match _snap_standard_aspect in retro_tv_emulator.py so a disc gets the same bars as a TV station of that shape.
        try:
            main = sys.modules.get("__main__")
            snap = getattr(main, "_snap_standard_aspect", None)
            h = surf.get_height()
            if callable(snap) and h > 0:
                return snap(surf.get_width() / h)
        except Exception as e:
            _log_warn_throttled("dvd_fit_aspect",
                                "DVD standard-shape fit unavailable: %s", e)
        return None

    def _dvd_video_fit(self, screen, surf, rect, mode):
        """(target_rect, pixel_aspect) to hand _blit_video_with_screen_mode for a DVD picture."""
        target = pygame.Rect(rect)
        try:
            main = sys.modules.get("__main__")
            fit = getattr(main, "_dvd_bezel_video_fit", None)
            sh = surf.get_height()
            if callable(fit) and sh > 0:
                aspect = surf.get_width() / sh
                snap = getattr(main, "_snap_standard_aspect", None)
                if callable(snap):
                    aspect = snap(aspect) or aspect
                t, pa = fit(target, screen.get_width(), screen.get_height(),
                            aspect, mode)
                if t.width < target.width or t.height < target.height:
                    bar = getattr(main, "_video_bar_color", None)
                    if callable(bar):
                        screen.fill(bar(), target)
                return t, pa
        except Exception as e:
            _log_warn_throttled("dvd_video_fit",
                                "DVD Bezel fit failed, using plain canvas fit: %s", e)
        return target, 1.0

    def _render_dvd_player(self, screen, rect):
        x, y, w, h = rect
        cx = x + w // 2

        import sys
        main_module = sys.modules.get("__main__")
        if main_module and getattr(main_module, "dvd_engine", None) is not None:
            self.vlc_engine = main_module.dvd_engine

        vlc = self.vlc_engine
        now = pygame.time.get_ticks()

        self._maybe_auto_apply_dvd_captions(vlc)

        if self.dvd_exit_confirm and now - self.dvd_exit_confirm_shown_at >= self._CONFIRM_BURN_IN_MS:
            log.info("[DVD] Quit-confirm popup timed out (burn-in protection) -- dismissing.")
            self.dvd_exit_confirm = False
        if self.dvd_return_menu_confirm and now - self.dvd_return_menu_confirm_shown_at >= self._CONFIRM_BURN_IN_MS:
            log.info("[DVD] Back-to-main-confirm popup timed out (burn-in protection) -- dismissing.")
            self.dvd_return_menu_confirm = False

        if self.dvd_splash_playing:
            splash_elapsed = now - getattr(self, "_dvd_splash_start_time", 0)
            splash_ended = False
            if self._dvd_splash_is_video:
                try:
                    import vlc as raw_vlc
                    if vlc is not None and vlc.player.get_state() in (raw_vlc.State.Ended, raw_vlc.State.Error):
                        splash_ended = True
                except Exception as e:
                    _log_warn_throttled("dvd_splash_video_state", "DVD splash video state check failed: %s", e)
                if splash_elapsed >= self.DVD_SPLASH_VIDEO_MAX_MS:
                    if not splash_ended:
                        log.info("[DVD] Splash video hit its max-duration safety cap -- cutting to main feature.")
                    splash_ended = True
            else:
                splash_ended = splash_elapsed >= self._dvd_active_splash_ms()

            # WARNING: some of a disc's fixes are given to VLC as it opens the disc, so the load screen stays until the disc is known (on a busy PC the open came first, and the fixes were missing).
            if splash_ended and now >= self._dvd_disc_look_until:
                # WARNING: a disc known only after VLC opened it gets none of its fixes: some of them without the ones given at the open draw buttons over the wrong picture.
                if self._dvd_disc_look_until:
                    log.warning("[DVD FIXES] the disc did not say which one it is in time; it plays without fixes")
                    self._dvd_disc_look = None
                self.dvd_splash_playing = False
                self.dvd_splash_done    = True
                self._dvd_main_start_time  = pygame.time.get_ticks()
                self._dvd_main_ever_played = False
                # WARNING: the time-jump check starts over with each video: the last disc's place is not this one's.
                self._dvd_jump_watch_wall = None
                self._dvd_jump_watch_pos = None
                _resume_secs = getattr(self, "_dvd_resume_seek_seconds", 0)
                self._dvd_resume_seek_seconds = 0
                if _dvd_fixes.START_AT_BEGINNING in self._dvd_disc.fixes:
                    # WARNING: such a disc sets its game up at its beginning; a jump past that leaves the game broken.
                    _resume_secs = 0
                self._play_dvd_main(seek_seconds=_resume_secs)
                if _resume_secs:
                    self._set_dvd_osd("RESUMING...", duration_ms=_gov.DVD_RESUME_OSD_MS)
            else:
                if self._dvd_splash_is_video:
                    self._render_dvd_splash_video_frame(screen, rect)
                else:
                    self._render_dvd_load_screen(screen, rect)
                return

        if (not self.dvd_splash_playing and self.dvd_splash_done
                and not self.dvd_exit_confirm and vlc is not None
                and self.dvd_is_disc_image):
            try:
                _t_now_wall = now
                _t_pos = vlc.player.get_time()
                _last_wall = getattr(self, "_dvd_jump_watch_wall", None)
                _last_pos = getattr(self, "_dvd_jump_watch_pos", None)
                if _last_wall is not None and _last_pos is not None and _t_pos is not None and _t_pos >= 0:
                    _wall_delta = _t_now_wall - _last_wall
                    _pos_delta = _t_pos - _last_pos
                    if _wall_delta > 0 and (abs(_pos_delta - _wall_delta) > 1500):
                        _title_now = getattr(vlc, "_current_title", "?")
                        _log_warn_throttled("dvd_time_jump_detected", f"[DVD DEBUG] TIME-JUMP DETECTED: pos {_last_pos}ms -> {_t_pos}ms "
                              f"(delta={_pos_delta}ms) over {_wall_delta}ms of wall time, "
                              f"title={_title_now}")
                        _tj_title_is_menu = None
                        _tj_title_now = getattr(vlc, "_current_title", None)
                        try:
                            _tj_title_is_menu = vlc._title_is_menu(_tj_title_now)
                        except Exception as _swallowed_error:
                            _log_swallowed("ExternalGameDeck._render_dvd_player: _tj_title_is_menu = vlc._title_is_menu(_tj_title_now)", _swallowed_error)
                        _tj_overridden = False
                        if _tj_title_is_menu is False and _tj_title_now is not None:
                            try:
                                _tj_overridden = vlc.record_time_jump_veto_evidence(_tj_title_now)
                            except Exception as _e:
                                _log_warn_throttled("dvd_veto_evidence",
                                                     "record_time_jump_veto_evidence() failed: %s", _e)
                        if (self.dvd_in_menu and _tj_title_is_menu is not False) or _tj_overridden:
                            try:
                                vlc.note_menu_activity()
                            except Exception as _e:
                                _log_warn_throttled("dvd_note_menu_activity",
                                                     "note_menu_activity() failed: %s", _e)
                        try:
                            _tail = vlc.get_recent_vlc_log()
                            if _tail:
                                pass
                        except Exception as _swallowed_error:
                            _log_swallowed("ExternalGameDeck._render_dvd_player: _tail = vlc.get_recent_vlc_log()", _swallowed_error)
                self._dvd_jump_watch_wall = _t_now_wall
                self._dvd_jump_watch_pos = _t_pos
            except Exception as _e:
                _log_warn_throttled("dvd_time_jump_watch", "DVD time-jump watch failed this frame: %s", _e)

        if (not self.dvd_splash_playing and self.dvd_splash_done
                and not self.dvd_exit_confirm and vlc is not None
                and self.dvd_is_disc_image):
            import vlc as raw_vlc
            state = None
            try:
                state = vlc.player.get_state()
            except Exception as e:
                _log_warn_throttled("dvd_iso_state_check", "DVD disc-image state check failed this frame: %s", e)

            if self._dvd_iso_watchdog_armed:
                if state in (raw_vlc.State.Playing, raw_vlc.State.Paused):
                    self._dvd_iso_watchdog_armed = False
                else:
                    _armed_elapsed = now - self._dvd_iso_watchdog_armed_at
                    _fail_reason = None
                    if (state in (raw_vlc.State.Ended, raw_vlc.State.Error)
                            and _armed_elapsed >= self.DVD_ISO_OPEN_FAIL_GRACE_MS):
                        _fail_reason = f"dvdnav reported {state} after {_armed_elapsed}ms -- not a playable disc image"
                    elif now >= self._dvd_iso_watchdog_deadline:
                        _fail_reason = f"timed out after {self.DVD_ISO_OPEN_TIMEOUT_MS}ms (last state={state})"

                    if _fail_reason:
                        self._dvd_iso_watchdog_armed = False
                        try:
                            _vlc_err = vlc.get_last_error()
                        except Exception as _swallowed_error:
                            _log_swallowed("ExternalGameDeck._render_dvd_player: _vlc_err = vlc.get_last_error()", _swallowed_error)
                            _vlc_err = ""
                        try:
                            _vlc_log_tail = vlc.get_recent_vlc_log(max_lines=_gov.DVD_FAIL_LOG_LINES)
                        except Exception as _swallowed_error:
                            _log_swallowed("ExternalGameDeck._render_dvd_player: _vlc_log_tail = vlc.get_recent_vlc_log()", _swallowed_error)
                            _vlc_log_tail = ""
                        log.warning(f"[DVD DEBUG] disc-open watchdog FAILED (source={self.dvd_file_path!r}): "
                              f"{_fail_reason} -- libVLC error: {_vlc_err or '(none reported -- check vlc-debug.log tail below, libvlc_errmsg() is unreliable across threads)'} "
                              f"-- bailing out to DVD list.")
                        try: vlc.stop()
                        except Exception as e:
                            log.warning("VLC stop after ISO-open watchdog failure failed: %s", e)
                        self.dvd_playback_active = False
                        self.dvd_splash_done = False
                        self.dvd_paused_frame = None
                        self.dvd_in_menu = False
                        self.mode = "ROMLIST"
                        if not _gd_is_drive_responsive(self.dvd_file_path):
                            self.note_drive_launch_failure(self.dvd_file_path)
                        # WARNING: owner 2026-12-17 ("make sure everything says what it should when an error goes off"): the reason goes to the banner bar; the empty-list text shows only when the list is empty, and the rescan below clears it.
                        _err_lower = (_vlc_err or "").lower() + " " + (_vlc_log_tail or "").lower()
                        if not _gd_is_drive_responsive(self.dvd_file_path):
                            self._show_game_message("Drive not responding — can't play this right now")
                        elif "css" in _err_lower or "scrambl" in _err_lower or "decrypt" in _err_lower:
                            self._show_game_message("Disc is CSS-encrypted — libdvdcss is missing")
                        elif "dvdnav error" in _err_lower or "dvdnav warning" in _err_lower or "cannot open dvd" in _err_lower:
                            # WARNING: Wine test 2026-12-17 (a file of random bytes named .iso): VLC's DVD reader ran and said "cannot open DVD", then VLC logged "no access modules matched"; the reader ran, so the image itself is not a DVD, not DVD support missing.
                            self._show_game_message(f"Not a playable DVD image: {os.path.basename(self.dvd_file_path)}")
                        elif "access module" in _err_lower or "no suitable" in _err_lower:
                            self._show_game_message("DVD support is missing from this VLC install")
                        elif _vlc_err:
                            self._show_game_message(f"Could not open disc image ({_vlc_err})")
                        else:
                            self._show_game_message(f"Could not open disc image: {os.path.basename(self.dvd_file_path)}")
                        self._scan_roms("DVD")
                        return

            if getattr(self, "_dvd_menu_manual_override", False):
                pass
            else:
                try:
                    candidate_in_menu = vlc.is_menu_active()
                except Exception as _swallowed_error:
                    _log_swallowed("ExternalGameDeck._render_dvd_player: candidate_in_menu = vlc.is_menu_active()", _swallowed_error)
                    candidate_in_menu = self.dvd_in_menu
                if candidate_in_menu != self._dvd_menu_flip_candidate:
                    self._dvd_menu_flip_candidate = candidate_in_menu
                    self._dvd_menu_flip_since = now
                elif (candidate_in_menu != self.dvd_in_menu
                        and now - self._dvd_menu_flip_since >= self.DVD_MENU_FLIP_DEBOUNCE_MS):
                    self.dvd_in_menu = candidate_in_menu

        if (not self.dvd_splash_playing and self.dvd_splash_done
                and not self.dvd_exit_confirm and vlc is not None
                and not getattr(self, '_dvd_pending_pause', False)
                and pygame.time.get_ticks() > getattr(self, "_dvd_main_start_time", 0) + 2000):
            try:
                import vlc as raw_vlc
                state = vlc.player.get_state()
                if state == raw_vlc.State.Playing:
                    self._dvd_main_ever_played = True
                if (not self.dvd_is_disc_image and not getattr(self, "_dvd_main_ever_played", False)
                        and not getattr(self, "dvd_resume_pending", False)):
                    _open_wait = now - getattr(self, "_dvd_main_start_time", now)
                    # WARNING: a file that reached its end without ever playing could not be played (VLC calls a file of bad bytes Ended, not Error).
                    _open_failed = (state in (raw_vlc.State.Error, raw_vlc.State.Ended) and _open_wait >= self.DVD_ISO_OPEN_FAIL_GRACE_MS) \
                        or _open_wait >= self.MEDIA_PLAYER_OPEN_TIMEOUT_MS
                    if _open_failed:
                        _bad_name = os.path.basename(self.dvd_file_path)
                        log.warning(f"[DVD] The media player never started {_bad_name!r}: state={state} after {_open_wait}ms -- back to the list.")
                        try: vlc.stop()
                        except Exception as e:
                            log.warning("VLC stop after a media player open failure failed: %s", e)
                        self.dvd_playback_active = False
                        self.dvd_splash_done     = False
                        self.dvd_paused_frame    = None
                        self.dvd_in_menu         = False
                        self.mode = "ROMLIST"
                        if not _gd_is_drive_responsive(self.dvd_file_path):
                            self.note_drive_launch_failure(self.dvd_file_path)
                            self._show_game_message("Drive not responding — can't play this right now")
                        else:
                            self._show_game_message(f"Could not play: {_bad_name}")
                        return
                if state not in (raw_vlc.State.Ended, raw_vlc.State.Stopped):
                    self._dvd_end_state_since = None
                if (state in (raw_vlc.State.Ended, raw_vlc.State.Stopped)
                        and getattr(self, "_dvd_main_ever_played", False)
                        and not getattr(self, "dvd_resume_pending", False)):
                    if self._dvd_end_state_since is None:
                        self._dvd_end_state_since = now
                    if now - self._dvd_end_state_since >= self.DVD_END_STATE_GRACE_MS:
                        try:
                            _title_at_bail = getattr(vlc, "_current_title", "?")
                        except Exception as _swallowed_error:
                            _log_swallowed("ExternalGameDeck._render_dvd_player: _title_at_bail = getattr(vlc, '_current_title', '?')", _swallowed_error)
                            _title_at_bail = "?"
                        log.warning(f"[DVD DEBUG] END-STATE WATCHDOG FIRED: state={state} "
                              f"title={_title_at_bail} grace_elapsed_ms={now - self._dvd_end_state_since} "
                              f"(threshold={self.DVD_END_STATE_GRACE_MS}ms) -- bailing out to ROMLIST.")
                        try:
                            _tail = vlc.get_recent_vlc_log()
                            if _tail:
                                pass
                        except Exception as _swallowed_error:
                            _log_swallowed("ExternalGameDeck._render_dvd_player: _tail = vlc.get_recent_vlc_log()", _swallowed_error)
                        self.dvd_playback_active = False
                        self.dvd_splash_done     = False
                        self.dvd_paused_frame    = None
                        self.dvd_in_menu         = False
                        if self.dvd_file_path:
                            self._dvd_clear_resume_position(self.dvd_file_path)
                        self.mode = "ROMLIST"
                        self._scan_is_background = True
                        self._scan_roms("DVD")
                        return
            except Exception as e:
                _log_warn_throttled("dvd_main_end_check", "DVD main-video-ended state check failed this frame: %s", e)

        frame_drawn = False
        if getattr(self, 'dvd_awaiting_resume', False):
            screen.fill((0, 0, 0), rect)
            frame_drawn = True
        if not frame_drawn and vlc is not None:
            try:
                if getattr(self, '_dvd_pending_pause', False):
                    try:
                        import vlc as _rvlc
                        if vlc.player.get_state() == _rvlc.State.Playing:
                            vlc.player.pause()
                            self._dvd_pending_pause = False
                    except Exception as e:
                        _log_warn_throttled("dvd_pending_pause", "Deferred DVD pause application failed this frame: %s", e)

                frame = vlc.get_display_frame()
                if frame:
                    try:
                        _main_mod_mute = sys.modules.get("__main__")
                        if _main_mod_mute and hasattr(_main_mod_mute, "_lift_buffering_mute"):
                            _mute_ch = (_main_mod_mute.app_state.get("current_channel", "03")
                                        if hasattr(_main_mod_mute, "app_state") else "03")
                            _main_mod_mute._lift_buffering_mute(_mute_ch, "dvd-first-frame")
                    except Exception as _e:
                        _log_warn_throttled("dvd_lift_buffering_mute",
                                             "DVD first-frame mute-guard lift failed: %s", _e)
                    surf = pygame.image.frombuffer(frame, (vlc.width, vlc.height), "BGRA")
                    surf = self._dvd_true_content_surf(vlc, surf)
                    _dvd_mode = "normal"
                    _main_mod_bl = sys.modules.get("__main__")
                    if _main_mod_bl and hasattr(_main_mod_bl, "db") and _main_mod_bl.db is not None:
                        _dvd_mode = _main_mod_bl.db.config.get("dvd_screen_mode", "normal")
                    _dvd_blit_geom = {}
                    _dvd_blit_timing = {}
                    _dvd_fit_rect, _dvd_fit_pa = pygame.Rect(x, y, w, h), 1.0
                    if _main_mod_bl and hasattr(_main_mod_bl, "_blit_video_with_screen_mode"):
                        _dvd_fit_rect, _dvd_fit_pa = self._dvd_video_fit(
                            screen, surf, pygame.Rect(x, y, w, h), _dvd_mode)
                        _dvd_fit_kw = {}
                        _dvd_fit_a = self._dvd_fit_aspect(surf)
                        if _dvd_fit_a:
                            _dvd_fit_kw["fit_aspect"] = _dvd_fit_a
                        _main_mod_bl._blit_video_with_screen_mode(
                            screen, surf, _dvd_fit_rect, mode=_dvd_mode,
                            geom_out=_dvd_blit_geom, timing_out=_dvd_blit_timing,
                            pixel_aspect=_dvd_fit_pa, **_dvd_fit_kw)
                        _dvd_rbg_key = (
                            (x, y, w, h), surf.get_size(), _dvd_mode,
                            # WARNING: the place is left out: Pan and Scan moves the picture a little every frame, and only a change of mode or size is news for the log.
                            (_dvd_blit_geom.get("draw_w"), _dvd_blit_geom.get("draw_h")) if _dvd_blit_geom else None,
                            tuple(_dvd_fit_rect), round(_dvd_fit_pa, 4),
                        )
                        if getattr(self, "_dvd_real_blit_log_key", None) != _dvd_rbg_key:
                            self._dvd_real_blit_log_key = _dvd_rbg_key
                            _dw = _dvd_blit_geom.get("draw_w")
                            _dh = _dvd_blit_geom.get("draw_h")
                            log.info(
                                "[DVD REAL VIDEO BLIT] mode=%s target_rect=%s fit_rect=%s pixel_aspect=%.4f "
                                "true_content_surf=%sx%s "
                                "actual_draw=(%s,%s,%s,%s) actual_draw_aspect=%s",
                                _dvd_mode, (x, y, w, h), tuple(_dvd_fit_rect), _dvd_fit_pa,
                                surf.get_width(), surf.get_height(),
                                _dvd_blit_geom.get("dest_x"), _dvd_blit_geom.get("dest_y"), _dw, _dh,
                                ("%.4f" % (_dw / _dh)) if _dw and _dh else None,
                            )
                    else:
                        _aspect_fit_blit(screen, surf, (x, y, w, h))
                    self._dvd_picture_rect = ((_dvd_blit_geom["dest_x"], _dvd_blit_geom["dest_y"], _dvd_blit_geom["draw_w"], _dvd_blit_geom["draw_h"])
                                              if all(_dvd_blit_geom.get(_k) is not None for _k in ("dest_x", "dest_y", "draw_w", "draw_h")) else tuple(_dvd_fit_rect))
                    # WARNING: clip before subsurface() so the rectangle stays inside the screen.
                    _safe_rect = pygame.Rect(x, y, w, h).clip(screen.get_rect())
                    if _safe_rect.width > 0 and _safe_rect.height > 0:
                        self.dvd_paused_frame = screen.subsurface(_safe_rect).copy()
                    frame_drawn = True
            except Exception as e:
                _log_warn_throttled("dvd_frame_blit", "DVD frame grab/blit failed this frame: %s", e)
        if not frame_drawn and self.dvd_paused_frame is not None:
            screen.blit(self.dvd_paused_frame, (x, y))
            frame_drawn = True
        if not frame_drawn:
            screen.fill((0, 0, 0), rect)
        if self._dvd_disc.fixes:
            self._tend_dvd_disc_screen()
            self._draw_dvd_disc_highlight(screen, self._dvd_picture_rect)

        if not self.dvd_exit_confirm and not self.dvd_return_menu_confirm:
            _main_mod = sys.modules.get("__main__")
            _menu_open = bool(_main_mod and (
                _main_mod.app_state.get("show_menu", False) or
                _main_mod.app_state.get("show_splash", False) or
                _main_mod.app_state.get("show_quit_confirm", False)
            ))
            if not _menu_open:
                self._poll_dvd_hold()

        try:
            import colorsys as _cs, sys as _sys2
            _main_mod2 = _sys2.modules.get("__main__")
            _hue = (_main_mod2.db.config.get("theme_ui_hue", 140)
                    if (_main_mod2 and hasattr(_main_mod2, "db") and _main_mod2.db)
                    else 140)
            _r, _g, _b = _cs.hsv_to_rgb(_hue / 360.0, 0.90, 1.00)
            ui_col = (int(_r * 255), int(_g * 255), int(_b * 255))
        except Exception as _swallowed_error:
            _log_swallowed("ExternalGameDeck._render_dvd_player: import colorsys as _cs, sys as _sys2", _swallowed_error)
            ui_col = getattr(self, 'ui_color', _gov.DEFAULT_THEME["ui"])

        if self.dvd_osd_msg and now < self.dvd_osd_until:
            icon_key = self._DVD_OSD_ICON_MAP.get(self.dvd_osd_msg)
            if icon_key:
                self._draw_dvd_osd_icon(screen, cx, y + h - 94, icon_key, ui_col, radius=46)
            else:
                f_osd   = _cached_font("Courier New", 44, bold=True)
                osd_lbl = f_osd.render(self.dvd_osd_msg, True, ui_col)
                screen.blit(osd_lbl, (cx - osd_lbl.get_width() // 2, y + h - 120))

        if self.dvd_exit_confirm:
            self._draw_exit_prompt(screen, cx, y, h, "EXIT DVD PLAYER?")

        if self.dvd_return_menu_confirm:
            import colorsys
            main_module2  = sys.modules.get("__main__")
            theme_bg_hue  = 220
            theme_ui_hue  = 140
            if main_module2 and hasattr(main_module2, "db"):
                theme_bg_hue  = main_module2.db.config.get("theme_bg_hue", 220)
                theme_ui_hue  = main_module2.db.config.get("theme_ui_hue", 140)

            box_w, box_h = 500, 200
            box_x = cx - box_w // 2
            box_y = y + h // 2 - box_h // 2

            r_bg, g_bg, b_bg = colorsys.hsv_to_rgb(theme_bg_hue / 360.0, 0.85, 0.18)
            r_ui, g_ui, b_ui = colorsys.hsv_to_rgb(theme_ui_hue / 360.0, 0.90, 1.00)
            rgb_bg     = (int(r_bg * 255), int(g_bg * 255), int(b_bg * 255))
            accent_col = (int(r_ui * 255), int(g_ui * 255), int(b_ui * 255))

            # WARNING: "Are You Sure" boxes always render fully opaque, regardless of the menu transparency slider.
            alpha_val = 255
            overlay   = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
            overlay.fill((rgb_bg[0], rgb_bg[1], rgb_bg[2], alpha_val))
            screen.blit(overlay, (box_x, box_y))
            pygame.draw.rect(screen, accent_col, (box_x, box_y, box_w, box_h), 2, border_radius=4)

            f_title = _cached_font("Courier New", 22, bold=True)
            f_btn   = _cached_font("Courier New", 17, bold=True)
            f_hint2 = _cached_font("Courier New", 17, bold=True)

            lbl_q = f_title.render("RETURN TO MAIN MENU?", True, _gov.COLOR_ARCADE_GOLD)
            screen.blit(lbl_q, (cx - lbl_q.get_width() // 2, box_y + 25))

            btn_y = box_y + 85
            _ui.draw_popup_yes_no(screen, cx, btn_y, self.dvd_return_menu_selection, True, f_btn, accent_col)
            _ui.draw_key_hint_fitted(screen, [("a", "d"), "SELECT", ("enter",), "CONFIRM"], cx,
                                     box_y + box_h - 35 + f_hint2.get_height() // 2, "Courier New", 17,
                                     _gov.COLOR_GAME_POPUP_HINT, box_w - 20)

    # ========================================================================
    # SECTION: Libretro: cores & XInput map
    # ========================================================================

    def _has_libretro_core(self, console):
        saved = self.emulator_config.get(console)
        path = resolve_active_core_path(console, saved, self.cores_dir)
        if path is None:
            log.warning(f"[LIBRETRO] {console}: no core to play with ({saved or 'none set'}) "
                  f"-- add one with Select Core or Download Cores")
        return path

    def _apply_menu_nav_mapping_from_libretro_map(self):
        apply_menu_nav_mapping(self._libretro_xinput_map.get("MENU", {}).get(1, {}))

    def _ensure_xi_map(self, console, player=1):
        per_console = self._libretro_xinput_map.get(console)
        if per_console is None or player not in per_console:
            self._build_default_libretro_xinput_map(console, player)
        return self._libretro_xinput_map[console][player]

    def _build_default_libretro_xinput_map(self, console, player=1):
        per_console = self._libretro_xinput_map.setdefault(console, {})
        console_map = per_console.setdefault(player, {})
        saved = self._load_libretro_xinput_map(console, player)

        if console == "MENU":
            if not saved and player != 1:
                if 1 not in per_console:
                    self._build_default_libretro_xinput_map("MENU", 1)
                console_map.update(per_console[1])
                return
            for btn_name, xi_bit in saved.items():
                console_map.setdefault(btn_name, xi_bit)
            cdef = _get_console_def("MENU")
            for xi_bit, btn_name in cdef.get("xinput_map", {}).items():
                if btn_name not in console_map:
                    console_map[btn_name] = xi_bit
            return

        if not saved and player != 1:
            if 1 not in per_console:
                self._build_default_libretro_xinput_map(console, 1)
            console_map.update(per_console[1])
            return

        cdef = _get_console_def(console)
        # WARNING: personal per-console overrides load first and always win; owner 2026-12-04: a saved name the console's pad no longer has (the Master System's old Genesis buttons) is left out, so it presses nothing in a game.
        known = set(cdef.get("buttons", [])) | set(cdef.get("xinput_map", {}).values())
        for btn_name, xi_bit in saved.items():
            if btn_name in known:
                console_map.setdefault(btn_name, xi_bit)

        static_xinput_map = cdef.get("xinput_map", {})
        static_by_name = {name: bit for bit, name in static_xinput_map.items()}
        for btn_name in cdef.get("buttons", []):
            if btn_name in console_map:
                continue
            xi_bit = static_by_name.get(btn_name)
            if xi_bit is not None:
                console_map[btn_name] = xi_bit

    @staticmethod
    def _xi_map_key(console, player=1):
        if player is None or player <= 1:
            return f"{console}_xinput_map"
        return f"{console}_xinput_map_p{player}"

    def _load_libretro_xinput_map(self, console, player=1):
        try:
            cfg_path = resolve_emulator_config_path()
            if os.path.exists(cfg_path):
                data = read_emulator_config_file(cfg_path)
                saved = data.get(self._xi_map_key(console, player), {})
                out = {}
                for btn_name, xi_label in saved.items():
                    xi_bit = _XI_LABEL_TO_BIT.get(xi_label)
                    if xi_bit is not None:
                        out[btn_name] = xi_bit
                return out
        except Exception as e:
            log.warning(f"[GAMEDECK MAPPING] Gamepad-map load failed for {console} player {player} (using defaults): {e}")
        return {}

    def _save_libretro_xinput_map(self, console, player=None):
        if player is None:
            player = getattr(self, "_active_mapping_player", 1) or 1
        try:
            cfg_path = resolve_emulator_config_path()
            data = {}
            if os.path.exists(cfg_path):
                data = read_emulator_config_file(cfg_path)
            console_map = self._libretro_xinput_map.get(console, {}).get(player, {})
            key = self._xi_map_key(console, player)
            data[key] = {
                btn_name: _XI_LABELS.get(xi_bit, "")
                for btn_name, xi_bit in console_map.items()
                if xi_bit in _XI_LABELS
            }
            write_emulator_config_file(cfg_path, data)
        except Exception as e:
            log.warning(f"[GAMEDECK MAPPING] Gamepad-map save failed for {console} player {player}: {e}")

    _MAX_ARCHIVE_ENTRIES = _gov.GAME_ARCHIVE_MAX_ENTRIES
    _MAX_EXTRACT_ENTRY_BYTES = _gov.GAME_ARCHIVE_MAX_ENTRY_BYTES
    _MAX_ARCHIVE_COMPRESSION_RATIO = _gov.GAME_ARCHIVE_MAX_COMPRESSION_RATIO

    # ========================================================================
    # SECTION: Libretro: ROM archive extraction
    # ========================================================================

    def _extract_rom_from_zip(self, console, archive_path):
        ext = os.path.splitext(archive_path)[1].lower()
        if ext not in ARCHIVE_EXTS:
            return archive_path

        real_exts = [e for e in ROM_EXTENSIONS.get(console, []) if e not in ARCHIVE_EXTS]
        cache_dir = os.path.join(self.base_dir, "assets", "roms", console, ".extracted_cache")
        base_name = os.path.basename(archive_path)

        if not real_exts:
            return archive_path

        try:
            with open(archive_path, "rb") as _f:
                magic = _f.read(8)
        except Exception as _e:
            magic = b""
            log.warning(f"[LIBRETRO DBG] Could not read archive for sniffing: {_e}")

        # WARNING: owner 2026-12-18 (his Mario Kart Double Dash download, a 7-Zip archive named .zip): an archive is opened by what it holds, not its name; a .zip that is 7-Zip or RAR goes to 7-Zip.
        kind = ".7z" if magic[:6] == b"7z\xbc\xaf'\x1c" else ".rar" if magic[:4] == b"Rar!" else ext
        if kind != ext:
            log.info(f"[LIBRETRO] {base_name} is a {kind[1:].upper()} archive under a {ext} name; 7-Zip opens it")
        try:
            if kind == ".zip":
                with zipfile.ZipFile(archive_path, "r") as zf:
                    all_entries = zf.infolist()
                    if len(all_entries) > self._MAX_ARCHIVE_ENTRIES:
                        log.warning(f"[LIBRETRO] Refusing to extract {base_name}: "
                              f"{len(all_entries)} entries exceeds the "
                              f"{self._MAX_ARCHIVE_ENTRIES}-entry safety cap")
                        return None
                    candidates = [
                        info for info in all_entries
                        if not info.is_dir()
                        and os.path.splitext(info.filename)[1].lower() in real_exts
                    ]
                    if not candidates:
                        log.warning(f"[LIBRETRO] No {console} ROM found inside zip: {base_name}")
                        return None
                    chosen = max(candidates, key=lambda info: info.file_size)

                    if chosen.file_size > self._MAX_EXTRACT_ENTRY_BYTES:
                        log.warning(f"[LIBRETRO] Refusing to extract {base_name}: "
                              f"declared size {chosen.file_size} bytes for "
                              f"{os.path.basename(chosen.filename)} exceeds the "
                              f"{self._MAX_EXTRACT_ENTRY_BYTES}-byte safety cap")
                        return None
                    _ratio = chosen.file_size / max(chosen.compress_size, 1)
                    if _ratio > self._MAX_ARCHIVE_COMPRESSION_RATIO:
                        log.warning(f"[LIBRETRO] Refusing to extract {base_name}: "
                              f"{os.path.basename(chosen.filename)} has a "
                              f"{_ratio:.0f}x compression ratio, exceeding the "
                              f"{self._MAX_ARCHIVE_COMPRESSION_RATIO}x safety cap "
                              f"(possible archive bomb)")
                        return None

                    os.makedirs(cache_dir, exist_ok=True)
                    zip_stem   = os.path.splitext(base_name)[0]
                    entry_base = os.path.basename(chosen.filename)
                    out_path   = os.path.join(cache_dir, f"{zip_stem}__{entry_base}")

                    if not (os.path.exists(out_path) and os.path.getsize(out_path) == chosen.file_size):
                        with zf.open(chosen, "r") as src, open(out_path, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        log.info(f"[LIBRETRO] Extracted {entry_base} from {base_name}")
                    _touch_extracted_rom(out_path)
                    return out_path

            else:
                if _7ZIP_EXE is None:
                    log.warning(f"[LIBRETRO] Cannot extract {base_name} — 7-Zip not found")
                    return None
                if not _7zip_opens(kind):
                    log.warning(f"[LIBRETRO] Cannot extract {base_name}: the app's 7-Zip is 7za.exe, which has no RAR; "
                                f"put 7z.exe and 7z.dll from a full 7-Zip in tools\\7zip")
                    return None

                list_r = subprocess.run(
                    [_7ZIP_EXE, "l", "-slt", archive_path],
                    capture_output=True, text=True, timeout=_wait_s("WAIT_GAME_DECK_EXTRACT_ROM_FROM_ZIP_TIMEOUT", 30), **_SEVENZIP_RUN_KW,
                )
                if list_r.returncode != 0:
                    log.warning(f"[LIBRETRO] 7z list failed for {base_name}: "
                          f"{list_r.stderr.strip()}")
                    return None

                names        = []
                sizes        = {}
                packed_sizes = {}
                _cur         = None
                for _line in list_r.stdout.splitlines():
                    if _line.startswith("Path = "):
                        _cur = _line[7:].strip()
                    elif _line.startswith("Size = ") and _cur is not None:
                        try:
                            sizes[_cur] = int(_line[7:].strip())
                        except ValueError as _caught:
                            _log_swallowed("_extract_rom_from_zip: sizes[_cur] = int(_line[7:].strip())", _caught)
                            sizes[_cur] = 0
                        names.append(_cur)
                    elif _line.startswith("Packed Size = ") and _cur is not None:
                        try:
                            packed_sizes[_cur] = int(_line[14:].strip())
                        except ValueError as caught_error:
                            _log_swallowed("game_deck: reading a packed size from 7-Zip's list", caught_error)
                    elif _line == "" and _cur is not None:
                        _cur = None

                if len(names) > self._MAX_ARCHIVE_ENTRIES:
                    log.warning(f"[LIBRETRO] Refusing to extract {base_name}: "
                          f"{len(names)} entries exceeds the "
                          f"{self._MAX_ARCHIVE_ENTRIES}-entry safety cap")
                    return None

                candidates = [
                    n for n in names
                    if os.path.splitext(n)[1].lower() in real_exts
                ]
                if not candidates:
                    log.warning(f"[LIBRETRO] No {console} ROM found inside 7z: {base_name}")
                    return None

                chosen = max(candidates, key=lambda n: sizes.get(n, 0))

                _chosen_size = sizes.get(chosen, 0)
                if _chosen_size > self._MAX_EXTRACT_ENTRY_BYTES:
                    log.warning(f"[LIBRETRO] Refusing to extract {base_name}: "
                          f"declared size {_chosen_size} bytes for "
                          f"{os.path.basename(chosen)} exceeds the "
                          f"{self._MAX_EXTRACT_ENTRY_BYTES}-byte safety cap")
                    return None
                _chosen_packed = packed_sizes.get(chosen)
                if _chosen_packed is not None:
                    _ratio = _chosen_size / max(_chosen_packed, 1)
                    if _ratio > self._MAX_ARCHIVE_COMPRESSION_RATIO:
                        log.warning(f"[LIBRETRO] Refusing to extract {base_name}: "
                              f"{os.path.basename(chosen)} has a {_ratio:.0f}x "
                              f"compression ratio, exceeding the "
                              f"{self._MAX_ARCHIVE_COMPRESSION_RATIO}x safety cap "
                              f"(possible archive bomb)")
                        return None

                zip_stem   = os.path.splitext(base_name)[0]
                target_dir = os.path.join(cache_dir, f"{zip_stem}__7z")
                out_path   = os.path.join(target_dir, os.path.basename(chosen))

                cached_ok = (
                    os.path.exists(out_path)
                    and os.path.getsize(out_path) == sizes.get(chosen, -1)
                )
                if not cached_ok:
                    os.makedirs(target_dir, exist_ok=True)
                    # WARNING: owner 2026-12-18: a disc game unpacks to over a gigabyte; the time allowed grows with its size, so a big game on a slow drive is not cut off half way.
                    ext_r = subprocess.run(
                        [_7ZIP_EXE, "e", archive_path,
                         "-o" + target_dir, chosen, "-y"],
                        capture_output=True, text=True, timeout=archive_extract_seconds(_chosen_size), **_SEVENZIP_RUN_KW,
                    )
                    if ext_r.returncode != 0:
                        log.warning(f"[LIBRETRO] 7z extraction failed for {base_name}: "
                              f"{ext_r.stderr.strip()}")
                        return None
                    log.info(f"[LIBRETRO] Extracted {os.path.basename(chosen)} "
                          f"from {base_name}")
                else:
                    pass

                if not os.path.exists(out_path):
                    log.warning(f"[LIBRETRO] 7z extraction reported success but output "
                          f"not found: {base_name}")
                    return None
                _touch_extracted_rom(out_path)
                return out_path

        except Exception as e:
            log.warning(f"[LIBRETRO] {kind[1:].upper()} extraction failed for {archive_path}: {e}")
            return None

    # ========================================================================
    # SECTION: Libretro: launch & loading
    # ========================================================================

    def _launch_libretro(self, console, rom_path):
        self.emulator_loading  = True
        self.emulator_load_pct = 0
        self.emulator_load_msg = f"Loading {console}..."
        self.active_console    = console
        self.mode               = "GAME"
        # WARNING: clear the previous game's source path so a newly-starting ROM never looks like an active reader.
        self._libretro_rom_path = ""
        self._pause_reasons.clear()

        self._console_splash_is_video = False
        self._console_splash_video_last_frame = None
        if self._is_console_splash_enabled(console):
            _c_splash_path = self._get_console_splash_path(console)
            if _c_splash_path and self._dvd_path_is_video(_c_splash_path) and os.path.exists(_c_splash_path):
                try:
                    _handed = self.vlc_engine.play_file_segmented(_c_splash_path, 0, gain=1.0)
                    self._console_splash_is_video = bool(_handed)
                except Exception as e:
                    log.warning("Failed to start console splash video for %s: %s", console, e)
                    self._console_splash_is_video = False
        self._console_splash_start_time = pygame.time.get_ticks()

        _display_name = os.path.basename(rom_path)

        if (self._libretro_core is not None
                and self._prev_libretro_console
                and self._prev_libretro_console != console):
            if self._libretro_auto_save:
                self._libretro_core.save_state(slot=self._libretro_core.oldest_slot(_gov.GAME_SAVE_SLOTS))
            self._libretro_core.unload()
            self._libretro_core = None

        _reuse_core = None
        if self._libretro_core is not None and self._libretro_core.is_loaded:
            if self._libretro_auto_save:
                self._libretro_core.save_state(slot=self._libretro_core.oldest_slot(_gov.GAME_SAVE_SLOTS))
            self._libretro_core.unload_game()
            _reuse_core = self._libretro_core

        self._libretro_core       = None
        self._libretro_console    = console
        self._libretro_loading    = True
        self._libretro_load_start = pygame.time.get_ticks()
        pad_poller_ensure()
        self._libretro_100_reached_at = None
        self._libretro_load_tau_ms = _LIBRETRO_LOAD_TAU_MS.get(console, _LIBRETRO_LOAD_TAU_MS_DEFAULT)
        self._libretro_first_frame_giveup_ms = _LIBRETRO_FIRST_FRAME_GIVEUP_MS.get(
            console, _LIBRETRO_FIRST_FRAME_GIVEUP_MS_DEFAULT)
        log.info(f"[LIBRETRO] Launching {console}: {_display_name}")

        self._libretro_launch_request_id += 1
        req_id = self._libretro_launch_request_id
        with self._libretro_launch_lock:
            self._libretro_launch_result = None
        self._libretro_launch_pending = True
        self._libretro_launch_path = rom_path
        self._libretro_launch_thread = threading.Thread(
            target=self._launch_libretro_worker,
            args=(req_id, console, rom_path, _display_name, _reuse_core),
            daemon=True, name="LaunchLibretroWorker",
        )
        self._libretro_launch_thread.start()

    def _stop_console_splash_video(self):
        """Stops a console splash video that is still playing on the video engine, so its sound never runs on over the game or the ROM list."""
        if not self._console_splash_is_video:
            return
        self._console_splash_is_video = False
        self._console_splash_video_last_frame = None
        try:
            if self.vlc_engine is not None:
                self.vlc_engine.stop()
        except Exception as e:
            log.warning("Stopping the console splash video failed: %s", e)

    def _launch_libretro_worker(self, req_id, console, rom_path, display_name, reuse_core):
        result = {"req_id": req_id, "console": console, "display_name": display_name}
        _owned_core = None
        _border_job = self._start_border_prep(console)
        try:
            extracted = self._extract_rom_from_zip(console, rom_path)
            if extracted is None:
                result["error"] = f"Could not open: {display_name} (bad or unsupported archive)"
                self._publish_libretro_launch_result(result)
                return

            if reuse_core is not None:
                core = reuse_core
            else:
                core = build_core_for_console(console, self.base_dir, self.emulator_config.get(console),
                                               self.active_bios.get(console))
                if core is None:
                    result["error"] = f"Could not start the {console} core — see the log"
                    self._publish_libretro_launch_result(result)
                    return
                _owned_core = core

            if hasattr(core, "set_variable"):
                core.set_variable("mgba_sgb_borders", "OFF")
            try:
                import core_options as _core_opts
                _main = sys.modules.get("__main__")
                if _main is not None and getattr(_main, "db", None) is not None:
                    _core_opts.apply_to_core(core, console, _main.db.config, adapters=getattr(_main.db, "_detected_gpu_adapters", None))
            except Exception as _opts_error:
                _log_swallowed("ExternalGameDeck._launch_libretro_worker: handing the Core Options to the core", _opts_error)

            if not _gd_is_drive_responsive(extracted):
                result["drive_failed_path"] = extracted
                result["error"] = f"Drive not responding: {display_name}"
                self._publish_libretro_launch_result(result)
                return

            if not core.load_rom(extracted):
                result["error"] = _load_failure_words(getattr(core, "load_failure", ""), console, display_name)
                self._publish_libretro_launch_result(result)
                return

            result["core"]     = core
            result["rom_path"] = extracted
            if _border_job is not None:
                _border_job[0].join()
                result["border"] = _border_job[1].get("prepared")
            _owned_core = None
        except Exception as e:
            log.warning("libretro launch worker failed for %s: %s", console, e)
            result["error"] = f"Failed to load: {display_name}"
        finally:
            if _owned_core is not None:
                try:
                    _owned_core.unload()
                except Exception as _ue:
                    log.warning("_launch_libretro_worker: cleanup unload failed: %s", _ue)
        self._publish_libretro_launch_result(result)

    def _publish_libretro_launch_result(self, result):
        with self._libretro_launch_lock:
            self._libretro_launch_result = result

    def _reap_abandoned_libretro_launch(self, abandoned_req_id):
        """Reap a core.load_rom() result that arrives after its loading screen already gave up; that background call cannot be cancelled."""
        deadline = time.time() + _gov.GAME_LATE_CORE_LOAD_WAIT_SECONDS
        while time.time() < deadline:
            with self._libretro_launch_lock:
                result = self._libretro_launch_result
            if result is not None and result.get("req_id") == abandoned_req_id:
                core = result.get("core")
                if core is not None:
                    try: core.unload()
                    except Exception as e:
                        log.warning("_reap_abandoned_libretro_launch: unload failed: %s", e)
                    log.warning(f"[LIBRETRO] Reaped a late-arriving core load from a "
                          f"timed-out launch (req_id={abandoned_req_id}) that "
                          f"finished after all -- unloaded it.")
                return
            time.sleep(_gov.GAME_LATE_CORE_LOAD_POLL_SECONDS)

    def _poll_libretro_launch(self):
        if not self._libretro_launch_pending:
            return False

        with self._libretro_launch_lock:
            result = self._libretro_launch_result

        if result is None:
            return True

        self._libretro_launch_pending = False

        if result["req_id"] != self._libretro_launch_request_id:
            _stale_core = result.get("core")
            if _stale_core is not None:
                try: _stale_core.unload()
                except Exception as _swallowed_error:
                    _log_swallowed("ExternalGameDeck._poll_libretro_launch: _stale_core.unload()", _swallowed_error)
            return False

        if "error" in result:
            log.warning(f"[LIBRETRO] {result['error']}")
            self._stop_console_splash_video()
            self.emulator_loading = False; self._libretro_loading = False
            self._libretro_rom_path = ""
            self.mode = "ROMLIST"
            if result.get("drive_failed_path"):
                self.note_drive_launch_failure(result["drive_failed_path"])
            self._romlist_error_msg   = result["error"]
            self._show_game_message()
            return False

        console = result["console"]
        core    = result["core"]
        self._libretro_rom_path = result["rom_path"]
        self._libretro_core     = core

        try:
            import sys as _sys
            _main = _sys.modules.get("__main__")
            if _main and hasattr(_main, "db") and _main.db:
                self.sync_profile_from_db(console, _main.db.config)
                core.set_volume(_main.db.config.get("global_volume", 70))
                core.set_muted(True)
        except Exception as e:
            log.warning("Failed to sync profile/volume settings before libretro launch: %s", e)

        try:
            _ensure_player_slots_assigned()
            _bound_players = sum(1 for _p in (1, 2, 3, 4) if player_is_connected(_p))
            _profile_forced = self._libretro_multitap_enabled
            self._libretro_multitap_auto_engaged = False
            self._libretro_multitap_pending = False
            if _profile_forced is True and core.multitap_available():
                if core.enable_multitap():
                    log.info(f"[LIBRETRO MULTIPLAYER] Multitap enabled for {console} "
                          f"(profile setting)")
            elif _profile_forced is not False and _bound_players >= 3 and core.multitap_available():
                self._libretro_multitap_pending = True
                log.info(f"[LIBRETRO MULTIPLAYER] Multitap pending for {console} "
                      f"({_bound_players} controllers bound, awaiting player 3/4 input)")
            _seed_connected = set()
            if _read_gamepad_state() is not None:
                _seed_connected.add(1)
            for _p in (2, 3, 4):
                if player_is_connected(_p):
                    _seed_connected.add(_p)
            self._libretro_prev_connected_players = _seed_connected
        except Exception as e:
            log.warning("Multitap auto-enable check failed for %s: %s", console, e)

        if border_available_for_console(console):
            self._install_prepared_border(console, result.get("border"))
        else:
            self._libretro_border_surf      = None
            self._libretro_border_rect_frac = None

        self._prev_libretro_console = console
        self._build_default_libretro_xinput_map(console)
        slot = core.newest_slot(_gov.GAME_SAVE_SLOTS) if self._libretro_auto_load else None
        if slot is not None:
            core.load_state(slot=slot)
            log.info(f"[LIBRETRO] Auto-loaded the newest save, slot {slot} (profile {self._libretro_active_profile})")
        return False

    def _libretro_tick_loading(self):
        """Runs one loading-splash tick; wraps the real work so the frame timing line covers the splash too."""
        GAME_FRAME_TIMER.tick_start()
        try:
            return self._libretro_tick_loading_impl()
        finally:
            GAME_FRAME_TIMER.tick_end("loading", self._libretro_console, 1, self._LIBRETRO_MAX_CATCHUP_FRAMES)

    def _libretro_tick_loading_impl(self):
        if not self._libretro_loading:
            return False

        pad_poller_ensure()
        now     = pygame.time.get_ticks()
        elapsed = now - self._libretro_load_start

        import math as _math
        def _asymptotic_pct(elapsed_ms, cap):
            tau = max(1, self._libretro_load_tau_ms)
            return cap * (1.0 - _math.exp(-elapsed_ms / tau))

        if self._libretro_launch_pending:
            self.emulator_load_pct = int(_asymptotic_pct(elapsed, 90))

            if elapsed >= self._libretro_launch_pending_timeout_ms:
                log.warning(f"[LIBRETRO] Launch of {self._libretro_console} timed out after "
                      f"{elapsed}ms waiting on core.load_rom() -- likely a stalled "
                      f"drive; abandoning the launch.")
                _abandoned_req_id = self._libretro_launch_request_id
                self.note_drive_launch_failure(getattr(self, "_libretro_launch_path", "") or self._libretro_rom_path)
                self._stop_console_splash_video()
                self._libretro_launch_request_id += 1
                self._libretro_launch_pending = False
                self.emulator_loading  = False
                self._libretro_loading = False
                self._libretro_rom_path = ""
                self.mode = "ROMLIST"
                self._romlist_error_msg   = f"Drive not responding — {self._libretro_console} load timed out"
                self._show_game_message()
                threading.Thread(target=self._reap_abandoned_libretro_launch,
                                  args=(_abandoned_req_id,), daemon=True,
                                  name="libretro-launch-reaper").start()
                return False

            if self._poll_libretro_launch():
                return True
            if not self._libretro_loading:
                return False

        core = self._libretro_core
        if core and core.is_loaded:
            try: core.run_frame()
            except Exception as e:
                _log_warn_throttled("libretro_tick_run_frame", "core.run_frame() during loading-splash tick failed: %s", e)
            if core.gpu_failed():
                self._close_game_that_cannot_draw(core)
                return False
            if core.crashed():
                self._close_game_that_crashed(core)
                return False
        first_frame = core is not None and core.has_visible_frame
        min_done    = elapsed >= self._libretro_load_min_ms
        timed_out   = elapsed >= self._libretro_first_frame_giveup_ms

        _pad_ok = pad_warmup_done(elapsed)
        if (first_frame or timed_out) and _pad_ok:
            self.emulator_load_pct = 100
        else:
            self.emulator_load_pct = max(self.emulator_load_pct, min(99, int(_asymptotic_pct(elapsed, 99))))

        splash_video_done = True
        if self._console_splash_is_video:
            splash_elapsed = now - getattr(self, "_console_splash_start_time", 0)
            ended = False
            try:
                import vlc as _raw_vlc
                if self.vlc_engine.player.get_state() in (_raw_vlc.State.Ended, _raw_vlc.State.Error):
                    ended = True
            except Exception as e:
                _log_warn_throttled("console_splash_video_state", "Console splash video state check failed: %s", e)
            if splash_elapsed >= self.DVD_SPLASH_VIDEO_MAX_MS:
                ended = True
            splash_video_done = ended

        _ready = (first_frame or timed_out) and min_done and splash_video_done and _pad_ok
        if _ready:
            self.emulator_load_pct = 100
            if self._libretro_100_reached_at is None:
                self._libretro_100_reached_at = now
        else:
            self._libretro_100_reached_at = None

        if _ready and (now - self._libretro_100_reached_at) >= _LIBRETRO_HOLD_AT_100_MS:
            self._stop_console_splash_video()
            self._libretro_loading = False
            self.emulator_loading  = False
            try:
                import sys as _sys
                _main = _sys.modules.get("__main__")
                if _main and hasattr(_main, "db") and _main.db:
                    _muted = _main.db.config.get("is_muted", False)
                    core.set_muted(_muted)
            except Exception as e:
                log.warning("Failed to restore mute state after libretro splash: %s", e)
            log.info(f"[LIBRETRO] Splash done after {elapsed}ms")
            return False
        return True

    # ========================================================================
    # SECTION: Libretro: input & disconnect handling
    # ========================================================================

    def _poll_libretro_input(self):
        core = self._libretro_core
        if core is None or not core.is_loaded or core.is_frozen:
            return
        if getattr(self, "_libretro_loading", False):
            core._input.clear()
            return

        _ensure_player_slots_assigned()

        gp1 = player1_gpstate()
        player_gps = {}
        if gp1 is not None:
            player_gps[1] = gp1
        for _p in (2, 3, 4):
            _g = player_gpstate(_p)
            if _g is not None:
                player_gps[_p] = _g

        if not player_gps:
            core._input.clear()
            return

        self._resolve_pending_multitap(player_gps)

        if gp1 is not None:
            btns = gp1.wButtons

            _SS_STICK_ACTIVITY_DZ = _gov.STICK_SS_ACTIVITY_DEADZONE
            if (btns or gp1.bLT or gp1.bRT
                    or abs(gp1.sLX) > _SS_STICK_ACTIVITY_DZ or abs(gp1.sLY) > _SS_STICK_ACTIVITY_DZ
                    or abs(gp1.sRX) > _SS_STICK_ACTIVITY_DZ or abs(gp1.sRY) > _SS_STICK_ACTIVITY_DZ):
                self.last_gameplay_input_ticks = pygame.time.get_ticks()

            _XI_LB   = 0x0100
            _XI_RB   = 0x0200
            _XI_BACK = 0x0020
            _TRIG_THRESH = _gov.GAME_HOTKEY_TRIGGER_THRESHOLD
            _COOLDOWN_MS = _gov.GAME_HOTKEY_COOLDOWN_MS

            if getattr(self, "_libretro_suppress_start_select", False):
                if btns & (_XI_START | _XI_BACK):
                    btns &= ~(_XI_START | _XI_BACK)
                else:
                    self._libretro_suppress_start_select = False

            now = pygame.time.get_ticks()
            if now >= self._libretro_hotkey_cooldown:
                if (btns & _XI_LB) and (btns & _XI_RB) and (btns & _XI_BACK):
                    _hk_slot = core.oldest_slot(_gov.GAME_SAVE_SLOTS)
                    ok = core.save_state(slot=_hk_slot)
                    if ok:
                        self._show_game_osd(f"STATE SAVED (P{self._libretro_active_profile} SLOT {_hk_slot})")
                    else:
                        self._show_game_message(state_failure_words("SAVE", core.state_failure, _hk_slot))
                    self._libretro_hotkey_cooldown = now + _COOLDOWN_MS
                    log.info(f"[LIBRETRO] Save hotkey: {'OK' if ok else 'FAILED (%s)' % core.state_failure}")
                elif (gp1.bLT >= _TRIG_THRESH and gp1.bRT >= _TRIG_THRESH
                      and (btns & _XI_BACK)):
                    _hk_slot = core.newest_slot(_gov.GAME_SAVE_SLOTS)
                    ok = _hk_slot is not None and core.load_state(slot=_hk_slot)
                    if ok:
                        self._show_game_osd(f"STATE LOADED (P{self._libretro_active_profile} SLOT {_hk_slot})")
                    else:
                        self._show_game_message(state_failure_words("LOAD", core.state_failure if _hk_slot is not None else "missing", _hk_slot))
                    self._libretro_hotkey_cooldown = now + _COOLDOWN_MS
                    log.info(f"[LIBRETRO] Load hotkey: {'OK' if ok else 'FAILED (%s)' % (core.state_failure if _hk_slot is not None else 'missing')}")

            gp1.wButtons = btns

        _active_console_for_input = self.active_console or self._libretro_console

        for player_num, gp in player_gps.items():
            port = _libretro_port_for_player(player_num)
            console_xinput_map = self._ensure_xi_map(_active_console_for_input, player_num)
            xi_to_names = {}
            for btn_name, xi_bit in console_xinput_map.items():
                xi_to_names.setdefault(xi_bit, []).append(btn_name)

            btns = _pad_pressed_bits(gp)
            libretro_state = {}
            for xi_bit, btn_names in xi_to_names.items():
                pressed = bool(btns & xi_bit)
                for btn_name in btn_names:
                    lr_id = lr_id_for(_active_console_for_input, btn_name)
                    if lr_id is not None:
                        libretro_state[lr_id] = libretro_state.get(lr_id, False) or pressed

            player_ctrl_mapping = self._gameplay_ctrl_mapping_for_player(_active_console_for_input, player_num)
            if console_has_stick_switch(_active_console_for_input) and player_ctrl_mapping.get("stick_as_dpad", False):
                DZ = stick_axis_threshold_raw(player_num)
                if not hasattr(self, "_gameplay_dpad_latch"):
                    self._gameplay_dpad_latch = {}
                _latch = self._gameplay_dpad_latch.setdefault(player_num, {})
                up, down, left, right = _stick_to_dpad_hysteresis(gp.sLX, gp.sLY, DZ, _latch)
                if up:    libretro_state[RETRO_DEVICE_ID_JOYPAD_UP]    = True
                if down:  libretro_state[RETRO_DEVICE_ID_JOYPAD_DOWN]  = True
                if left:  libretro_state[RETRO_DEVICE_ID_JOYPAD_LEFT]  = True
                if right: libretro_state[RETRO_DEVICE_ID_JOYPAD_RIGHT] = True

            core._input.set_buttons(port, libretro_state)

            # WARNING: owner 2026-12-03: the triggers' travel goes to the core as the pressure of the buttons they are mapped to (RETRO_DEVICE_INDEX_ANALOG_BUTTON), as Dolphin's and Flycast's analog triggers and the PS2's pressure buttons read it; a core that reads 0 falls back to the button's on or off.
            _pressures = {}
            for _xi_bit, _travel in ((_XI_LT, gp.bLT), (_XI_RT, gp.bRT)):
                if _travel <= _gov.GAME_ANALOG_TRIGGER_DEADZONE:
                    continue
                for _btn_name in xi_to_names.get(_xi_bit, ()):
                    _lr = lr_id_for(_active_console_for_input, _btn_name)
                    if _lr is not None:
                        _pressures[_lr] = max(_pressures.get(_lr, 0), int(_travel) * 32767 // 255)
            core._input.set_button_pressures(port, _pressures)

            if _active_console_for_input in GAME_ANALOG_STICK_CONSOLES:
                core._input.set_analog(port, RETRO_DEVICE_INDEX_ANALOG_LEFT, RETRO_DEVICE_ID_ANALOG_X, gp.sLX)
                core._input.set_analog(port, RETRO_DEVICE_INDEX_ANALOG_LEFT, RETRO_DEVICE_ID_ANALOG_Y, -gp.sLY)
                core._input.set_analog(port, RETRO_DEVICE_INDEX_ANALOG_RIGHT, RETRO_DEVICE_ID_ANALOG_X, gp.sRX)
                core._input.set_analog(port, RETRO_DEVICE_INDEX_ANALOG_RIGHT, RETRO_DEVICE_ID_ANALOG_Y, -gp.sRY)
            elif _active_console_for_input == "N64":
                # WARNING: owner 2026-12-04 ("fix all controllers to work as they should"): Mupen64Plus-Next reads the N64 stick on the left analog stick and the C buttons on the right one (left/up negative); the mapping page shows the C buttons on the right stick ("R-Joy"), so the right stick no longer also moved the N64 stick, and a C button mapped to a pad button pushes the right stick fully its way.
                core._input.set_analog(port, RETRO_DEVICE_INDEX_ANALOG_LEFT, RETRO_DEVICE_ID_ANALOG_X, gp.sLX)
                core._input.set_analog(port, RETRO_DEVICE_INDEX_ANALOG_LEFT, RETRO_DEVICE_ID_ANALOG_Y, -gp.sLY)
                c_x, c_y = int(gp.sRX), -int(gp.sRY)
                held = {name for bit, names in xi_to_names.items() if btns & bit for name in names}
                if "CLeft" in held:  c_x = -32767
                if "CRight" in held: c_x = 32767
                if "CUp" in held:    c_y = -32767
                if "CDown" in held:  c_y = 32767
                core._input.set_analog(port, RETRO_DEVICE_INDEX_ANALOG_RIGHT, RETRO_DEVICE_ID_ANALOG_X, max(-32767, min(32767, c_x)))
                core._input.set_analog(port, RETRO_DEVICE_INDEX_ANALOG_RIGHT, RETRO_DEVICE_ID_ANALOG_Y, max(-32767, min(32767, c_y)))

        for player_num in (1, 2, 3, 4):
            if player_num not in player_gps:
                core._input.clear(_libretro_port_for_player(player_num))

    def _poll_disconnect_pause(self):
        core = self._libretro_core
        if core is None or not core.is_loaded:
            return

        _ensure_player_slots_assigned()
        connected = set()
        if _read_gamepad_state() is not None:
            connected.add(1)
        for _p in (2, 3, 4):
            if player_is_connected(_p):
                connected.add(_p)

        prev = self._libretro_prev_connected_players
        newly_gone = prev - connected
        self._libretro_prev_connected_players = connected
        self._reconcile_multitap_live(len(prev), len(connected))

        if self._libretro_disconnect_pause:
            if self._libretro_disconnect_player in connected:
                log.info(f"[LIBRETRO MULTIPLAYER] Player {self._libretro_disconnect_player}'s "
                      f"controller reconnected -- resuming.")
                self._libretro_disconnect_pause  = False
                self._libretro_disconnect_player = None
                self.set_paused(False, reason="disconnect")
            return

        if newly_gone:
            player_num = min(newly_gone)
            self._libretro_disconnect_pause  = True
            self._libretro_disconnect_player = player_num
            log.info(f"[LIBRETRO MULTIPLAYER] Player {player_num}'s controller was "
                  f"unplugged -- auto-pausing.")
            self.set_paused(True, reason="disconnect")

    # ========================================================================
    # SECTION: Libretro: rendering
    # ========================================================================

    def render_libretro(self, screen, dest_rect, crt_cfg=None, overlay_open=False, pixel_cfg=None):
        """Draws one game frame; wraps the real work so the frame timing line can account for the whole call."""
        GAME_FRAME_TIMER.tick_start()
        self._gft_runs = 0
        try:
            return self._render_libretro_impl(screen, dest_rect, crt_cfg=crt_cfg,
                                              overlay_open=overlay_open, pixel_cfg=pixel_cfg)
        finally:
            pad_snapshot_end()
            GAME_FRAME_TIMER.tick_end("play" if self._gft_runs > 0 else "idle", self._libretro_console,
                                      self._gft_runs, self._LIBRETRO_MAX_CATCHUP_FRAMES)
            if self._gft_runs > 0:
                try:
                    _gov.note_game_tick(self._gft_runs > 1)
                except Exception as _swallowed_error:
                    _log_swallowed("_render_libretro: _gov.note_game_tick", _swallowed_error)

    def _render_libretro_impl(self, screen, dest_rect, crt_cfg=None, overlay_open=False, pixel_cfg=None):
        core = self._libretro_core
        if core is None or not core.is_loaded:
            return False

        pad_snapshot_begin()
        self._poll_disconnect_pause()
        self.set_paused(overlay_open, reason="overlay")

        if overlay_open:
            if not self._prev_overlay_open:
                self._auto_save_on_event("menu opened")
            if self.game_exit_confirm:
                self.game_exit_confirm = False
                self.set_paused(False, reason="exit_confirm")
            self._poll_game_exit_toggle(sync_only=True)
            self._prev_overlay_open = True
            surf = core.reprocess_current_frame(crt_cfg=crt_cfg, pixel_cfg=pixel_cfg)
            if surf: self._blit_libretro_frame(screen, surf, dest_rect)
            # WARNING: an open menu or dialog must not accrue catch-up debt.
            self._libretro_last_run_wall = None
            return True

        if self._prev_overlay_open:
            self._prev_overlay_open = False
            self._poll_game_exit_toggle(sync_only=True)
        elif self._poll_game_exit_toggle():
            if self.game_exit_confirm:
                self._close_game_exit_confirm()
            else:
                self._open_game_exit_confirm()

        if self.game_exit_confirm:
            if pygame.time.get_ticks() - self.game_exit_confirm_shown_at >= self._CONFIRM_BURN_IN_MS:
                log.info("[LIBRETRO] Exit-confirm popup timed out (burn-in protection) -- dismissing.")
                self._close_game_exit_confirm()
            else:
                surf = core.reprocess_current_frame(crt_cfg=crt_cfg, pixel_cfg=pixel_cfg)
                if surf: self._blit_libretro_frame(screen, surf, dest_rect)
                self._poll_game_exit_confirm_input()
                _popup_rect = self.get_active_console_bezel_inner_rect(dest_rect) or dest_rect
                self._render_game_exit_confirm(screen, _popup_rect)
                self._libretro_last_run_wall = None
                return True

        if self._libretro_disconnect_pause:
            surf = core.reprocess_current_frame(crt_cfg=crt_cfg, pixel_cfg=pixel_cfg)
            if surf: self._blit_libretro_frame(screen, surf, dest_rect)
            _libretro_draw_disconnect_banner(screen, dest_rect, self._libretro_disconnect_player)
            self._libretro_last_run_wall = None
            return True

        if core.is_frozen:
            surf = core.reprocess_current_frame(crt_cfg=crt_cfg, pixel_cfg=pixel_cfg)
            if surf: self._blit_libretro_frame(screen, surf, dest_rect)
            self._libretro_last_run_wall = None
            return True
        _gft_t0 = time.perf_counter()
        self._poll_libretro_input()
        GAME_FRAME_TIMER.add("input", (time.perf_counter() - _gft_t0) * 1000.0)

        # WARNING: run catch-up steps so a slow picture never slows the game itself (animation, physics, audio pitch).
        _now_wall = time.perf_counter()
        try:
            _core_fps = float(core.fps)
            if not (40.0 <= _core_fps <= 120.0):
                _core_fps = 60.0
        except Exception as _swallowed_error:
            _log_swallowed("ExternalGameDeck._render_libretro_impl: _core_fps = float(core.fps)", _swallowed_error)
            _core_fps = 60.0
        _frame_dur = 1.0 / _core_fps
        if self._libretro_last_run_wall is None:
            # WARNING: the first run after a load or a paused/frozen/overlay stretch is exactly one step, never a catch-up burst.
            _n_runs = 1
            self._libretro_run_accum_s = 0.0
        else:
            self._libretro_run_accum_s += _now_wall - self._libretro_last_run_wall
            _n_runs = int(self._libretro_run_accum_s // _frame_dur)
            if _n_runs < 1:
                _n_runs = 1
            elif _n_runs > self._LIBRETRO_MAX_CATCHUP_FRAMES:
                _n_runs = self._LIBRETRO_MAX_CATCHUP_FRAMES
                self._libretro_run_accum_s = 0.0
            else:
                self._libretro_run_accum_s -= _n_runs * _frame_dur
        self._libretro_last_run_wall = _now_wall
        self._gft_runs = _n_runs

        surf = None
        for _run in range(_n_runs):
            # WARNING: only the last run's picture is shown, so only it gets the picture settings and the pixel scaler; done on every catch-up run they cost the game the time the catch-up was for.
            _shown = _run == _n_runs - 1
            surf = core.run_frame(crt_cfg=crt_cfg if _shown else None, pixel_cfg=pixel_cfg if _shown else None, shown=_shown)
            if core.crashed():
                self._close_game_that_crashed(core)
                return True
        if surf:
            self._blit_libretro_frame(screen, surf, dest_rect)
        if getattr(core, "hle_bios_trouble", None) and not getattr(core, "_hle_bios_banner_shown", False):
            # WARNING: owner 2026-12-04 (the banner's words picked by the owner, "Short"): once per game, through the banner bar.
            core._hle_bios_banner_shown = True
            log.warning("[LIBRETRO] %s: banner shown: %s", self._libretro_console, _gov.GAME_HLE_BIOS_BANNER)
            _main_module = sys.modules.get("__main__")
            if _main_module is not None and hasattr(_main_module, "post_status_notice"):
                try:
                    _main_module.post_status_notice(_gov.GAME_HLE_BIOS_BANNER)
                except Exception as _banner_error:
                    _log_swallowed("ExternalGameDeck: the Dreamcast BIOS banner", _banner_error)
        self._auto_save_tick(core)
        now = pygame.time.get_ticks()
        if self._libretro_osd_msg and now < self._libretro_osd_until:
            _gft_t0 = time.perf_counter()
            _libretro_draw_osd(screen, dest_rect, self._libretro_osd_msg,
                               self._libretro_osd_until - now, _gov.GAME_OSD_MS)
            GAME_FRAME_TIMER.add("osd", (time.perf_counter() - _gft_t0) * 1000.0)
        elif now >= self._libretro_osd_until:
            self._libretro_osd_msg = ""
        return True

    # ========================================================================
    # SECTION: Game exit confirm
    # ========================================================================

    def _poll_game_exit_toggle(self, sync_only=False):
        esc_held = _nav.BACK in _nav.pressed_actions(pygame.key.get_pressed())
        ss_held  = False
        try:
            gp = _read_gamepad_state()
            if gp is not None:
                _con = self.active_console or self._libretro_console or "GBA"
                _map = self._ensure_xi_map(_con, 1)
                _start_bit = _map.get("Start", _XI_START)
                _select_bit = _map.get("Select", _XI_BACK)
                ss_held = bool(gp.wButtons & _start_bit) and bool(gp.wButtons & _select_bit)
        except Exception as e:
            _log_warn_throttled("game_exit_toggle_xinput", "Per-frame controller read for exit-toggle failed: %s", e)

        held = esc_held or ss_held
        prev = getattr(self, "_game_exit_toggle_held", False)
        self._game_exit_toggle_held = held
        # WARNING: the Escape KEYDOWN event is the reliable signal; polling get_pressed() alone misses a tap that goes down and up between two frames.
        _ev_at = getattr(self, "_exit_key_event_at", -1)
        self._exit_key_event_at = -1
        if sync_only:
            return False
        _event_press = _ev_at >= 0 and pygame.time.get_ticks() - _ev_at <= 250
        _fired = (held or _event_press) and not prev
        if _fired:
            log.info("[GAME EXIT] toggle fired: esc_polled=%s start+select=%s esc_event=%s popup_open=%s",
                     esc_held, ss_held, _event_press, self.game_exit_confirm)
        return _fired

    def _auto_save_write_failed(self, path):
        """Called from the writer thread when every try to write an auto save failed; the screen thread says so."""
        self._auto_save_write_failed_flag = True

    def _background_auto_save(self, core, why):
        """Auto Save without waiting for the disk: the state is taken here, the file is written in the background and tried again if the disk is busy."""
        _t0 = time.perf_counter()
        _ok = core.save_state_background(slot=core.oldest_slot(_gov.GAME_SAVE_SLOTS),
                                         attempts=_gov.GAME_AUTOSAVE_WRITE_ATTEMPTS,
                                         retry_seconds=_gov.GAME_AUTOSAVE_WRITE_RETRY_SECONDS,
                                         on_fail=self._auto_save_write_failed)
        _took_ms = (time.perf_counter() - _t0) * 1000.0
        _now = time.monotonic()
        _base = float(_gov.GAME_AUTOSAVE_INTERVAL_SECONDS)
        if _ok:
            if _took_ms > _gov.GAME_AUTOSAVE_SLOW_STATE_MS:
                self._auto_save_interval = min(float(_gov.GAME_AUTOSAVE_MAX_INTERVAL_SECONDS), max(_base, self._auto_save_interval) * 2.0)
            else:
                self._auto_save_interval = _base
            self._auto_save_next = _now + self._auto_save_interval
            log.info("[AUTO SAVE] %s: state taken in %.0f ms, next in %.0f s", why, _took_ms, self._auto_save_interval)
        else:
            self._auto_save_next = _now + float(_gov.GAME_AUTOSAVE_RETRY_SECONDS)
            log.warning("[AUTO SAVE] %s: the core gave no state, trying again in %.0f s", why, float(_gov.GAME_AUTOSAVE_RETRY_SECONDS))
        return _ok

    def _auto_save_tick(self, core):
        """Once per frame while a game runs: saves every GAME_AUTOSAVE_INTERVAL_SECONDS when Auto Save is on, so a failed exit still leaves a recent save."""
        if getattr(self, "_auto_save_write_failed_flag", False):
            self._auto_save_write_failed_flag = False
            _main = sys.modules.get("__main__")
            if _main is not None and hasattr(_main, "post_status_notice"):
                _main.post_status_notice(state_failure_words("AUTO-SAVE", "write"))
        if not self._libretro_auto_save:
            return
        _now = time.monotonic()
        if getattr(self, "_auto_save_core_id", None) != id(core):
            self._auto_save_core_id = id(core)
            self._auto_save_interval = float(_gov.GAME_AUTOSAVE_INTERVAL_SECONDS)
            self._auto_save_next = _now + self._auto_save_interval
            return
        if _now >= self._auto_save_next:
            self._background_auto_save(core, "timer")

    def _auto_save_on_event(self, why):
        """Auto Save at a moment the game is paused anyway (the exit prompt opens, a menu opens), so the cost cannot be felt."""
        core = self._libretro_core
        if core is not None and self._libretro_auto_save and getattr(self, "_auto_save_core_id", None) == id(core):
            self._background_auto_save(core, why)

    def _open_game_exit_confirm(self):
        if self.game_exit_confirm:
            return
        log.info("[LIBRETRO] Exit requested — opening confirm prompt.")
        self.game_exit_confirm   = True
        self.game_exit_selection = "No"
        self.game_exit_confirm_shown_at = pygame.time.get_ticks()
        self._game_exit_prev_buttons = frozenset()
        self.set_paused(True, reason="exit_confirm")
        self._auto_save_on_event("exit prompt")

    def _close_game_exit_confirm(self):
        """Cancel out of the exit-confirm prompt and resume the game."""
        self.game_exit_confirm = False
        self._libretro_suppress_start_select = True
        self.set_paused(False, reason="exit_confirm", muted=False)

    def _poll_game_exit_confirm_input(self):
        _down = _nav.pressed_actions(pygame.key.get_pressed())
        left  = _nav.LEFT in _down
        right = _nav.RIGHT in _down
        a_btn = _nav.ACCEPT in _down
        b_btn = False

        try:
            gp = _read_gamepad_state()
            if gp is not None:
                btns = gp.wButtons
                DZ   = stick_axis_threshold_raw()
                left  = left  or bool(btns & _XI_LEFT)  or gp.sLX < -DZ
                right = right or bool(btns & _XI_RIGHT) or gp.sLX >  DZ
                a_btn = a_btn or bool(btns & _XI_A)
                b_btn = bool(btns & _XI_B)
        except Exception as e:
            _log_warn_throttled("game_exit_confirm_xinput", "Per-frame controller read for exit-confirm input failed: %s", e)

        cur  = frozenset(action for action, on in ((_nav.LEFT, left), (_nav.RIGHT, right),
                                                   (_nav.ACCEPT, a_btn), (_nav.BACK, b_btn)) if on)
        prev = self._game_exit_prev_buttons
        just = cur - prev
        self._game_exit_prev_buttons = cur

        for _direction in (_nav.LEFT, _nav.RIGHT):
            if _direction in just:
                self.game_exit_selection = _nav.deck_confirm_choice(_direction)
                self.game_exit_confirm_shown_at = pygame.time.get_ticks()
        if _nav.ACCEPT in just:
            if self.game_exit_selection == "Yes":
                self.game_exit_confirm = False
                self._libretro_quit_to_romlist(self._libretro_core)
            else:
                self._close_game_exit_confirm()
        if _nav.BACK in just:
            self._close_game_exit_confirm()

    def _render_game_exit_confirm(self, screen, dest_rect):
        import colorsys
        x, y, w, h = dest_rect
        cx = x + w // 2

        theme_bg_hue  = 220
        theme_ui_hue  = 140
        main_module2  = sys.modules.get("__main__")
        if main_module2 and hasattr(main_module2, "db"):
            theme_bg_hue = main_module2.db.config.get("theme_bg_hue", 220)
            theme_ui_hue = main_module2.db.config.get("theme_ui_hue", 140)

        box_w, box_h = 500, 200
        box_x = cx - box_w // 2
        box_y = y + h // 2 - box_h // 2

        r_bg, g_bg, b_bg = colorsys.hsv_to_rgb(theme_bg_hue / 360.0, 0.85, 0.18)
        r_ui, g_ui, b_ui = colorsys.hsv_to_rgb(theme_ui_hue / 360.0, 0.90, 1.00)
        rgb_bg     = (int(r_bg * 255), int(g_bg * 255), int(b_bg * 255))
        accent_col = (int(r_ui * 255), int(g_ui * 255), int(b_ui * 255))

        # WARNING: "Are You Sure" boxes always render fully opaque, regardless of the menu transparency slider.
        alpha_val = 255
        overlay   = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
        overlay.fill((rgb_bg[0], rgb_bg[1], rgb_bg[2], alpha_val))
        screen.blit(overlay, (box_x, box_y))
        pygame.draw.rect(screen, accent_col, (box_x, box_y, box_w, box_h), 2, border_radius=4)

        f_title = _cached_font("Courier New", 22, bold=True)
        f_btn   = _cached_font("Courier New", 17, bold=True)
        f_hint2 = _cached_font("Courier New", 17, bold=True)

        lbl_q = f_title.render("EXIT GAME?", True, _gov.COLOR_ARCADE_GOLD)
        screen.blit(lbl_q, (cx - lbl_q.get_width() // 2, box_y + 25))

        btn_y = box_y + 85
        _ui.draw_popup_yes_no(screen, cx, btn_y, self.game_exit_selection, True, f_btn, accent_col)
        _ui.draw_key_hint_fitted(screen, [("pad_left", "pad_right"), ["OR"], ("a", "d"), "SELECT", ("pad_a",), "CONFIRM", ("pad_b",), "CANCEL"],
                                 cx, box_y + box_h - 35 + f_hint2.get_height() // 2, "Courier New", 17,
                                 _gov.COLOR_GAME_POPUP_HINT, box_w - 20)

    # ========================================================================
    # SECTION: Libretro: quit & volume
    # ========================================================================

    def _close_game_that_cannot_draw(self, core):
        """A game whose core could not start drawing with the graphics card goes back to the list with the launch's own failure message; no state is saved, since the game never ran."""
        _name = os.path.basename(self._libretro_rom_path or "")
        log.warning("[GAME GPU] %s: the game is closed because its core could not draw with the graphics card: %s", _name, core.gpu_failed())
        self._close_game_with_message(core, f"The graphics card could not start: {_name}")

    def _close_game_that_crashed(self, core):
        """A game whose core crashed goes straight back to the list it was started from, with the crash banner; nothing is saved, since the core's memory may be broken."""
        _name = os.path.basename(self._libretro_rom_path or "")
        log.warning("[LIBRETRO] %s: the game is closed because its core crashed: %s", _name, core.crashed())
        self._close_game_with_message(core, _gov.GAME_CRASH_BANNER % _name)

    def _close_game_with_message(self, core, message):
        """Unloads the core and goes back to the ROM list (the highlight stays on the game) with the message for the banner bar."""
        pad_poller_stop()
        try:
            core.unload()
        except Exception as e:
            log.warning("[LIBRETRO] unloading the closed game's core failed: %s", e)
        self._libretro_core = None
        self._libretro_rom_path = ""
        self._stop_console_splash_video()
        self._libretro_loading = False
        self.emulator_loading = False
        self.game_exit_confirm = False
        self._pause_reasons.clear()
        self.mode = "ROMLIST"
        pygame.event.clear(pygame.KEYDOWN)
        self._show_game_message(message)

    def _libretro_quit_to_romlist(self, core):
        log.info("[LIBRETRO] Start+Select: quitting to ROM list")
        pad_poller_stop()
        _auto_save_failed = False
        if self._libretro_auto_save:
            try:
                _auto_save_failed = not core.save_state(slot=core.oldest_slot(_gov.GAME_SAVE_SLOTS))
            except Exception as e:
                log.warning("Auto-save on quit raised: %s", e)
                _auto_save_failed = True
        try:
            core.unload()
        except Exception as e:
            log.warning("core.unload() failed while quitting to ROM list: %s", e)
        self._libretro_core    = None
        self._libretro_rom_path = ""
        self._stop_console_splash_video()
        self._libretro_loading = False
        self.emulator_loading  = False
        self.mode              = "ROMLIST"
        self._pause_reasons.clear()
        import pygame as _pg
        _pg.event.clear(_pg.KEYDOWN)
        if self.active_console:
            # WARNING: back in the list the highlight stays on the game just played (owner 2026-11-06: you return to where you came from); a background rescan keeps the cursor on the same path and only moves it if that file is gone.
            self._scan_is_background = True
            self._scan_roms(self.active_console)
        if self.roms:
            self.rom_index = min(self.rom_index, len(self.roms) - 1)
        else:
            self.rom_index = 0
        if _auto_save_failed:
            self._show_game_message(state_failure_words("AUTO-SAVE", getattr(core, "state_failure", "")))

    def note_drive_launch_failure(self, path):
        """Records that a launch or a running game from this path's drive failed and went back to the list."""
        _root = _gd_drive_root_of(path)
        if _root and path:
            self._drive_launch_failed[_root] = str(path)

    def drive_launch_failures(self):
        """Returns a copy of the failed drive roots, each with the file whose launch failed."""
        return dict(self._drive_launch_failed)

    def clear_drive_launch_failure(self, root):
        """Forgets a failed drive root once the drive is confirmed back."""
        self._drive_launch_failed.pop(root, None)

    def _without_failed_drives(self, roms):
        """Hides the drive entries of a drive that failed or is being held, so the drive picker does not offer it until it is found again; the files and folders of every list stay."""
        # WARNING: only the drive entries go (owner 2026-11-06: the banner says what is wrong and the files stay); a file on a failed drive stays listed and a launch from it stops with the banner.
        _failed = self._drive_launch_failed
        _held = set(_media_listing.held_drive_roots())
        if not _failed and not _held:
            return roms
        return [(n, p) for (n, p) in roms
                if not (str(n).startswith("[DRIVE] ") or str(n).startswith("[DVD] "))
                or not p
                or (_gd_drive_root_of(p) not in _failed and _gd_drive_root_of(p) not in _held)]

    def leave_list_of_failed_drive(self, failed_roots):
        """Takes the list screen off a drive that failed back to the drive picker (or the console's own folder), hides that drive and notes the failure for the banner."""
        # WARNING: acts only in the ROM and DVD list; a running game or DVD is never touched, and a drive that returns is listed again by the live rescan once the failure is cleared.
        if self.mode != "ROMLIST" or not self.active_console or not failed_roots:
            return False
        _console = self.active_console
        _browse = self.current_browse_dir
        if not _browse and _console not in DISC_CONSOLES:
            _browse = self._get_console_rom_dir(_console)
        _bad = None
        if _browse:
            _root = _gd_drive_root_of(_browse)
            # WARNING: no 'already noted' test here; a drive noted by a failed launch must still take the screen off its folder, and changing the folder below is what stops it repeating.
            if _root in failed_roots:
                _bad = (_root, _browse)
        else:
            for _n, _p in self.roms:
                _root = _gd_drive_root_of(_p) if _p and not str(_n).startswith("[..") else None
                if _root in failed_roots and _root not in self._drive_launch_failed:
                    _bad = (_root, _p)
                    break
        if _bad is None:
            return False
        self.note_drive_launch_failure(_bad[1])
        if _browse:
            self.current_browse_dir = "" if _console in DISC_CONSOLES else self._get_console_rom_dir(_console)
        self._romlist_error_msg   = "Drive not responding"
        self._show_game_message()
        log.warning("[DRIVE HEALTH] %s list left: drive %s failed, hidden until it returns", _console, _bad[0])
        self._scan_roms(_console)
        self._snap_rom_cursor_if_scan_landed()
        return True

    def _dvd_launch_blocked_by_drive(self, path):
        """Stops a DVD or media player launch from a drive that is not responding and keeps the list on screen."""
        if _gd_is_drive_responsive(path):
            return False
        self.note_drive_launch_failure(path)
        self._romlist_error_msg   = "Drive not responding — can't play this right now"
        self._show_game_message()
        log.warning("[DVD] Launch stopped, drive not responding: %s", path)
        return True

    def set_libretro_volume(self, volume_pct, muted=False):
        core = self._libretro_core
        if core:
            core.set_volume(volume_pct)
            core.set_muted(muted)


# ============================================================================
# SECTION: Libretro frame drawing helpers
# ============================================================================


def _handheld_bezel_layout(dest_rect, bezel_size, rect_frac, game_shape, margin=None, area_aspect=None):
    """((bezel x, y, w, h), (screen x, y, w, h)) of a handheld bezel drawn round its game: the bezel is shrunk or stretched on each side on its own so its see-through screen is exactly the game's shape (game_shape, (width, height)), and as big as it can be with the whole bezel inside the biggest area_aspect (4:3) area of dest_rect at margin of its size, centred."""
    # WARNING: owner 2026-12-24: "every hand held bezel, when on, to have the inner transparent screen, to be make to fit the right size of the game for that console. if it needs shrinked, stretched, to make that happen"; "make it as big as you can while staying within a 4:3 video aspect ration area and leaving a gap around each side, but the screen i the proper size for the games original size. this adjusts with resolution but never gets bigger then i just described."
    margin = _gov.GAME_HANDHELD_BEZEL_FIT_MARGIN if margin is None else margin
    area_aspect = _gov.GAME_HANDHELD_BEZEL_AREA_ASPECT if area_aspect is None else area_aspect
    x, y, w, h = dest_rect
    bw, bh = bezel_size
    rx, ry, rw, rh = rect_frac
    sw, sh = game_shape
    if min(w, h, bw, bh, rw, rh, sw, sh) <= 0:
        return (x, y, 0, 0), (x, y, 0, 0)
    area_w = min(float(w), h * float(area_aspect))
    area_h = area_w / float(area_aspect)
    hole_w, hole_h = bw * rw, bh * rh
    k = min(area_w * margin * hole_w / (bw * sw), area_h * margin * hole_h / (bh * sh))
    draw_bw = max(1, int(round(bw * sw * k / hole_w)))
    draw_bh = max(1, int(round(bh * sh * k / hole_h)))
    ox = x + (w - draw_bw) // 2
    oy = y + (h - draw_bh) // 2
    inner = (ox + int(round(draw_bw * rx)), oy + int(round(draw_bh * ry)), max(1, int(round(draw_bw * rw))), max(1, int(round(draw_bh * rh))))
    return (ox, oy, draw_bw, draw_bh), inner


def _contain_fit_rect(sw, sh, rect):
    """Compute the centered, aspect-preserving destination rect (dx, dy, dw, dh) for scaling an `sw` x `sh` source into `rect`; never crops or stretches."""
    x, y, w, h = rect
    if sw <= 0 or sh <= 0 or w <= 0 or h <= 0:
        return x, y, 0, 0
    scale = min(w / sw, h / sh)
    dw = max(1, round(sw * scale))
    dh = max(1, round(sh * scale))
    dx = x + (w - dw) // 2
    dy = y + (h - dh) // 2
    return dx, dy, dw, dh


def _scale_to_canvas(surf, w, h):
    """Scales `surf` to exactly (w, h): no crop and no bars, so the whole picture is always shown."""
    return pygame.transform.smoothscale(surf, (max(1, int(w)), max(1, int(h))))


def _aspect_fit_blit(dest_surface, src_surface, rect, bar_color=(0, 0, 0)):
    """Scale `src_surface` to fit inside `rect` preserving its aspect ratio, centered, with leftover space filled by `bar_color`."""
    x, y, w, h = rect
    sw, sh = src_surface.get_size()
    dx, dy, dw, dh = _contain_fit_rect(sw, sh, rect)
    if dw <= 0 or dh <= 0:
        return
    if dw < w or dh < h:
        dest_surface.fill(bar_color, rect)
    dest_surface.blit(pygame.transform.smoothscale(src_surface, (dw, dh)), (dx, dy))


def _active_game_screen_mode():
    """Read the Launched Games "game_screen_mode" setting through the __main__.db lookup."""
    # WARNING: this setting stays independent of the Video tab's screen_mode and DVD's dvd_screen_mode; game_deck.py cannot import retro_tv_emulator.py.
    try:
        import sys as _sys
        _main = _sys.modules.get("__main__")
        if _main and hasattr(_main, "db") and _main.db:
            mode = _main.db.config.get("game_screen_mode", "normal")
            return mode if mode in ("stretch", "forced_43") else "normal"
    except Exception as _swallowed_error:
        _log_swallowed("_active_game_screen_mode: import sys as _sys", _swallowed_error)
    return "normal"


def _dvd_captions_locked():
    """True while the current performance mode locks the DVD captions setting off."""
    try:
        import sys as _sys
        _fn = getattr(_sys.modules.get("__main__"), "_feature_locked", None)
        return bool(_fn and _fn("dvd_captions_enabled"))
    except Exception as _swallowed_error:
        _log_swallowed("_dvd_captions_locked: import sys as _sys", _swallowed_error)
        return False


def _game_layout_shape(console, sw, sh, core_aspect=0.0, mode="normal"):
    """Return the (width, height) shape a console's `sw` x `sh` frame is laid out as: in Forced 4:3 always 4:3; in Original (stored as "normal") the console's shape from GAME_DISPLAY_ASPECTS, else the shape the core reports (libretro's geometry aspect_ratio), else the frame's own."""
    # WARNING: owner 2026-12-17: "original becomes its original like you just changed it to. stretch to fit still works as it does now, add in one called forced 4:3".
    if mode == "forced_43" and sh > 0:
        return sh * float(_gov.GAME_FORCED_ASPECT), float(sh)
    aspect = _gov.GAME_DISPLAY_ASPECTS.get(console) if console else None
    # WARNING: Wine test 2026-12-17: an Atari 2600 game (a 160 x 210 frame) was drawn tall and narrow; a console with no shape of its own takes the one its core reports (Stella 4:3), as RetroArch's Core provided does.
    if not (aspect and aspect > 0):
        aspect = core_aspect if core_aspect and core_aspect > 0 else None
    if aspect and aspect > 0 and sh > 0:
        return sh * float(aspect), float(sh)
    return float(sw), float(sh)


def _core_display_aspect(core):
    """The picture shape a running core reports, or 0.0."""
    try:
        return float(getattr(core, "_aspect", 0.0) or 0.0)
    except (TypeError, ValueError) as _swallowed_error:
        _log_swallowed("_core_display_aspect: read the core's aspect", _swallowed_error)
        return 0.0


def _picture_scaling_choice(console):
    """The console's Picture Scaling row on its Core Options page (core_options.picture_choice), "Sharp" when it cannot be read."""
    try:
        _main = sys.modules.get("__main__")
        config = getattr(getattr(_main, "db", None), "config", None)
        if config is None or not console:
            return "Sharp"
        import core_options as _co
        return _co.picture_choice(config, console, "picture_scaling") or "Sharp"
    except Exception as _swallowed_error:
        _log_swallowed("_picture_scaling_choice: reading the console's Picture Scaling", _swallowed_error)
        return "Sharp"


def _scale_game_picture(surf, size, console=None, choice=None):
    """The game's picture at size by the console's Picture Scaling: "Sharp" gives every game pixel a block of screen pixels; "Sharp Smooth" first makes the picture a whole number of times its size on each side (the next one at or above size) with sharp blocks, then smooths it down to size, so the pixels stay even and crisp at any stretch."""
    # WARNING: owner 2026-12-24: "so it dont end up fuzzy or hard to play bc of bad up scaling".
    w, h = int(size[0]), int(size[1])
    sw, sh = surf.get_size()
    if choice is None:
        choice = _picture_scaling_choice(console)
    if choice != "Sharp Smooth" or sw <= 0 or sh <= 0 or (w % sw == 0 and h % sh == 0):
        return pygame.transform.scale(surf, (w, h))
    big = pygame.transform.scale(surf, (sw * -(-w // sw), sh * -(-h // sh)))
    if big.get_bitsize() not in (24, 32):
        held = pygame.Surface(big.get_size(), 0, 32)
        held.blit(big, (0, 0))
        big = held
    return pygame.transform.smoothscale(big, (w, h))


def _libretro_blit_scaled(screen, surf, dest_rect, mode=None, console=None, core_aspect=0.0):
    """Scale `surf` into `dest_rect` per the Launched Games Screen Mode: "normal" (Original) contain-fits the console's picture shape, "forced_43" contain-fits 4:3, "stretch" fills dest_rect exactly."""
    if mode is None:
        mode = _active_game_screen_mode()
    sw, sh = surf.get_size()
    dw, dh = dest_rect[2], dest_rect[3]
    if mode == "stretch":
        draw_w, draw_h = dw, dh
    else:
        lw, lh = _game_layout_shape(console, sw, sh, core_aspect, mode)
        scale  = min(dw / max(lw, 1), dh / max(lh, 1))
        draw_w = round(lw * scale); draw_h = round(lh * scale)
    ox = dest_rect[0] + (dw - draw_w) // 2
    oy = dest_rect[1] + (dh - draw_h) // 2
    try:
        screen.blit(_scale_game_picture(surf, (draw_w, draw_h), console), (ox, oy))
    except Exception as e:
        _log_warn_throttled("libretro_blit_scaled", "Libretro frame blit failed this frame: %s", e)


def _libretro_draw_osd(screen, dest_rect, msg, ms_remaining, ms_total):
    try:
        FADE_MS  = _gov.GAME_MESSAGE_FADE_MS
        alpha    = 255 if ms_remaining > FADE_MS else int(255 * ms_remaining / FADE_MS)
        alpha    = max(0, min(255, alpha))
        font_size = max(14, dest_rect[3] // 20)
        font      = _cached_font("consolas", font_size, bold=True)
        text_surf = font.render(msg, True, _gov.COLOR_GAME_OSD_TEXT)
        tw, th    = text_surf.get_size()
        pad_x, pad_y = 18, 8
        pill_w = tw + pad_x * 2; pill_h = th + pad_y * 2
        pill_x = dest_rect[0] + (dest_rect[2] - pill_w) // 2
        pill_y = dest_rect[1] + dest_rect[3] - pill_h - max(12, dest_rect[3] // 16)
        pill = pygame.Surface((pill_w, pill_h), pygame.SRCALPHA)
        pill.fill((0, 0, 0, 0))
        pygame.draw.rect(pill, (30, 30, 30, int(200 * alpha / 255)),
                         (0, 0, pill_w, pill_h), border_radius=pill_h // 2)
        pygame.draw.rect(pill, (180, 180, 100, int(160 * alpha / 255)),
                         (0, 0, pill_w, pill_h), width=2, border_radius=pill_h // 2)
        text_surf.set_alpha(alpha)
        pill.blit(text_surf, (pad_x, pad_y))
        screen.blit(pill, (pill_x, pill_y))
    except Exception as e:
        _log_warn_throttled("libretro_draw_osd", "Libretro OSD toast draw failed this frame: %s", e)


def state_failure_words(action, failure, slot=None):
    """The banner words for a save (action "SAVE" or "AUTO-SAVE") or a load ("LOAD") of a game's state that failed, from the core's state_failure: what went wrong, not just that it did."""
    _slot = " (SLOT %s)" % slot if slot is not None else ""
    _why = {
        "unsupported": "THIS GAME'S CORE CAN'T SAVE STATES",
        "write": "COULD NOT WRITE THE SAVE FILE",
        "unreadable": "COULD NOT READ THE SAVE FILE",
        "rejected": "THE CORE REFUSED THIS SAVE",
    }.get(failure)
    if failure == "missing":
        return "NO SAVE FOUND" + _slot
    return "%s FAILED%s%s" % (action, _slot, " — " + _why if _why else "")


def _load_failure_words(failure, console, display_name):
    """The banner words for a game the core did not load, from the core's load_failure."""
    if failure == "missing":
        return "Rom file not found — it may have been moved or deleted"
    if failure == "unreadable":
        return f"Could not read: {display_name}"
    if failure == "crashed":
        return f"The {console} core crashed loading: {display_name}"
    if failure == "rejected":
        return f"The {console} core can't run: {display_name} — wrong file or BIOS"
    return f"Failed to load: {display_name}"


def _libretro_draw_disconnect_banner(screen, dest_rect, player_num):
    try:
        label = f"PLAYER {player_num}'S CONTROLLER DISCONNECTED — RECONNECT TO RESUME"
        font_size = max(16, dest_rect[3] // 22)
        font      = _cached_font("Arial", font_size, bold=True)
        text_surf = font.render(label, True, _gov.COLOR_TEXT_WHITE)
        tw, th    = text_surf.get_size()
        pad_x, pad_y = 20, 12
        bar_w = min(tw + pad_x * 2, dest_rect[2] - 20)
        bar_h = th + pad_y * 2
        bar_x = dest_rect[0] + (dest_rect[2] - bar_w) // 2
        bar_y = dest_rect[1] + (dest_rect[3] - bar_h) // 2
        bar = pygame.Surface((bar_w, bar_h), pygame.SRCALPHA)
        bar.fill(_gov.COLOR_GAME_DISCONNECT_FILL)
        pygame.draw.rect(bar, _gov.COLOR_BANNER_EDGE, bar.get_rect(), width=3)
        bar.blit(text_surf, (pad_x, pad_y))
        screen.blit(bar, (bar_x, bar_y))
    except Exception as e:
        _log_warn_throttled("libretro_draw_disconnect_banner",
                             "Disconnect-pause banner draw failed this frame: %s", e)


# ============================================================================
# SECTION: Exports
# ============================================================================
__all__ = [
    "ARCHIVE_EXTS",
    "BIOS_REQUIRED_CONSOLES",
    "BORDER_CONSOLES",
    "BORDER_CONSOLES_HANDHELD",
    "BORDER_CONSOLES_HOME",
    "CONSOLE_BUTTON_DEFS",
    "CONSOLE_FOLDER_ALIASES",
    "CONSOLE_LABELS",
    "CONSOLE_MAX_PLAYERS",
    "CONSOLE_ORDER",
    "CONSOLE_SCROLL_STYLES",
    "CONSOLE_SCROLL_STYLE_LABELS",
    "CORE_NAME_TO_CONSOLES",
    "DEFAULT_GBA_MAPPING",
    "DVD_SPLASH_IMAGE_EXTS",
    "DVD_SPLASH_VIDEO_EXTS",
    "ExternalGameDeck",
    "GBA_BTN_HOTSPOTS",
    "HANDHELD_CONSOLES",
    "LIST_TEXT_COLOR_NAMES",
    "LIST_TEXT_COLOR_RGB",
    "MULTITAP_CONSOLES",
    "PREFERRED_CORE_ORDER",
    "ROM_EXTENSIONS",
    "VK_FROM_NAME",
    "VK_NAMES",
    "XINPUT_TO_GBA_BTN",
    "apply_menu_nav_mapping",
    "border_available_for_console",
    "console_bezel_currently_active",
    "copy_tool_into",
    "ensure_console_folders",
    "controller_activity_ticks",
    "games_list_consoles", "GPU_REQUIRED_CONSOLES", "cpu_only_now", "render_core_options_ui",
    "find_psx_disc_siblings",
    "gamepad_permission_denied_path",
    "get_bios_dir_for_console",
    "match_console_for_folder_name",
    "match_consoles_for_bios_filename", "archive_extract_seconds", "known_bios_dump", "bios_file_matches", "KNOWN_BIOS_DUMPS",
    "match_consoles_for_core_filename",
    "menu_nav_connected",
    "player1_gpstate",
    "player_gpstate",
    "player_is_connected",
    "is_console_core_key",
    "resolve_active_bios_path",
    "resolve_active_core_path",
    "resolve_emulator_config_path",
    "resolve_preferred_core_filename",
]
