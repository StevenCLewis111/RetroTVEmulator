"""What this computer is: its graphics cards (straight from DirectX, the way Windows' own graphics system lists them), what
each card family can play in hardware, its processor and its memory. Read when the Organizer starts.

Borrowed from the Retro TV Emulator (retro_tv_emulator.py _detect_gpu_tier and scripts/modules/performance_governor.py:
BOOT_SCAN_GPU_TABLE, rate_gpu, _read_cpu_name, the memory read, make_hardware_fingerprint), so both programs see the
same machine the same way. Nothing here can stop the Organizer starting: every read fails soft to "not known"."""
import ctypes, hashlib, logging, os, re, subprocess, sys
# WARNING: logs.failed: a failure carried past is written down once
import logs

log = logging.getLogger("retro_tv.organizer.hardware")
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

VENDOR_IDS = {0x10DE: "nvidia", 0x8086: "intel", 0x1002: "amd", 0x1022: "amd", 0x1414: "microsoft"}
_VENDOR_NAMES = (("nvidia", r"nvidia|geforce|quadro|titan"), ("intel", r"intel"),
                 ("amd", r"\bamd\b|radeon|\bati\b|firepro"), ("microsoft", r"microsoft"))

# WARNING: (the emulator's BOOT_SCAN_GPU_TABLE) each chip name matched top to bottom, first match wins:
# WARNING: pattern, vendor, family, about the year it came out, the video formats its decoder plays
GPU_TABLE = (
    (r"basic render|basic display", "microsoft", "software", 0, ()),
    (r"rtx\s*50\d\d", "nvidia", "rtx 50", 2025, ("h264", "hevc", "vp9", "av1")),
    (r"rtx\s*40\d\d", "nvidia", "rtx 40", 2022, ("h264", "hevc", "vp9", "av1")),
    (r"rtx\s*30\d\d|rtx\s*a\d{3,4}", "nvidia", "rtx 30", 2020, ("h264", "hevc", "vp9", "av1")),
    (r"rtx\s*20\d\d|gtx\s*16\d\d|quadro rtx", "nvidia", "rtx 20 / gtx 16", 2018, ("h264", "hevc", "vp9")),
    (r"gtx?\s*10[3-8]0|titan x|quadro p\d", "nvidia", "gtx 10 / gt 1030", 2016, ("h264", "hevc", "vp9")),
    (r"gtx\s*9[5-9]0|gtx\s*750|gtx\s*9\d0m|quadro m\d", "nvidia", "gtx 900 / 750", 2014, ("h264",)),
    (r"g[tx]{1,2}x?\s*[67]\d0|quadro k\d", "nvidia", "gt/gtx 600-700", 2012, ("h264",)),
    (r"g[tx]{1,2}x?\s*[45]\d0|quadro [0-9]{3,4}\b", "nvidia", "gt/gtx 400-500", 2010, ("h264",)),
    (r"geforce|quadro|nvs", "nvidia", "older geforce", 2008, ("h264",)),
    (r"\barc\b", "intel", "arc", 2022, ("h264", "hevc", "vp9", "av1")),
    (r"iris\(r\)?\s*xe|uhd graphics 7\d\d|uhd graphics$|intel\(r\) graphics$", "intel", "xe", 2020, ("h264", "hevc", "vp9", "av1")),
    (r"uhd graphics 6\d\d\b|hd graphics 6\d\d\b|iris\(r\)?\s*plus graphics 6\d\d\b", "intel", "uhd/hd 600", 2017, ("h264", "hevc", "vp9")),
    (r"hd graphics 5\d\d\b|iris\(r\)?\s*(pro )?graphics 5\d\d\b|iris\(r\)?\s*plus graphics 6[45]0", "intel", "hd 500", 2015, ("h264", "hevc")),
    (r"hd graphics [56]\d{3}|iris\(r\)?\s*(pro )?graphics 6\d{3}", "intel", "hd 5000-6000", 2014, ("h264",)),
    (r"hd graphics 4\d{3}|iris\(r\)?\s*(pro )?graphics 5\d{3}", "intel", "hd 4000-5000 (haswell)", 2013, ("h264",)),
    (r"hd graphics (2500|4000)", "intel", "hd 2500/4000", 2012, ("h264",)),
    (r"hd graphics", "intel", "hd graphics (older)", 2011, ("h264",)),
    (r"\bgma\b|media accelerator", "intel", "gma", 2008, ()),
    (r"rx\s*9\d{3}", "amd", "rx 9000", 2025, ("h264", "hevc", "vp9", "av1")),
    (r"rx\s*7\d{3}|radeon 7[0-9]0m", "amd", "rx 7000", 2022, ("h264", "hevc", "vp9", "av1")),
    (r"rx\s*6\d{3}|radeon 6[0-9]0m", "amd", "rx 6000", 2020, ("h264", "hevc", "vp9", "av1")),
    (r"rx\s*5\d{3}\b", "amd", "rx 5000", 2019, ("h264", "hevc", "vp9")),
    (r"vega|radeon\(tm\)? graphics$|radeon graphics$|radeon vii", "amd", "vega / apu", 2017, ("h264", "hevc", "vp9")),
    (r"rx\s*[45][0-9]0\b|rx\s*5[0-9]0x?\b", "amd", "rx 400-500", 2016, ("h264", "hevc")),
    (r"r[579]\s*[23m]\d\d|r9 fury|r9 nano", "amd", "r5/r7/r9", 2013, ("h264",)),
    (r"hd\s*[78]\d{3}", "amd", "hd 7000-8000", 2012, ("h264",)),
    (r"hd\s*[56]\d{3}", "amd", "hd 5000-6000", 2010, ("h264",)),
    (r"radeon|firepro|ati ", "amd", "older radeon", 2008, ("h264",)),
)
# WARNING: FFmpeg's codec names
DECODER_NAMES = {"h264": {"h264"}, "hevc": {"hevc", "h265"}, "vp9": {"vp9"}, "av1": {"av1"}}


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


# WARNING: ---------------------------------------------------------------- the graphics cards (DirectX, as the emulator does it)
class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_uint8 * 8)]

class _ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", ctypes.c_uint32), ("DeviceId", ctypes.c_uint32),
                ("SubSysId", ctypes.c_uint32), ("Revision", ctypes.c_uint32), ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t), ("SharedSystemMemory", ctypes.c_size_t),
                ("AdapterLuid", ctypes.c_int64), ("Flags", ctypes.c_uint32)]

_FLAG_SOFTWARE = 0x2


def _com(ptr, slot, restype, argtypes, *args):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value
    fn = ctypes.cast(vtbl + slot * ctypes.sizeof(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)).contents.value
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn)(ptr, *args)


def _dxgi_adapters():
    """every adapter DirectX lists: name, vendor, dedicated memory, and whether it's a software stand-in"""
    factory, out = ctypes.c_void_p(), []
    iid = _GUID(0x7B7166EC, 0x21C7, 0x44AE, (ctypes.c_uint8 * 8)(0xB2, 0x1A, 0xC9, 0xAE, 0x32, 0x1A, 0xE3, 0x69))
    try:
        if ctypes.windll.dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory: return []
        for i in range(16):
            ad = ctypes.c_void_p()
            if _com(factory, 12, ctypes.c_int32, [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)], i, ctypes.byref(ad)) != 0 or not ad:
                break
            try:
                d = _ADAPTER_DESC1()
                if _com(ad, 10, ctypes.c_int32, [ctypes.POINTER(_ADAPTER_DESC1)], ctypes.byref(d)) == 0:
                    out.append({"index": i, "name": d.Description.strip(), "vendor": VENDOR_IDS.get(int(d.VendorId), _vendor_of(d.Description)),
                                "vram_mb": int(d.DedicatedVideoMemory // 2**20),
                                "software": bool(d.Flags & _FLAG_SOFTWARE) or int(d.VendorId) == 0x1414})
            finally: _com(ad, 2, ctypes.c_uint32, [])
    finally:
        if factory: _com(factory, 2, ctypes.c_uint32, [])
    return out


def _run(args, timeout=20):
    try:
        r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        return r.returncode, r.stdout or ""
    except Exception as _failed: logs.failed("hardware._run", _failed); return -1, ""


def _vendor_of(name):
    low = " ".join(str(name or "").lower().split())
    return next((v for v, pat in _VENDOR_NAMES if re.search(pat, low)), "unknown")


def adapters():
    """the real graphics cards, most dedicated memory first (DirectX; PowerShell or lspci when that can't be read)"""
    found = []
    if sys.platform == "win32":
        try: found = _dxgi_adapters()
        except Exception as e: log.info("DirectX couldn't list the graphics cards (%s): asking Windows another way", e)
        if not found:
            code, out = _run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name + '|' + $_.AdapterRAM }"])
            for line in out.splitlines() if code == 0 else []:
                name, _, ram = line.strip().partition("|")
                if name: found.append({"name": name, "vendor": _vendor_of(name), "vram_mb": int(ram) // 2**20 if ram.isdigit() else 0,
                                       "software": bool(re.search(r"(?i)basic display|basic render|remote display", name))})
    else:
        code, out = _run(["lspci"], timeout=_wait_s("WAIT_ORGANIZER_HARDWARE_ADAPTERS_TIMEOUT", 10))
        for line in out.splitlines() if code == 0 else []:
            if re.search(r"VGA|3D|Display", line):
                name = line.split(": ", 1)[-1].strip(); found.append({"name": name, "vendor": _vendor_of(name), "vram_mb": 0, "software": False})
    skip = re.compile(r"(?i)remote display|virtual|parsec|spacedesk|mirage|dummy|indirect display")
    real = [a for a in found if not a["software"] and not skip.search(a["name"])]
    for a in real: a.update(rate_gpu(a["name"]))
    return sorted(real, key=lambda a: a.get("vram_mb", 0), reverse=True)


def rate_gpu(name):
    """(the emulator's rate_gpu) a card's family, about the year it came out, and the formats its decoder plays (None: not known)"""
    low = " ".join(str(name or "").lower().split()); vendor = _vendor_of(name)
    for pattern, row_vendor, family, year, decoders in GPU_TABLE:
        if row_vendor == vendor and re.search(pattern, low):
            return {"family": family, "year": year or None, "decoders": list(decoders)}
    return {"family": "unknown", "year": None, "decoders": None}


def decodes(card, codec):
    """can this card read a video of this codec on its own? (None when the card isn't in the table: let the try find out)"""
    if not card or card.get("decoders") is None: return None
    codec = (codec or "").lower()
    return any(codec in DECODER_NAMES.get(d, {d}) for d in card["decoders"])


# WARNING: ---------------------------------------------------------------- the processor and the memory
def cpu_name():
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return " ".join(str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).split())
        except Exception as _failed: logs.failed("hardware.cpu_name", _failed); return ""
    try:
        with open("/proc/cpuinfo") as f:
            m = re.search(r"model name\s*:\s*(.+)", f.read())
            return " ".join(m.group(1).split()) if m else ""
    except OSError:
        # WARNING: the normal end: this system does not have it.
        return ""


def ram_gb():
    if sys.platform == "win32":
        try:
            class _Mem(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong), ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = _Mem(); m.dwLength = ctypes.sizeof(_Mem)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)): return round(m.ullTotalPhys / 2**30, 1)
        except Exception as _failed: logs.failed("hardware.ram_gb", _failed)
        return 0.0
    try: return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (ValueError, OSError, AttributeError):
        # WARNING: the normal end: this system does not have it.
        return 0.0


def read():
    """everything above, in one go (well under a second)"""
    out = {"cards": [], "cpu": "", "cores": os.cpu_count() or 1, "ram_gb": 0.0}
    for k, fn in (("cards", adapters), ("cpu", cpu_name), ("ram_gb", ram_gb)):
        try: out[k] = fn()
        except Exception as e: log.info("couldn't read %s: %s", k, e)
    return out


def fingerprint(info, extra=""):
    """(the emulator's make_hardware_fingerprint) the same while the hardware is the same, so the slow checks aren't redone
    on every start: processor, cores, memory (to 4 GB), the cards and their memory, plus `extra` (FFmpeg's own build)"""
    parts = ["c" + " ".join(str(info.get("cpu") or "?").lower().split()), "l%d" % info.get("cores", 0),
             "r%d" % int(round((info.get("ram_gb") or 0) / 4.0) * 4),
             "g" + ";".join(sorted(f"{c['name'].lower()}:{c.get('vram_mb', 0)}" for c in info.get("cards") or [])), "x" + str(extra)]
    return hashlib.sha1("|".join(parts).encode("utf-8", "replace")).hexdigest()[:12]


def describe(info):
    """'Intel(R) Arc(TM) A380 Graphics (6 GB) · AMD Ryzen 7 5800X, 16 threads, 32 GB'"""
    cards = ", ".join(c["name"] + (f" ({c['vram_mb'] / 1024:.0f} GB)" if c.get("vram_mb", 0) >= 1024 else "") for c in info.get("cards") or [])
    return (cards or "no graphics card found") + (f" · {info['cpu']}" if info.get("cpu") else "") + \
           f", {info.get('cores', 0)} threads" + (f", {info['ram_gb']:.0f} GB" if info.get("ram_gb") else "")
