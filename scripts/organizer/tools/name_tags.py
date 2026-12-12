"""
name_tags.py: take the release tags out of a video or music file name, leaving just the title.

    The.Matrix.1999.REMASTERED.2160p.UHD.BluRay.x265.10bit.HDR10+.DTS-HD.MA.7.1-SWTYBLZ  ->  The Matrix
    Dune.Part.Two.2024.IMAX.WEB-DL.DDP5.1.Atmos.DV.HDR.H.265-FLUX                        ->  Dune Part Two
    [HorribleSubs] Some Anime - 01 [1080p]                                               ->  Some Anime - 01
    01 - Artist - Song Title (Radio Edit) [320kbps] [FLAC 24bit 96kHz]                   ->  01 - Artist - Song Title

Two kinds of tag:
  STRONG  never part of a real title (1080p, WEB-DL, x265, HDR10+, DTS-HD MA, Atmos, REMUX, 320kbps, FLAC…). The name is
          cut at the first one (and at the release year), so whatever follows (more tags, the release group) goes too.
  WEAK    real words or tiny abbreviations that are tags only in the right place (Live, Clean, Demo, CAM, TS, HD, SD, DV,
          ENG, SPA, CD, LP, Web, 5.1…). They're removed inside brackets, after " - " at the end, and from the end of a
          name once a strong tag or the year showed it's a release name. "Live Free or Die Hard" and "Cam" stay whole.
"""
import re
import logs                                   # (logs.failed: a failure carried past is written down once)

S = r"[\s._\-]?"                       # what sits between the parts of a tag: "WEB-DL", "WEB.DL", "WEB DL", "WEBDL"
def _alt(*parts): return "(?:" + "|".join(parts) + ")"

SOURCE = _alt(rf"web{S}dl", rf"web{S}rip", rf"blu{S}ray", "bluray", r"bd(?:rip|remux|r)?(?=\b|[\s._-])", "brrip", "bdmv", rf"dvd{S}rip",
              "dvdscr", rf"dvd{S}r", "dvd(?:5|9)", rf"hd{S}tv(?:rip)?", "hdrip", "pdtv", "sdtv", "tvrip", "vhsrip", "satrip", "ppvrip",
              rf"hd{S}cam", "camrip", "telesync", "telecine", "hdts", "screener", "remux", "amzn", r"nf(?=[\s._-]web)", "dsnp", "hmax",
              "atvp", "hulu")
RES = _alt(r"\d{3,4}[pi]", r"[48]k", "uhd", "fhd", "qhd")
VCODEC = _alt(rf"x{S}26[45]", rf"h{S}26[45]", "avc", "hevc", "av1", "vp9", "xvid", "divx", rf"mpeg{S}[24]")
RANGE = _alt(r"hdr10(?:\+|plus)?", "hdr", rf"dolby{S}vision", "dovi", "hlg", rf"1[02]{S}bit", rf"8{S}bit", rf"16{S}bit", rf"24{S}bit")
ACODEC = _alt(rf"e?ac{S}3", rf"dd(?:p|\+)?{S}[257][.\s]?[01](?:{S}atmos)?", rf"aac{S}[257][.\s]?[01]", rf"ddp{S}[257]", "ddp", rf"dts(?:{S}(?:hd|x|es|hra))?(?:{S}ma)?", rf"true{S}hd",
              "atmos", "flac", "alac", "aac(?:lc)?", "mp3", "opus", "lpcm", "pcm", "aiff", "wav", "ogg", "vorbis", "m4a")
EDITION = _alt(rf"extended(?:{S}(?:edition|cut|version))?", rf"directors?'?s?{S}cut", r"dc(?=[\s._-]\d{3,4}p)", "unrated", "uncut",
               r"imax(?:[\s._-]?enhanced)?", rf"criterion(?:{S}collection)?", "remastered", "remaster", "repack", "rerip", "proper",
               rf"special{S}edition", rf"anniversary{S}edition", rf"ultimate{S}edition", rf"final{S}cut", r"open[\s._-]?matte")
LANG = _alt(rf"dual{S}audio", "dual", rf"multi(?:{S}subs?)?", "dubbed", "subbed", "hardcoded", "hardsubs?", "softsubs?", "msubs?", "esubs?")
MUSIC = _alt(r"\d{2,3}" + S + "kbps", "cbr", "vbr", r"\d{2,3}(?:\.\d)?" + S + "khz", "cdrip", "sacd", "vinyl(?:rip)?",
             r"\d{2,3}" + S + "bit")
STRONG = re.compile(r"(?<![a-z0-9])" + _alt(SOURCE, RES, VCODEC, RANGE, ACODEC, EDITION, LANG, MUSIC) + r"(?![a-z0-9])", re.I)
TECH = re.compile(r"(?<![a-z0-9])" + _alt(SOURCE, RES, VCODEC, RANGE, ACODEC, MUSIC) + r"(?![a-z0-9])", re.I)   # never a word

WEAK_WORDS = _alt("web", "cam", "ts", "scr", "hd", "sd", "dv", "hc", "eng(?:lish)?", "spa(?:nish)?", "fre(?:nch)?", "ger(?:man)?",
                  "ita(?:lian)?", "jap(?:anese)?", "rus", "kor", "chi", "por", "subs?", "theatrical", "limited", "internal", "festival",
                  r"[257]\.[01](?:ch)?", "ch", "cd", "lp", "dat", "cassette", "v0", "v2", "v1", "stereo", "mono", "readnfo", "nfofix",
                  "complete", "retail", "hq", "lq", "rip", "full")
WEAK = re.compile(r"(?<![a-z0-9])" + WEAK_WORDS + r"(?![a-z0-9])", re.I)

# versions of a song (or edition notes): removed only in brackets or after a final " - "
VERSION = re.compile(r"(?:remix|radio\s*edit|extended\s*(?:mix|version)|original\s*mix|club\s*mix|dub\s*mix|instrumental|"
                     r"a\s*cappella|acapella|acoustic(?:\s*version)?|live(?:\s+(?:version|at\b.*|from\b.*|in\b.*))?|demo(?:\s*version)?|"
                     r"explicit(?:\s*version)?|clean(?:\s*version)?|clean|remaster(?:ed)?(?:\s*\d{4})?|\d{4}\s*remaster(?:ed)?|"
                     r"single\s*version|album\s*version|mono|stereo|bonus\s*track|official\s*(?:music\s*)?video|official\s*audio|"
                     r"lyrics?(?:\s*video)?|visuali[sz]er|audio|video|hd|hq|4k|explicit|edit|version|mix|feat\.?.*|ft\.?.*)", re.I)

YEAR = re.compile(r"(?<![0-9])(?:19[2-9]\d|20[0-3]\d)(?![0-9])")
BRACKETS = re.compile(r"[\[({]([^\[\](){}]*)[\])}]")

def _is_tag_text(inner):
    """is what's in these brackets just tags (or a year, a release group, a version)?"""
    t = inner.strip()
    if not t: return True
    if VERSION.fullmatch(t) or YEAR.fullmatch(t): return True
    left = YEAR.sub(" ", WEAK.sub(" ", STRONG.sub(" ", t)))
    left = re.sub(r"[\s._,;+&-]+", "", left)
    return not left or (bool(STRONG.search(t)) and len(left) <= 12)

def _cut_point(s):
    """where the tags start: the first strong tag or the release year, if there's a title before it.
    The release year is the one in brackets, else the LAST year with a title before it:
    'Blade Runner 2049 (2017)' and 'Blade.Runner.2049.2017.1080p' keep 2049; '2001.A.Space.Odyssey.1968' keeps 2001."""
    cut = len(s)
    m = STRONG.search(s)
    if m and re.search(r"[A-Za-z0-9]", s[:m.start()]): cut = m.start()
    years = [y for y in YEAR.finditer(s[:cut]) if re.search(r"[A-Za-z0-9]", s[:y.start()])]
    boxed = [y for y in years if y.start() > 0 and s[y.start() - 1] in "([{"]
    if boxed: cut = min(cut, boxed[0].start())
    elif years:
        last = years[-1]
        r = re.search(r"(?<![0-9])(?:19|20)\d\d\s*[-–]\s*$", s[:last.start()])  # "1940-1958": the range starts it
        cut = min(cut, r.start() if r and re.search(r"[A-Za-z0-9]", s[:r.start()]) else last.start())
    for o, c in ("()", "[]", "{}"):                                        # never stop inside brackets: "(Official 4K Video)"
        if s[:cut].count(o) > s[:cut].count(c): cut = s.rfind(o, 0, cut)
    return cut

# ---------------------------------------------------------------- uploaders and tags she learns
# What comes after a release tag is the uploader or more tags, even when she doesn't know the word. Words that clearly
# aren't English (RARBG, xXMovieKingXx, Gigglebox99, JoeBob) are remembered, so the next name that ends with one loses it
# even with no tag in front ("Up JoeBob" -> "Up"). Plain words (Movies, Collection, Uploads…) are never learned.
_learned = None

def _known():
    global _learned
    if _learned is None:
        try:
            import config as C; _learned = {w.lower() for w in (C.get("media.uploaders") or [])}
        except Exception as _failed: logs.failed("name_tags._known", _failed); _learned = set()
    return _learned

def _handle(w):
    """does this look like a name someone made up (not a word)? letters and digits mixed, CamelCase or ALLCAPS"""
    if len(w) < 3 or w.isdigit() or YEAR.fullmatch(w): return False
    if STRONG.fullmatch(w) or WEAK.fullmatch(w): return False
    return bool(re.search(r"[A-Za-z]", w) and re.search(r"\d", w)) or bool(re.search(r"[a-z][A-Z]", w)) or \
           (w.isupper() and len(w) >= 3 and w.isalpha() and len(w) <= 10)

def _learn_tail(tail):
    words = [w for w in re.split(r"[\s._\-\[\](){},;+&|]+", tail) if w and w.lower() not in ("by", "from", "uploaded", "upload", "rip", "ripped")]
    new = [w for w in words if _handle(w) and w.lower() not in _known()]
    if not new: return
    _known().update(w.lower() for w in new)
    try:
        import config as C
        C.set("media.uploaders", sorted(_known())[-500:])
    except Exception as _failed: logs.failed("name_tags._learn_tail", _failed)

def _drop_known_tail(s):
    """'Up JoeBob' / 'Up - RARBG' / 'Up by JoeBob' -> 'Up' (when she's seen that uploader before)"""
    known = _known()
    if not known: return s
    while True:
        m = re.search(r"(?:[\s._\-]+(?:by|from)?[\s._\-]*)([A-Za-z0-9]+)\s*$", s)
        if not m or m.group(1).lower() not in known or not re.search(r"[A-Za-z0-9]", s[:m.start()]): return s
        s = s[:m.start()]

MOJIBAKE = re.compile("[\u221a\u00c3\u00c2\u00e2][\u0080-\u00ff\u2018-\u203a\u2020-\u2122\u0152-\u0192\u02c6-\u02dc\u00a0-\u00ff]")

def fix_mojibake(s):
    """'AmÃ©lie' or 'Am√©lie' (UTF-8 read as the wrong code page) -> 'Amélie'. Leaves good names alone."""
    if not s or not MOJIBAKE.search(s): return s
    for page in ("cp1252", "mac_roman", "latin-1"):
        try: fixed = s.encode(page).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError): continue
        if not MOJIBAKE.search(fixed): return fixed
    return s

ACRONYM = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]\.){2,}(?:[A-Za-z](?![A-Za-z0-9]))?")

def strip_release(name, kind="video"):
    """the title, without release tags. kind='music' also drops song versions ('(Radio Edit)', '- Live')."""
    s = fix_mojibake(name.strip())
    if kind == "music":                                                   # "(Official 4K Video)", "[Lyric Video]"
        s = re.sub(r"\s*[\[(][^\[\]()]*\b(?:official|lyrics?|visuali[sz]er|music\s*video|audio\s*only)\b[^\[\]()]*[\])]", " ", s, flags=re.I)
    s = re.sub(r"^\s*[\[(][^\[\]()]*[\])]\s*", lambda m: "" if _is_tag_text(m.group(0)[1:-1]) or "[" in m.group(0) else m.group(0), s)
    if kind != "music":                                                   # "Shrek (DVDrip) Gigglebox Uploads": the name ends at the
        for m in BRACKETS.finditer(s):                                    # first tag, even in brackets; what follows is the
            inner = m.group(1).strip()                                    # uploader or more tags, recognised or not
            if inner and re.search(r"[A-Za-z0-9]", s[:m.start()]) and _is_tag_text(inner) and \
                    (STRONG.search(inner) or YEAR.fullmatch(inner) or WEAK.search(inner)):
                _learn_tail(s[m.end():]); s = s[:m.start()]; break
    s = BRACKETS.sub(lambda m: " " if _is_tag_text(m.group(1)) else m.group(0), s)
    if STRONG.search(name) or YEAR.search(name):                          # a release group in brackets at the end: [YTS.MX]
        s = re.sub(r"\s*[\[(][A-Za-z0-9.\-]{2,15}[\])]\s*$", "", s)
    tagged = bool(STRONG.search(s)) or bool(re.search(r"[._]", s) and YEAR.search(s))
    cut = _cut_point(s)
    found_cut = cut < len(s)
    if found_cut and kind != "music": _learn_tail(s[cut:])
    s = s[:cut]
    if kind != "music": s = _drop_known_tail(s)
    keep = {}                                                             # S.W.A.T / S.H.I.E.L.D keep their dots
    def hold(m):
        k = f"\x00{len(keep)}\x00"; keep[k] = m.group(0).rstrip("."); return k + "."
    s = ACRONYM.sub(hold, s) if re.search(r"\w\.\w", s) and " " not in s.strip() else s
    if " " not in s.strip():                                              # The.Matrix -> The Matrix, Fast.&.Furious -> Fast & Furious
        s = re.sub(r"(?<=\S)[._](?=\S)", " ", s)
    s = re.sub(r"(?<=[A-Za-z0-9])[._](?=[A-Za-z0-9])|_", " ", s)            # (5.1 already gone)
    for k, v in keep.items(): s = s.replace(k, v)
    s = TECH.sub(" ", s) if not found_cut else s                          # ("Extended Family" keeps "Extended")
    if kind == "music":
        s = re.sub(r"\s+[-–—]\s+(" + VERSION.pattern + r")\s*$", "", s, flags=re.I)
    if found_cut or tagged:                                               # trailing weak tags of a release name
        while True:
            t = re.sub(r"[\s.\-–_,]+$", "", s)
            m = re.search(r"(?<![a-z0-9])" + WEAK_WORDS + r"$", t, re.I)
            if not m or not t[:m.start()].strip(): break
            s = t[:m.start()]
    s = re.sub(r"\s+-[A-Za-z0-9]*[a-z][A-Z][A-Za-z0-9]*$|\s+-[A-Z0-9]{3,}$", "", s)   # a release group: " -DEPRiVED", " -FLUX"
    s = re.sub(r"\s+M\d{2}$", "", s)                                           # "The Brave Little Toaster M01": movie 01
    s = re.sub(r"\s+", " ", s).strip(" -–.,_+&")
    return s or name.strip()
