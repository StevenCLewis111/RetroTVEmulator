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
    """The console's ROM folder: the one picked for it (the settings' console_rom_dir) when it exists, else main/roms/<console>."""
    override = (folder_overrides or {}).get(console, "")
    if override and os.path.isdir(override):
        return override
    return os.path.join(main_dir, "roms", console)


def games(main_dir, consoles, folder_overrides=None, added_by_hand=None):
    """(console, game name, ROM path) of every game of the consoles: the files of each console's types in its ROM folder (and its folders a few deep, never its bezels), then the ROMs added by hand (the settings' console_roms_manual); one entry per game name a console. Never raises."""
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
            if name.lower() not in seen:
                seen.add(name.lower())
                found.append((console, name, path))
    return found


__all__ = ["GAME_CONSOLES", "CONSOLE_LABELS", "ROM_EXTENSIONS", "ROM_TAG_RE", "clean_rom_name", "rom_dir", "games"]
