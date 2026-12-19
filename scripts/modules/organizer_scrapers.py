"""organizer_scrapers.py: the Organizer menu's Scrapers page: Games, Videos, Music and Captions, their buttons, the list, the covers
and the big picture (organizer_menu draws its frame; tools/scrapers.py does the work)."""
import io
import logging
import os
import threading
import time

import pygame

import organizer_menu as M

log = logging.getLogger("retro_tv.organizer_menu")

try:
    import performance_governor as _gov
except Exception as _gov_error:
    _gov = None
    log.warning("[ORGANIZER] performance_governor could not be imported (%s); the fallback numbers are used", _gov_error)

# WARNING: the fallback numbers below must match the ORGANIZER_SCRAPERS_* values in performance_governor.py; they are used only when that module fails to import.
THUMB_PX = getattr(_gov, "ORGANIZER_SCRAPERS_THUMB_PX", 92) if _gov is not None else 92
THUMBS_MAX = getattr(_gov, "ORGANIZER_SCRAPERS_THUMBS_MAX", 600) if _gov is not None else 600
LIST_PX = getattr(_gov, "ORGANIZER_SCRAPERS_LIST_PX", 330) if _gov is not None else 330
LIST_LIMITS = (getattr(_gov, "ORGANIZER_SCRAPERS_LIST_MIN_PX", 180) if _gov is not None else 180,
               getattr(_gov, "ORGANIZER_SCRAPERS_LIST_MAX_PX", 640) if _gov is not None else 640)
BIG_SHARE = getattr(_gov, "ORGANIZER_SCRAPERS_BIG_SHARE", 0.40) if _gov is not None else 0.40
BIG_SHAPES = {"Music": 1.0, "*": 0.72}
LOOK_AGAIN_S = getattr(_gov, "ORGANIZER_SCRAPERS_LOOK_AGAIN_S", 3.0) if _gov is not None else 3.0
INDENT_PX = getattr(_gov, "ORGANIZER_SCRAPERS_INDENT_PX", 16) if _gov is not None else 16
ICON_PX = getattr(_gov, "ORGANIZER_SCRAPERS_ROW_ICON_PX", 16) if _gov is not None else 16
WHEEL_STEP_S = getattr(_gov, "ORGANIZER_SCRAPERS_WHEEL_STEP_S", 0.08) if _gov is not None else 0.08
PARTS = ("Games", "Videos", "Music", "Captions")
PICTURE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
DISC_IMAGE_EXTS = (".iso", ".img", ".bin", ".cue", ".nrg", ".mdf", ".mds")
NOT_FOUND_TEXT = "Not Found"
# WARNING: owner 2026-12-17 ("make sure everything says what it should when an error goes off"): an item no scrape has looked for yet has no cover yet; Not Found is only for one a scrape looked for and found none.
NO_COVER_TEXT = "No Cover Yet"
PICK_TEXT = "More than one match: press SCRAPE to pick"
# WARNING: owner 2026-12-17 ("for captions, i guess show the words instead of the image in the far right box"): the Captions page's right box shows the picked video's caption file, a line for each caption with its time.
NO_CAPTIONS_TEXT = "No Captions Yet"
CAPTIONS_NOT_FOUND_TEXT = "No Captions Found"
HIDDEN_TEXT = "HIDDEN"
TMDB_KEY_SHEET_TEXT = "Movies are looked up with this program's own TMDB key. To use your own key instead, paste it here (free at themoviedb.org). Leave it empty to use the program's key again."
TMDB_NO_BUILT_IN_TEXT = "This copy has no TMDB key of its own, so movies are not looked up until you paste yours here (free at themoviedb.org)."
SUBDL_KEY_SHEET_TEXT = "Captions are looked up with this program's own SubDL key. To use your own key instead, paste it here (free at subdl.com). Leave it empty to use the program's key again."
SUBDL_NO_BUILT_IN_TEXT = "Captions are looked up on SubDL, which needs a key: paste yours here (free at subdl.com). Until then SCRAPE finds no caption files."
KEY_SAVED_TEXT = "%s: your own key is used."
KEY_BUILT_IN_TEXT = "%s: the program's own key is used."
KEY_NONE_TEXT = "%s: no key is set, so nothing is looked up there."



# WARNING: TMDB's own wording (themoviedb.org/api-terms-of-use, Attribution); its logo is one of TMDB's approved files, kept unchanged in images/credits.
TMDB_NOTICE = "This program uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB."
TMDB_LOGO_NAMES = ("tmdb_logo.png", "tmdb_logo.svg")


def tmdb_logo_path():
    """TMDB's logo file in images/credits, or None when it is not there."""
    try:
        import media
        folder = os.path.join(media.resolve_main_dir(), "images", "credits")
    except Exception as _failed:
        log.debug("[ORGANIZER] the images folder could not be found: %s", _failed)
        return None
    for name in TMDB_LOGO_NAMES:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    return None

class ScrapersPage:
    """The Scrapers page's state, drawing and clicks."""

    @property
    def sel(self):
        return self._sel

    @sel.setter
    def sel(self, path):
        # WARNING: owner 2026-12-19 ("the right image area between games and videos holds the game image on the video page and video on the game page"): the picture shown remembers the tab it was picked on, and the box draws it only on that tab.
        self._sel = path
        self._sel_part = getattr(self, "_tag_part", None) or getattr(self, "part", None)

    def __init__(self):
        from tools import scrapers
        self.sc = scrapers
        self.part = "Games"
        self.running, self._stop, self._look_due, self.loading_choices = False, False, None, False
        self._refreshing, self._refresh_again, self._looked_at = False, False, 0.0
        self.status, self.fraction = "", None
        self.consoles, self.console_i, self.scope_one = [], 0, None
        self.video_sources = {k: bool(self._cfg("scrapers.video." + k, True)) for k in ("tmdb", "tvmaze")}
        self.items, self.flags, self.tree, self.roots = [], {}, None, []
        self.hidden, self.hidden_folders = set(), set()
        self.open_folders, self.rows, self.folders_of = set(), [], {}
        self.item_i, self.group_pick, self.pick_later = None, None, None
        self.first_row, self.first_thumb = 0, 0
        self.pictures, self.thumbs = [], {}
        self.mode, self.sel, self.for_item, self.choices, self.choice_i, self.on_choice = "picture", None, None, [], 0, None
        self.problem_text, self._tab_pictures, self._choices_part = "", {}, None
        self.name_box = M.TextBox(on_enter=lambda _t: self._scrape_named())
        widths = self._cfg("scrapers.view_widths", {}) or {}
        self.list_w = int(widths.get("list", LIST_PX))
        self.layout = {}
        try:
            self.consoles = self.sc.consoles_with_games()
        except Exception as exc:
            log.error("[ORGANIZER] the consoles with games could not be read: %s", exc, exc_info=True)
        threading.Thread(target=self._covers_small_once, name="OrganizerCoversSmall", daemon=True).start()

    def _covers_small_once(self):
        """The covers kept before are gone through once: each kept smaller and each picture once."""
        try:
            self.sc.keep_covers_small_once()
        except Exception as exc:
            log.error("[ORGANIZER] the covers could not be gone through: %s", exc, exc_info=True)

    @staticmethod
    def _cfg(key, default):
        import config as C
        v = C.get(key)
        return default if v is None else v

    @staticmethod
    def _set_cfg(key, value):
        import config as C
        C.set(key, value)

    # ========================================================================
    # SECTION: Showing a part
    # ========================================================================

    def show(self, name):
        if name not in PARTS:
            name = "Games"
        if name != self.part:
            self.open_folders = set()
            self.item_i, self.group_pick, self.first_row = None, None, 0
            # WARNING: owner 2026-12-18 ("video image to right side, when switching to music tab, is showing up in the musics image spot"): each tab keeps its own picture box; leaving a tab keeps its box (a search still loading there included) and the tab shown gets back its own, or an empty one.
            self._tab_pictures[self.part] = self._picture_state()
            # WARNING: owner 2026-12-19 ("need a better clear of one menu to the next in the organizer"): the tab shown starts with an empty box; only a search of its own still loading, or its choices still to pick from, comes back.
            back = self._tab_pictures.pop(name, None)
            self._set_picture_state(back if back is not None and back[0] in UNFINISHED_BOX_MODES else None, name)
            self.name_box.set("")
            if not self.running:
                self.status = ""
        self.part = name
        self._show_covers()
        self._look_on_open(name)

    def _picture_state(self):
        """What the picture box shows on this tab, kept while another tab is shown."""
        return (self.mode, self.sel, self.for_item, list(self.choices), self.choice_i, self.on_choice, self.problem_text, self._sel_part)

    def _set_picture_state(self, state, part=None):
        """Puts back a tab's picture box (an empty one for `part`, the tab shown, when state is None)."""
        if state is None:
            state = ("picture", None, None, [], 0, None, "", part or self.part)
        self.mode, self._sel, self.for_item, self.choices, self.choice_i, self.on_choice, self.problem_text, self._sel_part = state
        self._choice_img_key = None

    def arrived(self):
        self._show_covers()

    def leaving(self):
        self.name_box.focused() and M._menu.update(focus=None)

    def _look_on_open(self, name):
        if self.running:
            self._look_due = name
            return
        self._look_due = None
        if name == "Games":
            self._run(lambda p, s: self.sc.sort_all_folders(p, s), lambda _found: self._consoles_again())
        else:
            self._find(name)

    def _find(self, part):
        import found_media
        made = self.sc.found_age(part)
        if made is not None and made < found_media.STALE_S:
            self._show_covers()
            return
        log.info("[ORGANIZER] the shared %s list is %s; it is looked for now", "CD" if part == "Music" else "video",
                 "missing" if made is None else "%.0f minutes old" % (made / 60.0))
        work = self.sc.find_cds if part == "Music" else self.sc.find_videos
        if made is not None:
            self._show_covers()
        self._run(lambda p, s: work(p, s), lambda _found: self._show_covers())

    def _shown_console(self):
        return self.consoles[self.console_i % len(self.consoles)] if self.consoles else None

    def _consoles_again(self):
        shown, one = self._shown_console(), self.scope_one
        try:
            self.consoles = self.sc.consoles_with_games()
        except Exception as exc:
            log.error("[ORGANIZER] the consoles with games could not be read: %s", exc, exc_info=True)
            self.consoles = []
        self.console_i = self.consoles.index(shown) if shown in self.consoles else 0
        self.scope_one = one if one in self.consoles else None
        self._show_covers()

    def _pick_console(self, i):
        if i >= 0 and self.consoles:
            self.console_i = i % len(self.consoles)
            self.scope_one = self.consoles[self.console_i]
        else:
            self.scope_one = None
        self._show_covers()

    def _step_console(self, d):
        if self.consoles:
            self.console_i = (self.console_i + d) % len(self.consoles)
            self.item_i, self.group_pick, self.first_row = None, None, 0
            # WARNING: Wine test 2026-12-18: the big picture of the console shown before stayed up beside the next console's list; it clears until a game of this one is picked.
            if not self.running:
                self.mode, self.sel, self.choices, self.on_choice = "picture", None, [], None
                self.name_box.set("")
            self._show_covers()

    def _cover_folders(self):
        try:
            box = os.path.join(self.sc.main_dir(), "images", "boxart")
        except Exception as exc:
            M._carried("organizer_scrapers._cover_folders", exc)
            return []
        if self.part == "Games":
            shown = self._shown_console()
            return [os.path.join(box, shown)] if shown else []
        return {"Videos": [os.path.join(box, "DVDs")], "Music": [os.path.join(box, "CDs")]}.get(self.part, [])

    def _items_of(self, part, shown):
        if part == "Games":
            return [tuple(g) for g in self.sc.games([shown], with_ignored=True)] if shown else []
        if part == "Videos":
            return self.sc.video_items(with_hidden=True)
        if part == "Music":
            return self.sc.cd_items(with_hidden=True)
        return self.sc.caption_items()

    def _show_covers(self):
        """The list and covers of the part (and console) shown, worked out on a thread and taken in on the screen's thread."""
        if self._refreshing:
            self._refresh_again = True
            return
        self._refreshing, self._refresh_again = True, False
        part, shown, folders = self.part, self._shown_console(), self._cover_folders()

        def work():
            items, flags, tree, roots, hidden, hidden_folders, pics = [], {}, None, [], set(), set(), []
            try:
                items = [tuple(i) for i in self._items_of(part, shown)]
                flags = self.sc.caption_flags(items) if part == "Captions" else self.sc.covers_of(items)
                roots = self.sc.part_folders(part)
                tree = self.sc.folder_tree(items, roots)
                hidden, hidden_folders = self.sc.hidden_rows(items, _folder_paths(tree))
                order = [flags.get(it) for it in _items_in_order(tree, items)] if part != "Captions" else []
                pics = _pictures(folders, [o for o in order if isinstance(o, str)])
                for p, _t in pics:
                    M.picture(p, THUMB_PX, THUMB_PX)
            except Exception as exc:
                log.error("[ORGANIZER] the %s list could not be made: %s", part, exc, exc_info=True)

            def back():
                self._refreshing = False
                if part == self.part:
                    self._take_list(items, flags, tree, roots, hidden, hidden_folders, pics)
                if self._refresh_again or part != self.part:
                    self._show_covers()
            M.post(back)
        threading.Thread(target=work, name="OrganizerScrapersList", daemon=True).start()

    def _take_list(self, items, flags, tree, roots, hidden, hidden_folders, pics):
        picked = self.picked()
        if self.group_pick is not None and self.group_pick not in _folder_paths(tree):
            self.group_pick = None
        self.items, self.flags, self.tree, self.roots = items, dict(flags or {}), tree, list(roots or [])
        self.hidden, self.hidden_folders, self.pictures = set(hidden), set(hidden_folders), pics
        self.item_i = items.index(picked) if picked in items else None
        if self.item_i is None and self.mode not in ("busy", "choose"):
            self.name_box.set("")
        self._build_rows()
        later, self.pick_later = self.pick_later, None
        if later is not None and later in items:
            self._select(items.index(later))
        elif self.item_i is not None and self.mode in ("notfound", "nocover", "topick") and self.flags.get(items[self.item_i]) and self.part != "Captions":
            self._show_item_picture(items[self.item_i])
        paths = [p for p, _t in pics]
        if self.mode == "picture" and self.sel not in paths and not (self.sel and os.path.isfile(self.sel)):
            self.sel = paths[0] if paths else None

    def _build_rows(self):
        rows, self.folders_of = [], {}
        if not self.tree:
            self.rows = [("item", i, 0) for i in range(len(self.items))]
            return
        index = {g: i for i, g in enumerate(self.items)}

        def walk(nodes, depth, above, shown):
            for r in nodes:
                if r[0] == "item":
                    i = index.get(tuple(r[1]))
                    if i is None:
                        continue
                    self.folders_of[i] = above
                    if shown:
                        rows.append(("item", i, depth))
                    continue
                _f, path, name, kids, count = r
                if shown:
                    rows.append(("group", path, depth, name, count))
                walk(kids, depth + 1, above + [path], shown and path in self.open_folders)
        walk(self.tree, 0, [], True)
        self.rows = rows

    # ========================================================================
    # SECTION: The row picked and the buttons that follow it
    # ========================================================================

    def picked(self):
        return self.items[self.item_i] if self.item_i is not None and self.item_i < len(self.items) else None

    def picked_row(self):
        if self.group_pick is not None:
            return ("folder", self.group_pick)
        item = self.picked()
        return ("item", item) if item is not None else None

    def _row_state(self):
        """(HIDE lit, UNHIDE lit, REMOVE FOLDER lit) for the row picked."""
        if self.running or self.part == "Captions":
            return False, False, False
        try:
            import media_folders
            row = self.picked_row()
            if row is None:
                return False, False, False
            what = row[1] if row[0] == "folder" else str(row[1][2] or "")
            main = next((r for r in self.roots if what and media_folders.inside(what, r)), "")
            is_main = row[0] == "folder" and bool(main) and media_folders.inside(main, row[1])
            hidden = row[1] in self.hidden_folders if row[0] == "folder" else row[1] in self.hidden
            return (not hidden and not is_main), bool(self.sc.hidden_itself(row[1])), is_main
        except Exception as exc:
            M._carried("organizer_scrapers._row_state", exc)
            return False, False, False

    def _select(self, i):
        self.item_i, self.group_pick = i, None
        item = self.items[i]
        self.name_box.set(self._search_words(item))
        self._show_item_picture(item)
        r_i = self._row_of(i)
        shown = self.layout.get("rows_shown", 10)
        if not self.first_row <= r_i < self.first_row + shown:
            self.first_row = max(0, r_i - 2)

    def _search_words(self, item):
        """The words the name box starts with: a game's name; for a video, the title its file name gives ("THE_SIMPSONS_S1E4" is "THE SIMPSONS"), as SCRAPE ALL searches."""
        # WARNING: Wine test 2026-12-18: SCRAPE beside the box searched TVmaze for the raw file name and found nothing; SCRAPE ALL searched the title.
        if item[0] in ("DVD", "CAPTIONS"):
            try:
                return str(self.sc.what_video(item[2])[1] or item[1])
            except Exception as exc:
                M._carried("organizer_scrapers._search_words", exc)
        return item[1]

    def _row_of(self, i):
        for r_i, r in enumerate(self.rows):
            if r[0] == "item" and r[1] == i:
                return r_i
        if self.tree and self.folders_of.get(i):
            self.open_folders.update(self.folders_of[i])
            self._build_rows()
            return next((k for k, x in enumerate(self.rows) if x[0] == "item" and x[1] == i), 0)
        return 0

    def _show_item_picture(self, item):
        cover = self.flags.get(tuple(item)) if self.part != "Captions" else None
        self.for_item, self.choices, self.on_choice = tuple(item), [], None
        if self.part == "Captions":
            self.words_first = 0
            try:
                path = self.sc.caption_file(item[2])
                looked = self.sc.item_not_found(tuple(item))
            except Exception as exc:
                M._carried("organizer_scrapers._show_item_picture (captions)", exc)
                path, looked = "", False
            self.mode, self.sel = ("words", path) if path else (("notfound" if looked else "nocover"), None)
            return
        if cover:
            self.mode, self.sel = "picture", cover
        else:
            try:
                looked = self.part != "Captions" and self.sc.item_not_found(tuple(item))
                choose = self.part != "Captions" and self.sc.item_to_pick(tuple(item))
            except Exception as exc:
                M._carried("organizer_scrapers._show_item_picture", exc)
                looked = choose = False
            self.mode, self.sel = ("topick" if choose else "notfound" if looked else "nocover"), None

    # ========================================================================
    # SECTION: The buttons' work
    # ========================================================================

    def _hide(self):
        row = self.picked_row()
        if row is None or self.running:
            return
        try:
            self.sc.hide_folder(row[1]) if row[0] == "folder" else self.sc.ignore_item(row[1])
        except Exception as exc:
            log.error("[ORGANIZER] HIDE failed for %s: %s", row[1], exc, exc_info=True)
            return
        # WARNING: owner 2026-12-18 ("hiding folders ... was laggy"): the row shows HIDDEN at once; the list made again on its thread follows.
        if row[0] == "folder":
            top = os.path.normcase(os.path.normpath(row[1]))
            self.hidden_folders |= {p for p in _folder_paths(self.tree) if p == row[1] or os.path.normcase(os.path.normpath(p)).startswith(top + os.sep)}
            self.hidden |= {it for it in self.items if os.path.normcase(os.path.normpath(str(it[2]))).startswith(top + os.sep)}
        else:
            self.hidden.add(row[1])
        self._build_rows()
        self._show_covers()

    def _unhide(self):
        row = self.picked_row()
        if row is None or self.running:
            return
        try:
            self.sc.unhide_row(row[1])
        except Exception as exc:
            log.error("[ORGANIZER] UNHIDE failed for %s: %s", row[1], exc, exc_info=True)
            return
        self._show_covers()

    def _add_folder(self):
        part = self.part
        pick = M.hook("pick_folder")
        if pick is None:
            log.warning("[ORGANIZER] ADD FOLDER: the program's folder chooser is not hooked up")
            return

        def got(picked):
            added = [p for p in (picked or []) if self.sc.add_part_folder(part, p) == "added"]
            if not added:
                return
            if part == "Games":
                def sort_each(progress, stop):
                    for p in added:
                        if stop():
                            break
                        self.sc.sort_folder(p, progress, stop)
                self._run(sort_each, lambda _found: self._consoles_again())
            else:
                self._find(part)
        pick("ADD FOLDER", got)

    def _remove_folder(self):
        row = self.picked_row()
        if row is None or row[0] != "folder" or self.running:
            return
        if not self.sc.remove_part_folder(self.part, row[1]):
            return
        self.group_pick, self.item_i = None, None
        if self.part == "Games":
            self._consoles_again()
        else:
            self._find(self.part)

    def _flip_source(self, key):
        on = not self.video_sources[key]
        if not on and not any(v for k, v in self.video_sources.items() if k != key):
            return
        self.video_sources[key] = on
        self._set_cfg("scrapers.video." + key, on)

    def _sources(self):
        return tuple(k for k, v in self.video_sources.items() if v) or ("tmdb", "tvmaze")

    def _scrape_folder(self):
        """SCRAPE FOLDER (Videos, Music, Captions): SCRAPE ALL for the items in the folder row picked and its folders."""
        if self.group_pick is None or self.running:
            return
        top = os.path.normcase(os.path.normpath(self.group_pick)) + os.sep
        self._scrape_all(only=[it for it in self.items if os.path.normcase(os.path.normpath(str(it[2]))).startswith(top)])

    def _scrape_all(self, only=None):
        if self.part == "Games":
            scope = [self.scope_one] if self.scope_one else list(self.consoles)
            self._run(lambda p, s: self.sc.scan_games(scope, p, s, lambda c, g: None),
                      lambda r: (self._done_not(r[0], r[1], "(%d TO PICK: PRESS SCRAPE ON EACH)" % len(r[2]) if r[2] else ""), self._show_covers()))
        elif self.part == "Captions":
            items = list(self.items) if only is None else list(only)
            self._run(lambda p, s: self.sc.scrape_captions_list(items, p, s, lambda it: None),
                      lambda r: (self._done_not(r[0], r[1], r[3]), self._show_covers()))
        else:
            listed = self.sc.video_items if self.part == "Videos" else self.sc.cd_items
            sources = self._sources()
            self._run(lambda p, s: self.sc.scrape_items(listed() if only is None else only, p, s, lambda it: None, sources),
                      lambda r: (self._done_not(r[0], r[1], "(%d TO PICK: PRESS SCRAPE ON EACH)" % r[2] if len(r) > 2 and r[2] else ""), self._show_covers()))

    def _clear_games(self):
        self._run(lambda p, s: self.sc.clear_game_covers(), lambda n: self._say("CLEAR COVER ART: %s" % n))

    def _done_not(self, done, missed, extra=""):
        why = self.sc.problems() if hasattr(self.sc, "problems") else ""
        self._say(("%d DONE, %d NOT" % (done, missed)) + (" " + extra if extra else "") + (" \u2014 " + why if why else ""))

    def _say(self, text):
        self.status = text or ""

    def _scrape_named(self):
        item = self.picked()
        words = self.name_box.text.strip()
        if item is None or not words or self.running:
            return
        self.for_item, self.mode, self.choices, self.on_choice = tuple(item), "busy", [], None
        # WARNING: owner 2026-12-18 ("it starts on the image from the last scrape"): the picture kept from the last title's choices is let go, so the box only ever shows this title's.
        self.choice_i, self._choice_img_key, self._choice_img = 0, None, None
        self.loading_choices, self._choices_part = True, self.part
        part = self.part
        self._run(lambda p, s: self.sc.scrape_choices(item, words, self._sources(), s), lambda r: self._on_its_tab(part, lambda: self._after_scrape(item, r)))

    def _on_its_tab(self, part, work):
        """Runs work (a search's answer) on the picture box of the tab it was started on, even when another tab is shown now."""
        if part == self.part:
            work()
            return
        shown = self._picture_state()
        self._set_picture_state(self._tab_pictures.get(part), part)
        self._tag_part = part
        try:
            work()
        finally:
            self._tag_part = None
            self._tab_pictures[part] = self._picture_state()
            self._set_picture_state(shown)

    def _after_scrape(self, item, result):
        state, choices = result if isinstance(result, tuple) else ("none", [])
        if item[0] == "CAPTIONS" and state in ("given", "none"):
            # WARNING: the Captions list has no picture to show what happened; the line under the buttons says it.
            self._say(("CAPTIONS KEPT FOR %s" if state == "given" else "NO CAPTIONS FOUND THAT MATCH %s") % str(item[1]).upper())
            self.mode = "picture"
            self._show_covers()
            return
        if state == "problem":
            # WARNING: owner 2026-12-17 ("make sure everything says what it should when an error goes off"): a source that could not be reached, or a missing key, is said under the list and in the picture's place, not Not Found.
            self.problem_text = str(choices or "")
            self._say(self.problem_text)
            if self.for_item == tuple(item):
                self.mode = "problem"
            return
        if state == "choose":
            self.mode, self.choice_i, self.for_item, self._choice_img_key = "choose", 0, tuple(item), None
            self.on_choice = lambda m, data: self._run(lambda p, s: self.sc.give_choice(item, m, data), lambda _ok: self._after_item(item))
            self.choices = []
            for match, data in choices:
                try:
                    self.choices.append((match, data, pygame.image.load(io.BytesIO(data))))
                except Exception as exc:
                    log.info("[ORGANIZER] a picture found could not be read: %s", exc)
            if not self.choices:
                self.mode = "notfound"
        elif state == "given":
            self._after_item(item)
        elif self.for_item == tuple(item):
            self.mode = "notfound"

    def _after_item(self, item):
        self.pick_later = tuple(item)
        self._show_covers()

    def _select_choice(self):
        if self.mode != "choose" or not self.choices or not self.on_choice:
            return
        match, data, _img = self.choices[self.choice_i]
        on, self.on_choice = self.on_choice, None
        self.mode = "busy"
        on(match, data)

    def _change_cover(self, i):
        self._select(i)
        item = self.items[i]
        pick = M.hook("pick_file")
        if pick is None:
            log.warning("[ORGANIZER] CHANGE: the program's file chooser is not hooked up")
            return
        pick("WHICH PICTURE?", PICTURE_EXTS, lambda path: path and self._run(lambda p, s: self.sc.own_item_cover(item, path), lambda _ok: self._after_item(item)))

    # ========================================================================
    # SECTION: Running work
    # ========================================================================

    def _run(self, work, done):
        """work(progress, stop) on a thread; done(result) back on the screen's thread."""
        if self.running:
            return
        self.running, self._stop, self.fraction = True, False, None
        self._looked_at = time.monotonic()

        def progress(n, total):
            f = (float(n) / total) if total else None
            M.post(lambda: setattr(self, "fraction", f))

        def go():
            try:
                if hasattr(self.sc, "start_run"):
                    self.sc.start_run()
                result = work(progress, lambda: self._stop)
            except Exception as exc:
                log.error("[ORGANIZER] Scrapers work failed: %s", exc, exc_info=True)
                result = exc
            # WARNING: owner 2026-12-18 ("make sure ... its not just clearing them its deleting them if they were downloaded"): the choices found are only held in memory; a cover a run replaced has its old picture removed here when no other cover uses it.
            try:
                if hasattr(self.sc, "remove_replaced_pictures"):
                    self.sc.remove_replaced_pictures()
            except Exception as exc:
                log.warning("[ORGANIZER] the replaced cover pictures could not be removed: %s", exc)

            def back():
                self.running, self.fraction, self.loading_choices = False, None, False
                if isinstance(result, Exception):
                    why = str(result) or result.__class__.__name__
                    self._say(why)

                    def say_in_box():
                        # WARNING: a run that failed leaves no wheel spinning in the picture box; it says why there instead.
                        if self.mode == "busy":
                            self.problem_text, self.mode = why, "problem"
                    self._on_its_tab(self._choices_part or self.part, say_in_box)
                else:
                    done(result)
                self._choices_part = None
                due, self._look_due = self._look_due, None
                if due is not None and due == self.part:
                    self._look_on_open(due)
                self._show_covers()
            M.post(back)
        threading.Thread(target=go, name="OrganizerScrapers", daemon=True).start()

    def tick(self):
        if self.running and time.monotonic() - self._looked_at >= LOOK_AGAIN_S:
            self._looked_at = time.monotonic()
            self._show_covers()

    # ========================================================================
    # SECTION: Drawing
    # ========================================================================

    def foot_left(self):
        if self.part == "Games":
            return ("CLEAR COVER ART", lambda: M.ask_yes_no("ARE YOU SURE?", self._clear_games), "danger")
        return None

    def draw(self, s, body):
        col = M.colours()
        lay = self.layout = {"body": body}
        tw = max(M.button_width(p.upper()) for p in PARTS)
        x = body.centerx - (tw * 4 + M.GAP * 3) // 2
        for p in PARTS:
            M.button(s, (x, body.y, tw, M.TAB_H), p.upper(), lambda n=p: self.show(n), kind="tab", active=self.part == p)
            x += tw + M.GAP
        box = pygame.Rect(body.x, body.y + M.TAB_H + M.GAP, body.w, 2 * M.SMALL_BUTTON_H + 3 * M.GAP)
        pygame.draw.rect(s, col["border"], box, 1)
        self._draw_groups(s, box)
        y = box.bottom + M.GAP
        if self.status:
            # WARNING: Wine test 2026-12-18: a long status (done, not, and why: a list that could not be read) ran past the page's edge; it wraps, two lines at most, the rest ending in "...".
            lines = M.wrap(self.status, M.SMALL_FONT_PX, body.w, bold=True)
            if len(lines) > 2:
                lines = [lines[0], M.fit_text(" ".join(lines[1:]), M.SMALL_FONT_PX, body.w, bold=True)]
            for line in lines:
                M.label(s, (body.x, y), line, M.SMALL_FONT_PX)
                y += M.SMALL_FONT_PX + 4
        # WARNING: owner 2026-12-19 ("you have removed the load bar from the scraper until it loads, it should stay there like in the organizer"): the bar is always drawn, empty while nothing runs, as on the Organize page.
        # WARNING: owner 2026-12-18 ("the buffer happened in the load bar instead of the buffer wheel in the far right image area"): while one title's picture choices load, the wheel in the picture box shows it and the bar stays empty.
        choosing = self.loading_choices and self._choices_part == self.part
        M.load_bar(s, (body.x, y, body.w, 10), (self.fraction if self.fraction is not None else M.SWEEP) if self.running and not choosing else 0)
        view = pygame.Rect(body.x, y + 10 + M.GAP, body.w, body.bottom - (y + 10 + M.GAP))
        lay["view"] = view
        panel = pygame.Surface(view.size, pygame.SRCALPHA)
        panel.fill(col["panel"] + (min(255, col["alpha"] + 40),))
        s.blit(panel, view.topleft)
        pygame.draw.rect(s, col["border"], view, 1)
        self._draw_view(s, view)

    def _groups(self):
        hide_on, unhide_on, remove_on = self._row_state()
        loc = ("Location:", [("ADD FOLDER", self._add_folder, "button", not self.running),
                             ("REMOVE FOLDER", self._remove_folder, "danger", remove_on)])
        folder_on = not self.running and self.group_pick is not None
        scrape = ("Scrape:", [("SCRAPE ALL", self._scrape_all, "go", not self.running)]
                  + ([("SCRAPE FOLDER", self._scrape_folder, "go", folder_on)] if self.part != "Games" else [])
                  + [("HIDE", self._hide, "button", hide_on), ("UNHIDE", self._unhide, "button", unhide_on)])
        if self.part == "Games":
            shown = self._shown_console()
            label = self.sc.console_label(shown) if shown else ""
            cons = ("Consoles:", [("ALL CONSOLES", lambda: self._pick_console(-1), ("tab", self.scope_one is None), True),
                                  ("ONE CONSOLE", lambda: self._pick_console(self.console_i), ("tab", self.scope_one is not None), True),
                                  ("<", lambda: self._step_console(-1), "arrow", bool(self.consoles)),
                                  (label or "-", lambda: self._pick_console(self.console_i), ("tab", bool(shown) and self.scope_one == shown), bool(shown)),
                                  (">", lambda: self._step_console(1), "arrow", bool(self.consoles))])
            src = ("Source:", [("LIBRETRO THUMBNAILS", None, ("tab", True), True), ("SCREENSCRAPER", None, "tab", False)])
            return [[loc, cons], [src, scrape]]
        if self.part == "Videos":
            # WARNING: owner 2026-12-18 ("just add an about button to that page that shows just their stuff required"): ABOUT shows TMDB's logo and notice, as TMDB's terms ask of the app.
            src = ("Source:", [("TMDB", lambda: self._flip_source("tmdb"), ("tab", self.video_sources["tmdb"]), True),
                               ("TVMAZE", lambda: self._flip_source("tvmaze"), ("tab", self.video_sources["tvmaze"]), True),
                               ("ABOUT", self._about_tmdb, "button", True), ("KEY", self._tmdb_key, "button", not self.running)])
            return [[loc, src], [scrape]]
        if self.part == "Music":
            return [[loc, ("Source:", [("MUSICBRAINZ", None, ("tab", True), True)])], [scrape]]
        return [[("Source:", [("SUBDL", None, ("tab", True), True), ("KEY", self._subdl_key, "button", not self.running)]), ("Scrape:", [("SCRAPE ALL", self._scrape_all, "go", not self.running),
                                                                                  ("SCRAPE FOLDER", self._scrape_folder, "go", folder_on)])]]

    def _about_tmdb(self):
        """ABOUT on the Videos page: TMDB's logo and notice (TMDB_NOTICE)."""
        M.sheet("ABOUT TMDB", TMDB_NOTICE, image=tmdb_logo_path())

    def _tmdb_key(self):
        """KEY on the Videos page: the person's own TMDB key, used in place of the build's own; empty goes back to the build's."""
        # WARNING: owner 2026-12-18 ("just do it and put the key in there"): the build carries a TMDB key, as Kodi and Jellyfin do, and anyone can use their own instead.
        import config as C
        self._key_sheet("TMDB", "TMDB_API_KEY", TMDB_KEY_SHEET_TEXT if C.built_in_env("TMDB_API_KEY") else TMDB_NO_BUILT_IN_TEXT)

    def _subdl_key(self):
        """KEY on the Captions page: the person's SubDL key, which caption files are looked up with."""
        # WARNING: owner 2026-12-18 (send_logs47: the Captions scrape ended at once, "NO SUBDL KEY"): the key is given here, as the TMDB key is.
        import config as C
        self._key_sheet("SUBDL", "SUBDL_API_KEY", SUBDL_KEY_SHEET_TEXT if C.built_in_env("SUBDL_API_KEY") else SUBDL_NO_BUILT_IN_TEXT)

    def _key_sheet(self, source, name, text):
        """The box of a source's key: SAVE keeps the person's own in config/.env; empty goes back to the build's own (or none)."""
        import config as C
        box = M.TextBox(in_sheet=True)
        box.set(C.own_env(name))

        def keep():
            C.set_env(name, box.text)
            own = bool(box.text.strip())
            log.info("[ORGANIZER] %s: %s", source, "the person's own key is used" if own else "the build's own key is used" if C.built_in_env(name) else "no key is set")
            self._say(KEY_SAVED_TEXT % source if own else KEY_BUILT_IN_TEXT % source if C.built_in_env(name) else KEY_NONE_TEXT % source)
        box.on_enter = lambda _t: (M.close_sheet(), keep())
        M.sheet("%s KEY" % source, text, box=box, buttons=[("SAVE", keep, "go"), ("CANCEL", None, "danger")])

    def _draw_groups(self, s, box):
        col = M.colours()
        rows = self._groups()
        row_h = M.SMALL_BUTTON_H
        top = box.y + (box.h - len(rows) * row_h - (len(rows) - 1) * M.GAP) // 2
        for r_i, groups in enumerate(rows):
            y = top + r_i * (row_h + M.GAP)
            widths = []
            for name, buttons in groups:
                w = M.font(M.SMALL_FONT_PX).size(name)[0] + 8
                w += sum(self._bw(b[0]) + 6 for b in buttons)
                widths.append(w)
            gap = max(4, (box.w - sum(widths)) // (len(groups) + 1))
            x = box.x + gap
            for (name, buttons), w in zip(groups, widths):
                M.label(s, (x, y + row_h // 2), name, M.SMALL_FONT_PX, col["title"], anchor="midleft")
                bx = x + M.font(M.SMALL_FONT_PX).size(name)[0] + 8
                for text, fn, kind, enabled in buttons:
                    active = False
                    if isinstance(kind, tuple):
                        kind, active = kind
                    if kind == "arrow":
                        M.arrow_button(s, (bx, y, self._bw(text), row_h), "left" if text == "<" else "right", fn, enabled=enabled)
                    else:
                        M.button(s, (bx, y, self._bw(text), row_h), text, fn, kind=kind, active=active, enabled=enabled, small=True)
                    bx += self._bw(text) + 6
                x += w + gap

    @staticmethod
    def _bw(text):
        return M.font(M.SMALL_FONT_PX).size(text)[0] + 16

    def _draw_view(self, s, view):
        captions = self.part == "Captions"
        lw = max(LIST_LIMITS[0], min(LIST_LIMITS[1], self.list_w, view.w // 2))
        lst = pygame.Rect(view.x + 1, view.y + 1, lw, view.h - 2)
        self._draw_list(s, lst)
        grip = pygame.Rect(lst.right, view.y + 1, M.GRIP_PX, view.h - 2)
        if captions:
            self.layout["grip"] = grip
            pygame.draw.line(s, M.colours()["border"], (grip.centerx, grip.y), (grip.centerx, grip.bottom), 2 if self.on_divider(M._menu["pointer"]) else 1)
            words = pygame.Rect(grip.right + M.GAP, view.y + M.GAP, view.right - grip.right - 2 * M.GAP, view.h - 2 * M.GAP)
            self.layout["words"], self.layout["grid"] = words, None
            self._draw_words(s, words)
            return
        self.layout["grip"] = grip
        pygame.draw.line(s, M.colours()["border"], (grip.centerx, grip.y), (grip.centerx, grip.bottom), 2 if self.on_divider(M._menu["pointer"]) else 1)
        bw = int((view.h - 2 * M.GAP) * BIG_SHAPES.get(self.part, BIG_SHAPES["*"])) + 8
        bw = max(120, min(bw, int(view.w * BIG_SHARE)))
        big = pygame.Rect(view.right - M.GAP - bw, view.y + M.GAP, bw, view.h - 2 * M.GAP)
        grid = pygame.Rect(grip.right + 4, view.y + 1, big.x - M.GAP - grip.right - 4, view.h - 2)
        self._draw_grid(s, grid)
        self._draw_big(s, big)

    def _draw_list(self, s, area):
        col = M.colours()
        change_w = M.font(M.SMALL_FONT_PX).size("CHANGE")[0] + 16 + 24
        buttons = self.part != "Captions"
        # WARNING: owner 2026-12-17 ("where are the scrape buttons and stuff for the other scrapers. make sure they are getting updated with the game scraper"): the Captions list has the name box's SCRAPE too.
        name_rect = pygame.Rect(area.x + 6, area.y + 6, area.w - M.SCROLL_W - 12 - change_w, M.BUTTON_H - 4)
        self.name_box.draw(s, name_rect)
        sw = M.font(M.SMALL_FONT_PX).size("SCRAPE")[0] + 16
        M.button(s, (name_rect.right + (change_w - sw) // 2 + 6, name_rect.y + (name_rect.h - M.SMALL_BUTTON_H) // 2, sw, M.SMALL_BUTTON_H),
                 "SCRAPE", self._scrape_named, kind="go", enabled=self.picked() is not None and not self.running, small=True)
        top = name_rect.bottom + 6
        pygame.draw.line(s, col["border"], (area.x, top), (area.right, top))
        rows_area = pygame.Rect(area.x, top + 1, area.w - M.SCROLL_W, area.bottom - top - 1)
        shown = max(1, rows_area.h // M.ROW_PX)
        self.layout.update(rows_area=rows_area, rows_shown=shown)
        self.first_row = max(0, min(self.first_row, len(self.rows) - shown))
        M.scrollbar(s, (rows_area.right, rows_area.y, M.SCROLL_W, rows_area.h), self.first_row, shown, len(self.rows), "list")
        edge = rows_area.right - change_w if buttons else rows_area.right
        clip = s.get_clip()
        s.set_clip(rows_area)
        f = M.font(M.SMALL_FONT_PX, False)
        self._change_at = []
        for k in range(shown):
            r_i = self.first_row + k
            if r_i >= len(self.rows):
                break
            r = self.rows[r_i]
            y = rows_area.y + k * M.ROW_PX
            cy = y + M.ROW_PX // 2
            if r[0] == "group":
                _g, path, depth, name, count = r
                gone = path in self.hidden_folders
                ink = col["muted"] if gone else col["text"]
                if path == self.group_pick:
                    pygame.draw.rect(s, col["pick"], (rows_area.x, y, rows_area.w, M.ROW_PX))
                x = rows_area.x + 8 + depth * INDENT_PX
                x = self._icon(s, "folder", x + M.tree_arrow(s, (x, cy), M.TREE_ARROW_PX, path in self.open_folders, ink) + 4, cy)
                s.blit(f.render(M.fit_text(name, M.SMALL_FONT_PX, edge - x - 4, False), True, ink), (x, cy - f.get_height() // 2))
                if buttons:
                    tag = M.font(M.SMALL_FONT_PX - 2).render(HIDDEN_TEXT if gone else "%d items" % count, True, ink)
                    s.blit(tag, tag.get_rect(center=((edge + rows_area.right) // 2, cy)))
                continue
            _t, i, depth = r
            item = self.items[i]
            gone = item in self.hidden
            if i == self.item_i:
                pygame.draw.rect(s, col["pick"], (rows_area.x, y, rows_area.w, M.ROW_PX))
            x = self._icon(s, self._item_icon(item), rows_area.x + 8 + depth * INDENT_PX, cy)
            ink = col["muted"] if gone else col["text"]
            if not buttons and not gone:
                ink = col["green"] if self.flags.get(item) else col["text"]
            s.blit(f.render(M.fit_text(item[1], M.SMALL_FONT_PX, edge - x - 4, False), True, ink), (x, cy - f.get_height() // 2))
            if buttons and gone:
                tag = M.font(M.SMALL_FONT_PX - 2).render(HIDDEN_TEXT, True, col["muted"])
                s.blit(tag, tag.get_rect(center=((edge + rows_area.right) // 2, cy)))
            elif buttons:
                cw = change_w - 24
                rect = pygame.Rect((edge + rows_area.right - cw) // 2, cy - M.SMALL_BUTTON_H // 2 + 1, cw, M.SMALL_BUTTON_H - 2)
                M.button(s, rect, "CHANGE", lambda n=i: self._change_cover(n), kind="go" if self.flags.get(item) else "danger", enabled=not self.running, small=True)
        s.set_clip(clip)
        if buttons:
            pygame.draw.line(s, col["border"], (edge, rows_area.y), (edge, rows_area.bottom))

    @staticmethod
    def _icon(s, kind, x, cy):
        try:
            import ui
            img = ui.browser_icon(kind, ICON_PX)
        except Exception as exc:
            M._carried("organizer_scrapers._icon", exc)
            img = None
        if img is None:
            return x
        s.blit(img, (x, cy - ICON_PX // 2))
        return x + ICON_PX + 6

    def _item_icon(self, item):
        if self.part in ("Games", "Music"):
            return "disc"
        target = str(item[2] or "")
        return "disc" if target.lower().endswith(DISC_IMAGE_EXTS) or (item[0] == "DVD" and not os.path.splitext(target)[1]) else "video"

    def _draw_grid(self, s, area):
        col = M.colours()
        grid = pygame.Rect(area.x, area.y, area.w - M.SCROLL_W, area.h)
        cell = THUMB_PX + 8
        cols = max(1, (grid.w - 8) // cell)
        shown_rows = max(1, (grid.h - 8) // cell)
        total_rows = (len(self.pictures) + cols - 1) // cols
        self.first_thumb = max(0, min(self.first_thumb, total_rows - shown_rows))
        self.layout.update(grid=grid, grid_cols=cols, grid_rows=shown_rows)
        M.scrollbar(s, (grid.right, area.y, M.SCROLL_W, area.h), self.first_thumb, shown_rows, total_rows, "grid")
        left = grid.x + max(4, (grid.w - cols * cell) // 2)
        self._spots = []
        start = self.first_thumb * cols
        for n, (p, _t) in enumerate(self.pictures[start:start + cols * (shown_rows + 1)]):
            row, c = divmod(n, cols)
            if row > shown_rows:
                break
            img = M.picture(p, THUMB_PX, THUMB_PX)
            if img is None:
                continue
            cx, cy = left + c * cell + 4, grid.y + 6 + row * cell
            x, y = cx + (THUMB_PX - img.get_width()) // 2, cy + (THUMB_PX - img.get_height()) // 2
            if y + img.get_height() > grid.bottom:
                continue
            s.blit(img, (x, y))
            if p == self.sel:
                pygame.draw.rect(s, col["border"], (x - 3, y - 3, img.get_width() + 6, img.get_height() + 6), 2)
            self._spots.append((pygame.Rect(x, y, img.get_width(), img.get_height()), p))

    def _caption_lines(self, path):
        """[(time text, words)] of the caption file, kept while the file is unchanged."""
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            return []
        if getattr(self, "_words_key", None) != (path, stamp):
            try:
                import caption_check
                cues = caption_check.read_captions(path)
            except Exception as exc:
                M._carried("organizer_scrapers._caption_lines", exc)
                cues = []
            self._words = [("%d:%02d:%02d" % (int(a) // 3600, int(a) % 3600 // 60, int(a) % 60), " ".join(str(t).split())) for a, _b, t in cues]
            self._words_key = (path, stamp)
        return self._words

    def _draw_words(self, s, area):
        """The Captions page's right box: the picked video's captions, a time and its words a line, from words_first; or why there are none."""
        col = M.colours()
        pygame.draw.rect(s, (0, 0, 0), area)
        if self.mode != "words" or not self.sel:
            if self.mode in ("busy", "problem"):
                self._draw_big(s, area)
                return
            text = {"notfound": CAPTIONS_NOT_FOUND_TEXT, "nocover": NO_CAPTIONS_TEXT}.get(self.mode, "")
            if text and self.for_item is not None:
                M.label(s, area.center, text, M.HEADING_FONT_PX, (255, 255, 255), anchor="center")
            return
        lines = self._caption_lines(self.sel)
        if not lines:
            M.label(s, area.center, "This caption file has no lines that can be read", M.SMALL_FONT_PX, (255, 120, 120), anchor="center")
            return
        f = M.font(M.SMALL_FONT_PX, False)
        line_h = f.get_linesize()
        tw = f.size("0:00:00")[0] + 10
        x, y = area.x + 8, area.y + 6
        self.words_first = max(0, min(getattr(self, "words_first", 0), len(lines) - 1))
        clip = s.get_clip()
        s.set_clip(area)
        for stamp, words in lines[self.words_first:]:
            if y + line_h > area.bottom:
                break
            s.blit(f.render(stamp, True, col["muted"]), (x, y))
            for part in M.wrap(words, M.SMALL_FONT_PX, area.w - tw - 16) or [""]:
                if y + line_h > area.bottom:
                    break
                s.blit(f.render(part, True, (255, 255, 255)), (x + tw, y))
                y += line_h
            y += 3
        s.set_clip(clip)
        M.label(s, (area.right - 6, area.bottom - 4), os.path.basename(self.sel), M.SMALL_FONT_PX - 2, col["muted"], anchor="bottomright", bold=False)

    def _draw_big(self, s, area):
        col = M.colours()
        if self.mode in ("busy", "notfound", "nocover", "problem", "topick"):
            pygame.draw.rect(s, (0, 0, 0), area)
            if self.mode in ("notfound", "nocover"):
                M.label(s, area.center, NOT_FOUND_TEXT if self.mode == "notfound" else NO_COVER_TEXT, M.HEADING_FONT_PX, (255, 255, 255), anchor="center")
            elif self.mode in ("problem", "topick"):
                lines = M.wrap(getattr(self, "problem_text", "") if self.mode == "problem" else PICK_TEXT, M.SMALL_FONT_PX, area.w - 2 * M.GAP, bold=True)
                y = area.centery - len(lines) * (M.SMALL_FONT_PX + 4) // 2
                for line in lines:
                    M.label(s, (area.centerx, y), line, M.SMALL_FONT_PX, (255, 120, 120) if self.mode == "problem" else (255, 255, 255), anchor="midtop")
                    y += M.SMALL_FONT_PX + 4
            else:
                wheel = M.hook("wheel_frames")
                frames = wheel(min(120, max(16, area.h // 3)), col["ui"]) if wheel else []
                if frames:
                    f = frames[int(time.monotonic() / WHEEL_STEP_S) % len(frames)]
                    s.blit(f, f.get_rect(center=area.center))
            return
        if self.mode == "choose" and self.choices:
            arrow_w = 40
            pic_area = pygame.Rect(area.x + arrow_w + 6, area.y, area.w - 2 * (arrow_w + 6), area.h - M.BUTTON_H - M.GAP)
            img = self.choices[self.choice_i][2]
            key = ("choose", self.choice_i, pic_area.size)
            if getattr(self, "_choice_img_key", None) != key:
                self._choice_img, self._choice_img_key = M.fit_picture(img, pic_area.w, pic_area.h), key
            s.blit(self._choice_img, self._choice_img.get_rect(center=pic_area.center))
            many = len(self.choices) > 1
            M.arrow_button(s, (area.x, pic_area.centery - 35, arrow_w, 70), "left", lambda: self._step_choice(-1), enabled=many)
            M.arrow_button(s, (area.right - arrow_w, pic_area.centery - 35, arrow_w, 70), "right", lambda: self._step_choice(1), enabled=many)
            sw = M.button_width("SELECT")
            M.button(s, (area.centerx - sw // 2, area.bottom - M.BUTTON_H, sw, M.BUTTON_H), "SELECT", self._select_choice, kind="go")
            return
        if self.sel and self._sel_part == self.part:
            img = M.picture(self.sel, area.w, area.h)
            if img is not None:
                s.blit(img, img.get_rect(center=area.center))

    def _step_choice(self, d):
        if self.choices:
            self.choice_i = (self.choice_i + d) % len(self.choices)

    # ========================================================================
    # SECTION: The pointer
    # ========================================================================

    def on_divider(self, pos):
        grip = self.layout.get("grip")
        return bool(grip) and grip.inflate(6, 0).collidepoint(pos)

    def hover(self, pos):
        return None

    def first_of(self, key):
        return self.first_row if key == "list" else self.first_thumb

    def scroll_to(self, key, first):
        if key == "list":
            self.first_row = first
        else:
            self.first_thumb = first

    def wheel(self, pos, rows):
        if self.layout.get("words") is not None and self.part == "Captions" and self.layout["words"].collidepoint(pos):
            self.words_first = max(0, getattr(self, "words_first", 0) + rows)
            return
        if self.layout.get("grid") is not None and self.layout["grid"].inflate(M.SCROLL_W * 2, 0).collidepoint(pos):
            self.first_thumb = max(0, self.first_thumb + (1 if rows > 0 else -1))
        else:
            self.first_row = max(0, self.first_row + rows)

    def key(self, event):
        return False

    def press(self, pos, button, double=False, mods=0):
        if button != 1:
            return
        if self.on_divider(pos):
            M.start_drag("divider", start_x=pos[0], start_w=self.list_w)
            return
        area = self.layout.get("rows_area")
        if area is not None and area.collidepoint(pos):
            r_i = self.first_row + (pos[1] - area.y) // M.ROW_PX
            if 0 <= r_i < len(self.rows):
                r = self.rows[r_i]
                if r[0] == "group":
                    self.group_pick, self.item_i = r[1], None
                    (self.open_folders.discard if r[1] in self.open_folders else self.open_folders.add)(r[1])
                    self._build_rows()
                else:
                    self._select(r[1])
            return
        for rect, p in getattr(self, "_spots", []):
            if rect.collidepoint(pos):
                self.mode, self.sel = "picture", p
                return

    def drag_to(self, drag, pos):
        if drag.get("kind") == "divider":
            self.list_w = max(LIST_LIMITS[0], min(LIST_LIMITS[1], drag["start_w"] + pos[0] - drag["start_x"]))

    def drag_end(self, drag, pos):
        if drag.get("kind") == "divider":
            widths = dict(self._cfg("scrapers.view_widths", {}) or {})
            widths["list"] = int(self.list_w)
            self._set_cfg("scrapers.view_widths", widths)

    def release(self, pos):
        return None


def _items_in_order(tree, items):
    if not tree:
        return list(items or [])
    out = []
    for r in tree:
        if r[0] == "item":
            out.append(tuple(r[1]))
        else:
            out += _items_in_order(r[3], ())
    return out


def _folder_paths(tree):
    out = []
    for r in tree or []:
        if r[0] == "folder":
            out.append(r[1])
            out += _folder_paths(r[3])
    return out


UNFINISHED_BOX_MODES = ("busy", "choose", "problem")


def _pictures(folders, order=()):
    """The cover pictures in the folders, in the list's order, then the rest newest first (a shared cover once), at most THUMBS_MAX."""
    import cover_art
    out, seen = [], set()
    for d in folders:
        try:
            with os.scandir(d) as it:
                for e in it:
                    if not e.is_file():
                        continue
                    low = e.name.lower()
                    if low.endswith((".png", ".jpg", ".jpeg")):
                        pic = e.path
                    elif low.endswith(cover_art.POINTER_EXT):
                        pic = cover_art.picture_file(os.path.splitext(e.path)[0] + cover_art.COVER_EXT)
                    else:
                        continue
                    if not pic or os.path.normcase(pic) in seen:
                        continue
                    seen.add(os.path.normcase(pic))
                    out.append((e.stat().st_mtime, pic))
        except FileNotFoundError:
            # WARNING: Wine test 2026-12-18: the normal case for a console no game of which has a cover yet; it was a warning every few seconds while the page was up.
            continue
        except OSError as exc:
            log.warning("[ORGANIZER] the cover folder %s could not be read while listing its pictures; its covers are left out: %s", d, exc)
            continue
    place = {}
    for k, pic in enumerate(order or ()):
        place.setdefault(os.path.normcase(str(pic)), k)
    out.sort(key=lambda tp: (place.get(os.path.normcase(tp[1]), len(place)), -tp[0]))
    return [(p, t) for t, p in out[:THUMBS_MAX]]
