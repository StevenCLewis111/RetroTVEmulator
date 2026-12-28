"""The PC's hottest temperature, read by one PowerShell kept running (the same Windows zones the Organizer's throttle and the health line read), and the busiest programs on the PC, for the caption models' heat follower and the logs."""
import logging
import os
import subprocess
import sys
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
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


def heat_rule():
    """The one heat rule (PC_HEAT_* in performance_governor.py) that the Organizer's conversions (speed.throttle_step), the caption models (caption_share) and the governor's Throttle all follow: target_c, step (a share, 0.05 = 5%), every_s, cool_below, read_s, stale_s, throttle_level."""
    # WARNING: owner 2026-12-27 ("create one that provides the info to all 3 locations properly"): one place for the heat numbers, so the three never drift apart again (the 12-26 give-back fix had to be made twice).
    try:
        import performance_governor as G
    except ImportError as exc:
        # WARNING: the fallback numbers below must match PC_HEAT_* in performance_governor.py; they are used only when that module fails to import.
        log.warning("[PC HEAT] the settings table could not be read (%s); the heat rule uses its fallback numbers", exc)
        G = None
    return {"target_c": float(getattr(G, "PC_HEAT_TARGET_C", 80.0)), "step": float(getattr(G, "PC_HEAT_BACKOFF_STEP", 0.05)),
            "every_s": float(getattr(G, "PC_HEAT_BACKOFF_EVERY_SECONDS", 300.0)), "cool_below": float(getattr(G, "PC_HEAT_COOL_BELOW_C", 3.0)),
            "read_s": float(getattr(G, "PC_HEAT_READ_SECONDS", 10.0)), "stale_s": float(getattr(G, "PC_HEAT_STALE_SECONDS", 60.0)),
            "throttle_level": int(getattr(G, "PC_HEAT_THROTTLE_LEVEL", 1))}


def is_hot(state, heat, rule=None):
    """True while the PC counts as hot: from over target_c until it is cool_below under it; a heat that is not known counts as not hot (there is nothing to keep it under). state["hot"] is kept here. Every user of the heat asks this, so all of them agree when the PC is hot."""
    rule = rule or heat_rule()
    if heat is not None and heat > rule["target_c"]:
        state["hot"] = True
    elif is_cool(heat, rule):
        state["hot"] = False
    return bool(state.get("hot"))


def is_cool(heat, rule=None):
    """True when the PC is cool enough for a share to rise or the heat ceiling to be given back: cool_below under target_c, or the heat is not known."""
    rule = rule or heat_rule()
    return heat is None or heat <= rule["target_c"] - rule["cool_below"]


def heat_ceiling(state, heat, in_use, peak, full, floor, step, now, rule=None, may_give_back=True):
    """(ceiling, event) of the one heat rule: the first hot look takes `step` off the most used since the PC was last cool (`peak`), each every_s it stays hot takes `step` off what is in use, and each every_s it stays cool gives `step` back, up to `full`, never under `floor`; event is None, "backed off" or "given back". `step` is in the caller's units (a share for the conversions, percent for captions); `may_give_back` False holds the give-back (the conversions while the load is high). state keeps ceiling, hot, heat_step_at and cool_since."""
    # WARNING: owner 2026-12-24 ("the heat thing is a safety. oh look it got hot. back it down"), 2026-12-26 ("a fucking little. not drop to 10% not stay at 10% for fucking hours"), 2026-12-27 ("create one that provides the info to all 3 locations properly"): this is the one copy of the back-off and give-back.
    rule = rule or heat_rule()
    ceiling = state.get("ceiling") or full
    was_hot = bool(state.get("hot"))
    is_hot(state, heat, rule)
    event = None
    if heat is not None and heat > rule["target_c"]:
        state["cool_since"] = None
        last = state.get("heat_step_at")
        if not was_hot or last is None or now - float(last) >= rule["every_s"]:
            lower = max(floor, round(min(ceiling, peak if not was_hot else in_use) - step, 3))
            if lower < ceiling:
                ceiling, event = lower, "backed off"
            state["heat_step_at"] = now
    elif is_cool(heat, rule):
        if was_hot:
            state["heat_step_at"] = None
        if may_give_back and ceiling < full:
            cool_since = state.get("cool_since")
            if cool_since is None:
                state["cool_since"] = now
            elif now - float(cool_since) >= rule["every_s"]:
                ceiling, event = min(full, round(ceiling + step, 3)), "given back"
                state["cool_since"] = now
    state["ceiling"] = ceiling
    return ceiling, event


def cooled_down(was_hot, state):
    """True on the look the PC stopped counting as hot (the caller starts its peak over)."""
    return was_hot and not state.get("hot")


def start(read_seconds=None, end_with=None):
    """Starts the reader once (Windows only); end_with(proc) puts the PowerShell in the program's kill-on-close job."""
    with _lock:
        if _state["started"] or sys.platform != "win32":
            return
        _state["started"] = True
    job_manager.thread("PcHeat", _reader, args=(heat_rule()['read_s'] if read_seconds is None else read_seconds, end_with), lane="misc").start()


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


def now(stale_seconds=None):
    """The PC's hottest temperature from the last reading, or None when there is none or it is old (PC_HEAT_STALE_SECONDS)."""
    stale_seconds = heat_rule()["stale_s"] if stale_seconds is None else stale_seconds
    if _state["heat"] is None or time.time() - _state["at"] > stale_seconds:
        return None
    return _state["heat"]


def caption_share(state, heat, full, organizer_working, with_organizer, floor, others=0.0, room=0.0, others_named="", now=None, rule=None):
    """(percent, why) of the PC the caption models may use now: at most `full`, or `with_organizer` while the Media Organizer works; the heat ceiling comes from heat_ceiling (the one heat rule, in percent: PC_HEAT_BACKOFF_STEP x 100), and while the PC is hot the share stays under it, rising by that step a look once it is cool; another program's use is left to it (`room` more kept free), never under `floor`."""
    # WARNING: owner 2026-12-24: "the heat thing is a safety. oh look it got hot. back it down and not that it got hot so it dont happen again. not floor the scan"; owner 2026-12-27: the heat part is heat_ceiling, shared with the conversions.
    rule = rule or heat_rule()
    step = int(round(rule["step"] * 100))
    base = min(full, with_organizer) if organizer_working else full
    top = min(base, state.get("ceiling") or full)
    share = min(top, state.get("share") or top)
    # WARNING: the most share since the PC was last cool counts only up to what the captions may have now, so a share held to with_organizer while the Organizer works is the one a hot time backs off from.
    peak = max(min(state.get("peak") or share, base), share)
    why = "the Media Organizer is working (captions keep to %d%%)" % with_organizer if organizer_working and base < full else "full share"
    now = time.time() if now is None else now
    was_hot = bool(state.get("hot"))
    ceiling, event = heat_ceiling(state, heat, share, peak, full, floor, step, now, rule)
    top = min(base, ceiling)
    share = min(top, share)
    if state.get("hot"):
        share = max(floor, min(top, share))
        why = ("the PC ran hot, so the captions may use at most %d%% until it is cool and runs hot again" % ceiling if ceiling < full
               else "the PC is over %.0f C, so the captions slow down until it cools" % rule["target_c"])
    elif is_cool(heat, rule):
        if cooled_down(was_hot, state):
            peak = share
        share = min(top, share + step)
        if share < base:
            why = "kept under the %d%% the heat left them" % top if share >= top else "the PC has cooled, so the captions speed up again"
    state["share"] = share
    state["peak"] = max(peak, share)
    # WARNING: owner 2026-12-19 ("its suppose to respect other programs running like firefox so, make sure its doing that and saying hey, lets both back down and make room for it"): another program's use is left to it, for as long as it uses it.
    left = int(100 - others - room)
    if others > 0 and left < share:
        share = left
        why = "other programs are using %.0f%% of the PC (%s), so the captions back down to make room for them" % (others, others_named or "names not known")
    return max(floor, share), why


def follower_values(gov):
    """The caption follower's numbers for run_caption_follower (CAPTION_* in performance_governor.py; the heat numbers are the one heat rule), the same for the program and the tray's service."""
    # WARNING: owner 2026-12-27 ("pipelined"): the program and the service each built this by hand, and the service's copy had lost the wait between heat steps.
    return {"check_s": float(getattr(gov, "CAPTION_HEAT_CHECK_SECONDS", 10.0)), "floor": int(getattr(gov, "CAPTION_HEAT_FLOOR_PERCENT", 20)),
            "with_organizer": int(getattr(gov, "CAPTION_CAP_WITH_ORGANIZER_PERCENT", 50)), "room": int(getattr(gov, "CAPTION_ROOM_FOR_OTHERS_PERCENT", 10))}


def look(count=3, at_least=3.0, stale_seconds=None):
    """(percent of the PC the other programs used over the reader's last span, 'name 45%, name 20%' of the busiest programs), from the PowerShell that reads the heat; (0.0, '') when it has said nothing lately. Nothing here looks at the running programs itself."""
    stale_seconds = heat_rule()["stale_s"] if stale_seconds is None else stale_seconds
    if time.time() - _state["use_at"] > stale_seconds:
        return 0.0, ""
    top = [part for part in _state["top"].split(", ") if part][:count]
    return _state["others"], ", ".join(top)


def busiest(count=3, at_least=3.0):
    """'name 45%, name 20%' of the programs that used the most processor lately (percent of the whole PC), or '' when the reader has said nothing."""
    return look(count, at_least)[1]


def run_caption_follower(stop_event, media_mod, organizer_working_fn, live_fn, values, end_with=None):
    """The caption models' share of the PC, looked at every values["check_s"] until stop_event is set, for the process it runs in (the program or the tray's service): caption_share with the one heat rule (heat_rule), values from follower_values; the whole share while live captions run (live_fn), as they keep up with the picture. Each change is logged with the reason, the heat and the busiest programs."""
    # WARNING: owner 2026-12-19 ("slow it down enough to make it not hot and run both"; "if the organizer is running, captions maxes out at 50%"; owner 2026-12-24 "the heat thing is a safety ... not floor the scan" for both; "respect other programs running like firefox"; "background captions scans and not live captions scans"): the program's and the tray's caption models both follow it.
    start(values["check_s"], end_with)
    state = {"ceiling": None, "share": None, "peak": None, "hot": False}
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
            rule = heat_rule()
            cap, why = caption_share(state, heat, full, bool(organizer_working_fn()), values["with_organizer"], values["floor"], others_use, values["room"], top, rule=rule)
            if abs(cap - held) < max(1, int(round(rule["step"] * 100)) // 2) and cap != values["floor"]:
                continue
            media_mod.set_helper_cpu_cap(cap, "%s; the PC is at %s (keep under %.0f C)%s" % (
                why, "%.0f C" % heat if heat is not None else "an unknown heat", rule["target_c"], "; busiest programs: " + top if top else ""))
        except Exception as exc:
            log.warning("[PC HEAT] the caption models' share could not be set this time: %s", exc)
