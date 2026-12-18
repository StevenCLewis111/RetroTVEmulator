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
SMALL_FONT_PX = getattr(_gov, "ORGANIZER_MENU_SMALL_FONT_PX", 13) if _gov is not None else 13
HEADING_FONT_PX = getattr(_gov, "ORGANIZER_MENU_HEADING_FONT_PX", 17) if _gov is not None else 17
ROW_PX = getattr(_gov, "ORGANIZER_MENU_ROW_PX", 26) if _gov is not None else 26
SCROLL_W = getattr(_gov, "ORGANIZER_MENU_SCROLL_W", 14) if _gov is not None else 14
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


def button_width(label, small=False):
    return font(SMALL_FONT_PX if small else FONT_PX).size(label)[0] + 26


def label(surface, pos, text, size=FONT_PX, colour=None, anchor="topleft", bold=True):
    img = font(size, bold).render(str(text), True, colour or colours()["text"])
    r = img.get_rect(**{anchor: pos})
    surface.blit(img, r)
    return r


def load_bar(surface, rect, fraction):
    """The program's green load bar (as every load bar): the track, and the green part done."""
    rect = pygame.Rect(rect)
    pygame.draw.rect(surface, (30, 30, 36), rect, border_radius=rect.h // 2)
    if fraction is not None and fraction > 0:
        done = rect.copy()
        done.w = max(rect.h, int(rect.w * min(1.0, fraction)))
        pygame.draw.rect(surface, colours()["green"], done, border_radius=rect.h // 2)
    pygame.draw.rect(surface, colours()["border"], rect, 1, border_radius=rect.h // 2)


def scrollbar(surface, rect, first, shown, total, key):
    """A scroll bar for a list: its thumb dragged moves the list (drag key `key`); returns the thumb rect or None."""
    rect = pygame.Rect(rect)
    pygame.draw.rect(surface, (25, 25, 32), rect)
    pygame.draw.rect(surface, colours()["border"], rect, 1)
    if total <= shown or total <= 0:
        return None
    h = max(20, int(rect.h * shown / float(total)))
    y = rect.y + int((rect.h - h) * first / float(max(1, total - shown)))
    thumb = pygame.Rect(rect.x + 2, y, rect.w - 4, h)
    pygame.draw.rect(surface, colours()["ui"], thumb, border_radius=4)
    _menu["buttons"].append((thumb, ("drag", key, rect, shown, total)))
    return thumb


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
    if left:
        text, fn, kind = left
        button(surface, (x + GAP * 2, foot_y, button_width(text), BUTTON_H), text, fn, kind=kind)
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
    bws = [button_width(b[0]) for b in sh["buttons"]]
    bx = box.centerx - (sum(bws) + GAP * (len(bws) - 1)) // 2
    for (text, fn, kind), bw in zip(sh["buttons"], bws):
        def press(fn=fn):
            close_sheet()
            if fn is not None:
                fn()
        button(surface, (bx, box.bottom - BUTTON_H - 14, bw, BUTTON_H), text, press, kind=kind)
        bx += bw + GAP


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
    if not _menu["open"]:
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


class TextBox:
    """A line of text typed into (a name to look up, a new name): it holds the keys while it has the focus."""

    def __init__(self, on_enter=None, on_tab=None, in_sheet=False):
        self.text, self.on_enter, self.on_tab, self.caret, self.in_sheet, self.swallow = "", on_enter, on_tab, 0, in_sheet, None
        self.all_picked = False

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

    def key(self, event):
        self.swallow = None
        picked, self.all_picked = self.all_picked, False
        # WARNING: Wine test 2026-12-18: Ctrl+A did nothing, so a new name typed to fix one was added to the old one; Ctrl+A picks the whole text and the next letter, Backspace or Delete replaces it.
        if event.key == pygame.K_a and (getattr(event, "mod", 0) or pygame.key.get_mods()) & pygame.KMOD_CTRL:
            self.all_picked, self.caret = bool(self.text), len(self.text)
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
        col = colours()
        rect = pygame.Rect(rect)
        pygame.draw.rect(surface, col["field"], rect)
        pygame.draw.rect(surface, col["border"] if self.focused() else col["muted"], rect, 1)
        f = font(FONT_PX, False)
        shown = self.text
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


def picture(path, box_w, box_h):
    """A picture fitted inside box_w x box_h, kept by path, size and its file's time; None when it cannot be read."""
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return None
    key = (path, int(box_w), int(box_h), stamp)
    with _pictures_lock:
        if key in _pictures:
            return _pictures[key]
    try:
        img = pygame.image.load(path)
        img = fit_picture(img, box_w, box_h)
    except Exception as exc:
        _carried("organizer_menu.picture: %s" % os.path.basename(path), exc)
        img = None
    with _pictures_lock:
        if len(_pictures) > 1500:
            _pictures.clear()
        _pictures[key] = img
    return img


def fit_picture(img, box_w, box_h):
    # WARNING: Wine test 2026-12-18: a box art kept as a palette (8-bit) PNG, as many Libretro boxes are, could not be scaled ("Only 24-bit or 32-bit surfaces can be smoothly scaled") and the Organizer showed no cover; it is made 32-bit first (a copy, so this works on any thread, with or without a window).
    if img.get_bitsize() not in (24, 32):
        full = pygame.Surface(img.get_size(), pygame.SRCALPHA, 32)
        full.blit(img, (0, 0))
        img = full
    w, h = img.get_size()
    s = min(box_w / float(max(1, w)), box_h / float(max(1, h)))
    return pygame.transform.smoothscale(img, (max(1, int(w * s)), max(1, int(h * s))))
