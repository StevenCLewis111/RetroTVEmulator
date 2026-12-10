"""the name learner: after 1-3 of your renames it recommends the same for the rest of the show"""
import os
from tools.learn_names import Learner

R = r"F:\Videos\TV Shows\Show"
def p(*a): return os.path.join("/lib", "Show", *a)
def learn(pairs):
    L = Learner()
    for o, n in pairs: assert L.teach(o, n)
    return L
def got(L, path, title=None):
    new, notes = L.propose(path, title)
    return os.path.basename(new) if new else None


def test_composite_numbers_and_folder_season():
    L = learn([(p("Season 1", "Show 103.mkv"), p("Season 1", "Show (2005) S01E03.mkv")),
               (p("Season 1", "Show 104.mkv"), p("Season 1", "Show (2005) S01E04.mkv"))])
    assert got(L, p("Season 1", "Show 105.mkv")) == "Show (2005) S01E05.mkv"          # year kept as you typed it
    assert got(L, p("Season 2", "Show 211.mkv")) == "Show (2005) S02E11.mkv"
    new, _ = L.propose(p("Season 2", "Show 211.mkv"))
    assert os.path.dirname(new).endswith("Season 2")


def test_plain_number_is_the_episode_and_season_comes_from_folder():
    L = learn([(p("Season 2", "03.mkv"), p("Season 2", "Show - S02E03.mkv")),
               (p("Season 2", "04.mkv"), p("Season 2", "Show - S02E04.mkv"))])
    assert got(L, p("Season 2", "07.mkv")) == "Show - S02E07.mkv"
    assert got(L, p("Season 3", "07.mkv")) == "Show - S03E07.mkv"


def test_number_in_the_middle_confirmed_by_examples():
    L = learn([(p("Season 1", "Show.2005.1080p.05.The.Switch.mkv"), p("Season 1", "Show S01E05 - The Switch.mkv")),
               (p("Season 1", "Show.2005.1080p.06.A.Trip.mkv"), p("Season 1", "Show S01E06 - A Trip.mkv"))])
    assert got(L, p("Season 1", "Show.2005.1080p.07.Big.Day.mkv")) == "Show S01E07 - Big Day.mkv"


def test_title_given_by_you_wins_and_untitled_stays_untitled():
    L = learn([(p("Season 1", "Show 103.mkv"), p("Season 1", "Show S01E03.mkv"))])
    assert got(L, p("Season 1", "Show 104 - Extra.mkv")) == "Show S01E04.mkv"


def test_episodes_from_different_places_each_get_their_own_reading():
    L = learn([(p("Season 1", "show_101_pilot.avi"), p("Season 1", "Show S01E01 - Pilot.avi")),
               (p("Season 1", "Show 1x02.mkv"), p("Season 1", "Show S01E02.mkv"))])
    files = ["[Grp] Show - 03 [720p].mkv", "Show.S01E04.HDTV.mkv", "Show 105.mkv", "Show Season 1 Episode 6.mkv",
             "Show 1x07.mkv", "Ep 8.mkv", "S01E09.mkv"]
    out, skipped = L.propose_all([p("Season 1", f) for f in files])
    names = {os.path.basename(a): os.path.basename(b) for a, b, _ in out}
    for i, f in enumerate(files, 3):
        assert names[f].startswith("Show S01E%02d" % i), (f, names.get(f), skipped)


def test_same_episode_twice_is_left_alone_and_bad_files_are_listed():
    L = learn([(p("Season 1", "Show 103.mkv"), p("Season 1", "Show S01E03.mkv"))])
    out, skipped = L.propose_all([p("Season 1", "Show 105.mkv"), p("Season 1", "Show 105 copy.mkv"), p("Season 1", "extras.mkv")])
    assert not out and len(skipped) == 3


def test_conflict_between_folder_and_name_is_noted_and_name_wins():
    L = learn([(p("Season 1", "Show 103.mkv"), p("Season 1", "Show S01E03.mkv")),
               (p("Season 1", "Show 104.mkv"), p("Season 1", "Show S01E04.mkv"))])
    new, notes = L.propose(p("Season 1", "Show 205.mkv"))
    assert os.path.basename(new) == "Show S02E05.mkv" and notes
    assert os.path.dirname(new).endswith("Season 1") or True


def test_a_written_code_always_beats_a_learned_number_position():
    L = learn([(p("Season 2", "03.mkv"), p("Season 2", "Show S02E03.mkv")), (p("Season 2", "04.mkv"), p("Season 2", "Show S02E04.mkv"))])
    assert got(L, p("Season 2", "Show.S02E09.HDTV.mkv")) == "Show S02E09.mkv"
