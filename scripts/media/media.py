"""Media helpers and the RetroDatabase for the Retro TV Emulator.

WARNING: this module must import cleanly with dummy SDL drivers; the tests rely on it.
"""
import os
import re
import statistics
import base64
import sys
import json
import importlib.util
import tempfile
import contextlib
import copy
import hashlib
import datetime
import ctypes
import difflib
import threading
import shutil
import concurrent.futures
import time
import types
import zlib
import weakref
import logging
import math
import random
import subprocess
import numpy as np
import pygame
try:
    import cv2 as _cv2_fx
except Exception as _caught:
    logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "module: import cv2 as _cv2_fx", type(_caught).__name__, _caught)
    _cv2_fx = None


# ============================================================================
# SECTION: Logging & shared helpers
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

try:
    import performance_governor as _perf_governor
except Exception as _governor_import_error:
    logging.getLogger(__name__).warning("[MEDIA] could not import performance_governor, using the fallback values written in media.py: %s", _governor_import_error)
    _perf_governor = None
# WARNING: owner 2026-12-27 ("Create one that feeds both locations properly so they get the same answers"): what a file's own name says (season, episode, a show's movie tag, an extra) is read by name_reader, the same reader the Media Organizer uses.
import name_reader
# WARNING: owner 2026-12-27: background jobs are started through job_manager (named, in a lane, off the playback processors).
import job_manager


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _heavy_run(command, playing=None, **kwargs):
    """subprocess.run for ffmpeg: through the governor, at its priority with no window and off the playback cores (plan step B3)."""
    if _perf_governor is not None:
        return _perf_governor.run_heavy_work(command, playing=playing, **kwargs)
    # WARNING: used only when performance_governor cannot be imported: below normal priority, no window, every core.
    if os.name == "nt":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW
    return subprocess.run(command, **kwargs)


def _heavy_popen(command, playing=None, **kwargs):
    """subprocess.Popen for ffmpeg and the caption model: through the governor, at its priority with no window and off the playback cores (plan step B3)."""
    if _perf_governor is not None:
        return _perf_governor.start_heavy_work(command, playing=playing, **kwargs)
    # WARNING: used only when performance_governor cannot be imported: below normal priority, no window, every core.
    if os.name == "nt":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(command, **kwargs)

# WARNING: owner 2026-11-26: every memo that grows with the library or with time is made by the cache manager, so none can grow without a limit.
import cache_manager


def _time_critical():
    """True on the screen thread and the playback thread, which never wait on background work or a slow drive."""
    _check = getattr(_perf_governor, "is_time_critical_thread", None)
    if _check is not None:
        return _check()
    return threading.current_thread() is threading.main_thread()


# WARNING: the fallback number below must match SELECTION_BORDER_WIDTH in performance_governor.py; it is used only when that module fails to import.
SELECTION_BORDER_WIDTH = _perf_governor.SELECTION_BORDER_WIDTH if _perf_governor is not None else 5
# WARNING: the fallback below must match REMOTE_SCHEDULE_BLOCKS_NETWORK_PATHS in performance_governor.py; it is used only when that module fails to import.
REMOTE_SCHEDULE_BLOCKS_NETWORK_PATHS = _perf_governor.REMOTE_SCHEDULE_BLOCKS_NETWORK_PATHS if _perf_governor is not None else True
# WARNING: the fallback numbers below must match CONFIG_REPLACE_RETRIES, CONFIG_REPLACE_RETRY_DELAY_S in performance_governor.py; they are used only when that module fails to import.
CONFIG_REPLACE_RETRIES = _perf_governor.CONFIG_REPLACE_RETRIES if _perf_governor is not None else 5
SCHEDULER_TRANSIENT_WARN_GAP_SECONDS = _perf_governor.SCHEDULER_TRANSIENT_WARN_GAP_SECONDS if _perf_governor is not None else 600.0
_scheduler_transient_logged = {}
DRIVE_SLOW_STRIKE_WINDOW_SECONDS = _perf_governor.DRIVE_SLOW_STRIKE_WINDOW_SECONDS if _perf_governor is not None else 15.0
_drive_slow_strikes = {}
CONFIG_REPLACE_RETRY_DELAY_S = _perf_governor.CONFIG_REPLACE_RETRY_DELAY_S if _perf_governor is not None else 0.05


def _server_data_places(base_dir):
    """(assets/data/.json, [the places earlier versions kept the channel files: <install>/_internal/server/.json, <base>/server/.json])."""
    return (os.path.join(main_dir_for_base(base_dir), SCAN_DATA_FOLDER_NAME, SERVER_DATA_FOLDER_NAME),
            [os.path.join(base_dir, "_internal", "server", SERVER_DATA_FOLDER_NAME), os.path.join(base_dir, "server", SERVER_DATA_FOLDER_NAME)])


def server_data_dir(base_dir):
    """The folder holding every server's and user's channel files: assets/data/.json. The places earlier versions used are moved in on first use; while Windows will not let one move, that old folder is used."""
    # WARNING: owner 2026-11-26
    new_dir, old_dirs = _server_data_places(base_dir)
    use = new_dir
    for old_dir in old_dirs:
        if adopt_into_data_folder(old_dir, new_dir, "server and user channel files") == old_dir:
            use = old_dir
    return use


def server_data_dir_in_use(base_dir):
    """The same folder as server_data_dir without moving anything, for the server service, which only reads: assets/data/.json, or an old place while the program has not moved it yet."""
    new_dir, old_dirs = _server_data_places(base_dir)
    if os.path.isdir(new_dir):
        return new_dir
    return next((old_dir for old_dir in old_dirs if os.path.isdir(old_dir)), new_dir)


def _folder_safe_name(name, fallback):
    """A server name as a folder name: Windows-forbidden characters removed, trailing dots and spaces trimmed; the fallback when nothing is left."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(name or "")).strip().rstrip(". ")
    return cleaned or str(fallback)


def _replace_with_retry(tmp_path, final_path):
    """Renames a finished save onto its file, trying again for a moment when Windows says the file is busy (another program reading it)."""
    for attempt in range(CONFIG_REPLACE_RETRIES):
        try:
            os.replace(tmp_path, final_path)
            return
        except PermissionError:
            if attempt == CONFIG_REPLACE_RETRIES - 1:
                raise
            time.sleep(CONFIG_REPLACE_RETRY_DELAY_S)


# WARNING: the fallback number below must match MEDIA_WARNING_REPEAT_SECONDS in performance_governor.py; it is used only when that module fails to import.
_MEDIA_WARNING_REPEAT_SECONDS = _perf_governor.MEDIA_WARNING_REPEAT_SECONDS if _perf_governor is not None else 600.0
_media_warning_last = {}
_asr_slow_state = {"at": -1e9, "count": 0}


def _warn_once_per_while(message, *args):
    """Writes a warning, but the same words (the same file included) only once every _MEDIA_WARNING_REPEAT_SECONDS; a failure that repeats on every pass (3,700 lines about one missing file in one test log) says so once and again later, and a different file or reason still writes at once."""
    try:
        _text = message % args if args else message
    except Exception as _caught:
        _log_swallowed("_warn_once_per_while: _text = message % args if args else message", _caught)
        _text = message
    _now = time.monotonic()
    if _now - _media_warning_last.get(_text, -1e9) < _MEDIA_WARNING_REPEAT_SECONDS:
        return
    if len(_media_warning_last) > 2000:
        _media_warning_last.clear()
    _media_warning_last[_text] = _now
    log.warning("%s", _text)


_embedded_subtitle_fail_log = {"at": -1e9, "more": 0}


def _log_embedded_subtitle_failure(file_path, error):
    """One line for a file whose embedded subtitles could not be read; the files that fail the same way after it are counted and the count is in the next line (49 lines, one per file, in one test log)."""
    _now = time.monotonic()
    _state = _embedded_subtitle_fail_log
    if _now - _state["at"] < _MEDIA_WARNING_REPEAT_SECONDS:
        _state["more"] += 1
        return
    _more = _state["more"]
    _state.update({"at": _now, "more": 0})
    log.warning("_extract_embedded_subtitle_to_file: failed for %s: %s: %s%s", file_path, type(error).__name__,
                str(error).rsplit("]", 1)[-1].strip() or "no detail",
                "" if not _more else " (%d more file(s) failed the same way since the last line)" % _more)


def _media_warning(_key, message, *args):
    """Write one inexpensive line for a recoverable media failure, the same line only once every _MEDIA_WARNING_REPEAT_SECONDS."""
    _warn_once_per_while(message, *args)


def _is_network_path(text, allowed_host=None):
    """With allowed_host given, a share on that one machine (\\\\allowed_host\\share\\file, no parent-folder steps) is not counted. True for a network share (\\\\host\\share, //host/share, \\\\?\\UNC\\...) or a web address (anything with ://); a local drive path, including the \\\\?\\C:\\ long form, is not."""
    value = str(text or "").strip()
    if "://" in value:
        return True
    backslashed = value.replace("/", "\\")
    if allowed_host:
        for _host in ((allowed_host,) if isinstance(allowed_host, str) else tuple(allowed_host)):
            _prefix = "\\\\" + str(_host).lower() + "\\"
            if backslashed.lower().startswith(_prefix) and ".." not in backslashed.split("\\"):
                return False
    if backslashed.lower().startswith("\\\\?\\unc\\"):
        return True
    if backslashed.startswith("\\\\?\\") or backslashed.startswith("\\\\.\\"):
        return False
    return backslashed.startswith("\\\\")


def _item_has_network_path(value, depth=0, allowed_host=None):
    """True when any text inside one scheduled item (looked at three levels deep) is a network path."""
    if isinstance(value, str):
        return _is_network_path(value, allowed_host)
    if depth >= 3:
        return False
    if isinstance(value, dict):
        return any(_item_has_network_path(v, depth + 1, allowed_host) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_item_has_network_path(v, depth + 1, allowed_host) for v in value)
    return False


def _without_network_paths(channels, allowed_host=None):
    """Returns (a copy of a server's channels without every scheduled item that points at a network share or web address, how many items were left out)."""
    # WARNING: server mode takes its schedule from another machine on the network; an item that names a network share would make this PC try to sign in to that machine (and a web address would make the player fetch it), so such items never reach the scheduler.
    dropped = [0]

    def clean(value):
        if isinstance(value, list):
            kept = []
            for item in value:
                if isinstance(item, dict) and _item_has_network_path(item, 0, allowed_host):
                    dropped[0] += 1
                    continue
                kept.append(clean(item))
            return kept
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        return value
    return clean(channels), dropped[0]


# ============================================================================
# SECTION: Shortcut resolution
# ============================================================================

SHORTCUT_EXTENSIONS = {".lnk", ".url"}


def is_shortcut_path(path):
    """True if `path` is a Windows shortcut (.lnk/.url) or a symlink."""
    try:
        if os.path.islink(path):
            return True
    except OSError as _swallowed_error:
        _log_swallowed("is_shortcut_path: if os.path.islink(path):", _swallowed_error)
        pass
    return os.path.splitext(str(path))[1].lower() in SHORTCUT_EXTENSIONS


def _read_lnk_target(path):
    """Pull the target path out of a Windows .lnk (Shell Link) file with no external dependency."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as _swallowed_error:
        _log_swallowed("_read_lnk_target: with open(path, 'rb') as f:", _swallowed_error)
        return None

    if len(data) < 0x4C or data[:4] != b"\x4C\x00\x00\x00":
        return None

    flags = int.from_bytes(data[0x14:0x18], "little")
    HAS_LINK_TARGET_ID_LIST = 0x01
    HAS_LINK_INFO           = 0x02
    offset = 0x4C

    if flags & HAS_LINK_TARGET_ID_LIST:
        if offset + 2 > len(data):
            return None
        idlist_size = int.from_bytes(data[offset:offset + 2], "little")
        offset += 2 + idlist_size

    if not (flags & HAS_LINK_INFO) or offset + 4 > len(data):
        return None

    li_size = int.from_bytes(data[offset:offset + 4], "little")
    li = data[offset:offset + li_size]
    if len(li) < 16:
        return None

    li_flags = int.from_bytes(li[8:12], "little")
    VOLUME_ID_AND_LOCAL_BASE_PATH = 0x01
    if not (li_flags & VOLUME_ID_AND_LOCAL_BASE_PATH):
        return None

    local_base_off = int.from_bytes(li[16:20], "little")
    if not local_base_off or local_base_off >= len(li):
        return None

    end = li.find(b"\x00", local_base_off)
    if end == -1:
        end = len(li)
    raw = li[local_base_off:end]
    try:
        return raw.decode("mbcs" if os.name == "nt" else "cp1252", errors="replace") or None
    except LookupError:
        return raw.decode("utf-8", errors="replace") or None


def resolve_shortcut_target(path):
    """Return the local path a shortcut points at, or None if it can't be resolved."""
    try:
        if os.path.islink(path):
            target = os.readlink(path)
            if not os.path.isabs(target):
                target = os.path.join(os.path.dirname(path), target)
            return os.path.normpath(target)
    except OSError as _swallowed_error:
        _log_swallowed("resolve_shortcut_target: if os.path.islink(path):", _swallowed_error)
        pass

    ext = os.path.splitext(str(path))[1].lower()
    if ext == ".lnk":
        target = _read_lnk_target(path)
        return os.path.normpath(target) if target else None

    if ext == ".url":
        try:
            with open(path, "r", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if line[:4].lower() == "url=":
                        raw = line[4:].strip()
                        if raw.lower().startswith("file:///"):
                            from urllib.parse import unquote
                            local = unquote(raw[8:]).replace("/", os.sep)
                            return os.path.normpath(local)
                        return None
        except OSError as _swallowed_error:
            _log_swallowed("resolve_shortcut_target: with open(path, 'r', errors='replace') as f:", _swallowed_error)
            return None

    return None


def resolve_shortcut_chain(path, max_hops=8):
    """Follow a shortcut (or a shortcut pointing at another shortcut) down to a real file/folder path."""
    current = path
    seen = set()
    for _ in range(max_hops):
        if not is_shortcut_path(current):
            return current
        if current in seen:
            return current
        seen.add(current)
        target = resolve_shortcut_target(current)
        if not target:
            return current
        current = target
    return current


def strip_shortcut_display_suffix(name):
    """Drop the .lnk/.url extension and Windows' ' - Shortcut' suffix from a shortcut's filename for display."""
    base, ext = os.path.splitext(name)
    if ext.lower() in SHORTCUT_EXTENSIONS:
        name = base
    name = re.sub(r'(?i)\s*-\s*shortcut(?:\s*\(\d+\))?\s*$', '', name).strip()
    return name or base


def resolve_dir_entry(entry_path, entry_name, entry=None):
    """Resolve one os.scandir() entry, following a shortcut or symlink to its real target. Pass the os.DirEntry as `entry` to reuse the stat info scandir already fetched instead of asking the OS for it again."""
    target = entry_path
    if is_shortcut_path(entry_path):
        resolved = resolve_shortcut_chain(entry_path)
        if resolved == entry_path or not os.path.exists(resolved):
            return None, None, None
        target = resolved

    display_name = strip_shortcut_display_suffix(entry_name)
    try:
        if entry is not None and target == entry_path:
            if entry.is_dir():
                return "dir", os.path.normpath(target), display_name
            if entry.is_file():
                return "file", os.path.normpath(target), display_name
            return None, None, None
        if os.path.isdir(target):
            return "dir", os.path.normpath(target), display_name
        if os.path.isfile(target):
            return "file", os.path.normpath(target), display_name
    except OSError as _swallowed_error:
        _log_swallowed("resolve_dir_entry: if os.path.isdir(target):", _swallowed_error)
        pass
    return None, None, None


def iter_files_resolving_shortcuts(root, ignored_dir_names=None, valid_exts=None,
                                    is_drive_responsive=None, tally=None):
    """Recursively yield real file paths under `root`, following shortcut and symlink folders into their targets. When `tally` is a dict, it counts what the walk passed by: "asleep" folders whose drive was not answering, "unreadable" folders, "entries" listed, "wrong_type" files and "unresolved" entries."""
    ignored_dir_names = ignored_dir_names or set()
    seen_dirs = set()
    tally = {} if tally is None else tally

    def _count(name):
        tally[name] = tally.get(name, 0) + 1

    def _walk(dir_path):
        if _on_server_share(dir_path):
            # WARNING: owner 2026-11-30 ("audit anything still using the share"): a server's folders are never walked over the share; the server scans its own folders and sends the list.
            _count("server share, not walked")
            return
        if is_drive_responsive is not None and not is_drive_responsive(dir_path):
            _count("asleep")
            return
        try:
            real = os.path.realpath(dir_path)
        except OSError as _swallowed_error:
            _log_swallowed("iter_files_resolving_shortcuts._walk: real = os.path.realpath(dir_path)", _swallowed_error)
            real = dir_path
        if real in seen_dirs:
            return
        seen_dirs.add(real)
        try:
            entries = list(os.scandir(dir_path))
        except (PermissionError, OSError) as _swallowed_error:
            _log_swallowed("iter_files_resolving_shortcuts._walk: entries = list(os.scandir(dir_path))", _swallowed_error)
            _count("unreadable")
            return
        tally["entries"] = tally.get("entries", 0) + len(entries)

        subdirs = []
        files = []
        for entry in entries:
            try:
                kind, real_path, _disp = resolve_dir_entry(entry.path, entry.name, entry)
            except OSError as _swallowed_error:
                _log_swallowed("iter_files_resolving_shortcuts._walk: kind, real_path, _disp = resolve_dir_entry(entry.path, entry.name)", _swallowed_error)
                _count("unresolved")
                continue
            if kind is None:
                _count("unresolved")
            elif kind == "dir":
                if entry.name.lower() not in ignored_dir_names:
                    subdirs.append(real_path)
            elif kind == "file":
                files.append((entry.name, real_path))

        subdirs.sort()
        files.sort(key=lambda x: x[0].lower())
        for fname, fpath in files:
            if valid_exts is None or os.path.splitext(fpath.lower())[1] in valid_exts:
                yield fpath
            else:
                _count("wrong_type")
        for sd in subdirs:
            yield from _walk(sd)

    yield from _walk(root)


# ============================================================================
# SECTION: Display-title cleanup
# ============================================================================

VIDEO_DISPLAY_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv", ".flv",
    ".mpg", ".mpeg", ".ts", ".m2ts",
}
AUDIO_DISPLAY_EXTS = {".mp3", ".wav", ".ogg", ".oga", ".flac", ".m4a", ".aac", ".wma", ".opus"}


_title_failures_logged = cache_manager.flags("title failures logged")
def clean_video_display_title(raw_title, log_failure=True):
    """Clean a video's display name: strips season/episode markers, resolution, codec and rip tags, folder path and extension."""

    def _strip_markers(text):
        t = text.replace("_", " ")
        t = re.sub(r'[\[\(][^\]\)]*[\]\)]', ' ', t)

        _CUT_PATTERNS = [
            r's\d{1,2}[\.\s_-]*[ex]\d{1,3}\b',
            r'\bseason[\.\s_-]*\d+\b',
            r'\b\d{1,2}x\d{2,3}\b',
            r'\bepisode[\.\s_-]*\d+\b',
            r'\bep[\.\s_-]*\d+\b',
            r'\bpart[\.\s_-]*\d+\b',
            r'\bpt\.?[\.\s_-]*\d+\b',
            r'\b(?:19|20)\d{2}\b',
            r'\b(?:1080p|720p|480p|2160p|4k)\b',
            r'\b(?:dvdrip|webrip|web-?dl|blu-?ray|hdtv|xvid|divx|x264|x265|h26[45]|hevc|aac|ac3|dts|remux|repack|proper|extended|unrated)\b',
        ]
        # WARNING: a bare "E15" is stripped only when it leads the name; stripping it mid-string eats real titles.
        _LEADING_EP_PATTERNS = _CUT_PATTERNS[:5] + [r'e\d{1,3}\b']
        for _ in range(4):
            _lead = None
            for pat in _LEADING_EP_PATTERNS:
                _lead = re.match(r'^[\s\.\-\u2013\u2014:]*(?:' + pat + r')', t, re.IGNORECASE)
                if _lead:
                    break
            if not _lead:
                break
            t = t[_lead.end():]
            t = re.sub(r'^[\s\.\-\u2013\u2014:]+', '', t)

        cut_at = len(t)
        for pat in _CUT_PATTERNS:
            m = re.search(pat, t, re.IGNORECASE)
            if m and m.start() < cut_at:
                cut_at = m.start()

        t = t[:cut_at]
        t = t.replace(".", " ").replace("-", " ")
        t = re.sub(r'\s+', ' ', t).strip()
        return t

    s = raw_title if isinstance(raw_title, str) else str(raw_title)
    _original_raw = s
    if "/" in s or "\\" in s:
        s = os.path.basename(s)
    if "." in s:
        s = os.path.splitext(s)[0]

    cleaned = _strip_markers(s)
    if cleaned:
        return cleaned

    if "/" in _original_raw or "\\" in _original_raw:
        _folder = os.path.dirname(_original_raw)
        for _ in range(3):
            if not _folder:
                break
            cleaned_folder = _strip_markers(os.path.basename(_folder))
            if cleaned_folder:
                return cleaned_folder
            _next = os.path.dirname(_folder)
            if _next == _folder:
                break
            _folder = _next

    if log_failure and _original_raw not in _title_failures_logged:
        # WARNING: logged once per name; the guide asks for the same name on every build (owner log 2026-11-03: 48 repeats).
        if len(_title_failures_logged) < 5000:
            _title_failures_logged.add(_original_raw)
        log.warning("[TITLE] no title could be read from %r; the file shows without one", _original_raw)
    return cleaned


_MUSIC_TITLE_JUNK_PATTERNS = [
    r'\bthe\s+complete\s+greatest\s+hits\b',
    r'\bcomplete\s+greatest\s+hits\b',
    r'\bgreatest\s+hits\b',
    r'\bthe\s+very\s+best\s+of\b',
    r'\bvery\s+best\s+of\b',
    r'\bthe\s+best\s+of\b',
    r'\bthe\s+complete\s+collection\b',
    r'\bcomplete\s+collection\b',
    r'\bdefinitive\s+collection\b',
    r'\bultimate\s+collection\b',
    r'\bessential\s+collection\b',
    r'\banthology\b',
    r'\bbox\s*set\b',
    r'\bd\d{1,2}t\d{1,3}\b',
    r'\bdisc\s*\d+\b',
    r'\bcd\s*\d+\b',
    r'[\[\(]\s*cd\s*[\]\)]',
    r'_?www\.[a-z0-9\-]+\.[a-z]{2,}',
    r'\b[a-z0-9\-]+\.(?:com|net|org|info)\b',
    r'\b(?:19|20)\d{2}\s+digitally\s+remastered\b',
    r'\b(?:19|20)\d{2}\s+remaster(?:ed)?\b',
    r'\bdigitally\s+remastered\b',
    r'\bremaster(?:ed)?\b',
    r'\bbonus\s+track\b',
    r'\bappended\s+track\b',
    r'\bdeluxe\s+edition\b',
    r'\bexpanded\s+edition\b',
    r'\bspecial\s+edition\b',
    r'[\[\(]\s*live\s+acoustic\s*[\]\)]',
    r'[\[\(]\s*live\s*[\]\)]',
    r'\btrack\s*\d+\b',
    r'\btk\s*\d+\b',
    r'\bside\s*[ab]\b',
    r'\bvinyl\s+rip\b',
    r'\bcd\s+rip\b',
    r'[\[\(]\s*rip\s*[\]\)]',
    r'\bhigh\s+quality\b',
    r'[\[\(]\s*hq\s*[\]\)]',
    r'[\[\(]\s*hd\s*[\]\)]',
    r'[\[\(]\s*free\s+download\s*[\]\)]',
    r'\buploaded\s+by\s+\S+',
    r'[\[\(]\s*exclusive\s*[\]\)]',
    r'\bmp3\b',
    r'\bwav\b',
    r'\bflac\b',
    r'\baac\b',
    r'\b\d{2,3}\s*kbps\b',
    r'\bvbr\b',
    r'\blossless\b',
]


def clean_music_display_title(raw_title):
    """Clean a music track's display name: strips album branding, disc-track codes and site watermarks."""
    t = raw_title if isinstance(raw_title, str) else str(raw_title)
    if "/" in t or "\\" in t:
        t = os.path.basename(t)
    if "." in t:
        t = os.path.splitext(t)[0]
    for pat in _MUSIC_TITLE_JUNK_PATTERNS:
        t = re.sub(pat, ' ', t, flags=re.IGNORECASE)
    t = re.sub(r'[\(\[]\s*-?\s*[\)\]]', ' ', t)
    t = re.sub(r'\s*-\s*(?=(?:-\s*)*(?:$|-))', ' ', t)
    t = re.sub(r'\s+', ' ', t)
    t = t.strip(' -:.,')
    return t


# WARNING: owner 2026-12-22: folders that hold songs without naming an artist or album (a music root, a download folder); a song in one shows no artist or album from it.
_SONG_FOLDERS_WITHOUT_NAMES = {"music", "my music", "songs", "audio", "mp3", "mp3s", "downloads", "download", "desktop", "documents",
                               "unknown artist", "unknown album", "various", "various artists", "misc", "new folder"}


def song_display_name(path, show_artist=True, show_album=False):
    """The visualizer's song name for a song file: its own name (track number and junk taken off), with the artist and album
    in front from the Organizer's Music\\Artist\\Album\\01 - Song layout when their switches are on and the folders name them
    (Artist - Album - Song Name). Read from the path alone: nothing is looked up or read from the file."""
    # WARNING: owner 2026-12-22 ("it dont add these things, just shows it if available. the organizer is for renaming"; "the visualizer music names is for the visualizer top right corner. on the channel and in the tv guide preview").
    parts = [p for p in re.split(r"[\\/]+", str(path or "")) if p]
    stem = os.path.splitext(parts[-1])[0] if parts else ""
    song = clean_music_display_title(re.sub(r"^[0-9\s\.\-_]+", "", stem)) or stem
    folders = [p for p in parts[:-1] if not re.match(r"^[A-Za-z]:$", p)]

    def named(folder):
        return folder if folder and folder.strip().lower() not in _SONG_FOLDERS_WITHOUT_NAMES else ""
    album = named(folders[-1]) if len(folders) >= 2 else ""
    artist = named(folders[-2]) if len(folders) >= 2 and album else ""
    front = [t for t, on in ((artist, show_artist), (album, show_album)) if on and t]
    return " - ".join(front + [song])


def explorer_file_label(name, ext):
    """A File Explorer row's name for a file: its own name with only its type taken off, so what the Organizer put in a name (year, genre, rating, season and episode, episode name, artist, album) shows."""
    # WARNING: owner 2026-12-22 ("file explorers that ignore stuff for the names, should show the stuff you can add to the names if they are added"); the guide, banners and visualizer still name things their own way.
    ext = str(ext or "")
    return name[:-len(ext)] if ext and str(name).lower().endswith(ext.lower()) else name


def clean_display_title_for_ext(name, ext):
    """Route display-name cleanup by extension: video cleaner, music cleaner, or plain shortcut/extension stripping for anything else."""
    ext = (ext or "").lower()
    if ext in VIDEO_DISPLAY_EXTS:
        return clean_video_display_title(name)
    if ext in AUDIO_DISPLAY_EXTS:
        return clean_music_display_title(name)
    base = os.path.splitext(name)[0] if ext else name
    return base


def guide_display_title(entry):
    """Build a guide title as SERIES plus the episode name, without file-name IDs."""
    if not isinstance(entry, dict):
        return clean_video_display_title(entry)
    path = str(entry.get("path", entry.get("file", "")))
    series = str(entry.get("_series_title", "")).strip()
    if not series and path:
        # WARNING: owner 2026-11-15: a movie is named by its own file name; the folder it sits in (a "Drama and Musicals" folder, an "Iron Man Movies" marathon group) only names it when the file name has no title of its own.
        if (not _flex_episode_marker(os.path.splitext(os.path.basename(path))[0])
                and (is_movie_track(entry) or not entry.get("duration"))):
            _own_title = clean_video_display_title(os.path.basename(path), log_failure=False)
            if _own_title:
                return _own_title
        series, _season, _episode = _flex_series_and_season({"path": path})
    series = _flex_clean_series_title(series) if series else ""
    stem = os.path.splitext(os.path.basename(path))[0]
    episode = stem.replace("_", " ")
    if series:
        episode = re.sub(re.escape(series), " ", episode, count=1, flags=re.IGNORECASE)
    episode = re.sub(r"(?i)\\b(?:season|series)[\\s._-]*\\d+\\b", " ", episode)
    episode = re.sub(r"(?i)\\bs\\d{1,2}[\\s._-]*e\\d{1,3}\\b", " ", episode)
    episode = re.sub(r"(?i)\\b(?:episode|ep)[\\s._-]*\\d+\\b", " ", episode)
    episode = re.sub(r"(?<![A-Za-z])\\d{1,3}(?:[\\s._-]+|$)", " ", episode)
    episode = re.sub(r"[\\(\\[][^\\)\\]]*(?:480p|720p|1080p|dvdrip|webrip|x264|h264)[^\\)\\]]*[\\)\\]]", " ", episode, flags=re.IGNORECASE)
    episode = re.sub(r"\\s+", " ", episode).strip(" .-_:")
    # WARNING: an episode part with nothing left once the show name and episode code are taken out is normal; the guide shows the show name then, so it is not a failure.
    episode = clean_video_display_title(episode, log_failure=False)
    if not episode or _normalize_show_key(episode) == _normalize_show_key(series):
        return series or clean_video_display_title(stem)
    return (series + " — " + episode) if series else episode


# WARNING: owner 2026-12-22 (TV Guide Options): the age ratings and genres the Organizer can write in a movie's name ("Shrek (2001) [Animation] [PG]") or as the folder between Movies and the film; only these are taken as a genre or a rating, so a collection folder ("Iron Man Movies") is never one.
_GUIDE_RATINGS = ("G", "PG", "PG-13", "R", "NC-17", "NR", "UNRATED", "TV-Y", "TV-Y7", "TV-Y7-FV", "TV-G", "TV-PG", "TV-14", "TV-MA")
_GUIDE_GENRES = ("Anime", "Animation", "Documentary", "Horror", "Sci-Fi", "Fantasy", "Comedy", "Crime", "Action", "Thriller", "Mystery", "Romance",
                 "Family", "Children", "Western", "War", "History", "Music", "Sports", "Adventure", "Reality", "Talk Show", "Drama")
_GUIDE_MOVIE_FOLDERS = ("movies", "movie", "films", "film")
_guide_title_memo = {}


def _guide_rating(text):
    t = str(text or "").strip().upper()
    return next((r for r in _GUIDE_RATINGS if r == t), "")


def _guide_genre(text):
    t = str(text or "").strip().lower()
    return next((g for g in _GUIDE_GENRES if g.lower() == t), "")


def guide_title_parts(entry):
    """What a guide title can show for one file, read from its name and folders only (nothing is looked up): {"kind": "episode", "series", "season", "episode", "code", "name"} or {"kind": "movie", "title", "year", "genre", "rating"}."""
    path = str(entry.get("path", entry.get("file", ""))) if isinstance(entry, dict) else str(entry)
    parts = [p for p in re.split(r"[\\/]+", path) if p]
    stem = os.path.splitext(parts[-1])[0] if parts else ""
    base = guide_display_title(entry) if isinstance(entry, dict) else clean_video_display_title(entry)
    marker = _flex_episode_marker(stem) if stem else None
    if marker is not None:
        series, name = base.split(" — ", 1) if " — " in base else (base, "")
        # WARNING: the episode's code is shown by the switches, so one left in the name ("S04M02 Mewtwo Strikes Back", "S01E01A Tommy's First Birthday") is taken off it.
        name = re.sub(r"(?i)^(?:s\d{1,2}(?:[ex]\d{1,3})*(?:m\d{1,3})?[ab]?|e\d{1,3}|m\d{1,3})\b[\s\-–—:.]*", "", name).strip()
        season = marker[0] if re.search(r"(?i)(?<![a-z0-9])s\d|season|\d\s*x\s*\d", stem) else None
        label = _episode_label(path) or ""
        return {"kind": "episode", "series": series, "season": season, "episode": marker[1], "code": label, "name": name}
    year = genre = rating = ""
    found = re.search(r"\((\d{4})\)", stem)
    if found:
        year = found.group(1)
    for tag in re.findall(r"\[([^\]]+)\]", stem):
        genre = genre or _guide_genre(tag)
        rating = rating or _guide_rating(tag)
    folders = parts[:-1]
    for i, folder in enumerate(folders):
        if folder.lower() in _GUIDE_MOVIE_FOLDERS and i + 1 < len(folders):
            under = folders[i + 1]
            genre = genre or _guide_genre(under)
            rating = rating or _guide_rating(under)
    if not year and folders:
        found = re.search(r"\((\d{4})\)\s*$", folders[-1])
        if found and _normalize_show_key(re.sub(r"\(\d{4}\)\s*$", "", folders[-1])) == _normalize_show_key(base):
            year = found.group(1)
    return {"kind": "movie", "title": base, "year": year, "genre": genre, "rating": rating}


def _guide_episode_code(parts, options):
    """The code an episode's switches show: S01E02, S01, E02 (a show's movie S04M02, S04, M02), or nothing."""
    show_season, show_episode = options.get("guide_show_season"), options.get("guide_show_episode")
    season, number = parts.get("season"), parts.get("episode")
    if number is None:
        return ""
    movie = number >= SEASON_MOVIE_NUMBER_BASE if isinstance(number, int) else False
    tail = ("M%02d" % (number - SEASON_MOVIE_NUMBER_BASE)) if movie else ("E%02d" % int(number))
    head = ("S%02d" % int(season)) if season is not None else ""
    if show_season and show_episode:
        return head + tail
    if show_season:
        return head
    return tail if show_episode else ""


def _guide_title_from_parts(parts, options):
    if parts["kind"] == "episode":
        code = _guide_episode_code(parts, options)
        name = parts["name"] if options.get("guide_show_episode_name") else ""
        return parts["series"] + (" " + code if code else "") + (" — " + name if name else "")
    title = parts["title"]
    if options.get("guide_show_year") and parts["year"]:
        title += " (%s)" % parts["year"]
    for key, tag in (("guide_show_genre", "genre"), ("guide_show_rating", "rating")):
        if options.get(key) and parts[tag]:
            title += " [%s]" % parts[tag]
    return title


def _guide_memo(key, make):
    hit = _guide_title_memo.get(key)
    if hit is None:
        if len(_guide_title_memo) > 8192:
            _guide_title_memo.clear()
        hit = _guide_title_memo[key] = make()
    return hit


def guide_title_with_options(entry, options):
    """A guide cell's title with what TV Guide Options turns on (options: {setting: on}): a show's season and episode numbers and its episode's name, a movie's year, genre and age rating, each only when its name or folders say it. Remembered per file and choice, as the guide draws every frame."""
    # WARNING: owner 2026-12-22 ("it dont add these things, just shows it if available. the organizer is for renaming. this just allows you to see what you have renamed in the guide").
    if not isinstance(entry, dict):
        return clean_video_display_title(entry)
    opts = tuple(sorted((k, bool(v)) for k, v in (options or {}).items()))
    key = ("one", str(entry.get("path", entry.get("file", ""))), str(entry.get("_series_title", "")), bool(entry.get("duration")), is_movie_track(entry), opts)
    return _guide_memo(key, lambda: _guide_title_from_parts(guide_title_parts(entry), dict(opts)))


def guide_pair_title_with_options(entry, options):
    """The title of a cell that combines two episodes, with what TV Guide Options turns on: the series once when both belong to it ("Ed Edd n Eddy S01E01 + S01E02"), else both titles; guide_pair_title when the switches show nothing that tells the two apart."""
    if not isinstance(entry, dict) or entry.get("shorts"):
        return guide_pair_title(entry)
    opts = dict(sorted((k, bool(v)) for k, v in (options or {}).items()))
    pieces = []
    for k in ("pair_ep1", "pair_ep2"):
        ep, path = entry.get(k), entry.get(k + "_path", "")
        piece = dict(ep) if isinstance(ep, dict) else {"path": path}
        piece.setdefault("path", path)
        if piece.get("path"):
            pieces.append(piece)
    if len(pieces) != 2:
        return guide_pair_title(entry)
    key = ("pair", tuple(str(p.get("path")) for p in pieces), tuple(sorted(opts.items())))

    def make():
        a, b = guide_title_parts(pieces[0]), guide_title_parts(pieces[1])
        if a["kind"] == b["kind"] == "episode" and a["series"] == b["series"]:
            tails = []
            for part in (a, b):
                code = _guide_episode_code(part, opts)
                name = part["name"] if opts.get("guide_show_episode_name") else ""
                tails.append(" — ".join(t for t in (code, name) if t))
            if not all(tails):
                return guide_pair_title(entry)
            return a["series"] + (" " if _guide_episode_code(a, opts) else " — ") + " + ".join(tails)
        first, second = _guide_title_from_parts(a, opts), _guide_title_from_parts(b, opts)
        return guide_pair_title(entry) if first == second else first + " + " + second
    return _guide_memo(key, make)


def guide_pair_title(entry):
    """Build the guide title of a cell that combines two episodes: both episodes by name as 'A + B', the series written once when both belong to it, and never one name standing for two episodes."""
    if not isinstance(entry, dict):
        return clean_video_display_title(entry)
    if entry.get("shorts"):
        # WARNING: owner 2026-11-23: two lone shorts aired together are one guide cell named Shorts.
        return "Shorts"
    parts = []
    for key in ("pair_ep1", "pair_ep2"):
        episode = entry.get(key)
        path = entry.get(key + "_path", "")
        if isinstance(episode, dict):
            piece = dict(episode)
            piece.setdefault("path", path)
        else:
            piece = {"path": path}
        if piece.get("path"):
            parts.append(piece)
    if not parts:
        return guide_display_title(entry)
    titles = [guide_display_title(piece) for piece in parts]
    if len(titles) == 1:
        return titles[0]
    separator = " — "
    first, second = titles
    if first == second:
        labels = [_episode_label(piece.get("path", "")) for piece in parts]
        if all(labels) and labels[0] != labels[1]:
            return first + separator + labels[0] + " + " + labels[1]
        return first + " + " + second
    if separator in first and separator in second:
        series_1, episode_1 = first.split(separator, 1)
        series_2, episode_2 = second.split(separator, 1)
        if series_1 == series_2:
            return series_1 + separator + episode_1 + " + " + episode_2
    return first + " + " + second


# ============================================================================
# SECTION: Shared video effects
# ============================================================================

_video_effects_cache = {
    "params":      None,
    "channel_lut": None,
    "sat_factor":  1.0,
    "cv2_key":     None,
    "cv2_lut":     None,
    "cv2_mat":     None,
}
_video_effects_cv2_state = {"disabled": False}
_effect_scratch = {
    "surf":      None,
    "float_buf": None,
}


def _get_video_effects(db):
    brightness = db.config.get("brightness", 50) if db else 50
    contrast   = db.config.get("contrast",   50) if db else 50
    color_sat  = db.config.get("color",      50) if db else 50
    sharpness  = db.config.get("sharpness",  50) if db else 50
    tint       = db.config.get("tint",       50) if db else 50
    fx_active  = (brightness != 50 or contrast != 50 or color_sat != 50
                  or sharpness != 50 or tint != 50)
    return brightness, contrast, color_sat, sharpness, tint, fx_active


def _fx_channel_offsets(surf):
    """Return (r_off, g_off, b_off), the channel byte offsets in a 24-bit pygame surface, or None for layouts the cv2 path can't handle."""
    try:
        if sys.byteorder != "little" or surf.get_bytesize() != 3:
            return None
        shifts = surf.get_shifts()[:3]
        if any(sh % 8 for sh in shifts):
            return None
        offs = tuple(sh // 8 for sh in shifts)
        return offs if sorted(offs) == [0, 1, 2] else None
    except Exception as _swallowed_error:
        _log_swallowed("_fx_channel_offsets: return None", _swallowed_error)
        return None


def _apply_video_effects_cv2(cached_surf, offs, current_params, channel_lut, color):
    """In-place Brightness/Contrast/Tint LUT + Color blend + Sharpness on the 24-bit scratch surface using cv2."""
    brightness, contrast, color_p, tint, sharpness = current_params
    key = (current_params, offs)
    cache = _video_effects_cache
    if cache["cv2_key"] != key:
        lut3 = np.empty((256, 1, 3), dtype=np.uint8)
        for ch in range(3):
            lut3[:, 0, offs[ch]] = channel_lut[ch]
        sat = color_p / 50.0
        luma = (0.299, 0.587, 0.114)
        luma_by_byte = [0.0, 0.0, 0.0]
        for ch in range(3):
            luma_by_byte[offs[ch]] = luma[ch]
        mat = np.zeros((3, 4), dtype=np.float32)
        for i in range(3):
            for j in range(3):
                mat[i, j] = (sat if i == j else 0.0) + (1.0 - sat) * luma_by_byte[j]
            mat[i, 3] = -0.5
        cache["cv2_lut"], cache["cv2_mat"], cache["cv2_key"] = lut3, mat, key

    w, h, pitch = cached_surf.get_width(), cached_surf.get_height(), cached_surf.get_pitch()
    buf = cached_surf.get_buffer()
    view = None
    try:
        view = np.frombuffer(buf, dtype=np.uint8, count=pitch * h).reshape(h, pitch)[:, :w * 3].reshape(h, w, 3)
        if not (brightness == 50 and contrast == 50 and tint == 50):
            _cv2_fx.LUT(view, cache["cv2_lut"], dst=view)
        if color_p != 50:
            _cv2_fx.transform(view, cache["cv2_mat"], dst=view)
        if sharpness != 50:
            _sharp_strength = (sharpness - 50) / 50.0
            _blurred = _cv2_fx.GaussianBlur(view, (0, 0), 1.0)
            _cv2_fx.addWeighted(view, 1.0 + _sharp_strength, _blurred, -_sharp_strength, 0, dst=view)
    finally:
        view = None
        del buf


# WARNING: the fallback numbers below must match VLC_TINT_HUE_DEGREES_PER_STEP, VLC_SHARPEN_SIGMA_PER_STEP, VLC_BLUR_SIGMA_PER_STEP in performance_governor.py; they are used only when that module fails to import.
VLC_TINT_HUE_DEGREES_PER_STEP = _perf_governor.VLC_TINT_HUE_DEGREES_PER_STEP if _perf_governor is not None else 0.6
VLC_SHARPEN_SIGMA_PER_STEP = _perf_governor.VLC_SHARPEN_SIGMA_PER_STEP if _perf_governor is not None else 0.02
VLC_BLUR_SIGMA_PER_STEP = _perf_governor.VLC_BLUR_SIGMA_PER_STEP if _perf_governor is not None else 0.02


def vlc_picture_adjust(brightness=50, contrast=50, color=50, tint=50):
    """Returns the values of VLC's adjust filter (brightness, contrast, saturation, hue, gamma) that look like the Video tab's Brightness, Contrast, Color and Tint, or None when all four are at 50."""
    # WARNING: VLC works out a picture as (brightness - 1) * 255 + contrast * value, turning on 0, while the Video tab turns contrast on the middle grey (128); the brightness handed to VLC carries that difference, and VLC's contrast leaves colour alone, so the saturation handed over carries the contrast too.
    if brightness == 50 and contrast == 50 and color == 50 and tint == 50:
        return None
    gain = contrast / 50.0
    offset = (brightness - 50) * 2.55
    lift = ((offset - 128.0) * gain + 128.0) / 255.0
    return {
        "brightness": max(0.0, min(2.0, 1.0 + lift)),
        "contrast": max(0.0, min(2.0, gain)),
        "saturation": max(0.0, min(3.0, (color / 50.0) * gain)),
        "hue": max(-180.0, min(180.0, (tint - 50) * VLC_TINT_HUE_DEGREES_PER_STEP)),
        "gamma": 1.0,
    }


def vlc_sharpness_filter(sharpness=50):
    """Returns (VLC filter name, its strength option, strength) for the Video tab's Sharpness: sharpen above 50, gaussianblur below 50; None at 50."""
    if sharpness > 50:
        return "sharpen", "sharpen-sigma", min(2.0, (sharpness - 50) * VLC_SHARPEN_SIGMA_PER_STEP)
    if sharpness < 50:
        return "gaussianblur", "gaussianblur-sigma", (50 - sharpness) * VLC_BLUR_SIGMA_PER_STEP
    return None


def vlc_picture_media_options(brightness=50, contrast=50, color=50, sharpness=50, tint=50):
    """Returns (the media options that make VLC draw the Video tab's picture adjustments for one file, whether the adjust filter is in them)."""
    adjust = vlc_picture_adjust(brightness, contrast, color, tint)
    sharp = vlc_sharpness_filter(sharpness)
    chain, options = [], []
    if adjust is not None:
        chain.append("adjust")
        options += [":%s=%.4f" % (name, value) for name, value in adjust.items()]
    if sharp is not None:
        chain.append(sharp[0])
        options.append(":%s=%.4f" % (sharp[1], sharp[2]))
    if chain:
        options.insert(0, ":video-filter=" + ":".join(chain))
    return options, adjust is not None


def apply_video_effects(surface, brightness=50, contrast=50, color=50, sharpness=50, tint=50):

    if brightness == 50 and contrast == 50 and color == 50 and tint == 50 and sharpness == 50:
        return surface

    try:
        current_params = (brightness, contrast, color, tint, sharpness)

        if _video_effects_cache["params"] != current_params:
            brightness_offset = (brightness - 50) * 2.55
            contrast_factor   = contrast / 50.0

            base = np.arange(256, dtype=np.float32)
            base = base + brightness_offset
            base = (base - 128) * contrast_factor + 128

            tint_shift = (tint - 50) * 1.5
            r_lut = np.clip(base + tint_shift * 0.5, 0, 255).astype(np.uint8)
            g_lut = np.clip(base - tint_shift,        0, 255).astype(np.uint8)
            b_lut = np.clip(base + tint_shift * 0.5, 0, 255).astype(np.uint8)

            _video_effects_cache["params"]      = current_params
            _video_effects_cache["channel_lut"] = np.stack([r_lut, g_lut, b_lut])
            _video_effects_cache["sat_factor"]  = color / 50.0

        channel_lut = _video_effects_cache["channel_lut"]
        sat_factor  = _video_effects_cache["sat_factor"]

        w, h = surface.get_width(), surface.get_height()

        cached_surf = _effect_scratch["surf"]
        if cached_surf is None or cached_surf.get_width() != w or cached_surf.get_height() != h:
            _effect_scratch["surf"]      = pygame.Surface((w, h), 0, 24)
            _effect_scratch["float_buf"] = None
            cached_surf = _effect_scratch["surf"]

        cached_surf.blit(surface, (0, 0))

        _cv2_fx_failed = False
        if _cv2_fx is not None and not _video_effects_cv2_state["disabled"]:
            _offs = _fx_channel_offsets(cached_surf)
            if _offs is not None:
                try:
                    _apply_video_effects_cv2(cached_surf, _offs, current_params, channel_lut, color)
                    return cached_surf
                except Exception as _cv2_fx_error:
                    _video_effects_cv2_state["disabled"] = True
                    _cv2_fx_failed = True
                    _media_warning(
                        "video_effects_cv2_error",
                        "[VIDEO EFFECTS] cv2 fast path failed; using the NumPy path from now on: %s",
                        # WARNING: log str(e), not the exception; a buffering log handler would keep the traceback and the locked pixel view alive.
                        str(_cv2_fx_error),
                    )
        if _cv2_fx_failed:
            import gc
            gc.collect()
            cached_surf.blit(surface, (0, 0))

        arr = pygame.surfarray.pixels3d(cached_surf)

        arr[:, :, 0] = channel_lut[0][arr[:, :, 0]]
        arr[:, :, 1] = channel_lut[1][arr[:, :, 1]]
        arr[:, :, 2] = channel_lut[2][arr[:, :, 2]]

        if color != 50:
            shape = arr.shape

            fb = _effect_scratch["float_buf"]
            if fb is None or fb.shape != shape:
                fb = np.empty(shape, dtype=np.float32)
                _effect_scratch["float_buf"] = fb

            np.copyto(fb, arr, casting="unsafe")

            gray = (0.299 * fb[:, :, 0] +
                    0.587 * fb[:, :, 1] +
                    0.114 * fb[:, :, 2])[:, :, None]
            fb -= gray
            fb *= sat_factor
            fb += gray
            np.clip(fb, 0, 255, out=fb)

            np.copyto(arr, fb, casting="unsafe")

        if sharpness != 50:
            strength = (sharpness - 50) / 50.0

            fb = _effect_scratch["float_buf"]
            if fb is None or fb.shape != arr.shape:
                fb = np.empty(arr.shape, dtype=np.float32)
                _effect_scratch["float_buf"] = fb
            np.copyto(fb, arr, casting="unsafe")

            padded = np.pad(fb, ((1, 1), (1, 1), (0, 0)), mode="edge")
            blurred = (
                padded[0:-2, 0:-2] + padded[0:-2, 1:-1] + padded[0:-2, 2:] +
                padded[1:-1, 0:-2] + padded[1:-1, 1:-1] + padded[1:-1, 2:] +
                padded[2:,   0:-2] + padded[2:,   1:-1] + padded[2:,   2:]
            ) * (1.0 / 9.0)

            fb += strength * (fb - blurred)
            np.clip(fb, 0, 255, out=fb)
            np.copyto(arr, fb, casting="unsafe")

        del arr

        return cached_surf

    except Exception as effect_error:
        _media_warning(
            "video_effects_error",
            "[VIDEO EFFECTS] Processing failed; using the unmodified surface: %s",
            effect_error,
        )
        return surface


# ============================================================================
# SECTION: Path-exists cache & disk I/O throttling
# ============================================================================


def _now_ms():
    return time.time() * 1000.0


_path_exists_cache = {}
_path_exists_cache_lock = threading.Lock()

# WARNING: the fallback numbers below must match PATH_EXISTS_CACHE_SWEEP_INTERVAL_MS, PATH_EXISTS_CACHE_MAX_ENTRIES in performance_governor.py; they are used only when that module fails to import.
_PATH_EXISTS_CACHE_SWEEP_INTERVAL_MS = _perf_governor.PATH_EXISTS_CACHE_SWEEP_INTERVAL_MS if _perf_governor is not None else 60000
_PATH_EXISTS_CACHE_MAX_ENTRIES = _perf_governor.PATH_EXISTS_CACHE_MAX_ENTRIES if _perf_governor is not None else 20000
_last_path_exists_cache_sweep_ms = 0.0

# WARNING: the fallback numbers below must match PATH_NOT_FOUND_TTL_MS, PATH_FOUND_TTL_MS, PATH_UNKNOWN_TTL_MS in performance_governor.py; they are used only when that module fails to import.
_PATH_NOT_FOUND_TTL_MS = _perf_governor.PATH_NOT_FOUND_TTL_MS if _perf_governor is not None else 5000
_PATH_FOUND_TTL_MS = _perf_governor.PATH_FOUND_TTL_MS if _perf_governor is not None else 30000
_PATH_UNKNOWN_TTL_MS = _perf_governor.PATH_UNKNOWN_TTL_MS if _perf_governor is not None else 1500
# WARNING: the fallback number below must match PATH_STALE_KEEP_MS in performance_governor.py; it is used only when that module fails to import.
_PATH_STALE_KEEP_MS = _perf_governor.PATH_STALE_KEEP_MS if _perf_governor is not None else 600000
_path_status_generation = [0]
_path_refresh_queue = {}
# WARNING: {folder: paths of that folder held in _path_exists_cache}; kept under _path_exists_cache_lock.
_path_folder_index = {}
# WARNING: Moved on whenever a path joins or leaves _path_folder_index (the whole index, and each folder on its own); kept under _path_exists_cache_lock.
_folder_files_generation = [0]
_folder_version = cache_manager.memo("folder versions")
_path_last_status = cache_manager.memo("file presence")
# WARNING: treat PATH_UNKNOWN like PRESENT for eligibility; never drop a file because its drive had a rough moment.
PATH_PRESENT = "present"
PATH_MISSING = "missing"
PATH_UNKNOWN = "unknown"

# WARNING: the fallback number below must match FAST_DISK_IO_MAX_CONCURRENT in performance_governor.py; it is used only when that module fails to import.
FAST_DISK_IO_MAX_CONCURRENT = _perf_governor.FAST_DISK_IO_MAX_CONCURRENT if _perf_governor is not None else 3
_FAST_DISK_IO_SEMAPHORE = threading.BoundedSemaphore(FAST_DISK_IO_MAX_CONCURRENT)

# WARNING: the fallback number below must match LOUDNESS_PROBE_MAX_CONCURRENT in performance_governor.py; it is used only when that module fails to import.
LOUDNESS_PROBE_MAX_CONCURRENT = _perf_governor.LOUDNESS_PROBE_MAX_CONCURRENT if _perf_governor is not None else 2
_LOUDNESS_PROBE_SEMAPHORE = threading.BoundedSemaphore(LOUDNESS_PROBE_MAX_CONCURRENT)

# WARNING: the fallback number below must match FIRST_START_PRIORITY_DISK_SLOTS in performance_governor.py; it is used only when that module fails to import.
_FAST_DISK_IO_PRIORITY_SLOTS = _perf_governor.FIRST_START_PRIORITY_DISK_SLOTS if _perf_governor is not None else 3
_FAST_DISK_IO_PRIORITY_SEMAPHORE = threading.BoundedSemaphore(_FAST_DISK_IO_PRIORITY_SLOTS)

_LOUDNESS_PRIORITY_SEMAPHORE = threading.BoundedSemaphore(1)
# WARNING: the fallback number below must match LOUDNESS_PARALLEL_MAX_CONCURRENT in performance_governor.py; it is used only when that module fails to import.
LOUDNESS_PARALLEL_MAX_CONCURRENT = _perf_governor.LOUDNESS_PARALLEL_MAX_CONCURRENT if _perf_governor is not None else 8
_LOUDNESS_PARALLEL_SEMAPHORE = threading.BoundedSemaphore(LOUDNESS_PARALLEL_MAX_CONCURRENT)

# WARNING: the fallback number below must match MUSIC_LOUDNESS_PROBE_MAX_CONCURRENT in performance_governor.py; it is used only when that module fails to import.
MUSIC_LOUDNESS_PROBE_MAX_CONCURRENT = _perf_governor.MUSIC_LOUDNESS_PROBE_MAX_CONCURRENT if _perf_governor is not None else 1
_MUSIC_LOUDNESS_PROBE_SEMAPHORE = threading.BoundedSemaphore(MUSIC_LOUDNESS_PROBE_MAX_CONCURRENT)

_LIVE_PLAYBACK_PRIORITY = threading.Event()
# WARNING: owner 2026-12-27 ("i want to get ride of any constant check we can in place of stuff that lets it know when instead"): set while no live open holds the priority, so a background read waits for it to clear instead of looking every 20 ms.
_LIVE_PLAYBACK_CLEAR = threading.Event()
_LIVE_PLAYBACK_CLEAR.set()
# WARNING: the fallback number below must match LIVE_PLAYBACK_PRIORITY_MAX_WAIT_S in performance_governor.py; it is used only when that module fails to import.
_LIVE_PLAYBACK_PRIORITY_MAX_WAIT_S = _perf_governor.LIVE_PLAYBACK_PRIORITY_MAX_WAIT_S if _perf_governor is not None else 2.5


def set_live_playback_priority(active):
    """Mark live playback as opening (True) or finished opening (False) so background work yields."""
    # WARNING: pair every True with a False in a finally.
    if active:
        _LIVE_PLAYBACK_CLEAR.clear()
        _LIVE_PLAYBACK_PRIORITY.set()
    else:
        _LIVE_PLAYBACK_PRIORITY.clear()
        _LIVE_PLAYBACK_CLEAR.set()


def _yield_to_live_playback(label=""):
    """Wait, bounded, for a live channel change to finish opening its file before a background disk read starts."""
    if not _LIVE_PLAYBACK_PRIORITY.is_set():
        return
    # WARNING: first-scan work in a priority scope is the live open itself and must never wait on the flag it is clearing.
    if _perf_governor is not None and _perf_governor.in_priority_scope():
        return
    # WARNING: the screen thread and the playback thread are the live playback itself (and the menus); they must never sleep waiting on a flag they own. Only background threads yield.
    if _time_critical():
        return
    _wait_start = _now_ms()
    _deadline_ms = _wait_start + (_LIVE_PLAYBACK_PRIORITY_MAX_WAIT_S * 1000)
    _LIVE_PLAYBACK_CLEAR.wait(max(0.0, (_deadline_ms - _now_ms()) / 1000.0))

def _acquire_idle(semaphore, timeout=None):
    """Takes a semaphore; when it is taken by another thread the scan place this thread holds is handed back while it waits. True when it was taken."""
    if semaphore.acquire(blocking=False):
        return True
    if _perf_governor is not None:
        with _perf_governor.scan_slot_idle():
            return semaphore.acquire() if timeout is None else semaphore.acquire(timeout=timeout)
    return semaphore.acquire() if timeout is None else semaphore.acquire(timeout=timeout)


@contextlib.contextmanager
def _gov_gate(lane, priority=False, timeout=None, label=""):
    """Asks the performance governor to admit one unit of background work; True when admitted, False if the caller's timeout expired; admits everything if the governor is missing or errors."""
    gate = None
    if _perf_governor is not None:
        try:
            gate = _perf_governor.gate(lane, priority=priority, timeout=timeout, label=label)
        except Exception as _gate_err:
            log.warning("[GOVERNOR] gate unavailable, admitting: %s", _gate_err)
    if gate is None:
        yield True
        return
    with gate as _admitted:
        yield _admitted


def _fast_disk_lane(label):
    """Map a job kind to its governor lane: picture_box to cropdetect, asr_extract to none, dialogue_probe to loudness, everything else to probe_and_duration."""
    if label.startswith("asr_extract"):
        return None
    if label.startswith("picture_box"):
        return "cropdetect_threads"
    # WARNING: the audio-track listing is loudness work; filed under the length-probe lane it waited behind every length probe while its loudness window held a place (owner log 2026-11-06).
    if label.startswith("dialogue_probe"):
        return "loudness_and_bake"
    return "probe_and_duration"


@contextlib.contextmanager
def _fast_disk_io_slot(label=""):
    """Like `with _FAST_DISK_IO_SEMAPHORE:` but first yields to live playback, then asks the governor to admit the job."""
    _yield_to_live_playback(label)
    _lane = _fast_disk_lane(label)
    _semaphore = _FAST_DISK_IO_SEMAPHORE
    # WARNING: first-scan work takes its own disk slots only while the governor says this PC can run the first-start scans together; otherwise it shares the background slots.
    if (_perf_governor is not None and _perf_governor.in_priority_scope()
            and _perf_governor.first_start_scans_concurrent()):
        _semaphore = _FAST_DISK_IO_PRIORITY_SEMAPHORE
    if _lane is None:
        _acquire_idle(_semaphore)
        try:
            yield
        finally:
            _semaphore.release()
        return
    with _gov_gate(_lane, label=label):
        _acquire_idle(_semaphore)
        try:
            yield
        finally:
            _semaphore.release()


def _note_folder_files_changed(folder):
    """Moves the folder index generation and the folder's own version on; call with _path_exists_cache_lock held."""
    _folder_files_generation[0] += 1
    _folder_version[folder] = _folder_version.get(folder, 0) + 1


def _sweep_path_exists_cache(now_ms):
    """Drop entries whose TTL has expired."""
    # WARNING: call with _path_exists_cache_lock held.
    expired = []
    for path, (status, cached_at) in _path_exists_cache.items():
        if status == PATH_MISSING:
            ttl = _PATH_NOT_FOUND_TTL_MS
        elif status == PATH_PRESENT:
            ttl = _PATH_FOUND_TTL_MS
        else:
            ttl = _PATH_UNKNOWN_TTL_MS
        if now_ms - cached_at >= max(ttl, _PATH_STALE_KEEP_MS):
            expired.append(path)
    for path in expired:
        _path_exists_cache.pop(path, None)
        _held = _path_folder_index.get(os.path.dirname(path))
        if _held is not None and path in _held:
            _held.discard(path)
            _note_folder_files_changed(os.path.dirname(path))
            if not _held:
                _path_folder_index.pop(os.path.dirname(path), None)


_path_sweep_size_floor = [0]


def _path_sweep_due_by_size():
    """True when the cache is over _PATH_EXISTS_CACHE_MAX_ENTRIES and has grown by a tenth since a size sweep that could not bring it under."""
    size = len(_path_exists_cache)
    return size > _PATH_EXISTS_CACHE_MAX_ENTRIES and size > _path_sweep_size_floor[0] * 1.1


def _maybe_sweep_path_exists_cache(now_ms):
    """Best-effort periodic + size-triggered sweep."""
    global _last_path_exists_cache_sweep_ms
    due_by_time = (now_ms - _last_path_exists_cache_sweep_ms) >= _PATH_EXISTS_CACHE_SWEEP_INTERVAL_MS
    due_by_size = _path_sweep_due_by_size()
    if not (due_by_time or due_by_size):
        return
    _sweep_path_exists_cache(now_ms)
    _last_path_exists_cache_sweep_ms = now_ms
    # WARNING: owner send_logs89 2026-12-25 (the screen froze 50 s and the program was restarted): a library bigger than the cap whose statuses were all newer than _PATH_STALE_KEEP_MS stayed over the cap after a sweep, so every status read swept every entry again (a server's 14,513 files read for a channel lineup on the screen thread); a sweep that leaves the cache over the cap waits for it to grow a tenth more.
    _path_sweep_size_floor[0] = len(_path_exists_cache) if len(_path_exists_cache) > _PATH_EXISTS_CACHE_MAX_ENTRIES else 0


# WARNING: must match _DRIVE_CHECK_TIMEOUT_MS below.
# WARNING: the fallback number below must match PATH_EXISTS_PROBE_TIMEOUT_MS in performance_governor.py; it is used only when that module fails to import.
_PATH_EXISTS_PROBE_TIMEOUT_MS = _perf_governor.PATH_EXISTS_PROBE_TIMEOUT_MS if _perf_governor is not None else 2500
# WARNING: the fallback numbers below must match SCREEN_THREAD_FIRST_LOOK_MS and SCREEN_THREAD_SLOW_DRIVE_HOLD_MS in performance_governor.py; they are used only when that module fails to import.
_SCREEN_THREAD_FIRST_LOOK_MS = _perf_governor.SCREEN_THREAD_FIRST_LOOK_MS if _perf_governor is not None else 150
_SCREEN_THREAD_SLOW_DRIVE_HOLD_MS = _perf_governor.SCREEN_THREAD_SLOW_DRIVE_HOLD_MS if _perf_governor is not None else 10000
_screen_thread_slow_roots = {}


# WARNING: the fallback numbers below must match PATH_CHECK_LIST_MIN_PATHS and PATH_CHECK_SIBLING_DUE_FRACTION in performance_governor.py; they are used only when that module fails to import.
_PATH_CHECK_LIST_MIN_PATHS = _perf_governor.PATH_CHECK_LIST_MIN_PATHS if _perf_governor is not None else 2
_PATH_CHECK_SIBLING_DUE_FRACTION = _perf_governor.PATH_CHECK_SIBLING_DUE_FRACTION if _perf_governor is not None else 0.5


def _check_folder_paths(folder, paths, now_ms):
    """{path: PATH_PRESENT or PATH_MISSING} for the given paths of one folder and for the held paths of that folder that are due soon: one listing of the folder answers them all when there are at least _PATH_CHECK_LIST_MIN_PATHS, otherwise each is looked up on its own."""
    with _path_exists_cache_lock:
        held = list(_path_folder_index.get(folder, ()))
        asked = set(paths)
        due = []
        for q in held:
            entry = _path_exists_cache.get(q)
            if q not in asked and entry is not None and entry[0] == PATH_PRESENT and now_ms - entry[1] >= _PATH_FOUND_TTL_MS * _PATH_CHECK_SIBLING_DUE_FRACTION:
                due.append(q)
    targets = list(paths) + due
    if _on_server_share(folder) or any(_on_server_share(q) for q in paths):
        # WARNING: owner 2026-11-30: "yes we are moving over to HTTP fully"; a server's files are checked with one ask to its HTTP file server, never over the share; when it does not answer nothing is known (unknown, never missing).
        relay = _http_relay()
        try:
            answer = relay.http_exists(targets) if relay else None
        except Exception as _swallowed_error:
            _log_swallowed("_check_folder_paths: asking the server over HTTP", _swallowed_error)
            answer = None
        if answer is None:
            if targets:
                _share_root_gone(targets[0])
            return {q: PATH_UNKNOWN for q in targets}
        return {q: PATH_PRESENT if answer.get(q) else PATH_MISSING for q in targets}
    if len(targets) < _PATH_CHECK_LIST_MIN_PATHS or not folder:
        found = {q: PATH_PRESENT if os.path.exists(long_form(q)) else PATH_MISSING for q in paths}
    else:
        try:
            names = {os.path.normcase(n) for n in os.listdir(long_form(folder))}
            found = {q: PATH_PRESENT if os.path.normcase(os.path.basename(q)) in names else PATH_MISSING for q in targets}
        except (FileNotFoundError, NotADirectoryError) as _caught:
            _log_swallowed("_check_folder_paths: names = {os.path.normcase(n) for n in os.listdir(long_form(folder))}", _caught)
            found = {q: PATH_MISSING for q in targets}
        except OSError:
            found = {q: PATH_PRESENT if os.path.exists(long_form(q)) else PATH_MISSING for q in paths}
    # WARNING: owner 2026-11-28 (plan step B4, send_logs87 to 89): a file on a server's share whose share does not answer (the server is off, or its name does not resolve after a power cut) is not missing, it is out of reach; "missing" would take it off its channel for good (R17).
    missing = [q for q, status in found.items() if status == PATH_MISSING and str(q).startswith("\\\\")]
    if missing and _share_root_gone(missing[0]):
        for q in missing:
            found[q] = PATH_UNKNOWN
    return found


_share_relay_module = [None]


def _http_relay():
    """share_relay (imported on first use), which reads a server's files over its HTTP file server; None when it did not import."""
    if _share_relay_module[0] is None:
        try:
            import share_relay as _relay_module
            _share_relay_module[0] = _relay_module
        except Exception as _import_error:
            _log_swallowed("_http_relay: importing share_relay", _import_error)
            _share_relay_module[0] = False
    return _share_relay_module[0] or None


def _on_server_share(path):
    """True for a path on a server's share (two backslashes, not a \\\\?\\ form); such a path is never opened, listed or looked at over the share."""
    # WARNING: owner 2026-11-30: "yes we are moving over to HTTP fully".
    text = str(path or "")
    return text.startswith("\\\\") and not text.startswith("\\\\?\\") and not text.startswith("\\\\.\\")


def _server_answers(path):
    """True when the server of a share path answers over HTTP."""
    relay = _http_relay()
    try:
        return bool(relay and relay.server_answers(path))
    except Exception as _swallowed_error:
        _log_swallowed("_server_answers: asking the server over HTTP", _swallowed_error)
        return False


def probe_target(path):
    """What ffmpeg and the duration probe open for a file: a server's file at its HTTP address, a file of this PC in the form Windows opens past 260 characters."""
    if _on_server_share(path):
        relay = _http_relay()
        url = relay.http_url(path) if relay else None
        if url:
            return url
    return long_form(path)


def file_size(path):
    """The size in bytes of a file: a server's file asked over HTTP, a file of this PC read from its drive; raises OSError when it cannot be had."""
    if _on_server_share(path):
        relay = _http_relay()
        if relay is None:
            raise OSError("the relay did not import, so %s cannot be asked over HTTP" % path)
        return relay.http_stat(path)[0]
    return os.path.getsize(long_form(path))


def file_exists(path):
    """True when the file is there: a server's file asked over its HTTP file server (False when the server does not answer, with a line saying so), a file of this PC looked up on its drive. Background threads only."""
    if not path:
        return False
    if _on_server_share(path):
        relay = _http_relay()
        try:
            answer = relay.http_exists([path]) if relay else None
        except Exception as _exists_err:
            log.warning("[SERVER HTTP] could not ask the server whether %s is there: %s", failed_file_name(str(path)), _exists_err)
            return False
        if answer is None:
            log.info("[SERVER HTTP] the server did not answer whether %s is there; it is taken as not there for now", os.path.basename(str(path)))
            return False
        return bool(answer.get(path))
    return os.path.exists(long_form(path))


def open_for_read(path):
    """A file opened to read bytes (seek and read): a server's file over its HTTP file server, a file of this PC from its drive; raises OSError. The caller closes it."""
    if _on_server_share(path):
        relay = _http_relay()
        if relay is None:
            raise OSError("the relay did not import, so %s cannot be read over HTTP" % path)
        relay.hold_for_tune()
        return relay._open_http(path)
    return open(long_form(path), "rb")


class _StatView:
    """The two fields of an os.stat result the caption steps read, made from file_stat_key."""

    def __init__(self, mtime, size):
        self.st_mtime, self.st_size = mtime, size
        self.st_mtime_ns = int(mtime * 1e9)


def file_stat_key(path):
    """(mtime, size) of a file, for telling whether it changed: over HTTP for a server's file, from the drive otherwise; raises OSError."""
    if _on_server_share(path):
        relay = _http_relay()
        if relay is None:
            raise OSError("the relay did not import, so %s cannot be asked over HTTP" % path)
        size, mtime_ns = relay.http_stat(path)
        return mtime_ns / 1e9, size
    st = os.stat(long_form(path))
    return st.st_mtime, st.st_size


def read_text_file(path, max_bytes=None):
    """The text of a small file (a caption file): a server's file read over its HTTP file server, a file of this PC from its drive; raises OSError (and ValueError when it is over max_bytes)."""
    if _on_server_share(path):
        relay = _http_relay()
        if relay is None:
            raise OSError("the relay did not import, so %s cannot be read over HTTP" % path)
        relay.hold_for_tune()
        handle = relay._open_http(path)
        try:
            if max_bytes is not None and handle.size > max_bytes:
                raise ValueError("%s is over %d bytes" % (path, max_bytes))
            parts = []
            while True:
                chunk = handle.read(1048576)
                if not chunk:
                    break
                parts.append(chunk)
        finally:
            handle.close()
        return b"".join(parts).decode("utf-8-sig", errors="replace")
    if max_bytes is not None and os.path.getsize(long_form(path)) > max_bytes:
        raise ValueError("%s is over %d bytes" % (path, max_bytes))
    with open(long_form(path), "r", encoding="utf-8-sig", errors="replace") as handle:
        return handle.read()


def _share_root_gone(path):
    """For a path on a server's share: True when the share's root folder does not answer at the address it is opened under now; the share is then marked unresponsive, so its health thread watches for it to come back. Checker threads only."""
    root = _drive_root_of(path)
    if not root or not str(root).startswith("\\\\"):
        return False
    # WARNING: owner 2026-11-30: "yes we are moving over to HTTP fully"; the server is asked over HTTP whether it is up, never its share.
    if _server_answers(root):
        return False
    now_ms = _now_ms()
    with _drive_health_lock:
        _watched_drive_roots.add(root)
        _previous = _drive_health.get(root, {})
        _drive_health[root] = {"responsive": False, "checked_at": now_ms, "checking_since": None,
                               "unresponsive_since": _previous.get("unresponsive_since") or now_ms}
    _warn_once_per_while("[DRIVE HEALTH] %s does not answer (the server is off or its name does not resolve): its files are out of reach, not missing, and stay on their channels", root)
    _wake_drive_prober(root)
    return True


def share_unreachable(path):
    """True when the path is on a server's share that is not answering now (its drive health says so); memory only."""
    text = str(path or "")
    return text.startswith("\\\\") and not _is_drive_responsive(text)


def local_drive_unreachable(path):
    """The root of the drive of this PC (a hard drive or USB drive, not a server's share) the path is on when that drive is not answering now or is unplugged (its drive health says so), else ''; memory only."""
    text = str(path or "")
    if not text or text.startswith("\\\\") or _is_drive_responsive(text):
        return ""
    return _drive_root_of(text) or ""


class _PathCheckers:
    """One long-lived thread per drive answers the existence checks for that drive, a folder at a time, and stores each answer in the path cache; a drive that hangs holds its one thread and the checks for it wait in line instead of each starting a thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._drives = {}

    def submit(self, paths):
        """Puts the paths in line on their drives' threads; {path: event that is set once its answer is stored, or None when the path's drive checker is stuck}. A path already in line shares the one check."""
        events = {}
        now = time.monotonic()
        with self._lock:
            for p in paths:
                # WARNING: owner 2026-11-28 (plan step B4, send_logs89): a share is checked under the address it is opened at now, so checks never queue behind the old name's stuck checker.
                root = _drive_root_of(share_location(p)) or ""
                drive = self._drives.get(root)
                if drive is None:
                    drive = {"wake": threading.Event(), "folders": {}, "busy_since": None}
                    self._drives[root] = drive
                    threading.Thread(target=self._worker, args=(root,), daemon=True, name="PathExistsProbe-%s" % root).start()
                # WARNING: owner 2026-11-28 (plan step B4, send_logs89: 264 checks stood in line behind one share that did not answer): while a drive's checker is stuck past the probe time no check is put in line for it; the caller gets no answer at once (PATH_UNKNOWN).
                if drive["busy_since"] is not None and now - drive["busy_since"] > _PATH_EXISTS_PROBE_TIMEOUT_MS / 1000.0:
                    events[p] = None
                    continue
                waiting = drive["folders"].setdefault(os.path.dirname(p), {})
                event = waiting.get(p)
                if event is None:
                    event = waiting[p] = threading.Event()
                events[p] = event
                drive["wake"].set()
        return events

    def _worker(self, root):
        drive = self._drives[root]
        while True:
            drive["wake"].wait()
            with self._lock:
                if not drive["folders"]:
                    drive["wake"].clear()
                    continue
                folder = next(iter(drive["folders"]))
                waiting = drive["folders"].pop(folder)
                drive["busy_since"] = time.monotonic()
            now_ms = _now_ms()
            try:
                found = _check_folder_paths(folder, list(waiting), now_ms)
            except Exception as _swallowed_error:
                _log_swallowed("_PathCheckers._worker: checking a folder", _swallowed_error)
                found = {q: PATH_MISSING for q in waiting}
            finally:
                with self._lock:
                    drive["busy_since"] = None
            for q, status in found.items():
                _store_path_status(q, status, _now_ms())
            for event in waiting.values():
                event.set()


    def waiting(self):
        """How many path checks are in line on all drives."""
        with self._lock:
            return sum(len(paths) for drive in self._drives.values() for paths in drive["folders"].values())


_path_checkers = _PathCheckers()


def path_checks_waiting():
    """How many file existence checks are waiting for their drive's checker thread."""
    return _path_checkers.waiting()


def _held_path_status(p):
    entry = _path_exists_cache.get(p)
    return entry[0] if entry is not None else PATH_UNKNOWN


def _bounded_os_path_exists(p, timeout_ms=_PATH_EXISTS_PROBE_TIMEOUT_MS):
    """Whether p exists, answered by its drive's checker thread and waited for at most timeout_ms, so a hung drive can't block the caller."""
    event = _path_checkers.submit([p])[p]
    if event is not None and event.wait(timeout_ms / 1000.0):
        return _held_path_status(p)
    return _slow_path_check(p, timeout_ms)


def _slow_path_check(p, timeout_ms):
    """A check of p did not come back within timeout_ms: the second slow check on its drive within DRIVE_SLOW_STRIKE_WINDOW_SECONDS marks the drive unresponsive; the answer is PATH_UNKNOWN."""
    root = _drive_root_of(p)
    if root is not None and _on_server_share(root):
        # WARNING: owner 2026-11-30 (send_logs111: one HTTP existence ask that took over 2.5 s marked the music share unresponsive, and the Visualizer stopped a song that was streaming fine): a server's share is marked unresponsive only when its HTTP file server has stopped answering (the relay's own count of failed asks), never for one slow ask.
        relay = _http_relay()
        try:
            _down = bool(relay and relay.http_down(p))
        except Exception as _down_err:
            log.warning("[DRIVE HEALTH] could not ask the relay whether %s answers over HTTP: %s", root, _down_err)
            _down = False
        if not _down:
            _warn_once_per_while("[DRIVE HEALTH] %s: an existence check over HTTP took over %dms; the server still answers over HTTP, so it is not marked unresponsive", root, timeout_ms)
            return PATH_UNKNOWN
    elif root is not None and not _drive_slow_probe_is_second_strike(root):
        return PATH_UNKNOWN
    if root is not None:
        with _drive_health_lock:
            _watched_drive_roots.add(root)
            _drive_health[root] = {"responsive": False, "checked_at": _now_ms(), "checking_since": None}
        # WARNING: owner 2026-11-15: a drive that goes slow and answers again over and over (494 lines in one kids PC log) is written once every MEDIA_WARNING_REPEAT_SECONDS; the recovery is the one line that says it answered.
        _warn_once_per_while(
            "[DRIVE HEALTH] %s marked unresponsive -- an existence check took over %dms and never returned. "
            "Path checks on this drive assume the file is present until it recovers; a genuinely missing file is "
            "still caught when it fails to play.",
            root, timeout_ms,
        )
    return PATH_UNKNOWN


def _drive_slow_probe_is_second_strike(root):
    """True when this slow existence check on `root` is the second within DRIVE_SLOW_STRIKE_WINDOW_SECONDS; the first only notes the time and the check answers 'unknown'."""
    # WARNING: owner 2026-11-15: one share that was slow for 2.5 s was marked unresponsive 902 times in a CRT log and recovered about 3 s later each time, and each mark made a failing open give up on the share at once
    now = time.monotonic()
    first = _drive_slow_strikes.get(root)
    if first is not None and now - first <= DRIVE_SLOW_STRIKE_WINDOW_SECONDS:
        _drive_slow_strikes.pop(root, None)
        return True
    _drive_slow_strikes[root] = now
    return False


_path_status_thread = threading.local()


def allow_stale_path_status(value=True):
    """Called once by a background thread that may use a path status held past its time (its re-check is queued for the channel-ready thread) instead of waiting on the drive for it."""
    _path_status_thread.stale_ok = bool(value)


def _path_status_ttl_ms(status):
    if status == PATH_MISSING:
        return _PATH_NOT_FOUND_TTL_MS
    if status == PATH_PRESENT:
        return _PATH_FOUND_TTL_MS
    return _PATH_UNKNOWN_TTL_MS


def _store_path_status(p, status, now_ms):
    """Remembers a path's status and moves the path generation on when the status differs from the one held."""
    with _path_exists_cache_lock:
        if _path_last_status.get(p) != status:
            _path_last_status[p] = status
            _path_status_generation[0] += 1
        _path_exists_cache[p] = (status, now_ms)
        _folder = os.path.dirname(p)
        _members = _path_folder_index.setdefault(_folder, set())
        if p not in _members:
            _members.add(p)
            _note_folder_files_changed(_folder)


def _check_path_status_now(p):
    if not _is_drive_responsive(p):
        return PATH_UNKNOWN
    return _bounded_os_path_exists(p)


def path_status_generation():
    """A number that changes whenever any remembered path status changes."""
    return _path_status_generation[0]


# WARNING: owner 2026-11-24: callables told whenever a path is queued for a re-check, so the channel-ready thread is woken for it instead of looking on a timer; each must return at once (they are called with the path cache lock held).
PATH_REFRESH_LISTENERS = []


def _queue_path_refresh(p):
    """Queues one path for a re-check on a background thread and tells PATH_REFRESH_LISTENERS."""
    _path_refresh_queue[p] = True
    for _listener in list(PATH_REFRESH_LISTENERS):
        try:
            _listener()
        except Exception as _swallowed_error:
            _log_swallowed("_queue_path_refresh: a listener", _swallowed_error)


def _screen_thread_first_look(p, now_ms):
    """The screen thread's first look at a path it holds no status for: a drive that answers within the first-look time gives the true answer; any other gives PATH_UNKNOWN and the check is queued for a background thread."""
    root = _drive_root_of(p) or ""
    if (str(p).startswith("\\\\") or now_ms < _screen_thread_slow_roots.get(root, 0)
            or not _is_drive_responsive(p)):
        with _path_exists_cache_lock:
            _queue_path_refresh(p)
        return PATH_UNKNOWN
    event = _path_checkers.submit([p])[p]
    if event is not None and event.wait(_SCREEN_THREAD_FIRST_LOOK_MS / 1000.0):
        return _held_path_status(p)
    _screen_thread_slow_roots[root] = now_ms + _SCREEN_THREAD_SLOW_DRIVE_HOLD_MS
    with _path_exists_cache_lock:
        _queue_path_refresh(p)
    return PATH_UNKNOWN


def _path_status(p):
    """Tri-state existence check: PATH_PRESENT / PATH_MISSING / PATH_UNKNOWN; on the screen thread a status held past its time is used and its re-check is queued for a background thread."""
    if not p:
        return PATH_MISSING
    now_ms = _now_ms()
    # WARNING: a held status is read without the cache lock (one dict read, whole under Python's own lock); the lock is taken only when a sweep is due. The screen thread waited for this lock behind the scans on a 4-core PC.
    if ((now_ms - _last_path_exists_cache_sweep_ms) >= _PATH_EXISTS_CACHE_SWEEP_INTERVAL_MS
            or _path_sweep_due_by_size()):
        with _path_exists_cache_lock:
            _maybe_sweep_path_exists_cache(now_ms)
    cached = _path_exists_cache.get(p)
    if cached is not None:
        _cached_status, _cached_at = cached
        if now_ms - _cached_at < _path_status_ttl_ms(_cached_status):
            return _cached_status
        if _time_critical():
            # WARNING: the screen thread never waits on a drive for a path it has a status for (owner 2026-11-02, N1: 13.8 s freezes); the re-check runs on the channel-ready thread.
            with _path_exists_cache_lock:
                _queue_path_refresh(p)
            return _cached_status
        if getattr(_path_status_thread, "stale_ok", False) and now_ms - _cached_at < _PATH_STALE_KEEP_MS:
            # WARNING: owner 2026-11-14 (CRT log: the guide build took 18 to 160 s and held the guide lock for 90 s): the guide's background build reads a status held past its time, as the screen thread does, and the re-check runs on the channel-ready thread; a build that probes every file of every channel on the share one after another takes minutes on a slow link.
            with _path_exists_cache_lock:
                _queue_path_refresh(p)
            return _cached_status
    if cached is None and getattr(_path_status_thread, "stale_ok", False):
        # WARNING: owner 2026-11-15 (kids PC log: the guide build held its lock for over 60 s checking one file after another over the share): the guide's background build does not wait on the drive for a path it holds no status for; the path reads as unknown (present) and its check is queued for the channel-ready thread, as on the screen thread.
        with _path_exists_cache_lock:
            _queue_path_refresh(p)
        return PATH_UNKNOWN

    if _time_critical():
        # WARNING: the screen thread never waits long on a drive for a path it holds no status for (owner logs 2026-11-10 18:07, a 24 s freeze on one probe after another; 2026-11-11 08:31, 7.6 s on a share); it waits the first-look time (none for a network path), and a path whose drive did not answer in time reads as unknown (present) while the check finishes on a background thread, and that drive's first looks are skipped for a while.
        return _screen_thread_first_look(p, now_ms)

    status = _check_path_status_now(p)
    _store_path_status(p, status, now_ms)
    return status


def run_queued_path_refreshes(limit=None):
    """Re-checks the paths the screen thread used past their time (oldest first, at most `limit`); returns how many were checked. For a background thread only."""
    with _path_exists_cache_lock:
        paths = list(_path_refresh_queue)[:limit] if limit else list(_path_refresh_queue)
        for p in paths:
            _path_refresh_queue.pop(p, None)
    for p, status in _check_path_statuses_now(paths).items():
        _store_path_status(p, status, _now_ms())
    return len(paths)


def _check_path_statuses_now(paths, timeout_ms=_PATH_EXISTS_PROBE_TIMEOUT_MS):
    """{path: status} for many paths at once: all are handed to their drives' checker threads together, so each folder is listed once, and the whole batch waits at most timeout_ms; a drive that did not answer counts one slow check and its paths read PATH_UNKNOWN. For a background thread only."""
    out = {}
    live = []
    for p in paths:
        if _is_drive_responsive(p):
            live.append(p)
        else:
            out[p] = PATH_UNKNOWN
    events = _path_checkers.submit(live)
    deadline = time.monotonic() + timeout_ms / 1000.0
    slow_roots = set()
    for p in live:
        if events[p] is not None and events[p].wait(max(0.0, deadline - time.monotonic())):
            out[p] = _held_path_status(p)
            continue
        root = _drive_root_of(p)
        if root not in slow_roots:
            slow_roots.add(root)
            _slow_path_check(p, timeout_ms)
        out[p] = PATH_UNKNOWN
    return out


def warm_path_statuses(paths, limit=None):
    """Checks the given paths that have no status held yet, at most `limit` of them; returns how many were checked. For a background thread only."""
    todo = []
    taken = set()
    for p in paths:
        if limit is not None and len(todo) >= limit:
            break
        if not p or p in taken:
            continue
        with _path_exists_cache_lock:
            held = p in _path_exists_cache
        if not held:
            taken.add(p)
            todo.append(p)
    for p, status in _check_path_statuses_now(todo).items():
        _store_path_status(p, status, _now_ms())
    return len(todo)


def note_paths_present(paths):
    """Records paths just seen in a folder listing as present, so nothing has to check them again soon."""
    now_ms = _now_ms()
    for p in paths:
        if p:
            _store_path_status(p, PATH_PRESENT, now_ms)


def _cached_path_exists(p):
    """Boolean view of _path_status(): PRESENT and UNKNOWN read True, only a confirmed MISSING reads False."""
    return _path_status(p) != PATH_MISSING


# ============================================================================
# SECTION: Drive health monitoring
# ============================================================================


_drive_health = {}
_drive_health_lock = threading.Lock()
_watched_drive_roots = set()

_media_shutting_down = threading.Event()


def request_media_shutdown():
    """Stop media.py's background loops (the drive health monitor); call once from the quit handler."""
    _media_shutting_down.set()


# WARNING: the fallback number must match DRIVE_FAILED_AFTER_MS in performance_governor.py; it is used only when that module fails to import.
_DRIVE_FAILED_AFTER_MS = _perf_governor.DRIVE_FAILED_AFTER_MS if _perf_governor is not None else 7000

# WARNING: the fallback numbers below must match DRIVE_CHECK_TIMEOUT_MS, DRIVE_RECHECK_INTERVAL_MS, DRIVE_UNRESPONSIVE_RECHECK_MS in performance_governor.py; they are used only when that module fails to import.
_DRIVE_CHECK_TIMEOUT_MS = _perf_governor.DRIVE_CHECK_TIMEOUT_MS if _perf_governor is not None else 2500
_DRIVE_RECHECK_INTERVAL_MS = _perf_governor.DRIVE_RECHECK_INTERVAL_MS if _perf_governor is not None else 4000
_DRIVE_UNRESPONSIVE_RECHECK_MS = _perf_governor.DRIVE_UNRESPONSIVE_RECHECK_MS if _perf_governor is not None else 3000


def _drive_root_of(path):
    if not path:
        return None
    if sys.platform == "win32":
        drive, _ = os.path.splitdrive(str(path))
        return (drive + "\\") if drive else None
    return "/"


def _purge_stale_negative_cache_for_root(root):
    """After a drive answers again: drops the cached "not found" verdicts of its paths so the next look-up checks them, and queues the "unknown" ones for the background re-check a few at a time instead of dropping them."""
    # WARNING: owner 2026-11-15: dropping every one made the screen, the guide and the channel changes all look at the recovering share at once
    with _path_exists_cache_lock:
        missing = []
        unknown = []
        for p, v in _path_exists_cache.items():
            if isinstance(v, tuple) and v[0] in (PATH_MISSING, PATH_UNKNOWN) and _drive_root_of(p) == root:
                (missing if v[0] == PATH_MISSING else unknown).append(p)
        for p in missing:
            _path_exists_cache.pop(p, None)
        for p in unknown:
            _queue_path_refresh(p)
    if missing or unknown:
        log.info(
            "[DRIVE HEALTH] %s is responsive again -- cleared %d stale 'not found' cache entries "
            "so playback re-verifies them immediately, and queued %d 'unknown' ones to be re-checked in the background "
            "a few at a time instead of all at once", root, len(missing), len(unknown),
        )


def _drive_probe_worker(root):
    try:
        # WARNING: owner 2026-11-28 (plan step B4): a share is probed at the address it is opened under now, so a name that stopped resolving does not keep it marked dead after the switch to the address.
        ok = _server_answers(root) if _on_server_share(root) else os.path.exists(long_form(root))
    except Exception as _swallowed_error:
        _log_swallowed("_drive_probe_worker: ok = os.path.exists(root)", _swallowed_error)
        ok = False
    now_ms = _now_ms()
    with _drive_health_lock:
        _previous = _drive_health.get(root, {})
        _was_responsive = _previous.get("responsive", True)
        _since = None if ok else (_previous.get("unresponsive_since") or now_ms)
        _drive_health[root] = {"responsive": ok, "checked_at": now_ms, "checking_since": None, "unresponsive_since": _since}
    if ok and not _was_responsive:
        log.info("[DRIVE HEALTH] %s recovered", root)
        _purge_stale_negative_cache_for_root(root)
        for _listener in list(DRIVE_RECOVERED_LISTENERS):
            try:
                _listener(root)
            except Exception as _listener_error:
                _log_swallowed("_drive_probe_worker: a drive-recovered listener", _listener_error)


_drive_probers = {}
_drive_probers_lock = threading.Lock()
# WARNING: listener(drive root) is told when a drive that did not answer answers again, on that drive's checker thread; it must return at once.
DRIVE_RECOVERED_LISTENERS = []


def _wake_drive_prober(root):
    """Asks the drive's one long-lived health thread for a check now (it is made the first time); a drive whose last check has not come back is never asked again until it does, because the monitor waits on checking_since."""
    # WARNING: owner 2026-11-18 (audit A2): each health check used to start a new thread, one every DRIVE_RECHECK_INTERVAL_MS for every drive.
    with _drive_probers_lock:
        wake = _drive_probers.get(root)
        if wake is None:
            wake = _drive_probers[root] = threading.Event()
            job_manager.thread('_drive_probe_worker-%s' % root, _drive_prober_loop, args=(root, wake), lane="drive", loop=True).start()
    wake.set()


def _drive_prober_loop(root, wake):
    while not _media_shutting_down.is_set():
        wake.wait()
        wake.clear()
        if _media_shutting_down.is_set():
            return
        _drive_probe_worker(root)


# ============================================================================
# SECTION: Windows-only: the drive letters Windows lists
# ============================================================================
# WARNING: owner 2026-11-21 (R28): Windows-only code. The Linux version asks whether the drive's mount point is mounted.


def _drive_letter_listed(root):
    """False only for a drive letter of this PC that Windows no longer lists (the drive was unplugged); True for a share, a letter Windows lists, and off Windows. It reads Windows' own list and never touches the drive."""
    text = str(root or "")
    if sys.platform != "win32" or text.startswith("\\\\") or len(text) < 2 or text[1] != ":":
        return True
    try:
        return bool(ctypes.windll.kernel32.GetLogicalDrives() & (1 << (ord(text[0].upper()) - ord("A"))))
    except Exception as _swallowed_error:
        _log_swallowed("_drive_letter_listed: GetLogicalDrives", _swallowed_error)
        return True


def drive_checks_in_flight():
    """How many drives have a health check that has not come back yet."""
    with _drive_health_lock:
        return sum(1 for entry in _drive_health.values() if entry.get("checking_since") is not None)


def _drive_health_monitor_loop():
    while True:
        if _media_shutting_down.is_set():
            return
        try:
            now_ms = _now_ms()
            with _drive_health_lock:
                roots = list(_watched_drive_roots)
            for root in roots:
                with _drive_health_lock:
                    entry = _drive_health.get(root)
                if entry is None:
                    with _drive_health_lock:
                        _drive_health[root] = {"responsive": True, "checked_at": now_ms, "checking_since": now_ms}
                    _wake_drive_prober(root)
                    continue
                checking_since = entry.get("checking_since")
                if checking_since is not None:
                    if now_ms - checking_since > _DRIVE_CHECK_TIMEOUT_MS and entry.get("responsive", True):
                        with _drive_health_lock:
                            if _drive_health.get(root, {}).get("checking_since") == checking_since:
                                _drive_health[root]["responsive"] = False
                                _drive_health[root]["unresponsive_since"] = now_ms
                                _warn_once_per_while(
                                    "[DRIVE HEALTH] %s marked unresponsive -- an existence check took over %dms and never returned. "
                                    "Path checks on this drive assume the file is present until it recovers; a genuinely missing "
                                    "file is still caught when it fails to play.",
                                    root, _DRIVE_CHECK_TIMEOUT_MS,
                                )
                    continue
                # WARNING: owner 2026-11-29: "when it becomes active again or plugged back in it will tell the computer its there. it dont need to check constantly for a missing drive"; an unplugged drive is not touched until Windows lists its letter again, then it is checked at once.
                if not entry.get("responsive", True) and not _drive_letter_listed(root):
                    continue
                interval = _DRIVE_UNRESPONSIVE_RECHECK_MS if not entry.get("responsive", True) else _DRIVE_RECHECK_INTERVAL_MS
                if now_ms - entry.get("checked_at", 0) >= interval:
                    with _drive_health_lock:
                        _drive_health[root]["checking_since"] = now_ms
                    _wake_drive_prober(root)
        except Exception as e:
            _media_warning(
                "drive_health_monitor",
                "_drive_health_monitor_loop: iteration failed: %s",
                e,
            )
        if _media_shutting_down.wait(_wait_s("WAIT_MEDIA_DRIVE_HEALTH_MONITOR_LOOP_WAIT", 0.5)):
            return


def _is_drive_responsive(path):
    root = _drive_root_of(path)
    if root is None:
        return True
    with _drive_health_lock:
        _watched_drive_roots.add(root)
        entry = _drive_health.get(root)
    return True if entry is None else entry.get("responsive", True)


def _unresponsive_drive_roots():
    with _drive_health_lock:
        return sorted(r for r, e in _drive_health.items() if not e.get("responsive", True))


def forget_share_state(host):
    """Drops what this PC remembered about the shared folders of one server computer (drive health, path checks); True when anything was dropped."""
    prefix = ("\\\\" + str(host or "").strip().lower()).rstrip("\\")
    if len(prefix) <= 2:
        return False
    dropped = 0
    with _drive_health_lock:
        for root in [r for r in _drive_health if str(r).lower().startswith(prefix)]:
            _drive_health.pop(root, None)
            dropped += 1
    with _path_exists_cache_lock:
        for path in [k for k in _path_exists_cache if str(k).lower().startswith(prefix)]:
            _path_exists_cache.pop(path, None)
            dropped += 1
    return dropped > 0


def _failed_drive_roots():
    """The unresponsive drives that have stayed unresponsive for at least _DRIVE_FAILED_AFTER_MS; a drive that is only waking up is not in this list."""
    now_ms = _now_ms()
    with _drive_health_lock:
        return sorted(r for r, e in _drive_health.items()
                      if not e.get("responsive", True) and now_ms - (e.get("unresponsive_since") or now_ms) >= _DRIVE_FAILED_AFTER_MS)


# ============================================================================
# SECTION: Folder listing cache, read-ahead and drive hold (ROM/DVD lists and the file explorer)
# ============================================================================

_listing_gov = _perf_governor


def _listing_value(name, fallback):
    """Returns a Folder listing cache value from the governor table, or the fallback when the governor is missing."""
    return getattr(_listing_gov, name, fallback) if _listing_gov is not None else fallback


# WARNING: the fallback numbers must match the LISTING_* rows in performance_governor.py; they are used only when that module fails to import.
import collections as _listing_collections

_listing_cache = _listing_collections.OrderedDict()
_listing_cache_lock = threading.Lock()
_listing_read_ahead_lock = threading.Lock()
_listing_read_ahead_running = False
_listing_drive_hold = {}
_listing_drive_hold_lock = threading.Lock()
_listing_drive_retest_running = False
_listing_dvd_content = {}


def _listing_key(kind, path):
    return (str(kind), os.path.normcase(os.path.normpath(str(path))))


def listing_cache_get(kind, path):
    """Returns (items, age_seconds) for a cached folder listing, or None when the folder has not been listed before."""
    if not path:
        return None
    key = _listing_key(kind, path)
    with _listing_cache_lock:
        entry = _listing_cache.get(key)
        if entry is None:
            return None
        _listing_cache.move_to_end(key)
        return list(entry[0]), time.monotonic() - entry[1]


def listing_cache_put(kind, path, items):
    """Stores a successful folder listing; the oldest listings are dropped past the governor's limit."""
    if not path or items is None:
        return
    key = _listing_key(kind, path)
    with _listing_cache_lock:
        _listing_cache[key] = (list(items), time.monotonic())
        _listing_cache.move_to_end(key)
        limit = int(_listing_value("LISTING_CACHE_MAX_FOLDERS", 400))
        while len(_listing_cache) > limit:
            _listing_cache.popitem(last=False)


def listing_cache_invalidate(path=None):
    """Forgets the cached listings of one folder (and its parent), or every listing when no path is given."""
    with _listing_cache_lock:
        if not path:
            _listing_cache.clear()
            _listing_dvd_content.clear()
            return
        target = os.path.normcase(os.path.normpath(str(path)))
        parent = os.path.normcase(os.path.dirname(os.path.normpath(str(path))))
        for key in [k for k in _listing_cache if k[1] in (target, parent)]:
            _listing_cache.pop(key, None)
        for key in [k for k in _listing_dvd_content if k[1] == target]:
            _listing_dvd_content.pop(key, None)


def listing_dvd_has_content_get(path, kind=""):
    """Returns True or False when a recent "folder has something in it" answer is remembered for kind (the DVD or the CD player), else None."""
    # WARNING: owner 2026-12-10 ("the dvd player picker and music picker page only pick up video files and ignore locations without any"): the answer is kept per player, so a folder of songs is never shown in the DVD player because the CD player found something in it.
    with _listing_cache_lock:
        entry = _listing_dvd_content.get((str(kind), os.path.normcase(os.path.normpath(str(path)))))
    if entry is None or time.monotonic() - entry[1] > float(_listing_value("LISTING_DVD_HAS_CONTENT_SECONDS", 30.0)):
        return None
    return entry[0]


def listing_dvd_has_content_put(path, value, kind=""):
    """Remembers a "folder has something in it" answer for the DVD or the CD list (kind)."""
    with _listing_cache_lock:
        _listing_dvd_content[(str(kind), os.path.normcase(os.path.normpath(str(path))))] = (bool(value), time.monotonic())


def _is_optical_drive_path(path):
    """True when the path is on a CD/DVD drive; read-ahead never touches those so a disc is never spun up."""
    if sys.platform != "win32":
        return False
    root = _drive_root_of(path)
    if not root or _on_server_share(root):
        return False
    try:
        return ctypes.windll.kernel32.GetDriveTypeW(root) == 5
    except Exception as _swallowed_error:
        _log_swallowed("_is_optical_drive_path: GetDriveTypeW", _swallowed_error)
        return False


def listing_read_ahead(kind, paths, lister):
    """Lists each folder of paths in one low-priority background thread and caches the result; skips CD/DVD drives, unresponsive drives and folders already cached fresh; returns True when a thread started."""
    global _listing_read_ahead_running
    wanted = []
    fresh = float(_listing_value("LISTING_CACHE_FRESH_SECONDS", 30.0))
    for p in paths or []:
        if not p or _is_optical_drive_path(p) or not _is_drive_responsive(p) or is_drive_held(p):
            continue
        hit = listing_cache_get(kind, p)
        if hit is not None and hit[1] < fresh:
            continue
        wanted.append(p)
    if not wanted:
        return False
    with _listing_read_ahead_lock:
        if _listing_read_ahead_running:
            return False
        _listing_read_ahead_running = True

    def _run():
        global _listing_read_ahead_running
        try:
            for p in wanted:
                if _media_shutting_down.is_set():
                    return
                try:
                    items, status = lister(p)
                except Exception as e:
                    _media_warning("listing_read_ahead", "listing_read_ahead: listing %r failed: %s", p, e)
                    continue
                if status == "ok":
                    listing_cache_put(kind, p, items)
        finally:
            with _listing_read_ahead_lock:
                _listing_read_ahead_running = False

    threading.Thread(target=_run, daemon=True, name="listing-read-ahead").start()
    return True


def listing_read_ahead_subfolders(kind, items, lister):
    """Reads ahead the first sub-folders (the governor's count) of a just-listed folder."""
    limit = int(_listing_value("LISTING_READ_AHEAD_FOLDERS", 12))
    dirs = [it.get("path") for it in (items or []) if isinstance(it, dict) and it.get("type") == "dir" and it.get("path")]
    return listing_read_ahead(kind, dirs[:limit], lister)


def hold_drive(path):
    """Hides a drive from the lists after it failed to answer; a background retest shows it again once it works."""
    root = _drive_root_of(path)
    if not root:
        return
    global _listing_drive_retest_running
    with _listing_drive_hold_lock:
        _listing_drive_hold[root] = time.monotonic()
        if _listing_drive_retest_running:
            return
        _listing_drive_retest_running = True
    job_manager.thread("listing-drive-retest", _listing_drive_retest_loop, lane="drive", loop=True).start()


def is_drive_held(path):
    """True while the path's drive is hidden after a push-out."""
    root = _drive_root_of(path)
    with _listing_drive_hold_lock:
        return bool(root) and root in _listing_drive_hold


def held_drive_roots():
    """Returns the drive roots currently hidden after a push-out."""
    with _listing_drive_hold_lock:
        return sorted(_listing_drive_hold)


def release_drive_hold(root):
    """Shows a held drive again."""
    with _listing_drive_hold_lock:
        _listing_drive_hold.pop(root, None)


def _listing_drive_retest_loop():
    global _listing_drive_retest_running
    try:
        while not _media_shutting_down.is_set():
            with _listing_drive_hold_lock:
                roots = list(_listing_drive_hold)
                if not roots:
                    _listing_drive_retest_running = False
                    return
            for root in roots:
                ok = False
                if not _drive_letter_listed(root):
                    # WARNING: owner 2026-11-29: an unplugged drive is not touched until Windows lists its letter again.
                    continue
                try:
                    # WARNING: owner 2026-11-28 (plan step B4): the drive is tested through its checker thread with the probe's time limit, never by a direct look that can hang on a share that stopped answering.
                    ok = _bounded_os_path_exists(root) == PATH_PRESENT
                except Exception as e:
                    _media_warning("listing_drive_retest", "_listing_drive_retest_loop: testing %r failed: %s", root, e)
                if ok and _is_drive_responsive(root):
                    release_drive_hold(root)
                    log.info("[LISTING] %s answers again -- shown in the lists", root)
            if _media_shutting_down.wait(float(_listing_value("LISTING_DRIVE_RETEST_SECONDS", 5.0))):
                break
    finally:
        with _listing_drive_hold_lock:
            _listing_drive_retest_running = False


import collections


# ============================================================================
# SECTION: Drive latency tracking
# ============================================================================


_drive_op_latency = {}
_drive_op_latency_lock = threading.Lock()
# WARNING: the fallback numbers below must match DRIVE_LATENCY_SAMPLE_WINDOW, DRIVE_LATENCY_FIXED_OVERHEAD_MS, DRIVE_LATENCY_DEGRADED_MS_PER_AUDIO_SEC, DRIVE_LATENCY_MIN_SAMPLES, DRIVE_LATENCY_SAMPLE_MAX_AGE_MS in performance_governor.py; they are used only when that module fails to import.
_DRIVE_LATENCY_SAMPLE_WINDOW = _perf_governor.DRIVE_LATENCY_SAMPLE_WINDOW if _perf_governor is not None else 6
_DRIVE_LATENCY_FIXED_OVERHEAD_MS = _perf_governor.DRIVE_LATENCY_FIXED_OVERHEAD_MS if _perf_governor is not None else 2000
_DRIVE_LATENCY_DEGRADED_MS_PER_AUDIO_SEC = _perf_governor.DRIVE_LATENCY_DEGRADED_MS_PER_AUDIO_SEC if _perf_governor is not None else 150.0
_DRIVE_LATENCY_MIN_SAMPLES = _perf_governor.DRIVE_LATENCY_MIN_SAMPLES if _perf_governor is not None else 3
_DRIVE_LATENCY_SAMPLE_MAX_AGE_MS = _perf_governor.DRIVE_LATENCY_SAMPLE_MAX_AGE_MS if _perf_governor is not None else 120_000


def _record_drive_op_latency(path, elapsed_ms, audio_sec=None):
    """Record a real disk operation's wall time in the per-drive rolling latency tracker."""
    root = _drive_root_of(path)
    if root is None:
        return
    try:
        audio_sec = float(audio_sec) if audio_sec is not None else 0.0
    except (TypeError, ValueError) as _swallowed_error:
        _log_swallowed("_record_drive_op_latency: audio_sec = float(audio_sec) if audio_sec is not None else 0.0", _swallowed_error)
        audio_sec = 0.0
    if audio_sec <= 0.0:
        return
    per_audio_sec_ms = max(0.0, elapsed_ms - _DRIVE_LATENCY_FIXED_OVERHEAD_MS) / audio_sec
    now_ms = _now_ms()
    with _drive_op_latency_lock:
        dq = _drive_op_latency.setdefault(root, collections.deque(maxlen=_DRIVE_LATENCY_SAMPLE_WINDOW))
        dq.append((now_ms, per_audio_sec_ms))


def _is_drive_degraded(path):
    """True if this drive is not responding, or its recent real reads are slow enough that background work should back off."""
    root = _drive_root_of(path)
    if root is None:
        return False
    with _drive_health_lock:
        _health = _drive_health.get(root)
    if _health is not None and not _health.get("responsive", True):
        return True
    with _drive_op_latency_lock:
        dq = _drive_op_latency.get(root)
        if not dq:
            return False
        # WARNING: samples need an age limit; without one a degraded flag locks itself on because skipped drives add no new samples.
        _cutoff = _now_ms() - _DRIVE_LATENCY_SAMPLE_MAX_AGE_MS
        samples = [ms for t, ms in dq if t >= _cutoff]
        if len(samples) < _DRIVE_LATENCY_MIN_SAMPLES:
            return False
    return (sum(samples) / len(samples)) >= _DRIVE_LATENCY_DEGRADED_MS_PER_AUDIO_SEC


def _drive_latency_summary(path):
    """Human-readable snippet for a log line, or None if there's not enough data yet to say anything."""
    root = _drive_root_of(path)
    if root is None:
        return None
    with _drive_health_lock:
        _health = _drive_health.get(root)
    if _health is not None and not _health.get("responsive", True):
        return f"{root} is not responding"
    with _drive_op_latency_lock:
        dq = _drive_op_latency.get(root)
        if not dq:
            return None
        _cutoff = _now_ms() - _DRIVE_LATENCY_SAMPLE_MAX_AGE_MS
        samples = [ms for t, ms in dq if t >= _cutoff]
        if not samples:
            return f"{root} no recent reads"
    return (f"{root} avg {sum(samples) / len(samples):.1f}ms of ffmpeg time per audio second "
            f"over last {len(samples)} recent reads (degraded at >= "
            f"{_DRIVE_LATENCY_DEGRADED_MS_PER_AUDIO_SEC:.0f})")


# ============================================================================
# SECTION: File-level recovery probe
# ============================================================================


_file_probe_state = {}
_file_probe_lock = threading.Lock()
# WARNING: the fallback numbers below must match FILE_PROBE_RECHECK_MS, FILE_PROBE_TIMEOUT_MS, FILE_PROBE_READ_BYTES in performance_governor.py; they are used only when that module fails to import.
_FILE_PROBE_RECHECK_MS = _perf_governor.FILE_PROBE_RECHECK_MS if _perf_governor is not None else 5000
_FILE_PROBE_TIMEOUT_MS = _perf_governor.FILE_PROBE_TIMEOUT_MS if _perf_governor is not None else 3000
_FILE_PROBE_READ_BYTES = _perf_governor.FILE_PROBE_READ_BYTES if _perf_governor is not None else 65536


# WARNING: the result of a file-level probe whose file is gone while its folder still answers; it is neither a read that worked (True) nor a drive that does not answer (False).
FILE_PROBE_GONE = "file_gone"


def _file_probe_worker(root, path):
    ok = False
    try:
        if _on_server_share(path):
            # WARNING: owner 2026-11-30 (send_logs108, "Invalid argument" on the dead share path): a server's file is read over HTTP; a file the server answers it does not have is gone, not a dead server.
            relay = _http_relay()
            try:
                if relay is not None:
                    relay.hold_for_tune()
                handle = relay._open_http(path)
            except OSError as _http_error:
                if relay is not None and not relay.http_down(path):
                    raise FileNotFoundError(str(_http_error))
                raise
            try:
                handle.read(_FILE_PROBE_READ_BYTES)
            finally:
                handle.close()
        else:
            with open(path, "rb") as f:
                f.read(_FILE_PROBE_READ_BYTES)
        ok = True
    except FileNotFoundError as _gone_error:
        # WARNING: owner 2026-11-15: a file that is gone from a folder that still answers is a missing file, not a dead drive; it is reported as FILE_PROBE_GONE so the drive is not held waiting for a file that will never come back (one missing show re-read every few seconds wrote 3,700 warnings).
        ok = FILE_PROBE_GONE if (_server_answers(path) if _on_server_share(path) else os.path.isdir(os.path.dirname(path))) else False
        if ok is False:
            _log_swallowed("_file_probe_worker: with open(path, 'rb') as f:", _gone_error)
    except Exception as _swallowed_error:
        _log_swallowed("_file_probe_worker: with open(path, 'rb') as f:", _swallowed_error)
        ok = False
    now_ms = _now_ms()
    with _file_probe_lock:
        entry = _file_probe_state.get(root)
        if entry is not None and entry.get("path") == path and entry.get("checking_since") is not None:
            _was_ok = entry.get("last_result")
            _file_probe_state[root] = {
                "last_result": ok, "checked_at": now_ms, "checking_since": None, "path": path,
            }
            if ok is FILE_PROBE_GONE:
                _warn_once_per_while(
                    "[DRIVE HEALTH] %s answers, but %s is gone from it; the drive is fine and "
                    "the file is handled as a missing file", root, path,
                )
            elif ok and _was_ok is not True:
                log.info(
                    "[DRIVE HEALTH] file-level probe confirmed %s is actually "
                    "readable again -- real read of %s succeeded", root, path,
                )
            elif not ok:
                _warn_once_per_while(
                    "[DRIVE HEALTH] file-level probe: real read of %s still "
                    "fails -- %s not confirmed recovered yet", path, root,
                )


def probe_file_level_recovery(root, candidate_path):
    """Return the latest result of a real open+read of `candidate_path`: True (succeeded recently), False (failed or timed out), FILE_PROBE_GONE (the file is gone but its folder answers), or None (no recent result)."""
    if root is None or not candidate_path:
        return None
    now_ms = _now_ms()
    with _file_probe_lock:
        entry = _file_probe_state.get(root)
        if entry is not None and entry.get("path") != candidate_path:
            entry = None
        checking_since = entry.get("checking_since") if entry else None
        if checking_since is not None:
            if now_ms - checking_since > _FILE_PROBE_TIMEOUT_MS:
                _file_probe_state[root] = {
                    "last_result": False, "checked_at": now_ms,
                    "checking_since": None, "path": candidate_path,
                }
                return False
            return entry.get("last_result")
        due = entry is None or (now_ms - entry.get("checked_at", 0) >= _FILE_PROBE_RECHECK_MS)
        if due:
            _prior_result = entry.get("last_result") if entry else None
            _file_probe_state[root] = {
                "last_result": _prior_result,
                "checked_at": entry.get("checked_at", 0) if entry else 0,
                "checking_since": now_ms,
                "path": candidate_path,
            }
            threading.Thread(target=_file_probe_worker, args=(root, candidate_path), daemon=True, name="FileProbeWorker").start()
            return _prior_result
        return entry.get("last_result")


# ============================================================================
# SECTION: Optical disc sources
# ============================================================================


DRIVE_CDROM = 5

_disc_info_cache = {}
_disc_info_lock  = threading.Lock()
# WARNING: the fallback number below must match DISC_INFO_RECHECK_MS in performance_governor.py; it is used only when that module fails to import.
_DISC_INFO_RECHECK_MS = _perf_governor.DISC_INFO_RECHECK_MS if _perf_governor is not None else 4000
# WARNING: the fallback numbers below must match DISC_READING_SHOW_MS and DISC_LOOK_MAX_ENTRIES in performance_governor.py; they are used only when that module fails to import.
_DISC_READING_SHOW_MS = getattr(_perf_governor, "DISC_READING_SHOW_MS", 400) if _perf_governor is not None else 400
_DISC_LOOK_MAX_ENTRIES = getattr(_perf_governor, "DISC_LOOK_MAX_ENTRIES", 2000) if _perf_governor is not None else 2000


DRIVE_REMOTE = 4


def _win_drive_type_raw(drive_root):
    if sys.platform != "win32":
        return None
    # WARNING: owner 2026-11-30 (send_logs111: the screen thread waited 15.2 s inside GetDriveTypeW on a server's share with no sign-in): a server's share is a network drive, said without asking Windows about it.
    if _on_server_share(drive_root):
        return DRIVE_REMOTE
    try:
        return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive_root))
    except Exception as _swallowed_error:
        _log_swallowed("_win_drive_type_raw: return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p", _swallowed_error)
        return None


def is_optical_drive_root(path):
    if sys.platform != "win32" or not path:
        return False
    p = str(path)
    if not (len(p) == 3 and p[1] == ":" and p[2] in ("\\", "/")):
        return False
    return _win_drive_type_raw(p[0] + ":\\") == DRIVE_CDROM


def _get_volume_label_raw(drive_root):
    if sys.platform != "win32" or _on_server_share(drive_root):
        return None
    try:
        vol_buf = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(drive_root), vol_buf, ctypes.sizeof(vol_buf),
            None, None, None, None, 0,
        )
        if not ok:
            return None
        label = vol_buf.value.strip()
        return label or None
    except Exception as _swallowed_error:
        _log_swallowed("_get_volume_label_raw: vol_buf = ctypes.create_unicode_buffer(261)", _swallowed_error)
        return None


# WARNING: owner 2026-12-11: "why is the dvd player registering a ps2 game as a video": a PS2 (or PS1, or any data) disc image is an .iso like a video DVD's. The DVD player lists an .iso only when it holds a video DVD (its VIDEO_TS folder); a game's has SYSTEM.CNF instead.
# WARNING: 2048 bytes: the ISO 9660 sector size, a fixed fact of the disc format
ISO_SECTOR = 0x800
ISO_LOOK_BYTES = 8 * 1024 * 1024
_iso_kinds = {}
_iso_kinds_lock = threading.Lock()


def _iso_root_names(fh):
    """The names in an ISO 9660 image's top folder (upper case, ;1 left off), or None when it is not ISO 9660."""
    fh.seek(16 * ISO_SECTOR)
    pvd = fh.read(ISO_SECTOR)
    if len(pvd) < 190 or pvd[1:6] != b"CD001":
        return None
    root = pvd[156:190]
    lba, size = int.from_bytes(root[2:6], "little"), int.from_bytes(root[10:14], "little")
    fh.seek(lba * ISO_SECTOR)
    data = fh.read(min(size, 64 * ISO_SECTOR))
    names, at = set(), 0
    while at < len(data):
        length = data[at]
        if length == 0:
            at = (at // ISO_SECTOR + 1) * ISO_SECTOR
            continue
        name_len = data[at + 32] if at + 32 < len(data) else 0
        name = data[at + 33:at + 33 + name_len].decode("ascii", "replace").upper().split(";")[0]
        if name and name not in ("\x00", "\x01"):
            names.add(name)
        at += length
    return names


def iso_holds_video_dvd(path):
    """True when the .iso holds a video DVD (a VIDEO_TS folder), False when it surely does not (a game's SYSTEM.CNF, or an ISO 9660 top folder with no VIDEO_TS), None when it could not be read (it is then listed: the player tries it). Answers are kept for the file's size and time."""
    try:
        st = os.stat(path)
    except OSError as stat_error:
        _log_swallowed("iso_holds_video_dvd: reading the size of %s" % path, stat_error)
        return None
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, int(st.st_mtime))
    with _iso_kinds_lock:
        if key in _iso_kinds:
            return _iso_kinds[key]
    answer = None
    try:
        with open(path, "rb") as fh:
            names = _iso_root_names(fh)
            if names is not None:
                answer = "VIDEO_TS" in names
                if not answer and "SYSTEM.CNF" in names:
                    log.info("[DVD LIST] %s is a game disc (SYSTEM.CNF), not a video DVD: left off the DVD player's list", os.path.basename(path))
            else:
                fh.seek(0)
                head = fh.read(ISO_LOOK_BYTES)
                if b"VIDEO_TS" in head:
                    answer = True
                elif b"SYSTEM.CNF" in head:
                    answer = False
                    log.info("[DVD LIST] %s is a game disc (SYSTEM.CNF), not a video DVD: left off the DVD player's list", os.path.basename(path))
    except OSError as read_error:
        log.info("[DVD LIST] %s could not be read to tell a video DVD from a game; it stays on the list: %s", os.path.basename(path), read_error)
        return None
    with _iso_kinds_lock:
        _iso_kinds[key] = answer
    return answer


def dvd_player_plays(path):
    """True for a file the DVD player plays: any video, or an .iso that is not surely something else (iso_holds_video_dvd)."""
    if os.path.splitext(str(path))[1].lower() != ".iso":
        return True
    return iso_holds_video_dvd(path) is not False


def _has_video_ts_raw(drive_root):
    if _on_server_share(drive_root):
        return False
    try:
        return os.path.isdir(os.path.join(drive_root, "VIDEO_TS"))
    except Exception as _swallowed_error:
        _log_swallowed("_has_video_ts_raw: return os.path.isdir(os.path.join(drive_root, 'VIDEO_TS'))", _swallowed_error)
        return False


def _disc_files_raw(drive_root, exts_video, exts_music, limit):
    """(holds a video file, holds a music file) on a data disc, from a look through at most `limit` of its entries (its folders too)."""
    video = music = False
    looked, waiting = 0, [drive_root]
    while waiting and looked < limit and not (video and music):
        folder = waiting.pop(0)
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    looked += 1
                    if looked > limit:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            waiting.append(entry.path)
                            continue
                    except OSError:
                        # WARNING: the normal end for one entry the disc would not describe: it is passed over and the look goes on.
                        continue
                    ext = os.path.splitext(entry.name)[1].lower()
                    video = video or ext in exts_video
                    music = music or ext in exts_music
        except OSError as _disc_list_error:
            log.debug("[DISC] %s: %s could not be listed: %s", drive_root, folder, _disc_list_error)
    return video, music


def _disc_info_probe_worker(drive_root):
    _t0 = _now_ms()
    label        = _get_volume_label_raw(drive_root)
    has_video_ts = _has_video_ts_raw(drive_root)
    # WARNING: owner 2026-12-09 (the CD player): an audio CD shows its songs to Windows as Track01.cda and on; read here, off the screen thread, like the DVD check.
    has_audio = False
    if not has_video_ts:
        try:
            has_audio = any(name.lower().endswith(".cda") for name in os.listdir(drive_root))
        except OSError as _cd_read_error:
            log.debug("[CD] %s: no audio CD read: %s", drive_root, _cd_read_error)
    # WARNING: owner 2026-12-11 ("i would pop in a dvd and it would show up as a drive letter in the dvd channel 03 video picker. no it does not"): a burned data disc of videos or music has no VIDEO_TS folder and no CD tracks; it is a disc to play from all the same.
    has_video_files = has_music_files = False
    if not has_video_ts and not has_audio:
        try:
            import cd_audio as _disc_cd_audio
            _music_exts = set(_disc_cd_audio.AUDIO_EXTS)
        except Exception as _cd_exts_error:
            log.debug("[DISC] the music file types could not be read: %s", _cd_exts_error)
            _music_exts = set()
        has_video_files, has_music_files = _disc_files_raw(drive_root, set(VIDEO_DISPLAY_EXTS) | {".iso", ".vob"}, _music_exts, int(_DISC_LOOK_MAX_ENTRIES))
    cd_name = ""
    if has_audio:
        # WARNING: owner 2026-12-09: a CD with no label of its own is listed by the album the Media Organizer looked up for its disc.
        try:
            import cd_audio
            cd_name = cd_audio.disc_entry(resolve_main_dir(), drive_root).get("name", "")
        except Exception as _cd_name_error:
            log.debug("[CD] %s: no looked-up name: %s", drive_root, _cd_name_error)
    what = ("a video DVD" if has_video_ts else "an audio CD" if has_audio else "a data disc of videos" if has_video_files
            else "a data disc of music" if has_music_files else "a disc with nothing the players play" if label is not None else "no disc")
    with _disc_info_lock:
        was = _disc_info_cache.get(drive_root) or {}
        _disc_info_cache[drive_root] = {
            "label": label, "has_video_ts": has_video_ts, "has_audio": has_audio, "cd_name": cd_name,
            "has_video_files": has_video_files, "has_music_files": has_music_files,
            "checked_at": _now_ms(), "checking": False, "what": what,
        }
    if was.get("what") != what:
        log.info("[DISC] %s: %s%s (read in %d ms)", drive_root, what, (" named %s" % label) if label else "", _now_ms() - _t0)


def get_disc_info(drive_root):
    now = _now_ms()
    need_probe = False
    with _disc_info_lock:
        entry = _disc_info_cache.get(drive_root)
        if entry is None:
            entry = {"label": None, "has_video_ts": False, "has_audio": False, "checked_at": 0, "checking": True, "check_started": now}
            _disc_info_cache[drive_root] = entry
            need_probe = True
        elif not entry.get("checking") and now - entry.get("checked_at", 0) >= _DISC_INFO_RECHECK_MS:
            entry["checking"] = True
            entry["check_started"] = now
            need_probe = True
        result = dict(entry)
    # WARNING: owner 2026-12-11 (send_logs9: Windows took over 12 s to name a disc being spun up): an empty drive answers at once, so a read that has run DISC_READING_SHOW_MS or more is a disc going in; the players list its drive meanwhile.
    result["reading"] = bool(result.get("checking") and now - result.get("check_started", now) >= _DISC_READING_SHOW_MS)
    if need_probe:
        threading.Thread(target=_disc_info_probe_worker, args=(drive_root,), daemon=True, name="DiscInfoProbeWorker").start()
    return result


_dvd_backup_folder_seen = {}


def dvd_backup_folder_root(path):
    """The folder dvdnav opens for a DVD backup folder (one holding a VIDEO_TS folder, or VIDEO_TS.IFO itself: the VIDEO_TS folder or a folder of the disc's files), or None; kept per path, so a row drawn every frame looks once."""
    key = str(path or "").rstrip("\\/")
    if not key or os.path.splitext(key)[1].lower() in VIDEO_DISPLAY_EXTS | AUDIO_DISPLAY_EXTS | {".iso", ".vob", ".ifo", ".bup"}:
        return None
    if key in _dvd_backup_folder_seen:
        return _dvd_backup_folder_seen[key]
    root = None
    try:
        if os.path.isdir(key):
            names = {name.upper(): name for name in os.listdir(key)}
            if "VIDEO_TS" in names and os.path.isdir(os.path.join(key, names["VIDEO_TS"])):
                root = key
            elif "VIDEO_TS.IFO" in names:
                root = os.path.dirname(key) if os.path.basename(key).upper() == "VIDEO_TS" else key
    except OSError as _backup_folder_error:
        log.info("[DISC] could not tell whether %s is a DVD backup folder, it opens as a folder: %s", key, _backup_folder_error)
        root = None
    if len(_dvd_backup_folder_seen) > 4096:
        _dvd_backup_folder_seen.clear()
    _dvd_backup_folder_seen[key] = root
    return root


def is_dvd_disc_source(path):
    if not path:
        return False
    if os.path.splitext(str(path))[1].lower() == ".iso":
        return True
    if is_optical_drive_root(path):
        drive_root = str(path)[0] + ":\\"
        return bool(get_disc_info(drive_root).get("has_video_ts"))
    parent_name = os.path.basename(os.path.dirname(str(path).rstrip("\\/"))).upper()
    if parent_name == "VIDEO_TS":
        return True
    return dvd_backup_folder_root(path) is not None


def dvd_disc_mrl(path):
    if os.path.splitext(str(path))[1].lower() == ".iso":
        return "dvdnav:///" + os.path.abspath(path).replace("\\", "/")
    parent_dir = os.path.dirname(str(path).rstrip("\\/"))
    if os.path.basename(parent_dir).upper() == "VIDEO_TS":
        disc_root = os.path.dirname(parent_dir) or parent_dir
        drive_letter = disc_root.rstrip("\\/")
        if len(drive_letter) == 2 and drive_letter[1] == ":":
            return "dvd:///" + drive_letter + "\\"
        return "dvdnav:///" + os.path.abspath(disc_root).replace("\\", "/")
    drive_letter = str(path).rstrip("\\/")
    if len(drive_letter) == 2 and drive_letter[1] == ":":
        return "dvd:///" + drive_letter + "\\"
    backup_root = dvd_backup_folder_root(path)
    if backup_root:
        return "dvdnav:///" + os.path.abspath(backup_root).replace("\\", "/")
    return "dvdnav://" + drive_letter

# ============================================================================
# SECTION: In-flight guard & probe slots
# ============================================================================
class _InFlightGuard:
    """Prevents duplicate concurrent work on the same key(s). try_claim() is all-or-nothing."""
    def __init__(self):
        self._keys = set()
        self._lock = threading.Lock()

    def try_claim(self, *keys):
        with self._lock:
            if any(k in self._keys for k in keys):
                return False
            self._keys.update(keys)
            return True

    def release(self, *keys):
        with self._lock:
            self._keys.difference_update(keys)


_loudness_inflight = _InFlightGuard()
_duration_inflight = _InFlightGuard()
_dims_inflight = _InFlightGuard()

try:
    _cpu_n = os.cpu_count() or 4
except Exception as _swallowed_error:
    _log_swallowed("module: _cpu_n = os.cpu_count() or 4", _swallowed_error)
    _cpu_n = 4
_DURATION_POOL_SIZE = max(2, min(6, _cpu_n - 1))
_duration_pool = []
_duration_pool_lock = threading.Lock()
_duration_pool_rr = 0

def _get_duration_probe_slot():
    global _duration_pool, _duration_pool_rr
    if not _duration_pool:
        with _duration_pool_lock:
            if not _duration_pool:
                import vlc
                _duration_pool = [[vlc.Instance("--no-xlib", "--quiet"),
                                   threading.Lock()]
                                  for _ in range(_DURATION_POOL_SIZE)]
    with _duration_pool_lock:
        slot = _duration_pool[_duration_pool_rr % len(_duration_pool)]
        _duration_pool_rr += 1
    return slot


# ============================================================================
# SECTION: Track ordering & show grouping
# ============================================================================


def _natural_ep_key(item):
    p = item.get("path", item.get("file", "")) if isinstance(item, dict) else str(item)
    name = os.path.splitext(os.path.basename(p))[0].lower()
    if re.search(r"(?:^|[ ._()\[\]-])pilot(?:$|[ ._()\[\]-])", name):
        return (-1, 0, 0, name)
    _tag = movie_tag_parts(name)
    if _tag:
        return (0, _tag[0] if _tag[0] is not None else SEASON_MOVIE_NUMBER_BASE, episode_order_value(movie_tag_number(_tag[1], _tag[2])), name)
    m = re.search(r's(\d+)[\s._-]*[ex][\s._-]*(\d+)', name)
    if m: return (0, int(m.group(1)), episode_order_value(int(m.group(2))), name)
    m = re.search(r'season[\s._-]*(\d+).*?episode[\s._-]*(\d+)', name)
    if m: return (0, int(m.group(1)), episode_order_value(int(m.group(2))), name)
    m = re.search(r'ep(?:isode)?\W*(\d+)', name)
    if m: return (0, 0, episode_order_value(int(m.group(1))), name)
    parts = re.split(r'(\d+)', name)
    norm = tuple((0, int(x)) if x.isdigit() else (1, x) for x in parts)
    return (1, norm)


def build_ordered_tracks(items, sched_mode="natural", seed=0, show_order=None, after_show=None):
    """The tracks of items in airing order: a marathon airs each series whole, the series in the order saved (show_order) or, with none saved, in the seed's shuffle; a series not in the saved order goes in at a seeded random place after after_show (after the first series when after_show is not in the order). Other modes group by folder in episode order."""
    tracks = []
    for a in items:
        p = a.get("path", a.get("file", "")) if isinstance(a, dict) else str(a)
        if p and _cached_path_exists(p):
            d = a.get("duration", 1800) if isinstance(a, dict) else 1800
            d = d if d and d > 0 else 1800
            tracks.append({"path": p, "duration": d})
    if not tracks:
        return []

    if sched_mode == "marathon":
        show_names, show_episodes = group_shows_flexible(tracks)
        import random as _random
        if show_order:
            _known = set(show_names)
            order = [sn for sn in show_order if sn in _known]
            # WARNING: owner 2026-12-02 ("if you add more media, it needs to find its place not just be stacked at the end"): a series added to a marathon goes in at a seeded random place among the series still to come after the one airing, never at the end and never as a new shuffle of the whole order.
            _joiners = sorted(sn for sn in show_names if sn not in set(order))
            _join_rng = _random.Random("%s:joiners" % seed)
            _join_rng.shuffle(_joiners)
            _first_free = order.index(after_show) + 1 if after_show in order else min(1, len(order))
            for _joiner in _joiners:
                order.insert(_join_rng.randint(min(_first_free, len(order)), len(order)), _joiner)
            return [ep for sn in order for ep in show_episodes[sn]]
        rng = _random.Random(seed)
        rng.shuffle(show_names)
        return [ep for sn in show_names for ep in show_episodes[sn]]

    import collections as _col
    dm = _col.defaultdict(list)
    for t in tracks:
        dm[os.path.dirname(t["path"])].append(t)
    for k in dm:
        dm[k].sort(key=_natural_ep_key)

    groups = [dm[k] for k in sorted(dm.keys())]
    if sched_mode == "random_slots":
        import random as _random
        rng = _random.Random(seed)
        rng.shuffle(groups)
    return [t for g in groups for t in g]


def marathon_series_by_path(tracks):
    """{path: series name} of a marathon's tracks, grouped the way build_ordered_tracks groups them."""
    if not tracks:
        return {}
    _names, _episodes = group_shows_flexible([{"path": t.get("path", ""), "duration": t.get("duration", 1800)} for t in tracks if isinstance(t, dict)])
    return {ep.get("path"): sn for sn, eps in _episodes.items() for ep in eps}


def marathon_show_order(tracks):
    """The series of a marathon's tracks in the order they air (each series once, where its first episode is)."""
    series_of = marathon_series_by_path(tracks)
    order = []
    for t in tracks or ():
        sn = series_of.get(t.get("path") if isinstance(t, dict) else None)
        if sn is not None and sn not in order:
            order.append(sn)
    return order


def _flex_path_parts(path):
    parts = [p for p in re.split(r"[\\/]+", str(path)) if p and p not in (".", "..")]
    # WARNING: strip the drive letter here or a file under a generic wrapper folder gets titled "C:" and the filename fallback never runs.
    if parts and re.fullmatch(r"[A-Za-z]:", parts[0]):
        parts = parts[1:]
    return parts


# WARNING: the fallback number below must match SEASON_MOVIE_NUMBER_BASE in performance_governor.py; it is used only when that module fails to import.
SEASON_MOVIE_NUMBER_BASE = int(getattr(_perf_governor, "SEASON_MOVIE_NUMBER_BASE", 1000)) if _perf_governor is not None else 1000
# WARNING: owner 2026-12-03: a movie's tag says where it belongs: S04M02 is season 4's second movie (after the season), S01E11M01 the first movie after season 1 episode 11, and a bare M01 / M02 ties films named differently in one folder together in that order (after the series, or after the season its Season folder names). The bare form needs two or three digits so a stray "m4" in a title is not read as one.
_SEASON_MOVIE_RE = r"\bs(\d+)[\s._-]*(?:e\d+[\s._-]*)?m(\d+)\b|(?:^|[^a-z0-9])m\d{2,3}(?:$|[^a-z0-9])"


def movie_tag_parts(text):
    """(season or None, the episode it airs after or 0 for the season's end, movie number) a name's movie tag carries, or None: S04M02 -> (4, 0, 2), S01E11M01 -> (1, 11, 1), M02 -> (None, 0, 2)."""
    return name_reader.movie_tag(text)


def movie_tag_number(after_episode, movie):
    """The number a tagged movie is kept under: SEASON_MOVIE_NUMBER_BASE x (episode it follows + 1) + its movie number, unique per tag and never an episode's."""
    return SEASON_MOVIE_NUMBER_BASE * (int(after_episode or 0) + 1) + int(movie)


def episode_order_value(number):
    """Where an entry's number airs in its season: an episode by its number, a tagged movie right after the episode it follows (several in movie-number order), a movie with no episode after every episode of the season."""
    number = int(number or 0)
    if number < SEASON_MOVIE_NUMBER_BASE:
        return number * 2 * SEASON_MOVIE_NUMBER_BASE
    after, movie = number // SEASON_MOVIE_NUMBER_BASE - 1, number % SEASON_MOVIE_NUMBER_BASE
    if after <= 0:
        after = SEASON_MOVIE_NUMBER_BASE * SEASON_MOVIE_NUMBER_BASE
    return after * 2 * SEASON_MOVIE_NUMBER_BASE + SEASON_MOVIE_NUMBER_BASE + movie


def is_season_movie(track):
    """True when a file's name carries a movie tag (S04M02, S01E11M01 or M01)."""
    path = track.get("path", track.get("file", "")) if isinstance(track, dict) else str(track)
    return movie_tag_parts(os.path.splitext(os.path.basename(str(path)))[0]) is not None


def season_movie_tag(season, number):
    """The tag a season and number read as: "S04M02" for a season's movie, "S01E11M01" for a movie after an episode, "M02" for a movie of no season, "S04E02" for an episode."""
    season, number = int(season or 0), int(number or 0)
    if number >= SEASON_MOVIE_NUMBER_BASE:
        after, movie = number // SEASON_MOVIE_NUMBER_BASE - 1, number % SEASON_MOVIE_NUMBER_BASE
        return name_reader.movie_tag_text(None if season >= SEASON_MOVIE_NUMBER_BASE else season, after, movie)
    return "S%02dE%02d" % (season, number)


def _flex_episode_marker(text):
    """(season, number) a file name says (name_reader.read): a show's movie is kept under movie_tag_number, an episode with no season reads season 0; None for an extra (S01X01) or no marker."""
    # WARNING: owner 2026-12-03: "S04M02 is the second movie for season 4", "if its S01E11M01 ... it would play after season one episode 11"; owner 2026-12-27: the name is read by name_reader, the Media Organizer's reader too, so an extra (S01X01) is never episode 1.
    said = name_reader.read(text)
    if said["kind"] == "seriesmovie":
        return said["season"], movie_tag_number(said["after"], said["movie"])
    if said["kind"] == "episode":
        return said["season"], said["episode"]
    if said["kind"] == "episode_number":
        return 0, said["episode"]
    return None


def _flex_clean_series_title(name):
    s = _strip_leading_index(str(name)).strip()
    s = re.sub(r"(?i)[\s._\-(]+seasons?[\s._-]*\d+(?:[\s._-]*to[\s._-]*\d+)?\b.*$", "", s)
    s = re.sub(r"(?i)[\s._\-(]+s\d{1,2}(?:[\s._-]*-[\s._-]*s?\d{1,2})?\b.*$", "", s)
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -_.()")
    return s


def _flex_is_generic_folder(name):
    return _normalize_show_key(name) in {
        "tv", "television", "shows", "series", "media", "videos", "video",
        "collections", "collection", "new folder", "complete series",
        "complete tv series", "adventure", "comedy", "drama", "cartoons",
        "cartoon", "anime", "documentaries", "documentary",
    }


def _flex_is_non_episode_track(track):
    """Exclude obvious extras while preserving normal and aired pilots."""
    path = track.get("path", track.get("file", "")) if isinstance(track, dict) else str(track)
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    # WARNING: owner 2026-12-27: an extra's tag (S01X01, S07E17X01) is an extra here as it is in the Media Organizer (name_reader.read).
    return name_reader.read(stem)["kind"] == "extra" or bool(re.search(
        r"(?i)(?:^|[ ._()\[\]-])(?:unaired[ ._-]*pilot|unaired|bonus|extras?|featurette|trailer|sample)(?:$|[ ._()\[\]-])",
        stem,
    ))


_FLEX_EPISODE_SPLIT = r"(?i)\bs\d+[\s._-]*e\d+[\s._-]*m\d+\b|(?:^|(?<=[^a-z0-9]))m\d{2,3}(?:$|(?=[^a-z0-9]))|\bs\d+[\s._-]*[em]\d+\b|\b\d{1,2}[\s._-]*x[\s._-]*\d+\b|\bseason[\s._-]*\d+|\b(?:episode|ep|part|chapter)[\s._-]*\d+\b"
_FLEX_SEASON_MARKER = r"(?i)\bs\d+[\s._-]*e\d+[\s._-]*m\d+\b|\bs\d+[\s._-]*[exm][\s._-]*\d+\b|\b\d{1,2}[\s._-]*x[\s._-]*\d{1,3}\b|\bseason[\s._-]*\d+.*?\bepisode[\s._-]*\d+\b"


def _flex_own_show_name(filename_stem):
    """The show name a file name carries before its episode marker; empty when it carries none, as in "Episode 4", and for a tagged movie (S04M02, S01E11M01, M01), which belongs to the show of its folder."""
    # WARNING: owner 2026-12-03: "movies that are named completely different but belong together. in same folder but tagged M01 and M02. so it dont get confused like its just two things in a folder bc they dont share a name"; a tagged movie's own words never name a show of their own.
    if movie_tag_parts(filename_stem) is not None:
        return ""
    own = _flex_clean_series_title(re.split(_FLEX_EPISODE_SPLIT, str(filename_stem), maxsplit=1)[0])
    if not own or not re.search(r"[A-Za-z]", own) or _flex_is_generic_folder(own):
        return ""
    return own


# WARNING: owner log 2026-11-20: reading every file name of a folder again for each file (and every known file for each season-less one) made one pass over 2,300 files take 25 s instead of 0.06 s and froze the menu, the channels and the guide; each file name is read once, and each folder's names are counted once per change of that folder.
_flex_name_cache = {}
_folder_tally_cache = {}
_show_home_cache = {"generation": None, "homes": {}}


def _flex_name_facts(path):
    """(show key, show name, season) a file's own name carries, worked out once per path; ("", "", None) when the name carries no show name."""
    held = _flex_name_cache.get(path)
    if held is None:
        stem = os.path.splitext(os.path.basename(str(path)))[0]
        own = _flex_own_show_name(stem)
        if own:
            marker = _flex_episode_marker(stem) if re.search(_FLEX_SEASON_MARKER, stem) else None
            held = (_normalize_show_key(own), own, marker[0] if marker else None)
        else:
            held = ("", "", None)
        if len(_flex_name_cache) >= _GUESS_CLASS_MEMO_MAX:
            _flex_name_cache.clear()
        _flex_name_cache[path] = held
    return held


def _folder_name_tally(folder):
    """({show key: [files, show name, Counter of seasons]}, number of known files) for one folder, counted again only when the folder's known files changed."""
    version = _folder_version.get(folder, 0)
    held = _folder_tally_cache.get(folder)
    if held is not None and held[0] == version:
        return held[1], held[2]
    with _path_exists_cache_lock:
        members = list(_path_folder_index.get(folder, ()))
    tally = {}
    for member in members:
        key, own, season = _flex_name_facts(member)
        if key:
            entry = tally.setdefault(key, [0, own, collections.Counter()])
            entry[0] += 1
            entry[2][season] += 1
    if len(_folder_tally_cache) >= _GUESS_CLASS_MEMO_MAX:
        _folder_tally_cache.clear()
    _folder_tally_cache[folder] = (version, tally, len(members))
    return tally, len(members)


def _flex_sibling_show_name(path):
    """(show name, season) every other known file in the same folder shares (all but at most two of them, and at least two); the season is None unless they all carry the same one; ("", None) when they do not agree."""
    path = str(path)
    folder = os.path.dirname(path)
    tally, known = _folder_name_tally(folder)
    counted = path in _path_folder_index.get(folder, ())
    mine = _flex_name_facts(path) if counted else ("", "", None)
    siblings = known - (1 if counted else 0)
    best = None
    for key, (count, name, seasons) in tally.items():
        count -= 1 if key == mine[0] else 0
        if count > 0 and (best is None or count > best[0]):
            best = (count, name, key, seasons)
    if best is None:
        return "", None
    count, name, key, seasons = best
    if count < 2 or count < siblings - 2:
        return "", None
    left = {season for season, many in seasons.items() if many - (1 if key == mine[0] and season == mine[2] else 0) > 0}
    return name, (next(iter(left)) if len(left) == 1 else None)


def _flex_show_home_folder(show_key):
    """The folder holding the most known files whose own name carries this show, normalized as a lowercase path with forward slashes; empty when no known file carries it."""
    cache = _show_home_cache
    generation = _folder_files_generation[0]
    if cache["generation"] != generation:
        with _path_exists_cache_lock:
            folders = [(folder, list(paths)) for folder, paths in _path_folder_index.items()]
        counts = {}
        for folder, paths in folders:
            for known in paths:
                key = _flex_name_facts(known)[0]
                if key:
                    per = counts.setdefault(key, {})
                    per[folder] = per.get(folder, 0) + 1
        cache["homes"] = {key: str(max(per.items(), key=lambda kv: kv[1])[0]).replace("\\", "/").lower() for key, per in counts.items()}
        cache["generation"] = generation
    return cache["homes"].get(show_key, "")


def _flex_series_and_season(track):
    path = track.get("path", track.get("file", "")) if isinstance(track, dict) else str(track)
    parts = _flex_path_parts(path)
    if not parts:
        return "", None, None
    filename = parts[-1]
    folders = parts[:-1]
    filename_stem = filename.rsplit(".", 1)[0]
    marker = _flex_episode_marker(filename_stem)
    # WARNING: owner 2026-11-18: a name such as "Episode 4" carries an episode number but no season, so its season comes from its folders (or stays unknown), never season 0.
    season_number = marker[0] if marker and re.search(_FLEX_SEASON_MARKER, filename_stem) else None
    # WARNING: owner 2026-11-18: a file whose name carries no show name of its own (such as "Episode 4") belongs to the show its folder holds: first the name the other files of the folder share, then the folder's own name.
    shared_name, shared_season = ("", None) if _flex_own_show_name(filename_stem) else _flex_sibling_show_name(path)

    title = None
    for idx in range(len(folders) - 1, -1, -1):
        folder = folders[idx]
        bare = _bare_season_number(folder)
        suffix = _season_folder_base(folder)
        if suffix:
            title = suffix[0]
            season_number = season_number if season_number is not None else suffix[2]
            break
        if bare is not None:
            season_number = season_number if season_number is not None else bare
            if idx > 0:
                title = folders[idx - 1]
            break

    if not title:
        for folder in reversed(folders):
            cleaned = _flex_clean_series_title(folder)
            if cleaned and not _flex_is_generic_folder(cleaned):
                title = cleaned
                break
        # WARNING: owner 2026-11-15: a folder that holds many shows (such as "Family Series") must never name an episode; when the file name carries its own show name and the folder shares none of it, the file name wins and the folder is used only when the file name has no show name.
        if title and marker:
            _own = _flex_own_show_name(filename_stem)
            if _own:
                _own_key = _normalize_show_key(_own)
                _folder_key = _normalize_show_key(title)
                if _own_key and _folder_key and _own_key not in _folder_key and _folder_key not in _own_key:
                    title = _own

    if shared_name:
        title = shared_name
        season_number = season_number if season_number is not None else shared_season

    if (not title or _flex_is_generic_folder(title)) and marker:
        before = re.split(r"(?i)\bs\d+[\s._-]*[em]\d+\b|\b\d{1,2}[\s._-]*x[\s._-]*\d+\b",
                           filename_stem, maxsplit=1)[0]
        cleaned = _flex_clean_series_title(before)
        if not cleaned and re.search(r"[A-Za-z]", re.sub(
                r"(?i)\bs\d+[\s._-]*[em]\d+\b|\b\d{1,2}[\s._-]*x[\s._-]*\d+\b", " ", filename_stem)):
            cleaned = clean_video_display_title(filename)
        if cleaned:
            title = cleaned

    title = _flex_clean_series_title(title or os.path.splitext(filename)[0])
    if season_number is None and marker and marker[1] >= SEASON_MOVIE_NUMBER_BASE:
        # WARNING: a bare M01 outside any Season folder airs after the whole series.
        season_number = SEASON_MOVIE_NUMBER_BASE
    return title, season_number, marker[1] if marker else None


def _flex_episode_sort_key(item):
    """Sort key for one grouped episode: season first, then episode order."""
    # WARNING: every key must have the same shape at every position, or a show with an S01E00 file next to S01E01 raises TypeError when it is sorted.
    nk = _natural_ep_key(item)
    if item["_episode_number"] == 0:
        return (item["_season_number"], nk)
    path = item.get("path", item.get("file", ""))
    name = os.path.splitext(os.path.basename(str(path)))[0].lower()
    return (item["_season_number"], (0, episode_order_value(item["_episode_number"]), 0, name))


# WARNING: the fallback number below must match SHOW_NAME_MEMO_MAX in performance_governor.py; it is used only when that module fails to import.
_SHOW_NAME_MEMO_MAX = _perf_governor.SHOW_NAME_MEMO_MAX if _perf_governor is not None else 60000
_show_name_memo = {}


def _flex_path_facts(path):
    """What group_shows_flexible reads from one file's path, worked out once per path: (extra, title, season, episode, show key, copy-free name key)."""
    # WARNING: owner log 2026-11-21 11:59: a lock taken twice per file held five lineup builds of 1873 files in a queue for 15 s; the memo is read and written one entry at a time, which needs no lock, and two threads working out the same path store the same facts.
    path = str(path)
    held = _show_name_memo.get(path)
    if held is not None:
        return held
    track = {"path": path}
    extra = _flex_is_non_episode_track(track)
    title, season, episode = ("", None, None) if extra else _flex_series_and_season(track)
    key = _normalize_show_key(title) if title else ""
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = re.sub(r"(?i)(?:\.ia|[\s._-]+copy(?:[\s._-]+\d+)?|\s*\(\d+\))+$", "", stem)
    facts = (extra, title, season, episode, key, _normalize_show_key(stem))
    if len(_show_name_memo) >= _SHOW_NAME_MEMO_MAX:
        _show_name_memo.clear()
    _show_name_memo[path] = facts
    return facts


def group_shows_flexible(raw_tracks):
    """Resolve arbitrary layouts into stable series/season/episode groups."""
    import collections as _col
    groups = _col.defaultdict(list)
    display_names = {}
    for track in raw_tracks:
        if not isinstance(track, dict):
            track = {"path": str(track)}
        extra, title, season, episode, key, _stem_key = _flex_path_facts(track.get("path", track.get("file", "")))
        if extra or not title or not key:
            continue
        item = dict(track)
        item["_series_key"] = key
        item["_series_title"] = title
        # WARNING: the guide must not reconstruct a show name from an episode filename.
        item["title"] = title
        item["_season_number"] = season if season is not None else 0
        item["_episode_number"] = episode if episode is not None else 0
        display_names.setdefault(key, title)
        groups[key].append(item)

    result = {}
    for key, items in groups.items():
        best = {}
        order = []
        for item in items:
            path = item.get("path", item.get("file", ""))
            identity = (key, item["_season_number"], item["_episode_number"],
                        _flex_path_facts(path)[5] if not item["_episode_number"] else "")
            if identity not in best:
                best[identity] = item
                order.append(identity)
            else:
                old = best[identity]
                old_path = str(old.get("path", ""))
                old_marked = bool(re.search(r"(?i)(\.ia\.|- copy|\(\d+\))", old_path))
                new_marked = bool(re.search(r"(?i)(\.ia\.|- copy|\(\d+\))", str(path)))
                if old_marked and not new_marked:
                    best[identity] = item
        clean = [best[k] for k in order]
        clean.sort(key=_flex_episode_sort_key)
        result[display_names[key]] = clean

    show_names = sorted(result)
    return show_names, {sn: result[sn] for sn in show_names}


# ============================================================================
# SECTION: Runtime-only channel keys
# ============================================================================

# WARNING: keys listed here exist only while the app runs; a saved copy would show a pick at the next start that nothing will ever commit.
RUNTIME_ONLY_CHANNEL_KEYS = ("_sched_mode_request", "server_locked")


def without_runtime_channel_keys(channels):
    """Removes the keys that must never be saved from every channel of a copied channels tree."""
    if isinstance(channels, dict):
        for info in channels.values():
            if isinstance(info, dict):
                for key in RUNTIME_ONLY_CHANNEL_KEYS:
                    info.pop(key, None)
    return channels


def _strip_leading_index(name):
    return re.sub(r'^\s*\d+\s*[.)\-_]\s+', '', name).strip()


def _normalize_show_key(s):
    s = re.sub(r'[._\-]+', ' ', s)
    s = re.sub(r'\s+', ' ', s)
    return s.strip().lower()


def _bare_season_number(dirname):
    name = dirname.strip()
    m = re.match(r'^seasons?[\s._-]*(\d+)(?!\s*-\s*\d)\b', name, re.IGNORECASE)
    if not m:
        m = re.match(r'^s(\d{1,2})(?:[\s._-]|$)', name, re.IGNORECASE)
    if not m:
        return None
    return int(m.group(1))


def _season_folder_base(show_name):
    m = re.match(r'^(.*?)[\s._\-(]+seasons?[\s._-]*(\d+)(?!\s*-\s*\d)\b', show_name, re.IGNORECASE)
    if not m:
        m = re.match(r'^(.*?)[\s._\-(]+s(\d{2})(?:[\s._-]|$)', show_name, re.IGNORECASE)
    if not m:
        return None
    base_raw = m.group(1).strip(' ._-(')
    if not base_raw:
        return None
    return base_raw, _normalize_show_key(base_raw), int(m.group(2))


# ============================================================================
# SECTION: Track durations, movie detection & de-duplication
# ============================================================================


# WARNING: the fallback number below must match MOVIE_LENGTH_THRESHOLD_SECONDS in performance_governor.py; it is used only when that module fails to import.
MOVIE_LENGTH_THRESHOLD_SECONDS = _perf_governor.MOVIE_LENGTH_THRESHOLD_SECONDS if _perf_governor is not None else 4800


SIX_HOUR_BLOCKS = [
    ("12-4am", 0, 4),
    ("4-8am", 4, 8),
    ("8-12pm", 8, 12),
    ("12-4pm", 12, 16),
    ("4-8pm", 16, 20),
    ("8-12am", 20, 24),
]
SIX_HOUR_BLOCK_NAMES = [b[0] for b in SIX_HOUR_BLOCKS]


# ============================================================================
# SECTION: Duration reader (schedule hub)
# ============================================================================
# WARNING: the fallback numbers must match HUB_* in performance_governor.py; they are used only when that module fails to import.
HUB_SERIES_ESTIMATE_MIN_SCANNED = _perf_governor.HUB_SERIES_ESTIMATE_MIN_SCANNED if _perf_governor is not None else 2
HUB_MOVIE_ESTIMATE_SECONDS = _perf_governor.HUB_MOVIE_ESTIMATE_SECONDS if _perf_governor is not None else 5400
# WARNING: the fallback number below must match HUB_EPISODE_ESTIMATE_SECONDS in performance_governor.py; it is used only when that module fails to import.
HUB_EPISODE_ESTIMATE_SECONDS = _perf_governor.HUB_EPISODE_ESTIMATE_SECONDS if _perf_governor is not None else 2640
# WARNING: the fallback numbers must match SEASON_GUESS_* in performance_governor.py; they are used only when that module fails to import.
SEASON_GUESS_MIN_SCANNED = _perf_governor.SEASON_GUESS_MIN_SCANNED if _perf_governor is not None else 2
SEASON_GUESS_DURATION_SPREAD_SECONDS = _perf_governor.SEASON_GUESS_DURATION_SPREAD_SECONDS if _perf_governor is not None else 90.0
SEASON_GUESS_GAIN_SPREAD_DB = _perf_governor.SEASON_GUESS_GAIN_SPREAD_DB if _perf_governor is not None else 2.0


def season_values_agree(values, spread, minimum=None):
    """The average of the scanned values of one season when there are enough of them and they sit within the spread of each other, else None: an unscanned episode may borrow the season's value only when the scanned ones agree."""
    needed = SEASON_GUESS_MIN_SCANNED if minimum is None else minimum
    values = [float(v) for v in values]
    if len(values) < max(1, needed):
        return None
    if max(values) - min(values) > spread:
        return None
    return sum(values) / len(values)

# WARNING: these two words are also what media_library.DurationHub returns; changing one without the other makes every saved length read as unknown.
DURATION_MEASURED = "measured"
DURATION_ESTIMATED = "estimated"
ESTIMATE_BASIS_SERIES_AVERAGE = "series_average"
ESTIMATE_BASIS_MOVIE_DEFAULT = "movie_default"
ESTIMATE_BASIS_SEASON_TYPICAL = "season_typical"
ESTIMATE_BASIS_SHOW_TYPICAL = "show_typical"
ESTIMATE_BASIS_EPISODE_DEFAULT = "episode_default"

_duration_hub = None


def set_duration_hub(hub):
    """Installs the schedule hub's duration reader (a media_library.DurationHub), or removes it when None."""
    global _duration_hub
    _duration_hub = hub


def get_duration_hub():
    return _duration_hub


def read_file_rows_ahead(paths):
    """Has the length and facts hubs read every listed file they do not hold yet in a few turns of the library, before a background thread asks about the files one by one; the screen thread and the playback thread read nothing ahead."""
    if _time_critical():
        return
    for hub in (_duration_hub, get_file_facts_hub()):
        if hub is not None:
            try:
                hub.read_ahead(paths)
            except Exception as _swallowed_error:
                _log_swallowed("read_file_rows_ahead: hub.read_ahead(paths)", _swallowed_error)


def read_track_duration(path, stored_duration):
    """The one place a file's length is read: returns (seconds, kind) where kind is DURATION_MEASURED (the hub, then the schedule entry's own length), DURATION_ESTIMATED (a saved estimate only) or None."""
    estimate = None
    hub = _duration_hub
    if path and hub is not None:
        try:
            seconds, kind = hub.read(path)
            if kind == DURATION_MEASURED:
                return seconds, DURATION_MEASURED
            if kind == DURATION_ESTIMATED:
                estimate = seconds
        except Exception as _swallowed_error:
            _log_swallowed("read_track_duration: hub.read(path)", _swallowed_error)
    if stored_duration and stored_duration > 0:
        return stored_duration, DURATION_MEASURED
    if estimate:
        return estimate, DURATION_ESTIMATED
    return None, None


def resolve_track_duration(path, stored_duration, default=0):
    seconds, kind = read_track_duration(path, stored_duration)
    return seconds if kind == DURATION_MEASURED else default


def track_duration_is_estimated(path, stored_duration):
    """Report whether a file's length is still unmeasured."""
    return read_track_duration(path, stored_duration)[1] != DURATION_MEASURED


_guess_class_memo = {}
_guess_class_folder_memo = {}
# WARNING: the fallback number below must match GUESS_CLASS_MEMO_MAX in performance_governor.py; it is used only when that module fails to import.
_GUESS_CLASS_MEMO_MAX = _perf_governor.GUESS_CLASS_MEMO_MAX if _perf_governor is not None else 60000


def _guess_class(path):
    """Returns (class, series key) for a file: "commercial", "movie" (in a Movies folder), "episode" (an identifiable series, with its key) or "other"; the answer depends on the path text only, so it is worked out once per path."""
    key = str(path)
    held = _guess_class_memo.get(key)
    if held is not None:
        return held
    generation = _folder_files_generation[0]
    held = _guess_class_folder_memo.get(key)
    if held is not None and held[0] == generation:
        return held[1]
    answer = _guess_class_uncached(key)
    # WARNING: a file name with no show name of its own takes the name its folder mates share, and a season-less file takes its show's folder, both of which can change as more files become known, so those answers are kept only until a file joins or leaves a folder.
    if answer[0] == "episode" and ("|f" in str(answer[1]) or not _flex_name_facts(key)[0]):
        if len(_guess_class_folder_memo) >= _GUESS_CLASS_MEMO_MAX:
            _guess_class_folder_memo.clear()
        _guess_class_folder_memo[key] = (generation, answer)
        return answer
    if len(_guess_class_memo) >= _GUESS_CLASS_MEMO_MAX:
        _guess_class_memo.clear()
    _guess_class_memo[key] = answer
    return answer


def _guess_class_uncached(path):
    normalized_path = str(path).replace("\\", "/").lower()
    if any(k in normalized_path for k in ("/commercials/", "/commercial/", "/ads/")):
        return "commercial", None
    if "/movies/" in normalized_path:
        return "movie", None
    title, _season, _episode = _flex_series_and_season({"path": path})
    if not title or _flex_is_non_episode_track({"path": path}):
        return "other", None
    # WARNING: an unscanned episode's length is the average of the scanned episodes of the same season of the same series (owner 2026-11-06, 14.5), so the season is part of the key; owner 2026-11-18: a file whose season number is in neither its name nor its folders counts its own folder as its season, so season-less files are never guessed across a whole series.
    show_key = _normalize_show_key(title)
    if _season is None:
        folder = normalized_path.rsplit("/", 1)[0]
        # WARNING: owner 2026-11-18: a season-less file sitting among another show's files (a "Doug Episode 5" in a Rugrats folder) guesses its length with its own show, in the folder where most of that show's files are.
        mates = _flex_sibling_show_name(path)[0]
        if not mates or _normalize_show_key(mates) != show_key:
            folder = _flex_show_home_folder(show_key) or folder
        return "episode", "%s|f%s" % (show_key, folder)
    return "episode", "%s|s%s" % (show_key, _season)


def _save_estimate(path, seconds, basis, replace=False):
    """Saves an estimate in the hub and returns the estimate on record; without a hub the number is used for this call only."""
    hub = _duration_hub
    if hub is None:
        return int(seconds)
    try:
        saved = hub.store_estimate(path, seconds, basis, replace=replace) if replace else hub.store_estimate(path, seconds, basis)
    except Exception as _swallowed_error:
        _log_swallowed("_save_estimate: hub.store_estimate(path, seconds, basis)", _swallowed_error)
        return int(seconds)
    return saved if saved else int(seconds)


def _episode_guess(series_key, known_by_series):
    """(seconds, basis) for an unscanned episode: the average of its season's scanned episodes when they agree; else the middle value of its season's scanned episodes; else, for a file with a season number, the middle value of its show's scanned episodes; else the standard episode length."""
    # WARNING: owner 2026-12-05 (send_logs30): "why was the unscanned ones not guessed and then scanned when they were live to get an accurate read"; Z Nation's first season (a long pilot) never had two scanned episodes within the spread, so none of its episodes had a guess and the plan went on without them. Every episode now has a guess, in this order, and is measured when it airs or when the scan reaches it.
    durations = known_by_series.get(series_key, [])
    agreed = season_values_agree(durations, SEASON_GUESS_DURATION_SPREAD_SECONDS, HUB_SERIES_ESTIMATE_MIN_SCANNED)
    if agreed is not None:
        return int(round(agreed)), ESTIMATE_BASIS_SERIES_AVERAGE
    if durations:
        return int(round(statistics.median(durations))), ESTIMATE_BASIS_SEASON_TYPICAL
    show_key, _sep, place = str(series_key).partition("|")
    # WARNING: owner 2026-11-18: a file with no season number is never guessed across a whole series; it goes from its own folder to the standard length.
    if place.startswith("s"):
        show_values = [v for key, values in known_by_series.items() if str(key).partition("|")[0] == show_key and str(key).partition("|")[2].startswith("s") for v in values]
        if show_values:
            return int(round(statistics.median(show_values))), ESTIMATE_BASIS_SHOW_TYPICAL
    return int(HUB_EPISODE_ESTIMATE_SECONDS), ESTIMATE_BASIS_EPISODE_DEFAULT


def _series_duration_guesses(items, path_exists):
    """The saved estimate for every unscanned file that may have one: an episode gets the best guess its season and show give (_episode_guess), moved as more episodes are scanned; a file in a Movies folder gets the movie estimate; a movie estimate already saved is kept as it is."""
    known_by_series = {}
    pending = []
    for item in items or []:
        p = item.get("path", item.get("file", "")) if isinstance(item, dict) else str(item)
        if not p or not path_exists(p):
            continue
        guess_class, series_key = _guess_class(p)
        stored = item.get("duration", 0) if isinstance(item, dict) else 0
        seconds, kind = read_track_duration(p, stored)
        if kind == DURATION_MEASURED:
            if guess_class == "episode":
                known_by_series.setdefault(series_key, []).append(seconds)
        elif guess_class in ("episode", "movie"):
            pending.append((p, guess_class, series_key, seconds))
    guesses = {}
    for path, guess_class, series_key, saved in pending:
        if guess_class == "movie":
            guesses[path] = saved if saved else _save_estimate(path, HUB_MOVIE_ESTIMATE_SECONDS, ESTIMATE_BASIS_MOVIE_DEFAULT)
            continue
        seconds, basis = _episode_guess(series_key, known_by_series)
        guesses[path] = _save_estimate(path, seconds, basis, replace=bool(saved))
    return guesses


_track_build_memo = {}
_track_build_memo_lock = threading.Lock()
# WARNING: the fallback number below must match TRACK_BUILD_MEMO_MAX in performance_governor.py; it is used only when that module fails to import.
_TRACK_BUILD_MEMO_MAX = _perf_governor.TRACK_BUILD_MEMO_MAX if _perf_governor is not None else 400


def _items_signature(items):
    """What a schedule list's track build reads from the list itself: each entry's path and stored length, in order."""
    out = []
    for item in items or ():
        if isinstance(item, dict):
            out.append((item.get("path", item.get("file", "")), item.get("duration", 0)))
        else:
            out.append((str(item), 0))
    return hash(tuple(out))


def _facts_generation():
    hub = _duration_hub
    return (path_status_generation(), id(hub), hub.generation() if hub is not None and hasattr(hub, "generation") else 0)


_list_signature_cache = {}


def _list_signature(items):
    """(entries signature, facts signature) of a schedule list: its paths and stored lengths, and the path status and held length of each of its paths; the facts part is worked out again only when some path or length fact has changed anywhere."""
    items_sig = _items_signature(items)
    gen = _facts_generation()
    cache_key = (id(items), len(items or ()))
    held = _list_signature_cache.get(cache_key)
    if held is not None and held[0] == gen and held[1] == items_sig:
        return items_sig, held[2]
    hub = _duration_hub
    peek = getattr(hub, "peek", None) if hub is not None else None
    facts = []
    for item in items or ():
        p = item.get("path", item.get("file", "")) if isinstance(item, dict) else str(item)
        facts.append((_path_last_status.get(p), peek(p) if peek is not None and p else None))
    facts_sig = hash((id(hub), tuple(facts)))
    if len(_list_signature_cache) > _TRACK_BUILD_MEMO_MAX:
        _list_signature_cache.clear()
    _list_signature_cache[cache_key] = (gen, items_sig, facts_sig)
    return items_sig, facts_sig


def _memo_track_build(kind, builder, items, path_exists, *flags):
    """Runs a track build once per (schedule list, its paths and stored lengths, the status and held length of each of its paths); the same inputs give the answer kept from last time. Only builds that read the real path cache are kept."""
    if path_exists is not _cached_path_exists:
        return builder()
    key = (kind, id(items), len(items or ())) + _list_signature(items) + tuple(flags)
    with _track_build_memo_lock:
        held = _track_build_memo.get(key)
    if held is not None:
        return [dict(t) for t in held]
    result = builder()
    with _track_build_memo_lock:
        if len(_track_build_memo) >= _TRACK_BUILD_MEMO_MAX:
            _track_build_memo.clear()
        _track_build_memo[key] = [dict(t) for t in result]
    return result


def track_build_is_ready(items):
    """True when the track build of this schedule list is already kept for its current paths, lengths and facts."""
    sig = (id(items), len(items or ())) + _list_signature(items)
    with _track_build_memo_lock:
        return any(k[0] == "raw" and k[1:5] == sig for k in _track_build_memo)


# WARNING: the fallback number below must match INTRO_CLIP_MAX_SECONDS in performance_governor.py; it is used only when that module fails to import.
INTRO_CLIP_MAX_SECONDS = _perf_governor.INTRO_CLIP_MAX_SECONDS if _perf_governor is not None else 120
_INTRO_CLIP_NAME = re.compile(r"(?i)(?:^|[^a-z])(?:intro|opening|theme)(?:[^a-z]|$)")


def is_intro_clip(path, duration):
    """True for a video that is only a show's intro cut out of an episode: under INTRO_CLIP_MAX_SECONDS and named intro, opening or theme; it is never scheduled."""
    # WARNING: owner 2026-11-23: "make sure short into clips in series folders is not added ... they cut them out and leave them as a video file of just the shows intro"; both tests must hold, so a real short with a plain name is kept, and music is never judged by this.
    _stem, _ext = os.path.splitext(os.path.basename(str(path or "")))
    if _ext.lower() in AUDIO_DISPLAY_EXTS:
        return False
    return 0 < float(duration or 0) < INTRO_CLIP_MAX_SECONDS and bool(_INTRO_CLIP_NAME.search(_stem))


def build_raw_tracks(items, path_exists, keep_gain=False, include_unknown=False):
    """Turns schedule entries into tracks with a resolved duration (kept per inputs, see _memo_track_build)."""
    return _memo_track_build("raw", lambda: _build_raw_tracks_uncached(items, path_exists, keep_gain, include_unknown),
                             items, path_exists, bool(keep_gain), bool(include_unknown))


def _build_raw_tracks_uncached(items, path_exists, keep_gain=False, include_unknown=False):
    """Turns schedule entries into tracks with a resolved duration; entries whose path does not exist are left out, and so is a file whose duration is not known yet unless include_unknown is set (then it is marked estimated)."""
    # WARNING: a file with an unknown duration must never be placed; it is listed by build_pending_tracks and the rotation waits for it.
    read_file_rows_ahead([item.get("path", item.get("file", "")) if isinstance(item, dict) else str(item) for item in items])
    guesses = _series_duration_guesses(items, path_exists)
    tracks = []
    for item in items:
        p = item.get("path", item.get("file", "")) if isinstance(item, dict) else str(item)
        if p and path_exists(p):
            stored = item.get("duration", 0) if isinstance(item, dict) else 0
            estimated = track_duration_is_estimated(p, stored)
            resolved_duration = resolve_track_duration(p, stored, default=0)
            if estimated and p in guesses:
                resolved_duration = guesses[p]
                estimated = False
            if estimated and not include_unknown:
                continue
            if not estimated and is_intro_clip(p, resolved_duration):
                continue
            # WARNING: owner 2026-12-13 ("yes make it exact"): a show's slot is its file's exact length; cut down to the whole second every show's slot was up to a second shorter than its file, and it ran past it.
            track = {"path": p, "duration": float(resolved_duration or 0)}
            if estimated:
                track["_duration_estimated"] = True
            if keep_gain and isinstance(item, dict) and "gain" in item:
                track["gain"] = item["gain"]
            tracks.append(track)
    return tracks


def build_pending_tracks(items, path_exists):
    """The schedule entries whose path exists but whose duration is not known yet, as tracks with a path only, in schedule order (kept per inputs, see _memo_track_build)."""
    return _memo_track_build("pending", lambda: _build_pending_tracks_uncached(items, path_exists), items, path_exists)


def _build_pending_tracks_uncached(items, path_exists):
    pending = []
    for item in items:
        p = item.get("path", item.get("file", "")) if isinstance(item, dict) else str(item)
        if p and path_exists(p) and not file_is_confirmed_bad(p):
            stored = item.get("duration", 0) if isinstance(item, dict) else 0
            if track_duration_is_estimated(p, stored):
                pending.append({"path": p})
    return pending


# ============================================================================
# SECTION: Aired-cycle ledger (guide history)
# ============================================================================
GUIDE_AIRED_LEDGER_KEY = "guide_aired_ledger"


def _ledger_record_end(rec):
    """The last second a ledger record covers, in absolute seconds."""
    tl_end = max((e.get("start_time", 0) + e.get("duration", 0) for e in rec.get("timeline") or []), default=0)
    return rec.get("start", 0) + max(rec.get("total", 0) or 0, tl_end)


def aired_ledger_upsert(playback_log, block_name, block_key, cycle_start_abs, timeline, total, now):
    """Stores one scheduler cycle's timeline in the channel's ledger, replacing the same cycle's older copy, and drops cycles that ended before the previous midnight."""
    # WARNING: the ledger only records what the scheduler already decided; nothing here may change what airs.
    if not timeline or not total or total <= 0:
        return
    ledger = playback_log.setdefault(GUIDE_AIRED_LEDGER_KEY, {})
    # WARNING: owner 2026-12-13 ("make it exact"): the cycle's start is kept to the fraction of a second, as the plan has it (a block after an overrun starts where the overrun ended); the record's name keeps the whole second.
    start = float(cycle_start_abs)
    rec_id = "%s@%d" % (block_key, int(start))
    stored = ledger.get(rec_id)
    fresh = list(timeline)
    if stored is None or stored.get("start") != start or stored.get("total") != total or stored.get("timeline") != fresh:
        ledger[rec_id] = {"block": block_name, "start": start, "total": total,
                          "timeline": copy.deepcopy(fresh)}
    floor_abs = (now.toordinal() - 1) * 86400
    for old_id in [k for k, r in ledger.items() if _ledger_record_end(r) < floor_abs]:
        ledger.pop(old_id, None)


def aired_ledger_entries(playback_log, today_ordinal):
    """The ledger's entries as (entry, start, end, block) with times in seconds from today's midnight, in start order; an entry overlapping an earlier one is dropped."""
    base = today_ordinal * 86400
    rows = []
    for rec in (playback_log.get(GUIDE_AIRED_LEDGER_KEY) or {}).values():
        for e in rec.get("timeline") or []:
            start = rec.get("start", 0) - base + e.get("start_time", 0)
            rows.append((dict(e), start, start + e.get("duration", 0), rec.get("block", "")))
    rows.sort(key=lambda r: r[1])
    out, last_end = [], None
    for row in rows:
        if last_end is not None and row[1] < last_end - 0.5:
            continue
        out.append(row)
        last_end = row[2]
    return out




def aired_entry_at(playback_log, today_ordinal, now_seconds, block_name=None):
    """The entry that the ledger says is airing at a second of today (of the named block when one is given), with the seconds into it, as (entry, seconds into it); None when the ledger holds none."""
    for entry, start, end, name in aired_ledger_entries(playback_log, today_ordinal):
        if (block_name is None or name == block_name) and start <= now_seconds < end:
            return entry, now_seconds - start
    return None




BLOCK_OVERRUN_KEY = "block_overrun_ends"
# WARNING: owner 2026-12-13 ("i would prefer more accurate readings over rounding"; "make it exact ... it should recover and adjust bc it sees its off, finish the show completely, and use our slow down speed up to get back on track"): a block that runs past its end by any amount ends where its last entry ends, to the fraction of a second, and the next block starts there; this is only the arithmetic's own noise, never a rule (it was 0.5 s, and the end was rounded up to the whole second).
OVERRUN_NOISE_S = 1e-6


def note_block_overrun(playback_log, block_key, cycle_start_abs, kept_total, cutoff_seconds):
    """Saves the exact absolute time at which the last entry of a block ends when it runs past the block end, and clears it when the cycle no longer runs past."""
    ends = playback_log.setdefault(BLOCK_OVERRUN_KEY, {})
    if cutoff_seconds is not None and kept_total is not None and kept_total > cutoff_seconds + OVERRUN_NOISE_S:
        ends[block_key] = float(cycle_start_abs) + float(kept_total)
        for old_key in sorted(ends.keys())[:-12]:
            ends.pop(old_key, None)
    else:
        ends.pop(block_key, None)


# ============================================================================
# SECTION: Guide past rebuild (missed blocks)
# ============================================================================
# WARNING: the fallback numbers must match GUIDE_REPLAY_* and CATCH_UP_* in performance_governor.py; they are used only when that module fails to import.
GUIDE_REPLAY_MAX_BLOCKS = _perf_governor.GUIDE_REPLAY_MAX_BLOCKS if _perf_governor is not None else 60
CATCH_UP_MAX_BLOCKS = _perf_governor.CATCH_UP_MAX_BLOCKS if _perf_governor is not None else 3000
CATCH_UP_MAX_CYCLES_PER_BLOCK = _perf_governor.CATCH_UP_MAX_CYCLES_PER_BLOCK if _perf_governor is not None else 1000

_GUIDE_EIGHT_HOUR_BLOCKS = (("Morning", 4, 12), ("Evening", 12, 20), ("Night", 20, 28))




def _parse_block_key(block_key):
    """(date ordinal, block name) from a saved block key, or None when there is none or it cannot be read."""
    if not block_key:
        return None
    try:
        year, yday, name = str(block_key).split("_", 2)
        started = datetime.date(int(year), 1, 1) + datetime.timedelta(days=int(yday) - 1)
        return started.toordinal(), name
    except (TypeError, ValueError, OverflowError) as _swallowed_error:
        _log_swallowed("_parse_block_key: year, yday, name = str(block_key).split('_', 2)", _swallowed_error)
        return None


def _block_layout(block_mode):
    """The (name, start hour, end hour) of every block of a day for a channel's block mode; the Night block ends past 24."""
    if block_mode == "six_block":
        return list(SIX_HOUR_BLOCKS)
    if block_mode == "full_day":
        return [("Full Day", 0, 24)]
    return list(_GUIDE_EIGHT_HOUR_BLOCKS)


def _missed_occurrences(prev_block_key, block_key, block_mode, limit):
    """The blocks that fall wholly between the end of the last built block and the start of the current one, in time order, as ((name, date ordinal, start second, end second) list, end of the last built block, start of the current block); the most recent limit of them."""
    prev, cur = _parse_block_key(prev_block_key), _parse_block_key(block_key)
    layout = _block_layout(block_mode)
    hours = {name: (start, end) for name, start, end in layout}
    if not prev or not cur or prev[1] not in hours or cur[1] not in hours:
        return [], 0, 0
    prev_end = prev[0] * 86400 + hours[prev[1]][1] * 3600
    cur_start = cur[0] * 86400 + hours[cur[1]][0] * 3600
    if cur_start <= prev_end + 0.5:
        return [], prev_end, cur_start
    first_ordinal = max(prev[0], cur[0] - (limit // len(layout)) - 2)
    occurrences = []
    for ordinal in range(first_ordinal, cur[0] + 1):
        for name, start_hour, end_hour in layout:
            start_abs, end_abs = ordinal * 86400 + start_hour * 3600, ordinal * 86400 + end_hour * 3600
            if start_abs >= prev_end - 0.5 and end_abs <= cur_start + 0.5:
                occurrences.append((name, ordinal, start_abs, end_abs))
    return (occurrences[-limit:] if limit > 0 else []), prev_end, cur_start


def carried_commercial_state(playback_log):
    """The commercial state left after the airing cycle, which the next cycle or block is built from; a save from before commercial_next_pos existed holds it in commercial_pos."""
    state = playback_log.get("commercial_next_pos")
    if isinstance(state, dict):
        return state
    return playback_log.get("commercial_pos")


def _last_block_unplayed_tail(playback_log, prev_block_key, block_key, block_mode):
    """The stretch of the last block the scheduler built that no built cycle covers yet, as (block name, date ordinal, cycle end offset, block end offset, absolute second the offsets count from) with the offsets in seconds from the block's saved anchor; None when the built cycle already reaches the block end or the current block does not follow it."""
    prev, cur = _parse_block_key(prev_block_key), _parse_block_key(block_key)
    layout_hours = {name: (start, end) for name, start, end in _block_layout(block_mode)}
    if not prev or not cur or prev[1] not in layout_hours or cur[1] not in layout_hours:
        return None
    prev_anchor = (playback_log.get("block_anchors") or {}).get(prev_block_key)
    anchor_second = layout_hours[prev[1]][0] * 3600 if not isinstance(prev_anchor, (int, float)) else prev_anchor
    end_offset = layout_hours[prev[1]][0] * 3600 + block_length_seconds(prev[1]) - anchor_second
    cycle_end = float(playback_log.get("sched_cycle_boundary") or 0) + float(playback_log.get("sched_cycle_total") or 0)
    follows = cur[0] * 86400 + layout_hours[cur[1]][0] * 3600 >= prev[0] * 86400 + layout_hours[prev[1]][1] * 3600 - 0.5
    if follows and 0 < cycle_end < end_offset:
        return (prev[1], prev[0], cycle_end, end_offset, prev[0] * 86400 + anchor_second)
    return None


def catch_up_state(channel_key, ch_info, show_pos, prev_block_key, block_key, path_exists,
                   commercial_tracks, order_seed_for, is_holiday_date=None):
    """Advances schedule positions and commercial state across blocks missed by the clock without playing missed media."""
    result = _catch_up_replay(channel_key, ch_info, show_pos, prev_block_key, block_key, path_exists,
                              commercial_tracks, order_seed_for, is_holiday_date)
    return None if result is None else result[:4]


def catch_up_overrun_end(channel_key, ch_info, show_pos, prev_block_key, block_key, path_exists,
                         commercial_tracks, order_seed_for, is_holiday_date=None):
    """The absolute whole second at which the entry still airing across the start of the current block ends, as the scheduler's own catch-up places it; None when no entry runs across that start."""
    block_mode = ch_info.get("block_mode", "full_day")
    if ch_info.get("is_visualizer", False) or ch_info.get("scheduling_mode", "random_slots") == "marathon":
        return None
    _occurrences, _prev_end, cur_start = _missed_occurrences(prev_block_key, block_key, block_mode, CATCH_UP_MAX_BLOCKS)
    result = _catch_up_replay(channel_key, ch_info, show_pos, prev_block_key, block_key, path_exists,
                              commercial_tracks, order_seed_for, is_holiday_date)
    carry_end = (ch_info.get("playback_log", {}).get(BLOCK_OVERRUN_KEY) or {}).get(prev_block_key) if result is None else result[4]
    return carry_end if carry_end is not None and carry_end > cur_start + OVERRUN_NOISE_S else None


# WARNING: the fallback number below must match CATCH_UP_REUSE_SECONDS in performance_governor.py; it is used only when that module fails to import.
_CATCH_UP_REUSE_SECONDS = _perf_governor.CATCH_UP_REUSE_SECONDS if _perf_governor is not None else 2.0
_catch_up_last = {"key": None, "at": 0.0, "result": None}
_catch_up_last_lock = threading.Lock()


def _catch_up_inputs_key(channel_key, ch_info, show_pos, prev_block_key, block_key, commercial_tracks):
    """Everything a walk across missed blocks reads, as one text; two walks with the same text give the same answer."""
    playback_log = ch_info.get("playback_log", {}) or {}
    saved = {k: playback_log.get(k) for k in ("sched_cycle_boundary", "sched_cycle_total", "commercial_next_pos", "commercial_pos", "show_order")}
    saved["anchor"] = (playback_log.get("block_anchors") or {}).get(prev_block_key)
    saved["overrun"] = (playback_log.get(BLOCK_OVERRUN_KEY) or {}).get(prev_block_key)
    settings = {k: v for k, v in ch_info.items() if k != "playback_log"}
    ads = [(c.get("path"), c.get("duration")) if isinstance(c, dict) else c for c in (commercial_tracks or [])]
    return json.dumps([channel_key, prev_block_key, block_key, show_pos, saved, settings, ads], sort_keys=True, default=str)


def _catch_up_replay(channel_key, ch_info, show_pos, prev_block_key, block_key, path_exists,
                     commercial_tracks, order_seed_for, is_holiday_date=None):
    """Simulates schedule advancement across missed blocks and returns the last scheduled entry end; a walk asked again with the same inputs within _CATCH_UP_REUSE_SECONDS gives a copy of the answer it just gave."""
    # WARNING: the same gap is asked about by the block-start overrun check and by the catch-up in one scheduler pass; walking it twice doubled the start-up wait after a long gap.
    try:
        key = _catch_up_inputs_key(channel_key, ch_info, show_pos, prev_block_key, block_key, commercial_tracks)
    except (TypeError, ValueError) as _swallowed_error:
        _log_swallowed("_catch_up_replay: the walk's inputs could not be written as text, so it is not reused", _swallowed_error)
        key = None
    now = time.monotonic()
    with _catch_up_last_lock:
        if key is not None and _catch_up_last["key"] == key and now - _catch_up_last["at"] <= _CATCH_UP_REUSE_SECONDS:
            return copy.deepcopy(_catch_up_last["result"])
    result = _catch_up_walk(channel_key, ch_info, show_pos, prev_block_key, block_key, path_exists,
                            commercial_tracks, order_seed_for, is_holiday_date)
    if key is not None:
        with _catch_up_last_lock:
            _catch_up_last.update(key=key, at=time.monotonic(), result=copy.deepcopy(result))
    return result


def _catch_up_walk(channel_key, ch_info, show_pos, prev_block_key, block_key, path_exists,
                   commercial_tracks, order_seed_for, is_holiday_date=None):
    """Simulates schedule advancement across missed blocks and returns the last scheduled entry end."""
    # WARNING: show_pos and the commercial state are deep-copied and nothing in ch_info is changed here; build_block_rotation edits nested entries such as __FAIRNESS__ in place.
    # WARNING: catch-up and guide history must use build_raw_tracks so files without a measured or saved estimate cannot shift the clock.
    # WARNING: a block's cycles are not carried across its end, and the cycle that runs past the block end counts only the entries that start before it.
    if ch_info.get("is_visualizer", False) or ch_info.get("scheduling_mode", "random_slots") == "marathon":
        return None
    block_mode = ch_info.get("block_mode", "full_day")
    occurrences, _prev_end, _cur_start = _missed_occurrences(prev_block_key, block_key, block_mode, CATCH_UP_MAX_BLOCKS)
    playback_log = ch_info.get("playback_log", {})
    finish = _last_block_unplayed_tail(playback_log, prev_block_key, block_key, block_mode)
    if not occurrences and finish is None:
        return None
    sim_pos = copy.deepcopy(show_pos or {})
    sim_commercial = copy.deepcopy(carried_commercial_state(playback_log))
    show_orders = copy.deepcopy(playback_log.get("show_order", {}))
    new_orders = {}
    broken = set(ch_info.get("broken_files", []))
    blocks = {}

    def _admitted(track):
        return track["path"] not in broken and not file_is_confirmed_bad(track["path"])

    def _run_cycles(name, ordinal, cursor, end_offset, origin_abs):
        nonlocal sim_pos, sim_commercial
        date = datetime.date.fromordinal(ordinal)
        if is_holiday_date is not None and is_holiday_date(date):
            return False, None
        if name not in blocks:
            items = ch_info.get("schedules", {}).get(name, [])
            # WARNING: owner logs 2026-12-05 (send_logs32): with no waiting files given, a show whose other episodes had no length yet wrapped back to its one measured episode, and The Walking Dead's "Days Gone Bye" filled 8 days; the waiting files hold the show at its next episode, as the live scheduler does.
            blocks[name] = ([t for t in build_raw_tracks(items, path_exists) if _admitted(t)],
                            [t for t in build_pending_tracks(items, path_exists) if _admitted(t)])
        raw_tracks, pending_tracks = blocks[name]
        if not raw_tracks:
            return False, None
        overrun_end = None
        offset = block_seed_offset(name, 0)
        day_seed = block_day_seed(date, channel_key, offset)
        order_seed = order_seed_for(offset)
        block_secs = block_length_seconds(name)
        block_end = end_offset
        for _cycle in range(CATCH_UP_MAX_CYCLES_PER_BLOCK):
            start_pos = copy.deepcopy(sim_pos)
            lineup, sim_pos, used_order = build_block_rotation(
                raw_tracks, ch_info, sim_pos, day_seed, block_secs, channel_key,
                show_orders.get(name), order_seed, pending_tracks=pending_tracks)
            if show_orders.get(name) is None and used_order is not None:
                show_orders[name] = used_order
                new_orders[name] = used_order
            if not lineup:
                break
            timeline, total, sim_commercial = build_channel_timeline(
                lineup, commercial_tracks, ch_info, day_seed,
                commercial_state=sim_commercial)
            if not timeline or total <= 0:
                break
            sim_pos, _how = cycle_positions_at_block_end(
                raw_tracks, ch_info, start_pos, day_seed, block_secs, channel_key,
                show_orders.get(name), order_seed, lineup, timeline, total,
                block_end - cursor, sim_pos, pending_tracks=pending_tracks)
            _kept_timeline, kept_total = timeline_through_block_end(timeline, total, block_end - cursor)
            if kept_total > block_end - cursor + OVERRUN_NOISE_S:
                overrun_end = float(origin_abs + cursor) + float(kept_total)
            cursor += total
            if cursor >= block_end:
                break
        return True, overrun_end

    replayed = 0
    carry_end = None if finish is not None else (playback_log.get(BLOCK_OVERRUN_KEY) or {}).get(prev_block_key)
    if finish is not None:
        _ran, carry_end = _run_cycles(finish[0], finish[1], finish[2], finish[3], finish[4])
    for name, ordinal, start_abs, end_abs in occurrences:
        begin = start_abs if carry_end is None else max(start_abs, carry_end)
        if end_abs - begin <= 0.5:
            carry_end = carry_end if carry_end is not None and carry_end > end_abs else None
            continue
        ran, ran_end = _run_cycles(name, ordinal, begin - start_abs, block_length_seconds(name), start_abs)
        if ran:
            replayed += 1
        if ran_end is not None:
            carry_end = ran_end
        elif not (carry_end is not None and carry_end > end_abs):
            carry_end = None
    return sim_pos, sim_commercial, new_orders, replayed, carry_end


def replay_missed_blocks(channel_key, ch_info, show_pos, prev_block_key, block_key, now,
                         path_exists, commercial_tracks, order_seed_for, is_holiday_date=None, max_blocks=None):
    """Rebuilds past guide entries from clock-scheduled tracks without playing missed media or inventing file durations."""
    # WARNING: show_pos and the commercial state are always deep-copied; build_block_rotation edits nested entries such as __FAIRNESS__ in place, which would move the real scheduler's counters.
    if ch_info.get("is_visualizer", False) or ch_info.get("scheduling_mode", "random_slots") == "marathon":
        return []
    limit = GUIDE_REPLAY_MAX_BLOCKS if max_blocks is None else max_blocks
    block_mode = ch_info.get("block_mode", "full_day")
    # WARNING: the blocks before the last `limit` are still stepped through, without records, so the recorded ones start from the show positions the clock reached, the same as the catch-up; skipping them shows other episodes after a gap of more than `limit` blocks.
    occurrences, prev_end, cur_start = _missed_occurrences(prev_block_key, block_key, block_mode, max(limit, CATCH_UP_MAX_BLOCKS) if limit > 0 else 0)
    silent_count = max(0, len(occurrences) - limit)
    playback_log = ch_info.get("playback_log", {})
    tail = _last_block_unplayed_tail(playback_log, prev_block_key, block_key, block_mode)
    if not occurrences and tail is None:
        return []

    sim_pos = copy.deepcopy(show_pos or {})
    sim_commercial = copy.deepcopy(carried_commercial_state(playback_log))
    show_orders = copy.deepcopy(playback_log.get("show_order", {}))
    broken = set(ch_info.get("broken_files", []))
    floor_abs = (now.toordinal() - 1) * 86400

    def _admitted(track):
        return track["path"] not in broken and not file_is_confirmed_bad(track["path"])

    tracks_by_block = {}
    records = []

    def _replay_block(name, ordinal, cursor_abs, block_span, record=True):
        nonlocal sim_pos, sim_commercial
        date = datetime.date.fromordinal(ordinal)
        if is_holiday_date is not None and is_holiday_date(date):
            return None
        if name not in tracks_by_block:
            items = ch_info.get("schedules", {}).get(name, [])
            # WARNING: owner logs 2026-12-05 (send_logs32): the files waiting for a length hold their show at its next episode here too, so the future rows and the guide never repeat the one measured episode to fill the hours.
            tracks_by_block[name] = ([t for t in build_raw_tracks(items, path_exists) if _admitted(t)],
                                     [t for t in build_pending_tracks(items, path_exists) if _admitted(t)])
        raw_tracks, pending_tracks = tracks_by_block[name]
        if not raw_tracks:
            return None
        overrun_end = None
        offset = block_seed_offset(name, 0)
        day_seed = block_day_seed(date, channel_key, offset)
        order_seed = order_seed_for(offset)
        block_secs = block_length_seconds(name)
        counted = 0.0
        for _cycle in range(64):
            start_pos = copy.deepcopy(sim_pos)
            _ledger_at(cursor_abs)
            lineup, sim_pos, used_order = build_block_rotation(
                raw_tracks, ch_info, sim_pos, day_seed, block_secs, channel_key,
                show_orders.get(name), order_seed, pending_tracks=pending_tracks)
            if show_orders.get(name) is None:
                show_orders[name] = used_order
            if not lineup:
                break
            timeline, total, sim_commercial = build_channel_timeline(
                lineup, commercial_tracks, ch_info, day_seed,
                commercial_state=sim_commercial)
            if not timeline or total <= 0:
                break
            _ledger_was = _ledger_pause()
            sim_pos, _how = cycle_positions_at_block_end(
                raw_tracks, ch_info, start_pos, day_seed, block_secs, channel_key,
                show_orders.get(name), order_seed, lineup, timeline, total,
                block_span - counted, sim_pos, pending_tracks=pending_tracks)
            _ledger_resume(_ledger_was)
            record_timeline, record_total = timeline_through_block_end(timeline, total, block_span - counted)
            if record_total > block_span - counted + OVERRUN_NOISE_S:
                overrun_end = float(cursor_abs) + float(record_total)
            if record and cursor_abs + record_total > floor_abs:
                records.append((name, "%d_%d_%s" % (date.year, date.timetuple().tm_yday, name), cursor_abs, record_timeline, record_total))
            cursor_abs += total
            counted += total
            if counted >= block_span:
                break
        return overrun_end

    carry_end = None if tail is not None else (playback_log.get(BLOCK_OVERRUN_KEY) or {}).get(prev_block_key)
    if tail is not None:
        carry_end = _replay_block(tail[0], tail[1], tail[4] + tail[2], tail[3] - tail[2])
    for index, (name, ordinal, start_abs, end_abs) in enumerate(occurrences):
        begin = start_abs if carry_end is None else max(start_abs, carry_end)
        if end_abs - begin <= 0.5:
            carry_end = carry_end if carry_end is not None and carry_end > end_abs else None
            continue
        ran_end = _replay_block(name, ordinal, begin, end_abs - begin, record=index >= silent_count)
        if ran_end is not None:
            carry_end = ran_end
        elif not (carry_end is not None and carry_end > end_abs):
            carry_end = None
    return records


def future_block_key_after(block_mode, now, hours_ahead):
    """The key of the first block that starts at or after hours_ahead hours from now, so every block that ends before it is worked out; None when the layout is empty."""
    layout = _block_layout(block_mode)
    horizon = now.toordinal() * 86400 + seconds_since_midnight_of(now) + float(hours_ahead) * 3600.0
    first_ordinal = int(horizon // 86400)
    for ordinal in range(first_ordinal, first_ordinal + 3):
        for name, start_hour, _end_hour in layout:
            if ordinal * 86400 + start_hour * 3600 >= horizon - 0.5:
                day = datetime.date.fromordinal(ordinal)
                return "%d_%d_%s" % (day.year, day.timetuple().tm_yday, name)
    return None


def block_key_containing(block_mode, now):
    """The key of the block the clock is inside, or None when it is inside none (a layout with a gap)."""
    moment = now.toordinal() * 86400 + seconds_since_midnight_of(now)
    for ordinal in (now.toordinal(), now.toordinal() - 1):
        for name, start_hour, end_hour in _block_layout(block_mode):
            if ordinal * 86400 + start_hour * 3600 <= moment < ordinal * 86400 + end_hour * 3600:
                day = datetime.date.fromordinal(ordinal)
                return "%d_%d_%s" % (day.year, day.timetuple().tm_yday, name)
    return None


def seconds_since_midnight_of(moment):
    return moment.hour * 3600 + moment.minute * 60 + moment.second + moment.microsecond / 1_000_000.0


def project_future_blocks(channel_key, ch_info, now, path_exists, commercial_tracks, order_seed_for, is_holiday_date=None, hours_ahead=48.0):
    """What the channel will air from the end of the cycle on air until hours_ahead hours from now, worked out from the prebuilt order and the saved show positions exactly as the catch-up steps through a gap, as the same (block name, key, start second, timeline, length) records replay_missed_blocks gives; the caller asks only for a channel whose block on air is the last block built, so a channel that has not caught up is left to the scheduler."""
    # WARNING: this steps forward from the positions the scheduler saved and never changes them (replay_missed_blocks works on copies); it plays nothing and invents no file lengths (R16, R18).
    playback_log = ch_info.get("playback_log", {}) or {}
    built = playback_log.get("sched_block_key")
    target = future_block_key_after(ch_info.get("block_mode", "full_day"), now, hours_ahead)
    if not built or not target:
        return []
    return replay_missed_blocks(channel_key, ch_info, playback_log.get("show_pos") or {}, built, target, now,
                                path_exists, commercial_tracks, order_seed_for, is_holiday_date,
                                max_blocks=CATCH_UP_MAX_BLOCKS)


def holiday_day_tracks(ch_info, holiday_key, path_exists):
    """The (tracks, pending tracks) a channel's holiday day is built from, or two empty lists when the channel has no usable file for that holiday."""
    entries = (ch_info.get("holiday_schedules", {}) or {}).get(holiday_key) or []
    if not entries:
        return [], []
    return build_raw_tracks(entries, path_exists), build_pending_tracks(entries, path_exists)


def active_block_overrun_end(playback_log, now_epoch):
    """The latest saved block overrun that is still airing at now, or None."""
    ends = (playback_log or {}).get(BLOCK_OVERRUN_KEY, {}) or {}
    active = [float(end) for end in ends.values() if float(end) > float(now_epoch) + OVERRUN_NOISE_S]
    return max(active) if active else None


def project_holiday_days(channel_key, ch_info, now, path_exists, commercial_tracks, order_seed_for, holiday_key_of, missed_day_seeds, hours_ahead=48.0):
    """What the channel will air on its holiday days from the end of the holiday cycle on air (or the start of the first later holiday day) until hours_ahead hours from now, as the same (block name, key, start second, timeline, length) records replay_missed_blocks gives, worked out the way the scheduler builds a holiday day: one cycle after another from the day's saved positions, each day carrying on from the one before; an empty list when today is a holiday day the scheduler has not built or has not caught up on."""
    # WARNING: this works only on copies of the channel's saved holiday state and plays nothing (R16, R18); the scheduler's own holiday branch in calculate_slotted_playback_state is the rule it follows, so a change there must be made here too.
    if ch_info.get("is_visualizer", False) or ch_info.get("scheduling_mode", "random_slots") == "marathon":
        return []
    playback_log = ch_info.get("playback_log", {}) or {}
    anchors = playback_log.get("block_anchors") or {}
    saved_logs = ch_info.get("holiday_playback_log", {}) or {}
    now_seconds = seconds_since_midnight_of(now)
    horizon = now.toordinal() * 86400 + now_seconds + float(hours_ahead) * 3600.0
    states = {}
    records = []
    placed = []

    def _record(day, block_key, anchor, boundary, cycle, cutoff):
        timeline, total = timeline_through_block_end(cycle["timeline"], cycle["total"], cutoff)
        records.append(("Holiday", block_key, day.toordinal() * 86400 + int(anchor) + int(round(boundary)), timeline, total))
        placed.extend((day.toordinal() * 86400 + float(anchor) + float(boundary) + float(e.get("start_time") or 0.0), e) for e in timeline if isinstance(e, dict))

    now_abs = now.toordinal() * 86400 + now_seconds
    # WARNING: owner 2026-12-27 ("it should pull from the pipeline vs have its own setup"): the holiday cycles draw from the HUB's record of what aired before now (holiday_record), and each cycle worked out here counts its draws, the way the scheduler will when it builds them. Each later day starts from that record and what this projection placed before the day began, the way the scheduler's record of what aired is at that day's start (the part of the day before's last cycle past midnight never airs).
    hub_record = _current_ledger()
    record = holiday_record(now_abs, hub_record)
    with drawing_from_hub_bundles(record):
        for ordinal in range(now.toordinal(), int(horizon // 86400) + 1):
            day = datetime.date.fromordinal(ordinal)
            holiday_key = holiday_key_of(day)
            if not holiday_key:
                continue
            if ordinal != now.toordinal() and record is not None:
                record = holiday_record(now_abs, hub_record)
                holiday_record_note(record, [e for at, e in placed if at < ordinal * 86400 - 0.5])
                _bundle_ledger.value = record
            raw_tracks, pending_tracks = holiday_day_tracks(ch_info, holiday_key, path_exists)
            if not raw_tracks:
                continue
            salt = 9000 + (sum(ord(c) for c in holiday_key) % 1000)
            day_seed = day.year * 1000 + day.timetuple().tm_yday + int(channel_key) + salt
            order_seed = order_seed_for(salt)
            block_key = "%d_%d_Holiday_%s" % (day.year, day.timetuple().tm_yday, holiday_key)
            state = states.get(holiday_key)
            if state is None:
                state = states[holiday_key] = copy.deepcopy(saved_logs.get(holiday_key) or {})
            is_today = ordinal == now.toordinal()
            anchor = anchors.get(block_key)
            _overrun_anchor = False
            if is_today and anchor is None:
                _overrun_end = active_block_overrun_end(playback_log, day.toordinal() * 86400)
                if _overrun_end is not None:
                    anchor = _overrun_end - day.toordinal() * 86400
                    _overrun_anchor = True
            if is_today:
                if state.get("block_key") != block_key or not holiday_cycle_record_ok(state, block_key):
                    if not _overrun_anchor:
                        return []
                    cycle = build_holiday_cycle(
                        raw_tracks, ch_info, commercial_tracks, state.get("show_pos") or {},
                        state.get("commercial_pos"), day_seed, channel_key, state.get("show_order"),
                        order_seed, 86400 - anchor, pending_tracks=pending_tracks)
                    if not cycle["timeline"] or cycle["total"] <= 0:
                        return []
                    boundary, index = 0.0, 0
                    store_holiday_cycle(state, cycle, block_key, boundary, index)
                else:
                    boundary, index = float(state.get("cycle_boundary") or 0), int(state.get("cycle_index") or 0)
                    # WARNING: owner 2026-12-27: the rest of the cycle on air has not aired yet, so the record counts it here; the scheduler finds it aired when it builds the next cycle.
                    _rest = [(day.toordinal() * 86400 + float(anchor) + boundary + float(e.get("start_time") or 0.0), e) for e in (state.get("timeline") or [])
                             if isinstance(e, dict) and e.get("path") and float(anchor) + boundary + float(e.get("start_time") or 0.0) >= now_seconds - 0.5]
                    holiday_record_note(record, [e for _at, e in _rest])
                    placed.extend(_rest)
                if now_seconds - anchor >= boundary + float(state.get("total_duration") or 0):
                    return []
            else:
                anchor = 0 if anchor is None else anchor
                seeds = missed_day_seeds(state.get("block_key"), "Holiday_%s" % holiday_key, channel_key, salt,
                                         datetime.datetime.combine(day, datetime.time()))
                if seeds:
                    # WARNING: owner 2026-12-27: the missed days did not air, so the catch-up runs without the HUB's record, in the scheduler too.
                    with drawing_from_hub_bundles(None):
                        state["show_pos"], _order, _report = fast_forward_show_pos(
                            raw_tracks, "random_slots", state.get("show_pos") or {}, seeds,
                            pair_threshold_seconds=max(0, ch_info.get("pair_threshold_minutes", 15)) * 60,
                            episode_order_mode="random", fixed_show_order=copy.deepcopy(state.get("show_order")),
                            block_duration_seconds=86400, channel_id=channel_key, order_seed=order_seed,
                            pending_tracks=pending_tracks)
                cycle = build_holiday_cycle(
                    raw_tracks, ch_info, commercial_tracks, state.get("show_pos") or {}, state.get("commercial_pos"),
                    day_seed, channel_key, state.get("show_order"), order_seed, 86400 - anchor, pending_tracks=pending_tracks)
                if not cycle["timeline"] or cycle["total"] <= 0:
                    continue
                boundary, index = 0.0, 0
                store_holiday_cycle(state, cycle, block_key, boundary, index)
                _record(day, block_key, anchor, boundary, cycle, 86400 - anchor - boundary)
            end_offset = 86400 - anchor
            for _guard in range(500):
                next_boundary = boundary + float(state.get("total_duration") or 0)
                if next_boundary >= end_offset:
                    break
                cycle = build_holiday_cycle(
                    raw_tracks, ch_info, commercial_tracks, state.get("show_pos") or {}, state.get("commercial_pos"),
                    day_seed + index + 1, channel_key, state.get("show_order"), order_seed, end_offset - next_boundary,
                    pending_tracks=pending_tracks)
                if not cycle["timeline"] or cycle["total"] <= 0:
                    break
                boundary, index = next_boundary, index + 1
                store_holiday_cycle(state, cycle, block_key, boundary, index)
                _record(day, block_key, anchor, boundary, cycle, end_offset - boundary)
    return records


def apply_cached_durations(raw_ordered, cached_durations):
    """Returns the tracks with each stored positive duration in cached_durations put in place of the track's own; tracks with none are kept as they are."""
    if not cached_durations:
        return raw_ordered
    out = []
    for t in raw_ordered:
        cached_dur = cached_durations.get(t.get("path", ""))
        if cached_dur and cached_dur > 0:
            t2 = dict(t)
            t2["duration"] = cached_dur
            out.append(t2)
        else:
            out.append(t)
    return out


def reconcile_cached_lineup(cached_paths, raw_tracks, folder_items, broken_files,
                            sched_cached_durations, log_label=""):
    """Reuses a persisted schedule lineup against this pass's freshly built raw_tracks without reshaping the currently airing timeline; returns (ordered tracks, paths kept only from the stored durations)."""
    by_path = {t["path"]: t for t in (raw_tracks or [])}
    broken_set = set(broken_files or [])
    scheduled_paths = set()
    for asset in (folder_items or []):
        p = asset.get("path", asset.get("file", "")) if isinstance(asset, dict) else str(asset)
        if p:
            scheduled_paths.add(p)

    ordered = []
    dropped_transient = []
    for p in cached_paths or []:
        if not p:
            continue
        hit = by_path.get(p)
        if hit is not None:
            ordered.append(hit)
            continue
        if p not in scheduled_paths or p in broken_set:
            continue
        cached_dur = (sched_cached_durations or {}).get(p)
        if cached_dur:
            ordered.append({"path": p, "duration": cached_dur})
            dropped_transient.append(p)

    if dropped_transient and _scheduler_transient_due(log_label, dropped_transient):
        log.warning(
            "[SCHEDULER]%s kept %d cached-lineup entry(ies) that missed this "
            "pass's path check but are still scheduled and not blacklisted "
            "-- treating as transient rather than reshaping the "
            "currently-airing lineup: %s",
            f" {log_label}" if log_label else "", len(dropped_transient), dropped_transient,
        )
    return ordered, dropped_transient


def _scheduler_transient_due(log_label, paths):
    """True when the kept-entries warning for this channel should be written: SCHEDULER_TRANSIENT_WARN_GAP_SECONDS passed since it was last written for it, whatever paths it names now (a set that changed every pass wrote 408 lines in one kids PC log)."""
    # WARNING: owner 2026-11-15: the same line was written 360 times in one server log
    import time as _time
    _key = str(log_label)
    _sig = tuple(sorted(str(p) for p in paths))
    _now = _time.monotonic()
    _last = _scheduler_transient_logged.get(_key)
    if _last is not None and _now - _last[1] < SCHEDULER_TRANSIENT_WARN_GAP_SECONDS:
        return False
    if len(_scheduler_transient_logged) > 200:
        _scheduler_transient_logged.clear()
    _scheduler_transient_logged[_key] = (_sig, _now)
    return True


def saved_block_lineup(cached_paths, cached_durations, raw_tracks, folder_items, broken_files,
                       pair_threshold_seconds, log_label="", cached_groups=None):
    """The airing-order lineup of a block from its saved paths: kept against the current files, given the saved durations, grouped as the saved groups say when they still match, otherwise short episodes paired; empty when nothing is left."""
    ordered, _ = reconcile_cached_lineup(
        cached_paths, raw_tracks, folder_items, broken_files, cached_durations, log_label=log_label)
    if not ordered:
        return []
    timed = apply_cached_durations(ordered, cached_durations)
    groups = _matching_lineup_groups(cached_groups, cached_paths, pair_threshold_seconds)
    if groups is not None:
        lineup = _lineup_from_groups(groups, timed)
        if lineup:
            return lineup
    return pair_short_episodes(timed, threshold_seconds=pair_threshold_seconds)


def lineup_groups(tracks, pair_threshold_seconds):
    """The saved record of how a lineup is grouped: each entry's kind (single, pair or bundle) and its files, with the pairing rule version and threshold it was built under."""
    groups = []
    for t in tracks or []:
        paths = lineup_paths([t])
        if not paths:
            continue
        kind = "pair" if t.get("is_pair") else ("bundle" if t.get("is_bundle") else "single")
        groups.append({"kind": kind, "paths": paths})
    record = {"version": LINEUP_GROUPS_VERSION,
              "pairing_rule_version": SHORT_EPISODE_PAIRING_VERSION,
              "threshold": pair_threshold_seconds,
              "groups": groups}
    record["state_hash"] = zlib.crc32(
        json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ) & 0xffffffff
    return record


def _matching_lineup_groups(record, cached_paths, pair_threshold_seconds):
    """The groups of a saved record when it was built under the current rules and describes exactly the saved path list; None otherwise."""
    if not isinstance(record, dict):
        return None
    if (record.get("version") != LINEUP_GROUPS_VERSION
            or record.get("pairing_rule_version") != SHORT_EPISODE_PAIRING_VERSION
            or record.get("threshold") != pair_threshold_seconds):
        return None
    groups = record.get("groups")
    if not isinstance(groups, list) or not groups:
        return None
    flat = []
    for g in groups:
        if (not isinstance(g, dict) or g.get("kind") not in LINEUP_GROUP_KINDS
                or not isinstance(g.get("paths"), list)):
            return None
        flat.extend(p for p in g["paths"] if isinstance(p, str) and p)
    if list(dict.fromkeys(flat)) != list(dict.fromkeys(p for p in (cached_paths or []) if p)):
        return None
    return groups


def _lineup_from_groups(groups, timed):
    """The lineup the saved groups describe, built from the current tracks; a file that is gone shrinks its own group."""
    by_path = {t["path"]: t for t in timed}
    seen = set()
    lineup = []
    for g in groups:
        members = []
        for p in g["paths"]:
            if p in by_path and p not in seen:
                seen.add(p)
                members.append(by_path[p])
        if not members:
            continue
        if g["kind"] == "pair" and len(members) == 2:
            lineup.append(_build_pair_track(members[0], members[1]))
        elif g["kind"] == "bundle":
            lineup.append(_build_bundle_track(members))
        else:
            lineup.extend(members)
    return lineup


def lineup_paths(tracks):
    """Every file of a lineup in airing order: a pair gives both its files and a leftover bundle gives all of its files; empty paths are left out."""
    out = []
    for t in tracks or []:
        if t.get("is_pair"):
            out.append(t.get("pair_ep1_path", t.get("path", "")))
            out.append(t.get("pair_ep2_path", ""))
        elif t.get("is_bundle"):
            for item in t.get("bundle_items") or []:
                out.append(item.get("path", item.get("file", "")) if isinstance(item, dict) else str(item))
        else:
            out.append(t.get("path", ""))
    return [p for p in out if p]


def resolve_lineup_playback(entry, offset_seconds):
    """Resolve a timeline entry offset to its source file, seek and duration."""
    offset = max(0.0, float(offset_seconds or 0.0))
    if entry.get("is_pair"):
        items = [
            (entry.get("pair_ep1_path", entry.get("path", "")), entry.get("pair_ep1_duration", 0)),
            (entry.get("pair_ep2_path", ""), entry.get("pair_ep2_duration", 0)),
        ]
    elif entry.get("is_bundle"):
        items = list(zip(
            entry.get("bundle_item_paths") or lineup_paths([entry]),
            entry.get("bundle_item_durations") or [],
        ))
    else:
        # WARNING: a single-episode entry that starts part-way into its file (seek_offset above 0) is only its part long; clamping the offset to that length freezes the seek.
        if entry.get("seek_offset", 0) > 0 and entry.get("path"):
            return entry["path"], offset, max(0.0, float(entry.get("duration", 0) or 0.0))
        items = [(entry.get("path", ""), entry.get("duration", 0))]

    for path, duration in items:
        duration = max(0.0, float(duration or 0.0))
        if path and offset < duration:
            return path, offset, duration
        offset -= duration
    if items:
        path, duration = items[-1]
        return path, max(0.0, float(duration or 0.0)), max(0.0, float(duration or 0.0))
    return entry.get("path", ""), 0.0, max(0.0, float(entry.get("duration", 0) or 0.0))


def _cached_lineup_durations_stale(cached_durations,
                                    movie_threshold_seconds=None,
                                    material_diff_seconds=60):
    """True if a frozen {path: duration} schedule snapshot has drifted from the lengths the hub holds."""
    # WARNING: mirrors the same-named helper in retro_tv_emulator.py; keep both in step.
    if not cached_durations:
        return False
    if movie_threshold_seconds is None:
        movie_threshold_seconds = MOVIE_LENGTH_THRESHOLD_SECONDS
    for path, frozen in cached_durations.items():
        if not (frozen and frozen > 0):
            continue
        real, real_kind = read_track_duration(path, 0)
        if real_kind != DURATION_MEASURED or not (real and real > 0):
            continue
        crosses_movie_line = (
            (frozen >= movie_threshold_seconds) != (real >= movie_threshold_seconds))
        if crosses_movie_line or abs(float(real) - float(frozen)) > material_diff_seconds:
            return True
    return False


# WARNING: the fallback words below must match MOVIE_FOLDER_WORDS in performance_governor.py; they are used only when that module fails to import.
_MOVIE_FOLDER_WORD = re.compile(r"(?:^|[^a-z0-9])(?:%s)(?:$|[^a-z0-9])" % "|".join(re.escape(w) for w in (getattr(_perf_governor, "MOVIE_FOLDER_WORDS", ("movie", "movies")) if _perf_governor is not None else ("movie", "movies"))))


def is_movie_track(track, threshold_seconds=MOVIE_LENGTH_THRESHOLD_SECONDS):
    if not isinstance(track, dict):
        return False
    path = track.get("path") or track.get("file") or ""
    if path:
        try:
            p = str(path).lower().replace("\\", "/")
            if "/movies/" in p:
                return True
            if any(marker in p for marker in ("/tv/", "/series/", "/shows/")):
                return False
        except Exception as _swallowed_error:
            _log_swallowed("is_movie_track: p = str(path).lower().replace('//', '/')", _swallowed_error)
    dur = track.get("duration", 0)
    return bool(dur and dur >= threshold_seconds)


def is_movie_folder_show(episodes):
    """True when most of a show's files sit in a folder whose name has the word movie or movies (MOVIE_FOLDER_WORDS), such as "Pokemon Movies" or "Family Movies": a collection of films grouped by name, not a series."""
    paths = [str(_episode_path(ep) or "").lower().replace("\\", "/") for ep in (episodes or [])]
    if not paths:
        return False
    hits = sum(1 for p in paths if any(_MOVIE_FOLDER_WORD.search(part) for part in p.split("/")[:-1]))
    return hits * 2 > len(paths)


def show_order_mode(show_name, episodes, episode_order_mode):
    """The order a show's entries air in: "random" for a movie collection (is_movie_folder_show) whatever the channel's setting, otherwise the channel's setting for the show."""
    # WARNING: owner 2026-12-03: "movies should play random unless its on marathon mode"; a Marathon channel never reaches the rotation.
    if is_movie_folder_show(episodes):
        return "random"
    if isinstance(episode_order_mode, dict):
        return episode_order_mode.get(show_name, episode_order_mode.get("__default__", "sequential"))
    return episode_order_mode or "sequential"


def stable_series_id(series_title, channel_id=None):
    """Return a filesystem-independent identity for playback state."""
    value = _normalize_show_key(series_title)
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    value = value or "unknown-series"
    if channel_id is not None and str(channel_id).strip():
        channel = re.sub(r"[^a-z0-9]+", "-", _normalize_show_key(channel_id)).strip("-")
        if channel:
            return f"{channel}:{value}"
    return value


def migrate_show_positions(show_pos, show_names, channel_id=None):
    """Copy legacy title-keyed positions to channel-scoped keys."""
    migrated = dict(show_pos or {})
    report = {"migrated": [], "already_scoped": [], "unmatched": []}
    for title in show_names or []:
        old_key = str(title)
        new_key = stable_series_id(title, channel_id)
        if new_key == old_key:
            report["already_scoped"].append(old_key)
            continue
        if new_key in migrated:
            report["already_scoped"].append(new_key)
            continue
        if old_key in migrated:
            migrated[new_key] = copy.deepcopy(migrated[old_key])
            report["migrated"].append({"from": old_key, "to": new_key})
        else:
            report["unmatched"].append(old_key)
    return migrated, report


def _looks_like_episode_filename(stem):
    import re
    low = stem.lower()
    if re.search(r's\d+[ex]\d+', low):
        return True
    if re.search(r'season\s*\d+.*?episode\s*\d+', low):
        return True
    if re.search(r'\bep(?:isode)?\W*\d+', low):
        return True
    return False


def _movie_part_info(track):
    import re
    if not isinstance(track, dict):
        return None
    p = track.get("path", track.get("file", ""))
    stem = os.path.splitext(os.path.basename(p))[0]
    if _looks_like_episode_filename(stem):
        return None
    m = re.search(r'(?i)^(.*?)[\s._\-:]*\b(?:part|pt)\.?\s*(\d+)\b(?:\s*of\s*\d+)?(.*)$', stem)
    if not m:
        return None
    base = m.group(1) + " " + m.group(3)
    base = re.sub(r'[\s._\-:]+', ' ', base).strip().lower()
    if not base:
        return None
    return base, int(m.group(2))


def track_duration_is_known(track):
    """True when the track has a real duration: a positive length that did not come from the fallback."""
    return (isinstance(track, dict) and not track.get("_duration_estimated")
            and (track.get("duration") or 0) > 0)


def pair_movie_parts(raw_tracks, threshold_seconds=MOVIE_LENGTH_THRESHOLD_SECONDS):
    """Joins Part 1 and Part 2 of one movie into one pair entry when together they reach the movie length; a part whose duration is not known yet is not placed, and neither is the other part of its movie."""
    import collections as _col
    by_base = _col.defaultdict(dict)
    untouched = []
    for t in raw_tracks:
        info = _movie_part_info(t)
        if info is None:
            untouched.append(t)
            continue
        base, num = info
        if num in by_base[base]:
            by_base[base]["_ambiguous"] = True
        by_base[base][num] = t

    result = list(untouched)
    for base, parts in by_base.items():
        ambiguous = parts.pop("_ambiguous", False)
        known = {num: t for num, t in parts.items() if track_duration_is_known(t)}
        if not ambiguous and set(parts.keys()) == {1, 2}:
            if len(known) < 2:
                continue
            pair = _build_pair_track(parts[1], parts[2])
            if pair["duration"] >= threshold_seconds:
                result.append(pair)
                continue
        result.extend(known.values())
    return result


_DUPLICATE_FILE_MARKER_RE = re.compile(r'\.(?:ia)(\.[^.\\/]+)$', re.IGNORECASE)


def _dedupe_key_for_path(path):
    return _DUPLICATE_FILE_MARKER_RE.sub(r'\1', str(path))


def dedupe_duplicate_episode_files(episodes):
    best_by_key = {}
    order = []
    for ep in episodes:
        path = ep.get("path", ep.get("file", "")) if isinstance(ep, dict) else str(ep)
        key = _dedupe_key_for_path(path)
        if key not in best_by_key:
            best_by_key[key] = ep
            order.append(key)
        else:
            existing_path = best_by_key[key].get("path", best_by_key[key].get("file", "")) \
                if isinstance(best_by_key[key], dict) else str(best_by_key[key])
            existing_is_marked = existing_path != key
            current_is_marked = path != key
            if existing_is_marked and not current_is_marked:
                best_by_key[key] = ep
    return [best_by_key[k] for k in order]


def _dedupe_key_ignore_extension(path):
    d = os.path.dirname(str(path))
    base = os.path.splitext(os.path.basename(str(path)))[0]
    return os.path.join(d, base).lower()


_EXTENSION_STABILITY_PRIORITY = [
    ".mkv",
    ".mp4",
    ".m4v",
    ".mov",
    ".webm",
    ".avi",
    ".wmv",
    ".flv",
]
_EXTENSION_STABILITY_RANK = {ext: i for i, ext in enumerate(_EXTENSION_STABILITY_PRIORITY)}


def _extension_stability_rank(path):
    ext = os.path.splitext(str(path))[1].lower()
    return _EXTENSION_STABILITY_RANK.get(ext, len(_EXTENSION_STABILITY_PRIORITY))


def dedupe_same_name_different_extension(episodes):
    """Same folder and filename but a different container."""
    best_by_key = {}
    order = []
    for ep in episodes:
        path = ep.get("path", ep.get("file", "")) if isinstance(ep, dict) else str(ep)
        key = _dedupe_key_ignore_extension(path)
        if key not in best_by_key:
            best_by_key[key] = ep
            order.append(key)
        else:
            existing = best_by_key[key]
            existing_path = existing.get("path", existing.get("file", "")) \
                if isinstance(existing, dict) else str(existing)
            if _extension_stability_rank(path) < _extension_stability_rank(existing_path):
                best_by_key[key] = ep
    return [best_by_key[k] for k in order]


_split_movies_cache_lock = threading.Lock()
_split_movies_cache = {}


def _split_movies_fingerprint(raw_tracks, threshold_seconds):
    try:
        return (threshold_seconds, tuple(
            (t.get("path", t.get("file", "")) if isinstance(t, dict) else str(t),
             t.get("duration", 0) if isinstance(t, dict) else 0,
             bool(t.get("_duration_estimated")) if isinstance(t, dict) else False)
            for t in raw_tracks
        ))
    except Exception as _swallowed_error:
        _log_swallowed("_split_movies_fingerprint: return (threshold_seconds, tuple( (t.get('path', t.get('file", _swallowed_error)
        return None


def split_movies_and_series(raw_tracks, threshold_seconds=MOVIE_LENGTH_THRESHOLD_SECONDS, channel_id=None):
    _fp = _split_movies_fingerprint(raw_tracks, threshold_seconds) if channel_id is not None else None
    if _fp is not None:
        with _split_movies_cache_lock:
            _cached = _split_movies_cache.get(channel_id)
        if _cached is not None and _cached[0] == _fp:
            _c_movie_pool, _c_show_names, _c_show_episodes = _cached[1]
            return (list(_c_movie_pool), list(_c_show_names),
                    {sn: list(eps) for sn, eps in _c_show_episodes.items()})

    raw_tracks = dedupe_duplicate_episode_files(raw_tracks)
    raw_tracks = dedupe_same_name_different_extension(raw_tracks)
    raw_tracks = pair_movie_parts(raw_tracks, threshold_seconds)
    movie_pool = []
    series_tracks = []
    for t in raw_tracks:
        # WARNING: owner 2026-12-03: "make sure this extends to marathon mode and other modes so it can play after each season it belongs to when things should play in order"; a season's movie (S04M02) of any length stays with its series, so a series that airs in order airs it after that season's episodes instead of losing it to the channel's movie pool.
        if is_movie_track(t, threshold_seconds) and not is_season_movie(t):
            movie_pool.append(t)
        else:
            series_tracks.append(t)
    show_names, show_episodes = group_shows_flexible(series_tracks)
    show_episodes = {
        sn: dedupe_same_name_different_extension(dedupe_duplicate_episode_files(eps))
        for sn, eps in show_episodes.items()
    }

    if _fp is not None:
        with _split_movies_cache_lock:
            _split_movies_cache[channel_id] = (
                _fp,
                (list(movie_pool), list(show_names),
                 {sn: list(eps) for sn, eps in show_episodes.items()}),
            )

    return movie_pool, show_names, show_episodes


# ============================================================================
# SECTION: Short-episode pairing & movie placement
# ============================================================================


SHORT_EPISODE_PAIRING_VERSION = 4
LINEUP_GROUPS_VERSION = 1
LINEUP_GROUP_KINDS = ("single", "pair", "bundle")
LEFTOVERS_TITLE = "The Leftovers"
MOVIE_BUNDLE_KEY = "__movies__"


def _episode_series_key(episode):
    """Return the series identity used by short-episode pairing."""
    # WARNING: two unrelated short files must not pair just because they are adjacent in the flattened list.
    if isinstance(episode, dict):
        explicit = episode.get("_series_key")
        if explicit:
            return str(explicit)
        path = episode.get("path", episode.get("file", ""))
    else:
        path = str(episode)
    try:
        title, _season, _episode = _flex_series_and_season(
            {"path": path}
        )
        return _normalize_show_key(title) if title else ""
    except Exception as _swallowed_error:
        _log_swallowed("_episode_series_key: title, _season, _episode = _flex_series_and_season( {'path':", _swallowed_error)
        return ""


def _build_pair_track(ep, nxt, leftover=False, partner_path=None):
    """The one lineup entry that airs two episodes back to back; leftover marks a pair made of short episodes that had no partner, partner_path the file of it that was not a leftover."""
    dur = ep.get("duration", 1800) if isinstance(ep, dict) else 1800
    nxt_dur = nxt.get("duration", 1800) if isinstance(nxt, dict) else 1800
    ep_path = ep.get("path", ep.get("file", "")) if isinstance(ep, dict) else str(ep)
    nxt_path = nxt.get("path", nxt.get("file", "")) if isinstance(nxt, dict) else str(nxt)
    track = {"path": ep_path, "duration": dur + nxt_dur,
             "is_pair": True, "pair_ep1": ep, "pair_ep2": nxt,
             "pair_ep1_path": ep_path, "pair_ep1_duration": dur,
             "pair_ep2_path": nxt_path, "pair_ep2_duration": nxt_dur}
    if leftover:
        track["leftover_pair"] = True
        if partner_path:
            track["leftover_partner_path"] = partner_path
    return track


def _build_bundle_track(leftovers):
    """The one lineup entry that airs a group of leftover short episodes."""
    return {"path": leftovers[0].get("path", ""),
            "duration": sum(e.get("duration", 0) for e in leftovers),
            "title": LEFTOVERS_TITLE, "_series_title": LEFTOVERS_TITLE,
            "is_bundle": True, "bundle_items": leftovers}


def _episode_duration(ep):
    return ep.get("duration", 1800) if isinstance(ep, dict) else 1800


def _episode_path(ep):
    return ep.get("path", ep.get("file", "")) if isinstance(ep, dict) else str(ep)


def _pairs_with_next(ep, nxt, threshold_seconds):
    """True when the short episode ep and the episode after it are both under the threshold and of the same series."""
    if _episode_duration(ep) >= threshold_seconds or _episode_duration(nxt) >= threshold_seconds:
        return False
    return bool(_episode_series_key(ep)) and _episode_series_key(ep) == _episode_series_key(nxt)


def pair_short_episodes(episodes, threshold_seconds=900):
    """The entries of one pass of a show: neighbouring short episodes of one series paired, long episodes alone, and the short episodes that found no neighbour cut into pairs of exactly 2 at the end; an odd one out pairs with the first single episode of the list."""
    # WARNING: every combined entry holds exactly 2 episodes; a leftover bundle of any other size must never come back.
    if threshold_seconds <= 0:
        return list(episodes)
    result = []
    leftovers = []
    i = 0
    while i < len(episodes):
        ep = episodes[i]
        if i + 1 < len(episodes) and _pairs_with_next(ep, episodes[i + 1], threshold_seconds):
            result.append(_build_pair_track(ep, episodes[i + 1]))
            i += 2
            continue
        if _episode_duration(ep) < threshold_seconds:
            leftovers.append(ep)
        else:
            result.append(ep)
        i += 1
    leftover_pairs = [_build_pair_track(leftovers[j], leftovers[j + 1], leftover=True)
                      for j in range(0, len(leftovers) - 1, 2)]
    if len(leftovers) % 2:
        odd = leftovers[-1]
        partner_at = next((j for j, e in enumerate(result) if not (isinstance(e, dict) and e.get("is_pair"))), None)
        if partner_at is not None:
            partner = result.pop(partner_at)
            leftover_pairs.append(_build_pair_track(odd, partner, leftover=True, partner_path=_episode_path(partner)))
        else:
            leftover_pairs.append(odd)
    result.extend(leftover_pairs)
    return result


# ============================================================================
# SECTION: Sequential show position
# ============================================================================


def _order_key_for_path(path):
    """The sort key a show's episode list uses, worked out from a path alone; None when it cannot be."""
    try:
        _title, season, episode = _flex_series_and_season({"path": path})
        return (season if season is not None else 0, episode_order_value(episode) if episode is not None else 0,
                _natural_ep_key({"path": path}))
    except Exception as _swallowed_error:
        _log_swallowed("_order_key_for_path: _title, season, episode = _flex_series_and_season({'path': p", _swallowed_error)
        return None


def _same_episode_index(episodes, path):
    """The index of the episode that is the same one as a path no longer in the list (moved to another folder): the same file name first, then the same season and episode number; None when the show has no such episode (it was cleared)."""
    # WARNING: owner 2026-12-05: "stay on schedule no matter what"; a show whose next episode moved goes on with that episode at its new place, never with the one after it.
    name = os.path.basename(str(path)).lower()
    for index, ep in enumerate(episodes):
        if os.path.basename(str(_episode_path(ep))).lower() == name:
            return index
    try:
        _title, season, episode = _flex_series_and_season({"path": path})
    except Exception as _swallowed_error:
        _log_swallowed("_same_episode_index: reading the season and episode of a moved file", _swallowed_error)
        return None
    if season is None or episode is None:
        return None
    for index, ep in enumerate(episodes):
        try:
            _t, ep_season, ep_episode = _flex_series_and_season({"path": _episode_path(ep)})
        except Exception as _swallowed_error:
            _log_swallowed("_same_episode_index: reading the season and episode of an episode", _swallowed_error)
            continue
        if ep_season == season and ep_episode == episode:
            return index
    return None


def _first_index_after(episodes, path):
    """The index of the first episode that sorts after a path no longer in the list because it was cleared from the channel (a moved one is found by _same_episode_index first); len(episodes) when none does."""
    missing_key = _order_key_for_path(path)
    if missing_key is None:
        return len(episodes)
    for index, ep in enumerate(episodes):
        key = _order_key_for_path(_episode_path(ep))
        try:
            if key is not None and key > missing_key:
                return index
        except TypeError:
            # WARNING: the normal end: two order keys of different kinds cannot be compared; this episode is passed over.
            continue
    return len(episodes)


def _state_with_done(next_path, owed, done):
    """A saved sequential position; the count of owed episodes already aired at the end of the pass is written only when it is above 0."""
    state = {"next": next_path, "owed": list(owed)}
    if done > 0:
        state["done"] = int(done)
    return state


def sequential_state_from_entry_index(episodes, entries, entry_index):
    """The saved position that stands for an entry of the show's paired list: the file that airs next and the short episodes the pass's leftover pairs still owe."""
    paths = [_episode_path(ep) for ep in episodes]
    if not entries or not paths:
        return {"next": None, "owed": []}
    entry = entries[entry_index % len(entries)]
    owed_paths = []
    done_before = 0
    for e in entries:
        if e is entry:
            done_before = len(owed_paths)
        if not isinstance(e, dict):
            continue
        if e.get("leftover_pair"):
            skip = e.get("leftover_partner_path")
            owed_paths.extend(p for p in lineup_paths([e]) if p != skip)
        elif e.get("is_bundle"):
            owed_paths.extend(_episode_path(item) for item in e.get("bundle_items", []))
    if isinstance(entry, dict) and (entry.get("leftover_pair") or entry.get("is_bundle")):
        return _state_with_done(None, owed_paths, done_before)
    first_path = _episode_path(entry)
    if first_path not in paths:
        return {"next": None, "owed": []}
    k = paths.index(first_path)
    if k == 0:
        return {"next": None, "owed": []}
    return {"next": first_path, "owed": [p for p in owed_paths if p in paths and paths.index(p) < k]}


def _read_sequential_state_full(episodes, stored, threshold_seconds):
    """Turns a saved sequential position into (k, owed paths, done): k is the index in the show's list of the file that airs next, len(episodes) when the leftover pairs of the pass end are next; done is how many of the owed episodes at the front of the owed list have already aired in those pairs."""
    paths = [_episode_path(ep) for ep in episodes]
    n = len(paths)
    if isinstance(stored, dict) and "next" in stored:
        raw_owed = list(stored.get("owed") or [])
        try:
            raw_done = max(0, int(stored.get("done", 0) or 0))
        except (TypeError, ValueError) as _swallowed_error:
            _log_swallowed("_read_sequential_state_full: raw_done = max(0, int(stored.get('done', 0) or 0))", _swallowed_error)
            raw_done = 0
        aired_at_end = set(raw_owed[:raw_done])
        # WARNING: owner 2026-12-05: an owed episode that moved to another folder is still owed, at its new place.
        moved_owed = []
        for p in raw_owed:
            if p in paths:
                moved_owed.append(p)
                continue
            same = _same_episode_index(episodes, p)
            if same is not None:
                moved_owed.append(paths[same])
                if p in aired_at_end:
                    aired_at_end.add(paths[same])
        raw_owed = moved_owed
        owed = [p for p in raw_owed if p in paths]
        done = sum(1 for p in owed if p in aired_at_end)
        nxt = stored.get("next")
        if nxt is None:
            if owed[done:]:
                return n, owed, done
            return 0, owed, 0
        if nxt in paths:
            return paths.index(nxt), owed, 0
        same = _same_episode_index(episodes, nxt)
        if same is not None:
            return same, owed, 0
        k = _first_index_after(episodes, nxt)
        return k, (owed if k >= n else [p for p in owed if paths.index(p) < k]), 0
    if isinstance(stored, int) and not isinstance(stored, bool):
        entries = pair_short_episodes(episodes, threshold_seconds)
        state = sequential_state_from_entry_index(episodes, entries, stored % len(entries))
        return _read_sequential_state_full(episodes, state, threshold_seconds)
    return 0, [], 0


def _read_sequential_state(episodes, stored, threshold_seconds):
    """Turns a saved sequential position into (k, owed paths): k is the index in the show's list of the file that airs next, len(episodes) when the leftover pairs of the pass end are next."""
    k, owed, _done = _read_sequential_state_full(episodes, stored, threshold_seconds)
    return k, owed


def take_sequential_entries(episodes, stored, count, threshold_seconds, blocked=None):
    """Takes the next `count` lineup entries of a show in its list order, pairing short episodes forward from the file that airs next; the short episodes that find no neighbour are set aside and air at the end of the pass in pairs of exactly 2, and an odd one out pairs with the first episode of the next pass; stops at the first file in `blocked` (not scanned yet), at a short episode whose partner is blocked, and before any file already taken in the same call; returns (entries, the new saved position)."""
    # WARNING: pairing must start at the file that airs next, never at the top of the list, or an episode that already aired can be pulled into a pair and air twice.
    # WARNING: every combined entry holds exactly 2 episodes; the odd leftover must pair with the first episode of the next pass, never air alone and never join a group of 3.
    n = len(episodes)
    if n == 0:
        return [], {"next": None, "owed": []}
    k, owed, done = _read_sequential_state_full(episodes, stored, threshold_seconds)
    owed = list(owed)
    owed_set = set(owed)
    blocked_set = set(blocked or ())
    pairing = threshold_seconds > 0
    paths = [_episode_path(ep) for ep in episodes]
    entries = []
    taken = set()
    rederived = False
    guard = 0
    while len(entries) < count and guard < 4 * (n + count) + 8:
        guard += 1
        if k >= n:
            pending = _owed_episodes(episodes, owed[done:])
            if not pending:
                done = 0
                k = 0
                continue
            first = pending[0]
            first_path = _episode_path(first)
            if first_path in taken or first_path in blocked_set:
                break
            if not pairing:
                entries.append(first)
                taken.add(first_path)
                done += 1
                continue
            if len(pending) >= 2:
                second = pending[1]
                second_path = _episode_path(second)
                if second_path in taken or second_path in blocked_set:
                    break
                entries.append(_build_pair_track(first, second, leftover=True))
                taken.update((first_path, second_path))
                done += 2
                continue
            partner_at = next((j for j in range(n) if paths[j] not in owed_set), None)
            if partner_at is None:
                can_pair_by_walk = any(_pairs_with_next(episodes[j], episodes[j + 1], threshold_seconds) for j in range(n - 1))
                if can_pair_by_walk and not rederived:
                    rederived = True
                    owed = []
                    owed_set = set()
                    done = 0
                    k = 0
                    continue
                others = [ep for ep in episodes if _episode_path(ep) != first_path]
                if not others:
                    entries.append(first)
                    taken.add(first_path)
                    owed = []
                    owed_set = set()
                    done = 0
                    k = 0
                    continue
                partner = next((ep for ep in others if _episode_path(ep) not in taken), None)
                if partner is None:
                    break
                entries.append(_build_pair_track(first, partner, leftover=True, partner_path=_episode_path(partner)))
                taken.add(first_path)
                owed = []
                owed_set = set()
                done = 0
                k = 0
                continue
            partner = episodes[partner_at]
            partner_path = paths[partner_at]
            if partner_path in taken or partner_path in blocked_set:
                break
            entries.append(_build_pair_track(first, partner, leftover=True, partner_path=partner_path))
            taken.update((first_path, partner_path))
            k = partner_at + 1
            # WARNING: only the owed episodes before the new walk start stay owed; the rest are found again by the walk, or the owed list grows until no episode can pair with its neighbour.
            owed = [p for p in owed if paths.index(p) < k]
            owed_set = set(owed)
            done = 0
            continue
        ep = episodes[k]
        path = paths[k]
        if path in owed_set:
            k += 1
            continue
        if path in blocked_set:
            break
        # WARNING: a file already taken in this call ends the call; the saved lineup keeps each file once, so a second airing would be dropped while the saved position counted it.
        is_short = pairing and _episode_duration(ep) < threshold_seconds
        if path in taken and not is_short:
            break
        if is_short:
            if k + 1 < n and paths[k + 1] in blocked_set:
                break
            if k + 1 < n and paths[k + 1] not in owed_set \
                    and _pairs_with_next(ep, episodes[k + 1], threshold_seconds):
                if path in taken or paths[k + 1] in taken:
                    break
                entries.append(_build_pair_track(ep, episodes[k + 1]))
                taken.update((path, paths[k + 1]))
                k += 2
            else:
                owed.append(path)
                owed_set.add(path)
                k += 1
            continue
        entries.append(ep)
        taken.add(path)
        k += 1
    while k < n and paths[k] in owed_set:
        k += 1
    if k >= n:
        return entries, _state_with_done(None, owed, done)
    return entries, _state_with_done(paths[k], owed, 0)


def sequential_state_after_path(episodes, path, stored, threshold_seconds):
    """The saved position that follows the file `path` having aired; None when the path is not in the show's list."""
    paths = [_episode_path(ep) for ep in episodes]
    if path not in paths:
        return None
    k = paths.index(path) + 1
    _k_old, prior_owed = _read_sequential_state(episodes, stored, threshold_seconds)
    owed = [p for p in prior_owed if p != path and paths.index(p) < k]
    owed_set = set(owed)
    while k < len(paths) and paths[k] in owed_set:
        k += 1
    return {"next": paths[k] if k < len(paths) else None, "owed": owed}


def sequential_state_shifted(episodes, stored, steps, threshold_seconds):
    """Return the saved position after advancing by rotation entries."""
    if not episodes or steps <= 0:
        return dict(stored) if isinstance(stored, dict) else {"next": None, "owed": []}
    _entries, state = take_sequential_entries(
        episodes, stored, steps, threshold_seconds
    )
    return state


def _owed_episodes(episodes, owed):
    """The owed episodes in the order they were set aside."""
    by_path = {_episode_path(ep): ep for ep in episodes}
    return [by_path[p] for p in owed if p in by_path]


# WARNING: the fallback number below must match MOVIE_HEAVY_RATIO in performance_governor.py; it is used only when that module fails to import.
MOVIE_HEAVY_RATIO = _perf_governor.MOVIE_HEAVY_RATIO if _perf_governor is not None else 2

# WARNING: the fallback number below must match MOVIES_PER_BLOCK in performance_governor.py; it is used only when that module fails to import.
MOVIES_PER_BLOCK = _perf_governor.MOVIES_PER_BLOCK if _perf_governor is not None else 2

# WARNING: the fallback number below must match RANDOM_MAX_EPISODES_IN_A_ROW in performance_governor.py; it is used only when that module fails to import.
RANDOM_MAX_EPISODES_IN_A_ROW = _perf_governor.RANDOM_MAX_EPISODES_IN_A_ROW if _perf_governor is not None else 3
SHOW_SHARE_POWER = _perf_governor.SHOW_SHARE_POWER if _perf_governor is not None else 0.7
SHOW_RUN_TWO_FROM = _perf_governor.SHOW_RUN_TWO_FROM if _perf_governor is not None else 25
SHOW_RUN_THREE_FROM = _perf_governor.SHOW_RUN_THREE_FROM if _perf_governor is not None else 100
SHOW_SHARE_RULE = "share_power"

MOVIE_ROTATION_KEY = "__MOVIES__"

_MOVIE_DURATION_FALLBACK_SECONDS = HUB_MOVIE_ESTIMATE_SECONDS


def _movie_runtime_budget(movie_pool, block_duration_seconds,
                           series_total_episodes, series_total_runtime_seconds=None):
    durations = [
        t.get("duration", 0) for t in movie_pool
        if isinstance(t, dict) and t.get("duration", 0) > 0
    ]
    movie_total_runtime = sum(durations)
    if series_total_runtime_seconds is not None and series_total_runtime_seconds > 0:
        series_runtime = float(series_total_runtime_seconds)
    else:
        series_runtime = float(max(series_total_episodes, 0) * _MOVIE_DURATION_FALLBACK_SECONDS)
    if series_runtime <= 0:
        return float(block_duration_seconds)
    return float(block_duration_seconds) * (
        movie_total_runtime / float(movie_total_runtime + series_runtime)
    )


# WARNING: the fallback number below must match RANDOM_REPEAT_HOLD_BACK in performance_governor.py; it is used only when that module fails to import.
RANDOM_REPEAT_HOLD_BACK = _perf_governor.RANDOM_REPEAT_HOLD_BACK if _perf_governor is not None else 10
# WARNING: the fallback number below must match RANDOM_REPEAT_HOLD_BACK_PERCENT in performance_governor.py; it is used only when that module fails to import.
RANDOM_REPEAT_HOLD_BACK_PERCENT = _perf_governor.RANDOM_REPEAT_HOLD_BACK_PERCENT if _perf_governor is not None else 10


def repeat_hold_back(n):
    """How many of the last played a new round of n items holds back from its front: RANDOM_REPEAT_HOLD_BACK_PERCENT of n, rounded up, at least one, never all of it."""
    n = int(n or 0)
    if n <= 1:
        return 0
    return min(n - 1, max(1, -(-n * RANDOM_REPEAT_HOLD_BACK_PERCENT // 100)))
# WARNING: the fallback number below must match NEW_ROUND_HELD_START_PERCENT in performance_governor.py; it is used only when that module fails to import.
NEW_ROUND_HELD_START_PERCENT = _perf_governor.NEW_ROUND_HELD_START_PERCENT if _perf_governor is not None else 10


def _draw_from_shuffle_bag(state, n, count, seed_prefix, hold_back=None):
    """Draw `count` indices from a persistent per-cycle shuffle bag with a don't-repeat window."""
    import random as _random

    if isinstance(state, dict) and "bag" in state:
        bag = [i for i in state.get("bag", []) if 0 <= i < n]
        cycle = int(state.get("cycle", 0) or 0)
        last = state.get("last")
        recent = [i for i in state.get("recent", []) if 0 <= i < n]
    else:
        bag = []
        cycle = 0
        if isinstance(state, dict):
            last = state.get("last")
        else:
            last = state if isinstance(state, int) else None
        recent = [last] if isinstance(last, int) else []

    # WARNING: owner 2026-12-15 ("the last 10 if you have that many need to be shuffled 10% into the shuffle list"): up to hold_back of the last played, never the whole list, so the front of a new round always has something else to open it.
    # WARNING: owner 2026-12-26: the last RANDOM_REPEAT_HOLD_BACK_PERCENT of the round are held back (repeat_hold_back), not a fixed count.
    eff_hold_back = repeat_hold_back(n) if hold_back is None else (min(hold_back, n - 1) if n > 1 else 0)
    hold_back = eff_hold_back

    picked = []
    for _ in range(count):
        if n == 1:
            idx = 0
        else:
            if not bag:
                cycle += 1
                bag = list(range(n))
                bag_rng = _random.Random(f"{seed_prefix}:{cycle}")
                bag_rng.shuffle(bag)
                if eff_hold_back > 0:
                    blocked = set(recent[-eff_hold_back:])
                    if blocked and len(blocked) < len(bag):
                        # WARNING: owner 2026-12-15: the last played are shuffled into the new round from NEW_ROUND_HELD_START_PERCENT of it onward (at least one spot, never past what the rest can fill), not stacked at its end; the front is filled from the others.
                        allowed = [i for i in bag if i not in blocked]
                        held = [i for i in bag if i in blocked]
                        front = min(len(allowed), max(1, -(-len(bag) * NEW_ROUND_HELD_START_PERCENT // 100)))
                        tail = allowed[front:] + held
                        bag_rng.shuffle(tail)
                        bag = allowed[:front] + tail
                elif len(bag) > 1 and bag[0] == last:
                    j = bag_rng.randrange(1, len(bag))
                    bag[0], bag[j] = bag[j], bag[0]
            idx = bag.pop(0)
        picked.append(idx)
        last = idx
        recent.append(idx)
        if hold_back > 0:
            recent = recent[-hold_back:]

    return picked, {"bag": bag, "cycle": cycle, "last": last, "recent": recent}


# ============================================================================
# SECTION: Shuffle bag by file
# ============================================================================
RANDOM_STATE_VERSION = 2

LEFTOVERS_ENTRY_KEY = "__LEFTOVERS__"


def _bag_entry_key(entry):
    """The name a lineup entry is saved under in a shuffle bag: its path, or one fixed name for the leftover bundle."""
    if isinstance(entry, dict) and entry.get("is_bundle"):
        return LEFTOVERS_ENTRY_KEY
    return _episode_path(entry)


def _bag_entry_files(entry):
    """Every file a lineup entry airs."""
    if isinstance(entry, dict):
        if entry.get("is_bundle"):
            return [_episode_path(item) for item in entry.get("bundle_items", [])]
        if entry.get("is_pair"):
            return [entry.get("pair_ep1_path"), entry.get("pair_ep2_path")]
    return [_episode_path(entry)]


def _bag_keys_and_files(entries):
    """The unique bag key and the files of each entry, in the entries' order."""
    seen = {}
    keys = []
    for entry in entries:
        base = _bag_entry_key(entry)
        count = seen.get(base, 0)
        seen[base] = count + 1
        keys.append(base if count == 0 else f"{base}#{count}")
    return keys, [_bag_entry_files(entry) for entry in entries]


def _is_list_number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _bag_state_from_saved(state, keys, entry_files):
    """Turns a saved shuffle bag into one made of keys: a bag saved by file is cleaned of entries that left, an old bag of list numbers is turned into keys once against the current list."""
    key_set = set(keys)
    pool_files = set(f for files in entry_files for f in files)
    if isinstance(state, dict) and state.get("v") == RANDOM_STATE_VERSION:
        last = state.get("last")
        return {"bag": [k for k in state.get("bag", []) if k in key_set],
                "cycle": int(state.get("cycle", 0) or 0),
                "last": last if last in key_set else None,
                "recent": [k for k in state.get("recent", []) if k in key_set],
                "drawn": [f for f in state.get("drawn", []) if f in pool_files]}

    def _key_of(index):
        return keys[index] if _is_list_number(index) and 0 <= index < len(keys) else None

    if isinstance(state, dict) and "bag" in state:
        bag = [k for k in (_key_of(i) for i in state.get("bag", [])) if k]
        cycle = int(state.get("cycle", 0) or 0)
        in_bag = set(bag)
        drawn = []
        if cycle > 0:
            for key, files in zip(keys, entry_files):
                if key not in in_bag:
                    drawn.extend(f for f in files if f not in drawn)
        return {"bag": bag, "cycle": cycle, "last": _key_of(state.get("last")),
                "recent": [k for k in (_key_of(i) for i in state.get("recent", [])) if k],
                "drawn": drawn}
    last = _key_of(state)
    return {"bag": [], "cycle": 0, "last": last, "recent": [last] if last else [], "drawn": []}


def _bag_with_joiners(bag_state, keys, entry_files, seed_prefix):
    """Adds every entry that is new to the current pass to its bag at a seeded place, so each of its files airs once before any file repeats; an entry that holds a file that already aired this pass joins too and airs only its files that have not aired."""
    # WARNING: the joiner is trimmed to its unaired files at draw time (_unaired_part); without that, a file that already aired this pass airs twice before the rest of the show has aired.
    if bag_state["cycle"] <= 0:
        return bag_state
    import random as _random

    in_bag = set(bag_state["bag"])
    drawn = set(bag_state["drawn"])
    joiners = [key for key, files in zip(keys, entry_files)
               if key not in in_bag and any(f not in drawn for f in files)]
    if joiners:
        rng = _random.Random(f"{seed_prefix}:join:{bag_state['cycle']}:{len(bag_state['bag'])}")
        bag = list(bag_state["bag"])
        for key in joiners:
            bag.insert(rng.randint(0, len(bag)), key)
        bag_state = dict(bag_state, bag=bag)
    return bag_state


def _unaired_part(entry, files, drawn):
    """The part of a drawn entry that has not aired this pass: the entry itself when none of its files aired, None when all aired, otherwise a single (or a smaller bundle) of the files that did not."""
    pending = [f for f in files if f not in drawn]
    if len(pending) == len(files):
        return entry
    if not pending:
        return None
    if entry.get("is_pair"):
        return entry["pair_ep1"] if pending[0] == entry.get("pair_ep1_path") else entry["pair_ep2"]
    items = [item for item in entry.get("bundle_items", []) if _episode_path(item) in set(pending)]
    return items[0] if len(items) == 1 else _build_bundle_track(items)


# ============================================================================
# SECTION: The HUB's bundles while a plan is worked out
# ============================================================================
# WARNING: owner 2026-12-26 (send_logs103/104, Pitch Perfect 3 on ch31 twice in 21 hours): "everything goes through the HUB ... including what has already played, it is not dropped or rescheduled at any point unless all shows are confirmed done"; the planner's own saved place was a re-run that did not match what aired, so while a plan is worked out each series, the movie round and each random show draw from the HUB's record of its bundle: what aired, and the rows that stand.
_bundle_ledger = threading.local()


def _entry_files_of_row(row):
    """Every file a HUB row airs: its file, both episodes of a pair, every episode of a leftovers bundle."""
    entry = row.get("guide_entry") or {}
    files = [row.get("path")]
    files += [entry.get("pair_ep1_path"), entry.get("pair_ep2_path")]
    files += list(entry.get("bundle_item_paths") or ())
    return [f for f in dict.fromkeys(files) if f]


def bundle_ledger_from_rows(rows, bundles, from_abs, replay_rows=(), active=False, abs_minus_epoch=None):
    """The ledger a plan draws from: for each bundle, the files that aired or stand in its current round in airing order, the last file it aired or holds, and the last RANDOM_REPEAT_HOLD_BACK_PERCENT of its round before; from_abs is the broadcast second from which the plan's draws follow it."""
    files_of = (bundles or {}).get("files") or {}
    members = (bundles or {}).get("members") or {}
    ledger = {"from_abs": float(from_abs), "active": bool(active), "bundles": {},
              # WARNING: owner 2026-12-27 ("update it to pipeline its work but make sure it still does its specific job"): the rows and bundles are kept, so a holiday day can take its own record from them (holiday_record).
              "rows": list(rows or ()) + list(replay_rows or ()), "bundle_map": bundles, "abs_minus_epoch": abs_minus_epoch}
    for row in sorted(rows or (), key=lambda r: float(r.get("planned_start") or 0.0)):
        if row.get("kind") == "commercial" and row.get("path") and row.get("used_length"):
            ledger.setdefault("ads", {}).setdefault(commercial_bundle_ceiling(float(row["used_length"])), []).append(row["path"])
            continue
        if row.get("kind") not in ("episode", "movie"):
            continue
        for f in _entry_files_of_row(row):
            key = files_of.get(f)
            if key:
                _ledger_note(_ledger_bundle(ledger, key, members.get(key) or ()), [f])
    # WARNING: replay_rows aired after from_abs (a pass that plans the block on air again from its start): the plan's draws that come to them again are let through once, so the part of the block that aired is drawn as it aired and only what comes after now follows the round.
    for row in replay_rows or ():
        if row.get("kind") not in ("episode", "movie"):
            continue
        for f in _entry_files_of_row(row):
            key = files_of.get(f)
            if key:
                _ledger_bundle(ledger, key, members.get(key) or ())["replay"].append(f)
    return ledger


def holiday_record(cut_abs, ledger=None):
    """The HUB's record a holiday day's cycles draw from, cut at the broadcast second cut_abs (where the first cycle to build starts): every row that aired before it, counted once (no row is let through again, as a block worked out again from its start would), and each cycle drawn after it counts its own draws; None when no HUB record is in use, so the holiday draws as it did on its own. The scheduler and the look-ahead both take it, so they draw the same files."""
    # WARNING: owner 2026-12-27 ("lets finish updating the Holiday option to play correctly and get all its info the same way a regular channel does. it should pull from the pipeline vs have its own setup"; "make sure it still does its specific job"): a holiday day still builds its own cycles from its own saved holiday state; which files they take follows the HUB's record, as every other block's do.
    ledger = _current_ledger() if ledger is None else ledger
    if ledger is None or ledger.get("abs_minus_epoch") is None:
        return None
    cut_epoch = float(cut_abs) - float(ledger["abs_minus_epoch"])
    rows = [r for r in ledger.get("rows") or () if float(r.get("planned_start") or 0.0) < cut_epoch - 0.5
            and str(r.get("state") or "aired") in ("aired", "airing")]
    return bundle_ledger_from_rows(rows, ledger.get("bundle_map"), cut_abs, active=True, abs_minus_epoch=ledger["abs_minus_epoch"])


def holiday_record_note(record, entries):
    """Counts timeline entries in a holiday record as placed (the rest of the cycle on air, which the look-ahead has not seen air yet): a show's files in its bundle, a commercial in its length bundle's lap, as the HUB's rows would count them."""
    if record is None:
        return
    files_of = (record.get("bundle_map") or {}).get("files") or {}
    members = (record.get("bundle_map") or {}).get("members") or {}
    for e in entries:
        if not isinstance(e, dict) or not e.get("path"):
            continue
        if e.get("is_commercial"):
            if e.get("duration"):
                record.setdefault("ads", {}).setdefault(commercial_bundle_ceiling(float(e["duration"])), []).append(e["path"])
            continue
        for f in _entry_files_of_row({"path": e["path"], "guide_entry": e}):
            key = files_of.get(f)
            if key:
                _ledger_note(_ledger_bundle(record, key, members.get(key) or ()), [f])


def _ledger_bundle(ledger, key, files):
    b = ledger["bundles"].get(key)
    if b is None:
        b = ledger["bundles"][key] = {"files": set(files), "done": [], "done_set": set(), "last": None, "held": set(), "front_left": 0, "replay": []}
    elif files:
        b["files"] |= set(files)
    return b


def _ledger_note(b, files):
    """Counts files as aired or placed in the bundle's round; when every file of the bundle is in it, a new round begins and the last RANDOM_REPEAT_HOLD_BACK_PERCENT are held from its front (NEW_ROUND_HELD_START_PERCENT)."""
    for f in files:
        if f in b["replay"]:
            b["replay"].remove(f)
        if b["front_left"] > 0:
            b["front_left"] -= 1
        if f not in b["done_set"]:
            b["done"].append(f)
            b["done_set"].add(f)
        b["last"] = f
        if b["files"] and b["files"] <= b["done_set"]:
            n = len(b["files"])
            b["held"] = set(b["done"][-repeat_hold_back(n):]) if repeat_hold_back(n) else set()
            b["front_left"] = max(1, -(-n * NEW_ROUND_HELD_START_PERCENT // 100)) if b["held"] else 0
            b["done"], b["done_set"] = [], set()


@contextlib.contextmanager
def drawing_from_hub_bundles(ledger):
    """While a channel is planned: its draws follow the HUB's bundles (bundle_ledger_from_rows) from the ledger's from_abs on."""
    before = getattr(_bundle_ledger, "value", None)
    _bundle_ledger.value = ledger
    try:
        yield
    finally:
        _bundle_ledger.value = before


def _current_ledger():
    """The ledger of the plan being worked out, built on first use when it was given as a function (so a scheduler call that draws nothing reads nothing)."""
    ledger = getattr(_bundle_ledger, "value", None)
    if callable(ledger):
        try:
            ledger = ledger()
        except Exception as error:
            _log_swallowed("_current_ledger: reading the HUB's bundles", error)
            ledger = None
        _bundle_ledger.value = ledger
    return ledger


def _ledger_at(abs_second):
    """Called as the plan reaches each part of a block: the ledger counts from its from_abs on."""
    ledger = _current_ledger()
    if ledger is not None:
        ledger["active"] = float(abs_second) >= ledger["from_abs"] - 0.5


def _ledger_ads(ceiling, pool_paths):
    """For a commercial length bundle while a plan follows the HUB: (the commercials aired or placed in its current lap, in order; the latest aired, for the hold-back), or None when no ledger counts."""
    ledger = _current_ledger()
    if ledger is None or not ledger.get("active"):
        return None
    pool = set(pool_paths)
    lap, before = [], []
    for p in ledger.setdefault("ads", {}).get(ceiling, []):
        if p not in pool:
            continue
        if pool and pool <= set(lap):
            before, lap = lap, []
        if p not in lap:
            lap.append(p)
    if pool and pool <= set(lap):
        before, lap = lap, []
    return lap, (before + lap)[-RANDOM_REPEAT_HOLD_BACK:]


def _ledger_ad_taken(ceiling, path):
    ledger = _current_ledger()
    if ledger is not None and ledger.get("active"):
        ledger.setdefault("ads", {}).setdefault(ceiling, []).append(path)


def _ledger_pause():
    """Stops the ledger counting while the plan works out positions again for a lineup it already drew (its draws were counted once); returns what to give _ledger_resume."""
    ledger = _current_ledger()
    if ledger is None:
        return None
    was = ledger.get("active")
    ledger["active"] = False
    return was


def _ledger_resume(was):
    ledger = getattr(_bundle_ledger, "value", None)
    if ledger is not None and was is not None:
        ledger["active"] = was


def _active_bundle(key, entries_files):
    ledger = _current_ledger()
    if ledger is None or not ledger.get("active") or not key:
        return None
    return _ledger_bundle(ledger, key, [f for fs in entries_files for f in fs])


def _bundle_choice(b, index, current, entry_files, n):
    """The entry a draw takes under the HUB's bundle: the drawn one unless it already aired or stands in the round (or is one of the last round's held back while the new round's front fills); then the first in the bag that did not, and the drawn one goes back to the bag's end."""
    def _done(i):
        return any(f in b["done_set"] for f in entry_files[i])

    def _held(i):
        return b["front_left"] > 0 and any(f in b["held"] for f in entry_files[i])

    if b["replay"] and all(f in b["replay"] for f in entry_files[index]):
        return index, current
    if not (_done(index) or _held(index)):
        return index, current
    bag = list(current["bag"])
    alt = next((i for i in bag if not _done(i) and not _held(i)), None)
    if alt is None:
        alt = next((i for i in range(n) if i != index and not _done(i) and not _held(i)), None)
    if alt is None:
        alt = next((i for i in range(n) if i != index and not _done(i)), None)
    if alt is None:
        return index, current
    bag = [i for i in bag if i != alt] + ([index] if index not in bag else [])
    recent = list(current["recent"])
    if recent and recent[-1] == index:
        recent[-1] = alt
    return alt, dict(current, bag=bag, last=alt, recent=recent)


def draw_from_shuffle_bag_by_file(state, entries, count, seed_prefix, hold_back=None, hold_new_pass=False, bundle=None):
    """Draws `count` entries from a show's (or the movie list's) shuffle bag saved by file; with hold_new_pass set, nothing is drawn once every entry of the pass has aired; returns (entries, the new saved bag)."""
    # WARNING: hold_new_pass is set while files of the show are not scanned, so a new pass cannot start before each of them has aired once.
    if not entries:
        return [], state
    keys, entry_files = _bag_keys_and_files(entries)
    n = len(entries)
    bag_state = _bag_with_joiners(_bag_state_from_saved(state, keys, entry_files), keys, entry_files, seed_prefix)
    index_of = {key: i for i, key in enumerate(keys)}
    current = {"bag": [index_of[k] for k in bag_state["bag"]], "cycle": bag_state["cycle"],
               "last": index_of.get(bag_state["last"]),
               "recent": [index_of[k] for k in bag_state["recent"]]}
    drawn = list(bag_state["drawn"])
    picked = []
    guard = 0
    while len(picked) < count and guard < 4 * (n + count) + 8:
        guard += 1
        if hold_new_pass and not current["bag"] and current["cycle"] > 0:
            break
        cycle_before = current["cycle"]
        (index,), current = _draw_from_shuffle_bag(current, n, 1, seed_prefix, hold_back)
        if current["cycle"] != cycle_before:
            drawn = []
        _b = _active_bundle(bundle, entry_files)
        if _b is not None and n > 1:
            index, current = _bundle_choice(_b, index, current, entry_files, n)
            _ledger_note(_b, entry_files[index])
        if n == 1 and current["cycle"] < 1:
            current = dict(current, cycle=1)
        part = entries[index] if n == 1 else _unaired_part(entries[index], entry_files[index], drawn)
        if part is None:
            continue
        drawn.extend(f for f in entry_files[index] if f not in drawn)
        picked.append(part)
    new_state = {"v": RANDOM_STATE_VERSION,
                 "bag": [keys[i] for i in current["bag"]], "cycle": current["cycle"],
                 "last": keys[current["last"]] if current["last"] is not None else None,
                 "recent": [keys[i] for i in current["recent"]], "drawn": drawn}
    return picked, new_state


RANDOM_SHORT_PAIRS_STATE_VERSION = "short-pairs-1"


def _short_pairs_state(state, paths, seed_prefix):
    """The saved round of a random show that pairs its short episodes, cleaned of files that left; a round saved by the shuffle bag is carried over with the files it already aired."""
    path_set = set(paths)
    if isinstance(state, dict) and state.get("v") == RANDOM_SHORT_PAIRS_STATE_VERSION:
        round_left = [p for p in state.get("pass", []) if p in path_set]
        aired = [p for p in state.get("aired", []) if p in path_set]
        carry = state.get("carry") if state.get("carry") in path_set else None
        cycle = int(state.get("cycle", 0) or 0)
        last = state.get("last") if state.get("last") in path_set else None
        if cycle > 0:
            round_left += [p for p in paths if p not in round_left and p not in aired and p != carry]
        return {"pass": round_left, "aired": aired, "carry": carry, "cycle": cycle, "last": last}
    drawn = [f for f in (state.get("drawn") or []) if f in path_set] if isinstance(state, dict) and state.get("v") == RANDOM_STATE_VERSION else []
    cycle = int(state.get("cycle", 0) or 0) if isinstance(state, dict) else 0
    if cycle > 0 and drawn:
        round_left = [p for p in paths if p not in drawn]
        random.Random("%s:carried-round" % seed_prefix).shuffle(round_left)
        return {"pass": round_left, "aired": drawn, "carry": None, "cycle": cycle, "last": drawn[-1]}
    return {"pass": [], "aired": [], "carry": None, "cycle": 0, "last": None}


def draw_random_short_pairs(state, episodes, count, seed_prefix, threshold_seconds, hold_new_pass=False, bundle=None):
    """Draws `count` entries of a random show whose short episodes air two at a time: each round is a shuffle of the show's files; a short one is paired with a random short one still unaired this round; the short one left with no partner is skipped, counts as aired for this round and opens the next round with a random partner; returns (entries, the new saved round)."""
    # WARNING: a short episode never airs alone while the show has another short one; with hold_new_pass set (files not scanned yet) no new round starts.
    by_path = {}
    for ep in episodes or []:
        by_path.setdefault(_episode_path(ep), ep)
    paths = list(by_path)
    if not paths:
        return [], state
    short = {p for p in paths if _episode_duration(by_path[p]) < threshold_seconds}
    st = _short_pairs_state(state, paths, seed_prefix)

    def _new_round():
        st["cycle"] += 1
        order = list(paths)
        rng = random.Random("%s:%d" % (seed_prefix, st["cycle"]))
        rng.shuffle(order)
        # WARNING: owner 2026-12-26: "A new round ... keeps the last 10% of the round before away from its front and is randomly spread into the other 90% of the scheduled media" (as _draw_from_shuffle_bag does).
        _hold = repeat_hold_back(len(order))
        _held = set((st["aired"] or [])[-_hold:]) if _hold else set()
        if _held and len(_held) < len(order):
            _others = [p for p in order if p not in _held]
            _front = min(len(_others), max(1, -(-len(order) * NEW_ROUND_HELD_START_PERCENT // 100)))
            _tail = _others[_front:] + [p for p in order if p in _held]
            rng.shuffle(_tail)
            order = _others[:_front] + _tail
        elif len(order) > 1 and order[0] == st["last"]:
            order.append(order.pop(0))
        st["pass"], st["aired"] = order, []

    _b = None

    def _hub_choice(path, among):
        """The HUB's bundle decides (as _bundle_choice): a file that aired or stands in the round, or one of the last round's held back while the front fills, gives way to the first in among that did not."""
        if _b is None:
            return path
        def _no(p):
            if p in _b["replay"]:
                return False
            return p in _b["done_set"] or (_b["front_left"] > 0 and p in _b["held"])
        if not _no(path):
            return path
        alt = next((p for p in among if p != path and not _no(p)), None)
        if alt is None:
            alt = next((p for p in paths if p != path and not _no(p)), None)
        return path if alt is None else alt

    picked = []
    guard = 0
    while len(picked) < count and guard < 4 * (len(paths) + count) + 8:
        guard += 1
        if not st["pass"]:
            if hold_new_pass and st["cycle"] > 0:
                break
            _new_round()
            if st["carry"]:
                first = st["carry"]
                st["carry"] = None
                if first in st["pass"]:
                    st["pass"].remove(first)
            else:
                first = st["pass"].pop(0)
        else:
            first = st["pass"].pop(0)
        _b = _active_bundle(bundle, [[p] for p in paths])
        _chosen = _hub_choice(first, st["pass"])
        if _chosen != first:
            if _chosen in st["pass"]:
                st["pass"].remove(_chosen)
            st["pass"].append(first)
            first = _chosen
        if first not in short or len(short) < 2:
            picked.append(by_path[first])
            st["aired"].append(first)
            st["last"] = first
            if _b is not None:
                _ledger_note(_b, [first])
            continue
        partner = next((p for p in st["pass"] if p in short and (_b is None or _hub_choice(p, ()) == p)), None)
        if partner is None:
            partner = next((p for p in st["pass"] if p in short), None)
        if partner is None:
            st["carry"] = first
            continue
        st["pass"].remove(partner)
        picked.append(_build_pair_track(by_path[first], by_path[partner]))
        st["aired"].extend([first, partner])
        st["last"] = partner
        if _b is not None:
            _ledger_note(_b, [first, partner])
    return picked, {"v": RANDOM_SHORT_PAIRS_STATE_VERSION, "pass": st["pass"], "aired": st["aired"],
                    "carry": st["carry"], "cycle": st["cycle"], "last": st["last"]}


def random_bag_entry_indices(show_pos, show_name, entries, channel_id=None):
    """The indexes of the entries still in a random show's bag, read the way a draw reads it."""
    keys, entry_files = _bag_keys_and_files(entries)
    state = show_pos.get(stable_series_id(show_name, channel_id), show_pos.get(show_name))
    bag_state = _bag_with_joiners(_bag_state_from_saved(state, keys, entry_files), keys, entry_files,
                                  f"swap:{show_name}")
    in_bag = set(bag_state["bag"])
    drawn = set(bag_state["drawn"])
    return [i for i, key in enumerate(keys)
            if key in in_bag and not any(f in drawn for f in entry_files[i])]


def random_last_entry(state, entries):
    """The entry that aired last according to a saved bag (by file, or an old list number); None when unknown."""
    keys, _files = _bag_keys_and_files(entries)
    last = state.get("last") if isinstance(state, dict) else (state if _is_list_number(state) else None)
    if isinstance(last, str):
        return entries[keys.index(last)] if last in keys else None
    if _is_list_number(last) and 0 <= last < len(entries):
        return entries[last]
    return None


def _rotation_take_random(show_pos, name, count, eps, day_seed, hold_new_pass=False,
                          state_key=None):
    """Draw from a file-anchored bag while keeping each channel's movie bag separate."""
    if not eps:
        return []
    key = state_key or name
    saved = show_pos.get(key)
    if saved is None and key != name:
        saved = show_pos.get(name)
    picked, show_pos[key] = draw_from_shuffle_bag_by_file(
        saved, eps, count, f"{day_seed}:{name}", hold_new_pass=hold_new_pass,
        bundle=MOVIE_BUNDLE_KEY if name == MOVIE_ROTATION_KEY else _normalize_show_key(name))
    if key != name and name in show_pos:
        del show_pos[name]
    return picked


def _movie_slot_count(movie_pool, block_duration_seconds, series_total_episodes,
                      scheduling_mode, series_total_runtime_seconds=None):
    if not movie_pool or block_duration_seconds is None or block_duration_seconds <= 0:
        return 0

    durations = [t.get("duration", 0) for t in movie_pool if isinstance(t, dict) and t.get("duration", 0) > 0]
    avg_dur = (sum(durations) / len(durations)) if durations else _MOVIE_DURATION_FALLBACK_SECONDS
    avg_dur = max(avg_dur, 60)

    budget = _movie_runtime_budget(
        movie_pool, block_duration_seconds, series_total_episodes,
        series_total_runtime_seconds,
    )

    n_pick = max(1, round(budget / avg_dur))
    n_pick = min(n_pick, len(movie_pool))

    if scheduling_mode == "two_slots" and 1 < n_pick < len(movie_pool) and n_pick % 2:
        n_pick += 1
    elif scheduling_mode == "two_slots" and n_pick % 2 and n_pick == len(movie_pool) and n_pick > 1:
        n_pick -= 1

    return n_pick


def _place_movies_in_block(video_tracks, picked_movies, day_seed, movie_heavy,
                            scheduling_mode="random_slots"):
    if not picked_movies:
        return video_tracks

    if scheduling_mode == "two_slots" and len(picked_movies) > 1:
        units = [picked_movies[i:i + 2] for i in range(0, len(picked_movies), 2)]
    else:
        units = [[m] for m in picked_movies]

    result = list(video_tracks)

    if not result:
        return [item for unit in units for item in unit]

    series_runtime = sum(
        float(item.get("duration", 0) or 0)
        for item in result if isinstance(item, dict)
    )
    if series_runtime <= 0:
        series_runtime = float(len(result))
    used_idxs = []
    for i, u in enumerate(units):
        target = series_runtime * (i + 1) / float(len(units) + 1)
        elapsed = 0.0
        idx = len(result)
        for candidate, item in enumerate(result):
            elapsed += float(item.get("duration", 0) or 0) \
                if isinstance(item, dict) else 1.0
            if elapsed >= target:
                idx = candidate + 1
                break
        guard = 0
        while (idx in used_idxs or (idx - 1) in used_idxs) and guard < len(result) + 2:
            idx += 1
            guard += 1
        idx = min(idx, len(result))
        used_idxs.append(idx)
        result[idx:idx] = u

    return result


# ============================================================================
# SECTION: Files not scanned yet
# ============================================================================


def _episode_sort_key(ep):
    """The order a show's episode list keeps: season, episode, then the natural file name."""
    return (ep.get("_season_number", 0), episode_order_value(ep.get("_episode_number", 0)), _natural_ep_key(ep))


def group_pending_tracks(pending_tracks, show_names, show_episodes):
    """Ties the files that are not scanned yet to their shows: returns (pending episodes by show name, True when a movie is pending); a pending file of a show with no scanned episode is not placed."""
    by_show = {}
    movie_pending = False
    if not pending_tracks:
        return by_show, movie_pending
    key_to_show = {_normalize_show_key(sn): sn for sn in show_names}
    episode_files = []
    for track in pending_tracks:
        if is_movie_track(track) and not is_season_movie(track):
            movie_pending = True
        else:
            episode_files.append(track)
    _names, grouped = group_shows_flexible(episode_files)
    # WARNING: owner logs 2026-12-18 (the server PC started on Static: "channel change to ch05 stuck for 11 s" in here): each show's known episodes are gathered
    # WARNING: once, not again for every pending file, which with thousands of files waiting for their scan took seconds on the playback thread.
    known_by_show = {}
    for _pending_name, items in grouped.items():
        for item in items:
            show = key_to_show.get(item.get("_series_key"))
            if show is None:
                continue
            known_ids = known_by_show.get(show)
            if known_ids is None:
                known_ids = known_by_show[show] = {(ep.get("_season_number", 0), ep.get("_episode_number", 0))
                                                   for ep in show_episodes.get(show, []) if isinstance(ep, dict)}
            if item.get("_episode_number") and (item.get("_season_number", 0), item["_episode_number"]) in known_ids:
                continue
            by_show.setdefault(show, []).append(item)
    return by_show, movie_pending


def _drop_parts_of_pending_movies(raw_tracks, pending_tracks):
    """Leaves out a movie's known part while its other part is not scanned yet, so neither part is placed."""
    bases = set()
    for track in pending_tracks or []:
        info = _movie_part_info(track)
        if info is not None:
            bases.add(info[0])
    if not bases:
        return raw_tracks
    kept = []
    for track in raw_tracks:
        info = _movie_part_info(track)
        if info is not None and info[0] in bases:
            continue
        kept.append(track)
    return kept


# ============================================================================
# SECTION: Show rotation
# ============================================================================






def build_show_rotation(raw_tracks, scheduling_mode, show_pos, day_seed, pair_threshold_seconds=900,
                         movie_threshold_seconds=MOVIE_LENGTH_THRESHOLD_SECONDS,
                         movies_per_block=MOVIES_PER_BLOCK,
                         episode_order_mode="sequential",
                         fixed_show_order=None,
                         block_duration_seconds=None,
                         channel_id=None,
                         order_seed=None,
                         pending_tracks=None,
                         entry_limits=None):
    import random as _random

    show_pos = dict(show_pos or {})
    raw_tracks = _drop_parts_of_pending_movies(raw_tracks, pending_tracks)
    movie_pool, show_names, show_episodes = split_movies_and_series(raw_tracks, movie_threshold_seconds, channel_id=channel_id)
    show_pos = migrate_show_positions(show_pos, show_names, channel_id)[0]
    pending_by_show, movie_pending = group_pending_tracks(pending_tracks, show_names, show_episodes)

    show_raw_episodes = dict(show_episodes)
    if pair_threshold_seconds > 0:
        show_episodes = {
            sn: pair_short_episodes(eps, threshold_seconds=pair_threshold_seconds)
            for sn, eps in show_episodes.items()
        }

    # WARNING: owner 2026-12-03: "seems like nothing but pokemon is airing. fix why ever it decided to repeat an movie"; films shorter than MOVIE_LENGTH_THRESHOLD_SECONDS in a folder such as "Pokemon Movies" were a series here, so the folder of 26 aired 2 films in a row every turn and Shrek 2 led straight into Shrek 3. A movie collection airs one film per turn, drawn from its shuffle bag (each film once a pass); how often its turn comes is still the share below.
    movie_shows = {sn for sn in show_names if is_movie_folder_show(show_raw_episodes.get(sn))}

    def _order_mode_for(show_name):
        return show_order_mode(show_name, show_raw_episodes.get(show_name), episode_order_mode)

    def _take_sequential(show_name, count, eps):
        state_key = stable_series_id(show_name, channel_id)
        stored = show_pos.get(state_key, show_pos.get(show_name, 0))
        known = show_raw_episodes.get(show_name) or []
        waiting = pending_by_show.get(show_name)
        _b = _active_bundle(_normalize_show_key(show_name), [_entry_row_files(e) for e in known if isinstance(e, dict)])
        if _b is not None and _b["last"] and not waiting and known:
            # WARNING: owner 2026-12-26: an in-order series goes on from the episode after the last one the HUB aired or holds, not from the planner's own saved place.
            _known_entries = pair_short_episodes(known, pair_threshold_seconds) if pair_threshold_seconds > 0 else known
            _at = next((i for i, e in enumerate(_known_entries) if isinstance(e, dict) and _b["last"] in _entry_row_files(e)), None)
            if _at is not None:
                stored = sequential_state_from_entry_index(known, _known_entries, (_at + 1) % len(_known_entries))
        if waiting:
            if state_key not in show_pos and show_name not in show_pos:
                stored = {"next": None, "owed": []}
            elif _is_list_number(stored) and known:
                known_entries = pair_short_episodes(known, pair_threshold_seconds) if pair_threshold_seconds > 0 else known
                stored = sequential_state_from_entry_index(known, known_entries, stored % len(known_entries))
            known = sorted(known + waiting, key=_episode_sort_key)
        out, show_pos[state_key] = take_sequential_entries(
            known, stored, count, pair_threshold_seconds,
            blocked=[_episode_path(w) for w in waiting] if waiting else None)
        if _b is not None:
            for _e in out:
                if isinstance(_e, dict):
                    _ledger_note(_b, _entry_row_files(_e))
        return out

    def _take_random(show_name, count, eps):
        state_key = stable_series_id(show_name, channel_id)
        state = show_pos.get(state_key, show_pos.get(show_name))
        raw = show_raw_episodes.get(show_name) or []
        if pair_threshold_seconds > 0 and sum(1 for ep in raw if _episode_duration(ep) < pair_threshold_seconds) >= 2:
            picked, show_pos[state_key] = draw_random_short_pairs(
                state, raw, count, f"{day_seed}:{show_name}", pair_threshold_seconds,
                hold_new_pass=bool(pending_by_show.get(show_name)), bundle=_normalize_show_key(show_name))
            return picked
        picked, show_pos[state_key] = draw_from_shuffle_bag_by_file(
            state, eps, count, f"{day_seed}:{show_name}", hold_new_pass=bool(pending_by_show.get(show_name)),
            bundle=_normalize_show_key(show_name))
        return picked

    def _limited(key, count):
        """Returns count, or with entry_limits set the most entries key may take (0 when key is not listed)."""
        if entry_limits is None:
            return count
        return max(0, min(count, int(entry_limits.get(key, 0) or 0)))

    _ended_series = []

    def _series_ended(show_name, taken_entries, random_mode):
        """True when this take aired the last episode of the series' pass: in order, its last episode; random, nothing left in its round."""
        if show_name in movie_shows or not taken_entries:
            return False
        if random_mode:
            state = show_pos.get(stable_series_id(show_name, channel_id))
            if not isinstance(state, dict):
                return False
            left = state.get("bag") if "bag" in state else state.get("pass")
            return isinstance(left, list) and not left and int(state.get("cycle", 0) or 0) >= 1
        known = sorted((show_raw_episodes.get(show_name) or []) + (pending_by_show.get(show_name) or []), key=_episode_sort_key)
        if not known:
            return False
        last = _episode_path(known[-1])
        for entry in taken_entries:
            if isinstance(entry, dict) and last in (entry.get("path"), entry.get("pair_ep1_path"), entry.get("pair_ep2_path")):
                return True
        return False

    def _take(show_name, count):
        eps = show_episodes.get(show_name) or []
        if not eps:
            return []
        count = _limited(show_name, count)
        if entry_limits is not None and count <= 0:
            return []
        _random_mode = _order_mode_for(show_name) == "random"
        if _random_mode:
            taken_entries = _take_random(show_name, count, eps)
        else:
            taken_entries = _take_sequential(show_name, count, eps)
        if _series_ended(show_name, taken_entries, _random_mode):
            _ended_series.append(show_name)
        shortfall = count - len(taken_entries)
        fairness_now = show_pos.get("__FAIRNESS__")
        if shortfall > 0 and isinstance(fairness_now, dict) and isinstance(fairness_now.get("used"), dict):
            used_now = fairness_now["used"]
            if show_name in used_now:
                used_now[show_name] = max(0, int(used_now[show_name] or 0) - shortfall)
        return taken_entries

    def _fair_show_size(show_name):
        """Returns a show's size for the fairness step: its placed entries plus its files not scanned yet, never below 1."""
        return max(1, len(show_episodes.get(show_name) or []) + len(pending_by_show.get(show_name) or []))

    def _fair_show_order(order, requested_counts, ended_last=None):
        """Skip over-visited small shows without creating empty schedules."""
        fairness = show_pos.get("__FAIRNESS__")
        if not isinstance(fairness, dict):
            fairness = {}
        usage = fairness.get("used", {})
        if not isinstance(usage, dict):
            usage = {}
        run = int(fairness.get("run", 0) or 0) + 1
        fairness["run"] = run

        usable = [sn for sn in order if show_episodes.get(sn)]
        if len(usable) <= 1:
            show_pos["__FAIRNESS__"] = {"run": run, "used": usage}
            return usable

        # WARNING: owner 2026-12-01: "it has to be smart enough to take the total amount of media and then from there make those decisions"; each show's share of the channel is its episode count to the power SHOW_SHARE_POWER over every show's, so a small show gets rarer as more media is added and is never held to a fixed limit. The old median rule let The Walking Dead (177 episodes) run alone for 14 rounds and then gave every show equal turns.
        if fairness.get("rule") != SHOW_SHARE_RULE:
            usage = {}
            fairness["rule"] = SHOW_SHARE_RULE
        weight = {sn: float(_fair_show_size(sn)) ** SHOW_SHARE_POWER for sn in usable}
        ratio = {sn: float(usage[sn] or 0) / weight[sn] for sn in usable if sn in usage}
        lowest = min(ratio.values()) if ratio else 0.0
        for sn in usable:
            if sn not in usage:
                # WARNING: a show that joins the channel starts level with the show furthest behind, so it does not play back to back until it catches up.
                usage[sn] = int(round(lowest * weight[sn]))
                ratio[sn] = usage[sn] / weight[sn]
        lowest = min(ratio.values())
        one_run = max(requested_counts.get(sn, 1) / weight[sn] for sn in usable)
        eligible = [sn for sn in usable if ratio[sn] < lowest + one_run - 1e-9]
        if eligible == [ended_last]:
            # WARNING: the series that ended the last round never opens the next one alone, or its two runs join into more than RANDOM_MAX_EPISODES_IN_A_ROW in a row; the show furthest behind of the others airs first.
            eligible.append(min((sn for sn in usable if sn != ended_last), key=lambda sn: ratio[sn]))

        if not eligible:
            eligible = usable

        for sn in eligible:
            usage[sn] = int(usage.get(sn, 0) or 0) + _limited(sn, requested_counts.get(sn, 1))
        fairness["used"] = usage
        show_pos["__FAIRNESS__"] = fairness
        return [sn for sn in order if sn in set(eligible)]

    def _random_run_entries(show_name, count):
        """The entries one Random run of a show may take so it airs at most RANDOM_MAX_EPISODES_IN_A_ROW episodes: a show whose short episodes air as pairs takes as many entries as fit when every entry is a pair."""
        _pairs_possible = any(isinstance(e, dict) and e.get("is_pair") for e in (show_episodes.get(show_name) or [])) or (
            pair_threshold_seconds > 0 and sum(1 for ep in (show_raw_episodes.get(show_name) or []) if _episode_duration(ep) < pair_threshold_seconds) >= 2)
        return max(1, min(count, RANDOM_MAX_EPISODES_IN_A_ROW // 2 if _pairs_possible else RANDOM_MAX_EPISODES_IN_A_ROW))

    def _note_last_run(lineup):
        """Saves which series ends this round and how many of its episodes air in a row at the end, so the next round does not run on from it."""
        series_of = {_episode_path(ep): sn for sn, eps in show_raw_episodes.items() for ep in eps}
        last_show, episodes = None, 0
        for path in reversed(lineup_paths(lineup)):
            sn = series_of.get(path)
            if sn is None or (last_show is not None and sn != last_show):
                break
            last_show, episodes = sn, episodes + 1
        fairness = show_pos.get("__FAIRNESS__")
        if isinstance(fairness, dict):
            fairness["last_run"] = {"show": last_show, "episodes": episodes}

    video_tracks = []

    # WARNING: owner 2026-12-22 ("when a series ends, it should find a new spot in the lineup before it restarts the series"): movies get a new random order each time they have all aired, so a series that has aired all its episodes moves to a new random spot in the block's show order before it starts again; the order as moved is kept with the show positions, per block (its order seed).
    _moved_orders = show_pos.get(SHOW_ORDER_MOVED_KEY) if isinstance(show_pos.get(SHOW_ORDER_MOVED_KEY), dict) else {}
    _moved_key = None if order_seed is None else str(order_seed)
    _moved = _moved_orders.get(_moved_key) if _moved_key is not None else None
    _base_order = None
    if isinstance(_moved, list) and _moved:
        _base_order = list(fixed_show_order) if fixed_show_order else None
        fixed_show_order = _moved

    if fixed_show_order:
        _known = set(show_names)
        order = [sn for sn in fixed_show_order if sn in _known]
        _placed = set(order)
        # WARNING: owner 2026-11-23: a show that joins a saved order (its files were scanned after the order was saved) goes in at a seeded random place, never in name order, or a new channel's later shows air alphabetically.
        # WARNING: owner 2026-12-02 ("if you add more media, it needs to find its place not just be stacked at the end"): each joiner goes in at a seeded random place among the shows after the first (which opens the round), never all at the end.
        _joiners = sorted(sn for sn in show_names if sn not in _placed)
        _join_rng = _random.Random("%s:joiners" % (order_seed if order_seed is not None else day_seed))
        _join_rng.shuffle(_joiners)
        for _joiner in _joiners:
            order.insert(_join_rng.randint(min(1, len(order)), len(order)), _joiner)
    else:
        rng = _random.Random(order_seed if order_seed is not None else day_seed)
        order = list(show_names)
        rng.shuffle(order)
    # WARNING: the order returned is the block's saved order (fixed_show_order, or the first shuffle), never the moved one: the moved order lives only in the show positions, so every path that saves the returned order saves the same thing.
    show_order_used = list(_base_order) if _base_order is not None else order

    def _opened_by_another(fair, ended_last):
        """The round's show order with the series that ended the last round moved from the front to the end, when another series can open it."""
        if fair and ended_last == fair[0] and len(fair) > 1:
            return fair[1:] + fair[:1]
        return fair

    if scheduling_mode in ("one_slot", "two_slots"):
        # WARNING: owner 2026-12-15 ("fix those other two slots"): as in Random, the series that ended the last round (any block of the channel) never opens the next one, so one-slot and two-slot channels do not run one series into itself.
        if scheduling_mode == "one_slot":
            requested_counts = {sn: 1 for sn in order}
        else:
            requested_counts = {sn: min(2, len(show_episodes.get(sn) or [])) for sn in order}
        _ended_last = ((show_pos.get("__FAIRNESS__") or {}).get("last_run") or {}).get("show")
        for sn in _opened_by_another(_fair_show_order(order, requested_counts, _ended_last), _ended_last):
            video_tracks.extend(_take(sn, requested_counts[sn]))
        _note_last_run(video_tracks)

    else:
        _slot_counts = {sn: len(eps_list)
                        for sn, eps_list in show_episodes.items()}
        requested_counts = {}
        for sn in order:
            slot_len = _slot_counts.get(sn, 0)
            # WARNING: owner 2026-12-01: a show's run per turn follows its own episode count (not seasons): SHOW_RUN_TWO_FROM episodes or more air 2 in a row, SHOW_RUN_THREE_FROM or more 3; how often its turn comes is the share above.
            requested_counts[sn] = (1 if sn in movie_shows else _random_run_entries(sn, max(1, min(slot_len, 3 if slot_len >= SHOW_RUN_THREE_FROM else 2 if slot_len >= SHOW_RUN_TWO_FROM else 1)))) \
                if slot_len else 0
        _last_run = (show_pos.get("__FAIRNESS__") or {}).get("last_run") or {}
        # WARNING: owner 2026-11-25: the series that ended the last round never opens the next one, or its two runs join into more than RANDOM_MAX_EPISODES_IN_A_ROW episodes in a row.
        _fair = _opened_by_another(_fair_show_order(order, requested_counts, _last_run.get("show")), _last_run.get("show"))
        for sn in _fair:
            eps = show_episodes.get(sn) or []
            if not eps:
                continue
            run_slots = requested_counts[sn]
            video_tracks.extend(_take(sn, run_slots))
        _note_last_run(video_tracks)


    if _ended_series and _moved_key is not None and len(order) > 1:
        _new_order = list(order)
        for _sn in _ended_series:
            if _sn not in _new_order:
                continue
            _new_order.remove(_sn)
            _move_rng = _random.Random("%s:%s:moved:%d" % (_moved_key, _sn, day_seed))
            _new_order.insert(_move_rng.randint(0, len(_new_order)), _sn)
        _moved_orders = dict(_moved_orders)
        _moved_orders[_moved_key] = _new_order
        show_pos[SHOW_ORDER_MOVED_KEY] = _moved_orders

    if movie_pool:
        series_total = sum(len(v) for v in show_episodes.values())
        series_runtime = sum(
            (ep.get("duration", 0) if isinstance(ep, dict) else 0)
            for eps in show_episodes.values()
            for ep in eps
        )
        _bds = block_duration_seconds if block_duration_seconds else max(movies_per_block, 1) * 4 * 3600
        n_movie_pick = _movie_slot_count(
            movie_pool, _bds, series_total, scheduling_mode,
            series_total_runtime_seconds=series_runtime,
        )
        n_movie_pick = _limited(MOVIE_ROTATION_KEY, n_movie_pick)
        _ordered_pool = sorted(movie_pool, key=lambda t: t.get("path", ""))
        _movie_seed = order_seed if (order_seed is not None and show_pos.get(MOVIE_ROTATION_KEY) is None) else day_seed
        _movie_state_key = stable_series_id(MOVIE_ROTATION_KEY, channel_id) if channel_id is not None else MOVIE_ROTATION_KEY
        if entry_limits is not None and n_movie_pick <= 0:
            picked_movies = []
        else:
            picked_movies = _rotation_take_random(
                show_pos, MOVIE_ROTATION_KEY, n_movie_pick, _ordered_pool, _movie_seed,
                hold_new_pass=movie_pending, state_key=_movie_state_key,
            )
        picked_movies = list(picked_movies[:max(0, n_movie_pick)])
        movie_heavy = (series_total == 0) or (len(movie_pool) > MOVIE_HEAVY_RATIO * series_total)
        video_tracks = _place_movies_in_block(video_tracks, picked_movies, day_seed, movie_heavy,
                                               scheduling_mode=scheduling_mode)

    if pair_threshold_seconds > 0:
        video_tracks = _bring_lone_shorts_together(video_tracks, show_episodes)
    return video_tracks, show_pos, show_order_used


def _bring_lone_shorts_together(lineup, show_episodes):
    """The lineup with each lone short followed by the next lone short of the lineup, so the timeline airs the two together as Shorts; a short is moved up only past entries of other series, so no series airs an episode out of order."""
    # WARNING: owner 2026-11-23: "any 2 different shorts get paired and played with no commercials between them"; only the order changes, never which entries the lineup holds, so the saved positions and a rebuild from them count the same entries.
    def _lone(track):
        return (isinstance(track, dict) and not track.get("is_pair") and not track.get("is_bundle")
                and 0 < float(track.get("duration", 0) or 0) <= SHORT_SHOW_MAX_SECONDS)

    series_of = {}
    for show_name, episodes in (show_episodes or {}).items():
        for episode in episodes:
            series_of[_episode_path(episode)] = show_name
    out = list(lineup or [])
    i = 0
    while i < len(out):
        if not _lone(out[i]) or (i + 1 < len(out) and _lone(out[i + 1])):
            i += 2 if _lone(out[i]) else 1
            continue
        for j in range(i + 2, len(out)):
            if not _lone(out[j]) or out[j].get("path") == out[i].get("path"):
                continue
            own = series_of.get(out[j].get("path"))
            if any(series_of.get(p) == own for k in range(i + 1, j) for p in lineup_paths([out[k]])):
                continue
            out.insert(i + 1, out.pop(j))
            break
        i += 2
    return out


# WARNING: the show positions' key under which each block's show order is kept once a series that ended has moved in it (owner 2026-12-22).
SHOW_ORDER_MOVED_KEY = "__SHOW_ORDER_MOVED__"


def build_block_rotation(raw_tracks, ch_info, show_pos, day_seed, block_duration_seconds,
                         channel_id, fixed_show_order, order_seed, pending_tracks=None,
                         entry_limits=None):
    """build_show_rotation for one block of a channel, with the channel's scheduling mode, pairing threshold and episode order taken from its settings; returns (lineup, show positions, show order)."""
    return build_show_rotation(
        raw_tracks, ch_info.get("scheduling_mode", "random_slots"), show_pos, day_seed,
        pair_threshold_seconds=max(0, ch_info.get("pair_threshold_minutes", 15)) * 60,
        episode_order_mode=ch_info.get("episode_order_mode", "sequential"),
        fixed_show_order=fixed_show_order,
        block_duration_seconds=block_duration_seconds,
        channel_id=channel_id,
        order_seed=order_seed,
        pending_tracks=pending_tracks,
        entry_limits=entry_limits,
    )


# ============================================================================
# SECTION: First show of a channel's first media
# ============================================================================


def pick_first_show_lead(paths, episode_order_mode, seed):
    """The file a channel's first lineup opens with, drawn from the whole list whether its lengths are known or not: a series at random and its first episode (a random one when the series airs in random order), or a movie at random when the list holds no series; "" when the list holds nothing to air."""
    # WARNING: owner 2026-11-23: the first show followed the files whose lengths happened to be known (the alphabetically first ones an earlier scan reached), so every new channel opened on the same series and film.
    import random as _random
    rng = _random.Random("%s:lead" % seed)
    episodes = []
    others = []
    for path in sorted(set(str(p) for p in (paths or []) if p)):
        guess_class = _guess_class(path)[0]
        if guess_class == "commercial":
            continue
        # WARNING: owner log 2026-11-23: films in a folder such as "Family Movies/Cartoons" read as one series named after the folder, so the first film by name always led; only a file with an episode number counts as an episode here.
        is_episode = guess_class == "episode" and _flex_series_and_season({"path": path})[2] is not None
        (episodes if is_episode else others).append({"path": path})
    if episodes:
        _names, grouped = group_shows_flexible(episodes)
        names = sorted(name for name, eps in grouped.items() if eps)
        if names:
            name = names[rng.randrange(len(names))]
            eps = sorted(grouped[name], key=_episode_sort_key)
            mode = show_order_mode(name, eps, episode_order_mode)
            return _episode_path(eps[rng.randrange(len(eps))] if mode == "random" else eps[0])
    if others:
        return others[rng.randrange(len(others))]["path"]
    return ""


def seed_first_show_lead(raw_tracks, pending_tracks, show_pos, show_order_by_block, block_name, channel_id, lead_path, order_seed,
                         movie_threshold_seconds=MOVIE_LENGTH_THRESHOLD_SECONDS):
    """Puts a channel's first show at the head of its first lineup through the saved state the rotation reads: its series first in the block's show order, or a movie first in the movie bag when that bag is not saved yet. Returns "series", "movie", or None when the lead is in neither."""
    # WARNING: only saved state is changed, never the rotation itself, so every rebuild of the block from its start positions (guide, re-flavor, cut cycles) deals the same lineup.
    import random as _random
    lead_norm = os.path.normcase(os.path.normpath(str(lead_path or "")))
    if not lead_path:
        return None

    def _holds_lead(entry):
        return any(os.path.normcase(os.path.normpath(str(f or ""))) == lead_norm for f in _bag_entry_files(entry))

    raw_tracks = _drop_parts_of_pending_movies(raw_tracks, pending_tracks)
    movie_pool, show_names, show_episodes = split_movies_and_series(raw_tracks, movie_threshold_seconds, channel_id=channel_id)
    for show_name in show_names:
        if any(_holds_lead(ep) for ep in show_episodes.get(show_name) or []):
            saved = show_order_by_block.get(block_name) or []
            show_order_by_block[block_name] = [show_name] + [sn for sn in saved if sn != show_name]
            return "series"
    pool = sorted(movie_pool, key=lambda t: t.get("path", ""))
    lead_movie = next((m for m in pool if _holds_lead(m)), None)
    if lead_movie is None:
        return None
    state_key = stable_series_id(MOVIE_ROTATION_KEY, channel_id) if channel_id is not None else MOVIE_ROTATION_KEY
    if show_pos.get(state_key) is not None or show_pos.get(MOVIE_ROTATION_KEY) is not None:
        return None
    keys, _files = _bag_keys_and_files(pool)
    lead_key = keys[pool.index(lead_movie)]
    rest = [k for k in keys if k != lead_key]
    _random.Random("%s:%s:lead" % (order_seed, MOVIE_ROTATION_KEY)).shuffle(rest)
    show_pos[state_key] = {"v": RANDOM_STATE_VERSION, "bag": [lead_key] + rest, "cycle": 1,
                           "last": None, "recent": [], "drawn": []}
    return "movie"


# ============================================================================
# SECTION: Cut cycles
# ============================================================================


def aired_entry_limits(raw_tracks, lineup, aired_count, channel_id=None, pending_tracks=None,
                       movie_threshold_seconds=MOVIE_LENGTH_THRESHOLD_SECONDS):
    """Counts the first aired_count entries of a lineup per show name and for the movie list (MOVIE_ROTATION_KEY), the entry_limits of a rebuild; None when an entry belongs to no show or movie."""
    raw_tracks = _drop_parts_of_pending_movies(raw_tracks, pending_tracks)
    movie_pool, _show_names, show_episodes = split_movies_and_series(
        raw_tracks, movie_threshold_seconds, channel_id=channel_id)
    owner = {}
    for show_name, eps in show_episodes.items():
        for ep in eps:
            owner[_episode_path(ep)] = show_name
    for movie in movie_pool:
        owner[_episode_path(movie)] = MOVIE_ROTATION_KEY
    limits = {show_name: 0 for show_name in show_episodes}
    limits[MOVIE_ROTATION_KEY] = 0
    for entry in list(lineup or [])[:max(0, int(aired_count))]:
        paths = lineup_paths([entry])
        key = owner.get(paths[0]) if paths else None
        if key is None:
            return None
        limits[key] += 1
    return limits


def positions_after_aired_entries(raw_tracks, ch_info, start_pos, day_seed, block_duration_seconds,
                                  channel_id, fixed_show_order, order_seed, lineup, aired_count,
                                  pending_tracks=None):
    """The saved show positions after only the first aired_count entries of `lineup` have aired, rebuilt from start_pos (the positions the lineup was built from); None when an entry cannot be tied to its show."""
    # WARNING: start_pos must be a copy taken before the lineup was built; a build changes the fairness counters inside the positions it is given.
    import copy as _copy

    limits = aired_entry_limits(raw_tracks, lineup, aired_count, channel_id=channel_id,
                                pending_tracks=pending_tracks)
    if limits is None:
        return None
    _rebuilt, positions, _order = build_block_rotation(
        raw_tracks, ch_info, _copy.deepcopy(start_pos or {}), day_seed, block_duration_seconds,
        channel_id, fixed_show_order, order_seed, pending_tracks=pending_tracks,
        entry_limits=limits)
    return positions


def _entries_ended_before(timeline, position_seconds):
    """{lineup index: the whole length it aired with} for every entry of a cycle whose parts all ended by position_seconds of the cycle; a Shorts entry (two lineup entries in one) is left out."""
    index = -1
    ends, lengths, shorts = {}, {}, set()
    for item in timeline or []:
        if not isinstance(item, dict) or item.get("is_commercial"):
            continue
        seek = float(item.get("seek_offset", 0) or 0)
        if not seek:
            index += 2 if item.get("shorts") else 1
            if item.get("shorts"):
                shorts.update((index - 1, index))
        if index < 0:
            continue
        duration = float(item.get("duration", 0) or 0)
        ends[index] = max(ends.get(index, 0.0), float(item.get("start_time", 0) or 0) + duration)
        lengths[index] = max(lengths.get(index, 0.0), seek + duration)
    return {i: lengths[i] for i, end in ends.items() if i not in shorts and lengths[i] > 0 and end <= position_seconds}


def entries_started_before(timeline, lineup, cutoff_seconds):
    """How many entries of a cycle's lineup start before cutoff_seconds of the cycle; None when the timeline does not hold exactly one first part per lineup entry."""
    starts = []
    for item in timeline or []:
        if isinstance(item, dict) and not item.get("is_commercial") and not item.get("seek_offset", 0):
            # WARNING: a Shorts entry airs two lone shorts of the lineup.
            starts.extend([float(item.get("start_time", 0) or 0)] * (2 if item.get("shorts") else 1))
    if len(starts) != len(lineup or []):
        return None
    return sum(1 for start in starts if start < cutoff_seconds)


def cycle_positions_at_block_end(raw_tracks, ch_info, start_pos, day_seed, block_duration_seconds,
                                 channel_id, fixed_show_order, order_seed, lineup, timeline,
                                 total_seconds, cutoff_seconds, full_positions, pending_tracks=None,
                                 kept_entries=0):
    """The positions to save after one cycle and how they were found: (full_positions, "whole") when the cycle ends by cutoff_seconds of the cycle, (positions after only the entries that start before it, "cut") otherwise, (full_positions, "unmapped") when the entries cannot be tied to the timeline; kept_entries is how many first entries of the lineup start_pos already counts."""
    # WARNING: start_pos must be a copy taken before the cycle's lineup was built; a build changes the fairness counters inside the positions it is given.
    if cutoff_seconds is None or total_seconds <= cutoff_seconds:
        return full_positions, "whole"
    aired = entries_started_before(timeline, lineup, cutoff_seconds)
    if aired is None:
        return full_positions, "unmapped"
    if aired >= len(lineup):
        return full_positions, "whole"
    kept_entries = max(0, int(kept_entries or 0))
    if aired < kept_entries:
        return full_positions, "unmapped"
    cut = positions_after_aired_entries(
        raw_tracks, ch_info, start_pos, day_seed, block_duration_seconds, channel_id,
        fixed_show_order, order_seed, list(lineup)[kept_entries:], aired - kept_entries, pending_tracks=pending_tracks)
    if cut is None:
        return full_positions, "unmapped"
    return cut, "cut"


def timeline_through_block_end(timeline, total_seconds, cutoff_seconds):
    """The timeline and length of a cycle as it airs when the block ends cutoff_seconds into it: every entry that starts before the cutoff with all its parts and the commercials between them, and the commercials after its last part that start before the cutoff; the arguments unchanged when the cycle ends by then."""
    if cutoff_seconds is None or not timeline or total_seconds <= cutoff_seconds:
        return timeline, total_seconds
    cut_index = None
    for index, item in enumerate(timeline):
        if (isinstance(item, dict) and not item.get("is_commercial") and not item.get("seek_offset", 0)
                and float(item.get("start_time", 0) or 0) >= cutoff_seconds):
            cut_index = index
            break
    if cut_index is None:
        return timeline, total_seconds
    head = timeline[:cut_index]
    last_show = max((i for i, item in enumerate(head) if isinstance(item, dict) and not item.get("is_commercial")), default=None)
    if last_show is None:
        return timeline, total_seconds
    kept = [item for i, item in enumerate(head)
            if not (i > last_show and item.get("is_commercial") and float(item.get("start_time", 0) or 0) >= cutoff_seconds)]
    kept_total = max(float(item.get("start_time", 0) or 0) + float(item.get("duration", 0) or 0) for item in kept)
    return kept, kept_total


def guide_cycle_through_block_end(timeline, total_seconds, cycle_start, block_end):
    """The timeline and length of a cycle that starts at cycle_start as it airs when the block ends at block_end, and the second the block's last entry ends when that is after block_end (None when the cycle ends by then)."""
    kept, kept_total = timeline_through_block_end(timeline, total_seconds, block_end - cycle_start)
    end_second = cycle_start + kept_total
    return kept, kept_total, (end_second if end_second > block_end else None)


# ============================================================================
# SECTION: Holiday day cycles
# ============================================================================

HOLIDAY_ROTATION_MODE = "random_slots"
HOLIDAY_EPISODE_ORDER = "random"
HOLIDAY_DAY_SECONDS = 86400
HOLIDAY_KEYS = ("halloween", "christmas", "thanksgiving")


def channel_clear_schedule_keys():
    """Returns every schedule list the channel's own Clear Media empties: the show slots, intros and outros, and the commercials sub-menu's commercials, fade-in and fade-out."""
    return ["Morning", "Commercials", "Fade-in", "Fade-out", "Evening", "Intros", "Night",
            "Outros", "Marathon", "Full Day"] + list(SIX_HOUR_BLOCK_NAMES)


def channel_has_clearable_media(ch_info):
    """True when the channel's own Clear Media has something to empty: any schedule list it clears or any holiday list."""
    schedules = ch_info.get("schedules", {}) or {}
    if any(len(schedules.get(k, []) or []) > 0 for k in channel_clear_schedule_keys()):
        return True
    return any(len(v or []) > 0 for v in (ch_info.get("holiday_schedules") or {}).values())
# WARNING: the fallback number must match HOLIDAY_WINDOW_DAYS in performance_governor.py; it is used only when that module fails to import.
_HOLIDAY_WINDOW_DAYS = _perf_governor.HOLIDAY_WINDOW_DAYS if _perf_governor is not None else 3


def holiday_date(holiday_key, year):
    """The calendar day of a holiday in a year: Halloween 31 October, Christmas 25 December, Thanksgiving the fourth Thursday of November."""
    if holiday_key == "halloween":
        return datetime.date(year, 10, 31)
    if holiday_key == "christmas":
        return datetime.date(year, 12, 25)
    if holiday_key == "thanksgiving":
        first = datetime.date(year, 11, 1)
        return first + datetime.timedelta(days=(3 - first.weekday()) % 7 + 21)
    return None


def holiday_key_for_date(day, forced_key=None, today=None):
    """The holiday a calendar day belongs to (its last HOLIDAY_WINDOW_DAYS days end at midnight after the holiday), else None; a forced key wins for today and every later day, and never changes a past day."""
    # WARNING: the scheduler, the guide and the bezel must all read holidays through this one function, or they disagree about which day is a holiday.
    if forced_key in HOLIDAY_KEYS and today is not None and day >= today:
        return forced_key
    for key in HOLIDAY_KEYS:
        ahead = (holiday_date(key, day.year) - day).days
        if 0 <= ahead < max(1, int(_HOLIDAY_WINDOW_DAYS)):
            return key
    return None


def holiday_days_until_open(holiday_key, today):
    """Whole days from today until the holiday's window opens: 0 while the window is open, else the days to its next opening; None for an unknown holiday."""
    window = max(1, int(_HOLIDAY_WINDOW_DAYS))
    for year in (today.year, today.year + 1):
        end_day = holiday_date(holiday_key, year)
        if end_day is None:
            return None
        if today <= end_day:
            return max(0, (end_day - datetime.timedelta(days=window - 1) - today).days)
    return None


# ============================================================================
# SECTION: Holiday force toggle (one global holiday, per-channel scheduling)
# ============================================================================

HOLIDAY_FORCE_KEY_CONFIG = "holiday_force_key"
HOLIDAY_FORCE_CHANNELS_CONFIG = "holiday_force_channels"
HOLIDAY_FORCE_DAY_CONFIG = "holiday_force_day"


def holiday_force_channels(config):
    """The channels the forced holiday was switched on for, as two-digit keys; switching it on from any channel lists every channel."""
    raw = config.get(HOLIDAY_FORCE_CHANNELS_CONFIG, []) if isinstance(config, dict) else []
    out = []
    for item in (raw if isinstance(raw, (list, tuple)) else []):
        key = str(item).zfill(2)
        if key not in out:
            out.append(key)
    return out


def holiday_forced_key_global(config):
    """The holiday that is forced on (for every channel and the bezel), or an empty string when none is."""
    key = config.get(HOLIDAY_FORCE_KEY_CONFIG, "") if isinstance(config, dict) else ""
    return key if key in HOLIDAY_KEYS and holiday_force_channels(config) else ""


def holiday_forced_key_for_channel(config, channel_key):
    """The holiday forced on for one channel's schedule: the one forced holiday, the same on every channel (including a channel added later)."""
    return holiday_forced_key_global(config)


def holiday_force_started_today(config, today):
    """True when the forced holiday was switched on today, so its first day starts when the show on air ends instead of on the half hour."""
    day = config.get(HOLIDAY_FORCE_DAY_CONFIG, "") if isinstance(config, dict) else ""
    return bool(holiday_forced_key_global(config)) and day == today.isoformat()


def holiday_force_row_states(config, channel_key):
    """{holiday key: 'on', 'off' or 'greyed'} for the Holiday menu, the same on every channel; greyed means another holiday is forced, so this toggle cannot be selected. A channel needs no holiday files to use its toggles."""
    forced = holiday_forced_key_global(config)
    states = {}
    for key in HOLIDAY_KEYS:
        if forced == key:
            states[key] = "on"
        elif forced:
            states[key] = "greyed"
        else:
            states[key] = "off"
    return states


def holiday_force_toggle(config, channel_key, holiday_key, all_channels=None, today=None):
    """Switches one holiday's force on for every channel, or off for every channel, from any channel's menu; returns False and changes nothing when that toggle is greyed."""
    if holiday_key not in HOLIDAY_KEYS:
        return False
    state = holiday_force_row_states(config, channel_key)[holiday_key]
    if state == "greyed":
        return False
    if state == "on":
        config[HOLIDAY_FORCE_CHANNELS_CONFIG] = []
        config[HOLIDAY_FORCE_KEY_CONFIG] = ""
        config[HOLIDAY_FORCE_DAY_CONFIG] = ""
        return True
    channels = []
    for item in list(all_channels or []) + [channel_key]:
        key = str(item).zfill(2)
        if key not in channels:
            channels.append(key)
    config[HOLIDAY_FORCE_CHANNELS_CONFIG] = channels
    config[HOLIDAY_FORCE_KEY_CONFIG] = holiday_key
    config[HOLIDAY_FORCE_DAY_CONFIG] = today.isoformat() if today is not None else ""
    return True


def holiday_rotation_settings(ch_info):
    """The channel settings a holiday day is built with: random slots, random order and the channel's own pairing threshold."""
    return {"scheduling_mode": HOLIDAY_ROTATION_MODE, "episode_order_mode": HOLIDAY_EPISODE_ORDER,
            "pair_threshold_minutes": (ch_info or {}).get("pair_threshold_minutes", 15)}


def build_holiday_cycle(raw_tracks, ch_info, commercial_tracks, tail_start_pos, start_commercial, seed,
                        channel_id, fixed_show_order, order_seed, cutoff_seconds, kept_lineup=None,
                        pending_tracks=None):
    """One cycle of a holiday day: the kept entries followed by a rotation drawn from tail_start_pos, with its timeline and the positions to save after it, cut where the day ends cutoff_seconds into the cycle; returns a dict."""
    # WARNING: tail_start_pos and start_commercial are copied before the build; a build changes the counters inside the state it is given.
    settings = holiday_rotation_settings(ch_info)
    kept = list(kept_lineup or [])
    start_copy = copy.deepcopy(tail_start_pos or {})
    commercial_copy = copy.deepcopy(start_commercial) if start_commercial is not None else None
    tail, full_positions, show_order = build_block_rotation(
        raw_tracks, settings, copy.deepcopy(start_copy), seed, HOLIDAY_DAY_SECONDS, channel_id,
        fixed_show_order, order_seed, pending_tracks=pending_tracks)
    lineup = kept + list(tail)
    timeline, total, commercial_state = build_channel_timeline(
        lineup, commercial_tracks, ch_info, seed, commercial_state=copy.deepcopy(commercial_copy))
    # WARNING: as a regular block's: the positions at the day's end are worked out with the HUB's record paused, so the cycle's draws are counted once.
    _ledger_was = _ledger_pause()
    try:
        positions, how = cycle_positions_at_block_end(
            raw_tracks, settings, start_copy, seed, HOLIDAY_DAY_SECONDS, channel_id, fixed_show_order,
            order_seed, lineup, timeline, total, cutoff_seconds, full_positions,
            pending_tracks=pending_tracks, kept_entries=len(kept))
    finally:
        _ledger_resume(_ledger_was)
    return {"lineup": lineup, "timeline": timeline, "total": total, "positions": positions, "how": how,
            "show_order": show_order, "commercial_state": commercial_state, "start_positions": start_copy,
            "start_commercial": commercial_copy, "kept": len(kept)}


def store_holiday_cycle(h_log, cycle, block_key, boundary, index):
    """Writes one built holiday cycle into the day's saved state: the positions, timeline and commercial state the scheduler reads, and the record a later rebuild starts from."""
    h_log["show_pos"] = cycle["positions"]
    h_log["show_order"] = cycle["show_order"]
    h_log["timeline"] = cycle["timeline"]
    h_log["total_duration"] = cycle["total"]
    h_log["block_key"] = block_key
    h_log["commercial_pos"] = cycle["commercial_state"]
    h_log["cycle_boundary"] = boundary
    h_log["cycle_index"] = index
    h_log["cycle_start_pos"] = {"block_key": block_key, "positions": copy.deepcopy(cycle["start_positions"]),
                                "kept": cycle["kept"]}
    h_log["cycle_start_commercial"] = copy.deepcopy(cycle["start_commercial"])
    h_log["cycle_lineup"] = list(cycle["lineup"])
    h_log["frozen_aired_paths"] = lineup_paths(cycle["lineup"][:cycle["kept"]])


def holiday_cycle_record_ok(h_log, block_key):
    """True when a holiday day's saved state holds the airing cycle's record for block_key: where it begins, its start positions, its lineup and its timeline."""
    record = h_log.get("cycle_start_pos")
    return bool(
        isinstance(record, dict) and record.get("block_key") == block_key
        and isinstance(record.get("positions"), dict) and isinstance(record.get("kept"), int)
        and isinstance(h_log.get("cycle_lineup"), list) and h_log.get("cycle_lineup")
        and isinstance(h_log.get("timeline"), list) and h_log.get("timeline")
        and isinstance(h_log.get("cycle_boundary"), (int, float)))


def reflavor_holiday_cycle(raw_tracks, ch_info, commercial_tracks, h_log, position_seconds, seed, channel_id,
                           order_seed, cutoff_seconds, pending_tracks=None):
    """Rebuilds the airing cycle of a holiday day after durations changed: every entry that has started stays exactly as it was and the rest is drawn again from the positions after them; None when the saved record is missing or its entries cannot be tied to the timeline or their shows."""
    record = h_log.get("cycle_start_pos")
    lineup = h_log.get("cycle_lineup")
    timeline = h_log.get("timeline")
    if (not isinstance(record, dict) or not isinstance(record.get("positions"), dict)
            or not isinstance(lineup, list) or not lineup or not timeline):
        return None
    prior = record.get("kept")
    if not isinstance(prior, int) or prior < 0:
        return None
    kept = entries_started_before(timeline, lineup, float(position_seconds) + 0.001)
    if kept is None or kept < prior:
        return None
    kept_lineup = [dict(entry) if isinstance(entry, dict) else entry for entry in lineup[:kept]]
    for index, length in _entries_ended_before(timeline, float(position_seconds)).items():
        if index < kept and isinstance(kept_lineup[index], dict) and not kept_lineup[index].get("_aired_duration"):
            # WARNING: owner 2026-12-02 (S433): an entry that already ended keeps the length it aired with; a longer length measured after it ended would put the clock back inside it and air its last minutes again.
            kept_lineup[index]["_aired_duration"] = length
    fixed_order = h_log.get("show_order")
    if kept == prior:
        tail_start = copy.deepcopy(record["positions"])
    else:
        tail_start = positions_after_aired_entries(
            raw_tracks, holiday_rotation_settings(ch_info), record["positions"], seed, HOLIDAY_DAY_SECONDS,
            channel_id, fixed_order, order_seed, lineup[prior:], kept - prior, pending_tracks=pending_tracks)
        if tail_start is None:
            return None
    return build_holiday_cycle(
        raw_tracks, ch_info, commercial_tracks, tail_start, h_log.get("cycle_start_commercial"), seed,
        channel_id, fixed_order, order_seed, cutoff_seconds, kept_lineup=kept_lineup,
        pending_tracks=pending_tracks)


def _episode_label(path):
    name = os.path.splitext(os.path.basename(str(path)))[0]
    _tag = movie_tag_parts(name)
    if _tag:
        return season_movie_tag(_tag[0] if _tag[0] is not None else SEASON_MOVIE_NUMBER_BASE, movie_tag_number(_tag[1], _tag[2]))
    m = re.search(r's(\d+)[\s._-]*[ex][\s._-]*(\d+)', name, re.IGNORECASE)
    if m:
        return f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
    m = re.search(r'season[\s._-]*(\d+).*?episode[\s._-]*(\d+)', name, re.IGNORECASE)
    if m:
        return f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
    m = re.search(r'ep(?:isode)?\W*(\d+)', name, re.IGNORECASE)
    if m:
        return f"Episode {int(m.group(1))}"
    return None


def _slots_per_block_for_show(show_name, show_episodes, scheduling_mode):
    eps = show_episodes.get(show_name) or []
    if not eps:
        return 0
    if scheduling_mode == "one_slot":
        return 1
    if scheduling_mode == "two_slots":
        return 2
    if is_movie_folder_show(eps):
        return 1
    slot_len = len(eps)
    return max(1, min(slot_len, 3 if slot_len >= SHOW_RUN_THREE_FROM else 2 if slot_len >= SHOW_RUN_TWO_FROM else 1))


def fast_forward_show_pos(raw_tracks, scheduling_mode, show_pos, day_seeds,
                           episode_order_mode="sequential", pair_threshold_seconds=900,
                           fixed_show_order=None, block_duration_seconds=None,
                           movies_per_block=MOVIES_PER_BLOCK, max_simulated_blocks=21900,
                           channel_id=None, order_seed=None, pending_tracks=None):
    show_pos = dict(show_pos or {})
    if not day_seeds:
        return show_pos, fixed_show_order, {}

    seeds = list(day_seeds)[-max_simulated_blocks:]
    n_blocks = len(seeds)

    movie_pool, show_names, show_episodes = split_movies_and_series(
        raw_tracks, channel_id=channel_id
    )
    raw_show_episodes = dict(show_episodes)
    if pair_threshold_seconds > 0:
        # WARNING: count paired short episodes the same way normal scheduling does or a block catch-up shifts the saved position.
        show_episodes = {
            sn: pair_short_episodes(eps, threshold_seconds=pair_threshold_seconds)
            for sn, eps in show_episodes.items()
        }

    def _order_mode_for(show_name):
        return show_order_mode(show_name, raw_show_episodes.get(show_name), episode_order_mode)

    def _sequential_label(show_name, before):
        raw_eps = raw_show_episodes.get(show_name) or []
        if not raw_eps:
            return None
        state = show_pos.get(stable_series_id(show_name, channel_id),
                             show_pos.get(show_name))
        k, _owed = _read_sequential_state(raw_eps, state, pair_threshold_seconds)
        if before:
            k -= 1
        if not (0 <= k < len(raw_eps)):
            return None
        return _episode_label(_episode_path(raw_eps[k]))

    def _random_label(show_name, eps):
        state = show_pos.get(stable_series_id(show_name, channel_id),
                             show_pos.get(show_name))
        entry = random_last_entry(state, eps)
        return _episode_label(entry.get("path", "")) if entry else None

    def _label_before(show_name):
        eps = show_episodes.get(show_name) or []
        if not eps:
            return None
        if _order_mode_for(show_name) != "random":
            return _sequential_label(show_name, True)
        return _random_label(show_name, eps)

    def _label_after(show_name):
        eps = show_episodes.get(show_name) or []
        if not eps:
            return None
        if _order_mode_for(show_name) != "random":
            return _sequential_label(show_name, False)
        return _random_label(show_name, eps)

    before_labels = {sn: _label_before(sn) for sn in show_names}

    order = fixed_show_order
    for seed in seeds:
        _tracks, show_pos, used_order = build_show_rotation(
            raw_tracks, scheduling_mode, show_pos, seed,
            pair_threshold_seconds=pair_threshold_seconds,
            episode_order_mode=episode_order_mode,
            fixed_show_order=order,
            block_duration_seconds=block_duration_seconds,
            movies_per_block=movies_per_block,
            channel_id=channel_id,
            order_seed=order_seed,
            pending_tracks=pending_tracks,
        )
        order = order or used_order

    report = {}
    for sn in show_names:
        per_block = _slots_per_block_for_show(sn, show_episodes, scheduling_mode)
        report[sn] = {
            "slots_skipped": per_block * n_blocks,
            "label_before": before_labels.get(sn),
            "label_after": _label_after(sn),
        }
    return show_pos, order, report


def note_random_episode_played(show_pos, show_name, entries, played_index, channel_id=None):
    """Records that the entry at `played_index` of a random show's entries aired: it leaves the bag and joins the recent list."""
    state_key = stable_series_id(show_name, channel_id)
    keys, entry_files = _bag_keys_and_files(entries)
    state = show_pos.get(state_key, show_pos.get(show_name))
    bag_state = _bag_state_from_saved(state, keys, entry_files)
    played_key = keys[played_index]
    drawn = list(bag_state["drawn"])
    drawn.extend(f for f in entry_files[played_index] if f not in drawn)
    show_pos[state_key] = {
        "v": RANDOM_STATE_VERSION,
        "bag": [k for k in bag_state["bag"] if k != played_key],
        "cycle": bag_state["cycle"], "last": played_key,
        "recent": (bag_state["recent"] + [played_key])[-max(1, repeat_hold_back(len(keys))):],
        "drawn": drawn}


# ============================================================================
# SECTION: Block seeds
# ============================================================================
BLOCK_SEED_OFFSETS = {"Morning": 100, "Evening": 200, "Night": 300, "Full Day": 500}
for _seed_index, _seed_name in enumerate(SIX_HOUR_BLOCK_NAMES):
    BLOCK_SEED_OFFSETS[_seed_name] = 600 + _seed_index * 100


def block_seed_offset(block_name, default=0):
    """The number a block name adds to its day seed; default for a name with none."""
    return BLOCK_SEED_OFFSETS.get(block_name, default)


def block_start_date(now, block_name):
    """The date a block started: yesterday for the 8 hour Night block between midnight and 04:00, otherwise now."""
    return (now - datetime.timedelta(days=1)) if (block_name == "Night" and now.hour < 4) else now


# WARNING: the fallback number below must match BLOCK_LENGTH_SECONDS in performance_governor.py; it is used only when that module fails to import.
BLOCK_LENGTH_SECONDS = dict(_perf_governor.BLOCK_LENGTH_SECONDS) if _perf_governor is not None else {"Marathon": 86400, "Full Day": 86400, "Morning": 8 * 3600, "Evening": 8 * 3600, "Night": 8 * 3600}
for _length_name, _length_start, _length_end in SIX_HOUR_BLOCKS:
    BLOCK_LENGTH_SECONDS[_length_name] = (_length_end - _length_start) * 3600


def block_length_seconds(block_name, default=8 * 3600):
    """How long a block airs, in seconds; default for a name with none."""
    return BLOCK_LENGTH_SECONDS.get(block_name, default)


def block_key_for(now, block_name):
    """The saved key of the block on air: the date it started, then its name."""
    started = block_start_date(now, block_name)
    return f"{started.year}_{started.timetuple().tm_yday}_{block_name}"


def block_day_seed(seed_date, channel_num, block_offset):
    """The date-and-channel seed a block's show order is drawn from; seed_date is any date or datetime."""
    return seed_date.year * 1000 + seed_date.timetuple().tm_yday + int(str(channel_num)) + block_offset


# ============================================================================
# SECTION: Read-only block lineup
# ============================================================================


def read_block_lineup(ch_key, ch_info, block_name, now, path_exists, start_order_seed, peek_only=False):
    """The airing-order lineup of one named block of a channel as (tracks, block_name), or ([], None) when none of its files exist; each track keeps its schedule entry's gain, a saved lineup is read with each saved path once, and nothing is written to the channel; the saved show positions are always read from a deep copy, and peek_only is accepted and changes nothing."""
    # WARNING: the show positions must always be deep-copied; build_show_rotation edits nested entries such as __FAIRNESS__ in place, which would move the real scheduler's counters.
    # WARNING: start_order_seed is called only after the block is known to have files, because the first call for a channel draws and saves its start number.
    folder_items = ch_info.get("schedules", {}).get(block_name, [])
    raw_tracks = build_raw_tracks(folder_items, path_exists, keep_gain=True)
    pending_tracks = build_pending_tracks(folder_items, path_exists)

    _broken = set(ch_info.get("broken_files", []))
    def _admitted(track):
        _path = track.get("path", track.get("file", "")) if isinstance(track, dict) else str(track)
        return _path not in _broken and not file_is_confirmed_bad(_path)
    raw_tracks = [track for track in raw_tracks if _admitted(track)]
    pending_tracks = [track for track in pending_tracks if _admitted(track)]
    if not raw_tracks:
        return [], None
    block_offset = block_seed_offset(block_name, 400)
    day_seed = block_day_seed(block_start_date(now, block_name), str(ch_key).zfill(2), block_offset)
    order_seed = start_order_seed(ch_info, block_offset)
    playback_log = ch_info.get("playback_log", {})
    pair_thresh_sec = max(0, ch_info.get("pair_threshold_minutes", 15)) * 60

    if (playback_log.get("sched_block_key") == block_key_for(now, block_name)
            and playback_log.get("sched_pairing_rule_version") == SHORT_EPISODE_PAIRING_VERSION):
        cached_paths = list(dict.fromkeys(playback_log.get("sched_cached_tracks", [])))
        saved = saved_block_lineup(
            cached_paths, playback_log.get("sched_cached_durations", {}), raw_tracks, folder_items,
            ch_info.get("broken_files", []), pair_thresh_sec, log_label=f"ch{ch_key} block={block_name}",
            cached_groups=playback_log.get("sched_cached_groups"),
        )
        if saved:
            return saved, block_name

    show_pos = playback_log.get("show_pos", {})
    show_pos_copy = copy.deepcopy(show_pos)
    lineup, _, _ = build_block_rotation(
        raw_tracks, ch_info, show_pos_copy, day_seed, block_length_seconds(block_name),
        ch_key, playback_log.get("show_order", {}).get(block_name), order_seed,
        pending_tracks=pending_tracks,
    )
    return lineup, block_name


def read_holiday_lineup(ch_key, ch_info, holiday_key, now, path_exists,
                        show_pos=None, fixed_show_order=None, seed_bump=0):
    """Read one holiday lineup without changing channel state."""
    entries = ch_info.get("holiday_schedules", {}).get(holiday_key, [])
    if not entries:
        return [], None
    admitted = []
    broken = set(ch_info.get("broken_files", []))
    for entry in entries:
        path = entry.get("path", entry.get("file", "")) if isinstance(entry, dict) else str(entry)
        if path and path_exists(path) and path not in broken and not file_is_confirmed_bad(path):
            admitted.append(entry)
    if not admitted:
        return [], None
    seed = (now.year * 1000 + now.timetuple().tm_yday + int(ch_key) + 9000
            + (sum(ord(c) for c in str(holiday_key)) % 1000) + int(seed_bump or 0))
    lineup = build_scheduled_block_content(
        admitted, f"Holiday:{holiday_key}", ch_info, path_exists,
        seed, show_pos=copy.deepcopy(show_pos or {}), channel_id=ch_key,
        block_duration_seconds=86400, fixed_show_order=fixed_show_order,
        include_unknown=False,
    )
    return lineup[0], holiday_key if lineup[0] else None


# ============================================================================
# SECTION: Commercial bundles & block timeline
# ============================================================================
# WARNING: the fallback number below must match COMMERCIAL_MAX_SECONDS in performance_governor.py; it is used only when that module fails to import.
COMMERCIAL_MAX_SECONDS = _perf_governor.COMMERCIAL_MAX_SECONDS if _perf_governor is not None else 300
# WARNING: the fallback number must match COMMERCIAL_BUNDLE_STEP_SECONDS in performance_governor.py; it is used only when that module fails to import.
_COMMERCIAL_BUNDLE_STEP_SECONDS = _perf_governor.COMMERCIAL_BUNDLE_STEP_SECONDS if _perf_governor is not None else 15
COMMERCIAL_BUNDLE_CEILINGS = tuple(range(_COMMERCIAL_BUNDLE_STEP_SECONDS, COMMERCIAL_MAX_SECONDS + 1, _COMMERCIAL_BUNDLE_STEP_SECONDS))


def commercial_bundle_ceiling(duration):
    """Round a commercial's duration up to its bundle's ceiling."""
    # WARNING: round up, never down, so every ad fits any break budget its bundle fills.
    for ceiling in COMMERCIAL_BUNDLE_CEILINGS:
        if duration <= ceiling:
            return ceiling
    return COMMERCIAL_BUNDLE_CEILINGS[-1]


def build_commercial_tracks(items, path_exists, max_seconds=COMMERCIAL_MAX_SECONDS):
    """Turns the Commercials schedule entries into tracks with their exact duration; entries whose path does not exist, or that run longer than max_seconds (None keeps every length), are left out."""
    # WARNING: owner 2026-12-13 ("i would prefer more accurate readings over rounding", "yes make it exact"): a commercial's slot is its exact length; rounded up to the whole second (owner log 2026-11-03, when lengths rounded down gave 30.1 to 30.6 s commercials 30 s slots) every commercial ended up to a second before its slot.
    tracks = []
    for asset in items:
        path = asset.get("path", asset.get("file", "")) if isinstance(asset, dict) else str(asset)
        if path and path_exists(path):
            stored = asset.get("duration", 0) if isinstance(asset, dict) else 0
            duration = resolve_track_duration(path, stored, default=0)
            if not duration or duration <= 0:
                continue
            if max_seconds is not None and duration > max_seconds:
                continue
            tracks.append({"path": path, "duration": float(duration)})
    return tracks


# WARNING: the fallback number below must match BREAK_MIN_SECONDS in performance_governor.py; it is used only when that module fails to import.
BREAK_MIN_SECONDS = _perf_governor.BREAK_MIN_SECONDS if _perf_governor is not None else 120
# WARNING: the fallback numbers below must match SHORT_SHOW_MAX_SECONDS and SHORT_IN_BREAK_MIN_SIDE_SECONDS in performance_governor.py; they are used only when that module fails to import.
SHORT_SHOW_MAX_SECONDS = _perf_governor.SHORT_SHOW_MAX_SECONDS if _perf_governor is not None else 300
SHORT_IN_BREAK_MIN_SIDE_SECONDS = _perf_governor.SHORT_IN_BREAK_MIN_SIDE_SECONDS if _perf_governor is not None else 60


def build_block_timeline(video_tracks, commercial_tracks, commercial_placement, day_seed,
                          interrupt_floor_seconds=900,
                          max_interrupt_break_seconds=360,
                          max_end_break_seconds=600,
                          commercial_state=None,
                          fade_in_tracks=None,
                          fade_out_tracks=None,
                          pair_shorts=False):
    import random as _random

    HALF_HOUR         = 1800

    def _dur_is_estimated(show):
        try:
            if isinstance(show, dict) and show.get("_duration_estimated"):
                return True
            if _duration_hub is not None and isinstance(show, dict) and show.get("path"):
                if _duration_hub.read(show.get("path"))[1] == DURATION_MEASURED:
                    return False
            p = show.get("path") if isinstance(show, dict) else None
            if not p:
                return False
            stored = show.get("duration") if isinstance(show, dict) else None
            return not (stored and stored > 0 and stored != HALF_HOUR)
        except Exception as _swallowed_error:
            _log_swallowed("_dur_is_estimated: return True", _swallowed_error)
            return False

    _bundles = {}
    for _com in (commercial_tracks or []):
        _cdur = _com.get("duration", 0) if isinstance(_com, dict) else 0
        if not _cdur or _cdur <= 0:
            continue
        _bundles.setdefault(commercial_bundle_ceiling(_cdur), []).append(_com)

    _saved_bundles = (commercial_state or {}).get("bundles")
    if not isinstance(_saved_bundles, dict):
        _saved_bundles = {}
    _bundle_cycle  = {}
    _bundle_recent = {}
    _bundle_drawn  = {}
    for _ceiling, _items in _bundles.items():
        _saved = _saved_bundles.get(str(_ceiling))
        if not isinstance(_saved, dict):
            _saved = {}
        _bundle_cycle[_ceiling]  = int(_saved.get("cycle", 0) or 0)
        _bundle_recent[_ceiling] = [p for p in _saved.get("recent", []) if p]
        _saved_drawn = _saved.get("drawn")
        _present_paths = {_it["path"] for _it in _items}
        _bundle_drawn[_ceiling] = [p for p in dict.fromkeys(_saved_drawn) if p in _present_paths] if isinstance(_saved_drawn, list) else []
        _from_hub = _ledger_ads(_ceiling, _present_paths)
        if _from_hub is not None:
            # WARNING: owner 2026-12-26 ("holidays, commericals i needed"): a commercial bundle's lap is the HUB's record of what aired or stands, not the saved place a re-run stepped to.
            _bundle_drawn[_ceiling], _hub_recent = _from_hub
            if _hub_recent:
                _bundle_recent[_ceiling] = _hub_recent

    def _lap_order(ceiling):
        """The bundle's commercials not yet aired in its current lap, shuffled; a lap that has just begun holds the latest aired ones to its end."""
        pool_items = _bundles[ceiling]
        drawn = set(_bundle_drawn.get(ceiling, []))
        remaining = [c for c in pool_items if c["path"] not in drawn]
        _random.Random(f"{day_seed}:__commercials__:{ceiling}:{_bundle_cycle.get(ceiling, 0)}").shuffle(remaining)
        n = len(pool_items)
        hold_back = min(RANDOM_REPEAT_HOLD_BACK, n - 1) if n > 1 else 0
        if not drawn and hold_back > 0:
            blocked_paths = set(_bundle_recent.get(ceiling, [])[-hold_back:])
            held = [c for c in remaining if c["path"] in blocked_paths]
            if held and len(held) < len(remaining):
                remaining = [c for c in remaining if c["path"] not in blocked_paths] + held
        return remaining

    def _restart_lap(ceiling):
        """Starts the bundle's next lap: every commercial of the bundle is unaired again."""
        _bundle_cycle[ceiling] = _bundle_cycle.get(ceiling, 0) + 1
        _bundle_drawn[ceiling] = []
        _bundle_remaining[ceiling] = _lap_order(ceiling)

    _bundle_remaining = {}
    for _ceiling in _bundles:
        _bundle_remaining[_ceiling] = _lap_order(_ceiling)

    _bundle_order = sorted(_bundle_remaining.keys())
    _saved_turn_ceiling = (commercial_state or {}).get("turn_ceiling")
    _bundle_turn = _bundle_order.index(_saved_turn_ceiling) if _saved_turn_ceiling in _bundle_order else 0


    timeline = []
    # WARNING: owner 2026-11-23: "it should just be pausing and adding commercials at the interrupt point ... the show should have picked up where it left off"; a lineup whose first show carries resume_from starts that show part-way in (the part already aired is not laid again), and mark_phase is how far past a half-hour mark the lineup starts, so its breaks still end on the clock's marks.
    _first_track = video_tracks[0] if video_tracks and isinstance(video_tracks[0], dict) else None
    _resume_from = max(0.0, float((_first_track or {}).get("resume_from", 0) or 0))
    _mark_phase = int((_first_track or {}).get("mark_phase", 0) or 0) % HALF_HOUR
    total_block_content = _mark_phase

    _last_played_path = (commercial_state or {}).get("last")

    MAX_BREAKS_PER_HALF_HOUR = _perf_governor.BREAK_MAX_PER_HALF_HOUR if _perf_governor is not None else 2
    _half_hour_bucket        = 0
    _breaks_this_half_hour   = 0

    def _register_half_hour(t):
        nonlocal _half_hour_bucket, _breaks_this_half_hour
        bucket = int(t) // HALF_HOUR
        if bucket != _half_hour_bucket:
            _half_hour_bucket      = bucket
            _breaks_this_half_hour = 0

    def _half_hour_capped(t):
        """True once MAX_BREAKS_PER_HALF_HOUR breaks have aired in t's half-hour window."""
        # WARNING: every break-triggering path must check this so none adds a 3rd break.
        _register_half_hour(t)
        return _breaks_this_half_hour >= MAX_BREAKS_PER_HALF_HOUR

    def _note_ad_played(ceiling, path):
        nonlocal _last_played_path
        _last_played_path = path
        recent = _bundle_recent.setdefault(ceiling, [])
        recent.append(path)
        if len(recent) > RANDOM_REPEAT_HOLD_BACK:
            _bundle_recent[ceiling] = recent[-RANDOM_REPEAT_HOLD_BACK:]

    def _take_from_bundle(ceiling, exclude_paths):
        """Takes the next commercial of `ceiling`'s current lap that is not already in this break, and marks it aired in the lap."""
        remaining = _bundle_remaining.get(ceiling) or []
        for position, com in enumerate(remaining):
            if com["path"] in exclude_paths:
                continue
            del remaining[position]
            _bundle_drawn[ceiling].append(com["path"])
            _ledger_ad_taken(ceiling, com["path"])
            return com
        return None

    def _pick_one(budget_seconds, exclude_paths):
        """Picks one commercial that fits `budget_seconds`: one that finishes the break exactly (alone or with one more) when there is one, otherwise from the fitting bundle with the largest share of its lap still unaired; a bundle's lap restarts only when no fitting bundle has an unaired commercial left."""
        # WARNING: the pick must depend only on the saved state, the seed and the break so far; the scheduler and the guide must deal the same commercial.
        nonlocal _bundle_turn
        n = len(_bundle_order)
        if not n:
            return None, None
        order = [(_bundle_turn + offset) % n for offset in range(n)]
        fitting = [i for i in order if _bundle_order[i] <= budget_seconds]

        def _open(i):
            return any(c["path"] not in exclude_paths for c in _bundle_remaining[_bundle_order[i]])

        open_bundles = [i for i in fitting if _open(i)]
        if not open_bundles and fitting:
            if all(not _bundle_remaining[c] for c in _bundle_order):
                for c in _bundle_order:
                    _restart_lap(c)
                open_bundles = [i for i in fitting if _open(i)]
            else:
                for i in fitting:
                    if not _bundle_remaining[_bundle_order[i]]:
                        _restart_lap(_bundle_order[i])
                        if _open(i):
                            open_bundles = [i]
                            break
        if not open_bundles:
            return None, None

        def _next_duration(i):
            for c in _bundle_remaining[_bundle_order[i]]:
                if c["path"] not in exclude_paths:
                    return c["duration"], c["path"]
            return None, None

        _nexts = {i: _next_duration(i) for i in open_bundles}
        finishing = [i for i in open_bundles if _nexts[i][0] == budget_seconds]
        if not finishing:
            finishing = [i for i in open_bundles
                         if any(j != i and _nexts[j][1] != _nexts[i][1] and _nexts[i][0] + _nexts[j][0] == budget_seconds for j in open_bundles)]
        candidates = finishing or open_bundles
        best = max(candidates, key=lambda i: (len(_bundle_remaining[_bundle_order[i]]) / float(len(_bundles[_bundle_order[i]])), -order.index(i)))
        ceiling = _bundle_order[best]
        com = _take_from_bundle(ceiling, exclude_paths)
        if com is None:
            return None, None
        _bundle_turn = (best + 1) % n
        return com, ceiling

    def _show_entry(show, duration, start_time, seek_offset=0, interior_cut=False):
        e = {"path": show["path"], "duration": duration,
             "start_time": start_time, "is_commercial": False,
             "seek_offset": seek_offset}
        if _dur_is_estimated(show):
            e["duration_estimated"] = True
        if interior_cut:
            e["interior_cut"] = True
        if show.get("is_pair"):
            e["is_pair"]           = True
            e["pair_ep1_path"]     = show.get("pair_ep1_path", show["path"])
            e["pair_ep1_duration"] = show.get("pair_ep1_duration", 0)
            e["pair_ep2_path"]     = show.get("pair_ep2_path", "")
            e["pair_ep2_duration"] = show.get("pair_ep2_duration", 0)
        if show.get("is_bundle"):
            e["is_bundle"]              = True
            e["bundle_item_paths"]      = lineup_paths([show])
            e["bundle_item_durations"]  = [item.get("duration", 0) if isinstance(item, dict) else 0
                                           for item in show.get("bundle_items") or []]
        if show.get("shorts"):
            e["shorts"] = True
        return e

    def _pack_break(budget_seconds):
        picked = []
        used = 0
        if budget_seconds <= 0 or not _bundle_remaining:
            return picked, 0
        break_paths = set()
        while True:
            remaining = budget_seconds - used
            if remaining <= 0:
                break
            com, ceiling = _pick_one(remaining, break_paths)
            if com is None and picked:
                # WARNING: owner 2026-11-23: "in the event they did not add enough commercials for a single break to be filled without reusing them, reuse them"; every commercial that fits airs once in the break first, then a bundle that has run out may repeat, never the commercial just played.
                com, ceiling = _pick_one(remaining, {picked[-1]["path"]})
            if com is None:
                break
            picked.append(com)
            used += com["duration"]
            break_paths.add(com["path"])
            _note_ad_played(ceiling, com["path"])
        return picked, used

    def _append_break(picked, t_block_content):
        """Appends the picked commercials to the timeline as one break and counts it in its half hour."""
        nonlocal _breaks_this_half_hour
        t = t_block_content
        for com in picked:
            timeline.append({"path": com["path"], "duration": com["duration"],
                             "start_time": t, "is_commercial": True,
                             "seek_offset": 0})
            t += com["duration"]
        if picked:
            _register_half_hour(t_block_content)
            _breaks_this_half_hour += 1
        return t

    # WARNING: owner 2026-12-12 ("the commercial has minimum and max rules for how long they play for combined"; "fewer breaks in this case, split the time for the next commercial with the other commercials in the same show or at the end of that show"; "never add more breaks then allowed or run them longer then you should. you will make up the time later ... you will probably quite frequently get close but not all the way to the half hour mark, this is fine. as long as we get as close as we are allowed to in the rules"): a break is BREAK_MIN_SECONDS at least and its cap at most, a show never gets more breaks than the rule gives it, and the time that does not fit is never forced into another break: the next show starts that much early or late, and its own breaks, filling to its own next half-hour mark, take it up.
    def _ruled_length(budget_seconds, cap_seconds):
        """How long a break is when budget_seconds of ad time are there for it: the budget held to BREAK_MIN_SECONDS and cap_seconds; a budget under the shortest break is one shortest break when that is the nearer to the mark, otherwise no break."""
        budget_seconds = max(0.0, float(budget_seconds))
        if budget_seconds >= BREAK_MIN_SECONDS:
            return min(budget_seconds, float(cap_seconds)) if cap_seconds else budget_seconds
        return float(BREAK_MIN_SECONDS) if budget_seconds * 2 >= BREAK_MIN_SECONDS else 0.0

    def _place_break(length_seconds, t_block_content):
        """Places one break of about length_seconds at t_block_content (none when the half hour already has its most breaks or nothing is asked)."""
        if length_seconds <= 0 or not _bundle_remaining or _half_hour_capped(t_block_content):
            return t_block_content
        picked, _used = _pack_break(int(round(length_seconds)))
        return _append_break(picked, t_block_content)

    def _interior_cut_count(show_dur):
        """How many cuts at 30, 60, 90 ... minutes of show time a show gets: a cut only where at least 15 minutes of the show are still left after it."""
        # WARNING: owner 2026-11-06, 14.6
        # WARNING: an 80-minute show cuts at 30 and 60 and its third break is at its end; a 70-minute show cuts at 30 only, because 10 minutes is too short a last part to cut again.
        return max(0, (int(show_dur) - 900) // HALF_HOUR)

    def _breaks_for_show(show_dur):
        """How many breaks a show of 30 minutes or more gets: one at every 30 minutes of show time that leaves at least 15 minutes after it, plus one at its end, and never fewer than 2."""
        # WARNING: owner 2026-11-06; before that, one for every half hour it ran into, 2026-11-03
        return max(2, _interior_cut_count(show_dur) + 1)

    def _cut_points(show_dur, num_breaks, first_cut=None):
        """The show times at which a show with num_breaks breaks is cut (a pair at its seam), every break but the last, which is at its end."""
        cuts = []
        at = 0
        for i in range(num_breaks - 1):
            if i == 0 and first_cut:
                seg = int(first_cut)
            elif _interior_cut_count(show_dur) >= 2:
                seg = (i + 1) * HALF_HOUR - at
            else:
                seg = (int(show_dur) * (i + 1)) // num_breaks - at
            at += seg
            cuts.append(at)
        return cuts

    def _pack_ruled_breaks(show, show_dur, num_breaks, t_block_content, gap, first_cut=None, resume_from=0):
        """Cuts the show for its breaks and places them, sharing gap (the ad time up to its next half-hour mark) between them: as many breaks as the rule gives it, fewer when gap cannot give each one BREAK_MIN_SECONDS (the end break is always kept, the others spread through the show), each held to its cap (max_interrupt_break_seconds inside the show, max_end_break_seconds at its end). A show resumed part-way in keeps only the cuts still ahead of it."""
        # WARNING: owner 2026-11-03 and 2026-11-06: a break every 30 minutes of show time that leaves 15 minutes, and one at the end, is the most a show gets.
        # WARNING: owner 2026-12-12 ("the commercial has minimum and max rules for how long they play for combined"; "fewer breaks in this case, split the time for the next commercial with the other commercials in the same show or at the end of that show"; "never add more breaks then allowed or run them longer then you should. you will make up the time later ... you will probably quite frequently get close but not all the way to the half hour mark, this is fine. as long as we get as close as we are allowed to in the rules"): the ad time a show cannot use within the caps is not carried into another break; the next show starts that much early and its own gap takes it up.
        cuts = [c for c in _cut_points(show_dur, num_breaks, first_cut) if c > resume_from]
        keep = len(cuts) + 1
        while keep > 1 and gap < keep * BREAK_MIN_SECONDS:
            keep -= 1
        if keep - 1 < len(cuts):
            # WARNING: the breaks kept inside the show are spread through it (the 30, 60 and 90 minute cuts of a movie keep the 60 when one is kept).
            cuts = [cuts[int(round((k + 1) * (len(cuts) + 1) / float(keep))) - 1] for k in range(keep - 1)]
        inside = _ruled_length(gap / float(keep), max_interrupt_break_seconds) if keep > 1 else 0.0
        seek_offset = resume_from
        used = 0.0
        for i, part_end in enumerate(cuts + [show_dur]):
            is_last = (i == len(cuts))
            seg = part_end - seek_offset
            timeline.append(_show_entry(show, seg, t_block_content, seek_offset,
                                        interior_cut=not is_last))
            t_block_content += seg
            seek_offset     += seg
            length = _ruled_length(gap - used, max_end_break_seconds) if is_last else inside
            before = t_block_content
            t_block_content = _place_break(length, t_block_content)
            used += t_block_content - before
        return t_block_content

    def _resolved_show_duration(show):
        # WARNING: resolve probe results before using stored durations so sentinel values never enter schedule math.
        if isinstance(show, dict) and (show.get("_aired_duration") or 0) > 0:
            return show["_aired_duration"]
        if isinstance(show, dict) and show.get("is_pair"):
            p1 = show.get("pair_ep1_path", show.get("path", ""))
            p2 = show.get("pair_ep2_path", "")
            d1 = resolve_track_duration(p1, show.get("pair_ep1_duration", 0), default=0)
            d2 = resolve_track_duration(p2, show.get("pair_ep2_duration", 0), default=0)
            if d1 > 0 and d2 > 0:
                return int(d1 + d2)
        p = show.get("path") if isinstance(show, dict) else None
        stored = show.get("duration") if isinstance(show, dict) else None
        return resolve_track_duration(p, stored, default=HALF_HOUR)

    def _mid_split_point(show, show_dur):
        if isinstance(show, dict) and show.get("is_pair"):
            p1 = show.get("pair_ep1_path", show.get("path", ""))
            d1 = resolve_track_duration(p1, show.get("pair_ep1_duration", 0), default=0)
            if 0 < d1 < show_dur:
                raw_mid = show_dur // 2
                if abs(int(d1) - raw_mid) >= 1:
                    log.info(
                        "[BLOCK TIMELINE] paired-show mid-break snapped to ep1 seam: "
                        "%s -- seam=%ds vs raw_midpoint=%ds (combined=%ds)",
                        os.path.basename(p1) if p1 else "?", int(d1), raw_mid, show_dur)
                return int(d1)
        return show_dur // 2

    def _resumed_part(show, show_dur):
        """How far into the show the lineup starts: resume_from for its first show (or the shorts pair it opens), 0 for every other show."""
        _first = show is _first_track or (isinstance(show, dict) and show.get("_unit_first") is _first_track)
        return _resume_from if (_first and 0 < _resume_from < show_dur) else 0

    # WARNING: owner 2026-11-23: "any 2 different shorts get paired and played with no commercials between them"; a show of SHORT_SHOW_MAX_SECONDS or less that is not part of a pair is a lone short. With pairing on, two lone shorts next to each other in the lineup air as one Shorts entry; a lone short left over goes into the middle of the end-of-show break before it, and only when that cannot be done does it air as a show of its own.
    def _is_lone_short(track):
        return (isinstance(track, dict) and not track.get("is_pair") and not track.get("is_bundle")
                and 0 < _resolved_show_duration(track) <= SHORT_SHOW_MAX_SECONDS)

    def _shorts_pair(first, second):
        d1, d2 = _resolved_show_duration(first), _resolved_show_duration(second)
        return {"path": first["path"], "duration": d1 + d2, "is_pair": True, "shorts": True,
                "pair_ep1_path": first["path"], "pair_ep1_duration": d1,
                "pair_ep2_path": second["path"], "pair_ep2_duration": d2, "_unit_first": first}

    units = []
    _u = 0
    while _u < len(video_tracks):
        _track = video_tracks[_u]
        if (pair_shorts and _is_lone_short(_track) and _u + 1 < len(video_tracks) and _is_lone_short(video_tracks[_u + 1])
                and video_tracks[_u + 1].get("path") != _track.get("path")):
            units.append(_shorts_pair(_track, video_tracks[_u + 1]))
            _u += 2
            continue
        units.append(_track)
        _u += 1

    def _tuck_lone_shorts():
        """Moves each lone short that airs between two end-of-show breaks into the break it splits: the commercials before and after it are dealt again around it so it sits at the commercial boundary nearest the middle, with at least SHORT_IN_BREAK_MIN_SIDE_SECONDS on each side; nothing moves in time, so every show keeps its start."""
        # WARNING: owner 2026-11-23: a lone short is "a small commercial interruption" in the middle of the break between the end of one show and the start of another, only when the break holds 2 minutes or more of commercials; otherwise it airs as a show of its own.
        index = 0
        while index < len(timeline):
            entry = timeline[index]
            if (entry.get("is_commercial") or entry.get("is_pair") or entry.get("is_bundle") or entry.get("interior_cut")
                    or entry.get("seek_offset", 0) or not 0 < float(entry.get("duration", 0) or 0) <= SHORT_SHOW_MAX_SECONDS):
                index += 1
                continue
            first = index
            while first > 0 and timeline[first - 1].get("is_commercial"):
                first -= 1
            last = index + 1
            while last < len(timeline) and timeline[last].get("is_commercial"):
                last += 1
            before_show = timeline[first - 1] if first > 0 else None
            after_show = timeline[last] if last < len(timeline) else None
            if (before_show is None or after_show is None or before_show.get("interior_cut") or before_show.get("in_break")
                    or after_show.get("seek_offset", 0)):
                index += 1
                continue
            ads = [e for e in timeline[first:last] if e is not entry]
            total = sum(float(a.get("duration", 0) or 0) for a in ads)
            best = None
            run = 0.0
            for k in range(1, len(ads)):
                run += float(ads[k - 1].get("duration", 0) or 0)
                if run >= SHORT_IN_BREAK_MIN_SIDE_SECONDS and total - run >= SHORT_IN_BREAK_MIN_SIDE_SECONDS:
                    if best is None or abs(run - total / 2.0) < abs(best[1] - total / 2.0):
                        best = (k, run)
            if best is None:
                index = last
                continue
            cursor = timeline[first]["start_time"]
            arranged = ads[:best[0]] + [entry] + ads[best[0]:]
            for item in arranged:
                item["start_time"] = cursor
                cursor += float(item.get("duration", 0) or 0)
            entry["in_break"] = True
            timeline[first:last] = arranged
            index = last

    if commercial_tracks and commercial_placement == "interrupt_half_hour":
        for show in units:
            show_dur = _resolved_show_duration(show)
            _est = _dur_is_estimated(show)
            _from = _resumed_part(show, show_dur)
            _register_half_hour(total_block_content)

            natural_end = total_block_content + show_dur - _from
            next_mark = ((natural_end // HALF_HOUR) + (1 if natural_end % HALF_HOUR != 0 else 0)) * HALF_HOUR
            gap = next_mark - natural_end
            if _est and gap <= 0 and not _from and show_dur == HALF_HOUR:
                # WARNING: do not turn an estimated placeholder into a long-form program with breaks; the next probe rebuilds it.
                timeline.append(_show_entry(show, show_dur, total_block_content, 0))
                total_block_content += show_dur
                continue

            if show_dur >= interrupt_floor_seconds and not show.get("shorts"):
                _n = 2 if show_dur < HALF_HOUR else _breaks_for_show(show_dur)
                _first_cut = _mid_split_point(show, show_dur) if _n == 2 else None
                total_block_content = _pack_ruled_breaks(
                    show, show_dur, _n, total_block_content, gap,
                    first_cut=_first_cut, resume_from=_from)
                continue

            timeline.append(_show_entry(show, show_dur - _from, total_block_content, _from))
            total_block_content += show_dur - _from
            total_block_content = _place_break(_ruled_length(gap, max_interrupt_break_seconds), total_block_content)

    elif commercial_tracks and commercial_placement == "end_of_show":
        # WARNING: owner 2026-12-12 ("the commercial has minimum and max rules for how long they play for combined"; "fewer breaks in this case, split the time for the next commercial with the other commercials in the same show or at the end of that show"; "never add more breaks then allowed or run them longer then you should. you will make up the time later ... you will probably quite frequently get close but not all the way to the half hour mark, this is fine. as long as we get as close as we are allowed to in the rules"): one break after each show, held to BREAK_MIN_SECONDS and max_end_break_seconds; what does not fit is taken up by the next show's own break.
        for show in units:
            _dur = _resolved_show_duration(show)
            _from = _resumed_part(show, _dur)
            _register_half_hour(total_block_content)
            if _dur_is_estimated(show) and _dur == HALF_HOUR and not _from:
                timeline.append(_show_entry(show, _dur, total_block_content, 0))
                total_block_content += _dur
                continue
            timeline.append(_show_entry(show, _dur - _from, total_block_content, _from))
            total_block_content += _dur - _from
            next_mark  = (((total_block_content // HALF_HOUR)
                           + (1 if total_block_content % HALF_HOUR != 0 else 0)) * HALF_HOUR)
            total_block_content = _place_break(_ruled_length(next_mark - total_block_content, max_end_break_seconds), total_block_content)

    else:
        for show in units:
            _dur = _resolved_show_duration(show)
            _from = _resumed_part(show, _dur)
            timeline.append(_show_entry(show, _dur - _from, total_block_content, _from))
            total_block_content += _dur - _from

    if commercial_tracks:
        _tuck_lone_shorts()

    if _mark_phase:
        for _entry in timeline:
            _entry["start_time"] -= _mark_phase
        total_block_content -= _mark_phase

    # WARNING: fade-in and fade-out bumpers stay in the same timeline and extend its duration; they never make a second guide.
    fade_in_tracks = list(fade_in_tracks or [])
    fade_out_tracks = list(fade_out_tracks or [])
    if fade_in_tracks or fade_out_tracks:
        _bumper_timeline = []
        _fade_in_pos = 0
        _fade_out_pos = 0
        # WARNING: a resumed first show is already under way, so the show after it still gets its fade-out first.
        _seen_show = _resume_from > 0
        for _index, _entry in enumerate(timeline):
            _is_show_start = (not _entry.get("is_commercial") and not _entry.get("seek_offset", 0) and not _entry.get("in_break"))
            if _is_show_start and _seen_show and fade_out_tracks:
                _bumper = fade_out_tracks[_fade_out_pos % len(fade_out_tracks)]
                _fade_out_pos += 1
                _bumper_timeline.append({"path": _bumper["path"], "duration": _bumper["duration"],
                                         "start_time": 0, "is_commercial": True, "is_fade_out": True,
                                         "seek_offset": 0})
            if _is_show_start and fade_in_tracks:
                _bumper = fade_in_tracks[_fade_in_pos % len(fade_in_tracks)]
                _fade_in_pos += 1
                _bumper_timeline.append({"path": _bumper["path"], "duration": _bumper["duration"],
                                         "start_time": 0, "is_commercial": True, "is_fade_in": True,
                                         "seek_offset": 0})
            _bumper_timeline.append(_entry)
            if _is_show_start:
                _seen_show = True
        if _seen_show and fade_out_tracks:
            _bumper = fade_out_tracks[_fade_out_pos % len(fade_out_tracks)]
            _bumper_timeline.append({"path": _bumper["path"], "duration": _bumper["duration"],
                                     "start_time": 0, "is_commercial": True, "is_fade_out": True,
                                     "seek_offset": 0})
        _cursor = 0
        for _entry in _bumper_timeline:
            _entry["start_time"] = _cursor
            _cursor += float(_entry.get("duration", 0) or 0)
        timeline = _bumper_timeline
        total_block_content = _cursor

    new_commercial_state = {
        "bundles": {
            str(_ceiling): {"cycle": _bundle_cycle.get(_ceiling, 0),
                             "recent": list(_bundle_recent.get(_ceiling, [])),
                             "drawn": list(_bundle_drawn.get(_ceiling, []))}
            for _ceiling in _bundles
        },
        "turn_ceiling": _bundle_order[_bundle_turn] if _bundle_order else None,
        "last": _last_played_path,
    }
    return timeline, total_block_content, new_commercial_state


# WARNING: the fallback number below must match COMMERCIAL_INTERRUPT_FLOOR_DEFAULT_MINUTES in performance_governor.py; it is used only when that module fails to import.
COMMERCIAL_INTERRUPT_FLOOR_DEFAULT_MINUTES = _perf_governor.COMMERCIAL_INTERRUPT_FLOOR_DEFAULT_MINUTES if _perf_governor is not None else 15


def commercial_interrupt_floor_seconds(ch_info):
    """The shortest show, in seconds, a commercial break may interrupt: the channel's pairing threshold, or the default when it is 0."""
    minutes = ch_info.get("pair_threshold_minutes", COMMERCIAL_INTERRUPT_FLOOR_DEFAULT_MINUTES)
    return (minutes if minutes > 0 else COMMERCIAL_INTERRUPT_FLOOR_DEFAULT_MINUTES) * 60


def visualizer_asset_status(asset, unseekable_paths, unseekable_extensions):
    """Returns (path, status) for one Visualizer song: "admitted" when it has a known length, "pending" when only its length is missing, "rejected" when it can never air."""
    # WARNING: the station's Visualizer lineup, the Guide and the first-scan queue all read this one test; a second copy of these rules lets the Guide show music while the station airs Static.
    path = asset.get("path", asset.get("file", "")) if isinstance(asset, dict) else str(asset)
    if not path:
        return "", "rejected"
    asset_dict = asset if isinstance(asset, dict) else {}
    norm = os.path.normpath(str(path))
    if norm in unseekable_paths or os.path.splitext(str(path))[1].lower() in unseekable_extensions:
        return path, "rejected"
    if file_is_confirmed_bad(path):
        return path, "rejected"
    scanned, scanned_kind = read_track_duration(path, 0)
    if scanned_kind != DURATION_MEASURED:
        scanned = None
    stored = asset_dict.get("duration")
    if (isinstance(scanned, (int, float)) and scanned > 0) or (isinstance(stored, (int, float)) and stored > 0):
        return path, "admitted"
    return path, "pending"


def admit_visualizer_assets(stack, unseekable_paths, unseekable_extensions):
    """Returns the (path, asset) songs a Visualizer channel may air: not unseekable, not confirmed unplayable or silent, and with a known length."""
    admitted = []
    for asset in stack or []:
        path, status = visualizer_asset_status(asset, unseekable_paths, unseekable_extensions)
        if status == "admitted":
            admitted.append((path, asset if isinstance(asset, dict) else {}))
    return admitted


def pending_visualizer_paths(stack, unseekable_paths, unseekable_extensions):
    """Returns the paths of the Visualizer songs that could air but have no known length yet."""
    pending = []
    for asset in stack or []:
        path, status = visualizer_asset_status(asset, unseekable_paths, unseekable_extensions)
        if status == "pending":
            pending.append(path)
    return pending


def build_scheduled_block_content(folder_items, block_name, ch_info,
                                  path_exists, day_seed, show_pos=None,
                                  channel_id=None, block_duration_seconds=None,
                                  fixed_show_order=None, include_unknown=False):
    """Builds the admitted, ordered block lineup for one block of a channel."""
    raw_tracks = build_raw_tracks(folder_items or [], path_exists,
                                  include_unknown=include_unknown)
    if not raw_tracks:
        return [], dict(show_pos or {})
    pending_tracks = [] if include_unknown else build_pending_tracks(
        folder_items or [], path_exists)
    playback_log = ch_info.get("playback_log", {})
    positions = dict(show_pos if show_pos is not None else playback_log.get("show_pos", {}))
    if block_duration_seconds is None:
        block_duration_seconds = block_length_seconds(block_name)
    tracks, positions, _ = build_show_rotation(
        raw_tracks, ch_info.get("scheduling_mode", "random_slots"), positions, day_seed,
        pair_threshold_seconds=max(0, ch_info.get("pair_threshold_minutes", 15)) * 60,
        episode_order_mode=ch_info.get("episode_order_mode", "sequential"),
        fixed_show_order=fixed_show_order, block_duration_seconds=block_duration_seconds,
        channel_id=channel_id, pending_tracks=pending_tracks,
    )
    return tracks, positions


def bumper_tracks_for_channel(ch_info):
    """Returns the saved Fade-in and Fade-out schedule media as timeline-ready tracks."""
    schedules = (ch_info or {}).get("schedules", {}) or {}
    # WARNING: owner 2026-11-30 ("audit anything still using the share"): a server's bumper is looked up over its HTTP file server (the cached check), never the share.
    path_exists = lambda path: bool(path and (_cached_path_exists(path) if _on_server_share(path) else os.path.isfile(path)))
    fade_in_entries = schedules.get("Fade-in")
    if fade_in_entries is None:
        fade_in_entries = schedules.get("Intros", [])
    fade_out_entries = schedules.get("Fade-out")
    if fade_out_entries is None:
        fade_out_entries = schedules.get("Outros", [])
    return (
        build_commercial_tracks(fade_in_entries, path_exists),
        build_commercial_tracks(fade_out_entries, path_exists),
    )


# WARNING: the fallback number below must match TIMELINE_MEMO_SIZE in performance_governor.py; it is used only when that module fails to import.
TIMELINE_MEMO_SIZE = _perf_governor.TIMELINE_MEMO_SIZE if _perf_governor is not None else 24
_timeline_memo = collections.OrderedDict()
_timeline_memo_lock = threading.Lock()


def build_channel_timeline(video_tracks, commercial_tracks, ch_info, day_seed, commercial_state=None):
    """Builds one guide timeline, including channel-scheduled fade bumpers around each show; the same inputs asked for again get the timeline already built, as fresh copies of its entries."""
    # WARNING: build_block_timeline is a pure function of these inputs (it reads no clock, file or cache and changes none of them), so a timeline built once can be handed back for the same inputs; every caller gets its own copies of the entries and of the commercial state, because callers change them (audit stage 4, 2026-11-02: 2234 identical builds in 15 minutes, up to 361 ms each on the screen thread).
    fade_in_tracks, fade_out_tracks = bumper_tracks_for_channel(ch_info)
    placement = ch_info.get("commercial_placement", "interrupt_half_hour")
    floor = commercial_interrupt_floor_seconds(ch_info)
    pair_shorts = int(ch_info.get("pair_threshold_minutes", 15) or 0) > 0
    try:
        key = hashlib.md5(repr((video_tracks, commercial_tracks, placement, day_seed, floor, commercial_state,
                                fade_in_tracks, fade_out_tracks, pair_shorts)).encode("utf-8", "replace")).digest()
    except Exception as _key_error:
        _log_swallowed("build_channel_timeline: memo key", _key_error)
        key = None
    if key is not None:
        with _timeline_memo_lock:
            hit = _timeline_memo.get(key)
            if hit is not None:
                _timeline_memo.move_to_end(key)
        if hit is not None:
            return [dict(e) for e in hit[0]], hit[1], copy.deepcopy(hit[2])
    timeline, total, new_state = build_block_timeline(
        video_tracks, commercial_tracks, placement, day_seed,
        interrupt_floor_seconds=floor,
        commercial_state=commercial_state,
        fade_in_tracks=fade_in_tracks,
        fade_out_tracks=fade_out_tracks,
        pair_shorts=pair_shorts,
    )
    if key is not None:
        with _timeline_memo_lock:
            _timeline_memo[key] = ([dict(e) for e in timeline], total, copy.deepcopy(new_state))
            while len(_timeline_memo) > max(1, int(TIMELINE_MEMO_SIZE)):
                _timeline_memo.popitem(last=False)
    return timeline, total, new_state


def _entry_row_files(entry):
    """Every file one lineup or timeline entry airs: both episodes of a pair, every episode of a leftovers bundle, or the one file."""
    if entry.get("is_pair"):
        return [p for p in (entry.get("pair_ep1_path"), entry.get("pair_ep2_path")) if p]
    if entry.get("is_bundle"):
        return [p for p in (_episode_path(e) for e in entry.get("bundle_items") or ()) if p]
    return [entry.get("path")] if entry.get("path") else []


def bundles_of_tracks(raw_tracks):
    """Maps each active file to its bundle (its series, or the movie bundle) and lists each bundle's active files, for the round number on hub rows."""
    movie_pool, show_names, show_episodes = split_movies_and_series(list(raw_tracks or []))
    members = {}
    for track in movie_pool:
        members.setdefault(MOVIE_BUNDLE_KEY, []).extend(_entry_row_files(track))
    for show_name, episodes in show_episodes.items():
        key = _normalize_show_key(show_name)
        for episode in episodes:
            members.setdefault(key, []).extend(_entry_row_files(episode))
    return {"members": members, "files": {path: key for key, paths in members.items() for path in paths}}


def _bundle_fields(entry, bundles):
    """The bundle name, the bundle's active files and the files this entry airs, for a hub row; empty when the entry's file is in no bundle."""
    if not bundles:
        return {}
    key = bundles["files"].get(entry.get("path") or "")
    if not key:
        return {}
    return {"bundle": key, "bundle_files": list(bundles["members"][key]), "row_files": _entry_row_files(entry)}


_GUIDE_ENTRY_KEYS = ("path", "duration", "is_commercial", "seek_offset", "is_pair", "pair_ep1_path", "pair_ep1_duration",
                     "pair_ep2_path", "pair_ep2_duration", "is_bundle", "bundle_item_paths", "bundle_item_durations", "shorts", "in_break",
                     "interior_cut")


def guide_entry_cut(entry, length, front=0.0):
    """The facts of a row's guide entry once the row is cut to length seconds, front seconds later than its start: a single show then starts front seconds further into its file, lasts length, and is a part cut for a break (interior_cut) when the cut leaves part of it for later; a pair or bundle keeps its files and, cut at its end, lasts length; a commercial is never cut and is returned as it is. The entry given is not changed."""
    # WARNING: owner 2026-12-12 (send_logs14 to 18): a row cut where a new plan begins kept its entry's old length and no cut, and what a User plays is worked out from the entry, so the row and what aired from it disagreed; a cut row and its entry always agree.
    if not isinstance(entry, dict):
        return entry
    out = dict(entry)
    if out.get("is_commercial"):
        return out
    length = max(0.0, float(length))
    front = max(0.0, float(front or 0))
    old = float(out.get("duration", 0) or 0)
    if out.get("is_pair") or out.get("is_bundle"):
        # WARNING: a pair or bundle cut at its front would need its files split (schedule_planner.cut_entry_front); only a cut at its end is taken here.
        if front <= 0.05:
            out["duration"] = length
        return out
    if front > 0.05:
        out["seek_offset"] = float(out.get("seek_offset", 0) or 0) + front
        out["interior_cut"] = True
    if old > 0 and front + length < old - 0.5:
        out["interior_cut"] = True
    out["duration"] = length
    return out


def guide_entry_facts(entry):
    """The facts the guide draws one timeline entry's cell from (its file, length, break flag, seek offset, pair parts and leftovers files), as a plain dictionary a hub row can keep."""
    if not isinstance(entry, dict):
        return None
    return {key: copy.deepcopy(entry[key]) for key in _GUIDE_ENTRY_KEYS if key in entry}


def schedule_rows_from_timeline(timeline, block_start_epoch, bundles=None):
    """Turns a built block timeline into the rows the hub keeps: one row per entry with its planned wall-clock start, length, kind and the facts the guide draws its cell from, and the bundle each episode belongs to when bundles are given."""
    rows = []
    for position, entry in enumerate(timeline or []):
        path = entry.get("path") or ""
        if not path:
            continue
        row = {
            "position": position,
            "path": path,
            "kind": "commercial" if entry.get("is_commercial") else "episode",
            "planned_start": float(block_start_epoch) + float(entry.get("start_time", 0) or 0),
            "used_length": float(entry.get("duration", 0) or 0),
            "length_source": "estimate" if entry.get("duration_estimated") else "measured",
            "continuation": bool(not entry.get("is_commercial") and (entry.get("seek_offset", 0) or 0) > 0),
            "guide_entry": guide_entry_facts(entry),
        }
        if not entry.get("is_commercial"):
            row.update(_bundle_fields(entry, bundles))
        rows.append(row)
    return rows


def schedule_rows_from_lineup(lineup, bundles=None):
    """Turns a block's prebuilt show lineup into hub rows: the order of the shows with their lengths, and no start times or commercials yet."""
    rows = []
    for position, track in enumerate(lineup or []):
        path = track.get("path") or ""
        if not path:
            continue
        row = {
            "position": position,
            "path": path,
            "kind": "episode",
            "planned_start": None,
            "used_length": float(track.get("duration", 0) or 0),
            "length_source": "estimate" if track.get("_duration_estimated") else "measured",
        }
        row.update(_bundle_fields(track, bundles))
        rows.append(row)
    return rows


# ============================================================================
# SECTION: Duration & dimension probing
# ============================================================================


# WARNING: the fallback number below must match DURATION_SANITY_MAX_PLAUSIBLE_MBPS in performance_governor.py; it is used only when that module fails to import.
_DURATION_SANITY_MAX_PLAUSIBLE_MBPS = _perf_governor.DURATION_SANITY_MAX_PLAUSIBLE_MBPS if _perf_governor is not None else 60


def _duration_looks_implausible(file_path, duration_sec):
    """True if file_size / duration implies an impossible bitrate, so the probed duration is probably truncated or bogus."""
    try:
        if not duration_sec or duration_sec <= 0:
            return False
        size_bytes = file_size(file_path)
        implied_mbps = (size_bytes * 8 / 1_000_000) / duration_sec
        return implied_mbps > _DURATION_SANITY_MAX_PLAUSIBLE_MBPS
    except Exception as _swallowed_error:
        _log_swallowed("_duration_looks_implausible: return False", _swallowed_error)
        return False


def get_media_duration(file_path):
    if not file_path or not _cached_path_exists(file_path):
        return None

    norm_p = os.path.normpath(os.path.abspath(file_path))
    if not _duration_inflight.try_claim(norm_p):
        return None

    try:
        import vlc
        _slot = _get_duration_probe_slot()
        instance, _slot_lock = _slot[0], _slot[1]
        _yield_to_live_playback(f"media_duration_probe({os.path.basename(file_path)})")
        with _slot_lock:
            # WARNING: owner 2026-11-30: a server's file is probed at its HTTP address, never over the share.
            if _on_server_share(file_path):
                media = instance.media_new(probe_target(file_path))
                media.parse_with_options(vlc.MediaParseFlag.network, 5000)
            else:
                media = instance.media_new(file_path)
                media.parse_with_options(vlc.MediaParseFlag.local, 5000)
            
            import time
            start_time = time.time()
            
            pending_status = None
            for attr in ['Pending', 'pending']:
                if hasattr(vlc.MediaParsedStatus, attr):
                    pending_status = getattr(vlc.MediaParsedStatus, attr)
                    break
                    
            if pending_status is None:
                complete_flags = []
                for attr in ['Done', 'done', 'Failed', 'failed', 'Timeout', 'timeout', 'Skipped', 'skipped']:
                    if hasattr(vlc.MediaParsedStatus, attr):
                        complete_flags.append(getattr(vlc.MediaParsedStatus, attr))
                
                while media.get_parsed_status() not in complete_flags:
                    if time.time() - start_time > 5:
                        break
                    time.sleep(_wait_s("WAIT_MEDIA_GET_MEDIA_DURATION_SLEEP", 0.10))
            else:
                while media.get_parsed_status() == pending_status:
                    if time.time() - start_time > 5:
                        break
                    time.sleep(_wait_s("WAIT_MEDIA_GET_MEDIA_DURATION_SLEEP_2", 0.10))
            
            duration_ms = media.get_duration()
            _parse_ms = (time.time() - start_time) * 1000.0
            if duration_ms > 0:
                duration_sec = duration_ms / 1000.0
                if _duration_looks_implausible(file_path, duration_sec):
                    _media_warning(
                        "duration_implausible",
                        "[MEDIA DURATION] %s parsed as %.0fs, but that "
                        "implies an unrealistic bitrate for the file's "
                        "size -- treating this as a bad probe rather than "
                        "trusting/caching it, leaving unprobed for retry.",
                        os.path.basename(file_path), duration_sec,
                    )
                    return None
                return duration_sec
            else:
                try:
                    _final_status = media.get_parsed_status()
                    _status_name = next(
                        (n for n in dir(vlc.MediaParsedStatus)
                         if not n.startswith("_") and getattr(vlc.MediaParsedStatus, n) == _final_status),
                        str(_final_status))
                except Exception as _swallowed_error:
                    _log_swallowed("get_media_duration: _final_status = media.get_parsed_status()", _swallowed_error)
                    _status_name = "unknown"
                _media_warning(
                    "duration_parse",
                    "[MEDIA DURATION] Could not parse duration for %s "
                    "(parsed_status=%s, waited=%.0fms) -- leaving unprobed for retry",
                    os.path.basename(file_path), _status_name, _parse_ms,
                )
                return None
    except Exception as e:
        _media_warning(
            "duration_error",
            "[MEDIA DURATION ERROR] %s -- leaving unprobed for retry",
            e,
        )
        return None
    finally:
        _duration_inflight.release(norm_p)


_header_facts_provider = None


def set_header_facts_provider(fn):
    """Registers the shared header read (one ffmpeg -i per file, stored in the media library) that duration, size and audio checks draw from."""
    global _header_facts_provider
    _header_facts_provider = fn


def _get_header_facts(file_path):
    """{ok, duration, width, height, has_audio} from the shared header read; {"ok": False} when that read failed; None when no shared read is available."""
    fn = _header_facts_provider
    if fn is None:
        return None
    try:
        return fn(file_path)
    except Exception as _swallowed_error:
        _log_swallowed("_get_header_facts: return fn(file_path)", _swallowed_error)
        return None


def get_media_video_dimensions(file_path):
    # WARNING: the fallback ffmpeg call below must stay separate from the picture-box scan and the loudness decodes; do not fold them together.
    if not file_path or not _cached_path_exists(file_path):
        return None
    _facts = _get_header_facts(file_path)
    if _facts is not None:
        if _facts.get("ok") and _facts.get("width") and _facts.get("height"):
            return int(_facts["width"]), int(_facts["height"])
        return None

    norm_p = os.path.normpath(os.path.abspath(file_path))
    if not _dims_inflight.try_claim(norm_p):
        return None

    try:
        import subprocess, re


        with _fast_disk_io_slot(f"ffprobe_duration({os.path.basename(file_path)})"):
            result = _heavy_run(
                [_resolve_ffmpeg_path(), "-nostdin", "-hide_banner", "-i", probe_target(file_path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=_wait_s("WAIT_MEDIA_GET_MEDIA_VIDEO_DIMENSIONS_TIMEOUT", 15), stdin=subprocess.DEVNULL
            )
        match = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", result.stderr)
        if not match:
            audio_stream = re.search(
                r"(?im)^\s*Stream #\d+:\d+.*\bAudio:",
                result.stderr,
            )
            if audio_stream:
                return None

            _media_warning(
                "dimensions_no_video",
                "[MEDIA DIMENSIONS] No video stream found for %s -- leaving unprobed for retry",
                os.path.basename(file_path),
            )
            return None

        w, h = int(match.group(1)), int(match.group(2))
        if w <= 0 or h <= 0:
            _media_warning(
                "dimensions_invalid",
                "[MEDIA DIMENSIONS] Invalid dimensions parsed for %s -- leaving unprobed for retry",
                os.path.basename(file_path),
            )
            return None

        _tail = result.stderr[match.end():match.end() + 200]
        dar_match = re.search(r"DAR\s+(\d+):(\d+)", _tail)
        if dar_match:
            dar_num, dar_den = int(dar_match.group(1)), int(dar_match.group(2))
            if dar_num > 0 and dar_den > 0:
                raw_ratio = w / float(h)
                dar_ratio = dar_num / float(dar_den)
                if abs(raw_ratio - dar_ratio) > 0.02:
                    corrected_w = int(round(h * dar_ratio))
                    corrected_w = max(2, corrected_w - (corrected_w % 2))
                    return (corrected_w, h)

        return (w, h)
    except subprocess.TimeoutExpired:
        _media_warning(
            "dimensions_timeout",
            "[MEDIA DIMENSIONS] Probe timed out for %s -- leaving unprobed for retry",
            os.path.basename(file_path),
        )
        return None
    except Exception as e:
        _media_warning(
            "dimensions_error",
            "[MEDIA DIMENSIONS ERROR] %s -- leaving unprobed for retry",
            e,
        )
        return None
    finally:
        _dims_inflight.release(norm_p)


# ============================================================================
# SECTION: FFmpeg & main-directory resolution
# ============================================================================


_ffmpeg_exe_path = None
_ffmpeg_resolved = False


# WARNING: the fallback number below must match LONG_PATH_CHARS in performance_governor.py; it is used only when that module fails to import.
_LONG_PATH_CHARS = _perf_governor.LONG_PATH_CHARS if _perf_governor is not None else 260


# WARNING: the fallback number below must match CAPTION_FEED_UNLANDED_SEC in performance_governor.py; it is used only when that module fails to import.
_CAPTION_FEED_UNLANDED_SEC = _perf_governor.CAPTION_FEED_UNLANDED_SEC if _perf_governor is not None else 2.0


_remote_files_module = [None]


def share_location(path):
    """The path as this PC opens it now (server_remote_files.current_location): a file on a server whose shares are opened under its network address is moved to that address. Memory only."""
    text = str(path or "")
    if not text.startswith("\\\\"):
        return text
    if _remote_files_module[0] is None:
        try:
            import server_remote_files as _srf_module
            _remote_files_module[0] = _srf_module
        except Exception as _import_error:
            _log_swallowed("share_location: importing server_remote_files", _import_error)
            _remote_files_module[0] = False
    return _remote_files_module[0].current_location(text) if _remote_files_module[0] else text


def long_form(path):
    """The path in the form Windows opens past 260 characters (\\\\?\\ or \\\\?\\UNC\\), at the address its server's shares are opened under now (share_location), for ffmpeg and for this program's own file calls; shorter paths and other systems get it unchanged."""
    # WARNING: owner 2026-11-25: "make it to where long names dont matter"; The Walking Dead World Beyond's paths on the share are 262 characters and every plain open of them failed.
    text = share_location(path)
    if os.name != "nt" or len(text) < _LONG_PATH_CHARS or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + os.path.abspath(text)


def _project_root():
    """The project's root folder in a source copy (the one holding retro_tv_emulator.py): the folder above this script's folder, or above scripts when the script folders sit in scripts."""
    # WARNING: owner 2026-11-25: the script folders moved into scripts, so a script is two folders below the root instead of one.
    up = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.basename(up).lower() == "scripts":
        up = os.path.dirname(up)
    return up


def ffmpeg_found():
    """True when an ffmpeg program was found (bundled or on PATH); False when every call to it can only fail."""
    path = _resolve_ffmpeg_path()
    return bool(path) and os.path.isfile(path)


_failed_files_named = cache_manager.flags("files named at their first failure")


def failed_file_name(path):
    """The file name for a failure line; the first failure of a file in this run also writes its full path and what ffmpeg opens for it."""
    # WARNING: owner 2026-12-24 (README 522su point 2): a file that fails is named once by its full path and what was opened, so the drive or share it is on can be told.
    text = str(path or "")
    name = os.path.basename(text)
    if text and text not in _failed_files_named:
        _failed_files_named.add(text)
        try:
            opened = probe_target(text)
        except Exception as _target_error:
            opened = "unknown (%s)" % _target_error
        log.info("[FILE PATH] %s is %s%s", name, text, "" if opened == text else "; ffmpeg opens it as %s" % opened)
    return name


def _helper_said(result):
    """The last line a helper program wrote to its error output, or "no error text"; for the line that says why it failed."""
    # WARNING: owner 2026-12-24 (README 522su point 1): a helper program that fails is logged with its exit code and its own last error line.
    raw = getattr(result, "stderr", None) or b""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return lines[-1].strip()[:200] if lines else "no error text"


def _note_ffmpeg_version(path):
    """Writes once, on a background thread, which version the found ffmpeg is, or that it does not start, so a log of failures shows whether the program itself runs."""
    # WARNING: owner 2026-12-24 (README 522su point 5): which ffmpeg each process uses and whether it runs is written at the first use.
    def _run():
        try:
            result = _heavy_run([path, "-hide_banner", "-version"], capture_output=True, timeout=_wait_s("WAIT_MEDIA_RUN_TIMEOUT", 15), stdin=subprocess.DEVNULL)
            first = (result.stdout or b"").decode("utf-8", "replace").strip().splitlines()
            if result.returncode == 0 and first:
                log.info("[FFMPEG] %s (%s)", first[0][:160], path)
            else:
                log.warning("[FFMPEG] %s did not run: exit %s, %s", path, result.returncode, _helper_said(result))
        except Exception as error:
            log.warning("[FFMPEG] %s did not run: %s", path, error)
    job_manager.thread("ffmpeg-version", _run, lane="probe").start()


def _resolve_ffmpeg_path():
    global _ffmpeg_exe_path, _ffmpeg_resolved
    if _ffmpeg_resolved:
        return _ffmpeg_exe_path
    _ffmpeg_resolved = True

    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"

    meipass = getattr(sys, "_MEIPASS", None)
    exe_dir = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else None
    src_dir = _project_root()

    # WARNING: owner 2026-11-26: the app's own tools live in tools (tools/vlc, tools/7zip, tools/ffmpeg); ffmpeg.exe at the top of a copy is the place builds before 2.2.9 had it.
    # WARNING: owner logs 2026-11-27 (send_logs71, tray11): the 2.2.9 build has ffmpeg.exe straight in _internal/tools, not in tools/ffmpeg; it was found nowhere, so loudness, live captions and the server's caption scan all failed. tools/ffmpeg.exe is looked for too.
    for base_dir in (meipass, exe_dir, src_dir):
        if not base_dir:
            continue
        for candidate in (os.path.join(base_dir, "tools", "ffmpeg", exe_name), os.path.join(base_dir, "tools", exe_name),
                          os.path.join(base_dir, exe_name)):
            if os.path.exists(candidate):
                _ffmpeg_exe_path = candidate
                log.info("[FFMPEG] Using bundled binary: %s", candidate)
                _note_ffmpeg_version(candidate)
                return _ffmpeg_exe_path

    found_on_path = shutil.which(exe_name)
    if found_on_path:
        log.info("[FFMPEG] No bundled binary found; using PATH copy: %s", found_on_path)
        _ffmpeg_exe_path = found_on_path
        _note_ffmpeg_version(found_on_path)
        return _ffmpeg_exe_path

    log.warning("[FFMPEG] No bundled binary and none found on PATH -- "
                "loudness normalization will stay disabled (gain=1.0) until "
                "one is available.")
    _ffmpeg_exe_path = exe_name
    return _ffmpeg_exe_path


_resolved_main_dir = None


def resolve_main_dir():
    global _resolved_main_dir
    if _resolved_main_dir is not None:
        return _resolved_main_dir

    if getattr(sys, "frozen", False):
        candidates = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, "assets"))
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "assets"))
        for candidate in candidates:
            if os.path.isdir(candidate):
                _resolved_main_dir = candidate
                log.info("[MAIN DIR] Found existing 'assets' folder at: %s", candidate)
                return _resolved_main_dir
        for candidate in candidates:
            old = os.path.join(os.path.dirname(candidate), "main")
            if os.path.isdir(old):
                _resolved_main_dir = old
                log.error("[MAIN DIR] the folder was not renamed to assets, the old main folder is used: %s", old)
                return _resolved_main_dir
        _resolved_main_dir = candidates[0]
        log.warning("[MAIN DIR] No existing 'assets' folder found in any candidate "
                    "location; defaulting to %s", _resolved_main_dir)
        return _resolved_main_dir

    _resolved_main_dir = os.path.join(_project_root(), "assets")
    if not os.path.isdir(_resolved_main_dir) and os.path.isdir(os.path.join(_project_root(), "main")):
        _resolved_main_dir = os.path.join(_project_root(), "main")
        log.error("[MAIN DIR] the folder was not renamed to assets, the old main folder is used: %s", _resolved_main_dir)
    return _resolved_main_dir


# ============================================================================
# SECTION: Saved data folder (assets/data)
# ============================================================================
# WARNING: owner 2026-11-26: "Move all folders that hold scans to a folder called data root/assets/data/media_library and loudness and .json/server and user, have the next update clear the rest of the old folders and move that data to the new folder"; "all the moved files and folders going to data will move the already saved schedule/loudness/server .json/ etc with it so it dont get lost or deleted". Every folder of scan results, the server and user channel files, the saved station positions and the measured drive and scan-speed results live under assets/data; the old places are moved in by the program itself, so nothing saved is lost, and the logs folder holds only logs.

# VALUES CHANGE HERE: the data folder's name inside main, the channel-file folder, and the saved files that once lived in the logs folder (the scan-result folders moved into it are named in DATA_FOLDERS_FROM_MAIN in update_helper.py).
SCAN_DATA_FOLDER_NAME = "data"
SERVER_DATA_FOLDER_NAME = ".json"
DATA_FILES_FROM_LOGS = ("playback_runtime.json", "drive_profiles.json", "scan_capacity.json")

_scan_data_adopted = set()


def adopt_into_data_folder(old_path, new_path, label):
    """Moves one old data folder or file to its place in assets/data: the whole of it when the new place is empty, else (a folder) each entry the new place does not have yet; a clashing entry stays where it was, never overwritten. Returns the place to use now: the new one, or the old one when Windows would not let it move (a file held open) and the new place does not exist yet, so nothing reads an empty folder; the move is tried again next time. Never raises."""
    if os.path.normcase(os.path.abspath(old_path)) == os.path.normcase(os.path.abspath(new_path)) or not os.path.exists(old_path):
        return new_path
    try:
        os.makedirs(os.path.dirname(new_path), exist_ok=True)
        if not os.path.exists(new_path):
            os.replace(old_path, new_path)
            log.info("[DATA FOLDER] moved %s into %s", old_path, new_path)
            return new_path
        if not (os.path.isdir(old_path) and os.path.isdir(new_path)):
            log.warning("[DATA FOLDER] %s: kept %s because %s already exists", label, old_path, new_path)
            return new_path
        left = []
        for name in sorted(os.listdir(old_path)):
            source = os.path.join(old_path, name)
            target = os.path.join(new_path, name)
            if os.path.exists(target):
                if os.path.isdir(source) and os.path.isdir(target):
                    adopt_into_data_folder(source, target, label)
                    if os.path.exists(source):
                        left.append(name)
                else:
                    left.append(name)
                continue
            os.replace(source, target)
        if left:
            log.warning("[DATA FOLDER] %s: kept in %s because the new folder already has them: %s", label, old_path, ", ".join(left[:8]))
        else:
            os.rmdir(old_path)
            log.info("[DATA FOLDER] merged %s into %s", old_path, new_path)
        return new_path
    except OSError as move_error:
        log.warning("[DATA FOLDER] %s: could not move %s into %s yet (%s); the old place is used until the next start", label, old_path, new_path, move_error)
        return old_path if not os.path.exists(new_path) else new_path


def main_dir_for_base(base_dir):
    """The assets folder of the install or source copy at base_dir: <base>/_internal/assets in an installed build, else <base>/assets; the same folder resolve_main_dir finds for the running program."""
    for candidate in (os.path.join(base_dir, "_internal", "assets"), os.path.join(base_dir, "assets")):
        if os.path.isdir(candidate):
            return candidate
    for candidate in (os.path.join(base_dir, "_internal", "main"), os.path.join(base_dir, "main")):
        if os.path.isdir(candidate):
            log.error("[MAIN DIR] the folder was not renamed to assets, the old main folder is used: %s", candidate)
            return candidate
    internal = os.path.join(base_dir, "_internal")
    return os.path.join(internal if os.path.isdir(internal) else base_dir, "assets")


def resolve_data_dir():
    """assets/data, the home of everything the program saves."""
    return os.path.join(resolve_main_dir(), SCAN_DATA_FOLDER_NAME)


def resolve_scan_folder(name, main_dir=None):
    """The folder of one kind of scan result (media_library, loudness, captions, visualizer_analysis, saved captions) in assets/data, moving the old assets/<name> folder in on first use."""
    main = main_dir or resolve_main_dir()
    new_dir = os.path.join(main, SCAN_DATA_FOLDER_NAME, name)
    old_dir = os.path.join(main, name)
    key = (os.path.normcase(os.path.abspath(old_dir)), name)
    if key in _scan_data_adopted and os.path.isdir(new_dir):
        return new_dir
    use = adopt_into_data_folder(old_dir, new_dir, name)
    if use == new_dir:
        _scan_data_adopted.add(key)
    return use


def data_file_for_base(base_dir, name):
    """One saved file that once lived in <base>/logs (station positions, drive profiles, scan speed): its place in assets/data, moving the old copy in on first use; the old copy while Windows will not let it move."""
    new_path = os.path.join(main_dir_for_base(base_dir), SCAN_DATA_FOLDER_NAME, name)
    return adopt_into_data_folder(os.path.join(base_dir, "logs", name), new_path, name)


def saved_captions_root():
    """The folder that holds the saved captions folder (saved_captions joins "saved captions" on): assets/data, with the old assets/saved captions moved in first."""
    # WARNING: owner 2026-11-26: every folder of scan results lives in assets/data
    return os.path.dirname(resolve_scan_folder("saved captions"))


def visualizer_cache_root():
    """The folder that holds visualizer_analysis (audio_analysis joins the name on): assets/data, with the old assets/visualizer_analysis moved in first."""
    return os.path.dirname(resolve_scan_folder("visualizer_analysis"))


# ============================================================================
# SECTION: Bezel discovery
# ============================================================================


# WARNING: read by ui.py's _aa_rounded_rect.
CRT_WARP_ACTIVE = False

_bezel_style_files_cache = {"key": None, "files": [], "checked_at": 0.0}
# WARNING: the fallback number below must match BEZEL_STYLE_DISCOVERY_TTL_SEC in performance_governor.py; it is used only when that module fails to import.
_BEZEL_STYLE_DISCOVERY_TTL_SEC = _perf_governor.BEZEL_STYLE_DISCOVERY_TTL_SEC if _perf_governor is not None else 2.0

_bezel_dir_cache = {"dir": None, "checked_at": 0.0}
_BEZEL_DIR_RECHECK_TTL_SEC = _BEZEL_STYLE_DISCOVERY_TTL_SEC


def resolve_splash_images_dir():
    """Returns the folder that holds each console's splash images, the game menu background (MENU) and the watermarks (WATERMARK)."""
    return os.path.join(resolve_main_dir(), "images", "splash screen images")


# WARNING: these folders share the splash images folder but hold no console load screen, so they never get a splash file found by name.
_SPLASH_NOT_A_CONSOLE = ("MENU", "WATERMARK")


def console_splash_file(console_key, picked_path=""):
    """Returns the splash file a console's load screen shows: the file the owner picked when it is on disk, else <CONSOLE>SplashScreen.png in that console's splash images folder when it is there, else ''."""
    if picked_path and os.path.isfile(picked_path):
        return picked_path
    key = str(console_key or "")
    if not key or key in _SPLASH_NOT_A_CONSOLE:
        return ""
    found = os.path.join(resolve_splash_images_dir(), key, key + "SplashScreen.png")
    return found if os.path.isfile(found) else ""


def resolve_bezel_dir():
    now = time.monotonic()
    cached = _bezel_dir_cache
    if cached["dir"] is not None and (now - cached["checked_at"]) < _BEZEL_DIR_RECHECK_TTL_SEC:
        return cached["dir"]
    d = os.path.join(resolve_main_dir(), "images", "bezel")
    if not os.path.isdir(d):
        d = os.path.join(resolve_main_dir(), "images", "border")
    cached["dir"] = d
    cached["checked_at"] = now
    return d


def discover_bezel_style_files():
    """Bezel images available for the Channels-menu Bezel style selector, in style order."""
    import time as _time_bezel
    b_dir = resolve_bezel_dir()
    cached = _bezel_style_files_cache
    now = _time_bezel.monotonic()
    if (cached["key"] is not None
            and cached["key"][0] == b_dir
            and (now - cached["checked_at"]) < _BEZEL_STYLE_DISCOVERY_TTL_SEC):
        return cached["files"]

    try:
        _dir_fingerprint = (os.path.getmtime(b_dir), len(os.listdir(b_dir))) if os.path.isdir(b_dir) else None
    except Exception as _swallowed_error:
        _log_swallowed("discover_bezel_style_files: _dir_fingerprint = (os.path.getmtime(b_dir), len(os.listdir(b_dir))...", _swallowed_error)
        _dir_fingerprint = None
    _cache_key = (b_dir, _dir_fingerprint)
    cached["checked_at"] = now
    if cached["key"] == _cache_key:
        return cached["files"]

    files = []
    if os.path.isdir(b_dir):
        exts = (".png", ".jpg", ".jpeg", ".bmp", ".gif")
        unnumbered_path = None
        numbered = {}
        try:
            for f in os.listdir(b_dir):
                stem, ext = os.path.splitext(f)
                if ext.lower() not in exts:
                    continue
                if stem.lower() in ("bezel", "border") and unnumbered_path is None:
                    unnumbered_path = os.path.join(b_dir, f)
                    continue
                m = re.match(r"^(?:bezel|border)(\d+)$", stem, re.IGNORECASE)
                if m:
                    numbered[int(m.group(1))] = os.path.join(b_dir, f)
        except Exception as e:
            log.warning("discover_bezel_style_files: could not list %s: %s", b_dir, e)

        ordered_numbered = [numbered[n] for n in sorted(numbered.keys())]
        if unnumbered_path is not None:
            files = [unnumbered_path] + ordered_numbered
        else:
            files = ordered_numbered

    cached["key"] = _cache_key
    cached["files"] = files
    return files


def bezel_style_count():
    """How many selectable bezel styles are available."""
    return max(1, len(discover_bezel_style_files()))


_holiday_bezel_files_cache = {"key": None, "files": {}, "checked_at": 0.0}


def discover_holiday_bezel_files():
    """Holiday bezel images next to the normal bezels, as {(holiday key, '', '1' or '2'): path}; bezelChristmas goes with bezel, bezelChristmas1 with bezel1 and bezelChristmas2 with bezel2."""
    b_dir = resolve_bezel_dir()
    cached = _holiday_bezel_files_cache
    now = time.monotonic()
    if (cached["key"] is not None and cached["key"][0] == b_dir
            and (now - cached["checked_at"]) < _BEZEL_STYLE_DISCOVERY_TTL_SEC):
        return cached["files"]
    try:
        fingerprint = (os.path.getmtime(b_dir), len(os.listdir(b_dir))) if os.path.isdir(b_dir) else None
    except Exception as e:
        log.warning("discover_holiday_bezel_files: could not read %s: %s", b_dir, e)
        fingerprint = None
    cache_key = (b_dir, fingerprint)
    cached["checked_at"] = now
    if cached["key"] == cache_key:
        return cached["files"]
    files = {}
    if fingerprint is not None:
        try:
            for name in sorted(os.listdir(b_dir)):
                stem, ext = os.path.splitext(name)
                if ext.lower() not in (".png", ".jpg", ".jpeg", ".bmp", ".gif"):
                    continue
                found = re.match(r"^(?:bezel|border)(halloween|christmas|thanksgiving)([12]?)$", stem, re.IGNORECASE)
                if found:
                    files.setdefault((found.group(1).lower(), found.group(2)), os.path.join(b_dir, name))
        except Exception as e:
            log.warning("discover_holiday_bezel_files: could not list %s: %s", b_dir, e)
    cached["key"] = cache_key
    cached["files"] = files
    return files


def holiday_bezel_path_for(style_path, holiday_key):
    """The holiday image that replaces a bezel style file (bezel, bezel1 or bezel2) for a holiday, or None when there is none."""
    if not style_path or holiday_key not in HOLIDAY_KEYS:
        return None
    found = re.match(r"^(?:bezel|border)(\d*)$", os.path.splitext(os.path.basename(style_path))[0], re.IGNORECASE)
    if not found or found.group(1) not in ("", "1", "2"):
        return None
    return discover_holiday_bezel_files().get((holiday_key, found.group(1)))


def holiday_loading_image_path(loading_dir, holiday_key, base_name="retro_tv_loading"):
    """The holiday's boot loading image next to the normal one (retro_tv_loadingChristmas.png goes with retro_tv_loading.png), or None when there is none."""
    if holiday_key not in HOLIDAY_KEYS:
        return None
    try:
        if not os.path.isdir(loading_dir):
            return None
        wanted = (str(base_name) + holiday_key).lower()
        for name in sorted(os.listdir(loading_dir)):
            stem, ext = os.path.splitext(name)
            if stem.lower() == wanted and ext.lower() in (".png", ".jpg", ".jpeg", ".bmp"):
                return os.path.join(loading_dir, name)
    except Exception as e:
        log.warning("holiday_loading_image_path: could not list %s: %s", loading_dir, e)
    return None


# ============================================================================
# SECTION: Data-folder resolution
# ============================================================================


_loudness_dir_ready = False


def resolve_loudness_dir():
    """Return the program's own folder for loudness work files."""
    global _loudness_dir_ready
    path = resolve_scan_folder("loudness")
    if not _loudness_dir_ready:
        try:
            os.makedirs(path, exist_ok=True)
            _loudness_dir_ready = True
        except OSError as e:
            log.warning("[LOUDNESS DIR] could not create %s: %s", path, e)
    return path


_captions_dir_ready = False


def resolve_captions_dir():
    """Return the program's own folder for generated/extracted caption files (.srt)."""
    global _captions_dir_ready
    path = resolve_scan_folder("captions")
    if not _captions_dir_ready:
        try:
            os.makedirs(path, exist_ok=True)
            _captions_dir_ready = True
        except OSError as e:
            log.warning("[CAPTIONS DIR] could not create %s: %s", path, e)
    return path


# ============================================================================
# SECTION: Caption sources & cue parsing
# ============================================================================


CAPTION_SIDECAR_EXTS = (".srt", ".vtt", ".ass", ".ssa", ".sub", ".smi")
# WARNING: the fallback number below must match CAPTION_FILE_BUILD_TRIES in performance_governor.py; it is used only when that module fails to import.
CAPTION_FILE_BUILD_TRIES = _perf_governor.CAPTION_FILE_BUILD_TRIES if _perf_governor is not None else 2

_TEXT_SUBTITLE_CODECS = ("subrip", "ass", "ssa", "webvtt", "mov_text", "text")


# ============================================================================
# SECTION: Caption start-up helpers
# ============================================================================
# WARNING: the fallback numbers below must match HEADER_PROBE_SHARE_SECONDS, HEADER_PROBE_SHARE_MAX_ENTRIES in performance_governor.py; they are used only when that module fails to import.
_HEADER_PROBE_SHARE_SECONDS = _perf_governor.HEADER_PROBE_SHARE_SECONDS if _perf_governor is not None else 120.0
_HEADER_PROBE_SHARE_MAX_ENTRIES = _perf_governor.HEADER_PROBE_SHARE_MAX_ENTRIES if _perf_governor is not None else 64
_header_probe_share = {}
_header_probe_share_lock = threading.Lock()


def _playing_file_scope(active):
    """Priority scope for the playing file's caption start-up; a no-op for background callers."""
    if active and _perf_governor is not None:
        return _perf_governor.priority_scope()
    return contextlib.nullcontext()


def _shared_header_probe(file_path, timeout):
    """combined_header_probe(), reusing a successful result for the same unchanged file for a short time."""
    import media_library as _ml
    try:
        _mtime, _size = file_stat_key(file_path)
        key = (os.path.normpath(file_path).lower(), _mtime, _size)
    except OSError as _swallowed_error:
        _log_swallowed("_shared_header_probe: st = os.stat(file_path)", _swallowed_error)
        return _ml.combined_header_probe(file_path, timeout=timeout)
    now = time.monotonic()
    with _header_probe_share_lock:
        hit = _header_probe_share.get(key)
        if hit is not None and now - hit[0] <= _HEADER_PROBE_SHARE_SECONDS:
            return hit[1]
    result = _ml.combined_header_probe(file_path, timeout=timeout)
    if result.ok:
        with _header_probe_share_lock:
            _header_probe_share[key] = (time.monotonic(), result)
            if len(_header_probe_share) > _HEADER_PROBE_SHARE_MAX_ENTRIES:
                for stale in sorted(_header_probe_share, key=lambda k: _header_probe_share[k][0])[
                        :len(_header_probe_share) - _HEADER_PROBE_SHARE_MAX_ENTRIES]:
                    _header_probe_share.pop(stale, None)
    return result


def _server_owned_file(file_path):
    """True when this User PC plays the file from its server (server_remote_files.server_owns)."""
    try:
        import server_remote_files
        return server_remote_files.server_owns(file_path)
    except Exception as owns_error:
        _log_swallowed("_server_owned_file: asking whether the server owns %s" % os.path.basename(str(file_path)), owns_error)
        return False


def _probe_embedded_subtitle_streams(file_path):
    """List the subtitle streams in a video file's container (header read only); for a file the server owns, the streams the server sent with its facts, never read over the network."""
    if not file_path:
        return []
    # WARNING: owner 2026-12-14 (send_logs32: 27 caption track looks of the server's files timed out after 6 to 15 s, each read over the network as a channel loaded; "caption checks not reading over the network during a change"): the server already read the file's header and sent its subtitle streams.
    if _server_owned_file(file_path):
        try:
            import media_library as _ml
            entry = _ml.shared_probe_library().get_cached_known(file_path) or {}
        except Exception as facts_error:
            _log_swallowed("_probe_embedded_subtitle_streams: reading what the server sent for %s" % os.path.basename(str(file_path)), facts_error)
            entry = {}
        streams = entry.get("subtitle_streams")
        return list(streams) if isinstance(streams, list) else []
    if not _cached_path_exists(file_path):
        return []
    result = _shared_header_probe(file_path, 15)
    if not result.ok:
        if result.error not in ("path_missing",):
            log.warning("_probe_embedded_subtitle_streams: failed for %s: %s",
                        file_path, result.error)
        return []
    return result.subtitle_streams


_ENGLISH_LABELS = {"en", "eng", "english", "en-us", "en-gb", "en_us", "en_gb"}
_IGNORED_SIDECAR_LABELS = {"forced", "commentary", "signs", "songs"}
_SIDECAR_LABEL_NOISE = {"sdh", "cc", "hi", "default", "captions", "caption", "subs", "sub"}
_BAKED_NAME_RE = re.compile(
    r"(?<![a-z0-9])(hard[\W_]*sub(?:s|bed)?|hard[\W_]*coded|burn(?:ed|t)?[\W_]*in|open[\W_]*captions?)(?![a-z0-9])",
    re.I)
# WARNING: owner 2026-11-23: "Annabelle Comes Home.2019.HC.HDRip..." got English captions over its burned-in subtitles; "HC" is the release tag for hard-coded subtitles. It counts only as a word of its own next to a release tag (HDRip, WEBRip, 1080p ...), so a title that merely holds those letters is never taken for it.
_RELEASE_TAG = r"(?:\d{3,4}p|hd[\W_]*rip|web[\W_]*(?:rip|dl)|br[\W_]*rip|blu[\W_]*ray|dvd[\W_]*rip|hd[\W_]*tv|hd[\W_]*cam|hd[\W_]*ts|cam[\W_]*rip|x26[45]|xvid)"
_BAKED_HC_TAG_RE = re.compile(
    r"(?<![a-z0-9])(?:hc[\W_]+" + _RELEASE_TAG + r"|" + _RELEASE_TAG + r"[\W_]+hc)(?![a-z0-9])", re.I)


def _sidecar_rank(stem_lower, candidate_name_lower):
    """Ranks a directory entry as a caption sidecar of the video named stem_lower; None when it is not one, else a sortable tuple where lower is better."""
    root, ext = os.path.splitext(candidate_name_lower)
    if ext not in CAPTION_SIDECAR_EXTS:
        return None
    if root == stem_lower:
        return (0, CAPTION_SIDECAR_EXTS.index(ext), "")
    if not root.startswith(stem_lower + "."):
        return None
    labels = [t for t in root[len(stem_lower) + 1:].split(".") if t]
    if not labels or any(t in _IGNORED_SIDECAR_LABELS for t in labels):
        return None
    language = [t for t in labels if t not in _SIDECAR_LABEL_NOISE]
    if len(language) > 1:
        return None
    if not language or language[0] in _ENGLISH_LABELS:
        return (1, CAPTION_SIDECAR_EXTS.index(ext), "")
    if re.fullmatch(r"[a-z]{2,3}(?:[-_][a-z0-9]{2,4})?", language[0]):
        return (2, CAPTION_SIDECAR_EXTS.index(ext), language[0])
    return None


def _find_sidecar_caption_file(file_path):
    """Look next to `file_path` for its caption file: same name plus .srt/.vtt/etc., or with a language label (movie.en.srt)."""
    if not file_path:
        return None
    # WARNING: owner 2026-11-29 (S321): for a server's file the server says which caption file sits beside it, so this PC never lists the server's folder over the share.
    try:
        import server_remote_files as _srf
        _told = _srf.server_caption_file(file_path)
    except Exception as _swallowed_error:
        _log_swallowed("_find_sidecar_caption_file: the server's caption file note", _swallowed_error)
        _told = None
    if _told is not None:
        return _told or None
    folder, name = os.path.split(file_path)
    stem_lower = os.path.splitext(name)[0].lower()
    base, _ = os.path.splitext(file_path)
    for ext in CAPTION_SIDECAR_EXTS:
        candidate = base + ext
        # WARNING: owner 2026-12-29 (send_logs108: "both captions scans is on ... neither load bar is active in the tray"): drive F: was slow to answer for some seconds, every caption file asked about read as there, and the captions scan passed over all 1690 videos as captioned until the server was started again. Only a caption file the drive says is there counts.
        if _path_status(candidate) == PATH_PRESENT:
            return candidate
    if _on_server_share(file_path):
        # WARNING: owner 2026-11-30: "yes we are moving over to HTTP fully"; a server's folder is never listed over the share (the server names its caption file, above).
        return None
    try:
        names = os.listdir(folder or ".")
    except OSError as _swallowed_error:
        _log_swallowed("_find_sidecar_caption_file: names = os.listdir(folder or '.')", _swallowed_error)
        return None
    best = None
    for entry in names:
        rank = _sidecar_rank(stem_lower, entry.lower())
        if rank is None:
            continue
        if best is None or rank < best[0]:
            best = (rank, entry)
    if best is None:
        return None
    return os.path.join(folder, best[1])


def filename_says_captions_baked_in(file_path):
    """True when the file's own name says the subtitles are part of the picture (hardsub, hardcoded, burned-in, open captions, or the release tag HC next to another release tag)."""
    if not file_path:
        return False
    name = os.path.basename(file_path)
    return bool(_BAKED_NAME_RE.search(name) or _BAKED_HC_TAG_RE.search(name))


def _caption_file_is_usable(path):
    """True when a caption file exists, is not empty and holds at least one readable cue."""
    if not path:
        return False
    if _on_server_share(path):
        # WARNING: owner 2026-11-30 ("audit anything still using the share"): a server's caption file is sized over HTTP and read over HTTP (parse_caption_cues reads through read_text_file).
        try:
            return file_size(path) > 0 and bool(parse_caption_cues(path))
        except OSError as _size_err:
            log.warning("[CAPTIONS] the server's caption file %s could not be sized over HTTP: %s", failed_file_name(str(path)), _size_err)
            return False
    return os.path.isfile(path) and os.path.getsize(path) > 0 and bool(parse_caption_cues(path))


def _build_caption_srt(command_before_output, out_path, timeout, label, use_io_slot):
    """Builds one .srt with ffmpeg into a part file, checks that it holds readable cues and only then moves it to its final name; a bad one is deleted and the build is done once more. True when out_path holds a good file."""
    import subprocess
    _stem, _ext = os.path.splitext(out_path)
    part_path = _stem + ".part" + _ext
    for attempt in range(1, CAPTION_FILE_BUILD_TRIES + 1):
        try:
            if os.path.isfile(part_path):
                os.remove(part_path)
        except OSError as _swallowed_error:
            _log_swallowed("_build_caption_srt: os.remove(part_path)", _swallowed_error)
        command = list(command_before_output) + ["-f", "srt", part_path]
        if use_io_slot:
            with _fast_disk_io_slot(label):
                made = _heavy_run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, stdin=subprocess.DEVNULL)
        else:
            made = _heavy_run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL)
        if _caption_file_is_usable(part_path):
            os.replace(part_path, out_path)
            return True
        log.warning("[CAPTION FILE] %s came out empty or unreadable (try %d of %d; ffmpeg exit %s: %s)", label, attempt, CAPTION_FILE_BUILD_TRIES,
                    getattr(made, "returncode", "?"), _helper_said(made))
    try:
        if os.path.isfile(part_path):
            os.remove(part_path)
    except OSError as _swallowed_error:
        _log_swallowed("_build_caption_srt: os.remove(part_path) after the last try", _swallowed_error)
    return False


# WARNING: the fallback below must match EMBEDDED_SUBTITLE_RETRY_AFTER_FAIL_SECONDS in performance_governor.py; it is used only when that module fails to import.
EMBEDDED_SUBTITLE_RETRY_AFTER_FAIL_SECONDS = _perf_governor.EMBEDDED_SUBTITLE_RETRY_AFTER_FAIL_SECONDS if _perf_governor is not None else 1800.0
# WARNING: the fallback below must match EMBEDDED_SUBTITLE_RETRY_BACKOFF_SECONDS in performance_governor.py; it is used only when that module fails to import.
EMBEDDED_SUBTITLE_RETRY_BACKOFF_SECONDS = _perf_governor.EMBEDDED_SUBTITLE_RETRY_BACKOFF_SECONDS if _perf_governor is not None else (1800.0, 7200.0, 21600.0, 86400.0)
_embedded_subtitle_failed_at = {}
_embedded_subtitle_fail_count = {}
_embedded_subtitle_failed_lock = threading.Lock()


def _extract_embedded_subtitle_to_file(file_path, stream_index, out_path, timeout=30):
    """Remux one text-based embedded subtitle stream to a standalone .srt with no re-encode, checked before it is used."""
    # WARNING: owner 2026-11-14: on the CRT PC the same big file on the share was pulled again every 30 s, each try reading the whole file over the network while the viewer changed channels; a failed file waits EMBEDDED_SUBTITLE_RETRY_AFTER_FAIL_SECONDS before the next try.
    # WARNING: owner 2026-11-15: captions are live (the speech model reads the audio as the show plays); pulling a subtitle track out of a file on a share reads the whole file over the network and timed out 115 times in one CRT log, so a file on a share is never pulled and its captions come live.
    if _is_network_path(file_path):
        return False
    _key = os.path.normpath(str(file_path)).lower()
    with _embedded_subtitle_failed_lock:
        _failed_at = _embedded_subtitle_failed_at.get(_key)
    # WARNING: owner 2026-11-15: the CRT log showed 115 pulls that each ran the full 30 s timeout reading a whole share file, the same few files every 30 minutes for 8 hours; each further failure of the same file waits longer (EMBEDDED_SUBTITLE_RETRY_BACKOFF_SECONDS), and a success starts the count again.
    with _embedded_subtitle_failed_lock:
        _fails = _embedded_subtitle_fail_count.get(_key, 0)
    _wait_s = EMBEDDED_SUBTITLE_RETRY_BACKOFF_SECONDS[min(max(_fails, 1), len(EMBEDDED_SUBTITLE_RETRY_BACKOFF_SECONDS)) - 1] if _fails else EMBEDDED_SUBTITLE_RETRY_AFTER_FAIL_SECONDS
    if _failed_at is not None and time.monotonic() - _failed_at < _wait_s:
        return False
    ok = False
    try:
        ok = _build_caption_srt(
            [_resolve_ffmpeg_path(), "-nostdin", "-y", "-i", probe_target(file_path), "-map", f"0:{stream_index}", "-c:s", "srt"],
            out_path, timeout, f"extract_subs({os.path.basename(file_path)})", True)
    except Exception as e:
        _log_embedded_subtitle_failure(file_path, e)
    with _embedded_subtitle_failed_lock:
        if ok:
            _embedded_subtitle_fail_count.pop(_key, None)
            _embedded_subtitle_failed_at.pop(_key, None)
        else:
            _embedded_subtitle_failed_at[_key] = time.monotonic()
            _embedded_subtitle_fail_count[_key] = _embedded_subtitle_fail_count.get(_key, 0) + 1
    return ok


def _burned_in_verdict(file_path, allow_scan=True):
    """Stored burned-in verdict (True/False) for the file, scanning it once if allowed; None when unknown."""
    try:
        import media_library as _ml
        lib = _ml.shared_probe_library()
        verdict = lib.get_burned_in_verdict(file_path)
        # WARNING: owner 2026-11-14: a server's file is decided by the server and arrives with its facts; a User PC never decodes it over the share (a CRT PC spent seconds of every channel load doing so).
        if verdict is None and allow_scan:
            try:
                import server_remote_files as _srf
                if _srf.server_owns(file_path):
                    allow_scan = False
            except Exception as exc:
                log.debug("_burned_in_verdict: server ownership check failed for %s: %s", file_path, exc)
        if verdict is None and allow_scan:
            verdict = lib.detect_burned_in_if_needed(file_path)
        return verdict
    except Exception as e:
        log.warning("_burned_in_verdict: failed for %s: %s", file_path, e)
        return None


# ============================================================================
# SECTION: File facts hub access (caption source, playability verdicts, loudness retry timers)
# ============================================================================

_file_facts_hub_singleton = None
_file_facts_hub_failed = False
_file_facts_hub_lock = threading.Lock()
_NO_FILE_FACTS = {"caption_kind": None, "caption_srt_path": None, "unplayable_strikes": None,
                  "unplayable_reason": None, "confirmed_unplayable": False, "confirmed_no_audio": False,
                  "no_audio_reason": None, "loudness_timeout_streak": None, "loudness_next_retry_ts": None}


def get_file_facts_hub():
    """The one shared FileFactsHub, or None when the library cannot open."""
    global _file_facts_hub_singleton, _file_facts_hub_failed
    if _file_facts_hub_singleton is not None or _file_facts_hub_failed:
        return _file_facts_hub_singleton
    with _file_facts_hub_lock:
        if _file_facts_hub_singleton is None and not _file_facts_hub_failed:
            try:
                import media_library as _ml
                _file_facts_hub_singleton = _ml.shared_file_facts_hub()
            except Exception as e:
                _file_facts_hub_failed = True
                log.warning("get_file_facts_hub: the library could not open, so per-file caption, playability and loudness-retry facts are unavailable: %s", e)
    return _file_facts_hub_singleton


def file_facts(file_path):
    """One file's caption source, playability verdicts and loudness retry timers from the library; every field reads as nothing on record when the library is unavailable."""
    hub = get_file_facts_hub()
    if hub is None or not file_path:
        return dict(_NO_FILE_FACTS)
    return hub.read(file_path)


def file_is_confirmed_bad(file_path):
    """True when the library holds a confirmed-unplayable or confirmed-no-audio verdict for the file."""
    facts = file_facts(file_path)
    return bool(facts["confirmed_unplayable"] or facts["confirmed_no_audio"])


def note_caption_source(file_path, kind, srt_path):
    """Saves where a file's overlay captions come from ("embedded" or "sidecar", and the .srt they are read from) so TV stations and the DVD and media player both find them again."""
    hub = get_file_facts_hub()
    if hub is None or not file_path or not srt_path:
        return False
    if not hub.note(file_path, caption_kind=kind, caption_srt_path=srt_path):
        log.warning("note_caption_source: the library could not key %s, so its caption source was not saved", file_path)
        return False
    return True


def resolve_caption_source(file_path):
    """Looks up the caption source of a file ahead of ASR and returns a dict whose "kind" says where the captions come from, or None when live transcription may take over."""
    result = {"kind": None, "srt_path": None, "stream_index": None,
              "mtime": None, "size": None, "step_ms": {}}
    # WARNING: send_logs92 01:43:41: Darkwing Duck's caption file was found 11.6 s after its picture started and the log could not say which step took the time; step_ms holds each step's milliseconds for the [CAPTION SOURCE SLOW] line.
    _steps = result["step_ms"]
    _t = [time.monotonic()]

    def _step(name):
        _now = time.monotonic()
        _steps[name] = int((_now - _t[0]) * 1000)
        _t[0] = _now

    if not file_path or not _cached_path_exists(file_path):
        return result
    try:
        result["mtime"], result["size"] = file_stat_key(file_path)
    except OSError as _swallowed_error:
        _log_swallowed("resolve_caption_source: st = os.stat(file_path)", _swallowed_error)
        return result
    _step("file check")

    if filename_says_captions_baked_in(file_path):
        result["kind"] = "baked"
        return result

    facts = file_facts(file_path)
    _step("file facts")
    saved_srt = facts["caption_srt_path"]
    if facts["caption_kind"] == "embedded" and saved_srt and _cached_path_exists(saved_srt) and not _caption_file_is_usable(saved_srt):
        log.warning("[CAPTION FILE] the saved captions %s are empty or unreadable, so they are made again", failed_file_name(saved_srt))
    elif facts["caption_kind"] in ("embedded", "sidecar") and saved_srt and _cached_path_exists(saved_srt):
        newer_sidecar = None if facts["caption_kind"] == "sidecar" else _find_sidecar_caption_file(file_path)
        _step("caption file look")
        if not newer_sidecar:
            result["kind"] = "cache"
            result["srt_path"] = saved_srt
            return result

    sidecar = _find_sidecar_caption_file(file_path)
    _step("caption file look")
    if sidecar:
        result["kind"] = "sidecar"
        result["srt_path"] = sidecar
        note_caption_source(file_path, "sidecar", sidecar)
        return result

    _streams = _probe_embedded_subtitle_streams(file_path)
    _step("caption track look")
    for stream in _streams:
        if stream["is_text"]:
            result["kind"] = "embedded"
            result["stream_index"] = stream["index"]
            return result

    # WARNING: owner 2026-11-29 (send_logs91: the burned-in check ran on Flubber, Daddy Day Care and Galaxy Quest with Live Captions and Server Captions off); the caption source only scans for burned-in captions while the check may run, else it uses a verdict already stored.
    _baked = _burned_in_verdict(file_path, allow_scan=burned_in_check_allowed())
    _step("burned-in check")
    if _baked:
        result["kind"] = "baked"
        return result

    return result


def embedded_caption_srt_path(file_path):
    """Where the subtitles extracted from a file's own text stream are kept: one name per file, the same in every run."""
    # WARNING: owner 2026-11-27: "make sure that loudness, captions, etc is deleting its temp files"; the name was made with Python's hash(), which changes every run, so each run extracted the same file's subtitles again into a new copy and left the old one behind.
    digest = hashlib.sha1(os.path.normcase(os.path.normpath(str(file_path))).encode("utf-8", "replace")).hexdigest()[:16]
    return os.path.join(resolve_captions_dir(), "tv_%s.srt" % digest)


def remove_unused_caption_files(in_use):
    """Removes every extracted subtitle copy (tv_*.srt) in the captions folder that no record reads from (in_use: the normalised paths the records name); returns how many went."""
    folder = resolve_captions_dir()
    removed = 0
    try:
        names = os.listdir(folder)
    except OSError as _swallowed_error:
        _log_swallowed("remove_unused_caption_files: listing the captions folder", _swallowed_error)
        return 0
    for name in names:
        full = os.path.join(folder, name)
        if not (name.startswith("tv_") and name.endswith(".srt")) or os.path.normcase(os.path.normpath(full)) in in_use:
            continue
        try:
            os.remove(full)
            removed += 1
        except OSError as _swallowed_error:
            _log_swallowed("remove_unused_caption_files: removing a copy no record reads", _swallowed_error)
    return removed


def _convert_sidecar_to_srt(sidecar_path, timeout=30):
    """Convert an .ass/.ssa/.smi/.sub text sidecar to a cached .srt with ffmpeg, checked before it is used; None when it cannot be converted (for example a bitmap VobSub .sub)."""
    try:
        _mtime, _size = file_stat_key(sidecar_path)
        digest = hashlib.sha1(f"{os.path.normpath(sidecar_path).lower()}|{_size}|{_mtime}".encode("utf-8", "replace")).hexdigest()[:16]
        out_path = os.path.join(resolve_captions_dir(), f"sidecar_{digest}.srt")
        if _caption_file_is_usable(out_path):
            return out_path
        if _build_caption_srt(
                [_resolve_ffmpeg_path(), "-nostdin", "-y", "-i", probe_target(sidecar_path), "-c:s", "srt"],
                out_path, timeout, f"convert_subs({os.path.basename(sidecar_path)})", False):
            return out_path
    except Exception as e:
        log.warning("_convert_sidecar_to_srt: failed for %s: %s", sidecar_path, e)
    return None


_CUE_TAG_RE = None


def parse_caption_cues(srt_or_vtt_path):
    """Parse a .srt or .vtt file into a flat, time-sorted cue list: [(start_ms, end_ms, text), ...]."""
    import re
    global _CUE_TAG_RE
    if _CUE_TAG_RE is None:
        _CUE_TAG_RE = re.compile(r"<[^>]+>|\{[^}]+\}")

    if not srt_or_vtt_path or not _cached_path_exists(srt_or_vtt_path):
        return []
    if os.path.splitext(srt_or_vtt_path)[1].lower() not in (".srt", ".vtt"):
        srt_or_vtt_path = _convert_sidecar_to_srt(srt_or_vtt_path)
        if not srt_or_vtt_path:
            return []
    try:
        raw = read_text_file(srt_or_vtt_path)
    except OSError as e:
        log.warning("parse_caption_cues: could not read %s: %s", srt_or_vtt_path, e)
        return []

    time_re = re.compile(
        r"(\d{1,2}:)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(\d{1,2}:)?(\d{2}):(\d{2})[.,](\d{3})"
    )

    def _to_ms(h, m, s, ms):
        h = int(h.rstrip(":")) if h else 0
        return ((h * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)

    cues = []
    blocks = re.split(r"\r?\n\r?\n+", raw.strip())
    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip() != ""]
        if not lines:
            continue
        time_line_idx = None
        for i, ln in enumerate(lines):
            if time_re.search(ln):
                time_line_idx = i
                break
        if time_line_idx is None:
            continue
        m = time_re.search(lines[time_line_idx])
        start_ms = _to_ms(m.group(1), m.group(2), m.group(3), m.group(4))
        end_ms   = _to_ms(m.group(5), m.group(6), m.group(7), m.group(8))
        text_lines = lines[time_line_idx + 1:]
        text = " ".join(_CUE_TAG_RE.sub("", ln).strip() for ln in text_lines).strip()
        text = (text.replace("&amp;", "&").replace("&lt;", "<")
                    .replace("&gt;", ">").replace("&nbsp;", " "))
        if text and end_ms > start_ms:
            cues.append((start_ms, end_ms, text))

    cues.sort(key=lambda c: c[0])
    return cues


# ============================================================================
# SECTION: ASR model & settings
# ============================================================================


_asr_model_dir_ready = False


def _whisper_dir_has_model(path):
    """True when `path` holds a faster-whisper model (a Hugging Face cache folder or a plain model.bin)."""
    try:
        if not os.path.isdir(path):
            return False
        if os.path.isfile(os.path.join(path, "model.bin")):
            return True
        for entry in os.listdir(path):
            if entry.startswith("models--") and os.path.isdir(os.path.join(path, entry)):
                return True
            if os.path.isfile(os.path.join(path, entry, "model.bin")):
                return True
    except OSError as _swallowed_error:
        _log_swallowed("_whisper_dir_has_model: if not os.path.isdir(path):", _swallowed_error)
        pass
    return False


def resolve_whisper_model_dir():
    """Return the folder holding the faster-whisper model weights: assets/models/whisper (inside _internal in a build)."""
    global _asr_model_dir_ready, _asr_model_dir_choice
    if _asr_model_dir_choice is not None:
        return _asr_model_dir_choice
    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, "assets", "models", "whisper"))
    candidates.append(os.path.join(resolve_main_dir(), "models", "whisper"))
    candidates = list(dict.fromkeys(candidates))
    chosen = next((c for c in candidates if _whisper_dir_has_model(c)), None)
    if chosen is None:
        chosen = candidates[0]
        log.warning("[ASR MODEL DIR] no Whisper model found in any of: %s -- captions need the '%s' model in one of these folders (or a one-time download into %s)",
                    "; ".join(candidates), _ASR_MODEL_SIZE, chosen)
    else:
        log.info("[ASR MODEL DIR] using Whisper model folder %s", chosen)
    try:
        os.makedirs(chosen, exist_ok=True)
        _asr_model_dir_ready = True
    except OSError as e:
        log.warning("[ASR MODEL DIR] could not create %s: %s", chosen, e)
    _asr_model_dir_choice = chosen
    return chosen


_asr_model_dir_choice = None


_ASR_SEMAPHORE = threading.BoundedSemaphore(1)

_ASR_MODEL_SIZE = "small.en"
_ASR_LANGUAGE = "en"
# WARNING: the fallback numbers below must match ASR_BEAM_SIZE, ASR_VAD_PARAMETERS in performance_governor.py; they are used only when that module fails to import.
_ASR_BEAM_SIZE = _perf_governor.ASR_BEAM_SIZE if _perf_governor is not None else 5
_ASR_VAD_PARAMETERS = _perf_governor.ASR_VAD_PARAMETERS if _perf_governor is not None else {"min_silence_duration_ms": 500}
# WARNING: used only when performance_governor.py fails to import; whisper_threads there sets the live thread count.
_ASR_CPU_THREADS = max(4, min(8, (os.cpu_count() or 8) // 2))
_whisper_model = None
_whisper_model_load_failed = False
_whisper_model_lock = threading.Lock()


# WARNING: the thread count is fixed when the model loads; a performance-mode change applies on the next launch.
def _asr_thread_count():
    if _perf_governor is not None:
        try:
            return max(1, int(_perf_governor.whisper_threads(_perf_governor.get_profile())))
        except Exception as _swallowed_error:
            _log_swallowed("_asr_thread_count: return max(1, int(_perf_governor.whisper_threads(_perf_gover", _swallowed_error)
    return _ASR_CPU_THREADS


# WARNING: the fallback numbers below must match LIVE_CAPTION_TIGHT_LEVEL and LIVE_CAPTION_TIGHT_LEAD_SEC in performance_governor.py; they are used only when that module fails to import.
_LIVE_CAPTION_TIGHT_LEVEL = _perf_governor.LIVE_CAPTION_TIGHT_LEVEL if _perf_governor is not None else 3
_LIVE_CAPTION_TIGHT_LEAD_SEC = _perf_governor.LIVE_CAPTION_TIGHT_LEAD_SEC if _perf_governor is not None else 45.0


def _governor_is_tight():
    """True while the governor holds the PC at LIVE_CAPTION_TIGHT_LEVEL or above (the picture is losing frames or the PC is full)."""
    if _perf_governor is None:
        return False
    try:
        return _perf_governor.current_level() >= _LIVE_CAPTION_TIGHT_LEVEL
    except Exception as _swallowed_error:
        _log_swallowed("_governor_is_tight: reading the governor level", _swallowed_error)
        return False


def _live_caption_yields_to_picture(lead):
    """True when the next live caption chunk should wait for the picture: the governor is tight and the captions are more than LIVE_CAPTION_TIGHT_LEAD_SEC ahead of it."""
    return lead is not None and lead > _LIVE_CAPTION_TIGHT_LEAD_SEC and _governor_is_tight()


def _wait_out_tune_hold(stream_too=True):
    """Owner 2026-11-15: a caption chunk does not start while a channel is being tuned: from the channel button until TUNE_CAPTION_START_DELAY_SECONDS after the new channel's first picture; the governor's own limit ends the hold if no picture ever comes."""
    if _perf_governor is None:
        return
    try:
        # WARNING: owner 2026-12-27: woken by the channel change and the streamed show's buffer, not a look every 0.1 s.
        _perf_governor.wait_while_held(lambda: _perf_governor.caption_tune_hold(stream_too=stream_too))
    except Exception as _swallowed_error:
        _log_swallowed("_wait_out_tune_hold", _swallowed_error)


@contextlib.contextmanager
def _asr_slot(label="", hold_sec=0.0, skip_if_held=False, juggled=False):
    """Context manager like `with _ASR_SEMAPHORE:` that yields to live playback, then asks the governor's whisper lane to admit the job; yields True when the job may run, False when skip_if_held is set and the hold expired. juggled: the caller already took its turn with the streamed show's buffer (performance_governor.juggle_turn), so only the channel-change hold applies."""
    _yield_to_live_playback(label)
    _wait_out_tune_hold(stream_too=not juggled)
    _hold = max(0.0, float(hold_sec or 0.0))
    with _gov_gate("whisper_slots", priority=(_hold <= 0.0), timeout=(_hold if _hold > 0.0 else None),
                   label=label) as _admitted:
        if _admitted:
            with _ASR_SEMAPHORE:
                yield True
            return
        if skip_if_held:
            yield False
            return
        with _gov_gate("whisper_slots", priority=True, label=label):
            with _ASR_SEMAPHORE:
                yield True


def _whisper_gate_hold_seconds(lead, expected_chunk_sec):
    """How long the governor may hold the next live chunk back while the caption lead stays safe; 0 when the lead is too small to wait."""
    if _perf_governor is None:
        return 0.0
    try:
        spare = lead - expected_chunk_sec - _perf_governor.WHISPER_GATE_KEEP_LEAD_SECONDS
        return max(0.0, min(spare, _perf_governor.WHISPER_GATE_MAX_HOLD_SECONDS))
    except Exception as _swallowed_error:
        _log_swallowed("_whisper_gate_hold_seconds: spare = lead - expected_chunk_sec - _perf_governor.WHISPER_G", _swallowed_error)
        return 0.0


_caption_memory_refusal_handler = None


def set_caption_memory_refusal_handler(handler):
    """Registers handler(total_gb, available_gb, needed_gb), called when the caption model is refused for lack of free memory."""
    global _caption_memory_refusal_handler
    _caption_memory_refusal_handler = handler


def _caption_memory_allows_load(notify=True):
    """True when there is enough free memory to load the caption model; otherwise logs it, tells the registered handler (unless notify is False: a loudness scan asking for the voice detector must not switch the person's Live Captions off) and returns False."""
    # WARNING: loading the model with too little free memory kills the whole program with no crash log; this check must stay in front of every load.
    if _perf_governor is None:
        return True
    try:
        ok, total_gb, avail_gb, needed_gb = _perf_governor.caption_memory_check()
        if ok and _perf_governor.caption_memory_locked():
            ok = False
    except Exception as e:
        log.warning("[ASR MEMORY] memory check failed, allowing the load: %s", e)
        return True
    # WARNING: Wine test 2026-12-18: "available=7.1GB needed=1.5GB -> REFUSED" read as wrong; the line names the total the PC needs too and which test said no.
    log.info("[ASR MEMORY] total=%.1fGB (needs %.1fGB) available=%.1fGB (needs %.1fGB) room before Windows runs out=%.1fGB -> %s",
             total_gb, float(getattr(_perf_governor, "CAPTION_MODEL_MIN_TOTAL_RAM_GB", 0.0)), avail_gb, needed_gb, _perf_governor.read_commit_gb(),
             "ok" if ok else "REFUSED (%s)" % (_perf_governor.caption_lock_reason() or "not enough memory now"))
    if ok:
        return True
    handler = _caption_memory_refusal_handler if notify else None
    if handler is not None and _perf_governor is not None:
        # WARNING: owner 2026-11-24: live captioning stops for the rest of the run (caption files and saved captions still show); without this every new show would try the load again.
        _perf_governor.caption_mark_no_memory()
    if handler is not None:
        try:
            handler(total_gb, avail_gb, needed_gb)
        except Exception as e:
            log.warning("[ASR MEMORY] refusal handler failed: %s", e)
    return False


def _caption_memory_shed(total_gb, avail_gb, commit_gb):
    """Called by the memory watch when the PC is running out of memory while captions run: tells the program to switch captions off and free the model."""
    handler = _caption_memory_refusal_handler
    if handler is not None:
        handler(total_gb, avail_gb, float(_perf_governor.CAPTION_RUNTIME_MIN_AVAILABLE_RAM_GB))


def _whisper_repo_folder(size=None):
    """The cache folder a model of this size is kept in, the way faster-whisper downloads it: models--<owner>--<name> from faster-whisper's own list (large-v3-turbo comes from mobiuslabsgmbh, the others from Systran)."""
    size = size or _ASR_MODEL_SIZE
    repo = "Systran/faster-whisper-%s" % size
    try:
        from faster_whisper.utils import _MODELS
        repo = _MODELS.get(size, repo)
    except Exception as _swallowed_error:
        _log_swallowed("_whisper_repo_folder: reading faster-whisper's model list", _swallowed_error)
    return "models--" + repo.replace("/", "--")


def caption_model_present(size):
    """True when a finished copy of the model of this size is in the caption model folder (a model.bin in one of its snapshots); nothing is downloaded."""
    # WARNING: owner 2026-12-23: Max's model (1.6 GB) is no longer shipped ("the exe has to be under 2gbs"); it is fetched only when the person says Yes to Max's download (caption_model_download).
    root = os.path.join(resolve_whisper_model_dir(), _whisper_repo_folder(size), "snapshots")
    try:
        return any(os.path.isfile(os.path.join(root, snap, "model.bin")) for snap in os.listdir(root))
    except OSError:
        # WARNING: the normal end: the model's folder is not there.
        return False


# WARNING: these must stay the files faster-whisper's own download takes of a model (faster_whisper.utils.download_model), or the download bar counts the wrong total.
_CAPTION_MODEL_FILE_PATTERNS = ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*")


def caption_model_download_bytes(size):
    """How many bytes the model of this size downloads (its files on Hugging Face, newest version), or None when Hugging Face cannot be asked."""
    import fnmatch
    try:
        from faster_whisper.utils import _MODELS
        from huggingface_hub import HfApi
        info = HfApi().model_info(_MODELS.get(size, "Systran/faster-whisper-%s" % size), files_metadata=True)
        return sum(int(f.size or 0) for f in info.siblings or ()
                   if any(fnmatch.fnmatch(f.rfilename, pattern) for pattern in _CAPTION_MODEL_FILE_PATTERNS)) or None
    except Exception as ask_error:
        log.warning("[ASR DOWNLOAD] the size of the %s model could not be asked: %s", size, ask_error)
        return None


def _caption_model_bytes_here(size):
    """The bytes of the model of this size in the caption model folder, finished and cut-short files both."""
    blobs = os.path.join(resolve_whisper_model_dir(), _whisper_repo_folder(size), "blobs")
    total = 0
    try:
        for name in os.listdir(blobs):
            try:
                total += os.path.getsize(os.path.join(blobs, name))
            except OSError:
                # WARNING: the normal end: a file finished and was renamed while the folder was read.
                pass
    except OSError:
        # WARNING: the normal end: nothing of the model is here yet.
        return 0
    return total


def caption_model_download(size, on_progress=None, every_s=0.5):
    """Downloads the model of this size into the caption model folder the way faster-whisper does (the newest version on Hugging Face; a download cut short goes on from where it stopped). on_progress(done_bytes, total_bytes) is called every every_s seconds while it runs. Returns True when the model is here at the end."""
    # WARNING: owner 2026-12-23: "make max a download ... make sure we are downloading the updated version"; no revision is named, so Hugging Face's newest version of the model comes.
    from faster_whisper.utils import download_model
    total = caption_model_download_bytes(size)
    stop = threading.Event()

    def _watch():
        while not stop.wait(every_s):
            if on_progress is not None and total:
                on_progress(min(_caption_model_bytes_here(size), total), total)
    watcher = job_manager.thread("CaptionModelDownloadWatch", _watch, lane="caption", loop=True)
    watcher.start()
    began = time.monotonic()
    log.info("[ASR DOWNLOAD] %s model: downloading %s into %s", size, "%.1f MB" % (total / 1048576.0) if total else "an unknown size", resolve_whisper_model_dir())
    try:
        download_model(size, cache_dir=resolve_whisper_model_dir())
    except Exception as download_error:
        log.warning("[ASR DOWNLOAD] %s model: the download stopped after %.0f s: %s", size, time.monotonic() - began, download_error)
    finally:
        stop.set()
        watcher.join(_wait_s("WAIT_MEDIA_CAPTION_MODEL_DOWNLOAD_JOIN", 2.0))
    here = caption_model_present(size)
    if here and on_progress is not None and total:
        on_progress(total, total)
    log.info("[ASR DOWNLOAD] %s model: %s after %.0f s", size, "here" if here else "not here", time.monotonic() - began)
    return here


def _drop_unfinished_model_downloads(size=None):
    """Deletes the cut-short downloads (blobs ending in .incomplete) left in the caption model's folder once the model has loaded; returns the megabytes freed."""
    # WARNING: owner log 2026-11-24: a first download of the model was cut off and left a 128 MB .incomplete file that was never used again; the model loads only from its finished files, and nothing downloads once it is ready, so the leftovers are safe to delete then.
    blobs = os.path.join(resolve_whisper_model_dir(), _whisper_repo_folder(size), "blobs")
    freed = 0.0
    if not os.path.isdir(blobs):
        return 0.0
    names = []
    try:
        names = [n for n in os.listdir(blobs) if n.endswith(".incomplete")]
    except OSError as _swallowed_error:
        _log_swallowed("_drop_unfinished_model_downloads: os.listdir(blobs)", _swallowed_error)
    for name in names:
        path = os.path.join(blobs, name)
        try:
            size_mb = os.path.getsize(path) / 1048576.0
            os.remove(path)
            freed += size_mb
        except OSError as _swallowed_error:
            _log_swallowed("_drop_unfinished_model_downloads: os.remove(path)", _swallowed_error)
    if names:
        log.info("[ASR] %d unfinished model download(s) removed from the caption model's folder (%.1f MB freed)", len(names), freed)
    return freed


def _whisper_model_files_note(size=None):
    """One line naming a model's files (the caption model's, or the one of that size) with their sizes and any unfinished download beside them, so a crash while loading can be traced to a missing or cut-short file."""
    root = os.path.join(resolve_whisper_model_dir(), _whisper_repo_folder(size))
    found = []
    try:
        for folder, _dirs, names in os.walk(root):
            for name in names:
                path = os.path.join(folder, name)
                found.append(f"{os.path.relpath(path, root)}={os.path.getsize(path) / 1048576.0:.1f}MB")
    except OSError as _swallowed_error:
        _log_swallowed("_whisper_model_files_note: for folder, _dirs, names in os.walk(root):", _swallowed_error)
    return "; ".join(sorted(found)) if found else f"no files found under {root}"


# WARNING: the fallback number below must match CAPTION_WORKER_START_SECONDS in performance_governor.py; it is used only when that module fails to import.
CAPTION_WORKER_START_SECONDS = _perf_governor.CAPTION_WORKER_START_SECONDS if _perf_governor is not None else 240
# WARNING: the fallback number below must match CAPTION_WORKER_EXIT_WAIT_S in performance_governor.py; it is used only when that module fails to import.
CAPTION_WORKER_EXIT_WAIT_S = getattr(_perf_governor, "CAPTION_WORKER_EXIT_WAIT_S", 3.0)


_native_libraries_reporter = None
CAPTION_WORKER_CRASH_FILE = "caption_worker_crash.txt"


def set_native_libraries_reporter(reporter):
    """Registers reporter(), which returns one line naming the native libraries loaded in this program, logged beside the caption process's own list."""
    global _native_libraries_reporter
    _native_libraries_reporter = reporter


def _caption_worker_log_dir():
    """The folder that holds the caption-load marker, which is also where the caption process writes its crash file."""
    marker = _perf_governor._caption_marker.get("path") if _perf_governor is not None else None
    return os.path.dirname(marker) if marker else tempfile.gettempdir()


def _caption_worker_crash_tail(lines=60):
    """The end of the caption process's own crash file, as one text block for the log."""
    path = os.path.join(_caption_worker_log_dir(), CAPTION_WORKER_CRASH_FILE)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            tail = handle.read().splitlines()[-lines:]
    except OSError as _swallowed_error:
        _log_swallowed("_caption_worker_crash_tail: with open(path, 'r', encoding='utf-8', errors='replace') as handle:", _swallowed_error)
        return "(no crash file at %s)" % path
    return "\n".join(tail) if tail else "(the crash file at %s is empty)" % path


class _RemoteWhisperModel:
    """Stands in for the faster-whisper model while the real one lives in a separate copy of the program, so a crash inside the model library cannot take the program down."""

    def __init__(self, process, link, essential=True):
        self._process = process
        self._link = link
        self._call_lock = threading.Lock()
        self.dead = False
        self.asking = None
        self._paused_at = None
        _CAPTION_MODELS.add(self)
        # WARNING: essential: the caption model itself; a helper (the language model) that dies only stops its own help and never switches Live Captions off.
        self.essential = essential

    def _ask(self, request):
        """Sends one request to the other process and returns its answer; raises RuntimeError when that process failed or died."""
        # WARNING: send_logs92 03:48:51: a loudness scan asking the voice detector waits here while live captions decode a chunk in the same process; the wait is written as acquire() so the health monitor reads it as a wait for its turn, not a stuck thread.
        self._call_lock.acquire()
        try:
            if self.dead:
                raise RuntimeError("the caption model process is not running")
            try:
                self._link.send(request)
                self.asking = request[0]
                while not self._link.poll(1.0):
                    if self._process.poll() is not None:
                        raise EOFError
                reply = self._link.recv()
            except (EOFError, OSError):
                self.dead = True
                code = self._process.wait()
                if not self.essential:
                    log.warning("[ASR WORKER] the language model process died with exit code %s; captions go on without the language check", hex(code & 0xFFFFFFFF))
                    raise RuntimeError("the language model process died")
                log.warning("[ASR WORKER] the caption model process died with exit code %s (a crash inside the model library); the program keeps running and Live Captions are switched off. Its own crash report:\n%s", hex(code & 0xFFFFFFFF), _caption_worker_crash_tail())
                _caption_model_process_died()
                raise RuntimeError("the caption model process died")
        finally:
            self.asking = None
            self._call_lock.release()
        if reply[0] != "ok":
            raise RuntimeError(reply[1])
        return reply

    def pause_for_channel_change(self):
        """A channel change: the work on its way in this model's process belongs to the channel left, so the process is paused at once (it keeps the model loaded); True when it was paused."""
        if self.dead or self.asking is None or self._paused_at is not None or _perf_governor is None:
            return False
        if _perf_governor._set_paused(self._process, True):
            self._paused_at = time.monotonic()
            return True
        return False

    def go_on(self):
        """Lets a process paused for a channel change go on; the answer it was making for the channel left is not used."""
        if self._paused_at is None or _perf_governor is None:
            return
        _perf_governor._set_paused(self._process, False)
        self._paused_at = None

    def transcribe(self, audio, **kwargs):
        """Same call and answer as WhisperModel.transcribe, with the segments already read out; raises RuntimeError when the other process failed or died."""
        reply = self._ask(("transcribe", audio, kwargs))
        return iter(reply[1]), reply[2]

    def language(self, audio):
        """(language code, probability) the model hears in the audio, worked out in the other process without writing any text."""
        reply = self._ask(("language", audio))
        return reply[1], reply[2]

    def sounds(self, audio, model_path, columns):
        """The sound model's scores (one row per moment of about half a second, one column per class in columns) for 16 kHz audio, worked out in the other process."""
        return self._ask(("sounds", audio, model_path, list(columns)))[1]

    def speech_spans(self, audio, threshold, min_silence_ms, min_speech_ms):
        """Finds the spans of speech in the audio inside the other process, because the voice-activity library (onnxruntime) crashed the program when loaded here."""
        return self._ask(("speech_spans", audio, (threshold, min_silence_ms, min_speech_ms)))[1]

    def close(self):
        """Ends the other process, which frees the whole model."""
        self.dead = True
        try:
            self._link.send(("close",))
        except Exception as _swallowed_error:
            _log_swallowed("_RemoteWhisperModel.close: self._link.send(('close',))", _swallowed_error)
        try:
            self._link.close()
        except Exception as _swallowed_error:
            _log_swallowed("_RemoteWhisperModel.close: self._link.close()", _swallowed_error)
        try:
            self._process.wait(timeout=_wait_s("WAIT_MEDIA_CLOSE_TIMEOUT", 5))
        except Exception as _swallowed_error:
            _log_swallowed("_RemoteWhisperModel.close: self._process.wait(timeout=5)", _swallowed_error)
            self._process.kill()


# WARNING: every caption and language model process of this program, so a channel change can pause the one at work (_pause_caption_models_for_tune).
_CAPTION_MODELS = weakref.WeakSet()


def _pause_caption_models_for_tune():
    """At every channel button: a caption or language model process working on an ask (the live captions of the channel left, a loudness scan's voice detector) is paused at once, and let go on once the new channel's live captions may start (performance_governor.caption_tune_hold), TUNE_PAUSE_HELPERS_MAX_SECONDS at most."""
    # WARNING: owner 2026-12-15 audit (the old show's captions kept working on all 4 cores for 5 s after it was left, one piece 11.9 s): the piece on its way is never used (the session was stopped, and an unfinished piece is never saved), so its process gets no time while the channel changes.
    paused = [m for m in list(_CAPTION_MODELS) if m.pause_for_channel_change()]
    if not paused:
        return
    log.info("[ASR] the caption model's piece for the channel left is paused at the channel change; it is never saved, and the gap is captioned later")

    def _go_on_when_settled():
        try:
            _perf_governor.wait_while_held(lambda: _perf_governor.caption_tune_hold(stream_too=False), _perf_governor.TUNE_PAUSE_HELPERS_MAX_SECONDS)
        except Exception as _settle_error:
            _log_swallowed("_pause_caption_models_for_tune: asking whether the channel change settled", _settle_error)
        for m in paused:
            m.go_on()
    job_manager.thread("CaptionModelPause", _go_on_when_settled, lane="caption", loop=True).start()


if _perf_governor is not None:
    _perf_governor.on_channel_change(_pause_caption_models_for_tune)


def _caption_model_process_died():
    """Frees the dead model, locks Live Captions for this run and the next boot, and tells the program to switch them off."""
    global _whisper_model, _whisper_model_load_failed
    _whisper_model = None
    _whisper_model_load_failed = True
    if _perf_governor is not None:
        _perf_governor.caption_watch_stop()
        _perf_governor.caption_mark_crashed()
    handler = _caption_memory_refusal_handler
    if handler is not None:
        handler(0.0, 0.0, 0.0)


# WARNING: the fallback number below must match HELPER_CPU_RESERVED_CORES in performance_governor.py; it is used only when that module fails to import.
_HELPER_CPU_RESERVED_CORES = _perf_governor.HELPER_CPU_RESERVED_CORES if _perf_governor is not None else 2
_helper_job = {"handle": None, "tried": False}


def helper_cpu_cap_percent(cores=None):
    """The share of the whole PC (percent) the helper processes may use together: every core but HELPER_CPU_RESERVED_CORES, which stay for the picture, the sound and the screen; at least a quarter of the PC."""
    cores = max(1, int(cores or os.cpu_count() or 1))
    return max(25, int(100 * max(1, cores - _HELPER_CPU_RESERVED_CORES) / cores))


def set_helper_cpu_cap(percent, why=""):
    """Changes the share of the whole PC (percent) the caption models may use together, on their Windows job; the heat follower calls it, so the caption work slows when the PC runs hot and never stops. True when Windows took it."""
    # WARNING: owner 2026-12-19 ("slow it down enough to make it not hot and run both (probably captions and converting) at an acceptable speed so neither overheat but neither stop"): the caption models kept 83% of the PC while the PC sat at 86 to 92 C, so the Organizer's conversions were paused for hours.
    job = _helper_job["handle"]
    percent = max(1, min(100, int(round(percent))))
    if os.name != "nt" or job is None:
        _helper_job["cap"] = percent
        return False
    if _helper_job.get("cap") == percent:
        return True
    try:
        from ctypes import wintypes

        class _CPU_RATE(ctypes.Structure):
            _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        rate = _CPU_RATE(0x1 | 0x4, percent * 100)
        if not kernel32.SetInformationJobObject(job, 15, ctypes.byref(rate), ctypes.sizeof(rate)):
            log.warning("[HELPER CPU CAP] Windows refused the new cap of %d%% (error %s); the caption models keep %s%%", percent, ctypes.get_last_error(), _helper_job.get("cap"))
            return False
    except Exception as _cap_err:
        log.warning("[HELPER CPU CAP] the cap could not be changed to %d%%: %s", percent, _cap_err)
        return False
    log.info("[HELPER CPU CAP] the caption models may now use %d%% of this PC (was %s%%)%s", percent, _helper_job.get("cap"), ": " + why if why else "")
    _helper_job["cap"] = percent
    return True


def helper_cpu_seconds():
    """CPU seconds the helper processes (the caption models) have used together since the first of them started, read from their Windows job; 0.0 when there is no job yet (or elsewhere than Windows), None when Windows could not be asked."""
    job = _helper_job["handle"]
    if os.name != "nt" or job is None:
        return 0.0
    try:
        from ctypes import wintypes

        class _BASIC_ACCOUNTING(ctypes.Structure):
            _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                        ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                        ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                        ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
        info = _BASIC_ACCOUNTING()
        if not kernel32.QueryInformationJobObject(job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            log.warning("[HELPER CPU CAP] Windows did not say how much the caption models used (error %s)", ctypes.get_last_error())
            return None
        return (info.TotalUserTime + info.TotalKernelTime) / 1e7
    except Exception as _job_err:
        log.warning("[HELPER CPU CAP] reading the caption models' use failed: %s", _job_err)
        return None


def own_cpu_seconds():
    """CPU seconds this program and its caption model processes have used, so a load reading can leave out the work it is pacing; None when the caption models' share could not be read."""
    helpers = helper_cpu_seconds()
    if helpers is None:
        return None
    return time.process_time() + helpers


def _cap_helper_process(process):
    """Puts a helper process (the caption models) in a Windows job whose processes together may never use more than helper_cpu_cap_percent of the PC, however busy they are; does nothing elsewhere or when Windows refuses (the reason is logged once)."""
    # WARNING: owner 2026-11-25: "if going that high for the CPU % is the cause, why do we let it get that high. thats what the cap is for. its not suppose to go past 97%"; the governor only holds back work that has not started, and the caption model decoding at real time kept two of four cores while the film dropped pictures. This cap is enforced by Windows itself.
    if os.name != "nt" or process is None:
        return
    try:
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if _helper_job["handle"] is None:
            if _helper_job["tried"]:
                return
            _helper_job["tried"] = True

            class _CPU_RATE(ctypes.Structure):
                _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                log.warning("[HELPER CPU CAP] Windows gave no job for the helper processes (error %s); they run without the cap", ctypes.get_last_error())
                return
            percent = int(_helper_job.get("cap") or helper_cpu_cap_percent())
            rate = _CPU_RATE(0x1 | 0x4, percent * 100)
            if not kernel32.SetInformationJobObject(job, 15, ctypes.byref(rate), ctypes.sizeof(rate)):
                log.warning("[HELPER CPU CAP] Windows refused the cap of %d%% (error %s); the helper processes run without it", percent, ctypes.get_last_error())
                kernel32.CloseHandle(job)
                return
            _helper_job["handle"] = job
            _helper_job["cap"] = percent
            log.info("[HELPER CPU CAP] the caption models together may use at most %d%% of this PC (%d core(s) kept for the picture and the screen)",
                     percent, _HELPER_CPU_RESERVED_CORES)
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        handle = kernel32.OpenProcess(0x0100 | 0x0001, False, int(process.pid))
        if not handle:
            log.warning("[HELPER CPU CAP] could not open helper process %s (error %s); it runs without the cap", process.pid, ctypes.get_last_error())
            return
        try:
            if not kernel32.AssignProcessToJobObject(_helper_job["handle"], handle):
                log.warning("[HELPER CPU CAP] helper process %s could not join the capped job (error %s); it runs without the cap", process.pid, ctypes.get_last_error())
        finally:
            kernel32.CloseHandle(handle)
    except Exception as _cap_err:
        log.warning("[HELPER CPU CAP] the cap could not be set: %s", _cap_err)


def _start_caption_model_process(threads, size=None, essential=True):
    """Starts the separate process that loads a model (the caption model, or with size the language model, which is not essential); returns a _RemoteWhisperModel, or None (reason logged) when it did not come up."""
    from multiprocessing.connection import Listener
    key = os.urandom(16)
    listener = Listener(("127.0.0.1", 0), authkey=key)
    if getattr(sys, "frozen", False):
        command = [sys.executable]
    else:
        command = [sys.executable, os.path.join(_project_root(), "retro_tv_emulator.py")]
    command += ["--caption-model-worker", resolve_whisper_model_dir(), size or caption_word_model(), str(threads), str(listener.address[1]), key.hex(), _caption_worker_log_dir()]
    if _native_libraries_reporter is not None:
        log.info("[ASR WORKER] native libraries in the program before the caption process starts: %s", _native_libraries_reporter())
    # WARNING: owner log 2026-11-23: the caption model ran at normal priority and took the processor (93% busy, a 30 s chunk took 27 s) while a 1080p channel opened, so its first picture came 5.6 s after the change; like every other worker it runs below normal, so the picture and the channel change always come first.
    process = _heavy_popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, playing=True)
    _cap_helper_process(process)
    link = []

    def _accept():
        try:
            link.append(listener.accept())
        except Exception as _swallowed_error:
            _log_swallowed("_start_caption_model_process: link.append(listener.accept())", _swallowed_error)
    acceptor = job_manager.thread("CaptionWorkerAccept", _accept, lane="caption", loop=True)
    acceptor.start()
    deadline = time.monotonic() + CAPTION_WORKER_START_SECONDS
    while acceptor.is_alive() and process.poll() is None and time.monotonic() < deadline:
        acceptor.join(_wait_s("WAIT_MEDIA_START_CAPTION_MODEL_PROCESS_JOIN", 0.5))
    listener.close()
    reply = None
    if link:
        while time.monotonic() < deadline and process.poll() is None:
            if link[0].poll(0.5):
                try:
                    reply = link[0].recv()
                except (EOFError, OSError) as _caught:
                    _log_swallowed("_start_caption_model_process: reply = link[0].recv()", _caught)
                    reply = None
                break
    if reply is not None and reply[0] == "ready":
        log.info("[ASR WORKER] %s model process %d is up: %s", "caption" if essential else "language", process.pid, reply[1])
        _remote = _RemoteWhisperModel(process, link[0], essential=essential)
        # WARNING: the model's own name rides with it, so what it reads is graded by the model that really read it (caption_max_model).
        _remote.size_name = size or caption_word_model()
        return _remote
    if reply is None and link and time.monotonic() < deadline:
        # WARNING: the link closes a moment before a crashing process has fully ended; it is given CAPTION_WORKER_EXIT_WAIT_S to end, or a crash was taken for a process that did not load in time and Live Captions were not locked.
        try:
            process.wait(timeout=CAPTION_WORKER_EXIT_WAIT_S)
        except subprocess.TimeoutExpired:
            # WARNING: the normal end: the process is still ending after the wait; the code below treats it as a crash that did not finish.
            pass
    if process.poll() is None:
        process.kill()
        log.warning("[ASR WORKER] the caption model process did not load the model in %ds, so Live Captions stay off. Its own crash report:\n%s", CAPTION_WORKER_START_SECONDS, _caption_worker_crash_tail())
    elif reply is not None:
        log.warning("[ASR WORKER] the caption model process could not load the model: %s", reply[1])
    elif not essential:
        log.warning("[ASR WORKER] the language model process died while loading with exit code %s; captions go on without the language check", hex(process.wait() & 0xFFFFFFFF))
    else:
        log.warning("[ASR WORKER] the caption model process died while loading with exit code %s (a crash inside the model library); the program keeps running and Live Captions are switched off. Its own crash report:\n%s", hex(process.wait() & 0xFFFFFFFF), _caption_worker_crash_tail())
        _caption_model_process_died()
    return None


def _get_whisper_model(for_scan=False):
    """Lazily load the faster-whisper model once and reuse it; returns None (one warning logged) when it isn't installed; for_scan is a loudness scan asking for the voice detector, whose memory refusal does not touch Live Captions."""
    global _whisper_model, _whisper_model_load_failed
    # WARNING: owner 2026-11-25: the word model follows the performance mode (caption_word_model); after a mode change the other model is loaded once no live caption session is running, and the one loaded keeps working until then.
    if _whisper_model is not None and _whisper_model_size[0] not in (None, caption_word_model()) and not _live_asr_running():
        with _whisper_model_lock:
            _closing, _whisper_model = _whisper_model, None
        log.info("[ASR] the performance mode now writes captions with '%s'; the '%s' model is closed", caption_word_model(), _whisper_model_size[0])
        try:
            _closing.close()
        except Exception as _close_err:
            log.warning("[ASR] closing the '%s' model failed: %s", _whisper_model_size[0], _close_err)
    if _whisper_model is not None:
        return _whisper_model
    if _whisper_model_load_failed:
        return None
    with _whisper_model_lock:
        if _whisper_model is not None or _whisper_model_load_failed:
            return _whisper_model
        if not _caption_memory_allows_load(notify=not for_scan):
            return None
        if importlib.util.find_spec("faster_whisper") is None:
            _whisper_model_load_failed = True
            log.warning(
                "[ASR] faster-whisper is not installed -- auto-captioning is "
                "disabled (embedded/sidecar captions still work normally). "
                "Install with: pip install faster-whisper"
            )
            return None
        _threads = _asr_thread_count()
        _size = caption_word_model()
        log.info("[ASR] caption model files: %s", _whisper_model_files_note(_size))
        _load_started = time.monotonic()
        if _perf_governor is not None:
            _perf_governor.caption_load_begin()
        try:
            _loaded = _start_caption_model_process(_threads, size=_size)
        except Exception as e:
            _loaded = None
            log.warning("[ASR] could not start the caption model process: %s", e)
        if _loaded is None:
            _whisper_model_load_failed = True
            if _perf_governor is not None and _perf_governor.caption_lock_reason() != "crash":
                _perf_governor.caption_load_done()
            return None
        _whisper_model = _loaded
        _whisper_model_size[0] = _size
        log.info("[ASR] faster-whisper '%s' model ready in its own process (CPU, int8, %d threads) in %.1fs",
                 _size, _threads, time.monotonic() - _load_started)
        _drop_unfinished_model_downloads()
        try:
            import numpy as _np
            _silence = _np.zeros(16000, dtype="float32")
            _segs, _ = _whisper_model.transcribe(
                _silence, language=_ASR_LANGUAGE, beam_size=1)
            list(_segs)
        except Exception as e:
            log.warning("[ASR] model warm-up skipped: %s", e)
        if _whisper_model is None:
            return None
        if _perf_governor is not None:
            _perf_governor.caption_load_resident()
            _perf_governor.caption_watch_start(_caption_memory_shed)
            _whisper_idle_watch_start()
        start_language_model()
    return _whisper_model


def _live_asr_running():
    """True while any live caption session has been started and not stopped."""
    for sess in list(_LIVE_RUNNING_SESSIONS):
        if not sess._stopped():
            return True
    return False


_whisper_unload_thread = None
_whisper_unload_lock = threading.Lock()
# WARNING: owner 2026-11-16: a loudness scan uses only the voice detector of the caption model (not captions); each use stamps this time, and the idle watch keeps the model loaded until WHISPER_IDLE_UNLOAD_SECONDS after the last stamp, so a whole batch of scans reuses one load and the model then sleeps.
_speech_listener_last_used = -1e9
_speech_listener_retry_at = 0.0
# WARNING: the fallback number below must match SPEECH_LISTENER_RETRY_SECONDS in performance_governor.py; it is used only when that module fails to import.
SPEECH_LISTENER_RETRY_SECONDS = _perf_governor.SPEECH_LISTENER_RETRY_SECONDS if _perf_governor is not None else 60.0


def _speech_listener():
    """The caption model for a loudness scan's voice detector, loaded now if the memory check allows (and the crash and speed locks allow), or None; every call keeps it loaded for another idle period."""
    global _speech_listener_last_used, _speech_listener_retry_at
    if _whisper_model is None and time.monotonic() < _speech_listener_retry_at:
        return None
    model = _get_whisper_model(for_scan=True)
    if model is None or getattr(model, "dead", False):
        _speech_listener_retry_at = time.monotonic() + SPEECH_LISTENER_RETRY_SECONDS
        return None
    _speech_listener_last_used = time.monotonic()
    return model

_whisper_idle_thread = None
_captions_watched_check = None


def set_captions_watched_check(fn):
    """Registers fn() -> True while a channel or a DVD plays with its Captions switch on, so live captions may be wanted again at any moment (the next show after a break the saved captions covered)."""
    global _captions_watched_check
    _captions_watched_check = fn


def _captions_watched():
    try:
        return bool(_captions_watched_check is not None and _captions_watched_check())
    except Exception as _swallowed_error:
        _log_swallowed("_captions_watched", _swallowed_error)
        return False


def _whisper_idle_watch_start():
    """Starts the check that frees the caption model after WHISPER_IDLE_UNLOAD_SECONDS with no live transcription and no transcription holding the slot (WHISPER_IDLE_UNLOAD_WATCHING_SECONDS while a channel or a DVD plays with Captions on)."""
    global _whisper_idle_thread
    if _perf_governor is None:
        return
    limit_s = float(_perf_governor.WHISPER_IDLE_UNLOAD_SECONDS)
    if limit_s <= 0 or (_whisper_idle_thread is not None and _whisper_idle_thread.is_alive()):
        return
    every_s = max(0.5, float(_perf_governor.WHISPER_IDLE_CHECK_SECONDS))
    watching_s = max(limit_s, float(_perf_governor.WHISPER_IDLE_UNLOAD_WATCHING_SECONDS))

    def _job():
        idle_since = None
        while _whisper_model is not None:
            time.sleep(every_s)
            busy = _live_asr_running() or (time.monotonic() - _speech_listener_last_used) < limit_s
            if not busy and _ASR_SEMAPHORE.acquire(blocking=False):
                _ASR_SEMAPHORE.release()
            else:
                busy = True
            if busy:
                idle_since = None
                continue
            idle_since = idle_since or time.monotonic()
            hold_s = watching_s if _captions_watched() else limit_s
            if time.monotonic() - idle_since >= hold_s:
                release_whisper_model("idle for %d seconds" % int(hold_s))
                idle_since = None

    _whisper_idle_thread = job_manager.thread("whisper-idle-watch", _job, lane="caption", loop=True)
    _whisper_idle_thread.start()


# ============================================================================
# SECTION: The language model (tiny), helping the caption model by mode
# ============================================================================
# WARNING: owner 2026-11-24: "lite only gets small, standard gets help from tiny, and performance runs tiny straight up"; the word model of each mode is CAPTION_WORD_MODEL (owner 2026-11-29: Lite base.en, Standard and Performance small.en), tiny (a model that knows many languages) only says which language a stretch of speech is in, so speech that is not English shows as [speaking Spanish] or [speaking foreign language] instead of made-up English words.
# WARNING: the fallback values below must match CAPTION_LANGUAGE_MODEL, CAPTION_LANGUAGE_CHECK, CAPTION_LANGUAGE_MODEL_THREADS, CAPTION_LANGUAGE_NAMED_MIN_PROB and CAPTION_LANGUAGE_FOREIGN_MIN_PROB in performance_governor.py; they are used only when that module fails to import.
_CAPTION_LANGUAGE_MODEL = _perf_governor.CAPTION_LANGUAGE_MODEL if _perf_governor is not None else "tiny"
_CAPTION_LANGUAGE_CHECK = _perf_governor.CAPTION_LANGUAGE_CHECK if _perf_governor is not None else {"lite": "off", "standard": "unsure", "performance": "every", "max": "every"}
_CAPTION_LANGUAGE_MODEL_THREADS = _perf_governor.CAPTION_LANGUAGE_MODEL_THREADS if _perf_governor is not None else 1
_CAPTION_LANGUAGE_NAMED_MIN_PROB = _perf_governor.CAPTION_LANGUAGE_NAMED_MIN_PROB if _perf_governor is not None else 0.75
_CAPTION_LANGUAGE_FOREIGN_MIN_PROB = _perf_governor.CAPTION_LANGUAGE_FOREIGN_MIN_PROB if _perf_governor is not None else 0.5
# WARNING: the fallback values below must match CAPTION_UNSURE_WORD_PROB and CAPTION_INAUDIBLE_SHARE in performance_governor.py; they are used only when that module fails to import.
_CAPTION_UNSURE_WORD_PROB = _perf_governor.CAPTION_UNSURE_WORD_PROB if _perf_governor is not None else 0.3
_CAPTION_INAUDIBLE_SHARE = _perf_governor.CAPTION_INAUDIBLE_SHARE if _perf_governor is not None else 0.75
_language_model = {"model": None, "failed": False, "loading": False}
_language_model_lock = threading.Lock()
_LANGUAGE_NAMES = {
    "es": "Spanish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese", "ru": "Russian", "ja": "Japanese",
    "zh": "Chinese", "ko": "Korean", "ar": "Arabic", "hi": "Hindi", "nl": "Dutch", "sv": "Swedish", "no": "Norwegian",
    "da": "Danish", "fi": "Finnish", "pl": "Polish", "tr": "Turkish", "el": "Greek", "he": "Hebrew", "uk": "Ukrainian",
    "cs": "Czech", "hu": "Hungarian", "ro": "Romanian", "vi": "Vietnamese", "th": "Thai", "id": "Indonesian",
    "tl": "Tagalog", "la": "Latin", "ga": "Irish", "cy": "Welsh", "yi": "Yiddish", "fa": "Persian", "ur": "Urdu",
}
CAPTION_FOREIGN_TEXT = "[speaking foreign language]"
CAPTION_INAUDIBLE_TEXT = "[inaudible]"


# WARNING: the fallback values below must match CAPTION_WORD_MODEL in performance_governor.py; they are used only when that module fails to import.
_CAPTION_WORD_MODEL = _perf_governor.CAPTION_WORD_MODEL if _perf_governor is not None else {"lite": "base.en", "standard": "small.en", "performance": "small.en", "max": "large-v3-turbo"}
_whisper_model_size = [None]


def caption_word_model(mode=None):
    """The model that writes the caption words on this PC (CAPTION_WORD_MODEL by performance mode: Lite base.en, Standard and Performance small.en); mode picks a row by name instead of the PC's own mode."""
    if mode is None:
        try:
            # WARNING: owner 2026-12-22: the captions follow the Captions Quality button (performance_governor.caption_quality): the best this PC may use until another is picked; the performance mode no longer decides it.
            mode = _perf_governor.caption_quality() if _perf_governor is not None else "lite"
        except Exception as _swallowed_error:
            _log_swallowed("caption_word_model: get_mode", _swallowed_error)
            mode = "lite"
    return str(_CAPTION_WORD_MODEL.get(str(mode), _ASR_MODEL_SIZE))


def caption_max_model():
    """The model Captions Quality's Max uses (CAPTION_WORD_MODEL["max"]), or None while Max has none."""
    return _CAPTION_WORD_MODEL.get("max")


def caption_word_model_loaded():
    """The size of the word model loaded now, or None."""
    return _whisper_model_size[0] if _whisper_model is not None else None


def caption_language_check(mode=None):
    """How the language model helps on this PC: "off" (Lite), "unsure" (Standard: only stretches the caption model is unsure of) or "every" (Performance: every stretch of speech); mode picks a row by name instead of the PC's own performance mode."""
    if mode is None:
        try:
            # WARNING: owner 2026-12-22: the captions follow the Captions Quality button (performance_governor.caption_quality): the best this PC may use until another is picked; the performance mode no longer decides it.
            mode = _perf_governor.caption_quality() if _perf_governor is not None else "lite"
        except Exception as _swallowed_error:
            _log_swallowed("caption_language_check: get_mode", _swallowed_error)
            mode = "lite"
    return str(_CAPTION_LANGUAGE_CHECK.get(str(mode), "off"))


def _language_model_now():
    """The language model when it is loaded, else None; never waits. It is started beside the caption model (start_language_model) so it is ready before a stretch needs it."""
    model = _language_model["model"]
    if model is not None and getattr(model, "dead", False):
        _language_model["model"] = None
        return None
    return model


# WARNING: owner 2026-12-27 ("i want to get ride of any constant check we can in place of stuff that lets it know when instead"): set once no language model load is under way.
_language_model_done = threading.Event()
_language_model_done.set()


def start_language_model(check=None):
    """Starts the language model in its own process, on a background thread, when the check this PC uses (or check) is not "off" and it is not loaded, loading or failed already. One thread, below normal priority like every caption process; the memory check comes first."""
    if (check or caption_language_check()) == "off":
        return
    with _language_model_lock:
        if _language_model["model"] is not None or _language_model["loading"] or _language_model["failed"]:
            return
        _language_model["loading"] = True
        _language_model_done.clear()

    def _job():
        try:
            if not _caption_memory_allows_load(notify=False):
                return
            log.info("[ASR] language model files: %s", _whisper_model_files_note(_CAPTION_LANGUAGE_MODEL))
            loaded = _start_caption_model_process(int(_CAPTION_LANGUAGE_MODEL_THREADS), size=_CAPTION_LANGUAGE_MODEL, essential=False)
            if loaded is None:
                _language_model["failed"] = True
                log.warning("[ASR] the language model '%s' could not load; captions go on without the language check", _CAPTION_LANGUAGE_MODEL)
                return
            _language_model["model"] = loaded
        except Exception as e:
            _language_model["failed"] = True
            log.warning("[ASR] the language model could not start: %s", e)
        finally:
            _language_model["loading"] = False
            _language_model_done.set()
    job_manager.thread("LanguageModelLoad", _job, lane="caption", loop=True).start()


def language_model_failed():
    """True once the language model could not load in this program; the server scan then aims no higher than the grade it can make."""
    return bool(_language_model["failed"])


def wait_for_language_model(timeout):
    """Waits up to timeout seconds while the language model is loading; returns it, or None."""
    # WARNING: owner 2026-12-27 ("i want to get ride of any constant check we can in place of stuff that lets it know when instead"): the load ending wakes it.
    if _language_model["loading"]:
        _language_model_done.wait(float(timeout))
    return _language_model_now()


def release_language_model(reason):
    """Frees the language model (it follows the caption model out of memory)."""
    with _language_model_lock:
        model, _language_model["model"] = _language_model["model"], None
    if model is not None:
        try:
            model.close()
            log.info("[ASR] language model unloaded (%s)", reason)
        except Exception as _swallowed_error:
            _log_swallowed("release_language_model: model.close()", _swallowed_error)


def _foreign_speech_text(clip, check, clip_cues):
    """The caption for a clip of speech that is not English ("[speaking Spanish]", or CAPTION_FOREIGN_TEXT when the language is less sure or has no name here), or None when the clip is English, was not checked, or no language model is ready. check "unsure" looks only at a clip the caption model was unsure of (or wrote nothing for), "every" at every clip."""
    if check == "off" or (check == "unsure" and not _asr_clip_is_unsure(clip_cues)):
        return None
    model = _language_model_now()
    if model is None:
        return None
    try:
        code, prob = model.language(clip)
    except Exception as e:
        log.info("[ASR] language check skipped: %s", e)
        return None
    if not code or code == "en" or prob < _CAPTION_LANGUAGE_FOREIGN_MIN_PROB:
        return None
    name = _LANGUAGE_NAMES.get(code)
    return "[speaking %s]" % name if name and prob >= _CAPTION_LANGUAGE_NAMED_MIN_PROB else CAPTION_FOREIGN_TEXT


def _asr_clip_is_unsure(clip_cues):
    """True when the caption model wrote nothing for a clip of speech, or most of the words it wrote are ones it is unsure of."""
    words = [wp for c in clip_cues for wp in (getattr(c, "word_list", None) or [])]
    return not any(p is not None for _w, p in words) or _asr_cue_is_inaudible(words)


def release_whisper_model(reason):
    """Frees the Whisper model once no live caption session is running and no transcription holds the slot; returns True when an unload was scheduled."""
    global _whisper_unload_thread
    if _whisper_model is None:
        return False
    with _whisper_unload_lock:
        if _whisper_unload_thread is not None and _whisper_unload_thread.is_alive():
            return True
        wait_s = 20.0
        if _perf_governor is not None:
            wait_s = float(getattr(_perf_governor, "WHISPER_UNLOAD_WAIT_SECONDS", wait_s))

        def _job():
            global _whisper_model
            if not _ASR_SEMAPHORE.acquire(timeout=wait_s):
                log.info("[ASR] model unload skipped (%s): a transcription still holds the slot", reason)
                return
            try:
                if _live_asr_running():
                    return
                with _whisper_model_lock:
                    if _whisper_model is None:
                        return
                    _closing, _whisper_model = _whisper_model, None
                _closing.close()
                release_language_model(reason)
                import gc as _gc
                _gc.collect()
                _mem_now = _perf_governor.read_process_memory_mb() if _perf_governor is not None else (0.0, 0.0)
                log.info("[ASR] whisper model unloaded (%s); program memory now %.0fMB in use (private %.0fMB)", reason, _mem_now[0], _mem_now[1])
                if _perf_governor is not None:
                    _perf_governor.caption_watch_stop()
                    _perf_governor.caption_load_done()
            finally:
                _ASR_SEMAPHORE.release()

        _whisper_unload_thread = job_manager.thread("whisper-unload", _job, lane="caption", loop=True)
        _whisper_unload_thread.start()
    return True


# ============================================================================
# SECTION: Speech-to-text core
# ============================================================================
# WARNING: shared by the DVD player's disk-cached captions and the TV overlay's live captions; a change here affects both.

# WARNING: the fallback numbers below must match ASR_VAD_THRESHOLD, ASR_VAD_MIN_SPEECH_MS, ASR_MERGE_GAP_SEC, ASR_LIVE_AUDIO_FILTER, ASR_MAX_CLIP_SEC in performance_governor.py; they are used only when that module fails to import.
_ASR_VAD_THRESHOLD = _perf_governor.ASR_VAD_THRESHOLD if _perf_governor is not None else 0.35
_ASR_VAD_MIN_SPEECH_MS = _perf_governor.ASR_VAD_MIN_SPEECH_MS if _perf_governor is not None else 150
_ASR_MERGE_GAP_SEC = _perf_governor.ASR_MERGE_GAP_SEC if _perf_governor is not None else 1.5
_ASR_LIVE_AUDIO_FILTER = _perf_governor.ASR_LIVE_AUDIO_FILTER if _perf_governor is not None else "highpass=f=80,lowpass=f=7500,dynaudnorm=f=250:g=31:p=0.9:m=8"
# WARNING: the fallback values below must match ASR_CENTER_CHANNEL_FILTER and ASR_VOICE_BAND_FILTER in performance_governor.py; they are used only when that module fails to import.
_ASR_CENTER_CHANNEL_FILTER = _perf_governor.ASR_CENTER_CHANNEL_FILTER if _perf_governor is not None else "pan=mono|c0=FC"
_ASR_VOICE_BAND_FILTER = _perf_governor.ASR_VOICE_BAND_FILTER if _perf_governor is not None else "highpass=f=80,lowpass=f=7500,dynaudnorm=f=250:g=31:p=0.9:m=8"
_asr_center_cache = {}


def _asr_has_center(file_path):
    """True when the file's first audio track has a centre channel (5.1, 7.1 and the like), from its stream listing, kept per file; False when it cannot be read. Background threads only (the listing reads the file)."""
    key = os.path.normcase(os.path.normpath(str(file_path)))
    if key in _asr_center_cache:
        return _asr_center_cache[key]
    try:
        found = _header_has_center_channel(_scan_header_text(file_path), 0)
    except Exception as _center_err:
        log.warning("[ASR] could not tell whether %s has a centre channel: %s", failed_file_name(str(file_path)), _center_err)
        found = False
    if len(_asr_center_cache) > 512:
        _asr_center_cache.clear()
    _asr_center_cache[key] = found
    return found


def _asr_audio_filter(file_path, rest=None):
    """The ffmpeg audio filter for what the caption model hears from this file: its centre channel when it has one (the dialogue of a 5.1 or 7.1 mix), then rest (the live leveling) or the voice band."""
    # WARNING: owner 2026-11-25 ("too many wrong captions and inaudible for stuff thats pretty clear"): every channel mixed to one buried the voices under the score and effects; the centre channel is where the dialogue is.
    parts = [_ASR_CENTER_CHANNEL_FILTER] if _asr_has_center(file_path) else []
    parts.append(rest or _ASR_VOICE_BAND_FILTER)
    return ",".join(p for p in parts if p)
_ASR_MAX_CLIP_SEC = _perf_governor.ASR_MAX_CLIP_SEC if _perf_governor is not None else 25.0
# WARNING: the fallback values below must match ASR_TEMPERATURES, ASR_COMPRESSION_RATIO_MAX, ASR_FALLBACK_LOGPROB, ASR_CONTINUE_MIN_SPEECH_SEC, ASR_CONTINUE_MAX_TIMES, ASR_INAUDIBLE_CONTEXT_SEC and ASR_AGREE_MIN_SHARE in performance_governor.py; they are used only when that module fails to import.
_ASR_TEMPERATURES = tuple(_perf_governor.ASR_TEMPERATURES) if _perf_governor is not None else (0.0, 0.2, 0.4)
_ASR_COMPRESSION_RATIO_MAX = _perf_governor.ASR_COMPRESSION_RATIO_MAX if _perf_governor is not None else 2.4
_ASR_FALLBACK_LOGPROB = _perf_governor.ASR_FALLBACK_LOGPROB if _perf_governor is not None else -1.0
_ASR_CONTINUE_MIN_SPEECH_SEC = _perf_governor.ASR_CONTINUE_MIN_SPEECH_SEC if _perf_governor is not None else 1.0
_ASR_CONTINUE_MAX_TIMES = _perf_governor.ASR_CONTINUE_MAX_TIMES if _perf_governor is not None else 3
_ASR_INAUDIBLE_CONTEXT_SEC = _perf_governor.ASR_INAUDIBLE_CONTEXT_SEC if _perf_governor is not None else 1.0
# WARNING: the fallback numbers below must match CAPTION_CAST_NAMES_MAX and CAPTION_TITLE_FACTS_KEEP_S in performance_governor.py; they are used only when that module fails to import.
_CAPTION_CAST_NAMES_MAX = getattr(_perf_governor, "CAPTION_CAST_NAMES_MAX", 20) if _perf_governor is not None else 20
_CAPTION_TITLE_FACTS_KEEP_S = getattr(_perf_governor, "CAPTION_TITLE_FACTS_KEEP_S", 60.0) if _perf_governor is not None else 60.0
_ASR_AGREE_MIN_SHARE = _perf_governor.ASR_AGREE_MIN_SHARE if _perf_governor is not None else 0.6

# WARNING: the fallback numbers below must match ASR_CUE_MAX_SEC, ASR_CUE_MAX_CHARS, ASR_CUE_GAP_BREAK_SEC in performance_governor.py; they are used only when that module fails to import.
_ASR_CUE_MAX_SEC = _perf_governor.ASR_CUE_MAX_SEC if _perf_governor is not None else 6.0
_ASR_CUE_MAX_CHARS = _perf_governor.ASR_CUE_MAX_CHARS if _perf_governor is not None else 84
_ASR_CUE_GAP_BREAK_SEC = _perf_governor.ASR_CUE_GAP_BREAK_SEC if _perf_governor is not None else 0.8
_ASR_SENTENCE_END = (".", "?", "!", "\u2026")

# WARNING: the fallback numbers below must match ASR_NO_SPEECH_PROB_MAX, ASR_AVG_LOGPROB_MIN in performance_governor.py; they are used only when that module fails to import.
_ASR_NO_SPEECH_PROB_MAX = _perf_governor.ASR_NO_SPEECH_PROB_MAX if _perf_governor is not None else 0.75
_ASR_AVG_LOGPROB_MIN = _perf_governor.ASR_AVG_LOGPROB_MIN if _perf_governor is not None else -1.5

# WARNING: the fallback numbers below must match ASR_ECHO_MAX_WORD_PROB, ASR_ECHO_REPEAT_MIN, ASR_ECHO_REPEAT_MAX_WORD_PROB in performance_governor.py; they are used only when that module fails to import.
_ASR_ECHO_MAX_WORD_PROB = _perf_governor.ASR_ECHO_MAX_WORD_PROB if _perf_governor is not None else 0.5
_ASR_ECHO_REPEAT_MIN = _perf_governor.ASR_ECHO_REPEAT_MIN if _perf_governor is not None else 3
_ASR_ECHO_REPEAT_MAX_WORD_PROB = _perf_governor.ASR_ECHO_REPEAT_MAX_WORD_PROB if _perf_governor is not None else 0.75
# WARNING: the fallback number below must match ASR_SHORT_PHRASE_MAX_WORD_PROB in performance_governor.py; it is used only when that module fails to import.
_ASR_SHORT_PHRASE_MAX_WORD_PROB = _perf_governor.ASR_SHORT_PHRASE_MAX_WORD_PROB if _perf_governor is not None else 0.8
# WARNING: owner 2026-11-11: "I love you" appeared in quiet moments; these short lines are real speech too, so they are dropped only when the word confidence is low (see _asr_cue_reject_reason).
_ASR_SHORT_STOCK_LINE_RE = re.compile(
    r"^(i love you( (so|too|all))?|love you|thank you( (so|very) much)?|thanks|you|bye(-| )?bye|bye|okay|oh|yeah|hmm+|mm+|uh+|um+)[.!?, ]*$", re.I)
# WARNING: owner 2026-11-11: a dog's bark at the start of a show came out as the one word "the"; Whisper fills a short noise with a lone article or an animal sound, and a caption of that kind is never a real line, so it is dropped whatever its confidence.
_ASR_LONE_FUNCTION_WORD_RE = re.compile(r"^(the|a|an|and|of|to|in|is|it|that|uh|um)[.!?,\u2026 ]*$", re.I)
_ASR_ANIMAL_NOISE_RE = re.compile(r"^(woof|ruff|arf|yip|yap|bark|bow[- ]?wow|grr+|rrr+)([- ](woof|ruff|arf|yip|yap|bark))*[.!?,\u2026 ]*$", re.I)
# WARNING: owner 2026-12-22 caption tests: base.en wrote "Thanks for watching, and I'll see you in the next video." over music in Aladdin S01E01; a line that starts with one of Whisper's video sign-offs is dropped whatever follows it.
_ASR_STOCK_PHRASE_RE = re.compile(
    r"^((thanks|thank you) (so much )?for watching|please subscribe( to (my|the) channel)?|(don't forget to |please )?like and subscribe|"
    r"see you (guys )?in the next (video|one)|subtitles by .*|captions by .*|amara\.org.*|www\..*)([.!,]|$)", re.I)
# WARNING: the fallback numbers below must match ASR_SHORT_CUE_MAX_WORDS and ASR_SHORT_CUE_MIN_WORD_PROB in performance_governor.py; they are used only when that module fails to import.
_ASR_SHORT_CUE_MAX_WORDS = _perf_governor.ASR_SHORT_CUE_MAX_WORDS if _perf_governor is not None else 3
_ASR_SHORT_CUE_MIN_WORD_PROB = _perf_governor.ASR_SHORT_CUE_MIN_WORD_PROB if _perf_governor is not None else 0.4

# WARNING: the fallback numbers below must match ASR_RECOVER_ENABLED, ASR_RECOVER_MIN_GAP_SEC, ASR_RECOVER_PAD_SEC, ASR_RECOVER_MAX_WINDOWS, ASR_RECOVER_JOIN_SEC, ASR_RECOVER_MAX_WINDOW_SEC, ASR_RECOVER_BEAM, ASR_RECOVER_MAX_SEC, ASR_RECOVER_MAX_FRAC_OF_CHUNK, ASR_RECOVER_KEEP_LEAD_SEC, ASR_RECOVER_MIN_WORD_PROB, ASR_RECOVER_MIN_AVG_LOGPROB, ASR_RECOVER_MAX_NO_SPEECH, ASR_RECOVER_MAX_WORDS_PER_SEC, ASR_RECOVER_MAX_OVERLAP_FRAC, ASR_RUNAWAY_CHAR_RUN, ASR_RUNAWAY_WORD_RUN in performance_governor.py; they are used only when that module fails to import.
_ASR_RECOVER_ENABLED = _perf_governor.ASR_RECOVER_ENABLED if _perf_governor is not None else True
_ASR_RECOVER_MIN_GAP_SEC = _perf_governor.ASR_RECOVER_MIN_GAP_SEC if _perf_governor is not None else 0.9
_ASR_RECOVER_PAD_SEC = _perf_governor.ASR_RECOVER_PAD_SEC if _perf_governor is not None else 0.3
_ASR_RECOVER_MAX_WINDOWS = _perf_governor.ASR_RECOVER_MAX_WINDOWS if _perf_governor is not None else 2
_ASR_RECOVER_JOIN_SEC = _perf_governor.ASR_RECOVER_JOIN_SEC if _perf_governor is not None else 3.0
_ASR_RECOVER_MAX_WINDOW_SEC = _perf_governor.ASR_RECOVER_MAX_WINDOW_SEC if _perf_governor is not None else 14.0
_ASR_RECOVER_BEAM = _perf_governor.ASR_RECOVER_BEAM if _perf_governor is not None else 3
_ASR_RECOVER_MAX_SEC = _perf_governor.ASR_RECOVER_MAX_SEC if _perf_governor is not None else 6.0
_ASR_RECOVER_MAX_FRAC_OF_CHUNK = _perf_governor.ASR_RECOVER_MAX_FRAC_OF_CHUNK if _perf_governor is not None else 0.5
_ASR_RECOVER_KEEP_LEAD_SEC = _perf_governor.ASR_RECOVER_KEEP_LEAD_SEC if _perf_governor is not None else 8.0
_ASR_RECOVER_MIN_WORD_PROB = _perf_governor.ASR_RECOVER_MIN_WORD_PROB if _perf_governor is not None else 0.4
_ASR_RECOVER_MIN_AVG_LOGPROB = _perf_governor.ASR_RECOVER_MIN_AVG_LOGPROB if _perf_governor is not None else -0.95
_ASR_RECOVER_MAX_NO_SPEECH = _perf_governor.ASR_RECOVER_MAX_NO_SPEECH if _perf_governor is not None else 0.5
_ASR_RECOVER_MAX_WORDS_PER_SEC = _perf_governor.ASR_RECOVER_MAX_WORDS_PER_SEC if _perf_governor is not None else 5.0
_ASR_RECOVER_MAX_OVERLAP_FRAC = _perf_governor.ASR_RECOVER_MAX_OVERLAP_FRAC if _perf_governor is not None else 0.3
# WARNING: the fallback numbers below must match ASR_THIN_MIN_SEC, ASR_THIN_WORDS_PER_SEC and CAPTION_THIN_RECHECK in performance_governor.py; they are used only when that module fails to import.
_ASR_THIN_MIN_SEC = _perf_governor.ASR_THIN_MIN_SEC if _perf_governor is not None else 3.0
_ASR_THIN_WORDS_PER_SEC = _perf_governor.ASR_THIN_WORDS_PER_SEC if _perf_governor is not None else 0.8
_CAPTION_THIN_RECHECK = _perf_governor.CAPTION_THIN_RECHECK if _perf_governor is not None else {"lite": False, "standard": True, "performance": True, "max": True}
_ASR_RUNAWAY_CHAR_RUN = _perf_governor.ASR_RUNAWAY_CHAR_RUN if _perf_governor is not None else 12
_ASR_RUNAWAY_WORD_RUN = _perf_governor.ASR_RUNAWAY_WORD_RUN if _perf_governor is not None else 6

# WARNING: the fallback numbers below must match ASR_LOOP_MIN_CHARS, ASR_LOOP_COMPRESSION_MAX in performance_governor.py; they are used only when that module fails to import.
_ASR_LOOP_MIN_CHARS = _perf_governor.ASR_LOOP_MIN_CHARS if _perf_governor is not None else 24
_ASR_LOOP_COMPRESSION_MAX = _perf_governor.ASR_LOOP_COMPRESSION_MAX if _perf_governor is not None else 2.4

_ASR_MUSIC_CAPTION_TEXT = "\u266a"
# WARNING: the fallback numbers below must match ASR_MUSIC_MIN_SEC, ASR_MUSIC_BRIDGE_SEC, ASR_MUSIC_PIECE_SEC, ASR_MUSIC_MIN_RMS_DB, ASR_MUSIC_PEAK_PERSIST_MIN, ASR_MUSIC_ENVELOPE_CV_MAX, ASR_MUSIC_REPLACE_FRAC, ASR_MUSIC_REPLACE_MAX_WORD_PROB in performance_governor.py; they are used only when that module fails to import.
_ASR_MUSIC_MIN_SEC = _perf_governor.ASR_MUSIC_MIN_SEC if _perf_governor is not None else 2.0
_ASR_MUSIC_BRIDGE_SEC = _perf_governor.ASR_MUSIC_BRIDGE_SEC if _perf_governor is not None else 1.0
_ASR_MUSIC_PIECE_SEC = _perf_governor.ASR_MUSIC_PIECE_SEC if _perf_governor is not None else 6.0
_ASR_MUSIC_MIN_RMS_DB = _perf_governor.ASR_MUSIC_MIN_RMS_DB if _perf_governor is not None else -38.0
_ASR_MUSIC_PEAK_PERSIST_MIN = _perf_governor.ASR_MUSIC_PEAK_PERSIST_MIN if _perf_governor is not None else 0.60
_ASR_MUSIC_ENVELOPE_CV_MAX = _perf_governor.ASR_MUSIC_ENVELOPE_CV_MAX if _perf_governor is not None else 0.35
_ASR_MUSIC_REPLACE_FRAC = _perf_governor.ASR_MUSIC_REPLACE_FRAC if _perf_governor is not None else 0.7
_ASR_MUSIC_REPLACE_MAX_WORD_PROB = _perf_governor.ASR_MUSIC_REPLACE_MAX_WORD_PROB if _perf_governor is not None else 0.5

# WARNING: the fallback numbers below must match ASR_NAME_MIN_WORD_PROB, ASR_NAME_MIN_CUES, ASR_NAME_MIN_LEN, ASR_NAME_MAX_LEARNED, ASR_NAME_SIMILAR_MIN in performance_governor.py; they are used only when that module fails to import.
_ASR_NAME_MIN_WORD_PROB = _perf_governor.ASR_NAME_MIN_WORD_PROB if _perf_governor is not None else 0.85
_ASR_NAME_MIN_CUES = _perf_governor.ASR_NAME_MIN_CUES if _perf_governor is not None else 2
_ASR_NAME_MIN_LEN = _perf_governor.ASR_NAME_MIN_LEN if _perf_governor is not None else 3
_ASR_NAME_MAX_LEARNED = _perf_governor.ASR_NAME_MAX_LEARNED if _perf_governor is not None else 6
_ASR_NAME_SIMILAR_MIN = _perf_governor.ASR_NAME_SIMILAR_MIN if _perf_governor is not None else 0.75

# WARNING: the fallback numbers below must match ASR_CARRY_COVER_FRAC, ASR_CARRY_NEAR_SEC in performance_governor.py; they are used only when that module fails to import.
_ASR_CARRY_COVER_FRAC = _perf_governor.ASR_CARRY_COVER_FRAC if _perf_governor is not None else 0.4
_ASR_CARRY_NEAR_SEC = _perf_governor.ASR_CARRY_NEAR_SEC if _perf_governor is not None else 1.5


def _asr_words(text):
    return re.findall(r"[a-z0-9']+", (text or "").lower())


# WARNING: the fallback numbers below must match CAPTION_REPEAT_MIN_WORDS and CAPTION_REPEAT_MAX_GAP_SEC in performance_governor.py; they are used only when that module fails to import.
CAPTION_REPEAT_MIN_WORDS = _perf_governor.CAPTION_REPEAT_MIN_WORDS if _perf_governor is not None else 2
CAPTION_REPEAT_MAX_GAP_SEC = _perf_governor.CAPTION_REPEAT_MAX_GAP_SEC if _perf_governor is not None else 1.5
# WARNING: the fallback number below must match CAPTION_REPEAT_WHOLE_MAX_GAP_SEC in performance_governor.py; it is used only when that module fails to import.
CAPTION_REPEAT_WHOLE_MAX_GAP_SEC = _perf_governor.CAPTION_REPEAT_WHOLE_MAX_GAP_SEC if _perf_governor is not None else 10.0


def caption_repeat_count(prev_text, text):
    """How many of text's first words repeat the last words of prev_text (the caption just before it), punctuation and case left aside; 0 when fewer than CAPTION_REPEAT_MIN_WORDS repeat."""
    words = _asr_words(text)
    prev = _asr_words(prev_text)
    for k in range(min(len(prev), len(words)), CAPTION_REPEAT_MIN_WORDS - 1, -1):
        if k > 0 and prev[-k:] == words[:k]:
            return k
    return 0


def caption_repeats_before(prev_text, text, gap_sec):
    """How many of text's first words repeat the caption before it, gap_sec after it ended: its last words within CAPTION_REPEAT_MAX_GAP_SEC, or the whole of it within CAPTION_REPEAT_WHOLE_MAX_GAP_SEC; 0 when none."""
    # WARNING: owner 2026-12-26 ("hes not going to hurt you, / hes not going to hurt you, hes harmless ... i dont want it doubled up"): a caption that starts with the whole caption before it came after a pause longer than the 1.5 s the overlap of words was looked for in, and showed doubled.
    k = caption_repeat_count(prev_text, text)
    if not k or gap_sec is None:
        return 0
    if float(gap_sec) <= CAPTION_REPEAT_MAX_GAP_SEC:
        return k
    if float(gap_sec) <= CAPTION_REPEAT_WHOLE_MAX_GAP_SEC and k == len(_asr_words(prev_text)):
        return k
    return 0


def caption_repeat_trim(prev_text, text):
    """text with its first words taken off where they repeat the last words of prev_text (owner 2026-12-25 send_logs92: "the first line, repeating as the beginning of the second line"); text unchanged when nothing repeats, "" when all of it does."""
    k = caption_repeat_count(prev_text, text)
    if not k:
        return text
    tokens = list(re.finditer(r"[a-z0-9']+", (text or "").lower()))
    if k >= len(tokens):
        return ""
    return text[tokens[k].start():]


def _asr_prompt_vocab(prompt):
    return frozenset(_asr_words(prompt))


def _asr_max_sentence_repeat(text):
    """Longest run of identical consecutive sentences ("Prisoners of Love. Prisoners of Love. ...")."""
    sents = [" ".join(_asr_words(x)) for x in re.split(r"(?<=[.!?])\s+", (text or "").strip())]
    sents = [x for x in sents if x]
    best = run = 0
    prev = None
    for x in sents:
        run = run + 1 if x == prev else 1
        prev = x
        best = max(best, run)
    return best


def _asr_longest_word_run(words):
    best = run = 0
    prev = None
    for w in words:
        run = run + 1 if w == prev else 1
        prev = w
        best = max(best, run)
    return best


def _asr_loop_reason(text):
    """Why a segment's own text is a decoder loop (a few characters repeated over and over), or None."""
    t = (text or "").strip()
    if len(t) < _ASR_LOOP_MIN_CHARS:
        return None
    raw = t.encode("utf-8", "ignore")
    ratio = len(raw) / float(max(1, len(zlib.compress(raw))))
    if ratio >= _ASR_LOOP_COMPRESSION_MAX:
        return "repetition loop: the segment's own text compresses %.1fx (limit %.1fx)" % (
            ratio, _ASR_LOOP_COMPRESSION_MAX)
    return None


def _asr_cue_reject_reason(text, word_prob, vocab):
    """Why a cue is a hallucination (stock phrase or an echo of the title hint), or None to keep it."""
    words = _asr_words(text)
    if not words:
        return None
    if _ASR_STOCK_PHRASE_RE.match((text or "").strip()):
        return "stock phrase Whisper invents over silence/noise"
    if _ASR_LONE_FUNCTION_WORD_RE.match((text or "").strip()):
        return "lone function word Whisper invents over a short noise"
    if _ASR_ANIMAL_NOISE_RE.match((text or "").strip()):
        return "animal sound Whisper writes over a bark"
    if (word_prob is not None and word_prob < _ASR_SHORT_PHRASE_MAX_WORD_PROB
            and _ASR_SHORT_STOCK_LINE_RE.match((text or "").strip())):
        return "short line Whisper invents over quiet: word confidence %.2f < %.2f" % (
            word_prob, _ASR_SHORT_PHRASE_MAX_WORD_PROB)
    if word_prob is not None and len(words) <= _ASR_SHORT_CUE_MAX_WORDS and word_prob < _ASR_SHORT_CUE_MIN_WORD_PROB:
        return "short caption the model was unsure of: %d word(s), word confidence %.2f < %.2f" % (
            len(words), word_prob, _ASR_SHORT_CUE_MIN_WORD_PROB)
    if vocab and word_prob is not None and all(w in vocab for w in words):
        if word_prob < _ASR_ECHO_MAX_WORD_PROB:
            return "title echo: only title words, word confidence %.2f < %.2f" % (
                word_prob, _ASR_ECHO_MAX_WORD_PROB)
        if (_asr_max_sentence_repeat(text) >= _ASR_ECHO_REPEAT_MIN
                and word_prob < _ASR_ECHO_REPEAT_MAX_WORD_PROB):
            return "repeated title echo: only title words said %d+ times, word confidence %.2f < %.2f" % (
                _ASR_ECHO_REPEAT_MIN, word_prob, _ASR_ECHO_REPEAT_MAX_WORD_PROB)
    return None


def _asr_recovery_reject_reason(text, word_prob, avg_logprob, no_speech_prob, gap_sec, vocab):
    """The strict gate for text found by gap recovery; None means accept."""
    base = _asr_cue_reject_reason(text, word_prob, vocab)
    if base:
        return base
    words = _asr_words(text)
    if not words:
        return "no words"
    if word_prob is None or word_prob < _ASR_RECOVER_MIN_WORD_PROB:
        return "word confidence %s < %.2f" % (
            "n/a" if word_prob is None else "%.2f" % word_prob, _ASR_RECOVER_MIN_WORD_PROB)
    if avg_logprob is not None and avg_logprob < _ASR_RECOVER_MIN_AVG_LOGPROB:
        return "avg_logprob %.2f < %.2f" % (avg_logprob, _ASR_RECOVER_MIN_AVG_LOGPROB)
    if no_speech_prob is not None and no_speech_prob > _ASR_RECOVER_MAX_NO_SPEECH:
        return "no_speech %.2f > %.2f" % (no_speech_prob, _ASR_RECOVER_MAX_NO_SPEECH)
    if (re.search(r"(.)\1{%d,}" % (_ASR_RUNAWAY_CHAR_RUN - 1), text or "")
            or _asr_longest_word_run(words) >= _ASR_RUNAWAY_WORD_RUN):
        return "runaway repetition"
    if len(words) > gap_sec * _ASR_RECOVER_MAX_WORDS_PER_SEC + 1:
        return "%d words cannot fit in %.1fs" % (len(words), gap_sec)
    return None


_ASR_PROMPT_TAG_RE = re.compile(
    r"\bs\d{1,2}\s*e\d{1,3}(?:\s*[-\u2013]?\s*e?\d{1,3})*\b"
    r"|\b\d{1,2}x\d{1,3}(?:\s*[-\u2013]\s*\d{1,3})*\b"
    r"|\bseason\s*\d+\b|\bepisode\s*\d+\b|\bepisodes?\s*\d+\b",
    re.I)
_ASR_PROMPT_JUNK_RE = re.compile(
    r"^(s\d{1,2}\s*e\d{1,3}|e\d{1,3}|\d{1,4}|\d{1,2}x\d{1,3}|season\s*\d+|episode\s*\d+)$",
    re.I)


def _asr_prompt_for(file_path):
    """Short vocabulary hint for Whisper built from the file's own names."""
    try:
        stem = os.path.splitext(os.path.basename(file_path))[0]
        stem = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", stem)
        stem = re.sub(r"[._]+", " ", stem)
        stem = _ASR_PROMPT_TAG_RE.sub(" ", stem)
        parts = [p.strip() for p in stem.split(" - ")]
        parts = [p for p in parts if p and not _ASR_PROMPT_JUNK_RE.match(p)]
        if len(parts) == 1:
            parts = [re.split(r"\b(19|20)\d{2}\b|\b(480|720|1080|2160)p\b", parts[0])[0].strip()]
        parts = [p for p in parts if p]
        if not parts:
            return None
        return (". ".join(parts) + ".")[:120]
    except Exception as _swallowed_error:
        _log_swallowed("_asr_prompt_for: stem = os.path.splitext(os.path.basename(file_path))[0]", _swallowed_error)
        return None


# WARNING: the fallback numbers below must match CAPTION_WHOLE_WINDOWS, CAPTION_WHOLE_WINDOW_MAX_SEC, CAPTION_WHOLE_WINDOW_PAD_SEC and CAPTION_CONTEXT_CHARS in performance_governor.py; they are used only when that module fails to import.
_CAPTION_WHOLE_WINDOWS = _perf_governor.CAPTION_WHOLE_WINDOWS if _perf_governor is not None else {"lite": True, "standard": True, "performance": True, "max": True}
_CAPTION_WHOLE_WINDOW_MAX_SEC = _perf_governor.CAPTION_WHOLE_WINDOW_MAX_SEC if _perf_governor is not None else 30.0
_CAPTION_WHOLE_WINDOW_PAD_SEC = _perf_governor.CAPTION_WHOLE_WINDOW_PAD_SEC if _perf_governor is not None else 0.3
_CAPTION_CONTEXT_CHARS = _perf_governor.CAPTION_CONTEXT_CHARS if _perf_governor is not None else 200
# WARNING: the fallback values below must match CAPTION_CONTEXT_CHARS_BY_QUALITY in performance_governor.py; they are used only when that module fails to import.
_CAPTION_CONTEXT_CHARS_BY_QUALITY = getattr(_perf_governor, "CAPTION_CONTEXT_CHARS_BY_QUALITY", {"max": 400}) if _perf_governor is not None else {"max": 400}


def _caption_context_chars():
    """How many characters of the lines last said the reads are handed: CAPTION_CONTEXT_CHARS_BY_QUALITY for this PC's Captions Quality, else CAPTION_CONTEXT_CHARS."""
    try:
        quality = _perf_governor.caption_quality() if _perf_governor is not None else "lite"
    except Exception as _swallowed_error:
        _log_swallowed("_caption_context_chars: caption_quality", _swallowed_error)
        quality = "lite"
    return int(_CAPTION_CONTEXT_CHARS_BY_QUALITY.get(quality, _CAPTION_CONTEXT_CHARS))


def caption_whole_windows(mode=None):
    """True when this PC (or the named performance mode) reads speech in whole windows (_asr_whole_spans) instead of one pause-to-pause stretch at a time."""
    if mode is None:
        try:
            # WARNING: owner 2026-12-22: the captions follow the Captions Quality button (performance_governor.caption_quality): the best this PC may use until another is picked; the performance mode no longer decides it.
            mode = _perf_governor.caption_quality() if _perf_governor is not None else "lite"
        except Exception as _swallowed_error:
            _log_swallowed("caption_whole_windows: get_mode", _swallowed_error)
            mode = "lite"
    return bool(_CAPTION_WHOLE_WINDOWS.get(str(mode), False))


def _asr_whole_spans(spans, sampling_rate, audio_len):
    """The speech spans joined across every pause into windows from the first speech to the last, each at most CAPTION_WHOLE_WINDOW_MAX_SEC long, a little padded on each side."""
    # WARNING: owner 2026-12-22 ("short scans are for the start of a channel"; caption tests on Aladdin S01E01 against large-v3): read one stretch at a time, a word had no sentence around it (gates heard as dates, Abis Mal as obvious mall) and a shout over action music the detector cut short was never read ("Stand firm, men! Don't just sit there, they're getting away!"); read whole, base.en went from 75.3% to 78.5% of the words right at the same speed.
    pad = int(_CAPTION_WHOLE_WINDOW_PAD_SEC * sampling_rate)
    max_len = int(_CAPTION_WHOLE_WINDOW_MAX_SEC * sampling_rate)
    windows = []
    for sp in spans:
        if windows and sp["end"] - windows[-1]["start"] <= max_len:
            windows[-1]["end"] = sp["end"]
            continue
        windows.append({"start": sp["start"], "end": sp["end"]})
    for w in windows:
        w["start"] = max(0, w["start"] - pad)
        w["end"] = min(int(audio_len), w["end"] + pad)
    for a, b in zip(windows, windows[1:]):
        if a["end"] > b["start"]:
            a["end"] = b["start"]
    return windows


def _asr_context_prompt(hint, said):
    """The prompt handed to the caption model: the names hint, then the last CAPTION_CONTEXT_CHARS characters of the lines said before (said: their texts, oldest first; sound marks left out)."""
    # WARNING: owner 2026-12-22 caption tests: with the lines said before it, a read's made-up words fell from 65 to 48 (small.en) and a name said once well was kept (Abis Mal); the lines go only to the model's prompt, never into the prompt the echo guard drops captions by.
    chars = _caption_context_chars()
    if chars <= 0 or not said:
        return hint
    text = " ".join(t for t in said if t and not t.startswith("[")).strip()
    if not text:
        return hint
    text = text[-chars:]
    if " " in text and not text[0].isspace():
        text = text.split(" ", 1)[1]
    return ((hint + " ") if hint else "") + text


def _asr_merge_spans(spans, sampling_rate):
    """Merge VAD spans whose gap is under _ASR_MERGE_GAP_SEC without letting a clip exceed _ASR_MAX_CLIP_SEC."""
    merged = []
    max_gap = int(_ASR_MERGE_GAP_SEC * sampling_rate)
    max_len = int(_ASR_MAX_CLIP_SEC * sampling_rate)
    for sp in spans:
        if merged:
            last = merged[-1]
            if sp["start"] - last["end"] <= max_gap and sp["end"] - last["start"] <= max_len:
                last["end"] = sp["end"]
                continue
        merged.append({"start": sp["start"], "end": sp["end"]})
    return merged


_CUE_WORD_STARTS = {}
# WARNING: the fallback number below must match CUE_WORD_STARTS_MAX in performance_governor.py; it is used only when that module fails to import.
_CUE_WORD_STARTS_MAX = _perf_governor.CUE_WORD_STARTS_MAX if _perf_governor is not None else 4000


def note_cue_word_starts(start_sec, text, word_starts):
    """Remembers when each word of a live caption cue is said (seconds in the file, one per word of `text`), so the display can change a long caption's rows at the moment the words are spoken."""
    if not word_starts or not text:
        return
    if len(_CUE_WORD_STARTS) >= _CUE_WORD_STARTS_MAX:
        for key in list(_CUE_WORD_STARTS)[:_CUE_WORD_STARTS_MAX // 4]:
            _CUE_WORD_STARTS.pop(key, None)
    _CUE_WORD_STARTS[(round(float(start_sec), 2), text)] = list(word_starts)


def cue_word_starts(start_sec, text):
    """The word start times (seconds) noted for the cue that starts at start_sec with this text, or None when none were noted."""
    return _CUE_WORD_STARTS.get((round(float(start_sec), 2), text))


# WARNING: the fallback numbers below must match ASR_SMEAR_WORD_SEC, ASR_SMEAR_SPEECH_SHARE and ASR_SMEAR_WORD_KEEP_SEC in performance_governor.py; they are used only when that module fails to import.
_ASR_SMEAR_WORD_SEC = _perf_governor.ASR_SMEAR_WORD_SEC if _perf_governor is not None else 1.5
_ASR_SMEAR_SPEECH_SHARE = _perf_governor.ASR_SMEAR_SPEECH_SHARE if _perf_governor is not None else 0.5
_ASR_SMEAR_WORD_KEEP_SEC = _perf_governor.ASR_SMEAR_WORD_KEEP_SEC if _perf_governor is not None else 0.6


def _asr_unsmear_words(seg, offset, speech):
    """The segment with its word times put right where the model stretched a word over music or quiet before it was said: the last such word ends where it ended and lasts ASR_SMEAR_WORD_KEEP_SEC, and every word before it in the segment moves on by the same seconds (speech: the speech finder's [(start, end)] in file seconds; offset: the segment's own start in the file)."""
    # WARNING: owner 2026-12-22 ("stuff showing up at wrong time again"): read in whole windows, a shout over action music the speech finder did not hear is still read, but the model's times smear its words back across the music: "There they are!" was said at 284.7 s and shown at 278.0 s.
    words = list(getattr(seg, "words", None) or [])
    if not words or any(getattr(w, "start", None) is None or getattr(w, "end", None) is None for w in words):
        return seg
    last = None
    for i, w in enumerate(words):
        a, b = offset + float(w.start), offset + float(w.end)
        if b - a < _ASR_SMEAR_WORD_SEC:
            continue
        heard = sum(max(0.0, min(b, y) - max(a, x)) for x, y in speech)
        if heard < _ASR_SMEAR_SPEECH_SHARE * (b - a):
            last = i
    if last is None:
        return seg
    shift = (float(words[last].end) - _ASR_SMEAR_WORD_KEEP_SEC) - float(words[last].start)
    if shift <= 0:
        return seg
    import dataclasses

    def _moved(w, start, end):
        if dataclasses.is_dataclass(w):
            return dataclasses.replace(w, start=start, end=end)
        return types.SimpleNamespace(**dict(vars(w), start=start, end=end))
    new_words = [_moved(w, float(w.start) + shift, float(w.end) + (shift if i < last else 0.0)) if i <= last else w
                 for i, w in enumerate(words)]
    new_start = min(float(getattr(seg, "start", new_words[0].start)) + shift, float(new_words[0].start))
    if dataclasses.is_dataclass(seg):
        return dataclasses.replace(seg, words=new_words, start=new_start)
    return types.SimpleNamespace(**dict(vars(seg), words=new_words, start=new_start))


def _asr_split_segment(seg, offset=0.0):
    """Split one Whisper segment into short caption cues, with times shifted by `offset`."""
    nsp = getattr(seg, "no_speech_prob", None)
    alp = getattr(seg, "avg_logprob", None)
    loop = _asr_loop_reason(getattr(seg, "text", None))

    def _mean_prob(ws):
        ps = [w.probability for w in ws if getattr(w, "probability", None) is not None]
        return (sum(ps) / len(ps)) if ps else None

    def mk(a, b, text, ws=()):
        return types.SimpleNamespace(start=a, end=b, text=text,
                                     no_speech_prob=nsp, avg_logprob=alp,
                                     word_prob=_mean_prob(ws), recovered=False, runaway=loop,
                                     word_list=[(w.word, getattr(w, "probability", None)) for w in ws],
                                     word_times=[offset + float(w.start) for w in ws] if ws and all(getattr(w, "start", None) is not None for w in ws) else None)

    words = getattr(seg, "words", None) or []
    whole = [mk(offset + float(seg.start), offset + float(seg.end), (seg.text or "").strip(), words)]
    if not words or any(getattr(w, "start", None) is None or getattr(w, "end", None) is None
                        for w in words):
        return whole
    cues, cur = [], []

    def flush():
        if cur:
            text = "".join((w.word or "") for w in cur).strip()
            if text:
                cues.append(mk(offset + float(cur[0].start), offset + float(cur[-1].end), text, list(cur)))
            del cur[:]

    for w in words:
        wtext = w.word or ""
        if cur:
            gap = w.start - cur[-1].end
            dur = w.end - cur[0].start
            chars = len("".join((x.word or "") for x in cur)) + len(wtext)
            if gap >= _ASR_CUE_GAP_BREAK_SEC or dur > _ASR_CUE_MAX_SEC or chars > _ASR_CUE_MAX_CHARS:
                flush()
        cur.append(w)
        tail = wtext.rstrip().rstrip("\"'\u201d\u2019)")
        chars_now = len("".join((x.word or "") for x in cur).strip())
        if tail.endswith(_ASR_SENTENCE_END) and chars_now >= 12:
            flush()
        elif tail.endswith((",", ";", ":")) and chars_now > 55:
            flush()
    flush()
    if loop and cues:
        # WARNING: owner 2026-12-04, send_logs29: a segment whose text loops ('Hey, Kagome!' over and over) lost every cue, the real first line too; the first cue of each wording, when its own text is not a loop, is kept.
        seen = set()
        for c in cues:
            words = " ".join(_asr_words(c.text))
            if words and words not in seen and not _asr_loop_reason(c.text):
                seen.add(words)
                c.runaway = None
    return cues or whole


def _asr_finalize_cue_timing(cues):
    """Puts the cues in time order and nothing else: each cue keeps the exact start and end the model heard; how long it stays on screen is the display's rule, not baked into the cue."""
    # WARNING: owner 2026-11-16
    cues.sort(key=lambda c: c.start)


_ASR_SYNC_EARLY_SEC = _perf_governor.ASR_SYNC_EARLY_SEC if _perf_governor is not None else 0.25
_ASR_SYNC_LATE_SEC = _perf_governor.ASR_SYNC_LATE_SEC if _perf_governor is not None else 1.0


def _asr_sync_stats(cues, spans, sampling_rate):
    """Compares where the first cue of each detected speech stretch starts with where the speech itself starts; returns (stretches, median_ms, min_ms, max_ms, early, late) or None when nothing can be compared."""
    # WARNING: owner 2026-11-15: captions show early and late
    offsets = []
    for sp in spans:
        sp_start = sp["start"] / float(sampling_rate)
        sp_end = sp["end"] / float(sampling_rate)
        first = None
        for c in cues:
            if sp_start - 1.0 <= c.start < sp_end and (first is None or c.start < first):
                first = c.start
        if first is not None:
            offsets.append(first - sp_start)
    if not offsets:
        return None
    ordered = sorted(offsets)
    mid = ordered[len(ordered) // 2] if len(ordered) % 2 else (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2.0
    return (len(ordered), int(mid * 1000), int(ordered[0] * 1000), int(ordered[-1] * 1000),
            sum(1 for o in ordered if o < -_ASR_SYNC_EARLY_SEC), sum(1 for o in ordered if o > _ASR_SYNC_LATE_SEC))


class _SegList(list):
    """list of cue-like objects plus VAD stats for the per-chunk log line."""
    vad_islands = 0
    vad_speech_sec = 0.0
    recover_tried = 0
    recover_ok = 0
    continued = 0
    recover_sec = 0.0
    music_secs = ()
    sync_stats = None
    audio_secs = 0.0
    said_sec = 0.0


def _asr_uncovered_ranges(a, b, intervals):
    """Parts of [a, b] not covered by any (start, end) in `intervals`."""
    out, cur = [], a
    for s, e in sorted(intervals):
        if e <= cur:
            continue
        if s >= b:
            break
        if s > cur:
            out.append((cur, s))
        cur = max(cur, e)
    if cur < b:
        out.append((cur, b))
    return out


def _asr_recover_gaps(model, audio, sampling_rate, raw_spans, out, own_len, language, prompt,
                      budget_sec, should_stop):
    """Re-read VAD-detected speech the first pass left uncaptioned and append accepted cues to `out`. Never raises."""
    t_start = time.monotonic()
    deadline = t_start + budget_sec
    vocab = _asr_prompt_vocab(prompt)
    secs = len(audio) / float(sampling_rate)
    try:
        cue_iv = [(float(c.start), float(c.end)) for c in out]
        gaps = []
        for sp in raw_spans:
            a = sp["start"] / float(sampling_rate)
            b = min(sp["end"] / float(sampling_rate), own_len)
            if a >= own_len:
                continue
            for ga, gb in _asr_uncovered_ranges(a, b, cue_iv):
                if (gb - ga >= _ASR_RECOVER_MIN_GAP_SEC
                        and _asr_music_fraction(getattr(out, "music_secs", ()), ga, gb) < _ASR_MUSIC_REPLACE_FRAC):
                    gaps.append((ga, gb))
        gaps = sorted(gaps)
    except Exception as e:
        log.warning("[ASR] gap recovery could not analyse the chunk: %s", e)
        return
    windows = []
    for ga, gb in sorted(gaps):
        if (windows and ga - windows[-1]["gaps"][-1][1] <= _ASR_RECOVER_JOIN_SEC
                and gb - windows[-1]["gaps"][0][0] <= _ASR_RECOVER_MAX_WINDOW_SEC):
            windows[-1]["gaps"].append((ga, gb))
        else:
            windows.append({"gaps": [(ga, gb)]})
    for w in windows:
        w["lo"], w["hi"] = w["gaps"][0][0], w["gaps"][-1][1]
        w["sec"] = sum(b - a for a, b in w["gaps"])
    _all_gap_count = len(gaps)
    _all_gap_sec = sum(b - a for a, b in gaps)
    windows = sorted(sorted(windows, key=lambda w: -w["sec"])[:_ASR_RECOVER_MAX_WINDOWS], key=lambda w: w["lo"])
    # WARNING: owner 2026-11-11: the log showed chunks where the speech detector heard 24 s and only 9 s came back as text, with the recovery trying and finding nothing, and no line said why; these [ASR RECOVER] lines (seconds counted from the start of the chunk) say which stretches were skipped and why each recovered line was thrown away.
    if _all_gap_count:
        log.info("[ASR RECOVER] the model skipped %d stretch(es) of speech (%.1fs in all); trying %d window(s): %s",
                 _all_gap_count, _all_gap_sec, len(windows),
                 "; ".join("%.1f-%.1fs" % (w["lo"], w["hi"]) for w in windows) or "none")
    for w in windows:
        ga, gb = w["lo"], w["hi"]
        _seen_candidates = 0
        try:
            if (should_stop and should_stop()) or time.monotonic() >= deadline:
                break
            s0 = max(0.0, ga - _ASR_RECOVER_PAD_SEC)
            s1 = min(secs, gb + _ASR_RECOVER_PAD_SEC)
            clip = audio[int(s0 * sampling_rate):int(s1 * sampling_rate)]
            if clip.size == 0:
                continue
            out.recover_tried += 1
            segs = _asr_read(model, clip, language, _ASR_RECOVER_BEAM, logprob_fallback=False)
            for seg in segs:
                for c in _asr_split_segment(seg, s0):
                    text = (c.text or "").strip()
                    _seen_candidates += 1
                    mid = (float(c.start) + float(c.end)) / 2.0
                    home = next(((a, b) for a, b in w["gaps"] if a - 0.15 <= mid <= b + 0.15), None)
                    reason = getattr(c, "runaway", None) or _asr_recovery_reject_reason(
                        text, c.word_prob, c.avg_logprob, c.no_speech_prob,
                        ((home[1] - home[0]) if home else (gb - ga)) + 2 * _ASR_RECOVER_PAD_SEC, vocab)
                    if not reason and home is None:
                        reason = "lies outside the gaps (%.2f-%.2f)" % (ga, gb)
                    if not reason:
                        dur = max(0.001, float(c.end) - float(c.start))
                        ov = sum(max(0.0, min(float(c.end), e) - max(float(c.start), s)) for s, e in cue_iv)
                        if ov > _ASR_RECOVER_MAX_OVERLAP_FRAC * dur:
                            reason = "overlaps cues that already exist"
                    if not reason:
                        _w = set(_asr_words(text))
                        if len(_asr_words(text)) >= 3:
                            for nc in out:
                                if nc is c or max(0.0, float(c.start) - float(nc.end),
                                                  float(nc.start) - float(c.end)) > 1.5:
                                    continue
                                if _w and _w <= set(_asr_words(nc.text)):
                                    reason = "repeats the words of a neighbouring cue"
                                    break
                    if not reason:
                        # WARNING: owner 2026-12-25 (send_logs92, The Flash S01E14, "the first line, repeating as the beginning of the second line"): a recovered line read with padding around its gap can start with the last words of the caption before it; those words are taken off, and a line that is nothing but them is dropped.
                        _before = [nc for nc in out if nc is not c and float(nc.end) <= float(c.start) + 0.5
                                   and float(c.start) - float(nc.end) <= CAPTION_REPEAT_WHOLE_MAX_GAP_SEC]
                        _before = max(_before, key=lambda nc: float(nc.end)) if _before else None
                        _k = caption_repeats_before(_before.text, text, float(c.start) - float(_before.end)) if _before is not None else 0
                        if _k:
                            _left = caption_repeat_trim(_before.text, text)
                            if not _left.strip():
                                reason = "repeats the words of a neighbouring cue"
                            else:
                                log.info("[ASR RECOVER] window %.1f-%.1fs: %r starts with %d word(s) of the caption before it (%r); kept as %r",
                                         ga, gb, text[:60], _k, str(_before.text)[-60:], _left[:60])
                                _times = getattr(c, "word_times", None)
                                if _times and len(_times) == len(_asr_words(text)):
                                    c.start = _times[_k]
                                    c.word_times = _times[_k:]
                                else:
                                    c.word_times = None
                                _wl = getattr(c, "word_list", None)
                                if _wl and len(_wl) == len(_asr_words(text)):
                                    c.word_list = _wl[_k:]
                                c.text = text = _left
                    if reason:
                        log.info("[ASR RECOVER] window %.1f-%.1fs: dropped %r at %.1f-%.1fs (%s; word confidence %s, avg_logprob %s, no_speech %s)",
                                 ga, gb, text[:60], float(c.start), float(c.end), reason,
                                 "n/a" if c.word_prob is None else "%.2f" % c.word_prob,
                                 "n/a" if c.avg_logprob is None else "%.2f" % c.avg_logprob,
                                 "n/a" if c.no_speech_prob is None else "%.2f" % c.no_speech_prob)
                        continue
                    log.info("[ASR RECOVER] window %.1f-%.1fs: recovered %r at %.1f-%.1fs", ga, gb, text[:60], float(c.start), float(c.end))
                    out.append(c)
                    cue_iv.append((float(c.start), float(c.end)))
                    out.recover_ok += 1
            if not _seen_candidates:
                log.info("[ASR RECOVER] window %.1f-%.1fs: the model gave no text for it even when asked on its own", ga, gb)
        except Exception as e:
            log.warning("[ASR] gap recovery window %.2f-%.2f failed: %s", ga, gb, e)
    out.recover_sec = time.monotonic() - t_start


def caption_thin_recheck(mode=None):
    """True when this PC (or the named performance mode) reads a thin stretch of speech a second time before keeping its words."""
    if mode is None:
        try:
            # WARNING: owner 2026-12-22: the captions follow the Captions Quality button (performance_governor.caption_quality): the best this PC may use until another is picked; the performance mode no longer decides it.
            mode = _perf_governor.caption_quality() if _perf_governor is not None else "lite"
        except Exception as _swallowed_error:
            _log_swallowed("caption_thin_recheck: get_mode", _swallowed_error)
            mode = "lite"
    return bool(_CAPTION_THIN_RECHECK.get(str(mode), False))


def _asr_is_thin(clip_sec, n_words):
    """True for a stretch of detected speech at least ASR_THIN_MIN_SEC long that came back as fewer than ASR_THIN_WORDS_PER_SEC words a second."""
    return clip_sec >= _ASR_THIN_MIN_SEC and n_words < _ASR_THIN_WORDS_PER_SEC * clip_sec


def _asr_thin_second_read(model, clip, offset_sec, language):
    """(the second read's cues, their text): reads a thin clip again with the gap recovery's beam and keeps only the cues that pass its strict confidence gate (_asr_recovery_reject_reason); no cues when the second read is sure of nothing."""
    clip_sec = clip.size / 16000.0
    kept = []
    segs = _asr_read(model, clip, language, _ASR_RECOVER_BEAM, logprob_fallback=False)
    for seg in segs:
        for c in _asr_split_segment(seg, offset_sec):
            text = (c.text or "").strip()
            if getattr(c, "runaway", None) or _asr_recovery_reject_reason(text, c.word_prob, c.avg_logprob, c.no_speech_prob, clip_sec, frozenset()):
                continue
            kept.append(c)
    return kept, " ".join((c.text or "").strip() for c in kept)


def _asked_to_stop(should_stop):
    """True when the caller's should_stop callback says the caption work must stop; a callback that fails is logged and counts as not stopping."""
    try:
        return bool(should_stop and should_stop())
    except Exception as _swallowed_error:
        _log_swallowed("_asked_to_stop: asking the caller whether to stop", _swallowed_error)
        return False


# ============================================================================
# SECTION: Sound tags between the speech (YAMNet)
# ============================================================================
# WARNING: owner 2026-11-24: "is there a way to add on sound or something so it recongnizes more sounds like barking, meowing, whistling"; Google's YAMNet sound model (assets/models/yamnet, converted to ONNX so it runs on the onnxruntime the caption process already has) names the sounds, and a tag is written only where no kept caption of speech is, so speech always wins.
# WARNING: the fallback values below must match CAPTION_SOUND_TAGS, CAPTION_SOUND_MIN_SCORE and CAPTION_SOUND_MIN_FRAMES in performance_governor.py; they are used only when that module fails to import.
_CAPTION_SOUND_TAGS = _perf_governor.CAPTION_SOUND_TAGS if _perf_governor is not None else {"lite": False, "standard": True, "performance": True, "max": True}
_CAPTION_SOUND_MIN_SCORE = _perf_governor.CAPTION_SOUND_MIN_SCORE if _perf_governor is not None else 0.5
_CAPTION_SOUND_MIN_FRAMES = _perf_governor.CAPTION_SOUND_MIN_FRAMES if _perf_governor is not None else 2
SOUND_MODEL_FOLDER = "yamnet"
SOUND_MODEL_FILE = "yamnet.onnx"
SOUND_CLASS_FILE = "yamnet_class_map.csv"
# WARNING: YAMNet's moments: each covers SOUND_FRAME_SEC seconds of audio and the next starts SOUND_HOP_SEC later (fixed by the model).
SOUND_FRAME_SEC = 0.96
SOUND_HOP_SEC = 0.48
# WARNING: The caption written for each of YAMNet's class names (its yamnet_class_map.csv), in the usual caption style of a short sound description in square brackets.
SOUND_TAG_TEXT = {
    "Bark": "[dog barking]", "Bow-wow": "[dog barking]", "Yip": "[dog yipping]", "Howl": "[dog howling]", "Growling": "[growling]",
    "Whimper (dog)": "[dog whimpering]", "Meow": "[cat meowing]", "Purr": "[cat purring]", "Hiss": "[hissing]", "Caterwaul": "[cat yowling]",
    "Whistling": "[whistling]", "Whistle": "[whistle blows]", "Doorbell": "[doorbell rings]", "Ding-dong": "[doorbell rings]",
    "Knock": "[knocking]", "Telephone bell ringing": "[phone ringing]", "Ringtone": "[phone ringing]", "Alarm clock": "[alarm ringing]",
    "Smoke detector, smoke alarm": "[alarm beeping]", "Laughter": "[laughter]", "Baby laughter": "[baby laughing]",
    "Applause": "[applause]", "Clapping": "[applause]", "Cheering": "[cheering]", "Crying, sobbing": "[crying]", "Baby cry, infant cry": "[baby crying]",
    "Screaming": "[screaming]", "Gunshot, gunfire": "[gunshot]", "Explosion": "[explosion]", "Siren": "[siren wailing]",
    "Vehicle horn, car horn, honking": "[horn honks]", "Thunder": "[thunder rumbles]", "Glass": "[glass clinks]", "Shatter": "[glass shatters]",
    "Slam": "[door slams]", "Cough": "[coughing]", "Sneeze": "[sneezes]", "Snoring": "[snoring]", "Crowing, cock-a-doodle-doo": "[rooster crowing]",
    "Chirp, tweet": "[birds chirping]", "Neigh, whinny": "[horse neighing]", "Moo": "[cow mooing]", "Bleat": "[sheep bleating]",
    "Oink": "[pig oinking]", "Quack": "[duck quacking]", "Roar": "[roaring]",
}
_sound_classes = {"columns": None, "texts": None, "path": None, "missing_noted": False}


def caption_sound_tags(mode=None):
    """True when this PC (or the named performance mode) tags sounds between the speech."""
    if mode is None:
        try:
            # WARNING: owner 2026-12-22: the captions follow the Captions Quality button (performance_governor.caption_quality): the best this PC may use until another is picked; the performance mode no longer decides it.
            mode = _perf_governor.caption_quality() if _perf_governor is not None else "lite"
        except Exception as _swallowed_error:
            _log_swallowed("caption_sound_tags: get_mode", _swallowed_error)
            mode = "lite"
    return bool(_CAPTION_SOUND_TAGS.get(str(mode), False))


def _sound_model_files():
    """(model path, [class columns], [caption text per column]) of the sound model beside the whisper models (assets/models/yamnet), or None when its files are not there (noted in the log once)."""
    if _sound_classes["columns"] is not None:
        return _sound_classes["path"], _sound_classes["columns"], _sound_classes["texts"]
    folder = os.path.join(os.path.dirname(resolve_whisper_model_dir()), SOUND_MODEL_FOLDER)
    path, names = os.path.join(folder, SOUND_MODEL_FILE), os.path.join(folder, SOUND_CLASS_FILE)
    if not (os.path.isfile(path) and os.path.isfile(names)):
        if not _sound_classes["missing_noted"]:
            _sound_classes["missing_noted"] = True
            log.info("[ASR] no sound model in %s (%s and %s); captions carry no sound tags", folder, SOUND_MODEL_FILE, SOUND_CLASS_FILE)
        return None
    import csv
    columns, texts = [], []
    try:
        with open(names, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                text = SOUND_TAG_TEXT.get(row.get("display_name"))
                if text:
                    columns.append(int(row["index"]))
                    texts.append(text)
    except (OSError, ValueError, KeyError) as e:
        log.warning("[ASR] the sound model's class list %s could not be read: %s", names, e)
        return None
    _sound_classes.update(columns=columns, texts=texts, path=path)
    log.info("[ASR] sound model %s: %d sound(s) are tagged", path, len(columns))
    return path, columns, texts


def _asr_sound_cues(model, audio, sampling_rate, music_flags):
    """Sound-tag cues ([dog barking] and the like) for a decoded chunk: a tag where the sound model is at least CAPTION_SOUND_MIN_SCORE sure of one sound for CAPTION_SOUND_MIN_FRAMES moments in a row, never in a second already marked as music. Empty when the model has no sound model or its files are missing."""
    files = _sound_model_files() if getattr(model, "sounds", None) is not None else None
    if files is None or len(audio) < int(SOUND_FRAME_SEC * sampling_rate):
        return []
    path, columns, texts = files
    try:
        scores = model.sounds(audio, path, columns)
    except Exception as e:
        log.info("[ASR] sound tags skipped: %s", e)
        return []
    music = {i for i, f in enumerate(music_flags or ()) if isinstance(f, dict) and f.get("music")}
    best, peaks = [], []
    for i, row in enumerate(scores):
        per_text = {}
        for j, score in enumerate(row):
            per_text[texts[j]] = max(per_text.get(texts[j], 0.0), float(score))
        text, score = max(per_text.items(), key=lambda kv: kv[1]) if per_text else (None, 0.0)
        mid = int(i * SOUND_HOP_SEC + SOUND_FRAME_SEC / 2.0)
        best.append(text if score >= _CAPTION_SOUND_MIN_SCORE and mid not in music else None)
        peaks.append(score)
    cues, i = [], 0
    while i < len(best):
        j = i
        while j + 1 < len(best) and best[j + 1] == best[i]:
            j += 1
        if best[i] is not None and j - i + 1 >= _CAPTION_SOUND_MIN_FRAMES:
            cue = _foreign_clip_cue(i * SOUND_HOP_SEC, min(len(audio) / float(sampling_rate), j * SOUND_HOP_SEC + SOUND_FRAME_SEC), best[i])
            cue.sound = True
            cues.append(cue)
            # WARNING: every tag is logged with how sure the model was, so CAPTION_SOUND_MIN_SCORE and CAPTION_SOUND_MIN_FRAMES can be set from real shows.
            log.info("[ASR SOUND] %s at %.1f-%.1fs into the chunk (%d moments, best %.2f)", best[i], cue.start, cue.end, j - i + 1, max(peaks[i:j + 1]))
        i = j + 1
    return cues


def _foreign_clip_cue(start, end, text):
    """One cue covering a clip of speech that is not English, with no word confidences (so it is never turned into [inaudible] or learned from)."""
    return types.SimpleNamespace(start=start, end=end, text=text, no_speech_prob=None, avg_logprob=None,
                                 word_prob=None, recovered=False, runaway=None, word_list=None, word_times=None)


_caption_title_memo = {}


def caption_words_rule(audience):
    """caption_words.word_rule for an audience: 'rehear' or 'keep'."""
    import caption_words
    return caption_words.word_rule(audience)


def _cleaned_cue_rows(cues, file_path):
    """[start, end, text] rows with the words the file's title never says left out (caption_words.clean for its audience, caption_title_hints);
    a row left with no words is not shown. Saved captions made before a title's audience was known follow the same rule when they are shown."""
    import caption_words
    audience = caption_title_hints(file_path)[0] if cues else "unknown"
    if not cues or caption_words.word_rule(audience) == "keep":
        return cues
    out = []
    for c in cues:
        if len(c) >= 3 and caption_words.blocked_in(c[2], audience):
            text = caption_words.clean(c[2], audience)
            if not text:
                continue
            c = list(c[:2]) + [text] + list(c[3:])
        out.append(c)
    return out


def _cleaned_saved(data, file_path):
    """A saved caption copy (saved_captions.read) with its cues cleaned as _cleaned_cue_rows does; None stays None."""
    if data and data.get("cues"):
        data["cues"] = _cleaned_cue_rows(data["cues"], file_path)
    return data


def caption_title_hints(file_path):
    """(audience, cast names) for a file from the HUB, where the Media Organizer keeps them ahead of time (hub_title_facts); ("unknown", [])
    when the file was never linked to a show or movie. Read from the HUB only, never looked up, and kept CAPTION_TITLE_FACTS_KEEP_S."""
    # WARNING: owner 2026-12-18 ("make sure the video has this info already and is added to the HUB info ... so that it can be grabbed from the prep location vs finding it").
    norm = os.path.normpath(os.path.abspath(str(file_path))).lower()
    held = _caption_title_memo.get(norm)
    if held is not None and time.monotonic() - held[0] < _CAPTION_TITLE_FACTS_KEEP_S:
        return held[1]
    answer = ("unknown", [])
    try:
        import media_library
        facts = media_library.shared_probe_library().library.title_facts_for_path(norm)
        if facts:
            answer = (facts.get("audience") or "unknown", list(facts.get("names") or [])[:max(0, int(_CAPTION_CAST_NAMES_MAX))])
    except Exception as _swallowed_error:
        _log_swallowed("caption_title_hints: the HUB's title facts", _swallowed_error)
    if len(_caption_title_memo) > 256:
        _caption_title_memo.clear()
    _caption_title_memo[norm] = (time.monotonic(), answer)
    return answer


def _asr_hint_names(cast, learned):
    """The names handed to the caption model: the cast's first, then the ones learned from the file's own speech that the cast lacks."""
    seen = {str(n).lower() for n in cast}
    return list(cast) + [n for n in learned if str(n).lower() not in seen]


_blocked_token_memo = {}


def _asr_blocked_token_ids(audience="family"):
    """The caption model's token numbers for the words a title of this audience never says (caption_words.words_for) spelled as one token,
    read from the loaded model's tokenizer.json; [] when it cannot be read (the words still heard are then left out)."""
    size = _whisper_model_size[0] or _ASR_MODEL_SIZE
    memo_key = (size, caption_words_rule(audience), audience == "family")
    if memo_key in _blocked_token_memo:
        return _blocked_token_memo[memo_key]
    ids = []
    try:
        import glob
        import caption_words
        from tokenizers import Tokenizer
        # WARNING: owner 2026-12-22: each model's own word list (turbo's folder is mobiuslabsgmbh's, not Systran's), so Max blocks the same words.
        found = glob.glob(os.path.join(resolve_whisper_model_dir(), _whisper_repo_folder(size), "snapshots", "*", "tokenizer.json"))
        if found:
            tok = Tokenizer.from_file(found[0])
            for spelling in caption_words.token_spellings(audience):
                one = tok.encode(spelling, add_special_tokens=False).ids
                if len(one) == 1 and one[0] not in ids:
                    ids.append(one[0])
    except Exception as _swallowed_error:
        _log_swallowed("_asr_blocked_token_ids: reading the tokenizer", _swallowed_error)
    _blocked_token_memo[memo_key] = ids
    return ids


def _asr_blocked_words(model, clip, clip_start_sec, language, cues, audience, initial_prompt=None):
    """owner 2026-12-18 ("in a kids movie it said the word pussy. thats not ok") and 2026-12-28 ("if its PG it should know its PG and correct
    itself ... in pg 13 same way but ... shit, damn, god damn ... written as heard"): a cue holding a word its title never says
    (caption_words.words_for) is heard once more with those words blocked, so the model picks the word really said; one still heard is left
    out (caption_words.clean), and a cue left with no words is not kept. An adult title keeps every word. Returns (cues, how many were heard
    again, how many had a word left out)."""
    import caption_words
    rule = caption_words.word_rule(audience)
    if rule == "keep" or not any(caption_words.blocked_in(c.text, audience) for c in cues):
        return cues, 0, 0
    rate = 16000
    ids = _asr_blocked_token_ids(audience)
    out, reheard, left_out = [], 0, 0
    for cue in cues:
        if not caption_words.blocked_in(cue.text, audience):
            out.append(cue)
            continue
        heard = []
        if ids:
            a = max(0, int((float(cue.start) - clip_start_sec - _ASR_INAUDIBLE_CONTEXT_SEC) * rate))
            b = min(clip.size, int((float(cue.end) - clip_start_sec + _ASR_INAUDIBLE_CONTEXT_SEC) * rate))
            piece_start = clip_start_sec + a / float(rate)
            for seg in _asr_read(model, clip[a:b], language, _ASR_BEAM_SIZE, initial_prompt, logprob_fallback=False, suppress_tokens=ids):
                for c in _asr_split_segment(seg, piece_start):
                    mid = (float(c.start) + float(c.end)) / 2.0
                    if (c.text or "").strip() and not getattr(c, "runaway", None) and float(cue.start) - 0.3 <= mid <= float(cue.end) + 0.3:
                        heard.append(c)
        if heard:
            reheard += 1
            log.info("[CAPTION WORDS] heard again with those words blocked: %r -> %r", cue.text[:120], " ".join(c.text.strip() for c in heard)[:120])
        for c in (heard or [cue]):
            if caption_words.blocked_in(c.text, audience):
                c.text = caption_words.clean(c.text, audience)
                if getattr(c, "word_list", None):
                    c.word_list = [(caption_words.clean(w, audience), p) for w, p in c.word_list]
                    c.word_list = [(w, p) for w, p in c.word_list if w]
                left_out += 1
                if not c.text:
                    continue
            out.append(c)
    return out, reheard, left_out


def _asr_read(model, audio, language, beam_size, initial_prompt=None, temperature=None, logprob_fallback=True, suppress_tokens=None):
    """One read of a piece of sound by the caption model, the same way for every read: no speech finder inside, no carried text, word times on, and the library's own silence gate off (_asr_filter_cues decides what is speech). temperature None tries ASR_TEMPERATURES in turn when the text repeats itself (over ASR_COMPRESSION_RATIO_MAX) or, with logprob_fallback, when its average log chance is under ASR_FALLBACK_LOGPROB (the standard Whisper retry); a number reads once at that temperature. Returns the model's segments."""
    # WARNING: owner 2026-12-04, send_logs29: with the retry switched off a repetition loop ("oh, oh, oh, ...") came back as the clip's only text and was thrown away with the speech under it, 135 times; the retry reads the clip again a little more freely instead.
    if temperature is None:
        kw = {"temperature": list(_ASR_TEMPERATURES), "compression_ratio_threshold": _ASR_COMPRESSION_RATIO_MAX,
              "log_prob_threshold": _ASR_FALLBACK_LOGPROB if logprob_fallback else None}
    else:
        kw = {"temperature": float(temperature), "compression_ratio_threshold": None, "log_prob_threshold": None}
    if suppress_tokens:
        # WARNING: -1 keeps the library's own suppressed symbols beside the blocked words (_asr_blocked_words).
        kw["suppress_tokens"] = [-1] + list(suppress_tokens)
    segments, _info = model.transcribe(
        audio, language=language, beam_size=beam_size, vad_filter=False, condition_on_previous_text=False,
        initial_prompt=initial_prompt, word_timestamps=True, no_speech_threshold=None, **kw)
    return segments


def _asr_snap_to_speech(cues, speech):
    """Moves each cue's start and end out of silence onto the speech the speech finder heard (speech: [(start, end)] in the same seconds as the cues): a start in a pause moves to where the next speech begins, an end in a pause to where the speech before it ends, never past the cue's other end; its word times move with its start."""
    # WARNING: owner 2026-12-04 ("put in text in quiet moments to add to text coming up"): the model's word times often start in the pause before the words, so a caption showed in the quiet; stable-ts calls this silence suppression.
    for c in cues:
        s0, e0 = float(c.start), float(c.end)
        if not any(a <= s0 < b for a, b in speech):
            nxt = min((a for a, _b in speech if a > s0), default=None)
            if nxt is not None and nxt < e0:
                c.start = nxt
        if not any(a < e0 <= b for a, b in speech):
            prev = max((b for _a, b in speech if b < e0), default=None)
            if prev is not None and prev > float(c.start):
                c.end = prev
        times = getattr(c, "word_times", None)
        if times and float(c.start) > s0:
            c.word_times = [max(float(c.start), t) for t in times]
    return cues


def _asr_speech_after(raw_spans, start_sample, end_sample):
    """Seconds of detected speech (raw_spans, in samples at 16 kHz) between two sample positions."""
    return sum(max(0, min(sp["end"], end_sample) - max(sp["start"], start_sample)) for sp in raw_spans) / 16000.0


def _asr_read_wav(wav_path):
    """The sound of a chunk file as the caption model takes it (16 kHz, one channel, -1 to 1), read straight from the file; None when it is not such a plain WAV, so the library's own reader is used."""
    # WARNING: owner send_logs109 2026-12-29: faster-whisper's decode_audio runs a whole garbage collection after every read, which holds every thread, the screen too: the picture stopped about 240 ms at each caption chunk, twice a minute. The app writes its chunks in this format itself, so nothing has to be converted.
    import wave
    try:
        with wave.open(wav_path, "rb") as fh:
            if (fh.getnchannels(), fh.getsampwidth(), fh.getframerate(), fh.getcomptype()) != (1, 2, 16000, "NONE"):
                return None
            data = fh.readframes(fh.getnframes())
    except (OSError, EOFError, wave.Error, TypeError):
        # WARNING: the normal end for a file that is not a plain WAV or was cut short: the library's reader decides.
        return None
    import numpy as _np
    return _np.frombuffer(data[:len(data) // 2 * 2], dtype="<i2").astype(_np.float32) / 32768.0


def _asr_transcribe_chunk(model, wav_path, language, beam_size, initial_prompt=None,
                          temperature=None, should_stop=None, own_len=None, recover_budget_sec=0.0, on_clip=None,
                          language_check=None, sound_tags=None, thin_recheck=None, logprob_fallback=True, audience=None):
    """Transcribe one extracted chunk WAV; when `own_len` and a positive `recover_budget_sec` are given, re-read missed speech afterwards; on_clip(cues) is called with each speech clip's cues the moment that clip is read, so a caller can show them before the whole chunk is done. language_check ("off", "unsure", "every"; default this PC's mode, caption_language_check) says when the language model checks a clip for speech that is not English; sound_tags (default this PC's mode, caption_sound_tags) adds sound tags between the speech; thin_recheck (default this PC's mode, caption_thin_recheck) reads a thin clip a second time and keeps its words only when both reads agree."""
    check = language_check or caption_language_check()
    recheck = caption_thin_recheck() if thin_recheck is None else bool(thin_recheck)
    # WARNING: the language model is started only beside a real caption model process (the program's or the server scan's), never for a stand-in model.
    if check != "off" and isinstance(model, _RemoteWhisperModel):
        start_language_model(check)

    try:
        from faster_whisper.audio import decode_audio
    except ImportError as _decode_import_error:
        log.warning("[ASR] faster-whisper's audio reader could not be loaded, so this chunk gets no captions: %s", _decode_import_error)
        out = _SegList()
        out.language_check = "off"
        return out

    audio = _asr_read_wav(wav_path)
    if audio is None:
        audio = decode_audio(wav_path)
    sampling_rate = 16000
    raw_spans = model.speech_spans(audio, _ASR_VAD_THRESHOLD, _ASR_VAD_PARAMETERS["min_silence_duration_ms"], _ASR_VAD_MIN_SPEECH_MS)
    out = _SegList()
    # WARNING: the check this chunk really had, which grades its saved stretch (saved_captions.GRADES): "off" when the language model was not ready as the chunk began.
    out.language_check = check if check == "off" or _language_model_now() is not None else "off"
    # WARNING: owner 2026-12-22: a chunk the Max model itself read is graded "max" (saved_captions.GRADES), above every other; Max picked but another model reading (its own failed to load) keeps the language check's grade.
    if getattr(model, "size_name", None) and getattr(model, "size_name", None) == caption_max_model():
        out.language_check = "max"
    out.vad_islands = len(raw_spans)
    _speech_secs = [(sp["start"] / float(sampling_rate), sp["end"] / float(sampling_rate)) for sp in raw_spans]
    out.vad_speech_sec = sum((sp["end"] - sp["start"]) for sp in raw_spans) / sampling_rate
    _merged_spans = _asr_whole_spans(raw_spans, sampling_rate, len(audio)) if caption_whole_windows() else _asr_merge_spans(raw_spans, sampling_rate)
    out.audio_secs = len(audio) / float(sampling_rate)
    out.music_secs = _asr_music_seconds(audio, sampling_rate)
    # WARNING: the sound model reads the chunk once, inside the same caption turn as the speech (so it is paced and throttled with it); _asr_filter_cues keeps a tag only where no kept speech caption is.
    if (caption_sound_tags() if sound_tags is None else sound_tags):
        out.extend(_asr_sound_cues(model, audio, sampling_rate, out.music_secs))
    # WARNING: owner 2026-12-18: a clip of a title whose swear and sexual words are heard again (caption_words.word_rule) is held until it is read, as an "unsure" one is, so no such word shows before it is checked.
    _words_checked = audience is not None and caption_words_rule(audience) != "keep"
    for span in _merged_spans:
        if _asked_to_stop(should_stop):
            break
        clip = audio[span["start"]:span["end"]]
        if clip.size == 0:
            continue
        span_start_sec = span["start"] / sampling_rate
        _clip_end_sec = span["end"] / sampling_rate
        # WARNING: with "every" (Performance, and the server's scan) the language is checked before the caption model reads the clip, so a clip that is not English costs only the small language check and never gets made-up English words.
        _foreign = _foreign_speech_text(clip, check, None) if check == "every" else None
        if _foreign:
            _foreign_cues = [_foreign_clip_cue(span_start_sec, _clip_end_sec, _foreign)]
            out.extend(_foreign_cues)
            if on_clip is not None:
                try:
                    on_clip(_foreign_cues)
                except Exception as _swallowed_error:
                    _log_swallowed("_asr_transcribe_chunk: on_clip(_foreign_cues)", _swallowed_error)
            continue
        # WARNING: with "unsure" (Standard) a clip's cues are held until the clip is read, because the language check needs the caption model's confidence first; a clip that turns out not to be English is then shown as one language mark instead of its guessed words. With the thin-stretch second read on, every clip is held, because a thin clip is known only once it is read.
        _hold_clip = check == "unsure" or recheck or _words_checked
        _clip_cues = []
        t_clip = time.monotonic()
        # WARNING: the library's own silence gate (no_speech_threshold) is switched off in _asr_read because it throws away a whole clip of detected speech when the opening is unsure; _asr_filter_cues decides what to drop.
        _n_raw = 0
        _n_words = 0
        _thin_text = ""
        _read_from = 0
        for _read_round in range(1 + max(0, int(_ASR_CONTINUE_MAX_TIMES))):
            _piece_offset = span_start_sec + _read_from / float(sampling_rate)
            _before = len(_clip_cues)
            _prev_end = max((float(c.end) for c in _clip_cues), default=None)
            for seg in _asr_read(model, clip[_read_from:], language, beam_size, initial_prompt, temperature, logprob_fallback):
                if _asked_to_stop(should_stop):
                    break
                _seg_cues = _asr_snap_to_speech(_asr_split_segment(_asr_unsmear_words(seg, _piece_offset, _speech_secs), _piece_offset), _speech_secs)
                if _prev_end is not None:
                    # WARNING: a read on starts a moment before the last word read, so a cue it hears again there (starting before that word ended, or only that cue's words again just after it) is left out.
                    _last_words = set(_asr_words(_clip_cues[-1].text)) if _clip_cues else set()
                    _seg_cues = [c for c in _seg_cues if float(c.start) >= _prev_end - 0.1
                                 and not (float(c.start) < _prev_end + 0.5 and set(_asr_words(c.text)) <= _last_words)]
                    if not _seg_cues:
                        continue
                _n_raw += 1
                _n_words += sum(len((c.text or "").split()) for c in _seg_cues)
                _thin_text = (_thin_text + " " + " ".join((c.text or "").strip() for c in _seg_cues)).strip()
                out.said_sec += sum(max(0.0, float(c.end) - float(c.start)) for c in _seg_cues)
                _clip_cues.extend(_seg_cues)
                if _hold_clip:
                    continue
                out.extend(_seg_cues)
                if on_clip is not None and _seg_cues:
                    try:
                        on_clip(_seg_cues)
                    except Exception as _swallowed_error:
                        _log_swallowed("_asr_transcribe_chunk: on_clip(_seg_cues)", _swallowed_error)
            if _asked_to_stop(should_stop) or len(_clip_cues) == _before or _read_round >= _ASR_CONTINUE_MAX_TIMES:
                break
            # WARNING: owner 2026-12-04, send_logs29 ("why it misses for sections of text at a time"): the model often writes a line or two of a clip and stops, and the speech after it was lost (331 times, 929 s); like Whisper's own reading on to the next window, the rest of the clip is read again from the last word while the speech finder still hears ASR_CONTINUE_MIN_SPEECH_SEC of speech after it.
            _last_end = max(float(c.end) for c in _clip_cues)
            _last_sample = int((_last_end - span_start_sec) * sampling_rate)
            _left = _asr_speech_after(raw_spans, span["start"] + _last_sample + int(0.3 * sampling_rate), span["end"])
            if _left < _ASR_CONTINUE_MIN_SPEECH_SEC:
                break
            _next_from = max(_read_from + int(0.5 * sampling_rate), _last_sample - int(0.2 * sampling_rate))
            if _next_from >= clip.size - int(0.5 * sampling_rate):
                break
            log.info("[ASR CONTINUE] the model stopped %.1fs into a %.1fs clip (%.1fs into the chunk) with %.1fs of speech left; reading on from there",
                     _last_end - span_start_sec, clip.size / float(sampling_rate), span_start_sec, _left)
            out.continued += 1
            _read_from = _next_from
        if _hold_clip and not _asked_to_stop(should_stop):
            _foreign = _foreign_speech_text(clip, check, _clip_cues) if check == "unsure" else None
            if _foreign:
                log.info("[ASR] %.1fs of speech starting %.1fs into the chunk is %s; %d guessed cue(s) left out",
                         _clip_end_sec - span_start_sec, span_start_sec, _foreign, len(_clip_cues))
                _clip_cues = [_foreign_clip_cue(span_start_sec, _clip_end_sec, _foreign)]
            elif recheck and _n_raw and _clip_cues and _asr_is_thin(clip.size / float(sampling_rate), _n_words):
                # WARNING: owner 2026-11-24 (option A): a stretch of detected speech that came back as only a word or two is most often noise or music the model put words to ('Oh, fuck.' over a commercial's sound).
                # WARNING: owner 2026-11-29: "since the rescan is a better model ... we use the better models text. only hide it if the second model is not confident enough"; the second read's confident words replace the first read's, and the stretch is left out only when the second read is sure of none.
                try:
                    _second_cues, _second = _asr_thin_second_read(model, clip, span_start_sec, language)
                except Exception as _thin_error:
                    log.warning("[ASR THIN] the second read of %.1fs of speech starting %.1fs into the chunk failed, its words are left out: %s",
                                clip.size / float(sampling_rate), span_start_sec, _thin_error)
                    _second_cues, _second = [], ""
                else:
                    log.info("[ASR THIN] %.1fs of speech starting %.1fs into the chunk: first read %r, second read %r -> %s",
                             clip.size / float(sampling_rate), span_start_sec, _thin_text[:120], _second[:120],
                             "the second read's words are used" if _second_cues else "left out, the second read is not sure of any words")
                _clip_cues = _second_cues
            if _clip_cues and any(_asr_cue_is_inaudible(getattr(c, "word_list", None)) for c in _clip_cues) and not _asked_to_stop(should_stop):
                try:
                    _clip_cues, _tried, _fixed = _asr_inaudible_second_read(model, clip, span_start_sec, language, _clip_cues, initial_prompt)
                    log.info("[ASR INAUDIBLE] %d unsure caption(s) %.1fs into the chunk read again at beam %d: %d now have their words, %d stay [inaudible]",
                             _tried, span_start_sec, _ASR_BEAM_SIZE, _fixed, _tried - _fixed)
                except Exception as _inaudible_error:
                    log.warning("[ASR INAUDIBLE] the second read %.1fs into the chunk failed, the captions stay as they were: %s", span_start_sec, _inaudible_error)
            if _clip_cues and audience is not None and not _asked_to_stop(should_stop):
                try:
                    _clip_cues, _reheard, _left_out = _asr_blocked_words(model, clip, span_start_sec, language, _clip_cues, audience, initial_prompt)
                    if _reheard or _left_out:
                        log.info("[CAPTION WORDS] %s title, %.1fs into the chunk: %d line(s) heard again, %d line(s) with a word left out", audience, span_start_sec, _reheard, _left_out)
                except Exception as _words_error:
                    log.warning("[CAPTION WORDS] the words %.1fs into the chunk the title never says could not be heard again; they are left out: %s", span_start_sec, _words_error)
                    import caption_words
                    for _c in _clip_cues:
                        _c.text = caption_words.clean(_c.text, audience)
                    _clip_cues = [_c for _c in _clip_cues if _c.text]
            out.extend(_clip_cues)
            if on_clip is not None and _clip_cues:
                try:
                    on_clip(_clip_cues)
                except Exception as _swallowed_error:
                    _log_swallowed("_asr_transcribe_chunk: on_clip(_clip_cues)", _swallowed_error)
        t_clip = time.monotonic() - t_clip
        _clip_sec = clip.size / float(sampling_rate)
        if _n_raw and _clip_sec >= _ASR_THIN_MIN_SEC and _n_words < _ASR_THIN_WORDS_PER_SEC * _clip_sec and not _asked_to_stop(should_stop):
            log.info("[ASR THIN] %.1fs of speech starting %.1fs into the chunk came back as only %d word(s): %r",
                     _clip_sec, span_start_sec, _n_words, _thin_text[:120])
        if _n_raw == 0 and not _asked_to_stop(should_stop):
            log.warning("[ASR] speech was detected in %.1fs of audio starting %.1fs into the chunk, "
                        "but Whisper returned nothing for it", clip.size / float(sampling_rate), span_start_sec)
        if t_clip > 8.0:
            # WARNING: owner 2026-11-15: 290 lines in one log on the CRT PC; written at most once a minute with how many came between.
            _asr_slow_state["count"] += 1
            if time.monotonic() - _asr_slow_state["at"] >= 60.0:
                log.warning("[ASR SLOW] %.1fs of speech took %.1fs to transcribe (beam=%s)%s",
                            clip.size / float(sampling_rate), t_clip, beam_size,
                            "" if _asr_slow_state["count"] <= 1 else "; %d slow chunks since the last line" % _asr_slow_state["count"])
                _asr_slow_state["at"] = time.monotonic()
                _asr_slow_state["count"] = 0
    if (_ASR_RECOVER_ENABLED and own_len is not None and recover_budget_sec > 0.0 and not _asked_to_stop(should_stop)):
        _asr_recover_gaps(model, audio, sampling_rate, raw_spans, out, float(own_len), language,
                          initial_prompt, float(recover_budget_sec), should_stop)
    _asr_finalize_cue_timing(out)
    out.sync_stats = _asr_sync_stats(out, raw_spans, sampling_rate)
    return out


_ASR_NAME_TOKEN_RE = re.compile(r"^[^A-Za-z]*([A-Za-z][A-Za-z\-]*)(?:['\u2019]s)?[^A-Za-z]*$")


def _asr_name_hits(word_list):
    """Capitalised words in one cue heard at high confidence: {word: True if heard in the middle of a sentence}."""
    hits = {}
    at_start = True
    for raw, prob in word_list:
        tok = (raw or "").strip()
        starts_sentence = at_start
        at_start = tok.rstrip("\"'\u201d\u2019)").endswith(_ASR_SENTENCE_END)
        m = _ASR_NAME_TOKEN_RE.match(tok)
        if not m or prob is None or prob < _ASR_NAME_MIN_WORD_PROB:
            continue
        name = m.group(1)
        if len(name) < _ASR_NAME_MIN_LEN or not name[0].isupper() or not any(ch.islower() for ch in name[1:]):
            continue
        hits[name] = hits.get(name, False) or not starts_sentence
    return hits


def _asr_learn_names(stats, word_lists):
    """Counts, per capitalised word, the cues it was heard clearly in and how many had it mid-sentence."""
    for wl in word_lists:
        if not wl:
            continue
        for name, mid in _asr_name_hits(wl).items():
            e = stats.setdefault(name, {"cues": 0, "mid": 0, "order": len(stats)})
            e["cues"] += 1
            if mid:
                e["mid"] += 1


def _asr_learned_names(stats):
    """Names worth hinting: heard clearly in several cues and capitalised mid-sentence at least once, most-heard first."""
    ok = [(n, e) for n, e in stats.items() if e["cues"] >= _ASR_NAME_MIN_CUES and e["mid"] >= 1]
    ok.sort(key=lambda ne: (-ne[1]["cues"], ne[1]["order"]))
    names = []
    for n, _ in ok:
        # WARNING: a near-identical spelling of a name already chosen (Bongo next to Pongo) is the same misheard word, not a second name.
        if any(difflib.SequenceMatcher(None, n.lower(), k.lower()).ratio() >= _ASR_NAME_SIMILAR_MIN for k in names):
            continue
        names.append(n)
        if len(names) >= _ASR_NAME_MAX_LEARNED:
            break
    return names


def _asr_prompt_with_names(base, names):
    if not names:
        return base
    return ((base + " ") if base else "") + ", ".join(names) + "."


def _asr_music_seconds(audio, sampling_rate=16000):
    """Per-second music flags for decoded audio: loud, with spectral peaks that hold their place and a steady loudness."""
    n_fft, hop, per_peak = 512, 256, 6
    flags = []
    try:
        win = np.hanning(n_fft).astype(np.float32)
        lag = 4
        for sec in range(int(len(audio) // sampling_rate)):
            seg = np.asarray(audio[sec * sampling_rate:(sec + 1) * sampling_rate], dtype=np.float32)
            rms = float(np.sqrt(np.mean(seg * seg)) + 1e-9)
            db = 20.0 * math.log10(rms)
            n_frames = (len(seg) - n_fft) // hop + 1
            if db < _ASR_MUSIC_MIN_RMS_DB or n_frames <= lag + 1:
                flags.append({"db": db, "persist": 0.0, "cv": 0.0, "music": False})
                continue
            idx = np.arange(n_fft)[None, :] + hop * np.arange(n_frames)[:, None]
            frames = seg[idx] * win
            mag = np.abs(np.fft.rfft(frames, axis=1))[:, 6:129]
            energy = np.sqrt(np.mean(frames * frames, axis=1))
            cv = float(np.std(energy) / (np.mean(energy) + 1e-9))
            peaks = np.zeros(mag.shape, dtype=bool)
            inner = (mag[:, 1:-1] > mag[:, :-2]) & (mag[:, 1:-1] >= mag[:, 2:])
            order = np.argsort(-np.where(inner, mag[:, 1:-1], 0.0), axis=1)[:, :per_peak]
            rows = np.arange(n_frames)[:, None]
            keep = inner[rows, order] & (mag[:, 1:-1][rows, order] > 0.1 * mag.max(axis=1, keepdims=True))
            peaks[:, 1:-1][rows, order] = keep
            wide = peaks.copy()
            wide[:, 1:] |= peaks[:, :-1]
            wide[:, :-1] |= peaks[:, 1:]
            held = (peaks[:-lag] & wide[lag:]).sum()
            total = peaks[:-lag].sum()
            persist = float(held) / float(total) if total else 0.0
            flags.append({"db": db, "persist": persist, "cv": cv,
                          "music": persist >= _ASR_MUSIC_PEAK_PERSIST_MIN and cv <= _ASR_MUSIC_ENVELOPE_CV_MAX})
    except Exception as e:
        log.warning("[ASR] music analysis failed: %s", e)
        return []
    return flags


def _asr_music_runs(flags, own_len):
    """(start, end) second ranges inside own_len where music-flagged seconds run for _ASR_MUSIC_MIN_SEC or more, bridging short gaps."""
    runs, start, last = [], None, None
    limit = int(own_len)
    for i, f in enumerate(flags[:limit]):
        if f["music"]:
            if start is None:
                start = i
            elif i - last - 1 > _ASR_MUSIC_BRIDGE_SEC:
                runs.append((start, last + 1))
                start = i
            last = i
    if start is not None:
        runs.append((start, last + 1))
    return [(a, b) for a, b in runs if b - a >= _ASR_MUSIC_MIN_SEC]


def _asr_music_fraction(flags, a, b):
    """Share of the seconds between a and b (chunk-relative) that are music-flagged."""
    lo, hi = int(max(0.0, a)), int(math.ceil(max(a, b)))
    window = flags[lo:hi]
    if not window:
        return 0.0
    return sum(1 for f in window if f["music"]) / float(len(window))


def _asr_music_cues(flags, chunk_start, own_len, existing):
    """[start, end, text] music-sign cues for music stretches no existing cue covers, split into short pieces."""
    cues = []
    intervals = [(float(c[0]), float(c[1])) for c in existing]
    for a, b in _asr_music_runs(flags, own_len):
        for ua, ub in _asr_uncovered_ranges(chunk_start + a, chunk_start + b, intervals):
            if ub - ua < _ASR_MUSIC_MIN_SEC:
                continue
            t = ua
            while t < ub - 1e-6:
                piece_end = min(ub, t + _ASR_MUSIC_PIECE_SEC)
                if ub - piece_end <= 1.0:
                    piece_end = ub
                cues.append([t, piece_end, _ASR_MUSIC_CAPTION_TEXT])
                t = piece_end
    return cues


class _CueList(list):
    """Kept [start, end, text] cues plus `carry`: valid cues that start inside the next chunk's range, and `dropped`: (start, end, reason, text) of every cue thrown away as not speech or as a hallucination."""

    def __init__(self, *args):
        super().__init__(*args)
        self.cut_at = None
        self.carry = []
        self.words = []
        self.dropped = []


def _asr_carry_is_covered(cue, new_cues):
    """True when the chunk after a boundary already produced this cue (same time, or the same words just beside it, punctuation and case left aside)."""
    # WARNING: owner 2026-12-24 ("all over the / world. / world, they found different"): the carried "world." was not found in "world, they found" by its text (the full stop), so it was added as a line of its own; the words are compared.
    cs, ce, ct = cue
    span = max(0.001, ce - cs)
    a = (ct or "").strip().lower()
    a_words = _asr_words(a)
    for ns, ne, nt in new_cues:
        if min(ce, ne) - max(cs, ns) >= _ASR_CARRY_COVER_FRAC * span:
            return True
        b = (nt or "").strip().lower()
        if not (a and b and ns <= ce + _ASR_CARRY_NEAR_SEC and ne >= cs - _ASR_CARRY_NEAR_SEC):
            continue
        b_words = _asr_words(b)
        if (_asr_words_inside(a_words, b_words) or _asr_words_inside(b_words, a_words)
                or difflib.SequenceMatcher(None, a, b).ratio() >= _ASR_DUP_TEXT_SIMILARITY_MIN):
            return True
    return False


def _asr_words_inside(part, whole):
    """True when the words of part appear one after another in whole (both lists from _asr_words; an empty part never does)."""
    n = len(part)
    return bool(n) and any(whole[i:i + n] == part for i in range(len(whole) - n + 1))


def _asr_word_agreement(first_text, second_text):
    """The share of the first read's words that the second read has too (each word counted as often as it is said), 0.0 when the first has none."""
    first = _asr_words(first_text)
    if not first:
        return 0.0
    pool = {}
    for w in _asr_words(second_text):
        pool[w] = pool.get(w, 0) + 1
    hits = 0
    for w in first:
        if pool.get(w, 0) > 0:
            pool[w] -= 1
            hits += 1
    return hits / float(len(first))


def _asr_inaudible_second_read(model, clip, clip_start_sec, language, cues, initial_prompt=None):
    """Reads the sound of every cue that would show as [inaudible] once more, at the full beam (ASR_BEAM_SIZE) with ASR_INAUDIBLE_CONTEXT_SEC of sound on each side. When the two reads agree (ASR_AGREE_MIN_SHARE of the words), the words are shown; when they do not and the second read is sure of its words, those are used; otherwise the cue stays [inaudible]. Returns (cues, how many were read again, how many now show words)."""
    # WARNING: owner 2026-11-25: "inaudible for stuff thats pretty clear"; owner 2026-12-04: "way to much (inaudible) for stuff i can hear clearly that is whispered, said quieter or repeated in the background": the model's word confidence runs low on quiet words it gets right, and a word read alone with no sound around it is harder to hear, so two reads agreeing is what decides.
    rate = 16000
    out, tried, fixed = [], 0, 0
    for cue in cues:
        if not _asr_cue_is_inaudible(getattr(cue, "word_list", None)):
            out.append(cue)
            continue
        a = max(0, int((float(cue.start) - clip_start_sec - _ASR_INAUDIBLE_CONTEXT_SEC) * rate))
        b = min(clip.size, int((float(cue.end) - clip_start_sec + _ASR_INAUDIBLE_CONTEXT_SEC) * rate))
        piece = clip[a:b]
        if piece.size < int(0.3 * rate):
            out.append(cue)
            continue
        tried += 1
        piece_start = clip_start_sec + a / float(rate)
        heard = []
        for seg in _asr_read(model, piece, language, _ASR_BEAM_SIZE, initial_prompt, logprob_fallback=False):
            for c in _asr_split_segment(seg, piece_start):
                mid = (float(c.start) + float(c.end)) / 2.0
                if (c.text or "").strip() and not getattr(c, "runaway", None) and float(cue.start) - 0.3 <= mid <= float(cue.end) + 0.3:
                    heard.append(c)
        second_text = " ".join((c.text or "").strip() for c in heard)
        if heard and _asr_word_agreement(cue.text, second_text) >= _ASR_AGREE_MIN_SHARE:
            cue.agreed = True
            out.append(cue)
            fixed += 1
        elif heard and not any(_asr_cue_is_inaudible(getattr(c, "word_list", None)) for c in heard):
            out.extend(heard)
            fixed += 1
        else:
            out.append(cue)
    return out, tried, fixed


def _asr_cue_is_inaudible(word_list):
    """True when at least CAPTION_INAUDIBLE_SHARE of a cue's words are ones the caption model is unsure of (under CAPTION_UNSURE_WORD_PROB), so the cue shows as [inaudible] instead of guessed words; a cue with no word confidences is never inaudible."""
    probs = [p for _w, p in (word_list or []) if p is not None]
    if not probs:
        return False
    return sum(1 for p in probs if p < _CAPTION_UNSURE_WORD_PROB) / float(len(probs)) >= _CAPTION_INAUDIBLE_SHARE


def _asr_window_cut_at(cues, chunk_start, chunk_end):
    """Where a window's captions end: the window's end when no speech runs across it; else the middle of the last pause between two lines (at least ASR_WINDOW_CUT_MIN_GAP_SEC long) before the speech that runs across it, so the next window, which starts there, starts in a pause and hears that speech whole; never earlier than ASR_WINDOW_CUT_MIN_SHARE of the window (then the window's end, and the line is cut at its first word said after it)."""
    # WARNING: owner 2026-12-24 ("it repeats part of the sentence if it ends up two or more lines ... a party at Andrew / Andrew Jackson's house"): speech across the window's end was heard by both windows; the model's word times are tenths of a second off, so the cut is made in a pause, not at a word.
    speech = sorted((chunk_start + float(c.start), chunk_start + float(c.end)) for c in cues
                    if not getattr(c, "sound", False) and (getattr(c, "text", None) or "").strip() and float(c.end) > float(c.start))
    across = [i for i, (s0, e0) in enumerate(speech) if s0 < chunk_end < e0]
    if not across:
        return float(chunk_end)
    floor = chunk_start + (chunk_end - chunk_start) * _ASR_WINDOW_CUT_MIN_SHARE
    for i in range(across[0], 0, -1):
        gap_from = max(e0 for _s0, e0 in speech[:i])
        gap_to = speech[i][0]
        if gap_to <= floor:
            break
        if gap_to - gap_from >= _ASR_WINDOW_CUT_MIN_GAP_SEC:
            return max(floor, (gap_from + gap_to) / 2.0)
    return float(chunk_end)


def _asr_cut_at_window_end(cues, chunk_start, chunk_end):
    """The cues of one window with each cue that starts inside the window but has words said after its end cut in two at the first such word (by the cue's own word times): the words said inside the window stay in it, the rest become a cue that starts at that word, so the window after reads them. A cue with no word times, or none said after the end, stays whole."""
    # WARNING: owner 2026-12-24 ("they seem to end when they are dont talking but show up up to 3 secs before they started talking"): each window reads seconds past its own end, and a cue begun before the end kept the words said after it, so "worried I kept my gun down on my side and I walked down the hallway" came up 3.5 s before "down the hallway" was said, which the next window read again.
    out = []
    for c in cues:
        times = getattr(c, "word_times", None)
        text = (getattr(c, "text", None) or "").strip()
        words = text.split()
        if (getattr(c, "sound", False) or not times or len(times) != len(words)
                or chunk_start + float(c.end) <= chunk_end or chunk_start + float(c.start) >= chunk_end):
            out.append(c)
            continue
        k = next((i for i, t in enumerate(times) if chunk_start + float(t) >= chunk_end), None)
        if k is None:
            out.append(c)
            continue
        word_list = getattr(c, "word_list", None)
        pieces = ((0, k), (k, len(words))) if k > 0 else ((0, len(words)),)
        for a, b in pieces:
            part = copy.copy(c)
            part.text = " ".join(words[a:b])
            part.start = float(c.start) if a == 0 and k > 0 else max(float(c.start), float(times[a]))
            part.end = max(part.start, min(float(c.end), float(times[b]))) if b < len(words) else float(c.end)
            part.word_times = list(times[a:b])
            if word_list is not None and len(word_list) == len(words):
                part.word_list = list(word_list[a:b])
                _probs = [p for _w, p in part.word_list if p is not None]
                part.word_prob = (sum(_probs) / len(_probs)) if _probs else getattr(c, "word_prob", None)
            out.append(part)
    return out


def _asr_filter_cues(cues, chunk_start, chunk_end, at_file_end, prompt=None, music_secs=None, cut_end=True):
    """Turn a chunk's cue-like objects into absolute [start, end, text] cues, dropping out-of-chunk, non-speech and hallucinated ones; the chunk ends at kept.cut_at (_asr_window_cut_at: before a word said across its end), and a cue whose words run past it keeps only the words said inside it (_asr_cut_at_window_end). The next chunk starts at kept.cut_at."""
    kept = _CueList()
    drops = {"next_chunk": 0, "empty": 0, "not_speech": 0, "hallucination": 0}
    vocab = _asr_prompt_vocab(prompt)
    sounds = []
    # WARNING: cut_end False: a stretch read on its own (the improving pass's unsure stretches), with no window after it to read on, keeps its cues whole.
    if cut_end and not at_file_end:
        chunk_end = _asr_window_cut_at(cues, chunk_start, chunk_end)
        cues = _asr_cut_at_window_end(cues, chunk_start, chunk_end)
    kept.cut_at = chunk_end
    for c in cues:
        s_abs = chunk_start + float(c.start)
        e_abs = chunk_start + float(c.end)
        if getattr(c, "sound", False):
            if at_file_end or s_abs < chunk_end:
                sounds.append([s_abs, min(e_abs, chunk_end) if not at_file_end else e_abs, c.text])
            continue
        if not at_file_end and s_abs >= chunk_end:
            drops["next_chunk"] += 1
            _ctext = (c.text or "").strip()
            _cnsp = getattr(c, "no_speech_prob", None)
            _calp = getattr(c, "avg_logprob", None)
            if (_ctext and e_abs > s_abs and not getattr(c, "runaway", None)
                    and not (_cnsp is not None and _calp is not None
                             and _cnsp > _ASR_NO_SPEECH_PROB_MAX and _calp < _ASR_AVG_LOGPROB_MIN)
                    and not _asr_cue_reject_reason(_ctext, getattr(c, "word_prob", None), vocab)):
                kept.carry.append([s_abs, e_abs, _ctext])
            continue
        text = (c.text or "").strip()
        if not text or e_abs <= s_abs:
            drops["empty"] += 1
            continue
        nsp = getattr(c, "no_speech_prob", None)
        alp = getattr(c, "avg_logprob", None)
        if (nsp is not None and alp is not None
                and nsp > _ASR_NO_SPEECH_PROB_MAX and alp < _ASR_AVG_LOGPROB_MIN):
            drops["not_speech"] += 1
            kept.dropped.append((s_abs, e_abs, "not speech: no_speech %.2f, avg_logprob %.2f" % (nsp, alp), text))
            continue
        _why = getattr(c, "runaway", None) or _asr_cue_reject_reason(text, getattr(c, "word_prob", None), vocab)
        if _why:
            drops["hallucination"] += 1
            kept.dropped.append((s_abs, e_abs, "hallucination: %s" % _why, text))
            continue
        _wp = getattr(c, "word_prob", None)
        if (music_secs and _wp is not None and _wp < _ASR_MUSIC_REPLACE_MAX_WORD_PROB
                and _asr_music_fraction(music_secs, s_abs - chunk_start, e_abs - chunk_start) >= _ASR_MUSIC_REPLACE_FRAC):
            text = _ASR_MUSIC_CAPTION_TEXT
            kept.words.append(None)
        elif _asr_cue_is_inaudible(getattr(c, "word_list", None)) and not getattr(c, "agreed", False):
            text = CAPTION_INAUDIBLE_TEXT
            kept.words.append(None)
        else:
            kept.words.append(getattr(c, "word_list", None))
        kept.append([s_abs, e_abs, text])
        _wt = getattr(c, "word_times", None)
        if _wt and text == (c.text or "").strip() and len(_wt) == len(text.split()):
            note_cue_word_starts(s_abs, text, [chunk_start + w for w in _wt])
    speech = [(s, e) for s, e, _t in kept]
    for s, e, t in sounds:
        if e > s and not any(min(e, ke) > max(s, ks) for ks, ke in speech):
            kept.append([s, e, t])
            kept.words.append(None)
    return kept, drops


_live_captions_gate = [None]


_burned_in_check_gate = [None]


def set_burned_in_check_gate(fn):
    """Takes the app's check for the burned-in caption check: fn() is True while it may run (Live Captions or Full Captions Scan runs)."""
    # WARNING: owner 2026-11-29.
    _burned_in_check_gate[0] = fn


def burned_in_check_allowed():
    """True while the burned-in caption check may decode a file's picture (the app's gate); True when no gate was given."""
    _gate = _burned_in_check_gate[0]
    if _gate is None:
        return True
    try:
        return bool(_gate())
    except Exception as _swallowed_error:
        _log_swallowed("burned_in_check_allowed: asking the app", _swallowed_error)
        return True


def set_live_captions_gate(fn):
    """Takes the app's check for the Live Captions background scan: fn() is True while its switch is off or this PC cannot run it."""
    _live_captions_gate[0] = fn


def live_captions_held_reason():
    """Why this PC may not caption live from the audio now, in words, or '' when it may (live_captions_allowed)."""
    if _whisper_model_load_failed:
        return "the caption model could not load on this PC"
    _gate = _live_captions_gate[0]
    if _gate is not None:
        try:
            if _gate():
                return "the Live Captions scan is off or held (Advanced Settings, Scans)"
        except Exception as _gate_error:
            _log_swallowed("live_captions_held_reason: asking whether the Live Captions scan is held", _gate_error)
    if _perf_governor is not None and _perf_governor.live_captions_blocked():
        return "live captioning is locked on this PC (%s)" % _perf_governor.caption_lock_reason()
    return ""


def live_captions_allowed():
    """True when this PC may caption live from the audio: the Live Captions scan is not held, the caption model can load, and neither memory, a crash nor the speed test stopped live captioning."""
    # WARNING: owner 2026-11-24 and 2026-11-28: caption files and saved captions still show when it may not
    if _whisper_model_load_failed:
        return False
    _gate = _live_captions_gate[0]
    if _gate is not None:
        try:
            if _gate():
                return False
        except Exception as _gate_error:
            _log_swallowed("live_captions_allowed: asking whether the Live Captions scan is held", _gate_error)
    return not (_perf_governor is not None and _perf_governor.live_captions_blocked())


# WARNING: the fallback values below must match CAPTION_SPEED_TEST_FILE and CAPTION_SPEED_TEST_REPEATS in performance_governor.py; they are used only when that module fails to import.
_CAPTION_SPEED_TEST_FILE = _perf_governor.CAPTION_SPEED_TEST_FILE if _perf_governor is not None else "caption_speed_test.flac"
_CAPTION_SPEED_TEST_REPEATS = _perf_governor.CAPTION_SPEED_TEST_REPEATS if _perf_governor is not None else 3


def caption_speed_test(should_stop=None):
    """The caption speed test: the live caption model reads CAPTION_SPEED_TEST_FILE (real speech, beside the whisper models) played CAPTION_SPEED_TEST_REPEATS times, the same way live captions read a chunk; returns seconds of speech read per second, or None when it could not run (no clip, no model, ffmpeg failed) or should_stop() turned true while it ran."""
    import subprocess
    import tempfile
    import wave
    sample = os.path.join(resolve_whisper_model_dir(), _CAPTION_SPEED_TEST_FILE)
    if not os.path.isfile(sample):
        log.warning("[CAPTION SPEED] no speech clip at %s; the caption speed test cannot run", sample)
        return None
    ffmpeg = _resolve_ffmpeg_path()
    if not ffmpeg:
        return None
    model = _get_whisper_model()
    if model is None:
        return None
    fd, wav_path = tempfile.mkstemp(prefix="asr_speed_", suffix=".wav")
    os.close(fd)
    try:
        made = _heavy_run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-stream_loop", str(max(0, int(_CAPTION_SPEED_TEST_REPEATS) - 1)),
                               "-i", probe_target(sample), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav_path],
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=_wait_s("WAIT_MEDIA_CAPTION_SPEED_TEST_TIMEOUT", 60))
        if made.returncode != 0:
            log.warning("[CAPTION SPEED] ffmpeg could not prepare the speech clip (exit %s): %s", made.returncode, _helper_said(made))
            return None
        with wave.open(wav_path, "rb") as w:
            speech_sec = w.getnframes() / float(w.getframerate() or 16000)
        with _asr_slot("caption_speed_test"):
            t0 = time.monotonic()
            _asr_transcribe_chunk(model, wav_path, _ASR_LANGUAGE, _ASR_LIVE_BEAM_SIZE, temperature=0.0, should_stop=should_stop, language_check="off", sound_tags=False, thin_recheck=False)
            took = time.monotonic() - t0
        if should_stop is not None and should_stop():
            log.info("[CAPTION SPEED] the caption speed test was stopped before it finished; it runs again next time")
            return None
        rate = speech_sec / max(0.001, took)
        log.info("[CAPTION SPEED] %s: %.1fs of speech read in %.1fs: %.2f seconds of speech per second (live captions need %.2f; Max is expected at %s)",
                 caption_word_model(), speech_sec, took, rate, _perf_governor.CAPTION_SPEED_MIN_RATE if _perf_governor is not None else 0.5,
                 "%.2f" % (rate * _perf_governor.CAPTION_MAX_SPEED_SHARE[caption_word_model()]) if _perf_governor is not None and caption_word_model() in _perf_governor.CAPTION_MAX_SPEED_SHARE else "nothing (no share for this model)")
        return rate
    except Exception as e:
        log.warning("[CAPTION SPEED] the caption speed test failed: %s", e)
        return None
    finally:
        try:
            os.remove(wav_path)
        except OSError as _swallowed_error:
            _log_swallowed("caption_speed_test: removing the clip", _swallowed_error)


def _srt_timestamp(seconds):
    ms_total = max(0, round(seconds * 1000))
    h, rem = divmod(ms_total, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# ============================================================================
# SECTION: Chunked ASR captions (disk-cached)
# ============================================================================
ASR_REASON_SUCCESS = "ok"
ASR_REASON_UNAVAILABLE = "unavailable"
ASR_REASON_NO_AUDIO = "no_audio"
ASR_REASON_NO_SPEECH = "no_speech"
ASR_REASON_EXTRACT_FAILED = "extract_failed"
ASR_REASON_TRANSCRIBE_FAILED = "transcribe_failed"
ASR_REASON_INTERRUPTED = "interrupted"

# WARNING: the fallback numbers below must match ASR_FIRST_CHUNK_SEC, ASR_CHUNK_SEC, ASR_CHUNK_OVERLAP_SEC, ASR_MIN_TAIL_SEC in performance_governor.py; they are used only when that module fails to import.
_ASR_FIRST_CHUNK_SEC = _perf_governor.ASR_FIRST_CHUNK_SEC if _perf_governor is not None else 60.0
_ASR_CHUNK_SEC = _perf_governor.ASR_CHUNK_SEC if _perf_governor is not None else 300.0
_ASR_CHUNK_OVERLAP_SEC = _perf_governor.ASR_CHUNK_OVERLAP_SEC if _perf_governor is not None else 8.0
_ASR_MIN_TAIL_SEC = _perf_governor.ASR_MIN_TAIL_SEC if _perf_governor is not None else 15.0
_ASR_META_VERSION = 1


def _asr_paths(file_path):
    """(srt_path, meta_path) for a plain media file."""
    import hashlib
    norm_path = os.path.normpath(os.path.abspath(file_path))
    digest = hashlib.sha1(norm_path.encode("utf-8", "replace")).hexdigest()[:16]
    out_dir = resolve_captions_dir()
    return (os.path.join(out_dir, f"{digest}.srt"),
            os.path.join(out_dir, f"{digest}.asr.json"))


def _atomic_write_text(path, text):
    """Write `text` to `path` so a reader sees either the old or the new complete file, never a partial one."""
    tmp_path = f"{path}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        log.warning("[ASR] could not write %s: %s", tmp_path, e)
        return False
    last_err = None
    for _attempt in range(20):
        try:
            os.replace(tmp_path, path)
            return True
        except OSError as e:
            last_err = e
            time.sleep(_wait_s("WAIT_MEDIA_ATOMIC_WRITE_TEXT_SLEEP", 0.05))
    log.warning("[ASR] could not replace %s: %s", path, last_err)
    try:
        os.remove(tmp_path)
    except OSError as _swallowed_error:
        _log_swallowed("_atomic_write_text: os.remove(tmp_path)", _swallowed_error)
        pass
    return False


def _asr_serialize_srt(cues):
    """cues: list of [start_sec, end_sec, text] -> SRT text."""
    parts = []
    for i, (start, end, text) in enumerate(cues, 1):
        parts.append(f"{i}\n{_srt_timestamp(start)} --> {_srt_timestamp(end)}\n{text}\n\n")
    return "".join(parts)


def _asr_read_valid(file_path, mtime, size):
    """Return {"srt_path", "meta", "srt_exists"} for a valid ASR resume record matching this exact file, else None."""
    try:
        srt_path, meta_path = _asr_paths(file_path)
        if not os.path.isfile(meta_path):
            return None
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        if not isinstance(meta, dict) or meta.get("version") != _ASR_META_VERSION:
            return None
        if meta.get("mtime") != mtime or meta.get("size") != size:
            return None
        srt_exists = os.path.isfile(srt_path) and os.path.getsize(srt_path) > 0
        if int(meta.get("cue_count", 0) or 0) > 0 and not srt_exists:
            return None
        return {"srt_path": srt_path, "meta": meta, "srt_exists": srt_exists}
    except Exception as _swallowed_error:
        _log_swallowed("_asr_read_valid: srt_path, meta_path = _asr_paths(file_path)", _swallowed_error)
        return None


def _asr_discard_state(file_path):
    """Delete a stale/invalid ASR resume record and its partial transcript."""
    try:
        srt_path, meta_path = _asr_paths(file_path)
    except Exception as _swallowed_error:
        _log_swallowed("_asr_discard_state: srt_path, meta_path = _asr_paths(file_path)", _swallowed_error)
        return
    for p in (srt_path, meta_path, srt_path + ".tmp", meta_path + ".tmp"):
        try:
            if os.path.isfile(p):
                os.remove(p)
        except OSError as _swallowed_error:
            _log_swallowed("_asr_discard_state: if os.path.isfile(p):", _swallowed_error)
            pass


def _asr_merge_ranges(ranges):
    """Merge [start, end] pairs into a sorted list of disjoint [start, end]."""
    out = []
    for a, b in sorted((float(a), float(b)) for a, b in ranges if float(b) > float(a)):
        if out and a <= out[-1][1] + 0.01:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _asr_subtract_ranges(lo, hi, done):
    """The pieces of [lo, hi) not covered by `done` (merged + sorted), in ascending order."""
    out = []
    pos = lo
    for a, b in done:
        if b <= pos:
            continue
        if a >= hi:
            break
        if a > pos:
            out.append((pos, min(a, hi)))
        pos = max(pos, b)
        if pos >= hi:
            break
    if pos < hi:
        out.append((pos, hi))
    return out


def _asr_plan_chunks(duration, start_sec, done):
    """Return the ordered (start, end) chunks still to transcribe: start_sec to end of file first, then 0 to start_sec."""
    start = min(max(0.0, float(start_sec or 0.0)), float(duration))
    out = []
    first = True
    for lo, hi in ((start, float(duration)), (0.0, start)):
        for a, b in _asr_subtract_ranges(lo, hi, done):
            pos = a
            while b - pos > 0.5:
                size = _ASR_FIRST_CHUNK_SEC if first else _ASR_CHUNK_SEC
                end = min(b, pos + size)
                if b - end < _ASR_MIN_TAIL_SEC:
                    end = b
                out.append((pos, end))
                pos = end
                first = False
    if not out and not done and duration > 0.1:
        # WARNING: never plan nothing for a file that has had nothing done yet.
        out.append((0.0, float(duration)))
    return out


# WARNING: the fallback number below must match ASR_WINDOW_CUT_MIN_SHARE in performance_governor.py; it is used only when that module fails to import.
_ASR_WINDOW_CUT_MIN_SHARE = _perf_governor.ASR_WINDOW_CUT_MIN_SHARE if _perf_governor is not None else 0.5
# WARNING: the fallback number below must match ASR_WINDOW_CUT_MIN_GAP_SEC in performance_governor.py; it is used only when that module fails to import.
_ASR_WINDOW_CUT_MIN_GAP_SEC = _perf_governor.ASR_WINDOW_CUT_MIN_GAP_SEC if _perf_governor is not None else 0.3
# WARNING: the fallback number below must match ASR_DUP_TEXT_SIMILARITY_MIN in performance_governor.py; it is used only when that module fails to import.
_ASR_DUP_TEXT_SIMILARITY_MIN = _perf_governor.ASR_DUP_TEXT_SIMILARITY_MIN if _perf_governor is not None else 0.6

# WARNING: the fallback numbers below must match ASR_SHORT_TEXT_CHARS, ASR_SHORT_TEXT_OVERLAP_MIN in performance_governor.py; they are used only when that module fails to import.
_ASR_SHORT_TEXT_CHARS = _perf_governor.ASR_SHORT_TEXT_CHARS if _perf_governor is not None else 6
_ASR_SHORT_TEXT_OVERLAP_MIN = _perf_governor.ASR_SHORT_TEXT_OVERLAP_MIN if _perf_governor is not None else 0.85


def _asr_cues_are_same_speech(new_text, old_text, overlap_frac=None):
    """True only if two time-overlapping cues are the same utterance re-transcribed, not two different sentences."""
    a = (new_text or "").strip().lower()
    b = (old_text or "").strip().lower()
    if not a or not b:
        return False
    text_matches = False
    if a in b or b in a:
        text_matches = True
    elif difflib.SequenceMatcher(None, a, b).ratio() >= _ASR_DUP_TEXT_SIMILARITY_MIN:
        text_matches = True
    if not text_matches:
        return False
    if len(a) <= _ASR_SHORT_TEXT_CHARS or len(b) <= _ASR_SHORT_TEXT_CHARS:
        is_dup = overlap_frac is not None and overlap_frac >= _ASR_SHORT_TEXT_OVERLAP_MIN
        log.info(
            "[LIVE ASR SHORT-TEXT] %r vs %r: overlap=%s min=%.2f -> %s",
            new_text, old_text,
            ("n/a" if overlap_frac is None else f"{overlap_frac:.2f}"),
            _ASR_SHORT_TEXT_OVERLAP_MIN,
            "treated as duplicate (dropped)" if is_dup else "kept as distinct cue")
        return is_dup
    return True


def _asr_merge_cues(cues, new_cues):
    """Add new_cues ([start, end, text] lists) into `cues` in place."""
    added = 0
    for s, e, t in new_cues:
        span = max(0.001, e - s)
        dup_idx = None
        for i, (cs, ce, ct) in enumerate(cues):
            overlap = min(e, ce) - max(s, cs)
            shorter_span = min(span, max(0.001, ce - cs))
            if overlap > 0.5 * shorter_span:
                overlap_frac = overlap / shorter_span
                if _asr_cues_are_same_speech(t, ct, overlap_frac=overlap_frac):
                    dup_idx = i
                    break
                log.info(
                    "[LIVE ASR MERGE] overlapping cues kept as distinct speech: "
                    "existing=%.2f-%.2fs %r new=%.2f-%.2fs %r",
                    cs, ce, ct, s, e, t)
        if dup_idx is None:
            cues.append([s, e, t])
            added += 1
        else:
            cs, ce, _ct = cues[dup_idx]
            if span > (ce - cs) + 0.25:
                cues[dup_idx] = [s, e, t]
    cues.sort(key=lambda c: c[0])
    return added


def _asr_probe_media(file_path):
    """The file's length and whether it has an audio stream, from the library, which reads the header only the first time any lane asks; None when the file is unreadable."""
    try:
        import media_library as _ml
        facts = _ml.shared_probe_library().header_facts(file_path)
    except Exception as e:
        log.warning("[ASR] the library could not give the length of %s: %s", failed_file_name(file_path), e)
        return None
    if not facts or not facts.get("ok"):
        if _cached_path_exists(file_path):
            log.warning("[ASR] the library has no header facts for %s", os.path.basename(file_path))
        return None
    return {"duration": facts["duration"], "has_audio": facts["has_audio"]}


# WARNING: the fallback number below must match ASR_ACCURATE_SEEK_MARGIN_SEC in performance_governor.py; it is used only when that module fails to import.
_ASR_ACCURATE_SEEK_MARGIN_SEC = _perf_governor.ASR_ACCURATE_SEEK_MARGIN_SEC if _perf_governor is not None else 15.0


def _asr_extract_chunk(file_path, start_sec, length_sec, out_wav_path, timeout=120,
                        accurate_seek_margin_sec=None, audio_filter=None, live=False):
    """Extract mono 16 kHz PCM for just [start, start+length] of the file, through _asr_audio_filter (the centre channel and the voice band) unless audio_filter is given; live is a window of the show on screen, which never waits behind the background disk work."""
    if audio_filter is None:
        audio_filter = _asr_audio_filter(file_path)
        if audio_filter.startswith(_ASR_CENTER_CHANNEL_FILTER):
            status = _asr_extract_chunk(file_path, start_sec, length_sec, out_wav_path, timeout=timeout,
                                        accurate_seek_margin_sec=accurate_seek_margin_sec, audio_filter=audio_filter, live=live)
            if status != "failed":
                return status
            # WARNING: a track ffmpeg picks that has no centre channel after all (another audio track than the first) fails the centre filter; the whole mix is read instead and the file is not tried with the centre channel again.
            log.info("[ASR] %s: reading the centre channel failed, the whole mix is read for its captions", os.path.basename(str(file_path)))
            _asr_center_cache[os.path.normcase(os.path.normpath(str(file_path)))] = False
            audio_filter = _ASR_VOICE_BAND_FILTER
    if accurate_seek_margin_sec is None:
        accurate_seek_margin_sec = _ASR_ACCURATE_SEEK_MARGIN_SEC
    start_sec = max(0.0, start_sec)
    coarse_sec = max(0.0, start_sec - accurate_seek_margin_sec)
    fine_sec = start_sec - coarse_sec
    try:
        # WARNING: owner logs 2026-11-27 (send_logs83): the live window cut on its own took 20 s, waiting with the scans for one of the background disk places; the captions of the show on screen never wait for those.
        with (contextlib.nullcontext() if live else _fast_disk_io_slot(f"asr_extract({os.path.basename(file_path)})")):
            result = _heavy_run(
                [_resolve_ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                 "-ss", f"{coarse_sec:.3f}", "-i", probe_target(file_path),
                 "-ss", f"{fine_sec:.3f}",
                 "-t", f"{max(0.1, length_sec):.3f}",
                 "-vn", "-ac", "1", "-ar", "16000",
                 *(["-af", audio_filter] if audio_filter else []),
                 "-f", "wav", out_wav_path],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, stdin=subprocess.DEVNULL, playing=live
            )
    except subprocess.TimeoutExpired as _swallowed_error:
        _log_swallowed("_asr_extract_chunk: cutting the speech window out of the file", _swallowed_error)
        return "failed"
    except Exception as e:
        log.warning("[ASR] chunk extract error for %s: %s", os.path.basename(file_path), e)
        return "failed"
    try:
        size = os.path.getsize(out_wav_path) if os.path.isfile(out_wav_path) else 0
    except OSError as _swallowed_error:
        _log_swallowed("_asr_extract_chunk: size = os.path.getsize(out_wav_path) if os.path.isfile(out_wav_path...", _swallowed_error)
        size = 0
    if size > 44:
        return "ok"
    if result.returncode == 0:
        return "empty"
    log.warning("[ASR] ffmpeg could not cut %.1f-%.1fs of %s (exit %s): %s", start_sec, start_sec + length_sec,
                failed_file_name(str(file_path)), result.returncode, _helper_said(result))
    return "failed"


# WARNING: the fallback number below must match LIVE_CAPTION_STREAM_RATE in performance_governor.py; it is used only when that module fails to import.
_LIVE_CAPTION_STREAM_RATE = _perf_governor.LIVE_CAPTION_STREAM_RATE if _perf_governor is not None else 16000
# WARNING: the fallback number below must match LIVE_CAPTION_STREAM_SLACK_AHEAD_SEC in performance_governor.py; it is used only when that module fails to import.
_LIVE_CAPTION_STREAM_SLACK_AHEAD_SEC = _perf_governor.LIVE_CAPTION_STREAM_SLACK_AHEAD_SEC if _perf_governor is not None else 10.0
_LIVE_CAPTION_STREAM_WAIT_SEC = _perf_governor.LIVE_CAPTION_STREAM_WAIT_SEC if _perf_governor is not None else 15.0


class _LiveAudioStream:
    """Owner 2026-11-15: one ffmpeg run that decodes a file's audio forward from a start second into memory, so each live caption window is cut from audio already decoded instead of starting ffmpeg and seeking in the file again for every window (the logs showed up to 8.4 s of that per window on the 4-core PC)."""
    # WARNING: ffmpeg is held back by a full pipe, not by sleeping: the reader stops taking audio once it holds what the newest window asked for, so the file is read no faster than the captions need and never ahead of the lead limit; a window that cannot be served returns "failed" and the caller falls back to the old per-window extract.
    _RATE = _LIVE_CAPTION_STREAM_RATE
    _SLACK_AHEAD_SEC = _LIVE_CAPTION_STREAM_SLACK_AHEAD_SEC

    def __init__(self, file_path, start_sec, audio_filter=None, seek_margin_sec=4.0):
        self.file_path = file_path
        self.t0 = max(0.0, float(start_sec))
        self._filter = audio_filter
        self._margin = seek_margin_sec
        self._buf = bytearray()
        self._dropped = 0
        self._cond = threading.Condition()
        self._want_until = self.t0
        self._eof = False
        self._failed = False
        self._closed = False
        self._proc = None
        self._thread = None

    def start(self):
        coarse = max(0.0, self.t0 - self._margin)
        try:
            self._proc = _heavy_popen(
                [_resolve_ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error",
                 "-ss", f"{coarse:.3f}", "-i", probe_target(self.file_path), "-ss", f"{self.t0 - coarse:.3f}",
                 "-vn", "-ac", "1", "-ar", str(self._RATE),
                 *(["-af", self._filter] if self._filter else []),
                 "-f", "s16le", "-"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, playing=True)
            # WARNING: owner logs 2026-11-27 (send_logs83): the stream gave no audio for 120 s and nothing said why; ffmpeg's errors (error level only, a few lines) are kept so a stream that fails can name its cause.
            threading.Thread(target=self._keep_errors, daemon=True, name="LiveCaptionAudioErrors").start()
        except Exception as e:
            log.warning("[ASR] the audio stream for %s could not start: %s", failed_file_name(self.file_path), e)
            self._failed = True
            return self
        self._thread = threading.Thread(target=self._read_loop, daemon=True, name="LiveCaptionAudio")
        self._thread.start()
        return self

    def _end_locked(self):
        return self.t0 + (self._dropped + len(self._buf)) / 2.0 / self._RATE

    def _keep_errors(self):
        """Keeps the last lines ffmpeg wrote to its error output (it writes only errors)."""
        self.errors = []
        try:
            for raw in self._proc.stderr:
                self.errors = (self.errors + [raw.decode("utf-8", "replace").strip()])[-5:]
        except (OSError, ValueError) as caught_error:
            # WARNING: the normal end of a stream that was closed: its error pipe is gone.
            if not self._closed:
                _log_swallowed("_LiveAudioStream: reading ffmpeg's errors", caught_error)

    def why_no_audio(self):
        """In words: whether ffmpeg still runs, how far it got and the last errors it wrote."""
        proc = self._proc
        state = "never started" if proc is None else ("still running" if proc.poll() is None else "ended with code %s" % proc.returncode)
        with self._cond:
            got = self._end_locked() - self.t0
        return "ffmpeg %s, %.1f s of audio decoded from %.1f s, errors: %s" % (state, got, self.t0, " | ".join(getattr(self, "errors", None) or []) or "none")

    def _read_loop(self):
        try:
            while not self._closed:
                with self._cond:
                    while not self._closed and self._end_locked() >= self._want_until:
                        self._cond.wait(_wait_s("WAIT_MEDIA_READ_LOOP_WAIT", 0.5))
                if self._closed:
                    break
                data = self._proc.stdout.read(self._RATE * 2)
                if not data:
                    break
                with self._cond:
                    self._buf.extend(data)
                    self._cond.notify_all()
        except Exception as e:
            if not self._closed:
                log.warning("[ASR] the audio stream for %s stopped: %s", os.path.basename(self.file_path), e)
                self._failed = True
        finally:
            with self._cond:
                self._eof = True
                self._cond.notify_all()

    def covers(self, start_sec):
        """True when a window starting here can be cut from this stream: not before what is still held and not so far ahead that a fresh seek is cheaper."""
        with self._cond:
            if self._closed or self._failed:
                return False
            first = self.t0 + self._dropped / 2.0 / self._RATE
            return first - 0.01 <= start_sec <= self._end_locked() + self._SLACK_AHEAD_SEC

    def window(self, start_sec, length_sec, out_wav_path, timeout=120.0):
        """Writes [start, start+length] as a wav file; returns "ok", "empty" (the file ended first) or "failed"."""
        need_end = start_sec + length_sec
        deadline = time.monotonic() + timeout
        with self._cond:
            self._want_until = max(self._want_until, need_end)
            self._cond.notify_all()
            while self._end_locked() < need_end and not self._eof and not self._closed:
                if time.monotonic() >= deadline:
                    return "failed"
                self._cond.wait(_wait_s("WAIT_MEDIA_WINDOW_WAIT", 0.25))
            if self._closed or (self._failed and self._end_locked() < need_end):
                return "failed"
            first = self.t0 + self._dropped / 2.0 / self._RATE
            lo = max(0, int(round((start_sec - first) * self._RATE)) * 2)
            hi = min(len(self._buf), int(round((need_end - first) * self._RATE)) * 2)
            chunk = bytes(self._buf[lo:hi])
            cut = max(0, int(round((start_sec - first) * self._RATE)) * 2)
            if cut > 0:
                del self._buf[:cut]
                self._dropped += cut
        if len(chunk) < 3200:
            return "empty"
        import struct
        try:
            with open(out_wav_path, "wb") as w:
                w.write(b"RIFF" + struct.pack("<I", 36 + len(chunk)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, self._RATE, self._RATE * 2, 2, 16)
                        + b"data" + struct.pack("<I", len(chunk)) + chunk)
        except OSError as e:
            log.warning("[ASR] a caption window could not be written for %s: %s", failed_file_name(self.file_path), e)
            return "failed"
        return "ok"

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except OSError as _swallowed_error:
                _log_swallowed("_LiveAudioStream.close: proc.kill()", _swallowed_error)
            try:
                proc.stdout.close()
            except OSError as _swallowed_error:
                _log_swallowed("_LiveAudioStream.close: proc.stdout.close()", _swallowed_error)


def _asr_cleanup_orphan_wavs(out_dir, max_age_sec=3600):
    """Remove temp wavs a hard kill left behind (only our own asr_*.wav)."""
    try:
        now = time.time()
        for name in os.listdir(out_dir):
            if name.startswith("asr_") and name.endswith(".wav"):
                p = os.path.join(out_dir, name)
                try:
                    if now - os.path.getmtime(p) > max_age_sec:
                        os.remove(p)
                except OSError as _swallowed_error:
                    _log_swallowed("_asr_cleanup_orphan_wavs: if now - os.path.getmtime(p) > max_age_sec:", _swallowed_error)
                    pass
    except OSError as _swallowed_error:
        _log_swallowed("_asr_cleanup_orphan_wavs: now = time.time()", _swallowed_error)
        pass


def generate_captions_via_asr_chunked(file_path, start_sec=0.0, language=None,
                                      should_stop=None, timeout_extract=120):
    """Transcribes a video or audio file in chunks with local faster-whisper and returns (srt_path, reason); an unchanged file resumes where it stopped."""
    if not file_path or not _cached_path_exists(file_path):
        return None, ASR_REASON_EXTRACT_FAILED
    try:
        st = _StatView(*file_stat_key(file_path))
    except OSError as _swallowed_error:
        _log_swallowed("generate_captions_via_asr_chunked: st = os.stat(file_path)", _swallowed_error)
        return None, ASR_REASON_EXTRACT_FAILED
    srt_path, meta_path = _asr_paths(file_path)
    base_name = os.path.basename(file_path)

    state = _asr_read_valid(file_path, st.st_mtime, st.st_size)
    if state and state["meta"].get("complete"):
        if state["srt_exists"]:
            return srt_path, ASR_REASON_SUCCESS
        return None, ASR_REASON_NO_SPEECH

    model = _get_whisper_model()
    if model is None:
        return None, ASR_REASON_UNAVAILABLE

    probe = _asr_probe_media(file_path)
    if probe is None or not probe["duration"]:
        return None, ASR_REASON_EXTRACT_FAILED
    if not probe["has_audio"]:
        return None, ASR_REASON_NO_AUDIO
    duration = probe["duration"]

    if state is None:
        _asr_discard_state(file_path)
        done, cues, audio_chunks = [], [], 0
    else:
        meta = state["meta"]
        done = _asr_merge_ranges(meta.get("done") or [])
        audio_chunks = int(meta.get("audio_chunks", 0) or 0)
        cues = []
        if state["srt_exists"]:
            cues = [[s / 1000.0, e / 1000.0, t] for s, e, t in parse_caption_cues(srt_path)]
        log.info("[ASR] resuming %s: %d range(s) already done, %d cues",
                 base_name, len(done), len(cues))

    lang = language if language is not None else _ASR_LANGUAGE
    out_dir = resolve_captions_dir()
    _asr_cleanup_orphan_wavs(out_dir)

    def _save(complete):
        ok = True
        if cues:
            ok = _atomic_write_text(srt_path, _asr_serialize_srt(cues))
        meta_out = {
            "version": _ASR_META_VERSION, "mtime": st.st_mtime, "size": st.st_size,
            "duration": duration, "model": caption_word_model_loaded() or caption_word_model(), "done": done,
            "cue_count": len(cues), "audio_chunks": audio_chunks, "complete": bool(complete),
        }
        return ok and _atomic_write_text(meta_path, json.dumps(meta_out))

    plan = _asr_plan_chunks(duration, start_sec, done)
    total = len(plan)
    import tempfile
    _prev_chunk_end = None
    _prev_planned_end = None
    for idx, (a, b) in enumerate(plan, 1):
        if _asked_to_stop(should_stop):
            return None, ASR_REASON_INTERRUPTED
        _yield_to_live_playback(f"asr_chunk({base_name})")
        # WARNING: owner 2026-12-24: the chunk before ended before a word said across its end (_asr_filter_cues' cut_at), so this one starts at that word.
        if _prev_planned_end is not None and _prev_chunk_end is not None and abs(a - _prev_planned_end) <= 0.05:
            a = _prev_chunk_end
        _prev_planned_end = b

        if _prev_chunk_end is not None and abs(a - _prev_chunk_end) > 0.05:
            _is_wrap = a < _prev_chunk_end - 0.05
            _is_resume_skip = any(d_a - 0.05 <= _prev_chunk_end and a <= d_b + 0.05 for d_a, d_b in done)
            if not _is_wrap and not _is_resume_skip:
                log.warning(
                    "[CAPTION SAMPLE GAP] %s %.2fs of show audio between %.2fs and %.2fs "
                    "was never sampled by any chunk -- any speech in that stretch cannot "
                    "appear in captions.", base_name, a - _prev_chunk_end, _prev_chunk_end, a,
                )
        _prev_chunk_end = b

        at_file_end = b >= duration - 0.5
        audio_end = duration if at_file_end else min(duration, b + _ASR_CHUNK_OVERLAP_SEC)
        wav_fd, wav_path = tempfile.mkstemp(prefix="asr_", suffix=".wav", dir=out_dir)
        os.close(wav_fd)
        t0 = time.monotonic()
        try:
            status = _asr_extract_chunk(file_path, a, audio_end - a, wav_path, timeout=timeout_extract)
            new_cues = []
            if status == "failed":
                log.info("[ASR] extract failed for %s at %.0fs", base_name, a)
                return None, ASR_REASON_EXTRACT_FAILED
            if status == "ok":
                audio_chunks += 1
                try:
                    _disk_audience, _disk_cast = caption_title_hints(file_path)
                    _disk_prompt = _asr_prompt_with_names(_asr_prompt_for(file_path), _disk_cast)
                    # WARNING: owner 2026-11-24: the file's title words are only used to drop captions that echo them; they are not handed to the caption model as a hint, because a hint of ordinary words pulls it toward writing those words instead of what was said.
                    # WARNING: owner 2026-12-18: the cast names the Media Organizer keeps in the HUB are the hint (caption_title_hints).
                    _disk_hint = _asr_prompt_with_names(None, _disk_cast)
                    # WARNING: owner 2026-12-22: a scan chunk is read with the last lines said before it (the chunk before, when it ends where this one starts); handing each window inside the chunk the lines of the window before it was tried on Ed, Edd n Eddy S01E02 and added more made-up words (41 to 64) than right ones (+4), so it is not done.
                    _disk_said = [t for _s, _e, t in cues if _e <= a + 0.5 and _e >= a - 30.0 and t and not t.startswith("[")][-12:]
                    segments = _asr_transcribe_chunk(model, wav_path, lang, _ASR_BEAM_SIZE,
                                                     initial_prompt=_asr_context_prompt(_disk_hint, _disk_said),
                                                     should_stop=should_stop, audience=_disk_audience)
                    if _asked_to_stop(should_stop):
                        return None, ASR_REASON_INTERRUPTED
                    new_cues, _drops = _asr_filter_cues(segments, a, b, at_file_end, prompt=_disk_prompt)
                    _prev_chunk_end = new_cues.cut_at
                except Exception as e:
                    log.warning("[ASR] transcription failed for %s: %s", base_name, e)
                    return None, ASR_REASON_TRANSCRIBE_FAILED
        finally:
            try:
                if os.path.isfile(wav_path):
                    os.remove(wav_path)
            except OSError as _swallowed_error:
                _log_swallowed("generate_captions_via_asr_chunked: if os.path.isfile(wav_path):", _swallowed_error)
                pass

        _asr_merge_cues(cues, new_cues)
        done = _asr_merge_ranges(done + [[a, _prev_chunk_end if status == "ok" and _prev_chunk_end is not None and _prev_chunk_end > a else b]])
        if not _save(complete=False):
            return None, ASR_REASON_TRANSCRIBE_FAILED
        log.info(
            "[ASR] %s chunk %d/%d (%.0f-%.0fs): +%d cues (%d total) in %.1fs",
            base_name, idx, total, a, b, len(new_cues), len(cues), time.monotonic() - t0)

    if audio_chunks == 0:
        return None, ASR_REASON_EXTRACT_FAILED
    if not _save(complete=True):
        return None, ASR_REASON_TRANSCRIBE_FAILED
    if not cues:
        log.info("[ASR] no speech detected in %s", base_name)
        return None, ASR_REASON_NO_SPEECH
    log.info("[ASR] captions generated for %s (%d cues)", base_name, len(cues))
    return srt_path, ASR_REASON_SUCCESS


# ============================================================================
# SECTION: Live captions
# ============================================================================

# WARNING: the fallback numbers below must match LIVE_CAPTION_LEAD_SEC, LIVE_CAPTION_READY_DEADLINE_SEC, LIVE_CAPTION_CHUNK_SEC in performance_governor.py; they are used only when that module fails to import.
LIVE_CAPTION_LEAD_SEC = _perf_governor.LIVE_CAPTION_LEAD_SEC if _perf_governor is not None else 5.0
LIVE_CAPTION_READY_DEADLINE_SEC = _perf_governor.LIVE_CAPTION_READY_DEADLINE_SEC if _perf_governor is not None else 10.0
LIVE_CAPTION_CHUNK_SEC = _perf_governor.LIVE_CAPTION_CHUNK_SEC if _perf_governor is not None else 30.0
# WARNING: the fallback numbers below must match the standard row of CAPTION_CADENCE in performance_governor.py; they are used only when that module fails to import.
_LIVE_CAPTION_STARTUP_CHUNK_SEC = _perf_governor.CAPTION_CADENCE["standard"]["startup_chunk_sec"] if _perf_governor is not None else 10.0
_LIVE_CAPTION_FIRST_CHUNK_SEC = _perf_governor.CAPTION_CADENCE["standard"]["first_chunk_sec"] if _perf_governor is not None else 5.0
_LIVE_CAPTION_FIRST_CHUNK_OVERLAP_SEC = _perf_governor.CAPTION_CADENCE["standard"]["first_overlap_sec"] if _perf_governor is not None else 3.0
# WARNING: the fallback numbers below must match LIVE_CAPTION_STARTUP_CHUNK_OVERLAP_SEC, LIVE_CAPTION_FIRST_CHUNK_AHEAD_SEC, LIVE_CAPTION_PREFETCH_MIN_LEAD_SEC, LIVE_CAPTION_PREFETCH_CHUNK_SEC, LIVE_CAPTION_PREFETCH_MAX_WAIT_SEC, LIVE_CAPTION_PREFETCH_CAP_SEC in performance_governor.py; they are used only when that module fails to import.
_LIVE_CAPTION_STARTUP_CHUNK_OVERLAP_SEC = _perf_governor.LIVE_CAPTION_STARTUP_CHUNK_OVERLAP_SEC if _perf_governor is not None else 5.0
_LIVE_CAPTION_FIRST_CHUNK_AHEAD_SEC = _perf_governor.LIVE_CAPTION_FIRST_CHUNK_AHEAD_SEC if _perf_governor is not None else 5.0
_LIVE_CAPTION_PREFETCH_MIN_LEAD_SEC = _perf_governor.LIVE_CAPTION_PREFETCH_MIN_LEAD_SEC if _perf_governor is not None else 15.0
_LIVE_CAPTION_PREFETCH_CHUNK_SEC = _perf_governor.LIVE_CAPTION_PREFETCH_CHUNK_SEC if _perf_governor is not None else 30.0
_LIVE_CAPTION_PREFETCH_MAX_WAIT_SEC = _perf_governor.LIVE_CAPTION_PREFETCH_MAX_WAIT_SEC if _perf_governor is not None else 120.0
_LIVE_CAPTION_PREFETCH_CAP_SEC = _perf_governor.LIVE_CAPTION_PREFETCH_CAP_SEC if _perf_governor is not None else 120.0
_LIVE_ATTACHED_SESSIONS = set()
_LIVE_RUNNING_SESSIONS = set()


def live_captions_running():
    """True while any live caption session of this program is transcribing."""
    return bool(_LIVE_RUNNING_SESSIONS)


def live_caption_paths():
    """The files the live caption sessions of this program are transcribing now."""
    return [sess.file_path for sess in list(_LIVE_RUNNING_SESSIONS)]


def _live_caption_cadence():
    """First-scan chunk sizes (first chunk, its overlap, startup chunk) for the current performance mode."""
    if _perf_governor is not None:
        try:
            cadence = _perf_governor.caption_cadence()
            return (float(cadence["first_chunk_sec"]), float(cadence["first_overlap_sec"]),
                    float(cadence["startup_chunk_sec"]))
        except Exception as _swallowed_error:
            _log_swallowed("_live_caption_cadence: cadence = _perf_governor.caption_cadence()", _swallowed_error)
    return (_LIVE_CAPTION_FIRST_CHUNK_SEC, _LIVE_CAPTION_FIRST_CHUNK_OVERLAP_SEC, _LIVE_CAPTION_STARTUP_CHUNK_SEC)


def _prefetch_may_run():
    """True when no attached live session needs the transcription slot."""
    for sess in list(_LIVE_ATTACHED_SESSIONS):
        if sess._stopped():
            _LIVE_ATTACHED_SESSIONS.discard(sess)
            continue
        if sess._busy or sess._last_lead < _LIVE_CAPTION_PREFETCH_MIN_LEAD_SEC:
            return False
    return True
# WARNING: the fallback numbers below must match LIVE_CAPTION_BIG_CHUNK_SAFETY_MARGIN_SEC, LIVE_CAPTION_BIG_CHUNK_DEFAULT_ESTIMATE_SEC, LIVE_CAPTION_MAX_LEAD_SEC, LIVE_CAPTION_JUMP_BACK_LEAD_SEC, LIVE_CAPTION_PACE_POLL_SEC, LIVE_CAPTION_SKIP_BEHIND_SEC, LIVE_CAPTION_KEEP_PAST_SEC, LIVE_CAPTION_MAX_CUES, LIVE_CAPTION_MAX_FAILURES, ASR_LIVE_BEAM_SIZE, ASR_LIVE_ACCURATE_SEEK_MARGIN_SEC, LIVE_CAPTION_CLOCK_MIN_DT, LIVE_CAPTION_CLOCK_TOLERANCE in performance_governor.py; they are used only when that module fails to import.
_LIVE_CAPTION_BIG_CHUNK_SAFETY_MARGIN_SEC = _perf_governor.LIVE_CAPTION_BIG_CHUNK_SAFETY_MARGIN_SEC if _perf_governor is not None else 3.0
_LIVE_CAPTION_BIG_CHUNK_DEFAULT_ESTIMATE_SEC = _perf_governor.LIVE_CAPTION_BIG_CHUNK_DEFAULT_ESTIMATE_SEC if _perf_governor is not None else 15.0
LIVE_CAPTION_MAX_LEAD_SEC = _perf_governor.LIVE_CAPTION_MAX_LEAD_SEC if _perf_governor is not None else 150.0
_LIVE_CAPTION_JUMP_BACK_LEAD_SEC = _perf_governor.LIVE_CAPTION_JUMP_BACK_LEAD_SEC if _perf_governor is not None else 240.0
# WARNING: the fallback number below must match LIVE_CAPTION_FAST_START_CHUNKS in performance_governor.py; it is used only when that module fails to import.
LIVE_CAPTION_FAST_START_CHUNKS = _perf_governor.LIVE_CAPTION_FAST_START_CHUNKS if _perf_governor is not None else 3
_live_captions_saved_handler = [None]


def set_live_captions_saved_handler(handler):
    """handler(file path, content key, seconds saved) is told when a live session saved its typed pieces (saved_captions.save_typed); it must only queue the work. None tells nobody."""
    _live_captions_saved_handler[0] = handler


def _live_caption_start_plan(file_path, standard_ahead, standard_first_len):
    """(seconds ahead of the picture the first chunk starts, first chunk length or None for the profile's own, chunks decoded short and at the fast beam regardless of lead): the same for every file, local or streamed."""
    return standard_ahead, standard_first_len, int(LIVE_CAPTION_FAST_START_CHUNKS)


def _live_caption_lead_limits(file_path):
    """(most seconds the transcription may run ahead, lead past which the viewer counts as jumped back): the same for every file."""
    return LIVE_CAPTION_MAX_LEAD_SEC, _LIVE_CAPTION_JUMP_BACK_LEAD_SEC

_LIVE_CAPTION_PACE_POLL_SEC = _perf_governor.LIVE_CAPTION_PACE_POLL_SEC if _perf_governor is not None else 1.0
_LIVE_CAPTION_SKIP_BEHIND_SEC = _perf_governor.LIVE_CAPTION_SKIP_BEHIND_SEC if _perf_governor is not None else 10.0
_LIVE_CAPTION_KEEP_PAST_SEC = _perf_governor.LIVE_CAPTION_KEEP_PAST_SEC if _perf_governor is not None else 20.0
_LIVE_CAPTION_MAX_CUES = _perf_governor.LIVE_CAPTION_MAX_CUES if _perf_governor is not None else 500
_LIVE_CAPTION_MAX_FAILURES = _perf_governor.LIVE_CAPTION_MAX_FAILURES if _perf_governor is not None else 3
# WARNING: the fallback numbers below must match LIVE_CAPTION_FAILURE_PAUSE_SECONDS and LIVE_CAPTION_FAILURE_RETRIES in performance_governor.py; they are used only when that module fails to import.
_LIVE_CAPTION_FAILURE_PAUSE_SECONDS = _perf_governor.LIVE_CAPTION_FAILURE_PAUSE_SECONDS if _perf_governor is not None else 60.0
_LIVE_CAPTION_FAILURE_RETRIES = _perf_governor.LIVE_CAPTION_FAILURE_RETRIES if _perf_governor is not None else 3
_ASR_LIVE_BEAM_SIZE = _perf_governor.ASR_LIVE_BEAM_SIZE if _perf_governor is not None else 3
# WARNING: the fallback numbers below must match ASR_LIVE_BEAM_SIZE_BEHIND and LIVE_CAPTION_FAST_BEAM_BELOW_LEAD_SEC in performance_governor.py; they are used only when that module fails to import.
_ASR_LIVE_BEAM_SIZE_BEHIND = _perf_governor.ASR_LIVE_BEAM_SIZE_BEHIND if _perf_governor is not None else 1
_LIVE_CAPTION_FAST_BEAM_BELOW_LEAD_SEC = _perf_governor.LIVE_CAPTION_FAST_BEAM_BELOW_LEAD_SEC if _perf_governor is not None else 30.0
# WARNING: the fallback values below must match CAPTION_LIVE_FULL_BEAM in performance_governor.py; they are used only when that module fails to import.
_CAPTION_LIVE_FULL_BEAM = _perf_governor.CAPTION_LIVE_FULL_BEAM if _perf_governor is not None else {"lite": False, "standard": False, "performance": True, "max": True}


def _live_caption_full_beam(mode=None):
    """True when this PC's mode (or the named one) reads every live chunk at the full beam (CAPTION_LIVE_FULL_BEAM: Performance)."""
    if mode is None:
        try:
            # WARNING: owner 2026-12-22: the captions follow the Captions Quality button (performance_governor.caption_quality): the best this PC may use until another is picked; the performance mode no longer decides it.
            mode = _perf_governor.caption_quality() if _perf_governor is not None else "lite"
        except Exception as _swallowed_error:
            _log_swallowed("_live_caption_full_beam: get_mode", _swallowed_error)
            mode = "lite"
    return bool(_CAPTION_LIVE_FULL_BEAM.get(str(mode), False))


def _live_chunk_beam(light, lead, mode=None):
    """The beam for the next live chunk: the full beam in a full-beam mode, else the quick one in the light way after a catch-up, else _live_caption_beam(lead)."""
    # WARNING: owner 2026-11-29: Performance's stricter read
    if _live_caption_full_beam(mode):
        return _ASR_BEAM_SIZE
    return _ASR_LIVE_BEAM_SIZE_BEHIND if light else _live_caption_beam(lead)


def _live_caption_beam(lead):
    """The beam for the next live chunk: the small one while the transcription is less than _LIVE_CAPTION_FAST_BEAM_BELOW_LEAD_SEC ahead of the picture, the usual one otherwise."""
    if isinstance(lead, (int, float)) and lead < _LIVE_CAPTION_FAST_BEAM_BELOW_LEAD_SEC:
        return _ASR_LIVE_BEAM_SIZE_BEHIND
    return _ASR_LIVE_BEAM_SIZE

# WARNING: the fallback numbers below must match LIVE_CAPTION_MIN_LEAD_SEC, LIVE_CAPTION_EASE_LEAD_SEC, LIVE_CAPTION_HIGH_LEAD_SEC, LIVE_CAPTION_EASE_START_SPEED and LIVE_CAPTION_SLOW_SPEED in performance_governor.py; they are used only when that module fails to import.
_LIVE_CAPTION_MIN_LEAD_SEC = _perf_governor.LIVE_CAPTION_MIN_LEAD_SEC if _perf_governor is not None else 20.0
_LIVE_CAPTION_EASE_LEAD_SEC = _perf_governor.LIVE_CAPTION_EASE_LEAD_SEC if _perf_governor is not None else 60.0
_LIVE_CAPTION_HIGH_LEAD_SEC = _perf_governor.LIVE_CAPTION_HIGH_LEAD_SEC if _perf_governor is not None else 120.0
_LIVE_CAPTION_EASE_START_SPEED = _perf_governor.LIVE_CAPTION_EASE_START_SPEED if _perf_governor is not None else 1.3
_LIVE_CAPTION_SLOW_SPEED = _perf_governor.LIVE_CAPTION_SLOW_SPEED if _perf_governor is not None else 0.6


def _live_caption_zone(lead):
    """The pace zone for a lead: boost below the minimum lead, full speed up to the ease lead, ease up to the high lead, slow past it."""
    if not isinstance(lead, (int, float)) or lead < _LIVE_CAPTION_MIN_LEAD_SEC:
        return "boost"
    if lead < _LIVE_CAPTION_EASE_LEAD_SEC:
        return "full"
    return "ease" if lead < _LIVE_CAPTION_HIGH_LEAD_SEC else "slow"


def _live_caption_pace_speed(lead):
    """The most the scan may advance at this lead, as a multiple of the picture's own speed: None (no limit) below the ease lead, easing from the ease-start speed down to the slow speed at the high lead, the slow speed past it."""
    if not isinstance(lead, (int, float)) or lead < _LIVE_CAPTION_EASE_LEAD_SEC:
        return None
    if lead >= _LIVE_CAPTION_HIGH_LEAD_SEC:
        return _LIVE_CAPTION_SLOW_SPEED
    frac = (lead - _LIVE_CAPTION_EASE_LEAD_SEC) / max(0.001, _LIVE_CAPTION_HIGH_LEAD_SEC - _LIVE_CAPTION_EASE_LEAD_SEC)
    return _LIVE_CAPTION_EASE_START_SPEED + frac * (_LIVE_CAPTION_SLOW_SPEED - _LIVE_CAPTION_EASE_START_SPEED)


def _live_caption_pace_wait(lead, chunk_sec, spent_sec):
    """Seconds to wait after a chunk of chunk_sec that took spent_sec, so the scan does not advance faster than the pace speed allows at this lead; 0 when it is not to be slowed."""
    speed = _live_caption_pace_speed(lead)
    if speed is None or speed <= 0.0:
        return 0.0
    return max(0.0, float(chunk_sec) / speed - float(spent_sec))

_ASR_LIVE_ACCURATE_SEEK_MARGIN_SEC = _perf_governor.ASR_LIVE_ACCURATE_SEEK_MARGIN_SEC if _perf_governor is not None else 4.0
_LIVE_CAPTION_CLOCK_MIN_DT = _perf_governor.LIVE_CAPTION_CLOCK_MIN_DT if _perf_governor is not None else 0.75
_LIVE_CAPTION_CLOCK_TOLERANCE = _perf_governor.LIVE_CAPTION_CLOCK_TOLERANCE if _perf_governor is not None else 0.4
# WARNING: the fallback numbers below must match CAPTION_HOT_CPU_PERCENT, CAPTION_HOT_SECONDS, CAPTION_CATCHUP_AHEAD_SEC, CAPTION_COOL_DOWN_SEC, CAPTION_CATCHUP_NOTE_TEXT, CAPTION_CATCHUP_NOTE_SEC and CAPTION_CATCHUP_NOTE_EVERY_SEC in performance_governor.py; they are used only when that module fails to import.
_CAPTION_HOT_CPU_PERCENT = _perf_governor.CAPTION_HOT_CPU_PERCENT if _perf_governor is not None else 90.0
_CAPTION_HOT_SECONDS = _perf_governor.CAPTION_HOT_SECONDS if _perf_governor is not None else 120.0
_CAPTION_CATCHUP_AHEAD_SEC = _perf_governor.CAPTION_CATCHUP_AHEAD_SEC if _perf_governor is not None else 45.0
_CAPTION_COOL_DOWN_SEC = _perf_governor.CAPTION_COOL_DOWN_SEC if _perf_governor is not None else 30.0
_CAPTION_CATCHUP_NOTE_TEXT = _perf_governor.CAPTION_CATCHUP_NOTE_TEXT if _perf_governor is not None else "[captions is catching up its buffer]"
_CAPTION_CATCHUP_NOTE_SEC = _perf_governor.CAPTION_CATCHUP_NOTE_SEC if _perf_governor is not None else 5.0
_CAPTION_CATCHUP_NOTE_EVERY_SEC = _perf_governor.CAPTION_CATCHUP_NOTE_EVERY_SEC if _perf_governor is not None else 600.0
_caption_hot = {"since": None, "sampler": None, "note_at": None}
_caption_hot_lock = threading.Lock()


def _caption_running_hot(now):
    """True once the whole PC's processor (this program, its scans and every other program) has stayed at or over CAPTION_HOT_CPU_PERCENT for CAPTION_HOT_SECONDS in a row while live captions run; the count starts again after it answers True or the processor drops."""
    if _perf_governor is None:
        return False
    with _caption_hot_lock:
        if _caption_hot["sampler"] is None:
            _caption_hot["sampler"] = _perf_governor.SystemCpuSampler()
        busy = _caption_hot["sampler"].percent()
        if busy is None or busy < _CAPTION_HOT_CPU_PERCENT:
            _caption_hot["since"] = None
            return False
        if _caption_hot["since"] is None:
            _caption_hot["since"] = now
            return False
        if now - _caption_hot["since"] < _CAPTION_HOT_SECONDS:
            return False
        _caption_hot["since"] = None
        return True


def _caption_catchup_note_due(now):
    """True when the catch-up note may show now: it shows at most once every CAPTION_CATCHUP_NOTE_EVERY_SEC on this PC."""
    # WARNING: owner 2026-11-24: "i dont want constant buffing text"
    with _caption_hot_lock:
        last = _caption_hot["note_at"]
        if last is not None and now - last < _CAPTION_CATCHUP_NOTE_EVERY_SEC:
            return False
        _caption_hot["note_at"] = now
        return True


class LiveCaptionSession:
    """Transcribes `file_path` forward from `start_sec` on a background thread."""

    def __init__(self, file_path, start_sec=0.0, language=None, position_fn=None, saved_key=None):
        self.file_path = file_path
        self.start_sec = max(0.0, float(start_sec or 0.0))
        self.saved_key = saved_key
        self.language = language if language is not None else _ASR_LANGUAGE
        self.position_fn = position_fn
        self.cues = []
        self._cue_stamp = {}
        self.lock = threading.Lock()
        self.ready = False
        self.status = None
        self._stop = threading.Event()
        self._thread = None
        self._created = time.monotonic()
        self._anchor_mono = self._created
        self._anchor_pos = self.start_sec
        self._clock_probe = None
        self._clock_trusted = False
        self._attached = position_fn is not None
        self._just_attached = False
        self._chunk_rtf_ema = None
        # WARNING: read by _prefetch_may_run().
        self._busy = False
        self._last_lead = 0.0
        self._last_sample_end = None
        self._prefetch_capped = False
        self._chunks_done = 0
        self._late_cues = 0
        self._partial_late = 0
        self.scan_done = False
        self._quick_next = False
        self._covered_from = None
        self._covered_to = None
        self._max_lead, self._jump_back_lead = _live_caption_lead_limits(file_path)
        self._audio = None
        # WARNING: owner 2026-11-27: "type to the file, read from the file, and then save the file when caption reaches the buffer point"; every piece is typed into the file's typing file as it is made (saved_captions.type_piece) and saved when the captions rest at their lead (_save_typed); _typed_unsaved says a finished piece waits for that save.
        self._typed_unsaved = False
        self._file_length = None
        # WARNING: owner 2026-11-24: after a catch-up the rest of the show is captioned the light way (no language check, no sound tags, the quick beam), so it does not fall behind again; each catch-up in the same show leaves a bigger cushion.
        self._catchups = 0
        self._light = False
        # WARNING: owner 2026-11-24: each kept stretch is marked with the language check its window really had (Lite, Standard, Performance; "off" when the language model was not ready), so the server scans again what it can make better.
        self._window_check = "off"

    def _extract_window(self, pos, length, wav_path):
        """Cuts [pos, pos+length] from the session's one audio stream (started on the first window, started again after a jump), falling back to the old per-window extract for this window when the stream cannot serve it."""
        stream = self._audio
        if stream is None or not stream.covers(pos):
            if stream is not None:
                stream.close()
            stream = self._audio = _LiveAudioStream(
                self.file_path, pos, _asr_audio_filter(self.file_path, _ASR_LIVE_AUDIO_FILTER), _ASR_LIVE_ACCURATE_SEEK_MARGIN_SEC).start()
        status = stream.window(pos, length, wav_path, timeout=_LIVE_CAPTION_STREAM_WAIT_SEC)
        _length = getattr(self, "_file_length", None)
        # WARNING: owner 2026-12-25 (send_logs96, Supernatural S01E13: the audio stream ended at 2210.9 s of a 2437.6 s file and every window after it came back "empty", so the last 3.8 minutes had no captions): "empty" before the file's end means the stream's ffmpeg stopped early, not that the file ended; the window is cut from the file on its own, as for a failure, with what ffmpeg said.
        _ended_early = status == "empty" and _length is not None and pos < float(_length) - 1.0
        if status == "failed" or _ended_early:
            log.warning("[ASR] %s: the audio stream gave the window at %.1fs %s (%s); the window is cut from the file on its own",
                        os.path.basename(str(self.file_path)), pos,
                        ("nothing, %.1f s before the file's end" % (float(_length) - pos)) if _ended_early else ("nothing in %.0f s" % _LIVE_CAPTION_STREAM_WAIT_SEC),
                        stream.why_no_audio())
            stream.close()
            self._audio = None
            return _asr_extract_chunk(self.file_path, pos, length, wav_path,
                                      accurate_seek_margin_sec=_ASR_LIVE_ACCURATE_SEEK_MARGIN_SEC,
                                      audio_filter=_ASR_LIVE_AUDIO_FILTER, live=True)
        return status

    def start(self):
        _LIVE_RUNNING_SESSIONS.add(self)
        if self._attached:
            _LIVE_ATTACHED_SESSIONS.add(self)
        self._thread = threading.Thread(target=self._run, daemon=True, name="LiveCaptionASR")
        self._thread.start()
        return self

    def stop(self):
        """Ends the session; its own thread saves what it typed (_run), so a stop from the screen thread never waits on the disk."""
        self._stop.set()
        if self._audio is not None:
            self._audio.close()
        with self.lock:
            self.cues = []

    def _type_piece(self, chunk_from, chunk_to, cues, done):
        """Types one piece of this session's captions into the file's typing file: the cues heard so far of a chunk still being made, or all of a finished one."""
        if not self.saved_key:
            return
        import saved_captions
        if saved_captions.type_piece(self.saved_key, chunk_from, chunk_to, cues, done,
                                     grade=saved_captions.grade_for(self._window_check) if done else None, length=self._file_length if done else None) and done:
            self._typed_unsaved = True

    def _save_typed(self, why):
        """The save at the buffer point (or at the session's end): the finished pieces typed so far go into the file's saved captions, on this session's own thread."""
        if not (self.saved_key and self._typed_unsaved):
            return
        import saved_captions
        self._typed_unsaved = False
        seconds = saved_captions.save_typed(self.saved_key, "live")
        if seconds:
            log.info("[SAVED CAPTIONS] %s: kept %.0fs of live captions (%s)", os.path.basename(self.file_path), seconds, why)
            handler = _live_captions_saved_handler[0]
            if handler is not None:
                try:
                    handler(self.file_path, self.saved_key, seconds)
                except Exception as _swallowed_error:
                    _log_swallowed("LiveCaptionSession._save_typed: handler", _swallowed_error)

    def _stamp_new_cues(self):
        """Notes the playback position at which each cue first reached the store, so the [CAPTION LATE] line can say whether a cue was already waiting before its start or came in after it. Call with self.lock held."""
        _here = self._playback_sec()
        for _c in self.cues:
            _key = round(_c[0], 2)
            if _key not in self._cue_stamp:
                self._cue_stamp[_key] = _here
        if len(self._cue_stamp) > 4 * _LIVE_CAPTION_MAX_CUES:
            _keep = {round(_c[0], 2) for _c in self.cues}
            self._cue_stamp = {k: v for k, v in self._cue_stamp.items() if k in _keep}

    def cue_store_lead_ms(self, start_ms):
        """How many ms before its start a cue reached the store (negative: after its start), or None when that was not noted."""
        with self.lock:
            _at = self._cue_stamp.get(round(start_ms / 1000.0, 2))
        return None if _at is None else int(start_ms - _at * 1000.0)

    def snapshot(self):
        """Return cues in milliseconds as [start_ms, end_ms, text]."""
        with self.lock:
            return [[s * 1000.0, e * 1000.0, t] for s, e, t in self.cues]

    def attach_playback(self, position_fn, file_pos=0.0):
        """Give a prefetched session the player clock when its file goes live, re-anchoring the wall-clock estimate to `file_pos`."""
        self.position_fn = position_fn
        self._anchor_mono = time.monotonic()
        self._anchor_pos = max(0.0, float(file_pos or 0.0))
        self._clock_probe = None
        self._clock_trusted = False
        self._attached = True
        self._just_attached = True
        _LIVE_ATTACHED_SESSIONS.add(self)

    def scan_finished(self):
        """True once this session has scanned its file to the end, or its thread has ended; the next file in line starts then."""
        return bool(self.scan_done) or (self._thread is not None and not self._thread.is_alive())

    def _stopped(self):
        return self._stop.is_set()

    def _playback_sec(self):
        """Current playback position in file seconds, from position_fn when it advances in step with real time, else the wall-clock estimate."""
        mono = time.monotonic()
        est = self._anchor_pos + (mono - self._anchor_mono)
        fn = self.position_fn
        if fn is None:
            return est
        try:
            p = fn()
        except Exception as _swallowed_error:
            _log_swallowed("LiveCaptionSession._playback_sec: p = fn()", _swallowed_error)
            p = None
        if p is None or p < 0:
            return est
        if self._clock_probe is None:
            self._clock_probe = (mono, p)
        else:
            probe_mono, probe_p = self._clock_probe
            dt = mono - probe_mono
            if dt >= _LIVE_CAPTION_CLOCK_MIN_DT:
                self._clock_trusted = abs((p - probe_p) - dt) <= _LIVE_CAPTION_CLOCK_TOLERANCE
                self._clock_probe = (mono, p)
        if self._clock_trusted:
            self._anchor_mono, self._anchor_pos = mono, p
            return p
        return est

    def _trim_cues(self):
        if not self._attached:
            with self.lock:
                if len(self.cues) > _LIVE_CAPTION_MAX_CUES:
                    del self.cues[:len(self.cues) - _LIVE_CAPTION_MAX_CUES]
            return
        cutoff = self._playback_sec() - _LIVE_CAPTION_KEEP_PAST_SEC
        with self.lock:
            self.cues[:] = [c for c in self.cues if c[1] >= cutoff]
            if len(self.cues) > _LIVE_CAPTION_MAX_CUES:
                del self.cues[:len(self.cues) - _LIVE_CAPTION_MAX_CUES]

    def _run(self):
        try:
            self._run_locked()
        except Exception as e:
            log.warning("[LIVE ASR] session failed for %s: %s",
                        failed_file_name(self.file_path), e)
            self.status = ASR_REASON_TRANSCRIBE_FAILED
        finally:
            if self._audio is not None:
                self._audio.close()
            _LIVE_ATTACHED_SESSIONS.discard(self)
            _LIVE_RUNNING_SESSIONS.discard(self)
            self._save_typed("the session ended")
            log.info("[LIVE ASR] %s session ended: status=%s chunks=%d late_cues=%d partial_late_cues=%d",
                     os.path.basename(self.file_path), self.status, self._chunks_done, self._late_cues,
                     self._partial_late)

    def _catch_up(self, base_name, pos, now, duration, reason):
        """Moves the captions ahead of the picture by a cushion (CAPTION_CATCHUP_AHEAD_SEC, more for each catch-up in this show, at most LIVE_CAPTION_MAX_LEAD_SEC), switches the rest of the show to the light way, and puts the catch-up note at the start of the skipped stretch when it is due; returns the new place to caption from. The skipped stretch is never saved, so the server's scan fills it later."""
        # WARNING: owner 2026-11-24: "worst case we miss some captions vs overheating"; the note is shown, never saved.
        self._catchups += 1
        self._light = True
        ahead = min(LIVE_CAPTION_MAX_LEAD_SEC, _CAPTION_CATCHUP_AHEAD_SEC * self._catchups)
        new_pos = min(duration, max(pos, now + ahead))
        gap_start = max(pos, now)
        if new_pos > pos:
            log.warning("[LIVE ASR CATCH-UP] %s: %s; captions skip from %.1fs to %.1fs (%.0fs ahead of the picture, catch-up %d in this show) and the rest of the show is captioned the light way",
                        base_name, reason, pos, new_pos, new_pos - now, self._catchups)
        else:
            # WARNING: owner logs 2026-11-24: "skip from 1564.1s to 1564.1s" read as a skip; when the captions are already the cushion ahead nothing is skipped, they only rest.
            log.warning("[LIVE ASR CATCH-UP] %s: %s; the captions are already %.0fs ahead of the picture, so nothing is skipped (catch-up %d in this show); they rest and the rest of the show is captioned the light way",
                        base_name, reason, pos - now, self._catchups)
        if new_pos > gap_start and _caption_catchup_note_due(time.monotonic()):
            with self.lock:
                self.cues.append([gap_start, gap_start + _CAPTION_CATCHUP_NOTE_SEC, _CAPTION_CATCHUP_NOTE_TEXT])
                self.cues.sort(key=lambda _c: _c[0])
        return new_pos

    def _pause_after_failures(self, base_name, pauses, reason):
        """After _LIVE_CAPTION_MAX_FAILURES windows in a row failed, waits _LIVE_CAPTION_FAILURE_PAUSE_SECONDS and lets the caller go on from where playback is by then, up to _LIVE_CAPTION_FAILURE_RETRIES times; False means give up."""
        # WARNING: owner 2026-11-15: a damaged stretch ended the captions of a whole show at 4,004 s
        if pauses >= _LIVE_CAPTION_FAILURE_RETRIES:
            return False
        log.warning("[LIVE ASR] %s: %d windows in a row failed (%s); captions pause for %.0fs and try again from where the picture is (try %d of %d)",
                    base_name, _LIVE_CAPTION_MAX_FAILURES, reason, _LIVE_CAPTION_FAILURE_PAUSE_SECONDS, pauses + 1, _LIVE_CAPTION_FAILURE_RETRIES)
        _end = time.monotonic() + _LIVE_CAPTION_FAILURE_PAUSE_SECONDS
        while time.monotonic() < _end:
            if self._stopped():
                return False
            time.sleep(_wait_s("WAIT_MEDIA_PAUSE_AFTER_FAILURES_SLEEP", 0.5))
        return True

    def _run_locked(self):
        import tempfile

        if self._stopped():
            return
        # WARNING: owner logs 2026-11-24 14:01: loading the caption model during a channel tune (6.9 s of disk and processor on a 4-core PC) cost 155 lost pictures right after the new channel opened; a model not loaded yet waits until the tune hold ends (the governor ends it after 5 s of steady picture, 15 s at most).
        if _whisper_model is None and _perf_governor is not None and _perf_governor.tune_in_progress():
            # WARNING: owner 2026-12-27: woken by the channel change settling, not a look every 0.25 s.
            _perf_governor.wait_while_held(lambda: _whisper_model is None and _perf_governor.tune_in_progress() and not self._stopped())
            if self._stopped():
                return
        model = _get_whisper_model()
        if model is None:
            self.status = ASR_REASON_UNAVAILABLE
            return
        with _playing_file_scope(self._attached):
            probe = _asr_probe_media(self.file_path)
        if probe is None or not probe["duration"]:
            self.status = ASR_REASON_EXTRACT_FAILED
            return
        if not probe["has_audio"]:
            self.status = ASR_REASON_NO_AUDIO
            return
        duration = probe["duration"]
        self._file_length = duration
        base_name = os.path.basename(self.file_path)
        base_prompt = _asr_prompt_for(self.file_path)
        # WARNING: owner 2026-11-24: the file's title words are never handed to the caption model; they stay in prompt, which is used only to drop captions that echo them. owner 2026-12-18 ("Yes, cast
        # WARNING: names"): the hint holds the show's or movie's cast names the Media Organizer keeps in the HUB, then names learned from this file's own speech; the same names are in prompt so a caption that only echoes them is dropped.
        self._audience, cast_names = caption_title_hints(self.file_path)
        prompt = _asr_prompt_with_names(base_prompt, cast_names)
        hint = _asr_prompt_with_names(None, cast_names)
        if cast_names or self._audience != "unknown":
            log.info("[LIVE ASR] %s: %s title, %d cast name(s) from the HUB in the hint", base_name, self._audience, len(cast_names))
        name_stats = {}
        learned_names = []
        # WARNING: owner 2026-12-22: the lines said last, handed with the next read (_asr_context_prompt); emptied when the picture jumps, so a read never gets lines from another place in the show.
        _said_before = []
        _said_end = None

        pos = min(self.start_sec, duration)
        chunks_done = 0
        failures = 0
        _pauses = 0
        carry_prev = []
        carry_end = None
        while not self._stopped() and pos < duration:
            _yield_to_live_playback(f"live_caption({base_name})")

            if not self._attached and pos - self.start_sec >= _LIVE_CAPTION_PREFETCH_CAP_SEC:
                if not self._prefetch_capped:
                    self._prefetch_capped = True
                    log.info("[LIVE ASR] %s prefetch reached its %.0fs cap (transcribed up to %.1fs) -- "
                             "idle until this file goes live", base_name, _LIVE_CAPTION_PREFETCH_CAP_SEC, pos)
                self._stop.wait(_LIVE_CAPTION_PACE_POLL_SEC)
                continue

            if not self._attached:
                now, lead = None, self._max_lead
            else:
                now = self._playback_sec()
                lead = pos - now
                just_attached, self._just_attached = self._just_attached, False
                if chunks_done > 0 and lead < -_LIVE_CAPTION_SKIP_BEHIND_SEC:
                    pos = self._catch_up(base_name, pos, now, duration, "%.1fs behind the picture" % -lead)
                    self._covered_from = pos
                    self._quick_next = True
                    if pos >= duration:
                        break
                    lead = pos - now
                elif chunks_done > 0 and _caption_running_hot(time.monotonic()):
                    pos = self._catch_up(base_name, pos, now, duration, "the PC has run at %.0f%% or more for %.0fs" % (_CAPTION_HOT_CPU_PERCENT, _CAPTION_HOT_SECONDS))
                    self._covered_from = pos
                    if pos >= duration:
                        break
                    # WARNING: the cool-down rest is safe because the captions are now at least CAPTION_CATCHUP_AHEAD_SEC ahead of the picture.
                    self._stop.wait(_CAPTION_COOL_DOWN_SEC)
                    if self._stopped():
                        break
                    now = self._playback_sec()
                    lead = pos - now
                elif chunks_done > 0 and not just_attached and lead > self._jump_back_lead:
                    log.warning("[LIVE ASR] %s playback is %.1fs behind the transcription position -- "
                                "restarting from %.1fs", base_name, lead, now)
                    pos, lead = now, 0.0
                    self._covered_from = pos

            if chunks_done == 0 and self._attached and now is not None:
                _plan_ahead, _plan_first_len, _plan_fast = _live_caption_start_plan(self.file_path, _LIVE_CAPTION_FIRST_CHUNK_AHEAD_SEC, None)
                _first_pos = min(duration, now + _plan_ahead)
                if pos < _first_pos:
                    log.info("[LIVE ASR] %s first chunk was set to start %.1fs %s playback -- "
                             "starting at %.1fs (playback %.1fs + %.1fs ahead) so its cues land in time",
                             base_name, abs(lead), "behind" if lead < 0 else "ahead of",
                             _first_pos, now, _plan_ahead)
                    pos = _first_pos
                    lead = pos - now
                    if pos >= duration:
                        break
            if chunks_done == 0 and self._covered_from is None:
                self._covered_from = pos

            self._last_lead = lead if self._attached else self._max_lead

            if not self.ready and (
                    chunks_done > 0
                    or lead >= LIVE_CAPTION_LEAD_SEC
                    or (chunks_done > 0
                        and time.monotonic() - self._created >= LIVE_CAPTION_READY_DEADLINE_SEC)):
                self.ready = True
                log.info("[LIVE ASR READY] %s captions live %.1fs after session start "
                         "(chunks_done=%d lead=%s)", base_name,
                         time.monotonic() - self._created, chunks_done,
                         ("n/a" if now is None else f"{lead:.1f}s"))
            if self._attached and now is not None and _perf_governor is not None:
                _perf_governor.note_caption_lead(lead)
            if self.ready and self._attached:
                # WARNING: owner 2026-11-25: the picture's buffer goes first; while the streamed show is short of it the next chunk waits, unless the captions are about to run out (performance_governor.juggle_turn).
                while not self._stopped() and _perf_governor is not None and not _perf_governor.juggle_turn("captions"):
                    self._save_typed("the turn went to the picture's buffer")
                    self._stop.wait(_LIVE_CAPTION_PACE_POLL_SEC)
                    lead = pos - self._playback_sec()
                    _perf_governor.note_caption_lead(lead)
                # WARNING: owner logs 2026-11-25 (send_logs62): on a 4-core PC the caption model decoded at real time beside a 1080p film and the picture lost frames whenever the PC was full; while the governor is tight and the captions are well ahead, the next chunk waits.
                while not self._stopped() and (lead > self._max_lead or _live_caption_yields_to_picture(lead)):
                    self._save_typed("the captions reached their lead")
                    self._stop.wait(_LIVE_CAPTION_PACE_POLL_SEC)
                    lead = pos - self._playback_sec()
                if self._stopped():
                    break

            est_big_chunk_sec = (self._chunk_rtf_ema * LIVE_CAPTION_CHUNK_SEC
                                  if self._chunk_rtf_ema is not None
                                  else _LIVE_CAPTION_BIG_CHUNK_DEFAULT_ESTIMATE_SEC)
            # WARNING: owner 2026-11-12: after the quick first chunk every chunk of the picture's own file is the full-size one; in the owner's logs a 30 s chunk decoded in 0.75 of its length and a 10 s one in 0.85 (a quarter of them slower than real time), and small chunks never built the lead the full-size rule asked for. A file streamed from a server's share keeps its own quick start below.
            use_big_chunk = self._attached and chunks_done > 0 and not self._quick_next
            _first_len, _first_overlap, _startup_len = _live_caption_cadence()
            _plan_ahead, _plan_first_len, _plan_fast = _live_caption_start_plan(self.file_path, 0.0, None)
            if _plan_first_len is not None:
                _first_len = _plan_first_len
            # WARNING: owner 2026-11-11: the first chunks of a server-streamed file are decoded at the fast beam even when the start 30 s ahead gives a long lead, so the quick start is quick.
            _beam_lead = (-1.0 if (self._attached and (chunks_done < _plan_fast or self._quick_next)) else (lead if self._attached else None))
            # WARNING: owner 2026-11-11: every file's first LIVE_CAPTION_FAST_START_CHUNKS chunks are all short fast ones (3 of the profile's first-chunk length); the log of that day showed one short chunk and then 30 s chunks, because only chunk 0 used the first length and the long lead allowed a big chunk right after it.
            _in_fast_start = self._attached and chunks_done < _plan_fast
            if _in_fast_start:
                use_big_chunk = False
            _target_len = LIVE_CAPTION_CHUNK_SEC if use_big_chunk else _startup_len
            if (chunks_done == 0 and self._attached) or _in_fast_start or self._quick_next:
                _target_len = _first_len
            elif not self._attached:
                _target_len = _LIVE_CAPTION_PREFETCH_CHUNK_SEC
            length = min(_target_len, duration - pos)
            at_file_end = (pos + length) >= duration - 0.5
            if (chunks_done == 0 and self._attached) or self._quick_next:
                _overlap = _first_overlap
            elif not self._attached or not use_big_chunk:
                _overlap = _LIVE_CAPTION_STARTUP_CHUNK_OVERLAP_SEC
            else:
                _overlap = _ASR_CHUNK_OVERLAP_SEC
            audio_end = duration if at_file_end else min(duration, pos + length + _overlap)

            if not self._attached:
                _pf_deadline = time.monotonic() + _LIVE_CAPTION_PREFETCH_MAX_WAIT_SEC
                while (not self._stopped() and not _prefetch_may_run()
                       and time.monotonic() < _pf_deadline):
                    self._stop.wait(_wait_s("WAIT_MEDIA_RUN_LOCKED_WAIT", 0.25))
                if self._stopped():
                    break
            # WARNING: recovery must never leave less than _ASR_RECOVER_KEEP_LEAD_SEC of lead over playback.
            if self._attached:
                # WARNING: no recovery until this session has measured its own chunk speed; tune-in chunks must stay short and fast.
                if self._chunk_rtf_ema is None:
                    _slack = 0.0
                else:
                    _slack = lead + length - self._chunk_rtf_ema * length - _ASR_RECOVER_KEEP_LEAD_SEC
            else:
                _slack = _ASR_RECOVER_MAX_SEC
            _recover_budget = max(0.0, min(_ASR_RECOVER_MAX_SEC,
                                           _ASR_RECOVER_MAX_FRAC_OF_CHUNK * length, _slack))
            if self._attached and (_live_caption_zone(lead) == "boost" or _governor_is_tight()):
                _recover_budget = 0.0
            self._busy = True
            t0 = time.monotonic()
            _slot_t0 = t0
            took = None
            _cut_to = None
            _piece_cues = []
            _extract_sec = 0.0
            wav_fd, wav_path = tempfile.mkstemp(prefix="live_asr_", suffix=".wav")
            os.close(wav_fd)
            if self._attached and self.ready and chunks_done > 0:
                _gate_hold = _whisper_gate_hold_seconds(
                    lead, (self._chunk_rtf_ema * length) if self._chunk_rtf_ema is not None
                    else _LIVE_CAPTION_BIG_CHUNK_DEFAULT_ESTIMATE_SEC)
                _gate_skip = False
            elif not self._attached and _perf_governor is not None:
                _gate_hold = _perf_governor.WHISPER_PREFETCH_GATE_WAIT_SECONDS
                _gate_skip = True
            else:
                _gate_hold, _gate_skip = 0.0, False
            try:
                with _asr_slot(f"live_caption({base_name})", hold_sec=_gate_hold, skip_if_held=_gate_skip,
                               juggled=(self.ready and self._attached)) as _may_run:
                    if not _may_run:
                        continue
                    if self._stopped():
                        return
                    _slot_t0 = time.monotonic()
                    status = self._extract_window(pos, audio_end - pos, wav_path)
                    _extract_sec = time.monotonic() - _slot_t0
                    if status != "ok":
                        log.warning("[LIVE ASR] %s ffmpeg returned %r for the audio at %.1f-%.1fs; "
                                    "that window was not captioned", base_name, status, pos, audio_end)
                    if status == "failed":
                        failures += 1
                        if failures >= _LIVE_CAPTION_MAX_FAILURES:
                            if not self._pause_after_failures(base_name, _pauses, "ffmpeg could not read the audio"):
                                self.status = ASR_REASON_EXTRACT_FAILED
                                return
                            _pauses += 1
                            failures = 0
                        pos += length
                        continue
                    if status == "ok" and not self._stopped():
                        _provisional = []

                        def _show_clip(clip_cues, _chunk_pos=pos, _chunk_end=pos + length, _chunk_last=at_file_end, _chunk_prompt=prompt, _shown=_provisional):
                            if not self._attached or self._stopped():
                                return
                            _early, _early_drops = _asr_filter_cues([copy.copy(_c) for _c in clip_cues], _chunk_pos, _chunk_end, _chunk_last, prompt=_chunk_prompt)
                            if not _early:
                                return
                            with self.lock:
                                for _s, _e, _t in _early:
                                    _cue = [_s, _e, _t]
                                    self.cues.append(_cue)
                                    _shown.append(_cue)
                                self.cues.sort(key=lambda _c: _c[0])
                            self._type_piece(_chunk_pos, _chunk_end, _early, done=False)

                        # WARNING: owner logs 2026-11-24: the chunk line printed the usual beam after a catch-up while the light one was used; both now use this one number.
                        _chunk_beam = _live_chunk_beam(self._light, _beam_lead)
                        if _said_end is None or abs(pos - _said_end) > 1.0:
                            _said_before = []
                        try:
                            segments = _asr_transcribe_chunk(
                                model, wav_path, self.language, _chunk_beam,
                                initial_prompt=_asr_context_prompt(hint, _said_before), temperature=0.0 if self._light else None, logprob_fallback=False, should_stop=self._stopped,
                                own_len=length, recover_budget_sec=_recover_budget, on_clip=_show_clip,
                                language_check="off" if self._light else None, sound_tags=False if self._light else None,
                                thin_recheck=False if self._light else None, audience=self._audience)
                            # WARNING: owner 2026-12-04 ("my lite can barely keep up"): live captions retry a read only when its text repeats itself, never for low confidence, and not at all while they are catching up (light).
                            self._window_check = getattr(segments, "language_check", "off")
                            if _chunk_beam <= 1:
                                self._window_check = "fast"
                        except Exception as e:
                            log.warning("[LIVE ASR] transcription failed for %s: %s", base_name, e)
                            failures += 1
                            if failures >= _LIVE_CAPTION_MAX_FAILURES:
                                if not self._pause_after_failures(base_name, _pauses, "the caption model failed"):
                                    self.status = ASR_REASON_TRANSCRIBE_FAILED
                                    return
                                _pauses += 1
                                failures = 0
                            pos += length
                            continue
                        if self._stopped():
                            return
                        failures = 0
                        new_cues, drops = _asr_filter_cues(segments, pos, pos + length, at_file_end, prompt=prompt,
                                                           music_secs=getattr(segments, "music_secs", None))
                        _cut_to = new_cues.cut_at
                        for _ds, _de, _dwhy, _dtext in new_cues.dropped:
                            log.info("[CAPTION DROP] %s %.1f-%.1fs %s: %r", base_name, _ds, _de, _dwhy, _dtext[:120])
                        _said_before.extend(t for _s, _e, t in new_cues if t and not t.startswith("["))
                        del _said_before[:-12]
                        _said_end = _cut_to
                        _asr_learn_names(name_stats, new_cues.words)
                        _names_now = _asr_learned_names(name_stats)
                        if _names_now != learned_names:
                            learned_names = _names_now
                            prompt = _asr_prompt_with_names(base_prompt, _asr_hint_names(cast_names, learned_names))
                            hint = _asr_prompt_with_names(None, _asr_hint_names(cast_names, learned_names))
                            log.info("[LIVE ASR] %s name hint for the next chunks: %s", base_name, hint)
                        _next_carry = list(new_cues.carry)
                        if carry_prev and carry_end is not None and abs(pos - carry_end) < 0.05:
                            _rescued = [c for c in carry_prev if not _asr_carry_is_covered(c, new_cues)]
                            if _rescued:
                                log.info("[LIVE ASR] %s carried %d cue(s) over the chunk boundary at %.1fs that the "
                                         "next chunk did not hear: %s", base_name, len(_rescued), pos,
                                         " | ".join("%.2f-%.2f %r" % (s, e, t) for s, e, t in _rescued))
                                new_cues = list(new_cues) + _rescued
                        carry_prev, carry_end = _next_carry, _cut_to
                        if self._last_sample_end is not None:
                            _gap_amt = pos - self._last_sample_end
                            if abs(_gap_amt) > 0.05 and _gap_amt > 0:
                                log.warning(
                                    "[CAPTION SAMPLE GAP] %s %.2fs of show audio between %.2fs and %.2fs "
                                    "was never sampled by either chunk -- any speech in that stretch "
                                    "cannot appear in captions.",
                                    base_name, _gap_amt, self._last_sample_end, pos,
                                )
                        self._last_sample_end = _cut_to
                        with self.lock:
                            if _provisional:
                                _early_ids = {id(_c) for _c in _provisional}
                                self.cues[:] = [_c for _c in self.cues if id(_c) not in _early_ids]
                            if new_cues:
                                _asr_merge_cues(self.cues, new_cues)
                            self._stamp_new_cues()
                        _piece_cues = list(new_cues)
                        _music_flags = getattr(segments, "music_secs", None)
                        if _music_flags:
                            with self.lock:
                                _music_new = _asr_music_cues(_music_flags, pos, _cut_to - pos, self.cues)
                                if _music_new:
                                    _asr_merge_cues(self.cues, _music_new)
                            _piece_cues.extend(_music_new or [])
                            if _music_new:
                                log.info("[LIVE ASR] %s music sign added for %.1fs of music-like audio with no speech "
                                         "(%d cue(s)) at %.1f-%.1fs", base_name,
                                         sum(c[1] - c[0] for c in _music_new), len(_music_new),
                                         _music_new[0][0], _music_new[-1][1])
                        took = time.monotonic() - _slot_t0
                        _slot_wait = _slot_t0 - t0
                        log.info(
                            "[LIVE ASR] %s pos=%.1fs len=%.1fs audio=%.1fs took=%.1fs (extract %.1fs, decode %.1fs, beam %d) wait=%.1fs lead=%s ready=%s "
                            "chunk=%s(est_30s=%.1fs) vad=%s islands/%.1fs speech, %.1fs of it came back as text, cues=+%d "
                            "dropped(next=%d empty=%d not_speech=%d hallucination=%d) "
                            "recovered=%d/%d(%.1fs) zone=%s",
                            base_name, pos, length, (audio_end - pos), took, _extract_sec, max(0.0, took - _extract_sec), _chunk_beam, _slot_wait,
                            ("n/a" if now is None else f"{lead:.1f}s"), self.ready,
                            ("BIG" if use_big_chunk else ("first" if (chunks_done == 0 and self._attached) else "startup")), est_big_chunk_sec,
                            getattr(segments, "vad_islands", "?"), getattr(segments, "vad_speech_sec", 0.0),
                            getattr(segments, "said_sec", 0.0), len(new_cues), drops["next_chunk"], drops["empty"], drops["not_speech"],
                            drops["hallucination"], getattr(segments, "recover_ok", 0),
                            getattr(segments, "recover_tried", 0), getattr(segments, "recover_sec", 0.0),
                            (_live_caption_zone(lead) if self._attached else "prefetch"))
                        _sync = getattr(segments, "sync_stats", None)
                        if _sync:
                            log.info("[CAPTION SYNC] %s pos=%.1fs: the first words of %d speech stretch(es) start %+d ms from where the speech starts (middle), range %+d to %+d ms; %d more than 250 ms early, %d more than 1000 ms late",
                                     base_name, pos, _sync[0], _sync[1], _sync[2], _sync[3], _sync[4], _sync[5])
                        if new_cues and getattr(segments, "vad_speech_sec", 99.0) <= 3.0:
                            log.info("[LIVE ASR] %s a short sound (%.1fs of speech) came back as: %s", base_name,
                                     getattr(segments, "vad_speech_sec", 0.0), " | ".join(repr(_c[2]) for _c in new_cues[:4]))
                        if self._attached:
                            _pb = self._playback_sec()
                            for _s, _e, _t in new_cues:
                                if _e < _pb:
                                    self._late_cues += 1
                                elif _s < _pb:
                                    self._partial_late += 1
                        _short = (audio_end - pos) - (getattr(segments, "audio_secs", 0.0) or (audio_end - pos))
                        if _short > 0.5:
                            log.warning("[LIVE ASR] %s the audio for %.1f-%.1fs came back %.1fs short; "
                                        "the end of that window cannot be captioned",
                                        base_name, pos, audio_end, _short)
            finally:
                self._busy = False
                try:
                    if os.path.isfile(wav_path):
                        os.remove(wav_path)
                except OSError as _swallowed_error:
                    _log_swallowed("LiveCaptionSession._run_locked: if os.path.isfile(wav_path):", _swallowed_error)
                    pass

            if took is not None and chunks_done > 0 and length > 0:
                _measured_ratio = took / length
                self._chunk_rtf_ema = (
                    _measured_ratio if self._chunk_rtf_ema is None
                    else 0.4 * _measured_ratio + 0.6 * self._chunk_rtf_ema)

            chunks_done += 1
            self._chunks_done = chunks_done
            self._quick_next = False
            # WARNING: owner 2026-12-24: a window cut before a word said across its end (_asr_window_cut_at) is saved to there, and the next window starts there.
            _cut_to = pos + length if _cut_to is None else _cut_to
            self._type_piece(pos, _cut_to, _piece_cues, done=True)
            _piece_cues = []
            self._window_check = "off"
            pos = _cut_to
            self._covered_to = pos
            self._trim_cues()
            if took is not None and self._attached and self.ready:
                _pace_started = time.monotonic()
                while not self._stopped():
                    _lead_now = pos - self._playback_sec()
                    _remaining = _live_caption_pace_wait(_lead_now, length, took + (time.monotonic() - _pace_started))
                    if _remaining <= 0.0:
                        break
                    # WARNING: owner 2026-11-27: "save the file when caption reaches the buffer point"; the save is the only work done while the captions rest ahead of the picture.
                    self._save_typed("the captions reached their lead")
                    self._last_lead = _lead_now
                    self._stop.wait(min(_remaining, _LIVE_CAPTION_PACE_POLL_SEC))

        if not self._stopped():
            self.status = ASR_REASON_SUCCESS
            self.scan_done = True


# ============================================================================
# SECTION: Saved captions with live captions for the gaps
# ============================================================================

# WARNING: the fallback numbers below must match CAPTION_FEED_CHECK_SEC, CAPTION_FEED_LIVE_BEFORE_END_SEC and CAPTION_FEED_WINDOW_SEC in performance_governor.py; they are used only when that module fails to import.
_CAPTION_FEED_CHECK_SEC = _perf_governor.CAPTION_FEED_CHECK_SEC if _perf_governor is not None else 0.25
_CAPTION_FEED_LIVE_BEFORE_END_SEC = _perf_governor.CAPTION_FEED_LIVE_BEFORE_END_SEC if _perf_governor is not None else 30.0
_CAPTION_FEED_WINDOW_SEC = _perf_governor.CAPTION_FEED_WINDOW_SEC if _perf_governor is not None else 120.0
_saved_captions_key_finder = [None]


def set_saved_captions_key_finder(finder):
    """finder(file path) -> the file's content key or None; called only on a CaptionFeed's own thread, so it may read the disk."""
    _saved_captions_key_finder[0] = finder


class CaptionFeed:
    """The captions of one file on the picture's clock: the saved captions (saved_captions.py) wherever they cover the moment the picture is at, and a LiveCaptionSession for the gaps only, started where the saved captions end and stopped when it reaches the next saved stretch. It answers the screen the way a LiveCaptionSession does."""
    # WARNING: owner 2026-11-24: "it will switch back to live captions if it passes what has been collected", and a show captioned live switches to the saved captions once they cover where the picture is.
    # WARNING: snapshot() and ready are read by the screen thread every frame; every disk read, key lookup and session start happens on the feed's own thread.

    def __init__(self, file_path, start_sec=0.0, position_fn=None):
        self.file_path = file_path
        self.start_sec = max(0.0, float(start_sec or 0.0))
        self.position_fn = position_fn
        self._key = None
        self._saved = None
        self._saved_stamp = None
        self._live = None
        self._window = []
        self._carry = []
        self._typed = {}
        self._typed_offset = 0
        self._typed_saves = None
        self._typed_view = []
        self._live_reached = None
        self._saved_here = False
        self._anchor_mono = time.monotonic()
        self._anchor_pos = self.start_sec
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = job_manager.thread("CaptionFeed", self._run, lane="caption", loop=True)
        self._thread.start()
        return self

    @property
    def ready(self):
        with self._lock:
            live = self._live
            return self._saved_here or bool(live is not None and live.ready)

    def _pos(self):
        """Where the picture is in the file: the player's clock when it reads, else the time since the feed was anchored; a feed made ahead of its file (no clock yet) stays at its start."""
        fn = self.position_fn
        if fn is None:
            return self._anchor_pos
        try:
            p = fn()
        except Exception as _swallowed_error:
            _log_swallowed("CaptionFeed._pos: fn()", _swallowed_error)
            p = None
        _estimate = self._anchor_pos + (time.monotonic() - self._anchor_mono)
        # WARNING: owner logs 2026-11-25 (send_logs65): the player reads 0 s until its seek lands, so a feed for Pokemon 2 at 4823 s started its live captions at 0 s; a clock still near 0 for a feed anchored well into its file is not trusted yet.
        if p is not None and p >= 0 and not (p < _CAPTION_FEED_UNLANDED_SEC and _estimate > _CAPTION_FEED_UNLANDED_SEC * 2):
            return float(p)
        return _estimate

    def attach_playback(self, position_fn, file_pos=0.0):
        """Gives the feed (and its live session) the player clock when its file goes live."""
        self.position_fn = position_fn
        self._anchor_mono = time.monotonic()
        self._anchor_pos = max(0.0, float(file_pos or 0.0))
        live = self._live
        if live is not None:
            live.attach_playback(position_fn, file_pos)

    def _run(self):
        finder = _saved_captions_key_finder[0]
        if finder is not None:
            try:
                self._key = finder(self.file_path)
            except Exception as _swallowed_error:
                _log_swallowed("CaptionFeed._run: key finder", _swallowed_error)
        while not self._stop.is_set():
            try:
                self._step()
            except Exception as _swallowed_error:
                _log_swallowed("CaptionFeed._step", _swallowed_error)
            self._stop.wait(_CAPTION_FEED_CHECK_SEC)
        live = self._live
        if live is not None:
            live.stop()

    def _read_saved(self):
        """Reads the saved copy again when the list of what is held says it changed."""
        if not self._key:
            return
        import saved_captions
        stamp = saved_captions.held().get(self._key)
        if stamp != self._saved_stamp:
            self._saved_stamp = stamp
            self._saved = _cleaned_saved(saved_captions.read(self._key), self.file_path) if stamp is not None else None

    def _read_typed(self):
        """Reads the pieces typed since the last look (saved_captions.read_typed); when the typing file was saved and begun again, its finished pieces are in the saved copy now and only the new ones are kept here."""
        if not self._key:
            return
        import saved_captions
        pieces, self._typed_offset, started_over, self._typed_saves = saved_captions.read_typed(self._key, self._typed_offset, self._typed_saves)
        for _piece in pieces:
            _piece["cues"] = _cleaned_cue_rows(_piece.get("cues") or [], self.file_path)
        if not (pieces or started_over):
            return
        typed = {} if started_over else {c: {"cues": list(p["cues"]), "done": p["done"], "grade": p["grade"], "length": p["length"]} for c, p in self._typed.items()}
        saved_captions.fold_typed(typed, pieces)
        with self._lock:
            self._typed = typed

    def _step(self):
        import saved_captions
        # WARNING: the typing file is read before the saved copy: a save between the two then shows its pieces twice for a moment (the typed ones inside a saved stretch are left out), never not at all.
        self._read_typed()
        self._read_saved()
        pos = self._pos()
        saved = self._saved
        end = saved_captions.cover_end(saved, pos) if saved else None
        length = float((saved or {}).get("length") or 0)
        live = self._live
        if live is not None and saved:
            # WARNING: owner 2026-11-24: only the gaps are captioned, never a stretch already saved again; the live session stops the moment the place it captions next lies inside a saved stretch (another computer's copy, or the saved half of a show), and starts again where that stretch ends once the picture nears it. Its own text is saved up to where it is, so its own copy never stops it.
            live_at = live._covered_to if live._covered_to is not None else live.start_sec
            ahead_end = saved_captions.cover_end(saved, live_at)
            if ahead_end is not None:
                log.info("[CAPTION FEED] %s: the live captions reached %.0fs, which is saved up to %.0fs; the live captions stop and the saved ones are used",
                         os.path.basename(self.file_path), live_at, ahead_end)
                # WARNING: with no content key nothing is typed to a file, so the stopped session's text is kept here; with one, the typing file holds it until its session saves it.
                if not self._key:
                    with self._lock:
                        self._carry = [c for c in live.snapshot() if c[0] >= (pos - _LIVE_CAPTION_KEEP_PAST_SEC) * 1000.0]
                self._live_reached = max(self._live_reached or 0.0, live_at)
                live.stop()
                live = None
        with self._lock:
            _typed_done = [[a, b] for (a, b), p in self._typed.items() if p["done"]]
        if _typed_done:
            # WARNING: a stretch typed and finished but not saved yet counts as covered, so a return to the channel before the save never captions it again.
            _both = {"covered": saved_captions.merge_spans(list((saved or {}).get("covered") or []) + _typed_done)}
            end = saved_captions.cover_end(_both, pos)
        if end is None and self._live_reached is not None and pos < self._live_reached:
            end = saved_captions.cover_end(saved, self._live_reached) if saved else None
            end = end if end is not None else self._live_reached
        need_live = end is None or (end - pos < _CAPTION_FEED_LIVE_BEFORE_END_SEC and not (length and end >= length - 1.0))
        if live is not None and not live_captions_allowed():
            log.info("[CAPTION FEED] %s: live captioning is off on this PC; only caption files and saved captions show", os.path.basename(self.file_path))
            live.stop()
            live = None
        if need_live and live is None and not live_captions_allowed() and not getattr(self, "_held_said", False):
            # WARNING: owner 2026-12-14 (send_logs29, "why are my captions not working"): with no caption file and no saved captions where the picture is, captions waited for live ones that were held and the log said nothing.
            self._held_said = True
            log.info("[CAPTION FEED] %s: %s at %.0fs and live captions are held: %s; no captions show until saved ones cover the picture",
                     os.path.basename(self.file_path), "saved captions end at %.0fs" % end if end is not None else "no saved captions", pos, live_captions_held_reason())
        if need_live and live is None and live_captions_allowed():
            _from = end if end is not None else pos
            log.info("[CAPTION FEED] %s: %s; live captions start at %.1fs", os.path.basename(self.file_path),
                     "saved captions end at %.0fs" % end if end is not None else "no saved captions for %.0fs" % pos, _from)
            live = LiveCaptionSession(self.file_path, start_sec=_from, position_fn=self._pos if self.position_fn is not None else None,
                                      saved_key=self._key).start()
        window = saved_captions.cues_between(saved, pos - _LIVE_CAPTION_KEEP_PAST_SEC, pos + _CAPTION_FEED_WINDOW_SEC) if saved else []
        with self._lock:
            typed = self._typed
        typed_view = [[c[0] * 1000.0, c[1] * 1000.0, c[2]] for c in saved_captions.typed_cues(typed)
                      if c[1] >= pos - _LIVE_CAPTION_KEEP_PAST_SEC and (saved is None or saved_captions.cover_end(saved, c[0]) is None)]
        with self._lock:
            self._live = live
            self._window = window
            self._typed_view = typed_view
            self._saved_here = end is not None and end - pos > 1.0

    def snapshot(self):
        """Cues in milliseconds as [start_ms, end_ms, text]: the saved ones near the picture and the live ones outside the saved stretches."""
        import saved_captions
        with self._lock:
            out = list(self._window)
            live = self._live
            saved = self._saved
            carry = self._carry
            typed_view = self._typed_view
        out.extend(c for c in carry if saved is None or saved_captions.cover_end(saved, c[0] / 1000.0) is None)
        if self._key:
            # WARNING: owner 2026-11-27: "reading all info from one place"; the live captions on screen are the ones typed into the file (read by _step), never the session's own list.
            if live is None or live.ready:
                out.extend(typed_view)
        elif live is not None and live.ready:
            out.extend(c for c in live.snapshot() if saved is None or saved_captions.cover_end(saved, c[0] / 1000.0) is None)
        if len(out) > len(self._window):
            out.sort(key=lambda c: c[0])
        return out

    def scan_finished(self):
        """True once the whole file is captioned (saved to its end) or the live session has scanned to the end."""
        import saved_captions
        with self._lock:
            saved, live = self._saved, self._live
        if saved and saved_captions.is_complete(saved.get("covered") or [], saved.get("length")):
            return True
        return bool(live is not None and live.scan_finished())

    def cue_store_lead_ms(self, start_ms):
        live = self._live
        return live.cue_store_lead_ms(start_ms) if live is not None else None

    def live_running(self):
        """True while this feed's live caption session runs (the picture is in a stretch with no saved captions and the session has not scanned to the end)."""
        with self._lock:
            live = self._live
        return not self._stop.is_set() and live is not None and not live.scan_finished()

    def stop(self):
        self._stop.set()
        live = self._live
        if live is not None:
            live.stop()


# ============================================================================
# SECTION: Media errors
# ============================================================================


# WARNING: the fallback numbers below must match LOUDNESS_SILENT_LUFS and LOUDNESS_NO_STATS_REMOVE_AFTER in performance_governor.py; they are used only when that module fails to import.
LOUDNESS_SILENT_LUFS = _perf_governor.LOUDNESS_SILENT_LUFS if _perf_governor is not None else -60.0
LOUDNESS_NO_STATS_REMOVE_AFTER = _perf_governor.LOUDNESS_NO_STATS_REMOVE_AFTER if _perf_governor is not None else 2
# WARNING: the fallback numbers below must match LOUDNESS_MONO_CANCEL_LU and LOUDNESS_MONO_CHECK_MAX_SECONDS in performance_governor.py; they are used only when that module fails to import.
LOUDNESS_MONO_CANCEL_LU = _perf_governor.LOUDNESS_MONO_CANCEL_LU if _perf_governor is not None else 12.0
# WARNING: the fallback number below must match LOUDNESS_ONE_SIDE_LU in performance_governor.py; it is used only when that module fails to import.
LOUDNESS_ONE_SIDE_LU = _perf_governor.LOUDNESS_ONE_SIDE_LU if _perf_governor is not None else 20.0
LOUDNESS_MONO_CHECK_MAX_SECONDS = _perf_governor.LOUDNESS_MONO_CHECK_MAX_SECONDS if _perf_governor is not None else 180.0
MONO_CANCEL_REASON = "its sound cancels out when its two sides are mixed into one speaker (out of phase)"
_no_stats_count = cache_manager.memo("loudness scans with nothing to measure")


class NoAudioStreamError(Exception):
    def __init__(self, file_path, reason="no audio track"):
        super().__init__(file_path)
        self.file_path = file_path
        self.reason = reason


class UnplayableMediaError(Exception):
    def __init__(self, file_path, reason="confirmed decode failure"):
        super().__init__(file_path)
        self.file_path = file_path
        self.reason = reason


class LoudnessProbeTimeoutError(Exception):
    def __init__(self, file_path):
        super().__init__(file_path)
        self.file_path = file_path


# ============================================================================
# SECTION: End-of-media detection
# ============================================================================
def check_media_truly_ended(
    state,
    pos_ms,
    length_ms,
    now_ms,
    last_play_started_at_ms,
    tracking,
    min_play_time_ms=1500,
    debounce_ms=200,
    proximity_ms=2000,
    short_end_ms=0,
):
    """Decide whether a terminal engine read really means the file finished rather than a spurious state glitch; an "ended" read within short_end_ms of the known length is the file's real end (its last seconds do not play)."""
    # WARNING: unknown length or position counts as NOT near the end, never as about to finish.
    tracking["_media_end_debounce_time"] = debounce_ms

    if state == "error":
        tracking["_media_end_check_start_time"] = 0
        if now_ms - last_play_started_at_ms > min_play_time_ms:
            tracking["_media_end_confirmed"] = True
            return True, "error"
        tracking["_media_end_confirmed"] = False
        return False, None

    if state in ("ended", "stopped"):
        _start = tracking.get("_media_end_check_start_time", 0)
        if not _start:
            tracking["_media_end_check_start_time"] = now_ms
            tracking.setdefault("_media_end_glitch_since_ms", now_ms)
            tracking["_media_end_confirmed"] = False
            return False, None
        if now_ms - _start >= debounce_ms:
            if now_ms - last_play_started_at_ms > min_play_time_ms:
                # WARNING: a confirmed finish needs real position/length data or a sustained multi-second stuck streak.
                _near_end = False
                if length_ms and length_ms > 0 and pos_ms is not None and pos_ms >= 0:
                    # WARNING: owner 2026-12-29 (send_logs114: The Waterboy ended 4.7 s before its known length): "move on to the next show and use the slow down/speed up by 2% to get you back on track", "this is only for the end of a movie off by a few secs".
                    _near_end = pos_ms >= (length_ms - max(proximity_ms, short_end_ms if state == "ended" else 0))
                _glitch_since = tracking.get("_media_end_glitch_since_ms") or now_ms
                _stuck_ms = now_ms - _glitch_since
                if _near_end or _stuck_ms >= max(1500, debounce_ms + proximity_ms):
                    tracking["_media_end_confirmed"] = True
                    tracking["_media_end_glitch_since_ms"] = 0
                    return True, "ended"
                tracking["_media_end_check_start_time"] = 0
                tracking["_media_end_confirmed"] = False
                return False, None
        tracking["_media_end_confirmed"] = False
        return False, None

    tracking["_media_end_check_start_time"] = 0
    tracking["_media_end_glitch_since_ms"] = 0
    tracking["_media_end_confirmed"] = False
    return False, None


# ============================================================================
# SECTION: Loudness constants & ffmpeg helpers
# ============================================================================


# WARNING: the fallback number below must match LOUDNESS_GAIN_CEILING in performance_governor.py; it is used only when that module fails to import.
LOUDNESS_GAIN_CEILING = _perf_governor.LOUDNESS_GAIN_CEILING if _perf_governor is not None else 10.0
# WARNING: this is the loudness safety ceiling; LOUDNESS_GAIN_FLOOR_STANDARD never loosens it.
# WARNING: the fallback number below must match LOUDNESS_GAIN_FLOOR in performance_governor.py; it is used only when that module fails to import.
LOUDNESS_GAIN_FLOOR = _perf_governor.LOUDNESS_GAIN_FLOOR if _perf_governor is not None else 0.1
# WARNING: true-peak safety is a separate clamp; this floor never lets a file exceed TRUE_PEAK_CEILING_DBTP.
# WARNING: the fallback number below must match LOUDNESS_GAIN_FLOOR_STANDARD in performance_governor.py; it is used only when that module fails to import.
LOUDNESS_GAIN_FLOOR_STANDARD = _perf_governor.LOUDNESS_GAIN_FLOOR_STANDARD if _perf_governor is not None else 0.5

MUSIC_GAIN_FLOOR = LOUDNESS_GAIN_FLOOR

# WARNING: gains are never nudged past the target or the true-peak ceiling, so this is 0; it stays because every stored gain is stamped with it.
LOUDNESS_CONVERGENCE_DB = 0.0

# WARNING: raise this number whenever the loudness scan's method or TV target changes; scanned gains stored under an older number are ignored and measured again.
LOUDNESS_GAIN_SCAN_VERSION = 10
# WARNING: must match _OWNER_GAIN_SCAN_VERSION in media_library.py; a gain row stamped with this scan version is the owner's own gain and is never rescanned.
OWNER_GAIN_SCAN_VERSION = 0

# WARNING: per-file data (gains, chosen tracks, loudness learning, picture boxes, durations) lives only in the library, which Reset All Settings never touches.


# WARNING: the fallback number below must match TRUE_PEAK_CEILING_DBTP in performance_governor.py; it is used only when that module fails to import.
TRUE_PEAK_CEILING_DBTP = _perf_governor.TRUE_PEAK_CEILING_DBTP if _perf_governor is not None else -2.0

# WARNING: the fallback numbers below must match TRUE_PEAK_CONFIRM_MARGIN_DB, TRUE_PEAK_CONFIRM_TIMEOUT_SECONDS in performance_governor.py; they are used only when that module fails to import.
TRUE_PEAK_CONFIRM_MARGIN_DB = _perf_governor.TRUE_PEAK_CONFIRM_MARGIN_DB if _perf_governor is not None else 3.0
TRUE_PEAK_CONFIRM_TIMEOUT_SECONDS = _perf_governor.TRUE_PEAK_CONFIRM_TIMEOUT_SECONDS if _perf_governor is not None else 600.0


def _peak_cap_applies(music, duration_sec):
    """True when the true-peak ceiling limits a file's gain: music, and files short enough to be measured whole (commercials, bumpers). Shows and movies, measured in sample windows, are levelled on their speech and their loud moments play as far above it as they were made."""
    # WARNING: owner 2026-11-24: "if the dialogue is the same volume as the tv series, the explosions will be as loud as they are meant to be"
    # WARNING: owner logs 2026-11-24: the ceiling held movies back 8 to 20 dB (their explosions peak near full scale while their speech is quiet) and series only 1 to 3 dB, so movies played far quieter than the series; MediaLibrary._clear_peak_held_content_gains cleared the gains it had held back.
    return bool(music) or _lufs_sample_windows(duration_sec) is None


def _true_peak_limited_gain(gain, clamped_gain, combined_tp):
    """Return (gain, capped) with clamped_gain held to the gain that puts the measured true peak exactly on TRUE_PEAK_CEILING_DBTP; a boost is never cut below unity by this and nothing is ever added back on top of the cap."""
    if combined_tp is None:
        return clamped_gain, False
    _peak_gain_cap = 10 ** ((TRUE_PEAK_CEILING_DBTP - combined_tp) / 20.0)
    if _peak_gain_cap >= clamped_gain:
        return clamped_gain, False
    _peak_floor = 1.0 if gain > 1.0 else LOUDNESS_GAIN_FLOOR
    return max(_peak_floor, _peak_gain_cap), True

# WARNING: -24 is the ATSC A/85 TV baseline (LKFS and LUFS are the same unit); shows and movies are measured on dialogue (subtitles or centre channel), commercials, short files and music on the whole mix, all against the same number; true peak and loudness range always come from the whole mix.
TARGET_LUFS = _perf_governor.LOUDNESS_TARGET_LUFS if _perf_governor is not None else -24.0
_STATION_LEVEL_DB = _perf_governor.LOUDNESS_STATION_LEVEL_DB if _perf_governor is not None else 7.0

# WARNING: music shares the TV target; code tells music apart by the music flag of the scan, never by comparing targets.
MUSIC_TARGET_LUFS = TARGET_LUFS

# WARNING: a negative offset makes every scan under-level on purpose, so keep these at 0 unless the owner asks.
# WARNING: the station level (performance_governor.LOUDNESS_STATION_LEVEL_DB, 7 dB because the owner found -24 too quiet on his speakers) is added to every scanned gain alike, TV and music; owner/manual gains are never changed.
LOUDNESS_GAIN_OFFSET_DB = _STATION_LEVEL_DB
MUSIC_GAIN_OFFSET_DB = _STATION_LEVEL_DB

# WARNING: the fallback numbers below must match COMPRESSOR_ATTACK_MS, COMPRESSOR_RELEASE_MS, COMPRESSOR_THRESHOLD_DB, COMPRESSOR_RATIO, COMPRESSOR_KNEE_DB, COMPRESSOR_MAKEUP_DB in performance_governor.py; they are used only when that module fails to import.
COMPRESSOR_ATTACK_MS = _perf_governor.COMPRESSOR_ATTACK_MS if _perf_governor is not None else 25.0
COMPRESSOR_RELEASE_MS = _perf_governor.COMPRESSOR_RELEASE_MS if _perf_governor is not None else 800.0
COMPRESSOR_THRESHOLD_DB = _perf_governor.COMPRESSOR_THRESHOLD_DB if _perf_governor is not None else -18.0
COMPRESSOR_RATIO = _perf_governor.COMPRESSOR_RATIO if _perf_governor is not None else 2.0
COMPRESSOR_KNEE_DB = _perf_governor.COMPRESSOR_KNEE_DB if _perf_governor is not None else 6.0
COMPRESSOR_MAKEUP_DB = _perf_governor.COMPRESSOR_MAKEUP_DB if _perf_governor is not None else 4.0

COMPRESSOR_BAKE_VERSION = 1


_CORRUPT_MEDIA_SIGNATURES = (
    "invalid data found when processing input",
    "moov atom not found",
    "error while decoding stream",
    "could not find codec parameters",
    "invalid nal unit size",
    "header missing",
    "truncated file",
    "corrupt input packet",
    "eof while searching for stream header",
)


def _stderr_indicates_corrupt(stderr_text):
    if not stderr_text:
        return False
    _lower = stderr_text.lower()
    return any(sig in _lower for sig in _CORRUPT_MEDIA_SIGNATURES)


def _stderr_has_audio_stream(stderr_text):
    if not stderr_text:
        return False
    return bool(re.search(r"Stream #\d+:\d+[^\n]*:\s*Audio:", stderr_text))


def _probe_duration_seconds_fast(file_path):
    # WARNING: the fallback ffmpeg call below must stay separate from the picture-box scan and the loudness decodes; do not fold them together.
    if not file_path or not _cached_path_exists(file_path):
        return None
    _facts = _get_header_facts(file_path)
    if _facts is not None:
        return _facts.get("duration") if _facts.get("ok") else None
    try:
        import subprocess, re
        with _fast_disk_io_slot(f"ffprobe_duration({os.path.basename(file_path)})"):
            result = _heavy_run(
                [_resolve_ffmpeg_path(), "-nostdin", "-hide_banner", "-i", probe_target(file_path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=_wait_s("WAIT_MEDIA_PROBE_DURATION_SECONDS_FAST_TIMEOUT", 15), stdin=subprocess.DEVNULL
            )
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
        if not m:
            # WARNING: owner 2026-12-27 (audit, logging rule 1): a helper that gives no answer writes its exit code and its own last error line.
            _media_warning("duration_fast_no_answer", "[MEDIA DURATION] ffmpeg gave no length for %s: exit %s, %s",
                           failed_file_name(file_path), result.returncode, _helper_said(result))
            return None
        h, mi, s = m.groups()
        total = int(h) * 3600 + int(mi) * 60 + float(s)
        return total if total > 0 else None
    except Exception as _swallowed_error:
        _log_swallowed("_probe_duration_seconds_fast: import subprocess, re", _swallowed_error)
        return None


# ============================================================================
# SECTION: Loudness scan audio track
# ============================================================================

_SCAN_AUDIO_STREAM_RE = re.compile(r"Stream #\d+:\d+(?:\[[^\]]*\])?(?:\(([^)]*)\))?[^\n]*?: Audio: ([^\n]*)")
_scan_header_cache = {}
_scan_header_cache_lock = threading.Lock()
_audio_track_resolver = {"fn": None}


def set_audio_track_resolver(fn):
    """Lets the main script say which audio stream (0 = first) the player uses for a file: fn(file_path, streams) returns that number or None, streams being the file's audio streams as dicts (lang, desc, default)."""
    _audio_track_resolver["fn"] = fn


def _scan_header_text(file_path):
    """ffmpeg's stream listing for the file, cached by size and time; "" when it cannot be read."""
    try:
        _mtime, _size = file_stat_key(file_path)
        key = (os.path.normpath(file_path), _size, int(_mtime * 1e9))
    except OSError as e:
        _media_warning("loudness_header_stat", "[LOUDNESS PROBE] could not read %s to list its audio tracks: %s",
                       os.path.basename(str(file_path)), e)
        return ""
    with _scan_header_cache_lock:
        hit = _scan_header_cache.get(key)
    if hit is not None:
        return hit
    text, timed_out = _dialogue_header_text(file_path)
    if timed_out:
        return ""
    with _scan_header_cache_lock:
        if len(_scan_header_cache) >= 256:
            _scan_header_cache.clear()
        _scan_header_cache[key] = text
    return text


def _scan_audio_streams(header_text):
    """The file's audio streams in order as dicts (lang, desc, default) from ffmpeg's stream listing."""
    out = []
    for match in _SCAN_AUDIO_STREAM_RE.finditer(header_text or ""):
        desc = match.group(2)
        out.append({"lang": (match.group(1) or "").strip().lower(), "desc": desc.strip(),
                    "default": "(default)" in desc})
    return out


def _scan_audio_stream_index(file_path, header_text=None):
    """Which audio stream (0 = first) the loudness scan measures: the one the player uses, as the main script says, else the first English stream, else the default stream, else the first."""
    streams = _scan_audio_streams(_scan_header_text(file_path) if header_text is None else header_text)
    fn = _audio_track_resolver["fn"]
    if fn is not None:
        try:
            index = fn(file_path, streams)
            if index is not None and (not streams or 0 <= int(index) < len(streams)):
                return int(index)
        except Exception as _swallowed_error:
            _log_swallowed("_scan_audio_stream_index: asking the main script which audio track plays", _swallowed_error)
    for i, st in enumerate(streams):
        if st["lang"] in ("eng", "en", "english"):
            return i
    for i, st in enumerate(streams):
        if st["default"]:
            return i
    return 0


# ============================================================================
# SECTION: BS.1770 gating from ffmpeg's ebur128 frame log
# ============================================================================

_EBUR_LINE_RE = re.compile(r"^\[Parsed_ebur128_(\d+) @ [^\]]*\]\s*t:\s*([0-9.]+)\s+TARGET:\S+\s+LUFS\s+M:\s*(-?[0-9.]+|-?inf|nan)\s+S:\s*(-?[0-9.]+|-?inf|nan)(.*)$", re.M)
_EBUR_TPK_RE = re.compile(r"\bTPK:\s*([^d]*)dBFS")


def _bs1770_mean(values):
    import math
    if not values:
        return None
    energy = sum(10 ** ((v + 0.691) / 10.0) for v in values) / len(values)
    return -0.691 + 10.0 * math.log10(energy) if energy > 0 else None


def _bs1770_integrated(blocks, relative=True):
    """Integrated loudness from 400 ms block loudness values: absolute gate -70 LUFS and, when relative is True, the relative gate 10 LU under the absolute-gated mean; None when nothing passes."""
    gated = [v for v in blocks if v > -70.0]
    if not gated:
        return None
    if not relative:
        return _bs1770_mean(gated)
    threshold = _bs1770_mean(gated) - 10.0
    gated = [v for v in gated if v > threshold]
    return _bs1770_mean(gated)


def _loudness_range(short_terms):
    """EBU Tech 3342 loudness range from 3 s short-term values: absolute gate -70, relative gate 20 LU under their mean, 95th minus 10th percentile."""
    gated = [v for v in short_terms if v > -70.0]
    if len(gated) < 2:
        return 0.0 if gated else None
    threshold = _bs1770_mean(gated) - 20.0
    gated = sorted(v for v in gated if v > threshold)
    if len(gated) < 2:
        return 0.0
    def _pct(p):
        return gated[min(len(gated) - 1, max(0, int(round(p * (len(gated) - 1)))))]
    return _pct(0.95) - _pct(0.10)


def _parse_ebur128_log(stderr_text):
    """{instance: {"t": [...], "m": [...], "s": [...], "tpk": last running true peak or None}} from ffmpeg's ebur128 frame log."""
    out = {}
    for match in _EBUR_LINE_RE.finditer(stderr_text or ""):
        inst = out.setdefault(match.group(1), {"t": [], "m": [], "s": [], "tpk": None})
        try:
            t = float(match.group(2))
            m = float(match.group(3))
            st = float(match.group(4))
        except ValueError as _swallowed_error:
            _log_swallowed("_parse_ebur128_log: t = float(match.group(2))", _swallowed_error)
            continue
        inst["t"].append(t)
        inst["m"].append(m)
        inst["s"].append(st)
        tpk = _EBUR_TPK_RE.search(match.group(5) or "")
        if tpk:
            peaks = []
            for part in tpk.group(1).split():
                try:
                    value = float(part)
                except ValueError as _swallowed_error:
                    _log_swallowed("_parse_ebur128_log: value = float(part)", _swallowed_error)
                    continue
                if value == value and value != float("inf"):
                    peaks.append(value)
            if peaks:
                inst["tpk"] = max(peaks)
    return out


def _speech_block_loudness(inst, spans, offset=0.0):
    """(loudness of the 400 ms blocks that are at least half speech, gated as ATSC A/85 long-form dialogue: absolute gate only; seconds of speech blocks) with spans in window time after subtracting offset."""
    shifted = [(a - offset, b - offset) for a, b in spans]
    picked = []
    for t, m in zip(inst["t"], inst["m"]):
        if t < 0.4 - 1e-6:
            continue
        begin, end = t - 0.4, t
        covered = sum(max(0.0, min(b, end) - max(a, begin)) for a, b in shifted)
        if covered >= 0.2:
            picked.append(m)
    return _bs1770_integrated(picked, relative=False), len(picked) * 0.1


def _lufs_window_ffmpeg(file_path, target_lufs, start_sec=None, length_sec=None, timeout=90,
                         semaphore=None, semaphore_timeout=None, pre_filter=None, dialogue=None, dialogue_out=None,
                         stream_index=None):
    """Run one loudness window after the governor admits it; the work is in _lufs_window_ffmpeg_inner; pre_filter is an ffmpeg audio filter run before the loudness measurement; dialogue (from _resolve_dialogue_basis) also measures the window's dialogue in the same decode and dialogue_out receives it as "i" with its speech seconds as "speech_seconds"."""
    _lane = "music_loudness" if semaphore is _MUSIC_LOUDNESS_PROBE_SEMAPHORE else "loudness_and_bake"
    _prio = semaphore is _LOUDNESS_PRIORITY_SEMAPHORE or semaphore is _LOUDNESS_PARALLEL_SEMAPHORE
    with _gov_gate(_lane, priority=_prio, timeout=semaphore_timeout,
                   label=f"loudness({os.path.basename(file_path)})") as _admitted:
        if not _admitted:
            return None, None, None, "", True
        _result = _lufs_window_ffmpeg_inner(file_path, target_lufs, start_sec=start_sec, length_sec=length_sec,
                                             timeout=timeout, semaphore=semaphore,
                                             semaphore_timeout=semaphore_timeout, pre_filter=pre_filter,
                                             dialogue=dialogue, dialogue_out=dialogue_out, stream_index=stream_index)
        return _result


def _lufs_window_ffmpeg_inner(file_path, target_lufs, start_sec=None, length_sec=None, timeout=90,
                               semaphore=None, semaphore_timeout=None, pre_filter=None, dialogue=None, dialogue_out=None,
                               stream_index=None):
    """Measure one window in one audio-only decode with ffmpeg's ebur128 frame log: the whole mix's integrated loudness, true peak and range, and with dialogue the dialogue loudness of the same window (speech times from subtitles, or the centre channel)."""
    import subprocess
    _method = dialogue.get("method") if dialogue else None
    _want_center = _method == "center"
    # WARNING: owner 2026-11-16: with method "detect" the same decode that feeds the loudness meter also feeds the voice detector (a third output of 16 kHz mono samples), so speech detection is part of the one loudness scan and not a pass of its own.
    _want_vad = _method == "detect"
    _stream = _scan_audio_stream_index(file_path) if stream_index is None else int(stream_index)
    cmd = [_resolve_ffmpeg_path(), "-nostdin", "-nostats"]
    if start_sec is not None:
        cmd += ["-ss", f"{max(0.0, start_sec):.2f}"]
    if length_sec is not None:
        cmd += ["-t", f"{length_sec:.2f}"]
    cmd += ["-i", probe_target(file_path)]
    branches = ["full"] + (["center"] if _want_center else []) + (["vad"] if _want_vad else [])
    source = f"[0:a:{_stream}]"
    graph = []
    if len(branches) == 1:
        heads = {"full": source}
    else:
        graph.append(source + f"asplit={len(branches)}" + "".join(f"[b{k}]" for k in range(len(branches))))
        heads = {name: f"[b{k}]" for k, name in enumerate(branches)}
    graph.append(f"{heads['full']}{pre_filter + ',' if pre_filter else ''}ebur128=framelog=info:peak=true[full]")
    if _want_center:
        graph.append(f"{heads['center']}pan=mono|c0=FC,ebur128=framelog=info[center]")
    if _want_vad:
        graph.append(f"{heads['vad']}aresample=16000,aformat=sample_fmts=s16:channel_layouts=mono[vad]")
    cmd += ["-filter_complex", ";".join(graph), "-map", "[full]", "-f", "null", "-"]
    if _want_center:
        cmd += ["-map", "[center]", "-f", "null", "-"]
    if _want_vad:
        cmd += ["-map", "[vad]", "-f", "s16le", "pipe:1"]
    _probe_t0 = time.time()
    _sem = semaphore or _LOUDNESS_PROBE_SEMAPHORE
    if semaphore_timeout is not None:
        if not _acquire_idle(_sem, timeout=semaphore_timeout):
            _elapsed = time.time() - _probe_t0
            _media_warning(
                "loudness_semaphore_timeout",
                "[LOUDNESS PROBE WINDOW] Gave up after %.1fs waiting for a free "
                "probe slot (limit %ss) at start_sec=%s: %s",
                _elapsed, semaphore_timeout, start_sec, os.path.basename(file_path),
            )
            return None, None, None, "", True
    else:
        _acquire_idle(_sem)
    try:
        _yield_to_live_playback("loudness probe")
        _probe_t0 = time.time()
        try:
            result = _heavy_run(
                cmd, capture_output=True,
                timeout=timeout, stdin=subprocess.DEVNULL
            )
        finally:
            _sem.release()
    except subprocess.TimeoutExpired:
        _elapsed = time.time() - _probe_t0
        _media_warning(
            "loudness_window_timeout",
            "[LOUDNESS PROBE WINDOW] Timeout after %.1fs (limit %ss) "
            "at start_sec=%s: %s",
            _elapsed, timeout, start_sec, os.path.basename(file_path),
        )
        _record_drive_op_latency(file_path, _elapsed * 1000.0, audio_sec=length_sec)
        return None, None, None, "", True
    _record_drive_op_latency(file_path, (time.time() - _probe_t0) * 1000.0, audio_sec=length_sec)
    stderr = result.stderr or ""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    try:
        instances = _parse_ebur128_log(stderr)
        full = next((inst for inst in instances.values() if inst["tpk"] is not None), None)
        if full is None and len(instances) == 1:
            full = next(iter(instances.values()))
        if full is None:
            return None, None, None, stderr, False
        blocks = [m for t, m in zip(full["t"], full["m"]) if t >= 0.4 - 1e-6]
        measured_i = _bs1770_integrated(blocks)
        if measured_i is None:
            measured_i = -70.0
        shorts = [v for t, v in zip(full["t"], full["s"]) if t >= 3.0 - 1e-6]
        measured_lra = _loudness_range(shorts)
        measured_tp = full["tpk"]
        if dialogue_out is not None and dialogue is not None:
            spoken, speech_seconds = None, 0.0
            if _method == "center":
                center = next((inst for inst in instances.values() if inst is not full), None)
                if center is not None:
                    spoken = _bs1770_integrated([m for t, m in zip(center["t"], center["m"]) if t >= 0.4 - 1e-6])
                    speech_seconds = float(length_sec or (center["t"][-1] if center["t"] else 0.0))
            elif _method == "subtitle":
                spoken, speech_seconds = _speech_block_loudness(full, dialogue.get("spans") or [],
                                                                 offset=float(start_sec or 0.0))
            elif _method == "detect":
                _spans = _detect_spans_in_pcm(result.stdout)
                if _spans is not None:
                    spoken, speech_seconds = _speech_block_loudness(full, _spans, offset=0.0)
            if spoken is not None and speech_seconds >= DIALOGUE_MIN_WINDOW_SECONDS and spoken > -70.0:
                dialogue_out["i"] = spoken
                dialogue_out["speech_seconds"] = speech_seconds
        return measured_i, measured_tp, measured_lra, stderr, False
    except Exception as e:
        _media_warning("loudness_parse_failed", "[LOUDNESS PROBE WINDOW] reading the loudness log of %s failed: %s",
                       os.path.basename(file_path), e)
        return None, None, None, stderr, False


def mono_mix_loudness(file_path, timeout=60, stream_index=None):
    """(two-sides loudness, one-speaker loudness, left alone, right alone) in LUFS of the whole file in one audio-only decode: the sound made two sides (a surround mix folded down), measured as it is, as left plus right halved, and each side by itself; None when it cannot be read."""
    import subprocess
    _stream = _scan_audio_stream_index(file_path) if stream_index is None else int(stream_index)
    graph = (f"[0:a:{_stream}]aformat=channel_layouts=stereo,asplit=4[s0][s1][s2][s3];"
             "[s0]ebur128=framelog=info:peak=true[full];"
             "[s1]pan=mono|c0=0.5*c0+0.5*c1,ebur128=framelog=info[mono];"
             "[s2]pan=mono|c0=c0,ebur128=framelog=info[left];"
             "[s3]pan=mono|c0=c1,ebur128=framelog=info[right]")
    cmd = [_resolve_ffmpeg_path(), "-nostdin", "-nostats", "-i", probe_target(file_path), "-filter_complex", graph,
           "-map", "[full]", "-f", "null", "-", "-map", "[mono]", "-f", "null", "-",
           "-map", "[left]", "-f", "null", "-", "-map", "[right]", "-f", "null", "-"]
    _sem = _LOUDNESS_PROBE_SEMAPHORE
    _acquire_idle(_sem)
    try:
        _yield_to_live_playback("one-speaker mix check")
        try:
            result = _heavy_run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        finally:
            _sem.release()
    except subprocess.TimeoutExpired:
        _media_warning("loudness_mono_timeout", "[LOUDNESS PROBE] the one-speaker mix check of %s ran past %ss", os.path.basename(file_path), timeout)
        return None
    stderr = result.stderr or ""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    instances = _parse_ebur128_log(stderr)
    # WARNING: the graph's four meters are numbered in the order they are written: the two sides as they are (the one with a true peak), the one-speaker mix, the left side, the right side.
    full = next((inst for inst in instances.values() if inst["tpk"] is not None), None)
    others = [instances[key] for key in sorted(instances, key=lambda k: int(k)) if instances[key] is not full]
    if full is None or len(others) < 3:
        # WARNING: owner 2026-12-27 (audit, logging rule 1): a helper that gives no answer writes its exit code and its own last error line.
        _media_warning("loudness_mono_no_answer", "[LOUDNESS PROBE] the one-speaker mix check of %s gave no answer: exit %s, %s",
                       failed_file_name(file_path), result.returncode, _helper_said(result))
        return None

    def _integrated(inst):
        value = _bs1770_integrated([m for t, m in zip(inst["t"], inst["m"]) if t >= 0.4 - 1e-6])
        return -70.0 if value is None else value
    return _integrated(full), _integrated(others[0]), _integrated(others[1]), _integrated(others[2])


def mono_mix_cancels(levels):
    """True when (two-sides, one-speaker, ...) loudness says the sound is there on its two sides but cancels in one speaker: the sides are louder than silent and the one-speaker mix is at least LOUDNESS_MONO_CANCEL_LU quieter."""
    if not levels:
        return False
    full_i, mono_i = levels[0], levels[1]
    return full_i > LOUDNESS_SILENT_LUFS and (full_i - mono_i) >= LOUDNESS_MONO_CANCEL_LU


def one_sided(levels):
    """"left" or "right" when mono_mix_loudness's levels say the sound is on that side only (the other at least LOUDNESS_ONE_SIDE_LU quieter, the loud one louder than silent), else None."""
    # WARNING: owner 2026-12-24 ("ive always had issues with no audio in the app for this commercial"): 90s Commercials - S01.E38 has its sound in the right channel only, so a PC whose speakers give the left side heard nothing.
    if not levels or len(levels) < 4:
        return None
    left, right = levels[2], levels[3]
    if max(left, right) <= LOUDNESS_SILENT_LUFS or abs(left - right) < LOUDNESS_ONE_SIDE_LU:
        return None
    return "left" if left > right else "right"


def note_audio_one_side(file_path, side):
    """Keeps in the file's library record which side its sound is on (one_sided), or that it is on both (None)."""
    try:
        import media_library as _ml
        lib = _ml.shared_probe_library()
        key = lib.keys.resolve(file_path)
        if key:
            lib.library.upsert_fields(key, audio_one_side=side or "")
    except Exception as note_error:
        _log_swallowed("note_audio_one_side: %s" % os.path.basename(str(file_path)), note_error)


def _combine_lufs_readings(readings):
    import math
    if not readings:
        return None
    powers = [10 ** (r / 10.0) for r in readings]
    avg_power = sum(powers) / len(powers)
    return 10 * math.log10(avg_power) if avg_power > 0 else -70.0


def _combine_true_peak_readings(tp_readings):
    if not tp_readings:
        return None
    return max(tp_readings)


# ============================================================================
# SECTION: Loudness scanning & gain
# ============================================================================


# WARNING: the fallback number below must match LOUDNESS_WINDOW_DISAGREE_LU in performance_governor.py; it is used only when that module fails to import.
LOUDNESS_WINDOW_DISAGREE_LU = _perf_governor.LOUDNESS_WINDOW_DISAGREE_LU if _perf_governor is not None else 3.0


# WARNING: the fallback number below must match LOUDNESS_WIDE_LRA_FLAG_LU in performance_governor.py; it is used only when that module fails to import.
LOUDNESS_WIDE_LRA_FLAG_LU = _perf_governor.LOUDNESS_WIDE_LRA_FLAG_LU if _perf_governor is not None else 15.0

# WARNING: the fallback numbers must match LOUDNESS_SCAN_* and GAIN_CHECK_* in performance_governor.py; they are used only when that module fails to import.
LOUDNESS_SCAN_WINDOW_SECONDS = _perf_governor.LOUDNESS_SCAN_WINDOW_SECONDS if _perf_governor is not None else 60.0
LOUDNESS_SCAN_WHOLE_FILE_MAX_SECONDS = _perf_governor.LOUDNESS_SCAN_WHOLE_FILE_MAX_SECONDS if _perf_governor is not None else 180.0
GAIN_CHECK_DRASTIC_DB = _perf_governor.GAIN_CHECK_DRASTIC_DB if _perf_governor is not None else 4.0
GAIN_CHECK_DRASTIC_EXTRA_BATCHES = _perf_governor.GAIN_CHECK_DRASTIC_EXTRA_BATCHES if _perf_governor is not None else 2
GAIN_CHECK_NEIGHBOR_DB = _perf_governor.GAIN_CHECK_NEIGHBOR_DB if _perf_governor is not None else 3.0
GAIN_CHECK_BUNDLE_MIN_SCANNED = _perf_governor.GAIN_CHECK_BUNDLE_MIN_SCANNED if _perf_governor is not None else 4
GAIN_CHECK_RECHECK_EXTRA_BATCHES = _perf_governor.GAIN_CHECK_RECHECK_EXTRA_BATCHES if _perf_governor is not None else 2
GAIN_CHECK_EXTRA_BATCH_WINDOWS = _perf_governor.GAIN_CHECK_EXTRA_BATCH_WINDOWS if _perf_governor is not None else 3
GAIN_CHECK_MAX_OVERLAP = _perf_governor.GAIN_CHECK_MAX_OVERLAP if _perf_governor is not None else 0.5
LOUDNESS_SCAN_WINDOW_COUNTS = _perf_governor.LOUDNESS_SCAN_WINDOW_COUNTS if _perf_governor is not None else ((600.0, 3), (1500.0, 4), (3600.0, 5), (5400.0, 6), (9000.0, 7), (None, 9))
LOUDNESS_SCAN_EARLY_STOP_WINDOWS = _perf_governor.LOUDNESS_SCAN_EARLY_STOP_WINDOWS if _perf_governor is not None else 3
LOUDNESS_SCAN_EARLY_STOP_LU = _perf_governor.LOUDNESS_SCAN_EARLY_STOP_LU if _perf_governor is not None else 1.5
LOUDNESS_WHOLE_FILE_PEAK_CHECK = _perf_governor.LOUDNESS_WHOLE_FILE_PEAK_CHECK if _perf_governor is not None else False


def _scan_window_count(duration_sec):
    """How many sample windows a file of this length gets from LOUDNESS_SCAN_WINDOW_COUNTS."""
    for longest, count in LOUDNESS_SCAN_WINDOW_COUNTS:
        if longest is None or duration_sec <= longest:
            return int(count)
    return int(LOUDNESS_SCAN_WINDOW_COUNTS[-1][1])


def _early_stop_order(count):
    """The order a first scan reads its windows in so it can stop early: the middle, the start and the end first, then the rest each as far from the ones read as possible."""
    if count <= 0:
        return []
    order = []
    for index in (count // 2, 0, count - 1):
        if index not in order:
            order.append(index)
    rest = [i for i in range(count) if i not in order]
    while rest:
        best = max(rest, key=lambda i: (min(abs(i - j) for j in order), -abs(i - count // 2)))
        order.append(best)
        rest.remove(best)
    return order


def _lufs_scan_window(duration_sec):
    """Return (start_sec, length_sec) covering the whole file."""
    return 0.0, duration_sec


def _reconcile_lufs_readings(pass_readings):
    """Reconcile window readings into one file-level LUFS basis: the largest group of readings within LOUDNESS_WINDOW_DISAGREE_LU of one another is power-averaged (the quieter group when two groups tie), or the quietest reading when no two agree."""
    readings = [float(r) for r in pass_readings]
    if not readings:
        return None
    if len(readings) == 1:
        return readings[0]
    best = None
    for anchor in readings:
        group = [r for r in readings if abs(r - anchor) <= LOUDNESS_WINDOW_DISAGREE_LU]
        if (best is None or len(group) > len(best)
                or (len(group) == len(best) and sum(group) / len(group) < sum(best) / len(best))):
            best = group
    if len(best) >= 2:
        return _combine_lufs_readings(best)
    return min(readings)


def _standard_window_centers(duration_sec):
    """The places, as fractions of the file, of a first scan's windows: evenly spaced, each in the middle of its own equal share of the file, as many as LOUDNESS_SCAN_WINDOW_COUNTS gives for its length."""
    count = _scan_window_count(duration_sec)
    return tuple(round((i + 0.5) / count, 4) for i in range(count))


def _extra_window_centers(duration_sec, existing_centers, count, place_ok=None):
    """The places, as fractions of the file, for up to count more windows: each as far from every window already scanned or chosen as the file allows, never overlapping one by more than GAIN_CHECK_MAX_OVERLAP of a window, and never outside the stretch of the file the first scan's windows span; fewer come back when the file has no more room."""
    if not duration_sec or duration_sec <= 0:
        return []
    length = min(LOUDNESS_SCAN_WINDOW_SECONDS, duration_sec)
    min_gap = length * (1.0 - GAIN_CHECK_MAX_OVERLAP)
    spread = _standard_window_centers(duration_sec)
    low = max(length / 2.0, duration_sec * spread[0])
    high = min(duration_sec - length / 2.0, duration_sec * spread[-1])
    if high < low:
        return []
    taken = [float(c) * duration_sec for c in existing_centers]
    step = max(1.0, length / 30.0)
    chosen = []
    for _ in range(count):
        best = None
        place = low
        while place <= high + 1e-9:
            gap = min((abs(place - t) for t in taken), default=duration_sec)
            if gap >= min_gap - 1e-9 and (place_ok is None or place_ok(place)):
                if (best is None or gap > best[0] + 1e-9
                        or (abs(gap - best[0]) <= 1e-9 and abs(place - duration_sec / 2.0) < abs(best[1] - duration_sec / 2.0))):
                    best = (gap, place)
            place += step
        if best is None:
            break
        taken.append(best[1])
        chosen.append(best[1])
    return sorted(round(c / duration_sec, 4) for c in chosen)


# ============================================================================
# SECTION: Dialogue loudness basis
# ============================================================================

# WARNING: the fallback numbers below must match DIALOGUE_MIN_WINDOW_SECONDS, DIALOGUE_MIN_WINDOWS, DIALOGUE_MERGE_GAP_SECONDS, DIALOGUE_HEADER_TIMEOUT_SECONDS, DIALOGUE_EXTRACT_TIMEOUT_SECONDS, DIALOGUE_SUBTITLE_MAX_BYTES, DIALOGUE_CACHE_SECONDS, DIALOGUE_CACHE_MAX_ENTRIES in performance_governor.py; they are used only when that module fails to import.
DIALOGUE_MIN_WINDOW_SECONDS = _perf_governor.DIALOGUE_MIN_WINDOW_SECONDS if _perf_governor is not None else 8.0
DIALOGUE_MIN_WINDOWS = _perf_governor.DIALOGUE_MIN_WINDOWS if _perf_governor is not None else 2
DIALOGUE_MERGE_GAP_SECONDS = _perf_governor.DIALOGUE_MERGE_GAP_SECONDS if _perf_governor is not None else 0.5
DIALOGUE_HEADER_TIMEOUT_SECONDS = _perf_governor.DIALOGUE_HEADER_TIMEOUT_SECONDS if _perf_governor is not None else 30.0
DIALOGUE_EXTRACT_TIMEOUT_SECONDS = _perf_governor.DIALOGUE_EXTRACT_TIMEOUT_SECONDS if _perf_governor is not None else 180.0
DIALOGUE_SUBTITLE_MAX_BYTES = _perf_governor.DIALOGUE_SUBTITLE_MAX_BYTES if _perf_governor is not None else 8 * 1024 * 1024
DIALOGUE_CACHE_SECONDS = _perf_governor.DIALOGUE_CACHE_SECONDS if _perf_governor is not None else 600.0
DIALOGUE_CACHE_MAX_ENTRIES = _perf_governor.DIALOGUE_CACHE_MAX_ENTRIES if _perf_governor is not None else 64
DIALOGUE_SUBTITLE_EXTENSIONS = (".srt", ".ass", ".ssa", ".vtt")
DIALOGUE_TEXT_SUBTITLE_CODECS = ("subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text")

_SUBTITLE_ARROW_RE = re.compile(r"^\s*((?:\d+:)?\d+:\d+[,.]\d+)\s*-->\s*((?:\d+:)?\d+:\d+[,.]\d+)")
_SUBTITLE_TAG_RE = re.compile(r"<[^>]*>|\{[^}]*\}")
_SUBTITLE_NON_SPEECH_LINE_RE = re.compile(r"[\[\(].*[\]\)]:?")
_SUBTITLE_STREAM_RE = re.compile(r"Stream #\d+:(\d+)(?:\[[^\]]*\])?(?:\(([^)]*)\))?[^\n]*?: Subtitle: (\w+)([^\n]*)")
_AUDIO_STREAM_RE = re.compile(r"Stream #\d+:\d+[^\n]*?: Audio: ([^\n]*)")
_CENTER_LAYOUT_RE = re.compile(r"(?:^|,\s)(?:3\.0|3\.1|4\.0|4\.1|5\.0|5\.1|6\.0|6\.1|7\.0|7\.1|surround)(?:\((?:side|wide)\))?(?=,|\s|$)")

_dialogue_basis_cache = {}
_dialogue_basis_cache_lock = threading.Lock()


def _subtitle_time_seconds(text):
    """Seconds for a subtitle time such as 00:01:02,500 or 0:01:02.50."""
    seconds = 0.0
    for part in text.strip().replace(",", ".").split(":"):
        seconds = seconds * 60.0 + float(part)
    return seconds


def _subtitle_cue_is_speech(text):
    """False for a cue that holds only sound descriptions such as [door slams] or (music) or song marks, which are not people talking."""
    cleaned = _SUBTITLE_TAG_RE.sub("", text.replace("\\N", "\n").replace("\\n", "\n")).strip()
    if not cleaned or "\u266a" in cleaned or "\u266b" in cleaned:
        return False
    lines = [line.strip().lstrip("-\u2013 ").strip() for line in cleaned.split("\n")]
    lines = [line for line in lines if line]
    return bool(lines) and not all(_SUBTITLE_NON_SPEECH_LINE_RE.fullmatch(line) for line in lines)


def _merge_speech_spans(spans):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + DIALOGUE_MERGE_GAP_SECONDS:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _parse_subtitle_spans(text):
    """The stretches of speech, as (start_sec, end_sec) pairs in order, from SubRip, WebVTT or ASS/SSA subtitle text; sound-description cues are left out and cues close together are joined."""
    if not text:
        return []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    spans = []
    index = 0
    while index < len(lines):
        line = lines[index]
        arrow = _SUBTITLE_ARROW_RE.match(line)
        if arrow:
            body = []
            index += 1
            while index < len(lines) and lines[index].strip():
                body.append(lines[index])
                index += 1
            start, end = _subtitle_time_seconds(arrow.group(1)), _subtitle_time_seconds(arrow.group(2))
            if end > start and _subtitle_cue_is_speech("\n".join(body)):
                spans.append((start, end))
            continue
        if line.startswith("Dialogue:"):
            fields = line[len("Dialogue:"):].split(",", 9)
            if len(fields) == 10:
                try:
                    start, end = _subtitle_time_seconds(fields[1]), _subtitle_time_seconds(fields[2])
                except ValueError as _swallowed_error:
                    _log_swallowed("_parse_subtitle_spans: start, end = (_subtitle_time_seconds(fields[1]), _subtitle_time_sec...", _swallowed_error)
                    start = end = 0.0
                if end > start and _subtitle_cue_is_speech(fields[9]):
                    spans.append((start, end))
        index += 1
    return _merge_speech_spans(spans)


def _span_overlap(spans, begin, finish):
    """Seconds of speech between begin and finish."""
    return sum(max(0.0, min(end, finish) - max(start, begin)) for start, end in spans)


def _dialogue_window_centers(duration_sec, spans):
    """The places, as fractions of the file, of the sample windows for a subtitled file: the same count as the standard windows, each placed where its own equal share of the file has the most speech; a share with less than DIALOGUE_MIN_WINDOW_SECONDS of speech gets no window."""
    if not duration_sec or duration_sec <= 0:
        return []
    count = _scan_window_count(duration_sec)
    length = min(LOUDNESS_SCAN_WINDOW_SECONDS, duration_sec)
    max_start = max(0.0, duration_sec - length)
    share = duration_sec / count
    step = max(1.0, length / 12.0)
    centers = []
    for i in range(count):
        low = min(i * share + length / 2.0, (i + 0.5) * share)
        high = max(low, (i + 1) * share - length / 2.0)
        best = None
        place = low
        while place <= high + 1e-9:
            start = max(0.0, min(place - length / 2.0, max_start))
            amount = _span_overlap(spans, start, start + length)
            if best is None or amount > best[0] + 1e-9:
                best = (amount, place)
            place += step
        if best is not None and best[0] >= DIALOGUE_MIN_WINDOW_SECONDS:
            centers.append(round(best[1] / duration_sec, 4))
    return centers


def _dialogue_spans_usable(spans, duration_sec):
    """True when the speech in spans is enough to measure a file of this length on: DIALOGUE_MIN_WINDOWS windows with enough speech, or for a file scanned whole enough speech in total."""
    if not spans:
        return False
    if duration_sec and duration_sec > LOUDNESS_SCAN_WHOLE_FILE_MAX_SECONDS:
        return len(_dialogue_window_centers(duration_sec, spans)) >= DIALOGUE_MIN_WINDOWS
    return _span_overlap(spans, 0.0, duration_sec if duration_sec else float("inf")) >= DIALOGUE_MIN_WINDOW_SECONDS


def _dialogue_place_ok(dialogue, duration_sec):
    """A test for extra windows: True for a window centre with enough speech around it; None when every place is fine."""
    if dialogue is None or dialogue.get("method") != "subtitle" or not duration_sec:
        return None
    length = min(LOUDNESS_SCAN_WINDOW_SECONDS, duration_sec)
    max_start = max(0.0, duration_sec - length)
    spans = dialogue["spans"]

    def _ok(place):
        start = max(0.0, min(place - length / 2.0, max_start))
        return _span_overlap(spans, start, start + length) >= DIALOGUE_MIN_WINDOW_SECONDS
    return _ok


def _file_lufs_basis(values, dialogue):
    """One file-level loudness from window readings: dialogue readings are all power-averaged (every window already holds only speech), whole-mix readings are reconciled so a stray window is outvoted."""
    if not values:
        return None
    if dialogue is not None:
        return _combine_lufs_readings(values)
    return _reconcile_lufs_readings(values)


def _dialogue_basis_label(dialogue):
    if dialogue is None:
        return "full mix"
    if dialogue.get("method") == "center":
        return "center channel"
    if dialogue.get("method") == "detect" or dialogue.get("label") == "speech detection":
        return "speech detection"
    return f"subtitles ({dialogue.get('label', '')})"


def _paired_subtitle_paths(file_path):
    """Subtitle files that sit next to the media file and carry its name (Show.srt, Show.en.srt), best first: not forced, exact name, English."""
    folder, name = os.path.split(file_path)
    stem = os.path.splitext(name)[0].lower()
    if _on_server_share(file_path):
        # WARNING: owner 2026-11-30 ("audit anything still using the share"): a server's folder is never listed over the share; the caption file the server names beside the file is the one paired subtitle.
        try:
            import server_remote_files as _srf
            _told = _srf.server_caption_file(file_path)
        except Exception as _swallowed_error:
            _log_swallowed("_paired_subtitle_paths: the server's caption file note", _swallowed_error)
            _told = None
        entries = [os.path.basename(_told)] if _told else []
    else:
        try:
            entries = os.listdir(folder or ".")
        except OSError as _swallowed_error:
            _log_swallowed("_paired_subtitle_paths: entries = os.listdir(folder or '.')", _swallowed_error)
            return []
    found = []
    for entry in entries:
        base, extension = os.path.splitext(entry)
        if extension.lower() not in DIALOGUE_SUBTITLE_EXTENSIONS:
            continue
        base = base.lower()
        if base != stem and not base.startswith(stem + "."):
            continue
        tag = base[len(stem):]
        found.append((("forced" in tag or "signs" in tag), base != stem,
                      not any(mark in tag for mark in (".en", "eng")), entry))
    found.sort()
    return [os.path.join(folder, item[3]) for item in found]


def _read_subtitle_text(path):
    try:
        return read_text_file(path, DIALOGUE_SUBTITLE_MAX_BYTES)
    except ValueError as _caught:
        _log_swallowed("_read_subtitle_text: return read_text_file(path, DIALOGUE_SUBTITLE_MAX_BYTES)", _caught)
        return ""
    except OSError as _swallowed_error:
        _log_swallowed("_read_subtitle_text: if os.path.getsize(path) > DIALOGUE_SUBTITLE_MAX_BYTES:", _swallowed_error)
        return ""


def _embedded_text_subtitle_stream(header_text):
    """The stream number of the best text subtitle stream inside the file (not forced, English, default first), or None; picture subtitles such as PGS are never used."""
    best = None
    for match in _SUBTITLE_STREAM_RE.finditer(header_text or ""):
        index = int(match.group(1))
        language = (match.group(2) or "").lower()
        codec = match.group(3).lower()
        rest = match.group(4).lower()
        if codec not in DIALOGUE_TEXT_SUBTITLE_CODECS:
            continue
        key = ("(forced)" in rest, language not in ("eng", "en"), "(default)" not in rest, index)
        if best is None or key < best[0]:
            best = (key, index)
    return None if best is None else best[1]


def _header_has_center_channel(header_text, stream_position=0):
    """True when the file's audio stream at stream_position (0 = first) has a front-centre channel (a 3.0, 4.0, 5.1, 7.1 or similar layout)."""
    matches = list(_AUDIO_STREAM_RE.finditer(header_text or ""))
    if not matches:
        return False
    match = matches[stream_position] if 0 <= stream_position < len(matches) else matches[0]
    return bool(_CENTER_LAYOUT_RE.search(match.group(1)))


def _dialogue_header_text(file_path):
    """(ffmpeg's stream listing for the file, timed_out)."""
    try:
        with _fast_disk_io_slot(f"dialogue_probe({os.path.basename(file_path)})"):
            result = _heavy_run(
                [_resolve_ffmpeg_path(), "-nostdin", "-hide_banner", "-i", probe_target(file_path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=DIALOGUE_HEADER_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as _swallowed_error:
        _log_swallowed("_dialogue_header_text: with _fast_disk_io_slot(f'dialogue_probe({os.path.basename(file_pat...", _swallowed_error)
        return "", True
    return result.stderr or "", False


def _extract_embedded_subtitle_text(file_path, stream_index, semaphore=None, semaphore_timeout=None):
    """(the subtitle text of one text stream inside the file as SubRip, timed_out)."""
    _prio = semaphore is _LOUDNESS_PRIORITY_SEMAPHORE or semaphore is _LOUDNESS_PARALLEL_SEMAPHORE
    with _gov_gate("loudness_and_bake", priority=_prio, timeout=semaphore_timeout,
                   label=f"subtitle_read({os.path.basename(file_path)})") as _admitted:
        if not _admitted:
            return "", True
        _yield_to_live_playback("subtitle read")
        try:
            result = _heavy_run(
                [_resolve_ffmpeg_path(), "-nostdin", "-hide_banner", "-v", "error", "-i", probe_target(file_path),
                 "-map", f"0:{int(stream_index)}", "-f", "srt", "-"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=DIALOGUE_EXTRACT_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            _media_warning(
                "dialogue_subtitle_timeout",
                "[LOUDNESS PROBE] Timed out reading the subtitle stream of %s",
                os.path.basename(file_path),
            )
            return "", True
    if result.returncode != 0:
        log.warning("[LOUDNESS PROBE] ffmpeg could not read subtitle stream %s of %s (exit %s): %s",
                    stream_index, failed_file_name(file_path), result.returncode, _helper_said(result))
    return result.stdout or "", False


def _detect_spans_in_pcm(pcm):
    """Speech spans (seconds from the start of the window) found by the voice detector of the already loaded caption model in 16 kHz mono 16-bit samples read from the loudness decode of the same window; None when there is nothing to listen to or no usable model."""
    model = _speech_listener() if pcm else None
    if model is None:
        return None
    try:
        import numpy as _np
        audio = _np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype=_np.int16).astype(_np.float32) / 32768.0
        found = model.speech_spans(audio, _ASR_VAD_THRESHOLD, _ASR_VAD_PARAMETERS["min_silence_duration_ms"], _ASR_VAD_MIN_SPEECH_MS)
        return [(sp["start"] / 16000.0, sp["end"] / 16000.0) for sp in found]
    except Exception as e:
        log.warning("[LOUDNESS BASIS] speech detection in a loudness window failed: %s", e)
        return None


def _resolve_dialogue_basis(file_path, duration_sec=None, semaphore=None, semaphore_timeout=None):
    """(dialogue, timed_out): how to measure this file's dialogue loudness, tried in this order: the speech timing of a paired subtitle file, of a text subtitle stream inside the file, then the front-centre channel of the audio track that plays; dialogue is None when none is usable and the whole mix is measured. Never uses the player's subtitle setup. A timed-out read gives timed_out True so the scan is not saved under the wrong method."""
    if not file_path:
        return None, False
    try:
        if duration_sec is None:
            duration_sec = _probe_duration_seconds_fast(file_path)
            if duration_sec and _duration_looks_implausible(file_path, duration_sec):
                duration_sec = None
        try:
            _mtime, _size = file_stat_key(file_path)
            _key = (os.path.normpath(os.path.abspath(file_path)), int(_mtime * 1e9), _size)
        except OSError as _swallowed_error:
            _log_swallowed("_resolve_dialogue_basis: _stat = os.stat(file_path)", _swallowed_error)
            _key = None
        if _key is not None:
            with _dialogue_basis_cache_lock:
                _hit = _dialogue_basis_cache.get(_key)
            if _hit is not None and time.time() - _hit[0] < DIALOGUE_CACHE_SECONDS:
                return _hit[1], False
        header, timed_out = _dialogue_header_text(file_path)
        if timed_out:
            return None, True
        sources = [("paired " + os.path.basename(path), "file", path) for path in _paired_subtitle_paths(file_path)]
        _stream = _embedded_text_subtitle_stream(header)
        if _stream is not None:
            sources.append((f"embedded stream {_stream}", "stream", _stream))
        _made_srt = _asr_paths(file_path)[0]
        if os.path.isfile(_made_srt):
            # WARNING: owner 2026-11-15: captions this program already made with faster-whisper for the file show where the speech is, so a PC with no subtitle file measures the same speech places as a PC that has one; reading the file costs nothing, and the center channel stays the last resort.
            sources.append(("captions made by the program", "file", _made_srt))
        dialogue = None
        _tried = []
        for label, kind, reference in sources:
            if kind == "file":
                text = _read_subtitle_text(reference)
            else:
                text, timed_out = _extract_embedded_subtitle_text(
                    file_path, reference, semaphore=semaphore, semaphore_timeout=semaphore_timeout)
                if timed_out:
                    return None, True
            spans = _parse_subtitle_spans(text)
            _tried.append("%s: %d characters read, %d speech span(s)" % (label, len(text or ""), len(spans or [])))
            if _dialogue_spans_usable(spans, duration_sec):
                dialogue = {"method": "subtitle", "spans": spans, "label": label}
                break
        _subtitle_notes = list(_tried)
        if dialogue is None:
            _model = _speech_listener()
            if _model is not None:
                # WARNING: speech detection is measured inside the loudness windows themselves (method "detect"), never as a pass of its own.
                dialogue = {"method": "detect", "label": "speech detection"}
                log.info("[LOUDNESS BASIS] %s: no subtitle speech places, so each loudness window also listens for speech with the caption model's voice detector", os.path.basename(file_path))
            else:
                _tried.append("speech detection: the caption model could not be loaded here (memory, crash lock or not installed)")
        if dialogue is None:
            log.info("[LOUDNESS BASIS] %s: no speech places were found (%s), so the center channel or the whole mix is measured", os.path.basename(file_path),
                     "; ".join(_tried) if _subtitle_notes else "no subtitle file or text stream; " + "; ".join(_tried))
        if dialogue is None and _header_has_center_channel(header, _scan_audio_stream_index(file_path, header)):
            dialogue = {"method": "center", "label": "center channel"}
        if _key is not None:
            with _dialogue_basis_cache_lock:
                if len(_dialogue_basis_cache) >= DIALOGUE_CACHE_MAX_ENTRIES:
                    _dialogue_basis_cache.pop(next(iter(_dialogue_basis_cache)))
                _dialogue_basis_cache[_key] = (time.time(), dialogue)
        return dialogue, False
    except Exception as _swallowed_error:
        _log_swallowed("_resolve_dialogue_basis", _swallowed_error)
        return None, False


def _lufs_sample_windows(duration_sec, centers=None):
    """Return the (start_sec, length_sec) sample windows for a file at the given centers (the evenly spaced standard ones when none), or None when the whole file is scanned."""
    if not duration_sec or duration_sec <= LOUDNESS_SCAN_WHOLE_FILE_MAX_SECONDS:
        return None
    length = min(LOUDNESS_SCAN_WINDOW_SECONDS, duration_sec)
    max_start = max(0.0, duration_sec - length)
    return [(max(0.0, min(duration_sec * frac - length / 2.0, max_start)), length)
            for frac in (_standard_window_centers(duration_sec) if centers is None else centers)]


def _sample_lufs_readings(file_path, target_lufs, semaphore=None, chunk_timeout=180, semaphore_timeout=None,
                          parallel_windows=False, duration_out=None, centers=None, known_duration=None,
                          window_out=None, dialogue=None, method_out=None, stream_index=None):
    """Measure a file and return one file-level loudness basis; parallel_windows runs all sample windows at once, duration_out receives the length measured for the scan as "duration_sec", centers puts the sample windows at other places in the file, known_duration skips measuring the length again, and window_out receives one (place in the file as a fraction, LUFS) pair per window that returned a reading. dialogue (from _resolve_dialogue_basis) measures each window on dialogue only while true peak and range still come from the whole mix; method_out receives "method" as "dialogue" or "full" for what the readings are. When centers is given with dialogue, a window with no dialogue reading is left out rather than replaced by a whole-mix reading."""
    duration_sec = known_duration if known_duration else _probe_duration_seconds_fast(file_path)
    if (duration_out is not None and duration_sec and duration_sec > 0
            and not _duration_looks_implausible(file_path, duration_sec)):
        duration_out["duration_sec"] = float(duration_sec)
    readings = []
    tp_readings = []
    lra_readings = []
    stderr_for_stream_checks = ""
    any_timeout = False

    _centers = centers
    if (dialogue is not None and dialogue.get("method") == "subtitle" and centers is None
            and duration_sec and duration_sec > LOUDNESS_SCAN_WHOLE_FILE_MAX_SECONDS):
        _centers = _dialogue_window_centers(duration_sec, dialogue["spans"]) or None
    windows = _lufs_sample_windows(duration_sec, _centers)
    if windows is None:
        if centers is not None:
            return readings, tp_readings, lra_readings, stderr_for_stream_checks, any_timeout
        if duration_sec:
            start, length = _lufs_scan_window(duration_sec)
        else:
            start, length = None, None
        _whole_length = None if length is None else max(1.0, length)
        _whole_dialogue = {}
        m_i, m_tp, m_lra, stderr_for_stream_checks, timed_out = _lufs_window_ffmpeg(
            file_path, target_lufs, start_sec=start,
            length_sec=_whole_length, timeout=chunk_timeout,
            semaphore=semaphore, semaphore_timeout=semaphore_timeout,
            dialogue=dialogue, dialogue_out=_whole_dialogue, stream_index=stream_index)
        any_timeout = timed_out
        _spoken_i = _whole_dialogue.get("i") if (dialogue is not None and m_i is not None) else None
        if method_out is not None:
            method_out["method"] = "dialogue" if _spoken_i is not None else "full"
        if _spoken_i is not None:
            readings.append(_spoken_i)
        elif m_i is not None:
            readings.append(m_i)
        if m_tp is not None:
            tp_readings.append(m_tp)
        if m_lra is not None:
            lra_readings.append(m_lra)
        return readings, tp_readings, lra_readings, stderr_for_stream_checks, any_timeout
    if not windows:
        return readings, tp_readings, lra_readings, stderr_for_stream_checks, any_timeout
    places = _standard_window_centers(duration_sec) if _centers is None else _centers

    def _one(window):
        _window_semaphore = _LOUDNESS_PARALLEL_SEMAPHORE if parallel_windows else semaphore
        _spoken_out = {}
        _full = _lufs_window_ffmpeg(
            file_path, target_lufs, start_sec=float(window[0]), length_sec=max(1.0, window[1]),
            timeout=chunk_timeout, semaphore=_window_semaphore, semaphore_timeout=semaphore_timeout,
            dialogue=dialogue, dialogue_out=_spoken_out, stream_index=stream_index)
        return _full, (_spoken_out.get("i") if dialogue is not None else None)

    if parallel_windows:
        # WARNING: at most as many windows at once as the PC's mode affords threads; all at once ran 8 ffmpeg seeks on a 4-core PC.
        _window_workers = _perf_governor.loudness_parallel_windows(len(windows)) if _perf_governor is not None else len(windows)
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=_window_workers, thread_name_prefix="loud-win") as pool:
            results = list(enumerate(pool.map(_one, windows)))
    elif centers is None and len(windows) > LOUDNESS_SCAN_EARLY_STOP_WINDOWS:
        results = []
        _agree = []
        for _index in _early_stop_order(len(windows)):
            _res = _one(windows[_index])
            results.append((_index, _res))
            _value = _res[1] if (dialogue is not None and _res[1] is not None) else (_res[0][0] if dialogue is None else None)
            if _value is not None:
                _agree.append(_value)
            if (len(_agree) >= LOUDNESS_SCAN_EARLY_STOP_WINDOWS
                    and max(_agree) - min(_agree) <= LOUDNESS_SCAN_EARLY_STOP_LU):
                if len(results) < len(windows):
                    log.info("[LOUDNESS PROBE] %s: %d of %d windows agree within %.1f LU, the rest are skipped",
                             os.path.basename(file_path), len(_agree), len(windows), LOUDNESS_SCAN_EARLY_STOP_LU)
                break
        results.sort(key=lambda it: it[0])
    else:
        results = [(i, _one(w)) for i, w in enumerate(windows)]

    pass_readings = []
    full_places = []
    spoken_readings = []
    spoken_places = []
    timeouts = []
    for index, ((m_i, m_tp, m_lra, chunk_stderr, timed_out), spoken_i) in results:
        if not stderr_for_stream_checks and chunk_stderr:
            stderr_for_stream_checks = chunk_stderr
        timeouts.append(timed_out)
        if m_i is not None:
            pass_readings.append(m_i)
            full_places.append((float(places[index]), float(m_i)))
        if spoken_i is not None:
            spoken_readings.append(spoken_i)
            spoken_places.append((float(places[index]), float(spoken_i)))
        if m_tp is not None:
            tp_readings.append(m_tp)
        if m_lra is not None:
            lra_readings.append(m_lra)
    any_timeout = all(timeouts) if timeouts else False
    _use_spoken = dialogue is not None and bool(spoken_readings)
    if dialogue is not None and not _use_spoken and centers is not None:
        pass_readings, full_places = [], []
    if method_out is not None:
        method_out["method"] = "dialogue" if _use_spoken else "full"
    if window_out is not None:
        window_out.extend(spoken_places if _use_spoken else full_places)
    _basis = _file_lufs_basis(spoken_readings if _use_spoken else pass_readings, dialogue if _use_spoken else None)
    if _basis is not None:
        readings.append(_basis)
    return readings, tp_readings, lra_readings, stderr_for_stream_checks, any_timeout


def _extra_scan_windows(file_path, target_lufs, duration_sec, windows, batches, batch_windows, semaphore=None,
                        chunk_timeout=180, semaphore_timeout=None, parallel_windows=False, dialogue=None):
    """Scans up to `batches` more batches of `batch_windows` windows, each batch placed away from every window already scanned (and, with dialogue, only where there is enough speech); windows (a list of (place, LUFS) pairs) is extended in place; returns (true_peaks, ranges, batches_done, batches_placed), a batch counting as placed when the file had room for at least one window of it and as done when every window placed returned a reading."""
    tp_all, lra_all = [], []
    done = 0
    placed = 0
    place_ok = _dialogue_place_ok(dialogue, duration_sec)
    for _ in range(batches):
        centers = _extra_window_centers(duration_sec, [c for c, _v in windows], batch_windows, place_ok=place_ok)
        if not centers:
            break
        placed += 1
        batch = []
        _readings, tp_readings, lra_readings, _stderr, _timed_out = _sample_lufs_readings(
            file_path, target_lufs, semaphore=semaphore, chunk_timeout=chunk_timeout,
            semaphore_timeout=semaphore_timeout, parallel_windows=parallel_windows,
            centers=centers, known_duration=duration_sec, window_out=batch, dialogue=dialogue)
        windows.extend(batch)
        tp_all.extend(tp_readings)
        lra_all.extend(lra_readings)
        if len(batch) == len(centers):
            done += 1
    return tp_all, lra_all, done, placed


_track_gains_sink = {"fn": None}


def set_track_gains_sink(fn):
    """Lets the main script keep the gain of every audio track of a file: fn(norm_path, primary_track, {track: gain}) is called once a file's other tracks are scanned."""
    _track_gains_sink["fn"] = fn


def _dialogue_for_stream(file_path, base, header, stream, duration_sec, music):
    """How to measure the dialogue of one audio track: subtitle timing is shared by every track; the centre channel is decided for this track."""
    if music:
        return None
    if base is not None and base.get("method") in ("subtitle", "detect"):
        return base
    if _header_has_center_channel(header, stream):
        return {"method": "center", "label": "center channel"}
    return None


def _scan_other_audio_tracks(file_path, target_lufs, primary, primary_gain, base_dialogue, duration_sec, music,
                             gain_offset_db, attenuation_floor, ceiling, semaphore=None, chunk_timeout=180,
                             semaphore_timeout=None):
    """Scans every audio track of a file other than the one its gain was measured on, the same way, and hands {track: gain} to the main script so a switched track already has its gain; a file with one track does nothing."""
    try:
        header = _scan_header_text(file_path)
        streams = _scan_audio_streams(header)
        if len(streams) < 2:
            return
        gains = {int(primary): float(primary_gain)}
        for stream in range(len(streams)):
            if stream == primary:
                continue
            dialogue = _dialogue_for_stream(file_path, base_dialogue, header, stream, duration_sec, music)
            readings, tp_readings, _lra, _stderr, timed_out = _sample_lufs_readings(
                file_path, target_lufs, semaphore=semaphore, chunk_timeout=chunk_timeout,
                semaphore_timeout=semaphore_timeout, known_duration=duration_sec, dialogue=dialogue,
                stream_index=stream)
            measured = _combine_lufs_readings(readings)
            if measured is None or measured <= -70.0 or measured > 0.0:
                log.info("[LOUDNESS PROBE] %s: audio track %d gave no usable reading%s", os.path.basename(file_path),
                         stream + 1, " (timed out)" if timed_out else "")
                continue
            wanted = 10 ** ((target_lufs - measured + gain_offset_db) / 20.0)
            base = max(attenuation_floor, min(wanted, ceiling))
            gain, _capped = _true_peak_limited_gain(wanted, base, _combine_true_peak_readings(tp_readings) if _peak_cap_applies(music, duration_sec) else None)
            gains[stream] = gain
            log.info("[LOUDNESS PROBE] %s: audio track %d (%s) measured %.1f LUFS on %s, gain %+.1f dB",
                     os.path.basename(file_path), stream + 1, streams[stream].get("lang") or "?", measured,
                     _dialogue_basis_label(dialogue), 20 * math.log10(gain))
        sink = _track_gains_sink["fn"]
        if sink is not None and len(gains) > 1:
            sink(os.path.normpath(os.path.abspath(file_path)), int(primary), gains)
    except Exception as e:
        _media_warning("loudness_other_tracks_failed", "[LOUDNESS PROBE] scanning the other audio tracks of %s failed: %s",
                       os.path.basename(file_path), e)


def get_media_loudness_gain(file_path, target_lufs=TARGET_LUFS, *args, **kwargs):
    """Wrapper for the loudness scan: a scan on the priority semaphore is the playing file's first scan and runs in a priority scope, never held back by the throttle."""
    if kwargs.get("semaphore") is _LOUDNESS_PRIORITY_SEMAPHORE and _perf_governor is not None:
        with _perf_governor.priority_scope():
            return _get_media_loudness_gain_impl(file_path, target_lufs, *args, **kwargs)
    return _get_media_loudness_gain_impl(file_path, target_lufs, *args, **kwargs)


def _get_media_loudness_gain_impl(file_path, target_lufs=TARGET_LUFS,
                             raise_on_no_audio=False,
                             treat_fallback_as_unknown=False,
                             raise_on_unplayable=False,
                             raise_on_timeout=False,
                             shortfall_out=None,
                             db=None,
                             semaphore=None,
                             chunk_timeout=180,
                             semaphore_timeout=None,
                             attenuation_floor=None,
                             parallel_windows=False,
                             duration_out=None,
                             prior_windows=None,
                             music=False):
    _fallback = None if treat_fallback_as_unknown else 1.0
    _ceiling = LOUDNESS_GAIN_CEILING
    _atten_floor = LOUDNESS_GAIN_FLOOR_STANDARD if attenuation_floor is None else attenuation_floor

    if not file_path or not _cached_path_exists(file_path):
        return _fallback

    norm_p = os.path.normpath(os.path.abspath(file_path))
    if not _loudness_inflight.try_claim(norm_p):
        return _fallback

    try:
        import subprocess
        _facts = _get_header_facts(file_path)
        if (_facts and _facts.get("ok") and _facts.get("width")
                and (_facts.get("duration") or 0) > 0 and not _facts.get("has_audio")):
            _media_warning(
                "loudness_no_audio",
                "[LOUDNESS PROBE] No audio stream in %s (header shows none; no scan run)",
                os.path.basename(file_path),
            )
            if raise_on_no_audio:
                raise NoAudioStreamError(file_path)
            return _fallback
        _dialogue = None
        if not music:
            _dialogue, _dialogue_timed_out = _resolve_dialogue_basis(
                file_path, semaphore=semaphore, semaphore_timeout=semaphore_timeout)
            if _dialogue_timed_out:
                _media_warning(
                    "loudness_timeout",
                    "[LOUDNESS PROBE] Timed out reading the dialogue timing of %s",
                    os.path.basename(file_path),
                )
                if raise_on_timeout:
                    raise LoudnessProbeTimeoutError(file_path)
                return _fallback
        _scan_method = {}
        _basis_label = _dialogue_basis_label(_dialogue)
        _dur_info = duration_out if duration_out is not None else {}
        _recheck = prior_windows is not None
        _windows = [(float(c), float(v)) for c, v in (prior_windows or [])]
        _had_prior = bool(_windows)
        if _had_prior:
            tp_readings, lra_readings, stderr_for_stream_checks, any_timeout = [], [], "", False
            _prior_duration = _probe_duration_seconds_fast(file_path)
            if _prior_duration and not _duration_looks_implausible(file_path, _prior_duration):
                _dur_info["duration_sec"] = float(_prior_duration)
            if not _dur_info.get("duration_sec"):
                _media_warning(
                    "loudness_recheck_no_length",
                    "[LOUDNESS CHECK] could not read the length of %s, so it was not scanned again",
                    os.path.basename(file_path),
                )
                return _fallback
            readings = [_file_lufs_basis([v for _c, v in _windows], _dialogue)]
        else:
            readings, tp_readings, lra_readings, stderr_for_stream_checks, any_timeout = _sample_lufs_readings(
                file_path, target_lufs, semaphore=semaphore, chunk_timeout=chunk_timeout,
                semaphore_timeout=semaphore_timeout, parallel_windows=parallel_windows,
                duration_out=_dur_info, window_out=_windows, dialogue=_dialogue, method_out=_scan_method)
            if _dialogue is not None and _scan_method.get("method") != "dialogue":
                _dialogue = None
                _basis_label = _dialogue_basis_label(None)

        if not readings:
            if any_timeout:
                _media_warning(
                    "loudness_timeout",
                    "[LOUDNESS PROBE] Timed out measuring %s",
                    os.path.basename(file_path),
                )
                if raise_on_timeout:
                    raise LoudnessProbeTimeoutError(file_path)
                return _fallback
            if raise_on_unplayable and _stderr_indicates_corrupt(stderr_for_stream_checks):
                _corrupt_reason = "confirmed decode failure"
                for _sig in _CORRUPT_MEDIA_SIGNATURES:
                    if _sig in stderr_for_stream_checks.lower():
                        _corrupt_reason = _sig
                        break
                _media_warning(
                    "playability_unplayable",
                    "[PLAYABILITY PROBE] Confirmed unplayable (%s) in %s",
                    _corrupt_reason, os.path.basename(file_path),
                )
                raise UnplayableMediaError(file_path, reason=_corrupt_reason)
            if not _stderr_has_audio_stream(stderr_for_stream_checks):
                _media_warning(
                    "loudness_no_audio",
                    "[LOUDNESS PROBE] No audio stream in %s",
                    os.path.basename(file_path),
                )
                if raise_on_no_audio:
                    raise NoAudioStreamError(file_path)
                return _fallback
            _media_warning(
                "loudness_no_stats",
                "[LOUDNESS PROBE] No loudnorm stats returned for %s; audio_stream=%s stderr_tail=%r",
                os.path.basename(file_path),
                _stderr_has_audio_stream(stderr_for_stream_checks),
                (stderr_for_stream_checks or "")[-500:].replace("\\n", " | "),
            )
            # WARNING: owner 2026-11-26: an audio track with nothing to measure is the file's fault once it happens on LOUDNESS_NO_STATS_REMOVE_AFTER scans in a row; one miss (a drive hiccup) only waits for the next scan.
            _no_stats_count[file_path] = _no_stats_count.get(file_path, 0) + 1
            if raise_on_no_audio and _no_stats_count[file_path] >= LOUDNESS_NO_STATS_REMOVE_AFTER:
                _no_stats_count.pop(file_path, None)
                raise NoAudioStreamError(file_path, reason="an audio track with nothing to measure on %d scans" % LOUDNESS_NO_STATS_REMOVE_AFTER)
            return _fallback

        measured_i = _combine_lufs_readings(readings)
        _no_stats_count.pop(file_path, None)
        # WARNING: owner 2026-11-26: a file at or under LOUDNESS_SILENT_LUFS has no sound to adjust; it is removed like a file with no audio track.
        if measured_i <= LOUDNESS_SILENT_LUFS:
            _media_warning(
                "loudness_silent",
                "[LOUDNESS PROBE] Effectively silent (%.1f LUFS) in %s",
                measured_i, os.path.basename(file_path),
            )
            if raise_on_no_audio:
                raise NoAudioStreamError(file_path, reason=f"measured as silent ({measured_i:.1f} LUFS)")
            return _fallback
        # WARNING: owner 2026-12-20: a short file whose two sides cancel in one speaker has nothing a one-speaker TV can play; it is removed like a silent file (LOUDNESS_MONO_CANCEL_LU).
        if raise_on_no_audio and not music and 0 < float(_dur_info.get("duration_sec") or 0) <= LOUDNESS_MONO_CHECK_MAX_SECONDS:
            _levels = mono_mix_loudness(file_path)
            if _levels is not None:
                note_audio_one_side(file_path, one_sided(_levels))
            if mono_mix_cancels(_levels):
                _media_warning(
                    "loudness_mono_cancels",
                    "[LOUDNESS PROBE] %s: %.1f LUFS on its two sides but %.1f LUFS mixed into one speaker; %s",
                    os.path.basename(file_path), _levels[0], _levels[1], MONO_CANCEL_REASON,
                )
                raise NoAudioStreamError(file_path, reason="%s (%.1f against %.1f LUFS)" % (MONO_CANCEL_REASON, _levels[0], _levels[1]))
        if measured_i > 0.0:
            _media_warning(
                "loudness_unreliable",
                "[LOUDNESS PROBE] Unreliable reading (%.1f LUFS) for %s",
                measured_i, os.path.basename(file_path),
            )
            return _fallback
        gain_db = target_lufs - measured_i
        gain_offset_db = MUSIC_GAIN_OFFSET_DB if music else LOUDNESS_GAIN_OFFSET_DB
        gain_db += gain_offset_db
        # WARNING: safety windows are added only when the first result is far from the target or the file is a bundle outlier; the caller must exclude owner/manual records from prior_windows.
        _double_checked = False
        _first_gain_db = gain_db
        _check_batches = GAIN_CHECK_RECHECK_EXTRA_BATCHES if _recheck else 0
        # WARNING: the drastic check compares the measured loudness with the target; counting the station level would send nearly every file to extra windows.
        if not _recheck and abs(gain_db - gain_offset_db) >= GAIN_CHECK_DRASTIC_DB:
            _check_batches = GAIN_CHECK_DRASTIC_EXTRA_BATCHES
        _check_duration = _dur_info.get("duration_sec")
        if _check_batches and _windows and _lufs_sample_windows(_check_duration) is not None:
            _first_window_count = len(_windows)
            _extra_tp, _extra_lra, _batches_done, _batches_placed = _extra_scan_windows(
                file_path, target_lufs, _check_duration, _windows, _check_batches,
                GAIN_CHECK_EXTRA_BATCH_WINDOWS, semaphore=semaphore,
                chunk_timeout=chunk_timeout, semaphore_timeout=semaphore_timeout,
                parallel_windows=parallel_windows, dialogue=_dialogue)
            tp_readings = list(tp_readings) + _extra_tp
            lra_readings = list(lra_readings) + _extra_lra
            if len(_windows) > _first_window_count:
                measured_i = _file_lufs_basis([v for _c, v in _windows], _dialogue)
                gain_db = target_lufs - measured_i + gain_offset_db
            elif _recheck and _batches_placed:
                _media_warning(
                    "loudness_recheck_no_windows",
                    "[LOUDNESS CHECK] %s: safety windows returned no readings; saved gain was left unchanged",
                    os.path.basename(file_path),
                )
                return _fallback
            _double_checked = _batches_done >= _batches_placed and _batches_placed > 0
            log.info(
                "[LOUDNESS CHECK] %s: initial gain %+.1f dB; %d/%d safety batch(es) completed; "
                "%d windows combined; final gain %+.1f dB%s",
                os.path.basename(file_path), _first_gain_db, _batches_done,
                _check_batches, len(_windows), gain_db,
                "" if _double_checked else " (not marked checked)",
            )
        gain = 10 ** (gain_db / 20.0)
        _base_gain = max(_atten_floor, min(gain, _ceiling))
        combined_tp = _combine_true_peak_readings(tp_readings)
        _peak_cap = _peak_cap_applies(music, _dur_info.get("duration_sec"))
        _clamped_gain, _peak_capped = _true_peak_limited_gain(gain, _base_gain, combined_tp if _peak_cap else None)
        if (LOUDNESS_WHOLE_FILE_PEAK_CHECK and _peak_cap and combined_tp is not None
                and _lufs_sample_windows(_dur_info.get("duration_sec")) is not None
                and combined_tp + 20 * math.log10(_clamped_gain) > TRUE_PEAK_CEILING_DBTP - TRUE_PEAK_CONFIRM_MARGIN_DB):
            _whole_tp = _lufs_window_ffmpeg(
                file_path, target_lufs, timeout=TRUE_PEAK_CONFIRM_TIMEOUT_SECONDS,
                semaphore=semaphore, semaphore_timeout=semaphore_timeout)[1]
            if _whole_tp is None:
                _whole_tp = combined_tp + TRUE_PEAK_CONFIRM_MARGIN_DB
                _media_warning(
                    "true_peak_confirm_failed",
                    "[LOUDNESS PROBE] could not read the whole-file true peak of %s; "
                    "its gain was held back %.1f dB to stay under the ceiling",
                    os.path.basename(file_path), TRUE_PEAK_CONFIRM_MARGIN_DB,
                )
            combined_tp = max(combined_tp, _whole_tp)
            _clamped_gain, _peak_capped = _true_peak_limited_gain(gain, _base_gain, combined_tp)
        _max_lra = max(lra_readings) if lra_readings else None
        _wide_lra_flag = _max_lra is not None and _max_lra >= LOUDNESS_WIDE_LRA_FLAG_LU
        if _wide_lra_flag:
            _media_warning(
                "loudness_wide_lra",
                "[LOUDNESS PROBE] %s: wide loudness range (%.1f LU) on the "
                "scanned window(s) -- integrated/true-peak targets are met, "
                "but this is a signal (not a measurement) that a 3-second "
                "moment could still land well above the %.1f LUFS the file now plays at",
                os.path.basename(file_path), _max_lra, measured_i + (20 * math.log10(_clamped_gain)),
            )
        if shortfall_out is not None:
            shortfall_out.update({
                "measured_lufs": measured_i,
                "achieved_lufs": measured_i + (20 * math.log10(_clamped_gain)),
                "peak_capped": _peak_capped,
                "true_peak": combined_tp,
                "wanted_gain": gain,
                "clamped_gain": _clamped_gain,
                "measured_lra": _max_lra,
                "wide_lra_flag": _wide_lra_flag,
                "double_checked": _double_checked,
                "windows": [[c, v] for c, v in _windows],
                "basis": _basis_label,
            })
        if gain != _clamped_gain:
            _achieved_lufs = measured_i + (20 * math.log10(_clamped_gain))
            _shortfall_db = target_lufs - _achieved_lufs
            _side = "BOOST" if gain > 1.0 else "ATTENUATION"
            _reason = "TRUE PEAK" if _peak_capped else "LUFS"
            if shortfall_out is not None and (
                _side == "BOOST" or (_side == "ATTENUATION" and _reason == "TRUE PEAK")
            ):
                shortfall_out.update({
                    "reason": _reason,
                    "side": _side,
                    "shortfall_db": _shortfall_db,
                    "needed_gain": gain,
                    "clamped_gain": _clamped_gain,
                })
        if not _recheck:
            # WARNING: the live first scan must hand back the playing track's gain at once, so its other tracks are scanned on a thread; a background scan does them before it moves on.
            _other_args = (file_path, target_lufs, _scan_audio_stream_index(file_path), _clamped_gain, _dialogue,
                           _dur_info.get("duration_sec"), music, gain_offset_db, _atten_floor, _ceiling)
            _other_kwargs = {"semaphore": semaphore, "chunk_timeout": chunk_timeout, "semaphore_timeout": semaphore_timeout}
            if parallel_windows:
                # WARNING: the thread uses the ordinary probe slot and gate, never the live scan's priority slot.
                _other_kwargs = {"semaphore": None, "chunk_timeout": chunk_timeout, "semaphore_timeout": None}
                threading.Thread(target=_scan_other_audio_tracks, args=_other_args, kwargs=_other_kwargs,
                                 daemon=True, name="loudness-other-tracks").start()
            else:
                _scan_other_audio_tracks(*_other_args, **_other_kwargs)
        return _clamped_gain
    except (NoAudioStreamError, UnplayableMediaError, LoudnessProbeTimeoutError):
        raise
    except FileNotFoundError:
        _media_warning(
            "ffmpeg_missing_loudness",
            "[LOUDNESS PROBE] ffmpeg not found (checked bundled locations and PATH) -- "
            "loudness normalization is disabled until it is available.",
        )
        return _fallback
    except subprocess.TimeoutExpired:
        _media_warning(
            "loudness_timeout",
            "[LOUDNESS PROBE] Timed out measuring %s",
            os.path.basename(file_path),
        )
        return _fallback
    except Exception as e:
        _media_warning(
            "loudness_error",
            "[LOUDNESS PROBE ERROR] %s: %s",
            os.path.basename(file_path), e,
        )
        return _fallback
    finally:
        _loudness_inflight.release(norm_p)


def get_music_loudness_gain(file_path, raise_on_no_audio=False,
                             treat_fallback_as_unknown=False,
                             raise_on_unplayable=False,
                             raise_on_timeout=False,
                             shortfall_out=None,
                             db=None,
                             duration_out=None):
    """Music counterpart of get_media_loudness_gain: targets MUSIC_TARGET_LUFS and uses the dedicated music probe semaphore; duration_out receives the file's length from the same scan."""
    return get_media_loudness_gain(
        file_path, target_lufs=MUSIC_TARGET_LUFS,
        duration_out=duration_out,
        raise_on_no_audio=raise_on_no_audio,
        treat_fallback_as_unknown=treat_fallback_as_unknown,
        raise_on_unplayable=raise_on_unplayable,
        raise_on_timeout=raise_on_timeout,
        shortfall_out=shortfall_out,
        db=db,
        semaphore=_MUSIC_LOUDNESS_PROBE_SEMAPHORE,
        attenuation_floor=MUSIC_GAIN_FLOOR,
        music=True,
    )


def get_pair_loudness_gain(path1, path2, target_lufs=TARGET_LUFS,
                            raise_on_no_audio=False,
                            treat_fallback_as_unknown=False,
                            raise_on_unplayable=False,
                            raise_on_timeout=False,
                            shortfall_out=None,
                            db=None):
    _fallback = None if treat_fallback_as_unknown else 1.0
    _ceiling = LOUDNESS_GAIN_CEILING

    if not path1 or not path2 or not _cached_path_exists(path1) or not _cached_path_exists(path2):
        return _fallback

    norm_p1 = os.path.normpath(os.path.abspath(path1))
    norm_p2 = os.path.normpath(os.path.abspath(path2))
    if not _loudness_inflight.try_claim(norm_p1, norm_p2):
        return _fallback

    try:
        import subprocess
        readings = []
        lra_readings = []
        stderr_for_stream_checks = ""
        any_timeout = False
        for _fp in (path1, path2):
            _pair_dialogue, _pair_dialogue_timed_out = _resolve_dialogue_basis(
                _fp, semaphore=_LOUDNESS_PROBE_SEMAPHORE)
            if _pair_dialogue_timed_out:
                any_timeout = True
                continue
            _r, _tp_r, _lra_r, _stderr, _timed_out = _sample_lufs_readings(
                _fp, target_lufs, semaphore=_LOUDNESS_PROBE_SEMAPHORE, dialogue=_pair_dialogue)
            readings.extend(_r)
            lra_readings.extend(_lra_r)
            if not stderr_for_stream_checks and _stderr:
                stderr_for_stream_checks = _stderr
            any_timeout = any_timeout or _timed_out
            if not _r and _stderr and _stderr_indicates_corrupt(_stderr) and raise_on_unplayable:
                _media_warning(
                    "pair_unplayable",
                    "[PLAYABILITY PROBE] Confirmed unplayable in pair half: %s",
                    os.path.basename(_fp),
                )
                raise UnplayableMediaError(_fp, reason="confirmed decode failure")

        if not readings:
            if any_timeout:
                _media_warning(
                    "pair_loudness_timeout",
                    "[LOUDNESS PROBE] Timed out measuring pair: %s + %s",
                    os.path.basename(path1), os.path.basename(path2),
                )
                if raise_on_timeout:
                    raise LoudnessProbeTimeoutError(path1)
                return _fallback
            if raise_on_unplayable and _stderr_indicates_corrupt(stderr_for_stream_checks):
                raise UnplayableMediaError(path1, reason="confirmed decode failure")
            if not _stderr_has_audio_stream(stderr_for_stream_checks):
                _media_warning(
                    "pair_no_audio",
                    "[LOUDNESS PROBE] No audio stream in pair: %s + %s",
                    os.path.basename(path1), os.path.basename(path2),
                )
                if raise_on_no_audio:
                    raise NoAudioStreamError(path1)
                return _fallback
            _media_warning(
                "pair_no_stats",
                "[LOUDNESS PROBE] No loudnorm stats returned for pair: %s + %s",
                os.path.basename(path1), os.path.basename(path2),
            )
            return _fallback

        measured_i = _combine_lufs_readings(readings)
        if measured_i <= LOUDNESS_SILENT_LUFS:
            _media_warning(
                "pair_silent",
                "[LOUDNESS PROBE] Effectively silent (%.1f LUFS) in pair: %s + %s",
                measured_i, os.path.basename(path1), os.path.basename(path2),
            )
            if raise_on_no_audio:
                raise NoAudioStreamError(path1, reason=f"measured as silent ({measured_i:.1f} LUFS)")
            return _fallback
        if measured_i > 0.0:
            _media_warning(
                "pair_unreliable",
                "[LOUDNESS PROBE] Unreliable reading (%.1f LUFS) for pair: %s + %s",
                measured_i, os.path.basename(path1), os.path.basename(path2),
            )
            return _fallback
        gain_db = target_lufs - measured_i
        gain_db += LOUDNESS_GAIN_OFFSET_DB
        gain = 10 ** (gain_db / 20.0)
        _clamped_gain = max(LOUDNESS_GAIN_FLOOR_STANDARD, min(gain, _ceiling))
        # WARNING: a pair is two episodes joined, so it is levelled on its speech like any show (_peak_cap_applies) and never held back by its true peak.
        _max_lra = max(lra_readings) if lra_readings else None
        if _max_lra is not None and _max_lra >= LOUDNESS_WIDE_LRA_FLAG_LU:
            _media_warning(
                "pair_wide_lra",
                "[LOUDNESS PROBE] pair %s + %s: wide loudness range (%.1f LU) "
                "on the scanned window(s) -- signal only, not a short-term measurement",
                os.path.basename(path1), os.path.basename(path2), _max_lra,
            )
        if gain != _clamped_gain:
            _achieved_lufs = measured_i + (20 * math.log10(_clamped_gain))
            _shortfall_db = target_lufs - _achieved_lufs
            _side = "BOOST" if gain > 1.0 else "ATTENUATION"
            if shortfall_out is not None and _side == "BOOST":
                shortfall_out.update({
                    "reason": "LUFS",
                    "side": _side,
                    "shortfall_db": _shortfall_db,
                    "needed_gain": gain,
                    "clamped_gain": _clamped_gain,
                })
        return _clamped_gain
    except (NoAudioStreamError, UnplayableMediaError, LoudnessProbeTimeoutError):
        raise
    except FileNotFoundError:
        _media_warning(
            "ffmpeg_missing_loudness",
            "[LOUDNESS PROBE] ffmpeg not found (checked bundled locations and PATH) -- "
            "loudness normalization is disabled until it is available.",
        )
        return _fallback
    except subprocess.TimeoutExpired:
        _media_warning(
            "pair_loudness_timeout",
            "[LOUDNESS PROBE] Timed out measuring pair: %s + %s",
            os.path.basename(path1), os.path.basename(path2),
        )
        return _fallback
    except Exception as e:
        _media_warning(
            "pair_loudness_error",
            "[LOUDNESS PROBE ERROR] pair %s + %s: %s",
            os.path.basename(path1), os.path.basename(path2), e,
        )
        return _fallback
    finally:
        _loudness_inflight.release(norm_p1, norm_p2)


# ============================================================================
# SECTION: Compressor bake
# ============================================================================


def _run_ffmpeg_interruptible(cmd, timeout, should_abort=None, poll_interval=0.4):
    """Like subprocess.run() but polls should_abort() every poll_interval seconds and terminates ffmpeg early when it returns True."""
    import subprocess, collections
    _FFResult = collections.namedtuple("_FFResult", ["returncode", "stdout", "stderr"])
    proc = _heavy_popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL
    )
    _start = time.monotonic()
    while True:
        try:
            out, err = proc.communicate(timeout=poll_interval)
            return _FFResult(proc.returncode, out, err), False
        except subprocess.TimeoutExpired:
            if should_abort is not None and should_abort():
                proc.terminate()
                try:
                    proc.communicate(timeout=_wait_s("WAIT_MEDIA_RUN_FFMPEG_INTERRUPTIBLE_TIMEOUT", 3.0))
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                return None, True
            # WARNING: owner 2026-12-14: time paused for a channel change (performance_governor.pause_background_helpers) does not count against the limit.
            _paused = _perf_governor.paused_seconds(proc) if _perf_governor is not None else 0.0
            if (time.monotonic() - _start) >= timeout + _paused:
                proc.kill()
                try:
                    proc.communicate(timeout=_wait_s("WAIT_MEDIA_RUN_FFMPEG_INTERRUPTIBLE_TIMEOUT_2", 3.0))
                except subprocess.TimeoutExpired:
                    proc.communicate()
                raise subprocess.TimeoutExpired(cmd, timeout)


def _compressor_bake_cache_path(file_path):
    """Return where the baked (pre-compressed) copy of file_path lives, whether or not it exists yet."""
    import hashlib as _hashlib
    file_path = os.path.abspath(file_path)
    stem = os.path.splitext(os.path.basename(file_path))[0]
    _path_key = _hashlib.sha1(file_path.encode("utf-8", "ignore")).hexdigest()[:16]
    _cache_dir = compressor_bake_dir()
    try:
        os.makedirs(_cache_dir, exist_ok=True)
    except OSError as e:
        log.warning("[COMPRESSOR BAKE] could not create cache dir %s: %s", _cache_dir, e)
    return os.path.join(
        _cache_dir, f"{_path_key}__{stem}.v{COMPRESSOR_BAKE_VERSION}.compressed.wav",
    )


def get_cached_compressor_bake(file_path):
    """Return the baked copy of file_path for the current COMPRESSOR_BAKE_VERSION if it exists, else None."""
    if not file_path or not _cached_path_exists(file_path):
        return None
    _out_path = _compressor_bake_cache_path(file_path)
    if _cached_path_exists(_out_path):
        return _out_path
    return None


_compressor_bake_inflight = _InFlightGuard()


def compressor_bake_dir():
    """The folder of the compressed copies of music (bake_compressor_pass)."""
    return os.path.join(resolve_loudness_dir(), "compressor_cache")


def bake_compressor_pass(file_path, timeout=180, should_abort=None):
    """Render a copy of file_path through the same compressor curve VLC applies live."""
    # WARNING: COMPRESSOR_* must stay in lockstep with retro_tv_emulator.py's _compressor_filter_args().
    if not file_path or not _cached_path_exists(file_path):
        return None
    norm_p = os.path.normpath(os.path.abspath(file_path))
    if not _compressor_bake_inflight.try_claim(norm_p):
        return None
    try:
        out_path = _compressor_bake_cache_path(norm_p)
        if _cached_path_exists(out_path):
            return out_path
        tmp_path = out_path + ".tmp"
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as _swallowed_error:
                _log_swallowed("bake_compressor_pass: os.remove(tmp_path)", _swallowed_error)
                pass
        _threshold_lin = 10 ** (COMPRESSOR_THRESHOLD_DB / 20.0)
        _makeup_lin = 10 ** (COMPRESSOR_MAKEUP_DB / 20.0)
        af = (
            f"acompressor=threshold={_threshold_lin:.6f}:"
            f"ratio={COMPRESSOR_RATIO}:"
            f"attack={COMPRESSOR_ATTACK_MS}:"
            f"release={COMPRESSOR_RELEASE_MS}:"
            f"knee={COMPRESSOR_KNEE_DB}:"
            f"makeup={_makeup_lin:.6f}"
        )
        with _gov_gate("loudness_and_bake", label=f"compressor_bake({os.path.basename(norm_p)})"), _LOUDNESS_PROBE_SEMAPHORE:
            result, aborted = _run_ffmpeg_interruptible(
                [_resolve_ffmpeg_path(), "-nostdin", "-hide_banner", "-y",
                 "-i", probe_target(norm_p), "-vn", "-af", af, "-f", "wav", tmp_path],
                timeout, should_abort=should_abort,
            )
        if aborted:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError as _swallowed_error:
                    _log_swallowed("bake_compressor_pass: os.remove(tmp_path)", _swallowed_error)
                    pass
            return None
        if (result.returncode != 0 or not os.path.exists(tmp_path)
                or os.path.getsize(tmp_path) == 0):
            _stderr_tail = (getattr(result, "stderr", "") or "").strip().splitlines()[-6:]
            _media_warning(
                "compressor_bake_failed",
                "[COMPRESSOR BAKE] failed for %s (ffmpeg exit %s): %s",
                os.path.basename(norm_p), getattr(result, "returncode", "?"),
                " | ".join(_stderr_tail) if _stderr_tail else "(no stderr captured)",
            )
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError as _swallowed_error:
                    _log_swallowed("bake_compressor_pass: os.remove(tmp_path)", _swallowed_error)
                    pass
            return None
        os.replace(tmp_path, out_path)
        log.info("[COMPRESSOR BAKE] %s -> %s", os.path.basename(norm_p), os.path.basename(out_path))
        return out_path
    except Exception as e:
        _media_warning(
            "compressor_bake_error",
            "[COMPRESSOR BAKE ERROR] %s: %s", os.path.basename(file_path), e,
        )
        return None
    finally:
        _compressor_bake_inflight.release(norm_p)


# ============================================================================
# SECTION: Database
# ============================================================================

# WARNING: the fallback numbers below must match SETTINGS_SAVE_DELAY_SECONDS, SETTINGS_SAVE_REPORT_SECONDS in performance_governor.py; they are used only when that module fails to import.
SETTINGS_SAVE_DELAY_SECONDS = _perf_governor.SETTINGS_SAVE_DELAY_SECONDS if _perf_governor is not None else 2.0
# WARNING: the 5 fallback must match CONFIG_BACKUPS_KEPT in performance_governor.py; it is used only when that module fails to import.
CONFIG_BACKUPS_KEPT = _perf_governor.CONFIG_BACKUPS_KEPT if _perf_governor is not None else 5
SETTINGS_SAVE_REPORT_SECONDS = _perf_governor.SETTINGS_SAVE_REPORT_SECONDS if _perf_governor is not None else 60.0
# WARNING: the fallback number below must match SETTINGS_SAVE_PIECE_ENTRIES in performance_governor.py; it is used only when that module fails to import.
SETTINGS_SAVE_PIECE_ENTRIES = _perf_governor.SETTINGS_SAVE_PIECE_ENTRIES if _perf_governor is not None else 500


def _settings_snapshot(value, depth=0):
    """A copy of a channel's settings for saving: every dict and list down to the schedule lists copied (each in one step), the entries inside them shared."""
    if depth > 3:
        return value
    if isinstance(value, dict):
        return {k: _settings_snapshot(v, depth + 1) for k, v in list(value.items())}
    if isinstance(value, list):
        return list(value) if depth >= 2 else [_settings_snapshot(v, depth + 1) for v in list(value)]
    return value


def _settings_text_pieces(value, pieces):
    """Appends the JSON text of value to pieces, a long list in slices of SETTINGS_SAVE_PIECE_ENTRIES with a turn for the other threads between slices; the text reads back the same as json.dumps(value)."""
    if isinstance(value, dict):
        pieces.append("{")
        first = True
        for key, item in value.items():
            if not first:
                pieces.append(", ")
            first = False
            pieces.append(json.dumps(str(key)))
            pieces.append(": ")
            _settings_text_pieces(item, pieces)
        pieces.append("}")
        return
    if isinstance(value, list) and len(value) > SETTINGS_SAVE_PIECE_ENTRIES:
        pieces.append("[")
        for start in range(0, len(value), SETTINGS_SAVE_PIECE_ENTRIES):
            if start:
                pieces.append(", ")
            pieces.append(json.dumps(value[start:start + SETTINGS_SAVE_PIECE_ENTRIES])[1:-1])
            time.sleep(0)
        pieces.append("]")
        return
    pieces.append(json.dumps(value))


# WARNING: owner 2026-11-24: callables told the moment any setting changes (before it is saved), so work that follows the settings is woken instead of looking on a timer; each must return at once.
SETTINGS_CHANGE_LISTENERS = []


class RetroDatabase:

    # ========================================================================
    # SECTION: Setup
    # ========================================================================

    def __init__(self, detected_aspect_ratio=None):
        self.base_dir = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else sys.argv[0]))
        self.config_path = os.path.join(self.base_dir, "retro_config.json")
        self._detected_aspect_ratio = detected_aspect_ratio

        # WARNING: the fallback colours below must match COLOR_THEMES in performance_governor.py; they are used only when that module fails to import.
        self.themes = {k: dict(v) for k, v in _perf_governor.COLOR_THEMES.items()} if _perf_governor is not None else {"DefaultBlueGreen": {"ui": (0, 255, 128), "bg": (10, 15, 30), "text": (255, 255, 255)}, "Classic Amber": {"ui": (255, 170, 0), "bg": (15, 10, 0), "text": (240, 220, 180)}}
        
        self.config = {}
        self.channels_db = {}
        self.ready_flag = False
        # WARNING: owner 2026-12-27 ("i want to get ride of any constant check we can in place of stuff that lets it know when instead"): set with ready_flag, so what waits for the settings to load is woken by it.
        self.ready_event = threading.Event()
        self._save_lock = threading.Lock()
        self._save_request_lock = threading.Lock()
        self._save_generation = 0

        self.channels_path = self.config_path
        self.user_profile_path = None
        self._main_channels_cache = {}
        self._channels_lock = threading.Lock()
        self._channels_save_generation = 0

        # WARNING: retro_config.json is written only by the SettingsWriter thread or flush_settings(); save_settings() only asks, so a caller (the screen thread above all) never waits for the write. The quit path must call flush_settings() or the last change is lost.
        self._deferred_save_cond = threading.Condition()
        self._deferred_save_due = None
        self._deferred_save_thread = None
        self._settings_write_lock = threading.Lock()
        # WARNING: held while channels_path and channels_db are switched together and while the settings are written, so a write never puts one source's channels in the other's file.
        self._channels_source_lock = threading.RLock()
        self._settings_save_stats = {"writes": 0, "requests": 0, "bytes": 0, "encode_ms": 0.0, "encode_max_ms": 0.0,
                                     "write_ms": 0.0, "write_max_ms": 0.0, "since": time.monotonic()}

        # WARNING: the config and channels writers must never target the same physical file.
        # WARNING: the runtime file and the settings save's temporary file live in root/logs (LOGS_FOLDER_NAME in retro_tv_emulator.py), so nothing pops up beside the exe while the app saves.
        self.logs_dir = os.path.join(self.base_dir, "logs")
        # WARNING: owner 2026-11-26: the saved station positions are kept data, so they live in assets/data, not in the logs folder an update clears.
        self.runtime_path = data_file_for_base(self.base_dir, "playback_runtime.json")
        self._runtime_lock = threading.Lock()
        self._runtime_save_generation = 0

        # WARNING: no retro_config.json at boot means a fresh start (owner order 2026-11-02): the old stations' positions are dropped here and the main script empties the guide's schedule in the library, so a new build never shows someone's old guide.
        self.config_was_missing = not os.path.exists(self.config_path)
        if self.config_was_missing and os.path.isfile(self.runtime_path):
            try:
                os.remove(self.runtime_path)
            except OSError as _runtime_remove_error:
                _log_swallowed("RetroDatabase.__init__: os.remove(self.runtime_path)", _runtime_remove_error)


        # WARNING: keep the remote overlay separate from normal save/load so a remote snapshot is never persisted over the user's channels.
        self._remote_schedule_lock = threading.RLock()
        self._remote_schedule_active = False
        self._remote_local_channels_snapshot = None
        self._remote_locked_channels = set()
        self.remote_playback = {}

        job_manager.thread("LoadSettingsAsync", self.load_settings_async, lane="writer").start()

    # ========================================================================
    # SECTION: Config & channels loading
    # ========================================================================

    def _apply_config_defaults(self, raw_config):
        """Fill in defaults/migrations on top of a raw 'config' dict loaded from disk."""
        config = dict(raw_config)
        config["is_muted"] = False
        if "screen_mode" not in config:
            config["screen_mode"] = "normal"
        if "dvd_screen_mode" not in config:
            config["dvd_screen_mode"] = "normal"
        if "game_screen_mode" not in config:
            config["game_screen_mode"] = "normal"
        if "pixel_orbiter_enabled" not in config:
            config["pixel_orbiter_enabled"] = True
        if not config.get("_static_color_migrated"):
            if config.get("static_noise_color") == "white":
                config["static_noise_color"] = "grey"
            config["_static_color_migrated"] = True
        # WARNING: the Aspect Ratio settings have no controls. The picture box follows each video's own shape, a screen that is not 16:9 gets the 16:9 picture boxed inside it, and Bezel mode sets 4:3 itself at boot, so the saved value is forced back to 16:9 here (this also clears a 4:3 the old setting saved), and the old DVD and Games Aspect Ratio keys are dropped from the config.
        config["aspect_ratio"] = "16:9"
        for _gone_key in ("dvd_aspect_ratio", "game_aspect_ratio", "_aspect_ratio_before_bezel", "_dvd_aspect_ratio_before_bezel", "_game_aspect_ratio_before_bezel", "_aspect_screen_forcing_migrated"):
            config.pop(_gone_key, None)
        return config

    def _build_channels_db(self, raw_channels):
        """Build a full channels_db dict (all 40 channel slots, every field defaulted) from a raw 'channels' dict."""
        channels_db = {}
        _VIS_STYLE_MIGRATIONS = {
            "KaleidoscopeEdge": "PrismShards",
            "KaleidoscopeBloom": "LiquidChrome",
            "StainedGlass": "LiquidChrome",
            "RibbonWave": "PulseRings",
            "ChromaWave": "WarpTunnel",
            "AuroraPeaks": "GlowBraid",
        }
        _SCHED_MODE_MIGRATIONS = {
            "random":       "random_slots",
            "round_robin":  "one_slot",
            "two_episodes": "two_slots",
        }
        for i in range(5, 45):
            ch_str = str(i).zfill(2)
            incoming_profile = raw_channels.get(ch_str, {})

            saved_schedules = incoming_profile.get("schedules", {})

            _raw_vis_style = incoming_profile.get("visualizer_style", "Random")
            _vis_style = _VIS_STYLE_MIGRATIONS.get(_raw_vis_style, _raw_vis_style)

            _explicit_block_mode = incoming_profile.get("block_mode")
            if _explicit_block_mode in ("full_day", "segmented", "six_block"):
                _block_mode = _explicit_block_mode
            else:
                _six_keys = ("12-4am", "4-8am", "8-12pm", "12-4pm", "4-8pm", "8-12am")
                _seg_keys = ("Morning", "Evening", "Night")
                _has_six = any(saved_schedules.get(k) for k in _six_keys)
                _has_seg = any(saved_schedules.get(k) for k in _seg_keys)
                _has_fullday = bool(saved_schedules.get("Full Day"))
                if _has_six and not _has_fullday:
                    _block_mode = "six_block"
                elif _has_seg and not _has_fullday:
                    _block_mode = "segmented"
                else:
                    _block_mode = "full_day"

            channels_db[ch_str] = {
                "active":            incoming_profile.get("active", True if ch_str == "05" else False),
                "is_visualizer":     incoming_profile.get("is_visualizer", False),
                "visualizer_style":  _vis_style,
                "name":              incoming_profile.get("name", f"STATION {ch_str}"),

                "scheduling_mode": _SCHED_MODE_MIGRATIONS.get(
                    incoming_profile.get("scheduling_mode", "random_slots"),
                    incoming_profile.get("scheduling_mode", "random_slots"),
                ),

                "episode_order_mode": incoming_profile.get("episode_order_mode", "sequential"),

                "block_mode": _block_mode,

                "pair_threshold_minutes": incoming_profile.get("pair_threshold_minutes", 15),

                "commercials_enabled":   incoming_profile.get("commercials_enabled", False),
                "commercial_placement":  incoming_profile.get("commercial_placement", "interrupt_half_hour"),
                "intros_enabled":        incoming_profile.get("intros_enabled", False),
                "outros_enabled":        incoming_profile.get("outros_enabled", False),

                "schedules": {
                    "Morning":      saved_schedules.get("Morning",      []),
                    "Evening":      saved_schedules.get("Evening",      []),
                    "Night":        saved_schedules.get("Night",        []),
                    "Full Day":     saved_schedules.get("Full Day",     []),
                    "12-4am":       saved_schedules.get("12-4am",       []),
                    "4-8am":        saved_schedules.get("4-8am",        []),
                    "8-12pm":       saved_schedules.get("8-12pm",       []),
                    "12-4pm":       saved_schedules.get("12-4pm",       []),
                    "4-8pm":        saved_schedules.get("4-8pm",        []),
                    "8-12am":       saved_schedules.get("8-12am",       []),
                    "Commercials":  saved_schedules.get("Commercials",  []),
                    "Intros":       saved_schedules.get("Intros",       []),
                    "Outros":       saved_schedules.get("Outros",       []),
                    "Music Tracks": saved_schedules.get("Music Tracks", []),
                    "Marathon":     saved_schedules.get("Marathon",     []),
                },

                "holiday_schedules": {
                    "halloween":    incoming_profile.get("holiday_schedules", {}).get("halloween",    []),
                    "christmas":    incoming_profile.get("holiday_schedules", {}).get("christmas",    []),
                    "valentine":    incoming_profile.get("holiday_schedules", {}).get("valentine",    []),
                    "thanksgiving": incoming_profile.get("holiday_schedules", {}).get("thanksgiving", []),
                    "new_year":     incoming_profile.get("holiday_schedules", {}).get("new_year",     []),
                },

                "playback_log": incoming_profile.get("playback_log", {}),

                "playback_anchor": incoming_profile.get("playback_anchor", {}),

                "marathon_anchor_epoch": incoming_profile.get("marathon_anchor_epoch"),
            }
            # WARNING: owner 2026-12-18 ("every time i shut it down and restart it, the watermark is gone"): a channel's watermark switch and the picture picked for it are read back like every other setting; without them each start turned the watermark off.
            if "watermark_enabled" in incoming_profile:
                channels_db[ch_str]["watermark_enabled"] = bool(incoming_profile.get("watermark_enabled"))
            if incoming_profile.get("watermark_position") in ("bottom", "middle"):
                channels_db[ch_str]["watermark_position"] = incoming_profile["watermark_position"]
            if isinstance(incoming_profile.get("watermark_path"), str) and incoming_profile.get("watermark_path"):
                channels_db[ch_str]["watermark_path"] = incoming_profile["watermark_path"]
        return channels_db

    def _start_resume_probe(self, channels_db):
        """No-op kept so existing call sites stay valid."""
        return

    def _read_channels_file(self, path):
        """The raw channels stored in `path` ({} when it is missing or unreadable)."""
        raw_channels = {}
        if os.path.exists(path):
            try:
                with open(path, "r") as f:
                    data = json.load(f)
                raw_channels = data.get("channels", {})
            except Exception as load_err:
                _media_warning(
                    "channels_load_error",
                    "Channel source read failed path=%s: %s",
                    path, load_err,
                )
                raw_channels = {}
        elif path != self.config_path:
            log.error("Active channel source is missing; using defaults: %s", path)
        return raw_channels

    def _load_channels_from_path(self, path):
        """Load channels_db from `path`, independent of whatever config_path is doing."""
        self.channels_db = self._build_channels_db(self._read_channels_file(path))
        self._lock_channels_of_a_picked_profile()
        self._start_resume_probe(self.channels_db)

    def _lock_channels_of_a_picked_profile(self):
        """A User who picked a server profile on this computer sees that server's channels as locked, the same as a streamed server's: the profile is edited only through Manage Server, never from the User side."""
        # WARNING: owner 2026-11-11: being on this computer does not make a profile the User's to edit; the flag lives only in memory (RUNTIME_ONLY_CHANNEL_KEYS keeps it out of every saved copy).
        self._profile_unoverridden = {}
        if self.config.get("server_role") != "user" or self.config.get("active_server_slot") is None or self.channels_path == self.config_path:
            return
        visualizer_picks = self.config.get("server_visualizer_overrides") or {}
        for key, record in self.channels_db.items():
            if not isinstance(record, dict):
                continue
            record["server_locked"] = True
            # WARNING: owner 2026-11-17: a profile on this computer shows the watermark by the one rule (picked, else the channel's folder, else the default), worked out here because a locked channel never looks in the folders itself.
            if record.get("watermark_enabled", False):
                try:
                    import server_sync as _wm_sync
                    record["watermark_path"] = _wm_sync.watermark_file_for(key, record.get("watermark_path", ""), os.path.join(resolve_splash_images_dir(), "WATERMARK"))[0]
                except Exception as _wm_err:
                    _media_warning("profile_watermark_" + str(key), "[WATERMARK] channel %s: could not work out the profile's watermark: %s", key, _wm_err)
            # WARNING: the server's own values of the two things a User may still pick for a locked channel are kept here, because the picks are this PC's and must never be written into the server's file.
            self._profile_unoverridden[key] = {field: record.get(field) for field in ("visualizer_style", "watermark_enabled")}
            if isinstance(visualizer_picks.get(key), str) and visualizer_picks.get(key):
                record["visualizer_style"] = visualizer_picks[key]

    def saved_local_profile_slot(self):
        """The slot id of the server profile on this computer that a User picked last time and the start should open, or None (no pick, a pick on another computer, not a User, Server Mode off, or the profile is gone). Editing a server is never opened by the start."""
        pick = self.config.get("last_server_pick")
        if (not isinstance(pick, dict) or not pick.get("local") or self.config.get("server_role") != "user"
                or not self.config.get("server_mode_enabled", False)):
            return None
        slot_id, name = str(pick.get("slot_id", "")), str(pick.get("name", "")).lower()
        for known_id, known_name in self.list_server_slots():
            if known_id == slot_id and str(known_name).lower() == name and os.path.exists(self.get_server_slot_path(slot_id)):
                return slot_id
        return None

    def reload_channels_from(self, path):
        """Flushes channels_db to the current channels_path, repoints channels_path at `path` and reloads channels_db from it."""
        try:
            target_path = os.fspath(path)
        except (TypeError, ValueError):
            log.error("Channel redirect rejected invalid path: %r", path)
            return False

        with self._channels_source_lock:
            old_path = self.channels_path
            self.save_channels(force=True)
            self.channels_path = target_path
            self._load_channels_from_path(target_path)
        log.info(
            "Channel source redirected old=%s new=%s exists=%s channels_on=%s",
            old_path, target_path, os.path.exists(target_path),
            ",".join(sorted(k for k, v in self.channels_db.items() if isinstance(v, dict) and v.get("active"))),
        )
        return True

    @staticmethod
    def _remote_channel_has_content(channel):
        """Return whether a remote channel actually owns scheduled content."""
        if not isinstance(channel, dict):
            return False
        schedules = channel.get("schedules", {})
        if isinstance(schedules, dict) and any(
                isinstance(items, (list, tuple)) and len(items) > 0
                for items in schedules.values()):
            return True
        holidays = channel.get("holiday_schedules", {})
        if isinstance(holidays, dict) and any(
                isinstance(items, (list, tuple)) and len(items) > 0
                for items in holidays.values()):
            return True
        return False

    def _fold_live_unlocked_into_snapshot_locked(self):
        """Fold live unlocked channel state into the snapshot."""
        # WARNING: caller must hold _remote_schedule_lock.
        snap = self._remote_local_channels_snapshot
        if not self._remote_schedule_active or snap is None:
            return
        for key, rec in list(self.channels_db.items()):
            if key in self._remote_locked_channels or not isinstance(rec, dict):
                continue
            # WARNING: owner 2026-11-12: a record still flagged as streamed is the server's copy, never this PC's own; folding it in saved the server's channels (09 and 10 switched on, with their schedules) into the User's copy, where they stayed after the server dropped them.
            if rec.get("server_locked", False):
                continue
            clean = copy.deepcopy(rec)
            clean.pop("server_locked", None)
            snap[key] = clean

    def _note_watermark_decision(self, channel_key, text):
        """Writes the watermark decision for a channel once, and again only when it changes."""
        decided = self.__dict__.setdefault("_watermark_decided", {})
        if decided.get(channel_key) != text:
            decided[channel_key] = text
            log.info("[WATERMARK] channel %s: %s", channel_key, text)

    def _server_watermark_file(self, server_host, channel_key, image):
        """Returns the watermark file a streamed channel shows on this PC, or "" for none: the image the server's creator picked (saved here once); else the project's default watermark, this PC's own when it has one and otherwise the one the server sent (saved as this PC's default); else none, and the switch stays off."""
        own_default = os.path.join(resolve_splash_images_dir(), "WATERMARK", "default", "watermark.png")
        legacy_default = os.path.join(resolve_splash_images_dir(), "WATERMARK", "watermark.png")
        if not os.path.isfile(own_default) and os.path.isfile(legacy_default):
            try:
                os.makedirs(os.path.dirname(own_default), exist_ok=True)
                shutil.copy2(legacy_default, own_default)
            except OSError as _copy_err:
                _media_warning("server_watermark_legacy", "[WATERMARK] could not copy the older default watermark to %s: %s", own_default, _copy_err)
        has_default = os.path.isfile(own_default)
        usable = isinstance(image, dict) and bool(image.get("b64")) and bool(image.get("sha"))
        try:
            if usable and not image.get("is_default", False):
                host = re.sub(r"[^A-Za-z0-9_.-]", "_", str(server_host or "server"))[:60] or "server"
                sha = re.sub(r"[^0-9a-f]", "", str(image.get("sha", "")))[:16]
                folder = os.path.join(resolve_splash_images_dir(), "WATERMARK", "_server", host)
                target = os.path.join(folder, "ch%s_%s.png" % (channel_key, sha))
                if not os.path.isfile(target):
                    data = base64.b64decode(image["b64"])
                    os.makedirs(folder, exist_ok=True)
                    for old_name in os.listdir(folder):
                        if old_name.startswith("ch%s_" % channel_key):
                            try:
                                os.remove(os.path.join(folder, old_name))
                            except OSError as _rm_err:
                                _media_warning("server_watermark_old", "[WATERMARK] could not remove an old server watermark %s: %s", old_name, _rm_err)
                    tmp = target + ".tmp"
                    with open(tmp, "wb") as fh:
                        fh.write(data)
                    os.replace(tmp, target)
                    log.info("[WATERMARK] channel %s: saved the watermark the server's creator picked, %s (%d bytes), as %s", channel_key, image.get("name", ""), len(data), target)
                self._note_watermark_decision(channel_key, "shows the image the server picked for it (%s)" % os.path.basename(target))
                return target
            if has_default:
                self._note_watermark_decision(channel_key, "the server picked none, so it shows this PC's own default watermark" if usable or not isinstance(image, dict)
                                              else "the server's image could not be used, so it shows this PC's own default watermark")
                return own_default
            if usable and image.get("is_default", False):
                os.makedirs(os.path.dirname(own_default), exist_ok=True)
                tmp = own_default + ".tmp"
                with open(tmp, "wb") as fh:
                    fh.write(base64.b64decode(image["b64"]))
                os.replace(tmp, own_default)
                self._note_watermark_decision(channel_key, "this PC had no default watermark, so the server's default was saved as %s and is shown" % own_default)
                return own_default
        except Exception as exc:
            _media_warning("server_watermark_save_" + str(channel_key), "[WATERMARK] channel %s: the server's watermark could not be saved here: %s", channel_key, exc)
            if os.path.isfile(own_default):
                self._note_watermark_decision(channel_key, "the server's watermark could not be saved (%s), so it shows this PC's own default watermark" % exc)
                return own_default
        self._note_watermark_decision(channel_key, "the server has the watermark on but there is no watermark to show (none picked, no default on the server or on this PC), so it stays off")
        return ""

    def apply_remote_schedule(self, channels, playback=None, server_host=None, local=False, share_hosts=None):
        """Apply a live Server schedule without destroying local ownership; local=True is a server on this computer opened as a profile, whose own shared folders are this PC's."""
        if not isinstance(channels, dict):
            return False

        normalized = {}
        for key, value in channels.items():
            try:
                channel_num = int(str(key))
            except (TypeError, ValueError) as _swallowed_error:
                _log_swallowed("RetroDatabase.apply_remote_schedule: channel_num = int(str(key))", _swallowed_error)
                continue
            if 5 <= channel_num <= 44 and isinstance(value, dict):
                normalized[str(channel_num).zfill(2)] = value

        if REMOTE_SCHEDULE_BLOCKS_NETWORK_PATHS and not local:
            # WARNING: the one machine this PC is connected to may name files on its own shared folders; every other share and every web address is still left out.
            normalized, _left_out = _without_network_paths(normalized, tuple(share_hosts) if share_hosts else server_host)
            if _left_out:
                _media_warning("remote_network_paths", "[SERVER] left out %d scheduled item(s) from the server that point at a network share or a web address", _left_out)

        with self._remote_schedule_lock:
            if not self._remote_schedule_active:
                self._remote_local_channels_snapshot = copy.deepcopy(self.channels_db)
                self._remote_schedule_active = True

            self._fold_live_unlocked_into_snapshot_locked()
            local_channels = self._remote_local_channels_snapshot or {}
            # WARNING: owner 2026-11-12: only a channel the server put media on is the server's and shows SERVER; every other channel is this PC's own, saved in this PC's own copy and never in the server's file (owner 2026-12-21: and it is off while the server streams).
            locked = {
                channel_key for channel_key, channel in normalized.items()
                if self._remote_channel_has_content(channel)
            }
            remote_channels = self._build_channels_db(normalized)
            live_records = self.channels_db if isinstance(self.channels_db, dict) else {}
            merged = {}

            for channel_num in range(5, 45):
                channel_key = str(channel_num).zfill(2)
                if channel_key in locked:
                    local_record = copy.deepcopy(local_channels.get(channel_key, {}))
                    remote_record = remote_channels.get(channel_key, {})
                    for field in ("schedules", "holiday_schedules"):
                        if field in remote_record:
                            local_record[field] = copy.deepcopy(remote_record[field])
                    # WARNING: a channel the server streams is on here unless the server itself has it off; this PC's own switch (off for every channel but 05) must not hide it. The record is the streamed copy only; save_settings keeps this PC's own records.
                    _incoming = normalized.get(channel_key, {})
                    local_record["active"] = bool(_incoming.get("active", True))
                    for field in ("is_visualizer", "visualizer_style", "block_mode", "scheduling_mode",
                                  "episode_order_mode", "pair_threshold_minutes", "commercials_enabled", "commercial_placement",
                                  "intros_enabled", "outros_enabled", "marathon_anchor_epoch"):
                        if field in _incoming and field in remote_record:
                            local_record[field] = copy.deepcopy(remote_record[field])
                    # WARNING: owner 2026-12-21: the server's station name shows in this PC's guide for a streamed channel; a server too old to send one leaves this PC's own name.
                    if isinstance(_incoming.get("name"), str) and _incoming["name"].strip():
                        local_record["name"] = _incoming["name"].strip()
                    # WARNING: owner 2026-11-11: a style this PC picked for a streamed channel (config "server_visualizer_overrides") wins over the server's; without one the channel follows the server, and a Random style is then drawn from the song so every PC shows the same.
                    _vis_override = ((getattr(self, "config", None) or {}).get("server_visualizer_overrides") or {}).get(channel_key)
                    if isinstance(_vis_override, str) and _vis_override:
                        local_record["visualizer_style"] = _vis_override
                    # WARNING: owner 2026-11-16: the watermark of a streamed channel is the server's: whether it is on and the image itself come with the channel, and this PC only shows them (its own switch for the channel is greyed).
                    local_record["watermark_enabled"] = False
                    local_record.pop("watermark_path", None)
                    # WARNING: owner 2026-12-22: BOTTOM / MIDDLE goes with the server's watermark, so every PC puts it in the same place.
                    if _incoming.get("watermark_position") in ("bottom", "middle"):
                        local_record["watermark_position"] = _incoming["watermark_position"]
                    else:
                        local_record.pop("watermark_position", None)
                    if bool(_incoming.get("watermark_enabled", False)):
                        _wm_file = self._server_watermark_file(server_host, channel_key, _incoming.get("watermark_image"))
                        if _wm_file:
                            local_record["watermark_enabled"] = True
                            local_record["watermark_path"] = _wm_file
                    # WARNING: owner 2026-11-10: a streamed channel follows the server's rotation state, never this PC's own, so every PC on the server airs the same thing at the same moment; the record is the streamed copy only and save_settings keeps this PC's own.
                    for field in ("playback_log", "holiday_playback_log"):
                        if isinstance(_incoming.get(field), dict):
                            local_record[field] = copy.deepcopy(_incoming[field])
                        else:
                            local_record.pop(field, None)
                    _log = local_record.setdefault("playback_log", {})
                    if not isinstance(_log.get("intro_seed"), int) or isinstance(_log.get("intro_seed"), bool):
                        # WARNING: a server that has not drawn this channel's start number yet gives every User the same one, worked out from the server and the channel, so none draws its own.
                        _log["intro_seed"] = int(hashlib.md5(("%s|%s" % (server_host or "", channel_key)).encode("utf-8")).hexdigest()[:12], 16)
                    # WARNING: owner 2026-12-13 (send_logs18 and 21, "cant i just watch a movie from beginning to end"): the record of what is on screen (playback_anchor) lives only in the streamed copy; built again from the copy kept at connect time it was lost every time the server sent its schedule (14:33:56 and 23:56:54), so the movie part on screen had no cut for its break and played on through it. A channel that stays the server's keeps its record.
                    _live = live_records.get(channel_key) or {}
                    if _live.get("server_locked") and isinstance(_live.get("playback_anchor"), dict):
                        local_record["playback_anchor"] = copy.deepcopy(_live["playback_anchor"])
                    else:
                        # WARNING: the record kept at connect time is this PC's own channel's (another file); a channel that just became the server's has none until its first open.
                        local_record.pop("playback_anchor", None)
                    merged[channel_key] = local_record
                    merged[channel_key]["server_locked"] = True
                else:
                    local_record = local_channels.get(channel_key)
                    if local_record is None:
                        local_record = self._build_channels_db({}).get(channel_key, {})
                    merged[channel_key] = copy.deepcopy(local_record)
                    merged[channel_key].pop("server_locked", None)
                    # WARNING: owner 2026-11-12: a channel the server switched on but put no media on is Static, which is not streamed; on this PC's copy it shows as off, unless this PC has put media of its own on that channel.
                    if (normalized.get(channel_key, {}).get("active") is True
                            and not self._remote_channel_has_content(merged[channel_key])):
                        merged[channel_key]["active"] = False
                    # WARNING: owner 2026-12-21 ("only scheduled channels make it through ... its letting regular mode channel 05 through to the profile, which it should also not do"): while a server streams, a channel with no media on it is off, whoever switched it on; the 05 every channel file starts with left a new User on Static. A channel this PC put its own media on for this server stays on. The record kept at connect time (_remote_local_channels_snapshot) is untouched.
                    if not self._remote_channel_has_content(merged[channel_key]):
                        merged[channel_key]["active"] = False

            self.channels_db = merged
            self._remote_locked_channels = locked
            _mode = str((playback or {}).get("screen_mode", "")).strip().lower() if isinstance(playback, dict) else ""
            self.remote_playback = ({"screen_mode": _mode}
                                    if _mode in ("normal", "stretch", "crop", "panscan") else {})
        return True

    def remote_screen_mode_for(self, ch_key):
        """Return the Server's screen mode if ch_key is a Server-streamed channel, else None."""
        try:
            mode = self.remote_playback.get("screen_mode") if self._remote_schedule_active else None
            if mode and str(ch_key).zfill(2) in self._remote_locked_channels:
                return mode
        except Exception as _swallowed_error:
            _log_swallowed("remote_screen_mode_for: mode = self.remote_playback.get('screen_mode') if self._remo", _swallowed_error)
        return None

    def disconnect_remote_schedule(self):
        """Restore the exact local channel state captured at connect time."""
        with self._remote_schedule_lock:
            if not self._remote_schedule_active:
                return False
            self._fold_live_unlocked_into_snapshot_locked()
            restored = copy.deepcopy(self._remote_local_channels_snapshot or {})
            self.channels_db = restored
            self._remote_schedule_active = False
            self._remote_local_channels_snapshot = None
            self._remote_locked_channels = set()
            self.remote_playback = {}
        self._start_resume_probe(self.channels_db)
        return True

    # ========================================================================
    # SECTION: Server slot management
    # ========================================================================

    SERVER_SLOT_IDS = tuple(f"server{i}" for i in range(1, 7))
    SERVER_SLOT_SCHEMA_VERSION = 1

    @staticmethod
    def server_folder_name(names, slot_id):
        """Folder name for a server: its name with the characters Windows does not allow removed; a second server with the same name gets its slot id added so two never share a folder."""
        base = _folder_safe_name(names.get(slot_id), slot_id)
        for other_id, other_name in names.items():
            if other_id != slot_id and _folder_safe_name(other_name, other_id).lower() == base.lower() and other_id < slot_id:
                return "%s (%s)" % (base, slot_id)
        return base

    def server_slot_root(self):
        """<server data folder>/server: one folder per server this computer shares, each holding only that server's channel setup."""
        return os.path.join(server_data_dir(self.base_dir), "server")

    def user_profile_root(self):
        """<server data folder>/user: one folder per server this computer streams from, each holding that server's channels plus this user's own."""
        return os.path.join(server_data_dir(self.base_dir), "user")

    def get_server_slot_path(self, slot_id, names=None):
        """Resolve a slot_id ('server1'..'server6') to <base_dir>/server/.json/server/<server name>/retro.config.json."""
        names = self.config.get("server_slots", {}) if names is None else names
        return os.path.join(self.server_slot_root(), self.server_folder_name(names, slot_id), "retro.config.json")

    def get_user_profile_path(self, server_name):
        """Resolve a server's name to <base_dir>/server/.json/user/<server name>/retro.config.json."""
        return os.path.join(self.user_profile_root(), _folder_safe_name(server_name, "server"), "retro.config.json")

    def list_server_slots(self):
        """Return [(slot_id, name), ...] for every named slot in insertion order."""
        server_slots = self.config.get("server_slots", {})
        return [(slot_id, name) for slot_id, name in server_slots.items()]

    def next_free_server_slot(self):
        """First unused slot id (1-6), or None if all 6 are already taken."""
        used = set(self.config.get("server_slots", {}).keys())
        for slot_id in self.SERVER_SLOT_IDS:
            if slot_id not in used:
                return slot_id
        return None

    def _adopt_old_server_folder(self, slot_id):
        """Move a server folder made by an earlier version (server/.json/serverN) to its new place, dropping the loudness and media_library copies it no longer uses."""
        old_dir = os.path.join(server_data_dir(self.base_dir), slot_id)
        new_dir = os.path.dirname(self.get_server_slot_path(slot_id))
        if not os.path.isdir(old_dir) or os.path.exists(new_dir):
            return
        try:
            os.makedirs(os.path.dirname(new_dir), exist_ok=True)
            os.replace(old_dir, new_dir)
            for old_copy in ("loudness", "media_library"):
                shutil.rmtree(os.path.join(new_dir, old_copy), ignore_errors=True)
        except OSError as move_err:
            _media_warning("server_folder_adopt_error", "[SERVER SLOT] could not move the old folder of %s: %s", slot_id, move_err)

    def create_server_slot(self, name, slot_id=None):
        """Create a named server slot (the given slot_id, else the first free one) with an empty channels file and save the name-to-slot mapping in config."""
        if slot_id is None:
            slot_id = self.next_free_server_slot()
        if slot_id is None or slot_id not in self.SERVER_SLOT_IDS or slot_id in self.config.get("server_slots", {}):
            return None
        server_slots = dict(self.config.get("server_slots", {}))
        server_slots[slot_id] = name
        path = self.get_server_slot_path(slot_id, server_slots)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp_path = path + ".tmp"
            with open(tmp_path, "w") as f:
                json.dump(
                    {"schema_version": self.SERVER_SLOT_SCHEMA_VERSION, "channels": {}},
                    f, indent=4,
                )
            _replace_with_retry(tmp_path, path)
        except Exception as create_err:
            log.error("Slot file create failed path=%s: %s", path, create_err)
            return None
        self.config["server_slots"] = server_slots
        self.save_config()
        return slot_id

    def rename_server_slot(self, slot_id, new_name):
        """Change a server's name and move its folder to the new name."""
        server_slots = dict(self.config.get("server_slots", {}))
        if slot_id not in server_slots:
            return False
        old_dir = os.path.dirname(self.get_server_slot_path(slot_id))
        renamed = dict(server_slots)
        renamed[slot_id] = new_name
        new_dir = os.path.dirname(self.get_server_slot_path(slot_id, renamed))
        if old_dir != new_dir and os.path.isdir(old_dir):
            if self.channels_path == self.get_server_slot_path(slot_id):
                self.save_channels(force=True)
            try:
                os.replace(old_dir, new_dir)
            except OSError as move_err:
                _media_warning("server_folder_rename_error", "[SERVER SLOT] could not rename the folder of %s: %s", slot_id, move_err)
                return False
            if self.channels_path == os.path.join(old_dir, "retro.config.json"):
                self.channels_path = os.path.join(new_dir, "retro.config.json")
        self.config["server_slots"] = renamed
        self.save_config()
        return True

    def delete_server_slot(self, slot_id):
        """Remove a named slot and delete its whole folder (its channel file)."""
        server_slots = dict(self.config.get("server_slots", {}))
        if slot_id not in server_slots:
            return False

        slot_path = self.get_server_slot_path(slot_id)
        if self.channels_path == slot_path:
            self.reload_channels_from(self.config_path)
            self.config["active_server_slot"] = None

        del server_slots[slot_id]
        self.config["server_slots"] = server_slots
        self.save_config()

        slot_dir = os.path.dirname(slot_path)
        server_root = self.server_slot_root()
        try:
            if os.path.isdir(slot_dir) and os.path.commonpath(
                [os.path.abspath(slot_dir), os.path.abspath(server_root)]
            ) == os.path.abspath(server_root):
                for attempt in range(CONFIG_REPLACE_RETRIES):
                    try:
                        shutil.rmtree(slot_dir)
                        break
                    except PermissionError:
                        if attempt == CONFIG_REPLACE_RETRIES - 1:
                            raise
                        time.sleep(CONFIG_REPLACE_RETRY_DELAY_S)
        except Exception as delete_err:
            _media_warning(
                "server_slot_delete_error",
                "[DB ERR] Could not delete server slot folder %s: %s",
                slot_dir, delete_err,
            )
            return False
        return True

    # ========================================================================
    # SECTION: Make active / leave server mode
    # ========================================================================

    def make_server_slot_active(self, slot_id):
        """Flush channels_db to the current channels_path, then redirect channels_db to slot_id's own file."""
        server_slots = self.config.get("server_slots", {})
        if slot_id not in server_slots:
            return False
        self._adopt_old_server_folder(slot_id)
        if self._remote_schedule_active:
            self.disconnect_remote_schedule()
        self.user_profile_path = None
        self.reload_channels_from(self.get_server_slot_path(slot_id))
        self.config["active_server_slot"] = slot_id
        self._lock_channels_of_a_picked_profile()
        self.save_config()
        return True

    def _ensure_user_profile_file(self, path, server_name):
        """Makes this User's own copy for a server (channels only, none yet) when it is missing; False when it could not be made."""
        if os.path.exists(path):
            return True
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp_path = path + ".tmp"
            with open(tmp_path, "w") as f:
                json.dump({"schema_version": self.SERVER_SLOT_SCHEMA_VERSION, "server_name": server_name, "channels": {}}, f, indent=4)
            _replace_with_retry(tmp_path, path)
            return True
        except Exception as create_err:
            log.error("User profile file create failed path=%s: %s", path, create_err)
            return False

    def open_local_profile_as_user(self, slot_id):
        """A User picks a server that lives on this computer: this User's own copy for it is opened and the server's channels with media go on top of it as the server's (locked); every other channel is this User's, saved in the copy and never in the server's file."""
        # WARNING: owner 2026-11-12: a profile on this computer opens like a streamed server, never as the server's own file, so nothing a User adds can be written into it.
        names = self.config.get("server_slots", {})
        if slot_id not in names:
            return False
        if self._remote_schedule_active:
            self.disconnect_remote_schedule()
        slot_channels = self._read_channels_file(self.get_server_slot_path(slot_id))
        if not self.enter_user_profile(names[slot_id]):
            return False
        self.config["active_server_slot"] = None
        self.apply_remote_schedule(slot_channels, None, None, local=True)
        self.save_config()
        return True

    def enter_user_profile(self, server_name):
        """Switch channels_db to this user's own file for a server they stream from (made the first time, with channels only); settings stay in the main settings file."""
        path = self.get_user_profile_path(server_name)
        if not self._ensure_user_profile_file(path, server_name):
            return False
        self.reload_channels_from(path)
        self.user_profile_path = path
        return True

    def _remove_server_data_folder(self, folder):
        """Deletes one folder inside the server data folder (never anything outside it); True when it is gone."""
        data_root = os.path.abspath(server_data_dir(self.base_dir))
        target = os.path.abspath(folder)
        try:
            if os.path.commonpath([target, data_root]) != data_root or target == data_root:
                return False
            if os.path.isdir(target):
                shutil.rmtree(target)
            return True
        except Exception as remove_err:
            _media_warning("server_data_remove_error", "[SERVER DATA] could not delete %s: %s", target, remove_err)
            return False

    def clear_user_copies_once(self):
        """One time, at the first start of the build that stops server channels leaking into a User's copy: deletes every User copy (the folders under server/.json/user), because the copies made by earlier builds hold channels that were never the User's (the 2026-11-12 logs: a copy that held channels 09 and 10 of the server). A copy is made fresh again at the next pick; the servers' own folders are never touched."""
        # WARNING: owner 2026-11-12: runs once (config "user_copies_cleared"), never again, so channels a User adds to a copy from now on are kept.
        if self.config.get("user_copies_cleared") == 1:
            return False
        removed = self._remove_server_data_folder(self.user_profile_root())
        self.config["user_copies_cleared"] = 1
        self.save_settings()
        log.info("[SERVER DATA] the User copies made by earlier builds were deleted once (done=%s)", removed)
        return removed

    def leave_server_slot(self):
        """Redirect channels_db back to the main project's channel data."""
        if self.config.get("active_server_slot") is None and self.channels_path == self.config_path:
            return
        self.reload_channels_from(self.config_path)
        self.user_profile_path = None
        self.config["active_server_slot"] = None
        self.save_config()

    # ========================================================================
    # SECTION: Settings load & save
    # ========================================================================

    def _log_settings_loaded(self, raw_config):
        """Writes one [SETTINGS LOAD] line: the file read, its size, and the values of the main look and picture settings as the file held them (MISSING when the file had none), so a setting that comes up at its default can be told from one that was never saved."""
        try:
            keys = ("screen_mode", "current_theme", "theme_ui_hue", "theme_bg_hue", "menu_opacity", "brightness", "contrast", "color", "sharpness", "tint", "vlc_decode_res", "bezel_style")
            shown = ", ".join("%s=%s" % (k, raw_config.get(k, "MISSING")) for k in keys)
            log.info("[SETTINGS LOAD] %s, %d bytes, %d setting(s): %s", self.config_path, os.path.getsize(self.config_path), len(raw_config), shown)
        except Exception as note_err:
            log.warning("[SETTINGS LOAD] could not describe the settings file: %s", note_err)

    @staticmethod
    def _regular_channels_summary(channels):
        """{channel: (on, number of files in its schedules)} of a channel set, for the [REGULAR CHANNELS] lines."""
        out = {}
        for key, channel in (channels or {}).items():
            if not isinstance(channel, dict):
                continue
            files = sum(len(items) for items in (channel.get("schedules") or {}).values() if isinstance(items, list))
            out[str(key)] = (bool(channel.get("active")), files)
        return out

    def _note_regular_channels(self, channels, why):
        """Logs the regular channels (the ones kept in retro_config.json) at start, and after that every write that turns one on or off or changes how many files it holds, so a regular set that changed can be traced to the moment it was written."""
        # WARNING: owner 2026-12-02 (send_logs13, "why is channel 09 on and did i lose channel 05 and 06 ... or lost scheduling for regular"): the regular set had ch05 and ch09 on with nothing scheduled, and no log said when it became that.
        try:
            now = self._regular_channels_summary(channels)
            before = getattr(self, "_regular_channels_seen", None)
            self._regular_channels_seen = now
            if before is None:
                shown = ["ch%s %s (%d files)" % (k, "on" if on else "off", n) for k, (on, n) in sorted(now.items()) if on or n]
                log.info("[REGULAR CHANNELS] %s: %s", why, "; ".join(shown) or "no channel is on or holds files")
                return
            changes = []
            for k in sorted(set(before) | set(now)):
                b_on, b_n = before.get(k, (False, 0))
                n_on, n_n = now.get(k, (False, 0))
                if b_on != n_on:
                    changes.append("ch%s turned %s (%d files)" % (k, "on" if n_on else "off", n_n))
                if b_n != n_n:
                    changes.append("ch%s files %d -> %d" % (k, b_n, n_n))
            if changes:
                log.warning("[REGULAR CHANNELS] changed by a %s: %s", why, "; ".join(changes))
        except Exception as _swallowed_error:
            _log_swallowed("_note_regular_channels", _swallowed_error)

    def _back_up_loaded_settings(self):
        """Copies the settings file that just loaded to logs/config_backups/retro_config_<time>.json and keeps the newest CONFIG_BACKUPS_KEPT copies, so a settings file that is lost or overwritten can be put back by copying one."""
        try:
            folder = os.path.join(self.logs_dir, "config_backups")
            os.makedirs(folder, exist_ok=True)
            target = os.path.join(folder, "retro_config_%s.json" % time.strftime("%Y%m%d-%H%M%S"))
            shutil.copy2(self.config_path, target)
            old = sorted(n for n in os.listdir(folder) if n.startswith("retro_config_") and n.endswith(".json"))
            for name in old[:-CONFIG_BACKUPS_KEPT]:
                os.remove(os.path.join(folder, name))
        except Exception as backup_err:
            log.warning("[SETTINGS LOAD] could not back up the settings file: %s", backup_err)

    def load_settings_async(self):
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r") as f:
                    data = json.load(f)
                self.config = self._apply_config_defaults(data.get("config", {}))
                raw_channels = data.get("channels", {})
                self._log_settings_loaded(data.get("config", {}))
                self._regular_channels_seen = None
                self._note_regular_channels(raw_channels, "start (retro_config.json as it loaded)")
                self._back_up_loaded_settings()

                self._main_channels_cache = raw_channels
                for _old_slot_id in list(self.config.get("server_slots", {})):
                    self._adopt_old_server_folder(_old_slot_id)
                # WARNING: owner 2026-11-11: one start for every case. A server still saved as active (a server being edited) starts on the main channel file, because the menu would say the server's file is open while every edit went into the user's own file; a User's picked profile on this computer starts on that profile's channel file. Both go through the same load below, so the first file is probed and the picture comes the same way.
                _start_raw_channels = raw_channels
                _start_overlay = None
                _starting = self.channels_path == self.config_path
                if _starting and self.config.get("active_server_slot") is not None and isinstance(self.config.get("last_server_pick"), dict) \
                        and self.config.get("last_server_pick", {}).get("name") and self.config.get("server_mode_enabled", False):
                    # WARNING: owner 2026-12-05 (send_logs32): "when i reboot, i should have gone from editing mode back to the last profile and channel i was on unless that profile channel was cleared"; a start that finds a server left being edited goes back to the profile last picked to watch, as a User.
                    log.info("[SERVER SLOT] %s was being edited when the app stopped; the start goes back to the profile last watched, %s, as a User",
                             self.config.get("active_server_slot"), self.config["last_server_pick"].get("name"))
                    self.config["server_role"] = "user"
                    self.started_after_editing = True
                if _starting:
                    _start_slot = self.saved_local_profile_slot()
                    if _start_slot is not None:
                        _start_name = self.config.get("server_slots", {}).get(_start_slot)
                        _start_copy = self.get_user_profile_path(_start_name)
                        self.config["active_server_slot"] = None
                        if self._ensure_user_profile_file(_start_copy, _start_name):
                            self.channels_path = _start_copy
                            self.user_profile_path = _start_copy
                            _start_overlay = self._read_channels_file(self.get_server_slot_path(_start_slot))
                            _start_raw_channels = self._read_channels_file(_start_copy)
                            log.info("[SERVER SLOT] starting on the saved profile %s with this User's own copy", _start_slot)
                    elif self.config.get("active_server_slot") is not None:
                        # WARNING: owner 2026-11-15: a server left under construction (the app was killed, not closed) is ended at the next start; the start is the last picked profile or the regular channels, never the server being built.
                        log.info("[SERVER SLOT] %s was left under construction when the app last stopped; it is closed and the start goes to the last picked profile or the regular channels", self.config.get("active_server_slot"))
                        self.config["active_server_slot"] = None

                if _starting:
                    self.channels_db = self._build_channels_db(_start_raw_channels)
                    self._lock_channels_of_a_picked_profile()
                    if _start_overlay is not None:
                        self.apply_remote_schedule(_start_overlay, None, None, local=True)
                    self._load_playback_anchors()
                    self.ready_flag = True
                    self.ready_event.set()
                    self._start_resume_probe(self.channels_db)
                else:
                    self.ready_flag = True
                    self.ready_event.set()
                    self._load_channels_from_path(self.channels_path)

                if self.channels_path == self.config_path or self.user_profile_path is None:
                    self.clear_user_copies_once()
                return
            except Exception as load_err:
                _media_warning(
                    "settings_load_error",
                    "[DB ERROR] Settings reload recovery pass triggered: %s",
                    load_err,
                )
                self._recovered_from_load_error = True
                try:
                    if os.path.exists(self.config_path):
                        backup_path = self.config_path + f".corrupt-{int(time.time())}.bak"
                        shutil.copy2(self.config_path, backup_path)
                except Exception as backup_err:
                    _media_warning(
                        "settings_backup_error",
                        "[DB ERROR] Could not back up unparsed settings file: %s",
                        backup_err,
                    )

        self.config = {
            "global_volume": 70,
            "current_theme": "DefaultBlueGreen",
            "show_controls_on_launch": True,
            "tv_guide_enabled": True,
            "start_on_boot": False,
            "mouse_enabled": False,
            "kiosk_mode_enabled": False,
            "server_mode_enabled": False,
            "is_muted": False,
            "audio_stereo": True,
            "brightness": 50,
            "contrast": 50,
            "color": 50,
            "sharpness": 50,
            "tint": 50,
            "vlc_decode_res": "sd",
            "theme_ui_color": "Green",
            "theme_bg_hue": 220,
            "theme_ui_hue": 140,
            "transition_type": "black",
            "letterbox_color": "black",
            "static_noise_color": "white",
            "_static_color_migrated": True,
            "volume_bar_style": "1",
            "aspect_ratio": "16:9",
            "fake_43_border_enabled": False,
            "bezel_style": 1,
            "fake_43_scanlines_enabled": False,
            "fake_static_noise_enabled": False,
            "loudness_scan_enabled": True,
            "screen_mode": "normal",
            "dvd_screen_mode": "normal",
            "pixel_orbiter_enabled": True,
            "burn_in_protection_skip_confirm": False,
            "console_bezel_skip_confirm": False,
            "program_bezel_skip_confirm": False,
            "pixel_orbiter_skip_confirm": False,
            "ch03_screensaver_skip_confirm": False,
            "screen_offset_x": 0,
            "screen_offset_y": 0,
            "screen_edge_left": 0,
            "screen_edge_right": 0,
            "screen_edge_top": 0,
            "screen_edge_bottom": 0,
            "remote_bindings": {},
        }

        self._main_channels_cache = {}
        self.channels_db = self._build_channels_db({})
        if not getattr(self, "_recovered_from_load_error", False):
            self.save_settings()
        self.ready_flag = True
        self.ready_event.set()
        self._start_resume_probe(self.channels_db)

    def _next_save_generation(self):
        with self._save_request_lock:
            self._save_generation += 1
            return self._save_generation

    def _next_channels_save_generation(self):
        with self._save_request_lock:
            self._channels_save_generation += 1
            return self._channels_save_generation

    def _snapshot_config(self):
        """Return a stable copy of just the config tree."""
        for attempt in range(8):
            try:
                return copy.deepcopy(self.config)
            except RuntimeError as snapshot_err:
                if attempt == 7:
                    _media_warning(
                        "config_snapshot_retries_exhausted",
                        "[DB ERR] Config snapshot retries exhausted (%s); "
                        "skipping this write.",
                        snapshot_err,
                    )
                    return None
                time.sleep(0.01 * (attempt + 1))
            except Exception as snapshot_err:
                _media_warning(
                    "config_snapshot_error",
                    "[DB ERR] Config snapshot failed: %s; skipping this write.",
                    snapshot_err,
                )
                return None

    def _snapshot_channels(self):
        """Return a stable copy of just the channels tree."""
        for attempt in range(8):
            try:
                # WARNING: save_settings() must keep saving the user's local records, never streamed records or transient server_locked flags.
                with self._remote_schedule_lock:
                    self._fold_live_unlocked_into_snapshot_locked()
                    source = (
                        self._remote_local_channels_snapshot
                        if self._remote_schedule_active
                        and self._remote_local_channels_snapshot is not None
                        else self.channels_db
                    )
                    saved = without_runtime_channel_keys(copy.deepcopy(source))
                    for key, originals in (getattr(self, "_profile_unoverridden", None) or {}).items():
                        if isinstance(saved.get(key), dict):
                            for field, value in originals.items():
                                if value is None:
                                    saved[key].pop(field, None)
                                else:
                                    saved[key][field] = value
                    return saved
            except RuntimeError as snapshot_err:
                if attempt == 7:
                    _media_warning(
                        "channels_snapshot_retries_exhausted",
                        "[DB ERR] Channels snapshot retries exhausted (%s); "
                        "skipping this write.",
                        snapshot_err,
                    )
                    return None
                time.sleep(0.01 * (attempt + 1))
            except Exception as snapshot_err:
                _media_warning(
                    "channels_snapshot_error",
                    "[DB ERR] Channels snapshot failed: %s; skipping this write.",
                    snapshot_err,
                )
                return None

    def _snapshot_playback_anchors(self):
        """Return a stable copy of just the per-channel playback_anchor data."""
        for attempt in range(8):
            try:
                with self._channels_lock:
                    return {
                        ch_key: copy.deepcopy(ch.get("playback_anchor"))
                        for ch_key, ch in self.channels_db.items()
                        if ch.get("playback_anchor")
                    }
            except RuntimeError as snapshot_err:
                if attempt == 7:
                    _media_warning(
                        "runtime_snapshot_retries_exhausted",
                        "[DB ERR] Playback-anchor snapshot retries exhausted (%s); "
                        "skipping this write.",
                        snapshot_err,
                    )
                    return None
                time.sleep(0.01 * (attempt + 1))
            except Exception as snapshot_err:
                _media_warning(
                    "runtime_snapshot_error",
                    "[DB ERR] Playback-anchor snapshot failed: %s; skipping this write.",
                    snapshot_err,
                )
                return None

    def _next_runtime_save_generation(self):
        with self._save_request_lock:
            self._runtime_save_generation += 1
            return self._runtime_save_generation

    def _write_runtime_snapshot(self, anchors_snapshot, generation):
        """Atomically write runtime_path unless this write is stale."""
        try:
            with self._runtime_lock:
                with self._save_request_lock:
                    if generation != self._runtime_save_generation:
                        return
                tmp_path = self.runtime_path + ".tmp"
                self._atomic_write_json(tmp_path, self.runtime_path, {"anchors": anchors_snapshot})
        except Exception as save_err:
            log.error("Runtime (playback_anchor) write failed path=%s: %s", self.runtime_path, save_err)

    def save_playback_anchor(self, force=False):
        """Persist just the runtime playback_anchor data."""
        if not getattr(self, "ready_flag", False):
            return
        anchors_snapshot = self._snapshot_playback_anchors()
        if anchors_snapshot is None:
            return
        generation = self._next_runtime_save_generation()
        if force:
            self._write_runtime_snapshot(anchors_snapshot, generation)
        else:
            job_manager.start("WriteRuntimeSnapshot", self._write_runtime_snapshot, args=(anchors_snapshot, generation), lane="writer")

    def _load_playback_anchors(self):
        """Merge runtime_path's anchors back into an already-built channels_db."""
        if not os.path.exists(self.runtime_path):
            return
        try:
            with open(self.runtime_path, "r") as f:
                data = json.load(f)
            anchors = data.get("anchors", {})
            for ch_key, anchor in anchors.items():
                if ch_key in self.channels_db and isinstance(anchor, dict):
                    self.channels_db[ch_key]["playback_anchor"] = anchor
        except Exception as load_err:
            _media_warning(
                "runtime_load_error",
                "[DB ERR] Playback-anchor runtime load failed path=%s: %s (continuing "
                "without prior anchors -- never fatal, since anchors are never trusted "
                "to resume playback across a restart anyway)",
                self.runtime_path, load_err,
            )

    @staticmethod
    def _atomic_write_json(tmp_path, final_path, data):
        """Write `data` to `tmp_path` as JSON, fsync, then atomically rename onto `final_path`."""
        os.makedirs(os.path.dirname(tmp_path) or ".", exist_ok=True)
        with open(tmp_path, "w") as f:
            json.dump(data, f, indent=4)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp_path, final_path)

    def _write_config_snapshot(self, config_snapshot, generation):
        """Atomically write config_path unless this write is stale."""
        try:
            with self._save_lock:
                with self._save_request_lock:
                    if generation != self._save_generation:
                        return
                tmp_path = os.path.join(self.logs_dir, "retro_config.json.tmp")
                self._atomic_write_json(
                    tmp_path, self.config_path,
                    {"config": config_snapshot, "channels": self._main_channels_cache},
                )
            self._note_regular_channels(self._main_channels_cache, "settings save while a profile or server held the channels")
        except Exception as save_err:
            log.error("Main config write failed path=%s: %s", self.config_path, save_err)

    def _write_channels_snapshot(self, channels_snapshot, path, generation):
        """Atomically write `path` (whichever file channels_path currently points at) unless this write is stale."""
        try:
            with self._channels_lock:
                with self._save_request_lock:
                    if generation != self._channels_save_generation:
                        return
                if path == self.config_path:
                    self._main_channels_cache = channels_snapshot
                    with self._save_lock:
                        tmp_path = os.path.join(self.logs_dir, "retro_config.json.tmp")
                        self._atomic_write_json(
                            tmp_path, self.config_path,
                            {"config": copy.deepcopy(self.config), "channels": channels_snapshot},
                        )
                    self._note_regular_channels(channels_snapshot, "channels save")
                else:
                    dir_name = os.path.dirname(path)
                    if dir_name:
                        os.makedirs(dir_name, exist_ok=True)
                    tmp_path = path + ".tmp"
                    self._atomic_write_json(tmp_path, path, {"channels": channels_snapshot})
        except Exception as save_err:
            log.error("Channel source write failed path=%s: %s", path, save_err)

    def save_config(self):
        """Save db.config: through the settings writer while the channels live in retro_config.json, or now, with the main channels kept aside, while a server slot holds the channels."""
        if not getattr(self, "ready_flag", False):
            return
        if self.channels_path == self.config_path:
            self._request_deferred_save()
            return
        config_snapshot = self._snapshot_config()
        if config_snapshot is None:
            return
        self._write_config_snapshot(config_snapshot, self._next_save_generation())

    def save_channels(self, force=False):
        """Save db.channels_db to wherever channels_path currently points."""
        if not getattr(self, "ready_flag", False):
            return
        channels_snapshot = self._snapshot_channels()
        if channels_snapshot is None:
            return
        generation = self._next_channels_save_generation()
        path = self.channels_path
        if force:
            self._write_channels_snapshot(channels_snapshot, path, generation)
        else:
            job_manager.start("WriteChannelsSnapshot", self._write_channels_snapshot, args=(channels_snapshot, path, generation), lane="writer")

    def settings_change_count(self):
        """A number that moves on every time a settings save is asked for, so a reader can tell the channels or settings may have changed."""
        return getattr(self, "_settings_change_count", 0)

    def save_settings(self):
        """Asks the settings writer to save config and channels within SETTINGS_SAVE_DELAY_SECONDS; never writes on the caller's thread."""
        if not getattr(self, "ready_flag", False):
            return
        self._request_deferred_save()

    def save_settings_async(self, force=False):
        """Asks the settings writer to save config and channels; force=True also writes it now on the caller's thread and returns when it is on disk."""
        if not getattr(self, "ready_flag", False):
            return
        self._request_deferred_save()
        if force:
            self.flush_settings()

    # ========================================================================
    # SECTION: Settings writer thread
    # ========================================================================

    def _request_deferred_save(self):
        """Marks the settings as changed; the SettingsWriter thread writes them SETTINGS_SAVE_DELAY_SECONDS after the first unsaved request, with every change asked for in between. Each listener in SETTINGS_CHANGE_LISTENERS is told at once."""
        for _listener in list(SETTINGS_CHANGE_LISTENERS):
            try:
                _listener()
            except Exception as _swallowed_error:
                _log_swallowed("_request_deferred_save: a settings listener", _swallowed_error)
        with self._deferred_save_cond:
            self._settings_save_stats["requests"] += 1
            self._settings_change_count = getattr(self, "_settings_change_count", 0) + 1
            if self._deferred_save_due is None:
                self._deferred_save_due = time.monotonic() + SETTINGS_SAVE_DELAY_SECONDS
            if self._deferred_save_thread is None or not self._deferred_save_thread.is_alive():
                self._deferred_save_thread = job_manager.thread("SettingsWriter", self._deferred_save_worker, lane="writer", loop=True)
                self._deferred_save_thread.start()
            self._deferred_save_cond.notify_all()

    def _deferred_save_worker(self):
        """SettingsWriter thread: waits for a request, waits out its delay, then writes."""
        while True:
            with self._deferred_save_cond:
                while True:
                    due = self._deferred_save_due
                    if due is None:
                        self._deferred_save_cond.wait()
                        continue
                    left = due - time.monotonic()
                    if left <= 0:
                        self._deferred_save_due = None
                        break
                    self._deferred_save_cond.wait(timeout=left)
            try:
                self._write_settings_now()
            except Exception as write_err:
                log.error("[SETTINGS SAVE] the settings writer failed: %s: %s", type(write_err).__name__, write_err)

    def flush_settings(self):
        """Writes a settings save that is still waiting, now, on the caller's thread, and waits for a write already running; the quit path calls it."""
        if not getattr(self, "ready_flag", False):
            return
        with self._deferred_save_cond:
            waiting = self._deferred_save_due is not None
            self._deferred_save_due = None
        if waiting:
            self._write_settings_now()
        else:
            with self._settings_write_lock:
                pass

    def _encode_main_settings(self):
        """Returns the text of retro_config.json (compact JSON of config and channels, runtime-only keys left out), or None when it cannot be made."""
        # WARNING: the lists are copied first, each in one step (Python lets no other thread change a list while list() copies it), so every list in the file holds one moment's entries; the text is then made from the copies in pieces of SETTINGS_SAVE_PIECE_ENTRIES with a turn for the screen between them (one json.dumps of the whole 4 MB tree held the screen 32 ms, N13).
        try:
            with self._remote_schedule_lock:
                if self._remote_schedule_active and self._remote_local_channels_snapshot is not None:
                    self._fold_live_unlocked_into_snapshot_locked()
                    source = self._remote_local_channels_snapshot
                else:
                    source = self.channels_db
                channels_view = {}
                for key, info in list(source.items()):
                    if isinstance(info, dict):
                        info = _settings_snapshot(info)
                        for runtime_key in RUNTIME_ONLY_CHANNEL_KEYS:
                            info.pop(runtime_key, None)
                    channels_view[key] = info
                config_text = json.dumps(self.config)
            pieces = ['{"config": ', config_text, ', "channels": ']
            _settings_text_pieces(channels_view, pieces)
            pieces.append("}")
            return "".join(pieces)
        except Exception as encode_err:
            log.error("[SETTINGS SAVE] the settings could not be turned into JSON, nothing written: %s: %s",
                      type(encode_err).__name__, encode_err)
            return None

    @staticmethod
    def _atomic_write_text(tmp_path, final_path, text):
        """Writes text to tmp_path, fsyncs it, then renames it onto final_path."""
        os.makedirs(os.path.dirname(tmp_path) or ".", exist_ok=True)
        with open(tmp_path, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp_path, final_path)

    def _write_settings_now(self):
        """Writes config and channels on this thread: retro_config.json in one compact write, or, while a server slot holds the channels, the config file and the slot file as before."""
        if not getattr(self, "ready_flag", False):
            return
        with self._settings_write_lock:
            with self._channels_source_lock:
                if self.channels_path != self.config_path:
                    try:
                        self.save_config()
                        self.save_channels(force=True)
                    except Exception as save_err:
                        log.error("[SETTINGS SAVE] writing the config and the server slot's channels failed: %s", save_err)
                    return
                started = time.perf_counter()
                text = self._encode_main_settings()
                encoded = time.perf_counter()
                if text is None:
                    return
                generation = self._next_save_generation()
                try:
                    with self._save_lock:
                        with self._save_request_lock:
                            if generation != self._save_generation:
                                return
                        self._atomic_write_text(os.path.join(self.logs_dir, "retro_config.json.tmp"), self.config_path, text)
                except Exception as save_err:
                    log.error("[SETTINGS SAVE] writing %s failed: %s: %s", self.config_path, type(save_err).__name__, save_err)
                    return
                written = time.perf_counter()
                self._note_regular_channels(self.channels_db, "settings save")
            self._note_settings_write((encoded - started) * 1000.0, (written - encoded) * 1000.0, len(text))

    def _note_settings_write(self, encode_ms, write_ms, size):
        """Counts one settings write and writes the [SETTINGS SAVE] summary at most once per SETTINGS_SAVE_REPORT_SECONDS."""
        with self._deferred_save_cond:
            stats = self._settings_save_stats
            stats["writes"] += 1
            stats["bytes"] = size
            stats["encode_ms"] += encode_ms
            stats["encode_max_ms"] = max(stats["encode_max_ms"], encode_ms)
            stats["write_ms"] += write_ms
            stats["write_max_ms"] = max(stats["write_max_ms"], write_ms)
            now = time.monotonic()
            if now - stats["since"] < SETTINGS_SAVE_REPORT_SECONDS:
                return
            line = ("[SETTINGS SAVE] %d write(s) for %d request(s) in the last %.0fs; retro_config.json %.1f MB; "
                    "making the text avg %.0f ms max %.0f ms (in pieces, the screen gets a turn between them); writing to disk avg %.0f ms max %.0f ms (in the background)"
                    % (stats["writes"], stats["requests"], now - stats["since"], stats["bytes"] / 1048576.0,
                       stats["encode_ms"] / stats["writes"], stats["encode_max_ms"],
                       stats["write_ms"] / stats["writes"], stats["write_max_ms"]))
            self._settings_save_stats = {"writes": 0, "requests": 0, "bytes": size, "encode_ms": 0.0, "encode_max_ms": 0.0,
                                         "write_ms": 0.0, "write_max_ms": 0.0, "since": now}
        log.info(line)


# ============================================================================
# SECTION: Exports
# ============================================================================
__all__ = [
    "ASR_REASON_EXTRACT_FAILED", "ASR_REASON_INTERRUPTED", "ASR_REASON_NO_AUDIO",
    "ASR_REASON_NO_SPEECH", "ASR_REASON_SUCCESS", "ASR_REASON_TRANSCRIBE_FAILED",
    "ASR_REASON_UNAVAILABLE", "AUDIO_DISPLAY_EXTS", "CAPTION_SIDECAR_EXTS",
    "COMMERCIAL_BUNDLE_CEILINGS", "COMMERCIAL_MAX_SECONDS", "COMPRESSOR_ATTACK_MS",
    "COMPRESSOR_BAKE_VERSION", "COMPRESSOR_KNEE_DB", "COMPRESSOR_MAKEUP_DB", "COMPRESSOR_RATIO",
    "COMPRESSOR_RELEASE_MS", "COMPRESSOR_THRESHOLD_DB", "CRT_WARP_ACTIVE", "DRIVE_CDROM",
    "FAST_DISK_IO_MAX_CONCURRENT", "LEFTOVERS_TITLE", "LIVE_CAPTION_CHUNK_SEC",
    "LIVE_CAPTION_LEAD_SEC", "LIVE_CAPTION_MAX_LEAD_SEC", "LIVE_CAPTION_READY_DEADLINE_SEC",
    "LOUDNESS_CONVERGENCE_DB", "LOUDNESS_WINDOW_DISAGREE_LU",
"LOUDNESS_GAIN_CEILING", "LOUDNESS_GAIN_SCAN_VERSION", "OWNER_GAIN_SCAN_VERSION", "LOUDNESS_GAIN_FLOOR", "LOUDNESS_GAIN_FLOOR_STANDARD",
    "LOUDNESS_PROBE_MAX_CONCURRENT", "LOUDNESS_WIDE_LRA_FLAG_LU",
    "LiveCaptionSession",
    "LoudnessProbeTimeoutError", "MOVIES_PER_BLOCK", "MOVIE_HEAVY_RATIO",
    "MOVIE_LENGTH_THRESHOLD_SECONDS", "MOVIE_ROTATION_KEY", "MUSIC_GAIN_FLOOR",
    "MUSIC_LOUDNESS_PROBE_MAX_CONCURRENT", "MUSIC_TARGET_LUFS", "NoAudioStreamError", "mono_mix_loudness", "mono_mix_cancels", "one_sided", "note_audio_one_side", "MONO_CANCEL_REASON", "LOUDNESS_MONO_CHECK_MAX_SECONDS",
    "PATH_MISSING", "PATH_PRESENT", "PATH_UNKNOWN", "RANDOM_REPEAT_HOLD_BACK",
    "RetroDatabase",
    "SELECTION_BORDER_WIDTH", "SHORTCUT_EXTENSIONS", "SHORT_EPISODE_PAIRING_VERSION",
    "SIX_HOUR_BLOCKS", "SIX_HOUR_BLOCK_NAMES", "TARGET_LUFS", "TRUE_PEAK_CEILING_DBTP",
    "UnplayableMediaError", "VIDEO_DISPLAY_EXTS", "apply_video_effects", "vlc_picture_adjust", "vlc_sharpness_filter", "vlc_picture_media_options",
    "live_captions_allowed", "caption_speed_test", "bake_compressor_pass", "bezel_style_count",
    "build_block_timeline", "build_ordered_tracks", "build_show_rotation",
    "check_media_truly_ended", "clean_display_title_for_ext", "clean_music_display_title",
    "clean_video_display_title", "commercial_bundle_ceiling", "dedupe_duplicate_episode_files",
    "dedupe_same_name_different_extension", "discover_bezel_style_files", "discover_holiday_bezel_files", "holiday_bezel_path_for", "holiday_key_for_date", "holiday_date", "HOLIDAY_KEYS", "holiday_days_until_open", "holiday_force_channels", "holiday_forced_key_global", "holiday_forced_key_for_channel", "holiday_force_row_states", "holiday_force_toggle", "holiday_force_started_today", "dvd_disc_mrl",
    "fast_forward_show_pos", "schedule_rows_from_timeline", "schedule_rows_from_lineup", "bundles_of_tracks", "sequential_state_after_path", "sequential_state_shifted", "take_sequential_entries", "generate_captions_via_asr_chunked", "get_cached_compressor_bake",
    "get_disc_info", "get_media_duration", "get_media_loudness_gain",
    "get_media_video_dimensions", "get_music_loudness_gain", "get_pair_loudness_gain",
    "group_shows_flexible", "is_dvd_disc_source", "dvd_backup_folder_root", "is_movie_track", "is_optical_drive_root",
    "is_shortcut_path", "iter_files_resolving_shortcuts", "migrate_show_positions",
    "note_random_episode_played", "draw_from_shuffle_bag_by_file", "draw_random_short_pairs", "random_bag_entry_indices", "random_last_entry", "lineup_groups", "pair_movie_parts", "track_duration_is_known", "pair_short_episodes", "guide_pair_title",
    "parse_caption_cues", "filename_says_captions_baked_in", "probe_file_level_recovery", "FILE_PROBE_GONE", "request_media_shutdown", "resolve_bezel_dir", "resolve_splash_images_dir", "console_splash_file", "resolve_caption_source", "get_file_facts_hub", "file_facts", "file_is_confirmed_bad", "note_caption_source",
    "resolve_captions_dir", "resolve_dir_entry", "resolve_loudness_dir", "resolve_main_dir",
    "build_pending_tracks", "group_pending_tracks", "resolve_shortcut_chain", "resolve_shortcut_target", "resolve_track_duration",
    "resolve_whisper_model_dir", "set_caption_memory_refusal_handler", "set_live_playback_priority", "split_movies_and_series",
    "stable_series_id", "strip_shortcut_display_suffix", "track_duration_is_estimated",
    "read_track_duration", "set_duration_hub", "get_duration_hub", "DURATION_MEASURED", "DURATION_ESTIMATED",
    "HUB_SERIES_ESTIMATE_MIN_SCANNED", "HUB_MOVIE_ESTIMATE_SECONDS", "season_values_agree",
]
