"""
popup_menu.py: a right-click menu drawn in the program's theme (dark panel, green border, bold font, blue highlight).

Same calls as tk.Menu, so it drops in:  m = PopupMenu(widget); m.add_command(label=, command=, state=);
m.add_separator(); m.add_cascade(label=, menu=PopupMenu(widget)); m.tk_popup(x, y).
The native menu can't be colored on Windows, which is why it looked out of place.
Closes on a click anywhere else, Escape, or after choosing.
"""
import tkinter as tk
# WARNING: logs.failed: a failure carried past is written down once
import logs

try: import theme as T
except Exception as _failed: logs.failed("popup_menu.module", _failed); T = None

# WARNING: the menus showing now (outermost first)
_open = []
_hooked = set()

def _P():
    return T.PALETTE if T else dict(panel="#1a2033", panel2="#141a2a", border="#22e05a", text="#e8e8ec", muted="#9aa0b4", button_hi="#335bb0")

def _font():
    try: return T.f(10)
    except Exception as _failed: logs.failed("popup_menu._font", _failed); return ("TkDefaultFont", 10)

def close_all():
    for m in list(_open): m._hide()
    _open.clear()

def _inside(w):
    while w is not None:
        if any(w is m.top for m in _open): return True
        try: w = w.master
        except AttributeError:
            # WARNING: the normal end: the top window was reached.
            return False
    return False

def _hook(root):
    if id(root) in _hooked: return
    _hooked.add(id(root))
    def click(e):
        if _open and not _inside(e.widget): close_all()
    root.bind_all("<ButtonPress>", click, add="+"); root.bind_all("<Escape>", lambda e: close_all() if _open else None, add="+")

class PopupMenu:
    def __init__(self, master, tearoff=0, **_):
        self.master = master; self.items = []; self.top = None; self.child = None; self.parent = None; self.rows = []

    def add_command(self, label="", command=None, state="normal", **_): self.items.append(("cmd", label, command, state))
    def add_separator(self, **_): self.items.append(("sep",))
    def add_cascade(self, label="", menu=None, state="normal", **_):
        menu.parent = self; self.items.append(("sub", label, menu, state))
    def grab_release(self): pass

    # WARNING: ------------------------------------------------------------------ showing
    def tk_popup(self, x, y):
        close_all(); self._show(x, y)

    def _show(self, x, y):
        P, fnt = _P(), _font()
        try: _hook(self.master.winfo_toplevel())
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass
        # WARNING: drawn inside her window, like every other pop-up
        root = self.master.winfo_toplevel()
        top = self.top = tk.Frame(root, bg=P["border"])
        body = tk.Frame(top, bg=P["panel"]); body.pack(fill="both", expand=True, padx=2, pady=2)
        self.rows = []
        for it in self.items:
            if it[0] == "sep":
                tk.Frame(body, bg=P["border"], height=1).pack(fill="x", padx=6, pady=3); continue
            kind, label, what, state = it
            on = state != "disabled"
            row = tk.Label(body, text=label, font=fnt, anchor="w", padx=14, pady=4, bg=P["panel"], fg=P["text"] if on else P["muted"], cursor="")
            if kind == "sub": row.configure(text=label + "   ▸")
            row.pack(fill="x")
            if on:
                row.bind("<Enter>", lambda e, r=row, k=kind, w=what: self._hover(r, k, w))
                row.bind("<ButtonRelease-1>", lambda e, k=kind, w=what, r=row: self._pick(k, w, r))
            self.rows.append(row)
        top.update_idletasks()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        sw, sh = root.winfo_width(), root.winfo_height()
        x = max(0, min(x - root.winfo_rootx(), sw - w - 2)); y = max(0, min(y - root.winfo_rooty(), sh - h - 2))
        top.place(x=x, y=y, width=w, height=h); top.lift()
        _open.append(self)

    def _hover(self, row, kind, what):
        P = _P()
        for r in self.rows: r.configure(bg=P["panel"], fg=P["text"] if str(r.cget("fg")) != P["muted"] else P["muted"])
        row.configure(bg=P["button_hi"], fg="#ffffff")
        if self.child and not (kind == "sub" and what is self.child): self.child._close_branch(); self.child = None
        if kind == "sub" and self.child is None:
            self.child = what
            what._show(row.winfo_rootx() + row.winfo_width() - 4, row.winfo_rooty() - 4)

    def _pick(self, kind, what, row):
        if kind == "sub": self._hover(row, kind, what); return
        close_all()
        # WARNING: after it's gone, so a sheet it opens isn't under it
        if what: self.master.after(10, what)

    def _close_branch(self):
        if self.child: self.child._close_branch(); self.child = None
        self._hide()

    def _hide(self):
        if self.top is not None:
            try: self.top.destroy()
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                pass
            self.top = None
        if self in _open: _open.remove(self)
