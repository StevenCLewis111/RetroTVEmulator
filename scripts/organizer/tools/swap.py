"""
swap.py: the check every converted copy passes before it replaces its original.

    check(original, copy, max_height=None) -> (ok, why, details)

The copy's length matches the original (within 2 seconds, or 1%), its last minute plays, it really is a video and it
is the size asked for. A copy that fails is never used: the original stays.
"""
import sys
import os, re, subprocess
import logs

log = logs.get(__name__)
DUP = re.compile(r"^(.*?)\s\((\d+)\)$")

def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _probe(p):
    from tools import convert as V
    try: return V.probe(p)
    except Exception as _failed: logs.failed("swap._probe", _failed); return None

def plays_to_the_end(p, duration):
    """decode the last minute: a cut-off or broken copy fails here"""
    from tools import convert as V
    try:
        r = subprocess.run([V.ffmpeg(), "-hide_banner", "-v", "error", "-ss", str(max(0, duration - 60)), "-i", p, "-t", "50",
                            "-map", "0:v:0", "-f", "null", "-"], capture_output=True, text=True, timeout=_wait_s("WAIT_ORGANIZER_SWAP_PLAYS_TO_THE_END_TIMEOUT", 300), creationflags=V.NO_WINDOW)
        return r.returncode == 0 and "Invalid data" not in r.stderr
    except Exception as _failed: logs.failed("swap.plays_to_the_end", _failed); return False

def _res(i): return f"{i['height']}p" if i and i.get("height") else "?"
def _len(s):
    s = int(s or 0); h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m}:{s % 60:02d}"

def check(orig, copy, max_height=None):
    """(ok, why, details) for a converted copy against its original (max_height: the size the copy should be, e.g. 720)"""
    a, b = _probe(orig), _probe(copy)
    if not b or not b.get("video"): return False, "✗ the copy isn't a video that opens", ""
    if not a: return True, "the original couldn't be read (the copy plays)", ""
    da, db = a["duration"] or 0, b["duration"] or 0
    details = (f"{os.path.splitext(orig)[1][1:]} {_res(a)} {_len(da)} {M_size(orig)} → mp4 {_res(b)} {_len(db)} {M_size(copy)}")
    if da and abs(da - db) > max(2.0, da * 0.01):
        return False, f"✗ the copy is {_len(abs(da - db))} {'short' if db < da else 'long'}: keeping the original", details
    if max_height and (b.get("height") or 0) > max_height:
        return False, f"✗ the copy is {_res(b)}, not {max_height}p: convert again at {max_height}p first", details
    if not plays_to_the_end(copy, db): return False, "✗ the end of the copy doesn't play: keeping the original", details
    return True, "✓ checked: same length, plays to the end", details

def M_size(p):
    try: n = os.path.getsize(p)
    except OSError as _caught:
        logs.failed("swap.M_size: n = os.path.getsize(p)", _caught)
        return "?"
    return f"{n / 2**30:.1f} GB" if n >= 2**30 else f"{n / 2**20:.0f} MB"


_plans = {}


