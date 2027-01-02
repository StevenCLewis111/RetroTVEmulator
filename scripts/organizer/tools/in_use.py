"""
in_use.py: a file that is being played, streamed or read while the Organizer works on it waits here instead of being a problem.

A converted copy, a rename, a move or a deletion that Windows refuses because another program has the file open is written down in
logs/organizer_waiting.json in the Organizer's folder. A look every few seconds sees whether anything still has the old file open; once
nothing has it open on two looks in a row, the old file goes, the new one takes its place, and the program, its channels, its schedules
and its HUB are told (retro_tv_link.follow). It carries on after a restart: the tray, the program and the Organizer window each start it
when the list has something in it, and only one of them works on the list at a time.
"""
import json
import os
import shutil
import sys
import threading
import time

import config as C
import job_manager
import logs

log = logs.get(__name__)
_lock = threading.Lock()
_state = {"watching": False}
_told = threading.Event()
# WARNING: the ending a waiting copy has: no scan takes it for a video, so it is never played or put on a channel twice.
WAITING_END = ".waiting"
# WARNING: Windows codes: read and delete access, no sharing with anyone, open a file that exists; 32 and 33 are "being used by another process".
_READ_AND_DELETE, _SHARE_NOTHING, _OPEN_EXISTING, _IN_USE = 0x80010000, 0, 3, (32, 33)


def _wait_s(name, fallback):
    """Seconds of a wait named in performance_governor.py; the number written at the call when that module is not loaded."""
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _list_path():
    return C.path("logs", "organizer_waiting.json")


def _claim_path():
    return C.path("logs", "organizer_waiting.lock")


def waiting():
    """The files waiting: [{"path": the file in use, "copy": the new file or "", "final": where it goes or "" for a deletion, ...}]."""
    try:
        with open(_list_path(), encoding="utf-8") as fh:
            return [e for e in json.load(fh) if isinstance(e, dict) and e.get("path")]
    except FileNotFoundError:
        # WARNING: the normal end: nothing waits.
        return []
    except (OSError, ValueError) as read_error:
        logs.failed("in_use.waiting", read_error)
        return []


def _save(entries):
    path = _list_path()
    if not entries:
        try:
            os.remove(path)
        except FileNotFoundError:
            # WARNING: the normal end: it is gone already.
            return
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(entries, fh)
    os.replace(path + ".tmp", path)


def _same(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def is_waiting(path):
    return any(_same(e["path"], path) for e in waiting())


def refused_as_in_use(error):
    """True when Windows refused because another program has the file open."""
    return getattr(error, "winerror", None) in _IN_USE or (getattr(error, "winerror", None) is None and isinstance(error, PermissionError))


def free(path):
    """True when no program has the file open."""
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(path), _READ_AND_DELETE, _SHARE_NOTHING, None, _OPEN_EXISTING, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        return ctypes.get_last_error() not in _IN_USE
    kernel32.CloseHandle(handle)
    return True


def _claim():
    """One process works on the list at a time: True when this one now does. A claim left by a process that has ended is taken over."""
    path = _claim_path()
    for _try in range(2):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "x", encoding="ascii") as fh:
                fh.write(str(os.getpid()))
            return True
        except FileExistsError:
            try:
                with open(path, encoding="ascii") as fh:
                    held_by = int((fh.read() or "0").strip() or 0)
                import engine
                if held_by == os.getpid() or engine._pid_alive(held_by) and held_by:
                    return False
                os.remove(path)
            except (OSError, ValueError) as claim_error:
                logs.failed("in_use._claim", claim_error)
                return False
    return False


def _unclaim():
    try:
        os.remove(_claim_path())
    except OSError as claim_error:
        logs.failed("in_use._unclaim", claim_error)


def _with_claim(work):
    """Runs work() with the list to itself, after a short wait when another process has it; None when it could not be had."""
    until = time.monotonic() + _wait_s("WAIT_ORGANIZER_IN_USE_CLAIM_S", 10)
    with _lock:
        while not _claim():
            if time.monotonic() >= until:
                return None
            time.sleep(_wait_s("WAIT_ORGANIZER_IN_USE_CLAIM_LOOK_SLEEP", 0.1))
        try:
            return work()
        finally:
            _unclaim()


def wait_for(path, copy="", final="", originals="delete", delete_to="", root=""):
    """The file at path is in use: what is to happen to it is done once nothing has it open. copy: a new file made from it; final: where the copy (or the file itself, when there is no copy) goes, "" to delete it. True once it is written down."""
    entry = {"path": path, "copy": copy, "final": final, "originals": originals, "delete_to": delete_to, "root": root, "looks": 0}

    def _add():
        _save([e for e in waiting() if not _same(e["path"], path)] + [entry])
        return True

    if not _with_claim(_add):
        log.warning("%s is in use and could not be put on the waiting list", path)
        return False
    log.info("%s is in use: it waits until nothing has it open%s", path, ", then the new file takes its place" if copy else "")
    watch()
    return True


def _finish(entry):
    """Does what an entry waits for. Returns [old place, new place] when a file is somewhere else (or is another file) now, [] when there is nothing to tell."""
    from tools import convert as V
    path, copy, final = entry["path"], entry.get("copy") or "", entry.get("final") or ""
    if copy and not os.path.exists(copy):
        log.warning("the new file for %s is gone, so the old one stays: %s", path, copy)
        return []
    if not copy and not os.path.exists(path):
        return []
    root = entry.get("root") or os.path.dirname(path)
    if copy or not final:
        if os.path.exists(path):
            if entry.get("originals") == "move" and entry.get("delete_to"):
                V.to_bin(path, entry["delete_to"], root)
            elif entry.get("originals") == "bin":
                from tools import tidy
                tidy.recycle(path, root)
            else:
                os.remove(path)
        if not copy:
            return []
        source = copy
    else:
        source = path
    if not _same(source, final):
        os.makedirs(os.path.dirname(final), exist_ok=True)
        if os.path.exists(final):
            from tools import organize as O
            final = O.unique(final)
        shutil.move(source, final)
    return [path, final]


def look():
    """One look at the list: every file nothing has had open for two looks in a row is dealt with. Returns how many were."""
    went = []

    def _look():
        left, done = [], 0
        for entry in waiting():
            try:
                if os.path.exists(entry["path"]) and not free(entry["path"]):
                    left.append(dict(entry, looks=0))
                elif int(entry.get("looks") or 0) < 1:
                    # WARNING: a program that streams a file may close it and open it again a moment later; one free look is not enough.
                    left.append(dict(entry, looks=1))
                else:
                    told = _finish(entry)
                    done += 1
                    if told:
                        went.append(told)
                    log.info("nothing has %s open any more: %s", entry["path"], "the new file is in its place: %s" % told[1] if told else "it is gone")
            except Exception as busy:
                # WARNING: one file that can't be dealt with never holds up the others, and stays on the list.
                left.append(dict(entry, looks=0))
                log.info("%s still waits: %s", entry["path"], busy)
        _save(left)
        return done

    done = _with_claim(_look)
    if went:
        from tools import retro_tv_link
        said = retro_tv_link.follow(went)
        log.info("%d file(s) that were in use changed over%s", len(went), said and (":" + said))
    return done or 0


def _watch():
    try:
        while waiting():
            try:
                look()
            except Exception as look_error:
                logs.failed("in_use._watch", look_error)
            _told.wait(_wait_s("WAIT_ORGANIZER_IN_USE_LOOK_S", 5))
            _told.clear()
    finally:
        _state["watching"] = False
        # WARNING: a file put on the list between the last look and here would wait for the next start.
        watch()


def watch():
    """Starts the looks in the background when something waits and this process is not looking yet."""
    with _lock:
        if _state["watching"] or not waiting():
            return
        _state["watching"] = True
    job_manager.thread("OrganizerInUse", _watch, lane="organizer", loop=True).start()
