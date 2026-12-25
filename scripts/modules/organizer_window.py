"""organizer_window.py: the Media Organizer in a window of its own, opened from the server tray without the program.

owner 2026-12-18: "tray open organizer button should not launch the app and open the menu bringing me to the organizer. it opens a windowed
version of it out of the app so you can use it without launching the app". The program file starts it with --organizer-window (as it starts the
server service with --server-service); the window draws the same Organizer menu the program does (organizer_menu.py), on the same design
pixels, scaled to the window, with Windows' own folder and file choosers in place of the program's File Explorer. Only one window is open at a
time: a second start brings the open one forward. Closing the window while Organizer work runs lets the work finish before the process ends.
"""
import ctypes
import json
import logging
import os
import subprocess
import sys
import time

import pygame

import buffer_wheel
import organizer_explorer
import organizer_menu as M

log = logging.getLogger("retro_tv.organizer_window")

try:
    import performance_governor as _gov
except Exception as _gov_error:
    _gov = None
    log.warning("[ORGANIZER WINDOW] performance_governor could not be imported (%s); the fallback numbers are used", _gov_error)

# WARNING: the fallback numbers below must match the ORGANIZER_WINDOW_* values in performance_governor.py; they are used only when that module fails to import.
DESIGN_W = _gov.ORGANIZER_WINDOW_DESIGN_W if _gov is not None else 1280
DESIGN_H = _gov.ORGANIZER_WINDOW_DESIGN_H if _gov is not None else 720
FPS = _gov.ORGANIZER_WINDOW_FPS if _gov is not None else 30
IDLE_AFTER_S = _gov.ORGANIZER_WINDOW_IDLE_AFTER_S if _gov is not None else 3.0
IDLE_FPS = _gov.ORGANIZER_WINDOW_IDLE_FPS if _gov is not None else 8
RAISE_LOOK_S = _gov.ORGANIZER_WINDOW_RAISE_LOOK_S if _gov is not None else 1.0
WORK_WAIT_LOOK_S = _gov.ORGANIZER_WINDOW_WORK_WAIT_LOOK_S if _gov is not None else 2.0
HIDDEN_LOOK_S = _gov.ORGANIZER_WINDOW_HIDDEN_LOOK_S if _gov is not None else 0.25
TRAY_LOOK_S = _gov.ORGANIZER_WINDOW_TRAY_LOOK_S if _gov is not None else 10.0
WARM_AFTER_S = _gov.ORGANIZER_WINDOW_WARM_AFTER_S if _gov is not None else 3.0

EXPLORER_MARGIN = _gov.ORGANIZER_WINDOW_EXPLORER_MARGIN_PX if _gov is not None else 12
# WARNING: the fallback numbers below must match MOUSE_CURSOR_HEIGHT_PX and MOUSE_DIVIDER_CURSOR_PX in performance_governor.py; they are used only when that module fails to import.
POINTER_PX = _gov.MOUSE_CURSOR_HEIGHT_PX if _gov is not None else 32
DIVIDER_POINTER_PX = _gov.MOUSE_DIVIDER_CURSOR_PX if _gov is not None else 26
POINTER_FILE = "Glossy_Chrome_Cursor_Arrow.png"
DIVIDER_POINTER_FILE = "Glossy_Chrome_Divider_Arrow.png"
TITLE = "Retro TV Emulator - Media Organizer"
TASKBAR_ID = "retro.tv.emulator.organizer"
ICON_NAME = "organizer_icon.png"
PID_NAME = "organizer_window.pid"
RAISE_NAME = "organizer_window.raise"
LOG_NAME = "organizer_window_log.txt"


class _Settings:
    """The program's saved settings the menu reads (its theme colours and Menu Transparency), from retro_config.json."""

    def __init__(self, base_dir):
        self.config = {}
        try:
            with open(os.path.join(base_dir, "retro_config.json"), encoding="utf-8") as fh:
                self.config = dict(json.load(fh).get("config") or {})
        except FileNotFoundError:
            # WARNING: the normal end: a program never set up keeps the default theme.
            self.config = {}
        except (OSError, ValueError) as exc:
            log.warning("[ORGANIZER WINDOW] the program's settings could not be read, so the default theme is used: %s", exc)


def _temp_dir(base_dir):
    folder = os.path.join(base_dir, "logs", "temp")
    os.makedirs(folder, exist_ok=True)
    return folder


def _log_dir(base_dir):
    """logs/app, where the program's own logs are (owner 2026-12-24: the app logs and the server logs in their own folders)."""
    try:
        import performance_governor as _gov
        name = _gov.LOGS_APP_FOLDER
    except Exception as gov_error:
        # WARNING: the fallback name must match LOGS_APP_FOLDER in performance_governor.py.
        log.warning("[ORGANIZER WINDOW] performance_governor did not load, so the logs folder name falls back to app: %s", gov_error)
        name = "app"
    folder = os.path.join(base_dir, "logs", name)
    os.makedirs(folder, exist_ok=True)
    return folder


def _pid_alive(pid):
    try:
        return M.engine()._pid_alive(pid)
    except Exception as exc:
        log.info("[ORGANIZER WINDOW] whether process %s runs could not be read: %s", pid, exc)
        return False


def already_open(base_dir):
    """The process number of an Organizer window already open, or 0."""
    try:
        with open(os.path.join(_temp_dir(base_dir), PID_NAME), encoding="ascii") as fh:
            pid = int((fh.read() or "0").strip() or 0)
    except FileNotFoundError:
        # WARNING: the normal end: no window was opened yet.
        return 0
    except (OSError, ValueError) as exc:
        log.info("[ORGANIZER WINDOW] the open window's record could not be read: %s", exc)
        return 0
    return pid if pid and pid != os.getpid() and _pid_alive(pid) else 0


def ask_to_come_forward(base_dir):
    """Asks the open Organizer window to come to the front (it looks for this every RAISE_LOOK_S)."""
    try:
        with open(os.path.join(_temp_dir(base_dir), RAISE_NAME), "w", encoding="ascii") as fh:
            fh.write(str(time.time()))
    except OSError as exc:
        log.warning("[ORGANIZER WINDOW] the open window could not be asked to come forward: %s", exc)


# ============================================================================
# SECTION: The File Explorer (OPEN, ADD FOLDER and CHANGE)
# ============================================================================


# WARNING: owner 2026-12-18 ("the file explorer that opens in the organizer should be the same file explorer we use in the app. its not"): the window's OPEN, ADD FOLDER and CHANGE open organizer_explorer, the copy of the program's File Explorer, over the window, not Windows' own chooser.
_explorer = {"open": None, "config": {}, "config_path": None}


def _pick_folder(title, on_done):
    """The menu's OPEN and ADD FOLDER: the File Explorer picks folders (ADD SELECTED keeps each one, DONE hands them all back as a list)."""
    _explorer["open"] = organizer_explorer.Explorer(title, "folder", None, on_done, _explorer["config"], _explorer["config_path"])


def _pick_file(title, exts, on_done):
    """The menu's CHANGE: the File Explorer picks one file of exts (DONE hands it back, or None)."""
    _explorer["open"] = organizer_explorer.Explorer(title, "file", exts, on_done, _explorer["config"], _explorer["config_path"])


def _explorer_shown():
    """The File Explorer over the window, or None once it closed."""
    ex = _explorer["open"]
    if ex is not None and not ex.open:
        _explorer["open"] = ex = None
    return ex


# ============================================================================
# SECTION: The window
# ============================================================================


def _come_forward():
    """Brings the window to the front (restored if it was minimized)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        hwnd = pygame.display.get_wm_info().get("window")
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 9)
            ctypes.windll.user32.SetForegroundWindow(hwnd)
    except Exception as exc:
        log.info("[ORGANIZER WINDOW] the window could not be brought forward: %s", exc)


def _tray_running(base_dir):
    """True while the tray (the server service) runs for this install: its record in logs names a program that is running."""
    try:
        with open(os.path.join(base_dir, "logs", ".retro_tv_server_service.pid"), "r", encoding="ascii") as fh:
            pid = int((fh.read() or "0").strip().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    try:
        import psutil
        return pid > 0 and psutil.pid_exists(pid)
    except Exception as exc:
        log.info("[ORGANIZER WINDOW] whether the tray runs could not be told: %s", exc)
        return False


def _show_window(shown):
    """Hides the window (it leaves the taskbar) or shows it again; False when it cannot be done here."""
    if os.name != "nt":
        return False
    try:
        hwnd = pygame.display.get_wm_info().get("window")
        if not hwnd:
            return False
        ctypes.windll.user32.ShowWindow(hwnd, 5 if shown else 0)
        return True
    except Exception as exc:
        log.info("[ORGANIZER WINDOW] the window could not be %s: %s", "shown" if shown else "hidden", exc)
        return False


def _where_it_was():
    """The tab and page the Organizer shows now, to open on again: Organize, or the Scrapers part."""
    if M._menu.get("tab") == "Organize":
        return "Organize"
    return getattr(M._menu.get("pages", {}).get("Scrapers"), "part", None) or "Games"


def run(base_dir):
    """Opens the Organizer window for the program at base_dir and runs it until it is closed and its work is done. Returns the exit code."""
    if already_open(base_dir):
        ask_to_come_forward(base_dir)
        log.info("[ORGANIZER WINDOW] a window is open already; it was asked to come forward")
        return 0
    temp = _temp_dir(base_dir)
    pid_path, raise_path = os.path.join(temp, PID_NAME), os.path.join(temp, RAISE_NAME)
    with open(pid_path, "w", encoding="ascii") as fh:
        fh.write(str(os.getpid()))
    try:
        return _window_loop(base_dir, raise_path)
    finally:
        try:
            os.remove(pid_path)
        except OSError as exc:
            log.info("[ORGANIZER WINDOW] its record could not be removed: %s", exc)


def _relaunch_command(base_dir):
    """The command a pinned taskbar button runs to open this window again: the program's exe with --organizer-window (a built copy), or pythonw with the program's script (a source copy)."""
    if getattr(sys, "frozen", False):
        parts = [sys.executable, "--organizer-window", "--base-dir", base_dir]
    else:
        exe = sys.executable
        if os.path.basename(exe).lower() == "python.exe" and os.path.isfile(os.path.join(os.path.dirname(exe), "pythonw.exe")):
            exe = os.path.join(os.path.dirname(exe), "pythonw.exe")
        parts = [exe, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "retro_tv_emulator.py"), "--organizer-window", "--base-dir", base_dir]
    return subprocess.list2cmdline(parts)


def _pin_as_organizer(hwnd, base_dir, icon_ico):
    """Gives the window's taskbar button what Windows keeps when it is pinned: the Organizer's own taskbar name, the command that opens the Organizer window, its name and its icon; False when Windows would not take them."""
    # WARNING: owner 2026-12-20 ("if i try to pin it to the taskbar, it become the retro tv emulator icon and if you click it, it launches the app, not the organizer. pinning it should allow you to open it like you used the tray and keep its icon"): a pin keeps the exe and its icon unless the window names its own relaunch command and icon (System.AppUserModel.RelaunchCommand and its friends).
    import ctypes.wintypes as wt

    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort), ("p", ctypes.c_void_p), ("pad", ctypes.c_void_p)]

    def guid(text):
        h = text.replace("-", "")
        return GUID(int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16), (ctypes.c_ubyte * 8)(*bytes.fromhex(h[16:32])))
    store = ctypes.c_void_p()
    iid = guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")
    if ctypes.windll.shell32.SHGetPropertyStoreForWindow(wt.HWND(hwnd), ctypes.byref(iid), ctypes.byref(store)) != 0 or not store:
        return False
    vtbl = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    set_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(vtbl[6])
    commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[7])
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    fmtid = guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3")
    keep = []
    ok = True
    try:
        for pid, value in ((2, _relaunch_command(base_dir)), (3, icon_ico), (4, TITLE), (5, TASKBAR_ID)):
            text = ctypes.create_unicode_buffer(value)
            keep.append(text)
            pv = PROPVARIANT(31, 0, 0, 0, ctypes.cast(text, ctypes.c_void_p), None)
            ok = set_value(store, ctypes.byref(PROPERTYKEY(fmtid, pid)), ctypes.byref(pv)) == 0 and ok
        ok = commit(store) == 0 and ok
    finally:
        release(store)
    return ok


def _window_loop(base_dir, raise_path):
    # WARNING: owner 2026-12-19 ("if retro tv emulator and the exteranal oranizer are open together they have different icons"): the window is the program's own exe, so Windows grouped it under the program's taskbar button and icon; it takes its own taskbar name before its window is made, and its own picture.
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(TASKBAR_ID)
        except (OSError, AttributeError) as exc:
            log.info("[ORGANIZER WINDOW] the taskbar name could not be set: %s", exc)
    pygame.init()
    icon = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "images", "loading", ICON_NAME)
    try:
        pygame.display.set_icon(pygame.image.load(icon))
    except (pygame.error, OSError) as exc:
        log.info("[ORGANIZER WINDOW] the window's picture could not be set from %s: %s", icon, exc)
    screen = pygame.display.set_mode((DESIGN_W, DESIGN_H), pygame.RESIZABLE)
    pygame.display.set_caption(TITLE)
    if sys.platform == "win32":
        try:
            ico = os.path.splitext(icon)[0] + ".ico"
            if not _pin_as_organizer(pygame.display.get_wm_info()["window"], base_dir, ico):
                log.info("[ORGANIZER WINDOW] Windows did not take the pin's command and icon; a pinned button opens the program")
        except Exception as exc:
            log.info("[ORGANIZER WINDOW] the pin's command and icon could not be set: %s", exc)
    closed = []
    settings = _Settings(base_dir)
    _explorer.update(open=None, config=settings.config, config_path=os.path.join(base_dir, "retro_config.json"))
    # WARNING: owner 2026-12-18 ("wheel is for buffering image choices ... just video buffering in the right box"): the window had no wheel, so a title's picture choices loaded with only the load bar moving; the Scrapers page is the only part that draws it.
    assets = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets")
    M.set_hooks(pick_folder=_pick_folder, pick_file=_pick_file, wheel_frames=lambda height, colour: buffer_wheel.frames(assets, height, colour),
                closed=lambda: closed.append(True))
    if not M.open("Organize", base_dir, settings):
        log.warning("[ORGANIZER WINDOW] the Organizer could not start, so the window closes")
        return 1
    log.info("[ORGANIZER WINDOW] opened for %s", base_dir)
    design = pygame.Surface((DESIGN_W, DESIGN_H))
    clock = pygame.time.Clock()
    raise_seen = os.path.getmtime(raise_path) if os.path.exists(raise_path) else 0.0
    raise_looked = 0.0
    last_input = time.monotonic()
    warm_at = time.monotonic() + WARM_AFTER_S
    while True:
        if warm_at is not None and time.monotonic() >= warm_at:
            # WARNING: owner 2026-12-20 ("you need to cache existing known game, video, music images ... in the background and hang on to them"): a few seconds after the window opens, every Scrapers tab's list and covers are made ready behind it.
            warm_at = None
            try:
                M._page("Scrapers").warm_all()
            except Exception as exc:
                M._carried("organizer_window: making the Scrapers tabs ready", exc)
        if closed:
            # WARNING: owner 2026-12-20 ("you need to cache existing known game, video, music images in the tray in the background and hang on to them" ... "needs to not have to try and load every time i change a page or open the organizer that technically already open just in the background"): while the tray runs, closing hides the window and keeps this process with its lists and pictures; opening it from the tray shows it again at once, where it was.
            if not _tray_running(base_dir) or not _show_window(False):
                break
            where = _where_it_was()
            log.info("[ORGANIZER WINDOW] closed: hidden and kept in the background with its lists and pictures (it opens again on %s)", where)
            came_back = _wait_hidden(base_dir, raise_path, raise_seen)
            if came_back is None:
                break
            raise_seen = came_back
            closed.clear()
            _show_window(True)
            _come_forward()
            if not M._menu.get("open") and not M.open(where, base_dir, settings):
                break
            log.info("[ORGANIZER WINDOW] shown again from the background on %s", where)
            last_input = time.monotonic()
            continue
        win_w, win_h = screen.get_size()
        fx, fy = win_w / float(DESIGN_W), win_h / float(DESIGN_H)
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                M.close()
                closed.append(True)
                break
            if event.type == pygame.VIDEORESIZE:
                screen = pygame.display.set_mode((max(640, event.w), max(360, event.h)), pygame.RESIZABLE)
                continue
            pos = None
            if hasattr(event, "pos"):
                pos = (int(event.pos[0] / fx), int(event.pos[1] / fy))
            elif event.type == pygame.MOUSEWHEEL:
                mx, my = pygame.mouse.get_pos()
                pos = (int(mx / fx), int(my / fy))
            if event.type in (pygame.KEYDOWN, pygame.KEYUP, pygame.TEXTINPUT, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION, pygame.MOUSEWHEEL):
                last_input = time.monotonic()
                explorer = _explorer_shown()
                if explorer is not None:
                    # WARNING: while the File Explorer is up it takes every key and click, as the program's does over its menus.
                    explorer.handle(event, pos)
                else:
                    M.handle_event(event, pos)
        if closed:
            continue
        if time.monotonic() - raise_looked >= RAISE_LOOK_S:
            raise_looked = time.monotonic()
            try:
                stamp = os.path.getmtime(raise_path)
            except FileNotFoundError:
                stamp = 0.0
            if stamp > raise_seen:
                raise_seen = stamp
                _come_forward()
        M.tick()
        design.fill((0, 0, 0))
        M.render(design, (0, 0, DESIGN_W, DESIGN_H))
        explorer = _explorer_shown()
        if explorer is not None:
            mx, my = pygame.mouse.get_pos()
            explorer.draw(design, (EXPLORER_MARGIN, EXPLORER_MARGIN, DESIGN_W - 2 * EXPLORER_MARGIN, DESIGN_H - 2 * EXPLORER_MARGIN), (int(mx / fx), int(my / fy)))
        if (win_w, win_h) == (DESIGN_W, DESIGN_H):
            screen.blit(design, (0, 0))
        else:
            screen.blit(pygame.transform.smoothscale(design, (win_w, win_h)), (0, 0))
        pygame.display.flip()
        try:
            _show_pointer(os.path.join(assets, "images", "controls"), M.divider_pointer_wanted() and not _explorer_shown())
        except Exception as exc:
            M._carried("organizer_window._show_pointer", exc)
        clock.tick(FPS if time.monotonic() - last_input < IDLE_AFTER_S else IDLE_FPS)
    pygame.display.quit()
    log.info("[ORGANIZER WINDOW] closed")
    # WARNING: the Organizer's work carries on after its window closes, as it does after the program's menu closes; this process ends when the work is done.
    engine = M.engine()
    while engine.busy():
        time.sleep(WORK_WAIT_LOOK_S)
    log.info("[ORGANIZER WINDOW] its work is done; the process ends")
    return 0


def _wait_hidden(base_dir, raise_path, raise_seen):
    """While the window is hidden: the Organizer's own work goes on (its answers are taken in), and it waits to be asked to come back (the stamp of that ask), or None when the tray has ended and so must this process."""
    tray_looked = time.monotonic()
    while True:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                log.info("[ORGANIZER WINDOW] asked to close while hidden; the process ends")
                return None
        try:
            stamp = os.path.getmtime(raise_path)
        except FileNotFoundError:
            stamp = 0.0
        if stamp > raise_seen:
            return stamp
        if time.monotonic() - tray_looked >= TRAY_LOOK_S:
            tray_looked = time.monotonic()
            if not _tray_running(base_dir):
                log.info("[ORGANIZER WINDOW] the tray has ended; the hidden window ends too")
                return None
        try:
            M.tick()
        except Exception as exc:
            M._carried("organizer_window: the hidden window's work", exc)
        time.sleep(HIDDEN_LOOK_S)


_pointers = {"arrow": None, "divider": None, "shown": None}


def _pointer_made(controls, name, height, centred):
    """A pointer from the program's picture controls/<name>, `height` pixels high, pointing at its tip (centred: its middle); False when it cannot be made."""
    path = os.path.join(controls, name)
    try:
        raw = pygame.image.load(path).convert_alpha()
        crop = raw.get_bounding_rect()
        if crop.w and crop.h:
            raw = raw.subsurface(crop).copy()
        height = max(8, int(height))
        pic = pygame.transform.smoothscale(raw, (max(1, round(raw.get_width() * height / raw.get_height())), height))
        if centred:
            return pygame.cursors.Cursor((pic.get_width() // 2, pic.get_height() // 2), pic)
        tip, best = (0, 0), None
        for y in range(pic.get_height()):
            for x in range(pic.get_width()):
                if pic.get_at((x, y))[3] > 128 and (best is None or x + y < best):
                    best, tip = x + y, (x, y)
        return pygame.cursors.Cursor(tip, pic)
    except (pygame.error, OSError, ValueError) as exc:
        log.warning("[ORGANIZER WINDOW] the pointer picture %s could not be used (%s); the system pointer is used", path, exc)
        return False


def _show_pointer(controls, on_divider):
    """The program's pointer in the window, its double arrow while the pointer is on a column divider or one is dragged."""
    # WARNING: owner 2026-12-19 ("why is my organizer not using this icon to move the file explorer columns side to side? make that happen. in windowed version and in app menu version"): the window showed the system pointer everywhere.
    key = "divider" if on_divider else "arrow"
    if _pointers[key] is None:
        _pointers[key] = _pointer_made(controls, DIVIDER_POINTER_FILE if on_divider else POINTER_FILE, DIVIDER_POINTER_PX if on_divider else POINTER_PX, on_divider)
    if _pointers["shown"] == key:
        return
    _pointers["shown"] = key
    try:
        pygame.mouse.set_cursor(_pointers[key] if _pointers[key] else (pygame.SYSTEM_CURSOR_SIZEWE if on_divider else pygame.SYSTEM_CURSOR_ARROW))
    except pygame.error as exc:
        log.warning("[ORGANIZER WINDOW] the %s pointer could not be set: %s", key, exc)


def main(argv):
    """--organizer-window --base-dir <program folder>"""
    base_dir = None
    if "--base-dir" in argv:
        try:
            base_dir = argv[argv.index("--base-dir") + 1]
        except IndexError:
            base_dir = None
    base_dir = base_dir or os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else argv[0]))
    try:
        logging.basicConfig(level=logging.INFO, filename=os.path.join(_log_dir(base_dir), LOG_NAME), filemode="w",
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    except OSError as exc:
        log.warning("[ORGANIZER WINDOW] its log could not be opened: %s", exc)
    return run(base_dir)
