"""Follows a moved project folder: remembers where the folder was and which drive letter each drive had, and at the next start rewrites every saved path (settings, channel files, saved data files, the media library and its HUB) to the folder's new place and to a drive's new letter, before anything reads them."""
import json
import logging
import os
import sqlite3
import sys
import time

log = logging.getLogger(__name__)

try:
    import performance_governor as _governor
except Exception as _governor_import_error:
    _governor = None
    log.warning("[PROJECT MOVED] could not import performance_governor, using the fallback values written in project_move.py: %s", _governor_import_error)

try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Tunables
# ============================================================================

RECORD_FILE_NAME = "project_folder.json"
# WARNING: the Media Organizer's notes to the open program in assets/data (retro_tv_link.py writes them, retro_tv_emulator.py reads them): each lists moves as [old, new]
# WARNING: (or old places let go of), so they are not saved paths; rewriting them turns [old, new] into [new, new] and counts them as program paths that changed.
ORGANIZER_MOVES_FILE_NAME = "organizer_moves.json"
ORGANIZER_MOVES_DONE_FILE_NAME = "organizer_moves_done.json"
NOT_SAVED_PATH_FILES = (RECORD_FILE_NAME, ORGANIZER_MOVES_FILE_NAME, ORGANIZER_MOVES_DONE_FILE_NAME)
LOCK_FILE_NAME = "project_move.lock"
# WARNING: the fallback numbers below must match PROJECT_MOVE_LOCK_WAIT_SECONDS, PROJECT_MOVE_LOCK_STALE_SECONDS, PROJECT_MOVE_LOCK_POLL_SECONDS and PROJECT_MOVE_LIBRARY_TIMEOUT_SECONDS in performance_governor.py; they are used only when that module fails to import.
LOCK_WAIT_SECONDS = _governor.PROJECT_MOVE_LOCK_WAIT_SECONDS if _governor is not None else 120.0
LOCK_STALE_SECONDS = _governor.PROJECT_MOVE_LOCK_STALE_SECONDS if _governor is not None else 600.0
LOCK_POLL_SECONDS = _governor.PROJECT_MOVE_LOCK_POLL_SECONDS if _governor is not None else 0.25
LIBRARY_TIMEOUT_SECONDS = _governor.PROJECT_MOVE_LIBRARY_TIMEOUT_SECONDS if _governor is not None else 30.0
# WARNING: the fallback number below must match PROJECT_MOVE_LIKE_MAX_MOVES in performance_governor.py; it is used only when that module fails to import.
LIKE_MAX_MOVES = _governor.PROJECT_MOVE_LIKE_MAX_MOVES if _governor is not None else 8
LIBRARY_FILE_NAMES = ("library.sqlite3",)
_PATH_ENDS = ("\\", "/", ":")


# ============================================================================
# SECTION: Rewriting paths
# ============================================================================


def _same_start(text, old):
    """True when text begins with the path old (any case, either slash) and old ends on a path boundary in it."""
    if len(text) < len(old):
        return False
    if text[:len(old)].replace("/", "\\").lower() != old.replace("/", "\\").lower():
        return False
    return len(text) == len(old) or old[-1] in _PATH_ENDS or text[len(old)] in _PATH_ENDS


class MoveIndex:
    """The (old, new) pairs ready for quick look-ups: a saved string is checked against its own folders, longest first, so thousands of saved paths and hundreds of moves (a Media Organizer batch) take a moment; iterating gives the pairs longest old first, like ordered_moves."""
    # WARNING: owner 2026-12-09 (R27): the Media Organizer's quick look-up (its Moves) and the project folder move are one pipeline; both rewrite saved paths through this module.

    def __init__(self, moves):
        self.pairs = ordered_moves(moves)
        self.by = {}
        self.hit = set()
        for old, new in self.pairs:
            key = old.replace("/", "\\").rstrip("\\").lower()
            if key and key not in self.by:
                self.by[key] = (old.rstrip("\\/") or old, new.rstrip("\\/") or new)

    def __iter__(self):
        return iter(self.pairs)

    def __len__(self):
        return len(self.pairs)

    def __bool__(self):
        return bool(self.by)

    def find(self, text):
        """The (old, new) whose old is the longest start of text ending on a path boundary, or None."""
        lowered = text.replace("/", "\\").lower()
        whole = lowered.rstrip("\\")
        if whole in self.by:
            self.hit.add(whole)
            return self.by[whole]
        for i in range(len(lowered) - 1, 0, -1):
            mark = lowered[i]
            if mark == "\\":
                start = lowered[:i].rstrip("\\")
            elif mark == ":":
                start = lowered[:i + 1]
            else:
                continue
            if start in self.by:
                self.hit.add(start)
                return self.by[start]
        return None


def rebase_text(text, moves):
    """text with its start moved by the first matching (old, new) in moves (longest old first; a MoveIndex looks it up), or text itself; a lower-case start (a HUB key) gets the new start in lower case."""
    if not isinstance(text, str) or not text:
        return text
    if isinstance(moves, MoveIndex):
        pair = moves.find(text)
        if pair is None:
            return text
        old, new = pair
        start = text[:len(old)]
        if start == start.lower() and old != old.lower():
            new = new.lower()
        if "/" in start and "\\" not in start:
            new = new.replace("\\", "/")
        return new + text[len(old):]
    for old, new in moves:
        if _same_start(text, old):
            start = text[:len(old)]
            if start == start.lower() and old != old.lower():
                new = new.lower()
            return new + text[len(old):]
    return text


def rebase_tree(value, moves):
    """(value with every string in it, dictionary keys too, moved by rebase_text, how many strings changed)."""
    if isinstance(value, str):
        moved = rebase_text(value, moves)
        return moved, int(moved != value)
    if isinstance(value, dict):
        out = {}
        changed = 0
        for key, item in value.items():
            new_key, key_changed = rebase_tree(key, moves) if isinstance(key, str) else (key, 0)
            new_item, item_changed = rebase_tree(item, moves)
            out[new_key] = new_item
            changed += key_changed + item_changed
        return out, changed
    if isinstance(value, list):
        out = []
        changed = 0
        for item in value:
            new_item, item_changed = rebase_tree(item, moves)
            out.append(new_item)
            changed += item_changed
        return out, changed
    return value, 0


def ordered_moves(moves):
    """The (old, new) pairs with the longest old start first, so the project folder wins over its drive."""
    return sorted(((str(old), str(new)) for old, new in moves if old and new and str(old).lower() != str(new).lower()),
                  key=lambda pair: len(pair[0]), reverse=True)


def planned_moves(base_dir, record, volumes_now):
    """The (old, new) path starts to rewrite: the project folder's last place to base_dir, and each drive letter whose drive (by volume serial) now answers under another letter while its old letter holds another drive or none."""
    moves = []
    old_folder = str((record or {}).get("folder") or "")
    if old_folder and os.path.normcase(os.path.normpath(old_folder)) != os.path.normcase(os.path.normpath(base_dir)):
        moves.append((os.path.normpath(old_folder), os.path.normpath(base_dir)))
    letters_by_serial = {}
    for letter, serial in (volumes_now or {}).items():
        letters_by_serial.setdefault(serial, []).append(letter)
    for letter, serial in ((record or {}).get("drives") or {}).items():
        if not serial or (volumes_now or {}).get(letter) == serial:
            continue
        now_at = letters_by_serial.get(serial) or []
        # WARNING: a drive seen under two letters at once (a cloned disk) is never followed; nobody can tell which copy holds the files.
        if len(now_at) == 1:
            moves.append((letter, now_at[0]))
    return ordered_moves(moves)


def _remembered_drives(record, volumes_now):
    """The drive letters to remember: every letter answering now, plus the letters of drives not plugged in now (kept until their serial shows up elsewhere or their letter holds another drive)."""
    kept = dict((record or {}).get("drives") or {})
    serials_now = set((volumes_now or {}).values())
    for letter in list(kept):
        if kept[letter] in serials_now or letter in (volumes_now or {}):
            kept.pop(letter)
    kept.update(volumes_now or {})
    return kept


# ============================================================================
# SECTION: The saved files
# ============================================================================


def _rewrite_json_file(path, moves):
    """Rewrites the paths in one JSON file in place (written to a temporary file first, then swapped in); how many strings changed."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as read_error:
        log.warning("[PROJECT MOVED] could not read %s to move its paths: %s", path, read_error)
        return 0
    moved, changed = rebase_tree(data, moves)
    if not changed:
        return 0
    tmp_path = path + ".moving.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(moved, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except OSError as write_error:
        log.warning("[PROJECT MOVED] could not write the moved paths into %s: %s", path, write_error)
        try:
            os.remove(tmp_path)
        except OSError as _swallowed_error:
            _log_swallowed("project_move._rewrite_json_file: removing the temporary file", _swallowed_error)
        return 0
    return changed


def _escape_like(text):
    """text for a LIKE pattern with ^ as the escape mark (Windows paths are full of backslashes)."""
    return text.replace("^", "^^").replace("%", "^%").replace("_", "^_")


def _rewrite_library(path, moves, skip_tables=()):
    """Rewrites the paths in every text column of every table of one SQLite library (file facts, the HUB's played record and planned rows), leaving the tables in skip_tables alone; how many values changed. A few moves look each up with LIKE; more (a MoveIndex past LIKE_MAX_MOVES, a Media Organizer batch) read each text column once."""
    changed = 0
    try:
        conn = sqlite3.connect(path, timeout=LIBRARY_TIMEOUT_SECONDS)
    except sqlite3.Error as open_error:
        log.warning("[PROJECT MOVED] could not open %s to move its paths: %s", path, open_error)
        return 0
    try:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite^_%' ESCAPE '^'")]
        with conn:
            for table in tables:
                if table in skip_tables:
                    continue
                columns = [row[1] for row in conn.execute('PRAGMA table_info("%s")' % table.replace('"', '""'))
                           if "TEXT" in str(row[2] or "").upper() or not row[2]]
                for column in columns:
                    if isinstance(moves, MoveIndex) and len(moves) > LIKE_MAX_MOVES:
                        updates = []
                        for rowid, value in conn.execute('SELECT rowid, "%s" FROM "%s" WHERE typeof("%s") = \'text\'' % (column, table, column)):
                            moved = rebase_text(value, moves)
                            if moved != value:
                                updates.append((moved, rowid))
                        if updates:
                            # WARNING: OR REPLACE: a row already written under the new path gives way to the moved row, which carries the history.
                            conn.executemany('UPDATE OR REPLACE "%s" SET "%s" = ? WHERE rowid = ?' % (table, column), updates)
                            changed += len(updates)
                        continue
                    for old, _new in moves:
                        rows = {}
                        for form in {old.replace("/", "\\"), old.replace("\\", "/")}:
                            for rowid, value in conn.execute('SELECT rowid, "%s" FROM "%s" WHERE "%s" LIKE ? ESCAPE \'^\'' % (column, table, column),
                                                             (_escape_like(form) + "%",)):
                                rows[rowid] = value
                        for rowid, value in rows.items():
                            moved = rebase_text(value, moves)
                            if moved != value:
                                # WARNING: OR REPLACE: a row already written under the new path (a start at the new place before this one) gives way to the moved row, which carries the history.
                                conn.execute('UPDATE OR REPLACE "%s" SET "%s" = ? WHERE rowid = ?' % (table, column), (moved, rowid))
                                changed += 1
    except sqlite3.Error as rewrite_error:
        log.warning("[PROJECT MOVED] the paths in %s could not all be moved (nothing of this file was changed): %s", path, rewrite_error)
        changed = 0
    finally:
        conn.close()
    return changed


def _saved_files(base_dir):
    """(JSON files, library files) that hold saved paths: retro_config.json, the files in assets/data, the server and user channel files, and the media library."""
    import media
    main_dir = media.main_dir_for_base(base_dir)
    data_dir = os.path.join(main_dir, media.SCAN_DATA_FOLDER_NAME)
    json_files = [os.path.join(base_dir, "retro_config.json")]
    if os.path.isdir(data_dir):
        json_files += [os.path.join(data_dir, name) for name in sorted(os.listdir(data_dir)) if name.lower().endswith(".json") and name not in NOT_SAVED_PATH_FILES]
    server_new, server_old = media._server_data_places(base_dir)
    for folder in [server_new] + list(server_old):
        for root, _dirs, names in os.walk(folder):
            json_files += [os.path.join(root, name) for name in sorted(names) if name.lower().endswith(".json")]
    library_files = []
    for folder in (os.path.join(data_dir, "media_library"), os.path.join(main_dir, "media_library")):
        library_files += [os.path.join(folder, name) for name in LIBRARY_FILE_NAMES if os.path.isfile(os.path.join(folder, name))]
    return [path for path in json_files if os.path.isfile(path)], library_files


# ============================================================================
# SECTION: The record and the lock
# ============================================================================


def _record_path(base_dir):
    import media
    return os.path.join(media.main_dir_for_base(base_dir), media.SCAN_DATA_FOLDER_NAME, RECORD_FILE_NAME)


def _read_record(base_dir):
    """The saved record ({"folder": last place, "drives": {letter: serial}}), or {} when there is none yet."""
    path = _record_path(base_dir)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            record = json.load(fh)
        return record if isinstance(record, dict) else {}
    except FileNotFoundError:
        # WARNING: the normal end: the first start with this record, or a fresh start.
        return {}
    except (OSError, ValueError) as read_error:
        log.warning("[PROJECT MOVED] could not read %s; the folder is taken as not moved: %s", path, read_error)
        return {}


def _write_record(base_dir, record):
    path = _record_path(base_dir)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        os.replace(tmp_path, path)
    except OSError as write_error:
        log.warning("[PROJECT MOVED] could not save where the project folder is (%s): %s", path, write_error)


def rewrite_saved_paths(base_dir, moves, library_skip_tables=()):
    """Rewrites every saved path of the program at base_dir (settings, channel files, saved data files, the media library and its HUB) by moves (a list of (old, new) or a MoveIndex), with the lock already held by the caller; how many strings changed."""
    if not isinstance(moves, MoveIndex):
        moves = MoveIndex(moves)
    if not moves:
        return 0
    json_files, library_files = _saved_files(base_dir)
    changed = sum(_rewrite_json_file(path, moves) for path in json_files)
    changed += sum(_rewrite_library(path, moves, library_skip_tables) for path in library_files)
    return changed


def take_lock(base_dir):
    """The shared lock (logs/project_move.lock) for anyone rewriting the program's saved paths: the program, the server service and the Media Organizer; its path, or None when it could not be had."""
    return _take_lock(base_dir)


def give_lock(path):
    """Lets go of the lock take_lock gave."""
    _give_lock(path)


def _take_lock(base_dir):
    """Holds logs/project_move.lock so the program and the server service never move the paths at the same time; the lock path, or None when it could not be had in LOCK_WAIT_SECONDS."""
    folder = os.path.join(base_dir, "logs")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, LOCK_FILE_NAME)
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return path
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) > LOCK_STALE_SECONDS:
                    # WARNING: a lock left by a start that crashed part-way; the moves are safe to run again on what is left.
                    os.remove(path)
                    continue
            except OSError as _swallowed_error:
                _log_swallowed("project_move._take_lock: looking at the old lock", _swallowed_error)
            if time.monotonic() >= deadline:
                log.warning("[PROJECT MOVED] another start held %s for %.0f s; going on without moving paths this start", path, LOCK_WAIT_SECONDS)
                return None
            time.sleep(LOCK_POLL_SECONDS)


def _give_lock(path):
    try:
        os.remove(path)
    except OSError as release_error:
        log.warning("[PROJECT MOVED] could not remove the lock %s: %s", path, release_error)


# ============================================================================
# SECTION: The start
# ============================================================================


def follow_moved_project_folder(base_dir):
    """Run first at every start (the program and the server service): when the project folder or one of its drives has moved, every saved path is rewritten to the new place; then the record is brought up to date. Returns the moves made ([(old, new)])."""
    base_dir = os.path.normpath(os.path.abspath(base_dir))
    lock = _take_lock(base_dir)
    if lock is None:
        return []
    try:
        record = _read_record(base_dir)
        volumes_now = drive_volume_serials()
        moves = planned_moves(base_dir, record, volumes_now) if record else []
        if moves:
            _t0 = time.monotonic()
            log.warning("[PROJECT MOVED] %s", "; ".join("%s -> %s" % pair for pair in moves))
            json_files, library_files = _saved_files(base_dir)
            for path in json_files:
                changed = _rewrite_json_file(path, moves)
                if changed:
                    log.info("[PROJECT MOVED] %s: %d path(s) moved", path, changed)
            for path in library_files:
                changed = _rewrite_library(path, moves)
                log.info("[PROJECT MOVED] %s: %d path(s) moved", path, changed)
            log.info("[PROJECT MOVED] done in %.1f s", time.monotonic() - _t0)
        _write_record(base_dir, {"folder": base_dir, "drives": _remembered_drives(record, volumes_now)})
        return moves
    finally:
        _give_lock(lock)


# ============================================================================
# SECTION: Windows-only: drive letters and volume serial numbers
# ============================================================================
# WARNING: owner 2026-11-21 (R28): Windows-only code. The Linux version names a drive by its mount point and its filesystem id instead of a drive letter and a volume serial.

_DRIVE_REMOVABLE = 2
_DRIVE_FIXED = 3


def drive_volume_serials():
    """{"E:": "1A2B3C4D", ...} for every local hard drive and USB drive answering now (network and optical drives are left out); {} off Windows."""
    if sys.platform != "win32":
        return {}
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        mask = kernel32.GetLogicalDrives()
    except Exception as list_error:
        log.warning("[PROJECT MOVED] could not list the drive letters: %s", list_error)
        return {}
    found = {}
    for index in range(26):
        if not mask & (1 << index):
            continue
        root = "%s:\\" % chr(ord("A") + index)
        try:
            if kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) not in (_DRIVE_REMOVABLE, _DRIVE_FIXED):
                continue
            serial = ctypes.c_uint32(0)
            if kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, ctypes.byref(serial), None, None, None, 0):
                found[root[:2]] = "%08X" % serial.value
        except Exception as serial_error:
            log.warning("[PROJECT MOVED] could not read the serial number of %s: %s", root, serial_error)
    return found
