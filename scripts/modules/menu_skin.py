"""
Owns: the menus' glowing pictures (owner 2026-12-09: "use the button UI from the organizer and replace my menu buttons in the retro tv emulator app with them ... all of them, even the black ones", "use the attached ui for toggle replacement too. slider replacement ... slider has a highlighted and not highlighted circle. highlight color would match theme").
Every button the menus fill keeps its own colour (blue, red, green, greyed, black) and is drawn as the glowing bar picture in that colour; every on/off switch is the switch picture (off, on, greyed); a slider is the glowing track with its knob, the blue ball in the theme's highlight colour while it is picked. The pictures live in assets/images/controls: menu_button.png, toggle_off.png, toggle_on.png, menu_slider_track.png, menu_slider_fill.png, menu_slider_knob.png, ball_blue.png.
Does not own: where a button sits, its words, its focus border or what pressing it does (ui.py), the arrow buttons (ui._menu_arrow_picture), or any non-menu drawing (the TV guide, the loading screen, the games list of Channel 03).
"""
import colorsys
import logging
import os

import pygame

import cache_manager

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _gov_error:
    _gov = None
    log.warning("[MENU SKIN] could not import performance_governor, using the fallback values written in menu_skin.py: %s", _gov_error)

try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Tunables
# ============================================================================

# WARNING: the fallback numbers below must match MENU_SKIN_* in performance_governor.py; they are used only when that module fails to import.
BUTTON_CAP_SHARE = _gov.MENU_SKIN_BUTTON_CAP_SHARE if _gov is not None else 0.42
DARKEST_SHARE = _gov.MENU_SKIN_DARKEST_SHARE if _gov is not None else 0.1
BUTTON_MIN_H = _gov.MENU_SKIN_BUTTON_MIN_H if _gov is not None else 14
BUTTON_MAX_H = _gov.MENU_SKIN_BUTTON_MAX_H if _gov is not None else 120
BUTTON_MIN_W = _gov.MENU_SKIN_BUTTON_MIN_W if _gov is not None else 18
TOGGLE_ASPECT_MIN = _gov.MENU_SKIN_TOGGLE_ASPECT_MIN if _gov is not None else 1.5
TOGGLE_ASPECT_MAX = _gov.MENU_SKIN_TOGGLE_ASPECT_MAX if _gov is not None else 2.8
GREYED_BRIGHTNESS = _gov.MENU_SKIN_GREYED_BRIGHTNESS if _gov is not None else 0.55
KNOB_SHARE = _gov.MENU_SKIN_KNOB_SHARE if _gov is not None else 2.6
CACHE_ENTRIES = _gov.MENU_SKIN_CACHE_ENTRIES if _gov is not None else 256
DOT_FILL_SHARE = _gov.MENU_SKIN_DOT_FILL_SHARE if _gov is not None else 0.62
LIGHT_SHARE = _gov.MENU_SKIN_LIGHT_SHARE if _gov is not None else 1.6
TILE_CORNER_SHARE = _gov.MENU_SKIN_TILE_CORNER_SHARE if _gov is not None else 0.26
BORDER_SHARE = _gov.MENU_SKIN_BORDER_SHARE if _gov is not None else 0.14
BORDER_GAP_PX = _gov.MENU_SKIN_BORDER_GAP_PX if _gov is not None else 1

PICTURES = ("menu_button", "toggle_off", "toggle_on", "menu_slider_track", "menu_slider_fill", "menu_slider_knob", "ball_blue", "dot_ring", "dot_green", "dot_red")

_raw = {}
_scaled = cache_manager.small_memo("menu skin pictures", CACHE_ENTRIES)
_base_colour = {}
_state = {"on": False, "palette": None, "switches": None, "last_switch": None, "drawn": {}}


# ============================================================================
# SECTION: The pictures
# ============================================================================

def _controls_dir():
    import media
    return os.path.join(media.resolve_main_dir(), "images", "controls")


def picture(name):
    """One of the skin's pictures as loaded, or None when it is missing (the menus then draw their plain shapes)."""
    if name not in _raw:
        pic = None
        path = os.path.join(_controls_dir(), name + ".png")
        try:
            if os.path.isfile(path):
                pic = pygame.image.load(path)
                if pygame.display.get_init() and pygame.display.get_surface() is not None:
                    pic = pic.convert_alpha()
            else:
                log.warning("[MENU SKIN] %s is missing; the menus draw that part plain", path)
        except Exception as load_error:
            log.warning("[MENU SKIN] %s could not be loaded; the menus draw that part plain: %s", path, load_error)
            pic = None
        _raw[name] = pic
    return _raw[name]


def available():
    """True when the button picture is there (the skin is drawn), False when the menus keep their plain shapes."""
    return picture("menu_button") is not None


def _stretch(pic, w, h, cap_share):
    """pic resized to w x h with each round end kept its shape (the end is cap_share of the height); only the middle stretches."""
    pw, ph = pic.get_size()
    scale = h / float(ph)
    cap_src = max(1, int(round(cap_share * ph)))
    cap = min(max(1, int(round(cap_src * scale))), w // 2)
    middle = max(1, w - 2 * cap)
    out = pygame.Surface((2 * cap + middle, h), pygame.SRCALPHA)
    out.blit(pygame.transform.smoothscale(pic.subsurface((0, 0, cap_src, ph)), (cap, h)), (0, 0))
    out.blit(pygame.transform.smoothscale(pic.subsurface((cap_src, 0, pw - 2 * cap_src, ph)), (middle, h)), (cap, 0))
    out.blit(pygame.transform.smoothscale(pic.subsurface((pw - cap_src, 0, cap_src, ph)), (cap, h)), (cap + middle, 0))
    return out


def _mean_hsv(pic):
    """The picture's own colour (hue, saturation, value), weighted by how solid each pixel is."""
    key = id(pic)
    if key not in _base_colour:
        import numpy  # noqa: F401 (pygame.surfarray reads the picture through numpy; a missing numpy fails here, by name)
        rgb = pygame.surfarray.array3d(pic).astype("float32") / 255.0
        alpha = pygame.surfarray.array_alpha(pic).astype("float32") / 255.0
        weight = alpha.sum() or 1.0
        r, g, b = ((rgb[..., i] * alpha).sum() / weight for i in range(3))
        _base_colour[key] = colorsys.rgb_to_hsv(r, g, b)
    return _base_colour[key]


def recolour(surf, colour, base):
    """A copy of surf turned to colour: every pixel takes the colour's hue, its saturation and brightness scaled the way the colour differs from the picture's own (base, its mean hue, saturation and value); a black colour keeps DARKEST_SHARE of the picture's glow."""
    import numpy as np
    out = surf.copy()
    th, ts, tv = colorsys.rgb_to_hsv(*(c / 255.0 for c in colour[:3]))
    _bh, bs, bv = base
    s_scale = ts / bs if bs > 0.01 else 0.0
    v_scale = max(DARKEST_SHARE, tv / bv if bv > 0.01 else 1.0)
    pixels = pygame.surfarray.pixels3d(out)
    rgb = pixels.astype("float32") / 255.0
    mx = rgb.max(axis=2)
    mn = rgb.min(axis=2)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0.0)
    val = np.clip(mx * v_scale, 0.0, 1.0)
    sat = np.clip(sat * s_scale, 0.0, 1.0)
    hue = np.full(mx.shape, th, dtype="float32")
    i = np.floor(hue * 6.0).astype("int32") % 6
    f = hue * 6.0 - np.floor(hue * 6.0)
    p, q, t = val * (1 - sat), val * (1 - sat * f), val * (1 - sat * (1 - f))
    choices = [(val, t, p), (q, val, p), (p, val, t), (p, q, val), (t, p, val), (val, p, q)]
    for channel in range(3):
        pixels[..., channel] = (np.select([i == k for k in range(6)], [c[channel] for c in choices]) * 255).astype("uint8")
    del pixels
    return out


def button_surface(colour, w, h):
    """The glowing bar picture w x h in colour, or None when the picture is missing."""
    pic = picture("menu_button")
    if pic is None or w <= 0 or h <= 0:
        return None
    key = ("button", tuple(colour[:3]), int(w), int(h))
    surf = _scaled.get(key)
    if surf is None:
        surf = recolour(_stretch(pic, int(w), int(h), BUTTON_CAP_SHARE), colour, _mean_hsv(pic))
        _scaled[key] = surf
    return surf


def switch_surface(on, greyed, w, h):
    """The on/off switch picture w x h (greyed: dimmed and drained of colour), or None when it is missing."""
    pic = picture("toggle_on" if on else "toggle_off")
    if pic is None or w <= 0 or h <= 0:
        return None
    key = ("switch", bool(on), bool(greyed), int(w), int(h))
    surf = _scaled.get(key)
    if surf is None:
        surf = pygame.transform.smoothscale(pic, (int(w), int(h)))
        if greyed:
            surf = recolour(surf, (int(255 * GREYED_BRIGHTNESS),) * 3, _mean_hsv(pic))
        _scaled[key] = surf
    return surf


def knob_surface(size, picked, highlight):
    """The slider's round knob, size pixels across: the white knob, or the blue ball turned to the theme's highlight colour while the slider is picked."""
    pic = picture("ball_blue" if picked else "menu_slider_knob")
    if pic is None or size <= 0:
        return None
    key = ("knob", bool(picked), tuple(highlight[:3]) if picked else None, int(size))
    surf = _scaled.get(key)
    if surf is None:
        surf = pygame.transform.smoothscale(pic, (int(size), int(size)))
        if picked:
            surf = recolour(surf, highlight, _mean_hsv(pic))
        _scaled[key] = surf
    return surf


# ============================================================================
# SECTION: Drawing
# ============================================================================

_corner_share = []


def _picture_corner_share():
    """The button picture's own corner radius as a share of its height, read from its outline: the first row down from the top where the outline reaches the picture's left edge."""
    if not _corner_share:
        share = 0.2
        pic = picture("menu_button")
        if pic is not None:
            try:
                alpha = pygame.surfarray.array_alpha(pic)
                h = pic.get_height()
                for y in range(h // 2):
                    if alpha[:2, y].max() > 128:
                        share = y / float(h)
                        break
            except Exception as read_error:
                _log_swallowed("menu_skin._picture_corner_share: reading the button picture's outline", read_error)
        _corner_share.append(share)
    return _corner_share[0]


def button_corner(h):
    """The corner radius of the glowing bar picture drawn h pixels tall (its round ends), as the picture itself is drawn."""
    return max(2, int(round(h * _picture_corner_share())))


def face_rect(rect):
    """The part of a glowing button inside its border (the glow, the bright rim and its dark edge), where a picture or words can sit without running onto the border."""
    # WARNING: owner 2026-12-10: "the game icons, some are too big for the new buttons ... bc of the border there is less space for the logos"
    rect = pygame.Rect(rect)
    border = int(round(rect.h * BORDER_SHARE)) + BORDER_GAP_PX
    return rect.inflate(-2 * border, -2 * border) if rect.w > 2 * border and rect.h > 2 * border else rect


def tile_corner(h):
    """The highlight corner of a Games tab console tile h pixels tall."""
    # WARNING: owner 2026-12-09: "they are bigger and need more of a corner curve", then "22 looks good" on the 84 pixel tiles
    return max(2, int(round(h * TILE_CORNER_SHARE)))


def mark_tile(surface, rect):
    """Marks the picture just drawn at rect as a console tile, so a highlight round it takes tile_corner."""
    rect = pygame.Rect(rect)
    drawn = _state["drawn"].get(id(surface), [])
    for i in range(len(drawn) - 1, -1, -1):
        if drawn[i][0] == rect:
            drawn[i] = (rect, "tile")
            return


def corner_for(surface, rect, radius):
    """The corner radius a highlight around rect should have: the round ends of the picture drawn there (a button, a tab or a switch, inside the highlight or a few pixels smaller), else radius as asked."""
    # WARNING: owner 2026-12-09: "make sure the old highlights fit the new buttons. your going from square corners to round corners"
    if not _state["on"]:
        return radius
    r = pygame.Rect(rect)
    for drawn, pill in _state["drawn"].get(id(surface), ()):
        if abs(drawn.centerx - r.centerx) <= 2 and abs(drawn.centery - r.centery) <= 2 and 0 <= r.w - drawn.w <= 12 and 0 <= r.h - drawn.h <= 12:
            if pill == "tile":
                return tile_corner(drawn.h) + (r.h - drawn.h) // 2
            return r.h // 2 if pill else button_corner(r.h) + (r.h - drawn.h) // 2
    return radius


def _note_drawn(surface, rect, pill=False):
    _state["drawn"].setdefault(id(surface), []).append((pygame.Rect(rect), pill))


def draw_button(canvas, colour, rect, alpha=None):
    """Draws the glowing bar in colour over rect (alpha: the menu's see-through level); False when the picture is missing."""
    rect = pygame.Rect(rect)
    surf = button_surface(colour, rect.w, rect.h)
    if surf is None:
        return False
    if _state["on"]:
        _note_drawn(canvas, rect)
    if alpha is not None and alpha < 255:
        surf = surf.copy()
        surf.fill((255, 255, 255, int(alpha)), special_flags=pygame.BLEND_RGBA_MULT)
    canvas.blit(surf, rect.topleft)
    return True


def draw_switch(canvas, rect, on, greyed=False):
    """Draws the on/off switch picture over rect; False when the picture is missing."""
    rect = pygame.Rect(rect)
    surf = switch_surface(on, greyed, rect.w, rect.h)
    if surf is None:
        return False
    if _state["on"]:
        _note_drawn(canvas, rect, pill=True)
    canvas.blit(surf, rect.topleft)
    return True


def draw_slider(canvas, track_rect, fraction, picked, highlight, track=True, knob_size=None, knob_y=None, lit=True):
    """Draws a slider: the glowing track over track_rect, lit up to fraction (0 to 1), with the knob at that point, knob_size across (else KNOB_SHARE of the bar's height) and centred at knob_y (else on the bar); track=False draws only the knob, over a track the menu draws itself (the rainbow bars); lit=False leaves the track empty on both sides of the knob; False when a picture is missing."""
    track_rect = pygame.Rect(track_rect)
    fraction = max(0.0, min(1.0, float(fraction)))
    size = int(knob_size) if knob_size else max(8, int(round(max(track_rect.h, 6) * KNOB_SHARE)))
    knob = knob_surface(size, picked, highlight)
    if knob is None:
        return False
    if track:
        height = max(track_rect.h, size // 2)
        top = track_rect.centery - height // 2
        back = picture("menu_slider_track")
        lit_pic = picture("menu_slider_fill")
        if back is None:
            return False
        key = ("track", track_rect.w, height)
        surf = _scaled.get(key)
        if surf is None:
            surf = _stretch(back, track_rect.w, height, 0.5)
            _scaled[key] = surf
        canvas.blit(surf, (track_rect.x, top))
        lit_w = int(round(track_rect.w * fraction))
        if lit and lit_pic is not None and lit_w >= height:
            key = ("fill", lit_w, height)
            fill = _scaled.get(key)
            if fill is None:
                fill = _stretch(lit_pic, lit_w, height, 0.5)
                _scaled[key] = fill
            canvas.blit(fill, (track_rect.x, top))
    x = track_rect.x + int(round(track_rect.w * fraction))
    canvas.blit(knob, (x - size // 2, (track_rect.centery if knob_y is None else int(knob_y)) - size // 2))
    return True


def draw_dot(canvas, center, radius, picked, highlight):
    """Draws a choice dot: the glowing ring, with the ball filled in, in the theme's highlight colour, when it is the picked choice; False when a picture is missing."""
    # WARNING: owner 2026-12-09: "for the dots that need filled in"
    ring = picture("dot_ring")
    if ring is None:
        return False
    size = max(6, int(radius) * 2)
    key = ("dot", size)
    ring_surf = _scaled.get(key)
    if ring_surf is None:
        ring_surf = pygame.transform.smoothscale(ring, (size, size))
        _scaled[key] = ring_surf
    cx, cy = int(center[0]), int(center[1])
    if picked:
        ball = knob_surface(max(4, int(round(size * DOT_FILL_SHARE))), True, highlight)
        if ball is None:
            return False
        canvas.blit(ball, (cx - ball.get_width() // 2, cy - ball.get_height() // 2))
    canvas.blit(ring_surf, (cx - size // 2, cy - size // 2))
    return True


def draw_light(canvas, center, radius, on):
    """Draws a channel's on/off light: the green light when on, the red when off, LIGHT_SHARE times the old dot across; False when a picture is missing."""
    # WARNING: owner 2026-12-09: "green and red dot for the channel dot for on and off"
    pic = picture("dot_green" if on else "dot_red")
    if pic is None:
        return False
    size = max(6, int(round(radius * 2 * LIGHT_SHARE)))
    key = ("light", bool(on), size)
    surf = _scaled.get(key)
    if surf is None:
        surf = pygame.transform.smoothscale(pic, (size, size))
        _scaled[key] = surf
    canvas.blit(surf, (int(center[0]) - size // 2, int(center[1]) - size // 2))
    return True


# ============================================================================
# SECTION: The menus' drawing calls
# ============================================================================

def set_palette(buttons, switches_on, switches_off, switches_greyed, switches_greyed_on=()):
    """The menus' button colours (each filled rounded shape of one of these colours is a button) and the switch track colours (on, off, greyed, and greyed but held on); set once by ui.py."""
    _state["palette"] = {tuple(c[:3]) for c in buttons}
    _state["switches_greyed_on"] = {tuple(c[:3]) for c in switches_greyed_on}
    _state["switches"] = ({tuple(c[:3]) for c in switches_on}, {tuple(c[:3]) for c in switches_off}, {tuple(c[:3]) for c in switches_greyed})


class _Building:
    """with menu_skin.building(): the menus' drawing calls inside it are drawn with the skin."""

    def __enter__(self):
        self.was = _state["on"]
        self.drawn = _state["drawn"]
        _state["on"] = available()
        _state["last_switch"] = None
        if not self.was:
            _state["drawn"] = {}
        return self

    def __exit__(self, *exc):
        _state["on"] = self.was
        _state["last_switch"] = None
        if not self.was:
            _state["drawn"] = {}
        return False


def building():
    return _Building()


def _shape(color, rect, width, border_radius):
    """"button", "switch" (with its on, greyed) or None for one filled shape the menus draw."""
    if not _state["on"] or width or not border_radius or _state["palette"] is None:
        return None
    try:
        key = tuple(pygame.Color(color))[:3]
    except (TypeError, ValueError):
        # WARNING: the normal end for a colour pygame cannot read (a gradient or a name it does not know): the shape is drawn plainly.
        return None
    r = pygame.Rect(rect)
    if r.h < BUTTON_MIN_H or r.h > BUTTON_MAX_H or r.w < BUTTON_MIN_W:
        return None
    on_set, off_set, grey_set = _state["switches"]
    held_set = _state.get("switches_greyed_on") or set()
    aspect = r.w / float(r.h)
    # WARNING: owner 2026-12-20 ("if tray is greyed out bc server is on, then so should its toggle be greyed out"): a switch that is held on is the on picture, greyed.
    if TOGGLE_ASPECT_MIN <= aspect <= TOGGLE_ASPECT_MAX and border_radius >= r.h // 2 - 2 and key in held_set:
        return ("switch", True, True)
    if TOGGLE_ASPECT_MIN <= aspect <= TOGGLE_ASPECT_MAX and border_radius >= r.h // 2 - 2 and key in (on_set | off_set | grey_set):
        return ("switch", key in on_set, key in grey_set and key not in on_set)
    if key in _state["palette"]:
        return ("button", key)
    return None


# WARNING: owner 2026-12-20 ("when i use the mouse in the channels menu to turn on and off a watermark toggle, i cant click on the toggle itself, just the name. can you make it to where both work" ... "for all toggles"): every switch shape drawn is told to on_switch (ui's mouse), so a click on a switch works as a click on the button beside it.
on_switch = None


def _tell_switch(surface, rect_, width, radius):
    if width or on_switch is None:
        return
    try:
        r = pygame.Rect(rect_)
        if r.h <= 0 or not (BUTTON_MIN_H <= r.h <= BUTTON_MAX_H) or radius < r.h // 2 - 2 or not (TOGGLE_ASPECT_MIN <= r.w / float(r.h) <= TOGGLE_ASPECT_MAX):
            return
        on_switch(surface, r)
    except Exception as switch_error:
        _log_swallowed("menu_skin: telling the mouse about a switch", switch_error)


def rect(surface, color, rect_, width=0, *args, **kwargs):
    """pygame.draw.rect for the menus: a filled rounded button or switch shape is drawn as its picture while the menu is being built, anything else as it always was."""
    radius = kwargs.get("border_radius", args[0] if args else 0)
    _tell_switch(surface, rect_, width, radius)
    if width:
        fitted = corner_for(surface, rect_, radius)
        if fitted != radius:
            kwargs = dict(kwargs, border_radius=fitted)
            args = ()
    shape = _shape(color, rect_, width, radius)
    if shape is not None:
        try:
            if shape[0] == "switch":
                if draw_switch(surface, rect_, shape[1], shape[2]):
                    _state["last_switch"] = (id(surface), pygame.Rect(rect_))
                    return pygame.Rect(rect_)
            elif draw_button(surface, shape[1], rect_):
                return pygame.Rect(rect_)
        except Exception as skin_error:
            _log_swallowed("menu_skin.rect: drawing a button or switch picture", skin_error)
    return pygame.draw.rect(surface, color, rect_, width, *args, **kwargs)


def circle(surface, color, center, radius, *args, **kwargs):
    """pygame.draw.circle for the menus: the round knob of a switch just drawn as its picture is part of that picture, so it is not drawn again."""
    last = _state["last_switch"]
    if _state["on"] and last is not None and last[0] == id(surface) and last[1].collidepoint(int(center[0]), int(center[1])) and radius * 2 <= last[1].h + 2:
        return pygame.Rect(int(center[0]) - radius, int(center[1]) - radius, radius * 2, radius * 2)
    return pygame.draw.circle(surface, color, center, radius, *args, **kwargs)


__all__ = ["picture", "available", "button_surface", "switch_surface", "knob_surface", "recolour", "draw_button", "draw_switch", "draw_slider", "draw_dot", "draw_light",
           "set_palette", "building", "button_corner", "corner_for", "rect", "circle", "PICTURES"]
