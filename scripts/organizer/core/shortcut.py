"""
shortcut.py: a "Retro TV Emulator Organizer" shortcut on the desktop, with its own icon (Windows).

This folder used to be Scarlett. If the desktop still has a "Scarlett" shortcut that starts THIS folder, it's replaced
by the Organizer's shortcut (a Scarlett shortcut that starts another folder, like a separate Scarlett, is left alone).
"""
import os, sys, subprocess, threading
import config as C, logs

log = logs.get(__name__)
NAME = "R.TV.E Media Organizer"
OLD_NAME = "Retro TV Emulator Organizer"

def _ps(cmd):
    return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=30,
                          creationflags=0x08000000).stdout.strip()

def ensure():
    if sys.platform != "win32" or C.FROZEN or C.get("organizer.shortcut_done_rtve"): return      # (the .exe is its own icon)
    try:
        desk = _ps("[Environment]::GetFolderPath('Desktop')")
        if not desk: return
        app = C.APP.rstrip("\\/")
        old = os.path.join(desk, "Scarlett.lnk")
        if os.path.exists(old):
            target = _ps(f"(New-Object -ComObject WScript.Shell).CreateShortcut('{old}').Arguments")
            if os.path.normcase(app) in os.path.normcase(target.replace('"', "")): os.remove(old)
        older = os.path.join(desk, OLD_NAME + ".lnk")                                    # the shortcut under its old name: replaced
        if os.path.exists(older):
            target = _ps(f"(New-Object -ComObject WScript.Shell).CreateShortcut('{older}').Arguments")
            if os.path.normcase(app) in os.path.normcase(target.replace('"', "")): os.remove(older)
        lnk = os.path.join(desk, NAME + ".lnk")
        py = os.path.join(app, ".venv", "Scripts", "pythonw.exe")
        _ps(f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}'); $s.TargetPath='{py}'; "
            f"$s.Arguments='\"{os.path.join(app, 'main.py')}\"'; $s.WorkingDirectory='{app}'; "
            f"$s.IconLocation='{os.path.join(app, 'ui', 'assets', 'organizer.ico')}'; $s.Description='{NAME}'; $s.Save()")
        C.set("organizer.shortcut_done_rtve", True)
        log.info("desktop shortcut: %s", lnk)
    except Exception as e: log.info("desktop shortcut: %s", e)

def start(): threading.Thread(target=ensure, name="shortcut", daemon=True).start()
