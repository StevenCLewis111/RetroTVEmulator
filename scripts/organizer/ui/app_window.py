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
        T.apply_emulator_theme(notify=False); T.init_fonts(root, C.get("ui.text_scale", 1.0))
        speed.start()                                              # it watches the PC to decide how hard to work
        # WARNING: owner 2026-12-12: the covers kept before are gone through once, in the background, each kept smaller and each picture once.
        import threading
        def _share():
            try:
                from tools import scrapers; scrapers.keep_covers_small_once()
            except Exception: log.exception("sharing the covers")
        threading.Thread(target=_share, name="share-covers", daemon=True).start()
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
        T.follow_emulator_theme(root)                            # the Retro TV Emulator's colours, taken again when it saves them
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
        # WARNING: owner 2026-12-10: "remove settings tab all together and the several at once, it will be smart throttled by the retro tv app": how many films convert at once is the lanes' (tools/lanes.py) and the program's load level's choice, never a setting.
        for name, build in (("Organize", self._organize_page), ("Scrapers", self._scrapers_page)):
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

    def show(self):
        self.root.deiconify(); self.root.lift(); self.root.focus_force(); self.visible = True
        try:
            import sheet
            if sheet._stack: self.root.after(50, sheet._stack[-1]._grab)        # a box opened while it worked in the background takes the keys now it shows
        except Exception as _failed: logs.failed("app_window.show", _failed)

    def open_tab(self, wanted):
        """the page (and the Scrapers part) the program asked for: "Scrapers:Games", "Scrapers:Videos", "Scrapers:Music"; every tab stays open to use"""
        page, _sep, part = str(wanted or "").partition(":")
        if page not in self.pages: return
        self.show_page(page)
        if page == "Scrapers" and part in getattr(self.scrapers, "parts", {}): self.scrapers.show(part)
        log.info("opened on %s", wanted)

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
        """✕ hides the window: the Organizer keeps working in the background (a Scan or a Start carries on), and the tray's
        Media Organizer (or the program's OPEN SCRAPER) brings it back. The tray's Stop closes it for good (quit)."""
        # WARNING: owner 2026-12-11: "make it to where if i close the organizer it will run in the background using the tray."
        log.info("window closed: the Media Organizer keeps working in the background; the tray's Media Organizer opens it again")
        self._remember_window()
        try: self.organize._drag_end()                             # the column widths as they are now
        except Exception: log.debug("couldn't keep the column widths", exc_info=True)
        try: self.organize.flush_draft()                           # what's in the Changes column, not started: kept as it is
        except Exception: log.exception("keeping the changes")
        try: self.root.withdraw()
        except tk.TclError: pass
        self.visible = False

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
    # WARNING: owner 2026-12-12 ("the media organizer is popping up on start and when updated or closed. its in the background, unless manually opened it should stay in the background, close in the background"): a start in the background hides the window before it is built, so it never flashes up.
    hidden = bool(os.environ.pop("RTVE_ORGANIZER_HIDDEN", ""))
    root = tk.Tk()
    if hidden: root.withdraw()
    w = AppWindow(root)
    if hidden:
        root.withdraw(); w.visible = False
        log.info("started in the background to carry on unfinished work (the tray's Media Organizer shows the window)")
    root.report_callback_exception = lambda *exc: log.error("window error", exc_info=exc)   # errors go to the log, not nowhere
    def heartbeat():
        instance.beat[0] = time.time()
        if instance.show_wanted.is_set():
            instance.show_wanted.clear(); w.show()
            if instance.tab_wanted[0]: w.open_tab(instance.tab_wanted[0]); instance.tab_wanted[0] = ""
        if instance.quit_wanted.is_set(): w.quit(); return
        root.after(1000, heartbeat)
    if instance.tab_wanted[0]: w.open_tab(instance.tab_wanted[0]); instance.tab_wanted[0] = ""
    heartbeat(); instance.watchdog()
    try: root.mainloop()
    finally:
        T.release_fonts(); logging.shutdown()
        os._exit(0)                                     # nothing may keep running in the background after it's closed
