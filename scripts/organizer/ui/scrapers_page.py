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


class ScrapersPage:
    def __init__(self, page, win):
        self.page, self.win = page, win
        self.running = False; self._stop = False
        from tools import scrapers
        self.sc = scrapers
        tabs = tk.Frame(page); tabs.pack(fill="x", pady=(0, 8)); win._bg(tabs)
        self.parts, self.part_btns = {}, {}
        body = tk.Frame(page); body.pack(fill="x"); win._bg(body)
        for name, build in (("Games", self._games), ("Videos", self._videos), ("Music", self._music), ("Captions", self._captions)):
            b = T.Button(tabs, name, lambda n=name: self.show(n), kind="tab"); b.pack(side="left", padx=(0, 6)); self.part_btns[name] = b
            f = tk.Frame(body); win._bg(f); build(f); self.parts[name] = f
        self.status = T.Label(page, "", kind="small", anchor="w", justify="left")
        self.status.pack(fill="x", pady=(8, 0))
        self.bar = ttk.Progressbar(page, style="Load.Horizontal.TProgressbar", mode="determinate", maximum=100)
        self.bar.pack(fill="x", pady=(6, 4))
        self.search_box = T.Panel(page, pad=10, inner=True)          # Search By Hand opens here
        self.show("Games")

    # ------------------------------------------------------------ the three parts
    def show(self, name):
        self.part = name
        for n, f in self.parts.items():
            f.pack_forget(); self.part_btns[n].set_active(n == name)
        self.parts[name].pack(fill="x")
        self._close_search()

    def _row(self, parent, label):
        r = tk.Frame(parent); r.pack(fill="x", pady=3); self.win._bg(r)
        T.Label(r, label, kind="small", width=12, anchor="w").pack(side="left")
        return r

    def _buttons(self, parent, scan, search, extra=()):
        r = tk.Frame(parent); r.pack(fill="x", pady=(6, 0)); self.win._bg(r)
        btns = [T.Button(r, "START SCAN", scan, kind="go"), T.Button(r, "SEARCH BY HAND", search)]
        btns += [T.Button(r, text, fn, kind=kind) for text, fn, kind in extra]
        for b in btns: b.pack(side="left", padx=(0, 6))
        return btns

    def _games(self, f):
        r = self._row(f, "SOURCE:")
        T.Button(r, "LIBRETRO THUMBNAILS", lambda: None, kind="tab").pack(side="left", padx=(0, 6))
        self.r_libretro = r.winfo_children()[-1]; self.r_libretro.set_active(True)
        ss = T.Button(r, "SCREENSCRAPER", lambda: None, kind="tab"); ss.pack(side="left"); ss.set_enabled(False)
        r = self._row(f, "CONSOLES:")
        try: self.consoles = self.sc.consoles()
        except Exception: log.exception("the consoles"); self.consoles = []
        self.console_i = -1                                   # -1: all consoles
        self.all_btn = T.Button(r, "ALL CONSOLES", lambda: self._pick_console(-1), kind="tab"); self.all_btn.pack(side="left", padx=(0, 6))
        T.Button(r, "◄", lambda: self._step_console(-1)).pack(side="left")
        self.console_btn = T.Button(r, "", lambda: self._pick_console(max(0, self.console_i)), kind="tab", width=18); self.console_btn.pack(side="left", padx=4)
        T.Button(r, "►", lambda: self._step_console(1)).pack(side="left")
        self._pick_console(-1)
        self._buttons(f, self._scan_games, self._search_games,
                      (("CLEAR COVER ART", lambda: sheet.confirm(self.win, "CLEAR COVER ART", "Clear every game's cover art?", self._clear_games,
                                                                 yes="CLEAR COVER ART", danger=True), "danger"),))

    def _pick_console(self, i):
        self.console_i = i
        shown = self.consoles[max(0, i)] if self.consoles else ""
        self.console_btn.configure(text=self.sc.console_label(shown) if shown else "")
        self.all_btn.set_active(i < 0); self.console_btn.set_active(i >= 0)

    def _step_console(self, d):
        if self.consoles: self._pick_console((max(0, self.console_i) + d) % len(self.consoles))

    def _scope(self):
        return list(self.consoles) if self.console_i < 0 else [self.consoles[self.console_i]]

    def _folder_row(self, f, key):
        r = self._row(f, "FOLDER:")
        e = tk.Entry(r, width=10); T.style_text(e); e.insert(0, C.get(key, "") or "")
        T.Button(r, "Open…", lambda: self._choose(e, key)).pack(side="right")
        e.pack(side="left", fill="x", expand=True, padx=(0, 6))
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
            b = T.Button(r, text, lambda k=key: self._flip_source(k), kind="tab"); b.pack(side="left", padx=(0, 6))
            self.video_sources[key] = [bool(C.get("scrapers.video." + key, True)), b]; b.set_active(self.video_sources[key][0])
        self.video_e = self._folder_row(f, "scrapers.video_folder")
        self._buttons(f, self._scan_videos, self._search_videos)

    def _flip_source(self, key):
        on = not self.video_sources[key][0]
        if not on and not any(v[0] for k, v in self.video_sources.items() if k != key): return     # (one source stays on)
        self.video_sources[key][0] = on; self.video_sources[key][1].set_active(on); C.set("scrapers.video." + key, on)

    def _sources(self): return tuple(k for k, v in self.video_sources.items() if v[0])

    def _music(self, f):
        """owner 2026-12-09: "a scrap for cd cover art for those albums" (the CD player on Channel 03)"""
        r = self._row(f, "SOURCE:")
        b = T.Button(r, "MUSICBRAINZ", lambda: None, kind="tab"); b.pack(side="left"); b.set_active(True)
        self.music_e = self._folder_row(f, "scrapers.music_folder")
        self._buttons(f, self._scan_music, self._search_music)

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
        def progress(n, total): self._post(lambda: loadbar.fill(self.bar, 100.0 * n / total if total else 0))
        def go():
            try: result = work(progress, lambda: self._stop)
            except Exception as e:
                log.exception("Scrapers"); result = e
            def back():
                self.running = False; loadbar.stop(self.bar)
                if isinstance(result, Exception): self._say(str(result) or result.__class__.__name__)
                else: done(result)
            self._post(back)
        threading.Thread(target=go, name="scrapers", daemon=True).start()

    def _done_not(self, done, missed, extra=""):
        self._say(("%d DONE, %d NOT" % (done, missed)) + (" " + extra if extra else ""))

    def _scan_games(self):
        scope = self._scope()
        def done(r):
            self.unsure_games = r[2]; self._done_not(r[0], r[1])
        self._run(lambda p, s: self.sc.scan_games(scope, p, s), done)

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
        box = self.search_box; box.pack(fill="x", pady=(8, 0))
        if not items: self._say("NO MATCHES"); return
        st = {"i": 0, "items": list(items), "matches": [], "m": 0}
        left = tk.Frame(box); left.pack(side="left", fill="x", expand=True); self.win._bg(left, inner=True)
        pic = tk.Label(box, bd=0); pic.pack(side="right", padx=(10, 0)); self.win._bg(pic, inner=True)
        def row(text):
            r = tk.Frame(left); r.pack(fill="x", pady=3); self.win._bg(r, inner=True)
            T.Label(r, text, kind="small", inner=True, width=10, anchor="w").pack(side="left"); return r
        r = row(what)
        T.Button(r, "◄", lambda: step_item(-1)).pack(side="left")
        item_lbl = T.Label(r, "", inner=True, anchor="w"); item_lbl.pack(side="left", fill="x", expand=True, padx=6)
        T.Button(r, "►", lambda: step_item(1)).pack(side="left")
        r = row("SEARCH:")
        e = tk.Entry(r, width=10); T.style_text(e); e.pack(side="left", fill="x", expand=True, padx=(0, 6))
        T.Button(r, "SEARCH", lambda: do_search()).pack(side="left")
        e.bind("<Return>", lambda ev: do_search())
        r = row("MATCH:")
        T.Button(r, "◄", lambda: step_match(-1)).pack(side="left")
        match_btn = T.Button(r, "", lambda: use_match(), kind="tab"); match_btn.pack(side="left", fill="x", expand=True, padx=6)
        T.Button(r, "►", lambda: step_match(1)).pack(side="left")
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
