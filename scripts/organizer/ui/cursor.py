"""
cursor.py: the mouse pointer: the Retro TV Emulator's own (assets/images/controls/Glossy_Chrome_Cursor_Arrow.png).

install(root) makes it into a Windows pointer file (cursor.cur beside the Organizer's settings, made again only when the
picture changes) and sets it on the main window; every part that doesn't choose its own pointer (the text bar in a box)
shows it. Windows only (a .cur file); anywhere else, or when the picture is missing, the normal arrow stays.
"""
import os, io, sys, struct, tkinter as tk

import config as _C
# WARNING: logs.failed: a failure carried past is written down once
import logs
# WARNING: owner 2026-12-10: "remove the media organizers cursor if its still in there, retro tv emulator uses the same one, just use that one": the pointer is made from the program's own picture; the Organizer keeps no pointer picture of its own (the column edge's double arrow, resize.cur, stays: the program has none).
EMULATOR_PICTURE = ("images", "controls", "Glossy_Chrome_Cursor_Arrow.png")
SIZES = (32, 48)
FILE = _C.path("cursor.cur")

def emulator_control_picture(name):
    """one of the program's own pictures in assets/images/controls, or "" when the Organizer was not opened from a program that has it"""
    project = os.environ.get("RTVE_PROJECT", "") or (_C.get("retro_tv.project") or "")
    if not project: return ""
    try:
        import media
        main = media.main_dir_for_base(project)
    except Exception as _failed:
        logs.failed("cursor.emulator_control_picture", _failed)
        main = os.path.join(project, "assets")
    p = os.path.join(main, "images", "controls", name)
    return p if os.path.isfile(p) else ""

def emulator_picture():
    """the program's pointer picture, or "" when the Organizer was not opened from a program that has it"""
    return emulator_control_picture(EMULATOR_PICTURE[-1])

def _tip(img):
    """the arrow's tip: the first solid point from the top left, as the program finds it"""
    a = img.getchannel("A"); w, h = img.size; px = a.load(); best = None; tip = (0, 0)
    for y in range(h):
        for x in range(w):
            if px[x, y] > 128 and (best is None or x + y < best): best, tip = x + y, (x, y)
    return tip

def build(picture, dst):
    """writes a Windows pointer file at dst from the picture: one square PNG for each of SIZES, the arrow's height filling it, at its top left"""
    from PIL import Image
    src = Image.open(picture).convert("RGBA")
    src = src.crop(src.getbbox() or (0, 0) + src.size)
    entries = []
    for size in SIZES:
        scale = size / max(src.size)
        arrow = src.resize((max(1, round(src.width * scale)), max(1, round(src.height * scale))), Image.LANCZOS)
        sq = Image.new("RGBA", (size, size), (0, 0, 0, 0)); sq.paste(arrow, (0, 0))
        buf = io.BytesIO(); sq.save(buf, "PNG")
        entries.append((size, _tip(sq), buf.getvalue()))
    head = struct.pack("<HHH", 0, 2, len(entries))
    offset = 6 + 16 * len(entries); dirs = b""; data = b""
    for size, (hx, hy), png in entries:
        dirs += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, hx, hy, len(png), offset + len(data)); data += png
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    tmp = dst + ".tmp"
    with open(tmp, "wb") as fh: fh.write(head + dirs + data)
    os.replace(tmp, dst)
    return dst

def pointer_file():
    """the pointer file made from the program's picture (made again when the picture is newer), or "" """
    pic = emulator_picture()
    if not pic: return ""
    try:
        if not os.path.exists(FILE) or os.path.getmtime(FILE) < os.path.getmtime(pic): build(pic, FILE)
        return FILE
    except Exception as _failed: logs.failed("cursor.pointer_file", _failed); return ""

def _spec(path):
    """the '@file' form Tk wants: forward slashes, and the 8.3 name so a space in the folder can't break it"""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(520)
        if ctypes.windll.kernel32.GetShortPathNameW(path, buf, 520): path = buf.value
    except Exception as _failed: logs.failed("cursor._spec", _failed)
    return "@" + path.replace("\\", "/")

RESIZE_FILE = _C.bundled("ui", "assets", "resize.cur")

def resize():
    """the side-to-side pointer for dragging a column's edge: the glossy chrome double arrow (Windows), else the system one"""
    if sys.platform == "win32" and os.path.exists(RESIZE_FILE): return _spec(RESIZE_FILE)
    return "sb_h_double_arrow"

def install(root):
    if sys.platform != "win32": return False
    f = pointer_file()
    if not f: return False
    try: root.configure(cursor=_spec(f)); return True
    except tk.TclError:
        # WARNING: the normal end: the window or the part of it is already closed.
        return False
