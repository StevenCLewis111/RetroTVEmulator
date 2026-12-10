"""
cursor.py: the program's own mouse pointer (the glossy chrome arrow, ui/assets/cursor.cur).

install(root) sets it on the main window; every part that doesn't choose its own pointer (the hand on buttons, the
text bar in a box) shows it. Windows only (a .cur file); anywhere else the normal arrow stays.
"""
import os, sys, tkinter as tk

import config as _C
FILE = _C.bundled("ui", "assets", "cursor.cur")

def _spec(path):
    """the '@file' form Tk wants: forward slashes, and the 8.3 name so a space in the folder can't break it"""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(520)
        if ctypes.windll.kernel32.GetShortPathNameW(path, buf, 520): path = buf.value
    except Exception: pass
    return "@" + path.replace("\\", "/")

RESIZE_FILE = _C.bundled("ui", "assets", "resize.cur")

def resize():
    """the side-to-side pointer for dragging a column's edge: the glossy chrome double arrow (Windows), else the system one"""
    if sys.platform == "win32" and os.path.exists(RESIZE_FILE): return _spec(RESIZE_FILE)
    return "sb_h_double_arrow"

def install(root):
    if sys.platform != "win32" or not os.path.exists(FILE): return False
    try: root.configure(cursor=_spec(FILE)); return True
    except tk.TclError: return False
