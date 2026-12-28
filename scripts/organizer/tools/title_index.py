"""
title_index.py: the Organizer's own list of every movie and TV show (logs/titles.db), so it knows what a name is before searching.

Built from IMDb's free lists (https://datasets.imdbws.com, for personal use): title.basics (title, year, type, runtime,
genres) and title.ratings (how many people rated it: how well known it is). About 250 MB to download, once; refreshed
when it's a month old. Only movies, TV movies, series, mini-series and specials that some people have rated are kept.

    ready()                         is the list there?
    build(progress)                 download and make it (the Library's "Get the title list" button)
    match(name, year, kind)         [{tconst, title, year, kind, runtime, genres, votes, score}], best first
    decide(cands, year)             ("sure", best) | ("ask", top few) | ("none", [])
"""
import sys
import os, re, gzip, sqlite3, time, unicodedata, difflib, urllib.request
import logging
import config as C, logs

log = logs.get(__name__)
BASE = "https://datasets.imdbws.com"
KINDS = {"movie": "movie", "tvMovie": "movie", "tvSpecial": "movie", "video": "movie", "tvSeries": "show", "tvMiniSeries": "show"}
try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_TITLE_INDEX_*); they are used only when that module fails to import.
MIN_VOTES = getattr(_gov, "ORGANIZER_TITLE_INDEX_MIN_VOTES", 20) if _gov is not None else 20
MIN_VOTES_VIDEO = getattr(_gov, "ORGANIZER_TITLE_INDEX_MIN_VOTES_VIDEO", 200) if _gov is not None else 200
# WARNING: 2: straight-to-video films too (Steve's Library, 2026-12-08). An older list is made again once.
VERSION = 2
_state = {"building": False, "step": "", "pct": 0}

def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def _path(): return C.path("logs", "titles.db")
def ready():
    try: return os.path.getsize(_path()) > 1_000_000
    except OSError:
        # WARNING: the normal end: the index is not built yet.
        return False
def version():
    """which kind of list this is (1: made before straight-to-video films were in it)"""
    try:
        with _db() as con: return int(con.execute("SELECT v FROM meta WHERE k='version'").fetchone()[0])
    except Exception as _failed: logs.failed("title_index.version", _failed); return 1


def age_days():
    try: return (time.time() - os.path.getmtime(_path())) / 86400
    except OSError:
        # WARNING: the normal end: the index is not built yet.
        return None

def norm(t):
    """'The Lord of the Rings: The Two Towers' -> 'lord of the rings the two towers' (no accents, & = and, no 'the' in front)"""
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return re.sub(r"^(?:the|a|an)\s+", "", t)

def _db():
    con = sqlite3.connect(_path(), timeout=_wait_s("WAIT_ORGANIZER_TITLE_INDEX_DB_TIMEOUT", 30))
    con.execute("CREATE TABLE IF NOT EXISTS t (tconst TEXT PRIMARY KEY, kind TEXT, title TEXT, original TEXT, year INTEGER, "
                "end_year INTEGER, runtime INTEGER, genres TEXT, votes INTEGER, norm TEXT, onorm TEXT, first TEXT)")
    return con

def _download(name, progress):
    """stream one of IMDb's .tsv.gz files, line by line"""
    req = urllib.request.Request(f"{BASE}/{name}", headers={"User-Agent": "RetroTVEmulator-MediaOrganizer/1.0 ( https://github.com/StevenCLewis111/RetroTVEmulator )"})
    r = urllib.request.urlopen(req, timeout=_wait_s("WAIT_ORGANIZER_TITLE_INDEX_DOWNLOAD_TIMEOUT", 60))
    total = int(r.headers.get("Content-Length") or 0)
    class Counting:
        def __init__(self, f): self.f, self.n = f, 0
        def read(self, k=-1):
            b = self.f.read(k); self.n += len(b)
            if total: progress(self.n / total)
            return b
    return gzip.open(Counting(r), "rt", encoding="utf-8", newline="\n")

def build(progress=lambda step, pct: None):
    """download IMDb's lists and make the title list (a few minutes; the Organizer keeps working meanwhile)"""
    if _state["building"]: return "Already making it."
    _state.update(building=True)
    tmp = _path() + ".new"
    try:
        os.makedirs(os.path.dirname(tmp), exist_ok=True)
        if os.path.exists(tmp): os.remove(tmp)
        def say(step, pct): _state.update(step=step, pct=pct); progress(step, pct)
        votes = {}
        f = _download("title.ratings.tsv.gz", lambda x: say("how well known each title is", x * 15))
        next(f)
        for line in f:
            tc, _, n = line.rstrip("\n").split("\t")
            n = int(n)
            if n >= MIN_VOTES: votes[tc] = n
        con = sqlite3.connect(tmp)
        con.execute("CREATE TABLE t (tconst TEXT PRIMARY KEY, kind TEXT, title TEXT, original TEXT, year INTEGER, end_year INTEGER, "
                    "runtime INTEGER, genres TEXT, votes INTEGER, norm TEXT, onorm TEXT, first TEXT)")
        f = _download("title.basics.tsv.gz", lambda x: say("every movie and show", 15 + x * 80))
        next(f); batch, n = [], 0
        for line in f:
            p = line.rstrip("\n").split("\t")
            # WARNING: isAdult
            if len(p) < 9 or p[1] not in KINDS or p[0] not in votes or p[4] == "1": continue
            if p[1] == "video" and votes[p[0]] < MIN_VOTES_VIDEO: continue
            num = lambda v: int(v) if v.isdigit() else None
            nm = norm(p[2]); on = norm(p[3]) if p[3] != p[2] else ""
            batch.append((p[0], KINDS[p[1]], p[2], p[3], num(p[5]), num(p[6]), num(p[7]), "" if p[8] == "\\N" else p[8],
                          votes[p[0]], nm, on, (nm.split() or [""])[0]))
            if len(batch) >= 5000:
                con.executemany("INSERT OR REPLACE INTO t VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", batch); n += len(batch); batch = []
        if batch: con.executemany("INSERT OR REPLACE INTO t VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", batch); n += len(batch)
        say("making it quick to search", 96)
        con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)"); con.execute("INSERT INTO meta VALUES ('version', ?)", (str(VERSION),))
        con.execute("CREATE INDEX i_norm ON t(norm)"); con.execute("CREATE INDEX i_onorm ON t(onorm)"); con.execute("CREATE INDEX i_first ON t(first)")
        con.commit(); con.close()
        os.replace(tmp, _path())
        say("done", 100)
        log.info("title list made: %d titles", n)
        return f"Done: the title list knows {n:,} movies and shows now."
    except Exception as e:
        log.exception("title list"); return f"Couldn't make the title list: {e}"
    finally: _state["building"] = False


def status(): return dict(_state, ready=ready(), age=age_days())

# WARNING: ---------------------------------------------------------------- what's this name?
def match(name, year=None, kind=None, limit=8):
    """the titles this name could be, best first. kind: 'movie' or 'show' (or None for either)"""
    if not ready() or not name: return []
    n = norm(name)
    if not n: return []
    cols = "tconst, kind, title, year, end_year, runtime, genres, votes, norm, onorm"
    with _db() as con:
        rows = con.execute(f"SELECT {cols} FROM t WHERE norm=? OR onorm=?", (n, n)).fetchall()
        # WARNING: nothing exact (a typo, a word missing): close ones
        if len(rows) < 3:
            rows += con.execute(f"SELECT {cols} FROM t WHERE first=? ORDER BY votes DESC LIMIT 400", (n.split()[0],)).fetchall()
        # WARNING: a typo in the first word: names starting the same way
        if len(rows) < 3 and len(n) >= 3:
            rows += con.execute(f"SELECT {cols} FROM t WHERE first LIKE ? ORDER BY votes DESC LIMIT 400", (n[:3] + "%",)).fetchall()
    out, seen = [], set()
    for tc, k, title, y, ey, rt, g, votes, nm, on in rows:
        if tc in seen: continue
        seen.add(tc)
        sim = max(difflib.SequenceMatcher(None, n, nm).ratio(), difflib.SequenceMatcher(None, n, on).ratio() if on else 0)
        if sim < 0.75: continue
        score = sim
        if year and y: score += 0.3 if y == year else 0.1 if abs(y - year) == 1 else -0.25
        if kind and k != kind: score -= 0.4
        # WARNING: well known wins a near tie
        score += min(0.15, (votes or 0) ** 0.5 / 2000)
        out.append({"tconst": tc, "kind": k, "title": title, "year": y, "end_year": ey, "runtime": rt,
                    "genres": [x for x in (g or "").split(",") if x], "votes": votes, "score": round(score, 3), "exact": nm == n or on == n})
    out.sort(key=lambda c: -c["score"])
    return out[:limit]

def starting(name, kind=None, limit=40):
    """titles that begin with this name and go on after it ('Hotel Transylvania 3' -> 'Hotel Transylvania 3: Summer
    Vacation'), most rated first; each marked 'rest': what comes after the name in the real title"""
    if not ready() or not name: return []
    n = norm(name)
    if not n: return []
    cols = "tconst, kind, title, year, end_year, runtime, genres, votes, norm, onorm"
    with _db() as con:
        rows = con.execute(f"SELECT {cols} FROM t WHERE norm > ? AND norm < ? ORDER BY votes DESC LIMIT ?",
                           (n + " ", n + " \uffff", limit)).fetchall()
    out = []
    for tc, k, title, y, ey, rt, g, votes, nm, on in rows:
        if kind and k != kind: continue
        out.append({"tconst": tc, "kind": k, "title": title, "year": y, "end_year": ey, "runtime": rt, "votes": votes,
                    "genres": [x for x in (g or "").split(",") if x], "score": 1.0 + min(0.15, (votes or 0) ** 0.5 / 2000),
                    "exact": False, "rest": nm[len(n):].strip()})
    return out

def decide(cands, year=None):
    """sure: one clear answer (the exact name, and the year matches or nothing else close is well known);
    ask: two or more could be it; none: nothing like it"""
    if not cands: return "none", []
    top = cands[0]
    if not top["exact"] and top["score"] < 0.92: return ("ask", cands[:5]) if top["score"] >= 0.8 else ("none", [])
    rivals = [c for c in cands[1:] if c["score"] >= top["score"] - 0.12]
    # WARNING: the exact name beats look-alikes ("Iron Man 2" is not "Iron Man 3")
    if top["exact"]: rivals = [c for c in rivals if c["exact"]]
    if year and top.get("year") == year and not [r for r in rivals if r.get("year") == year]: return "sure", top
    if not rivals: return "sure", top
    # WARNING: the famous one
    if not year and top["votes"] > 20 * max(r["votes"] or 1 for r in rivals): return "sure", top
    return "ask", cands[:5]


def describe(c):
    """'The Fly (1986) · movie · 96 min · Horror, Sci-Fi'"""
    bits = [f"{c['title']} ({c['year']})" if c.get("year") else c["title"], "TV show" if c["kind"] == "show" else "movie"]
    if c.get("runtime"): bits.append(f"{c['runtime']} min")
    if c.get("genres"): bits.append(", ".join(c["genres"][:3]))
    return " · ".join(bits)
