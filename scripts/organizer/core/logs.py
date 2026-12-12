"""
logs.py: one log file for everything, logs/assistant.log (rotates at 2 MB, keeps 3 old ones).

    import logs; log = logs.get(__name__)
    log.info("ready"); log.debug("full prompt: %s", prompt)   (DEBUG lines only with --debug or "debug": true)
"""
import os, logging, logging.handlers
import config as C

_done = False

def setup(debug=False):
    global _done
    if _done: return
    os.makedirs(C.path("logs"), exist_ok=True)
    root = logging.getLogger("assistant"); root.setLevel(logging.DEBUG if debug else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.handlers.RotatingFileHandler(C.path("logs", "assistant.log"), maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt); root.addHandler(fh)
    app_log = os.environ.get("RTVE_ORGANIZER_APP_LOG", "")
    if app_log:                                          # inside the Retro TV Emulator: the same lines also go to its logs/media_organizer.log (owner 2026-12-10: "make it do that so we can see whats wrong")
        try:
            ah = logging.FileHandler(app_log, encoding="utf-8"); ah.setFormatter(fmt); root.addHandler(ah)
            logging.getLogger("scarlett").addHandler(ah); logging.getLogger("scarlett").setLevel(logging.INFO)
        except OSError as e: root.warning("the program's logs/media_organizer.log could not be opened: %s", e)
    if debug:
        sh = logging.StreamHandler(); sh.setFormatter(fmt); root.addHandler(sh)
    _done = True

def get(name):
    return logging.getLogger("assistant." + name.split(".")[-1])

_failed_seen = set()

def failed(where, error):
    """a failure the Organizer carries on past (a fallback value, a picture drawn plainly, a step skipped): written once per place
    and kind of error, so a drawing that fails every frame writes one line, never a flood (owner 2026-12-12: "the basic debugging
    everything gets, error lines at failure points")"""
    key = (where, type(error).__name__, str(error)[:120])
    if key in _failed_seen: return
    if len(_failed_seen) > 500: _failed_seen.clear()
    _failed_seen.add(key)
    logging.getLogger("assistant.failed").warning("[ORGANIZER] %s failed and was carried past: %s: %s", where, type(error).__name__, error)
