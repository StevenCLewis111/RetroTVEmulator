"""What Windows keeps when a window's taskbar button is pinned: the command the pin starts, the icon file it shows, its name and its taskbar name (System.AppUserModel.Relaunch* and ID)."""

import ctypes


def set_pin_properties(hwnd, command, icon_ico, title, taskbar_id):
    """Gives a window's taskbar button what Windows keeps when it is pinned: the command a pin starts, the icon file it shows, its name and its taskbar name; False when Windows would not take them."""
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
        for pid, value in ((2, command), (3, icon_ico), (4, title), (5, taskbar_id)):
            text = ctypes.create_unicode_buffer(value)
            keep.append(text)
            pv = PROPVARIANT(31, 0, 0, 0, ctypes.cast(text, ctypes.c_void_p), None)
            ok = set_value(store, ctypes.byref(PROPERTYKEY(fmtid, pid)), ctypes.byref(pv)) == 0 and ok
        ok = commit(store) == 0 and ok
    finally:
        release(store)
    return ok
