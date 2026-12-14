"""
skin.py: the glowing scroll bars and sliders, drawn from the pictures in ui/assets/ (scroll_track, scroll_thumb,
scroll_up, scroll_down, slider_track, slider_fill, slider_knob). The pictures stretch to any size without blurring their
rounded ends: the ends keep their shape and only the middle stretches.

    sb = skin.scrollbar(parent, text.yview)                    text.configure(yscrollcommand=sb.set)
    sb = skin.scrollbar(parent, canvas.xview, orient="horizontal")
    s = skin.slider(parent, from_=-1, to=1, value=0, command=on_move, release=on_let_go, length=420)

Needs Pillow (it comes with the tray icon add-on); without it they fall back to plain Tk ones.
"""
import os, logging, tkinter as tk
# WARNING: under "assistant", so its lines reach logs/assistant.log and the program's media_organizer.log; logs.get names them the same way
log = logging.getLogger("assistant." + __name__.split(".")[-1])

import config as _C
# WARNING: logs.failed: a failure carried past is written down once
import logs
HERE = _C.bundled("ui", "assets")
try:
    from PIL import Image, ImageTk
except ImportError as _caught:
    logs.failed("skin.module: from PIL import Image, ImageTk", _caught)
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

try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_SKIN_*); they are used only when that module fails to import.
ICON_PX = getattr(_gov, "ORGANIZER_SKIN_ICON_PX", 20) if _gov is not None else 20
_icons = {}

def icon(path, px=ICON_PX):
    """a list row's picture made `px` square from a larger file (video.png, music.png), kept for the program's life; None when it cannot be read"""
    key = (path, px)
    if key not in _icons:
        try: _icons[key] = ImageTk.PhotoImage(Image.open(path).convert("RGBA").resize((px, px), Image.LANCZOS))
        except Exception as e:
            log.warning("[ORGANIZER] the picture %s could not be read, its rows have none: %s", path, e); _icons[key] = None
    return _icons[key]

# WARNING: ---------------------------------------------------------------- scroll bar
class Scrollbar(tk.Canvas):
    """a scroll bar made of the pictures: arrows at each end, a glowing track, and a thumb you can drag"""
    def __init__(self, master, command, orient="vertical", width=22):
        self.vertical = orient == "vertical"
        try: bg = master.cget("bg")
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            bg = "#141a2a"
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
        # WARNING: the track between the arrows
        t0, t1 = a + 1, max(a + 2, L - a - 1)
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

# WARNING: ---------------------------------------------------------------- slider


# WARNING: ---------------------------------------------------------------- buttons
# WARNING: owner 2026-12-10: "update the buttons to match the retro tv emulator": every button is the glowing bar picture turned to the program's own button colours (performance_governor: the menu blue, its green, its red, its greyed), the same way the program's menu does it (menu_skin.recolour: the colour's hue, its saturation and brightness against the picture's own); the picked tab is the near-black button inside a ring of the theme's border colour, as the program's picked tab.
_FALLBACK_COLOURS = {"button": (40, 78, 145), "tab": (40, 78, 145), "nav": (40, 78, 145), "go": (40, 167, 69), "danger": (220, 53, 69),
                     "off": (32, 32, 40), "picked": (0, 0, 0)}
DARKEST_SHARE = getattr(_gov, "ORGANIZER_SKIN_DARKEST_SHARE", 0.1) if _gov is not None else 0.1
HOVER_BRIGHTER = getattr(_gov, "ORGANIZER_SKIN_HOVER_BRIGHTER", 1.25) if _gov is not None else 1.25
RING_PX = getattr(_gov, "ORGANIZER_SKIN_RING_PX", 3) if _gov is not None else 3

def emulator_colours():
    """the program's button colours (its performance_governor.py), else the same numbers kept here"""
    out = dict(_FALLBACK_COLOURS)
    try:
        import performance_governor as G
        out.update(button=tuple(G.COLOR_MENU_BUTTON), tab=tuple(G.COLOR_MENU_BUTTON), nav=tuple(G.COLOR_MENU_BUTTON),
                   go=tuple(G.COLOR_MENU_ON_GREEN), danger=tuple(G.COLOR_BUTTON_CLOSE), off=tuple(G.COLOR_MENU_BUTTON_GREYED))
        global DARKEST_SHARE
        DARKEST_SHARE = float(getattr(G, "MENU_SKIN_DARKEST_SHARE", DARKEST_SHARE))
    except Exception as _failed:
        logs.failed("skin.emulator_colours", _failed)
        pass
    return out

def recolour(im, colour):
    """the picture turned to colour, as the program's menu_skin.recolour does it"""
    import colorsys, numpy as np
    rgba = np.asarray(im.convert("RGBA")).astype("float32") / 255.0
    rgb, alpha = rgba[..., :3], rgba[..., 3]
    weight = alpha.sum() or 1.0
    br, bg, bb = ((rgb[..., i] * alpha).sum() / weight for i in range(3))
    _bh, bs, bv = colorsys.rgb_to_hsv(br, bg, bb)
    th, ts, tv = colorsys.rgb_to_hsv(*(c / 255.0 for c in colour[:3]))
    s_scale = ts / bs if bs > 0.01 else 0.0
    v_scale = max(DARKEST_SHARE, tv / bv if bv > 0.01 else 1.0)
    mx, mn = rgb.max(axis=2), rgb.min(axis=2)
    sat = np.clip(np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0.0) * s_scale, 0.0, 1.0)
    val = np.clip(mx * v_scale, 0.0, 1.0)
    i = int(np.floor(th * 6.0)) % 6; f = th * 6.0 - np.floor(th * 6.0)
    p, q, t = val * (1 - sat), val * (1 - sat * f), val * (1 - sat * (1 - f))
    r, g, b = [(val, t, p), (q, val, p), (p, val, t), (p, q, val), (t, p, val), (val, p, q)][i]
    out = np.dstack([r, g, b, alpha]) * 255.0
    return Image.fromarray(np.clip(out + 0.5, 0, 255).astype("uint8"), "RGBA")

def _picked(look):
    return look[0] in ("tab", "nav") and "dim" not in look and "off" not in look

def _tint(im, look):
    """the button picture in the program's colour for its kind and mood: button, go, danger; hover (brighter), off (greyed out); a tab that is not picked ("dim") is a button, the picked one is near-black in a ring of the theme's border colour"""
    from PIL import ImageEnhance, ImageDraw
    cols = emulator_colours()
    if "off" in look: colour = cols["off"]
    elif _picked(look): colour = cols["picked"]
    else: colour = cols.get(look[0], cols["button"])
    out = recolour(im, colour)
    if "hover" in look:
        a = out.getchannel("A"); out = ImageEnhance.Brightness(out.convert("RGB")).enhance(HOVER_BRIGHTER).convert("RGBA"); out.putalpha(a)
    if _picked(look) and len(look) > 1 and str(look[-1]).startswith("#"):
        d = ImageDraw.Draw(out); w, h = out.size
        d.rounded_rectangle((1, 1, w - 2, h - 2), radius=max(2, int(h * 0.22)), outline=look[-1], width=RING_PX)
    return out

# WARNING: owner 2026-12-10: "those left and right arrows should be our arrows from the retro tv emulator. see the channels tab, the button that reveals more channels": the program's own page arrow (ui.draw_page_arrow): its Channel 03 chrome arrow (assets/images/controls/console_arrow.png) turned left or right, MENU_PAGE_ARROW_SHARE of the button's height, in the middle of the glowing button.
ARROW_SHARE = getattr(_gov, "ORGANIZER_SKIN_ARROW_SHARE", 0.6) if _gov is not None else 0.6
_arrow_raw = []

def arrow_picture():
    """the program's chrome arrow picture, or None when the Organizer was not opened from a program that has it"""
    if not _arrow_raw:
        pic = None
        try:
            import cursor
            path = cursor.emulator_control_picture("console_arrow.png")
            if path: pic = Image.open(path).convert("RGBA")
        except Exception as _failed: logs.failed("skin.arrow_picture", _failed); pic = None
        _arrow_raw.append(pic)
    return _arrow_raw[0]

# WARNING: owner 2026-12-10: "use our buffer circle from the retro tv emulator": the program's buffer wheel (assets/images/controls/BUFFER_WHEEL_FILE), 12 pictures, each lighting one bar in the theme's highlight colour, turned every BUFFER_WHEEL_STEP_MS as the program's.
try:
    import performance_governor as _G
    BUFFER_WHEEL_FILE, BUFFER_WHEEL_STEP_MS = _G.BUFFER_WHEEL_FILE, int(_G.BUFFER_WHEEL_STEP_MS)
except Exception:
    # WARNING: the fallbacks must match BUFFER_WHEEL_FILE and BUFFER_WHEEL_STEP_MS in performance_governor.py; they are used only when it cannot be read.
    BUFFER_WHEEL_FILE, BUFFER_WHEEL_STEP_MS = "Glossy_Chrome_Loading_Spinner.png", 90

def buffer_wheel_frames(height, colour):
    """the program's buffer wheel as 12 Tk pictures of height px, one bar lit in colour ("#rrggbb") in each; [] when the picture is not there"""
    import math
    from PIL import ImageDraw, ImageChops
    try:
        import cursor
        path = cursor.emulator_control_picture(BUFFER_WHEEL_FILE)
        raw = Image.open(path).convert("RGBA") if path else None
    except Exception as _failed: logs.failed("skin.buffer_wheel_frames", _failed); raw = None
    if raw is None: return []
    size = max(16, int(height)); base = raw.resize((size, size), Image.LANCZOS)
    rgb = tuple(int(str(colour).lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)) if str(colour).startswith("#") else (255, 255, 255)
    lit = ImageChops.multiply(base, Image.new("RGBA", base.size, rgb + (255,)))
    c = size / 2.0; frames = []
    for bar in range(12):
        # WARNING: the bars sit every 30 degrees from the top; each picture lights the bar inside its own 30-degree wedge (as the program's _buffer_wheel_frames).
        a = math.radians(-90 + 30 * bar)
        mask = Image.new("L", base.size, 0)
        ImageDraw.Draw(mask).polygon([(c, c)] + [(c + size * math.cos(a + d), c + size * math.sin(a + d)) for d in (math.radians(-15), math.radians(15))], fill=255)
        frame = base.copy(); frame.paste(lit, (0, 0), ImageChops.multiply(mask, lit.getchannel("A")))
        frames.append(ImageTk.PhotoImage(frame))
    return frames

def arrow_button_image(look, w, h, direction):
    """the button picture with the program's chrome arrow turned to direction ("left" or "right") in its middle; greyed out the arrow is see-through as the program's"""
    raw = arrow_picture()
    def make():
        btn = _tint(stretch(src("button"), w, h, False, 0.42), look)
        if raw is None: return btn
        turned = raw.rotate(90 if direction == "left" else -90, expand=True)
        ah = max(4, int(h * ARROW_SHARE)); aw = max(1, round(turned.width * ah / max(1, turned.height)))
        arrow = turned.resize((aw, ah), Image.LANCZOS)
        if "off" in look:
            a = arrow.getchannel("A").point(lambda v: v * 90 // 255); arrow.putalpha(a)
        btn.alpha_composite(arrow, ((w - aw) // 2, (h - ah) // 2)); return btn
    return photo(("arrow", look, w, h, direction, raw is not None), make)

def button_image(look, w, h):
    """look: (color, mood…) e.g. ("button",), ("go", "hover"), ("tab", "dim"), ("danger", "off"); the picked tab also carries the ring's colour"""
    if _picked(look):
        try:
            import theme
            look = tuple(look) + (theme.PALETTE["border"],)
        except Exception as _failed:
            logs.failed("skin.button_image", _failed)
            pass
    return photo(("btn", look, w, h), lambda: _tint(stretch(src("button"), w, h, False, 0.42), look))

# WARNING: ---------------------------------------------------------------- the mouse wheel
# WARNING: One handler for the whole window: the wheel scrolls whichever scroll area the pointer is over, including when the
# WARNING: pointer is on a button or label inside it. (Text boxes scroll themselves.)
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
            # WARNING: they scroll themselves
            if isinstance(w, (tk.Text, tk.Listbox, tk.Entry)): return
            hit = _areas.get(str(w))
            if hit:
                cv, horiz = hit
                (cv.xview_scroll if horiz else cv.yview_scroll)(steps, "units"); return "break"
            w = w.master
    root.bind_all("<MouseWheel>", lambda e: on_wheel(e, -3 if e.delta > 0 else 3) if e.delta else None)
    root.bind_all("<Shift-MouseWheel>", lambda e: on_wheel(e, -3 if e.delta > 0 else 3) if e.delta else None)
    # WARNING: Linux
    root.bind_all("<Button-4>", lambda e: on_wheel(e, -3)); root.bind_all("<Button-5>", lambda e: on_wheel(e, 3))
