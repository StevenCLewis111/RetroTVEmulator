"""
skin.py: the glowing scroll bars and sliders, drawn from the pictures in ui/assets/ (scroll_track, scroll_thumb,
scroll_up, scroll_down, slider_track, slider_fill, slider_knob). The pictures stretch to any size without blurring their
rounded ends: the ends keep their shape and only the middle stretches.

    sb = skin.scrollbar(parent, text.yview)                    text.configure(yscrollcommand=sb.set)
    sb = skin.scrollbar(parent, canvas.xview, orient="horizontal")
    s = skin.slider(parent, from_=-1, to=1, value=0, command=on_move, release=on_let_go, length=420)

Needs Pillow (it comes with the tray icon add-on); without it they fall back to plain Tk ones.
"""
import os, tkinter as tk

import config as _C
HERE = _C.bundled("ui", "assets")
try:
    from PIL import Image, ImageTk
except ImportError:
    Image = None

_src, _cache = {}, {}

def ok(): return Image is not None and os.path.isfile(os.path.join(HERE, "scroll_track.png"))

def src(name, rotate=False):
    key = (name, rotate)
    if key not in _src:
        im = Image.open(os.path.join(HERE, name + ".png")).convert("RGBA")
        _src[key] = im.transpose(Image.Transpose.ROTATE_90) if rotate else im
    return _src[key]

def stretch(im, length, thick, vertical, cap):
    """resize to thick across and length along, keeping each end (cap, as a share of the thickness) undistorted"""
    w, h = im.size
    if vertical:
        k = thick / w; c_src = int(round(cap * w)); c = max(1, int(round(c_src * k)))
        c = min(c, length // 2); mid = max(1, length - 2 * c)
        top = im.crop((0, 0, w, c_src)).resize((thick, c)); bot = im.crop((0, h - c_src, w, h)).resize((thick, c))
        middle = im.crop((0, c_src, w, h - c_src)).resize((thick, mid))
        out = Image.new("RGBA", (thick, 2 * c + mid)); out.paste(top, (0, 0)); out.paste(middle, (0, c)); out.paste(bot, (0, c + mid))
    else:
        k = thick / h; c_src = int(round(cap * h)); c = max(1, int(round(c_src * k)))
        c = min(c, length // 2); mid = max(1, length - 2 * c)
        left = im.crop((0, 0, c_src, h)).resize((c, thick)); right = im.crop((w - c_src, 0, w, h)).resize((c, thick))
        middle = im.crop((c_src, 0, w - c_src, h)).resize((mid, thick))
        out = Image.new("RGBA", (2 * c + mid, thick)); out.paste(left, (0, 0)); out.paste(middle, (c, 0)); out.paste(right, (c + mid, 0))
    return out

def photo(key, make):
    """ImageTk photos are kept (Tk forgets them otherwise); the cache stays small"""
    if key not in _cache:
        if len(_cache) > 400: _cache.clear()
        _cache[key] = ImageTk.PhotoImage(make())
    return _cache[key]

# ---------------------------------------------------------------- scroll bar
class Scrollbar(tk.Canvas):
    """a scroll bar made of the pictures: arrows at each end, a glowing track, and a thumb you can drag"""
    def __init__(self, master, command, orient="vertical", width=22):
        self.vertical = orient == "vertical"
        try: bg = master.cget("bg")
        except tk.TclError: bg = "#141a2a"
        super().__init__(master, highlightthickness=0, bd=0, bg=bg, **({"width": width} if self.vertical else {"height": width}))
        self.command, self.thick, self.first, self.last = command, width, 0.0, 1.0
        self._drag, self._repeat = None, None
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<ButtonPress-1>", self._press); self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)

    def set(self, first, last):
        self.first, self.last = float(first), float(last); self.draw()

    def _len(self): return self.winfo_height() if self.vertical else self.winfo_width()
    def _arrow(self): return int(round(self.thick * 98 / 128)) if self.vertical else int(round(self.thick * 98 / 128))

    def _geometry(self):
        L, a = self._len(), self._arrow()
        t0, t1 = a + 1, max(a + 2, L - a - 1)                         # the track between the arrows
        span = t1 - t0
        size = max(int(self.thick * 1.6), int(span * (self.last - self.first)))
        size = min(size, span)
        pos = t0 + int((span - size) * (self.first / max(1e-6, 1 - (self.last - self.first)))) if self.last - self.first < 1 else t0
        return t0, t1, pos, size

    def draw(self):
        self.delete("all")
        L, th = self._len(), self.thick
        if L < 3 * th: return
        a = self._arrow(); t0, t1, pos, size = self._geometry(); rot = not self.vertical
        track = photo(("track", rot, th, t1 - t0), lambda: stretch(src("scroll_track", rot), t1 - t0, th, self.vertical, 0.33))
        up = photo(("up", rot, th), lambda: src("scroll_up", rot).resize((th, a) if self.vertical else (a, th)))
        down = photo(("down", rot, th), lambda: src("scroll_down", rot).resize((th, a) if self.vertical else (a, th)))
        if self.vertical:
            self.create_image(0, 0, image=up, anchor="nw"); self.create_image(0, L - a, image=down, anchor="nw")
            self.create_image(0, t0, image=track, anchor="nw")
        else:
            self.create_image(0, 0, image=down, anchor="nw") if False else self.create_image(0, 0, image=up, anchor="nw")
            self.create_image(L - a, 0, image=down, anchor="nw"); self.create_image(t0, 0, image=track, anchor="nw")
        if self.last - self.first < 0.999:
            size2 = max(4, size - 4)
            thumb = photo(("thumb", rot, th, size2), lambda: stretch(src("scroll_thumb", rot), size2, th - 4, self.vertical, 0.3))
            self.create_image(*((2, pos + 2) if self.vertical else (pos + 2, 2)), image=thumb, anchor="nw")

    def _where(self, e): return e.y if self.vertical else e.x

    def _press(self, e):
        p, L, a = self._where(e), self._len(), self._arrow(); t0, t1, pos, size = self._geometry()
        if p < a: self._step(-1, "units")
        elif p > L - a: self._step(1, "units")
        elif p < pos: self._step(-1, "pages")
        elif p > pos + size: self._step(1, "pages")
        else: self._drag = (p, self.first)

    def _step(self, n, what, first=True):
        self.command("scroll", n, what)
        self._repeat = self.after(350 if first else 60, lambda: self._step(n, what, False))

    def _motion(self, e):
        if not self._drag: return
        t0, t1, pos, size = self._geometry(); span = max(1, (t1 - t0) - size)
        frac = self._drag[1] + (self._where(e) - self._drag[0]) / span * (1 - (self.last - self.first))
        self.command("moveto", max(0.0, min(1.0, frac)))

    def _release(self, e):
        self._drag = None
        if self._repeat: self.after_cancel(self._repeat); self._repeat = None

def scrollbar(master, command, orient="vertical"):
    if ok(): return Scrollbar(master, command, orient)
    return tk.Scrollbar(master, command=command, orient=orient)

# ---------------------------------------------------------------- slider


# ---------------------------------------------------------------- buttons
def _tint(im, look):
    """the button picture in another color or mood: go (green), danger (red), hover (brighter), off (greyed out)"""
    from PIL import ImageEnhance
    rgb, alpha = im.convert("RGB"), im.getchannel("A")
    shift = {"go": -52, "danger": 115}.get(look[0], 0)
    if shift:
        h, s, v = rgb.convert("HSV").split()
        rgb = Image.merge("HSV", (h.point(lambda x: (x + shift) % 256), s, v)).convert("RGB")
    if "hover" in look: rgb = ImageEnhance.Brightness(rgb).enhance(1.3)
    if "dim" in look: rgb = ImageEnhance.Brightness(rgb).enhance(0.55 if look[0] == "nav" else 0.72)
    if "off" in look: rgb = ImageEnhance.Brightness(ImageEnhance.Color(rgb).enhance(0.15)).enhance(0.6)
    out = rgb.convert("RGBA"); out.putalpha(alpha); return out

def button_image(look, w, h):
    """look: (color, mood…) e.g. ("button",), ("go", "hover"), ("tab", "dim"), ("danger", "off")"""
    return photo(("btn", look, w, h), lambda: _tint(stretch(src("button"), w, h, False, 0.42), look))

# ---------------------------------------------------------------- the mouse wheel
# One handler for the whole window: the wheel scrolls whichever scroll area the pointer is over, including when the
# pointer is on a button or label inside it. (Text boxes scroll themselves.)
_areas = {}

def scroll_area(canvas, horizontal=False):
    """let the mouse wheel scroll this canvas (and everything inside it)"""
    canvas.configure(**({"xscrollincrement": 24} if horizontal else {"yscrollincrement": 24}))
    _areas[str(canvas)] = (canvas, horizontal)
    canvas.bind("<Destroy>", lambda e, k=str(canvas): _areas.pop(k, None) if e.widget is canvas else None, add="+")

def install_wheel(root):
    def on_wheel(e, steps):
        w = root.winfo_containing(e.x_root, e.y_root)
        while w is not None:
            if isinstance(w, (tk.Text, tk.Listbox, tk.Entry)): return            # they scroll themselves
            hit = _areas.get(str(w))
            if hit:
                cv, horiz = hit
                (cv.xview_scroll if horiz else cv.yview_scroll)(steps, "units"); return "break"
            w = w.master
    root.bind_all("<MouseWheel>", lambda e: on_wheel(e, -3 if e.delta > 0 else 3) if e.delta else None)
    root.bind_all("<Shift-MouseWheel>", lambda e: on_wheel(e, -3 if e.delta > 0 else 3) if e.delta else None)
    root.bind_all("<Button-4>", lambda e: on_wheel(e, -3)); root.bind_all("<Button-5>", lambda e: on_wheel(e, 3))      # Linux
