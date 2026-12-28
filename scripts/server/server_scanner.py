"""Background file scan for the server service: while the program is closed, the scheduled files of every server still get their length, picture size and picture box read into the media library, so a User never meets a server with no scan data.

Owns: finding scheduled files with no facts yet and reading them one at a time at low priority.
Does not own: the library (media_library.py), what is scheduled (the slot files) or sending the facts (server_sync.py).

WARNING: owner 2026-11-10: a server set up with media and then closed before the scans finished must keep scanning in the background. The scan goes quickly while the program is closed (the running marker in logs/temp) and slowly while it is open; it picks files with scan_pipeline.py, the same order the program scans in.
"""
from __future__ import annotations

import sys
import json
import logging
import contextlib
import ntpath
import os
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import time

import drive_profile
import file_profile
import server_clock
import server_files
import station_clock

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: Settings
# ============================================================================
AUDIO_SUFFIXES = (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".wma", ".aac")

try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    logging.getLogger(__name__).warning("[FAILURE] server_scanner: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)

# WARNING: owner 2026-11-26: every memo that grows with the library or with time is made by the cache manager, so none can grow without a limit.
import cache_manager


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


# WARNING: the fallback values below must match the same names in performance_governor.py; they are used only when that module fails to import.
SERVER_SCAN_LOOK_S = _gov.SERVER_SCAN_LOOK_S if _gov is not None else 20.0
SERVER_SCAN_PAUSE_S = _gov.SERVER_SCAN_PAUSE_S if _gov is not None else 0.5
SERVER_SCAN_OPEN_PAUSE_S = _gov.SERVER_SCAN_OPEN_PAUSE_S if _gov is not None else 1.0
SERVER_SCAN_REORDER_S = _gov.SERVER_SCAN_REORDER_S if _gov is not None else 60.0
SERVER_SCAN_BUSY_CPU_PERCENT = _gov.SERVER_SCAN_BUSY_CPU_PERCENT if _gov is not None else 70.0
SERVER_SCAN_BUSY_WAIT_S = _gov.SERVER_SCAN_BUSY_WAIT_S if _gov is not None else 10.0
SERVER_SCAN_BUSY_MAX_WAIT_S = _gov.SERVER_SCAN_BUSY_MAX_WAIT_S if _gov is not None else 120.0
SERVER_SCAN_STREAMING_PAUSE_FACTOR = _gov.SERVER_SCAN_STREAMING_PAUSE_FACTOR if _gov is not None else 3.0
SERVER_SCAN_MAX_TRIES = _gov.SERVER_SCAN_MAX_TRIES if _gov is not None else 3
# WARNING: the 3 fallback must match UNPLAYABLE_STRIKE_THRESHOLD in performance_governor.py; it is used only when that module fails to import.
UNPLAYABLE_STRIKE_THRESHOLD = _gov.UNPLAYABLE_STRIKE_THRESHOLD if _gov is not None else 3
# WARNING: the fallback number below must match LENGTH_CHANGE_FORGET_SECONDS in performance_governor.py; it is used only when that module fails to import.
LENGTH_CHANGE_FORGET_SECONDS = _gov.LENGTH_CHANGE_FORGET_SECONDS if _gov is not None else 1.0
WATCHING_FRESH_S = _gov.WATCHING_FRESH_S if _gov is not None else 30.0
PROGRAM_STATE_FRESH_S = _gov.PROGRAM_STATE_FRESH_S if _gov is not None else 45.0
SERVER_KEEP_AWAKE_INTERVAL_SECONDS = _gov.SERVER_KEEP_AWAKE_INTERVAL_SECONDS if _gov is not None else 120.0
SERVER_KEEP_AWAKE_READ_TIMEOUT_SECONDS = _gov.SERVER_KEEP_AWAKE_READ_TIMEOUT_SECONDS if _gov is not None else 10.0


# ============================================================================
# SECTION: Scheduled files and keeping the drives awake
# ============================================================================


def _named_key(path):
    """One spelling of a server file path, so a path a User sent matches the slot file's own."""
    return str(path or "").replace("/", "\\").lower()


def scheduled_paths(slot_paths):
    """Every media file path written in the channels of the given slot files, in a fixed order."""
    found = {}
    for path in dict(slot_paths or {}).values():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                channels = json.load(fh).get("channels", {})
        except (OSError, ValueError) as slot_error:
            _log_swallowed("server_scanner: reading the channels of %s" % os.path.basename(str(path)), slot_error)
            continue
        for item in server_files.collect_paths(channels):
            found[item] = True
    return sorted(found, key=str.lower)


def drive_candidates(paths, per_drive=3):
    """{drive root: up to per_drive scheduled file paths on it}, in the given order, so a read can fall back to another file when one is gone."""
    by_root = {}
    for path in paths:
        drive, _rest = ntpath.splitdrive(str(path))
        root = (drive + "\\") if drive else "/"
        files = by_root.setdefault(root, [])
        if len(files) < per_drive and path not in files:
            files.append(path)
    return by_root


def read_one_piece(path, deep_round=0):
    """Reads 64 KB of the file, at a different place each round for a big file, so the drive spins up and a read cannot be answered from memory; True when it read."""
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if size > 131072:
                handle.seek((deep_round * 7919 * 65536) % (size - 65536))
            return bool(handle.read(65536))
    except OSError as wake_error:
        _log_swallowed("server_scanner: the keep-awake read of %s" % os.path.basename(str(path)), wake_error)
        return False


class DriveKeepAwake:
    """Keeps every drive that holds scheduled media awake while the service runs, program open or closed."""

    # WARNING: owner 2026-11-11: with the program closed nothing else touched the server PC's drives, so a hard drive could spin down and the next stream waited for it; one drive is read at a time, each on its own short-lived thread so a sleeping drive never holds up the rest.
    def __init__(self, slots_fn, logs_temp_dir=None):
        self.slots_fn = slots_fn
        self.logs_temp_dir = logs_temp_dir
        self._stop = threading.Event()
        self._thread = None
        self._round = 0
        self._readers = drive_profile.DriveReaders("KeepAwake")
        self._busy_logged = []

    def start(self):
        self._thread = job_manager.thread("DriveKeepAwake", self._run, lane="server", loop=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def round_once(self):
        """One round: reads one real file on each drive; returns {drive root: True, False, or "busy" when its last read has not come back}."""
        try:
            by_root = drive_candidates(scheduled_paths(self.slots_fn()))
        except Exception as exc:
            log.warning("[SERVER KEEP AWAKE] could not list the scheduled files: %s", exc)
            return {}
        if self.logs_temp_dir:
            # WARNING: owner 2026-11-28 (plan step C1): a drive the program on this PC is keeping awake is left to it, so one drive is never read by both.
            elsewhere = drive_profile.drives_kept_awake_elsewhere(self.logs_temp_dir)
            by_root = {root: files for root, files in by_root.items() if str(root).lower() not in elsewhere}
        self._round += 1
        round_no = self._round

        def _job(files):
            def _read():
                for path in files[round_no % len(files):] + files[:round_no % len(files)]:
                    if read_one_piece(path, round_no):
                        return True
                return False
            return _read

        # WARNING: owner 2026-11-18: one reader thread per drive for the life of the service; a drive whose last read never came back is skipped, so a hung drive cannot pile threads up.
        return self._readers.run_round({root: _job(files) for root, files in by_root.items()}, SERVER_KEEP_AWAKE_READ_TIMEOUT_SECONDS)

    def _run(self):
        while not self._stop.is_set():
            results = self.round_once()
            slow = [root for root, ok in results.items() if ok is False]
            busy = [root for root, ok in results.items() if ok == "busy"]
            if slow:
                log.warning("[SERVER KEEP AWAKE] no read finished on %s; the drive may be asleep, missing or slow", ", ".join(sorted(slow)))
            if busy and busy != self._busy_logged:
                log.warning("[SERVER KEEP AWAKE] %s still busy from the last read; skipped this round", ", ".join(busy))
            self._busy_logged = busy
            self._stop.wait(SERVER_KEEP_AWAKE_INTERVAL_SECONDS)


# ============================================================================
# SECTION: Loudness
# ============================================================================


def measure_loudness(probe, path):
    """Measures a file's loudness gain the way the program does and stores it in the library with the settings it was measured under; True when a gain was stored."""
    # WARNING: owner 2026-11-14: the measured gain is finished by loudness_pipeline (the show's smoothing, then the series' learned offset), the same code the program uses, and a gain stored by the owner is never replaced.
    import loudness_pipeline
    import media
    info = {}
    gain = media.get_media_loudness_gain(path, treat_fallback_as_unknown=True, shortfall_out=info,
                                         raise_on_no_audio=False, raise_on_unplayable=False, raise_on_timeout=False)
    if not gain:
        return False
    norm = os.path.normpath(path)
    gain = loudness_pipeline.finish_measured_gain(norm, float(gain), info)
    music = path.lower().endswith(AUDIO_SUFFIXES)
    held = (probe.get_cached(path) or {}).get("gain_scan_version")
    stored = bool(probe.store_gain(path, float(gain),
                                   target_lufs=media.MUSIC_TARGET_LUFS if music else media.TARGET_LUFS,
                                   scan_version=media.LOUDNESS_GAIN_SCAN_VERSION,
                                   convergence_db=media.LOUDNESS_CONVERGENCE_DB,
                                   checked=bool(info.get("double_checked")),
                                   windows=info.get("windows")))
    offset = loudness_pipeline.take_learned_offset_applied(norm)
    if stored and held != media.OWNER_GAIN_SCAN_VERSION:
        probe.store_file_fields(path, learn_applied_db=float(offset) if offset else None)
    return stored


# ============================================================================
# SECTION: The program's scan order, for the service
# ============================================================================


def _intro_seed(ch_info):
    seed = (ch_info.get("playback_log") or {}).get("intro_seed")
    return seed if isinstance(seed, int) and not isinstance(seed, bool) else 0


def read_slots(slot_paths):
    """[(slot id, channels, settings)] for every readable slot file, in slot order."""
    out = []
    for slot_id, path in dict(slot_paths or {}).items():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            channels = data.get("channels", {})
            config = data.get("config", {})
        except (OSError, ValueError) as slot_error:
            _log_swallowed("server_scanner: reading the profile %s" % os.path.basename(str(path)), slot_error)
            continue
        if isinstance(channels, dict):
            out.append((str(slot_id), channels, config if isinstance(config, dict) else {}))
    return out


def server_files_paths(entry):
    """The file path(s) one schedule entry names, the way the program reads an entry."""
    import scan_pipeline
    return scan_pipeline.paths_from_entry(entry)


def read_anchors(base_dir):
    """{channel: anchor} the program saved for what each channel was airing, or {} when it has not run."""
    try:
        # WARNING: owner 2026-11-26: the saved station positions live in assets/data; the program moves the old logs copy there, and until it has, the old copy is read.
        import media as _data_media
        _runtime = os.path.join(_data_media.main_dir_for_base(base_dir), _data_media.SCAN_DATA_FOLDER_NAME, "playback_runtime.json")
        if not os.path.isfile(_runtime):
            _runtime = os.path.join(base_dir, "logs", "playback_runtime.json")
        with open(_runtime, "r", encoding="utf-8") as fh:
            anchors = json.load(fh).get("anchors", {})
        return anchors if isinstance(anchors, dict) else {}
    except FileNotFoundError:
        # WARNING: the normal end: the program has not saved what each channel airs yet.
        return {}
    except (OSError, ValueError) as anchors_error:
        _log_swallowed("server_scanner: reading what the program last saved each channel as airing", anchors_error)
        return {}


LOCAL_WATCHING_FILE = "watching_local.json"
PROGRAM_STATE_FILE = "program_scan_state.json"


def read_program_scan_state(base_dir, now=None):
    """{"mode": "regular" or "profile", "caught_up": bool} the program last reported, or None when there is no report or it is older than PROGRAM_STATE_FRESH_S (a closed or stuck program never holds the tray back or lets it run ahead on an old word)."""
    try:
        with open(os.path.join(base_dir, "logs", "temp", PROGRAM_STATE_FILE), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        mode, caught_up, at = str(data.get("mode") or ""), bool(data.get("caught_up")), float(data.get("at") or 0.0)
    except FileNotFoundError:
        # WARNING: the normal end: the program is closed (or has not written its state yet), so there is no state to read.
        return None
    except (OSError, ValueError, TypeError, AttributeError) as state_error:
        _log_swallowed("server_scanner: reading the open program's scan state", state_error)
        return None
    if mode not in ("regular", "profile") or (time.time() if now is None else now) - at > PROGRAM_STATE_FRESH_S:
        return None
    # WARNING: owner 2026-11-24: the caption scan never hurts the program's playback; the program reports its throttle level, its performance mode and whether it is captioning live, and the scan reads them.
    try:
        level = int(data.get("level") or 0)
    except (TypeError, ValueError) as _caught:
        _log_swallowed("read_program_scan_state: level = int(data.get('level') or 0)", _caught)
        level = 0
    return {"mode": mode, "caught_up": caught_up, "level": level, "perf_mode": str(data.get("perf_mode") or ""),
            "live_captions": bool(data.get("live_captions"))}


ORGANIZER_STATE_FILE = "organizer_state.json"
WATCHING_STATE_FILE = "watching_now.json"


def write_watching_state(base_dir, watching):
    """The server service's word to the Media Organizer (logs/temp/watching_now.json): whether a User, or the program on this PC, is watching a channel now; written every few seconds."""
    # WARNING: owner 2026-12-11 ("is it the converter slowing down the server, bc it needs to prioritize playback and streaming"): his send_logs showed the server's drive reading 8 MB in 0.6 to 0.8 s while converting (0.02 s when quiet) and the Users' channel changes taking 3 to 10 s; while someone watches, the Organizer converts one film at a time at the lowest priority.
    path = os.path.join(base_dir, "logs", "temp", WATCHING_STATE_FILE)
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"watching": bool(watching), "at": time.time()}, fh)
        # WARNING: owner 2026-12-25 (send_logs95: Access is denied while the program read the file at that moment): the replace waits out a reader (replace_when_free).
        (_gov.replace_when_free if _gov is not None else os.replace)(tmp, path)
    except OSError as state_error:
        _log_swallowed("server_scanner: writing whether someone is watching", state_error)
        return False
    return True


def read_watching_state(base_dir, now=None):
    """True when the service last said someone is watching and said it within PROGRAM_STATE_FRESH_S; False otherwise (no service, an old word, or no one watching)."""
    try:
        with open(os.path.join(base_dir, "logs", "temp", WATCHING_STATE_FILE), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        watching, at = bool(data.get("watching")), float(data.get("at") or 0.0)
    except FileNotFoundError:
        # WARNING: the normal end: the server service is not running.
        return False
    except (OSError, ValueError, TypeError, AttributeError) as state_error:
        _log_swallowed("server_scanner: reading whether someone is watching", state_error)
        return False
    return watching and (time.time() if now is None else now) - at <= PROGRAM_STATE_FRESH_S


def write_organizer_state(base_dir, working, progress=None, message=None, now_files=None):
    """The Media Organizer's word to the program (logs/temp/organizer_state.json): whether it is converting, renaming or looking things up now; written every few seconds while its work runs."""
    # WARNING: owner 2026-12-09: "that will tell our retro tv emulator loudness, picturebox, duration, etc scans slow down to allow it to do so but say enough to keep up with whats going to play next".
    path = os.path.join(base_dir, "logs", "temp", ORGANIZER_STATE_FILE)
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"working": bool(working), "progress": None if progress is None else max(0.0, min(1.0, float(progress))), "at": time.time(), "pid": os.getpid(),
                       "message": str(message or "")[:400],
                       # WARNING: owner 2026-12-26 ("its not opening the folder location of the file that is loading ... so we dont gotta hunt down the file"): the files the run works on now, so an Organizer window that does not carry the run can open their folders too.
                       "now": [str(f) for f in (now_files or ())][:8]}, fh)
        # WARNING: owner 2026-12-25 (send_logs95: Access is denied while the program read the file at that moment): the replace waits out a reader (replace_when_free).
        (_gov.replace_when_free if _gov is not None else os.replace)(tmp, path)
    except OSError as state_error:
        _log_swallowed("server_scanner: writing the Media Organizer's state", state_error)
        return False
    return True


def read_organizer_state(base_dir, now=None):
    """{"working": bool, "progress": its work done from 0 to 1, or None} the Media Organizer last wrote, or None when its window is closed (no report, or one older than PROGRAM_STATE_FRESH_S)."""
    try:
        with open(os.path.join(base_dir, "logs", "temp", ORGANIZER_STATE_FILE), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        working, at = bool(data.get("working")), float(data.get("at") or 0.0)
        progress = data.get("progress")
        progress = None if progress is None else max(0.0, min(1.0, float(progress)))
    except FileNotFoundError:
        # WARNING: the normal end: the Media Organizer is not open.
        return None
    except (OSError, ValueError, TypeError, AttributeError) as state_error:
        _log_swallowed("server_scanner: reading the Media Organizer's state", state_error)
        return None
    if (time.time() if now is None else now) - at > PROGRAM_STATE_FRESH_S:
        return None
    # WARNING: owner 2026-12-20 ("its still froze there ... and now its gone. so it fixed itself but fix why it had to fix itself"): a program that was quit while it worked could not write that it stopped, so its last "working" stood until it went stale; the word of a program that is no longer running counts for nothing at once.
    if working and not _program_running(data.get("pid")):
        return None
    out = {"working": working, "progress": progress if working else None, "pid": data.get("pid")}
    if working and data.get("message"):
        out["message"] = str(data.get("message"))
    if working and isinstance(data.get("now"), list) and any(data["now"]):
        out["now"] = [str(f) for f in data["now"] if f]
    return out


def _program_running(pid):
    """True while the program `pid` runs (True when it cannot be told)."""
    if pid in (None, ""):
        return True
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception as pid_error:
        _log_swallowed("server_scanner: is the Media Organizer's program still running", pid_error)
        return True


def organizer_fraction(base_dir, now=None):
    """How much of the Media Organizer's work in hand is done (0 to 1) while it works, None when it is not working or not running; the tray's Media Organizer label lights that far."""
    # WARNING: owner 2026-12-11 ("make the text in the tray for media organizer function like the closed catpions text in systems tab. where it acts like a load bar for captions scans. i want media organizer to be a load bar for what was closed to work in the background in the media organizer")
    state = read_organizer_state(base_dir, now)
    if not state or not state.get("working"):
        return None
    return state.get("progress") or 0.0


SERVICE_STATE_FILE = "server_scan_state.json"


def scan_fraction(progress):
    """How much of the file scan is done over every profile (0 to 1) from the last whole pass, for the tray's load bar; None before the first whole pass or when there are no files."""
    done = total = 0
    for channels in (progress or {}).values():
        for counts in (channels or {}).values():
            try:
                done += int(counts[0])
                total += int(counts[1])
            except (TypeError, ValueError, IndexError) as exc:
                log.warning("[SERVER SCAN] a channel's scan count could not be read for the tray's load bar: %s", exc)
    if total <= 0:
        return None
    return min(1.0, done / float(total))


def _timeline_note(kind, text, key=None):
    """One line in this process's timeline (timeline.py); nothing when it is not there."""
    try:
        import timeline
        timeline.note(kind, text, key=key)
    except Exception as timeline_error:
        _log_swallowed("server_scanner: writing the timeline", timeline_error)


class ScanTurns:
    """The turns the background scans take on this PC: the file scan (one file) and the caption scan (one piece) never work at the same moment, and when both wait the one that did not have the last turn goes next. letter is the S, R or C of the scan holding the turn, or of the last one to hold it."""
    # WARNING: owner 2026-12-24: "it should be sharing its resources and both running. thats why they both have a load bar. captions takes turns with regular mode video scans and music scans, server scans, and background captions scans."

    def __init__(self):
        self._cond = threading.Condition()
        self._holder = None
        self._last = None
        self._waiting = {}
        self.letter = None

    @contextlib.contextmanager
    def turn(self, who, letter, stop=None):
        """Holds the turn for one unit of work by who ("files" or "captions"), shown as letter; waits while the other holds it, or while the other waits and who had the last turn. A set stop event lets the work go on without waiting."""
        held = False
        with self._cond:
            self._waiting[who] = self._waiting.get(who, 0) + 1
            try:
                while not (stop is not None and stop.is_set()):
                    others_wait = any(n for w, n in self._waiting.items() if w != who)
                    if self._holder is None and not (self._last == who and others_wait):
                        break
                    self._cond.wait(_wait_s("WAIT_SERVER_SCANNER_TURN_WAIT", 0.5))
                if self._holder is None:
                    if self._last != who:
                        _timeline_note("turn", "the %s scan (%s) takes the turn%s" % (who, letter, " from the %s scan" % self._last if self._last else ""), key=("turn", who))
                    self._holder, self.letter, held = who, letter, True
            finally:
                self._waiting[who] -= 1
        try:
            yield
        finally:
            if held:
                with self._cond:
                    self._holder, self._last = None, who
                    self._cond.notify_all()


def scans_bar(progress, caption_fraction_fn=None, turn_letter=None):
    """(letter, how much is done 0 to 1) of the scan the tray's line shows, or None when every scan is done: the scan holding the turn (turn_letter, ScanTurns), else the first not done of S the server profiles' file scan, R the regular channels' file scan and C the captions; caption_fraction_fn(part) gives the captions' share ("all")."""
    # WARNING: owner 2026-12-14 ("they are all different load bars and some take priority over others so put an indicator so we know which bar it is and have each one load there separate from the others"): one bar at a time, each from empty to full.
    # WARNING: owner 2026-12-24 ("captions takes turns with ... server scans"): the scans run side by side, so the line shows the one whose turn it is.
    server = scan_fraction({k: v for k, v in (progress or {}).items() if k != "regular"})
    regular = scan_fraction({k: v for k, v in (progress or {}).items() if k == "regular"})

    def captions(part):
        if caption_fraction_fn is None:
            return None
        return caption_fraction_fn(part)
    # WARNING: owner 2026-12-18 ("C runs a load bar for the entirety of scans that need done for everything that needs captions"): one C bar, the server profiles' and the regular channels' captions together.
    bars = (("S", server), ("R", regular), ("C", captions("all")))
    for letter, fraction in sorted(bars, key=lambda bar: bar[0] != turn_letter):
        if fraction is not None and fraction < 1.0:
            return letter, fraction
    return None


def write_service_scan_state(base_dir, progress=None):
    """Tells the program on this computer how far the file scan is (progress, as FactsScanner.progress), for its load bar."""
    # WARNING: owner 2026-11-26
    path = os.path.join(base_dir, "logs", "temp", SERVICE_STATE_FILE)
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"at": time.time(), "progress": progress or {}}, fh)
        os.replace(tmp, path)
    except OSError as state_error:
        _log_swallowed("server_scanner: writing the service's scan state for the program", state_error)


def read_local_watching(base_dir, fresh_s=None, now=None):
    """(slot id, channel) of the server profile channel the program is showing on this computer right now, or None. The program writes it every few seconds while a profile is viewed, and a report older than WATCHING_FRESH_S counts as nobody watching, so a closed or crashed program never leaves a channel first in line."""
    fresh = float(WATCHING_FRESH_S if fresh_s is None else fresh_s)
    try:
        with open(os.path.join(base_dir, "logs", "temp", LOCAL_WATCHING_FILE), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        slot_id, channel, at = str(data.get("slot_id") or ""), str(data.get("channel") or ""), float(data.get("at") or 0.0)
    except FileNotFoundError:
        # WARNING: the normal end: nobody is watching a server channel in the program on this PC.
        return None
    except (OSError, ValueError, TypeError, AttributeError) as watch_error:
        _log_swallowed("server_scanner: reading what the program on this PC is watching", watch_error)
        return None
    if not slot_id or not channel or (time.time() if now is None else now) - at > fresh:
        return None
    return slot_id, channel.zfill(2)


def _holiday_lead_days():
    try:
        import performance_governor as gov
        return int(gov.HOLIDAY_SCAN_LEAD_DAYS)
    except Exception as lead_error:
        _log_swallowed("server_scanner: reading HOLIDAY_SCAN_LEAD_DAYS from the governor (7 is used)", lead_error)
        return 7


def make_slot_source(channels, pending_fn, watched=(), anchors=None, hub_now=None, config=None):
    """A scan_pipeline.ScanSource for one server profile's saved channels: the program's own lineup code (media.read_block_lineup) builds each channel's airing lineup and scan_pipeline picks the order, so the service scans in the order the program does.

    pending_fn(path) -> True while the file still lacks a scan. `watched` = channels a User is watching (scanned first); `hub_now(channel)` = the path the shared schedule hub says is airing now (the program's own record), `anchors` = what the program last saved each channel as airing; `config` = the profile's settings (holiday switches).
    """
    import broadcast_clock
    import media
    import scan_pipeline

    anchors = anchors or {}
    watched = {str(ch).zfill(2) for ch in watched}
    lineups = {}
    snapshot = {}

    def _exists(path):
        try:
            return bool(media._cached_path_exists(path))
        except Exception as exists_error:
            _log_swallowed("server_scanner: the cached check that a file exists (asked directly instead)", exists_error)
            return os.path.exists(path)

    def _seed(ch_info, block_offset):
        return "%d:%d" % (_intro_seed(ch_info), int(block_offset))

    def _now():
        return broadcast_clock.now().replace(tzinfo=None)

    def _ordered(ch, info):
        if ch in lineups:
            return lineups[ch]
        result = ([], None)
        try:
            if not info.get("is_visualizer", False):
                now = _now()
                name = scan_pipeline.airing_block_name(info, now)
                if name == "Marathon":
                    items = info.get("schedules", {}).get("Marathon", [])
                    ordered = media.build_ordered_tracks(items, "marathon", "%d:marathon" % _intro_seed(info) if items else 0,
                                                         show_order=(info.get("playback_log") or {}).get("marathon_show_order"))
                    result = (ordered, "Marathon") if ordered else ([], None)
                else:
                    result = media.read_block_lineup(ch, info, name, now, _exists, _seed)
        except Exception as exc:
            log.warning("[SERVER SCAN] could not build the lineup of channel %s: %s", ch, exc)
        lineups[ch] = result
        return result

    def _peek(ch, info, name, now):
        try:
            return media.read_block_lineup(ch, info, name, now, _exists, _seed, peek_only=True)
        except Exception as exc:
            log.warning("[SERVER SCAN] could not build the %s lineup of channel %s: %s", name, ch, exc)
            return [], None

    def _now_file(ch):
        ordered = _ordered(ch, (channels or {}).get(ch, {}))[0]
        airing = [p for entry in ordered for p in scan_pipeline.paths_from_entry(entry)]
        known = {os.path.normpath(p) for p in airing}
        if (channels or {}).get(ch, {}).get("is_visualizer", False):
            # WARNING: owner 2026-11-14: a music channel has no lineup of known lengths, so the song the shared hub or the saved position names is the one playing.
            for candidate in ((hub_now(ch) if hub_now else ""), (anchors.get(ch) or {}).get("file", "")):
                if candidate:
                    return candidate
            return ""
        # WARNING: owner 2026-11-14: what airs now is read from the shared schedule hub first (the program's own record in the media library), then from the program's last saved positions, and only then from the lineup's first show.
        for candidate in ((hub_now(ch) if hub_now else ""), (anchors.get(ch) or {}).get("file", "")):
            if candidate and os.path.normpath(candidate) in known:
                return candidate
        return airing[0] if airing else ""

    def _music_pending(ch, info):
        # WARNING: owner 2026-11-14: a music channel's songs still waiting for a scan, in the order they are listed (the same songs the program walks after its lineup).
        found = []
        for entry in (info.get("schedules", {}).get("Music Tracks", []) if info.get("active", True) else []):
            for path in server_files_paths(entry):
                if os.path.isfile(path) and pending_fn(path):
                    found.append(path)
        return found

    def _front_load(items):
        if not watched:
            return items
        mine = [it for it in items if len(it) > 1 and str(it[1]) in watched]
        return mine + [it for it in items if not (len(it) > 1 and str(it[1]) in watched)] if mine else items

    def _record(ch):
        if not snapshot:
            snapshot.update(scan_pipeline.build_scan_snapshot(source)["channels"])
        return snapshot.get(ch)

    source = scan_pipeline.ScanSource(
        channels=lambda: channels,
        ordered_content=_ordered,
        now_file=_now_file,
        block_peek=_peek,
        visualizer_pending=_music_pending,
        music_done=lambda path, entry: not pending_fn(path),
        now=_now,
        exists=_exists,
        stages_pending=lambda path, has_gain, has_dur, lookups: bool(pending_fn(path)),
        timeline_next=lambda ch, current, n=4: None,
        front_load=_front_load,
        holiday_key=lambda ch: media.holiday_key_for_date(broadcast_clock.date(), media.holiday_forced_key_for_channel(config or {}, ch), broadcast_clock.date()),
        today=lambda: broadcast_clock.date(),
        holiday_lead_days=_holiday_lead_days(),
        log_missing=lambda path, ch, block: None,
        channel_record=_record,
        lookups=10 ** 9,
    )
    return source


# ============================================================================
# SECTION: What a file still lacks
# ============================================================================


_burned_check_fn = None


def set_burned_check_fn(fn):
    """Sets fn() -> True while the burned-in caption check may run on this PC (performance_governor.burned_in_check_wanted over the saved Background Scans switches); unset, the check runs."""
    global _burned_check_fn
    _burned_check_fn = fn


def _burned_check_wanted():
    """True while the burned-in caption check may run (set_burned_check_fn); True when it cannot be asked."""
    if _burned_check_fn is None:
        return True
    try:
        return bool(_burned_check_fn())
    except Exception as exc:
        log.warning("[SERVER SCAN] could not read whether the burned-in caption check may run, it runs: %s", exc)
        return True


def _held_length(path):
    """The measured length this process's length reader holds for a path, or None when it holds none."""
    try:
        import media
        hub = media.get_duration_hub()
        held = hub.peek(path) if hub is not None else None
    except Exception as caught_error:
        _log_swallowed("server_scanner: the length held for a file", caught_error)
        return None
    return float(held[0]) if held and held[0] else None


def forget_changed_length(path, held_before, measured_now):
    """A file whose length was just read again: when it differs from the length this process held for it by LENGTH_CHANGE_FORGET_SECONDS or more (the file was edited), the held length is dropped, so the next plan reads the new one; the plans already made are left as they are. True when it was dropped."""
    # WARNING: owner 2026-12-13 ("just go with 1. use what we have to hide the gap and bring us back on schedule"): Got Milk Aaron Burr Commercial was cut from 107 s to about 60 s; the scan read the new length but the planner kept the old one for good. The rows already planned (the show on air among them) never move here; a PC that plays the shorter file plays the next item at once and the next break takes the time back.
    if held_before is None or measured_now is None or abs(float(measured_now) - float(held_before)) < LENGTH_CHANGE_FORGET_SECONDS:
        return False
    try:
        import media
        hub = media.get_duration_hub()
        if hub is not None:
            hub.forget(path)
    except Exception as caught_error:
        _log_swallowed("server_scanner: dropping the old length of an edited file", caught_error)
        return False
    log.info("[SERVER SCAN] %s is %.1f s long now, it was %.1f s (the file changed); the next plan uses the new length, the rows already planned stay as they are",
             os.path.basename(path), float(measured_now), float(held_before))
    return True


def missing_items(probe, path, want_gain=True):
    """What the shared checklist (file_profile) still lacks for a file on this server's disk: a list of 'header', 'box', 'gain', 'burned'; [] for a complete file and for a file that is not there."""
    if not os.path.isfile(path):
        return []
    entry = probe.get_cached(path) or {}
    if entry.get("confirmed_unplayable"):
        # WARNING: the normal end: a file confirmed broken is never read again and is left off every list.
        return []
    audio = path.lower().endswith(AUDIO_SUFFIXES)
    # WARNING: owner 2026-11-14: the burned-in caption verdict is a file fact like the picture box; the server reads it once so a User PC never decodes a server file's picture to decide it. A file with caption text of its own is never searched.
    try:
        import media_library
        box_version = media_library.PICTURE_BOX_DETECTOR_VERSION
    except Exception as box_error:
        _log_swallowed("server_scanner: reading the picture box detector's version", box_error)
        box_version = None
    try:
        import media
        gain_version = media.LOUDNESS_GAIN_SCAN_VERSION if want_gain else None
    except Exception as gain_error:
        _log_swallowed("server_scanner: reading the loudness scan's version", gain_error)
        gain_version = None
    # WARNING: owner 2026-11-29: the burned-in check runs only while Live Captions or Full Captions Scan is on; caption files and text tracks never need it.
    want_burned = not audio and _burned_check_wanted()
    verdict = probe.get_burned_in_verdict(path) if want_burned else None
    # WARNING: owner 2026-11-18: the caption file beside a video is looked for only while the burned-in item is still open (a video with its header read, no verdict and no text track of its own), and only once per file; it used to list the file's folder every time the file was asked about, thousands of times a minute on a big server.
    sidecar_found = False
    if (want_burned and verdict is None and entry.get("header_probed_at") and entry.get("duration")
            and not file_profile.has_text_subtitles(entry)):
        sidecar_found = _sidecar_known(path)
    return file_profile.missing(
        entry, is_audio=audio, box_version=box_version, gain_version=gain_version,
        burned_verdict=verdict, want_gain=want_gain, want_burned=want_burned, sidecar_found=sidecar_found)


# ============================================================================
# SECTION: The AVI copies of 2.4.3, taken away
# ============================================================================


def remove_avi_copies():
    """Deletes assets/data/AVI, where 2.4.3 kept an MKV copy of each AVI of a server profile; AVIs are repackaged as they are sent now (server_http_files /live/). Returns the bytes freed."""
    # WARNING: owner 2026-11-30: "delete the stuff you saved for the last version so i dont have a 52gb build"
    import media
    folder = media.resolve_scan_folder("AVI")
    if not os.path.isdir(folder):
        return 0
    freed = 0
    count = 0
    for item in os.listdir(folder):
        path = os.path.join(folder, item)
        try:
            size = os.path.getsize(path)
            os.remove(path)
            freed += size
            count += 1
        except OSError as exc:
            log.warning("[AVI COPY] the old copy %s could not be deleted: %s", item, exc)
    try:
        os.rmdir(folder)
    except OSError as exc:
        log.warning("[AVI COPY] the folder of the old copies could not be removed: %s", exc)
    log.info("[AVI COPY] the MKV copies kept by 2.4.3 are deleted: %d file(s), %.1f GB freed; AVIs are repackaged as they are sent", count, freed / 1073741824.0)
    return freed


_sidecar_answers = cache_manager.memo("caption file answers")
def _sidecar_known(path):
    """True when a caption file sits beside the video; looked up once per file for the life of the process."""
    key = os.path.normcase(os.path.normpath(path))
    found = _sidecar_answers.get(key)
    if found is None:
        try:
            import media
            found = bool(media._find_sidecar_caption_file(path))
        except Exception as exc:
            log.warning("[SERVER SCAN] could not look for a caption file beside %s: %s", os.path.basename(path), exc)
            return False
        _sidecar_answers[key] = found
    return found


# ============================================================================
# SECTION: The facts scan thread
# ============================================================================


class FactsScanner:
    """Reads the missing facts of the scheduled files in the order the program scans in (airing now on every channel, then commercials, the next shows, the deeper lineup; a channel a User is watching first): the header, the picture box (also when it came from an older detector) and, when a loudness function is given, the loudness gain. It runs while the program is open too, slowly, because the program scans only the profile it shows."""

    def __init__(self, slots_fn, program_open_fn, probe_library_fn, loudness_fn=None, watched_fn=None, anchors_fn=None,
                 cpu_percent_fn=None, streaming_fn=None, program_state_fn=None, should_stop_fn=None, clocks=None, next_files_fn=None, regular_fn=None,
                 kept_copy_fns=None):
        """next_files_fn(slot_id) -> [(channel, [file paths])] the watching Users named (the show on air first, the next shows, the files their schedule waits to have measured). cpu_percent_fn() -> how busy the whole PC is (0-100) or None; streaming_fn() -> True while a User is watching one of this server's channels. program_state_fn() -> read_program_scan_state(): what the open program is showing and whether its own quick scans are done. should_stop_fn() -> True when the owner of this scanner wants it to stop after the file it is on (the program's own idle scan stops when regular mode has work again). clocks: server_clock.ChannelClocks; the show on air and the next shows of every channel are read first."""
        self.slots_fn = slots_fn
        # WARNING: owner 2026-12-15 (B): kept_copy_fns = (missing(path) -> bool, make(path) -> bool): the whole kept copy (header, index, the 4 MB past them, the end) of a server profile's video, made by this scan like its other facts and sent to the streaming PCs; never for the regular channels' files.
        self.kept_copy_fns = kept_copy_fns
        self._copy_window = set()
        self.program_open_fn = program_open_fn
        self.probe_library_fn = probe_library_fn
        self.loudness_fn = loudness_fn
        self.watched_fn = watched_fn
        self.next_files_fn = next_files_fn
        # WARNING: regular_fn() -> the settings file holding this PC's regular channels; their files are scanned after every server profile's, while the program is closed.
        self.regular_fn = regular_fn
        self._profile_items = 0
        # WARNING: profiles_idle is True when a pass found nothing left among the server profiles' files, even while it goes on with the regular channels' files, so the caption scan keeps the profiles first.
        self.profiles_idle = False
        self.anchors_fn = anchors_fn
        self.cpu_percent_fn = cpu_percent_fn
        self.streaming_fn = streaming_fn
        self._music_behind = {}
        self.program_state_fn = program_state_fn
        self.should_stop_fn = should_stop_fn
        self.clocks = clocks
        self._stop = threading.Event()
        self._thread = None
        self._tries = cache_manager.memo("server scan tries")
        # WARNING: turns (ScanTurns) is shared with the caption scan by the service; None works with no turns.
        self.turns = None
        # WARNING: True once a whole pass went through every scheduled file and none of them still lacked a fact it has tries left for: the media scan is done (the caption scan waits for it).
        self.idle = False
        # WARNING: owner 2026-11-26: one load bar everywhere; progress is {slot id or "regular": {channel: [files with every fact read, files]}} from the last whole pass, which the tray shows, the program on this PC shows for a profile and the Users get with the channel clocks.
        self.progress = {}
        self._path_place = {}
        # WARNING: owner 2026-12-18 ("something scanning on server could finish something for regular mode and visa versa if they share media"): every place a file airs, so the tray's S and R bars each count a file they share.
        self._path_places = {}

    def start(self):
        self._thread = job_manager.thread("ServerFactsScan", self._run, lane="server", loop=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _needs(self, probe, path):
        """The kinds of facts ('header', 'box', 'gain', 'burned') this file still lacks and has tries left for."""
        need = missing_items(probe, path, want_gain=self.loudness_fn is not None)
        if (self.kept_copy_fns is not None and (self._path_place.get(path) or ("",))[0] != "regular"
                and os.path.normcase(os.path.normpath(path)) in self._copy_window):
            try:
                if self.kept_copy_fns[0](path):
                    need = list(need) + ["index"]
            except Exception as copy_error:
                _log_swallowed("server_scanner: asking whether a kept copy is missing", copy_error)
        return [kind for kind in need if self._tries.get((path, kind), 0) < SERVER_SCAN_MAX_TRIES]

    def burned_check_waits(self, probe, path):
        """True while this file's burned-in caption check has not answered and still has tries left; the caption scan leaves such a file for later in its order."""
        return "burned" in missing_items(probe, path, want_gain=False) and self._tries.get((path, "burned"), 0) < SERVER_SCAN_MAX_TRIES

    def _hub(self, probe):
        """The schedule hub over the scanner's library, made once per library."""
        held = getattr(self, "_held_hub", None)
        if held is None or held[0] is not probe:
            import media_library
            held = (probe, media_library.ScheduleHub(probe.library))
            self._held_hub = held
        return held[1]

    def _hub_now(self, probe, slot_id=None, channels=None):
        """A function giving the path the shared schedule hub says airs now on a channel, or '' when it holds none."""
        try:
            hub = self._hub(probe)
        except Exception as exc:
            log.warning("[SERVER SCAN] the schedule hub could not be opened, the hub's order is skipped: %s", exc)
            return None
        if self.clocks is not None and channels is not None:
            # WARNING: owner 2026-11-18 (audit A8): the show on air comes from the same reading of the clocks as the scan order and the clocks sent to Users.
            try:
                now_files = self.clocks.now_files(hub, [ch for ch, info in channels.items() if isinstance(info, dict) and info.get("active", True)], slot_id=slot_id)
            except Exception as exc:
                log.warning("[SERVER SCAN] the channel clocks could not be read for slot %s: %s", slot_id, exc)
                now_files = {}
            return lambda channel: now_files.get(str(channel).zfill(2), "") or ""

        def _at(channel):
            try:
                with server_clock._slot_scope(slot_id):
                    row = hub.at(str(channel).zfill(2), station_clock.now_epoch())
            except Exception as exc:
                log.warning("[SERVER SCAN] could not read the hub's show on channel %s of slot %s: %s", channel, slot_id, exc)
                return ""
            return (row or {}).get("path", "") or ""
        return _at

    def ordered_items(self, probe):
        """[(path, scan class, watched)] for every scheduled file in scan order: the shared pipeline's order first, the music channels' songs lined up with it, then any scheduled file the lineups did not name (found in the slot files in a fixed order)."""
        slot_paths = self.slots_fn()
        out, seen = [], set()
        try:
            import performance_governor as gov
            import scan_pipeline
            import music_pipeline
            min_scanned = int(gov.SEASON_GUESS_MIN_SCANNED)
        except Exception as exc:
            log.warning("[SERVER SCAN] the shared scan order is not available (%s); scanning in file order", exc)
            scan_pipeline = None
            min_scanned = 2
        if scan_pipeline is not None:
            for slot_id, channels, config in read_slots(slot_paths):
                try:
                    watched = self.watched_fn(slot_id) if self.watched_fn else ()
                except Exception as exc:
                    log.warning("[SERVER SCAN] could not order the files of slot %s: %s", slot_id, exc)
                    continue
                self._add_slot_items(probe, out, seen, slot_id, channels, config, watched, slot_paths, min_scanned, scan_pipeline, music_pipeline)
        for path in scheduled_paths(slot_paths):
            if path not in seen:
                seen.add(path)
                out.append((path, 3, False))
        # WARNING: owner 2026-11-25: "the tray, when the app is closed, also lets its regular media finish scans on regular, non server profile channels, in the background ... prioritizes profile media first ... and then finish any unscanned items on the regular channels"; while the program is open it scans regular mode itself.
        self._profile_items = len(out)
        # WARNING: owner 2026-11-25: with the program open it scans the regular channels itself (what airs now and next at once, its future scans once every profile file is scanned and captioned), so the tray's file scan adds them only while it is closed.
        regular = {} if self.program_open_fn() else self._regular_paths()
        if regular:
            if scan_pipeline is not None:
                for _regular_id, channels, config in read_slots(regular):
                    self._add_slot_items(probe, out, seen, None, channels, config, (), None, min_scanned, scan_pipeline, music_pipeline)
            for path in scheduled_paths(regular):
                if path not in seen:
                    seen.add(path)
                    out.append((path, 3, False))
        return out

    def _regular_paths(self):
        """{"regular": the settings file} when this PC has regular channels, else {}; their files are scanned after the server profiles' in each pass."""
        # WARNING: owner 2026-12-24 ("it should be sharing its resources and both running"): the regular channels' files are scanned beside the profiles' captions, never after them.
        if self.regular_fn is None:
            return {}
        try:
            path = self.regular_fn()
        except Exception as regular_error:
            _log_swallowed("server_scanner: finding the regular channels' settings file", regular_error)
            return {}
        if not (path and os.path.isfile(path)):
            return {}
        return {"regular": path}

    def _add_slot_items(self, probe, out, seen, slot_id, channels, config, watched, slot_paths, min_scanned, scan_pipeline, music_pipeline):
        """Adds one profile's files (slot_id None: the regular channels, read under the setup in use) to out in the program's scan order, leaving out any path already in seen."""
        try:
            anchors = self.anchors_fn() if self.anchors_fn else {}
            source = make_slot_source(channels, lambda path: self._needs(probe, path), watched, anchors,
                                      self._hub_now(probe, slot_id, channels), config)
            tiers = scan_pipeline.gather_probe_priority_queue(source)
            deep = scan_pipeline.gather_deep_backlog_queue(source)
            items = scan_pipeline.order_scan_pipeline(
                tiers, deep, lambda ch: scan_pipeline.channel_scan_rank(ch, {}),
                lambda found: scan_pipeline.season_seeds_first(found, min_scanned))
            # WARNING: owner 2026-11-14: the songs of a music channel are lined up with the TV files by the one music order the program uses (the playing song and the quick songs with what airs now, the first waves with the next shows, the rest with the deep backlog; a song never ahead of an unscanned file of its class).
            music = music_pipeline.as_scan_items(music_pipeline.gather_queue(source, self._music_behind))
            items = sorted(list(items) + music, key=lambda it: it[0])
        except Exception as exc:
            log.warning("[SERVER SCAN] could not order the files of %s: %s", "the regular channels" if slot_id is None else "slot %s" % slot_id, exc)
            return
        # WARNING: owner 2026-11-14: a channel a User is watching is scanned like the one the owner is watching: all its files come before the other channels' files, in their own order.
        watching = {str(ch).zfill(2) for ch in (watched or ())}
        if watching:
            items = sorted(items, key=lambda it: 0 if str(it[3]) in watching else 1)
        # WARNING: the shared schedule hub's clock decides what airs now and next on a channel, so those files come before the lineup's own order; a file only scanned here is never scanned again below.
        _slot_key = "regular" if slot_id is None else str(slot_id)
        for item in items:
            self._path_place.setdefault(item[5], (_slot_key, str(item[3]).zfill(2)))
            self._path_places.setdefault(item[5], set()).add((_slot_key, str(item[3]).zfill(2)))
        for _clock_ch, _clock_rank, _clock_path in self._clock_files(probe, channels, watched, slot_id):
            self._path_place.setdefault(_clock_path, (_slot_key, str(_clock_ch).zfill(2)))
            self._path_places.setdefault(_clock_path, set()).add((_slot_key, str(_clock_ch).zfill(2)))
            if _clock_path not in seen:
                seen.add(_clock_path)
                out.append((_clock_path, 0 if _clock_rank == 0 else 2, _clock_ch in watching))
        # WARNING: owner 2026-11-18: while this PC's program is closed nothing keeps the hub's clocks current, so the files a watching User names (worked out by its own schedule) stand in for them; only a file this slot schedules is taken.
        for _named in (self._named_files(slot_paths, slot_id) if slot_paths is not None else ()):
            if _named[0] not in seen:
                seen.add(_named[0])
                out.append(_named)
        for item in items:
            if item[5] not in seen:
                seen.add(item[5])
                out.append((item[5], item[0], str(item[3]) in watching))

    def _named_files(self, slot_paths, slot_id):
        """[(path, scan class, True)] of the files the watching Users named for this slot, the show on air of each channel first; a path this slot does not schedule is left out."""
        try:
            named = self.next_files_fn(slot_id) if self.next_files_fn else []
        except Exception as exc:
            log.warning("[SERVER SCAN] the files named by watching Users could not be read: %s", exc)
            return []
        if not named:
            return []
        allowed = self._scheduled_lookup(slot_paths)
        out, taken = [], set()
        for _channel, files in named:
            for place, path in enumerate(files):
                found = allowed.get(_named_key(path))
                if found is not None and found not in taken:
                    taken.add(found)
                    out.append((found, 0 if place == 0 else 2, True))
        return out

    def _scheduled_lookup(self, slot_paths):
        """{spelling: path} of every file the slot files schedule, read again only when a slot file's size or time changed."""
        stamp = []
        for path in sorted(dict(slot_paths or {}).values()):
            try:
                st = os.stat(path)
                stamp.append((path, st.st_mtime_ns, st.st_size))
            except OSError:
                stamp.append((path, None, None))
        cached = getattr(self, "_scheduled_cache", None)
        if cached is None or cached[0] != stamp:
            cached = (stamp, {_named_key(p): p for p in scheduled_paths(slot_paths)})
            self._scheduled_cache = cached
        return cached[1]

    def _clock_files(self, probe, channels, watched, slot_id=None):
        """[(channel, place, path)] of the shows on air and the next shows of the slot's channels, from the channel clocks; [] without clocks."""
        if self.clocks is None:
            return []
        try:
            return self.clocks.files_in_order(self._hub(probe), [ch for ch, info in (channels or {}).items() if isinstance(info, dict) and info.get("active", True)], watched, slot_id=slot_id)
        except Exception as exc:
            log.warning("[SERVER SCAN] the channel clocks could not be read: %s", exc)
            return []

    def _strike_unreadable(self, probe, path):
        """One failed length read of a file that is there: a strike saved in the library, the same rule as the program's; at UNPLAYABLE_STRIKE_THRESHOLD the file is confirmed broken and left off every list and plan."""
        # WARNING: owner 2026-12-13: "if the file cant get a length, its tried again, once it confirms its broken, cant be scanned, its removed before its put on any list"; the strikes are kept in the library, so a restart does not start the count over.
        try:
            count = probe.add_unplayable_strike(path, "the length could not be read", UNPLAYABLE_STRIKE_THRESHOLD)
        except Exception as strike_error:
            log.error("[SERVER SCAN] the failed read of %s could not be saved: %s", os.path.basename(path), strike_error)
            return
        if count is None:
            log.error("[SERVER SCAN] the failed read of %s could not be saved: the library cannot key the file", os.path.basename(path))
        elif count >= UNPLAYABLE_STRIKE_THRESHOLD:
            log.warning("[SERVER SCAN] %s could not be read %d times; it is confirmed broken and left off every list", os.path.basename(path), count)
        else:
            log.info("[SERVER SCAN] the length of %s could not be read (try %d of %d)", os.path.basename(path), count, UNPLAYABLE_STRIKE_THRESHOLD)

    def _scan_file(self, probe, path):
        """Reads whatever the file still lacks; True when something was stored."""
        need = self._needs(probe, path)
        if not need:
            return False
        read = False
        try:
            if "header" in need:
                self._tries[(path, "header")] = self._tries.get((path, "header"), 0) + 1
                held_before = _held_length(path)
                facts = probe.header_facts(path)
                if facts and facts.get("ok") and facts.get("duration"):
                    if not path.lower().endswith(AUDIO_SUFFIXES):
                        probe.detect_picture_box_if_needed(path)
                    read = True
                    # WARNING: owner 2026-12-13: a file edited again later is read again; the tries count only the reads that failed.
                    self._tries.pop((path, "header"), None)
                    log.info("[SERVER SCAN] read %s", os.path.basename(path))
                    forget_changed_length(path, held_before, float(facts["duration"]))
                elif facts is not None and os.path.isfile(path):
                    self._strike_unreadable(probe, path)
            else:
                if "box" in need:
                    self._tries[(path, "box")] = self._tries.get((path, "box"), 0) + 1
                    probe.detect_picture_box_if_needed(path)
                    read = True
                    log.info("[SERVER SCAN] picture box of %s read again (an older detector made the saved one)", os.path.basename(path))
                if "gain" in need and not self._stop.is_set():
                    self._tries[(path, "gain")] = self._tries.get((path, "gain"), 0) + 1
                    if self.loudness_fn(probe, path):
                        read = True
                        log.info("[SERVER SCAN] loudness of %s measured", os.path.basename(path))
                    else:
                        log.info("[SERVER SCAN] no loudness gain for %s (try %d of %d)", os.path.basename(path),
                                 self._tries[(path, "gain")], SERVER_SCAN_MAX_TRIES)
                if "burned" in need and not self._stop.is_set():
                    self._tries[(path, "burned")] = self._tries.get((path, "burned"), 0) + 1
                    if probe.detect_burned_in_if_needed(path) is not None:
                        read = True
            if "index" in need and not self._stop.is_set():
                self._tries[(path, "index")] = self._tries.get((path, "index"), 0) + 1
                if self.kept_copy_fns[1](path):
                    read = True
                    self._tries.pop((path, "index"), None)
                    log.info("[SERVER SCAN] kept the start, index and end of %s for the streaming PCs", os.path.basename(path))
                else:
                    log.warning("[SERVER SCAN] the kept copy of %s could not be made (try %d of %d)", os.path.basename(path),
                                self._tries[(path, "index")], SERVER_SCAN_MAX_TRIES)
        except Exception as exc:
            log.warning("[SERVER SCAN] could not read %s: %s", path, exc)
        return read

    def refresh_copy_window(self, probe, boot=False):
        """Works out the kept copy window of every server profile's channels from the HUB (the show on air and the KEPT_COPY_SHOWS_AFTER_LIVE after it, the commercials of the next HUB_BUFFER_BREAKS breaks, up to KEPT_COPY_SONGS songs) and deletes this server's copies of the files that left it."""
        # WARNING: owner 2026-12-15: "neither the server nor streaming computer saves them all. just whats live and the 3 shows after that ... when the live show ends ... it also gets deleted, the cache from the HUB does not".
        if self.kept_copy_fns is None:
            return
        try:
            import performance_governor as gov
            shows, breaks, songs = gov.KEPT_COPY_SHOWS_AFTER_LIVE, gov.HUB_BUFFER_BREAKS, gov.KEPT_COPY_SONGS
        except Exception as gov_error:
            _log_swallowed("server_scanner: reading the kept copy window's sizes", gov_error)
            shows, breaks, songs = 3, 2, 10
        try:
            hub = self._hub(probe)
            now = station_clock.now_epoch()
            paths = set()
            empty = []
            channels_seen = 0
            for slot_id, channels, _config in read_slots(self.slots_fn()):
                for ch, info in channels.items():
                    if not isinstance(info, dict) or not info.get("active", True):
                        continue
                    channels_seen += 1
                    with server_clock._slot_scope(slot_id):
                        rows = [r for r in hub.buffer_rows(str(ch).zfill(2), now, shows, breaks, songs) if r.get("path")]
                    if not rows:
                        empty.append("%s/ch%s" % (slot_id, str(ch).zfill(2)))
                    paths.update(os.path.normcase(os.path.normpath(str(r["path"]))) for r in rows)
        except Exception as exc:
            log.warning("[SERVER SCAN] the kept copy window could not be read (%s); no copy is made or deleted this pass", exc)
            return
        self._copy_window = paths
        # WARNING: owner 2026-12-15 (the next-day start; send_logs40: ch05 never has rows, which held every pass): nothing is deleted when no channel has rows for now, or when more than half of them have none yet (today's schedule not built after a day off).
        if not paths or len(empty) * 2 > channels_seen:
            log.info("[SERVER SCAN] %s: no rows on the HUB for now yet; no kept copy is deleted this pass", ", ".join(empty[:8]) or "no channel")
            return
        if len(self.kept_copy_fns) > 2:
            try:
                removed = self.kept_copy_fns[2](paths)
            except Exception as drop_error:
                _log_swallowed("server_scanner: deleting the kept copies past the window", drop_error)
                return
            if boot:
                log.info("[SERVER SCAN] start: %d kept cop%s deleted (no longer in any channel's window); %d files in today's windows get theirs made by this scan",
                         removed, "y" if removed == 1 else "ies", len(paths))
            elif removed:
                log.info("[SERVER SCAN] %d kept cop%s deleted: their shows left every channel's window; the HUB keeps their facts", removed, "y" if removed == 1 else "ies")

    def scan_once(self):
        """One pass in scan order; returns how many files were read. The order is made again every SERVER_SCAN_REORDER_S seconds, so a channel a User turns to, or a block that comes on air, is scanned next."""
        probe = self.probe_library_fn()
        self.refresh_copy_window(probe)
        done = 0
        started = time.monotonic()
        whole_pass = True
        needed_any = False
        needed_profile = False
        profiles_passed = False
        tally = {}
        items = self.ordered_items(probe)
        place = -1
        for place, (path, scan_class, watched) in enumerate(items):
            if place >= self._profile_items and not profiles_passed:
                profiles_passed = True
                self.profiles_idle = not needed_profile
            if self._stop.is_set() or self._asked_to_stop():
                whole_pass = False
                break
            if time.monotonic() - started >= SERVER_SCAN_REORDER_S:
                whole_pass = False
                break
            _places = self._path_places.get(path) or ({self._path_place[path]} if path in self._path_place else set())
            _counts = [tally.setdefault(_where[0], {}).setdefault(_where[1], [0, 0]) for _where in sorted(_places)]
            for _count in _counts:
                _count[1] += 1
            if not self._needs(probe, path):
                for _count in _counts:
                    _count[0] += 1
                continue
            needed_any = True
            if place < self._profile_items:
                needed_profile = True
            # WARNING: owner 2026-11-14: a file airing now (or on a channel a User watches) is never held back by load; the rest wait while the whole PC is busy.
            if not (watched or scan_class == 0):
                self._wait_while_busy()
            with (self.turns.turn("files", "S" if place < self._profile_items else "R", self._stop) if self.turns is not None else contextlib.nullcontext()):
                scanned = self._scan_file(probe, path)
            if scanned:
                done += 1
            if _counts and not self._needs(probe, path):
                for _count in _counts:
                    _count[0] += 1
            # WARNING: owner 2026-11-14: with the program open the scan goes on, one file every few seconds, because the program only measures what it plays and a User PC was left without the gain and picture box of every other scheduled file.
            pause = self._pause_seconds()
            if not watched and self._streaming():
                pause *= SERVER_SCAN_STREAMING_PAUSE_FACTOR
            self._stop.wait(pause)
        self.idle = whole_pass and not needed_any
        if not whole_pass and not (self._stop.is_set() or self._asked_to_stop()):
            # WARNING: owner 2026-12-24 (send_logs80: no letter and no bar while the scan worked, every pass cut at SERVER_SCAN_REORDER_S): a pass cut for the new order counts the files it did not reach, so the tray's bar shows every pass.
            for path, _scan_class, _watched in items[place:]:
                _places = self._path_places.get(path) or ({self._path_place[path]} if path in self._path_place else set())
                _counts = [tally.setdefault(_where[0], {}).setdefault(_where[1], [0, 0]) for _where in sorted(_places)]
                _ready = not self._needs(probe, path)
                for _count in _counts:
                    _count[1] += 1
                    _count[0] += 1 if _ready else 0
            self.progress = tally
        if whole_pass:
            self.progress = tally
        if not profiles_passed:
            self.profiles_idle = self.idle
        return done

    def _asked_to_stop(self):
        try:
            return bool(self.should_stop_fn and self.should_stop_fn())
        except Exception as stop_error:
            _log_swallowed("server_scanner: asking whether the scan should stop", stop_error)
            return False

    def _pause_seconds(self):
        """The rest between two files. Full pace (SERVER_SCAN_PAUSE_S) while the program is closed, while it shows a server profile (the owner is watching what this scan feeds), and while it shows regular mode with its own quick scans done; the slow pace (SERVER_SCAN_OPEN_PAUSE_S) while regular mode is still working through them or the program has not said."""
        # WARNING: owner 2026-11-25 (replacing the owner 2026-11-14 order): "with server app open it scans in the same way. in priority of the server you created to share"; what airs now and next comes first on both sides, so the tray slows only while the program has not caught up its quick scans (or gives no word).
        if not self.program_open_fn():
            return SERVER_SCAN_PAUSE_S
        try:
            state = self.program_state_fn() if self.program_state_fn else None
        except Exception as state_error:
            _log_swallowed("server_scanner: reading the open program's scan state for the pace", state_error)
            state = None
        if state and (state.get("mode") == "profile" or state.get("caught_up")):
            return SERVER_SCAN_PAUSE_S
        return SERVER_SCAN_OPEN_PAUSE_S

    def _streaming(self):
        """True while a User is watching one of this server's channels."""
        try:
            return bool(self.streaming_fn and self.streaming_fn())
        except Exception as streaming_error:
            _log_swallowed("server_scanner: asking whether a User is watching", streaming_error)
            return False

    def _wait_while_busy(self):
        """Waits while a User's channel change settles (performance_governor.wait_while_tuning), then (never longer than SERVER_SCAN_BUSY_MAX_WAIT_S) while the whole PC is busier than SERVER_SCAN_BUSY_CPU_PERCENT."""
        # WARNING: owner 2026-12-14 ("the scans hold to check if your done changing channels before proceeding"): the next file waits while a User's channel change settles.
        if _gov is not None:
            _gov.wait_while_tuning(self._stop, "the server's file scan")
        if self.cpu_percent_fn is None:
            return
        waited = 0.0
        while waited < SERVER_SCAN_BUSY_MAX_WAIT_S and not self._stop.is_set():
            try:
                busy = self.cpu_percent_fn()
            except Exception as cpu_error:
                _log_swallowed("server_scanner: reading how busy the PC is", cpu_error)
                return
            if busy is None or busy < SERVER_SCAN_BUSY_CPU_PERCENT:
                return
            self._stop.wait(SERVER_SCAN_BUSY_WAIT_S)
            waited += SERVER_SCAN_BUSY_WAIT_S

    def _run(self):
        worked = False
        # WARNING: owner 2026-12-15: "checking it on boot and clearing and starting the new cache"; the window is worked out and yesterday's copies deleted as soon as the service starts, before the first wait.
        try:
            self.refresh_copy_window(self.probe_library_fn(), boot=True)
        except Exception:
            log.exception("[SERVER SCAN] the start's kept copy check failed")
        while not self._stop.wait(0 if worked else SERVER_SCAN_LOOK_S):
            worked = False
            try:
                worked = self.scan_once() > 0
            except Exception:
                log.exception("[SERVER SCAN] pass failed")
