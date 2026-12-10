"""
speed.py: how hard the Organizer works the PC: for conversions and lookups.

It decides this itself ("auto", the default). Every few seconds it looks at the PC and picks:
    full       nothing else is busy, or you've stepped away: every core, above-normal priority, the graphics card decodes as
               well as encodes, two jobs at once
    balanced   other programs are using a fair share of the processor, or a laptop is on battery: one job at a time,
               normal priority, so the PC stays responsive
    gentle     a game or full-screen video is in front, or the processor is busy with other things: half the cores at low
               priority, slower lookups
A conversion that's already running changes priority on the spot. There's no manual setting: forcing full speed while other
things run is what slows a PC down, so it's always the Organizer's call (Settings shows what it's doing and why).
"""
import os, sys, time, threading, logging

log = logging.getLogger("scarlett.speed")
LEVELS = ("gentle", "balanced", "full")
NAMES = {"gentle": "Gentle", "balanced": "Balanced", "full": "Full speed"}
_auto = {"level": "full", "why": "starting up", "since": 0.0, "load": 0.0, "guard": False}
_tracked = []                     # FFmpeg and other heavy helpers she started: their priority follows the level

def why():
    """'full speed (nothing else is busy)' for Settings and the progress line"""
    return f"{NAMES[_auto['level']].lower()} ({_auto['why']})"

def level():
    """the level she's chosen right now"""
    return _auto["level"]

def load():
    """how much of the whole processor is in use right now (0..1, everything counted: ours and other programs'); 0 where it can't be read"""
    return _auto.get("load", 0.0)

def cores():
    return os.cpu_count() or 4

def ffmpeg_threads():
    """-threads for FFmpeg: all of them, or half when gentle"""
    return ["-threads", "0"] if level() != "gentle" else ["-threads", str(max(1, cores() // 2))]

def process_flags():
    """Windows priority for the programs she starts (FFmpeg): above normal, normal, or below normal; always below normal while
    the Retro TV Emulator is open, so its picture comes first"""
    if sys.platform != "win32": return 0
    if _auto.get("guard"): return 0x00004000
    return {"full": 0x00008000, "balanced": 0x00000020, "gentle": 0x00004000}[level()]

def hw_decode():
    """let the graphics card decode the video as well as encode it (much faster for big HEVC files)"""
    return level() != "gentle"

def parallel_jobs():
    return 2 if level() == "full" else 1


def lookup_gap():
    """seconds between Wikipedia/Wikidata requests (they turn away anyone faster than about 3 a second)"""
    return 0.8 if level() == "gentle" else 0.35



# ---------------------------------------------------------------- watching the PC (Windows), to decide on her own
class _Win:
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.c, self.w = ctypes, wintypes
        self.k, self.u = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32", use_last_error=True)
        FT = wintypes.FILETIME
        self.FT = FT
        self.k.GetSystemTimes.argtypes = [ctypes.POINTER(FT)] * 3
        self.k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(FT)] * 4
        self.k.OpenProcess.restype = wintypes.HANDLE; self.k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.u.GetForegroundWindow.restype = wintypes.HWND
        self.u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.u.MonitorFromWindow.restype = wintypes.HANDLE; self.u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        self.u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    @staticmethod
    def _n(ft): return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

    def system(self):
        """(busy, total) 100-ns ticks for the whole PC so far"""
        i, k, u = self.FT(), self.FT(), self.FT()
        self.k.GetSystemTimes(self.c.byref(i), self.c.byref(k), self.c.byref(u))
        total = self._n(k) + self._n(u)
        return total - self._n(i), total

    def proc_cpu(self, pid):
        h = self.k.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h: return 0
        try:
            a, b, k, u = self.FT(), self.FT(), self.FT(), self.FT()
            if not self.k.GetProcessTimes(h, self.c.byref(a), self.c.byref(b), self.c.byref(k), self.c.byref(u)): return 0
            return self._n(k) + self._n(u)
        finally: self.k.CloseHandle(h)


    def set_priority(self, pid, flag):
        h = self.k.OpenProcess(0x0200, False, pid)            # PROCESS_SET_INFORMATION
        if h:
            try: self.k.SetPriorityClass(h, flag)
            finally: self.k.CloseHandle(h)

    def fullscreen_other(self):
        """is something else (a game, a full-screen video) covering the whole screen?"""
        h = self.u.GetForegroundWindow()
        if not h: return False
        pid = self.w.DWORD(); self.u.GetWindowThreadProcessId(h, self.c.byref(pid))
        if pid.value == os.getpid(): return False
        buf = self.c.create_unicode_buffer(64); self.u.GetClassNameW(h, buf, 64)
        if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd"): return False          # the desktop itself
        r = self.w.RECT(); self.u.GetWindowRect(h, self.c.byref(r))
        class MI(self.c.Structure):
            _fields_ = [("cbSize", self.w.DWORD), ("rcMonitor", self.w.RECT), ("rcWork", self.w.RECT), ("dwFlags", self.w.DWORD)]
        mi = MI(); mi.cbSize = self.c.sizeof(MI)
        if not self.u.GetMonitorInfoW(self.u.MonitorFromWindow(h, 2), self.c.byref(mi)): return False
        m = mi.rcMonitor
        return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom

    def idle_seconds(self):
        class LII(self.c.Structure): _fields_ = [("cbSize", self.w.UINT), ("dwTime", self.w.DWORD)]
        lii = LII(); lii.cbSize = self.c.sizeof(LII)
        if not self.u.GetLastInputInfo(self.c.byref(lii)): return 0
        return max(0, (self.k.GetTickCount() - lii.dwTime) / 1000.0)

    def on_battery(self):
        class SPS(self.c.Structure):
            _fields_ = [("ACLineStatus", self.c.c_byte), ("BatteryFlag", self.c.c_byte), ("BatteryLifePercent", self.c.c_byte),
                        ("SystemStatusFlag", self.c.c_byte), ("BatteryLifeTime", self.w.DWORD), ("BatteryFullLifeTime", self.w.DWORD)]
        s = SPS()
        return bool(self.k.GetSystemPowerStatus(self.c.byref(s))) and s.ACLineStatus == 0

def decide(others, fullscreen, idle, battery):
    """the level for what she sees: others = share of the processor used by other programs (0..1)"""
    if fullscreen and idle < 300: return "gentle", "a full-screen game or video is in front"
    if others >= 0.6: return "gentle", f"other programs are using {others:.0%} of the processor"
    if battery: return "balanced", "on battery"
    if others >= 0.3 and idle < 300: return "balanced", f"other programs are using {others:.0%} of the processor"
    if idle >= 300: return "full", "you've stepped away"
    return "full", "nothing else is busy"

# ---------------------------------------------------------------- inside the Retro TV Emulator: its playback comes first
# WARNING: owner 2026-12-09: "video playback is still most important and should not get bogged down by that app converting stuff in the back
# ground but should run as many scans as it can at a time as it can"; the program's own smart throttle (its load level, written every few
# seconds to logs/temp/program_scan_state.json) decides how hard the Organizer may work, and the Organizer's word that it is working tells the
# program to keep to its quick scans (what airs now and next).
def _project():
    return os.environ.get("RTVE_PROJECT", "")

def program_state():
    """what the open Retro TV Emulator last reported (its load level, among others), or None when it is closed or not known"""
    base = _project()
    if not base: return None
    try:
        import server_scanner
        return server_scanner.read_program_scan_state(base)
    except Exception:
        log.debug("couldn't read the program's report", exc_info=True); return None

def program_pid():
    """the open Retro TV Emulator's process number (its own processor use is not "other programs": its own level speaks for it)"""
    base = _project()
    if not base: return None
    try:
        import server_service
        with open(os.path.join(server_service._logs_dir(base), server_service.PROGRAM_PID_NAME), encoding="ascii") as f: return int(f.read().strip())
    except Exception: return None

def with_program(want, reason, state):
    """the level once the open program has its say: its load level caps how hard the Organizer works (the reason stays the Organizer's own)"""
    if not state: return want, reason
    try:
        import performance_governor as G
        balanced_from, gentle_from = G.ORGANIZER_BALANCED_FROM_PROGRAM_LEVEL, G.ORGANIZER_GENTLE_FROM_PROGRAM_LEVEL
    except Exception:
        balanced_from, gentle_from = 2, 3
    lv = int(state.get("level") or 0)
    if lv >= gentle_from: return "gentle", reason
    if lv >= balanced_from and want == "full": return "balanced", reason
    return want, reason

def tell_program():
    """tell the program whether the Organizer is working now (it keeps to its quick scans meanwhile)"""
    base = _project()
    if not base: return
    try:
        import server_scanner, jobs
        server_scanner.write_organizer_state(base, jobs.busy())
    except Exception: log.debug("couldn't tell the program", exc_info=True)

def track(proc):
    """a heavy helper she started (FFmpeg): its priority follows the level, even mid-way through"""
    _tracked.append(proc)

def _apply_priority():
    if sys.platform != "win32": return
    live = [p for p in _tracked if p.poll() is None]
    _tracked[:] = live
    if not live: return
    try:
        w = _Win(); flag = process_flags()
        for p in live: w.set_priority(p.pid, flag)
    except Exception: log.debug("couldn't change priority", exc_info=True)

def _watch():
    if sys.platform != "win32":
        _auto.update(level="full", why="this PC can't be watched; full speed")
        return
    try: w = _Win()
    except Exception:
        log.warning("can't watch the PC; staying at full speed", exc_info=True); return
    last_sys, pending, seen = w.system(), None, {}
    while True:
        time.sleep(4)
        try:
            tell_program()
            state = program_state()
            if _auto["guard"] != (state is not None):
                _auto["guard"] = state is not None; _apply_priority()          # a conversion already running takes the new priority
            busy, total = w.system()
            mine = {os.getpid(), *(p.pid for p in list(_tracked) if p.poll() is None)}
            if state is not None and program_pid(): mine.add(program_pid())
            now = {pid: w.proc_cpu(pid) for pid in mine}
            d_ours = sum(max(0, t - seen[pid]) for pid, t in now.items() if pid in seen)
            seen = now
            d_total = max(1, total - last_sys[1]); d_busy = busy - last_sys[0]
            others = max(0.0, min(1.0, (d_busy - d_ours) / d_total))
            last_sys = (busy, total)
            _auto["load"] = max(0.0, min(1.0, d_busy / d_total))
            want, reason = decide(others, w.fullscreen_other() and state is None, w.idle_seconds(), w.on_battery())
            want, reason = with_program(want, reason, state)
            if want != _auto["level"]:
                if pending == want or LEVELS.index(want) < LEVELS.index(_auto["level"]):   # slow down at once, speed up when it lasts
                    old = _auto["level"]; _auto.update(level=want, why=reason, since=time.time()); pending = None
                    log.info("speed: %s -> %s (%s)", old, want, reason)
                    _apply_priority()
                else: pending = want
            else: _auto["why"] = reason; pending = None
        except Exception: log.debug("speed watch", exc_info=True)

def start():
    threading.Thread(target=_watch, name="speed", daemon=True).start()
