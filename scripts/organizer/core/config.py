"""
config.py: settings for the Organizer.

    config/settings.json   your choices (made on first run from the defaults below; edit it or use the Settings menu)
    config/.env            keys, one per line: TMDB_API_KEY=...  (never shared, never committed)

    import config as C
    C.get("media.sort_movies")          -> "flat"
    C.set("media.sort_movies", "genre")  (saved straight away)
"""
import os, sys, json, copy, threading, time, shutil

FROZEN = bool(getattr(sys, "frozen", False))                                  # built into an .exe (PyInstaller / auto-py-to-exe)
# WARNING: owner 2026-12-09: the Organizer is part of the Retro TV Emulator and opens only from its tray; the tray names where its settings and logs live (main/data/organizer) and the Organizer's own pictures, fonts and VERSION are beside this code (scripts/organizer).
EMBEDDED_HOME = os.environ.get("RTVE_ORGANIZER_HOME", "")
EMBEDDED = bool(EMBEDDED_HOME)
CODE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if EMBEDDED:
    APP = EMBEDDED_HOME
    BUNDLE = CODE
else:
    APP = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else CODE   # where your settings and logs live: next to the .exe
    BUNDLE = getattr(sys, "_MEIPASS", APP) if FROZEN else APP                  # where the program's own pictures, fonts and VERSION are
def path(*p): return os.path.join(APP, *p)
def bundled(*p): return os.path.join(BUNDLE, *p)

SETTINGS_FILE = path("config", "settings.json")
ENV_FILE = path("config", ".env")

DEFAULTS = {
    "tools": {
        "access": "everything",                            # everything (all drives, except Windows' system folders) | listed
        "allowed_folders": ["~/Documents", "~/Downloads", "~/Desktop", "~/Pictures", "~/Videos", "~/Music"],   # file tools can't look outside these
    },
    "ui": {
        "text_scale": 1.0,
        "always_on_top": False,
        "window": "",                                      # the window as you left it: "1270x760+80+40" (size, then where it sits)
    },
    "organize": {
        "rules": [],                                       # your own: [{"match": "*invoice*", "to": "C:\\Users\\steve\\Documents\\Finances"}]
    },
    "media": {
        "rename": True,                                    # tidy names: "The Expanse - S02E05 - Home.mkv", "Arrival (2016).mkv"
        "genre_order": [],                                 # which genre wins when a title has several; empty = the Organizer's order
        "movie_years": "remakes",                          # a movie's year in its name: remakes (only when two share the name) | always | never
        "number_series": False,                            # "01. Iron Man" in a series folder (off: movies keep their own names)
        "group_series": False,                             # gather movies of one series into "<Series> Movies" folders (off until you ask)
        "leave_alone": [],                                 # folders and files it never renames or moves (Organize tab: right-click > Leave alone)
        "keep_names": [],                                  # files you kept the name of (or renamed by hand): it doesn't touch them again
        "episode_titles": False,                           # "Show S01E05" (True: "Show S01E05 - Episode Title")
        "season_folders": "show",                          # show: "Show Season 1" | plain: "Season 1" | padded: "Season 01" | short: "S01"
        "track_numbers": True,                             # "01 - Song" (False: "Song")
        "segments": "letter",
        "sort": False,                                     # the Sort step (Organize tab): off = nothing is moved into new folders
        "movie_genre_in_name": False,                      # Rename step: "Arrival (2016) [Drama]"
        "movie_rating_in_name": False,                     # Rename step: "Arrival (2016) [PG-13]"
        "music_name": "auto",                              # Rename step: auto (follows the folder layout) | song | artist_song | artist_album_song
        "sort_movies": "flat",                             # Sort step: flat (Movies\\Title) | genre | rating | year
        "movie_folders": True,                             # Sort step: each movie in its own folder
        "sort_tv": "flat",                                 # Sort step: flat (TV Shows\\Show) | genre
        "sort_music_genre": False,                         # Sort step: a genre folder above each artist
        "video_to": "mp4",                                 # Convert step: mp4 | mkv | m4v
        "music_to": "mp3",                                 # Convert step: mp3 | m4a | flac
        "music_layout": "album",                           # "album": Artist\Album\01 - Song · "artist": Artist\Artist - Song                                # half-episodes: "S01E01 Part 1" (part) or "S01E01A" (letter)
    },
    "convert": {
        "use_gpu": True,                                   # convert on a graphics card when one works (found at start-up)
        "encoder": "auto",                                 # auto: the best that works (NVIDIA, Intel, AMD); cpu: the processor only
        "parallel": "auto",                                # auto: as many films at once as this computer really handles (tools/lanes.py); off: one at a time
        "lane_caps": {},                                   # what each card learned it can do at once (kept per computer)
        "ffmpeg": "",                                      # your own ffmpeg.exe; empty = the bundled one (imageio-ffmpeg)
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
    if "steve-names" not in done:                    # the way Steve renamed 13,000 files by hand (moves.jsonl, 2026-12-08):
        m = d.setdefault("media", {})                # "Show S01E05" without the episode's title, halves as S01E02A / S01E02B,
        m["episode_titles"] = False; m["segments"] = "letter"   # and each show kept where it lives
        o = d.setdefault("organize", {})
        if isinstance(o, dict): o["layout"] = "in_place"
        done.append("steve-names")
    if "hands-off" not in done:                      # Steve: stop renaming what I didn't ask for: no series grouping, no "Movies" folders,
        m = d.setdefault("media", {})                # no numbered films unless he asks for it
        m["number_series"] = False; m["group_series"] = False;
        m.setdefault("leave_alone", []); m.setdefault("keep_names", [])
        done.append("hands-off")
    if "steps-v1" not in done:                       # Steve: nothing happens unless I switch that step on (Rename / Convert / Sort)
        m = d.setdefault("media", {}); m["rename"] = False; m["sort"] = False
        o = d.setdefault("organize", {})
        if isinstance(o, dict): o["steps"] = {"rename": False, "convert": False, "sort": False}
        done.append("steps-v1")
    if "convert-all-v1" not in done:                 # Steve asked for every non-mp4 to become mp4 and big ones to shrink: that is "All"
        o = d.setdefault("organize", {})             # ("Only big ones" skipped the small .avi files)
        if isinstance(o, dict) and o.get("convert_which") == "bigger": o["convert_which"] = "all"
        done.append("convert-all-v1")
    return d

def _read(path):
    """a settings file, or None if it isn't there; raises ValueError if it's damaged. A file another copy of her is
    writing at that moment (Windows says no for a split second) is tried again rather than taken as empty."""
    for attempt in range(8):
        if not os.path.exists(path): return None
        try:
            with open(path, encoding="utf-8") as f: d = json.load(f)
            if not isinstance(d, dict): raise ValueError("not a settings file")
            return d
        except PermissionError: time.sleep(0.15)
        except OSError: time.sleep(0.15)
        except ValueError:
            if attempt >= 2: raise
            time.sleep(0.15)                        # half-written by the other copy: wait and look again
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
            except OSError: pass
            mine = None
        if mine is None:                            # missing or damaged: the last good copy, if there is one
            try: mine = _read(bak)
            except ValueError: mine = None
            fresh = mine is None
            mine = mine or {}
        before = json.dumps(mine.get("upgraded"))
        _data = _upgrade(_merge(DEFAULTS, mine))
        if fresh and os.path.exists(SETTINGS_FILE): return _data   # never write blank defaults over a file we couldn't read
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
                    try: shutil.copyfile(SETTINGS_FILE, SETTINGS_FILE + ".bak")       # the last good copy
                    except OSError: pass
                os.replace(tmp, SETTINGS_FILE); return
            except PermissionError: time.sleep(0.15)       # the other copy of her is reading it right now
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

def env(name, default=""):
    """an API key: the real environment first, then config/.env"""
    if os.environ.get(name): return os.environ[name]
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() == name: return v.strip().strip('"').strip("'")
    return default

def set_env(name, value):
    """save an API key into config/.env (replacing the old line, keeping the rest)"""
    lines = []
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f: lines = [l for l in f.read().splitlines() if not l.strip().startswith(name + "=")]
    lines.append(f"{name}={value}")
    os.makedirs(os.path.dirname(ENV_FILE), exist_ok=True)
    with open(ENV_FILE, "w", encoding="utf-8") as f: f.write("\n".join(lines) + "\n")


def allowed_folders():
    return [os.path.abspath(os.path.expanduser(p)) for p in get("tools.allowed_folders", [])]
