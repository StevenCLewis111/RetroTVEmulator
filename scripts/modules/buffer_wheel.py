"""buffer_wheel.py: the buffer wheel's 12 pictures (assets/images/controls), shared by the TV's lost-buffer screen and the Organizer's picture box while a title's picture choices load."""

import logging
import math
import os

import pygame

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _gov_error:  # pragma: no cover - the fallbacks below are used
    _gov = None
    log.warning("[BUFFER WHEEL] performance_governor could not be imported (%s); the fallback numbers are used", _gov_error)

# WARNING: the fallback values below must match BUFFER_WHEEL_FILE and COLOR_BUFFER_WHEEL_WEDGE in performance_governor.py; they are used only when that module fails to import.
WHEEL_FILE = getattr(_gov, "BUFFER_WHEEL_FILE", "Glossy_Chrome_Loading_Spinner.png")
WEDGE_COLOR = getattr(_gov, "COLOR_BUFFER_WHEEL_WEDGE", (255, 255, 255, 255))

_art = {"key": None, "frames": [], "missing": False}


def frames(main_dir, height, color):
    """The wheel's 12 pictures, one per lit bar (the bar in `color`, the others in their own chrome), made once per size and colour; [] when the picture is missing. main_dir is the assets folder."""
    key = (int(height), tuple(color))
    if _art["key"] == key:
        return _art["frames"]
    _art.update(key=key, frames=[])
    path = os.path.join(main_dir or "", "images", "controls", WHEEL_FILE)
    try:
        raw = pygame.image.load(path).convert_alpha()
    except Exception as exc:
        if not _art["missing"]:
            _art["missing"] = True
            log.warning("[BUFFER WHEEL] the wheel picture %s could not be read; nothing spins in its place: %s", path, exc)
        return []
    size = max(16, int(height))
    base = pygame.transform.smoothscale(raw, (size, size))
    lit = base.copy()
    lit.fill(tuple(color)[:3] + (255,), special_flags=pygame.BLEND_RGBA_MULT)
    centre = size / 2.0
    made = []
    for bar in range(12):
        # WARNING: the bars sit every 30 degrees from the top; each picture lights the bar inside its own 30-degree wedge.
        angle = math.radians(-90 + 30 * bar)
        wedge = pygame.Surface((size, size), pygame.SRCALPHA)
        points = [(centre, centre)] + [(centre + size * math.cos(angle + d), centre + size * math.sin(angle + d)) for d in (math.radians(-15), math.radians(15))]
        pygame.draw.polygon(wedge, WEDGE_COLOR, points)
        bar_lit = lit.copy()
        bar_lit.blit(wedge, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
        frame = base.copy()
        frame.blit(bar_lit, (0, 0))
        made.append(frame)
    _art["frames"] = made
    return made
