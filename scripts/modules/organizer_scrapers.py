"""organizer_scrapers.py: the Organizer menu's Scrapers page: Games, Videos, Music and Captions, their buttons, the list, the covers
and the big picture (organizer_menu draws its frame; tools/scrapers.py does the work)."""
import io
import logging
import os
import re
import threading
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

# WARNING: the fallback numbers below must match the ORGANIZER_SCRAPERS_* values in performance_governor.py; they are used only when that module fails to import.
THUMB_PX = getattr(_gov, "ORGANIZER_SCRAPERS_THUMB_PX", 92) if _gov is not None else 92
THUMBS_MAX = getattr(_gov, "ORGANIZER_SCRAPERS_THUMBS_MAX", 600) if _gov is not None else 600
LIST_PX = getattr(_gov, "ORGANIZER_SCRAPERS_LIST_PX", 330) if _gov is not None else 330
LIST_LIMITS = (getattr(_gov, "ORGANIZER_SCRAPERS_LIST_MIN_PX", 180) if _gov is not None else 180,
               getattr(_gov, "ORGANIZER_SCRAPERS_LIST_MAX_PX", 640) if _gov is not None else 640)
BIG_SHARE = getattr(_gov, "ORGANIZER_SCRAPERS_BIG_SHARE", 0.40) if _gov is not None else 0.40
# WARNING: owner 2026-12-22 ("make all the right side image area for games, videos, and music the same size. music one is much bigger"): every tab's picture area is one width, as wide as a cover is to its height; a square album cover fits inside it.
# WARNING: the fallback number below must match ORGANIZER_SCRAPERS_BIG_SHAPE in performance_governor.py; it is used only when that module fails to import.
BIG_SHAPE = getattr(_gov, "ORGANIZER_SCRAPERS_BIG_SHAPE", 0.72) if _gov is not None else 0.72


def _thumb(part, path):
    """A grid picture: a game cover stretched or shrunk to the one cover size (BIG_SHAPE wide for its height), any other picture fitted inside the square."""
    # WARNING: owner 2026-12-22 ("pick a size for each games cover art and stick with it. strectch or shrink to fit if its not the same size").
    if part == "Games":
        return M.picture(path, max(1, int(THUMB_PX * BIG_SHAPE)), THUMB_PX, stretch=True)
    return M.picture(path, THUMB_PX, THUMB_PX)


def _cover_rect(area):
    """The one game cover size that fits inside area, centred in it."""
    h = min(area.h, int(area.w / BIG_SHAPE))
    w = max(1, int(h * BIG_SHAPE))
    return pygame.Rect(area.centerx - w // 2, area.centery - h // 2, w, max(1, h))
LOOK_AGAIN_S = getattr(_gov, "ORGANIZER_SCRAPERS_LOOK_AGAIN_S", 3.0) if _gov is not None else 3.0
INDENT_PX = getattr(_gov, "ORGANIZER_SCRAPERS_INDENT_PX", 16) if _gov is not None else 16
ICON_PX = getattr(_gov, "ORGANIZER_SCRAPERS_ROW_ICON_PX", 16) if _gov is not None else 16
GRID_TOP_PAD_PX = getattr(_gov, "ORGANIZER_SCRAPERS_GRID_TOP_PAD_PX", 18) if _gov is not None else 18
GRID_STEP_PX = getattr(_gov, "ORGANIZER_SCRAPERS_GRID_STEP_PX", 20) if _gov is not None else 20
GRID_WHEEL_STEPS = getattr(_gov, "ORGANIZER_SCRAPERS_GRID_WHEEL_STEPS", 3) if _gov is not None else 3
LIST_PIECE = getattr(_gov, "ORGANIZER_SCRAPERS_LIST_PIECE", 200) if _gov is not None else 200
PICTURES_PIECE = getattr(_gov, "ORGANIZER_SCRAPERS_PICTURES_PIECE", 24) if _gov is not None else 24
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
# WARNING: owner 2026-12-21 ("i guess add in what we are missing"): ScreenScraper uses the program's developer login, and each person may add their own free account for their own quota and speed.
SS_USER_NAME_TEXT = "Your own ScreenScraper account (free at screenscraper.fr) gives you your own daily lookups and more speed; without one, the program's login is used with ScreenScraper's smaller share. It is kept only on this PC. Type your ScreenScraper user name, or leave it empty to stop using an account."
SS_USER_PASSWORD_TEXT = "Your ScreenScraper password for %s. It is kept only on this PC and is never shown or copied."
SS_WAITING_TEXT = "ScreenScraper is not in this build yet: it waits for the program's ScreenScraper developer login."
SS_USER_SAVED_TEXT = "ScreenScraper: your account %s is used."
SS_USER_NONE_TEXT = "ScreenScraper: no account; the program's login is used."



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


def _note_side_work(on):
    """Tells the Organizer's jobs that a Scrapers run started or ended, for the tray's Media Organizer label (owner 2026-12-25: "its also missing its tiny bit to show its working")."""
    try:
        import jobs
        jobs.note_side_work("scrapers run", on)
    except Exception as exc:
        log.debug("[ORGANIZER] could not note the Scrapers run: %s", exc)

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
        self._refreshing, self._refresh_again, self._looked_at = None, False, 0.0
        self.status, self.fraction = "", None
        self.consoles, self.console_i, self.scope_one = [], 0, None
        self.video_sources = {k: bool(self._cfg("scrapers.video." + k, True)) for k in ("tmdb", "tvmaze")}
        self.items, self.flags, self.tree, self.roots = [], {}, None, []
        self.hidden, self.hidden_folders = set(), set()
        self.open_folders, self.rows, self.folders_of = set(), [], {}
        self.marked, self._mark_anchor = set(), None
        self.item_i, self.group_pick, self.pick_later = None, None, None
        self.first_row, self.first_thumb = 0, 0
        self.pictures, self.thumbs = [], {}
        self.pictures_of, self._grid_focus = {}, None
        self.mode, self.sel, self.for_item, self.choices, self.choice_i, self.on_choice = "picture", None, None, [], 0, None
        self.problem_text, self._tab_pictures, self._choices_part = "", {}, None
        self._tab_lists = {}
        self.name_box = M.TextBox(on_enter=lambda _t: self._scrape_named())
        # WARNING: owner 2026-12-21 ("if i click and drag that line to reveal more file explorer or more images, it should only do it for the tab im in. not all of them"): each tab keeps its own divider place, saved as "list:<tab>"; "list" is the place saved before, which a tab starts from until its own is set.
        widths = self._cfg("scrapers.view_widths", {}) or {}
        self._list_ws = {k[len("list:"):]: int(v) for k, v in widths.items() if str(k).startswith("list:")}
        self._list_w_default = int(widths.get("list", LIST_PX))
        self.layout = {}
        try:
            self.consoles = self.sc.consoles_with_games()
        except Exception as exc:
            log.error("[ORGANIZER] the consoles with games could not be read: %s", exc, exc_info=True)
        job_manager.thread("OrganizerCoversSmall", self._covers_small_once, lane="organizer", loop=True).start()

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
            # WARNING: owner 2026-12-20 ("needs to not have to try and load every time i change a page"): the tab left keeps its own list and covers; the tab shown takes back its own at once (never another tab's), and its list is read again behind it.
            self._keep_tab_list(self.part)
            self.open_folders = set(); self.marked = set()
            self.item_i, self.group_pick, self.first_row = None, None, 0
            # WARNING: owner 2026-12-19: the tab shown starts with an empty list and no covers; only its own list fills them.
            self.items, self.flags, self.tree, self.rows, self.folders_of, self.pictures = [], {}, None, [], {}, []
            self.pictures_of, self._grid_focus = {}, None
            self.hidden, self.hidden_folders = set(), set()
            self._refreshing = None
            self._restore_kept(name)
            # WARNING: owner 2026-12-18 ("video image to right side, when switching to music tab, is showing up in the musics image spot"): each tab keeps its own picture box; leaving a tab keeps its box (a search still loading there included) and the tab shown gets back its own, or an empty one.
            self._tab_pictures[self.part] = self._picture_state()
            # WARNING: owner 2026-12-19 ("need a better clear of one menu to the next in the organizer"): the tab shown starts with an empty box; only a search of its own still loading, or its choices still to pick from, comes back.
            back = self._tab_pictures.pop(name, None)
            self._set_picture_state(back if back is not None and back[0] in UNFINISHED_BOX_MODES else None, name)
            self.name_box.set("")
            if not self.running:
                self.status = ""
        self.part = name
        if not self.items:
            self._restore_kept(name)
        self._show_covers()
        self._look_on_open(name)

    def _restore_kept(self, name):
        """The list and covers the tab `name` kept (or that were made ready in the background) put back on screen at once; False when it has none."""
        kept = self._tab_lists.get(name)
        if not kept:
            return False
        self.items, self.flags, self.tree, self.roots, self.hidden, self.hidden_folders, self.pictures, self.pictures_of = kept
        self.items, self.flags, self.pictures = list(self.items), dict(self.flags), list(self.pictures)
        self._build_rows()
        return True

    def _keep_tab_list(self, part):
        """The list and covers of `part` kept for when its tab is shown again."""
        if self.items or self.pictures:
            self._tab_lists[part] = (list(self.items), dict(self.flags), self.tree, list(self.roots), set(self.hidden), set(self.hidden_folders),
                                     list(self.pictures), dict(self.pictures_of))

    def warm_all(self):
        """Every tab's list and covers read once in the background, each picture made small and kept, so a tab shown later is there at once."""
        # WARNING: owner 2026-12-20 ("you need to cache existing known game, video, music images ... in the background and hang on to them").
        if getattr(self, "_warming", False):
            return
        self._warming = True

        def work():
            try:
                for part in PARTS:
                    # WARNING: owner 2026-12-20 ("when going to the game page it had to load the images. what happened to caching them"): the tab the page is on (Games, before the Scrapers tab was ever shown) was left out; it is made ready too, unless its own list is already there.
                    if part == "Captions" or part in self._tab_lists or (part == self.part and self.items):
                        continue
                    shown = list(self.consoles) if part == "Games" else []
                    items = [tuple(i) for i in self._items_of(part, shown)]
                    roots = self.sc.part_folders(part)
                    tree = _console_tree(items, roots, self.sc.console_label, self.sc.consoles()) if part == "Games" else self.sc.folder_tree(items, roots)
                    hidden, hidden_folders = self.sc.hidden_rows(items, _folder_paths(tree))
                    flags = self.sc.covers_of(items)
                    folders = self._folders_for(part, shown)
                    covers = [flags.get(it) for it in _items_in_order(tree, items)]
                    pics = _pictures(folders, [o for o in covers if isinstance(o, str)])
                    # WARNING: the pictures made ready ahead never take more than half of what is kept, so the ones on screen are not let go for them.
                    for p, _t in pics[:max(0, int(M.PICTURES_KEPT) // 2 - len(self.pictures))]:
                        _thumb(part, p)
                    by_console = ({c: _pictures([os.path.join(os.path.dirname(folders[0]), c)], [o for o in covers if isinstance(o, str)]) for c in shown}
                                  if part == "Games" and folders else {})
                    kept = (items, flags, tree, roots, hidden, hidden_folders, pics, by_console)
                    def take(part=part, kept=kept):
                        self._tab_lists.setdefault(part, kept)
                        if part == self.part and not self.items:
                            self._restore_kept(part)
                    M.post(take)
                    log.info("[ORGANIZER] %s: %d item(s) and %d cover(s) kept ready in the background", part, len(items), len(pics))
            except Exception as exc:
                log.warning("[ORGANIZER] the tabs could not be made ready in the background: %s", exc, exc_info=True)
            finally:
                self._warming = False
        job_manager.thread("OrganizerTabsReady", work, lane="organizer", loop=True).start()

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
        if not self.items:
            self._restore_kept(self.part)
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
        # WARNING: owner 2026-12-19 ("a hard lag when going from games to video"): the consoles with games are worked out on a thread; reading every console's ROM folders held the screen.
        def work():
            try:
                found = self.sc.consoles_with_games()
            except Exception as exc:
                log.error("[ORGANIZER] the consoles with games could not be read: %s", exc, exc_info=True)
                found = []

            def back():
                if self._refreshing == "consoles":
                    self._refreshing = None
                shown, one = self._shown_console(), self.scope_one
                self.consoles = found
                self.console_i = self.consoles.index(shown) if shown in self.consoles else 0
                self.scope_one = one if one in self.consoles else None
                if self.part == "Games":
                    self._show_covers()
            M.post(back)
        if not self._refreshing:
            self._refreshing = "consoles"
        job_manager.thread("OrganizerScrapersConsoles", work, lane="organizer", loop=True).start()

    def _cover_folders(self):
        return self._folders_for(self.part, self._listed_consoles())

    def _folders_for(self, part, consoles):
        try:
            box = os.path.join(self.sc.main_dir(), "images", "boxart")
        except Exception as exc:
            M._carried("organizer_scrapers._cover_folders", exc)
            return []
        if part == "Games":
            return [os.path.join(box, c) for c in consoles]
        return {"Videos": [os.path.join(box, "DVDs")], "Music": [os.path.join(box, "CDs")]}.get(part, [])

    def _listed_consoles(self):
        """The consoles whose games the list shows: every console with games under ALL CONSOLES, the one picked under ONE CONSOLE."""
        # WARNING: owner 2026-12-19 ("so the file explorer in game always shows the consoles. changing it to pick one console does not effect what you see there"): the list is every console with games; ALL CONSOLES and ONE CONSOLE only choose what SCRAPE ALL covers.
        return list(self.consoles)

    def _items_of(self, part, shown):
        if part == "Games":
            return [tuple(g) for g in self.sc.games(shown, with_ignored=True)] if shown else []
        if part == "Videos":
            return self.sc.video_items(with_hidden=True)
        if part == "Music":
            return self.sc.cd_items(with_hidden=True)
        return self.sc.caption_items()

    def _show_covers(self):
        """The list and covers of the part (and console) shown, worked out on a thread and taken in on the screen's thread."""
        # WARNING: owner 2026-12-19 ("a hard lag when going from games to video with it leaving behind the images from the previous menu tab ... each menu should end and the next one start fresh to load its own"): a list being made for another tab no longer holds this tab's back; its work stops and its answer is dropped.
        if self._refreshing == self.part:
            self._refresh_again = True
            return
        self._refreshing, self._refresh_again = self.part, False
        part, shown, folders = self.part, self._listed_consoles(), self._cover_folders()

        # WARNING: owner 2026-12-20 ("the video and game area lag when loading images bc it waits for them all to be ready before showing any. load the basics and fill it as it loads so you start getting a list and image while it loads"): the list is shown as soon as it is read, each item's cover state follows in pieces, and the pictures fill the grid a few at a time as they are made small.
        self._list_turn = getattr(self, "_list_turn", 0) + 1
        turn = self._list_turn
        live = lambda: self._list_turn == turn and self._refreshing == part and self.part == part
        piece, pics_at_once = max(1, int(LIST_PIECE)), max(1, int(PICTURES_PIECE))

        quiet = bool(self.items)

        def work():
            items, flags, tree, pics, by_console = [], {}, None, [], {}
            roots, hidden, hidden_folders = [], set(), set()
            try:
                items = [tuple(i) for i in self._items_of(part, shown)]
                roots = self.sc.part_folders(part)
                tree = _console_tree(items, roots, self.sc.console_label, self.sc.consoles()) if part == "Games" else self.sc.folder_tree(items, roots)
                hidden, hidden_folders = self.sc.hidden_rows(items, _folder_paths(tree))
                if not quiet:
                    M.post(lambda: live() and self._take_list(items, {}, tree, roots, hidden, hidden_folders, []))
                order = _items_in_order(tree, items)
                for k in range(0, len(order), piece):
                    if not live():
                        return
                    chunk = order[k:k + piece]
                    got = self.sc.caption_flags(chunk) if part == "Captions" else self.sc.covers_of(chunk)
                    flags.update(got)
                    if not quiet:
                        M.post(lambda got=got: live() and self._take_flags(got))
                if part != "Captions":
                    covers = [flags.get(it) for it in order]
                    pics = _pictures(folders, [o for o in covers if isinstance(o, str)])
                    for k in range(0, len(pics), pics_at_once):
                        if not live():
                            return
                        for p, _t in pics[k:k + pics_at_once]:
                            _thumb(part, p)
                        if not quiet:
                            M.post(lambda shown_pics=pics[:k + pics_at_once]: live() and setattr(self, "pictures", shown_pics))
                    if part == "Games":
                        # WARNING: owner 2026-12-19 ("if i click on a folder, or clicking on a file in a folder, the images should go from all images to just the images from that console"): each console's covers, for the grid while one of its rows is picked.
                        by_console = {c: _pictures([os.path.join(os.path.dirname(folders[0]), c)], [o for o in covers if isinstance(o, str)]) for c in shown} if folders else {}
            except Exception as exc:
                log.error("[ORGANIZER] the %s list could not be made: %s", part, exc, exc_info=True)

            def back():
                if self._list_turn != turn or self._refreshing != part:
                    return
                self._refreshing = None
                if part == self.part:
                    if quiet:
                        # WARNING: a tab shown from what it kept takes its list read again in one go, so nothing on screen empties and fills again.
                        self._take_list(items, flags, tree, roots, hidden, hidden_folders, pics)
                    self.pictures, self.pictures_of = pics, by_console
                    self._take_flags({})
                    self._keep_tab_list(part)
                if self._refresh_again and part == self.part:
                    self._show_covers()
            M.post(back)
        job_manager.thread("OrganizerScrapersList", work, lane="organizer", loop=True).start()

    def _take_flags(self, got):
        """A piece of the list's cover states, read after the list was shown: the CHANGE colours, and the picked item's picture once its cover is known."""
        self.flags.update(got or {})
        if self.item_i is not None and self.item_i < len(self.items) and self.part != "Captions":
            item = self.items[self.item_i]
            if item in (got or {}) and self.flags.get(item) and self.mode in ("notfound", "nocover", "topick"):
                self._show_item_picture(item)

    def _take_list(self, items, flags, tree, roots, hidden, hidden_folders, pics):
        picked = self.picked()
        if self.group_pick is not None and self.group_pick not in _folder_paths(tree):
            self.group_pick = None
        self.items, self.flags, self.tree, self.roots = items, dict(flags or {}), tree, list(roots or [])
        self.hidden, self.hidden_folders, self.pictures = set(hidden), set(hidden_folders), pics
        # WARNING: owner 2026-12-19 ("the game folders should start closed not opened"); items no longer listed leave the marked ones.
        self.marked = {g for g in getattr(self, "marked", set()) if g in items}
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

    def _flip_source(self, key):
        on = not self.video_sources[key]
        if not on and not any(v for k, v in self.video_sources.items() if k != key):
            return
        self.video_sources[key] = on
        self._set_cfg("scrapers.video." + key, on)

    def _flip_screenscraper(self):
        """SCREENSCRAPER on the Games tab: whether a game Libretro Thumbnails has no box for is looked up on ScreenScraper."""
        from tools import screenscraper
        if not screenscraper.available():
            self._say(SS_WAITING_TEXT)
            return
        on = not bool(self._cfg("scrapers.screenscraper_on", True))
        self._set_cfg("scrapers.screenscraper_on", on)
        self._say("ScreenScraper is %s. %s" % ("on" if on else "off", screenscraper.quota_text()))

    def _screenscraper_user(self):
        """USER on the Games tab: the person's own ScreenScraper account, asked in two steps (the name, then the hidden password)."""
        from tools import screenscraper
        name_box = M.TextBox(in_sheet=True)
        name_box.set(screenscraper.user_name())

        def ask_password():
            name = name_box.text.strip()
            if not name:
                screenscraper.set_user("", "")
                self._say(SS_USER_NONE_TEXT)
                return
            pw_box = M.TextBox(in_sheet=True, hidden=True)

            def keep():
                screenscraper.set_user(name, pw_box.text)
                log.info("[ORGANIZER] ScreenScraper: the person's own account is used")
                self._say(SS_USER_SAVED_TEXT % name)
            pw_box.on_enter = lambda _t: (M.close_sheet(), keep())
            M.sheet("SCREENSCRAPER PASSWORD", SS_USER_PASSWORD_TEXT % name, box=pw_box, buttons=[("SAVE", keep, "go"), ("CANCEL", None, "danger")])
        name_box.on_enter = lambda _t: (M.close_sheet(), ask_password())
        M.sheet("SCREENSCRAPER ACCOUNT", SS_USER_NAME_TEXT, box=name_box, buttons=[("NEXT", ask_password, "go"), ("CANCEL", None, "danger")])

    def _sources(self):
        return tuple(k for k, v in self.video_sources.items() if v) or ("tmdb", "tvmaze")

    def _scrape_all(self, only=None):
        if self.part == "Games":
            scope = list(self.consoles)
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
        # WARNING: owner 2026-12-20 ("all the video change buttons are greyed out, they should be red if it has no image and green if it does and open the file explorer to pick an image if clicked"): the Videos tab's look for videos kept the page running, which greyed every CHANGE; a picture picked by hand is copied in on its own thread, so CHANGE works while a look or a scrape runs.
        pick("WHICH PICTURE?", PICTURE_EXTS, lambda path: path and self._own_cover(item, path))

    def _own_cover(self, item, path):
        self.own_covers = getattr(self, "own_covers", 0) + 1

        def go():
            try:
                ok = self.sc.own_item_cover(item, path)
            except Exception as exc:
                log.error("[ORGANIZER] CHANGE: %s could not be given %s: %s", item[1], path, exc, exc_info=True)
                ok = False

            def back():
                self.own_covers -= 1
                if ok:
                    self._after_item(item)
                else:
                    self._say("CHANGE: that picture could not be used")
            M.post(back)
        job_manager.thread("OrganizerOwnCover", go, lane="organizer", loop=True).start()

    # ========================================================================
    # SECTION: Running work
    # ========================================================================

    def _run(self, work, done):
        """work(progress, stop) on a thread; done(result) back on the screen's thread."""
        if self.running:
            return
        self.running, self._stop, self.fraction = True, False, None
        _note_side_work(True)
        self._run_part = self.part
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
                _note_side_work(False)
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
        job_manager.thread("OrganizerScrapers", go, lane="organizer", loop=True).start()

    def tick(self):
        if self.running and time.monotonic() - self._looked_at >= LOOK_AGAIN_S:
            self._looked_at = time.monotonic()
            self._show_covers()

    # ========================================================================
    # SECTION: Drawing
    # ========================================================================

    def foot_left(self):
        # WARNING: owner 2026-12-20 ("each page should have its close button, refresh and stop scans at the bottom of each scraper tab and organzier each stop scan button only stops scans for that tab, each refresh works for just that tab").
        out = [("CLEAR COVER ART", lambda: M.ask_yes_no("ARE YOU SURE?", self._clear_games), "danger")] if self.part == "Games" else []
        # WARNING: owner 2026-12-22: "stop scans button should be red".
        return out + [("REFRESH", self._refresh_tab, "danger"), ("STOP SCANS", self._stop_tab, "danger", self._tab_running())]

    def _tab_running(self):
        return bool(self.running and getattr(self, "_run_part", None) == self.part)

    def _stop_tab(self):
        """STOP SCANS: the scrape, look or search this tab started stops; another tab's keeps going."""
        if self._tab_running():
            self._stop = True
            log.info("[ORGANIZER] STOP SCANS pressed on Scrapers, %s", self.part)
            self._say("STOPPING...")

    def _refresh_tab(self):
        """REFRESH: this tab stops its own work and starts again from nothing: its list read again, nothing selected, an empty picture box."""
        self._stop_tab()
        part = self.part
        self.open_folders, self.marked = set(), set()
        self.item_i, self.group_pick, self.first_row, self.first_thumb = None, None, 0, 0
        self.items, self.flags, self.tree, self.rows, self.folders_of, self.pictures = [], {}, None, [], {}, []
        self.pictures_of, self._grid_focus = {}, None
        self._tab_pictures.pop(part, None)
        self._tab_lists.pop(part, None)
        self._set_picture_state(None, part)
        self.name_box.set("")
        self._refreshing, self._refresh_again = None, False
        self._say("")
        log.info("[ORGANIZER] REFRESH on Scrapers, %s", part)
        if part == "Games":
            self._consoles_again()
        else:
            self._show_covers()

    def draw(self, s, body):
        col = M.colours()
        lay = self.layout = {"body": body}
        tw = max(M.button_width(p.upper()) for p in PARTS)
        x = body.centerx - (tw * 4 + M.GAP * 3) // 2
        for p in PARTS:
            M.button(s, (x, body.y, tw, M.TAB_H), p.upper(), lambda n=p: self.show(n), kind="tab", active=self.part == p)
            x += tw + M.GAP
        # WARNING: owner 2026-12-25: at the 17 px minimum the Games row ran past the page's right edge; a row too wide goes on as many lines as it needs, and the box grows to hold them.
        n_rows = len(self._rows_that_fit(body.w))
        box = pygame.Rect(body.x, body.y + M.TAB_H + M.GAP, body.w, n_rows * M.SMALL_BUTTON_H + (n_rows - 1) * M.GAP + 2 * M.GAP)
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
        M.load_bar(s, (body.x, y, body.w, 10), (self.fraction if self.fraction is not None else M.SWEEP) if self.running and not choosing else None)
        view = pygame.Rect(body.x, y + 10 + M.GAP, body.w, body.bottom - (y + 10 + M.GAP))
        lay["view"] = view
        panel = pygame.Surface(view.size, pygame.SRCALPHA)
        panel.fill(col["panel"] + (min(255, col["alpha"] + 40),))
        s.blit(panel, view.topleft)
        pygame.draw.rect(s, col["border"], view, 1)
        self._draw_view(s, view)

    def _selected(self):
        """The items selected: those under the folder picked (a console's folder: that console's games), else those marked by click, Ctrl and Shift."""
        if self.group_pick is not None:
            pick = str(self.group_pick)
            if pick.startswith(CONSOLE_GROUP):
                return [it for it in self.items if it[0] == pick[len(CONSOLE_GROUP):]]
            top = os.path.normcase(os.path.normpath(pick)) + os.sep
            return [it for it in self.items if os.path.normcase(os.path.normpath(str(it[2]))).startswith(top)]
        return [it for it in self.items if it in self.marked]

    def _groups(self):
        """The page's buttons, all on one row."""
        # WARNING: owner 2026-12-20 ("remove the scrape all consoles and scrape one console, and make it a scrape selected and scrape all, remove hide and unhide and remove folder, replace remove folder with remove selected. grey out the scrape selected until more then one is selected bc one selected is the single scrape for fixing stuff ... keep remove selected greyed out until something is selected. then put all the options on one row" ... "make sure they are all on the same row and not multiple rows").
        chosen = len(self._selected())
        idle = not self.running
        loc = ("", [("ADD FOLDER", self._add_folder, "button", idle),
                    ("REMOVE SELECTED", self._remove_selected, "danger", idle and chosen >= 1)])
        scrape = ("", [("SCRAPE SELECTED", self._scrape_selected, "go", idle and chosen >= 2),
                       ("SCRAPE ALL", self._scrape_all, "go", idle)])
        if self.part == "Games":
            from tools import screenscraper
            ss = screenscraper.available()
            src = ("Source:", [("LIBRETRO THUMBNAILS", None, ("tab", True), True),
                               ("SCREENSCRAPER", self._flip_screenscraper, ("tab", ss and bool(self._cfg("scrapers.screenscraper_on", True))), ss),
                               ("USER", self._screenscraper_user, "button", idle and ss)])
        elif self.part == "Videos":
            # WARNING: owner 2026-12-18 ("just add an about button to that page that shows just their stuff required"): ABOUT shows TMDB's logo and notice, as TMDB's terms ask of the app.
            src = ("Source:", [("TMDB", lambda: self._flip_source("tmdb"), ("tab", self.video_sources["tmdb"]), True),
                               ("TVMAZE", lambda: self._flip_source("tvmaze"), ("tab", self.video_sources["tvmaze"]), True),
                               ("ABOUT", self._about_tmdb, "button", True), ("KEY", self._tmdb_key, "button", idle)])
        elif self.part == "Music":
            src = ("Source:", [("MUSICBRAINZ", None, ("tab", True), True)])
        else:
            src = ("Source:", [("SUBDL", None, ("tab", True), True), ("KEY", self._subdl_key, "button", idle)])
        return [[loc, scrape, src]]

    def _scrape_selected(self):
        """SCRAPE SELECTED: SCRAPE ALL for only the items selected (two or more; one is fixed with SCRAPE beside the name box)."""
        chosen = self._selected()
        if len(chosen) < 2 or self.running:
            return
        if self.part == "Games":
            consoles = sorted({it[0] for it in chosen})
            pairs = [(it[0], it[1]) for it in chosen]
            self._run(lambda p, s: self.sc.scan_games(consoles, p, s, lambda c, g: None, only=pairs),
                      lambda r: (self._done_not(r[0], r[1], "(%d TO PICK: PRESS SCRAPE ON EACH)" % len(r[2]) if r[2] else ""), self._show_covers()))
        else:
            self._scrape_all(only=chosen)

    def _remove_selected(self):
        """REMOVE SELECTED: after YES, the items selected go to the Recycle Bin (games' ROMs, videos with their captions, CD folders, caption files)."""
        chosen = self._selected()
        if not chosen or self.running:
            return
        names = ", ".join(g[1] for g in chosen[:3]) + (" and %d more" % (len(chosen) - 3) if len(chosen) > 3 else "")
        what = {"Games": ("GAME", "Their ROM files go to the Recycle Bin, so they leave this list and the emulator's."),
                "Videos": ("VIDEO", "The video files and their caption files go to the Recycle Bin, so they leave this list and the program's."),
                "Music": ("CD", "The CD folders go to the Recycle Bin, so they leave this list and the program's. A CD in a drive stays."),
                "Captions": ("CAPTION FILE", "The caption files beside these videos go to the Recycle Bin; the videos stay.")}[self.part]
        M.sheet("REMOVE %d %s%s?" % (len(chosen), what[0], "" if len(chosen) == 1 else "S"), "%s. %s" % (names, what[1]),
                buttons=[("YES", lambda: self._remove_now(chosen), "go"), ("NO", None, "danger")])

    def _remove_now(self, chosen):
        part = self.part

        def work(progress, stop):
            return self.sc.remove_games(chosen) if part == "Games" else self.sc.remove_items(part, chosen)

        def done(result):
            removed, failed = result if isinstance(result, tuple) else (0, [str(result)])
            self.marked, self.item_i, self.group_pick = set(), None, None
            self.status = "%d removed" % removed + ("; %d could not be: %s" % (len(failed), ", ".join(failed[:3])) if failed else "")
            if part == "Games":
                self._consoles_again()
            else:
                self._find(part)
        self._run(work, done)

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

    def _group_width(self, name, buttons):
        return M.font(M.SMALL_FONT_PX).size(name)[0] + 8 + sum(self._bw(b[0]) + 6 for b in buttons)

    def _rows_that_fit(self, box_w):
        """The page's rows of button groups, a row too wide for box_w broken between its groups onto more rows."""
        out = []
        for groups in self._groups():
            line, used = [], 0
            for g in groups:
                w = self._group_width(*g)
                if line and used + w + 4 * (len(line) + 2) > box_w:
                    out.append(line)
                    line, used = [], 0
                line.append(g)
                used += w
            if line:
                out.append(line)
        return out

    def _draw_groups(self, s, box):
        col = M.colours()
        rows = self._rows_that_fit(box.w)
        row_h = M.SMALL_BUTTON_H
        top = box.y + (box.h - len(rows) * row_h - (len(rows) - 1) * M.GAP) // 2
        for r_i, groups in enumerate(rows):
            y = top + r_i * (row_h + M.GAP)
            widths = [self._group_width(name, buttons) for name, buttons in groups]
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

    def _bw(self, text):
        # WARNING: owner 2026-12-19 ("the console name area when you change what console to scan, should not change sizes. it should be as big as its biggest name, stay that size and center all text"): the console's name button is as wide as the longest console name; the button centres its text.
        if self.part == "Games" and self.consoles and text in self._console_names():
            return max(M.font(M.SMALL_FONT_PX).size(n)[0] for n in self._console_names()) + 16
        return M.font(M.SMALL_FONT_PX).size(text)[0] + 16

    def _console_names(self):
        names = getattr(self, "_names_for", (None, ()))
        if names[0] != tuple(self.consoles):
            names = (tuple(self.consoles), tuple(self.sc.console_label(c) for c in self.consoles) + ("-",))
            self._names_for = names
        return names[1]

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
        bw = int((view.h - 2 * M.GAP) * BIG_SHAPE) + 8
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
                arrow_w = M.tree_arrow(s, (x, cy), M.TREE_ARROW_PX, path in self.open_folders, ink) if count else M.TREE_ARROW_PX
                x = self._icon(s, "folder", x + arrow_w + 4, cy)
                M.cell_text(s, name, M.SMALL_FONT_PX, ink, x, cy, edge - 4)
                if buttons:
                    tag = M.font(M.SMALL_FONT_PX).render(HIDDEN_TEXT if gone else "%d items" % count, True, ink)
                    s.blit(tag, tag.get_rect(center=((edge + rows_area.right) // 2, cy)))
                continue
            _t, i, depth = r
            item = self.items[i]
            gone = item in self.hidden
            if i == self.item_i or item in self.marked:
                pygame.draw.rect(s, col["pick"], (rows_area.x, y, rows_area.w, M.ROW_PX))
            x = self._icon(s, self._item_icon(item), rows_area.x + 8 + depth * INDENT_PX, cy)
            ink = col["muted"] if gone else col["text"]
            if not buttons and not gone:
                ink = col["green"] if self.flags.get(item) else col["text"]
            M.cell_text(s, item[1], M.SMALL_FONT_PX, ink, x, cy, edge - 4)
            if buttons and gone:
                tag = M.font(M.SMALL_FONT_PX).render(HIDDEN_TEXT, True, col["muted"])
                s.blit(tag, tag.get_rect(center=((edge + rows_area.right) // 2, cy)))
            elif buttons:
                cw = change_w - 24
                rect = pygame.Rect((edge + rows_area.right - cw) // 2, cy - M.SMALL_BUTTON_H // 2 + 1, cw, M.SMALL_BUTTON_H - 2)
                M.button(s, rect, "CHANGE", lambda n=i: self._change_cover(n), kind="go" if self.flags.get(item) else "danger", small=True)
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

    def _grid_pictures(self):
        """The covers the grid shows: on Games, only the console's while its folder or one of its games is picked; else every cover."""
        console = None
        if self.part == "Games":
            if self.group_pick and str(self.group_pick).startswith(CONSOLE_GROUP):
                console = str(self.group_pick)[len(CONSOLE_GROUP):]
            elif self.picked() is not None:
                console = self.picked()[0]
        if console != self._grid_focus:
            self._grid_focus, self.first_thumb = console, 0
        return self.pictures_of.get(console, []) if console else self.pictures

    def _draw_grid(self, s, area):
        # WARNING: owner 2026-12-20 ("bigger gap above top image so it dont hug the top, and if there are images lower then that you should see them cut off and scroll down to see them. i dont want it to refresh the page as i scroll but actually scroll"): the grid starts GRID_TOP_PAD_PX below its edge and moves GRID_STEP_PX at a time; a row part way out of sight is drawn cut off at the edge. first_thumb counts those steps.
        col = M.colours()
        pictures = self._grid_pictures()
        grid = pygame.Rect(area.x, area.y, area.w - M.SCROLL_W, area.h)
        cell = THUMB_PX + 8
        step = max(1, int(GRID_STEP_PX))
        cols = max(1, (grid.w - 8) // cell)
        total_rows = (len(pictures) + cols - 1) // cols
        content_h = GRID_TOP_PAD_PX + total_rows * cell + GRID_TOP_PAD_PX
        shown = max(1, grid.h // step)
        total = max(shown, -(-content_h // step))
        self.first_thumb = max(0, min(self.first_thumb, total - shown))
        self.layout.update(grid=grid, grid_cols=cols, grid_rows=max(1, grid.h // cell))
        M.scrollbar(s, (grid.right, area.y, M.SCROLL_W, area.h), self.first_thumb, shown, total, "grid")
        left = grid.x + max(4, (grid.w - cols * cell) // 2)
        self._spots = []
        top = grid.y + GRID_TOP_PAD_PX - self.first_thumb * step
        first_row = max(0, (grid.y - top) // cell)
        last_row = min(total_rows - 1, (grid.bottom - top) // cell)
        held = s.get_clip()
        s.set_clip(grid.clip(held) if held else grid)
        try:
            for row in range(first_row, last_row + 1):
                for c in range(cols):
                    n = row * cols + c
                    if n >= len(pictures):
                        break
                    p = pictures[n][0]
                    img = _thumb(self.part, p)
                    if img is None:
                        continue
                    cx, cy = left + c * cell + 4, top + row * cell
                    x, y = cx + (THUMB_PX - img.get_width()) // 2, cy + (THUMB_PX - img.get_height()) // 2
                    s.blit(img, (x, y))
                    if p == self.sel:
                        pygame.draw.rect(s, col["border"], (x - 3, y - 3, img.get_width() + 6, img.get_height() + 6), 2)
                    spot = pygame.Rect(x, y, img.get_width(), img.get_height()).clip(grid)
                    if spot.w > 0 and spot.h > 0:
                        self._spots.append((spot, p))
        finally:
            s.set_clip(held)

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
        M.label(s, (area.right - 6, area.bottom - 4), os.path.basename(self.sel), M.SMALL_FONT_PX, col["muted"], anchor="bottomright", bold=False)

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
                if self.part == "Games":
                    _box = _cover_rect(pic_area)
                    self._choice_img = M.fit_picture(img, _box.w, _box.h, stretch=True)
                else:
                    self._choice_img = M.fit_picture(img, pic_area.w, pic_area.h)
                self._choice_img_key = key
            s.blit(self._choice_img, self._choice_img.get_rect(center=pic_area.center))
            many = len(self.choices) > 1
            M.arrow_button(s, (area.x, pic_area.centery - 35, arrow_w, 70), "left", lambda: self._step_choice(-1), enabled=many)
            M.arrow_button(s, (area.right - arrow_w, pic_area.centery - 35, arrow_w, 70), "right", lambda: self._step_choice(1), enabled=many)
            sw = M.button_width("SELECT")
            M.button(s, (area.centerx - sw // 2, area.bottom - M.BUTTON_H, sw, M.BUTTON_H), "SELECT", self._select_choice, kind="go")
            return
        if self.sel and self._sel_part == self.part:
            if self.part == "Games":
                _box = _cover_rect(area)
                img = M.picture(self.sel, _box.w, _box.h, stretch=True)
            else:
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
            self.first_thumb = max(0, self.first_thumb + (GRID_WHEEL_STEPS if rows > 0 else -GRID_WHEEL_STEPS))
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
                    # WARNING: owner 2026-12-19 ("clicking on the folder should not open it, just select it. thats what the arrow is for"): a click on the folder picks it; only its arrow opens or closes it.
                    arrow_x = area.x + 8 + r[2] * INDENT_PX
                    if arrow_x - 4 <= pos[0] <= arrow_x + M.TREE_ARROW_PX + 4:
                        (self.open_folders.discard if r[1] in self.open_folders else self.open_folders.add)(r[1])
                        self._build_rows()
                    else:
                        self.group_pick, self.item_i, self.marked = r[1], None, set()
                else:
                    self._mark(r[1], mods)
                    self._select(r[1])
            return
        for rect, p in getattr(self, "_spots", []):
            if rect.collidepoint(pos):
                self.mode, self.sel = "picture", p
                return

    def _mark(self, i, mods):
        """The games marked for REMOVE GAMES: a click marks one, Ctrl+click adds or takes off one, Shift+click every game row from the last one clicked (owner 2026-12-19)."""
        # WARNING: owner 2026-12-19 ("you can highlight a single or multiple games with shift click or CTRL click or single click a file. and hit remove games and they will be removed").
        item = self.items[i]
        shown = [r[1] for r in self.rows if r[0] == "item"]
        if mods & pygame.KMOD_SHIFT and self._mark_anchor in self.items and self.items.index(self._mark_anchor) in shown and i in shown:
            a, b = sorted((shown.index(self.items.index(self._mark_anchor)), shown.index(i)))
            span = {self.items[k] for k in shown[a:b + 1]}
            self.marked = (self.marked | span) if mods & pygame.KMOD_CTRL else span
            return
        if mods & pygame.KMOD_CTRL:
            (self.marked.discard if item in self.marked else self.marked.add)(item)
        else:
            self.marked = {item}
        self._mark_anchor = item

    def drag_to(self, drag, pos):
        if drag.get("kind") == "divider":
            self.list_w = max(LIST_LIMITS[0], min(LIST_LIMITS[1], drag["start_w"] + pos[0] - drag["start_x"]))

    @property
    def list_w(self):
        """The width of the list beside the pictures on the tab shown now."""
        return self._list_ws.get(self.part, self._list_w_default)

    @list_w.setter
    def list_w(self, value):
        self._list_ws[self.part] = int(value)

    def drag_end(self, drag, pos):
        if drag.get("kind") == "divider":
            widths = dict(self._cfg("scrapers.view_widths", {}) or {})
            widths["list:" + self.part] = int(self.list_w)
            self._set_cfg("scrapers.view_widths", widths)

    def release(self, pos):
        return None


CONSOLE_GROUP = "console:"


def _console_tree(items, roots, label_of, order=()):
    """The Games list as consoles: a folder for each console with games, holding its games by name (one row a game, wherever its ROM lies; the games of the folders added are sorted in among them)."""
    # WARNING: owner 2026-12-19 ("the added folder should not be there. it should have taken any games it found in those added folders and made them appear in their right game folders"); owner 2026-12-19 ("in the game scraper it should show the availible consoles no the file explorer. when you choose a folder, it sorts those games to show up in the folder they belong to. that way can one console makes sense and you can see them all and it will not take in doubles"): the games of every folder added are sorted into their console's folder; games() already keeps one row a game name a console.
    by_console, seen = {}, set()
    for it in items or []:
        key = (it[0], str(it[1]).lower())
        if key in seen:
            continue
        seen.add(key)
        by_console.setdefault(it[0], []).append(it)
    ranked = {c: i for i, c in enumerate(order or ())}
    rows = []
    # WARNING: owner 2026-12-22 ("it should show all available consoles. if no games got added to it its just missing its drop down arrow until something is added"): every console is listed; one with no games has a count of 0 and no arrow.
    for console in sorted(set(by_console) | set(order or ()), key=lambda c: (ranked.get(c, len(ranked)), str(label_of(c)).lower())):
        games = sorted(by_console.get(console, []), key=lambda it: _natural_name(it[1]))
        rows.append(("folder", CONSOLE_GROUP + console, label_of(console), [("item", it) for it in games], len(games)))
    return rows


def _natural_name(text):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", str(text))]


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
