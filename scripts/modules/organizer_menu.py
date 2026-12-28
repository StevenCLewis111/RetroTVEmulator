"""organizer_menu.py: the Media Organizer as one of the program's menus: its frame, tabs, buttons, lists and the drawing helpers
its two pages share (organizer_scrapers.py, organizer_organize.py).

Owner 2026-12-14: "i would like the organizer finally properly merged into our project with no leftovers or sign it use to be its
own app. and work as it should like very other menu. (it is mouse only bc its more like a file explorer)" (ORGANIZER_MERGE_PLAN.md).

It is drawn the File Explorer's way: the main script calls render() through draw_at_menu_scale on the Main Menu panel's place,
and hands it the pointer's events in design pixels (handle_event). Long work runs on threads; what it finds comes back through
post() and is taken in by tick() on the screen's thread.
"""
import colorsys
import logging
import os
import queue
import threading
import time

import pygame

log = logging.getLogger("retro_tv.organizer_menu")

try:
    import performance_governor as _gov
except Exception as _gov_error:
    _gov = None
    log.warning("[ORGANIZER] performance_governor could not be imported (%s); the fallback numbers are used", _gov_error)

# WARNING: the fallback numbers below must match the ORGANIZER_MENU_* values in performance_governor.py; they are used only when that module fails to import.
TITLE_PX = getattr(_gov, "ORGANIZER_MENU_TITLE_PX", 30) if _gov is not None else 30
TAB_H = getattr(_gov, "ORGANIZER_MENU_TAB_H", 34) if _gov is not None else 34
BUTTON_H = getattr(_gov, "ORGANIZER_MENU_BUTTON_H", 30) if _gov is not None else 30
SMALL_BUTTON_H = getattr(_gov, "ORGANIZER_MENU_SMALL_BUTTON_H", 22) if _gov is not None else 22
FONT_PX = getattr(_gov, "ORGANIZER_MENU_FONT_PX", 15) if _gov is not None else 15
TEXT_REPEAT_DELAY_S = getattr(_gov, "ORGANIZER_TEXT_REPEAT_DELAY_S", 0.4) if _gov is not None else 0.4
TEXT_REPEAT_EVERY_S = getattr(_gov, "ORGANIZER_TEXT_REPEAT_EVERY_S", 0.035) if _gov is not None else 0.035
# WARNING: the fallback numbers below must match performance_governor.py ORGANIZER_LOAD_BLOCK_*.
LOAD_BLOCK_FRAC = getattr(_gov, "ORGANIZER_LOAD_BLOCK_FRAC", 0.33) if _gov is not None else 0.33
LOAD_BLOCK_PERIOD_S = getattr(_gov, "ORGANIZER_LOAD_BLOCK_PERIOD_S", 1.1) if _gov is not None else 1.1
SWEEP = "sweep"
# WARNING: the fallback number below must match performance_governor.py ORGANIZER_TREE_ARROW_PX.
TREE_ARROW_PX = getattr(_gov, "ORGANIZER_TREE_ARROW_PX", 12) if _gov is not None else 12
# WARNING: the fallback numbers below must match performance_governor.py ORGANIZER_SCROLL_*.
SCROLL_ARROW_OF_WIDTH = getattr(_gov, "ORGANIZER_SCROLL_ARROW_OF_WIDTH", 0.77) if _gov is not None else 0.77
SCROLL_CAP_OF_WIDTH = getattr(_gov, "ORGANIZER_SCROLL_CAP_OF_WIDTH", 0.3) if _gov is not None else 0.3
SCROLL_INSET_PX = getattr(_gov, "ORGANIZER_SCROLL_INSET_PX", 2) if _gov is not None else 2
SMALL_FONT_PX = getattr(_gov, "ORGANIZER_MENU_SMALL_FONT_PX", 13) if _gov is not None else 13
HEADING_FONT_PX = getattr(_gov, "ORGANIZER_MENU_HEADING_FONT_PX", 17) if _gov is not None else 17
ROW_PX = getattr(_gov, "ORGANIZER_MENU_ROW_PX", 26) if _gov is not None else 26
SCROLL_W = getattr(_gov, "ORGANIZER_MENU_SCROLL_W", 18) if _gov is not None else 18
GRIP_PX = getattr(_gov, "ORGANIZER_MENU_GRIP_PX", 10) if _gov is not None else 10
SHEET_PICTURE_PX = getattr(_gov, "ORGANIZER_MENU_SHEET_PICTURE_PX", 90) if _gov is not None else 90
WHEEL_ROWS = getattr(_gov, "ORGANIZER_MENU_WHEEL_ROWS", 3) if _gov is not None else 3
DOUBLE_CLICK_S = getattr(_gov, "ORGANIZER_MENU_DOUBLE_CLICK_S", 0.4) if _gov is not None else 0.4
GAP = getattr(_gov, "ORGANIZER_MENU_GAP", 10) if _gov is not None else 10
FONT_NAME = "Courier New"

# ============================================================================
# SECTION: The menu's state
# ============================================================================

_menu = {"shown": [], "open": False, "tab": "Scrapers", "pages": {}, "base_dir": "", "db": None, "hooks": {}, "pointer": (0, 0),
         "press": None, "drag": None, "focus": None, "q": queue.Queue(), "buttons": [], "popup": None, "opened_at": 0.0}
_fonts = {}


def set_hooks(**hooks):
    """The main script's parts the menu uses: pick_folder(title, on_done), pick_file(title, exts, on_done), wheel_frames(height,
    colour), closed() (the menu it was opened from shows again)."""
    _menu["hooks"].update(hooks)


def hook(name):
    """One of set_hooks' parts, or None."""
    return _menu["hooks"].get(name)


def is_open():
    return bool(_menu["open"])


def engine():
    """The Organizer's engine (scripts/organizer/engine.py), its folder put on the path the first time."""
    import sys
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "organizer")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import engine as organizer_engine
    return organizer_engine


def open(part, base_dir, db):
    """Opens the Organizer menu on `part` (Games, Videos, Music or Captions on Scrapers; Organize on Organize); its work is made
    ready in this process first (engine.start). Returns True when it opened."""
    if not engine().start(base_dir):
        log.warning("[ORGANIZER] the menu was not opened: its work could not start")
        return False
    _menu.update(open=True, base_dir=base_dir, db=db, press=None, drag=None, focus=None, popup=None, opened_at=time.monotonic())
    # WARNING: owner 2026-12-17 ("it should close after 60 secs of no use and work in the background and open back up where you left off"): after the burn-in close the menu opens again on the tab and page it was on, however it is opened.
    resume = _menu.pop("resume", None)
    if resume:
        part = resume
    tab = "Organize" if part == "Organize" else "Scrapers"
    _menu["tab"] = tab
    page = _page(tab)
    if tab == "Scrapers" and part:
        page.show(part)
    log.info("[ORGANIZER] opened on %s%s", tab, (" (%s)" % part) if tab == "Scrapers" and part else "")
    return True


def close(idle=False):
    """CLOSE or ESC: the menu closes; work that runs carries on (its progress shows when the menu opens again). idle: the burn-in close, so the next opening comes back to this tab and page."""
    if not _menu["open"]:
        return
    if idle:
        _menu["resume"] = "Organize" if _menu.get("tab") == "Organize" else getattr(_page("Scrapers"), "part", None) or "Games"
    else:
        _menu.pop("resume", None)
    for page in _menu["pages"].values():
        try:
            page.leaving()
        except Exception as exc:
            log.warning("[ORGANIZER] a page could not be left cleanly: %s", exc)
    _menu.update(open=False, focus=None, popup=None, press=None, drag=None)
    log.info("[ORGANIZER] closed")
    closed = hook("closed")
    if closed:
        closed()


def _page(tab):
    """The page object of a tab, made once."""
    if tab not in _menu["pages"]:
        if tab == "Scrapers":
            import organizer_scrapers
            _menu["pages"][tab] = organizer_scrapers.ScrapersPage()
        else:
            import organizer_organize
            _menu["pages"][tab] = organizer_organize.OrganizePage()
    return _menu["pages"][tab]


def show_tab(tab):
    if tab == _menu["tab"]:
        return
    _page(_menu["tab"]).leaving()
    _menu["tab"] = tab
    _menu["focus"] = None
    _page(tab).arrived()


def post(fn):
    """A thread hands back work for the screen's thread (taken in by tick)."""
    _menu["q"].put(fn)


def tick():
    """Each frame while the menu is drawn: what the threads handed back is taken in, and each page looks at its running work."""
    for _n in range(200):
        try:
            fn = _menu["q"].get_nowait()
        except queue.Empty:
            break
        try:
            fn()
        except Exception as exc:
            log.error("[ORGANIZER] work handed back failed: %s", exc, exc_info=True)
    if _menu["open"]:
        try:
            _page(_menu["tab"]).tick()
        except Exception as exc:
            log.error("[ORGANIZER] the %s page's tick failed: %s", _menu["tab"], exc, exc_info=True)


def ask_yes_no(question, on_yes):
    """The program's own yes/no inside the menu: YES runs on_yes."""
    sheet(question, buttons=[("YES", on_yes, "go"), ("NO", None, "danger")])


def sheet(title, text="", rows=None, buttons=(("OK", None, "go"),), pairs=None, box=None, wide=False, image=None):
    """A sub menu over the page (a question, a list, a note): the title, a picture (image: its file, drawn above the text), its text,
    rows of choices, a list of name pairs, a text box; its buttons close it and then run their work. Notes asked for while one shows wait their turn."""
    new = {"title": title, "text": text, "rows": list(rows or []), "buttons": list(buttons), "pairs": list(pairs or []),
           "box": box, "first": 0, "wide": wide, "image": image}
    if _menu["popup"] is not None:
        _menu.setdefault("waiting", []).append(new)
        return
    _menu["popup"] = new
    if box is not None:
        box.focus()


def note(text):
    """A note to read (what was done, what is worth knowing): a sub menu with OK."""
    sheet("NOTE", text)


def close_sheet():
    _menu["popup"] = None
    if _menu["focus"] is not None and getattr(_menu["focus"], "in_sheet", False):
        _menu["focus"] = None
    waiting = _menu.get("waiting") or []
    if waiting:
        _menu["popup"] = waiting.pop(0)
        if _menu["popup"]["box"] is not None:
            _menu["popup"]["box"].focus()


# ============================================================================
# SECTION: Colours and fonts (the program's theme)
# ============================================================================


def colours():
    """The theme's colours, as the File Explorer works them out, and the Menu Transparency."""
    db = _menu["db"]
    cfg = getattr(db, "config", {}) if db is not None else {}
    ui_h = cfg.get("theme_ui_hue", 140) / 360.0
    bg_h = cfg.get("theme_bg_hue", 220) / 360.0
    title_h = cfg.get("theme_title_hue", 45) / 360.0

    def c(h, s, v):
        r, g, b = colorsys.hsv_to_rgb(h, s, v)
        return int(r * 255), int(g * 255), int(b * 255)
    return {"ui": c(ui_h, 0.88, 1.0), "bg": c(bg_h, 0.55, 0.10), "panel": c(bg_h, 0.45, 0.16), "field": c(bg_h, 0.30, 0.26),
            "pick": c(ui_h, 0.65, 0.50), "title": c(title_h, 0.85, 1.0), "text": (235, 235, 235), "muted": (130, 130, 140),
            "red": (220, 50, 60), "green": (0, 255, 128), "button": c(0.6, 0.7, 0.85), "border": c(ui_h, 0.88, 1.0),
            "alpha": min(255, int(cfg.get("menu_opacity", 50) / 100.0 * 255) + 90)}


def font(size, bold=True):
    key = (size, bold)
    if key not in _fonts:
        _fonts[key] = pygame.font.SysFont(FONT_NAME, size, bold=bold)
    return _fonts[key]


def fit_text(text, size, width, bold=True):
    """The text cut with "..." to fit `width` pixels."""
    f = font(size, bold)
    text = str(text)
    if f.size(text)[0] <= width:
        return text
    while text and f.size(text + "...")[0] > width:
        text = text[:-1]
    return text + "..."


def cell_text(surface, text, size, colour, x, centery, right, bold=False):
    """Draws text from x in a column's cell, cut off at the cell's right edge (no "..."): a narrower column covers the rest, as a file explorer does."""
    # WARNING: owner 2026-12-22 ("the rest start showing ...... when you go too small but they should just disappear behind it as well").
    if right <= x:
        return
    pic = font(size, bold).render(str(text), True, colour)
    was = surface.get_clip()
    surface.set_clip(pygame.Rect(x, centery - pic.get_height() // 2, right - x, pic.get_height()).clip(was))
    surface.blit(pic, (x, centery - pic.get_height() // 2))
    surface.set_clip(was)


# ============================================================================
# SECTION: Buttons (drawn this frame, clicked through _menu["buttons"])
# ============================================================================


def button(surface, rect, label, on_click, kind="button", active=False, enabled=True, small=False):
    """One button: the program's button skin in its kind's colour (button blue, go green, danger red, tab lit when active),
    greyed when not enabled; registered for this frame's clicks."""
    col = colours()
    rect = pygame.Rect(rect)
    hover = enabled and rect.collidepoint(_menu["pointer"])
    base = {"go": (40, 200, 90), "danger": (210, 50, 60)}.get(kind, col["button"])
    if kind == "tab" and active:
        base = col["ui"]
    if not enabled:
        base = (70, 70, 80)
    elif hover:
        base = tuple(min(255, int(v * 1.2) + 20) for v in base)
    try:
        import menu_skin
        menu_skin.draw_button(surface, base, rect)
    except Exception as exc:
        _carried("organizer_menu.button: the program's button skin", exc)
        pygame.draw.rect(surface, base, rect, border_radius=6)
    if kind == "tab" and active:
        pygame.draw.rect(surface, col["green"], rect, 2, border_radius=6)
    size = SMALL_FONT_PX if small else FONT_PX
    text = font(size).render(fit_text(label, size, rect.w - 8), True, (255, 255, 255) if enabled else (150, 150, 160))
    surface.blit(text, text.get_rect(center=rect.center))
    if enabled and on_click is not None:
        _menu["buttons"].append((rect, on_click))
    _menu["shown"].append((label, rect, enabled, active))
    return rect


# WARNING: owner 2026-12-18 ("missing proper arrow UI", with console_arrow.png): the Organizer's arrows are the program's chrome console arrow, as on the Games menu: see-through when there is nowhere to go, tinted the theme colour under the pointer.
_arrow_art = {"raw": "MISS", "made": {}}
ARROW_OFF_ALPHA = getattr(_gov, "GAME_NAV_ARROW_DISABLED_ALPHA", 90) if _gov is not None else 90


def _arrow_picture(direction, long_px, state):
    """The chrome arrow (assets/images/controls/console_arrow.png) `long_px` across, turned to `direction` ("left", "right" or "down"), for `state` ("normal", "lit" or "off"); None when the picture is missing."""
    if _arrow_art["raw"] == "MISS":
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "images", "controls", "console_arrow.png")
        try:
            _arrow_art["raw"] = pygame.image.load(path).convert_alpha() if os.path.isfile(path) else None
        except Exception as exc:
            _carried("organizer_menu._arrow_picture", exc)
            _arrow_art["raw"] = None
    raw = _arrow_art["raw"]
    if raw is None or long_px <= 0:
        return None
    tint = tuple(colours()["ui"]) if state == "lit" else None
    key = (direction, int(long_px), state, tint)
    pic = _arrow_art["made"].get(key)
    if pic is None:
        if len(_arrow_art["made"]) >= 32:
            _arrow_art["made"].clear()
        pic = pygame.transform.smoothscale(raw, (int(long_px), max(1, round(raw.get_height() * long_px / raw.get_width()))))
        pic = pygame.transform.rotate(pic, {"left": 90, "down": 180}.get(direction, -90))
        if tint is not None:
            pic = pic.copy()
            pic.fill(tint[:3] + (255,), special_flags=pygame.BLEND_RGBA_MULT)
        elif state == "off":
            pic = pic.copy()
            pic.fill((255, 255, 255, ARROW_OFF_ALPHA), special_flags=pygame.BLEND_RGBA_MULT)
        _arrow_art["made"][key] = pic
    return pic


def tree_arrow(surface, midleft, size, is_open, colour=None):
    """A folder row's open or closed mark in a tree: the chrome arrow pointing right (closed) or down (open), centred in a box `size` across from `midleft`; a plain ">" or "v" when the picture is missing. Returns the box's width."""
    # WARNING: owner 2026-12-19 ("add the right arrows to the explorer in the organizer and scrapers"): the trees drew a typed ">" and "v"; they use the program's chrome arrow, as the console picker beside them does.
    box = pygame.Rect(0, 0, size, size)
    box.midleft = midleft
    pic = _arrow_picture("down" if is_open else "right", size, "normal")
    if pic is None:
        mark = font(SMALL_FONT_PX).render("v" if is_open else ">", True, colour or colours()["text"])
        surface.blit(mark, mark.get_rect(center=box.center))
    else:
        surface.blit(pic, pic.get_rect(center=box.center))
    return box.w


def arrow_button(surface, rect, direction, on_click, enabled=True):
    """A chrome arrow ("left" or "right") filling rect, clicked like a button; a plain "<" or ">" button when the picture is missing."""
    rect = pygame.Rect(rect)
    mark = "<" if direction == "left" else ">"
    hover = enabled and rect.collidepoint(_menu["pointer"])
    # WARNING: the picture is turned on its side, so its long side runs up and down the box.
    pic = _arrow_picture(direction, rect.h, "lit" if hover else "normal" if enabled else "off")
    if pic is not None and pic.get_width() > rect.w:
        pic = _arrow_picture(direction, max(1, int(rect.h * rect.w / pic.get_width())), "lit" if hover else "normal" if enabled else "off")
    if pic is None:
        return button(surface, rect, mark, on_click, enabled=enabled)
    surface.blit(pic, pic.get_rect(center=rect.center))
    if enabled and on_click is not None:
        _menu["buttons"].append((rect, on_click))
    _menu["shown"].append((mark, rect, enabled, False))
    return rect


def button_width(label, small=False):
    return font(SMALL_FONT_PX if small else FONT_PX).size(label)[0] + 26


def label(surface, pos, text, size=FONT_PX, colour=None, anchor="topleft", bold=True):
    img = font(size, bold).render(str(text), True, colour or colours()["text"])
    r = img.get_rect(**{anchor: pos})
    surface.blit(img, r)
    return r


def sweep_block(rect, now=None):
    """Where the moving block sits in a load bar with no count yet: a third of the bar, going end to end and back."""
    rect = pygame.Rect(rect)
    w = max(rect.h, int(rect.w * LOAD_BLOCK_FRAC))
    t = ((time.monotonic() if now is None else now) % LOAD_BLOCK_PERIOD_S) / LOAD_BLOCK_PERIOD_S * 2.0
    phase = 2.0 - t if t > 1.0 else t
    return pygame.Rect(rect.x + int((rect.w - w) * phase), rect.y, w, rect.h)


def load_bar(surface, rect, fraction):
    """The program's green load bar (as every load bar): the track, and the green part done; None while nothing runs leaves it empty; SWEEP while work runs with no count yet draws a block going end to end."""
    rect = pygame.Rect(rect)
    pygame.draw.rect(surface, (30, 30, 36), rect, border_radius=rect.h // 2)
    if fraction == SWEEP:
        # WARNING: owner 2026-12-19: "its suppose to be a block that goes back and forth from end to end not it load back and forth from empty to full".
        pygame.draw.rect(surface, colours()["green"], sweep_block(rect), border_radius=rect.h // 2)
    elif fraction is not None:
        # WARNING: owner 2026-12-25 ("stop removing our starting of the load bar. it is suppose to have a tiny bit there from the start, to show it started"; then "nothing is scanning right now ... why is it acting like it started a scan in the load bar"): None means nothing runs and the bar stands empty; any number, 0 included, means work has started and the bar shows at least its round start, one bar-height wide, and fills from there.
        done = rect.copy()
        done.w = max(rect.h, int(rect.w * min(1.0, max(0.0, float(fraction or 0.0)))))
        pygame.draw.rect(surface, colours()["green"], done, border_radius=rect.h // 2)
    pygame.draw.rect(surface, colours()["border"], rect, 1, border_radius=rect.h // 2)


_scroll_art = {"raw": {}, "made": {}}


def _scroll_picture(name, w, h):
    """The owner's scroll bar picture (assets/images/controls/scroll_<name>.png) made w x h: the arrows fitted to the width, the track and thumb stretched in their middle only so their rounded ends keep their shape; None when the picture is missing."""
    if name not in _scroll_art["raw"]:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "images", "controls", "scroll_%s.png" % name)
        try:
            _scroll_art["raw"][name] = pygame.image.load(path).convert_alpha() if os.path.isfile(path) else None
        except Exception as exc:
            _carried("organizer_menu._scroll_picture", exc)
            _scroll_art["raw"][name] = None
    raw = _scroll_art["raw"][name]
    w, h = int(w), int(h)
    if raw is None or w <= 0 or h <= 0:
        return None
    key = (name, w, h)
    pic = _scroll_art["made"].get(key)
    if pic is None:
        if len(_scroll_art["made"]) >= 64:
            _scroll_art["made"].clear()
        if name in ("up", "down"):
            pic = pygame.transform.smoothscale(raw, (w, h))
        else:
            native = pygame.transform.smoothscale(raw, (w, max(1, round(raw.get_height() * w / float(raw.get_width())))))
            cap = min(native.get_height() // 2, max(1, round(w * SCROLL_CAP_OF_WIDTH)), h // 2)
            pic = pygame.Surface((w, h), pygame.SRCALPHA)
            pic.blit(native, (0, 0), (0, 0, w, cap))
            pic.blit(native, (0, h - cap), (0, native.get_height() - cap, w, cap))
            middle = native.subsurface((0, cap, w, max(1, native.get_height() - 2 * cap)))
            if h - 2 * cap > 0:
                pic.blit(pygame.transform.smoothscale(middle, (w, h - 2 * cap)), (0, cap))
        _scroll_art["made"][key] = pic
    return pic


def scrollbar(surface, rect, first, shown, total, key):
    """A scroll bar for a list: the owner's up and down arrows at its ends (a click moves one row), its track between them, and its thumb, dragged to move the list (drag key `key`); the thumb fills the track while everything fits and gets smaller the more there is to scroll. Returns the thumb rect, or None when nothing can scroll."""
    # WARNING: owner 2026-12-19 ("make these match our button color and use these", scroll_up/down/thumb/track.png): every Organizer scroll bar is drawn from these pictures, in the button blue; a plain bar is drawn only when they are missing.
    # WARNING: owner 2026-12-19 ("make sure your putting those scroll bars inside the border lines for the scroll bars and not replacing the lines"): the bar keeps its border line and the pictures sit inside it.
    outer = pygame.Rect(rect)
    pygame.draw.rect(surface, (25, 25, 32), outer)
    pygame.draw.rect(surface, colours()["border"], outer, 1)
    rect = outer.inflate(-2 * SCROLL_INSET_PX, -2 * SCROLL_INSET_PX)
    can = total > shown and total > 0
    arrow_h = min(rect.h // 4, round(rect.w * SCROLL_ARROW_OF_WIDTH))
    up_pic, down_pic = _scroll_picture("up", rect.w, arrow_h), _scroll_picture("down", rect.w, arrow_h)
    track = pygame.Rect(rect.x, rect.y + arrow_h, rect.w, rect.h - 2 * arrow_h) if up_pic is not None and down_pic is not None else rect
    track_pic = _scroll_picture("track", track.w, track.h)
    if track_pic is not None:
        surface.blit(track_pic, track.topleft)
    if track is not rect:
        surface.blit(up_pic, rect.topleft)
        surface.blit(down_pic, (rect.x, rect.bottom - arrow_h))
        if can:
            _menu["buttons"].append((pygame.Rect(rect.x, rect.y, rect.w, arrow_h), ("step", key, -1, total - shown)))
            _menu["buttons"].append((pygame.Rect(rect.x, rect.bottom - arrow_h, rect.w, arrow_h), ("step", key, 1, total - shown)))
    if not can:
        # WARNING: owner 2026-12-19 ("the scroll bar ... is blank until it can scroll, it should be a full highlight until it can scroll"): the thumb fills the track, with nothing to drag.
        thumb = track.copy()
    else:
        h = max(20, int(track.h * shown / float(total)))
        thumb = pygame.Rect(track.x, track.y + int((track.h - h) * first / float(max(1, total - shown))), track.w, h)
    thumb_pic = _scroll_picture("thumb", thumb.w, thumb.h)
    if thumb_pic is not None:
        surface.blit(thumb_pic, thumb.topleft)
    else:
        pygame.draw.rect(surface, colours()["ui"], thumb.inflate(-4, 0), border_radius=4)
    if not can:
        return None
    _menu["buttons"].append((thumb, ("drag", key, track, shown, total)))
    return thumb


def _step_scroll(key, d, rows):
    """An arrow of a scroll bar was clicked: its list moves one row."""
    if key == "sheet" and _menu["popup"]:
        _menu["popup"]["first"] = max(0, min(rows, _menu["popup"]["first"] + d))
        return
    page = _page(_menu["tab"])
    page.scroll_to(key, max(0, min(rows, page.first_of(key) + d)))


def _carried(where, error):
    """A failure the menu carries past, written once per place and kind."""
    seen = _menu.setdefault("carried", set())
    k = (where, type(error).__name__)
    if k in seen:
        return
    seen.add(k)
    log.warning("[ORGANIZER] %s failed and was carried past: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Drawing the menu
# ============================================================================


def render(surface, region):
    """Draws the Organizer menu in `region` (the Main Menu panel's place in design pixels) of the design surface."""
    _menu["buttons"], _menu["shown"] = [], []
    col = colours()
    x, y, w, h = region
    panel = pygame.Surface((w, h), pygame.SRCALPHA)
    panel.fill(col["bg"] + (col["alpha"],))
    surface.blit(panel, (x, y))
    pygame.draw.rect(surface, col["border"], (x, y, w, h), 2)
    label(surface, (x + w // 2, y + 8), "MEDIA ORGANIZER", TITLE_PX, col["title"], anchor="midtop")
    tabs_y = y + 8 + TITLE_PX + 8
    tw = max(button_width("ORGANIZE"), button_width("SCRAPERS"))
    tx = x + GAP * 2
    for name in ("Organize", "Scrapers"):
        button(surface, (tx, tabs_y, tw, TAB_H), name.upper(), lambda n=name: show_tab(n), kind="tab", active=_menu["tab"] == name)
        tx += tw + GAP
    foot_y = y + h - GAP - BUTTON_H
    body = pygame.Rect(x + GAP * 2, tabs_y + TAB_H + GAP, w - GAP * 4, foot_y - GAP - (tabs_y + TAB_H + GAP))
    page = _page(_menu["tab"])
    page.draw(surface, body)
    left = page.foot_left()
    # WARNING: owner 2026-12-20 ("each page should have its close button, refresh and stop scans at the bottom"): a page gives one button or a list of them, (text, fn, kind[, enabled]), drawn left to right.
    bx = x + GAP * 2
    for b in ([left] if left and isinstance(left[0], str) else (left or [])):
        text, fn, kind = b[:3]
        button(surface, (bx, foot_y, button_width(text), BUTTON_H), text, fn, kind=kind, enabled=b[3] if len(b) > 3 else True)
        bx += button_width(text) + GAP
    button(surface, (x + w - GAP * 2 - button_width("CLOSE"), foot_y, button_width("CLOSE"), BUTTON_H), "CLOSE", close, kind="danger")
    if _menu["popup"]:
        _draw_popup(surface, region)


def wrap(text, size, width, bold=False):
    """The text broken into lines that fit `width` pixels (its own line breaks kept)."""
    f = font(size, bold)
    out = []
    for para in str(text).split("\n"):
        line = ""
        for word in para.split(" "):
            test = (line + " " + word) if line else word
            if f.size(test)[0] <= width or not line:
                line = test
            else:
                out.append(line)
                line = word
        out.append(line)
    return out


def _draw_popup(surface, region):
    """The sub menu shown: the only place that answers clicks while it shows."""
    col = colours()
    sh = _menu["popup"]
    _menu["buttons"] = []
    x, y, w, h = region
    shade = pygame.Surface((w, h), pygame.SRCALPHA)
    shade.fill((0, 0, 0, 150))
    surface.blit(shade, (x, y))
    lines = []
    inner_w = (w - 120) if sh["wide"] or sh["rows"] or sh["pairs"] else min(w - 120, 620)
    # WARNING: the lines are drawn in the box less its margins and the scroll bar's room (area below), so they are wrapped to that width.
    text_w = inner_w - 40 - SCROLL_W
    if sh.get("image"):
        lines.append(("image", sh["image"]))
    for line in wrap(sh["text"], SMALL_FONT_PX, text_w):
        lines.append(("text", line))
    for row in sh["rows"]:
        if row[0] == "choice":
            lines.append(row)
        elif row[0] == "heading":
            lines.append(("heading", row[1]))
        else:
            for line in wrap(row[1], SMALL_FONT_PX, text_w - 24):
                lines.append(("hint", line))
    for old, new in sh["pairs"]:
        for line in wrap(old, SMALL_FONT_PX, text_w):
            lines.append(("text", line))
        for line in wrap("->  " + new, SMALL_FONT_PX, text_w - 40):
            lines.append(("new", line))
    line_h = {"choice": SMALL_BUTTON_H + 6, "heading": HEADING_FONT_PX + 10, "image": SHEET_PICTURE_PX + 12}
    need = sum(line_h.get(k[0], SMALL_FONT_PX + 5) for k in lines) + (BUTTON_H + 12 if sh["box"] is not None else 0)
    head = 22 + HEADING_FONT_PX + 14
    foot = BUTTON_H + 28
    box_h = min(h - 40, head + need + foot + 10)
    box = pygame.Rect(0, 0, inner_w, box_h)
    box.center = (x + w // 2, y + h // 2)
    pygame.draw.rect(surface, col["bg"], box, border_radius=8)
    pygame.draw.rect(surface, col["border"], box, 2, border_radius=8)
    label(surface, (box.centerx, box.y + 18), sh["title"], HEADING_FONT_PX, col["title"], anchor="midtop")
    area = pygame.Rect(box.x + 20, box.y + head, box.w - 40 - SCROLL_W, box.h - head - foot)
    sh["area"] = area
    heights = [line_h.get(k[0], SMALL_FONT_PX + 5) for k in lines]
    first = max(0, min(sh["first"], len(lines) - 1)) if lines else 0
    sh["first"] = first
    clip = surface.get_clip()
    surface.set_clip(area)
    ly = area.y
    shown = 0
    for k in range(first, len(lines)):
        kind = lines[k][0]
        if ly + heights[k] > area.bottom and shown:
            break
        if kind == "choice":
            _draw_choice_row(surface, area.x, ly, area.w, lines[k])
        elif kind == "heading":
            label(surface, (area.x, ly + 6), lines[k][1].upper(), SMALL_FONT_PX, col["title"])
        elif kind == "image":
            pic = picture(lines[k][1], area.w, SHEET_PICTURE_PX)
            if pic is not None:
                surface.blit(pic, pic.get_rect(midtop=(area.centerx, ly + 2)))
        else:
            ink = {"hint": col["muted"], "new": col["ui"]}.get(kind, col["text"])
            label(surface, (area.x + (40 if kind == "new" else 24 if kind == "hint" else 0), ly), lines[k][1], SMALL_FONT_PX, ink, bold=False)
        ly += heights[k]
        shown += 1
    surface.set_clip(clip)
    if shown < len(lines) - first or first:
        scrollbar(surface, (area.right + 4, area.y, SCROLL_W, area.h), first, shown, len(lines), "sheet")
    if sh["box"] is not None:
        sh["box"].draw(surface, (area.x, min(ly + 6, area.bottom - BUTTON_H + 4), area.w, BUTTON_H - 4))
    # WARNING: owner 2026-12-18 ("rename,convert,sort, etc should say close at bottom right like every other sub menu, not a green done button bottom center"): a button of kind "close" is the red CLOSE at the bottom right; the others sit in the middle.
    middle = [b for b in sh["buttons"] if b[2] != "close"]
    corner = [b for b in sh["buttons"] if b[2] == "close"]
    bws = [button_width(b[0]) for b in middle]
    bx = box.centerx - (sum(bws) + GAP * (len(bws) - 1)) // 2
    placed = []
    for (text, fn, kind), bw in zip(middle, bws):
        placed.append((bx, bw, text, fn, kind))
        bx += bw + GAP
    cx = box.right - GAP * 2
    for text, fn, _kind in reversed(corner):
        bw = button_width(text)
        cx -= bw
        placed.append((cx, bw, text, fn, "danger"))
        cx -= GAP
    for bx, bw, text, fn, kind in placed:
        def press(fn=fn):
            close_sheet()
            if fn is not None:
                fn()
        button(surface, (bx, box.bottom - BUTTON_H - 14, bw, BUTTON_H), text, press, kind=kind)


def _draw_choice_row(surface, x, y, w, row):
    """One question of a sub menu: its words, then its choices; the one picked is lit."""
    _kind, words, choices, get, put = row
    label(surface, (x, y + SMALL_BUTTON_H // 2), words, SMALL_FONT_PX, anchor="midleft", bold=False)
    bx = x + min(300, w // 3)
    now = get()
    for value, text in choices:
        bw = font(SMALL_FONT_PX).size(text)[0] + 16
        if bx + bw > x + w:
            break
        button(surface, (bx, y, bw, SMALL_BUTTON_H), text, lambda v=value: put(v), kind="tab", active=value == now, small=True)
        bx += bw + 6


# ============================================================================
# SECTION: The pointer and the keys
# ============================================================================


def handle_event(event, pos):
    """One event while the menu is open; `pos` the pointer in design pixels (None for keys). Returns True: the menu took it."""
    if pos is not None:
        _menu["pointer"] = pos
    page = _page(_menu["tab"])
    if event.type == pygame.KEYDOWN:
        if _menu["focus"] is not None:
            _menu["focus"].key(event)
            return True
        if event.key == pygame.K_ESCAPE:
            if _menu["popup"]:
                close_sheet()
            elif not page.key(event):
                close()
            return True
        if not _menu["popup"]:
            page.key(event)
        return True
    if event.type == pygame.TEXTINPUT:
        if _menu["focus"] is not None:
            _menu["focus"].typed(event.text)
        return True
    if event.type == pygame.MOUSEMOTION:
        drag = _menu["drag"]
        if drag is not None:
            _drag_to(drag, pos)
        else:
            page.hover(pos)
        return True
    if event.type == pygame.MOUSEWHEEL:
        if _menu["popup"]:
            sh = _menu["popup"]
            sh["first"] = max(0, sh["first"] - event.y * WHEEL_ROWS)
        else:
            page.wheel(_menu["pointer"], -event.y * WHEEL_ROWS)
        return True
    if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
        for rect, fn in reversed(_menu["buttons"]):
            if rect.collidepoint(pos):
                if isinstance(fn, tuple) and fn[0] == "step":
                    _step_scroll(fn[1], fn[2], fn[3])
                    return True
                if isinstance(fn, tuple) and fn[0] == "drag":
                    _menu["drag"] = {"kind": "scroll", "key": fn[1], "track": fn[2], "shown": fn[3], "total": fn[4], "from": pos[1], "first": _menu["popup"]["first"] if fn[1] == "sheet" and _menu["popup"] else page.first_of(fn[1])}
                    return True
                _menu["focus"] = None
                fn()
                return True
        if _menu["popup"]:
            return True
        _menu["focus"] = None
        now = time.monotonic()
        last = _menu.get("last_click")
        double = bool(last) and now - last[0] <= DOUBLE_CLICK_S and abs(pos[0] - last[1][0]) <= 4 and abs(pos[1] - last[1][1]) <= 4
        _menu["last_click"] = None if double else (now, pos)
        page.press(pos, 1, double, pygame.key.get_mods())
        return True
    if event.type == pygame.MOUSEBUTTONDOWN and event.button == 3:
        if not _menu["popup"]:
            page.press(pos, 3, False, pygame.key.get_mods())
        return True
    if event.type == pygame.MOUSEBUTTONUP and event.button == 1:
        drag, _menu["drag"] = _menu["drag"], None
        if drag is not None and drag["kind"] != "scroll":
            page.drag_end(drag, pos)
        else:
            page.release(pos)
        return True
    return event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.KEYUP)


def start_drag(kind, **info):
    """A page starts a drag of its own (a column's divider, rows onto a folder)."""
    _menu["drag"] = dict(info, kind=kind)


def _drag_to(drag, pos):
    page = _page(_menu["tab"])
    if drag["kind"] == "scroll" and drag["key"] == "sheet" and _menu["popup"]:
        track = drag["track"]
        span = max(1, track.h - max(20, int(track.h * drag["shown"] / float(drag["total"]))))
        _menu["popup"]["first"] = max(0, drag["first"] + int(round((pos[1] - drag["from"]) * drag["total"] / float(span))))
        return
    if drag["kind"] == "scroll":
        track = drag["track"]
        span = max(1, track.h - max(20, int(track.h * drag["shown"] / float(drag["total"]))))
        rows = drag["total"] - drag["shown"]
        first = drag["first"] + int(round((pos[1] - drag["from"]) * rows / float(span)))
        page.scroll_to(drag["key"], max(0, min(rows, first)))
        return
    page.drag_to(drag, pos)


def divider_pointer_wanted():
    """True while the pointer is on a column divider or one is dragged: the program shows its double arrow there."""
    # WARNING: owner 2026-12-20 ("with the pop up, popping up, it should not allow column adjustments"): while a pop-up shows, the columns behind it cannot be dragged, so the double arrow never shows.
    if not _menu["open"] or _menu["popup"]:
        return False
    drag = _menu["drag"]
    if drag is not None and drag.get("kind") == "divider":
        return True
    try:
        on = _page(_menu["tab"]).on_divider(_menu["pointer"])
        return on is not None and on is not False
    except Exception as exc:
        _carried("organizer_menu.divider_pointer_wanted", exc)
        return False


def clipboard_text():
    """The text on the Windows clipboard ("" when there is none or it cannot be read); pygame's clipboard off Windows."""
    if os.name == "nt":
        try:
            import ctypes
            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            user32.GetClipboardData.restype = ctypes.c_void_p
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            if not user32.OpenClipboard(None):
                return ""
            try:
                handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
                if not handle:
                    return ""
                pointer = kernel32.GlobalLock(handle)
                try:
                    return ctypes.wstring_at(pointer) if pointer else ""
                finally:
                    kernel32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        except Exception as exc:
            _carried("organizer_menu.clipboard_text", exc)
            return ""
    try:
        return pygame.scrap.get_text() or ""
    except Exception as exc:
        _carried("organizer_menu.clipboard_text (pygame)", exc)
        return ""


def set_clipboard_text(text):
    """Puts text on the clipboard; False when it could not."""
    text = str(text or "")
    if os.name == "nt":
        try:
            import ctypes
            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
            data = ctypes.create_unicode_buffer(text)
            size = ctypes.sizeof(data)
            handle = kernel32.GlobalAlloc(0x0002, size)  # GMEM_MOVEABLE
            if not handle:
                return False
            pointer = kernel32.GlobalLock(handle)
            ctypes.memmove(pointer, data, size)
            kernel32.GlobalUnlock(handle)
            if not user32.OpenClipboard(None):
                return False
            try:
                user32.EmptyClipboard()
                return bool(user32.SetClipboardData(13, handle))
            finally:
                user32.CloseClipboard()
        except Exception as exc:
            _carried("organizer_menu.set_clipboard_text", exc)
            return False
    try:
        pygame.scrap.put_text(text)
        return True
    except Exception as exc:
        _carried("organizer_menu.set_clipboard_text (pygame)", exc)
        return False


class TextBox:
    """A line of text typed into (a name to look up, a new name): it holds the keys while it has the focus."""

    def __init__(self, on_enter=None, on_tab=None, in_sheet=False, hidden=False):
        self.text, self.on_enter, self.on_tab, self.caret, self.in_sheet, self.swallow = "", on_enter, on_tab, 0, in_sheet, None
        # WARNING: owner 2026-12-21 (the ScreenScraper account): a hidden box shows a dot for each letter and never copies its text out.
        self.hidden = bool(hidden)
        self.all_picked = False
        self._held = None

    def set(self, text):
        self.text = str(text)
        self.caret = len(self.text)
        self.all_picked = False

    def focus(self):
        _menu["focus"] = self
        try:
            pygame.key.start_text_input()
        except Exception as exc:
            _carried("organizer_menu.TextBox.focus", exc)

    def focused(self):
        return _menu["focus"] is self

    def typed(self, typed):
        if self.swallow is not None and typed == self.swallow:
            self.swallow = None
            return
        self.swallow = None
        if self.all_picked:
            self.text, self.caret, self.all_picked = "", 0, False
        self.text = self.text[:self.caret] + typed + self.text[self.caret:]
        self.caret += len(typed)

    # WARNING: owner 2026-12-18 ("i cant hold down the arrow and it move steady, have to click every time"): the program turns key repeat off (pygame.key.set_repeat(0, 0) in retro_tv_emulator.py) so its menus never race, so a text box repeats its own editing keys while one is held.
    _REPEATS = (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_BACKSPACE, pygame.K_DELETE)

    def repeat_held(self, now=None):
        """Repeats a held Left, Right, Backspace or Delete: after TEXT_REPEAT_DELAY_S, once every TEXT_REPEAT_EVERY_S while the key is still down and the box has the focus."""
        held = self._held
        if held is None:
            return
        if not self.focused():
            self._held = None
            return
        try:
            down = pygame.key.get_pressed()[held["key"]]
        except (IndexError, pygame.error):
            down = False
        if not down:
            self._held = None
            return
        now = time.monotonic() if now is None else now
        steps = 0
        while now >= held["next"] and steps < 8:
            self._edit(pygame.event.Event(pygame.KEYDOWN, key=held["key"], mod=held["mod"]))
            held["next"] += TEXT_REPEAT_EVERY_S
            steps += 1
        if now >= held["next"]:
            held["next"] = now + TEXT_REPEAT_EVERY_S

    def key(self, event):
        if event.key in self._REPEATS:
            self._held = {"key": event.key, "mod": getattr(event, "mod", 0), "next": time.monotonic() + TEXT_REPEAT_DELAY_S}
        else:
            self._held = None
        self._edit(event)

    def _edit(self, event):
        self.swallow = None
        picked, self.all_picked = self.all_picked, False
        # WARNING: Wine test 2026-12-18: Ctrl+A did nothing, so a new name typed to fix one was added to the old one; Ctrl+A picks the whole text and the next letter, Backspace or Delete replaces it.
        ctrl = (getattr(event, "mod", 0) or pygame.key.get_mods()) & pygame.KMOD_CTRL
        if event.key == pygame.K_a and ctrl:
            self.all_picked, self.caret = bool(self.text), len(self.text)
            return
        # WARNING: owner 2026-12-18 ("cant copy paste in API code"): Ctrl+V pastes (one line: line breaks dropped, spaces at either end trimmed, as a copied key often carries them), replacing the whole text when Ctrl+A picked it; Ctrl+C copies the whole text, Ctrl+X cuts it.
        if event.key == pygame.K_v and ctrl:
            pasted = " ".join(clipboard_text().replace("\r", "\n").split("\n")).strip()
            if pasted:
                if picked:
                    self.text, self.caret = "", 0
                self.text = self.text[:self.caret] + pasted + self.text[self.caret:]
                self.caret += len(pasted)
            else:
                self.all_picked = picked
            return
        if event.key in (pygame.K_c, pygame.K_x) and ctrl:
            if self.hidden:
                self.all_picked = picked
                return
            if self.text and set_clipboard_text(self.text) and event.key == pygame.K_x:
                self.text, self.caret = "", 0
            else:
                self.all_picked = picked
            return
        if picked and event.key in (pygame.K_BACKSPACE, pygame.K_DELETE):
            self.text, self.caret = "", 0
            return
        if picked and event.key not in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_HOME, pygame.K_END, pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_ESCAPE, pygame.K_TAB):
            self.all_picked = True
        if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            _menu["focus"] = None
            if self.on_enter:
                self.on_enter(self.text)
        elif event.key == pygame.K_ESCAPE:
            _menu["focus"] = None
            if self.on_tab:
                self.on_tab(None)
        elif event.key == pygame.K_TAB and self.on_tab:
            _menu["focus"] = None
            self.on_tab(-1 if pygame.key.get_mods() & pygame.KMOD_SHIFT else 1)
        elif event.key == pygame.K_BACKSPACE and self.caret > 0:
            self.text = self.text[:self.caret - 1] + self.text[self.caret:]
            self.caret -= 1
        elif event.key == pygame.K_DELETE:
            self.text = self.text[:self.caret] + self.text[self.caret + 1:]
        elif event.key == pygame.K_LEFT:
            self.caret = max(0, self.caret - 1)
        elif event.key == pygame.K_RIGHT:
            self.caret = min(len(self.text), self.caret + 1)
        elif event.key == pygame.K_HOME:
            self.caret = 0
        elif event.key == pygame.K_END:
            self.caret = len(self.text)

    def draw(self, surface, rect):
        self.repeat_held()
        col = colours()
        rect = pygame.Rect(rect)
        pygame.draw.rect(surface, col["field"], rect)
        pygame.draw.rect(surface, col["border"] if self.focused() else col["muted"], rect, 1)
        f = font(FONT_PX, False)
        shown = "*" * len(self.text) if self.hidden else self.text
        while shown and f.size(shown)[0] > rect.w - 10:
            shown = shown[1:]
        if self.all_picked and shown:
            pygame.draw.rect(surface, col["pick"], (rect.x + 4, rect.y + 3, f.size(shown)[0] + 2, rect.h - 6))
        surface.blit(f.render(shown, True, col["text"]), (rect.x + 5, rect.y + (rect.h - f.get_height()) // 2))
        if self.focused() and int(time.monotonic() * 2) % 2 == 0:
            cx = rect.x + 5 + f.size(shown[:max(0, len(shown) - (len(self.text) - self.caret))])[0]
            pygame.draw.line(surface, col["text"], (cx, rect.y + 4), (cx, rect.bottom - 4))
        _menu["buttons"].append((rect, self.focus))


# ============================================================================
# SECTION: Pictures (made on threads, kept)
# ============================================================================

_pictures = {}
_pictures_lock = threading.Lock()
# WARNING: the fallback number below must match ORGANIZER_PICTURES_KEPT in performance_governor.py; it is used only when that module fails to import.
PICTURES_KEPT = getattr(_gov, "ORGANIZER_PICTURES_KEPT", 6000) if _gov is not None else 6000


def picture(path, box_w, box_h, stretch=False):
    """A picture fitted inside box_w x box_h (stretched or shrunk to exactly that size with stretch), kept by path, size and its file's time; None when it cannot be read."""
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    key = (path, int(box_w), int(box_h), stamp, bool(stretch))
    with _pictures_lock:
        if key in _pictures:
            # WARNING: a picture used again moves to the end, so the ones on screen are the last let go.
            img = _pictures.pop(key)
            _pictures[key] = img
            return img
    try:
        img = pygame.image.load(path)
        img = fit_picture(img, box_w, box_h, stretch=stretch)
    except Exception as exc:
        _carried("organizer_menu.picture: %s" % os.path.basename(path), exc)
        img = None
    with _pictures_lock:
        # WARNING: owner 2026-12-20 ("cache existing known game, video, music images ... and hang on to them"): the pictures kept are let go oldest first, past PICTURES_KEPT, not all at once.
        while len(_pictures) >= max(1, int(PICTURES_KEPT)):
            _pictures.pop(next(iter(_pictures)))
        _pictures[key] = img
    return img


def fit_picture(img, box_w, box_h, stretch=False):
    # WARNING: Wine test 2026-12-18: a box art kept as a palette (8-bit) PNG, as many Libretro boxes are, could not be scaled ("Only 24-bit or 32-bit surfaces can be smoothly scaled") and the Organizer showed no cover; it is made 32-bit first (a copy, so this works on any thread, with or without a window).
    if img.get_bitsize() not in (24, 32):
        full = pygame.Surface(img.get_size(), pygame.SRCALPHA, 32)
        full.blit(img, (0, 0))
        img = full
    if stretch:
        # WARNING: owner 2026-12-22 ("pick a size for each games cover art and stick with it. strectch or shrink to fit if its not the same size"): a game cover is drawn at the one cover size, whatever shape its file is.
        return pygame.transform.smoothscale(img, (max(1, int(box_w)), max(1, int(box_h))))
    w, h = img.get_size()
    s = min(box_w / float(max(1, w)), box_h / float(max(1, h)))
    return pygame.transform.smoothscale(img, (max(1, int(w * s)), max(1, int(h * s))))
