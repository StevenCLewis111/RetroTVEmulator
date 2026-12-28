"""organizer_explorer.py: the File Explorer of the Organizer's own window (OPEN, ADD FOLDER and CHANGE), drawn and worked like the
program's File Explorer in retro_tv_emulator.py (_fe_render, _fe_handle_event): its title bar, UP ^ and path, This PC and Quick Access,
the list with the program's folder and file pictures, Saved Locations, and CANCEL, REMOVE SELECTED, ADD SELECTED and DONE."""

# WARNING: owner 2026-12-18 ("the file explorer that opens in the organizer should be the same file explorer we use in the app"; asked, he chose "Build a copy for the window that looks and works the same"): this is a second copy of the program's File Explorer for the window, which has no TV. A change to the look or the working of the program's File Explorer (retro_tv_emulator.py, SECTION: File explorer) is made here too. Its sizes and colours are the program's own (performance_governor FE_*, FILE_EXPLORER_*, COLOR_FE_*, BUSY_OVERLAY_*), and its clicks, scrolling and picking are menu_nav's explorer_* rules, so most of it cannot drift.

import colorsys
import json
import logging
import os
import sys
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import time

import pygame

import menu_nav

log = logging.getLogger("retro_tv.organizer_explorer")

try:
    import performance_governor as _gov
except Exception as _gov_error:
    _gov = None
    log.warning("[ORGANIZER EXPLORER] performance_governor could not be imported (%s); the fallback numbers are used", _gov_error)


def _g(name, fallback):
    return getattr(_gov, name, fallback) if _gov is not None else fallback


# WARNING: the fallback numbers below must match the FE_*, FILE_EXPLORER_*, COLOR_FE_* and BUSY_OVERLAY_* values in performance_governor.py; they are used only when that module fails to import.
TITLE_H = _g("FILE_EXPLORER_TITLE_H", 44)
TOOLBAR_H = _g("FILE_EXPLORER_TOOLBAR_H", 40)
UP_W = _g("FILE_EXPLORER_UP_W", 84)
UP_H = _g("FILE_EXPLORER_UP_H", 36)
UP_FONT = _g("FILE_EXPLORER_UP_FONT", 20)
ITEM_FONT = _g("FILE_EXPLORER_ITEM_FONT", 25)
LEFT_ITEM_FONT = _g("FILE_EXPLORER_LEFT_ITEM_FONT", 21)
LEFT_ITEMS_TTL_S = _g("FILE_EXPLORER_LEFT_ITEMS_TTL_MS", 2000) / 1000.0
FOOTER_H = _g("FE_FOOTER_H", 108)
LEFT_W = _g("FE_LEFT_W", 215)
LEFT_ROW_H = _g("FE_LEFT_ROW_H", 40)
LEFT_REMOVE_W = _g("FE_LEFT_REMOVE_W", 24)
COL_H = _g("FE_COL_H", 34)
ROW_H = _g("FE_ROW_H", 34)
BTN_H = _g("FE_BTN_H", 42)
BTN_W = _g("FE_BTN_W", 210)
BTN_W_SM = _g("FE_BTN_W_SM", 85)
ADDLOC_HDR_H = _g("FE_ADDLOC_HDR_H", 40)
ADDLOC_W = _g("FE_ADDLOC_W", 150)
# WARNING: owner 2026-12-25: every line here is at least the 17 px menu minimum, as in the program's File Explorer.
MIN_FONT = _g("MENU_MIN_FONT_PX", 17)
ADDLOC_TEXT_MARGIN = _g("POPUP_TEXT_MARGIN_PX", 24)
ICON_W = _g("FE_ICON_W", 20)
ICON_H = _g("FE_ICON_H", 20)
ICON_GAP = _g("FE_ICON_GAP", 8)
HEADER_H = TITLE_H + TOOLBAR_H
ADDLOC_PANEL_W = LEFT_W
BUSY_FONT = _g("BUSY_OVERLAY_FONT", 22)
BUSY_MIN_W = _g("BUSY_OVERLAY_MIN_WIDTH", 440)
BUSY_H = _g("BUSY_OVERLAY_HEIGHT", 120)
BUSY_BAR_H = _g("BUSY_OVERLAY_BAR_HEIGHT", 20)
READING_SHOWN_AFTER_S = _g("ORGANIZER_EXPLORER_READING_SHOWN_AFTER_S", 0.15)
BANNER_S = float(_g("LISTING_PUSH_OUT_BANNER_SECONDS", 4.0))
LEFT_OUT_LOGGED = _g("FILE_EXPLORER_LEFT_OUT_LOGGED", 20)

TEXT_WHITE = _g("COLOR_TEXT_WHITE", (255, 255, 255))
TEXT_GREY = _g("COLOR_FE_TEXT_GREY", (150, 150, 150))
BAR_BG = _g("COLOR_FE_BAR_BG", (10, 10, 10))
UP_BUTTON = _g("COLOR_FE_UP_BUTTON", (40, 40, 40))
PATH_BG = _g("COLOR_FE_PATH_BG", (18, 18, 18))
PATH_EDGE = _g("COLOR_FE_PATH_EDGE", (60, 60, 60))
DIVIDER = _g("COLOR_FE_DIVIDER", (50, 50, 50))
COLUMN_HEADER_BG = _g("COLOR_FE_COLUMN_HEADER_BG", (15, 15, 15))
LINE = _g("COLOR_FE_LINE", (45, 45, 45))
SECTION_HEADER_BG = _g("COLOR_FE_SECTION_HEADER_BG", (8, 8, 8))
SECTION_HEADER_TEXT = _g("COLOR_FE_SECTION_HEADER_TEXT", (100, 100, 100))
ITEM_TEXT = _g("COLOR_FE_ITEM_TEXT", (200, 200, 200))
SCROLL_TRACK = _g("COLOR_FE_SCROLL_TRACK", (28, 28, 28))
ALT_ROW_TINT = _g("COLOR_FE_ALT_ROW_TINT", (255, 255, 255, 8))
SELECTED_TEXT = _g("COLOR_FE_SELECTED_TEXT", (200, 225, 255))
ADD_BUTTON_HOVER = _g("COLOR_FE_ADD_BUTTON_HOVER", (40, 80, 150))
ADD_BUTTON = _g("COLOR_FE_ADD_BUTTON", (25, 50, 95))
REMOVE_LOCATION_HOVER = _g("COLOR_FE_REMOVE_LOCATION_HOVER", (255, 120, 120))
REMOVE_LOCATION = _g("COLOR_FE_REMOVE_LOCATION", (130, 70, 70))
REMOVE_LOCATION_HOVER_TINT = _g("COLOR_FE_REMOVE_LOCATION_HOVER_TINT", (180, 40, 40, 90))
CANCEL_HOVER = _g("COLOR_FE_CANCEL_HOVER", (210, 50, 50))
CANCEL = _g("COLOR_FE_CANCEL", (80, 20, 20))
REMOVE_BUTTON_HOVER = _g("COLOR_FE_REMOVE_BUTTON_HOVER", (200, 100, 30))
REMOVE_BUTTON = _g("COLOR_FE_REMOVE_BUTTON", (100, 50, 10))
DONE = _g("COLOR_FE_DONE", (20, 70, 20))
BANNER_BG = _g("COLOR_FE_BANNER_BG", (150, 30, 30))
BUSY_DIM = _g("COLOR_FE_BUSY_DIM", (0, 0, 0, 90))

BUTTON_LABELS = {"cancel": "CANCEL", "remove_sel": "REMOVE SELECTED", "add_sel": "ADD SELECTED", "done": "DONE"}

# WARNING: these must match the Windows FILE_ATTRIBUTE_HIDDEN and FILE_ATTRIBUTE_SYSTEM values.
_ATTR_HIDDEN = 0x2
_ATTR_SYSTEM = 0x4

_fonts = {}


def _font(size):
    """Courier New, bold, as every line of the program's File Explorer."""
    key = int(size)
    f = _fonts.get(key)
    if f is None:
        try:
            f = pygame.font.SysFont("Courier New", key, bold=True)
        except Exception as exc:
            log.info("[ORGANIZER EXPLORER] Courier New could not be made (%s); pygame's own font is used", exc)
            f = pygame.font.Font(None, key)
        _fonts[key] = f
    return f


def _media():
    import media
    return media


# ============================================================================
# SECTION: The places on the left and on the right
# ============================================================================


def this_pc_items():
    """The drives (This PC), as the program's explorer lists them: every drive letter Windows has, but those the program holds."""
    items = []
    if sys.platform == "win32":
        try:
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i in range(26):
                if mask & (1 << i):
                    drive = "%s:\\" % chr(65 + i)
                    try:
                        if _media().is_drive_held(drive):
                            continue
                    except Exception as exc:
                        log.info("[ORGANIZER EXPLORER] whether %s is held could not be read: %s", drive, exc)
                    items.append({"label": drive, "path": drive})
        except Exception as exc:
            log.warning("[ORGANIZER EXPLORER] the drive letters could not be read: %s", exc)
            for letter in "CDEF":
                drive = "%s:\\" % letter
                if os.path.exists(drive):
                    items.append({"label": drive, "path": drive})
    else:
        items.append({"label": "/  (root)", "path": "/"})
    return items


def quick_access_items():
    """Desktop, Downloads, Videos, Documents, Pictures and Music of the user's home, those that are there (Quick Access)."""
    items, seen = [], set()
    home = os.path.expanduser("~")
    for name in ("Desktop", "Downloads", "Videos", "Documents", "Pictures", "Music"):
        places = [os.path.join(home, name)]
        if sys.platform == "win32":
            places.append(os.path.join(os.environ.get("USERPROFILE", home), name))
        for p in places:
            try:
                if not _media()._is_drive_responsive(p):
                    continue
            except Exception as exc:
                log.info("[ORGANIZER EXPLORER] whether %s answers could not be read: %s", p, exc)
            if os.path.isdir(p) and p not in seen:
                seen.add(p)
                items.append({"label": name, "path": p})
                break
    return items


def _protected(entry):
    """True for an entry Windows marks hidden and system (System Volume Information, $Recycle.Bin), which Windows Explorer does not show either."""
    try:
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return False
    return bool((attrs & _ATTR_HIDDEN) and (attrs & _ATTR_SYSTEM))


def list_dir(path, exts):
    """(items, status) of a folder as the program's explorer lists it: its folders, then its files of exts (all when exts is None), each by name; status is ok, unresponsive, missing or error."""
    if not path:
        return [], "missing"
    media = _media()
    try:
        if not media._is_drive_responsive(path):
            return [], "unresponsive"
    except Exception as exc:
        log.info("[ORGANIZER EXPLORER] whether %s answers could not be read: %s", path, exc)
    if not os.path.isdir(path):
        return [], "missing"
    folders, files, left_out = [], [], []
    try:
        with os.scandir(path) as it:
            for entry in it:
                if _protected(entry):
                    left_out.append((entry.name, "hidden and system"))
                    continue
                try:
                    kind, real, shown = media.resolve_dir_entry(entry.path, entry.name, entry)
                except OSError:
                    # WARNING: one unreadable entry must not stop the whole listing.
                    left_out.append((entry.name, "could not be read"))
                    continue
                if kind == "dir":
                    folders.append((shown, real))
                elif kind == "file" and (exts is None or os.path.splitext(real.lower())[1] in exts):
                    files.append((shown, real))
                elif kind == "file":
                    left_out.append((entry.name, "type %s not listed here" % (os.path.splitext(real.lower())[1] or "none")))
    except OSError as exc:
        log.warning("[ORGANIZER EXPLORER] reading folder %r failed: %s", path, exc)
        return [], "error"
    if left_out and exts:
        # WARNING: as the program's explorer (owner 2026-12-18): the files a listing leaves out are logged with why; a folder pick, which lists no files, logs none.
        log.info("[ORGANIZER EXPLORER] %s: %d listed, %d left out: %s", path, len(folders) + len(files), len(left_out),
                 "; ".join("%s (%s)" % item for item in left_out[:LEFT_OUT_LOGGED]))
    folders.sort(key=lambda x: x[0].lower())
    files.sort(key=lambda x: x[0].lower())
    out = [{"type": "dir", "name": n, "path": p} for n, p in folders]
    for n, p in files:
        try:
            # WARNING: owner 2026-12-22: the Organizer's explorer shows each file's own name too (media.explorer_file_label), so what the renamer wrote can be seen.
            label = media.explorer_file_label(n, os.path.splitext(p)[1])
        except Exception:
            label = n
        out.append({"type": "file", "name": label or n, "path": p})
    return out, "ok"


# ============================================================================
# SECTION: The explorer
# ============================================================================


class Explorer:
    """One File Explorer over the window: mode "folder" (OPEN and ADD FOLDER: folders picked with ADD SELECTED, DONE hands them all
    back, the open folder when none was added) or "file" (CHANGE: a file of exts picked with ADD SELECTED, DONE hands it back);
    on_done gets the list of folders, or the file path or None. CANCEL and Escape hand back nothing ([] or None)."""

    def __init__(self, title, mode, exts, on_done, config=None, config_path=None):
        self.title, self.mode, self.on_done = str(title), mode, on_done
        # WARNING: as the program's explorer: a folder pick lists folders only (its picker opens with no file types), a file pick only the files of exts.
        self.exts = set() if mode == "folder" else {e.lower() if e.startswith(".") else "." + e.lower() for e in exts} if exts else None
        self.config = config if config is not None else {}
        self.config_path = config_path
        self.cwd, self.items, self.scroll, self.sel, self.anchor = None, [], 0, set(), 0
        self.checked, self.left_sel = [], None
        self.left_scroll = {"pc": 0, "qa": 0}
        self.drag_start = self.drag_cur = self.sb_grab = None
        self.drag_t, self.last_click, self.last_idx = 0, 0, -1
        self.banner, self.banner_until = None, 0.0
        self.reading, self.reading_since = False, 0.0
        self._ask, self._lock = 0, threading.Lock()
        self._left = {"pc": None, "qa": None, "at": 0.0, "busy": False}
        self.rect = pygame.Rect(0, 0, 0, 0)
        self.open = True
        self._colours()

    # ------------------------------------------------------------------ colours, as _fe_render works them out
    def _colours(self):
        ui_hue = float(self.config.get("theme_ui_hue", 140)) / 360.0
        bg_hue = float(self.config.get("theme_bg_hue", 220)) / 360.0
        rgb = lambda h, s, v: tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h, s, v))
        self.UI_C = rgb(ui_hue, 0.88, 1.0)
        self.BG_C = rgb(bg_hue, 0.55, 0.10)
        self.PANEL_C = rgb(bg_hue, 0.45, 0.16)
        self.SEL_C = rgb(ui_hue, 0.65, 0.50)
        self.ITEM_BG = rgb(bg_hue, 0.35, 0.14)
        self.alpha = min(255, int((float(self.config.get("menu_opacity", 50)) / 100.0) * 255) + 90)

    # ------------------------------------------------------------------ the left lists, read again every LEFT_ITEMS_TTL_S on a thread
    def _left_items(self):
        if self._left["pc"] is None:
            self._left.update(pc=this_pc_items(), qa=quick_access_items(), at=time.monotonic())
        elif time.monotonic() - self._left["at"] >= LEFT_ITEMS_TTL_S and not self._left["busy"]:
            self._left["busy"] = True

            def again():
                try:
                    self._left.update(pc=this_pc_items(), qa=quick_access_items(), at=time.monotonic())
                except Exception as exc:
                    log.warning("[ORGANIZER EXPLORER] reading the drive and quick-access lists failed: %s", exc)
                finally:
                    self._left["busy"] = False
            job_manager.thread("OrganizerExplorerLeft", again, lane="organizer", loop=True).start()
        return self._left["pc"] or [], self._left["qa"] or []

    def _left_layout(self, content_h):
        pc, qa = self._left_items()
        avail = max(0, content_h - 2 * LEFT_ROW_H)
        n1, n2 = len(pc) * LEFT_ROW_H, len(qa) * LEFT_ROW_H
        if n1 + n2 <= avail:
            h1, h2 = n1, n2
        elif n1 <= avail // 2:
            h1, h2 = n1, avail - n1
        elif n2 <= avail // 2:
            h1, h2 = avail - n2, n2
        else:
            h1 = avail // 2
            h2 = avail - h1
        return h1 // LEFT_ROW_H, h2 // LEFT_ROW_H

    # ------------------------------------------------------------------ saved locations: the program's own list (retro_config.json fe_saved_locations)
    def saved_locations(self):
        return [str(p) for p in (self.config.get("fe_saved_locations") or [])]

    def _save_locations(self, places):
        self.config["fe_saved_locations"] = list(places)
        if not self.config_path:
            return
        # WARNING: the program may be running and keeps its own copy of the settings; only this list is changed in the file, read fresh just before, so nothing else of the program's settings is written over.
        try:
            try:
                with open(self.config_path, encoding="utf-8") as fh:
                    whole = json.load(fh)
            except FileNotFoundError:
                whole = {}
            whole.setdefault("config", {})["fe_saved_locations"] = list(places)
            with open(self.config_path + ".part", "w", encoding="utf-8") as fh:
                json.dump(whole, fh, indent=2)
            os.replace(self.config_path + ".part", self.config_path)
        except (OSError, ValueError) as exc:
            log.warning("[ORGANIZER EXPLORER] the saved locations could not be written: %s", exc)

    def add_saved_location(self):
        if len(self.sel) != 1:
            return
        i = next(iter(self.sel))
        if not (0 <= i < len(self.items)) or self.items[i]["type"] != "dir":
            return
        p = os.path.normpath(self.items[i]["path"])
        places = self.saved_locations()
        if p not in places:
            self._save_locations(places + [p])

    def remove_saved_location(self, path):
        places = self.saved_locations()
        norm = os.path.normpath(path)
        if norm in places:
            places.remove(norm)
            self._save_locations(places)

    # ------------------------------------------------------------------ moving about
    def navigate(self, path, keep_banner=False):
        self.cwd, self.scroll, self.sel, self.anchor, self.items = path, 0, set(), 0, []
        self.drag_start = self.drag_cur = None
        if not keep_banner:
            self.banner = None
        with self._lock:
            self._ask += 1
            ask = self._ask
        if path is None:
            self.reading = False
            return
        self.reading, self.reading_since = True, time.monotonic()
        exts = self.exts

        def read():
            items, status = list_dir(path, exts)
            with self._lock:
                if ask != self._ask:
                    return
                self.reading = False
                if status == "ok":
                    self.items = items
                    return
            self._pushed_out(path, status)
        job_manager.thread("OrganizerExplorerRead", read, lane="organizer", loop=True).start()

    def _pushed_out(self, path, status):
        """As _fe_push_out: out of a drive that does not answer (the program holds it, hidden until it works again), or up out of a folder that is gone or unreadable, with the program's banner saying why."""
        media = _media()
        if status == "unresponsive":
            try:
                media.hold_drive(path)
            except Exception as exc:
                log.info("[ORGANIZER EXPLORER] the drive of %s could not be held: %s", path, exc)
            self._left["pc"] = None
            self.navigate(None, keep_banner=True)
            self._banner("DRIVE NOT RESPONDING - IT IS HIDDEN UNTIL IT WORKS AGAIN")
            log.warning("[ORGANIZER EXPLORER] pushed out of %r: drive not responding; hidden and retested", path)
            return
        parent = os.path.dirname(path.rstrip("\\/")) if path else ""
        while parent:
            try:
                ok = media._is_drive_responsive(parent) and os.path.isdir(parent)
            except Exception:
                ok = os.path.isdir(parent)
            if ok:
                break
            up = os.path.dirname(parent)
            parent = "" if up == parent else up
        self.navigate(parent or None, keep_banner=True)
        self._banner("FOLDER NOT FOUND" if status == "missing" else "FOLDER COULD NOT BE READ")
        log.warning("[ORGANIZER EXPLORER] pushed out of folder %r: %s", path, status)

    def _banner(self, text):
        self.banner, self.banner_until = text, time.monotonic() + BANNER_S

    def go_up(self):
        """UP ^: the folder above, and from a drive's top, Computer (as _fe_go_up)."""
        if not self.cwd:
            return
        parent = os.path.dirname(self.cwd)
        self.navigate(None if parent == self.cwd else parent)

    # ------------------------------------------------------------------ ADD SELECTED, REMOVE SELECTED, DONE, CANCEL
    def add_selected(self):
        if self.mode == "folder":
            picked = next((self.items[i]["path"] for i in sorted(self.sel) if 0 <= i < len(self.items) and self.items[i]["type"] == "dir"), None)
            picked = picked or self.cwd or ""
            if picked and picked not in self.checked:
                self.checked.append(picked)
        else:
            files = [os.path.normpath(self.items[i]["path"]) for i in sorted(self.sel) if 0 <= i < len(self.items) and self.items[i]["type"] == "file"]
            if files:
                # WARNING: CHANGE takes one picture: the one added last is the one used.
                self.checked = [files[-1]]
        self.sel = set()

    def remove_selected(self):
        if self.mode == "folder":
            self.checked = []
        else:
            gone = {os.path.normpath(self.items[i]["path"]) for i in self.sel if 0 <= i < len(self.items)}
            self.checked = [p for p in self.checked if p not in gone]
        self.sel = set()

    def close(self, commit):
        self.open = False
        if self.mode == "folder":
            picked = list(self.checked) if commit else []
            if commit and not picked and self.cwd:
                picked = [self.cwd]
            result = picked
        else:
            result = (self.checked[0] if self.checked else None) if commit else None
        try:
            self.on_done(result)
        except Exception as exc:
            log.error("[ORGANIZER EXPLORER] what was picked could not be handed back: %s", exc, exc_info=True)

    # ------------------------------------------------------------------ layout
    def _parts(self):
        fx, fy, fw, fh = self.rect
        content_y = fy + HEADER_H
        content_h = fh - HEADER_H - FOOTER_H
        right_x = fx + LEFT_W + 1
        right_w = fw - LEFT_W - 1 - ADDLOC_PANEL_W - 1
        rp_x = right_x + right_w + 1
        items_y = content_y + COL_H
        items_h = content_h - COL_H
        tb_y = fy + TITLE_H
        return dict(fx=fx, fy=fy, fw=fw, fh=fh, content_y=content_y, content_h=content_h, right_x=right_x, right_w=right_w,
                    rp_x=rp_x, rp_w=ADDLOC_PANEL_W, items_y=items_y, items_h=items_h, footer_y=fy + fh - FOOTER_H, tb_y=tb_y,
                    up=pygame.Rect(fx + 6, tb_y + (TOOLBAR_H - UP_H) // 2, UP_W, UP_H),
                    visible=menu_nav.explorer_visible_rows(items_h, ROW_H))

    def _saved_rows_top(self, content_y):
        return content_y + ADDLOC_HDR_H + 12

    def _addloc_rect(self, rp_x, rp_w, content_y, content_h):
        h = BTN_H - 6
        y = self._saved_rows_top(content_y) + len(self.saved_locations()) * LEFT_ROW_H + 12
        # WARNING: as in the program's File Explorer, the box is as wide as "+ Add Location" plus ADDLOC_TEXT_MARGIN each side, never past the panel.
        w = min(rp_w - 8, max(ADDLOC_W, _font(MIN_FONT).size("+ Add Location")[0] + 2 * ADDLOC_TEXT_MARGIN))
        return pygame.Rect(rp_x + (rp_w - w) // 2, min(y, content_y + content_h - h - 8), w, h)

    def button_rects(self):
        fx, fy, fw, fh = self.rect
        btn_y = fy + fh - FOOTER_H + FOOTER_H - BTN_H - 12
        widths, keys = [BTN_W_SM, BTN_W, BTN_W, BTN_W_SM], ["cancel", "remove_sel", "add_sel", "done"]
        gap = (fw - sum(widths)) // (len(widths) + 1)
        x, out = fx + gap, []
        for w, key in zip(widths, keys):
            out.append((pygame.Rect(x, btn_y, w, BTN_H), key))
            x += w + gap
        return out

    # ------------------------------------------------------------------ the keys and the pointer, as _fe_handle_event
    def handle(self, event, pos):
        """One event, pos on the window's design surface (or None)."""
        if not self.open:
            return
        if event.type == pygame.KEYDOWN:
            # WARNING: as the program's explorer: it is worked with the mouse; Escape (Back) is its only key.
            if menu_nav.key_to_action(event.key) == menu_nav.BACK:
                self.close(False)
            return
        if pos is None:
            return
        mx, my = pos
        p = self._parts()
        left_rect = pygame.Rect(p["fx"], p["content_y"], LEFT_W, p["content_h"])
        items_rect = pygame.Rect(p["right_x"], p["items_y"], p["right_w"] - 12, p["items_h"])
        footer_rect = pygame.Rect(p["fx"], p["footer_y"], p["fw"], FOOTER_H)
        addloc = self._addloc_rect(p["rp_x"], p["rp_w"], p["content_y"], p["content_h"])
        rows_top = self._saved_rows_top(p["content_y"])
        rp_rows = pygame.Rect(p["rp_x"], rows_top, p["rp_w"], p["content_y"] + p["content_h"] - rows_top)
        n, visible = len(self.items), p["visible"]
        if event.type == pygame.MOUSEBUTTONDOWN:
            wheel = menu_nav.explorer_wheel_button(event.button, self.scroll, n, visible)
            if wheel is not None:
                self.scroll = wheel
                return
            if event.button != 1:
                return
            if menu_nav.explorer_hit(p["up"], mx, my):
                self.go_up()
                return
            if menu_nav.explorer_hit(addloc, mx, my):
                self.add_saved_location()
                return
            if menu_nav.explorer_hit(rp_rows, mx, my):
                places = self.saved_locations()
                i = menu_nav.explorer_row(my, rows_top, LEFT_ROW_H)
                if 0 <= i < len(places):
                    if menu_nav.explorer_in_remove_zone(mx, p["rp_x"] + p["rp_w"], LEFT_REMOVE_W):
                        self.remove_saved_location(places[i])
                    else:
                        self.navigate(places[i])
                return
            if menu_nav.explorer_hit(left_rect, mx, my):
                rows1, rows2 = self._left_layout(p["content_h"])
                pc, qa = self._left_items()
                y1 = p["content_y"] + LEFT_ROW_H
                y2 = y1 + rows1 * LEFT_ROW_H + LEFT_ROW_H
                for top, rows, lst, key in ((y1, rows1, pc, "pc"), (y2, rows2, qa, "qa")):
                    i = menu_nav.explorer_list_pick(my, top, rows, LEFT_ROW_H, len(lst), self.left_scroll[key])
                    if i is not None:
                        if i >= 0:
                            self.left_sel = lst[i]["path"]
                            self.navigate(lst[i]["path"])
                        return
            if menu_nav.explorer_hit(footer_rect, mx, my):
                key = menu_nav.explorer_button_at(self.button_rects(), mx, my)
                if key == "cancel":
                    self.close(False)
                elif key == "remove_sel":
                    self.remove_selected()
                elif key == "add_sel":
                    self.add_selected()
                elif key == "done":
                    self.close(True)
                return
            sb_x = p["right_x"] + p["right_w"] - 10
            if menu_nav.explorer_hit(menu_nav.explorer_scrollbar_track(sb_x, p["items_y"], p["items_h"]), mx, my):
                new, grab = menu_nav.explorer_scrollbar_press(mx, my, sb_x, p["items_y"], p["items_h"], n, visible, self.scroll)
                if new is not None:
                    self.scroll = new
                self.sb_grab = grab
                return
            if menu_nav.explorer_hit(items_rect, mx, my):
                i = menu_nav.explorer_row_at(my, items_rect.y, items_rect.bottom, ROW_H, self.scroll)
                shift, ctrl = menu_nav.explorer_modifiers(pygame.key.get_mods())
                self.sel, self.anchor = menu_nav.explorer_select(i, n, self.sel, self.anchor, shift, ctrl)
                if not (0 <= i < n) and not (shift or ctrl) and self.items:
                    # WARNING: as the program's explorer: a press under the last row starts a drag from the last row.
                    self.anchor = n - 1
                if 0 <= i < n:
                    now = int(time.monotonic() * 1000)
                    if menu_nav.explorer_double_click(now, self.last_click, self.last_idx, i) and self.items[i]["type"] == "dir":
                        self.navigate(self.items[i]["path"])
                        return
                    self.last_click, self.last_idx = now, i
                self.drag_start = self.drag_cur = (mx, my)
        elif event.type == pygame.MOUSEMOTION:
            buttons = getattr(event, "buttons", (0, 0, 0))
            if buttons[0] and self.sb_grab is not None:
                self.scroll = menu_nav.explorer_scrollbar_drag(my, self.sb_grab, p["items_y"], p["items_h"], n, visible)
                return
            if buttons[0] and self.drag_start:
                self.drag_cur = (mx, my)
                if menu_nav.explorer_drag_moved(self.drag_start, mx, my) and n:
                    scroll, self.sel, t = menu_nav.explorer_drag_step(my, items_rect.y, items_rect.bottom, ROW_H, n, visible, self.scroll,
                                                                      self.anchor, self.drag_t, int(time.monotonic() * 1000))
                    if t != self.drag_t:
                        self.scroll, self.drag_t = scroll, t
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.drag_start = self.drag_cur = self.sb_grab = None
        elif event.type == pygame.MOUSEWHEEL:
            if menu_nav.explorer_hit(left_rect, mx, my):
                rows1, rows2 = self._left_layout(p["content_h"])
                pc, qa = self._left_items()
                y1 = p["content_y"] + LEFT_ROW_H
                y2 = y1 + rows1 * LEFT_ROW_H + LEFT_ROW_H
                if menu_nav.explorer_in_band(my, y1, rows1 * LEFT_ROW_H):
                    self.left_scroll["pc"] = menu_nav.explorer_wheel(self.left_scroll["pc"], len(pc), rows1, event.y)
                elif menu_nav.explorer_in_band(my, y2, rows2 * LEFT_ROW_H):
                    self.left_scroll["qa"] = menu_nav.explorer_wheel(self.left_scroll["qa"], len(qa), rows2, event.y)
            else:
                self.scroll = menu_nav.explorer_wheel(self.scroll, n, visible, event.y)

    # ------------------------------------------------------------------ drawing, as _fe_render
    def draw(self, screen, rect, pointer):
        """Draws the explorer in rect (x, y, w, h) of the window's design surface; pointer is where the mouse is on it."""
        self.rect = pygame.Rect(rect)
        p = self._parts()
        fx, fy, fw, fh = p["fx"], p["fy"], p["fw"], p["fh"]
        mx, my = pointer if pointer else (-1, -1)
        UI_C, BG_C, PANEL_C, ITEM_BG, alpha = self.UI_C, self.BG_C, self.PANEL_C, self.ITEM_BG, self.alpha
        content_y, content_h, right_x, right_w = p["content_y"], p["content_h"], p["right_x"], p["right_w"]
        rp_x, rp_w, items_y, items_h, footer_y, tb_y = p["rp_x"], p["rp_w"], p["items_y"], p["items_h"], p["footer_y"], p["tb_y"]

        bg = pygame.Surface((fw, fh), pygame.SRCALPHA)
        bg.fill(BG_C + (alpha,))
        screen.blit(bg, (fx, fy))
        title_bar = pygame.Surface((fw, TITLE_H), pygame.SRCALPHA)
        title_bar.fill(UI_C + (80,))
        screen.blit(title_bar, (fx, fy))
        t = _font(20).render(self.title, True, TEXT_WHITE)
        screen.blit(t, (fx + 12, fy + (TITLE_H - t.get_height()) // 2))

        pygame.draw.rect(screen, BAR_BG, (fx, tb_y, fw, TOOLBAR_H))
        up = p["up"]
        pygame.draw.rect(screen, UI_C if up.collidepoint(mx, my) else UP_BUTTON, up)
        pygame.draw.rect(screen, UI_C, up, 1)
        u = _font(UP_FONT).render("UP ^", True, TEXT_WHITE)
        screen.blit(u, (up.x + (up.w - u.get_width()) // 2, up.y + (up.h - u.get_height()) // 2))
        path_box = pygame.Rect(up.right + 6, tb_y + (TOOLBAR_H - 30) // 2, fw - (up.right + 6 - fx) - 6, 30)
        pygame.draw.rect(screen, PATH_BG, path_box)
        pygame.draw.rect(screen, PATH_EDGE, path_box, 1)
        pl = _font(MIN_FONT).render(self.cwd if self.cwd else "Computer", True, UI_C)
        clip = screen.get_clip()
        screen.set_clip(path_box.inflate(-8, 0))
        screen.blit(pl, (path_box.x + 4, path_box.y + (path_box.h - pl.get_height()) // 2))
        screen.set_clip(clip)

        lp = pygame.Surface((LEFT_W, content_h), pygame.SRCALPHA)
        lp.fill(PANEL_C + (alpha,))
        screen.blit(lp, (fx, content_y))
        pygame.draw.line(screen, DIVIDER, (fx + LEFT_W, content_y), (fx + LEFT_W, content_y + content_h), 1)
        rows1, rows2 = self._left_layout(content_h)
        pc, qa = self._left_items()
        y1 = content_y + LEFT_ROW_H
        y2 = y1 + rows1 * LEFT_ROW_H
        self._draw_left(screen, fx, "This PC", content_y, y1, rows1, pc, "pc", mx, my)
        self._draw_left(screen, fx, "Quick Access", y2, y2 + LEFT_ROW_H, rows2, qa, "qa", mx, my)

        pygame.draw.rect(screen, COLUMN_HEADER_BG, (right_x, content_y, right_w, COL_H))
        pygame.draw.line(screen, LINE, (right_x, content_y + COL_H - 1), (right_x + right_w, content_y + COL_H - 1), 1)
        name = _font(MIN_FONT).render("Name", True, TEXT_GREY)
        screen.blit(name, (right_x + 8, content_y + (COL_H - name.get_height()) // 2))

        self._draw_saved(screen, rp_x, rp_w, content_y, content_h, mx, my)

        ib = pygame.Surface((right_w, items_h), pygame.SRCALPHA)
        ib.fill(ITEM_BG + (alpha,))
        screen.blit(ib, (right_x, items_y))
        self._draw_rows(screen, p, mx, my)

        sb_x = right_x + right_w - 10
        pygame.draw.rect(screen, SCROLL_TRACK, (sb_x, items_y, 8, items_h))
        ty, th = menu_nav.explorer_thumb(items_y, items_h, len(self.items), p["visible"], self.scroll)
        pygame.draw.rect(screen, UI_C, (sb_x, ty, menu_nav.EXPLORER_SB_WIDTH, th))

        if self.drag_start and self.drag_cur:
            (sx, sy), (ex, ey) = self.drag_start, self.drag_cur
            if abs(ex - sx) > 3 or abs(ey - sy) > 3:
                box = pygame.Rect(min(sx, ex), min(sy, ey), max(1, abs(ex - sx)), max(1, abs(ey - sy)))
                shade = pygame.Surface(box.size, pygame.SRCALPHA)
                shade.fill(UI_C + (40,))
                screen.blit(shade, box.topleft)
                pygame.draw.rect(screen, UI_C, box, 1)

        pygame.draw.line(screen, UI_C, (fx, footer_y), (fx + fw, footer_y), 1)
        pygame.draw.rect(screen, BAR_BG, (fx, footer_y, fw, FOOTER_H))
        # WARNING: as the program's explorer for the Organizer's picks (owner 2026-12-09): the footer shows no count line.
        for r, key in self.button_rects():
            hover = r.collidepoint(mx, my)
            colour = {"cancel": CANCEL_HOVER if hover else CANCEL, "remove_sel": REMOVE_BUTTON_HOVER if hover else REMOVE_BUTTON,
                      "done": UI_C if hover else DONE}.get(key, ADD_BUTTON_HOVER if hover else ADD_BUTTON)
            pygame.draw.rect(screen, colour, r)
            pygame.draw.rect(screen, UI_C, r, 1)
            dark = colour[0] * 299 + colour[1] * 587 + colour[2] * 114 > 128000
            bl = _font(19).render(BUTTON_LABELS[key], True, (0, 0, 0) if dark else TEXT_WHITE)
            screen.blit(bl, (r.x + (r.w - bl.get_width()) // 2, r.y + (r.h - bl.get_height()) // 2))

        if self.reading and time.monotonic() - self.reading_since >= READING_SHOWN_AFTER_S:
            self._draw_busy(screen, "READING FOLDER...")
        if self.banner and time.monotonic() < self.banner_until:
            b = _font(MIN_FONT).render(self.banner, True, TEXT_WHITE)
            bw, bh = b.get_width() + 30, b.get_height() + 14
            bx = fx + (fw - bw) // 2
            pygame.draw.rect(screen, BANNER_BG, (bx, fy + 10, bw, bh))
            pygame.draw.rect(screen, UI_C, (bx, fy + 10, bw, bh), 2)
            screen.blit(b, (bx + 15, fy + 17))
        pygame.draw.rect(screen, UI_C, (fx, fy, fw, fh), 2)

    def _draw_left(self, screen, fx, header, hdr_y, top, rows, lst, key, mx, my):
        pygame.draw.rect(screen, SECTION_HEADER_BG, (fx, hdr_y, LEFT_W, LEFT_ROW_H))
        h = _font(MIN_FONT).render("  " + header.upper(), True, SECTION_HEADER_TEXT)
        screen.blit(h, (fx + 2, hdr_y + (LEFT_ROW_H - h.get_height()) // 2))
        n = len(lst)
        self.left_scroll[key] = scroll = max(0, min(max(0, n - rows), self.left_scroll[key]))
        row_w = LEFT_W - 12
        for r in range(rows):
            i = scroll + r
            if i >= n:
                break
            item, y = lst[i], top + r * LEFT_ROW_H
            hover = fx <= mx < fx + LEFT_W and y <= my < y + LEFT_ROW_H
            active = item["path"] == self.left_sel
            if active:
                pygame.draw.rect(screen, self.SEL_C, (fx, y, row_w, LEFT_ROW_H))
            elif hover:
                shade = pygame.Surface((row_w, LEFT_ROW_H), pygame.SRCALPHA)
                shade.fill(self.UI_C + (45,))
                screen.blit(shade, (fx, y))
            lbl = _font(LEFT_ITEM_FONT).render("    " + item["label"], True, TEXT_WHITE if (active or hover) else ITEM_TEXT)
            clip = screen.get_clip()
            screen.set_clip(pygame.Rect(fx, y, row_w, LEFT_ROW_H))
            screen.blit(lbl, (fx + 2, y + (LEFT_ROW_H - lbl.get_height()) // 2))
            screen.set_clip(clip)
        height = rows * LEFT_ROW_H
        if height > 0:
            sb_x = fx + LEFT_W - 10
            pygame.draw.rect(screen, SCROLL_TRACK, (sb_x, top, 8, height))
            if n > rows and rows > 0:
                th = max(20, height * rows // max(1, n))
                ty = top + (height - th) * scroll // max(1, n - rows)
            else:
                th, ty = height, top
            pygame.draw.rect(screen, self.UI_C, (sb_x, ty, 8, th))

    def _draw_saved(self, screen, rp_x, rp_w, content_y, content_h, mx, my):
        panel = pygame.Surface((rp_w, content_h), pygame.SRCALPHA)
        panel.fill(self.PANEL_C + (self.alpha,))
        screen.blit(panel, (rp_x, content_y))
        pygame.draw.line(screen, LINE, (rp_x, content_y), (rp_x, content_y + content_h), 1)
        pygame.draw.rect(screen, SECTION_HEADER_BG, (rp_x, content_y, rp_w, ADDLOC_HDR_H))
        h = _font(MIN_FONT).render("SAVED LOCATIONS", True, SECTION_HEADER_TEXT)
        screen.blit(h, (rp_x + (rp_w - h.get_width()) // 2, content_y + (ADDLOC_HDR_H - h.get_height()) // 2))
        top, bottom = self._saved_rows_top(content_y), content_y + content_h
        for i, path in enumerate(self.saved_locations()):
            y = top + i * LEFT_ROW_H
            if y + LEFT_ROW_H > bottom:
                break
            row_w = rp_w - LEFT_REMOVE_W
            hover = rp_x <= mx < rp_x + rp_w and y <= my < y + LEFT_ROW_H
            if hover:
                shade = pygame.Surface((row_w, LEFT_ROW_H), pygame.SRCALPHA)
                shade.fill(self.UI_C + (45,))
                screen.blit(shade, (rp_x, y))
            lbl = _font(LEFT_ITEM_FONT).render("  " + (os.path.basename(path.rstrip("\\/")) or path), True, TEXT_WHITE if hover else ITEM_TEXT)
            clip = screen.get_clip()
            screen.set_clip(pygame.Rect(rp_x, y, row_w, LEFT_ROW_H))
            screen.blit(lbl, (rp_x + 2, y + (LEFT_ROW_H - lbl.get_height()) // 2))
            screen.set_clip(clip)
            rm = pygame.Rect(rp_x + rp_w - LEFT_REMOVE_W, y, LEFT_REMOVE_W, LEFT_ROW_H)
            on_rm = rm.collidepoint(mx, my)
            if on_rm:
                shade = pygame.Surface(rm.size, pygame.SRCALPHA)
                shade.fill(REMOVE_LOCATION_HOVER_TINT)
                screen.blit(shade, rm.topleft)
            minus = _font(19).render("-", True, REMOVE_LOCATION_HOVER if on_rm else REMOVE_LOCATION)
            screen.blit(minus, (rm.x + (rm.w - minus.get_width()) // 2, rm.y + (rm.h - minus.get_height()) // 2))
        add = self._addloc_rect(rp_x, rp_w, content_y, content_h)
        pygame.draw.rect(screen, ADD_BUTTON_HOVER if add.collidepoint(mx, my) else ADD_BUTTON, add)
        pygame.draw.rect(screen, self.UI_C, add, 1)
        a = _font(MIN_FONT).render("+ Add Location", True, TEXT_WHITE)
        screen.blit(a, (add.x + (add.w - a.get_width()) // 2, add.y + (add.h - a.get_height()) // 2))

    def _draw_rows(self, screen, p, mx, my):
        right_x, right_w, items_y = p["right_x"], p["right_w"], p["items_y"]
        width = right_w - 12
        checked_dirs = set()
        for c in self.checked:
            d = os.path.dirname(c)
            while d and d not in checked_dirs:
                checked_dirs.add(d)
                up = os.path.dirname(d)
                if up == d:
                    break
                d = up
        checked_dirs = {os.path.normpath(d) for d in checked_dirs}
        checked = {os.path.normpath(c) for c in self.checked}
        try:
            import ui
        except Exception as exc:
            ui = None
            log.info("[ORGANIZER EXPLORER] the program's folder and file pictures could not be loaded: %s", exc)
        for r in range(p["visible"]):
            i = self.scroll + r
            if i >= len(self.items):
                break
            item, y = self.items[i], items_y + r * ROW_H
            is_dir = item["type"] == "dir"
            path = os.path.normpath(item.get("path", ""))
            is_sel, is_chk = i in self.sel, path in checked
            inside = is_dir and path in checked_dirs
            hover = right_x <= mx < right_x + width and y <= my < y + ROW_H and not self.drag_start
            if r % 2 == 1:
                shade = pygame.Surface((width, ROW_H), pygame.SRCALPHA)
                shade.fill(ALT_ROW_TINT)
                screen.blit(shade, (right_x, y))
            if is_sel or hover:
                shade = pygame.Surface((width, ROW_H), pygame.SRCALPHA)
                shade.fill(self.SEL_C + (185,) if is_sel else self.UI_C + (35,))
                screen.blit(shade, (right_x, y))
            ink = SELECTED_TEXT if is_sel else self.UI_C if (is_chk or inside) else TEXT_WHITE
            # WARNING: as the program's explorer (owner 2026-12-10): the blue folder picture, washed in the theme colour when something inside it was added, and the media picture for a video or song.
            pic = None
            if ui is not None:
                try:
                    pic = ui.browser_icon(ui.browser_icon_kind(item["name"], is_dir), ICON_H, tint=self.UI_C if (is_dir and (is_chk or inside)) else None)
                except Exception as exc:
                    log.info("[ORGANIZER EXPLORER] a row's picture could not be drawn: %s", exc)
            icon_y = y + (ROW_H - ICON_H) // 2
            if pic is not None:
                screen.blit(pic, (right_x + 4, icon_y))
            elif is_dir:
                colour = self.UI_C if (is_chk or inside) else TEXT_GREY
                pygame.draw.rect(screen, colour, (right_x + 4, icon_y, ICON_W - 5, 3))
                pygame.draw.rect(screen, colour, (right_x + 4, icon_y + 3, ICON_W, ICON_H - 3))
            lbl = _font(ITEM_FONT).render(("[+] " if is_chk else "") + item["name"], True, ink)
            clip = screen.get_clip()
            screen.set_clip(pygame.Rect(right_x + 4, y, width, ROW_H))
            screen.blit(lbl, (right_x + 4 + ICON_W + ICON_GAP, y + (ROW_H - lbl.get_height()) // 2))
            screen.set_clip(clip)

    def _draw_busy(self, screen, label):
        fx, fy, fw, fh = self.rect
        lbl = _font(BUSY_FONT).render(label, True, self.UI_C)
        box_w = min(max(BUSY_MIN_W, lbl.get_width() + 60), max(100, fw - 20))
        bx, by = fx + (fw - box_w) // 2, fy + (fh - BUSY_H) // 2
        dim = pygame.Surface((fw, fh), pygame.SRCALPHA)
        dim.fill(BUSY_DIM)
        screen.blit(dim, (fx, fy))
        pygame.draw.rect(screen, self.PANEL_C, (bx, by, box_w, BUSY_H))
        pygame.draw.rect(screen, self.UI_C, (bx, by, box_w, BUSY_H), 2)
        screen.blit(lbl, (bx + (box_w - lbl.get_width()) // 2, by + 22))
        track_w, tx, ty = box_w - 40, bx + 20, by + BUSY_H - 22 - BUSY_BAR_H
        pygame.draw.rect(screen, self.BG_C, (tx, ty, track_w, BUSY_BAR_H))
        pygame.draw.rect(screen, self.UI_C, (tx, ty, track_w, BUSY_BAR_H), 1)
        chunk = max(30, track_w // 3)
        phase = (time.monotonic() % 1.1) / 1.1 * 2
        phase = 2 - phase if phase > 1 else phase
        pygame.draw.rect(screen, self.UI_C, (tx + int((track_w - chunk) * phase), ty, chunk, BUSY_BAR_H))
