"""caption_words.py: who a show or movie is for, and what spoken-word captions do with swear and sexual words for it.

owner 2026-12-18: "in a kids movie it said the word pussy. thats not ok" and "pipeline it into the organizer that already finds the rating
on movies on the list in advance". The Media Organizer works out each title's audience ahead of time (audience_of) and keeps it in the HUB
(hub_title_facts); caption making reads it from there (media.py) and does what words_for says:

    family    G, PG, or a show TVmaze files under Children or Family: every BLOCKED_WORDS word is corrected
    general   PG-13, or a show or movie that is not for children: the strong words are corrected; the MILD_WORDS (shit, bitch, goddamn ...)
              are shown as heard
    unknown   nothing is known yet: as general
    adult     R or NC-17: shown as heard

Corrected (owner 2026-12-28: "if its PG it should know its PG and correct itself if it thinks it said fuck or pussy or other bad words like
that, and find a different guess for that word. in pg 13 same way but they say stuff like shit, damn, god damn ... should be written as
heard but know its not fuck, pussy"): the line is heard again with those words blocked, so the model picks the word that was really said
("pussycat", "puzzle"); one still heard is left out of the line, never starred (owner 2026-12-27: "i dont want my swear words bleeped out,
i want them not there bc they dont belong").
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
# WARNING: owner 2026-12-28: the words a PG-13 title says ("shit, damn, god damn, and stuff like that"); "damn" and "hell" are never in BLOCKED_WORDS at all.
MILD_WORDS = (
    "shit", "shits", "shitty", "shitting", "bullshit", "horseshit", "bitch", "bitches", "bitching", "son-of-a-bitch",
    "goddamn", "goddamned", "asshole", "assholes", "jackass", "dumbass", "bastard", "bastards",
)
_BLOCKED = set(BLOCKED_WORDS)
_STRONG = _BLOCKED - set(MILD_WORDS)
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


def words_for(audience):
    """The BLOCKED_WORDS a title of this audience never says, so a caption holding one is corrected: all of them for a family title, the strong
    ones (not MILD_WORDS) for a general or unknown one, none for an adult one."""
    if audience == "family":
        return _BLOCKED
    if audience == "adult":
        return frozenset()
    return _STRONG


def word_rule(audience):
    """'rehear' when a title of this audience has words to correct (words_for), 'keep' when it says them all."""
    return "rehear" if words_for(audience) else "keep"


def _core(word):
    return word.lower().strip("'-")


def blocked_in(text, audience="family"):
    """The words in a caption's text that its title's audience never says (words_for), in order (lower case)."""
    words = words_for(audience)
    return [_core(m.group(0)) for m in _WORD_RE.finditer(text or "") if _core(m.group(0)) in words]


def drop(text, audience="family"):
    """The text with each word its title's audience never says left out and the spaces and stops around it tidied ('What a cute pussy, you
    bitch!' -> 'What a cute, you!' for a family title); "" when nothing but stops is left."""
    words = words_for(audience)
    out = _WORD_RE.sub(lambda m: "" if _core(m.group(0)) in words else m.group(0), text or "")
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    out = re.sub(r"[,;:](?=[,.!?;:])", "", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    out = re.sub(r"^[,.;:!?\-\s]+", "", out)
    return out if re.search(r"[A-Za-z0-9]", out) else ""


def clean(text, audience):
    """What a caption shows for its title's audience: the words that audience never says left out (drop), the rest as heard."""
    return drop(text, audience) if blocked_in(text, audience) else text


def token_spellings(audience="family"):
    """The spellings whose single tokens are blocked on the second read for a title of this audience: each word it never says (words_for) as it
    starts a line and inside one, small and capital."""
    out = []
    words = words_for(audience)
    for w in [w for w in BLOCKED_WORDS if w in words]:
        for s in (w, w.capitalize()):
            out += [s, " " + s]
    return out
