"""
sheet.py: pop-ups drawn inside her window (no title bar, no separate window): a panel over a dimmed backdrop.
Everything that used to open its own window or a Windows dialog uses these.

    sheet.confirm(win, "Delete this file?", "Delete it for good?", on_yes, yes="Delete")
    sheet.info(win, "Her 3D model", "That file isn't a 3D model.")
    sheet.ask_text(win, "New folder", "Name:", on_done, initial="")
    sheet.choose_folder(win, "Where should it go?", on_done, start="F:\\Videos")
    sheet.choose_files(win, "Pick the Organizer zip", on_done, patterns=("*.zip",), multiple=False, start=...)
    sheet.pick_color(win, "Hair color", "#aa3344", on_done)
    s = sheet.Sheet(win, "Pick one", big=True); s.body (a frame to fill); s.buttons (a row, right to left); s.close()

on_done gets the answer (None when cancelled). Esc or Cancel closes. While a sheet is open the rest of her window waits.
"""
import os, fnmatch, string, tkinter as tk
from tkinter import ttk
import theme as T, skin, logs

_stack = []

class Sheet:
    def __init__(self, win, title, big=False, width=560, on_close=None, scroll=False, inline=False):
        self.win, self.root, self.on_close, self.big, self.scroll = win, win.root, on_close, big, scroll
        # WARNING: a sub-menu: fills the page inside the window's own border
        self.inline = bool(inline and getattr(win, "body", None) is not None)
        # WARNING: owner 2026-12-12 ("the media organizer is popping up on start and when updated or closed. its in the background, unless manually opened it should stay in the background, close in the background"): a box (a question, a "done" note) opened while the Organizer works in the background waits inside the hidden window until it is opened; only a minimized window is brought back for it.
        try:
            if self.root.state() == "iconic" and getattr(win, "visible", True): win.show()
        except (tk.TclError, AttributeError) as _failed: logs.failed("sheet.Sheet", _failed)
        P = T.PALETTE
        # WARNING: a shadow under the panel (her window stays visible)
        self.shade = tk.Frame(self.root, bg="#05070c")
        self.frame = tk.Frame(self.root, bg=P["panel"], highlightthickness=0 if self.inline else 2, highlightbackground=P["border"], highlightcolor=P["border"])
        inner = tk.Frame(self.frame, bg=P["panel"]); inner.pack(fill="both", expand=True, padx=18, pady=14)
        # WARNING: a sub-menu's title is centered, like the page's
        self.title = T.Label(inner, title, kind="title"); self.title.pack(anchor="center" if self.inline else "w")
        if self.inline: self.title.configure(font=T.f(24, "underline"))
        self.buttons = tk.Frame(inner, bg=P["panel"]); self.buttons.pack(side="bottom", fill="x", pady=(12, 0))
        # WARNING: tall content scrolls instead of running off the window
        if scroll:
            holder = tk.Frame(inner, bg=P["panel"]); holder.pack(fill="both", expand=True, pady=(8, 0))
            self._cv = tk.Canvas(holder, bg=P["panel"], highlightthickness=0, bd=0, height=100)
            sb = skin.scrollbar(holder, self._cv.yview); self._cv.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y"); self._cv.pack(side="left", fill="both", expand=True)
            self.body = tk.Frame(self._cv, bg=P["panel"]); wid = self._cv.create_window((0, 0), window=self.body, anchor="nw")
            self.body.bind("<Configure>", lambda e: self._cv.configure(scrollregion=self._cv.bbox("all")))
            self._cv.bind("<Configure>", lambda e: self._cv.itemconfigure(wid, width=e.width))
            skin.scroll_area(self._cv)
        else: self.body = tk.Frame(inner, bg=P["panel"]); self.body.pack(fill="both", expand=True, pady=(8, 0))
        if self.inline:
            self.frame.place(in_=win.body, x=0, y=0, relwidth=1, relheight=1)
            # WARNING: the tabs can't be clicked now, so they're not shown
            getattr(win, "set_tabs", lambda v: None)(False)
        elif big: self.frame.place(relx=0.5, rely=0.5, anchor="center", relwidth=0.86, relheight=0.84)
        else: self.root.after_idle(self._fit); self.frame.place(relx=0.5, rely=0.45, anchor="center", width=width)
        self.frame.bind("<Configure>", lambda e: self._shadow(), add="+")
        self.width = width
        # WARNING: break: Esc closes this box only, not the Organizer behind it
        for w in (self.shade, self.frame): w.bind("<Escape>", lambda e: (self.close(), "break")[1])
        if _stack:
            try: _stack[-1].frame.grab_release()
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
        _stack.append(self)
        self.root.after(30, self._grab)
        try: self.root.bell() if False else None
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def _shadow(self):
        """a dark edge just below and right of the panel, so it reads as lying on top of her window"""
        # WARNING: no shadow: it shares the window's border
        if self.inline: return
        try:
            f = self.frame
            self.shade.place(x=f.winfo_x() + 8, y=f.winfo_y() + 8, width=f.winfo_width(), height=f.winfo_height())
            self.shade.lower(f)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def _fit(self):
        if self.inline: return
        try:
            self.frame.update_idletasks()
            rw, rh = self.root.winfo_width(), self.root.winfo_height()
            # WARNING: the list is as tall as its rows, up to what the window has room for
            if self.scroll:
                chrome = self.frame.winfo_reqheight() - self._cv.winfo_reqheight()
                room = max(200, rh - 40) - chrome
                self._cv.configure(height=max(100, min(self.body.winfo_reqheight(), room))); self.frame.update_idletasks()
            want_w = min(max(self.width, self.frame.winfo_reqwidth()), max(300, rw - 40))
            want_h = min(self.frame.winfo_reqheight(), max(200, rh - 40))
            self.frame.place_configure(width=want_w, height=want_h)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def _grab(self):
        try:
            self.shade.lift(); self.frame.lift(); self._shadow(); self.frame.grab_set(); self.frame.focus_set()
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def add_button(self, text, command, kind="button"):
        b = T.Button(self.buttons, text, command, kind=kind); b.pack(side="right", padx=(8, 0)); return b

    def close(self, *_):
        if self not in _stack: return
        _stack.remove(self)
        if self.inline and not any(s.inline for s in _stack): getattr(self.win, "set_tabs", lambda v: None)(True)
        for w in (self.frame, self.shade):
            try: w.destroy()
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
        if _stack: self.root.after(10, _stack[-1]._grab)
        if self.on_close:
            cb, self.on_close = self.on_close, None
            cb()



# WARNING: ---------------------------------------------------------------- the simple ones
def confirm(win, title, text, on_yes, yes="Yes", no="Cancel", danger=False, on_no=None, inline=False):
    s = Sheet(win, title, width=520, on_close=on_no, inline=inline)
    if inline: T.Label(s.body, text, kind="text", justify="center", wraplength=640).pack(pady=(30, 0))
    else: T.Label(s.body, text, kind="text", justify="left", wraplength=480).pack(anchor="w")
    def ok(): s.on_close = None; s.close(); on_yes()
    s.add_button(yes, ok, kind="danger" if danger else "go"); s.add_button(no, s.close)
    s.frame.bind("<Return>", lambda e: ok())
    return s

def yes_no(win, title, on_yes, on_no=None):
    """the Retro TV Emulator's own Yes / No popup: its question as the title, YES (green) on the left and NO (red) on the right"""
    # WARNING: owner 2026-12-10: "add our standard, yes/no are you sure pop up from retro tv emulator" (ui.draw_popup_yes_no: YES in the Yes green, NO in the Close red; "ARE YOU SURE?" is its title for a question with none of its own).
    s = Sheet(win, title, width=420, on_close=on_no)
    def ok(): s.on_close = None; s.close(); on_yes()
    # WARNING: buttons pack from the right: NO right, YES left of it
    s.add_button("NO", s.close, kind="danger"); s.add_button("YES", ok, kind="go")
    s.frame.bind("<Return>", lambda e: ok())
    return s

def info(win, title, text, ok="OK", on_close=None):
    s = Sheet(win, title, width=520, on_close=on_close)
    T.Label(s.body, text, kind="text", justify="left", wraplength=480).pack(anchor="w")
    s.add_button(ok, s.close, kind="go")
    s.frame.bind("<Return>", lambda e: s.close())
    return s

def ask_text(win, title, prompt, on_done, initial="", ok="OK"):
    s = Sheet(win, title, width=520, on_close=lambda: on_done(None))
    T.Label(s.body, prompt, kind="text", justify="left", wraplength=480).pack(anchor="w", pady=(0, 6))
    e = tk.Entry(s.body, width=50); T.style_text(e); e.pack(fill="x"); e.insert(0, initial); e.select_range(0, "end")
    def go(*_):
        v = e.get().strip(); s.on_close = None; s.close(); on_done(v or None)
    e.bind("<Return>", go); e.bind("<Escape>", lambda ev: (s.close(), "break")[1])
    s.add_button(ok, go, kind="go"); s.add_button("Cancel", s.close)
    s.root.after(60, e.focus_set)
    return s

# WARNING: ---------------------------------------------------------------- her own folder and file browser
def _drives():
    if os.name != "nt": return ["/"]
    return [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]

def _places():
    home = os.path.expanduser("~")
    out = [(n, os.path.join(home, n)) for n in ("Desktop", "Downloads", "Documents", "Videos", "Music", "Pictures")]
    return [(n, p) for n, p in out if os.path.isdir(p)]

def _hidden(name): return name.startswith((".", "$")) or name.lower() in ("system volume information", "recycler")

class Browser:
    """a folder tree (drives, your folders) with an address box; files too when picking files"""
    def __init__(self, win, title, on_done, start=None, files=False, patterns=("*",), multiple=False, ok="Choose", this_pc=False, gather=False):
        self.files, self.patterns, self.multiple, self.on_done = files, [p.lower() for p in patterns], multiple, on_done
        # WARNING: with gather: ADD keeps the folder shown, DONE answers every one kept
        self.gather, self.gathered = gather, []
        # WARNING: with this_pc: the This PC row above the drives, picked as "" (every drive)
        self.this_pc = None
        # WARNING: a sub-menu inside the window, like the other pages
        s = self.s = Sheet(win, title, big=True, on_close=lambda: on_done(None), inline=True)
        top = tk.Frame(s.body, bg=T.PALETTE["panel"]); top.pack(fill="x", pady=(0, 8))
        T.Button(top, "⬆ Up", self._up).pack(side="left")
        self.addr = tk.Entry(top); T.style_text(self.addr); self.addr.pack(side="left", fill="x", expand=True, padx=8)
        self.addr.bind("<Return>", lambda e: self.go_to(self.addr.get().strip().strip('"')))
        T.Button(top, "Go", lambda: self.go_to(self.addr.get().strip().strip('"'))).pack(side="left")
        quick = tk.Frame(s.body, bg=T.PALETTE["panel"]); quick.pack(fill="x", pady=(0, 8))
        for name, p in _places() + [(d, d) for d in _drives()]:
            T.Button(quick, name, lambda p=p: self.go_to(p), kind="tab").pack(side="left", padx=(0, 6))
        box = T.Panel(s.body, pad=0, inner=True); box.pack(fill="both", expand=True)
        self._style(); T.on_change(self._style)
        self.tree = ttk.Treeview(box, columns=("size",), style="Browse.Treeview", selectmode="extended" if multiple else "browse")
        self.tree.heading("#0", text="Name", anchor="w"); self.tree.heading("size", text="Size", anchor="w")
        self.tree.column("#0", width=520, stretch=True); self.tree.column("size", width=110, stretch=False)
        sb = skin.scrollbar(box, self.tree.yview); self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y"); self.tree.pack(side="left", fill="both", expand=True)
        try:
            import config as _C; here = _C.bundled("ui", "assets")
            # WARNING: owner 2026-12-12: the blue page, 64 x 64
            self._fi = skin.icon(os.path.join(here, "folder.png")); self._pi = skin.icon(os.path.join(here, "file.png"))
            # WARNING: owner 2026-12-12 ("these are the new icons. replace the orange cone icon for video files with the icon on the left and the music symbol is now for music files"): video.png (the clapper) for a video, music.png (the note) for music; media.png (the cone) is removed.
            self._vi, self._mi = skin.icon(os.path.join(here, "video.png")), skin.icon(os.path.join(here, "music.png"))
            # WARNING: (owner 2026-12-12 ("the disc to the left side can be used for optical drive CD or DVD or DVD and CD backup files like .iso"): disc.png for a disc image)
            self._di = skin.icon(os.path.join(here, "disc.png"))
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            self._fi = self._pi = self._vi = self._mi = self._di = None
        self.tree.bind("<<TreeviewOpen>>", self._open); self.tree.bind("<Double-1>", self._double)
        self.tree.bind("<<TreeviewSelect>>", self._picked)
        self.note = T.Label(s.buttons, "", kind="small"); self.note.pack(side="left")
        if gather:
            # WARNING: owner 2026-12-12: "make the file explorer for add folder work like this. it has the add button and done button like adding media. you can add multiple folders at once by clicking add and going to another folder and clicking add then hit done. it adds them from done".
            s.add_button("ADD", self._gather_add, kind="go"); s.add_button("DONE", self._gather_done, kind="go")
            self.tree.tag_configure("gathered", foreground=T.PALETTE["border"])
        else: s.add_button(ok, self._ok, kind="go")
        s.add_button("Cancel", s.close)
        if not files: s.add_button("New folder…", self._new_folder)
        self._paths = {}
        if this_pc:
            # WARNING: owner 2026-12-10 (the DVD and CD FOLDER): "if the folder for This PC is already picked. then they can change it/refine it and then change it back if needed": This PC stands for every drive.
            self.this_pc = self.tree.insert("", "end", text=" This PC", open=True, **({"image": self._fi} if self._fi else {}))
            self._paths[self.this_pc] = ""
        for d in _drives(): self._add(self.this_pc or "", d, d)
        if this_pc and not start:
            # WARNING: every drive picked: the chooser opens on This PC
            start = ""
        else:
            start = start if start and os.path.exists(start) else (_places()[0][1] if _places() else _drives()[0])
        s.root.after(50, lambda: self.go_to(start))

    def _style(self):
        """the same look as the Organize page's file list"""
        try:
            P = T.PALETTE; st = ttk.Style()
            st.configure("Browse.Treeview", background=P["panel2"], fieldbackground=P["panel2"], foreground=P["text"], rowheight=26, font=T.f(10), borderwidth=0)
            st.configure("Browse.Treeview.Heading", background=P["panel"], foreground=P["title"], font=T.f(10, "bold"), relief="flat")
            st.map("Browse.Treeview", background=[("selected", P["button_hi"])], foreground=[("selected", "#ffffff")])
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def _add(self, parent, path, label=None):
        held = any(os.path.normcase(g) == os.path.normcase(os.path.normpath(path)) for g in getattr(self, "gathered", ()))
        iid = self.tree.insert(parent, "end", text=" " + (label or os.path.basename(path.rstrip("\\/")) or path),
                               tags=("gathered",) if held else (), **({"image": self._fi} if self._fi else {}))
        self._paths[iid] = path
        try:
            if any(e.is_dir() or (self.files and self._match(e.name)) for e in os.scandir(path) if not _hidden(e.name)):
                self.tree.insert(iid, "end", text="…")
        except OSError as _caught:
            logs.failed("sheet._add: if any((e.is_dir() or (self.files and self._match(e.name)) for e in os", _caught)
        return iid

    def _match(self, name): return any(fnmatch.fnmatch(name.lower(), p) for p in self.patterns)

    def _fill(self, iid):
        path = self._paths.get(iid)
        if path is None or iid == self.this_pc or getattr(self.tree, "_filled_" + iid, False): return
        setattr(self.tree, "_filled_" + iid, True)
        self.tree.delete(*self.tree.get_children(iid))
        try: entries = sorted((e for e in os.scandir(path) if not _hidden(e.name)), key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError as _caught:
            logs.failed("sheet._fill: entries = sorted((e for e in os.scandir(path) if not _hidden(e.name)),", _caught)
            return
        for e in entries:
            if e.is_dir(): self._add(iid, e.path)
            elif self.files and self._match(e.name):
                ext = os.path.splitext(e.name)[1].lower()
                img = (self._vi if ext in (".mkv", ".mp4", ".avi", ".mov", ".m4v") else self._mi if ext in (".mp3", ".flac", ".m4a", ".wav")
                       else self._di if ext in (".iso", ".img", ".bin", ".cue", ".nrg", ".mdf", ".mds") else self._pi)
                try: size = e.stat().st_size
                except OSError as _caught:
                    logs.failed("sheet._fill: size = e.stat().st_size", _caught)
                    size = 0
                f = self.tree.insert(iid, "end", text=" " + e.name, values=(_size(size),), **({"image": img} if img else {}))
                self._paths[f] = e.path

    def _open(self, e=None): self._fill(self.tree.focus())

    def go_to(self, path):
        """open the tree down to this folder and select it"""
        if not path and self.this_pc:
            self.tree.selection_set(self.this_pc); self.tree.focus(self.this_pc); self.tree.see(self.this_pc)
            self.addr.delete(0, "end"); return
        if not path or not os.path.exists(path): self.note.configure(text="That folder isn't there."); return
        path = os.path.normpath(path)
        drive = next((iid for iid, p in self._paths.items() if self.tree.parent(iid) == (self.this_pc or "") and iid != self.this_pc and
                      os.path.normcase(path).startswith(os.path.normcase(p.rstrip("\\/")))), None)
        if drive is None: return
        node, cur = drive, self._paths[drive]
        rest = os.path.relpath(path, cur) if os.path.normcase(path) != os.path.normcase(cur) else "."
        for part in ([] if rest == "." else rest.split(os.sep)):
            self._fill(node); self.tree.item(node, open=True)
            nxt = next((k for k in self.tree.get_children(node) if os.path.basename(self._paths.get(k, "")).lower() == part.lower()), None)
            if not nxt: break
            node = nxt
        self._fill(node); self.tree.item(node, open=True)
        self.tree.selection_set(node); self.tree.focus(node); self.tree.see(node)
        self.addr.delete(0, "end"); self.addr.insert(0, self._paths[node])

    def _picked(self, e=None):
        sel = self.tree.selection()
        if sel and sel[0] in self._paths:
            self.addr.delete(0, "end"); self.addr.insert(0, self._paths[sel[0]])

    def _double(self, e):
        iid = self.tree.identify_row(e.y)
        p = self._paths.get(iid)
        if p and os.path.isfile(p): self._ok()

    def _up(self):
        p = self.addr.get().strip()
        up = os.path.dirname(p.rstrip("\\/")) if p else ""
        if up and up != p: self.go_to(up)

    def _new_folder(self):
        base = self.addr.get().strip()
        if not os.path.isdir(base): return
        def made(name):
            if not name: return
            p = os.path.join(base, "".join(c for c in name if c not in '<>:"/\\|?*').strip())
            try: os.makedirs(p, exist_ok=True)
            except OSError as e: self.note.configure(text=str(e)); return
            sel = self.tree.selection()
            if sel: setattr(self.tree, "_filled_" + sel[0], False); self._fill(sel[0])
            self.go_to(p)
        ask_text(self.s.win, "New folder", f"A new folder inside\n{base}\n\nName:", made)

    def _gather_add(self):
        """ADD: the folder shown is kept for DONE (its row turns the theme colour, as added media does in the program); ADD on a kept one takes it back off"""
        p = self.addr.get().strip().strip('"')
        if not p or not os.path.isdir(p): self.note.configure(text="Pick a folder first."); return
        p = os.path.normpath(p)
        kept = next((g for g in self.gathered if os.path.normcase(g) == os.path.normcase(p)), None)
        if kept: self.gathered.remove(kept)
        else: self.gathered.append(p)
        for iid, path in self._paths.items():
            if path and os.path.normcase(os.path.normpath(path)) == os.path.normcase(p):
                try: self.tree.item(iid, tags=() if kept else ("gathered",))
                except tk.TclError:
                    # WARNING: the normal end: the window or the part of it is already closed.
                    pass

    def _gather_done(self):
        """DONE: every folder kept with ADD is answered at once (none: the chooser closes and nothing is added)"""
        picked = list(self.gathered)
        self.s.on_close = None; self.s.close(); self.on_done(picked)

    def _ok(self):
        if self.files:
            picks = [self._paths[i] for i in self.tree.selection() if i in self._paths and os.path.isfile(self._paths[i])]
            typed = self.addr.get().strip().strip('"')
            if not picks and os.path.isfile(typed): picks = [typed]
            if not picks: self.note.configure(text="Pick a file first."); return
            ans = picks if self.multiple else picks[0]
        else:
            ans = self.addr.get().strip().strip('"')
            if not ans and not (self.this_pc and self.this_pc in self.tree.selection()):
                self.note.configure(text="Pick a folder first."); return
        self.s.on_close = None; self.s.close(); self.on_done(ans)

def _size(n): return f"{n / 2**30:.1f} GB" if n >= 2**30 else f"{n / 2**20:.1f} MB" if n >= 2**20 else f"{n // 1024} KB"

def choose_folder(win, title, on_done, start=None, ok="Choose this folder", this_pc=False):
    """with this_pc, This PC sits above the drives and picking it answers "" (every drive)"""
    return Browser(win, title, on_done, start=start, ok=ok, this_pc=this_pc)

def choose_folders(win, title, on_done, start=None):
    """ADD keeps the folder shown, DONE answers the list of every folder kept ([] for none; None when closed with Cancel)"""
    return Browser(win, title, on_done, start=start, gather=True)

def choose_files(win, title, on_done, patterns=("*",), multiple=False, start=None, ok="Open"):
    return Browser(win, title, on_done, start=start, files=True, patterns=patterns, multiple=multiple, ok=ok)

# WARNING: ---------------------------------------------------------------- colors
SWATCHES = ["#000000", "#3b2a20", "#6b4226", "#a0522d", "#c68642", "#e0ac69", "#f1c27d", "#ffdbac", "#ffffff",
            "#7a0019", "#b00020", "#e53935", "#ff7043", "#ffb300", "#fdd835", "#c0ca33", "#43a047", "#00897b",
            "#00acc1", "#1e88e5", "#3949ab", "#5e35b1", "#8e24aa", "#d81b60", "#9e9e9e", "#607d8b", "#2b2b2b"]


# WARNING: ---------------------------------------------------------------- how she names things (Naming…)
