"""
scrapers_page.py: the Scrapers tab of the Media Organizer (owner 2026-12-09: the scrapers move out of the Retro TV Emulator's menus into the Organizer; the words follow the emulator's own Scan For Cover Art and Search By Hand pages).

    [ Games ] [ Videos ] [ Music ] [ Captions ]
    Games:    FOLDER: … ADD FOLDER;  SOURCE: LIBRETRO THUMBNAILS / SCREENSCRAPER (later)   CONSOLES: ALL CONSOLES  ONE CONSOLE  ◄ console ►
              SCRAPE  HIDE  UNHIDE                                                    CLEAR COVER ART
    Videos:   FOLDER: … DVD FOLDER;  SOURCE: TMDB / TVMAZE      SCRAPE  HIDE  UNHIDE   (the DVD FOLDER, else every drive)
    Music:    FOLDER: … CD FOLDER;   SOURCE: MUSICBRAINZ        SCRAPE  HIDE  UNHIDE   (the CD FOLDER, else backed-up CDs on every drive and the CDs in the drives)
    Captions: SOURCE: SUBDL              SCRAPE                       (the Videos list; every caption file is checked against its video)
    under them: "%d DONE, %d NOT" and the load bar; then the list (name box and SCRAPE above it, a CHANGE on each item), the covers of
    the console or part picked, and the big picture (a cover, Not Found, the buffer wheel, or the ones found to pick from with SELECT)

The work runs in a thread; what it finds comes back to the window through win.q ("call", (fn,)).
"""
import os, io, logging, threading, tkinter as tk
from tkinter import ttk
import config as C
import logs                                   # (logs.failed: a failure carried past is written down once)
import theme as T, sheet, loadbar, skin

log = logging.getLogger("assistant." + __name__.split(".")[-1])          # (under "assistant", so its lines reach logs/assistant.log and the program's media_organizer.log; logs.get names them the same way)

# WARNING: owner 2026-12-10: "space out the scraper buttons some and add a viewing window to see the images": the gaps between the buttons and between the rows, and the viewing window's thumbnails (their height), how many it shows at most, the big picture's longest side, the Games list's width and how often it looks again while a scan runs.
BUTTON_GAP = 12
ROW_GAP = 8
THUMB_PX = 120
THUMBS_MAX = 600
BIG_PX = 420
BIG_GAP_PX = 10                    # (the gap round the big picture's area)
BIG_SHAPES = {"Music": 1.0, "*": 0.72}          # (owner 2026-12-12: the big picture's area is a cover of its height wide: a CD is square, game boxes and video posters stand)
BIG_SHARE = 0.45                   # (the widest the big picture's area may be, as a share of the viewer)
GRIP_PX = 6
AREA_LIMITS = {"list": (180, 760)}                  # (the narrowest and widest the list can be dragged)
LIST_PX = 380                      # (owner 2026-12-12: "default start the file explorer part area pulled further to the right so it has more room", then "bring the right image area back over some so each one has similar space"; was 300; a width dragged to is kept and wins)
COVERS_COLUMNS = 3                 # (owner 2026-12-12, the same: the covers area starts this many covers wide, was GRID_COLUMNS (4), so the list, the covers and the big picture start with similar room)
CHANGE_GAP_PX = 12                 # (owner 2026-12-12: "give the change button area a little more space": the room either side of a CHANGE button, was 6)
GAME_ROW_PX = 28
GAME_BUTTON_PX = 24
NOT_FOUND_RED = "#ff4d5e"
PICTURE_TYPES = ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp")
LOOK_AGAIN_MS = 3000
# WARNING: owner 2026-12-10: "if i click on the name and it dont have an image, it should show no image in the right single image , blank box that says \"Not Found\"" and "while it scraps that single image. use our buffer circle from the retro tv emulator on the black image before it shows not found": the box's words, how tall the wheel is, and the box's width to its height (a cover's shape).
NOT_FOUND_TEXT = "Not Found"
WHEEL_PX = 120
INDENT_PX = 18
ROW_ICON_PX = 16                   # (owner 2026-12-12: the list rows' pictures, folder.png, video.png, music.png, disc.png and file.png)
DISC_IMAGE_EXTS = (".iso", ".img", ".bin", ".cue", ".nrg", ".mdf", ".mds")          # (a disc image is drawn with the disc)
NAME_LEFT_PX = 12                  # (owner 2026-12-11: the list runs to the window's edge, so its names start this far in)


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
        body = tk.Frame(page); body.pack(fill="x"); win._bg(body)
        for name, build in (("Games", self._games), ("Videos", self._videos), ("Music", self._music), ("Captions", self._captions)):
            b = T.Button(tabs, name, lambda n=name: self.show(n), kind="tab"); b.pack(side="left", padx=(0 if name == "Games" else BUTTON_GAP // 2, 0 if name == "Captions" else BUTTON_GAP // 2)); self.part_btns[name] = b
            f = tk.Frame(body); win._bg(f); build(f); self.parts[name] = f
        self.status = T.Label(page, "", kind="small", anchor="w", justify="left")
        self.status.pack(fill="x", pady=(8, 0))
        self.bar = ttk.Progressbar(page, style="Load.Horizontal.TProgressbar", mode="determinate", maximum=100)
        self.bar.pack(fill="x", pady=(6, 4))
        self.viewer = Viewer(page, win)                               # the covers of the part (and console) picked
        self.viewer.pack(fill="both", expand=True, pady=(8, 0))
        self.show("Games")

    # ------------------------------------------------------------ the three parts
    def show(self, name):
        self.part = name
        for n, f in self.parts.items():
            f.pack_forget(); self.part_btns[n].set_active(n == name)
        self.parts[name].pack(fill="x")
        self._show_covers()
        self._grey_unhide()
        # WARNING: owner 2026-12-12 ("make on open scan"): opening a part looks again: Games sorts the folder in its box, Videos and Captions look for the videos, Music for the CDs (the DVD or CD FOLDER, else every drive); the Games list also holds the program's own ROMs.
        self._look_on_open(name)

    def _look_on_open(self, name):
        """the look of a part opened; while other work runs it waits for that work, then runs if the part is still the one shown"""
        if self.running: self._look_due = name; return
        self._look_due = None
        if name == "Games": self._scan_game_folder()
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
        if not hasattr(self, "viewer") or not hasattr(self, "game_folder_e"): return
        if self._refreshing: self._refresh_again = True; return
        self._refreshing, self._refresh_again = True, False
        part, shown, folders = self.part, self._shown_console(), self.cover_folders()
        held = set(self.viewer._thumbs)
        self.viewer.layout_for(part)
        def work():
            items = flags = tree = None; pics, thumbs = [], {}
            try:
                items = self._items_of(part, shown)
                if items is not None:
                    flags = self.sc.caption_flags(items) if part == "Captions" else self.sc.covers_of(items)
                    tree = self.sc.folder_tree(items)
                pics = Viewer.pictures(folders); thumbs = Viewer.make_thumbs(pics, held)
            except Exception: log.exception("the %s list", part)
            def back():
                self._refreshing = False
                if part == self.part:
                    try:
                        self.viewer.set_games(items, flags, self._scrape_one, self._own_picture, tree=tree, kind=part)
                        self.viewer.show_pictures(folders, pics, thumbs)
                    except tk.TclError: return
                if self._refresh_again or part != self.part: self._show_covers()
            self._post(back)
        threading.Thread(target=work, name="scrapers list", daemon=True).start()

    def _items_of(self, part, shown):
        """the list of a part: Games the games of the console shown, Videos and Music what the look on opening found, Captions the Videos list"""
        if part == "Games": return [tuple(g) for g in self.sc.games([shown])] if shown else []
        if part == "Videos": return self.sc.video_items()
        if part == "Music": return self.sc.cd_items()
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
        """HIDE: the item picked leaves this list and the program's own list"""
        # WARNING: owner 2026-12-10: "the hide is to hide it from this list and the retro tv emulator list".
        item = self.viewer.picked()
        if item is None: return
        try: self.sc.ignore_item(item)
        except Exception: log.exception("hiding %s", item[1]); return
        if item[0] not in ("DVD", "CD", "CAPTIONS"): self._consoles_again()
        else: self._show_covers()
        self._grey_unhide()

    def _centred_buttons(self, parent, buttons, right=()):
        """a row of buttons centred under the rows above, and the buttons of right at the row's right end"""
        row = tk.Frame(parent); row.pack(fill="x", pady=(ROW_GAP + 4, 0)); self.win._bg(row)
        mid = tk.Frame(row); mid._noflow = True; mid.pack(anchor="center"); self.win._bg(mid)
        made = [T.Button(mid, text, fn, kind=kind) for text, fn, kind in buttons]
        for i, b in enumerate(made): b.pack(side="left", padx=(0 if i == 0 else BUTTON_GAP // 2, 0 if i == len(made) - 1 else BUTTON_GAP // 2))
        for text, fn, kind in right:
            b = T.Button(row, text, fn, kind=kind); b.place(relx=1.0, rely=0.5, anchor="e"); made.append(b)
        return made

    def _row(self, parent, label):
        r = tk.Frame(parent); r.pack(fill="x", pady=ROW_GAP // 2 + 1); self.win._bg(r)
        T.Label(r, label, kind="small", width=12, anchor="w").pack(side="left")
        return r

    def _games(self, f):
        # WARNING: owner 2026-12-10: "add folder should be first option"; ADD FOLDER picks the folder and sorts its ROMs to their consoles the way Scan For Roms does, SCRAPE fetches the covers.
        r = self._row(f, "FOLDER:")
        self.game_folder_e = tk.Entry(r, width=10); T.style_text(self.game_folder_e)
        T.Button(r, "ADD FOLDER", self._add_game_folder).pack(side="right")
        self.game_folder_e.pack(side="left", fill="x", expand=True, padx=(0, BUTTON_GAP))
        try: self.game_folder_e.insert(0, self.sc.last_folder())
        except Exception: log.exception("the last ROM folder")
        # WARNING: owner 2026-12-10: "put the first two options, console and source side by side, console to the right. then center the 4 buttons below it (this include the new scrape button) centered".
        # WARNING: owner 2026-12-10: "i want each option source and console to be centered on its half of the screen": two equal columns, each part centred in its own.
        pair = tk.Frame(f); pair.pack(fill="x", pady=ROW_GAP // 2 + 1); self.win._bg(pair)
        # WARNING: owner 2026-12-10, then: "now bring the consoles option to the left until the gap on its right matches the source options gap": SOURCE stays centred in the left half and CONSOLES sits with the same gap on its right as SOURCE has on its left (_place_pair, again on every resize).
        r = tk.Frame(pair); r._noflow = True; self.win._bg(r); self._source_part = r                    # (fit.py leaves these rows as they are)
        T.Label(r, "SOURCE:", kind="small", anchor="w").pack(side="left", padx=(0, BUTTON_GAP))
        T.Button(r, "LIBRETRO THUMBNAILS", lambda: None, kind="tab").pack(side="left", padx=(0, BUTTON_GAP))
        self.r_libretro = r.winfo_children()[-1]; self.r_libretro.set_active(True)
        ss = T.Button(r, "SCREENSCRAPER", lambda: None, kind="tab"); ss.pack(side="left"); ss.set_enabled(False)
        r = tk.Frame(pair); r._noflow = True; self.win._bg(r); self._console_part = r
        pair.bind("<Configure>", lambda e: self._place_pair()); self._pair = pair
        T.Label(r, "CONSOLES:", kind="small", anchor="w").pack(side="left", padx=(0, BUTTON_GAP))
        # WARNING: owner 2026-12-10: "for games it should show up with a list of games per console", then "it only shows consoles for the roms it finds ... so if a console is off but it finds roms for it, they will show up".
        try: self.consoles = self.sc.consoles_with_games()
        except Exception: log.exception("the consoles"); self.consoles = []
        # WARNING: owner 2026-12-10: "add a button next to all consoles named one console. make the console names a button to select if that one console is selected. so you can still navigate and look at other consoles with the arrows and not stop the scrapping process": ALL CONSOLES or ONE CONSOLE is what SCRAPE fetches; the arrows only change the console shown (its games and its covers); the console's name (or ONE CONSOLE) picks the one shown.
        self.console_i = 0                                    # the console shown
        self.scope_one = None                                 # the one console SCRAPE fetches, None: all consoles
        self.all_btn = T.Button(r, "ALL CONSOLES", lambda: self._pick_console(-1), kind="tab"); self.all_btn.pack(side="left", padx=(0, BUTTON_GAP // 2))
        self.one_btn = T.Button(r, "ONE CONSOLE", lambda: self._pick_console(self.console_i), kind="tab"); self.one_btn.pack(side="left", padx=(BUTTON_GAP // 2, BUTTON_GAP))
        T.Button(r, "", lambda: self._step_console(-1), arrow="left").pack(side="left")
        self.console_btn = T.Button(r, "", lambda: self._pick_console(self.console_i), kind="tab", width=18); self.console_btn.pack(side="left", padx=BUTTON_GAP // 2)
        T.Button(r, "", lambda: self._step_console(1), arrow="right").pack(side="left")
        self._pick_console(-1)
        # WARNING: owner 2026-12-10: "remove search by hand button" (a game's cover is looked for by hand with the name box and its SCRAPE above the list).
        # WARNING: owner 2026-12-10: "move clear cover art to the right side and add our standard, yes/no are you sure pop up from retro tv emulator".
        # WARNING: owner 2026-12-12: "make add folder scan, make on open scan ... if you ignore stuff, it stays ignored until start scan is used. that is its only use at this point. so replace it with a hind and unhide button instead of start scan and ignore": no START SCAN or IGNORE; HIDE takes the item picked off this list and the program's, UNHIDE (lit while this part has something hidden) lists every hidden one of this part again.
        self.scrape_btn, self.game_hide_btn, unhide, self.clear_btn = self._centred_buttons(f, (
            ("SCRAPE", self._scan_games, "go"), ("HIDE", self._hide, "button"), ("UNHIDE", self._unhide, "button")),
            right=(("CLEAR COVER ART", lambda: sheet.yes_no(self.win, "ARE YOU SURE?", self._clear_games), "danger"),))
        self._unhide_btns()["Games"] = unhide

    def _place_pair(self):
        """SOURCE centred in the left half; CONSOLES with the same gap on its right as SOURCE has on its left"""
        pair, a, b = self._pair, self._source_part, self._console_part
        try:
            w = pair.winfo_width(); aw, bw = a.winfo_reqwidth(), b.winfo_reqwidth(); h = max(a.winfo_reqheight(), b.winfo_reqheight())
        except tk.TclError: return
        if int(pair.cget("height")) != h: pair.configure(height=h)
        gap = max(0, (w // 2 - aw) // 2)
        if gap + aw + BUTTON_GAP > w - gap - bw:
            gap = max(0, (w - aw - bw - BUTTON_GAP) // 2)                               # (too narrow for SOURCE in the middle of its half: the same gap at both ends)
        a.place(x=gap, y=(h - a.winfo_reqheight()) // 2)
        b.place(x=max(gap + aw + BUTTON_GAP, w - gap - bw), y=(h - b.winfo_reqheight()) // 2)

    def _add_game_folder(self):
        """ADD FOLDER: the folder picked is looked through for ROMs at once (owner 2026-12-12: "make add folder scan")"""
        def got(p):
            if not p: return
            self.game_folder_e.delete(0, "end"); self.game_folder_e.insert(0, p); self._scan_game_folder()
        sheet.choose_folder(self.win, "Which folder?", got, start=self.game_folder_e.get().strip() or None)

    def _scan_game_folder(self):
        """the folder in the box has its ROMs sorted to their consoles (as Scan For Roms sorts them), and the consoles found join the list; a game hidden stays hidden"""
        p = self.game_folder_e.get().strip()
        if not p or not os.path.isdir(p): return
        self._run(lambda progress, stop: self.sc.sort_folder(p, progress, stop), lambda _found: self._consoles_again())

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

    def _player_folder_row(self, f, player):
        """FOLDER: the DVD FOLDER (Videos) or CD FOLDER (Music) the DVD or CD player and the look on opening look in, the program's own (main/data/media_folders.json); empty is every drive (This PC)"""
        # WARNING: owner 2026-12-10: "we are going to need select folder for dvd, cd, in the same sub menu and in the organzier. so that they can limit the folder used to search for movies and music"; "if selected in either menu thats where it pulls from".
        r = self._row(f, "FOLDER:")
        e = tk.Entry(r, width=10); T.style_text(e)
        T.Button(r, player + " FOLDER", lambda: self._pick_player_folder(player, e)).pack(side="right")
        e.pack(side="left", fill="x", expand=True, padx=(0, BUTTON_GAP))
        e.bind("<Key>", lambda ev: "break" if ev.keysym not in ("Left", "Right", "Home", "End", "Tab") else None)     # (shown only: picked with the button)
        self._show_player_folder(player, e)
        setattr(self, player.lower() + "_folder_e", e)

    def _show_player_folder(self, player, e):
        try: picked = self.sc.player_folder(player)
        except Exception: log.exception("the %s FOLDER", player); picked = ""
        e.delete(0, "end"); e.insert(0, picked)

    def _pick_player_folder(self, player, e):
        """DVD FOLDER / CD FOLDER: the folder picked (This PC: every drive) is saved for the program too, then it is looked through at once"""
        def got(p):
            if p is None: return
            if not self.sc.set_player_folder(player, p): return                         # (media_folders writes the failure line)
            self._show_player_folder(player, e)
            self._find("Music" if player == "CD" else "Videos")
        sheet.choose_folder(self.win, player + " FOLDER", got, start=e.get().strip() or None, this_pc=True)

    def _videos(self, f):
        self._player_folder_row(f, "DVD")
        r = self._row(f, "SOURCE:")
        self.video_sources = {}
        for key, text in (("tmdb", "TMDB"), ("tvmaze", "TVMAZE")):
            b = T.Button(r, text, lambda k=key: self._flip_source(k), kind="tab"); b.pack(side="left", padx=(0, BUTTON_GAP))
            self.video_sources[key] = [bool(C.get("scrapers.video." + key, True)), b]; b.set_active(self.video_sources[key][0])
        # WARNING: owner 2026-12-10: "it should list all those videos it finds in the scrapper automaticly. you can then ignore the ones you dont want to show up in your dvd list", and the videos are found on every drive: the list is looked for again each time Videos is opened, SCRAPE fetches the covers, HIDE hides the one picked, UNHIDE lists the hidden ones again.
        r.pack_configure(fill="none", anchor="center"); r._noflow = True
        made = self._centred_buttons(f, (("SCRAPE", lambda: self._scrape_list("Videos"), "go"), ("HIDE", self._hide, "button"), ("UNHIDE", self._unhide, "button")))
        self._unhide_btns()["Videos"] = made[2]

    def _flip_source(self, key):
        on = not self.video_sources[key][0]
        if not on and not any(v[0] for k, v in self.video_sources.items() if k != key): return     # (one source stays on)
        self.video_sources[key][0] = on; self.video_sources[key][1].set_active(on); C.set("scrapers.video." + key, on)

    def _sources(self): return tuple(k for k, v in self.video_sources.items() if v[0])

    def _music(self, f):
        """owner 2026-12-09: "a scrap for cd cover art for those albums" (the CD player on Channel 03)"""
        self._player_folder_row(f, "CD")
        r = self._row(f, "SOURCE:")
        b = T.Button(r, "MUSICBRAINZ", lambda: None, kind="tab"); b.pack(side="left"); b.set_active(True)
        # WARNING: owner 2026-12-10: "music will work the same way": the CDs (backed-up CDs and the CDs in the drives) found on every drive.
        r.pack_configure(fill="none", anchor="center"); r._noflow = True
        made = self._centred_buttons(f, (("SCRAPE", lambda: self._scrape_list("Music"), "go"), ("HIDE", self._hide, "button"), ("UNHIDE", self._unhide, "button")))
        self._unhide_btns()["Music"] = made[2]

    def _captions(self, f):
        r = self._row(f, "SOURCE:")
        b = T.Button(r, "SUBDL", lambda: None, kind="tab"); b.pack(side="left"); b.set_active(True)
        # WARNING: owner 2026-12-10: "captions should be pulling the same list as videos": the videos found on every drive (one list for both), SCRAPE fetches a caption file for each one with none; the name box's SCRAPE looks one up by the words typed.
        r.pack_configure(fill="none", anchor="center"); r._noflow = True
        self._centred_buttons(f, (("SCRAPE", self._scrape_captions, "go"),))       # (a video hidden in Videos is not in this list either)

    def _unhide_btns(self):
        """the UNHIDE buttons of Games, Videos and Music, by part"""
        return self.__dict__.setdefault("_unhide_buttons", {})

    def _grey_unhide(self):
        """UNHIDE is lit while its part has something hidden and nothing runs"""
        for part, b in self._unhide_btns().items():
            try: hidden = self.sc.hidden_in(part)
            except Exception: log.exception("what is hidden in %s", part); hidden = False
            try: b.set_enabled(hidden and not self.running)
            except tk.TclError: pass

    def _unhide(self):
        """UNHIDE: every hidden one of the part shown is listed again, here and in the program's list"""
        part = self.part if self.part in self._unhide_btns() else None
        if part is None or self.running: return
        try: self.sc.unhide(part)                                      # (it logs how many came back)
        except Exception: log.exception("[SCRAPERS] UNHIDE %s failed", part); return
        if part == "Games": self._consoles_again()
        else: self._show_covers()
        self._grey_unhide()

    # ------------------------------------------------------------ running work
    def _post(self, fn): self.win.q.put(("call", (fn,)))

    def _say(self, text): self.status.configure(text=text)

    def _run(self, work, done):
        """work(progress, stop) in a thread; done(result) back on the window"""
        if self.running: return
        self.running, self._stop = True, False
        self._grey_unhide()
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
                self._grey_unhide()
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
        except tk.TclError: pass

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

class Viewer(tk.Frame):
    """the viewing window: the covers of the folders asked for as a grid of thumbnails (newest first, at most THUMBS_MAX), and the one
    clicked large beside them. It shows pictures only: no names, no titles."""
    def __init__(self, master, win):
        super().__init__(master, highlightthickness=1, bd=0)
        self.win, self.folders, self._shown, self._thumbs, self._big, self._sel = win, [], None, {}, None, None
        self._style(); T.on_change(self._style)
        import skin
        widths = C.get("scrapers.view_widths") or {}
        self.list_box = tk.Frame(self, width=int(widths.get("list", LIST_PX))); self.list_box.pack_propagate(False); win._bg(self.list_box, inner=True)
        self.list_box.area_name = "list"
        # WARNING: owner 2026-12-10: "did you add the border lines from my image to border he sliders ...", "and border in where you type in the name and its button", then "the top of the slicer border is the top and bottom of the border it already sits on. you moved the left slider under scrape button, should be beside it. then they should stretch to the top and bottom with border on each side": each slider runs the window's whole height between a line down each side, the list's beside the name box and the list; the name box with its SCRAPE sits in a frame of the border colour.
        lbox = self._side_lined(self.list_box, self.list_box); lbox.master.pack(side="right", fill="y"); self.list_slider = lbox.master            # (the list's slider: the whole height, beside the name box and the list)
        # WARNING: owner 2026-12-11 (a screenshot marking the box round the name and its SCRAPE, a line under it reaching both sides, and a new line left of the CHANGE buttons): the name row has no box of its own; one line of the border colour runs under it from the window's edge to the slider's, and the list below reaches both, a line down it left of the CHANGE buttons with the names going behind it.
        col = tk.Frame(self.list_box); col.pack(side="left", fill="both", expand=True); win._bg(col, inner=True)
        top = tk.Frame(col, bd=0); top._noflow = True; top.pack(fill="x", padx=6, pady=8); win._bg(top, inner=True)
        self.name_e = tk.Entry(top, width=10); T.style_text(self.name_e)
        T.Button(top, "SCRAPE", lambda: self._scrape_named(), kind="go").pack(side="right")
        self.name_e.pack(side="left", fill="x", expand=True, padx=(0, 6))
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
        holder = tk.Frame(self, width=COVERS_COLUMNS * (THUMB_PX + 8) + 8 + 30 + GRIP_PX + 4); holder.pack_propagate(False)
        # WARNING: owner 2026-12-12 (a screenshot with arrows at both sides of the big picture: "the right image has too much spare room on both sides and does not need to adjust after we remove the massive gap on both sides, the other side does adjust, see double arrow on slide bar"): the big picture's area is as wide as a cover of its height and stays that wide; the covers take the rest, so dragging the list's line widens or narrows the covers.
        holder.pack(side="left", fill="both", expand=True, padx=(6, 0)); win._bg(holder, inner=True); self.holder = holder
        self.cv = tk.Canvas(holder, highlightthickness=0, bd=0); win._bg(self.cv, inner=True)
        gbox = self._side_lined(holder); gbox.master.pack(side="right", fill="y"); self.covers_slider = gbox.master                # (the covers' slider: the whole height)
        sb = skin.scrollbar(gbox, self.cv.yview); self.cv.configure(yscrollcommand=sb.set)
        sb.pack(fill="y", expand=True); self.cv.pack(side="left", fill="both", expand=True, pady=8)
        skin.scroll_area(self.cv)
        frame = tk.Frame(self, width=BIG_PX + 8, height=BIG_PX + 8); frame.pack_propagate(False); frame.pack(side="left", fill="y", padx=BIG_GAP_PX, pady=BIG_GAP_PX)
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
        grip = tk.Frame(outer, width=GRIP_PX); grip.pack_propagate(False); self.win._bg(grip, inner=True)
        right = tk.Frame(grip, width=1)
        left.pack(side="left", fill="y"); grip.pack(side="right", fill="y"); right.pack(side="left", fill="y")
        if area is not None:
            # WARNING: owner 2026-12-10: "then add dragging it open and closed more for each area": the line right of a slider is dragged to make its area wider or narrower; the widths are kept (scrapers.view_widths).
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

    # ------------------------------------------------------------ the list on the left
    def layout_for(self, part):
        """Captions show only the list (a caption has no picture); the other parts the list, the covers and the big picture"""
        try:
            if part == "Captions":
                self.holder.pack_forget(); self.big_frame.pack_forget()
            else:
                if not self.holder.winfo_manager(): self.holder.pack(side="left", fill="both", expand=True, padx=(6, 0))
                if not self.big_frame.winfo_manager(): self.big_frame.pack(side="left", fill="y", padx=BIG_GAP_PX, pady=BIG_GAP_PX)
            self._fit_big(part)
        except tk.TclError: pass

    def set_games(self, games, flags=None, scrape_of=None, own_of=None, tree=None, kind=""):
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
        self._fit_big()
        self._build_rows(); self.redraw_games()
        later, self._pick_later = self._pick_later, None
        if later is not None: self.pick(later)
        elif self._game_i is not None and self._mode == "notfound" and self._flags.get(self._games[self._game_i]) and self._kind != "Captions":
            self._show_item_picture(self._games[self._game_i])                    # (its cover came: it shows instead of Not Found)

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
        except tk.TclError: return
        if first != getattr(self, "_drawn_from", None) and not getattr(self, "_redraw_due", False):
            self._redraw_due = True
            self.games_cv.after_idle(self._redraw_now)

    def _redraw_now(self):
        self._redraw_due = False; self.redraw_games()

    def redraw_games(self):
        cv = self.games_cv
        try: w = max(60, cv.winfo_width()); h = max(GAME_ROW_PX, cv.winfo_height())
        except tk.TclError: return
        cv.delete("all")
        # WARNING: owner 2026-12-10: "change not found red button in the scraper to a red change button instead, so they know to click it", then "make all unscanned names that show up start with the red change button": every item with no cover has a red CHANGE, every one with a cover a green CHANGE; they open the shared file explorer to pick a saved picture that is copied in as the cover.
        import skin, tkinter.font as tkfont
        font = T.f(10); row = GAME_ROW_PX; fnt = tkfont.Font(font=font); self._buttons_at = []
        cv.configure(scrollregion=(0, 0, w, max(1, len(self._rows)) * row))
        buttons = self._kind != "Captions"
        bw = fnt.measure("CHANGE") + 22; bh = GAME_BUTTON_PX
        edge = w - CHANGE_GAP_PX - bw - CHANGE_GAP_PX                    # the line left of the CHANGE buttons
        def cover(y, fill):
            """the CHANGE column of one row, painted over the name so it goes behind the line"""
            if buttons: cv.create_rectangle(edge + 1, y, w, y + row, fill=fill, outline="")
        first = max(0, int(cv.canvasy(0) // row) - 1); last = min(len(self._rows), first + h // row + 3)
        self._drawn_from = first + 1 if first else 0
        for r_i in range(first, last):
            r = self._rows[r_i]; y = r_i * row
            if r[0] == "group":
                _g, key, depth, name, count = r
                x = NAME_LEFT_PX + depth * INDENT_PX
                arrow = cv.create_text(x, y + row // 2, text="\u25be" if key in self._open else "\u25b8", fill=T.PALETTE["text"], font=font, anchor="w")
                x = cv.bbox(arrow)[2] + 4
                x = self._row_icon(cv, "folder", x, y, row)
                cv.create_text(x, y + row // 2, text=name, fill=T.PALETTE["text"], font=font, anchor="w")
                cover(y, T.PALETTE["panel2"])
                cv.create_text((edge + w) // 2, y + row // 2, text="%d items" % count, fill=T.PALETTE["text"], font=T.f(9), anchor="center")   # (owner 2026-12-12: "make the test and change buttons centered in that row")
                continue
            _t, i, depth = r; item = self._games[i]
            picked = i == self._game_i
            if picked: cv.create_rectangle(0, y, w, y + row, fill=T.PALETTE["button_hi"], outline="")
            x = self._row_icon(cv, self._item_icon_kind(item), NAME_LEFT_PX + depth * INDENT_PX, y, row)
            cv.create_text(x, y + row // 2, text=item[1], fill=T.PALETTE["text"], font=font, anchor="w")
            if buttons:
                cover(y, T.PALETTE["button_hi"] if picked else T.PALETTE["panel2"])
                right = (edge + w + bw) // 2                             # (centred between the line and the edge)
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
        if self._kind in ("Games", "Music"): kind = "disc"                 # (owner 2026-12-12: "just for visuals and fun ... game files should also use the disc ui we just added for DVDs")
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
            (self._open.discard if r[1] in self._open else self._open.add)(r[1]); self._build_rows(); self.redraw_games()
        else: self._select(r[1])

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
        self._game_i = i; item = self._games[i]
        self.name_e.delete(0, "end"); self.name_e.insert(0, item[1])
        self._show_item_picture(item)
        r_i = self._row_of(i); n = max(1, len(self._rows))
        top, bottom = self.games_cv.yview()
        if not (top <= r_i / n <= bottom - 1 / n): self.games_cv.yview_moveto(max(0.0, (r_i - 2) / n))
        self.redraw_games()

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

    # ------------------------------------------------------------ the big picture: a cover, Not Found, the buffer wheel, or the ones found to pick from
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
        """the black box (Not Found, the buffer wheel): the big picture's whole area, the same small gap all round (owner 2026-12-12: "close the gap on the not found far right image. so it fits the area but with less gap on the left and the right")"""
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
        except tk.TclError: return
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
                    except tk.TclError: pass
            self._wheel_job = self.after(skin.BUFFER_WHEEL_STEP_MS, again)

    def _stop_wheel(self):
        if self._wheel_job is not None:
            try: self.after_cancel(self._wheel_job)
            except tk.TclError: pass
            self._wheel_job = None

    # ------------------------------------------------------------ the covers in the middle
    @staticmethod
    def pictures(folders):
        """the cover pictures in the folders, newest first; a cover that is a pointer to the one shared picture (owner 2026-12-12) is that picture, shown once however many covers share it"""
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
        out.sort(reverse=True)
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
        cols = max(1, (w - 8) // cell)                                                   # (as many covers across as the area is wide)
        for p in getattr(self, "paths", []):
            img = self._thumb(p)
            if img is None: continue
            iw, ih = img.width(), img.height()
            cx, cy = 8 + (n % cols) * cell, 8 + (n // cols) * cell
            x, y = cx + (THUMB_PX - iw) // 2, cy + (THUMB_PX - ih) // 2          # (each cover centred in its square)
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
