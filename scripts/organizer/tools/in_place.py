"""Keep where it is: a show stays in the folder it already lives in (Series\\Adult\\…), and the names around it are made
tidy: the show's folder, its season folders and its episodes. Taught by Steve's own hand edits (moves.jsonl, 2026-12-08):
    Reno 911 S01-S06 (2003-)\\Reno 911 S01 (360p re-dvdrip)\\…      -> Reno 911\\Reno 911 Season 1\\Reno 911 S01E01.mp4
    Supernatural 2005, Series #78901                                -> Supernatural
    Castle Season 1\\Castle [1x01] Flowers for Your Grave.mkv        -> Castle\\Castle Season 1\\Castle S01E01.mkv
    Dead City Season 1\\The.Walking.Dead.Dead.City.S01E01…[TGx]\\x.mkv -> Dead City\\Dead City Season 1\\Dead City S01E01.mkv
    Ben 10\\4. Ben 10 Omniverse\\Season 1\\…                          -> Ben 10\\4. Omniverse\\Omniverse Season 1\\Omniverse S01E01.mkv
    Spartacus\\3. Spartacus - Vengeance\\Spartacus S02E01.mp4         -> …\\3. Spartacus - Vengeance\\Spartacus S03E01.mp4
    Quack Pack\\Quack Pack S01E01.mp4                                 -> Quack Pack\\Quack Pack Season 1\\Quack Pack S01E01.mp4"""
import os, re
import logs

_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12}
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
          "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
_RANGE = re.compile(r"(?i)\bs\d{1,2}\s*-\s*s?\d{1,2}\b|\bseasons?\s*\d{1,2}\s*(?:-|to|thru|through|&)\s*\d{1,2}\b|"
                    r"\bseasons?\s*\d{1,2}\s*,\s*\d|\bseasons\b|\bcomplete series\b|\ball seasons\b")
_SEASON = re.compile(r"(?i)(?:^|[\s._\-(\[])(?:season|series|book|volume|vol)[\s._-]*(\d{1,2}|[ivx]{1,4}|one|two|three|four|five|six|"
                     r"seven|eight|nine|ten)(?=$|[\s._\-)\]]|episodes)|(?:^|[\s._\-(\[])s(\d{1,2})(?=$|[\s._\-)\]])")
_EPCODE = re.compile(r"(?i)\bs\d{1,2}[\s._-]?e\d{1,3}\b|\b\d{1,2}x\d{2,3}\b")
# WARNING: "2. Spartacus - Gods of the Arena", "1. Stargate SG-1"
_NUMBERED = re.compile(r"^(\d{1,2})\.\s*(.+)$")
_STOP = re.compile(r"(?i)(?:\s|^)(?:s\d{1,2}(?:\s*-\s*s?\d{1,2})?(?=\s|$)|seasons?\b|complete\b|collection\b|mega\s*pack\b|"
                   r"\d{3,4}p\b|dvd\s*rip|web[\s-]?(?:dl|rip)?\b|blu[\s-]?ray|bdrip|hdtv|x26[45]|h\.?26[45]|hevc|xvid|divx|mp4\b|mkv\b|"
                   r"aac|ac3|eac3|dd5|\+|,\s*series\b|series\s*#|#\d)|[(\[]")
_YEAR = re.compile(r"(?:\s|,)\(?((?:19|20)\d{2})\)?(?:-(?:\d{2,4})?)?\)?(?=\s|,|$)")
CATEGORY_NAMES = re.compile(r"(?i)^(?:series|shows?|tv|tv shows|cartoons?|anime|movies?|films?|adult|family|kids|videos?|"
                            r"comedy|drama|documentar(?:y|ies)|reality|music)$")
_cat = {}
def is_category(folder):
    """a genre or collection folder (Adult, Cop or Legal Dramas, The Walking Dead…): it holds several shows, no seasons"""
    if CATEGORY_NAMES.match(os.path.basename(folder)): return True
    if folder in _cat: return _cat[folder]
    try: subs = [e.name for e in os.scandir(folder) if e.is_dir()]
    except OSError as _caught:
        logs.failed("in_place.is_category: subs = [e.name for e in os.scandir(folder) if e.is_dir()]", _caught)
        subs = []
    extra = re.compile(r"(?i)^(?:extras?|featurettes?|specials?|subs?|subtitles?|samples?|bonus|behind the scenes|deleted scenes)$")
    ids = {_norm(_season_prefix(x)) if season_of(x) else _norm(clean_show(x)) for x in subs if not extra.match(x)}
    ids.discard("")
    shortest = min(ids, key=len) if ids else ""
    # WARNING: several different shows (NCIS Season 1,
    out = len(ids) >= 2 and not all(i.startswith(shortest) for i in ids)
    # WARNING: Castle Season 1, Monk …): a genre folder
    _cat[folder] = out
    return out

# WARNING: kept for older callers
class _Hint:
    @staticmethod
    def match(name): return bool(CATEGORY_NAMES.match(name))
CATEGORY_HINT = _Hint()


def _spaces(n):
    """dots and underscores between words become spaces (only when the name has no spaces of its own)"""
    return re.sub(r"[._]+", " ", n) if " " not in n.strip() else n.replace("_", " ")


def _norm(t):
    import unicodedata
    # WARNING: 'Pokémon' is 'Pokemon'
    t = "".join(c for c in unicodedata.normalize("NFKD", t or "") if not unicodedata.combining(c))
    n = " ".join(re.sub(r"[^0-9a-z]+", " ", t.lower().replace("&", " and ").replace("'", "")).split())
    # WARNING: 'The American Pickers' is 'American Pickers'
    return n[4:] if n.startswith("the ") else n

def _season_prefix(folder):
    """the show name a season folder carries: 'Xena Season 1' -> 'Xena', 'Pimp My Ride - Season 1' -> 'Pimp My Ride'"""
    pre = re.split(r"(?i)[\s._-]*(?:\(?(?:19|20)\d{2}\)?\s*)?(?:\bseason|\bseries|\bbook|\bs\d)", _spaces(folder))[0]
    return clean_show(pre.strip(" -.")) if pre.strip(" -.") else ""

def _tidy_season(folder, show):
    """a season folder that's already tidy: the show's name, then 'Season 1' / 'Season 01' / 'Book One - Water' and no more"""
    pre = _season_prefix(folder)
    if not pre or _norm(pre) != _norm(show) or not folder.startswith(pre + " "): return False
    # WARNING: exactly one space, no dots, no dash before Season
    rest = folder[len(pre) + 1:]
    return bool(re.fullmatch(r"(?:Season|Book|Series) (?:\d{1,2}|[A-Z][a-z]+)(?: - [A-Z][A-Za-z ]*)?", rest))

# WARNING: folder -> has season folders, read once per Scan (forget)
_seasons = {}

def _has_seasons(folder):
    # WARNING: owner 2026-12-11 ("it never finishes", 13114 videos): every file read every folder above it again; each folder is read once per Scan.
    if folder in _seasons: return _seasons[folder]
    try: out = any(e.is_dir() and season_of(e.name) for e in os.scandir(folder))
    except OSError as _caught:
        logs.failed("in_place._has_seasons: out = any((e.is_dir() and season_of(e.name) for e in os.scandir(folder", _caught)
        out = False
    _seasons[folder] = out
    return out

def forget():
    """a new Scan reads the folders again (they may have changed since)"""
    _cat.clear(); _seasons.clear()


def _title(n):
    """all lowercase ("naked and afraid") gets capitals; anything you capitalised yourself stays"""
    if n != n.lower(): return n
    small = {"and", "or", "of", "the", "a", "an", "in", "on", "at", "to", "for", "with", "vs"}
    w = n.split()
    return " ".join(x if (i and x in small) else x[:1].upper() + x[1:] for i, x in enumerate(w))


def clean_show(name):
    """a show folder's own name, without what the download added: 'Reno 911 S01-S06 (2003-)' -> 'Reno 911',
    'Supernatural 2005, Series #78901' -> 'Supernatural', 'Julie.And.The.Phantoms.S01.COMPLETE.720p…' -> 'Julie And The Phantoms'"""
    n = _spaces(name).strip()
    m = _NUMBERED.match(n); lead = ""
    if m: lead, n = m.group(1) + ". ", m.group(2)
    stop = _STOP.search(n)
    if stop and stop.start() > 0: n = n[:stop.start()]
    y = _YEAR.search(n)
    if y and y.start() > 0: n = n[:y.start()]
    n = re.sub(r"\s+", " ", n).strip(" -–,.")
    return lead + _title(n) if n else name


def season_of(folder):
    """the season a folder is ('Season 3', 'S03', 'Reno 911 S01 (360p re-dvdrip)', 'Season10', 'SEASON-1',
    'Charmed.S01.1080p.BluRay…', 'Book Three - Fire', 'wheel-of-fortune-season-30episodes'); None for anything else,
    and None for a folder holding several seasons ('Season 1-11', 'S01-S06')"""
    n = _spaces(folder)
    if _RANGE.search(n) or _EPCODE.search(n): return None
    m = _SEASON.search(n.replace("-", " ") if re.search(r"(?i)season-\d", n) else n)
    if not m: return None
    v = (m.group(1) or m.group(2) or "").lower()
    if v.isdigit(): return int(v)
    return _ROMAN.get(v) or _WORDS.get(v)


def is_wrapper(folder, file_name):
    """a folder holding one episode (its own release folder): 'Tales of the Walking Dead S01E01',
    'The.Walking.Dead.Dead.City.S01E01.1080p.WEB.h264-ETHEL[TGx]'"""
    return bool(_EPCODE.search(_spaces(folder))) or _norm(folder) == _norm(os.path.splitext(file_name)[0])


def _like(a, b):
    a, b = _norm(a), _norm(b)
    return bool(a and b) and (a == b or a.startswith(b + " ") or b.startswith(a + " ") or a.replace(" ", "") == b.replace(" ", ""))


def place(path, show, season, root, pad=None, official=None):
    """where an episode goes when it stays in its own part of the library.
    Returns (folder, show name for the file, season) – the season can change: '3. Spartacus - Vengeance' is season 3."""
    root = os.path.normpath(root); d = os.path.dirname(os.path.normpath(path)); name = os.path.basename(path)
    # WARNING: folders from the file up to (not including) root
    chain = []
    while len(d) > len(root) and os.path.normcase(d).startswith(os.path.normcase(root)):
        chain.append(os.path.basename(d)); d = os.path.dirname(d)
    base = d                                                           # = root
    # WARNING: top first: [Series, Adult, Show, Season, wrapper]
    chain.reverse()
    disk = list(chain)
    # WARNING: the folder chain[i] on the drive
    at = lambda i: os.path.join(base, *disk[:i + 1])
    cat = lambda i: i < 0 or is_category(at(i))
    # WARNING: walk down: the show's folder is the last one that isn't a season, a wrapper or a category above the show
    show_i, season_i, season_n = None, None, None
    for i in range(len(chain) - 1, -1, -1):
        f = chain[i]
        if is_wrapper(f, name) and show_i is None and season_i is None: continue
        s = season_of(f)
        if s is not None and season_i is None:
            season_i, season_n = i, s
            pre = _season_prefix(f)
            if pre and _like(pre, show) and cat(i - 1) and not _NUMBERED.match(chain[i - 1]):
                # WARNING: 'Castle Season 1' straight in a category folder
                show_i = -1; break
            continue
        # WARNING: a genre folder: the show gets a folder in it
        if cat(i) and not _like(clean_show(f), show): break
        if _like(clean_show(f), show) or _NUMBERED.match(f) or season_i is not None or _norm(f) in _norm(show):
            show_i = i
        break
    chain = [clean_show(c) if 0 < i and i < len(chain) - 1 and _has_seasons(at(i)) and not cat(i) else c
             # WARNING: 'Supernatural 2005, Series #78901' above a sub-show
             for i, c in enumerate(chain)]
    # WARNING: straight in a category folder: the show gets one
    if show_i is None:
        at = (season_i if season_i is not None else len(chain))
        top = [c for c in chain[:at] if not is_wrapper(c, name)]
        folder = os.path.join(base, *top, show)
        disp = show
    # WARNING: a season folder with no show folder above it
    elif show_i == -1:
        top = chain[:season_i]
        disp = _season_prefix(chain[season_i]) or show
        folder = os.path.join(base, *top, disp)
    else:
        top = chain[:show_i]
        own = chain[show_i]
        m = _NUMBERED.match(own)
        parent = clean_show(top[-1]) if top else ""
        # WARNING: '3. Spartacus - Vengeance' / '1. Stargate SG-1'
        if m:
            rest = m.group(2)
            two = re.match(r"^(.+?)\s+-\s+(.+)$", rest)
            # WARNING: a season of the show above: files stay right here
            if two and parent and _like(two.group(1), parent):
                return os.path.join(base, *top, own), clean_show(two.group(1)), int(m.group(1))
            sub = clean_show(rest)
            # WARNING: '4. Ben 10 Omniverse' in 'Ben 10' -> '4. Omniverse'
            if parent and _norm(sub).startswith(_norm(parent) + " "):
                sub = sub[len(parent):].strip(" -")
            disp = sub; folder_name = f"{m.group(1)}. {sub}"
        else:
            disp = clean_show(own)
            pre = _season_prefix(chain[season_i]) if season_i is not None else ""
            if (pre and _norm(pre) != _norm(disp) and not _norm(pre).startswith(_norm(disp) + " ")
                    # WARNING: never a longer one: 'Bob Ross - The Joy of Painting'
                    and (_like(pre, show) or _like(pre, official or ""))):
                # WARNING: 'Xena Warrior Princess\Xena Season 1': you call it Xena
                disp = pre
                own = pre
            elif pre and _norm(pre) == _norm(disp) and pre != disp and _tidy_season(chain[season_i], pre):
                # WARNING: 'The American Pickers\American Pickers Season 1'
                disp, keep_own = pre, True
            elif official and _norm(disp).startswith(_norm(official) + " ") and _like(official, show):
                # WARNING: 'Dinosaurs-Not the Mama…' is Dinosaurs
                disp = official if not re.search(r"[:]", official) else disp
            if (parent and _norm(disp).startswith(_norm(parent) + " ")
                    and not _has_seasons(os.path.join(base, *disk[:show_i]))):
                # WARNING: 'The Walking Dead Daryl Dixon' in 'The Walking Dead'
                disp = disp[len(parent):].strip(" -")
            folder_name = own if locals().get("keep_own") else disp
        folder = os.path.join(base, *top, folder_name)
    if season is None: season = season_n or 1
    if season_i is not None and season_n == season and _tidy_season(chain[season_i], disp):
        # WARNING: already tidy: 'Bob's Burgers Season 01', 'Book One - Water'
        return os.path.join(folder, chain[season_i]), disp, season
    padded = pad if pad is not None else bool(season_i is not None and re.search(r"(?i)season\s*0\d", chain[season_i]))
    return os.path.join(folder, f"{disp} Season {season:02d}" if padded else f"{disp} Season {int(season)}"), disp, season
