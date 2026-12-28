"""Server-side file facts for Retro TV networking.

Owns: finding which Windows file shares cover the server's media folders, and
reading the server's media library (read-only) so a User PC gets, for every
scheduled file, the same facts the server holds: length, loudness gain,
letterbox box, stream layout and where the file lives on a share.
Does not own: the wire protocol (server_sync.py) or the User side (remote_files.py).

WARNING: only facts and share-relative locations leave this module. A media
file's bytes never cross the app's connection; the User PC plays the file
from one of the server's served folders, read over the server's HTTP file
server (server_http_files.py) only.
"""
from __future__ import annotations

import json
import logging
import ntpath
import os
import sqlite3
import sys
import time

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    log.warning("[FAILURE] server_files: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None

# WARNING: the library columns a User PC receives. The owner's own choices (audio track picked, loudness learning, captions text) are left out on purpose: they belong to the server's owner, not to the file.
# WARNING: owner 2026-11-27: "for pictureboxing you just need the result, duration is just the decided number ... loudness is a number ... i dont want unnecessary transfer of information"; only results travel: never the loudness sample windows behind a gain, nor a guessed length (a User guesses one itself from its own files, with no transfer).
FACT_COLUMNS = (
    "duration", "duration_source", "width", "height", "dar_num", "dar_den",
    "audio_streams", "subtitle_streams", "header_probed_at",
    "picture_box", "picture_box_detector_version",
    "gain", "gain_target_lufs", "gain_scan_version", "gain_convergence_db",
    "manual_gain_db", "gain_checked", "track_gains",
    "confirmed_unplayable", "confirmed_no_audio", "no_audio_reason",
    "captions_source", "captions_reason", "real_end_checked", "audio_one_side",
    # WARNING: owner 2026-12-27 ("that Hub list is sent to the streaming computer to have all the same relevant information. What do you know, the streaming computer now knows what the rating is"): the file's show or movie (title_key) and its rating and audience go with the file, and the title's own facts with the first file of it (entry["t"]), so captions made on a User PC follow the title's rating as the server's do.
    "title_key", "content_rating", "audience",
)

_MEDIA_SUFFIXES = (
    ".avi", ".mkv", ".mp4", ".m4v", ".mpg", ".mpeg", ".wmv", ".mov", ".flv",
    ".webm", ".ts", ".m2ts", ".vob", ".divx", ".ogv", ".3gp", ".asf",
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".wma", ".aac",
)


def library_db_path(base_dir):
    """The media library file the program really writes: its 'assets' folder (inside the program's own folder when installed), not the program folder itself."""
    # WARNING: owner 2026-11-10: the server read <program folder>/media_library, where the library never is (the program keeps it under its main folder), so no server ever sent a file fact and every User saw `facts_saved=0` and unknown lengths; the same path must be used by the program, the service and the background scan.
    try:
        import media_library
        path = media_library.default_db_path()
        if os.path.isfile(path):
            return path
    except Exception as exc:
        log.warning("[SERVER DIAG] could not find the program's media library folder: %s", exc)
    return os.path.join(str(base_dir or ""), "media_library", "library.sqlite3")


def _norm(path) -> str:
    return os.path.normpath(os.path.abspath(str(path))).lower()


def _win(path) -> str:
    """A Windows path in one comparable form (separators, case, dots) whatever system this runs on."""
    return ntpath.normcase(ntpath.normpath(str(path)))


def _looks_like_local_media(text) -> bool:
    value = str(text or "")
    return (len(value) > 3 and value[1:3] in (":\\", ":/")
            and value.lower().endswith(_MEDIA_SUFFIXES))


def collect_paths(value, found=None, depth=0):
    """Every drive-letter media file path written anywhere inside a slot's channels."""
    if found is None:
        found = {}
    if isinstance(value, str):
        if _looks_like_local_media(value):
            found[value] = True
    elif depth < 12 and isinstance(value, dict):
        for item in value.values():
            collect_paths(item, found, depth + 1)
    elif depth < 12 and isinstance(value, (list, tuple)):
        for item in value:
            collect_paths(item, found, depth + 1)
    return list(found)


# ============================================================================
# SECTION: Shares
# ============================================================================


def list_shares(base_dir=None):
    """{share name: folder} of this PC's disk shares. Windows keeps them in the registry, readable without administrator rights; an optional server_shares.json beside the program ({"name": "folder"}) adds or overrides."""
    shares = {}
    if sys.platform.startswith("win"):
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Services\LanmanServer\Shares")
            with key:
                index = 0
                while True:
                    try:
                        name, data, _kind = winreg.EnumValue(key, index)
                    except OSError:
                        # WARNING: the normal end: Windows has no more values in this key.
                        break
                    index += 1
                    if str(name).endswith("$"):
                        continue
                    fields = {}
                    for line in (data if isinstance(data, (list, tuple)) else []):
                        if "=" in str(line):
                            k, v = str(line).split("=", 1)
                            fields[k.strip().lower()] = v.strip()
                    if fields.get("type", "0") == "0" and fields.get("path"):
                        shares[str(name)] = fields["path"]
        except Exception as exc:
            log.warning("[SERVER DIAG] could not read this PC's shared folders: %s", exc)
    if not shares and sys.platform.startswith("win"):
        shares.update(_shares_from_powershell())
    if base_dir:
        try:
            with open(os.path.join(base_dir, "server_shares.json"), "r", encoding="utf-8") as fh:
                extra = json.load(fh)
            for name, folder in dict(extra).items():
                shares[str(name)] = str(folder)
        except FileNotFoundError:
            # WARNING: the normal end: no extra shared folders were saved.
            pass
        except (OSError, ValueError, TypeError) as caught_error:
            _log_swallowed("server_files: reading the extra shared folders file", caught_error)
    return shares


SERVED_FOLDERS_FILE = "server_served_folders.json"
_served_lock = __import__("threading").Lock()


def served_folders_path(base_dir):
    """The server's own list of the folders it serves, in the program's data folder (assets/data/.json)."""
    try:
        import media as _data_media
        folder = _data_media.server_data_dir_in_use(base_dir)
    except Exception as caught_error:
        _log_swallowed("server_files: finding the data folder for the served folder list", caught_error)
        folder = os.path.join(str(base_dir or ""), "assets", "data", ".json")
    return os.path.join(folder, SERVED_FOLDERS_FILE)


def served_folders(base_dir=None, windows_shares=None):
    """{name: folder} the server serves over HTTP and names in the paths it sends: its own saved list, with every folder Windows shares now added under the share's name (never renaming one it has); so switching Windows sharing off changes nothing for a User."""
    # WARNING: owner 2026-11-30 ("yes", to the server keeping its own list of media folders with the same names, so sharing can be switched off without anything changing for the User).
    path = served_folders_path(base_dir) if base_dir else None
    with _served_lock:
        saved = {}
        if path:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    saved = {str(k): str(v) for k, v in dict(json.load(fh)).items()}
            except FileNotFoundError:
                # WARNING: the normal end: the list is made the first time Windows shares are seen.
                saved = {}
            except (OSError, ValueError, TypeError) as caught_error:
                _log_swallowed("server_files: reading the served folder list", caught_error)
                saved = {}
        live = list_shares(base_dir) if windows_shares is None else dict(windows_shares)
        known = {_norm(v): k for k, v in saved.items()}
        added = []
        for name, folder in live.items():
            if _norm(folder) in known or str(name) in saved:
                continue
            saved[str(name)] = str(folder)
            known[_norm(folder)] = str(name)
            added.append(str(name))
        if added and path:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(saved, fh, indent=1, sort_keys=True)
                os.replace(tmp, path)
                log.info("[SERVER FILES] %d folder(s) added to the list this server serves over HTTP: %s", len(added), ", ".join(added))
            except OSError as caught_error:
                _log_swallowed("server_files: saving the served folder list", caught_error)
    return saved


SHARED_VIDEO_EXTENSIONS = (".mkv", ".mp4", ".m4v", ".mov", ".avi", ".webm", ".flv", ".mpg", ".mpeg", ".wmv", ".ts")


def make_shared_video_check(base_dir=None, shares_fn=None):
    """Returns a function path -> True when the file is a video that exists inside one of this server's shared folders (the share list is looked at again each minute), the files a User may be sent a header and index copy of. Anything else is refused."""
    import time as _time
    state = {"at": -1e9, "shares": {}}

    def allowed(path):
        try:
            if _time.monotonic() - state["at"] > 60.0:
                state["shares"] = shares_fn() if shares_fn else served_folders(base_dir)
                state["at"] = _time.monotonic()
            clean = os.path.normpath(str(path))
            if os.path.splitext(clean)[1].lower() not in SHARED_VIDEO_EXTENSIONS:
                return False
            return share_location(clean, state["shares"])[0] is not None and os.path.isfile(clean)
        except Exception as exc:
            log.warning("[SERVER FILES] could not tell whether %r is a shared video, so it is refused: %s", path, exc)
            return False
    return allowed


def _shares_from_powershell():
    """The same list from Windows' own share command, for a PC whose registry list could not be read."""
    try:
        import subprocess
        done = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-SmbShare | Where-Object { -not $_.Special } | Select-Object Name,Path | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=_wait_s("WAIT_SERVER_FILES_SHARES_FROM_POWERSHELL_TIMEOUT", 20),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (done.stdout or "").strip()
        if done.returncode != 0:
            # WARNING: owner 2026-12-27 (audit, logging rule 1): PowerShell's exit code and its own last error line.
            _said = [line.strip() for line in (done.stderr or "").splitlines() if line.strip()]
            log.warning("[SERVER DIAG] PowerShell could not list the shares: exit %s, %s", done.returncode, _said[-1][:200] if _said else "no error text")
        data = json.loads(out) if out else []
        if isinstance(data, dict):
            data = [data]
        return {str(d["Name"]): str(d["Path"]) for d in data if d.get("Name") and d.get("Path")}
    except Exception as exc:
        log.warning("[SERVER DIAG] could not list shares through PowerShell: %s", exc)
        return {}


def share_location(path, shares):
    """(share name, path inside the share with backslashes) for the share holding `path`, using the deepest matching shared folder; (None, None) when none covers it."""
    target = _win(path)
    best = None
    for name, folder in shares.items():
        root = _win(folder)
        if target == root or target.startswith(root.rstrip("\\") + "\\"):
            if best is None or len(root) > len(best[1]):
                best = (name, root)
    if best is None:
        return None, None
    return best[0], ntpath.normpath(str(path))[len(best[1]):].lstrip("\\")


# ============================================================================
# SECTION: Library facts
# ============================================================================


def caption_files_beside(paths):
    """{server path: the name of the caption file beside it, or "" when its folder holds none} for every path whose folder this PC could list; each folder is listed once. Empty when the caption rules (media.py) did not import."""
    # WARNING: owner 2026-11-29 (S321): the server, which has the files on its own disk, says which caption file sits beside each video, so a User PC never lists the server's folders over the share to find one.
    try:
        import media
        rank_of = media._sidecar_rank
    except Exception as exc:
        log.warning("[SERVER DIAG] the caption file rules did not load, so User PCs look for caption files themselves: %s", exc)
        return {}
    names_by_folder = {}
    found = {}
    for path in paths:
        folder, name = os.path.split(str(path))
        if folder not in names_by_folder:
            try:
                names_by_folder[folder] = os.listdir(folder or ".")
            except OSError as list_error:
                _log_swallowed("server_files: listing the folder %s" % folder, list_error)
                names_by_folder[folder] = None
        names = names_by_folder[folder]
        if names is None:
            continue
        stem_lower = os.path.splitext(name)[0].lower()
        best = None
        for entry in names:
            rank = rank_of(stem_lower, entry.lower())
            if rank is not None and (best is None or rank < best[0]):
                best = (rank, entry)
        found[path] = best[1] if best is not None else ""
    return found


def read_file_facts(db_path, paths, shares):
    """One entry per path: {"p": server path, "s": share or None, "r": path inside the share, "c": the caption file beside it ("" for none; left out when its folder could not be listed), and when the library knows the file "size", "mtime", "key", "f": {fact: value}}. Reads the library read-only."""
    entries = []
    conn = None
    if db_path and os.path.isfile(db_path):
        try:
            uri = "file:" + db_path.replace("\\", "/").replace("?", "%3f") + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=_wait_s("WAIT_SERVER_FILES_READ_FILE_FACTS_TIMEOUT", 2.0))
        except sqlite3.Error as exc:
            log.warning("[SERVER DIAG] could not open the media library to share file facts: %s", exc)
            conn = None
    use_columns = list(FACT_COLUMNS)
    if conn is not None:
        # WARNING: owner 2026-11-30: a library the program has not opened since a column was added lacks it; the facts it has are sent and the line says which are left out.
        try:
            present = {row[1] for row in conn.execute("PRAGMA table_info(library)")}
            use_columns = [c for c in FACT_COLUMNS if c in present]
            if len(use_columns) != len(FACT_COLUMNS):
                log.info("[SERVER DIAG] the media library has no %s column yet; those facts are not sent until it does",
                         ", ".join(c for c in FACT_COLUMNS if c not in present))
        except sqlite3.Error as exc:
            log.warning("[SERVER DIAG] could not read the media library's columns: %s", exc)
    columns = ", ".join("l." + c for c in use_columns)
    try:
        _ordered = sorted(paths, key=str.lower)
        _located = {path: share_location(path, shares) for path in _ordered}
        _captions = caption_files_beside([path for path in _ordered if _located[path][0] is not None])
        _titles_sent = set()
        for path in _ordered:
            share, rel = _located[path]
            entry = {"p": path, "s": share, "r": rel}
            if path in _captions:
                entry["c"] = _captions[path]
            if conn is not None and share is not None:
                try:
                    row = conn.execute(
                        "SELECT k.size, k.mtime, k.content_key, " + columns +
                        " FROM path_keys k JOIN library l ON l.content_key = k.content_key"
                        " WHERE k.norm_path = ?", (_norm(path),)).fetchone()
                except sqlite3.Error as exc:
                    log.warning("[SERVER DIAG] media library read failed: %s", exc)
                    row = None
                if row is not None:
                    entry["size"], entry["mtime"], entry["key"] = row[0], row[1], row[2]
                    entry["f"] = {c: v for c, v in zip(use_columns, row[3:]) if v is not None}
                    # WARNING: owner 2026-11-14: only the burned-in caption verdict travels in these two columns; anything else saved there is the server owner's own.
                    if not str(entry["f"].get("captions_reason") or "").startswith("burned_in_v"):
                        entry["f"].pop("captions_source", None)
                        entry["f"].pop("captions_reason", None)
                    _title_key = entry["f"].get("title_key")
                    if _title_key and _titles_sent is not None and _title_key not in _titles_sent:
                        _titles_sent.add(_title_key)
                        try:
                            _title = conn.execute("SELECT kind, name, content_rating, audience, genres, names, source FROM hub_title_facts WHERE title_key = ?",
                                                  (_title_key,)).fetchone()
                        except sqlite3.Error as exc:
                            # WARNING: one line for the whole list: a HUB that cannot be read for one title cannot be read for the next either.
                            log.warning("[SERVER DIAG] the shows' and movies' facts could not be read; this list goes out without them: %s", exc)
                            _titles_sent, _title = None, None
                        if _title is not None:
                            entry["t"] = dict(zip(("kind", "name", "content_rating", "audience", "genres", "names", "source"), _title))
            entries.append(entry)
    finally:
        if conn is not None:
            conn.close()
    return entries


def make_provider(db_path, base_dir=None, shares_fn=None):
    """A files provider for ScheduleBroadcaster: given a slot's channels, returns its file entries."""
    shares_fn = shares_fn or (lambda: served_folders(base_dir))

    def provide(channels):
        shares = shares_fn()
        paths = collect_paths(channels)
        entries = read_file_facts(db_path, paths, shares)
        missing = [e["p"] for e in entries if e["s"] is None]
        if missing:
            log.warning("[SERVER DIAG] %d scheduled file(s) are in no shared folder, for example %s; shares this PC lists: %s",
                        len(missing), missing[0], dict(shares) or "none")
        return entries
    return provide


# ============================================================================
# SECTION: Sharing the folders from inside the app
# ============================================================================


def _is_system_drive(drive):
    """True for the Windows drive, which is never shared whole."""
    return drive.strip("\\").lower() == os.environ.get("SystemDrive", "C:").strip("\\").lower()


def local_share_drives(drive_types=None):
    """The root of every local fixed drive except the Windows drive ("D:\\", "E:\\", ...), the drives a blanket Yes shares; none off Windows. drive_types is replaceable for tests: {"D:\\": 3, ...} with Windows' drive type numbers (3 is a fixed drive)."""
    if drive_types is None:
        if sys.platform != "win32":
            return []
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        drive_types = {}
        for i in range(26):
            if mask & (1 << i):
                root = "%s:\\" % chr(65 + i)
                drive_types[root] = ctypes.windll.kernel32.GetDriveTypeW(root)
    return [root for root, kind in sorted(drive_types.items()) if kind == 3 and not _is_system_drive(root[:2])]


def plan_share_roots(paths, max_roots=20):
    """The folders to share so every path is inside one: each local drive other than the Windows drive is shared whole (one permission prompt covers it for good); on the Windows drive, and for a network path, the deepest folder holding all of that drive's files, or each file's own folder when that is the drive's top."""
    by_drive = {}
    for path in paths:
        drive, rest = ntpath.splitdrive(ntpath.normpath(str(path)))
        folder = ntpath.dirname(drive + rest)
        by_drive.setdefault(drive.lower(), []).append(folder)
    roots = []
    for drive, folders in sorted(by_drive.items()):
        if len(drive) == 2 and drive[1] == ":" and not _is_system_drive(drive):
            roots.append(drive.upper() + "\\")
            continue
        try:
            common = ntpath.commonpath(folders)
        except ValueError:
            # WARNING: the normal end: the paths are on different drives.
            common = ""
        if common and ntpath.normpath(common).strip("\\").lower() != drive.strip("\\"):
            roots.append(common)
        else:
            roots.extend(sorted(set(folders), key=str.lower))
    unique = []
    seen = set()
    for r in roots:
        if _win(r) not in seen:
            seen.add(_win(r)); unique.append(r)
    return unique[:max_roots]


def unshared_paths(paths, shares):
    """The paths no existing share covers."""
    return [p for p in paths if share_location(p, shares)[0] is None]


def _share_name(folder, taken):
    if len(folder) == 3 and folder[1:] == ":\\":
        base = "Drive " + folder[0].upper()
    else:
        base = "".join(c for c in ntpath.basename(folder.rstrip("\\")) if c.isalnum() or c in " _-") or "RetroTV"
    name, n = base[:40], 2
    while name.lower() in taken:
        name = "%s%d" % (base[:36], n); n += 1
    taken.add(name.lower())
    return name


# WARNING: owner 2026-11-30: the Windows sharing an older version made (the streaming account, its folder shares, its tasks) is taken away once with the remove task that version registered (remove_sharing); these are the names it used.
SHARE_USER = "RetroTV"
STREAM_TASK_REMOVE = "RetroTV Sharing Remove"
UPKEEP_RESULT_NAME = "upkeep_result.txt"
# WARNING: the fallback numbers in this file must match their SERVER_FILES_ names in performance_governor.py; they are used only when that module fails to import.
UPKEEP_WAIT_SECONDS = _gov.SERVER_FILES_UPKEEP_WAIT_SECONDS if _gov is not None else 90
STREAM_SWITCH_TIMEOUT_SECONDS = _gov.SERVER_FILES_STREAM_SWITCH_TIMEOUT_SECONDS if _gov is not None else 15


def _task_xml(name):
    """The saved definition of a Windows task as text, or None when the task does not exist."""
    import subprocess
    try:
        done = subprocess.run(["schtasks", "/query", "/tn", name, "/xml"], capture_output=True, timeout=STREAM_SWITCH_TIMEOUT_SECONDS,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("[SERVER FILES] could not read the Windows task %r: %s", name, exc)
        return None
    if done.returncode != 0:
        log.info("[SERVER FILES] the Windows task %r does not exist (schtasks exit %s)", name, done.returncode)
        return None
    return (done.stdout or b"").replace(b"\x00", b"").decode("utf-8", errors="replace")


def remove_task_installed():
    """True when the remove task an older version registered exists (any version; always False off Windows): starting it takes that version's Windows sharing away with no permission prompt."""
    if sys.platform != "win32":
        return False
    return _task_xml(STREAM_TASK_REMOVE) is not None


def set_streaming_task(name):
    """Starts one registered task by name; True when Windows started it."""
    if sys.platform != "win32":
        return False
    import subprocess
    try:
        done = subprocess.run(["schtasks", "/run", "/tn", name], capture_output=True, timeout=STREAM_SWITCH_TIMEOUT_SECONDS,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("[SERVER FILES] could not start the Windows task %r: %s", name, exc)
        return False
    if done.returncode != 0:
        log.warning("[SERVER FILES] the Windows task %r did not start (schtasks exit %s): %s", name, done.returncode,
                    (done.stderr or b"").replace(b"\x00", b"").decode("utf-8", errors="replace").strip()[:200])
    return done.returncode == 0


def _run_task_and_wait(task, result_path, wait_s=None, run=None, sleep=time.sleep):
    """Starts a registered task and waits for the result file it writes; returns the text it wrote ('ok' or 'error: ...'), or '' when Windows did not start it or it wrote nothing in time."""
    wait_s = UPKEEP_WAIT_SECONDS if wait_s is None else wait_s
    try:
        os.remove(result_path)
    except FileNotFoundError:
        # WARNING: the normal end: there was no earlier result file.
        pass
    except OSError as caught_error:
        _log_swallowed("server_files: removing the earlier upkeep result", caught_error)
    started = (run or (lambda name: set_streaming_task(name)))(task)
    if not started:
        log.warning("[SERVER FILES] Windows did not start the task %r", task)
        return ""
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        try:
            with open(result_path, "r", encoding="utf-8-sig", errors="replace") as fh:
                text = fh.read().strip()
            if text:
                return text
        except OSError:
            # WARNING: the normal end: Windows still holds the result file open (the script finishing, or a virus scanner reading it); it is read again on the next pass.
            pass
        sleep(_wait_s("WAIT_SERVER_FILES_RUN_TASK_AND_WAIT_SLEEP", 0.5))
    log.warning("[SERVER FILES] the task %r wrote no result to %s within %.0f s", task, result_path, wait_s)
    return ""




def remove_sharing(base_dir, run=None, sleep=time.sleep, ready=None):
    """Takes the sharing away (the folder shares for the streaming account, its permissions, the account, the tasks) by starting the remove task; returns (True, why) when it is done or there was nothing to remove, (False, why) when it could not be done."""
    ready = remove_task_installed if ready is None else ready
    if not ready():
        log.warning("[SERVER FILES] sharing was not removed: the remove task is not installed on this computer")
        return False, "the remove task is not installed on this computer"
    result_path = os.path.join(base_dir, "logs", UPKEEP_RESULT_NAME)
    outcome = _run_task_and_wait(STREAM_TASK_REMOVE, result_path, run=run, sleep=sleep)
    if outcome == "ok":
        log.info("[SERVER FILES] the sharing was removed")
        return True, ""
    log.error("[SERVER FILES] removing the sharing failed: %s", outcome or "no result")
    return False, outcome or "Windows did not run the remove task"


def add_served_folders(base_dir, roots, shares=None):
    """Puts each folder of roots on the server's own list (served_folders) under the name a Windows share of it would have had, unless the list already covers it; returns the names added."""
    path = served_folders_path(base_dir)
    with _served_lock:
        held = dict(shares) if shares is not None else None
    if held is None:
        held = served_folders(base_dir)
    taken = {n.lower() for n in held}
    added = {}
    for folder in roots:
        if share_location(ntpath.join(str(folder), "x.mkv"), held)[0] is not None:
            continue
        name = _share_name(str(folder), taken)
        added[name] = str(folder)
        held[name] = str(folder)
    if not added:
        return []
    with _served_lock:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                saved = {str(k): str(v) for k, v in dict(json.load(fh)).items()}
        except FileNotFoundError:
            # WARNING: the normal end: the first folders of a server that never had a Windows share.
            saved = {}
        except (OSError, ValueError, TypeError) as caught_error:
            _log_swallowed("server_files: reading the served folder list before adding to it", caught_error)
            saved = {}
        saved.update(added)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(saved, fh, indent=1, sort_keys=True)
        os.replace(tmp, path)
    log.info("[SERVER FILES] %d folder(s) added to the list this server serves over HTTP: %s", len(added),
             ", ".join("%s (%s)" % (n, f) for n, f in sorted(added.items())))
    return sorted(added)


def grant_sharing(base_dir, paths, shares=None):
    """Makes the folders holding `paths` served over HTTP: each folder no entry of the server's own list covers is added to it (add_served_folders); no Windows share, no account, no task and no permission prompt. Returns (True, names added) or (False, reason)."""
    # WARNING: owner 2026-11-30: "yes" (a new folder goes straight onto the server's own list, with no Windows share and no permission prompt); Users read everything over HTTP (server_http_files.py), so Windows sharing is no longer made.
    shares = served_folders(base_dir) if shares is None else shares
    todo = unshared_paths(paths, shares)
    log.info("[SERVER FILES] served folder check: %d folder path(s) given, %d not on the served list yet", len(list(paths)), len(todo))
    if not todo:
        return True, []
    try:
        names = add_served_folders(base_dir, plan_share_roots(todo), shares)
    except OSError as exc:
        log.error("[SERVER FILES] the served folder list could not be saved: %s", exc)
        return False, "the served folder list could not be saved: %s" % exc
    return True, names


__all__ = ["local_share_drives", "SHARE_USER", "STREAM_TASK_REMOVE", "plan_share_roots", "unshared_paths", "grant_sharing", "remove_task_installed", "remove_sharing", "served_folders", "add_served_folders", "FACT_COLUMNS", "collect_paths", "list_shares", "share_location",
           "read_file_facts", "make_provider"]
