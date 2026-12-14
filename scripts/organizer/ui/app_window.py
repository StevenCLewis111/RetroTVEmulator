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

# WARNING: the smallest the window goes: everything still fits
MIN_SIZE = (780, 560)
try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_APP_WINDOW_*); they are used only when that module fails to import.
TOP_HOLD_MS = getattr(_gov, "ORGANIZER_APP_WINDOW_TOP_HOLD_MS", 400) if _gov is not None else 400


PAGE_TITLE = "Media Organizer and Scrapers"


class AppWindow:
    def __init__(self, root):
        self.root, self.q, self.visible = root, queue.Queue(), False
        self.visible = True
        T.apply_emulator_theme(notify=False); T.init_fonts(root, C.get("ui.text_scale", 1.0))
        # WARNING: it watches the PC to decide how hard to work
        speed.start()
        # WARNING: owner 2026-12-12: the covers kept before are gone through once, in the background, each kept smaller and each picture once.
        import threading
        def _share():
            try:
                from tools import scrapers; scrapers.keep_covers_small_once()
            except Exception: log.exception("sharing the covers")
        threading.Thread(target=_share, name="share-covers", daemon=True).start()
        # WARNING: your copied text stays put
        try: clip.keep(root); clip.durable(root)
        except Exception: log.exception("clipboard")
        # WARNING: right-click Cut / Copy / Paste / Select all everywhere
        try: context_menu.install(root)
        except Exception: log.exception("right-click menus")
        # WARNING: no smaller than everything fits
        root.title(app_info.TITLE); root.geometry(self._saved_geometry()); root.minsize(*MIN_SIZE)
        root.configure(bg=T.PALETTE["bg"]); T.on_change(lambda: root.configure(bg=T.PALETTE["bg"]))
        root.attributes("-topmost", bool(C.get("ui.always_on_top")))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Configure>", self._window_moved, add="+")
        self._icon()
        # WARNING: the chrome arrow is the pointer everywhere that doesn't pick its own
        import cursor; cursor.install(root)
        # WARNING: the Retro TV Emulator's colours, taken again when it saves them
        T.follow_emulator_theme(root)
        # WARNING: the mouse wheel scrolls whatever it's over
        skin.install_wheel(root)

        outer = T.Panel(root, pad=14); outer.pack(fill="both", expand=True, padx=12, pady=12)
        head = tk.Frame(outer); head.pack(fill="x"); self._bg(head)
        # WARNING: owner 2026-12-12: "change the name to just Media Organizer and Scrapers" ("just change the one title at the top of the organizer"): the window's own name (app_info.TITLE) is unchanged.
        # WARNING: centered, bigger
        ttl = T.Label(head, PAGE_TITLE, kind="title"); ttl.pack(anchor="center")
        ttl.configure(font=T.f(26, "underline"))

        tabs = tk.Frame(outer); tabs.pack(fill="x", pady=(12, 8)); self._bg(tabs)
        self.tabs = tabs; self.pages, self.tab_buttons = {}, {}
        # WARNING: lined up with the tabs, on the right; Organize only
        self.refresh_btn = T.Button(tabs, "Refresh", lambda: self.organize.refresh_all())
        self.refresh_btn.pack(side="right")
        # WARNING: owner 2026-12-12: "esc quits it but go ahead and add a close botton at the bottom right like every other menu has. this will be the same for the tray bc they are one pipeline menu. close will do the same for the windowed version as the X at the top right of the window"; "then move clear cover art to the bottom left".
        foot = tk.Frame(outer); foot.pack(side="bottom", fill="x", pady=(10, 0)); self._bg(foot)
        # WARNING: owner 2026-12-13: "make close button red"
        self.close_btn = T.Button(foot, "CLOSE", self.close, kind="danger"); self.close_btn.pack(side="right")
        # WARNING: a page's own bottom left button: CLEAR COVER ART
        self.foot_left = tk.Frame(foot); self.foot_left.pack(side="left"); self._bg(self.foot_left)
        body = tk.Frame(outer); body.pack(fill="both", expand=True); self._bg(body); self.body = body
        # WARNING: a box open inside it takes Esc first and stops it there
        root.bind("<Escape>", self._escape)
        self.menu_mode = self.fullscreen = False
        root.bind("<Map>", lambda e: e.widget is root and root.after(50, self._lock_frame), add="+")
        # WARNING: owner 2026-12-10: "remove settings tab all together and the several at once, it will be smart throttled by the retro tv app": how many films convert at once is the lanes' (tools/lanes.py) and the program's load level's choice, never a setting.
        for name, build in (("Organize", self._organize_page), ("Scrapers", self._scrapers_page)):
            b = T.Button(tabs, name, lambda n=name: self.show_page(n), kind="nav")
            b.pack(side="left", padx=(0, 8))
            self.tab_buttons[name] = b
            page = tk.Frame(body); self._bg(page); build(page); self.pages[name] = page
        self.show_page("Organize")
        # WARNING: what the graphics cards can do, read in the background
        from tools import gpu; gpu.start()
        # WARNING: a small window: rows wrap, text wraps, nothing runs off the edge
        root.update_idletasks()
        fit.flow(outer)
        fit.wraps(outer)

        root.after(30, self._pump)
        root.after(2500, self._resume_jobs)
        if not C.EMBEDDED:
            # WARNING: its own desktop shortcut and icon (none inside the Retro TV Emulator: it opens from the tray)
            import shortcut; shortcut.start()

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
        except queue.Empty:
            # WARNING: the normal end: nothing was waiting in the queue; it is looked at again on the next pass.
            pass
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
        except (tk.TclError, AttributeError):
            # WARNING: the normal end: the window or the part of it is already closed.
            pass
        # WARNING: CLEAR COVER ART shows at the bottom left on Scrapers' Games only
        try: self.scrapers.bottom_left(name == "Scrapers")
        except AttributeError as _failed: logs.failed("app_window.show_page", _failed)

    def place_for(self, wanted):
        """the program's OPEN SCRAPER opens it as a menu over the program ("...@menu=x,y,w,h": borderless, over the program's own window, which plays on behind it); the tray opens it as its window"""
        # WARNING: owner 2026-12-12: "so in app button makes it a menu and tray button makes it a window"; "that way you dont have to leave the app to use it if you have the app open but you can use it when its closed too".
        tab, _sep, rect = str(wanted or "").partition("@menu=")
        try: x, y, w, h = (int(v) for v in rect.split(",")) if rect else (None,) * 4
        except ValueError: log.warning("the program's window place could not be read (%r); opened as a window", rect); x = None
        try:
            if x is not None and w > 200 and h > 200:
                if self.fullscreen: self.go_fullscreen(False)
                if not self.menu_mode: self._remember_window()
                self.menu_mode = True
                self.root.overrideredirect(True); self.root.geometry("%dx%d+%d+%d" % (w, h, x, y)); self.root.attributes("-topmost", True)
                log.info("opened as the program's menu over its window (%dx%d at %d,%d)", w, h, x, y)
            elif self.menu_mode:
                self.menu_mode = False
                self.root.overrideredirect(False); self.root.geometry(self._saved_geometry()); self.root.attributes("-topmost", bool(C.get("ui.always_on_top")))
                self.root.after(50, self._lock_frame)
                log.info("opened as its own window")
        except tk.TclError as _failed: logs.failed("app_window.place_for", _failed)
        return tab

    def show(self):
        self.root.deiconify(); self.bring_to_front(); self.visible = True
        import instance; instance.showing[0] = True
        try:
            import sheet
            # WARNING: a box opened while it worked in the background takes the keys now it shows
            if sheet._stack: self.root.after(50, sheet._stack[-1]._grab)
        except Exception as _failed: logs.failed("app_window.show", _failed)

    def bring_to_front(self):
        """puts the window on top of every other window and gives it the keys; it is held on top for a moment only, then stays on top only when it is the program's menu or Always on top is set"""
        # WARNING: owner 2026-12-13 ("when i open the windowed version of the organizer it should pop up on top of everything and not hide behind everything"): Windows does not let a program in the background bring its own window forward with lift alone; held on top for TOP_HOLD_MS it comes up over every window, then it is an ordinary window again.
        try:
            self.root.lift(); self.root.attributes("-topmost", True); self.root.focus_force()
            self.root.after(TOP_HOLD_MS, self._top_as_set)
        except tk.TclError as _failed: logs.failed("app_window.bring_to_front", _failed)

    def _top_as_set(self):
        try: self.root.attributes("-topmost", bool(self.menu_mode or C.get("ui.always_on_top")))
        except tk.TclError as _failed: logs.failed("app_window._top_as_set", _failed)

    def open_tab(self, wanted):
        """the page (and the Scrapers part) the program asked for: "Scrapers:Games", "Scrapers:Videos", "Scrapers:Music"; every tab stays open to use"""
        page, _sep, part = str(wanted or "").partition("@menu=")[0].partition(":")
        if page not in self.pages: return
        self.show_page(page)
        if page == "Scrapers" and part in getattr(self.scrapers, "parts", {}): self.scrapers.show(part)
        log.info("opened on %s", wanted)

    def set_tabs(self, visible):
        """the tabs aren't shown while a sub-menu covers the page (they couldn't be clicked anyway)"""
        try:
            if visible and not self.tabs.winfo_manager(): self.tabs.pack(fill="x", pady=(12, 8), before=self.body)
            elif not visible and self.tabs.winfo_manager(): self.tabs.pack_forget()
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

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

    def _locked_size(self):
        """the window's one size, the Retro TV Emulator's own (window_shape.locked_size): worked out on the screen's real pixels, then put in this window's units (it does not follow Windows' screen scaling and the program does)"""
        # WARNING: owner 2026-12-12: "make the windowed version of the organizer to work the same way my app does. share/pipeline the locked size, how it full screens".
        import window_shape
        try: sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            return MIN_SIZE
        scale = 1.0
        if os.name == "nt":
            try:
                import ctypes
                scale = max(1.0, float(ctypes.windll.shcore.GetScaleFactorForDevice(0)) / 100.0)
            except (AttributeError, OSError) as _failed: logs.failed("app_window._locked_size", _failed)
        w, h = window_shape.locked_size(sw * scale, sh * scale, window_shape.aspect_of(sw, sh))
        return max(MIN_SIZE[0], int(round(w / scale))), max(MIN_SIZE[1], int(round(h / scale)))

    def _saved_geometry(self):
        """the window's locked size, where you left it (kept on screen); the first time, in the middle of the screen"""
        import re
        w, h = self._locked_size()
        m = re.fullmatch(r"(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?", str(C.get("ui.window", "") or ""))
        try: sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            return f"{w}x{h}"
        if not m or m.group(3) is None: return f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2)}"
        x, y = int(m.group(3)), int(m.group(4))
        # WARNING: off the screen now: another monitor gone
        if x < -50 or y < -10 or x > sw - 100 or y > sh - 100: return f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2)}"
        return f"{w}x{h}+{x}+{y}"

    def _lock_frame(self):
        """Windows: the window's edges no longer drag it bigger or smaller, and its maximize button stays (it makes it full screen), as the program's window"""
        if os.name != "nt": return
        try:
            import ctypes
            hwnd = int(self.root.wm_frame(), 16)
            style = ctypes.windll.user32.GetWindowLongW(hwnd, -16)
            # WARNING: WS_MAXIMIZEBOX, WS_MINIMIZEBOX on; WS_THICKFRAME off
            style = (style | 0x00010000 | 0x00020000) & ~0x00040000
            ctypes.windll.user32.SetWindowLongW(hwnd, -16, style)
            ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0004 | 0x0002 | 0x0001 | 0x0020)
        except (OSError, ValueError, tk.TclError) as _failed: logs.failed("app_window._lock_frame", _failed)

    def _state_changed(self, e=None):
        """the maximize button makes it full screen (as the program's window does)"""
        try:
            if not self.menu_mode and not self.fullscreen and self.root.state() == "zoomed": self.go_fullscreen(True)
        except tk.TclError as _failed: logs.failed("app_window._state_changed", _failed)

    def go_fullscreen(self, on):
        """full screen, or back to its locked size where it was"""
        try:
            if on:
                self.fullscreen = True
                self.root.state("normal"); self.root.attributes("-fullscreen", True)
                log.info("full screen (Esc: back to the window)")
            else:
                self.fullscreen = False
                self.root.attributes("-fullscreen", False); self.root.state("normal"); self.root.geometry(self._saved_geometry())
                self.root.after(50, self._lock_frame)
                log.info("back to the window")
        except tk.TclError as _failed: logs.failed("app_window.go_fullscreen", _failed)

    def _escape(self, e=None):
        """Esc: full screen goes back to the window; otherwise it closes (the program's menu, or the window)"""
        # WARNING: owner 2026-12-12: "esc button can just bring it to windowed version, it dont need the esc plus enter or a popup"
        if self.fullscreen: self.go_fullscreen(False)
        else: self.close()

    def _remember_window(self, force=False):
        """keep the window's place (a moment after you stop dragging it; its size is locked); never the program's menu place or full screen"""
        if getattr(self, "menu_mode", False) or getattr(self, "fullscreen", False): return
        try:
            # WARNING: maximised / minimised: keep the last normal one
            if self.root.state() != "normal": return
            g = f"{self.root.winfo_width()}x{self.root.winfo_height()}+{self.root.winfo_x()}+{self.root.winfo_y()}"
            if g != C.get("ui.window", ""): C.set("ui.window", g)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def _window_moved(self, e):
        if e.widget is not self.root: return
        self._state_changed()
        if getattr(self, "_geo_job", None):
            try: self.root.after_cancel(self._geo_job)
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
        self._geo_job = self.root.after(600, self._remember_window)

    def close(self):
        """✕ hides the window: the Organizer keeps working in the background (a Scan or a Start carries on), and the tray's
        Media Organizer (or the program's OPEN SCRAPER) brings it back. The tray's Stop closes it for good (quit)."""
        # WARNING: owner 2026-12-11: "make it to where if i close the organizer it will run in the background using the tray."
        log.info("window closed: the Media Organizer keeps working in the background; the tray's Media Organizer opens it again")
        self._remember_window()
        # WARNING: the column widths as they are now
        try: self.organize._drag_end()
        except Exception: log.debug("couldn't keep the column widths", exc_info=True)
        # WARNING: what's in the Changes column, not started: kept as it is
        try: self.organize.flush_draft()
        except Exception: log.exception("keeping the changes")
        try: self.root.withdraw()
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass
        self.visible = False
        import instance; instance.showing[0] = False

    def quit(self):
        """close everything; then make sure nothing is left running"""
        log.info("quitting")
        self._remember_window()
        # WARNING: the column widths as they are now
        try: self.organize._drag_end()
        except Exception: log.debug("couldn't keep the column widths", exc_info=True)
        # WARNING: what's in the Changes column, not started: kept for next time
        try: self.organize.flush_draft()
        except Exception: log.exception("keeping the changes")
        # WARNING: unfinished conversions are kept for next time
        jobs.shutdown()
        try: self.root.destroy()
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass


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
    # WARNING: errors go to the log, not nowhere
    root.report_callback_exception = lambda *exc: log.error("window error", exc_info=exc)
    def heartbeat():
        instance.beat[0] = time.time()
        if instance.show_wanted.is_set():
            instance.show_wanted.clear(); w.place_for(instance.tab_wanted[0]); w.show()
            if instance.tab_wanted[0]: w.open_tab(instance.tab_wanted[0]); instance.tab_wanted[0] = ""
        if instance.quit_wanted.is_set(): w.quit(); return
        root.after(1000, heartbeat)
    if instance.tab_wanted[0]: w.place_for(instance.tab_wanted[0]); w.open_tab(instance.tab_wanted[0]); instance.tab_wanted[0] = ""
    instance.showing[0] = not hidden
    if not hidden: root.after(200, w.bring_to_front)
    heartbeat(); instance.watchdog()
    try: root.mainloop()
    finally:
        T.release_fonts(); logging.shutdown()
        # WARNING: nothing may keep running in the background after it's closed
        os._exit(0)
