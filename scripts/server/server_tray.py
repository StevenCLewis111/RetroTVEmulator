"""Windows tray icon for the headless Retro TV server service.

The icon sits by the clock whenever the server service is running, even when the
program itself is closed, so the server can always be seen and stopped. It is
built on Windows' own tray calls (ctypes), with no extra packages to install.

Owns: the tray icon, its right-click menu, and its message-loop thread.
Does not own: what "Open Retro TV Emulator" and "Close Tray" do;
those are callbacks supplied by server_service.py.
"""
from __future__ import annotations

import colorsys
import ctypes
import logging
import os
import sys
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: Windows constants
# ============================================================================

WM_DESTROY = 0x0002
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_APP_TRAY = 0x8001
WM_APP_CLOSE = 0x8002
NIM_ADD, NIM_DELETE = 0, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
MF_GRAYED, MF_OWNERDRAW = 0x1, 0x100
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_RIGHTALIGN, TPM_BOTTOMALIGN = 0x2, 0x100, 0x8, 0x20
WM_MEASUREITEM, WM_DRAWITEM = 0x002C, 0x002B
ODS_SELECTED = 0x1
SRCCOPY = 0x00CC0020
MIM_BACKGROUND = 0x2
DT_LEFT, DT_CENTER, DT_VCENTER, DT_SINGLELINE, DT_NOPREFIX = 0x0, 0x1, 0x4, 0x20, 0x800
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
SM_CXSMICON, SM_CYSMICON = 49, 50
IDI_APPLICATION = 32512
MENU_OPEN_APP, MENU_STOP, MENU_CHECK_UPDATES, MENU_SEND_LOGS, MENU_LAUNCH_ON_BOOT, MENU_MEDIA_ORGANIZER = 1, 3, 4, 5, 6, 8
# WARNING: Windows codes: WM_TIMER, and the tray's own timer number for reading the bars while its menu is open.
WM_TIMER = 0x0113
TRAY_BAR_TIMER_ID = 0x5254
_TRAY_CHOICE_NAMES = {MENU_OPEN_APP: "Open Retro TV Emulator", MENU_STOP: "Close Tray", MENU_CHECK_UPDATES: "Check for updates", MENU_SEND_LOGS: "Send logs",
                      MENU_LAUNCH_ON_BOOT: "Launch on boot", MENU_MEDIA_ORGANIZER: "Media Organizer"}
TIP_TEXT = "Retro TV Server - running"
# WARNING: owner 2026-12-22 ("remove the running tag after the name at the top"): the menu's title is the name alone; the hover tip keeps "- running".
TITLE_TEXT = "Retro TV Server"
# WARNING: Windows adds the width of a check mark less one pixel to every owner-drawn menu row it measures; the rows take it back off so the menu's right edge sits PAD_X after its longest text (owner 2026-12-22, "shrink the tray side to side so the right border is close to the longest texts end letter").
SM_CXMENUCHECK = 0x47

# ============================================================================
# SECTION: Menu look (the program's own menu colors)
# ============================================================================

# WARNING: the values below come from performance_governor.py (its VALUES CHANGE HERE notes describe them); the fallbacks must match it and are used only when that module fails to import. The menu is the menus' button blue with white text, the title line in the menus' gold, the row under the pointer in the lighter blue; sizes are in pixels.
try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    log.warning("[FAILURE] server_tray: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)
# WARNING: the fallback number below must match TRAY_MENU_REFRESH_MS in performance_governor.py; it is used only when that module fails to import.
TRAY_MENU_REFRESH_MS = getattr(_gov, "TRAY_MENU_REFRESH_MS", 1000) if _gov is not None else 1000


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


COLOR_MENU_BACK = tuple(_gov.COLOR_MENU_BUTTON_BLUE) if _gov is not None else (40, 78, 145)
COLOR_MENU_HOVER = tuple(_gov.COLOR_MENU_ON_BLUE) if _gov is not None else (40, 100, 180)
COLOR_MENU_EDGE = tuple(_gov.COLOR_MENU_ON_BLUE_EDGE) if _gov is not None else (60, 140, 220)
COLOR_MENU_TITLE = tuple(_gov.COLOR_ARCADE_GOLD) if _gov is not None else (255, 220, 0)
COLOR_MENU_TEXT = (255, 255, 255)
TRAY_MENU_FONT_PX = _gov.TRAY_MENU_FONT_PX if _gov is not None else 16
TRAY_MENU_PAD_X_PX = _gov.TRAY_MENU_PAD_X_PX if _gov is not None else 10
TRAY_MENU_PAD_Y_PX = _gov.TRAY_MENU_PAD_Y_PX if _gov is not None else 5
TRAY_MENU_GAP_PX = _gov.TRAY_MENU_GAP_PX if _gov is not None else 6
TRAY_MENU_FALLBACK_LIFT_PX = _gov.TRAY_MENU_FALLBACK_LIFT_PX if _gov is not None else 28
TRAY_MENU_CHECKBOX_PX = _gov.TRAY_MENU_CHECKBOX_PX if _gov is not None else 12
TRAY_MENU_LOAD_BAR_PX = getattr(_gov, "TRAY_MENU_LOAD_BAR_PX", 7) if _gov is not None else 7
# WARNING: the fallback numbers below must match TRAY_MENU_LETTER_BOX_PAD_X_PX and TRAY_MENU_LETTER_BOX_PAD_Y_PX in performance_governor.py; they are used only when that module fails to import.
TRAY_MENU_LETTER_BOX_PAD_X_PX = _gov.TRAY_MENU_LETTER_BOX_PAD_X_PX if _gov is not None else 3
TRAY_MENU_LETTER_BOX_PAD_Y_PX = _gov.TRAY_MENU_LETTER_BOX_PAD_Y_PX if _gov is not None else 1
# WARNING: the fallback colour below must match COLOR_LOADING_GREEN in performance_governor.py; it is used only when that module fails to import.
COLOR_LOAD_BAR = tuple(getattr(_gov, "COLOR_LOADING_GREEN", (0, 255, 128))) if _gov is not None else (0, 255, 128)


def _note_tray_press(what):
    """One line in the service's log and timeline for each tray press."""
    # WARNING: owner 2026-12-24 ("every button pressed"): each pick in the tray's menu, and a double click on its icon, is written.
    log.info("[SERVER TRAY] pressed: %s", what)
    try:
        import timeline
        timeline.note("press", "tray: %s" % what)
    except Exception as _swallowed_error:
        _log_swallowed("_note_tray_press: the timeline", _swallowed_error)


def load_bar_rows(title_bottom, next_top, height=None):
    """((top, bottom) of the load bar inside the title row, (top, bottom) inside the row under it): `height` pixels with the title's last pixel row, the line, in the middle; the row under the title paints its share."""
    height = TRAY_MENU_LOAD_BAR_PX if height is None else height
    above = height // 2
    below = height - above - 1
    return (title_bottom - 1 - above, title_bottom), (next_top, next_top + below)


def letter_box(right, top, bottom, letter_w, letter_h):
    """(left, top, right, bottom) of the box round the load bar's letter: its right side PAD_X in from the row's right edge, as tall as the letter and its padding but ending above the load bar, centred between the menu's top border (the row's first pixel row) and the line under the title (its last)."""
    # WARNING: owner 2026-12-18: "in the tray, i wanna box in the letter at top right saying what the load bar is loading"
    # WARNING: owner 2026-12-22 ("move the square centered between its top and bottom border (its to high right now)"): centred on the space between the two lines, not on the space above the load bar.
    box_right = int(right) - TRAY_MENU_PAD_X_PX
    box_left = box_right - int(letter_w) - 2 * TRAY_MENU_LETTER_BOX_PAD_X_PX
    inside_top, inside_bottom = int(top) + 1, int(bottom) - 1
    room = inside_bottom - inside_top
    # WARNING: owner 2026-12-25 ("shrink the square with the C inside it in the up and down direction. the load bar will go on top of it the way it is now"): the box ends where the load bar starts and keeps as much room above it, so it stays centred and the bar never reaches it.
    bar_gap = max(0, inside_bottom - load_bar_rows(int(bottom), int(bottom))[0][0])
    height = max(1, min(room - 2 * bar_gap, int(letter_h) + 2 * TRAY_MENU_LETTER_BOX_PAD_Y_PX))
    box_top = inside_top + (room - height) // 2
    return box_left, box_top, box_right, box_top + height


def letter_top(inside_top, inside_bottom, ink_top, ink_bottom):
    """The y to draw a letter's cell at so the letter's own ink (rows ink_top to ink_bottom of its cell, both drawn) is centred in the box's inside (rows inside_top to inside_bottom, both inside); an odd pixel left over goes below."""
    # WARNING: owner 2026-12-24 ("the C is not centered up and down in that box"; "make sure the other letters also center"): the font's metrics put the C 2 pixels from the top and 7 from the bottom, so each letter's ink is measured (_letter_ink) and centred.
    room = int(inside_bottom) - int(inside_top) + 1
    ink = int(ink_bottom) - int(ink_top) + 1
    return int(inside_top) + (room - ink) // 2 - int(ink_top)


def label_lit_width(label_width, fraction, start_px=0):
    """Pixels of the Media Organizer label lit in the load bar's green, left to right: none when it is not working (fraction None), else the share of its work that is done, never less than start_px (its first letter) while it works."""
    # WARNING: owner 2026-12-20 ("either the text in the tray is not action as a load bar for media organizer or your not adding enough of a visible start so you now it is before it gets so far"): at the start of a run a few pixels lit no whole stroke of a letter, so the label looked plain; its first letter lights as soon as the work starts.
    if fraction is None:
        return 0
    share = int(round(int(label_width) * max(0.0, min(1.0, float(fraction)))))
    return max(0, min(int(label_width), max(share, int(start_px))))


def bar_letter_and_fraction(value):
    """(letter, fraction) of what the tray's scan_fraction gave: a (letter, fraction) pair as it is, a bare fraction with no letter, None as (None, None)."""
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return value[0], value[1]
    return None, value


def load_bar_width(row_width, fraction):
    """Pixels of the title line the scan load bar covers: none when there is no scan to show (fraction None) or it is done, else the share of the row the scan has done."""
    if fraction is None or fraction >= 1.0:
        return 0
    return max(0, min(int(row_width), int(round(int(row_width) * max(0.0, float(fraction))))))
COLOR_MENU_CHECKBOX_GREY = tuple(_gov.COLOR_MENU_BUTTON_GREYED) if _gov is not None else (32, 32, 40)


def colorref(rgb):
    """Windows color value (0x00BBGGRR) for an (r, g, b) tuple."""
    return rgb[0] | (rgb[1] << 8) | (rgb[2] << 16)


def _rehued(rgb, hue_degrees):
    """The same colour turned to another hue (0 to 360), its saturation and brightness kept."""
    _h, sat, val = colorsys.rgb_to_hsv(*(c / 255.0 for c in rgb))
    r, g, b = colorsys.hsv_to_rgb((float(hue_degrees) % 360.0) / 360.0, sat, val)
    return int(round(r * 255)), int(round(g * 255)), int(round(b * 255))


def menu_theme_colors(bg_hue, ui_hue):
    """The menu's colours for the program's theme: the background and hover rows follow the Background Color hue, the border and the ticked checkbox the Border/Text Color hue; a hue that is missing or not a number keeps the built-in colour. Title and text colours never change."""
    colors = {"back": COLOR_MENU_BACK, "hover": COLOR_MENU_HOVER, "edge": COLOR_MENU_EDGE,
              "title": COLOR_MENU_TITLE, "text": COLOR_MENU_TEXT, "box": COLOR_MENU_CHECKBOX_GREY}
    for hue, names in ((bg_hue, ("back", "hover")), (ui_hue, ("edge",))):
        if isinstance(hue, bool) or not isinstance(hue, (int, float)):
            continue
        for name in names:
            colors[name] = _rehued(colors[name], hue)
    return colors


def menu_anchor(icon_rect, pointer, gap=None, fallback_lift=None):
    """(x, y) the menu's bottom right corner goes at: the icon's right edge, `gap` above its top, so the menu never covers the icon. icon_rect is (left, top, right, bottom) or None when Windows will not give it, then the corner sits `fallback_lift` above the pointer."""
    gap = TRAY_MENU_GAP_PX if gap is None else gap
    lift = TRAY_MENU_FALLBACK_LIFT_PX if fallback_lift is None else fallback_lift
    if icon_rect:
        return icon_rect[2], icon_rect[1] - gap
    return pointer[0], pointer[1] - lift


def item_size(text_width, text_height):
    """(width, height) of one menu row: the text with its padding all round and nothing more."""
    return text_width + 2 * TRAY_MENU_PAD_X_PX, text_height + 2 * TRAY_MENU_PAD_Y_PX


# ============================================================================
# SECTION: Icon file
# ============================================================================


def icon_candidates(base_dir):
    """Where the Retro TV icon file may be: assets/images/loading/icon.ico inside the install folder (a built copy keeps main under _internal), beside the app's other icons."""
    # WARNING: owner 2026-11-25: "icon.ico is in assets/images/loading"; the tray looked in assets/images and found no icon.
    return [os.path.join(base_dir, "_internal", "assets", "images", "loading", "icon.ico"),
            os.path.join(base_dir, "assets", "images", "loading", "icon.ico")]


# ============================================================================
# SECTION: Tray icon
# ============================================================================


class ServerTray:
    """Own one tray icon and its menu on a thread of its own, so the server loop never waits on the screen."""

    def __init__(self, *, title="Retro TV Server", on_stop=None,
                 on_open_app=None, on_check_updates=None, on_send_logs=None, launch_on_boot=None, on_toggle_launch_on_boot=None, icon_paths=(),
                 menu_colors=None, on_media_organizer=None):
        # WARNING: launch_on_boot() -> True when the Launch on boot row is ticked; on_toggle_launch_on_boot() flips it. menu_colors() -> (Background Color hue, Border/Text Color hue) from the program's saved theme, read each time the menu opens.
        self.menu_colors = menu_colors
        # WARNING: owner 2026-11-30: "remove scans text on tray"; scan_status() -> a disk warning the menu shows under its title, or None; no scan progress is shown as text.
        self.scan_status = None
        # WARNING: owner 2026-11-30: "i asked for the border line to be a load bar on top of it and disappear when done"; scan_fraction() -> how much of the server's file scan is done (0 to 1), or None when there is nothing to show; the line under the title fills that far and is a plain line again once it is done.
        self.scan_fraction = None
        # WARNING: owner 2026-12-11 ("make the text in the tray for media organizer function like the closed catpions text in systems tab. where it acts like a load bar for captions scans. i want media organizer to be a load bar for what was closed to work in the background in the media organizer"); organizer_fraction() -> how much of the Media Organizer's work is done (0 to 1) while it works, or None; the words "Media Organizer" light up that far in the title colour, left to right, like the program's Closed Captions label.
        self.organizer_fraction = None
        self.launch_on_boot = launch_on_boot
        self.on_toggle_launch_on_boot = on_toggle_launch_on_boot
        self.title = title
        self.on_send_logs = on_send_logs
        self.on_check_updates = on_check_updates
        self.on_stop = on_stop
        self.on_open_app = on_open_app
        # WARNING: owner 2026-12-09: "there is only one new tray item. Media Organizer is its name"; on_media_organizer() asks the program for its Organizer menu.
        self.on_media_organizer = on_media_organizer
        self.icon_paths = tuple(icon_paths)
        self._thread = None
        self._hwnd = None
        self._ready = threading.Event()
        self.available = False

    # ============================================================
    # SECTION: Start and stop
    # ============================================================

    def start(self):
        if os.name != "nt":
            log.info("[SERVER TRAY] the tray icon is for Windows; the service runs without one here")
            return False
        if self._thread and self._thread.is_alive():
            return self.available
        self._ready.clear()
        self._thread = job_manager.thread("retro-tv-server-tray", self._run, lane="server", loop=True)
        self._thread.start()
        self._ready.wait(_wait_s("WAIT_SERVER_TRAY_START_WAIT", 5.0))
        return self.available

    def stop(self):
        hwnd = self._hwnd
        self.available = False
        if hwnd:
            try:
                ctypes.WinDLL("user32").PostMessageW(ctypes.c_void_p(hwnd), WM_APP_CLOSE, 0, 0)
            except Exception:
                log.debug("[SERVER TRAY] close message failed", exc_info=True)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=_wait_s("WAIT_SERVER_TRAY_STOP_TIMEOUT", 2.0))
        self._thread = None

    # ============================================================
    # SECTION: Message loop (Windows only)
    # ============================================================

    def _run(self):
        try:
            self._loop()
        except Exception:
            log.exception("[SERVER TRAY] the tray icon stopped")
        finally:
            self.available = False
            self._hwnd = None
            self._ready.set()

    def _loop(self):
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                        ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                        ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
                        ("uTimeoutOrVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                        ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON)]

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                        ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.LPVOID]
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = wintypes.HICON
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        shell32.ExtractIconExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON), ctypes.POINTER(wintypes.HICON), wintypes.UINT]
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

        taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        h_icon = self._load_icon(user32, shell32, wintypes)

        def add_icon(hwnd):
            data = NOTIFYICONDATAW()
            data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            data.hWnd = hwnd
            data.uID = 1
            data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            data.uCallbackMessage = WM_APP_TRAY
            data.hIcon = h_icon
            data.szTip = TIP_TEXT
            return bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)))

        def delete_icon(hwnd):
            data = NOTIFYICONDATAW()
            data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            data.hWnd = hwnd
            data.uID = 1
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))

        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

        class SIZE(ctypes.Structure):
            _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

        class MEASUREITEMSTRUCT(ctypes.Structure):
            _fields_ = [("CtlType", wintypes.UINT), ("CtlID", wintypes.UINT), ("itemID", wintypes.UINT),
                        ("itemWidth", wintypes.UINT), ("itemHeight", wintypes.UINT), ("itemData", ctypes.c_size_t)]

        class DRAWITEMSTRUCT(ctypes.Structure):
            _fields_ = [("CtlType", wintypes.UINT), ("CtlID", wintypes.UINT), ("itemID", wintypes.UINT),
                        ("itemAction", wintypes.UINT), ("itemState", wintypes.UINT), ("hwndItem", wintypes.HWND),
                        ("hDC", wintypes.HDC), ("rcItem", wintypes.RECT), ("itemData", ctypes.c_size_t)]

        class NOTIFYICONIDENTIFIER(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("guidItem", GUID)]

        shell32.Shell_NotifyIconGetRect.argtypes = [ctypes.POINTER(NOTIFYICONIDENTIFIER), ctypes.POINTER(wintypes.RECT)]
        shell32.Shell_NotifyIconGetRect.restype = ctypes.c_long

        def icon_rect(hwnd):
            """The icon's screen rectangle as (left, top, right, bottom), or None when Windows will not say."""
            try:
                ident = NOTIFYICONIDENTIFIER()
                ident.cbSize = ctypes.sizeof(NOTIFYICONIDENTIFIER)
                ident.hWnd = hwnd
                ident.uID = 1
                rect = wintypes.RECT()
                if shell32.Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(rect)) == 0 and rect.right > rect.left:
                    return rect.left, rect.top, rect.right, rect.bottom
            except Exception:
                log.debug("[SERVER TRAY] could not read the icon's place", exc_info=True)
            return None

        class MENUINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.DWORD), ("dwStyle", wintypes.DWORD),
                        ("cyMax", wintypes.UINT), ("hbrBack", wintypes.HBRUSH), ("dwContextHelpID", wintypes.DWORD),
                        ("dwMenuData", ctypes.c_size_t)]

        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, ctypes.c_size_t]
        user32.SetMenuInfo.argtypes = [wintypes.HMENU, ctypes.POINTER(MENUINFO)]
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
        user32.FrameRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
        user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
        gdi32.CreateSolidBrush.argtypes = [wintypes.DWORD]
        gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
        gdi32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
        gdi32.CreateFontW.restype = wintypes.HANDLE
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.SetViewportOrgEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        user32.GetMenuItemRect.argtypes = [wintypes.HWND, wintypes.HMENU, wintypes.UINT, ctypes.POINTER(wintypes.RECT)]
        user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
        gdi32.SelectObject.restype = wintypes.HANDLE
        gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
        gdi32.GetTextExtentPoint32W.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(SIZE)]
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HANDLE
        gdi32.PatBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        gdi32.TextOutW.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int]
        gdi32.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.GetPixel.restype = wintypes.DWORD
        gdi32.DeleteDC.argtypes = [wintypes.HDC]

        # WARNING: Every row is drawn by this program (owner-drawn) so the menu can use the program's own theme colours and be only as big as its text. Each row's itemData is its key in this table; the Launch on boot row is a checkbox kind with its tick third.
        rows = {1: (TITLE_TEXT, "title"), 2: ("Open Retro TV Emulator", "item"), 3: ("Close Tray", "item"), 4: ("Check for updates", "item"), 5: ("Send logs", "item"),
                8: ("Media Organizer", "item")}
        draw = {"font": None, "brushes": {}}
        colors = dict(menu_theme_colors(None, None))
        checkbox_span = TRAY_MENU_CHECKBOX_PX + 2 * TRAY_MENU_PAD_X_PX

        def _letter_ink(letter, cell_w, cell_h):
            """(first, last) pixel row of the letter's ink in its cell in the tray's font, measured once by drawing it off screen; None when it cannot be measured."""
            key = (letter, draw["font"])
            if key in draw.setdefault("ink", {}):
                return draw["ink"][key]
            found = None
            mem = gdi32.CreateCompatibleDC(None)
            if mem:
                bitmap = gdi32.CreateCompatibleBitmap(mem, cell_w, cell_h)
                if bitmap:
                    old_bitmap = gdi32.SelectObject(mem, bitmap)
                    old_font = gdi32.SelectObject(mem, draw["font"])
                    gdi32.PatBlt(mem, 0, 0, cell_w, cell_h, 0x00000042)
                    gdi32.SetBkMode(mem, 1)
                    gdi32.SetTextColor(mem, 0x00FFFFFF)
                    gdi32.TextOutW(mem, 0, 0, letter, 1)
                    rows_with_ink = [y for y in range(cell_h) if any(gdi32.GetPixel(mem, x, y) not in (0, 0xFFFFFFFF) for x in range(cell_w))]
                    if rows_with_ink:
                        found = (rows_with_ink[0], rows_with_ink[-1])
                    gdi32.SelectObject(mem, old_font)
                    gdi32.SelectObject(mem, old_bitmap)
                    gdi32.DeleteObject(bitmap)
                gdi32.DeleteDC(mem)
            draw["ink"][key] = found
            return found

        def brush(rgb):
            if rgb not in draw["brushes"]:
                draw["brushes"][rgb] = gdi32.CreateSolidBrush(colorref(rgb))
            return draw["brushes"][rgb]

        def measure_row(hwnd, info):
            label = rows.get(info.itemData, ("", ""))[0]
            hdc = user32.GetDC(hwnd)
            old = gdi32.SelectObject(hdc, draw["font"])
            size = SIZE()
            gdi32.GetTextExtentPoint32W(hdc, label, len(label), ctypes.byref(size))
            gdi32.SelectObject(hdc, old)
            user32.ReleaseDC(hwnd, hdc)
            width, height = item_size(size.cx, size.cy)
            width -= max(0, user32.GetSystemMetrics(SM_CXMENUCHECK) - 1)
            if rows.get(info.itemData, ("", ""))[1] == "checkbox":
                width += checkbox_span
            if rows.get(info.itemData, ("", ""))[1] == "title":
                # WARNING: owner 2026-12-14 ("to the right side above the border line, put a R for regular, S for server and C for captions"): the title row keeps room on its right for the letter of the scan its line loads.
                width += checkbox_span
            info.itemWidth, info.itemHeight = width, height

        def draw_row(info):
            """Paints a row into a picture of its own first and puts it on the menu in one copy, so a row being painted again never shows its blank background between the fill and the words."""
            # WARNING: owner 2026-12-27 ("why does the tray look like a flicker rolls down the tray ... have the load bar move forward when progress is made vs refreshing the whole tray every few secs"): each row filled its background and then drew its words straight on the menu, so every repaint flashed.
            target, rect = info.hDC, info.rcItem
            w, h = rect.right - rect.left, rect.bottom - rect.top
            mem = gdi32.CreateCompatibleDC(target) if w > 0 and h > 0 else None
            bmp = gdi32.CreateCompatibleBitmap(target, w, h) if mem else None
            if not (mem and bmp):
                if mem:
                    gdi32.DeleteDC(mem)
                paint_row(info, target)
                return
            old = gdi32.SelectObject(mem, bmp)
            gdi32.SetViewportOrgEx(mem, -rect.left, -rect.top, None)
            try:
                paint_row(info, mem)
                gdi32.BitBlt(target, rect.left, rect.top, w, h, mem, rect.left, rect.top, SRCCOPY)
            finally:
                gdi32.SelectObject(mem, old)
                gdi32.DeleteObject(bmp)
                gdi32.DeleteDC(mem)

        def paint_row(info, hdc):
            row = rows.get(info.itemData, ("", "item"))
            label, kind = row[0], row[1]
            ticked = bool(row[2]) if len(row) > 2 else False
            rect = info.rcItem
            hovered = bool(info.itemState & ODS_SELECTED) and kind not in ("title", "status")
            edge_brush = brush(colors["edge"])
            user32.FillRect(hdc, ctypes.byref(rect), brush(colors["hover"] if hovered else colors["back"]))
            if kind == "title":
                line = wintypes.RECT(rect.left, rect.bottom - 1, rect.right, rect.bottom)
                user32.FillRect(hdc, ctypes.byref(line), edge_brush)
                letter, fraction = bar_letter_and_fraction(draw.get("scan_fraction"))
                filled = load_bar_width(rect.right - rect.left, fraction)
                draw.setdefault("bar_end", {})["scan_fraction"] = rect.left + filled
                if filled:
                    top, bottom = load_bar_rows(rect.bottom, rect.bottom)[0]
                    bar = wintypes.RECT(rect.left, top, rect.left + filled, bottom)
                    user32.FillRect(hdc, ctypes.byref(bar), brush(COLOR_LOAD_BAR))
            elif info.itemData == draw.get("under_title"):
                # WARNING: owner 2026-12-14 ("with the line in the center of the load bar"): the row under the title paints the lower half of the load bar at its top.
                _letter, fraction = bar_letter_and_fraction(draw.get("scan_fraction"))
                filled = load_bar_width(rect.right - rect.left, fraction)
                if filled:
                    top, bottom = load_bar_rows(rect.top, rect.top)[1]
                    bar = wintypes.RECT(rect.left, top, rect.left + filled, bottom)
                    user32.FillRect(hdc, ctypes.byref(bar), brush(COLOR_LOAD_BAR))
            # WARNING: Windows gives an owner-drawn popup menu no border of its own, so each row paints its share: a strip down both sides, the top strip on the first row and the bottom strip on the last row (Stop Server).
            for strip in (wintypes.RECT(rect.left, rect.top, rect.left + 1, rect.bottom), wintypes.RECT(rect.right - 1, rect.top, rect.right, rect.bottom)):
                user32.FillRect(hdc, ctypes.byref(strip), edge_brush)
            if info.itemData == 1:
                top = wintypes.RECT(rect.left, rect.top, rect.right, rect.top + 1)
                user32.FillRect(hdc, ctypes.byref(top), edge_brush)
            if info.itemData == MENU_STOP:
                bottom = wintypes.RECT(rect.left, rect.bottom - 1, rect.right, rect.bottom)
                user32.FillRect(hdc, ctypes.byref(bottom), edge_brush)
            old = gdi32.SelectObject(hdc, draw["font"])
            gdi32.SetBkMode(hdc, 1)
            gdi32.SetTextColor(hdc, colorref(colors["title"] if kind == "title" else colors["text"]))
            text_right = rect.right - checkbox_span if kind == "checkbox" else rect.right
            text_rect = wintypes.RECT(rect.left + TRAY_MENU_PAD_X_PX, rect.top, text_right, rect.bottom)
            user32.DrawTextW(hdc, label, -1, ctypes.byref(text_rect), DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            if kind == "title":
                letter, fraction = bar_letter_and_fraction(draw.get("scan_fraction"))
                # WARNING: owner 2026-12-18 ("it should be empty right now but still there"): the box is always drawn, one letter wide (the font is monospaced); the letter is in it only while its scan loads.
                letter_size = SIZE()
                gdi32.GetTextExtentPoint32W(hdc, "W", 1, ctypes.byref(letter_size))
                left, top, right, bottom = letter_box(rect.right, rect.top, rect.bottom, letter_size.cx, letter_size.cy)
                frame = wintypes.RECT(left, top, right, bottom)
                # WARNING: owner 2026-12-22: the centred box reaches the top of the load bar, so its inside is the menu colour and the letter is never drawn over the bar.
                inside = wintypes.RECT(left + 1, top + 1, right - 1, bottom - 1)
                user32.FillRect(hdc, ctypes.byref(inside), brush(colors["back"]))
                user32.FrameRect(hdc, ctypes.byref(frame), edge_brush)
                # WARNING: owner 2026-12-18 (send_logs47, "its stalled at 0" while captions were made): the letter shows while its scan runs, even before its bar is one pixel long.
                if letter and fraction is not None and fraction < 1.0:
                    # WARNING: owner 2026-12-22 ("center the letters that go in the square"), 2026-12-24 ("the C is not centered up and down in that box"; "make sure the other letters also center"): each letter's own ink is centred up and down in the box's inside.
                    ink = _letter_ink(letter, max(1, letter_size.cx), max(1, letter_size.cy))
                    if ink is None:
                        spot = wintypes.RECT(frame.left, frame.top, frame.right, frame.bottom)
                        user32.DrawTextW(hdc, letter, -1, ctypes.byref(spot), DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
                    else:
                        cell_top = letter_top(inside.top, inside.bottom - 1, ink[0], ink[1])
                        spot = wintypes.RECT(frame.left, cell_top, frame.right, cell_top + letter_size.cy)
                        user32.DrawTextW(hdc, letter, -1, ctypes.byref(spot), DT_CENTER | DT_SINGLELINE | DT_NOPREFIX)
            label_size = SIZE()
            gdi32.GetTextExtentPoint32W(hdc, label, len(label), ctypes.byref(label_size))
            if info.itemData == MENU_MEDIA_ORGANIZER:
                first = SIZE()
                gdi32.GetTextExtentPoint32W(hdc, label, 1, ctypes.byref(first))
                lit = label_lit_width(label_size.cx, draw.get("organizer_fraction"), first.cx)
                draw.setdefault("bar_end", {})["organizer_fraction"] = text_rect.left + lit
                draw["bar_end"]["organizer_label_end"] = text_rect.left + label_size.cx
                if lit:
                    # WARNING: owner 2026-12-20 ("the load bar covering the name Media Organizer in the tray, should be green not yello"): the lit part is the load bars' green.
                    gdi32.SetTextColor(hdc, colorref(COLOR_LOAD_BAR))
                    lit_rect = wintypes.RECT(text_rect.left, text_rect.top, text_rect.left + lit, text_rect.bottom)
                    user32.DrawTextW(hdc, label, -1, ctypes.byref(lit_rect), DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            gdi32.SelectObject(hdc, old)
            if kind == "checkbox":
                # WARNING: owner 2026-11-19: the box sits one gap after the words "Launch on boot", not at the menu's right edge.
                box = TRAY_MENU_CHECKBOX_PX
                box_left = min(rect.left + TRAY_MENU_PAD_X_PX + label_size.cx + TRAY_MENU_PAD_X_PX, rect.right - TRAY_MENU_PAD_X_PX - box)
                box_top = rect.top + (rect.bottom - rect.top - box) // 2
                outer = wintypes.RECT(box_left, box_top, box_left + box, box_top + box)
                user32.FillRect(hdc, ctypes.byref(outer), edge_brush)
                centre = wintypes.RECT(box_left + 1, box_top + 1, box_left + box - 1, box_top + box - 1)
                user32.FillRect(hdc, ctypes.byref(centre), brush(colors["box"]))
                if ticked:
                    inner = wintypes.RECT(box_left + 3, box_top + 3, box_left + box - 3, box_top + box - 3)
                    user32.FillRect(hdc, ctypes.byref(inner), edge_brush)

        def show_menu(hwnd):
            try:
                colors.update(menu_theme_colors(*(self.menu_colors() if self.menu_colors else (None, None))))
            except Exception:
                log.warning("[SERVER TRAY] could not read the theme colours, the menu keeps its own", exc_info=True)
                colors.update(menu_theme_colors(None, None))
            draw["font"] = gdi32.CreateFontW(-TRAY_MENU_FONT_PX, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Courier New")
            menu = user32.CreatePopupMenu()
            info = MENUINFO()
            info.cbSize = ctypes.sizeof(MENUINFO)
            info.fMask = MIM_BACKGROUND
            info.hbrBack = brush(colors["back"])
            user32.SetMenuInfo(menu, ctypes.byref(info))
            user32.AppendMenuW(menu, MF_GRAYED | MF_OWNERDRAW, 0, 1)
            draw["under_title"] = None
            draw["menu"], draw["places"] = menu, {1: 0}

            def _append(flags, command, data):
                # WARNING: owner 2026-12-14: the row right under the title paints the lower half of the scan load bar, whichever row that is.
                if draw["under_title"] is None:
                    draw["under_title"] = data
                draw["places"][data] = len(draw["places"])
                user32.AppendMenuW(menu, flags, command, data)
            read_bars(True)
            _status = None
            if self.scan_status:
                try:
                    _status = self.scan_status()
                except Exception:
                    log.warning("[SERVER TRAY] the disk warning line could not be made", exc_info=True)
            if _status:
                rows[7] = (str(_status), "status")
                _append(MF_GRAYED | MF_OWNERDRAW, 0, 7)
            if self.on_open_app:
                _append(MF_OWNERDRAW, MENU_OPEN_APP, 2)
            if self.on_media_organizer:
                _append(MF_OWNERDRAW, MENU_MEDIA_ORGANIZER, 8)
            # WARNING: owner 2026-11-18: Launch on boot sits above Check for updates; its tick is a square on the right of the row so every label starts at the same left edge.
            if self.on_toggle_launch_on_boot:
                ticked = bool(self.launch_on_boot()) if self.launch_on_boot else False
                rows[6] = ("Launch on boot", "checkbox", ticked)
                _append(MF_OWNERDRAW, MENU_LAUNCH_ON_BOOT, 6)
            if self.on_check_updates:
                _append(MF_OWNERDRAW, MENU_CHECK_UPDATES, 4)
            if self.on_send_logs:
                _append(MF_OWNERDRAW, MENU_SEND_LOGS, 5)
            _append(MF_OWNERDRAW, MENU_STOP, 3)
            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            user32.SetForegroundWindow(hwnd)
            # WARNING: the menu opens with its bottom right corner just above the icon, so it grows up and to the left, away from the screen edge the tray sits against, and leaves the icon showing.
            anchor_x, anchor_y = menu_anchor(icon_rect(hwnd), (point.x, point.y))
            # WARNING: owner 2026-12-25 ("the server bar, and other load bars in the tray dont load while you look at it, you have to exit and come back to see progress"): while the menu is open a timer reads the bars again every TRAY_MENU_REFRESH_MS and has the open menu drawn again when one moved.
            user32.SetTimer(hwnd, TRAY_BAR_TIMER_ID, int(TRAY_MENU_REFRESH_MS), None)
            try:
                choice = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_RIGHTALIGN | TPM_BOTTOMALIGN, anchor_x, anchor_y, 0, hwnd, None)
            finally:
                user32.KillTimer(hwnd, TRAY_BAR_TIMER_ID)
            user32.PostMessageW(hwnd, 0, 0, 0)
            draw["menu"] = None
            user32.DestroyMenu(menu)
            for handle in list(draw["brushes"].values()) + [draw["font"]]:
                if handle:
                    gdi32.DeleteObject(handle)
            draw["brushes"].clear()
            draw["font"] = None
            callback = {MENU_OPEN_APP: self.on_open_app, MENU_MEDIA_ORGANIZER: self.on_media_organizer, MENU_STOP: self.on_stop, MENU_CHECK_UPDATES: self.on_check_updates, MENU_SEND_LOGS: self.on_send_logs, MENU_LAUNCH_ON_BOOT: self.on_toggle_launch_on_boot}.get(choice)
            _note_tray_press(_TRAY_CHOICE_NAMES.get(choice, "nothing (the menu was closed)"))
            if callback:
                callback()

        def repaint_bars(hwnd, moved):
            """Asks the open menu to paint again only the new part of each bar that moved: from where the bar ended last time to the end of its row (the scan bar, across the title and the row under it) or to the end of the words (the Media Organizer's lit letters); a bar that went back (a new round) gets its whole row."""
            # WARNING: owner 2026-12-27 ("still dont understand why we have to refresh all that and make it look janky vs adding the new load progress to the end of the load bar or letters for organizer"): only the piece the bar grew by changes on screen.
            shown = user32.FindWindowW("#32768", None)
            menu = draw.get("menu")
            if not (shown and menu):
                return
            ends = draw.get("bar_end", {})
            for key, rows_of in (("scan_fraction", [1, draw.get("under_title")]), ("organizer_fraction", [8])):
                if key not in moved:
                    continue
                was, now_value = moved[key], draw.get(key)
                _l0, old_f = bar_letter_and_fraction(was)
                _l1, new_f = bar_letter_and_fraction(now_value)
                grew = old_f is not None and new_f is not None and new_f >= old_f and _l0 == _l1
                for data in rows_of:
                    place = draw.get("places", {}).get(data)
                    if place is None:
                        continue
                    box = wintypes.RECT()
                    if not user32.GetMenuItemRect(hwnd, menu, place, ctypes.byref(box)):
                        user32.InvalidateRect(shown, None, False)
                        return
                    corner = wintypes.POINT(box.left, box.top)
                    far = wintypes.POINT(box.right, box.bottom)
                    user32.ScreenToClient(shown, ctypes.byref(corner))
                    user32.ScreenToClient(shown, ctypes.byref(far))
                    left, right = corner.x, far.x
                    if grew and ends.get(key) is not None:
                        left = max(left, int(ends[key]))
                        if key == "organizer_fraction" and ends.get("organizer_label_end") is not None:
                            right = min(right, int(ends["organizer_label_end"]) + 1)
                    if right > left:
                        user32.InvalidateRect(shown, ctypes.byref(wintypes.RECT(left, corner.y, right, far.y)), False)

        def read_bars(say_failures=False):
            """Reads the Media Organizer's and the scan's bars into draw; returns the names of the bars that moved since the last read."""
            before = {"organizer_fraction": draw.get("organizer_fraction"), "scan_fraction": draw.get("scan_fraction")}
            # WARNING: returns {bar name: its value before} for each bar that moved, so repaint_bars knows where the bar ended.
            for key, read, words in (("organizer_fraction", self.organizer_fraction, "the Media Organizer's load bar could not be read; its label is drawn plain"),
                                     ("scan_fraction", self.scan_fraction, "the scan load bar could not be read; the title line is drawn plain")):
                value = None
                if read:
                    try:
                        value = read()
                    except Exception:
                        if say_failures:
                            log.warning("[SERVER TRAY] " + words, exc_info=True)
                draw[key] = value
            return {k: v for k, v in before.items() if draw.get(k) != v}

        def window_proc(hwnd, msg, wparam, lparam):
            try:
                if msg == WM_TIMER and wparam == TRAY_BAR_TIMER_ID:
                    moved = read_bars()
                    if moved:
                        repaint_bars(hwnd, moved)
                    return 0
                if msg == WM_APP_TRAY:
                    mouse = lparam & 0xFFFF
                    if mouse in (WM_RBUTTONUP, WM_CONTEXTMENU):
                        show_menu(hwnd)
                    elif mouse == WM_LBUTTONDBLCLK and self.on_open_app:
                        _note_tray_press("a double click on the icon (Open Retro TV Emulator)")
                        self.on_open_app()
                    return 0
                if msg == WM_MEASUREITEM and draw["font"]:
                    measure_row(hwnd, ctypes.cast(lparam, ctypes.POINTER(MEASUREITEMSTRUCT)).contents)
                    return 1
                if msg == WM_DRAWITEM and draw["font"]:
                    draw_row(ctypes.cast(lparam, ctypes.POINTER(DRAWITEMSTRUCT)).contents)
                    return 1
                if msg == taskbar_created:
                    add_icon(hwnd)
                    return 0
                if msg == WM_APP_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    delete_icon(hwnd)
                    user32.PostQuitMessage(0)
                    return 0
            except Exception:
                log.exception("[SERVER TRAY] a tray message failed")
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        proc = WNDPROC(window_proc)
        instance = kernel32.GetModuleHandleW(None)
        class_name = "RetroTVServerTray"
        window_class = WNDCLASSW()
        window_class.lpfnWndProc = proc
        window_class.hInstance = instance
        window_class.lpszClassName = class_name
        if not user32.RegisterClassW(ctypes.byref(window_class)):
            log.warning("[SERVER TRAY] could not register the tray window: error %s", ctypes.get_last_error())
            return
        hwnd = user32.CreateWindowExW(0, class_name, self.title, 0, 0, 0, 0, 0, None, None, instance, None)
        if not hwnd:
            log.warning("[SERVER TRAY] could not make the tray window: error %s", ctypes.get_last_error())
            return
        if not add_icon(hwnd):
            log.warning("[SERVER TRAY] Windows would not add the tray icon: error %s", ctypes.get_last_error())
            user32.DestroyWindow(hwnd)
            return
        self._hwnd = hwnd
        self.available = True
        self._ready.set()
        log.info("[SERVER TRAY] tray icon added")
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        user32.UnregisterClassW(class_name, instance)

    def _load_icon(self, user32, shell32, wintypes):
        """The Retro TV icon file when it is there, else the program's own icon, else Windows' plain one."""
        width, height = user32.GetSystemMetrics(SM_CXSMICON), user32.GetSystemMetrics(SM_CYSMICON)
        for path in self.icon_paths:
            if os.path.isfile(path):
                handle = user32.LoadImageW(None, path, IMAGE_ICON, width, height, LR_LOADFROMFILE)
                if handle:
                    return handle
                log.warning("[SERVER TRAY] could not read the icon file %s", path)
        small = wintypes.HICON()
        if shell32.ExtractIconExW(sys.executable, 0, None, ctypes.byref(small), 1) and small:
            return small
        return user32.LoadIconW(None, IDI_APPLICATION)


# ============================================================================
# SECTION: Exports
# ============================================================================
__all__ = ["ServerTray", "icon_candidates", "menu_theme_colors"]
