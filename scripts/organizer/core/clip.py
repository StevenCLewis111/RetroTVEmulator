"""
clip.py: your clipboard stays yours.

    keep(root)        when she starts or her window comes up, whatever text you'd copied is still there afterwards (if it
                      was emptied in the meantime, it's put back)
    durable(root)     text you copy *from* her window goes straight onto the Windows clipboard, so it survives her closing
                      or restarting for an update (Tk only promises the text to Windows and loses it when it exits)

Windows only (through the Windows clipboard functions); elsewhere these do nothing.
"""
import sys, time, logging
import logs                                   # (logs.failed: a failure carried past is written down once)

log = logging.getLogger("scarlett.clip")
CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002

def _api():
    if sys.platform != "win32": return None
    import ctypes
    from ctypes import wintypes
    u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    u.OpenClipboard.argtypes = [wintypes.HWND]; u.OpenClipboard.restype = wintypes.BOOL
    u.GetClipboardData.argtypes = [wintypes.UINT]; u.GetClipboardData.restype = wintypes.HANDLE
    u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]; u.SetClipboardData.restype = wintypes.HANDLE
    u.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]; u.IsClipboardFormatAvailable.restype = wintypes.BOOL
    u.CountClipboardFormats.restype = ctypes.c_int
    k.GlobalLock.argtypes = [wintypes.HGLOBAL]; k.GlobalLock.restype = wintypes.LPVOID
    k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]; k.GlobalAlloc.restype = wintypes.HGLOBAL
    return ctypes, u, k

def _open(u):
    for _ in range(10):                                  # another program may have it open for a moment
        if u.OpenClipboard(None): return True
        time.sleep(0.03)
    return False

def get_text():
    """the clipboard's text, '' when it holds none, None when it can't be read"""
    a = _api()
    if not a: return None
    ctypes, u, k = a
    if not _open(u): return None
    try:
        if not u.IsClipboardFormatAvailable(CF_UNICODETEXT): return ""
        h = u.GetClipboardData(CF_UNICODETEXT)
        if not h: return ""
        p = k.GlobalLock(h)
        try: return ctypes.wstring_at(p) if p else ""
        finally: k.GlobalUnlock(h)
    finally: u.CloseClipboard()

def is_empty():
    a = _api()
    if not a: return False
    ctypes, u, k = a
    if not _open(u): return False
    try: return u.CountClipboardFormats() == 0
    finally: u.CloseClipboard()

def set_text(text):
    a = _api()
    if not a or text is None: return False
    ctypes, u, k = a
    data = (str(text) + "\0").encode("utf-16-le")
    if not _open(u): return False
    try:
        u.EmptyClipboard()
        h = k.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h: return False
        p = k.GlobalLock(h); ctypes.memmove(p, data, len(data)); k.GlobalUnlock(h)
        return bool(u.SetClipboardData(CF_UNICODETEXT, h))      # Windows owns it now: it outlives her
    finally: u.CloseClipboard()

def keep(root):
    """remember what you'd copied, and put it back if her window coming up emptied it"""
    try: before = get_text()
    except Exception as _failed: logs.failed("clip.keep", _failed); return
    if not before: return
    def check():
        try:
            if is_empty() or get_text() == "":
                set_text(before); log.info("put your copied text back on the clipboard")
        except Exception as _failed: logs.failed("clip.check", _failed)
    for ms in (400, 1500, 4000): root.after(ms, check)

def durable(root):
    """after a copy in her window (Ctrl+C, Cut, right-click Copy), hand the text to Windows for good"""
    if sys.platform != "win32": return
    def after_copy(e=None):
        def go():
            try: set_text(root.clipboard_get())
            except Exception as _failed: logs.failed("clip.go", _failed)
        root.after(30, go)
    for cls in ("Text", "Entry", "TEntry"):
        for ev in ("<<Copy>>", "<<Cut>>"): root.bind_class(cls, ev, after_copy, add="+")
    root.bind_all("<<ScarlettCopied>>", after_copy, add="+")
