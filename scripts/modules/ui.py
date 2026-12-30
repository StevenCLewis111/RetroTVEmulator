"""Screen drawing for the TV guide, the settings overlay menu and the popups.

WARNING: guide and menu canvases are filled with (1, 1, 1), never pure black. (0, 0, 0) is the
game-overlay transparency key.
"""
import os
import pygame
import logging
import threading
import time
import media
import broadcast_clock
import menu_nav
import guide_table
try:
    import performance_governor
except Exception as _governor_import_error:
    performance_governor = None
    logging.getLogger(__name__).warning("[UI] could not import performance_governor, using the fallback values written in ui.py: %s", _governor_import_error)

# WARNING: owner 2026-11-26: every memo that grows with the library or with time is made by the cache manager, so none can grow without a limit.
import cache_manager
# WARNING: owner 2026-12-09: the menus draw their buttons, switches and sliders from the glowing pictures (menu_skin); every pygame.draw.rect and pygame.draw.circle of this file goes through it and is drawn as always outside a menu build.
import menu_skin

log = logging.getLogger(__name__)


# ============================================================================
# SECTION: Swallowed-failure lines
# ============================================================================
try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Colours
# ============================================================================
# WARNING: the fallback colours below must match the same names in performance_governor.py; they are used only when that module fails to import.
_DEFAULT_THEME = performance_governor.DEFAULT_THEME if performance_governor is not None else {"ui": (0, 255, 128), "bg": (10, 15, 30), "text": (255, 255, 255)}
COLOR_TEXT_WHITE = performance_governor.COLOR_TEXT_WHITE if performance_governor is not None else (255, 255, 255)
COLOR_ARCADE_GOLD = performance_governor.COLOR_ARCADE_GOLD if performance_governor is not None else (255, 220, 0)
COLOR_ACTION_RED = performance_governor.COLOR_ACTION_RED if performance_governor is not None else (255, 60, 60)
COLOR_SCREEN_BLACK = performance_governor.COLOR_SCREEN_BLACK if performance_governor is not None else (1, 1, 1)
COLOR_MENU_BUTTON = performance_governor.COLOR_MENU_BUTTON if performance_governor is not None else (40, 78, 145)
COLOR_MENU_BUTTON_GREYED = performance_governor.COLOR_MENU_BUTTON_GREYED if performance_governor is not None else (32, 32, 40)
COLOR_MENU_TEXT_GREYED = performance_governor.COLOR_MENU_TEXT_GREYED if performance_governor is not None else (105, 105, 115)
COLOR_MENU_BUTTON_BLUE = performance_governor.COLOR_MENU_BUTTON_BLUE if performance_governor is not None else (40, 78, 145)
COLOR_MENU_BUTTON_BLUE_DIM = performance_governor.COLOR_MENU_BUTTON_BLUE_DIM if performance_governor is not None else (32, 58, 105)
COLOR_MENU_ON_BLUE = performance_governor.COLOR_MENU_ON_BLUE if performance_governor is not None else (40, 100, 180)
COLOR_CHANNEL_ON_AIR = performance_governor.COLOR_CHANNEL_ON_AIR if performance_governor is not None else (70, 70, 76)
COLOR_MENU_ON_BLUE_EDGE = performance_governor.COLOR_MENU_ON_BLUE_EDGE if performance_governor is not None else (60, 140, 220)
COLOR_MENU_OFF_BUTTON = performance_governor.COLOR_MENU_OFF_BUTTON if performance_governor is not None else (35, 45, 60)
COLOR_MENU_OFF_RED = performance_governor.COLOR_MENU_OFF_RED if performance_governor is not None else (220, 53, 69)
COLOR_MENU_ON_GREEN = performance_governor.COLOR_MENU_ON_GREEN if performance_governor is not None else (40, 167, 69)
COLOR_BUTTON_CLOSE = performance_governor.COLOR_BUTTON_CLOSE if performance_governor is not None else (220, 53, 69)
COLOR_BUTTON_NO = performance_governor.COLOR_BUTTON_NO if performance_governor is not None else (220, 53, 69)
COLOR_BUTTON_YES = performance_governor.COLOR_BUTTON_YES if performance_governor is not None else (40, 167, 69)
COLOR_BUTTON_CLEAR = performance_governor.COLOR_BUTTON_CLEAR if performance_governor is not None else (130, 28, 38)
COLOR_BUTTON_ADD = performance_governor.COLOR_BUTTON_ADD if performance_governor is not None else (22, 100, 42)
COLOR_BUTTON_TOGGLE_ADD = performance_governor.COLOR_BUTTON_TOGGLE_ADD if performance_governor is not None else (0, 0, 0)
COLOR_BUTTON_AUDIO_TRACK = performance_governor.COLOR_BUTTON_AUDIO_TRACK if performance_governor is not None else (230, 190, 40)
COLOR_BUTTON_AUDIO_TRACK_TEXT = performance_governor.COLOR_BUTTON_AUDIO_TRACK_TEXT if performance_governor is not None else (20, 20, 20)
MENU_CLOSE_BUTTON_PLACE = performance_governor.MENU_CLOSE_BUTTON_PLACE if performance_governor is not None else (25, 52, 110, 40)
# WARNING: the fallback number below must match GUIDE_HIGHLIGHT_NUDGE_SECONDS in performance_governor.py; it is used only when that module fails to import.
_GUIDE_HIGHLIGHT_NUDGE_SECONDS = performance_governor.GUIDE_HIGHLIGHT_NUDGE_SECONDS if performance_governor is not None else 0.75
MENU_CLEAR_BUTTON_PLACE = performance_governor.MENU_CLEAR_BUTTON_PLACE if performance_governor is not None else (25, 52, 240, 40)
# WARNING: the fallback number below must match MENU_VERSION_ABOVE_GAP_PX in performance_governor.py; it is used only when that module fails to import.
MENU_VERSION_ABOVE_GAP_PX = performance_governor.MENU_VERSION_ABOVE_GAP_PX if performance_governor is not None else 6
# WARNING: the fallback numbers below must match MENU_SEND_LOGS_PAD_PX and MENU_SEND_LOGS_INSET_PX in performance_governor.py; they are used only when that module fails to import.
MENU_SEND_LOGS_PAD_PX = performance_governor.MENU_SEND_LOGS_PAD_PX if performance_governor is not None else 14
MENU_SEND_LOGS_INSET_PX = performance_governor.MENU_SEND_LOGS_INSET_PX if performance_governor is not None else 12
MENU_TITLE_FONT_SIZE = performance_governor.MENU_TITLE_FONT_SIZE if performance_governor is not None else 24
MENU_TITLE_TOP_PX = performance_governor.MENU_TITLE_TOP_PX if performance_governor is not None else 10
MENU_TITLE_UNDERLINE_GAP_PX = performance_governor.MENU_TITLE_UNDERLINE_GAP_PX if performance_governor is not None else 2
MENU_TITLE_UNDERLINE_THICKNESS_PX = performance_governor.MENU_TITLE_UNDERLINE_THICKNESS_PX if performance_governor is not None else 2
POPUP_YES_NO_OFFSET = performance_governor.POPUP_YES_NO_OFFSET if performance_governor is not None else 100
POPUP_YES_NO_SIZE = performance_governor.POPUP_YES_NO_SIZE if performance_governor is not None else (110, 36)
# WARNING: these fallbacks must match POPUP_BODY_FONT_START and POPUP_BODY_FONT_MIN in performance_governor.py; they are used only when that module fails to import.
POPUP_BODY_FONT_START = performance_governor.POPUP_BODY_FONT_START if performance_governor is not None else 19
POPUP_BODY_FONT_MIN = performance_governor.POPUP_BODY_FONT_MIN if performance_governor is not None else 17
# WARNING: the fallback number below must match MENU_MIN_FONT_PX in performance_governor.py; it is used only when that module fails to import.
MENU_MIN_FONT_PX = performance_governor.MENU_MIN_FONT_PX if performance_governor is not None else 17
# WARNING: the fallback number below must match POPUP_TEXT_MARGIN_PX in performance_governor.py; it is used only when that module fails to import.
POPUP_TEXT_MARGIN_PX = performance_governor.POPUP_TEXT_MARGIN_PX if performance_governor is not None else 24
# WARNING: the fallback number below must match DVD_MAP_KEY_BOX_PAD_PX in performance_governor.py; it is used only when that module fails to import.
DVD_MAP_KEY_BOX_PAD_PX = performance_governor.DVD_MAP_KEY_BOX_PAD_PX if performance_governor is not None else 12
# WARNING: this fallback must match POPUP_BODY_EXTRA_LINE_PX in performance_governor.py; it is used only when that module fails to import.
POPUP_BODY_EXTRA_LINE_PX = performance_governor.POPUP_BODY_EXTRA_LINE_PX if performance_governor is not None else 24
# WARNING: these fallbacks must match MENU_BUILD_SLOW_MS and MENU_BUILD_LOG_EVERY_SECONDS in performance_governor.py; they are used only when that module fails to import.
MENU_BUILD_SLOW_MS = getattr(performance_governor, "MENU_BUILD_SLOW_MS", 40.0) if performance_governor is not None else 40.0
MENU_BUILD_LOG_EVERY_SECONDS = getattr(performance_governor, "MENU_BUILD_LOG_EVERY_SECONDS", 60.0) if performance_governor is not None else 60.0
# WARNING: these fallbacks must match MENU_LABEL_FONT_PX and MENU_BUTTON_FONT_PX in performance_governor.py (the text sizes the Server Menu uses; the smallest menu text is 17 and nothing in that menu goes below it).
MENU_LABEL_FONT_PX = performance_governor.MENU_LABEL_FONT_PX if performance_governor is not None else 22
MENU_BUTTON_FONT_PX = performance_governor.MENU_BUTTON_FONT_PX if performance_governor is not None else 19
COLOR_MENU_SWITCH_OFF = performance_governor.COLOR_MENU_SWITCH_OFF if performance_governor is not None else (45, 65, 100)
COLOR_MENU_SWITCH_GREYED = performance_governor.COLOR_MENU_SWITCH_GREYED if performance_governor is not None else (35, 35, 45)
COLOR_MENU_TRACK_OFF = performance_governor.COLOR_MENU_TRACK_OFF if performance_governor is not None else (55, 55, 60)
COLOR_MENU_VALUE_MINT = performance_governor.COLOR_MENU_VALUE_MINT if performance_governor is not None else (200, 255, 200)
COLOR_MENU_DISABLED_GREY = performance_governor.COLOR_MENU_DISABLED_GREY if performance_governor is not None else (100, 100, 100)
COLOR_MENU_TEXT_DISABLED_LIGHT = performance_governor.COLOR_MENU_TEXT_DISABLED_LIGHT if performance_governor is not None else (140, 140, 140)
COLOR_MENU_OFF_LABEL_GREY = performance_governor.COLOR_MENU_OFF_LABEL_GREY if performance_governor is not None else (110, 110, 110)
COLOR_MENU_DIM_TEXT = performance_governor.COLOR_MENU_DIM_TEXT if performance_governor is not None else (150, 160, 180)
COLOR_MENU_HINT_TEXT = performance_governor.COLOR_MENU_HINT_TEXT if performance_governor is not None else (120, 120, 140)
COLOR_MENU_WARNING_RED = performance_governor.COLOR_MENU_WARNING_RED if performance_governor is not None else (255, 80, 80)
COLOR_MENU_FLASH_TEXT = performance_governor.COLOR_MENU_FLASH_TEXT if performance_governor is not None else (255, 90, 90)
COLOR_MENU_LAST_ITEM_TEXT = performance_governor.COLOR_MENU_LAST_ITEM_TEXT if performance_governor is not None else (90, 90, 90)
COLOR_MENU_TEXT_ON_LIT = performance_governor.COLOR_MENU_TEXT_ON_LIT if performance_governor is not None else (20, 20, 20)
COLOR_MENU_SECTION_LABEL = performance_governor.COLOR_MENU_SECTION_LABEL if performance_governor is not None else (120, 120, 120)
COLOR_MENU_TEXT_GREYED_LILAC = performance_governor.COLOR_MENU_TEXT_GREYED_LILAC if performance_governor is not None else (130, 130, 150)
COLOR_MENU_TEXT_GREYED_FOCUS = performance_governor.COLOR_MENU_TEXT_GREYED_FOCUS if performance_governor is not None else (160, 160, 175)
COLOR_MENU_VALUE_BOX = performance_governor.COLOR_MENU_VALUE_BOX if performance_governor is not None else (10, 10, 10)
COLOR_MENU_SWATCH_EDGE = performance_governor.COLOR_MENU_SWATCH_EDGE if performance_governor is not None else (90, 90, 100)
COLOR_MENU_EDGE_GREYED = performance_governor.COLOR_MENU_EDGE_GREYED if performance_governor is not None else (45, 45, 55)
COLOR_MENU_DIM_GREY = performance_governor.COLOR_MENU_DIM_GREY if performance_governor is not None else (60, 60, 80)
COLOR_MENU_PADLOCK = performance_governor.COLOR_MENU_PADLOCK if performance_governor is not None else (80, 80, 80)
COLOR_MENU_LOCKED_SWITCH_ON = performance_governor.COLOR_MENU_LOCKED_SWITCH_ON if performance_governor is not None else (55, 90, 55)
COLOR_MENU_LOCKED_SWITCH_KNOB = performance_governor.COLOR_MENU_LOCKED_SWITCH_KNOB if performance_governor is not None else (130, 130, 130)
COLOR_MENU_KNOB_GREYED = performance_governor.COLOR_MENU_KNOB_GREYED if performance_governor is not None else (80, 80, 90)
COLOR_MENU_TOGGLE_GREYED = performance_governor.COLOR_MENU_TOGGLE_GREYED if performance_governor is not None else (22, 22, 30)
COLOR_MENU_TOGGLE_GREYED_EDGE = performance_governor.COLOR_MENU_TOGGLE_GREYED_EDGE if performance_governor is not None else (150, 150, 170)
COLOR_MENU_KEY_CONFLICT_FILL = performance_governor.COLOR_MENU_KEY_CONFLICT_FILL if performance_governor is not None else (120, 20, 20)
COLOR_MENU_KEY_CONFLICT_TEXT = performance_governor.COLOR_MENU_KEY_CONFLICT_TEXT if performance_governor is not None else (255, 100, 100)
COLOR_MENU_KEY_CAPTURE_FILL = performance_governor.COLOR_MENU_KEY_CAPTURE_FILL if performance_governor is not None else (90, 30, 30)
COLOR_MENU_CARD = performance_governor.COLOR_MENU_CARD if performance_governor is not None else (35, 45, 65)
COLOR_MENU_CARD_EDGE = performance_governor.COLOR_MENU_CARD_EDGE if performance_governor is not None else (90, 90, 110)
COLOR_MENU_CARD_GREYED = performance_governor.COLOR_MENU_CARD_GREYED if performance_governor is not None else (24, 27, 34)
COLOR_MENU_CARD_EDGE_GREYED = performance_governor.COLOR_MENU_CARD_EDGE_GREYED if performance_governor is not None else (60, 62, 70)
COLOR_MENU_CARD_TEXT = performance_governor.COLOR_MENU_CARD_TEXT if performance_governor is not None else (210, 210, 220)
COLOR_MENU_CARD_TEXT_GREYED = performance_governor.COLOR_MENU_CARD_TEXT_GREYED if performance_governor is not None else (95, 97, 105)
COLOR_MENU_UNNAMED_TEXT = performance_governor.COLOR_MENU_UNNAMED_TEXT if performance_governor is not None else (110, 112, 120)
COLOR_MENU_DELETE_ARMED = performance_governor.COLOR_MENU_DELETE_ARMED if performance_governor is not None else (60, 25, 25)
COLOR_MENU_RADIO_FILL = performance_governor.COLOR_MENU_RADIO_FILL if performance_governor is not None else (15, 15, 20)
COLOR_MENU_RADIO_EDGE = performance_governor.COLOR_MENU_RADIO_EDGE if performance_governor is not None else (140, 140, 160)
COLOR_MENU_RADIO_SELECTED_EDGE = performance_governor.COLOR_MENU_RADIO_SELECTED_EDGE if performance_governor is not None else (90, 160, 230)
COLOR_MENU_NO_SERVER_TEXT = performance_governor.COLOR_MENU_NO_SERVER_TEXT if performance_governor is not None else (200, 160, 60)
# WARNING: the fallback number below must match CHANNEL_SERVER_CELL_BRIGHTNESS in assets/performance_governor.py.
CHANNEL_SERVER_CELL_BRIGHTNESS = performance_governor.CHANNEL_SERVER_CELL_BRIGHTNESS if performance_governor is not None else 0.6
# WARNING: the fallback numbers below must match CHANNEL_TILE_RADIUS, CHANNEL_TILE_FACE_INSET, CHANNEL_TILE_LIGHT_INSET and CHANNEL_TILE_LIGHT_RADIUS in performance_governor.py; they are used only when that module fails to import.
CHANNEL_TILE_RADIUS = performance_governor.CHANNEL_TILE_RADIUS if performance_governor is not None else 6
CHANNEL_TILE_FACE_INSET = performance_governor.CHANNEL_TILE_FACE_INSET if performance_governor is not None else 6
CHANNEL_TILE_LIGHT_INSET = performance_governor.CHANNEL_TILE_LIGHT_INSET if performance_governor is not None else 18
CHANNEL_TILE_LIGHT_RADIUS = performance_governor.CHANNEL_TILE_LIGHT_RADIUS if performance_governor is not None else 5
COLOR_MENU_LOCKED_CELL = performance_governor.COLOR_MENU_LOCKED_CELL if performance_governor is not None else (48, 48, 55)
COLOR_MENU_LOCKED_TEXT = performance_governor.COLOR_MENU_LOCKED_TEXT if performance_governor is not None else (150, 150, 160)
COLOR_MENU_EDGE_LOCKED = performance_governor.COLOR_MENU_EDGE_LOCKED if performance_governor is not None else (145, 145, 155)
COLOR_MENU_SERVER_LABEL = performance_governor.COLOR_MENU_SERVER_LABEL if performance_governor is not None else (175, 175, 185)
# WARNING: the fallback values below must match CHANNEL_SERVER_LABEL_TEXT, CHANNEL_SERVER_LABEL_MAX_PX, CHANNEL_SERVER_LABEL_MIN_PX and CHANNEL_SERVER_LABEL_GAP_PX in performance_governor.py; they are used only when that module fails to import.
CHANNEL_SERVER_LABEL_TEXT = performance_governor.CHANNEL_SERVER_LABEL_TEXT if performance_governor is not None else "SRV"
CHANNEL_SERVER_LABEL_MAX_PX = performance_governor.CHANNEL_SERVER_LABEL_MAX_PX if performance_governor is not None else 19
CHANNEL_SERVER_LABEL_MIN_PX = performance_governor.CHANNEL_SERVER_LABEL_MIN_PX if performance_governor is not None else 17
CHANNEL_SERVER_LABEL_GAP_PX = performance_governor.CHANNEL_SERVER_LABEL_GAP_PX if performance_governor is not None else 6
COLOR_MENU_LOCK_DIM = performance_governor.COLOR_MENU_LOCK_DIM if performance_governor is not None else (0, 0, 0, 145)
COLOR_MENU_LOCK_TEXT = performance_governor.COLOR_MENU_LOCK_TEXT if performance_governor is not None else (190, 190, 200)
COLOR_MENU_PLAYER_SQUARE = performance_governor.COLOR_MENU_PLAYER_SQUARE if performance_governor is not None else (80, 220, 120)
COLOR_MENU_PLAYER_ROW = performance_governor.COLOR_MENU_PLAYER_ROW if performance_governor is not None else (25, 35, 55)
COLOR_MENU_DISC_EDGE = performance_governor.COLOR_MENU_DISC_EDGE if performance_governor is not None else (40, 60, 90)
COLOR_MENU_DISC_GREYED = performance_governor.COLOR_MENU_DISC_GREYED if performance_governor is not None else (20, 20, 28)
COLOR_MENU_DISC_TEXT_OFF = performance_governor.COLOR_MENU_DISC_TEXT_OFF if performance_governor is not None else (120, 120, 130)
COLOR_MENU_PROFILE_FOCUS = performance_governor.COLOR_MENU_PROFILE_FOCUS if performance_governor is not None else (30, 50, 30)
COLOR_MENU_PROFILE = performance_governor.COLOR_MENU_PROFILE if performance_governor is not None else (20, 30, 50)
COLOR_MENU_PROFILE_EDGE = performance_governor.COLOR_MENU_PROFILE_EDGE if performance_governor is not None else (50, 70, 100)
COLOR_MENU_STEP_FOCUS = performance_governor.COLOR_MENU_STEP_FOCUS if performance_governor is not None else (34, 34, 46)
COLOR_MENU_STEP_FOCUS_EDGE = performance_governor.COLOR_MENU_STEP_FOCUS_EDGE if performance_governor is not None else (110, 110, 125)
COLOR_MENU_SPLASH_FILE_OFF = performance_governor.COLOR_MENU_SPLASH_FILE_OFF if performance_governor is not None else (75, 75, 82)
COLOR_MENU_DOT_RING = performance_governor.COLOR_MENU_DOT_RING if performance_governor is not None else (170, 255, 195)
COLOR_MENU_DOT_EDGE = performance_governor.COLOR_MENU_DOT_EDGE if performance_governor is not None else (90, 150, 220)
COLOR_MENU_POPUP_HINT = performance_governor.COLOR_MENU_POPUP_HINT if performance_governor is not None else (160, 160, 160)
COLOR_MENU_POPUP_SUBTEXT = performance_governor.COLOR_MENU_POPUP_SUBTEXT if performance_governor is not None else (200, 200, 210)
COLOR_MENU_POPUP_SUBTEXT_DIM = performance_governor.COLOR_MENU_POPUP_SUBTEXT_DIM if performance_governor is not None else (140, 140, 150)
COLOR_MENU_CHECKBOX = performance_governor.COLOR_MENU_CHECKBOX if performance_governor is not None else (200, 200, 200)
COLOR_MENU_DVD_MAP_PANEL = performance_governor.COLOR_MENU_DVD_MAP_PANEL if performance_governor is not None else (16, 22, 40)
COLOR_MENU_DVD_MAP_KEY = performance_governor.COLOR_MENU_DVD_MAP_KEY if performance_governor is not None else (12, 16, 30)
# WARNING: the fallback numbers below must match the same names in performance_governor.py; they are used only when that module fails to import.
GUIDE_VISIBLE_ROWS_16_9 = performance_governor.GUIDE_VISIBLE_ROWS_16_9 if performance_governor is not None else 8
GUIDE_VISIBLE_ROWS_4_3 = performance_governor.GUIDE_VISIBLE_ROWS_4_3 if performance_governor is not None else 5
GUIDE_NUM_COLS_16_9 = performance_governor.GUIDE_NUM_COLS_16_9 if performance_governor is not None else 5
GUIDE_NUM_COLS_4_3 = performance_governor.GUIDE_NUM_COLS_4_3 if performance_governor is not None else 4
GUIDE_MIN_TIME_COLS = performance_governor.GUIDE_MIN_TIME_COLS if performance_governor is not None else 2
GUIDE_HDR_FONT_PX = performance_governor.GUIDE_HDR_FONT_PX if performance_governor is not None else 17
GUIDE_CLOCK_FONT_PX = performance_governor.GUIDE_CLOCK_FONT_PX if performance_governor is not None else 17
GUIDE_MIN_FONT_PX = performance_governor.GUIDE_MIN_FONT_PX if performance_governor is not None else 17
CONTROLS_BODY_FONT_PX = performance_governor.CONTROLS_BODY_FONT_PX if performance_governor is not None else 22
CONTROLS_ICON_KEY_W_PX = performance_governor.CONTROLS_ICON_KEY_W_PX if performance_governor is not None else 64
CONTROLS_TITLE_SECTION_GAP_PX = performance_governor.CONTROLS_TITLE_SECTION_GAP_PX if performance_governor is not None else 18
CONTROLS_SECTION_BODY_GAP_PX = performance_governor.CONTROLS_SECTION_BODY_GAP_PX if performance_governor is not None else 24
CONTROLS_SUB_BODY_GAP_PX = performance_governor.CONTROLS_SUB_BODY_GAP_PX if performance_governor is not None else 20
OPTIONS_LEFT_TOGGLE_OFFSET_PX = performance_governor.OPTIONS_LEFT_TOGGLE_OFFSET_PX if performance_governor is not None else 370
OPTIONS_RIGHT_TOGGLE_OFFSET_PX = performance_governor.OPTIONS_RIGHT_TOGGLE_OFFSET_PX if performance_governor is not None else 260
CHANNEL_GRID_GROUP_SHIFT_LEFT_PX = performance_governor.CHANNEL_GRID_GROUP_SHIFT_LEFT_PX if performance_governor is not None else 40
CHANNEL_GRID_LEFT_COL_SHIFT_PX = performance_governor.CHANNEL_GRID_LEFT_COL_SHIFT_PX if performance_governor is not None else 50


# ============================================================================
# SECTION: The highlight on a button of its own colour
# ============================================================================
# WARNING: the fallback numbers below must match THEME_HIGHLIGHT_NEAR_HUE and THEME_HIGHLIGHT_LIGHTEN_MIX in performance_governor.py; they are used only when that module fails to import.
THEME_HIGHLIGHT_NEAR_HUE = performance_governor.THEME_HIGHLIGHT_NEAR_HUE if performance_governor is not None else 60
THEME_HIGHLIGHT_LIGHTEN_MIX = performance_governor.THEME_HIGHLIGHT_LIGHTEN_MIX if performance_governor is not None else 0.6
# WARNING: the fallback colours below must match the same names in performance_governor.py; they are used only when that module fails to import.
COLOR_GAME_SWITCH_ON = performance_governor.COLOR_GAME_SWITCH_ON if performance_governor is not None else (40, 167, 69)
COLOR_GAME_SWITCH_OFF = performance_governor.COLOR_GAME_SWITCH_OFF if performance_governor is not None else (45, 65, 100)
COLOR_GAME_OFF_RED = performance_governor.COLOR_GAME_OFF_RED if performance_governor is not None else (220, 53, 69)
COLOR_GAME_PLAYER_BOX_ARMED = performance_governor.COLOR_GAME_PLAYER_BOX_ARMED if performance_governor is not None else (200, 160, 30)
COLOR_GAME_VALUE_BOX_ACTIVE = performance_governor.COLOR_GAME_VALUE_BOX_ACTIVE if performance_governor is not None else (90, 30, 30)
_HIGHLIGHT = {"color": None}

# WARNING: owner 2026-12-09: "replace my menu buttons ... all of them, even the black ones" and the switch pictures; a filled rounded shape of one of these colours in a menu is a button (drawn as the glowing bar in its colour), a switch track of these colours is the switch picture.
menu_skin.set_palette(
    buttons=(COLOR_MENU_BUTTON, COLOR_MENU_BUTTON_BLUE, COLOR_MENU_BUTTON_BLUE_DIM, COLOR_MENU_BUTTON_GREYED, COLOR_MENU_ON_BLUE, COLOR_MENU_ON_BLUE_EDGE,
             COLOR_BUTTON_CLOSE, COLOR_BUTTON_CLEAR, COLOR_BUTTON_ADD, COLOR_BUTTON_TOGGLE_ADD, COLOR_MENU_OFF_RED, (0, 0, 0), COLOR_SCREEN_BLACK,
             COLOR_CHANNEL_ON_AIR, tuple(int(_c * CHANNEL_SERVER_CELL_BRIGHTNESS) for _c in COLOR_MENU_BUTTON[:3]),
             tuple(int(_c * CHANNEL_SERVER_CELL_BRIGHTNESS) for _c in COLOR_CHANNEL_ON_AIR[:3])),
    switches_on=(COLOR_MENU_ON_GREEN,),
    switches_off=(COLOR_MENU_SWITCH_OFF, COLOR_MENU_TRACK_OFF),
    switches_greyed=(COLOR_MENU_SWITCH_GREYED, COLOR_MENU_BUTTON_GREYED),
    switches_greyed_on=(COLOR_MENU_LOCKED_SWITCH_ON,))


def sync_button_colors(ui_hue):
    """Notes the highlight colour of the border/text hue (degrees), so a highlight drawn on a button of nearly that colour turns lighter (highlight_color_on); the buttons themselves never change colour."""
    # WARNING: owner 2026-11-29, V2.3.8
    import colorsys
    r, g, b = colorsys.hsv_to_rgb((float(ui_hue) % 360.0) / 360.0, 0.9, 1.0)
    _HIGHLIGHT["color"] = (int(r * 255), int(g * 255), int(b * 255))


def highlight_color_on(fill, highlight):
    """The colour to draw the highlight in over a button filled with `fill`: the highlight itself, or, when the button is a colour of nearly the highlight's hue, the button's own colour mixed THEME_HIGHLIGHT_LIGHTEN_MIX toward white."""
    import colorsys
    if fill is None or highlight is None:
        return highlight
    fh, fs, fv = colorsys.rgb_to_hsv(fill[0] / 255.0, fill[1] / 255.0, fill[2] / 255.0)
    hh, _hs, _hv = colorsys.rgb_to_hsv(highlight[0] / 255.0, highlight[1] / 255.0, highlight[2] / 255.0)
    # WARNING: only a coloured button counts (red, blue, green, yellow); the dark panel and grey buttons have too little colour for a hue to mean anything.
    if fs < 0.35 or fv < 0.25:
        return highlight
    apart = abs(((fh - hh) * 360.0 + 180.0) % 360.0 - 180.0)
    if apart >= THEME_HIGHLIGHT_NEAR_HUE:
        return highlight
    mix = THEME_HIGHLIGHT_LIGHTEN_MIX
    return tuple(int(round(c + (255 - c) * mix)) for c in fill[:3])


def _highlight_border_color(surface, color, rect, width):
    """For a highlight border (the noted highlight colour, drawn with a width): the colour highlight_color_on picks for the button under it, read just inside the border; any other line keeps its colour."""
    hl = _HIGHLIGHT["color"]
    if not width or hl is None or tuple(color[:3]) != hl:
        return color
    try:
        x, y, w, h = (int(v) for v in rect)
        px, py = x + int(width) + 2, y + h // 2
        if not (0 <= px < surface.get_width() and 0 <= py < surface.get_height()) or px >= x + w:
            return color
        under = surface.get_at((px, py))
        if len(under) > 3 and under[3] < 200:
            return color
        return highlight_color_on(tuple(under[:3]), hl)
    except (TypeError, ValueError, pygame.error) as _swallowed_error:
        _log_swallowed("_highlight_border_color: reading the button under the highlight", _swallowed_error)
        return color


def _draw_highlight_rect(surface, color, rect, width, border_radius=0):
    """pygame.draw.rect for a highlight border, in the colour _highlight_border_color picks."""
    menu_skin.rect(surface, _highlight_border_color(surface, color, rect, width), rect, width, border_radius=border_radius)


# ============================================================================
# SECTION: Folder and file pictures
# ============================================================================

# WARNING: owner 2026-12-10: "update the retro tv emulator file explorer and dvd picker to use the blue folder UI that the media organizer is using": the blue folder and the file pictures (assets/images/browser), shown alike in the File Explorer, the DVD picker and the Organizer menu.
# WARNING: owner 2026-12-12 ("these are the new icons. replace the orange cone icon for video files with the icon on the left and the music symbol is now for music files"): a video gets video.png (the clapper), music music.png (the note); the cone (media.png) is removed.
# WARNING: owner 2026-12-12 ("the disc to the left side can be used for optical drive CD or DVD or DVD and CD backup files like .iso"): disc.png for a disc image and for a CD or DVD in a drive.
BROWSER_ICON_FILES = {"folder": "folder.png", "video": "video.png", "music": "music.png", "disc": "disc.png", "file": "file.png"}
BROWSER_VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".m4v", ".mpg", ".mpeg", ".wmv", ".webm", ".ts", ".vob")
BROWSER_DISC_EXTS = (".iso", ".img", ".bin", ".cue", ".nrg", ".mdf", ".mds")
BROWSER_MUSIC_EXTS = (".mp3", ".flac", ".m4a", ".wav", ".ogg", ".wma", ".aac")
_browser_icons = {}


def _browser_icon_dir():
    """The folder and file pictures' folder: assets/images/browser of the program's main folder."""
    return os.path.join(media.resolve_main_dir(), "images", "browser")



def _console_on_by_default(console):
    """game_deck.console_on_by_default: the DVD player and the MENU tile start on, the CD player off."""
    # WARNING: owner 2026-12-12: "make the cd player default off"
    from game_deck import console_on_by_default
    return console_on_by_default(console)

def browser_icon_kind(name, is_dir):
    """Which picture a list row gets: folder for a folder or drive, video for a video, music for a song, disc for a disc image, file for anything else."""
    if is_dir:
        return "folder"
    ext = os.path.splitext(str(name))[1].lower()
    return "video" if ext in BROWSER_VIDEO_EXTS else "music" if ext in BROWSER_MUSIC_EXTS else "disc" if ext in BROWSER_DISC_EXTS else "file"


def browser_icon(kind, size, tint=None):
    """The folder, video, music, disc or file picture `size` pixels square (kept once made), or None when it cannot be read; with tint, a copy washed in that colour (a folder holding something you added)."""
    key = (kind, int(size), tuple(tint) if tint else None)
    if key in _browser_icons:
        return _browser_icons[key]
    picture = None
    path = os.path.join(_browser_icon_dir(), BROWSER_ICON_FILES.get(kind, "file.png"))
    try:
        raw = pygame.image.load(path)
        raw = raw.convert_alpha() if pygame.display.get_surface() is not None else raw
        side = max(1, int(size))
        picture = raw if raw.get_size() == (side, side) else pygame.transform.smoothscale(raw, (side, side))
        if tint:
            wash = picture.copy()
            wash.fill((0, 0, 0, 255), special_flags=pygame.BLEND_RGBA_MULT)
            wash.fill(tuple(tint)[:3] + (0,), special_flags=pygame.BLEND_RGBA_ADD)
            wash.set_alpha(170)
            picture = picture.copy()
            picture.blit(wash, (0, 0))
    except (pygame.error, OSError, ValueError) as icon_error:
        logging.getLogger(__name__).warning("[UI] the folder/file picture %s could not be loaded, rows are drawn without it: %s", path, icon_error)
    _browser_icons[key] = picture
    return picture


# ============================================================================
# SECTION: Drawing & canvas-fit helpers
# ============================================================================


SELECTION_BORDER_WIDTH = media.SELECTION_BORDER_WIDTH

# WARNING: the fallback numbers below must match CHANNEL_SCAN_BAR_HEIGHT_PX, CHANNEL_SCAN_BAR_HEAD_PX, CHANNEL_SCAN_BAR_HALO_MIX in performance_governor.py; they are used only when that module fails to import.
CHANNEL_SCAN_BAR_HEIGHT_PX = performance_governor.CHANNEL_SCAN_BAR_HEIGHT_PX if performance_governor is not None else 3
CHANNEL_SCAN_BAR_HEAD_PX = performance_governor.CHANNEL_SCAN_BAR_HEAD_PX if performance_governor is not None else 6
CHANNEL_SCAN_BAR_HALO_MIX = performance_governor.CHANNEL_SCAN_BAR_HALO_MIX if performance_governor is not None else 0.35
# WARNING: the 12 fallback must match CHANNEL_SCAN_BAR_MIN_PX in performance_governor.py; it is used only when that module fails to import.
CHANNEL_SCAN_BAR_MIN_PX = performance_governor.CHANNEL_SCAN_BAR_MIN_PX if performance_governor is not None else 12


def _menu_close_rect(cx, content_w, content_y, content_h):
    """The one place of the Close button in every settings menu and sub-menu: bottom right of the panel."""
    inset, up, w, h = MENU_CLOSE_BUTTON_PLACE
    return pygame.Rect(cx + content_w - inset - w, content_y + content_h - up, w, h)


def _menu_clear_rect(cx, content_y, content_h):
    """The one place of the Clear Media button in every menu that has one: bottom left of the panel."""
    inset, up, w, h = MENU_CLEAR_BUTTON_PLACE
    return pygame.Rect(cx + inset, content_y + content_h - up, w, h)


# VALUES CHANGE HERE: the words of the remapping windows' reset button
RESET_BUTTON_LABEL = "Reset to Default"
# WARNING: the fallback number below must match RESET_BUTTON_PAD_PX in performance_governor.py; it is used only when that module fails to import.
RESET_BUTTON_PAD_PX = performance_governor.RESET_BUTTON_PAD_PX if performance_governor is not None else 22

# VALUES CHANGE HERE: the words the Send Logs button can show; its width fits the longest so it does not change size while it reports.
SEND_LOGS_BUTTON_WORDS = ("Send Logs", "Sending...", "Logs Sent", "Send Failed", "Not Set Up")


def _menu_send_logs_rect(cx, content_y, content_h, font):
    """The Send Logs button of Advanced Settings: only as wide as its longest word needs, at the left of the panel, level with Close."""
    _inset, up, _w, h = MENU_CLEAR_BUTTON_PLACE
    width = max(font.size(word)[0] for word in SEND_LOGS_BUTTON_WORDS) + 2 * MENU_SEND_LOGS_PAD_PX
    return pygame.Rect(cx + MENU_SEND_LOGS_INSET_PX, content_y + content_h - up, width, h)


def _draw_shared_button(canvas, rect, color, label, focused, font, focus_color, text_color=None):
    """Draws one shared button (Close, Clear Media, Yes, No): the filled shape, the focus border and the centred label."""
    menu_skin.rect(canvas, color, rect, border_radius=4)
    if focused:
        _aa_rounded_rect(canvas, focus_color, rect, SELECTION_BORDER_WIDTH, border_radius=4)
    lbl = font.render(label, True, text_color or COLOR_TEXT_WHITE)
    canvas.blit(lbl, (rect.x + rect.w // 2 - lbl.get_width() // 2, rect.y + rect.h // 2 - lbl.get_height() // 2))


def _menu_title_surface(text):
    """Renders the title of a settings menu or sub-menu: gold, one size everywhere."""
    return _get_font("Courier New", MENU_TITLE_FONT_SIZE, bold=True).render(text, True, COLOR_ARCADE_GOLD)


def _blit_menu_title(canvas, surf, x, y):
    """Draws a title surface with its gold underline, the same in every menu."""
    canvas.blit(surf, (x, y))
    line_y = y + surf.get_height() + MENU_TITLE_UNDERLINE_GAP_PX
    menu_skin.rect(canvas, COLOR_ARCADE_GOLD, (x, line_y, surf.get_width(), MENU_TITLE_UNDERLINE_THICKNESS_PX))


_installed_version_cache = {}


def _installed_version_text(db):
    """The installed version as it is written in the app's name, V1.6.9; empty when this copy has no version (a source run), so nothing is drawn."""
    base_dir = str(getattr(db, "base_dir", "") or "")
    if base_dir not in _installed_version_cache:
        text = ""
        try:
            import auto_updater
            version = str(auto_updater.current_version(base_dir, getattr(db, "config", None)) or "").strip()
            if version and version != "0.0.0":
                text = "V" + version
        except Exception as exc:
            log.info("[MENU] Version not read for the Advanced Settings menu: %s", exc)
        _installed_version_cache[base_dir] = text
    return _installed_version_cache[base_dir]


def _draw_menu_version(canvas, cx, content_y, content_h, text, font, above_button=False):
    """Draws the version at the bottom left of a menu, level with the Close button, or, when above_button is True, centred just above the Send Logs button that sits there."""
    if not text:
        return
    inset, up, _w, h = MENU_CLEAR_BUTTON_PLACE
    label = font.render(text, True, COLOR_ARCADE_GOLD)
    if above_button:
        button = _menu_send_logs_rect(cx, content_y, content_h, font)
        canvas.blit(label, (button.x + (button.w - label.get_width()) // 2, button.y - label.get_height() - MENU_VERSION_ABOVE_GAP_PX))
        return
    canvas.blit(label, (cx + inset, content_y + content_h - up + (h - label.get_height()) // 2))


def _draw_menu_close(canvas, cx, content_w, content_y, content_h, focused, font, focus_color, mouse_state=None):
    """Draws the Close button of a settings menu at its one place, in its one colour; mouse_state (the app_state values that pick it) lets the mouse use it (F6)."""
    _rect = _menu_close_rect(cx, content_w, content_y, content_h)
    _draw_shared_button(canvas, _rect, COLOR_BUTTON_CLOSE, "Close", focused, font, focus_color)
    if mouse_state is not None:
        mouse_target(canvas, _rect, mouse_state)


def _draw_reset_button(canvas, center_x, y, focused, font, focus_color):
    """Draws the Reset to Default button of a remapping window, centred on center_x between its other buttons; returns its rect."""
    w, h = font.size(RESET_BUTTON_LABEL)[0] + 2 * RESET_BUTTON_PAD_PX, MENU_CLOSE_BUTTON_PLACE[3]
    rect = pygame.Rect(center_x - w // 2, y, w, h)
    _draw_shared_button(canvas, rect, COLOR_BUTTON_CLEAR, RESET_BUTTON_LABEL, focused, font, focus_color)
    return rect


def _draw_menu_clear(canvas, cx, content_y, content_h, focused, has_media, font, focus_color):
    """Draws the Clear Media button at its one place: darker red, greyed when there is nothing to clear."""
    rect = _menu_clear_rect(cx, content_y, content_h)
    color = COLOR_BUTTON_CLEAR if has_media else COLOR_MENU_BUTTON_GREYED
    _draw_shared_button(canvas, rect, color, "Clear Media", focused, font, focus_color,
                        text_color=None if has_media else COLOR_MENU_TEXT_GREYED)
    return rect


def popup_yes_no_rects(center_x, btn_y):
    """(yes rect, no rect) of every Yes/No popup: Yes left and No right of the centre."""
    w, h = POPUP_YES_NO_SIZE
    return (pygame.Rect(center_x - POPUP_YES_NO_OFFSET - w // 2, btn_y, w, h),
            pygame.Rect(center_x + POPUP_YES_NO_OFFSET - w // 2, btn_y, w, h))


def draw_popup_yes_no(surface, center_x, btn_y, selection, focused, font, focus_color, mouse_state=None):
    """Draws the Yes and No buttons of a popup in their one place and colours: Yes green on the left, No red (the Close colour) on the right; the picked one has the border/text colour edge, like every other button. mouse_state(choice) gives the app_state values that pick "Yes" or "No", so the mouse can point at and click them (F6)."""
    yes_rect, no_rect = popup_yes_no_rects(center_x, btn_y)
    _draw_shared_button(surface, yes_rect, COLOR_BUTTON_YES, "YES", focused and selection == "Yes", font, focus_color)
    _draw_shared_button(surface, no_rect, COLOR_BUTTON_NO, "NO", focused and selection == "No", font, focus_color)
    if mouse_state is not None:
        mouse_target(surface, yes_rect, mouse_state("Yes"), modal=True)
        mouse_target(surface, no_rect, mouse_state("No"), modal=True)
    return yes_rect, no_rect


# ============================================================================
# SECTION: Mouse targets (F6, owner 2026-11-29: "just if a menu opens click a button vs navigation and hitting enter")
# ============================================================================
# WARNING: owner 2026-11-29: the mouse works only in the menu, its popups and the controls menu (never Channel 03, the TV guide, channel changing or volume), and the keyboard keeps working; a button drawn there says which app_state values pick it, pointing at it sets them (the highlight moves there, as the arrows would) and a click sets them and presses Enter, so every press still goes through the keyboard's own code.
_MOUSE = {"frame": [], "building": None, "canvas": None, "switches": [], "building_switches": None}


def mouse_frame_begin():
    """Forgets the buttons of the frame before; the frame about to be drawn registers its own."""
    _MOUSE["frame"] = []
    _MOUSE["switches"] = []


def _mouse_switch(surface, rect):
    """menu_skin.on_switch: a switch drawn this frame (on the menu canvas being built, or on the screen), for mouse_hit."""
    if _MOUSE["building_switches"] is not None and surface is _MOUSE["canvas"]:
        _MOUSE["building_switches"].append(tuple(int(v) for v in rect))
        return
    try:
        ox, oy = surface.get_abs_offset()
    except Exception as _swallowed_error:
        _log_swallowed("_mouse_switch: reading the surface's place on the screen", _swallowed_error)
        ox, oy = 0, 0
    _MOUSE["switches"].append((rect[0] + ox, rect[1] + oy, rect[2], rect[3]))


menu_skin.on_switch = _mouse_switch


def _switch_target(targets, px, py):
    """For a press on a switch with no button of its own: the button on its row nearest to it (its name), or None."""
    for sx, sy, sw, sh in reversed(_MOUSE["switches"]):
        if not (sx <= px < sx + sw and sy <= py < sy + sh):
            continue
        # WARNING: the switch's name is the button before it on its row; a button after it (Watermark's Add) is taken only when no name is near.
        cy, best, rank_best, reach = sy + sh / 2.0, None, None, max(3 * sh, 60)
        for t in targets:
            x, y, w, h = t["rect"]
            if not (y <= cy < y + h):
                continue
            left = x + w <= sx + 1
            gap = sx - (x + w) if left else (x - (sx + sw) if x >= sx + sw else 0)
            rank = (0 if left else 1, gap)
            if 0 <= gap <= reach and (rank_best is None or rank < rank_best):
                best, rank_best = t, rank
        if best is not None:
            return best
    return None


# WARNING: the fallback number below must match MOUSE_SLIDER_GRAB_PX in performance_governor.py; it is used only when that module fails to import.
MOUSE_SLIDER_GRAB_PX = performance_governor.MOUSE_SLIDER_GRAB_PX if performance_governor is not None else 14


def slider_track(x, y, w, h, value, low, high, step=None):
    """The bar of a slider for mouse_target(track=...): its place on the canvas, its value now, its lowest and highest values, the value one A or D press moves (menu_nav.SLIDER_STEP when not given) and how near the knob a press grabs it (MOUSE_SLIDER_GRAB_PX)."""
    return {"x": float(x), "y": float(y), "w": float(max(1, w)), "h": float(h), "value": float(value), "low": float(low), "high": float(high),
            "step": float(step if step is not None else menu_nav.SLIDER_STEP), "grab": float(MOUSE_SLIDER_GRAB_PX)}


def mouse_target(surface, rect, state, enter=True, hover=True, modal=False, slider=False, hover_state=None, track=None):
    """Registers one button the mouse can use: `rect` on `surface` (the menu canvas being built, or the screen or one of its subsurfaces), `state` the app_state values that pick it, `enter` whether a click also presses Enter, `hover` whether pointing at it moves the highlight, `modal` for a popup's button (while one shows, only popup buttons answer), `slider` for a row that A and D move (dragging and the wheel step it), `hover_state` the app_state values pointing at it sets in place of `state` (a click still sets `state`), `track` a slider's bar from slider_track (a press beside its knob jumps and a drag follows the pointer)."""
    target = {"rect": tuple(int(v) for v in rect), "state": dict(state), "enter": bool(enter), "hover": bool(hover), "modal": bool(modal), "slider": bool(slider),
              "hover_state": dict(hover_state) if hover_state is not None else None, "track": dict(track) if track is not None else None}
    if _MOUSE["building"] is not None and surface is _MOUSE["canvas"]:
        _MOUSE["building"].append(target)
        return
    try:
        ox, oy = surface.get_abs_offset()
    except Exception as _swallowed_error:
        _log_swallowed("mouse_target: reading the surface's place on the screen", _swallowed_error)
        ox, oy = 0, 0
    x, y, w, h = target["rect"]
    target["rect"] = (x + ox, y + oy, w, h)
    if target["track"] is not None:
        target["track"]["x"] += ox
        target["track"]["y"] += oy
    _MOUSE["frame"].append(target)


def _mouse_menu(rect, layer, selection, **state):
    """Registers a button of the menu canvas being built: picking it puts the menu on `layer` with `selection` as its highlighted row (and any other app_state values given)."""
    mouse_target(_MOUSE["canvas"], rect, dict({"menu_layer": layer, "menu_selection_index": selection}, **state))


def _mouse_add_menu(targets, surface, pos, scale):
    """Puts the menu canvas's buttons on the screen: scaled with the canvas (scale, or (across, down) when the screen's glass stretches the picture) and moved to where it is drawn."""
    try:
        ox, oy = surface.get_abs_offset()
    except Exception as _swallowed_error:
        _log_swallowed("_mouse_add_menu: reading the surface's place on the screen", _swallowed_error)
        ox, oy = 0, 0
    for t in targets or ():
        x, y, w, h = t["rect"]
        placed = dict(t)
        sx, sy = scale if isinstance(scale, tuple) else (scale, scale)
        placed["rect"] = (ox + pos[0] + x * sx, oy + pos[1] + y * sy, w * sx, h * sy)
        if t.get("track") is not None:
            tr = dict(t["track"])
            tr.update(x=ox + pos[0] + tr["x"] * sx, y=oy + pos[1] + tr["y"] * sy, w=tr["w"] * sx, h=tr["h"] * sy, grab=tr["grab"] * sx)
            placed["track"] = tr
        _MOUSE["frame"].append(placed)


def _mouse_add_switches(switches, surface, pos, scale):
    """Puts the menu canvas's switches on the screen, as _mouse_add_menu does its buttons."""
    try:
        ox, oy = surface.get_abs_offset()
    except Exception as _swallowed_error:
        _log_swallowed("_mouse_add_switches: reading the surface's place on the screen", _swallowed_error)
        ox, oy = 0, 0
    sx, sy = scale if isinstance(scale, tuple) else (scale, scale)
    for x, y, w, h in switches or ():
        _MOUSE["switches"].append((ox + pos[0] + x * sx, oy + pos[1] + y * sy, w * sx, h * sy))


def mouse_hit(pos):
    """The button under `pos` (screen coordinates, the drawn-last on top), or None; while a popup's buttons are drawn, only they answer."""
    targets = _MOUSE["frame"]
    if any(t["modal"] for t in targets):
        targets = [t for t in targets if t["modal"]]
    px, py = pos
    for t in reversed(targets):
        x, y, w, h = t["rect"]
        if x <= px < x + w and y <= py < y + h:
            return t
    return _switch_target(targets, px, py)


# WARNING: the fallback number below must match LOCK_GREY_MULTIPLY in assets/performance_governor.py.
LOCK_GREY_MULTIPLY = performance_governor.LOCK_GREY_MULTIPLY if performance_governor is not None else (140, 140, 140)


# SECTION: per-button greying of the channel sub menu (Kiosk or a server channel)
_LOCK_STATE = {"rec": None, "rings": [], "paused": False, "ring": (0, 0, 0)}


def _lock_begin(active, ring_color=(0, 0, 0)):
    """Starts recording the buttons the channel sub menu draws (only when its buttons are to be greyed); ring_color is the green highlight colour."""
    _LOCK_STATE["rec"] = [] if active else None
    _LOCK_STATE["ring"] = tuple(ring_color[:3])
    _LOCK_STATE["rings"] = []
    _LOCK_STATE["paused"] = False


def _lock_pause(paused):
    """Buttons drawn while paused stay as they are (the ones that remain usable)."""
    _LOCK_STATE["paused"] = bool(paused)


def _lock_add(rect, radius):
    if _LOCK_STATE["rec"] is not None and not _LOCK_STATE["paused"]:
        _LOCK_STATE["rec"].append((tuple(int(v) for v in rect), int(radius)))


def _lock_rect(surface, color, rect, *args, **kwargs):
    """pygame.draw.rect that also remembers a filled button-sized rounded rect while recording."""
    menu_skin.rect(surface, color, rect, *args, **kwargs)
    _width = args[0] if args else kwargs.get("width", 0)
    _radius = kwargs.get("border_radius", 0)
    if not _width and _radius and 20 <= rect[3] <= 60 and rect[2] >= 20:
        _lock_add(rect, _radius)


def _grey_rects(canvas, rects):
    """Greys each (x, y, w, h), radius button on its own: grey picture, grey text, rounded like the button."""
    for (_x, _y, _w, _h), _radius in rects:
        _clip = pygame.Rect(_x, _y, _w, _h).clip(canvas.get_rect())
        if _clip.w <= 0 or _clip.h <= 0:
            continue
        _piece = pygame.Surface(_clip.size, pygame.SRCALPHA)
        _piece.blit(canvas, (0, 0), _clip)
        _gray = getattr(pygame.transform, "grayscale", None)
        if _gray is not None:
            _piece = _gray(_piece)
        _piece.fill(LOCK_GREY_MULTIPLY, special_flags=pygame.BLEND_RGB_MULT)
        _mask = pygame.Surface(_clip.size, pygame.SRCALPHA)
        menu_skin.rect(_mask, pygame.Color("white"), (_x - _clip.x, _y - _clip.y, _w, _h), border_radius=_radius)
        _piece = _piece.convert_alpha()
        _piece.blit(_mask, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
        canvas.blit(_piece, _clip.topleft)


def _lock_end(canvas):
    """Greys every recorded button on its own (grey picture, grey text, rounded like the button), then draws the green highlight rings back on top; stops recording."""
    _rec = _LOCK_STATE["rec"]
    _rings = _LOCK_STATE["rings"]
    _LOCK_STATE["rec"] = None
    _LOCK_STATE["rings"] = []
    _LOCK_STATE["paused"] = False
    if not _rec:
        return
    _grey_rects(canvas, _rec)
    for _rect, _width, _radius, _ring in _rings:
        menu_skin.rect(canvas, _ring, _rect, _width, border_radius=_radius)


def _aa_rounded_rect(surface, color, rect, width=0, border_radius=0, supersample=4):
    """Anti-aliased replacement for pygame.draw.rect with border_radius."""
    x, y, w, h = rect
    _asked = color
    # WARNING: owner 2026-12-09: "make sure the old highlights fit the new buttons"; a highlight around a button, tab or switch drawn from the menu pictures takes their round ends (menu_skin.corner_for).
    if width:
        border_radius = menu_skin.corner_for(surface, rect, border_radius)
    if w > 0 and h > 0:
        color = _highlight_border_color(surface, color, rect, width)
    if _LOCK_STATE["rec"] is not None and not _LOCK_STATE["paused"] and width and tuple(_asked[:3]) == _LOCK_STATE["ring"]:
        _LOCK_STATE["rings"].append((tuple(int(v) for v in rect), int(width), int(border_radius), tuple(color[:3])))
    if w <= 0 or h <= 0:
        return
    if not media.CRT_WARP_ACTIVE:
        menu_skin.rect(surface, color, rect, width, border_radius=border_radius)
        return
    ss = max(1, int(supersample))
    big_w, big_h = max(1, round(w * ss)), max(1, round(h * ss))
    big_surf = pygame.Surface((big_w, big_h), pygame.SRCALPHA)
    big_width = int(width) * ss if width else 0
    big_radius = int(border_radius) * ss if border_radius else 0
    menu_skin.rect(big_surf, color, (0, 0, big_w, big_h), big_width, border_radius=big_radius)
    small_surf = pygame.transform.smoothscale(big_surf, (max(1, round(w)), max(1, round(h))))
    surface.blit(small_surf, (x, y))


def fit_design_canvas(canvas_w, canvas_h, real_w, real_h, margin=20):
    """Placement math for centering a fixed-design-size overlay in the window: native size if it fits, else shrunk to fit."""
    if real_w >= canvas_w and real_h >= canvas_h:
        return canvas_w, canvas_h, (real_w - canvas_w) // 2, (real_h - canvas_h) // 2
    shrink_w = min(canvas_w, real_w - margin)
    shrink_h = int(shrink_w * (canvas_h / canvas_w))
    if shrink_h > real_h - margin:
        shrink_h = real_h - margin
        shrink_w = int(shrink_h * (canvas_w / canvas_h))
    return shrink_w, shrink_h, (real_w - shrink_w) // 2, (real_h - shrink_h) // 2


def fit_menu_envelope(real_w, real_h, db=None, margin=16):
    """The on-screen envelope the Main Menu, Controls splash, and File Explorer are all boxed into."""
    _bezel_on = bool(db is not None and db.config.get("fake_43_border_enabled", False))
    if _bezel_on:
        env_w = max(1, real_w - margin * 2)
        env_h = max(1, real_h - margin * 2)
        return env_w, env_h, (real_w - env_w) // 2, (real_h - env_h) // 2, True
    aspect = 4.0 / 3.0
    if real_h and abs((real_w / real_h) - aspect) < 0.02:
        env_w = max(1, real_w - margin * 2)
        env_h = max(1, real_h - margin * 2)
        return env_w, env_h, (real_w - env_w) // 2, (real_h - env_h) // 2, False
    if real_w / real_h > aspect:
        box_h = real_h
        box_w = int(box_h * aspect)
    else:
        box_w = real_w
        box_h = int(box_w / aspect)
    box_x = (real_w - box_w) // 2
    box_y = (real_h - box_h) // 2
    env_w = max(1, box_w - margin * 2)
    env_h = max(1, box_h - margin * 2)
    env_x = box_x + margin
    env_y = box_y + margin
    return env_w, env_h, env_x, env_y, False


# ============================================================================
# SECTION: Menu-fit shrink for bezel styles
# ============================================================================


_BEZEL_STYLES_WITH_MENU_SHRINK = (1, 2)
# WARNING: the fallback number below must match MENU_FIT_SHRINK_FACTOR in performance_governor.py; it is used only when that module fails to import.
_MENU_FIT_SHRINK_FACTOR = performance_governor.MENU_FIT_SHRINK_FACTOR if performance_governor is not None else 0.94


def _menu_fit_shrink_factor(db):
    """Return _MENU_FIT_SHRINK_FACTOR while the Bezel toggle is on with style 1 or 2, else 1.0."""
    if db is None:
        return 1.0
    if not bool(db.config.get("fake_43_border_enabled", False)):
        return 1.0
    style = db.config.get("bezel_style", 1)
    try:
        style = int(style)
    except (TypeError, ValueError) as _swallowed_error:
        _log_swallowed("_menu_fit_shrink_factor: style = int(style)", _swallowed_error)
        style = 1
    if style in _BEZEL_STYLES_WITH_MENU_SHRINK:
        return _MENU_FIT_SHRINK_FACTOR
    return 1.0


# ============================================================================
# SECTION: Main Menu panel rectangle
# ============================================================================

# WARNING: the fallback numbers below must match MENU_CANVAS_W, MENU_CANVAS_H in performance_governor.py; they are used only when that module fails to import.
MENU_CANVAS_W = performance_governor.MENU_CANVAS_W if performance_governor is not None else 1036
MENU_CANVAS_H = performance_governor.MENU_CANVAS_H if performance_governor is not None else 680


# WARNING: the fallback numbers below must match MENU_GAP_OF_HEIGHT and MENU_SQUEEZE_TOLERANCE in performance_governor.py; they are used only when that module fails to import.
MENU_GAP_OF_HEIGHT = getattr(performance_governor, "MENU_GAP_OF_HEIGHT", 78.0 / 1080.0) if performance_governor is not None else 78.0 / 1080.0
MENU_SQUEEZE_TOLERANCE = getattr(performance_governor, "MENU_SQUEEZE_TOLERANCE", 0.01) if performance_governor is not None else 0.01
_MENU_SIZE_LOGGED = set()


def menu_size_for_screen(real_w, real_h):
    """(w, h) of the Main Menu on a screen of real_w by real_h with the Bezel off: MENU_GAP_OF_HEIGHT of the height free above and below, the menu's own shape across; squeezed side to side to leave that same gap on each side when the full width would leave less, or would not fit."""
    # WARNING: owner 2026-12-14 ("top and bottom gap are the same gap across all resolution sizes ... if that gap is smaller then the top and bottom gap or if the menu is going off screen, then it gets squeezed side to side to match the top and bottom gap"): one rule for every screen, no table of sizes.
    gap = int(round(real_h * MENU_GAP_OF_HEIGHT))
    h = max(1, int(real_h) - 2 * gap)
    full_w = max(1, int(round(h * MENU_CANVAS_W / float(MENU_CANVAS_H))))
    side = (int(real_w) - full_w) / 2.0
    w = full_w if side >= gap else max(1, int(real_w) - 2 * gap)
    key = (int(real_w), int(real_h))
    if key not in _MENU_SIZE_LOGGED:
        _MENU_SIZE_LOGGED.add(key)
        log.info("[MENU SIZE] the screen %dx%d: %d px free above and below; the menu is %dx%d, %s", key[0], key[1], gap, w, h,
                 "full size, %d px free on each side" % int(side) if w == full_w else "squeezed side to side from %d to leave %d px on each side" % (full_w, gap))
    return w, h


def menu_scales(real_w, real_h, db=None):
    """(across, down): screen pixels per menu design pixel on a surface of real_w by real_h, the Main Menu's width over MENU_CANVAS_W and its height over MENU_CANVAS_H; both the across scale when the menu has its own shape (within MENU_SQUEEZE_TOLERANCE)."""
    _x, _y, w, h = menu_panel_rect(real_w, real_h, db)
    across, down = w / float(MENU_CANVAS_W), h / float(MENU_CANVAS_H)
    if abs(across - down) <= MENU_SQUEEZE_TOLERANCE * down:
        return across, across
    return across, down


def canvas_scale(stamp_w, canvas_w, stamp_h=None, canvas_h=None):
    """The scale to put a canvas's mouse buttons on the screen with: stamp_w / canvas_w, or (across, down) when the canvas was squeezed to a shape of its own."""
    across = stamp_w / float(canvas_w)
    if stamp_h is None or not canvas_h:
        return across
    down = stamp_h / float(canvas_h)
    if abs(across - down) <= MENU_SQUEEZE_TOLERANCE * down:
        return across
    return across, down


def menu_panel_rect(real_w, real_h, db=None):
    """Returns (x, y, w, h): where the Main Menu panel sits on a surface of real_w by real_h; the File Explorer is sized by this same function."""
    # WARNING: the Main Menu and the File Explorer must both take their size from here; a second copy of this math makes them drift apart.
    env_w, env_h, env_x, env_y, stretch_fill = fit_menu_envelope(real_w, real_h, db)
    if not stretch_fill and _menu_fit_shrink_factor(db) == 1.0:
        fit_w, fit_h = menu_size_for_screen(real_w, real_h)
        return (int(real_w) - fit_w) // 2, (int(real_h) - fit_h) // 2, fit_w, fit_h
    if stretch_fill:
        fit_w, fit_h = env_w, env_h
    else:
        fit_w = env_w
        fit_h = int(fit_w * (float(MENU_CANVAS_H) / MENU_CANVAS_W))
        if fit_h > env_h:
            fit_h = env_h
            fit_w = int(fit_h * (float(MENU_CANVAS_W) / MENU_CANVAS_H))
    shrink = _menu_fit_shrink_factor(db)
    if shrink != 1.0:
        fit_w = max(1, int(fit_w * shrink))
        fit_h = max(1, int(fit_h * shrink))
    return env_x + (env_w - fit_w) // 2, env_y + (env_h - fit_h) // 2, fit_w, fit_h


def design_factors(real_w, real_h, db=None):
    """(across, down): screen pixels per pixel of the design surface draw_at_menu_scale draws on for a surface of real_w by real_h; (1.0, 1.0) when it draws straight on the surface."""
    across, down = menu_scales(real_w, real_h, db)
    if real_w <= 0 or real_h <= 0 or (abs(across - 1.0) < 0.001 and abs(down - 1.0) < 0.001):
        return 1.0, 1.0
    if across == down:
        factor = real_w / float(max(1, int(round(real_w / across))))
        return factor, factor
    design_w, design_h = max(1, int(round(real_w / across))), max(1, int(round(real_h / down)))
    return real_w / float(design_w), real_h / float(design_h)


# WARNING: the fallback number below must match MENU_SCALE_SOLID_SNAP in performance_governor.py; it is used only when that module fails to import.
MENU_SCALE_SOLID_SNAP = performance_governor.MENU_SCALE_SOLID_SNAP if performance_governor is not None else 6


def smoothscale_keep_solid(surf, size):
    """pygame.transform.smoothscale for a menu picture: a pixel that was fully solid stays fully solid (smoothscale rounds 255 down to as low as 251 when it shrinks, so the picture behind showed through a menu at 100% opacity)."""
    scaled = pygame.transform.smoothscale(surf, size)
    if not (scaled.get_flags() & pygame.SRCALPHA):
        return scaled
    try:
        alpha = pygame.surfarray.pixels_alpha(scaled)
        try:
            alpha[alpha >= 255 - MENU_SCALE_SOLID_SNAP] = 255
        finally:
            del alpha
    except Exception as _swallowed_error:
        _log_swallowed("smoothscale_keep_solid: pygame.surfarray.pixels_alpha(scaled)", _swallowed_error)
    return scaled


def draw_at_menu_scale(surface, db, draw):
    """Runs draw(design) on a clear surface the size of this one divided by the menus' scales, then lays it over this one at those scales, its mouse buttons moved with it; returns what draw returned. Every menu page and pop-up drawn outside the Main Menu's own canvas is drawn through here."""
    # WARNING: owner 2026-12-13 ("make sure this translates to all other menus ... yes no pop ups, controls menu, esc pop up, etc") and 2026-12-14 ("so we dont ever have to chase resizing stuff across the menu again"): every pop-up and sub menu takes its size and its squeeze from the Main Menu on every screen.
    real_w, real_h = surface.get_size()
    fx, fy = design_factors(real_w, real_h, db)
    if real_w <= 0 or real_h <= 0 or (fx == 1.0 and fy == 1.0):
        return draw(surface)
    design_w, design_h = max(1, int(round(real_w / fx))), max(1, int(round(real_h / fy)))
    design = pygame.Surface((design_w, design_h), pygame.SRCALPHA)
    held_building, held_canvas, held_switches = _MOUSE["building"], _MOUSE["canvas"], _MOUSE["building_switches"]
    _MOUSE["building"], _MOUSE["canvas"], _MOUSE["building_switches"] = [], design, []
    try:
        result = draw(design)
    finally:
        targets, switches = _MOUSE["building"], _MOUSE["building_switches"]
        _MOUSE["building"], _MOUSE["canvas"], _MOUSE["building_switches"] = held_building, held_canvas, held_switches
    surface.blit(smoothscale_keep_solid(design, (real_w, real_h)), (0, 0))
    scale = canvas_scale(real_w, design_w, real_h, design_h)
    _mouse_add_menu(targets, surface, (0, 0), scale)
    _mouse_add_switches(switches, surface, (0, 0), scale)
    return result


# ============================================================================
# SECTION: Remote & DVD key bindings
# ============================================================================


REMOTE_REMAP_ACTIONS = [
    ("w",     "Nav Up"),
    ("s",     "Nav Dwn"),
    ("a",     "Nav Lft"),
    ("d",     "Nav Rt"),
    ("enter", "Select"),
    ("up",    "Ch Up"),
    ("down",  "Ch Dwn"),
    ("right", "Volume Up"),
    ("left",  "Volume Dwn"),
    ("n",     "Mute"),
    ("m",     "Menu"),
    ("c",     "Controls Menu"),
    ("esc",   "Back/Minimize"),
]

NUMBER_REMAP_ACTIONS = [(str(i), str(i)) for i in range(10)]

DEFAULT_REMOTE_BINDINGS = {
    "w": pygame.K_w, "a": pygame.K_a, "s": pygame.K_s, "d": pygame.K_d,
    "up": pygame.K_UP, "down": pygame.K_DOWN, "left": pygame.K_LEFT, "right": pygame.K_RIGHT,
    "enter": pygame.K_RETURN, "esc": pygame.K_ESCAPE,
    "n": pygame.K_n, "m": pygame.K_m, "c": pygame.K_c,
}
for _i in range(10):
    DEFAULT_REMOTE_BINDINGS[str(_i)] = getattr(pygame, f"K_{_i}")
del _i

_SDLK_MASK = 0x40000000

_REMOTE_KEY_NAME_OVERRIDES = {
    pygame.K_RETURN:    "ENTER",   pygame.K_ESCAPE: "ESC",      pygame.K_SPACE:  "SPACE",
    pygame.K_UP:        "UP",      pygame.K_DOWN:   "DOWN",      pygame.K_LEFT:   "LEFT",
    pygame.K_RIGHT:     "RIGHT",   pygame.K_BACKSPACE: "BKSP",   pygame.K_TAB:    "TAB",
    pygame.K_LSHIFT:    "L-SHIFT", pygame.K_RSHIFT: "R-SHIFT",
    pygame.K_LCTRL:     "L-CTRL",  pygame.K_RCTRL:  "R-CTRL",
    pygame.K_LALT:      "L-ALT",   pygame.K_RALT:   "R-ALT",
    pygame.K_F1:  "F1",  pygame.K_F2:  "F2",  pygame.K_F3:  "F3",  pygame.K_F4:  "F4",
    pygame.K_F5:  "F5",  pygame.K_F6:  "F6",  pygame.K_F7:  "F7",  pygame.K_F8:  "F8",
    pygame.K_F9:  "F9",  pygame.K_F10: "F10", pygame.K_F11: "F11", pygame.K_F12: "F12",
    pygame.K_INSERT:   "INS",   pygame.K_DELETE: "DEL",
    pygame.K_HOME:     "HOME",  pygame.K_END:    "END",
    pygame.K_PAGEUP:   "PGUP",  pygame.K_PAGEDOWN: "PGDN",
    pygame.K_NUMLOCK:  "NUMLK", pygame.K_CAPSLOCK: "CAPSLK",
    pygame.K_PRINT:    "PRINT", pygame.K_PAUSE:    "PAUSE",
    pygame.K_KP_ENTER:    "KP-ENT", pygame.K_KP_PERIOD:   "KP-.",
    pygame.K_KP_PLUS:     "KP-+",   pygame.K_KP_MINUS:    "KP--",
    pygame.K_KP_MULTIPLY: "KP-*",   pygame.K_KP_DIVIDE:   "KP-/",
    pygame.K_KP0: "KP-0", pygame.K_KP1: "KP-1", pygame.K_KP2: "KP-2",
    pygame.K_KP3: "KP-3", pygame.K_KP4: "KP-4", pygame.K_KP5: "KP-5",
    pygame.K_KP6: "KP-6", pygame.K_KP7: "KP-7", pygame.K_KP8: "KP-8",
    pygame.K_KP9: "KP-9",
    _SDLK_MASK | 258: "MED-NEXT",
    _SDLK_MASK | 259: "MED-PREV",
    _SDLK_MASK | 260: "MED-STOP",
    _SDLK_MASK | 261: "MED-PLAY",
    _SDLK_MASK | 262: "MED-MUTE",
    _SDLK_MASK | 285: "MED-REW",
    _SDLK_MASK | 286: "MED-FF",
}


def _remote_key_label(key_code):
    if key_code is None:
        return "---"
    if key_code in _REMOTE_KEY_NAME_OVERRIDES:
        return _REMOTE_KEY_NAME_OVERRIDES[key_code]
    try:
        name = pygame.key.name(key_code)
        if name and name not in ("", "unknown key"):
            return name.upper()[:8]
    except Exception as _swallowed_error:
        _log_swallowed("_remote_key_label: name = pygame.key.name(key_code)", _swallowed_error)
    return f"#{key_code & 0xFFFF}"[:8]


def _get_remote_binding(db, action):
    bindings = db.config.get("remote_bindings", {}) if db is not None else {}
    return bindings.get(action, DEFAULT_REMOTE_BINDINGS.get(action))


DVD_MAP_ACTIONS = [
    (menu_nav.DVD_PLAY_PAUSE,   "Play / Pause"),
    (menu_nav.DVD_REWIND,       "Rewind  (hold = fast)"),
    (menu_nav.DVD_FAST_FORWARD, "Fast Forward  (hold = fast)"),
    (menu_nav.DVD_RETURN_MENU,  "Return to Main Menu"),
]
DVD_MAP_DEFAULTS = {action: menu_nav.dvd_default_binding(action) for action in menu_nav.DVD_ACTIONS}
DVD_MAP_TAB_NAMES = ("Keyboard / Remote", "Controller")


def dvd_map_binding_name(db, action, tab):
    """The name of the key (tab 0) or the controller button (tab 1) a DVD player action has now."""
    if not tab:
        return _remote_key_label(get_dvd_binding(db, action))
    # WARNING: game_deck imports this module, so it is taken once both are loaded.
    import game_deck
    stored = (db.config.get("dvd_pad_bindings") or {}) if db is not None else {}
    return game_deck.dvd_pad_button_name(stored.get(action, game_deck.DVD_PAD_DEFAULTS[action]))


def get_dvd_binding(db, action):
    """Current key bound to a DVD transport action (falls back to default)."""
    bindings = db.config.get("dvd_bindings", {}) if db is not None else {}
    return bindings.get(action, DVD_MAP_DEFAULTS.get(action))


# ============================================================================
# SECTION: DVD button-mapping popup
# ============================================================================


def render_dvd_button_mapping_popup(surface, app_state, db):
    """Render dvd button mapping popup, its buttons and switches drawn from the menu pictures (menu_skin)."""
    with menu_skin.building():
        return draw_at_menu_scale(surface, db, lambda design: _render_dvd_button_mapping_popup_unskinned(design, app_state, db))


def _render_dvd_button_mapping_popup_unskinned(surface, app_state, db):
    import colorsys

    cursor      = app_state.get("dvd_map_cursor", 0)
    capturing   = app_state.get("dvd_map_capturing", False)
    capture_idx = app_state.get("dvd_map_capture_idx", 0)
    tab         = app_state.get("dvd_map_tab", 0)

    ui_hue = db.config.get("theme_ui_hue", 140) / 360.0 if db is not None else 140 / 360.0
    r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.9, 1.0)
    NEON_GREEN = (int(r * 255), int(g * 255), int(b * 255))
    TEXT_WHITE = COLOR_TEXT_WHITE
    PANEL_BG   = COLOR_MENU_DVD_MAP_PANEL
    ROW_BG     = COLOR_MENU_BUTTON
    KEY_BG     = COLOR_MENU_DVD_MAP_KEY
    DIM        = COLOR_MENU_DIM_TEXT

    sw, sh = surface.get_size()
    win_w, win_h = 640, 520
    win_x = (sw - win_w) // 2
    win_y = (sh - win_h) // 2

    menu_skin.rect(surface, PANEL_BG, (win_x, win_y, win_w, win_h), border_radius=10)
    _aa_rounded_rect(surface, NEON_GREEN, (win_x, win_y, win_w, win_h), 2, border_radius=10)

    f_body  = _get_font("Courier New", 22, bold=True)
    f_key   = f_body
    f_btn   = _get_font("Courier New", 19, bold=True)
    f_small = _get_font("Courier New", MENU_MIN_FONT_PX, bold=False)

    title = _menu_title_surface("DVD BUTTON MAPPING")
    _blit_menu_title(surface, title, win_x + win_w // 2 - title.get_width() // 2, win_y + 18)

    _reject_flash = app_state.get("_dvd_map_reject_flash")
    if _reject_flash is not None and (pygame.time.get_ticks() - _reject_flash) < 2000:
        _reject_key  = app_state.get("_dvd_map_reject_key")
        _reject_name = _reject_key if isinstance(_reject_key, str) else _remote_key_label(_reject_key) if _reject_key is not None else "KEY"
        _warn_txt = f"  {_reject_name} is already used — {'pick another button' if tab else 'remap it first'}  "
        _warn_surf = f_small.render(_warn_txt, True, COLOR_MENU_WARNING_RED)
        _warn_x = win_x + win_w // 2 - _warn_surf.get_width() // 2
        surface.blit(_warn_surf, (_warn_x, win_y + 118))

    list_x = win_x + 30
    list_w = win_w - 60
    row_h  = 44
    row_y  = win_y + 152

    def _mouse(rect, at):
        if not capturing:
            mouse_target(surface, rect, {"dvd_map_cursor": at}, modal=True)

    tab_gap, tab_h = 12, 40
    tab_w = (list_w - tab_gap) // 2
    for at, name in enumerate(DVD_MAP_TAB_NAMES):
        tab_rect = (list_x + at * (tab_w + tab_gap), win_y + 70, tab_w, tab_h)
        cell_at  = menu_nav.dvd_map_index(menu_nav.DVD_MAP_TABS[at])
        focused  = not capturing and cursor == cell_at
        menu_skin.rect(surface, ROW_BG if at == tab else KEY_BG, tab_rect, border_radius=5)
        if focused:
            _aa_rounded_rect(surface, NEON_GREEN, tab_rect, SELECTION_BORDER_WIDTH, border_radius=5)
        tab_lbl = f_btn.render(name, True, NEON_GREEN if focused else COLOR_ARCADE_GOLD if at == tab else DIM)
        surface.blit(tab_lbl, (tab_rect[0] + tab_w // 2 - tab_lbl.get_width() // 2, tab_rect[1] + tab_h // 2 - tab_lbl.get_height() // 2))
        _mouse(tab_rect, cell_at)

    # WARNING: owner 2026-12-25 ("make all 3 buttons longer side to side for the black buttons in the blue button to the right so the longest text fits"): every key box is one width, the widest key name on the page (or PRESS…) plus DVD_MAP_KEY_BOX_PAD_PX each side, never under 110.
    _key_names = ["PRESS…"] + [dvd_map_binding_name(db, _a, tab) for _a, _l in DVD_MAP_ACTIONS]
    kb_w_all = max(110, max(f_key.size(str(_n))[0] for _n in _key_names) + 2 * DVD_MAP_KEY_BOX_PAD_PX)
    for idx, (action, label) in enumerate(DVD_MAP_ACTIONS):
        ry = row_y + idx * (row_h + 8)
        is_cap_row = capturing and idx == capture_idx
        menu_skin.rect(surface, ROW_BG, (list_x, ry, list_w, row_h), border_radius=6)
        if is_cap_row:
            _aa_rounded_rect(surface, NEON_GREEN, (list_x, ry, list_w, row_h), SELECTION_BORDER_WIDTH, border_radius=6)
        lbl = f_body.render(label, True, NEON_GREEN if is_cap_row else TEXT_WHITE)
        surface.blit(lbl, (list_x + 14, ry + row_h // 2 - lbl.get_height() // 2))

        key_txt = "PRESS…" if is_cap_row else dvd_map_binding_name(db, action, tab)
        kb_w, kb_h = kb_w_all, 30
        kb_x = list_x + list_w - kb_w - 12
        kb_y = ry + row_h // 2 - kb_h // 2
        menu_skin.rect(surface, KEY_BG, (kb_x, kb_y, kb_w, kb_h), border_radius=4)
        _aa_rounded_rect(surface, NEON_GREEN if is_cap_row else DIM, (kb_x, kb_y, kb_w, kb_h), SELECTION_BORDER_WIDTH, border_radius=4)
        ks = f_key.render(key_txt, True, NEON_GREEN if is_cap_row else TEXT_WHITE)
        surface.blit(ks, (kb_x + kb_w // 2 - ks.get_width() // 2, kb_y + kb_h // 2 - ks.get_height() // 2))

    btn_h = 40
    btn_pad_x = 28
    btn_y = win_y + win_h - MENU_CLOSE_BUTTON_PLACE[1]
    map_focused = (not capturing) and cursor == 0
    mb_lbl = f_btn.render("Map Buttons", True, NEON_GREEN if map_focused else TEXT_WHITE)
    mb_w = mb_lbl.get_width() + (btn_pad_x * 2)
    mb_x = win_x + 30
    menu_skin.rect(surface, ROW_BG, (mb_x, btn_y, mb_w, btn_h), border_radius=5)
    if map_focused:
        _aa_rounded_rect(surface, NEON_GREEN, (mb_x, btn_y, mb_w, btn_h), SELECTION_BORDER_WIDTH, border_radius=5)
    surface.blit(mb_lbl, (mb_x + mb_w // 2 - mb_lbl.get_width() // 2, btn_y + btn_h // 2 - mb_lbl.get_height() // 2))
    _mouse((mb_x, btn_y, mb_w, btn_h), 0)

    reset_at = menu_nav.dvd_map_index(menu_nav.DVD_MAP_RESET)
    reset_rect = _draw_reset_button(surface, (mb_x + mb_w + _menu_close_rect(win_x, win_w, win_y, win_h).x) // 2, btn_y, not capturing and cursor == reset_at, f_btn, NEON_GREEN)
    _mouse(reset_rect, reset_at)

    close_focused = (not capturing) and cursor == 1
    _draw_menu_close(surface, win_x, win_w, win_y, win_h, close_focused, f_btn, NEON_GREEN)
    _mouse(_menu_close_rect(win_x, win_w, win_y, win_h), 1)


# ============================================================================
# SECTION: Font cache & logo fitting helpers
# ============================================================================


_font_cache = cache_manager.small_memo("fonts (menus)", 64)
def _crop_logo_to_artwork(logo_surface):
    if logo_surface is None:
        return None
    try:
        bounds = logo_surface.get_bounding_rect(min_alpha=10)
        if bounds.width > 0 and bounds.height > 0:
            if (bounds.width != logo_surface.get_width()
                    or bounds.height != logo_surface.get_height()):
                return logo_surface.subsurface(bounds).copy()
    except Exception as _swallowed_error:
        _log_swallowed("_crop_logo_to_artwork: bounds = logo_surface.get_bounding_rect(min_alpha=10)", _swallowed_error)
    return logo_surface

def _fit_logo_to_box(logo_surface, box_w, box_h):
    logo_surface = _crop_logo_to_artwork(logo_surface)
    if logo_surface is None:
        return None
    try:
        raw_w = logo_surface.get_width()
        raw_h = logo_surface.get_height()
        if raw_w <= 0 or raw_h <= 0:
            return None
        target_w = max(1, int(box_w * 0.84))
        target_h = max(1, int(box_h * 0.76))
        ratio = min(target_w / raw_w, target_h / raw_h)
        scaled_w = max(1, int(round(raw_w * ratio)))
        scaled_h = max(1, int(round(raw_h * ratio)))
        return pygame.transform.smoothscale(logo_surface, (scaled_w, scaled_h))
    except Exception as _swallowed_error:
        _log_swallowed("_fit_logo_to_box: raw_w = logo_surface.get_width()", _swallowed_error)
        return None


# ============================================================================
# SECTION: TV guide: layout, canvases & time math
# ============================================================================


_guide_timeline_cache = {}


_guide_exists_state = {"token": None, "cache": {}}

def _guide_visualizer_admitted(ch_info, app_state, db):
    """Returns the songs the station's Visualizer lineup admits for this channel right now."""
    _inputs = app_state.get("visualizer_admission_inputs") if app_state is not None else None
    _unseekable, _unseekable_exts = _inputs() if callable(_inputs) else ({}, set())
    return media.admit_visualizer_assets(
        ch_info.get("schedules", {}).get("Music Tracks", []), _unseekable, _unseekable_exts)


def _guide_path_exists(path, app_state):
    token = app_state.get("guide_refresh_token", 0) if app_state is not None else 0
    if token != _guide_exists_state["token"]:
        _guide_exists_state["cache"].clear()
        _guide_exists_state["token"] = token
    cache = _guide_exists_state["cache"]
    v = cache.get(path)
    if v is None:
        # WARNING: owner 2026-11-13: a plain os.path.exists on a share that has lost its sign-in blocked the guide build and the screen thread for a minute; the bounded check gives up after a moment and reads present (fail open), as the playback path does.
        v = media._cached_path_exists(path)
        cache[path] = v
    return v

GUIDE_DESIGN_W, GUIDE_DESIGN_H = 1920, 1080
_guide_canvas = None

# WARNING: the fallback number must match GUIDE_HUB_FILL_CACHE_SECONDS in performance_governor.py; it is used only when that module fails to import.
_GUIDE_HUB_FILL_TTL_SECONDS = performance_governor.GUIDE_HUB_FILL_CACHE_SECONDS if performance_governor is not None else 2.0

_guide_hub_fill_cache = {}


def _guide_entry_parts(entry):
    """The files one guide entry airs, in order, as (normalised path, duration) pairs: a pair gives both episodes, a leftovers bundle all of its files, anything else its one file; empty when the entry has no path."""
    import os
    if not isinstance(entry, dict):
        return []
    if entry.get("is_pair"):
        raw = [(entry.get("pair_ep1_path", entry.get("path", "")), entry.get("pair_ep1_duration", 0)),
               (entry.get("pair_ep2_path", ""), entry.get("pair_ep2_duration", 0))]
    elif entry.get("is_bundle"):
        _paths = entry.get("bundle_item_paths") or media.lineup_paths([entry])
        _durs = list(entry.get("bundle_item_durations") or [])
        _durs += [0] * (len(_paths) - len(_durs))
        raw = list(zip(_paths, _durs))
    else:
        raw = [(entry.get("path", ""), entry.get("duration", 0))]
    return [(os.path.normcase(os.path.normpath(str(p))), d) for p, d in raw if p]


def _guide_entry_airs_file(entry, file_path):
    """True when the guide entry airs the given file, as any of its episodes."""
    import os
    _want = os.path.normcase(os.path.normpath(str(file_path)))
    return any(p == _want for p, _d in _guide_entry_parts(entry))


def _guide_aired_rows_in_view(aired_rows, view_start, view_end):
    """Hub rows that touch the guide viewport, past, airing and upcoming alike."""
    return [_r for _r in aired_rows if _r[2] > view_start and _r[1] < view_end + 3600]


def _guide_splice_aired(timeline_entries, aired_rows):
    """The timeline with the aired rows laid over it; an entry they only partly cover keeps its uncovered part."""
    # WARNING: the rows must cover their whole span; cutting them at the clock leaves a hole where the guide's own break differs from the scheduler's, and that splits pairs and draws OFF-AIR.
    if not aired_rows:
        return timeline_entries
    _rows = sorted(aired_rows, key=lambda _p: _p[1])
    _runs = []
    for _p in _rows:
        if _runs and _p[1] <= _runs[-1][1] + 0.5:
            _runs[-1][1] = max(_runs[-1][1], _p[2])
        else:
            _runs.append([_p[1], _p[2]])
    _kept = []
    for _entry, _t_start, _t_end, _t_block in timeline_entries:
        _pieces = [(_t_start, _t_end)]
        for _rs, _re in _runs:
            _next = []
            for _ps, _pe in _pieces:
                if not (_ps < _re - 0.5 and _rs < _pe - 0.5):
                    _next.append((_ps, _pe))
                    continue
                if _ps < _rs - 0.5:
                    _next.append((_ps, min(_pe, _rs)))
                if _pe > _re + 0.5:
                    _next.append((max(_ps, _re), _pe))
            _pieces = _next
        for _ps, _pe in _pieces:
            if _pe - _ps > 0.5:
                _kept.append((_entry, _ps, _pe, _t_block))
    return sorted(_kept + _rows, key=lambda _t: _t[1])


def _guide_merge_cells(timeline_entries):
    """The timeline with each commercial joined to the show before it (or, when no show comes before it, to the show after it) and each pair's parts joined into one cell."""
    # WARNING: owner logs 2026-11-25, send_logs68: a commercial is never a guide spot of its own; one that is a few seconds away from the show before it (a break that was added to, or a show that aired a little longer or shorter than planned) still joins it, and so does a short off-air piece between them.
    # WARNING: the fallback number below must match GUIDE_COMMERCIAL_JOIN_GAP_SECONDS in performance_governor.py; it is used only when that module fails to import.
    _join_gap = performance_governor.GUIDE_COMMERCIAL_JOIN_GAP_SECONDS if performance_governor is not None else 300.0

    def _is_break(_entry):
        return isinstance(_entry, dict) and bool(_entry.get("is_commercial") or _entry.get("in_break"))

    def _same_combined(_a, _b):
        # WARNING: owner 2026-12-22 (send_logs69/70, "it should not interfere with the two episodes back to back"): when a new plan comes while a pair airs, the hub keeps the pair as two rows (what aired up to that moment, and the rest from it), both holding the pair's files with no seek offset; the guide drew them as two cells, one episode's length and then the rest, as if a short had aired between the episodes. One airing of a pair or bundle is one cell.
        if _a.get("is_pair") and _b.get("is_pair"):
            return (_a.get("pair_ep1_path"), _a.get("pair_ep2_path")) == (_b.get("pair_ep1_path"), _b.get("pair_ep2_path"))
        if _a.get("is_bundle") and _b.get("is_bundle"):
            return list(_a.get("bundle_item_paths") or ()) == list(_b.get("bundle_item_paths") or ())
        return False

    _merged_entries = []
    _held = []
    for _entry, _e_start, _e_end, _e_block in timeline_entries:
        if _entry is None:
            _merged_entries.append((_entry, _e_start, _e_end, _e_block))
            continue
        # WARNING: owner 2026-11-23: a lone short aired inside a break is part of the break and never a cell of its own.
        _is_com = _is_break(_entry)
        if _is_com:
            _show_i = len(_merged_entries) - 1
            while _show_i >= 0 and _merged_entries[_show_i][0] is None and _merged_entries[_show_i][2] - _merged_entries[_show_i][1] < _join_gap:
                _show_i -= 1
            if _show_i >= 0 and _merged_entries[_show_i][0] is not None and not _held:
                _p_entry, _p_start, _p_end, _p_block = _merged_entries[_show_i]
                _gap_start = _merged_entries[_show_i + 1][1] if _show_i + 1 < len(_merged_entries) else _p_end
                if _e_start - _p_end < _join_gap and _e_start - _gap_start < _join_gap:
                    del _merged_entries[_show_i + 1:]
                    _merged_entries[-1] = (_p_entry, _p_start, max(_p_end, _e_end), _p_block)
                    continue
            _held.append((_entry, _e_start, _e_end, _e_block))
            continue
        if _held:
            _first_start = _held[0][1]
            if _e_start - _held[-1][2] < _join_gap:
                while _merged_entries and _merged_entries[-1][0] is None and _merged_entries[-1][1] >= _first_start - 0.5:
                    _merged_entries.pop()
                _e_start = min(_e_start, _first_start)
            else:
                _merged_entries.extend(_held)
            _held = []
        if _merged_entries:
            _p_entry, _p_start, _p_end, _p_block = _merged_entries[-1]
            _same_show = (_p_entry is not None and not _is_break(_p_entry)
                          and isinstance(_entry, dict) and isinstance(_p_entry, dict)
                          and _entry.get("path") == _p_entry.get("path")
                          and (_entry.get("seek_offset", 0) > 0 or _same_combined(_entry, _p_entry)))
            if _same_show and abs(_e_start - _p_end) < 1:
                _merged_entries[-1] = (_p_entry, _p_start, _e_end, _p_block)
                continue
        _merged_entries.append((_entry, _e_start, _e_end, _e_block))
    _merged_entries.extend(_held)
    return _merged_entries


def _guide_drop_overlaps(timeline_entries):
    """The timeline with no two cells over the same time: where a cell starts inside the one before it, the hub's row (what the server planned and aired) keeps its whole span and the guide's own cell gives way; between two of the same kind the earlier one ends where the later one starts."""
    # WARNING: owner 2026-12-01 ("there was a double highlight bug"; send_logs9: ch09 drew a hub row of The Walking Dead 04x02 and the guide's own World Beyond S02E03 over the same time): a cell that gives way to the whole of another is dropped.
    out = []
    for entry, start, end, block in sorted(timeline_entries, key=lambda item: item[1]):
        if entry is not None and out and out[-1][0] is not None and start < out[-1][2] - 0.5:
            p_entry, p_start, p_end, p_block = out[-1]
            if p_block == "" and block != "":
                start = p_end
                if end - start <= 0.5:
                    continue
            else:
                out[-1] = (p_entry, p_start, start, p_block)
                if start - p_start <= 0.5:
                    out.pop()
        out.append((entry, start, end, block))
    return out


_guide_hub_past_cache = {}


def _same_channel_number(a, b):
    """True when two channel labels name the same channel number (4 and 04 are the same)."""
    try:
        return int(str(a)) == int(str(b))
    except (TypeError, ValueError):
        return str(a) == str(b)


def visualizer_gain_file(state, channel_key):
    """The song whose loudness gain the music menu may change: the one playing on this channel, only while this channel is the one on screen, else an empty string."""
    if not _same_channel_number(state.get("current_channel", ""), channel_key):
        return ""
    return state.get("_vis_target_filepath", "") or ""


def _guide_hub_past_signature(ch_str, now_dt, hub=None):
    """A small value that changes when the hub's aired, airing or Static rows of the channel change, for the guide's timeline cache key; None when the hub cannot be read."""
    try:
        _bucket = int(now_dt.timestamp() // _GUIDE_HUB_FILL_TTL_SECONDS)
        _key = (ch_str, _bucket, id(hub))
        if _key in _guide_hub_past_cache:
            return _guide_hub_past_cache[_key]
        if hub is None:
            import media_library as _ml
            hub = _ml.shared_schedule_hub()
        _sig = hub.past_signature(ch_str)
        if len(_guide_hub_past_cache) > 64:
            _guide_hub_past_cache.clear()
        _guide_hub_past_cache[_key] = _sig
        return _sig
    except Exception as error:
        log.warning("[GUIDE HUB PAST] ch%s: could not read the hub's past rows signature; the generated guide fallback remains active: %s", ch_str, error)
        return None


def _guide_hub_aired_cells(ch_str, now_dt, view_start, view_end, hub=None):
    """The hub's airing, aired and Static rows that touch the viewport, as (entry, start, end, block) rows built from each row's saved guide facts, commercials included and in start order; rows without guide facts are left to the generated fallback timeline, and overlaps are dropped."""
    # WARNING: only the guide's drawing is read from the hub; a failure must return no rows so the generated timeline remains the safe fallback.
    try:
        now_secs = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second + now_dt.microsecond / 1_000_000.0
        now_epoch = now_dt.timestamp()
        midnight = now_epoch - now_secs
        if hub is None:
            import media_library as _ml
            hub = _ml.shared_schedule_hub()
        found = hub.rows_between(ch_str, midnight + view_start, midnight + view_end + 3600, now_epoch, full=True)
        out, last_end = [], None
        for row in found:
            facts = row.get("guide_entry")
            if not facts or not row.get("path"):
                continue
            start = float(row["planned_start"]) - midnight
            length = float(row["used_length"] or 0)
            if length <= 0:
                continue
            if last_end is not None and start < last_end - 0.5:
                continue
            entry = dict(facts)
            entry.setdefault("path", row["path"])
            entry["duration"] = length
            entry.setdefault("is_commercial", row.get("kind") == "commercial")
            out.append((entry, start, start + length, ""))
            last_end = start + length
        return out
    except Exception as error:
        log.warning("[GUIDE HUB PAST] ch%s: could not read the guide's past from the hub, the ledger and the rebuilt timeline draw it: %s", ch_str, error)
        return []


_guide_hub_future_sig_cache = {}


def _guide_hub_future_signature(ch_str, now_dt, hub=None):
    """A small value that changes when the hub's projected future rows of the channel are replaced, for the guide's timeline cache key; None when the hub cannot be read."""
    try:
        _bucket = int(now_dt.timestamp() // _GUIDE_HUB_FILL_TTL_SECONDS)
        _key = (ch_str, _bucket, id(hub))
        if _key in _guide_hub_future_sig_cache:
            return _guide_hub_future_sig_cache[_key]
        if hub is None:
            import media_library as _ml
            hub = _ml.shared_schedule_hub()
        _sig = hub.future_signature(ch_str)
        if len(_guide_hub_future_sig_cache) > 64:
            _guide_hub_future_sig_cache.clear()
        _guide_hub_future_sig_cache[_key] = _sig
        return _sig
    except Exception as error:
        log.warning("[GUIDE HUB FUTURE] ch%s: could not read the hub's future rows signature, the guide's saved future is not refreshed from the hub: %s", ch_str, error)
        return None


_guide_hub_future_unread = [False]


def _guide_table_entries(ch_str, now_dt, view_start, view_end):
    """The channel's cells from the guide's prepared table that touch the viewport (with the hour after it), as (entry, start, end, block) rows in seconds from today's midnight, the way the row is drawn; None when the channel's table is not built yet."""
    now_secs = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second + now_dt.microsecond / 1_000_000.0
    midnight = now_dt.timestamp() - now_secs
    cells = guide_table.cells_between(ch_str, midnight + view_start, midnight + view_end + 3600)
    if cells is None:
        return None
    return [(entry, start - midnight, end - midnight, "") for start, end, entry in cells]


def _ml_busy():
    """The media library's marker for a read the screen thread could not make because the database was busy."""
    import media_library as _ml
    return _ml.LIBRARY_BUSY


def _guide_hub_future_cells(ch_str, now_dt, view_start, view_end, hub=None):
    """The hub's projected future rows that touch the viewport, as (entry, start, end, block) rows built from each row's saved guide facts, commercials included and in start order; a row without readable facts is left out so the guide's own future covers it, and an overlapping row is dropped. None when the rows could not be read this time (the database was busy on the screen thread); the build that drew without them is then not kept."""
    # WARNING: only the guide's drawing is read from the hub; a failure must return no rows so the guide draws its own future as before.
    try:
        now_secs = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second + now_dt.microsecond / 1_000_000.0
        midnight = now_dt.timestamp() - now_secs
        if hub is None:
            import media_library as _ml
            hub = _ml.shared_schedule_hub()
        found = hub.future_rows_between(ch_str, midnight + view_start, midnight + view_end + 3600)
        if found is _ml_busy():
            _guide_hub_future_unread[0] = True
            return None
        out, last_end = [], None
        for row in found:
            facts = row.get("guide_entry")
            if not facts or not row.get("path"):
                continue
            start = float(row["planned_start"]) - midnight
            length = float(row["used_length"] or 0)
            if length <= 0:
                continue
            if last_end is not None and start < last_end - 0.5:
                continue
            entry = dict(facts)
            entry.setdefault("path", row["path"])
            entry["duration"] = length
            entry.setdefault("is_commercial", row.get("kind") == "commercial")
            out.append((entry, start, start + length, ""))
            last_end = start + length
        return out
    except Exception as error:
        log.warning("[GUIDE HUB FUTURE] ch%s: could not read the guide's future from the hub, the guide draws its own future: %s", ch_str, error)
        return []


def _guide_fill_from_hub(timeline_entries, ch_str, now_dt, view_start, view_end, app_state=None, hub=None):
    """Adds the hub's airing, aired and Static show rows that no guide entry covers, so the show on air at boot, the shows before it and a slot that went to Static are drawn as the show the clock scheduled and not as OFF-AIR; returns the entries sorted by start."""
    # WARNING: only the guide's drawing is filled; nothing here may change what airs, and a failure must leave the entries as they were.
    try:
        now_secs = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second + now_dt.microsecond / 1_000_000.0
        now_epoch = now_dt.timestamp()
        midnight = now_epoch - now_secs
        cache_key = (ch_str, int(now_epoch // _GUIDE_HUB_FILL_TTL_SECONDS), int(view_start), int(view_end), id(hub))
        rows = _guide_hub_fill_cache.get(cache_key)
        if rows is None:
            if hub is None:
                import media_library as _ml
                hub = _ml.shared_schedule_hub()
            rows = hub.rows_between(ch_str, midnight + view_start, midnight + view_end, now_epoch)
            if len(_guide_hub_fill_cache) > 64:
                _guide_hub_fill_cache.clear()
            _guide_hub_fill_cache[cache_key] = rows
        added = []
        for row in rows:
            start = float(row["planned_start"]) - midnight
            end = start + float(row["used_length"] or 0)
            if end - start <= 0 or not row["path"]:
                continue
            if any(entry is not None and es < end - 0.5 and start < ee - 0.5 for entry, es, ee, _eb in list(timeline_entries) + added):
                continue
            if not _guide_path_exists(row["path"], app_state):
                continue
            added.append(({"path": row["path"], "duration": end - start, "is_commercial": False, "_guide_live_override": True,
                           "_guide_hub_fill": True}, start, end, ""))
        if not added:
            return timeline_entries
        return sorted(list(timeline_entries) + added, key=lambda item: item[1])
    except Exception as error:
        log.warning("[GUIDE HUB FILL] ch%s: could not fill the guide row from the hub, the row is drawn as it was: %s", ch_str, error)
        return timeline_entries


def _get_guide_canvas(size=(GUIDE_DESIGN_W, GUIDE_DESIGN_H)):
    global _guide_canvas
    if _guide_canvas is None or _guide_canvas.get_size() != tuple(size):
        _guide_canvas = pygame.Surface(tuple(size))
    return _guide_canvas

GUIDE_DESIGN_W_4_3, GUIDE_DESIGN_H_4_3 = 1920, 1440

_guide_canvas_43 = None

def _get_guide_canvas_43(size=(GUIDE_DESIGN_W_4_3, GUIDE_DESIGN_H_4_3)):
    global _guide_canvas_43
    if _guide_canvas_43 is None or _guide_canvas_43.get_size() != tuple(size):
        _guide_canvas_43 = pygame.Surface(tuple(size))
    return _guide_canvas_43

def _guide_aspect_is_4_3(db):
    """Whether the TV guide should render in its 4:3 layout right now."""
    if db is None:
        return False
    # WARNING: owner 2026-11-13: the Theme tab's TV Guide button overrides the boot-time choice; a CRT run at its recommended (smaller) resolution is detected as 16:9 and needs the Big Text layout.
    _chosen = guide_text_choice(db)
    if _chosen == "big":
        return True
    if _chosen == "regular":
        return False
    return getattr(db, "_detected_aspect_ratio", None) == "4:3"


def guide_text_choice(db):
    """'big' or 'regular' when the viewer picked a TV Guide layout in the Theme tab, else '' (the boot-time choice stands)."""
    try:
        value = str((db.config or {}).get("tv_guide_text", "") or "").lower()
    except Exception as _swallowed_error:
        _log_swallowed("guide_text_choice: read the saved pick", _swallowed_error)
        return ""
    return value if value in ("big", "regular") else ""


def guide_text_effective(db):
    """The label the TV Guide button shows: Big Text when the 4:3 layout is in use, else Regular."""
    return "big" if _guide_aspect_is_4_3(db) else "regular"


def guide_canvas_layout(db, real_size=None):
    """(canvas_w, canvas_h, num_cols) for the guide on a screen of real_size (default the window): the layout's own height, as wide as the screen's shape, and as many half-hour columns as fit at the layout's column width."""
    # WARNING: owner 2026-12-16: the Big Text (4:3) layout on a 16:9 screen was stretched sideways and the Regular (16:9) one on a 4:3 screen squeezed; the canvas now takes the screen's shape, so letters keep theirs and the guide shows more (or fewer) half hours side to side.
    is_4_3 = _guide_aspect_is_4_3(db)
    base_w, base_h = (GUIDE_DESIGN_W_4_3, GUIDE_DESIGN_H_4_3) if is_4_3 else (GUIDE_DESIGN_W, GUIDE_DESIGN_H)
    base_cols = GUIDE_NUM_COLS_4_3 if is_4_3 else GUIDE_NUM_COLS_16_9
    if real_size is None:
        try:
            _display = pygame.display.get_surface() if pygame.display.get_init() else None
            real_size = _display.get_size() if _display is not None else None
        except Exception as _swallowed_error:
            _log_swallowed("guide_canvas_layout: read the window size", _swallowed_error)
            real_size = None
    if not real_size or real_size[0] <= 0 or real_size[1] <= 0:
        return base_w, base_h, base_cols
    canvas_w = max(1, int(round(base_h * real_size[0] / float(real_size[1]))))
    cells = int(canvas_w / (base_w / float(base_cols + 1)) + 0.5)
    return canvas_w, base_h, max(GUIDE_MIN_TIME_COLS, cells - 1)


def get_guide_visible_rows(db):
    return GUIDE_VISIBLE_ROWS_4_3 if _guide_aspect_is_4_3(db) else GUIDE_VISIBLE_ROWS_16_9

def get_guide_num_cols(db):
    return guide_canvas_layout(db)[2]

# WARNING: the fallback numbers below must match GUIDE_TOTAL_HALF_HOURS, GUIDE_PAST_HALF_HOURS in performance_governor.py; they are used only when that module fails to import.
GUIDE_TOTAL_HALF_HOURS = performance_governor.GUIDE_TOTAL_HALF_HOURS if performance_governor is not None else 336
GUIDE_PAST_HALF_HOURS = performance_governor.GUIDE_PAST_HALF_HOURS if performance_governor is not None else 0

def clamp_guide_time_idx(raw_idx, num_cols):
    """Keeps the guide's first column between today's midnight and the last visible half hour; the 7 visible days are today and the 6 days after it."""
    return max(-GUIDE_PAST_HALF_HOURS, min(raw_idx, GUIDE_TOTAL_HALF_HOURS - GUIDE_PAST_HALF_HOURS - num_cols))


# WARNING: the fallback number below must match NAME_CELL_SIDE_PAD in performance_governor.py; it is used only when that module fails to import.
_NAME_CELL_SIDE_PAD = performance_governor.NAME_CELL_SIDE_PAD if performance_governor is not None else 10


# WARNING: the fallback numbers below must match GUIDE_43_CLOCK_CELL_PAD_PX, GUIDE_43_HDR_CELL_PAD_PX, GUIDE_43_HDR_TO_CLOCK_RATIO in performance_governor.py; they are used only when that module fails to import.
GUIDE_43_CLOCK_CELL_PAD_PX = performance_governor.GUIDE_43_CLOCK_CELL_PAD_PX if performance_governor is not None else 10
GUIDE_43_HDR_CELL_PAD_PX = performance_governor.GUIDE_43_HDR_CELL_PAD_PX if performance_governor is not None else 12
GUIDE_43_HDR_TO_CLOCK_RATIO = performance_governor.GUIDE_43_HDR_TO_CLOCK_RATIO if performance_governor is not None else 1.0
# WARNING: the fallback number below must match GUIDE_43_ROW_FONT_TO_MIN_RATIO in performance_governor.py; it is used only when that module fails to import.
GUIDE_43_ROW_FONT_TO_MIN_RATIO = performance_governor.GUIDE_43_ROW_FONT_TO_MIN_RATIO if performance_governor is not None else 1.8


def _guide_43_header_font_px(col_width, min_font_pt):
    """(clock_px, header_px) for the Big Text guide's top row: the largest sizes whose clock (date without the year, then the time without seconds) and time header fit their cells, never under min_font_pt (the size that shows at the 17 px minimum on this screen)."""
    # WARNING: owner 2026-12-25: the top row came out near 11 px on a 720-line screen; it now has the same on-screen minimum as the rows.
    for _clock_pt in range(72, int(min_font_pt) - 1, -1):
        _hdr_pt = max(_clock_pt, round(_clock_pt * GUIDE_43_HDR_TO_CLOCK_RATIO))
        _fc = _get_font("Courier New", _clock_pt, bold=True)
        _fh = _get_font("Courier New", _hdr_pt, bold=True)
        _clock_total_w = _fc.size("00/00 00:00 AM")[0]
        if (_clock_total_w <= col_width - GUIDE_43_CLOCK_CELL_PAD_PX
                and _fh.size("WED 12:00 PM")[0] <= col_width - GUIDE_43_HDR_CELL_PAD_PX):
            return _clock_pt, _hdr_pt
    _floor = int(min_font_pt)
    return _floor, max(_floor, round(_floor * GUIDE_43_HDR_TO_CLOCK_RATIO))


def compute_channel_name_char_limit(real_h=None, db=None):
    """Return how many characters of a channel name fit in the guide's name cell."""
    import math as _math

    w, h = GUIDE_DESIGN_W_4_3, GUIDE_DESIGN_H_4_3
    num_cols = GUIDE_NUM_COLS_4_3
    num_rows = GUIDE_VISIBLE_ROWS_4_3
    col_width = w // (num_cols + 1)
    if db is not None and _guide_aspect_is_4_3(db):
        _canvas_w, _, _canvas_cols = guide_canvas_layout(db)
        col_width = _canvas_w // (_canvas_cols + 1)

    _MIN_GUIDE_FONT_PX = GUIDE_MIN_FONT_PX
    _guide_scale_y = (real_h / h) if real_h else 1.0
    if 0 < _guide_scale_y < 1.0:
        _min_font_pt = max(_MIN_GUIDE_FONT_PX,
                            int(_math.ceil(_MIN_GUIDE_FONT_PX / _guide_scale_y)))
    else:
        _min_font_pt = _MIN_GUIDE_FONT_PX

    _CLOCK_FONT_PX_4_3, _HDR_FONT_PX_4_3 = _guide_43_header_font_px(col_width, _min_font_pt)
    font_hdr = _get_font("Courier New", _HDR_FONT_PX_4_3, bold=True)
    font_clock = _get_font("Courier New", _CLOCK_FONT_PX_4_3, bold=True)

    _hdr_text_h = max(font_hdr.get_height(), font_clock.get_height())
    header_height = max(32, _hdr_text_h + 14)

    _pw_ratio = 900.0 / 1920.0
    _base_pw = int(w * _pw_ratio)
    _base_ph = int(_base_pw * (9.0 / 16.0))
    _header_growth = header_height - 32
    ph = _base_ph - _header_growth
    py = 15
    grid_top_y = py + ph + 10
    start_y = grid_top_y + header_height
    row_height = (h - start_y) // num_rows

    dynamic_font_size = max(13, int(row_height * 0.32))
    dynamic_font_size = max(dynamic_font_size, _min_font_pt)
    font_row_sm = _get_font("Courier New", dynamic_font_size, bold=True)

    max_txt_w = col_width - (2 * _NAME_CELL_SIDE_PAD)

    _probe_len = 20
    _char_w = font_row_sm.size("M" * _probe_len)[0] / _probe_len
    if _char_w <= 0:
        return 18

    return max(4, int(max_txt_w // _char_w))

def guide_time_shift(app_state):
    """The guide's time shift in half hours from the live clock: the one the viewer sees, or, only while a row probe is running, the window the probe is looking at (so a press that searches several windows never changes what the background guide builder draws)."""
    # WARNING: owner 2026-11-16: the search for the next spot moved the real window to each candidate in turn, and the background builder drew each one, so the guide dragged twice and the highlight left the screen in between; a probe reads its own shift and the real one changes once, when the spot is found.
    if app_state.get("_guide_stops_only_probe") and app_state.get("_guide_probe_shift") is not None:
        return app_state["_guide_probe_shift"]
    return app_state.get("selected_guide_time_idx", 0)


def get_current_guide_time_idx(app_state, db):
    """Return the half-hour column index of the guide's current time window."""
    num_cols = get_guide_num_cols(db)
    now_dt = broadcast_clock.now().replace(tzinfo=None)
    system_live_c_idx = (now_dt.hour * 2) + (1 if now_dt.minute >= 30 else 0)
    user_shift = guide_time_shift(app_state)
    return clamp_guide_time_idx(system_live_c_idx + user_shift, num_cols)


# ============================================================================
# SECTION: Settings menu: feature flags & row metadata
# ============================================================================


UPDATER_AND_SERVER_FEATURES_ENABLED = True

# WARNING: the fallback number below must match SERVER_TOGGLE_ENABLED in performance_governor.py; it is used only when that module fails to import.
SERVER_TOGGLE_ENABLED = performance_governor.SERVER_TOGGLE_ENABLED if performance_governor is not None else True

GPU_RENDER_MODE_ENABLED = True

SYSTEM_ROW_META = {
    "game_ch":            {"kind": "toggle", "label": "Games (Channel 03):"},
    "guide":              {"kind": "toggle", "label": "TV Guide (Channel 04):"},
    "controls_on_start":  {"kind": "toggle", "label": "Controls Menu (Nav Info):"},
    "boot_on_start":      {"kind": "toggle", "label": "Custom Shell Launcher:"},
    "mouse_enabled":      {"kind": "toggle", "label": "Enable Mouse:"},
    "kiosk_mode":         {"kind": "toggle", "label": "Kiosk (Lock Edits):"},
    "server_option":      {"kind": "toggle", "label": "Server Mode:"},
    "loudness_scan":      {"kind": "toggle", "label": "Loudness Scan:"},
    "pixel_orbiter":      {"kind": "toggle", "label": "Pixel Orbiter:"},
    "bezel_toggle":       {"kind": "toggle", "label": "CRT TV Bezels:"},
    "captions_toggle":    {"kind": "toggle", "label": "Closed Captions:"},
    "mono_stereo_toggle": {"kind": "toggle", "label": "Mono Audio:"},
    "warp_screen":        {"kind": "toggle", "label": "Warp Screen:"},
    "boot_anim":          {"kind": "toggle", "label": "Boot Anim:"},
    "static_noise":       {"kind": "toggle", "label": "Static Noise:"},
    "reception_lines":    {"kind": "toggle", "label": "Reception Lines:"},
    "scan_lines":         {"kind": "toggle", "label": "Scan Lines:"},
    "bezel_style_select": {"kind": "button", "label": "Bezel Style: Option 1", "blue": True},
    "update_check":       {"kind": "button", "label": "Look for Updates", "blue": True},
    "send_logs":          {"kind": "button", "label": "Send Logs", "blue": True},
    "remote_remap":       {"kind": "button", "label": "Remote Remapping", "blue": True},
    "gpu_render_mode":    {"kind": "button", "label": "GPU/CPU: Disabled (CPU Only)", "blue": True},
    "performance_mode":   {"kind": "button", "label": "Performance Mode: Standard", "blue": True},
    "caption_quality":    {"kind": "button", "label": "Captions Quality: Standard", "blue": True},
    "tv_guide_options":   {"kind": "button", "label": "TV Guide Options", "blue": True},
    "background_scans":   {"kind": "button", "label": "Background Scans", "blue": True},
    "advanced_settings":  {"kind": "button", "label": "Advanced Settings", "blue": True},
    "reset_settings":     {"kind": "button", "label": "Reset All Settings"},
    "exit_program":       {"kind": "button", "label": "Exit Program"},
    "poweroff":           {"kind": "button", "label": "Turn Off Computer"},
}


# WARNING: owner 2026-12-22: the TV Guide Options switches (menu_nav.TV_GUIDE_OPTIONS_COLUMNS), each the name of its setting; all start off, so the guide's titles stay as they are until one is turned on.
TV_GUIDE_OPTION_LABELS = {
    "guide_show_season": "Season Number",
    "guide_show_episode": "Episode Number",
    "guide_show_episode_name": "Episode Name",
    "guide_show_year": "Year",
    "guide_show_genre": "Genre",
    "guide_show_rating": "Rating",
    "guide_show_artist": "Artist",
    "guide_show_album": "Album",
}
TV_GUIDE_OPTION_HEADINGS = ("TV SHOWS", "MOVIES", "VISUALIZER")



# WARNING: owner 2026-11-28: the Background Scans sub menu lists only the scans that can be turned off; duration, picture boxing and the caption source look-ahead (owner 2026-11-29) always run.
BACKGROUND_SCAN_LABELS = {
    "scan_loudness": "Loudness",
    # WARNING: owner 2026-12-19: "they are not server captions. its all captions running in the background being built. Name it Full Captions Scan"; the saved setting keeps its key scan_server_captions so a choice already made is kept.
    "scan_server_captions": "Full Captions Scan",
    "scan_live_captions": "Live Captions",
    "tray_on": "Tray",
}
# WARNING: owner 2026-11-29: the Clear buttons' words are the owner's ("HUB Data", "Server HUB data", "clear saved captions"); each asks ARE YOU SURE? (the popup's own title for a target with none of its own).
BACKGROUND_SCAN_CLEAR_LABELS = {
    "clear_hub_data": "Clear HUB Data",
    "clear_server_hub_data": "Clear Server HUB Data",
    "clear_saved_captions": "Clear Saved Captions",
}


def tray_switch_held_on(db):
    """True while Server Mode is on: the Tray switch shows on and greyed, and cannot be turned off."""
    return bool(db is not None and db.config.get("server_mode_enabled", False))


def background_scan_switch_shown_on(db, kind):
    """Whether the Background Scans switch `kind` is on in the saved settings (performance_governor.background_scan_switch_on); the Tray switch is its own setting, on unless turned off and held on by Server Mode."""
    if kind == "tray_on":
        return tray_switch_held_on(db) or bool(db is None or db.config.get("tray_on", True))
    saved = db.config.get("background_scans") if db is not None else None
    if performance_governor is None:
        return bool((saved or {}).get(kind, False))
    return performance_governor.background_scan_switch_on(saved, kind)


def _system_row_color(row_id, default):
    """Returns a system row button's colour: the button blue of the moment for a blue row, otherwise the default."""
    return COLOR_MENU_BUTTON_BLUE if SYSTEM_ROW_META.get(row_id, {}).get("blue") else default


def _gpu_render_mode_options(db):
    """Return ordered (value, label) pairs for the GPU/CPU button: detected adapters by VRAM, then 'CPU Only'."""
    adapters = getattr(db, "_detected_gpu_adapters", None) if db is not None else None
    real_adapters = [a for a in (adapters or []) if not a.get("is_software")]
    opts = []
    for a in real_adapters:
        name = str(a.get("name", "")).strip()
        if not name:
            continue
        short = name.replace("(R)", "").replace("(TM)", "")
        short = " ".join(short.split())
        opts.append((name, short))
    opts.append(("cpu_only", "CPU Only"))
    return opts


def _gpu_render_mode_label(db):
    """Return the 'GPU/CPU: <choice>' button text from render_mode_override, falling back to CPU Only."""
    if not GPU_RENDER_MODE_ENABLED:
        return "GPU/CPU: Disabled (CPU Only)"
    opts = _gpu_render_mode_options(db)
    saved = db.config.get("render_mode_override", "cpu_only") if db is not None else "cpu_only"
    by_value = dict(opts)
    if saved not in by_value:
        saved = "cpu_only"
    return f"GPU/CPU: {by_value[saved]}"


def _warp_needs_a_bezel(db):
    """True while CRT TV Bezels is off: the Warp Screen row and its switch are greyed out and shown off, and its saved choice is kept."""
    # WARNING: owner 2026-12-20: "you need to grey out warp screen and its toggle until crt tv bezels are on"; a console's own bezel no longer ungreys the menu row.
    return not bool(db is not None and db.config.get("fake_43_border_enabled", False))


def _mode_locks(config_key):
    """True while the current performance mode greys out and switches off this setting."""
    try:
        return performance_governor is not None and performance_governor.feature_locked(config_key)
    except Exception as _swallowed_error:
        _log_swallowed("_mode_locks: return performance_governor is not None and performance_gove", _swallowed_error)
        return False


def _caption_quality_label(db, max_download=None):
    """The 'Captions Quality: <choice>' button text from the caption settings row in use; 'Captions Quality: Max' while Max's model is downloaded or timed (max_download, app_state "_caption_max_download")."""
    if performance_governor is None:
        return "Captions Quality: Standard"
    quality = "max" if max_download else performance_governor.caption_quality()
    return "Captions Quality: " + str(performance_governor.CAPTION_QUALITY_LABELS.get(quality, quality.title()))


def caption_quality_greyed():
    """True when this PC may use only the Lite captions, so the Captions Quality button has nothing to switch to."""
    # WARNING: owner 2026-12-22: "greyed out if its only allowed to use the lite mode model".
    return performance_governor is None or len(performance_governor.offered_caption_qualities()) <= 1


def _performance_mode_label(db):
    """Return the 'Performance Mode: <mode>' button text from the live governor mode."""
    if performance_governor is None:
        return "Performance Mode: Standard"
    mode = performance_governor.get_mode()
    return "Performance Mode: " + str(performance_governor.MODE_TABLE.get(mode, {}).get("label", mode.title()))


# ============================================================================
# SECTION: Settings menu: server picker entries
# ============================================================================


SERVER_MENU_BTN_SEL    = 500

CAPTIONS_COLOR_BOX_SEL = 502


def get_server_picker_entries(db):
    """Alphabetically-sorted (by display name) live discovered-server entries for the Server Menu scan."""
    listener = getattr(db, "server_listener", None) if db is not None else None
    if listener is None:
        return []
    try:
        entries = listener.get_discovered_entries()
    except Exception as _swallowed_error:
        _log_swallowed("get_server_picker_entries: entries = listener.get_discovered_entries()", _swallowed_error)
        entries = []
    # WARNING: owner 2026-11-14: a server that announces no station with media is not offered to pick (its guide would be all Static).
    entries = [e for e in entries if e.get("ready", True) is not False]
    return sorted(entries, key=lambda e: e["name"].lower())


# ============================================================================
# SECTION: Settings menu: row lists per tab
# ============================================================================


# VALUES CHANGE HERE: the config key each Channels > Settings option writes.
SYSTEM_KIOSK_SETTING_KEYS = {
    "bezel_toggle": "fake_43_border_enabled",
    "warp_screen": "warp_screen_enabled",
    "boot_anim": "boot_anim_enabled",
    "static_noise": "fake_static_noise_enabled",
    "reception_lines": "fake_reception_lines_enabled",
    "scan_lines": "fake_43_scanlines_enabled",
}


def _update_button_text(app_state):
    """Returns the Look for Updates button text for the current update state."""
    if not UPDATER_AND_SERVER_FEATURES_ENABLED:
        return "Updates Disabled"
    if app_state.get("_update_check_inflight", False):
        return "Checking..."
    if app_state.get("_update_ready", False):
        return "Install Update"
    if app_state.get("_update_available", False):
        return "Update Now"
    if app_state.get("_update_up_to_date", False):
        return "Up to Date"
    status = str(app_state.get("_update_status", "")).lower()
    if "not configured" in status:
        return "Updates Unconfigured"
    if "failed" in status:
        return "Retry Updates"
    return SYSTEM_ROW_META["update_check"]["label"]


# WARNING: owner 2026-11-11: with Kiosk on these rows stay in place but are greyed and cannot be pressed; the highlight still moves over them. Kiosk, Exit Program, Turn Off Computer, Advanced Settings (for Look for Updates and Send Logs) and Close stay usable. The owner will name more rows to grey later.
KIOSK_GREYED_SYSTEM_ROWS = ("game_ch", "guide", "controls_on_start", "reset_settings")
KIOSK_GREYED_ADVANCED_ROWS = ("remote_remap", "performance_mode", "caption_quality", "tv_guide_options", "gpu_render_mode", "boot_on_start")


def kiosk_is_on(db):
    """True while Kiosk mode is on."""
    return bool(db is not None and db.config.get("kiosk_mode_enabled", False))


def channel_password_switch_on(db, ch):
    """True when the channel's Password switch is on (whatever Kiosk is); kept in the settings' password_locked_channels, so a channel record rebuilt on load or by a server stream never loses it."""
    # WARNING: owner 2026-12-22: the lock is this PC's own, never the server's, so it lives in the config and not in the channel record.
    locked = (db.config.get("password_locked_channels") or []) if db is not None else []
    return str(ch).zfill(2) in [str(c).zfill(2) for c in locked if isinstance(c, (str, int))]


def password_switch_usable(db):
    """True when the Password switches can be used and do anything: Kiosk is on and no server profile is open for editing (Manage Server); a server profile in use counts as usable."""
    # WARNING: owner 2026-12-22 ("password cant be set as a server profile option in edit. but can be turned on when using a profile in kiosk mode"): the lock is this PC's own, never part of a profile.
    if not kiosk_is_on(db):
        return False
    editing = bool(db.config.get("active_server_slot")) and getattr(db, "channels_path", None) != getattr(db, "config_path", None)
    return not editing


def set_channel_password_switch(db, ch, on):
    """Turns the channel's Password switch on or off in password_locked_channels (the caller saves)."""
    key = str(ch).zfill(2)
    locked = [str(c).zfill(2) for c in (db.config.get("password_locked_channels") or []) if isinstance(c, (str, int))]
    locked = [c for c in locked if c != key] + ([key] if on else [])
    db.config["password_locked_channels"] = sorted(set(locked))


def kiosk_greys_system_row(db, row_id):
    """True when Kiosk is on and this System tab row is one of the greyed ones."""
    return kiosk_is_on(db) and row_id in KIOSK_GREYED_SYSTEM_ROWS


# WARNING: owner 2026-11-11: with Kiosk on these Games tab buttons stay in place but are drawn greyed and cannot be pressed; the highlight still moves over them.
# WARNING: owner 2026-12-10: "kiosk should grey out access to the scraper": OPEN SCRAPER on the Games MENU page and on the DVD and CD players' Cover Art page.
KIOSK_GREYED_GAMES_ROWS = ("scans", "menu_bg_select_image",
                           "core_select", "change_bios", "relocate_roms_folder", "clear_console_roms", "dvd_button_mapping", "open_scraper")


GAMES_SCAN_LABELS = {
    "scan_for_roms": "SCAN FOR ROMS",
    "download_cores": "DOWNLOAD CORES",
    "scan_for_bios": "SCAN FOR BIOS",
    "clear_roms": "CLEAR ROMS",
    "clear_cores": "CLEAR CORES",
    "clear_bios": "CLEAR BIOS",
}


def _draw_menu_switch(menu_canvas, label, label_x, y, switch_x, on, focused, mouse_rect_fn=None, greyed=False, focus_color=None):
    """One labelled on/off switch as the Games sub menus draw them (Captions:, Resume:, Shuffle:, COVER ART:); focus_color is the theme's highlight."""
    NEON_GREEN = focus_color or COLOR_MENU_ON_GREEN
    f_label = _get_font("Courier New", MENU_LABEL_FONT_PX, bold=True)
    txt = f_label.render(label, True, COLOR_MENU_TEXT_GREYED if greyed else (NEON_GREEN if focused else COLOR_TEXT_WHITE))
    menu_canvas.blit(txt, (label_x, y + 4))
    menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if greyed else (COLOR_MENU_ON_GREEN if on else COLOR_MENU_SWITCH_OFF), (switch_x, y, 55, 24), border_radius=12)
    if mouse_rect_fn is not None:
        mouse_rect_fn((label_x, y - 4, switch_x + 55 - label_x, 32))
    if focused:
        _aa_rounded_rect(menu_canvas, NEON_GREEN, (switch_x, y, 55, 24), SELECTION_BORDER_WIDTH, border_radius=12)
    handle_x = switch_x + 42 if on else switch_x + 12
    menu_skin.circle(menu_canvas, COLOR_MENU_DISABLED_GREY if greyed else COLOR_TEXT_WHITE, (handle_x, y + 12), 9)
    if focused:
        menu_skin.circle(menu_canvas, NEON_GREEN, (handle_x, y + 12), 11, SELECTION_BORDER_WIDTH)


def _draw_menu_row_button(menu_canvas, rect, label, focused, mouse_fn=None, focus_color=None, greyed=False):
    """One left-column button of the Games sub menus (BUTTON MAPPING, SCREEN MODE, COVER ART ...): the label at its left; focus_color is the theme's highlight; greyed draws it in the greyed colours (Kiosk)."""
    NEON_GREEN = focus_color or COLOR_MENU_ON_GREEN
    f_label = _get_font("Courier New", MENU_LABEL_FONT_PX, bold=True)
    menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if greyed else COLOR_MENU_BUTTON, rect, border_radius=6)
    if mouse_fn is not None:
        mouse_fn(rect)
    if focused:
        _aa_rounded_rect(menu_canvas, NEON_GREEN, rect, SELECTION_BORDER_WIDTH, border_radius=6)
    lbl = f_label.render(label, True, NEON_GREEN if focused else (COLOR_MENU_TEXT_GREYED if greyed else COLOR_TEXT_WHITE))
    menu_canvas.blit(lbl, (rect[0] + 20, rect[1] + rect[3] // 2 - lbl.get_height() // 2))


DISC_COVER_CELLS = menu_nav.DISC_COVER_CELLS


CUSTOMIZE_TITLE = "Customize"


def disc_cover_page_rects(cx, content_y, content_w, content_h, console="DVD"):
    """{cell: rect} of a Customize sub menu. DVD and CD: the COVER ART: switch row, DVD FOLDER (CD FOLDER) under it with its folder written below, OPEN SCRAPER. Close in its one place."""
    # WARNING: owner 2026-12-10: "change cover art sub menu to Customize sub menu"
    # WARNING: MENU: SHOW ROM IMAGES, CONSOLE MENU STYLE with TEXT COLOR's swatch beside it, OPEN SCRAPER (owner 2026-12-12 ("remove the option to change the rom picker page. just allow it to change the console picker. the second page is a list with the cover art off, and a grid with cover art on")).
    top = content_y + MENU_TITLE_TOP_PX + _menu_title_surface(CUSTOMIZE_TITLE).get_height() + 40
    left = cx + 60
    if console == "MENU":
        width = min(560, content_w - 120)
        return {"rom_images_toggle": pygame.Rect(left, top, width, 56),
                "console_menu_style": pygame.Rect(left, top + 76, width - 66, 56),
                menu_nav.MENU_CUSTOMIZE_SWATCH: pygame.Rect(left + width - 56, top + 76, 56, 56),
                "open_scraper": pygame.Rect(left, top + 152, width, 56),
                menu_nav.CLOSE: _menu_close_rect(cx, content_w, content_y, content_h)}
    return {"cover_art_switch": pygame.Rect(left, top, 400, 32),
            "cover_folder": pygame.Rect(left, top + 70, 360, 56),
            "open_scraper": pygame.Rect(left, top + 186, 360, 56),
            menu_nav.CLOSE: _menu_close_rect(cx, content_w, content_y, content_h)}


def _draw_menu_customize_page(canvas, app_state, db, cx, content_y, content_w, content_h, focus_color, f_btn):
    """The MENU's Customize sub menu: SHOW ROM IMAGES (on or off: the games' list is then a grid of covers, off a text list), CONSOLE MENU STYLE (the console page) with TEXT COLOR's swatch beside it, OPEN SCRAPER, Close."""
    # WARNING: owner 2026-12-10: "move those settings to the cover art sub menu, change cover art sub menu to Customize sub menu. then use Console Menu Style and File Menu Style".
    from game_deck import CONSOLE_SCROLL_STYLE_LABELS, LIST_TEXT_COLOR_RGB, scroll_style_of
    cfg = db.config if db is not None else {}
    focus = app_state.get("disc_cover_cell", menu_nav.MENU_CUSTOMIZE_CELLS[0])
    title = _menu_title_surface(CUSTOMIZE_TITLE)
    _blit_menu_title(canvas, title, cx + (content_w - title.get_width()) // 2, content_y + MENU_TITLE_TOP_PX)
    rects = disc_cover_page_rects(cx, content_y, content_w, content_h, "MENU")

    def _mouse(cell):
        return lambda rect: mouse_target(canvas, rect, {"menu_layer": "DISC_COVER_ART", "disc_cover_cell": cell})

    console_style = CONSOLE_SCROLL_STYLE_LABELS[scroll_style_of(cfg.get("console_scroll_style", "carousel"))]
    _draw_menu_row_button(canvas, rects["rom_images_toggle"], "SHOW ROM IMAGES", focus == "rom_images_toggle", _mouse("rom_images_toggle"), focus_color=focus_color)
    r = rects["rom_images_toggle"]
    _draw_menu_switch(canvas, "", r.right - 71, r.y + r.h // 2 - 12, r.right - 71, bool(cfg.get("rom_images_enabled", False)), focus == "rom_images_toggle",
                      focus_color=focus_color)
    _draw_menu_row_button(canvas, rects["console_menu_style"], f"CONSOLE MENU STYLE:  {console_style}", focus == "console_menu_style", _mouse("console_menu_style"),
                          focus_color=focus_color)
    sw = rects[menu_nav.MENU_CUSTOMIZE_SWATCH]
    menu_skin.rect(canvas, COLOR_MENU_BUTTON, sw, border_radius=6)
    _mouse(menu_nav.MENU_CUSTOMIZE_SWATCH)(sw)
    if focus == menu_nav.MENU_CUSTOMIZE_SWATCH:
        _aa_rounded_rect(canvas, focus_color or COLOR_MENU_ON_GREEN, sw, SELECTION_BORDER_WIDTH, border_radius=6)
    chip = pygame.Rect(0, 0, 20, 20); chip.center = sw.center
    menu_skin.rect(canvas, LIST_TEXT_COLOR_RGB.get(cfg.get("menu_text_color", "white"), COLOR_TEXT_WHITE), chip, border_radius=4)
    menu_skin.rect(canvas, COLOR_MENU_SWATCH_EDGE, chip, 1, border_radius=4)
    _draw_menu_row_button(canvas, rects["open_scraper"], "OPEN SCRAPER", focus == "open_scraper", _mouse("open_scraper"), focus_color=focus_color,
                          greyed=kiosk_greys_games_row(db, "open_scraper"))
    _draw_menu_close(canvas, cx, content_w, content_y, content_h, focus == menu_nav.CLOSE, f_btn, focus_color,
                     mouse_state={"menu_layer": "DISC_COVER_ART", "disc_cover_cell": menu_nav.CLOSE})


def _draw_disc_cover_page(canvas, app_state, db, cx, content_y, content_w, content_h, focus_color, f_label, f_btn):
    """A Customize sub menu. DVD or CD player: COVER ART: on or off, DVD FOLDER or CD FOLDER (adds a folder to the list the player and its covers look in, shared with the Media Organizer; none added: every drive) with the folders added written under it, OPEN SCRAPER, Close. MENU: _draw_menu_customize_page."""
    console = app_state.get("disc_cover_console", "DVD")
    if console == "MENU":
        _draw_menu_customize_page(canvas, app_state, db, cx, content_y, content_w, content_h, focus_color, f_btn)
        return
    key = str(console).lower()
    on = bool(db.config.get(key + "_cover_art", False)) if db is not None else False
    import media_folders as _media_folders
    # WARNING: owner 2026-12-12: every folder added, the Organizer's list
    folder = "; ".join(_media_folders.folders(media.resolve_main_dir(), console)) if db is not None else ""
    focus = app_state.get("disc_cover_cell", DISC_COVER_CELLS[0])
    title = _menu_title_surface(CUSTOMIZE_TITLE)
    _blit_menu_title(canvas, title, cx + (content_w - title.get_width()) // 2, content_y + MENU_TITLE_TOP_PX)
    rects = disc_cover_page_rects(cx, content_y, content_w, content_h)

    def _mouse(cell):
        return lambda rect: mouse_target(canvas, rect, {"menu_layer": "DISC_COVER_ART", "disc_cover_cell": cell})

    sw = rects["cover_art_switch"]
    _draw_menu_switch(canvas, "COVER ART:", sw.x, sw.y, sw.x + 230, on, focus == "cover_art_switch", _mouse("cover_art_switch"), focus_color=focus_color)
    # WARNING: owner 2026-12-10: "we are going to need select folder for dvd, cd ... so that they can limit the folder used to search for movies and music" (asked: DVD FOLDER / CD FOLDER).
    _draw_menu_row_button(canvas, rects["cover_folder"], console + " FOLDER", focus == "cover_folder", _mouse("cover_folder"), focus_color=focus_color)
    # WARNING: owner 2026-12-10: OPEN SCRAPER opens the Media Organizer on its Scrapers tab, on Videos for the DVD player and Music for the CD player.
    _draw_menu_row_button(canvas, rects["open_scraper"], "OPEN SCRAPER", focus == "open_scraper", _mouse("open_scraper"), focus_color=focus_color,
                          greyed=kiosk_greys_games_row(db, "open_scraper"))
    if folder:
        f_path = _get_font("Courier New", MENU_BUTTON_FONT_PX)
        shown = folder
        room = content_w - 120
        while len(shown) > 4 and f_path.size(shown)[0] > room:
            shown = ".." + shown[3:]
        lbl = f_path.render(shown, True, COLOR_TEXT_WHITE)
        canvas.blit(lbl, (rects["cover_folder"].x, rects["cover_folder"].bottom + 14))
    _draw_menu_close(canvas, cx, content_w, content_y, content_h, focus == menu_nav.CLOSE, f_btn, focus_color,
                     mouse_state={"menu_layer": "DISC_COVER_ART", "disc_cover_cell": menu_nav.CLOSE})


def _draw_scan_load_bar(canvas, db, cx, content_y, content_w, content_h, label, fraction):
    """Draws the ROM scan's load bar (the main script's _fe_draw_busy_overlay, in the file explorer's own colors) over the page's content area; nothing when the main script is not loaded."""
    import colorsys as _cs
    import sys as _sys
    _main = _sys.modules.get("__main__")
    draw = getattr(_main, "_fe_draw_busy_overlay", None) if _main else None
    if draw is None:
        return
    config = getattr(db, "config", None) or {}
    ui_hue = config.get("theme_ui_hue", 140) / 360.0
    bg_hue = config.get("theme_bg_hue", 220) / 360.0
    ui_c, bg_c, panel_c = (tuple(int(v * 255) for v in _cs.hsv_to_rgb(h, sat, val))
                           for h, sat, val in ((ui_hue, 0.88, 1.0), (bg_hue, 0.55, 0.10), (bg_hue, 0.45, 0.16)))
    draw(canvas, cx, content_y, content_w, content_h, ui_c, panel_c, bg_c, label, progress_fraction=fraction)


def games_scan_buttons_live():
    """Which Scans buttons can be pressed: every scan (Download Cores while a console has no core and no download is running), and a clear button only when there is something to clear."""
    # WARNING: Cover art is the Media Organizer's (its Scrapers tab, owner 2026-12-09).
    import sys as _sys
    _main = _sys.modules.get("__main__")

    def _has(name):
        fn = getattr(_main, name, None) if _main else None
        return bool(fn()) if fn else True

    return {"scan_for_roms": True, "download_cores": _has("_download_cores_available"), "scan_for_bios": True,
            "clear_roms": _has("_any_manual_roms_exist"), "clear_cores": _has("_any_cores_exist"),
            "clear_bios": _has("_any_bios_exist")}


def kiosk_greys_games_row(db, row_id):
    """True when Kiosk is on and this Games tab button is one that is greyed."""
    return kiosk_is_on(db) and row_id in KIOSK_GREYED_GAMES_ROWS


def kiosk_greys_advanced_row(db, row_id):
    """True when Kiosk is on and this Advanced Settings row is one of the greyed ones."""
    return kiosk_is_on(db) and row_id in KIOSK_GREYED_ADVANCED_ROWS


def get_system_menu_rows(db, app_state):
    poweroff_visible = app_state.get("shell_takeover_active", False) if app_state is not None else False

    # WARNING: owner 2026-11-11: Kiosk mode never hides or moves anything on the System tab; every row stays where it is and the ones a kiosk TV must not use are drawn greyed and cannot be pressed (KIOSK_GREYED_SYSTEM_ROWS), the highlight still moves over them.
    rows = ["game_ch", "guide", "controls_on_start", "kiosk_mode",
            "loudness_scan", "pixel_orbiter", "captions_toggle", "mono_stereo_toggle"]
    rows += ["advanced_settings", "reset_settings", "exit_program"]
    if poweroff_visible:
        rows.append("poweroff")
    return rows


def get_advanced_settings_menu_rows(db, app_state):
    """Return the selection order for SYSTEM_ADVANCED_SUB_MENU: the buttons, then the bars with a side switch, the Server Menu button right after its row, Send Logs last; where each is drawn is menu_nav.ADVANCED_COLUMNS."""
    return ["update_check", "mouse_enabled", "remote_remap", "gpu_render_mode", "performance_mode", "caption_quality", "tv_guide_options", "background_scans",
            "boot_on_start", "server_option", "server_menu_open", "send_logs"]


def get_channels_settings_menu_rows(db, app_state):
    """Return the row order for CHANNEL_SETTINGS_SUB_MENU."""
    rows = ["bezel_toggle"]
    if media.bezel_style_count() > 1:
        rows.append("bezel_style_select")
    rows.append("warp_screen")
    rows.append("boot_anim")
    rows.append("static_noise")
    rows.append("reception_lines")
    rows.append("scan_lines")
    return rows


def get_games_sub_menu_rows(db, app_state, console_key, is_on):
    if console_key == "MENU":
        # WARNING: owner 2026-12-10: SHOW ROM IMAGES, the styles, TEXT COLOR and OPEN SCRAPER are in the MENU's Customize sub menu (CUSTOMIZE).
        return ["controller_map", "stick_deadzone", "scans",
                "menu_bg_select_image", "multitap_toggle", "game_screen_mode", "customize"]

    if not is_on:
        return []

    if console_key == "DVD":
        splash_rows = ["splash_toggle", "splash_select_image", "splash_select_video"]
        return (splash_rows + ["dvd_captions_toggle", "dvd_resume_toggle", "dvd_beginning_toggle"]
                + ["dvd_button_mapping", "dvd_screen_mode", "dvd_audio_track", "disc_cover_art"])

    if console_key == "CD":
        # WARNING: owner 2026-12-09: the CD menu: COVER ART (its sub menu), SCREEN, SONG END and Shuffle; no Button Mapping, the DVD player's keys work both.
        return ["disc_cover_art", "cd_screen", "cd_song_end", "cd_title", "cd_shuffle"]

    rows = ["core_select"]
    rows.append("controller_map")
    import core_options as _core_opts
    if _core_opts.has_page(console_key):
        rows.append("core_options")
    rows.extend(["profile1", "profile2", "profile3"])
    if console_key == "PSX":
        rows.append("disc")

    splash_rows = ["splash_toggle", "splash_select_image", "splash_select_video"]

    from game_deck import BIOS_REQUIRED_CONSOLES
    if console_key in BIOS_REQUIRED_CONSOLES:
        splash_rows.append("change_bios")

    splash_rows += ["relocate_roms_folder", "clear_console_roms"]

    return rows + splash_rows


# ============================================================================
# SECTION: Games tab: splash panel & asset preload
# ============================================================================


def _draw_console_splash_panel(menu_canvas, db, console_key, cx, content_w, top_y,
                                cell_h, y_gap, full_rows, sub_row, f_body,
                                neon_green, text_white, off_green):
    if console_key == "DVD":
        splash_on   = db.config.get("dvd_splash_enabled", False) if db else False
        splash_path = db.config.get("dvd_splash_path", "") if db else ""
    else:
        splash_on   = db.config.get("console_splash_enabled", {}).get(console_key, False) if db else False
        splash_path = db.config.get("console_splash_path", {}).get(console_key, "") if db else ""
    splash_path = media.console_splash_file(console_key, splash_path)

    def _mouse_row(rect, row_id):
        # WARNING: owner 2026-12-02 ("its not working in ... half the buttons on the in each consoles menu"): this right-hand column had no mouse targets, so the mouse could not reach Splash Screen, Video, Image, Change Bios, Add/Remove Roms or Clear Roms.
        if row_id in full_rows:
            mouse_target(menu_canvas, rect, {"menu_layer": "GAMES_SUB_MENU", "games_sub_row": full_rows.index(row_id)})

    right_col_w = content_w // 3
    right_margin = 40
    right_col_x = cx + content_w - right_col_w - right_margin

    splash_row_y = top_y
    is_splash_focused = (sub_row == full_rows.index("splash_toggle"))
    lbl_splash_txt = f_body.render("Splash Screen:", True, neon_green if is_splash_focused else text_white)
    menu_canvas.blit(lbl_splash_txt, (right_col_x, splash_row_y + 4))

    # WARNING: owner 2026-12-29: the DVD page's four switches end where the Image button ends, so "Beginning Credits:" has room.
    sw_x = right_col_x + (right_col_w - 55 if console_key == "DVD" else 210)
    sw_bg = off_green if splash_on else COLOR_MENU_SWITCH_OFF
    menu_skin.rect(menu_canvas, sw_bg, (sw_x, splash_row_y, 55, 24), border_radius=12)
    _mouse_row((right_col_x, splash_row_y - 4, sw_x + 55 - right_col_x, 32), "splash_toggle")
    if is_splash_focused:
        menu_skin.rect(menu_canvas, neon_green, (sw_x, splash_row_y, 55, 24), 2, border_radius=12)
    sw_handle_x = sw_x + 42 if splash_on else sw_x + 12
    menu_skin.circle(menu_canvas, text_white, (sw_handle_x, splash_row_y + 12), 9)
    if is_splash_focused:
        menu_skin.circle(menu_canvas, neon_green, (sw_handle_x, splash_row_y + 12), 11, 2)

    has_pickers = ("splash_select_image" in full_rows or "splash_select_video" in full_rows)

    btn_row_y = splash_row_y + cell_h + y_gap
    btn_gap   = 14
    btn_w     = (right_col_w - btn_gap) // 2

    vid_x = right_col_x
    img_x = right_col_x + btn_w + btn_gap

    _dim_bg  = COLOR_MENU_BUTTON_GREYED
    _dim_txt = COLOR_MENU_TEXT_GREYED

    if has_pickers:
        is_vid_focused = (sub_row == full_rows.index("splash_select_video"))
        _vid_bg = COLOR_MENU_BUTTON if splash_on else _dim_bg
        menu_skin.rect(menu_canvas, _vid_bg, (vid_x, btn_row_y, btn_w, cell_h), border_radius=6)
        _mouse_row((vid_x, btn_row_y, btn_w, cell_h), "splash_select_video")
        if is_vid_focused:
            menu_skin.rect(menu_canvas, neon_green, (vid_x, btn_row_y, btn_w, cell_h), 2, border_radius=6)
        _vid_txt_col = neon_green if (is_vid_focused and splash_on) else (text_white if splash_on else _dim_txt)
        lbl_vid = f_body.render("Video", True, _vid_txt_col)
        menu_canvas.blit(lbl_vid, (vid_x + btn_w // 2 - lbl_vid.get_width() // 2,
                                    btn_row_y + cell_h // 2 - lbl_vid.get_height() // 2))

        is_img_focused = (sub_row == full_rows.index("splash_select_image"))
        _img_bg = COLOR_MENU_BUTTON if splash_on else _dim_bg
        menu_skin.rect(menu_canvas, _img_bg, (img_x, btn_row_y, btn_w, cell_h), border_radius=6)
        _mouse_row((img_x, btn_row_y, btn_w, cell_h), "splash_select_image")
        if is_img_focused:
            menu_skin.rect(menu_canvas, neon_green, (img_x, btn_row_y, btn_w, cell_h), 2, border_radius=6)
        _img_txt_col = neon_green if (is_img_focused and splash_on) else (text_white if splash_on else _dim_txt)
        lbl_img = f_body.render("Image", True, _img_txt_col)
        menu_canvas.blit(lbl_img, (img_x + btn_w // 2 - lbl_img.get_width() // 2,
                                    btn_row_y + cell_h // 2 - lbl_img.get_height() // 2))

    bios_row_y = (btn_row_y + cell_h + y_gap) if has_pickers else btn_row_y
    if "change_bios" in full_rows:
        is_bios_focused = (sub_row == full_rows.index("change_bios"))
        _bios_grey = kiosk_greys_games_row(db, "change_bios")
        menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if _bios_grey else COLOR_MENU_BUTTON_BLUE, (right_col_x, bios_row_y, right_col_w, cell_h), border_radius=6)
        _mouse_row((right_col_x, bios_row_y, right_col_w, cell_h), "change_bios")
        if is_bios_focused:
            menu_skin.rect(menu_canvas, neon_green, (right_col_x, bios_row_y, right_col_w, cell_h), 2, border_radius=6)
        lbl_bios = f_body.render("Change Bios", True, COLOR_MENU_TEXT_GREYED if _bios_grey else (neon_green if is_bios_focused else text_white))
        menu_canvas.blit(lbl_bios, (right_col_x + right_col_w // 2 - lbl_bios.get_width() // 2,
                                     bios_row_y + cell_h // 2 - lbl_bios.get_height() // 2))
        bios_row_y += cell_h + y_gap

    if "relocate_roms_folder" in full_rows:
        reloc_row_y = bios_row_y
        is_reloc_focused = (sub_row == full_rows.index("relocate_roms_folder"))
        _reloc_grey = kiosk_greys_games_row(db, "relocate_roms_folder")
        menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if _reloc_grey else COLOR_BUTTON_ADD, (right_col_x, reloc_row_y, right_col_w, cell_h), border_radius=6)
        _mouse_row((right_col_x, reloc_row_y, right_col_w, cell_h), "relocate_roms_folder")
        if is_reloc_focused:
            menu_skin.rect(menu_canvas, neon_green, (right_col_x, reloc_row_y, right_col_w, cell_h), 2, border_radius=6)
        lbl_reloc = f_body.render("Add/Remove Roms", True, COLOR_MENU_TEXT_GREYED if _reloc_grey else (neon_green if is_reloc_focused else text_white))
        menu_canvas.blit(lbl_reloc, (right_col_x + right_col_w // 2 - lbl_reloc.get_width() // 2,
                                      reloc_row_y + cell_h // 2 - lbl_reloc.get_height() // 2))

        import sys as _sys
        _main = _sys.modules.get("__main__")
        _gd   = getattr(_main, "game_deck", None) if _main else None
        _manual_n = len(_gd.console_roms_manual.get(console_key, [])) if _gd is not None else 0

        if "clear_console_roms" in full_rows:
            clear_row_y = reloc_row_y + cell_h + y_gap
            is_clear_focused = (sub_row == full_rows.index("clear_console_roms"))
            if _manual_n and not kiosk_greys_games_row(db, "clear_console_roms"):
                _clear_bg  = COLOR_BUTTON_CLEAR
                _clear_txt = neon_green if is_clear_focused else COLOR_TEXT_WHITE
            else:
                _clear_bg  = COLOR_MENU_BUTTON_GREYED
                _clear_txt = COLOR_MENU_TEXT_GREYED
            menu_skin.rect(menu_canvas, _clear_bg, (right_col_x, clear_row_y, right_col_w, cell_h), border_radius=6)
            _mouse_row((right_col_x, clear_row_y, right_col_w, cell_h), "clear_console_roms")
            if is_clear_focused:
                menu_skin.rect(menu_canvas, neon_green, (right_col_x, clear_row_y, right_col_w, cell_h), 2, border_radius=6)
            lbl_clear = f_body.render("Clear Roms", True, _clear_txt)
            menu_canvas.blit(lbl_clear, (right_col_x + right_col_w // 2 - lbl_clear.get_width() // 2,
                                          clear_row_y + cell_h // 2 - lbl_clear.get_height() // 2))


_games_tab_logo_raw_preload = {}
_games_tab_logo_raw_preload_lock = threading.Lock()


def preload_games_tab_assets(app_state):
    if app_state.get("_games_tab_preloaded"):
        return
    app_state["_games_tab_preloaded"] = True

    import os
    from game_deck import CONSOLE_ORDER

    logos_dir = os.path.join(media.resolve_main_dir(), "images", "logos")
    _menu_logo_raw_cache = app_state.setdefault("_menu_logo_raw_cache", {})

    for console_key in CONSOLE_ORDER:
        if console_key in _menu_logo_raw_cache:
            continue
        with _games_tab_logo_raw_preload_lock:
            preloaded = _games_tab_logo_raw_preload.pop(console_key, None)
        if preloaded is not None:
            try:
                _menu_logo_raw_cache[console_key] = preloaded.convert_alpha()
            except Exception as _swallowed_error:
                _log_swallowed("preload_games_tab_assets: _menu_logo_raw_cache[console_key] = preloaded.convert_alpha()", _swallowed_error)
                _menu_logo_raw_cache[console_key] = None
            continue
        logo_path = os.path.join(logos_dir, f"{console_key}.png")
        try:
            logo_raw = (
                pygame.image.load(logo_path).convert_alpha()
                if os.path.exists(logo_path) else None
            )
            _menu_logo_raw_cache[console_key] = _crop_logo_to_artwork(logo_raw)
        except Exception as _swallowed_error:
            _log_swallowed("preload_games_tab_assets: logo_raw = pygame.image.load(logo_path).convert_alpha() if os.path....", _swallowed_error)
            _menu_logo_raw_cache[console_key] = None


# ============================================================================
# SECTION: Loading screen & controls splash
# ============================================================================


def _get_font(name, size, bold=False):
    """Return a cached SysFont. Creates it only on first call per (name,size,bold)."""
    key = (name, size, bold)
    if key not in _font_cache:
        _font_cache[key] = pygame.font.SysFont(name, size, bold=bold)
    return _font_cache[key]

def render_loading_screen(surface, progress, theme):
    surface.fill(theme.get("bg", _DEFAULT_THEME["bg"]))


# WARNING: the fallback numbers below must match CONTROLS_ROW_KEY_GAP_PX, CONTROLS_COL_KEY_GAP_PX, CONTROLS_COL_GAP_PX, CONTROLS_SECTION_EXTRA_PX in performance_governor.py; they are used only when that module fails to import.
CONTROLS_ROW_KEY_GAP_PX = performance_governor.CONTROLS_ROW_KEY_GAP_PX if performance_governor is not None else 48
CONTROLS_COL_KEY_GAP_PX = performance_governor.CONTROLS_COL_KEY_GAP_PX if performance_governor is not None else 40
CONTROLS_COL_GAP_PX = performance_governor.CONTROLS_COL_GAP_PX if performance_governor is not None else 90
CONTROLS_SECTION_EXTRA_PX = performance_governor.CONTROLS_SECTION_EXTRA_PX if performance_governor is not None else 22


# WARNING: one title per page of the Controls splash, in page order; the main script's page keys stop at the last of them, and render_controls_splash pairs each title with its rows.
# WARNING: the fallback numbers below must match the CONTROLS_KEY_ values in performance_governor.py; they are used only when that module fails to import.
CONTROLS_KEY_H_PX = performance_governor.CONTROLS_KEY_H_PX if performance_governor is not None else 54
CONTROLS_KEY_GAP_PX = performance_governor.CONTROLS_KEY_GAP_PX if performance_governor is not None else 10
CONTROLS_KEY_ROW_GAP_PX = performance_governor.CONTROLS_KEY_ROW_GAP_PX if performance_governor is not None else 14
CONTROLS_FOOTER_KEY_H_PX = performance_governor.CONTROLS_FOOTER_KEY_H_PX if performance_governor is not None else 30
CONTROLS_KEY_ALPHA_CUTOFF = performance_governor.CONTROLS_KEY_ALPHA_CUTOFF if performance_governor is not None else 200
CONTROLS_LONG_KEY_MIN_RATIO = performance_governor.CONTROLS_LONG_KEY_MIN_RATIO if performance_governor is not None else 1.25
CONTROLS_HINT_KEY_SCALE = performance_governor.CONTROLS_HINT_KEY_SCALE if performance_governor is not None else 1.45
CONTROLS_PAD_LONG_BUTTON_SCALE = performance_governor.CONTROLS_PAD_LONG_BUTTON_SCALE if performance_governor is not None else 0.62
CONTROLS_HINT_KEY_WORD_GAP_PX = performance_governor.CONTROLS_HINT_KEY_WORD_GAP_PX if performance_governor is not None else 8
CONTROLS_HINT_GROUP_GAP_PX = performance_governor.CONTROLS_HINT_GROUP_GAP_PX if performance_governor is not None else 26

# ============================================================================
# SECTION: Controls splash key pictures
# ============================================================================

CONTROL_KEY_FILES = {
    "up": "key_up.png", "down": "key_down.png", "left": "key_left.png", "right": "key_right.png",
    "w": "key_w.png", "a": "key_a.png", "s": "key_s.png", "d": "key_d.png",
    "c": "key_c.png", "m": "key_m.png", "n": "key_n.png",
    "enter": "key_enter.png", "esc": "key_esc.png", "backspace": "key_backspace.png",
    "play": "key_play.png", "rewind": "key_rewind.png", "fastforward": "key_fastforward.png",
    "pad_dpad": "pad_dpad.png", "pad_up": "pad_up.png", "pad_down": "pad_down.png", "pad_left": "pad_left.png",
    "pad_right": "pad_right.png", "pad_a": "pad_a.png", "pad_b": "pad_b.png", "pad_x": "pad_x.png", "pad_y": "pad_y.png",
    "pad_select": "pad_select.png", "pad_start": "pad_start.png",
}
CONTROL_KEY_TEXT = {
    "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "w": "W", "a": "A", "s": "S", "d": "D",
    "c": "C", "m": "M", "n": "N", "enter": "ENTER", "esc": "ESC", "backspace": "BACKSPACE",
    "play": "PLAY", "rewind": "REWIND", "fastforward": "FAST FORWARD",
    "pad_dpad": "D-PAD", "pad_up": "UP", "pad_down": "DOWN", "pad_left": "LEFT", "pad_right": "RIGHT",
    "pad_a": "A", "pad_b": "B", "pad_x": "X", "pad_y": "Y", "pad_select": "SELECT", "pad_start": "START",
}
_control_key_raw = {}
_control_key_scaled = cache_manager.small_memo("scaled control keys", 64)
# VALUES CHANGE HERE: the empty gap, in pixels, between the banner picture and every edge of its server box (the same on all four sides).
MANAGE_BANNER_GAP_PX = performance_governor.MANAGE_BANNER_GAP_PX if performance_governor is not None else 4
_manage_banner_raw = []
_manage_banner_scaled = cache_manager.small_memo("scaled manage banners", 16)
def _manage_banner(width, height):
    """The banner picture assets/images/banners/ConstructionBanner.png scaled to one server box (cached per size); None when the picture is missing or unreadable, which is logged once."""
    if not _manage_banner_raw:
        # WARNING: owner 2026-11-10: the picture is the owner's own file, kept under its own name in assets/images/banners (assets/image/banners is looked in too); it is never renamed.
        path = os.path.join(media.resolve_main_dir(), "images", "banners", "ConstructionBanner.png")
        for _folder in ("images", "image"):
            _banner_dir = os.path.join(media.resolve_main_dir(), _folder, "banners")
            _candidate = os.path.join(_banner_dir, "ConstructionBanner.png")
            if not os.path.isfile(_candidate) and os.path.isdir(_banner_dir):
                _pngs = sorted(n for n in os.listdir(_banner_dir) if n.lower().endswith(".png"))
                _candidate = os.path.join(_banner_dir, _pngs[0]) if _pngs else _candidate
            if os.path.isfile(_candidate):
                path = _candidate
                break
        try:
            _loaded = pygame.image.load(path).convert_alpha()
            # WARNING: owner 2026-11-11: the picture's own empty margin is cut away first so the gap left around it in the box is the same on all four sides.
            _visible = _loaded.get_bounding_rect()
            _manage_banner_raw.append(_loaded.subsurface(_visible).copy() if _visible.width and _visible.height else _loaded)
        except Exception as e:
            log.warning("[SERVER MENU] banner picture %s could not be loaded, the old (EDIT) mark is shown: %s", path, e)
            _manage_banner_raw.append(None)
    raw = _manage_banner_raw[0]
    if raw is None:
        return None
    key = (int(width), int(height))
    if key not in _manage_banner_scaled:
        _manage_banner_scaled[key] = pygame.transform.smoothscale(raw, key)
    return _manage_banner_scaled[key]


def _control_key_trimmed(name):
    """The key picture `name` from assets/images/controls, trimmed to the key's own outline (its faint glow and empty border cut away); None when it is missing or unreadable, which is logged once."""
    if name in _control_key_raw:
        return _control_key_raw[name]
    path = os.path.join(media.resolve_main_dir(), "images", "controls", CONTROL_KEY_FILES[name])
    picture = None
    try:
        loaded = pygame.image.load(path).convert_alpha()
        rects = pygame.mask.from_surface(loaded, CONTROLS_KEY_ALPHA_CUTOFF).get_bounding_rects()
        if rects:
            bound = rects[0].unionall(rects[1:])
            picture = loaded.subsurface(bound).copy()
        else:
            log.warning("[CONTROLS] key picture %s has no solid pixels, the key is shown as text", path)
    except Exception as e:
        log.warning("[CONTROLS] key picture %s could not be loaded, the key is shown as text: %s", path, e)
    _control_key_raw[name] = picture
    return picture


def control_key_picture(name, height):
    """The key picture `name` at `height` pixels, whatever size the file is: every square key is exactly height by height, and a long key (ENTER, ESC, BACKSPACE) is the same height and as wide as its own shape, so every key looks like it comes off one keyboard; None when the picture is missing."""
    cache_key = (name, int(height))
    if cache_key in _control_key_scaled:
        return _control_key_scaled[cache_key]
    trimmed = _control_key_trimmed(name)
    scaled = None
    if trimmed is not None and trimmed.get_height() > 0:
        ratio = trimmed.get_width() / float(trimmed.get_height())
        if ratio >= CONTROLS_LONG_KEY_MIN_RATIO and name.startswith("pad_"):
            # WARNING: a controller's long buttons (SELECT, START) drawn as tall as a key look far bigger than the round buttons beside them; they are drawn smaller and centred in the key's height so rows still line up.
            pill_h = max(1, int(round(height * CONTROLS_PAD_LONG_BUTTON_SCALE)))
            inner = pygame.transform.smoothscale(trimmed, (max(1, int(round(pill_h * ratio))), pill_h))
            scaled = pygame.Surface((inner.get_width(), int(height)), pygame.SRCALPHA)
            scaled.blit(inner, (0, (int(height) - pill_h) // 2))
        elif ratio >= CONTROLS_LONG_KEY_MIN_RATIO:
            scaled = pygame.transform.smoothscale(trimmed, (max(int(height), int(round(height * ratio))), int(height)))
        elif name.startswith("pad_"):
            # WARNING: controller buttons are round or arrow shaped; they keep their own shape inside the square instead of being squeezed to it.
            fit = float(height) / max(trimmed.get_width(), trimmed.get_height())
            inner = pygame.transform.smoothscale(trimmed, (max(1, int(round(trimmed.get_width() * fit))), max(1, int(round(trimmed.get_height() * fit)))))
            scaled = pygame.Surface((int(height), int(height)), pygame.SRCALPHA)
            scaled.blit(inner, ((int(height) - inner.get_width()) // 2, (int(height) - inner.get_height()) // 2))
        else:
            scaled = pygame.transform.smoothscale(trimmed, (int(height), int(height)))
        # WARNING: pure black (0, 0, 0) is the game overlay's see-through colour (see the top of this script); the keys' black faces are lifted to (1, 1, 1) after scaling, or they show as holes over a game.
        rgb = pygame.surfarray.pixels3d(scaled)
        rgb[(rgb[:, :, 0] == 0) & (rgb[:, :, 1] == 0) & (rgb[:, :, 2] == 0)] = 1
        del rgb
    _control_key_scaled[cache_key] = scaled
    return scaled


def control_keys_size(keys, height, gap):
    """(width, height) of a group of key pictures drawn together, or None when one of them is missing; "wasd" is the W key over S with A and D at its sides."""
    if keys == ("wasd",):
        if any(control_key_picture(k, height) is None for k in ("w", "a", "s", "d")):
            return None
        return 3 * height + 2 * gap, 2 * height + gap
    pictures = [control_key_picture(k, height) for k in keys]
    if any(p is None for p in pictures):
        return None
    return sum(p.get_width() for p in pictures) + gap * (len(pictures) - 1), height


def draw_control_keys(target, keys, x, y, height, gap):
    """Draws a group of key pictures with its top-left at (x, y); returns its (width, height)."""
    if keys == ("wasd",):
        step = height + gap
        for name, dx, dy in (("w", step, 0), ("a", 0, step), ("s", step, step), ("d", 2 * step, step)):
            target.blit(control_key_picture(name, height), (x + dx, y + dy))
        return 3 * height + 2 * gap, 2 * height + gap
    cx = x
    for name in keys:
        picture = control_key_picture(name, height)
        target.blit(picture, (cx, y))
        cx += picture.get_width() + gap
    return cx - gap - x, height


def key_hint_size(parts, font, key_h, gap=None):
    """(width, height) of a hint line (see draw_key_hint) without drawing it."""
    return draw_key_hint(None, parts, 0, 0, font, (0, 0, 0), key_h, gap)


def draw_key_hint(target, parts, x, center_y, font, color, key_h=None, gap=None, center=False):
    """Draws a hint line: parts is a list of key groups (tuples of key picture names, drawn side by side), words (strings) and joining words (a list, such as ["OR"], kept close on both sides), e.g. [("a", "d"), "TO NAVIGATE", ("enter",), "TO SELECT"]; a key whose picture is missing is written as its name instead. The line is centred up and down on center_y, and side to side on x when center is True; returns its (width, height). With target None it only measures."""
    key_h = int(key_h or round(font.get_height() * CONTROLS_HINT_KEY_SCALE))
    gap = max(2, key_h // 8) if gap is None else gap
    pieces = []
    after_keys = False
    for n, part in enumerate(parts):
        nxt = parts[n + 1] if n + 1 < len(parts) else None
        if isinstance(part, tuple):
            for i, name in enumerate(part):
                picture = control_key_picture(name, key_h)
                if picture is None:
                    picture = font.render("[%s]" % CONTROL_KEY_TEXT.get(name, name.upper()), True, color)
                last = i == len(part) - 1
                pieces.append((picture, gap if not last else (CONTROLS_HINT_GROUP_GAP_PX if isinstance(nxt, tuple) else CONTROLS_HINT_KEY_WORD_GAP_PX)))
            after_keys = True
        elif isinstance(part, list):
            pieces.append((font.render(" ".join(part), True, color), CONTROLS_HINT_KEY_WORD_GAP_PX))
            after_keys = False
        else:
            pieces.append((font.render(part, True, color), CONTROLS_HINT_GROUP_GAP_PX if after_keys else CONTROLS_HINT_KEY_WORD_GAP_PX))
            after_keys = False
    if not pieces:
        return 0, 0
    width = sum(p.get_width() for p, _g in pieces) + sum(g for _p, g in pieces[:-1])
    height = max(p.get_height() for p, _g in pieces)
    if target is not None:
        cx = x - width // 2 if center else x
        for picture, after in pieces:
            target.blit(picture, (cx, center_y - picture.get_height() // 2))
            cx += picture.get_width() + after
    return width, height


def draw_key_hint_fitted(target, parts, x, center_y, font_name, font_px, color, max_w, center=True, min_px=MENU_MIN_FONT_PX):
    """draw_key_hint with the largest font (and keys to match) from font_px down to min_px whose line fits max_w; returns its (width, height)."""
    # WARNING: owner 2026-12-25 ("make sure all new stuff added is respecing our minimum text size for visibility on crt tvs"): no menu text under MENU_MIN_FONT_PX.
    min_px = max(int(min_px), MENU_MIN_FONT_PX)
    size = max(int(font_px), min_px)
    while True:
        font = _get_font(font_name, size, bold=True)
        if key_hint_size(parts, font, None)[0] <= max_w or size <= min_px:
            return draw_key_hint(target, parts, x, center_y, font, color, center=center)
        size -= 1


CONTROLS_SPLASH_TITLES = ("TV CONTROLS", "TV GUIDE", "MENU NAVIGATION", "GAME CHANNEL — KEYBOARD", "GAME CHANNEL — CONTROLLER",
                          "DVD PLAYER — KEYBOARD", "DVD PLAYER — CONTROLLER")
NUM_CONTROL_PAGES = len(CONTROLS_SPLASH_TITLES)


def render_controls_splash(surface, theme, db=None, app_state=None):
    """Render controls splash, its buttons and switches drawn from the menu pictures (menu_skin)."""
    with menu_skin.building():
        return _render_controls_splash_unskinned(surface, theme, db, app_state)


def _render_controls_splash_unskinned(surface, theme, db=None, app_state=None):
    import colorsys

    CANVAS_W, CANVAS_H = 1036, 680
    real_w, real_h = surface.get_size()
    canvas = pygame.Surface((CANVAS_W, CANVAS_H), pygame.SRCALPHA)
    # WARNING: F6: the footer buttons the mouse can point at and click, on the canvas; they are placed with it on the screen at the end.
    _splash_targets = []

    def _splash_target(rect, focus):
        _splash_targets.append({"rect": tuple(int(v) for v in rect), "state": {"controls_splash_focus": focus}, "enter": True, "hover": True, "modal": True})

    bg_hue = db.config.get("theme_bg_hue", 220) / 360.0 if db is not None else 220/360.0
    ui_hue = db.config.get("theme_ui_hue", 140) / 360.0 if db is not None else 140/360.0
    r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.9, 1.0)
    NEON_GREEN    = (int(r*255), int(g*255), int(b*255))
    r, g, b = colorsys.hsv_to_rgb(bg_hue, 0.6, 0.15)
    MIDNIGHT_NAVY = (int(r*255), int(g*255), int(b*255))
    TEXT_WHITE    = COLOR_TEXT_WHITE
    ARCADE_GOLD   = COLOR_ARCADE_GOLD
    DIM_GREY      = COLOR_MENU_DIM_GREY

    slider_val   = db.config.get("menu_opacity", 50) if db is not None else 50
    menu_opacity = int((slider_val / 100.0) * 255)

    bg_surf = pygame.Surface((CANVAS_W, CANVAS_H), pygame.SRCALPHA)
    bg_surf.fill(MIDNIGHT_NAVY + (menu_opacity,))
    canvas.blit(bg_surf, (0, 0))
    menu_skin.rect(canvas, NEON_GREEN, (0, 0, CANVAS_W, CANVAS_H), 3)

    f_title  = _get_font("Courier New", 44, bold=True)
    f_sect   = _get_font("Courier New", 32, bold=True)
    f_footer = _get_font("Courier New", 19, bold=True)

    if app_state is None:
        app_state = {}
    page  = app_state.get("controls_splash_page",  0)
    focus = app_state.get("controls_splash_focus", 1)

    tv_controls = [
        (("up", "down"),    "UP / DOWN",    "CHANNEL UP / CHANNEL DOWN"),
        (("left", "right"), "LEFT / RIGHT", "VOLUME DOWN / VOLUME UP"),
        (("n",),            "N",            "MUTE / UNMUTE"),
        (("m",),            "M",            "OPEN / CLOSE MAIN MENU"),
        (("c",),            "C",            "OPEN / CLOSE CONTROLS MENU"),
        (("esc", "enter"),  "ESC, ENTER",   "MINIMIZE / FULLSCREEN  (ESC, THEN ENTER)"),
        (None,              "NUMBER KEYS",  "TUNE STRAIGHT TO A CHANNEL"),
    ]
    guide_controls = [
        (("w", "s"), "W / S", "SCROLL CHANNELS UP / DOWN"),
        (("a", "d"), "A / D", "SCROLL TIME SLOTS LEFT / RIGHT"),
        (("enter",), "ENTER", "TUNE TO SELECTED CHANNEL"),
    ]
    menu_controls = [
        (("w", "s"), "W / S",  "NAVIGATE UP / DOWN"),
        (("a", "d"), "A / D",  "NAVIGATE LEFT / RIGHT"),
        (("enter",), "ENTER",  "SELECT / CONFIRM"),
        (("esc",),   "ESCAPE", "BACK / QUIT"),
        (None,       "MOUSE",  "FILE EXPLORER  (MOUSE ONLY)"),
    ]
    game_controls_kb = [
        (("wasd",),  "W / A / S / D", "NAVIGATE MENUS"),
        (("enter",), "ENTER",         "SELECT / CONFIRM"),
        (("esc",),   "ESCAPE",        "BACK / QUIT GAME"),
        (None,       "LAUNCHED GAMES", "PLAYING  (CONTROLLER ONLY)"),
    ]
    game_controls_pad = [
        (("pad_dpad",),               "D-PAD",          "NAVIGATE MENUS"),
        (("pad_a",),                  "A BUTTON",       "SELECT / CONFIRM"),
        (("pad_b",),                  "B BUTTON",       "BACK"),
        (("pad_start", "pad_select"), "START / SELECT", "QUIT GAME "),
    ]
    dvd_controls_kb = [
        (("play",),        ("ICON", "play"), "PLAY / PAUSE"),
        (("rewind",),      ("ICON", "rew"),  "TAP TO SKIP BACK  •  HOLD TO SEEK"),
        (("fastforward",), ("ICON", "ff"),   "TAP TO SKIP AHEAD  •  HOLD TO SEEK"),
        (("backspace",),   "BACKSPACE",      "RETURN TO MAIN MENU  (DVD OPTION)"),
        (("esc",),         "ESCAPE",         "QUIT DVD"),
        (("wasd",),        "W / A / S / D",  "NAVIGATION  (DISC MENUS, YES / NO)"),
        (("enter",),       "ENTER",          "CONFIRM YES / NO SELECTION"),
    ]
    dvd_controls_pad = [
        (("pad_x",),                  "X BUTTON",       "PLAY / PAUSE"),
        (None,                        "L1",             "TAP TO SKIP BACK  •  HOLD TO SEEK"),
        (None,                        "R1",             "TAP TO SKIP AHEAD  •  HOLD TO SEEK"),
        (("pad_dpad",),               "D-PAD",          "NAVIGATION  (DISC MENUS, YES / NO)"),
        (("pad_y",),                  "Y BUTTON",       "RETURN TO MAIN MENU  (DVD OPTION)"),
        (("pad_a",),                  "A BUTTON",       "SELECT"),
        (("pad_b",),                  "B BUTTON",       "BACK"),
        (("pad_start", "pad_select"), "START + SELECT", "QUIT DVD"),
    ]

    PAGES = [{"title": title, "rows": rows} for title, rows in zip(
        CONTROLS_SPLASH_TITLES,
        (tv_controls, guide_controls, menu_controls, game_controls_kb, game_controls_pad, dvd_controls_kb, dvd_controls_pad))]
    page = max(0, min(page, NUM_CONTROL_PAGES - 1))
    page_data = PAGES[page]

    margin  = 40
    ROW_KEY_GAP  = CONTROLS_ROW_KEY_GAP_PX
    COL_KEY_GAP  = CONTROLS_COL_KEY_GAP_PX
    COL_GAP      = CONTROLS_COL_GAP_PX

    BODY_SIZE = CONTROLS_BODY_FONT_PX
    f_body = _get_font("Courier New", BODY_SIZE, bold=True)
    f_sub  = _get_font("Courier New", BODY_SIZE + 9, bold=True)
    ROW_STEP = f_body.get_height() + 16
    SECT_H   = f_sect.get_height() + CONTROLS_SECTION_EXTRA_PX

    def _is_icon_key(k):
        return isinstance(k, tuple) and k[0] == "ICON"

    ICON_KEY_W = CONTROLS_ICON_KEY_W_PX

    def draw_icon(kind, x, y, h, color):
        cy = y + h // 2
        s = h * 0.34
        if kind == "play":
            pygame.draw.polygon(canvas, color, [
                (x, cy - s), (x, cy + s), (x + s * 1.7, cy),
            ])
        elif kind == "rew":
            pygame.draw.polygon(canvas, color, [
                (x + s * 1.1, cy - s), (x + s * 1.1, cy + s), (x, cy),
            ])
            pygame.draw.polygon(canvas, color, [
                (x + s * 2.6, cy - s), (x + s * 2.6, cy + s), (x + s * 1.5, cy),
            ])
        elif kind == "ff":
            pygame.draw.polygon(canvas, color, [
                (x, cy - s), (x, cy + s), (x + s * 1.1, cy),
            ])
            pygame.draw.polygon(canvas, color, [
                (x + s * 1.5, cy - s), (x + s * 1.5, cy + s), (x + s * 2.6, cy),
            ])

    def measure_rows(rows):
        key_w  = max(ICON_KEY_W if _is_icon_key(k) else f_body.size(k)[0] for k, _ in rows)
        desc_w = max(f_body.size(d)[0] for _, d in rows)
        return key_w, desc_w

    KEY_GAP = CONTROLS_KEY_GAP_PX

    def row_key_size(row, key_h):
        """(width, height) of a row's keys: its key pictures, or its text label when a picture is missing or the row has none."""
        keys, text_key, _desc = row
        size = control_keys_size(keys, key_h, KEY_GAP) if keys else None
        if size is not None:
            return size
        if _is_icon_key(text_key):
            return ICON_KEY_W, f_body.get_height()
        return f_body.size(text_key)[0], f_body.get_height()

    def rows_layout(rows, room_h):
        """The key height for a page and each row's key size, the key height made smaller only when the rows with at least CONTROLS_KEY_ROW_GAP_PX above, between and below them would not fit the room."""
        key_h = CONTROLS_KEY_H_PX
        while True:
            sizes = [row_key_size(row, key_h) for row in rows]
            total = sum(max(h, key_h) for _w, h in sizes)
            if total + CONTROLS_KEY_ROW_GAP_PX * (len(rows) + 1) <= room_h or key_h <= f_body.get_height():
                return key_h, sizes, total
            key_h -= 2

    def draw_rows_block(rows, top_y, room_h, gap=ROW_KEY_GAP):
        key_h, sizes, total = rows_layout(rows, room_h)
        key_w = max(w for w, _h in sizes)
        desc_w = max(f_body.size(d)[0] for _k, _t, d in rows)
        key_x = CANVAS_W // 2 - (key_w + gap + desc_w) // 2
        desc_x = key_x + key_w + gap
        # WARNING: the rows are spread evenly: the same space above the first row, between every two rows and below the last (owner 2026-11-04 03:53).
        even_gap = max(0.0, (room_h - total) / float(len(rows) + 1))
        yy = top_y + even_gap
        for (keys, text_key, desc_lbl), (w, h) in zip(rows, sizes):
            row_h = max(h, key_h)
            kx = key_x + (key_w - w) // 2
            ky = int(round(yy)) + (row_h - h) // 2
            if keys and control_keys_size(keys, key_h, KEY_GAP) is not None:
                draw_control_keys(canvas, keys, kx, ky, key_h, KEY_GAP)
            elif _is_icon_key(text_key):
                draw_icon(text_key[1], kx, ky, f_body.get_height(), ARCADE_GOLD)
            else:
                canvas.blit(f_body.render(text_key, True, ARCADE_GOLD), (kx, ky))
            canvas.blit(f_body.render(desc_lbl, True, TEXT_WHITE), (desc_x, int(round(yy)) + (row_h - f_body.get_height()) // 2))
            yy += row_h + even_gap
        return total

    def draw_sect_title_centered(text, y):
        lbl = f_sect.render(text, True, ARCADE_GOLD)
        canvas.blit(lbl, (CANVAS_W // 2 - lbl.get_width() // 2, y))
        uy = y + lbl.get_height() + 8
        uw = max(lbl.get_width() + 60, 260)
        ux = CANVAS_W // 2 - uw // 2
        pygame.draw.line(canvas, ARCADE_GOLD, (ux, uy), (ux + uw, uy), 1)
        return SECT_H

    def draw_footer(page_num):
        footer_y = CANVAS_H - 52
        pygame.draw.line(canvas, NEON_GREEN, (40, footer_y - 8), (CANVAS_W - 40, footer_y - 8), 1)
        draw_key_hint(canvas, [("a", "d"), "TO NAVIGATE", ("enter",), "TO SELECT", ("c",), ["OR"], ("esc",), "TO QUIT"], margin,
                      footer_y + 6 + f_footer.get_height() // 2, f_footer, TEXT_WHITE, key_h=CONTROLS_FOOTER_KEY_H_PX)

        if page_num == 0:
            lbl   = f_footer.render("  \u25ba  ", True, MIDNIGHT_NAVY)
            btn_w = lbl.get_width() + 8
            btn_h = lbl.get_height() + 4
            bx    = CANVAS_W - margin - btn_w
            by    = footer_y + 4
            _aa_rounded_rect(canvas, NEON_GREEN, (bx - 4, by, btn_w + 4, btn_h), border_radius=4)
            canvas.blit(lbl, (bx, by + 2))
            _splash_target((bx - 4, by, btn_w + 4, btn_h), 1)
        elif page_num == NUM_CONTROL_PAGES - 1:
            left_focused = (focus == 0)
            cl  = f_footer.render("  CLOSE  ", True, MIDNIGHT_NAVY if not left_focused else TEXT_WHITE)
            cw  = cl.get_width() + 8
            ch  = cl.get_height() + 4
            cx_ = CANVAS_W - margin - cw
            cy_ = footer_y + 4
            menu_skin.rect(canvas, NEON_GREEN if not left_focused else DIM_GREY,
                             (cx_ - 4, cy_, cw + 4, ch), border_radius=4)
            _splash_target((cx_ - 4, cy_, cw + 4, ch), 1)
            canvas.blit(cl, (cx_, cy_ + 2))
            ll  = f_footer.render("  \u25c4  ", True, MIDNIGHT_NAVY if left_focused else TEXT_WHITE)
            lw  = ll.get_width() + 8
            lh  = ll.get_height() + 4
            lx_ = cx_ - lw - 12
            ly_ = footer_y + 4
            menu_skin.rect(canvas, NEON_GREEN if left_focused else DIM_GREY,
                             (lx_ - 4, ly_, lw + 4, lh), border_radius=4)
            _splash_target((lx_ - 4, ly_, lw + 4, lh), 0)
            canvas.blit(ll, (lx_, ly_ + 2))
        else:
            left_focused  = (focus == 0)
            right_focused = not left_focused
            rl  = f_footer.render("  \u25ba  ", True, MIDNIGHT_NAVY if right_focused else TEXT_WHITE)
            rw  = rl.get_width() + 8
            rh  = rl.get_height() + 4
            rx_ = CANVAS_W - margin - rw
            ry_ = footer_y + 4
            menu_skin.rect(canvas, NEON_GREEN if right_focused else DIM_GREY,
                             (rx_ - 4, ry_, rw + 4, rh), border_radius=4)
            _splash_target((rx_ - 4, ry_, rw + 4, rh), 1)
            canvas.blit(rl, (rx_, ry_ + 2))
            ll  = f_footer.render("  \u25c4  ", True, MIDNIGHT_NAVY if left_focused else TEXT_WHITE)
            lw  = ll.get_width() + 8
            lh  = ll.get_height() + 4
            lx_ = rx_ - lw - 12
            ly_ = footer_y + 4
            menu_skin.rect(canvas, NEON_GREEN if left_focused else DIM_GREY,
                             (lx_ - 4, ly_, lw + 4, lh), border_radius=4)
            _splash_target((lx_ - 4, ly_, lw + 4, lh), 0)
            canvas.blit(ll, (lx_, ly_ + 2))

    title_lbl = f_title.render("CONTROLS MENU", True, ARCADE_GOLD)
    canvas.blit(title_lbl, (CANVAS_W//2 - title_lbl.get_width()//2, 15))
    title_bottom = 15 + title_lbl.get_height() + 4
    pygame.draw.line(canvas, NEON_GREEN, (40, title_bottom), (CANVAS_W - 40, title_bottom), 1)

    GAP_TITLE_SECTION = CONTROLS_TITLE_SECTION_GAP_PX
    SECTION_TITLE_Y = title_bottom + GAP_TITLE_SECTION

    GAP_SECTION_BODY = CONTROLS_SECTION_BODY_GAP_PX
    GAP_SUB_BODY = CONTROLS_SUB_BODY_GAP_PX

    if "rows" in page_data:
        rows = page_data["rows"]
        draw_sect_title_centered(page_data["title"], SECTION_TITLE_Y)
        # WARNING: these two lines must match the underline drawn by draw_sect_title_centered and the footer line drawn by draw_footer; the rows are centred between them.
        body_top = SECTION_TITLE_Y + f_sect.get_height() + 9
        body_bottom = CANVAS_H - 60
        draw_rows_block(rows, body_top, body_bottom - body_top)

    else:
        cols = page_data["cols"]
        p_col_gap     = page_data.get("col_gap", COL_GAP)
        p_col_key_gap = page_data.get("col_key_gap", COL_KEY_GAP)
        col_metrics = []
        for label, rows in cols:
            key_w, desc_w = measure_rows(rows)
            sub_lbl_w = f_sub.size(label)[0]
            col_w = max(key_w + p_col_key_gap + desc_w, sub_lbl_w)
            col_metrics.append((label, rows, key_w, col_w))
        total_cols_w = sum(cw for *_, cw in col_metrics) + p_col_gap * (len(col_metrics) - 1)

        sub_h = f_sub.get_height() + 14 + GAP_SUB_BODY

        th = draw_sect_title_centered(page_data["title"], SECTION_TITLE_Y)
        sub_y = SECTION_TITLE_Y + th + GAP_SECTION_BODY
        cx = CANVAS_W // 2 - total_cols_w // 2
        for label, rows, key_w, col_w in col_metrics:
            sub_lbl = f_sub.render(label, True, ARCADE_GOLD)
            canvas.blit(sub_lbl, (cx + col_w // 2 - sub_lbl.get_width() // 2, sub_y))
            yy = sub_y + sub_h
            for key_lbl, desc_lbl in rows:
                canvas.blit(f_body.render(key_lbl,  True, ARCADE_GOLD), (cx, yy))
                canvas.blit(f_body.render(desc_lbl, True, TEXT_WHITE),  (cx + key_w + p_col_key_gap, yy))
                yy += ROW_STEP
            cx += col_w + p_col_gap

    draw_footer(page)

    dest_x, dest_y, dest_w, dest_h = menu_panel_rect(real_w, real_h, db)

    if dest_w == CANVAS_W and dest_h == CANVAS_H:
        surface.blit(canvas, (dest_x, dest_y))
    else:
        scaled = smoothscale_keep_solid(canvas, (dest_w, dest_h))
        surface.blit(scaled, (dest_x, dest_y))
    _mouse_add_menu(_splash_targets, surface, (dest_x, dest_y), canvas_scale(dest_w, CANVAS_W, dest_h, CANVAS_H))


# ============================================================================
# SECTION: TV guide: frame cache, locking & async rendering
# ============================================================================


_guide_frame_cache = {"key": None, "canvas": None, "preview_bounds": None, "clock_box": None, "title_scroll": None, "serial": 0}
_guide_scaled_cache = {"key": None, "surf": None}

# WARNING: the fallback numbers below must match GUIDE_ROW_CACHE_TTL_S, GUIDE_ROW_CACHE_MAX in performance_governor.py; they are used only when that module fails to import.
_GUIDE_ROW_CACHE_TTL_S = performance_governor.GUIDE_ROW_CACHE_TTL_S if performance_governor is not None else 20.0
_GUIDE_ROW_CACHE_MAX = performance_governor.GUIDE_ROW_CACHE_MAX if performance_governor is not None else 24
_guide_row_cache = {}
_guide_row_cache_state = {"gen": 0}
_GUIDE_ROW_WARN_GAP_SECONDS = performance_governor.GUIDE_ROW_WARN_GAP_SECONDS if performance_governor is not None else 2.0
_guide_row_warned = {"at": -1e9}


def _guide_row_off_screen_text(selected, allowed, row_offset, num_rows, row_height, start_y, h):
    """Says in words why the highlighted guide row is not on screen, or None when it is drawn where the window says it should be."""
    # WARNING: owner 2026-11-15: scrolling down in the big guide sends the highlight one row too far, then it catches up
    if selected not in allowed:
        return "the highlighted channel %s is not among the %d active guide rows" % (selected, len(allowed))
    index = allowed.index(selected)
    if index < row_offset or index >= row_offset + num_rows:
        return "the highlight is on row %d of %d but the window shows rows %d to %d (%d rows, offset %d)" % (
            index, len(allowed), row_offset, row_offset + num_rows - 1, num_rows, row_offset)
    bottom = start_y + (index - row_offset + 1) * row_height
    if bottom > h + 5:
        return "the highlighted row (%d of %d, window row %d of %d) would end at y=%d, below the screen height %d (row height %d, grid starts at y=%d)" % (
            index, len(allowed), index - row_offset + 1, num_rows, bottom, h, row_height, start_y)
    return None




class _TrackedLock:
    """threading.Lock wrapper that records its holder and when it took the lock."""
    def __init__(self, name):
        self._lock = threading.Lock()
        self._name = name
        self._holder = None
        self._held_since = None

    def __enter__(self):
        self._lock.acquire()
        self._holder = threading.current_thread().name
        self._held_since = time.monotonic()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._holder = None
        self._held_since = None
        self._lock.release()
        return False

    def held_by_another_thread(self):
        return self._holder is not None and self._holder != threading.current_thread().name

    def describe(self):
        if self._holder is None:
            return f"{self._name}: free"
        held_for = time.monotonic() - self._held_since
        return f"{self._name}: held by {self._holder} for {held_for:.2f}s"


_guide_build_lock = _TrackedLock("_guide_build_lock")
_guide_cache_lock = threading.Lock()

_guide_row_stops_cache = {}

_guide_row_seen = {}


def _guide_spot_clock(abs_seconds):
    """A spot's start (seconds from today's midnight) as HH:MM:SS, for the [GUIDE ROW] lines."""
    try:
        _s = int(round(float(abs_seconds)))
    except (TypeError, ValueError) as _caught:
        _log_swallowed("_guide_spot_clock: _s = int(round(float(abs_seconds)))", _caught)
        return "?"
    _day, _s = divmod(_s, 86400)
    return ("%02d:%02d:%02d" % (_s // 3600, (_s % 3600) // 60, _s % 60)) + ("+%dd" % _day if _day else "")


_guide_overlap_seen = {}


def _guide_cell_words(cell):
    """One guide cell as 'title start-end (block)' for the [GUIDE ROW] overlap line."""
    _show, _start, _end, _block = cell
    if isinstance(_show, dict):
        _title = "COMMERCIAL BREAK" if _show.get("is_commercial") else os.path.basename(str(_show.get("path") or "?"))
    else:
        _title = os.path.basename(str(_show))
    # WARNING: owner logs 2026-12-01 (send_logs9): two clock times joined by a dash were taken for a network card's address and hidden by the log cleaner; they are written apart.
    return "%s from %s to %s%s" % (_title, _guide_spot_clock(_start), _guide_spot_clock(_end), (" (%s)" % _block) if _block else " (from the hub)")


def _note_guide_overlap(ch_str, earlier, later):
    """Writes one [GUIDE ROW] line the first time a row draws two cells that cover the same time (the double highlight), naming both cells and where each came from."""
    try:
        _sig = (round(float(earlier[1])), round(float(later[1])))
        if _guide_overlap_seen.get(ch_str) == _sig:
            return
        _guide_overlap_seen[ch_str] = _sig
        log.warning("[GUIDE ROW] ch%s draws two cells over the same time; only the first is highlighted: %s and %s",
                    ch_str, _guide_cell_words(earlier), _guide_cell_words(later))
    except Exception as _swallowed_error:
        _log_swallowed("_note_guide_overlap: naming two cells that cover the same time", _swallowed_error)


def _note_guide_row(ch_str, time_idx, window_start, num_cols, stops, how):
    """Writes one [GUIDE ROW] line when a row comes up with different spots than it had in the same time window, naming where each version came from (the saved picture of the row and its age, or a fresh draw and what it was drawn from); a row drawn the same again writes nothing."""
    # WARNING: owner 2026-11-30 (send_logs109: "its changing full blocks to a bunch of small blocks"): this only writes what happened; it changes nothing that is drawn.
    try:
        _sig = tuple(round(float(_s.get("abs", 0) or 0)) for _s in (stops or []))
        # WARNING: owner 2026-12-25 (send_logs96: spots came twice at one time, 04:43:31 twice, and which one moved between two draws of the same guide table version): each spot is written with its kind (show, break, offair, col), so the next logs say what the second one at a time is.
        _kinds = tuple(str(_s.get("kind") or (_s.get("key") or ("?",))[0]) for _s in (stops or []))
        _now = time.monotonic()
        _prev = _guide_row_seen.get(ch_str)
        _guide_row_seen[ch_str] = {"time_idx": time_idx, "sig": _sig, "kinds": _kinds, "how": how, "at": _now}
        if _prev is None or _prev["time_idx"] != time_idx or _prev["sig"] == _sig:
            return
        _shown = 12
        _prev_kinds = _prev.get("kinds") or ("?",) * len(_prev["sig"])
        log.warning("[GUIDE ROW] ch%s came up with different spots in the same window (%s to %s): %d spot(s) -> %d; before: %s, %.1f s ago; now: %s; guide table version now %s; spots before %s%s, now %s%s",
                    ch_str, _guide_spot_clock(window_start), _guide_spot_clock(window_start + num_cols * 1800),
                    len(_prev["sig"]), len(_sig), _prev["how"], _now - _prev["at"], how, guide_table.version(),
                    ", ".join("%s %s" % (_guide_spot_clock(_a), _k) for _a, _k in list(zip(_prev["sig"], _prev_kinds))[:_shown]), " ..." if len(_prev["sig"]) > _shown else "",
                    ", ".join("%s %s" % (_guide_spot_clock(_a), _k) for _a, _k in list(zip(_sig, _kinds))[:_shown]), " ..." if len(_sig) > _shown else "")
    except Exception as _row_note_err:
        log.warning("[GUIDE ROW] ch%s: the row's spots could not be compared with the last draw: %s", ch_str, _row_note_err)


def invalidate_guide_cache():
    """Force the next guide render to do a real rebuild instead of serving a stale cached frame/row-stops."""
    with _guide_cache_lock:
        _guide_frame_cache["key"] = None
        _guide_frame_cache["canvas"] = None
        _guide_frame_cache["preview_bounds"] = None
        _guide_frame_cache["clock_box"] = None
        _guide_frame_cache["title_scroll"] = None
        _guide_row_cache_state["gen"] += 1
    _guide_scaled_cache["key"] = None
    _guide_scaled_cache["surf"] = None
    _guide_row_cache.clear()
    _guide_row_stops_cache.clear()


def get_cached_row_stops(ch_str, expected_time_idx=None):
    """Return the cached (blocks, stops) for ch_str if built for the active time window, else None."""
    entry = _guide_row_stops_cache.get(str(ch_str).zfill(2))
    if entry is None:
        return None
    if expected_time_idx is not None and entry.get("time_idx") != expected_time_idx:
        return None
    return entry["blocks"], entry["stops"]

def _clean_show_title(raw_title):
    """Return the guide display title via media.clean_video_display_title()."""
    return media.clean_video_display_title(raw_title)


def _compute_guide_cache_key(app_state, db, real_w, real_h, tx, ty, tw, th):
    aspect_mode = "4:3" if _guide_aspect_is_4_3(db) else "16:9"
    _now = broadcast_clock.now().replace(tzinfo=None)
    _now_bucket = (_now.hour * 2) + (1 if _now.minute >= 30 else 0)
    return (
        aspect_mode, real_w, real_h, tx, ty, tw, th,
        app_state.get("selected_guide_channel"),
        app_state.get("guide_col_pos"),
        app_state.get("guide_row_offset"),
        app_state.get("selected_guide_time_idx"),
        app_state.get("guide_selected_abs_time"),
        db.config.get("theme_bg_hue") if db is not None else None,
        db.config.get("theme_ui_hue") if db is not None else None,
        app_state.get("guide_refresh_token", 0),
        repr(sorted((app_state.get("guide_channel_stamps") or {}).items())),
        _now.date(),
        _now_bucket,
        guide_table.version(),
        # WARNING: owner 2026-12-18 ("audit our menus"): a row the guide works out itself reads the channel on, what it and the highlighted channel play (only its file and mode: the place in it moves every frame) and when each channel came on air.
        app_state.get("current_channel"),
        _guide_live_key(app_state.get("live_now_playing")),
        _guide_live_key(app_state.get("guide_preview_live_state")),
        _safe_state_hash(db.config.get("guide_onair_since")) if db is not None else None,
    )


def _guide_live_key(state):
    """(channel, file, mode) of a now-playing record, for the guide's cache key."""
    if not isinstance(state, dict):
        return None
    return state.get("channel"), state.get("file"), state.get("mode")


def _guide_target_geometry(surface, target_rect):
    real_w, real_h = surface.get_size()
    if target_rect is not None:
        tx, ty, tw, th = target_rect.x, target_rect.y, target_rect.width, target_rect.height
    else:
        tx, ty, tw, th = 0, 0, real_w, real_h
    return real_w, real_h, tx, ty, tw, th


def _build_and_cache_guide_frame(surface, app_state, db, theme, target_rect=None):
    """Rebuild the guide from media.build_block_timeline for every visible row and cache the frame."""
    real_w, real_h, tx, ty, tw, th = _guide_target_geometry(surface, target_rect)

    with _guide_build_lock:
        is_4_3 = _guide_aspect_is_4_3(db)
        cache_key = _compute_guide_cache_key(app_state, db, real_w, real_h, tx, ty, tw, th)

        with _guide_cache_lock:
            cached = _guide_frame_cache
            if cached["key"] == cache_key and cached["canvas"] is not None:

                return cache_key, cached["canvas"], cached["preview_bounds"]

        _guide_hub_future_unread[0] = False
        _render_tv_guide_impl(surface, app_state, db, theme, target_rect=target_rect, present=False)
        design_canvas = _guide_canvas_43 if is_4_3 else _guide_canvas
        canvas_copy = design_canvas.copy()
        preview_bounds = app_state.get("guide_preview_bounds")
        clock_box = app_state.get("_guide_clock_box")
        title_scroll = app_state.get("_guide_title_scroll")

        with _guide_cache_lock:
            # WARNING: a frame drawn without the hub's future rows is shown but kept under no key, so the next build draws it again with them.
            _guide_frame_cache["key"] = None if _guide_hub_future_unread[0] else cache_key
            _guide_frame_cache["canvas"] = canvas_copy
            _guide_frame_cache["preview_bounds"] = preview_bounds
            _guide_frame_cache["clock_box"] = clock_box
            _guide_frame_cache["title_scroll"] = title_scroll
            _guide_frame_cache["serial"] += 1

    return cache_key, canvas_copy, preview_bounds


def _guide_clock_texts(clock_box):
    """Return the (clock, date) strings the guide clock box shows right now."""
    now_dt = broadcast_clock.now().replace(tzinfo=None)
    # WARNING: owner 2026-12-25: neither guide's clock shows seconds.
    clock_txt = now_dt.strftime("%I:%M %p")
    if clock_box["is_4_3"]:
        # WARNING: owner 2026-12-25: the Big Text clock leaves out the year so the top row's text can be larger.
        date_txt = now_dt.strftime('%m/%d')
    else:
        # WARNING: owner 2026-12-25: the Regular clock leaves out the year too, so it fits its cell at the on-screen minimum.
        date_txt = f"{now_dt.strftime('%a').upper()} {now_dt.strftime('%m/%d')}"
    return clock_txt, date_txt


def _draw_guide_clock_overlay(canvas, clock_box, texts=None):
    """Repaint the live clock and date box on a cached guide canvas."""
    if canvas is None or not clock_box:
        return
    clock_txt, date_txt = texts if texts is not None else _guide_clock_texts(clock_box)

    font = clock_box["font"]
    lbl_clock = font.render(clock_txt, True, clock_box["text_color"])
    lbl_date = font.render(date_txt, True, clock_box["text_color"])

    bx, by, bw, bh = clock_box["rect"]
    menu_skin.rect(canvas, clock_box["bg_color"], (bx, by, bw, bh))
    menu_skin.rect(canvas, clock_box["border_color"], (bx, by, bw, bh), 1)

    # WARNING: owner 2026-12-25: the guide clocks' text grew; a fixed 8 px gap left the date and time touching, so the gap is one space of the clock's own font.
    pair_gap = font.size(" ")[0]
    pair_total_w = lbl_date.get_width() + pair_gap + lbl_clock.get_width()
    pair_left_x = bx + (bw - pair_total_w) // 2
    pair_y = by + (bh - lbl_clock.get_height()) // 2

    canvas.blit(lbl_date, (pair_left_x, pair_y))
    canvas.blit(lbl_clock, (pair_left_x + lbl_date.get_width() + pair_gap, pair_y))


def _note_guide_title_scroll(app_state, label, rect, bg_color, v_off):
    """Remember the highlighted guide title that is too long for its cell, so every shown frame can slide it along without rebuilding the guide."""
    app_state["_guide_title_scroll"] = {"label": label, "rect": rect, "bg_color": bg_color, "v_off": v_off}


def _guide_title_scroll_offset(title_scroll):
    """Return how many pixels the highlighted long title is shifted left right now, in steps of the guide scroll rate, or None when no title scrolls."""
    if not title_scroll:
        return None
    _box_w = title_scroll["rect"][2]
    scroll_range = title_scroll["label"].get_width() - _box_w
    if scroll_range <= 0:
        return None
    # WARNING: the fallback numbers below must match GUIDE_TITLE_SCROLL_PX_PER_MS and GUIDE_TITLE_SCROLL_STEPS_PER_SECOND in performance_governor.py; they are used only when that module fails to import.
    _px_per_ms = performance_governor.GUIDE_TITLE_SCROLL_PX_PER_MS if performance_governor is not None else 0.04
    _steps = performance_governor.GUIDE_TITLE_SCROLL_STEPS_PER_SECOND if performance_governor is not None else 20
    _ticks = pygame.time.get_ticks()
    _step_ms = 1000.0 / max(1, int(_steps))
    _ticks = int(_ticks // _step_ms * _step_ms)
    offset_x = int((_ticks * _px_per_ms) % (scroll_range + 60))
    return min(offset_x, scroll_range)


def _draw_guide_title_scroll(canvas, title_scroll, offset_x):
    """Repaint the highlighted long title on a cached guide canvas at its current scroll position."""
    if canvas is None or not title_scroll or offset_x is None:
        return
    bx, by, bw, bh = title_scroll["rect"]
    menu_skin.rect(canvas, title_scroll["bg_color"], (bx, by + 1, bw, bh - 2))
    text_sub = pygame.Surface((bw, bh), pygame.SRCALPHA)
    text_sub.blit(title_scroll["label"], (-offset_x, title_scroll["v_off"]))
    canvas.blit(text_sub, (bx, by))


def render_tv_guide_async(surface, app_state, db, theme, target_rect=None):
    """Non-blocking guide render for the main per-frame draw path. Returns True when the guide was drawn on the surface this frame and False when it was not (the background build still holds the guide's picture back), so the caller never leaves the preview window alone on the old picture."""
    real_w, real_h, tx, ty, tw, th = _guide_target_geometry(surface, target_rect)

    with _guide_cache_lock:
        cached = _guide_frame_cache
        _canvas = cached["canvas"]
        _preview_bounds = cached["preview_bounds"]
        _clock_box = cached["clock_box"]
        _title_scroll = cached.get("title_scroll")
        _serial = cached["serial"]

    if _canvas is None and _guide_build_lock.held_by_another_thread():
        # WARNING: owner 2026-11-15 (kids PC: the guide would not open and the app stopped responding): the screen thread never waits for the guide build the background thread is already running (it held the lock for over 60 s on a slow share); the guide draws when that build finishes.
        return False
    if _canvas is None:
        _, _canvas, _preview_bounds = _build_and_cache_guide_frame(
            surface, app_state, db, theme, target_rect=target_rect)
        with _guide_cache_lock:
            _clock_box = _guide_frame_cache["clock_box"]
            _title_scroll = _guide_frame_cache.get("title_scroll")
            _serial = _guide_frame_cache["serial"]

    if tw > 0 and th > 0 and _canvas.get_width() > 0 and _canvas.get_height() > 0:
        _clock_texts = _guide_clock_texts(_clock_box) if _clock_box else None
        _scroll_x = _guide_title_scroll_offset(_title_scroll)
        _scaled_key = (_serial, _clock_texts, _scroll_x, tw, th)
        _scaled = _guide_scaled_cache["surf"]
        if _scaled is None or _guide_scaled_cache["key"] != _scaled_key:
            _draw_guide_clock_overlay(_canvas, _clock_box, _clock_texts)
            _draw_guide_title_scroll(_canvas, _title_scroll, _scroll_x)
            _scaled = pygame.transform.smoothscale(_canvas, (tw, th))
            _guide_scaled_cache["surf"] = _scaled
            _guide_scaled_cache["key"] = _scaled_key
        surface.blit(_scaled, (tx, ty))
        _drawn = True
    else:
        _drawn = False
    if _preview_bounds is not None:
        app_state["guide_preview_bounds"] = _preview_bounds
    return _drawn


def guide_preload_tick(scratch_surface, app_state, db, theme, target_rect=None):
    """One iteration of background guide preloading."""
    # WARNING: call only from a daemon thread, never from the main render loop.
    if db is None:
        return
    _build_and_cache_guide_frame(scratch_surface, app_state, db, theme, target_rect=target_rect)


# ============================================================================
# SECTION: TV guide: render implementation
# ============================================================================


def _render_tv_guide_impl(surface, app_state, db, theme, target_rect=None, present=True):
    import os
    import datetime
    import math

    real_surface = surface
    real_w, real_h = real_surface.get_size()
    is_4_3 = _guide_aspect_is_4_3(db)

    # ========================================================================
    # SECTION: Canvas & layout setup
    # ========================================================================

    num_rows = GUIDE_VISIBLE_ROWS_4_3 if is_4_3 else GUIDE_VISIBLE_ROWS_16_9
    _layout_w = GUIDE_DESIGN_W_4_3 if is_4_3 else GUIDE_DESIGN_W
    _layout_target = (int(target_rect.width), int(target_rect.height)) if target_rect is not None else (real_w, real_h)
    w, h, num_cols = guide_canvas_layout(db, _layout_target)
    last_col = num_cols - 1
    viewport_seconds = num_cols * 1800
    surface = _get_guide_canvas_43((w, h)) if is_4_3 else _get_guide_canvas((w, h))
    # WARNING: not pure black; (0,0,0) is the game-overlay transparency key.
    surface.fill(COLOR_SCREEN_BLACK)
    app_state["_guide_title_scroll"] = None
    
    import colorsys
    bg_hue = db.config.get("theme_bg_hue", 220) / 360.0 if db is not None else 220/360.0
    ui_hue = db.config.get("theme_ui_hue", 140) / 360.0 if db is not None else 140/360.0
    r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.9, 1.0)
    MINT_GREEN = (int(r * 255), int(g * 255), int(b * 255))
    r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.9, 0.55)
    HIGHLIGHT_BG = (int(r * 255), int(g * 255), int(b * 255))
    r, g, b = colorsys.hsv_to_rgb(bg_hue, 0.6, 0.15)
    UNSELECTED_BLUE = (int(r * 255), int(g * 255), int(b * 255))
    r, g, b = colorsys.hsv_to_rgb(bg_hue, 0.7, 0.08)
    DARKER_TIME_BLUE = (int(r * 255), int(g * 255), int(b * 255))
    CYAN_GRID = COLOR_TEXT_WHITE
    TEXT_WHITE = COLOR_TEXT_WHITE
    
    col_width = w // (num_cols + 1)

    _HDR_FONT_PX_16_9 = GUIDE_HDR_FONT_PX
    _CLOCK_FONT_PX_16_9 = GUIDE_CLOCK_FONT_PX

    _MIN_GUIDE_FONT_PX = GUIDE_MIN_FONT_PX
    _guide_scale_y = (real_h / h) if h else 1.0
    # WARNING: owner 2026-12-25: both layouts keep the 17 px minimum on screen; the Regular one used to shrink to about 11 px on a 720-line screen.
    if 0 < _guide_scale_y < 1.0:
        _min_font_pt = max(_MIN_GUIDE_FONT_PX, int(math.ceil(_MIN_GUIDE_FONT_PX / _guide_scale_y)))
    else:
        _min_font_pt = _MIN_GUIDE_FONT_PX

    if is_4_3:
        _CLOCK_FONT_PX_4_3, _HDR_FONT_PX_4_3 = _guide_43_header_font_px(col_width, _min_font_pt)
    else:
        _HDR_FONT_PX_16_9 = max(_HDR_FONT_PX_16_9, _min_font_pt)
        _CLOCK_FONT_PX_16_9 = max(_CLOCK_FONT_PX_16_9, _min_font_pt)
        _HDR_FONT_PX_4_3 = _HDR_FONT_PX_16_9
        _CLOCK_FONT_PX_4_3 = _CLOCK_FONT_PX_16_9

    font_hdr = _get_font("Courier New", _HDR_FONT_PX_4_3 if is_4_3 else _HDR_FONT_PX_16_9, bold=True)
    font_row_lg = _get_font("Courier New", max(17, _min_font_pt), bold=True)
    font_clock = _get_font("Courier New", _CLOCK_FONT_PX_4_3 if is_4_3 else _CLOCK_FONT_PX_16_9, bold=True)

    if is_4_3:
        # WARNING: owner 2026-12-25: the show titles are a little smaller than before (twice the minimum) so the top time row can be larger.
        font_row_lg = _get_font("Courier New", max(_min_font_pt, round(_min_font_pt * GUIDE_43_ROW_FONT_TO_MIN_RATIO)), bold=True)
        font_ch_num = _get_font("Courier New", max(13, int(_min_font_pt * 1.35)), bold=True)
    else:
        font_ch_num = font_row_lg

    _pw_ratio = (900.0 / 1920.0) if is_4_3 else (800.0 / 1920.0)
    # WARNING: the preview is sized from the layout's own width, not the canvas's: a wider canvas shows more half hours, not a bigger preview.
    _base_pw = int(_layout_w * _pw_ratio)
    _base_ph = int(_base_pw * (9.0 / 16.0))

    _hdr_text_h = max(font_hdr.get_height(), font_clock.get_height())
    header_height = max(32, _hdr_text_h + 14)

    _header_growth = header_height - 32
    ph = _base_ph - _header_growth
    pw = int(ph * (16.0 / 9.0))
    px = (w - pw) // 2
    py = 15
    app_state["guide_preview_bounds"] = (px, py, pw, ph)

    grid_top_y = py + ph + 10

    menu_skin.rect(surface, UNSELECTED_BLUE, (0, grid_top_y, w, h - grid_top_y))
    
    now_dt = broadcast_clock.now().replace(tzinfo=None)
    # WARNING: owner 2026-12-25: neither guide's clock shows seconds.
    clock_txt = now_dt.strftime("%I:%M %p")
    if is_4_3:
        # WARNING: owner 2026-12-25: the Big Text clock leaves out the year so the top row's text can be larger.
        date_txt = now_dt.strftime('%m/%d')
    else:
        # WARNING: owner 2026-12-25: the Regular clock leaves out the year too, so it fits its cell at the on-screen minimum.
        date_txt = f"{now_dt.strftime('%a').upper()} {now_dt.strftime('%m/%d')}"
    lbl_clock = font_clock.render(clock_txt, True, MINT_GREEN)
    lbl_date = font_clock.render(date_txt, True, MINT_GREEN)

    menu_skin.rect(surface, DARKER_TIME_BLUE, (0, grid_top_y, col_width, header_height))
    menu_skin.rect(surface, CYAN_GRID, (0, grid_top_y, col_width, header_height), 1)

    # WARNING: owner 2026-12-25: the gap must match _draw_guide_clock_overlay's, one space of the clock's font.
    pair_gap = font_clock.size(" ")[0]
    pair_total_w = lbl_date.get_width() + pair_gap + lbl_clock.get_width()
    pair_left_x = (col_width - pair_total_w) // 2
    pair_y = grid_top_y + (header_height - lbl_clock.get_height()) // 2

    surface.blit(lbl_date, (pair_left_x, pair_y))
    surface.blit(lbl_clock, (pair_left_x + lbl_date.get_width() + pair_gap, pair_y))

    app_state["_guide_clock_box"] = {
        "rect": (0, grid_top_y, col_width, header_height),
        "bg_color": DARKER_TIME_BLUE,
        "border_color": CYAN_GRID,
        "text_color": MINT_GREEN,
        "font": font_clock,
        "is_4_3": is_4_3,
    }

    system_live_c_idx = (now_dt.hour * 2) + (1 if now_dt.minute >= 30 else 0)
    user_shift = guide_time_shift(app_state)
    time_idx = clamp_guide_time_idx(system_live_c_idx + user_shift, num_cols)
    viewport_start_seconds = time_idx * 1800

    # ========================================================================
    # SECTION: Time header row
    # ========================================================================

    for col in range(num_cols):
        c_idx = time_idx + col
        hr = (c_idx // 2) % 24
        mn = "00" if (c_idx % 2 == 0) else "30"
        ampm = "AM" if hr < 12 else "PM"
        hr_12 = hr if (0 < hr <= 12) else (12 if hr == 0 or hr == 12 else hr - 12)

        _day_offset = c_idx // 48
        _day_date = now_dt.date() + datetime.timedelta(days=_day_offset)
        hdr_txt = f"{_day_date.strftime('%a').upper()} {hr_12:02d}:{mn} {ampm}"
        h_lbl = font_hdr.render(hdr_txt, True, MINT_GREEN)
        cell_x = col_width + (col * col_width)
        
        current_block_w = (w - cell_x) if col == last_col else col_width

        _is_now_col = (c_idx == system_live_c_idx)
        _hdr_bg = HIGHLIGHT_BG if _is_now_col else DARKER_TIME_BLUE
        _hdr_txt_col = (0, 0, 0) if _is_now_col else MINT_GREEN
        if _is_now_col:
            h_lbl = font_hdr.render(hdr_txt, True, _hdr_txt_col)

        menu_skin.rect(surface, _hdr_bg, (cell_x, grid_top_y, current_block_w, header_height))
        menu_skin.rect(surface, CYAN_GRID, (cell_x, grid_top_y, current_block_w, header_height), 1)
        
        hdr_lbl_x = cell_x + (current_block_w // 2 - h_lbl.get_width() // 2)
        hdr_lbl_y = grid_top_y + (header_height // 2 - h_lbl.get_height() // 2)
        surface.blit(h_lbl, (hdr_lbl_x, hdr_lbl_y))
        
        if _is_now_col:
            menu_skin.rect(surface, MINT_GREEN, (cell_x, grid_top_y, current_block_w, header_height), 2)
        
    menu_skin.rect(surface, CYAN_GRID, (0, grid_top_y, col_width, header_height), 1)

    # ========================================================================
    # SECTION: Visible channel selection
    # ========================================================================

    allowed_channels = menu_nav.guide_rows(db.channels_db)
            
    row_offset = app_state.get("guide_row_offset", 0)
    # WARNING: owner 2026-11-15: the highlighted row is always inside the window; a scroll that was reset while the highlight stayed (leaving the guide) is put right here before anything is drawn, so no frame shows the highlight below the grid.
    _sel_ch_now = str(app_state.get("selected_guide_channel", "05")).zfill(2)
    if _sel_ch_now in allowed_channels and num_rows > 0:
        _sel_idx_now = allowed_channels.index(_sel_ch_now)
        if _sel_idx_now < row_offset:
            row_offset = _sel_idx_now
        elif _sel_idx_now >= row_offset + num_rows:
            row_offset = _sel_idx_now - (num_rows - 1)
        if row_offset != app_state.get("guide_row_offset", 0):
            app_state["guide_row_offset"] = row_offset
    visible_channels = allowed_channels[row_offset:row_offset + num_rows]
    
    start_y = grid_top_y + header_height
    row_height = (h - start_y) // num_rows
    _sel_text = _guide_row_off_screen_text(str(app_state.get("selected_guide_channel", "05")).zfill(2), allowed_channels, row_offset, num_rows, row_height, start_y, h)
    if _sel_text and time.monotonic() - _guide_row_warned["at"] >= _GUIDE_ROW_WARN_GAP_SECONDS:
        _guide_row_warned["at"] = time.monotonic()
        log.warning("[GUIDE ROW] %s; layout=%s, screen=%dx%d", _sel_text, "4:3 (big)" if is_4_3 else "16:9", real_w, real_h)
    
    viewport_start_seconds = time_idx * 1800

    _guide_target_abs = app_state.get("guide_selected_abs_time")
    if _guide_target_abs is None:
        _guide_target_abs = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
    else:
        # WARNING: a show's start can move a fraction of a second between two drawings; the highlight time is nudged forward by that much so a start that drifted just past it still holds the highlight instead of handing it to the cell on its left.
        _guide_target_abs = _guide_target_abs + _GUIDE_HIGHLIGHT_NUDGE_SECONDS

    # ========================================================================
    # SECTION: Channel rows (selected row drawn first)
    # ========================================================================

    _row_start_y_map = {
        str(visible_channels[_ri]).zfill(2): start_y + _ri * row_height
        for _ri in range(len(visible_channels))
    }
    _sel_guide_ch = str(app_state.get("selected_guide_channel", "05")).zfill(2)
    _guide_proc_order = sorted(
        range(len(visible_channels)),
        key=lambda _i: (0 if str(visible_channels[_i]).zfill(2) == _sel_guide_ch else 1, _i)
    )
    _row_cache_now = time.monotonic()
    _row_cache_gen = _guide_row_cache_state["gen"]
    # WARNING: owner 2026-12-22: the TV Guide Options switches, read once per drawing; they are in the row cache key, so turning one on or off draws every row again.
    _guide_title_opts = {k: menu_nav.tv_guide_option_on(db.config if db is not None else None, k) for k in menu_nav.TV_GUIDE_OPTION_DEFAULTS}
    _row_cache_base = (
        is_4_3, real_w, real_h, w, h, col_width, row_height, num_cols, time_idx, tuple(sorted(_guide_title_opts.items())),
        now_dt.date(), (now_dt.hour * 2) + (1 if now_dt.minute >= 30 else 0),
        app_state.get("guide_refresh_token", 0),
        repr(sorted((app_state.get("guide_channel_stamps") or {}).items())),
        db.config.get("theme_bg_hue"), db.config.get("theme_ui_hue"),
    )

    def _row_cache_store(cache_key, y, blocks, stops):
        if y < 0 or y + row_height > h or _row_cache_gen != _guide_row_cache_state["gen"]:
            return
        strip = surface.subsurface((0, y, w, row_height)).copy()
        while len(_guide_row_cache) >= _GUIDE_ROW_CACHE_MAX:
            _guide_row_cache.pop(next(iter(_guide_row_cache)), None)
        _guide_row_cache.pop(cache_key, None)
        _guide_row_cache[cache_key] = {
            "strip": strip, "blocks": list(blocks), "stops": list(stops),
            "gen": _row_cache_gen, "ts": _row_cache_now, "table_version": guide_table.version(),
        }

    for _pi in _guide_proc_order:
        ch_num = visible_channels[_pi]
        start_y = _row_start_y_map.get(str(ch_num).zfill(2), grid_top_y + header_height)
        if start_y + row_height > h + 5:
            continue

        ch_str = str(ch_num).zfill(2)
        ch_info = db.channels_db.get(ch_str, {})
        is_highlighted_row = (ch_str == str(app_state["selected_guide_channel"]).zfill(2))

        _row_cache_key = None
        if not is_highlighted_row:
            _row_viz_admitted = (bool(_guide_visualizer_admitted(ch_info, app_state, db))
                                 if ch_info.get("is_visualizer", False) else None)
            _row_cache_key = _row_cache_base + (ch_str, str(ch_info.get("name")), repr(ch_info.get("playback_anchor")), _row_viz_admitted)
            _row_hit = _guide_row_cache.get(_row_cache_key)
            if (_row_hit is not None and _row_hit["gen"] == _row_cache_gen
                    and _row_cache_now - _row_hit["ts"] < _GUIDE_ROW_CACHE_TTL_S):
                surface.blit(_row_hit["strip"], (0, start_y))
                _guide_row_stops_cache[ch_str] = {
                    "blocks": list(_row_hit["blocks"]),
                    "stops": list(_row_hit["stops"]),
                    "ts": time.time(),
                    "time_idx": time_idx,
                }
                _note_guide_row(ch_str, time_idx, viewport_start_seconds, num_cols, _row_hit["stops"],
                                "the saved picture of the row, made %.1f s before (guide table version %s then)"
                                % (_row_cache_now - _row_hit["ts"], _row_hit.get("table_version")))
                continue
        
        menu_skin.rect(surface, UNSELECTED_BLUE, (0, start_y, col_width, row_height))
        menu_skin.rect(surface, CYAN_GRID, (0, start_y, col_width, row_height), 1)
        
        display_station_name = str(ch_info.get("name", f"STATION {ch_str}")).upper()
        
        dynamic_font_size = max(13, int(row_height * 0.32))
        dynamic_font_size = max(dynamic_font_size, _min_font_pt)
        font_row_sm = _get_font("Courier New", dynamic_font_size, bold=True)
        
        lbl_ch_top = font_ch_num.render(f"CH {ch_str}", True, MINT_GREEN)
        lbl_ch_bot = font_row_sm.render(display_station_name, True, MINT_GREEN)
        
        top_x = (col_width // 2) - (lbl_ch_top.get_width() // 2)
        bot_x = (col_width // 2) - (lbl_ch_bot.get_width() // 2)
        
        line_gap = max(2, int(row_height * 0.08))
        total_text_height = lbl_ch_top.get_height() + lbl_ch_bot.get_height() + line_gap
        center_y = start_y + (row_height // 2) - (total_text_height // 2)
        
        surface.blit(lbl_ch_top, (top_x, center_y))
        surface.blit(lbl_ch_bot, (bot_x, center_y + lbl_ch_top.get_height() + line_gap))
        
        current_row_blocks_list = []
        current_row_stops_list = []
        
        if ch_info.get("is_visualizer", False):
            s_list = _guide_visualizer_admitted(ch_info, app_state, db)
            for col in range(num_cols):
                _viz_block_abs = viewport_start_seconds + col * 1800
                current_row_blocks_list.append(col)
                current_row_stops_list.append({"col": col, "abs": _viz_block_abs, "key": ("col", round(_viz_block_abs))})
                is_selected_cell = (is_highlighted_row and
                                     _viz_block_abs <= _guide_target_abs < _viz_block_abs + 1800)
                cell_bg = HIGHLIGHT_BG if is_selected_cell else UNSELECTED_BLUE
                cell_txt_col = (0, 0, 0) if is_selected_cell else TEXT_WHITE
                
                cell_x = col_width + (col * col_width)
                if cell_x >= w:
                    continue
                    
                current_cell_w = (w - cell_x) if col == last_col else col_width
                
                menu_skin.rect(surface, cell_bg, (cell_x, start_y, current_cell_w, row_height))
                menu_skin.rect(surface, CYAN_GRID, (cell_x, start_y, current_cell_w, row_height), 1)
                
                txt_label = "PLAYING MUSIC" if s_list else "OFF-AIR"
                
                if cell_x + 8 < w:
                    max_txt_w = current_cell_w - 15
                    if max_txt_w > 5:
                        if is_selected_cell:
                            full_lbl = font_row_lg.render(txt_label, True, cell_txt_col)
                            v_off = row_height // 2 - full_lbl.get_height() // 2
                            if full_lbl.get_width() > max_txt_w:
                                scroll_range = full_lbl.get_width() - max_txt_w
                                offset_x = int((pygame.time.get_ticks() * 0.04) % (scroll_range + 60))
                                if offset_x > scroll_range: offset_x = scroll_range
                                
                                text_sub = pygame.Surface((max_txt_w, row_height), pygame.SRCALPHA)
                                text_sub.blit(full_lbl, (-offset_x, v_off))
                                surface.blit(text_sub, (cell_x + 6, start_y))
                                _note_guide_title_scroll(app_state, full_lbl, (cell_x + 6, start_y, max_txt_w, row_height), cell_bg, v_off)
                            else:
                                cell_text_x = cell_x + (current_cell_w // 2 - full_lbl.get_width() // 2)
                                surface.blit(full_lbl, (cell_text_x, start_y + v_off))
                        else:
                            max_chars = max(3, max_txt_w // 10)
                            if max_txt_w >= 15:
                                truncated_label = txt_label[:max_chars]
                                if len(truncated_label) < len(txt_label) and max_chars > 3:
                                    truncated_label = truncated_label[:-1] + "."
                                lbl_cell = font_row_lg.render(truncated_label, True, cell_txt_col)
                                while lbl_cell.get_width() > max_txt_w and len(truncated_label) > 1:
                                    truncated_label = truncated_label[:-1]
                                    lbl_cell = font_row_lg.render(truncated_label, True, cell_txt_col)
                                cell_text_x = cell_x + (current_cell_w // 2 - lbl_cell.get_width() // 2)
                                cell_text_x = max(cell_x + 2, cell_text_x)
                                surface.blit(lbl_cell, (cell_text_x, start_y + (row_height // 2 - lbl_cell.get_height() // 2)))
                
            import time as _time
            _guide_row_stops_cache[ch_str] = {
                "blocks": list(current_row_blocks_list),
                "stops": list(current_row_stops_list),
                "ts": _time.time(),
                "time_idx": time_idx,
            }
            _note_guide_row(ch_str, time_idx, viewport_start_seconds, num_cols, current_row_stops_list, "drawn fresh (Visualizer)")
            if _row_cache_key is not None:
                _row_cache_store(_row_cache_key, start_y, current_row_blocks_list, current_row_stops_list)
            if is_highlighted_row:
                app_state["guide_current_row_blocks"] = current_row_blocks_list
                app_state["guide_current_row_stops"] = current_row_stops_list
                if app_state.get("_guide_stops_only_probe"):
                    return
        else:
            last_drawn_pixel_x = col_width
            has_rendered_any_video = False
            _row_selected_drawn = False
            _row_prev_cell = None
            
            _is_six_block_guide = (not ch_info.get("is_visualizer", False)
                                   and ch_info.get("scheduling_mode", "random_slots") != "marathon"
                                   and ch_info.get("block_mode", "full_day") == "six_block")
            
            viewport_adjusted_start = viewport_start_seconds
            viewport_adjusted_end = viewport_adjusted_start + viewport_seconds
            
            _is_full_day_guide = (not ch_info.get("is_visualizer", False)
                                  and ch_info.get("scheduling_mode", "random_slots") != "marathon"
                                  and ch_info.get("block_mode", "full_day") == "full_day")

            _fd_anchor_secs = None
            _seg_yesterday = now_dt - datetime.timedelta(days=1)
            if _is_full_day_guide:
                _fd_pl = ch_info.get("playback_log", {})
                _fd_key = f"{now_dt.year}_{now_dt.timetuple().tm_yday}_Full Day"
                _fd_a = _fd_pl.get("block_anchors", {}).get(_fd_key)
                if _fd_a is not None:
                    try:
                        _fd_anchor_secs = int(_fd_a) + int(_fd_pl.get("sched_cycle_boundary", 0) or 0)
                    except (TypeError, ValueError) as _swallowed_error:
                        _log_swallowed("_render_tv_guide_impl: _fd_anchor_secs = int(_fd_a) + int(_fd_pl.get('sched_cycle_boundary...", _swallowed_error)
                        _fd_anchor_secs = None

            _seg_anchor_delta = {}
            _seg_has_anchor = set()
            if not _is_full_day_guide and not ch_info.get("is_visualizer", False) \
                    and ch_info.get("scheduling_mode", "random_slots") != "marathon":
                _seg_pl = ch_info.get("playback_log", {})
                _seg_anchors = _seg_pl.get("block_anchors", {})
                _seg_cycle = 0
                try:
                    _seg_cycle = int(_seg_pl.get("sched_cycle_boundary", 0) or 0)
                except (TypeError, ValueError) as _swallowed_error:
                    _log_swallowed("_render_tv_guide_impl: _seg_cycle = int(_seg_pl.get('sched_cycle_boundary', 0) or 0)", _swallowed_error)
                    _seg_cycle = 0
                if _is_six_block_guide:
                    _seg_nominal = {_n: _s * 3600 for (_n, _s, _e) in media.SIX_HOUR_BLOCKS}
                else:
                    _seg_nominal = {"Morning": 4 * 3600, "Evening": 12 * 3600, "Night": 20 * 3600}
                _seg_yday = now_dt.timetuple().tm_yday
                for _bn, _nom in _seg_nominal.items():
                    _av = _seg_anchors.get(f"{now_dt.year}_{_seg_yday}_{_bn}")
                    if (_av is None
                            and not _is_six_block_guide
                            and _bn == "Night"
                            and now_dt.hour < 4):
                        _av = _seg_anchors.get(
                            f"{_seg_yesterday.year}_"
                            f"{_seg_yesterday.timetuple().tm_yday}_Night"
                        )
                    if _av is None:
                        continue
                    _seg_has_anchor.add(_bn)
                    try:
                        _seg_anchor_delta[_bn] = (int(_av) + _seg_cycle) - _nom
                    except (TypeError, ValueError) as _swallowed_error:
                        _log_swallowed("_render_tv_guide_impl: _seg_anchor_delta[_bn] = int(_av) + _seg_cycle - _nom", _swallowed_error)
                        pass

            def get_block_for_hour(hour):
                if _is_full_day_guide:
                    return "Full Day", hour * 3600
                if _is_six_block_guide:
                    _bn, _bs, _be = media.SIX_HOUR_BLOCKS[hour // 4]
                    return _bn, (hour - _bs) * 3600
                if 4 <= hour < 12:
                    return "Morning", (hour - 4) * 3600
                elif 12 <= hour < 20:
                    return "Evening", (hour - 12) * 3600
                else:  
                    if hour >= 20:
                        return "Night", (hour - 20) * 3600
                    else:  
                        return "Night", (hour + 4) * 3600  
                        
            def _guide_block_seed_offset(bn):
                _m = {"Morning": 100, "Evening": 200, "Night": 300, "Full Day": 500}
                for _i, _n in enumerate(media.SIX_HOUR_BLOCK_NAMES):
                    _m[_n] = 600 + _i * 100
                return _m.get(bn, 400)

            def _build_commercial_tracks():
                commercials_enabled = ch_info.get("commercials_enabled", False)
                commercial_items = ch_info.get("schedules", {}).get("Commercials", [])
                if not commercials_enabled or not commercial_items:
                    return []
                return media.build_commercial_tracks(
                    commercial_items,
                    lambda _p: _guide_path_exists(_p, app_state),
                )

            def get_block_content(block_name, _override_sp=None):
                schedules = ch_info.get("schedules", {})
                folder_items = schedules.get(block_name, [])
                if not folder_items:
                    return [], {}

                _start_seed = lambda _info, _offset: "%s:%d" % (
                    _info.get("playback_log", {}).get(
                        "intro_seed",
                        _info.get("playback_log", {}).get("start_number", 0),
                    ),
                    int(_offset),
                )
                _lineup, _lineup_block = media.read_block_lineup(
                    ch_str, ch_info, block_name, now_dt,
                    lambda _p: _guide_path_exists(_p, app_state), _start_seed,
                    peek_only=True,
                )
                return _lineup, _lineup_block

            def get_block_timeline(block_name, _override_sp=None):
                block_content, _new_sp = get_block_content(block_name, _override_sp)
                if not block_content:
                    return [], 0, _new_sp
                block_offset = _guide_block_seed_offset(block_name)
                day_seed = now_dt.year * 1000 + now_dt.timetuple().tm_yday + int(ch_str) + block_offset
                commercial_placement = ch_info.get("commercial_placement", "interrupt_half_hour")
                _pair_thresh_min = ch_info.get("pair_threshold_minutes", 15)
                interrupt_floor_seconds = (_pair_thresh_min if _pair_thresh_min > 0 else 15) * 60
                _fade_in, _fade_out = media.bumper_tracks_for_channel(ch_info)
                _tl, _tc, _ = media.build_block_timeline(
                    block_content, _build_commercial_tracks(), commercial_placement, day_seed,
                    interrupt_floor_seconds=interrupt_floor_seconds,
                    commercial_state=ch_info.get("playback_log", {}).get("commercial_pos"),
                    fade_in_tracks=_fade_in, fade_out_tracks=_fade_out,
                    pair_shorts=_pair_thresh_min > 0,
                )
                return _tl, _tc, _new_sp

            def get_marathon_content():
                folder_items = ch_info.get("schedules", {}).get("Marathon", [])
                _marathon_seed = ch_info.get("playback_log", {}).get(
                    "intro_seed",
                    ch_info.get("playback_log", {}).get("start_number", 0),
                )
                ordered = media.build_ordered_tracks(folder_items, "marathon", "%s:marathon" % _marathon_seed,
                                                     show_order=ch_info.get("playback_log", {}).get("marathon_show_order"))
                if not ordered:
                    return []
                _mara_cached_durs = ch_info.get("playback_log", {}).get("marathon_cached_durations", {})
                if _mara_cached_durs:
                    ordered = [
                        {**t, "duration": _mara_cached_durs[t["path"]]}
                        if t.get("path") in _mara_cached_durs and _mara_cached_durs[t["path"]] > 0
                        else t
                        for t in ordered
                    ]
                return ordered

            _is_marathon = (not ch_info.get("is_visualizer", False)
                            and ch_info.get("scheduling_mode", "random_slots") == "marathon")

            _holiday_forced_guide = media.holiday_forced_key_for_channel(db.config, ch_str) if db is not None else ""

            def _get_holiday_key_guide(d):
                return media.holiday_key_for_date(d, _holiday_forced_guide, now_dt.date())

            _holiday_key_guide = (None if ch_info.get("is_visualizer", False)
                                   else _get_holiday_key_guide(now_dt.date()))
            _holiday_entries_guide = (
                ch_info.get("holiday_schedules", {}).get(_holiday_key_guide, [])
                if _holiday_key_guide else []
            )
            _is_holiday_guide = bool(_holiday_entries_guide) and not _is_marathon

            viewport_start_hour = viewport_adjusted_start // 3600
            viewport_end_hour = (viewport_adjusted_end - 1) // 3600
            
            # WARNING: the guide cache key must include the live schedule contents, or a fresh retro_config.json would paint the previous run's programs.
            _guide_schedule_signature = tuple(
                repr(_entry) for _entry in (
                    list(_holiday_entries_guide) if _is_holiday_guide else list(
                        _item
                        for _block_items in (ch_info.get("schedules", {}) or {}).values()
                        for _item in (_block_items if isinstance(_block_items, (list, tuple)) else [])
                    )
                )
            )
            # WARNING: owner 2026-11-23: the guide reads its 7 days from the table the GuideTable thread prepares from the hub; it works a row out itself only for a channel whose table is not built yet (the first moments after boot).
            _tl_key = None
            _tl_hit = _guide_table_entries(ch_str, now_dt, viewport_adjusted_start, viewport_adjusted_end)
            _from_table = _tl_hit is not None
            if _tl_hit is None:
                _tl_key = (ch_str, now_dt.year, now_dt.timetuple().tm_yday, viewport_start_seconds,
                           app_state.get("guide_refresh_token", 0),
                           (app_state.get("guide_channel_stamps") or {}).get(ch_str, 0),
                           _guide_schedule_signature,
                           tuple(ch_info.get(_opt) for _opt in ("scheduling_mode", "block_mode", "pair_threshold_minutes", "commercials_enabled",
                                                                "commercial_placement", "active", "marathon_anchor_epoch")),
                           _guide_hub_past_signature(ch_str, now_dt),
                           _guide_hub_future_signature(ch_str, now_dt))
                _tl_hit = _guide_timeline_cache.get(_tl_key)
                if _tl_hit is not None:
                    _cached_sources_ok = True
                    for _cached_row in _tl_hit:
                        _cached_entry = _cached_row[0] if isinstance(_cached_row, tuple) else _cached_row
                        if (isinstance(_cached_entry, dict)
                                and not _cached_entry.get("is_commercial")
                                and _cached_entry.get("path")
                                and not _guide_path_exists(_cached_entry["path"], app_state)):
                            _cached_sources_ok = False
                            break
                    if not _cached_sources_ok:
                        _tl_hit = None
            # WARNING: the cached timeline must never be edited in place; the anchor and live-preview passes below rewrite entries and would move every later render of this row.
            timeline_entries = list(_tl_hit) if _tl_hit is not None else []
            _block_overflow_end = {}
            if _is_six_block_guide:
                _sbn = media.SIX_HOUR_BLOCK_NAMES
                _next_block_map = {_sbn[i]: _sbn[(i + 1) % len(_sbn)] for i in range(len(_sbn))}
            else:
                _next_block_map = {"Morning": "Evening", "Evening": "Night", "Night": "Morning", "Full Day": "Full Day"}


            if _tl_hit is None and _is_holiday_guide:
                _h_log = ch_info.get("holiday_playback_log", {}).get(_holiday_key_guide, {})
                _h_raw_tracks, _h_initial_sp = media.read_holiday_lineup(
                    ch_str, ch_info, _holiday_key_guide, now_dt,
                    lambda _p: _guide_path_exists(_p, app_state),
                    show_pos=_h_log.get("show_pos", {}),
                    fixed_show_order=_h_log.get("show_order"),
                )

                if _h_raw_tracks:
                    _h_pair_thresh_min = ch_info.get("pair_threshold_minutes", 15)
                    _h_interrupt_floor = (_h_pair_thresh_min if _h_pair_thresh_min > 0 else 15) * 60
                    _h_day_seed = (now_dt.year * 1000 + now_dt.timetuple().tm_yday + int(ch_str)
                                   + 9000 + (sum(ord(c) for c in _holiday_key_guide) % 1000))
                    _h_commercial_placement = ch_info.get("commercial_placement", "interrupt_half_hour")

                    def _get_holiday_content(_override_sp=None, _seed_bump=0):
                        _sp_copy = dict(_override_sp if _override_sp is not None
                                        else _h_log.get("show_pos", {}))
                        _fixed_order = None if _override_sp is not None else _h_log.get("show_order")
                        return media.read_holiday_lineup(
                            ch_str, ch_info, _holiday_key_guide, now_dt,
                            lambda _p: _guide_path_exists(_p, app_state),
                            show_pos=_sp_copy, fixed_show_order=_fixed_order,
                            seed_bump=_seed_bump,
                        )

                    def _get_holiday_timeline(_override_sp=None, _seed_bump=0):
                        _content, _new_sp = _get_holiday_content(_override_sp, _seed_bump)
                        if not _content:
                            return [], 0, _new_sp
                        _tl, _tc, _ = media.build_block_timeline(
                            _content, _build_commercial_tracks(), _h_commercial_placement,
                            _h_day_seed + _seed_bump, interrupt_floor_seconds=_h_interrupt_floor,
                            commercial_state=_h_log.get("commercial_pos"),
                            pair_shorts=int(ch_info.get("pair_threshold_minutes", 15) or 0) > 0,
                        )
                        return _tl, _tc, _new_sp

                    _h_block_key = f"{now_dt.year}_{now_dt.timetuple().tm_yday}_Holiday_{_holiday_key_guide}"
                    _h_anchors = ch_info.get("playback_log", {}).get("block_anchors", {})
                    _h_block_start = _h_anchors.get(_h_block_key)
                    if _h_block_start is None:
                        _h_now_secs = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
                        _h_block_start = (int(_h_now_secs) // 1800) * 1800

                    _win_lo = viewport_adjusted_start
                    _win_hi = viewport_adjusted_end + 3600

                    _h_cycle_start_secs = _h_block_start
                    _h_sp = None
                    _h_seed_bump = 0
                    _h_guard = 0
                    while _h_cycle_start_secs < _win_hi and _h_guard < 10000:
                        _h_tl, _h_total, _h_next_sp = _get_holiday_timeline(_h_sp, _h_seed_bump)
                        if not _h_tl or _h_total <= 0:
                            break
                        for entry in _h_tl:
                            _s_start = _h_cycle_start_secs + entry["start_time"]
                            _s_end = _s_start + entry["duration"]
                            if _s_end > _win_lo and _s_start < _win_hi:
                                timeline_entries.append((entry, _s_start, _s_end, "Holiday"))
                            _h_guard += 1
                        _h_cycle_start_secs += _h_total
                        _h_sp = _h_next_sp
                        _h_seed_bump += 1
            elif _tl_hit is None and _is_marathon:
                marathon_content = get_marathon_content()
                commercial_placement = ch_info.get("commercial_placement", "interrupt_half_hour")
                _pair_thresh_min = ch_info.get("pair_threshold_minutes", 15)
                _interrupt_floor = (_pair_thresh_min if _pair_thresh_min > 0 else 15) * 60
                m_timeline, m_total, _ = media.build_block_timeline(
                    marathon_content, _build_commercial_tracks(), commercial_placement,
                    day_seed=0, interrupt_floor_seconds=_interrupt_floor,
                    commercial_state=ch_info.get("playback_log", {}).get("marathon_commercial_pos"),
                    pair_shorts=_pair_thresh_min > 0,
                ) if marathon_content else ([], 0, None)
                if m_total > 0:
                    view_start_epoch = (now_dt.toordinal() * 86400
                                        + (system_live_c_idx + user_shift) * 1800)
                    anchor = ch_info.get("marathon_anchor_epoch")
                    if not anchor:
                        _cs0 = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
                        anchor = now_dt.toordinal() * 86400 + (_cs0 // 1800) * 1800
                    win_lo = view_start_epoch
                    win_hi = view_start_epoch + viewport_seconds + 3600
                    off = (win_lo - anchor) % m_total
                    cycle_start_epoch = win_lo - off
                    _guard = 0
                    while cycle_start_epoch < win_hi and _guard < 10000:
                        for entry in m_timeline:
                            _seg_dur = entry["duration"]
                            s_start = cycle_start_epoch + entry["start_time"]
                            s_end = s_start + _seg_dur
                            if s_end > win_lo and s_start < win_hi:
                                timeline_entries.append((
                                    entry,
                                    viewport_adjusted_start + (s_start - view_start_epoch),
                                    viewport_adjusted_start + (s_end   - view_start_epoch),
                                    "Marathon"))
                            _guard += 1
                            if s_end >= win_hi:
                                break
                        cycle_start_epoch += m_total
            elif _tl_hit is None:
              _NIGHT_SECS_BEFORE_MIDNIGHT = 86400 - 20 * 3600

              def _walk_block_overflow(block_name, block_abs_start, block_abs_end, seg_delta=0):
                  _tl, _total, _ = get_block_timeline(block_name)
                  if not _tl or _total <= 0:
                      return None
                  if block_name == "Night" and block_abs_start == seg_delta:
                      abs_pos = -_NIGHT_SECS_BEFORE_MIDNIGHT + seg_delta
                  elif block_name in _seg_has_anchor:
                      abs_pos = block_abs_start
                  else:
                      abs_pos = max(block_abs_start,
                                     _block_overflow_end.get(block_name, block_abs_start))
                  _guard = 0
                  while abs_pos < block_abs_end and _guard < 10000:
                      cycle_start = abs_pos
                      _kept_tl, _kept_total, _crossing_end = media.guide_cycle_through_block_end(
                          _tl, _total, cycle_start, block_abs_end)
                      if _crossing_end is not None:
                          return _crossing_end
                      _guard += len(_kept_tl) + 1
                      abs_pos = cycle_start + _total
                  return None

              if not _is_full_day_guide:
                  if _is_six_block_guide:
                      _sb = media.SIX_HOUR_BLOCKS
                      _overflow_ring = [
                          (_sb[i][0], _sb[i][1] * 3600, _sb[i][2] * 3600,
                           _sb[(i + 1) % len(_sb)][0])
                          for i in range(len(_sb))
                      ]
                  else:
                      _overflow_ring = [
                          ("Night",   0,           4 * 3600,            "Morning"),
                          ("Morning", 4 * 3600,    12 * 3600,           "Evening"),
                          ("Evening", 12 * 3600,   20 * 3600,           "Night"),
                      ]
                  for _bname, _bstart, _bend, _nb in _overflow_ring:
                      _bd = _seg_anchor_delta.get(_bname, 0)
                      _overflow_end = _walk_block_overflow(_bname, _bstart + _bd, _bend, _bd)
                      if _overflow_end is not None:
                          _block_overflow_end[_nb] = max(
                              _block_overflow_end.get(_nb, 0), _overflow_end)

              for hour in range(viewport_start_hour - 1, viewport_end_hour + 1):
                hour_mod = hour % 24
                block_name, _ = get_block_for_hour(hour_mod)
                
                _seg_d = _seg_anchor_delta.get(block_name, 0)
                if _is_six_block_guide:
                    _sbw = next((b for b in media.SIX_HOUR_BLOCKS if b[0] == block_name), None)
                    if _sbw is None:
                        continue
                    block_abs_start = _sbw[1] * 3600 + _seg_d
                    block_abs_end = _sbw[2] * 3600
                elif block_name == "Morning":
                    block_abs_start = 4 * 3600 + _seg_d
                    block_abs_end = 12 * 3600
                elif block_name == "Evening":
                    block_abs_start = 12 * 3600 + _seg_d
                    block_abs_end = 20 * 3600
                elif block_name == "Full Day":
                    if _fd_anchor_secs is not None:
                        block_abs_start = _fd_anchor_secs
                        block_abs_end = 24 * 3600
                    else:
                        block_abs_start = 0
                        block_abs_end = 24 * 3600
                else:  
                    if hour_mod >= 20:
                        block_abs_start = 20 * 3600 + _seg_d
                        block_abs_end = 24 * 3600 + 4 * 3600
                    else:  
                        block_abs_start = 0 + _seg_d
                        block_abs_end = 4 * 3600
                
                block_already_rendered = any(
                    e[3] == block_name and e[0] is not None
                    and e[2] > block_abs_start and e[1] < block_abs_end
                    for e in timeline_entries
                )
                if block_already_rendered:
                    continue

                block_timeline, total_content, _guide_cycle_sp = get_block_timeline(block_name)
                if not block_timeline or total_content <= 0:
                    continue
                
                if block_name == "Night" and block_abs_start == _seg_d:
                    _night_secs_before_midnight = 86400 - 20 * 3600
                    abs_pos = -_night_secs_before_midnight + _seg_d
                elif block_name in _seg_has_anchor:
                    abs_pos = block_abs_start
                else:
                    abs_pos = max(block_abs_start,
                                  _block_overflow_end.get(block_name, block_abs_start))
                
                while abs_pos < block_abs_end and abs_pos < viewport_adjusted_end + 3600:
                    # WARNING: loop_start_pos guards against an endless loop; every pass must advance abs_pos.
                    loop_start_pos = abs_pos
                    cycle_start = abs_pos
                    hit_block_boundary = False
                    _cycle_tl, _cycle_total, _crossing_end = media.guide_cycle_through_block_end(
                        block_timeline, total_content, cycle_start, block_abs_end)
                    if _crossing_end is not None:
                        _nb = _next_block_map.get(block_name)
                        if _nb is not None:
                            _block_overflow_end[_nb] = max(
                                _block_overflow_end.get(_nb, 0), _crossing_end)
                    for entry in _cycle_tl:
                        entry_abs_start = cycle_start + entry["start_time"]
                        entry_abs_end = entry_abs_start + entry["duration"]

                        timeline_entries.append((entry, entry_abs_start, entry_abs_end, block_name))

                        if entry_abs_end >= viewport_adjusted_end + 3600:
                            abs_pos = entry_abs_end
                            break
                    else:
                        if _crossing_end is not None:
                            hit_block_boundary = True
                            abs_pos = _crossing_end
                        else:
                            abs_pos = cycle_start + total_content
                        if _crossing_end is None and abs_pos < block_abs_end:
                            _next_tl, _next_tc, _guide_cycle_sp = get_block_timeline(
                                block_name, _override_sp=_guide_cycle_sp)
                            if _next_tl and _next_tc > 0:
                                block_timeline = _next_tl
                                total_content  = _next_tc

                    if hit_block_boundary:
                        break
                    
                    if abs_pos <= loop_start_pos:
                        break
                    
                    if abs_pos < block_abs_end:
                        continue
                    else:
                        break

              if _tl_hit is None and _is_full_day_guide:
                  _DAY_SPAN = 86400
                  _base_day_start = _fd_anchor_secs if _fd_anchor_secs is not None else 0
                  _base_day_end = _DAY_SPAN
                  _base_day_entries = [
                      (_e, _es, _ee, _eb) for _e, _es, _ee, _eb in timeline_entries
                      if _e is not None
                  ]
                  _base_overflow = max(0, _block_overflow_end.get("Full Day", _base_day_end) - _base_day_end)
                  _real_day_len = max(1, _base_day_end + _base_overflow - _base_day_start)
                  _guide_span_end = min(viewport_adjusted_end + 3600,
                                         GUIDE_TOTAL_HALF_HOURS * 1800)
                  _day_start = _base_day_end + _base_overflow
                  _day_num = 2
                  while _day_start < _guide_span_end and _day_num <= 7:
                      _shift = _day_start - _base_day_start
                      _shifted = []
                      for _e, _es, _ee, _eb in _base_day_entries:
                          _ns, _ne = _es + _shift, _ee + _shift
                          if _ne > viewport_adjusted_start and _ns < _guide_span_end:
                              _shifted.append((_e, _ns, _ne, _eb))
                      timeline_entries = timeline_entries + _shifted
                      _day_start += _real_day_len
                      _day_num += 1

            _future_unread = False
            if _tl_hit is None:
                _future_cells = _guide_hub_future_cells(ch_str, now_dt, viewport_adjusted_start, viewport_adjusted_end)
                _future_unread = _future_cells is None
                timeline_entries = _guide_splice_aired(
                    timeline_entries,
                    _guide_aired_rows_in_view(_future_cells or [], viewport_adjusted_start, viewport_adjusted_end))
            if _tl_hit is None and not _is_holiday_guide:
                timeline_entries = _guide_splice_aired(
                    timeline_entries,
                    _guide_aired_rows_in_view(
                        _guide_hub_aired_cells(ch_str, now_dt, viewport_adjusted_start, viewport_adjusted_end),
                        viewport_adjusted_start, viewport_adjusted_end))

            if _tl_hit is None:
                timeline_entries = _guide_drop_overlaps(_guide_merge_cells(timeline_entries))
                # WARNING: owner log 2026-11-23: a row drawn while the hub's future could not be read shows the guide's own future (OFF AIR past what it knows); it is drawn this once and never kept, so the next build reads the hub's rows.
                if not _future_unread and _tl_key is not None:
                    if len(_guide_timeline_cache) > 80:
                        _guide_timeline_cache.clear()
                    _guide_timeline_cache[_tl_key] = list(timeline_entries)

            _anchor = {} if ch_info.get("is_visualizer", False) else ch_info.get("playback_anchor", {})
            _ch_snaps_grid = bool(
                ch_info.get("commercials_enabled", False)
                and ch_info.get("commercial_placement", "interrupt_half_hour")
                    in ("interrupt_half_hour", "end_of_show"))
            _anchor_file = _anchor.get("file") if isinstance(_anchor, dict) else None
            _anchor_is_commercial = (isinstance(_anchor, dict)
                                     and _anchor.get("mode") == "Commercial")
            # WARNING: owner 2026-12-11 ("fix the tv guide"; send_logs7: ch07's next show moved between 19:59:46, 20:00:00 and 21:00:00 as the highlight moved, the guide table unchanged at version 3): a row from the guide's table already holds the hub's airing row at the times the clock planned; the anchor and live passes below set the show on air's end from its file's length, rounded up to the half hour, and moved every later cell, so they run only on a row the guide worked out itself.
            if _anchor_file and not _from_table and media._cached_path_exists(str(_anchor_file)) and not _anchor_is_commercial:
                _now_secs = (
                    now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
                    + now_dt.microsecond / 1_000_000.0
                )
                _wall_start = _anchor.get("wall_start", 0)
                _seek_off = _anchor.get("seek_offset", 0)
                _a_dur = _anchor.get("duration", 1800)
                if db is not None:
                    _probed_real_dur, _probed_kind = media.read_track_duration(_anchor_file, 0)
                    if _probed_kind == media.DURATION_MEASURED and _probed_real_dur and _probed_real_dur > _a_dur:
                        _a_dur = _probed_real_dur
                _elapsed = _now_secs - _wall_start
                if _elapsed < 0:
                    _elapsed += 86400
                _slot_start_seek_a = _anchor.get("slot_start_seek", 0)
                _seek_into_slot_a  = _seek_off - _slot_start_seek_a
                if (_a_dur - _seek_into_slot_a - _elapsed) > 0:
                    _a_start_abs_seg = _wall_start - _seek_into_slot_a
                    _a_end_abs = _a_start_abs_seg + _a_dur
                    while _a_start_abs_seg < _now_secs - 43200:
                        _a_start_abs_seg += 86400
                        _a_end_abs       += 86400
                    while _a_start_abs_seg > _now_secs + 43200:
                        _a_start_abs_seg -= 86400
                        _a_end_abs       -= 86400
                    for _idx in range(len(timeline_entries)):
                        _e, _es, _ee, _eb = timeline_entries[_idx]
                        if _e is None:
                            continue
                        _covers_now = (_es <= _now_secs < _ee) or (_es <= _now_secs + 86400 < _ee)
                        if not _covers_now:
                            continue
                        _now_is_wrong_title = not _guide_entry_airs_file(_e, _anchor_file)
                        _multi_parts = _guide_entry_parts(_e)
                        if len(_multi_parts) > 1 and not _now_is_wrong_title:
                            _want_a = os.path.normcase(os.path.normpath(str(_anchor_file)))
                            _before = 0.0
                            for _pp, _pd in _multi_parts:
                                if _pp == _want_a:
                                    break
                                _before += float(_pd or 0)
                            _a_start_abs = _a_start_abs_seg - _before
                            _shift = _a_start_abs - _es
                            _tail_start = _ee + _shift
                            if _ch_snaps_grid and (_tail_start % 1800) != 0:
                                _tail_start = ((_tail_start // 1800) + 1) * 1800
                            timeline_entries[_idx] = (_e, _a_start_abs, _tail_start, _anchor.get("block", _eb))
                            _cursor = _tail_start
                            _j = _idx + 1
                            while _j < len(timeline_entries):
                                _ne, _nes, _nee, _neb = timeline_entries[_j]
                                _seg_len = max(0, _nee - _nes)
                                timeline_entries[_j] = (_ne, _cursor, _cursor + _seg_len, _neb)
                                _cursor += _seg_len
                                _j += 1
                            break
                        if _now_is_wrong_title:
                            _now_entry = {
                                "path": _anchor_file, "duration": _a_dur,
                                "is_commercial": (_anchor.get("mode") == "Commercial"),
                            }
                            _a_start_abs = _a_start_abs_seg
                        else:
                            _now_entry = dict(_e)
                            _now_entry["duration"] = _a_dur
                            _a_start_abs = min(_es, _a_start_abs_seg)
                        _tail_start = _a_end_abs
                        if _ch_snaps_grid and (_tail_start % 1800) != 0:
                            _tail_start = ((_tail_start // 1800) + 1) * 1800
                        timeline_entries[_idx] = (
                            _now_entry, _a_start_abs, _tail_start,
                            _anchor.get("block", _eb))
                        _cursor = _tail_start
                        _j = _idx + 1
                        while _j < len(timeline_entries):
                            _ne, _nes, _nee, _neb = timeline_entries[_j]
                            _seg_len = _nee - _nes
                            if _seg_len < 0:
                                _seg_len = 0
                            timeline_entries[_j] = (_ne, _cursor, _cursor + _seg_len, _neb)
                            _cursor += _seg_len
                            _j += 1
                        break

            if not ch_info.get("is_visualizer", False) and not _from_table:
                _guide_live_state = None
                if str(app_state.get("current_channel", "")).zfill(2) == ch_str:
                    _candidate_live = app_state.get("live_now_playing") or {}
                    if (isinstance(_candidate_live, dict)
                            and _candidate_live.get("channel") == ch_str
                            and _candidate_live.get("mode") in ("Video", "Commercial")):
                        _guide_live_state = _candidate_live

                if _guide_live_state is None:
                    _candidate_preview = app_state.get("guide_preview_live_state") or {}
                    if (isinstance(_candidate_preview, dict)
                            and _candidate_preview.get("channel") == ch_str
                            and _candidate_preview.get("mode") in ("Video", "Commercial")):
                        _guide_live_state = _candidate_preview

                if _guide_live_state is not None:
                    _lnp_file = _guide_live_state.get("file")
                    if _lnp_file and media._cached_path_exists(str(_lnp_file)):
                        try:
                            _lnp_seek = max(0.0, float(_guide_live_state.get("seek", 0) or 0))
                        except (TypeError, ValueError) as _swallowed_error:
                            _log_swallowed("_render_tv_guide_impl: _lnp_seek = max(0.0, float(_guide_live_state.get('seek', 0) or 0))", _swallowed_error)
                            _lnp_seek = 0.0
                        _lnp_dur = int(_guide_live_state.get("duration", 0) or 0)
                        _lnp_real, _lnp_real_kind = media.read_track_duration(_lnp_file, 0)
                        if _lnp_real_kind == media.DURATION_MEASURED and _lnp_real and _lnp_real > 0:
                            _lnp_dur = max(_lnp_dur, int(_lnp_real))
                        if _lnp_dur <= 0:
                            _lnp_dur = 1800

                        _lnp_now_secs = _guide_live_state.get("_resolved_clock_seconds")
                        if _lnp_now_secs is None:
                            _lnp_now_secs = (
                                now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
                                + now_dt.microsecond / 1_000_000.0
                            )
                        try:
                            _lnp_now_secs = float(_lnp_now_secs)
                        except (TypeError, ValueError) as _swallowed_error:
                            _log_swallowed("_render_tv_guide_impl: _lnp_now_secs = float(_lnp_now_secs)", _swallowed_error)
                            _lnp_now_secs = (
                                now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
                            )

                        _lnp_mode = _guide_live_state.get("mode")
                        _lnp_is_commercial = (_lnp_mode == "Commercial")
                        _lnp_start = _lnp_now_secs - _lnp_seek
                        _lnp_end = _lnp_start + _lnp_dur
                        _lnp_found = False

                        _lnp_now_candidates = [_lnp_now_secs]
                        if _lnp_now_secs < 4 * 3600:
                            _lnp_now_candidates.append(_lnp_now_secs + 86400)

                        for _li in range(len(timeline_entries)):
                            _le, _les, _lee, _leb = timeline_entries[_li]
                            if _le is None:
                                continue
                            _matched_now = next(
                                (_candidate_now for _candidate_now in _lnp_now_candidates
                                 if _les <= _candidate_now < _lee),
                                None,
                            )
                            if _matched_now is None:
                                continue
                            _lnp_found = True
                            if _lnp_is_commercial and not (
                                    isinstance(_le, dict) and _le.get("is_commercial")):
                                break
                            _same_path = _guide_entry_airs_file(_le, _lnp_file)
                            _lnp_parts = _guide_entry_parts(_le)
                            if _same_path and len(_lnp_parts) > 1 and not _lnp_is_commercial:
                                _want_l = os.path.normcase(os.path.normpath(str(_lnp_file)))
                                _before_l = 0.0
                                for _pp, _pd in _lnp_parts:
                                    if _pp == _want_l:
                                        break
                                    _before_l += float(_pd or 0)
                                _new_start = _matched_now - _lnp_seek - _before_l
                                _lc = _lee + (_new_start - _les)
                                if _ch_snaps_grid and (_lc % 1800) != 0:
                                    _lc = ((_lc // 1800) + 1) * 1800
                                timeline_entries[_li] = (_le, _new_start, _lc, _leb)
                                _lj = _li + 1
                                while _lj < len(timeline_entries):
                                    _ne2, _nes2, _nee2, _neb2 = timeline_entries[_lj]
                                    _sl2 = max(0, _nee2 - _nes2)
                                    timeline_entries[_lj] = (_ne2, _lc, _lc + _sl2, _neb2)
                                    _lc += _sl2
                                    _lj += 1
                                break
                            if _same_path:
                                _lnp_entry = dict(_le)
                                _lnp_entry["duration"] = _lnp_dur
                                _lnp_entry["is_commercial"] = _lnp_is_commercial
                                _lnp_entry["_guide_live_override"] = True
                                _lnp_start = min(_les, _matched_now - _lnp_seek)
                            else:
                                _lnp_entry = {
                                    "path": _lnp_file,
                                    "duration": _lnp_dur,
                                    "is_commercial": _lnp_is_commercial,
                                    "_guide_live_override": True,
                                }
                                _lnp_start = _matched_now - _lnp_seek
                            _lnp_end = _lnp_start + _lnp_dur
                            _lc = _lnp_end
                            if _ch_snaps_grid and (_lc % 1800) != 0:
                                _lc = ((_lc // 1800) + 1) * 1800
                            timeline_entries[_li] = (
                                _lnp_entry, _lnp_start, _lc, _leb
                            )
                            _lj = _li + 1
                            while _lj < len(timeline_entries):
                                _ne2, _nes2, _nee2, _neb2 = timeline_entries[_lj]
                                _sl2 = max(0, _nee2 - _nes2)
                                timeline_entries[_lj] = (_ne2, _lc, _lc + _sl2, _neb2)
                                _lc += _sl2
                                _lj += 1
                            break

                        if not _lnp_found:
                            _lnp_now_abs = _lnp_now_secs
                            if (_guide_live_state.get("block") == "Night"
                                    and _lnp_now_secs < 4 * 3600):
                                _lnp_now_abs += 86400
                            _lnp_start = _lnp_now_abs - _lnp_seek
                            _lnp_end = _lnp_start + _lnp_dur
                            _lnp_entry = {
                                "path": _lnp_file,
                                "duration": _lnp_dur,
                                "is_commercial": _lnp_is_commercial,
                                "_guide_live_override": True,
                            }
                            timeline_entries.append((
                                _lnp_entry, _lnp_start, _lnp_end,
                                _guide_live_state.get("block", ""),
                            ))
                            timeline_entries.sort(key=lambda _row: _row[1])

            # WARNING: a row from the guide's table already holds the hub's aired, airing and Static rows; only a row the guide worked out itself is filled from the hub.
            if not _from_table and not ch_info.get("is_visualizer", False):
                timeline_entries = _guide_fill_from_hub(timeline_entries, ch_str, now_dt, viewport_adjusted_start, viewport_adjusted_end, app_state)

            if not ch_info.get("is_visualizer", False):
                _cutoff_g = None
                if db is not None:
                    _since_g = db.config.get("guide_onair_since", {})
                    _rec_g = _since_g.get(ch_str)
                    _ty_g, _td_g = now_dt.year, now_dt.timetuple().tm_yday
                    if _rec_g and _rec_g[0] == _ty_g and _rec_g[1] == _td_g:
                        _cutoff_g = _rec_g[2]

                def _before_cutoff_g(_row):
                    if _cutoff_g is None or _row[2] is None:
                        return False
                    if (isinstance(_row[0], dict)
                            and _row[0].get("_guide_live_override")):
                        return False
                    return _row[2] <= _cutoff_g

                _gated_g = [
                    _row_g for _row_g in timeline_entries
                    if _row_g[0] is None or not _before_cutoff_g(_row_g)
                ]
                timeline_entries = _gated_g

            # WARNING: owner 2026-11-07: every half-hour grid of an off-air stretch is its own spot and its own stop; a stop's time is the start of that grid (or the end of the show before it when that falls inside the grid) and its key is that time, never a column number, which means something else once the guide scrolls.
            _last_show_end_abs = viewport_adjusted_start
            for _pre_show, _pre_start, _pre_end, _pre_block in timeline_entries:
                if _pre_show is not None and _pre_end <= viewport_adjusted_start:
                    _last_show_end_abs = _pre_end
            for show, show_abs_start, show_abs_end, block_name in timeline_entries:
                if show is None:
                    continue
                    
                if show_abs_end <= viewport_adjusted_start:
                    continue
                if show_abs_start >= viewport_adjusted_end:
                    break
                    
                has_rendered_any_video = True
                clip_start = max(viewport_adjusted_start, show_abs_start)
                clip_end = min(viewport_adjusted_end, show_abs_end)
                
                col_start_float = float(clip_start - viewport_adjusted_start) / 1800.0
                col_end_float = float(clip_end - viewport_adjusted_start) / 1800.0
                
                rounded_start_block_col = int(col_start_float + 1e-6)
                if rounded_start_block_col not in current_row_blocks_list:
                    current_row_blocks_list.append(rounded_start_block_col)
                current_row_stops_list.append({
                    "col": rounded_start_block_col,
                    "abs": show_abs_start,
                    "key": ("show", round(show_abs_start)),
                    "kind": "break" if (isinstance(show, dict) and show.get("is_commercial")) else "show",
                    # WARNING: owner 2026-11-15: how many half-hour columns of this show the window really shows, kept only when the window edge cuts it (a short show inside the window is never a sliver); the highlight never rests on a sliver.
                    "vis": (col_end_float - col_start_float) if (show_abs_start < viewport_adjusted_start or show_abs_end > viewport_adjusted_end) else 99.0,
                    "cut": "left" if show_abs_start < viewport_adjusted_start else "right",
                })
                
                cell_x = col_width + int(col_start_float * col_width + 1e-6)
                pixel_cell_width = int((col_end_float - col_start_float) * col_width)
                pixel_cell_width = max(pixel_cell_width, 2)
                if cell_x > last_drawn_pixel_x and show_abs_start - _last_show_end_abs <= 0.5 and last_drawn_pixel_x > col_width:
                    # WARNING: owner 2026-12-26 (send_logs102, OFF-AIR spots all over): a show that starts the moment the one before it ends left a pixel or two between the cells from rounding, and that sliver was an OFF-AIR spot of its own (and a stop for the highlight); the show's cell starts where the one before it was drawn to.
                    pixel_cell_width += cell_x - last_drawn_pixel_x
                    cell_x = last_drawn_pixel_x
                
                if cell_x >= w:
                    _is_target_show = (is_highlighted_row and
                                        show_abs_start <= _guide_target_abs < show_abs_end)
                    if not _is_target_show:
                        continue
                    cell_x = w - 3
                
                current_draw_w = min(pixel_cell_width, w - cell_x)
                current_draw_w = max(current_draw_w, 1)
                
                if cell_x > last_drawn_pixel_x:
                    _oa_x = last_drawn_pixel_x
                    while _oa_x < cell_x and _oa_x < w:
                        # WARNING: keep the +1e-6 float-truncation guard identical to rounded_start_block_col.
                        _oa_col  = max(0, int(float(_oa_x - col_width) / col_width + 1e-6))
                        _oa_next = col_width + (_oa_col + 1) * col_width
                        _oa_end  = min(cell_x, _oa_next, w)
                        _oa_bw   = _oa_end - _oa_x
                        if _oa_bw <= 0:
                            break
                        if _oa_col not in current_row_blocks_list:
                            current_row_blocks_list.append(_oa_col)
                        _oa_seg_abs = max(_last_show_end_abs, viewport_adjusted_start + _oa_col * 1800)
                        _oa_seg_end = min(show_abs_start, viewport_adjusted_start + (_oa_col + 1) * 1800)
                        current_row_stops_list.append({
                            "col": _oa_col,
                            "abs": _oa_seg_abs,
                            "key": ("offair", round(_oa_seg_abs)),
                        })
                        _oa_sel = (is_highlighted_row and
                                   _oa_seg_abs <= _guide_target_abs < _oa_seg_end)
                        _oa_bg  = HIGHLIGHT_BG if _oa_sel else UNSELECTED_BLUE
                        _oa_tc  = (0, 0, 0) if _oa_sel else TEXT_WHITE
                        menu_skin.rect(surface, _oa_bg, (_oa_x, start_y, _oa_bw, row_height))
                        menu_skin.rect(surface, CYAN_GRID, (_oa_x, start_y, _oa_bw, row_height), 1)
                        if _oa_x + 8 < w and _oa_bw > 30:
                            _lbl_oa = font_row_lg.render("OFF-AIR", True, _oa_tc)
                            surface.blit(_lbl_oa, (_oa_x + 8, start_y + (row_height // 2 - _lbl_oa.get_height() // 2)))
                        _oa_x = _oa_end
                
                is_selected_cell = (is_highlighted_row and not _row_selected_drawn and
                                     show_abs_start <= _guide_target_abs < show_abs_end)
                # WARNING: owner 2026-12-01 ("there was a double highlight bug. was highlighting two episodes of ben 10 and the walking dead and then it stopped later"; send_logs6 showed ch07 and ch09 rows with two spots at the same second): two cells that cover the same time are named once in the log and only the first is highlighted.
                if _row_prev_cell is not None and show_abs_start < _row_prev_cell[2] - 0.5:
                    _note_guide_overlap(ch_str, _row_prev_cell, (show, show_abs_start, show_abs_end, block_name))
                _row_prev_cell = (show, show_abs_start, show_abs_end, block_name)
                _row_selected_drawn = _row_selected_drawn or is_selected_cell
                cell_bg = HIGHLIGHT_BG if is_selected_cell else UNSELECTED_BLUE
                cell_txt_col = (0, 0, 0) if is_selected_cell else TEXT_WHITE
                
                menu_skin.rect(surface, cell_bg, (cell_x, start_y, current_draw_w, row_height))
                menu_skin.rect(surface, CYAN_GRID, (cell_x, start_y, current_draw_w, row_height), 1)
                
                if isinstance(show, dict) and show.get("is_commercial"):
                    cleaned_title = "COMMERCIAL BREAK"
                elif isinstance(show, dict) and show.get("is_pair"):
                    cleaned_title = media.guide_pair_title_with_options(show, _guide_title_opts).upper()
                else:
                    # WARNING: owner 2026-12-22: the title shows what TV Guide Options turns on, when the file's name or folders say it (media.guide_title_with_options).
                    cleaned_title = media.guide_title_with_options(show, _guide_title_opts).upper() if isinstance(show, dict) else _clean_show_title(show).upper()
                
                if cell_x + 8 < w:
                    max_txt_w = current_draw_w - 15
                    if max_txt_w > 5:
                        if is_selected_cell:
                            full_lbl = font_row_lg.render(cleaned_title, True, cell_txt_col)
                            v_off = row_height // 2 - full_lbl.get_height() // 2
                            if full_lbl.get_width() > max_txt_w:
                                scroll_range = full_lbl.get_width() - max_txt_w
                                offset_x = int((pygame.time.get_ticks() * 0.04) % (scroll_range + 60))
                                if offset_x > scroll_range: offset_x = scroll_range
                                
                                text_sub = pygame.Surface((max_txt_w, row_height), pygame.SRCALPHA)
                                text_sub.blit(full_lbl, (-offset_x, v_off))
                                surface.blit(text_sub, (cell_x + 6, start_y))
                                _note_guide_title_scroll(app_state, full_lbl, (cell_x + 6, start_y, max_txt_w, row_height), cell_bg, v_off)
                            else:
                                surface.blit(full_lbl, (cell_x + 8, start_y + v_off))
                        else:
                            max_chars = max(3, max_txt_w // 10)
                            if max_txt_w >= 15:
                                truncated_title = cleaned_title[:max_chars]
                                if len(truncated_title) < len(cleaned_title) and max_chars > 3:
                                    truncated_title = truncated_title[:-1] + "."
                                lbl_cell = font_row_lg.render(truncated_title, True, cell_txt_col)
                                # WARNING: owner test 2026-11-23: the character count guesses a small letter width; the Big Text letters are wider and ran into the next cell, so the title is cut until it fits its cell.
                                while lbl_cell.get_width() > max_txt_w and len(truncated_title) > 1:
                                    truncated_title = truncated_title[:-1]
                                    lbl_cell = font_row_lg.render(truncated_title, True, cell_txt_col)
                                if lbl_cell.get_width() <= max_txt_w:
                                    surface.blit(lbl_cell, (cell_x + 8, start_y + (row_height // 2 - lbl_cell.get_height() // 2)))
                
                last_drawn_pixel_x = cell_x + pixel_cell_width
                _last_show_end_abs = show_abs_end
                
            viewport_absolute_max_pixel_x = col_width + (num_cols * col_width)
            if last_drawn_pixel_x < viewport_absolute_max_pixel_x and has_rendered_any_video:
                _tr_x = last_drawn_pixel_x
                while _tr_x < viewport_absolute_max_pixel_x and _tr_x < w:
                    _tr_col  = max(0, int(float(_tr_x - col_width) / col_width))
                    _tr_next = col_width + (_tr_col + 1) * col_width
                    _tr_end  = min(viewport_absolute_max_pixel_x, _tr_next, w)
                    _tr_bw   = _tr_end - _tr_x
                    if _tr_bw <= 0:
                        break
                    if _tr_col not in current_row_blocks_list:
                        current_row_blocks_list.append(_tr_col)
                    _tr_seg_abs = max(_last_show_end_abs, viewport_adjusted_start + _tr_col * 1800)
                    _tr_seg_end = viewport_adjusted_start + (_tr_col + 1) * 1800
                    current_row_stops_list.append({
                        "col": _tr_col,
                        "abs": _tr_seg_abs,
                        "key": ("offair", round(_tr_seg_abs)),
                    })
                    _tr_sel = (is_highlighted_row and
                               _tr_seg_abs <= _guide_target_abs < _tr_seg_end)
                    _tr_bg  = HIGHLIGHT_BG if _tr_sel else UNSELECTED_BLUE
                    _tr_tc  = (0, 0, 0) if _tr_sel else TEXT_WHITE
                    menu_skin.rect(surface, _tr_bg, (_tr_x, start_y, _tr_bw, row_height))
                    menu_skin.rect(surface, CYAN_GRID, (_tr_x, start_y, _tr_bw, row_height), 1)
                    if _tr_x + 8 < w and _tr_bw > 30:
                        _lbl_tr = font_row_lg.render("OFF-AIR", True, _tr_tc)
                        surface.blit(_lbl_tr, (_tr_x + 8, start_y + (row_height // 2 - _lbl_tr.get_height() // 2)))
                    _tr_x = _tr_end
            if not has_rendered_any_video:
                for fallback_col in range(num_cols):
                    if fallback_col not in current_row_blocks_list:
                        current_row_blocks_list.append(fallback_col)
                    _fb_abs = max(_last_show_end_abs, viewport_adjusted_start + fallback_col * 1800)
                    _fb_end = viewport_adjusted_start + (fallback_col + 1) * 1800
                    current_row_stops_list.append({
                        "col": fallback_col,
                        "abs": _fb_abs,
                        "key": ("offair", round(_fb_abs)),
                    })
                    is_selected_cell = (is_highlighted_row and
                                        _fb_abs <= _guide_target_abs < _fb_end)
                    cell_bg = HIGHLIGHT_BG if is_selected_cell else UNSELECTED_BLUE
                    cell_txt_col = (0, 0, 0) if is_selected_cell else TEXT_WHITE
                    cell_x = col_width + (fallback_col * col_width)
                    
                    if cell_x < w:
                        current_cell_w = min(col_width, w - cell_x)
                        menu_skin.rect(surface, cell_bg, (cell_x, start_y, current_cell_w, row_height))
                        menu_skin.rect(surface, CYAN_GRID, (cell_x, start_y, current_cell_w, row_height), 1)
                        if cell_x + 15 < w:
                            lbl_cell = font_row_lg.render("OFF-AIR", True, cell_txt_col)
                            surface.blit(lbl_cell, (cell_x + 15, start_y + (row_height // 2 - lbl_cell.get_height() // 2)))
            
            current_row_blocks_list.sort()
            # WARNING: a commercial break cell is only a few pixels wide, so the highlight must never rest on one; the breaks stay drawn but are not stops while the row has any other stop.
            if any(s.get("kind") != "break" for s in current_row_stops_list):
                current_row_stops_list = [s for s in current_row_stops_list if s.get("kind") != "break"]
            current_row_stops_list.sort(key=lambda s: s.get("abs", 0))
            import time as _time
            _guide_row_stops_cache[ch_str] = {
                "blocks": list(current_row_blocks_list),
                "stops": list(current_row_stops_list),
                "ts": _time.time(),
                "time_idx": time_idx,
            }
            _note_guide_row(ch_str, time_idx, viewport_start_seconds, num_cols, current_row_stops_list,
                            "drawn fresh from %s%s" % ("the guide table" if _from_table else "the schedule worked out on the screen (the channel's guide table was not built)",
                                                       ", the hub's future rows could not be read" if _future_unread else ""))
            if _row_cache_key is not None:
                _row_cache_store(_row_cache_key, start_y, current_row_blocks_list, current_row_stops_list)
            if is_highlighted_row:
                app_state["guide_current_row_blocks"] = current_row_blocks_list
                app_state["guide_current_row_stops"] = current_row_stops_list
                if app_state.get("_guide_stops_only_probe"):
                    return

    # ========================================================================
    # SECTION: Fit to target rect
    # ========================================================================

    if target_rect is not None:
        tx, ty = int(target_rect.x), int(target_rect.y)
        tw, th = max(1, int(target_rect.width)), max(1, int(target_rect.height))
    else:
        tx, ty = 0, 0
        tw, th = max(1, int(real_w)), max(1, int(real_h))

    # WARNING: must match the size and placement render_tv_guide_async scales the cached canvas to.
    disp_w = max(1, int(round(tw)))
    disp_h = max(1, int(round(th)))
    off_x = int(round(tx))
    off_y = int(round(ty))

    if present:
        real_surface.blit(pygame.transform.smoothscale(surface, (disp_w, disp_h)), (off_x, off_y))

    x_scale = disp_w / float(w)
    y_scale = disp_h / float(h)
    app_state["guide_preview_bounds"] = (
        int(off_x + px * x_scale),
        int(off_y + py * y_scale),
        max(1, int(pw * x_scale)),
        max(1, int(ph * y_scale)),
    )


# ============================================================================
# SECTION: Settings menu: caches & change detection
# ============================================================================


_cached_bg_gradient_surf = None
_cached_gradient_width = -1

# WARNING: the cache key must include everything that can change what is on screen.
_settings_menu_frame_cache = {"key": None, "stamp": None, "pos": None, "targets": []}


def _safe_state_hash(obj):
    """Hash a possibly nested or unhashable value for cache keys, falling back to its id."""
    try:
        return hash(repr(obj))
    except Exception:
        return id(obj)


_MENU_IRRELEVANT_CONFIG_KEYS = frozenset()


def _menu_relevant_config_hash(config):
    """Hash the config with the known background-cache keys removed."""
    if config is None:
        return None
    try:
        filtered = {k: v for k, v in config.items()
                    if k not in _MENU_IRRELEVANT_CONFIG_KEYS}
    except Exception as _swallowed_error:
        _log_swallowed("_menu_relevant_config_hash: filtered = {k: v for k, v in config.items() if k not in _MENU_IRREL...", _swallowed_error)
        return _safe_state_hash(config)
    return _safe_state_hash(filtered)


def _channel_menu_fingerprint(ch_info):
    """Return a small per-channel summary of the fields the settings menu reads, with entry counts instead of schedule content."""
    if not isinstance(ch_info, dict):
        return None
    scheds = ch_info.get("schedules", {})
    holiday = ch_info.get("holiday_schedules", {})
    sched_counts = tuple(sorted(
        (k, len(v) if isinstance(v, list) else 0)
        for k, v in scheds.items())) if isinstance(scheds, dict) else ()
    holiday_counts = tuple(sorted(
        (k, len(v) if isinstance(v, list) else 0)
        for k, v in holiday.items())) if isinstance(holiday, dict) else ()
    return (
        ch_info.get("active", True),
        ch_info.get("is_visualizer", False),
        ch_info.get("visualizer_style", "Random"),
        ch_info.get("reactive_visualizer_enabled", True),
        ch_info.get("reactive_visualizer_strength", 50),
        ch_info.get("name", ""),
        menu_nav.shown_scheduling_mode(ch_info),
        ch_info.get("block_mode", "full_day"),
        ch_info.get("episode_order_mode", "sequential"),
        ch_info.get("pair_threshold_minutes", 15),
        ch_info.get("commercials_enabled", False),
        ch_info.get("commercial_placement", "interrupt_half_hour"),
        ch_info.get("intros_enabled", False),
        ch_info.get("outros_enabled", False),
        ch_info.get("server_locked", False),
        ch_info.get("watermark_enabled", False),
        ch_info.get("watermark_position", "bottom"),
        sched_counts,
        holiday_counts,
    )


def _menu_relevant_channels_hash(channels_db, app_state):
    """Hash what the settings menu shows: each channel's (active, server_locked) pair plus a full fingerprint of the channels in view."""
    if not isinstance(channels_db, dict):
        return None
    grid = tuple(sorted(
        (k, v.get("active", True), v.get("server_locked", False))
        for k, v in channels_db.items() if isinstance(v, dict)))
    focus_keys = {
        str(app_state.get("selected_channel_row", "")).zfill(2),
        str(app_state.get("audio_track_source_channel", "")).zfill(2),
    }
    focus_prints = tuple(sorted(
        (k, _channel_menu_fingerprint(channels_db.get(k)))
        for k in focus_keys if k in channels_db))
    return (grid, focus_prints)


# ============================================================================
# SECTION: Settings menu: Advanced Settings scrolling labels
# ============================================================================


_advanced_scroll = {"row": None, "t0": 0.0, "seen": 0.0, "active": False}


def _advanced_menu_value(name, default):
    """Returns one Advanced Settings tunable from the governor table."""
    if performance_governor is None:
        return default
    return getattr(performance_governor, name, default)


def _marquee_offset(overflow_px, elapsed_s, speed_px, pause_s):
    """Returns how many pixels a too-long label is shifted left: rest, scroll to the end, rest, jump back, repeat."""
    if overflow_px <= 0 or speed_px <= 0:
        return 0
    travel_s = overflow_px / float(speed_px)
    cycle_s = pause_s + travel_s + pause_s
    t = elapsed_s % cycle_s
    if t < pause_s:
        return 0
    if t < pause_s + travel_s:
        return int((t - pause_s) * speed_px)
    return int(overflow_px)


def _advanced_scroll_tick(app_state):
    """Returns a number that changes at the scroll redraw rate while a highlighted Advanced Settings label is scrolling, else 0."""
    if app_state.get("menu_layer") != "SYSTEM_ADVANCED_SUB_MENU" or not _advanced_scroll["active"]:
        return 0
    steps = max(1, int(_advanced_menu_value("ADVANCED_MENU_SCROLL_STEPS_PER_SECOND", 20)))
    return int(time.time() * steps)


def caption_label_fill_width(progress, label_w):
    """How many pixels of the Closed Captions label are lit in the theme colour, left to right like a load bar: the share of upcoming files that have captions for their whole length; 0 (the plain label) before the first count, and the whole label once every file is done."""
    # WARNING: owner 2026-11-27: "when captions is done ... i want it to stay fully highlighted when its done. so that you can at a glance know when you can use them on a weaker computer at any time"; a finished count stays lit end to end (it went back to the plain label before).
    if not progress:
        return 0
    ready, total = progress
    if total <= 0:
        return 0
    if ready >= total:
        return int(label_w)
    return int(label_w * max(0, ready) / float(total))


# WARNING: owner 2026-12-18 ("audit our menus. we have made new ones besides that one. make sure they are all working properly"): the rest of what the menu pages read from app_state; a page that reads a new one adds it here (the test walks every page's drawing for it).
_MENU_DRAWN_STATE_KEYS = (
    "disc_cover_console", "menu_tab_hover", "shell_takeover_active", "background_scan_greyed", "visualizer_gain_db", "gain_blink_until",
    "games_slots_mode", "games_slots_game", "games_slots_entries", "games_slots_confirm",
    "editing_server_slot_name", "server_slot_name_buffer", "server_slot_name_taken", "server_slot_name_target_slot_id",
    "user_scan_entries", "user_scan_pick", "_channel_scan_progress", "_channel_scan_progress_ready",
    "_send_logs_status", "_send_logs_status_until",
    "_update_available", "_update_check_inflight", "_update_ready", "_update_status", "_update_up_to_date",
    "_caption_max_download",
)


def _compute_settings_menu_cache_key(app_state, db, real_w, real_h):
    import time as _time
    channels_db = getattr(db, "channels_db", None) if db is not None else None
    return (
        real_w, real_h,
        app_state.get("active_menu_tab"),
        app_state.get("menu_layer"),
        app_state.get("menu_selection_index"),
        app_state.get("sub_menu_row_index"),
        app_state.get("sub_menu_col_index"),
        app_state.get("selected_channel_row"),
        app_state.get("channels_tab_page"),
        app_state.get("channel_name_all_selected"),
        app_state.get("editing_channel_name"),
        app_state.get("current_channel"),
        app_state.get("games_profile_num"),
        app_state.get("games_profile_row"),
        app_state.get("games_selected_console"),
        app_state.get("games_sub_row"),
        app_state.get("games_tab_page"),
        app_state.get("core_download_progress"),
        app_state.get("remote_remap_index"),
        app_state.get("_remap_reject_flash"),
        app_state.get("_remap_reject_key"),
        app_state.get("_games_menu_flash_msg"),
        app_state.get("_games_menu_flash_at"),
        app_state.get("audio_track_active_id"),
        app_state.get("audio_track_gain_db"),
        app_state.get("gain_arrow_side"),
        app_state.get("audio_track_context"),
        app_state.get("audio_track_source_channel"),
        app_state.get("dvd_audio_track_count"),
        app_state.get("_caption_scan_progress"),
        # WARNING: owner 2026-12-18 ("moving through the customize menu is laggy compare it to other sub menus", then "audit our menus"): every sub menu's highlight is in the key; one left out showed a move only at the next half-second tick below.
        app_state.get("disc_cover_cell"),
        app_state.get("games_scans_row"),
        app_state.get("games_slots_row"),
        app_state.get("games_slots_confirm_sel"),
        app_state.get("server_slot_name_all_selected"),
        app_state.get("theme_row2_col"),
        _safe_state_hash(tuple(app_state.get(k) for k in _MENU_DRAWN_STATE_KEYS)),
        _safe_state_hash(app_state.get("audio_track_list")),
        _menu_relevant_config_hash(db.config) if db is not None else None,
        _menu_relevant_channels_hash(channels_db, app_state),
        int(_time.time() * 2),
        gain_blink_phase(app_state),
        _advanced_scroll_tick(app_state),
    )


# ============================================================================
# SECTION: Settings menu: entry points
# ============================================================================


_menu_build_logged = {}


def _note_menu_build(took_ms, app_state):
    """One [MENU BUILD] line when a menu page took MENU_BUILD_SLOW_MS or more to draw, at most once per MENU_BUILD_LOG_EVERY_SECONDS for the same page."""
    # WARNING: owner 2026-11-30: "adding in the debugging"
    if took_ms < MENU_BUILD_SLOW_MS:
        return
    page = "%s/%s" % (app_state.get("active_menu_tab"), app_state.get("menu_layer"))
    now = time.monotonic()
    if now - _menu_build_logged.get(page, -1e9) < MENU_BUILD_LOG_EVERY_SECONDS:
        return
    _menu_build_logged[page] = now
    log.warning("[MENU BUILD] the %s page took %.0f ms to draw (selection %s); the screen waited that long", page, took_ms, app_state.get("menu_selection_index"))


def render_settings_overlay_menu(surface, theme, app_state, db):
    """Reuse the last finished menu surface when nothing it depends on changed, otherwise rebuild it."""
    real_w, real_h = surface.get_size()
    cache_key = _compute_settings_menu_cache_key(app_state, db, real_w, real_h)
    cached = _settings_menu_frame_cache
    if cached["key"] == cache_key and cached["stamp"] is not None:
        surface.blit(cached["stamp"], cached["pos"])
        scale = canvas_scale(cached["stamp"].get_width(), MENU_CANVAS_W, cached["stamp"].get_height(), MENU_CANVAS_H)
        _mouse_add_menu(cached.get("targets"), surface, cached["pos"], scale)
        _mouse_add_switches(cached.get("switches"), surface, cached["pos"], scale)
        return

    _MOUSE["building"], _MOUSE["building_switches"] = [], []
    _build_started = time.perf_counter()
    try:
        with menu_skin.building():
            stamp, pos = _build_settings_overlay_menu(surface, theme, app_state, db)
        _settings_menu_frame_cache["targets"] = _MOUSE["building"]
        _settings_menu_frame_cache["switches"] = _MOUSE["building_switches"]
    finally:
        _MOUSE["building"], _MOUSE["building_switches"] = None, None
        _MOUSE["canvas"] = None
        _note_menu_build((time.perf_counter() - _build_started) * 1000.0, app_state)
    _settings_menu_frame_cache["key"] = cache_key
    _settings_menu_frame_cache["stamp"] = stamp
    _settings_menu_frame_cache["pos"] = pos
    surface.blit(stamp, pos)
    scale = canvas_scale(stamp.get_width(), MENU_CANVAS_W, stamp.get_height(), MENU_CANVAS_H)
    _mouse_add_menu(_settings_menu_frame_cache["targets"], surface, pos, scale)
    _mouse_add_switches(_settings_menu_frame_cache.get("switches"), surface, pos, scale)


# WARNING: the fallback numbers below must match OPTIONS_TOGGLE_BOX_W_PX, REMOTE_REMAP_LABEL_COL_W_PX, REMOTE_REMAP_KEY_BOX_W_PX, REMOTE_REMAP_KEY_BOX_H_PX, REMOTE_REMAP_COL_GAP_PX, CHANNEL_SETTINGS_HEADER_GAP_PX, CHANNEL_SETTINGS_BOTTOM_RESERVED_PX, CHANNEL_SETTINGS_MIN_TOP_PX, CHANNEL_SETTINGS_TITLE_TOP_PX, HOLIDAY_ROWS_TOP_PX, HOLIDAY_ROWS_BOTTOM_PX, HOLIDAY_ROW_MIN_H_PX, HOLIDAY_ROW_MAX_H_PX, HOLIDAY_ROW_SLOT_PAD_PX, HOLIDAY_TOGGLE_W_PX, HOLIDAY_TOGGLE_GAP_PX, SUB_MENU_ROW_WIDTH_SHARE, SUB_MENU_ROW_GAP_PX, VIDEO_SLIDER_ROW_RESERVE_PX, VIDEO_SLIDER_SPACING_MAX_PX, VIDEO_SLIDER_SPACING_MIN_PX, THEME_SLIDER_LAST_BLOCK_RESERVE_PX, THEME_SLIDER_SPACING_MAX_PX, THEME_SLIDER_SPACING_MIN_PX, THEME_SLIDER_FIRST_GAP_MIN_PX, THEME_SLIDER_FIRST_GAP_TRIM_PX in performance_governor.py; they are used only when that module fails to import.
OPTIONS_TOGGLE_BOX_W_PX = performance_governor.OPTIONS_TOGGLE_BOX_W_PX if performance_governor is not None else 18 + 24
REMOTE_REMAP_LABEL_COL_W_PX = performance_governor.REMOTE_REMAP_LABEL_COL_W_PX if performance_governor is not None else 195
REMOTE_REMAP_KEY_BOX_W_PX = performance_governor.REMOTE_REMAP_KEY_BOX_W_PX if performance_governor is not None else 110
REMOTE_REMAP_KEY_BOX_H_PX = performance_governor.REMOTE_REMAP_KEY_BOX_H_PX if performance_governor is not None else 30
REMOTE_REMAP_COL_GAP_PX = performance_governor.REMOTE_REMAP_COL_GAP_PX if performance_governor is not None else 30
CHANNEL_SETTINGS_HEADER_GAP_PX = performance_governor.CHANNEL_SETTINGS_HEADER_GAP_PX if performance_governor is not None else 40
CHANNEL_SETTINGS_BOTTOM_RESERVED_PX = performance_governor.CHANNEL_SETTINGS_BOTTOM_RESERVED_PX if performance_governor is not None else 70
CHANNEL_SETTINGS_MIN_TOP_PX = performance_governor.CHANNEL_SETTINGS_MIN_TOP_PX if performance_governor is not None else 20
CHANNEL_SETTINGS_TITLE_TOP_PX = performance_governor.CHANNEL_SETTINGS_TITLE_TOP_PX if performance_governor is not None else 20
HOLIDAY_ROWS_TOP_PX = performance_governor.HOLIDAY_ROWS_TOP_PX if performance_governor is not None else 60
HOLIDAY_ROWS_BOTTOM_PX = performance_governor.HOLIDAY_ROWS_BOTTOM_PX if performance_governor is not None else 62
HOLIDAY_ROW_MIN_H_PX = performance_governor.HOLIDAY_ROW_MIN_H_PX if performance_governor is not None else 34
HOLIDAY_ROW_MAX_H_PX = performance_governor.HOLIDAY_ROW_MAX_H_PX if performance_governor is not None else 56
HOLIDAY_ROW_SLOT_PAD_PX = performance_governor.HOLIDAY_ROW_SLOT_PAD_PX if performance_governor is not None else 8
HOLIDAY_TOGGLE_W_PX = performance_governor.HOLIDAY_TOGGLE_W_PX if performance_governor is not None else 190
HOLIDAY_TOGGLE_GAP_PX = performance_governor.HOLIDAY_TOGGLE_GAP_PX if performance_governor is not None else 12
SUB_MENU_ROW_WIDTH_SHARE = performance_governor.SUB_MENU_ROW_WIDTH_SHARE if performance_governor is not None else 0.6
SUB_MENU_ROW_GAP_PX = performance_governor.SUB_MENU_ROW_GAP_PX if performance_governor is not None else 40
VIDEO_SLIDER_ROW_RESERVE_PX = performance_governor.VIDEO_SLIDER_ROW_RESERVE_PX if performance_governor is not None else 40
VIDEO_SLIDER_SPACING_MAX_PX = performance_governor.VIDEO_SLIDER_SPACING_MAX_PX if performance_governor is not None else 70
VIDEO_SLIDER_SPACING_MIN_PX = performance_governor.VIDEO_SLIDER_SPACING_MIN_PX if performance_governor is not None else 40
THEME_SLIDER_LAST_BLOCK_RESERVE_PX = performance_governor.THEME_SLIDER_LAST_BLOCK_RESERVE_PX if performance_governor is not None else 50
THEME_SLIDER_SPACING_MAX_PX = performance_governor.THEME_SLIDER_SPACING_MAX_PX if performance_governor is not None else 88
THEME_SLIDER_SPACING_MIN_PX = performance_governor.THEME_SLIDER_SPACING_MIN_PX if performance_governor is not None else 50
THEME_SLIDER_FIRST_GAP_MIN_PX = performance_governor.THEME_SLIDER_FIRST_GAP_MIN_PX if performance_governor is not None else 38
THEME_SLIDER_FIRST_GAP_TRIM_PX = performance_governor.THEME_SLIDER_FIRST_GAP_TRIM_PX if performance_governor is not None else 18


def _build_settings_overlay_menu(surface, theme, app_state, db):
    """Does the actual (expensive) menu build: every tab, every row, then fit-scale to the target surface."""
    global _cached_bg_gradient_surf, _cached_gradient_width
    real_w, real_h = surface.get_size()

    # ========================================================================
    # SECTION: Canvas & tab-bar setup
    # ========================================================================

    w = MENU_CANVAS_W
    h = MENU_CANVAS_H
    
    menu_canvas = pygame.Surface((w, h), pygame.SRCALPHA)
    _MOUSE["canvas"] = menu_canvas
    
    import colorsys
    bg_hue = db.config.get("theme_bg_hue", 220) / 360.0 if db is not None else 220/360.0
    ui_hue = db.config.get("theme_ui_hue", 140) / 360.0 if db is not None else 140/360.0
    r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.9, 1.0)
    NEON_GREEN = (int(r * 255), int(g * 255), int(b * 255))
    r, g, b = colorsys.hsv_to_rgb(bg_hue, 0.6, 0.15)
    MIDNIGHT_NAVY = (int(r * 255), int(g * 255), int(b * 255))
    DARK_BLUE = tuple(min(255, c + 5) for c in MIDNIGHT_NAVY)
    TEXT_WHITE = COLOR_TEXT_WHITE
    OFF_RED = COLOR_MENU_OFF_RED
    OFF_GREEN = COLOR_MENU_ON_GREEN
    
    box_w, box_h = w, h
    box_x, box_y = 0, 0
    
    slider_val = db.config.get("menu_opacity", 50) if db is not None else 50
    menu_opacity = int((slider_val / 100.0) * 255) 
    
    menu_overlay = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
    menu_overlay.fill(MIDNIGHT_NAVY + (menu_opacity,))
    menu_canvas.blit(menu_overlay, (box_x, box_y))
    
    menu_skin.rect(menu_canvas, NEON_GREEN, (box_x, box_y, box_w, box_h), 3)
    
    f_header = _get_font("Courier New", 44, bold=True)
    lbl_title = f_header.render("MENU", True, COLOR_ARCADE_GOLD)
    _blit_menu_title(menu_canvas, lbl_title, box_x + (box_w // 2) - (lbl_title.get_width() // 2), box_y + 15)
    
    game_ch_on = db.config.get("game_channel_enabled", True) if db is not None else False
    tabs_list = ["System", "Channels", "Games", "Video", "Theme"] if game_ch_on else ["System", "Channels", "Video", "Theme"]

    global f_body, f_ch_label, f_ch_btn, f_menu_lg
    f_body = _get_font("Courier New", 17, bold=True)
    f_ch_label = _get_font("Courier New", 22, bold=True)
    f_ch_btn   = _get_font("Courier New", 19, bold=True)
    f_nav_tab = f_ch_label
    f_menu_lg = f_ch_label

    _tab_text_w = max(f_nav_tab.size(t)[0] for t in tabs_list)
    tab_w = _tab_text_w + 36
    tab_h = 52
    tab_gap = 8

    start_tab_x = box_x + (box_w // 2) - (((tab_w * len(tabs_list)) + (tab_gap * (len(tabs_list) - 1))) // 2)
    tab_y = box_y + 75

    active_tab = app_state.get("active_menu_tab", "System")
    layer = app_state.get("menu_layer", "TAB_SELECTION")
    cur_sel = app_state.get("menu_selection_index", 0)
    
    for i, tab_name in enumerate(tabs_list):
        tx = start_tab_x + i * (tab_w + tab_gap)
        is_focused_tab = (tab_name == active_tab)
        
        # WARNING: owner 2026-12-01: "you can highlight the tabs when hovering but they should require a mouse click to actually take you there"; the tab under the pointer is lit, and only a click shows its page.
        t_bg = DARK_BLUE if is_focused_tab else (COLOR_MENU_ON_BLUE_EDGE if app_state.get("menu_tab_hover") == tab_name else COLOR_MENU_BUTTON)
        
        # WARNING: owner 2026-12-09: the tabs are the glowing button picture too (menu_skin), see-through like the menu; the plain see-through fill only when the picture is missing.
        if not menu_skin.draw_button(menu_canvas, t_bg, (tx, tab_y, tab_w, tab_h), alpha=menu_opacity):
            tab_surface = pygame.Surface((tab_w, tab_h), pygame.SRCALPHA)
            tab_surface.fill(t_bg + (menu_opacity,))
            menu_canvas.blit(tab_surface, (tx, tab_y))
        
        # WARNING: owner 2026-11-15: the active tab keeps its border inside the sub menus and when the menu is opened with S, so the viewer always sees which tab they are in.
        if is_focused_tab:
            _aa_rounded_rect(menu_canvas, NEON_GREEN, (tx, tab_y, tab_w, tab_h), SELECTION_BORDER_WIDTH, border_radius=4)
            
        # WARNING: F6: a click shows that tab, as moving along the tab bar does; pointing alone never switches tabs, it only lights the tab (menu_tab_hover).
        mouse_target(menu_canvas, (tx, tab_y, tab_w, tab_h), {"menu_layer": "TAB_SELECTION", "active_menu_tab": tab_name}, enter=False,
                     hover_state={"menu_tab_hover": tab_name})
        lbl_t = f_nav_tab.render(tab_name, True, TEXT_WHITE)
        tab_txt_y_offset = (tab_h // 2) - (lbl_t.get_height() // 2)
        menu_canvas.blit(lbl_t, (tx + (tab_w // 2) - (lbl_t.get_width() // 2), tab_y + tab_txt_y_offset))
        
    content_y = tab_y + 63
    content_margin_x = 20
    content_w = box_w - (content_margin_x * 2) 
    content_h = box_h - 155
    cx = box_x + content_margin_x
    
    inner_panel_surface = pygame.Surface((content_w, content_h), pygame.SRCALPHA)
    inner_panel_surface.fill(DARK_BLUE + (menu_opacity,))
    menu_canvas.blit(inner_panel_surface, (cx, content_y))
    
    menu_skin.rect(menu_canvas, NEON_GREEN, (cx, content_y, content_w, content_h), 1)

    box_h_43 = 32
    pill_w, pill_h = 60, 24
    _radio_dot_r = 9

    def _draw_footer_radio(x, y, label, selected, focused):
        """Draw a screen-mode column header: an unboxed dot to the left of the label."""
        dot_r = _radio_dot_r
        dot_x = x + dot_r
        dot_y = y + box_h_43 // 2
        # WARNING: owner 2026-12-09: "for the dots that need filled in"; the dot ring picture, filled with the ball in the theme's colour when picked (menu_skin.draw_dot); the plain dot only when a picture is missing.
        if menu_skin.draw_dot(menu_canvas, (dot_x, dot_y), dot_r + 3, selected, NEON_GREEN):
            pass
        elif selected:
            menu_skin.circle(menu_canvas, OFF_GREEN, (dot_x, dot_y), dot_r)
            menu_skin.circle(menu_canvas, COLOR_MENU_DOT_RING, (dot_x, dot_y), dot_r, 1)
        else:
            menu_skin.circle(menu_canvas, COLOR_MENU_VALUE_BOX, (dot_x, dot_y), dot_r)
            menu_skin.circle(menu_canvas, COLOR_MENU_DOT_EDGE, (dot_x, dot_y), dot_r, 2)
        if focused:
            menu_skin.circle(menu_canvas, NEON_GREEN, (dot_x, dot_y), dot_r + 6, SELECTION_BORDER_WIDTH)
        lbl_surf = f_ch_label.render(label, True, TEXT_WHITE)
        lbl_x = dot_x + dot_r + 10
        lbl_y = y + (box_h_43 - lbl_surf.get_height()) // 2
        menu_canvas.blit(lbl_surf, (lbl_x, lbl_y))
        return lbl_x + lbl_surf.get_width()

    # ========================================================================
    # SECTION: System tab: main list
    # ========================================================================

    if active_tab == "System" and layer not in ("REMOTE_REMAP_LIST", "REMOTE_REMAP_CAPTURE", "NUMBER_REMAP_CAPTURE", "SERVER_MENU", "SYSTEM_ADVANCED_SUB_MENU", "BACKGROUND_SCANS_SUB_MENU", "TV_GUIDE_OPTIONS_SUB_MENU"):

        toggle_w = 55
        toggle_h = 24
        pill_radius = 12
        handle_rad = 9
        focus_thickness = SELECTION_BORDER_WIDTH

        label_padding_x = 35

        sys_rows = get_system_menu_rows(db, app_state)
        toggle_rows = [r for r in sys_rows if SYSTEM_ROW_META[r]["kind"] == "toggle"]
        button_rows = [r for r in sys_rows if SYSTEM_ROW_META[r]["kind"] == "button"]

        LEFT_TOGGLE_IDS  = ("game_ch", "guide", "controls_on_start", "kiosk_mode", "bezel_toggle", "warp_screen", "boot_anim")
        RIGHT_TOGGLE_IDS = ("loudness_scan", "pixel_orbiter", "captions_toggle", "mono_stereo_toggle", "static_noise", "reception_lines", "scan_lines")
        left_toggle_rows  = [r for r in toggle_rows if r in LEFT_TOGGLE_IDS]
        right_toggle_rows = [r for r in toggle_rows if r in RIGHT_TOGGLE_IDS]

        left_col_x  = cx
        right_col_x = cx + content_w // 2 + 10

        LEFT_COL_TOGGLE_OFFSET  = OPTIONS_LEFT_TOGGLE_OFFSET_PX
        RIGHT_COL_TOGGLE_OFFSET = OPTIONS_RIGHT_TOGGLE_OFFSET_PX

        current_values = {
            "game_ch":           db.config.get("game_channel_enabled", True) if db is not None else False,
            "guide":             db.config.get("tv_guide_enabled", True) if db is not None else True,
            "controls_on_start": db.config.get("show_controls_on_launch", True) if db is not None else True,
            "boot_on_start":     db.config.get("start_on_boot", False) if db is not None else False,
            "kiosk_mode":        db.config.get("kiosk_mode_enabled", False) if db is not None else False,
            "server_option":     db.config.get("server_mode_enabled", False) if db is not None else False,
            "loudness_scan":     db.config.get("loudness_scan_enabled", True) if db is not None else True,
            "pixel_orbiter":     db.config.get("pixel_orbiter_enabled", True) if db is not None else True,
            "captions_toggle":   (db.config.get("tv_captions_enabled", False) and not _mode_locks("tv_captions_enabled")) if db is not None else False,
            "mono_stereo_toggle": (not db.config.get("audio_stereo", True)) if db is not None else False,
        }
        for _kiosk_row, _kiosk_key in SYSTEM_KIOSK_SETTING_KEYS.items():
            current_values[_kiosk_row] = bool(db.config.get(_kiosk_key, False)) if db is not None else False

        _opt_box_w = OPTIONS_TOGGLE_BOX_W_PX

        toggle_start_y = 40
        bottom_reserved = 130
        available_h = max(45, content_h - toggle_start_y - bottom_reserved)
        toggle_gap = min(95, available_h / max(1, len(left_toggle_rows)))

        def _draw_system_toggle_row(row_id, col_x, row_y_offset, toggle_offset):
            toggle_x = col_x + toggle_offset
            _opt_box_x = toggle_x + toggle_w + 80
            row_idx = sys_rows.index(row_id)
            is_focused = (layer == "SYSTEM_ROWS" and cur_sel == row_idx)
            row_enabled = current_values[row_id]
            if row_id == "server_option" and not UPDATER_AND_SERVER_FEATURES_ENABLED:
                row_enabled = False
                is_focused = False
            if row_id == "server_option" and layer == "SYSTEM_ROWS" and cur_sel == SERVER_MENU_BTN_SEL:
                is_focused = False
            if row_id == "captions_toggle" and layer == "SYSTEM_ROWS" and \
                    cur_sel == CAPTIONS_COLOR_BOX_SEL:
                is_focused = False

            _kiosk_key = SYSTEM_KIOSK_SETTING_KEYS.get(row_id)
            _mode_locked_row = (row_id == "captions_toggle" and _mode_locks("tv_captions_enabled")) or bool(
                _kiosk_key and (_mode_locks(_kiosk_key) or (row_id == "warp_screen" and _warp_needs_a_bezel(db))))
            if _mode_locked_row and _kiosk_key:
                row_enabled = False
            _kiosk_grey = kiosk_greys_system_row(db, row_id)
            _row_label_col = COLOR_MENU_TEXT_GREYED if ((row_id == "server_option"
                              and not UPDATER_AND_SERVER_FEATURES_ENABLED) or _mode_locked_row or _kiosk_grey) else TEXT_WHITE
            row_label = f_ch_label.render(SYSTEM_ROW_META[row_id]["label"], True, _row_label_col)
            menu_canvas.blit(row_label, (col_x + label_padding_x, content_y + row_y_offset))
            # WARNING: owner 2026-11-25: "ive never seen the work highlight at all"; captions are scanned and saved with the switch off too, so the fill shows whether or not the captions are switched on.
            if row_id == "captions_toggle" and _row_label_col == TEXT_WHITE:
                _cc_fill = caption_label_fill_width(app_state.get("_caption_scan_progress"), row_label.get_width())
                if _cc_fill > 0:
                    _cc_lit = f_ch_label.render(SYSTEM_ROW_META[row_id]["label"], True, NEON_GREEN)
                    menu_canvas.blit(_cc_lit, (col_x + label_padding_x, content_y + row_y_offset), (0, 0, _cc_fill, _cc_lit.get_height()))

            toggle_y = content_y + row_y_offset - 3

            if row_id == "server_option":
                _srv_btn_focused = (layer == "SYSTEM_ROWS" and cur_sel == SERVER_MENU_BTN_SEL
                                     and UPDATER_AND_SERVER_FEATURES_ENABLED)
                _srv_mode_on = current_values.get("server_option", False) and \
                    UPDATER_AND_SERVER_FEATURES_ENABLED
                _srv_btn_txt_col = TEXT_WHITE if _srv_mode_on else COLOR_MENU_TEXT_GREYED
                _srv_btn_lbl = f_ch_btn.render("Menu", True, _srv_btn_txt_col)
                _srv_btn_w = _srv_btn_lbl.get_width() + 28
                _srv_btn_h = box_h_43
                _opt_box_center_x = _opt_box_x + _opt_box_w // 2
                _srv_btn_x = _opt_box_center_x - _srv_btn_w // 2
                _srv_btn_y = toggle_y - (_srv_btn_h - toggle_h) // 2
                _srv_btn_col = COLOR_MENU_BUTTON_BLUE if _srv_mode_on else COLOR_MENU_BUTTON_GREYED
                menu_skin.rect(menu_canvas, _srv_btn_col,
                                 (_srv_btn_x, _srv_btn_y, _srv_btn_w, _srv_btn_h), border_radius=5)
                _mouse_menu((_srv_btn_x, _srv_btn_y, _srv_btn_w, _srv_btn_h), "SYSTEM_ROWS", SERVER_MENU_BTN_SEL)
                if _srv_btn_focused:
                    _draw_highlight_rect(menu_canvas, NEON_GREEN,
                                     (_srv_btn_x, _srv_btn_y, _srv_btn_w, _srv_btn_h), SELECTION_BORDER_WIDTH, border_radius=5)
                menu_canvas.blit(_srv_btn_lbl,
                                 (_srv_btn_x + (_srv_btn_w - _srv_btn_lbl.get_width()) // 2,
                                  _srv_btn_y + (_srv_btn_h - _srv_btn_lbl.get_height()) // 2))

            sw_bg = COLOR_MENU_BUTTON_GREYED if (_mode_locked_row or _kiosk_grey) else (OFF_GREEN if row_enabled else COLOR_MENU_SWITCH_OFF)
            menu_skin.rect(menu_canvas, sw_bg, (toggle_x, toggle_y, toggle_w, toggle_h), border_radius=pill_radius)
            _mouse_menu((col_x + label_padding_x, toggle_y - 6, toggle_x + toggle_w - col_x - label_padding_x, toggle_h + 12), "SYSTEM_ROWS", row_idx)
            if is_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (toggle_x, toggle_y, toggle_w, toggle_h), focus_thickness, border_radius=pill_radius)
            handle_x = toggle_x + toggle_w - 13 if row_enabled else toggle_x + 12
            menu_skin.circle(menu_canvas, COLOR_MENU_DISABLED_GREY if (_mode_locked_row or _kiosk_grey) else TEXT_WHITE,
                               (handle_x, toggle_y + toggle_h // 2), handle_rad)
            if is_focused:
                menu_skin.circle(menu_canvas, NEON_GREEN, (handle_x, toggle_y + toggle_h // 2), handle_rad + 2, SELECTION_BORDER_WIDTH)

            if row_id == "bezel_toggle" and "bezel_style_select" in sys_rows:
                _bs_idx = sys_rows.index("bezel_style_select")
                _bs_on = bool(current_values.get("bezel_toggle", False))
                try:
                    _bs_val = max(1, min(int(db.config.get("bezel_style", 1)), media.bezel_style_count()))
                except (TypeError, ValueError, AttributeError) as _swallowed_error:
                    _log_swallowed("render_settings_overlay_menu: bezel style option number", _swallowed_error)
                    _bs_val = 1
                _bs_lbl = f_ch_btn.render("Option %d" % _bs_val, True, TEXT_WHITE if _bs_on else COLOR_MENU_TEXT_GREYED)
                _bs_w = 18 + max(f_ch_btn.size("Option %d" % _n)[0] for _n in range(1, max(media.bezel_style_count(), 1) + 1))
                _bs_x = toggle_x + toggle_w + 20
                menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_BLUE if _bs_on else COLOR_MENU_BUTTON_GREYED,
                                 (_bs_x, toggle_y, _bs_w, box_h_43), border_radius=5)
                _mouse_menu((_bs_x, toggle_y, _bs_w, box_h_43), "SYSTEM_ROWS", _bs_idx)
                if layer == "SYSTEM_ROWS" and cur_sel == _bs_idx:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_bs_x, toggle_y, _bs_w, box_h_43), SELECTION_BORDER_WIDTH, border_radius=5)
                menu_canvas.blit(_bs_lbl, (_bs_x + (_bs_w - _bs_lbl.get_width()) // 2,
                                           toggle_y + (box_h_43 - _bs_lbl.get_height()) // 2))

            if row_id == "captions_toggle":
                from game_deck import LIST_TEXT_COLOR_NAMES, LIST_TEXT_COLOR_RGB
                _captions_on = current_values.get("captions_toggle", False)
                _captions_color_val = db.config.get("tv_captions_color", "white") if db is not None else "white"
                if _captions_color_val not in LIST_TEXT_COLOR_NAMES:
                    _captions_color_val = "white"
                _ccolor_swatch_size = 18
                _ccolor_focused = layer == "SYSTEM_ROWS" and cur_sel == CAPTIONS_COLOR_BOX_SEL
                _ccolor_bg = COLOR_SCREEN_BLACK if (_captions_on and not _kiosk_grey) else COLOR_MENU_BUTTON_GREYED
                _ccolor_lbl = f_ch_btn.render("Color", True, TEXT_WHITE if (_captions_on and not _kiosk_grey) else COLOR_MENU_TEXT_GREYED)
                _ccolor_w = 12 + _ccolor_lbl.get_width() + 10 + _ccolor_swatch_size + 12
                _ccolor_x = _opt_box_x + _opt_box_w - _ccolor_w
                menu_skin.rect(menu_canvas, _ccolor_bg,
                                 (_ccolor_x, toggle_y, _ccolor_w, box_h_43), border_radius=5)
                _mouse_menu((_ccolor_x, toggle_y, _ccolor_w, box_h_43), "SYSTEM_ROWS", CAPTIONS_COLOR_BOX_SEL)
                if _ccolor_focused:
                    _draw_highlight_rect(menu_canvas, NEON_GREEN,
                                     (_ccolor_x, toggle_y, _ccolor_w, box_h_43), SELECTION_BORDER_WIDTH, border_radius=5)
                menu_canvas.blit(_ccolor_lbl, (_ccolor_x + 12, toggle_y + (box_h_43 - _ccolor_lbl.get_height()) // 2))
                _ccolor_swatch_x = _ccolor_x + _ccolor_w - 12 - _ccolor_swatch_size
                _ccolor_swatch_y = toggle_y + (box_h_43 - _ccolor_swatch_size) // 2
                _ccolor_swatch_rgb = LIST_TEXT_COLOR_RGB.get(_captions_color_val, COLOR_TEXT_WHITE) \
                    if _captions_on else COLOR_MENU_SWATCH_EDGE
                menu_skin.rect(menu_canvas, _ccolor_swatch_rgb,
                                 (_ccolor_swatch_x, _ccolor_swatch_y, _ccolor_swatch_size, _ccolor_swatch_size), border_radius=4)
                menu_skin.rect(menu_canvas, COLOR_MENU_SWATCH_EDGE,
                                 (_ccolor_swatch_x, _ccolor_swatch_y, _ccolor_swatch_size, _ccolor_swatch_size), 1, border_radius=4)

        for t_idx, row_id in enumerate(left_toggle_rows):
            _draw_system_toggle_row(row_id, left_col_x, int(toggle_start_y + (t_idx * toggle_gap)), LEFT_COL_TOGGLE_OFFSET)

        for t_idx, row_id in enumerate(right_toggle_rows):
            _draw_system_toggle_row(row_id, right_col_x, int(toggle_start_y + (t_idx * toggle_gap)), RIGHT_COL_TOGGLE_OFFSET)

        box_radius = 4
        focus_thickness = SELECTION_BORDER_WIDTH
        label_padding_x = 35

        btn_h = 40
        btn_pad_x = 28
        btn_gap = 20
        bx_left = cx + label_padding_x
        btn_text_y_offset_base = (btn_h // 2)

        bottom_row_y = content_y + content_h - 52

        import sys as _sys
        _main = _sys.modules.get("__main__")
        _any_settings_to_reset_fn = getattr(_main, "_any_settings_to_reset", None) if _main else None
        _reset_has_content = bool(_any_settings_to_reset_fn()) if _any_settings_to_reset_fn else True

        _standalone_id = "advanced_settings" if "advanced_settings" in sys_rows else ("update_check" if "update_check" in sys_rows else None)
        poweroff_standalone = "poweroff" in sys_rows and _standalone_id is not None
        bottom_left_button_rows = [r for r in button_rows
                                    if r != _standalone_id and r != "bezel_style_select"
                                    and not (r == "poweroff" and poweroff_standalone)]

        _bx = bx_left
        for row_id in bottom_left_button_rows:
            row_idx = sys_rows.index(row_id)
            is_btn_highlighted = (layer == "SYSTEM_ROWS" and cur_sel == row_idx)
            if row_id == "update_check":
                btn_txt = _update_button_text(app_state)
            else:
                btn_txt = SYSTEM_ROW_META[row_id]["label"]

            if row_id == "reset_settings" and (not _reset_has_content or kiosk_greys_system_row(db, row_id)):
                b_color = COLOR_MENU_BUTTON_GREYED
                btn_txt_col = COLOR_MENU_TEXT_GREYED
            elif row_id == "update_check" and not UPDATER_AND_SERVER_FEATURES_ENABLED:
                b_color = COLOR_MENU_BUTTON_GREYED
                btn_txt_col = COLOR_MENU_TEXT_GREYED
            else:
                b_color = _system_row_color(row_id, OFF_RED)
                btn_txt_col = TEXT_WHITE
            lbl_b = f_ch_btn.render(btn_txt, True, btn_txt_col)
            btn_w = lbl_b.get_width() + (btn_pad_x * 2)

            menu_skin.rect(menu_canvas, b_color, (_bx, bottom_row_y, btn_w, btn_h), border_radius=box_radius)
            _mouse_menu((_bx, bottom_row_y, btn_w, btn_h), "SYSTEM_ROWS", row_idx)
            if is_btn_highlighted:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (_bx, bottom_row_y, btn_w, btn_h), focus_thickness, border_radius=box_radius)

            menu_canvas.blit(lbl_b, (_bx + (btn_w // 2) - (lbl_b.get_width() // 2),
                                      bottom_row_y + btn_text_y_offset_base - (lbl_b.get_height() // 2)))
            _bx += btn_w + btn_gap

        _standalone_order = [_standalone_id] if _standalone_id else []
        if _standalone_order:
            _left_col_bottom_y = content_y + toggle_start_y + (max(0, len(left_toggle_rows) - 1) * toggle_gap) + toggle_h
            _standalone_gap = bottom_row_y - _left_col_bottom_y
            _h = btn_h
            _y = int(_left_col_bottom_y + max(0, (_standalone_gap - _h) // 2))
            _x = bx_left
            for _row_id in _standalone_order:
                _row_idx = sys_rows.index(_row_id)
                _lbl_txt = _gpu_render_mode_label(db) if _row_id == "gpu_render_mode" else (
                    _update_button_text(app_state) if _row_id == "update_check" else SYSTEM_ROW_META[_row_id]["label"])
                _gpu_disabled = (_row_id == "gpu_render_mode" and not GPU_RENDER_MODE_ENABLED)
                _row_disabled = _gpu_disabled or (_row_id == "update_check" and not UPDATER_AND_SERVER_FEATURES_ENABLED)
                _focused = (layer == "SYSTEM_ROWS" and cur_sel == _row_idx)
                _txt_col = COLOR_MENU_TEXT_GREYED if _row_disabled else TEXT_WHITE
                _lbl = f_ch_btn.render(_lbl_txt, True, _txt_col)
                _w = _lbl.get_width() + (btn_pad_x * 2)
                _color = COLOR_MENU_BUTTON_GREYED if _row_disabled else _system_row_color(_row_id, OFF_RED)
                menu_skin.rect(menu_canvas, _color, (_x, _y, _w, _h), border_radius=box_radius)
                _mouse_menu((_x, _y, _w, _h), "SYSTEM_ROWS", _row_idx)
                if _focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_x, _y, _w, _h), focus_thickness, border_radius=box_radius)
                menu_canvas.blit(_lbl, (_x + (_w // 2) - (_lbl.get_width() // 2),
                                         _y + (_h // 2) - (_lbl.get_height() // 2)))
                _x += _w + btn_gap

        if poweroff_standalone:
            _po_row_idx = sys_rows.index("poweroff")
            _po_focused = (layer == "SYSTEM_ROWS" and cur_sel == _po_row_idx)
            _po_lbl = f_ch_btn.render(SYSTEM_ROW_META["poweroff"]["label"], True, TEXT_WHITE)
            _po_w = _po_lbl.get_width() + (btn_pad_x * 2)
            _po_h = btn_h
            # WARNING: owner 2026-11-13: the red Turn Off Computer button sat halfway up the gap, out of line with Reset All Settings and Close; it now sits on the bottom row, centred on the Close button's line, and is moved left of Close when it would touch it.
            _close_rect = _menu_close_rect(cx, content_w, content_y, content_h)
            _po_y = int(_close_rect.centery - _po_h // 2)
            _po_x = right_col_x + label_padding_x
            if _po_x < _close_rect.right + btn_gap and _po_x + _po_w > _close_rect.left - btn_gap:
                _po_x = _close_rect.left - btn_gap - _po_w
            _po_color = _system_row_color("poweroff", OFF_RED)
            menu_skin.rect(menu_canvas, _po_color, (_po_x, _po_y, _po_w, _po_h), border_radius=box_radius)
            _mouse_menu((_po_x, _po_y, _po_w, _po_h), "SYSTEM_ROWS", _po_row_idx)
            if _po_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (_po_x, _po_y, _po_w, _po_h), focus_thickness, border_radius=box_radius)
            menu_canvas.blit(_po_lbl, (_po_x + (_po_w // 2) - (_po_lbl.get_width() // 2),
                                        _po_y + (_po_h // 2) - (_po_lbl.get_height() // 2)))

        sys_rows_close_idx = len(sys_rows)
        is_cl_focused = (layer == "SYSTEM_ROWS" and cur_sel == sys_rows_close_idx)
        close_btn_y = bottom_row_y

        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_cl_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "SYSTEM_ROWS", "menu_selection_index": sys_rows_close_idx})

    # ========================================================================
    # SECTION: System tab: advanced settings
    # ========================================================================

    elif active_tab == "System" and layer == "SYSTEM_ADVANCED_SUB_MENU":

        lbl_hdr = _menu_title_surface("Advanced Settings")

        _as_rows = get_advanced_settings_menu_rows(db, app_state)
        _as_cur_row = app_state.get("menu_selection_index", 0)
        _as_close_idx = len(_as_rows)

        _as_toggle_labels = {
            "mouse_enabled": SYSTEM_ROW_META["mouse_enabled"]["label"],
            "server_option": "Server Mode:",
            "boot_on_start": "Custom Shell Launcher:",
        }
        _as_button_labels = {
            "update_check": None,
            "gpu_render_mode": None,
            "performance_mode": None,
            "remote_remap": SYSTEM_ROW_META["remote_remap"]["label"],
        }
        if app_state.get("_update_check_inflight", False):
            _as_update_txt = "Checking..."
        elif app_state.get("_update_ready", False):
            _as_update_txt = "Install Update"
        elif app_state.get("_update_available", False):
            _as_update_txt = "Update Now"
        elif app_state.get("_update_up_to_date", False):
            _as_update_txt = "Up to Date"
        elif "not configured" in str(app_state.get("_update_status", "")).lower():
            _as_update_txt = "Updates Unconfigured"
        elif "failed" in str(app_state.get("_update_status", "")).lower():
            _as_update_txt = "Retry Updates"
        else:
            _as_update_txt = SYSTEM_ROW_META["update_check"]["label"]
        if not UPDATER_AND_SERVER_FEATURES_ENABLED:
            _as_update_txt = "Updates Disabled"
        _as_button_labels["update_check"] = _as_update_txt
        _as_button_labels["gpu_render_mode"] = _gpu_render_mode_label(db)
        _as_button_labels["performance_mode"] = _performance_mode_label(db)
        _as_button_labels["caption_quality"] = _caption_quality_label(db, app_state.get("_caption_max_download"))

        _as_server_on = bool(db.config.get("server_mode_enabled", False)) and UPDATER_AND_SERVER_FEATURES_ENABLED
        _as_shell_on = bool(db.config.get("start_on_boot", False))
        _as_mouse_on = bool(db.config.get("mouse_enabled", False))

        _as_bar_w = int(_advanced_menu_value("ADVANCED_MENU_BAR_WIDTH", 360))
        _as_text_pad = int(_advanced_menu_value("ADVANCED_MENU_TEXT_PAD", 18))
        _as_side_gap = int(_advanced_menu_value("ADVANCED_MENU_SIDE_GAP", 20))
        _as_bottom_reserved = int(_advanced_menu_value("ADVANCED_MENU_BOTTOM_RESERVED", 70))
        _as_row_gap_min = int(_advanced_menu_value("ADVANCED_MENU_ROW_GAP_MIN", 8))
        _as_scroll_speed = float(_advanced_menu_value("ADVANCED_MENU_SCROLL_SPEED_PX", 55))
        _as_scroll_pause = float(_advanced_menu_value("ADVANCED_MENU_SCROLL_PAUSE_SECONDS", 1.0))

        btn_h = box_h_43 + 8
        _as_row_h = 44

        _as_wm_sel_idx = _as_rows.index("server_menu_open") if "server_menu_open" in _as_rows else None
        # WARNING: owner 2026-11-28: the rows are drawn in two columns (menu_nav.ADVANCED_COLUMNS, the same table the arrows follow); a row's place is its column and its position in it.
        _as_columns = menu_nav.advanced_columns(_as_rows)
        _as_count = max((len(_c) for _c in _as_columns), default=0)

        # WARNING: owner 2026-11-28: the title sits where every other menu's title sits (MENU_TITLE_TOP_PX), and the rows are spread evenly over the space under it (the same space above, between and below them).
        _as_title_y = content_y + MENU_TITLE_TOP_PX
        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, _as_title_y)
        _as_area_top = _as_title_y + lbl_hdr.get_height()
        _as_room = content_y + content_h - _as_bottom_reserved - _as_area_top - _as_count * _as_row_h
        _as_row_gap = max(_as_row_gap_min, _as_room // (_as_count + 1))
        _as_top_y = _as_area_top + _as_row_gap

        _as_col_gap = int(_advanced_menu_value("ADVANCED_MENU_COLUMN_GAP", 40))
        _as_menu_btn_w = f_ch_btn.size("Menu")[0] + 28

        def _as_column_w(_column):
            _w = _as_bar_w
            if any(_r in _as_toggle_labels for _r in _column):
                _w += _as_side_gap + pill_w
            if "server_option" in _column and _as_wm_sel_idx is not None:
                _w += _as_side_gap + _as_menu_btn_w
            return _w

        _as_col_ws = [_as_column_w(_c) for _c in _as_columns]
        _as_col_x0 = cx + (content_w - sum(_as_col_ws) - _as_col_gap * (len(_as_columns) - 1)) // 2
        _as_place = {}
        for _ci, _column in enumerate(_as_columns):
            _x = _as_col_x0 + sum(_as_col_ws[:_ci]) + _as_col_gap * _ci
            for _pi, _rid in enumerate(_column):
                _as_place[_rid] = (_x, _pi)
        _as_entries = [(_i, _rid) for _i, _rid in enumerate(_as_rows) if _rid in _as_place]
        _as_inner_w = max(1, _as_bar_w - _as_text_pad * 2)

        _as_now = time.time()
        _as_focus_id = None
        if 0 <= _as_cur_row < len(_as_rows) and _as_rows[_as_cur_row] not in ("server_menu_open", "send_logs"):
            _as_focus_id = _as_rows[_as_cur_row]
        _as_state = _advanced_scroll
        if _as_focus_id != _as_state["row"] or _as_now - _as_state["seen"] > 0.75:
            _as_state["row"] = _as_focus_id
            _as_state["t0"] = _as_now
        _as_state["seen"] = _as_now
        _as_state["active"] = False
        _as_elapsed = _as_now - _as_state["t0"]

        def _as_draw_text(_font, _txt, _col, _by, _focused, _as_bar_x, _lit=None):
            """One button's text, scrolled when it is too long; _lit (done, total) lights the text in the theme colour left to right like a load bar (caption_label_fill_width)."""
            _surf = _font.render(_txt, True, _col)
            _lit_px = caption_label_fill_width(_lit, _surf.get_width()) if _lit else 0
            if _lit_px > 0:
                _surf.blit(_font.render(_txt, True, NEON_GREEN), (0, 0), (0, 0, _lit_px, _surf.get_height()))
            _over = _surf.get_width() - _as_inner_w
            _ty = _by + (btn_h - _surf.get_height()) // 2
            if _over <= 0:
                menu_canvas.blit(_surf, (_as_bar_x + (_as_bar_w - _surf.get_width()) // 2, _ty))
                return
            _off = 0
            if _focused:
                _as_state["active"] = True
                _off = _marquee_offset(_over, _as_elapsed, _as_scroll_speed, _as_scroll_pause)
            _clip = pygame.Surface((_as_inner_w, _surf.get_height()), pygame.SRCALPHA)
            _clip.blit(_surf, (-_off, 0))
            menu_canvas.blit(_clip, (_as_bar_x + _as_text_pad, _ty))

        for _as_idx, _as_row_id in _as_entries:
            _as_bar_x, _as_pos = _as_place[_as_row_id]
            _as_y = _as_top_y + _as_pos * (_as_row_h + _as_row_gap)
            _as_focused = _as_cur_row == _as_idx
            _as_bar_y = _as_y + (_as_row_h - btn_h) // 2
            _as_hit_w = _as_bar_w + (_as_side_gap + pill_w if _as_row_id in _as_toggle_labels else 0)
            mouse_target(menu_canvas, (_as_bar_x, _as_bar_y, _as_hit_w, btn_h), {"menu_layer": "SYSTEM_ADVANCED_SUB_MENU", "menu_selection_index": _as_idx})

            if _as_row_id in _as_toggle_labels:
                _as_kiosk_grey = kiosk_greys_advanced_row(db, _as_row_id)
                menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if _as_kiosk_grey else COLOR_MENU_BUTTON, (_as_bar_x, _as_bar_y, _as_bar_w, btn_h), border_radius=6)
                if _as_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_as_bar_x, _as_bar_y, _as_bar_w, btn_h), SELECTION_BORDER_WIDTH, border_radius=6)
                _as_disabled_row = _as_kiosk_grey or (_as_row_id == "server_option" and not (UPDATER_AND_SERVER_FEATURES_ENABLED and SERVER_TOGGLE_ENABLED))
                _as_lbl_col = COLOR_MENU_TEXT_GREYED if _as_disabled_row else TEXT_WHITE
                _as_draw_text(f_ch_label, _as_toggle_labels[_as_row_id], _as_lbl_col, _as_bar_y, _as_focused, _as_bar_x)

                _as_pill_x = _as_bar_x + _as_bar_w + _as_side_gap
                _as_on = _as_server_on if _as_row_id == "server_option" else (_as_mouse_on if _as_row_id == "mouse_enabled" else _as_shell_on)
                _as_pill_col = COLOR_MENU_BUTTON_GREYED if _as_disabled_row else (OFF_GREEN if _as_on else COLOR_MENU_SWITCH_OFF)
                _as_pill_y = _as_bar_y + (btn_h - pill_h) // 2
                menu_skin.rect(menu_canvas, _as_pill_col, (_as_pill_x, _as_pill_y, pill_w, pill_h), border_radius=12)
                _as_handle_x = _as_pill_x + pill_w - 12 if _as_on else _as_pill_x + 12
                menu_skin.circle(menu_canvas, COLOR_MENU_DISABLED_GREY if _as_disabled_row else TEXT_WHITE,
                                   (_as_handle_x, _as_pill_y + pill_h // 2), 9)

                if _as_row_id == "server_option":
                    _as_menu_focused = (_as_wm_sel_idx is not None and _as_cur_row == _as_wm_sel_idx)
                    _as_menu_on = _as_server_on and not kiosk_greys_advanced_row(db, "server_menu_open")
                    _as_menu_txt_col = TEXT_WHITE if _as_menu_on else COLOR_MENU_TEXT_GREYED
                    _as_menu_lbl = f_ch_btn.render("Menu", True, _as_menu_txt_col)
                    _as_menu_w = _as_menu_lbl.get_width() + 28
                    _as_menu_x = _as_pill_x + pill_w + _as_side_gap
                    # WARNING: owner 2026-12-10: "the menu button in the advanced settings for the server sub menu should be black"; black whether Server Mode is on (white text) or off (greyed text), like the black boxes on the Games tab.
                    _as_menu_bg = (0, 0, 0)
                    menu_skin.rect(menu_canvas, _as_menu_bg, (_as_menu_x, _as_bar_y, _as_menu_w, btn_h), border_radius=5)
                    if _as_wm_sel_idx is not None:
                        mouse_target(menu_canvas, (_as_menu_x, _as_bar_y, _as_menu_w, btn_h), {"menu_layer": "SYSTEM_ADVANCED_SUB_MENU", "menu_selection_index": _as_wm_sel_idx})
                    if _as_menu_focused:
                        _aa_rounded_rect(menu_canvas, NEON_GREEN, (_as_menu_x, _as_bar_y, _as_menu_w, btn_h), SELECTION_BORDER_WIDTH, border_radius=5)
                    menu_canvas.blit(_as_menu_lbl,
                                     (_as_menu_x + (_as_menu_w - _as_menu_lbl.get_width()) // 2,
                                      _as_bar_y + (btn_h - _as_menu_lbl.get_height()) // 2))
            else:
                _as_lbl_txt = _as_button_labels.get(_as_row_id, SYSTEM_ROW_META.get(_as_row_id, {}).get("label", _as_row_id))
                _as_gpu_disabled = (_as_row_id == "gpu_render_mode" and not GPU_RENDER_MODE_ENABLED)
                _as_upd_disabled = (_as_row_id == "update_check" and not UPDATER_AND_SERVER_FEATURES_ENABLED)
                _as_btn_disabled = _as_gpu_disabled or _as_upd_disabled or kiosk_greys_advanced_row(db, _as_row_id) or (_as_row_id == "caption_quality" and caption_quality_greyed())
                _as_txt_col = COLOR_MENU_TEXT_GREYED if _as_btn_disabled else TEXT_WHITE
                _as_btn_color = COLOR_MENU_BUTTON_GREYED if _as_btn_disabled else _system_row_color(_as_row_id, COLOR_MENU_BUTTON_BLUE)
                menu_skin.rect(menu_canvas, _as_btn_color, (_as_bar_x, _as_bar_y, _as_bar_w, btn_h), border_radius=5)
                if _as_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_as_bar_x, _as_bar_y, _as_bar_w, btn_h), SELECTION_BORDER_WIDTH, border_radius=5)
                # WARNING: owner 2026-12-23: Max's download "will use its name as a download bar": the Captions Quality text lights left to right while its model downloads.
                _as_draw_text(f_ch_btn, _as_lbl_txt, _as_txt_col, _as_bar_y, _as_focused, _as_bar_x,
                              app_state.get("_caption_max_download") if _as_row_id == "caption_quality" else None)

        _as_close_focused = _as_cur_row == _as_close_idx
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, _as_close_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "SYSTEM_ADVANCED_SUB_MENU", "menu_selection_index": _as_close_idx})
        if "send_logs" in _as_rows:
            _sl_text = app_state.get("_send_logs_status")
            if not _sl_text or time.time() >= app_state.get("_send_logs_status_until", 0.0):
                _sl_text = SYSTEM_ROW_META["send_logs"]["label"]
            _draw_shared_button(menu_canvas, _menu_send_logs_rect(cx, content_y, content_h, f_ch_btn), COLOR_MENU_BUTTON_BLUE, _sl_text,
                                _as_cur_row == _as_rows.index("send_logs"), f_ch_btn, NEON_GREEN)
            mouse_target(menu_canvas, _menu_send_logs_rect(cx, content_y, content_h, f_ch_btn), {"menu_layer": "SYSTEM_ADVANCED_SUB_MENU", "menu_selection_index": _as_rows.index("send_logs")})
        _draw_menu_version(menu_canvas, cx, content_y, content_h, _installed_version_text(db), f_ch_btn, above_button="send_logs" in _as_rows)

    # ========================================================================
    # SECTION: System tab: background scans
    # ========================================================================

    elif active_tab == "System" and layer == "BACKGROUND_SCANS_SUB_MENU":
        # WARNING: owner 2026-11-29: the switches are ungreyed for testing; a switch shows greyed and off only when this PC cannot run its scan or Lite holds it (app_state "background_scan_greyed", set when the menu opens).
        lbl_hdr = _menu_title_surface("Background Scans")
        _bs_cur = app_state.get("menu_selection_index", 0)
        _bs_columns = menu_nav.BACKGROUND_SCANS_COLUMNS
        _bs_rows = menu_nav.background_scans_rows()
        _bs_bar_w = max(f_ch_label.size(BACKGROUND_SCAN_LABELS[_r])[0] for _r in _bs_rows) + 36
        _bs_block_w = _bs_bar_w + 20 + pill_w
        _bs_col_gap = 90
        _bs_tall = max(len(_c) for _c in _bs_columns) + 1
        _bs_title_y = content_y + MENU_TITLE_TOP_PX
        _bs_area_top = _bs_title_y + lbl_hdr.get_height()
        _bs_area_bottom = content_y + content_h - CHANNEL_SETTINGS_BOTTOM_RESERVED_PX
        _bs_gap = max(CHANNEL_SETTINGS_HEADER_GAP_PX // 2, (_bs_area_bottom - _bs_area_top - _bs_tall * box_h_43) // (_bs_tall + 1))
        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, _bs_title_y)
        _bs_x0 = cx + (content_w - _bs_block_w * len(_bs_columns) - _bs_col_gap * (len(_bs_columns) - 1)) // 2
        for _ci, _column in enumerate(_bs_columns):
            _bx = _bs_x0 + _ci * (_bs_block_w + _bs_col_gap)
            for _pi, _rid in enumerate(_column):
                _by = _bs_area_top + _bs_gap + _pi * (box_h_43 + _bs_gap)
                # WARNING: owner 2026-11-28 (plan step C3): a scan this PC cannot run safely shows off and greyed, whatever its saved switch says, with no reason written (the grey says it).
                _bs_grey = bool((app_state.get("background_scan_greyed") or {}).get(_rid))
                _bs_on = background_scan_switch_shown_on(db, _rid) and not _bs_grey
                # WARNING: owner 2026-12-09: "turning on the server will force on the tray toggle"; while Server Mode is on the Tray switch is greyed but shown on.
                _bs_held = _rid == "tray_on" and tray_switch_held_on(db)
                menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if (_bs_grey or _bs_held) else COLOR_MENU_BUTTON, (_bx, _by, _bs_bar_w, box_h_43), border_radius=6)
                _mouse_menu((_bx, _by, _bs_bar_w + 20 + pill_w, box_h_43), "BACKGROUND_SCANS_SUB_MENU", _bs_rows.index(_rid))
                if _bs_cur == _bs_rows.index(_rid):
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_bx, _by, _bs_bar_w, box_h_43), SELECTION_BORDER_WIDTH, border_radius=6)
                _bs_lbl = f_ch_label.render(BACKGROUND_SCAN_LABELS[_rid], True, COLOR_MENU_TEXT_GREYED if (_bs_grey or _bs_held) else TEXT_WHITE)
                menu_canvas.blit(_bs_lbl, (_bx + (_bs_bar_w - _bs_lbl.get_width()) // 2, _by + (box_h_43 - _bs_lbl.get_height()) // 2))
                _px = _bx + _bs_bar_w + 20
                _py = _by + (box_h_43 - pill_h) // 2
                # WARNING: owner 2026-12-20: "if tray is greyed out bc server is on, then so should its toggle be greyed out"; the held Tray switch is greyed like its bar, its knob still on the on side.
                menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if _bs_grey else (COLOR_MENU_LOCKED_SWITCH_ON if _bs_held else (OFF_GREEN if _bs_on else COLOR_MENU_SWITCH_OFF)), (_px, _py, pill_w, pill_h), border_radius=12)
                menu_skin.circle(menu_canvas, COLOR_MENU_DISABLED_GREY if _bs_grey else (COLOR_MENU_LOCKED_SWITCH_KNOB if _bs_held else TEXT_WHITE), (_px + pill_w - 12 if _bs_on else _px + 12, _py + pill_h // 2), 9)
        # WARNING: owner 2026-11-29: the three Clear buttons, one row under the switches (the last row of the area), in the Clear Media red.
        _bs_buttons = menu_nav.BACKGROUND_SCANS_BUTTONS
        _bs_btn_w = max(f_ch_btn.size(BACKGROUND_SCAN_CLEAR_LABELS[_b])[0] for _b in _bs_buttons) + 36
        _bs_btn_gap = 30
        _bs_btn_x0 = cx + (content_w - _bs_btn_w * len(_bs_buttons) - _bs_btn_gap * (len(_bs_buttons) - 1)) // 2
        _bs_btn_y = _bs_area_top + _bs_gap + (_bs_tall - 1) * (box_h_43 + _bs_gap)
        for _bi, _button in enumerate(_bs_buttons):
            _draw_shared_button(menu_canvas, pygame.Rect(_bs_btn_x0 + _bi * (_bs_btn_w + _bs_btn_gap), _bs_btn_y, _bs_btn_w, box_h_43), COLOR_BUTTON_CLEAR,
                                BACKGROUND_SCAN_CLEAR_LABELS[_button], _bs_cur == len(_bs_rows) + _bi, f_ch_btn, NEON_GREEN)
            _mouse_menu((_bs_btn_x0 + _bi * (_bs_btn_w + _bs_btn_gap), _bs_btn_y, _bs_btn_w, box_h_43), "BACKGROUND_SCANS_SUB_MENU", len(_bs_rows) + _bi)
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, _bs_cur == len(_bs_rows) + len(_bs_buttons), f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "BACKGROUND_SCANS_SUB_MENU", "menu_selection_index": len(_bs_rows) + len(_bs_buttons)})

    # ========================================================================
    # SECTION: System tab: TV Guide Options
    # ========================================================================

    elif active_tab == "System" and layer == "TV_GUIDE_OPTIONS_SUB_MENU":
        lbl_hdr = _menu_title_surface("TV Guide Options")
        _tg_cur = app_state.get("menu_selection_index", 0)
        _tg_columns = menu_nav.TV_GUIDE_OPTIONS_COLUMNS
        _tg_rows = menu_nav.tv_guide_options_rows()
        _tg_bar_w = max(f_ch_label.size(TV_GUIDE_OPTION_LABELS[_r])[0] for _r in _tg_rows) + 36
        _tg_block_ws = [_tg_bar_w + 20 + pill_w for _column in _tg_columns]
        _tg_col_gap = max(20, min(90, (content_w - 40 - sum(_tg_block_ws)) // max(1, len(_tg_columns) - 1)))
        _tg_tall = max(len(_c) for _c in _tg_columns) + 1
        _tg_title_y = content_y + MENU_TITLE_TOP_PX
        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, _tg_title_y)
        _tg_area_top = _tg_title_y + lbl_hdr.get_height()
        _tg_area_bottom = content_y + content_h - CHANNEL_SETTINGS_BOTTOM_RESERVED_PX
        _tg_gap = max(CHANNEL_SETTINGS_HEADER_GAP_PX // 2, (_tg_area_bottom - _tg_area_top - _tg_tall * box_h_43) // (_tg_tall + 1))
        _tg_x = cx + (content_w - sum(_tg_block_ws) - _tg_col_gap * (len(_tg_columns) - 1)) // 2
        for _ci, _column in enumerate(_tg_columns):
            _bx, _block_w = _tg_x, _tg_block_ws[_ci]
            _tg_x += _block_w + _tg_col_gap
            _head = f_ch_label.render(TV_GUIDE_OPTION_HEADINGS[_ci], True, COLOR_ARCADE_GOLD)
            menu_canvas.blit(_head, (_bx + (_block_w - _head.get_width()) // 2, _tg_area_top + _tg_gap + (box_h_43 - _head.get_height()) // 2))
            for _pi, _rid in enumerate(_column):
                _by = _tg_area_top + _tg_gap + (_pi + 1) * (box_h_43 + _tg_gap)
                _tg_focused = _tg_cur == _tg_rows.index(_rid)
                _tg_on = menu_nav.tv_guide_option_on(db.config if db is not None else None, _rid)
                menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON, (_bx, _by, _tg_bar_w, box_h_43), border_radius=6)
                _mouse_menu((_bx, _by, _tg_bar_w + 20 + pill_w, box_h_43), "TV_GUIDE_OPTIONS_SUB_MENU", _tg_rows.index(_rid))
                if _tg_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_bx, _by, _tg_bar_w, box_h_43), SELECTION_BORDER_WIDTH, border_radius=6)
                _tg_lbl = f_ch_label.render(TV_GUIDE_OPTION_LABELS[_rid], True, TEXT_WHITE)
                menu_canvas.blit(_tg_lbl, (_bx + (_tg_bar_w - _tg_lbl.get_width()) // 2, _by + (box_h_43 - _tg_lbl.get_height()) // 2))
                _px = _bx + _tg_bar_w + 20
                _py = _by + (box_h_43 - pill_h) // 2
                menu_skin.rect(menu_canvas, OFF_GREEN if _tg_on else COLOR_MENU_SWITCH_OFF, (_px, _py, pill_w, pill_h), border_radius=12)
                menu_skin.circle(menu_canvas, TEXT_WHITE, (_px + pill_w - 12 if _tg_on else _px + 12, _py + pill_h // 2), 9)
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, _tg_cur == len(_tg_rows), f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "TV_GUIDE_OPTIONS_SUB_MENU", "menu_selection_index": len(_tg_rows)})

    # ========================================================================
    # SECTION: System tab: remote remap
    # ========================================================================

    elif active_tab == "System" and layer in ("REMOTE_REMAP_LIST", "REMOTE_REMAP_CAPTURE", "NUMBER_REMAP_CAPTURE"):
        box_radius = 4
        focus_thickness = SELECTION_BORDER_WIDTH
        label_padding_x = 35

        is_capturing = layer in ("REMOTE_REMAP_CAPTURE", "NUMBER_REMAP_CAPTURE")
        is_number_capture = (layer == "NUMBER_REMAP_CAPTURE")
        capture_idx = app_state.get("remote_remap_index", 0)
        rr_sel = cur_sel

        remote_rows_per_col = -(-len(REMOTE_REMAP_ACTIONS) // 2)
        remote_label_col_w = REMOTE_REMAP_LABEL_COL_W_PX
        key_box_w, key_box_h = REMOTE_REMAP_KEY_BOX_W_PX, REMOTE_REMAP_KEY_BOX_H_PX
        col_gap = REMOTE_REMAP_COL_GAP_PX

        remote_sub1_label_x = cx + label_padding_x
        remote_sub1_key_x   = remote_sub1_label_x + remote_label_col_w
        remote_sub2_label_x = remote_sub1_key_x + key_box_w + col_gap
        remote_sub2_key_x   = remote_sub2_label_x + remote_label_col_w

        number_label_x = remote_sub2_key_x + key_box_w + 70
        number_key_x   = cx + content_w - key_box_w - 25

        row_top = content_y + 90
        row_h = 36

        _remote_title = _menu_title_surface("Remote Remapping")
        _number_title = _menu_title_surface("Number Remapping")
        _remote_span_mid = (remote_sub1_label_x + remote_sub2_key_x + key_box_w) // 2
        _blit_menu_title(menu_canvas, _remote_title, _remote_span_mid - _remote_title.get_width() // 2, content_y + MENU_TITLE_TOP_PX)
        _blit_menu_title(menu_canvas, _number_title, number_label_x, content_y + MENU_TITLE_TOP_PX)

        _remap_reject_flash = app_state.get("_remap_reject_flash")
        _remap_reject_active = (
            _remap_reject_flash is not None
            and (pygame.time.get_ticks() - _remap_reject_flash) < 2000
        )

        def _draw_remap_group(action_set, col_positions, rows_per_col, group_is_capturing):
            for i, (action_id, action_label) in enumerate(action_set):
                col = i // rows_per_col
                row = i % rows_per_col
                label_x, key_x = col_positions[col]
                ry = row_top + row * row_h
                row_is_capturing = group_is_capturing and capture_idx == i
                row_is_rejected  = row_is_capturing and _remap_reject_active

                lbl_row = f_ch_label.render(f"{action_label}:", True, TEXT_WHITE)
                menu_canvas.blit(lbl_row, (label_x, ry + 2))

                if row_is_rejected:
                    box_bg     = COLOR_MENU_KEY_CONFLICT_FILL
                    box_border = COLOR_MENU_WARNING_RED
                elif row_is_capturing:
                    box_bg     = COLOR_MENU_KEY_CAPTURE_FILL
                    box_border = NEON_GREEN
                else:
                    box_bg     = COLOR_MENU_DIM_GREY
                    box_border = COLOR_MENU_HINT_TEXT
                menu_skin.rect(menu_canvas, box_bg, (key_x, ry, key_box_w, key_box_h), border_radius=box_radius)
                menu_skin.rect(menu_canvas, box_border, (key_x, ry, key_box_w, key_box_h), 2, border_radius=box_radius)

                if row_is_rejected:
                    key_text = "!DUP"
                    key_color = COLOR_MENU_KEY_CONFLICT_TEXT
                elif row_is_capturing:
                    key_text  = "..."
                    key_color = TEXT_WHITE
                else:
                    key_text  = _remote_key_label(_get_remote_binding(db, action_id))
                    key_color = TEXT_WHITE
                lbl_key = f_ch_label.render(key_text, True, key_color)
                menu_canvas.blit(lbl_key, (key_x + (key_box_w // 2) - (lbl_key.get_width() // 2),
                                            ry + (key_box_h // 2) - (lbl_key.get_height() // 2)))

        _draw_remap_group(
            REMOTE_REMAP_ACTIONS,
            [(remote_sub1_label_x, remote_sub1_key_x), (remote_sub2_label_x, remote_sub2_key_x)],
            remote_rows_per_col,
            is_capturing and not is_number_capture,
        )
        _draw_remap_group(
            NUMBER_REMAP_ACTIONS,
            [(number_label_x, number_key_x)],
            len(NUMBER_REMAP_ACTIONS),
            is_capturing and is_number_capture,
        )

        btn_h = 40
        btn_pad_x = 28
        btn_text_y_offset = (btn_h // 2) - (f_ch_btn.get_height() // 2)
        btn_y = content_y + content_h - MENU_CLOSE_BUTTON_PLACE[1]

        prompt_y = btn_y - 28
        if is_capturing:
            active_set = NUMBER_REMAP_ACTIONS if is_number_capture else REMOTE_REMAP_ACTIONS
            cur_action_label = active_set[capture_idx][1]
            f_prompt = _get_font("Courier New", 17, bold=True)
            _remap_reject_flash = app_state.get("_remap_reject_flash")
            _remap_reject_active = (
                _remap_reject_flash is not None
                and (pygame.time.get_ticks() - _remap_reject_flash) < 2000
            )
            if _remap_reject_active:
                _reject_key  = app_state.get("_remap_reject_key")
                _reject_name = _remote_key_label(_reject_key) if _reject_key is not None else "KEY"
                prompt_txt = f_prompt.render(
                    f"\u26a0  {_reject_name} is already used — remap that action first or pick a different key",
                    True, COLOR_MENU_WARNING_RED)
            else:
                prompt_txt = f_prompt.render(
                    f"Press a key for: {cur_action_label}   "
                    f"(WASD/arrows not allowed)", True, COLOR_ARCADE_GOLD)
            menu_canvas.blit(prompt_txt, (remote_sub1_label_x, prompt_y))

        bx_remote = remote_sub1_label_x
        is_remote_focused = (not is_capturing) and rr_sel == 0
        remote_bg = COLOR_MENU_BUTTON_BLUE if layer != "NUMBER_REMAP_CAPTURE" else COLOR_MENU_BUTTON_BLUE_DIM
        remote_lbl = f_ch_btn.render("Remapping..." if layer == "REMOTE_REMAP_CAPTURE" else "Remap Remote", True, TEXT_WHITE)
        remote_btn_w = remote_lbl.get_width() + (btn_pad_x * 2)
        menu_skin.rect(menu_canvas, remote_bg, (bx_remote, btn_y, remote_btn_w, btn_h), border_radius=box_radius)
        if not is_capturing:
            _mouse_menu((bx_remote, btn_y, remote_btn_w, btn_h), "REMOTE_REMAP_LIST", 0)
        if is_remote_focused or layer == "REMOTE_REMAP_CAPTURE":
            _aa_rounded_rect(menu_canvas, NEON_GREEN, (bx_remote, btn_y, remote_btn_w, btn_h), focus_thickness, border_radius=box_radius)
        menu_canvas.blit(remote_lbl, (bx_remote + (remote_btn_w // 2) - (remote_lbl.get_width() // 2), btn_y + btn_text_y_offset))

        is_numbers_focused = (not is_capturing) and rr_sel == 1
        numbers_bg = COLOR_MENU_BUTTON_BLUE if layer != "REMOTE_REMAP_CAPTURE" else COLOR_MENU_BUTTON_BLUE_DIM
        numbers_lbl = f_ch_btn.render("Remapping..." if layer == "NUMBER_REMAP_CAPTURE" else "Remap Numbers", True, TEXT_WHITE)
        numbers_btn_w = numbers_lbl.get_width() + (btn_pad_x * 2)
        bx_numbers = cx + (content_w // 2) - (numbers_btn_w // 2)
        menu_skin.rect(menu_canvas, numbers_bg, (bx_numbers, btn_y, numbers_btn_w, btn_h), border_radius=box_radius)
        if not is_capturing:
            _mouse_menu((bx_numbers, btn_y, numbers_btn_w, btn_h), "REMOTE_REMAP_LIST", 1)
        if is_numbers_focused or layer == "NUMBER_REMAP_CAPTURE":
            _aa_rounded_rect(menu_canvas, NEON_GREEN, (bx_numbers, btn_y, numbers_btn_w, btn_h), focus_thickness, border_radius=box_radius)
        menu_canvas.blit(numbers_lbl, (bx_numbers + (numbers_btn_w // 2) - (numbers_lbl.get_width() // 2), btn_y + btn_text_y_offset))

        _reset_mid = (bx_numbers + numbers_btn_w + _menu_close_rect(cx, content_w, content_y, content_h).x) // 2
        _reset_rect = _draw_reset_button(menu_canvas, _reset_mid, btn_y, not is_capturing and rr_sel == menu_nav.REMAP_RESET, f_ch_btn, NEON_GREEN)
        if not is_capturing:
            _mouse_menu(tuple(_reset_rect), "REMOTE_REMAP_LIST", menu_nav.REMAP_RESET)

        is_cl_focused = (not is_capturing) and rr_sel == menu_nav.REMAP_CLOSE
        close_btn_y = btn_y

        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_cl_focused, f_ch_btn, NEON_GREEN,
                         mouse_state=None if is_capturing else {"menu_layer": "REMOTE_REMAP_LIST", "menu_selection_index": menu_nav.REMAP_CLOSE})

    # ========================================================================
    # SECTION: System tab: server menu
    # ========================================================================

    elif active_tab == "System" and layer == "SERVER_MENU":
        box_radius = 4
        focus_thickness = SELECTION_BORDER_WIDTH
        label_padding_x = 35

        srv_sel = cur_sel
        server_role = db.config.get("server_role") if db is not None else None
        # WARNING: owner 2026-11-11: with Kiosk on the Server section (its role button, boxes and side buttons) is greyed and cannot be used; the User section works.
        _kiosk_srv = kiosk_is_on(db)
        _manage_servers_visible = server_role == "server" and not _kiosk_srv
        _pick_server_visible = server_role == "user"

        hdr = _menu_title_surface("Server Menu")
        _blit_menu_title(menu_canvas, hdr, cx + (content_w - hdr.get_width()) // 2, content_y + MENU_TITLE_TOP_PX)

        f_card_title = _get_font("Courier New", MENU_LABEL_FONT_PX, bold=True)

        # WARNING: the Server and User buttons share one width, sized for the longest label ("Server (ACTIVE)"); keep their indexes 0 and 1 so the arrow keys still move between them. The highlight is drawn on every cell, greyed ones too, because the arrow keys reach all of them; only Enter ignores a greyed one.
        role_btn_w = max(f_card_title.size(label)[0] for label in ("Server (ACTIVE)", "User (ACTIVE)")) + 90
        role_btn_h = 56
        role_btn_x = cx + label_padding_x
        role_btn_y = content_y + MENU_TITLE_TOP_PX + hdr.get_height() + 16

        _srv_mouse = not app_state.get("editing_server_slot_name", False)

        def _draw_role_button(y, sel_idx, role_id, title):
            is_focused = srv_sel == sel_idx
            if _srv_mouse:
                _mouse_menu((role_btn_x, y, role_btn_w, role_btn_h), "SERVER_MENU", sel_idx)
            is_selected = server_role == role_id
            _role_grey = _kiosk_srv and role_id == "server"
            bg = COLOR_MENU_CARD_GREYED if _role_grey else (COLOR_MENU_BUTTON_BLUE if is_selected else COLOR_MENU_CARD)
            menu_skin.rect(menu_canvas, bg, (role_btn_x, y, role_btn_w, role_btn_h), border_radius=8)
            border_col = NEON_GREEN if is_focused else (COLOR_MENU_CARD_EDGE_GREYED if _role_grey else (COLOR_MENU_RADIO_SELECTED_EDGE if is_selected else COLOR_MENU_CARD_EDGE))
            menu_skin.rect(menu_canvas, border_col, (role_btn_x, y, role_btn_w, role_btn_h), focus_thickness if is_focused else 2, border_radius=8)
            _dot_c = (role_btn_x + 24, y + role_btn_h // 2)
            if is_selected:
                menu_skin.circle(menu_canvas, NEON_GREEN, _dot_c, 8)
            else:
                menu_skin.circle(menu_canvas, COLOR_MENU_CARD_EDGE, _dot_c, 8, 2)
            label = f_card_title.render(title + (" (ACTIVE)" if is_selected else ""), True, COLOR_MENU_CARD_TEXT_GREYED if _role_grey else (NEON_GREEN if is_selected else TEXT_WHITE))
            menu_canvas.blit(label, (role_btn_x + 44, y + (role_btn_h - label.get_height()) // 2))

        # SECTION: six boxes under each role button (2 rows x 3 columns, a scroll bar on each); the role that is not active is greyed out
        _slot_ids = getattr(db, "SERVER_SLOT_IDS", tuple(f"server{i}" for i in range(1, 7))) if db is not None else tuple(f"server{i}" for i in range(1, 7))
        _slot_names = dict(db.config.get("server_slots", {})) if db is not None else {}
        _scan_entries = app_state.get("user_scan_entries") or []
        _scan_pick = app_state.get("user_scan_pick", 0)
        _slot_cols = 3
        _slot_visible_rows = 2
        _slot_gap = 8
        _slot_h = 40
        _slot_view_h = _slot_visible_rows * _slot_h + (_slot_visible_rows - 1) * _slot_gap
        _slot_w = 234
        _server_pick = (db.config.get("server_menu_pick") if db is not None else None) or _slot_ids[0]
        _bar_w = 8
        _span_bottom = content_y + content_h - MENU_CLOSE_BUTTON_PLACE[1] + 40
        _even_gap = (_span_bottom - role_btn_y - (role_btn_h * 2 + _slot_view_h * 2 + 40)) // 4
        # WARNING: server names use the same size as the menu's buttons so they read on a CRT; a name too long for its box is cut short with two dots instead of shrinking.
        f_slot = _get_font("Courier New", MENU_BUTTON_FONT_PX)
        _slot_text_w = _slot_w - 38 - 8
        _side_w = f_ch_btn.size("Manage Server")[0] + 28

        def _draw_side_button(x, y, label, live, focused, fill=None, lit=False, sel=None):
            if sel is not None and _srv_mouse:
                _mouse_menu((x, y, _side_w, _slot_h), "SERVER_MENU", sel)
            menu_skin.rect(menu_canvas, NEON_GREEN if lit else (fill or COLOR_MENU_CARD) if live else COLOR_MENU_CARD_GREYED, (x, y, _side_w, _slot_h), border_radius=box_radius)
            menu_skin.rect(menu_canvas, NEON_GREEN if focused else (COLOR_MENU_CARD_EDGE if live else COLOR_MENU_CARD_EDGE_GREYED), (x, y, _side_w, _slot_h), focus_thickness, border_radius=box_radius)
            lbl = f_ch_btn.render(label, True, COLOR_MENU_TEXT_ON_LIT if lit else TEXT_WHITE if live else COLOR_MENU_CARD_TEXT_GREYED)
            menu_canvas.blit(lbl, (x + (_side_w - lbl.get_width()) // 2, y + (_slot_h - lbl.get_height()) // 2))

        _group_y = role_btn_y
        for _role_id, _role_idx in (("server", 0), ("user", 1)):
            _draw_role_button(_group_y, _role_idx, _role_id, "Server" if _role_id == "server" else "User")
            _is_server = _role_id == "server"
            _filled = len(_slot_names) if _is_server else len(_scan_entries)
            _total = 6 if _filled < 6 else -(-(_filled + 1) // _slot_cols) * _slot_cols
            _rows = _total // _slot_cols
            _scrolls = _rows > _slot_visible_rows
            _first_row = max(0, min(int(app_state.get(f"server_menu_scroll_{_role_id}", 0)), _rows - _slot_visible_rows))
            _greyed = (server_role is not None and server_role != _role_id) or (_kiosk_srv and _is_server)
            _view_y = _group_y + role_btn_h + _even_gap
            _slots_right = role_btn_x + _slot_w * _slot_cols + _slot_gap * (_slot_cols - 1) + 6 + _bar_w
            for _i in range(_first_row * _slot_cols, min(_total, (_first_row + _slot_visible_rows) * _slot_cols)):
                _sx = role_btn_x + (_i % _slot_cols) * (_slot_w + _slot_gap)
                _sy = _view_y + (_i // _slot_cols - _first_row) * (_slot_h + _slot_gap)
                if _is_server:
                    _text = (_slot_names.get(_slot_ids[_i]) or f"Server {_i + 1}") if _i < len(_slot_ids) else ""
                    _chosen = _i < len(_slot_ids) and _slot_ids[_i] == _server_pick
                    _is_focus = srv_sel == menu_nav.SERVER_MENU_BOX_BASE + _i
                else:
                    _text = _scan_entries[_i]["name"] if _i < len(_scan_entries) else ""
                    _chosen = bool(_scan_entries) and _i == _scan_pick
                    _is_focus = srv_sel == menu_nav.SERVER_MENU_USER_BASE + _i
                menu_skin.rect(menu_canvas, COLOR_MENU_CARD_GREYED if _greyed else COLOR_MENU_CARD, (_sx, _sy, _slot_w, _slot_h), border_radius=6)
                if _srv_mouse:
                    _mouse_menu((_sx, _sy, _slot_w, _slot_h), "SERVER_MENU", (menu_nav.SERVER_MENU_BOX_BASE if _is_server else menu_nav.SERVER_MENU_USER_BASE) + _i)
                menu_skin.rect(menu_canvas, COLOR_MENU_CARD_EDGE_GREYED if _greyed else COLOR_MENU_CARD_EDGE, (_sx, _sy, _slot_w, _slot_h), 1, border_radius=6)
                # WARNING: owner 2026-11-10: the server Manage Server opened (the active one) shows the banner picture over its whole box in place of its name and the old (EDIT) mark; its dot and dot ring are drawn on top of the banner where they always are, and Rename is greyed while it is open.
                _banner = None
                _is_open_slot = (_is_server and not _greyed and _i < len(_slot_ids) and db is not None
                                 and _slot_ids[_i] == db.config.get("active_server_slot"))
                if _is_open_slot and not app_state.get("editing_server_slot_name", False):
                    _banner = _manage_banner(_slot_w - 2 * MANAGE_BANNER_GAP_PX, _slot_h - 2 * MANAGE_BANNER_GAP_PX)
                    if _banner is not None:
                        menu_canvas.blit(_banner, (_sx + MANAGE_BANNER_GAP_PX, _sy + MANAGE_BANNER_GAP_PX))
                if _is_focus:
                    _draw_highlight_rect(menu_canvas, NEON_GREEN, (_sx, _sy, _slot_w, _slot_h), focus_thickness, border_radius=6)
                _renaming_this = _is_server and app_state.get("editing_server_slot_name", False) and _i < len(_slot_ids) and app_state.get("server_slot_name_target_slot_id") == _slot_ids[_i]
                _all_picked = False
                if _renaming_this:
                    _text = app_state.get("server_slot_name_buffer", "")
                    _all_picked = app_state.get("server_slot_name_all_selected", False)
                    if _all_picked:
                        menu_skin.rect(menu_canvas, NEON_GREEN, (_sx + 34, _sy + 6, f_slot.size(_text)[0] + 8, _slot_h - 12), border_radius=3)
                    else:
                        _text += "_" if (pygame.time.get_ticks() // 500) % 2 == 0 else ""
                if _text or _renaming_this:
                    _dot_c = (_sx + 20, _sy + _slot_h // 2)
                    if _chosen:
                        menu_skin.circle(menu_canvas, COLOR_MENU_CARD_EDGE_GREYED if _greyed else NEON_GREEN, _dot_c, 7)
                    else:
                        menu_skin.circle(menu_canvas, COLOR_MENU_CARD_EDGE_GREYED if _greyed else COLOR_MENU_CARD_EDGE, _dot_c, 7, 2)
                    # WARNING: owner 2026-11-11: the round border and the banner belong to the server Manage Server opened and stay on it while another name is clicked (only the centre dot follows the click); they move to the clicked server once Manage Server is pressed for it.
                    if _is_open_slot:
                        menu_skin.circle(menu_canvas, NEON_GREEN, _dot_c, 11, 2)
                if _text and _banner is None:
                    while len(_text) > 1 and f_slot.size(_text)[0] > _slot_text_w:
                        _text = _text[:-3] + ".." if len(_text) > 3 else _text[:-1]
                    _lbl = f_slot.render(_text, True, COLOR_MENU_WARNING_RED if (_renaming_this and app_state.get("server_slot_name_taken", False)) else COLOR_MENU_TEXT_ON_LIT if _all_picked else COLOR_MENU_CARD_TEXT_GREYED if _greyed else TEXT_WHITE)
                    menu_canvas.blit(_lbl, (_sx + 38, _sy + (_slot_h - _lbl.get_height()) // 2))
                    # WARNING: (EDIT) marks the server Manage Server opened (the active one) and shows only while the Server role is in use and only when it fits beside the name, so it goes away on User and never covers a name.
                    if (_is_server and not _greyed and not _renaming_this and _i < len(_slot_ids)
                            and db is not None and _slot_ids[_i] == db.config.get("active_server_slot")):
                        _edit = f_slot.render("(EDIT)", True, NEON_GREEN)
                        if _lbl.get_width() + 10 + _edit.get_width() <= _slot_text_w:
                            menu_canvas.blit(_edit, (_sx + _slot_w - 8 - _edit.get_width(), _sy + (_slot_h - _edit.get_height()) // 2))
            _bar_x = _slots_right - _bar_w
            menu_skin.rect(menu_canvas, COLOR_MENU_CARD_EDGE_GREYED, (_bar_x, _view_y, _bar_w, _slot_view_h), border_radius=4)
            _thumb_h = max(20, _slot_view_h * _slot_visible_rows // max(_rows, _slot_visible_rows))
            _thumb_y = _view_y + ((_slot_view_h - _thumb_h) * _first_row // (_rows - _slot_visible_rows) if _scrolls else 0)
            menu_skin.rect(menu_canvas, COLOR_MENU_CARD_EDGE_GREYED if _greyed else NEON_GREEN, (_bar_x, _thumb_y, _bar_w, _thumb_h), border_radius=4)

            _side_x = _slots_right + 18
            _row_two_y = _view_y + _slot_h + _slot_gap
            _btn_live = _manage_servers_visible if _is_server else _pick_server_visible
            _draw_side_button(_side_x, _view_y, "Manage Server" if _is_server else "Server Scan", _btn_live, srv_sel == (menu_nav.SERVER_MENU_MANAGE if _is_server else menu_nav.SERVER_MENU_SCAN),
                              sel=menu_nav.SERVER_MENU_MANAGE if _is_server else menu_nav.SERVER_MENU_SCAN)
            if _is_server:
                _draw_side_button(_side_x, _row_two_y, "Rename", _btn_live and not (db is not None and db.config.get("active_server_slot")), srv_sel == menu_nav.SERVER_MENU_RENAME, lit=app_state.get("editing_server_slot_name", False),
                                  sel=menu_nav.SERVER_MENU_RENAME)
                _draw_side_button(_side_x, _row_two_y + _slot_h + _slot_gap, "Reset Server", _btn_live, srv_sel == menu_nav.SERVER_MENU_RESET, COLOR_BUTTON_CLEAR, sel=menu_nav.SERVER_MENU_RESET)
            else:
                _draw_side_button(_side_x, _row_two_y, "Pick Server", _btn_live, srv_sel == menu_nav.SERVER_MENU_PICK, sel=menu_nav.SERVER_MENU_PICK)
            _group_y = _view_y + _slot_view_h + _even_gap

        _draw_shared_button(menu_canvas, _menu_clear_rect(cx, content_y, content_h), COLOR_BUTTON_CLEAR, "Clear User Choice", srv_sel == menu_nav.SERVER_MENU_CLEAR, f_ch_btn, NEON_GREEN)
        if _srv_mouse:
            _mouse_menu(_menu_clear_rect(cx, content_y, content_h), "SERVER_MENU", menu_nav.SERVER_MENU_CLEAR)

        btn_y = content_y + content_h - MENU_CLOSE_BUTTON_PLACE[1]

        is_cl_focused = srv_sel == menu_nav.SERVER_MENU_CLOSE
        close_btn_y = btn_y

        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_cl_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "SERVER_MENU", "menu_selection_index": menu_nav.SERVER_MENU_CLOSE} if _srv_mouse else None)

    # ========================================================================
    # SECTION: Channels tab: channel list
    # ========================================================================

    elif active_tab == "Channels" and layer in ("CHANNEL_LIST", "TAB_SELECTION"):
        box_radius = 4
        focus_thickness = SELECTION_BORDER_WIDTH

        cols = 4
        rows_per_page = 5
        cell_w, cell_h = 225, 62
        x_pad, y_pad = 14, 13
        cell_radius = 8

        filtered_channels_list = [i for i in range(5, 45)]
        total_channels = len(filtered_channels_list)

        PAGE_SIZE = cols * rows_per_page
        num_pages = max(1, (total_channels + PAGE_SIZE - 1) // PAGE_SIZE)
        if layer == "CHANNEL_LIST" and cur_sel < total_channels:
            channels_page = min(cur_sel // PAGE_SIZE, num_pages - 1)
            app_state["channels_tab_page"] = channels_page
        else:
            channels_page = min(app_state.get("channels_tab_page", 0), num_pages - 1)
        page_start = channels_page * PAGE_SIZE
        page_items = filtered_channels_list[page_start:page_start + PAGE_SIZE]

        grid_w_total = (cell_w * cols) + (x_pad * (cols - 1))
        grid_start_x = cx + (content_w // 2) - (grid_w_total // 2)
        grid_start_y = content_y + 20

        cell_text_y_offset = (cell_h // 2) - (f_ch_label.get_height() // 2)
        cell_text_x_offset = (cell_w - f_ch_label.size("Channel 00")[0]) // 2

        _on_air_key = str(app_state.get("current_channel", "")).zfill(2)
        # WARNING: owner 2026-11-29: the channel on air is an off shade of the button colour, never the highlight colour, or the highlight border and the scan bar vanish on it.
        _on_air_color = COLOR_CHANNEL_ON_AIR

        for local_idx, ch_num in enumerate(page_items):
            idx = page_start + local_idx
            r_pos = local_idx // cols
            c_pos = local_idx % cols

            cell_x = grid_start_x + c_pos * (cell_w + x_pad)
            cell_y = grid_start_y + r_pos * (cell_h + y_pad)

            is_ch_highlighted = (layer == "CHANNEL_LIST" and cur_sel == idx)

            current_lookup_key = str(ch_num).zfill(2)
            if db is not None and current_lookup_key in db.channels_db:
                _channel_info = db.channels_db[current_lookup_key]
                ch_active = _channel_info.get("active", True)
                ch_server_locked = bool(_channel_info.get("server_locked", False))
            else:
                ch_active = False
                ch_server_locked = False

            dot_color = OFF_GREEN if ch_active else OFF_RED
            # WARNING: owner 2026-11-11: a server channel is not greyed; its button is the same colour a normal channel would have (on-air or plain) only duller, with SERVER stamped on it.
            cell_bg = COLOR_MENU_BUTTON
            cell_face = _on_air_color if _on_air_key == current_lookup_key else (0, 0, 0)
            if ch_server_locked:
                cell_bg = tuple(int(_c * CHANNEL_SERVER_CELL_BRIGHTNESS) for _c in cell_bg[:3])
                cell_face = tuple(int(_c * CHANNEL_SERVER_CELL_BRIGHTNESS) for _c in cell_face[:3])

            # WARNING: owner 2026-12-10 ("update my channel buttons to resemble the games tab buttons", then "yes make the change i like that", then "no keep the border blue, i want the black center to go grey"): each channel is a tile like a console's: the glowing blue rim, a black face (grey for the channel on air), the light in the top right corner and the tile's rounder highlight.
            menu_skin.rect(menu_canvas, cell_bg, (cell_x, cell_y, cell_w, cell_h), border_radius=CHANNEL_TILE_RADIUS)
            menu_skin.mark_tile(menu_canvas, (cell_x, cell_y, cell_w, cell_h))
            _mouse_menu((cell_x, cell_y, cell_w, cell_h), "CHANNEL_LIST", idx)
            if is_ch_highlighted:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (cell_x, cell_y, cell_w, cell_h), focus_thickness, border_radius=CHANNEL_TILE_RADIUS)
            menu_skin.rect(menu_canvas, cell_face, (cell_x + CHANNEL_TILE_FACE_INSET, cell_y + CHANNEL_TILE_FACE_INSET,
                                                    cell_w - 2 * CHANNEL_TILE_FACE_INSET, cell_h - 2 * CHANNEL_TILE_FACE_INSET), border_radius=4)

            lbl_ch_name = f_ch_label.render(f"Channel {str(ch_num).zfill(2)}", True, TEXT_WHITE)
            if ch_server_locked:
                # WARNING: owner 2026-12-25 (screenshot of Channel 05 and 09: "i dont like how these get pushed out of its area. Change to SERVER to be of the right of the Channel ## text and make it smaller if needed to fit. but just the server text"): SERVER sits on the name's line, to its right; the two are centred together between the tile's face edge and the light, and only the label is made smaller, down to CHANNEL_SERVER_LABEL_MIN_PX, to fit; the owner then chose "SRV" (CHANNEL_SERVER_LABEL_TEXT) at the menu minimum over a 10 px SERVER.
                _row_left = cell_x + CHANNEL_TILE_FACE_INSET + CHANNEL_SERVER_LABEL_GAP_PX
                _row_right = cell_x + cell_w - CHANNEL_TILE_LIGHT_INSET - CHANNEL_TILE_LIGHT_RADIUS - CHANNEL_SERVER_LABEL_GAP_PX
                _room = _row_right - _row_left - lbl_ch_name.get_width() - CHANNEL_SERVER_LABEL_GAP_PX
                _server_px = CHANNEL_SERVER_LABEL_MIN_PX
                for _server_px in range(CHANNEL_SERVER_LABEL_MAX_PX, CHANNEL_SERVER_LABEL_MIN_PX - 1, -1):
                    if _get_font("Courier New", _server_px, bold=True).size(CHANNEL_SERVER_LABEL_TEXT)[0] <= _room:
                        break
                lbl_server = _get_font("Courier New", _server_px, bold=True).render(CHANNEL_SERVER_LABEL_TEXT, True, COLOR_MENU_SERVER_LABEL)
                _row_w = lbl_ch_name.get_width() + CHANNEL_SERVER_LABEL_GAP_PX + lbl_server.get_width()
                _name_x = _row_left + max(0, (_row_right - _row_left - _row_w) // 2)
                _name_y = cell_y + cell_text_y_offset
                menu_canvas.blit(lbl_ch_name, (_name_x, _name_y))
                menu_canvas.blit(lbl_server, (_name_x + lbl_ch_name.get_width() + CHANNEL_SERVER_LABEL_GAP_PX,
                                              _name_y + (lbl_ch_name.get_height() - lbl_server.get_height()) // 2))
            else:
                menu_canvas.blit(lbl_ch_name,
                                 (cell_x + (cell_w - lbl_ch_name.get_width()) // 2, cell_y + cell_text_y_offset))

            # WARNING: owner 2026-12-09: "green and red dot for the channel dot for on and off" (menu_skin.draw_light), in the tile's top right corner like a console's since 2026-12-10; the plain dot only when a picture is missing.
            _light_xy = (cell_x + cell_w - CHANNEL_TILE_LIGHT_INSET, cell_y + CHANNEL_TILE_LIGHT_INSET)
            if not menu_skin.draw_light(menu_canvas, _light_xy, CHANNEL_TILE_LIGHT_RADIUS, ch_active):
                menu_skin.circle(menu_canvas, dot_color, _light_xy, CHANNEL_TILE_LIGHT_RADIUS)

            _scan_progress = app_state.get("_channel_scan_progress", {}).get(current_lookup_key)
            # WARNING: the scan snapshot is built slowly in the background, so for a while after start (or after a different channel file is loaded) no channel has a count yet; each active channel shows the shortest bar until the first count is published, so a channel never looks like it is not loading. A channel with nothing to scan loses the bar at that first count.
            if _scan_progress is None and not app_state.get("_channel_scan_progress_ready", False):
                _scan_progress = (0, 1)
            # WARNING: owner 2026-11-14: the bar counts the same way in regular, profile and user mode, so a server's channels show it too.
            if _scan_progress and ch_active:
                _scan_done, _scan_total = _scan_progress
                if _scan_total > 0 and _scan_done < _scan_total:
                    _bar_max_w = cell_w - 2 * cell_radius
                    _bar_w = min(_bar_max_w, max(CHANNEL_SCAN_BAR_MIN_PX, int(_bar_max_w * _scan_done / _scan_total)))
                    _bar_x = cell_x + cell_radius
                    _bar_y = cell_y + cell_h - CHANNEL_SCAN_BAR_HEIGHT_PX
                    _halo_color = tuple(int(cell_bg[_c] + (NEON_GREEN[_c] - cell_bg[_c]) * CHANNEL_SCAN_BAR_HALO_MIX)
                                        for _c in range(3))
                    _head_color = tuple(int(NEON_GREEN[_c] + (255 - NEON_GREEN[_c]) * 0.5) for _c in range(3))
                    menu_skin.rect(menu_canvas, _halo_color, (_bar_x, _bar_y - 1, _bar_w, 1))
                    menu_skin.rect(menu_canvas, NEON_GREEN, (_bar_x, _bar_y, _bar_w, CHANNEL_SCAN_BAR_HEIGHT_PX))
                    _head_w = min(CHANNEL_SCAN_BAR_HEAD_PX, _bar_w)
                    menu_skin.rect(menu_canvas, _head_color,
                                     (_bar_x + _bar_w - _head_w, _bar_y, _head_w, CHANNEL_SCAN_BAR_HEIGHT_PX))

        grid_bottom_y = grid_start_y + (rows_per_page * (cell_h + y_pad)) - y_pad

        arrow_btn_w, arrow_btn_h = 56, 38
        arrow_btn_x = grid_start_x + grid_w_total - arrow_btn_w
        arrow_btn_y = grid_bottom_y + 14
        is_arrow_focused = (layer == "CHANNEL_LIST" and cur_sel == 42)
        arrow_bg = COLOR_MENU_ON_BLUE_EDGE if is_arrow_focused else COLOR_MENU_ON_BLUE
        _mouse_menu((arrow_btn_x, arrow_btn_y, arrow_btn_w, arrow_btn_h), "CHANNEL_LIST", 42)
        arrow_char = "\u25ba" if channels_page == 0 else "\u25c4"
        draw_page_arrow(menu_canvas, (arrow_btn_x, arrow_btn_y, arrow_btn_w, arrow_btn_h), "right" if channels_page == 0 else "left",
                        lambda: menu_skin.rect(menu_canvas, arrow_bg, (arrow_btn_x, arrow_btn_y, arrow_btn_w, arrow_btn_h), border_radius=6),
                        arrow_char, f_ch_btn, TEXT_WHITE, button_color=arrow_bg)
        if is_arrow_focused:
            _draw_highlight_rect(menu_canvas, NEON_GREEN,
                             (arrow_btn_x, arrow_btn_y, arrow_btn_w, arrow_btn_h), SELECTION_BORDER_WIDTH, border_radius=6)

        page_lbl = f_ch_btn.render(f"{channels_page + 1}/{num_pages}", True, TEXT_WHITE)
        menu_canvas.blit(page_lbl, (arrow_btn_x - page_lbl.get_width() - 14,
                                     arrow_btn_y + (arrow_btn_h - page_lbl.get_height()) // 2))

        is_close_focused = (layer == "CHANNEL_LIST" and cur_sel == 99)
        close_btn_y = content_y + content_h - 52

        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "CHANNEL_LIST", "menu_selection_index": 99})

        _settings_btn_w = 150
        _settings_btn_h = box_h_43
        _settings_btn_x = grid_start_x
        _settings_btn_y = arrow_btn_y + arrow_btn_h - _settings_btn_h
        _settings_focused = layer == "CHANNEL_LIST" and cur_sel == 43
        _settings_bg = COLOR_MENU_ON_BLUE_EDGE if _settings_focused else COLOR_MENU_ON_BLUE
        menu_skin.rect(menu_canvas, _settings_bg,
                         (_settings_btn_x, _settings_btn_y, _settings_btn_w, _settings_btn_h), border_radius=5)
        _mouse_menu((_settings_btn_x, _settings_btn_y, _settings_btn_w, _settings_btn_h), "CHANNEL_LIST", 43)
        if _settings_focused:
            _aa_rounded_rect(menu_canvas, NEON_GREEN,
                             (_settings_btn_x, _settings_btn_y, _settings_btn_w, _settings_btn_h),
                             SELECTION_BORDER_WIDTH, border_radius=5)
        _settings_lbl = f_ch_btn.render("Settings", True, TEXT_WHITE)
        menu_canvas.blit(_settings_lbl,
                         (_settings_btn_x + (_settings_btn_w - _settings_lbl.get_width()) // 2,
                          _settings_btn_y + (_settings_btn_h - _settings_lbl.get_height()) // 2))

    # ========================================================================
    # SECTION: Channels tab: settings sub-menu
    # ========================================================================

    elif active_tab == "Channels" and layer == "CHANNEL_SETTINGS_SUB_MENU":

        lbl_hdr = _menu_title_surface("Channels \u2014 Settings")

        _cs_row_labels = {
            "scan_lines": "Scan Lines",
            "static_noise": "Static Noise",
            "warp_screen": "Warp Screen",
            "reception_lines": "Reception Lines",
            "bezel_toggle": "CRT TV Bezels",
            "boot_anim": "Boot Anim",
        }
        _cs_rows = get_channels_settings_menu_rows(db, app_state)
        _cs_cur_row = app_state.get("menu_selection_index", 0)
        _bezel_on = bool(db.config.get("fake_43_border_enabled", False)) if db is not None else False
        _bezel_style_n = media.bezel_style_count() if db is not None else 1

        _cs_bar_pad = 36
        _cs_bar_w = max(f_ch_label.size(_lbl)[0] for _lbl in _cs_row_labels.values()) + _cs_bar_pad
        _cs_row_content_w = _cs_bar_w + 20 + pill_w
        _cs_bstyle_box_w = 18 + max(f_ch_btn.size("Option %d" % _n)[0] for _n in range(1, max(_bezel_style_n, 1) + 1))
        _cs_bezel_row_w = _cs_row_content_w + 20 + _cs_bstyle_box_w

        _cs_bezel_style_select_idx = _cs_rows.index("bezel_style_select") if "bezel_style_select" in _cs_rows else None
        _cs_columns = [
            [(_cs_rows.index(_rid), _rid) for _rid in ("bezel_toggle", "warp_screen", "boot_anim") if _rid in _cs_rows],
            [(_cs_rows.index(_rid), _rid) for _rid in ("static_noise", "reception_lines", "scan_lines") if _rid in _cs_rows],
        ]


        _cs_grid_rows_tall = max((len(_c) for _c in _cs_columns), default=0)
        _cs_total_rows = _cs_grid_rows_tall
        _cs_title_y = content_y + CHANNEL_SETTINGS_TITLE_TOP_PX
        _cs_area_top = _cs_title_y + lbl_hdr.get_height()
        _cs_area_bottom = content_y + content_h - CHANNEL_SETTINGS_BOTTOM_RESERVED_PX
        _cs_even_gap = (_cs_area_bottom - _cs_area_top - _cs_total_rows * box_h_43) // (_cs_total_rows + 1)
        _cs_gap = max(CHANNEL_SETTINGS_HEADER_GAP_PX // 2, _cs_even_gap)

        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, _cs_title_y)
        _cs_top_y = _cs_area_top + _cs_gap

        _cs_block_ws = [
            max(((_cs_bezel_row_w if (_rid == "bezel_toggle" and _cs_bezel_style_select_idx is not None) else _cs_row_content_w)
                 for _i, _rid in _col), default=0)
            for _col in _cs_columns
        ]
        _cs_col_gap = 90
        _cs_side_margin = (content_w - sum(_cs_block_ws) - _cs_col_gap) // 2

        for _cs_col_idx, _cs_col_entries in enumerate(_cs_columns):
            if not _cs_col_entries:
                continue
            if _cs_col_idx == 0:
                _cs_col_x = cx + _cs_side_margin
            else:
                _cs_col_x = cx + _cs_side_margin + _cs_block_ws[0] + _cs_col_gap
            _cs_pill_x = _cs_col_x + _cs_bar_w + 20

            for _cs_pos, (_cs_idx, _cs_row_id) in enumerate(_cs_col_entries):
                _cs_focused = _cs_cur_row == _cs_idx
                _cs_bar_y = _cs_top_y + _cs_pos * (box_h_43 + _cs_gap)

                _cs_row_greyed = _cs_row_id == "warp_screen" and _warp_needs_a_bezel(db)
                menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if _cs_row_greyed else COLOR_MENU_BUTTON, (_cs_col_x, _cs_bar_y, _cs_bar_w, box_h_43), border_radius=6)
                _mouse_menu((_cs_col_x, _cs_bar_y, _cs_bar_w + 20 + pill_w, box_h_43), "CHANNEL_SETTINGS_SUB_MENU", _cs_idx)
                if _cs_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_cs_col_x, _cs_bar_y, _cs_bar_w, box_h_43), SELECTION_BORDER_WIDTH, border_radius=6)

                _cs_label = _cs_row_labels.get(_cs_row_id, _cs_row_id)
                _cs_lbl_surf = f_ch_label.render(_cs_label, True, COLOR_MENU_TEXT_GREYED if _cs_row_greyed else TEXT_WHITE)
                menu_canvas.blit(_cs_lbl_surf, (_cs_col_x + (_cs_bar_w - _cs_lbl_surf.get_width()) // 2,
                                                 _cs_bar_y + (box_h_43 - _cs_lbl_surf.get_height()) // 2))

                _cs_config_key = {
                    "scan_lines": "fake_43_scanlines_enabled",
                    "static_noise": "fake_static_noise_enabled",
                    "warp_screen": "warp_screen_enabled",
                    "reception_lines": "fake_reception_lines_enabled",
                    "bezel_toggle": "fake_43_border_enabled",
                    "boot_anim": "boot_anim_enabled",
                }.get(_cs_row_id)
                _cs_on = bool(db.config.get(_cs_config_key, False)) if (db is not None and _cs_config_key) else False
                _cs_disabled = _cs_config_key is not None and (_mode_locks(_cs_config_key) or (_cs_row_id == "warp_screen" and _warp_needs_a_bezel(db)))
                if _cs_disabled:
                    _cs_on = False
                _pill_y = _cs_bar_y + (box_h_43 - pill_h) // 2
                if _cs_disabled:
                    _pill_col = COLOR_MENU_BUTTON_GREYED
                else:
                    _pill_col = OFF_GREEN if _cs_on else COLOR_MENU_SWITCH_OFF
                menu_skin.rect(menu_canvas, _pill_col, (_cs_pill_x, _pill_y, pill_w, pill_h), border_radius=12)
                _handle_x = _cs_pill_x + pill_w - 12 if _cs_on else _cs_pill_x + 12
                menu_skin.circle(menu_canvas, COLOR_MENU_DISABLED_GREY if _cs_disabled else TEXT_WHITE,
                                   (_handle_x, _pill_y + pill_h // 2), 9)

                if _cs_row_id == "bezel_toggle" and _cs_bezel_style_select_idx is not None:
                    _cs_bstyle_focused = (_cs_cur_row == _cs_bezel_style_select_idx)
                    _bezel_style_val = db.config.get("bezel_style", 1) if db is not None else 1
                    try:
                        _bezel_style_val = int(_bezel_style_val)
                    except (TypeError, ValueError) as _swallowed_error:
                        _log_swallowed("_build_settings_overlay_menu: _bezel_style_val = int(_bezel_style_val)", _swallowed_error)
                        _bezel_style_val = 1
                    _bezel_style_val = max(1, min(_bezel_style_val, _bezel_style_n))
                    _cs_bstyle_txt_col = TEXT_WHITE if _bezel_on else COLOR_MENU_TEXT_GREYED
                    _cs_bstyle_lbl = f_ch_btn.render("Option %d" % _bezel_style_val, True, _cs_bstyle_txt_col)
                    _cs_bstyle_x = _cs_pill_x + pill_w + 20
                    _cs_bstyle_bg = COLOR_MENU_BUTTON_BLUE if _bezel_on else COLOR_MENU_BUTTON_GREYED
                    menu_skin.rect(menu_canvas, _cs_bstyle_bg,
                                     (_cs_bstyle_x, _cs_bar_y, _cs_bstyle_box_w, box_h_43), border_radius=5)
                    _mouse_menu((_cs_bstyle_x, _cs_bar_y, _cs_bstyle_box_w, box_h_43), "CHANNEL_SETTINGS_SUB_MENU", _cs_bezel_style_select_idx)
                    if _cs_bstyle_focused:
                        _aa_rounded_rect(menu_canvas, NEON_GREEN, (_cs_bstyle_x, _cs_bar_y, _cs_bstyle_box_w, box_h_43), SELECTION_BORDER_WIDTH, border_radius=5)
                    menu_canvas.blit(_cs_bstyle_lbl,
                                     (_cs_bstyle_x + (_cs_bstyle_box_w - _cs_bstyle_lbl.get_width()) // 2,
                                      _cs_bar_y + (box_h_43 - _cs_bstyle_lbl.get_height()) // 2))

        _cs_close_idx = len(_cs_rows)
        _cs_close_focused = _cs_cur_row == _cs_close_idx
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, _cs_close_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "CHANNEL_SETTINGS_SUB_MENU", "menu_selection_index": _cs_close_idx})

    # ========================================================================
    # SECTION: Channels tab: per-channel sub-menu
    # ========================================================================

    elif active_tab == "Channels" and layer == "CHANNEL_SUB_MENU":
        
        target_ch_str = str(app_state.get("selected_channel_row", 5)).zfill(2)
        ch_info = db.channels_db.get(target_ch_str, {"active": True, "is_visualizer": False, "name": f"STATION {target_ch_str}", "visualizer_style": "Random"})
        
        lbl_sub = _menu_title_surface(f"Channel {target_ch_str} Scheduling Settings")
        _blit_menu_title(menu_canvas, lbl_sub, cx + (content_w // 2) - (lbl_sub.get_width() // 2), content_y + MENU_TITLE_TOP_PX)
        
        sub_r = app_state.get("sub_menu_row_index", 0) 
        sub_c = app_state.get("sub_menu_col_index", 0)
        
        top_y = content_y + 60
        # WARNING: owner 2026-11-11: on a server channel, or with Kiosk on, each button of this menu is greyed on its own (grey button, grey text, the green highlight still moves over it) except the Audio Settings button, the Watermark switch and Close; on a music channel only On/Off, Music, Name and the Audio Files button are greyed. The buttons record themselves through _lock_rect while recording; _lock_end greys them.
        _lock_begin(bool(ch_info.get("server_locked", False)) or kiosk_is_on(db), NEON_GREEN)
        
        is_toggle_focused = (sub_r == 0 and sub_c == 0)
        t_active = ch_info.get("active", True)
        # WARNING: F6: while the channel's name is being typed the mouse does nothing here, so a click never breaks off the typing.
        _sub_mouse = not app_state.get("editing_channel_name", False)

        def _mouse_sub(rect, row, col=0, **extra):
            if _sub_mouse:
                mouse_target(menu_canvas, rect, dict({"menu_layer": "CHANNEL_SUB_MENU", "sub_menu_row_index": row, "sub_menu_col_index": col}, **extra))

        _active_ch_count = 0
        if db is not None:
            for _n in range(5, 45):
                _cs = str(_n).zfill(2)
                if db.channels_db.get(_cs, {}).get("active", _cs == "05"):
                    _active_ch_count += 1
        _is_last_active = t_active and (_active_ch_count <= 1)

        if _is_last_active and sub_c == 0:
            # WARNING: display-only remap; never write back to app_state here.
            _effective_col = 1
        else:
            _effective_col = sub_c

        is_toggle_focused = (not _is_last_active) and (sub_r == 0 and _effective_col == 0)

        _toggle_label_color = COLOR_MENU_LAST_ITEM_TEXT if _is_last_active else (NEON_GREEN if is_toggle_focused else TEXT_WHITE)
        lbl_toggle_txt = f_ch_label.render("On/Off:", True, _toggle_label_color)
        _status_lbl_x = cx + 25
        menu_canvas.blit(lbl_toggle_txt, (_status_lbl_x, top_y + 4))

        _status_pill_x = _status_lbl_x + lbl_toggle_txt.get_width() + 20

        if _is_last_active:
            sw_bg = COLOR_MENU_LOCKED_SWITCH_ON
            sw_handle_col = COLOR_MENU_LOCKED_SWITCH_KNOB
            _lock_rect(menu_canvas, COLOR_MENU_PADLOCK, (_status_pill_x + 63, top_y + 4, 10, 8), border_radius=2)
            menu_skin.circle(menu_canvas, COLOR_MENU_PADLOCK, (_status_pill_x + 68, top_y + 4), 4, 2)
        else:
            sw_bg = OFF_GREEN if t_active else COLOR_MENU_SWITCH_OFF
            sw_handle_col = TEXT_WHITE

        _lock_rect(menu_canvas, sw_bg, (_status_pill_x, top_y, 55, 24), border_radius=12)
        if not _is_last_active:
            _mouse_sub((_status_lbl_x, top_y - 4, _status_pill_x + 55 - _status_lbl_x, 32), 0, 0)
        if is_toggle_focused:
            _aa_rounded_rect(menu_canvas, NEON_GREEN, (_status_pill_x, top_y, 55, 24), SELECTION_BORDER_WIDTH, border_radius=12)
        sw_handle_x = _status_pill_x + 42 if t_active else _status_pill_x + 12
        menu_skin.circle(menu_canvas, sw_handle_col, (sw_handle_x, top_y + 12), 9)
        if is_toggle_focused:
            menu_skin.circle(menu_canvas, NEON_GREEN, (sw_handle_x, top_y + 12), 11, SELECTION_BORDER_WIDTH)

        t_vis = ch_info.get("is_visualizer", False)
        if t_active:
            is_vis_mode_focused = (sub_r == 0 and _effective_col == 1)
            lbl_vis_txt = f_ch_label.render("Music", True, NEON_GREEN if is_vis_mode_focused else TEXT_WHITE)
            _mode_lbl_x = _status_pill_x + 55 + 40
            menu_canvas.blit(lbl_vis_txt, (_mode_lbl_x, top_y + 4))
            
            _mode_pill_x = _mode_lbl_x + lbl_vis_txt.get_width() + 20
            v_sw_bg = OFF_GREEN if t_vis else COLOR_MENU_SWITCH_OFF
            _lock_rect(menu_canvas, v_sw_bg, (_mode_pill_x, top_y, 55, 24), border_radius=12)
            _mouse_sub((_mode_lbl_x, top_y - 4, _mode_pill_x + 55 - _mode_lbl_x, 32), 0, 1)
            if is_vis_mode_focused: _aa_rounded_rect(menu_canvas, NEON_GREEN, (_mode_pill_x, top_y, 55, 24), SELECTION_BORDER_WIDTH, border_radius=12)
            v_sw_handle_x = _mode_pill_x + 42 if t_vis else _mode_pill_x + 12
            menu_skin.circle(menu_canvas, TEXT_WHITE, (v_sw_handle_x, top_y + 12), 9)
            if is_vis_mode_focused: menu_skin.circle(menu_canvas, NEON_GREEN, (v_sw_handle_x, top_y + 12), 11, SELECTION_BORDER_WIDTH)

            is_name_focused = (sub_r == 0 and _effective_col == 2)
            is_editing_name = app_state.get("editing_channel_name", False) and is_name_focused
            all_selected    = is_editing_name and app_state.get("channel_name_all_selected", False)
            _name_box_x = _mode_pill_x + 55 + 40
            _name_box_w = f_ch_label.size("NAME: XXXXXXXXXXXX_")[0] + 20
            _name_box_w = min(_name_box_w, cx + content_w - 35 - _name_box_x)
            _lock_rect(menu_canvas, COLOR_MENU_BUTTON, (_name_box_x, top_y - 4, _name_box_w, 36), border_radius=4)
            _mouse_sub((_name_box_x, top_y - 4, _name_box_w, 36), 0, 2)
            if is_name_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (_name_box_x, top_y - 4, _name_box_w, 36), SELECTION_BORDER_WIDTH, border_radius=4)
            ch_name_str = ch_info.get("name", f"STATION {target_ch_str}").upper()
            if all_selected:
                sel_lbl = f_ch_label.render(f"NAME: {ch_name_str[:12]}", True, (0, 0, 0))
                sel_w = sel_lbl.get_width() + 6
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (_name_box_x + 7, top_y - 1, sel_w, 30), border_radius=2)
                menu_canvas.blit(sel_lbl, (_name_box_x + 10, top_y + 3))
            else:
                display_str = f"NAME: {ch_name_str[:12]}"
                if is_editing_name and (pygame.time.get_ticks() // 500) % 2 == 0:
                    display_str += "_"
                lbl_name_txt = f_ch_label.render(display_str, True, NEON_GREEN if is_name_focused else TEXT_WHITE)
                menu_canvas.blit(lbl_name_txt, (_name_box_x + 10, top_y + 3))

        cell_w, cell_h = 340, 48
        grid_y_start = content_y + 125
        y_gap = 20

        if not t_active:
            msg_y = grid_y_start + 60
            f_msg = _get_font("Courier New", 22, bold=True)
            lbl_msg1 = f_msg.render("CHANNEL IS CURRENTLY OFF", True, OFF_RED)
            lbl_msg2 = f_msg.render("Turn ON the channel to access scheduling options", True, TEXT_WHITE)
            menu_canvas.blit(lbl_msg1, (cx + (content_w // 2) - (lbl_msg1.get_width() // 2), msg_y))
            menu_canvas.blit(lbl_msg2, (cx + (content_w // 2) - (lbl_msg2.get_width() // 2), msg_y + 30))
            
            close_row_idx = 1
            is_close_focused = (sub_r == close_row_idx)
            _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN)
            _mouse_sub(_menu_close_rect(cx, content_w, content_y, content_h), close_row_idx, 0)
        elif t_vis:
            row_x = cx + 25
            row_w = content_w - 60
            vis_row_h = 40
            vis_gap = 20

            _audio_row_idx = 2
            _lock_pause(True)
            _gain_row_idx = 3
            _reactive_row_idx = 4
            _reactive_strength_row_idx = 5
            _clear_row_idx = 6
            close_row_idx = 7
            is_close_focused = (sub_r == close_row_idx)

            style_y = grid_y_start
            is_style_focused = (sub_r == 1)
            _style_box_bg = COLOR_MENU_BUTTON
            _style_text_col = NEON_GREEN if is_style_focused else TEXT_WHITE
            _lock_rect(menu_canvas, _style_box_bg, (row_x, style_y, row_w, vis_row_h), border_radius=6)
            _mouse_sub((row_x, style_y, row_w, vis_row_h), 1)
            if is_style_focused: _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, style_y, row_w, vis_row_h), SELECTION_BORDER_WIDTH, border_radius=6)
            style_str = ch_info.get("visualizer_style", "Random").upper()
            lbl_style = f_ch_label.render(f"VISUALIZER ENGINE STYLE: < {style_str} >", True, _style_text_col)
            menu_canvas.blit(lbl_style, (row_x + 20, style_y + vis_row_h // 2 - lbl_style.get_height() // 2))

            audio_y = style_y + vis_row_h + vis_gap
            is_audio_dir_focused = (sub_r == _audio_row_idx)
            _lock_pause(False)
            _lock_rect(menu_canvas, COLOR_BUTTON_ADD, (row_x, audio_y, row_w, vis_row_h), border_radius=6)
            _mouse_sub((row_x, audio_y, row_w, vis_row_h), _audio_row_idx)
            if is_audio_dir_focused: _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, audio_y, row_w, vis_row_h), SELECTION_BORDER_WIDTH, border_radius=6)
            _audio_ct = len(ch_info.get("schedules", {}).get("Music Tracks", []))
            lbl_audio = f_ch_label.render(f"AUDIO FILES: ({'ADD' if _audio_ct == 0 else _audio_ct})", True, NEON_GREEN if is_audio_dir_focused else TEXT_WHITE)
            menu_canvas.blit(lbl_audio, (row_x + 20, audio_y + vis_row_h // 2 - lbl_audio.get_height() // 2))
            _lock_pause(True)

            gain_y = audio_y + vis_row_h + vis_gap
            reactive_y = gain_y + vis_row_h + vis_gap
            reactive_enabled = ch_info.get("reactive_visualizer_enabled", True)
            # WARNING: Lite mode never produces real-music data (see _visualizer_reactive_frame in retro_tv_emulator.py), so both reactive controls are greyed out and ignore input there.
            _reactive_mode = performance_governor.get_mode() if performance_governor is not None else "lite"
            _reactive_available = _reactive_mode in ("standard", "performance")
            reactive_label = "REACTIVE VISUALIZER"
            reactive_focused = (sub_r == _reactive_row_idx)
            reactive_w = row_w
            reactive_bg = COLOR_MENU_BUTTON if _reactive_available else COLOR_MENU_BUTTON_GREYED
            _lock_rect(menu_canvas, reactive_bg, (row_x, reactive_y, reactive_w, vis_row_h), border_radius=6)
            _mouse_sub((row_x, reactive_y, reactive_w, vis_row_h), _reactive_row_idx)
            if reactive_focused: _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, reactive_y, reactive_w, vis_row_h), SELECTION_BORDER_WIDTH, border_radius=6)
            _reactive_label_col = (NEON_GREEN if reactive_focused else TEXT_WHITE) if _reactive_available else COLOR_MENU_TEXT_GREYED
            reactive_text = f_ch_label.render(reactive_label, True, _reactive_label_col)
            menu_canvas.blit(reactive_text, (row_x + 20, reactive_y + vis_row_h // 2 - reactive_text.get_height() // 2))
            toggle_w, toggle_h = 78, 24
            toggle_x = row_x + row_w - toggle_w - 18
            toggle_y = reactive_y + (vis_row_h - toggle_h) // 2
            if _reactive_available:
                _toggle_track_col = COLOR_MENU_ON_GREEN if reactive_enabled else COLOR_MENU_SWITCH_OFF
                _toggle_knob_col = TEXT_WHITE
                _toggle_text_col = TEXT_WHITE
            else:
                _toggle_track_col = COLOR_MENU_TRACK_OFF
                _toggle_knob_col = COLOR_MENU_TEXT_GREYED
                _toggle_text_col = COLOR_MENU_TEXT_GREYED
            _lock_rect(menu_canvas, _toggle_track_col, (toggle_x, toggle_y, toggle_w, toggle_h), border_radius=12)
            menu_skin.circle(menu_canvas, _toggle_knob_col, (toggle_x + toggle_w - 12 if reactive_enabled else toggle_x + 12, toggle_y + toggle_h // 2), 9)
            toggle_text = f_ch_btn.render("ON" if reactive_enabled else "OFF", True, _toggle_text_col)
            menu_canvas.blit(toggle_text, (toggle_x + toggle_w // 2 - toggle_text.get_width() // 2, toggle_y + toggle_h // 2 - toggle_text.get_height() // 2))

            strength_y = reactive_y + vis_row_h + vis_gap
            is_strength_focused = (sub_r == _reactive_strength_row_idx)
            strength = max(0, min(100, int(ch_info.get("reactive_visualizer_strength", 50))))
            reactive_enabled = reactive_enabled and _reactive_available
            strength_color = NEON_GREEN if is_strength_focused and reactive_enabled else (COLOR_MENU_TEXT_GREYED if not reactive_enabled else TEXT_WHITE)
            strength_label = "REACTIVE STRENGTH"
            label_w = min(245, max(190, row_w // 2 - vis_gap // 2))
            slider_x = row_x + label_w + vis_gap
            slider_w = row_w - label_w - vis_gap
            strength_text = f_ch_label.render(strength_label, True, strength_color)
            menu_canvas.blit(strength_text, (row_x + 14, strength_y + vis_row_h // 2 - strength_text.get_height() // 2))
            slider_y = strength_y + vis_row_h // 2
            track_x = slider_x + 18
            track_w = max(20, slider_w - 36)
            # WARNING: F6: a slider is pointed at and picked; it moves with A and D, the wheel, a drag, or a press beside its knob.
            if _sub_mouse:
                mouse_target(menu_canvas, (row_x, strength_y, row_w, vis_row_h), {"menu_layer": "CHANNEL_SUB_MENU", "sub_menu_row_index": _reactive_strength_row_idx, "sub_menu_col_index": 0}, enter=False, slider=True,
                             track=slider_track(track_x, slider_y - 3, track_w, 6, strength, 0, 100))
            track_color = COLOR_MENU_BUTTON if reactive_enabled else COLOR_MENU_TRACK_OFF
            # WARNING: owner 2026-12-09: the slider pictures (menu_skin.draw_slider); the plain bar and circle only when a picture is missing. A greyed slider keeps the plain look.
            if not (reactive_enabled and menu_skin.draw_slider(menu_canvas, (track_x, slider_y - 3, track_w, 6), strength / 100.0, is_strength_focused, NEON_GREEN, knob_size=20)):
                _lock_rect(menu_canvas, track_color, (track_x, slider_y - 3, track_w, 6), border_radius=3)
                handle_x = track_x + int(track_w * (strength / 100.0))
                menu_skin.circle(menu_canvas, TEXT_WHITE if reactive_enabled else COLOR_MENU_TEXT_GREYED, (handle_x, slider_y), 8)
                if is_strength_focused:
                    menu_skin.circle(menu_canvas, NEON_GREEN if reactive_enabled else COLOR_MENU_TEXT_GREYED, (handle_x, slider_y), 10, SELECTION_BORDER_WIDTH)



            _has_music_content = len(ch_info.get("schedules", {}).get("Music Tracks", [])) > 0
            is_clear_focused = (sub_r == _clear_row_idx)
            _draw_menu_clear(menu_canvas, cx, content_y, content_h, is_clear_focused, _has_music_content, f_ch_btn, NEON_GREEN)
            _mouse_sub(_menu_clear_rect(cx, content_y, content_h), _clear_row_idx)

            _vis_gain_db = int(app_state.get("visualizer_gain_db", 0))
            _vis_gain_path = visualizer_gain_file(app_state, target_ch_str)
            if _vis_gain_path and hasattr(__import__("__main__"), "_get_audio_gain_db"):
                _vis_gain_db = __import__("__main__")._get_audio_gain_db(_vis_gain_path)
            gain_h = 40
            is_gain_focused = (sub_r == _gain_row_idx)
            # WARNING: the row is live only with a song of THIS channel playing (Loudness Scan on or off); otherwise it is drawn greyed and its arrow buttons change nothing.
            _vis_gain_live = bool(_vis_gain_path)
            _gain_blink = gain_blink_phase(app_state) if _vis_gain_live else None
            if _gain_blink is not None:
                is_gain_focused = True
            if _vis_gain_live:
                _vis_gain_text = f"{_vis_gain_db:+d} dB" if _gain_blink != 0 else " " * len(f"{_vis_gain_db:+d} dB")
                gain_label = f_ch_label.render(f"LOUDNESS GAIN: {_vis_gain_text}", True, NEON_GREEN if is_gain_focused else TEXT_WHITE)
            elif not _same_channel_number(app_state.get("current_channel", ""), target_ch_str):
                gain_label = f_ch_label.render("LOUDNESS GAIN: TUNE TO THIS CHANNEL TO ADJUST", True, COLOR_MENU_TEXT_GREYED)
            else:
                gain_label = f_ch_label.render("LOUDNESS GAIN: NO SONG PLAYING", True, COLOR_MENU_TEXT_GREYED)
            # WARNING: F11 (owner 2026-11-28/29): the A and D keys shown on this button are replaced by arrow buttons beside it; the highlight sits on one arrow and Enter presses it.
            _gain_mid = draw_gain_arrow_buttons(menu_canvas, (row_x, gain_y, row_w, gain_h), _vis_gain_live, is_gain_focused,
                                                gain_arrow_side(app_state), _lock_rect, COLOR_MENU_BUTTON, COLOR_MENU_BUTTON_GREYED, NEON_GREEN)
            menu_canvas.blit(gain_label, (_gain_mid[0] + 20, gain_y + gain_h // 2 - gain_label.get_height() // 2))
            _gain_left, _gain_middle, _gain_right = gain_arrow_rects((row_x, gain_y, row_w, gain_h))
            _mouse_sub(_gain_left, _gain_row_idx, gain_arrow_side="left")
            _mouse_sub(_gain_right, _gain_row_idx, gain_arrow_side="right")
            if _sub_mouse:
                mouse_target(menu_canvas, _gain_middle, {"menu_layer": "CHANNEL_SUB_MENU", "sub_menu_row_index": _gain_row_idx, "sub_menu_col_index": 0}, enter=False)

            _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN)
            _mouse_sub(_menu_close_rect(cx, content_w, content_y, content_h), close_row_idx)
        else:
            row_x = cx + 25
            row_w = content_w - 60

            SCHED_LABELS = {
                "random_slots": "RANDOM",
                "one_slot":     "ONE",
                "two_slots":    "TWO",
                "marathon":     "MARATHON",
            }
            cur_sched = menu_nav.shown_scheduling_mode(ch_info)
            _sched_is_marathon = (cur_sched == "marathon")

            _block_mode  = ch_info.get("block_mode", "full_day")
            _is_full_day = (not _sched_is_marathon) and (_block_mode == "full_day")
            _is_six_block = (not _sched_is_marathon) and (_block_mode == "six_block")
            _folder_row  = 4 if _sched_is_marathon else 5
            _holiday_row = 5 if _sched_is_marathon else 6
            _audio_track_row = _holiday_row
            _close_row   = _holiday_row + 1

            sched_r_h = 36
            sched_y   = grid_y_start
            is_sched_focused = (sub_r == 1 and sub_c == 0)
            _sched_color = NEON_GREEN if is_sched_focused else TEXT_WHITE
            _sched_prefix_surf = f_ch_label.render("NUMBER OF EPISODES:  \u25c4  ", True, _sched_color)
            _sched_word_surf   = f_ch_label.render(SCHED_LABELS.get(cur_sched, cur_sched.upper()), True, _sched_color)
            _sched_suffix_surf = f_ch_label.render("  \u25ba", True, _sched_color)
            _sched_word_slot_w = max(f_ch_label.size(w)[0] for w in SCHED_LABELS.values())
            sched_x = row_x
            _row1_gap = 20
            _row1_right = cx + content_w - 25
            if _sched_is_marathon:
                sched_w = row_w
                order_w = 0
                order_x = 0
            else:
                _order_prefix_txt = "EPISODE ORDER:  \u25c4  "
                _order_suffix_txt = "  \u25ba"
                _order_prefix_probe = f_ch_label.render(_order_prefix_txt, True, TEXT_WHITE)
                _order_suffix_probe = f_ch_label.render(_order_suffix_txt, True, TEXT_WHITE)
                _order_word_seq_probe  = f_ch_label.render("IN ORDER", True, TEXT_WHITE)
                _order_word_rand_probe = f_ch_label.render("RANDOM", True, TEXT_WHITE)
                _order_word_slot_w = max(_order_word_seq_probe.get_width(), _order_word_rand_probe.get_width())
                order_w = _order_prefix_probe.get_width() + _order_word_slot_w + _order_suffix_probe.get_width() + 40
                order_x = _row1_right - order_w
                sched_w = (order_x - _row1_gap) - sched_x
            sched_text_x = sched_x + 20
            _sched_text_y = sched_y + sched_r_h // 2 - _sched_prefix_surf.get_height() // 2
            _lock_rect(menu_canvas, COLOR_MENU_BUTTON, (sched_x, sched_y, sched_w, sched_r_h), border_radius=6)
            _mouse_sub((sched_x, sched_y, sched_w, sched_r_h), 1, 0)
            if is_sched_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (sched_x, sched_y, sched_w, sched_r_h), SELECTION_BORDER_WIDTH, border_radius=6)
            menu_canvas.blit(_sched_prefix_surf, (sched_text_x, _sched_text_y))
            _sched_word_x = sched_text_x + _sched_prefix_surf.get_width() + (_sched_word_slot_w - _sched_word_surf.get_width()) // 2
            menu_canvas.blit(_sched_word_surf, (_sched_word_x, _sched_text_y))
            menu_canvas.blit(_sched_suffix_surf, (sched_text_x + _sched_prefix_surf.get_width() + _sched_word_slot_w, _sched_text_y))

            if not _sched_is_marathon:
                is_order_focused = (sub_r == 1 and sub_c == 1)
                _order_mode = ch_info.get("episode_order_mode", "sequential")
                _order_color = NEON_GREEN if is_order_focused else TEXT_WHITE
                _order_prefix_surf = f_ch_label.render(_order_prefix_txt, True, _order_color)
                _order_word_surf   = f_ch_label.render("IN ORDER" if _order_mode == "sequential" else _order_mode.upper(), True, _order_color)
                _order_suffix_surf = f_ch_label.render(_order_suffix_txt, True, _order_color)
                _order_content_w = _order_prefix_surf.get_width() + _order_word_slot_w + _order_suffix_surf.get_width()
                _order_content_x = order_x + (order_w - _order_content_w) // 2
                _order_text_y = sched_y + sched_r_h // 2 - _order_prefix_surf.get_height() // 2
                _lock_rect(menu_canvas, COLOR_MENU_BUTTON, (order_x, sched_y, order_w, sched_r_h), border_radius=6)
                _mouse_sub((order_x, sched_y, order_w, sched_r_h), 1, 1)
                if is_order_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (order_x, sched_y, order_w, sched_r_h), SELECTION_BORDER_WIDTH, border_radius=6)
                menu_canvas.blit(_order_prefix_surf, (_order_content_x, _order_text_y))
                _order_word_x = _order_content_x + _order_prefix_surf.get_width() + (_order_word_slot_w - _order_word_surf.get_width()) // 2
                menu_canvas.blit(_order_word_surf, (_order_word_x, _order_text_y))
                _order_suffix_x = _order_content_x + _order_prefix_surf.get_width() + _order_word_slot_w
                menu_canvas.blit(_order_suffix_surf, (_order_suffix_x, _order_text_y))

            pair_thresh_y = sched_y + sched_r_h + 16
            pair_r_h      = 36
            is_pair_focused = (sub_r == 2)
            _pt_min = ch_info.get("pair_threshold_minutes", 15)
            _pt_label = "OFF" if _pt_min <= 0 else f"{_pt_min} MIN"
            lbl_pair = f_ch_label.render(
                f"PAIR SHORTS UNDER:   \u25c4  {_pt_label}  \u25ba   (0 = OFF, max 30 MIN)",
                True, NEON_GREEN if is_pair_focused else TEXT_WHITE
            )
            pair_w = min(lbl_pair.get_width() + 40, row_w)
            _lock_rect(menu_canvas, COLOR_MENU_BUTTON, (row_x, pair_thresh_y, pair_w, pair_r_h), border_radius=6)
            _mouse_sub((row_x, pair_thresh_y, pair_w, pair_r_h), 2, 0)
            if is_pair_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, pair_thresh_y, pair_w, pair_r_h), SELECTION_BORDER_WIDTH, border_radius=6)
            menu_canvas.blit(lbl_pair, (row_x + 20, pair_thresh_y + pair_r_h // 2 - lbl_pair.get_height() // 2))

            com_row_y = pair_thresh_y + pair_r_h + 16
            com_h     = 36
            com_on    = ch_info.get("commercials_enabled", False)

            is_com_toggle_focused = (sub_r == 3 and sub_c == 0)
            lbl_com_txt = f_ch_label.render("Commercials:", True, NEON_GREEN if is_com_toggle_focused else TEXT_WHITE)
            menu_canvas.blit(lbl_com_txt, (row_x, com_row_y + com_h // 2 - lbl_com_txt.get_height() // 2))

            _com_pill_x = row_x + lbl_com_txt.get_width() + 20
            _com_pill_y = com_row_y + (com_h - 24) // 2
            com_sw_bg = OFF_GREEN if com_on else COLOR_MENU_SWITCH_OFF
            _lock_rect(menu_canvas, com_sw_bg, (_com_pill_x, _com_pill_y, 55, 24), border_radius=12)
            _mouse_sub((row_x, com_row_y, _com_pill_x + 55 - row_x, com_h), 3, 0)
            if is_com_toggle_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (_com_pill_x, _com_pill_y, 55, 24), SELECTION_BORDER_WIDTH, border_radius=12)
            com_sw_handle_x = _com_pill_x + 42 if com_on else _com_pill_x + 12
            menu_skin.circle(menu_canvas, TEXT_WHITE, (com_sw_handle_x, _com_pill_y + 12), 9)
            if is_com_toggle_focused:
                menu_skin.circle(menu_canvas, NEON_GREEN, (com_sw_handle_x, _com_pill_y + 12), 11, SELECTION_BORDER_WIDTH)

            if com_on:
                btn_x2 = _com_pill_x + 55 + 24
                is_com_btn_focused = (sub_r == 3 and sub_c == 1)
                _com_file_ct = len(ch_info.get("schedules", {}).get("Commercials", []))
                btn_txt2 = f_ch_label.render(
                    f"COMMERCIALS ({'ADD' if _com_file_ct == 0 else _com_file_ct})",
                    True, NEON_GREEN if is_com_btn_focused else TEXT_WHITE)
                btn_w2 = btn_txt2.get_width() + 40
                _lock_rect(menu_canvas,
                                 COLOR_BUTTON_ADD,
                                 (btn_x2, com_row_y, btn_w2, com_h), border_radius=8)
                _mouse_sub((btn_x2, com_row_y, btn_w2, com_h), 3, 1)
                if is_com_btn_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (btn_x2, com_row_y, btn_w2, com_h), SELECTION_BORDER_WIDTH, border_radius=8)
                menu_canvas.blit(btn_txt2, (
                    btn_x2 + btn_w2 // 2 - btn_txt2.get_width() // 2,
                    com_row_y + com_h // 2 - btn_txt2.get_height() // 2
                ))

                _placement = ch_info.get("commercial_placement", "interrupt_half_hour")
                _placement_label = "END OF SHOW" if _placement == "end_of_show" else "INTERRUPT SHOW"
                is_com_mode_focused = (sub_r == 3 and sub_c == 2)
                mode_btn_x = btn_x2 + btn_w2 + 12
                _mode_lbl_surf = f_ch_label.render(f"MODE: {_placement_label}", True,
                                               NEON_GREEN if is_com_mode_focused else TEXT_WHITE)
                mode_btn_w = _mode_lbl_surf.get_width() + 40
                _lock_rect(menu_canvas, COLOR_MENU_BUTTON,
                                 (mode_btn_x, com_row_y, mode_btn_w, com_h), border_radius=8)
                _mouse_sub((mode_btn_x, com_row_y, mode_btn_w, com_h), 3, 2)
                if is_com_mode_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (mode_btn_x, com_row_y, mode_btn_w, com_h), SELECTION_BORDER_WIDTH, border_radius=8)
                menu_canvas.blit(_mode_lbl_surf, (
                    mode_btn_x + mode_btn_w // 2 - _mode_lbl_surf.get_width() // 2,
                    com_row_y + com_h // 2 - _mode_lbl_surf.get_height() // 2
                ))

            bl_h = 36
            if _sched_is_marathon:
                block_len_row_bottom = com_row_y + com_h + 16
            else:
                bl_y = com_row_y + com_h + 16
                is_bl_focused = (sub_r == 4 and sub_c == 0)
                if _is_full_day:
                    _bl_label = "24-HOUR (FULL DAY)"
                elif _is_six_block:
                    _bl_label = "4-HOUR BLOCKS"
                else:
                    _bl_label = "8-HOUR BLOCKS"
                _bl_labels = (
                    "SCHEDULE LENGTH:   ◄  24-HOUR (FULL DAY)  ►",
                    "SCHEDULE LENGTH:   ◄  8-HOUR BLOCKS  ►",
                    "SCHEDULE LENGTH:   ◄  4-HOUR BLOCKS  ►",
                )
                _bl_label = _bl_labels[0] if _is_full_day else (_bl_labels[2] if _is_six_block else _bl_labels[1])
                lbl_bl = f_ch_label.render(_bl_label, True, NEON_GREEN if is_bl_focused else TEXT_WHITE)
                bl_w = min(max(f_ch_label.size(label)[0] for label in _bl_labels) + 40, row_w)
                _lock_rect(menu_canvas, COLOR_MENU_BUTTON, (row_x, bl_y, bl_w, bl_h), border_radius=6)
                _mouse_sub((row_x, bl_y, bl_w, bl_h), 4, 0)
                if is_bl_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, bl_y, bl_w, bl_h), SELECTION_BORDER_WIDTH, border_radius=6)
                menu_canvas.blit(lbl_bl, (row_x + 20, bl_y + bl_h // 2 - lbl_bl.get_height() // 2))

                # WARNING: owner 2026-12-22 ("put the holiday schedule button where watermark toggle and add button is"): Holiday Schedule is row 4 column 1, beside Schedule Length.
                is_hol_focused = (sub_r == 4 and sub_c == 1)
                lbl_hol = f_ch_label.render("HOLIDAY SCHEDULE", True, NEON_GREEN if is_hol_focused else TEXT_WHITE)
                _hol_x = row_x + bl_w + 16
                _hol_w = lbl_hol.get_width() + 40
                _lock_rect(menu_canvas, COLOR_BUTTON_ADD, (_hol_x, bl_y, _hol_w, bl_h), border_radius=6)
                _mouse_sub((_hol_x, bl_y, _hol_w, bl_h), 4, 1)
                if is_hol_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_hol_x, bl_y, _hol_w, bl_h), SELECTION_BORDER_WIDTH, border_radius=6)
                menu_canvas.blit(lbl_hol, (_hol_x + 20, bl_y + bl_h // 2 - lbl_hol.get_height() // 2))
                block_len_row_bottom = bl_y + bl_h + 16

            folder_y_start = block_len_row_bottom
            f_cell_h = 44
            slots_total_w = row_w
            if cur_sched == "marathon":
                is_slot_focused = (sub_r == _folder_row)
                file_count = len(ch_info.get("schedules", {}).get("Marathon", []))
                _lock_rect(menu_canvas, COLOR_BUTTON_ADD, (row_x, folder_y_start, slots_total_w, f_cell_h), border_radius=6)
                _mouse_sub((row_x, folder_y_start, slots_total_w, f_cell_h), _folder_row, 0)
                if is_slot_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, folder_y_start, slots_total_w, f_cell_h), SELECTION_BORDER_WIDTH, border_radius=6)
                lbl_m = f_ch_label.render(
                    f"24-HOUR MARATHON  ({'ADD' if file_count == 0 else file_count})",
                    True, NEON_GREEN if is_slot_focused else TEXT_WHITE
                )
                menu_canvas.blit(lbl_m, (row_x + slots_total_w // 2 - lbl_m.get_width() // 2,
                                         folder_y_start + f_cell_h // 2 - lbl_m.get_height() // 2))
            elif _is_full_day:
                is_slot_focused = (sub_r == _folder_row)
                file_count = len(ch_info.get("schedules", {}).get("Full Day", []))
                _lock_rect(menu_canvas, COLOR_BUTTON_ADD, (row_x, folder_y_start, slots_total_w, f_cell_h), border_radius=6)
                _mouse_sub((row_x, folder_y_start, slots_total_w, f_cell_h), _folder_row, 0)
                if is_slot_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, folder_y_start, slots_total_w, f_cell_h), SELECTION_BORDER_WIDTH, border_radius=6)
                lbl_fd = f_ch_label.render(
                    f"24-HOUR BLOCK  ({'ADD' if file_count == 0 else file_count})",
                    True, NEON_GREEN if is_slot_focused else TEXT_WHITE
                )
                menu_canvas.blit(lbl_fd, (row_x + slots_total_w // 2 - lbl_fd.get_width() // 2,
                                          folder_y_start + f_cell_h // 2 - lbl_fd.get_height() // 2))
            else:
                f_gap = 12
                if _is_six_block:
                    _slot_names = media.SIX_HOUR_BLOCK_NAMES
                else:
                    _slot_names = ["Morning", "Evening", "Night"]

                _n = len(_slot_names)
                _cw = (slots_total_w - (_n - 1) * f_gap) // _n

                if _is_six_block:
                    _pad = 16
                    _slot_font = f_ch_label
                    # WARNING: owner 2026-12-25 ("make sure all new stuff added is respecing our minimum text size for visibility on crt tvs"): no menu text under MENU_MIN_FONT_PX.
                    for _try_size in range(22, MENU_MIN_FONT_PX - 1, -1):
                        _cand_font = _get_font("Courier New", _try_size, bold=True)
                        _widest = max(
                            _cand_font.render(f"{n.upper()} (9999)", True, TEXT_WHITE).get_width()
                            for n in _slot_names
                        )
                        if _widest <= _cw - _pad:
                            _slot_font = _cand_font
                            break
                    else:
                        _slot_font = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True)
                else:
                    _slot_font = f_ch_label

                def _draw_slot(idx, name, item_x, item_y, cell_w, cell_h):
                    is_slot_focused = (sub_r == _folder_row and sub_c == idx)
                    file_count = len(ch_info.get("schedules", {}).get(name, []))
                    _lock_rect(menu_canvas, COLOR_BUTTON_ADD, (item_x, item_y, cell_w, cell_h), border_radius=6)
                    _mouse_sub((item_x, item_y, cell_w, cell_h), _folder_row, idx)
                    if is_slot_focused:
                        _aa_rounded_rect(menu_canvas, NEON_GREEN, (item_x, item_y, cell_w, cell_h), SELECTION_BORDER_WIDTH, border_radius=6)
                    lbl_slot = _slot_font.render(
                        f"{name.upper()} ({'ADD' if file_count == 0 else file_count})",
                        True, NEON_GREEN if is_slot_focused else TEXT_WHITE
                    )
                    menu_canvas.blit(lbl_slot, (item_x + cell_w // 2 - lbl_slot.get_width() // 2,
                                                item_y + cell_h // 2 - lbl_slot.get_height() // 2))

                for i, name in enumerate(_slot_names):
                    item_x = row_x + i * (_cw + f_gap)
                    _draw_slot(i, name, item_x, folder_y_start, _cw, f_cell_h)

            hol_y  = folder_y_start + f_cell_h + 20
            hol_h  = 40

            _is_live_ch_for_audio = (str(app_state.get("current_channel", "")).zfill(2) == target_ch_str)
            if cur_sched == "marathon":
                _atr_has_media = len(ch_info.get("schedules", {}).get("Marathon", [])) > 0
            elif _is_full_day:
                _atr_has_media = len(ch_info.get("schedules", {}).get("Full Day", [])) > 0
            else:
                _atr_slot_names = media.SIX_HOUR_BLOCK_NAMES if _is_six_block else ["Morning", "Evening", "Night"]
                _atr_has_media = any(len(ch_info.get("schedules", {}).get(n, [])) > 0 for n in _atr_slot_names)
            _atr_enabled = _is_live_ch_for_audio and _atr_has_media
            atr_y = hol_y
            atr_h = hol_h
            # WARNING: owner 2026-12-22 ("move current playing audio settings to where holiday schedule button is"): column 0 of the holiday row, at the left edge.
            _atr_col = 0
            is_atr_focused = (sub_r == _audio_track_row and sub_c == _atr_col)
            _atr_bg = COLOR_BUTTON_AUDIO_TRACK if _atr_enabled else COLOR_MENU_BUTTON_GREYED
            _atr_txt_color = COLOR_BUTTON_AUDIO_TRACK_TEXT if _atr_enabled else COLOR_MENU_TEXT_GREYED
            lbl_atr = f_ch_label.render(
                "CURRENT PLAYING AUDIO SETTINGS  \u25ba",
                True, _atr_txt_color
            )
            atr_x = row_x
            atr_w = min(lbl_atr.get_width() + 56, row_w)
            _lock_pause(True)
            _lock_rect(menu_canvas, _atr_bg, (atr_x, atr_y, atr_w, atr_h), border_radius=6)
            _mouse_sub((atr_x, atr_y, atr_w, atr_h), _audio_track_row, _atr_col)
            if is_atr_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (atr_x, atr_y, atr_w, atr_h), SELECTION_BORDER_WIDTH, border_radius=6)
            menu_canvas.blit(lbl_atr, (atr_x + atr_w // 2 - lbl_atr.get_width() // 2, atr_y + atr_h // 2 - lbl_atr.get_height() // 2))
            _lock_pause(False)
            if not _sched_is_marathon:
                _wm_enabled = bool(ch_info.get("watermark_enabled", False))
                is_wm_focused = (sub_r == _holiday_row and sub_c == 1)
                _wm_label = f_ch_btn.render("Watermark:", True, NEON_GREEN if is_wm_focused else TEXT_WHITE)
                _wm_pill_w, _wm_pill_h = 55, 24
                _wm_add_w = 70
                _wm_label_pad = 14
                _wm_part_gap = 16
                _wm_box_w = _wm_label.get_width() + 2 * _wm_label_pad
                _wm_group_x = atr_x + atr_w + 16
                _wm_label_x = _wm_group_x + _wm_label_pad
                _wm_pill_x = _wm_group_x + _wm_box_w + _wm_part_gap
                _wm_add_x = _wm_pill_x + _wm_pill_w + _wm_part_gap
                _wm_y = atr_y
                _wm_pill_y = _wm_y + (atr_h - _wm_pill_h) // 2

                def _draw_wm_toggle(_bl_h=atr_h):
                    _lock_rect(menu_canvas, COLOR_MENU_BUTTON, (_wm_group_x, _wm_y, _wm_box_w, _bl_h), border_radius=4)
                    _mouse_sub((_wm_group_x, _wm_y, _wm_box_w, _bl_h), _holiday_row, 1)
                    menu_canvas.blit(_wm_label, (_wm_label_x, _wm_y + (_bl_h - _wm_label.get_height()) // 2))
                    _wm_pill_bg = OFF_GREEN if _wm_enabled else COLOR_MENU_SWITCH_OFF
                    _lock_rect(menu_canvas, _wm_pill_bg, (_wm_pill_x, _wm_pill_y, _wm_pill_w, _wm_pill_h), border_radius=12)
                    if is_wm_focused:
                        _aa_rounded_rect(menu_canvas, NEON_GREEN, (_wm_pill_x, _wm_pill_y, _wm_pill_w, _wm_pill_h), SELECTION_BORDER_WIDTH, border_radius=12)
                    _wm_handle_x = _wm_pill_x + 42 if _wm_enabled else _wm_pill_x + 12
                    menu_skin.circle(menu_canvas, TEXT_WHITE, (_wm_handle_x, _wm_pill_y + _wm_pill_h // 2), 9)

                _lock_pause(True)
                _draw_wm_toggle()
                _lock_pause(False)
                is_wm_add_focused = (sub_r == _holiday_row and sub_c == 2)
                _wm_add_label = f_ch_btn.render("Add", True, COLOR_MENU_VALUE_MINT if is_wm_add_focused else TEXT_WHITE)
                _lock_pause(True)
                _lock_rect(menu_canvas, COLOR_BUTTON_TOGGLE_ADD, (_wm_add_x, _wm_y, _wm_add_w, atr_h), border_radius=4)
                _mouse_sub((_wm_add_x, _wm_y, _wm_add_w, atr_h), _holiday_row, 2)
                _lock_pause(False)
                if is_wm_add_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_wm_add_x, _wm_y, _wm_add_w, atr_h), SELECTION_BORDER_WIDTH, border_radius=4)
                menu_canvas.blit(_wm_add_label, (_wm_add_x + (_wm_add_w - _wm_add_label.get_width()) // 2, _wm_y + (atr_h - _wm_add_label.get_height()) // 2))
                # WARNING: owner 2026-12-22 ("its a toggled text button. on says bottom, one says middle"): column 3 of the holiday row, to the right of Add; Enter flips it.
                is_wm_pos_focused = (sub_r == _holiday_row and sub_c == 3)
                _wm_pos_words = ("BOTTOM", "MIDDLE")
                _wm_pos_w = max(f_ch_btn.size(_w)[0] for _w in _wm_pos_words) + 2 * _wm_label_pad
                _wm_pos_x = _wm_add_x + _wm_add_w + _wm_part_gap
                # WARNING: owner 2026-12-22 ("black like the add button. indicates it belongs to the toggle next to it"): drawn exactly like Add.
                _wm_pos_label = f_ch_btn.render(menu_nav.watermark_position(ch_info).upper(), True, COLOR_MENU_VALUE_MINT if is_wm_pos_focused else TEXT_WHITE)
                _wm_pos_rect = (_wm_pos_x, _wm_y, _wm_pos_w, atr_h)
                _lock_pause(True)
                _lock_rect(menu_canvas, COLOR_BUTTON_TOGGLE_ADD, _wm_pos_rect, border_radius=4)
                _mouse_sub(_wm_pos_rect, _holiday_row, 3)
                _lock_pause(False)
                if is_wm_pos_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, _wm_pos_rect, SELECTION_BORDER_WIDTH, border_radius=4)
                menu_canvas.blit(_wm_pos_label, (_wm_pos_x + (_wm_pos_w - _wm_pos_label.get_width()) // 2, _wm_y + (atr_h - _wm_pos_label.get_height()) // 2))
                if kiosk_is_on(db) and not menu_nav.watermark_is_greyed(db.config if db is not None else None, ch_info):
                    # WARNING: owner 2026-11-11: with Kiosk on, the Watermark switch of this PC's own channel still works but Add and BOTTOM / MIDDLE do not, so those two are greyed (the highlight still moves over them).
                    _grey_rects(menu_canvas, [((_wm_add_x, _wm_y, _wm_add_w, atr_h), 4), (_wm_pos_rect, 4)])
                    if is_wm_add_focused:
                        _draw_highlight_rect(menu_canvas, NEON_GREEN, (_wm_add_x, _wm_y, _wm_add_w, atr_h), SELECTION_BORDER_WIDTH, border_radius=4)
                    if is_wm_pos_focused:
                        _draw_highlight_rect(menu_canvas, NEON_GREEN, _wm_pos_rect, SELECTION_BORDER_WIDTH, border_radius=4)
                if menu_nav.watermark_is_greyed(db.config if db is not None else None, ch_info):
                    # WARNING: owner 2026-11-16: the watermark of a server's channel is set on the server, so here the switch (showing the server's on or off) and Add are greyed and the green highlight still moves over them.
                    _wm_pill_rect = (_wm_pill_x, _wm_pill_y, _wm_pill_w, _wm_pill_h)
                    _wm_add_rect = (_wm_add_x, _wm_y, _wm_add_w, atr_h)
                    _grey_rects(menu_canvas, [((_wm_group_x, _wm_y, _wm_box_w, atr_h), 4), (_wm_pill_rect, 12), (_wm_add_rect, 4), (_wm_pos_rect, 4)])
                    if is_wm_focused:
                        _draw_highlight_rect(menu_canvas, NEON_GREEN, _wm_pill_rect, SELECTION_BORDER_WIDTH, border_radius=12)
                    if is_wm_add_focused:
                        _draw_highlight_rect(menu_canvas, NEON_GREEN, _wm_add_rect, SELECTION_BORDER_WIDTH, border_radius=4)
                    if is_wm_pos_focused:
                        _draw_highlight_rect(menu_canvas, NEON_GREEN, _wm_pos_rect, SELECTION_BORDER_WIDTH, border_radius=4)

            is_clear_focused = (sub_r == _close_row and sub_c == 0)
            _has_sched_content = media.channel_has_clearable_media(ch_info)
            _draw_menu_clear(menu_canvas, cx, content_y, content_h, is_clear_focused, _has_sched_content, f_ch_btn, NEON_GREEN)
            _mouse_sub(_menu_clear_rect(cx, content_y, content_h), _close_row, 0)
            _lock_add(_menu_clear_rect(cx, content_y, content_h), 4)

            # WARNING: owner 2026-12-22: the Password switch sits between Clear Media and Close; it is greyed until Kiosk is on, and a channel with it on asks for the Kiosk PIN to be watched.
            _pw_kiosk = password_switch_usable(db)
            _pw_on = channel_password_switch_on(db, target_ch_str)
            is_pw_focused = (sub_r == _close_row and sub_c == 1)
            _pw_label = f_ch_btn.render("Password:", True, (NEON_GREEN if is_pw_focused else TEXT_WHITE) if _pw_kiosk else (COLOR_MENU_TEXT_GREYED_FOCUS if is_pw_focused else COLOR_MENU_TEXT_GREYED))
            _pw_pill_w, _pw_pill_h = 55, 24
            _pw_pad = 14
            _pw_gap = 16
            _pw_clear = _menu_clear_rect(cx, content_y, content_h)
            _pw_box_w = _pw_label.get_width() + 2 * _pw_pad
            _pw_group_w = _pw_box_w + _pw_gap + _pw_pill_w
            _pw_x = cx + content_w // 2 - _pw_group_w // 2
            _pw_y, _pw_h = _pw_clear.y, _pw_clear.h
            _pw_pill_x = _pw_x + _pw_box_w + _pw_gap
            _pw_pill_y = _pw_y + (_pw_h - _pw_pill_h) // 2
            _lock_pause(True)
            _lock_rect(menu_canvas, COLOR_MENU_BUTTON if _pw_kiosk else COLOR_MENU_BUTTON_GREYED, (_pw_x, _pw_y, _pw_box_w, _pw_h), border_radius=4)
            _mouse_sub((_pw_x, _pw_y, _pw_box_w, _pw_h), _close_row, 1)
            _mouse_sub((_pw_pill_x, _pw_pill_y, _pw_pill_w, _pw_pill_h), _close_row, 1)
            menu_canvas.blit(_pw_label, (_pw_x + _pw_pad, _pw_y + (_pw_h - _pw_label.get_height()) // 2))
            _lock_rect(menu_canvas, (OFF_GREEN if _pw_on else COLOR_MENU_SWITCH_OFF) if _pw_kiosk else COLOR_MENU_SWITCH_GREYED, (_pw_pill_x, _pw_pill_y, _pw_pill_w, _pw_pill_h), border_radius=12)
            menu_skin.circle(menu_canvas, TEXT_WHITE if _pw_kiosk else COLOR_MENU_KNOB_GREYED, (_pw_pill_x + 42 if (_pw_on and _pw_kiosk) else _pw_pill_x + 12, _pw_pill_y + _pw_pill_h // 2), 9)
            if is_pw_focused:
                _draw_highlight_rect(menu_canvas, NEON_GREEN, (_pw_pill_x, _pw_pill_y, _pw_pill_w, _pw_pill_h), SELECTION_BORDER_WIDTH, border_radius=12)
            _lock_pause(False)

            is_close_focused = (sub_r == _close_row and sub_c == 3)
            _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN)
            _mouse_sub(_menu_close_rect(cx, content_w, content_y, content_h), _close_row, 3)

        _lock_end(menu_canvas)

    elif layer == "AUDIO_TRACK_PICKER" and active_tab in ("Channels", "Games"):
        _audio_ctx = app_state.get("audio_track_context", "channel")
        if _audio_ctx == "dvd":
            lbl_hdr = _menu_title_surface("DVD \u2014 Change Audio Selection")
        else:
            target_ch_str = str(app_state.get("audio_track_source_channel", app_state.get("selected_channel_row", 5))).zfill(2)
            lbl_hdr = _menu_title_surface(f"Channel {target_ch_str} \u2014 Audio Settings")
        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, content_y + MENU_TITLE_TOP_PX)

        sub_r  = app_state.get("sub_menu_row_index", 0)
        tracks = app_state.get("audio_track_list", [])
        active_id = app_state.get("audio_track_active_id")
        gain_row = len(tracks)
        close_row = gain_row + 1
        gain_db = int(app_state.get("audio_track_gain_db", 0))

        row_h  = 40
        row_gap = 8
        list_top = content_y + 65
        row_x = cx + 25
        row_w = content_w - 60

        if not tracks:
            f_msg = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True)
            lbl_none = f_msg.render("No audio tracks found for the current file.", True, TEXT_WHITE)
            menu_canvas.blit(lbl_none, (cx + content_w // 2 - lbl_none.get_width() // 2, list_top + 20))
        else:
            box_size = 16
            for t_idx, (track_id, track_label) in enumerate(tracks):
                ty = list_top + t_idx * (row_h + row_gap)
                is_focused = (sub_r == t_idx)
                is_active  = (track_id == active_id)
                menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON, (row_x, ty, row_w, row_h), border_radius=6)
                mouse_target(menu_canvas, (row_x, ty, row_w, row_h), {"menu_layer": "AUDIO_TRACK_PICKER", "sub_menu_row_index": t_idx})
                if is_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, ty, row_w, row_h), SELECTION_BORDER_WIDTH, border_radius=6)

                box_x = row_x + 15
                box_y = ty + row_h // 2 - box_size // 2
                box_color = NEON_GREEN if is_focused else TEXT_WHITE
                if is_active:
                    menu_skin.rect(menu_canvas, box_color, (box_x, box_y, box_size, box_size), border_radius=3)
                else:
                    menu_skin.rect(menu_canvas, box_color, (box_x, box_y, box_size, box_size), 2, border_radius=3)

                lbl_track = f_ch_label.render(
                    track_label,
                    True, NEON_GREEN if is_focused else TEXT_WHITE
                )
                menu_canvas.blit(lbl_track, (box_x + box_size + 14, ty + row_h // 2 - lbl_track.get_height() // 2))

        is_gain_focused = (sub_r == gain_row)
        gain_y = list_top + len(tracks) * (row_h + row_gap)
        # WARNING: with Loudness Scan off no gain is played, so the row is drawn greyed (reachable, not adjustable), like the other greyed rows.
        _gain_live = True
        # WARNING: owner 2026-11-11: when the show or song changes under this row it blinks highlighted for GAIN_CHANGE_BLINK_MS and cannot be changed, then shows the new file's gain.
        _gain_blink = gain_blink_phase(app_state) if _gain_live else None
        if _gain_blink is not None:
            is_gain_focused = True
            gain_db_text = f"{gain_db:+d} dB" if _gain_blink != 0 else " " * len(f"{gain_db:+d} dB")
        else:
            gain_db_text = f"{gain_db:+d} dB"
        # WARNING: F11 (owner 2026-11-28/29): the A and D keys shown on this button are replaced by arrow buttons beside it; the highlight sits on one arrow and Enter presses it.
        _gain_mid = draw_gain_arrow_buttons(menu_canvas, (row_x, gain_y, row_w, row_h), _gain_live, is_gain_focused,
                                            gain_arrow_side(app_state), pygame.draw.rect, COLOR_MENU_BUTTON, COLOR_MENU_BUTTON_GREYED, NEON_GREEN)
        lbl_gain = f_ch_label.render(
            f"LOUDNESS GAIN: {gain_db_text}",
            True, NEON_GREEN if is_gain_focused else TEXT_WHITE
        )
        menu_canvas.blit(lbl_gain, (_gain_mid[0] + 15, gain_y + row_h // 2 - lbl_gain.get_height() // 2))
        _at_left, _at_middle, _at_right = gain_arrow_rects((row_x, gain_y, row_w, row_h))
        mouse_target(menu_canvas, _at_left, {"menu_layer": "AUDIO_TRACK_PICKER", "sub_menu_row_index": gain_row, "gain_arrow_side": "left"})
        mouse_target(menu_canvas, _at_right, {"menu_layer": "AUDIO_TRACK_PICKER", "sub_menu_row_index": gain_row, "gain_arrow_side": "right"})
        mouse_target(menu_canvas, _at_middle, {"menu_layer": "AUDIO_TRACK_PICKER", "sub_menu_row_index": gain_row}, enter=False)

        is_close_focused = (sub_r == close_row)
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "AUDIO_TRACK_PICKER", "sub_menu_row_index": close_row})

    # ========================================================================
    # SECTION: Channels tab: commercials and bumper sub-menu
    # ========================================================================

    elif active_tab == "Channels" and layer == "COMMERCIALS_SUB_MENU":
        target_ch_str = str(app_state.get("selected_channel_row", 5)).zfill(2)
        ch_info = db.channels_db.get(target_ch_str, {})
        sub_r = app_state.get("sub_menu_row_index", 0)
        labels = ("Commercials", "Fade-in", "Fade-out")
        keys = ("Commercials", "Fade-in", "Fade-out")
        lbl_hdr = _menu_title_surface(f"Channel {target_ch_str} \u2014 Commercials")
        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, content_y + MENU_TITLE_TOP_PX)
        row_w = int(content_w * SUB_MENU_ROW_WIDTH_SHARE)
        row_x = cx + (content_w - row_w) // 2
        row_h = 44
        row_gap = SUB_MENU_ROW_GAP_PX
        _com_area_top = content_y + HOLIDAY_ROWS_TOP_PX
        _com_area_bottom = content_y + content_h - HOLIDAY_ROWS_BOTTOM_PX
        _com_block_h = row_h * len(labels) + row_gap * (len(labels) - 1)
        row_top = _com_area_top + max(0, (_com_area_bottom - _com_area_top - _com_block_h) // 2)
        for idx, (label, key) in enumerate(zip(labels, keys)):
            y = row_top + idx * (row_h + row_gap)
            focused = sub_r == idx
            count = len(ch_info.get("schedules", {}).get(key, []))
            menu_skin.rect(menu_canvas, COLOR_BUTTON_ADD, (row_x, y, row_w, row_h), border_radius=6)
            mouse_target(menu_canvas, (row_x, y, row_w, row_h), {"menu_layer": "COMMERCIALS_SUB_MENU", "sub_menu_row_index": idx})
            if focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, y, row_w, row_h), SELECTION_BORDER_WIDTH, border_radius=6)
            text = f_ch_label.render(f"{label.upper()} ({'ADD' if count == 0 else count})", True, NEON_GREEN if focused else TEXT_WHITE)
            menu_canvas.blit(text, (row_x + row_w // 2 - text.get_width() // 2, y + row_h // 2 - text.get_height() // 2))
        focused = sub_r == menu_nav.COMMERCIALS_CLEAR_ROW
        _com_has_media = any(len(ch_info.get("schedules", {}).get(k, [])) > 0 for k in keys)
        _draw_menu_clear(menu_canvas, cx, content_y, content_h, focused, _com_has_media, f_ch_btn, NEON_GREEN)
        mouse_target(menu_canvas, _menu_clear_rect(cx, content_y, content_h), {"menu_layer": "COMMERCIALS_SUB_MENU", "sub_menu_row_index": menu_nav.COMMERCIALS_CLEAR_ROW})

        focused = sub_r == menu_nav.COMMERCIALS_CLOSE_ROW
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "COMMERCIALS_SUB_MENU", "sub_menu_row_index": menu_nav.COMMERCIALS_CLOSE_ROW})

    # ========================================================================
    # SECTION: Channels tab: holiday sub-menu
    # ========================================================================

    elif active_tab == "Channels" and layer == "HOLIDAY_SUB_MENU":
        target_ch_str = str(app_state.get("selected_channel_row", 5)).zfill(2)
        ch_info = db.channels_db.get(
            target_ch_str,
            {"active": True, "is_visualizer": False, "name": f"STATION {target_ch_str}"}
        )

        lbl_hdr = _menu_title_surface(f"Channel {target_ch_str} \u2014 Holiday Schedule")
        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, content_y + MENU_TITLE_TOP_PX)

        sub_r  = app_state.get("sub_menu_row_index", 0)
        sub_c  = app_state.get("sub_menu_col_index", 0)
        HKEYS  = list(media.HOLIDAY_KEYS)
        HNAMES = ["Halloween", "Christmas", "Thanksgiving"]
        _force_states = media.holiday_force_row_states(db.config, target_ch_str) if db is not None else {}

        _hol_top = content_y + HOLIDAY_ROWS_TOP_PX
        _hol_bottom = content_y + content_h - HOLIDAY_ROWS_BOTTOM_PX
        _hol_slot_h = max(1, (_hol_bottom - _hol_top) // 3)
        cell_h_hol = max(HOLIDAY_ROW_MIN_H_PX, min(HOLIDAY_ROW_MAX_H_PX, _hol_slot_h - HOLIDAY_ROW_SLOT_PAD_PX))
        _tog_w     = HOLIDAY_TOGGLE_W_PX
        _tog_gap   = HOLIDAY_TOGGLE_GAP_PX
        _row_w     = int(content_w * SUB_MENU_ROW_WIDTH_SHARE)
        _pick_w    = _row_w - _tog_w - _tog_gap
        _pair_x    = cx + (content_w - _row_w) // 2
        _hol_block_h = cell_h_hol * 3 + SUB_MENU_ROW_GAP_PX * 2
        _hol_block_top = _hol_top + max(0, (_hol_bottom - _hol_top - _hol_block_h) // 2)

        for h_idx, (h_key, h_name) in enumerate(zip(HKEYS, HNAMES)):
            hy = _hol_block_top + h_idx * (cell_h_hol + SUB_MENU_ROW_GAP_PX)
            is_focused = (sub_r == h_idx and sub_c == 0)
            entries    = ch_info.get("holiday_schedules", {}).get(h_key, [])
            fc = len(entries)
            menu_skin.rect(menu_canvas, COLOR_BUTTON_ADD, (_pair_x, hy, _pick_w, cell_h_hol), border_radius=6)
            mouse_target(menu_canvas, (_pair_x, hy, _pick_w, cell_h_hol), {"menu_layer": "HOLIDAY_SUB_MENU", "sub_menu_row_index": h_idx, "sub_menu_col_index": 0})
            if is_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (_pair_x, hy, _pick_w, cell_h_hol), SELECTION_BORDER_WIDTH, border_radius=6)
            lbl_h = f_ch_label.render(
                f"{h_name.upper()} ({'ADD' if fc == 0 else fc})",
                True, NEON_GREEN if is_focused else TEXT_WHITE
            )
            menu_canvas.blit(lbl_h, (_pair_x + _pick_w // 2 - lbl_h.get_width() // 2, hy + cell_h_hol // 2 - lbl_h.get_height() // 2))

            _tog_on = (_force_states.get(h_key) == "on")
            _tog_greyed = (_force_states.get(h_key, "greyed") == "greyed")
            _tog_focused = (sub_r == h_idx and sub_c == 1)
            _tog_x = _pair_x + _pick_w + _tog_gap
            _tog_bg = COLOR_MENU_TOGGLE_GREYED if _tog_greyed else COLOR_MENU_BUTTON
            menu_skin.rect(menu_canvas, _tog_bg, (_tog_x, hy, _tog_w, cell_h_hol), border_radius=6)
            mouse_target(menu_canvas, (_tog_x, hy, _tog_w, cell_h_hol), {"menu_layer": "HOLIDAY_SUB_MENU", "sub_menu_row_index": h_idx, "sub_menu_col_index": 1})
            if _tog_focused:
                _aa_rounded_rect(menu_canvas, COLOR_MENU_TOGGLE_GREYED_EDGE if _tog_greyed else NEON_GREEN, (_tog_x, hy, _tog_w, cell_h_hol), SELECTION_BORDER_WIDTH, border_radius=6)
            elif _tog_greyed:
                menu_skin.rect(menu_canvas, COLOR_MENU_EDGE_GREYED, (_tog_x, hy, _tog_w, cell_h_hol), 2, border_radius=6)
            _tog_txt = (NEON_GREEN if _tog_focused else TEXT_WHITE) if not _tog_greyed else COLOR_MENU_TEXT_GREYED_LILAC
            lbl_force = f_ch_label.render("FORCE", True, _tog_txt)
            menu_canvas.blit(lbl_force, (_tog_x + 14, hy + cell_h_hol // 2 - lbl_force.get_height() // 2))
            _sw_w, _sw_h = 55, 24
            _sw_x = _tog_x + _tog_w - _sw_w - 14
            _sw_y = hy + cell_h_hol // 2 - _sw_h // 2
            menu_skin.rect(menu_canvas, COLOR_MENU_SWITCH_GREYED if _tog_greyed else (OFF_GREEN if _tog_on else COLOR_MENU_SWITCH_OFF),
                             (_sw_x, _sw_y, _sw_w, _sw_h), border_radius=12)
            _knob_x = _sw_x + _sw_w - 12 if _tog_on else _sw_x + 12
            menu_skin.circle(menu_canvas, COLOR_MENU_KNOB_GREYED if _tog_greyed else TEXT_WHITE, (_knob_x, _sw_y + _sw_h // 2), 9)

        is_clear_focused = (sub_r == menu_nav.HOLIDAY_CLEAR_ROW)
        _hol_has_media = any(len(v or []) > 0 for v in (ch_info.get("holiday_schedules") or {}).values())
        _draw_menu_clear(menu_canvas, cx, content_y, content_h, is_clear_focused, _hol_has_media, f_ch_btn, NEON_GREEN)
        mouse_target(menu_canvas, _menu_clear_rect(cx, content_y, content_h), {"menu_layer": "HOLIDAY_SUB_MENU", "sub_menu_row_index": menu_nav.HOLIDAY_CLEAR_ROW, "sub_menu_col_index": 0})

        is_back_focused = (sub_r == menu_nav.HOLIDAY_CLOSE_ROW)
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_back_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "HOLIDAY_SUB_MENU", "sub_menu_row_index": menu_nav.HOLIDAY_CLOSE_ROW, "sub_menu_col_index": 0})

    # ========================================================================
    # SECTION: Video tab
    # ========================================================================

    if active_tab == "Video" or active_tab == "video" or active_tab.upper() == "VIDEO":
        
        top_buttons_y = content_y + 20
        close_button_y = content_y + content_h - 50

        box_radius = 4
        inner_radius = 3
        focus_thickness = SELECTION_BORDER_WIDTH

        _screen_mode_val = db.config.get("screen_mode", "normal") if db is not None else "normal"
        try:
            _srv_sm = db.remote_screen_mode_for(app_state.get("current_channel", "")) if db is not None else None
            if _srv_sm:
                _screen_mode_val = _srv_sm
        except Exception as _swallowed_error:
            _log_swallowed("_build_settings_overlay_menu: _srv_sm = db.remote_screen_mode_for(app_state.get('current_c", _swallowed_error)

        _radio_row_y = top_buttons_y + 6

        _radio_col_gap = 32
        _normal_w   = (_radio_dot_r * 2) + 10 + f_ch_label.size("Normal Mode")[0]
        _stretch_w  = (_radio_dot_r * 2) + 10 + f_ch_label.size("Stretch Fit")[0]
        _crop_w     = (_radio_dot_r * 2) + 10 + f_ch_label.size("Crop Fit")[0]
        _panscan_w  = (_radio_dot_r * 2) + 10 + f_ch_label.size("Pan & Scan")[0]
        _radio_total_w = (_normal_w + _radio_col_gap + _stretch_w + _radio_col_gap
                          + _crop_w + _radio_col_gap + _panscan_w)
        _normal_x   = cx + (content_w // 2) - (_radio_total_w // 2)
        _stretch_x  = _normal_x + _normal_w + _radio_col_gap
        _crop_x     = _stretch_x + _stretch_w + _radio_col_gap
        _panscan_x  = _crop_x + _crop_w + _radio_col_gap

        _draw_footer_radio(_normal_x, _radio_row_y, "Normal Mode",
                           _screen_mode_val == "normal",
                           layer == "VIDEO_ROWS" and cur_sel == 0)
        _draw_footer_radio(_stretch_x, _radio_row_y, "Stretch Fit",
                           _screen_mode_val == "stretch",
                           layer == "VIDEO_ROWS" and cur_sel == 1)
        _draw_footer_radio(_crop_x, _radio_row_y, "Crop Fit",
                           _screen_mode_val == "crop",
                           layer == "VIDEO_ROWS" and cur_sel == 2)
        _draw_footer_radio(_panscan_x, _radio_row_y, "Pan & Scan",
                           _screen_mode_val == "panscan",
                           layer == "VIDEO_ROWS" and cur_sel == 3)
        for _vr_sel, (_vr_x, _vr_w) in enumerate(((_normal_x, _normal_w), (_stretch_x, _stretch_w), (_crop_x, _crop_w), (_panscan_x, _panscan_w))):
            _mouse_menu((_vr_x, _radio_row_y, _vr_w, box_h_43), "VIDEO_ROWS", _vr_sel)

        slider_area_top = _radio_row_y + box_h_43 + 22
        slider_area_bottom = close_button_y - 20
        _slider_row_reserve = VIDEO_SLIDER_ROW_RESERVE_PX
        slider_spacing = min(VIDEO_SLIDER_SPACING_MAX_PX, max(VIDEO_SLIDER_SPACING_MIN_PX, (slider_area_bottom - slider_area_top - _slider_row_reserve) // 4))

        sliders = [
            (4, "Brightness:", db.config.get("brightness", 50), slider_area_top + slider_spacing * 0),
            (5, "Contrast:", db.config.get("contrast", 50), slider_area_top + slider_spacing * 1),
            (6, "Color:", db.config.get("color", 50), slider_area_top + slider_spacing * 2),
            (7, "Sharpness:", db.config.get("sharpness", 50), slider_area_top + slider_spacing * 3),
            (8, "Tint:", db.config.get("tint", 50), slider_area_top + slider_spacing * 4)
        ]
        
        slider_padding_x = 35
        slider_w_total = content_w - (slider_padding_x * 2)
        slider_bar_h = 6
        handle_rad = 8
        focus_handle_rad = 10
        
        for s_idx, s_lbl, s_val, sy in sliders:
            is_sl_focused = (layer == "VIDEO_ROWS" and cur_sel == s_idx)
            t_color = NEON_GREEN if is_sl_focused else TEXT_WHITE
            
            lbl_s = f_menu_lg.render(f"{s_lbl} {s_val}", True, t_color)
            menu_canvas.blit(lbl_s, (cx + slider_padding_x, sy))
            # WARNING: F6: a slider is pointed at and picked; it moves with A and D, the wheel, a drag, or a press beside its knob.
            mouse_target(menu_canvas, (cx + slider_padding_x, sy, slider_w_total, 44), {"menu_layer": "VIDEO_ROWS", "menu_selection_index": s_idx}, enter=False, slider=True,
                         track=slider_track(cx + slider_padding_x, sy + 30, slider_w_total, slider_bar_h, s_val, 0, 100))
            
            # WARNING: owner 2026-12-09: the slider pictures (menu_skin.draw_slider); the plain bar and circle only when a picture is missing. "for brightness and other sliders on that page. we dont need it to fill up as it moves"; the track stays empty on both sides.
            if not menu_skin.draw_slider(menu_canvas, (cx + slider_padding_x, sy + 30, slider_w_total, slider_bar_h), s_val / 100.0, is_sl_focused, NEON_GREEN,
                                         knob_size=2 * focus_handle_rad, knob_y=sy + 33, lit=False):
                menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON, (cx + slider_padding_x, sy + 30, slider_w_total, slider_bar_h), border_radius=inner_radius)
                handle_x = cx + slider_padding_x + int((slider_w_total * (s_val / 100.0)))
                menu_skin.circle(menu_canvas, TEXT_WHITE, (handle_x, sy + 33), handle_rad)
                if is_sl_focused: menu_skin.circle(menu_canvas, NEON_GREEN, (handle_x, sy + 33), focus_handle_rad, SELECTION_BORDER_WIDTH)

        is_cl_focused = (layer == "VIDEO_ROWS" and cur_sel == 9)

        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_cl_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "VIDEO_ROWS", "menu_selection_index": 9})

    # ========================================================================
    # SECTION: Theme tab
    # ========================================================================

    elif active_tab == "Theme" or active_tab == "theme" or active_tab.upper() == "THEME":
        import colorsys
        
        bg_hue = db.config.get("theme_bg_hue", 220) if db is not None else 220  
        ui_hue = db.config.get("theme_ui_hue", 140) if db is not None else 140  
        
        slider_width = content_w - 100
        slider_x = cx + 50

        gradient_height = 18
        knob_rad = 10
        focus_knob_rad = 12
        box_radius = 4
        inner_radius = 3
        focus_thickness = SELECTION_BORDER_WIDTH
        
        slider_padding_x = 50
        slider_w_total = content_w - (slider_padding_x * 2)
        slider_bar_h = 6
        handle_rad = 8
        focus_handle_rad = 10

        BUTTON_BLUE = COLOR_MENU_BUTTON_BLUE
        trans_btn_h = 40

        close_btn_y = content_y + content_h - 52

        top_area_y = content_y + 20

        vol_bar_button_y = top_area_y + 6
        trans_type_button_y = vol_bar_button_y + trans_btn_h + 15
        static_button_y = vol_bar_button_y

        guide_button_y = trans_type_button_y + trans_btn_h + 15
        slider_block_top = guide_button_y + trans_btn_h + 34
        slider_area_bottom = close_btn_y - 15
        _last_block_reserve = THEME_SLIDER_LAST_BLOCK_RESERVE_PX + gradient_height
        block_spacing = min(THEME_SLIDER_SPACING_MAX_PX, max(THEME_SLIDER_SPACING_MIN_PX, (slider_area_bottom - slider_block_top - _last_block_reserve) // 2))
        _first_gap = max(THEME_SLIDER_FIRST_GAP_MIN_PX, block_spacing - THEME_SLIDER_FIRST_GAP_TRIM_PX)

        trans_title_y = slider_block_top
        trans_slider_y = trans_title_y + 30

        bg_title_y = trans_title_y + _first_gap
        bg_slider_y = bg_title_y + 50

        ui_title_y = bg_title_y + block_spacing
        ui_slider_y = ui_title_y + 50

        _theme_block_top = vol_bar_button_y
        _theme_block_bottom = ui_slider_y + gradient_height
        _theme_dy = (content_y + close_btn_y - _theme_block_top - _theme_block_bottom) // 2
        vol_bar_button_y += _theme_dy
        static_button_y += _theme_dy
        trans_type_button_y += _theme_dy
        guide_button_y += _theme_dy
        trans_title_y += _theme_dy
        trans_slider_y += _theme_dy
        bg_title_y += _theme_dy
        bg_slider_y += _theme_dy
        ui_title_y += _theme_dy
        ui_slider_y += _theme_dy

        _theme_col = app_state.get("theme_row2_col", 0)
        is_vol_bar_focused = (layer == "THEME_ROWS" and cur_sel == 0 and _theme_col == 0)
        is_static_focused = (layer == "THEME_ROWS" and cur_sel == 0 and _theme_col == 1)
        is_tt_focused = (layer == "THEME_ROWS" and cur_sel == 1 and _theme_col == 0)
        is_lb_focused = (layer == "THEME_ROWS" and cur_sel == 1 and _theme_col == 1)
        is_guide_focused = (layer == "THEME_ROWS" and cur_sel == 2)
        guide_value_text = "BIG TEXT" if guide_text_effective(db) == "big" else "REGULAR"

        vol_bar_style_val = db.config.get("volume_bar_style", "1")
        vol_bar_value_text = "VOLUME 2" if vol_bar_style_val == "2" else "VOLUME 1"

        static_color_val = db.config.get("static_noise_color", "white")
        static_value_text = {"rainbow": "RAINBOW", "theme": "THEME", "white": "WHITE"}.get(static_color_val, "GREY")

        transition_type_val = db.config.get("transition_type", "black")
        tt_value_text = "STATIC" if transition_type_val == "static" else "BLACK"

        letterbox_color_val = db.config.get("letterbox_color", "black")
        lb_value_text = "GREY" if letterbox_color_val == "grey" else "BLACK"

        _pair_btn_label_w = max(
            f_menu_lg.size("VOLUME BAR: VOLUME 1")[0],
            f_menu_lg.size("VOLUME BAR: VOLUME 2")[0],
            f_menu_lg.size("CHANNEL STATIC: RAINBOW")[0],
            f_menu_lg.size("CHANNEL STATIC: WHITE")[0],
            f_menu_lg.size("CHANNEL STATIC: THEME")[0],
            f_menu_lg.size("CHANNEL STATIC: GREY")[0],
            f_menu_lg.size("CHANNEL TRANSITION: BLACK")[0],
            f_menu_lg.size("CHANNEL TRANSITION: STATIC")[0],
            f_menu_lg.size("LETTERBOXING: BLACK")[0],
            f_menu_lg.size("LETTERBOXING: GREY")[0],
            f_menu_lg.size("TV GUIDE: REGULAR")[0],
            f_menu_lg.size("TV GUIDE: BIG TEXT")[0],
        )
        _pair_btn_w = _pair_btn_label_w + 40
        _pair_gap = 20
        _pair_total_w = (_pair_btn_w * 2) + _pair_gap
        _pair_start_x = cx + (content_w // 2) - (_pair_total_w // 2)
        _pair_right_x = _pair_start_x + _pair_btn_w + _pair_gap

        def _theme_pair_button(btn_x, btn_y, label_text, focused):
            menu_skin.rect(menu_canvas, BUTTON_BLUE, (btn_x, btn_y, _pair_btn_w, trans_btn_h), border_radius=box_radius)
            if focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (btn_x, btn_y, _pair_btn_w, trans_btn_h), focus_thickness, border_radius=box_radius)
            _lbl = f_menu_lg.render(label_text, True, TEXT_WHITE)
            menu_canvas.blit(_lbl, (btn_x + (_pair_btn_w // 2) - (_lbl.get_width() // 2), btn_y + (trans_btn_h // 2) - (f_menu_lg.get_height() // 2)))

        _theme_pair_button(_pair_start_x, vol_bar_button_y, f"VOLUME BAR: {vol_bar_value_text}", is_vol_bar_focused)
        _theme_pair_button(_pair_right_x, static_button_y, f"CHANNEL STATIC: {static_value_text}", is_static_focused)
        _theme_pair_button(_pair_start_x, trans_type_button_y, f"CHANNEL TRANSITION: {tt_value_text}", is_tt_focused)
        _theme_pair_button(_pair_right_x, trans_type_button_y, f"LETTERBOXING: {lb_value_text}", is_lb_focused)
        _theme_pair_button(cx + (content_w // 2) - (_pair_btn_w // 2), guide_button_y, f"TV GUIDE: {guide_value_text}", is_guide_focused)
        for _tb_x, _tb_y, _tb_sel, _tb_col in ((_pair_start_x, vol_bar_button_y, 0, 0), (_pair_right_x, static_button_y, 0, 1),
                                               (_pair_start_x, trans_type_button_y, 1, 0), (_pair_right_x, trans_type_button_y, 1, 1),
                                               (cx + (content_w // 2) - (_pair_btn_w // 2), guide_button_y, 2, 0)):
            _mouse_menu((_tb_x, _tb_y, _pair_btn_w, trans_btn_h), "THEME_ROWS", _tb_sel, theme_row2_col=_tb_col)

        is_trans_focused = (layer == "THEME_ROWS" and cur_sel == 3)
        title_color = NEON_GREEN if is_trans_focused else TEXT_WHITE
        
        trans_val = db.config.get("menu_opacity", 50)
        lbl_trans = f_menu_lg.render(f"MENU OPACITY: {trans_val}%", True, title_color)
        trans_title_x = cx + (content_w // 2) - (lbl_trans.get_width() // 2)
        menu_canvas.blit(lbl_trans, (trans_title_x, trans_title_y))
        # WARNING: F6: the three sliders are pointed at and picked; they move with A and D, the wheel, a drag, or a press beside the knob.
        mouse_target(menu_canvas, (cx + slider_padding_x, trans_title_y, slider_w_total, trans_slider_y + 16 - trans_title_y), {"menu_layer": "THEME_ROWS", "menu_selection_index": 3}, enter=False, slider=True,
                     track=slider_track(cx + slider_padding_x, trans_slider_y + 5, slider_w_total, slider_bar_h, trans_val, 0, 100))
        
        # WARNING: owner 2026-12-09: the slider pictures (menu_skin.draw_slider); the plain bar and circle only when a picture is missing.
        if not menu_skin.draw_slider(menu_canvas, (cx + slider_padding_x, trans_slider_y + 5, slider_w_total, slider_bar_h), trans_val / 100.0, is_trans_focused, NEON_GREEN,
                                     knob_size=2 * focus_handle_rad, knob_y=trans_slider_y + 8):
            menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON, (cx + slider_padding_x, trans_slider_y + 5, slider_w_total, slider_bar_h), border_radius=inner_radius)
            handle_x = cx + slider_padding_x + int((slider_w_total * (trans_val / 100.0)))
            menu_skin.circle(menu_canvas, TEXT_WHITE, (handle_x, trans_slider_y + 8), handle_rad)
            if is_trans_focused:
                menu_skin.circle(menu_canvas, NEON_GREEN, (handle_x, trans_slider_y + 8), focus_handle_rad, SELECTION_BORDER_WIDTH)

        if _cached_bg_gradient_surf is None or _cached_gradient_width != slider_width:
            _cached_gradient_width = slider_width
            _cached_bg_gradient_surf = pygame.Surface((slider_width, gradient_height))
            
            for i in range(slider_width):
                hue_val = (i / float(slider_width)) * 360
                _r, _g, _b = colorsys.hsv_to_rgb(hue_val / 360.0, 0.8, 0.9)
                _pixel_color = (int(_r * 255), int(_g * 255), int(_b * 255))
                pygame.draw.line(_cached_bg_gradient_surf, _pixel_color, (i, 0), (i, gradient_height))

        is_bg_focused = (layer == "THEME_ROWS" and cur_sel == 4)
        title_color = NEON_GREEN if is_bg_focused else TEXT_WHITE
        
        lbl_bg = f_menu_lg.render("BACKGROUND COLOR", True, title_color)
        bg_title_x = cx + (content_w // 2) - (lbl_bg.get_width() // 2)
        menu_canvas.blit(lbl_bg, (bg_title_x, bg_title_y))
        mouse_target(menu_canvas, (slider_x, bg_title_y, slider_width, bg_slider_y + gradient_height - bg_title_y), {"menu_layer": "THEME_ROWS", "menu_selection_index": 4}, enter=False, slider=True,
                     track=slider_track(slider_x, bg_slider_y, slider_width, gradient_height, bg_hue, 0, 360))
        
        menu_canvas.blit(_cached_bg_gradient_surf, (slider_x, bg_slider_y))
        
        bg_knob_x = slider_x + int((bg_hue / 360.0) * slider_width)
        # WARNING: owner 2026-12-09: the rainbow bar stays; its knob is the slider knob picture (menu_skin.draw_slider with track=False).
        if not menu_skin.draw_slider(menu_canvas, (slider_x, bg_slider_y, slider_width, gradient_height), bg_hue / 360.0, is_bg_focused, NEON_GREEN,
                                     track=False, knob_size=2 * focus_knob_rad, knob_y=bg_slider_y - 5):
            menu_skin.circle(menu_canvas, TEXT_WHITE, (bg_knob_x, bg_slider_y - 5), knob_rad)
            if is_bg_focused:
                menu_skin.circle(menu_canvas, NEON_GREEN, (bg_knob_x, bg_slider_y - 5), focus_knob_rad, SELECTION_BORDER_WIDTH)
        
        is_ui_focused = (layer == "THEME_ROWS" and cur_sel == 5)
        title_color = NEON_GREEN if is_ui_focused else TEXT_WHITE
        
        lbl_ui = f_menu_lg.render("BORDER/TEXT COLOR", True, title_color)
        ui_title_x = cx + (content_w // 2) - (lbl_ui.get_width() // 2)
        menu_canvas.blit(lbl_ui, (ui_title_x, ui_title_y))
        mouse_target(menu_canvas, (slider_x, ui_title_y, slider_width, ui_slider_y + gradient_height - ui_title_y), {"menu_layer": "THEME_ROWS", "menu_selection_index": 5}, enter=False, slider=True,
                     track=slider_track(slider_x, ui_slider_y, slider_width, gradient_height, ui_hue, 0, 360))
        
        menu_canvas.blit(_cached_bg_gradient_surf, (slider_x, ui_slider_y))
        
        ui_knob_x = slider_x + int((ui_hue / 360.0) * slider_width)
        # WARNING: owner 2026-12-09: the rainbow bar stays; its knob is the slider knob picture (menu_skin.draw_slider with track=False).
        if not menu_skin.draw_slider(menu_canvas, (slider_x, ui_slider_y, slider_width, gradient_height), ui_hue / 360.0, is_ui_focused, NEON_GREEN,
                                     track=False, knob_size=2 * focus_knob_rad, knob_y=ui_slider_y - 5):
            menu_skin.circle(menu_canvas, TEXT_WHITE, (ui_knob_x, ui_slider_y - 5), knob_rad)
            if is_ui_focused:
                menu_skin.circle(menu_canvas, NEON_GREEN, (ui_knob_x, ui_slider_y - 5), focus_knob_rad, SELECTION_BORDER_WIDTH)

        is_cl_focused = (layer == "THEME_ROWS" and cur_sel == 6)

        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_cl_focused, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "THEME_ROWS", "menu_selection_index": 6})

    # ========================================================================
    # SECTION: Games tab: console list
    # ========================================================================

    elif active_tab == "Games" and layer in ("GAMES_LIST", "TAB_SELECTION"):
        import os
        from game_deck import CONSOLE_LABELS, games_list_consoles

        cols = 4
        console_list = games_list_consoles()
        total = len(console_list)
        cur_sel_g  = app_state.get("menu_selection_index", 0)
        # WARNING: owner 2026-12-01: the consoles that need a graphics card leave the list when CPU Only is picked, so a highlight past the shorter list goes to its last console.
        if layer == "GAMES_LIST" and isinstance(cur_sel_g, int) and total <= cur_sel_g < 95:
            cur_sel_g = total - 1
            app_state["menu_selection_index"] = cur_sel_g

        PAGE_SIZE  = cols * 3
        num_pages  = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        if layer == "GAMES_LIST" and cur_sel_g < total:
            games_page = min(cur_sel_g // PAGE_SIZE, num_pages - 1)
            app_state["games_tab_page"] = games_page
        else:
            games_page = min(app_state.get("games_tab_page", 0), num_pages - 1)
        page_start  = games_page * PAGE_SIZE
        page_items  = console_list[page_start:page_start + PAGE_SIZE]

        x_pad, y_pad = 8, 8
        cell_w = (content_w - (x_pad * (cols - 1)) - 20) // cols
        cell_h = max(52, int(content_h * 0.16))
        grid_start_x = cx + 10
        grid_start_y = content_y + 14

        logos_dir   = os.path.join(media.resolve_main_dir(), "images", "logos")
        enabled_map = db.config.get("consoles_enabled", {}) if db else {}

        for local_idx, console_key in enumerate(page_items):
            idx    = page_start + local_idx
            r_pos  = local_idx // cols
            c_pos  = local_idx % cols
            cell_x = grid_start_x + c_pos * (cell_w + x_pad)
            cell_y = grid_start_y + r_pos * (cell_h + y_pad)

            is_focused = (layer == "GAMES_LIST" and cur_sel_g == idx)
            default_on = _console_on_by_default(console_key)
            is_on      = enabled_map.get(console_key, default_on)
            dot_color  = OFF_GREEN if is_on else OFF_RED

            menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON, (cell_x, cell_y, cell_w, cell_h), border_radius=6)
            menu_skin.mark_tile(menu_canvas, (cell_x, cell_y, cell_w, cell_h))
            _mouse_menu((cell_x, cell_y, cell_w, cell_h), "GAMES_LIST", idx)
            if is_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (cell_x, cell_y, cell_w, cell_h), SELECTION_BORDER_WIDTH, border_radius=6)

            inset_pad = 6
            inset_x   = cell_x + inset_pad
            inset_y   = cell_y + inset_pad
            inset_w   = cell_w - inset_pad * 2
            inset_h   = cell_h - inset_pad * 2
            menu_skin.rect(menu_canvas, (0, 0, 0), (inset_x, inset_y, inset_w, inset_h), border_radius=4)

            logo_path           = os.path.join(logos_dir, f"{console_key}.png")
            logo_drawn          = False
            _menu_logo_cache    = app_state.setdefault("_menu_logo_cache", {})
            _menu_logo_raw_cache = app_state.setdefault("_menu_logo_raw_cache", {})
            # WARNING: owner 2026-12-10: the logo fits inside the tile's glowing border (menu_skin.face_rect of the tile), not onto it.
            _logo_box           = menu_skin.face_rect((cell_x, cell_y, cell_w, cell_h))
            _cache_key          = (console_key, _logo_box.w, _logo_box.h)
            if _cache_key not in _menu_logo_cache:
                logo_raw = _menu_logo_raw_cache.get(console_key, "MISS")
                if logo_raw == "MISS":
                    try:
                        logo_raw = (pygame.image.load(logo_path).convert_alpha()
                                    if os.path.exists(logo_path) else None)
                    except Exception as _swallowed_error:
                        _log_swallowed("_build_settings_overlay_menu: logo_raw = pygame.image.load(logo_path).convert_alpha() if os.path....", _swallowed_error)
                        logo_raw = None
                    if logo_raw is not None:
                        logo_raw = _crop_logo_to_artwork(logo_raw)
                    _menu_logo_raw_cache[console_key] = logo_raw
                if logo_raw is not None:
                    _menu_logo_cache[_cache_key] = _fit_logo_to_box(
                        logo_raw, _logo_box.w, _logo_box.h
                    )
                else:
                    _menu_logo_cache[_cache_key] = None
            logo_surf = _menu_logo_cache.get(_cache_key)
            if logo_surf is not None:
                lx = _logo_box.centerx - (logo_surf.get_width()  // 2)
                ly = _logo_box.centery - (logo_surf.get_height() // 2)
                menu_canvas.blit(logo_surf, (lx, ly))
                logo_drawn = True
            if not logo_drawn:
                lbl_name = f_body.render(CONSOLE_LABELS.get(console_key, console_key), True, TEXT_WHITE)
                menu_canvas.blit(lbl_name, (_logo_box.x, _logo_box.centery - lbl_name.get_height() // 2))

            # WARNING: owner 2026-12-09: the consoles' on/off dot is the same green and red light as the channels' (menu_skin.draw_light); the plain dot only when a picture is missing.
            if not menu_skin.draw_light(menu_canvas, (cell_x + cell_w - 18, cell_y + 18), 5, is_on):
                menu_skin.circle(menu_canvas, dot_color, (cell_x + cell_w - 18, cell_y + 18), 5)

        arrow_btn_y = grid_start_y + 3 * (cell_h + y_pad) - y_pad + 10
        arrow_btn_w = 44
        arrow_btn_h = 30
        arrow_btn_x = cx + content_w - arrow_btn_w - 14
        # WARNING: owner 2026-12-01: "the second menu of lists of games needs 2 arrows or you cant ever go back to page one"; back (104) sits left of next (102), each shown only where it leads somewhere (menu_nav.games_page_arrows).
        _show_back, _show_next = menu_nav.games_page_arrows(games_page, total)
        for _arrow_sel, _arrow_char, _arrow_x, _shown in ((104, "\u25c4", arrow_btn_x - (arrow_btn_w + 10 if _show_next else 0), _show_back),
                                                          (102, "\u25ba", arrow_btn_x, _show_next)):
            if not _shown:
                continue
            is_arrow_focused = (layer == "GAMES_LIST" and cur_sel_g == _arrow_sel)
            arrow_bg = COLOR_MENU_ON_BLUE_EDGE if is_arrow_focused else COLOR_MENU_ON_BLUE
            _mouse_menu((_arrow_x, arrow_btn_y, arrow_btn_w, arrow_btn_h), "GAMES_LIST", _arrow_sel)
            draw_page_arrow(menu_canvas, (_arrow_x, arrow_btn_y, arrow_btn_w, arrow_btn_h), "left" if _arrow_sel == 104 else "right",
                            lambda _x=_arrow_x, _bg=arrow_bg: menu_skin.rect(menu_canvas, _bg, (_x, arrow_btn_y, arrow_btn_w, arrow_btn_h), border_radius=6),
                            _arrow_char, f_body, TEXT_WHITE, button_color=arrow_bg)
            if is_arrow_focused:
                _draw_highlight_rect(menu_canvas, NEON_GREEN,
                                 (_arrow_x, arrow_btn_y, arrow_btn_w, arrow_btn_h), SELECTION_BORDER_WIDTH, border_radius=6)

        kiosk_on_gl       = db.config.get("kiosk_mode_enabled",          False) if db else False
        mm_enabled        = db.config.get("ch03_menu_music_enabled",     True)  if db else True
        mm_playlist       = db.config.get("ch03_menu_music",             [])    if db else []
        mm_count          = len(mm_playlist)
        ss_on             = db.config.get("ch03_screensaver_enabled",    True)  if db else True
        all_profiles_sync = db.config.get("all_profiles_sync",           False) if db else False
        ss_timeout_min    = db.config.get("ch03_screensaver_timeout_min", 5)    if db else 5
        is_timer_focused  = (cur_sel_g == 100)
        is_set_focused    = (cur_sel_g == 96)

        timer_val_str = f"{ss_timeout_min} min"
        TIMER_VAL_MAX_STR = "30 min"
        if mm_count == 1:
            mm_badge_txt = "1 track"
        elif mm_count > 1:
            mm_badge_txt = f"{mm_count} tracks"
        else:
            mm_badge_txt = "Add"
        MM_BADGE_MAX_STR = "100 tracks"
        PROFILE_BADGE_MAX_STR = "Profile 8"

        is_sync_focused = (cur_sel_g == 103)
        sync_target      = int(db.config.get("all_profiles_sync_target", 1)) if db else 1
        sync_val_str     = f"Profile {sync_target}"

        BADGE_W = max(f_ch_btn.size(PROFILE_BADGE_MAX_STR)[0],
                      f_ch_btn.size(TIMER_VAL_MAX_STR)[0],
                      f_ch_btn.size(MM_BADGE_MAX_STR)[0]) + 18

        _toggle_w = lambda lbl: f_ch_btn.size(lbl)[0] + 24 + 10 + 55
        left_col_w = max(_toggle_w("All Consoles"), _toggle_w("Screen Saver:"), _toggle_w("Game Music:"))

        _all_settings_pair_w = _toggle_w("All Settings") + 10 + BADGE_W

        _timer_w = f_ch_btn.size("Screen Saver Timer")[0] + 24 + 10 + BADGE_W
        right_col_w = max(_all_settings_pair_w, _timer_w)
        if not kiosk_on_gl:
            _set_w = f_ch_btn.size("Set Music")[0] + 24 + 10 + BADGE_W
            right_col_w = max(right_col_w, _set_w)

        col_gap = 93
        GROUP_SHIFT_LEFT = CHANNEL_GRID_GROUP_SHIFT_LEFT_PX
        _col_left_x_base = grid_start_x + 169 - GROUP_SHIFT_LEFT
        # WARNING: the right column position comes from the left column's original spot; keep it ahead of the left-column nudge.
        col_right_x = _col_left_x_base + left_col_w + col_gap
        LEFT_COL_SHIFT = CHANNEL_GRID_LEFT_COL_SHIFT_PX
        col_left_x  = _col_left_x_base + LEFT_COL_SHIFT
        grid_bottom_y = grid_start_y + 3 * (cell_h + y_pad) - y_pad
        row1_y = grid_bottom_y + 40
        row_gap = 52
        row2_y = row1_y + row_gap
        row3_y = row2_y + row_gap
        row_h  = 28
        pill_w, pill_h = 55, 24

        def _draw_toggle(surf, x, y, label, is_on, focused, box_w=None, sel=None):
            """Label in a blue box + sliding pill knob."""
            lbl_s = f_ch_btn.render(label, True, TEXT_WHITE)
            bw    = box_w if box_w is not None else (lbl_s.get_width() + 24)
            if sel is not None:
                _mouse_menu((x, y, bw + 10 + pill_w, row_h), "GAMES_LIST", sel)
            bcol  = COLOR_MENU_ON_BLUE_EDGE if focused else COLOR_MENU_ON_BLUE
            menu_skin.rect(surf, bcol, (x, y, bw, row_h), border_radius=5)
            if focused:
                _aa_rounded_rect(surf, NEON_GREEN, (x, y, bw, row_h), SELECTION_BORDER_WIDTH, border_radius=5)
            surf.blit(lbl_s, (x + (bw - lbl_s.get_width()) // 2, y + (row_h - lbl_s.get_height()) // 2))
            px  = x + bw + 10
            py  = y + (row_h - pill_h) // 2
            pbg = OFF_GREEN if is_on else COLOR_MENU_SWITCH_OFF
            menu_skin.rect(surf, pbg, (px, py, pill_w, pill_h), border_radius=12)
            if focused:
                _aa_rounded_rect(surf, NEON_GREEN, (px, py, pill_w, pill_h), SELECTION_BORDER_WIDTH, border_radius=12)
            hx = px + pill_w - 12 if is_on else px + 12
            menu_skin.circle(surf, TEXT_WHITE, (hx, py + pill_h // 2), 9)
            if focused:
                menu_skin.circle(surf, NEON_GREEN, (hx, py + pill_h // 2), 11, SELECTION_BORDER_WIDTH)

        left_box_w = max(f_ch_btn.size("All Consoles")[0], f_ch_btn.size("Screen Saver:")[0],
                          f_ch_btn.size("Game Music:")[0]) + 24

        allcon_others = [c for c in console_list if c not in ("DVD", "CD")]
        allcon_all_on = bool(allcon_others) and all(enabled_map.get(c, False) for c in allcon_others)
        _draw_toggle(menu_canvas, col_left_x, row1_y, "All Consoles", allcon_all_on, cur_sel_g == 95, box_w=left_box_w, sel=95)

        _draw_toggle(menu_canvas, col_left_x, row2_y, "Screen Saver:", ss_on, cur_sel_g == 98, box_w=left_box_w, sel=98)

        _draw_toggle(menu_canvas, col_left_x, row3_y, "Game Music:", mm_enabled, cur_sel_g == 97, box_w=left_box_w, sel=97)

        _draw_toggle(menu_canvas, col_right_x, row1_y, "All Settings", all_profiles_sync, cur_sel_g == 101, sel=101)

        all_settings_w   = _toggle_w("All Settings")
        sync_badge_x     = col_right_x + all_settings_w + 10
        if all_profiles_sync:
            sync_val_col = COLOR_MENU_VALUE_MINT if is_sync_focused else TEXT_WHITE
        else:
            sync_val_col = COLOR_MENU_OFF_LABEL_GREY
        lbl_sv           = f_ch_btn.render(sync_val_str, True, sync_val_col)
        sync_badge_w     = BADGE_W
        menu_skin.rect(menu_canvas, (0, 0, 0),
                         (sync_badge_x, row1_y, sync_badge_w, row_h), border_radius=4)
        _mouse_menu((sync_badge_x, row1_y, sync_badge_w, row_h), "GAMES_LIST", 103)
        if is_sync_focused:
            _draw_highlight_rect(menu_canvas, NEON_GREEN,
                             (sync_badge_x, row1_y, sync_badge_w, row_h), SELECTION_BORDER_WIDTH, border_radius=4)
        menu_canvas.blit(lbl_sv, (sync_badge_x + (sync_badge_w - lbl_sv.get_width()) // 2,
                                   row1_y + (row_h - lbl_sv.get_height()) // 2))

        timer_lbl_col    = TEXT_WHITE if ss_on else COLOR_MENU_OFF_LABEL_GREY
        timer_lbl_surf   = f_ch_btn.render("Screen Saver Timer", True, timer_lbl_col)
        timer_btn_w      = max(all_settings_w, timer_lbl_surf.get_width() + 24)
        timer_btn_col    = COLOR_MENU_ON_BLUE if ss_on else COLOR_MENU_OFF_BUTTON
        menu_skin.rect(menu_canvas, timer_btn_col,
                         (col_right_x, row2_y, timer_btn_w, row_h), border_radius=5)
        _mouse_menu((col_right_x, row2_y, timer_btn_w + 10 + BADGE_W, row_h), "GAMES_LIST", 100)
        if is_timer_focused:
            _draw_highlight_rect(menu_canvas, NEON_GREEN,
                             (col_right_x, row2_y, timer_btn_w, row_h), SELECTION_BORDER_WIDTH, border_radius=5)
        menu_canvas.blit(timer_lbl_surf,
                         (col_right_x + (timer_btn_w - timer_lbl_surf.get_width()) // 2,
                          row2_y + (row_h - timer_lbl_surf.get_height()) // 2))
        if ss_on:
            val_col = COLOR_MENU_VALUE_MINT if is_timer_focused else TEXT_WHITE
        else:
            val_col = COLOR_MENU_OFF_LABEL_GREY
        lbl_tv      = f_ch_btn.render(timer_val_str, True, val_col)
        val_badge_x = col_right_x + timer_btn_w + 10
        val_badge_w = BADGE_W
        menu_skin.rect(menu_canvas, (0, 0, 0),
                         (val_badge_x, row2_y, val_badge_w, row_h), border_radius=4)
        if is_timer_focused:
            _draw_highlight_rect(menu_canvas, NEON_GREEN,
                             (val_badge_x, row2_y, val_badge_w, row_h), SELECTION_BORDER_WIDTH, border_radius=4)
        menu_canvas.blit(lbl_tv, (val_badge_x + (val_badge_w - lbl_tv.get_width()) // 2,
                                   row2_y + (row_h - lbl_tv.get_height()) // 2))

        if not kiosk_on_gl:
            btn_col        = COLOR_MENU_ON_BLUE if mm_enabled else COLOR_MENU_OFF_BUTTON
            btn_lbl_col    = TEXT_WHITE if mm_enabled else COLOR_MENU_OFF_LABEL_GREY
            btn_lbl        = f_ch_btn.render("Set Music", True, btn_lbl_col)
            set_btn_w      = max(all_settings_w, btn_lbl.get_width() + 24)
            menu_skin.rect(menu_canvas, btn_col,    (col_right_x, row3_y, set_btn_w, row_h), border_radius=5)
            _mouse_menu((col_right_x, row3_y, set_btn_w + 10 + BADGE_W, row_h), "GAMES_LIST", 96)
            if is_set_focused:
                _draw_highlight_rect(menu_canvas, NEON_GREEN,
                                 (col_right_x, row3_y, set_btn_w, row_h), SELECTION_BORDER_WIDTH, border_radius=5)
            menu_canvas.blit(btn_lbl, (col_right_x + (set_btn_w - btn_lbl.get_width()) // 2,
                                        row3_y + (row_h - btn_lbl.get_height()) // 2))
            badge_col  = COLOR_BUTTON_TOGGLE_ADD
            if mm_enabled:
                badge_txt_col = COLOR_MENU_VALUE_MINT if is_set_focused else TEXT_WHITE
            else:
                badge_txt_col = COLOR_MENU_OFF_LABEL_GREY
            badge_surf = f_ch_btn.render(mm_badge_txt, True, badge_txt_col)
            badge_x    = col_right_x + set_btn_w + 10
            badge_w    = BADGE_W
            menu_skin.rect(menu_canvas, badge_col,
                             (badge_x, row3_y, badge_w, row_h), border_radius=4)
            if is_set_focused:
                _draw_highlight_rect(menu_canvas, NEON_GREEN,
                                 (badge_x, row3_y, badge_w, row_h), SELECTION_BORDER_WIDTH, border_radius=4)
            menu_canvas.blit(badge_surf, (badge_x + (badge_w - badge_surf.get_width()) // 2,
                                           row3_y + (row_h - badge_surf.get_height()) // 2))

        is_close_g = (cur_sel_g == 99)
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_g, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "GAMES_LIST", "menu_selection_index": 99})

    # ========================================================================
    # SECTION: Games tab: console sub-menu
    # ========================================================================

    elif active_tab == "Games" and layer == "GAMES_SUB_MENU":
        import os
        from game_deck import CONSOLE_LABELS

        console_key = app_state.get("games_selected_console", "DVD")
        sub_row     = app_state.get("games_sub_row", 0)

        def _mouse_gs(rect, row):
            mouse_target(menu_canvas, rect, {"menu_layer": "GAMES_SUB_MENU", "games_sub_row": row})
        enabled_map = db.config.get("consoles_enabled", {}) if db else {}
        default_on  = _console_on_by_default(console_key)
        is_on       = True if console_key == "MENU" else enabled_map.get(console_key, default_on)

        logos_dir = os.path.join(media.resolve_main_dir(), "images", "logos")

        header_box_h = max(52, int(content_h * 0.18))
        header_box_w = content_w // 3
        header_box_x = cx + (content_w // 2) - (header_box_w // 2)
        header_box_y = content_y + 10

        logo_path  = os.path.join(logos_dir, f"{console_key}.png")
        logo_drawn = False
        _sub_logo_cache = app_state.setdefault("_sub_logo_cache", {})
        _menu_logo_raw_cache = app_state.setdefault("_menu_logo_raw_cache", {})
        _sub_key = (console_key, header_box_w, header_box_h)
        if _sub_key not in _sub_logo_cache and os.path.exists(logo_path):
            try:
                logo_raw = _menu_logo_raw_cache.get(console_key, "MISS")
                if logo_raw == "MISS":
                    logo_raw = pygame.image.load(logo_path).convert_alpha()
                    logo_raw = _crop_logo_to_artwork(logo_raw)
                    _menu_logo_raw_cache[console_key] = logo_raw
                _sub_logo_cache[_sub_key] = _fit_logo_to_box(
                    logo_raw, header_box_w, header_box_h
                )
            except Exception as _swallowed_error:
                _log_swallowed("_build_settings_overlay_menu: logo_raw = _menu_logo_raw_cache.get(console_key, 'MISS')", _swallowed_error)
                _sub_logo_cache[_sub_key] = None
        logo_surf = _sub_logo_cache.get(_sub_key)
        if logo_surf is not None:
            lx = header_box_x + (header_box_w // 2) - (logo_surf.get_width() // 2)
            ly = header_box_y + (header_box_h // 2) - (logo_surf.get_height() // 2)
            menu_canvas.blit(logo_surf, (lx, ly))
            logo_drawn = True
        if not logo_drawn:
            lbl_sub = _menu_title_surface(CONSOLE_LABELS.get(console_key, console_key))
            _blit_menu_title(menu_canvas, lbl_sub,
                             header_box_x + header_box_w // 2 - lbl_sub.get_width() // 2,
                             header_box_y + header_box_h // 2 - lbl_sub.get_height() // 2)

        top_y  = header_box_y + header_box_h + 14
        row_x  = cx + 35
        row_w  = content_w - 70
        cell_h = 48
        y_gap  = 14

        short_row_w = 420

        _active_console_count = 0
        if db is not None:
            from game_deck import CONSOLE_ORDER as _CON_ORDER
            _con_enabled_map = db.config.get("consoles_enabled", {})
            for _c in _CON_ORDER:
                if _c == "MENU":
                    continue
                if _con_enabled_map.get(_c, _console_on_by_default(_c)):
                    _active_console_count += 1
        _is_last_console = is_on and (_active_console_count <= 1)

        if console_key != "MENU":
            is_toggle_focused = (not _is_last_console) and (sub_row == 0)
            _toggle_label_color = COLOR_MENU_LAST_ITEM_TEXT if _is_last_console else (NEON_GREEN if is_toggle_focused else TEXT_WHITE)
            lbl_toggle_txt = f_ch_label.render("On/Off:", True, _toggle_label_color)
            menu_canvas.blit(lbl_toggle_txt, (cx + 25, top_y + 4))

            if _is_last_console:
                sw_bg = COLOR_MENU_LOCKED_SWITCH_ON
                sw_handle_col = COLOR_MENU_LOCKED_SWITCH_KNOB
                menu_skin.rect(menu_canvas, COLOR_MENU_PADLOCK, (cx + 208, top_y + 4, 10, 8), border_radius=2)
                menu_skin.circle(menu_canvas, COLOR_MENU_PADLOCK, (cx + 213, top_y + 4), 4, 2)
            else:
                sw_bg = OFF_GREEN if is_on else COLOR_MENU_SWITCH_OFF
                sw_handle_col = TEXT_WHITE

            menu_skin.rect(menu_canvas, sw_bg, (cx + 145, top_y, 55, 24), border_radius=12)
            if not _is_last_console:
                _mouse_gs((cx + 25, top_y - 4, 175, 32), 0)
            if is_toggle_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (cx + 145, top_y, 55, 24), SELECTION_BORDER_WIDTH, border_radius=12)
            sw_handle_x = cx + 187 if is_on else cx + 157
            menu_skin.circle(menu_canvas, sw_handle_col, (sw_handle_x, top_y + 12), 9)
            if is_toggle_focused:
                menu_skin.circle(menu_canvas, NEON_GREEN, (sw_handle_x, top_y + 12), 11, SELECTION_BORDER_WIDTH)

        if not is_on:
            f_msg = _get_font("Courier New", 18, bold=True)
            lbl_msg1 = f_msg.render("CONSOLE IS CURRENTLY DISABLED", True, OFF_RED)
            lbl_msg2 = f_msg.render("Enable the console to access settings", True, TEXT_WHITE)
            msg_y = top_y + cell_h + 30
            menu_canvas.blit(lbl_msg1, (cx + content_w // 2 - lbl_msg1.get_width() // 2, msg_y))
            menu_canvas.blit(lbl_msg2, (cx + content_w // 2 - lbl_msg2.get_width() // 2, msg_y + 34))

            is_close_focused = (sub_row == 1)
            _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN)
            _mouse_gs(_menu_close_rect(cx, content_w, content_y, content_h), 1)
        elif console_key == "CD":
            # WARNING: owner 2026-12-09: SCREEN: Cover Art / Visualizer / Screen Saver / Black and SONG END: Next Song / Repeat CD / Repeat Song / Back To List step on with Enter; Shuffle: is a switch.
            import cd_audio as _cd
            cd_full_rows = ["status"] + get_games_sub_menu_rows(db, app_state, console_key, is_on) + ["close"]
            _cfg = db.config if db is not None else {}
            for _row_id, _n, _label in (("disc_cover_art", 1, "CUSTOMIZE"),
                                        ("cd_screen", 2, "SCREEN: " + _cd.SCREEN_WORDS.get(_cfg.get("cd_screen", _cd.SCREEN_COVER), "Cover Art").upper()),
                                        ("cd_song_end", 3, "SONG END: " + _cd.SONG_END_WORDS.get(_cfg.get("cd_song_end", _cd.SONG_END_NEXT), "Next Song").upper()),
                                        ("cd_title", 4, "TITLE: " + _cd.TITLE_WORDS.get(_cfg.get("cd_title", _cd.TITLE_ALL), _cd.TITLE_WORDS[_cd.TITLE_ALL]))):
                _i = cd_full_rows.index(_row_id)
                _draw_menu_row_button(menu_canvas, (row_x, top_y + (cell_h + y_gap) * _n, short_row_w, cell_h), _label, sub_row == _i,
                                      lambda r, _i=_i: _mouse_gs(r, _i), focus_color=NEON_GREEN)
            _cd_right_x = cx + content_w - content_w // 3 - 40
            _i = cd_full_rows.index("cd_shuffle")
            _draw_menu_switch(menu_canvas, "Shuffle:", _cd_right_x, top_y + (cell_h + y_gap) * 2, _cd_right_x + 210,
                              bool(_cfg.get("cd_shuffle", False)), sub_row == _i, lambda r, _i=_i: _mouse_gs(r, _i), focus_color=NEON_GREEN)
            is_close_focused = (sub_row == cd_full_rows.index("close"))
            _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN)
            _mouse_gs(_menu_close_rect(cx, content_w, content_y, content_h), cd_full_rows.index("close"))
        elif console_key == "DVD":
            dvd_sub_rows  = get_games_sub_menu_rows(db, app_state, console_key, is_on)
            dvd_full_rows = ["status"] + dvd_sub_rows + ["close"]

            is_map_focused = (sub_row == dvd_full_rows.index("dvd_button_mapping"))
            _map_grey = kiosk_greys_games_row(db, "dvd_button_mapping")
            menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON_GREYED if _map_grey else COLOR_MENU_BUTTON, (row_x, top_y + cell_h + y_gap, short_row_w, cell_h), border_radius=6)
            _mouse_gs((row_x, top_y + cell_h + y_gap, short_row_w, cell_h), dvd_full_rows.index("dvd_button_mapping"))
            if is_map_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, top_y + cell_h + y_gap, short_row_w, cell_h), SELECTION_BORDER_WIDTH, border_radius=6)
            lbl_map = f_ch_label.render("BUTTON MAPPING", True, COLOR_MENU_TEXT_GREYED if _map_grey else (NEON_GREEN if is_map_focused else TEXT_WHITE))
            menu_canvas.blit(lbl_map, (row_x + 20, top_y + cell_h + y_gap + cell_h // 2 - lbl_map.get_height() // 2))

            _dvd_mode_val   = db.config.get("dvd_screen_mode", "normal") if db is not None else "normal"
            _dvd_mode_labels = {"normal": "Normal Mode", "stretch": "Stretch Fit",
                                 "crop": "Crop Fit", "panscan": "Pan & Scan"}

            mode_row_y = top_y + (cell_h + y_gap) * 2
            is_mode_focused = (sub_row == dvd_full_rows.index("dvd_screen_mode"))
            menu_skin.rect(menu_canvas, COLOR_MENU_BUTTON, (row_x, mode_row_y, short_row_w, cell_h), border_radius=6)
            _mouse_gs((row_x, mode_row_y, short_row_w, cell_h), dvd_full_rows.index("dvd_screen_mode"))
            if is_mode_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, mode_row_y, short_row_w, cell_h), SELECTION_BORDER_WIDTH, border_radius=6)
            lbl_mode = f_ch_label.render(
                f"SCREEN MODE: {_dvd_mode_labels.get(_dvd_mode_val, _dvd_mode_val).upper()}",
                True, NEON_GREEN if is_mode_focused else TEXT_WHITE
            )
            menu_canvas.blit(lbl_mode, (row_x + 20, mode_row_y + cell_h // 2 - lbl_mode.get_height() // 2))

            _dvd_audio_track_count = app_state.get("dvd_audio_track_count", 0)
            _dvd_audio_enabled = _dvd_audio_track_count > 1
            audio_row_y = top_y + (cell_h + y_gap) * 3
            is_audio_focused = (sub_row == dvd_full_rows.index("dvd_audio_track"))
            _audio_bg = COLOR_BUTTON_AUDIO_TRACK if _dvd_audio_enabled else COLOR_MENU_BUTTON_GREYED
            _audio_txt_color = COLOR_BUTTON_AUDIO_TRACK_TEXT if _dvd_audio_enabled else COLOR_MENU_TEXT_GREYED
            menu_skin.rect(menu_canvas, _audio_bg, (row_x, audio_row_y, short_row_w, cell_h), border_radius=6)
            _mouse_gs((row_x, audio_row_y, short_row_w, cell_h), dvd_full_rows.index("dvd_audio_track"))
            if is_audio_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (row_x, audio_row_y, short_row_w, cell_h), SELECTION_BORDER_WIDTH, border_radius=6)
            lbl_audio = f_ch_label.render(
                "CHANGE AUDIO SELECTION", True, _audio_txt_color
            )
            menu_canvas.blit(lbl_audio, (row_x + 20, audio_row_y + cell_h // 2 - lbl_audio.get_height() // 2))

            # WARNING: owner 2026-12-09: the DVD player's Cover Art switch and folder live in their own sub menu, opened from COVER ART.
            _dvd_cover_idx = dvd_full_rows.index("disc_cover_art")
            _draw_menu_row_button(menu_canvas, (row_x, top_y + (cell_h + y_gap) * 4, short_row_w, cell_h), "CUSTOMIZE",
                                  sub_row == _dvd_cover_idx, lambda r, _i=_dvd_cover_idx: _mouse_gs(r, _i), focus_color=NEON_GREEN)

            _cap_right_col_w = content_w // 3
            _cap_right_margin = 40
            _cap_right_col_x = cx + content_w - _cap_right_col_w - _cap_right_margin

            _draw_console_splash_panel(menu_canvas, db, console_key, cx, content_w, top_y,
                                        cell_h, y_gap, dvd_full_rows, sub_row, f_ch_label,
                                        NEON_GREEN, TEXT_WHITE, OFF_GREEN)

            _captions_row_y = top_y + (cell_h + y_gap) * 2
            _cap_mode_locked = _mode_locks("dvd_captions_enabled")
            captions_on = (db.config.get("dvd_captions_enabled", False) and not _cap_mode_locked) if db is not None else False
            is_captions_focused = (sub_row == dvd_full_rows.index("dvd_captions_toggle"))
            lbl_captions_txt = f_ch_label.render("Captions:", True, NEON_GREEN if is_captions_focused else (COLOR_MENU_TEXT_GREYED if _cap_mode_locked else TEXT_WHITE))
            menu_canvas.blit(lbl_captions_txt, (_cap_right_col_x, _captions_row_y + 4))

            _cap_sw_x = _cap_right_col_x + _cap_right_col_w - 55
            _cap_sw_bg = COLOR_MENU_BUTTON_GREYED if _cap_mode_locked else (OFF_GREEN if captions_on else COLOR_MENU_SWITCH_OFF)
            menu_skin.rect(menu_canvas, _cap_sw_bg, (_cap_sw_x, _captions_row_y, 55, 24), border_radius=12)
            _mouse_gs((_cap_right_col_x, _captions_row_y - 4, _cap_sw_x + 55 - _cap_right_col_x, 32), dvd_full_rows.index("dvd_captions_toggle"))
            if is_captions_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (_cap_sw_x, _captions_row_y, 55, 24), SELECTION_BORDER_WIDTH, border_radius=12)
            _cap_handle_x = _cap_sw_x + 42 if captions_on else _cap_sw_x + 12
            menu_skin.circle(menu_canvas, COLOR_MENU_DISABLED_GREY if _cap_mode_locked else TEXT_WHITE, (_cap_handle_x, _captions_row_y + 12), 9)
            if is_captions_focused:
                menu_skin.circle(menu_canvas, NEON_GREEN, (_cap_handle_x, _captions_row_y + 12), 11, SELECTION_BORDER_WIDTH)

            _resume_row_y = top_y + (cell_h + y_gap) * 3
            resume_on = db.config.get("dvd_resume_enabled", False) if db is not None else False
            is_resume_focused = (sub_row == dvd_full_rows.index("dvd_resume_toggle"))
            lbl_resume_txt = f_ch_label.render("Resume:", True, NEON_GREEN if is_resume_focused else TEXT_WHITE)
            menu_canvas.blit(lbl_resume_txt, (_cap_right_col_x, _resume_row_y + 4))

            _res_sw_x = _cap_sw_x
            _res_sw_bg = OFF_GREEN if resume_on else COLOR_MENU_SWITCH_OFF
            menu_skin.rect(menu_canvas, _res_sw_bg, (_res_sw_x, _resume_row_y, 55, 24), border_radius=12)
            _mouse_gs((_cap_right_col_x, _resume_row_y - 4, _res_sw_x + 55 - _cap_right_col_x, 32), dvd_full_rows.index("dvd_resume_toggle"))
            if is_resume_focused:
                _aa_rounded_rect(menu_canvas, NEON_GREEN, (_res_sw_x, _resume_row_y, 55, 24), SELECTION_BORDER_WIDTH, border_radius=12)
            _res_handle_x = _res_sw_x + 42 if resume_on else _res_sw_x + 12
            menu_skin.circle(menu_canvas, TEXT_WHITE, (_res_handle_x, _resume_row_y + 12), 9)
            if is_resume_focused:
                menu_skin.circle(menu_canvas, NEON_GREEN, (_res_handle_x, _resume_row_y + 12), 11, SELECTION_BORDER_WIDTH)

            _begin_idx = dvd_full_rows.index("dvd_beginning_toggle")
            _draw_menu_switch(menu_canvas, "Beginning Credits:", _cap_right_col_x, top_y + (cell_h + y_gap) * 4, _cap_sw_x,
                              bool(db.config.get("dvd_beginning_credits", False)) if db is not None else False,
                              sub_row == _begin_idx, lambda r, _i=_begin_idx: _mouse_gs(r, _i), focus_color=NEON_GREEN)

            is_close_focused = (sub_row == dvd_full_rows.index("close"))
            _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN)
            _mouse_gs(_menu_close_rect(cx, content_w, content_y, content_h), dvd_full_rows.index("close"))
        else:
            sub_rows = get_games_sub_menu_rows(db, app_state, console_key, is_on)
            full_rows = sub_rows + ["close"] if console_key == "MENU" else ["status"] + sub_rows + ["close"]

            grid_row_ids = [r for r in sub_rows if r in ("core_select", "controller_map", "core_options", "stick_deadzone", "multitap_toggle",
                                                           "menu_bg_select_image", "scans", "game_screen_mode", "customize")]
            has_disc = "disc" in sub_rows

            grid_y = top_y + cell_h + y_gap

            _multitap_on      = bool(db.config.get("multitap_enabled_global", False)) if db else False
            _switch_rows      = {"multitap_toggle": _multitap_on}

            _cur_game_mode   = db.config.get("game_screen_mode", "normal") if db else "normal"
            _game_mode_labels = {"normal": "Original", "stretch": "Stretch Fit", "forced_43": "Forced 4:3"}

            row_labels = {
                "core_select":    "CHANGE CORE",
                "controller_map": "CONTROLLER MAPPING",
                "core_options":   "CORE OPTIONS",
                "stick_deadzone": "STICK DEADZONE",
                "multitap_toggle": "MULTITAP (ALL CONSOLES)",
                "menu_bg_select_image": "BACKGROUND IMAGE",
                "scans":        "SCANS",
                "customize":    "CUSTOMIZE",
                "game_screen_mode":  f"GAME SCREEN MODE:  {_game_mode_labels.get(_cur_game_mode, _cur_game_mode).upper()}",
            }

            if console_key == "MENU":
                _menu_left_order  = list(menu_nav.GAMES_SUB_MENU_LEFT)
                _menu_right_order = list(menu_nav.GAMES_SUB_MENU_RIGHT)
                _left_ids  = [r for r in _menu_left_order if r in grid_row_ids]
                _right_ids = [r for r in _menu_right_order if r in grid_row_ids]
                _menu_col_gap = 30
                _menu_col_w   = (content_w - 70 - _menu_col_gap) // 2
                _left_col_x   = row_x
                _right_col_x  = row_x + _menu_col_w + _menu_col_gap

                # WARNING: owner 2026-11-28: the MENU page's buttons are spread evenly (the same space above, between and below them).
                _menu_n_rows   = max(len(_left_ids), len(_right_ids))
                _menu_top_bound    = header_box_y + header_box_h
                _menu_bottom_bound = content_y + content_h - 52
                _menu_row_gap  = max(10, (_menu_bottom_bound - _menu_top_bound - _menu_n_rows * cell_h) // (_menu_n_rows + 1))
                grid_y = _menu_top_bound + _menu_row_gap

                row_positions = {}
                for i, rid in enumerate(_left_ids):
                    row_positions[rid] = (_left_col_x, grid_y + i * (cell_h + _menu_row_gap), _menu_col_w)
                for i, rid in enumerate(_right_ids):
                    row_positions[rid] = (_right_col_x, grid_y + i * (cell_h + _menu_row_gap), _menu_col_w)
            else:
                row_positions = {rid: (row_x, grid_y + i * (cell_h + y_gap), short_row_w)
                                  for i, rid in enumerate(grid_row_ids)}

            for row_id in grid_row_ids:
                if row_id not in row_positions:
                    continue
                rx, ry, rw = row_positions[row_id]
                row_idx = full_rows.index(row_id)
                is_focused = (sub_row == row_idx)
                if row_id == "scans":
                    _row_bg = COLOR_MENU_BUTTON_BLUE
                    _row_txt_col = NEON_GREEN if is_focused else TEXT_WHITE
                else:
                    _row_bg = COLOR_MENU_BUTTON
                    _row_txt_col = NEON_GREEN if is_focused else TEXT_WHITE
                if kiosk_greys_games_row(db, row_id):
                    _row_bg = COLOR_MENU_BUTTON_GREYED
                    _row_txt_col = COLOR_MENU_TEXT_GREYED
                menu_skin.rect(menu_canvas, _row_bg, (rx, ry, rw, cell_h), border_radius=6)
                _mouse_gs((rx, ry, rw, cell_h), row_idx)
                if is_focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (rx, ry, rw, cell_h), SELECTION_BORDER_WIDTH, border_radius=6)
                lbl_r = f_ch_label.render(row_labels[row_id], True, _row_txt_col)
                menu_canvas.blit(lbl_r, (rx + 20, ry + cell_h // 2 - lbl_r.get_height() // 2))

                if row_id in _switch_rows:
                    _switch_on = _switch_rows[row_id]
                    _mt_sw_bg = OFF_GREEN if _switch_on else COLOR_MENU_SWITCH_OFF
                    _mt_sw_w, _mt_sw_h = 55, 24
                    _mt_sw_x = rx + rw - _mt_sw_w - 16
                    _mt_sw_y = ry + cell_h // 2 - _mt_sw_h // 2
                    menu_skin.rect(menu_canvas, _mt_sw_bg, (_mt_sw_x, _mt_sw_y, _mt_sw_w, _mt_sw_h), border_radius=12)
                    if is_focused:
                        _aa_rounded_rect(menu_canvas, NEON_GREEN, (_mt_sw_x, _mt_sw_y, _mt_sw_w, _mt_sw_h), SELECTION_BORDER_WIDTH, border_radius=12)
                    _mt_hx = _mt_sw_x + _mt_sw_w - 14 if _switch_on else _mt_sw_x + 14
                    menu_skin.circle(menu_canvas, TEXT_WHITE, (_mt_hx, _mt_sw_y + _mt_sw_h // 2), 9)
                    _mt_on_lbl = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True).render(
                        "ON" if _switch_on else "OFF", True,
                        COLOR_MENU_VALUE_MINT if _switch_on else COLOR_MENU_HINT_TEXT)
                    menu_canvas.blit(_mt_on_lbl, (_mt_sw_x - _mt_on_lbl.get_width() - 8,
                                                   _mt_sw_y + _mt_sw_h // 2 - _mt_on_lbl.get_height() // 2))

            all_profiles_cfg = db.config.get("console_profiles", {}) if db else {}
            con_prof_cfg     = all_profiles_cfg.get(console_key, {})
            active_profile   = int(con_prof_cfg.get("active", 1))

            # WARNING: owner 2026-12-25 (the minimum text size): SAVE PROFILES grew from 13 to MENU_MIN_FONT_PX, so it starts 4 px nearer the buttons above and the profile rows stay where they were, clear of the panel's bottom line.
            prof_section_y = grid_y + len(grid_row_ids) * (cell_h + y_gap) + 4
            prof_cell_h = 38
            prof_gap    = 6

            if console_key != "MENU":
                f_prof_label = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True)
                sec_lbl = f_prof_label.render("SAVE PROFILES", True, COLOR_MENU_SECTION_LABEL)
                menu_canvas.blit(sec_lbl, (row_x + 20, prof_section_y))
                prof_section_y += sec_lbl.get_height() + 4

                for p_num in (1, 2, 3):
                    row_idx = full_rows.index(f"profile{p_num}")
                    ry      = prof_section_y + (p_num - 1) * (prof_cell_h + prof_gap)
                    is_foc  = (sub_row == row_idx)
                    is_act  = (active_profile == p_num)

                    bg_col  = COLOR_MENU_PLAYER_ROW
                    bdr_col = NEON_GREEN if is_foc else COLOR_MENU_DISC_EDGE
                    menu_skin.rect(menu_canvas, bg_col,  (row_x, ry, short_row_w, prof_cell_h), border_radius=5)
                    _mouse_gs((row_x, ry, short_row_w, prof_cell_h), row_idx)
                    menu_skin.rect(menu_canvas, bdr_col, (row_x, ry, short_row_w, prof_cell_h), 2, border_radius=5)

                    txt_col = NEON_GREEN if is_foc else TEXT_WHITE
                    lbl_p   = f_ch_label.render(f"PROFILE  {p_num}", True, txt_col)
                    lbl_x   = row_x + 20
                    lbl_y   = ry + prof_cell_h // 2 - lbl_p.get_height() // 2
                    menu_canvas.blit(lbl_p, (lbl_x, lbl_y))

                    sq_size = 14
                    sq_x = lbl_x + lbl_p.get_width() + 14
                    sq_y = ry + prof_cell_h // 2 - sq_size // 2
                    if is_act:
                        menu_skin.rect(menu_canvas, COLOR_MENU_PLAYER_SQUARE, (sq_x, sq_y, sq_size, sq_size), border_radius=3)
                    else:
                        menu_skin.rect(menu_canvas, COLOR_MENU_CARD_EDGE, (sq_x, sq_y, sq_size, sq_size), 2, border_radius=3)

                    if is_act:
                        lbl_active = f_ch_label.render("ACTIVE", True, txt_col)
                        menu_canvas.blit(lbl_active, (sq_x + sq_size + 8, lbl_y))

            disc_row_y = prof_section_y + 3 * (prof_cell_h + prof_gap) + 10
            if has_disc:
                import sys as _sys
                _main = _sys.modules.get("__main__")
                _gd   = getattr(_main, "game_deck", None) if _main else None
                discs, cur_idx = _gd.get_psx_disc_info() if (_gd is not None and hasattr(_gd, "get_psx_disc_info")) else ([], -1)

                disc_row_idx = full_rows.index("disc")
                is_disc_focused = (sub_row == disc_row_idx)
                disc_available = bool(discs)
                has_next_disc = disc_available and (cur_idx < 0 or (cur_idx + 1) < len(discs))
                bg_col  = COLOR_MENU_BUTTON if has_next_disc else COLOR_MENU_DISC_GREYED
                bdr_col = NEON_GREEN if is_disc_focused else (COLOR_MENU_DISC_EDGE if has_next_disc else COLOR_MENU_EDGE_GREYED)
                disc_row_w = 620
                menu_skin.rect(menu_canvas, bg_col, (row_x, disc_row_y, disc_row_w, cell_h), border_radius=6)
                _mouse_gs((row_x, disc_row_y, disc_row_w, cell_h), disc_row_idx)
                menu_skin.rect(menu_canvas, bdr_col, (row_x, disc_row_y, disc_row_w, cell_h), 2, border_radius=6)
                txt_col = NEON_GREEN if (is_disc_focused and has_next_disc) else (TEXT_WHITE if has_next_disc else COLOR_MENU_DISC_TEXT_OFF)
                lbl_disc = f_ch_label.render("CHANGE DISC", True, txt_col)
                menu_canvas.blit(lbl_disc, (row_x + 20, disc_row_y + cell_h // 2 - lbl_disc.get_height() // 2))

                if not disc_available:
                    val_str = "NO MULTI-DISC GAME LOADED"
                    val_col = COLOR_MENU_DISC_TEXT_OFF
                elif cur_idx < 0:
                    val_str = f"{len(discs)} DISCS FOUND"
                    if is_disc_focused:
                        val_str = [val_str + "  --", ("enter",), "FOR DISC 1"]
                    val_col = COLOR_MENU_VALUE_MINT if is_disc_focused else TEXT_WHITE
                elif has_next_disc:
                    val_str = f"ON DISC {cur_idx + 1} / {len(discs)}"
                    if is_disc_focused:
                        val_str = [val_str + "  --", ("enter",), f"FOR DISC {cur_idx + 2}"]
                    val_col = COLOR_MENU_VALUE_MINT if is_disc_focused else TEXT_WHITE
                else:
                    val_str = f"FINAL DISC ({cur_idx + 1} / {len(discs)}) -- NO SWAP AVAILABLE"
                    val_col = COLOR_MENU_DISC_TEXT_OFF
                _val_parts = val_str if isinstance(val_str, list) else [val_str]
                _val_w = key_hint_size(_val_parts, f_ch_label, None)[0]
                draw_key_hint(menu_canvas, _val_parts, row_x + disc_row_w - _val_w - 16,
                              disc_row_y + cell_h // 2, f_ch_label, val_col)

            if console_key != "MENU":
                _draw_console_splash_panel(menu_canvas, db, console_key, cx, content_w, top_y,
                                            cell_h, y_gap, full_rows, sub_row, f_ch_label,
                                            NEON_GREEN, TEXT_WHITE, OFF_GREEN)

            if console_key == "MENU":
                _flash_msg = app_state.get("_games_menu_flash_msg")
                _flash_at  = app_state.get("_games_menu_flash_at")
                if _flash_msg and _flash_at is not None and (pygame.time.get_ticks() - _flash_at) < 2000:
                    f_flash = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True)
                    lbl_flash = f_flash.render(_flash_msg, True, COLOR_MENU_FLASH_TEXT)
                    menu_canvas.blit(lbl_flash, (cx + content_w // 2 - lbl_flash.get_width() // 2,
                                                  content_y + content_h - 52 - lbl_flash.get_height() - 10))

            close_row = full_rows.index("close")
            is_close_focused = (sub_row == close_row)
            _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_close_focused, f_ch_btn, NEON_GREEN)
            _mouse_gs(_menu_close_rect(cx, content_w, content_y, content_h), close_row)

    # ========================================================================
    # SECTION: Games tab: scans
    # ========================================================================

    elif active_tab == "Games" and layer == "DISC_COVER_ART":
        _draw_disc_cover_page(menu_canvas, app_state, db, cx, content_y, content_w, content_h, NEON_GREEN, f_ch_label, f_ch_btn)

    elif active_tab == "Games" and layer == "GAMES_SCANS_SUB_MENU":
        # WARNING: owner 2026-11-28: each scan sits beside its clear button (menu_nav.GAMES_SCANS_LEFT / _RIGHT); a clear button with nothing to clear is greyed. Cover art moved to the Media Organizer's Scrapers tab (owner 2026-12-09: "Take them out").
        lbl_hdr = _menu_title_surface("Scans")
        _sc_title_y = content_y + MENU_TITLE_TOP_PX
        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, _sc_title_y)
        _sc_sel = app_state.get("games_scans_row", 0)
        _sc_rows = menu_nav.games_scans_rows()
        _sc_live = games_scan_buttons_live()
        _sc_cell_h = 48
        _sc_col_gap = 30
        _sc_col_w = (content_w - 70 - _sc_col_gap) // 2
        _sc_n = len(menu_nav.GAMES_SCANS_LEFT)
        _sc_area_top = _sc_title_y + lbl_hdr.get_height()
        _sc_gap = max(10, (content_y + content_h - 52 - _sc_area_top - _sc_n * _sc_cell_h) // (_sc_n + 1))
        for _ci, _column in enumerate((menu_nav.GAMES_SCANS_LEFT, menu_nav.GAMES_SCANS_RIGHT)):
            _sx = cx + 35 + _ci * (_sc_col_w + _sc_col_gap)
            for _pi, _rid in enumerate(_column):
                _sy = _sc_area_top + _sc_gap + _pi * (_sc_cell_h + _sc_gap)
                _focused = _sc_sel == _sc_rows.index(_rid)
                _live = _sc_live.get(_rid, False)
                _bg = (COLOR_BUTTON_ADD if _ci == 0 else COLOR_BUTTON_CLEAR) if _live else COLOR_MENU_BUTTON_GREYED
                _txt = (NEON_GREEN if _focused else TEXT_WHITE) if _live else COLOR_MENU_TEXT_GREYED
                menu_skin.rect(menu_canvas, _bg, (_sx, _sy, _sc_col_w, _sc_cell_h), border_radius=6)
                mouse_target(menu_canvas, (_sx, _sy, _sc_col_w, _sc_cell_h), {"menu_layer": "GAMES_SCANS_SUB_MENU", "games_scans_row": _sc_rows.index(_rid)})
                if _focused:
                    _aa_rounded_rect(menu_canvas, NEON_GREEN, (_sx, _sy, _sc_col_w, _sc_cell_h), SELECTION_BORDER_WIDTH, border_radius=6)
                _lbl = f_ch_label.render(GAMES_SCAN_LABELS[_rid], True, _txt)
                menu_canvas.blit(_lbl, (_sx + _sc_col_w // 2 - _lbl.get_width() // 2, _sy + _sc_cell_h // 2 - _lbl.get_height() // 2))
        _flash_msg = app_state.get("_games_menu_flash_msg")
        _flash_at = app_state.get("_games_menu_flash_at")
        if _flash_msg and _flash_at is not None and (pygame.time.get_ticks() - _flash_at) < 2000:
            lbl_flash = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True).render(_flash_msg, True, COLOR_MENU_FLASH_TEXT)
            menu_canvas.blit(lbl_flash, (cx + content_w // 2 - lbl_flash.get_width() // 2,
                                          content_y + content_h - 52 - lbl_flash.get_height() - 10))
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, _sc_sel == len(_sc_rows), f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "GAMES_SCANS_SUB_MENU", "games_scans_row": len(_sc_rows)})
        _cd = app_state.get("core_download_progress")
        if _cd:
            # WARNING: owner 2026-11-29: "add the roms load bar to use here for loading the cores"; it shows while each console with no core gets its first one, and the rest download in the background with no bar.
            _draw_scan_load_bar(menu_canvas, db, cx, content_y, content_w, content_h, "DOWNLOADING CORES.....", _cd[0] / float(max(1, _cd[1])))

    # ========================================================================
    # SECTION: Games tab: save slots
    # ========================================================================

    elif active_tab == "Games" and layer == "GAMES_SAVE_SLOTS":
        # WARNING: owner 2026-11-28: each game has GAME_SAVE_SLOTS saves in each profile; Save lists every slot with the empty or oldest one highlighted, Load lists the saved ones newest first; picking a slot that holds a save asks before writing over it.
        _ss_mode = app_state.get("games_slots_mode", "save")
        _ss_entries = list(app_state.get("games_slots_entries", []))
        _ss_sel = app_state.get("games_slots_row", 0)
        _ss_profile = app_state.get("games_profile_num", 1)
        lbl_hdr = _menu_title_surface(("SAVE GAME" if _ss_mode == "save" else "LOAD GAME") + " \u2014 PROFILE %d" % _ss_profile)
        _ss_title_y = content_y + MENU_TITLE_TOP_PX
        _blit_menu_title(menu_canvas, lbl_hdr, cx + content_w // 2 - lbl_hdr.get_width() // 2, _ss_title_y)
        _ss_game = str(app_state.get("games_slots_game", "") or "")
        _ss_top = _ss_title_y + lbl_hdr.get_height() + 10
        if _ss_game:
            _lbl_game = f_body.render(_ss_game, True, COLOR_MENU_SECTION_LABEL)
            if _lbl_game.get_width() > content_w - 40:
                _lbl_game = f_body.render(_ss_game[:60] + "...", True, COLOR_MENU_SECTION_LABEL)
            menu_canvas.blit(_lbl_game, (cx + content_w // 2 - _lbl_game.get_width() // 2, _ss_top))
            _ss_top += _lbl_game.get_height() + 6
        _ss_per_col = menu_nav.SAVE_SLOTS_PER_COLUMN
        _ss_cols = max(1, (len(_ss_entries) + _ss_per_col - 1) // _ss_per_col)
        _ss_cell_h = 44
        _ss_col_gap = 30
        _ss_col_w = (content_w - 70 - _ss_col_gap * (_ss_cols - 1)) // _ss_cols
        _ss_bottom = content_y + content_h - 90
        _ss_rows = min(_ss_per_col, len(_ss_entries))
        _ss_gap = max(8, (_ss_bottom - _ss_top - _ss_rows * _ss_cell_h) // (_ss_rows + 1)) if _ss_rows else 0
        for _i, (_slot, _when) in enumerate(_ss_entries):
            _col, _pos = divmod(_i, _ss_per_col)
            _rx = cx + 35 + _col * (_ss_col_w + _ss_col_gap)
            _ry = _ss_top + _ss_gap + _pos * (_ss_cell_h + _ss_gap)
            _focused = _ss_sel == _i
            menu_skin.rect(menu_canvas, COLOR_MENU_PLAYER_ROW, (_rx, _ry, _ss_col_w, _ss_cell_h), border_radius=5)
            mouse_target(menu_canvas, (_rx, _ry, _ss_col_w, _ss_cell_h), {"menu_layer": "GAMES_SAVE_SLOTS", "games_slots_row": _i})
            menu_skin.rect(menu_canvas, NEON_GREEN if _focused else COLOR_MENU_DISC_EDGE, (_rx, _ry, _ss_col_w, _ss_cell_h), 2, border_radius=5)
            _txt_col = NEON_GREEN if _focused else TEXT_WHITE
            _lbl_slot = f_ch_label.render("SLOT %d" % _slot, True, _txt_col)
            menu_canvas.blit(_lbl_slot, (_rx + 16, _ry + _ss_cell_h // 2 - _lbl_slot.get_height() // 2))
            _when_txt = time.strftime("%b %d  %I:%M %p", time.localtime(_when)).upper() if _when else "EMPTY"
            _lbl_when = f_ch_label.render(_when_txt, True, _txt_col if _when else COLOR_MENU_TEXT_GREYED)
            menu_canvas.blit(_lbl_when, (_rx + _ss_col_w - 16 - _lbl_when.get_width(), _ry + _ss_cell_h // 2 - _lbl_when.get_height() // 2))
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, _ss_sel == len(_ss_entries), f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "GAMES_SAVE_SLOTS", "games_slots_row": len(_ss_entries)})
        _ss_confirm = app_state.get("games_slots_confirm")
        if _ss_confirm is not None:
            _cw, _ch = 420, 150
            _cxp, _cyp = cx + content_w // 2 - _cw // 2, content_y + content_h // 2 - _ch // 2
            menu_skin.rect(menu_canvas, MIDNIGHT_NAVY, (_cxp, _cyp, _cw, _ch), border_radius=6)
            menu_skin.rect(menu_canvas, NEON_GREEN, (_cxp, _cyp, _cw, _ch), 2, border_radius=6)
            _lbl_q = f_ch_label.render("SAVE OVER SLOT %d?" % _ss_confirm, True, COLOR_ARCADE_GOLD)
            menu_canvas.blit(_lbl_q, (_cxp + _cw // 2 - _lbl_q.get_width() // 2, _cyp + 24))
            draw_popup_yes_no(menu_canvas, _cxp + _cw // 2, _cyp + 75, app_state.get("games_slots_confirm_sel", "No"), True, f_ch_btn, NEON_GREEN,
                              mouse_state=lambda _c: {"games_slots_confirm_sel": _c})
            _ss_hint = [("a", "d"), "CHOOSE", ("enter",), "CONFIRM", ("esc",), "BACK"]
        else:
            _ss_hint = [("w", "a", "s", "d"), "NAVIGATE", ("enter",), "SAVE" if _ss_mode == "save" else "LOAD", ("esc",), "BACK"]
        draw_key_hint_fitted(menu_canvas, _ss_hint, cx + content_w // 2, content_y + content_h - 72,
                             "Courier New", MENU_MIN_FONT_PX, COLOR_MENU_POPUP_HINT, content_w - 260)

    # ========================================================================
    # SECTION: Games tab: save profile
    # ========================================================================

    elif active_tab == "Games" and layer == "GAMES_SAVE_PROFILE":
        import os
        from game_deck import CONSOLE_LABELS, BORDER_CONSOLES_HOME, border_available_for_console

        console_key = app_state.get("games_selected_console", "DVD")
        profile_num = int(app_state.get("games_profile_num", 1))
        profile_row = int(app_state.get("games_profile_row", 0))
        is_border_console = border_available_for_console(console_key)

        right_specs = []
        if is_border_console:
            right_specs.append("tv_bezel")
        SAVE_ROW      = 1
        LOAD_ROW      = 2
        AUTO_SAVE_ROW = 3
        AUTO_LOAD_ROW = 4
        TV_BEZEL_ROW    = 5 + right_specs.index("tv_bezel") if "tv_bezel" in right_specs else None

        # WARNING: must mirror retro_tv_emulator.py's GAMES_SAVE_PROFILE input handling exactly.
        import sys as _sys
        _main = _sys.modules.get("__main__")
        _gd   = getattr(_main, "game_deck", None) if _main else None
        _console_bezel_style_n = 1
        if TV_BEZEL_ROW is not None and console_key in BORDER_CONSOLES_HOME and _gd is not None:
            _console_bezel_style_n = max(_gd.console_bezel_style_count(console_key), 2)
        show_bezel_style = TV_BEZEL_ROW is not None and console_key in BORDER_CONSOLES_HOME
        TV_BEZEL_STYLE_ROW = (5 + len(right_specs)) if show_bezel_style else None
        back_row      = 5 + len(right_specs) + (1 if show_bezel_style else 0)

        _outer_bezel_blocks = bool(console_key in BORDER_CONSOLES_HOME
                                   and db and db.config.get("fake_43_border_enabled", False))

        all_profiles_cfg = db.config.get("console_profiles", {}) if db else {}
        con_prof_cfg     = all_profiles_cfg.get(console_key, {})
        active_profile   = int(con_prof_cfg.get("active", 1))
        profiles_map     = con_prof_cfg.get("profiles", {})
        this_prof        = profiles_map.get(profile_num, profiles_map.get(str(profile_num), {}))
        is_active        = (active_profile == profile_num)
        auto_save_on     = bool(this_prof.get("auto_save", False))
        auto_load_on     = bool(this_prof.get("auto_load", False))
        border_on        = bool(this_prof.get("border_enabled", this_prof.get("gb_border", False)))
        try:
            border_style_val = int(this_prof.get("border_style", 1))
        except (TypeError, ValueError) as _swallowed_error:
            _log_swallowed("_build_settings_overlay_menu: border_style_val = int(this_prof.get('border_style', 1))", _swallowed_error)
            border_style_val = 1
        border_style_val = max(1, min(border_style_val, _console_bezel_style_n))

        f_ptitle = f_ch_label
        title_col = NEON_GREEN if is_active else TEXT_WHITE
        prefix_str = f"PROFILE {profile_num}"
        suffix_str = f"  —  {CONSOLE_LABELS.get(console_key, console_key)}"
        lbl_prefix = f_ptitle.render(prefix_str, True, title_col)
        lbl_suffix = f_ptitle.render(suffix_str, True, title_col)

        title_sq_size = 14
        title_gap     = 8
        if is_active:
            lbl_active_word = f_ptitle.render("ACTIVE", True, title_col)
            total_w = (lbl_prefix.get_width() + title_gap + title_sq_size + title_gap
                       + lbl_active_word.get_width() + lbl_suffix.get_width())
        else:
            total_w = lbl_prefix.get_width() + lbl_suffix.get_width()

        title_y = content_y + 14
        cur_x   = cx + content_w // 2 - total_w // 2
        menu_canvas.blit(lbl_prefix, (cur_x, title_y))
        cur_x += lbl_prefix.get_width()
        if is_active:
            cur_x += title_gap
            sq_y = title_y + lbl_prefix.get_height() // 2 - title_sq_size // 2
            menu_skin.rect(menu_canvas, COLOR_MENU_PLAYER_SQUARE, (cur_x, sq_y, title_sq_size, title_sq_size), border_radius=3)
            cur_x += title_sq_size + title_gap
            menu_canvas.blit(lbl_active_word, (cur_x, title_y))
            cur_x += lbl_active_word.get_width()
        menu_canvas.blit(lbl_suffix, (cur_x, title_y))

        cell_h2 = 48
        gap2    = 10

        col_gap  = 30
        left_x   = cx + 35
        col_w    = (content_w - 70 - col_gap) // 2
        right_x  = left_x + col_w + col_gap

        banner_w = content_w // 3
        banner_x = cx + content_w // 2 - banner_w // 2
        banner_h = cell_h2

        title_h   = lbl_prefix.get_height()
        grid_rows = 4
        grid_h    = grid_rows * cell_h2 + (grid_rows - 1) * gap2
        close_h   = 40
        top_margin    = 14
        bottom_margin = 12
        fixed_h = title_h + banner_h + grid_h + close_h
        equal_gap = max(10, (content_h - top_margin - bottom_margin - fixed_h) // 3)

        banner_y = title_y + title_h + equal_gap
        rows_top = banner_y + banner_h + equal_gap
        close_y  = rows_top + grid_h + equal_gap

        def _draw_prof_row(idx, label, x_pos, y_pos, width, toggle_val=None, greyed=False, value_text=None,
                            active_square=None, stepper_value=None, stepper_focused=False):
            is_foc = (profile_row == idx)
            mouse_target(menu_canvas, (x_pos, y_pos, width, cell_h2), {"menu_layer": "GAMES_SAVE_PROFILE", "games_profile_row": idx})
            bg   = COLOR_MENU_PROFILE_FOCUS if is_foc else COLOR_MENU_PROFILE
            bdr  = NEON_GREEN  if is_foc else COLOR_MENU_PROFILE_EDGE
            if greyed:
                bg  = COLOR_MENU_STEP_FOCUS if is_foc else COLOR_MENU_TOGGLE_GREYED
                bdr = COLOR_MENU_STEP_FOCUS_EDGE if is_foc else COLOR_MENU_EDGE_GREYED
            menu_skin.rect(menu_canvas, bg,  (x_pos, y_pos, width, cell_h2), border_radius=5)
            menu_skin.rect(menu_canvas, bdr, (x_pos, y_pos, width, cell_h2), 2, border_radius=5)
            txt_col = NEON_GREEN if is_foc and not greyed else (
                (COLOR_MENU_TEXT_GREYED_FOCUS if is_foc else COLOR_MENU_TEXT_GREYED_LILAC) if greyed else TEXT_WHITE)
            label_x = x_pos + 20
            if active_square is not None:
                sq_size = 14
                sq_y = y_pos + cell_h2 // 2 - sq_size // 2
                if active_square:
                    menu_skin.rect(menu_canvas, COLOR_MENU_PLAYER_SQUARE, (label_x, sq_y, sq_size, sq_size), border_radius=3)
                else:
                    menu_skin.rect(menu_canvas, COLOR_MENU_CARD_EDGE, (label_x, sq_y, sq_size, sq_size), 2, border_radius=3)
                label_x += sq_size + 10
            lbl_row = f_ch_label.render(label, True, txt_col)
            menu_canvas.blit(lbl_row, (label_x, y_pos + cell_h2 // 2 - lbl_row.get_height() // 2))
            if toggle_val is not None:
                _step_lbl = None
                _step_box_w = 0
                _step_reserve = 0
                if stepper_value is not None:
                    _step_lbl = f_ch_btn.render(str(stepper_value), True, TEXT_WHITE)
                    _step_box_w = max(32, _step_lbl.get_width() + 20)
                    _step_reserve = _step_box_w + 40

                sw_bg  = OFF_GREEN if toggle_val else COLOR_MENU_SWITCH_OFF
                if greyed:
                    sw_bg = COLOR_MENU_SWITCH_GREYED
                if stepper_value is not None:
                    sw_w, sw_h = 36, 20
                else:
                    sw_w, sw_h = 55, 24
                sw_x = x_pos + width - sw_w - 16 - _step_reserve
                sw_y = y_pos + cell_h2 // 2 - sw_h // 2
                menu_skin.rect(menu_canvas, sw_bg, (sw_x, sw_y, sw_w, sw_h), border_radius=12)
                hx = sw_x + sw_w - (sw_h // 2 + 2) if toggle_val else sw_x + (sw_h // 2 + 2)
                menu_skin.circle(menu_canvas, TEXT_WHITE if not greyed else COLOR_MENU_KNOB_GREYED,
                                   (hx, sw_y + sw_h // 2), sw_h // 2 - 3)
                on_lbl = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True).render(
                    "ON" if toggle_val else "OFF", True,
                    COLOR_MENU_VALUE_MINT if toggle_val and not greyed else COLOR_MENU_HINT_TEXT)
                menu_canvas.blit(on_lbl, (sw_x - on_lbl.get_width() - 8, sw_y + sw_h // 2 - on_lbl.get_height() // 2))

                if _step_lbl is not None:
                    _step_box_x = x_pos + width - _step_box_w - 16
                    _step_box_y = y_pos + cell_h2 // 2 - (sw_h // 2 + 2)
                    _step_box_h = sw_h + 4
                    _step_bg = COLOR_MENU_VALUE_BOX
                    menu_skin.rect(menu_canvas, _step_bg,
                                     (_step_box_x, _step_box_y, _step_box_w, _step_box_h), border_radius=5)
                    if stepper_focused and not greyed:
                        _draw_highlight_rect(menu_canvas, NEON_GREEN,
                                         (_step_box_x, _step_box_y, _step_box_w, _step_box_h), SELECTION_BORDER_WIDTH, border_radius=5)
                    menu_canvas.blit(_step_lbl,
                                     (_step_box_x + (_step_box_w - _step_lbl.get_width()) // 2,
                                      _step_box_y + (_step_box_h - _step_lbl.get_height()) // 2))
            elif value_text is not None:
                val_col = COLOR_MENU_VALUE_MINT if (is_foc and not greyed) else (COLOR_MENU_HINT_TEXT if greyed else TEXT_WHITE)
                val_str = f"<  {value_text}  >" if (is_foc and not greyed) else value_text
                lbl_val = f_ch_btn.render(val_str, True, val_col)
                menu_canvas.blit(lbl_val, (x_pos + width - lbl_val.get_width() - 16,
                                           y_pos + cell_h2 // 2 - lbl_val.get_height() // 2))

        act_label = "ACTIVE PROFILE" if is_active else "SET AS ACTIVE PROFILE"
        _draw_prof_row(0, act_label, banner_x, banner_y, banner_w, active_square=(True if is_active else None))

        # WARNING: owner 2026-12-03 ("i guess its bc i was not running a game. so just grey them out unit a game is running"): Save Now and Load Now are greyed until a game of this console runs.
        _no_game = _gd is None or not _gd.profile_actions_ready(console_key)
        _draw_prof_row(SAVE_ROW,      "SAVE NOW",  left_x, rows_top + 0 * (cell_h2 + gap2), col_w,
                       greyed=(not is_active) or _no_game)
        _draw_prof_row(LOAD_ROW,      "LOAD NOW",  left_x, rows_top + 1 * (cell_h2 + gap2), col_w,
                       greyed=(not is_active) or _no_game)
        _draw_prof_row(AUTO_SAVE_ROW, "AUTO-SAVE", left_x, rows_top + 2 * (cell_h2 + gap2), col_w,
                       toggle_val=auto_save_on, greyed=not is_active)
        _draw_prof_row(AUTO_LOAD_ROW, "AUTO-LOAD", left_x, rows_top + 3 * (cell_h2 + gap2), col_w,
                       toggle_val=auto_load_on, greyed=not is_active)

        for i, key in enumerate(right_specs):
            idx = 5 + i
            y   = rows_top + i * (cell_h2 + gap2)
            if key == "tv_bezel":
                _draw_prof_row(idx, "TV BEZEL", right_x, y, col_w,
                               toggle_val=border_on, greyed=(not is_active) or _outer_bezel_blocks)

        if show_bezel_style:
            _style_y = rows_top + len(right_specs) * (cell_h2 + gap2)
            _draw_prof_row(TV_BEZEL_STYLE_ROW, "BEZEL STYLE", right_x, _style_y, col_w,
                           value_text=str(border_style_val),
                           greyed=(not is_active) or _outer_bezel_blocks)

        is_back_foc = (profile_row == back_row)
        _draw_menu_close(menu_canvas, cx, content_w, content_y, content_h, is_back_foc, f_ch_btn, NEON_GREEN,
                         mouse_state={"menu_layer": "GAMES_SAVE_PROFILE", "games_profile_row": back_row})

        if not is_active:
            note = _get_font("Courier New", MENU_MIN_FONT_PX).render(
                "Set as active profile to enable auto-save / auto-load", True, COLOR_MENU_CARD_EDGE)
            menu_canvas.blit(note, (cx + content_w // 2 - note.get_width() // 2,
                                    close_y - note.get_height() - 8))
        elif _outer_bezel_blocks:
            note = _get_font("Courier New", MENU_MIN_FONT_PX).render(
                "Turn off the System Bezel (Channels tab) to use this console's own TV Bezel",
                True, COLOR_MENU_CARD_EDGE)
            menu_canvas.blit(note, (cx + content_w // 2 - note.get_width() // 2,
                                    close_y - note.get_height() - 8))

    # ========================================================================
    # SECTION: Fit to envelope & return placement
    # ========================================================================

    final_x, final_y, fit_w, fit_h = menu_panel_rect(real_w, real_h, db)

    if fit_w == w and fit_h == h:
        stamp = menu_canvas
    else:
        if menu_opacity >= 255:
            # WARNING: owner 2026-12-20 ("i can still see through the menu at full opacity. thats fully solid"): at 100% the whole Main Menu is solid, so it is shrunk as a solid picture and nothing behind it can show.
            _solid = pygame.Surface((w, h))
            _solid.blit(menu_canvas, (0, 0))
            stamp = pygame.transform.smoothscale(_solid, (fit_w, fit_h))
        else:
            stamp = smoothscale_keep_solid(menu_canvas, (fit_w, fit_h))

    return stamp, (final_x, final_y)


# ============================================================================
# SECTION: Popups: quit, pick layout, controller wait, clear confirm
# ============================================================================


def render_quit_prompt(surface, theme, db=None):
    """Render quit prompt, its buttons and switches drawn from the menu pictures (menu_skin)."""
    with menu_skin.building():
        return draw_at_menu_scale(surface, db, lambda design: _render_quit_prompt_unskinned(design, theme, db))


def _render_quit_prompt_unskinned(surface, theme, db=None):
    import colorsys

    CANVAS_W, CANVAS_H = 650, 220
    real_w, real_h = surface.get_size()
    canvas = pygame.Surface((CANVAS_W, CANVAS_H), pygame.SRCALPHA)

    bg_hue = db.config.get("theme_bg_hue", 220) / 360.0 if db is not None else 220/360.0
    ui_hue = db.config.get("theme_ui_hue", 140) / 360.0 if db is not None else 140/360.0
    r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.9, 1.0)
    NEON_GREEN    = (int(r*255), int(g*255), int(b*255))
    r, g, b = colorsys.hsv_to_rgb(bg_hue, 0.6, 0.15)
    MIDNIGHT_NAVY = (int(r*255), int(g*255), int(b*255))
    ARCADE_GOLD   = COLOR_ARCADE_GOLD
    TEXT_WHITE    = COLOR_TEXT_WHITE
    ACTION_RED    = COLOR_ACTION_RED

    slider_val   = db.config.get("menu_opacity", 50) if db is not None else 50
    menu_opacity = int((slider_val / 100.0) * 255)

    bg_surf = pygame.Surface((CANVAS_W, CANVAS_H), pygame.SRCALPHA)
    bg_surf.fill(MIDNIGHT_NAVY + (menu_opacity,))
    canvas.blit(bg_surf, (0, 0))
    menu_skin.rect(canvas, NEON_GREEN, (0, 0, CANVAS_W, CANVAS_H), 2)

    f_title = _get_font("Courier New", 22, bold=True)
    f_body  = _get_font("Courier New", 19, bold=True)

    lbl1 = f_title.render("MINIMIZE PROGRAM?", True, ARCADE_GOLD)
    canvas.blit(lbl1, (CANVAS_W//2 - lbl1.get_width()//2, 30))
    draw_key_hint(canvas, ["PRESS", ("esc",), "TO RESUME"], CANVAS_W // 2, 100 + f_body.get_height() // 2,
                  f_body, TEXT_WHITE, center=True)
    draw_key_hint(canvas, ["PRESS", ("enter",), "TO TOGGLE WINDOW"], CANVAS_W // 2, 144 + f_body.get_height() // 2,
                  f_body, ACTION_RED, center=True)

    dest_w, dest_h, dest_x, dest_y = fit_design_canvas(CANVAS_W, CANVAS_H, real_w, real_h)
    if dest_w == CANVAS_W and dest_h == CANVAS_H:
        surface.blit(canvas, (dest_x, dest_y))
    else:
        scaled = smoothscale_keep_solid(canvas, (dest_w, dest_h))
        surface.blit(scaled, (dest_x, dest_y))


def render_pick_layout_popup(surface, theme, db, game_deck, player_num):
    """Render pick layout popup, its buttons and switches drawn from the menu pictures (menu_skin)."""
    with menu_skin.building():
        return draw_at_menu_scale(surface, db, lambda design: _render_pick_layout_popup_unskinned(design, theme, db, game_deck, player_num))


def _render_pick_layout_popup_unskinned(surface, theme, db, game_deck, player_num):
    import colorsys

    real_w, real_h = surface.get_size()
    # WARNING: owner 2026-12-25 (the minimum text size): the box is as wide as its widest line at MENU_MIN_FONT_PX plus its margins, never under 500, so no line is drawn smaller to fit.
    _lines = [f"PLAYER {player_num}'S CONTROLLER NEEDS TO BE MAPPED MANUALLY"]
    box_w, box_h = max(500, max(_get_font("Courier New", MENU_MIN_FONT_PX, bold=True).size(t)[0] for t in _lines) + 2 * POPUP_TEXT_MARGIN_PX), 200
    box_x = (real_w - box_w) // 2
    box_y = (real_h - box_h) // 2

    ui_color = _DEFAULT_THEME["ui"]
    bg_color = _DEFAULT_THEME["bg"]
    if isinstance(theme, dict):
        ui_color = tuple(theme.get("ui", ui_color))
        bg_color = tuple(theme.get("bg", bg_color))
    elif db is not None:
        try:
            bg_hue = db.config.get("theme_bg_hue", 220) / 360.0
            ui_hue = db.config.get("theme_ui_hue", 140) / 360.0
            r, g, b = colorsys.hsv_to_rgb(bg_hue, 0.85, 0.18)
            bg_color = (int(r * 255), int(g * 255), int(b * 255))
            r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.90, 1.00)
            ui_color = (int(r * 255), int(g * 255), int(b * 255))
        except (AttributeError, TypeError, ValueError) as _swallowed_error:
            _log_swallowed("render_pick_layout_popup: bg_hue = db.config.get('theme_bg_hue', 220) / 360.0", _swallowed_error)
            pass

    menu_opacity = db.config.get("menu_opacity", 50) if db is not None else 50
    try:
        menu_opacity = max(0, min(100, int(menu_opacity)))
    except (TypeError, ValueError) as _swallowed_error:
        _log_swallowed("render_pick_layout_popup: menu_opacity = max(0, min(100, int(menu_opacity)))", _swallowed_error)
        menu_opacity = 50
    alpha_val = int((menu_opacity / 100.0) * 255)

    overlay = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
    overlay.fill((int(bg_color[0]), int(bg_color[1]), int(bg_color[2]), alpha_val))
    surface.blit(overlay, (box_x, box_y))
    menu_skin.rect(surface, ui_color, (box_x, box_y, box_w, box_h), 2, border_radius=4)

    f_title = _get_font("Courier New", 20, bold=True)
    f_sub   = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True)
    f_btn   = _get_font("Courier New", 17, bold=True)
    f_hint  = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True)

    title = f_title.render("DIDN'T REGISTER BUTTON LAYOUT", True, COLOR_ARCADE_GOLD)
    surface.blit(title, (real_w // 2 - title.get_width() // 2, box_y + 24))

    sub = f_sub.render(f"PLAYER {player_num}'S CONTROLLER NEEDS TO BE MAPPED MANUALLY", True, COLOR_MENU_POPUP_SUBTEXT)
    surface.blit(sub, (real_w // 2 - sub.get_width() // 2, box_y + 56))

    btn_w, btn_h = 220, 40
    btn_x = real_w // 2 - btn_w // 2
    btn_y = box_y + 100
    remap_rect = pygame.Rect(btn_x, btn_y, btn_w, btn_h)
    menu_skin.rect(surface, COLOR_MENU_BUTTON_BLUE, remap_rect, border_radius=4)
    menu_skin.rect(surface, ui_color, remap_rect, 2, border_radius=4)
    remap_lbl = f_btn.render("REMAP CONTROLLER", True, COLOR_TEXT_WHITE)
    surface.blit(remap_lbl, (remap_rect.centerx - remap_lbl.get_width() // 2,
                              remap_rect.centery - remap_lbl.get_height() // 2))

    draw_key_hint(surface, [("enter",), "REMAP NOW", ("esc",), "DO IT LATER"], real_w // 2,
                  box_y + box_h - 32 + f_hint.get_height() // 2, f_hint, COLOR_MENU_POPUP_HINT, center=True)


def render_controller_pick_wait_popup(surface, theme, db, game_deck, player_num):
    """Render controller pick wait popup, its buttons and switches drawn from the menu pictures (menu_skin)."""
    with menu_skin.building():
        return draw_at_menu_scale(surface, db, lambda design: _render_controller_pick_wait_popup_unskinned(design, theme, db, game_deck, player_num))


def _render_controller_pick_wait_popup_unskinned(surface, theme, db, game_deck, player_num):
    import colorsys

    real_w, real_h = surface.get_size()
    # WARNING: owner 2026-12-25 (the minimum text size): the box is as wide as its widest line at MENU_MIN_FONT_PX plus its margins, never under 500, so no line is drawn smaller to fit.
    _lines = ["PRESS ANY BUTTON ON THE CONTROLLER TO USE",
              "IT WILL CONTROL MENU / LIST NAVIGATION" if player_num is None else f"IT WILL BECOME PLAYER {player_num}'S CONTROLLER"]
    box_w, box_h = max(500, max(_get_font("Courier New", MENU_MIN_FONT_PX, bold=True).size(t)[0] for t in _lines) + 2 * POPUP_TEXT_MARGIN_PX), 200
    box_x = (real_w - box_w) // 2
    box_y = (real_h - box_h) // 2

    ui_color = _DEFAULT_THEME["ui"]
    bg_color = _DEFAULT_THEME["bg"]
    if isinstance(theme, dict):
        ui_color = tuple(theme.get("ui", ui_color))
        bg_color = tuple(theme.get("bg", bg_color))
    elif db is not None:
        try:
            bg_hue = db.config.get("theme_bg_hue", 220) / 360.0
            ui_hue = db.config.get("theme_ui_hue", 140) / 360.0
            r, g, b = colorsys.hsv_to_rgb(bg_hue, 0.85, 0.18)
            bg_color = (int(r * 255), int(g * 255), int(b * 255))
            r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.90, 1.00)
            ui_color = (int(r * 255), int(g * 255), int(b * 255))
        except (AttributeError, TypeError, ValueError) as _swallowed_error:
            _log_swallowed("render_controller_pick_wait_popup: bg_hue = db.config.get('theme_bg_hue', 220) / 360.0", _swallowed_error)
            pass

    menu_opacity = db.config.get("menu_opacity", 50) if db is not None else 50
    try:
        menu_opacity = max(0, min(100, int(menu_opacity)))
    except (TypeError, ValueError) as _swallowed_error:
        _log_swallowed("render_controller_pick_wait_popup: menu_opacity = max(0, min(100, int(menu_opacity)))", _swallowed_error)
        menu_opacity = 50
    alpha_val = int((menu_opacity / 100.0) * 255)

    overlay = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
    overlay.fill((int(bg_color[0]), int(bg_color[1]), int(bg_color[2]), alpha_val))
    surface.blit(overlay, (box_x, box_y))
    menu_skin.rect(surface, ui_color, (box_x, box_y, box_w, box_h), 2, border_radius=4)

    f_title = _get_font("Courier New", 20, bold=True)
    f_sub   = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True)
    f_hint  = _get_font("Courier New", MENU_MIN_FONT_PX, bold=True)

    is_menu_pick = player_num is None
    title_txt = "PICK CONTROLLER \u2014 MENU NAVIGATION" if is_menu_pick else f"PICK CONTROLLER \u2014 PLAYER {player_num}"
    title = f_title.render(title_txt, True, COLOR_ARCADE_GOLD)
    surface.blit(title, (real_w // 2 - title.get_width() // 2, box_y + 30))

    sub = f_sub.render("PRESS ANY BUTTON ON THE CONTROLLER TO USE", True, COLOR_MENU_POPUP_SUBTEXT)
    surface.blit(sub, (real_w // 2 - sub.get_width() // 2, box_y + 66))

    sub2_txt = "IT WILL CONTROL MENU / LIST NAVIGATION" if is_menu_pick else f"IT WILL BECOME PLAYER {player_num}'S CONTROLLER"
    sub2 = f_sub.render(sub2_txt, True, COLOR_MENU_POPUP_SUBTEXT_DIM)
    surface.blit(sub2, (real_w // 2 - sub2.get_width() // 2, box_y + 92))

    draw_key_hint(surface, [("esc",), "CANCEL"], real_w // 2,
                  box_y + box_h - 32 + f_hint.get_height() // 2, f_hint, COLOR_MENU_POPUP_HINT, center=True)


# WARNING: the fallback numbers below must match GAIN_CHANGE_BLINK_MS and GAIN_BLINK_HALF_PERIOD_MS in assets/performance_governor.py.
GAIN_CHANGE_BLINK_MS = performance_governor.GAIN_CHANGE_BLINK_MS if performance_governor is not None else 3000
GAIN_BLINK_HALF_PERIOD_MS = performance_governor.GAIN_BLINK_HALF_PERIOD_MS if performance_governor is not None else 250


# WARNING: the fallback numbers below must match MENU_ARROW_BUTTON_GAP_PX, MENU_ARROW_PICTURE_SHARE and GAME_NAV_ARROW_DISABLED_ALPHA in performance_governor.py; they are used only when that module fails to import.
MENU_ARROW_BUTTON_GAP_PX = performance_governor.MENU_ARROW_BUTTON_GAP_PX if performance_governor is not None else 8
MENU_ARROW_PICTURE_SHARE = performance_governor.MENU_ARROW_PICTURE_SHARE if performance_governor is not None else 0.6
MENU_ARROW_OFF_ALPHA = performance_governor.GAME_NAV_ARROW_DISABLED_ALPHA if performance_governor is not None else 90
# WARNING: the fallback number below must match MENU_PAGE_ARROW_SHARE in performance_governor.py; it is used only when that module fails to import.
MENU_PAGE_ARROW_SHARE = performance_governor.MENU_PAGE_ARROW_SHARE if performance_governor is not None else 0.6
_menu_arrow_raw = []
_menu_arrow_scaled = cache_manager.small_memo("scaled menu arrows", 16)


def gain_arrow_side(state):
    """Which arrow button of a Loudness Gain row the highlight is on: "left" (lower) or "right" (higher)."""
    return "right" if state.get("gain_arrow_side") == "right" else "left"


def _menu_arrow_picture(direction, height, off):
    """The chrome arrow of Channel 03 (assets/images/controls/console_arrow.png) turned to `direction` ("left" or "right"), `height` pixels tall, see-through when `off`; None when the picture is missing (a plain triangle is drawn instead)."""
    if not _menu_arrow_raw:
        _pic = None
        try:
            _path = os.path.join(media.resolve_main_dir(), "images", "controls", "console_arrow.png")
            _pic = pygame.image.load(_path).convert_alpha() if os.path.isfile(_path) else None
        except Exception as _load_error:
            _log_swallowed("_menu_arrow_picture: loading console_arrow.png", _load_error)
        _menu_arrow_raw.append(_pic)
    raw = _menu_arrow_raw[0]
    if raw is None or height <= 0:
        return None
    key = (direction, int(height), bool(off))
    pic = _menu_arrow_scaled.get(key)
    if pic is None:
        turned = pygame.transform.rotate(raw, 90 if direction == "left" else -90)
        width = max(1, round(turned.get_width() * height / max(1, turned.get_height())))
        pic = pygame.transform.smoothscale(turned, (width, int(height)))
        if off:
            pic = pic.copy()
            pic.fill((255, 255, 255, MENU_ARROW_OFF_ALPHA), special_flags=pygame.BLEND_RGBA_MULT)
        _menu_arrow_scaled[key] = pic
    return pic


def draw_page_arrow(canvas, rect, direction, fallback_fill, fallback_char, font, text_color, button_color=None):
    """Draws the button that shows the next or the last page of channels or games: the glowing blue button (menu_skin) in button_color with the chrome arrow picture turned to `direction` centred inside it; fallback_fill draws the button when the picture is missing, and the arrow character stands in for a missing arrow picture."""
    # WARNING: owner 2026-12-09: "that arrow to reveal more games and channels should be inside one of the blue buttons ui we are adding in"
    bx, by, bw, bh = rect
    if button_color is None or not menu_skin.draw_button(canvas, button_color, rect):
        fallback_fill()
    pic = _menu_arrow_picture(direction, int(bh * MENU_PAGE_ARROW_SHARE), False)
    if pic is not None:
        canvas.blit(pic, (bx + bw // 2 - pic.get_width() // 2, by + bh // 2 - pic.get_height() // 2))
        return
    lbl = font.render(fallback_char, True, text_color)
    canvas.blit(lbl, (bx + (bw - lbl.get_width()) // 2, by + (bh - lbl.get_height()) // 2))


def gain_arrow_rects(rect):
    """(left arrow button, the button between, right arrow button) for a row drawn in `rect` (x, y, w, h): each arrow button is a square of the row's height at its own end."""
    x, y, w, h = rect
    gap = MENU_ARROW_BUTTON_GAP_PX
    return (x, y, h, h), (x + h + gap, y, max(1, w - 2 * (h + gap)), h), (x + w - h, y, h, h)


def draw_gain_arrow_buttons(canvas, rect, live, focused, side, fill, button_color, off_color, highlight_color):
    """Draws the two arrow buttons of a Loudness Gain row (F11) at its ends and returns the rect of the button between; the highlight sits on the arrow `side` while the row is focused. `fill` draws a filled button (pygame.draw.rect or _lock_rect)."""
    left, middle, right = gain_arrow_rects(rect)
    for direction, box in (("left", left), ("right", right)):
        fill(canvas, button_color if live else off_color, box, border_radius=6)
        pic = _menu_arrow_picture(direction, int(box[3] * MENU_ARROW_PICTURE_SHARE), not live)
        bx, by, bw, bh = box
        if pic is not None:
            canvas.blit(pic, (bx + bw // 2 - pic.get_width() // 2, by + bh // 2 - pic.get_height() // 2))
        else:
            s_px = max(3, int(bh * MENU_ARROW_PICTURE_SHARE) // 2)
            cx_, cy_ = bx + bw // 2, by + bh // 2
            pts = ([(cx_ + s_px // 2, cy_ - s_px), (cx_ + s_px // 2, cy_ + s_px), (cx_ - s_px, cy_)] if direction == "left"
                   else [(cx_ - s_px // 2, cy_ - s_px), (cx_ - s_px // 2, cy_ + s_px), (cx_ + s_px, cy_)])
            pygame.draw.polygon(canvas, COLOR_TEXT_WHITE if live else COLOR_MENU_TEXT_GREYED, pts)
        if focused and direction == side:
            _aa_rounded_rect(canvas, highlight_color, box, SELECTION_BORDER_WIDTH, border_radius=6)
    fill(canvas, button_color if live else off_color, middle, border_radius=6)
    return middle


def gain_blink_phase(state):
    """None when no Loudness Gain blink is running, else 1 (number shown) or 0 (number hidden); the blink runs until app_state["gain_blink_until"] (pygame ticks)."""
    _left = int(state.get("gain_blink_until", 0) or 0) - pygame.time.get_ticks()
    if _left <= 0:
        return None
    return 1 if (_left // GAIN_BLINK_HALF_PERIOD_MS) % 2 == 0 else 0


# WARNING: the fallback number below must match KIOSK_PIN_LENGTH in assets/performance_governor.py.
KIOSK_PIN_LENGTH = performance_governor.KIOSK_PIN_LENGTH if performance_governor is not None else 4
KIOSK_PIN_TARGETS = ("kiosk_pin_new", "kiosk_pin_confirm", "kiosk_pin_off", "channel_lock_tune", "channel_lock_off")


def _render_kiosk_pin_popup(surface, theme, db, state):
    """The PIN popup of Kiosk mode: four boxes for the digits typed so far, a title that says what the PIN is for and one line of message."""
    import colorsys
    real_w, real_h = surface.get_size()
    target = state.get("clear_confirm_target")
    box_w, box_h = 500, 280
    box_x, box_y = (real_w - box_w) // 2, (real_h - box_h) // 2
    ui_color = _DEFAULT_THEME["ui"]
    bg_color = _DEFAULT_THEME["bg"]
    if isinstance(theme, dict):
        ui_color = tuple(theme.get("ui", ui_color))
        bg_color = tuple(theme.get("bg", bg_color))
    elif theme is None and db is not None:
        try:
            r, g, b = colorsys.hsv_to_rgb(db.config.get("theme_bg_hue", 220) / 360.0, 0.85, 0.18)
            bg_color = (int(r * 255), int(g * 255), int(b * 255))
            r, g, b = colorsys.hsv_to_rgb(db.config.get("theme_ui_hue", 140) / 360.0, 0.90, 1.00)
            ui_color = (int(r * 255), int(g * 255), int(b * 255))
        except (AttributeError, TypeError, ValueError) as _swallowed_error:
            _log_swallowed("_render_kiosk_pin_popup: theme hues", _swallowed_error)
    overlay = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
    overlay.fill((int(bg_color[0]), int(bg_color[1]), int(bg_color[2]), 255))
    surface.blit(overlay, (box_x, box_y))
    menu_skin.rect(surface, ui_color, (box_x, box_y, box_w, box_h), 2, border_radius=4)

    titles = {"kiosk_pin_new": "CHOOSE A KIOSK PIN",
              "kiosk_pin_confirm": "TYPE THE PIN AGAIN",
              "kiosk_pin_off": "ENTER PIN TO TURN KIOSK OFF",
              "channel_lock_tune": "CHANNEL %s IS LOCKED" % str(state.get("clear_confirm_channel", "")).zfill(2),
              "channel_lock_off": "ENTER PIN TO UNLOCK CHANNEL"}
    bodies = {"kiosk_pin_new": "Type 4 numbers. You need them to turn Kiosk off.",
              "kiosk_pin_confirm": "Type the same 4 numbers once more.",
              "kiosk_pin_off": "Type the 4 number PIN you chose.",
              "channel_lock_tune": "Type the Kiosk PIN to watch.",
              "channel_lock_off": "Type the Kiosk PIN to turn the lock off."}
    f_title = _get_font("Courier New", 22, bold=True)
    f_body = _get_font("Courier New", POPUP_BODY_FONT_MIN, bold=False)
    f_digit = _get_font("Courier New", 34, bold=True)
    title = f_title.render(titles.get(target, "KIOSK PIN"), True, COLOR_ARCADE_GOLD)
    surface.blit(title, (real_w // 2 - title.get_width() // 2, box_y + 25))
    body = f_body.render(bodies.get(target, ""), True, COLOR_TEXT_WHITE)
    surface.blit(body, (real_w // 2 - body.get_width() // 2, box_y + 66))

    typed = str(state.get("kiosk_pin_buffer", "") or "")
    cell_w = 52
    cell_h = 62
    gap = 14
    row_w = KIOSK_PIN_LENGTH * cell_w + (KIOSK_PIN_LENGTH - 1) * gap
    cell_x0 = real_w // 2 - row_w // 2
    cell_y = box_y + 108
    for i in range(KIOSK_PIN_LENGTH):
        rect = pygame.Rect(cell_x0 + i * (cell_w + gap), cell_y, cell_w, cell_h)
        menu_skin.rect(surface, COLOR_MENU_BUTTON_GREYED, rect, border_radius=6)
        if i == len(typed) and len(typed) < KIOSK_PIN_LENGTH:
            menu_skin.rect(surface, ui_color, rect, SELECTION_BORDER_WIDTH, border_radius=6)
        if i < len(typed):
            dot = f_digit.render("*", True, COLOR_TEXT_WHITE)
            surface.blit(dot, (rect.centerx - dot.get_width() // 2, rect.centery - dot.get_height() // 2 + 8))

    message = str(state.get("kiosk_pin_message", "") or "")
    if message:
        msg = f_body.render(message, True, COLOR_TEXT_WHITE)
        surface.blit(msg, (real_w // 2 - msg.get_width() // 2, cell_y + cell_h + 18))
    _hint_font = _get_font("Courier New", 17, bold=True)
    _hints = ([("backspace",), "DELETE", ("enter",), "OK", ("up", "down"), "CHANGE CHANNEL"]
              if target == "channel_lock_tune" else [("backspace",), "DELETE", ("enter",), "OK", ("esc",), "CANCEL"])
    draw_key_hint_fitted(surface, _hints,
                         real_w // 2, box_y + box_h - 35 + _hint_font.get_height() // 2,
                         "Courier New", 17, COLOR_MENU_POPUP_HINT, box_w - 20)


# WARNING: owner 2026-11-28: the words are the owner's own; shown once a server profile is opened with Manage Server, until "Don't show this message again" is ticked.
SERVER_EDIT_HELP_TEXT = ("To edit your new server profile, leave this menu and go to the Channels Tab to add channels. "
                         "You can edit or watch as long as you want but when done, come back to this menu, and click on the User button. "
                         "This will close out the edit. If you wanna keep watching your profile, pick a server profile in the User options. "
                         "If you shut down the program while in editing mode, you will restart in your regular profile. "
                         "Select a server profile in User options to restart using your created server profile.")


def _wrap_words(font, text, max_w):
    """The lines `text` breaks into so none is wider than max_w with `font`."""
    lines, line = [], ""
    for word in text.split():
        trial = (line + " " + word).strip()
        if line and font.size(trial)[0] > max_w:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    return lines


def _draw_server_edit_help_popup(surface, state, ui_color, bg_color):
    """The server profile help popup: the owner's words, one Close button, the Don't show this message again box and the control hints."""
    real_w, real_h = surface.get_size()
    box_w = min(640, real_w - 20)
    f_title = _get_font("Courier New", 22, bold=True)
    f_body = _get_font("Courier New", max(POPUP_BODY_FONT_MIN, 16), bold=False)
    f_btn = _get_font("Courier New", 17, bold=True)
    lines = _wrap_words(f_body, SERVER_EDIT_HELP_TEXT, box_w - 40)
    line_h = f_body.get_height() + 3
    btn_w, btn_h = 140, POPUP_YES_NO_SIZE[1]
    box_h = 25 + f_title.get_height() + 16 + len(lines) * line_h + 18 + btn_h + 16 + 16 + 20 + 35
    box_x, box_y = (real_w - box_w) // 2, (real_h - box_h) // 2
    overlay = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
    overlay.fill((int(bg_color[0]), int(bg_color[1]), int(bg_color[2]), 255))
    surface.blit(overlay, (box_x, box_y))
    menu_skin.rect(surface, ui_color, (box_x, box_y, box_w, box_h), 2, border_radius=4)
    title = f_title.render("YOUR SERVER PROFILE", True, COLOR_ARCADE_GOLD)
    surface.blit(title, (real_w // 2 - title.get_width() // 2, box_y + 25))
    y = box_y + 25 + title.get_height() + 16
    for line in lines:
        img = f_body.render(line, True, COLOR_TEXT_WHITE)
        surface.blit(img, (real_w // 2 - img.get_width() // 2, y))
        y += line_h
    focus = state.get("clear_confirm_focus", "buttons")
    btn = pygame.Rect(real_w // 2 - btn_w // 2, y + 18, btn_w, btn_h)
    menu_skin.rect(surface, COLOR_MENU_BUTTON_BLUE, btn, border_radius=5)
    if focus == "buttons":
        _aa_rounded_rect(surface, ui_color, btn, SELECTION_BORDER_WIDTH, border_radius=5)
    lbl = f_btn.render("CLOSE", True, COLOR_TEXT_WHITE)
    surface.blit(lbl, (btn.centerx - lbl.get_width() // 2, btn.centery - lbl.get_height() // 2))
    cb_size = 16
    cb_label = f_btn.render("DON'T SHOW THIS MESSAGE AGAIN", True, COLOR_MENU_CHECKBOX)
    row_w = cb_size + 8 + cb_label.get_width()
    cb_x, cb_y = real_w // 2 - row_w // 2, btn.bottom + 16
    menu_skin.rect(surface, COLOR_MENU_CHECKBOX, (cb_x, cb_y, cb_size, cb_size), 2, border_radius=2)
    if state.get("clear_confirm_dont_show_again", False):
        menu_skin.rect(surface, ui_color, (cb_x + 3, cb_y + 3, cb_size - 6, cb_size - 6), border_radius=1)
    if focus == "checkbox":
        menu_skin.rect(surface, ui_color, (cb_x - 6, cb_y - 5, row_w + 12, cb_size + 10), SELECTION_BORDER_WIDTH, border_radius=4)
    surface.blit(cb_label, (cb_x + cb_size + 8, cb_y + cb_size // 2 - cb_label.get_height() // 2))
    hint_font = _get_font("Courier New", 17, bold=True)
    draw_key_hint_fitted(surface, [("w", "s"), "NAVIGATE", ("enter",), "SELECT", ("esc",), "CLOSE"], real_w // 2,
                         box_y + box_h - 35 + hint_font.get_height() // 2, "Courier New", 17, COLOR_MENU_POPUP_HINT, box_w - 20)


def render_clear_confirm_popup(surface, theme, db=None, app_state=None):
    """Render clear confirm popup, its buttons and switches drawn from the menu pictures (menu_skin)."""
    with menu_skin.building():
        return draw_at_menu_scale(surface, db, lambda design: _render_clear_confirm_popup_unskinned(design, theme, db, app_state))


def _render_clear_confirm_popup_unskinned(surface, theme, db=None, app_state=None):
    import colorsys
    if (app_state or {}).get("clear_confirm_target") in KIOSK_PIN_TARGETS:
        return _render_kiosk_pin_popup(surface, theme, db, app_state)

    real_w, real_h = surface.get_size()
    box_w, box_h = 500, 200

    state = app_state or {}
    target = state.get("clear_confirm_target")

    if target == "visualizer_style_change":
        _burnin_turning_on = True
    else:
        _burnin_turning_on = state.get("clear_confirm_burnin_new_value", True)
    _BURNIN_TITLES = {
        ("visualizer_style_change", True):    "SWITCH OFF RANDOM STYLE?",
        ("console_bezel_toggle", True):       "TURN ON BEZEL?",
        ("program_bezel_toggle", True):       "TURN ON BEZEL?",
        ("pixel_orbiter_toggle", False):      "TURN OFF PIXEL ORBITER?",
        ("ch03_screensaver_toggle", False):   "TURN OFF SCREEN SAVER?",
    }
    _BURNIN_WARNING_LINES_ON = [
        "Turning this on puts you at risk for burn in.",
        "Beware of burn in on older TVs.",
    ]
    _BURNIN_WARNING_LINES_OFF = [
        "Turning this off puts you at risk for burn in.",
        "Beware of burn in on older TVs.",
    ]
    _BURNIN_BODY = {
        ("visualizer_style_change", True): _BURNIN_WARNING_LINES_ON,
        ("console_bezel_toggle", True):    _BURNIN_WARNING_LINES_ON,
        ("program_bezel_toggle", True):    _BURNIN_WARNING_LINES_ON,
        ("pixel_orbiter_toggle", False):   _BURNIN_WARNING_LINES_OFF,
        ("ch03_screensaver_toggle", False): _BURNIN_WARNING_LINES_OFF,
    }
    _burnin_key = (target, _burnin_turning_on)
    _is_burnin_family = _burnin_key in _BURNIN_TITLES
    _has_checkbox = _is_burnin_family or target == "app_update"
    _update_version = str(state.get("update_prompt_version", "") or "").strip()
    _update_body = [
        f"Version {_update_version} is available." if _update_version else "A new version is available.",
        "The app restarts when it finishes.",
    ]
    _reset_body = [
        "Every setting and everything saved is forgotten.",
        "Your own files stay. The app restarts.",
    ]
    _server_bodies = {
        "server_reset": ["This server is removed: its name, channels", "and files. Manage Server makes it again."],
        "user_choice_clear": ["You leave the server you picked.", "Your own channels come back."],
        "caption_max_download": ["Max needs its captions model (about 1.6 GB).", "It downloads in the background, and Max", "turns on when it is done."],
        "send_logs": ["Every log is zipped and sent to the developer.", "Your Windows user name, computer names and IP addresses are taken out first.", "What went wrong? Which channel? (optional)"],
        # WARNING: owner 2026-11-30: the one-time permission before Manage Server ("you click yes you go into the sub menu, if you click no it closes the pop up. pop up dont show up again if you click yes, it shows up each time if your clicking no. must click yes to proceed").
        "server_share_permission": ["This computer will become a Retro TV server.",
                                    "Other Retro TV computers on your home network",
                                    "will be able to play the videos, music and caption",
                                    "files in the folders you add, now and later.",
                                    "Nothing outside your home network can reach them.",
                                    "You can stop this at any time with Close Tray,",
                                    "found in the Taskbar Tray."],
    }
    _is_send_logs = target == "send_logs"
    _has_body = _is_burnin_family or target in ("app_update", "reset_settings") or target in _server_bodies

    # WARNING: the body text never goes below the smallest menu text (POPUP_BODY_FONT_MIN) so a CRT can read it; a line that is too long for the box makes the box wider instead.
    if _has_body:
        _body_lines_now = (_BURNIN_BODY[_burnin_key] if _is_burnin_family
                           else _update_body if target == "app_update"
                           else _server_bodies.get(target, _reset_body))
        _f_body_probe = _get_font("Courier New", POPUP_BODY_FONT_MIN, bold=False)
        _need_w = max((_f_body_probe.size(_l)[0] for _l in _body_lines_now), default=0) + 40
        box_w = max(box_w, min(_need_w, real_w - 20))
    if _is_send_logs:
        box_h = 320
    elif _has_checkbox:
        box_h = 300
    elif _has_body:
        box_h = 250
    # WARNING: a body longer than the three lines the box is made for grows the box (and moves the buttons down) by one line height per extra line.
    _extra_body_h = 0
    if _has_body and not _is_send_logs and not _has_checkbox:
        _extra_body_h = max(0, len(_body_lines_now) - 3) * POPUP_BODY_EXTRA_LINE_PX
        box_h += _extra_body_h
    box_x = (real_w - box_w) // 2
    box_y = (real_h - box_h) // 2

    ui_color = _DEFAULT_THEME["ui"]
    bg_color = _DEFAULT_THEME["bg"]
    TEXT_WHITE = COLOR_TEXT_WHITE
    if isinstance(theme, dict):
        ui_color = tuple(theme.get("ui", ui_color))
        bg_color = tuple(theme.get("bg", bg_color))

    alpha_val = 255
    if theme is None and db is not None:
        try:
            bg_hue = db.config.get("theme_bg_hue", 220) / 360.0
            ui_hue = db.config.get("theme_ui_hue", 140) / 360.0
            r, g, b = colorsys.hsv_to_rgb(bg_hue, 0.85, 0.18)
            bg_color = (int(r * 255), int(g * 255), int(b * 255))
            r, g, b = colorsys.hsv_to_rgb(ui_hue, 0.90, 1.00)
            ui_color = (int(r * 255), int(g * 255), int(b * 255))
        except (AttributeError, TypeError, ValueError) as _swallowed_error:
            _log_swallowed("render_clear_confirm_popup: bg_hue = db.config.get('theme_bg_hue', 220) / 360.0", _swallowed_error)
            pass

    if target == "server_edit_help":
        _draw_server_edit_help_popup(surface, state, ui_color, bg_color)
        return

    target_titles = {
        "channel_schedule": "CLEAR BROADCAST FILES?",
        "channel_music": "CLEAR MUSIC TRACKS?",
        "reset_settings": "RESET ALL SETTINGS?",
        "remap_reset_keys": "RESET KEYBOARD AND REMOTE KEYS?",
        "dvd_map_reset_keys": "RESET DVD KEYBOARD / REMOTE KEYS?",
        "dvd_map_reset_pad": "RESET DVD CONTROLLER BUTTONS?",
        "clear_roms": "CLEAR ALL ADDED ROMS?",
        "clear_cores": "CLEAR ALL CORES?",
        "clear_bios": "CLEAR ALL BIOS?",
        "poweroff": "TURN OFF COMPUTER?",
        "boot_on_start": "REPLACE WINDOWS SHELL?",
        "app_update": "UPDATE AND RESTART?",
        "server_reset": "RESET THIS SERVER?",
        "user_choice_clear": "CLEAR USER CHOICE?",
        "send_logs": "SEND LOGS TO THE DEVELOPER?",
        "server_share_permission": "SHARE YOUR MEDIA ON YOUR NETWORK?",
        "caption_max_download": "DOWNLOAD MAX CAPTIONS?",
    }
    if target == "clear_console_roms":
        from game_deck import CONSOLE_LABELS
        _cc_console_key = state.get("clear_confirm_console", "")
        _cc_console_lbl = CONSOLE_LABELS.get(_cc_console_key, _cc_console_key)
        title_text = f"CLEAR {_cc_console_lbl.upper()} ROMS?"
    elif _is_burnin_family:
        title_text = _BURNIN_TITLES[_burnin_key]
    else:
        title_text = target_titles.get(target, "ARE YOU SURE?")

    overlay = pygame.Surface((box_w, box_h), pygame.SRCALPHA)
    overlay.fill((int(bg_color[0]), int(bg_color[1]), int(bg_color[2]), alpha_val))
    surface.blit(overlay, (box_x, box_y))
    menu_skin.rect(surface, ui_color, (box_x, box_y, box_w, box_h), 2, border_radius=4)

    f_title = _get_font("Courier New", 22, bold=True)
    f_btn = _get_font("Courier New", 17, bold=True)
    f_hint = _get_font("Courier New", 17, bold=True)

    title = f_title.render(title_text, True, COLOR_ARCADE_GOLD)
    surface.blit(title, (real_w // 2 - title.get_width() // 2, box_y + 25))

    if _has_body:
        _body_lines = (_BURNIN_BODY[_burnin_key] if _is_burnin_family
                       else _update_body if target == "app_update"
                       else _server_bodies.get(target, _reset_body))
        _body_max_w = box_w - 40
        _body_size = POPUP_BODY_FONT_START
        while _body_size > POPUP_BODY_FONT_MIN:
            f_body = _get_font("Courier New", _body_size, bold=False)
            if max((f_body.render(_l, True, TEXT_WHITE).get_width() for _l in _body_lines), default=0) <= _body_max_w:
                break
            _body_size -= 1
        f_body = _get_font("Courier New", _body_size, bold=False)
        _body_y = box_y + 62
        for _line in _body_lines:
            _lbl = f_body.render(_line, True, TEXT_WHITE)
            surface.blit(_lbl, (real_w // 2 - _lbl.get_width() // 2, _body_y))
            _body_y += _lbl.get_height() + 3

    btn_y = box_y + (205 if _is_send_logs else 155 if _has_checkbox else 135 + _extra_body_h if _has_body else 85)
    selection = state.get("clear_confirm_selection", "No")
    _cc_focus = state.get("clear_confirm_focus", "buttons")
    _buttons_focused = (not (_has_checkbox or _is_send_logs)) or _cc_focus == "buttons"
    if _is_send_logs:
        _note_rect = pygame.Rect(box_x + 20, box_y + 150, box_w - 40, 38)
        menu_skin.rect(surface, COLOR_MENU_BUTTON_GREYED, _note_rect, border_radius=4)
        _note_txt = str(state.get("send_logs_note", "") or "")
        _note_focused = _cc_focus == "checkbox"
        _shown = _note_txt + ("_" if _note_focused else "")
        while _shown and f_btn.size(_shown)[0] > _note_rect.w - 16:
            _shown = _shown[1:]
        if _note_txt or _note_focused:
            _note_img = f_btn.render(_shown, True, TEXT_WHITE)
        else:
            _note_img = f_btn.render("(optional)", True, COLOR_MENU_TEXT_GREYED)
        surface.blit(_note_img, (_note_rect.x + 8, _note_rect.y + (_note_rect.h - _note_img.get_height()) // 2))
        if _note_focused:
            _aa_rounded_rect(surface, ui_color, _note_rect, SELECTION_BORDER_WIDTH, border_radius=4)
    btn_h = POPUP_YES_NO_SIZE[1]
    draw_popup_yes_no(surface, real_w // 2, btn_y, selection, _buttons_focused, f_btn, ui_color,
                      mouse_state=lambda _c: {"clear_confirm_selection": _c, "clear_confirm_focus": "buttons"})

    if _has_checkbox:
        _dont_show = state.get("clear_confirm_dont_show_again", False)
        _checkbox_focused = (_cc_focus == "checkbox")
        _cb_size = 16
        _cb_label = f_hint.render("DON'T SHOW THIS MESSAGE AGAIN", True, COLOR_MENU_CHECKBOX)
        _cb_row_w = _cb_size + 8 + _cb_label.get_width()
        _cb_x = real_w // 2 - _cb_row_w // 2
        _cb_y = btn_y + btn_h + 16
        menu_skin.rect(surface, COLOR_MENU_CHECKBOX, (_cb_x, _cb_y, _cb_size, _cb_size), 2, border_radius=2)
        if _dont_show:
            menu_skin.rect(surface, ui_color, (_cb_x + 3, _cb_y + 3, _cb_size - 6, _cb_size - 6), border_radius=1)
        if _checkbox_focused:
            menu_skin.rect(surface, ui_color, (_cb_x - 6, _cb_y - 5, _cb_row_w + 12, _cb_size + 10), SELECTION_BORDER_WIDTH, border_radius=4)
        surface.blit(_cb_label, (_cb_x + _cb_size + 8, _cb_y + (_cb_size // 2) - (_cb_label.get_height() // 2)))
        mouse_target(surface, (_cb_x - 6, _cb_y - 5, _cb_row_w + 12, _cb_size + 10), {"clear_confirm_focus": "checkbox"}, modal=True)

        _hint_parts = [("w", "a", "s", "d"), "NAVIGATE", ("enter",), "CONFIRM"]
    elif _is_send_logs:
        _hint_parts = [("up", "down"), "NOTE", ("a", "d"), "CHOOSE", ("enter",), "OK"]
    else:
        _hint_parts = [("a", "d"), "NAVIGATE", ("enter",), "CONFIRM"]

    _hint_font = _get_font("Courier New", 17, bold=True)
    draw_key_hint_fitted(surface, _hint_parts, real_w // 2, box_y + box_h - 35 + _hint_font.get_height() // 2,
                         "Courier New", 17, COLOR_MENU_POPUP_HINT, box_w - 20)


# ============================================================================
# SECTION: Exports
# ============================================================================
__all__ = [
    "draw_popup_yes_no", "popup_yes_no_rects",
    "CONTROLS_SPLASH_TITLES", "NUM_CONTROL_PAGES",
    "CAPTIONS_COLOR_BOX_SEL",
    "DEFAULT_REMOTE_BINDINGS",
    "DVD_MAP_ACTIONS",
    "DVD_MAP_DEFAULTS",
    "GPU_RENDER_MODE_ENABLED",
    "GUIDE_DESIGN_H",
    "GUIDE_DESIGN_H_4_3",
    "GUIDE_DESIGN_W",
    "GUIDE_DESIGN_W_4_3",
    "GUIDE_NUM_COLS_16_9",
    "GUIDE_NUM_COLS_4_3",
    "GUIDE_PAST_HALF_HOURS",
    "GUIDE_TOTAL_HALF_HOURS",
    "GUIDE_VISIBLE_ROWS_16_9",
    "GUIDE_VISIBLE_ROWS_4_3",
    "NUMBER_REMAP_ACTIONS",
    "REMOTE_REMAP_ACTIONS",
    "SELECTION_BORDER_WIDTH",
    "SERVER_MENU_BTN_SEL",
    "SERVER_TOGGLE_ENABLED",
    "SYSTEM_ROW_META",
    "UPDATER_AND_SERVER_FEATURES_ENABLED",
    "clamp_guide_time_idx",
    "compute_channel_name_char_limit",
    "fit_design_canvas",
    "fit_menu_envelope",
    "menu_panel_rect",
    "get_advanced_settings_menu_rows",
    "get_cached_row_stops",
    "get_channels_settings_menu_rows",
    "get_current_guide_time_idx",
    "guide_time_shift",
    "get_dvd_binding",
    "get_games_sub_menu_rows",
    "get_guide_num_cols",
    "get_guide_visible_rows",
        "get_server_picker_entries",
    "get_system_menu_rows",
    "guide_preload_tick",
    "invalidate_guide_cache",
    "preload_games_tab_assets",
    "render_clear_confirm_popup",
    "render_controller_pick_wait_popup",
    "render_controls_splash",
    "render_dvd_button_mapping_popup",
    "render_loading_screen",
    "render_pick_layout_popup",
    "render_quit_prompt",
    "render_settings_overlay_menu",
    "render_tv_guide_async",
]
