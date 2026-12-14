"""
instance.py: one Organizer at a time, and what to do when it's stuck.

- The running copy listens on 127.0.0.1:47821. Starting it again asks it to bring its window to the front.
- The window beats every second. If a second start finds the first copy not beating (frozen), it offers to close it
  and start fresh, instead of silently doing nothing.
- A watchdog writes where every part of the program is (a stack trace) into logs/assistant.log if the window freezes,
  so the cause can be found.
"""
import os, sys, time, socket, threading, logging, faulthandler
import config as C

import app_info; PORT = app_info.PORT
log = logging.getLogger("scarlett.instance")
# WARNING: the window's last heartbeat
beat = [time.time()]
# WARNING: the window (or the program's menu) is up: the program reads it to know the menu was closed
showing = [False]
# WARNING: a second start asked for the window
show_wanted = threading.Event()
# WARNING: owner 2026-12-12 ("the media organizer is popping up on start and when updated or closed. its in the background, unless manually opened it should stay in the background, close in the background"): a start in the background (the tray carrying on unfinished work, after a restart, an update or a close) never shows a window or a box; only the tray's Media Organizer and the program's OPEN SCRAPER do.
BACKGROUND = bool(os.environ.get("RTVE_ORGANIZER_HIDDEN", ""))
# WARNING: owner 2026-12-10: "add a second button ... that opens the organizer to the tab you needed. music to music tab, video to video tab, game to game tab": the tab asked for (RTVE_ORGANIZER_TAB, "Scrapers:Games"), and a second start passes it on to the copy already open ("show Scrapers:Games").
tab_wanted = [os.environ.pop("RTVE_ORGANIZER_TAB", "")]
# WARNING: a newer version started and asked this one to close
quit_wanted = threading.Event()
_sock = None

def alive(): return time.time() - beat[0] < 6

def version():
    try:
        with open(C.bundled("VERSION"), encoding="utf-8") as f: return f.read().strip() or "?"
    except OSError as _caught:
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "version: with open(C.bundled('VERSION'), encoding='utf-8') as f:", type(_caught).__name__, _caught)
        return "?"
# WARNING: the version this copy started as (the files may be newer by now)
VERSION = version()

def _serve(s):
    while True:
        try: conn, _ = s.accept()
        except OSError as _caught:
            logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "_serve: conn, _ = s.accept()", type(_caught).__name__, _caught)
            return
        try:
            conn.settimeout(2); req = conn.recv(256)
            if req.startswith(b"show"):
                asked = req[4:].decode("utf-8", "replace").strip()
                if asked: tab_wanted[0] = asked
                show_wanted.set()
            if req.startswith(b"quit"):
                quit_wanted.set()
                # WARNING: frozen: just stop
                if not alive(): threading.Timer(0.5, lambda: os._exit(0)).start()
            # WARNING: the last: its window or menu is showing; the program asks "state" while its menu is open
            conn.sendall(f"ok {os.getpid()} {1 if alive() else 0} {VERSION} {1 if showing[0] else 0}\n".encode())
        except OSError as _caught:
            logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "_serve: conn.settimeout(2)", type(_caught).__name__, _caught)
        finally: conn.close()

def _ask_running(what=b"show"):
    """ask the copy that's running to show itself (or to quit): (pid, alive, its version) or (None, False, None)"""
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=3) as c:
            c.sendall(what + b"\n"); parts = c.recv(64).decode().split()
            return int(parts[1]), parts[2] == "1", (parts[3] if len(parts) > 3 else "older")
    except (OSError, ValueError, IndexError):
        # WARNING: the normal end: no other copy is running.
        return None, False, None

def pid_on_port():
    """which program holds the port (for copies too old to answer): Windows' netstat says"""
    if os.name != "nt": return None
    try:
        import subprocess
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10, creationflags=0x08000000).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[1].endswith(f":{PORT}") and parts[3].upper() == "LISTENING": return int(parts[4])
    except (OSError, ValueError) as _caught:
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "pid_on_port: import subprocess", type(_caught).__name__, _caught)
    return None

def _kill(pid):
    log.warning("closing the other copy (pid %s)", pid)
    try:
        if os.name == "nt":
            import subprocess; subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, creationflags=0x08000000)
        else: os.kill(pid, 9)
    except OSError as e: log.error("couldn't close it: %s", e)

def _ask_user(question):
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk(); r.withdraw(); ans = messagebox.askyesno("R.TV.E Media Organizer", question); r.destroy(); return ans
    except Exception: print(question); return False

def _tell_user(text):
    if BACKGROUND:
        log.warning("[ORGANIZER] (started in the background, no box shown) %s", text); return
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk(); r.withdraw(); messagebox.showinfo("R.TV.E Media Organizer", text); r.destroy()
    except Exception: print(text)

def claim(wait=False):
    """become the one running copy, or hand over to the one that's already running (and exit).
    An older version that's still running (say, you unzipped a new one) is closed, and this one takes over."""
    global _sock
    name = "R.TV.E Media Organizer"
    tries = 40 if wait else 1
    for attempt in range(3):
        for _ in range(tries):
            s = socket.socket()
            # WARNING: Linux/Mac: don't wait out old connections
            if os.name != "nt": s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", PORT)); s.listen(4); _sock = s
                threading.Thread(target=_serve, args=(s,), name="single copy", daemon=True).start()
                return
            except OSError: s.close(); time.sleep(0.5) if tries > 1 else None
        if attempt == 2: break
        pid, ok, ver = _ask_running(b"hello")
        if pid is not None and ver == VERSION:
            if ok:
                if BACKGROUND:
                    log.info("already running (pid %s): it carries on its own work; started in the background, so its window is left as it is", pid); sys.exit(0)
                _ask_running(("show " + tab_wanted[0]).strip().encode("utf-8")); log.info("already running (pid %s): asked it to show its window%s", pid, (" on " + tab_wanted[0]) if tab_wanted[0] else ""); sys.exit(0)
            if BACKGROUND:
                log.warning("the copy already running (pid %s) is not answering; started in the background, so it is closed without asking and this one takes over", pid)
            elif not _ask_user(f"{name} is already open but seems stuck (her window isn't responding).\n\nClose it and start again?"): sys.exit(0)
            _kill(pid)
        # WARNING: an older (or different) version: ask it to close, then make sure
        elif pid is not None:
            log.info("version %s is still running (pid %s); closing it so %s can start", ver, pid, VERSION)
            _ask_running(b"quit"); time.sleep(2.5); _kill(pid)
        # WARNING: too old to answer: find it by the port it holds
        else:
            pid = pid_on_port()
            if pid is None or pid == os.getpid():
                _tell_user(f"{name} is already open but isn't answering. Close pythonw.exe in Task Manager, then start {name} again.")
                sys.exit(1)
            log.info("an older copy (pid %s) holds the port; closing it", pid); _kill(pid)
        # WARNING: wait for it to let go
        tries = 20
    _tell_user(f"{name} couldn't start because another copy is still open. Close pythonw.exe in Task Manager and try again.")
    sys.exit(1)

def watchdog():
    """if the window stops beating for 15 s, write every thread's stack to the log once (to find what froze it)"""
    def run():
        told = False
        while True:
            time.sleep(3)
            stale = time.time() - beat[0]
            if stale > 15 and not told:
                told = True
                try:
                    with open(C.path("logs", "assistant.log"), "a", encoding="utf-8") as f:
                        f.write(f"\n{time.strftime('%Y-%m-%d %H:%M:%S')} ERROR   the window has been frozen for {stale:.0f} s. Where everything was:\n")
                        f.flush(); faulthandler.dump_traceback(file=f, all_threads=True); f.write("\n")
                except OSError as _caught:
                    logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "run: with open(C.path('logs', 'assistant.log'), 'a', encoding='utf-8') as f", type(_caught).__name__, _caught)
            elif stale < 3: told = False
    threading.Thread(target=run, name="watchdog", daemon=True).start()

def crash_log():
    """hard crashes (inside add-ons written in C) go to logs/crash.log instead of vanishing"""
    try:
        os.makedirs(C.path("logs"), exist_ok=True)
        f = open(C.path("logs", "crash.log"), "a", encoding="utf-8"); faulthandler.enable(file=f, all_threads=True)
        globals()["_crash_file"] = f
    except OSError as _caught:
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "crash_log: os.makedirs(C.path('logs'), exist_ok=True)", type(_caught).__name__, _caught)
