"""
fit.py: keep every page usable when the window gets small.

    flow(root)    rows of buttons, boxes and labels side by side wrap onto the next line instead of running off the edge
    wraps(root)   long text wraps to the width it really has, not a fixed width

Both look at the whole window once (after the pages are built) and keep adjusting as it's resized. A row qualifies for
flowing when all its parts are packed to the left and none of them stretches.
"""
import tkinter as tk

def _flowable(frame):
    # WARNING: a row that lays itself out
    if getattr(frame, "_noflow", False): return None
    kids = frame.pack_slaves()
    if len(kids) < 2 or frame.grid_slaves(): return None
    infos = []
    for k in kids:
        try: i = k.pack_info()
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            return None
        if i.get("side") != "left" or str(i.get("expand")) in ("1", "true", "True"): return None
        if i.get("fill") in ("both", "y"): return None
        infos.append((k, i))
    return infos

class Flow:
    def __init__(self, frame, infos):
        self.f, self.items, self.width = frame, infos, -1
        first = infos[0][0]
        # WARNING: a row's label: wrapped parts line up after it
        self.indent = isinstance(first, tk.Label) and int(first.cget("width") or 0) > 0
        for k, _ in infos: k.pack_forget()
        # WARNING: its width comes from what holds it; its height from the lines it needs
        frame.configure(width=1)
        frame.bind("<Configure>", self._resize, add="+")
        # WARNING: a part that changes size (text that re-wraps, a renamed button) lays the row out again
        for k, _ in infos:
            k.bind("<Configure>", self._child, add="+")
        self._sizes = {}
        # WARNING: everything on one line until it knows its width
        self.layout(10 ** 6)

    def _child(self, e):
        k = e.widget; size = (k.winfo_reqwidth(), k.winfo_reqheight())
        if self._sizes.get(str(k)) != size:
            self._sizes[str(k)] = size
            if self.width > 0: self.f.after_idle(lambda: self.layout(self.width))

    def _resize(self, e):
        if abs(e.width - self.width) > 2: self.layout(e.width)

    def layout(self, width):
        """each part at its own place, lines one under another (lines don't share column widths, so nothing gets pushed
        past the edge), a wrapped line starting under where the row's label ends"""
        self.width = width
        first = self.items[0][0]
        start = first.winfo_reqwidth() + self._pad(self.items[0][1]) if self.indent else 0
        x = y = line_h = 0
        for n, (k, info) in enumerate(self.items):
            px, py = self._side(info.get("padx", 0)), self._side(info.get("pady", 0))
            w, h = k.winfo_reqwidth(), k.winfo_reqheight()
            # WARNING: doesn't fit: the next line
            if n and x + px[0] + w + px[1] > width and x > start:
                x, y, line_h = start, y + line_h, 0
            k.place(x=x + px[0], y=y + py[0])
            x += px[0] + w + px[1]; line_h = max(line_h, py[0] + h + py[1])
        self.f.configure(height=y + line_h)
        self.f.pack_propagate(False); self.f.grid_propagate(False)

    @staticmethod
    def _side(p):
        if isinstance(p, (tuple, list)): return (int(p[0]), int(p[-1]))
        try: v = int(p); return (v, v)
        except (TypeError, ValueError):
            try: a, b = str(p).split(); return (int(a), int(b))
            except ValueError:
                # WARNING: the normal end: the padding is one number.
                return (0, 0)

    @staticmethod
    def _pad(info):
        p = info.get("padx", 0)
        if isinstance(p, (tuple, list)): return sum(int(v) for v in p)
        try: return 2 * int(p)
        except (TypeError, ValueError):
            # WARNING: the normal end: the padding is one number.
            return 0

def flow(root, skip=()):
    """skip: rows that get rebuilt later (they keep their own layout)"""
    done, skip = 0, {str(w) for w in skip if w is not None}
    def walk(w):
        nonlocal done
        for c in w.winfo_children():
            if str(c) in skip: continue
            if isinstance(c, tk.Frame) and not isinstance(c, tk.Canvas) and not getattr(c, "_flowing", False):
                infos = _flowable(c)
                if infos: c._flowing = Flow(c, infos); done += 1
            walk(c)
    walk(root)
    return done

_wraps = []

def wraps(root):
    """labels with a wrap width wrap to the room they really have (never wider than they asked for)"""
    def walk(w):
        for c in w.winfo_children():
            if isinstance(c, tk.Label):
                try: want = int(float(str(c.cget("wraplength")) or 0))
                except (ValueError, tk.TclError):
                    # WARNING: the normal end: the window or the part of it is already closed.
                    want = 0
                if want > 0 and not getattr(c, "_fitting", False):
                    c._fitting = want; _wraps.append(c)
                    try: own = c.pack_info().get("fill") in ("x", "both")
                    except tk.TclError:
                        try: own = "e" in c.grid_info().get("sticky", "") and "w" in c.grid_info().get("sticky", "")
                        except tk.TclError:
                            # WARNING: the normal end: the window or the part of it is already closed.
                            own = False
                    # WARNING: it has a width of its own
                    if own: c.bind("<Configure>", lambda e, lab=c: _fit(lab, e.width + 12), add="+")
                    else: c.master.bind("<Configure>", lambda e, lab=c: _fit(lab, e.width), add="+")
            walk(c)
    walk(root)

def _fit(lab, width):
    try:
        try: own = lab.pack_info().get("fill") in ("x", "both")
        except tk.TclError:
            try: own = "e" in lab.grid_info().get("sticky", "") and "w" in lab.grid_info().get("sticky", "")
            except tk.TclError:
                # WARNING: the normal end: the window or the part of it is already closed.
                own = False
        # WARNING: beside a row's label: only the room right of where it starts
        if not own: width -= max(0, lab.winfo_x())
        new = max(60, min(lab._fitting, width - 24))
        if int(float(str(lab.cget("wraplength")))) != new: lab.configure(wraplength=new)
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        pass

