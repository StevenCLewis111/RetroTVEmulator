"""The timeline: one short line per thing that happened in this process, in the order it happened, written by one background thread so no caller waits on the disk.

Every press, channel change, setting change, sound or picture starting and stopping (with who owns it), scan turn and failure goes here; a line said again within TIMELINE_REPEAT_SECONDS is counted instead of written again."""

import logging
import os
import queue
import sys
import threading
import time

try:
    import performance_governor as _gov
except Exception:
    _gov = None

# WARNING: the fallback numbers below must match TIMELINE_MAX_BYTES, TIMELINE_REPEAT_SECONDS, TIMELINE_QUEUE_MAX and TIMELINE_MIRROR_TAGS in performance_governor.py; they are used only when that module fails to import.
TIMELINE_MAX_BYTES = _gov.TIMELINE_MAX_BYTES if _gov is not None else 4 * 1024 * 1024
TIMELINE_REPEAT_SECONDS = _gov.TIMELINE_REPEAT_SECONDS if _gov is not None else 60.0
TIMELINE_QUEUE_MAX = _gov.TIMELINE_QUEUE_MAX if _gov is not None else 20000
TIMELINE_MIRROR_TAGS = tuple(_gov.TIMELINE_MIRROR_TAGS) if _gov is not None else ()
# WARNING: the fallback numbers below must match LOG_REPEAT_SECONDS and LOG_REPEAT_LINES_MAX in performance_governor.py; they are used only when that module fails to import.
LOG_REPEAT_SECONDS = getattr(_gov, "LOG_REPEAT_SECONDS", 60.0) if _gov is not None else 60.0
LOG_REPEAT_LINES_MAX = int(getattr(_gov, "LOG_REPEAT_LINES_MAX", 2000)) if _gov is not None else 2000

FILE_NAME = "timeline.txt"
OLD_FILE_NAME = "timeline1.txt"

_queue = queue.Queue(maxsize=TIMELINE_QUEUE_MAX)
_state = {"path": None, "thread": None, "dropped": 0}
_owners = {}
_owners_lock = threading.Lock()


# ============================================================================
# SECTION: Writing
# ============================================================================


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def start(folder):
    """Starts the timeline in folder (logs/app or logs/server); a second call is ignored."""
    if _state["thread"] is not None:
        return
    os.makedirs(folder, exist_ok=True)
    _state["path"] = os.path.join(folder, FILE_NAME)
    thread = threading.Thread(target=_writer, name="TimelineWriter", daemon=True)
    _state["thread"] = thread
    thread.start()
    note("start", "the timeline starts (process %d)" % os.getpid())


def note(kind, text, key=None, thread=None, at=None):
    """Adds one line: kind is a short word (press, channel, sound, picture, setting, turn, scan, log, print); key names a line that may come again, so repeats within TIMELINE_REPEAT_SECONDS are counted; thread and at are given for a line written on another thread's behalf."""
    try:
        _queue.put_nowait((at or time.time(), thread or threading.current_thread().name, str(kind), str(text), key))
    except queue.Full:
        _state["dropped"] += 1


def owner(thing, who):
    """Notes who owns a sound or picture now (thing: "static noise", "game music", "player"); a line is written only when the owner changes, and who=None writes that it stopped."""
    with _owners_lock:
        if _owners.get(thing) == who:
            return
        before = _owners.get(thing)
        _owners[thing] = who
    if who is None:
        note("sound" if "picture" not in thing else "picture", "%s stopped (it was for %s)" % (thing, before))
    else:
        note("sound" if "picture" not in thing else "picture", "%s now for %s%s" % (thing, who, "" if before is None else " (was %s)" % before))


def _line(at, thread, kind, text):
    return "%s.%03d %-7s %s [%s]\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at)), int((at % 1) * 1000), kind, text, thread)


def _writer():
    repeats = {}
    last_sweep = time.monotonic()
    while True:
        try:
            item = _queue.get(timeout=_wait_s("WAIT_TIMELINE_WRITER_TIMEOUT", 1.0))
        except queue.Empty:
            item = None
        lines = []
        now = time.monotonic()
        if item is not None:
            at, thread, kind, text, key = item
            held = repeats.get(key) if key is not None else None
            if held is not None and now - held[0] < TIMELINE_REPEAT_SECONDS:
                held[1] += 1
            else:
                if held is not None and held[1]:
                    lines.append(_line(at, thread, kind, "the line before was said %d more time(s) in %.0f s: %s" % (held[1], now - held[0], held[2])))
                if key is not None:
                    repeats[key] = [now, 0, text]
                lines.append(_line(at, thread, kind, text))
        if now - last_sweep >= TIMELINE_REPEAT_SECONDS:
            last_sweep = now
            for key, held in list(repeats.items()):
                if now - held[0] >= TIMELINE_REPEAT_SECONDS:
                    if held[1]:
                        lines.append(_line(time.time(), "TimelineWriter", "repeat", "said %d more time(s) in %.0f s: %s" % (held[1], now - held[0], held[2])))
                    del repeats[key]
            if _state["dropped"]:
                lines.append(_line(time.time(), "TimelineWriter", "timeline", "%d line(s) were dropped: the queue was full" % _state["dropped"]))
                _state["dropped"] = 0
        if lines:
            _write(lines)


def _write(lines):
    path = _state["path"]
    if not path:
        return
    try:
        if os.path.isfile(path) and os.path.getsize(path) >= TIMELINE_MAX_BYTES:
            os.replace(path, os.path.join(os.path.dirname(path), OLD_FILE_NAME))
        with open(path, "a", encoding="utf-8") as handle:
            handle.writelines(lines)
    except OSError:
        # WARNING: the normal end: the timeline is the place failures are written; with its file not writable there is nowhere left to say so.
        pass


# ============================================================================
# SECTION: Lines from the log and from print
# ============================================================================


class MirrorHandler(logging.Handler):
    """Copies into the timeline every warning or error and the log lines whose tag is in TIMELINE_MIRROR_TAGS; the same line again is counted (its first 80 characters are its key)."""

    def emit(self, record):
        try:
            text = record.getMessage()
        except Exception:
            # WARNING: the normal end: a log line that cannot be made is the log's own failure, already written there.
            return
        if record.levelno < logging.WARNING and not text.startswith(TIMELINE_MIRROR_TAGS):
            return
        kind = "log" if record.levelno < logging.WARNING else record.levelname.lower()
        note(kind, text.split("\n", 1)[0][:400], key=(kind, text[:80]), thread=record.threadName, at=record.created)


class PrintTee(object):
    """Stands in for sys.stdout or sys.stderr: each printed line goes to the timeline as well as to the stream (a built program has no console, so its prints were never seen)."""

    def __init__(self, stream, kind="print"):
        self._stream = stream
        self._kind = kind
        self._buffer = ""

    def write(self, text):
        if self._stream is not None:
            try:
                self._stream.write(text)
            except Exception:
                # WARNING: the normal end: a console that went away; the line still reaches the timeline.
                pass
        self._buffer += str(text)
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.strip():
                note(self._kind, line.strip()[:400], key=(self._kind, line.strip()[:80]))
        return len(text)

    def flush(self):
        if self._stream is not None:
            try:
                self._stream.flush()
            except Exception:
                # WARNING: the normal end: a console that went away.
                pass

    def isatty(self):
        return False


def tee_prints():
    """Sends every print of this process to the timeline too."""
    if not isinstance(sys.stdout, PrintTee):
        sys.stdout = PrintTee(sys.stdout)
    if not isinstance(sys.stderr, PrintTee):
        sys.stderr = PrintTee(sys.stderr, "stderr")


__all__ = ["start", "note", "owner", "MirrorHandler", "PrintTee", "tee_prints", "FILE_NAME"]


# ============================================================================
# SECTION: Repeats in the log files
# ============================================================================


class RepeatFoldingHandler(logging.Handler):
    """Writes to the log file it wraps; a line whose text is exactly that of one written in the last LOG_REPEAT_SECONDS is counted, not written, and the count is written once that time is up."""
    # WARNING: owner 2026-12-24 (README 522su point 3: 282 burned-in lines for six files said nothing new): only a line with the very same level, source and text is folded, so a line where anything changed is always written.

    def __init__(self, inner):
        logging.Handler.__init__(self, level=inner.level)
        self.inner = inner
        self._held = {}
        self._held_lock = threading.Lock()
        self._next_sweep = 0.0

    def emit(self, record):
        now = time.monotonic()
        try:
            key = (record.levelno, record.name, record.getMessage())
        except Exception:
            self.inner.handle(record)
            return
        due = []
        with self._held_lock:
            held = self._held.get(key)
            if held is not None and now - held[0] < LOG_REPEAT_SECONDS:
                held[1] += 1
                held[3] = now
                return
            if held is not None and held[1]:
                due.append(held)
            self._held.pop(key, None)
            self._held[key] = [now, 0, record, now]
            if now >= self._next_sweep:
                self._next_sweep = now + 1.0
                for other_key, other in list(self._held.items()):
                    if now - other[0] >= LOG_REPEAT_SECONDS:
                        del self._held[other_key]
                        if other[1]:
                            due.append(other)
            while len(self._held) > LOG_REPEAT_LINES_MAX:
                old = self._held.pop(next(iter(self._held)))
                if old[1]:
                    due.append(old)
        for first, count, first_record, last in due:
            self.inner.handle(self._count_record(first_record, count, last - first))
        self.inner.handle(record)

    @staticmethod
    def _count_record(first_record, count, seconds):
        line = logging.LogRecord(first_record.name, first_record.levelno, first_record.pathname, first_record.lineno,
                                 "[REPEATED] the line \"%s\" came %d more time%s in the %.0f s after it was written",
                                 (first_record.getMessage()[:300], count, "" if count == 1 else "s", seconds), None)
        line.threadName = first_record.threadName
        return line

    def flush(self):
        self.inner.flush()

    def close(self):
        with self._held_lock:
            due = [held for held in self._held.values() if held[1]]
            self._held.clear()
        for first, count, first_record, last in due:
            try:
                self.inner.handle(self._count_record(first_record, count, last - first))
            except Exception:
                # WARNING: the normal end: the log is closing and the count has nowhere left to go.
                pass
        self.inner.close()
        logging.Handler.close(self)
