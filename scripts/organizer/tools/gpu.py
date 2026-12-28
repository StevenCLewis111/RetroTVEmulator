"""What graphics cards this computer has and what each can do for converting, found out when the Organizer starts.

The cards come from tools/hardware.py (DirectX, the way the Retro TV Emulator reads them). What each can do isn't guessed
from its name: every encoder FFmpeg offers for a card that's there (Intel Quick Sync, NVIDIA NVENC, AMD AMF) gets a
one-second test conversion, and so does resizing on the card. Whatever works is used; whatever doesn't is never tried on a
real film. No card that works (or none at all): the processor converts, as it always could.
The tests run again only when the computer changes (the hardware fingerprint, FFmpeg's build) or after 30 days; any other
start reads what was found last time. Logged at start-up, and shown on Settings → General."""
import json, logging, os, subprocess, sys, threading, time
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
# WARNING: logs.failed: a failure carried past is written down once
import logs

log = logging.getLogger("retro_tv.organizer.gpu")
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# WARNING: for each kind of card: its encoders, and how to test plain encoding and resizing on the card
FAMILIES = {
    "nvenc": {"name": "NVIDIA NVENC", "vendor": "nvidia",
              "enc": {"h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc"},
              "scale_test": ["-init_hw_device", "cuda=cu", "-filter_hw_device", "cu"],
              "scale_vf": "format=nv12,hwupload,scale_cuda=1280:720"},
    "qsv":   {"name": "Intel Quick Sync", "vendor": "intel",
              "enc": {"h264": "h264_qsv", "hevc": "hevc_qsv", "av1": "av1_qsv"},
              "scale_test": ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"],
              "scale_vf": "format=nv12,hwupload=extra_hw_frames=64,scale_qsv=w=1280:h=720"},
    "amf":   {"name": "AMD AMF", "vendor": "amd",
              "enc": {"h264": "h264_amf", "hevc": "hevc_amf", "av1": "av1_amf"},
              # WARNING: AMD: the processor resizes, the card encodes
              "scale_test": None, "scale_vf": None},
}
# WARNING: the first that works is used (Settings can pick one)
ORDER = ("nvenc", "qsv", "amf")

_caps, _lock, _done = None, threading.Lock(), threading.Event()


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _ffmpeg():
    from tools import convert as V
    return V.ffmpeg()


def _run(args, timeout=25):
    try:
        r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return -1, str(e)


def cards():
    """the real graphics cards (tools/hardware.py): [{'name', 'vendor', 'vram_mb', 'family', 'year', 'decoders'}…]"""
    from tools import hardware as H
    return H.adapters()


def _test(fam, codec="h264"):
    """a one-second test conversion on the card: (encodes, resizes on the card)"""
    f, ff = FAMILIES[fam], _ffmpeg()
    enc = f["enc"][codec]
    src = ["-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=24:duration=1"]
    code, out = _run([ff, "-hide_banner", "-v", "error", "-nostdin"] + src + ["-c:v", enc, "-frames:v", "24", "-f", "null", "-"])
    if code != 0:
        return False, False, out.strip().splitlines()[-1][:200] if out.strip() else "no reason given"
    if not f["scale_test"]: return True, False, ""
    code, out = _run([ff, "-hide_banner", "-v", "error", "-nostdin"] + f["scale_test"] + src
                     + ["-vf", f["scale_vf"], "-c:v", enc, "-frames:v", "24", "-f", "null", "-"])
    return True, code == 0, "" if code == 0 else (out.strip().splitlines()[-1][:200] if out.strip() else "")


try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_GPU_*); they are used only when that module fails to import.
RECHECK_DAYS = getattr(_gov, "ORGANIZER_GPU_RECHECK_DAYS", 30) if _gov is not None else 30

def detect(force=False):
    """read the computer, then test the encoders unless this same computer was tested lately; returns what was found"""
    global _caps
    from tools import hardware as H
    t = time.time()
    info = H.read()
    try: ff = _ffmpeg(); ff_stamp = f"{os.path.basename(ff)}:{os.path.getsize(ff)}"
    except Exception as e: ff, ff_stamp = "", ""; log.warning("no FFmpeg to test the graphics cards with: %s", e)
    fp = H.fingerprint(info, ff_stamp)
    old = _load()
    if (not force and old and old.get("fingerprint") == fp and time.time() - old.get("at", 0) < RECHECK_DAYS * 86400
            and old.get("families") is not None):
        # WARNING: the same computer: what was found last time
        found = dict(old, hardware=info)
        found["best"] = _pick(found)
        how = "same computer as last time"
    else:
        found = {"hardware": info, "cards": [c["name"] for c in info["cards"]], "ffmpeg": ff, "families": {},
                 "best": None, "fingerprint": fp, "at": time.time(), "checked": time.strftime("%Y-%m-%d %H:%M")}
        listed = _run([ff, "-hide_banner", "-encoders"], timeout=_wait_s("WAIT_ORGANIZER_GPU_DETECT_TIMEOUT", 20))[1] if ff else ""
        vendors = {c["vendor"] for c in info["cards"]}
        for fam in ORDER:
            f = FAMILIES[fam]
            # WARNING: this FFmpeg can't use that kind of card at all
            if f["enc"]["h264"] not in listed: continue
            # WARNING: no such card in this computer: not tested
            if info["cards"] and f["vendor"] not in vendors: continue
            ok, scale, why = _test(fam)
            codecs = [c for c in ("hevc", "av1") if ok and f["enc"][c] in listed and _test(fam, c)[0]]
            card = next((c for c in info["cards"] if c["vendor"] == f["vendor"]), None)
            found["families"][fam] = {"works": ok, "resizes": scale, "codecs": ["h264"] + codecs if ok else [], "why": why,
                                      "card": card["name"] if card else "", "decoders": card.get("decoders") if card else None}
        found["best"] = _pick(found)
        _save(found)
        how = "tested"
    with _lock: _caps = found
    _done.set()
    log.info("this computer: %s", H.describe(info))
    log.info("graphics cards for converting: %s (%s in %.1fs)", summary(found), how, time.time() - t)
    return found


_devices = None

def device_pre(index):
    """FFmpeg's arguments that pin Intel Quick Sync to one graphics adapter (its DirectX number), when there are two"""
    return ["-init_hw_device", f"qsv=hw,child_device={int(index)},child_device_type=d3d11va"]

def devices(force=False):
    """each Intel adapter that can convert on its own, found by a one-second test pinned to it:
    [{'index', 'name', 'vram_mb', 'secs'}…], the dedicated card first. Only Windows lists adapters by number; elsewhere (or when
    nothing is found) the list is empty and conversion uses whatever FFmpeg picks. Tested once per run."""
    global _devices
    if _devices is not None and not force: return _devices
    found = []
    try:
        if sys.platform == "win32" and best() == "qsv":
            ff = _ffmpeg()
            src = ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=1"]
            for a in cards():
                if a.get("vendor") != "intel" or a.get("index") is None: continue
                t = time.time()
                code, out = _run([ff, "-hide_banner", "-v", "error", "-nostdin"] + device_pre(a["index"]) + src
                                 + ["-c:v", "h264_qsv", "-frames:v", "24", "-f", "null", "-"])
                if code == 0: found.append({"index": a["index"], "name": a["name"], "vram_mb": a.get("vram_mb", 0), "secs": round(time.time() - t, 2)})
                else: log.info("%s can't be used on its own for converting: %s", a["name"], (out.strip().splitlines() or ["no reason"])[-1][:150])
            found.sort(key=lambda d: -d["vram_mb"])
    except Exception: log.exception("testing the graphics adapters one by one")
    _devices = found
    log.info("graphics adapters that can each convert: %s", ", ".join(f"{d['name']} (#{d['index']})" for d in found) or "none found separately")
    return found

def _pick(found):
    pick = _setting() or "auto"
    if pick == "cpu": return None
    usable = [f for f in ORDER if (found.get("families") or {}).get(f, {}).get("works")]
    return pick if pick in usable else (usable[0] if usable else None)


def _load():
    p = _path()
    try:
        with open(p, encoding="utf-8") as f: return json.load(f)
    except FileNotFoundError:
        # WARNING: the normal end: the graphics card has not been tried yet.
        return None
    except (OSError, ValueError, TypeError) as _caught:
        logs.failed("gpu._load: with open(p, encoding='utf-8') as f:", _caught)
        return None


def _setting():
    try:
        import config as C
        if not C.get("convert.use_gpu", True): return "cpu"
        return C.get("convert.encoder", "auto")
    except Exception as _failed: logs.failed("gpu._setting", _failed); return "auto"


def _path():
    try:
        import config as C; return C.path("logs", "graphics_card.json")
    except Exception as _failed: logs.failed("gpu._path", _failed); return None


def _save(found):
    p = _path()
    if not p: return
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f: json.dump({k: v for k, v in found.items() if k != "hardware"}, f, indent=1)
    except OSError as _caught:
        logs.failed("gpu._save: os.makedirs(os.path.dirname(p), exist_ok=True)", _caught)


def start(force=False):
    """at start-up (and Check again on Settings): in the background, so nothing waits for it"""
    global _caps
    if force: _caps = None; _done.clear()
    job_manager.thread("graphics-card check", detect, kwargs={'force': force}, lane="organizer", loop=True).start()


def caps(wait=30):
    """what was found (waits for the start-up check if it's still running; checks now if it never ran)"""
    if _caps is not None: return _caps
    if _started(): _done.wait(wait)
    return _caps if _caps is not None else detect()

def _started(): return any(t.name == "graphics-card check" for t in threading.enumerate())


def best():
    """the kind of card to convert on: 'nvenc', 'qsv', 'amf', or None for the processor"""
    if _setting() == "cpu": return None
    c = caps()
    return c.get("best") if c else None


def card_decodes(fam, codec):
    """can the card behind this encoder read this kind of video itself (so the picture never leaves the card)?"""
    from tools import hardware as H
    c = (caps() or {}).get("families", {}).get(fam) or {}
    ok = H.decodes({"decoders": c.get("decoders")}, codec)
    # WARNING: not in the table: let the try find out
    return True if ok is None else ok


def forget(fam, what):
    """a real film showed the card can't do it after all: not tried again this run"""
    c = (_caps or {}).get("families", {}).get(fam)
    if c is not None:
        c[what] = False
        # WARNING: the start-up test alone never rules the card out
        if what == "resizes": c["resize_failed"] = True


def summary(found=None):
    """one line for people: 'converts on Intel Quick Sync (resizes on the card too)' / 'no graphics card that can convert:
    the processor does it'"""
    found = found or _caps
    if not found: return "not checked yet"
    best = found.get("best")
    if not best:
        if _setting() == "cpu": return "the processor converts (Settings: the graphics card is switched off for converting)"
        tried = [FAMILIES[f]["name"] for f in found.get("families", {})]
        return ("no graphics card that can convert" + (f" ({', '.join(tried)} didn't work)" if tried else "")
                + ": the processor converts")
    f = found["families"][best]
    extra = [FAMILIES[x]["name"] for x, v in found["families"].items() if v.get("works") and x != best]
    card = f.get("card") or ""
    return (f"converts on {card + ' with ' if card else ''}{FAMILIES[best]['name']}" + (" (resizes on the card too)" if f.get("resizes") else " (the processor resizes)")
            + (f", {'/'.join(c.upper() for c in f.get('codecs', []))}" if f.get("codecs") else "")
            + (f"; also works: {', '.join(extra)}" if extra else ""))
