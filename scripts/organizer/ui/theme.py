"""
theme.py: the assistant's look. Navy panels framed in green, yellow underlined monospace titles, blue buttons,
green go / red danger buttons, toggle switches and status dots, all in bold Courier Prime (the same palette as Steve's
Instant Easel app). The colours are the Retro TV Emulator's own theme (apply_emulator_theme), followed live.
"""
import os, sys, json, colorsys, tkinter as tk
import logging

PALETTE = dict(bg="#11151f", panel="#1a2033", panel2="#141a2a", border="#22e05a", title="#f5c400", text="#e8e8ec",
               muted="#9aa0b4", button="#28498c", button_hi="#335bb0", danger="#d9374b", danger_hi="#ef4b5f", go="#1f8a3c", go_hi="#27a84a",
               toggle_on="#28a745", toggle_off="#2b3a5c", field="#0d1220", field_lit="#2a3452", tab="#2b4a8b", tab_active="#1a2033",
               dot_idle="#6b7280", dot_listen="#22e05a", dot_think="#f5c400", dot_speak="#3b82f6", dot_error="#d9374b")
FAMILY = "Courier New"
SCALE = 1.0
import config as _C
# WARNING: logs.failed: a failure carried past is written down once
import logs
# WARNING: the pictures and fonts (inside the .exe when built)
HERE = _C.bundled("ui")

# WARNING: every font is bold
def f(size, *extra): return (FAMILY, max(6, int(round(size * SCALE))), "bold", *extra)

_loaded_fonts = []

def release_fonts():
    """let go of the loaded fonts (on quit) and delete their temp copies"""
    if sys.platform != "win32": return
    import ctypes
    for q in _loaded_fonts:
        try: ctypes.windll.gdi32.RemoveFontResourceExW(q, 0x10, 0); os.remove(q)
        except Exception as _failed: logs.failed("theme.release_fonts", _failed)
    _loaded_fonts.clear()

def _tidy_old_font_copies(base):
    """remove copies left by earlier runs (each run uses its own folder, named after its process number)"""
    import shutil
    try:
        for d in os.listdir(base):
            # WARNING: files still in use just stay
            if d != str(os.getpid()): shutil.rmtree(os.path.join(base, d), ignore_errors=True)
    except OSError as _caught:
        logs.failed("theme._tidy_old_font_copies: for d in os.listdir(base):", _caught)

def init_fonts(root, scale=1.0):
    """load the bundled Courier Prime for this app only (Windows), else fall back to Courier New / a mono font"""
    global FAMILY, SCALE
    import tkinter.font as tkf
    SCALE = scale
    if sys.platform == "win32":
        # WARNING: Windows locks a font file while it's loaded, so load a copy from the temp folder: the real files in ui/fonts
        # WARNING: can then be replaced at any time (updates, unzipping a new version over the folder, adding fonts)
        import tempfile, shutil
        tmp = os.path.join(tempfile.gettempdir(), "scarlett-fonts", str(os.getpid()))
        for name in ("CourierPrime-Bold.ttf", "CourierPrime-Regular.ttf"):
            p = os.path.join(HERE, "fonts", name)
            if os.path.exists(p):
                try:
                    os.makedirs(tmp, exist_ok=True); q = os.path.join(tmp, name); shutil.copy2(p, q)
                    # WARNING: FR_PRIVATE: only this app sees it
                    import ctypes; ctypes.windll.gdi32.AddFontResourceExW(q, 0x10, 0)
                    _loaded_fonts.append(q)
                except Exception as _failed: logs.failed("theme.init_fonts", _failed)
        _tidy_old_font_copies(os.path.dirname(tmp))
    fams = set(tkf.families(root))
    for name in ("Courier Prime", "Courier New", "DejaVu Sans Mono", "Liberation Mono"):
        if name in fams: FAMILY = name; break
    return FAMILY

# WARNING: ---------------------------------------------------------------- live color changes (Settings > Theme)
_listeners = []
def on_change(fn): _listeners.append(fn)
def _notify():
    for fn in list(_listeners):
        try: fn()
        except tk.TclError: _listeners.remove(fn)

def _hsv(h, s, v): return "#%02x%02x%02x" % tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h % 1.0, s, v))

# WARNING: owner 2026-12-10: "remove the theme from the media organizer. it should just match the retro tv emulators theme": the colours come from the program's own saved theme (retro_config.json: Background Color hue theme_bg_hue, Border/Text Color hue theme_ui_hue), worked out as its menu does (ui.py: the border at saturation 0.9 and full brightness, the background at saturation 0.6 and brightness 0.15), and are read again whenever the program saves its settings.
EMULATOR_BG_HUE, EMULATOR_UI_HUE = 220, 140
try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_THEME_*); they are used only when that module fails to import.
FOLLOW_EVERY_MS = getattr(_gov, "ORGANIZER_THEME_FOLLOW_EVERY_MS", 2000) if _gov is not None else 2000
_followed = {"stamp": None}

def emulator_settings_file():
    """the program's settings file (retro_config.json in the folder the tray named), or "" when there is none"""
    project = os.environ.get("RTVE_PROJECT", "") or (_C.get("retro_tv.project") or "")
    return os.path.join(project, "retro_config.json") if project else ""

def emulator_hues():
    """(background hue, border hue) in degrees from the program's saved theme; its own defaults when it has none"""
    path = emulator_settings_file()
    try:
        with open(path, encoding="utf-8") as fh: config = json.load(fh).get("config", {})
    except (OSError, ValueError, AttributeError) as _caught:
        logs.failed("theme.emulator_hues: with open(path, encoding='utf-8') as fh:", _caught)
        config = {}
    if not isinstance(config, dict): config = {}
    def hue(key, default):
        v = config.get(key, default)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else float(default)
    return hue("theme_bg_hue", EMULATOR_BG_HUE), hue("theme_ui_hue", EMULATOR_UI_HUE)

def apply_emulator_theme(notify=True):
    """the program's colours on every panel, frame and field"""
    bg, ui = emulator_hues()
    b, u = (bg % 360.0) / 360.0, (ui % 360.0) / 360.0
    PALETTE.update(border=_hsv(u, 0.9, 1.0), panel=_hsv(b, 0.6, 0.15), panel2=_hsv(b, 0.6, 0.12), field=_hsv(b, 0.6, 0.08),
                   bg=_hsv(b, 0.6, 0.10), tab_active=_hsv(b, 0.6, 0.15))
    if notify: _notify()
    return bg, ui

def follow_emulator_theme(root):
    """looks at the program's settings file every FOLLOW_EVERY_MS and takes its colours again when it changed"""
    def look():
        path = emulator_settings_file()
        try: st = os.stat(path); stamp = (st.st_mtime_ns, st.st_size)
        except OSError as _caught:
            logs.failed("theme.look: st = os.stat(path)", _caught)
            stamp = None
        if stamp != _followed["stamp"]:
            _followed["stamp"] = stamp; apply_emulator_theme()
        try: root.after(FOLLOW_EVERY_MS, look)
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            pass
    look()

# WARNING: ---------------------------------------------------------------- widgets
class Panel(tk.Frame):
    """navy panel framed in the border color (inner=True: the darker panel inside a panel, thinner frame)"""
    def __init__(self, master, pad=12, inner=False, **kw):
        super().__init__(master, highlightthickness=1 if inner else 2, bd=0, padx=pad, pady=pad, **kw)
        self.inner = inner; self._style(); on_change(self._style)
    def _style(self):
        self.configure(bg=PALETTE["panel2" if self.inner else "panel"], highlightbackground=PALETTE["border"], highlightcolor=PALETTE["border"])

class Label(tk.Label):
    """text on a panel. kind: text | muted | title (yellow, underlined) | big | gold (the title's colour at the small size) | heading (the title's colour, bigger than a button's words: the Scrapers rows' names)"""
    SIZES = {"text": 11, "muted": 10, "title": 16, "big": 22, "small": 9, "gold": 9, "heading": 14}
    def __init__(self, master, text="", kind="text", inner=False, **kw):
        size = self.SIZES.get(kind, 11)
        font = f(size, "underline") if kind == "title" else f(size)
        super().__init__(master, text=text, font=font, bd=0, **kw)
        self.kind, self.inner = kind, inner; self._style(); on_change(self._style)
    def _style(self):
        fg = {"title": "title", "gold": "title", "heading": "title", "muted": "muted", "small": "muted"}.get(self.kind, "text")
        self.configure(bg=PALETTE["panel2" if self.inner else "panel"], fg=PALETTE[fg])

# WARNING: owner 2026-12-13 ("make scrape button smaller to fit"): a small button is the size of the Scrapers list's CHANGE buttons: its words at SMALL_BUTTON_FONT, SMALL_BUTTON_PAD_PX wider than them, SMALL_BUTTON_PX high.
SMALL_BUTTON_FONT = getattr(_gov, "ORGANIZER_THEME_SMALL_BUTTON_FONT", 10) if _gov is not None else 10
SMALL_BUTTON_PAD_PX = getattr(_gov, "ORGANIZER_THEME_SMALL_BUTTON_PAD_PX", 22) if _gov is not None else 22
SMALL_BUTTON_PX = getattr(_gov, "ORGANIZER_THEME_SMALL_BUTTON_PX", 24) if _gov is not None else 24


class Button(tk.Label):
    """button. kind: button (blue) | go (green) | danger (red) | tab. Drawn from the glowing bar picture (ui/assets/button.png,
    see skin.py) when Pillow is there, otherwise a flat colored one. Green outline when it has focus. small: the size of the Scrapers list's row buttons."""
    def __init__(self, master, text, command=None, kind="button", width=None, arrow=None, small=False, **kw):
        import skin
        self.skinned = skin.ok()
        self.small = small
        # WARNING: "left" / "right": the program's page arrow (skin.arrow_button_image)
        self.arrow = arrow
        # WARNING: width in letters (the picture version works it out in pixels)
        self.chars = width
        super().__init__(master, text=text, font=f(SMALL_BUTTON_FONT if small else 13 if kind == "nav" else 11), padx=14, pady=6, cursor="", bd=0, highlightthickness=0 if self.skinned else 2,
                         takefocus=1, **({"width": width} if width and not self.skinned else {}), **kw)
        self.command, self.kind, self.hover, self.active, self.enabled = command, kind, False, False, True
        self.bind("<Enter>", lambda e: self._set(hover=True)); self.bind("<Leave>", lambda e: self._set(hover=False))
        self.bind("<Button-1>", self._click); self.bind("<Return>", self._click); self.bind("<space>", self._click)
        self._style(); on_change(self._style)
    def _click(self, e=None):
        if self.enabled and self.command: self.command()
    def _set(self, **kw):
        for k, v in kw.items(): setattr(self, k, v)
        self._style()
    def set_enabled(self, on): self._set(enabled=on); self.configure(cursor="")
    def set_active(self, on): self._set(active=on)
    def configure(self, cnf=None, **kw):
        out = super().configure(cnf, **kw)
        # WARNING: resize the picture to the new words
        if "text" in kw and getattr(self, "skinned", False) and hasattr(self, "kind"): self._style()
        return out
    config = configure
    def _style(self):
        if self.skinned: return self._style_picture()
        base = {"go": "go", "danger": "danger", "tab": "tab", "nav": "tab"}.get(self.kind, "button")
        hi = {"go": "go_hi", "danger": "danger_hi"}.get(self.kind, "button_hi")
        if self.kind in ("tab", "nav") and self.active: bg = PALETTE["tab_active"]
        else: bg = PALETTE[hi if self.hover and self.enabled else base]
        if not self.enabled: bg = "#3a3f4e"
        ring = PALETTE["border"] if (self.active or self.hover) else self.master.cget("bg")
        super().configure(bg=bg, fg="#ffffff" if self.enabled else "#8b90a0", highlightbackground=ring, highlightcolor=PALETTE["border"])
    def _style_picture(self):
        import skin, tkinter.font as tkfont
        font = tkfont.Font(font=self.cget("font")); text = self.cget("text")
        w = max(font.measure(text), font.measure("0") * (self.chars or 0)) + (SMALL_BUTTON_PAD_PX if self.small else 26 if self.kind in ("tab", "nav") else 32)
        h = SMALL_BUTTON_PX if self.small else font.metrics("linespace") + 18
        color = {"go": "go", "danger": "danger", "nav": "nav", "tab": "tab"}.get(self.kind, "button")
        mood = ["off"] if not self.enabled else (["hover"] if self.hover else []) + (["dim"] if self.kind in ("tab", "nav") and not self.active else [])
        if self.arrow and text == "": w = h + 22
        img = skin.arrow_button_image(tuple([color] + mood), w, h, self.arrow) if self.arrow else skin.button_image(tuple([color] + mood), w, h)
        try: bg = self.master.cget("bg")
        except tk.TclError:
            # WARNING: the normal end: the window or the part of it is already closed.
            bg = PALETTE["panel"]
        # WARNING: white on every button, as the program's
        fg = "#8b90a0" if not self.enabled else "#ffffff"
        super().configure(image=img, compound="center", width=w, height=h, padx=0, pady=0, bg=bg, fg=fg,
                          activebackground=bg); self._img = img


class Toggle(tk.Canvas):
    """an on/off switch (green when on)"""
    def __init__(self, master, variable, command=None, inner=False):
        super().__init__(master, width=46, height=22, highlightthickness=0, bd=0, cursor="")
        self.var, self.command, self.inner = variable, command, inner
        self.bind("<Button-1>", self._flip); variable.trace_add("write", lambda *a: self._style()); self._style(); on_change(self._style)
    def _flip(self, e=None):
        self.var.set(not self.var.get())
        if self.command: self.command()
    def _style(self):
        on = bool(self.var.get()); self.configure(bg=PALETTE["panel2" if self.inner else "panel"]); self.delete("all")
        col = PALETTE["toggle_on" if on else "toggle_off"]
        self.create_oval(2, 2, 20, 20, fill=col, outline=col); self.create_oval(26, 2, 44, 20, fill=col, outline=col)
        self.create_rectangle(11, 2, 35, 20, fill=col, outline=col)
        x = 27 if on else 3; self.create_oval(x, 3, x + 16, 19, fill="#ffffff", outline="")

def style_text(widget, inner=True):
    """color a tk.Text / tk.Entry the theme's way (dark field, light bold text, green focus ring)"""
    widget.configure(bg=PALETTE["field"], fg=PALETTE["text"], insertbackground=PALETTE["text"], font=f(11), relief="flat",
                     highlightthickness=1, highlightbackground=PALETTE["panel2" if inner else "panel"], highlightcolor=PALETTE["border"],
                     selectbackground=PALETTE["button_hi"], selectforeground="#ffffff")
