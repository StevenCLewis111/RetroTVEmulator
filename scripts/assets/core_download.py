"""Download Cores (F10): each console with no core gets one from libretro's own server.

Owns: which cores each console gets (CORE_DOWNLOAD_CORES; the first is fetched
first and made live), whether a console's folder (main/cores/<console>) holds a
core yet, and fetching a core's zip from libretro's buildbot and putting its .dll
into the folders of every console that needs it: first one core for each console
that has none (with the load bar), then the rest of every console's cores. Does not own: remembering the core as the console's live one (the game
deck's _assign_default_cores_after_scan) or the Scans page (ui.py, the main script).

WARNING: owner 2026-11-29: Retro TV is "completely open source, free to use, free
to download and we accept no donations, fees, or charges in any way", so every
core may be offered, the non-commercial ones too; each core is fetched from
libretro's server when the viewer asks, one at a time, and never shipped with the app.
"""
import io
import logging
import os
import urllib.request
import zipfile

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    log.warning("[FAILURE] core_download: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


# WARNING: the fallback values below must match CORE_DOWNLOAD_URL, CORE_DOWNLOAD_CORES and CORE_DOWNLOAD_TIMEOUT_SECONDS in performance_governor.py; they are used only when that module fails to import.
DOWNLOAD_URL = _gov.CORE_DOWNLOAD_URL if _gov is not None else "https://buildbot.libretro.com/nightly/windows/x86_64/latest"
CORES = _gov.CORE_DOWNLOAD_CORES if _gov is not None else {}
PICKS = {console: names[0] for console, names in CORES.items() if names}
TIMEOUT_SECONDS = _gov.CORE_DOWNLOAD_TIMEOUT_SECONDS if _gov is not None else 120.0
CORE_SUFFIX = "_libretro.dll"


def core_file_name(name):
    """The core's .dll file name as libretro builds it (fceumm -> fceumm_libretro.dll)."""
    return str(name) + CORE_SUFFIX


def has_core(cores_dir, console):
    """True when the console's folder holds a core file already."""
    folder = os.path.join(cores_dir, console)
    try:
        return any(f.lower().endswith(CORE_SUFFIX) for f in os.listdir(folder))
    except OSError:
        return False


def consoles_to_download(cores_dir, consoles):
    """The consoles of the list that have a core to download and none in their folder yet, in the list's order."""
    return [c for c in consoles if c in PICKS and not has_core(cores_dir, c)]


def _read_url(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": "RetroTVEmulator"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_core(name, fetch=None):
    """The bytes of the core's .dll, from its zip on libretro's server; raises OSError when it cannot be had. `fetch(url, timeout)` is replaceable for tests."""
    url = "%s/%s.zip" % (DOWNLOAD_URL.rstrip("/"), core_file_name(name))
    try:
        data = (fetch or _read_url)(url, TIMEOUT_SECONDS)
    except Exception as error:
        raise OSError("%s could not be downloaded from %s: %s" % (core_file_name(name), url, error)) from error
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            inside = [n for n in archive.namelist() if os.path.basename(n).lower() == core_file_name(name).lower()]
            if not inside:
                raise OSError("the download of %s holds no %s" % (url, core_file_name(name)))
            return archive.read(inside[0])
    except zipfile.BadZipFile as error:
        raise OSError("the download of %s is not a zip: %s" % (url, error)) from error


def missing_cores(cores_dir, consoles):
    """[(console, core)] of every core of CORE_DOWNLOAD_CORES the consoles' folders do not hold yet, in console order and each console's own order."""
    out = []
    for console in consoles:
        folder = os.path.join(cores_dir, console)
        try:
            held = {f.lower() for f in os.listdir(folder)}
        except OSError:
            held = set()
        out.extend((console, name) for name in CORES.get(console, []) if core_file_name(name).lower() not in held)
    return out


def _place(cores_dir, wanted, fetch, progress=None):
    """Downloads each (console, core) of wanted, each core once, into main/cores/<console>/<core>_libretro.dll; progress(done, total) after each. Returns ({console: [path]}, {console: why one failed}, [files written])."""
    placed, failed, written = {}, {}, []
    got = {}
    for done, (console, name) in enumerate(wanted, 1):
        if name not in got:
            try:
                got[name] = fetch_core(name, fetch)
                log.info("[CORE DOWNLOAD] %s: %d KB from libretro", core_file_name(name), len(got[name]) // 1024)
            except OSError as error:
                got[name] = error
                log.warning("[CORE DOWNLOAD] %s", error)
        if isinstance(got[name], OSError):
            failed[console] = str(got[name])
        else:
            folder = os.path.join(cores_dir, console)
            path = os.path.join(folder, core_file_name(name))
            try:
                os.makedirs(folder, exist_ok=True)
                with open(path + ".part", "wb") as fh:
                    fh.write(got[name])
                os.replace(path + ".part", path)
                placed.setdefault(console, []).append(path)
                written.append(path)
            except OSError as error:
                _log_swallowed("_place: writing %s" % path, error)
                failed[console] = "could not be written: %s" % error
        if progress is not None:
            progress(done, len(wanted))
    return placed, failed, written


def download_missing(cores_dir, consoles, fetch=None, progress=None):
    """The first stage: the first core of every console of the list that has none (consoles_to_download). Returns ({console: [path]}, {console: why it failed}, [files written])."""
    return _place(cores_dir, [(c, PICKS[c]) for c in consoles_to_download(cores_dir, consoles)], fetch, progress)


def download_rest(cores_dir, consoles, fetch=None):
    """The second stage, in the background: every core of every console of the list that its folder does not hold yet (missing_cores). Same return as download_missing."""
    return _place(cores_dir, missing_cores(cores_dir, consoles), fetch)


__all__ = ["core_file_name", "has_core", "consoles_to_download", "missing_cores", "fetch_core", "download_missing", "download_rest", "CORES", "PICKS"]
