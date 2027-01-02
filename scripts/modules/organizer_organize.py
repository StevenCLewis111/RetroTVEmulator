"""organizer_organize.py: the Organizer menu's Organize page: the folder being tidied shown like File Explorer, what will happen to
each file and folder beside it, the four steps and their questions, Scan and Start (organizer_menu draws its frame; tools/tidy.py
does the work).

    Folder: [F:\\Videos\\Cartoons                ] [OPEN]                                            [REFRESH]
    Delete folder: [F:\\Videos\\Cartoons\\Delete  ]  Keep deleted files here [ON|OFF] [OPEN]
    What to do: [RENAME: ON] [CONVERT: OFF] [SORT: OFF] [CLEAN UP: OFF] [UNDO LAST]                  [SCAN] [START]
    | Name            | Name Changes             | Resolution | Res. Changes | Length | Size | Type | Type Changes | Note |
"""
import sys
import json
import logging
import os
import queue
import re
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import time

import pygame

import organizer_menu as M

log = logging.getLogger("retro_tv.organizer_menu")

try:
    import performance_governor as _gov
except Exception as _gov_error:
    _gov = None
    log.warning("[ORGANIZER] performance_governor could not be imported (%s); the fallback numbers are used", _gov_error)

# WARNING: the fallback numbers below must match the ORGANIZER_ORGANIZE_* values in performance_governor.py; they are used only when that module fails to import.
NAME_W = getattr(_gov, "ORGANIZER_ORGANIZE_NAME_W", 250) if _gov is not None else 250
COL_MIN_W = getattr(_gov, "ORGANIZER_ORGANIZE_COL_MIN_W", 40) if _gov is not None else 40
DRAFT_SAVE_S = getattr(_gov, "ORGANIZER_ORGANIZE_DRAFT_SAVE_S", 0.8) if _gov is not None else 0.8
PROGRESS_LOOK_S = getattr(_gov, "ORGANIZER_ORGANIZE_PROGRESS_LOOK_S", 1.0) if _gov is not None else 1.0
ROW_BAR_PX = getattr(_gov, "ORGANIZER_ORGANIZE_ROW_BAR_PX", 90) if _gov is not None else 90
DRAG_START_PX = getattr(_gov, "ORGANIZER_ORGANIZE_DRAG_START_PX", 6) if _gov is not None else 6
TRAY_LOOK_S = getattr(_gov, "ORGANIZER_ORGANIZE_TRAY_LOOK_S", 2.0) if _gov is not None else 2.0
# WARNING: owner 2026-12-21 ("remove the doing it in the background text"): a run carried on elsewhere shows only its own words (what it is doing, how many are left, the time left), the same as a run started here; with no words yet, only how far it is.
ELSEWHERE_DONE_TEXT = "%d%% done"
TRAY_RUN_TEXT = "An Organize run is still going; START waits until it is done."
EDITOR_MIN_W = getattr(_gov, "ORGANIZER_ORGANIZE_EDITOR_MIN_W", 300) if _gov is not None else 300
INDENT_PX = getattr(_gov, "ORGANIZER_ORGANIZE_INDENT_PX", 16) if _gov is not None else 16
ICON_PX = getattr(_gov, "ORGANIZER_ORGANIZE_ROW_ICON_PX", 16) if _gov is not None else 16
DIVIDER_GRAB_PX = getattr(_gov, "ORGANIZER_ORGANIZE_DIVIDER_GRAB_PX", 5) if _gov is not None else 5
COLS = (("will", "Name Changes", 190), ("res", "Resolution", 86), ("res2", "Res. Changes", 96), ("len", "Length", 62), ("size", "Size", 70),
        ("type", "Type", 84), ("type2", "Type Changes", 130), ("note", "Note", 110))
DISC_IMAGE_EXTS = (".iso", ".img", ".bin", ".cue", ".nrg", ".mdf", ".mds")
# WARNING: owner 2026-12-26 ("when the move to delete folder is on it says move to delete folder and when its not it says delete in the column that says what will happen" and "the option itself when right clicked is always delete"): the right-click item is always DELETE; the Name Changes column follows the "Keep deleted files here" switch.
MOVE_TO_DELETE_TEXT = "-> Move to delete folder"
DELETE_TEXT = "-> Delete"
DELETE_MENU = "DELETE"
DONE_TEXT = "DONE"
VIDEO_TYPES = ("mp4", "mkv", "m4v", "mov", "avi", "webm")
AUDIO_TYPES = ("mp3", "m4a", "aac", "flac", "wav", "ogg")


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _n(p):
    return os.path.normcase(os.path.normpath(p))


def _inside(path, folder):
    """True when `path` is somewhere under `folder` (not the folder itself)."""
    a, b = _n(path), _n(folder).rstrip("\\/")
    return bool(b) and (a.startswith(b + os.sep) or a.startswith(b + "/"))


def natural(name):
    """File Explorer's order: numbers by their value (Episode 2 before Episode 10), letters without case."""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", name.lower()) if t != ""]


def _size(n):
    return "%.1f GB" % (n / 2 ** 30) if n >= 2 ** 30 else "%.0f MB" % (n / 2 ** 20) if n >= 2 ** 20 else "%d KB" % max(1, n // 1024)


def _len(s):
    s = int(s or 0)
    h, m = divmod(s // 60, 60)
    return (("%d:%02d:%02d" % (h, m, s % 60)) if h else ("%d:%02d" % (m, s % 60))) if s else ""


def _hidden(name):
    return name.startswith((".", "$")) or name.lower() in ("system volume information", "recycler", "desktop.ini", "thumbs.db")


def _is_dvd_backup(path):
    try:
        return os.path.basename(os.path.normpath(path)).upper() == "VIDEO_TS" or os.path.isdir(os.path.join(path, "VIDEO_TS"))
    except (OSError, ValueError) as exc:
        M._carried("organizer_organize._is_dvd_backup", exc)
        return False


def _kind(path):
    from tools import media as MD, tidy
    e = os.path.splitext(path)[1].lower()
    if e in MD.VIDEO or e in {".vob", ".ogm", ".rmvb", ".3gp", ".mts"}:
        return "video"
    if e in tidy.MUSIC:
        return "audio"
    if e in MD.SUBS:
        return "subtitles"
    return "file"


def _span(s):
    return "%.0f h" % (s / 3600) if s >= 5400 else "%.0f min" % (s / 60) if s >= 60 else "under a minute"


def _merge_plans(a, b):
    """Two folders' SCAN suggestions as one: their items and unknown files together, their conversion counts added."""
    out = dict(a, items=list(a.get("items") or []) + list(b.get("items") or []), unknown=list(a.get("unknown") or []) + list(b.get("unknown") or []))
    ca, cb = dict(a.get("convert_info") or {}), b.get("convert_info") or {}
    for k, v in cb.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and isinstance(ca.get(k), (int, float)):
            ca[k] = ca[k] + v
        else:
            ca.setdefault(k, v)
    out["convert_info"] = ca
    return out


def jobs_side(on, name="organize file details"):
    """Tells the Organizer's jobs that work which is not a job (the SCAN, the files' length and resolution reading) runs or ended, for the tray's Media Organizer label."""
    try:
        import jobs
        jobs.note_side_work(name, on)
    except Exception as exc:
        log.debug("[ORGANIZER] could not note the work %s: %s", name, exc)


class ScanStopped(Exception):
    """STOP SCANS stopped a SCAN part way."""


class OrganizePage:
    """The Organize page's state, drawing and clicks."""

    unknown = set()

    def __init__(self):
        import config as C
        import jobs
        import steps
        self.C, self.steps_data = C, steps
        o = C.get("organize") or {}
        st = o.get("steps") or {}
        self.root_dir = ""
        # WARNING: owner 2026-12-20 ("i selected two folders at once in the organizer and it didnt work. only grabbed one. and when i selected another one after it did not add it to the list it switched them out. i want it to add what i select"): the page holds every folder added; root_dir is the first, for the delete folder's and the library's defaults.
        # WARNING: owner 2026-12-26 ("stop opening all my folders when i open the organizer. they should start closed and remember what i left after opening ... ive fixed this to many times"): no folder opens by itself; the ones the viewer left open are kept in the settings (organize.open_folders) and open again next time; the ones a run opened to show its file (_run_opened) are its own, never kept, and closed again when it moves on.
        self.folders = []
        self._kept_open = set(self.C.get("organize.open_folders") or [])
        self._run_opened = set()
        self.changes, self.named, self.src_of, self.plan, self.info = {}, set(), {}, {}, {}
        self.steps = {"rename": bool(C.get("media.rename", False)), "convert": bool(st.get("convert", False)),
                      "sort": bool(C.get("media.sort", False)), "cleanup": bool(st.get("cleanup", False))}
        self.conv_which, self.size_v = "all", o.get("size", "")
        self.layout_v = "sorted" if self.steps["sort"] else "in_place"
        self.dups, self.only_changes = bool(o.get("duplicates", True)), False
        self.keep_originals = bool(o.get("keep_originals", False))
        self.library = o.get("library", "")
        self.folder_box = M.TextBox(on_enter=lambda t: [self.open_folder(x) for x in str(t).split(";") if x.strip()])
        self.del_box = M.TextBox(on_enter=lambda t: self._save_opts())
        saved = (o.get("delete_to") or "").strip()
        self.del_auto = ""
        if saved and _n(saved) != _n("F:\\Videos\\Delete"):
            self.del_box.set(saved)
        self.status, self.fraction, self.busy, self.scanned, self.job = "", 0.0, False, False, None
        self.nodes, self.top = {}, []
        self.sel, self.focus, self.anchor = [], None, None
        self.sort_col, self.sort_rev = None, False
        widths = C.get("organize.col_widths") or {}
        self.widths = {"#0": int(widths.get("#0", NAME_W))}
        for c, _t, w in COLS:
            # WARNING: owner 2026-12-25: at the 17 px minimum the headings Resolution, Res. Changes and Length were cut; a column never dragged starts as wide as its heading and the sort mark. A width the viewer dragged is kept.
            self.widths[c] = max(COL_MIN_W, int(widths.get(c, max(w, M.font(M.SMALL_FONT_PX).size(_t + " ^")[0] + 12))))
        self.first_row, self.left_px = 0, 0
        self.rows, self.vals = [], {}
        self.editing, self.drag, self.ctx = None, None, None
        self.run_state, self.run_pct, self.run_now, self.run_iid, self.seen = {}, {}, None, {}, set()
        self.made_dirs, self.learners = set(), {}
        self.convert_note = ""
        self.start_conv, self.start_bar, self.n_items = 0, 1.0, 0
        self.draft_due, self.progress_due, self.latest = None, None, {}
        self.restoring = True
        self.layout = {}
        self.probe_q = queue.Queue()
        self.probe_counts = {"queued": 0, "done": 0}
        job_manager.thread("OrganizerFileInfo", self._prober, lane="organizer", loop=True).start()
        jobs.listeners.append(lambda j: M.post(lambda: self._job_ended(j)))
        for f in (o.get("folders") or ([o["folder"]] if o.get("folder") else [])):
            self.open_folder(f, by_viewer=False)
        self._restore_draft()
        self._adopt_running_job()

    # ========================================================================
    # SECTION: Settings
    # ========================================================================

    def _converting(self):
        return self.steps["convert"] and self.conv_which != "off"

    def _cv(self, it):
        return bool(it.get("convert") and (it.get("manual") or self._converting()))

    def _get_choice(self, key):
        if key == "organize.convert_which":
            return self.conv_which
        if key == "organize.size":
            return self.size_v
        if key == "organize.duplicates":
            return self.dups
        if key == "organize.only_changes":
            return self.only_changes
        if key.startswith("cleanup."):
            return self.C.get(key, False)
        return self.C.get(key)

    def _set_choice(self, key, v):
        if key == "organize.convert_which":
            self.conv_which = v
        elif key == "organize.size":
            self.size_v = v
        elif key == "organize.duplicates":
            self.dups = bool(v)
        elif key == "organize.only_changes":
            self.only_changes = bool(v)
            self.reload()
            return
        else:
            self.C.set(key, v)
        self._save_opts()
        self._needs_scan()
        if self.plan:
            self._say("A choice changed: press SCAN again so the plan uses it.")

    def _set_on(self, step, v):
        self.steps[step] = bool(v)
        if step == "rename":
            self.C.set("media.rename", bool(v))
        if step == "sort":
            self.C.set("media.sort", bool(v))
            self.layout_v = "sorted" if v else "in_place"
        self._save_opts()
        self._needs_scan()

    def _delete_to(self):
        return self.del_box.text.strip()

    def _library(self):
        return (self.library or "").strip() or self.root_dir

    def _save_opts(self):
        self.C.set("organize", {"folder": self.root_dir, "folders": list(self.folders), "convert_which": self.conv_which, "keep_originals": self.keep_originals,
                                "duplicates": self.dups, "size": self.size_v, "genres": False, "library": self.library,
                                "delete_to": "" if self._delete_to() == self.del_auto else self._delete_to(),
                                "layout": self.layout_v, "steps": dict(self.steps)})

    def _open_step(self, step):
        """A step's sub menu: whether to do it, then its own questions."""
        sd = self.steps_data
        rows = [("choice", "Do %s?" % sd.TITLES[step].lower(), ((True, "Yes"), (False, "No")),
                 lambda: self.steps[step], lambda v: self._set_on(step, v))]
        last = None
        for section, key, words, choices, hint in sd.QUESTIONS[step]:
            if section and section != last:
                rows.append(("heading", section))
            last = section
            rows.append(("choice", words, choices, lambda k=key: sd.shown(self._get_choice, k), lambda v, k=key: self._set_choice(k, v)))
            if hint:
                rows.append(("hint", hint))
        M.sheet(sd.TITLES[step].upper(), sd.ABOUT[step], rows=rows, buttons=[("CLOSE", None, "close")], wide=True)

    # ========================================================================
    # SECTION: The folder and its rows
    # ========================================================================

    def _browse(self):
        pick = M.hook("pick_folder")
        if pick is None:
            log.warning("[ORGANIZER] OPEN: the program's folder chooser is not hooked up")
            return
        pick("PICK THE FOLDERS TO ORGANIZE", lambda picked: [self.open_folder(d) for d in (picked or [])])

    def _browse_delete(self):
        pick = M.hook("pick_folder")
        if pick is None:
            log.warning("[ORGANIZER] OPEN (delete folder): the program's folder chooser is not hooked up")
            return

        def got(picked):
            if picked:
                self.del_box.set(picked[0])
                self._save_opts()
        pick("WHERE SHOULD DELETED FILES GO?", got)

    def open_folder(self, d, by_viewer=True):
        d = os.path.normpath((d or "").strip().strip('"'))
        if not os.path.isdir(d):
            self._say("There's no folder at %s." % d)
            return
        if any(_n(d) == _n(f) or _inside(d, f) for f in self.folders):
            self._say("%s is already in the list." % d)
            return
        # WARNING: a folder added that holds folders already listed takes their place in the list.
        self.folders = [f for f in self.folders if not _inside(f, d)] + [d]
        # WARNING: owner 2026-12-20 ("each folder added ... opened the first time it shows") and 2026-12-26 (folders start closed when the Organizer opens): a folder the viewer just added opens as if they opened it, and stays open until they close it.
        if by_viewer:
            self._kept_open.add(d)
            self.C.set("organize.open_folders", sorted(self._kept_open))
        first = not self.root_dir or _n(self.root_dir) not in {_n(f) for f in self.folders}
        self.root_dir, self.scanned = self.folders[0], False
        self.folder_box.set("; ".join(self.folders))
        if not first:
            self._save_opts()
            self.reload()
            return
        d = self.root_dir
        auto = os.path.join(d, "Delete")
        if not self._delete_to() or self._delete_to() == self.del_auto:
            self.del_box.set(auto)
            self.del_auto = auto
        if not self.library.strip():
            self.library = d
        self._save_opts()
        self.reload()

    def _entries(self, folder):
        try:
            from tools import tidy
            with os.scandir(folder) as it:
                es = [(e.path, e.is_dir()) for e in it if not _hidden(e.name) or (e.is_dir() and e.name.lower() in tidy.METADATA_DIRS)]
        except OSError as exc:
            log.info("[ORGANIZER] %s could not be listed: %s", folder, exc)
            return []
        return self._sorted(es)

    def _sorted(self, entries):
        dirs = [e for e in entries if e[1]]
        files = [e for e in entries if not e[1]]
        if not self.sort_col:
            key = lambda e: natural(os.path.basename(e[0]))
            return sorted(dirs, key=key) + sorted(files, key=key)

        def key(e):
            v = self._sort_value(e[0], e[1])
            return (0, v) if v not in ("", 0) and not (isinstance(v, list) and not v) else (1, v)
        return sorted(dirs, key=key, reverse=self.sort_rev) + sorted(files, key=key, reverse=self.sort_rev)

    def _sort_value(self, path, is_dir):
        col = self.sort_col
        if col == "#0":
            return natural(os.path.basename(path))
        v = self._values(path, is_dir)[[c[0] for c in COLS].index(col)]
        if col == "size":
            try:
                return os.path.getsize(path)
            except OSError:
                return 0
        if col in ("res", "res2"):
            m = re.search(r"\d+", v or "")
            return int(m.group(0)) if m else 0
        if col == "len":
            try:
                return sum(int(x) * 60 ** i for i, x in enumerate(reversed((v or "0").split(":"))))
            except ValueError:
                # WARNING: the normal end: the value is not a time.
                return 0
        return natural((v or "").lower())

    def _add_node(self, parent, path, is_dir):
        if path not in self.nodes:
            self.nodes[path] = {"dir": is_dir, "open": False, "kids": None, "parent": parent}
            if not is_dir and _kind(path) in ("video", "audio") and _n(path) not in self.info:
                self.probe_counts["queued"] += 1
                self.probe_q.put(path)
        return path

    def _fill(self, path):
        node = self.nodes[path]
        if node["kids"] is None:
            node["kids"] = [self._add_node(path, p, d) for p, d in self._entries(path)]

    def _root_of(self, path):
        """The added folder that holds `path` (the deepest), else the first one."""
        best = ""
        for f in self.folders:
            if (_n(path) == _n(f) or _inside(path, f)) and len(f) > len(best):
                best = f
        return best or self.root_dir

    def remove_selected(self):
        """REMOVE SELECTED: the added folders picked leave the list, with the changes planned in them; nothing on disk changes (owner 2026-12-20)."""
        gone = [f for f in self.folders if any(_n(p) == _n(f) for p in self.sel)]
        if not gone or self.job or self.busy:
            return
        self.folders = [f for f in self.folders if f not in gone]
        for key in [k for k in list(self.changes) if any(_inside(self.src_of.get(k) or k, f) for f in gone)]:
            self.changes.pop(key, None)
        for key in [k for k, it in list(self.plan.items()) if any(_inside(it.get("src") or k, f) for f in gone)]:
            self.plan.pop(key, None)
        self.root_dir = self.folders[0] if self.folders else ""
        self.folder_box.set("; ".join(self.folders))
        self.sel, self.focus = [], None
        log.info("[ORGANIZER] REMOVE SELECTED: %s left the Organize list", ", ".join(gone))
        self._save_opts()
        if self.folders:
            self.reload()
        else:
            self.nodes, self.top, self.rows, self.vals = {}, [], [], {}
            self._count()

    def reload(self):
        if not self.root_dir:
            return
        was_open = {p for p, n in self.nodes.items() if n["open"]}
        self.nodes, self.vals = {}, {}
        if self.only_changes:
            self.top = self._changes_only()
        else:
            # WARNING: owner 2026-12-20: each folder added is a row at the top, opened the first time it shows.
            self.top = [self._add_node("", f, True) for f in self.folders]
            for p in sorted(was_open | self._kept_open, key=len):
                if p in self.nodes and self.nodes[p]["dir"]:
                    self.nodes[p]["open"] = True
                    self._fill(p)
        self.sel = [p for p in self.sel if p in self.nodes]
        self._rows_again()
        self._count()

    def _changes_only(self):
        top = []
        for key in sorted(set(self.changes) | {k for k, i in self.plan.items() if i.get("convert")}):
            src = self.src_of.get(key) or self.plan.get(key, {}).get("src")
            if not src or not os.path.exists(src):
                continue
            chain, d, home = [], os.path.dirname(src), self._root_of(src)
            while _n(d) == _n(home) or _inside(d, home):
                chain.append(d)
                if _n(d) == _n(home):
                    break
                d = os.path.dirname(d)
            parent = ""
            for d in reversed(chain):
                if d not in self.nodes:
                    self._add_node(parent, d, True)
                    self.nodes[d].update(open=d in self._kept_open or d in self._run_opened, kids=[])
                    (top if not parent else self.nodes[parent]["kids"]).append(d)
                parent = d
            if src not in self.nodes:
                self._add_node(parent, src, os.path.isdir(src))
                if os.path.isdir(src):
                    self.nodes[src]["kids"] = None
                (top if not parent else self.nodes[parent]["kids"]).append(src)
        return top

    def _rows_again(self):
        rows = []

        def walk(paths, depth):
            for p in paths:
                rows.append((p, depth))
                n = self.nodes[p]
                if n["dir"] and n["open"]:
                    self._fill(p)
                    walk(n["kids"], depth + 1)
        walk(self.top, 0)
        self.rows = rows

    def _toggle(self, path):
        n = self.nodes.get(path)
        if not n or not n["dir"]:
            return
        n["open"] = not n["open"]
        self._run_opened.discard(path)
        self._keep_open_folders()
        self._rows_again()

    def _keep_open_folders(self):
        """Saves which folders the viewer left open (not the ones a run opened), so the list opens the same way next time."""
        self._kept_open = {p for p, n in self.nodes.items() if n.get("dir") and n.get("open") and p not in self._run_opened}
        self.C.set("organize.open_folders", sorted(self._kept_open))

    def _follow_files(self, srcs):
        """Opens the folders down to the files a run works on now, and closes the folders it opened for files before them that these do not need."""
        need = set()
        for src in srcs:
            home = self._root_of(src)
            d = os.path.dirname(src)
            while home and (_n(d) == _n(home) or _inside(d, home)):
                need.add(_n(d))
                if _n(d) == _n(home):
                    break
                d = os.path.dirname(d)
        closed = False
        for p in list(self._run_opened):
            if _n(p) not in need and p in self.nodes:
                self.nodes[p]["open"] = False
                self._run_opened.discard(p)
                closed = True
        for src in srcs:
            self._reveal(src)
        if closed:
            self._rows_again()

    def _resort(self):
        def again(paths):
            out = self._sorted([(p, self.nodes[p]["dir"]) for p in paths])
            return [p for p, _d in out]
        self.top = again(self.top)
        for n in self.nodes.values():
            if n["kids"]:
                n["kids"] = again(n["kids"])
        self._rows_again()

    def _heading_click(self, col):
        self.sort_col, self.sort_rev = (col, not self.sort_rev) if self.sort_col == col else (col, False)
        self._resort()

    # ========================================================================
    # SECTION: What each row says
    # ========================================================================

    def _values(self, path, is_dir):
        if path in self.vals:
            return self.vals[path]
        will, note = self._will_text(path), self._note(path)
        if is_dir:
            try:
                n = sum(1 for e in os.scandir(path) if not _hidden(e.name))
            except OSError:
                n = 0
            under = _n(path) + os.sep
            k = sum(1 for key in self.plan if key.startswith(under) and self._conv(key))
            out = (will, "", "", "", "", "Folder", "", note or ("%d item%s" % (n, "s" * (n != 1)) + (" | %d to convert" % k if k else "")))
        else:
            try:
                size = _size(os.path.getsize(path))
            except OSError:
                size = ""
            i = self.info.get(_n(path), {})
            cv = self._conv(path)
            res2 = "%sp" % cv["height"] if cv and cv.get("height") else ""
            ext = os.path.splitext(path)[1].lstrip(".").upper() or "File"
            what = {"video": " video", "audio": " audio", "subtitles": " captions"}.get(_kind(path), "")
            type2 = (cv["convert"].upper() + what) if cv and cv.get("convert") else ""
            out = (will, i.get("res", ""), res2, i.get("len", ""), size, ext + what, type2, note)
        self.vals[path] = out
        return out

    def dest_of(self, path):
        key = _n(path)
        if key in self.changes:
            return self.changes[key], True
        d, home = os.path.dirname(path), self._root_of(path)
        while _n(d).startswith(_n(home)) and len(d) > len(home):
            if _n(d) in self.changes:
                return os.path.join(self.changes[_n(d)], os.path.relpath(path, d)), False
            d = os.path.dirname(d)
        return None, False

    def _final(self, path, dest):
        it = self.plan.get(_n(path))
        if dest and it and it.get("convert") and (it.get("height") or self._cv(it)):
            return os.path.splitext(dest)[0] + "." + it["convert"]
        return dest

    def _rel(self, p):
        dt = self._delete_to()
        if dt and _n(p).startswith(_n(dt)):
            return MOVE_TO_DELETE_TEXT if self.keep_originals else DELETE_TEXT
        for base in (self._library(), self._root_of(p)):
            if base and _n(p).startswith(_n(base) + os.sep):
                return os.path.relpath(p, base)
        return p

    def _conv(self, path):
        it = self.plan.get(_n(path))
        if it and it.get("kind") not in ("junk", "dir") and (self._cv(it) or it.get("height")):
            return it
        return None

    @staticmethod
    def _conv_suffix(path, it):
        was = os.path.splitext(path)[1].lower() or "its type"
        return "(converted from %s" % was + (", shrunk to %sp" % it["height"] if it.get("height") else "") + ")"

    def _typed_text(self, path, final):
        if _n(os.path.dirname(final)) == _n(os.path.dirname(path)):
            return os.path.basename(final)
        return self._rel(final)

    def _will_text(self, path):
        live = self.run_state.get(_n(path))
        if live:
            return live
        dest, own = self.dest_of(path)
        cv = self._conv(path)
        if not dest:
            if cv and cv.get("convert"):
                return os.path.splitext(os.path.basename(path))[0] + "." + cv["convert"] + "   " + self._conv_suffix(path, cv)
            if cv:
                return os.path.basename(path) + "   " + self._conv_suffix(path, cv)
            return ""
        text = self._typed_text(path, self._final(path, dest))
        return text + ("" if own else "   (with its folder)") + (("   " + self._conv_suffix(path, cv)) if cv else "")

    def _note(self, path):
        it = self.plan.get(_n(path))
        bits = []
        if it and it.get("kind") == "junk":
            bits.append(it.get("label") or "leftover")
        elif it:
            if it.get("height"):
                bits.append("-> %s | %sp" % (it.get("convert") or "same type", it["height"]))
            elif self._cv(it):
                from tools import retro_tv as RT
                bits.append("-> %s" % it["convert"] + (" (Retro TV can't play it)" if RT.needs_converting(path) else ""))
            if it.get("label") and _n(path) in self.changes and it.get("dest") and _n(self.changes[_n(path)]) == _n(it["dest"]):
                bits.append(it["label"])
        if it and self.steps.get("convert"):
            from tools import convert as V, tidy
            damaged = V.damaged_note(path, tidy._damaged_known)
            if damaged:
                bits.append(damaged)
        if _n(path) in OrganizePage.unknown:
            bits.append("not sure what this is: type its name")
        return " | ".join(bits)

    def _ink(self, path):
        col = M.colours()
        dest, own = self.dest_of(path)
        dt = self._delete_to()
        if _n(path) in self.run_state:
            return col["green"]
        if dest and dt and _n(dest).startswith(_n(dt)):
            return col["red"]
        if own:
            return col["title"]
        if dest:
            return col["ui"]
        if self._conv(path):
            return col["green"]
        return col["text"]

    def _repaint(self, path=None):
        if path:
            path = self.run_iid.get(path, path)
            for p in list(self.vals):
                if p == path or _n(p).startswith(_n(path) + os.sep) or _n(path).startswith(_n(p) + os.sep):
                    self.vals.pop(p, None)
        else:
            self.vals = {}
        self._count()

    # ========================================================================
    # SECTION: Drafts, the status line and the buttons' state
    # ========================================================================

    def _save_draft_soon(self):
        if self.draft_due is None:
            self.draft_due = time.monotonic() + DRAFT_SAVE_S

    def flush_draft(self):
        if not self.root_dir or self.job or self.restoring:
            return
        from tools import tidy
        tidy.save_draft(self.root_dir, self.changes, self.plan, self.src_of, self.folders)

    def _restore_draft(self):
        from tools import tidy
        try:
            d = tidy.load_draft()
            if not d or self.job or tidy.load_pending()[0] or not os.path.isdir(d.get("root") or ""):
                return
            for f in (d.get("folders") or [d["root"]]):
                if os.path.isdir(f) and not any(_n(f) == _n(x) for x in self.folders):
                    self.open_folder(f, by_viewer=False)
            n = 0
            for k, v in (d.get("changes") or {}).items():
                src = (d.get("src_of") or {}).get(k) or k
                if os.path.exists(src):
                    self.changes[k] = v
                    self.src_of[k] = src
                    n += 1
            for k, it in (d.get("plan") or {}).items():
                if os.path.exists(it.get("src") or ""):
                    self.plan[k] = it
                    self.src_of[k] = it["src"]
            self.reload()
            if n:
                M.note("Your %d change%s from last time (not started yet) are back in the Name Changes column." % (n, "s" * (n != 1)))
        except Exception as exc:
            log.error("[ORGANIZER] last time's changes could not be brought back: %s", exc, exc_info=True)
        finally:
            self.restoring = False

    def _say(self, text, pct=None):
        self.status = text or ""
        if pct is not None:
            self.fraction = max(0.0, min(1.0, pct / 100.0))

    def _scan_on(self):
        return bool(self.folders) and not self.busy and not self.job and not self.scanned

    def _scan_selected_on(self):
        return bool(self.folders) and not self.busy and not self.job and bool(self.sel)

    def _tray_running(self):
        """True while another process (the tray) holds the Organize run; looked at every TRAY_LOOK_S, not every frame"""
        now = time.monotonic()
        held, seen_at = getattr(self, "_tray_seen", (False, -TRAY_LOOK_S))
        if now - seen_at >= TRAY_LOOK_S:
            import engine
            held = bool(engine.run_held_elsewhere())
            self._tray_seen = (held, now)
            self._elsewhere_progress = self._progress_elsewhere() if held else None
            try:
                import speed
                _files = speed.files_elsewhere() if held else []
            except Exception as exc:
                log.info("[ORGANIZER] the files the other process works on could not be read: %s", exc)
                _files = []
            if _files != getattr(self, "_elsewhere_files", []):
                self._elsewhere_files = _files
                if _files or self._run_opened:
                    self._follow_files(_files)
            try:
                import speed
                self._elsewhere_words = speed.message_elsewhere() if held else ""
            except Exception as exc:
                log.info("[ORGANIZER] the other process's words could not be read: %s", exc)
                self._elsewhere_words = ""
        return held

    def _progress_elsewhere(self):
        """How much of the Organize run another process carries out is done (0..1, from its word in logs/temp/organizer_state.json), or None when it has not said."""
        try:
            import speed
            _working, progress = speed.run_elsewhere()
        except Exception as exc:
            log.info("[ORGANIZER] the other process's progress could not be read: %s", exc)
            return None
        return progress

    def _start_on(self):
        return bool(self.root_dir) and not self.busy and not self.job and not self._tray_running() and (
            bool(self.changes) or any(self._cv(i) or i.get("height") for i in self.plan.values()))

    def _needs_scan(self):
        self.scanned = False

    def _count(self):
        self._save_draft_soon()
        moves = len(self.changes)
        conv = sum(1 for i in self.plan.values() if self._cv(i) or i.get("height"))
        if self.busy:
            return
        if moves or conv:
            self._say("%d change%s" % (moves, "s" * (moves != 1)) + (", %d to convert" % conv if conv else "") +
                      ". Change anything in the Name Changes column (double-click), then press START.")

    def _locked(self, say=True):
        if self.job:
            if say:
                self._say("A task is running: you can look around, but changes wait until it's done (or press REFRESH to stop it).")
            return True
        return False

    # ========================================================================
    # SECTION: Resolution and length, read on a thread
    # ========================================================================

    def _prober(self):
        from tools import convert as V, media as MD
        while True:
            if self.probe_q.empty():
                # WARNING: owner 2026-12-25 ("stop scans is greyed out while scans are running"): the reading of the files' length and resolution is a scan: STOP SCANS, the load bar and the tray's Media Organizer label show it while it runs.
                self.probe_counts["queued"] = self.probe_counts["done"] = 0
                jobs_side(False)
            path = self.probe_q.get()
            jobs_side(True)
            while self.job:
                time.sleep(_wait_s("WAIT_ORGANIZER_ORGANIZE_PROBER_SLEEP_2", 0.5))
            key = _n(path)
            self.probe_counts["done"] += 1
            if key in self.info:
                continue
            try:
                st = os.stat(path)
                ck = "vinfo:%s|%d|%d" % (path.lower(), st.st_size, int(st.st_mtime))
                c = MD.cache()
                hit = c.get(ck)
                if hit is None:
                    i = V.probe(path)
                    hit = {"res": "%sp" % i["height"] if i.get("height") else "", "len": _len(i.get("duration"))}
                    c[ck] = hit
                    if self.probe_q.empty():
                        MD.save_cache()
            except Exception as exc:
                log.debug("[ORGANIZER] file info of %s: %s", path, exc)
                hit = {"res": "", "len": ""}
            self.info[key] = hit
            M.post(lambda p=path: self.vals.pop(p, None))
            time.sleep(_wait_s("WAIT_ORGANIZER_ORGANIZE_PROBER_SLEEP", 0.01))

    # ========================================================================
    # SECTION: SCAN (the Organizer's suggestions)
    # ========================================================================

    def suggest_selected(self):
        """SCAN SELECTED: SCAN for only the folders and files picked in the list."""
        if self.sel:
            self.suggest(scopes=list(self.sel))

    def suggest(self, scopes=None):
        """SCAN (SCAN ALL): every folder added; with scopes (SCAN SELECTED), only those folders and files."""
        # WARNING: owner 2026-12-20 ("the organzizer needs a scan selected, scan all, button combo instead of just one scan button").
        if not self.folders or self.busy:
            return
        if not any(self.steps.values()):
            self._say("Nothing is switched on. Click RENAME, CONVERT, SORT or CLEAN UP above, answer its questions, then press SCAN.")
            return
        from tools import tidy, convert as V
        C = self.C
        conv = self._converting()
        o = dict(tidy.OPTIONS, genres=False, video_to_mp4=conv, music_to_mp3=conv,
                 convert_which=self.conv_which if conv else "off", duplicates=self.dups and (self.steps["sort"] or self.steps["rename"]),
                 layout="sorted" if self.steps["sort"] else "in_place", rename=self.steps["rename"], sort=self.steps["sort"],
                 sort_movies=C.get("media.sort_movies"), sort_tv=C.get("media.sort_tv"), sort_music_genre=C.get("media.sort_music_genre"),
                 movie_folders=C.get("media.movie_folders"), video_to=C.get("media.video_to") or "mp4", music_to=C.get("media.music_to") or "mp3",
                 cleanup=({k: bool(C.get("cleanup." + k, False)) for k in ("images", "captions", "metadata", "text", "duplicates")} if self.steps["cleanup"] else None),
                 recycle=True, library=self._library(), height=V.height_of(self.size_v) if (self.size_v and conv) else None,
                 delete_to=self._delete_to())
        self.busy, self.fraction = True, None
        jobs_side(True, "organize scan")
        # WARNING: each folder looked at (a file picked: its own folder, its suggestions only); what is under a folder already looked at is not looked at again.
        looks, only = [], {}
        for path in (scopes if scopes else list(self.folders)):
            where = path if os.path.isdir(path) else os.path.dirname(path)
            if not os.path.isdir(path):
                only.setdefault(_n(where), set()).add(_n(path))
            looks.append(where)
        looks = [w for w in dict.fromkeys(looks) if not any(_inside(w, x) for x in looks if _n(x) != _n(w) and _n(x) not in only)]
        whole = {_n(w) for w in looks if _n(w) not in only}
        log.info("[ORGANIZER] SCAN %s: %s", "SELECTED" if scopes else "ALL", "; ".join(looks))
        self._say("Looking at every video and song in %s... (a big folder takes a few minutes; you can keep working)" % ("the %d folders" % len(looks) if len(looks) > 1 else "the folder"))

        self._scan_stop = False

        def progress(text, pct):
            if self._scan_stop:
                raise ScanStopped("STOP SCANS was pressed")
            self.latest["step"] = (text, pct)

        def work():
            p, err = None, None
            try:
                for where in looks:
                    one = tidy.plan(where, o, progress)
                    if _n(where) in only and _n(where) not in whole:
                        keep = only[_n(where)]
                        one["items"] = [it for it in one["items"] if _n(it["src"]) in keep]
                        one["unknown"] = [u for u in one["unknown"] if _n(u) in keep]
                    p = one if p is None else _merge_plans(p, one)
            except ScanStopped as exc:
                log.info("[ORGANIZER] SCAN stopped: %s", exc)
                p, err = None, exc
            except Exception as exc:
                log.error("[ORGANIZER] SCAN failed: %s", exc, exc_info=True)
                p, err = None, exc
            M.post(lambda: self._got_plan(p, err, (looks, only) if scopes else None))
        job_manager.thread("OrganizerScan", work, lane="organizer", loop=True).start()

    def _got_plan(self, p, err, scope=None):
        self.busy = False
        jobs_side(False, "organize scan")
        self.latest.pop("step", None)
        self.scanned = bool(p) and not err
        if isinstance(err, ScanStopped):
            self._say("SCAN stopped. Press SCAN to look again.")
            self._count()
            return
        if err or not p:
            self._say("The suggestions didn't work: %s" % err)
            self._count()
            return
        log.info("[ORGANIZER] SCAN ready: %d items, %d unknown", len(p["items"]), len(p["unknown"]))
        mine = {k for k in self.changes if k not in self.plan} | (self.named & set(self.changes))
        manual = {k: v for k, v in self.plan.items() if v.get("manual")}
        if scope is None:
            self.plan.clear()
        else:
            # WARNING: SCAN SELECTED replaces the suggestions only of what it looked at; the rest stay.
            looks, only = scope

            def looked(path):
                n = _n(path)
                return any((n in only[_n(w)]) if _n(w) in only else (n == _n(w) or _inside(n, w)) for w in looks)
            for key in [k for k, it in self.plan.items() if looked(it.get("src") or k)]:
                self.plan.pop(key, None)
                if key in self.changes and key not in mine:
                    self.changes.pop(key, None)
        OrganizePage.unknown = {_n(u) for u in p["unknown"]} | (set() if scope is None else set(OrganizePage.unknown))
        same = 0
        for it in p["items"]:
            key = _n(it["src"])
            self.plan[key] = it
            self.src_of[key] = it["src"]
            if key in mine:
                continue
            if it.get("kind") == "junk":
                self.changes[key] = self._delete_path(it["src"])
                continue
            if it.get("dest") and _n(it["dest"]) != key:
                self.changes[key] = it["dest"]
            elif not (self._cv(it) or it.get("height")):
                same += 1
        for k, v in manual.items():
            self.plan[k] = dict(self.plan[k], convert=v["convert"], manual=True) if k in self.plan else v
        self.reload()
        cleaned = sum(1 for it in p["items"] if it.get("cleanup"))
        clean_keys = {_n(it["src"]) for it in p["items"] if it.get("cleanup")}
        n = sum(1 for k in self.changes if k not in clean_keys or k in mine)
        from tools import tidy
        self.convert_note = tidy.convert_note(p.get("convert_info")) if self._converting() else ""
        if self.convert_note:
            M.note(self.convert_note)
        ci = p.get("convert_info") or {}
        conv_n = ci.get("converting", 0) if self._converting() else 0
        kept = sum(1 for it in p["items"] if it.get("kept"))
        if kept:
            conv = sum(1 for it in p["items"] if it.get("kept") and it.get("convert"))
            M.note("%d file%s keep their names (renaming is off or you left them alone)" % (kept, "s" * (kept != 1))
                   + ("; %d will be converted and replace the original." % conv if conv else "."))
        self._say("%d rename or move suggestion%s" % (n, "s" * (n != 1)) + (", %d to clean up" % cleaned if cleaned else "")
                  + (", %d to convert" % conv_n if self._converting() else "") + (", %d already right" % same if same else "")
                  + (", %d the Organizer couldn't name (type them yourself)" % len(p["unknown"]) if p["unknown"] else "")
                  + (". " + self.convert_note if self.convert_note else ". Change anything in the Name Changes column (double-click), then press START."), 0)
        if p.get("report"):
            M.note("What's missing or worth knowing:\n" + "\n".join(p["report"])[:3000])

    # ========================================================================
    # SECTION: Your edits
    # ========================================================================

    def edit(self, path, first=None):
        if not path or path not in self.nodes or self._locked():
            return
        self._close_editor()
        dest, _ = self.dest_of(path)
        was = self._typed_text(path, self._final(path, dest)) if dest else os.path.basename(path)
        box = M.TextBox(on_enter=lambda _t: self._close_editor(), on_tab=lambda step: self._editor_tab(path, step))
        box.set(was if first is None else first)
        self.editing = (path, box, was)
        self._see(path)
        box.focus()

    def _editor_tab(self, path, step):
        if step is None:
            self.editing = None
            return
        self._close_editor(offer=False)
        rows = [p for p, _d in self.rows]
        if path in rows:
            k = rows.index(path) + step
            if 0 <= k < len(rows):
                self.sel, self.focus = [rows[k]], rows[k]
                self.edit(rows[k])

    def _close_editor(self, offer=True):
        """The Name Changes box closes and keeps what was typed (an empty box or the same name changes nothing)."""
        ed, self.editing = self.editing, None
        if ed is None:
            return
        path, box, was = ed
        if M._menu["focus"] is box:
            M._menu["focus"] = None
        val = box.text
        if val.strip() and val.strip() != was:
            self._set_typed(path, val, offer)

    def _parse_typed(self, src, text):
        text = (text or "").strip().strip('"')
        if not text:
            return None
        if text in (DELETE_TEXT, MOVE_TO_DELETE_TEXT):
            return self._delete_path(src)
        cur, _ = self.dest_of(src)
        if os.path.isabs(text):
            new = text
        elif "\\" in text or "/" in text:
            new = os.path.join(self._library(), text)
        else:
            new = os.path.join(os.path.dirname(cur or src), text)
        new = os.path.normpath(new)
        if not os.path.isdir(src) and not os.path.splitext(new)[1]:
            new += os.path.splitext(src)[1]
        it = self.plan.get(_n(src))
        if it and it.get("convert") and os.path.splitext(new)[1].lower() == "." + it["convert"]:
            new = os.path.splitext(new)[0] + os.path.splitext(src)[1]
        return new

    def _learn_name(self, src, new):
        from tools import media as MD
        base = os.path.splitext(os.path.basename(new or ""))[0]
        m = re.match(r"(.+?)\s+S\d{1,2}E\d", base, re.I)
        try:
            p = MD.parse(src)
        except Exception as exc:
            M._carried("organizer_organize._learn_name", exc)
            p = None
        if m:
            # WARNING: Wine test 2026-12-18: "The Simpsons - S01E04" taught the show name "The Simpsons -", and the scan then looked up the wrong show; the separator before the episode code is not part of the name.
            typed = m.group(1).strip(" -_.:")
        elif p and p.get("kind") == "movie" and _kind(src) == "video":
            typed = re.sub(r"(?:\s*\[[^\]]*\])+$", "", base).strip()
            typed = re.sub(r"\s*\((?:19|20)\d{2}\)$", "", typed).strip()
        else:
            return
        theirs = ((p or {}).get("title") or MD.show_folder(src) or "").strip().lower()
        if theirs and typed and typed.lower() != theirs:
            mine = dict(self.C.get("media.my_names") or {})
            mine[theirs] = typed
            self.C.set("media.my_names", mine)

    def _set_typed(self, src, text, offer=True):
        new = self._parse_typed(src, text)
        if new and not os.path.isdir(src):
            self._learn_name(src, new)
            self.named.add(_n(src))
        self.set_change(src, new)
        if new and not os.path.isdir(src):
            self._offer_same_way(src, new, ask=offer)
        if offer and new and os.path.isdir(src):
            self._offer_folders_same_way(src, new)

    def set_change(self, src, new, follow=True):
        key = _n(src)
        self.src_of[key] = src
        if not new or _n(new) == key:
            self.changes.pop(key, None)
        else:
            self.changes[key] = new
        if follow and _kind(src) in ("video", "audio"):
            self._companions_follow(src, new)
        self._repaint(src)

    def _companions_follow(self, src, new):
        stem, d = os.path.splitext(os.path.basename(src))[0], os.path.dirname(src)
        try:
            names = os.listdir(d)
        except OSError as exc:
            M._carried("organizer_organize._companions_follow", exc)
            return
        for nm in names:
            p = os.path.join(d, nm)
            if _n(p) == _n(src) or not nm.lower().startswith(stem.lower()) or _kind(p) in ("video", "audio") or os.path.isdir(p):
                continue
            if os.path.splitext(nm)[1].lower() not in {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".jpg", ".jpeg", ".png", ".nfo"}:
                continue
            if not new:
                self.set_change(p, None, follow=False)
                continue
            self.set_change(p, os.path.join(os.path.dirname(new), os.path.splitext(os.path.basename(new))[0] + nm[len(stem):]), follow=False)

    def _delete_path(self, src):
        dt = self._delete_to() or os.path.join(self.root_dir, "Delete")
        base = os.path.dirname(self._root_of(src))
        return os.path.join(dt, os.path.relpath(src, base) if _n(src).startswith(_n(base)) else os.path.basename(src))

    def _set_keep_originals(self, keep):
        """The "Keep deleted files here" switch; the rows' Will words follow it at once (MOVE_TO_DELETE_TEXT or DELETE_TEXT)."""
        self.keep_originals = bool(keep)
        self._save_opts()
        self.vals.clear()

    def _to_delete(self, paths):
        if self._locked():
            return
        for p in paths:
            self.set_change(p, self._delete_path(p))

    # ========================================================================
    # SECTION: Rename one, the others the same way
    # ========================================================================

    def _offer_same_way(self, src, new, ask=True):
        from tools import rename_like as R, learn_names as LN, in_place as IP, media as MD
        pat = R.pattern_of(src, new)
        if not pat:
            return
        here = os.path.dirname(src)

        def candidates(folder, deep):
            out = []
            for d, _dirs, files in os.walk(folder):
                for f in sorted(files):
                    p = os.path.join(d, f)
                    if _n(p) == _n(src) or _kind(p) != "video" or _n(p) in self.named:
                        continue
                    out.append(p)
                if not deep:
                    break
            return out
        show_dir = os.path.dirname(here) if IP.season_of(os.path.basename(here)) else here
        home = self._root_of(src)
        if IP.is_category(show_dir) or _n(show_dir) == _n(home):
            show_dir = here
        mine = IP._norm(IP.clean_show(os.path.basename(show_dir)))
        # WARNING: Wine test 2026-12-18: in the library's own folder (Videos) every loose file "was in the show's folder", and Futurama was offered "THE_SIMPSONS_S1E1.mkv"; a folder's name says the show only when it is a show's own folder.
        folder_is_show = not (IP.is_category(show_dir) or _n(show_dir) == _n(home))
        own_show = R.show_in(new) or (MD.parse(src) or {}).get("title") or ""

        def same_show(p):
            t = (MD.parse(p) or {}).get("title") or ""
            if not folder_is_show:
                return bool(t) and bool(own_show) and IP._like(t, own_show)
            return not t or IP._like(t, os.path.basename(show_dir)) or IP._like(t, own_show) or \
                IP._norm(IP.clean_show(os.path.basename(os.path.dirname(p)))).startswith(mine)
        near = [p for p in candidates(here, False) if same_show(p)]
        whole = ([p for p in candidates(show_dir, True) if same_show(p)]
                 if _n(show_dir).startswith(_n(home)) and _n(show_dir) != _n(home) and _n(show_dir) != _n(here) else [])
        if not near and not whole:
            return

        def title_for(p):
            it = self.plan.get(_n(p))
            return (R.title_in(it["dest"]) if it and it.get("dest") else None) or R.title_in(p)
        learner = self.learners.setdefault(_n(show_dir), LN.Learner())
        learner.teach(src, new)
        if not ask:
            return

        def plan_for(paths):
            out = []
            fresh, left = learner.propose_all(paths, {p: title_for(p) for p in paths})
            out += [(p, os.path.normpath(nm)) for p, nm, _ in fresh]
            for p in [p for p, _ in left if R.code_of(p)]:
                nm = R.rename_like(pat, p, title_for(p))
                if not nm:
                    continue
                if not os.path.isabs(nm):
                    nm = os.path.join(os.path.dirname(p), nm)
                out.append((p, os.path.normpath(nm)))
            return [(p, nm) for p, nm in out if _n(self.changes.get(_n(p)) or "") != _n(nm)]
        a, b = plan_for(near), plan_for(whole)
        if not a and not b:
            return
        seen = learner.count()

        def go(items):
            for p, nm in items:
                self.set_change(p, nm)
            self._say("Renamed %d more the same way. Check them in the Name Changes column, then press START." % len(items))
        buttons = []
        if b and len(b) > len(a):
            buttons.append(("WHOLE SHOW (%d)" % len(b), lambda: go(b), "go"))
        if a:
            buttons.append(("THIS FOLDER (%d)" % len(a), lambda: go(a), "go" if not (b and len(b) > len(a)) else "button"))
        buttons.append(("JUST THIS ONE", None, "button"))
        M.sheet("RENAME THE OTHERS THE SAME WAY?",
                "You named it:  %s\n" % os.path.basename(new) + ("Learned from your %d renames of this show. " % seen if seen > 1 else "")
                + "The others can follow the same pattern, each with its own season and episode number (and its own title when it's known):",
                pairs=[(os.path.basename(p), os.path.basename(nm)) for p, nm in (b or a)], buttons=buttons, wide=True)

    def _offer_folders_same_way(self, src, new):
        from tools import rename_like as R
        pat = R.folder_pattern(os.path.basename(src), os.path.basename(new))
        if not pat:
            return
        parent = os.path.dirname(src)
        try:
            sibs = sorted((e.path for e in os.scandir(parent) if e.is_dir() and _n(e.path) != _n(src)), key=lambda p: natural(os.path.basename(p)))
        except OSError as exc:
            M._carried("organizer_organize._offer_folders_same_way", exc)
            return
        todo = []
        for p in sibs:
            nn = R.folder_rename_like(pat, os.path.basename(p))
            if nn and nn != os.path.basename(p) and _n(p) not in self.changes:
                todo.append((p, os.path.join(os.path.dirname(new), nn)))
        if not todo:
            return

        def go():
            for p, nm in todo:
                self.set_change(p, nm)
            self._say("Renamed %d more folder%s the same way. Check them, then press START." % (len(todo), "s" * (len(todo) != 1)))
        M.sheet("RENAME THE OTHER FOLDERS THE SAME WAY?",
                "You named it:  %s\nThe other folders here can follow the same pattern, each keeping its own number:" % os.path.basename(new),
                pairs=[(os.path.basename(p), os.path.basename(nm)) for p, nm in todo],
                buttons=[("RENAME ALL %d" % len(todo), go, "go"), ("JUST THIS ONE", None, "button")], wide=True)

    # ========================================================================
    # SECTION: New folder, the right-click menu, Convert to
    # ========================================================================

    def _target_folder(self, path):
        if not path:
            return self.root_dir
        return path if os.path.isdir(path) else os.path.dirname(path)

    def _new_folder(self):
        where = self._target_folder(self.focus)
        box = M.TextBox(in_sheet=True)
        box.set("New folder")

        def made():
            name = box.text.strip()
            if not name:
                return
            d = os.path.join(where, name)
            try:
                os.makedirs(d, exist_ok=True)
                self.made_dirs.add(d)
            except OSError as exc:
                self._say("Couldn't make %s: %s" % (d, exc.strerror or exc))
                return
            if _n(where) != _n(self.root_dir) and where in self.nodes:
                self.nodes[where]["open"] = True
                self.nodes[where]["kids"] = None
            self.reload()
            if d in self.nodes:
                self.sel, self.focus = [d], d
                self._see(d)
            self._say("Made %s. Drag files onto it, or type a path ending in %s in their Name Changes." % (name, name))
        box.on_enter = lambda _t: (M.close_sheet(), made())
        M.sheet("NEW FOLDER", "A new folder inside %s:" % where, box=box, buttons=[("MAKE IT", made, "go"), ("CANCEL", None, "danger")])

    def _media_under(self, paths, cap=5000):
        out = []
        for i in paths:
            if os.path.isdir(i):
                for dp, dn, fn in os.walk(i):
                    dn[:] = [d for d in dn if not _hidden(d)]
                    out += [os.path.join(dp, f) for f in fn if not _hidden(f) and _kind(f) in ("video", "audio")]
                    if len(out) >= cap:
                        return out
            elif _kind(i) in ("video", "audio"):
                out.append(i)
        return out

    def _context(self, pos, path):
        if self._locked():
            return
        if path not in self.sel:
            self.sel, self.focus = [path], path
        sel = list(self.sel)
        from tools import tidy
        items = [("RENAME / MOVE...", lambda: self.edit(path)),
                 (DELETE_MENU, lambda: self._to_delete(sel)),
                 ("KEEP AS IT IS", lambda: [self.set_change(i, None) for i in sel])]
        if all(tidy.kept_by_you(i) for i in sel):
            items.append(("STOP LEAVING ALONE", lambda: self._leave_alone(sel, False)))
        else:
            items.append(("LEAVE ALONE (NEVER RENAME OR MOVE)", lambda: self._leave_alone(sel, True)))
        if any(_n(i) in self.plan and self.plan[_n(i)].get("dest") for i in sel):
            items.append(("USE THE ORGANIZER'S SUGGESTION", lambda: [self.set_change(i, self.plan[_n(i)]["dest"]) for i in sel if _n(i) in self.plan]))
        if not os.path.isdir(path):
            dest, _ = self.dest_of(path)
            if dest:
                items.append(("RENAME THE OTHERS THE SAME WAY...", lambda: self._offer_same_way(path, dest)))
        kinds = {_kind(f) for f in self._media_under(sel, cap=200)}
        if kinds:
            sub = []
            for k, exts in (("video", VIDEO_TYPES), ("audio", AUDIO_TYPES)):
                if k not in kinds:
                    continue
                if len(kinds) > 1:
                    sub.append(("VIDEOS:" if k == "video" else "SONGS:", None))
                for x in exts:
                    sub.append((x.upper() + ("  (PLAYS ON RETRO TV)" if x in ("mp4", "mp3") else ""), lambda x=x: self._convert_to(sel, x)))
            if any(self._conv(i) for i in self._media_under(sel)):
                sub.append(("DON'T CONVERT", lambda: self._convert_to(sel, None)))
            items.append(("CONVERT TO  >", sub))
        items.append(("NEW FOLDER HERE...", self._new_folder))
        self.ctx = {"pos": pos, "items": items, "sub": None, "rects": []}

    def _convert_to(self, paths, ext):
        kind = None if not ext else ("video" if ext in VIDEO_TYPES else "audio")
        files = [f for f in self._media_under(paths) if kind is None or _kind(f) == kind]
        if ext:
            files = [f for f in files if os.path.splitext(f)[1].lower().lstrip(".") != ext]
        if not files:
            self._say("Nothing to convert there: " + ("they're all " + ext.upper() + " already." if ext else "none of them were set to convert."))
            return
        self._set_convert(files, ext)
        loose = [i for i in paths if not os.path.isdir(i)]
        if not ext or not loose:
            return
        chosen = {_n(f) for f in files}
        folders = {os.path.dirname(i) for i in loose}

        def others(deep):
            out = []
            for d in folders:
                for f in (self._media_under([d]) if deep else [os.path.join(d, nm) for nm in os.listdir(d) if _kind(nm) == kind]):
                    if _n(f) not in chosen and _kind(f) == kind and os.path.splitext(f)[1].lower().lstrip(".") != ext and f not in out:
                        out.append(f)
            return out
        near, deep = others(False), others(True)
        if not (near or deep):
            return
        where = os.path.basename(next(iter(folders))) if len(folders) == 1 else "these folders"
        more = len(deep) - len(near)
        buttons = []
        if near:
            buttons.append(("ONLY THIS FOLDER'S OWN FILES (%d)" % len(near), lambda: self._set_convert(near, ext), "go"))
        if len(deep) > len(near):
            buttons.append(("PLUS ITS SUBFOLDERS (%d IN ALL)" % len(deep), lambda: self._set_convert(deep, ext), "go" if not near else "button"))
        buttons.append(("JUST THE ONES I PICKED", None, "button"))
        M.sheet("CONVERT THE OTHERS TOO?",
                "%d will be converted to %s.\n%d more %sn't %s right in \"%s\"." % (len(files), ext.upper(), len(near), "is" if len(near) == 1 else "are", ext.upper(), where)
                + ("\n%d more %s inside folders within it (its subfolders)." % (more, "is" if more == 1 else "are") if more > 0 else ""),
                buttons=buttons, wide=True)

    def _set_convert(self, files, ext):
        if self._locked():
            return
        for f in files:
            key = _n(f)
            self.src_of[key] = f
            if ext:
                self.plan[key] = dict(self.plan.get(key) or {"src": f, "kind": "other", "label": os.path.basename(f), "dest": f}, convert=ext, manual=True)
            else:
                it = self.plan.get(key)
                if it and it.get("manual"):
                    self.plan.pop(key)
                elif it:
                    it.update(convert=None, height=None)
        self._repaint()
        self._say(("%d will be converted to %s" % (len(files), ext.upper()) if ext else "%d won't be converted" % len(files))
                  + ". Check the Res. Changes and Type Changes columns, then press START.")

    def _leave_alone(self, paths, on=True):
        cur = [c for c in (self.C.get("media.leave_alone") or []) if c]
        for i in paths:
            cur = [c for c in cur if _n(c) != _n(i)]
            if on:
                cur.append(i)
        self.C.set("media.leave_alone", cur)
        keep = {_n(i) for i in paths}
        if on:
            for k in list(self.changes):
                if any(k == nn or k.startswith(nn + os.sep) for nn in keep):
                    self.changes.pop(k, None)
        self._say("%d item%s " % (len(paths), "s" * (len(paths) != 1)) + ("will be left alone: never renamed or moved." if on else "no longer left alone."))
        self.reload()

    def _undo(self):
        from tools import organize as O

        def work():
            msg = O.undo_last_organize()
            M.post(lambda: (self._say(msg), M.note(msg), self.reload()))
        job_manager.thread("OrganizerUndo", work, lane="organizer", loop=True).start()

    # ========================================================================
    # SECTION: REFRESH
    # ========================================================================

    def refresh_all(self):
        running = bool(self.job) or self.busy
        M.sheet("REFRESH EVERYTHING?", "Start again from nothing? " + ("The running task stops and its half-made copy is deleted (the original stays). " if running else "")
                + "The changes you prepared, the Folder and Delete folder, and the step switches are cleared. Files already moved or converted stay as they are.",
                buttons=[("YES, REFRESH", self._refresh_now, "danger"), ("NO", None, "button")])

    def _refresh_now(self):
        import jobs
        from tools import tidy
        j, self.job = self.job, None
        for job in jobs.recent(50):
            if job.status in ("waiting", "running"):
                jobs.cancel(job.id)
        try:
            p = json.load(open(tidy.pending_path(), encoding="utf-8")) if os.path.exists(tidy.pending_path()) else None
        except (OSError, ValueError) as exc:
            M._carried("organizer_organize._refresh_now: the unfinished run's list", exc)
            p = None
        if j and p:
            jobs.wait(j, 8)
            tidy.discard_partials(p)
        tidy.clear_pending()
        tidy.clear_draft()
        tidy.clear_stop()
        self.restoring = False
        self.changes.clear()
        self.plan.clear()
        self.src_of.clear()
        self.named.clear()
        OrganizePage.unknown = set()
        self.info.clear()
        self.busy, self.root_dir, self.del_auto, self.library = False, "", "", ""
        jobs_side(False, "organize scan")
        # WARNING: owner 2026-12-26 ("stop opening all my folders when i open the organizer. they should start closed and remember what i left after opening ... ive fixed this to many times"): no folder opens by itself; the ones the viewer left open are kept in the settings (organize.open_folders) and open again next time; the ones a run opened to show its file (_run_opened) are its own, never kept, and closed again when it moves on.
        self.folders = []
        self._kept_open = set(self.C.get("organize.open_folders") or [])
        self._run_opened = set()
        self.folder_box.set("")
        self.del_box.set("")
        for k in self.steps:
            self.steps[k] = False
        self.C.set("media.rename", False)
        self.C.set("media.sort", False)
        self.layout_v = "in_place"
        self.nodes, self.top, self.rows, self.vals, self.sel = {}, [], [], {}, []
        self.scanned = False
        self._save_opts()
        self._say("Refreshed. Pick a folder with OPEN to begin.", 0)

    # ========================================================================
    # SECTION: START
    # ========================================================================

    def build(self):
        from tools import tidy, convert as V
        moves, folders = {}, []
        for key, new in self.changes.items():
            src = self.src_of.get(key) or (self.plan.get(key) or {}).get("src")
            if not src or not os.path.exists(src):
                continue
            if os.path.isdir(src):
                folders.append((src, new))
            else:
                moves[key] = (src, new)
        dt = self._delete_to()

        def _deleting(dest):
            # WARNING: owner 2026-12-26 ("when i tell it to delete something with the save to delete folder turned off, it should delete it. not put it in the folder anyways"): a row sent to the delete folder (right-click SEND TO THE DELETE FOLDER, the Delete key, or typed) is a delete; with "Keep deleted files here" off the run deletes it for good, as it does the clean-up items, instead of moving it into the folder.
            return bool(dt and dest and _n(dest).startswith(_n(dt)) and not self.keep_originals)

        items = [dict({"src": a, "dest": b, "kind": "dir", "label": os.path.basename(b)}, **({"cleanup": True} if (self.plan.get(_n(a)) or {}).get("cleanup") or _deleting(b) else {}))
                 for a, b in sorted(folders, key=lambda f: len(f[0]))]
        for key, (src, dest) in moves.items():
            it = dict(self.plan.get(key) or {"kind": "other", "label": os.path.basename(src)})
            it.update(src=src, dest=dest)
            if dt and _n(dest).startswith(_n(dt)):
                it.update(convert=None, height=None, kind="other")
                if _deleting(dest):
                    it["cleanup"] = True
            elif not self._cv(it) and not it.get("height"):
                it["convert"] = None
            items.append(it)
        for key, it in self.plan.items():
            if key in moves or not os.path.exists(it["src"]):
                continue
            if self._cv(it) or it.get("height"):
                items.append(dict(it, dest=it["src"]))
        o = dict(tidy.OPTIONS, recycle=True, delete_to=dt, originals="move" if self.keep_originals else "delete",
                 height=V.height_of(self.size_v) if self.size_v else None)
        return {"id": time.strftime("%Y%m%d-%H%M%S"), "root": self.root_dir, "roots": list(self.folders), "library": self._library(),
                "opts": o, "items": items, "unknown": [], "notes": [], "report": []}

    def do_it(self):
        if self.job:
            self._say("It's already being done: watch the progress here.")
            return
        if not self.root_dir:
            self._say("Open a folder first (OPEN), then SCAN or type new names, then START.")
            return
        if self.busy:
            self._say("START waits for the suggestions to finish. Then press START again.")
            return
        self._close_editor()
        p = self.build()
        if not p["items"]:
            self._say("Nothing to do yet: the Name Changes column is empty. Press SCAN, or double-click a row and type what it should be (or drag it onto a folder), then press START.")
            return
        p["keep_dirs"] = sorted(self.made_dirs)
        conv = sum(1 for i in p["items"] if i.get("convert"))
        clean = sum(1 for i in p["items"] if i.get("cleanup"))
        if conv or clean:
            what = "moved to the delete folder" if self.keep_originals else "deleted"
            lines = []
            if conv:
                lines.append("%d file%s will be converted. Any file converted will be %s after the new copy is confirmed good." % (conv, "s" * (conv != 1), what))
            if clean:
                lines.append("%d clean-up item%s (pictures, captions, metadata, text files) will be %s." % (clean, "s" * (clean != 1), what))
            M.sheet("PROCEED?", "\n\n".join(lines), buttons=[("YES, PROCEED", lambda: self._launch(p), "go"), ("NO", None, "danger")])
            return
        self._launch(p)

    def _launch(self, p):
        import engine
        import jobs
        from tools import tidy
        if not engine.claim_run():
            self._say(TRAY_RUN_TEXT)
            return
        root = p.get("root") or self.root_dir
        log.info("[ORGANIZER] START: %d items in %s", len(p["items"]), root)
        tidy.clear_stop()
        tidy.save_pending(p)
        tidy.clear_draft()
        self.busy = True
        n = len(p["items"])
        conv = sum(1 for i in p["items"] if i.get("convert"))
        self.start_conv, self.start_bar, self.n_items = conv, 1.0, n
        self._say("Doing it: %d item%s" % (n, "s" * (n != 1)) + (", %d converted (each copy checked before its original is deleted)" % conv if conv else "") + "...", 1)

        def run(job):
            try:
                return tidy.run(p, job)
            finally:
                engine.release_run()
        self.job = jobs.submit("Organize %s" % (os.path.basename(root) or root), run, kind="tidy", now=not conv)
        self.progress_due = time.monotonic() + PROGRESS_LOOK_S

    def _adopt_running_job(self):
        """An Organize run already going in this process (the menu was closed and opened again) is shown again."""
        import jobs
        for j in jobs.recent(50):
            if j.kind == "tidy" and j.status in ("waiting", "running"):
                self.job, self.busy = j, True
                self.progress_due = time.monotonic()
                return

    def _progress(self):
        j = self.job
        if not j or j.status not in ("running", "waiting"):
            return
        if j.status == "waiting":
            self._say("Waiting for a conversion that's already running to finish, then it starts...")
        else:
            msg = j.message or ""
            self._mark_running(j, msg)
            if msg.startswith("converting"):
                sp = getattr(j, "speed", None)
                fp = getattr(j, "file_pct", None) or 0.0
                _name, _, rest = msg[len("converting "):].partition(" \u00b7 ")
                m = re.match(r"\s*(\d+) of (\d+)", rest)
                overall = ((int(m.group(1)) - 1 + fp / 100.0) / max(1, int(m.group(2))) * 100) if m else j.percent
                if m and "about" not in rest and getattr(j, "file_started", None) and fp >= 3:
                    each = (time.time() - j.file_started) / (fp / 100.0)
                    left = each * (int(m.group(2)) - int(m.group(1)) + 1 - fp / 100.0)
                    from tools import tidy as _t
                    rest += _t._time_left([each], 1).rsplit(", about", 1)[0] + ", about %s left (a first guess)" % _span(left)
                if getattr(j, "overall", None) is not None:
                    overall = j.overall
                overall = self.start_bar = max(overall, self.start_bar, 1.0)
                self._say("Renames done. Converting: %.0f%% of all the conversions | %s" % (overall, rest)
                          + (" | %d at once" % len(j.active) if len(getattr(j, "active", None) or []) > 1 else "")
                          + (" | %.0fx real time" % sp if sp and sp >= 1 else ""), overall)
            else:
                bar = 1.0 if self.start_conv else max(j.percent, self.start_bar, 1.0)
                self.start_bar = bar
                self._say("Doing it... %.0f%% of %d item%s   now: %s" % (j.percent, self.n_items, "s" * (self.n_items != 1), msg), bar)
        self.progress_due = time.monotonic() + PROGRESS_LOOK_S

    def _reveal(self, src):
        """The folders down to this file are opened in the list; its row, or None."""
        key = _n(src)
        if key in self.run_iid and self.run_iid[key] in self.nodes:
            return self.run_iid[key]
        home = self._root_of(src)
        if not home or not _inside(src, home) or home not in self.nodes:
            return None
        parent, here = home, None
        for part in [x for x in os.path.relpath(src, home).split(os.sep) if x]:
            if parent:
                if not self.nodes[parent]["open"]:
                    self._run_opened.add(parent)
                self.nodes[parent]["open"] = True
                self._fill(parent)
            kids = self.top if not parent else self.nodes[parent]["kids"]
            here = next((c for c in kids if _n(os.path.basename(c)) == _n(part)), None)
            if here is None:
                return None
            parent = here
        if here is not None:
            self.run_iid[key] = here
            self._rows_again()
        return here

    def _mark_running(self, j, msg):
        active = getattr(j, "active", None)
        if active:
            now = {_n(a["src"]): a["pct"] for a in active}
            if any(_n(a["src"]) not in self.seen for a in active):
                for a in active:
                    self.seen.add(_n(a["src"]))
                self._follow_files([a["src"] for a in active])
            for src in getattr(j, "done_srcs", []) or []:
                k = _n(src)
                if k not in now and self.run_state.get(k) != DONE_TEXT:
                    self.run_state[k] = DONE_TEXT
            for k, pct in now.items():
                self.run_state[k] = "CONVERTING %.0f%%" % pct
                self.run_pct[k] = pct
            for k in list(self.run_pct):
                if k not in now:
                    self.run_pct.pop(k, None)
                    self.run_state[k] = DONE_TEXT
            self.run_now = next(iter(now))
            self._repaint()
            return
        cur = getattr(j, "now_src", None)
        if cur and _n(cur) != self.run_now:
            if self.run_now:
                self.run_state[self.run_now] = DONE_TEXT
                self.run_pct.pop(self.run_now, None)
            self.run_now = _n(cur)
            self._follow_files([cur])
        if self.run_now:
            fp = getattr(j, "file_pct", None) or 0.0
            self.run_state[self.run_now] = ("CONVERTING %.0f%%" % fp) if msg.startswith("converting") else "WORKING..."
            if msg.startswith("converting"):
                self.run_pct[self.run_now] = fp
        self._repaint()

    def _job_ended(self, j):
        if j is not self.job or j.status in ("running", "waiting"):
            return
        self.busy, self.scanned, self.job = False, False, None
        self.run_state.clear()
        self.run_pct.clear()
        self.seen.clear()
        self.run_iid.clear()
        self.run_now = None
        self._follow_files([])
        if j.status in ("done", "cancelled"):
            from tools import tidy
            tidy.clear_pending()
        log.info("[ORGANIZER] START finished (%s): %s", j.status, (j.message or "")[:300])
        if j.status == "done":
            self.changes.clear()
            self.plan.clear()
            self.src_of.clear()
            self.named.clear()
            OrganizePage.unknown = set()
            msg = j.message or "Done."
        else:
            msg = "It stopped part way: %s. What's done is done; press SCAN to see what's left." % j.message
        self.reload()
        self._say(msg, 100 if j.status == "done" else None)
        self._show_done(j.status == "done", msg)

    def _show_done(self, ok, msg):
        parts = [x.strip() for x in re.split(r"(?<=\.)\s+(?=[A-Z])", msg.replace("Done: ", "", 1)) if x.strip()]
        text = "\n".join("- " + x for x in parts)
        # WARNING: with Sort off every file stays in the folder that was organized; only Sort puts them in the library folder.
        where = self._library() if self.steps.get("sort") else self.root_dir
        nxt = ("\n\nYour files are in %s. If anything looks wrong, UNDO puts every file back where it was." % where
               if ok else "\n\nWhat was done stays done. Press SCAN to see what's left.")
        buttons = [("OK", None, "go")]
        if ok:
            buttons.append(("UNDO ALL OF IT", lambda: M.sheet("UNDO", "Put every file back where it was before START?",
                                                              buttons=[("UNDO", self._undo, "danger"), ("NO", None, "button")]), "danger"))
        M.sheet("FINISHED" if ok else "STOPPED PART WAY", text + nxt, buttons=buttons)

    # ========================================================================
    # SECTION: Each frame
    # ========================================================================

    def arrived(self):
        self._repaint()

    def leaving(self):
        self._close_editor(offer=False)
        self.ctx = None
        self.drag = None
        self.flush_draft()

    def tick(self):
        now = time.monotonic()
        step = self.latest.pop("step", None)
        if step is not None and self.busy and not self.job:
            text, pct = step
            self._say("Looking... %.0f%%  %s" % (pct, text), pct)
        if self.draft_due is not None and now >= self.draft_due:
            self.draft_due = None
            if self.root_dir and not self.job and not self.restoring:
                from tools import tidy
                tidy.save_draft(self.root_dir, self.changes, self.plan, self.src_of, self.folders)
        if self.progress_due is not None and now >= self.progress_due:
            self.progress_due = None
            self._progress()

    def foot_left(self):
        # WARNING: owner 2026-12-22: "stop scans button should be red".
        return [("REFRESH", self.refresh_all, "danger"), ("STOP SCANS", self.stop_scans, "danger", self._stop_on())]

    def _stop_on(self):
        return bool(self.busy or self.job or self._tray_running() or self._probing())

    def _probing(self):
        """True while the files' length and resolution are still being read."""
        return self.probe_counts["queued"] > self.probe_counts["done"]

    def _probe_fraction(self):
        """How much of the files' length and resolution reading is done, 0 to 1."""
        q = self.probe_counts["queued"]
        return min(1.0, self.probe_counts["done"] / float(q)) if q else 0.0

    def stop_scans(self):
        """STOP SCANS: the SCAN looking through the folder, the START run here, and a START run the tray carries on stop; nothing is cleared (owner 2026-12-20)."""
        import jobs
        from tools import tidy
        if self.busy and not self.job:
            self._scan_stop = True
        if self.job:
            jobs.cancel(self.job.id)
        if self._tray_running():
            tidy.ask_stop()
        if self._probing():
            dropped = 0
            while True:
                try:
                    self.probe_q.get_nowait()
                    dropped += 1
                except queue.Empty:
                    break
            self.probe_counts["queued"] = self.probe_counts["done"]
            log.info("[ORGANIZER] STOP SCANS: the length and resolution of %d file(s) are not read now", dropped)
        log.info("[ORGANIZER] STOP SCANS pressed on Organize")
        self._say("Stopping...")

    # ========================================================================
    # SECTION: Drawing
    # ========================================================================

    def draw(self, s, body):
        col = M.colours()
        self.layout = {"body": body}
        sbh, bh = M.SMALL_BUTTON_H, M.BUTTON_H
        name_w = M.font(M.SMALL_FONT_PX).size("Delete folder:")[0] + 10
        y = body.y
        ow, rw = M.button_width("OPEN", small=True), M.button_width("REMOVE SELECTED", small=True)
        M.label(s, (body.x, y + bh // 2), "Folders:", M.SMALL_FONT_PX, col["title"], anchor="midleft")
        self.folder_box.draw(s, (body.x + name_w, y, body.w - name_w - ow - rw - 2 * M.GAP, bh - 2))
        M.button(s, (body.right - ow - rw - M.GAP, y + (bh - sbh) // 2, ow, sbh), "OPEN", self._browse, small=True, enabled=not self.job)
        M.button(s, (body.right - rw, y + (bh - sbh) // 2, rw, sbh), "REMOVE SELECTED", self.remove_selected, kind="danger", small=True,
                 enabled=not self.job and not self.busy and any(_n(p) == _n(f) for p in self.sel for f in self.folders))
        y += bh + 6
        kw = M.font(M.SMALL_FONT_PX).size("Keep deleted files here")[0]
        tw = M.button_width("ON", small=True)
        M.label(s, (body.x, y + bh // 2), "Delete folder:", M.SMALL_FONT_PX, col["title"], anchor="midleft")
        right = body.right - ow - M.GAP - 2 * tw - 6 - kw - M.GAP
        self.del_box.draw(s, (body.x + name_w, y, right - body.x - name_w - M.GAP, bh - 2))
        M.label(s, (right, y + bh // 2), "Keep deleted files here", M.SMALL_FONT_PX, anchor="midleft", bold=False)
        for k, (text, v) in enumerate((("ON", True), ("OFF", False))):
            M.button(s, (right + kw + M.GAP + k * (tw + 6), y + (bh - sbh) // 2, tw, sbh), text,
                     lambda v=v: self._set_keep_originals(v), kind="tab", active=self.keep_originals == v, small=True)
        M.button(s, (body.right - ow, y + (bh - sbh) // 2, ow, sbh), "OPEN", self._browse_delete, small=True, enabled=not self.job)
        y += bh + 8
        M.label(s, (body.x, y + sbh // 2), "What to do:", M.SMALL_FONT_PX, col["title"], anchor="midleft")
        x = body.x + name_w
        for k in self.steps_data.STEPS:
            text = "%s: %s" % (self.steps_data.TITLES[k].upper(), "ON" if self.steps[k] else "OFF")
            w = M.button_width(text, small=True)
            M.button(s, (x, y, w, sbh), text, lambda k=k: self._open_step(k), kind="tab", active=self.steps[k], small=True, enabled=not self.job)
            x += w + 6
        w = M.button_width("UNDO LAST", small=True)
        M.button(s, (x + M.GAP, y, w, sbh), "UNDO LAST", self._undo, small=True, enabled=not self.job)
        ssw, sw, stw = M.button_width("SCAN SELECTED", small=True), M.button_width("SCAN ALL", small=True), M.button_width("START", small=True)
        go_w = ssw + sw + stw + 12
        # WARNING: owner 2026-12-25: at the 17 px minimum SCAN SELECTED sat on top of CLEAN UP and UNDO LAST; when they do not fit beside the steps, the three go to the right end of a row of their own below.
        go_below = x + M.GAP + w + M.GAP > body.right - go_w
        go_y = y + sbh + 6 if go_below else y
        M.button(s, (body.right - go_w, go_y, ssw, sbh), "SCAN SELECTED", self.suggest_selected, kind="go", small=True, enabled=self._scan_selected_on())
        M.button(s, (body.right - sw - stw - 6, go_y, sw, sbh), "SCAN ALL", self.suggest, kind="go", small=True, enabled=self._scan_on())
        M.button(s, (body.right - stw, go_y, stw, sbh), "START", self.do_it, kind="go", small=True, enabled=self._start_on())
        # WARNING: owner 2026-12-25 ("remove the text above it that say renaming off and discribes stuff about converting ... you can clearly see whats on by the buttons"): no summary line of the steps under the buttons.
        y += sbh + 6
        if go_below:
            y += sbh + 6
        elsewhere = not self.job and self._tray_running()
        elsewhere_done = getattr(self, "_elsewhere_progress", None) if elsewhere else None
        words = getattr(self, "_elsewhere_words", "") if elsewhere else ""
        status = (words or ("" if elsewhere_done is None else ELSEWHERE_DONE_TEXT % round(elsewhere_done * 100))) if elsewhere else self.status
        if status:
            M.label(s, (body.x, y), M.fit_text(status, M.SMALL_FONT_PX, body.w, False), M.SMALL_FONT_PX, bold=False)
            y += M.SMALL_FONT_PX + 4
        # WARNING: owner 2026-12-19 ("why it did not resume the scan in the organizer (load bar)"): after an update the program carried the run on, and this window's bar stood empty; a run another process carries out fills it from that process's word.
        probing = self._probing() and not (self.busy or self.job or elsewhere)
        working = self.busy or bool(self.job) or elsewhere or probing
        frac = (elsewhere_done if elsewhere_done is not None else M.SWEEP) if elsewhere else (
            self._probe_fraction() if probing else (self.fraction if self.fraction is not None else (M.SWEEP if working else 0)))
        M.load_bar(s, (body.x, y, body.w, 10), frac if working or frac else None)
        y += 10 + 6
        view = pygame.Rect(body.x, y, body.w, body.bottom - y)
        panel = pygame.Surface(view.size, pygame.SRCALPHA)
        panel.fill(col["panel"] + (min(255, col["alpha"] + 40),))
        s.blit(panel, view.topleft)
        pygame.draw.rect(s, col["border"], view, 1)
        self._draw_tree(s, view)
        if self.ctx:
            self._draw_context(s)

    def _col_ids(self):
        return ["#0"] + [c[0] for c in COLS]

    def _draw_tree(self, s, view):
        col = M.colours()
        head_h = M.ROW_PX
        inner = pygame.Rect(view.x + 1, view.y + 1, view.w - 2 - M.SCROLL_W, view.h - 2 - M.SCROLL_W)
        ids = self._col_ids()
        total = sum(self.widths[c] for c in ids)
        last_w = max(self.widths["note"], inner.w - (total - self.widths["note"]))
        widths = [self.widths[c] if c != "note" else last_w for c in ids]
        total = sum(widths)
        self.left_px = max(0, min(self.left_px, total - inner.w))
        rows_area = pygame.Rect(inner.x, inner.y + head_h, inner.w, inner.h - head_h)
        shown = max(1, rows_area.h // M.ROW_PX)
        self.first_row = max(0, min(self.first_row, len(self.rows) - shown))
        self.layout.update(inner=inner, rows_area=rows_area, rows_shown=shown, widths=widths)
        M.scrollbar(s, (inner.right, inner.y, M.SCROLL_W, inner.h), self.first_row, shown, len(self.rows), "list")
        self._hscroll(s, pygame.Rect(inner.x, inner.bottom, inner.w, M.SCROLL_W), inner.w, total)
        clip = s.get_clip()
        s.set_clip(inner)
        heading = pygame.Rect(inner.x, inner.y, inner.w, head_h)
        pygame.draw.rect(s, tuple(min(255, int(v * 1.4) + 12) for v in col["panel"]), heading)
        xs = []
        x = inner.x - self.left_px
        for c, w in zip(ids, widths):
            text = "Name" if c == "#0" else dict((k, t) for k, t, _w in COLS)[c]
            if self.sort_col == c:
                text += " v" if self.sort_rev else " ^"
            M.cell_text(s, text, M.SMALL_FONT_PX, col["title"], x + 6, heading.centery, x + w - 4, bold=True)
            x += w
            xs.append(x)
        self.layout["edges"] = xs[:-1]
        self.layout["heading"] = heading
        drop = self.drag.get("on") if self.drag else None
        self._row_rects = []
        for k in range(shown + 1):
            r_i = self.first_row + k
            if r_i >= len(self.rows):
                break
            path, depth = self.rows[r_i]
            y = rows_area.y + k * M.ROW_PX
            if y >= rows_area.bottom:
                break
            node = self.nodes.get(path)
            if node is None:
                continue
            row = pygame.Rect(inner.x, y, inner.w, M.ROW_PX)
            if path == drop:
                pygame.draw.rect(s, col["ui"], row)
            elif path in self.sel:
                pygame.draw.rect(s, col["pick"], row)
            self._row_rects.append((row, path))
            vals = self._values(path, node["dir"])
            ink = self._ink(path)
            cx = inner.x - self.left_px
            nx = cx + 6 + depth * INDENT_PX
            if node["dir"]:
                M.tree_arrow(s, (nx - 1, row.centery), M.TREE_ARROW_PX, node["open"], col["text"])
            nx += 14
            nx = self._icon(s, path, node["dir"], nx, row.centery)
            M.cell_text(s, os.path.basename(path), M.SMALL_FONT_PX, col["text"], nx, row.centery, cx + widths[0] - 4)
            cx += widths[0]
            for c_i, (c, w) in enumerate(zip(ids[1:], widths[1:])):
                if self.editing and self.editing[0] == path and c == "will":
                    cx += w
                    continue
                v = vals[c_i]
                pct = self.run_pct.get(_n(path)) if c == "type2" else None
                if pct is not None:
                    # WARNING: owner 2026-12-22: the bar keeps its own width (ROW_BAR_PX) with its percent after it; a narrower column covers it, as a file explorer covers a cell's text.
                    was_clip = s.get_clip()
                    s.set_clip(pygame.Rect(cx, row.y, w, row.h).clip(was_clip))
                    M.load_bar(s, (cx + 6, row.centery - 4, ROW_BAR_PX, 8), pct / 100.0)
                    M.label(s, (cx + 12 + ROW_BAR_PX, row.centery), "%.0f%%" % pct, M.SMALL_FONT_PX, anchor="midleft", bold=False)
                    s.set_clip(was_clip)
                elif v:
                    M.cell_text(s, v, M.SMALL_FONT_PX, ink if c in ("will", "type2", "res2") else col["text"], cx + 6, row.centery, cx + w - 4)
                cx += w
        on_edge = self.on_divider(M._menu["pointer"])
        for k, ex in enumerate(xs[:-1]):
            pygame.draw.line(s, col["border"], (ex, inner.y), (ex, inner.bottom), 2 if on_edge == k else 1)
        pygame.draw.line(s, col["border"], (inner.x, heading.bottom), (inner.right, heading.bottom))
        if self.editing:
            path = self.editing[0]
            rect = next((r for r, p in self._row_rects if p == path), None)
            if rect is not None:
                ex = inner.x - self.left_px + widths[0]
                self.editing[1].draw(s, (ex, rect.y + 1, max(widths[1], EDITOR_MIN_W), M.ROW_PX - 2))
        s.set_clip(clip)

    def _hscroll(self, s, track, shown, total):
        """The side-to-side bar under the list when its columns are wider than the menu."""
        col = M.colours()
        pygame.draw.rect(s, (25, 25, 32), track)
        pygame.draw.rect(s, col["border"], track, 1)
        self.layout["hscroll"] = (track, shown, total)
        if total <= shown:
            return
        w = max(30, int(track.w * shown / float(total)))
        x = track.x + int((track.w - w) * self.left_px / float(max(1, total - shown)))
        pygame.draw.rect(s, col["ui"], (x, track.y + 2, w, track.h - 4), border_radius=4)

    def _icon(self, s, path, is_dir, x, cy):
        kind = ("disc" if _is_dvd_backup(path) else "folder") if is_dir else "disc" if os.path.splitext(path)[1].lower() in DISC_IMAGE_EXTS else {
            "video": "video", "audio": "music"}.get(_kind(path), "file")
        try:
            import ui
            img = ui.browser_icon(kind, ICON_PX)
        except Exception as exc:
            M._carried("organizer_organize._icon", exc)
            img = None
        if img is None:
            return x
        s.blit(img, (x, cy - ICON_PX // 2))
        return x + ICON_PX + 6

    def _draw_context(self, s):
        col = M.colours()
        ctx = self.ctx
        f = M.font(M.SMALL_FONT_PX)
        ctx["rects"] = []

        def menu_at(pos, items, level):
            w = max(f.size(t)[0] for t, _a in items) + 30
            h = len(items) * (M.SMALL_BUTTON_H + 2) + 8
            body = self.layout["body"]
            x = min(pos[0], body.right - w)
            y = min(pos[1], body.bottom - h)
            box = pygame.Rect(x, y, w, h)
            pygame.draw.rect(s, col["bg"], box, border_radius=6)
            pygame.draw.rect(s, col["border"], box, 1, border_radius=6)
            for k, (text, act) in enumerate(items):
                r = pygame.Rect(box.x + 4, box.y + 4 + k * (M.SMALL_BUTTON_H + 2), box.w - 8, M.SMALL_BUTTON_H)
                if act is not None and r.collidepoint(M._menu["pointer"]):
                    pygame.draw.rect(s, col["pick"], r, border_radius=4)
                M.label(s, (r.x + 8, r.centery), text, M.SMALL_FONT_PX, col["text"] if act is not None else col["muted"], anchor="midleft")
                ctx["rects"].append((r, act, level, (box.right, r.y)))
            return box
        menu_at(ctx["pos"], ctx["items"], 0)
        if ctx["sub"]:
            menu_at(ctx["sub"][0], ctx["sub"][1], 1)

    # ========================================================================
    # SECTION: The pointer and the keys
    # ========================================================================

    def on_divider(self, pos):
        """The column divider the pointer is on (its number), or None."""
        inner = self.layout.get("inner")
        if inner is None or not inner.collidepoint(pos) or self.ctx:
            return None
        for k, ex in enumerate(self.layout.get("edges", [])):
            if abs(pos[0] - ex) <= DIVIDER_GRAB_PX and k < len(COLS):
                return k
        return None

    def hover(self, pos):
        if self.ctx:
            for r, act, level, corner in self.ctx["rects"]:
                if level == 0 and isinstance(act, list) and r.collidepoint(pos):
                    self.ctx["sub"] = (corner, act)

    def first_of(self, key):
        return self.first_row

    def scroll_to(self, key, first):
        self.first_row = first

    def wheel(self, pos, rows):
        if self.ctx:
            return
        self.first_row = max(0, self.first_row + rows)

    def _see(self, path):
        rows = [p for p, _d in self.rows]
        if path not in rows:
            return
        k = rows.index(path)
        shown = self.layout.get("rows_shown", 10)
        if not self.first_row <= k < self.first_row + shown:
            self.first_row = max(0, k - 2)

    def _row_at(self, pos):
        for rect, path in getattr(self, "_row_rects", []):
            if rect.collidepoint(pos):
                return path
        return None

    def _column_at(self, x):
        cx = self.layout["inner"].x - self.left_px
        for c, w in zip(self._col_ids(), self.layout["widths"]):
            if x < cx + w:
                return c
            cx += w
        return None

    def press(self, pos, button, double=False, mods=0):
        if self.editing is not None:
            path = self.editing[0]
            rect = next((r for r, p in getattr(self, "_row_rects", []) if p == path), None)
            if rect is not None and rect.collidepoint(pos) and self._column_at(pos[0]) == "will":
                self.editing[1].focus()
                return
            self._close_editor()
        if self.ctx:
            for r, act, level, corner in self.ctx["rects"]:
                if r.collidepoint(pos):
                    if isinstance(act, list):
                        self.ctx["sub"] = (corner, act)
                        return
                    self.ctx = None
                    if act is not None:
                        act()
                    return
            self.ctx = None
            return
        inner = self.layout.get("inner")
        hs = self.layout.get("hscroll")
        if hs is not None and hs[0].collidepoint(pos) and button == 1:
            track, shown, total = hs
            if total > shown:
                M.start_drag("hscroll", start_x=pos[0], start_left=self.left_px, span=total - shown, track_w=track.w - max(30, int(track.w * shown / float(total))))
            return
        if inner is None or not inner.collidepoint(pos):
            return
        k = self.on_divider(pos)
        if k is not None and button == 1:
            c = self._col_ids()[k]
            M.start_drag("divider", col=c, start_x=pos[0], start_w=self.widths[c])
            return
        if self.layout["heading"].collidepoint(pos):
            if button == 1:
                c = self._column_at(pos[0])
                if c:
                    self._heading_click(c)
            return
        path = self._row_at(pos)
        if path is None:
            return
        if button == 3:
            self._context(pos, path)
            return
        node = self.nodes[path]
        depth = dict(self.rows).get(path, 0)
        arrow_x = inner.x - self.left_px + 6 + depth * INDENT_PX
        if node["dir"] and arrow_x - 4 <= pos[0] <= arrow_x + 14:
            self._toggle(path)
            return
        # WARNING: owner 2026-12-26 ("clicking on the folder opened it. thats not suppose to happen. the arrow opens it, not clicking on it"): two quick clicks on a folder's name counted as a double click and opened it; only its arrow opens or closes a folder, so a double click on a folder is a plain click.
        if double and not node["dir"]:
            self.sel, self.focus = [path], path
            self.edit(path)
            return
        if mods & pygame.KMOD_CTRL:
            (self.sel.remove if path in self.sel else self.sel.append)(path)
            self.focus, self.anchor = path, path
            return
        if mods & pygame.KMOD_SHIFT and self.anchor in [p for p, _d in self.rows]:
            rows = [p for p, _d in self.rows]
            a, b = sorted((rows.index(self.anchor), rows.index(path)))
            self.sel, self.focus = rows[a:b + 1], path
            return
        was_only = self.sel == [path]
        kept = path in self.sel and len(self.sel) > 1
        if not kept:
            self.sel = [path]
        self.focus, self.anchor = path, path
        if not self._locked(say=False):
            M.start_drag("rows", start=pos, from_path=path, moved=False, on=None, kept=kept,
                         click_edit=was_only and self._column_at(pos[0]) == "will")
            self.drag = M._menu["drag"]

    def drag_to(self, drag, pos):
        kind = drag.get("kind")
        if kind == "divider":
            self.widths[drag["col"]] = max(COL_MIN_W, drag["start_w"] + pos[0] - drag["start_x"])
            return
        if kind == "hscroll":
            if drag["track_w"] > 0:
                self.left_px = max(0, min(drag["span"], drag["start_left"] + int((pos[0] - drag["start_x"]) * drag["span"] / float(drag["track_w"]))))
            return
        if kind == "rows":
            if abs(pos[1] - drag["start"][1]) < DRAG_START_PX and not drag["moved"]:
                return
            drag["moved"] = True
            area = self.layout.get("rows_area")
            if area is not None:
                if pos[1] < area.y + 12:
                    self.first_row = max(0, self.first_row - 1)
                elif pos[1] > area.bottom - 12:
                    self.first_row += 1
            over = self._row_at(pos)
            drag["on"] = over if over and self.nodes.get(over, {}).get("dir") else None

    def drag_end(self, drag, pos):
        kind = drag.get("kind")
        self.drag = None
        if kind == "divider":
            self.C.set("organize.col_widths", {c: int(self.widths[c]) for c in self._col_ids()})
            return
        if kind != "rows":
            return
        if not drag["moved"]:
            if drag["kept"]:
                self.sel = [drag["from_path"]]
            elif drag["click_edit"]:
                self.edit(drag["from_path"])
            return
        target = drag["on"]
        if not target:
            return
        raw = list(self.sel) or [drag["from_path"]]
        sel = [i for i in raw if not any(_n(i).startswith(_n(o) + os.sep) for o in raw if o != i)]
        into, _ = self.dest_of(target)
        into = into or target
        moved = 0
        for i in sel:
            if _n(i) == _n(target) or _n(target).startswith(_n(i) + os.sep):
                continue
            cur, _ = self.dest_of(i)
            self.set_change(i, os.path.join(into, os.path.basename(cur or i)))
            moved += 1
        self._say("%d will go into %s." % (moved, self._rel(into)))

    def release(self, pos):
        self.drag = None

    def key(self, event):
        """F2 renames the row picked; Delete sends it to the delete folder; ESC closes the right-click menu; typing a letter on a
        picked row starts its new name. True when the page used the key."""
        if event.key == pygame.K_ESCAPE:
            if self.ctx:
                self.ctx = None
                return True
            return False
        if self.ctx:
            return True
        if event.key == pygame.K_F2 and self.focus:
            self.edit(self.focus)
            return True
        if event.key == pygame.K_DELETE and self.sel:
            self._to_delete(list(self.sel))
            return True
        ch = getattr(event, "unicode", "") or ""
        if ch and ch.isprintable() and not (event.mod & (pygame.KMOD_CTRL | pygame.KMOD_ALT)) and self.focus and self.focus in self.sel:
            self.edit(self.focus, first=ch)
            if self.editing is not None:
                self.editing[1].swallow = ch
            return True
        return False
