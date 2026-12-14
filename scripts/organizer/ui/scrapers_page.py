"""
scrapers_page.py: the Scrapers tab of the Media Organizer (owner 2026-12-09: the scrapers move out of the Retro TV Emulator's menus into the Organizer; the words follow the emulator's own Scan For Cover Art and Search By Hand pages).

    [ Games ] [ Videos ] [ Music ] [ Captions ]
    Games:    Location: ADD FOLDER  REMOVE FOLDER          Consoles: ALL CONSOLES  ONE CONSOLE  ◄ console ►
              Source: LIBRETRO THUMBNAILS  SCREENSCRAPER    Scrape: SCRAPE ALL  HIDE  UNHIDE           (CLEAR COVER ART at the window's bottom left)
    Videos:   Location: ADD FOLDER  REMOVE FOLDER          Source: TMDB  TVMAZE
              Scrape: SCRAPE ALL  HIDE  UNHIDE                                                        (the folders added, else every drive)
    Music:    Location: ADD FOLDER  REMOVE FOLDER          Source: MUSICBRAINZ
              Scrape: SCRAPE ALL  HIDE  UNHIDE                                                        (the folders added, else backed-up CDs on every drive and the CDs in the drives)
    Captions: Source: SUBDL                                Scrape: SCRAPE ALL                         (the Videos list; every caption file is checked against its video)
    under them: "%d DONE, %d NOT" and the load bar; then the list (name box and SCRAPE above it, a CHANGE on each item), the covers of
    the console or part picked, and the big picture (a cover, Not Found, the buffer wheel, or the ones found to pick from with SELECT)

The work runs in a thread; what it finds comes back to the window through win.q ("call", (fn,)).
"""
import os, io, logging, threading, tkinter as tk
from tkinter import ttk
import config as C
# WARNING: logs.failed: a failure carried past is written down once
import logs
import theme as T, sheet, loadbar, skin

# WARNING: under "assistant", so its lines reach logs/assistant.log and the program's media_organizer.log; logs.get names them the same way
log = logging.getLogger("assistant." + __name__.split(".")[-1])

# WARNING: owner 2026-12-10: "space out the scraper buttons some and add a viewing window to see the images": the gaps between the buttons and between the rows, and the viewing window's thumbnails (their height), how many it shows at most, the big picture's longest side, the Games list's width and how often it looks again while a scan runs.
try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_SCRAPERS_PAGE_*); they are used only when that module fails to import.
BUTTON_GAP = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_BUTTON_GAP", 12) if _gov is not None else 12
ROW_GAP = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_ROW_GAP", 8) if _gov is not None else 8
THUMB_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_THUMB_PX", 120) if _gov is not None else 120
THUMBS_MAX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_THUMBS_MAX", 600) if _gov is not None else 600
BIG_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_BIG_PX", 420) if _gov is not None else 420
BIG_GAP_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_BIG_GAP_PX", 10) if _gov is not None else 10
# WARNING: owner 2026-12-12: the big picture's area is a cover of its height wide: a CD is square, game boxes and video posters stand
BIG_SHAPES = {"Music": 1.0, "*": 0.72}
BIG_SHARE = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_BIG_SHARE", 0.45) if _gov is not None else 0.45
LINE_ROOM_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_LINE_ROOM_PX", 6) if _gov is not None else 6
GRIP_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_GRIP_PX", 12) if _gov is not None else 12
# WARNING: the narrowest and widest the list can be dragged
AREA_LIMITS = {"list": (180, 760)}
LIST_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_LIST_PX", 380) if _gov is not None else 380
COVERS_COLUMNS = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_COVERS_COLUMNS", 3) if _gov is not None else 3
CHANGE_GAP_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_CHANGE_GAP_PX", 12) if _gov is not None else 12
GAME_ROW_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_GAME_ROW_PX", 28) if _gov is not None else 28
GAME_BUTTON_PX = T.SMALL_BUTTON_PX
NOT_FOUND_RED = "#ff4d5e"
PICTURE_TYPES = ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp")
LOOK_AGAIN_MS = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_LOOK_AGAIN_MS", 3000) if _gov is not None else 3000
# WARNING: owner 2026-12-10: "if i click on the name and it dont have an image, it should show no image in the right single image , blank box that says \"Not Found\"" and "while it scraps that single image. use our buffer circle from the retro tv emulator on the black image before it shows not found": the box's words, how tall the wheel is, and the box's width to its height (a cover's shape).
NOT_FOUND_TEXT = "Not Found"
WHEEL_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_WHEEL_PX", 120) if _gov is not None else 120
INDENT_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_INDENT_PX", 18) if _gov is not None else 18
BAR_GAP_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_BAR_GAP_PX", 12) if _gov is not None else 12
PARTS_PAD_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_PARTS_PAD_PX", 10) if _gov is not None else 10
# WARNING: owner 2026-12-12: "a hidden tag instead of change button"
HIDDEN_TEXT = "HIDDEN"
ROW_ICON_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_ROW_ICON_PX", 16) if _gov is not None else 16
# WARNING: a disc image is drawn with the disc
DISC_IMAGE_EXTS = (".iso", ".img", ".bin", ".cue", ".nrg", ".mdf", ".mds")
NAME_LEFT_PX = getattr(_gov, "ORGANIZER_SCRAPERS_PAGE_NAME_LEFT_PX", 12) if _gov is not None else 12


class ScrapersPage:
    def __init__(self, page, win):
        self.page, self.win = page, win
        self.running = False; self._stop = False
        self._refreshing = False; self._refresh_again = False
        from tools import scrapers
        self.sc = scrapers
        # WARNING: owner 2026-12-10: "center the game, videos, music, and captions tabs".
        tab_row = tk.Frame(page); tab_row.pack(fill="x", pady=(0, ROW_GAP + 4)); win._bg(tab_row)
        tabs = tk.Frame(tab_row); tabs._noflow = True; tabs.pack(anchor="center"); win._bg(tabs)
        self.parts, self.part_btns = {}, {}
        # WARNING: owner 2026-12-12: "put a matching border around the folder: source:, scrape all button rows. a rectangle border that goes around the whole area that lines up with the left and right sides of the border below it holding the images and file explorer. leave the load bar between the two of them": the same 1 px line of the theme's border colour as the viewing window's.
        body = tk.Frame(page, highlightthickness=1, bd=0); body.pack(fill="x"); win._bg(body)
        def _edge(): body.configure(highlightbackground=T.PALETTE["border"], highlightcolor=T.PALETTE["border"])
        _edge(); T.on_change(_edge)
        for name, build in (("Games", self._games), ("Videos", self._videos), ("Music", self._music), ("Captions", self._captions)):
            b = T.Button(tabs, name, lambda n=name: self.show(n), kind="tab"); b.pack(side="left", padx=(0 if name == "Games" else BUTTON_GAP // 2, 0 if name == "Captions" else BUTTON_GAP // 2)); self.part_btns[name] = b
            f = tk.Frame(body); win._bg(f); build(f); self.parts[name] = f
        # WARNING: owner 2026-12-12: "the gap between load bar and bottom border rectangle, should be the same gap between the new border and the load bar up top": BAR_GAP_PX above and below the bar; the status line takes room only while it has something to say.
        self.status = T.Label(page, "", kind="small", anchor="w", justify="left")
        self.bar = ttk.Progressbar(page, style="Load.Horizontal.TProgressbar", mode="determinate", maximum=100)
        self.bar.pack(fill="x", pady=BAR_GAP_PX)
        # WARNING: the covers of the part (and console) picked
        self.viewer = Viewer(page, win)
        self.viewer.pack(fill="both", expand=True)
        self.viewer.on_pick = self._pick_changed
        self.show("Games")

    # WARNING: ------------------------------------------------------------ the three parts
    def bottom_left(self, on_page):
        """CLEAR COVER ART at the window's bottom left while Scrapers' Games is shown"""
        if getattr(self.win, "foot_left", None) is None or not hasattr(self, "clear_btn"): return
        try:
            if on_page and getattr(self, "part", "") == "Games": self.clear_btn.pack(side="left")
            else: self.clear_btn.pack_forget()
        except tk.TclError as _failed: logs.failed("scrapers_page.ScrapersPage.bottom_left", _failed)

    def show(self, name):
        self.part = name
        for n, f in self.parts.items():
            f.pack_forget(); self.part_btns[n].set_active(n == name)
        self.parts[name].pack(fill="x", padx=PARTS_PAD_PX, pady=(PARTS_PAD_PX // 2, PARTS_PAD_PX))
        self.bottom_left(True)
        self._show_covers()
        self._pick_changed()
        # WARNING: owner 2026-12-12 ("make on open scan"): opening a part looks again: Games sorts the folder in its box, Videos and Captions look for the videos, Music for the CDs (the DVD or CD FOLDER, else every drive); the Games list also holds the program's own ROMs.
        self._look_on_open(name)

    def _look_on_open(self, name):
        """the look of a part opened; while other work runs it waits for that work, then runs if the part is still the one shown"""
        if self.running: self._look_due = name; return
        self._look_due = None
        if name == "Games": self._scan_game_folders()
        else: self._find(name)

    def cover_folders(self):
        """the folders the part picked keeps its covers in (none for Captions: they have no pictures)"""
        try: main = self.sc.main_dir()
        except Exception as _failed: logs.failed("scrapers_page.ScrapersPage.cover_folders", _failed); return []
        box = os.path.join(main, "images", "boxart")
        part = getattr(self, "part", "Games")
        # WARNING: owner 2026-12-10: "the middle area with the images in them, should not be ever image, just the images of the console listed above. change arrow reveals new console, shows new images for that console".
        if part == "Games":
            shown = self._shown_console()
            return [os.path.join(box, shown)] if shown else []
        if part == "Videos": return [os.path.join(box, "DVDs")]
        if part == "Music": return [os.path.join(box, "CDs")]
        return []

    def _show_covers(self):
        """the list and the covers of the part (and console) picked: worked out on the list thread, so the window never waits on the drives, and drawn once they are ready; a call while one is being worked out asks for one more after it"""
        # WARNING: owner 2026-12-10: "it went not responding and never recovered": this ran on the window's thread, again every LOOK_AGAIN_MS while a scan ran, and asked the drives about every item and read every cover picture.
        if not hasattr(self, "viewer") or "Music" not in self._row_btns(): return
        if self._refreshing: self._refresh_again = True; return
        self._refreshing, self._refresh_again = True, False
        part, shown, folders = self.part, self._shown_console(), self.cover_folders()
        held = set(self.viewer._thumbs)
        self.viewer.layout_for(part)
        def work():
            items = flags = tree = None; pics, thumbs = [], {}; roots, hidden, hidden_folders = [], set(), set()
            try:
                items = self._items_of(part, shown)
                if items is not None:
                    flags = self.sc.caption_flags(items) if part == "Captions" else self.sc.covers_of(items)
                    roots = self.sc.part_folders(part)
                    tree = self.sc.folder_tree(items, roots)
                    hidden = {tuple(it) for it in items if self.sc.item_hidden(tuple(it))}
                    hidden_folders = {path for path in _folder_paths(tree) if self.sc.folder_hidden(path)}
                order = [flags.get(it) for it in _items_in_order(tree, items)] if flags and part != "Captions" else []
                pics = Viewer.pictures(folders, [o for o in order if isinstance(o, str)]); thumbs = Viewer.make_thumbs(pics, held)
            except Exception: log.exception("the %s list", part)
            def back():
                self._refreshing = False
                if part == self.part:
                    try:
                        self.viewer.set_games(items, flags, self._scrape_one, self._own_picture, tree=tree, kind=part, hidden=hidden, hidden_folders=hidden_folders, roots=roots)
                        self._pick_changed()
                        self.viewer.show_pictures(folders, pics, thumbs)
                    except tk.TclError:
                        # WARNING: the normal end: the window or the part of it is already closed.
                        return
                if self._refresh_again or part != self.part: self._show_covers()
            self._post(back)
        threading.Thread(target=work, name="scrapers list", daemon=True).start()

    def _items_of(self, part, shown):
        """the list of a part: Games the games of the console shown, Videos and Music what the look on opening found, Captions the Videos list"""
        if part == "Games": return [tuple(g) for g in self.sc.games([shown], with_ignored=True)] if shown else []
        if part == "Videos": return self.sc.video_items(with_hidden=True)
        if part == "Music": return self.sc.cd_items(with_hidden=True)
        if part == "Captions": return self.sc.caption_items()
        return None

    def _after_item(self, item):
        self.viewer.pick_after_refresh(item); self._show_covers()

    def _scrape_one(self, item, words):
        """SCRAPE beside the name box: one item's cover looked up by the name typed; the buffer wheel turns on the black box meanwhile, then the cover, the ones found to pick from, or Not Found"""
        if not words.strip() or self.running: return
        sources = self._sources() if hasattr(self, "video_sources") else ("tmdb", "tvmaze")
        self.viewer.busy(item)
        self._run(lambda p, s: self.sc.scrape_choices(item, words.strip(), sources, s), lambda r: self._after_scrape(item, r))

    def _after_scrape(self, item, result):
        state, choices = result if isinstance(result, tuple) else ("none", [])
        if state == "choose": self.viewer.choose(item, choices, lambda m, data: self._give_choice(item, m, data))
        elif state == "given": self._after_item(item)
        else: self.viewer.not_found(item)

    def _give_choice(self, item, match, data):
        """SELECT under the big picture: the one shown becomes the item's cover"""
        self._run(lambda p, s: self.sc.give_choice(item, match, data), lambda _ok: self._after_item(item))

    def _own_picture(self, item, path):
        """CHANGE / NOT FOUND: the picture picked is copied in as the item's cover"""
        self._run(lambda p, s: self.sc.own_item_cover(item, path), lambda _ok: self._after_item(item))

    def _hide(self):
        """HIDE: the row picked (a game, video or CD, or a folder and everything in it) stays in this list greyed with HIDDEN, and leaves the program's own list"""
        # WARNING: owner 2026-12-10: "the hide is to hide it from this list and the retro tv emulator list"; owner 2026-12-12: "click on a folder or file and hide it. it will become greyed out with a hidden tag instead of change button".
        row = self.viewer.picked_row()
        if row is None or self.running: return
        try: self.sc.hide_folder(row[1]) if row[0] == "folder" else self.sc.ignore_item(row[1])
        except Exception: log.exception("hiding %s", row[1]); return
        self._show_covers(); self._pick_changed()

    # WARNING: owner 2026-12-12: "the top scrape button needs to become scrape all" (the SCRAPE beside the name box stays SCRAPE: it looks up one).
    def _centred_buttons(self, parent, buttons, right=()):
        """a row of buttons centred under the rows above, and the buttons of right at the row's right end"""
        row = tk.Frame(parent); row.pack(fill="x", pady=(ROW_GAP + 4, 0)); self.win._bg(row)
        mid = tk.Frame(row); mid._noflow = True; mid.pack(anchor="center"); self.win._bg(mid)
        made = [T.Button(mid, text, fn, kind=kind) for text, fn, kind in buttons]
        for i, b in enumerate(made): b.pack(side="left", padx=(0 if i == 0 else BUTTON_GAP // 2, 0 if i == len(made) - 1 else BUTTON_GAP // 2))
        for text, fn, kind in right:
            b = T.Button(row, text, fn, kind=kind); b.place(relx=1.0, rely=0.5, anchor="e"); made.append(b)
        return made

    # WARNING: owner 2026-12-13 (a picture of the page): "make the buttons in the order you see in the image. make the text bigger to match the image for the Source:, Consoles:, type title text for the options. after making all the console, source, location, etc 2 rows instead of 3": each part's choices are named groups (Location:, Consoles:, Source:, Scrape:) in the title's gold at HEADING size, two groups to a row, evenly spaced (_place_spread, again on every resize).
    def _group(self, row, label):
        """one named group of a part's row: its gold name, then the buttons put in it"""
        # WARNING: fit.py leaves these rows as they are
        g = tk.Frame(row); g._noflow = True; self.win._bg(g)
        T.Label(g, label, kind="heading", anchor="w").pack(side="left", padx=(0, BUTTON_GAP))
        return g

    def _spread_row(self, f, top_gap=ROW_GAP // 2 + 1):
        """a row of a part whose groups (_group) stand evenly spaced across it"""
        row = tk.Frame(f); row.pack(fill="x", pady=(top_gap, ROW_GAP // 2 + 1)); self.win._bg(row)
        row._groups = []
        row.bind("<Configure>", lambda e, r=row: self._place_spread(r))
        return row

    def _add_buttons(self, g, buttons):
        """the buttons of a group, side by side: [(text, command, kind)], made and returned"""
        made = [T.Button(g, text, fn, kind=kind) for text, fn, kind in buttons]
        for i, b in enumerate(made): b.pack(side="left", padx=(0, 0 if i == len(made) - 1 else BUTTON_GAP))
        return made

    def _games(self, f):
        # WARNING: owner 2026-12-10: "add folder should be first option"; ADD FOLDER picks the folder and sorts its ROMs to their consoles the way Scan For Roms does, SCRAPE fetches the covers.
        # WARNING: owner 2026-12-13: the order of the picture: Location: ADD FOLDER, REMOVE FOLDER and Consoles: ALL CONSOLES, ONE CONSOLE, the arrows and the console on the first row; Source: LIBRETRO THUMBNAILS, SCREENSCRAPER and Scrape: SCRAPE ALL, HIDE, UNHIDE on the second.
        top, low = self._spread_row(f), self._spread_row(f, top_gap=ROW_GAP)
        top._groups.append(self._folder_group(top, "Games"))
        r = self._group(top, "Consoles:"); top._groups.append(r); self._console_part = r
        # WARNING: owner 2026-12-10: "for games it should show up with a list of games per console", then "it only shows consoles for the roms it finds ... so if a console is off but it finds roms for it, they will show up".
        try: self.consoles = self.sc.consoles_with_games()
        except Exception: log.exception("the consoles"); self.consoles = []
        # WARNING: owner 2026-12-10: "add a button next to all consoles named one console. make the console names a button to select if that one console is selected. so you can still navigate and look at other consoles with the arrows and not stop the scrapping process": ALL CONSOLES or ONE CONSOLE is what SCRAPE fetches; the arrows only change the console shown (its games and its covers); the console's name (or ONE CONSOLE) picks the one shown.
        # WARNING: the console shown
        self.console_i = 0
        # WARNING: the one console SCRAPE fetches, None: all consoles
        self.scope_one = None
        self.all_btn = T.Button(r, "ALL CONSOLES", lambda: self._pick_console(-1), kind="tab"); self.all_btn.pack(side="left", padx=(0, BUTTON_GAP))
        self.one_btn = T.Button(r, "ONE CONSOLE", lambda: self._pick_console(self.console_i), kind="tab"); self.one_btn.pack(side="left", padx=(0, BUTTON_GAP * 2))
        T.Button(r, "", lambda: self._step_console(-1), arrow="left").pack(side="left")
        self.console_btn = T.Button(r, "", lambda: self._pick_console(self.console_i), kind="tab", width=18); self.console_btn.pack(side="left", padx=BUTTON_GAP // 2)
        T.Button(r, "", lambda: self._step_console(1), arrow="right").pack(side="left")
        self._pick_console(-1)
        r = self._group(low, "Source:"); low._groups.append(r); self._source_part = r
        self.r_libretro, ss = self._add_buttons(r, (("LIBRETRO THUMBNAILS", lambda: None, "tab"), ("SCREENSCRAPER", lambda: None, "tab")))
        self.r_libretro.set_active(True); ss.set_enabled(False)
        # WARNING: owner 2026-12-10: "remove search by hand button" (a game's cover is looked for by hand with the name box and its SCRAPE above the list).
        # WARNING: owner 2026-12-12: "make add folder scan, make on open scan ... if you ignore stuff, it stays ignored until start scan is used. that is its only use at this point. so replace it with a hind and unhide button instead of start scan and ignore": no START SCAN or IGNORE; HIDE takes the item picked off this list and the program's, UNHIDE (lit while this part has something hidden) lists every hidden one of this part again.
        r = self._group(low, "Scrape:"); low._groups.append(r)
        self.scrape_btn, self.game_hide_btn, unhide = self._add_buttons(r, (
            ("SCRAPE ALL", self._scan_games, "go"), ("HIDE", self._hide, "button"), ("UNHIDE", self._unhide, "button")))
        # WARNING: owner 2026-12-12: "then move clear cover art to the bottom left" (the window's bottom row, CLOSE at its right).
        foot = getattr(self.win, "foot_left", None)
        if foot is not None:
            self.clear_btn = T.Button(foot, "CLEAR COVER ART", lambda: sheet.yes_no(self.win, "ARE YOU SURE?", self._clear_games), kind="danger")
        else: self.clear_btn = self._centred_buttons(f, (), right=(("CLEAR COVER ART", lambda: sheet.yes_no(self.win, "ARE YOU SURE?", self._clear_games), "danger"),))[0]
        self._row_btns()["Games"] = (self.game_hide_btn, unhide)

    def _place_spread(self, row):
        """a row's groups evenly spaced: the same gap at the left, between them and at the right"""
        # WARNING: owner 2026-12-12 ("the source and consoles options have been pushed right again. they should have the same gap on the left, right and inbetween them. its called evenly spaced out"): equal gaps, again on every resize.
        groups = getattr(row, "_groups", [])
        if not groups: return
        try:
            w = row.winfo_width(); widths = [g.winfo_reqwidth() for g in groups]; h = max(g.winfo_reqheight() for g in groups)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            return
        if int(row.cget("height")) != h: row.configure(height=h)
        # WARNING: a narrow window: the gaps shrink together, nothing is cut off
        gap = max(2, (w - sum(widths)) // (len(groups) + 1))
        x = gap
        for g, gw in zip(groups, widths):
            g.place(x=x, y=(h - g.winfo_reqheight()) // 2); x += gw + gap

    # WARNING: owner 2026-12-12: "make sure add folder has a remove folder next to it. and each time folder is added unless its already in a folder thats on the list, is added to the list, not replacing the list"; "each folder added is a main folder with drop down to its folders and files. to remove a folder, click on the main added folder and the remove folder will ungrey and you can click it. if you want to remove anything inside that folder it needs to be hidden".
    def _folder_group(self, row, part):
        """Location: ADD FOLDER and REMOVE FOLDER (red, lit while an added folder's own row is picked); the folders added show as the main folders of the list"""
        # WARNING: owner 2026-12-12: "remove the showing of the folder location next to add folder. it already shows up in the list bottom left".
        g = self._group(row, "Location:")
        # WARNING: owner 2026-12-12: "when remove folder comes up, it should be red"
        add, rm = self._add_buttons(g, (("ADD FOLDER", lambda: self._add_folder(part), "button"), ("REMOVE FOLDER", lambda: self._remove_folder(part), "danger")))
        rm.set_enabled(False)
        self.__dict__.setdefault("_folder_rows", {})[part] = rm
        return g

    def _add_folder(self, part):
        """ADD FOLDER: the chooser's ADD keeps each folder, DONE adds every one kept to the part's list (one already in a folder on it is not added), then they are looked through at once"""
        def got(picked):
            # WARNING: media_folders writes why one was not added
            added = [p for p in picked or [] if self.sc.add_part_folder(part, p) == "added"]
            if not added: return
            if part == "Games":
                def sort_each(progress, stop):
                    for p in added:
                        if stop(): break
                        self.sc.sort_folder(p, progress, stop)
                self._run(sort_each, lambda _found: self._consoles_again())
            else: self._find(part)
        try: added = self.sc.part_folders(part)
        except Exception as _failed: logs.failed("scrapers_page.ScrapersPage._add_folder", _failed); added = []
        sheet.choose_folders(self.win, "Which folder?", got, start=(added[-1] if added else None))

    def _remove_folder(self, part):
        """REMOVE FOLDER: the added folder whose own row is picked leaves the list, and what was found in it leaves this list and the program's"""
        row = self.viewer.picked_row()
        if row is None or row[0] != "folder" or self.running: return
        if not self.sc.remove_part_folder(part, row[1]): return
        self.viewer.forget_pick()
        if part == "Games": self._consoles_again()
        else: self._find(part)
        self._pick_changed()

    def _scan_game_folders(self):
        """opening Games: every added folder is looked through again (a ROM put in since joins, one taken out leaves); a game hidden stays hidden"""
        self._run(lambda progress, stop: self.sc.sort_all_folders(progress, stop), lambda _found: self._consoles_again())

    def _pick_console(self, i):
        """ALL CONSOLES (i < 0), or the one console i: what SCRAPE fetches; the one console is also the one shown"""
        if i >= 0 and self.consoles:
            self.console_i = i % len(self.consoles); self.scope_one = self.consoles[self.console_i]
        else: self.scope_one = None
        self._console_buttons(); self._show_covers()

    def _step_console(self, d):
        """the arrows: the next or the last console is shown (its games and covers); what SCRAPE fetches does not change"""
        if not self.consoles: return
        self.console_i = (self.console_i + d) % len(self.consoles)
        self._console_buttons(); self._show_covers()

    def _console_buttons(self):
        shown = self._shown_console() or ""
        self.console_btn.configure(text=self.sc.console_label(shown) if shown else "")
        self.all_btn.set_active(self.scope_one is None); self.one_btn.set_active(self.scope_one is not None)
        self.console_btn.set_active(bool(shown) and self.scope_one == shown)

    def _shown_console(self):
        """the console whose games and covers are shown, or None"""
        consoles = getattr(self, "consoles", None) or []
        return consoles[getattr(self, "console_i", 0) % len(consoles)] if consoles else None

    def _consoles_again(self):
        """the consoles with games, read again; the one shown and the one picked stay when they are still there"""
        shown, one = self._shown_console(), self.scope_one
        try: self.consoles = self.sc.consoles_with_games()
        except Exception: log.exception("the consoles"); self.consoles = []
        self.console_i = self.consoles.index(shown) if shown in self.consoles else 0
        self.scope_one = one if one in self.consoles else None
        self._console_buttons(); self._show_covers()

    def _scope(self):
        return [self.scope_one] if self.scope_one else list(self.consoles)

    def _videos(self, f):
        # WARNING: owner 2026-12-13: two rows, as Games: Location: and Source: on the first, Scrape: on the second.
        top, low = self._spread_row(f), self._spread_row(f, top_gap=ROW_GAP)
        top._groups.append(self._folder_group(top, "Videos"))
        r = self._group(top, "Source:"); top._groups.append(r)
        self.video_sources = {}
        for b, (key, text) in zip(self._add_buttons(r, [(text, lambda k=key: self._flip_source(k), "tab") for key, text in (("tmdb", "TMDB"), ("tvmaze", "TVMAZE"))]),
                                  (("tmdb", "TMDB"), ("tvmaze", "TVMAZE"))):
            self.video_sources[key] = [bool(C.get("scrapers.video." + key, True)), b]; b.set_active(self.video_sources[key][0])
        # WARNING: owner 2026-12-10: "it should list all those videos it finds in the scrapper automaticly. you can then ignore the ones you dont want to show up in your dvd list", and the videos are found on every drive: the list is looked for again each time Videos is opened, SCRAPE fetches the covers, HIDE hides the one picked, UNHIDE lists the hidden ones again.
        r = self._group(low, "Scrape:"); low._groups.append(r)
        made = self._add_buttons(r, (("SCRAPE ALL", lambda: self._scrape_list("Videos"), "go"), ("HIDE", self._hide, "button"), ("UNHIDE", self._unhide, "button")))
        self._row_btns()["Videos"] = (made[1], made[2])

    def _flip_source(self, key):
        on = not self.video_sources[key][0]
        # WARNING: one source stays on
        if not on and not any(v[0] for k, v in self.video_sources.items() if k != key): return
        self.video_sources[key][0] = on; self.video_sources[key][1].set_active(on); C.set("scrapers.video." + key, on)

    def _sources(self): return tuple(k for k, v in self.video_sources.items() if v[0])

    def _music(self, f):
        """The Music part: CD cover art for the albums the CD player on Channel 03 plays."""
        # WARNING: owner 2026-12-09: "a scrap for cd cover art for those albums".
        top, low = self._spread_row(f), self._spread_row(f, top_gap=ROW_GAP)
        top._groups.append(self._folder_group(top, "Music"))
        r = self._group(top, "Source:"); top._groups.append(r)
        self._add_buttons(r, (("MUSICBRAINZ", lambda: None, "tab"),))[0].set_active(True)
        # WARNING: owner 2026-12-10: "music will work the same way": the CDs (backed-up CDs and the CDs in the drives) found on every drive.
        r = self._group(low, "Scrape:"); low._groups.append(r)
        made = self._add_buttons(r, (("SCRAPE ALL", lambda: self._scrape_list("Music"), "go"), ("HIDE", self._hide, "button"), ("UNHIDE", self._unhide, "button")))
        self._row_btns()["Music"] = (made[1], made[2])

    def _captions(self, f):
        # WARNING: owner 2026-12-10: "captions should be pulling the same list as videos": the videos found on every drive (one list for both), SCRAPE fetches a caption file for each one with none; the name box's SCRAPE looks one up by the words typed. Captions has no folder of its own, so its two groups make one row.
        row = self._spread_row(f)
        r = self._group(row, "Source:"); row._groups.append(r)
        self._add_buttons(r, (("SUBDL", lambda: None, "tab"),))[0].set_active(True)
        r = self._group(row, "Scrape:"); row._groups.append(r)
        # WARNING: a video hidden in Videos is not in this list either
        self._add_buttons(r, (("SCRAPE ALL", self._scrape_captions, "go"),))

    def _row_btns(self):
        """the HIDE and UNHIDE buttons of Games, Videos and Music, by part"""
        return self.__dict__.setdefault("_hide_buttons", {})

    def _pick_changed(self):
        """the buttons follow the row picked in the list: REMOVE FOLDER for an added folder's own row, HIDE for a row not hidden (not an added folder: REMOVE FOLDER takes those), UNHIDE for a row hidden itself"""
        part = getattr(self, "part", "Games")
        try:
            row = self.viewer.picked_row() if hasattr(self, "viewer") else None
            roots = self.sc.part_folders(part) if part in self._row_btns() else []
            import media_folders
            what = None if row is None else row[1] if row[0] == "folder" else str(row[1][2] or "")
            main = next((r for r in roots if what and media_folders.inside(what, r)), "")
            is_main = row is not None and row[0] == "folder" and bool(main) and media_folders.inside(main, row[1])
            hidden = row is not None and (self.sc.folder_hidden(row[1]) if row[0] == "folder" else self.sc.item_hidden(row[1]))
            itself = row is not None and self.sc.hidden_itself(row[1])
        except Exception as _failed:
            logs.failed("scrapers_page.ScrapersPage._pick_changed", _failed); row, main, is_main, hidden, itself = None, "", False, False, False
        for p, (hide, unhide) in self._row_btns().items():
            try:
                hide.set_enabled(p == part and row is not None and not hidden and not is_main and not self.running)
                unhide.set_enabled(p == part and itself and not self.running)
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
        for p, rm in self.__dict__.get("_folder_rows", {}).items():
            try: rm.set_enabled(p == part and is_main and not self.running)
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass

    def _unhide(self):
        """UNHIDE: the row picked, hidden itself, is listed again, here and in the program's list"""
        row = self.viewer.picked_row()
        if row is None or self.running: return
        # WARNING: it logs what came back
        try: self.sc.unhide_row(row[1])
        except Exception: log.exception("[SCRAPERS] UNHIDE failed"); return
        self._show_covers(); self._pick_changed()

    # WARNING: ------------------------------------------------------------ running work
    def _post(self, fn): self.win.q.put(("call", (fn,)))

    def _say(self, text):
        self.status.configure(text=text)
        try:
            if text and not self.status.winfo_manager(): self.status.pack(fill="x", pady=(BAR_GAP_PX, 0), before=self.bar)
            elif not text and self.status.winfo_manager(): self.status.pack_forget()
        except tk.TclError as _failed: logs.failed("scrapers_page.ScrapersPage._say", _failed)

    def _run(self, work, done):
        """work(progress, stop) in a thread; done(result) back on the window"""
        if self.running: return
        self.running, self._stop = True, False
        self._pick_changed()
        loadbar.sweep(self.bar)
        self._look_while_running()
        def progress(n, total): self._post(lambda: loadbar.fill(self.bar, 100.0 * n / total if total else 0))
        def go():
            try: result = work(progress, lambda: self._stop)
            except Exception as e:
                log.exception("Scrapers"); result = e
            def back():
                self.running = False; loadbar.stop(self.bar)
                if isinstance(result, Exception): self._say(str(result) or result.__class__.__name__)
                else: done(result)
                self._pick_changed()
                due = getattr(self, "_look_due", None)
                if due is not None and due == self.part: self.viewer.after(1, lambda: self._look_on_open(due))
                self._show_covers()
            self._post(back)
        threading.Thread(target=go, name="scrapers", daemon=True).start()

    def _find(self, part):
        """the look on opening Videos, Captions (the same list) or Music: the DVD or CD FOLDER, else every drive, is looked through (and the discs in the drives)"""
        work = self.sc.find_cds if part == "Music" else self.sc.find_videos
        self._run(lambda p, s: work(p, s), lambda _found: self._show_covers())

    def _scrape_list(self, part):
        """SCRAPE for Videos or Music: every one in the list with no cover gets the one that surely is its own"""
        listed = self.sc.video_items if part == "Videos" else self.sc.cd_items
        sources = self._sources() if part == "Videos" else ()
        # WARNING: owner 2026-12-12 ("i cant actually adjust anything in the list bc it keeps jumping around to what its working on"): a running SCRAPE or look never picks or scrolls the list; the bar and its line say how far it is.
        def current(item): pass
        self._run(lambda p, s: self.sc.scrape_items(listed(), p, s, current, sources or ("tmdb", "tvmaze")),
                  lambda r: (self._done_not(r[0], r[1]), self._show_covers()))

    def _look_while_running(self):
        """the viewing window takes the new covers in every LOOK_AGAIN_MS while a scan runs"""
        if not self.running: return
        self._show_covers()
        try: self.page.after(LOOK_AGAIN_MS, self._look_while_running)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def _done_not(self, done, missed, extra=""):
        self._say(("%d DONE, %d NOT" % (done, missed)) + (" " + extra if extra else ""))

    def _scan_games(self, scope=None):
        scope = scope or self._scope()
        def done(r):
            self.unsure_games = r[2]; self._done_not(r[0], r[1])
        # WARNING: owner 2026-12-12 ("i cant actually adjust anything in the list bc it keeps jumping around to what its working on"): a running SCRAPE or look never picks or scrolls the list; the bar and its line say how far it is.
        def current(console, game): pass
        def done_all(r):
            done(r); self._show_covers()
        self._run(lambda p, s: self.sc.scan_games(scope, p, s, current), done_all)

    def _clear_games(self):
        self._run(lambda p, s: self.sc.clear_game_covers(), lambda n: self._say("CLEAR COVER ART: %s" % n))

    def _scrape_captions(self):
        """SCRAPE for Captions: every video of the list with no caption file gets the one that surely is its own"""
        items = list(self.viewer._games or [])
        # WARNING: owner 2026-12-12 ("i cant actually adjust anything in the list bc it keeps jumping around to what its working on"): a running SCRAPE or look never picks or scrolls the list; the bar and its line say how far it is.
        def current(item): pass
        self._run(lambda p, s: self.sc.scrape_captions_list(items, p, s, current), lambda r: (self._done_not(r[0], r[1], r[3]), self._show_covers()))

def _items_in_order(tree, items):
    """the items as the list shows them, every folder opened: a folder's folders first, then its items"""
    if not tree: return list(items or [])
    out = []
    for r in tree:
        if r[0] == "item": out.append(tuple(r[1]))
        else: out += _items_in_order(r[3], ())
    return out


def _folder_paths(tree):
    """every folder path of a scrapers.folder_tree"""
    out = []
    for r in tree or []:
        if r[0] == "folder": out.append(r[1]); out += _folder_paths(r[3])
    return out


class Viewer(tk.Frame):
    """the viewing window: the covers of the folders asked for as a grid of thumbnails (in the list's order, the rest newest first, at most THUMBS_MAX), and the one
    clicked large beside them. It shows pictures only: no names, no titles."""
    def __init__(self, master, win):
        super().__init__(master, highlightthickness=1, bd=0)
        self.win, self.folders, self._shown, self._thumbs, self._big, self._sel = win, [], None, {}, None, None
        self._group_pick, self._hidden, self._hidden_folders, self._roots, self.on_pick = None, set(), set(), [], None
        self._style(); T.on_change(self._style)
        import skin
        widths = C.get("scrapers.view_widths") or {}
        self.list_box = tk.Frame(self, width=int(widths.get("list", LIST_PX))); self.list_box.pack_propagate(False); win._bg(self.list_box, inner=True)
        self.list_box.area_name = "list"
        # WARNING: owner 2026-12-10: "did you add the border lines from my image to border he sliders ...", "and border in where you type in the name and its button", then "the top of the slicer border is the top and bottom of the border it already sits on. you moved the left slider under scrape button, should be beside it. then they should stretch to the top and bottom with border on each side": each slider runs the window's whole height between a line down each side, the list's beside the name box and the list; the name box with its SCRAPE sits in a frame of the border colour.
        # WARNING: the list's slider: the whole height, beside the name box and the list
        lbox = self._side_lined(self.list_box, self.list_box); lbox.master.pack(side="right", fill="y"); self.list_slider = lbox.master
        # WARNING: owner 2026-12-11 (a screenshot marking the box round the name and its SCRAPE, a line under it reaching both sides, and a new line left of the CHANGE buttons): the name row has no box of its own; one line of the border colour runs under it from the window's edge to the slider's, and the list below reaches both, a line down it left of the CHANGE buttons with the names going behind it.
        col = tk.Frame(self.list_box); col.pack(side="left", fill="both", expand=True); win._bg(col, inner=True)
        top = tk.Frame(col, bd=0); top._noflow = True; top.pack(fill="x", padx=(6, 0)); win._bg(top, inner=True)
        # WARNING: owner 2026-12-13 (a screenshot marking the gap above the line left of the CHANGE buttons: "extend the border", "and make scrape button smaller to fit"): SCRAPE sits in the CHANGE buttons' column at their size, and the line left of that column runs up through the name row to the top, on the same pixel as the list's line (the cell is one pixel narrower than the column so the line takes that pixel).
        cell = tk.Frame(top, width=self._change_column_px() - 1, height=T.SMALL_BUTTON_PX + 16, bd=0); cell.pack_propagate(False); cell.pack(side="right", fill="y"); win._bg(cell, inner=True)
        self.scrape_btn = T.Button(cell, "SCRAPE", lambda: self._scrape_named(), kind="go", small=True); self.scrape_btn.pack(expand=True)
        self.name_vline = tk.Frame(top, width=1, bd=0); self.name_vline.pack(side="right", fill="y")
        _vline_style = lambda: self.name_vline.configure(bg=T.PALETTE["border"]); _vline_style(); T.on_change(_vline_style)
        self.name_e = tk.Entry(top, width=10); T.style_text(self.name_e)
        # WARNING: owner 2026-12-13: "make the text box to the left of the scrape button lighter then the background not darker, so we can see it".
        _name_box_style = lambda: self.name_e.configure(bg=T.PALETTE["field_lit"]); _name_box_style(); T.on_change(_name_box_style)
        self.name_e.pack(side="left", fill="x", expand=True, padx=(0, 6), pady=8)
        self.name_e.bind("<Return>", lambda e: self._scrape_named())
        self.name_line = tk.Frame(col, height=1, bd=0); self.name_line.pack(fill="x")
        _line_style = lambda: self.name_line.configure(bg=T.PALETTE["border"]); _line_style(); T.on_change(_line_style)
        body = tk.Frame(col); body.pack(fill="both", expand=True); win._bg(body, inner=True)
        self.games_cv = tk.Canvas(body, highlightthickness=0, bd=0); win._bg(self.games_cv, inner=True)
        lsb = skin.scrollbar(lbox, self.games_cv.yview); self.games_cv.configure(yscrollcommand=lambda a, b: (lsb.set(a, b), self._scrolled()))
        lsb.pack(fill="y", expand=True); self.games_cv.pack(side="left", fill="both", expand=True); skin.scroll_area(self.games_cv)
        self.games_cv.bind("<Button-1>", self._click_game); self.games_cv.bind("<Configure>", lambda e: self.redraw_games())
        T.on_change(self.redraw_games)
        self._games, self._cover_of, self._missing_of, self._scrape_of, self._own_of, self._game_i = [], None, None, None, None, None
        # WARNING: owner 2026-12-10 (a screenshot marking the empty space beside the covers and right of the big picture): the grid is COVERS_COLUMNS covers wide to start with its slider right beside them, and the big picture takes all the room to the right edge.
        # WARNING: owner 2026-12-12: "make it not be able to be dragged. only the left side can be dragged": the covers area is always COVERS_COLUMNS covers wide (a width it was dragged to before is not used); only the list's line drags.
        holder = tk.Frame(self, width=COVERS_COLUMNS * (THUMB_PX + 8) + 8 + 30 + LINE_ROOM_PX + 4); holder.pack_propagate(False)
        # WARNING: owner 2026-12-12 (a screenshot with arrows at both sides of the big picture: "the right image has too much spare room on both sides and does not need to adjust after we remove the massive gap on both sides, the other side does adjust, see double arrow on slide bar"): the big picture's area is as wide as a cover of its height and stays that wide; the covers take the rest, so dragging the list's line widens or narrows the covers.
        holder.pack(side="left", fill="both", expand=True, padx=(6, 0)); win._bg(holder, inner=True); self.holder = holder
        self.cv = tk.Canvas(holder, highlightthickness=0, bd=0); win._bg(self.cv, inner=True)
        # WARNING: the covers' slider: the whole height
        gbox = self._side_lined(holder); gbox.master.pack(side="right", fill="y"); self.covers_slider = gbox.master
        sb = skin.scrollbar(gbox, self.cv.yview); self.cv.configure(yscrollcommand=sb.set)
        sb.pack(fill="y", expand=True); self.cv.pack(side="left", fill="both", expand=True, pady=8)
        skin.scroll_area(self.cv)
        # WARNING: owner 2026-12-13 ("make the line im pointing at, use the double arrow i can use to drag this left and right to resize the middle images and the file explorer spot. the right image does not change"): the big picture is packed before the covers, at the right, so it keeps its room and the covers give way when the list is dragged wider.
        frame = tk.Frame(self, width=BIG_PX + 8, height=BIG_PX + 8); frame.pack_propagate(False); frame.pack(side="right", fill="y", padx=BIG_GAP_PX, pady=BIG_GAP_PX, before=holder)
        win._bg(frame, inner=True); self.big_frame = frame
        self.bind("<Configure>", lambda e: self._fit_big(), add="+")
        frame.bind("<Configure>", lambda e: self._show_big())
        # WARNING: owner 2026-12-10: the big picture's place is also the black box (Not Found, or the buffer wheel while one item is scraped) and, when a scrape finds several, the one shown between the program's left and right arrows with SELECT below it.
        self.big_row = tk.Frame(frame); self.big_row.pack(expand=True); win._bg(self.big_row, inner=True)
        self.prev_btn = T.Button(self.big_row, "", lambda: self._step_choice(-1), arrow="left")
        self.big = tk.Label(self.big_row, bd=0); self.big.pack(side="left"); win._bg(self.big, inner=True)
        self.box = tk.Canvas(self.big_row, highlightthickness=0, bd=0, bg="#000000")
        self.next_btn = T.Button(self.big_row, "", lambda: self._step_choice(1), arrow="right")
        self.select_btn = T.Button(frame, "SELECT", self._select_choice, kind="go")
        self._mode, self._for_item, self._choices, self._choice_i, self._on_choice = "picture", None, [], 0, None
        self._wheel_job, self._wheel_frames, self._wheel_n = None, [], 0
        self._tree, self._kind, self._flags, self._open, self._rows, self._pick_later = None, "", {}, set(), [], None
        self.cv.bind("<Configure>", lambda e: self._lay_out())
        self.cv.bind("<Button-1>", self._click)

    def _style(self):
        self.configure(bg=T.PALETTE["panel2"], highlightbackground=T.PALETTE["border"], highlightcolor=T.PALETTE["border"])

    def _side_lined(self, parent, area=None):
        """a slider's place: the whole height of the window, a line of the theme's border colour down each side (its top and bottom are the window's own border); the line on its right can be dragged to make the area (area: the frame it sizes) wider or narrower; returns the frame the slider goes in"""
        outer = tk.Frame(parent, bd=0); self.win._bg(outer, inner=True)
        left = tk.Frame(outer, width=1)
        grip = tk.Frame(outer, width=GRIP_PX if area is not None else LINE_ROOM_PX); grip.pack_propagate(False); self.win._bg(grip, inner=True)
        right = tk.Frame(grip, width=1)
        left.pack(side="left", fill="y"); grip.pack(side="right", fill="y"); right.pack(side="left", fill="y")
        if area is not None:
            # WARNING: owner 2026-12-10: "then add dragging it open and closed more for each area": the line right of a slider is dragged to make its area wider or narrower; the widths are kept (scrapers.view_widths).
            # WARNING: owner 2026-12-13 ("i cant see the rest of the titles and i cant adjust the spot"): the grip is GRIP_PX wide, right of the slider, and shows the double arrow over all of it, the line and the room beside it.
            for w in (grip, right):
                w.bind("<ButtonPress-1>", lambda e, a=area: self._drag_start(a, e))
                w.bind("<B1-Motion>", lambda e, a=area: self._drag_to(a, e))
                w.bind("<ButtonRelease-1>", lambda e, a=area: self._drag_end(a))
                try:
                    import cursor
                    w.configure(cursor=cursor.resize())
                except Exception as _failed: logs.failed("scrapers_page.Viewer._side_lined", _failed)
        inner = tk.Frame(outer, bd=0); inner.pack(side="left", fill="y", padx=1); self.win._bg(inner, inner=True)
        def style():
            left.configure(bg=T.PALETTE["border"]); right.configure(bg=T.PALETTE["border"])
        style(); T.on_change(style)
        return inner

    def _drag_start(self, area, e):
        self._dragging = (area, e.x_root, area.winfo_width()); self._drag_width = None

    def _drag_to(self, area, e):
        d = getattr(self, "_dragging", None)
        if not d or d[0] is not area: return
        least, most = AREA_LIMITS[area.area_name]
        width = max(least, min(most, d[2] + e.x_root - d[1]))
        area.configure(width=width); self._drag_width = width

    def _drag_end(self, area):
        self._dragging = None
        width = getattr(self, "_drag_width", None)
        if width is None: return
        widths = dict(C.get("scrapers.view_widths") or {}); widths[area.area_name] = int(width); C.set("scrapers.view_widths", widths)
        self._drag_width = None
        self._big_for = None; self._show_big()

    # WARNING: ------------------------------------------------------------ the list on the left
    def layout_for(self, part):
        """Captions show only the list (a caption has no picture); the other parts the list, the covers and the big picture"""
        try:
            if part == "Captions":
                self.holder.pack_forget(); self.big_frame.pack_forget()
            else:
                if not self.big_frame.winfo_manager(): self.big_frame.pack(side="right", fill="y", padx=BIG_GAP_PX, pady=BIG_GAP_PX)
                if not self.holder.winfo_manager(): self.holder.pack(side="left", fill="both", expand=True, padx=(6, 0))
            self._fit_big(part)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def set_games(self, games, flags=None, scrape_of=None, own_of=None, tree=None, kind="", hidden=None, hidden_folders=None, roots=None):
        """the list of games, videos or CDs on the left (None hides it): items (kind, name, target), with flags {item: its cover path, or for Captions True when it has its caption file}; every item with no cover has a red CHANGE button, one with a cover a green CHANGE; tree (scrapers.folder_tree) puts each item in its folder on disk the way the Organizer's file explorer does, every folder closed until it is clicked; the one picked shows its cover large and its name in the box above, where it can be changed and looked up with SCRAPE"""
        if games is None:
            self.list_box.pack_forget(); self._games, self._rows = [], []; return
        if not self.list_box.winfo_manager(): self.list_box.pack(side="left", fill="y", padx=0, before=self.holder if self.holder.winfo_manager() else None)
        games = [tuple(g) for g in games]
        picked = self.picked()
        if games != self._games or kind != self._kind:
            if kind != self._kind: self._open = set()
            self._game_i = games.index(picked) if picked in games else None
            if self._game_i is None and self._mode not in ("busy", "choose"):
                self.name_e.delete(0, "end"); self._big_for = None
        self._games, self._flags, self._scrape_of, self._own_of, self._tree, self._kind = games, dict(flags or {}), scrape_of, own_of, tree, kind
        self._hidden, self._hidden_folders, self._roots = set(hidden or ()), set(hidden_folders or ()), list(roots or ())
        if self._group_pick is not None and self._group_pick not in _folder_paths(tree): self._group_pick = None
        self._fit_big()
        self._build_rows(); self.redraw_games()
        later, self._pick_later = self._pick_later, None
        if later is not None: self.pick(later)
        elif self._game_i is not None and self._mode == "notfound" and self._flags.get(self._games[self._game_i]) and self._kind != "Captions":
            # WARNING: its cover came: it shows instead of Not Found
            self._show_item_picture(self._games[self._game_i])

    def _build_rows(self):
        """the rows drawn: ("item", item index, depth) and ("group", folder path, depth, name, count) for a folder, what is in it under it while it is open; self._folders_of: {item index: the folders it is in, outermost first}"""
        rows, self._folders_of = [], {}
        if not self._tree:
            self._rows = [("item", i, 0) for i in range(len(self._games))]; return
        index = {g: i for i, g in enumerate(self._games)}
        def walk(nodes, depth, above, shown):
            for r in nodes:
                if r[0] == "item":
                    i = index.get(tuple(r[1]))
                    if i is None: continue
                    self._folders_of[i] = above
                    if shown: rows.append(("item", i, depth))
                    continue
                _f, path, name, kids, count = r
                if shown: rows.append(("group", path, depth, name, count))
                walk(kids, depth + 1, above + [path], shown and path in self._open)
        walk(self._tree, 0, [], True)
        self._rows = rows

    def _scrolled(self):
        """the list draws only the rows in sight: drawn again when it is scrolled to other rows"""
        try: first = int(self.games_cv.canvasy(0) // GAME_ROW_PX)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            return
        if first != getattr(self, "_drawn_from", None) and not getattr(self, "_redraw_due", False):
            self._redraw_due = True
            self.games_cv.after_idle(self._redraw_now)

    def _redraw_now(self):
        self._redraw_due = False; self.redraw_games()

    def _change_column_px(self):
        """The width of the CHANGE buttons' column right of the list's line: a CHANGE button with CHANGE_GAP_PX either side."""
        import tkinter.font as tkfont
        return CHANGE_GAP_PX + tkfont.Font(font=T.f(T.SMALL_BUTTON_FONT)).measure("CHANGE") + T.SMALL_BUTTON_PAD_PX + CHANGE_GAP_PX

    def redraw_games(self):
        cv = self.games_cv
        try: w = max(60, cv.winfo_width()); h = max(GAME_ROW_PX, cv.winfo_height())
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            return
        cv.delete("all")
        # WARNING: owner 2026-12-10: "change not found red button in the scraper to a red change button instead, so they know to click it", then "make all unscanned names that show up start with the red change button": every item with no cover has a red CHANGE, every one with a cover a green CHANGE; they open the shared file explorer to pick a saved picture that is copied in as the cover.
        import skin, tkinter.font as tkfont
        font = T.f(10); row = GAME_ROW_PX; fnt = tkfont.Font(font=font); self._buttons_at = []
        cv.configure(scrollregion=(0, 0, w, max(1, len(self._rows)) * row))
        buttons = self._kind != "Captions"
        bw = fnt.measure("CHANGE") + T.SMALL_BUTTON_PAD_PX; bh = GAME_BUTTON_PX
        # WARNING: the line left of the CHANGE buttons
        edge = w - self._change_column_px()
        def cover(y, fill):
            """the CHANGE column of one row, painted over the name so it goes behind the line"""
            if buttons: cv.create_rectangle(edge + 1, y, w, y + row, fill=fill, outline="")
        first = max(0, int(cv.canvasy(0) // row) - 1); last = min(len(self._rows), first + h // row + 3)
        self._drawn_from = first + 1 if first else 0
        for r_i in range(first, last):
            r = self._rows[r_i]; y = r_i * row
            if r[0] == "group":
                _g, key, depth, name, count = r
                g_picked, g_hidden = key == self._group_pick, key in self._hidden_folders
                ink = T.PALETTE["muted"] if g_hidden else T.PALETTE["text"]
                if g_picked: cv.create_rectangle(0, y, w, y + row, fill=T.PALETTE["button_hi"], outline="")
                x = NAME_LEFT_PX + depth * INDENT_PX
                arrow = cv.create_text(x, y + row // 2, text="\u25be" if key in self._open else "\u25b8", fill=ink, font=font, anchor="w")
                x = cv.bbox(arrow)[2] + 4
                x = self._row_icon(cv, "folder", x, y, row)
                cv.create_text(x, y + row // 2, text=name, fill=ink, font=font, anchor="w")
                cover(y, T.PALETTE["button_hi"] if g_picked else T.PALETTE["panel2"])
                # WARNING: owner 2026-12-12: "make the test and change buttons centered in that row"
                cv.create_text((edge + w) // 2, y + row // 2, text=HIDDEN_TEXT if g_hidden else "%d items" % count, fill=ink, font=T.f(9), anchor="center")
                continue
            _t, i, depth = r; item = self._games[i]
            picked = i == self._game_i
            if picked: cv.create_rectangle(0, y, w, y + row, fill=T.PALETTE["button_hi"], outline="")
            gone = tuple(item) in self._hidden
            x = self._row_icon(cv, self._item_icon_kind(item), NAME_LEFT_PX + depth * INDENT_PX, y, row)
            cv.create_text(x, y + row // 2, text=item[1], fill=T.PALETTE["muted"] if gone else T.PALETTE["text"], font=font, anchor="w")
            if buttons and gone:
                # WARNING: owner 2026-12-12: "it will become greyed out with a hidden tag instead of change button".
                cover(y, T.PALETTE["button_hi"] if picked else T.PALETTE["panel2"])
                cv.create_text((edge + w) // 2, y + row // 2, text=HIDDEN_TEXT, fill=T.PALETTE["muted"], font=T.f(9), anchor="center")
            elif buttons:
                cover(y, T.PALETTE["button_hi"] if picked else T.PALETTE["panel2"])
                # WARNING: centred between the line and the edge
                right = (edge + w + bw) // 2
                has = bool(self._flags.get(item))
                try:
                    img = skin.button_image(("go" if has else "danger",), bw, bh); cv.create_image(right - bw, y + (row - bh) // 2, image=img, anchor="nw")
                except Exception as _failed:
                    logs.failed("scrapers_page.Viewer.redraw_games", _failed)
                    cv.create_rectangle(right - bw, y + 2, right, y + row - 2, fill=T.PALETTE["go"] if has else NOT_FOUND_RED, outline="")
                cv.create_text(right - bw // 2, y + row // 2, text="CHANGE", fill="#ffffff", font=font)
                self._buttons_at.append((right - bw, y, right, y + row, i))
        if buttons:
            cv.create_line(edge, 0, edge, max(h, len(self._rows) * row) + row, fill=T.PALETTE["border"])

    # WARNING: owner 2026-12-12 ("your not using folder icons i just gave you to make sure we are using anywhere ti shows a folder, video file, music file, video/music backup or disc in drive and .txt (and all other files for now with .txt icon)"): a folder row has the blue folder; a game the disc (owner 2026-12-12, "just for visuals and fun"); a video the clapper, a DVD backup (a folder or a disc image) the disc; a CD (a backup or a disc in a drive) the disc.
    def _row_icon(self, cv, kind, x, y, row):
        """Draws one list row's picture (ui/assets/<kind>.png at ROW_ICON_PX) at x, centred on the row; returns where the name starts."""
        img = skin.icon(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", kind + ".png"), ROW_ICON_PX)
        if img is None: return x
        cv.create_image(x, y + row // 2, image=img, anchor="w")
        return x + ROW_ICON_PX + 6

    def _item_icon_kind(self, item):
        """Which picture an item of this list has (kept per item: a folder is looked at once)."""
        held = self.__dict__.setdefault("_icon_kinds", {})
        if item in held: return held[item]
        # WARNING: owner 2026-12-12: "just for visuals and fun ... game files should also use the disc ui we just added for DVDs"
        if self._kind in ("Games", "Music"): kind = "disc"
        else:
            target = str(item[2] or "")
            try: backup = target.lower().endswith(DISC_IMAGE_EXTS) or os.path.isdir(target)
            except (OSError, ValueError) as _failed: logs.failed("scrapers_page.Viewer._item_icon_kind", _failed); backup = False
            kind = "disc" if backup else "video"
        if len(held) > 20000: held.clear()
        held[item] = kind
        return kind

    def _click_game(self, e):
        x, y = self.games_cv.canvasx(e.x), self.games_cv.canvasy(e.y)
        for x0, y0, x1, y1, i in getattr(self, "_buttons_at", []):
            if x0 <= x <= x1 and y0 <= y <= y1:
                self._select(i); self._choose_picture(i); return
        r_i = int(y // GAME_ROW_PX)
        if not 0 <= r_i < len(self._rows): return
        r = self._rows[r_i]
        if r[0] == "group":
            # WARNING: owner 2026-12-12 ("to remove a folder, click on the main added folder and the remove folder will ungrey"): a folder row is picked by its click (and opens or closes as before).
            self._group_pick, self._game_i = r[1], None
            (self._open.discard if r[1] in self._open else self._open.add)(r[1]); self._build_rows(); self.redraw_games()
            if self.on_pick: self.on_pick()
        else: self._select(r[1])

    def picked_row(self):
        """("folder", path) for a folder row picked, ("item", item) for an item picked, or None"""
        if self._group_pick is not None: return ("folder", self._group_pick)
        item = self.picked()
        return ("item", item) if item is not None else None

    def forget_pick(self):
        self._group_pick, self._game_i = None, None; self.redraw_games()

    def _choose_picture(self, i):
        """CHANGE: a saved picture picked in the file explorer is copied in as the item's cover"""
        import sheet
        item = self._games[i]
        def got(p):
            if p and self._own_of: self._own_of(item, p)
        sheet.choose_files(self.win, "Which picture?", got, patterns=PICTURE_TYPES)

    def _row_of(self, i):
        """the row an item is drawn on, its series and season opened first when they are closed"""
        for r_i, r in enumerate(self._rows):
            if r[0] == "item" and r[1] == i: return r_i
        if self._tree and getattr(self, "_folders_of", {}).get(i):
            self._open.update(self._folders_of[i]); self._build_rows()
            return next((k for k, x in enumerate(self._rows) if x[0] == "item" and x[1] == i), 0)
        return 0

    def _select(self, i):
        self._game_i, self._group_pick = i, None; item = self._games[i]
        self.name_e.delete(0, "end"); self.name_e.insert(0, item[1])
        self._show_item_picture(item)
        r_i = self._row_of(i); n = max(1, len(self._rows))
        top, bottom = self.games_cv.yview()
        if not (top <= r_i / n <= bottom - 1 / n): self.games_cv.yview_moveto(max(0.0, (r_i - 2) / n))
        self.redraw_games()
        if self.on_pick: self.on_pick()

    def _show_item_picture(self, item):
        """the item's own cover large, or the black box saying Not Found when it has none"""
        # WARNING: owner 2026-12-10: "if i click on the name and it dont have an image, it should show no image in the right single image , blank box that says \"Not Found\" so that when you change the name and rescrape just that one image, if its found it shows up there".
        self._stop_wheel(); self._choices, self._on_choice = [], None
        cover = self._flags.get(tuple(item)) if self._kind != "Captions" else None
        self._for_item = tuple(item)
        if cover: self._mode, self._sel = "picture", cover
        else: self._mode, self._sel = "notfound", None
        self._lay_out(); self._show_big()

    def pick(self, item):
        for i, g in enumerate(self._games):
            if tuple(g) == tuple(item): self._select(i); return

    def pick_after_refresh(self, item):
        """the item is picked again once the list it is in has been worked out again"""
        self._pick_later = tuple(item)

    def pick_named(self, kind, name):
        for i, g in enumerate(self._games):
            if g[0] == kind and g[1] == name: self._select(i); return

    def picked(self):
        """the item picked in the list, or None"""
        return self._games[self._game_i] if self._game_i is not None and self._game_i < len(self._games) else None

    def _scrape_named(self):
        item = self.picked()
        if item is None or not self._scrape_of: return
        self._scrape_of(item, self.name_e.get())

    # WARNING: ------------------------------------------------------------ the big picture: a cover, Not Found, the buffer wheel, or the ones found to pick from
    def busy(self, item):
        """the black box with the program's buffer wheel turning while one item is scraped"""
        # WARNING: owner 2026-12-10: "while it scraps that single image. use our buffer circle from the retro tv emulator on the black image before it shows not found".
        self._for_item, self._mode, self._choices, self._on_choice = tuple(item), "busy", [], None
        self._show_big()

    def not_found(self, item):
        if self._for_item == tuple(item): self._stop_wheel(); self._mode = "notfound"; self._show_big()

    def choose(self, item, choices, on_choice):
        """several found for one item: the first shown large between the left and right arrows, SELECT under it gives it to the item"""
        # WARNING: owner 2026-12-10: "if more then one show up there, it adds our left and right arrows from above to each side of the image and a select button below the image so you can pick one".
        self._stop_wheel()
        self._for_item, self._mode, self._choice_i, self._on_choice = tuple(item), "choose", 0, on_choice
        from PIL import Image
        self._choices = []
        for match, data in choices:
            try: self._choices.append((match, data, Image.open(io.BytesIO(data)).convert("RGBA")))
            except Exception as e: log.info("a picture found could not be read: %s", e)
        if not self._choices: self._mode = "notfound"
        self._big_for = None; self._show_big()

    def _step_choice(self, d):
        if self._choices: self._choice_i = (self._choice_i + d) % len(self._choices); self._big_for = None; self._show_big()

    def _select_choice(self):
        if self._mode != "choose" or not self._choices or not self._on_choice: return
        match, data, _im = self._choices[self._choice_i]
        on, self._on_choice = self._on_choice, None
        self._mode = "busy"; self._show_big(); on(match, data)

    def _fit_big(self, part=None):
        """The big picture's area: as wide as a cover of its height (BIG_SHAPES: game and video covers stand, a CD is square), never wider than BIG_SHARE of the viewer."""
        try:
            part = part or self._kind
            h = max(60, self.winfo_height() - 2 * BIG_GAP_PX)
            w = int(h * BIG_SHAPES.get(part, BIG_SHAPES["*"])) + 8
            w = max(120, min(w, int(self.winfo_width() * BIG_SHARE)))
            if int(self.big_frame.cget("width")) != w: self.big_frame.configure(width=w)
        except (tk.TclError, ValueError) as _failed:
            logs.failed("scrapers_page.Viewer._fit_big", _failed)

    def _room(self):
        return (max(60, self.big_frame.winfo_width() - 8), max(60, self.big_frame.winfo_height() - 8))

    def _box_size(self):
        """the black box (Not Found, the buffer wheel): the big picture's whole area, the same small gap all round"""
        # WARNING: owner 2026-12-12: "close the gap on the not found far right image. so it fits the area but with less gap on the left and the right"
        return self._room()

    def _show_big(self):
        from PIL import Image, ImageTk
        for wdg in (self.prev_btn, self.next_btn, self.box, self.select_btn): wdg.pack_forget()
        self.big.pack_forget()
        try:
            if self._mode in ("busy", "notfound"):
                bw, bh = self._box_size()
                self.box.configure(width=bw, height=bh); self.box.delete("all"); self.box.pack(side="left")
                if self._mode == "notfound":
                    self._stop_wheel()
                    self.box.create_text(bw // 2, bh // 2, text=NOT_FOUND_TEXT, fill="#ffffff", font=T.f(14, "bold"))
                else: self._turn_wheel()
                return
            if self._mode == "choose" and self._choices:
                room = self._room(); arrows = 2 * 70
                key = ("choose", self._choice_i, room)
                if getattr(self, "_big_for", None) != key or self._big is None:
                    im = self._choices[self._choice_i][2].copy(); im.thumbnail((max(40, room[0] - arrows), max(40, room[1] - 60)), Image.LANCZOS)
                    self._big = ImageTk.PhotoImage(im); self._big_for = key
                self.prev_btn.pack(side="left", padx=(0, 8)); self.big.configure(image=self._big); self.big.pack(side="left")
                self.next_btn.pack(side="left", padx=(8, 0)); self.select_btn.pack(pady=(8, 0))
                self.prev_btn.set_enabled(len(self._choices) > 1); self.next_btn.set_enabled(len(self._choices) > 1)
                return
            self.big.pack(side="left")
            if not self._sel:
                self.big.configure(image=""); self._big = None; return
            room = self._room()
            if getattr(self, "_big_for", None) == (self._sel, room) and self._big is not None:
                self.big.configure(image=self._big); return
            self._big_for = (self._sel, room)
            im = Image.open(self._sel); im.thumbnail(room, Image.LANCZOS)
            self._big = ImageTk.PhotoImage(im); self.big.configure(image=self._big)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            return
        except Exception as _failed:
            logs.failed("scrapers_page.Viewer._show_big", _failed)
            self.big.configure(image=""); self._big = None

    def _turn_wheel(self):
        """the program's buffer wheel on the black box: its light goes round one bar at a time in the theme's highlight colour"""
        import skin
        bw, bh = self._box_size()
        if not self._wheel_frames:
            self._wheel_frames = skin.buffer_wheel_frames(min(WHEEL_PX, max(16, bh // 3)), T.PALETTE["border"])
        self.box.delete("wheel")
        if self._wheel_frames:
            self.box.create_image(bw // 2, bh // 2, image=self._wheel_frames[self._wheel_n % len(self._wheel_frames)], tags="wheel")
            self._wheel_n += 1
        if self._wheel_job is None:
            def again():
                self._wheel_job = None
                if self._mode == "busy":
                    try: self._turn_wheel()
                    except tk.TclError:
                        # WARNING: the normal end: the window or the part of it is already closed.
                        pass
            self._wheel_job = self.after(skin.BUFFER_WHEEL_STEP_MS, again)

    def _stop_wheel(self):
        if self._wheel_job is not None:
            try: self.after_cancel(self._wheel_job)
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
            self._wheel_job = None

    # WARNING: ------------------------------------------------------------ the covers in the middle
    @staticmethod
    def pictures(folders, order=()):
        """the cover pictures in the folders, in the order of order (the covers of the list's items, as the list has them), then the rest newest first; a cover that is a pointer to the one shared picture is that picture, shown once however many covers share it"""
        # WARNING: owner 2026-12-12
        import cover_art
        out, seen = [], set()
        for d in folders:
            try:
                with os.scandir(d) as it:
                    for e in it:
                        if not e.is_file(): continue
                        low = e.name.lower()
                        if low.endswith((".png", ".jpg", ".jpeg")): pic = e.path
                        elif low.endswith(cover_art.POINTER_EXT): pic = cover_art.picture_file(os.path.splitext(e.path)[0] + cover_art.COVER_EXT)
                        else: continue
                        if not pic or os.path.normcase(pic) in seen: continue
                        seen.add(os.path.normcase(pic))
                        out.append((e.stat().st_mtime, pic))
            except OSError: continue
        # WARNING: owner 2026-12-12: "make the list of images next to the game list in the same order as the files in the list".
        place = {}
        for k, pic in enumerate(order or ()):
            place.setdefault(os.path.normcase(str(pic)), k)
        out.sort(key=lambda tp: (place.get(os.path.normcase(tp[1]), len(place)), -tp[0]))
        return [(p, t) for t, p in out[:THUMBS_MAX]]

    @staticmethod
    def make_thumbs(pictures, held=()):
        """the thumbnails (Pillow pictures) of the covers not held yet, made on the list thread; the window only turns them into its own pictures"""
        from PIL import Image
        out = {}
        for p, t in pictures:
            if (p, t) in held: continue
            try:
                im = Image.open(p); im.thumbnail((THUMB_PX, THUMB_PX), Image.LANCZOS); out[(p, t)] = im.convert("RGBA")
            except Exception as e: log.info("the cover %s could not be read: %s", p, e)
        return out

    def show_pictures(self, folders, pictures, thumbs):
        from PIL import ImageTk
        self.folders = list(folders)
        if len(self._thumbs) > THUMBS_MAX * 2: self._thumbs.clear()
        for k, im in thumbs.items(): self._thumbs[k] = ImageTk.PhotoImage(im)
        key = tuple(pictures)
        if key == self._shown: return
        self._shown = key; self.paths = [p for p, _t in pictures]; self._stamps = dict(pictures)
        if self._mode == "picture" and self._sel not in self.paths and not (self._sel and os.path.isfile(self._sel)): self._sel = self.paths[0] if self.paths else None
        self._lay_out(); self._show_big()

    def _thumb(self, path):
        return self._thumbs.get((path, getattr(self, "_stamps", {}).get(path)))

    def _lay_out(self):
        self.cv.delete("all"); self._spots = []
        w = max(1, self.cv.winfo_width()); cell = THUMB_PX + 8; n = 0
        shown = [img for img in (self._thumb(p) for p in getattr(self, "paths", [])) if img is not None]
        widest = max((img.width() for img in shown), default=THUMB_PX)
        # WARNING: owner 2026-12-13 (the picture: "i shifted the images left enough to add another column of image"): the last column only needs room for the widest cover, not its whole square, so a standing box art grid holds one more column.
        # WARNING: the widest cover of the last column still 8 px from the edge
        cols = max(1, 1 + (w - 16 - widest) // cell)
        # WARNING: owner 2026-12-13 ("you need better spacing for the middle image in the scraper area. they are pushed to the left with a bigger gap to the right"): the columns stand centred, the room left over shared equally at the left and the right.
        left = max(8, (w - ((cols - 1) * cell + widest)) // 2)
        for p in getattr(self, "paths", []):
            img = self._thumb(p)
            if img is None: continue
            iw, ih = img.width(), img.height()
            cx, cy = left + (n % cols) * cell, 8 + (n // cols) * cell
            # WARNING: each cover centred in its column and its row
            x, y = cx + (widest - iw) // 2, cy + (THUMB_PX - ih) // 2
            self.cv.create_image(x, y, image=img, anchor="nw")
            if p == self._sel:
                self.cv.create_rectangle(x - 3, y - 3, x + iw + 2, y + ih + 2, outline=T.PALETTE["border"], width=2)
            self._spots.append((x, y, x + iw, y + ih, p)); n += 1
        self.cv.configure(scrollregion=(0, 0, w, 8 + ((n + cols - 1) // cols) * cell))

    def _click(self, e):
        cx, cy = self.cv.canvasx(e.x), self.cv.canvasy(e.y)
        for x0, y0, x1, y1, p in getattr(self, "_spots", []):
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                self._stop_wheel(); self._mode, self._sel = "picture", p; self._lay_out(); self._show_big(); return
