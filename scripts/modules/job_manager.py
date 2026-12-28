"""The one manager of the program's background jobs: every background job is started here by name, in a lane (what kind of work it is), runs only on the processors that are not kept for playback and channel changes, and takes its turn in its lane, so a weak PC runs fewer jobs side by side and more of them one after another. The screen, the video player and the channel change are never started here and never wait here."""
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core, so that we can properly manage things if they get slowed down due to a weak computer. merging threads and taking more turns to make it work vs running everything side by side"; "no it just stays away from the core/threads set aside for playback, channel changing. it makes sure nothing touches those").
import contextlib
import ctypes
import logging
import os
import threading
import time

log = logging.getLogger(__name__)

_lock = threading.Lock()
_running = {}
_lanes = {}
_said = {"pinned": False, "pin_failed": False}
_waited = {}


def _gov():
    try:
        import performance_governor as G
        return G
    except ImportError as exc:
        log.warning("[JOBS] the settings table could not be read (%s); each lane takes one job at a time", exc)
        return None


def lane_slots(lane):
    """How many jobs of a lane may run at once on this PC: JOB_LANE_SLOTS[lane][tier] (WEAK, LOW, REFERENCE, STRONG) in performance_governor.py; 1 when the lane or tier is not listed."""
    G = _gov()
    if G is None:
        return 1
    table = getattr(G, "JOB_LANE_SLOTS", {}).get(lane) or {}
    try:
        tier = G.get_profile().tier
    except Exception as exc:
        log.warning("[JOBS] the PC's tier could not be read (%s); lane %s takes one job at a time", exc, lane)
        tier = "WEAK"
    return max(1, int(table.get(tier, 1)))


def _lane(lane):
    with _lock:
        held = _lanes.get(lane)
        if held is None:
            held = _lanes[lane] = {"slots": lane_slots(lane), "busy": 0, "cond": threading.Condition(_lock), "queue": [], "holders": []}
        return held


def takes_turns(lane):
    """True for a lane whose one-off jobs take turns here (JOB_TURN_LANES); the heavy scans, probes and caption work take theirs at the governor's scan places and gates, so they take no second turn here."""
    G = _gov()
    return lane in tuple(getattr(G, "JOB_TURN_LANES", ("boot", "update")) if G is not None else ("boot", "update"))


@contextlib.contextmanager
def turn(lane, name):
    """Waits for the job's turn in its lane (first come, first served) and holds it while the job's work runs; a lane that takes no turns here (takes_turns) lets it straight through."""
    if not takes_turns(lane):
        yield
        return
    held = _lane(lane)
    asked = time.monotonic()
    G = _gov()
    longest = float(getattr(G, "JOB_TURN_MAX_WAIT_SECONDS", 60.0) if G is not None else 60.0)
    ticket = object()
    with _lock:
        held["queue"].append(ticket)
        while (held["busy"] >= held["slots"] or held["queue"][0] is not ticket) and time.monotonic() - asked < longest:
            held["cond"].wait(max(0.05, longest - (time.monotonic() - asked)))
        held["queue"].remove(ticket)
        holding = list(held["holders"])
        held["busy"] += 1
        held["holders"].append(name)
        held["cond"].notify_all()
    if time.monotonic() - asked >= longest:
        # WARNING: a job never waits for ever: a job that is waited on by the one holding its lane's turn would otherwise wait with it for good.
        log.warning("[JOBS] %s waited the longest a job may (%.0f s) for its turn in the %s lane and runs now beside %s", name, longest, lane, ", ".join(holding) or "the job holding it")
    waited = time.monotonic() - asked
    if waited >= float(getattr(G, "JOB_WAIT_LOG_SECONDS", 10.0) if G is not None else 10.0):
        count = _waited[name] = _waited.get(name, 0) + 1
        if count == 1 or count % 50 == 0:
            log.info("[JOBS] %s waited %.1f s for its turn in the %s lane (%d at a time on this PC)%s", name, waited, lane, held["slots"],
                     "" if count == 1 else " (%d times so far)" % count)
    began = time.monotonic()
    try:
        yield
    finally:
        with _lock:
            held["busy"] -= 1
            if name in held["holders"]:
                held["holders"].remove(name)
            held["cond"].notify_all()
        took = time.monotonic() - began
        if G is not None and took >= float(getattr(G, "JOB_LONG_TURN_LOG_SECONDS", 30.0)):
            log.info("[JOBS] %s held its turn in the %s lane for %.0f s", name, lane, took)


def _pin_this_thread():
    """Windows: keeps the calling thread off the processors kept for playback and channel changes (performance_governor.background_core_mask); nothing elsewhere or on a PC too small to keep any."""
    if os.name != "nt":
        return False
    G = _gov()
    if G is None:
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetCurrentThread.restype = ctypes.c_void_p
        kernel32.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        kernel32.SetThreadAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        kernel32.SetThreadAffinityMask.restype = ctypes.c_size_t
        own, system = ctypes.c_size_t(0), ctypes.c_size_t(0)
        if not kernel32.GetProcessAffinityMask(kernel32.GetCurrentProcess(), ctypes.byref(own), ctypes.byref(system)):
            raise OSError("GetProcessAffinityMask failed (error %d)" % ctypes.get_last_error())
        mask, kept = G.background_core_mask(own.value)
        if not mask:
            return False
        if not kernel32.SetThreadAffinityMask(kernel32.GetCurrentThread(), mask):
            raise OSError("SetThreadAffinityMask failed (error %d)" % ctypes.get_last_error())
        if not _said["pinned"]:
            _said["pinned"] = True
            log.info("[JOBS] background jobs run off the first %d of %d logical processor(s), kept for the screen, the video player and channel changes", kept, bin(own.value).count("1"))
        return True
    except Exception as exc:
        if not _said["pin_failed"]:
            _said["pin_failed"] = True
            log.warning("[JOBS] a background job could not be kept off the playback processors (it runs on every processor): %s", exc)
        return False


def start(name, target, args=(), kwargs=None, lane="misc", loop=False, daemon=True):
    """Starts a background job on a thread of its own named `name` (see thread) and returns the thread."""
    started = thread(name, target, args, kwargs, lane, loop, daemon)
    started.start()
    return started


def thread(name, target, args=(), kwargs=None, lane="misc", loop=False, daemon=True):
    """A background job's thread, not started yet (the caller starts it when it would have started its own): named `name`, kept off the playback processors, listed in running() while it runs; a one-off job (loop False) waits for its turn in its lane first, a long-running loop or a job others wait on holds no turn."""
    kwargs = dict(kwargs or {})

    def _run():
        _pin_this_thread()
        with _lock:
            _running[threading.get_ident()] = {"name": name, "lane": lane, "loop": bool(loop), "started": time.monotonic()}
        try:
            if loop:
                target(*args, **kwargs)
            else:
                with turn(lane, name):
                    target(*args, **kwargs)
        except Exception:
            log.exception("[JOBS] %s (%s lane) stopped with an error", name, lane)
        finally:
            with _lock:
                _running.pop(threading.get_ident(), None)

    return threading.Thread(target=_run, name=name, daemon=daemon)


def running():
    """[(name, lane, loop, seconds running)] of the background jobs running now, longest first."""
    now = time.monotonic()
    with _lock:
        jobs = [(j["name"], j["lane"], j["loop"], now - j["started"]) for j in _running.values()]
    return sorted(jobs, key=lambda j: -j[3])
