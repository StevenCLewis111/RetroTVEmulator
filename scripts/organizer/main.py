"""
R.TV.E Media Organizer: renames, sorts and converts your videos and music the way the Retro TV Emulator expects.

    python main.py            the window
    python main.py --check    check the setup (settings, add-ons, window) and print what's wrong
    python main.py --selftest every part loads (used after an update; exit code 0 = fine)
    python main.py --debug    log everything (timings, lookups) to logs/assistant.log and the terminal
"""
import os, sys, time, argparse

HERE = os.path.dirname(os.path.abspath(__file__))
for sub in ("", "core", "ui"):
    p = os.path.join(HERE, sub)
    if p not in sys.path: sys.path.insert(0, p)

import config as C, logs

def check():
    """print a short health report; returns True when everything needed is there"""
    ok = True
    print(f"Settings      {C.SETTINGS_FILE}")
    print(f"Folders       {', '.join(C.allowed_folders())}")
    for mod, why in (("guessit", "reading movie and TV names"), ("mutagen", "music tags"), ("PIL", "cover art")):
        try: __import__(mod); print(f"Add-on        {mod}: yes ({why})")
        except ImportError: print(f"Add-on        {mod}: not installed ({why} off)")
    try: import tkinter; print("Window        tkinter: yes")
    except ImportError: print("Window        tkinter: MISSING (reinstall Python with Tcl/Tk ticked)"); ok = False
    return ok

def main(argv=None):
    a = argparse.ArgumentParser(description="R.TV.E Media Organizer")
    a.add_argument("--check", action="store_true"); a.add_argument("--debug", action="store_true")
    a.add_argument("--selftest", action="store_true")
    args = a.parse_args(argv)
    C.load(); debug = args.debug or C.get("debug"); logs.setup(debug)
    # WARNING: background work (scans, lookups) gives her window a turn more often
    import sys as _sys; _sys.setswitchinterval(0.001)
    log = logs.get("main"); log.info("starting (%s)", "check" if args.check else "window")
    if args.selftest: sys.exit(selftest())
    if args.check: sys.exit(0 if check() else 1)
    # WARNING: owner 2026-12-09: "it wont launch if removed from its app folder so ppl cant download my app just to steal my organizer, it has to launch from the tray"; the window opens only when the Retro TV Emulator's tray started it with a one-time key.
    why = launched_by_tray()
    if why is not True:
        log.warning("not opened: the Media Organizer opens only from the Retro TV Emulator's tray (Media Organizer): %s", why)
        sys.exit(2)
    log.info("started by the tray's key; settings in %s", C.APP)
    project = os.environ.get("RTVE_PROJECT", "")
    if project and os.path.normcase(os.path.normpath(C.get("retro_tv.project") or "")) != os.path.normcase(os.path.normpath(project)):
        C.set("retro_tv.project", project); C.set("retro_tv.ignore", False)
        log.info("the Retro TV Emulator it belongs to: %s", project)
    import instance
    log.info("claiming the one-copy port %s", __import__("app_info").PORT)
    # WARNING: after an update, wait for the old copy to close
    instance.claim(wait=bool(os.environ.pop("SCARLETT_RESTART", "")))
    log.info("opening the window")
    instance.crash_log()
    # WARNING: her own taskbar button and icon (not Python's)
    if os.name == "nt":
        try: import ctypes; ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(__import__("app_info").APP_ID)
        except Exception as _failed: logs.failed("main.main", _failed)
    try:
        import app_window; app_window.run()
    except Exception:
        start_failed()

def launched_by_tray():
    """True when the Retro TV Emulator's tray started this copy: the key it passed matches the one-time key file it wrote, which is used up here."""
    key = os.environ.pop("RTVE_ORGANIZER_KEY", "")
    if not C.EMBEDDED: return "it was not started inside the Retro TV Emulator (no RTVE_ORGANIZER_HOME)"
    if not key: return "no key was passed (RTVE_ORGANIZER_KEY)"
    key_file = C.path("launch.key")
    try:
        with open(key_file, encoding="ascii") as f: wanted = f.read().strip()
    except OSError as e:
        return "the key file %s could not be read: %s" % (key_file, e)
    try: os.remove(key_file)
    except OSError as e: logs.get("main").warning("the one-time launch key could not be removed (%s): %s", key_file, e)
    if not wanted or wanted != key: return "the key does not match %s (a second start used it already?)" % key_file
    return True

def start_failed():
    """the window couldn't start: keep the reason in logs/crash.log and say so"""
    import traceback, logging
    why = traceback.format_exc()
    logging.getLogger("scarlett.main").error("the window couldn't start:\n%s", why)
    try:
        os.makedirs(C.path("logs"), exist_ok=True)
        with open(C.path("logs", "crash.log"), "a", encoding="utf-8") as f: f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + why + "\n")
    except OSError as _caught:
        logs.failed("main.start_failed: os.makedirs(C.path('logs'), exist_ok=True)", _caught)
    last = why.strip().splitlines()[-1]
    # WARNING: started in the background: no box, the log and crash.log say it
    if os.environ.get("RTVE_ORGANIZER_HIDDEN", ""):
        sys.exit(1)
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk(); r.withdraw()
        messagebox.showerror("R.TV.E Media Organizer", f"The window couldn't open:\n\n{last}\n\nThe details are in logs\\crash.log.")
        r.destroy()
    except Exception as _failed: logs.failed("main.start_failed", _failed)
    sys.exit(1)

def missing_imports(root=None):
    """modules her code imports that aren't there (e.g. a page an update removed while an older window still uses it).
    Imports inside try/except ImportError are optional add-ons and don't count."""
    import ast
    root = root or os.path.dirname(os.path.abspath(__file__))
    own = {os.path.splitext(f)[0] for d in ("core", "ui", "tools", "") for f in os.listdir(os.path.join(root, d) or root)
           if f.endswith(".py")} | {"tools"}
    missing = []
    for d in ("core", "ui", "tools"):
        for f in sorted(os.listdir(os.path.join(root, d))):
            if not f.endswith(".py"): continue
            path = os.path.join(root, d, f)
            try: tree = ast.parse(open(path, encoding="utf-8").read())
            except SyntaxError as e: missing.append(f"{d}/{f}: can't be read ({e})"); continue
            optional = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Try) and any(isinstance(h.type, ast.Name) and h.type.id in ("ImportError", "ModuleNotFoundError", "Exception")
                                                     or isinstance(h.type, ast.Tuple) or h.type is None for h in node.handlers):
                    for sub in node.body:
                        for n in ast.walk(sub): optional.add(id(n))
            for node in ast.walk(tree):
                if id(node) in optional: continue
                names = []
                if isinstance(node, ast.Import): names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    names = [node.module] + ([f"{node.module}.{a.name}" for a in node.names] if node.module == "tools" else [])
                for n in names:
                    top = n.split(".")[0]
                    if n.startswith("tools."):
                        if not os.path.exists(os.path.join(root, "tools", n.split(".")[1] + ".py")): missing.append(f"{d}/{f} needs {n}")
                    elif top in _OWN_NAMES and top not in own: missing.append(f"{d}/{f} needs {top}.py")
    return missing

# WARNING: names that are Scarlett's own files (if one of these is imported but isn't there, the install is broken)
_OWN_NAMES = {"app_window", "config", "app_info", "instance", "jobs", "logs", "organize_page", "organize_page_old", "skin", "theme"}

def selftest():
    """after an update: does every part of the new version load, and is every file it uses there?"""
    import importlib
    bad = missing_imports()
    for mod in ("config", "logs", "app_info", "jobs"):
        try: importlib.import_module(mod)
        except Exception as e: bad.append(f"{mod}: {e}")
    for mod in ("tidy", "convert", "media", "organize", "lanes", "title_index"):
        try: importlib.import_module("tools." + mod)
        except Exception as e: bad.append(f"tools.{mod}: {e}")
    try:
        import tkinter  # noqa: the window needs it
        for mod in ("theme", "organize_page", "app_window"): importlib.import_module(mod)
    except ImportError as _caught:
        logs.failed("main.selftest: import tkinter", _caught)
    except Exception as e: bad.append(f"window: {e}")
    print("SELFTEST", "FAILED: " + "; ".join(bad) if bad else "OK")
    return 1 if bad else 0

if __name__ == "__main__":
    main()
