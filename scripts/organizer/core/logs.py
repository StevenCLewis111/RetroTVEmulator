"""
logs.py: the Organizer's log lines, written in the log of the process it runs in (the program's app_log.txt, the tray's
server_service.log): its loggers pass every line up to the program's own.

    import logs; log = logs.get(__name__)
    log.info("ready")
"""
import logging

logging.getLogger("retro_tv.organizer").setLevel(logging.INFO)


def get(name):
    return logging.getLogger("retro_tv.organizer." + name.split(".")[-1])

_failed_seen = set()

def failed(where, error):
    """a failure the Organizer carries on past (a fallback value, a picture drawn plainly, a step skipped): written once per place and kind of error, so a drawing that fails every frame writes one line, never a flood"""
    # WARNING: owner 2026-12-12: "the basic debugging everything gets, error lines at failure points".
    key = (where, type(error).__name__, str(error)[:120])
    if key in _failed_seen: return
    if len(_failed_seen) > 500: _failed_seen.clear()
    _failed_seen.add(key)
    logging.getLogger("retro_tv.organizer.failed").warning("[ORGANIZER] %s failed and was carried past: %s: %s", where, type(error).__name__, error)
