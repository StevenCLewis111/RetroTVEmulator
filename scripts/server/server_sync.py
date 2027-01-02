"""Schedule-only server transport for Retro TV networking.

Owns: the length-prefixed JSON protocol, ScheduleBroadcaster (server) and
ScheduleClient (user).
Does not own: discovery (server_discovery.py) or slot file writing.

WARNING: the protocol sends channel/schedule JSON and, in "files" messages,
the library facts of the scheduled files (length, loudness, letterbox box and
where each file sits on one of the server's shared folders), with a channel
that has its watermark on, that one small image file, and in "captions"
messages the saved caption text of files (owner 2026-11-24: captions are made
once and shared, a User sends back what it captioned live). Media files,
ROMs, cores, BIOS files, and general application settings must never cross
this boundary; a User PC reads a file from one of the server's served
folders over the server's HTTP file server (server_http_files.py).
"""
from __future__ import annotations

import base64
import collections
import copy
import hashlib
import json
import logging
import os
import sys
import traceback
import select
import socket
import struct
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import uuid
import time
from typing import Callable, Mapping

import station_clock
from server_diagnostics import breadcrumb as _server_breadcrumb

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: Protocol constants & payload shaping
# ============================================================================
# WARNING: owner 2026-11-19: v2 has no login and no pairing (any computer on the home network that runs the program may watch); a computer of another version gets "outdated" and the other side never reads its messages.
PROTOCOL = "retro-tv-schedule-v2"
MAX_FRAME = 16 * 1024 * 1024
try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    log.warning("[FAILURE] server_sync: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


# WARNING: the fallback number below must match SERVER_SYNC_REPEAT_LOG_SECONDS in performance_governor.py; it is used only when that module fails to import.
SERVER_SYNC_REPEAT_LOG_SECONDS = _gov.SERVER_SYNC_REPEAT_LOG_SECONDS if _gov is not None else 60.0
# WARNING: the fallback number below must match SERVER_LINK_STEP_WARN_SECONDS in performance_governor.py; it is used only when that module fails to import.
SERVER_LINK_STEP_WARN_SECONDS = getattr(_gov, "SERVER_LINK_STEP_WARN_SECONDS", 10.0) if _gov is not None else 10.0
# WARNING: the fallback number below must match LINK_SEND_MIN_BYTES_PER_S in performance_governor.py; it is used only when that module fails to import.
LINK_SEND_MIN_BYTES_PER_S = _gov.LINK_SEND_MIN_BYTES_PER_S if _gov is not None else 262144
# WARNING: the fallback number below must match LINK_SEND_MIN_SECONDS in performance_governor.py; it is used only when that module fails to import.
LINK_SEND_MIN_SECONDS = _gov.LINK_SEND_MIN_SECONDS if _gov is not None else 8.0
_counted_lines = {}
_counted_lock = threading.Lock()


def _who_ended(error, wait_s=None):
    """Which side ended a link, in a few words, from the error it ended with."""
    # WARNING: owner 2026-12-24 (README 522su point 7): a connection line names the other computer and which side ended the link.
    if isinstance(error, ConnectionAbortedError):
        return "this PC ended it (Windows or a firewall here dropped the link)"
    if isinstance(error, ConnectionResetError):
        return "the other computer ended it (reset)"
    if isinstance(error, (socket.timeout, TimeoutError)):
        return "the other computer did not answer in %.0f s" % wait_s if wait_s else "the other computer did not answer in time"
    if isinstance(error, json.JSONDecodeError) or isinstance(error, ValueError):
        return "the other computer sent something that is not this program's message"
    if isinstance(error, ConnectionError):
        return "the other computer closed it"
    return "ended by %s" % type(error).__name__


def _log_counted(key, message, *args):
    """Writes a connection line the first time in SERVER_SYNC_REPEAT_LOG_SECONDS; the times it comes again meanwhile are counted and said with the next one written."""
    # WARNING: owner 2026-12-24 ("clean up all old heavy debugging you find"): send_logs86 held 976 "connection ended before its hello was read" lines in seven hours.
    now = time.monotonic()
    with _counted_lock:
        held = _counted_lines.get(key)
        if held is not None and now - held[0] < SERVER_SYNC_REPEAT_LOG_SECONDS:
            held[1] += 1
            return
        _counted_lines[key] = [now, 0]
        more = held[1] if held is not None else 0
    log.info(message + ("" if not more else " (and %d more like it in the %.0f s before)" % (more, now - held[0])), *args)


# WARNING: the fallback values below must match their names in performance_governor.py; they are used only when that module fails to import.
JOIN_ANSWER_S = _gov.SERVER_JOIN_ANSWER_S if _gov is not None else 5.0
SERVER_KEEPALIVE_S = _gov.SERVER_KEEPALIVE_S if _gov is not None else 5.0
CLIENT_READ_TIMEOUT_S = _gov.CLIENT_READ_TIMEOUT_S if _gov is not None else 15.0
SERVER_FILES_REFRESH_S = _gov.SERVER_FILES_REFRESH_S if _gov is not None else 30.0
SERVER_FILES_BATCH = _gov.SERVER_FILES_BATCH if _gov is not None else 300
SERVER_CLOCKS_REFRESH_S = _gov.SERVER_CLOCKS_REFRESH_S if _gov is not None else 5.0
SERVER_CLOCKS_RESEND_S = _gov.SERVER_CLOCKS_RESEND_S if _gov is not None else 10.0
CLIENT_RESYNC_MAX_PER_MIN = _gov.CLIENT_RESYNC_MAX_PER_MIN if _gov is not None else 3
SERVER_HUB_UPDATE_EVERY_S = getattr(_gov, "SERVER_HUB_UPDATE_EVERY_S", 5.0) if _gov is not None else 5.0
WATCHING_REPORT_S = _gov.WATCHING_REPORT_S if _gov is not None else 5.0
# WARNING: the fallbacks must match SERVER_CLOCK_CHECK_EVERY_SECONDS, SERVER_CLOCK_SAMPLES and SERVER_TIME_ASK_GAP_SECONDS in performance_governor.py; they are used only when that module fails to import.
TIME_CHECK_EVERY_S = getattr(_gov, "SERVER_CLOCK_CHECK_EVERY_SECONDS", 120.0) if _gov is not None else 120.0
TIME_ASKS_PER_CHECK = getattr(_gov, "SERVER_CLOCK_SAMPLES", 5) if _gov is not None else 5
# WARNING: the fallback number below must match SERVER_LISTEN_WAIT_SECONDS in performance_governor.py; it is used only when that module fails to import.
LISTEN_WAIT_S = getattr(_gov, "SERVER_LISTEN_WAIT_SECONDS", 0.25) if _gov is not None else 0.25
TIME_ASK_GAP_S = getattr(_gov, "SERVER_TIME_ASK_GAP_SECONDS", 0.2) if _gov is not None else 0.2
WATCHING_FRESH_S = _gov.WATCHING_FRESH_S if _gov is not None else 30.0
WATCHING_NEXT_FILES = _gov.WATCHING_NEXT_FILES if _gov is not None else 12
WATERMARK_SERVER_MAX_BYTES = _gov.WATERMARK_SERVER_MAX_BYTES if _gov is not None else 131072
SERVER_CAPTIONS_PUSH_S = _gov.SERVER_CAPTIONS_PUSH_S if _gov is not None else 300.0
SERVER_CAPTIONS_PER_MESSAGE = _gov.SERVER_CAPTIONS_PER_MESSAGE if _gov is not None else 10
# WARNING: the fallback numbers below must match SERVER_CAPTIONS_GAP_S and SERVER_CAPTIONS_TUNE_QUIET_S in performance_governor.py; they are used only when that module fails to import.
SERVER_CAPTIONS_GAP_S = getattr(_gov, "SERVER_CAPTIONS_GAP_S", 5.0) if _gov is not None else 5.0
SERVER_CAPTIONS_TUNE_QUIET_S = getattr(_gov, "SERVER_CAPTIONS_TUNE_QUIET_S", 15.0) if _gov is not None else 15.0
# WARNING: the fallback number below must match INDEX_WANT_MAX_KEYS in performance_governor.py; it is used only when that module fails to import.
INDEX_WANT_MAX_KEYS = getattr(_gov, "INDEX_WANT_MAX_KEYS", 40) if _gov is not None else 40
# WARNING: a copy is sent only when it fits one message once written out as text (MAX_FRAME); a bigger one (a long MP4's index) is answered as missing and the User reads it over HTTP itself.
INDEX_COPY_MAX_BYTES = (MAX_FRAME - 65536) * 3 // 4
# WARNING: the fallback number below must match INDEX_COPY_MAX_PARTS in performance_governor.py; it is used only when that module fails to import.
INDEX_COPY_MAX_PARTS = getattr(_gov, "INDEX_COPY_MAX_PARTS", 64) if _gov is not None else 64
# WARNING: the fallback number below must match INDEX_COPY_PART_BYTES in performance_governor.py; it is used only when that module fails to import.
INDEX_COPY_PART_BYTES = getattr(_gov, "INDEX_COPY_PART_BYTES", 1048576) if _gov is not None else 1048576


def _rewrite_remote(value, remote_id: str):
    """Rewrite every remote asset reference without damaging paired entries."""
    if isinstance(value, list):
        return [_rewrite_remote(item, remote_id) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _rewrite_remote(item, remote_id) for key, item in value.items()}
    for key in tuple(result):
        if key.endswith("_path_remote") or key == "remote_asset_id":
            result[key] = remote_id
    return result


# WARNING: besides the schedules, a channel's on/off switch and the few settings that decide how its schedule is read go to a User PC. Without "active" a User PC keeps its own switch, which is off for every channel but 05, so only channel 05 ever played; without "is_visualizer" a music channel is not played as one. Nothing else about a channel (names, effects, commercials, video settings) and nothing about games is sent.
SCHEDULE_FIELDS = ("schedules", "holiday_schedules")
# WARNING: owner 2026-11-12: the logs of two PCs on one server showed the same file on air at different points (the server PC's channel 05 cycle held 91794 s with commercials in it, the User PC rebuilt 77083 s with none), because whether commercials, intros and outros are inserted, and where, decides the length of every block and was not sent; they are sent now, with the marathon start, so every PC builds the same block.
# WARNING: owner 2026-12-21 ("the station names are not carrying over to the streaming computers tv guide for profiles"): the station name goes with each streamed channel.
STREAM_SETTING_FIELDS = ("active", "is_visualizer", "visualizer_style", "block_mode", "scheduling_mode",
                         "episode_order_mode", "pair_threshold_minutes", "commercials_enabled", "commercial_placement",
                         "intros_enabled", "outros_enabled", "marathon_anchor_epoch", "watermark_enabled", "watermark_position", "name")


# WARNING: owner 2026-11-10: every PC on a server must air the same thing at the same moment, so the server also sends where each channel's rotation stands (its start number, show positions and order, block starts, saved block lineup); without them each PC drew its own start number and built its own lineup. Keys that begin with "_" are this PC's own working flags and never leave it.
STREAM_STATE_FIELDS = ("playback_log", "holiday_playback_log")


def _shareable_state(value):
    """A copy of a channel's rotation state without the working flags (keys that begin with an underscore)."""
    if isinstance(value, Mapping):
        return {key: _shareable_state(item) for key, item in value.items()
                if not (isinstance(key, str) and key.startswith("_"))}
    if isinstance(value, list):
        return [_shareable_state(item) for item in value]
    return copy.deepcopy(value)


# WARNING: set by the program that runs the broadcaster (the app or the server service) to its WATERMARK folder; empty means only a channel's own remembered pick can be sent.
WATERMARK_ROOT = ""
# WARNING: owner 2026-12-15 ("you see all other image files it can use"): every picture type the screen can draw as a watermark (pygame's image loader); the Add button's picker lists exactly these.
WATERMARK_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tga", ".tif", ".tiff")


def watermark_file_for(channel_key: str, picked: str, root: str):
    """Returns (path, kind) for the watermark a channel shows, kind being "picked", "folder", "default" or "" (nothing): the image picked with the Add button (while its file exists; the older default path stored by default is not a pick); else the first image, by name, in the channel's own folder (WATERMARK/Channel NN); else the one default, root/default/watermark.png (the older root/watermark.png is used when it is the only one)."""
    # WARNING: owner 2026-11-17: the one rule for every channel on this PC and on the server; a pick made in the app always wins over files put into the folder later.
    root = str(root or "")
    default = os.path.join(root, "default", "watermark.png") if root else ""
    legacy = os.path.join(root, "watermark.png") if root else ""
    picked = str(picked or "")
    if picked and os.path.isfile(picked):
        # WARNING: the older default path was stored in every channel's record by default, so it is not a pick; the new default path is stored only when the Add button picked it.
        if not legacy or os.path.normcase(os.path.abspath(picked)) != os.path.normcase(os.path.abspath(legacy)):
            return picked, ("default" if default and os.path.normcase(os.path.abspath(picked)) == os.path.normcase(os.path.abspath(default)) else "picked")
    if root:
        try:
            wanted = ("channel " + str(channel_key).zfill(2)).lower()
            for entry in sorted(os.listdir(root), key=str.lower):
                folder = os.path.join(root, entry)
                if entry.lower() == wanted and os.path.isdir(folder):
                    images = sorted((n for n in os.listdir(folder) if os.path.splitext(n)[1].lower() in WATERMARK_IMAGE_EXTS
                                     and os.path.isfile(os.path.join(folder, n))), key=str.lower)
                    if images:
                        return os.path.join(folder, images[0]), "folder"
        except OSError as exc:
            log.warning("[WATERMARK] could not list %s: %s", root, exc)
        if os.path.isfile(default):
            return default, "default"
        if os.path.isfile(legacy):
            return legacy, "default"
    return "", ""


_watermark_images = {}


def _watermark_image(channel_key: str, channel: Mapping):
    """The small watermark image of a channel whose watermark is on, as {"name", "sha", "b64"}, or None; read from the server's own disk once per file change, and left out (with a log line) when it is missing or bigger than WATERMARK_SERVER_MAX_BYTES."""
    if not channel.get("watermark_enabled", False):
        return None
    path, kind = watermark_file_for(channel_key, channel.get("watermark_path", ""), WATERMARK_ROOT)
    if not path:
        _wm_missing = ("none", channel_key)
        if _watermark_images.get(_wm_missing) is None:
            _watermark_images[_wm_missing] = True
            log.warning("[WATERMARK] channel %s: the watermark is on but this computer has no picked image, no image in the channel's folder and no default; the channel goes out with none", channel_key)
        return None
    try:
        stat = os.stat(path)
        stamp = (stat.st_size, stat.st_mtime_ns)
        held = _watermark_images.get(path)
        if held is not None and held[0] == stamp:
            return held[1]
        if stat.st_size > WATERMARK_SERVER_MAX_BYTES:
            log.warning("[WATERMARK] channel %s: %s is %d bytes, more than the %d a server sends; the channel goes out with no watermark image",
                        channel_key, os.path.basename(path), stat.st_size, WATERMARK_SERVER_MAX_BYTES)
            image = None
        else:
            with open(path, "rb") as fh:
                data = fh.read()
            # WARNING: owner 2026-11-17: the project's default watermark is WATERMARK/default/watermark.png; an image picked or put in the channel's own folder is the channel creator's, and "is_default" tells a User PC which of the two it is getting.
            _is_default = kind == "default"
            image = {"name": os.path.basename(path), "sha": hashlib.sha1(data).hexdigest()[:16],
                     "b64": base64.b64encode(data).decode("ascii"), "is_default": _is_default}
            log.info("[WATERMARK] channel %s: sending %s (%d bytes, %s, %s) with the channel", channel_key, image["name"], len(data), image["sha"],
                     "the default watermark" if _is_default else "picked for this channel")
        _watermark_images[path] = (stamp, image)
        return image
    except OSError as exc:
        if _watermark_images.get(path, (None, 1))[0] != "missing":
            log.warning("[WATERMARK] channel %s: the watermark image %s cannot be read on the server: %s", channel_key, path, exc)
        _watermark_images[path] = ("missing", None)
        return None


def sanitize_channels(channels: Mapping, remote_id: str = "") -> dict:
    """Return the channel schedule data, the few settings that decide how it plays and where its rotation stands; never anything else about a channel, and never games."""
    safe = {}
    for key, channel in dict(channels or {}).items():
        if not isinstance(channel, Mapping):
            continue
        safe[str(key)] = {
            field: copy.deepcopy(channel[field])
            for field in SCHEDULE_FIELDS + STREAM_SETTING_FIELDS
            if field in channel
        }
        for field in STREAM_STATE_FIELDS:
            if isinstance(channel.get(field), Mapping):
                safe[str(key)][field] = _shareable_state(channel[field])
        _image = _watermark_image(str(key), channel)
        if _image is not None:
            safe[str(key)]["watermark_image"] = _image
    if remote_id:
        safe = _rewrite_remote(safe, remote_id)
    return safe


def sanitize_playback(playback) -> dict:
    """Do not transmit video/playback settings through the schedule server."""
    return {}


def local_utc_offset_s() -> int:
    """This computer's zone, in seconds east of UTC, right now (daylight time included)."""
    return int(time.localtime().tm_gmtoff)


SERVER_ID_FILE = "server_id.txt"


def server_id_for_slot(slot_path: str) -> str:
    """The unique ID of the server whose channel file is slot_path, kept beside it; made once, and gone with the folder when the server is removed, so a server made again under the same name has a new one."""
    folder = os.path.dirname(os.path.abspath(slot_path))
    id_path = os.path.join(folder, SERVER_ID_FILE)
    try:
        with open(id_path, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
        if value:
            return value
    except FileNotFoundError:
        # WARNING: the normal end: no device id has been saved yet; a new one is made.
        pass
    except OSError as caught_error:
        _log_swallowed("server_sync: reading the saved device id", caught_error)
    value = uuid.uuid4().hex
    try:
        with open(id_path, "w", encoding="utf-8") as fh:
            fh.write(value)
    except OSError as exc:
        log.warning("[SERVER DIAG] could not write the server ID %s: %s", id_path, exc)
    return value


def build_schedule_message(slot_id: str, channels: Mapping, revision: int,
                           remote_id: str = "", playback=None, server_id: str = "") -> dict:
    return {
        "server_id": str(server_id or ""),
        "clock": {"utc_offset_s": local_utc_offset_s()},
        "playback": sanitize_playback(playback),
        "protocol": PROTOCOL,
        "type": "schedule",
        "slot_id": str(slot_id),
        "revision": int(revision),
        "channels": sanitize_channels(channels, remote_id),
    }


def files_digest(entries) -> str:
    """The fingerprint of a list of file entries; the server and every User compute it the same way, so a User can tell its list is the server's."""
    return hashlib.sha1(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _entry_order(entry) -> str:
    return str(entry.get("p", "")).lower()


# ============================================================================
# SECTION: Wire framing
# ============================================================================


def _send_message(sock: socket.socket, message: dict) -> None:
    payload = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_FRAME:
        raise ValueError("schedule payload is too large")
    frame = struct.pack("!I", len(payload)) + payload
    # WARNING: owner 2026-12-25 (send_logs93, 03:47:57: part 3 of 14 of an index copy, about 1.4 MB, had the link's 2 s and the User was dropped): the time limit covers the whole message, so a big one gets the time it needs at LINK_SEND_MIN_BYTES_PER_S.
    limit = sock.gettimeout()
    need = max(LINK_SEND_MIN_SECONDS, len(frame) / float(max(1, LINK_SEND_MIN_BYTES_PER_S)))
    if limit is None or need <= limit:
        sock.sendall(frame)
        return
    sock.settimeout(need)
    try:
        sock.sendall(frame)
    finally:
        sock.settimeout(limit)


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks = []
    while size:
        chunk = sock.recv(size)
        if not chunk:
            raise ConnectionError("peer disconnected")
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def recv_message(sock: socket.socket) -> dict:
    length = struct.unpack("!I", _recv_exact(sock, 4))[0]
    if length <= 0 or length > MAX_FRAME:
        raise ValueError("invalid schedule frame")
    return _read_payload(_recv_exact(sock, length))


def _read_payload(payload) -> dict:
    message = json.loads(bytes(payload).decode("utf-8"))
    if message.get("protocol") != PROTOCOL:
        raise ValueError("unsupported schedule protocol")
    return message


def _take_whole_messages(held: bytearray) -> list:
    """The messages that have fully arrived in the bytes held for one link, oldest first; they are taken out of it and the start of one still on its way stays."""
    whole = []
    while len(held) >= 4:
        length = struct.unpack("!I", held[:4])[0]
        if length <= 0 or length > MAX_FRAME:
            raise ValueError("invalid schedule frame")
        if len(held) < 4 + length:
            break
        whole.append(_read_payload(held[4:4 + length]))
        del held[:4 + length]
    return whole


# ============================================================================
# SECTION: Broadcaster (server side)
# ============================================================================


def _clock_shape(clocks):
    """The channel clocks without the seconds before each show starts or ends, which change every moment: what a User needs sent again only when it changes."""
    out = {}
    for channel, clock in clocks.items():
        shows = [clock.get("now") or {}] + list(clock.get("next") or [])
        out[channel] = [{k: v for k, v in show.items() if k not in ("starts_in", "remaining")} for show in shows]
        # WARNING: owner 2026-11-26: the scan progress rides with the clocks, so a User's load bar moves when the server's does.
        if isinstance(clock, dict) and clock.get("scan") is not None:
            out[channel].append({"scan": list(clock.get("scan"))})
    return out


class ScheduleBroadcaster:
    """Polls slot files and pushes changed schedules to subscribed clients."""
    def __init__(self, slots: Callable[[], Mapping[str, str]], *, host="0.0.0.0",
                 port=47532, poll_interval=0.5, remote_id="", playback_provider=None,
                 files_provider=None, clock_provider=None, captions=None, on_slot_changed=None, rows_provider=None, index_provider=None):
        self.slots = slots
        # WARNING: rows_provider(slot_id, channels) -> (digest, {channel: [row]}): the profile's schedule as this server's HUB holds it, sent to the Users watching the slot (owner 2026-11-24: "everything goes through the HUB").
        self.rows_provider = rows_provider
        self._rows_digest_sent = {}
        self._pending_rows_clients = set()
        # WARNING: on_slot_changed(slot_id): told when a profile's file changed on disk (the service plans that profile's schedule again).
        self.on_slot_changed = on_slot_changed
        # WARNING: captions: the saved_captions module of this server (held, read, add); None shares no captions.
        self.captions = captions
        # WARNING: index_provider(content key) -> the kept header and index copy of that video, made from this server's own drive (bytes), or None; owner 2026-11-27: "do the server build it change".
        self.index_provider = index_provider
        self._index_queue = []
        # WARNING: owner 2026-12-25 (send_logs95, 03:49:52 and 06:47:54: a copy of 14 parts held the link loop 10 to 14 s): a copy in parts goes one part a pass (_index_sending), so the keep-alive and the rest go on between its parts.
        self._index_sending = None
        self._captions_sent = None
        # WARNING: owner 2026-12-27 ("should probably fix this to where it does not update the computer it took the captions from in that case. no point if its the same captions"): {(User, content key): the server's copy as it stood once it took that User's captions and held nothing the User lacks}; the push leaves that User out until the copy changes again.
        self._captions_given = {}
        self._captions_pushed_at = -1e9
        self._captions_queue = []
        self._captions_last_sent = {}
        self._tuned_at = {}
        # WARNING: owner 2026-12-14: on_user_tuned() is called each time a User reports a new channel, so the server's scans pause while it settles; set by the service.
        self.on_user_tuned = None
        self._live_caption_keys = {}
        # WARNING: The profile each connected computer said it watches (None: every profile); a message about one profile goes only to the computers watching it.
        self._slot_of = {}
        # WARNING: files_provider(channels) -> list of file entries (server_files.py); None sends no file facts.
        self.files_provider = files_provider
        self._files_digest = {}
        self._files_checked = {}
        self._files_entries = {}
        # WARNING: owner 2026-12-25 (send_logs93: "did you ever figure out why it was disconnecting so much"): the file list is read on its own thread; _files_building holds the profiles being read, _files_built the lists read and not yet taken by the link loop.
        self._files_building = set()
        self._files_built = {}
        self._pending_files_clients = set()
        # WARNING: owner 2026-11-27: "i dont want unnecessary transfer of information"; the digest of the file list each User said it already holds when it joined, so a User holding the current list is told so in one short message instead of being sent all of it again.
        self._client_has_files = {}
        self._peer_of = {}
        # WARNING: clock_provider(channels, slot_id) -> {channel: {"now": ..., "next": [...]}} (server_clock.ChannelClocks); None sends no clocks.
        self.clock_provider = clock_provider
        self._clocks_sent_at = {}
        self._clocks_shape = {}
        self._clocks_broadcast_at = {}
        self._pending_clock_clients = set()
        self.playback_provider = playback_provider
        self.host, self.port = host, int(port)
        self.poll_interval = float(poll_interval)
        self.remote_id = remote_id
        self._stop = threading.Event()
        self._thread = None
        self._clients = set()
        # WARNING: a client that connects after the first poll still needs the current snapshot even when the slot has not changed. Kept separate from _last_payloads so late User connections get served without a server-side edit.
        self._pending_snapshot_clients = set()
        self._lock = threading.Lock()
        self._revisions = {}
        self._last_payloads = {}
        self._last_playback_keys = {}
        self._last_plan_keys = {}
        self._slot_cache = {}
        self._last_ping = 0.0
        self._last_update_beat = -1e9
        # WARNING: {client socket: (slot id or None, channel, monotonic time reported, [files of that channel the User named, on air first])}
        self._watching = {}
        # WARNING: what the Users sent and the loop has not handled yet, oldest first: (client, message) or (client, the error that ended its link), put there by _listen.
        self._heard = collections.deque()
        self._heard_one = threading.Event()
        self._link_ended = set()
        # WARNING: one lock a User: the loop and _listen both send to it, and one message is never written in the middle of another.
        self._send_locks = {}
        self._ears = None
        # WARNING: the bytes of each User's next message that have arrived so far; only _listen touches it.
        self._arrived = {}

    def _send_lock_of(self, client):
        with self._lock:
            held = self._send_locks.get(client)
            if held is None:
                for gone in [c for c in self._send_locks if c not in self._clients]:
                    del self._send_locks[gone]
                held = self._send_locks[client] = threading.Lock()
            return held

    def _send_to(self, client, message):
        """Sends one message to a User, never in the middle of another."""
        with self._send_lock_of(client):
            _send_message(client, message)

    def _listen(self):
        """Its own thread: reads what the Users send the moment it arrives. A question for the time is answered here at once; everything else waits in _heard for the link's loop."""
        # WARNING: owner 2026-12-31 (send_logs122 and 123: "the server taking 2 to 4 secs to answer"): the loop that sends the file lists, clocks, rows, captions and index copies also read the Users' questions, so a question for the time waited until what it was sending was done.
        while not self._stop.is_set():
            with self._lock:
                self._link_ended &= self._clients
                clients = [c for c in self._clients if c not in self._link_ended]
            for gone in [c for c in self._arrived if c not in clients]:
                del self._arrived[gone]
            if not clients:
                self._stop.wait(LISTEN_WAIT_S)
                continue
            try:
                ready, _w, _x = select.select(clients, [], [], LISTEN_WAIT_S)
            except (OSError, ValueError):
                # WARNING: the normal end: a link was closed while it was waited on; the next pass has the ones still open.
                self._stop.wait(LISTEN_WAIT_S / 10.0)
                continue
            for client in ready:
                # WARNING: owner 2026-12-31 (send_logs124 and 125: "invalid schedule frame", the link dropped and everything sent again): a message that came in two halves more than 2 s apart lost its first half to the read's time limit, and the rest was read as a new message; what has arrived is kept until the whole message is here.
                try:
                    data = client.recv(65536)
                    if not data:
                        raise ConnectionError("peer disconnected")
                    held = self._arrived.setdefault(client, bytearray())
                    held += data
                    messages = _take_whole_messages(held)
                except socket.timeout:
                    # WARNING: the normal end: nothing was there after all; it is read again on the next pass.
                    continue
                except (OSError, ConnectionError, ValueError, json.JSONDecodeError) as read_error:
                    self._link_ended.add(client)
                    messages = [read_error]
                for message in messages:
                    if isinstance(message, dict) and message.get("type") == "time_ask":
                        self._answer_time(client, message, station_clock.now_epoch())
                        continue
                    self._heard.append((client, message))
                    self._heard_one.set()

    def start(self):
        if self._thread and self._thread.is_alive(): return
        self._stop.clear()
        self._thread = job_manager.thread("retro-tv-schedule-server", self._run, lane="server", loop=True)
        self._thread.start()
        if getattr(self, "_step_watch", None) is None or not self._step_watch.is_alive():
            self._step_watch = job_manager.thread("retro-tv-schedule-watch", self._watch_steps, lane="server", loop=True)
            self._step_watch.start()
        if self._ears is None or not self._ears.is_alive():
            self._ears = job_manager.thread("retro-tv-schedule-ears", self._listen, lane="server", loop=True)
            self._ears.start()

    def _step(self, name):
        """Marks the step the schedule link's loop is on now (None while it waits between passes); a step that ran SERVER_LINK_STEP_WARN_SECONDS or more writes its whole time when it ends."""
        now = time.monotonic()
        held = getattr(self, "_step_now", None)
        self._step_now = None if name is None else (name, now)
        if held is not None and now - held[1] >= SERVER_LINK_STEP_WARN_SECONDS:
            log.warning("[SERVER LINK STEP] '%s' took %.0f s; no link was taken and no keep-alive sent meanwhile", held[0], now - held[1])

    def _watch_steps(self):
        """Every second: when the loop has been on one step SERVER_LINK_STEP_WARN_SECONDS or more, writes once which step and where in the code it is waiting."""
        # WARNING: owner 2026-12-24 (send_logs86 and 88: the User's link timed out about every 5 minutes and reconnected for 3 to 4 minutes): the schedule link's one loop takes new links, sends every message and the keep-alive, so a step that holds it holds them all; this names the step and the code it waits in.
        warned = None
        while not self._stop.is_set():
            self._stop.wait(_wait_s("WAIT_SERVER_SYNC_WATCH_STEPS_WAIT", 1.0))
            held = getattr(self, "_step_now", None)
            if held is None or held is warned or time.monotonic() - held[1] < SERVER_LINK_STEP_WARN_SECONDS:
                continue
            warned = held
            where = "unknown"
            try:
                frame = sys._current_frames().get(self._thread.ident) if self._thread is not None else None
                if frame is not None:
                    where = " < ".join("%s:%d %s" % (os.path.basename(f.filename), f.lineno, f.name) for f in reversed(traceback.extract_stack(frame)[-6:]))
            except Exception as stack_error:
                _log_swallowed("server_sync: reading where the schedule link's loop waits", stack_error)
            log.warning("[SERVER LINK STEP] the schedule link's loop has been on '%s' for %.0f s; it waits in %s", held[0], time.monotonic() - held[1], where)

    def stop(self):
        self._stop.set()
        with self._lock:
            clients = list(self._clients)
            self._clients.clear()
            self._slot_of.clear()
            self._pending_snapshot_clients.clear()
            self._pending_files_clients.clear()
            self._pending_clock_clients.clear()
        for client in clients:
            try: client.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                # WARNING: the normal end: the link was already closed.
                pass
            try: client.close()
            except (OSError, ValueError):
                # WARNING: the normal end: the link was already closed.
                pass
        self._heard_one.set()
        if self._thread: self._thread.join(timeout=_wait_s("WAIT_SERVER_SYNC_STOP_TIMEOUT", 2.0))
        self._thread = None

    def watching(self, slot_id=None):
        """The channels Users reported watching within the last WATCHING_FRESH_S seconds, as a set of channel strings; limited to one slot when slot_id is given (a report with no slot counts for every slot)."""
        now = time.monotonic()
        found = set()
        with self._lock:
            for reported_slot, channel, at, _next in self._watching.values():
                if now - at > WATCHING_FRESH_S:
                    continue
                if slot_id is None or reported_slot in (None, "", str(slot_id)):
                    found.add(channel)
        return found

    def watching_next(self, slot_id=None):
        """[(channel, [server file paths])] the watching Users named within the last WATCHING_FRESH_S seconds: the show on air, the next shows and the files their schedule waits to have measured; limited to one slot when slot_id is given."""
        now = time.monotonic()
        found = []
        with self._lock:
            for reported_slot, channel, at, files in self._watching.values():
                if files and now - at <= WATCHING_FRESH_S and (slot_id is None or reported_slot in (None, "", str(slot_id))):
                    found.append((channel, list(files)))
        return found

    def _read_watching(self):
        """Takes in what the Users have sent (_listen reads it); never blocks and never drops a client for anything but a closed connection."""
        while self._heard:
            client, message = self._heard.popleft()
            with self._lock:
                if client not in self._clients:
                    continue
            if isinstance(message, Exception):
                read_error = message
                _peer = self._peer_of.get(client, "unknown")
                _log_counted(("read ended", _peer, type(read_error).__name__), "[SERVER DIAG] the schedule link from %s ended or sent something unreadable; it is dropped: %s (%s: %s)",
                             _peer, _who_ended(read_error), type(read_error).__name__, read_error)
                with self._lock:
                    self._clients.discard(client)
                    self._slot_of.pop(client, None)
                    self._peer_of.pop(client, None)
                    self._pending_snapshot_clients.discard(client)
                    self._pending_files_clients.discard(client)
                    self._client_has_files.pop(client, None)
                    self._pending_clock_clients.discard(client)
                    self._pending_rows_clients.discard(client)
                    self._watching.pop(client, None)
                    self._live_caption_keys.pop(client, None)
                    for _given in [g for g in self._captions_given if g[0] is client]:
                        del self._captions_given[_given]
                try: client.close()
                except OSError:
                    # WARNING: the normal end: the link was already closed.
                    pass
                continue
            if message.get("type") == "captions_have":
                self._take_captions_have(client, message)
                continue
            if message.get("type") == "captions_put":
                self._take_captions_put(client, message)
                continue
            if message.get("type") == "index_want":
                with self._lock:
                    for key in [str(k) for k in (message.get("keys") or []) if isinstance(k, str) and k][:INDEX_WANT_MAX_KEYS]:
                        if (client, key) not in self._index_queue:
                            self._index_queue.append((client, key))
                continue
            if message.get("type") == "resync":
                log.info("[SERVER SYNC] a User asked for the whole file list again (slot %s)", message.get("slot_id"))
                with self._lock:
                    self._pending_files_clients.add(client)
                continue
            if message.get("type") == "watching" and str(message.get("channel", "")).isdigit():
                slot = message.get("slot_id")
                files = message.get("next")
                files = [f for f in files if isinstance(f, str) and f][:WATCHING_NEXT_FILES] if isinstance(files, list) else []
                live = message.get("live_captions")
                _tuned = False
                with self._lock:
                    _before = self._watching.get(client)
                    if _before is None or _before[1] != str(message["channel"]).zfill(2):
                        self._tuned_at[client] = time.monotonic()
                        _tuned = True
                    self._watching[client] = (None if slot in (None, "") else str(slot),
                                              str(message["channel"]).zfill(2), time.monotonic(), files)
                    self._live_caption_keys[client] = (time.monotonic(), [str(k) for k in live if isinstance(k, str) and k][:WATCHING_NEXT_FILES]
                                                       if isinstance(live, list) else [])
                if _tuned and self.on_user_tuned is not None:
                    try:
                        self.on_user_tuned()
                    except Exception as tuned_error:
                        log.warning("[SERVER SYNC] the server's scans could not be paused for a User's channel change: %s", tuned_error)

    def _answer_time(self, client, message, read_at):
        """Answers a User's question for the server's time at once: the User's own send time back, the server's time when the question was read and when the answer goes out."""
        # WARNING: owner 2026-12-13 ("why would you have started with my very accurate clock being a prediction ... instead of an accurate read of the clock"): the ping's time was taken when the User got round to reading it, seconds late behind a big schedule message; a question timed at both ends lets the time on the way cancel out.
        try:
            with self._send_lock_of(client):
                # WARNING: the time it goes out is read once the User's link is free, so a wait for another message to finish counts as the server's own time, not as time on the way.
                _send_message(client, {"protocol": PROTOCOL, "type": "time_answer", "t0": message.get("t0"),
                                       "t1": read_at, "t2": station_clock.now_epoch()})
        except (OSError, ConnectionError, ValueError) as send_error:
            _log_swallowed("server_sync: answering a User's question for the time", send_error)

    def _wait_answering(self, seconds):
        """The pause between two passes of the loop, during which a User's message is handled the moment it arrives instead of at the next pass."""
        end = time.monotonic() + float(seconds)
        while not self._stop.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return
            if self._heard_one.wait(left):
                self._heard_one.clear()
                self._read_watching()

    def live_caption_keys(self):
        """The content keys of the files the watching Users are captioning live right now (reported within WATCHING_FRESH_S seconds); the server's caption scan leaves them to those Users."""
        now = time.monotonic()
        with self._lock:
            return {key for at, keys in self._live_caption_keys.values() if now - at <= WATCHING_FRESH_S for key in keys}

    def _take_captions_have(self, client, message):
        """A User said which saved captions it holds ({content key: seconds covered}) when it connected: every file this server holds more of is queued for that User."""
        if self.captions is None:
            return
        have = message.get("keys")
        have = have if isinstance(have, dict) else {}
        try:
            mine = self.captions.held()
        except Exception as exc:
            log.warning("[SERVER CAPTIONS] the saved captions could not be listed: %s", exc)
            return
        # WARNING: owner 2026-11-24: copies are compared by graded seconds (saved_captions.graded_seconds), so a User whose copy was made in Lite gets the server's better copy of the same stretch.
        wanted = [key for key, info in mine.items() if info[3] > float(have.get(key) or 0) + 1.0]
        with self._lock:
            self._captions_queue.extend((client, key) for key in wanted)
        log.info("[SERVER CAPTIONS] a User holds %d saved caption file(s); %d of this server's %d are sent to it", len(have), len(wanted), len(mine))

    def _take_captions_put(self, client, message):
        """A User sent what it captioned live: each file is saved where this server holds nothing yet for that stretch or holds it at a lower grade (between copies of the same grade the first wins, a later one changes nothing); the next push passes it on to the other Users."""
        if self.captions is None:
            return
        taken = {}
        for item in (message.get("items") or [])[:SERVER_CAPTIONS_PER_MESSAGE]:
            try:
                if self.captions.add_item(item, "user"):
                    taken[str(item["key"])] = sum((float(b) - float(a)) * float(g) for a, b, g in (item.get("grades") or []))
            except (KeyError, TypeError, ValueError) as exc:
                log.warning("[SERVER CAPTIONS] a User's captions could not be read: %s", exc)
        if not taken:
            return
        try:
            mine = self.captions.held(refresh=True)
        except Exception as exc:
            log.warning("[SERVER CAPTIONS] the saved captions could not be listed: %s", exc)
            mine = {}
        given = 0
        with self._lock:
            for key, sent in taken.items():
                # WARNING: graded seconds as captions_have compares them: a copy no better than the one the User sent holds nothing that User lacks.
                if key in mine and mine[key][3] <= sent + 1.0:
                    self._captions_given[(client, key)] = mine[key]
                    given += 1
        log.info("[SERVER CAPTIONS] kept %d file(s) of captions a User made live; %d of them are not sent back to that User (the server's copy holds nothing more)", len(taken), given)

    def _send_index_copy(self):
        """Sends one asked-for kept copy per pass, to the User that asked, whole: in numbered parts when it is bigger than one message; one it cannot make is answered as missing, so the User reads it over HTTP itself."""
        if self.index_provider is None:
            return
        if self._index_sending is not None:
            self._send_index_part()
            return
        # WARNING: owner 2026-12-15 (send_logs40: while the User changed channels the server held every copy for minutes, so each change read the start of its file from the server): a copy is what makes a change quick, so it is never held for a channel change; it goes in small parts that never fill the link.
        with self._lock:
            if not self._index_queue:
                return
            client, key = self._index_queue.pop(0)
            alive = client in self._clients
        if not alive:
            return
        started = time.monotonic()
        try:
            data = self.index_provider(key)
        except Exception as exc:
            log.warning("[STREAM INDEX] the copy of %s could not be made here: %s", key, exc)
            data = None
        message = {"protocol": PROTOCOL, "type": "index_copy", "key": key}
        # WARNING: owner 2026-12-15 (B, send_logs38 and 39: Shang-Chi, Cat Ballou and Lilo And Stitch read the 4 MB past their header from the server at every change, because their copy went without them): a copy bigger than one message goes whole, in numbered parts the User puts back together.
        if data and len(data) > INDEX_COPY_PART_BYTES:
            parts = -(-len(data) // INDEX_COPY_PART_BYTES)
            if parts > INDEX_COPY_MAX_PARTS:
                log.warning("[STREAM INDEX] %s: the copy is %.1f MB, more than %d parts; the User is told there is no copy and reads it itself", key, len(data) / 1048576.0, INDEX_COPY_MAX_PARTS)
                data = None
            else:
                self._index_sending = {"client": client, "key": key, "data": data, "message": message, "parts": parts, "next": 0, "started": started}
                self._send_index_part()
                return
        if data:
            message["data"] = base64.b64encode(data).decode("ascii")
        else:
            message["missing"] = True
        if self._broadcast(message, [client]):
            log.info("[STREAM INDEX] %s: %s to a User in %.1f s", key, "%.1f MB sent" % (len(data) / 1048576.0) if data else "no copy could be made, the User reads it itself", time.monotonic() - started)

    def _send_index_part(self):
        """Sends the next part of the copy being sent (_index_sending) to the User that asked; the copy is let go when its last part went, the User left, or a part could not be sent (the User asks again)."""
        job = self._index_sending
        with self._lock:
            alive = job["client"] in self._clients
        if not alive:
            log.info("[STREAM INDEX] %s: the User left after %d of %d parts; the rest is not sent", job["key"], job["next"], job["parts"])
            self._index_sending = None
            return
        number = job["next"]
        chunk = job["data"][number * INDEX_COPY_PART_BYTES:(number + 1) * INDEX_COPY_PART_BYTES]
        piece = dict(job["message"], part=number, parts=job["parts"], total=len(job["data"]), data=base64.b64encode(chunk).decode("ascii"))
        if not self._broadcast(piece, [job["client"]]):
            log.warning("[STREAM INDEX] %s: part %d of %d could not be sent; the User asks again", job["key"], number + 1, job["parts"])
            self._index_sending = None
            return
        job["next"] = number + 1
        if job["next"] >= job["parts"]:
            log.info("[STREAM INDEX] %s: %.1f MB sent whole to a User in %d parts in %.1f s", job["key"], len(job["data"]) / 1048576.0, job["parts"], time.monotonic() - job["started"])
            self._index_sending = None

    def _captions_item(self, key):
        return self.captions.item_for(key)

    def _send_captions(self):
        """Once every SERVER_CAPTIONS_PUSH_S seconds the files whose saved captions grew since the last push are queued for every User; one message of at most SERVER_CAPTIONS_PER_MESSAGE files goes out per call, to one User that had none for SERVER_CAPTIONS_GAP_S and did not change channel in the last SERVER_CAPTIONS_TUNE_QUIET_S, so a big batch is spread out and never lands on a tune."""
        if self.captions is None:
            return
        now = time.monotonic()
        if now - self._captions_pushed_at >= SERVER_CAPTIONS_PUSH_S:
            self._captions_pushed_at = now
            try:
                mine = self.captions.held(refresh=True)
            except Exception as exc:
                log.warning("[SERVER CAPTIONS] the saved captions could not be listed: %s", exc)
                mine = {}
            # WARNING: the first look only notes what is held: a User gets what it lacks when it connects (captions_have), so only what changed after that look is pushed to everyone.
            if self._captions_sent is not None:
                changed = [key for key, info in mine.items() if self._captions_sent.get(key) != info]
                if changed:
                    with self._lock:
                        clients = list(self._clients)
                        _queued = [(client, key) for client in clients for key in changed if self._captions_given.get((client, key)) != mine[key]]
                        self._captions_queue.extend(_queued)
                    log.info("[SERVER CAPTIONS] %d file(s) of new saved captions are sent to %d User(s); %d copy(ies) left out where the User they came from holds them already",
                             len(changed), len({c for c, _k in _queued}), len(clients) * len(changed) - len(_queued))
            self._captions_sent = dict(mine)
        with self._lock:
            if not self._captions_queue:
                return
            # WARNING: owner 2026-12-01: "this should already have a low priority, wait its turn, every 10 finished captions so that it dont interrupt" (send_logs5: 793 files went to a User during its first channel changes); a User gets SERVER_CAPTIONS_PER_MESSAGE files at most every SERVER_CAPTIONS_GAP_S seconds, and none for SERVER_CAPTIONS_TUNE_QUIET_S after it changed channel.
            ready = [c for c, _key in self._captions_queue
                     if now - self._captions_last_sent.get(c, -1e9) >= SERVER_CAPTIONS_GAP_S and now - self._tuned_at.get(c, -1e9) >= SERVER_CAPTIONS_TUNE_QUIET_S]
            if not ready:
                return
            client = ready[0]
            self._captions_last_sent[client] = now
            keys = [key for c, key in self._captions_queue if c is client][:SERVER_CAPTIONS_PER_MESSAGE]
            taken = set(keys)
            self._captions_queue = [(c, key) for c, key in self._captions_queue if not (c is client and key in taken)]
            alive = client in self._clients
        if not alive:
            return
        items = [item for item in (self._captions_item(key) for key in keys) if item]
        if items:
            self._broadcast({"protocol": PROTOCOL, "type": "captions", "items": items}, [client])

    def _read_slot(self, path):
        """The slot file's channels and whether the file changed since the last read; the file is read again only when its size or time changed."""
        stat = os.stat(path)
        stamp = (stat.st_mtime_ns, stat.st_size)
        held = self._slot_cache.get(path)
        if held is not None and held[0] == stamp:
            return held[1], False
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        channels = data.get("channels", {})
        self._slot_cache[path] = (stamp, channels)
        return channels, True

    def _broadcast(self, message, clients=None):
        dead = []
        if clients is None:
            with self._lock:
                targets = list(self._clients)
        else:
            targets = list(clients)
        slot_of_message = message.get("slot_id")
        sent = []
        for client in targets:
            if slot_of_message not in (None, "") and not self._may_see(client, slot_of_message):
                continue
            try:
                self._send_to(client, message)
                sent.append(client)
            except (OSError, ConnectionError, ValueError) as send_error:
                _peer = self._peer_of.get(client, "unknown")
                _log_counted(("send failed", _peer), "[SERVER DIAG] the schedule link to %s could not be sent to; it is dropped: %s (%s: %s)", _peer, _who_ended(send_error), type(send_error).__name__, send_error)
                dead.append(client)
        if dead:
            with self._lock:
                for client in dead:
                    self._clients.discard(client)
                    self._slot_of.pop(client, None)
                    self._pending_snapshot_clients.discard(client)
                    self._pending_files_clients.discard(client)
                    self._client_has_files.pop(client, None)
                    self._peer_of.pop(client, None)
                    self._pending_clock_clients.discard(client)
                    self._pending_rows_clients.discard(client)
            for client in dead:
                client.close()
            _server_breadcrumb(
                log, logging.WARNING, f"schedule-broadcast-clients:{self.port}",
                "[SERVER DIAG] Schedule broadcast dropped client connection(s) "
                "port=%s count=%d", self.port, len(dead),
            )
        # WARNING: owner 2026-11-19: only the computers the message was really sent to count as served; a computer watching another profile was skipped, and counting it as served dropped it from the waiting lists, so it never got its own profile's first schedule.
        return set(sent)

    def _may_see(self, client, slot_id):
        """True when the computer behind this connection watches this profile (or every profile)."""
        watched = self._slot_of.get(client)
        return watched in (None, "") or str(watched) == str(slot_id)

    def _admit(self, client, address):
        """Runs in its own thread: a new connection gets the server's hello and is let in once it says which profile it watches."""
        host = address[0]
        step = "sending the hello"
        began = time.monotonic()
        try:
            try:
                held = sorted(str(k) for k in (self.slots() or {}))
            except Exception as slots_error:
                _log_swallowed("server_sync: listing the profiles for a hello", slots_error)
                held = None
            # WARNING: owner 2026-12-19 ("it looks at the profile name and the only computer holding that profile is the server. make sure its right"): the hello names the profiles this computer holds, so a User that reached another computer by the server's name tries the next address.
            _send_message(client, {"protocol": PROTOCOL, "type": "hello", "server": self.remote_id, **({"slots": held} if held is not None else {})})
            client.settimeout(JOIN_ANSWER_S)
            step = "waiting for its join"
            reply = recv_message(client)
            if reply.get("type") != "join":
                client.close()
                return
            slot = reply.get("slot_id")
            client.settimeout(2.0)
            with self._lock:
                self._slot_of[client] = None if slot in (None, "") else str(slot)
                self._clients.add(client)
                self._pending_snapshot_clients.add(client)
                self._pending_files_clients.add(client)
                self._pending_clock_clients.add(client)
                self._pending_rows_clients.add(client)
                self._client_has_files[client] = str(reply.get("have_digest") or "")
                self._peer_of[client] = host
            _log_counted(("connected", host), "[SERVER SYNC] a computer connected peer=%s profile=%s", host, slot)
        except (OSError, ConnectionError, ValueError, json.JSONDecodeError) as hello_error:
            _log_counted(("hello ended", host, type(hello_error).__name__), "[SERVER SYNC] the link from %s ended while %s, %.1f s after it opened: %s (%s: %s); it is closed",
                         host, step, time.monotonic() - began, _who_ended(hello_error, JOIN_ANSWER_S), type(hello_error).__name__, hello_error)
            try: client.close()
            except OSError:
                # WARNING: the normal end: the link was already closed.
                pass

    def _send_files(self, slot_id, channels):
        """Sends a slot's file facts to every User when they changed and to a User that has not had them yet; the facts always go out before the schedule they describe."""
        if self.files_provider is None:
            return
        now = time.monotonic()
        with self._lock:
            waiting = [c for c in self._pending_files_clients if self._may_see(c, slot_id)]
        due = now - self._files_checked.get(slot_id, -1e9) >= SERVER_FILES_REFRESH_S
        with self._lock:
            built = self._files_built.pop(slot_id, None)
        if not due and not waiting and built is None and slot_id in self._files_entries:
            return
        # WARNING: owner 2026-12-25 (send_logs93: 04:35:09, "sending profile server1's file list" took 10 s and the User closed its link that second; the User ends a link after CLIENT_READ_TIMEOUT_S with no message): reading every file's facts and its fingerprint ran on the link loop, which sent nothing meanwhile, not even the keep-alive. The list is read on its own thread (_start_files_build) and the loop takes it when it is done.
        if due:
            self._start_files_build(slot_id, channels, now)
        changed = False
        previous = previous_digest = None
        if built is not None:
            entries, digest = built
            changed = digest != self._files_digest.get(slot_id)
            previous = self._files_entries.get(slot_id)
            if changed and previous is not None:
                previous_digest = self._files_digest.get(slot_id)
            self._files_entries[slot_id] = entries
            self._files_digest[slot_id] = digest
        if slot_id not in self._files_entries:
            return
        entries = self._files_entries.get(slot_id, [])
        digest = self._files_digest.get(slot_id, "")
        with self._lock:
            holding = [c for c in waiting if digest and self._client_has_files.pop(c, "") == digest]
        if holding:
            waiting = [c for c in waiting if c not in holding]
            sent = self._broadcast({"protocol": PROTOCOL, "type": "files_same", "slot_id": str(slot_id), "digest": digest}, holding)
            with self._lock:
                for client in sent:
                    self._pending_files_clients.discard(client)
            log.info("[SERVER SYNC] slot %s: %d User(s) already hold the file list (digest %s); nothing more sent", slot_id, len(sent), digest[:8])
            if not changed and not waiting:
                return
        if changed and previous_digest is not None:
            # WARNING: a User that already holds the list gets only the entries that changed and the paths that went; a User still waiting for its first list gets all of it.
            held = {e.get("p"): e for e in previous}
            now_paths = {e.get("p") for e in entries}
            changed_entries = [e for e in entries if held.get(e.get("p")) != e]
            removed = [p for p in held if p not in now_paths]
            log.info("[SERVER SYNC] slot %s file facts changed: sending %d changed and %d removed of %d (digest %s)", slot_id, len(changed_entries), len(removed), len(entries), digest[:8])
            self._send_parts(slot_id, "files_delta", changed_entries, digest, extra={"base": previous_digest, "removed": removed}, targets=None, skip=set(waiting) | set(holding))
            if waiting:
                self._send_parts(slot_id, "files", entries, digest, targets=waiting)
            return
        if changed:
            targets = None
        elif waiting:
            targets = waiting
        else:
            return
        log.info("[SERVER SYNC] slot %s: sending the whole file list, %d files (digest %s), to %s", slot_id, len(entries), digest[:8], "every User" if targets is None else "%d waiting User(s)" % len(targets))
        self._send_parts(slot_id, "files", entries, digest, targets=targets, skip=set(holding))

    def _start_files_build(self, slot_id, channels, now):
        """Reads the profile's file list (files_provider) and its fingerprint on a thread of its own, one at a time for each profile; the link loop takes the result from _files_built."""
        with self._lock:
            if slot_id in self._files_building:
                return
            self._files_building.add(slot_id)
        self._files_checked[slot_id] = now

        def work():
            started = time.monotonic()
            result = None
            try:
                entries = list(self.files_provider(channels) or [])
                result = (entries, files_digest(entries))
            except Exception as exc:
                _server_breadcrumb(
                    log, logging.WARNING, f"schedule-files-provider:{self.port}",
                    "[SERVER DIAG] File facts provider failed port=%s: %s", self.port, exc)
            took = time.monotonic() - started
            if took >= SERVER_LINK_STEP_WARN_SECONDS:
                log.info("[SERVER SYNC] profile %s's file list took %.0f s to read; the schedule link went on meanwhile", slot_id, took)
            with self._lock:
                self._files_building.discard(slot_id)
                if result is not None:
                    self._files_built[slot_id] = result

        job_manager.thread("retro-tv-files-list", work, lane="server", loop=True).start()

    def _send_parts(self, slot_id, kind, entries, digest, extra=None, targets=None, skip=()):
        """Sends a list of file entries as numbered parts of SERVER_FILES_BATCH files; a User that took the whole list is no longer waiting for one."""
        if targets is None:
            with self._lock:
                targets = [c for c in self._clients if c not in skip and self._may_see(c, slot_id)]
        if not targets:
            return
        batch = max(1, int(SERVER_FILES_BATCH))
        parts = [entries[i:i + batch] for i in range(0, len(entries), batch)] or [[]]
        delivered = None
        for index, part in enumerate(parts):
            message = {"protocol": PROTOCOL, "type": kind, "slot_id": str(slot_id),
                       "digest": digest, "seq": index, "total": len(parts), "files": part}
            if extra and index == 0:
                message.update(extra)
            delivered = self._broadcast(message, targets)
            if not delivered:
                log.warning("[SERVER SYNC] slot %s: no User took part %d of %d of the %s message", slot_id, index + 1, len(parts), kind)
                break
            targets = list(delivered)
        if delivered and kind == "files":
            with self._lock:
                for client in delivered:
                    self._pending_files_clients.discard(client)

    def _send_clocks(self, slot_id, channels):
        """Looks at the slot's channel clocks (the show on air with the seconds left, and the next shows) every SERVER_CLOCKS_REFRESH_S seconds and sends them to every User watching the slot when a show, a start or what a show still lacks changed; a User that just connected gets them at once. A User counts the seconds down itself from the moment they arrived."""
        if self.clock_provider is None:
            return
        now = time.monotonic()
        if now - self._clocks_sent_at.get(slot_id, -1e9) < SERVER_CLOCKS_REFRESH_S:
            return
        self._clocks_sent_at[slot_id] = now
        try:
            clocks = self.clock_provider(channels, slot_id)
        except Exception as exc:
            _server_breadcrumb(log, logging.WARNING, f"schedule-clock-provider:{self.port}",
                               "[SERVER DIAG] Channel clock provider failed port=%s: %s", self.port, exc)
            return
        # WARNING: owner 2026-11-18 (audit A7): the clocks went to every User every SERVER_CLOCKS_REFRESH_S whether or not anything in them changed; the seconds left are left out of the comparison because they always change.
        shape = json.dumps(_clock_shape(clocks or {}), sort_keys=True)
        with self._lock:
            newcomers = {client for client in self._pending_clock_clients if self._may_see(client, slot_id)}
        # WARNING: owner logs 2026-11-27 (send_logs80/81): with nothing changed the clocks went out once in 15 minutes, and the User called them stale after SERVER_CLOCKS_STALE_S and stopped checking its hub against them; unchanged clocks still go to every User every SERVER_CLOCKS_RESEND_S.
        if shape == self._clocks_shape.get(slot_id) and now - self._clocks_broadcast_at.get(slot_id, -1e9) < SERVER_CLOCKS_RESEND_S:
            if not newcomers:
                return
            targets = newcomers
        else:
            targets = None
            self._clocks_broadcast_at[slot_id] = now
        self._clocks_shape[slot_id] = shape
        _server_breadcrumb(log, logging.INFO, f"schedule-clocks-sent:{self.port}:{slot_id}",
                           "[SERVER SYNC] slot %s clocks sent for %d channel(s)%s", slot_id, len(clocks or {}),
                           "" if clocks else " (the hub holds no show on air for this slot; nothing for a User to count down from)", interval=60.0)
        self._broadcast({"protocol": PROTOCOL, "type": "clocks", "slot_id": str(slot_id),
                         "sent_at": station_clock.now_epoch(), "channels": clocks or {}}, targets)
        with self._lock:
            self._pending_clock_clients -= {client for client in self._pending_clock_clients if self._may_see(client, slot_id)}

    def _send_rows(self, slot_id, channels):
        """Sends the profile's schedule rows (the HUB's, rows_provider) to every User watching the slot when they changed, and to a User that just connected; packed with zlib, since 8 days of two channels are thousands of rows."""
        if self.rows_provider is None:
            return
        try:
            digest, rows = self.rows_provider(slot_id, channels)
        except Exception as exc:
            _server_breadcrumb(log, logging.WARNING, f"schedule-rows-provider:{self.port}",
                               "[SERVER DIAG] Schedule rows provider failed port=%s: %s", self.port, exc)
            return
        with self._lock:
            newcomers = {client for client in self._pending_rows_clients if self._may_see(client, slot_id)}
        if digest == self._rows_digest_sent.get(slot_id):
            if not newcomers:
                return
            targets = newcomers
        else:
            targets = None
        self._rows_digest_sent[slot_id] = digest
        import zlib
        packed = base64.b64encode(zlib.compress(json.dumps(rows, separators=(",", ":")).encode("utf-8"), 6)).decode("ascii")
        self._broadcast({"protocol": PROTOCOL, "type": "hub_rows", "slot_id": str(slot_id), "digest": digest,
                         "sent_at": station_clock.now_epoch(), "z": packed}, targets)
        _server_breadcrumb(log, logging.INFO, f"schedule-rows-sent:{self.port}:{slot_id}",
                           "[SERVER SYNC] slot %s schedule rows sent: %d channel(s), %d row(s), %d KB packed (digest %s)", slot_id, len(rows),
                           sum(len(v) for v in rows.values()), len(packed) // 1024, digest[:8], interval=0.0)
        with self._lock:
            self._pending_rows_clients -= {client for client in self._pending_rows_clients if self._may_see(client, slot_id)}

    def _run(self):
        server = None
        try:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((self.host, self.port)); server.listen(8); server.settimeout(0.25)
            log.info("[SERVER DIAG] Schedule broadcaster listening host=%s port=%s",
                     self.host, self.port)
            while not self._stop.is_set():
                self._step("taking a new link")
                try:
                    client, address = server.accept(); client.settimeout(2.0)
                    job_manager.thread("retro-tv-admit", self._admit, args=(client, address), lane="server", loop=True).start()
                except socket.timeout:
                    # WARNING: the normal end: no computer connected during this wait.
                    pass
                self._step("reading what the Users watch")
                self._read_watching()
                self._step("listing the profiles")
                try:
                    slots = dict(self.slots() or {})
                except Exception as exc:
                    _server_breadcrumb(
                        log, logging.WARNING, f"schedule-slot-provider:{self.port}",
                        "[SERVER DIAG] Schedule slot provider failed port=%s: %s",
                        self.port, exc,
                    )
                    slots = {}
                self._step("reading the playback settings")
                try:
                    playback = sanitize_playback(
                        self.playback_provider() if self.playback_provider else None)
                except Exception as exc:
                    _server_breadcrumb(
                        log, logging.WARNING, f"schedule-playback-provider:{self.port}",
                        "[SERVER DIAG] Playback settings provider failed port=%s: %s",
                        self.port, exc,
                    )
                    playback = {}
                with self._lock:
                    anyone = bool(self._clients)
                    newcomers = bool(self._pending_snapshot_clients or self._pending_rows_clients or self._pending_clock_clients or self._pending_files_clients)
                # WARNING: owner 2026-12-27 ("Combine the HUB transfers from the server into one pipelined transfer that takes turns, at the same time, transferring all available updates. that way its one transfer ever so often compared to several happening unchecked and unorganized"): the HUB's updates (each profile's file list, clocks, rows and schedule, then the saved captions and the index copy) go out together, in that order, once every SERVER_HUB_UPDATE_EVERY_S; a User that just linked is served at once. The rows used to be read from the HUB every half second.
                _beat_now = time.monotonic()
                beat = newcomers or _beat_now - self._last_update_beat >= SERVER_HUB_UPDATE_EVERY_S
                if beat:
                    self._last_update_beat = _beat_now
                for slot_id, path in (slots.items() if beat else ()):
                    try:
                        self._step("reading profile %s" % slot_id)
                        channels, reread = self._read_slot(path)
                        # WARNING: owner 2026-11-18: the slot file is read and compared only when it changed on disk or the playback settings did; it used to be read, parsed and written out again twice a second for every slot, with or without a User.
                        playback_key = json.dumps(playback, sort_keys=True)
                        changed = False
                        if reread or playback_key != self._last_playback_keys.get(slot_id):
                            self._last_playback_keys[slot_id] = playback_key
                            payload = json.dumps({"c": channels, "p": playback},
                                                 sort_keys=True, separators=(",", ":"))
                            changed = payload != self._last_payloads.get(slot_id)
                            if changed:
                                self._last_payloads[slot_id] = payload
                                self._revisions[slot_id] = self._revisions.get(slot_id, 0) + 1
                                # WARNING: owner 2026-12-26 ("why does it have to check every few mins if it changed"): the program on this PC writes where each channel is (its playback log) into the profile at every show, which woke the planner every few minutes; the planner is told only when what a schedule is planned from changed (a channel's settings, lineups or start number), never for the playback log.
                                plan_key = json.dumps({str(k): ({f: v for f, v in c.items() if f != "playback_log"}, (c.get("playback_log") or {}).get("intro_seed"))
                                                       if isinstance(c, dict) else c for k, c in (channels or {}).items()}, sort_keys=True, default=str)
                                plan_changed = plan_key != self._last_plan_keys.get(slot_id)
                                self._last_plan_keys[slot_id] = plan_key
                                if plan_changed and self.on_slot_changed is not None:
                                    try:
                                        self.on_slot_changed(slot_id)
                                    except Exception as exc:
                                        log.warning("[SERVER SYNC] telling the planner that slot %s changed failed: %s", slot_id, exc)
                        if not anyone:
                            continue
                        self._step("sending profile %s's file list" % slot_id)
                        self._send_files(slot_id, channels)
                        if self.files_provider is not None and slot_id not in self._files_entries:
                            # WARNING: the file facts always go out before the schedule they describe; while the profile's first list is still being read, its clocks, rows and schedule wait, and a changed schedule is kept for every User of the profile.
                            if changed:
                                with self._lock:
                                    self._pending_snapshot_clients.update(c for c in self._clients if self._may_see(c, slot_id))
                            continue
                        self._step("sending profile %s's channel clocks" % slot_id)
                        self._send_clocks(slot_id, channels)
                        self._step("sending profile %s's schedule rows" % slot_id)
                        self._send_rows(slot_id, channels)
                        self._step("sending profile %s's schedule" % slot_id)
                        with self._lock:
                            pending_now = bool(self._pending_snapshot_clients)
                        if not changed and not pending_now:
                            continue
                        message = build_schedule_message(
                            slot_id, channels,
                            self._revisions.get(slot_id, 0),
                            self.remote_id,
                            playback,
                            server_id_for_slot(path),
                        )
                        if changed:
                            delivered = self._broadcast(message)
                            with self._lock:
                                for delivered_client in delivered:
                                    self._pending_snapshot_clients.discard(delivered_client)
                        else:
                            with self._lock:
                                pending = list(self._pending_snapshot_clients)
                            delivered = self._broadcast(message, pending)
                            with self._lock:
                                for pending_client in delivered:
                                    self._pending_snapshot_clients.discard(pending_client)
                    except (OSError, ValueError, TypeError, KeyError) as exc:
                        _server_breadcrumb(
                            log, logging.WARNING, f"schedule-slot-read:{path}",
                            "[SERVER DIAG] Schedule slot read failed slot=%s "
                            "path=%s: %s", slot_id, path, exc,
                        )
                # WARNING: a User reads with a time limit; without a message every few seconds an unchanged schedule looked like a lost server and the link dropped and reconnected over and over.
                if anyone and beat:
                    self._step("sending saved captions")
                    self._send_captions()
                    self._step("sending a stream index copy")
                    self._send_index_copy()
                _now = time.monotonic()
                if _now - self._last_ping >= SERVER_KEEPALIVE_S:
                    self._step("sending the keep-alive")
                    self._last_ping = _now
                    self._broadcast({"protocol": PROTOCOL, "type": "ping", "utc_offset_s": local_utc_offset_s(), "server_time": station_clock.now_epoch()})
                self._step(None)
                self._wait_answering(self.poll_interval)
        except OSError as exc:
            _server_breadcrumb(
                log, logging.ERROR, f"schedule-listener:{self.host}:{self.port}",
                "[SERVER DIAG] Schedule broadcaster stopped host=%s port=%s: %s",
                self.host, self.port, exc, interval=0.0,
            )
        finally:
            if server is not None:
                server.close()


# ============================================================================
# SECTION: Client (user side)
# ============================================================================


class ScheduleClient:
    def __init__(self, host, *, port=47532, slot_id=None, on_schedule=None,
                 on_status=None, timeout=4.0, retry_interval=2.0, on_files=None, on_clock=None, on_clocks=None, watching_provider=None, on_server_time=None, next_files_provider=None,
                 captions_have_provider=None, on_captions=None, live_captions_provider=None, on_rows=None, held_files=None, on_index_copy=None,
                 connect_hosts=None, on_linked_at=None):
        self.host, self.port = host, int(port)
        # WARNING: owner 2026-12-19 ("the only computer holding that profile is the server. make sure its right"): on_linked_at(host, address) is told when the link was made at an address other than the server's name, so its files are read there too.
        self.on_linked_at = on_linked_at
        # WARNING: owner 2026-11-28 (plan step B4, send_logs89): connect_hosts(host) -> [names or addresses to try, in order]; after a power cut the server's name may not resolve while its address answers, and the schedule link goes there like the shares do.
        self.connect_hosts = connect_hosts
        # WARNING: on_rows({"slot_id", "digest", "channels": {channel: [row]}}): the profile's schedule as the server's HUB holds it (owner 2026-11-24).
        self.on_rows = on_rows
        # WARNING: captions_have_provider() -> {content key: seconds covered} of the saved captions this User holds, told to the server once per connection; on_captions([items]) takes a batch the server sent; live_captions_provider() -> [content keys] this User is captioning live, sent with each watching report.
        self.captions_have_provider = captions_have_provider
        self.on_captions = on_captions
        # WARNING: on_index_copy(content key, bytes or None): a kept header and index copy the server made from its own drive, or None when it could not.
        self.on_index_copy = on_index_copy
        self._index_parts = {}
        self.live_captions_provider = live_captions_provider
        # WARNING: watching_provider() -> the channel this User is watching on the picked server ("07") or None; the server scans that channel's files first.
        self.watching_provider = watching_provider
        # WARNING: next_files_provider() -> [server file paths] of the watched channel (the show on air first, then the next shows and the files the schedule waits to have measured); sent with each watching report so the server scans them first while its own program is closed.
        self.next_files_provider = next_files_provider
        self.on_files = on_files
        self.on_clock = on_clock
        # WARNING: on_server_time(seconds the server's clock is ahead of this computer's, round trip in seconds): one reading of the server's clock from a question timed at both ends (_ask_time, time_answer).
        self.on_server_time = on_server_time
        # WARNING: on_clocks({"slot_id", "sent_at", "received_at", "channels"}) gets the server's channel clocks; received_at is this computer's own monotonic time, so the seconds left can be counted down here.
        self.on_clocks = on_clocks
        self._file_parts = {}
        # WARNING: The list of file entries this computer holds for the slot (by server path), the digest it had when it was complete, and when it last asked for a fresh copy.
        self._held_files = {}
        self._held_digest = ""
        # WARNING: held_files: the whole file list this User saved from the server last time (server_boot_cache), so a restart tells the server its digest and is not sent the same list again (owner 2026-11-27).
        if isinstance(held_files, list) and held_files:
            entries = sorted((e for e in held_files if isinstance(e, dict) and e.get("p")), key=_entry_order)
            self._held_files = {str(e["p"]): e for e in entries}
            self._held_digest = files_digest(entries)
        self._resync_times = []
        self._send_lock = threading.Lock()
        # WARNING: one physical server may advertise several named slots. Only the picked slot's schedule may update this connection's live overlay.
        self.slot_id = str(slot_id) if slot_id is not None else None
        self.on_schedule, self.on_status = on_schedule, on_status
        self.timeout, self.retry_interval = float(timeout), float(retry_interval)
        self._stop = threading.Event(); self._thread = None; self.sock = None
        # WARNING: owner 2026-12-27 ("make all changes (make sure your cleaning up code during these changes, no leftovers)"): set by note_watching_changed when this User's channel changes, so the watching report goes at once instead of looking four times a second.
        self._watching_changed = threading.Event()

    def _connect(self):
        """The schedule link's socket: each name or address of connect_hosts in turn (only the server's name without it); the last failure is raised when none answers."""
        hosts = [self.host]
        if self.connect_hosts is not None:
            try:
                hosts = [h for h in self.connect_hosts(self.host) if h] or hosts
            except Exception as exc:
                _server_breadcrumb(log, logging.WARNING, f"schedule-connect-hosts:{self.host}",
                                   "[SERVER DIAG] connect_hosts failed host=%s: %s", self.host, exc)
        failure = None
        self._hello = None
        for name in hosts:
            try:
                sock = socket.create_connection((name, self.port), self.timeout)
            except OSError as exc:
                failure = exc
                continue
            try:
                sock.settimeout(self.timeout)
                hello = recv_message(sock)
            except ValueError as exc:
                if "protocol" not in str(exc):
                    failure = OSError("unreadable hello from %s: %s" % (name, exc))
                    sock.close()
                    continue
                hello = {}
            except OSError as exc:
                failure = exc
                sock.close()
                continue
            held = hello.get("slots")
            if self.slot_id and isinstance(held, list) and str(self.slot_id) not in [str(h) for h in held]:
                # WARNING: live test 2026-12-19: the server's name led to another computer (the User itself), the link was made there and no schedule ever came; only the computer holding the profile is the server.
                log.warning("[SERVER DIAG] %s answered at %s but does not hold profile %s; trying the next address", self.host, name, self.slot_id)
                failure = OSError("%s does not hold profile %s" % (name, self.slot_id))
                sock.close()
                continue
            self._hello = hello
            if name != self.host and self.on_linked_at is not None:
                try:
                    self.on_linked_at(self.host, name)
                except Exception as linked_error:
                    _log_swallowed("server_sync: telling where the schedule link was made", linked_error)
            if name != self.host:
                log.info("[SERVER DIAG] schedule link to %s made at %s", self.host, name)
            return sock
        raise failure if failure is not None else OSError("no address for %s" % self.host)

    def _status(self, value):
        if self.on_status:
            try: self.on_status(value)
            except Exception as exc:
                _server_breadcrumb(
                    log, logging.WARNING, f"schedule-status-callback:{self.host}:{self.port}",
                    "[SERVER DIAG] Schedule status callback failed host=%s "
                    "port=%s: %s", self.host, self.port, exc,
                )

    def _take_clock(self, message):
        """Hands the server's zone offset, sent with every schedule and ping, to on_clock."""
        if not self.on_clock:
            return
        offset = None
        if message.get("type") == "schedule" and isinstance(message.get("clock"), Mapping):
            if self.slot_id is not None and str(message.get("slot_id")) != self.slot_id:
                return
            offset = message["clock"].get("utc_offset_s")
        elif message.get("type") == "ping":
            offset = message.get("utc_offset_s")
        if offset is None:
            return
        try:
            self.on_clock(int(offset))
        except Exception as exc:
            _server_breadcrumb(
                log, logging.WARNING, f"schedule-clock-callback:{self.host}:{self.port}",
                "[SERVER DIAG] Clock callback failed host=%s port=%s: %s", self.host, self.port, exc)

    def _send(self, sock, message):
        """Sends one message; the watching thread and the reading thread share the socket, so one frame is never written in the middle of another."""
        with self._send_lock:
            _send_message(sock, message)

    def _ask_time(self, sock):
        """The 2-minute clock check's questions: at the link and every TIME_CHECK_EVERY_S seconds after it while this connection lasts, TIME_ASKS_PER_CHECK questions TIME_ASK_GAP_S apart, each stamped with this computer's time as it leaves."""
        # WARNING: owner 2026-12-13: "I could of sworn i already told you to do the check every 2 mins and learn from each one to prevent future drift"; nothing is asked between two checks.
        while not self._stop.is_set() and self.sock is sock:
            for _ask in range(max(1, int(TIME_ASKS_PER_CHECK))):
                try:
                    with self._send_lock:
                        _send_message(sock, {"protocol": PROTOCOL, "type": "time_ask", "t0": time.time()})
                except (OSError, ConnectionError, ValueError):
                    # WARNING: the normal end: the connection dropped; the worker's next read notices and connects again.
                    return
                if self._stop.wait(TIME_ASK_GAP_S):
                    return
            self._stop.wait(TIME_CHECK_EVERY_S)

    def _take_time_answer(self, message, arrived):
        """One reading of the server's clock from its answer: how far it is ahead of this computer's (the server's two times against the middle of this computer's send and arrival) and the round trip less the server's own time between its two stamps."""
        # WARNING: both of this computer's times are its own clock (time.time()), never the station clock: the reading is how far this computer's clock is from the server's, the gap the station clock then adds.
        try:
            t0, t1, t2 = float(message["t0"]), float(message["t1"]), float(message["t2"])
        except (KeyError, TypeError, ValueError) as read_error:
            _log_swallowed("server_sync: reading the server's answer for the time", read_error)
            return
        offset = ((t1 - t0) + (t2 - arrived)) / 2.0
        round_trip = max(0.0, (arrived - t0) - (t2 - t1))
        if self.on_server_time:
            try:
                self.on_server_time(offset, round_trip)
            except Exception as exc:
                _server_breadcrumb(
                    log, logging.WARNING, f"schedule-server-time-callback:{self.host}:{self.port}",
                    "[SERVER DIAG] Server time callback failed host=%s port=%s: %s", self.host, self.port, exc)

    def _wanted_slot(self, message):
        return self.slot_id is None or str(message.get("slot_id")) == self.slot_id

    def _take_files(self, message):
        """Collects the numbered parts of a full file list ("files") or of the changes to it ("files_delta"), keeps the whole list, checks it against the server's digest and hands it to on_files once it is complete."""
        if not self._wanted_slot(message):
            return
        digest = str(message.get("digest", ""))
        total = int(message.get("total", 1) or 1)
        kind = message.get("type")
        held = self._file_parts.setdefault((kind, digest), {})
        held[int(message.get("seq", 0))] = message
        if len(held) < total:
            return
        parts = [held[seq] for seq in sorted(held)]
        self._file_parts.clear()
        files = [entry for part in parts for entry in (part.get("files") or [])]
        if kind == "files_delta":
            first = parts[0]
            if str(first.get("base", "")) != self._held_digest:
                self._ask_for_fresh_list("the changes were made against a list this computer does not hold")
                return
            changed = {str(e.get("p")): e for e in files if isinstance(e, dict) and e.get("p")}
            for path in first.get("removed") or []:
                self._held_files.pop(str(path), None)
            self._held_files.update(changed)
            changed_paths = set(changed)
        else:
            self._held_files = {str(e.get("p")): e for e in files if isinstance(e, dict) and e.get("p")}
            changed_paths = None
        everything = sorted(self._held_files.values(), key=_entry_order)
        if files_digest(everything) != digest:
            self._held_digest = ""
            self._ask_for_fresh_list("the list this computer holds does not match the server's")
            return
        self._held_digest = digest
        log.info("[SERVER SYNC] slot %s file list in step with the server: %d files (digest %s, %s)", message.get("slot_id"), len(everything), digest[:8], "changes" if kind == "files_delta" else "whole list")
        if self.on_files:
            try:
                self.on_files({"slot_id": message.get("slot_id"), "digest": digest, "files": everything, "changed": changed_paths})
            except Exception as exc:
                _server_breadcrumb(
                    log, logging.WARNING, f"schedule-files-callback:{self.host}:{self.port}",
                    "[SERVER DIAG] File facts callback failed host=%s port=%s: %s",
                    self.host, self.port, exc)

    def _take_files_same(self, message):
        """The server says this User already holds its current file list: the held list is handed to on_files as it is, with no file's facts to save again."""
        if not self._wanted_slot(message):
            return
        digest = str(message.get("digest", ""))
        if not self._held_files or digest != self._held_digest:
            self._ask_for_fresh_list("the server said this computer holds its file list, but the list held here is not that one")
            return
        everything = sorted(self._held_files.values(), key=_entry_order)
        log.info("[SERVER SYNC] slot %s file list in step with the server: %d files (digest %s, already held here, nothing downloaded)", message.get("slot_id"), len(everything), digest[:8])
        if self.on_files:
            try:
                self.on_files({"slot_id": message.get("slot_id"), "digest": digest, "files": everything, "changed": set()})
            except Exception as exc:
                _server_breadcrumb(
                    log, logging.WARNING, f"schedule-files-callback:{self.host}:{self.port}",
                    "[SERVER DIAG] File facts callback failed host=%s port=%s: %s",
                    self.host, self.port, exc)

    def _ask_for_fresh_list(self, why):
        """Asks the server to send the whole list again, at most CLIENT_RESYNC_MAX_PER_MIN times a minute; after that this computer reads what is still missing itself, as it always could."""
        now = time.monotonic()
        self._resync_times = [t for t in self._resync_times if now - t < 60.0]
        if len(self._resync_times) >= CLIENT_RESYNC_MAX_PER_MIN:
            log.warning("[SERVER SYNC] %s; the server was already asked %d times this minute, so what is missing is read here", why, len(self._resync_times))
            return
        self._resync_times.append(now)
        sock = self.sock
        if sock is None:
            log.warning("[SERVER SYNC] %s, but there is no connection to ask the server over", why)
            return
        log.info("[SERVER SYNC] asking the server for its whole file list again: %s", why)
        try:
            self._send(sock, {"protocol": PROTOCOL, "type": "resync", "slot_id": self.slot_id})
        except (OSError, ConnectionError, ValueError) as exc:
            log.warning("[SERVER SYNC] the request for the whole file list could not be sent: %s", exc)

    def _tell_captions_held(self, sock):
        """Tells the server, once per connection, which saved captions this User holds, so the server sends only what it lacks; after that the server sends new captions when it has them and this User never asks."""
        if self.captions_have_provider is None:
            return
        try:
            have = dict(self.captions_have_provider() or {})
        except Exception as exc:
            log.warning("[SERVER CAPTIONS] the saved captions of this PC could not be listed: %s", exc)
            have = {}
        try:
            self._send(sock, {"protocol": PROTOCOL, "type": "captions_have", "keys": {str(k): float(v) for k, v in have.items()}})
        except (OSError, ConnectionError, ValueError) as exc:
            log.warning("[SERVER CAPTIONS] could not tell the server which captions this PC holds: %s", exc)

    def _take_captions(self, message):
        """Hands a batch of saved captions the server sent to on_captions."""
        if not self.on_captions:
            return
        try:
            self.on_captions([item for item in (message.get("items") or []) if isinstance(item, dict) and item.get("key")])
        except Exception as exc:
            _server_breadcrumb(
                log, logging.WARNING, f"schedule-captions-callback:{self.host}:{self.port}",
                "[SERVER DIAG] Captions callback failed host=%s port=%s: %s", self.host, self.port, exc)

    def _take_index_part(self, message):
        """One numbered part of a kept copy too big for one message: held until every part is here, then the whole copy is returned (bytes); None while parts are missing or when a part does not fit the ones before it."""
        key = str(message["key"])
        try:
            number, parts, total = int(message["part"]), int(message["parts"]), int(message["total"])
            chunk = base64.b64decode(message.get("data") or "")
        except (KeyError, ValueError, TypeError) as exc:
            log.warning("[STREAM INDEX] a part of the server's copy of %s could not be read: %s", key, exc)
            self._index_parts.pop(key, None)
            return None
        if not (0 <= number < parts <= INDEX_COPY_MAX_PARTS) or total <= 0:
            log.warning("[STREAM INDEX] the server's copy of %s came as part %d of %d, which does not fit; it is dropped and asked for again later", key, number + 1, parts)
            self._index_parts.pop(key, None)
            return None
        held = self._index_parts.get(key)
        if number == 0 or held is None or held["parts"] != parts or held["total"] != total:
            held = {"parts": parts, "total": total, "got": {}}
            self._index_parts[key] = held
        held["got"][number] = chunk
        if len(held["got"]) < parts:
            return None
        self._index_parts.pop(key, None)
        data = b"".join(held["got"][n] for n in range(parts))
        if len(data) != total:
            log.warning("[STREAM INDEX] the server's copy of %s came to %d bytes in %d parts, not the %d it said; it is dropped and asked for again later", key, len(data), parts, total)
            return None
        log.info("[STREAM INDEX] the server's copy of %s arrived whole in %d parts (%.1f MB)", key, parts, total / 1048576.0)
        return data

    def want_index(self, keys):
        """Asks the server for the kept header and index copies of these videos (by record key); False when there is no connection to ask over."""
        sock = self.sock
        if sock is None or not keys:
            return False
        try:
            self._send(sock, {"protocol": PROTOCOL, "type": "index_want", "keys": list(keys)[:INDEX_WANT_MAX_KEYS]})
        except (OSError, ConnectionError, ValueError) as exc:
            log.warning("[STREAM INDEX] could not ask the server for header and index copies: %s", exc)
            return False
        return True

    def _take_index_copy(self, message):
        if self.on_index_copy is None or not message.get("key"):
            return
        if "parts" in message:
            data = self._take_index_part(message)
            if data is None:
                return
            try:
                self.on_index_copy(str(message["key"]), data)
            except Exception as exc:
                _server_breadcrumb(log, logging.WARNING, f"schedule-index-callback:{self.host}:{self.port}",
                                   "[SERVER DIAG] Index copy callback failed host=%s port=%s: %s", self.host, self.port, exc)
            return
        data = None
        if message.get("data"):
            try:
                data = base64.b64decode(message["data"])
            except (ValueError, TypeError) as exc:
                log.warning("[STREAM INDEX] the server's copy of %s could not be read: %s", message.get("key"), exc)
        try:
            self.on_index_copy(str(message["key"]), data)
        except Exception as exc:
            _server_breadcrumb(log, logging.WARNING, f"schedule-index-callback:{self.host}:{self.port}",
                               "[SERVER DIAG] Index copy callback failed host=%s port=%s: %s", self.host, self.port, exc)

    def send_captions(self, items):
        """Sends the server what this User captioned live ([{"key", "length", "covered", "grades", "cues"}]); False when there is no connection to send it over."""
        sock = self.sock
        if sock is None or not items:
            return False
        try:
            self._send(sock, {"protocol": PROTOCOL, "type": "captions_put", "items": list(items)[:SERVER_CAPTIONS_PER_MESSAGE]})
        except (OSError, ConnectionError, ValueError) as exc:
            log.warning("[SERVER CAPTIONS] could not send this PC's captions to the server: %s", exc)
            return False
        return True

    def _take_rows(self, message):
        """Unpacks the server's schedule rows and hands them to on_rows."""
        if not self.on_rows or not self._wanted_slot(message):
            return
        try:
            import zlib
            rows = json.loads(zlib.decompress(base64.b64decode(message.get("z") or "")).decode("utf-8"))
            self.on_rows({"slot_id": message.get("slot_id"), "digest": message.get("digest"), "channels": rows if isinstance(rows, dict) else {}})
        except Exception as exc:
            _server_breadcrumb(
                log, logging.WARNING, f"schedule-rows-callback:{self.host}:{self.port}",
                "[SERVER DIAG] Schedule rows from the server could not be taken host=%s port=%s: %s", self.host, self.port, exc)

    def _take_clocks(self, message):
        """Hands the server's channel clocks, with the moment this computer received them, to on_clocks."""
        if not self.on_clocks or not self._wanted_slot(message):
            return
        try:
            self.on_clocks({"slot_id": message.get("slot_id"), "sent_at": message.get("sent_at"),
                            "received_at": time.monotonic(), "channels": message.get("channels") or {}})
        except Exception as exc:
            _server_breadcrumb(
                log, logging.WARNING, f"schedule-clocks-callback:{self.host}:{self.port}",
                "[SERVER DIAG] Channel clocks callback failed host=%s port=%s: %s", self.host, self.port, exc)

    def start(self):
        self._stop.clear(); self._thread = job_manager.thread("retro-tv-schedule-client", self._run, lane="server", loop=True); self._thread.start()

    def note_watching_changed(self):
        """The User's channel changed: the watching report is sent at once."""
        self._watching_changed.set()

    def stop(self):
        self._stop.set()
        self._watching_changed.set()
        # WARNING: snapshot the socket first; the worker's finally block can clear self.sock between this check and the close call.
        sock = self.sock
        if sock is not None:
            try: sock.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                # WARNING: the normal end: the link was already closed.
                pass
            try: sock.close()
            except (OSError, ValueError):
                # WARNING: the normal end: the link was already closed.
                pass
        if self._thread: self._thread.join(timeout=_wait_s("WAIT_SERVER_SYNC_STOP_TIMEOUT_2", 2.0))

    def _handshake(self, sock):
        """Reads the server's hello and says which profile this computer watches; True once the server let this connection in, False (status "outdated") for a server of another protocol."""
        hello, self._hello = getattr(self, "_hello", None), None
        if hello is None:
            try:
                hello = recv_message(sock)
            except ValueError as exc:
                if "protocol" not in str(exc):
                    raise
                hello = {}
        if hello.get("type") != "hello":
            self._status("outdated")
            return False
        _send_message(sock, {"protocol": PROTOCOL, "type": "join", "slot_id": self.slot_id, "have_digest": self._held_digest})
        return True

    def _report_watching(self, sock):
        """Tells the server which of its channels this User is watching, every few seconds while this connection lasts, so the server scans that channel's files first."""
        while not self._stop.is_set() and self.sock is sock:
            channel = None
            if self.watching_provider is not None:
                try:
                    channel = self.watching_provider()
                except Exception as exc:
                    _server_breadcrumb(
                        log, logging.WARNING, f"schedule-watching-provider:{self.host}:{self.port}",
                        "[SERVER DIAG] Watching provider failed host=%s port=%s: %s", self.host, self.port, exc)
            if channel:
                files = []
                if self.next_files_provider is not None:
                    try:
                        files = [str(f) for f in (self.next_files_provider() or []) if f][:WATCHING_NEXT_FILES]
                    except Exception as exc:
                        _server_breadcrumb(
                            log, logging.WARNING, f"schedule-next-files-provider:{self.host}:{self.port}",
                            "[SERVER DIAG] Next files provider failed host=%s port=%s: %s", self.host, self.port, exc)
                live = []
                if self.live_captions_provider is not None:
                    try:
                        live = [str(k) for k in (self.live_captions_provider() or []) if k][:WATCHING_NEXT_FILES]
                    except Exception as exc:
                        _server_breadcrumb(
                            log, logging.WARNING, f"schedule-live-captions-provider:{self.host}:{self.port}",
                            "[SERVER DIAG] Live captions provider failed host=%s port=%s: %s", self.host, self.port, exc)
                try:
                    self._send(sock, {"protocol": PROTOCOL, "type": "watching",
                                      "slot_id": self.slot_id, "channel": str(channel).zfill(2), "next": files, "live_captions": live})
                except (OSError, ConnectionError, ValueError):
                    # WARNING: the normal end: the connection dropped; the worker's next read notices and connects again.
                    return
            # WARNING: owner 2026-12-14 (the server's scans pause while a User changes channel): a new channel is reported at once (note_watching_changed), the same channel every WATCHING_REPORT_S.
            self._watching_changed.wait(WATCHING_REPORT_S)
            self._watching_changed.clear()

    def _run(self):
        connection_state = None
        while not self._stop.is_set():
            up_since = None
            try:
                self._status("connecting")
                self.sock = self._connect()
                self.sock.settimeout(CLIENT_READ_TIMEOUT_S)
                if not self._handshake(self.sock):
                    self._stop.wait(max(self.retry_interval, 5.0))
                    continue
                self._status("connected")
                up_since = time.monotonic()
                self._file_parts = {}
                if connection_state != "connected":
                    log.info("[SERVER DIAG] Schedule connection established "
                             "host=%s port=%s slot=%s",
                             self.host, self.port, self.slot_id)
                connection_state = "connected"
                job_manager.thread("retro-tv-watching-report", self._report_watching, args=(self.sock,), lane="server", loop=True).start()
                job_manager.thread("retro-tv-time-ask", self._ask_time, args=(self.sock,), lane="server", loop=True).start()
                self._tell_captions_held(self.sock)
                while not self._stop.is_set():
                    message = recv_message(self.sock)
                    if message.get("type") == "time_answer":
                        self._take_time_answer(message, time.time())
                        continue
                    self._take_clock(message)
                    if message.get("type") in ("files", "files_delta"):
                        self._take_files(message)
                    elif message.get("type") == "files_same":
                        self._take_files_same(message)
                    elif message.get("type") == "index_copy":
                        self._take_index_copy(message)
                    elif message.get("type") == "captions":
                        self._take_captions(message)
                    elif message.get("type") == "clocks":
                        self._take_clocks(message)
                    elif message.get("type") == "hub_rows":
                        self._take_rows(message)
                    elif (message.get("type") == "schedule"
                            and (self.slot_id is None
                                 or str(message.get("slot_id")) == self.slot_id)
                            and self.on_schedule):
                        self.on_schedule(message)
            except (OSError, ConnectionError, ValueError, json.JSONDecodeError) as exc:
                if not self._stop.is_set():
                    self._status("offline")
                    _server_breadcrumb(
                        log, logging.WARNING, f"schedule-client-offline:{self.host}:{self.port}",
                        "[SERVER DIAG] Schedule server offline host=%s port=%s "
                        "slot=%s, %s: %s (%s: %s)", self.host, self.port, self.slot_id,
                        ("after %.0f s connected" % (time.monotonic() - up_since)) if up_since is not None else "before it connected",
                        _who_ended(exc, CLIENT_READ_TIMEOUT_S), type(exc).__name__, exc,
                    )
                    connection_state = "offline"
            finally:
                if self.sock:
                    try: self.sock.close()
                    except OSError:
                        # WARNING: the normal end: the link was already closed.
                        pass
                self.sock = None
            if not self._stop.is_set():
                self._stop.wait(self.retry_interval)
        self._status("stopped")
        log.info("[SERVER DIAG] Schedule connection stopped host=%s port=%s slot=%s",
                 self.host, self.port, self.slot_id)


# ============================================================================
# SECTION: Exports
# ============================================================================
__all__ = ["ScheduleBroadcaster", "ScheduleClient", "build_schedule_message", "sanitize_channels", "sanitize_playback", "recv_message"]
