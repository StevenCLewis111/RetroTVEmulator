"""engine.py: the Media Organizer's work inside the program and the tray service: its settings, its job list, and carrying on an
Organize run a shut-down cut off. No window: the program draws the Organizer as one of its menus (organizer_menu.py).

Owner 2026-12-14: "i would like the organizer finally properly merged into our project with no leftovers or sign it use to be its
own app"; ORGANIZER_MERGE_PLAN.md step 1.
"""
import logging
import os
import sys
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager

log = logging.getLogger("retro_tv.organizer")

HERE = os.path.dirname(os.path.abspath(__file__))
_state = {"started": False, "home": "", "lock": threading.Lock()}


def home_for(base_dir):
    """The folder of the Organizer's settings, drafts and job list: assets/data/organizer of the program's main folder."""
    import media
    return os.path.join(media.main_dir_for_base(base_dir), media.SCAN_DATA_FOLDER_NAME, "organizer")


def _remove_old_restart_list(path):
    """Deletes the old AI chat's restart list of conversions when it is still there; nothing has read it since 522ss."""
    # WARNING: owner 2026-12-24 ("yes, clear things no longer needed, if its there and should not be, lets remove it"): logs/pending_jobs.json in the Organizer's folder was written for a restart that nothing read.
    try:
        os.remove(path)
    except FileNotFoundError:
        # WARNING: the normal end: the file was never made here or was already deleted.
        return
    except OSError as remove_error:
        log.warning("[ORGANIZER] the old restart list %s could not be deleted: %s", path, remove_error)
        return
    log.info("[ORGANIZER] deleted the old restart list %s (left from the old AI chat; nothing reads it)", path)


def start(base_dir, watch_link=False):
    """Makes the Organizer's work ready in this process (the program or the tray service) once: its code on the path, its settings
    folder and the program's ffmpeg named, its settings loaded, its log lines in this process's own log, its watch on the PC's load
    (speed) running; with watch_link (the tray service) the follow-up of moves made while the program was closed (retro_tv_link).
    Returns the settings folder, or "" when it could not start (one error line says why)."""
    with _state["lock"]:
        if _state["started"]:
            return _state["home"]
        try:
            home = home_for(base_dir)
            os.makedirs(home, exist_ok=True)
            # WARNING: config.py reads where its settings live when it is first imported; these are set before that import.
            os.environ["RTVE_ORGANIZER_HOME"] = home
            os.environ["RTVE_PROJECT"] = str(base_dir)
            try:
                import media
                ffmpeg = media._resolve_ffmpeg_path()
                if ffmpeg:
                    os.environ["RTVE_FFMPEG"] = ffmpeg
            except Exception as ffmpeg_error:
                log.warning("[ORGANIZER] the program's ffmpeg could not be named for the Organizer's conversions: %s", ffmpeg_error)
            for sub in ("", "core"):
                p = os.path.join(HERE, sub)
                if p not in sys.path:
                    sys.path.insert(0, p)
            import config as C
            C.load()
            _remove_old_restart_list(C.path("logs", "pending_jobs.json"))
            if os.path.normcase(os.path.normpath(C.get("retro_tv.project") or "")) != os.path.normcase(os.path.normpath(str(base_dir))):
                C.set("retro_tv.project", str(base_dir))
                C.set("retro_tv.ignore", False)
            import speed
            speed.start()
            if watch_link:
                from tools import retro_tv_link
                retro_tv_link.start(lambda text: log.info("[ORGANIZER] %s", text))
            _state.update(started=True, home=home)
            from tools import in_use
            in_use.watch()
            log.info("[ORGANIZER] ready in this process; its settings are in %s", home)
            return home
        except Exception as exc:
            log.error("[ORGANIZER] could not start in this process: %s", exc, exc_info=True)
            return ""


RUN_LOCK_NAME = "organize_run.lock"
PENDING_NAME = "organize_pending.json"


def has_unfinished(base_dir):
    """True when an Organize run was cut off part way (its list, logs/organize_pending.json in the Organizer's folder, is still there); read without starting the engine."""
    try:
        return os.path.isfile(os.path.join(home_for(base_dir), "logs", PENDING_NAME))
    except Exception as exc:
        log.warning("[ORGANIZER] whether a run was cut off could not be read: %s", exc)
        return False


def has_waiting(base_dir):
    """True when files wait until nothing has them open (in_use.py's list is there); read without starting the engine."""
    try:
        return os.path.isfile(os.path.join(home_for(base_dir), "logs", "organizer_waiting.json"))
    except Exception as exc:
        log.warning("[ORGANIZER] whether files in use wait could not be read: %s", exc)
        return False


def watch_waiting(base_dir):
    """Looks after the files that wait until nothing has them open, in this process."""
    if start(base_dir):
        from tools import in_use
        in_use.watch()


def _run_lock_path():
    """organize_run.lock in the Organizer's own folder (the one its settings are in)."""
    import config as C
    os.makedirs(C.path(), exist_ok=True)
    return C.path(RUN_LOCK_NAME)


def run_held_elsewhere():
    """The process number of another living process (the tray service or the program) that holds the Organize run, or 0."""
    try:
        with open(_run_lock_path(), encoding="utf-8") as f:
            held_by = int((f.read() or "0").strip() or 0)
    except (OSError, ValueError):
        held_by = 0
    return held_by if held_by and held_by != os.getpid() and _pid_alive(held_by) else 0


def claim_run():
    """Only one process (the program or the tray service) carries out an Organize run at a time: True when this one now holds
    the run (its process number written in assets/data/organizer/organize_run.lock), False when a living one holds it."""
    path = _run_lock_path()
    held_by = run_held_elsewhere()
    if held_by:
        log.info("[ORGANIZER] process %d is carrying out the Organize run; this one leaves it to that one", held_by)
        return False
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        return True
    except OSError as exc:
        log.error("[ORGANIZER] the Organize run's lock %s could not be written: %s", path, exc)
        return False


def release_run():
    """The run this process held has ended: its lock goes."""
    path = _run_lock_path()
    try:
        with open(path, encoding="utf-8") as f:
            held_by = int((f.read() or "0").strip() or 0)
        if held_by == os.getpid():
            os.remove(path)
    except (OSError, ValueError) as exc:
        log.info("[ORGANIZER] the Organize run's lock was already gone: %s", exc)


def _stop_look_s():
    try:
        import performance_governor as _gov
        return float(_gov.ORGANIZER_CARRY_ON_STOP_LOOK_S)
    except Exception as _failed:
        log.debug("[ORGANIZER] performance_governor could not be read: %s", _failed)
        # WARNING: the fallback number below must match ORGANIZER_CARRY_ON_STOP_LOOK_S in performance_governor.py.
        return 1.0


def carry_on_unfinished(base_dir):
    """An Organize run that a shut-down or the tray's close cut off carries on by itself (owner 2026-12-11: "it auto picks back up
    its tasks when it comes back up"); returns the job, or None when there is nothing to carry on. Never raises."""
    if not start(base_dir):
        return None
    try:
        import jobs
        from tools import tidy
        if tidy.stop_asked():
            return None
        p, total = tidy.load_pending(check=False)
        if not p or not p.get("items"):
            if p is not None:
                tidy.clear_pending()
            return None
        if any(i.get("convert") for i in p["items"]):
            p = tidy.skip_finished(p)
            if not p["items"]:
                tidy.clear_pending()
                return None
        if not claim_run():
            return None
        left = len(p["items"])
        conv = sum(1 for i in p["items"] if i.get("convert"))
        log.info("[ORGANIZER] an unfinished Organize run carries on by itself: %d of %d items left, %d conversions, in %s", left, total, conv, p.get("root"))
        # WARNING: owner 2026-12-19 (the load bar showed 0% after an update): the items done before the cut count toward the run's progress.
        p["carried_done"] = max(0, int(total or 0) - left)
        tidy.save_pending(p)
        return jobs.submit("Organize %s" % (os.path.basename(p.get("root") or "") or p.get("root")), lambda job: _run_and_release(p, job), kind="tidy", now=not conv)
    except Exception as exc:
        log.error("[ORGANIZER] the unfinished Organize run could not carry on: %s", exc, exc_info=True)
        return None


def _run_and_release(plan, job):
    """tidy.run for a carried-on run; the run's lock goes when it ends, however it ends."""
    from tools import tidy
    job.carried_done = int(plan.get("carried_done") or 0)
    # WARNING: owner 2026-12-20 ("is the organizer stuck in a loop, every time the load bar finishes it starts again"): a carried-on run that came to its end left its list of things to do behind (only the Organize page took it away), so the tray found it "unfinished" again a minute later and ran the same list once more, for hours; a run that ends, done or with problems, takes its list away, and only a run stopped part way (the program or the tray closing) leaves it to carry on.
    ended = False
    # WARNING: owner 2026-12-20 ("i used refresh and the load bar did not go away but everything else did"): REFRESH in the Organizer takes the run's list away, but a run the tray carried on is in the tray's own program; the run looks for its list each second and stops when it is gone.
    watching = threading.Event()

    def watch_list():
        import jobs
        while not watching.wait(_stop_look_s()):
            if not os.path.exists(tidy.pending_path()) or tidy.stop_asked():
                log.info("[ORGANIZER] the carried-on Organize run stops: %s", "STOP SCANS was pressed" if tidy.stop_asked() else "its list was taken away (REFRESH)")
                jobs.cancel(job.id)
                return
    if getattr(job, "id", None) is not None:
        job_manager.thread("OrganizerCarryOnStopWatch", watch_list, lane="organizer", loop=True).start()
    try:
        result = tidy.run(plan, job)
        ended = not getattr(job, "cancelled", False)
        return result
    except Exception:
        ended = True
        raise
    finally:
        watching.set()
        if ended:
            tidy.clear_pending()
            log.info("[ORGANIZER] the carried-on Organize run ended; its list is taken away so it does not start again: %s", str(getattr(job, "message", "") or "")[:300])
        release_run()


def wait_until_idle():
    """Waits until the Organizer's jobs in this process are all done (jobs.wait_until_idle: woken by each job's end)."""
    if not _state["started"]:
        return
    try:
        import jobs
        jobs.wait_until_idle()
    except Exception as exc:
        log.warning("[ORGANIZER] waiting for its jobs to end could not be done: %s", exc)


def busy():
    """True while an Organizer job (a scrape, an Organize run, a conversion) is waiting or running in this process."""
    if not _state["started"]:
        return False
    try:
        import jobs
        return jobs.busy()
    except Exception as exc:
        log.warning("[ORGANIZER] whether its jobs are busy could not be read: %s", exc)
        return False


# ============================================================================
# SECTION: Whether a process is running (Windows and other systems)
# ============================================================================


def _pid_alive(pid):
    """True while process `pid` runs."""
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        # WARNING: Windows codes and flags: SYNCHRONIZE | QUERY_LIMITED_INFORMATION; access denied (5) means it exists; WAIT_TIMEOUT (0x102) means it still runs.
        handle = kernel32.OpenProcess(0x00100000 | 0x1000, 0, int(pid))
        if not handle:
            return kernel32.GetLastError() == 5
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        # WARNING: the normal end: it runs as another user.
        return True
    except OSError:
        # WARNING: the normal end: it has ended.
        return False
