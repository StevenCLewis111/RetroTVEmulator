"""Read-only HTTP file server for Retro TV Users on the same network.

Owns: answering a User PC's ask for the bytes of a video in one of this server's
shared folders, over HTTP with byte ranges, so the User's relay reads a steady
stream instead of Windows file sharing (owner 2026-11-29: "if this is the
improvement ive been looking for do it with the first 3 and we will test together").
Does not own: the schedule protocol (server_sync.py), the share list
(server_files.served_folders) or the User's relay (share_relay.py).

WARNING: it answers only to an address on the local network, and only: GET and
HEAD of a media file (video or music) or of a caption file beside one, inside
one of this PC's shared folders;
GET /alive (an empty answer, so a User knows the server is up); and POST /exists
with a list of such files, answered with whether each one is there (owner
2026-11-30: "yes we are moving over to HTTP fully"). Nothing is written, listed
or run.
"""
from __future__ import annotations

import sys
import ipaddress
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import server_files

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    log.warning("[FAILURE] server_http_files: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)

# WARNING: the fallback numbers below must match SERVER_HTTP_FILES_PORT, SERVER_HTTP_FILES_CHUNK_BYTES and SERVER_HTTP_FILES_SHARES_SECONDS in performance_governor.py; they are used only when that module fails to import.
PORT = _gov.SERVER_HTTP_FILES_PORT if _gov is not None else 47533
CHUNK_BYTES = _gov.SERVER_HTTP_FILES_CHUNK_BYTES if _gov is not None else 1048576
# WARNING: the fallback number below must match SERVER_HTTP_FILES_SLOW_MS in performance_governor.py; it is used only when that module fails to import.
SLOW_MS = getattr(_gov, "SERVER_HTTP_FILES_SLOW_MS", 300.0) if _gov is not None else 300.0
SHARES_SECONDS = _gov.SERVER_HTTP_FILES_SHARES_SECONDS if _gov is not None else 60.0
URL_PREFIX = "/f/"
# WARNING: owner 2026-11-30: "yes we are moving over to HTTP fully"; the caption files that sit beside a video are served with it, so a User reads them over HTTP too.
SERVED_EXTENSIONS = tuple(server_files._MEDIA_SUFFIXES) + (".srt", ".vtt", ".ass", ".ssa", ".sub", ".smi")
ALIVE_PATH = "/alive"
EXISTS_PATH = "/exists"
# WARNING: the fallback number below must match SERVER_HTTP_FILES_EXISTS_MAX in performance_governor.py; it is used only when that module fails to import.
EXISTS_MAX = _gov.SERVER_HTTP_FILES_EXISTS_MAX if _gov is not None else 2000
MTIME_HEADER = "X-RetroTV-Mtime-Ns"
# WARNING: owner 2026-11-30: "lets try the on the fly remux"; /live/<share>/<path>?t=<seconds> sends an AVI repackaged as an MKV as it is read (ffmpeg, nothing re-encoded, nothing stored), starting at the key frame at or before that time; with &probe=1 it answers only that key frame's time, as JSON.
LIVE_PREFIX = "/live/"
LIVE_START_HEADER, LIVE_LENGTH_HEADER, LIVE_SIZE_HEADER = "X-RetroTV-Live-Start", "X-RetroTV-Live-Length", "X-RetroTV-Live-Size"
LIVE_SEEK_HEADER = "X-RetroTV-Live-Seek"
# WARNING: owner 2026-12-01 ("yeah fix those other formats"): an FLV has no index, so VLC hunted for the tune's place over the network with ask after ask (5 to 17 s in the channel test), and VLC over HTTP opens a .ts or .m2ts from its first second whatever start time it is given; the server starts them from the key frame like an AVI.
LIVE_EXTENSIONS = (".avi", ".flv", ".ts", ".m2ts")
# WARNING: the fallback numbers below must match SERVER_LIVE_REMUX_MAX_FILES and SERVER_LIVE_REMUX_PROBE_SECONDS in performance_governor.py; they are used only when that module fails to import.
LIVE_MAX_FILES = getattr(_gov, "SERVER_LIVE_REMUX_MAX_FILES", 8) if _gov is not None else 8
LONG_PATH_FROM = getattr(_gov, "SERVER_HTTP_FILES_LONG_PATH_FROM", 248) if _gov is not None else 248
LIVE_PROBE_SECONDS = getattr(_gov, "SERVER_LIVE_REMUX_PROBE_SECONDS", 5.0) if _gov is not None else 5.0
_FRAME_LINE = re.compile(r"^\s*\d+,\s*(-?\d+),\s*(-?\d+),")
_TIME_BASE = re.compile(r"^#tb \d+: (\d+)/(\d+)")
_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")



def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _end_with_the_service(process):
    """Puts the live repackaging ffmpeg in the service's kill-on-close job (performance_governor.end_with_this_program), so it ends when the service ends."""
    if _gov is None:
        log.error("[SERVER LIVE REMUX] the settings table is not loaded, so ffmpeg (pid %s) is not tied to the service and may outlive it", process.pid)
        return False
    return _gov.end_with_this_program(process)

def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


def address_allowed(address):
    """True for an address on this network (private, link-local or this PC); every other address is refused."""
    try:
        ip = ipaddress.ip_address(str(address).split("%")[0])
    except ValueError as _caught:
        _log_swallowed("address_allowed: ip = ipaddress.ip_address(str(address).split('%')[0])", _caught)
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local)


def resolve(url, shares):
    """The file on this PC that a /f/ path names, or None: the share must be one of this PC's, the file must sit inside its folder (no "..", no link out of it) and be a media file."""
    path = urllib.parse.urlsplit(str(url or "")).path
    if not path.startswith(URL_PREFIX):
        return None
    return resolve_parts([urllib.parse.unquote(p) for p in path[len(URL_PREFIX):].split("/") if p], shares)


def resolve_parts(parts, shares):
    """The file on this PC for [share, folder, ..., file name], or None (see resolve)."""
    parts = [str(p) for p in parts or () if str(p)]
    if len(parts) < 2 or any(p in (".", "..") or "/" in p or "\\" in p or ":" in p for p in parts):
        return None
    folder = None
    for name, held in (shares or {}).items():
        if str(name).lower() == parts[0].lower():
            folder = held
            break
    if not folder:
        return None
    root = os.path.realpath(str(folder))
    target = os.path.realpath(os.path.join(root, *parts[1:]))
    try:
        if os.path.commonpath([os.path.normcase(root), os.path.normcase(target)]) != os.path.normcase(root):
            return None
    except ValueError:
        # WARNING: the normal end: the paths are on different drives.
        return None
    target = long_path(target)
    if os.path.splitext(target)[1].lower() not in SERVED_EXTENSIONS or not os.path.isfile(target):
        return None
    return target


def long_path(path):
    """The path in Windows' long form (\\\\?\\) when it is near or over the 260-character limit, so the file opens; any other path as it is."""
    # WARNING: owner logs 2026-12-01 (send_logs3): Daryl Dixon S01E01 to E03 (264 characters with their [TGx] folders) and an Avatar episode (263) were answered 404 as "no shared video" although they are on the drive, so every User marked them failed.
    text = str(path)
    if os.name != "nt" or len(text) < LONG_PATH_FROM or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def _ffmpeg():
    """This PC's ffmpeg program, or None."""
    try:
        import media
        return media._resolve_ffmpeg_path()
    except Exception as caught_error:
        _log_swallowed("server_http_files: finding ffmpeg", caught_error)
        return None


def _quiet_flags():
    """No console window for ffmpeg on Windows (0 elsewhere); normal priority, since a User is waiting on it."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def live_probe(target, seconds, decode_time=False):
    """(key frame time or None, the file's length in seconds or 0) of the video `target` at `seconds`, from one short ffmpeg read: the frame's show time, or its decode time with decode_time (where a stream copied from it really begins)."""
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return None, 0.0
    command = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "info", "-fflags", "+genpts", "-ss", "%.3f" % max(0.0, float(seconds)),
               "-i", target, "-map", "0:v:0", "-c", "copy", "-copyts", "-frames:v", "1", "-f", "framemd5", "-"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=LIVE_PROBE_SECONDS, stdin=subprocess.DEVNULL, creationflags=_quiet_flags())
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("[SERVER LIVE REMUX] %s: the key frame at %.1fs could not be found: %s", os.path.basename(target), float(seconds), exc)
        return None, 0.0
    length = 0.0
    found_length = _DURATION.search(done.stderr or "")
    if found_length:
        length = int(found_length.group(1)) * 3600 + int(found_length.group(2)) * 60 + float(found_length.group(3))
    base = None
    for line in (done.stdout or "").splitlines():
        found = _TIME_BASE.match(line)
        if found:
            base = int(found.group(1)) / float(int(found.group(2)) or 1)
            continue
        found = _FRAME_LINE.match(line)
        if found and base:
            _ticks = int(found.group(1 if decode_time else 2))
            return max(0.0, _ticks * base), length
    _said = [line.strip() for line in (done.stderr or "").splitlines() if line.strip()]
    log.warning("[SERVER LIVE REMUX] %s: ffmpeg named no key frame at %.1fs: exit %s, %s", os.path.basename(target), float(seconds), done.returncode,
                _said[-1][:200] if _said else "no error text")
    return None, length


def live_find(target, seconds):
    """(the time handed to ffmpeg for the stream, the time in the file the stream really begins at, or None, the file's length) of `target` from `seconds`."""
    # WARNING: owner 2026-12-24, send_logs84 ("nothing lined up with what was being said"; "after commercials its better then it was but its all over the place. not keeping track of timestamps at all"): on Two And A Half Men S01E06.avi a stream copied from the key frame live_probe names starts at the key frame before it (asked 0.0 s the check named 11.386 s and the stream began at 0.0 s; asked 628 s it named 627.335 s and the stream began at 625.708 s), so the User added seconds that were not there to the picture's clock and the captions; the same check run at the named key frame names where that stream really begins, by the frame's decode time, which matched the stream's sound to 5 ms at every place tried.
    seek, length = live_probe(target, seconds)
    if seek is None:
        return None, None, length
    start, _length = live_probe(target, seek, decode_time=True)
    if start is None:
        return seek, None, length
    if abs(start - seek) > 0.05:
        log.info("[SERVER LIVE REMUX] %s asked from %.1fs: the stream from the key frame named at %.3fs really begins at %.3fs, so %.3fs is the time sent to the User",
                 os.path.basename(target), float(seconds), seek, start, start)
    return seek, start, length


def live_is_ts(target):
    """True for a .ts or .m2ts: it is sent on as a transport stream, since its AAC sound cannot go into an MKV copied as it is."""
    return os.path.splitext(str(target))[1].lower() in (".ts", ".m2ts")


def live_command(target, seconds):
    """The ffmpeg command that sends `target` from `seconds` on its standard output, picture and sound copied as they are: an MKV, or a transport stream for a .ts or .m2ts."""
    # WARNING: owner 2026-12-01 (the channel test): an MKV made from a .ts with AAC sound fails at once ("Error parsing AAC extradata"), so a .ts or .m2ts stays a transport stream.
    out = ["-f", "mpegts", "-muxdelay", "0", "-muxpreload", "0"] if live_is_ts(target) else ["-f", "matroska", "-live", "1"]
    return [_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-fflags", "+genpts", "-ss", "%.3f" % max(0.0, float(seconds)),
            "-i", target, "-map", "0", "-c", "copy", "-ignore_unknown"] + out + ["pipe:1"]


def parse_range(header, size):
    """(first, last) byte of a single "bytes=a-b", "bytes=a-" or "bytes=-n" range inside a file of size bytes; None for the whole file; False when it cannot be served."""
    if not header:
        return None
    text = str(header).strip()
    if not text.lower().startswith("bytes=") or "," in text:
        return False
    first, _sep, last = text[6:].strip().partition("-")
    try:
        if first == "":
            count = int(last)
            if count <= 0:
                return False
            return max(0, size - count), size - 1
        first = int(first)
        last = int(last) if last else size - 1
    except ValueError as _caught:
        _log_swallowed("parse_range: if first == '':", _caught)
        return False
    if first < 0 or first >= size or last < first:
        return False
    return first, min(last, size - 1)


class _Handler(BaseHTTPRequestHandler):
    server_version = "RetroTVFiles/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def do_HEAD(self):
        self._answer(body=False)

    def do_GET(self):
        if urllib.parse.urlsplit(self.path).path == ALIVE_PATH:
            if not address_allowed(self.client_address[0]):
                self.server.files.note_refused(self.client_address[0], "not on this network")
                return self._refuse(403)
            return self._refuse(204)
        if urllib.parse.urlsplit(self.path).path.startswith(LIVE_PREFIX):
            return self._live()
        self._answer(body=True)

    def _live(self):
        """A /live/ ask: the key frame's time (probe=1), or the AVI repackaged as it is read from there until the User stops reading."""
        files = self.server.files
        if not address_allowed(self.client_address[0]):
            files.note_refused(self.client_address[0], "not on this network")
            return self._refuse(403)
        began = time.monotonic()
        split = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(split.query or "")
        parts = [urllib.parse.unquote(p) for p in split.path[len(LIVE_PREFIX):].split("/") if p]
        target = resolve_parts(parts, files.shares())
        if target is None or os.path.splitext(target)[1].lower() not in LIVE_EXTENSIONS:
            files.note_refused(self.client_address[0], "no shared AVI at %s" % self.path)
            return self._refuse(404)
        try:
            seconds = max(0.0, float((query.get("t") or ["0"])[0]))
        except ValueError:
            files.note_refused(self.client_address[0], "a start time that is not a number in %s" % self.path)
            return self._refuse(400)
        if (query.get("probe") or [""])[0] == "1":
            seek, start, length = live_find(target, seconds)
            if start is None:
                return self._refuse(500)
            try:
                size = os.path.getsize(target)
            except OSError as exc:
                log.warning("[SERVER LIVE REMUX] %s: its size could not be read: %s", os.path.basename(target), exc)
                size = 0
            answer = json.dumps({"start": start, "seek": seek, "size": size, "length": length}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)
            return None
        found_start = found_length = None
        if (query.get("find") or [""])[0] == "1":
            # WARNING: owner 2026-12-01 ("if this allows us to start faster, on schedule, then i guess we should be doing it"): with find=1 the key frame is found here and the stream starts on it at once, its time sent in the answer's headers, so the User makes one ask instead of a probe and then the stream.
            found_seek, found_start, found_length = live_find(target, seconds)
            if found_start is None:
                return self._refuse(500)
            seconds = found_seek
        if not files.live_begin(target):
            log.warning("[SERVER LIVE REMUX] %s to %s refused: %d other AVIs are already being sent (SERVER_LIVE_REMUX_MAX_FILES)", os.path.basename(target), self.client_address[0], LIVE_MAX_FILES)
            return self._refuse(503)
        process = None
        sent = 0
        try:
            if not _ffmpeg():
                log.warning("[SERVER LIVE REMUX] %s: no ffmpeg program was found", os.path.basename(target))
                return self._refuse(500)
            process = subprocess.Popen(live_command(target, seconds), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       stdin=subprocess.DEVNULL, creationflags=_quiet_flags())
            _end_with_the_service(process)
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t" if live_is_ts(target) else "video/x-matroska")
            self.send_header("Connection", "close")
            if found_start is not None:
                try:
                    _size = os.path.getsize(target)
                except OSError as exc:
                    log.warning("[SERVER LIVE REMUX] %s: its size could not be read: %s", os.path.basename(target), exc)
                    _size = 0
                self.send_header(LIVE_START_HEADER, "%.3f" % found_start)
                self.send_header(LIVE_SEEK_HEADER, "%.3f" % found_seek)
                self.send_header(LIVE_LENGTH_HEADER, "%.3f" % float(found_length or 0.0))
                self.send_header(LIVE_SIZE_HEADER, str(_size))
            self.end_headers()
            while True:
                chunk = process.stdout.read1(CHUNK_BYTES) if hasattr(process.stdout, "read1") else process.stdout.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                files.sent(len(chunk))
                if sent == 0:
                    log.info("[SERVER LIVE REMUX] %s to %s from %.1fs: the first %d KB left %.0f ms after the ask",
                             os.path.basename(target), self.client_address[0], seconds, len(chunk) // 1024, (time.monotonic() - began) * 1000.0)
                sent += len(chunk)
            if process.wait(timeout=_wait_s("WAIT_SERVER_HTTP_FILES_LIVE_TIMEOUT", 5)) not in (0, None):
                log.warning("[SERVER LIVE REMUX] %s: ffmpeg ended with %s after %.0f MB: %s", os.path.basename(target), process.returncode,
                            sent / 1048576.0, process.stderr.read().decode("utf-8", "replace").strip()[-300:])
        except (ConnectionError, OSError) as exc:
            # WARNING: the normal end of a live stream: the User changed channel or the show ended, and closed the connection.
            if not isinstance(exc, ConnectionError):
                log.warning("[SERVER LIVE REMUX] sending %s to %s stopped: %s", os.path.basename(target), self.client_address[0], exc)
        except subprocess.SubprocessError as exc:
            log.warning("[SERVER LIVE REMUX] %s: ffmpeg did not end when the stream did: %s", os.path.basename(target), exc)
        finally:
            if process is not None and process.poll() is None:
                process.kill()
            files.live_end(target)
        return None

    def do_POST(self):
        files = self.server.files
        if not address_allowed(self.client_address[0]):
            files.note_refused(self.client_address[0], "not on this network")
            return self._refuse(403)
        if urllib.parse.urlsplit(self.path).path != EXISTS_PATH:
            files.note_refused(self.client_address[0], "a POST to %s, which this server does not answer" % self.path)
            return self._refuse(404)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > EXISTS_MAX * 1024:
                files.note_refused(self.client_address[0], "an \"are these there\" ask of %d bytes (the most is %d)" % (length, EXISTS_MAX * 1024))
                return self._refuse(413)
            asked = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(asked, list) or len(asked) > EXISTS_MAX:
                files.note_refused(self.client_address[0], "an \"are these there\" ask that is not a list of at most %d files" % EXISTS_MAX)
                return self._refuse(413)
        except (ValueError, OSError) as exc:
            files.note_refused(self.client_address[0], "an \"are these there\" ask that could not be read: %s" % exc)
            return self._refuse(400)
        shares = files.shares()
        answer = json.dumps([bool(isinstance(a, list) and resolve_parts(a, shares)) for a in asked]).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def _refuse(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _answer(self, body):
        began = time.monotonic()
        files = self.server.files
        if not address_allowed(self.client_address[0]):
            files.note_refused(self.client_address[0], "not on this network")
            return self._refuse(403)
        target = resolve(self.path, files.shares())
        if target is None:
            files.note_refused(self.client_address[0], "no shared video at %s" % self.path)
            return self._refuse(404)
        try:
            st = os.stat(target)
        except OSError as exc:
            files.note_refused(self.client_address[0], "%s could not be looked at: %s" % (target, exc))
            return self._refuse(404)
        size = int(st.st_size)
        found_ms = (time.monotonic() - began) * 1000.0
        span = parse_range(self.headers.get("Range"), size)
        if span is False:
            files.note_refused(self.client_address[0], "a byte range %r outside %s (%d bytes)" % (self.headers.get("Range"), os.path.basename(target), size))
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        first, last = span if span else (0, size - 1)
        self.send_response(206 if span else 200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(max(0, last - first + 1)))
        if span:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (first, last, size))
        self.send_header(MTIME_HEADER, str(int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        if not body or size == 0:
            return
        files.reading(+1)
        try:
            with open(target, "rb") as fh:
                fh.seek(first)
                left = last - first + 1
                first_sent = False
                while left > 0:
                    chunk = fh.read(min(CHUNK_BYTES, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
                    files.sent(len(chunk))
                    if not first_sent:
                        first_sent = True
                        took = (time.monotonic() - began) * 1000.0
                        if took >= SLOW_MS:
                            # WARNING: owner logs 2026-11-30 (send_logs113 and 114): the User waited 0.6 to 2.5 s for the first 1 MB of each read and the server's log could not say where; a slow start is written with its parts.
                            log.info("[SERVER HTTP FILES] %s to %s: the first %d KB left %.0f ms after the ask (finding the file %.0f ms, reading and sending the rest)",
                                     os.path.basename(target), self.client_address[0], len(chunk) // 1024, took, found_ms)
        except (ConnectionError, OSError) as exc:
            # WARNING: the normal end when the User's relay stops reading part way (a seek, a channel change): the connection is closed; a read of the file itself that failed is written.
            self.close_connection = True
            if not isinstance(exc, ConnectionError):
                log.warning("[SERVER HTTP FILES] sending %s to %s stopped: %s", os.path.basename(target), self.client_address[0], exc)
        finally:
            files.reading(-1)


class FileServer:
    """The HTTP file server of the service: start() listens on PORT on every address of this PC, stop() closes it."""

    def __init__(self, base_dir=None, shares_fn=None, port=None, host=""):
        self.base_dir = base_dir
        self._shares_fn = shares_fn or (lambda: server_files.served_folders(base_dir))
        self._shares = {"at": -1e9, "held": {}}
        self.port = PORT if port is None else int(port)
        self.host = host
        self._httpd = None
        self._thread = None
        self._lock = threading.Lock()
        self._counts = {"reading": 0, "bytes": 0, "refused": {}}

    def shares(self):
        now = time.monotonic()
        with self._lock:
            if now - self._shares["at"] < SHARES_SECONDS:
                return self._shares["held"]
        try:
            held = dict(self._shares_fn() or {})
        except Exception as caught_error:
            _log_swallowed("server_http_files: reading this PC's shared folders", caught_error)
            held = self._shares["held"]
        with self._lock:
            self._shares = {"at": now, "held": held}
        return held

    def live_begin(self, target):
        """Counts one more live stream of `target`; False when it is a new file and SERVER_LIVE_REMUX_MAX_FILES other files are already being sent (more streams of a file already being sent are always allowed)."""
        # WARNING: owner 2026-11-30: "8 users watching a different avi file is fine. 8 users is plenty for a limit. im assuming if they are watching the same AVI file that number could go higher".
        with self._lock:
            running = self._counts.setdefault("live_files", {})
            if target not in running and len(running) >= LIVE_MAX_FILES:
                return False
            running[target] = running.get(target, 0) + 1
            self._counts["live"] = self._counts.get("live", 0) + 1
            return True

    def live_end(self, target):
        with self._lock:
            running = self._counts.setdefault("live_files", {})
            if running.get(target, 0) <= 1:
                running.pop(target, None)
            else:
                running[target] -= 1
            self._counts["live"] = max(0, self._counts.get("live", 0) - 1)

    def reading(self, step):
        with self._lock:
            self._counts["reading"] += step

    def sent(self, count):
        with self._lock:
            self._counts["bytes"] += int(count)

    def note_refused(self, address, why):
        with self._lock:
            seen = self._counts["refused"]
            if why in seen.setdefault(address, set()):
                return
            if len(seen[address]) >= 200:
                seen[address].clear()
            seen[address].add(why)
        log.warning("[SERVER HTTP FILES] refused %s: %s", address, why)

    def start(self):
        try:
            httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        except OSError as exc:
            log.warning("[SERVER HTTP FILES] could not listen on port %s (%s); Users cannot read this server's files until it can", self.port, exc)
            return False
        httpd.daemon_threads = True
        httpd.files = self
        self._httpd = httpd
        self.port = httpd.server_address[1]
        self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True, name="ServerHttpFiles")
        self._thread.start()
        log.info("[SERVER HTTP FILES] Users on this network read the videos of the shared folders over HTTP on port %s", self.port)
        return True

    def stop(self):
        httpd, self._httpd = self._httpd, None
        if httpd is None:
            return
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception as caught_error:
            _log_swallowed("server_http_files: closing the file server", caught_error)
        log.info("[SERVER HTTP FILES] stopped after sending %.0f MB", self._counts["bytes"] / 1048576.0)
