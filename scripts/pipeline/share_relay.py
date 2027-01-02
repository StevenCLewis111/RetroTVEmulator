"""Share relay: serves a file on a server's share to the player through a loopback address, keeping each file's header and index on this PC's disk.

Why (owner 2026-11-14, CRT logs): opening an mkv or mp4 on the share means reading its index (the end of an mkv, the moov box of an mp4) in many small reads, and every read over the network waits on the server. The same file opened in 0.4 s right after a visit and in 10 s a minute later. This relay answers those reads from a local copy of the file's first and last megabytes and reads everything else from the share in large blocks, a good way ahead of the player, so the player never makes a small network read.

Only files whose index the player reads first (mkv, mp4, m4v, mov, avi, webm, flv) on a share path (two backslashes) go through here; everything else is opened directly as before. Any failure marks the file for a while and the next open of it goes straight to the share.
"""
import sys
import collections
import hashlib
import errno
import http.client
import json
import logging
import ntpath
import os
import queue
import re
import shutil
import socket
import struct
import threading
import time
import urllib.parse

log = logging.getLogger(__name__)

try:
    import performance_governor as _governor
except Exception as _governor_import_error:
    _governor = None
    log.warning("[SHARE RELAY] could not import performance_governor, using the fallback values written in share_relay.py: %s", _governor_import_error)

# WARNING: owner 2026-11-26: every memo that grows with the library or with time is made by the cache manager, so none can grow without a limit.
import cache_manager

try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Tunables
# ============================================================================

# WARNING: only files whose index the player reads before it can seek go through the relay; every other file opens straight from the share.
# WARNING: owner 2026-11-30: "once we have HTTP working we are removing the share so just remove it now so i know when HTTP dont work instead of wondering when the share comes up"; every video on a server's share plays through the relay, which reads it over HTTP only.
RELAY_EXTENSIONS = (".mkv", ".mp4", ".m4v", ".mov", ".avi", ".webm", ".flv", ".mpg", ".mpeg", ".wmv", ".ts", ".m2ts", ".vob", ".divx", ".ogv", ".3gp", ".asf",
                    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".wma", ".aac")
AUDIO_EXTENSIONS = (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".wma", ".aac")
# WARNING: the fallback numbers below must match the SHARE_RELAY_ values of the same names in performance_governor.py; they are used only when that module fails to import.
HEAD_CACHE_BYTES = _governor.SHARE_RELAY_HEAD_CACHE_BYTES if _governor is not None else 3145728
TAIL_CACHE_BYTES = _governor.SHARE_RELAY_TAIL_CACHE_BYTES if _governor is not None else 6291456
CACHE_CAP_BYTES = _governor.SHARE_RELAY_CACHE_CAP_BYTES if _governor is not None else 6442450944
AVI_PIECE_BYTES = getattr(_governor, "SHARE_RELAY_AVI_PIECE_BYTES", 65536) if _governor is not None else 65536
AVI_PIECES_MAX_BYTES = getattr(_governor, "SHARE_RELAY_AVI_PIECES_MAX_BYTES", 2621440) if _governor is not None else 2621440
# WARNING: the fallback number below must match SHARE_RELAY_MP4_TEXT_PIECE_BYTES in performance_governor.py; it is used only when that module fails to import.
MP4_TEXT_PIECE_BYTES = getattr(_governor, "SHARE_RELAY_MP4_TEXT_PIECE_BYTES", 32768) if _governor is not None else 32768
MP4_PIECE_EXTENSIONS = (".mp4", ".m4v", ".mov")
# WARNING: the fallback number below must match SHARE_RELAY_MP4_CHAPTER_SAMPLES_MAX in performance_governor.py; it is used only when that module fails to import.
MP4_CHAPTER_SAMPLES_MAX = getattr(_governor, "SHARE_RELAY_MP4_CHAPTER_SAMPLES_MAX", 300) if _governor is not None else 300
BLOCK_BYTES = _governor.SHARE_RELAY_BLOCK_BYTES if _governor is not None else 4194304
HANDOFF_BLOCKS = _governor.SHARE_RELAY_HANDOFF_BLOCKS if _governor is not None else 4
HANDOFF_BYTES = _governor.SHARE_RELAY_HANDOFF_BYTES if _governor is not None else 262144
QUICK_BLOCK_BYTES = _governor.SHARE_RELAY_QUICK_BLOCK_BYTES if _governor is not None else 1048576
INDEX_FILL_MAX_SECONDS = _governor.SHARE_RELAY_INDEX_FILL_MAX_SECONDS if _governor is not None else 8.0
FAIL_HOLD_SECONDS = _governor.SHARE_RELAY_FAIL_HOLD_SECONDS if _governor is not None else 120.0
IDLE_HANDLE_SECONDS = _governor.SHARE_RELAY_IDLE_HANDLE_SECONDS if _governor is not None else 60.0
# WARNING: the fallback numbers below must match SHARE_RELAY_HTTP_CONNECT_SECONDS, SHARE_RELAY_HTTP_READ_SECONDS and SERVER_HTTP_FILES_PORT in performance_governor.py; they are used only when that module fails to import.
HTTP_CONNECT_SECONDS = getattr(_governor, "SHARE_RELAY_HTTP_CONNECT_SECONDS", 2.0) if _governor is not None else 2.0
HTTP_READ_SECONDS = getattr(_governor, "SHARE_RELAY_HTTP_READ_SECONDS", 10.0) if _governor is not None else 10.0
# WARNING: the fallback number below must match SHARE_RELAY_HTTP_STALL_SECONDS in performance_governor.py; it is used only when that module fails to import.
HTTP_STALL_SECONDS = getattr(_governor, "SHARE_RELAY_HTTP_STALL_SECONDS", 3.0) if _governor is not None else 3.0
HTTP_PORT = getattr(_governor, "SERVER_HTTP_FILES_PORT", 47533) if _governor is not None else 47533
# WARNING: the fallback number below must match BUFFER_WHEEL_STUCK_SECONDS in performance_governor.py (the same count the buffer wheel gives up on); it is used only when that module fails to import.
RECONNECT_SECONDS = getattr(_governor, "BUFFER_WHEEL_STUCK_SECONDS", 10.0) if _governor is not None else 10.0
# WARNING: the fallback number below must match SHARE_RELAY_HTTP_CHECK_SECONDS in performance_governor.py; it is used only when that module fails to import.
HTTP_CHECK_SECONDS = getattr(_governor, "SHARE_RELAY_HTTP_CHECK_SECONDS", 5.0) if _governor is not None else 5.0
HTTP_MTIME_HEADER = "X-RetroTV-Mtime-Ns"
# WARNING: the fallback numbers below must match SHARE_RELAY_HTTP_ADDRESS_KEEP_SECONDS and SHARE_RELAY_HTTP_SLOW_MS in performance_governor.py; they are used only when that module fails to import.
HTTP_ADDRESS_KEEP_SECONDS = getattr(_governor, "SHARE_RELAY_HTTP_ADDRESS_KEEP_SECONDS", 300.0) if _governor is not None else 300.0
HTTP_ADDRESS_RETRY_SECONDS = getattr(_governor, "SHARE_RELAY_HTTP_ADDRESS_RETRY_SECONDS", 10.0) if _governor is not None else 10.0
HTTP_SLOW_MS = getattr(_governor, "SHARE_RELAY_HTTP_SLOW_MS", 500.0) if _governor is not None else 500.0
_host_addresses = {}
# WARNING: the fallback number below must match SERVER_HTTP_FILES_EXISTS_MAX in performance_governor.py; it is used only when that module fails to import.
EXISTS_BATCH = getattr(_governor, "SERVER_HTTP_FILES_EXISTS_MAX", 2000) if _governor is not None else 2000
IDLE_REAP_INTERVAL_SECONDS = _governor.SHARE_RELAY_IDLE_REAP_INTERVAL_SECONDS if _governor is not None else 15.0
HOLD_SECONDS = _governor.SHARE_RELAY_HOLD_SECONDS if _governor is not None else 150.0
MAX_IDLE_HANDLES_PER_FILE = _governor.SHARE_RELAY_MAX_IDLE_HANDLES_PER_FILE if _governor is not None else 2
MAX_REGISTERED_FILES = _governor.SHARE_RELAY_MAX_REGISTERED_FILES if _governor is not None else 256
HELD_FILES_MAX = _governor.SHARE_RELAY_HELD_FILES_MAX if _governor is not None else 1024
STALL_SECONDS = _governor.SHARE_RELAY_STALL_SECONDS if _governor is not None else 30.0
# WARNING: the fallback number below must match SHARE_RELAY_HANGUP_CHECK_SECONDS in performance_governor.py; it is used only when that module fails to import.
HANGUP_CHECK_SECONDS = getattr(_governor, "SHARE_RELAY_HANGUP_CHECK_SECONDS", 0.25) if _governor is not None else 0.25
# WARNING: the fallback number below must match SHARE_RELAY_KEPT_STAY_CHECKS in performance_governor.py; it is used only when that module fails to import.
KEPT_STAY_CHECKS = getattr(_governor, "SHARE_RELAY_KEPT_STAY_CHECKS", 2) if _governor is not None else 2
SLOW_ANSWER_SECONDS = _governor.SHARE_RELAY_SLOW_ANSWER_SECONDS if _governor is not None else 1.0
SLOW_WARN_REPEAT_SECONDS = _governor.SHARE_RELAY_SLOW_WARN_REPEAT_SECONDS if _governor is not None else 60.0
INDEX_WARN_REPEAT_SECONDS = _governor.SHARE_RELAY_INDEX_WARN_REPEAT_SECONDS if _governor is not None else 600.0
SLOW_WARN_FILES = _governor.SHARE_RELAY_SLOW_WARN_FILES if _governor is not None else 200
INDEX_WARN_FILES = _governor.SHARE_RELAY_INDEX_WARN_FILES if _governor is not None else 500
MP4_INDEX_MAX_BYTES = _governor.SHARE_RELAY_MP4_INDEX_MAX_BYTES if _governor is not None else 25165824
MKV_CUES_MAX_BYTES = _governor.SHARE_RELAY_MKV_CUES_MAX_BYTES if _governor is not None else 4194304
MKV_HEAD_SCAN_BYTES = _governor.SHARE_RELAY_MKV_HEAD_SCAN_BYTES if _governor is not None else 1048576
INDEX_REACH_FILES = _governor.SHARE_RELAY_INDEX_REACH_FILES if _governor is not None else 2000
KEYFRAME_TABLES_KEPT = _governor.SHARE_RELAY_KEYFRAME_TABLES_KEPT if _governor is not None else 64
STALE_TEMP_SECONDS = _governor.SHARE_RELAY_STALE_TEMP_SECONDS if _governor is not None else 3600.0
# WARNING: the fallback number below must match SHARE_RELAY_CACHE_KEEP_USED_SECONDS in performance_governor.py; it is used only when that module fails to import.
CACHE_KEEP_USED_SECONDS = getattr(_governor, "SHARE_RELAY_CACHE_KEEP_USED_SECONDS", 691200.0) if _governor is not None else 691200.0
SNAPSHOT_TOTAL_BYTES = _governor.SHARE_RELAY_SNAPSHOT_TOTAL_BYTES if _governor is not None else 268435456
SNAPSHOT_FILE_BYTES = _governor.SHARE_RELAY_SNAPSHOT_FILE_BYTES if _governor is not None else 25165824
LONG_PATH_CHARS = _governor.LONG_PATH_CHARS if _governor is not None else 260
SERVED_AT_KEPT_FILES = _governor.SHARE_RELAY_SERVED_AT_KEPT_FILES if _governor is not None else 1024
# WARNING: the fallback below must match SHARE_RELAY_STREAM_MIN_BYTES in performance_governor.py; it is used only when that module fails to import.
STREAM_MIN_BYTES = getattr(_governor, "SHARE_RELAY_STREAM_MIN_BYTES", 2097152) if _governor is not None else 2097152
OTHER_TRACK_NEAR_BYTES = _governor.SHARE_RELAY_OTHER_TRACK_NEAR_BYTES if _governor is not None else 8388608
SNAPSHOT_MAX_AGE_SECONDS = _governor.SHARE_RELAY_SNAPSHOT_MAX_AGE_SECONDS if _governor is not None else 600.0
SNAPSHOT_BACK_SECONDS = _governor.SHARE_RELAY_SNAPSHOT_BACK_SECONDS if _governor is not None else 2.0
# WARNING: the fallback below must match SHARE_RELAY_SONG_TUNE_BACK_SECONDS in performance_governor.py; it is used only when that module fails to import.
SONG_TUNE_BACK_SECONDS = float(getattr(_governor, "SHARE_RELAY_SONG_TUNE_BACK_SECONDS", 10.0)) if _governor is not None else 10.0
# WARNING: the fallback numbers below must match the STREAM_BUFFER_ values of the same names in performance_governor.py; they are used only when that module fails to import.
BUFFER_CEILING_SECONDS = _governor.STREAM_BUFFER_CEILING_SECONDS if _governor is not None else 300.0
BUFFER_FLOOR_SECONDS = _governor.STREAM_BUFFER_FLOOR_SECONDS if _governor is not None else 60.0
BUFFER_QUICK_START_SECONDS = _governor.STREAM_BUFFER_QUICK_START_SECONDS if _governor is not None else 20.0
BUFFER_RAM_MAX_MB = _governor.STREAM_BUFFER_RAM_MAX_MB if _governor is not None else 768
BUFFER_IDLE_DROP_SECONDS = _governor.STREAM_BUFFER_IDLE_DROP_SECONDS if _governor is not None else 20.0
BUFFER_KEEP_BEHIND_BYTES = _governor.STREAM_BUFFER_KEEP_BEHIND_BYTES if _governor is not None else 4194304
BUFFER_JOIN_BYTES = _governor.STREAM_BUFFER_JOIN_BYTES if _governor is not None else 8388608
BUFFER_WINDOWS_PER_FILE = _governor.STREAM_BUFFER_WINDOWS_PER_FILE if _governor is not None else 4
# WARNING: the fallback numbers below must match STREAM_BUFFER_PLACE_SECONDS and STREAM_BUFFER_TRAIL_SECONDS in performance_governor.py; they are used only when that module fails to import.
BUFFER_PLACE_SECONDS = float(getattr(_governor, "STREAM_BUFFER_PLACE_SECONDS", 30.0)) if _governor is not None else 30.0
BUFFER_TRAIL_SECONDS = float(getattr(_governor, "STREAM_BUFFER_TRAIL_SECONDS", 300.0)) if _governor is not None else 300.0
AFTER_HEAD_BYTES = getattr(_governor, "SHARE_RELAY_AFTER_HEAD_BYTES", 4194304) if _governor is not None else 4194304
# WARNING: the fallback number below must match SHARE_RELAY_SONG_HEAD_BYTES in performance_governor.py; it is used only when that module fails to import.
SONG_HEAD_BYTES = getattr(_governor, "SHARE_RELAY_SONG_HEAD_BYTES", 1048576) if _governor is not None else 1048576
# WARNING: the fallback numbers below must match SHARE_RELAY_SONG_KEPT_HEAD_BYTES and SHARE_RELAY_SONG_KEPT_TAIL_BYTES in performance_governor.py; they are used only when that module fails to import.
SONG_KEPT_HEAD_BYTES = getattr(_governor, "SHARE_RELAY_SONG_KEPT_HEAD_BYTES", 524288) if _governor is not None else 524288
SONG_KEPT_TAIL_BYTES = getattr(_governor, "SHARE_RELAY_SONG_KEPT_TAIL_BYTES", 131072) if _governor is not None else 131072
# WARNING: the fallback number below must match SHARE_RELAY_KEPT_AFTER_HEAD_BYTES in performance_governor.py; it is used only when that module fails to import.
KEPT_AFTER_HEAD_BYTES = getattr(_governor, "SHARE_RELAY_KEPT_AFTER_HEAD_BYTES", 4194304) if _governor is not None else 4194304
TUNE_HOLD_SECONDS = getattr(_governor, "SHARE_RELAY_TUNE_HOLD_SECONDS", 8.0) if _governor is not None else 8.0
# WARNING: the fallback number below must match SHARE_RELAY_HELD_PLACE_SECONDS in performance_governor.py; it is used only when that module fails to import.
HELD_PLACE_SECONDS = getattr(_governor, "SHARE_RELAY_HELD_PLACE_SECONDS", 2.0) if _governor is not None else 2.0
BUFFER_FALLBACK_BYTES_PER_SECOND = _governor.STREAM_BUFFER_FALLBACK_BYTES_PER_SECOND if _governor is not None else 262144
BUFFER_SLOW_LINK_MIN_BYTES = _governor.STREAM_BUFFER_SLOW_LINK_MIN_BYTES if _governor is not None else 8388608
BUFFER_SLOW_LINK_WARN_SECONDS = _governor.STREAM_BUFFER_SLOW_LINK_WARN_SECONDS if _governor is not None else 600.0
BUFFER_SHARE_BUSY_PERCENT = _governor.STREAM_BUFFER_SHARE_BUSY_PERCENT if _governor is not None else 70.0
SNAPSHOT_READ_MAX_SECONDS = _governor.SHARE_RELAY_SNAPSHOT_READ_MAX_SECONDS if _governor is not None else 4.0
REQUEST_READ_TIMEOUT_SECONDS = _governor.SHARE_RELAY_REQUEST_READ_TIMEOUT_SECONDS if _governor is not None else 10.0
REQUEST_HEADER_MAX_BYTES = _governor.SHARE_RELAY_REQUEST_HEADER_MAX_BYTES if _governor is not None else 16384
WAIT_STEP_SECONDS = _governor.SHARE_RELAY_WAIT_STEP_SECONDS if _governor is not None else 0.5
LISTEN_BACKLOG = _governor.SHARE_RELAY_LISTEN_BACKLOG if _governor is not None else 64

# WARNING: the kept-copy file layout is a header (magic, file size, file time, head length, tail length) then the head and the tail; a new layout needs a new magic, or old copies are read wrong.
_MAGIC = b"RIX1"
# WARNING: owner 2026-12-11 ("do the first one"): the same layout, its head holding KEPT_AFTER_HEAD_BYTES past the header and index too (the player's first read at every open); a copy marked RIX1 is still read as it is, and its next channel warm adds those bytes.
_MAGIC_AFTER_HEAD = b"RIX2"
_MAGICS = (_MAGIC, _MAGIC_AFTER_HEAD)
_META = struct.Struct("<4sqqqq")

_CONTENT_TYPES = {
    ".mkv": "video/x-matroska", ".webm": "video/webm", ".mp4": "video/mp4", ".m4v": "video/mp4",
    ".mov": "video/quicktime", ".avi": "video/x-msvideo", ".flv": "video/x-flv",
}


# ============================================================================
# SECTION: State
# ============================================================================

_index_warned = {}
_slow_warned = {}
_lock = threading.RLock()
_enabled = True
_cache_dir = None
_server = None
_server_thread = None
_tokens = collections.OrderedDict()
_token_of = {}
_failed = {}
_sources = {}
_held = {}
_served_at = {}
_sent_upto = {}
# WARNING: owner 2026-11-28 (A2, "measure the real buffer"): per streamed file, what the relay really did for the player since the last look (stream_truth): requests, how many times the player waited for bytes still on their way, that waiting, the bytes that were ready in memory and the time the buffer's reads were paced.
_truth = {}
_truth_lock = threading.Lock()


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _truth_add(path, **amounts):
    """Adds to one file's counters in _truth."""
    with _truth_lock:
        entry = _truth.setdefault(_key(path), {"requests": 0, "share_waits": 0, "waited_s": 0.0, "longest_wait_s": 0.0,
                                               "paced_s": 0.0, "from_memory_bytes": 0})
        for name, amount in amounts.items():
            if name == "longest_wait_s":
                entry[name] = max(entry[name], amount)
            else:
                entry[name] += amount


def stream_truth(path):
    """What the relay did for `path` since the last call (the counters start again), with the bytes its buffer holds ahead of what the player has taken (bytes_queued) and those in seconds (held_s, None without a buffer); None when the relay has served it nothing."""
    with _truth_lock:
        entry = _truth.get(_key(path))
        if entry is None:
            return None
        report = dict(entry)
        entry.update(requests=0, share_waits=0, waited_s=0.0, longest_wait_s=0.0, paced_s=0.0, from_memory_bytes=0)
    with _lock:
        buf = _lead_buffer(path)
    report["bytes_queued"] = _held_bytes(buf) if buf is not None else 0
    report["held_s"] = held_seconds(path)
    return report


# ============================================================================
# SECTION: Switches and addresses
# ============================================================================


def _key(path):
    return os.path.normpath(str(path or "")).lower()


_remote_files_module = [None]


def _current_location(path):
    """The share path at the address its server's shares are opened under now (server_remote_files.current_location)."""
    if _remote_files_module[0] is None:
        try:
            import server_remote_files as _srf_module
            _remote_files_module[0] = _srf_module
        except Exception as _import_error:
            _log_swallowed("_current_location: importing server_remote_files", _import_error)
            _remote_files_module[0] = False
    return _remote_files_module[0].current_location(path) if _remote_files_module[0] else path


def _openable(path):
    """The path in the form Windows opens past 260 characters (a \\\\?\\ or \\\\?\\UNC\\ path), at the address its server's shares are opened under now; shorter paths and other systems get it unchanged."""
    # WARNING: owner logs 2026-11-25 (send_logs60): The Walking Dead World Beyond's files on the server's share are 262 characters long, so every open failed with "No such file" and ch09 stayed on Static on the streaming computer.
    # WARNING: owner 2026-11-28 (plan step B4, send_logs89): after the switch to the server's address the relay still read every file by the name that no longer resolved.
    path = _current_location(str(path or ""))
    if os.name != "nt" or len(path) < LONG_PATH_CHARS or path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + os.path.abspath(path)


def set_enabled(value):
    """Turns the relay on or off (the owner's switch); off means every file is opened directly."""
    global _enabled
    _enabled = bool(value)


def set_cache_dir(path):
    """Where the kept index copies live (made when missing)."""
    global _cache_dir
    with _lock:
        _cache_dir = str(path) if path else None
    if _cache_dir:
        try:
            os.makedirs(_cache_dir, exist_ok=True)
        except OSError as exc:
            log.warning("[SHARE RELAY] could not make the index folder %s: %s", _cache_dir, exc)
            _cache_dir = None


def too_long(path):
    """True for a video path of 260 characters or more: Windows and the player cannot open it as it is, so it always plays through the relay, which opens it in the long form, whether it is on a share or on this PC and whether or not the relay is switched on."""
    # WARNING: owner 2026-11-25: "make it to where long names dont matter or slow down channel loading"; such a file never falls back to opening directly, which can only fail.
    text = str(path or "")
    return len(text) >= LONG_PATH_CHARS and not text.startswith("\\\\?\\") and ntpath.splitext(text)[1].lower() in RELAY_EXTENSIONS


def served_within(path, seconds):
    """True when the relay handed the player bytes of this file in the last `seconds` seconds: an open that is slow but still receiving."""
    at = _served_at.get(_key(path))
    return at is not None and time.monotonic() - at <= float(seconds)


def sent_upto(path):
    """The byte offset up to which the relay has handed the player this file in its longest-running request (the show playing on; an index or end read does not count), or None."""
    held = _sent_upto.get(_key(path))
    return None if held is None else held[0]


def seconds_at(path, offset):
    """The play time of a byte offset, from the file's keyframe table already in memory (the keyframe at or before the offset), or None when no table is held; never reads the disk, so the screen thread may call it."""
    with _lock:
        held = _keyframe_tables.get(_key(path))
    table = held[2] if held is not None else None
    if not table:
        return None
    lo, hi = 0, len(table)
    while lo < hi:
        mid = (lo + hi) // 2
        if table[mid][1] <= offset:
            lo = mid + 1
        else:
            hi = mid
    return float(table[max(0, lo - 1)][0])


def wants(path):
    """True when this file would be served through the relay (no disk or network access)."""
    text = str(path or "")
    return bool(text.startswith("\\\\") and ntpath.splitext(text)[1].lower() in RELAY_EXTENSIONS)


def _recently_failed(key):
    at = _failed.get(key)
    if at is None:
        return False
    if time.monotonic() - at > FAIL_HOLD_SECONDS:
        _failed.pop(key, None)
        return False
    return True


# WARNING: Windows codes of a share that does not answer (the network path or name was not found, the network or its name is gone, a time-out): the file is fine, its server is out of reach.
_SHARE_GONE_WINERRORS = frozenset((53, 59, 64, 67, 121, 1231, 1232, 2250))


def _share_gone(error):
    """True when the error says the share does not answer, not that the file is bad."""
    return isinstance(error, OSError) and getattr(error, "winerror", None) in _SHARE_GONE_WINERRORS


def _mark_failed(path, why, error=None, gone=False):
    if str(path or "").startswith("\\\\"):
        # WARNING: owner 2026-11-30: the share is never opened; a server file that failed stays on the relay and is read over HTTP again at the next ask.
        log.warning("[SHARE RELAY] %s failed through the relay (%s); it stays on the relay, read over HTTP only", os.path.basename(str(path)), why)
        return
    # WARNING: owner 2026-11-28 (plan step B4, send_logs89): a share that does not answer is not a reason to open the file straight from the share; that open is what left the video player stuck on its stop. The file stays on the relay, which answers the player at once.
    if gone or _share_gone(error):
        log.warning("[SHARE RELAY] %s: its share does not answer (%s); it stays on the relay", os.path.basename(str(path)), why)
        return
    with _lock:
        _failed[_key(path)] = time.monotonic()
    log.warning("[SHARE RELAY] %s failed through the relay (%s); it opens directly for the next %.0f s",
                os.path.basename(str(path)), why, FAIL_HOLD_SECONDS)


def url_for(path):
    """The loopback address that serves this share file, or None when it should be opened directly. Never touches the disk or the network, so the screen thread can call it."""
    try:
        long_form = too_long(path)
        if not (wants(path) or long_form):
            return None
        key = _key(path)
        with _lock:
            if _recently_failed(key) and not long_form:
                return None
            if not _ensure_server_locked():
                return None
            token = _token_of.get(key)
            if token is None:
                token = os.urandom(8).hex()
                _token_of[key] = token
                _tokens[token] = str(path)
                while len(_tokens) > MAX_REGISTERED_FILES:
                    _old_token, _old_path = _tokens.popitem(last=False)
                    _token_of.pop(_key(_old_path), None)
            else:
                _tokens.move_to_end(token)
            port = _server.server_address[1]
        name = urllib.parse.quote(ntpath.basename(str(path)))
        return "http://127.0.0.1:%d/f/%s/%s" % (port, token, name)
    except Exception as exc:
        log.warning("[SHARE RELAY] no address for %s: %s", os.path.basename(str(path)), exc)
        return None


def path_for_url(url):
    """The share path behind a relay address, or None for any other address."""
    try:
        text = str(url or "")
        match = re.match(r"^http://127\.0\.0\.1:(\d+)/([fl])/([0-9a-f]{16})/", text)
        if not match:
            return None
        with _lock:
            if _server is None or _server.server_address[1] != int(match.group(1)):
                return None
            if match.group(2) == "f":
                return _tokens.get(match.group(3))
        # WARNING: owner logs 2026-12-01 (send_logs2): a repackaged AVI's /l/ address was not known here, so the clock check took it for another file and reopened the same AVI from its first second about 2 s after its picture came up.
        with _live_lock:
            stream = _live_streams.get(match.group(3))
        return stream.path if stream is not None else None
    except Exception as _swallowed_error:
        _log_swallowed("path_for_url: reading a relay address", _swallowed_error)
        return None


# ============================================================================
# SECTION: Share file handles
# ============================================================================

_http_down = {}
_http_down_count = {}


def _http_target(path):
    """(host, url path) a share file is read at over the server's HTTP file server (server_http_files.py), or None for a path that is not on a share."""
    location = _current_location(str(path or ""))
    if not location.startswith("\\\\") or location.startswith("\\\\?\\"):
        return None
    parts = [p for p in location[2:].split("\\") if p]
    if len(parts) < 3:
        return None
    rest = [urllib.parse.quote(p, safe="") for p in parts[1:]]
    return parts[0], "/f/" + "/".join(rest)


# ============================================================================
# SECTION: AVIs repackaged by the server as they are sent
# ============================================================================
# WARNING: owner 2026-11-30: "lets try the on the fly remux"; a server's AVI is never read through the relay: the player opens the server's /live/ address, where the server repackages it into an MKV from the key frame at or before the tune's time (nothing re-encoded, nothing stored), so no AVI index is read over the network.
# WARNING: owner 2026-12-01 ("yeah fix those other formats"): an FLV has no index, so VLC hunted for the tune's place over the network with ask after ask (5 to 17 s in the channel test), and VLC over HTTP opens a .ts or .m2ts from its first second whatever start time it is given; the server starts them from the key frame like an AVI.
LIVE_EXTENSIONS = (".avi", ".flv", ".ts", ".m2ts")
# WARNING: the fallback number below must match SHARE_RELAY_LIVE_PROBE_SECONDS in performance_governor.py; it is used only when that module fails to import.
LIVE_PROBE_SECONDS = getattr(_governor, "SHARE_RELAY_LIVE_PROBE_SECONDS", 6.0) if _governor is not None else 6.0


def live_remux(path):
    """True for a server's AVI, FLV, TS or M2TS: it plays from the server's live repackaging, never through the relay's buffers (no disk or network access)."""
    text = str(path or "")
    return text.startswith("\\\\") and ntpath.splitext(text)[1].lower() in LIVE_EXTENSIONS


# WARNING: the fallback numbers below must match SHARE_RELAY_LIVE_READ_BYTES and SHARE_RELAY_LIVE_KEEP_BEHIND_BYTES in performance_governor.py; they are used only when that module fails to import.
LIVE_READ_BYTES = getattr(_governor, "SHARE_RELAY_LIVE_READ_BYTES", 262144) if _governor is not None else 262144
LIVE_START_HEADER, LIVE_LENGTH_HEADER, LIVE_SIZE_HEADER = "X-RetroTV-Live-Start", "X-RetroTV-Live-Length", "X-RetroTV-Live-Size"
LIVE_SEEK_HEADER = "X-RetroTV-Live-Seek"
LIVE_KEEP_BEHIND_BYTES = getattr(_governor, "SHARE_RELAY_LIVE_KEEP_BEHIND_BYTES", 4194304) if _governor is not None else 4194304
# WARNING: the fallback numbers below must match the SHARE_RELAY_LIVE_RESUME_ values and SHARE_RELAY_LIVE_SHORT_END_PART in performance_governor.py; they are used only when that module fails to import.
LIVE_RESUME_GAP_SECONDS = getattr(_governor, "SHARE_RELAY_LIVE_RESUME_GAP_SECONDS", 2.0) if _governor is not None else 2.0
LIVE_RESUME_MATCH_BYTES = getattr(_governor, "SHARE_RELAY_LIVE_RESUME_MATCH_BYTES", 65536) if _governor is not None else 65536
LIVE_RESUME_HEADER_BYTES = getattr(_governor, "SHARE_RELAY_LIVE_RESUME_HEADER_BYTES", 65536) if _governor is not None else 65536
LIVE_SHORT_END_PART = getattr(_governor, "SHARE_RELAY_LIVE_SHORT_END_PART", 0.8) if _governor is not None else 0.8
_live_lock = threading.Lock()
_live_streams = collections.OrderedDict()


class _LiveStream:
    """One server stream of a repackaged AVI, read into memory ahead of the player like any other buffer (up to BUFFER_CEILING_SECONDS of it, the server's ffmpeg waiting while it is full) and handed to the player from the relay's loopback address."""

    def __init__(self, path, asked_s, start_s, address, url, rate, opened=None, expected=0):
        self.path, self.key = str(path), _key(path)
        self.asked_s, self.start_s = float(asked_s), float(start_s)
        self.address, self.url = address, url
        self.rate = max(1.0, float(rate))
        self.token = os.urandom(8).hex()
        self.cond = threading.Condition()
        self.chunks = collections.deque()
        self.base = 0
        self.received = 0
        self.taken = 0
        self.serving = 0
        self.used_at = time.monotonic()
        self.next_until = None
        self.done = False
        self.failed = None
        self.dropped = False
        self.bytes_at = time.monotonic()
        self.wait_began = None
        self.player_waiting = 0
        self.began = time.monotonic()
        self._opened = opened
        self.expected = max(0, int(expected))
        self.resumes = 0
        threading.Thread(target=self._fill, daemon=True, name="LiveRemuxBuffer").start()

    def held_bytes(self):
        return max(0, self.received - self.taken)

    def _ceiling(self):
        return max(LIVE_READ_BYTES, min(int(BUFFER_CEILING_SECONDS * self.rate), _budget_bytes()))

    def _idle(self, now):
        return (self.serving <= 0 and now - self.used_at > BUFFER_IDLE_DROP_SECONDS
                and (self.next_until is None or now > self.next_until))

    def _ask(self):
        """(connection, answer) of the stream asked for from its start; raises OSError or HTTPException when the server does not send it."""
        if self._opened is not None:
            conn, answer = self._opened
            self._opened = None
            if conn.sock is not None:
                conn.sock.settimeout(HTTP_READ_SECONDS)
        else:
            conn = http.client.HTTPConnection(self.address, HTTP_PORT, timeout=HTTP_CONNECT_SECONDS)
            try:
                conn.request("GET", self.url)
                if conn.sock is not None:
                    conn.sock.settimeout(HTTP_READ_SECONDS)
                answer = conn.getresponse()
            except (OSError, http.client.HTTPException):
                conn.close()
                raise
        if answer.status != 200:
            conn.close()
            raise http.client.HTTPException("the server answered %s" % answer.status)
        return conn, answer

    def _same_as_held(self, at, chunk):
        """True when chunk, which starts at byte `at` of the stream asked for again, is the same as what is held there; bytes no longer held and the header's are not compared."""
        if at + len(chunk) <= self.received - LIVE_RESUME_MATCH_BYTES:
            return True
        with self.cond:
            low = max(at, self.base, LIVE_RESUME_HEADER_BYTES, self.received - LIVE_RESUME_MATCH_BYTES)
            high = min(at + len(chunk), self.received)
            pos = self.base
            for held in self.chunks:
                first, last = max(low, pos), min(high, pos + len(held))
                if first < last and held[first - pos:last - pos] != chunk[first - at:last - at]:
                    return False
                pos += len(held)
        return True

    def _read(self, answer, name):
        """Reads one answer of the server into memory until the stream ends (True) or is dropped (False); the bytes already here are read past, checked where the two meet."""
        at, again = 0, self.received
        while True:
            with self.cond:
                while not self.dropped and at >= self.received and self.held_bytes() >= self._ceiling():
                    if self._idle(time.monotonic()):
                        self.dropped = True
                    self.cond.wait(WAIT_STEP_SECONDS)
                if self.dropped or self._idle(time.monotonic()):
                    self.dropped = True
                    return False
            chunk = answer.read1(LIVE_READ_BYTES) if hasattr(answer, "read1") else answer.read(LIVE_READ_BYTES)
            if not chunk:
                return True
            if at < again and not self._same_as_held(at, chunk):
                raise ValueError("the stream asked for again is not the same one")
            fresh = chunk[max(0, self.received - at):]
            at += len(chunk)
            with self.cond:
                self.bytes_at = time.monotonic()
                if fresh:
                    if self.received == 0:
                        log.info("[LIVE REMUX] %s: the server's first %d KB came %.0f ms after the stream was asked for", name, len(fresh) // 1024,
                                 (time.monotonic() - self.began) * 1000.0)
                    elif again and self.received == again:
                        log.info("[LIVE REMUX] %s: the stream goes on from %.1f MB, where it stopped; %.0f MB were still held for the player", name,
                                 again / 1048576.0, self.held_bytes() / 1048576.0)
                    self.chunks.append(fresh)
                    self.received += len(fresh)
                    while self.chunks and self.base + len(self.chunks[0]) < self.taken - LIVE_KEEP_BEHIND_BYTES:
                        self.base += len(self.chunks.popleft())
                self.cond.notify_all()

    def _fill(self):
        """LiveRemuxBuffer thread: reads the stream ahead of the player; a stream that stops is asked for again, for as long as the player wants it, and goes on at the byte it stopped at."""
        # WARNING: owner 2026-12-30 (send_logs121, 22:39:25, and 2026-12-24 22:10:08): the server was silent for 10 s once and the stream was given up for good; what was held played on for 7 minutes, then the show fell to Static with PLAYBACK STALLED. The server sends the same bytes for the same ask, so it is asked again while the held minutes play; when they run out first, the player waits and the buffer wheel shows.
        name = ntpath.basename(self.path)
        target = _http_target(self.path)
        host = target[0] if target else None
        ended_at = None
        while True:
            conn = None
            try:
                conn, answer = self._ask()
                if self.resumes and host in _http_down:
                    _http_down.pop(host, None)
                    _http_down_count.pop(host, None)
                if not self._read(answer, name):
                    return
                if self.received < self.expected * LIVE_SHORT_END_PART and ended_at != self.received:
                    ended_at = self.received
                    raise OSError("it ended early")
                with self.cond:
                    self.done = True
                    self.cond.notify_all()
                return
            except (OSError, http.client.HTTPException, ValueError) as exc:
                if self.dropped:
                    return
                if self.received == 0 or isinstance(exc, ValueError):
                    with self.cond:
                        self.failed = str(exc)
                        self.cond.notify_all()
                    log.warning("[LIVE REMUX] %s: the server's stream stopped after %.1f MB: %s", name, self.received / 1048576.0, exc)
                    return
                self.resumes += 1
                if conn is None and host and isinstance(exc, OSError):
                    _http_mark_down(host, exc)
                log.warning("[LIVE REMUX] %s: the server's stream stopped after %.1f MB (%s); %.0f MB are held for the player and the stream is asked for again (try %d)", name,
                            self.received / 1048576.0, exc, self.held_bytes() / 1048576.0, self.resumes)
            finally:
                if conn is not None:
                    conn.close()
            with self.cond:
                if not self.dropped:
                    self.cond.wait_for(lambda: self.dropped, LIVE_RESUME_GAP_SECONDS)
                if self.dropped or self._idle(time.monotonic()):
                    self.dropped = True
                    return

    def take(self, offset, cancel):
        """The bytes at offset (at most HANDOFF_BYTES), waiting while they are on their way; b"" at the stream's end; None when the stream was dropped or the bytes were trimmed away. Raises OSError when the stream failed."""
        with self.cond:
            if self.player_waiting <= 0:
                self.wait_began = time.monotonic()
            self.player_waiting += 1
            try:
                while offset >= self.received and not self.done and self.failed is None and not self.dropped and not cancel.is_set():
                    self.cond.wait(WAIT_STEP_SECONDS)
            finally:
                self.player_waiting -= 1
            if self.dropped or cancel.is_set() or offset < self.base:
                return None
            if offset >= self.received:
                if self.failed is not None:
                    raise OSError(self.failed)
                return b""
            pos, out = self.base, []
            for chunk in self.chunks:
                end = pos + len(chunk)
                if end > offset:
                    out.append(chunk[max(0, offset - pos):])
                    if sum(len(c) for c in out) >= HANDOFF_BYTES:
                        break
                pos = end
            data = b"".join(out)[:HANDOFF_BYTES]
            self.taken = max(self.taken, offset + len(data))
            self.used_at = time.monotonic()
            self.cond.notify_all()
            return data

    def drop(self):
        with self.cond:
            self.dropped = True
            self.chunks.clear()
            self.cond.notify_all()


def _live_for_path(path):
    key = _key(path)
    with _live_lock:
        found = [st for st in _live_streams.values() if st.key == key and not st.dropped]
    return found[-1] if found else None


def _drop_other_live(keep):
    """Frees every live stream but `keep` and the next items still waited for."""
    now = time.monotonic()
    with _live_lock:
        gone = [st for st in _live_streams.values() if st is not keep and (st.next_until is None or now > st.next_until)]
        for st in gone:
            _live_streams.pop(st.token, None)
    for st in gone:
        st.drop()


def _open_live_found(host, live_url, seconds):
    """(connection, answer, key frame time, length, size, the time the server handed ffmpeg) of a live stream the server started on the key frame at or before `seconds` in one ask (find=1); None from a server too old to say (its answer has no key frame time), and the caller asks the old way. Raises OSError when the server does not answer."""
    conn = None
    try:
        conn = http.client.HTTPConnection(_host_address(host), HTTP_PORT, timeout=LIVE_PROBE_SECONDS)
        conn.request("GET", "%s?t=%.3f&find=1" % (live_url, max(0.0, float(seconds))))
        answer = conn.getresponse()
    except (OSError, http.client.HTTPException) as exc:
        if conn is not None:
            conn.close()
        _forget_address(host)
        _http_mark_down(host, exc)
        raise OSError("the live stream could not be asked for: %s" % exc)
    start = answer.getheader(LIVE_START_HEADER)
    if answer.status != 200 or start is None:
        conn.close()
        if answer.status == 200:
            return None
        raise OSError("the server could not start the live stream: it answered %s" % answer.status)
    try:
        return conn, answer, float(start), float(answer.getheader(LIVE_LENGTH_HEADER) or 0), int(answer.getheader(LIVE_SIZE_HEADER) or 0), float(answer.getheader(LIVE_SEEK_HEADER) or start)
    except ValueError as exc:
        conn.close()
        raise OSError("the server's live stream headers could not be read: %s" % exc)


def _start_live(path, seconds):
    """Asks the server which key frame its stream of the AVI starts on from `seconds` and starts reading that stream into memory; returns the _LiveStream; raises OSError when the server does not answer."""
    target = _http_target(path)
    if target is None:
        raise OSError("%s is not a path on a server's share" % path)
    host, url = target
    live_url = "/live/" + url[len("/f/"):]
    began = time.monotonic()
    opened = _open_live_found(host, live_url, seconds)
    if opened is not None:
        conn, answer, start, length, size, seek = opened
        if host in _http_down:
            _since = _http_down.pop(host, None)
            if _since is not None:
                log.info("[SHARE RELAY HTTP] %s answers over HTTP again after %d failed ask(s) over %.0f s; its files are read over HTTP", host,
                         _http_down_count.pop(host, 0), time.monotonic() - _since)
        rate = size / length if size > 0 and length > 0 else float(BUFFER_FALLBACK_BYTES_PER_SECOND)
        log.info("[LIVE REMUX] %s: the server repackages it from the key frame at %.1fs (asked %.1fs), found and started in %.0f ms",
                 ntpath.basename(str(path)), start, float(seconds), (time.monotonic() - began) * 1000.0)
        stream = _LiveStream(path, seconds, start, _host_address(host), "%s?t=%.3f" % (live_url, seek), rate, opened=(conn, answer),
                             expected=size * max(0.0, 1.0 - start / length) if size > 0 and length > 0 else 0)
        with _live_lock:
            _live_streams[stream.token] = stream
        return stream
    conn = None
    try:
        address = _host_address(host)
        conn = http.client.HTTPConnection(address, HTTP_PORT, timeout=LIVE_PROBE_SECONDS)
        conn.request("GET", "%s?t=%.3f&probe=1" % (live_url, max(0.0, float(seconds))))
        answer = conn.getresponse()
        body = answer.read()
    except (OSError, http.client.HTTPException) as exc:
        _forget_address(host)
        _http_mark_down(host, exc)
        raise OSError("the live stream of %s could not be asked for: %s" % (ntpath.basename(str(path)), exc))
    finally:
        if conn is not None:
            conn.close()
    try:
        if answer.status != 200:
            raise ValueError("the server answered %s" % answer.status)
        found = json.loads(body.decode("utf-8"))
        start = float(found["start"])
        # WARNING: owner 2026-12-24, send_logs84: the stream is asked for from the time the server hands ffmpeg ("seek"), which can be a key frame after where that stream really begins ("start"); a server without "seek" sends the two the same.
        seek = float(found.get("seek", start))
        size = int(found.get("size") or 0)
        length = float(found.get("length") or 0)
    except (ValueError, KeyError, TypeError) as exc:
        raise OSError("the server could not start the live stream of %s: %s" % (ntpath.basename(str(path)), exc))
    if host in _http_down:
        _since = _http_down.pop(host, None)
        if _since is not None:
            log.info("[SHARE RELAY HTTP] %s answers over HTTP again after %d failed ask(s) over %.0f s; its files are read over HTTP", host,
                     _http_down_count.pop(host, 0), time.monotonic() - _since)
    rate = size / length if size > 0 and length > 0 else float(BUFFER_FALLBACK_BYTES_PER_SECOND)
    log.info("[LIVE REMUX] %s: the server repackages it from the key frame at %.1fs (asked %.1fs), found in %.0f ms",
             ntpath.basename(str(path)), start, float(seconds), (time.monotonic() - began) * 1000.0)
    stream = _LiveStream(path, seconds, start, address, "%s?t=%.3f" % (live_url, seek), rate,
                         expected=size * max(0.0, 1.0 - start / length) if size > 0 and length > 0 else 0)
    with _live_lock:
        _live_streams[stream.token] = stream
    return stream


def live_open(path, seconds):
    """(loopback address for the player, the time in the file its stream starts at) for a server's AVI from `seconds`: a next item already read ahead from that time is used, else the server's stream is started; every other live stream but the next items is freed. Raises OSError when the server does not answer."""
    _hold_on_for_tune()
    held = _live_for_path(path)
    if held is not None and held.taken == 0 and held.failed is None and abs(held.asked_s - float(seconds)) < 1.0:
        stream = held
        stream.next_until = None
        log.info("[LIVE REMUX] %s: the stream read ahead as the next item is used (%.0f KB already here)", ntpath.basename(str(path)), stream.received / 1024.0)
    else:
        stream = _start_live(path, seconds)
    _drop_other_live(stream)
    with _lock:
        if not _ensure_server_locked():
            raise OSError("the relay could not start")
        port = _server.server_address[1]
    return "http://127.0.0.1:%d/l/%s/%s" % (port, stream.token, urllib.parse.quote(ntpath.basename(str(path)))), stream.start_s


def _prepare_live_next(path, seconds, starts_in):
    """Starts reading ahead the server's stream of the next item, an AVI, from `seconds`; its stream is kept until it starts."""
    def _run():
        try:
            hold_for_tune()
            held = _live_for_path(path)
            if held is not None and abs(held.asked_s - float(seconds)) < 1.0:
                held.next_until = time.monotonic() + max(0.0, float(starts_in)) + BUFFER_IDLE_DROP_SECONDS
                return
            stream = _start_live(path, seconds)
            stream.next_until = time.monotonic() + max(0.0, float(starts_in)) + BUFFER_IDLE_DROP_SECONDS
            log.info("[LIVE REMUX] %s: read ahead as the next item, %.0fs before it starts", ntpath.basename(str(path)), float(starts_in))
        except OSError as exc:
            log.warning("[LIVE REMUX] %s: the next item could not be read ahead: %s", ntpath.basename(str(path)), exc)
    threading.Thread(target=_run, daemon=True, name="LiveRemuxNext").start()
    return True


def _send_live(conn, data, stream):
    """Sends all of data to the player, waiting in WAIT_STEP_SECONDS steps while the player is not reading; raises ConnectionError once the stream is dropped."""
    view = memoryview(data)
    while view:
        if stream.dropped:
            raise ConnectionError("the stream was dropped")
        try:
            sent = conn.send(view)
        except socket.timeout:
            # WARNING: the normal end: nothing arrived within the wait; it is read again on the next pass.
            continue
        view = view[sent:]


class _PlayerGone:
    """is_set() is True once the player closed its side: a stopped player's wait for a stream that is being asked for again ends."""

    def __init__(self, conn):
        self.conn = conn

    def is_set(self):
        return _player_hung_up(self.conn)


def _serve_live(conn, head_only, token):
    """Hands the player a live stream from its start, as it comes; the player cannot seek in it."""
    with _live_lock:
        stream = _live_streams.get(token)
    if stream is None or stream.dropped:
        _send_head(conn, 404, [("Content-Length", "0")])
        return
    _send_head(conn, 200, [("Content-Type", "video/mp2t" if str(stream.path).lower().endswith((".ts", ".m2ts")) else "video/x-matroska")])
    if head_only:
        return
    cancel = _PlayerGone(conn)
    offset = 0
    with stream.cond:
        stream.serving += 1
    # WARNING: owner 2026-12-01 (send_logs10, "ed edd and eddy keeps going static"): the player stops reading while its own read-ahead is full, and the request's 10 s read timeout ended the hand-off about 17 s into every show; the player then played the 3 minutes it held and fell to Static. A full player is waited on for as long as the stream lives.
    conn.settimeout(WAIT_STEP_SECONDS)
    try:
        while True:
            data = stream.take(offset, cancel)
            if not data:
                return
            _send_live(conn, data, stream)
            offset += len(data)
    except OSError as exc:
        log.warning("[LIVE REMUX] %s: handing the stream to the player stopped: %s", ntpath.basename(stream.path), exc)
    finally:
        with stream.cond:
            stream.serving -= 1
            stream.used_at = time.monotonic()


def _share_parts(path):
    """(host, [share, folder, ..., name]) of a path on a server's share at the address it is reached at now, or None."""
    location = _current_location(str(path or ""))
    if not location.startswith("\\\\") or location.startswith("\\\\?\\"):
        return None
    parts = [p for p in location[2:].split("\\") if p]
    return (parts[0], parts[1:]) if len(parts) >= 2 else None


def http_url(path):
    """The address a server's media file is read at over its HTTP file server (for the player's and the header probe's own reads), or None for a file of this PC."""
    target = _http_target(path)
    return None if target is None else "http://%s:%d%s" % (target[0], HTTP_PORT, target[1])


def server_answers(path):
    """True when the server a share path (a file, or the share's root) is on answers its HTTP file server's /alive; never touches the share. Marks the server down or up for http_down."""
    found = _share_parts(path)
    if found is None:
        return False
    host = found[0]
    conn = None
    try:
        conn = http.client.HTTPConnection(_host_address(host), HTTP_PORT, timeout=HTTP_CHECK_SECONDS)
        conn.request("GET", "/alive")
        answer = conn.getresponse()
        answer.read()
        ok = answer.status == 204
    except (OSError, http.client.HTTPException) as exc:
        _forget_address(host)
        _http_mark_down(host, exc)
        return False
    finally:
        if conn is not None:
            conn.close()
    if ok and host in _http_down:
        _since = _http_down.pop(host, None)
        if _since is not None:
            log.info("[SHARE RELAY HTTP] %s answers over HTTP again after %d failed ask(s) over %.0f s; its files are read over HTTP", host,
                     _http_down_count.pop(host, 0), time.monotonic() - _since)
    return ok


_server_facts = {}
_tune_hold = {"until": 0.0, "held": 0, "began": 0.0}


def _hold_on_for_tune():
    """A channel's show is being opened: background asks to the server wait until its first picture (tune_picture) or TUNE_HOLD_SECONDS at most."""
    # WARNING: owner 2026-12-01: "yes hold this work, channel loading and clean video playback is top priority"; in send_logs4 the next shows' size asks (1.8 s each), 13 folder checks and the caption lookups shared the Wi-Fi with every tune.
    now = time.monotonic()
    _tune_hold.update(until=now + TUNE_HOLD_SECONDS, held=0, began=now)


def tune_picture():
    """The tuned show's first picture is up: the background asks held for it go on."""
    now = time.monotonic()
    if _tune_hold["until"] <= now:
        return
    _tune_hold["until"] = 0.0
    if _tune_hold["held"]:
        log.info("[SHARE RELAY] the tune's first picture came %.1fs after it began; %d background ask(s) held for it go on", now - _tune_hold["began"], _tune_hold["held"])


def tune_holding():
    """True while a tune holds the background asks."""
    return time.monotonic() < _tune_hold["until"]


def hold_for_tune():
    """Waits (on a background thread only, never the screen's) while a tune holds the background asks to the server."""
    if threading.current_thread() is threading.main_thread() or not tune_holding():
        return
    _tune_hold["held"] += 1
    while tune_holding():
        time.sleep(_wait_s("WAIT_SHARE_RELAY_HOLD_FOR_TUNE_SLEEP", 0.05))


def _facts_key(path):
    """The share and the path inside it, lower case: the same for a file whatever name or address its server is reached at."""
    found = _share_parts(path)
    return "\\".join(found[1]).lower() if found else None


def note_server_facts(facts):
    """Takes [(path on a server's share, size in bytes, modified time in seconds)] from the server's file list (server_remote_files), the facts the server's scans stored, so a file of the list is never asked for its size or whether it is there."""
    # WARNING: owner 2026-12-01: "it has no need to ask for the file size ... the HUB should have already scanned and stored this data when each file goes through its scans ... if there are unnecessary asks for this info remove them".
    held = {}
    for path, size, mtime in facts or ():
        key = _facts_key(path)
        try:
            if key and size is not None and mtime is not None:
                held[key] = (int(size), int(float(mtime) * 1e9))
        except (TypeError, ValueError) as _swallowed_error:
            _log_swallowed("note_server_facts: a file entry with a size or time that is not a number", _swallowed_error)
    _server_facts.clear()
    _server_facts.update(held)


def _known_facts(path):
    """(size, mtime_ns, where from) of a server's file known on this PC with no ask: its kept copy's own (exact), else the server's file list (the time to the second); None when neither knows it. A kept copy whose size the server's list no longer gives is not used."""
    key = _facts_key(path)
    listed = _server_facts.get(key) if key else None
    cache_path = _cache_file(path)
    meta = _load_meta(cache_path) if cache_path else None
    if meta is not None and (listed is None or listed[0] == meta[0]):
        return meta[0], meta[1], "kept"
    if listed is not None:
        return listed[0], listed[1], "server"
    return None


def _forget_facts(path):
    """A file whose size or time on the server is not what this PC held: its listed facts and its kept copy are let go, so the next open asks the server."""
    key = _facts_key(path)
    if key:
        _server_facts.pop(key, None)
    cache_path = _cache_file(path)
    if cache_path:
        try:
            os.remove(cache_path)
        except FileNotFoundError:
            # WARNING: the normal end: the file had no kept copy.
            pass
        except OSError as _swallowed_error:
            _log_swallowed("_forget_facts: removing a kept copy of a file that changed", _swallowed_error)


def http_exists(paths):
    """{path: True or False} for files on one server's shares, from one ask to its HTTP file server; None when the server does not answer (nothing is known then)."""
    out = {p: True for p in paths if _facts_key(p) in _server_facts}
    asked = [(p, _share_parts(p)) for p in paths if p not in out]
    asked = [(p, found) for p, found in asked if found is not None]
    if not asked:
        return out
    hold_for_tune()
    host = asked[0][1][0]
    for start in range(0, len(asked), EXISTS_BATCH):
        part = asked[start:start + EXISTS_BATCH]
        body = json.dumps([found[1] for _p, found in part]).encode("utf-8")
        conn = None
        try:
            conn = http.client.HTTPConnection(_host_address(host), HTTP_PORT, timeout=HTTP_CHECK_SECONDS)
            conn.request("POST", "/exists", body=body, headers={"Content-Type": "application/json"})
            answer = conn.getresponse()
            data = answer.read()
            if answer.status != 200:
                raise OSError("the server answered %s" % answer.status)
            flags = json.loads(data.decode("utf-8"))
        except (OSError, http.client.HTTPException, ValueError) as exc:
            _forget_address(host)
            _http_mark_down(host, exc)
            return None
        finally:
            if conn is not None:
                conn.close()
        out.update({p: bool(flag) for (p, _found), flag in zip(part, flags)})
    return out


def http_stat(path, wait_for_tune=True):
    """(size, mtime_ns) of a server's media file: the facts the server's file list gave (or its kept copy's) with no ask, else asked of its HTTP file server; raises OSError when the server does not answer or does not have the file. A background ask waits while a tune holds them; the tune's own ask (wait_for_tune False) never does."""
    key = _facts_key(path)
    if key in _server_facts:
        return _server_facts[key]
    known = _known_facts(path)
    if known is not None:
        return known[0], known[1]
    if wait_for_tune:
        hold_for_tune()
    handle = _open_http(path)
    handle.close()
    return handle.size, handle.mtime_ns


def _http_mark_down(host, why):
    if isinstance(why, socket.gaierror) and _switch_to_address("\\\\" + str(host) + "\\x"):
        return
    first = host not in _http_down
    _http_down_count[host] = _http_down_count.get(host, 0) + 1
    if first:
        _http_down[host] = time.monotonic()
        log.warning("[SHARE RELAY HTTP] %s did not answer over HTTP (%s); its files cannot be read until it answers (the share is not used), and every new read asks it again", host, why)


def http_down(path):
    """True while the server a share file is on has not answered over HTTP since its last failure (memory only; the screen thread can call it)."""
    target = _http_target(path) if str(path or "").startswith("\\\\") else None
    return bool(target and target[0] in _http_down)


def _host_address(host):
    """The network address of a server's name: the address last found for it, at once, with the name asked again on its own thread once that address is HTTP_ADDRESS_KEEP_SECONDS old or a read failed; the name is waited for only the first time. Raises socket.gaierror when the name has never been found."""
    held = _host_addresses.get(host)
    now = time.monotonic()
    if held is not None:
        if now - held[1] >= HTTP_ADDRESS_KEEP_SECONDS:
            _refresh_address(host)
        return held[0]
    # WARNING: owner logs 2026-11-30 (send_logs113: the first 1 MB of every new read took 0.6 to 2.5 s over a link giving 4 MB/s): every new connection asked Windows for the server's name again; it is asked once and the address kept.
    found = socket.getaddrinfo(host, HTTP_PORT, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    _host_addresses[host] = (found, now)
    return found


_address_lookups = set()


def _refresh_address(host):
    """Asks for the server's name again on its own thread (one at a time per server); the address in use stays until a new one is found."""
    with _lock:
        held = _host_addresses.get(host)
        if host in _address_lookups or (held is not None and time.monotonic() - held[1] < HTTP_ADDRESS_KEEP_SECONDS):
            return
        _address_lookups.add(host)

    def _run():
        try:
            found = socket.getaddrinfo(host, HTTP_PORT, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
            old = _host_addresses.get(host)
            _host_addresses[host] = (found, time.monotonic())
            if old is not None and old[0] != found:
                log.info("[SHARE RELAY HTTP] %s is at %s now (it was at %s)", host, found, old[0])
        except Exception as exc:
            old = _host_addresses.get(host)
            if old is not None:
                _host_addresses[host] = (old[0], time.monotonic() - HTTP_ADDRESS_KEEP_SECONDS + HTTP_ADDRESS_RETRY_SECONDS)
            _log_swallowed("share_relay: asking for the server's name again (the last address it had is kept)", exc)
        finally:
            with _lock:
                _address_lookups.discard(host)
    threading.Thread(target=_run, daemon=True, name="ShareRelayAddress").start()


def _forget_address(host):
    """A read of the server failed: its name is asked again on its own thread, and the last address found is kept until a new one is."""
    # WARNING: owner logs 2026-12-01 (send_logs4): after a 4 s drop every read waited for the server's name again, 1.5 to 3.1 s each; the last address is kept and the name is asked in the background.
    held = _host_addresses.get(host)
    if held is not None:
        _host_addresses[host] = (held[0], -1e9)
        _refresh_address(host)


def _url_name(url):
    return urllib.parse.unquote(str(url).split("?", 1)[0].rsplit("/", 1)[-1])


class _HttpHandle:
    """A share file read from the server's HTTP file server, with the seek and read a share handle has: one open ranged answer is read on while the reads follow each other, and a seek elsewhere asks again from there."""

    def __init__(self, host, url, known=None, path=None):
        self.host, self.url, self.path = host, url, path
        self.pos = 0
        self._conn = None
        self._spare = None
        self._answer = None
        self._answer_pos = None
        self._check = None
        self.cut = False
        t0 = time.monotonic()
        self.address = _host_address(host)
        if known is not None:
            # WARNING: owner 2026-12-01: "it has no need to ask for the file size"; a file whose size and time this PC holds is read with no size ask first; the first answer's own size and time are checked against them.
            self.size, self.mtime_ns = int(known[0]), int(known[1])
            self._check = known
            return
        t1 = time.monotonic()
        conn = http.client.HTTPConnection(self.address, HTTP_PORT, timeout=HTTP_CONNECT_SECONDS)
        try:
            conn.request("HEAD", url)
            answer = conn.getresponse()
            answer.read()
        except BaseException:
            conn.close()
            _forget_address(host)
            raise
        t2 = time.monotonic()
        if (t2 - t0) * 1000.0 >= HTTP_SLOW_MS:
            log.info("[SHARE RELAY HTTP] %s: the size ask took %.0f ms (finding the server %.0f ms, its answer %.0f ms)",
                     _url_name(url), (t2 - t0) * 1000.0, (t1 - t0) * 1000.0, (t2 - t1) * 1000.0)
        if answer.status != 200 or answer.will_close:
            conn.close()
        else:
            # WARNING: the server keeps the connection open after a HEAD (HTTP/1.1), so the first read goes on it with no new connection.
            self._spare = conn
        if answer.status != 200:
            raise _HttpRefused(answer.status)
        self.size = int(answer.getheader("Content-Length") or 0)
        self.mtime_ns = int(answer.getheader(HTTP_MTIME_HEADER) or 0)

    def seek(self, pos):
        self.pos = int(pos)

    def _ask(self):
        self._drop_answer()
        t0 = time.monotonic()
        spare, self._spare = self._spare, None
        answer = None
        if spare is not None:
            try:
                self._conn = spare
                answer = self._send_get()
            except (OSError, http.client.HTTPException):
                # WARNING: a kept connection the server already closed is the normal end of a quiet one; the read is asked again on a new connection.
                self._drop_answer()
        if answer is None:
            self._conn = http.client.HTTPConnection(self.address, HTTP_PORT, timeout=HTTP_CONNECT_SECONDS)
            answer = self._send_get()
        took = (time.monotonic() - t0) * 1000.0
        if took >= HTTP_SLOW_MS:
            log.info("[SHARE RELAY HTTP] %s: the server took %.0f ms to start sending from byte %d", _url_name(self.url), took, self.pos)
        if answer.status != 206:
            raise _HttpRefused(answer.status)
        if self._check is not None:
            self._check_answer(answer)
        self._answer, self._answer_pos = answer, self.pos

    def _check_answer(self, answer):
        """The first answer of a read opened from known facts: when the server's size or time differs from them (the file changed on the server), the facts and the kept copy are let go and the read fails once, so the next open asks the server."""
        known, self._check = self._check, None
        try:
            total = int(str(answer.getheader("Content-Range") or "").rsplit("/", 1)[-1])
        except ValueError as _caught:
            _log_swallowed("_check_answer: total = int(str(answer.getheader('Content-Range') or '').rsplit('/', 1", _caught)
            total = None
        mtime_ns = int(answer.getheader(HTTP_MTIME_HEADER) or 0)
        # WARNING: owner logs 2026-12-01 (send_logs6, Ben 10 "changed on the server ... (214386618 bytes, now 214386618)"): a kept copy made from the server's file list holds the list's time, which is to the second, so its time is never compared closer than that; a copy held to the nanosecond was thrown away for a file that had not changed, and the show and its guide preview opened cold (7 s).
        slack = 1000000000
        if (total is not None and total != known[0]) or (mtime_ns and abs(mtime_ns - known[1]) > slack):
            log.warning("[SHARE RELAY HTTP] %s changed on the server since its facts were stored here (%s bytes, now %s; its time %.3f s apart); it is asked again",
                        _url_name(self.url), known[0], total, abs(mtime_ns - known[1]) / 1e9 if mtime_ns else 0.0)
            if self.path:
                _forget_facts(self.path)
            self._drop_answer()
            raise _HttpChanged("the file changed on the server")

    def _send_get(self):
        """Asks for the file from self.pos on: up to HTTP_READ_SECONDS for the answer to start, then up to HTTP_STALL_SECONDS between its bytes."""
        self._conn.request("GET", self.url, headers={"Range": "bytes=%d-" % self.pos})
        sock = self._conn.sock
        if sock is not None:
            sock.settimeout(HTTP_READ_SECONDS)
        answer = self._conn.getresponse()
        if sock is not None:
            sock.settimeout(HTTP_STALL_SECONDS)
        return answer

    def read(self, count):
        if self.pos >= self.size:
            return b""
        try:
            if self._answer is None or self._answer_pos != self.pos:
                self._ask()
            chunk = self._read_on(int(count))
            if self.cut:
                raise _ReadCut("the read was cut")
        except (OSError, http.client.HTTPException) as exc:
            self._drop_answer()
            # WARNING: a read cut on purpose (cut_read, a channel change) says nothing about the server; it is never counted as the server failing.
            if self.cut:
                raise _ReadCut("HTTP read of %s was cut at a channel change" % self.url)
            if not isinstance(exc, (_HttpRefused, _HttpChanged)):
                _forget_address(self.host)
                _http_mark_down(self.host, "a read failed: %s" % exc)
            raise OSError("HTTP read of %s failed: %s" % (self.url, exc))
        self.pos += len(chunk)
        self._answer_pos = self.pos
        return chunk

    def _read_on(self, count):
        """Up to `count` bytes of the open answer. A connection that sends nothing for HTTP_STALL_SECONDS is dropped: the bytes it sent are kept and the next read asks on a new connection from there, or, when it sent none, a new connection is asked at once; a new connection that also sends nothing fails the read."""
        # WARNING: owner 2026-12-23 (send_logs74): "if you lose connection to the server, right after it happens, not after you lose the buffer, reset the connection instead of trying over and over again to connect the old one. pick back up the buffer before its lost"; on 12/22 at 22:54 each stalled read was waited on for HTTP_READ_SECONDS while new asks were answered in about 1 s.
        got = bytearray()
        renewed = False
        while len(got) < count:
            try:
                piece = self._answer.read1(count - len(got))
            except TimeoutError as stall:
                if self.cut or renewed:
                    raise
                log.info("[SHARE RELAY HTTP] %s: its connection sent nothing for %.0f s (%s); a new connection carries on from byte %d",
                         _url_name(self.url), HTTP_STALL_SECONDS, stall, self.pos + len(got))
                self._drop_answer()
                if got:
                    break
                renewed = True
                self._ask()
                continue
            if not piece:
                break
            got += piece
        return bytes(got)

    def _drop_answer(self):
        conn, self._conn, self._answer = self._conn, None, None
        if conn is not None:
            try:
                conn.close()
            except OSError as _swallowed_error:
                _log_swallowed("_HttpHandle: closing an HTTP read", _swallowed_error)

    def cut_read(self):
        """Ends a read on its way from another thread at once (a channel change left its file): the connection is shut, so the reading thread gets _ReadCut instead of the rest of its bytes."""
        self.cut = True
        conn = self._conn
        sock = getattr(conn, "sock", None) if conn is not None else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError as _cut_error:
                _log_swallowed("_HttpHandle.cut_read: shutting the connection of a read the channel change left", _cut_error)

    def close(self):
        self._drop_answer()
        spare, self._spare = self._spare, None
        if spare is not None:
            try:
                spare.close()
            except OSError as _swallowed_error:
                _log_swallowed("_HttpHandle: closing a kept HTTP connection", _swallowed_error)


class _HttpRefused(OSError):
    """The server's HTTP file server answered, but not with the file (an old server, or a file outside its shared videos)."""


class _HttpChanged(OSError):
    """The server's file is not the size or time this PC held for it (it changed on the server)."""


class _ReadCut(OSError):
    """A read cut on purpose because a channel change left its file (_HttpHandle.cut_read)."""


def _switch_to_address(path):
    """server_remote_files.use_address_if_name_lost for the server of a share path; True when its paths now go to its address."""
    _current_location(path)
    module = _remote_files_module[0]
    if not module:
        return False
    try:
        return bool(module.use_address_if_name_lost(str(path)[2:].split("\\", 1)[0]))
    except Exception as _swallowed_error:
        _log_swallowed("_switch_to_address", _swallowed_error)
        return False


def _open_http(path, _retry=False):
    """A handle reading a share file over the server's HTTP file server; raises OSError when the server does not answer or does not serve that file (the share is never opened in its place)."""
    target = _http_target(path)
    if target is None:
        raise OSError("%s is not a path on a server's share" % path)
    host, url = target
    was_down = host in _http_down
    try:
        handle = _HttpHandle(host, url, _known_facts(path), path)
    except _HttpRefused as exc:
        log.warning("[SHARE RELAY HTTP] %s answered %s for %s; it cannot be read (the share is not used)", host, exc, ntpath.basename(str(path)))
        # WARNING: owner 2026-12-25 (send_logs96: One Piece 756's .converting.mp4, renamed long ago, asked for again at every sweep): a 404 is the server saying the file is not there, which a caller can tell from a server that did not answer.
        if exc.args and exc.args[0] == 404:
            raise FileNotFoundError(errno.ENOENT, "the server answered 404 for %s" % ntpath.basename(str(path)))
        raise OSError("the server answered %s for %s" % (exc, ntpath.basename(str(path))))
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # WARNING: owner 2026-11-28 (plan step B4): a server whose name stopped resolving is read at its last known address; one more try is made there at once.
        if isinstance(exc, socket.gaierror) and not _retry and _switch_to_address(path):
            return _open_http(path, _retry=True)
        _http_mark_down(host, exc)
        raise OSError("%s did not answer over HTTP: %s" % (host, exc))
    if was_down:
        _since = _http_down.pop(host, None)
        if _since is not None:
            log.info("[SHARE RELAY HTTP] %s answers over HTTP again after %d failed ask(s) over %.0f s; its files are read over HTTP", host,
                     _http_down_count.pop(host, 0), time.monotonic() - _since)
    return handle


class _Source:
    """One share file: its size and time, and a few idle handles kept open so each request does not pay the server's open again."""

    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.Lock()
        self.idle = []
        self.size = None
        self.mtime_ns = None
        self.fill_lock = threading.Lock()

    def acquire(self):
        now = time.monotonic()
        with self.lock:
            while self.idle:
                handle, since = self.idle.pop()
                if now - since <= IDLE_HANDLE_SECONDS and not (isinstance(handle, _HttpHandle) and handle.host in _http_down):
                    return handle
                try:
                    handle.close()
                except OSError as _swallowed_error:
                    _log_swallowed("_Source.acquire: closing an old share handle", _swallowed_error)
        # WARNING: owner 2026-11-30: "just remove it now so i know when HTTP dont work instead of wondering when the share comes up"; a share file is read over the server's HTTP file server only.
        if str(self.path).startswith("\\\\"):
            handle = _open_http(self.path)
            self.size, self.mtime_ns = handle.size, handle.mtime_ns
            return handle
        handle = open(_openable(self.path), "rb", buffering=0)
        st = os.fstat(handle.fileno())
        self.size, self.mtime_ns = int(st.st_size), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        return handle

    def release(self, handle, ok=True):
        if not ok:
            try:
                handle.close()
            except OSError as _swallowed_error:
                _log_swallowed("_Source.release: closing a failed share handle", _swallowed_error)
            return
        with self.lock:
            if len(self.idle) < MAX_IDLE_HANDLES_PER_FILE:
                self.idle.append((handle, time.monotonic()))
                return
        try:
            handle.close()
        except OSError as _swallowed_error:
            _log_swallowed("_Source.release: closing a spare share handle", _swallowed_error)

    def close_all(self):
        with self.lock:
            handles, self.idle = self.idle, []
            self.size = None
            self.mtime_ns = None
        for handle, _since in handles:
            try:
                handle.close()
            except OSError as _swallowed_error:
                _log_swallowed("_Source.close_all: closing a share handle", _swallowed_error)


def _source_for(path):
    key = _key(path)
    with _lock:
        src = _sources.get(key)
        if src is None:
            src = _Source(path)
            _sources[key] = src
            if len(_sources) > MAX_REGISTERED_FILES:
                for old_key in [k for k in _sources if k != key][:len(_sources) - MAX_REGISTERED_FILES]:
                    _sources.pop(old_key).close_all()
        return src


def hold(paths, seconds=None):
    """Keeps the idle handles of these files from being closed by the sweeper for this many seconds from now (each call renews them); the player's caller names the files airing now or next on every streamed channel."""
    until = time.monotonic() + (HOLD_SECONDS if seconds is None else float(seconds))
    with _lock:
        for path in paths:
            if live_remux(path):
                continue
            _held[_key(path)] = until
        if len(_held) > HELD_FILES_MAX:
            now = time.monotonic()
            for key in [k for k, t in _held.items() if t < now]:
                _held.pop(key, None)


def has_open_handle(path):
    """True when this PC already holds the share file open (an idle handle kept by the relay), or the file is held as airing now or next and was opened before; the tune's file check is then answered without asking the share again."""
    # WARNING: owner 2026-11-29: "wouldnt it be nice for windows to just have a like a shortcut to that file ready"; the file check asked the share by its path on every tune (530 to 830 ms over Wi-Fi in send_logs95) though the relay had the file open. A file that went missing still fails when it is opened, and that path deals with it as before.
    key = _key(path)
    with _lock:
        src = _sources.get(key)
    if src is None:
        return False
    with src.lock:
        if src.idle:
            return True
    return src.size is not None and _is_held(key, time.monotonic())


def _is_held(key, now):
    with _lock:
        until = _held.get(key)
        if until is None:
            return False
        if until < now:
            _held.pop(key, None)
            return False
        return True


def _reap_idle_handles():
    """Closes idle handles older than IDLE_HANDLE_SECONDS, except those of held files."""
    now = time.monotonic()
    with _lock:
        sources = list(_sources.items())
    for key, src in sources:
        if _is_held(key, now):
            continue
        with src.lock:
            keep = []
            for handle, since in src.idle:
                if now - since > IDLE_HANDLE_SECONDS:
                    try:
                        handle.close()
                    except OSError as _swallowed_error:
                        _log_swallowed("_reap_idle_handles: closing an idle share handle", _swallowed_error)
                else:
                    keep.append((handle, since))
            src.idle = keep


# ============================================================================
# SECTION: The kept index copy
# ============================================================================

def move_kept_copies(old_dir):
    """Moves every kept copy from an older folder into the index folder (a copy already there stays), then removes the emptied old folder; returns how many moved."""
    if not _cache_dir or not old_dir or not os.path.isdir(old_dir) or os.path.normcase(os.path.abspath(old_dir)) == os.path.normcase(os.path.abspath(_cache_dir)):
        return 0
    moved = 0
    for name in os.listdir(old_dir):
        source = os.path.join(old_dir, name)
        target = os.path.join(_cache_dir, name)
        if not name.endswith(".rix") or os.path.exists(target):
            continue
        try:
            os.replace(source, target)
            moved += 1
        except OSError as _swallowed_error:
            _log_swallowed("move_kept_copies: moving one kept copy", _swallowed_error)
    shutil.rmtree(old_dir, ignore_errors=True)
    return moved


_content_keys = {}


def note_content_key(path, content_key):
    """Tells the relay the record key of a file (the same on the server and on every User), so its kept copy is named by the video, not by where it is reached; a copy already kept under the old name moves to the new one once."""
    if not path or not content_key or not re.match(r"^[0-9A-Za-z_-]{6,128}$", str(content_key)):
        return
    with _lock:
        if len(_content_keys) > MAX_REGISTERED_FILES * 64:
            _content_keys.clear()
        _content_keys[_key(path)] = str(content_key)


def _cache_file(path):
    if not _cache_dir:
        return None
    suffix = ".rix"
    by_path = os.path.join(_cache_dir, hashlib.sha1(_key(path).encode("utf-8", "replace")).hexdigest() + suffix)
    with _lock:
        content_key = _content_keys.get(_key(path))
    if not content_key:
        return by_path
    by_video = os.path.join(_cache_dir, content_key + suffix)
    # WARNING: owner 2026-11-27: "should we do something more perminint for those headers and index"; a copy kept under the old path name before the record key was known is moved under the video's name the first time it is asked for.
    if not os.path.exists(by_video) and os.path.exists(by_path):
        try:
            os.replace(by_path, by_video)
        except OSError as _swallowed_error:
            _log_swallowed("_cache_file: moving a kept copy under the video's name", _swallowed_error)
            return by_path
    return by_video


def kept_copy_bytes(path, max_bytes=None):
    """The whole kept copy of a file (its header line, head and tail) as bytes, for sending to a User, or None. A copy over max_bytes whose start holds the bytes past the header (RIX2) is sent without them, marked RIX1, so its header and index still go in one message and the User adds those bytes itself at its next warm."""
    cache_path = _cache_file(path)
    meta = _load_meta(cache_path) if cache_path else None
    if meta is None:
        return None
    try:
        with open(cache_path, "rb") as fh:
            data = fh.read()
    except OSError as _swallowed_error:
        _log_swallowed("kept_copy_bytes: reading a kept copy", _swallowed_error)
        return None
    size, mtime_ns, head_len, tail_len = meta
    # WARNING: owner 2026-12-11 ("do the first one"): a big file's copy with KEPT_AFTER_HEAD_BYTES is about 13 MB, over the 11.9 MB one message to a User can carry; sent whole, the User was told there is no copy and read all of it over the network.
    if max_bytes is not None and len(data) > max_bytes and data[:len(_MAGIC_AFTER_HEAD)] == _MAGIC_AFTER_HEAD:
        cut = min(KEPT_AFTER_HEAD_BYTES, head_len)
        body = data[_META.size:]
        data = _META.pack(_MAGIC, size, mtime_ns, head_len - cut, tail_len) + body[:head_len - cut] + body[head_len:]
    return data


def install_kept_copy(path, data):
    """Saves a kept copy another computer made of the same video (the server, from its own drive) as this PC's copy of path; its header is written again with the size and time this PC sees for the file (one look at the share), so it matches the relay's own check. False when the copy is not a whole one or the sizes differ."""
    cache_path = _cache_file(path)
    if not cache_path or not data or len(data) < _META.size:
        return False
    try:
        if str(path or "").startswith("\\\\"):
            src = _source_for(path)
            src.release(src.acquire())
            size, mtime_ns = int(src.size), int(src.mtime_ns)
        else:
            st = os.stat(_openable(path))
            size, mtime_ns = int(st.st_size), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
    except OSError as _swallowed_error:
        _log_swallowed("install_kept_copy: looking at the file on the server", _swallowed_error)
        return False
    magic, sent_size, _sent_mtime, head_len, tail_len = _META.unpack(data[:_META.size])
    whole = _META.size + head_len + tail_len
    if magic not in _MAGICS or int(sent_size) != int(size) or len(data) < whole:
        return False
    # WARNING: owner 2026-11-30 (send_logs110): a big AVI's copy carries its header pieces after the start and end; a copy with anything else after them is not a whole one.
    if len(data) > whole and _parse_pieces(data[whole:], int(size), _pieces_magic(path)) is None:
        log.warning("[SHARE RELAY] %s: the copy sent has a broken list of AVI header pieces; it is not kept", os.path.basename(str(path)))
        return False
    tmp = cache_path + ".tmp%d" % threading.get_ident()
    try:
        with open(tmp, "wb") as fh:
            fh.write(_META.pack(magic, int(size), int(mtime_ns), head_len, tail_len))
            fh.write(data[_META.size:])
        os.replace(tmp, cache_path)
    except OSError as _swallowed_error:
        _log_swallowed("install_kept_copy: writing the copy the server sent", _swallowed_error)
        return False
    with _lock:
        _keyframe_tables.pop(_key(path), None)
    _trim_cache()
    return True


def _read_exact(handle, offset, length, deadline=None):
    handle.seek(offset)
    parts = []
    got = 0
    while got < length:
        if deadline is not None and time.monotonic() > deadline:
            return None
        chunk = handle.read(min(BLOCK_BYTES, length - got))
        if not chunk:
            return None
        parts.append(chunk)
        got += len(chunk)
    return b"".join(parts)


def _read_partial(handle, offset, length, deadline=None):
    """The bytes read from offset up to length or the deadline, whichever comes first; what was read is kept, never thrown away."""
    handle.seek(offset)
    parts = []
    got = 0
    while got < length:
        if deadline is not None and time.monotonic() > deadline:
            break
        chunk = handle.read(min(BLOCK_BYTES, length - got))
        if not chunk:
            break
        parts.append(chunk)
        got += len(chunk)
    return b"".join(parts)


def _load_meta(cache_path):
    """(size, mtime_ns, head_len, tail_len) of a kept copy, or None."""
    try:
        with open(cache_path, "rb") as fh:
            raw = fh.read(_META.size)
        if len(raw) != _META.size:
            return None
        magic, size, mtime_ns, head_len, tail_len = _META.unpack(raw)
        if magic not in _MAGICS:
            return None
        return size, mtime_ns, head_len, tail_len
    except FileNotFoundError:
        # WARNING: the normal end: the file is not there (yet); it is treated as empty.
        return None
    except OSError as _swallowed_error:
        _log_swallowed("_load_meta: reading a kept index copy", _swallowed_error)
        return None


def _kept_after_head(cache_path):
    """True when the kept copy's start holds the bytes past the file's header and index (marked RIX2), so the player's first read at an open is answered from this PC's disk."""
    try:
        with open(cache_path, "rb") as fh:
            return fh.read(len(_MAGIC_AFTER_HEAD)) == _MAGIC_AFTER_HEAD
    except OSError:
        # WARNING: the normal end: no kept copy of this file (or it was just replaced): the head is read from the server as before.
        return False


def has_whole_copy(path):
    """True when this PC's kept copy of the file is current and whole: its header and index, the KEPT_AFTER_HEAD_BYTES past them (RIX2) and its end, so an open reads nothing from the server before its place."""
    cache_path = _cache_file(path)
    return bool(cache_path) and has_index(path) and _kept_after_head(cache_path)


def copies_held():
    """How many kept copies this PC holds now."""
    if not _cache_dir:
        return 0
    try:
        return sum(1 for name in os.listdir(_cache_dir) if name.endswith(".rix"))
    except OSError as _swallowed_error:
        _log_swallowed("copies_held: counting the kept copies", _swallowed_error)
        return 0


def clear_unfinished():
    """At start: deletes every copy left half written when the program or the PC last stopped (a part-way download or build); returns how many."""
    # WARNING: owner 2026-12-15: "some other kinda protection for when the program is shut down and turned on the next day. checking it on boot and clearing and starting the new cache and download indexes".
    if not _cache_dir:
        return 0
    removed = 0
    try:
        names = os.listdir(_cache_dir)
    except OSError as _swallowed_error:
        _log_swallowed("clear_unfinished: listing the kept copies folder", _swallowed_error)
        return 0
    for name in names:
        if ".tmp" not in name:
            continue
        try:
            os.remove(os.path.join(_cache_dir, name))
            removed += 1
        except OSError as _swallowed_error:
            _log_swallowed("clear_unfinished: deleting a half-written copy", _swallowed_error)
    return removed


def keep_only(paths):
    """Deletes every kept copy on this PC but those of `paths` (the channels' window: the show on air, the shows after it, the next breaks' commercials, the next songs); returns how many were deleted. The HUB's facts of a file stay; its copy is made again when it comes back into a window."""
    # WARNING: owner 2026-12-15: "when the live show ends, just like the cache files from that channel, its dropped from the channel but it also gets deleted, the cache from the HUB does not, its reused later".
    if not _cache_dir:
        return 0
    keep = {os.path.basename(c) for c in (_cache_file(p) for p in paths) if c}
    removed = 0
    try:
        names = os.listdir(_cache_dir)
    except OSError as exc:
        log.warning("[SHARE RELAY] the kept copies folder could not be listed to drop the copies past the window: %s", exc)
        return 0
    for name in names:
        if not name.endswith(".rix") or name in keep:
            continue
        try:
            os.remove(os.path.join(_cache_dir, name))
            removed += 1
        except OSError as _swallowed_error:
            _log_swallowed("keep_only: deleting a kept copy that left the window", _swallowed_error)
    return removed


def _add_after_head(path, cache_path, meta, read_at):
    """Adds KEPT_AFTER_HEAD_BYTES past the kept start to a copy made before they were kept (RIX1), with one read of those bytes; the start, end and AVI header pieces already kept stay as they are. Returns the new meta, or None when the read or the write failed (the copy stays as it was)."""
    size, mtime_ns, head_len, tail_len = meta
    extra = max(0, min(KEPT_AFTER_HEAD_BYTES, size - tail_len - head_len))
    try:
        with open(cache_path, "rb") as fh:
            fh.seek(_META.size)
            head = fh.read(head_len)
            rest = fh.read()
    except OSError as _kept_err:
        log.warning("[SHARE RELAY] %s: the kept copy could not be read to add the start of the video to it: %s", os.path.basename(str(path)), _kept_err)
        return None
    if len(head) != head_len or len(rest) < tail_len:
        return None
    more = read_at(head_len, extra) if extra else b""
    if more is None:
        return None
    tmp = cache_path + ".tmp%d" % threading.get_ident()
    try:
        with open(tmp, "wb") as fh:
            fh.write(_META.pack(_MAGIC_AFTER_HEAD, size, mtime_ns, head_len + extra, tail_len))
            fh.write(head)
            fh.write(more)
            fh.write(rest)
        os.replace(tmp, cache_path)
    except OSError as _write_err:
        log.warning("[SHARE RELAY] %s: the start of the video could not be added to the kept copy: %s", os.path.basename(str(path)), _write_err)
        return None
    with _lock:
        _keyframe_tables.pop(_key(path), None)
    log.info("[KEPT START] %s: %d KB past the header kept on this PC, so an open reads nothing from the server before its place",
             os.path.basename(str(path)), extra // 1024)
    return (size, mtime_ns, head_len + extra, tail_len)


_PIECES_MAGIC = b"RIXP"
# WARNING: owner logs 2026-12-01 (send_logs9): an MP4's piece list made by 2.4.8's first rule (every text sample, so Die Hard 3's subtitles crowded out its chapter titles) carries RIXP; the chapter-track list carries this mark, and a list without it is made again.
_PIECES_MAGIC_MP4 = b"RIXM"
_PIECES_COUNT = struct.Struct("<I")
_PIECE_ENTRY = struct.Struct("<qq")


def _wants_pieces(path, size):
    """True for an AVI, MP4, M4V or MOV bigger than its kept start and end: the pieces VLC reads from through the file at the open are kept too (an AVI's header pieces, an MP4's chapter and caption samples)."""
    # WARNING: owner 2026-11-30, send_logs110 (an AVI's header pieces) and send_logs8 (an MP4's chapter and caption samples).
    return ntpath.splitext(str(path or ""))[1].lower() in (".avi",) + MP4_PIECE_EXTENSIONS and int(size or 0) > HEAD_CACHE_BYTES + TAIL_CACHE_BYTES


def _parse_pieces(blob, size, magic=_PIECES_MAGIC):
    """[(offset, length, position in blob of its bytes)] from a piece list (magic, count, entries, then the bytes), or None when blob is not a whole one."""
    if len(blob) < len(magic) + _PIECES_COUNT.size or blob[:len(magic)] != magic:
        return None
    (count,) = _PIECES_COUNT.unpack_from(blob, len(_PIECES_MAGIC))
    pos = len(_PIECES_MAGIC) + _PIECES_COUNT.size
    if len(blob) < pos + count * _PIECE_ENTRY.size:
        return None
    entries = [_PIECE_ENTRY.unpack_from(blob, pos + i * _PIECE_ENTRY.size) for i in range(count)]
    data_pos = pos + count * _PIECE_ENTRY.size
    out = []
    last_end = -1
    for offset, length in entries:
        if length <= 0 or offset < 0 or offset + length > size or offset < last_end:
            return None
        out.append((offset, length, data_pos))
        data_pos += length
        last_end = offset + length
    if data_pos != len(blob):
        return None
    return out


def _pieces_magic(path):
    """The mark a piece list of this file starts with: RIXM for an MP4, M4V or MOV, RIXP for an AVI."""
    return _PIECES_MAGIC_MP4 if ntpath.splitext(str(path or ""))[1].lower() in MP4_PIECE_EXTENSIONS else _PIECES_MAGIC


def _load_pieces(cache_path, meta, path=None):
    """[(offset, length, file position)] of the header pieces in a kept copy, [] when it was checked and has none, None when the copy has no piece list (or a broken one, or an MP4 list made by the first rule)."""
    size, _mtime, head_len, tail_len = meta
    start = _META.size + head_len + tail_len
    try:
        with open(cache_path, "rb") as fh:
            fh.seek(start)
            blob = fh.read()
    except OSError as _pieces_err:
        log.warning("[SHARE RELAY] the AVI header pieces of the kept copy %s could not be read: %s", os.path.basename(str(cache_path)), _pieces_err)
        return None
    if not blob:
        return None
    magic = _pieces_magic(path)
    if magic == _PIECES_MAGIC_MP4 and blob[:len(_PIECES_MAGIC)] == _PIECES_MAGIC:
        return None
    parsed = _parse_pieces(blob, size, magic)
    if parsed is None:
        log.warning("[SHARE RELAY] the kept copy %s has a broken list of AVI header pieces; it is made again", os.path.basename(str(cache_path)))
        return None
    return [(offset, length, start + pos) for offset, length, pos in parsed]


def _avi_piece_spans(head, size, read_at):
    """(spans, note): the stretches of a big AVI that VLC reads at the open, other than its start and end: the start of each top-level RIFF part, and each index piece its main index (indx) points to; note says what could not be read, or None."""
    spans = []
    note = None
    pos = 0
    for _part in range(4096):
        if pos + 12 > size:
            break
        hdr = head[pos:pos + 12] if pos + 12 <= len(head) else read_at(pos, 12)
        if hdr is None or len(hdr) < 12:
            note = "the RIFF part at byte %d could not be read" % pos
            break
        if hdr[:4] != b"RIFF":
            break
        part_len = struct.unpack_from("<I", hdr, 4)[0]
        if pos > 0:
            spans.append((pos, AVI_PIECE_BYTES))
        nxt = pos + 8 + part_len + (part_len & 1)
        if part_len == 0 or nxt <= pos:
            break
        pos = nxt
    at = head.find(b"indx")
    while at >= 0:
        if at + 32 <= len(head):
            chunk_len = struct.unpack_from("<I", head, at + 4)[0]
            longs, _sub, kind, in_use = struct.unpack_from("<HBBI", head, at + 8)
            # WARNING: only an index of indexes (kind 0, four longs an entry) points at index pieces; a frame index here has nothing to follow.
            if kind == 0 and longs == 4:
                room = max(0, min(int(in_use), (chunk_len - 24) // 16))
                for i in range(room):
                    entry_at = at + 32 + i * 16
                    if entry_at + 16 > len(head):
                        break
                    piece_at, piece_len, _dur = struct.unpack_from("<QII", head, entry_at)
                    if 0 < piece_at < size:
                        spans.append((int(piece_at), max(int(piece_len) + 8, AVI_PIECE_BYTES)))
        at = head.find(b"indx", at + 4)
    return spans, note


def _mp4_text_piece_spans(head, size, tail=b""):
    """(spans, note): where the samples of an MP4's chapter track lie, each MP4_TEXT_PIECE_BYTES long; VLC reads every chapter title at the open, from through the file."""
    try:
        view = _View(head, tail, size)
        off, moov = 0, None
        while off < size and moov is None:
            raw = view.get(off, 16)
            if raw is None or len(raw) < 8:
                break
            box_size, kind = struct.unpack_from(">I4s", raw, 0)
            header = 8
            if box_size == 1 and len(raw) >= 16:
                box_size, header = struct.unpack_from(">Q", raw, 8)[0], 16
            elif box_size == 0:
                box_size = size - off
            if box_size < header:
                break
            if kind == b"moov":
                moov = view.get(off + header, box_size - header)
                break
            off += box_size
        if moov is None:
            return [], "its index is not in the kept start or end"
        # WARNING: owner logs 2026-12-01 (send_logs9): Die Hard 3 also has a subtitle track of 2,760 lines, which VLC reads as it plays, never at the open; only the chapter track (the one another track names in its tref/chap box) is kept, or, in a file that names none, a text track of no more than MP4_CHAPTER_SAMPLES_MAX samples.
        traks = [moov[start:end] for kind, start, end in _mp4_boxes(moov) if kind == b"trak"]
        chapter_ids = set()
        for trak in traks:
            for kind, start, end in _mp4_boxes(trak):
                if kind == b"tref":
                    for rkind, rs, re_ in _mp4_boxes(trak[start:end]):
                        if rkind == b"chap":
                            body = trak[start:end][rs:re_]
                            chapter_ids.update(struct.unpack_from(">%dI" % (len(body) // 4), body, 0))
        spans = []
        for trak in traks:
            samples = _mp4_text_track_samples(trak)
            if not samples:
                continue
            if chapter_ids:
                if _mp4_track_id(trak) in chapter_ids:
                    spans += samples
            elif len(samples) <= MP4_CHAPTER_SAMPLES_MAX:
                spans += samples
        return [(offset, max(length, MP4_TEXT_PIECE_BYTES)) for offset, length in spans], None
    except (struct.error, IndexError, ValueError) as exc:
        return [], "its text tracks could not be read (%s)" % exc


def _mp4_track_id(trak):
    """The track number in a trak box's tkhd, or None."""
    tkhd = next((trak[s:e] for k, s, e in _mp4_boxes(trak) if k == b"tkhd"), None)
    if tkhd is None or len(tkhd) < 24:
        return None
    return struct.unpack_from(">I", tkhd, 20 if tkhd[0] == 1 else 12)[0]


def _mp4_text_track_samples(trak):
    """[(byte offset, length)] of every sample of a text, subtitle or chapter track; [] for any other track."""
    mdia = next((trak[s:e] for k, s, e in _mp4_boxes(trak) if k == b"mdia"), None)
    if mdia is None:
        return []
    handler, stbl = b"", None
    for kind, s, e in _mp4_boxes(mdia):
        if kind == b"hdlr":
            handler = bytes(mdia[s + 8:s + 12])
        elif kind == b"minf":
            minf = mdia[s:e]
            stbl = next((minf[a:b] for k, a, b in _mp4_boxes(minf) if k == b"stbl"), None)
    if handler not in (b"text", b"sbtl", b"subt") or stbl is None:
        return []
    boxes = {k: stbl[s:e] for k, s, e in _mp4_boxes(stbl)}
    stsc, stsz = boxes[b"stsc"], boxes[b"stsz"]
    chunk_box, wide = (boxes[b"stco"], False) if b"stco" in boxes else (boxes[b"co64"], True)
    n_stsc = struct.unpack_from(">I", stsc, 4)[0]
    firsts = [struct.unpack_from(">III", stsc, 8 + 12 * i) for i in range(n_stsc)]
    fixed, count = struct.unpack_from(">II", stsz, 4)
    sizes = [fixed] * count if fixed else list(struct.unpack_from(">%dI" % count, stsz, 12))
    n_chunks = struct.unpack_from(">I", chunk_box, 4)[0]
    offsets = list(struct.unpack_from(">%d%s" % (n_chunks, "Q" if wide else "I"), chunk_box, 8))
    out, sample = [], 0
    for ci in range(n_chunks):
        per_chunk = 0
        for i, (first, n, _desc) in enumerate(firsts):
            if first - 1 <= ci and (i + 1 == len(firsts) or firsts[i + 1][0] - 1 > ci):
                per_chunk = n
                break
        at = offsets[ci]
        for _ in range(per_chunk):
            if sample >= count:
                break
            out.append((at, sizes[sample]))
            at += sizes[sample]
            sample += 1
    return out


def _avi_pieces_blob(path, head, size, head_len, tail_len, read_at, tail=b""):
    """The piece list kept after the start and end of a big AVI's or MP4's copy; an empty list when the file has no such pieces."""
    # WARNING: owner 2026-11-30, send_logs110: VLC read 13 places of a 1.2 GB AVI over HTTP before its first picture, 28 s; send_logs8: an MP4's 42 chapter titles, read from through the file at its open, kept it from opening over Wi-Fi
    name = os.path.basename(str(path))
    kind = "MP4" if ntpath.splitext(str(path or ""))[1].lower() in MP4_PIECE_EXTENSIONS else "AVI"
    if ntpath.splitext(str(path or ""))[1].lower() in MP4_PIECE_EXTENSIONS:
        spans, note = _mp4_text_piece_spans(head, size, tail)
        if not spans and not note:
            return _PIECES_MAGIC_MP4 + _PIECES_COUNT.pack(0)
    else:
        spans, note = _avi_piece_spans(head, size, read_at)
    tail_start = size - tail_len
    merged = []
    for offset, length in sorted(spans):
        end = min(size, offset + length)
        offset = max(offset, head_len)
        end = min(end, tail_start) if offset < tail_start else offset
        if end <= offset:
            continue
        if merged and offset <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([offset, end])
    kept, total, missing, cut = [], 0, 0, 0
    for offset, end in merged:
        if total + (end - offset) > AVI_PIECES_MAX_BYTES:
            cut += 1
            continue
        data = read_at(offset, end - offset)
        if data is None or len(data) != end - offset:
            missing += 1
            continue
        kept.append((offset, data))
        total += len(data)
    if note:
        log.warning("[SHARE RELAY] %s: %s; the header pieces found before it are kept and VLC reads the rest from the server", name, note)
    if missing:
        log.warning("[SHARE RELAY] %s: %d of %d header piece(s) of the %s could not be read; the rest are kept and VLC reads the missing ones from the server", name, missing, len(merged), kind)
    if cut:
        log.warning("[SHARE RELAY] %s: %d header piece(s) of the %s were left out, past the %d MB kept for one file (SHARE_RELAY_AVI_PIECES_MAX_BYTES)", name, cut, kind, AVI_PIECES_MAX_BYTES // 1048576)
    log.info("[SHARE RELAY] %s: kept %d header piece(s) from through the %s (%d KB), so VLC opens it from this PC", name, len(kept), kind, total // 1024)
    out = [_pieces_magic(path), _PIECES_COUNT.pack(len(kept))]
    out += [_PIECE_ENTRY.pack(offset, len(data)) for offset, data in kept]
    out += [data for _offset, data in kept]
    return b"".join(out)


def has_index(path, size=None, mtime_ns=None):
    """True when a current kept copy of this file's header and index exists on this PC (for a big AVI, with its header pieces from through the file)."""
    cache_path = _cache_file(path)
    meta = _load_meta(cache_path) if cache_path else None
    if meta is None:
        return False
    if size is not None and (meta[0] != size or (mtime_ns is not None and meta[1] != mtime_ns)):
        return False
    # WARNING: owner 2026-11-30 (send_logs110): a big AVI's copy made before its header pieces were kept is not a whole copy, so it is asked for (or made) again.
    if _wants_pieces(path, meta[0]) and _load_pieces(cache_path, meta, path) is None:
        return False
    return True


_index_reach_checked = {}


def ensure_index(path, source=None, max_seconds=INDEX_FILL_MAX_SECONDS):
    """Keeps a copy of the file's first and last megabytes on this PC's disk when none is current; returns the meta (size, mtime_ns, head_len, tail_len) or None. Runs off the screen thread: the channel warm calls it, and a file's first request calls it when the warm has not."""
    cache_path = _cache_file(path)
    if not cache_path:
        return None
    src = source or _source_for(path)
    with src.fill_lock:
        handle = None
        ok = False
        try:
            handle = src.acquire()
            size, mtime_ns = src.size, src.mtime_ns
            meta = _load_meta(cache_path)
            # WARNING: owner 2026-12-19 ("how about we fucking stream them ... we get the index info"): a song's kept copy is its header and tags (SONG_KEPT_HEAD_BYTES) and its end tags (SONG_KEPT_TAIL_BYTES), never the song; the song itself streams. A copy kept whole before is made again that small.
            song = str(path).lower().endswith(AUDIO_EXTENSIONS)
            head_len = min(SONG_KEPT_HEAD_BYTES if song else HEAD_CACHE_BYTES, size)
            tail_len = min(SONG_KEPT_TAIL_BYTES if song else TAIL_CACHE_BYTES, max(0, size - head_len))
            if song and meta is not None and (meta[2] > head_len or meta[3] > tail_len):
                meta = None
            if meta is not None and meta[0] == size and meta[1] == mtime_ns:
                # WARNING: the kept copy is measured only when its MP4 index could not be read from it; a file whose table is held costs nothing here, as before.
                _measured = _index_reach_checked.get(_key(path)) == (size, mtime_ns)
                kept = (_read_kept(path) if not _measured and ntpath.splitext(str(path))[1].lower() in (".mp4", ".m4v", ".mov")
                        and keyframe_table(path) is None else None)
                reach = _mp4_index_reach(kept[0], size, path, lambda o, n: _read_exact(handle, o, n, time.monotonic() + max_seconds)) if kept is not None else None
                _index_reach_checked[_key(path)] = (size, mtime_ns)
                if len(_index_reach_checked) > INDEX_REACH_FILES:
                    _index_reach_checked.clear()
                if reach is None or (reach[0] <= meta[2] and reach[1] <= meta[3]):
                    if _wants_pieces(path, size) and _load_pieces(cache_path, meta, path) is None:
                        _add_avi_pieces(path, cache_path, meta, lambda o, n: _read_exact(handle, o, n, time.monotonic() + max_seconds))
                    # WARNING: owner 2026-12-11 ("do the first one"): a copy kept before its start held the bytes past the header gets them now, at the warm, so its next open reads nothing from the server before its place.
                    if not _kept_after_head(cache_path):
                        meta = _add_after_head(path, cache_path, meta, lambda o, n: _read_exact(handle, o, n, time.monotonic() + max_seconds)) or meta
                    try:
                        os.utime(cache_path, None)
                    except OSError as _swallowed_error:
                        _log_swallowed("ensure_index: marking a kept index copy as used", _swallowed_error)
                    ok = True
                    return meta
                # WARNING: owner log 2026-11-24: a long movie's MP4 index was bigger than the kept start, so no time could be found in it and its channel never had its airing part read ahead; the kept copy is made again with the whole index.
                head_len, tail_len = max(head_len, reach[0]), max(tail_len, reach[1])
                log.info("[SHARE RELAY] the index of %s is bigger than the part kept on this PC; keeping %d KB from the start and %d KB from the end",
                         os.path.basename(str(path)), head_len // 1024, tail_len // 1024)
            deadline = time.monotonic() + max_seconds
            head = _read_exact(handle, 0, head_len, deadline) if head_len else b""
            reach = None
            if head is not None and meta is None:
                reach = _mp4_index_reach(_View(head, b"", size), size, path, lambda o, n: _read_exact(handle, o, n, deadline))
                if reach is not None and reach[0] > head_len:
                    more = _read_exact(handle, head_len, reach[0] - head_len, deadline)
                    head = None if more is None else head + more
                    head_len = reach[0]
            # WARNING: owner 2026-12-11 ("do the first one"): the start kept holds KEPT_AFTER_HEAD_BYTES past the header and index too, the player's first read at every open.
            _past = 0 if song else max(0, min(KEPT_AFTER_HEAD_BYTES, size - head_len))
            if head is not None and _past:
                more = _read_exact(handle, head_len, _past, deadline)
                head = None if more is None else head + more
                head_len += _past
            tail_len = min(tail_len, max(0, size - head_len))
            tail = _read_exact(handle, size - tail_len, tail_len, deadline) if tail_len else b""
            if head is not None and tail is not None and reach is not None and tail_len:
                if reach[1] > tail_len:
                    extra = min(reach[1], size - head_len) - tail_len
                    more = _read_exact(handle, size - tail_len - extra, extra, deadline) if extra > 0 else b""
                    tail = None if more is None else more + tail
                    tail_len += max(0, extra)
            if head is None or tail is None:
                ok = True
                return None
            pieces = b""
            if _wants_pieces(path, size):
                pieces = _avi_pieces_blob(path, head, size, head_len, tail_len, lambda o, n: _read_exact(handle, o, n, time.monotonic() + max_seconds), tail)
            tmp = cache_path + ".tmp%d" % threading.get_ident()
            with open(tmp, "wb") as fh:
                fh.write(_META.pack(_MAGIC_AFTER_HEAD, size, mtime_ns, head_len, tail_len))
                fh.write(head)
                fh.write(tail)
                fh.write(pieces)
            os.replace(tmp, cache_path)
            with _lock:
                # WARNING: a table made from the old kept copy (None when its index was cut off) is dropped, or the new copy would never be read for it.
                _keyframe_tables.pop(_key(path), None)
            _trim_cache()
            ok = True
            return (size, mtime_ns, head_len, tail_len)
        except OSError as exc:
            # WARNING: owner 2026-11-15: one missing file asked again every few seconds wrote this line 192 times; the same file is written once every 10 minutes.
            _now = time.monotonic()
            _name = os.path.basename(str(path))
            if _now - _index_warned.get(_name, -1e9) >= INDEX_WARN_REPEAT_SECONDS:
                if len(_index_warned) > INDEX_WARN_FILES:
                    _index_warned.clear()
                _index_warned[_name] = _now
                log.warning("[SHARE RELAY] could not keep the index of %s: %s", _name, exc)
            return None
        finally:
            if handle is not None:
                src.release(handle, ok=ok)


def _add_avi_pieces(path, cache_path, meta, read_at):
    """Adds the header pieces to a big AVI's kept copy made before they were kept; the start and end already kept stay as they are."""
    size, _mtime, head_len, tail_len = meta
    try:
        with open(cache_path, "rb") as fh:
            kept = fh.read(_META.size + head_len + tail_len)
    except OSError as _kept_err:
        log.warning("[SHARE RELAY] %s: the kept copy could not be read to add the AVI header pieces: %s", os.path.basename(str(path)), _kept_err)
        return False
    if len(kept) != _META.size + head_len + tail_len:
        log.warning("[SHARE RELAY] %s: the kept copy is shorter than its header says; the AVI header pieces are not added", os.path.basename(str(path)))
        return False
    pieces = _avi_pieces_blob(path, kept[_META.size:_META.size + head_len], size, head_len, tail_len, read_at, kept[_META.size + head_len:])
    tmp = cache_path + ".tmp%d" % threading.get_ident()
    try:
        with open(tmp, "wb") as fh:
            fh.write(kept)
            fh.write(pieces)
        os.replace(tmp, cache_path)
    except OSError as _write_err:
        log.warning("[SHARE RELAY] %s: the AVI header pieces could not be added to the kept copy: %s", os.path.basename(str(path)), _write_err)
        return False
    return True


def _trim_cache():
    """Removes the least recently used kept copies until the folder is under the cap."""
    try:
        if not _cache_dir:
            return
        entries = []
        total = 0
        for name in os.listdir(_cache_dir):
            full = os.path.join(_cache_dir, name)
            try:
                st = os.stat(full)
            except FileNotFoundError:
                # WARNING: live test 2026-12-19: a copy being written (.tmp) was finished and renamed between the folder listing and this look; the normal end of a write, not a failure.
                continue
            except OSError as _swallowed_error:
                _log_swallowed("_trim_cache: reading a kept copy's size", _swallowed_error)
                continue
            if ".tmp" in name:
                if time.time() - st.st_mtime > STALE_TEMP_SECONDS:
                    try:
                        os.remove(full)
                    except OSError as _swallowed_error:
                        _log_swallowed("_trim_cache: removing an unfinished copy", _swallowed_error)
                continue
            entries.append((st.st_mtime, st.st_size, full))
            total += st.st_size
        entries.sort()
        # WARNING: owner 2026-11-27: a copy used within CACHE_KEEP_USED_SECONDS (the 8 days of the schedule) is never removed; only copies of videos nothing aired lately go when the folder is over the cap.
        entries = [e for e in entries if time.time() - e[0] > CACHE_KEEP_USED_SECONDS]
        while total > CACHE_CAP_BYTES and entries:
            _mtime, size, full = entries.pop(0)
            try:
                os.remove(full)
                total -= size
            except OSError as _swallowed_error:
                _log_swallowed("_trim_cache: removing an old kept copy", _swallowed_error)
    except OSError as exc:
        log.warning("[SHARE RELAY] trimming the index folder failed: %s", exc)


# ============================================================================
# SECTION: Where a time is in a file (key frames from the kept head and tail)
# ============================================================================

class _View:
    """The kept first and last megabytes of a file as one addressable thing: get(offset, length) answers only when the whole range is in one of them."""

    def __init__(self, head, tail, size):
        self.head, self.tail, self.size = head, tail, size
        self.tail_start = size - len(tail)

    def get(self, offset, length):
        if length < 0 or offset < 0:
            return None
        if offset + length <= len(self.head):
            return self.head[offset:offset + length]
        if self.tail and offset >= self.tail_start and offset + length <= self.size:
            return self.tail[offset - self.tail_start:offset - self.tail_start + length]
        return None


def _ebml_vint(buf, pos, keep_marker):
    """(value, length) of the EBML number at pos, or None; the all-ones size ('unknown') comes back as -1."""
    if pos >= len(buf):
        return None
    first = buf[pos]
    length, mask = 1, 0x80
    while length <= 8 and not (first & mask):
        mask >>= 1
        length += 1
    if length > 8 or pos + length > len(buf):
        return None
    value = first if keep_marker else first & (mask - 1)
    all_ones = (first & (mask - 1)) == (mask - 1)
    for i in range(1, length):
        value = (value << 8) | buf[pos + i]
        all_ones = all_ones and buf[pos + i] == 0xFF
    if not keep_marker and all_ones:
        return -1, length
    return value, length


def _ebml_children(buf):
    """(id, payload_start, payload_end) of each element in buf, stopping at the first one that does not fit."""
    pos = 0
    while pos < len(buf):
        ident = _ebml_vint(buf, pos, True)
        if ident is None:
            return
        size = _ebml_vint(buf, pos + ident[1], False)
        if size is None:
            return
        start = pos + ident[1] + size[1]
        end = len(buf) if size[0] < 0 else start + size[0]
        yield ident[0], start, min(end, len(buf)), end > len(buf)
        pos = end


def _ebml_uint(buf, start, end):
    return int.from_bytes(bytes(buf[start:end]), "big") if end > start else 0


def _mkv_keyframes(view):
    """[(seconds, byte offset of the cluster)] from the Cues of a Matroska or WebM file, or None."""
    top = view.get(0, min(len(view.head), MKV_HEAD_SCAN_BYTES))
    if not top:
        return None
    seg = None
    for ident, start, end, _cut in _ebml_children(top):
        if ident == 0x18538067:
            seg = start
            break
    if seg is None:
        return None
    scale = 1000000
    cues_at = None
    body = top[seg:]
    for ident, start, end, _cut in _ebml_children(body):
        if ident == 0x1F43B675:
            break
        if ident == 0x1549A966:
            for cid, cs, ce, _c in _ebml_children(body[start:end]):
                if cid == 0x2AD7B1:
                    scale = _ebml_uint(body[start:end], cs, ce) or scale
        elif ident == 0x114D9B74:
            for sid, ss, se, _c in _ebml_children(body[start:end]):
                if sid == 0x4DBB:
                    entry = body[start:end][ss:se]
                    sid_bytes, sid_pos = None, None
                    for eid, es, ee, _c2 in _ebml_children(entry):
                        if eid == 0x53AB:
                            sid_bytes = bytes(entry[es:ee])
                        elif eid == 0x53AC:
                            sid_pos = _ebml_uint(entry, es, ee)
                    if sid_bytes == b"\x1c\x53\xbb\x6b" and sid_pos is not None:
                        cues_at = sid_pos
        elif ident == 0x1C53BB6B:
            return _mkv_cue_points(body[start:end], seg, scale)
    if cues_at is None:
        return None
    head_bytes = view.get(seg + cues_at, 12)
    if not head_bytes:
        return None
    ident = _ebml_vint(head_bytes, 0, True)
    size = _ebml_vint(head_bytes, ident[1], False) if ident else None
    if not ident or ident[0] != 0x1C53BB6B or not size or size[0] < 0 or size[0] > MKV_CUES_MAX_BYTES:
        return None
    payload = view.get(seg + cues_at + ident[1] + size[1], size[0])
    return _mkv_cue_points(payload, seg, scale) if payload else None


def _mkv_cue_points(buf, seg_start, scale):
    out = []
    for ident, start, end, _cut in _ebml_children(buf):
        if ident != 0xBB:
            continue
        point = buf[start:end]
        t = None
        pos = None
        for cid, cs, ce, _c in _ebml_children(point):
            if cid == 0xB3:
                t = _ebml_uint(point, cs, ce)
            elif cid == 0xB7 and pos is None:
                for tid, ts, te, _c2 in _ebml_children(point[cs:ce]):
                    if tid == 0xF1:
                        pos = _ebml_uint(point[cs:ce], ts, te)
        if t is not None and pos is not None:
            out.append((t * scale / 1e9, seg_start + pos))
    out.sort()
    return out or None


def _mp4_boxes(buf):
    """(type, payload_start, payload_end) of each box in buf."""
    pos = 0
    while pos + 8 <= len(buf):
        size, kind = struct.unpack_from(">I4s", buf, pos)
        header = 8
        if size == 1 and pos + 16 <= len(buf):
            size = struct.unpack_from(">Q", buf, pos + 8)[0]
            header = 16
        elif size == 0:
            size = len(buf) - pos
        if size < header:
            return
        yield kind, pos + header, min(pos + size, len(buf))
        pos += size


def _mp4_index_reach(view, size, path, read_at=None):
    """(bytes needed from the start, bytes needed from the end) to hold an MP4's whole index (moov box) on this PC, worked out from the top-level box headers: from the view where it holds them, else read_at(offset, length) reads the 16 header bytes from the file. None for a file that is not MP4 or MOV, an index bigger than MP4_INDEX_MAX_BYTES, or one whose place cannot be told."""
    if ntpath.splitext(str(path))[1].lower() not in (".mp4", ".m4v", ".mov"):
        return None
    off = 0
    while off < size:
        want = 16 if off + 16 <= size else 8
        raw = view.get(off, want)
        if raw is None and read_at is not None:
            raw = read_at(off, want)
        if raw is None or len(raw) < 8:
            return None
        box, kind = struct.unpack_from(">I4s", raw, 0)
        if box == 1 and len(raw) >= 16:
            box = struct.unpack_from(">Q", raw, 8)[0]
        elif box == 0:
            box = size - off
        if box < 8:
            return None
        if kind == b"moov":
            if box > MP4_INDEX_MAX_BYTES:
                return None
            if off < len(view.head):
                return (off + box, 0)
            return (0, size - off)
        off += box
    return None


def _mp4_keyframes(view):
    """[(seconds, byte offset)] of the video sync samples from the moov box of an MP4 or MOV, or None."""
    off = 0
    moov = None
    while off < view.size and moov is None:
        raw = view.get(off, 16)
        if raw is None or len(raw) < 8:
            break
        size, kind = struct.unpack_from(">I4s", raw, 0)
        header = 8
        if size == 1 and len(raw) >= 16:
            size = struct.unpack_from(">Q", raw, 8)[0]
            header = 16
        elif size == 0:
            size = view.size - off
        if size < header:
            return None
        if kind == b"moov":
            if size > MP4_INDEX_MAX_BYTES:
                return None
            moov = view.get(off + header, size - header)
            break
        off += size
    if not moov:
        return None
    for kind, start, end in _mp4_boxes(moov):
        if kind != b"trak":
            continue
        table = _mp4_track_keyframes(moov[start:end])
        if table:
            return table
    return None


def _mp4_track_keyframes(trak):
    mdia = next((trak[s:e] for k, s, e in _mp4_boxes(trak) if k == b"mdia"), None)
    if mdia is None:
        return None
    timescale, handler, stbl = 0, b"", None
    for kind, s, e in _mp4_boxes(mdia):
        if kind == b"hdlr":
            handler = bytes(mdia[s + 8:s + 12])
        elif kind == b"mdhd":
            version = mdia[s]
            timescale = struct.unpack_from(">I", mdia, s + (20 if version == 1 else 12))[0]
        elif kind == b"minf":
            minf = mdia[s:e]
            stbl = next((minf[a:b] for k, a, b in _mp4_boxes(minf) if k == b"stbl"), None)
    if handler != b"vide" or not timescale or stbl is None:
        return None
    boxes = {k: stbl[s:e] for k, s, e in _mp4_boxes(stbl)}
    try:
        stts, stsc, stsz = boxes[b"stts"], boxes[b"stsc"], boxes[b"stsz"]
        chunk_box = boxes.get(b"stco")
        wide = False
        if chunk_box is None:
            chunk_box, wide = boxes[b"co64"], True
        n_stts = struct.unpack_from(">I", stts, 4)[0]
        runs = [struct.unpack_from(">II", stts, 8 + 8 * i) for i in range(n_stts)]
        n_stsc = struct.unpack_from(">I", stsc, 4)[0]
        firsts = [struct.unpack_from(">III", stsc, 8 + 12 * i) for i in range(n_stsc)]
        fixed, count = struct.unpack_from(">II", stsz, 4)
        sizes = [fixed] * count if fixed else list(struct.unpack_from(">%dI" % count, stsz, 12))
        n_chunks = struct.unpack_from(">I", chunk_box, 4)[0]
        offsets = list(struct.unpack_from(">%d%s" % (n_chunks, "Q" if wide else "I"), chunk_box, 8))
        if b"stss" in boxes:
            n_sync = struct.unpack_from(">I", boxes[b"stss"], 4)[0]
            sync = [v - 1 for v in struct.unpack_from(">%dI" % n_sync, boxes[b"stss"], 8)]
        else:
            sync = list(range(count))
    except (KeyError, struct.error):
        # WARNING: the normal end: the file has no such table.
        return None
    want = set(sync)
    sample_offset = {}
    sample = 0
    # WARNING: owner logs 2026-12-02 (send_logs16, Tremors 4 on ch06): the samples-per-chunk table was walked from its start for every chunk; a file with one entry per chunk took that many squared steps, the channel's load was stuck for 20 s and the player was replaced. The walk moves on through the table once.
    run = -1
    per = 0
    for ci in range(n_chunks):
        while run + 1 < len(firsts) and firsts[run + 1][0] - 1 <= ci:
            run += 1
            per = firsts[run][1]
        pos = offsets[ci]
        for _ in range(per):
            if sample >= count:
                break
            if sample in want:
                sample_offset[sample] = pos
            pos += sizes[sample]
            sample += 1
    out = []
    sync_sorted = sorted(sync)
    si = 0
    t_units, base = 0, 0
    for run_count, delta in runs:
        while si < len(sync_sorted) and sync_sorted[si] < base + run_count:
            idx = sync_sorted[si]
            if idx in sample_offset:
                out.append(((t_units + (idx - base) * delta) / timescale, sample_offset[idx]))
            si += 1
        t_units += run_count * delta
        base += run_count
    return out or None


def _mp4_track_chunk_table(trak):
    """[(seconds, byte offset)] of each chunk of a sound or subtitle track of an MP4 or MOV (every chunk is a place the player reads from), or None for a video track or one that cannot be read."""
    mdia = next((trak[s:e] for k, s, e in _mp4_boxes(trak) if k == b"mdia"), None)
    if mdia is None:
        return None
    timescale, handler, stbl = 0, b"", None
    for kind, s, e in _mp4_boxes(mdia):
        if kind == b"hdlr":
            handler = bytes(mdia[s + 8:s + 12])
        elif kind == b"mdhd":
            version = mdia[s]
            timescale = struct.unpack_from(">I", mdia, s + (20 if version == 1 else 12))[0]
        elif kind == b"minf":
            minf = mdia[s:e]
            stbl = next((minf[a:b] for k, a, b in _mp4_boxes(minf) if k == b"stbl"), None)
    if handler == b"vide" or not timescale or stbl is None:
        return None
    boxes = {k: stbl[s:e] for k, s, e in _mp4_boxes(stbl)}
    try:
        stts, stsc = boxes[b"stts"], boxes[b"stsc"]
        chunk_box = boxes.get(b"stco")
        wide = False
        if chunk_box is None:
            chunk_box, wide = boxes[b"co64"], True
        n_stts = struct.unpack_from(">I", stts, 4)[0]
        runs = [struct.unpack_from(">II", stts, 8 + 8 * i) for i in range(n_stts)]
        n_stsc = struct.unpack_from(">I", stsc, 4)[0]
        firsts = [struct.unpack_from(">III", stsc, 8 + 12 * i) for i in range(n_stsc)]
        n_chunks = struct.unpack_from(">I", chunk_box, 4)[0]
        offsets = struct.unpack_from(">%d%s" % (n_chunks, "Q" if wide else "I"), chunk_box, 8)
    except (KeyError, struct.error):
        # WARNING: the normal end: the file has no such table.
        return None
    out = []
    run_i, run_left, t_units = 0, (runs[0][0] if runs else 0), 0
    fi = 0
    for ci in range(n_chunks):
        while fi + 1 < len(firsts) and firsts[fi + 1][0] - 1 <= ci:
            fi += 1
        per = firsts[fi][1] if firsts else 0
        out.append((t_units / float(timescale), offsets[ci]))
        left = per
        while left > 0 and run_i < len(runs):
            step = min(left, run_left)
            t_units += step * runs[run_i][1]
            left -= step
            run_left -= step
            if run_left <= 0:
                run_i += 1
                run_left = runs[run_i][0] if run_i < len(runs) else 0
    return out or None


def _mp4_other_tables(view):
    """The chunk tables of the sound and subtitle tracks of an MP4 or MOV, from its moov box; [] when there are none or the box is not in the kept copy."""
    off = 0
    while off < view.size:
        raw = view.get(off, 16)
        if raw is None or len(raw) < 8:
            return []
        size, kind = struct.unpack_from(">I4s", raw, 0)
        header = 8
        if size == 1 and len(raw) >= 16:
            size = struct.unpack_from(">Q", raw, 8)[0]
            header = 16
        elif size == 0:
            size = view.size - off
        if size < header:
            return []
        if kind == b"moov":
            if size > MP4_INDEX_MAX_BYTES:
                return []
            moov = view.get(off + header, size - header)
            if not moov:
                return []
            return [t for t in (_mp4_track_chunk_table(moov[s:e]) for k, s, e in _mp4_boxes(moov) if k == b"trak") if t]
        off += size
    return []


_other_tables = collections.OrderedDict()


def other_track_tables(path):
    """The chunk tables of a file's other tracks (MP4 and MOV only), made once per file from the kept copy and kept; [] for any other kind."""
    if ntpath.splitext(str(path))[1].lower() not in (".mp4", ".m4v", ".mov"):
        return []
    key = _key(path)
    kept = _read_kept(path)
    if kept is None:
        return []
    view, size, mtime_ns = kept
    with _lock:
        held = _other_tables.get(key)
        if held is not None and held[0] == size and held[1] == mtime_ns:
            return held[2]
    try:
        tables = _mp4_other_tables(view)
    except (struct.error, IndexError, ValueError) as table_error:
        log.warning("[SHARE RELAY] %s: the chunk tables of its other tracks could not be read from the kept copy, so their bytes are not read ahead: %s: %s",
                    ntpath.basename(str(path)), type(table_error).__name__, table_error)
        tables = []
    with _lock:
        _other_tables[key] = (size, mtime_ns, tables)
        while len(_other_tables) > KEYFRAME_TABLES_KEPT:
            _other_tables.popitem(last=False)
    return tables


_keyframe_tables = collections.OrderedDict()


def _avi_keyframes(view):
    """[(seconds, byte offset)] of the video key frames of an AVI, from the stream header in the kept head and the idx1 index at the end of the file (the part of it in the kept tail is enough: frames are counted back from the stream's length), or None."""
    head = view.head
    if len(head) < 64 or head[:4] != b"RIFF" or head[8:12] != b"AVI ":
        return None
    movi = head.find(b"movi")
    if movi < 12 or head[movi - 8:movi - 4] != b"LIST":
        return None
    scale = rate = length = None
    stream = -1
    pos = 12
    hdrl_end = min(len(head), movi - 8)
    pos = head.find(b"strl")
    while pos != -1 and pos < hdrl_end and scale is None:
        stream += 1
        strh = head.find(b"strh", pos, hdrl_end)
        if strh == -1:
            break
        body = head[strh + 8:strh + 8 + 56]
        if len(body) >= 36 and body[:4] == b"vids":
            _scale, _rate, _start, _length = struct.unpack_from("<4I", body, 20)
            if _scale and _rate:
                scale, rate, length = float(_scale), float(_rate), _length
            break
        pos = head.find(b"strl", pos + 4)
    if scale is None or not length:
        return None
    wanted = (b"%02ddc" % stream, b"%02ddb" % stream)
    tail = view.tail
    if not tail or len(tail) < 64:
        return None
    pos = tail.rfind(b"idx1")
    raw = None
    if pos != -1 and pos + 8 <= len(tail):
        idx_size = struct.unpack_from("<I", tail, pos + 4)[0]
        if idx_size and idx_size % 16 == 0 and view.tail_start + pos + 8 + idx_size <= view.size:
            raw = tail[pos + 8:pos + 8 + idx_size]
    if raw is None:
        raw = tail[len(tail) % 16:]
    count = len(raw) // 16
    if count < 2:
        return None
    entries = struct.unpack("<" + "4sIII" * count, raw[:count * 16])
    ids, flags, offs = entries[0::4], entries[1::4], entries[2::4]
    video = [j for j, i in enumerate(ids) if i in wanted]
    if len(video) < 2:
        return None
    # WARNING: idx1 offsets are counted from the 'movi' word (nearly always) or from the start of the file; the first base whose chunk headers read back as the entries say is used, a wrong base points every key frame at the wrong bytes.
    base = movi
    for candidate in (movi, 0):
        seen = [view.get(candidate + offs[j], 4) for j in video[:6] + video[-6:]]
        seen = [(raw4, ids[j]) for raw4, j in zip(seen, video[:6] + video[-6:]) if raw4 is not None]
        if seen and all(a == b for a, b in seen):
            base = candidate
            break
    table = []
    total = int(length)
    for rank, j in enumerate(reversed(video)):
        frame = total - 1 - rank
        if frame < 0:
            break
        if flags[j] & 0x10:
            table.append((frame * scale / rate, base + offs[j]))
    table.reverse()
    return table or None


def _read_kept(path):
    """(view, size, mtime_ns) from the kept copy on this PC's disk, or None; never touches the share."""
    cache_path = _cache_file(path)
    meta = _load_meta(cache_path) if cache_path else None
    if meta is None:
        return None
    size, mtime_ns, head_len, tail_len = meta
    try:
        with open(cache_path, "rb") as fh:
            fh.seek(_META.size)
            head = fh.read(head_len)
            tail = fh.read(tail_len)
    except OSError as _swallowed_error:
        _log_swallowed("_read_kept: reading a kept index copy", _swallowed_error)
        return None
    return _View(head, tail, size), size, mtime_ns


def keyframe_table(path):
    """[(seconds, byte offset)] of a file's keyframes (cluster starts for Matroska), read from the kept head and tail without touching the share; None when the file's index is not in them or its kind is not understood. Made once per file and kept."""
    key = _key(path)
    meta = _load_meta(_cache_file(path) or "") if _cache_file(path) else None
    with _lock:
        held = _keyframe_tables.get(key)
        if held is not None and meta is not None and held[0] == meta[0] and held[1] == meta[1]:
            _keyframe_tables.move_to_end(key)
            return held[2]
    kept = _read_kept(path)
    if kept is None:
        return None
    view, size, mtime_ns = kept
    ext = ntpath.splitext(str(path))[1].lower()
    try:
        if ext in (".mkv", ".webm"):
            table = _mkv_keyframes(view)
        elif ext in (".mp4", ".m4v", ".mov"):
            table = _mp4_keyframes(view)
        elif ext == ".avi":
            table = _avi_keyframes(view)
        else:
            table = None
    except (struct.error, IndexError, ValueError) as table_error:
        log.warning("[SHARE RELAY] %s: its key frame table could not be read from the kept copy, so a tune into it gets no memory snapshot: %s: %s",
                    ntpath.basename(str(path)), type(table_error).__name__, table_error)
        table = None
    with _lock:
        _keyframe_tables[key] = (size, mtime_ns, table)
        while len(_keyframe_tables) > KEYFRAME_TABLES_KEPT:
            _keyframe_tables.popitem(last=False)
    return table


def prepare_keyframe_tables(paths):
    """Builds, off the channel change, the key frame table of every given file whose kept copy is on this PC (a table already made is only checked against its copy's record); returns how many were built now."""
    # WARNING: Wine test 2026-12-16: a channel change built the table of the file it tuned to (the kept index parsed, about 1 s on a slow PC) before VLC was called; the files on air and next on each channel are prepared here as their copies arrive, so a change finds its table made.
    built = 0
    for path in paths or ():
        cache_path = _cache_file(path)
        if not cache_path:
            continue
        meta = _load_meta(cache_path)
        if meta is None:
            continue
        with _lock:
            held = _keyframe_tables.get(_key(path))
        if held is not None and held[0] == meta[0] and held[1] == meta[1]:
            continue
        keyframe_table(path)
        built += 1
    return built


def locate(path, seconds):
    """The byte offset of the keyframe at or just before this time, or None."""
    table = keyframe_table(path)
    if not table:
        return None
    lo, hi = 0, len(table)
    while lo < hi:
        mid = (lo + hi) // 2
        if table[mid][0] <= seconds:
            lo = mid + 1
        else:
            hi = mid
    return table[max(0, lo - 1)][1]


# ============================================================================
# SECTION: Snapshots of a channel's airing position
# ============================================================================

_snapshot_notes = cache_manager.memo("snapshot notes")
def snapshot_note(path):
    """One line on how the last snapshot read of this file went, or ''."""
    return _snapshot_notes.get(_key(path), "")


_snapshots = collections.OrderedDict()


def _snapshot_bytes_total():
    return sum(len(s["data"]) + sum(len(d) for _o, d in s.get("more") or []) for s in _snapshots.values())


def snapshot(path, from_seconds, to_seconds, max_seconds=None):
    """Keeps in memory the bytes of the file from the keyframe at from_seconds to the keyframe after to_seconds (at most SNAPSHOT_FILE_BYTES), so a tune that opens inside that time is answered from memory. An earlier snapshot of the same file that still overlaps is extended, not read again. Returns the bytes read from the share (0 when nothing was needed or possible). Background thread only."""
    max_seconds = SNAPSHOT_READ_MAX_SECONDS if max_seconds is None else max_seconds
    table = keyframe_table(path)
    if not table or to_seconds <= from_seconds:
        return 0
    start = locate(path, max(0.0, from_seconds - SNAPSHOT_BACK_SECONDS))
    after = next((off for t, off in table if t > to_seconds), None)
    kept = _read_kept(path)
    if start is None or kept is None:
        return 0
    size, mtime_ns = kept[1], kept[2]
    end = after if after is not None else size
    end = min(end, start + SNAPSHOT_FILE_BYTES, size)
    if end <= start:
        return 0
    key = _key(path)
    with _lock:
        held = _snapshots.get(key)
        if held is not None and (held["size"] != size or held["mtime_ns"] != mtime_ns):
            _snapshots.pop(key, None)
            held = None
        prefix = b""
        read_from = start
        if held is not None and held["start"] <= start < held["start"] + len(held["data"]):
            keep_from = start - held["start"]
            prefix = held["data"][keep_from:]
            read_from = start + len(prefix)
    if read_from >= end:
        with _lock:
            if held is not None:
                held["at"] = time.monotonic()
                held["t0"], held["t1"] = from_seconds, max(held["t1"], to_seconds)
        return 0
    src = _source_for(path)
    handle = None
    ok = False
    began = time.monotonic()
    failure = ""
    try:
        handle = src.acquire()
        # WARNING: a read that runs out of time keeps what it got (the next pass carries on from there), so a slow share or a big file still ends up held after a few passes instead of failing the same way every time.
        fresh = _read_partial(handle, read_from, end - read_from, began + max_seconds)
        ok = True
    except OSError as exc:
        fresh = b""
        failure = "read error: %s" % exc
    finally:
        if handle is not None:
            src.release(handle, ok=ok)
    complete = read_from + len(fresh) >= end
    covered_end = start + len(prefix) + len(fresh)
    if not (prefix or fresh):
        _snapshot_notes[key] = "nothing came back in %.1fs%s" % (time.monotonic() - began, (" (" + failure + ")") if failure else "")
        return 0
    t1 = to_seconds if complete else max((t for t, off in table if off <= covered_end), default=from_seconds)
    _snapshot_notes[key] = "%s: %.1f MB in %.1fs, covers %.0fs to %.0fs of the %.0fs asked" % (
        "complete" if complete else "PARTIAL, carries on next pass", len(fresh) / 1048576.0, time.monotonic() - began, from_seconds, t1, to_seconds)
    more = _snapshot_other_tracks(path, src, start, covered_end, from_seconds, t1, size, began + max_seconds, held)
    with _lock:
        _snapshots[key] = {"start": start, "data": prefix + fresh, "size": size, "mtime_ns": mtime_ns,
                           "t0": from_seconds, "t1": t1, "at": time.monotonic(), "more": more}
        _snapshots.move_to_end(key)
        while len(_snapshots) > 1 and _snapshot_bytes_total() > SNAPSHOT_TOTAL_BYTES:
            _snapshots.popitem(last=False)
    return len(fresh)


def _snapshot_other_tracks(path, src, start, end, from_seconds, to_seconds, size, deadline, held):
    """[(start, data)] of the sound tracks' bytes for the same time when they lie away from the picture's bytes (an MP4 whose sound is stored far from its picture): without them the player reads two places of the share at every step and a start takes many seconds."""
    # WARNING: owner logs 2026-11-25 (send_logs64): Die Hard 5's sound sits hundreds of MB from its picture (the player read at byte 262,511,181 at 6.5 s and 1,402,030,314 at 60 s); 15 opens and 98 s went by before its picture showed.
    out = []
    for table in other_track_tables(path):
        lo = None
        for t, off in table:
            if t <= max(0.0, from_seconds - SNAPSHOT_BACK_SECONDS):
                lo = off
            else:
                break
        if lo is None:
            lo = table[0][1]
        hi = next((off for t, off in table if t > to_seconds), size)
        hi = min(hi, lo + SNAPSHOT_FILE_BYTES, size)
        if hi <= lo or (start - OTHER_TRACK_NEAR_BYTES <= lo <= end + OTHER_TRACK_NEAR_BYTES):
            continue
        kept_part = next(((s0, d) for s0, d in ((held or {}).get("more") or []) if s0 <= lo and s0 + len(d) >= hi), None)
        if kept_part is not None:
            out.append(kept_part)
            continue
        if time.monotonic() >= deadline:
            break
        handle = None
        ok = False
        try:
            handle = src.acquire()
            data = _read_partial(handle, lo, hi - lo, deadline)
            ok = True
        except OSError as exc:
            data = b""
            log.warning("[SHARE RELAY] could not keep the sound of %s for its snapshot: %s", os.path.basename(str(path)), exc)
        finally:
            if handle is not None:
                src.release(handle, ok=ok)
        if data:
            out.append((lo, data))
    return out


def known_size(path):
    """The size of the file as the kept copy on this PC recorded it, or None; never touches the share."""
    meta = _load_meta(_cache_file(path)) if _cache_file(path) else None
    return meta[0] if meta else None


def snapshot_span(path):
    """(from_seconds, to_seconds) a file's snapshot covers, or None."""
    with _lock:
        held = _snapshots.get(_key(path))
        if held is None or time.monotonic() - held["at"] > SNAPSHOT_MAX_AGE_SECONDS:
            return None
        return held["t0"], held["t1"]


def drop_snapshot(path):
    """Frees one file's snapshot when the file goes off the air; True when one was held."""
    # WARNING: owner 2026-11-26.
    with _lock:
        return _snapshots.pop(_key(path), None) is not None


def drop_aged_snapshots():
    """Frees every snapshot older than SNAPSHOT_MAX_AGE_SECONDS (no longer used for playing); returns how many went."""
    now = time.monotonic()
    with _lock:
        old = [k for k, held in _snapshots.items() if now - held["at"] > SNAPSHOT_MAX_AGE_SECONDS]
        for key in old:
            _snapshots.pop(key, None)
    return len(old)


def _snapshot_covering(path, offset, size, mtime_ns):
    """(start, data) of this file's snapshot when it holds the byte at offset, else None."""
    with _lock:
        held = _snapshots.get(_key(path))
        if held is None or held["size"] != size or (mtime_ns and held["mtime_ns"] != mtime_ns):
            return None
        if time.monotonic() - held["at"] > SNAPSHOT_MAX_AGE_SECONDS:
            _snapshots.pop(_key(path), None)
            return None
        if held["start"] <= offset < held["start"] + len(held["data"]):
            return held["start"], held["data"]
        for part_start, part_data in held.get("more") or []:
            if part_start <= offset < part_start + len(part_data):
                return part_start, part_data
    return None


# ============================================================================
# SECTION: The byte stream of one request
# ============================================================================


def _segments(start, end, size, head_len, tail_len, pieces=None):
    """Splits the inclusive range into (kind, offset, length): 'head', 'tail' and 'piece' (a big AVI's header piece, pieces as from _load_pieces) come from the kept copy, 'share' from the share."""
    tail_start = size - tail_len
    pieces = pieces or []
    pos = start
    while pos <= end:
        if pos < head_len:
            stop = min(end, head_len - 1)
            yield ("head", pos, stop - pos + 1)
        elif tail_len and pos >= tail_start:
            stop = end
            yield ("tail", pos, stop - pos + 1)
        else:
            stop = min(end, (tail_start - 1) if tail_len else end)
            if stop < pos:
                stop = end
            inside = next((p for p in pieces if p[0] <= pos < p[0] + p[1]), None)
            if inside is not None:
                stop = min(stop, inside[0] + inside[1] - 1)
                yield ("piece", pos, stop - pos + 1)
            else:
                after = next((p[0] for p in pieces if p[0] > pos), None)
                if after is not None:
                    stop = min(stop, after - 1)
                yield ("share", pos, stop - pos + 1)
        pos = stop + 1


def _note_share_read(path, offset, from_memory, lasted, waited):
    """One [SHARE TIMING] line for each stretch the player asked for that lies on the share, written when the request ends: how much was ready in memory (the commercial cache or the file's buffer) and how long in all the player waited for bytes still on their way; a WARNING when a wait came to SLOW_ANSWER_SECONDS or more."""
    # WARNING: owner 2026-11-27: "add in the recommended time each share read"
    line = "[SHARE TIMING] %s at byte %d: %d KB ready in memory over %.1fs, the player waited %d ms in all for bytes still on their way"
    args = (ntpath.basename(path), offset, from_memory // 1024, lasted, waited * 1000.0)
    if waited >= SLOW_ANSWER_SECONDS:
        log.warning(line, *args)
    else:
        log.info(line, *args)


# WARNING: the fallback values below must match SHARE_RELAY_VERIFY_PIECES_KEPT, SHARE_RELAY_VERIFY_PIECES_CHECKED and SHARE_RELAY_VERIFY_GAP_SECONDS in performance_governor.py; they are used only when that module fails to import.
VERIFY_PIECES_KEPT = int(getattr(_governor, "SHARE_RELAY_VERIFY_PIECES_KEPT", 64)) if _governor is not None else 64
VERIFY_PIECES_CHECKED = int(getattr(_governor, "SHARE_RELAY_VERIFY_PIECES_CHECKED", 8)) if _governor is not None else 8
VERIFY_GAP_SECONDS = float(getattr(_governor, "SHARE_RELAY_VERIFY_GAP_SECONDS", 60.0)) if _governor is not None else 60.0
_served = collections.deque(maxlen=VERIFY_PIECES_KEPT)
_verify_last = {}


def _note_served(path, offset, data, source):
    """Keeps a fingerprint of one piece the player was handed (its file, place, length, where it came from and its SHA-1), for verify_recent."""
    try:
        _served.append((str(path), int(offset), len(data), source, hashlib.sha1(data).digest()))
    except Exception as exc:
        _log_swallowed("_note_served: keeping a fingerprint of what the player was handed", exc)


def verify_recent(why):
    """On its own thread, after any tune hold: reads again from the share the last VERIFY_PIECES_CHECKED pieces the player was handed of the file it read last and logs whether each matches what the player got ([STREAM VERIFY]); at most once per file per VERIFY_GAP_SECONDS. Returns True when a check was started."""
    # WARNING: owner 2026-12-02 (send_logs17, "it loads and seeks fine in vlc outside the app"): My Little Pony S01E19 stopped at 926.8 s and its re-tune could not find a cluster at 932 s, while the same file plays and seeks in VLC on its own; whether the player was handed the file's real bytes could not be read from any log.
    if not _served:
        return False
    path = _served[-1][0]
    now = time.monotonic()
    if now - _verify_last.get(path, -VERIFY_GAP_SECONDS) < VERIFY_GAP_SECONDS:
        return False
    _verify_last[path] = now
    pieces = [p for p in list(_served) if p[0] == path][-VERIFY_PIECES_CHECKED:]
    threading.Thread(target=_run_verify, args=(path, pieces, str(why)), daemon=True, name="ShareRelayVerify").start()
    return True


def _run_verify(path, pieces, why):
    name = ntpath.basename(path)
    handle = None
    src = None
    try:
        hold_for_tune()
        src = _source_for(path)
        handle = src.acquire()
        same, differ = 0, []
        for _path, offset, length, source, digest in pieces:
            data = _read_exact(handle, offset, length)
            if data is None:
                differ.append("bytes %d to %d (%s): the share gave fewer bytes than the player got" % (offset, offset + length - 1, source))
                continue
            if hashlib.sha1(data).digest() == digest:
                same += 1
            else:
                differ.append("bytes %d to %d (%s) differ from the file" % (offset, offset + length - 1, source))
        if differ:
            log.warning("[STREAM VERIFY] %s (%s): %d of the last %d piece(s) the player was handed differ from the file: %s", name, why, len(differ), len(pieces), "; ".join(differ))
        else:
            log.info("[STREAM VERIFY] %s (%s): the last %d piece(s) the player was handed (bytes %d to %d, from %s) match the file", name, why, same,
                     min(p[1] for p in pieces), max(p[1] + p[2] for p in pieces) - 1, ", ".join(sorted({p[3] for p in pieces})))
    except Exception as exc:
        log.warning("[STREAM VERIFY] %s (%s): the check could not read the file: %s", name, why, exc)
    finally:
        if handle is not None and src is not None:
            src.release(handle, ok=True)


def _produce(src, cache_path, meta, start, end, out_queue, cancel, stay=None):
    """Hands the player the range: the kept copy for the ends, the commercial cache's memory, then the file's rolling buffer for the rest of a share file (a file on this PC is read straight from its disk); ends with None or an exception."""
    handle = None
    handle_ok = False
    try:
        size, _mtime, head_len, tail_len = meta if meta else (src.size, 0, 0, 0)
        mtime_ns = meta[1] if meta else (src.mtime_ns or 0)
        on_share = str(src.path).startswith("\\\\")
        pieces = (_load_pieces(cache_path, meta, src.path) or []) if meta and cache_path and _wants_pieces(src.path, size) else []
        kept_handed = 0
        for kind, offset, length in _segments(start, end, size, head_len, tail_len, pieces):
            done = 0
            if kind == "share":
                _asked_at, _asked_offset, _from_memory, _waited = time.monotonic(), offset, 0, 0.0
                # WARNING: owner 2026-11-25: the bytes the commercial cache keeps in memory (the coming break and the start of the show after it, on the channel on screen) are answered from memory so they do not wait on the share.
                snap = _snapshot_covering(src.path, offset, size, mtime_ns)
                if snap is not None:
                    snap_start, snap_data = snap
                    take = min(length, snap_start + len(snap_data) - offset)
                    sent = 0
                    while sent < take and not cancel.is_set():
                        chunk = snap_data[offset - snap_start + sent:offset - snap_start + sent + min(BLOCK_BYTES, take - sent)]
                        _note_served(src.path, offset + sent, chunk, "memory snapshot")
                        sent += len(chunk)
                        _put(out_queue, (True, chunk), cancel)
                    offset += take
                    length -= take
                    _from_memory += take
                    kept_handed += take
                if not on_share:
                    if length > 0 and not cancel.is_set():
                        if handle is None:
                            handle = src.acquire()
                        handle.seek(offset)
                        while done < length and not cancel.is_set():
                            chunk = handle.read(min(BLOCK_BYTES, length - done))
                            if not chunk:
                                raise OSError("the file ended early at byte %d of %d" % (offset + done, size))
                            done += len(chunk)
                            _put(out_queue, (True, chunk), cancel)
                    continue
                # WARNING: owner 2026-12-14 (send_logs36, ch23 Encino Man to Static): the player peeks at a file's chapter titles, kept on this PC, at about 11 places as it opens, then lets go; each peek started a read from the server there, and the 11 reads starved the one the picture needed on a 0.3 MB/s link for 20 s. An ask the kept copy began answering reads from the server only once the player has taken those bytes and stays for more.
                if length > 0 and kept_handed and stay is not None and not _player_stays(out_queue, cancel, stay):
                    log.info("[SHARE RELAY] %s: the player let go after the %d kept bytes it peeked at (byte %d); nothing is read from the server for it",
                             ntpath.basename(str(src.path)), kept_handed, offset)
                    return
                # WARNING: owner 2026-11-28 (plan step B1): everything else of a share file comes from its rolling buffer, which outlives this request; the player's wait for bytes still on their way is never paced.
                reading = None
                from_share = 0
                try:
                    while length > 0 and not cancel.is_set():
                        buf = _buffer_for_player(src.path, offset, size, mtime_ns, reading)
                        reading = buf
                        if buf is None:
                            break
                        got = _take(buf, offset, length, cancel)
                        if got is None:
                            continue
                        piece, waited = got
                        _note_served(src.path, offset, piece, "buffer")
                        if waited >= WAIT_STEP_SECONDS / 10.0:
                            _waited += waited
                            _truth_add(src.path, share_waits=1, waited_s=waited, longest_wait_s=waited)
                        else:
                            _from_memory += len(piece)
                        offset += len(piece)
                        length -= len(piece)
                        from_share += len(piece)
                        _put(out_queue, (True, piece, buf, offset), cancel)
                finally:
                    with _lock:
                        _claim(None, reading)
                        _unwanted = (reading is not None and cancel.is_set() and not from_share and reading.readers <= 0
                                     and getattr(reading, "asked_by_player", False) and reading.taken == reading.start)
                    if _unwanted:
                        _drop(reading, "the player let go before it took anything from it")
                if _from_memory:
                    _truth_add(src.path, from_memory_bytes=_from_memory)
                _note_share_read(src.path, _asked_offset, _from_memory, time.monotonic() - _asked_at, _waited)
            else:
                with open(cache_path, "rb") as fh:
                    if kind == "piece":
                        _piece = next(p for p in pieces if p[0] <= offset < p[0] + p[1])
                        fh.seek(_piece[2] + offset - _piece[0])
                    else:
                        base = _META.size + (0 if kind == "head" else head_len)
                        inner = offset if kind == "head" else offset - (size - tail_len)
                        fh.seek(base + inner)
                    kept_handed += length
                    while done < length and not cancel.is_set():
                        chunk = fh.read(min(BLOCK_BYTES, length - done))
                        if not chunk:
                            raise OSError("the kept index copy ended early")
                        if on_share:
                            _note_served(src.path, offset + done, chunk, "kept copy (%s)" % kind)
                        done += len(chunk)
                        _put(out_queue, (False, chunk), cancel)
            if cancel.is_set():
                break
        handle_ok = True
        _put(out_queue, None, cancel)
    except BaseException as exc:
        _put(out_queue, exc, cancel)
    finally:
        if handle is not None:
            src.release(handle, ok=handle_ok)


# ============================================================================
# SECTION: The rolling buffer (plan step B1)
# ============================================================================

# WARNING: owner 2026-11-28 (plan step B1, README 518t): one buffer per stretch of a streamed file, kept across the player's requests; it is filled up to BUFFER_CEILING_SECONDS ahead of the player and filled again only once it falls under BUFFER_FLOOR_SECONDS. Only the show on screen and the next item of that channel are buffered; no other channel is.
_buffers = {}
_lengths = collections.OrderedDict()
_budget = [None]
_slow_link_warned = {}


class _Buffer:
    """One stretch of one streamed file held in memory ahead of the player, filled by its own thread and read by every request of the player that lands in it. role is "screen" (the player reads it), "next" (the next item of the channel on screen, filled ahead) or "previous" (left the screen; kept unfilled until BUFFER_IDLE_DROP_SECONDS pass)."""

    def __init__(self, path, start, size, mtime_ns, role, why):
        self.key = _key(path)
        self.path = str(path)
        self.size, self.mtime_ns = int(size), int(mtime_ns or 0)
        self.start = int(start)
        self.chunks = collections.deque()
        self.end = int(start)
        self.taken = int(start)
        self.role = role
        self.why = why
        self.next_until = None
        self.cond = threading.Condition()
        self.dropped = False
        self.failed = None
        self.refilling = True
        self.player_waiting = 0
        self.wait_began = None
        self.bytes_at = time.monotonic()
        self.readers = 0
        self.used_at = time.monotonic()
        self.began = time.monotonic()
        self.first_byte = None
        self.capped_logged = False
        self.limit = None
        self.limit_by = None
        self.reading = None
        self.places = []


def note_length(path, seconds):
    """Tells the relay a streamed file's length in seconds (the player's own answer), so its buffer counts seconds at the file's own bytes per second."""
    try:
        seconds = float(seconds or 0)
    except (TypeError, ValueError) as _caught:
        _log_swallowed("note_length: seconds = float(seconds or 0)", _caught)
        return
    if seconds <= 0:
        return
    key = _key(path)
    with _lock:
        _lengths[key] = seconds
        _lengths.move_to_end(key)
        while len(_lengths) > MAX_REGISTERED_FILES:
            _lengths.popitem(last=False)


def _bytes_per_second(buf):
    """The file's own bytes per second: its size over its length (the player's answer, else the last key frame of its index), else BUFFER_FALLBACK_BYTES_PER_SECOND."""
    with _lock:
        length = _lengths.get(buf.key)
        held = _keyframe_tables.get(buf.key)
    if not length and held is not None and held[2]:
        length = float(held[2][-1][0])
    if length and length > 0 and buf.size > 0:
        return max(1.0, buf.size / float(length))
    return float(BUFFER_FALLBACK_BYTES_PER_SECOND)


def _budget_bytes():
    if _budget[0] is None:
        try:
            _budget[0] = int(_governor.stream_buffer_budget_bytes()) if _governor is not None else int(BUFFER_RAM_MAX_MB * 1048576)
        except Exception as _swallowed_error:
            _log_swallowed("_budget_bytes: reading the buffer memory budget", _swallowed_error)
            _budget[0] = int(BUFFER_RAM_MAX_MB * 1048576)
        log.info("[STREAM BUFFER] the buffers may hold %d MB of this PC's memory in all", _budget[0] // 1048576)
    return _budget[0]


def _held_bytes(buf):
    return max(0, buf.end - max(buf.taken, buf.start))


def _all_buffers():
    with _lock:
        return [b for windows in _buffers.values() for b in windows]


def _allowance(buf):
    """Bytes ahead of the player this buffer may hold: its ceiling, cut to what the memory budget leaves after the buffers that come first (the show on screen, then the next items, soonest first)."""
    order = {"screen": 0, "next": 1, "previous": 2}
    ranked = sorted(_all_buffers(), key=lambda b: (order.get(b.role, 3), b.next_until or 0.0, -b.used_at))
    left = _budget_bytes()
    for other in ranked:
        want = int(BUFFER_CEILING_SECONDS * _bytes_per_second(other))
        give = max(0, min(want, left))
        if other is buf:
            # WARNING: owner 2026-11-30 (send_logs108): a buffer left behind keeps what it holds and reads no more, so it never takes the link from the channel on screen.
            return min(give, _held_bytes(buf)) if buf.role == "previous" else give
        left -= max(give, other.end - other.start)
    return 0


# WARNING: owner 2026-11-28 (plan step B2): the buffers take turns on the share, one read at a time; the turn goes to the one whose bytes are needed soonest (Earliest Progressive Deadline First, README 518t), the show on screen winning a tie, and while none is short the share is kept at most BUFFER_SHARE_BUSY_PERCENT busy for them.
_turn = threading.Condition()
_turn_state = {"holder": None, "free_at": 0.0}
_turn_wanted = []
_tune_left = {"keys": frozenset(), "until": 0.0}


def _left_by_tune(key):
    """True when `key` is a file a channel change or guide preview just left: for TUNE_HOLD_SECONDS a late ask of the player that played it does not take the screen from the show tuned to."""
    return key in _tune_left["keys"] and time.monotonic() < _tune_left["until"]


def _left_reads(buf):
    """True when a left-behind buffer reads: a player waits on it and its file was not just left by a channel change (_left_by_tune); the player of the channel left is being stopped, so for TUNE_HOLD_SECONDS its late asks get nothing from the share."""
    # WARNING: owner 2026-12-14 (send_logs26, "channel changing is absolute garbage"; "video playback and staying on schedule is top priority, this includes channel changing"): the stopped player's late asks read Chicken Little and Dawn Of The Dead over the link while the tuned channel waited 3 to 5 s for its first bytes.
    return bool(buf.player_waiting) and not _left_by_tune(buf.key)


def _cover_seconds(buf, now=None):
    """Seconds until this buffer runs out: what it holds ahead, plus for a next item the seconds before it starts; -1 while the player is waiting on it."""
    if buf.player_waiting:
        return -1.0
    now = time.monotonic() if now is None else now
    cover = _held_bytes(buf) / _bytes_per_second(buf)
    if buf.role == "next" and buf.next_until is not None:
        cover += max(0.0, buf.next_until - BUFFER_IDLE_DROP_SECONDS - now)
    return cover


def _turn_order(buf, now):
    # WARNING: the seconds are compared to the millisecond: two buffers that run out at the same moment can differ by a rounding error (50.0 against 49.999999999999986), which let a next item win a tie that is the show on screen's.
    return (round(_cover_seconds(buf, now), 3), 0 if buf.role == "screen" else 1, buf.began)


def _take_turn(buf):
    """Waits for this buffer's turn on the share: no other buffer is reading, none waiting needs its bytes sooner, and (unless it is short) the share has had its rest. The show on screen's buffers never wait. False when the buffer was freed meanwhile."""
    # WARNING: owner 2026-12-01 ("start with recommended"): the one-at-a-time turn was made for the Windows share's disk; over HTTP the player's two first reads (right after the kept head and the tune's place) waited on each other, 2.1 s a channel change on a slow Wi-Fi stand-in against 0.88 s side by side, so the show on screen's buffers read at once and only the others (next item, left behind) take turns.
    if buf.role == "screen":
        return not buf.dropped
    with _turn:
        _turn_wanted.append(buf)
        try:
            while True:
                if buf.dropped:
                    return False
                now = time.monotonic()
                live = [b for b in _turn_wanted if not b.dropped]
                if _turn_state["holder"] is None and min(live, key=lambda b: _turn_order(b, now)) is buf:
                    urgent = _cover_seconds(buf, now) < BUFFER_FLOOR_SECONDS
                    if urgent or now >= _turn_state["free_at"]:
                        _turn_state["holder"] = buf
                        return True
                    _turn.wait(min(WAIT_STEP_SECONDS, max(0.01, _turn_state["free_at"] - now)))
                    continue
                _turn.wait(WAIT_STEP_SECONDS)
        finally:
            _turn_wanted.remove(buf)


def _give_turn(buf, read_seconds):
    """The read is done: the turn is free, after a rest that keeps the share at most BUFFER_SHARE_BUSY_PERCENT busy for the buffers; a read that held no turn (the show on screen's) changes nothing."""
    with _turn:
        if _turn_state["holder"] is not buf:
            return
        _turn_state["holder"] = None
        busy = max(1.0, min(100.0, float(BUFFER_SHARE_BUSY_PERCENT))) / 100.0
        _turn_state["free_at"] = time.monotonic() + read_seconds * (1.0 - busy) / busy
        _turn.notify_all()


def _drop(buf, why):
    """Frees one buffer: its thread stops and its bytes leave memory."""
    with _lock:
        windows = _buffers.get(buf.key)
        if windows and buf in windows:
            windows.remove(buf)
            if not windows:
                _buffers.pop(buf.key, None)
            for held in windows or ():
                if held.limit_by is buf:
                    held.limit, held.limit_by = None, None
    with buf.cond:
        if buf.dropped:
            return
        buf.dropped = True
        held = _held_bytes(buf)
        buf.chunks.clear()
        buf.cond.notify_all()
    log.info("[STREAM BUFFER] %s: freed (%s), it held %.0fs ahead", ntpath.basename(buf.path), why, held / _bytes_per_second(buf))


def _kept_seconds(buf):
    """Seconds a buffer the player left is kept: as long as what it holds ahead would have played, and never less than BUFFER_IDLE_DROP_SECONDS."""
    # WARNING: owner 2026-11-29: "if its buffered for 5 mins it will stay in memory for 5 mins. if its buffered one min, it will stay in memory 1 min"
    return max(float(BUFFER_IDLE_DROP_SECONDS), _held_bytes(buf) / _bytes_per_second(buf))


def _reap_buffers():
    """Frees buffers the player stopped reading once the time they hold ahead has passed (_kept_seconds), next items whose time passed unread, and, while all the buffers hold more than the memory budget, the ones left longest ago."""
    now = time.monotonic()
    for buf in _all_buffers():
        if buf.role == "next" and (buf.next_until is None or now < buf.next_until):
            continue
        if buf.readers <= 0 and now - buf.used_at > _kept_seconds(buf):
            _drop(buf, "not read for %.0fs, the %.0fs it held have aired" % (now - buf.used_at, _kept_seconds(buf)))
    # WARNING: owner 2026-11-29: "dont throw away a good buffer we already have if it cost nothing to keep it"; a buffer left behind is kept only while it does not take memory the show on screen and the next items need.
    left = [b for b in _all_buffers() if b.role == "previous" and b.readers <= 0]
    total = sum(max(0, b.end - b.start) for b in _all_buffers())
    for buf in sorted(left, key=lambda b: b.used_at):
        if total <= _budget_bytes():
            break
        total -= max(0, buf.end - buf.start)
        _drop(buf, "its memory is needed by the show on screen and the next items")


def leave_buffers(path, why="it left the screen"):
    """The show of `path` left the screen: its stretches that still hold seconds ahead are kept as left behind (freed by _reap_buffers when those seconds have aired), the empty ones are freed now; True when one was kept."""
    with _lock:
        windows = list(_buffers.get(_key(path)) or [])
    kept = False
    for buf in windows:
        if buf.role == "next":
            kept = True
            continue
        if buf.role == "previous":
            kept = True
            continue
        if buf.readers <= 0 and _held_bytes(buf) / _bytes_per_second(buf) >= 1.0:
            buf.role = "previous"
            buf.used_at = time.monotonic()
            kept = True
            log.info("[STREAM BUFFER] %s: %s; its %.0fs ahead are kept for %.0fs in case the channel comes back", ntpath.basename(buf.path), why,
                     _held_bytes(buf) / _bytes_per_second(buf), _kept_seconds(buf))
        else:
            _drop(buf, why)
    return kept


def left_channel(path, why="the channel changed"):
    """The channel airing `path` was left, whatever the channel tuned now is (a music channel, or a channel on this PC that the relay never reads): its buffers are left as a channel change leaves them and the reads on their way are cut at once, so they stop sharing the link with the channel tuned; returns how many reads were cut."""
    # WARNING: owner 2026-12-19 ("copy how the station shuts down when leaving so it dont keep running while another channel tries to load"): a song left for a channel the relay does not read went on filling its buffer; a tune that the relay reads did this already (_run_tune_read).
    with _lock:
        bufs = list(_buffers.get(_key(path)) or [])
    _tune_left.update(keys=frozenset(set(_tune_left.get("keys") or ()) | {_key(path)}), until=time.monotonic() + TUNE_HOLD_SECONDS)
    leave_buffers(path, why=why)
    return _cut_left_reads(bufs)


def holds_place(path, seconds):
    """True when this PC already holds the bytes of `path` from the key frame at `seconds` on, HELD_PLACE_SECONDS of them at least (a kept buffer, or the commercial cache), so an open there needs no open-ahead."""
    start = locate(path, max(0.0, float(seconds or 0.0)))
    if start is None:
        return False
    with _lock:
        windows = list(_buffers.get(_key(path)) or [])
    for buf in windows:
        if not buf.dropped and buf.start <= start and buf.end >= start + int(HELD_PLACE_SECONDS * _bytes_per_second(buf)):
            return True
    # WARNING: Wine test 2026-12-16 (streamed changes 1.2 to 1.9 s slower than the server's before VLC was even called): the whole kept copy (header, index and 4 MB past it) was read from disk again on every change only for its size and date, which its small record already holds.
    meta = _load_meta(_cache_file(path) or "") if _cache_file(path) else None
    if meta is None:
        return False
    snap = _snapshot_covering(path, start, meta[0], meta[1])
    return snap is not None and snap[0] + len(snap[1]) > start


def _window_holding(key, offset):
    """The stretch of `key` that answers a read at `offset`: one that holds that byte first, else one whose end it is within BUFFER_JOIN_BYTES past."""
    # WARNING: owner 2026-12-22 (send_logs74): with stretches side by side, the first one listed answered even when the next one already held the byte, and read it from the server again.
    with _lock:
        windows = list(_buffers.get(key) or [])
    for buf in windows:
        if buf.start <= offset < buf.end:
            return buf
    for buf in windows:
        if buf.start <= offset <= buf.end + BUFFER_JOIN_BYTES:
            return buf
    return None


def _start_buffer(path, offset, size, mtime_ns, role, why, reader=False, reading=None):
    """Makes and starts the buffer of `path` from `offset` (moved past what the commercial cache already holds there); None when there is nothing left to read. With `reader` the asking request reads it from the moment it is made (and no longer reads `reading`)."""
    snap = _snapshot_covering(path, offset, size, mtime_ns)
    if snap is not None:
        offset = snap[0] + len(snap[1])
    if offset >= size:
        if reader:
            with _lock:
                _claim(None, reading)
        return None
    buf = _Buffer(path, offset, size, mtime_ns, role, why)
    victims = []
    with _lock:
        windows = _buffers.setdefault(buf.key, [])
        if role == "next":
            # WARNING: owner logs 2026-12-13 (send_logs23, ch07 06:05): the next item's read was asked for from more than one place at once, each found no stretch and started one, so Father Stu held two stretches at 1800 s; with the part left behind that was three, and each new ask freed one. The look for a stretch already there and the start of a new one are one step.
            for held in windows:
                if held.start <= offset <= held.end + BUFFER_JOIN_BYTES:
                    return held
        # WARNING: owner 2026-12-22 (send_logs74, One Piece 015): a stretch started just before another one of the same file filled 300 s ahead through the other's bytes, reading them from the server a second time on the link the picture needed; a stretch fills only up to where the next one starts.
        for held in windows:
            if held.start > offset and (buf.limit is None or held.start < buf.limit):
                buf.limit, buf.limit_by = held.start, held
            elif held.start < offset and held.end <= offset and (held.limit is None or offset < held.limit):
                held.limit, held.limit_by = offset, buf
        windows.append(buf)
        if reader:
            _claim(buf, reading)
        # WARNING: owner logs 2026-11-29 (send_logs100): an .m4v read at three places at once freed a stretch another request was still reading; that request started it again and freed the next one, about 23,500 times in two minutes, and none of them got its bytes. A stretch a request is reading is never freed for another; the file holds more than BUFFER_WINDOWS_PER_FILE while they are all read, and the extra ones go once no request reads them.
        while len(windows) > BUFFER_WINDOWS_PER_FILE:
            # WARNING: owner logs 2026-12-13 (send_logs23, ch07 06:05, "fix it so it dont have to recover"): Father Stu's second part was read 300 s ahead through the whole break, and as it opened its stretch was freed for another one, so the player read it cold from the server; the stretch read for the next item is never freed for another stretch while its item is still to come.
            _now_m = time.monotonic()
            idle = [w for w in windows if w is not buf and w.readers <= 0
                    and not (w.role == "next" and getattr(w, "next_until", None) is not None and _now_m < w.next_until)]
            if not idle:
                break
            # WARNING: owner logs 2026-12-01 (send_logs2, Goosebumps in the guide): the stretch used longest ago was freed, which was the one next to where the player went back to, and the show was read cold again for 2.5 s; the stretch farthest from the new one goes.
            # WARNING: owner logs 2026-12-01 (send_logs4, "channel changing is much worse and clear freeze frames on start"): the player's read of a file's header freed the show's own tune buffer, the one farthest from it, and the picture froze up to 8 s while that place was read again; the show on screen's stretch is never the one freed.
            victims.append(max(idle, key=lambda w: (w.role != "screen", abs(w.start - buf.start), -w.used_at)))
            windows.remove(victims[-1])
        over = len(windows) > BUFFER_WINDOWS_PER_FILE
        held = len(windows)
    for old in victims:
        _drop(old, "more stretches of the file were asked for than BUFFER_WINDOWS_PER_FILE")
    if over:
        log.info("[STREAM BUFFER] %s: %d stretches of the file are held at once; the ones being read and the next item's are all kept", ntpath.basename(path), held)
    threading.Thread(target=_fill, args=(buf,), daemon=True, name="ShareRelayBuffer").start()
    return buf


def _make_screen(buf):
    """The player reads this buffer: it is the show on screen; every other file's screen buffer becomes previous (kept unfilled until it is read again or freed)."""
    for other in _all_buffers():
        if other.key != buf.key and other.role == "screen":
            other.role = "previous"
    if buf.role != "screen":
        buf.role = "screen"
        buf.next_until = None
        with buf.cond:
            buf.cond.notify_all()


def _buffer_for_player(path, offset, size, mtime_ns, reading=None):
    """The buffer that answers the player's ask at offset: the stretch already holding it, else a new one started there. The request now reads it (it is not freed for another stretch) and no longer reads `reading`, the stretch it read before."""
    with _lock:
        buf = _window_holding(_key(path), offset)
        if buf is not None:
            _claim(buf, reading)
    # WARNING: owner logs 2026-12-02 (send_logs15, "channels 06 i think wouldnt load for a while, then another one stalled in the tv guide"): the asks the player of the channel left still had on their way came in after the tune and took the screen back, so the tuned show's buffer became left behind, read nothing, and Short Circuit waited 17.8 s for its bytes; an ask for a file the tune just left is answered without taking the screen.
    left = _left_by_tune(_key(path))
    if buf is None:
        buf = _start_buffer(path, offset, size, mtime_ns, "previous" if left else "screen", "the player asked at byte %d" % offset, reader=True, reading=reading)
        if buf is not None:
            buf.asked_by_player = True
    if buf is not None and not left:
        _make_screen(buf)
    return buf


def _claim(buf, reading):
    """A request moves from the stretch `reading` to `buf` (either may be None); called under _lock."""
    if buf is reading:
        return
    if reading is not None:
        reading.readers -= 1
    if buf is not None:
        buf.readers += 1


def _locate_start(path, seconds, length=None, wait_for_tune=True):
    """(offset, size, mtime_ns) of the key frame SNAPSHOT_BACK_SECONDS before `seconds`, from the kept index; a song (no key frames) from its first byte, or tuned in the middle (its length given) from SONG_TUNE_BACK_SECONDS before its place by the song's average bytes a second; None when a video's index is not kept or a song's length is not known."""
    if str(path).lower().endswith(AUDIO_EXTENSIONS):
        middle = float(seconds) >= 1.0
        if middle and not (length and float(length) > float(seconds)):
            return None
        # WARNING: owner 2026-12-01: "Visualizer needs buffer ready for next show"; every next song was "not in memory: no read made" because a song has no key-frame index, so its buffer starts at its first byte, sized over HTTP.
        try:
            size, mtime_ns = http_stat(path) if wait_for_tune else http_stat(path, wait_for_tune=False)
        except OSError as exc:
            log.info("[STREAM BUFFER] %s: the song's size could not be asked for, so it is not read ahead: %s", ntpath.basename(str(path)), exc)
            return None
        if not middle:
            return 0, size, mtime_ns
        # WARNING: owner 2026-12-02 (S449): a .wav or .flac song tuned in the middle took up to 2.4 s on slow Wi-Fi because no read was started at its place; VLC finds a song's place by its bytes a second (a .wav exactly, a .flac by its seek table or by halving), so the read starts that far back.
        start = int(max(0.0, float(seconds) - SONG_TUNE_BACK_SECONDS) * size / float(length))
        return start - start % 4096, size, mtime_ns
    kept = _read_kept(path)
    if kept is None or not keyframe_table(path):
        return None
    start = locate(path, max(0.0, float(seconds) - SNAPSHOT_BACK_SECONDS))
    if start is None:
        return None
    return start, kept[1], kept[2]


def tune_read(path, seconds, length=None):
    """A channel change: starts, on its own thread, the buffer of the show on screen at the key frame before `seconds`, so the player's first ask at that place finds its bytes on the way, and frees every other buffer (the channel left behind and its next item); never waits, and touches nothing on the calling thread but this module's memory."""
    # WARNING: owner 2026-11-27: "run the grab location first"; the tune read is the start of the show's buffer, so its bytes are never read twice and the read does not stop after a few seconds.
    if live_remux(path):
        return False
    _drop_other_live(None)
    if not wants(path) or _recently_failed(_key(path)):
        return False
    _hold_on_for_tune()
    threading.Thread(target=_run_tune_read, args=(str(path), float(seconds), length), daemon=True, name="ShareRelayTuneRead").start()
    return True


def _cut_left_reads(bufs):
    """Cuts at once every read on its way for the buffers of the files a channel change left, so their bytes stop sharing the link with the channel tuned; returns how many were cut."""
    cut = 0
    for buf in bufs:
        handle = buf.reading
        if handle is None or not hasattr(handle, "cut_read"):
            continue
        try:
            handle.cut_read()
            cut += 1
        except Exception as _cut_error:
            _log_swallowed("_cut_left_reads: cutting the read of %s" % ntpath.basename(buf.path), _cut_error)
    return cut


def _run_tune_read(path, seconds, length=None):
    """ShareRelayTuneRead thread: works out where the tune opens and starts the buffer there."""
    # WARNING: owner 2026-11-29 (522k): "dont throw away a good buffer we already have if it cost nothing to keep it"; send_logs108 showed every channel change freeing them all ("freed (the channel changed)"), so a buffer that holds seconds ahead is kept as left behind (it reads no more) and only the empty ones are freed.
    for other in [b for b in _all_buffers() if b.key != _key(path) and b.role == "next"]:
        other.role = "previous" if _held_bytes(other) / _bytes_per_second(other) >= 1.0 else other.role
        if other.role == "next":
            _drop(other, "the channel changed")
    _left_bufs = [b for b in _all_buffers() if b.key != _key(path)]
    _left_paths = {b.path for b in _left_bufs}
    _tune_left.update(keys=frozenset(_key(p) for p in _left_paths), until=time.monotonic() + TUNE_HOLD_SECONDS)
    for other_path in _left_paths:
        leave_buffers(other_path, why="the channel changed")
    _cut_left_reads(_left_bufs)
    # WARNING: owner 2026-12-19 (send_logs50, "it takes longer then the tv stations"): a song tuned to had its size asked behind the tune's own hold on background asks; the tune's ask never waits on it.
    found = _locate_start(path, seconds, length, wait_for_tune=False)
    if found is None:
        return
    start, size, mtime_ns = found
    buf = _window_holding(_key(path), start)
    if buf is None:
        buf = _start_buffer(path, start, size, mtime_ns, "screen", "tune at %.1fs" % seconds)
    if buf is not None:
        _make_screen(buf)
    if str(path).lower().endswith(AUDIO_EXTENSIONS) and start > 0 and _window_holding(_key(path), 0) is None and not has_index(path):
        # WARNING: owner 2026-12-19 (send_logs50): the music player reads a song's first bytes (its tags and header) before it goes to its place; they are read now beside the tune read, SONG_HEAD_BYTES of them, so neither waits for the other.
        head = _start_buffer(path, 0, size, mtime_ns, "screen", "the song's header")
        if head is not None:
            head.limit, head.limit_by = min(size, SONG_HEAD_BYTES), None
    # WARNING: owner 2026-12-01 ("do whats needed and recommended to remove the wait"): the player reads the bytes right after the kept head before it goes to its place (MLP waited 3 s for them in send_logs4); they are read now, beside the tune read, AFTER_HEAD_BYTES of them and no more.
    cache_path = _cache_file(path)
    meta = _load_meta(cache_path) if cache_path else None
    head_end = meta[2] if meta else 0
    if (head_end and start > head_end + AFTER_HEAD_BYTES and _window_holding(_key(path), head_end) is None
            and not _kept_after_head(cache_path)):
        after = _start_buffer(path, head_end, size, mtime_ns, "screen", "right after the kept head")
        if after is not None:
            after.limit, after.limit_by = min(size, head_end + AFTER_HEAD_BYTES), None


def prepare_next(path, seconds, starts_in):
    """The next item of the channel on screen starts in `starts_in` seconds at `seconds` into its file: its buffer starts filling there, on its own thread (it fills only while the show on screen is over its floor). A buffer already holding that place is kept as the next item. Never waits."""
    if live_remux(path):
        return _prepare_live_next(path, seconds, starts_in)
    if not wants(path) or _recently_failed(_key(path)):
        return False
    until = time.monotonic() + max(0.0, float(starts_in)) + BUFFER_IDLE_DROP_SECONDS
    threading.Thread(target=_run_prepare_next, args=(str(path), float(seconds), until), daemon=True, name="ShareRelayNextItem").start()
    return True


def _run_prepare_next(path, seconds, until):
    found = _locate_start(path, seconds)
    if found is None:
        return
    start, size, mtime_ns = found
    buf = _window_holding(_key(path), start)
    if buf is None:
        buf = _start_buffer(path, start, size, mtime_ns, "next", "next item at %.1fs" % seconds)
    if buf is not None and buf.role != "next":
        # WARNING: a show paused for its break still holds its buffer from where it stopped; it waits as the next item, and the player's first read of it makes it the show on screen again.
        buf.role = "next"
        with buf.cond:
            buf.cond.notify_all()
    if buf is not None:
        buf.next_until = until


def _lead_buffer(path):
    windows = _buffers.get(_key(path)) or []
    return max(windows, key=lambda b: b.used_at) if windows else None


def buffer_state(path, stuck_seconds, recent_seconds=0.0):
    """How the player's wait for bytes of the file stands: None while it waits on none of its buffers, "catching_up" while it waits (or finished a wait within recent_seconds) and bytes came from the share within stuck_seconds, "stuck" when none came for that long, "failed" when the share read failed; never touches the disk."""
    stream = _live_for_path(path) if live_remux(path) else None
    if stream is not None:
        if stream.player_waiting <= 0:
            return None
        if stream.failed is not None:
            return "failed"
        return "catching_up" if time.monotonic() - max(stream.bytes_at, stream.wait_began or 0.0) < float(stuck_seconds) else "stuck"
    with _lock:
        windows = [b for b in (_buffers.get(_key(path)) or []) if b.player_waiting > 0 and not b.dropped]
        _ended = _last_wait_end.get(_key(path))
    if not windows:
        # WARNING: owner 2026-12-22 (send_logs74, 22:54:10): the player waited 2.6 s on the share in short waits and was between two of them when its picture had been gone 2 s, so the screen fell to Static before the wheel; a wait that ended moments ago still counts.
        if recent_seconds and _ended is not None and time.monotonic() - _ended <= float(recent_seconds):
            return "catching_up"
        return None
    if any(b.failed is not None for b in windows):
        return "failed"
    # WARNING: owner logs 2026-11-30 (send_logs113, 22:13:02): a buffer kept for a return had its last bytes a minute before, so the player's first wait on it counted as no bytes for 10 s; the wait is counted from when it began.
    newest = max(max(b.bytes_at, b.wait_began or 0.0) for b in windows)
    return "catching_up" if time.monotonic() - newest < float(stuck_seconds) else "stuck"


def player_waiting(path):
    """True while the player is waiting for bytes of the file that are still on their way from the share (a request at the edge of one of its buffers); never touches the disk."""
    stream = _live_for_path(path) if live_remux(path) else None
    if stream is not None:
        return stream.player_waiting > 0
    with _lock:
        windows = list(_buffers.get(_key(path)) or [])
    return any(buf.player_waiting > 0 and not buf.dropped for buf in windows)


def held_seconds(path):
    """Seconds of the file the relay holds in memory ahead of what it has handed the player (the stretch the player read last), or None when it holds no buffer of it; never touches the disk."""
    stream = _live_for_path(path) if live_remux(path) else None
    if stream is not None:
        return stream.held_bytes() / stream.rate
    with _lock:
        buf = _lead_buffer(path)
    if buf is None:
        return None
    return _held_bytes(buf) / _bytes_per_second(buf)


def buffer_report():
    """[(file name, role, seconds held, seconds allowed, refilling)] of every buffer, for the log."""
    out = []
    for buf in _all_buffers():
        rate = _bytes_per_second(buf)
        out.append((ntpath.basename(buf.path), buf.role, _held_bytes(buf) / rate, _allowance(buf) / rate, buf.refilling))
    return out


def _fill(buf):
    """ShareRelayBuffer thread: fills one buffer from the share on one handle kept open, BLOCK_BYTES at a time, up to its allowance; once full it waits until it falls under its floor (or the player waits on it). A next item fills only while the show on screen is over its floor. Never paced while the player waits or under the floor."""
    src = _source_for(buf.path)
    handle = None
    handle_at = None
    name = ntpath.basename(buf.path)
    refill = {"bytes": 0, "read_s": 0.0, "from_s": 0.0, "began": time.monotonic()}
    try:
        while True:
            rate = _bytes_per_second(buf)
            allow = _allowance(buf)
            floor = min(int(BUFFER_FLOOR_SECONDS * rate), allow)
            with buf.cond:
                if buf.dropped:
                    return
                held = _held_bytes(buf)
                if buf.end >= buf.size:
                    if buf.refilling:
                        buf.refilling = False
                        _note_refill_done(buf, refill, rate, "the end of the file")
                    buf.cond.wait(WAIT_STEP_SECONDS)
                    continue
                if buf.limit is not None and buf.end >= buf.limit and not buf.player_waiting:
                    buf.cond.wait(WAIT_STEP_SECONDS)
                    continue
                if buf.refilling and held >= allow and not buf.player_waiting:
                    buf.refilling = False
                    _note_refill_done(buf, refill, rate, "full")
                    # WARNING: owner 2026-12-14 (send_logs26): a left-behind buffer's allowance is what it already holds, so this warning said "0s of the 300s ceiling" after every channel change though memory was not short; it is said only for the show on screen and the next items.
                    if allow < int(BUFFER_CEILING_SECONDS * rate) and not buf.capped_logged and buf.role != "previous":
                        buf.capped_logged = True
                        log.warning("[STREAM BUFFER] %s holds what fits: %.0fs of the %.0fs ceiling (the buffers may use %d MB of this PC's memory)",
                                    name, allow / rate, BUFFER_CEILING_SECONDS, _budget_bytes() // 1048576)
                if not buf.refilling:
                    if (buf.role in ("screen", "next") and (held < floor or buf.player_waiting)) or (buf.role == "previous" and _left_reads(buf)):
                        buf.refilling = True
                        refill.update(bytes=0, read_s=0.0, from_s=held / rate, began=time.monotonic())
                    else:
                        buf.cond.wait(WAIT_STEP_SECONDS)
                        continue
                # WARNING: owner logs 2026-12-02 (send_logs15): a left-behind buffer a player is waiting on reads (taking its turn); before, it read nothing while the player waited.
                if (buf.role == "previous" and not _left_reads(buf)) or (buf.role == "next" and tune_holding()):
                    buf.cond.wait(WAIT_STEP_SECONDS)
                    continue
                pos = buf.end
                waiting = buf.player_waiting > 0
                quick = waiting or held < BUFFER_QUICK_START_SECONDS * rate
                want = min(QUICK_BLOCK_BYTES if quick else BLOCK_BYTES, buf.size - pos, BLOCK_BYTES if waiting else max(allow - held, HANDOFF_BYTES))
                if buf.limit is not None and not waiting:
                    want = max(1, min(want, buf.limit - pos))
            snap = _snapshot_covering(buf.path, pos, buf.size, buf.mtime_ns)
            if snap is not None:
                chunk = bytes(snap[1][pos - snap[0]:pos - snap[0] + want])
            else:
                if not waiting and buf.role == "screen" and _governor is not None and held >= floor:
                    pace = _governor.video_pace_seconds(buf.path, held / rate) * want / 1048576.0
                    if pace > 0:
                        _truth_add(buf.path, paced_s=pace)
                        with buf.cond:
                            buf.cond.wait(pace)
                            if buf.dropped:
                                return
                if not _take_turn(buf):
                    return
                if buf.role == "previous" and not _left_reads(buf):
                    # WARNING: owner logs 2026-11-30 (send_logs113, 22:13:12): the channel was left while this buffer waited for its turn; a buffer left behind reads no more, so the channel tuned now has the link.
                    _give_turn(buf, 0.0)
                    continue
                t0 = time.monotonic()
                lost = None
                try:
                    if handle is None:
                        handle = src.acquire()
                        handle_at = None
                    if handle_at != pos:
                        handle.seek(pos)
                    buf.reading = handle
                    chunk = handle.read(want)
                except _ReadCut:
                    lost = "cut"
                except OSError as exc:
                    # WARNING: owner 2026-11-30: "if it loses server connection during buffering it counts down and falls back to static if it dont reconnect and start buffering in that time"; a server's video that lost its server asks again until RECONNECT_SECONDS pass with no bytes, then the read fails.
                    if not str(buf.path).startswith("\\\\") or time.monotonic() - buf.bytes_at >= RECONNECT_SECONDS:
                        raise
                    lost = exc
                finally:
                    buf.reading = None
                    took = time.monotonic() - t0
                    _give_turn(buf, took)
                if lost == "cut":
                    # WARNING: owner 2026-12-15 audit (Cat Ballou pulled 8 MB during the ch17 change): the read of a file the channel change left is cut at once; what the buffer holds stays, and coming back reads on from where it stopped.
                    src.release(handle, ok=False)
                    handle = None
                    log.info("[SHARE RELAY] %s: its read of up to %.1f MB from byte %d was cut at the channel change, so the channel tuned has the link; the %.0fs it holds are kept",
                             name, want / 1048576.0, pos, _held_bytes(buf) / _bytes_per_second(buf))
                    continue
                if lost is not None:
                    if handle is not None:
                        src.release(handle, ok=False)
                        handle = None
                    if not refill.get("lost"):
                        refill["lost"] = True
                        log.warning("[SHARE RELAY HTTP] %s: the server stopped answering while it buffered (%s); it is asked again until %.0fs pass with no bytes",
                                    name, lost, RECONNECT_SECONDS)
                    with buf.cond:
                        buf.cond.wait(_wait_s("WAIT_SHARE_RELAY_FILL_WAIT", 1.0))
                    continue
                if refill.pop("lost", None):
                    log.info("[SHARE RELAY HTTP] %s: the server answers again %.1fs after the last bytes; buffering goes on", name, time.monotonic() - buf.bytes_at)
                if not chunk:
                    raise OSError("the share ended early at byte %d of %d" % (pos, buf.size))
                handle_at = pos + len(chunk)
                refill["bytes"] += len(chunk)
                refill["read_s"] += took
                if buf.first_byte is None:
                    buf.first_byte = time.monotonic() - buf.began
                    log.info("[SHARE TIMING] %s buffer of %s (%s): the share gave its first %.1f MB %d ms after it started",
                             buf.role, name, buf.why, len(chunk) / 1048576.0, buf.first_byte * 1000.0)
                _check_slow_link(buf, refill, rate)
            feeding = _feeding_places(buf)
            with buf.cond:
                if buf.dropped:
                    return
                if buf.end != pos:
                    continue
                buf.chunks.append((pos, chunk))
                buf.bytes_at = time.monotonic()
                buf.end = pos + len(chunk)
                keep_from = _keep_from(buf, feeding=feeding)
                while buf.chunks and buf.chunks[0][0] + len(buf.chunks[0][1]) <= keep_from:
                    buf.chunks.popleft()
                buf.start = buf.chunks[0][0] if buf.chunks else buf.end
                buf.cond.notify_all()
    except OSError as exc:
        with buf.cond:
            buf.failed = str(exc)
            buf.cond.notify_all()
        _mark_failed(buf.path, "buffer read: %s" % exc, exc)
        _drop(buf, "the share read failed")
    except Exception as exc:
        with buf.cond:
            buf.failed = str(exc)
            buf.cond.notify_all()
        _log_swallowed("_fill: filling a streamed file's buffer", exc)
        _drop(buf, "it stopped on an error")
    finally:
        if handle is not None:
            src.release(handle, ok=False)


def _note_refill_done(buf, refill, rate, why):
    """One [STREAM BUFFER] line when a fill or refill ends: how far it went and how fast the share gave it."""
    if refill["bytes"] <= 0:
        return
    speed = refill["bytes"] / refill["read_s"] / 1048576.0 if refill["read_s"] > 0 else 0.0
    log.info("[STREAM BUFFER] %s (%s): %s from %.0fs to %.0fs held ahead (%s), %.1f MB from the share in %.1fs, the share gave %.1f MB/s, the file plays %.2f MB/s",
             ntpath.basename(buf.path), buf.role, "filled" if refill["from_s"] <= 0 else "refilled", refill["from_s"],
             _held_bytes(buf) / rate, why, refill["bytes"] / 1048576.0, time.monotonic() - refill["began"], speed, rate / 1048576.0)


def _check_slow_link(buf, refill, rate):
    """Owner 2026-11-28 (the User PC is on Wi-Fi): a refill of the show on screen that reads from the share slower than the file plays says so once, because no buffer can keep that file ahead on this link."""
    if buf.role != "screen" or refill["bytes"] < BUFFER_SLOW_LINK_MIN_BYTES or refill["read_s"] <= 0:
        return
    speed = refill["bytes"] / refill["read_s"]
    if speed >= rate:
        return
    now = time.monotonic()
    if now - _slow_link_warned.get(buf.key, -1e9) < BUFFER_SLOW_LINK_WARN_SECONDS:
        return
    if len(_slow_link_warned) > SLOW_WARN_FILES:
        _slow_link_warned.clear()
    _slow_link_warned[buf.key] = now
    log.warning("[STREAM BUFFER] %s plays %.2f MB/s but the share gives this PC only %.2f MB/s: the link cannot keep it ahead and it will stall (a wired link or a smaller copy of the file is needed)",
                ntpath.basename(buf.path), rate / 1048576.0, speed / 1048576.0)


def _player_hung_up(conn):
    """True when the player closed its end of this request's connection (it was stopped); never waits."""
    import select
    try:
        readable, _w, _x = select.select([conn], [], [], 0)
        if not readable:
            return False
        return conn.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError) as exc:
        log.info("[SHARE RELAY] the player's connection could not be looked at (%s); it counts as hung up", exc)
        return True


def _player_stays(out_queue, cancel, stay):
    """True once the player has been handed everything queued for it and is still connected after KEPT_STAY_CHECKS more of the request's hang-up checks; False when it let go first (the request ended)."""
    while not cancel.is_set() and not out_queue.empty():
        cancel.wait(HANGUP_CHECK_SECONDS / 5.0)
    base = stay["checks"]
    while not cancel.is_set():
        if stay["checks"] >= base + KEPT_STAY_CHECKS:
            return True
        cancel.wait(HANGUP_CHECK_SECONDS / 5.0)
    return False


# WARNING: owner 2026-12-22 (send_logs74): when the player last finished waiting on the share for each file (its key), so the buffer wheel can tell a picture that stopped between two waits from one whose bytes are in hand.
_last_wait_end = {}


def _take(buf, offset, length, cancel):
    """(bytes, waited seconds) from the buffer at offset, at most HANDOFF_BYTES and `length`, waiting while the bytes are still on their way; None when the buffer was freed, the offset was trimmed away or the request was cancelled. Raises OSError when the buffer's read failed. The bytes count as taken only once they are sent (_mark_taken)."""
    began = time.monotonic()
    with buf.cond:
        if buf.player_waiting <= 0:
            buf.wait_began = began
        buf.player_waiting += 1
        buf.cond.notify_all()
        try:
            while offset >= buf.end and not buf.dropped and buf.failed is None and not cancel.is_set():
                buf.cond.wait(WAIT_STEP_SECONDS)
        finally:
            buf.player_waiting -= 1
            if time.monotonic() - began >= WAIT_STEP_SECONDS / 10.0:
                _last_wait_end[_key(buf.path)] = time.monotonic()
        if buf.failed is not None:
            raise OSError(buf.failed)
        if buf.dropped or cancel.is_set() or offset < buf.start:
            return None
        for chunk_start, data in buf.chunks:
            if chunk_start <= offset < chunk_start + len(data):
                piece = data[offset - chunk_start:offset - chunk_start + min(HANDOFF_BYTES, length)]
                break
        else:
            return None
        buf.used_at = time.monotonic()
    return piece, time.monotonic() - began


def _note_place(buf, upto, now):
    """Remembers where in the stretch the player read last: the place within BUFFER_JOIN_BYTES of `upto` moves there, else a new place is added; called under buf.cond."""
    # WARNING: owner 2026-12-22 (send_logs74, "improve how it reads them how it is, fix the issue not hide it"): a file whose sound is stored apart from its picture is read at two places in one stretch, each ask a new connection; only the farthest one was known, so the bytes the slower place still needed were dropped.
    buf.places = [p for p in buf.places if now - p[1] <= BUFFER_PLACE_SECONDS]
    for place in buf.places:
        if abs(upto - place[0]) <= BUFFER_JOIN_BYTES:
            place[0], place[1] = upto, now
            return
    buf.places.append([upto, now])


def _feeding_places(buf):
    """The places the player reads in the stretches that fill only up to this one's start (they run into it next): (offset, time) pairs."""
    with _lock:
        feeders = [w for w in _buffers.get(buf.key) or [] if w is not buf and w.limit_by is buf]
    return [tuple(place) for w in feeders for place in list(w.places)]


def _keep_from(buf, now=None, feeding=()):
    """The first byte a stretch must keep: BUFFER_KEEP_BEHIND_BYTES behind the slowest place the player read in it (or in a stretch that runs into it, `feeding`) within BUFFER_PLACE_SECONDS, if that place is no more than BUFFER_TRAIL_SECONDS of the file behind the farthest; called under buf.cond."""
    # WARNING: owner 2026-12-22 (send_logs74): tuned in the middle, the sound's place can start just before the picture's stretch; its own stretch fills up to the picture's, and the picture's keeps those bytes for it until the sound gets there.
    now = time.monotonic() if now is None else now
    trail = int(BUFFER_TRAIL_SECONDS * _bytes_per_second(buf))
    slowest = buf.taken
    for at, when in list(buf.places) + list(feeding):
        if now - when <= BUFFER_PLACE_SECONDS and buf.taken - trail <= at < slowest:
            slowest = at
    return slowest - BUFFER_KEEP_BEHIND_BYTES


def _mark_taken(buf, upto):
    """The player's connection took the buffer's bytes up to `upto`: they no longer count as held ahead, and the buffer may refill; the place it read at is remembered (_note_place)."""
    with buf.cond:
        now = time.monotonic()
        _note_place(buf, upto, now)
        buf.used_at = now
        if upto > buf.taken:
            buf.taken = upto
            buf.cond.notify_all()


def _put(out_queue, item, cancel):
    while not cancel.is_set():
        try:
            out_queue.put(item, timeout=WAIT_STEP_SECONDS)
            return
        except queue.Full:
            # WARNING: the normal end: the queue is full; this item waits for the next turn.
            continue


# ============================================================================
# SECTION: The loopback server
# ============================================================================


def _parse_range(header, size):
    """(start, end) inclusive for a Range header, None for no header, or False for an unsatisfiable one."""
    if not header:
        return None
    match = re.match(r"^\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*(?:,.*)?$", header)
    if not match:
        return None
    first, last = match.group(1), match.group(2)
    if first == "" and last == "":
        return None
    if first == "":
        count = int(last)
        if count <= 0:
            return False
        return (max(0, size - count), size - 1)
    start = int(first)
    end = int(last) if last != "" else size - 1
    if start >= size or start > end:
        return False
    return (start, min(end, size - 1))


_REASONS = {200: "OK", 206: "Partial Content", 404: "Not Found", 416: "Range Not Satisfiable", 400: "Bad Request", 500: "Internal Server Error"}


def _send_head(conn, status, headers):
    lines = ["HTTP/1.0 %d %s" % (status, _REASONS.get(status, "Status"))]
    lines.extend("%s: %s" % (k, v) for k, v in headers)
    lines.append("Connection: close")
    conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))


def _read_request(conn):
    """(method, target, headers) of one request, or None."""
    conn.settimeout(REQUEST_READ_TIMEOUT_SECONDS)
    raw = b""
    while b"\r\n\r\n" not in raw:
        chunk = conn.recv(4096)
        if not chunk:
            return None
        raw += chunk
        if len(raw) > REQUEST_HEADER_MAX_BYTES:
            return None
    head = raw.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
    parts = head[0].split(" ")
    if len(parts) < 2:
        return None
    headers = {}
    for line in head[1:]:
        if ":" in line:
            name, value = line.split(":", 1)
            headers[name.strip().lower()] = value.strip()
    return parts[0].upper(), parts[1], headers


def _handle_connection(conn):
    try:
        request = _read_request(conn)
        if request is None:
            _send_head(conn, 400, [("Content-Length", "0")])
            return
        method, target, headers = request
        if method not in ("GET", "HEAD"):
            _send_head(conn, 400, [("Content-Length", "0")])
            return
        _live_match = re.match(r"^/l/([0-9a-f]{16})(?:/.*)?$", target.split("?", 1)[0])
        if _live_match:
            _serve_live(conn, method == "HEAD", _live_match.group(1))
            return
        _serve(conn, method == "HEAD", target, headers)
    except (ConnectionError, socket.timeout):
        # WARNING: the player closes its connection whenever it seeks or changes file, and a player that sends nothing times out; both are the normal end of a request and write nothing.
        pass
    except (OSError, ValueError) as _swallowed_error:
        _log_swallowed("_handle_connection: answering the player", _swallowed_error)
    finally:
        try:
            conn.close()
        except OSError as _swallowed_error:
            _log_swallowed("_handle_connection: closing the player's connection", _swallowed_error)


def _serve(conn, head_only, target, request_headers):
    match = re.match(r"^/f/([0-9a-f]{16})(?:/.*)?$", target.split("?", 1)[0])
    with _lock:
        path = _tokens.get(match.group(1)) if match else None
    if not path:
        _send_head(conn, 404, [("Content-Length", "0")])
        return
    _t_in = time.monotonic()
    src = _source_for(path)
    cache_path = _cache_file(path)
    meta = _load_meta(cache_path) if cache_path else None
    # WARNING: owner 2026-11-16: a request whose size and time are already known and match the kept copy is answered at once; opening the share first (a second or more on a busy share) made every channel change wait before the player heard anything.
    if not (meta is not None and src.size is not None and meta[0] == src.size and meta[1] == src.mtime_ns):
        try:
            handle = src.acquire()
        except OSError as exc:
            _mark_failed(path, "open: %s" % exc, exc)
            _send_head(conn, 404, [("Content-Length", "0")])
            return
        src.release(handle, ok=True)
        if src.size is None or src.size <= 0:
            _mark_failed(path, "empty file")
            _send_head(conn, 404, [("Content-Length", "0")])
            return
        if cache_path and (meta is None or meta[0] != src.size or meta[1] != src.mtime_ns):
            # WARNING: owner logs 2026-12-19 (send_logs49, "every station showed up with a name but didnt have sound"): a song's kept copy is its first 7 MB and last 6 MB, about the whole song, and making it before the first answer kept Burnin' for You and Carry On My Wayward Son silent 9 to 12 s; a song has no index to find, so its first ask is answered at once from the song's buffer.
            meta = None if str(path).lower().endswith(AUDIO_EXTENSIONS) else ensure_index(path, source=src)
    size = src.size
    if size is None or size <= 0:
        _mark_failed(path, "empty file")
        _send_head(conn, 404, [("Content-Length", "0")])
        return
    rng = _parse_range(request_headers.get("range"), size)
    if rng is False:
        _send_head(conn, 416, [("Content-Range", "bytes */%d" % size), ("Content-Length", "0")])
        return
    if rng is None:
        start, end, status = 0, size - 1, 200
    else:
        (start, end), status = rng, 206
    head = [("Content-Type", _CONTENT_TYPES.get(ntpath.splitext(path)[1].lower(), "application/octet-stream")),
            ("Accept-Ranges", "bytes"), ("Content-Length", str(end - start + 1))]
    if status == 206:
        head.append(("Content-Range", "bytes %d-%d/%d" % (start, end, size)))
    _waited = time.monotonic() - _t_in
    if _waited >= SLOW_ANSWER_SECONDS:
        # WARNING: owner 2026-11-16: one line per slow answer (at most one per file each SLOW_WARN_REPEAT_SECONDS) so a slow tune names where it waited.
        _name = ntpath.basename(path)
        if time.monotonic() - _slow_warned.get(_name, -1e9) >= SLOW_WARN_REPEAT_SECONDS:
            if len(_slow_warned) > SLOW_WARN_FILES:
                _slow_warned.clear()
            _slow_warned[_name] = time.monotonic()
            log.warning("[SHARE RELAY] slow answer: %s waited %.1fs before the player heard anything (range %s)", _name, _waited, request_headers.get("range", "none"))
    _send_head(conn, status, head)
    if head_only:
        return
    _truth_add(path, requests=1)
    cancel = threading.Event()
    out_queue = queue.Queue(maxsize=HANDOFF_BLOCKS)
    stay = {"checks": 0}
    producer = threading.Thread(target=_produce, args=(src, cache_path, meta, start, end, out_queue, cancel, stay),
                                daemon=True, name="ShareRelayRead")
    producer.start()
    conn.settimeout(STALL_SECONDS)
    _upto = start
    try:
        while True:
            # WARNING: owner 2026-12-14 (send_logs30): a stopped player's last ask waited on for ever, so 8 s after the channel change its buffer read Flushed Away again for nobody while Free Guy was on screen; the wait looks every HANGUP_CHECK_SECONDS whether the player hung up and ends when it has.
            item, _quiet_since, _hung_up = None, time.monotonic(), False
            while True:
                try:
                    item = out_queue.get(timeout=HANGUP_CHECK_SECONDS)
                    break
                except queue.Empty:
                    if _player_hung_up(conn):
                        _hung_up = True
                        break
                    stay["checks"] += 1
                    if time.monotonic() - _quiet_since >= STALL_SECONDS:
                        break
            if _hung_up:
                log.info("[SHARE RELAY] %s: the player hung up while it waited for bytes at %d (a channel change stopped it); its ask is dropped and nothing more is read for it",
                         ntpath.basename(path), _upto)
                break
            if item is None and time.monotonic() - _quiet_since >= STALL_SECONDS:
                _mark_failed(path, "the share gave no data for %.0f s" % STALL_SECONDS, gone=True)
                break
            if item is None:
                break
            if isinstance(item, BaseException):
                _mark_failed(path, "read: %s" % item, item)
                break
            chunk = item[1]
            conn.sendall(chunk)
            if len(item) > 2:
                _mark_taken(item[2], item[3])
            if len(_served_at) > SERVED_AT_KEPT_FILES:
                _served_at.clear()
                _sent_upto.clear()
            _served_at[_key(path)] = time.monotonic()
            _upto += len(chunk)
            # WARNING: owner logs 2026-11-26 (send_logs70): the program counted only what the player read after its first picture, so the read-ahead it filled before it was lost and a streamed show read 2 s ahead for 16 minutes; the relay's own count of what it handed over is the show's real place.
            if _upto - start >= STREAM_MIN_BYTES:
                _sent_upto[_key(path)] = (_upto, time.monotonic())
    except ConnectionError:
        # WARNING: the player closing its connection part way through (a seek, a channel change) is the normal end of a request and writes nothing.
        pass
    except OSError as _swallowed_error:
        _log_swallowed("_serve: sending to the player", _swallowed_error)
    finally:
        cancel.set()
        try:
            while True:
                out_queue.get_nowait()
        except queue.Empty:
            # WARNING: the normal end: nothing was waiting in the queue; it is looked at again on the next pass.
            pass


class _Server:
    """A loopback listener: one thread accepts, one thread per connection serves."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(LISTEN_BACKLOG)
        self.server_address = self.sock.getsockname()

    def serve_forever(self):
        self.sock.settimeout(WAIT_STEP_SECONDS)
        last_reap = time.monotonic()
        while True:
            if time.monotonic() - last_reap >= IDLE_REAP_INTERVAL_SECONDS:
                last_reap = time.monotonic()
                _reap_idle_handles()
                _reap_buffers()
            try:
                conn, _addr = self.sock.accept()
            except socket.timeout:
                # WARNING: the normal end: nothing arrived within the wait; it is read again on the next pass.
                continue
            except OSError as exc:
                log.warning("[SHARE RELAY] the loopback address stopped taking connections; the next file opened starts it again: %s", exc)
                break
            threading.Thread(target=_handle_connection, args=(conn,), daemon=True, name="ShareRelayConn").start()


def _ensure_server_locked():
    global _server, _server_thread
    if _server is not None and _server_thread is not None and _server_thread.is_alive():
        return True
    try:
        _server = _Server()
    except OSError as exc:
        log.warning("[SHARE RELAY] could not open the loopback address: %s", exc)
        _server = None
        return False
    _server_thread = threading.Thread(target=_server.serve_forever, daemon=True, name="ShareRelay")
    _server_thread.start()
    # WARNING: the registered addresses name the old port after a restart, so they are dropped; one kept would point the player at a closed port.
    _tokens.clear()
    _token_of.clear()
    log.info("[SHARE RELAY] serving share files to the player at 127.0.0.1:%d", _server.server_address[1])
    return True
