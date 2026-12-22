"""The game's own name, the way RetroArch finds it: the ROM's checksum (an arcade game's set name) looked up in Libretro's game database (libretro-database), whose names are the Libretro Thumbnails names."""
# WARNING: owner 2026-12-19 ("how does retroarch scraper grab the right image" ... "do it just like retroarch"): RetroArch knows the exact release from the ROM's checksum and asks for that box art by name; only exact names are taken.

import json
import logging
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import zipfile
import zlib

try:
    import performance_governor as _gov
except Exception as _gov_import_error:
    logging.getLogger(__name__).warning("rom_database: performance_governor failed to import: %s", _gov_import_error)
    _gov = None

log = logging.getLogger(__name__)

# WARNING: the fallback values below must match COVER_ART_DATABASE_URL, COVER_ART_DATABASE_FILES, COVER_ART_DATABASE_KEEP_SECONDS and COVER_ART_CHECKSUM_MAX_BYTES in performance_governor.py; they are used only when that module fails to import.
DATABASE_URL = _gov.COVER_ART_DATABASE_URL if _gov is not None else "https://raw.githubusercontent.com/libretro/libretro-database/master/{path}"
DATABASE_FILES = _gov.COVER_ART_DATABASE_FILES if _gov is not None else {}
KEEP_SECONDS = _gov.COVER_ART_DATABASE_KEEP_SECONDS if _gov is not None else 2592000.0
CHECKSUM_MAX_BYTES = _gov.COVER_ART_CHECKSUM_MAX_BYTES if _gov is not None else 67108864
FETCH_TIMEOUT_SECONDS = _gov.COVER_ART_FETCH_TIMEOUT_SECONDS if _gov is not None else 20.0

FOLDER = ("data", "cover art", "database")
# WARNING: the consoles whose games are named by their ROM set's file name (sf2.zip), as RetroArch names arcade games; every other console by its ROM's checksum.
BY_SET_NAME = ("ARCADE",)

_GAME_RE = re.compile(r'^game \($(.*?)^\)', re.M | re.S)
_NAME_RE = re.compile(r'^\s*name "((?:[^"\\]|\\.)*)"', re.M)
_ROM_RE = re.compile(r'rom \( name (?:"((?:[^"\\]|\\.)*)"|(\S+)) (?:size \d+ )?crc ([0-9A-Fa-f]{8})')

_held = {}
_held_lock = threading.Lock()


def parse_dat(text):
    """({CRC: game name}, {ROM file name in small letters: game name}) of a clrmamepro database text."""
    by_crc, by_rom = {}, {}
    for block in _GAME_RE.finditer(text):
        body = block.group(1)
        name = _NAME_RE.search(body)
        if not name:
            continue
        game = name.group(1).replace('\\"', '"')
        for rom in _ROM_RE.finditer(body):
            rom_name = (rom.group(1) or rom.group(2) or "").replace('\\"', '"')
            by_crc.setdefault(rom.group(3).upper(), game)
            if rom_name:
                by_rom.setdefault(rom_name.lower(), game)
    return by_crc, by_rom


def _file(main_dir, console):
    safe = re.sub(r'[^A-Za-z0-9._ -]', "_", str(console))
    return os.path.join(main_dir, *FOLDER, "%s.json" % safe)


def _read_url(url, timeout):
    # WARNING: owner 2026-12-15: downloads wait while a channel change holds background work, like every other scan.
    if _gov is not None:
        _gov.wait_while_tuning(None, "a game database download")
    request = urllib.request.Request(url, headers={"User-Agent": "RetroTVEmulator"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def database(main_dir, console, fetch=None, now=None):
    """({CRC: name}, {ROM file name: name}) of the console from Libretro's game database, kept in memory and on disk for KEEP_SECONDS; ({}, {}) when it has none or it cannot be read and none is kept. `fetch(url, timeout)` is replaceable for tests."""
    now = time.time() if now is None else now
    with _held_lock:
        held = _held.get(console)
    if held is not None and now - held[0] < KEEP_SECONDS:
        return held[1], held[2]
    paths = list(DATABASE_FILES.get(console) or [])
    if not paths:
        return {}, {}
    path = _file(main_dir, console)
    saved = None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
    except FileNotFoundError:
        # WARNING: the normal end: this console's database was not read on this PC yet.
        saved = None
    except (OSError, ValueError) as exc:
        log.warning("[GAME DATABASE] the kept database of %s could not be read (%s); it is read again", console, exc)
        saved = None
    if saved and now - float(saved.get("at", 0)) < KEEP_SECONDS and saved.get("files") == paths:
        by_crc, by_rom = dict(saved.get("crc") or {}), dict(saved.get("rom") or {})
    else:
        by_crc, by_rom, read = {}, {}, 0
        for part in paths:
            url = DATABASE_URL.format(path=urllib.parse.quote(part))
            try:
                text = (fetch or _read_url)(url, FETCH_TIMEOUT_SECONDS).decode("utf-8", "replace")
            except Exception as exc:
                log.warning("[GAME DATABASE] %s could not be read for %s: %s", part, console, exc)
                continue
            crc, rom = parse_dat(text)
            for k, v in crc.items():
                by_crc.setdefault(k, v)
            for k, v in rom.items():
                by_rom.setdefault(k, v)
            read += 1
        if read == 0:
            if saved:
                log.warning("[GAME DATABASE] %s: the database could not be read again; the copy kept on this PC is used", console)
                by_crc, by_rom = dict(saved.get("crc") or {}), dict(saved.get("rom") or {})
            else:
                return {}, {}
        else:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"at": now, "files": paths, "crc": by_crc, "rom": by_rom}, fh)
                os.replace(tmp, path)
            except OSError as exc:
                log.warning("[GAME DATABASE] the database of %s could not be kept on this PC: %s", console, exc)
            log.info("[GAME DATABASE] %s: %d games read from Libretro's game database", console, len(set(by_crc.values())))
    with _held_lock:
        _held[console] = (now, by_crc, by_rom)
    return by_crc, by_rom


def _n64_big_endian(data):
    """An N64 ROM in the byte order the database counts (.z64); .v64 has each pair of bytes swapped, .n64 each four."""
    head = data[:4]
    if head == b"\x37\x80\x40\x12":
        out = bytearray(data)
        out[0::2], out[1::2] = data[1::2], data[0::2]
        return bytes(out)
    if head == b"\x40\x12\x37\x80":
        out = bytearray(len(data))
        for k in range(4):
            out[k::4] = data[3 - k::4]
        return bytes(out)
    return data


def _crcs_of_data(data, console):
    """Every checksum the database may hold for these ROM bytes: the whole file, and the file without a copier or emulator header."""
    out = []

    def add(chunk):
        crc = "%08X" % (zlib.crc32(chunk) & 0xFFFFFFFF)
        if crc not in out:
            out.append(crc)
    if console == "N64":
        data = _n64_big_endian(data)
    add(data)
    # WARNING: Libretro's NES, Atari 7800 and Lynx databases come with and without the ROM's header, and SNES ROMs may carry a 512-byte copier header; both are tried, as RetroArch does.
    if data[:4] in (b"NES\x1a", b"FDS\x1a") and len(data) > 16:
        add(data[16:])
    if data[1:10] == b"ATARI7800" and len(data) > 128:
        add(data[128:])
    if data[:4] == b"LYNX" and len(data) > 64:
        add(data[64:])
    if console == "SNES" and len(data) % 1024 == 512:
        add(data[512:])
    return out


def checksums(rom_path, console):
    """The checksums of the ROM (of the first file inside a .zip); [] when it cannot be read, is larger than CHECKSUM_MAX_BYTES, or is a disc image."""
    path = str(rom_path or "")
    try:
        if path.lower().endswith(".zip"):
            with zipfile.ZipFile(path) as zf:
                inner = [i for i in zf.infolist() if not i.is_dir()]
                if not inner:
                    return []
                first = inner[0]
                out = ["%08X" % first.CRC]
                if first.file_size <= CHECKSUM_MAX_BYTES:
                    for crc in _crcs_of_data(zf.read(first), console):
                        if crc not in out:
                            out.append(crc)
                return out
        if os.path.getsize(path) > CHECKSUM_MAX_BYTES:
            return []
        with open(path, "rb") as fh:
            return _crcs_of_data(fh.read(), console)
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError, RuntimeError) as exc:
        log.info("[GAME DATABASE] %s could not be read for its checksum: %s", os.path.basename(path), exc)
        return []


def game_name(main_dir, console, rom_path, fetch=None):
    """The game's name in Libretro's game database (its Libretro Thumbnails name), or None when the database does not know the ROM."""
    by_crc, by_rom = database(main_dir, console, fetch=fetch)
    if not by_crc and not by_rom:
        return None
    if console in BY_SET_NAME:
        found = by_rom.get(os.path.basename(str(rom_path or "")).lower())
        if found:
            return found
    for crc in checksums(rom_path, console):
        if crc in by_crc:
            return by_crc[crc]
    return None


def forget():
    """Drops the databases held in memory (tests)."""
    with _held_lock:
        _held.clear()


__all__ = ["parse_dat", "database", "checksums", "game_name", "forget", "DATABASE_FILES", "BY_SET_NAME"]
