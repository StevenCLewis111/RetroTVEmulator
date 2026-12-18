"""organizer_window.py: the Media Organizer in a window of its own, opened from the server tray without the program.

owner 2026-12-18: "tray open organizer button should not launch the app and open the menu bringing me to the organizer. it opens a windowed
version of it out of the app so you can use it without launching the app". The program file starts it with --organizer-window (as it starts the
server service with --server-service); the window draws the same Organizer menu the program does (organizer_menu.py), on the same design
pixels, scaled to the window, with Windows' own folder and file choosers in place of the program's File Explorer. Only one window is open at a
time: a second start brings the open one forward. Closing the window while Organizer work runs lets the work finish before the process ends.
"""
import json
import logging
import os
import sys
import threading
import time

import pygame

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
RAISE_LOOK_S = _gov.ORGANIZER_WINDOW_RAISE_LOOK_S if _gov is not None else 1.0
WORK_WAIT_LOOK_S = _gov.ORGANIZER_WINDOW_WORK_WAIT_LOOK_S if _gov is not None else 2.0

TITLE = "Retro TV Emulator - Media Organizer"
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
# SECTION: Windows' own folder and file choosers (the program's File Explorer is not here)
# ============================================================================


def _choose_folder(title):
    """A folder chosen in Windows' folder chooser, or None."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    ole32, shell32 = ctypes.windll.ole32, ctypes.windll.shell32
    ole32.CoInitialize(None)

    class BROWSEINFOW(ctypes.Structure):
        _fields_ = [("hwndOwner", wintypes.HWND), ("pidlRoot", ctypes.c_void_p), ("pszDisplayName", wintypes.LPWSTR), ("lpszTitle", wintypes.LPCWSTR),
                    ("ulFlags", wintypes.UINT), ("lpfn", ctypes.c_void_p), ("lParam", wintypes.LPARAM), ("iImage", ctypes.c_int)]
    name = ctypes.create_unicode_buffer(260)
    info = BROWSEINFOW(None, None, ctypes.cast(name, wintypes.LPWSTR), title, 0x0001 | 0x0040, None, 0, 0)
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    pidl = shell32.SHBrowseForFolderW(ctypes.byref(info))
    if not pidl:
        return None
    path = ctypes.create_unicode_buffer(1024)
    ok = shell32.SHGetPathFromIDListW(ctypes.c_void_p(pidl), path)
    ole32.CoTaskMemFree(ctypes.c_void_p(pidl))
    return path.value if ok and path.value else None


def _choose_file(title, exts):
    """A file chosen in Windows' file chooser (only the extensions in exts shown), or None."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class OPENFILENAMEW(ctypes.Structure):
        _fields_ = [("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND), ("hInstance", wintypes.HINSTANCE), ("lpstrFilter", wintypes.LPCWSTR),
                    ("lpstrCustomFilter", wintypes.LPWSTR), ("nMaxCustFilter", wintypes.DWORD), ("nFilterIndex", wintypes.DWORD), ("lpstrFile", wintypes.LPWSTR),
                    ("nMaxFile", wintypes.DWORD), ("lpstrFileTitle", wintypes.LPWSTR), ("nMaxFileTitle", wintypes.DWORD), ("lpstrInitialDir", wintypes.LPCWSTR),
                    ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD), ("nFileOffset", wintypes.WORD), ("nFileExtension", wintypes.WORD),
                    ("lpstrDefExt", wintypes.LPCWSTR), ("lCustData", wintypes.LPARAM), ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR),
                    ("pvReserved", ctypes.c_void_p), ("dwReserved", wintypes.DWORD), ("FlagsEx", wintypes.DWORD)]
    pattern = ";".join("*" + (e if e.startswith(".") else "." + e) for e in sorted(exts or ())) or "*.*"
    filt = ctypes.create_unicode_buffer("Pictures (%s)\0%s\0\0" % (pattern, pattern))
    buf = ctypes.create_unicode_buffer(1024)
    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.lpstrFilter = ctypes.cast(filt, wintypes.LPCWSTR)
    ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
    ofn.nMaxFile = 1024
    ofn.lpstrTitle = title
    ofn.Flags = 0x00001000 | 0x00000800 | 0x00080000
    return buf.value if ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)) and buf.value else None


def _pick_folder(title, on_done):
    """The menu's OPEN and ADD FOLDER: Windows' folder chooser, on its own thread so the window keeps drawing; the folder goes back as a list."""
    def run():
        try:
            folder = _choose_folder(title)
        except Exception as exc:
            log.warning("[ORGANIZER WINDOW] the folder chooser failed: %s", exc)
            folder = None
        M.post(lambda: on_done([folder] if folder else []))
    threading.Thread(target=run, daemon=True, name="OrganizerFolderChooser").start()


def _pick_file(title, exts, on_done):
    """The menu's CHANGE: Windows' file chooser on its own thread; the file goes back, or None."""
    def run():
        try:
            path = _choose_file(title, exts)
        except Exception as exc:
            log.warning("[ORGANIZER WINDOW] the file chooser failed: %s", exc)
            path = None
        M.post(lambda: on_done(path))
    threading.Thread(target=run, daemon=True, name="OrganizerFileChooser").start()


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


def _window_loop(base_dir, raise_path):
    pygame.init()
    screen = pygame.display.set_mode((DESIGN_W, DESIGN_H), pygame.RESIZABLE)
    pygame.display.set_caption(TITLE)
    try:
        icon = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "images", "loading", "icon.png")
        if os.path.isfile(icon):
            pygame.display.set_icon(pygame.image.load(icon))
    except Exception as exc:
        log.info("[ORGANIZER WINDOW] the window's picture could not be set: %s", exc)
    closed = []
    M.set_hooks(pick_folder=_pick_folder, pick_file=_pick_file, closed=lambda: closed.append(True))
    if not M.open("Organize", base_dir, _Settings(base_dir)):
        log.warning("[ORGANIZER WINDOW] the Organizer could not start, so the window closes")
        return 1
    log.info("[ORGANIZER WINDOW] opened for %s", base_dir)
    design = pygame.Surface((DESIGN_W, DESIGN_H))
    clock = pygame.time.Clock()
    raise_seen = os.path.getmtime(raise_path) if os.path.exists(raise_path) else 0.0
    raise_looked = 0.0
    while not closed:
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
                M.handle_event(event, pos)
        if closed:
            break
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
        if (win_w, win_h) == (DESIGN_W, DESIGN_H):
            screen.blit(design, (0, 0))
        else:
            screen.blit(pygame.transform.smoothscale(design, (win_w, win_h)), (0, 0))
        pygame.display.flip()
        clock.tick(FPS)
    pygame.display.quit()
    log.info("[ORGANIZER WINDOW] closed")
    # WARNING: the Organizer's work carries on after its window closes, as it does after the program's menu closes; this process ends when the work is done.
    engine = M.engine()
    while engine.busy():
        time.sleep(WORK_WAIT_LOOK_S)
    log.info("[ORGANIZER WINDOW] its work is done; the process ends")
    return 0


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
        logging.basicConfig(level=logging.INFO, filename=os.path.join(_temp_dir(base_dir), LOG_NAME), filemode="w",
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    except OSError as exc:
        log.warning("[ORGANIZER WINDOW] its log could not be opened: %s", exc)
    return run(base_dir)
