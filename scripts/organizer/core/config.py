"""
config.py: settings for the Organizer.

    config/settings.json   the choices made in the Organizer menu (made on first use from the defaults below)
    config/.env            keys, one per line: TMDB_API_KEY=...  (never shared, never committed)

    import config as C
    C.get("media.sort_movies")          -> "flat"
    C.set("media.sort_movies", "genre")  (saved straight away)
"""
import sys
import os, json, copy, threading, time, shutil
import logging

# WARNING: owner 2026-12-14 ("i would like the organizer finally properly merged into our project with no leftovers or sign it use to be its own app"): its settings and logs live in the program's assets/data/organizer, named by engine.start (RTVE_ORGANIZER_HOME) before this is first imported; the tests name their own folder the same way.
APP = os.environ.get("RTVE_ORGANIZER_HOME", "") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "home")
def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def path(*p): return os.path.join(APP, *p)

SETTINGS_FILE = path("config", "settings.json")
ENV_FILE = path("config", ".env")

DEFAULTS = {
    "tools": {
        # WARNING: everything (all drives, except Windows' system folders) | listed
        "access": "everything",
        # WARNING: file tools can't look outside these
        "allowed_folders": ["~/Documents", "~/Downloads", "~/Desktop", "~/Pictures", "~/Videos", "~/Music"],
    },
    "media": {
        # WARNING: tidy names: "The Expanse - S02E05 - Home.mkv", "Arrival (2016).mkv"
        "rename": True,
        # WARNING: which genre wins when a title has several; empty = the Organizer's order
        "genre_order": [],
        # WARNING: a movie's year in its name: remakes (only when two share the name) | always | never
        "movie_years": "remakes",
        # WARNING: "01. Iron Man" in a series folder (off: movies keep their own names)
        "number_series": False,
        # WARNING: gather movies of one series into "<Series> Movies" folders (off until you ask)
        "group_series": False,
        # WARNING: folders and files it never renames or moves (Organize tab: right-click > Leave alone)
        "leave_alone": [],
        # WARNING: files you kept the name of (or renamed by hand): it doesn't touch them again
        "keep_names": [],
        # WARNING: "Show S01E05" (True: "Show S01E05 - Episode Title")
        "episode_titles": False,
        # WARNING: show: "Show Season 1" | plain: "Season 1" | padded: "Season 01" | short: "S01"
        "season_folders": "show",
        # WARNING: half-episodes: "S01E01A" (letter) or "S01E01 Part 1" (part)
        "segments": "letter",
        # WARNING: the Sort step (Organize tab): off = nothing is moved into new folders
        "sort": False,
        # WARNING: Rename step: "Arrival (2016) [Drama]"
        "movie_genre_in_name": False,
        # WARNING: Rename step: "Arrival (2016) [PG-13]"
        "movie_rating_in_name": False,
        # WARNING: Rename step: artist_song | artist_album_song
        "music_name": "artist_song",
        # WARNING: Sort step: flat (Movies\\Title) | genre | rating | year
        "sort_movies": "flat",
        # WARNING: Sort step: each movie in its own folder
        "movie_folders": True,
        # WARNING: Sort step: flat (TV Shows\\Show) | genre
        "sort_tv": "flat",
        # WARNING: Sort step: a genre folder above each artist
        "sort_music_genre": False,
        # WARNING: Convert step: mp4 | mkv | m4v
        "video_to": "mp4",
        # WARNING: Convert step: mp3 | m4a | flac
        "music_to": "mp3",
        # WARNING: "album": Artist\Album\Artist - Song · "artist": Artist\Artist - Song
        "music_layout": "album",
    },
    "convert": {
        # WARNING: convert on a graphics card when one works (found at start-up)
        "use_gpu": True,
        # WARNING: auto: the best that works (NVIDIA, Intel, AMD); cpu: the processor only
        "encoder": "auto",
        # WARNING: auto: as many films at once as this computer really handles (tools/lanes.py); off: one at a time
        "parallel": "auto",
        # WARNING: what each card learned it can do at once (kept per computer)
        "lane_caps": {},
        # WARNING: your own ffmpeg.exe; empty = the bundled one (imageio-ffmpeg)
        "ffmpeg": "",
    },
    "debug": False,
}

_lock = threading.RLock()
_data = None

def _merge(base, mine):
    out = copy.deepcopy(base)
    for k, v in (mine or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out

def _upgrade(d):
    """settings from older versions, brought up to date (once)"""
    done = d.setdefault("upgraded", [])
    # WARNING: the way Steve renamed 13,000 files by hand (moves.jsonl, 2026-12-08):
    if "steve-names" not in done:
        # WARNING: "Show S01E05" without the episode's title, halves as S01E02A / S01E02B,
        m = d.setdefault("media", {})
        # WARNING: and each show kept where it lives
        m["episode_titles"] = False; m["segments"] = "letter"
        o = d.setdefault("organize", {})
        if isinstance(o, dict): o["layout"] = "in_place"
        done.append("steve-names")
    # WARNING: Steve: stop renaming what I didn't ask for: no series grouping, no "Movies" folders,
    if "hands-off" not in done:
        # WARNING: no numbered films unless he asks for it
        m = d.setdefault("media", {})
        m["number_series"] = False; m["group_series"] = False;
        m.setdefault("leave_alone", []); m.setdefault("keep_names", [])
        done.append("hands-off")
    # WARNING: Steve: nothing happens unless I switch that step on (Rename / Convert / Sort)
    if "steps-v1" not in done:
        m = d.setdefault("media", {}); m["rename"] = False; m["sort"] = False
        o = d.setdefault("organize", {})
        if isinstance(o, dict): o["steps"] = {"rename": False, "convert": False, "sort": False}
        done.append("steps-v1")
    # WARNING: Steve asked for every non-mp4 to become mp4 and big ones to shrink: that is "All"
    if "convert-all-v1" not in done:
        # WARNING: "Only big ones" skipped the small .avi files
        o = d.setdefault("organize", {})
        if isinstance(o, dict) and o.get("convert_which") == "bigger": o["convert_which"] = "all"
        done.append("convert-all-v1")
    return d

def _read(path):
    """a settings file, or None if it isn't there; raises ValueError if it's damaged. A file another copy of the Organizer is
    writing at that moment (Windows says no for a split second) is tried again rather than taken as empty."""
    for attempt in range(8):
        if not os.path.exists(path): return None
        try:
            with open(path, encoding="utf-8") as f: d = json.load(f)
            if not isinstance(d, dict): raise ValueError("not a settings file")
            return d
        except PermissionError: time.sleep(_wait_s("WAIT_ORGANIZER_CONFIG_READ_SLEEP", 0.15))
        except OSError: time.sleep(_wait_s("WAIT_ORGANIZER_CONFIG_READ_SLEEP_2", 0.15))
        except ValueError:
            if attempt >= 2: raise
            # WARNING: half-written by the other copy: wait and look again
            time.sleep(_wait_s("WAIT_ORGANIZER_CONFIG_READ_SLEEP_3", 0.15))
    raise ValueError("couldn't open it")

def load():
    """settings.json over the defaults. Your settings are never replaced by blank defaults: a damaged or locked file falls
    back to the copy kept at the last good save (settings.json.bak), and a damaged one is kept aside, not overwritten."""
    global _data
    with _lock:
        mine, bak, fresh = None, SETTINGS_FILE + ".bak", False
        try: mine = _read(SETTINGS_FILE)
        except ValueError:
            try:
                keep = SETTINGS_FILE + time.strftime(".broken-%Y%m%d-%H%M%S")
                shutil.copyfile(SETTINGS_FILE, keep)
            except OSError as _caught:
                logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "load: keep = SETTINGS_FILE + time.strftime('.broken-%Y%m%d-%H%M%S')", type(_caught).__name__, _caught)
            mine = None
        # WARNING: missing or damaged: the last good copy, if there is one
        if mine is None:
            try: mine = _read(bak)
            except ValueError as _caught:
                logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "load: mine = _read(bak)", type(_caught).__name__, _caught)
                mine = None
            fresh = mine is None
            mine = mine or {}
        before = json.dumps(mine.get("upgraded"))
        _data = _upgrade(_merge(DEFAULTS, mine))
        # WARNING: never write blank defaults over a file we couldn't read
        if fresh and os.path.exists(SETTINGS_FILE): return _data
        if not os.path.exists(SETTINGS_FILE) or json.dumps(_data.get("upgraded")) != before or not fresh and mine is not None and not os.path.exists(bak):
            save()
        return _data

def save():
    with _lock:
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: json.dump(_data, f, indent=2)
        for attempt in range(8):
            try:
                if os.path.exists(SETTINGS_FILE):
                    # WARNING: the last good copy
                    try: shutil.copyfile(SETTINGS_FILE, SETTINGS_FILE + ".bak")
                    except OSError as _caught:
                        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", "save: shutil.copyfile(SETTINGS_FILE, SETTINGS_FILE + '.bak')", type(_caught).__name__, _caught)
                os.replace(tmp, SETTINGS_FILE); return
            # WARNING: the other copy of the Organizer is reading it right now
            except PermissionError: time.sleep(_wait_s("WAIT_ORGANIZER_CONFIG_SAVE_SLEEP", 0.15))
        os.replace(tmp, SETTINGS_FILE)

def get(key, default=None):
    """a setting by dotted name: get("brain.port")"""
    node = _data if _data is not None else load()
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node: return default
        node = node[part]
    return node

def set(key, value, persist=True):
    with _lock:
        node = _data if _data is not None else load()
        parts = key.split(".")
        for part in parts[:-1]: node = node.setdefault(part, {})
        node[parts[-1]] = value
        if persist: save()

def own_env(name, default=""):
    """an API key the person gave: the real environment first, then config/.env"""
    if os.environ.get(name): return os.environ[name]
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() == name: return v.strip().strip('"').strip("'")
    return default

def built_in_env(name):
    """the build's own key (core/builtin_keys.py, kept out of git and packed into the build), or an empty string"""
    # WARNING: owner 2026-12-18 ("just do it and put the key in there", asked as Kodi and Jellyfin do it): the build carries the owner's TMDB key; the public GitHub copy does not (.gitignore), so a copy without the file has none.
    try:
        import builtin_keys
    except ImportError:
        return ""
    return str(getattr(builtin_keys, name, "") or "")

def env(name, default=""):
    """an API key: the person's own (environment, config/.env), else the build's own, else default"""
    return own_env(name) or built_in_env(name) or default

def set_env(name, value):
    """keeps the person's own key in config/.env; an empty value takes it out, so the build's own is used again"""
    lines = []
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            for raw in f:
                kept = raw.rstrip("\n")
                bare = kept.strip()
                if bare and not bare.startswith("#") and "=" in bare and bare.split("=", 1)[0].strip() == name:
                    continue
                lines.append(kept)
    value = str(value or "").strip()
    if value:
        lines.append("%s=%s" % (name, value))
    os.makedirs(os.path.dirname(ENV_FILE), exist_ok=True)
    with open(ENV_FILE + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    os.replace(ENV_FILE + ".tmp", ENV_FILE)

def allowed_folders():
    return [os.path.abspath(os.path.expanduser(p)) for p in get("tools.allowed_folders", [])]
