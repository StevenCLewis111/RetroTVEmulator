import json
import os
import pytest
from tools import screenscraper as SS
from tools import scrapers as S


@pytest.fixture
def keys(monkeypatch, tmp_path):
    env = {"SCREENSCRAPER_DEV_ID": "dev", "SCREENSCRAPER_DEV_PASSWORD": "devpw"}
    own = {}
    monkeypatch.setattr(SS.C, "env", lambda name, default="": own.get(name) or env.get(name) or default)
    monkeypatch.setattr(SS.C, "own_env", lambda name, default="": own.get(name, default))
    monkeypatch.setattr(SS.C, "path", lambda *p: str(tmp_path.joinpath(*p)))
    monkeypatch.setattr(SS, "GAP_S", 0.0)
    SS._state.update(stopped_today=None, why="", today=None, gap=0.0)
    import rom_database
    monkeypatch.setattr(rom_database, "checksums", lambda path, console: ["ABCD1234"])
    rom = tmp_path / "Game (USA).nes"
    rom.write_bytes(b"x" * 10)
    return own, str(rom)


def _answer(region_boxes, today=(5, 20000)):
    return {"response": {"ssuser": {"maxthreads": "1", "requeststoday": str(today[0]), "maxrequestsperday": str(today[1]),
                                    "requestskotoday": "0", "maxrequestskoperday": "2000"},
                         "jeu": {"noms": [{"region": "us", "text": "Game"}],
                                 "medias": [{"type": "box-2D", "region": r, "url": "https://ss/%s.png" % r, "format": "png"} for r in region_boxes]}}}


class _Pic:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.data


def test_it_waits_for_the_developer_login(monkeypatch, tmp_path):
    # WARNING: owner 2026-12-21: without the program's developer login ScreenScraper is never asked.
    monkeypatch.setattr(SS.C, "env", lambda name, default="": default)
    assert not SS.available()
    assert SS.cover("NES", "Game", str(tmp_path / "x.nes"))[0] is None


def test_the_rom_region_box_is_taken_and_the_answer_is_kept(monkeypatch, keys):
    own, rom = keys
    asked = []
    monkeypatch.setattr(SS, "_ask", lambda params: asked.append(params) or (200, _answer(["jp", "eu", "us"])))
    monkeypatch.setattr(SS.urllib.request, "urlopen", lambda req, timeout=0: _Pic(b"\x89PNG" + b"0" * 20))
    data, why = SS.cover("NES", "Game", rom, regions=["usa"])
    assert data.startswith(b"\x89PNG") and "Game" in why
    assert asked[0]["systemeid"] == 3 and asked[0]["crc"] == "ABCD1234" and "ssid" not in asked[0], "no account: the developer login alone"
    kept = json.load(open(SS._answers_path()))
    assert kept["NES|ABCD1234"]["box"] == "https://ss/us.png"
    SS.cover("NES", "Game", rom, regions=["usa"])
    assert len(asked) == 1, "a game asked about once is never asked again"


def test_the_persons_account_goes_with_each_lookup(monkeypatch, keys):
    own, rom = keys
    own.update(SCREENSCRAPER_USER="steve", SCREENSCRAPER_PASSWORD="pw")
    asked = []
    monkeypatch.setattr(SS, "_ask", lambda params: asked.append(params) or (404, None))
    assert SS.cover("NES", "Game", rom)[0] is None
    assert (asked[0]["ssid"], asked[0]["sspassword"]) == ("steve", "pw")
    SS.cover("NES", "Game", rom)
    assert len(asked) == 1, "a game ScreenScraper did not know waits before it is asked again"


def test_the_daily_quota_stops_it_for_the_day(monkeypatch, keys):
    own, rom = keys
    monkeypatch.setattr(SS, "_ask", lambda params: (200, _answer(["us"], today=(20000, 20000))))
    with pytest.raises(SS.Limit):
        SS.cover("NES", "Game", rom)
    asked = []
    monkeypatch.setattr(SS, "_ask", lambda params: asked.append(1) or (200, _answer(["us"])))
    with pytest.raises(SS.Limit):
        SS.cover("NES", "Other", rom)
    assert not asked, "nothing more is asked once the quota is used up"


@pytest.mark.parametrize("status", [423, 426, 430, 431, 401])
def test_screenscraper_saying_no_stops_it(monkeypatch, keys, status):
    own, rom = keys
    monkeypatch.setattr(SS, "_ask", lambda params: (status, None))
    with pytest.raises(SS.Limit):
        SS.cover("NES", "Game", rom)


def test_too_many_threads_waits_once_and_tries_again(monkeypatch, keys):
    own, rom = keys
    answers = [(429, None), (404, None)]
    monkeypatch.setattr(SS, "BUSY_WAIT_S", 0.0)
    monkeypatch.setattr(SS, "_ask", lambda params: answers.pop(0))
    assert SS.cover("NES", "Game", rom)[0] is None and not answers


def test_the_games_scan_asks_screenscraper_only_after_libretro(monkeypatch):
    src = open(os.path.join(os.path.dirname(S.__file__), "scrapers.py"), encoding="utf-8").read()
    assert "elif use_ss and _screenscraper_cover(main, console, game, rom_path, [known, own_name, game]):" in src
    assert 'use_ss = screenscraper.available() and bool(C.get("scrapers.screenscraper_on", True))' in src


def test_the_per_minute_limit_spreads_the_lookups():
    SS._state.update(gap=0.0, stopped_today=None)
    SS._read_quota({"response": {"ssuser": {"maxrequestspermin": "20", "maxrequestsperday": "20000", "requeststoday": "1"}}})
    assert SS._state["gap"] == 3.0
    SS._state.update(gap=0.0)
