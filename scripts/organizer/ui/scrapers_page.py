"""
scrapers_page.py: the Scrapers tab of the Media Organizer (owner 2026-12-09: the scrapers move out of the Retro TV Emulator's menus into the Organizer; the words follow the emulator's own Scan For Cover Art and Search By Hand pages).

    [ Games ] [ Videos ] [ Music ] [ Captions ]
    Games:    SOURCE: LIBRETRO THUMBNAILS / SCREENSCRAPER (later)   CONSOLES: ALL CONSOLES / ◄ one console ►   START SCAN  SEARCH BY HAND  CLEAR COVER ART
    Videos:   SOURCE: TMDB / TVMAZE   FOLDER: …   START SCAN  SEARCH BY HAND
    Music:    SOURCE: MUSICBRAINZ     FOLDER: …   START SCAN  SEARCH BY HAND      (the CD player's covers: backed-up CDs and the CDs in the drives)
    Captions: SOURCE: SUBDL           FOLDER: …   START SCAN  SEARCH BY HAND      (every caption file is checked against its video: caption_check)
    under them: "%d DONE, %d NOT" and the load bar; Search By Hand opens below: GAME/VIDEO ◄ ► , SEARCH: [words] SEARCH, MATCH: ◄ match ► (click it to use it), the picture, ADD IMAGE, RENAME

The work runs in a thread; what it finds comes back to the window through win.q ("call", (fn,)).
"""
import os, io, logging, threading, tkinter as tk
from tkinter import ttk
import config as C
import theme as T, sheet, loadbar

log = logging.getLogger(__name__)

PICTURE_PX = 220                                       # the match picture's longest side
# WARNING: owner 2026-12-10: "space out the scraper buttons some and add a viewing window to see the images": the gaps between the buttons and between the rows, and the viewing window's thumbnails (their height), how many it shows at most, the big picture's longest side, the Games list's width and how often it looks again while a scan runs.
BUTTON_GAP = 12
ROW_GAP = 8
THUMB_PX = 120
THUMBS_MAX = 600
BIG_PX = 420
GRID_COLUMNS = 4
GRIP_PX = 6
AREA_LIMITS = {"list": (180, 760), "covers": (THUMB_PX + 50, 1100)}                  # (the narrowest and widest each area can be dragged)
LIST_PX = 300
GAME_ROW_PX = 28
GAME_BUTTON_PX = 24
NOT_FOUND_RED = "#ff4d5e"
PICTURE_TYPES = ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp")
LOOK_AGAIN_MS = 3000


class ScrapersPage:
    def __init__(self, page, win):
        self.page, self.win = page, win
        self.running = False; self._stop = False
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
        self.search_box = T.Panel(page, pad=10, inner=True)          # Search By Hand opens here
        self.viewer = Viewer(page, win)                               # the covers of the part (and console) picked
        self.viewer.pack(fill="both", expand=True, pady=(8, 0))
        self.show("Games")

    # ------------------------------------------------------------ the three parts
    def show(self, name):
        self.part = name
        for n, f in self.parts.items():
            f.pack_forget(); self.part_btns[n].set_active(n == name)
        self.parts[name].pack(fill="x")
        self._close_search()
        self._show_covers()
        if name in ("Videos", "Music") and not self.running and not C.get("scrapers.found_videos" if name == "Videos" else "scrapers.found_cds"):
            self._find(name)

    def cover_folders(self):
        """the folders the part picked keeps its covers in (none for Captions: they have no pictures)"""
        try: main = self.sc.main_dir()
        except Exception: return []
        box = os.path.join(main, "images", "boxart")
        part = getattr(self, "part", "Games")
        if part == "Games": return [os.path.join(box, c) for c in (self._scope() if getattr(self, "consoles", None) else [])]
        if part == "Videos": return [os.path.join(box, "DVDs")]
        if part == "Music": return [os.path.join(box, "CDs")]
        return []

    def _show_covers(self):
        if not hasattr(self, "viewer"): return
        self._show_games()
        folders = self.cover_folders()
        if folders:
            if not self.viewer.winfo_manager(): self.viewer.pack(fill="both", expand=True, pady=(8, 0))
            self.viewer.show(folders)
        else: self.viewer.pack_forget()

    def _items(self):
        """the list of the part picked: Games the games of the console (or consoles) picked, Videos and Music what START SCAN found, Captions none"""
        part = getattr(self, "part", "")
        try:
            if part == "Games": return [tuple(g) for g in self.sc.games(self._scope())] if self.consoles else []
            if part == "Videos": return self.sc.video_items()
            if part == "Music": return self.sc.cd_items()
        except Exception: log.exception("the %s list", part)
        return None

    def _show_games(self):
        if not hasattr(self, "game_folder_e"): return
        items = self._items()
        if items is None: self.viewer.set_games(None); return
        self.viewer.set_games(items, self.sc.item_cover, self.sc.item_not_found, self._scrape_one, self._own_picture)

    def _after_item(self, item):
        self.viewer.redraw_games(); self._show_covers(); self.viewer.pick(item)

    def _scrape_one(self, item, words):
        """SCRAPE beside the name box: one item's cover looked up by the name typed"""
        if not words.strip(): return
        sources = self._sources() if hasattr(self, "video_sources") else ("tmdb", "tvmaze")
        self._run(lambda p, s: self.sc.scrape_one_item(item, words.strip(), sources), lambda _ok: self._after_item(item))

    def _own_picture(self, item, path):
        """CHANGE / NOT FOUND: the picture picked is copied in as the item's cover"""
        self._run(lambda p, s: self.sc.own_item_cover(item, path), lambda _ok: self._after_item(item))

    def _ignore(self):
        """IGNORE: the item picked leaves this list and the program's own list"""
        # WARNING: owner 2026-12-10: "add an ignore button to the bottom row of buttons in games", then "the hide is to hide it from this list and the retro tv emulator list".
        item = self.viewer.picked()
        if item is None: return
        try: self.sc.ignore_item(item)
        except Exception: log.exception("ignoring %s", item[1]); return
        if item[0] not in ("DVD", "CD"):
            try: self.consoles = self.sc.consoles_with_games()
            except Exception: log.exception("the consoles"); self.consoles = []
            self._pick_console(self.console_i if 0 <= self.console_i < len(self.consoles) else -1)
        else: self._show_covers()

    def _centred_buttons(self, parent, buttons):
        """a row of buttons centred under the rows above"""
        row = tk.Frame(parent); row.pack(fill="x", pady=(ROW_GAP + 4, 0)); self.win._bg(row)
        mid = tk.Frame(row); mid._noflow = True; mid.pack(anchor="center"); self.win._bg(mid)
        made = [T.Button(mid, text, fn, kind=kind) for text, fn, kind in buttons]
        for i, b in enumerate(made): b.pack(side="left", padx=(0 if i == 0 else BUTTON_GAP // 2, 0 if i == len(made) - 1 else BUTTON_GAP // 2))
        return made

    def _row(self, parent, label):
        r = tk.Frame(parent); r.pack(fill="x", pady=ROW_GAP // 2 + 1); self.win._bg(r)
        T.Label(r, label, kind="small", width=12, anchor="w").pack(side="left")
        return r

    def _buttons(self, parent, scan, search, extra=()):
        r = tk.Frame(parent); r.pack(fill="x", pady=(ROW_GAP + 4, 0)); self.win._bg(r)
        btns = [T.Button(r, "START SCAN", scan, kind="go"), T.Button(r, "SEARCH BY HAND", search)]
        btns += [T.Button(r, text, fn, kind=kind) for text, fn, kind in extra]
        for b in btns: b.pack(side="left", padx=(0, BUTTON_GAP))
        return btns

    def _games(self, f):
        # WARNING: owner 2026-12-10: "add folder should be first option"; ADD FOLDER picks the folder, START SCAN sorts its ROMs to their consoles the way Scan For Roms does, SCRAPE fetches the covers.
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
        self.console_i = -1                                   # -1: all consoles
        self.all_btn = T.Button(r, "ALL CONSOLES", lambda: self._pick_console(-1), kind="tab"); self.all_btn.pack(side="left", padx=(0, BUTTON_GAP))
        T.Button(r, "", lambda: self._step_console(-1), arrow="left").pack(side="left")
        self.console_btn = T.Button(r, "", lambda: self._pick_console(max(0, self.console_i)), kind="tab", width=18); self.console_btn.pack(side="left", padx=BUTTON_GAP // 2)
        T.Button(r, "", lambda: self._step_console(1), arrow="right").pack(side="left")
        self._pick_console(-1)
        # WARNING: owner 2026-12-10: "if we have a start scan to scan the folder for roms, which should be greyed out if the folder is preselected bc it has that info, where is the scrap button ... to have it start scraping": START SCAN sorts the folder's ROMs (greyed while that folder's ROMs are known), SCRAPE fetches the covers of the consoles picked.
        # WARNING: owner 2026-12-10: "remove search by hand button" (a game's cover is looked for by hand with the name box and its SCRAPE above the list), "add an ignore button to the bottom row of buttons in games".
        self.game_scan_btn, self.scrape_btn, _clear, self.game_ignore_btn = self._centred_buttons(f, (
            ("START SCAN", self._scan_game_folder, "go"), ("SCRAPE", self._scan_games, "go"),
            ("CLEAR COVER ART", lambda: sheet.confirm(self.win, "CLEAR COVER ART", "Clear every game's cover art?", self._clear_games,
                                                      yes="CLEAR COVER ART", danger=True), "danger"),
            ("IGNORE", self._ignore, "button")))
        self.game_folder_e.bind("<KeyRelease>", lambda e: self._grey_game_scan(), add="+")
        self.game_folder_e.bind("<FocusOut>", lambda e: self._grey_game_scan(), add="+")
        self._grey_game_scan()

    def _place_pair(self):
        """SOURCE centred in the left half; CONSOLES with the same gap on its right as SOURCE has on its left"""
        pair, a, b = self._pair, self._source_part, self._console_part
        try:
            w = pair.winfo_width(); aw, bw = a.winfo_reqwidth(), b.winfo_reqwidth(); h = max(a.winfo_reqheight(), b.winfo_reqheight())
        except tk.TclError: return
        if int(pair.cget("height")) != h: pair.configure(height=h)
        gap = max(0, (w // 2 - aw) // 2)
        a.place(x=gap, y=(h - a.winfo_reqheight()) // 2)
        b.place(x=max(gap + aw + BUTTON_GAP, w - gap - bw), y=(h - b.winfo_reqheight()) // 2)

    def _add_game_folder(self):
        """ADD FOLDER: picks the folder START SCAN looks through for ROMs"""
        def got(p):
            if not p: return
            self.game_folder_e.delete(0, "end"); self.game_folder_e.insert(0, p); self._grey_game_scan()
        sheet.choose_folder(self.win, "Which folder?", got, start=self.game_folder_e.get().strip() or None)

    def _grey_game_scan(self):
        """START SCAN is greyed while the folder in the box has no new ROMs to find: none is there, or its ROMs are already known"""
        if not hasattr(self, "game_scan_btn"): return
        p = self.game_folder_e.get().strip()
        try: known = self.sc.folder_known(p)
        except Exception: known = False
        self.game_scan_btn.set_enabled(bool(p) and os.path.isdir(p) and not known)

    def _scan_game_folder(self):
        """START SCAN: the folder's ROMs are sorted to their consoles (as Scan For Roms sorts them) and the consoles found join the list"""
        p = self.game_folder_e.get().strip()
        if not p or not os.path.isdir(p) or not self.game_scan_btn.enabled: return
        def done(found):
            try: self.consoles = self.sc.consoles_with_games()
            except Exception: log.exception("the consoles"); self.consoles = []
            self._pick_console(-1); self._grey_game_scan()
        self._run(lambda progress, stop: self.sc.sort_folder(p, progress, stop), done)

    def _pick_console(self, i):
        self.console_i = i
        shown = self.consoles[max(0, i)] if self.consoles else ""
        self.console_btn.configure(text=self.sc.console_label(shown) if shown else "")
        self.all_btn.set_active(i < 0); self.console_btn.set_active(i >= 0)
        self._show_covers()

    def _step_console(self, d):
        if self.consoles: self._pick_console((max(0, self.console_i) + d) % len(self.consoles))

    def _scope(self):
        return list(self.consoles) if self.console_i < 0 else [self.consoles[self.console_i]]

    def _folder_row(self, f, key):
        r = self._row(f, "FOLDER:")
        e = tk.Entry(r, width=10); T.style_text(e); e.insert(0, C.get(key, "") or "")
        T.Button(r, "Open…", lambda: self._choose(e, key)).pack(side="right")
        e.pack(side="left", fill="x", expand=True, padx=(0, BUTTON_GAP))
        e.bind("<FocusOut>", lambda ev: C.set(key, e.get().strip()))
        return e

    def _choose(self, entry, key, then=None):
        def got(p):
            if not p: return
            entry.delete(0, "end"); entry.insert(0, p); C.set(key, p)
            if then: then()
        sheet.choose_folder(self.win, "Which folder?", got, start=entry.get().strip() or None)

    def _folder(self, entry, key, then):
        """the folder to work in; the chooser opens when none is set"""
        p = entry.get().strip()
        if p and os.path.isdir(p): C.set(key, p); return p
        self._choose(entry, key, then); return None

    def _videos(self, f):
        r = self._row(f, "SOURCE:")
        self.video_sources = {}
        for key, text in (("tmdb", "TMDB"), ("tvmaze", "TVMAZE")):
            b = T.Button(r, text, lambda k=key: self._flip_source(k), kind="tab"); b.pack(side="left", padx=(0, BUTTON_GAP))
            self.video_sources[key] = [bool(C.get("scrapers.video." + key, True)), b]; b.set_active(self.video_sources[key][0])
        # WARNING: owner 2026-12-10: "it should list all those videos it finds in the scrapper automaticly. you can then ignore the ones you dont want to show up in your dvd list", and the videos are found on every drive: START SCAN looks again (it runs by itself the first time), SCRAPE fetches the covers, IGNORE hides the one picked.
        r.pack_configure(fill="none", anchor="center"); r._noflow = True
        self._centred_buttons(f, (("START SCAN", lambda: self._find("Videos"), "go"), ("SCRAPE", lambda: self._scrape_list("Videos"), "go"),
                                  ("IGNORE", self._ignore, "button")))

    def _flip_source(self, key):
        on = not self.video_sources[key][0]
        if not on and not any(v[0] for k, v in self.video_sources.items() if k != key): return     # (one source stays on)
        self.video_sources[key][0] = on; self.video_sources[key][1].set_active(on); C.set("scrapers.video." + key, on)

    def _sources(self): return tuple(k for k, v in self.video_sources.items() if v[0])

    def _music(self, f):
        """owner 2026-12-09: "a scrap for cd cover art for those albums" (the CD player on Channel 03)"""
        r = self._row(f, "SOURCE:")
        b = T.Button(r, "MUSICBRAINZ", lambda: None, kind="tab"); b.pack(side="left"); b.set_active(True)
        # WARNING: owner 2026-12-10: "music will work the same way": the CDs (backed-up CDs and the CDs in the drives) found on every drive.
        r.pack_configure(fill="none", anchor="center"); r._noflow = True
        self._centred_buttons(f, (("START SCAN", lambda: self._find("Music"), "go"), ("SCRAPE", lambda: self._scrape_list("Music"), "go"),
                                  ("IGNORE", self._ignore, "button")))

    def _captions(self, f):
        r = self._row(f, "SOURCE:")
        b = T.Button(r, "SUBDL", lambda: None, kind="tab"); b.pack(side="left"); b.set_active(True)
        self.caption_e = self._folder_row(f, "scrapers.caption_folder")
        self._buttons(f, self._scan_captions, self._search_captions)

    # ------------------------------------------------------------ running work
    def _post(self, fn): self.win.q.put(("call", (fn,)))

    def _say(self, text): self.status.configure(text=text)

    def _run(self, work, done):
        """work(progress, stop) in a thread; done(result) back on the window"""
        if self.running: return
        self.running, self._stop = True, False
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
                self._show_covers()
            self._post(back)
        threading.Thread(target=go, name="scrapers", daemon=True).start()

    def _find(self, part):
        """START SCAN for Videos or Music: every drive is looked through (and the discs in the drives)"""
        work = self.sc.find_videos if part == "Videos" else self.sc.find_cds
        self._run(lambda p, s: work(p, s), lambda _found: self._show_covers())

    def _scrape_list(self, part):
        """SCRAPE for Videos or Music: every one in the list with no cover gets the one that surely is its own"""
        items = self.sc.video_items() if part == "Videos" else self.sc.cd_items()
        sources = self._sources() if part == "Videos" else ()
        def current(item): self._post(lambda: self.viewer.pick(item))
        self._run(lambda p, s: self.sc.scrape_items(items, p, s, current, sources or ("tmdb", "tvmaze")),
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
        def current(console, game): self._post(lambda: self.viewer.pick_named(console, game))
        def done_all(r):
            done(r); self._show_covers()
        self._run(lambda p, s: self.sc.scan_games(scope, p, s, current), done_all)

    def _clear_games(self):
        self._run(lambda p, s: self.sc.clear_game_covers(), lambda n: self._say("CLEAR COVER ART: %s" % n))

    def _scan_videos(self):
        folder = self._folder(self.video_e, "scrapers.video_folder", self._scan_videos)
        if not folder: return
        sources = self._sources()
        self._run(lambda p, s: self.sc.scan_videos(folder, p, s, sources), lambda r: self._done_not(r[0], r[1]))

    def _scan_music(self):
        folder = self._folder(self.music_e, "scrapers.music_folder", self._scan_music)
        if not folder: return
        self._run(lambda p, s: self.sc.scan_cds(folder, p, s), lambda r: self._done_not(r[0], r[1]))

    def _search_music(self):
        folder = self._folder(self.music_e, "scrapers.music_folder", self._search_music)
        if not folder: return
        import cd_audio
        def words(t):
            return "" if cd_audio.drive_root(t) else self.sc.what_cd(t)[1]
        def search(t, w):
            if cd_audio.drive_root(t) and not w: return self.sc.lookup_disc(t)
            return self.sc.search_cds(w, None if cd_audio.drive_root(t) else (self.sc.what_cd(t)[0] or None))
        self._run(lambda p, s: self.sc.cds_for_search(folder),
                  lambda items: self._open_search("CD:", items, label=self.sc.cd_label, words=words, search=search,
                                                  match_label=lambda m: "%s%s  %s" % (m["title"], " (%s)" % m["year"] if m.get("year") else "", m["artist"].upper()),
                                                  picture=lambda t, m: self.sc.cd_picture(m), give=lambda t, m: self.sc.give_cd_cover(t, m),
                                                  own_image=lambda t, p: self.sc.give_cd_cover(t, image_path=p), rename=None, rename_from=None))

    def _scan_captions(self):
        folder = self._folder(self.caption_e, "scrapers.caption_folder", self._scan_captions)
        if not folder: return
        self._run(lambda p, s: self.sc.scan_captions(folder, p, s), lambda r: self._done_not(r[0], r[1], r[3]))

    # ------------------------------------------------------------ Search By Hand
    def _search_games(self):
        scope = self._scope()
        def got(items):
            self._open_search("GAME:", items, label=lambda g: "%s  (%s)" % (g[1], self.sc.console_label(g[0])), words=lambda g: g[1],
                              search=lambda g, w: self.sc.search_games(g[0], w), match_label=lambda m: m,
                              picture=lambda g, m: self.sc.game_picture(g[0], m), give=lambda g, m: self.sc.give_game_cover(g[0], g[1], name=m),
                              own_image=lambda g, p: self.sc.give_game_cover(g[0], g[1], image_path=p),
                              rename=self._rename_game, rename_from=lambda g: os.path.splitext(os.path.basename(g[2]))[0])
        self._run(lambda p, s: self.sc.games_for_search(scope), got)

    def _rename_game(self, g, new):
        r = self.sc.rename_game(g[0], g[1], g[2], new)
        return (g[0], r[1], r[0]) if r else None

    def _search_videos(self):
        folder = self._folder(self.video_e, "scrapers.video_folder", self._search_videos)
        if not folder: return
        sources = self._sources()
        def search(v, w):
            kind, _t, year, _s, _e = self.sc.what_video(v)
            return self.sc.search_videos(w, kind, None, sources)
        self._run(lambda p, s: self.sc.videos_for_search(folder),
                  lambda items: self._open_search("VIDEO:", items, label=os.path.basename, words=lambda v: self.sc.what_video(v)[1], search=search,
                                                  match_label=lambda m: "%s%s  %s" % (m["title"], " (%s)" % m["year"] if m.get("year") else "", m["source"].upper()),
                                                  picture=lambda v, m: self.sc.video_picture(m), give=lambda v, m: self.sc.give_video_cover(v, m),
                                                  own_image=lambda v, p: self.sc.give_video_cover(v, image_path=p),
                                                  rename=self.sc.rename_file, rename_from=lambda v: os.path.splitext(os.path.basename(v))[0]))

    def _search_captions(self):
        folder = self._folder(self.caption_e, "scrapers.caption_folder", self._search_captions)
        if not folder: return
        def search(v, w):
            kind, _t, year, season, episode = self.sc.what_video(v)
            return self.sc.search_captions(w, kind, season, episode, year)
        self._run(lambda p, s: self.sc.videos_for_captions(folder),
                  lambda items: self._open_search("VIDEO:", items, label=os.path.basename, words=lambda v: self.sc.what_video(v)[1], search=search,
                                                  match_label=lambda m: m["release"], picture=None, give=self.sc.give_captions,
                                                  own_image=None, rename=self.sc.rename_file, rename_from=lambda v: os.path.splitext(os.path.basename(v))[0]))

    def _close_search(self):
        try:
            for w in self.search_box.winfo_children(): w.destroy()
            self.search_box.pack_forget()
        except tk.TclError: pass

    def _open_search(self, what, items, label, words, search, match_label, picture, give, own_image, rename, rename_from):
        self._close_search()
        box = self.search_box; box.pack(fill="x", pady=(8, 0), before=self.viewer) if self.viewer.winfo_manager() else box.pack(fill="x", pady=(8, 0))
        if not items: self._say("NO MATCHES"); return
        st = {"i": 0, "items": list(items), "matches": [], "m": 0}
        left = tk.Frame(box); left.pack(side="left", fill="x", expand=True); self.win._bg(left, inner=True)
        pic = tk.Label(box, bd=0); pic.pack(side="right", padx=(10, 0)); self.win._bg(pic, inner=True)
        def row(text):
            r = tk.Frame(left); r.pack(fill="x", pady=3); self.win._bg(r, inner=True)
            T.Label(r, text, kind="small", inner=True, width=10, anchor="w").pack(side="left"); return r
        r = row(what)
        T.Button(r, "", lambda: step_item(-1), arrow="left").pack(side="left")
        item_lbl = T.Label(r, "", inner=True, anchor="w"); item_lbl.pack(side="left", fill="x", expand=True, padx=6)
        T.Button(r, "", lambda: step_item(1), arrow="right").pack(side="left")
        r = row("SEARCH:")
        e = tk.Entry(r, width=10); T.style_text(e); e.pack(side="left", fill="x", expand=True, padx=(0, 6))
        T.Button(r, "SEARCH", lambda: do_search()).pack(side="left")
        e.bind("<Return>", lambda ev: do_search())
        r = row("MATCH:")
        T.Button(r, "", lambda: step_match(-1), arrow="left").pack(side="left")
        match_btn = T.Button(r, "", lambda: use_match(), kind="tab"); match_btn.pack(side="left", fill="x", expand=True, padx=6)
        T.Button(r, "", lambda: step_match(1), arrow="right").pack(side="left")
        r = tk.Frame(left); r.pack(fill="x", pady=(6, 0)); self.win._bg(r, inner=True)
        if own_image: T.Button(r, "ADD IMAGE", lambda: add_image()).pack(side="left", padx=(0, 6))
        if rename: T.Button(r, "RENAME", lambda: do_rename()).pack(side="left", padx=(0, 6))
        T.Button(r, "Close", self._close_search).pack(side="right")

        def item(): return st["items"][st["i"]]
        def show_item():
            item_lbl.configure(text=label(item())); e.delete(0, "end"); e.insert(0, words(item()))
            st["matches"], st["m"] = [], 0; show_match()
        def step_item(d):
            st["i"] = (st["i"] + d) % len(st["items"]); show_item()
        def show_match():
            ms = st["matches"]
            match_btn.configure(text=match_label(ms[st["m"]]) if ms else ("NO MATCHES" if st.get("searched") else ""))
            pic.configure(image="", width=0); pic._img = None
            if ms and picture:
                m, it = ms[st["m"]], item()
                def load():
                    data = picture(it, m)
                    self._post(lambda: show_picture(data, m))
                threading.Thread(target=load, name="scrapers picture", daemon=True).start()
        def show_picture(data, m):
            if not data or not st["matches"] or st["matches"][st["m"]] is not m: return
            try:
                from PIL import Image, ImageTk
                im = Image.open(io.BytesIO(data)); im.thumbnail((PICTURE_PX, PICTURE_PX))
                pic._img = ImageTk.PhotoImage(im); pic.configure(image=pic._img)
            except Exception as err: log.info("match picture: %s", err)
        def step_match(d):
            if st["matches"]: st["m"] = (st["m"] + d) % len(st["matches"]); show_match()
        def do_search():
            it, w = item(), e.get().strip()
            st["searched"] = True
            def done(found):
                if item() is it: st["matches"], st["m"] = list(found or []), 0; show_match()
            self._run(lambda p, s: search(it, w), done)
        def use_match():
            if not st["matches"]: return
            it, m = item(), st["matches"][st["m"]]
            self._run(lambda p, s: give(it, m), lambda ok: self._say("1 DONE, 0 NOT" if ok else "0 DONE, 1 NOT"))
        def add_image():
            it = item()
            def got(p):
                if p: self._run(lambda pr, s: own_image(it, p), lambda ok: self._say("1 DONE, 0 NOT" if ok else "0 DONE, 1 NOT"))
            sheet.choose_files(self.win, "ADD IMAGE", got, patterns=("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp"))
        def do_rename():
            it = item()
            def got(new):
                if not new: return
                def done(r):
                    if r: st["items"][st["i"]] = r; show_item()
                    else: self._say("0 DONE, 1 NOT")
                self._run(lambda p, s: rename(it, new), done)
            sheet.ask_text(self.win, "RENAME", "", got, initial=rename_from(it))
        show_item()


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
        col = tk.Frame(self.list_box); col.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=8); win._bg(col, inner=True)
        top = self._bordered(col); top._noflow = True; top.pack(fill="x", pady=(0, 6))
        self.name_e = tk.Entry(top, width=10); T.style_text(self.name_e)
        T.Button(top, "SCRAPE", lambda: self._scrape_named(), kind="go").pack(side="right")
        self.name_e.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.name_e.bind("<Return>", lambda e: self._scrape_named())
        body = tk.Frame(col); body.pack(fill="both", expand=True); win._bg(body, inner=True)
        self.games_cv = tk.Canvas(body, highlightthickness=0, bd=0); win._bg(self.games_cv, inner=True)
        lsb = skin.scrollbar(lbox, self.games_cv.yview); self.games_cv.configure(yscrollcommand=lsb.set)
        lsb.pack(fill="y", expand=True); self.games_cv.pack(side="left", fill="both", expand=True); skin.scroll_area(self.games_cv)
        self.games_cv.bind("<Button-1>", self._click_game); self.games_cv.bind("<Configure>", lambda e: self.redraw_games())
        T.on_change(self.redraw_games)
        self._games, self._cover_of, self._missing_of, self._scrape_of, self._own_of, self._game_i = [], None, None, None, None, None
        # WARNING: owner 2026-12-10 (a screenshot marking the empty space beside the covers and right of the big picture): the grid is GRID_COLUMNS covers wide with its slider right beside them, and the big picture takes all the room to the right edge.
        holder = tk.Frame(self, width=int(widths.get("covers", GRID_COLUMNS * (THUMB_PX + 8) + 8 + 30 + GRIP_PX + 4))); holder.pack_propagate(False); holder.area_name = "covers"
        holder.pack(side="left", fill="y", padx=(6, 0)); win._bg(holder, inner=True); self.holder = holder
        self.cv = tk.Canvas(holder, highlightthickness=0, bd=0); win._bg(self.cv, inner=True)
        gbox = self._side_lined(holder, holder); gbox.master.pack(side="right", fill="y"); self.covers_slider = gbox.master                # (the covers' slider: the whole height)
        sb = skin.scrollbar(gbox, self.cv.yview); self.cv.configure(yscrollcommand=sb.set)
        sb.pack(fill="y", expand=True); self.cv.pack(side="left", fill="both", expand=True, pady=8)
        skin.scroll_area(self.cv)
        frame = tk.Frame(self, width=BIG_PX + 8, height=BIG_PX + 8); frame.pack_propagate(False); frame.pack(side="left", fill="both", expand=True, padx=10, pady=10)
        win._bg(frame, inner=True); self.big_frame = frame
        frame.bind("<Configure>", lambda e: self._show_big())
        self.big = tk.Label(frame, bd=0); self.big.pack(expand=True); win._bg(self.big, inner=True)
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
                except Exception: pass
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
        if area is self.holder: self._lay_out()

    def _drag_end(self, area):
        self._dragging = None
        width = getattr(self, "_drag_width", None)
        if width is None: return
        widths = dict(C.get("scrapers.view_widths") or {}); widths[area.area_name] = int(width); C.set("scrapers.view_widths", widths)
        self._drag_width = None
        self._big_for = None; self._show_big()

    def _bordered(self, parent, pad=4):
        """a frame with a line of the theme's border colour round it (it follows the theme)"""
        f = tk.Frame(parent, highlightthickness=1, bd=0, padx=pad, pady=pad)
        def style():
            f.configure(bg=T.PALETTE["panel2"], highlightbackground=T.PALETTE["border"], highlightcolor=T.PALETTE["border"])
        style(); T.on_change(style)
        return f

    def set_games(self, games, cover_of=None, missing_of=None, scrape_of=None, own_of=None):
        """the list of games, videos or CDs on the left (None hides it): items (kind, name, target); one a scrape could not find has a red NOT FOUND button, one with a cover a green CHANGE; the one picked shows its cover large and its name in the box above, where it can be changed and looked up with SCRAPE"""
        if games is None:
            self.list_box.pack_forget(); self._games = []; return
        if not self.list_box.winfo_manager(): self.list_box.pack(side="left", fill="y", padx=(8, 0), before=self.holder)
        if [tuple(g) for g in games] != [tuple(g) for g in self._games]:
            if self._game_i is not None or (self._games and games and self._games[0][0] != games[0][0]) or not games:
                self.name_e.delete(0, "end"); self._sel = None; self._big_for = None
            self._game_i = None
        self._games, self._cover_of, self._missing_of, self._scrape_of, self._own_of = list(games), cover_of, missing_of, scrape_of, own_of
        self.redraw_games()

    def redraw_games(self):
        cv = self.games_cv; cv.delete("all")
        try: w = max(60, cv.winfo_width())
        except tk.TclError: return
        # WARNING: owner 2026-12-10: "everywhere it would say not found, for successful ones should be a change button that is green and the not found is a red button. they can be clicked on to open a shared file explorer ... and selected a saved image that gets copied over to the right folder".
        import skin, tkinter.font as tkfont
        font = T.f(10); row = GAME_ROW_PX; fnt = tkfont.Font(font=font); self._buttons_at = []
        for i, item in enumerate(self._games):
            game = item[1]
            y = i * row
            if i == self._game_i: cv.create_rectangle(0, y, w, y + row, fill=T.PALETTE["button_hi"], outline="")
            has = bool(self._cover_of and self._cover_of(item))
            missing = not has and bool(self._missing_of and self._missing_of(item))
            right = w - 2
            if has or missing:
                label, kind = ("CHANGE", "go") if has else ("NOT FOUND", "danger")
                bw = fnt.measure(label) + 22; bh = GAME_BUTTON_PX
                try:
                    img = skin.button_image((kind,), bw, bh); cv.create_image(right - bw, y + (row - bh) // 2, image=img, anchor="nw")
                except Exception:
                    cv.create_rectangle(right - bw, y + 2, right, y + row - 2, fill=NOT_FOUND_RED if missing else T.PALETTE["go"], outline="")
                cv.create_text(right - bw // 2, y + row // 2, text=label, fill="#ffffff", font=font)
                self._buttons_at.append((right - bw, y, right, y + row, i)); right -= bw + 6
            cv.create_text(4, y + row // 2, text=game, fill=T.PALETTE["text"], font=font, anchor="w")
        cv.configure(scrollregion=(0, 0, w, max(1, len(self._games)) * row))

    def _click_game(self, e):
        x, y = self.games_cv.canvasx(e.x), self.games_cv.canvasy(e.y)
        for x0, y0, x1, y1, i in getattr(self, "_buttons_at", []):
            if x0 <= x <= x1 and y0 <= y <= y1:
                self._select(i); self._choose_picture(i); return
        i = int(y // GAME_ROW_PX)
        if 0 <= i < len(self._games): self._select(i)

    def _choose_picture(self, i):
        """CHANGE / NOT FOUND: a saved picture picked in the file explorer is copied in as the item's cover"""
        import sheet
        item = self._games[i]
        def got(p):
            if p and self._own_of: self._own_of(item, p)
        sheet.choose_files(self.win, "Which picture?", got, patterns=PICTURE_TYPES)

    def _select(self, i):
        self._game_i = i; item = self._games[i]
        self.name_e.delete(0, "end"); self.name_e.insert(0, item[1])
        cover = self._cover_of(item) if self._cover_of else ""
        self._sel = cover or None; self.redraw_games(); self._lay_out(); self._show_big()
        top, bottom = self.games_cv.yview(); n = max(1, len(self._games))
        if not (top <= i / n <= bottom - 1 / n): self.games_cv.yview_moveto(max(0.0, (i - 2) / n))

    def pick(self, item):
        for i, g in enumerate(self._games):
            if tuple(g) == tuple(item): self._select(i); return

    def show_current(self, item):
        """while SCRAPE runs: the item being looked for is in the name box and picked in the list"""
        self.pick(item)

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

    @staticmethod
    def pictures(folders):
        """the cover pictures in the folders, newest first"""
        out = []
        for d in folders:
            try:
                with os.scandir(d) as it:
                    for e in it:
                        if e.is_file() and e.name.lower().endswith((".png", ".jpg", ".jpeg")):
                            out.append((e.stat().st_mtime, e.path))
            except OSError: continue
        out.sort(reverse=True)
        return [p for _t, p in out[:THUMBS_MAX]]

    def show(self, folders):
        self.folders = list(folders)
        paths = self.pictures(self.folders)
        key = tuple((p, os.path.getmtime(p)) for p in paths if os.path.exists(p))
        if key == self._shown: return
        self._shown = key; self.paths = paths
        if self._sel not in paths and not (self._sel and os.path.isfile(self._sel)): self._sel = paths[0] if paths else None
        self._lay_out(); self._show_big()

    def _thumb(self, path):
        from PIL import Image, ImageTk
        try: stamp = os.path.getmtime(path)
        except OSError: return None
        k = (path, stamp)
        if k not in self._thumbs:
            if len(self._thumbs) > THUMBS_MAX * 2: self._thumbs.clear()
            try:
                im = Image.open(path); im.thumbnail((THUMB_PX, THUMB_PX), Image.LANCZOS)
                self._thumbs[k] = ImageTk.PhotoImage(im)
            except Exception: return None
        return self._thumbs[k]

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
                self._sel = p; self._lay_out(); self._show_big(); return

    def _show_big(self):
        from PIL import Image, ImageTk
        if not self._sel:
            self.big.configure(image=""); self._big = None; return
        try:
            room = (max(60, self.big_frame.winfo_width() - 8), max(60, self.big_frame.winfo_height() - 8))
            if getattr(self, "_big_for", None) == (self._sel, room) and self._big is not None: return
            self._big_for = (self._sel, room)
            im = Image.open(self._sel); im.thumbnail(room, Image.LANCZOS)
            self._big = ImageTk.PhotoImage(im); self.big.configure(image=self._big)
        except Exception:
            self.big.configure(image=""); self._big = None
