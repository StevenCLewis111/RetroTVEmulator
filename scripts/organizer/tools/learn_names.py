"""
learn_names.py: learns how you name a show's episodes from the renames you type, and suggests the same for the rest.

    L = Learner()
    L.teach(old_path, new_path)            # each time you rename an episode (one is enough to start; two or three make it sure)
    L.propose_all(paths, titles)           # -> ([(path, new_path, notes)], [(path, why)]): suggestions, and files it won't guess

What it works out from your examples (each one checked against every other):
  * the shape: what you put before the code (show name, year, anything else), S01E01 or S1E1, a title after it and how it's
    joined, tags you add at the end, and the folder it goes to (a "Season 1" folder follows each episode's own season)
  * which number in the OLD name is the episode: the S##E## code, 103 = season 1 episode 3, 0216, "Ep 6", "E07", or the 3rd number
    from the left, whichever your renames prove (a number that matched your episode in every example)
  * where the season comes from: the file's own code, the "Season 2" folder it sits in, or one season for all
  * whether you keep the episode's title (taken from the old name, cleaned) or not
An episode it can't read, or two files that would get the same name, are left alone and listed with the reason.
"""
import os, re
import logs                                   # (logs.failed: a failure carried past is written down once)
from tools import rename_like as R

_JUNK = re.compile(r"(?i)(?<![a-z0-9])(?:480|576|720|1080|2160)[pi]?(?![a-z0-9])|[xh]\.?26[45]|(?<!\d)(?:19|20)\d{2}(?!\d)|"
                   r"\b(?:hevc|web[ .-]?dl|web[ .-]?rip|blu-?ray|brrip|hdtv|dvdrip|xvid|divx|aac|ac3|amzn|nf|proper|repack)\b")
_EPWORD = re.compile(r"(?i)(?<![a-z])(?:episode|ep)[ ._-]*(\d{1,3})(?!\d)|(?<![a-z0-9])e(\d{1,3})(?![a-z0-9])")
_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs"}
ORDER = ["code", "comp", "comp4", "word"] + [f"num:L{i}" for i in range(4)] + [f"num:R{i}" for i in range(4)]   # most reliable first


def _stem(p): return os.path.splitext(os.path.basename(p))[0]
def _n(t): return re.sub(r"[^a-z0-9]+", "", (t or "").lower())


def tokens(stem):
    """the numbers in a name that could be an episode (not a year, a resolution or a codec)"""
    clean = _JUNK.sub(lambda m: " " * len(m.group(0)), stem)
    return [m.group(1) for m in re.finditer(r"(?<![0-9])(\d{1,4})(?![0-9])", clean)]


def readings(path):
    """every way this file's name can be read: rule -> (season or None, [episodes])"""
    stem = _stem(path); out = {}
    explicit = R._SE.search(stem) or R._X.search(stem) or R._WORDS.search(stem)
    c = R.code_of(path)
    if c: out["code" if explicit else "comp"] = c
    toks = tokens(stem)
    for t in toks:
        if len(t) == 4 and t[0] == "0" and int(t[2:]) and "comp4" not in out: out["comp4"] = (int(t[1]), [int(t[2:])])
    m = _EPWORD.search(stem)
    if m and not explicit: out["word"] = (None, [int(m.group(1) or m.group(2))])
    for i, t in enumerate(toks[:4]):
        if int(t): out[f"num:L{i}"] = (None, [int(t)])
    for i, t in enumerate(reversed(toks[-4:])):
        if int(t): out[f"num:R{i}"] = (None, [int(t)])
    return out


def folder_season(path):
    """the 'Season 2' the file sits in (from its folder's name), or None"""
    from tools import in_place as IP
    n = os.path.basename(os.path.dirname(os.path.normpath(path)))
    try: return IP.season_of(n)
    except Exception as _failed: logs.failed("learn_names.folder_season", _failed); return None


def old_title(path, show=""):
    """the episode's title as the old name has it, cleaned up ('aarm_101_the_switch' -> 'The Switch'), or ''"""
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", _stem(path))
    s = _JUNK.sub(" ", s)
    s = re.sub(r"[._]+", " ", s)
    s = R._SE.sub(" ", s); s = R._X.sub(" ", s); s = R._WORDS.sub(" ", s); s = _EPWORD.sub(" ", s)
    s = re.sub(r"(?<![0-9])\d{1,4}(?![0-9])", " ", s)
    words = [w for w in re.sub(r"\s+", " ", s).strip(" -–:").split(" ") if w]
    sh = [w for w in re.sub(r"[^A-Za-z0-9 ]+", " ", show).lower().split() if w]
    if sh and [re.sub(r"[^a-z0-9]", "", w.lower()) for w in words[:len(sh)]] == [re.sub(r"[^a-z0-9]", "", w) for w in sh]:
        words = words[len(sh):]                                              # the show's name at the front isn't part of the title
    t = " ".join(words).strip(" -–:")
    if len(re.sub(r"[^A-Za-z]", "", t)) < 2: return ""
    if t == t.lower():
        t = " ".join(w if (i and w in _SMALL) else w[:1].upper() + w[1:] for i, w in enumerate(t.split(" ")))
    return t


def _typed_code(new):
    stem = _stem(new); m = R._SE.search(stem)
    if not m: return None
    eps = [int(m.group(2))] + [int(x) for x in re.findall(r"E(\d{1,3})", m.group(3) or "", re.I)]
    return int(m.group(1)), eps, m


class Learner:
    def __init__(self): self.examples = []                       # (old, new): your renames, newest last

    def teach(self, old, new):
        """add one of your renames; False when it isn't an episode name (no S##E## in it)"""
        if not new or not _typed_code(new): return False
        self.examples = [e for e in self.examples if os.path.normcase(e[0]) != os.path.normcase(old)] + [(old, new)]
        return True

    def count(self): return len(self.examples)

    # ------------------------------------------------------------ what the examples prove
    def _shape(self, old, new):
        s, eps, m = _typed_code(new); stem = _stem(new); tail = stem[m.end():]
        seg = re.match(r"([A-Za-z])(?=[\s._-]|$)", tail)
        if seg: tail = tail[1:]
        tm = re.match(r"(\s*[-–:]\s*|\s+)(\S.*)$", tail)
        title = tm.group(2).strip() if tm else ""
        return {"before": stem[:m.start()], "sw": len(m.group(1)), "ew": len(m.group(2)), "title": title,
                "tsep": (tm.group(1) if tm and re.search(r"[-–:]", tm.group(1)) else " ") if tm else " ", "season": s, "eps": eps,
                "seg": bool(seg), "dir": os.path.dirname(new), "old_dir": os.path.dirname(old), "ext": os.path.splitext(new)[1]}

    def rule(self):
        ex = self.examples
        if not ex: return None
        shapes = [self._shape(o, n) for o, n in ex]; last = shapes[-1]
        ok = None; any_ok = set()                                       # which reading rules held in every example / in some
        for (o, _n_), sh in zip(ex, shapes):
            good = {k for k, (s, e) in readings(o).items() if e[:len(sh["eps"])] == sh["eps"] and (s is None or s == sh["season"])}
            ok = good if ok is None else ok & good; any_ok |= good
        rules = [r for r in ORDER if r in (ok or set())]
        spare = [r for r in ORDER if r in any_ok and r not in rules]    # held in some examples: used when the file has none of the sure ones
        file_season = all(readings(o).get(rules[0] if rules else "", (None, 0))[0] == sh["season"] for (o, _), sh in zip(ex, shapes)) if rules else False
        folder = all(folder_season(o) == sh["season"] for (o, _), sh in zip(ex, shapes))
        fixed = len({sh["season"] for sh in shapes}) == 1
        show = last["before"].strip(" -–._")
        derive = [bool(sh["title"]) and _n(sh["title"]) == _n(old_title(o, show)) for (o, _), sh in zip(ex, shapes)]
        titled = [bool(sh["title"]) for sh in shapes]
        same_dir = all(os.path.normcase(sh["dir"]) == os.path.normcase(sh["old_dir"]) for sh in shapes)
        return {"rules": rules, "spare": spare, "file_season": file_season, "folder_season": folder, "fixed_season": last["season"] if fixed else None,
                "show": show, "before": last["before"], "sw": last["sw"], "ew": last["ew"], "tsep": last["tsep"], "seg": last["seg"],
                "titled": titled[-1], "derive": derive[-1], "dir": None if same_dir else last["dir"], "season0": last["season"],
                "ext": last["ext"], "n": len(ex), "sure": len(ex) >= 2 and bool(rules)}

    # ------------------------------------------------------------ suggest
    def propose(self, path, title=None, rule=None):
        """(new path, notes) for another file, or (None, why)"""
        r = rule or self.rule()
        if not r: return None, "nothing learned yet"
        reads = readings(path); notes = []
        pick = ("code" if "code" in reads else None) or (next((k for k in r["rules"] if k in reads), None) or next((k for k in ("code", "comp", "comp4", "word") if k in reads), None)
                or next((k for k in r.get("spare", []) if k in reads), None))
        if not pick:
            one = [k for k in reads if k.startswith("num:")]
            if len({reads[k][1][0] for k in one}) == 1: pick = one[0]                  # a single number in the name: that's it
        if not pick: return None, "no episode number I can read in its name"
        s_file, eps = reads[pick]
        fs = folder_season(path)
        if s_file is not None:
            season = s_file
            if fs is not None and fs != s_file: notes.append(f"folder says season {fs}, the name says season {s_file}")
        elif fs is not None and (r["folder_season"] or r["fixed_season"] is None or fs == r["fixed_season"]): season = fs
        elif r["fixed_season"] is not None: season = r["fixed_season"]; notes.append(f"no season in the name: assumed season {season}")
        else: return None, "can't tell which season it is"
        if r["fixed_season"] is not None and fs is None and s_file is None: pass
        if not eps or not eps[0]: return None, "episode number 0"
        code = f"S{season:0{r['sw']}d}" + "".join(f"E{e:0{r['ew']}d}" for e in eps)
        if r["seg"] and pick in ("code",):
            stem = _stem(path); sm = R._SE.search(stem); sl = re.match(r"([A-Za-z])(?=[\s._-]|$)", stem[sm.end():]) if sm else None
            if sl: code += sl.group(1).upper()
        t = ""
        if r["titled"]:
            t = (title or "").strip() or (old_title(path, r["show"]) if r["derive"] else "")
        name = r["before"] + code + (r["tsep"] + t if t else "") + os.path.splitext(path)[1]
        folder = os.path.dirname(path)
        if r["dir"]:
            folder = r["dir"]
            if season != r["season0"]:
                parts = re.split(r"([\\/])", folder)
                parts = [R._SEASON_DIR.sub(lambda m: m.group(1) + f"{season:0{len(m.group(2))}d}", x) if x not in ("\\", "/") else x for x in parts]
                folder = "".join(parts)
        return os.path.join(folder, name), notes

    def propose_all(self, paths, titles=None):
        """suggestions for several files: ([(path, new, notes)], [(path, why it was left alone)]); two files for one episode are both left"""
        r = self.rule(); titles = titles or {}; out, skipped = [], []
        for p in paths:
            new, notes = self.propose(p, titles.get(p), r)
            if new is None: skipped.append((p, notes))
            else: out.append((p, new, notes))
        seen = {}
        for p, new, _ in out: seen.setdefault(os.path.normcase(new), []).append(p)
        final = []
        for p, new, notes in out:
            if len(seen[os.path.normcase(new)]) > 1:
                skipped.append((p, f"{os.path.basename(new)} would be the name of {len(seen[os.path.normcase(new)])} files (the same episode twice?)"))
            else: final.append((p, new, notes))
        return final, skipped
