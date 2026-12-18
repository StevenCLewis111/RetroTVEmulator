"""caption_words.py: who a show or movie is for, and what spoken-word captions do with swear and sexual words for it.

owner 2026-12-18: "in a kids movie it said the word pussy. thats not ok" and "pipeline it into the organizer that already finds the rating
on movies on the list in advance". The Media Organizer works out each title's audience ahead of time (audience_of) and keeps it in the HUB
(hub_title_facts); caption making reads it from there (media.py) and does what word_rule says:

    family    G, PG, or a show TVmaze files under Children or Family: the line is heard again with these words blocked, so the model
              picks the word that was really said ("pussycat", "puzzle"); any still heard is masked
    general   PG-13, or a show or movie that is not for children: masked
    adult     R or NC-17: shown as heard
    unknown   nothing is known yet: masked
"""
import re

FAMILY_RATINGS = ("G", "PG")
GENERAL_RATINGS = ("PG-13",)
ADULT_RATINGS = ("R", "NC-17")
FAMILY_GENRES = ("children", "family", "kids", "preschool")

# WARNING: whole words only, so "Dick" (a name), "cock-a-doodle", "ass" (a donkey), "hell" and "damn" are never touched; a word here is one no
# WARNING: G or PG title says and the caption model often hears in its place ("pussycat" -> "pussy", "fudge" -> "fuck").
BLOCKED_WORDS = (
    "fuck", "fucks", "fucked", "fucker", "fuckers", "fucking", "fuckin", "motherfucker", "motherfuckers", "motherfucking",
    "shit", "shits", "shitty", "shitting", "bullshit", "horseshit", "bitch", "bitches", "bitching", "son-of-a-bitch",
    "asshole", "assholes", "cunt", "cunts", "pussy", "pussies", "cock", "cocks", "cocksucker", "dickhead", "twat",
    "whore", "whores", "slut", "sluts", "goddamn", "goddamned", "jackass", "dumbass", "bastard", "bastards",
    "nigger", "niggers", "nigga", "faggot", "faggots", "fag", "retard", "retarded", "tits", "boobs", "dildo", "blowjob", "porn",
)
_BLOCKED = set(BLOCKED_WORDS)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]*")


def audience_of(rating=None, genres=(), family_film=False, animated=False, adult_animation=False):
    """family, general, adult or unknown for a title: a movie's US rating first; else a show's or movie's genres and Wikidata's family flags."""
    r = (rating or "").upper()
    if r in FAMILY_RATINGS:
        return "family"
    if r in ADULT_RATINGS:
        return "adult"
    if r in GENERAL_RATINGS:
        return "general"
    if adult_animation:
        return "adult"
    low = {str(g).lower() for g in genres or ()}
    if family_film or low & set(FAMILY_GENRES):
        return "family"
    if low:
        return "general"
    return "unknown"


def word_rule(audience):
    """What captions do with BLOCKED_WORDS for an audience: 'rehear' (then mask), 'mask' or 'keep'."""
    if audience == "family":
        return "rehear"
    if audience == "adult":
        return "keep"
    return "mask"


def _core(word):
    return word.lower().strip("'-")


def blocked_in(text):
    """The BLOCKED_WORDS in a caption's text, in order (lower case)."""
    return [_core(m.group(0)) for m in _WORD_RE.finditer(text or "") if _core(m.group(0)) in _BLOCKED]


def mask(text):
    """The text with each BLOCKED_WORDS word shown as its first letter and stars ('pussy' -> 'p****'); the rest untouched."""
    def one(m):
        w = m.group(0)
        if _core(w) not in _BLOCKED:
            return w
        lead = len(w) - len(w.lstrip("'-"))
        body = w[lead:]
        return w[:lead] + body[0] + "*" * (len(body) - 1)
    return _WORD_RE.sub(one, text or "")


def token_spellings():
    """The spellings whose single tokens are blocked on the second read: each word as it starts a line and inside one, small and capital."""
    out = []
    for w in BLOCKED_WORDS:
        for s in (w, w.capitalize()):
            out += [s, " " + s]
    return out
