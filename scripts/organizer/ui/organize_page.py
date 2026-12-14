"""
organize_page.py: the Organize tab. Your folder, always open, like File Explorer, with what will happen next to each item.

    Folder: F:\\Videos\\Cartoons   [Open…] [Refresh]   [Scan] [New folder] [Undo last]          [Start]
    Convert what Retro TV can't play [on]   Size [Keep|1080p|720p|480p]   Sorted into [F:\\Videos]   Delete folder [F:\\Videos\\Delete]
    ┌ Name ───────────────────┬ Changes ─────────────────────────────────────┬ Resolution ┬ Length ┬ Size ┬ Type ┬ Note ┐
    │ ▸ 📁 Real Monsters      │ TV Shows\\Aaahh!!! Real Monsters              │            │        │      │Folder│ 26 items
    │     🎬 aarm_101.avi      │ …\\Aaahh!!! Real Monsters S01E01 - The Switch.mp4│ 480p    │ 11:02  │180 MB│ AVI  │ → mp4
    └─────────────────────────┴──────────────────────────────────────────────┴────────────┴────────┴──────┴──────┴──────┘

- Scan: her suggestions fill the Changes column (nothing moves).
- Double-click (or F2) any row to type what it will be: a new name, or a path inside the folder. Empty = leave it as it is.
- Rename one episode and she offers to rename the others the same way (each keeps its own S## and E##).
- Drag files or folders onto a folder. Right-click for Delete, Keep as is, Use her suggestion, Open in Explorer.
- Start: everything in the Changes column happens, with no more questions. Converting: convert, check the copy, delete the
  original, put the copy in its place. Undo last puts the last batch of moves back.
"""
import os, json, time, queue, threading, tkinter as tk
import logging
from tkinter import ttk
import config as C, logs, jobs
import theme as T, skin, sheet
import steps_panel as SP
import loadbar
import popup_menu as PM

log = logs.get(__name__)
ASSETS = C.bundled("ui", "assets")
# WARNING: (name, heading, width, narrowest, stretches): the stretchy ones give way so every column fits the window
CONVERT_CHOICES = (("off", "Off"), ("unplayable", "Only what can't play"), ("bigger", "Bigger than size"),
                   ("smaller", "Size or smaller"), ("all", "All"))

COLS = (("will", "Name Changes", 163, 150, True), ("res", "Resolution", 96, 96, False), ("res2", "Res. Changes", 105, 104, False),
        ("len", "Length", 65, 65, False), ("size", "Size", 76, 76, False), ("type", "Type", 92, 92, False),
        ("type2", "Type Changes", 156, 132, False), ("note", "Note", 107, 60, True))
try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_ORGANIZE_PAGE_*); they are used only when that module fails to import.
NAME_WIDTH = getattr(_gov, "ORGANIZER_ORGANIZE_PAGE_NAME_WIDTH", 330) if _gov is not None else 330

def _mix(a, b, t):
    """color a with a share t of color b ('#rrggbb')"""
    x, y = [tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (a, b)]
    return "#%02x%02x%02x" % tuple(int(p + (q - p) * t) for p, q in zip(x, y))

def _n(p): return os.path.normcase(os.path.normpath(p))

def natural(name):
    """File Explorer's order: numbers by their value (Episode 2 before Episode 10), letters without case"""
    import re
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", name.lower()) if t != ""]
def _size(n): return f"{n / 2**30:.1f} GB" if n >= 2**30 else f"{n / 2**20:.0f} MB" if n >= 2**20 else f"{max(1, n // 1024)} KB"
def _len(s):
    s = int(s or 0); h, m = divmod(s // 60, 60)
    return (f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m}:{s % 60:02d}") if s else ""
def _hidden(name): return name.startswith((".", "$")) or name.lower() in ("system volume information", "recycler", "desktop.ini", "thumbs.db")

# WARNING: the files a row shows with the disc picture
DISC_IMAGE_EXTS = (".iso", ".img", ".bin", ".cue", ".nrg", ".mdf", ".mds")

def _is_dvd_backup(path):
    """True when the folder is a DVD backup: it holds a VIDEO_TS folder (or is one)."""
    try:
        return os.path.basename(os.path.normpath(path)).upper() == "VIDEO_TS" or os.path.isdir(os.path.join(path, "VIDEO_TS"))
    except (OSError, ValueError) as _failed:
        logs.failed("organize_page._is_dvd_backup", _failed); return False

def _kind(path):
    from tools import media as M, tidy
    e = os.path.splitext(path)[1].lower()
    if e in M.VIDEO or e in {".vob", ".ogm", ".rmvb", ".3gp", ".mts"}: return "video"
    if e in tidy.MUSIC: return "audio"
    if e in M.SUBS: return "subtitles"
    return "file"

class OrganizePage:
    def __init__(self, page, win):
        self.page, self.win = page, win
        self.root_dir = ""
        # WARNING: normcase(src) -> new full path (files and folders)
        self.changes = {}
        # WARNING: the ones whose name you typed yourself (a correction stays yours)
        self._named = set()
        # WARNING: normcase(src) -> src as written
        self.src_of = {}
        # WARNING: normcase(src) -> her plan item (dest, convert, height, label, tags)
        self.plan = {}
        # WARNING: normcase(path) -> {"res", "len"}
        self.info = {}
        self._probe_q, self._editor, self._drag, self._busy = queue.Queue(), None, None, False
        self._icons = {}
        # WARNING: owner 2026-12-12 ("these are the new icons. replace the orange cone icon for video files with the icon on the left and the music symbol is now for music files"): video.png (the clapper) for a video, music.png (the note) for music; media.png (the cone) is removed.
        # WARNING: owner 2026-12-12 ("the disc to the left side can be used for optical drive CD or DVD or DVD and CD backup files like .iso"): disc.png for a disc image (DISC_IMAGE_EXTS).
        for k, f in (("folder", "folder.png"), ("video", "video.png"), ("music", "music.png"), ("disc", "disc.png"), ("file", "file.png")):
            self._icons[k] = skin.icon(os.path.join(ASSETS, f))
        o = C.get("organize") or {}
        # WARNING: ---- top bar
        # WARNING: the three places share one grid: names, boxes and right edges line up
        places = tk.Frame(page); places.pack(fill="x"); win._bg(places)
        places.grid_columnconfigure(1, weight=1)
        T.Label(places, "Folder:", kind="small", width=17, anchor="w").grid(row=0, column=0, sticky="w")
        # WARNING: the box stretches up to its buttons, whatever the width
        row0 = tk.Frame(places); row0._noflow = True; win._bg(row0); row0.grid(row=0, column=1, sticky="ew")
        # WARNING: Refresh sits up with the tabs
        T.Button(row0, "Open…", self._browse).pack(side="right")
        self.folder_e = tk.Entry(row0, width=10); T.style_text(self.folder_e); self.folder_e.pack(side="left", fill="x", expand=True, padx=(6, 6))
        row0.grid_configure(pady=(0, 0))
        self.folder_e.bind("<Return>", lambda e: self.open_folder(self.folder_e.get()))
        # WARNING: ---- the three steps: each has its own questions, and a step that is off does nothing
        st = o.get("steps") or {}
        self.steps = {"rename": bool(C.get("media.rename", False)), "convert": bool(st.get("convert", False)), "sort": bool(C.get("media.sort", False)),
                      "cleanup": bool(st.get("cleanup", False))}
        steprow = tk.Frame(page); steprow.pack(fill="x", pady=(8, 0)); win._bg(steprow)
        # WARNING: the green buttons sit at the right
        rights = tk.Frame(steprow); rights._noflow = True; rights.pack(side="right", anchor="n"); win._bg(rights)
        self.suggest_btn = T.Button(rights, "Scan", self.suggest, kind="go"); self.suggest_btn.pack(side="left", padx=(0, 6))
        self.do_btn = T.Button(rights, "Start", self.do_it, kind="go"); self.do_btn.pack(side="left")
        from flow import Flow
        # WARNING: the rest wrap onto a second line when the window is narrow
        flow = Flow(steprow); flow.pack(side="left", fill="x", expand=True); win._bg(flow)
        flow.add(T.Label(flow, "What to do:", kind="small"))
        self.step_btns = {}
        for k in SP.STEPS:
            b = T.Button(flow, "", lambda k=k: self._open_step(k), kind="tab"); flow.add(b); self.step_btns[k] = b
        flow.add(T.Button(flow, "Undo last", self._undo))
        self.step_flow = flow
        # WARNING: ---- the choices: one line that says what's set, and a panel that opens to change them
        # WARNING: not shown: no hint rows; the buttons say On / Off themselves
        sumrow = tk.Frame(page); win._bg(sumrow)
        self.summary = T.Label(sumrow, "", kind="small", anchor="w", justify="left", wraplength=1100)
        self.summary.pack(side="left", fill="x", expand=True)
        # WARNING: never shown: the Convert and Sort steps ask these
        self._hidden = tk.Frame(page)
        opts = tk.Frame(self._hidden); opts.pack(fill="x", pady=(0, 0)); win._bg(opts)
        T.Label(opts, "Convert", kind="small", width=8, anchor="w").pack(side="left")
        # WARNING: the one way: every video becomes the type, big ones shrink
        self.conv_which = "all"
        # WARNING: whether to convert at all is the Convert step's switch
        if self.conv_which == "off": self.conv_which = "unplayable"
        self._conv_btns = {}
        for v, text in CONVERT_CHOICES:
            b = T.Button(opts, text, lambda v=v: self._pick_conv(v), kind="tab"); b.pack(side="left", padx=(0, 4)); self._conv_btns[v] = b
        optsz = tk.Frame(self._hidden); optsz.pack(fill="x", pady=(6, 0)); win._bg(optsz)
        T.Label(optsz, "Size", kind="small", width=8, anchor="w").pack(side="left")
        self.size_v, self._size_btns = o.get("size", ""), {}
        for v, text in (("", "Keep"), ("1080p", "1080p"), ("720p", "720p"), ("480p", "480p")):
            b = T.Button(optsz, text, lambda v=v: self._pick_size(v), kind="tab"); b.pack(side="left", padx=(0, 4)); self._size_btns[v] = b
        self.conv_hint = T.Label(self._hidden, "", kind="small", anchor="w", justify="left", wraplength=900); self.conv_hint.pack(fill="x", pady=(2, 0))
        self._pick_size(self.size_v, save=False); self._pick_conv(self.conv_which, save=False)
        optsl = tk.Frame(self._hidden); optsl.pack(fill="x", pady=(6, 0)); win._bg(optsl)
        T.Label(optsl, "Where things go", kind="small").pack(side="left", padx=(0, 8))
        self.layout = o.get("layout", "in_place"); self._layout_btns = {}
        for v, text in (("in_place", "Keep each show where it is"), ("sorted", "Sort into TV Shows and Movies")):
            b = T.Button(optsl, text, lambda v=v: self._pick_layout(v), kind="tab"); b.pack(side="left", padx=(0, 4)); self._layout_btns[v] = b
        self._pick_layout(self.layout, save=False)
        # WARNING: these two live in the Sort settings now
        optsb = tk.Frame(self._hidden); win._bg(optsb)
        self.dups_v = tk.BooleanVar(value=o.get("duplicates", True))
        T.Label(optsb, "Move extra copies to the delete folder", kind="small").pack(side="left", padx=(0, 6))
        T.Toggle(optsb, self.dups_v, command=self._save_opts).pack(side="left", padx=(0, 20))
        # WARNING: kept for older saves: Sort asks about genres now
        self.genres_v = tk.BooleanVar(value=False)
        self.only_v = tk.BooleanVar(value=False)
        T.Label(optsb, "Only show changes", kind="small").pack(side="left", padx=(0, 6))
        T.Toggle(optsb, self.only_v, command=self.reload).pack(side="left")
        T.Label(places, "Delete folder:", kind="small", width=17, anchor="w").grid(row=1, column=0, sticky="w", pady=(6, 0))
        row1 = tk.Frame(places); row1._noflow = True; win._bg(row1); row1.grid(row=1, column=1, sticky="ew", pady=(6, 0))
        def pick_del():
            def got(d):
                if d: self.del_e.delete(0, "end"); self.del_e.insert(0, d); self._save_opts()
            sheet.choose_folder(self.win, "Where should deleted files go?", got, start=self.del_e.get() or self.root_dir or None)
        self.keep_v = tk.BooleanVar(value=bool((C.get("organize") or {}).get("keep_originals", False)))
        # WARNING: lines up with the Folder's Open…
        T.Button(row1, "Open…", pick_del).pack(side="right")
        # WARNING: on: converted originals go to the delete folder
        T.Toggle(row1, self.keep_v, command=self._save_opts).pack(side="right", padx=(8, 10))
        T.Label(row1, "Keep deleted files here", kind="small").pack(side="right", padx=(10, 0))
        self.del_e = tk.Entry(row1, width=10); T.style_text(self.del_e); self.del_e.pack(side="left", fill="x", expand=True, padx=(6, 6))
        saved = (o.get("delete_to") or "").strip()
        # WARNING: the Delete folder follows the folder you open, until you type another place
        self._del_auto = ""
        # WARNING: the old built-in default doesn't count as your choice
        if saved and _n(saved) != _n("F:\\Videos\\Delete"): self.del_e.insert(0, saved)
        # WARNING: where Sort puts things: the folder you opened
        self.lib_e = tk.Entry(self._hidden, width=30); self.lib_e.insert(0, o.get("library", ""))
        # WARNING: owner 2026-12-10: "remove the retro tv folder spot bc its linked to the project now": the Organizer opens only from the program's tray, which names the program's folder (RTVE_PROJECT, kept in retro_tv.project by main.py), so there is no folder to pick or to ask for.
        for e in (self.lib_e, self.del_e): e.bind("<FocusOut>", lambda ev: self._save_opts())
        # WARNING: only there while it has something to say
        self.status = T.Label(page, "", kind="small", anchor="w", justify="left", wraplength=1100)
        # WARNING: the message wraps to whatever width there is
        page.bind("<Configure>", lambda e: self.status.configure(wraplength=max(200, e.width - 20)), add="+")
        self.bar = ttk.Progressbar(page, style="Load.Horizontal.TProgressbar", mode="determinate", maximum=100)
        # WARNING: how far Scan / Start has got (all the files)
        self.bar.pack(fill="x", pady=(6, 4))
        # WARNING: ---- the tree
        box = T.Panel(page, pad=0, inner=True); box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=[c[0] for c in COLS], style="Organize.Treeview", selectmode="extended")
        # WARNING: row -> what's happening to it while Start runs
        self._run_state, self._run_now, self._run_pct, self._seen, self._run_iid, self._run_opened = {}, None, {}, set(), {}, set()
        # WARNING: click a heading to sort by it, like File Explorer
        self.sort_col, self.sort_rev = None, False
        self.tree.heading("#0", text="Name", anchor="w", command=lambda: self._heading_click("#0")); self.tree.column("#0", width=NAME_WIDTH, minwidth=40, stretch=False)
        for c, text, w, least, grows in COLS:
            # WARNING: each column keeps exactly the width you gave it: nothing else grows or shrinks to make room; the side slider takes the rest
            self.tree.heading(c, text=text, anchor="w", command=lambda c=c: self._heading_click(c)); self.tree.column(c, width=w, minwidth=40, stretch=False)
        sb = skin.scrollbar(box, self.tree.yview); self.tree.configure(yscrollcommand=sb.set)
        # WARNING: side to side, so every column fits
        hsb = skin.scrollbar(box, self.tree.xview, orient="horizontal")
        self.tree.configure(xscrollcommand=lambda a, b: (hsb.set(a, b), self._lines_soon()))
        # WARNING: the lines between the columns (the frame color)
        self._dividers = []
        # WARNING: the bottom slider stops before the side slider
        box.grid_rowconfigure(0, weight=1); box.grid_columnconfigure(0, weight=1)
        self.tree.grid(row=0, column=0, sticky="nsew"); sb.grid(row=0, column=1, sticky="ns"); hsb.grid(row=1, column=0, sticky="ew")
        self.hsb = hsb
        self.tree.bind("<<TreeviewOpen>>", self._opened)
        self.tree.bind("<Double-Button-1>", self._double)
        self.tree.bind("<F2>", lambda e: self.edit(self.tree.focus()))
        self.tree.bind("<Delete>", lambda e: self._to_delete(self.tree.selection()))
        self.tree.bind("<Button-3>", self._menu)
        self.tree.bind("<Key>", self._typed, add="+")
        self.tree.bind("<ButtonPress-1>", self._press, add="+")
        self.tree.bind("<B1-Motion>", self._motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self._release, add="+")
        self.tree.bind("<ButtonPress-1>", self._separator_grab, add="+")
        # WARNING: first in line, so a grab near a line is a resize, not a row click
        tag = f"ColumnEdges{id(self)}"
        self.tree.bindtags((tag,) + tuple(self.tree.bindtags()))
        self.tree.bind_class(tag, "<Motion>", self._edge_hover)
        self.tree.bind_class(tag, "<ButtonPress-1>", self._edge_press)
        self.tree.bind_class(tag, "<B1-Motion>", self._edge_move)
        self.tree.bind_class(tag, "<ButtonRelease-1>", self._edge_release)
        self.tree.bind("<ButtonRelease-1>", lambda e: self._drag_end() if getattr(self, "_widths_dirty", False) else None, add="+")
        # WARNING: owner 2026-12-10 ("i should be able to drag a file to a new folder ... make start no longer greyed out"): a column being resized is self._col_drag, a row being dragged onto a folder is self._drag; when they shared one name, letting go of a dragged file was taken for the end of a column resize and the move was never written into the Changes column.
        for ev in ("<Configure>", "<B1-Motion>", "<ButtonRelease-1>", "<<TreeviewOpen>>", "<<TreeviewClose>>"):
            self.tree.bind(ev, lambda e: self._lines_soon(), add="+")
        self.layout = "sorted" if self.steps["sort"] else "in_place"
        self._restore_widths()
        self._style(); T.on_change(self._style); self._refresh_steps(); self._save_opts()
        from tools import retro_tv_link
        retro_tv_link.start(lambda text: win.q.put(("call", (lambda: win.say("system", text),))))
        jobs.listeners.append(lambda j: win.q.put(("call", (lambda: self._job_ended(j),))))
        threading.Thread(target=self._prober, name="file info", daemon=True).start()
        if o.get("folder"): page.after(600, lambda: self.open_folder(o["folder"]))
        self._scanned = False; self._update_scan(); self._update_start()
        # WARNING: nothing is written down until last time's changes are back
        self._restoring = True
        page.after(1500, self._restore_draft)
        page.after(2200, self.carry_on_unfinished)

    # WARNING: ---------------------------------------------------------------- look
    def _style(self):
        s = ttk.Style()
        try: s.theme_use("clam")
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass
        P = T.PALETTE
        s.configure("Organize.Treeview", background=P["panel2"], fieldbackground=P["panel2"], foreground=P["text"], rowheight=26,
                    font=T.f(10), borderwidth=0)
        # WARNING: a lighter shade of the theme, so the headings stand out
        s.configure("Organize.Treeview.Heading", background=_mix(P["panel"], P["border"], 0.22), foreground=P["title"], font=T.f(10, "bold"), relief="flat")
        s.map("Organize.Treeview", background=[("selected", P["button_hi"])], foreground=[("selected", "#ffffff")])
        load_bar_style()
        for d in getattr(self, "_dividers", []): d.configure(bg=P["border"])
        self.tree.tag_configure("changed", foreground=P["title"])
        self.tree.tag_configure("inherited", foreground=P["border"])
        self.tree.tag_configure("deleted", foreground=P.get("danger_hi", "#e06060"))
        self.tree.tag_configure("plain", foreground=P["text"])
        # WARNING: a file that will be converted (new type)
        self.tree.tag_configure("convert", foreground=P.get("go_hi", P["title"]))
        # WARNING: the row being worked on / just finished
        self.tree.tag_configure("running", foreground=P.get("go_hi", P["title"]))
        self.tree.tag_configure("drop", background=P["button_hi"], foreground="#ffffff")

    def _lines_soon(self):
        if not getattr(self, "_lines_pending", False):
            self._lines_pending = True; self.tree.after(15, self._lines)

    def _lines(self):
        """a line down the file list between each pair of columns, in the frame color (it follows the theme), starting under the headings"""
        self._lines_pending = False
        self._fit_last()
        try:
            ids = ["#0"] + [c[0] for c in COLS]
            widths = [int(self.tree.column(c, "width")) for c in ids]
            total = max(1, sum(widths)); x0 = self.tree.xview()[0] * total
            head = getattr(self, "_head", 26)
            # WARNING: where the heading really ends (found by asking the list, so an empty list is right too)
            try:
                if self.tree.winfo_height() > 80:
                    y = 0
                    while y < 80 and self.tree.identify_region(6, y) != "heading": y += 1
                    if y < 40:
                        while y < 80 and self.tree.identify_region(6, y) == "heading": y += 1
                        if 10 < y < 80: head = self._head = y
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
            xs, acc = [], 0
            for w in widths[:-1]:
                acc += w; xs.append(int(acc - x0) + getattr(self, "_edge_pad", 0))
            # WARNING: where the list really draws its columns (it has a border of its own)
            try:
                row = self.tree.identify_row(head + 3) or next(iter(self.tree.get_children("")), "")
                real = [self.tree.bbox(row, c) for c in ids[:-1]] if row else []
                if real and all(real):
                    xs = [bb[0] + bb[2] for bb in real]
                    self._edge_pad = xs[0] - (int(widths[0] - x0))
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
            # WARNING: the last one is the line under the headings
            while len(self._dividers) < len(xs) + 1:
                k = len(self._dividers)
                d = tk.Frame(self.tree, bg=T.PALETTE["border"], width=1, bd=0, highlightthickness=0)
                # WARNING: a line between columns is the column's new end: drag it to resize
                if k < len(xs):
                    import cursor as _cur
                    try: d.configure(cursor=_cur.resize())
                    except tk.TclError: d.configure(cursor="sb_h_double_arrow")
                    d.bind("<ButtonPress-1>", lambda e, k=k: self._drag_start(k, e))
                    d.bind("<B1-Motion>", lambda e, k=k: self._drag_to(k, e))
                    d.bind("<ButtonRelease-1>", lambda e: self._drag_end())
                self._dividers.append(d)
            H = self.tree.winfo_height()
            under = self._dividers[len(xs)]
            if self.tree.winfo_width() > 1: under.place(x=2, y=max(2, head), width=max(1, self.tree.winfo_width() - 4), height=1); under.lift()
            for d, x in zip(self._dividers[:len(xs)], xs):
                # WARNING: through the headings too
                if 0 < x < self.tree.winfo_width() and H > 4: d.place(x=x - 1, y=2, width=1, height=H - 4)
                else: d.place_forget()
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def _fit_last(self):
        """the last column (Note) reaches the list's right edge, so the space past it is its own background and its words run on into it"""
        # WARNING: owner 2026-12-11: "the blue to the right of that text should just be background the text goes on top of not another column": the space past Note was a heading of its own that could be dragged once and then not again.
        try:
            last, least = COLS[-1][0], COLS[-1][2]
            others = sum(int(self.tree.column(c, "width")) for c in ["#0"] + [x[0] for x in COLS[:-1]])
            W = self.tree.winfo_width()
            if W <= 4: return
            want = max(least, W - 4 - getattr(self, "_edge_pad", 0) - others)
            if abs(int(self.tree.column(last, "width")) - want) > 1: self.tree.column(last, width=want, minwidth=min(want, 40), stretch=False)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    # WARNING: pixels either side of a line that count as "on" it
    GRAB = 7

    def _edge_at(self, x):
        """which column's right edge is within reach of x (None if none): the lines are only 1 pixel wide, so the zone around them is wider"""
        best = None
        for k, d in enumerate(self._dividers[:len(COLS)]):
            if not d.winfo_ismapped(): continue
            gap = abs(x - (d.winfo_x() + 0))
            if gap <= self.GRAB and (best is None or gap < best[0]): best = (gap, k)
        return None if best is None else best[1]

    def _edge_hover(self, e):
        if getattr(self, "_drag", None) or getattr(self, "_col_drag", None): return
        import cursor as _cur
        try: self.tree.configure(cursor=_cur.resize() if self._edge_at(e.x) is not None else "")
        except tk.TclError: self.tree.configure(cursor="sb_h_double_arrow" if self._edge_at(e.x) is not None else "")

    def _edge_press(self, e):
        k = self._edge_at(e.x)
        if k is None: return
        # WARNING: not a click on a row
        self._drag_start(k, e); return "break"

    def _edge_move(self, e):
        d = getattr(self, "_col_drag", None)
        if d: self._drag_to(d[0], e); return "break"

    def _edge_release(self, e):
        if getattr(self, "_col_drag", None): self._drag_end(); self.tree.configure(cursor=""); return "break"

    def _separator_grab(self, e):
        """grabbing a heading's own edge (close to the line) to resize: that column may now be any width, and stays where it's put
        (before, a column couldn't be made narrower than it started, so it sprang back). The last column's end is the list's edge: not dragged."""
        try:
            if self.tree.identify_region(e.x, e.y) != "separator": return
            col = self.tree.identify_column(e.x)
            cid = "#0" if col == "#0" else self.tree.cget("columns")[int(col[1:]) - 1]
            if cid == COLS[-1][0]: return "break"
            self.tree.column(cid, minwidth=40, stretch=False)
            self._widths_dirty = True
        except (tk.TclError, ValueError, IndexError):
            # WARNING: the normal end: the window or the part of it is already closed.
            pass

    def _drag_start(self, k, e):
        c = (["#0"] + [c[0] for c in COLS])[k]
        self._col_drag = (k, c, e.x_root, int(self.tree.column(c, "width")))

    def _drag_to(self, k, e):
        d = getattr(self, "_col_drag", None)
        if not d or d[0] != k: return
        _, c, x0, w0 = d
        w = max(40, w0 + e.x_root - x0)
        # WARNING: it stays where you put it, even when the window changes
        self.tree.column(c, width=w, minwidth=min(w, 40), stretch=False)
        self._lines()

    def _drag_end(self):
        self._col_drag = None; self._widths_dirty = False
        try: C.set("organize.col_widths", {c: int(self.tree.column(c, "width")) for c in ["#0"] + [x[0] for x in COLS]})
        except Exception: log.debug("couldn't save the column widths", exc_info=True)

    def _restore_widths(self):
        try: saved = C.get("organize.col_widths") or {}
        except Exception as _failed: logs.failed("organize_page.OrganizePage._restore_widths", _failed); saved = {}
        for c, w in saved.items():
            try: self.tree.column(c, width=int(w), minwidth=min(int(w), 40), stretch=False)
            except (tk.TclError, ValueError):
                # WARNING: the normal end: the window or the part of it is already closed.
                pass

    def _converting(self): return self.steps["convert"] and self.conv_which != "off"

    def _cv(self, it):
        """this plan item converts: the Convert step chose it, or you chose a type for it in the right-click menu"""
        return bool(it.get("convert") and (it.get("manual") or self._converting()))

    # WARNING: ---------------------------------------------------------------- the three steps
    def _get_choice(self, key):
        if key == "organize.convert_which": return self.conv_which
        if key == "organize.size": return self.size_v
        if key == "organize.duplicates": return self.dups_v.get()
        if key == "organize.only_changes": return self.only_v.get()
        # WARNING: owner 2026-12-11: "clean up is default off and all its settings are default leave it".
        if key.startswith("cleanup."): return C.get(key, False)
        return C.get(key)

    def _set_choice(self, key, v, quiet=False):
        if key == "organize.convert_which": self._pick_conv(v, save=not quiet)
        elif key == "organize.size": self._pick_size(v, save=not quiet)
        elif key == "organize.duplicates": self.dups_v.set(v); self._save_opts()
        elif key == "organize.only_changes": self.only_v.set(bool(v)); self.reload(); return
        else: C.set(key, v)
        self._summarize(); self._needs_scan()
        if self.plan and not quiet: self._say("A choice changed: press Scan again so the plan uses it.")

    def _is_on(self, step): return bool(self.steps[step])

    def _set_on(self, step, v):
        self.steps[step] = bool(v); self._needs_scan()
        if step == "rename": C.set("media.rename", bool(v))
        if step == "sort": C.set("media.sort", bool(v)); self.layout = "sorted" if v else "in_place"
        self._save_opts(); self._refresh_steps()

    def _refresh_steps(self):
        for k, b in self.step_btns.items():
            on = self.steps[k]
            b.configure(text=f"{SP.TITLES[k]}: {'on' if on else 'off'} ▸"); b.set_active(on)
        self._summarize()

    def _open_step(self, step):
        SP.step_sheet(self.win, step, self._get_choice, self._set_choice, self._is_on, self._set_on)

    def _summarize(self):
        if not hasattr(self, "summary"): return
        bits = []
        for k in SP.STEPS:
            bits.append(f"{SP.TITLES[k]}: " + (SP.describe(k, self._get_choice) if self.steps[k] else "off"))
        self.summary.configure(text=" · ".join(bits))

    def _pick_layout(self, v, save=True):
        """keep each show in its own folder (names made tidy around it), or sort everything into TV Shows\… and Movies\…"""
        self.layout = v
        for k, b in self._layout_btns.items(): b.set_active(k == v)
        if save: self._save_opts()

    def _pick_conv(self, v, save=True):
        self.conv_which = v
        for k, b in self._conv_btns.items(): b.set_active(k == v)
        self._conv_explain()
        if save:
            self._save_opts()
            if self.plan: self._say("Convert changed: press Scan again so the plan uses it.")

    def _conv_explain(self):
        size = self.size_v or "the size you pick"
        txt = {"off": "Nothing is converted: only names and places change.",
               "unplayable": "Only videos Retro TV can't play become mp4 (avi, mkv and the rest stay as they are).",
               "bigger": f"Only videos bigger than {size} are made {size}" + (" (pick a size below)." if not self.size_v else ".") + " Smaller ones stay as they are.",
               "smaller": f"Videos {size} or smaller become mp4; bigger ones are left alone" + (" (pick a size below)." if not self.size_v else "."),
               "all": "Every video becomes mp4" + (f"; bigger than {self.size_v} are made {self.size_v}" if self.size_v else "") + ". Nothing is made bigger.",
               }[self.conv_which]
        if hasattr(self, "conv_hint"): self.conv_hint.configure(text="   " + txt + "  Each copy is checked first; only then is the original deleted and the copy put in its place.")

    def _pick_size(self, v, save=True):
        self.size_v = v
        for k, b in self._size_btns.items(): b.set_active(k == v)
        if hasattr(self, "_conv_btns"): self._conv_explain()
        if save:
            self._save_opts(); self._needs_scan()
            if self.plan: self._say("Size changed: press Scan again so the plan uses it.")

    def _save_opts(self):
        self._summarize()
        C.set("organize", {"folder": self.root_dir, "convert_which": self.conv_which, "keep_originals": self.keep_v.get() if hasattr(self, "keep_v") else False,
                           "duplicates": self.dups_v.get() if hasattr(self, "dups_v") else True,
                           "size": self.size_v, "genres": self.genres_v.get() if hasattr(self, "genres_v") else False,
                           "library": self.lib_e.get().strip(),
                           "delete_to": "" if self.del_e.get().strip() == self._del_auto else self.del_e.get().strip(),
                           "layout": getattr(self, "layout", "in_place"), "steps": dict(getattr(self, "steps", {}))})

    def _restack(self):
        """the file's own bar, then the text line, then the big bar: a row with nothing in it isn't there at all"""
        if not hasattr(self, "bar"): return
        self.status.pack_forget()
        if self.status.cget("text"): self.status.pack(fill="x", pady=(0, 2), before=self.bar)

    def _say(self, text, pct=None):
        self.status.configure(text=text); self._restack()
        # WARNING: working, but nothing counted yet (none, or 0%): the bar cycles until there is
        searching = self._busy and not pct
        if hasattr(self, "bar"): loadbar.sweep(self.bar) if searching else loadbar.fill(self.bar, pct or 0)




    # WARNING: ---------------------------------------------------------------- the folder
    def _browse(self):
        sheet.choose_folder(self.win, "Pick the folder to organize", lambda d: d and self.open_folder(d), start=self.root_dir or None)

    def open_folder(self, d):
        d = os.path.normpath((d or "").strip().strip('"'))
        if not os.path.isdir(d): self._say(f"There's no folder at {d}."); return
        if _n(d) != _n(self.root_dir or "."): self.changes.clear(); self.plan.clear(); self.src_of.clear(); self._named.clear()
        self.root_dir = d; self._scanned = False
        self.folder_e.delete(0, "end"); self.folder_e.insert(0, d)
        # WARNING: made when something first goes there
        auto = os.path.join(d, "Delete")
        if not self.del_e.get().strip() or self.del_e.get().strip() == self._del_auto:
            self.del_e.delete(0, "end"); self.del_e.insert(0, auto); self._del_auto = auto
        if not self.lib_e.get().strip():
            # WARNING: sorted films and shows go inside the folder being tidied
            self.lib_e.insert(0, d)
        self._save_opts(); self.reload()

    def refresh_all(self):
        """Refresh: a clean start. Everything running stops, what you'd prepared goes, and the places are empty again. (Files already done stay done: nothing is undone and no original is touched.)"""
        busy = bool(getattr(self, "_job", None)) or self._busy
        text = ("Start again from nothing? " + ("The running task stops and its half-made copy is deleted (the original stays). " if busy else "")
                + "The changes you prepared, the Folder and Delete folder, and the Step switches are cleared. "
                "Files already moved or converted stay as they are.")
        sheet.confirm(self.win, "Refresh everything?", text, self._refresh_now, yes="Yes, refresh", no="No", danger=True, inline=True)

    def _refresh_now(self):
        from tools import tidy
        # WARNING: so its ending doesn't pop up a result
        j = getattr(self, "_job", None); self._job = None
        for job in jobs.recent(50):
            if job.status in ("waiting", "running"): jobs.cancel(job.id)
        try:
            p = json.load(open(tidy.pending_path(), encoding="utf-8")) if os.path.exists(tidy.pending_path()) else None
        except (OSError, ValueError) as _caught:
            logs.failed("organize_page._refresh_now: p = json.load(open(tidy.pending_path(), encoding='utf-8')) if os.path.", _caught)
            p = None
        if j and p:
            # WARNING: it stops between files; the copy being written is dropped
            jobs.wait(j, 8)
            tidy.discard_partials(p)
        tidy.clear_pending(); tidy.clear_draft()
        self._restoring = False
        self.changes.clear(); self.plan.clear(); self.src_of.clear(); self._named.clear(); OrganizePage.unknown = set(); self.info.clear()
        self._busy = False; self.root_dir = ""; self._del_auto = ""
        for e in (self.folder_e, self.del_e, self.lib_e): e.delete(0, "end")
        for k in self.steps: self.steps[k] = False
        C.set("media.rename", False); C.set("media.sort", False); self.layout = "in_place"
        self.tree.delete(*self.tree.get_children(""))
        self._scanned = False; self._update_scan(); self._update_start()
        self._save_opts(); self._refresh_steps()
        self._say("Refreshed. Pick a folder with Open… to begin.", 0)

    def reload(self):
        if not self.root_dir: return
        open_now = {i for i in self._all_nodes() if self.tree.item(i, "open")}
        self.tree.delete(*self.tree.get_children(""))
        if self.only_v.get(): self._fill_changes_only()
        else:
            self._fill("", self.root_dir)
            for p in sorted(open_now, key=len):
                if self.tree.exists(p): self.tree.item(p, open=True); self._fill_node(p)
        self._resort()
        self._count()

    def _all_nodes(self, parent=""):
        for c in self.tree.get_children(parent):
            yield c; yield from self._all_nodes(c)

    def _entries(self, folder):
        try:
            from tools import tidy
            with os.scandir(folder) as it: es = [e for e in it if not _hidden(e.name) or (e.is_dir() and e.name.lower() in tidy.METADATA_DIRS)]
        except OSError as e:
            log.info("can't list %s: %s", folder, e); return []
        # WARNING: folders first; 2 before 10, like File Explorer
        return sorted(es, key=lambda e: (not e.is_dir(), natural(e.name)))

    def _fill(self, parent, folder):
        for e in self._entries(folder): self._insert(parent, e.path, e.is_dir())

    def _insert(self, parent, path, is_dir, index="end"):
        if self.tree.exists(path): return path
        # WARNING: owner 2026-12-12 ("... video/music backup or disc in drive ..."): a DVD backup (a folder holding VIDEO_TS) has the disc, like a disc image.
        kind = ("disc" if is_dir and _is_dvd_backup(path) else "folder") if is_dir else "disc" if os.path.splitext(path)[1].lower() in DISC_IMAGE_EXTS else _kind(path)
        icon = self._icons["video" if kind == "video" else "music" if kind == "audio" else kind if kind in ("folder", "disc") else "file"]
        kw = {"image": icon} if icon else {}
        self.tree.insert(parent, index, iid=path, text="  " + os.path.basename(path), values=self._values(path, is_dir), **kw)
        self._tag(path)
        # WARNING: filled when opened
        if is_dir: self.tree.insert(path, "end", iid=path + "|dummy", text="")
        elif _kind(path) in ("video", "audio") and _n(path) not in self.info: self._probe_q.put(path)
        return path

    def _opened(self, e=None):
        self._fill_node(self.tree.focus())

    def _fill_node(self, iid):
        if not iid or not self.tree.exists(iid + "|dummy"): return
        self.tree.delete(iid + "|dummy"); self._fill(iid, iid)
        self._resort(iid)

    # WARNING: ---------------------------------------------------------------- sorting by a heading (folders stay first, as in File Explorer)
    def _heading_click(self, col):
        self.sort_col, self.sort_rev = (col, not self.sort_rev) if self.sort_col == col else (col, False)
        self.tree.heading("#0", text="Name" + self._arrow("#0"))
        for c, text, *_ in COLS: self.tree.heading(c, text=text + self._arrow(c))
        self._resort()

    def _arrow(self, col): return (" ▼" if self.sort_rev else " ▲") if self.sort_col == col else ""

    def _sort_value(self, iid, col):
        if col == "#0": return natural(os.path.basename(iid))
        v = self.tree.set(iid, col)
        if col == "size":
            try: return os.path.getsize(iid)
            except OSError as _caught:
                logs.failed("organize_page._sort_value: return os.path.getsize(iid)", _caught)
                return 0
        if col in ("res", "res2"):
            import re
            m = re.search(r"\d+", v or ""); return int(m.group(0)) if m else 0
        if col == "len":
            try: return sum(int(x) * 60 ** i for i, x in enumerate(reversed((v or "0").split(":"))))
            except ValueError:
                # WARNING: the normal end: the value is not a time.
                return 0
        return natural((v or "").lower())

    def _resort(self, parent=""):
        if not self.sort_col: return
        kids = [c for c in self.tree.get_children(parent) if not c.endswith("|dummy")]
        dirs = [c for c in kids if os.path.isdir(c)]; files = [c for c in kids if c not in dirs]
        def key(i):
            v = self._sort_value(i, self.sort_col)
            # WARNING: empty ones go last
            return (0, v) if v not in ("", 0) and not (isinstance(v, tuple) and not any(v)) else (1, v)
        for group in (dirs, files):
            group.sort(key=key, reverse=self.sort_rev)
        for n, iid in enumerate(dirs + files): self.tree.move(iid, parent, n)
        for d in dirs:
            if not self.tree.exists(d + "|dummy"): self._resort(d)

    def _fill_changes_only(self):
        """only what changes, inside the folders it's in now"""
        for key in sorted(set(self.changes) | {k for k, i in self.plan.items() if i.get("convert")}):
            src = self.src_of.get(key) or self.plan.get(key, {}).get("src")
            if not src or not os.path.exists(src): continue
            chain, d = [], os.path.dirname(src)
            while _n(d).startswith(_n(self.root_dir)) and _n(d) != _n(self.root_dir):
                chain.append(d); d = os.path.dirname(d)
            parent = ""
            for d in reversed(chain):
                if not self.tree.exists(d):
                    self.tree.insert(parent, "end", iid=d, text="  " + os.path.basename(d), open=True, values=self._values(d, True),
                                     **({"image": self._icons["folder"]} if self._icons["folder"] else {}))
                    self._tag(d)
                parent = d
            self._insert(parent, src, os.path.isdir(src))

    # WARNING: ---------------------------------------------------------------- what each row says
    def _values(self, path, is_dir):
        will, note = self._will_text(path), self._note(path, is_dir)
        if is_dir:
            try: n = sum(1 for e in os.scandir(path) if not _hidden(e.name))
            except OSError as _caught:
                logs.failed("organize_page._values: n = sum((1 for e in os.scandir(path) if not _hidden(e.name)))", _caught)
                n = 0
            under = _n(path) + os.sep
            k = sum(1 for key in self.plan if key.startswith(under) and self._conv(key))
            return (will, "", "", "", "", "Folder", "", note or (f"{n} item{'s' * (n != 1)}" + (f" · {k} to convert" if k else "")))
        try: size = _size(os.path.getsize(path))
        except OSError as _caught:
            logs.failed("organize_page._values: size = _size(os.path.getsize(path))", _caught)
            size = ""
        i = self.info.get(_n(path), {})
        cv = self._conv(path)
        # WARNING: what the resolution becomes
        res2 = f"{cv['height']}p" if cv and cv.get("height") else ""
        ext = os.path.splitext(path)[1].lstrip(".").upper() or "File"
        k = _kind(path)
        what = {"video": " video", "audio": " audio", "subtitles": " captions"}.get(k, "")
        # WARNING: what the type becomes
        type2 = (cv["convert"].upper() + what) if cv and cv.get("convert") else ""
        pct = self._run_pct.get(_n(path))
        # WARNING: being converted now: a load bar in this column
        if pct is not None:
            full = int(round(max(0.0, min(100.0, pct)) / 100 * 8))
            type2 = "▰" * full + "▱" * (8 - full) + f" {pct:.0f}%"
        return (will, i.get("res", ""), res2, i.get("len", ""), size, ext + what, type2, note)

    def dest_of(self, path):
        """where a file or folder ends up: its own change, or its folder's change carries it along (None: stays)"""
        key = _n(path)
        if key in self.changes: return self.changes[key], True
        d = os.path.dirname(path)
        while _n(d).startswith(_n(self.root_dir)) and len(d) > len(self.root_dir):
            if _n(d) in self.changes: return os.path.join(self.changes[_n(d)], os.path.relpath(path, d)), False
            d = os.path.dirname(d)
        return None, False

    def _final(self, path, dest):
        """the name it will finally have (a file that's converted gets the new type's extension)"""
        it = self.plan.get(_n(path))
        if dest and it and it.get("convert") and (it.get("height") or self._cv(it)):
            return os.path.splitext(dest)[0] + "." + it["convert"]
        return dest

    def _rel(self, p):
        dt = self.del_e.get().strip()
        if dt and _n(p).startswith(_n(dt)): return "→ Delete folder"
        for base in (self.lib_e.get().strip(), self.root_dir):
            if base and _n(p).startswith(_n(base) + os.sep): return os.path.relpath(p, base)
        return p

    def _conv(self, path):
        """her plan item when this file will be converted (a new type, and/or made smaller), else None"""
        it = self.plan.get(_n(path))
        if it and it.get("kind") not in ("junk", "dir") and (self._cv(it) or it.get("height")): return it
        return None

    def _conv_suffix(self, path, it):
        """'converted from .avi' / 'converted from .mkv, shrunk to 720p': what happens to the file, and to what"""
        was = os.path.splitext(path)[1].lower() or "its type"
        return f"(converted from {was}" + (f", shrunk to {it['height']}p" if it.get("height") else "") + ")"

    def _typed_text(self, path, final):
        """what's in the Changes box: just the name when it's renamed where it is; the folder path too only when it's moved"""
        if _n(os.path.dirname(final)) == _n(os.path.dirname(path)): return os.path.basename(final)
        return self._rel(final)

    def _will_text(self, path):
        live = self._run_state.get(_n(path))
        # WARNING: while it runs: what is happening to this row
        if live: return live
        dest, own = self.dest_of(path)
        cv = self._conv(path)
        # WARNING: not renamed or moved: say what the conversion makes
        if not dest:
            if cv and cv.get("convert"):
                return os.path.splitext(os.path.basename(path))[0] + "." + cv["convert"] + "   " + self._conv_suffix(path, cv)
            # WARNING: same type, made smaller
            if cv: return os.path.basename(path) + "   " + self._conv_suffix(path, cv)
            return ""
        final = self._final(path, dest)
        text = self._typed_text(path, final)
        return text + ("" if own else "   (with its folder)") + (("   " + self._conv_suffix(path, cv)) if cv else "")

    def _note(self, path, is_dir):
        it = self.plan.get(_n(path))
        bits = []
        if it and it.get("kind") == "junk": bits.append(it.get("label") or "leftover")
        elif it:
            if it.get("height"): bits.append(f"→ {it.get('convert') or 'same type'} · {it['height']}p")
            elif self._cv(it):
                from tools import retro_tv as RT
                bits.append(f"→ {it['convert']}" + (" (Retro TV can't play it)" if RT.needs_converting(path) else ""))
            if it.get("label") and _n(path) in self.changes and it.get("dest") and _n(self.changes[_n(path)]) == _n(it["dest"]): bits.append(it["label"])
        if _n(path) in self.unknown: bits.append("not sure what this is: type its name")
        return " · ".join(bits)

    unknown = set()

    def _tag(self, path):
        dest, own = self.dest_of(path)
        dt = self.del_e.get().strip()
        tag = ("running" if _n(path) in self._run_state else "deleted" if dest and dt and _n(dest).startswith(_n(dt)) else "changed" if own else "inherited" if dest else
               "convert" if self._conv(path) else "plain")
        self.tree.item(path, tags=(tag,))

    def _repaint(self, path=None):
        # WARNING: a normalised key from the running list -> the row's real path
        if path: path = self._run_iid.get(path, path)
        nodes = [path] if path else list(self._all_nodes())
        for p in nodes:
            if not p or p.endswith("|dummy") or not self.tree.exists(p): continue
            self.tree.item(p, values=self._values(p, os.path.isdir(p))); self._tag(p)
            # WARNING: its files follow it
            if path and os.path.isdir(p):
                for c in self._all_nodes(p):
                    if not c.endswith("|dummy"): self.tree.item(c, values=self._values(c, os.path.isdir(c))); self._tag(c)
        self._count()

    def _save_draft_soon(self):
        if getattr(self, "_draft_after", None): return
        def go():
            self._draft_after = None
            if not self.root_dir or getattr(self, "_job", None) or self._restoring: return
            from tools import tidy
            tidy.save_draft(self.root_dir, self.changes, self.plan, self.src_of)
        self._draft_after = self.page.after(800, go)

    def flush_draft(self):
        """closing: write the list down now, not in a moment"""
        if not self.root_dir or getattr(self, "_job", None) or self._restoring: return
        from tools import tidy
        tidy.save_draft(self.root_dir, self.changes, self.plan, self.src_of)

    def _restore_draft(self):
        """closed with changes in the Changes column that weren't started: they come back, exactly as they were"""
        from tools import tidy
        d = tidy.load_draft()
        if not d or getattr(self, "_job", None) or tidy.load_pending()[0] or not os.path.isdir(d.get("root") or ""): self._restoring = False; return
        self._restoring = True
        try:
            if _n(d["root"]) != _n(self.root_dir or "."): self.open_folder(d["root"])
            n = 0
            for k, v in (d.get("changes") or {}).items():
                src = (d.get("src_of") or {}).get(k) or k
                if os.path.exists(src): self.changes[k] = v; self.src_of[k] = src; n += 1
            for k, it in (d.get("plan") or {}).items():
                if os.path.exists(it.get("src") or ""): self.plan[k] = it; self.src_of[k] = it["src"]
            self.reload()
            if n: self.win.note(f"Your {n} change{'s' * (n != 1)} from last time (not started yet) are back in the Changes column.")
        finally: self._restoring = False

    def _update_scan(self):
        """Scan is greyed out once it has looked at this folder, until a choice that changes the plan is made, or Refresh"""
        self.suggest_btn.set_enabled(bool(self.root_dir) and not self._busy and not getattr(self, "_job", None) and not getattr(self, "_scanned", False))

    def _needs_scan(self):
        self._scanned = False; self._update_scan()

    def _update_start(self):
        """Start is greyed out until there is something prepared to start (a change, a move, a conversion) and nothing is running"""
        ready = bool(self.root_dir) and not self._busy and not getattr(self, "_job", None) and (
            bool(self.changes) or any(self._cv(i) or i.get("height") for i in self.plan.values()))
        self.do_btn.set_enabled(ready)

    def _count(self):
        self._save_draft_soon(); self._update_scan()
        moves = len(self.changes)
        conv = sum(1 for k, i in self.plan.items() if (self._cv(i)) or i.get("height"))
        self._update_start()
        if self._busy: return
        if moves or conv:
            self._say(f"{moves} change{'s' * (moves != 1)}" + (f", {conv} to convert" if conv else "") +
                      ". Change anything in the Changes column (double-click), then press Start.")

    # WARNING: ---------------------------------------------------------------- resolution and length, read in the background
    def _prober(self):
        from tools import convert as V, media as M
        while True:
            path = self._probe_q.get()
            # WARNING: the disk is Start's while it works
            while getattr(self, "_job", None): time.sleep(0.5)
            key = _n(path)
            if key in self.info: continue
            try:
                st = os.stat(path); ck = f"vinfo:{path.lower()}|{st.st_size}|{int(st.st_mtime)}"
                c = M.cache(); hit = c.get(ck)
                if hit is None:
                    i = V.probe(path)
                    hit = {"res": f"{i['height']}p" if i.get("height") else "", "len": _len(i.get("duration"))}
                    c[ck] = hit
                    if self._probe_q.empty(): M.save_cache()
            except Exception as e:
                log.debug("info %s: %s", path, e); hit = {"res": "", "len": ""}
            self.info[key] = hit
            self.win.q.put(("call", (lambda p=path: self.tree.exists(p) and self.tree.item(p, values=self._values(p, False)),)))
            time.sleep(0.01)

    # WARNING: ---------------------------------------------------------------- her suggestions
    def suggest(self):
        if not self.root_dir or self._busy: return
        if not any(self.steps.values()):
            self._say("Nothing is switched on. Click Rename, Convert or Sort above, answer its questions, then press Scan."); return
        from tools import tidy, convert as V
        conv = self._converting()
        o = dict(tidy.OPTIONS, genres=False, video_to_mp4=conv, music_to_mp3=conv,
                 convert_which=self.conv_which if conv else "off", duplicates=self.dups_v.get() and (self.steps["sort"] or self.steps["rename"]),
                 layout="sorted" if self.steps["sort"] else "in_place", rename=self.steps["rename"], sort=self.steps["sort"],
                 sort_movies=C.get("media.sort_movies"), sort_tv=C.get("media.sort_tv"), sort_music_genre=C.get("media.sort_music_genre"),
                 movie_folders=C.get("media.movie_folders"), video_to=C.get("media.video_to") or "mp4", music_to=C.get("media.music_to") or "mp3",
                 cleanup=({k: bool(C.get("cleanup." + k, False)) for k in ("images", "captions", "metadata", "text", "duplicates")} if self.steps["cleanup"] else None),
                 recycle=True, library=self.lib_e.get().strip() or self.root_dir,
                 height=V.height_of(self.size_v) if (self.size_v and conv) else None, delete_to=self.del_e.get().strip())
        self._busy = True; self.suggest_btn.set_enabled(False)
        log.info("suggest names: %s", self.root_dir)
        self._say("Looking at every video and song in the folder… (a big folder takes a few minutes; you can keep working)")
        root = self.root_dir
        # WARNING: owner 2026-12-11: "organizer scan buffer bar is laggy": every file's step (13114 videos, several threads) put its own line on the window's queue, so the bar showed steps long gone. Only the newest step is kept and the window shows it at most every ORGANIZER_PROGRESS_SHOW_MS.
        latest, every_ms = {}, _progress_show_ms()
        def show_latest():
            text, pct = latest.pop("step", (None, None))
            if text is not None: self._say(f"Looking… {pct:.0f}%  {text}", pct)
        def progress(text, pct):
            waiting = "step" in latest
            latest["step"] = (text, pct)
            if not waiting: self.win.q.put(("call", (lambda: self.page.after(every_ms, show_latest),)))
        def work():
            try: p = tidy.plan(root, o, progress); err = None
            except Exception as e: log.exception("suggest"); p, err = None, e
            self.win.q.put(("call", (lambda: self._got_plan(p, err),)))
        threading.Thread(target=work, name="suggest", daemon=True).start()

    def _got_plan(self, p, err):
        # WARNING: Scan stays grey until a choice changes
        self._busy = False; self._scanned = bool(p) and not err; self._update_scan()
        if err or not p: self._say(f"The suggestions didn't work: {err}"); self._count(); return
        log.info("suggestions ready: %d items, %d unknown", len(p["items"]), len(p["unknown"]))
        # WARNING: your own edits stay yours
        mine = {k for k in self.changes if k not in self.plan} | (self._named & set(self.changes))
        # WARNING: so do the types you picked for files
        manual = {k: v for k, v in self.plan.items() if v.get("manual")}
        self.plan.clear(); OrganizePage.unknown = {_n(u) for u in p["unknown"]}
        same = 0
        for it in p["items"]:
            key = _n(it["src"]); self.plan[key] = it; self.src_of[key] = it["src"]
            if key in mine: continue
            if it.get("kind") == "junk":
                self.changes[key] = self._delete_path(it["src"]); continue
            if it.get("dest") and _n(it["dest"]) != key: self.changes[key] = it["dest"]
            # WARNING: converted in place: not "already right"
            elif not (self._cv(it) or it.get("height")): same += 1
        for k, v in manual.items(): self.plan[k] = dict(self.plan[k], convert=v["convert"], manual=True) if k in self.plan else v
        self.reload()
        cleaned = sum(1 for it in p["items"] if it.get("cleanup"))
        # WARNING: owner 2026-12-11: "renaming is off. its still counting deleting clean up files as rename or move files. sorting and renaming is off. that should say 0. it already says next to it clean up and the same number."
        clean_keys = {_n(it["src"]) for it in p["items"] if it.get("cleanup")}
        n = sum(1 for k in self.changes if k not in clean_keys or k in mine)
        from tools import tidy
        self._convert_note = tidy.convert_note(p.get("convert_info")) if self._converting() else ""
        if self._convert_note: self.win.note(self._convert_note)
        ci = p.get("convert_info") or {}
        conv_n = ci.get("converting", 0) if self._converting() else 0
        kept = sum(1 for it in p["items"] if it.get("kept"))
        if kept:
            conv = sum(1 for it in p["items"] if it.get("kept") and it.get("convert"))
            self.win.note(f"{kept} file{'s' * (kept != 1)} keep their names (renaming is off or you left them alone)"
                         + (f"; {conv} will be converted and replace the original." if conv else "."))
        self._say(f"{n} rename or move suggestion{'s' * (n != 1)}" + (f", {cleaned} to clean up" if cleaned else "") + (f", {conv_n} to convert" if self._converting() else "") +
                  (f", {same} already right" if same else "") +
                  (f", {len(p['unknown'])} the Organizer couldn't name (type them yourself)" if p["unknown"] else "") +
                  (". " + self._convert_note if self._convert_note else ". Change anything in the Changes column (double-click), then press Start."))
        if p.get("report"): self.win.note("What's missing or worth knowing:\n" + "\n".join(p["report"])[:3000])



    # WARNING: ---------------------------------------------------------------- your edits
    def _double(self, e):
        iid = self.tree.identify_row(e.y)
        if not iid or iid.endswith("|dummy"): return
        # WARNING: double-click a folder's name opens it
        if os.path.isdir(iid) and self.tree.identify_column(e.x) == "#0": return
        self.edit(iid); return "break"

    def edit(self, iid, first=None, at=None):
        """the Changes box: click where you want to type, or select a row and just start typing. Enter or clicking away keeps it, Esc doesn't"""
        if not iid or iid.endswith("|dummy") or not self.tree.exists(iid): return
        if self._locked(): return
        self._close_editor()
        self.tree.see(iid); self.tree.update_idletasks()
        box = self.tree.bbox(iid, "will")
        if not box: return
        x, y, w, h = box
        dest, _ = self.dest_of(iid)
        was = self._typed_text(iid, self._final(iid, dest)) if dest else os.path.basename(iid)
        e = tk.Entry(self.tree, bd=1); T.style_text(e)
        e.place(x=x, y=y, width=max(w, 320), height=h)
        e.insert(0, was if first is None else first); e.focus_set()
        if first is not None: e.icursor("end")
        elif at is not None: e.update_idletasks(); e.icursor(e.index(f"@{max(0, at - x - 3)}"))
        else: e.select_range(0, "end"); e.icursor("end")
        self._editor = e

        def done(keep, refocus=True, offer=True):
            if self._editor is not e: return
            self._editor = None
            val = e.get()
            try: e.destroy()
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
            if keep and val.strip() and val.strip() != was: self._set_typed(iid, val, offer)
            if refocus: self.tree.focus_set()
        e.bind("<Return>", lambda ev: done(True)); e.bind("<KP_Enter>", lambda ev: done(True))
        e.bind("<Escape>", lambda ev: done(False))
        e.bind("<FocusOut>", lambda ev: done(True, refocus=False))
        # WARNING: Tab keeps this one and drops to the next name
        e.bind("<Tab>", lambda ev: (done(True, offer=False), self._edit_neighbour(iid, 1), "break")[2])
        # WARNING: Shift+Tab goes back up
        e.bind("<ISO_Left_Tab>", lambda ev: (done(True, offer=False), self._edit_neighbour(iid, -1), "break")[2])

    def _visible_rows(self, parent=""):
        out = []
        for c in self.tree.get_children(parent):
            if c.endswith("|dummy"): continue
            out.append(c)
            if self.tree.item(c, "open"): out += self._visible_rows(c)
        return out

    def _edit_neighbour(self, iid, step):
        rows = self._visible_rows()
        if iid not in rows: return
        n = rows.index(iid) + step
        if not 0 <= n < len(rows): return
        nxt = rows[n]
        self.tree.selection_set(nxt); self.tree.focus(nxt); self.tree.see(nxt)
        self.tree.after_idle(lambda: self.edit(nxt))

    def _close_editor(self):
        e = self._editor
        if e is not None:
            # WARNING: keeps what was typed
            try: e.event_generate("<FocusOut>")
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
            if self._editor is e:
                self._editor = None
                try: e.destroy()
                except tk.TclError:
                    # WARNING: the normal end: the window or the part of it is already closed.
                    pass

    def _typed(self, ev):
        """a row is selected and you start typing: the Changes box opens with what you typed"""
        ch = ev.char or ""
        if not ch or not ch.isprintable() or ev.state & 0x4 or ev.state & 0x20000 or ev.widget is not self.tree: return
        iid = self.tree.focus()
        if not iid or iid.endswith("|dummy") or iid not in self.tree.selection(): return
        self.edit(iid, first=ch); return "break"

    def _parse_typed(self, src, text):
        """what you typed -> a full path: a bare name stays in the folder it was going to; a path is inside the folder"""
        text = (text or "").strip().strip('"')
        if not text: return None
        if text in ("→ Delete folder",): return self._delete_path(src)
        cur, _ = self.dest_of(src)
        if os.path.isabs(text): new = text
        elif "\\" in text or "/" in text: new = os.path.join(self.lib_e.get().strip() or self.root_dir, text)
        else: new = os.path.join(os.path.dirname(cur or src), text)
        new = os.path.normpath(new)
        # WARNING: no type given: it keeps its own
        if not os.path.isdir(src) and not os.path.splitext(new)[1]:
            new += os.path.splitext(src)[1]
        it = self.plan.get(_n(src))
        if it and it.get("convert") and os.path.splitext(new)[1].lower() == "." + it["convert"]:
            # WARNING: converting changes the type itself
            new = os.path.splitext(new)[0] + os.path.splitext(src)[1]
        return new

    def _learn_name(self, src, new):
        """you typed a show's name yourself: every later suggestion for that show uses your spelling"""
        import re
        from tools import media as M
        base = os.path.splitext(os.path.basename(new or ""))[0]
        m = re.match(r"(.+?)\s+S\d{1,2}E\d", base, re.I)
        try: p = M.parse(src)
        except Exception as _failed: logs.failed("organize_page.OrganizePage._learn_name", _failed); p = None
        # WARNING: a show: "Show S01E05"
        if m: typed = m.group(1).strip()
        # WARNING: a movie: "Title (2016) [Drama]" -> Title
        elif p and p.get("kind") == "movie" and _kind(src) == "video":
            typed = re.sub(r"(?:\s*\[[^\]]*\])+$", "", base).strip()
            typed = re.sub(r"\s*\((?:19|20)\d{2}\)$", "", typed).strip()
        else: return
        theirs = ((p or {}).get("title") or M.show_folder(src) or "").strip().lower()
        if theirs and typed and typed.lower() != theirs:
            mine = dict(C.get("media.my_names") or {}); mine[theirs] = typed; C.set("media.my_names", mine)

    # WARNING: Tab moving on to the next file doesn't stop to ask
    def _set_typed(self, src, text, offer=True):
        new = self._parse_typed(src, text)
        if new and not os.path.isdir(src): self._learn_name(src, new); self._named.add(_n(src))
        old_dest, _ = self.dest_of(src)
        self.set_change(src, new)
        if new and not os.path.isdir(src): self._offer_same_way(src, new, ask=offer)
        if offer and new and os.path.isdir(src): self._offer_folders_same_way(src, new)

    def set_change(self, src, new, follow=True):
        key = _n(src); self.src_of[key] = src
        if not new or _n(new) == key: self.changes.pop(key, None)
        else: self.changes[key] = new
        if follow and _kind(src) in ("video", "audio"): self._companions_follow(src, new)
        if self.tree.exists(src): self._repaint(src)
        else: self._count()

    def _companions_follow(self, src, new):
        """captions, covers and .nfo files named after a video go where it goes, with its new name"""
        stem, d = os.path.splitext(os.path.basename(src))[0], os.path.dirname(src)
        try: names = os.listdir(d)
        except OSError as _caught:
            logs.failed("organize_page._companions_follow: names = os.listdir(d)", _caught)
            return
        for n in names:
            p = os.path.join(d, n)
            if _n(p) == _n(src) or not n.lower().startswith(stem.lower()) or _kind(p) in ("video", "audio") or os.path.isdir(p): continue
            if os.path.splitext(n)[1].lower() not in {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".jpg", ".jpeg", ".png", ".nfo"}: continue
            if not new: self.set_change(p, None, follow=False); continue
            self.set_change(p, os.path.join(os.path.dirname(new), os.path.splitext(os.path.basename(new))[0] + n[len(stem):]), follow=False)
            if self.tree.exists(p): self._repaint(p)

    def _delete_path(self, src):
        dt = self.del_e.get().strip() or os.path.join(self.root_dir, "Delete")
        base = os.path.dirname(self.root_dir)
        return os.path.join(dt, os.path.relpath(src, base) if _n(src).startswith(_n(base)) else os.path.basename(src))

    def _to_delete(self, iids):
        if self._locked(): return
        for i in iids:
            if not i.endswith("|dummy"): self.set_change(i, self._delete_path(i))

    # WARNING: ---------------------------------------------------------------- rename one episode: the rest the same way
    def _offer_same_way(self, src, new, ask=True):
        from tools import rename_like as R, learn_names as LN
        pat = R.pattern_of(src, new)
        if not pat: return
        here = os.path.dirname(src)
        def candidates(folder, deep):
            out = []
            for d, dirs, files in os.walk(folder):
                for f in sorted(files):
                    p = os.path.join(d, f)
                    # WARNING: captions follow their video; ones you typed yourself stay
                    if _n(p) == _n(src) or _kind(p) != "video" or _n(p) in self._named: continue
                    out.append(p)
                if not deep: break
            return out
        from tools import in_place as IP, media as M
        # WARNING: the show's own folder: the season folder's parent, or the folder the episode is in. Never a genre folder ("Disaster
        # WARNING: and Horror and Thriller" holds many shows: renaming 'the whole show' there renamed iZombie to Marvel Zombies)
        show_dir = os.path.dirname(here) if IP.season_of(os.path.basename(here)) else here
        if IP.is_category(show_dir) or _n(show_dir) == _n(self.root_dir): show_dir = here
        mine = IP._norm(IP.clean_show(os.path.basename(show_dir)))
        # WARNING: each one must be this show's episode, by its name or its folder
        def same_show(p):
            t = (M.parse(p) or {}).get("title") or ""
            return not t or IP._like(t, os.path.basename(show_dir)) or IP._like(t, R.show_in(new) or "") or \
                   IP._norm(IP.clean_show(os.path.basename(os.path.dirname(p)))).startswith(mine)
        near = [p for p in candidates(here, False) if same_show(p)]
        whole = ([p for p in candidates(show_dir, True) if same_show(p)]
                 if _n(show_dir).startswith(_n(self.root_dir)) and _n(show_dir) != _n(self.root_dir) and _n(show_dir) != _n(here) else [])
        if not near and not whole: return
        def title_for(p):
            it = self.plan.get(_n(p))
            return (R.title_in(it["dest"]) if it and it.get("dest") else None) or R.title_in(p)
        learner = self.__dict__.setdefault("_learners", {}).setdefault(_n(show_dir), LN.Learner())
        learner.teach(src, new)
        # WARNING: Tab on to the next: learns now, asks when you stop
        if not ask: return
        def plan_for(paths):
            out = []
            # WARNING: what your renames so far have shown
            fresh, left = learner.propose_all(paths, {p: title_for(p) for p in paths})
            out += [(p, os.path.normpath(n)) for p, n, _ in fresh]
            paths = [p for p, _ in left if R.code_of(p)]
            for p in paths:
                n = R.rename_like(pat, p, title_for(p))
                if not n: continue
                if not os.path.isabs(n): n = os.path.join(os.path.dirname(p), n)
                out.append((p, os.path.normpath(n)))
            # WARNING: only what would change from what's planned now
            return [(p, n) for p, n in out if _n(self.changes.get(_n(p)) or "") != _n(n)]
        a, b = plan_for(near), plan_for(whole)
        if not a and not b: return
        # WARNING: owner 2026-12-11: "make the pop up that suggests names be a sub menu not a pop up. a lot of long names get cut off and you never see the fixed names when its in that pop up"
        s = sheet.Sheet(self.win, "Rename the others the same way?", width=760, inline=True)
        seen = learner.count()
        self._same_way_list(s, f"You named it:  {os.path.basename(new)}\n" + (f"Learned from your {seen} renames of this show. " if seen > 1 else "") +
                            "The others can follow the same pattern, each with its own season and episode number (and its own title when it's known):", b or a)
        def go(items):
            s.close()
            for p, n in items: self.set_change(p, n)
            self._say(f"Renamed {len(items)} more the same way. Check them in the Changes column, then press Start.")
        if b and len(b) > len(a): s.add_button(f"Whole show ({len(b)})", lambda: go(b), kind="go")
        if a: s.add_button(f"This folder ({len(a)})", lambda: go(a), kind="go" if not (b and len(b) > len(a)) else "button")
        s.add_button("Just this one", s.close)

    def _same_way_list(self, s, intro, pairs):
        """the sub-menu's list: each name, and under it the name it gets, whole (long names wrap, never cut off); it scrolls"""
        lab = T.Label(s.body, intro, kind="small", justify="left", wraplength=700); lab.pack(anchor="w", fill="x")
        s.body.bind("<Configure>", lambda e: lab.configure(wraplength=max(300, e.width - 20)), add="+")
        box = tk.Frame(s.body, bg=T.PALETTE["panel"]); box.pack(fill="both", expand=True, pady=(8, 0))
        lst = tk.Text(box, wrap="word", bd=0, height=8); T.style_text(lst)
        sb = skin.scrollbar(box, lst.yview); lst.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y"); lst.pack(side="left", fill="both", expand=True)
        lst.tag_configure("new", foreground=T.PALETTE["border"], lmargin1=24, lmargin2=24, spacing3=8)
        for p, n in pairs:
            lst.insert("end", os.path.basename(p) + "\n")
            lst.insert("end", "→  " + os.path.basename(n) + "\n", "new")
        lst.configure(state="disabled")
        return lst

    def _offer_folders_same_way(self, src, new):
        """you renamed one folder of a row (Season 1, Disc 1, dragon.ball.s01…): the others can follow, each with its own number"""
        from tools import rename_like as R
        pat = R.folder_pattern(os.path.basename(src), os.path.basename(new))
        if not pat: return
        parent = os.path.dirname(src)
        try: sibs = sorted((e.path for e in os.scandir(parent) if e.is_dir() and _n(e.path) != _n(src)), key=lambda p: natural(os.path.basename(p)))
        except OSError as _caught:
            logs.failed("organize_page._offer_folders_same_way: sibs = sorted((e.path for e in os.scandir(parent) if e.is_dir() and _n", _caught)
            return
        todo = []
        for p in sibs:
            nn = R.folder_rename_like(pat, os.path.basename(p))
            if nn and nn != os.path.basename(p) and _n(p) not in self.changes: todo.append((p, os.path.join(os.path.dirname(new), nn)))
        if not todo: return
        # WARNING: a sub-menu, like the files' one
        s = sheet.Sheet(self.win, "Rename the other folders the same way?", width=720, inline=True)
        self._same_way_list(s, f"You named it:  {os.path.basename(new)}\nThe other folders here can follow the same pattern, each keeping its own number:", todo)
        def go():
            s.close()
            for p, n in todo: self.set_change(p, n)
            self._say(f"Renamed {len(todo)} more folder{'s' * (len(todo) != 1)} the same way. Check them, then press Start.")
        s.add_button(f"Rename all {len(todo)}", go, kind="go"); s.add_button("Just this one", s.close)

    # WARNING: ---------------------------------------------------------------- folders, dragging, the menu
    def _target_folder(self, iid):
        if not iid: return self.root_dir
        return iid if os.path.isdir(iid) else os.path.dirname(iid)

    def _new_folder(self):
        where = self._target_folder(self.tree.focus())
        def made(name):
            if not name: return
            d = os.path.join(where, name.strip())
            try: os.makedirs(d, exist_ok=True); self.__dict__.setdefault("_made_dirs", set()).add(d)
            except OSError as e: self._say(f"Couldn't make {d}: {e.strerror or e}"); return
            parent = "" if _n(where) == _n(self.root_dir) else where
            if parent and self.tree.exists(parent): self.tree.item(parent, open=True); self._fill_node(parent)
            self._insert(parent, d, True, index=0); self.tree.see(d); self.tree.selection_set(d)
            self._say(f"Made {name}. Drag files onto it, or type a path ending in {name} in their Changes.")
        sheet.ask_text(self.win, "New folder", f"A new folder inside {where}:", made, initial="New folder", ok="Make it")

    def _press(self, e):
        # WARNING: looking is fine; dragging isn't
        if self._locked(say=False): self._drag = None; return
        iid = self.tree.identify_row(e.y)
        if not iid or iid.endswith("|dummy"): self._drag = None; return
        sel = list(self.tree.selection())
        d = self._drag = {"from": iid, "y": e.y, "on": None, "moved": False, "x": e.x, "col": self.tree.identify_column(e.x),
                          # WARNING: 0x1 Shift, 0x4 Ctrl
                          "sel": sel, "kept": False, "plain": not (e.state & 0x5)}
        if iid in sel and len(sel) > 1 and d["plain"]:
            # WARNING: pressing one of several selected rows must not drop the others: they all drag
            d["kept"] = True
            self.tree.focus_set(); self.tree.focus(iid)
            return "break"

    def _motion(self, e):
        d = self._drag
        if not d or abs(e.y - d["y"]) < 6: return
        d["moved"] = True
        h = self.tree.winfo_height()
        # WARNING: near an edge: the list scrolls
        if e.y < 18: self.tree.yview_scroll(-1, "units")
        elif e.y > h - 18: self.tree.yview_scroll(1, "units")
        over = self.tree.identify_row(e.y)
        if d["on"] and self.tree.exists(d["on"]): self._tag(d["on"])
        d["on"] = over if over and not over.endswith("|dummy") and os.path.isdir(over) else None
        if d["on"]: self.tree.item(d["on"], tags=("drop",))
        self.tree.configure(cursor="")
        # WARNING: the list's own dragging would select every row passed over
        return "break"

    def _release(self, e):
        d, self._drag = self._drag, None
        self.tree.configure(cursor="")
        if not d: return
        if not d["moved"]:
            # WARNING: a plain click on one of several: now just that one
            if d["kept"]: self.tree.selection_set(d["from"])
            if d["plain"] and d["col"] == "#1" and d["from"] in self.tree.selection() and len(self.tree.selection()) == 1:
                named = self.dest_of(d["from"])[0] is not None
                # WARNING: a name was suggested: click where you want to type; none yet: its name is highlighted, ready to type over
                self.edit(d["from"], at=d["x"] if named else None)
            return
        target = d["on"]
        if target and self.tree.exists(target): self._tag(target)
        if not target: return
        raw = [i for i in (d["sel"] if d["kept"] else self.tree.selection() or (d["from"],)) if not i.endswith("|dummy")]
        # WARNING: a folder carries what's in it
        sel = [i for i in raw if not any(_n(i).startswith(_n(o) + os.sep) for o in raw if o != i)]
        into, _ = self.dest_of(target); into = into or target
        moved = 0
        for i in sel:
            if _n(i) == _n(target) or _n(target).startswith(_n(i) + os.sep): continue
            cur, _ = self.dest_of(i)
            self.set_change(i, os.path.join(into, os.path.basename(cur or i))); moved += 1
        self.tree.selection_set(sel)
        self._say(f"{moved} will go into {self._rel(into)}.")

    def _menu(self, e):
        iid = self.tree.identify_row(e.y)
        if not iid or iid.endswith("|dummy") or self._locked(): return
        if iid not in self.tree.selection(): self.tree.selection_set(iid)
        sel = list(self.tree.selection())
        m = PM.PopupMenu(self.tree)
        m.add_command(label="Rename / move…  (F2)", command=lambda: self.edit(iid))
        m.add_command(label="Send to the delete folder", command=lambda: self._to_delete(sel))
        m.add_command(label="Keep as it is", command=lambda: [self.set_change(i, None) for i in sel])
        from tools import tidy
        if all(tidy.kept_by_you(i) for i in sel): m.add_command(label="Stop leaving alone", command=lambda: self._leave_alone(sel, False))
        else: m.add_command(label="Leave alone (never rename or move)", command=lambda: self._leave_alone(sel, True))
        if any(_n(i) in self.plan and self.plan[_n(i)].get("dest") for i in sel):
            m.add_command(label="Use the Organizer's suggestion", command=lambda: [self.set_change(i, self.plan[_n(i)]["dest"]) for i in sel if _n(i) in self.plan])
        if not os.path.isdir(iid):
            dest, _ = self.dest_of(iid)
            if dest: m.add_command(label="Rename the others the same way…", command=lambda: self._offer_same_way(iid, dest))
        kinds = self._media_kinds(sel)
        # WARNING: Convert ▸ a type to click
        if kinds:
            sub = PM.PopupMenu(self.tree)
            names = {"mp4": "MP4  (plays on Retro TV)", "mp3": "MP3  (plays on Retro TV)"}
            for k, exts in (("video", ("mp4", "mkv", "m4v", "mov", "avi", "webm")), ("audio", ("mp3", "m4a", "aac", "flac", "wav", "ogg"))):
                if k not in kinds: continue
                if len(kinds) > 1: sub.add_command(label=("Videos:" if k == "video" else "Songs:"), state="disabled")
                for x in exts: sub.add_command(label=names.get(x, x.upper()), command=lambda x=x: self._convert_to(sel, x))
            if any(self._conv(i) for i in self._media_under(sel)):
                sub.add_separator(); sub.add_command(label="Don't convert", command=lambda: self._convert_to(sel, None))
            m.add_cascade(label="Convert to", menu=sub)
        m.add_separator()
        m.add_command(label="New folder here…", command=self._new_folder)
        m.add_command(label="Show in File Explorer", command=lambda: _reveal(iid))
        try: m.tk_popup(e.x_root, e.y_root)
        finally: m.grab_release()

    # WARNING: ---------------------------------------------------------------- Convert ▸ (right-click)
    def _media_under(self, iids, cap=5000):
        """the videos and songs in what's selected (a folder means everything inside it)"""
        out = []
        for i in iids:
            if i.endswith("|dummy"): continue
            if os.path.isdir(i):
                for dp, dn, fn in os.walk(i):
                    dn[:] = [d for d in dn if not _hidden(d)]
                    out += [os.path.join(dp, f) for f in fn if not _hidden(f) and _kind(f) in ("video", "audio")]
                    if len(out) >= cap: return out
            elif _kind(i) in ("video", "audio"): out.append(i)
        return out

    def _media_kinds(self, iids):
        return {_kind(f) for f in self._media_under(iids, cap=200)}

    def _convert_to(self, iids, ext):
        """right-click > Convert to: mark these (a folder: everything in it) to be converted to this type; for a file, ask about the rest of its folder"""
        kind = None if not ext else ("video" if ext in ("mp4", "mkv", "m4v", "mov", "avi", "webm") else "audio")
        files = [f for f in self._media_under(iids) if kind is None or _kind(f) == kind]
        if ext: files = [f for f in files if os.path.splitext(f)[1].lower().lstrip(".") != ext]
        if not files:
            self._say("Nothing to convert there: " + ("they're all " + ext.upper() + " already." if ext else "none of them were set to convert.")); return
        self._set_convert(files, ext)
        loose = [i for i in iids if not os.path.isdir(i)]
        if not ext or not loose: return
        chosen = {_n(f) for f in files}; folders = {os.path.dirname(i) for i in loose}
        def others(deep):
            out = []
            for d in folders:
                for f in (self._media_under([d]) if deep else [os.path.join(d, n) for n in os.listdir(d) if _kind(n) == kind]):
                    if _n(f) not in chosen and _kind(f) == kind and os.path.splitext(f)[1].lower().lstrip(".") != ext and f not in out: out.append(f)
            return out
        near, deep = others(False), others(True)
        if not (near or deep): return
        where = os.path.basename(next(iter(folders))) if len(folders) == 1 else "these folders"
        s = sheet.Sheet(self.win, "Convert the others too?", width=760)
        more = len(deep) - len(near)
        T.Label(s.body, f"{len(files)} will be converted to {ext.upper()}.\n"
                        f"{len(near)} more {'is' if len(near) == 1 else 'are'}n't {ext.upper()} right in \"{where}\"."
                        + (f"\n{more} more {'is' if more == 1 else 'are'} inside folders within it (its subfolders)." if more > 0 else ""),
                kind="small", justify="left", wraplength=700).pack(anchor="w")
        def go(items): s.close(); self._set_convert(items, ext)
        if near: s.add_button(f"Only this folder's own files ({len(near)})", lambda: go(near), kind="go")
        if len(deep) > len(near): s.add_button(f"Plus its subfolders ({len(deep)} in all)", lambda: go(deep), kind="go" if not near else "button")
        s.add_button("Just the ones I picked", s.close)

    def _set_convert(self, files, ext):
        if self._locked(): return
        for f in files:
            key = _n(f); self.src_of[key] = f
            if ext:
                self.plan[key] = dict(self.plan.get(key) or {"src": f, "kind": "other", "label": os.path.basename(f), "dest": f}, convert=ext, manual=True)
            else:
                it = self.plan.get(key)
                if it and it.get("manual"): self.plan.pop(key)
                # WARNING: the Organizer's own idea: switched off for this one
                elif it: it.update(convert=None, height=None)
            if self.tree.exists(f): self._repaint(f)
        # WARNING: folder rows count what's under them
        for d in {os.path.dirname(f) for f in files}:
            q = d
            while q and _n(q).startswith(_n(self.root_dir)) and _n(q) != _n(self.root_dir):
                if self.tree.exists(q): self.tree.item(q, values=self._values(q, True))
                q = os.path.dirname(q)
        self._say((f"{len(files)} will be converted to {ext.upper()}" if ext else f"{len(files)} won't be converted")
                  + ". Check the Res. Changes / Type Changes columns, then press Start.")

    def _leave_alone(self, iids, on=True):
        """right-click > Leave alone: these files and folders keep their names and places from now on (converting still works)"""
        cur = [c for c in (C.get("media.leave_alone") or []) if c]
        for i in iids:
            cur = [c for c in cur if _n(c) != _n(i)]
            if on: cur.append(i)
        C.set("media.leave_alone", cur)
        keep = {_n(i) for i in iids}
        if on:
            # WARNING: anything planned inside them is dropped
            for k in list(self.changes):
                if any(k == n or k.startswith(n + os.sep) for n in keep): self.changes.pop(k, None)
        self._say(f"{len(iids)} item{'s' * (len(iids) != 1)} " + ("will be left alone: never renamed or moved." if on else "no longer left alone."))
        self.reload()

    def _undo(self):
        from tools import organize as O
        def work():
            msg = O.undo_last_organize()
            self.win.q.put(("call", (lambda: (self._say(msg), self.win.note(msg), self.reload()),)))
        threading.Thread(target=work, name="undo", daemon=True).start()

    # WARNING: ---------------------------------------------------------------- Start
    def build(self):
        """the whole batch: every file that moves (a folder's change carries its files along), plus what converts"""
        from tools import tidy, convert as V
        moves, folders = {}, []
        for key, new in self.changes.items():
            src = self.src_of.get(key) or (self.plan.get(key) or {}).get("src")
            if not src or not os.path.exists(src): continue
            # WARNING: a folder is renamed as one folder: never file by file
            if os.path.isdir(src): folders.append((src, new))
            else: moves[key] = (src, new)
        dt = self.del_e.get().strip()
        items = [{"src": a, "dest": b, "kind": "dir", "label": os.path.basename(b),
                  # WARNING: outermost folders first
                  **({"cleanup": True} if (self.plan.get(_n(a)) or {}).get("cleanup") else {})}
                 for a, b in sorted(folders, key=lambda f: len(f[0]))]
        for key, (src, dest) in moves.items():
            it = dict(self.plan.get(key) or {"kind": "other", "label": os.path.basename(src)})
            it.update(src=src, dest=dest)
            if dt and _n(dest).startswith(_n(dt)): it.update(convert=None, height=None, kind="other")
            elif not self._cv(it) and not it.get("height"): it["convert"] = None
            items.append(it)
        # WARNING: converted where it is
        for key, it in self.plan.items():
            if key in moves or not os.path.exists(it["src"]): continue
            if self._cv(it) or it.get("height"): items.append(dict(it, dest=it["src"]))
        o = dict(tidy.OPTIONS, recycle=True, delete_to=dt, originals="move" if self.keep_v.get() else "delete",
                 height=V.height_of(self.size_v) if self.size_v else None)
        return {"id": time.strftime("%Y%m%d-%H%M%S"), "root": self.root_dir, "library": self.lib_e.get().strip() or self.root_dir,
                "opts": o, "items": items, "unknown": [], "notes": [], "report": []}

    def do_it(self):
        if getattr(self, "_job", None): self._say("It's already being done: watch the progress here."); return
        if not self.root_dir: self._say("Open a folder first (Open…), then Scan or type new names, then Start."); return
        if self._busy:
            self._say("Start waits for the suggestions to finish (the line above shows how far along they are). Then press Start again."); return
        self._close_editor()
        p = self.build()
        if not p["items"]:
            self._say("Nothing to do yet: the Changes column is empty. Press Scan, or double-click a row and type "
                      "what it should be (or drag it onto a folder), then press Start."); return
        # WARNING: new folders you made stay, even empty
        p["keep_dirs"] = sorted(getattr(self, "_made_dirs", set()))
        conv = sum(1 for i in p["items"] if i.get("convert"))
        clean = sum(1 for i in p["items"] if i.get("cleanup"))
        # WARNING: converting and cleaning up delete files: ask first
        if conv or clean:
            what = "moved to the delete folder" if self.keep_v.get() else "deleted"
            lines = []
            if conv: lines.append(f"{conv} file{'s' * (conv != 1)} will be converted. Any file converted will be {what} after the new copy is confirmed good.")
            if clean: lines.append(f"{clean} clean-up item{'s' * (clean != 1)} (pictures, captions, metadata, text files) will be {what}.")
            sheet.confirm(self.win, "Proceed?", "\n\n".join(lines), lambda: self._launch(p), yes="Yes, proceed", no="No", inline=True)
            return
        self._launch(p)

    def _launch(self, p, resumed=False):
        root = p.get("root") or self.root_dir
        log.info("do it: %d items in %s%s", len(p["items"]), root, " (carrying on after a shut-down)" if resumed else "")
        from tools import tidy
        # WARNING: so a shut-down part way can carry on
        tidy.save_pending(p); tidy.clear_draft()
        self._busy = True; self.do_btn.set_enabled(False); self.suggest_btn.set_enabled(False)
        n = len(p["items"]); conv = sum(1 for i in p["items"] if i.get("convert"))
        # WARNING: owner 2026-12-11: "when i hit start. it started the load bar at 14% and then dropped to 2% before anything started. it should just start on 1% so it shows a little bit of the green load bar started, as it works on the first %": the bar starts at 1% and never goes back; with conversions to do, it shows the conversions (the renames and clean up before them are quick, and hold it at 1%).
        self._start_conv, self._start_bar = conv, 1.0
        self._say(f"Doing it: {n} item{'s' * (n != 1)}" + (f", {conv} converted (each copy checked before its original is deleted)" if conv else "") + "…", 1)
        self.win.note(f"Organizing {root}: {n} items" + (f", {conv} to convert" if conv else "") + ". Progress shows here.")
        self._job = jobs.submit(f"Organize {os.path.basename(root) or root}", lambda job: tidy.run(p, job), kind="tidy",
                                # WARNING: just moving: starts at once
                                now=not conv)
        self.do_btn.set_enabled(False); self._n_items = n
        self.page.after(800, self._progress)

    def carry_on_unfinished(self):
        """a Start that was cut off by a shut-down or the tray's Stop: it carries on by itself"""
        from tools import tidy
        # WARNING: quick: looking inside every file would freeze the window
        p, total = tidy.load_pending(check=False)
        if not p or getattr(self, "_job", None) or self._busy: return
        if getattr(self, "_checking_pending", False): return
        if any(i.get("convert") for i in p["items"]):
            import threading
            self._checking_pending = True; box = {}
            self._say("Checking what was already finished before the last close…")
            def work():
                try: box["p"] = tidy.skip_finished(p)
                except Exception: log.exception("checking the unfinished Start"); box["p"] = p
            threading.Thread(target=work, daemon=True).start()
            def poll():
                if "p" not in box: return self.page.after(300, poll)
                self._checking_pending = False
                self._carry_on_unfinished(box["p"], total)
            self.page.after(300, poll)
            return
        self._carry_on_unfinished(p, total)

    def _carry_on_unfinished(self, p, total):
        # WARNING: owner 2026-12-11: "if the media organizer i set to a task and the computer restarts or the tray is closed, it auto picks back up its tasks when it comes back up vs asking you to confirm. we no longer need to ask to confirm bc we are automating it": no "Pick up where it left off?" question any more; Stop on the running Start still ends it.
        from tools import tidy
        if not p["items"]: tidy.clear_pending(); return
        left = len(p["items"]); conv = sum(1 for i in p["items"] if i.get("convert"))
        msg = (f"Carrying on with the Start from last time: {left} of {total} items still to do"
               + (f", {conv} of them conversions" if conv else "") + f", in {p.get('root')}.")
        log.info("an unfinished Start (saved %s) carried on by itself: %d of %d items left, %d conversions, in %s", p.get("saved", "?"), left, total, conv, p.get("root"))
        self.win.note(msg)
        if os.path.isdir(p.get("root") or ""): self.open_folder(p["root"])
        self._launch(p, resumed=True)

    def _progress(self):
        """while it's being done: how far, and which file, on this tab"""
        j = getattr(self, "_job", None)
        if not j or j.status not in ("running", "waiting"): return
        if j.status == "waiting": self._say("Waiting for a conversion that's already running to finish, then it starts…")
        else:
            n = getattr(self, "_n_items", 0)
            msg = j.message or ""
            self._mark_running(j, msg)
            # WARNING: the renames are done; now one film after another
            if msg.startswith("converting"):
                sp = getattr(j, "speed", None); fp = getattr(j, "file_pct", None) or 0.0
                name, _, rest = msg[len("converting "):].partition(" · ")
                import re
                m = re.match(r"\s*(\d+) of (\d+)", rest)
                # WARNING: the file being made counts too
                overall = ((int(m.group(1)) - 1 + fp / 100.0) / max(1, int(m.group(2))) * 100) if m else j.percent
                # WARNING: no finished file to go by yet: guess from this one
                if m and "about" not in rest and getattr(j, "file_started", None) and fp >= 3:
                    each = (time.time() - j.file_started) / (fp / 100.0)
                    left = each * (int(m.group(2)) - int(m.group(1)) + 1 - fp / 100.0)
                    from tools import tidy as _t
                    rest += _t._time_left([each], 1).replace("about", "about", 1).rsplit(", about", 1)[0] + f", about {self._span(left)} left (a first guess)"
                # WARNING: several at once: counted by the lane scheduler
                if getattr(j, "overall", None) is not None: overall = j.overall
                # WARNING: 1% the moment it starts, and never back
                overall = self._start_bar = max(overall, getattr(self, "_start_bar", 1.0), 1.0)
                self._say(f"Renames done. Converting: {overall:.0f}% of all the conversions · {rest}"
                          + (f" · {len(j.active)} at once" if len(getattr(j, "active", None) or []) > 1 else "")
                          + (f" · {sp:.0f}× real time" if sp and sp >= 1 else ""), overall)
            else:
                bar = 1.0 if getattr(self, "_start_conv", 0) else max(j.percent, getattr(self, "_start_bar", 1.0), 1.0)
                self._start_bar = bar
                self._say(f"Doing it… {j.percent:.0f}% of {n} item{'s' * (n != 1)}   now: {msg}", bar)
        # WARNING: every time: the bar and the rows keep moving the whole way
        self.page.after(1000, self._progress)

    @staticmethod
    def _span(s): return f"{s / 3600:.0f} h" if s >= 5400 else f"{s / 60:.0f} min" if s >= 60 else "under a minute"

    def _open_for_run(self, node):
        """open a folder for a film that's converting (remembering that we opened it, if you hadn't)"""
        if not self.tree.item(node, "open"): self._run_opened.add(node)
        self.tree.item(node, open=True); self._fill_node(node)

    def _close_finished(self, live_keys):
        """close the folders we opened for films that are done; the ones with a film still converting stay open"""
        keep = set()
        for k in live_keys:
            iid = self._run_iid.get(k)
            while iid and self.tree.exists(iid): iid = self.tree.parent(iid); keep.add(iid)
        for node in list(self._run_opened):
            if node in keep: continue
            self._run_opened.discard(node)
            try:
                if self.tree.exists(node): self.tree.item(node, open=False)
            except Exception as _failed: logs.failed("organize_page.OrganizePage._close_finished", _failed)

    def _reveal(self, src):
        """open the folders down to this film in the file list (filling them as File Explorer would) and return its row, or None"""
        key = _n(src)
        if key in self._run_iid and self.tree.exists(self._run_iid[key]):
            iid = self._run_iid[key]
        else:
            iid, parent = None, ""
            root = _n(self.root_dir) if self.root_dir else ""
            rel = [x for x in os.path.relpath(src, self.root_dir).split(os.sep) if x] if root and _n(src).startswith(root) else []
            # WARNING: down from the folder shown, one level at a time
            for part in rel:
                if parent: self._open_for_run(parent)
                nxt = next((c for c in self.tree.get_children(parent) if not c.endswith("|dummy") and _n(os.path.basename(c)) == _n(part)), None)
                if nxt is None: return None
                parent = iid = nxt
            if iid is None: return None
            self._run_iid[key] = iid
        try:
            p = self.tree.parent(iid)
            while p: self._open_for_run(p); p = self.tree.parent(p)
            self.tree.see(iid)
        except Exception as _failed: logs.failed("organize_page.OrganizePage._reveal", _failed)
        return iid

    def _mark_running(self, j, msg):
        """the file explorer shows it as it goes: the row being worked on says what's happening, the ones before it say done"""
        active = getattr(j, "active", None)
        # WARNING: several films at once: each row shows its own percent
        if active:
            now = {_n(a["src"]): a["pct"] for a in active}
            for a in active:
                if _n(a["src"]) not in self._seen: self._seen.add(_n(a["src"])); self._reveal(a["src"])
            for src in getattr(j, "done_srcs", []) or []:
                k = _n(src)
                if k not in now and self._run_state.get(k) != "✓ done": self._run_state[k] = "✓ done"; self._repaint(k)
            for k, pct in now.items():
                self._run_state[k] = f"⏳ converting {pct:.0f}%"; self._run_pct[k] = pct; self._repaint(k)
            for k in list(self._run_pct):
                if k not in now:
                    # WARNING: its bar goes the moment it's finished
                    self._run_pct.pop(k, None); self._run_state[k] = "✓ done"; self._repaint(k)
            self._run_now = next(iter(now)); self._close_finished(now)
            return
        cur = getattr(j, "now_src", None)
        if cur and _n(cur) != self._run_now:
            if self._run_now: self._run_state[self._run_now] = "✓ done"; self._run_pct.pop(self._run_now, None); self._repaint(self._run_now)
            self._run_now = _n(cur)
            self._reveal(cur); self._close_finished([_n(cur)])
        if self._run_now:
            fp = getattr(j, "file_pct", None) or 0.0
            self._run_state[self._run_now] = (f"⏳ converting {fp:.0f}%" if msg.startswith("converting") else "⏳ working…")
            if msg.startswith("converting"): self._run_pct[self._run_now] = fp
            self._repaint(self._run_now)

    def _locked(self, say=True):
        """while Start runs you can look (open folders, see the Changes) but not change anything: the plan is already being carried out"""
        if getattr(self, "_job", None):
            if say: self._say("A task is running: you can look around, but changes wait until it's done (or press Refresh to stop it).")
            return True
        return False



    def _job_ended(self, j):
        if j is not getattr(self, "_job", None) or j.status in ("running", "waiting"): return
        self._busy = False; self._scanned = False; self._update_scan(); self._job = None; self._update_start()
        self._run_state.clear(); self._close_finished([]); self._run_pct.clear(); self._seen.clear(); self._run_iid.clear(); self._run_now = None
        if j.status in ("done", "cancelled"):
            # WARNING: finished, or you stopped it: nothing to carry on
            from tools import tidy; tidy.clear_pending()
        log.info("do it finished (%s): %s", j.status, (j.message or "")[:300])
        if j.status == "done":
            self.changes.clear(); self.plan.clear(); self.src_of.clear(); self._named.clear(); OrganizePage.unknown = set()
            msg = j.message or "Done."
        else: msg = f"It stopped part way: {j.message}. What's done is done; press Scan to see what's left."
        # WARNING: after reload, so the result stays on screen
        self.reload(); self._say(msg, 100 if j.status == "done" else None)
        self.show_done(j.status == "done", msg)

    def show_done(self, ok, msg):
        """what happened, in plain words, and what you can do next"""
        import re
        parts = [x.strip() for x in re.split(r"(?<=\.)\s+(?=[A-Z])", msg.replace("Done: ", "", 1)) if x.strip()]
        text = "\n".join("• " + x for x in parts)
        where = self.lib_e.get().strip() or self.root_dir
        nxt = (f"\n\nYour files are in {where}. If anything looks wrong, Undo puts every file back where it was."
               if ok else "\n\nWhat was done stays done. Press Scan on the Organize tab to see what's left.")
        self.win.note(("Finished:\n" if ok else "Stopped:\n") + text + nxt)
        # WARNING: owner 2026-12-11: "this happens in the background. bc it now runs in the background with it hidden": a Start finished with the window hidden (carried on by itself after a restart, or its window closed) does not bring the window up; the result stays on the Organize tab's status line and in the log.
        if not getattr(self.win, "visible", True): log.info("the Start ended with the window hidden: its result stays on the Organize tab"); return
        s = sheet.Sheet(self.win, "Finished" if ok else "Stopped part way", width=720)
        T.Label(s.body, text + nxt, kind="small", anchor="w", justify="left", wraplength=680).pack(fill="x")
        s.add_button("OK", s.close, kind="go")
        s.add_button("Open the folder", lambda: (s.close(), _open_folder(where)))
        if ok: s.add_button("Undo all of it", lambda: (s.close(), sheet.confirm(self.win, "Undo", "Put every file back where it was "
                                                                               "before Start?", self._undo, yes="Undo")))

def _progress_show_ms():
    """how often the Scan's bar and line show its newest step (performance_governor ORGANIZER_PROGRESS_SHOW_MS)"""
    try:
        import performance_governor as G
        return int(G.ORGANIZER_PROGRESS_SHOW_MS)
    except (ImportError, AttributeError) as e:
        # WARNING: the fallback must match ORGANIZER_PROGRESS_SHOW_MS in performance_governor.py; it is used only when that cannot be read.
        log.warning("the program's settings file could not be read for how often the Scan's bar moves, 150 ms is used: %s", e)
        return 150


def load_bar_style():
    """the load bars: a green fill in a dark track, like the rest of the window"""
    s = ttk.Style(); P = T.PALETTE
    s.configure("Load.Horizontal.TProgressbar", troughcolor=P["panel2"], background=P.get("go_hi", P["border"]),
                bordercolor=P["border"], lightcolor=P.get("go_hi", P["border"]), darkcolor=P.get("go_hi", P["border"]), thickness=10)

def _open_folder(path):
    import subprocess, sys
    try:
        if sys.platform == "win32": os.startfile(os.path.normpath(path))
        else: subprocess.Popen(["xdg-open", path])
    except OSError as _caught:
        logs.failed("organize_page._open_folder: if sys.platform == 'win32':", _caught)

def _reveal(path):
    import subprocess, sys
    try:
        if sys.platform == "win32": subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else: subprocess.Popen(["xdg-open", os.path.dirname(path)])
    except OSError as _caught:
        logs.failed("organize_page._reveal: if sys.platform == 'win32':", _caught)
