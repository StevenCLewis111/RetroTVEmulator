"""0.12.33: a name ends at the first release tag, even in brackets; what follows is the uploader or more tags"""
import os, sys
import pytest
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "organizer")
sys.path[:0] = [HERE, os.path.join(HERE, "core")]
from tools.name_tags import strip_release as clean
import config as C


@pytest.mark.parametrize("raw,want", [
    ("Shrek (DVDrip) Gigglebox Uploads", "Shrek"),
    ("Shrek (2001) (DVDrip) xXMovieKingXx", "Shrek"),
    ("Up [1080p] By JoeBob", "Up"),
    ("Shrek (2001) Gigglebox", "Shrek"),
    ("The Matrix (1999) [BluRay] [YTS.MX] extra words", "The Matrix"),
    ("Coco.2017.DVDrip.Gigglebox99.Uploads", "Coco"),
    ("Blade Runner 2049 (2017)", "Blade Runner 2049"),
    ("Iron Man Movies", "Iron Man Movies"),
    ("Live Free or Die Hard", "Live Free or Die Hard"),
])
def test_cut_at_the_first_tag(raw, want):
    assert clean(raw) == want


def test_uploaders_are_learned_and_dropped_next_time():
    assert clean("Cars (DVDrip) JoeBob") == "Cars"
    assert "joebob" in (C.get("media.uploaders") or [])
    assert clean("Up JoeBob") == "Up" and clean("Up by JoeBob") == "Up"


def test_plain_words_are_never_learned():
    clean("Shrek (DVDrip) Movies Collection Uploads")
    assert not ({"movies", "collection", "uploads"} & set(C.get("media.uploaders") or []))
    assert clean("Iron Man Movies") == "Iron Man Movies"


