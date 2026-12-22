"""The PC's hottest temperature, read by one PowerShell kept running (the same Windows zones the Organizer's throttle and the health line read), and the busiest programs on the PC, for the caption models' heat follower and the logs."""
import logging
import os
import subprocess
import sys
import threading
import time

log = logging.getLogger(__name__)

# WARNING: owner 2026-12-20 ("you better not be changing how my playback core/thread works ... did something get added yet again"): live logs 2026-12-20 showed the caption heat follower's look at every running program (psutil, in this program) holding Python 1.5 s of every 2 s, so the screen thread stood still 300-1400 ms; the PowerShell that reads the heat now also adds up the other programs' processor use, outside this program.
_SCRIPT = ("$ErrorActionPreference='SilentlyContinue';$n=[Environment]::ProcessorCount;$prev=@{};$tp=[DateTime]::Now;"
           "$ours=@('retro tv emulator','ffmpeg','ffprobe','retrotvupdatehelper','python','pythonw','idle','powershell');"
           "while($true){if(-not (Get-Process -Id %d)){exit};$t=@();"
           "foreach($z in @(Get-CimInstance Win32_PerfFormattedData_Counters_ThermalZoneInformation)){if($z.Temperature){$t+=[double]$z.Temperature-273.15}};"
           "foreach($z in @(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature)){if($z.CurrentTemperature){$t+=[double]$z.CurrentTemperature/10-273.15}};"
           "$heat='none';if($t.Count){$heat=($t|Measure-Object -Maximum).Maximum};"
           "$now=[DateTime]::Now;$span=($now-$tp).TotalSeconds;$tp=$now;$cur=@{};$use=@{};"
           "foreach($q in Get-Process){if($q.CPU -ne $null){$cur[$q.Id]=$q.CPU;if($prev.ContainsKey($q.Id) -and $span -gt 0){$d=($q.CPU-$prev[$q.Id])/$span/$n*100;if($d -gt 0){$use[$q.ProcessName]=[double]$use[$q.ProcessName]+$d}}}};"
           "$prev=$cur;$oth=0;foreach($k in @($use.Keys)){if($ours -notcontains $k.ToLower()){$oth+=$use[$k]}};"
           "$top=(@($use.GetEnumerator()|Where-Object{$_.Value -ge 3}|Sort-Object Value -Descending|Select-Object -First 3|ForEach-Object{'{0} {1:N0}%%' -f $_.Key,$_.Value}) -join ', ');"
           "[Console]::Out.WriteLine(('{0}|{1:N1}|{2}' -f $heat,$oth,$top));[Console]::Out.Flush();Start-Sleep -Seconds %d}")

_state = {"heat": None, "at": 0.0, "started": False, "none_said": False, "proc": None, "others": 0.0, "top": "", "use_at": 0.0}
_lock = threading.Lock()


def start(read_seconds=10.0, end_with=None):
    """Starts the reader once (Windows only); end_with(proc) puts the PowerShell in the program's kill-on-close job."""
    with _lock:
        if _state["started"] or sys.platform != "win32":
            return
        _state["started"] = True
    threading.Thread(target=_reader, args=(read_seconds, end_with), name="PcHeat", daemon=True).start()


def _reader(read_seconds, end_with):
    try:
        proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT % (os.getpid(), max(2, int(read_seconds)))],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, creationflags=0x08000000 | 0x00004000)
    except OSError as exc:
        log.warning("[PC HEAT] the PC's temperature can't be read here (%s); the caption models keep their cap", exc)
        return
    _state["proc"] = proc
    if end_with is not None:
        try:
            end_with(proc)
        except Exception as exc:
            log.warning("[PC HEAT] the temperature reader could not be tied to this program's end: %s", exc)
    for line in proc.stdout:
        heat, _, rest = line.strip().partition("|")
        others, _, top = rest.partition("|")
        try:
            _state["others"], _state["top"], _state["use_at"] = max(0.0, float(others.replace(",", "."))), top.strip(), time.time()
        except ValueError:
            # WARNING: the first reading has no use yet, and an older reader answers the heat alone.
            pass
        try:
            t = float(heat.replace(",", "."))
        except ValueError:
            # WARNING: the normal answer of a PC whose Windows gives no temperature ('none'); said once.
            t = None
        if t is not None and 0 < t < 150:
            _state["heat"], _state["at"] = t, time.time()
        elif not _state["none_said"]:
            _state["none_said"] = True
            log.info("[PC HEAT] Windows gives no temperature on this PC; the caption models keep their cap")


def now(stale_seconds=60.0):
    """The PC's hottest temperature from the last reading, or None when there is none or it is old."""
    if _state["heat"] is None or time.time() - _state["at"] > stale_seconds:
        return None
    return _state["heat"]


def caption_share(state, heat, full, organizer_working, now, with_organizer, target_c, backoff, backoff_seconds, floor, others=0.0, room=0.0, others_named=""):
    """(percent, why) of the PC the caption models may use now: `full`, or `with_organizer` while the Media Organizer works; each time `heat` is over target_c (once a backoff_seconds while it stays hot) state["ceiling"] drops `backoff` below the share in use and never climbs back this run; whatever other programs use (`others`, percent) is left to them with `room` more; never under `floor`."""
    base = min(full, with_organizer) if organizer_working else full
    ceiling = state.get("ceiling") or full
    share = min(base, ceiling)
    why = "the Media Organizer is working (captions keep to %d%%)" % with_organizer if organizer_working and base < full else "full share"
    if heat is not None and heat > target_c and now - state.get("backed_off_at", 0.0) >= backoff_seconds:
        state["ceiling"] = ceiling = max(floor, share - backoff)
        state["backed_off_at"] = now
        share = ceiling
        why = "the PC ran hot, so the captions may use at most %d%% from now on, this run" % ceiling
    elif ceiling < base:
        why = "kept under the %d%% the heat left them" % ceiling
    # WARNING: owner 2026-12-19 ("its suppose to respect other programs running like firefox so, make sure its doing that and saying hey, lets both back down and make room for it"): another program's use is left to it, for as long as it uses it; this does not lower the ceiling.
    left = int(100 - others - room)
    if others > 0 and left < share:
        share = left
        why = "other programs are using %.0f%% of the PC (%s), so the captions back down to make room for them" % (others, others_named or "names not known")
    return max(floor, share), why


def look(count=3, at_least=3.0, stale_seconds=60.0):
    """(percent of the PC the other programs used over the reader's last span, 'name 45%, name 20%' of the busiest programs), from the PowerShell that reads the heat; (0.0, '') when it has said nothing lately. Nothing here looks at the running programs itself."""
    if time.time() - _state["use_at"] > stale_seconds:
        return 0.0, ""
    top = [part for part in _state["top"].split(", ") if part][:count]
    return _state["others"], ", ".join(top)


def busiest(count=3, at_least=3.0):
    """'name 45%, name 20%' of the programs that used the most processor lately (percent of the whole PC), or '' when the reader has said nothing."""
    return look(count, at_least)[1]


def run_caption_follower(stop_event, media_mod, organizer_working_fn, live_fn, values, end_with=None):
    """The caption models' share of the PC, looked at every values["check_s"] until stop_event is set, for the process it runs in (the program or the tray's service): the whole share, or values["with_organizer"] while the Media Organizer works; down values["backoff"] each time the PC runs over values["target_c"] (once a values["backoff_s"] while it stays hot), never back over it this run; what other programs use is left to them with values["room"] more; never under values["floor"]; the whole share while live captions run (live_fn), as they keep up with the picture. Each change is logged with the reason, the heat and the busiest programs."""
    # WARNING: owner 2026-12-19 ("slow it down enough to make it not hot and run both"; "if the organizer is running, captions maxes out at 50%"; "if it gets hot they both back off 10% and dont go back up as high as they were"; "respect other programs running like firefox"; "background captions scans and not live captions scans"): the program's and the tray's caption models both follow it.
    start(values["check_s"], end_with)
    state = {"ceiling": None, "backed_off_at": 0.0}
    while not stop_event.wait(values["check_s"]):
        try:
            full = media_mod.helper_cpu_cap_percent()
            held = media_mod._helper_job.get("cap") or full
            heat = now()
            others_use, top = look()
            if live_fn():
                if held != full:
                    media_mod.set_helper_cpu_cap(full, "live captions are running for the picture: they keep their whole share to keep up, and the background caption scans wait on them")
                continue
            cap, why = caption_share(state, heat, full, bool(organizer_working_fn()), time.monotonic(), values["with_organizer"], values["target_c"],
                                     values["backoff"], values["backoff_s"], values["floor"], others_use, values["room"], top)
            if abs(cap - held) < max(1, values["backoff"] // 2) and cap != values["floor"]:
                continue
            media_mod.set_helper_cpu_cap(cap, "%s; the PC is at %s (keep under %.0f C)%s" % (
                why, "%.0f C" % heat if heat is not None else "an unknown heat", values["target_c"], "; busiest programs: " + top if top else ""))
        except Exception as exc:
            log.warning("[PC HEAT] the caption models' share could not be set this time: %s", exc)
