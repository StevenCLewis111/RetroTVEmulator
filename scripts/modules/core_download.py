"""Download Cores (F10): each console with no core gets one from libretro's own server.

Owns: which cores each console gets (CORE_DOWNLOAD_CORES; the first is fetched
first and made live), whether a console's folder (assets/cores/<console>) holds a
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
# WARNING: the fallback values below must match CORE_DOWNLOAD_SYSTEM_URL, CORE_DOWNLOAD_SYSTEM_FILES and GAME_ARCHIVE_MAX_ENTRIES / GAME_ARCHIVE_MAX_ENTRY_BYTES in performance_governor.py; they are used only when that module fails to import.
SYSTEM_URL = _gov.CORE_DOWNLOAD_SYSTEM_URL if _gov is not None else "https://buildbot.libretro.com/assets/system"
SYSTEM_FILES = _gov.CORE_DOWNLOAD_SYSTEM_FILES if _gov is not None else {}
MAX_ENTRIES = _gov.GAME_ARCHIVE_MAX_ENTRIES if _gov is not None else 20000
MAX_ENTRY_BYTES = _gov.GAME_ARCHIVE_MAX_ENTRY_BYTES if _gov is not None else 8 * 1024 ** 3


def core_file_name(name):
    """The core's .dll file name as libretro builds it (fceumm -> fceumm_libretro.dll)."""
    return str(name) + CORE_SUFFIX


def has_core(cores_dir, console):
    """True when the console's folder holds a core file already."""
    folder = os.path.join(cores_dir, console)
    try:
        return any(f.lower().endswith(CORE_SUFFIX) for f in os.listdir(folder))
    except OSError as _caught:
        _log_swallowed("has_core: return any((f.lower().endswith(CORE_SUFFIX) for f in os.listdir(folder", _caught)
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


def system_files_dir(cores_dir, console):
    """Where a console's core reads its system files (CORE_DOWNLOAD_SYSTEM_FILES): assets/cores/<console>/system/<its folders>; None for a console with none."""
    entry = SYSTEM_FILES.get(console)
    if entry is None:
        return None
    return os.path.join(cores_dir, console, "system", *entry[1])


def has_system_files(cores_dir, console):
    """True when the console needs no system files or its folder holds them: the marker file itself, or, for a marker folder, the file of the download it names, else any file in it."""
    entry = SYSTEM_FILES.get(console)
    if entry is None:
        return True
    target = system_files_dir(cores_dir, console)
    if entry[3] == "file":
        return os.path.isfile(os.path.join(target, entry[2]))
    if len(entry) > 4:
        # WARNING: a folder that other files were put in first (GameCube's BIOS in Sys/GC/USA) is not the download: one of its own files shows it is there.
        return os.path.isfile(os.path.join(target, entry[4]))
    try:
        return any(os.scandir(target))
    except FileNotFoundError:
        # WARNING: the normal end: the folder has not been made yet.
        return False
    except OSError as error:
        _log_swallowed("core_download: looking in %s" % target, error)
        return False


def missing_system_files(cores_dir, consoles):
    """The consoles of the list whose core needs system files that their folder does not hold yet, in the list's order."""
    return [c for c in consoles if not has_system_files(cores_dir, c)]


def _system_file_members(archive, marker, kind):
    """[(member name, path inside the target folder)] of the zip's files that belong in the target folder: the files under the marker folder, or the files beside and under the marker file; [] when the zip holds no marker."""
    names = [n for n in archive.namelist() if not n.endswith("/")]
    prefix = None
    for name in names:
        parts = name.replace("\\", "/").split("/")
        lowered = [p.lower() for p in parts]
        if kind == "folder" and marker.lower() in lowered[:-1]:
            prefix = parts[:lowered.index(marker.lower()) + 1]
            break
        if kind == "file" and lowered[-1] == marker.lower():
            prefix = parts[:-1]
            break
    if prefix is None:
        return []
    out = []
    for name in names:
        parts = name.replace("\\", "/").split("/")
        if [p.lower() for p in parts[:len(prefix)]] != [p.lower() for p in prefix]:
            continue
        rest = parts[len(prefix):]
        if not rest or any(p in ("", ".", "..") or ":" in p for p in rest):
            continue
        out.append((name, os.path.join(*rest)))
    return out


def download_system_files(cores_dir, consoles, fetch=None):
    """Downloads the system files of each console of the list that lacks them (GameCube's Dolphin Sys folder, PSP's PPSSPP data) from libretro's server, the same zips RetroArch's Core System Files Downloader takes, and puts them where the core reads them. Returns ({console: files written}, {console: why it failed})."""
    placed, failed = {}, {}
    for console in missing_system_files(cores_dir, consoles):
        zip_name, _folders, marker, kind = SYSTEM_FILES[console][:4]
        url = "%s/%s" % (SYSTEM_URL.rstrip("/"), zip_name)
        target = system_files_dir(cores_dir, console)
        try:
            data = (fetch or _read_url)(url, TIMEOUT_SECONDS)
        except Exception as error:
            failed[console] = "%s could not be downloaded from %s: %s" % (zip_name, url, error)
            log.warning("[CORE DOWNLOAD] %s: %s", console, failed[console])
            continue
        written = 0
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members = _system_file_members(archive, marker, kind)
                if not members:
                    raise OSError("the download of %s holds no %s" % (url, marker))
                if len(members) > MAX_ENTRIES:
                    raise OSError("the download of %s holds %d files, more than %d" % (url, len(members), MAX_ENTRIES))
                for name, relative in members:
                    if archive.getinfo(name).file_size > MAX_ENTRY_BYTES:
                        raise OSError("%s in %s is larger than %d bytes" % (name, url, MAX_ENTRY_BYTES))
                    path = os.path.join(target, relative)
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path + ".part", "wb") as fh:
                        fh.write(archive.read(name))
                    os.replace(path + ".part", path)
                    written += 1
        except (OSError, zipfile.BadZipFile) as error:
            failed[console] = "%s: %s (%d file(s) were written before it stopped)" % (zip_name, error, written)
            log.warning("[CORE DOWNLOAD] %s: the system files could not be put in place: %s", console, failed[console])
            continue
        placed[console] = written
        log.info("[CORE DOWNLOAD] %s: %s from libretro, %d file(s) put in %s", console, zip_name, written, target)
    return placed, failed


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
    """Downloads each (console, core) of wanted, each core once, into assets/cores/<console>/<core>_libretro.dll; progress(done, total) after each. Returns ({console: [path]}, {console: why one failed}, [files written])."""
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


__all__ = ["system_files_dir", "has_system_files", "missing_system_files", "download_system_files", "core_file_name", "has_core", "consoles_to_download", "missing_cores", "fetch_core", "download_missing", "download_rest", "CORES", "PICKS"]
