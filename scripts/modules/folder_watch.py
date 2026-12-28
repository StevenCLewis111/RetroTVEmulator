"""Windows tells the program when files in a folder change (ReadDirectoryChangesW), so a loop that looked at a file or a folder on a timer waits to be told instead. One background job per watched folder; each change is handed to the folder's callbacks with the changed file's full path (None when Windows reported more changes than it could list, so everything in the folder may have changed)."""
# WARNING: owner 2026-12-27 ("if this is beneficial and will still work as it does now, just getting told by windows instead of checking, then do it"): the files another program writes (the Organizer's moves inbox, its pending run, the service's stop and raise files) are told by Windows; the timed look each had is kept as a slow backstop.
import ctypes
import logging
import os
import sys
import threading

log = logging.getLogger(__name__)

# WARNING: Windows codes: FILE_LIST_DIRECTORY, FILE_SHARE_READ | WRITE | DELETE, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, the change filter (file name, folder name, size, last write), DRIVE_FIXED.
_FILE_LIST_DIRECTORY = 0x0001
_SHARE_ALL = 0x00000007
_OPEN_EXISTING = 3
_BACKUP_SEMANTICS = 0x02000000
_CHANGES = 0x00000001 | 0x00000002 | 0x00000008 | 0x00000010
_DRIVE_FIXED = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value

_lock = threading.Lock()
_watched = {}


def _norm(path):
    return os.path.normcase(os.path.normpath(str(path)))


def on_fixed_drive(folder):
    """True when the folder is on one of this computer's own fixed drives (Windows' change notices are certain there; a network share or a removable drive keeps its timed look)."""
    if sys.platform != "win32":
        return False
    try:
        root = os.path.splitdrive(os.path.abspath(str(folder)))[0] + "\\"
        if root.startswith("\\\\"):
            return False
        return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) == _DRIVE_FIXED
    except Exception as exc:
        log.warning("[FOLDER WATCH] the drive type of %s could not be read: %s", folder, exc)
        return False


def watch(folder, callback, subtree=False):
    """Asks Windows to tell `callback(path)` of every change in `folder` (and its subfolders with subtree); True when Windows is watching it (a fixed drive on Windows), False when the caller must keep looking on its own timer. A folder watched once is shared by every callback given for it."""
    if not os.path.isdir(str(folder)) or not on_fixed_drive(folder):
        return False
    key = (_norm(folder), bool(subtree))
    with _lock:
        held = _watched.get(key)
        if held is not None:
            held["callbacks"].append(callback)
            return held["ok"]
        held = _watched[key] = {"callbacks": [callback], "ok": True, "folder": str(folder)}
    try:
        import job_manager
        job_manager.thread("FolderWatch", _watch_loop, args=(key, held, bool(subtree)), lane="drive", loop=True).start()
    except Exception as exc:
        log.warning("[FOLDER WATCH] %s could not be watched, it is looked at on its timer: %s", folder, exc)
        held["ok"] = False
    return held["ok"]


def _tell(held, path):
    for callback in list(held["callbacks"]):
        try:
            callback(path)
        except Exception as exc:
            log.warning("[FOLDER WATCH] a change in %s could not be handed on: %s", held["folder"], exc)


def _watch_loop(key, held, subtree):
    """FolderWatch job: waits on Windows for changes in one folder and hands each changed file's path to the callbacks."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
    kernel32.ReadDirectoryChangesW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong,
                                               ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    folder = held["folder"]
    handle = kernel32.CreateFileW(folder, _FILE_LIST_DIRECTORY, _SHARE_ALL, None, _OPEN_EXISTING, _BACKUP_SEMANTICS, None)
    if not handle or handle == _INVALID_HANDLE:
        held["ok"] = False
        log.warning("[FOLDER WATCH] %s could not be opened for change notices (error %d); it is looked at on its timer", folder, ctypes.get_last_error())
        _tell(held, None)
        return
    log.info("[FOLDER WATCH] Windows tells the program of changes in %s%s", folder, " and its subfolders" if subtree else "")
    buffer = ctypes.create_string_buffer(64 * 1024)
    got = ctypes.c_ulong(0)
    try:
        while True:
            if not kernel32.ReadDirectoryChangesW(handle, buffer, len(buffer), subtree, _CHANGES, ctypes.byref(got), None, None):
                held["ok"] = False
                log.warning("[FOLDER WATCH] Windows stopped telling the program of changes in %s (error %d); it is looked at on its timer", folder, ctypes.get_last_error())
                _tell(held, None)
                return
            if got.value == 0:
                # WARNING: more changes than the notice could list: everything in the folder may have changed.
                _tell(held, None)
                continue
            offset = 0
            seen = set()
            while True:
                next_offset, _action, name_bytes = (int.from_bytes(buffer.raw[offset + i:offset + i + 4], "little") for i in (0, 4, 8))
                name = buffer.raw[offset + 12:offset + 12 + name_bytes].decode("utf-16-le", "replace")
                path = os.path.join(folder, name)
                if path not in seen:
                    seen.add(path)
                    _tell(held, path)
                if not next_offset:
                    break
                offset += next_offset
    finally:
        kernel32.CloseHandle(handle)


def watching(folder, subtree=False):
    """True while Windows is telling the program of changes in the folder."""
    with _lock:
        held = _watched.get((_norm(folder), bool(subtree)))
    return bool(held and held["ok"])
