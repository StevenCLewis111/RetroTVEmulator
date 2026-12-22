"""
screenscraper.py: box art for the Games tab from ScreenScraper (screenscraper.fr), after Libretro Thumbnails finds none.

Owner 2026-12-21 ("i guess add in what we are missing"): the rules of ScreenScraper's developer sheet are kept here:
    - the daily quota and the thread limit: one lookup at a time (never more than the account's maxthreads), and the scan stops for the day
      once the account's requests or failed requests for today reach ScreenScraper's own count of what it allows;
    - local keeping: every answer (found or not found) is kept on disk (screenscraper_answers.json), so a game is never asked about twice,
      and a game that already has a cover is never looked up;
    - no redistribution: the covers are kept only as the person's own covers (cover_art.save_cover).
The developer login is the program's own, from core/builtin_keys.py (kept out of git): SCREENSCRAPER_DEV_ID and SCREENSCRAPER_DEV_PASSWORD.
Each person may add their own free ScreenScraper account (USER on the Games tab), kept only on their PC (config/.env), for their own
quota and speed; without one the program's developer login is used alone, with ScreenScraper's small share for people without an account.
Nothing here draws.
"""
import json, os, threading, time, urllib.error, urllib.parse, urllib.request
import logging
import config as C, logs

log = logs.get(__name__)
API = "https://api.screenscraper.fr/api2/jeuInfos.php"
SOFTNAME = "RetroTVEmulator"
try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match ORGANIZER_SCREENSCRAPER_* in performance_governor.py; they are used only when that module fails to import.
TIMEOUT = getattr(_gov, "ORGANIZER_SCREENSCRAPER_TIMEOUT_S", 30) if _gov is not None else 30
GAP_S = getattr(_gov, "ORGANIZER_SCREENSCRAPER_GAP_S", 1.2) if _gov is not None else 1.2
BUSY_WAIT_S = getattr(_gov, "ORGANIZER_SCREENSCRAPER_BUSY_WAIT_S", 5.0) if _gov is not None else 5.0
NOT_FOUND_ASK_AGAIN_DAYS = getattr(_gov, "ORGANIZER_SCREENSCRAPER_NOT_FOUND_DAYS", 30) if _gov is not None else 30

# WARNING: ScreenScraper's own system numbers (its systemesListe), the same ones ES-DE uses, for the emulator's consoles.
SYSTEMS = {"A2600": 26, "A7800": 41, "NES": 3, "MASTERSYSTEM": 2, "GENESIS": 1, "SEGACD": 20, "SNES": 4, "JAGUAR": 27, "32X": 19,
           "PSX": 57, "N64": 14, "GB": 9, "LYNX": 28, "GG": 21, "GBC": 10, "NGP": 25, "NGPC": 82, "GBA": 12, "ARCADE": 75,
           "SATURN": 22, "DREAMCAST": 23, "PS2": 58, "GAMECUBE": 13, "PSP": 61}
# WARNING: the regions of a box, in ScreenScraper's short names, for the region names cover_art reads from a ROM's tags.
_REGION = {"usa": "us", "world": "wor", "europe": "eu", "uk": "uk", "australia": "au", "canada": "ca", "japan": "jp"}
_DEFAULT_ORDER = ("us", "wor", "eu", "ss", "uk", "au", "ca", "jp")
_BOX_TYPES = ("box-2D", "box-2D-side", "box-3D")

USER_NAME = "SCREENSCRAPER_USER"
USER_PASSWORD = "SCREENSCRAPER_PASSWORD"
DEV_ID = "SCREENSCRAPER_DEV_ID"
DEV_PASSWORD = "SCREENSCRAPER_DEV_PASSWORD"

_lock = threading.Lock()
_state = {"stopped_today": None, "why": "", "last": 0.0, "threads": 1, "today": None, "gap": 0.0}


class Limit(Exception):
    """ScreenScraper said no more today (the quota, too many failed lookups, the API closed, or the login turned away): the scan stops using it"""


def available():
    """True when the program carries its ScreenScraper developer login"""
    return bool(C.env(DEV_ID) and C.env(DEV_PASSWORD))


def user_name():
    return C.own_env(USER_NAME)


def set_user(name, password):
    """Keeps the person's own ScreenScraper account on this PC only (config/.env); empty takes it out"""
    C.set_env(USER_NAME, name)
    C.set_env(USER_PASSWORD, password if str(name or "").strip() else "")


def stopped_why():
    """Why ScreenScraper is not asked again today, or "" """
    if _state["stopped_today"] == time.strftime("%Y-%m-%d"):
        return _state["why"]
    return ""


def quota_text():
    """What ScreenScraper last said of today's lookups ("123 of 20000 today"), or "" """
    t = _state.get("today")
    return "%d of %d lookups used today" % t if t else ""


def _stop_for_today(why):
    _state["stopped_today"], _state["why"] = time.strftime("%Y-%m-%d"), why
    log.warning("[SCREENSCRAPER] not asked again today: %s", why)
    raise Limit(why)


def _answers_path():
    return C.path("config", "screenscraper_answers.json")


def _answers():
    try:
        with open(_answers_path(), encoding="utf-8") as fh:
            return json.load(fh) or {}
    except (OSError, ValueError):
        return {}


def _keep_answer(key, answer):
    with _lock:
        kept = _answers()
        kept[key] = answer
        os.makedirs(os.path.dirname(_answers_path()), exist_ok=True)
        with open(_answers_path() + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(kept, fh)
        os.replace(_answers_path() + ".tmp", _answers_path())


def _key(console, rom_path, crcs):
    return "%s|%s" % (console, crcs[0] if crcs else os.path.basename(str(rom_path or "")).lower())


def _params(console, rom_path, crcs):
    p = {"devid": C.env(DEV_ID), "devpassword": C.env(DEV_PASSWORD), "softname": SOFTNAME, "output": "json",
         "systemeid": SYSTEMS[console], "romtype": "rom", "romnom": os.path.basename(str(rom_path or ""))}
    try:
        p["romtaille"] = os.path.getsize(str(rom_path))
    except OSError as _size_error:
        log.info("[SCREENSCRAPER] the size of %s could not be read: %s", p["romnom"], _size_error)
    if crcs:
        p["crc"] = crcs[0]
    if C.own_env(USER_NAME) and C.own_env(USER_PASSWORD):
        p["ssid"], p["sspassword"] = C.own_env(USER_NAME), C.own_env(USER_PASSWORD)
    return p


def _ask(params):
    """One lookup, one at a time and GAP_S apart; (status, json or None)"""
    with _lock:
        wait = _state["last"] + max(GAP_S, _state["gap"]) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            import speed; speed.wait_for_channel_changes("a ScreenScraper lookup")
        except Exception as _speed_error:
            logs.failed("screenscraper._ask: speed.wait_for_channel_changes", _speed_error)
        req = urllib.request.Request(API + "?" + urllib.parse.urlencode(params), headers={"User-Agent": SOFTNAME})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                status, body = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read() if hasattr(e, "read") else b""
        finally:
            _state["last"] = time.monotonic()
    try:
        return status, json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return status, None


def _read_quota(data):
    """Stops for today when the account's requests or failed requests reached what ScreenScraper allows today"""
    user = ((data or {}).get("response") or {}).get("ssuser") or {}

    def num(k):
        try:
            return int(user.get(k) or 0)
        except (TypeError, ValueError):
            return 0
    if num("maxthreads"):
        _state["threads"] = max(1, num("maxthreads"))
    # WARNING: owner 2026-12-21 (ScreenScraper's WebAPI page lists maxrequestspermin): the lookups are spread so a minute never holds more than the account's own limit.
    if num("maxrequestspermin"):
        _state["gap"] = 60.0 / num("maxrequestspermin")
    if num("maxrequestsperday"):
        _state["today"] = (num("requeststoday"), num("maxrequestsperday"))
        if num("requeststoday") >= num("maxrequestsperday"):
            _stop_for_today("the daily ScreenScraper quota is used up (%d of %d)" % _state["today"])
    if num("maxrequestskoperday") and num("requestskotoday") >= num("maxrequestskoperday"):
        _stop_for_today("ScreenScraper's limit of lookups that found nothing is reached for today")


def _box_url(game, wanted_regions):
    medias = [m for m in (game.get("medias") or []) if isinstance(m, dict) and m.get("url")]
    order = [r for r in wanted_regions if r] + [r for r in _DEFAULT_ORDER if r not in wanted_regions]
    for kind in _BOX_TYPES:
        boxes = [m for m in medias if m.get("type") == kind]
        for region in order:
            for m in boxes:
                if m.get("region") == region:
                    return m["url"], region
        if boxes:
            return boxes[0]["url"], boxes[0].get("region") or ""
    return None, None


def cover(console, game_name, rom_path, regions=()):
    """(picture bytes, a name for the log) of the game's box from ScreenScraper, or (None, why); raises Limit when ScreenScraper says no more today"""
    if not available() or console not in SYSTEMS:
        return None, "no ScreenScraper for this console" if available() else "no ScreenScraper developer login in this build"
    if stopped_why():
        raise Limit(stopped_why())
    import rom_database
    crcs = rom_database.checksums(rom_path, console)
    key = _key(console, rom_path, crcs)
    kept = _answers().get(key)
    if kept and kept.get("found") is False and time.time() - kept.get("at", 0) < NOT_FOUND_ASK_AGAIN_DAYS * 86400:
        return None, "ScreenScraper did not know it (asked %s)" % time.strftime("%Y-%m-%d", time.localtime(kept.get("at", 0)))
    url = kept.get("box") if kept and kept.get("found") else None
    name = kept.get("name") if kept else None
    if not url:
        status, data = _ask(_params(console, rom_path, crcs))
        if status == 429:
            time.sleep(BUSY_WAIT_S)
            status, data = _ask(_params(console, rom_path, crcs))
        if status in (401, 403):
            _stop_for_today("ScreenScraper turned the login away (check the ScreenScraper account on USER)")
        if status == 423:
            _stop_for_today("ScreenScraper's API is closed for now")
        if status == 426:
            _stop_for_today("ScreenScraper does not take this program's version")
        if status in (430, 431):
            _stop_for_today("the daily ScreenScraper quota is used up")
        if status == 404:
            _keep_answer(key, {"found": False, "at": time.time()})
            return None, "ScreenScraper does not know it"
        if status != 200 or not data:
            return None, "ScreenScraper answered %s" % status
        _read_quota(data)
        game = ((data.get("response") or {}).get("jeu")) or {}
        names = game.get("noms") or []
        name = next((n.get("text") for n in names if isinstance(n, dict) and n.get("region") in ("us", "wor", "ss")), None) or game_name
        url, region = _box_url(game, [_REGION.get(r, r) for r in regions])
        _keep_answer(key, {"found": bool(url), "at": time.time(), "box": url, "name": name, "region": region})
        if not url:
            return None, "ScreenScraper has no box for it"
    with _lock:
        wait = _state["last"] + GAP_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": SOFTNAME}), timeout=TIMEOUT) as r:
                data = r.read()
        except (urllib.error.URLError, OSError) as e:
            return None, "the ScreenScraper box could not be fetched: %s" % e
        finally:
            _state["last"] = time.monotonic()
    if not (data[:4] == b"\x89PNG" or data[:3] == b"\xff\xd8\xff"):
        return None, "ScreenScraper's box was not a picture"
    return data, "ScreenScraper: %s" % (name or game_name)


__all__ = ["Limit", "SYSTEMS", "available", "user_name", "set_user", "stopped_why", "quota_text", "cover"]
