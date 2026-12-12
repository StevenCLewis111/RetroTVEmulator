"""window_shape.py: the one window size the Retro TV Emulator and the Media Organizer's window both keep.

Owner 2026-12-12: "make the windowed version of the organizer to work the same way my app does. share/pipeline the locked size, how it
full screens". The window is a fixed size that is not dragged bigger or smaller: 1280 x 720 on a wide screen, 1024 x 768 on a 4:3 one,
made smaller (the same shape) when the screen has less room than that and 80 pixels; its maximize button makes it full screen.
"""

# VALUES CHANGE HERE
WIDE_SIZE = (1280, 720)               # the window on a 16:9 (or 16:10) screen
SQUARE_SIZE = (1024, 768)             # the window on a 4:3 (or 5:4) screen
SCREEN_MARGIN_PX = 80                 # the room the window leaves on a screen too small for it
# WARNING: a screen whose width over height is under the halfway point between 16:10 and 16:9 is a 4:3 screen.
ASPECT_43_FAMILY_MAX_RATIO = ((8.0 / 5.0) + (16.0 / 9.0)) / 2.0


def aspect_of(width, height):
    """ "4:3" or "16:9" for a screen of this size."""
    ratio = (float(width) / float(height)) if height else (16.0 / 9.0)
    return "4:3" if ratio < ASPECT_43_FAMILY_MAX_RATIO else "16:9"


def locked_size(native_w, native_h, aspect):
    """(width, height) of the window on a screen of native_w x native_h with this aspect ("4:3" or "16:9")."""
    target_w, target_h = SQUARE_SIZE if aspect == "4:3" else WIDE_SIZE
    max_w = max(320, int(native_w) - SCREEN_MARGIN_PX)
    max_h = max(240, int(native_h) - SCREEN_MARGIN_PX)
    if target_w > max_w or target_h > max_h:
        scale = min(max_w / float(target_w), max_h / float(target_h))
        target_w = max(1, int(target_w * scale))
        target_h = max(1, int(target_h * scale))
    return target_w, target_h
