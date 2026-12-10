"""
rename_like.py: you rename one episode, and the others in the folder can be renamed the same way.

    code_of("aarm_101_the_switch.avi")            -> (1, [1])      season and episode(s), from any usual way of writing them
    pattern_of(old, new)                          -> the shape of your new name, or None when it has no S##E## in it
    rename_like(pattern, path, title=None)        -> the new name for another episode, with its own season and episode

    Your rename:   aarm_101_the_switch.avi  ->  Aaahh!!! Real Monsters S01E01 - The Switch.avi
    The others:    aarm_102_...avi           ->  Aaahh!!! Real Monsters S01E02 - <its own title, when it's known>.avi
                   aarm_205_...avi           ->  Aaahh!!! Real Monsters S02E05 - ….avi
A season number in the folder you moved it to ("… Season 1") changes to each episode's own season too.
"""
import os, re

_SE = re.compile(r"(?<![A-Za-z0-9])S(\d{1,2})[ ._-]?E(\d{1,3})((?:[ ._-]?-?[ ._-]?E\d{1,3})*)(?![0-9])", re.I)
_X = re.compile(r"(?<![0-9])(\d{1,2})x(\d{2,3})(?![0-9])", re.I)
_WORDS = re.compile(r"season[ ._-]*(\d{1,2})[ ._-]*(?:episode|ep)[ ._-]*(\d{1,3})", re.I)
_NUM = re.compile(r"(?<![0-9])(\d)(\d{2})(?![0-9])")                  # 101 = season 1 episode 1 (not 720, 1080, years)
_SEASON_DIR = re.compile(r"(season[ ._-]*)(\d+)", re.I)

def code_of(name):
    """(season, [episodes]) from a file name, or None"""
    stem = os.path.splitext(os.path.basename(name))[0]
    m = _SE.search(stem)
    if m:
        eps = [int(m.group(2))] + [int(x) for x in re.findall(r"E(\d{1,3})", m.group(3) or "", re.I)]
        return int(m.group(1)), eps
    for rx in (_X, _WORDS):
        m = rx.search(stem)
        if m: return int(m.group(1)), [int(m.group(2))]
    for m in _NUM.finditer(stem):
        whole = m.group(0)
        if whole in ("480", "576", "720") or int(m.group(2)) == 0: continue
        return int(m.group(1)), [int(m.group(2))]
    return None

_NUMBER = re.compile(r"(?<![0-9])(\d{1,4})(?![0-9])")
def _plain_number(name):
    """a file numbered 001, 002 … 150 (no season written): that number, else None"""
    stem = os.path.splitext(os.path.basename(name))[0]
    if _SE.search(stem) or _X.search(stem) or _WORDS.search(stem): return None
    for m in _NUMBER.finditer(stem):
        n = int(m.group(1))
        if n and n not in (480, 576, 720, 1080, 2160) and not (1900 <= n <= 2100): return n
    return None

def _norm_words(t): return re.sub(r"[^a-z0-9]+", "", (t or "").lower())

def pattern_of(old, new):
    """the shape of your new name: what comes before the S##E##, how it's written, and whether a title follows"""
    stem = os.path.splitext(os.path.basename(new))[0]
    m = _SE.search(stem)
    if not m or not code_of(old): return None
    after = stem[m.end():]
    seg = re.match(r"([A-Za-z])(?=[\s._-]|$)", after)                  # "S01E01A": half of an episode
    if seg: after = after[1:]
    titled = bool(re.match(r"\s*[-–]\s*\S", after))
    tsep = " - "
    old_after = _SE.split(os.path.splitext(os.path.basename(old))[0])[-1] if _SE.search(os.path.splitext(os.path.basename(old))[0]) else os.path.splitext(os.path.basename(old))[0]
    if not titled and after.strip() and _norm_words(after) and _norm_words(after) in _norm_words(old_after):
        titled, tsep, after = True, " ", after.strip()                  # you typed its title without a dash: still the title, not a tag for the rest
    p = {"before": stem[:m.start()], "s_width": len(m.group(1)), "e_width": len(m.group(2)),
         "sep": "E", "titled": titled, "after": "" if titled else after, "tsep": tsep, "seg": bool(seg),
         "dir": os.path.dirname(new), "old_dir": os.path.dirname(old), "season": code_of(old)[0]}
    n = _plain_number(old)                                              # "Pokemon - 002": the number is the episode, in the season you typed
    if n is not None and int(m.group(2)) == n:
        p["abs_season"] = int(m.group(1)); p["season"] = int(m.group(1))
    return p

def rename_like(p, path, title=None):
    """the new path for another episode, following your pattern (its own season, episode and title)"""
    c = code_of(path)
    if not c: return None
    season, eps = c
    if p.get("abs_season") is not None and _plain_number(path) is not None:
        season, eps = p["abs_season"], [_plain_number(path)]
    code = f"S{season:0{p['s_width']}d}" + "".join(f"E{e:0{p['e_width']}d}" for e in eps)
    if p.get("seg"):
        sm = _SE.search(os.path.splitext(os.path.basename(path))[0]); tail = os.path.splitext(os.path.basename(path))[0][sm.end():] if sm else ""
        sl = re.match(r"([A-Za-z])(?=[\s._-]|$)", tail)
        if sl: code += sl.group(1).upper()
    name = p["before"] + code + (p.get("tsep", " - ") + title if p["titled"] and title else p["after"]) + os.path.splitext(path)[1]
    folder = p["dir"] if p["dir"] else os.path.dirname(path)
    if p["dir"] and season != p["season"]:                         # "Show Season 1" -> "Show Season 2" for season 2's episodes
        parts = re.split(r"([\\/])", folder)
        parts = [_SEASON_DIR.sub(lambda m: m.group(1) + f"{season:0{len(m.group(2))}d}", x) if x not in ("\\", "/") else x for x in parts]
        folder = "".join(parts)
    return os.path.join(folder, name) if folder else name

def title_in(name):
    """the episode title written after the code ('Show S01E02 - The Switch' -> 'The Switch'), if there is one"""
    stem = os.path.splitext(os.path.basename(name))[0]
    m = _SE.search(stem)
    if not m: return None
    t = re.sub(r"^\s*[-–]\s*", "", stem[m.end():]).strip()
    return t or None

# ---------------------------------------------------------------- folders in a row: "Season 1" -> "Avatar Season 1", then the rest
_FOLDER_NUM = re.compile(r"(?i)(?:season|series|staffel|saison|temporada|vol(?:ume)?|disc|disk|part|s)[ ._-]*(\d{1,3})(?!\d)|(?<![\d])(\d{1,3})(?![\d])")

def folder_number(name):
    """the number that tells folders in a row apart: 'dragon.ball.s02.dvdrip' -> 2, 'Season 10' -> 10, 'Disc 3' -> 3"""
    for m in _FOLDER_NUM.finditer(name):
        n = m.group(1) or m.group(2)
        if n and not (len(n) == 3 and n in ("480", "576", "720")): return int(n)
    return None

def folder_pattern(old, new):
    """your new folder name with its number marked, or None when the old name had no number or the new one doesn't show it"""
    n = folder_number(old)
    if n is None: return None
    m = re.search(r"(?<!\d)0*%d(?!\d)" % n, new)
    if not m: return None
    return {"before": new[:m.start()], "after": new[m.end():], "width": len(m.group(0))}

def folder_rename_like(p, name):
    n = folder_number(name)
    if n is None: return None
    return f"{p['before']}{n:0{p['width']}d}{p['after']}"

def show_in(name):
    """the show a name you typed carries: 'Marvel Zombies S01E01.mkv' -> 'Marvel Zombies' (None when it starts with the code)"""
    stem = os.path.splitext(os.path.basename(name or ""))[0]
    m = re.search(r"(?i)[\s._-]*(?:s\d{1,2}[\s._-]?e\d|\d{1,2}x\d{2})", stem)
    return stem[:m.start()].strip(" ._-") or None if m else None
