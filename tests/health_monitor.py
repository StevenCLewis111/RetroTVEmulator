"""Health monitor: watches every thread, the CPU, memory, locks, queues and the app's key jobs, and writes what it sees to app_log.txt so one test log shows where the time went and what got stuck."""

import collections
import dis
import functools
import gc
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

log = logging.getLogger("health_monitor")

try:
    import performance_governor as _governor
except Exception as _governor_import_error:
    _governor = None
    log.warning("[HEALTH] could not import performance_governor, using the fallback values written in health_monitor.py: %s", _governor_import_error)

try:
    import psutil as _psutil
except Exception as _psutil_import_error:
    _psutil = None
    log.warning("[HEALTH] psutil is not available, the CPU and memory lines are left out: %s", _psutil_import_error)


# ============================================================================
# SECTION: Swallowed-failure lines
# ============================================================================


def _log_swallowed(where, error):
    """The [FAILURE] line through performance_governor, or a plain warning when it did not load."""
    if _governor is not None:
        return _governor.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s", where, error)


# ============================================================================
# SECTION: Settings
# ============================================================================

# WARNING: the fallback values below must match the HEALTH_ values in performance_governor.py; they are used only when that module fails to import.
_ENABLED = _governor.HEALTH_MONITOR_ENABLED if _governor is not None else True
_SAMPLE_S = (_governor.HEALTH_SAMPLE_MS if _governor is not None else 50) / 1000.0
_REPORT_S = _governor.HEALTH_REPORT_SECONDS if _governor is not None else 60.0
_RING_S = _governor.HEALTH_RING_SECONDS if _governor is not None else 15.0
_EXPLAIN_GAP_MS = _governor.HEALTH_EXPLAIN_GAP_MS if _governor is not None else 100
_EXPLAIN_MAX_PER_MINUTE = _governor.HEALTH_EXPLAIN_MAX_PER_MINUTE if _governor is not None else 20
# WARNING: the fallback values below must match HEALTH_STALL_LOUD_MS, HEALTH_STALL_LOUD_MAX_PER_MINUTE and HEALTH_STALL_CPU_EVERY_SECONDS in performance_governor.py; they are used only when that module fails to import.
_STALL_LOUD_MS = getattr(_governor, "HEALTH_STALL_LOUD_MS", 300) if _governor is not None else 300
_STALL_LOUD_MAX_PER_MINUTE = getattr(_governor, "HEALTH_STALL_LOUD_MAX_PER_MINUTE", 6) if _governor is not None else 6
_STALL_CPU_EVERY_S = getattr(_governor, "HEALTH_STALL_CPU_EVERY_SECONDS", 1.0) if _governor is not None else 1.0
_STUCK_REPEAT_S = _governor.HEALTH_STUCK_REPEAT_SECONDS if _governor is not None else 600.0
_STUCK_S = _governor.HEALTH_STUCK_SECONDS if _governor is not None else 10.0
_SCREEN_STUCK_S = _governor.HEALTH_SCREEN_STUCK_SECONDS if _governor is not None else 3.0
_JOB_WAIT_WARN_S = _governor.HEALTH_JOB_WAIT_WARN_SECONDS if _governor is not None else 120.0
_DUMP_MIN_GAP_S = _governor.HEALTH_DUMP_MIN_GAP_SECONDS if _governor is not None else 60.0
# WARNING: the fallback below must match HEALTH_LOCKS_SLOW_BY_DESIGN in performance_governor.py; it is used only when that module fails to import.
_LOCKS_SLOW_BY_DESIGN = tuple(_governor.HEALTH_LOCKS_SLOW_BY_DESIGN) if _governor is not None else ("_share_files_lock",)
_LOCK_HOLD_WARN_S = (_governor.HEALTH_LOCK_HOLD_WARN_MS if _governor is not None else 500) / 1000.0
_PROFILE_TOP = _governor.HEALTH_PROFILE_TOP if _governor is not None else 5
_VITALS_TIMEOUT_S = _governor.HEALTH_VITALS_QUERY_TIMEOUT_SECONDS if _governor is not None else 10.0
_VITALS_RETRY_S = _governor.HEALTH_VITALS_RETRY_SECONDS if _governor is not None else 600.0
_VITALS_TOP_PROGRAMS = _governor.HEALTH_VITALS_TOP_PROGRAMS if _governor is not None else 3
_SHUTDOWN_EVENTS_READ = _governor.HEALTH_SHUTDOWN_EVENTS_READ if _governor is not None else 6
_HOT_CELSIUS = _governor.HEALTH_HOT_CELSIUS if _governor is not None else 85.0
_CPU_SLOWED_PERCENT = _governor.HEALTH_CPU_SLOWED_PERCENT if _governor is not None else 70.0
_BUSY_PROGRAM_MIN_PERCENT = _governor.HEALTH_BUSY_PROGRAM_MIN_PERCENT if _governor is not None else 3.0
# WARNING: the fallback number below must match HEALTH_PROCESS_SNAPSHOT_BYTES in performance_governor.py; it is used only when that module fails to import.
_HEALTH_PROCESS_SNAPSHOT_BYTES = int(getattr(_governor, "HEALTH_PROCESS_SNAPSHOT_BYTES", 1048576)) if _governor is not None else 1048576
_NEVER_STUCK = tuple(_governor.HEALTH_NEVER_STUCK_THREADS) if _governor is not None else (
    "OsKeyHookPump", "ScanCapacity", "OsKeyHookWatchdog", "retro-tv-listener", "_readerthread", "_monitor", "VlcLogWriter", "SettingsWriter", "HealthMonitor", "HealthReport", "NextItemPrep", "_drive_probe_worker", "PathExistsProbe", "LiveCaptionAudioErrors", "FolderWatch", "PcHeat")
_JOB_STARTS = tuple(_governor.HEALTH_JOB_THREAD_STARTS) if _governor is not None else (
    "content-activate", "vlc-open", "vlc-stop", "pre-show-picbox", "first-scan-picbox", "prime-", "HubRowSync",
    "NewChannelFirstShow", "_probe_and_patch_durations", "compressor-bake")

# WARNING: a stall is named by the innermost frame in one of these scripts; a script left out here is passed over and the stall is put on whoever called it. TestHelpersFolderAudit checks that every script of the program is listed.
_APP_MODULES = frozenset((
    "retro_tv_emulator", "__main__", "performance_governor", "broadcast_clock", "audio_analysis", "game_deck", "dvd_fixes", "dvd_buttons", "libretro_core", "libretro_gl", "libretro_d3d11", "core_options", "ui",
    "visualizers", "station_clock", "schedule_planner", "cache_manager", "cover_art", "menu_skin", "game_library", "caption_check", "caption_words", "cd_audio", "cd_player", "ignored_media", "media_folders", "found_media", "window_shape", "core_download", "server_http_files",
    "d3d11_gpu_core", "d3d11_gpu_frame", "d3d11_gpu_gate", "d3d11_gpu_reference", "build_check", "organizer_menu", "organizer_window", "organizer_scrapers", "organizer_organize", "buffer_wheel", "organizer_explorer", "pc_heat", "name_reader", "job_manager", "folder_watch", "timeline", "window_pin", "rom_database",
    "media", "media_library", "menu_nav", "guide_table", "saved_captions",
    "loudness_pipeline", "music_pipeline", "scan_capacity", "scan_pipeline", "share_relay",
    "drive_profile", "file_profile", "project_move",
    "server_boot_cache", "server_captions", "server_checkin", "server_clock", "server_diagnostics", "server_discovery", "server_files", "server_stream_check",
    "server_planner", "server_remote_files", "server_scanner", "server_service", "server_sync", "server_tray",
    "auto_updater", "update_helper", "build_info",
    "health_monitor", "log_manager", "send_logs_finisher"))
_WAIT_FILES = frozenset(("threading", "queue", "selectors", "subprocess", "socket", "socketserver", "ssl", "asyncio"))
_WAIT_NAMES = frozenset(("sleep", "wait", "join", "get", "acquire", "accept", "recv", "recv_into", "recvfrom", "send", "sendall", "select", "readline",
                         "communicate", "tick", "wait_for", "GetMessageW", "GetMessage", "WaitForSingleObject", "WaitForMultipleObjects"))


# ============================================================================
# SECTION: Thread names and code places
# ============================================================================


_GROUP_TARGET = re.compile(r"^Thread-\d+ \((?P<target>[^)]*)\)$")
_GROUP_NUMBER = re.compile(r"[-_]?\d+$")


_helpers_failed = set()


def _helper_failed_once(what, done):
    """Writes once per helper (logging rules 1 and 3) that a helper program the health monitor runs failed, with its exit code and its own last error line."""
    # WARNING: owner 2026-12-27 (audit, logging rule 1): these reads run every report; a failure is written once, not every report.
    if done.returncode == 0 or what in _helpers_failed:
        return
    _helpers_failed.add(what)
    said = [line.strip() for line in (done.stderr or "").splitlines() if line.strip()]
    log.warning("[HEALTH] %s failed: exit %s, %s; it is not written again this run", what, done.returncode, said[-1][:200] if said else "no error text")


def thread_group(name):
    """The family a thread belongs to: the target of an unnamed thread, or the name without its trailing number (loud-win_3 is loud-win)."""
    match = _GROUP_TARGET.match(name or "")
    if match:
        return match.group("target")
    return _GROUP_NUMBER.sub("", name or "") or (name or "?")


def thread_groups_text(threads=None):
    """Every alive thread by family with a count, the biggest families first (content-activate x3, loud-win x5)."""
    counts = collections.Counter(thread_group(t.name) for t in (threading.enumerate() if threads is None else threads))
    return ", ".join("%s x%d" % (name, n) if n > 1 else name
                     for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


_code_kind = {}
_line_names = {}


def _code_is_app(code):
    """True when a code object belongs to one of the app's own scripts."""
    known = _code_kind.get(code)
    if known is None:
        stem = os.path.splitext(os.path.basename(code.co_filename or ""))[0]
        known = stem in _APP_MODULES
        _code_kind[code] = known
    return known


def _names_on_line(code, line):
    """The names a line of compiled code looks up (time, sleep, self, wait); read from the code itself, so it works in the built exe without source files."""
    table = _line_names.get(code)
    if table is None:
        table = {}
        try:
            for ins in dis.get_instructions(code):
                positions = getattr(ins, "positions", None)
                line_no = positions.lineno if positions is not None and positions.lineno else ins.starts_line
                # WARNING: Wine test 2026-12-18: a sleep handed in as a local name (the Organizer's speed loop, sleep=time.sleep, so tests can replace it) is a wait too; it was read as a call and the sleeping thread reported stuck ([HEALTH STUCK] speed-throttle).
                if isinstance(line_no, int) and not isinstance(line_no, bool) and ins.opname in ("LOAD_ATTR", "LOAD_METHOD", "LOAD_GLOBAL", "LOAD_NAME", "LOAD_FAST", "LOAD_DEREF", "LOAD_FAST_CHECK", "LOAD_FAST_LOAD_FAST"):
                    for name in (ins.argval if isinstance(ins.argval, tuple) else (ins.argval,)):
                        table.setdefault(line_no, set()).add(str(name))
        except Exception as error:
            log.warning("[HEALTH] could not read the compiled code of %s: %s", code.co_name, error)
        _line_names[code] = table
    return table.get(line, ())


def _place(frame):
    """One frame as function (file.py:line)."""
    code = frame.f_code
    # WARNING: owner 2026-12-25 (send_logs96: "the monitor pass failed ... %d format: a real number is required, not NoneType", 01:11:46 and 03:51:38): Python 3.12 gives a frame no line number for a moment (f_lineno None), so the line is written as text.
    return "%s (%s:%s)" % (code.co_name, os.path.basename(code.co_filename or "?"), frame.f_lineno if frame.f_lineno is not None else "?")


def where(frame):
    """(place, kind) for a thread's top frame: the place is the innermost frame in the app's own code, or the top frame when none is; the kind is lock for a thread waiting for a watched lock, wait for one waiting on purpose (sleep, wait, join, a queue, an explicit acquire, a socket) and call for one running or blocked in any other call."""
    top = frame
    probe = frame
    while probe is not None and (not _code_is_app(probe.f_code) or probe.f_code is _TAKE_CODE):
        probe = probe.f_back
    place = _place(probe if probe is not None else top)
    if top.f_code is _TAKE_CODE:
        lock = top.f_locals.get("self")
        return "%s, waiting for lock %s" % (place, getattr(lock, "name", "?")), "lock"
    stem = os.path.splitext(os.path.basename(top.f_code.co_filename or ""))[0]
    if stem in _WAIT_FILES or _WAIT_NAMES.intersection(_names_on_line(top.f_code, top.f_lineno)):
        if probe is not None and probe is not top:
            place = "%s, waiting in %s" % (place, top.f_code.co_name)
        return place, "wait"
    return place, "call"


def _where_text(where):
    """A place kept as (code, line) as function (file.py:line); text and None are passed through."""
    if isinstance(where, tuple):
        code, line = where
        return "%s (%s:%s)" % (code.co_name, os.path.basename(code.co_filename or "?"), line if line is not None else "?")
    return where


def _stack_text(frame, limit=25):
    """A thread's stack as text, innermost call last."""
    return "".join(traceback.format_stack(frame, limit=limit)).rstrip()


# ============================================================================
# SECTION: Watched locks
# ============================================================================


_LOCK_TYPES = (type(threading.Lock()), type(threading.RLock()))
_watched_locks = []


def _psutil_process_times():
    """(pid, name, CPU seconds) of every process through psutil, for systems other than Windows."""
    for proc in _psutil.process_iter(["pid", "name", "cpu_times"]):
        times = proc.info.get("cpu_times")
        if times is not None:
            yield proc.info["pid"], proc.info.get("name"), times.user + times.system


def _windows_process_times():
    """(pid, name, CPU seconds) of every process from one Windows snapshot (NtQuerySystemInformation, SystemProcessInformation)."""
    # WARNING: owner 2026-12-03, send_logs25/26: the visualizer froze for 0.5 to 4 s once a minute and the close took 18 s; every stall had the HealthReport thread in busiest_programs, where psutil asked each process for its times and, for every process it may not open, took a fresh snapshot of all processes (psutil _proc_info), hundreds of snapshots a minute that held up the screen thread. One snapshot gives every process's times.
    import ctypes
    ntdll = ctypes.WinDLL("ntdll")
    size = ctypes.c_ulong(_HEALTH_PROCESS_SNAPSHOT_BYTES)
    for _attempt in range(4):
        buf = ctypes.create_string_buffer(size.value)
        status = ntdll.NtQuerySystemInformation(5, buf, size, ctypes.byref(size)) & 0xFFFFFFFF
        if status == 0:
            break
        if status != 0xC0000004:
            raise OSError("NtQuerySystemInformation answered 0x%08X" % status)
        size = ctypes.c_ulong(size.value + 65536)
    else:
        raise OSError("the process snapshot kept growing")
    raw = buf.raw
    out, offset = [], 0
    while True:
        next_offset = int.from_bytes(raw[offset:offset + 4], "little")
        user = int.from_bytes(raw[offset + 40:offset + 48], "little")
        kernel = int.from_bytes(raw[offset + 48:offset + 56], "little")
        name_len = int.from_bytes(raw[offset + 56:offset + 58], "little")
        name_ptr = int.from_bytes(raw[offset + 64:offset + 72], "little")
        pid = int.from_bytes(raw[offset + 80:offset + 88], "little")
        name = ctypes.wstring_at(name_ptr, name_len // 2) if name_ptr and name_len else ""
        out.append((pid, name, (user + kernel) / 1e7))
        if not next_offset:
            return out
        offset += next_offset


class WatchedLock:
    """A lock that keeps how long it is held and waited for, by whom and where; it behaves like the lock it wraps."""

    def __init__(self, inner, name):
        self._inner = inner
        self.name = name
        self._reentrant = not isinstance(inner, type(threading.Lock()))
        self._owner = None
        self._depth = 0
        self._since = None
        self._taken_at = None
        self.waiting = 0
        self._reset_stats()

    def _reset_stats(self):
        self.taken = 0
        self.contended = 0
        self.wait_total = 0.0
        self.wait_max = 0.0
        self.hold_max = 0.0
        self._hold_max_where = None
        self.warned_since = None

    def _take(self, blocking, timeout, caller_depth):
        me = threading.get_ident()
        if self._reentrant and self._owner == me:
            got = self._inner.acquire(blocking, timeout)
            if got:
                self._depth += 1
            return got
        got = self._inner.acquire(False)
        if not got:
            if not blocking:
                return False
            started = time.perf_counter()
            self.waiting += 1
            try:
                got = self._inner.acquire(True, timeout)
            finally:
                self.waiting -= 1
            waited = time.perf_counter() - started
            self.contended += 1
            self.wait_total += waited
            if waited > self.wait_max:
                self.wait_max = waited
            if not got:
                return False
        caller = sys._getframe(caller_depth)
        self._owner = me
        self._depth = 1
        self._since = time.perf_counter()
        # WARNING: where the lock was taken is kept as code and line and only made into text when reported; making the text on every take cost more than the lock itself on busy locks.
        self._taken_at = (caller.f_code, caller.f_lineno)
        self.taken += 1
        return True

    def acquire(self, blocking=True, timeout=-1):
        return self._take(blocking, timeout, 2)

    def release(self):
        if self._reentrant and self._owner == threading.get_ident() and self._depth > 1:
            self._depth -= 1
            self._inner.release()
            return
        since, taken_at = self._since, self._taken_at
        self._owner = None
        self._depth = 0
        self._since = None
        self._inner.release()
        if since is not None:
            held = time.perf_counter() - since
            if held > self.hold_max:
                self.hold_max = held
                self._hold_max_where = taken_at

    def __enter__(self):
        return self._take(True, -1, 2)

    def __exit__(self, *exc):
        self.release()
        return False

    def locked(self):
        inner_locked = getattr(self._inner, "locked", None)
        return inner_locked() if inner_locked is not None else self._owner is not None

    @property
    def hold_max_at(self):
        """Where the longest hold since the last report was taken, as function (file.py:line), or None."""
        return _where_text(self._hold_max_where)

    @hold_max_at.setter
    def hold_max_at(self, value):
        self._hold_max_where = value

    def held_now(self):
        """(seconds held so far, owner thread id, where it was taken) for a held lock, or None."""
        since, owner, taken_at = self._since, self._owner, self._taken_at
        if since is None or owner is None:
            return None
        return time.perf_counter() - since, owner, _where_text(taken_at)

    def __getattr__(self, name):
        return getattr(self._inner, name)


_TAKE_CODE = WatchedLock._take.__code__


def watch_module_locks(namespace, prefix="", exclude=()):
    """Wraps every module-level Lock and RLock in a namespace (a module's globals) so its holds and waits are reported; returns how many were wrapped."""
    count = 0
    for name, value in list(namespace.items()):
        if name in exclude or not isinstance(value, _LOCK_TYPES):
            continue
        wrapped = WatchedLock(value, prefix + name)
        namespace[name] = wrapped
        _watched_locks.append(wrapped)
        count += 1
    return count


def watch_lock_attr(owner, attr, name):
    """Wraps one lock held in an object's attribute (a hub's or the settings' lock); returns True when it was wrapped."""
    value = getattr(owner, attr, None) if owner is not None else None
    if not isinstance(value, _LOCK_TYPES):
        return False
    wrapped = WatchedLock(value, name)
    setattr(owner, attr, wrapped)
    _watched_locks.append(wrapped)
    return True


# ============================================================================
# SECTION: Timed jobs and notes
# ============================================================================


_main_ident = threading.main_thread().ident
# WARNING: every thread counts its jobs in its own table, so a count never waits for a lock; one shared lock here was taken hundreds of thousands of times a minute and on a 4-core PC the scans spent most of their time waiting for it.
_work_local = threading.local()
_work_tables = []
_work_tables_lock = threading.Lock()


def _own_table():
    table = getattr(_work_local, "table", None)
    if table is None:
        table = _work_local.table = {}
        with _work_tables_lock:
            _work_tables.append((threading.current_thread(), table))
    return table


def note(name, seconds):
    """Counts one run of a job (or one wait) that took this many seconds."""
    table = _own_table()
    rec = table.get(name)
    if rec is None:
        rec = table[name] = [0, 0.0, 0.0, 0]
    rec[0] += 1
    rec[1] += seconds
    if seconds > rec[2]:
        rec[2] = seconds


def _note_error(name):
    rec = _own_table().get(name)
    if rec is not None:
        rec[3] += 1


def take_work():
    """Every job counted since the last call, by name: [runs, seconds, longest, screen-thread runs, screen-thread seconds, failed, runs by thread family]; the counts start again from nothing."""
    with _work_tables_lock:
        tables = list(_work_tables)
        _work_tables[:] = [(thread, table) for thread, table in tables if thread.is_alive()]
    rows = {}
    for thread, table in tables:
        group = thread_group(thread.name)
        on_screen = thread.ident == _main_ident
        items = list(table.items())
        table.clear()
        for name, rec in items:
            row = rows.get(name)
            if row is None:
                row = rows[name] = [0, 0.0, 0.0, 0, 0.0, 0, collections.Counter()]
            row[0] += rec[0]
            row[1] += rec[1]
            row[2] = max(row[2], rec[2])
            if on_screen:
                row[3] += rec[0]
                row[4] += rec[1]
            row[5] += rec[3]
            row[6][group] += rec[0]
    return rows


def timed(name, fn):
    """fn wrapped so every call is counted under name with its time, the screen thread's share and the threads that called it."""
    @functools.wraps(fn)
    def _timed(*args, **kwargs):
        started = time.perf_counter()
        failed = True
        try:
            result = fn(*args, **kwargs)
            failed = False
            return result
        finally:
            note(name, time.perf_counter() - started)
            if failed:
                _note_error(name)
    _timed.__health_wrapped__ = fn
    return _timed


def time_functions(namespace, names, prefix=""):
    """Wraps the named functions of a namespace (a module's globals) with timed(); a name that is not there writes one line; returns how many were wrapped."""
    count = 0
    for name in names:
        fn = namespace.get(name)
        if not callable(fn):
            log.warning("[HEALTH] %s%s is not in that script, it is not timed", prefix, name)
            continue
        if getattr(fn, "__health_wrapped__", None) is not None:
            continue
        namespace[name] = timed(prefix + name, fn)
        count += 1
    return count


# ============================================================================
# SECTION: Watched values and containers
# ============================================================================


_values = []
_containers = []
_last_sizes = {}
_failed_reads = set()


def watch_value(name, read):
    """Adds a number or short text (a queue length, a load's age) to every report's queue line."""
    _values.append((name, read))


def watch_containers(namespace, prefix=""):
    """Adds every module-level dict, list, set and deque of a namespace to the memory line, so the biggest and the fastest-growing show."""
    _containers.append((namespace, prefix))


def _read(name, read):
    try:
        return read()
    except Exception as error:
        if name not in _failed_reads:
            _failed_reads.add(name)
            log.warning("[HEALTH] could not read %s for the report (left out from now on): %s", name, error)
        return None


# ============================================================================
# SECTION: Garbage collection timing
# ============================================================================


_gc_started = [None]
_gc_events = collections.deque(maxlen=200)


_gc_interval = [0, 0.0, 0.0, None]


def _snapshot(items):
    """A list copy of a deque that another thread may be changing at the same moment, tried a few times; an empty list when it never settles."""
    # WARNING: a deque changed during the copy raises RuntimeError; that is the other thread's normal work, so the copy is only tried again.
    for _attempt in range(5):
        try:
            return list(items)
        except RuntimeError:
            continue
    return []


def _gc_callback(phase, info):
    if phase == "start":
        _gc_started[0] = time.perf_counter()
        return
    started, _gc_started[0] = _gc_started[0], None
    if started is None:
        return
    took = time.perf_counter() - started
    _gc_events.append((time.monotonic(), took, info.get("generation"), threading.current_thread().name))
    _gc_interval[0] += 1
    _gc_interval[1] += took
    if took > _gc_interval[2]:
        _gc_interval[2] = took
        _gc_interval[3] = info.get("generation")


# ============================================================================
# SECTION: The monitor
# ============================================================================


class _Monitor:
    """The HealthMonitor thread: looks at every thread every sample, explains screen stalls, reports stuck threads and locks, and writes the report block."""

    def __init__(self):
        self.ident = None
        self.seen = {}
        self.names = {}
        self.natives = {}
        self.ring = collections.deque()
        self.profile = collections.Counter()
        self.profile_total = collections.Counter()
        self.gap_requests = collections.deque()
        self.explained_at = collections.deque()
        self.last_dump = -1e9
        self.last_report = time.monotonic()
        self.last_names = 0.0
        self.last_slow_checks = 0.0
        self.stuck_reports = 0
        self._stuck_last = {}
        self.worst_gap = (0, "")
        self.peak_threads = 0
        self.peak_rss = 0
        self.report_threads = None
        self.report_thread = None
        self.cpu_last = None
        self.thread_cpu_last = {}
        self.process = _psutil.Process() if _psutil is not None else None
        self.rss_last = None
        self.sys_times_last = {}
        self.cpu_ring = collections.deque()
        self.cpu_ring_at = 0.0
        self.loud_at = collections.deque()
        self.program_times_last = {}
        self.sensor_retry_at = 0.0
        self.sensor_note_made = False
        self.gpu_tool = shutil.which("nvidia-smi")
        self.hottest = 0.0

    def refresh_names(self):
        threads = threading.enumerate()
        self.names = {t.ident: t.name for t in threads}
        self.natives = {t.ident: getattr(t, "native_id", None) for t in threads}

    def sample(self, now, keep=True):
        """One look at every thread; returns each thread's (place, kind) when keep is true, otherwise nothing; no frame is kept past the look."""
        # WARNING: owner log 2026-11-18 (virtual screen locked at frame 1913 on Static): a frame held by this thread keeps the locals of a screen-thread function that returns meanwhile, and a pixel view among them keeps the screen locked; the screen thread is read first and its frame dropped at once, and the others are read without keeping any.
        frames = sys._current_frames()
        frames.pop(self.ident, None)
        order = [_main_ident] if _main_ident in frames else []
        order.extend(ident for ident in frames if ident != _main_ident)
        looks = {}
        frame = None
        try:
            for ident in order:
                frame = frames.pop(ident)
                key = (id(frame), frame.f_lasti)
                seen = self.seen.get(ident)
                if seen is None or seen[0] != key:
                    place, kind = where(frame)
                    seen = self.seen[ident] = [key, now, False, place, kind, None]
                frame = None
                looks[ident] = (seen[3], seen[4])
        finally:
            frame = None
            frames.clear()
        screen = looks.get(_main_ident)
        running = []
        if screen is not None:
            self.profile[("screen", screen[0])] += 1
            self.profile_total["screen"] += 1
        for ident, (place, kind) in looks.items():
            if ident != _main_ident and kind == "call":
                group = thread_group(self.names.get(ident, "?"))
                running.append((group, place))
                self.profile[(group, place)] += 1
                self.profile_total[group] += 1
        self.ring.append((now, screen, running))
        while self.ring and now - self.ring[0][0] > _RING_S:
            self.ring.popleft()
        return looks if keep else None

    def thread_cpu(self):
        """Seconds of CPU each thread has used, by thread id, or None without psutil."""
        if self.process is None:
            return None
        try:
            per_native = {t.id: t.user_time + t.system_time for t in self.process.threads()}
        except Exception as error:
            log.warning("[HEALTH] reading each thread's CPU use failed: %s", error)
            return None
        return {ident: per_native.get(native) for ident, native in self.natives.items()}

    def slow_checks(self, now, looks):
        """Once a second: stuck threads, long-held locks, ended threads forgotten."""
        for ident in list(self.seen):
            if ident not in looks:
                del self.seen[ident]
        cpu = None
        for ident in looks:
            seen = self.seen.get(ident)
            if ident == self.ident or seen is None or seen[2]:
                continue
            still = now - seen[1]
            name = self.names.get(ident, "?")
            if ident == _main_ident:
                if still >= _SCREEN_STUCK_S:
                    seen[2] = True
                    self.report_stuck_now(ident, name, still, "the screen thread")
                continue
            kind = seen[4]
            limit = _JOB_WAIT_WARN_S if kind == "wait" else _STUCK_S
            if still < limit or any(name.startswith(n) or thread_group(name) == n for n in _NEVER_STUCK):
                continue
            if kind == "wait" and not name.startswith(_JOB_STARTS):
                continue
            if kind == "call":
                # WARNING: a thread working inside one long call (decoding, a database read) sits on one line too; only a thread whose CPU time has stopped rising is stuck.
                if cpu is None:
                    cpu = self.thread_cpu() or {}
                used = cpu.get(ident)
                if used is not None:
                    if seen[5] is None:
                        seen[5] = used
                        continue
                    if used - seen[5] > 0.02:
                        seen[5] = used
                        seen[1] = now
                        continue
            seen[2] = True
            self.report_stuck_now(ident, name, still, {"call": "a thread", "lock": "a thread waiting for a lock", "wait": "a job thread waiting"}[kind])
        for lock in _watched_locks:
            held = lock.held_now()
            if held is None or held[0] < _LOCK_HOLD_WARN_S or lock.warned_since == lock._since or lock.name in _LOCKS_SLOW_BY_DESIGN:
                continue
            lock.warned_since = lock._since
            owner_look = looks.get(held[1])
            log.warning("[HEALTH LOCK] %s held %.1fs so far by %s, taken at %s, now at %s; %d thread(s) waiting for it",
                        lock.name, held[0], self.names.get(held[1], "?"), held[2],
                        owner_look[0] if owner_look is not None else "?", lock.waiting)

    def report_stuck_now(self, ident, name, still, what):
        """Reads one thread's frame only for its stuck report and drops it straight after."""
        frame = sys._current_frames().get(ident)
        try:
            if frame is not None:
                self.report_stuck(name, frame, still, what)
        finally:
            frame = None

    def report_stuck(self, name, frame, still, what):
        self.stuck_reports += 1
        # WARNING: owner 2026-11-15: a thread that gets stuck again and again (the share relay on a slow share: 106 reports and 33 stack dumps in one log) is written in full once every _STUCK_REPEAT_S; the times in between are only counted and the count is in the next full report.
        _now = time.monotonic()
        _last = self._stuck_last.get(name)
        if _last is not None and _now - _last[0] < _STUCK_REPEAT_S:
            self._stuck_last[name] = (_last[0], _last[1] + 1)
            return
        _more = _last[1] if _last is not None else 0
        self._stuck_last[name] = (_now, 0)
        log.warning("[HEALTH STUCK] %s, %s, has not moved for %.0fs%s. Where it is:\n%s", what, name, still,
                    "" if not _more else " (it was stuck %d more time(s) since the last report)" % _more, _stack_text(frame))
        self.dump_all("%s %s has not moved for %.0fs" % (what, name, still))

    def dump_all(self, reason):
        now = time.monotonic()
        if now - self.last_dump < _DUMP_MIN_GAP_S:
            return
        self.last_dump = now
        parts = []
        frames = sys._current_frames()
        try:
            for ident, frame in frames.items():
                if ident == self.ident:
                    continue
                parts.append("--- %s:\n%s" % (self.names.get(ident, "?"), _stack_text(frame, limit=12)))
        finally:
            frame = None
            frames.clear()
        log.warning("[HEALTH DUMP] %s; every thread's stack follows:\n%s", reason, "\n".join(parts))

    def keep_cpu_reading(self, now):
        """Every HEALTH_STALL_CPU_EVERY_SECONDS: each thread's CPU seconds and the whole program's, kept HEALTH_RING_SECONDS, so a long screen gap can say which thread used the processor through it."""
        if self.process is None or now - self.cpu_ring_at < _STALL_CPU_EVERY_S:
            return
        self.cpu_ring_at = now
        try:
            times = self.process.cpu_times()
            per_thread = self.thread_cpu() or {}
        except Exception as error:
            _log_swallowed("health_monitor.keep_cpu_reading", error)
            return
        self.cpu_ring.append((now, per_thread, times.user + times.system))
        while self.cpu_ring and now - self.cpu_ring[0][0] > _RING_S:
            self.cpu_ring.popleft()

    def gap_cpu_text(self, start, end):
        """Which threads used the processor from the last CPU reading before start until now: the busiest Python threads in ms, the program's other threads (VLC's decoders, the graphics driver, the caption model's helpers inside this process) together, and the whole program; empty without readings."""
        if self.process is None or not self.cpu_ring:
            return ""
        base = None
        for reading in self.cpu_ring:
            if reading[0] <= start:
                base = reading
        if base is None:
            base = self.cpu_ring[0]
        try:
            times = self.process.cpu_times()
            now_threads = self.thread_cpu() or {}
        except Exception as error:
            _log_swallowed("health_monitor.gap_cpu_text", error)
            return ""
        span = max(0.001, time.monotonic() - base[0])
        used = []
        python_total = 0.0
        for ident, cpu in now_threads.items():
            before = base[1].get(ident)
            if cpu is None or before is None:
                continue
            delta = max(0.0, cpu - before)
            python_total += delta
            used.append((delta, self.names.get(ident, "?")))
        used.sort(reverse=True)
        program = max(0.0, (times.user + times.system) - base[2])
        top = ", ".join("%s %d ms" % (name, delta * 1000) for delta, name in used[:_PROFILE_TOP] if delta >= 0.01) or "no Python thread used 10 ms"
        return ("; CPU over the last %.1fs (%d cores): %s; the program's other threads (VLC, graphics driver, helpers) %d ms; the whole program %d ms (%.0f%% of one core)"
                % (span, _psutil.cpu_count() or 0, top, max(0.0, program - python_total) * 1000, program * 1000, 100.0 * program / span))

    def explain(self, end, gap_ms, label):
        if gap_ms > self.worst_gap[0]:
            self.worst_gap = (gap_ms, label)
        # WARNING: owner 2026-11-26, "add what logs you need to find the freeze": a gap of HEALTH_STALL_LOUD_MS or more is always written, as a WARNING with each thread's CPU, outside the per-minute count of the short ones; [HEALTH STALL] INFO lines stay quiet in app_log.txt.
        loud = gap_ms >= _STALL_LOUD_MS
        if loud:
            while self.loud_at and end - self.loud_at[0] > 60.0:
                self.loud_at.popleft()
            if len(self.loud_at) >= _STALL_LOUD_MAX_PER_MINUTE:
                loud = False
            else:
                self.loud_at.append(end)
        if not loud:
            while self.explained_at and end - self.explained_at[0] > 60.0:
                self.explained_at.popleft()
            if len(self.explained_at) >= _EXPLAIN_MAX_PER_MINUTE:
                return
            self.explained_at.append(end)
        start = end - gap_ms / 1000.0
        looks = [s for s in _snapshot(self.ring) if start - _SAMPLE_S <= s[0] <= end]
        screen = collections.Counter(s[1][0] for s in looks if s[1] is not None)
        others = collections.Counter("%s in %s" % item for s in looks for item in s[2])
        gcs = [e for e in _snapshot(_gc_events) if start <= e[0] <= end + 0.05 and e[1] >= 0.01]
        screen_text = ", ".join("%s %d" % kv for kv in screen.most_common(3)) or "no looks taken"
        others_text = ", ".join("%s %d" % kv for kv in others.most_common(_PROFILE_TOP)) or "none"
        gc_text = ("; garbage collection ran %s" % ", ".join("%.0f ms (generation %s, on %s)" % (e[1] * 1000, e[2], e[3]) for e in gcs)) if gcs else ""
        expected = max(1, int(gap_ms / 1000.0 / _SAMPLE_S))
        few_text = ("; only %d of about %d looks could be taken, so one thread held Python without a break for most of the gap (one long step, most likely the place named first)" % (len(looks), expected)) if len(looks) * 3 < expected else ""
        cpu_text = self.gap_cpu_text(start, end) if loud else ""
        (log.warning if loud else log.info)(
            "[HEALTH STALL] %d ms screen gap%s: of %d looks the screen thread was in %s; other threads running app code then: %s%s%s%s",
            gap_ms, (" (%s)" % label) if label else "", len(looks), screen_text, others_text, gc_text, few_text, cpu_text)

    def take_snapshot(self, now=None):
        """What the report needs from the looks, taken on the monitor thread so the looks can go on while the report is written."""
        now = time.monotonic() if now is None else now
        span = max(1e-6, now - self.last_report)
        self.last_report = now
        threads = threading.enumerate()
        self.peak_threads = max(self.peak_threads, len(threads))
        idents = {t.ident for t in threads}
        started = ended = 0
        if self.report_threads is not None:
            started = len(idents - self.report_threads)
            ended = len(self.report_threads - idents)
        self.report_threads = idents
        jobs = sorted(((now - self.seen[t.ident][1], t.name) for t in threads
                       if t.name.startswith(_JOB_STARTS) and t.ident in self.seen), reverse=True)[:5]
        profile, totals = self.profile, self.profile_total
        self.profile, self.profile_total = collections.Counter(), collections.Counter()
        return {"span": span, "threads": threads, "started": started, "ended": ended, "jobs": jobs, "profile": profile, "totals": totals}

    def report(self, final_reason=None, snap=None):
        snap = self.take_snapshot() if snap is None else snap
        span, threads, jobs = snap["span"], snap["threads"], snap["jobs"]
        log.info("[HEALTH THREADS] %d alive (%d started, %d ended in %.0fs): %s%s",
                 len(threads), snap["started"], snap["ended"], span, thread_groups_text(threads),
                 ("; job threads on one line longest: " + ", ".join("%s %.0fs" % (n, s) for s, n in jobs)) if jobs else "")
        self.report_cpu(span, threads)
        self.report_profile(snap["profile"], snap["totals"])
        self.report_memory(span)
        self.report_vitals(span)
        self.report_locks()
        self.report_work()
        self.report_values()
        if final_reason is not None:
            log.info("[HEALTH SUMMARY] %s: longest screen gap %d ms%s, %d stuck report(s), most threads at once %d, most memory %s",
                     final_reason, self.worst_gap[0], (" (%s)" % self.worst_gap[1]) if self.worst_gap[1] else "",
                     self.stuck_reports, self.peak_threads,
                     ("%.0f MB" % (self.peak_rss / 1048576.0)) if self.peak_rss else "unknown")

    def report_cpu(self, span, threads):
        if self.process is None:
            return
        try:
            times = self.process.cpu_times()
            used = times.user + times.system
            per_thread = {t.id: t.user_time + t.system_time for t in self.process.threads()}
            system = self.system_cpu_pct() or 0.0
        except Exception as error:
            log.warning("[HEALTH] reading the CPU use failed: %s", error)
            return
        native = {getattr(t, "native_id", None): t.name for t in threads}
        by_group = collections.Counter()
        for tid, total in per_thread.items():
            before = self.thread_cpu_last.get(tid)
            if before is not None and total >= before:
                by_group[thread_group(native.get(tid, "not a Python thread (VLC, SDL, drivers)"))] += total - before
        self.thread_cpu_last = per_thread
        if self.cpu_last is not None:
            app = (used - self.cpu_last) / span * 100.0
            top = ", ".join("%s %.0f%%" % (g, s / span * 100.0) for g, s in by_group.most_common(8) if s / span >= 0.005)
            log.info("[HEALTH CPU] the app used %.0f%% of one core (%d cores), the whole PC %.0f%%; by thread: %s",
                     app, _psutil.cpu_count() or 0, system, top or "nothing measurable")
        self.cpu_last = used

    def system_cpu_pct(self, slot="cpu"):
        """The whole PC's busy percent since the last call for the same slot, from this monitor's own counters, so another caller of psutil.cpu_percent (or another line of this monitor) can not reset what this reads; None on a slot's first call."""
        # WARNING: psutil.cpu_percent(None) measures since the last call by anyone, and the governor calls it too, so this line read 0% in 946 of 960 reports; the counters are kept here instead, one pair per line that reads them (owner logs 2026-11-26: [HEALTH VITALS] still used psutil.cpu_percent and read 0% on every line).
        times = _psutil.cpu_times()
        total = sum(times)
        idle = times.idle
        before = self.sys_times_last.get(slot)
        self.sys_times_last[slot] = (total, idle)
        if before is None or total <= before[0]:
            return None
        return max(0.0, min(100.0, 100.0 * (1.0 - (idle - before[1]) / (total - before[0]))))

    def read_windows_sensors(self):
        """Temperatures and the CPU clock Windows reports without administrator rights, as text parts; empty when it reports none."""
        if os.name != "nt":
            return []
        script = ("$ErrorActionPreference='SilentlyContinue';$o=@{};"
                  "$o.thermal=@(Get-CimInstance Win32_PerfFormattedData_Counters_ThermalZoneInformation | Select-Object Name,Temperature);"
                  "$o.cpu=@(Get-CimInstance Win32_PerfFormattedData_Counters_ProcessorInformation -Filter \"Name='_Total'\" | Select-Object PercentofMaximumFrequency,PercentProcessorPerformance);"
                  "$o.acpi=@(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature | Select-Object InstanceName,CurrentTemperature);"
                  "$o | ConvertTo-Json -Depth 4 -Compress")
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                              timeout=_VITALS_TIMEOUT_S, creationflags=0x08000000)
        _helper_failed_once("the Windows sensor read (PowerShell)", done)
        out = (done.stdout or "").strip()
        if not out:
            return []
        data = json.loads(out)
        parts, hottest = [], 0.0
        for zone in data.get("thermal") or []:
            kelvin = zone.get("Temperature")
            if kelvin:
                celsius = float(kelvin) - 273.15
                hottest = max(hottest, celsius)
                parts.append("thermal zone %s %.0f C" % (str(zone.get("Name", "?")).split("\\")[-1], celsius))
        for zone in data.get("acpi") or []:
            tenths = zone.get("CurrentTemperature")
            if tenths:
                celsius = float(tenths) / 10.0 - 273.15
                hottest = max(hottest, celsius)
                parts.append("ACPI zone %s %.0f C" % (str(zone.get("InstanceName", "?")).split("\\")[-1][-8:], celsius))
        for cpu in data.get("cpu") or []:
            clock = cpu.get("PercentofMaximumFrequency")
            if clock is not None:
                parts.append("CPU clock %s%% of its maximum%s" % (clock, " (SLOWED DOWN)" if float(clock) < _CPU_SLOWED_PERCENT else ""))
        self.hottest = hottest
        return parts

    def read_gpu(self):
        """The NVIDIA graphics card's temperature, load and power through nvidia-smi, or ''."""
        if not self.gpu_tool:
            return ""
        done = subprocess.run([self.gpu_tool, "--query-gpu=name,temperature.gpu,utilization.gpu,clocks.sm,power.draw", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=_VITALS_TIMEOUT_S, creationflags=0x08000000 if os.name == "nt" else 0)
        _helper_failed_once("the graphics card read (nvidia-smi)", done)
        out = (done.stdout or "").strip()
        fields = [f.strip() for f in out.splitlines()[0].split(",")] if out else []
        if len(fields) < 5:
            return ""
        try:
            if float(fields[1]) >= _HOT_CELSIUS:
                self.hottest = max(self.hottest, float(fields[1]))
        except ValueError as error:
            _log_swallowed("health_monitor: reading the graphics card temperature", error)
        return "graphics card %s %s C, %s%% busy, %s MHz, %s W" % (fields[0], fields[1], fields[2], fields[3], fields[4])

    def busiest_programs(self, span):
        """The busiest other programs on the PC since the last look, as 'name percent-of-one-core'; on Windows from one snapshot of every process (_windows_process_times)."""
        mine = os.getpid()
        now, rows = {}, []
        for pid, name, used in (_windows_process_times() if os.name == "nt" else _psutil_process_times()):
            if pid in (0, mine):
                continue
            now[pid] = used
            before = self.program_times_last.get(pid)
            if before is not None and used > before:
                rows.append(((used - before) / span * 100.0, name or "?"))
        self.program_times_last = now
        merged = collections.Counter()
        for percent, name in rows:
            merged[name] += percent
        return ", ".join("%s %.0f%%" % (n, v) for n, v in merged.most_common(_VITALS_TOP_PROGRAMS) if v >= _BUSY_PROGRAM_MIN_PERCENT)

    def report_vitals(self, span):
        """One [HEALTH VITALS] line a minute: the PC's CPU load, clock and temperatures, graphics card, memory, free disk and the busiest other programs; the log is then written through to the disk so the last minutes survive a power cut."""
        # WARNING: this runs on the HealthReport thread only; the Windows questions are slow (a second or more) and are never asked from the screen thread. The log is forced to the disk here because a PC that loses power or freezes loses the lines still held in Windows' write cache (the log ended 3 minutes before a 2026-11-08 shutdown).
        if _psutil is None:
            return
        parts = []
        self.hottest = 0.0
        try:
            memory = _psutil.virtual_memory()
            swap = _psutil.swap_memory()
            # WARNING: owner 2026-11-15: the average of ALL cores (100% = every core full) since the previous vitals line; the per-program figures below are percent of ONE core. psutil's first call has no earlier call to measure from, so the first line leaves it out.
            _load = self.system_cpu_pct("vitals")
            if _load is not None:
                parts.append("PC load %.0f%% of all cores over the last minute" % _load)
            parts.append("memory %.0f%% used, %.1f GB free, page file %.0f%% used" % (memory.percent, memory.available / 1073741824.0, swap.percent))
            parts.append("busiest other programs: %s" % (self.busiest_programs(span) or "none above %.0f%%" % _BUSY_PROGRAM_MIN_PERCENT))
            root = os.path.abspath(os.sep) if os.name != "nt" else os.path.splitdrive(os.path.abspath(sys.argv[0]))[0] + "\\"
            disk = _psutil.disk_usage(root)
            parts.append("app drive %.0f%% free" % (100.0 - disk.percent))
        except Exception as error:
            log.warning("[HEALTH] reading the memory and programs for the vitals line failed: %s", error)
        if time.monotonic() >= self.sensor_retry_at:
            try:
                sensors = self.read_windows_sensors()
                gpu = self.read_gpu()
                if gpu:
                    sensors.append(gpu)
                if not sensors:
                    self.sensor_retry_at = time.monotonic() + _VITALS_RETRY_S
                    if not self.sensor_note_made:
                        self.sensor_note_made = True
                        log.info("[HEALTH VITALS] this PC gives no temperature or clock readings without administrator rights; the other readings go on, and Windows' own event log is the place to look for a heat shutdown")
                parts = sensors + parts
            except Exception as error:
                self.sensor_retry_at = time.monotonic() + _VITALS_RETRY_S
                log.warning("[HEALTH] reading the temperature and clock failed (asked again in %.0f s): %s", _VITALS_RETRY_S, error)
        hot = self.hottest >= _HOT_CELSIUS
        log.log(logging.WARNING if hot else logging.INFO, "[HEALTH VITALS]%s %s", " HOT:" if hot else "", "; ".join(parts))
        sync_logs()

    def report_profile(self, profile, totals):
        if not totals:
            return
        parts = []
        for group, total in totals.most_common(6):
            places = sorted(((n, place) for (g, place), n in profile.items() if g == group), reverse=True)[:_PROFILE_TOP]
            parts.append("%s (%d looks): %s" % (group, total, ", ".join("%s %.0f%%" % (place, n * 100.0 / total) for n, place in places)))
        log.info("[HEALTH PROFILE] where the time went, by the looks taken while each thread was running: %s", " | ".join(parts))

    def report_memory(self, span):
        rss_text = "unknown"
        if self.process is not None:
            try:
                rss = self.process.memory_info().rss
                self.peak_rss = max(self.peak_rss, rss)
                change = "" if self.rss_last is None else " (%+.0f MB in %.0fs)" % ((rss - self.rss_last) / 1048576.0, span)
                self.rss_last = rss
                rss_text = "%.0f MB%s, most %.0f MB" % (rss / 1048576.0, change, self.peak_rss / 1048576.0)
            except Exception as error:
                log.warning("[HEALTH] reading the memory use failed: %s", error)
        sizes = {}
        for namespace, prefix in _containers:
            for name, value in list(namespace.items()):
                if isinstance(value, (dict, list, set, collections.deque)) and not name.startswith("__"):
                    try:
                        sizes[prefix + name] = len(value)
                    except Exception as error:
                        log.warning("[HEALTH] could not count %s%s: %s", prefix, name, error)
        biggest = sorted(sizes.items(), key=lambda kv: -kv[1])[:8]
        grew = sorted(((n - _last_sizes.get(k, n), k) for k, n in sizes.items() if n - _last_sizes.get(k, n) > 0), reverse=True)[:6]
        _last_sizes.clear()
        _last_sizes.update(sizes)
        gc_runs, gc_total, gc_max, gc_gen = _gc_interval
        _gc_interval[:] = [0, 0.0, 0.0, None]
        log.info("[HEALTH MEMORY] the app holds %s; garbage collection ran %d time(s), %.0f ms in all, longest %.0f ms (generation %s); biggest stores: %s; grew most: %s",
                 rss_text, gc_runs, gc_total * 1000, gc_max * 1000, gc_gen,
                 ", ".join("%s %d" % kv for kv in biggest) or "none",
                 ", ".join("%s +%d" % (k, d) for d, k in grew) or "nothing grew")

    def report_locks(self):
        busy = [lock for lock in _watched_locks if lock.contended or lock.hold_max >= 0.05]
        busy.sort(key=lambda lock: -(lock.wait_max + lock.hold_max))
        if busy:
            log.info("[HEALTH LOCKS] %s", "; ".join(
                "%s taken %d, waited for %d time(s) (%.0f ms in all, longest %.0f ms), longest hold %.0f ms at %s"
                % (lock.name, lock.taken, lock.contended, lock.wait_total * 1000, lock.wait_max * 1000,
                   lock.hold_max * 1000, lock.hold_max_at or "?") for lock in busy[:10]))
        for lock in _watched_locks:
            lock._reset_stats()

    def report_work(self):
        rows = sorted(take_work().items(), key=lambda kv: -kv[1][1])
        if rows:
            log.info("[HEALTH WORK] %s", "; ".join(
                "%s %d run(s) %.2fs in all, longest %.0f ms%s%s, by %s"
                % (name, rec[0], rec[1], rec[2] * 1000,
                   (", screen thread %d run(s) %.2fs" % (rec[3], rec[4])) if rec[3] else "",
                   (", %d failed" % rec[5]) if rec[5] else "",
                   ", ".join("%s %d" % kv for kv in rec[6].most_common(3))) for name, rec in rows[:16]))

    def report_values(self):
        parts = []
        for name, read in _values:
            value = _read(name, read)
            if value is not None:
                parts.append("%s %s" % (name, value))
        if parts:
            log.info("[HEALTH QUEUES] %s", ", ".join(parts))

    def run(self):
        self.ident = threading.get_ident()
        self.refresh_names()
        while True:
            failed = False
            try:
                time.sleep(_SAMPLE_S)
                now = time.monotonic()
                if now - self.last_names >= 1.0:
                    self.refresh_names()
                    self.last_names = now
                checks_due = now - self.last_slow_checks >= 1.0
                looks = self.sample(now, keep=checks_due)
                self.keep_cpu_reading(now)
                while self.gap_requests:
                    end, gap_ms, label = self.gap_requests.popleft()
                    self.explain(end, gap_ms, label)
                if checks_due:
                    self.last_slow_checks = now
                    self.slow_checks(now, looks)
                if now - self.last_report >= _REPORT_S and (self.report_thread is None or not self.report_thread.is_alive()):
                    # WARNING: the report reads every thread's CPU time and every store's size; written on its own thread so the looks (and the stall explanations) never pause for it.
                    snap = self.take_snapshot(now)
                    self.report_thread = threading.Thread(target=self.report, kwargs={"snap": snap}, daemon=True, name="HealthReport")
                    self.report_thread.start()
            except Exception as error:
                _tb = traceback.extract_tb(error.__traceback__)[-1:] if error.__traceback__ is not None else []
                log.warning("[HEALTH] the monitor pass failed (tried again next pass): %s%s", error,
                            (" (at %s:%s %s)" % (os.path.basename(_tb[0].filename), _tb[0].lineno, _tb[0].name)) if _tb else "")
                failed = True
            if failed:
                time.sleep(1.0)


# ============================================================================
# SECTION: Written through to the disk, and Windows' own shutdown record
# ============================================================================


def sync_logs():
    """Forces every log file to the disk, so the last lines survive a power cut or a freeze."""
    for handler in list(logging.getLogger().handlers):
        stream = getattr(handler, "stream", None)
        try:
            handler.flush()
            if stream is not None and hasattr(stream, "fileno"):
                os.fsync(stream.fileno())
        except Exception as error:
            _log_swallowed("health_monitor: writing the log through to the disk", error)


def log_previous_shutdown_events():
    """After an unclean exit: reads Windows' own record of how the PC went down (power loss or freeze, a restart, a blue screen) and logs it, so the cause shows next to the app's own log."""
    if os.name != "nt":
        return
    query = "*[System[(EventID=41 or EventID=6008 or EventID=1074 or EventID=1001 or EventID=6006 or EventID=6005)]]"
    try:
        done = subprocess.run(["wevtutil", "qe", "System", "/q:" + query, "/c:%d" % _SHUTDOWN_EVENTS_READ, "/rd:true", "/f:xml"],
                              capture_output=True, text=True, timeout=_VITALS_TIMEOUT_S, creationflags=0x08000000)
        _helper_failed_once("the event log read (wevtutil)", done)
        out = done.stdout or ""
    except Exception as error:
        log.warning("[BOOT EVENTS] could not read Windows' event log: %s", error)
        return
    meaning = {"41": "the PC restarted without a clean shutdown (power cut, freeze, heat shutdown or the power button held)",
               "6008": "the previous shutdown was unexpected", "1074": "a restart or shutdown was asked for",
               "1001": "Windows recorded a crash (blue screen)", "6006": "the event log stopped (a clean shutdown)", "6005": "the event log started (Windows booted)"}
    events = re.findall(r"<Event .*?</Event>", out, re.S)
    if not events:
        log.info("[BOOT EVENTS] Windows' event log showed no recent shutdown events (it may need the app run as administrator to read them)")
        return
    for event in events:
        number = re.search(r"<EventID[^>]*>(\d+)<", event)
        when = re.search(r"SystemTime='([^']+)'", event)
        data = re.findall(r"<Data Name='(BugcheckCode|PowerButtonTimestamp|SleepInProgress|Reason|ShutdownReason|param1|param2|param5)'>([^<]*)<", event)
        code = number.group(1) if number else "?"
        log.warning("[BOOT EVENTS] Windows event %s at %s UTC: %s%s", code, (when.group(1)[:19] if when else "?"), meaning.get(code, "see Event Viewer"),
                    ("; " + ", ".join("%s=%s" % kv for kv in data if kv[1] not in ("", "0"))) if data else "")


# ============================================================================
# SECTION: Public calls
# ============================================================================


_monitor = None


def start():
    """Starts the HealthMonitor thread once; returns True when it runs."""
    global _monitor
    if not _ENABLED:
        log.info("[HEALTH] the health report is off (HEALTH_MONITOR_ENABLED in performance_governor.py)")
        return False
    if _monitor is not None:
        return True
    _monitor = _Monitor()
    if _gc_callback not in gc.callbacks:
        gc.callbacks.append(_gc_callback)
    threading.Thread(target=_monitor.run, daemon=True, name="HealthMonitor").start()
    log.info("[HEALTH START] looking at every thread every %.0f ms, a report every %.0fs; screen gaps of %d ms or more are explained; CPU and memory lines %s",
             _SAMPLE_S * 1000, _REPORT_S, _EXPLAIN_GAP_MS, "on" if _psutil is not None else "off (no psutil)")
    return True


def explain_gap(gap_ms, label=""):
    """Asks for one screen gap to be explained (what the screen thread and every other thread were doing in it); gaps under HEALTH_EXPLAIN_GAP_MS are ignored. Cheap enough to call every frame."""
    if _monitor is None or gap_ms < _EXPLAIN_GAP_MS:
        return
    _monitor.gap_requests.append((time.monotonic(), int(gap_ms), label))


def final_report(reason):
    """Writes the report block now and the whole-run summary; called when the app quits."""
    if _monitor is None:
        return
    try:
        _monitor.report(final_reason=reason)
    except Exception as error:
        log.warning("[HEALTH] the final report failed: %s", error)
