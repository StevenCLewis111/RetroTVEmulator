"""A row of widgets that wraps onto more lines when the window is narrow (and goes back to one line when it widens), so nothing is cut off."""
import tkinter as tk


class Flow(tk.Frame):
    def __init__(self, master, gap=6, **kw):
        super().__init__(master, **kw)
        self.gap, self.kids, self._last = gap, [], None
        # WARNING: its height is worked out here, its width is whatever the page gives it
        self.configure(width=1, height=30)
        self.bind("<Configure>", lambda e: self.relayout())

    def add(self, w, **grid):
        self.kids.append(w); self._last = None
        self.after_idle(self.relayout)
        return w

    def relayout(self):
        width = self.winfo_width()
        if width <= 1 or not self.kids: return
        sizes = [(w, w.winfo_reqwidth(), w.winfo_reqheight()) for w in self.kids]
        key = (width, tuple(s[1:] for s in sizes))
        if key == self._last: return
        self._last = key
        rows, line, x = [], [], 0
        for w, rw, rh in sizes:
            # WARNING: each line is its own: columns are not shared between lines
            if line and x + rw > width: rows.append(line); line, x = [], 0
            line.append((w, x, rh)); x += rw + self.gap
        rows.append(line)
        y = 0
        for line in rows:
            h = max(rh for _, _, rh in line)
            # WARNING: centered up and down in its line
            for w, px, rh in line: w.place(x=px, y=y + (h - rh) // 2)
            y += h + 4
        self.configure(height=y - 4)
