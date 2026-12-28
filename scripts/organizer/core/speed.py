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

On top of the level, the throttle (owner 2026-12-11: "THROTTLING THE SCAN DOWN TO WHAT THE COMPUTER CAN ACTUALLY HANDLE WITHOUT
STOPPING THE SCAN AND EVEN STOPPING IT UNTIL IT HAS WHAT IT NEEDS TO CONTINUE") lets the running conversions run only part of each
second: FFmpeg is paused and let go again many times a minute, so it keeps every frame it has made and is never started over. How
much of the time it runs follows the PC's temperature and the whole PC's load (FFmpeg's own included), and it is paused outright while
the PC is too hot, short of memory, or the drive it writes to is nearly full, and carries on by itself once it has room again.
"""
import os, sys, time, threading, logging, shutil, subprocess
# WARNING: logs.failed: a failure carried past is written down once
import logs

log = logging.getLogger("retro_tv.organizer.speed")
LEVELS = ("gentle", "balanced", "full")
NAMES = {"gentle": "Gentle", "balanced": "Balanced", "full": "Full speed"}
_auto = {"level": "full", "why": "starting up", "since": 0.0, "load": 0.0, "guard": False, "watching": False}
# WARNING: FFmpeg and other heavy helpers the Organizer started: their priority follows the level
_tracked = []
# WARNING: pid -> the file it writes (its drive's free space can pause it)
_dests = {}


def _g(name, fallback):
    try:
        import performance_governor as G
        return getattr(G, name, fallback)
    except Exception as _failed:
        logs.failed("speed._g", _failed)
        return fallback

# WARNING: the fallback numbers below must match the ORGANIZER_HEAT_*, ORGANIZER_LOAD_TARGET*, ORGANIZER_DUTY_*, ORGANIZER_MEMORY_*,
# WARNING: ORGANIZER_DISK_* and ORGANIZER_THROTTLE_REPORT_SECONDS values in performance_governor.py; they are used only when that module fails to import.
HEAT_TARGET_C = _g("ORGANIZER_HEAT_TARGET_C", 80.0)
HEAT_PAUSE_C = _g("ORGANIZER_HEAT_PAUSE_C", 95.0)
HEAT_RESUME_C = _g("ORGANIZER_HEAT_RESUME_C", 88.0)
HEAT_READ_S = _g("ORGANIZER_HEAT_READ_SECONDS", 10.0)
HEAT_STALE_S = _g("ORGANIZER_HEAT_STALE_SECONDS", 60.0)
HEAT_BACKOFF_STEP = _g("ORGANIZER_HEAT_BACKOFF_STEP", 0.05)
HEAT_BACKOFF_EVERY_S = _g("ORGANIZER_HEAT_BACKOFF_EVERY_SECONDS", 300.0)
HEAT_COOL_BELOW_C = _g("ORGANIZER_HEAT_COOL_BELOW_C", 3.0)
LOAD_TARGET = _g("ORGANIZER_LOAD_TARGET", 0.80)
LOAD_TARGET_WATCHING = _g("ORGANIZER_LOAD_TARGET_WATCHING", 0.55)
DUTY_MIN = _g("ORGANIZER_DUTY_MIN", 0.10)
DUTY_STEP_DOWN = _g("ORGANIZER_DUTY_STEP_DOWN", 0.10)
DUTY_STEP_UP = _g("ORGANIZER_DUTY_STEP_UP", 0.05)
DUTY_PERIOD_S = _g("ORGANIZER_DUTY_PERIOD_SECONDS", 1.0)
MEMORY_PAUSE_PCT = _g("ORGANIZER_MEMORY_PAUSE_PERCENT", 8.0)
MEMORY_RESUME_PCT = _g("ORGANIZER_MEMORY_RESUME_PERCENT", 15.0)
DISK_PAUSE_GB = _g("ORGANIZER_DISK_PAUSE_FREE_GB", 2.0)
DISK_RESUME_GB = _g("ORGANIZER_DISK_RESUME_FREE_GB", 4.0)
REPORT_S = _g("ORGANIZER_THROTTLE_REPORT_SECONDS", 60.0)

_throttle = {"duty": 1.0, "paused": None, "heat": None, "heat_at": 0.0, "logged_duty": 1.0, "logged_at": 0.0,
             "reported_at": 0.0, "held_total": 0.0, "no_heat_said": False}

def why():
    """'full speed (nothing else is busy)' for Settings and the progress line"""
    return f"{NAMES[_auto['level']].lower()} ({_auto['why']})"

def level():
    """the level chosen right now"""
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
    """Windows priority for the programs the Organizer starts (FFmpeg): above normal, normal, or below normal; always below normal while
    the Retro TV Emulator is open, so its picture comes first"""
    if sys.platform != "win32": return 0
    # WARNING: idle: its disk reads and writes wait for the channels' too
    if _auto.get("watching"): return 0x00000040
    if _auto.get("guard"): return 0x00004000
    return {"full": 0x00008000, "balanced": 0x00000020, "gentle": 0x00004000}[level()]

def hw_decode():
    """let the graphics card decode the video as well as encode it (much faster for big HEVC files)"""
    return level() != "gentle"

def parallel_jobs():
    return 2 if level() == "full" and duty() >= 1.0 else 1


def duty():
    """the share of each second the conversions may run now (1 = all of it, 0 = paused)"""
    return _throttle["duty"]


def paused():
    """why the conversions are paused right now, or None"""
    return _throttle["paused"]


def run_clock():
    """the clock less every second the conversions were held paused; FFmpeg's no-progress check uses it, so a paused film is never taken for a stuck one"""
    return time.time() - _throttle["held_total"]


# WARNING: ---------------------------------------------------------------- the throttle: how much of each second FFmpeg may run
def throttle_step(state, heat, load, load_target, memory_free_pct, disk_free_gb, now=None):
    """one look (every few seconds): works out the new share of each second the conversions run and whether they are paused, from the
    PC's hottest temperature (None when it can't be read), the whole PC's load (0..1, FFmpeg included), the load the PC is kept under,
    the memory free (percent, None unknown) and the least free space of the drives being written (GB, None unknown). Returns a list of
    events (kind, words) to log; changes state["duty"] and state["paused"]."""
    events = []
    was = state.get("paused")
    why = None
    # WARNING: once paused, it waits until the PC really has room again
    if was:
        if was.startswith("heat") and heat is not None and heat > HEAT_RESUME_C: why = was
        elif was.startswith("memory") and memory_free_pct is not None and memory_free_pct < MEMORY_RESUME_PCT: why = was
        elif was.startswith("disk") and disk_free_gb is not None and disk_free_gb < DISK_RESUME_GB: why = was
    if why is None:
        if heat is not None and heat >= HEAT_PAUSE_C:
            why = "heat: the PC is at %.0f C (pause at %.0f C); they carry on at %.0f C or cooler" % (heat, HEAT_PAUSE_C, HEAT_RESUME_C)
        elif memory_free_pct is not None and memory_free_pct < MEMORY_PAUSE_PCT:
            why = "memory: only %.0f%% of the memory is free (pause under %.0f%%); they carry on at %.0f%% free" % (memory_free_pct, MEMORY_PAUSE_PCT, MEMORY_RESUME_PCT)
        elif disk_free_gb is not None and disk_free_gb < DISK_PAUSE_GB:
            why = "disk: the drive being written has %.1f GB free (pause under %.0f GB); they carry on at %.0f GB free" % (disk_free_gb, DISK_PAUSE_GB, DISK_RESUME_GB)
    if why:
        if not was: events.append(("paused", why))
        state["paused"] = why
        state["duty"] = 0.0
        return events
    state["paused"] = None
    if was:
        # WARNING: carries on gently, and speeds up from the next look as the PC allows; owner 2026-12-26 ("a little"): after a heat pause it carries on HEAT_BACKOFF_STEP under the share it had, not at the least share.
        if was.startswith("heat"):
            state["ceiling"] = max(DUTY_MIN, round(state.get("ceiling", 1.0) - HEAT_BACKOFF_STEP, 3))
            state["duty"] = state["ceiling"]
            state["hot"], state["heat_step_at"] = True, time.time() if now is None else now
        else:
            state["duty"] = DUTY_MIN
        events.append(("resumed", was.split(":")[0]))
        return events
    # WARNING: owner 2026-12-26 ("it backs down a little bit to let the computer cool down ... a fucking little. not drop to 10% not stay at 10% for fucking hours"): the heat never cuts the share on every look; a hot PC takes HEAT_BACKOFF_STEP off the share that heated it, and if it is still hot HEAT_BACKOFF_EVERY_S later, HEAT_BACKOFF_STEP more, so it has time to cool between steps. Owner 2026-12-19 ("dont go back up as high as they were") and 2026-12-24 ("a few % should probably keep it from getting hot again"): once cool it climbs back to that cap, not above it. Only the whole PC's load (other programs) cuts the share look by look.
    now = time.time() if now is None else now
    over_load = (load - load_target) / 0.10 if load is not None else -1.0
    d = state["duty"]
    ceiling = state.get("ceiling", 1.0)
    peak = max(state.get("peak", d), d)
    hot_now = heat is not None and heat > HEAT_TARGET_C
    if hot_now:
        state["cool_since"] = None
        last = state.get("heat_step_at")
        if not state.get("hot") or last is None or now - float(last) >= HEAT_BACKOFF_EVERY_S:
            base = min(ceiling, peak if not state.get("hot") else d)
            lower = max(DUTY_MIN, round(base - HEAT_BACKOFF_STEP, 3))
            if lower < ceiling:
                events.append(("backed off", "%.0f%%" % (lower * 100)))
            ceiling = min(ceiling, lower)
            state["heat_step_at"] = now
        state["hot"] = True
    elif state.get("hot") and heat is not None and heat <= HEAT_TARGET_C - HEAT_COOL_BELOW_C:
        state["hot"] = False
        state["heat_step_at"] = None
        peak = d
    if over_load > 0:
        d = max(DUTY_MIN, d - DUTY_STEP_DOWN * min(3.0, 1.0 + over_load))
    elif (heat is None or heat <= HEAT_TARGET_C - HEAT_COOL_BELOW_C) and (load is None or load <= load_target - 0.10):
        # WARNING: owner 2026-12-26 (send_logs105, the conversions ran 10% of the time for two hours at 64-79 C and 8-48% load): each hot spell took HEAT_BACKOFF_STEP off the ceiling and nothing ever gave it back, so after a few hours of spells the ceiling sat at DUTY_MIN for good; owner 2026-12-24 ("if it got hot and backed off, a few % should probably keep it from getting hot again"): the ceiling stays a few % under where the heat came while the PC cools, and each HEAT_BACKOFF_EVERY_S the PC stays cool gives HEAT_BACKOFF_STEP of it back, up to the whole second.
        if ceiling < 1.0:
            cool_since = state.get("cool_since")
            if cool_since is None:
                state["cool_since"] = now
            elif now - float(cool_since) >= HEAT_BACKOFF_EVERY_S:
                ceiling = min(1.0, round(ceiling + HEAT_BACKOFF_STEP, 3))
                state["cool_since"] = now
                events.append(("given back", "%.0f%%" % (ceiling * 100)))
        d = min(ceiling, d + DUTY_STEP_UP)
    state["ceiling"] = ceiling
    state["duty"] = round(min(d, ceiling), 3)
    state["peak"] = max(peak, state["duty"])
    return events


def _set_suspended(pid, stop):
    """pauses (stop=True) or lets go a helper program; True when it worked"""
    try:
        if sys.platform == "win32":
            import ctypes
            k, nt = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
            # WARNING: PROCESS_SUSPEND_RESUME
            h = k.OpenProcess(0x0800, False, pid)
            if not h: return False
            try: return (nt.NtSuspendProcess(h) if stop else nt.NtResumeProcess(h)) == 0
            finally: k.CloseHandle(h)
        import signal
        os.kill(pid, signal.SIGSTOP if stop else signal.SIGCONT); return True
    except Exception:
        log.debug("couldn't %s pid %s", "pause" if stop else "let go", pid, exc_info=True); return False


_suspended = set()

def _hold_all(stop):
    for p in [p for p in list(_tracked) if p.poll() is None]:
        if stop and p.pid not in _suspended:
            if _set_suspended(p.pid, True): _suspended.add(p.pid)
        elif not stop and p.pid in _suspended:
            if _set_suspended(p.pid, False): _suspended.discard(p.pid)
    gone = {p.pid for p in _tracked if p.poll() is not None}
    _suspended.difference_update(gone)


_change_hold = {"on": False}


def channel_change_holds():
    """True while a channel change in the program holds background work (performance_governor.tune_in_progress: 30 s after the last change)"""
    try:
        import performance_governor as G
        return bool(G.tune_in_progress())
    except Exception as _failed:
        logs.failed("speed.channel_change_holds", _failed)
        return False


def wait_for_channel_changes(what):
    """holds a lookup (Wikipedia, the scrapers' sources) while a channel change holds background work; never on the program's own screen or playback threads"""
    try:
        import performance_governor as G
        G.wait_while_tuning(None, what)
    except Exception as _failed:
        logs.failed("speed.wait_for_channel_changes", _failed)


def _duty_loop(sleep=time.sleep, rounds=None):
    """runs FFmpeg for duty() of each DUTY_PERIOD_S and pauses it for the rest; at 1 it is never paused, at 0 it stays paused; a channel change pauses it outright until the change settles"""
    n = 0
    while rounds is None or n < rounds:
        n += 1
        d = duty()
        # WARNING: owner 2026-12-15 ("loudness scans and the rest like ... organizing scans, scraper scans, conversion scans, all of them slowing for top priority, playback and channel changing"): a running conversion is paused, never restarted, while a channel change holds background work.
        held = channel_change_holds()
        if held != _change_hold["on"]:
            _change_hold["on"] = held
            busy = [p for p in list(_tracked) if p.poll() is None]
            if busy:
                log.info("[ORGANIZER THROTTLE] %s", "conversions paused for a channel change" if held else "conversions carry on after the channel change")
        if held:
            d = 0.0
        if not [p for p in list(_tracked) if p.poll() is None]:
            _suspended.clear(); sleep(DUTY_PERIOD_S); continue
        if d >= 0.999:
            _hold_all(False); sleep(DUTY_PERIOD_S)
        elif d <= 0.0:
            _hold_all(True); sleep(DUTY_PERIOD_S); _throttle["held_total"] += DUTY_PERIOD_S
        else:
            _hold_all(False); sleep(DUTY_PERIOD_S * d)
            _hold_all(True); sleep(DUTY_PERIOD_S * (1.0 - d)); _throttle["held_total"] += DUTY_PERIOD_S * (1.0 - d)


def let_all_go():
    """lets every paused helper go (the Organizer is closing or a film is being stopped: a paused program must not be left behind)"""
    _hold_all(False)

import atexit; atexit.register(let_all_go)


_HEAT_SCRIPT = ("$ErrorActionPreference='SilentlyContinue';while($true){if(-not (Get-Process -Id %d)){exit};$t=@();"
                "foreach($z in @(Get-CimInstance Win32_PerfFormattedData_Counters_ThermalZoneInformation)){if($z.Temperature){$t+=[double]$z.Temperature-273.15}};"
                "foreach($z in @(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature)){if($z.CurrentTemperature){$t+=[double]$z.CurrentTemperature/10-273.15}};"
                "if($t.Count){[Console]::Out.WriteLine(($t|Measure-Object -Maximum).Maximum)}else{[Console]::Out.WriteLine('none')};[Console]::Out.Flush();Start-Sleep -Seconds %d}")

def end_with_the_organizer(proc):
    """puts a program the Organizer started (an FFmpeg conversion, the temperature reader) in the Organizer's kill-on-close job, so Windows ends it
    when the Organizer ends (performance_governor.end_with_this_program)"""
    try:
        import performance_governor as G
    except Exception as e:
        logs.failed("speed.end_with_the_organizer: the settings table", e)
        return False
    return G.end_with_this_program(proc)


def _heat_reader():
    """one PowerShell kept running (asking Windows the temperatures every HEAT_READ_S, the same zones the program's health line reads), so
    the throttle has the PC's hottest temperature without starting a program each time; it ends with the Organizer"""
    if sys.platform != "win32": return
    try:
        proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", _HEAT_SCRIPT % (os.getpid(), max(2, int(HEAT_READ_S)))],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, creationflags=0x08000000 | 0x00004000)
        end_with_the_organizer(proc)
    except Exception as e:
        log.warning("[ORGANIZER THROTTLE] the PC's temperature can't be read here (%s); heat is not used to slow conversions", e); return
    for line in proc.stdout:
        line = line.strip()
        try: t = float(line)
        except ValueError as _caught:
            logs.failed("speed._heat_reader: t = float(line)", _caught)
            t = None
        if t is not None and 0 < t < 150:
            _throttle["heat"], _throttle["heat_at"] = t, time.time()
        elif not _throttle["no_heat_said"]:
            _throttle["no_heat_said"] = True
            log.warning("[ORGANIZER THROTTLE] Windows gives no temperature on this PC; heat is not used to slow conversions (the load still is)")


def _busiest_programs():
    """'name 45%, name 20%' of the busiest programs since the last report (pc_heat.busiest), or ''."""
    try:
        import pc_heat
    except ImportError as _caught:
        logs.failed("speed._busiest_programs: import pc_heat", _caught)
        return ""
    # WARNING: owner 2026-12-20: the busiest programs come from pc_heat's PowerShell reader, outside this process; its first report may name none yet.
    pc_heat.start(10.0)
    return pc_heat.busiest()


def heat_now():
    """the PC's hottest temperature from the last reading, or None when there's none or it is old"""
    if _throttle["heat"] is None or time.time() - _throttle["heat_at"] > HEAT_STALE_S: return None
    return _throttle["heat"]


def _disk_free_gb():
    least = None
    for p in list(_tracked):
        if p.poll() is not None: _dests.pop(p.pid, None); continue
        d = _dests.get(p.pid)
        if not d: continue
        try: free = shutil.disk_usage(os.path.dirname(os.path.abspath(d)) or ".").free / 1e9
        except OSError as _caught:
            logs.failed("speed._disk_free_gb: free = shutil.disk_usage(os.path.dirname(os.path.abspath(d)) or '.').f", _caught)
            continue
        least = free if least is None else min(least, free)
    return least


def throttle_look(load, memory_free_pct, now=None):
    """one look of the throttle (called by the speed watch every few seconds): works out the share of each second and writes its lines"""
    now = time.time() if now is None else now
    heat = heat_now()
    target = LOAD_TARGET_WATCHING if _auto.get("watching") else LOAD_TARGET
    disk = _disk_free_gb()
    for kind, words in throttle_step(_throttle, heat, load, target, memory_free_pct, disk, now):
        if kind == "paused": log.warning("[ORGANIZER THROTTLE] conversions paused (%s)", words)
        elif kind == "backed off": log.info("[ORGANIZER THROTTLE] the PC ran hot (%s): the conversions may run at most %s of the time from now on, this run", "%.0f C" % heat if heat is not None else "heat not known", words)
        elif kind == "given back": log.info("[ORGANIZER THROTTLE] the PC stayed cool (%s): the conversions may run up to %s of the time again", "%.0f C" % heat if heat is not None else "heat not known", words)
        else: log.info("[ORGANIZER THROTTLE] conversions carry on (the %s is fine again), at %.0f%% of the time to start", words, _throttle["duty"] * 100)
    d = _throttle["duty"]
    vitals = "heat %s (keep under %.0f C), PC load %.0f%% (keep under %.0f%%)%s%s" % (
        "%.0f C" % heat if heat is not None else "not known", HEAT_TARGET_C, (load or 0) * 100, target * 100,
        ", memory %.0f%% free" % memory_free_pct if memory_free_pct is not None else "", ", %.1f GB free on the drive written" % disk if disk is not None else "")
    busy = any(p.poll() is None for p in list(_tracked))
    last = _throttle["logged_duty"]
    if not _throttle["paused"] and d != last and (abs(d - last) >= 0.10 or d in (1.0, DUTY_MIN)):
        log.info("[ORGANIZER THROTTLE] conversions run %.0f%% of the time (was %.0f%%): %s", d * 100, last * 100, vitals)
        _throttle["logged_duty"], _throttle["logged_at"] = d, now
    elif _throttle["paused"]:
        _throttle["logged_duty"] = 0.0
    if busy and now - _throttle["reported_at"] >= REPORT_S:
        _throttle["reported_at"] = now
        # WARNING: owner 2026-12-19 ("i wanna see what else is running making it so hot"): the line names the programs that used the most of the processor since the last one.
        others = _busiest_programs()
        log.info("[ORGANIZER THROTTLE] now: %s; %s%s", "paused (%s)" % _throttle["paused"] if _throttle["paused"] else "running %.0f%% of the time" % (d * 100), vitals,
                 "; busiest programs since the last line: " + others if others else "")


def lookup_gap():
    """seconds between Wikipedia/Wikidata requests (they turn away anyone faster than about 3 a second)"""
    return 0.8 if level() == "gentle" else 0.35


# WARNING: ---------------------------------------------------------------- watching the PC (Windows), to decide by itself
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
        # WARNING: PROCESS_QUERY_LIMITED_INFORMATION
        h = self.k.OpenProcess(0x1000, False, pid)
        if not h: return 0
        try:
            a, b, k, u = self.FT(), self.FT(), self.FT(), self.FT()
            if not self.k.GetProcessTimes(h, self.c.byref(a), self.c.byref(b), self.c.byref(k), self.c.byref(u)): return 0
            return self._n(k) + self._n(u)
        finally: self.k.CloseHandle(h)


    def set_priority(self, pid, flag):
        # WARNING: PROCESS_SET_INFORMATION
        h = self.k.OpenProcess(0x0200, False, pid)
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
        # WARNING: the desktop itself
        if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd"): return False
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

    def memory_free_pct(self):
        class MS(self.c.Structure):
            _fields_ = [("dwLength", self.w.DWORD), ("dwMemoryLoad", self.w.DWORD), ("ullTotalPhys", self.c.c_ulonglong), ("ullAvailPhys", self.c.c_ulonglong),
                        ("ullTotalPageFile", self.c.c_ulonglong), ("ullAvailPageFile", self.c.c_ulonglong), ("ullTotalVirtual", self.c.c_ulonglong),
                        ("ullAvailVirtual", self.c.c_ulonglong), ("ullAvailExtendedVirtual", self.c.c_ulonglong)]
        m = MS(); m.dwLength = self.c.sizeof(MS)
        if not self.k.GlobalMemoryStatusEx(self.c.byref(m)) or not m.ullTotalPhys: return None
        return 100.0 * m.ullAvailPhys / m.ullTotalPhys

    def on_battery(self):
        class SPS(self.c.Structure):
            _fields_ = [("ACLineStatus", self.c.c_byte), ("BatteryFlag", self.c.c_byte), ("BatteryLifePercent", self.c.c_byte),
                        ("SystemStatusFlag", self.c.c_byte), ("BatteryLifeTime", self.w.DWORD), ("BatteryFullLifeTime", self.w.DWORD)]
        s = SPS()
        return bool(self.k.GetSystemPowerStatus(self.c.byref(s))) and s.ACLineStatus == 0

def decide(others, fullscreen, idle, battery):
    """the level for what is seen: others = share of the processor used by other programs (0..1)"""
    if fullscreen and idle < 300: return "gentle", "a full-screen game or video is in front"
    if others >= 0.6: return "gentle", f"other programs are using {others:.0%} of the processor"
    if battery: return "balanced", "on battery"
    if others >= 0.3 and idle < 300: return "balanced", f"other programs are using {others:.0%} of the processor"
    if idle >= 300: return "full", "you've stepped away"
    return "full", "nothing else is busy"

# WARNING: ---------------------------------------------------------------- inside the Retro TV Emulator: its playback comes first
# WARNING: owner 2026-12-09: "video playback is still most important and should not get bogged down by that app converting stuff in the back
# WARNING: ground but should run as many scans as it can at a time as it can"; the program's own smart throttle (its load level, written every few
# WARNING: seconds to logs/temp/program_scan_state.json) decides how hard the Organizer may work, and the Organizer's word that it is working tells the
# WARNING: program to keep to its quick scans (what airs now and next).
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
    except Exception as _failed: logs.failed("speed.program_pid", _failed); return None

def someone_watching():
    """True while the server service says a User (or the program on this PC) is watching a channel (logs/temp/watching_now.json)"""
    # WARNING: owner 2026-12-11 ("is it the converter slowing down the server, bc it needs to prioritize playback and streaming"): while someone watches, conversions go one at a time at idle priority, so the channels' files are read first.
    base = _project()
    if not base: return False
    try:
        import server_scanner
        return bool(server_scanner.read_watching_state(base))
    except Exception:
        log.debug("couldn't read whether someone is watching", exc_info=True); return False

def with_program(want, reason, state):
    """the level once the open program has its say: its load level caps how hard the Organizer works; the reason names the program when its cap is what lowers the level"""
    if not state: return want, reason
    try:
        import performance_governor as G
        balanced_from, gentle_from = G.ORGANIZER_BALANCED_FROM_PROGRAM_LEVEL, G.ORGANIZER_GENTLE_FROM_PROGRAM_LEVEL
    except Exception as _failed:
        logs.failed("speed.with_program", _failed)
        balanced_from, gentle_from = 2, 3
    lv = int(state.get("level") or 0)
    capped = "the Retro TV Emulator is busy (its load level %d), so its playback comes first" % lv
    if lv >= gentle_from: return "gentle", (reason if want == "gentle" else capped)
    if lv >= balanced_from and want == "full": return "balanced", capped
    return want, reason

def tell_program():
    """tell the program whether the Organizer is working now (it keeps to its quick scans meanwhile)"""
    base = _project()
    if not base: return
    try:
        import server_scanner, jobs
        busy = jobs.busy() or jobs.side_work()
        if not busy:
            # WARNING: owner 2026-12-19 ("why it did not resume the scan in the organizer (load bar)"): the program carried the Organize run on after the update while the Organizer window, with nothing of its own, wrote "not working" over it every few seconds, so the tray and the program saw the run stop and start; a process with no work leaves the word of another one that works.
            other = server_scanner.read_organizer_state(base)
            if other and other.get("working") and other.get("pid") not in (None, os.getpid()) and _pid_running(other.get("pid")):
                return
        # WARNING: owner 2026-12-20 ("when i return to the organizer, and it is still running the renaming, conversion, or sorting, why does it not say the same thing it use too, showing how many are left and expected time to finish"): the running job's own words (what it does now, how many are left, the time left) go with the progress, so the Organizer of another process says them too.
        running = next((j for j in jobs.recent(50) if j.status == "running"), None)
        now_files = [a.get("src") for a in (getattr(running, "active", None) or []) if a.get("src")] or ([running.now_src] if running is not None and getattr(running, "now_src", None) else [])
        server_scanner.write_organizer_state(base, busy, jobs.overall_progress(), getattr(running, "message", "") if running else "", now_files)
    except Exception: log.debug("couldn't tell the program", exc_info=True)


def _pid_running(pid):
    """True while the process `pid` runs."""
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception as _caught:
        logs.failed("speed._pid_running", _caught)
        return True


def run_elsewhere():
    """(True, its progress 0..1 or None) while another process (the program, after an update or at its start) carries out an Organizer run and this one has none; (False, None) otherwise."""
    base = _project()
    if not base: return False, None
    try:
        import server_scanner, jobs
        if jobs.busy(): return False, None
        other = server_scanner.read_organizer_state(base)
    except Exception as _caught:
        logs.failed("speed.run_elsewhere", _caught)
        return False, None
    if other and other.get("working") and other.get("pid") not in (None, os.getpid()) and _pid_running(other.get("pid")):
        return True, other.get("progress")
    return False, None

def files_elsewhere():
    """The files the Organize run another process carries out works on now (their full paths), or []."""
    base = _project()
    if not base: return []
    try:
        import server_scanner, jobs
        if jobs.busy(): return []
        other = server_scanner.read_organizer_state(base)
    except Exception as _caught:
        logs.failed("speed.files_elsewhere", _caught)
        return []
    if other and other.get("working") and other.get("pid") not in (None, os.getpid()) and _pid_running(other.get("pid")):
        return list(other.get("now") or [])
    return []

def message_elsewhere():
    """The words of the Organize run another process carries out (what it does now, how many are left, the time left), or ""."""
    base = _project()
    if not base: return ""
    try:
        import server_scanner, jobs
        if jobs.busy(): return ""
        other = server_scanner.read_organizer_state(base) or {}
    except Exception as _caught:
        logs.failed("speed.message_elsewhere", _caught)
        return ""
    return str(other.get("message") or "") if other.get("working") and other.get("pid") not in (None, os.getpid()) else ""

def track(proc, dest=None):
    """a heavy helper the Organizer started (FFmpeg): its priority follows the level, and the throttle runs it part of each second, even mid-way
    through; dest is the file it writes (its drive running out of space pauses it)"""
    _tracked.append(proc)
    if dest: _dests[proc.pid] = dest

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
                # WARNING: a conversion already running takes the new priority
                _auto["guard"] = state is not None; _apply_priority()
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
            watching = someone_watching() or bool((state or {}).get("on_screen"))
            if watching != _auto["watching"]:
                _auto["watching"] = watching; _apply_priority()
                log.info("speed: %s", "a Retro TV channel or game is on a screen: one film at a time, at the lowest priority" if watching else "no Retro TV channel or game is on a screen now")
            if watching: want, reason = "gentle", "a Retro TV channel or game is on a screen"
            try: mem = w.memory_free_pct()
            except Exception as _failed: logs.failed("speed._watch", _failed); mem = None
            throttle_look(_auto["load"], mem)
            if want != _auto["level"]:
                # WARNING: slow down at once, speed up when it lasts
                if pending == want or LEVELS.index(want) < LEVELS.index(_auto["level"]):
                    old = _auto["level"]; _auto.update(level=want, why=reason, since=time.time()); pending = None
                    log.info("speed: %s -> %s (%s)", old, want, reason)
                    _apply_priority()
                else: pending = want
            else: _auto["why"] = reason; pending = None
        except Exception: log.debug("speed watch", exc_info=True)

def start():
    threading.Thread(target=_watch, name="speed", daemon=True).start()
    threading.Thread(target=_duty_loop, name="speed-throttle", daemon=True).start()
    threading.Thread(target=_heat_reader, name="speed-heat", daemon=True).start()
