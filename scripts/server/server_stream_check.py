"""The server PC's own look at a stream (owner 2026-11-29, send_logs95 and 96: the Users read the share at 1 to 4 MB/s while the same link carried 9 MB in 0.3 s): once a minute while a User watches, how fast this PC reads the show on air from its own drive, what its drives and network did over the minute, and its load, in one [SERVER STREAM CHECK] line."""
from __future__ import annotations

import logging
import os
import random
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import time

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: Settings
# ============================================================================
try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    logging.getLogger(__name__).warning("[FAILURE] server_stream_check: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)

try:
    import psutil as _psutil
except Exception as _psutil_import_error:
    _psutil = None
    logging.getLogger(__name__).warning("[SERVER STREAM CHECK] psutil is not available, so the drive and network numbers are left out: %s", _psutil_import_error)


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


# WARNING: the fallback values below must match the same names in performance_governor.py; they are used only when that module fails to import.
CHECK_SECONDS = _gov.SERVER_STREAM_CHECK_SECONDS if _gov is not None else 60.0
READ_MB = _gov.SERVER_STREAM_CHECK_READ_MB if _gov is not None else 8


# ============================================================================
# SECTION: The measurements
# ============================================================================


def read_speed(path, read_mb=None):
    """(MB read, seconds) for read_mb MB read from a random place of the file on this PC's own drive, or None when it cannot be read; a random place keeps Windows' file cache from answering for the drive."""
    want = int((READ_MB if read_mb is None else read_mb) * 1048576)
    try:
        size = os.path.getsize(path)
        start = random.randint(0, max(0, size - want)) if size > want else 0
        got = 0
        began = time.monotonic()
        with open(path, "rb", buffering=0) as handle:
            handle.seek(start)
            while got < want:
                block = handle.read(min(1048576, want - got))
                if not block:
                    break
                got += len(block)
        return got / 1048576.0, time.monotonic() - began
    except OSError as caught_error:
        _log_swallowed("server_stream_check.read_speed: reading the show on air", caught_error)
        return None


def _counters():
    """(per-drive read and write bytes and read time, per-adapter bytes sent, adapter link speeds) right now; empty parts without psutil."""
    if _psutil is None:
        return {}, {}, {}
    disks, nets, speeds = {}, {}, {}
    try:
        disks = {name: (c.read_bytes, c.write_bytes, getattr(c, "read_time", 0)) for name, c in (_psutil.disk_io_counters(perdisk=True) or {}).items()}
    except Exception as caught_error:
        _log_swallowed("server_stream_check._counters: the drives' counters", caught_error)
    try:
        nets = {name: c.bytes_sent for name, c in (_psutil.net_io_counters(pernic=True) or {}).items()}
        speeds = {name: s.speed for name, s in (_psutil.net_if_stats() or {}).items() if s.isup}
    except Exception as caught_error:
        _log_swallowed("server_stream_check._counters: the network counters", caught_error)
    return disks, nets, speeds


def describe(before, after, seconds):
    """The drive and network part of the line from two _counters() readings seconds apart: each drive that read or wrote, each adapter that sent."""
    seconds = max(0.001, float(seconds))
    disks0, nets0, _speeds0 = before
    disks1, nets1, speeds = after
    drives = []
    for name in sorted(disks1):
        if name not in disks0:
            continue
        read = (disks1[name][0] - disks0[name][0]) / 1048576.0 / seconds
        wrote = (disks1[name][1] - disks0[name][1]) / 1048576.0 / seconds
        busy = (disks1[name][2] - disks0[name][2]) / 10.0 / seconds
        if read >= 0.05 or wrote >= 0.05:
            drives.append("%s read %.1f MB/s, wrote %.1f MB/s, reading %.0f%% of the time" % (name, read, wrote, min(100.0, max(0.0, busy))))
    sent = []
    for name in sorted(nets1):
        if name not in nets0:
            continue
        rate = (nets1[name] - nets0[name]) / 1048576.0 / seconds
        if rate >= 0.05:
            sent.append("%s %.1f MB/s (link %s Mb/s)" % (name, rate, speeds.get(name, "?")))
    return ("drives: " + "; ".join(drives) if drives else "drives: none read or wrote") + " | " + ("network sent: " + "; ".join(sent) if sent else "network sent: nothing")


# ============================================================================
# SECTION: The checking thread
# ============================================================================


class StreamCheck:
    """The ServerStreamCheck thread: watching_fn() -> [(channel, [file paths, the show on air first])] of the watching Users; cpu_percent_fn() -> the machine's load in percent, or None."""

    def __init__(self, watching_fn, cpu_percent_fn=None):
        self.watching_fn = watching_fn
        self.cpu_percent_fn = cpu_percent_fn
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None:
            self._thread = job_manager.thread("ServerStreamCheck", self._run, lane="server", loop=True)
            self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def check_once(self, before, seconds):
        """Writes one [SERVER STREAM CHECK] line for what is watched now; returns the counters it ended on."""
        after = _counters()
        try:
            watched = list(self.watching_fn() or [])
        except Exception as caught_error:
            _log_swallowed("server_stream_check.check_once: asking what the Users watch", caught_error)
            watched = []
        if not watched:
            return after
        shows = []
        for channel, files in watched:
            path = next((str(p) for p in files or [] if p), None)
            if not path:
                continue
            took = read_speed(path)
            if took is None:
                shows.append("ch%s %s could not be read here" % (channel, os.path.basename(path)))
            else:
                shows.append("ch%s %s on %s: %.0f MB read here in %.2f s (%.1f MB/s)" % (
                    channel, os.path.basename(path), os.path.splitdrive(path)[0] or "?", took[0], took[1], took[0] / max(0.001, took[1])))
        load = None
        if self.cpu_percent_fn is not None:
            try:
                load = self.cpu_percent_fn()
            except Exception as caught_error:
                _log_swallowed("server_stream_check.check_once: reading the machine's load", caught_error)
        log.info("[SERVER STREAM CHECK] %s | over the last %.0f s %s | machine load %s",
                 "; ".join(shows) or "no show on air named", seconds, describe(before, after, seconds),
                 "unknown" if load is None else "%.0f%%" % load)
        return after

    def _run(self):
        before = _counters()
        at = time.monotonic()
        while not self._stop.wait(CHECK_SECONDS):
            now = time.monotonic()
            try:
                before = self.check_once(before, now - at)
            except Exception as caught_error:
                _log_swallowed("server_stream_check._run", caught_error)
                before = _counters()
            at = now
