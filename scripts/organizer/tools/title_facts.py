"""title_facts.py: each video's show or movie facts, kept in the HUB ahead of time for spoken-word captions.

owner 2026-12-18: "pipeline it into the organizer that already finds the rating on movies on the list in advance" and "make sure the video has
this info already and is added to the HUB info and cached with everything else for the show so that it can be grabbed from the prep location
vs finding it". For each video the Organizer looks up (once per show or movie, kept in its own cache like every other lookup):

    a show    TVmaze: its genres (Children, Family, ...) and its cast's character names
    a movie   its US rating (TMDB with your key, else Wikidata), Wikidata's family and animation flags, and with a TMDB key its characters

and keeps them in the HUB: the show or movie in hub_title_facts, and on the video's own row its title key, rating and audience
(caption_words.audience_of). Caption making then reads them there (media.caption_title_hints) and looks nothing up.
"""
import os, re, threading, time
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import logs

log = logs.get(__name__)

try:
    import performance_governor as _gov
except ImportError as _gov_error:
    _gov = None
    logs.failed("title_facts: performance_governor", _gov_error)

# WARNING: the fallback numbers below must match ORGANIZER_TITLE_FACTS_DAYS and CAPTION_CAST_NAMES_MAX in performance_governor.py; they are used only when that module fails to import.
KEEP_DAYS = getattr(_gov, "ORGANIZER_TITLE_FACTS_DAYS", 30) if _gov is not None else 30
NAMES_MAX = getattr(_gov, "CAPTION_CAST_NAMES_MAX", 20) if _gov is not None else 20


def _norm(text): return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def title_key(kind, name, year=None):
    """show:<name> or movie:<name>|<year>, the key of hub_title_facts"""
    return f"show:{_norm(name)}" if kind == "show" else f"movie:{_norm(name)}|{year or ''}"


def _names(people):
    """character names, first billed first, each once; a character listed as two ("Bart Simpson / Todd Flanders") gives both"""
    out = []
    for n in people:
        # WARNING: Wine test 2026-12-18: TMDB writes an animated film's characters as "Hogarth Hughes (voice)"; the note goes, the name stays.
        text = re.sub(r"\s*\([^)]*\)", "", str(n or ""))
        for part in re.split(r"\s*/\s*|\s*&\s*", text):
            part = part.strip()
            if part and part.lower() not in {o.lower() for o in out} and not re.search(r"\b(various|himself|herself|narrator|additional voices?)\b", part, re.I):
                out.append(part)
    return out[:max(0, int(NAMES_MAX))]


def show_facts(name, year=None):
    """{kind, name, genres, names, rating, audience, source} for a TV show from TVmaze, or None when TVmaze doesn't know it"""
    from tools import media as M
    import caption_words
    show = M.show_info(name, year)
    if not show:
        return None
    key = f"tv:cast:{show['id']}"
    hit = M.cache().get(key)
    if hit and time.time() - hit.get("_at", 0) < KEEP_DAYS * 86400:
        cast = hit.get("names") or []
    else:
        data = M.web_json(f"{M.TVMAZE}/shows/{show['id']}/cast") or []
        cast = _names(((c.get("character") or {}).get("name")) for c in data)
        M.cache()[key] = {"_at": time.time(), "names": cast}; M.save_cache()
    return {"kind": "show", "name": show["name"], "genres": show.get("genres") or [], "names": cast, "rating": None,
            "audience": caption_words.audience_of(None, show.get("genres") or []), "source": "tvmaze"}


def movie_facts(name, year=None):
    """{kind, name, genres, names, rating, audience, source} for a movie: TMDB (with your key) for its rating and characters, Wikidata for
    the rating when TMDB has none and for the family and animation flags; None when neither knows it"""
    from tools import media as M, lookup as L, tidy as T
    import caption_words
    tm = M.movie_info(name, year)
    rating, names, source, genres = None, [], [], []
    if tm:
        rating = T._tmdb_rating(tm); genres = tm.get("genres") or []; source.append("tmdb")
        key = f"tmdb:cast:{tm['id']}"
        if key in M.cache():
            names = M.cache()[key]
        else:
            credits = M._tmdb(f"/movie/{tm['id']}/credits") or {}
            names = _names(c.get("character") for c in sorted(credits.get("cast") or [], key=lambda c: c.get("order", 999)))
            M.cache()[key] = names; M.save_cache()
    try:
        wd = L.film_facts(name, year) or {}
    except Exception as e:
        # WARNING: Wikidata not answering or answering oddly never loses what TMDB gave.
        log.info("Wikidata for %r: %s", name, e); wd = {}
    if wd:
        source.append("wikidata"); rating = rating or wd.get("rating"); genres = genres or wd.get("genres") or []
    if not tm and not wd:
        return None
    return {"kind": "movie", "name": (tm or {}).get("title") or wd.get("name") or name, "genres": genres, "names": names, "rating": rating,
            "audience": caption_words.audience_of(rating, genres, wd.get("family_film"), wd.get("animated"), wd.get("adult_animation")),
            "source": "+".join(source)}


def facts_for(path):
    """(title key, facts) for a video file, its show or movie named the Organizer's way (scrapers.what_video); (None, None) when nobody knows it"""
    from tools import scrapers
    kind, title, year, _season, _episode = scrapers.what_video(path)
    if kind == "episode":
        facts = show_facts(title)
        return (title_key("show", facts["name"]), facts) if facts else (None, None)
    facts = movie_facts(title, year)
    return (title_key("movie", facts["name"], year), facts) if facts else (None, None)


def note_videos(paths, stop=lambda: False):
    """Looks up and keeps in the HUB the show or movie facts of every video in paths the HUB has none for yet. Returns how many were kept."""
    from tools import retro_tv_link as link
    kept, seen = 0, {}
    for path in paths:
        if stop(): break
        try:
            if link.title_facts_kept(path): continue
            from tools import scrapers
            kind, title, year, _s, _e = scrapers.what_video(path)
            ask = (kind, _norm(title), year if kind != "episode" else None)
            if ask not in seen: seen[ask] = facts_for(path)
            key, facts = seen[ask]
            if key and link.save_title_facts(path, key, facts): kept += 1
        except Exception as e:
            log.warning("title facts for %s: %s", os.path.basename(path), e)
    if kept: log.info("Title facts (rating, audience, cast names) kept in the HUB for %d video(s)", kept)
    return kept


# WARNING: owner 2026-12-18 ("organizer videos scraping of a single folder never finished. the load bar hit 100% and then it seemed frozen"): the facts are looked up on a worker of their own after a scrape or an Organize run, so the run ends when its own work is done.
_later = {"paths": [], "thread": None}
_later_lock = threading.Lock()


def note_videos_later(paths):
    """note_videos for paths on one worker away from the run that asked; paths asked for while it works are taken in turn."""
    paths = [p for p in paths or () if p]
    if not paths:
        return
    with _later_lock:
        _later["paths"].extend(paths)
        if _later["thread"] is not None and _later["thread"].is_alive():
            return
        _later["thread"] = job_manager.thread("OrganizerTitleFacts", _later_loop, lane="organizer", loop=True)
        _later["thread"].start()


def _later_loop():
    while True:
        with _later_lock:
            batch, _later["paths"] = list(dict.fromkeys(_later["paths"])), []
            if not batch:
                _later["thread"] = None
                return
        log.info("Title facts: looking up %d video(s) away from the run that asked", len(batch))
        try:
            note_videos(batch)
        except Exception as e:
            log.warning("title facts for %d video(s): %s", len(batch), e)
