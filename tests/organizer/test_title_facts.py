"""owner 2026-12-18: each video's show or movie facts (rating, audience, cast names) are found by the Organizer ahead of time and kept in the
HUB, where caption making reads them: bad words are heard again or masked by the title's audience, and the cast names are the model's hint."""
import json, os, types
import config as C
from tools import retro_tv_link as L, title_facts as TF
import caption_words as W


def test_who_a_title_is_for_and_what_captions_do_with_bad_words():
    assert W.audience_of("PG") == "family" and W.audience_of("G") == "family"
    assert W.audience_of("PG-13") == "general" and W.audience_of("R") == "adult"
    assert W.audience_of(None, ["Comedy", "Family"]) == "family" and W.audience_of(None, ["Drama"]) == "general"
    assert W.audience_of(None, [], adult_animation=True) == "adult" and W.audience_of() == "unknown"
    assert [W.word_rule(a) for a in ("family", "general", "adult", "unknown")] == ["rehear", "mask", "keep", "mask"]
    assert W.mask("What a cute pussy, you bitch!") == "What a cute p****, you b****!"
    assert W.mask("Pussycat, Moby Dick, hell, a stubborn ass") == "Pussycat, Moby Dick, hell, a stubborn ass", "whole words only"


def _program(tmp_path):
    base = tmp_path / "RetroTVEmulator"; (base / "assets" / "data" / "media_library").mkdir(parents=True)
    (base / "retro_config.json").write_text("{}")
    C.set("retro_tv.project", str(base))
    return base


def test_a_show_and_its_cast_are_kept_in_the_hub_once_for_every_episode(isolated, tmp_path, monkeypatch):
    _program(tmp_path)
    from tools import media as M
    calls = []
    monkeypatch.setattr(M, "show_info", lambda name, year=None: calls.append(name) or {"id": 83, "name": "The Simpsons", "genres": ["Comedy", "Family"]})
    monkeypatch.setattr(M, "web_json", lambda url, headers=None: calls.append(url) or [
        {"character": {"name": "Homer Simpson"}}, {"character": {"name": "Bart Simpson / Todd Flanders"}}, {"character": {"name": "Various voices"}}])
    folder = tmp_path / "TV Shows" / "The Simpsons"; folder.mkdir(parents=True)
    eps = []
    for n in (1, 2):
        p = folder / f"The Simpsons S01E0{n}.mkv"; p.write_bytes(os.urandom(4096)); eps.append(str(p))
    assert TF.note_videos(eps) == 2
    assert sum(1 for c in calls if "cast" in str(c)) == 1, "one cast lookup for the show"
    lib = L._hub()
    facts = lib.title_facts_for_path(L._hub_path(eps[1]))
    assert facts["title_key"] == "show:the simpsons" and facts["audience"] == "family"
    assert facts["names"] == ["Homer Simpson", "Bart Simpson", "Todd Flanders"]
    assert TF.note_videos(eps) == 0, "kept already: nothing is looked up again"


def test_a_movies_rating_decides_its_audience(isolated, tmp_path, monkeypatch):
    _program(tmp_path)
    from tools import media as M, lookup as LK, tidy as T
    monkeypatch.setattr(M, "movie_info", lambda name, year=None: {"id": 9, "title": "The Long Field", "year": 1979, "genres": ["Drama"]})
    monkeypatch.setattr(T, "_tmdb_rating", lambda tm: "R")
    monkeypatch.setattr(M, "_tmdb", lambda path: {"cast": [{"character": "Ruth", "order": 1}, {"character": "Abel", "order": 0}]})
    monkeypatch.setattr(LK, "film_facts", lambda name, year=None: None)
    p = tmp_path / "Movies" / "The Long Field (1979).mkv"; p.parent.mkdir(parents=True); p.write_bytes(os.urandom(4096))
    assert TF.note_videos([str(p)]) == 1
    facts = L._hub().title_facts_for_path(L._hub_path(str(p)))
    assert facts["content_rating"] == "R" and facts["audience"] == "adult" and facts["names"] == ["Abel", "Ruth"]


def test_a_family_line_is_heard_again_with_the_words_blocked_then_masked(monkeypatch):
    import media
    cue = types.SimpleNamespace(start=1.0, end=2.0, text="What a cute pussy.", word_list=[("What", 0.9), ("pussy.", 0.4)])
    read_with = []

    def fake_read(model, audio, language, beam, prompt=None, temperature=None, logprob_fallback=True, suppress_tokens=None):
        read_with.append(suppress_tokens)
        return [object()]
    monkeypatch.setattr(media, "_asr_read", fake_read)
    monkeypatch.setattr(media, "_asr_blocked_token_ids", lambda: [123, 456])
    monkeypatch.setattr(media, "_asr_split_segment", lambda seg, off: [types.SimpleNamespace(start=1.0, end=2.0, text="What a cute pussycat.", word_list=None)])
    import numpy as np
    out, reheard, masked = media._asr_blocked_words(None, np.zeros(16000 * 4, dtype=np.float32), 0.0, "en", [cue], "family")
    assert read_with == [[123, 456]] and reheard == 1 and masked == 0 and out[0].text == "What a cute pussycat."
    cue.text = "What a cute pussy."
    out, reheard, masked = media._asr_blocked_words(None, np.zeros(16000 * 4, dtype=np.float32), 0.0, "en", [cue], "general")
    assert reheard == 0 and masked == 1 and out[0].text == "What a cute p****."
    cue.text = "What a cute pussy."
    out, _r, _m = media._asr_blocked_words(None, np.zeros(16000 * 4, dtype=np.float32), 0.0, "en", [cue], "adult")
    assert out[0].text == "What a cute pussy."


def test_saved_captions_follow_the_titles_rule_when_shown(monkeypatch):
    import media
    monkeypatch.setattr(media, "caption_title_hints", lambda path: ("unknown", []))
    assert media._masked_saved({"cues": [[0, 1, "you bitch"], [1, 2, "hello"]]}, "x.mkv")["cues"] == [[0, 1, "you b****"], [1, 2, "hello"]]
    monkeypatch.setattr(media, "caption_title_hints", lambda path: ("adult", []))
    assert media._masked_cue_rows([[0, 1, "you bitch"]], "x.mkv") == [[0, 1, "you bitch"]]
    assert media._asr_hint_names(["Homer Simpson", "Bart"], ["bart", "Milhouse"]) == ["Homer Simpson", "Bart", "Milhouse"]


def test_voiced_characters_keep_their_names():
    assert TF._names(["Hogarth Hughes (voice)", "The Iron Giant (voice)", "Additional Voices (voice)", "Bart Simpson / Todd Flanders"]) == \
        ["Hogarth Hughes", "The Iron Giant", "Bart Simpson", "Todd Flanders"]


def test_a_wikidata_film_with_no_readable_names_is_skipped_not_a_crash(monkeypatch):
    from tools import lookup as LK
    monkeypatch.setattr(LK, "_wp_search", lambda *a, **k: [], raising=False)
    monkeypatch.setattr(LK, "_wd_text_search", lambda t: ["Q1"])
    monkeypatch.setattr(LK, "_search", lambda t, pat: [])
    monkeypatch.setattr(LK, "_entities", lambda ids, props: {"Q1": {}})
    assert LK.find_film("The Iron Giant", 1999) == (None, None)


def test_the_scrape_ends_with_its_covers_and_the_facts_follow_on_their_own_worker(monkeypatch, tmp_path):
    # owner 2026-12-18: "organizer videos scraping of a single folder never finished. the load bar hit 100% and then it seemed frozen"
    import threading, time
    from tools import scrapers as S
    gate, seen = threading.Event(), []
    monkeypatch.setattr(TF, "note_videos", lambda paths, stop=lambda: False: (gate.wait(5), seen.append(list(paths))))
    v = tmp_path / "Hook.mkv"; v.write_bytes(b"x")
    monkeypatch.setattr(S, "item_cover", lambda it: "cover.png")
    t0 = time.monotonic()
    assert S.scrape_items([("DVD", "Hook", str(v))]) == (0, 0, 0)
    assert time.monotonic() - t0 < 2, "the scrape does not wait for the facts"
    TF.note_videos_later([str(v)])
    gate.set()
    for _ in range(50):
        if TF._later["thread"] is None:
            break
        time.sleep(0.05)
    assert seen and all(batch.count(str(v)) == 1 for batch in seen if str(v) in batch), "looked up, once per batch"
    src = open(os.path.join(os.path.dirname(S.__file__), "tidy.py"), encoding="utf-8").read()
    assert "title_facts.note_videos_later(" in src and "title_facts.note_videos(" not in src


def test_the_builds_own_tmdb_key_is_used_unless_the_person_gives_theirs(tmp_path, monkeypatch):
    # owner 2026-12-18: "just do it and put the key in there" (as Kodi and Jellyfin do: a built-in key, and a box for your own)
    import sys, types
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "builtin_keys", types.SimpleNamespace(TMDB_API_KEY="built-in"))
    assert C.env("TMDB_API_KEY") == "built-in" and C.own_env("TMDB_API_KEY") == ""
    C.set_env("TMDB_API_KEY", "mine")
    assert C.env("TMDB_API_KEY") == "mine"
    C.set_env("TMDB_API_KEY", "")
    assert C.env("TMDB_API_KEY") == "built-in", "empty goes back to the build's own"
    monkeypatch.setitem(sys.modules, "builtin_keys", None)
    assert C.env("TMDB_API_KEY") == "", "a copy without the file (the public repo) has no key"
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    out = subprocess.run(["git", "check-ignore", "scripts/organizer/core/builtin_keys.py"], cwd=root, capture_output=True, text=True)
    assert out.returncode == 0, "the key file is never pushed"
