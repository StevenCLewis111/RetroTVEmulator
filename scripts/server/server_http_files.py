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

import ipaddress
import json
import logging
import os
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
SHARES_SECONDS = _gov.SERVER_HTTP_FILES_SHARES_SECONDS if _gov is not None else 60.0
URL_PREFIX = "/f/"
# WARNING: owner 2026-11-30: "yes we are moving over to HTTP fully"; the caption files that sit beside a video are served with it, so a User reads them over HTTP too.
SERVED_EXTENSIONS = tuple(server_files._MEDIA_SUFFIXES) + (".srt", ".vtt", ".ass", ".ssa", ".sub", ".smi")
ALIVE_PATH = "/alive"
EXISTS_PATH = "/exists"
# WARNING: the fallback number below must match SERVER_HTTP_FILES_EXISTS_MAX in performance_governor.py; it is used only when that module fails to import.
EXISTS_MAX = _gov.SERVER_HTTP_FILES_EXISTS_MAX if _gov is not None else 2000
MTIME_HEADER = "X-RetroTV-Mtime-Ns"
# WARNING: owner 2026-11-30: a User's relay asks for an AVI with ?remux=1 to stream its MKV copy (server_scanner.remux_avi); this header says which one was sent (1 the copy, 0 the AVI itself because it has no copy).
REMUX_QUERY = "remux=1"
REMUX_HEADER = "X-RetroTV-Remux"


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
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local)


def url_path(share, rel):
    """The path a User asks for: /f/<share>/<path inside the share>, with forward slashes, each part quoted."""
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p]
    return URL_PREFIX + "/".join(urllib.parse.quote(p, safe="") for p in [str(share)] + parts)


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
        return None
    if os.path.splitext(target)[1].lower() not in SERVED_EXTENSIONS or not os.path.isfile(target):
        return None
    return target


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
    except ValueError:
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
        self._answer(body=True)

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
        files = self.server.files
        if not address_allowed(self.client_address[0]):
            files.note_refused(self.client_address[0], "not on this network")
            return self._refuse(403)
        target = resolve(self.path, files.shares())
        if target is None:
            files.note_refused(self.client_address[0], "no shared video at %s" % self.path)
            return self._refuse(404)
        remux = None
        if REMUX_QUERY in (urllib.parse.urlsplit(self.path).query or "").split("&"):
            remux = files.remux_for(target)
            if remux:
                target = remux
        try:
            st = os.stat(target)
        except OSError as exc:
            files.note_refused(self.client_address[0], "%s could not be looked at: %s" % (target, exc))
            return self._refuse(404)
        size = int(st.st_size)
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
        if REMUX_QUERY in (urllib.parse.urlsplit(self.path).query or "").split("&"):
            self.send_header(REMUX_HEADER, "1" if remux else "0")
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        if not body or size == 0:
            return
        files.reading(+1)
        try:
            with open(target, "rb") as fh:
                fh.seek(first)
                left = last - first + 1
                while left > 0:
                    chunk = fh.read(min(CHUNK_BYTES, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
                    files.sent(len(chunk))
        except (ConnectionError, OSError) as exc:
            # WARNING: the normal end when the User's relay stops reading part way (a seek, a channel change): the connection is closed; a read of the file itself that failed is written.
            self.close_connection = True
            if not isinstance(exc, ConnectionError):
                log.warning("[SERVER HTTP FILES] sending %s to %s stopped: %s", os.path.basename(target), self.client_address[0], exc)
        finally:
            files.reading(-1)


class FileServer:
    """The HTTP file server of the service: start() listens on PORT on every address of this PC, stop() closes it."""

    def __init__(self, base_dir=None, shares_fn=None, port=None, host="", remux_fn=None):
        self.base_dir = base_dir
        # WARNING: remux_fn(AVI path on this PC) -> its MKV copy's path or None; set by the service once its media library is open.
        self.remux_fn = remux_fn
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

    def remux_for(self, target):
        """The MKV copy to send for an AVI a relay asked to stream, or None (the AVI itself is sent, with a line saying why)."""
        if self.remux_fn is None:
            self._note_once("[SERVER HTTP FILES] an AVI's MKV copy was asked for before the media library was open; the AVI itself is sent")
            return None
        try:
            found = self.remux_fn(target)
        except Exception as exc:
            log.warning("[SERVER HTTP FILES] the MKV copy of %s could not be looked up; the AVI itself is sent: %s", os.path.basename(target), exc)
            return None
        if not found:
            self._note_once("[SERVER HTTP FILES] %s has no MKV copy yet; the AVI itself is sent" % os.path.basename(target))
        return found or None

    def _note_once(self, line):
        with self._lock:
            seen = self._counts.setdefault("noted", set())
            if line in seen:
                return
            if len(seen) >= 500:
                seen.clear()
            seen.add(line)
        log.info("%s", line)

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
            log.warning("[SERVER HTTP FILES] could not listen on port %s (%s); Users read the shared folders over Windows file sharing", self.port, exc)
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
