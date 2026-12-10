"""
app_window.py: the R.TV.E Media Organizer's window (navy panels, green frames, yellow titles: see theme.py).

    [ R.TV.E Media Organizer ]
    [ Organize ] [ Scrapers ] [ Settings ]                                                         [ Refresh ]
    the Organize page: the file explorer, the Rename / Convert / Sort / Clean up steps, and the Start bar

Work runs in background threads; whatever they need to show comes back through a queue the window reads every 30 ms.
"""
import os, time, queue, logging, threading, tkinter as tk
import config as C, logs, jobs, app_info
import theme as T, skin, context_menu, fit
import speed, clip

log = logs.get(__name__)

MIN_SIZE = (780, 560)            # the smallest the window goes: everything still fits


class AppWindow:
    def __init__(self, root):
        self.root, self.q, self.visible = root, queue.Queue(), False
        self.visible = True
        T.load_saved(); T.init_fonts(root, C.get("ui.text_scale", 1.0))
        speed.start()                                              # it watches the PC to decide how hard to work
        try: clip.keep(root); clip.durable(root)                     # your copied text stays put
        except Exception: log.exception("clipboard")
        try: context_menu.install(root)                                # right-click Cut / Copy / Paste / Select all everywhere
        except Exception: log.exception("right-click menus")
        root.title(app_info.TITLE); root.geometry(self._saved_geometry()); root.minsize(*MIN_SIZE)   # no smaller than everything fits
        root.configure(bg=T.PALETTE["bg"]); T.on_change(lambda: root.configure(bg=T.PALETTE["bg"]))
        root.attributes("-topmost", bool(C.get("ui.always_on_top")))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Configure>", self._window_moved, add="+")
        self._icon()
        import cursor; cursor.install(root)                      # the chrome arrow is the pointer everywhere that doesn't pick its own
        skin.install_wheel(root)                               # the mouse wheel scrolls whatever it's over

        outer = T.Panel(root, pad=14); outer.pack(fill="both", expand=True, padx=12, pady=12)
        head = tk.Frame(outer); head.pack(fill="x"); self._bg(head)
        ttl = T.Label(head, app_info.TITLE, kind="title"); ttl.pack(anchor="center")                # (centered, bigger)
        ttl.configure(font=T.f(26, "underline"))

        tabs = tk.Frame(outer); tabs.pack(fill="x", pady=(12, 8)); self._bg(tabs)
        self.tabs = tabs; self.pages, self.tab_buttons = {}, {}
        self.refresh_btn = T.Button(tabs, "Refresh", lambda: self.organize.refresh_all())                    # (lined up with the tabs, on the right; Organize only)
        self.refresh_btn.pack(side="right")
        body = tk.Frame(outer); body.pack(fill="both", expand=True); self._bg(body); self.body = body
        for name, build in (("Organize", self._organize_page), ("Scrapers", self._scrapers_page), ("Settings", self._settings_area)):
            b = T.Button(tabs, name, lambda n=name: self.show_page(n), kind="nav")
            b.pack(side="left", padx=(0, 8))
            self.tab_buttons[name] = b
            page = tk.Frame(body); self._bg(page); build(page); self.pages[name] = page
        self.show_page("Organize")
        from tools import gpu; gpu.start()                         # what the graphics cards can do, read in the background
        root.update_idletasks()                                    # a small window: rows wrap, text wraps, nothing runs off the edge
        fit.flow(outer)
        fit.wraps(outer)

        root.after(30, self._pump)
        root.after(2500, self._resume_jobs)
        if not C.EMBEDDED:
            import shortcut; shortcut.start()                        # its own desktop shortcut and icon (none inside the Retro TV Emulator: it opens from the tray)

    def note(self, text):
        """what the pages have to say about their work goes to the log (the pages show their own status lines)"""
        log.info("%s", " ".join(str(text).split())[:600])

    def _organize_page(self, page):
        import organize_page
        self.organize = organize_page.OrganizePage(page, self)

    def _scrapers_page(self, page):
        import scrapers_page
        self.scrapers = scrapers_page.ScrapersPage(page, self)

    def _pump(self):
        try:
            while True:
                kind, value = self.q.get_nowait()
                if kind == "call":
                    for fn in value: fn()
        except queue.Empty: pass
        self.root.after(30, self._pump)

    def _resume_jobs(self):
        """conversions that weren't finished when it last closed start again (finished files are kept, not redone)"""
        def go():
            try:
                from tools import convert
                started = convert.resume_pending()
            except Exception: log.exception("resuming conversions"); return
            if started: self.note("Carrying on with the conversions from last time: " + ", ".join(j.title for j in started[:3]))
        threading.Thread(target=go, name="resume jobs", daemon=True).start()

    def show_page(self, name):
        for n, p in self.pages.items():
            p.pack_forget()
            if n in self.tab_buttons: self.tab_buttons[n].set_active(n == name)
        self.pages[name].pack(fill="both", expand=True)
        try:
            if name == "Organize": self.refresh_btn.pack(side="right")
            else: self.refresh_btn.pack_forget()
        except (tk.TclError, AttributeError): pass

    def _settings_area(self, page):
        self._settings_page(page)

    def show(self):
        self.root.deiconify(); self.root.lift(); self.root.focus_force(); self.visible = True

    def _settings_page(self, page):
        holder = T.Panel(page, pad=0, inner=True); holder.pack(fill="both", expand=True)   # scrolls: it's a long page
        self._settings_holder = holder
        cv = tk.Canvas(holder, highlightthickness=0, bd=0); self._bg(cv, inner=True)
        sb = skin.scrollbar(holder, cv.yview); cv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y"); cv.pack(side="left", fill="both", expand=True)
        box = tk.Frame(cv); self._bg(box, inner=True); win = cv.create_window(0, 0, window=box, anchor="nw")
        box.bind("<Configure>", lambda e: (cv.configure(scrollregion=cv.bbox("all")), cv.yview_moveto(cv.yview()[0])))   # (never left scrolled past the end)
        cv.bind("<Configure>", lambda e: cv.itemconfigure(win, width=e.width)); skin.scroll_area(cv)
        def row(label):
            r = tk.Frame(box); r.pack(fill="x", pady=5, padx=12); self._bg(r, inner=True)
            T.Label(r, label, inner=True, width=20, anchor="w").pack(side="left"); return r
        r = row("Several at once")                         # tools/lanes.py: tried and measured on this computer, never guessed
        col = tk.Frame(r); col.pack(side="left", fill="x", expand=True); self._bg(col, inner=True)
        T.Label(col, "Converts more than one film at a time when this computer is faster for it: it tries one more, keeps it only "
                     "if the total speed really goes up, uses a second graphics card and the processor when they help, keeps the "
                     "computer from running flat out, and goes back to one when something else gets busy.", kind="muted", inner=True,
                wraplength=640, justify="left", anchor="w").pack(fill="x")
        btns = tk.Frame(col); btns.pack(fill="x", pady=(4, 0)); self._bg(btns, inner=True)
        self._par_btns = {}
        def pick_par(key):
            C.set("convert.parallel", key)
            for k, b in self._par_btns.items(): b.set_active(k == key)
        for key, text in (("auto", "Decide for this computer"), ("off", "One at a time")):
            b = T.Button(btns, text, lambda k=key: pick_par(k), kind="tab"); b.pack(side="left", padx=(0, 6)); self._par_btns[key] = b
        pick_par(C.get("convert.parallel", "auto") if C.get("convert.parallel", "auto") in ("auto", "off") else "auto")
        r = row("Theme")                                   # the colors: saved as you move a slider
        col = tk.Frame(r); col.pack(side="left", fill="x", expand=True); self._bg(col, inner=True)
        self._theme_page(col)


    def set_tabs(self, visible):
        """the tabs aren't shown while a sub-menu covers the page (they couldn't be clicked anyway)"""
        try:
            if visible and not self.tabs.winfo_manager(): self.tabs.pack(fill="x", pady=(12, 8), before=self.body)
            elif not visible and self.tabs.winfo_manager(): self.tabs.pack_forget()
        except tk.TclError: pass

    def _bg(self, w, inner=False):
        key = "panel2" if inner else "panel"; w.configure(bg=T.PALETTE[key]); T.on_change(lambda: w.configure(bg=T.PALETTE[key]))

    def _icon(self):
        """the window's corner, the taskbar and Alt+Tab (ui/assets/icon.png, organizer.ico on Windows)"""
        assets = C.bundled("ui", "assets")
        try:
            if os.name == "nt": self.root.iconbitmap(default=os.path.join(assets, "organizer.ico"))
            img = tk.PhotoImage(file=os.path.join(assets, "icon.png"))
            self.root.iconphoto(True, img); self._icon_img = img
        except tk.TclError as e: log.info("window icon: %s", e)

    def _theme_page(self, page):
        saved = T.load_saved()
        self.hue_b = tk.DoubleVar(value=saved.get("border_hue", 0.38)); self.hue_bg = tk.DoubleVar(value=saved.get("bg_hue", 0.62))
        self.opac = tk.DoubleVar(value=saved.get("opacity", 1.0))                      # (no slider any more: it stays as it was saved)
        for i, (label, var) in enumerate((("Frame color", self.hue_b), ("Background color", self.hue_bg))):       # a grid: the label (in the row) sits centered beside both sliders
            T.Label(page, label, inner=True, width=18, anchor="w").grid(row=i, column=0, sticky="w", pady=4)
            T.HueSlider(page, var, command=self._apply_theme, rainbow=True, inner=True).grid(row=i, column=1, sticky="w", pady=4)

    def _apply_theme(self):
        T.set_border_hue(self.hue_b.get(), notify=False); T.set_background_hue(self.hue_bg.get(), self.opac.get())
        try: self.root.after_cancel(self._theme_save)
        except Exception: pass
        self._theme_save = self.root.after(500, self._save_theme)                  # remembered as soon as you stop moving a slider

    def _save_theme(self):
        try: T.save(border_hue=self.hue_b.get(), bg_hue=self.hue_bg.get(), opacity=self.opac.get())
        except Exception: log.exception("couldn't save the colors")

    START_SIZE = "1270x760"

    def _saved_geometry(self):
        """the window as you left it (size and place), kept on screen; the first time, the starting size"""
        import re
        g = str(C.get("ui.window", "") or "")
        m = re.fullmatch(r"(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?", g)
        if not m: return self.START_SIZE
        w, h = max(MIN_SIZE[0], int(m.group(1))), max(MIN_SIZE[1], int(m.group(2)))
        try: sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        except tk.TclError: return f"{w}x{h}"
        w, h = min(w, sw), min(h, sh)
        if m.group(3) is None: return f"{w}x{h}"
        x, y = int(m.group(3)), int(m.group(4))
        if x < -50 or y < -10 or x > sw - 100 or y > sh - 100: return f"{w}x{h}"        # it would be off the screen now (another monitor gone): just the size
        return f"{w}x{h}+{x}+{y}"

    def _remember_window(self, force=False):
        """keep the window's size and place (a moment after you stop dragging it)"""
        try:
            if self.root.state() != "normal": return                      # (maximised / minimised: keep the last normal one)
            g = f"{self.root.winfo_width()}x{self.root.winfo_height()}+{self.root.winfo_x()}+{self.root.winfo_y()}"
            if g != C.get("ui.window", ""): C.set("ui.window", g)
        except tk.TclError: pass

    def _window_moved(self, e):
        if e.widget is not self.root: return
        if getattr(self, "_geo_job", None):
            try: self.root.after_cancel(self._geo_job)
            except tk.TclError: pass
        self._geo_job = self.root.after(600, self._remember_window)

    def close(self):
        """✕ closes the Organizer (conversions that aren't finished carry on next time)"""
        self.quit()

    def quit(self):
        """close everything; then make sure nothing is left running"""
        log.info("quitting")
        self._remember_window()
        try: self.organize._drag_end()                             # the column widths as they are now
        except Exception: log.debug("couldn't keep the column widths", exc_info=True)
        try: self.organize.flush_draft()                           # what's in the Changes column, not started: kept for next time
        except Exception: log.exception("keeping the changes")
        jobs.shutdown()                                            # unfinished conversions are kept for next time
        try: self.root.destroy()
        except tk.TclError: pass


def _open(path):
    import sys, subprocess
    if sys.platform == "win32": os.startfile(path)
    else: subprocess.Popen(["xdg-open", path])

def run():
    import instance
    root = tk.Tk(); w = AppWindow(root)
    root.report_callback_exception = lambda *exc: log.error("window error", exc_info=exc)   # errors go to the log, not nowhere
    def heartbeat():
        instance.beat[0] = time.time()
        if instance.show_wanted.is_set(): instance.show_wanted.clear(); w.show()
        if instance.quit_wanted.is_set(): w.quit(); return
        root.after(1000, heartbeat)
    heartbeat(); instance.watchdog()
    try: root.mainloop()
    finally:
        T.release_fonts(); logging.shutdown()
        os._exit(0)                                     # nothing may keep running in the background after it's closed
