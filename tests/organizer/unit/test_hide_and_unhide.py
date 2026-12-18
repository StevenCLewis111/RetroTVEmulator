"""Owner 2026-12-12: "make add folder scan, make on open scan ... if you ignore stuff, it stays ignored until start scan is used. that is its only
use at this point. so replace it with a hind and unhide button instead of start scan and ignore". HIDE takes an item off the Scrapers list and
Retro TV's own list; it stays hidden through every look; UNHIDE (lit while the part has something hidden) lists the part's hidden ones again."""
import os


def _setup(tmp_path, monkeypatch):
    from tools import scrapers as S
    main = tmp_path / "main"
    roms = main / "roms" / "NES"; roms.mkdir(parents=True)
    for n in ("Zelda.nes", "Metroid.nes"): open(str(roms / n), "w").close()
    monkeypatch.setattr(S, "main_dir", lambda: str(main))
    monkeypatch.setattr(S, "app_settings", lambda: {})
    return S, str(main)


def test_a_hidden_game_stays_listed_greyed_and_unhide_brings_it_back(tmp_path, monkeypatch):
    S, main = _setup(tmp_path, monkeypatch)
    zelda = next(g for g in S.games(["NES"]) if g[1] == "Zelda")
    S.ignore_item(zelda)
    assert S.item_hidden(zelda) and S.hidden_itself(zelda), "UNHIDE is lit for it"
    assert [g[1] for g in S.games(["NES"])] == ["Metroid"], "the hidden game left the program's list and SCRAPE's"
    assert sorted(g[1] for g in S.games(["NES"], with_ignored=True)) == ["Metroid", "Zelda"], "the Scrapers list still holds it, greyed"
    assert S.unhide_row(zelda)
    assert sorted(g[1] for g in S.games(["NES"])) == ["Metroid", "Zelda"] and not S.item_hidden(zelda)


def test_a_hidden_folder_hides_everything_in_it_until_it_is_unhidden(tmp_path, monkeypatch):
    # owner 2026-12-12: "click on a folder or file and hide it. it will become greyed out with a hidden tag instead of change button"
    S, main = _setup(tmp_path, monkeypatch)
    import ignored_media
    drive = tmp_path / "drive"; (drive / "Kids").mkdir(parents=True)
    hook = drive / "Hook.mkv"; hook.write_bytes(b"x"); (drive / "Kids" / "Balto.mkv").write_bytes(b"x")
    S.find_videos(roots=[str(drive)])
    S.hide_folder(str(drive / "Kids"))
    assert [i[1] for i in S.video_items()] == ["Hook"], "the folder's videos left the program's list"
    balto = next(i for i in S.video_items(with_hidden=True) if i[1] == "Balto")
    assert S.item_hidden(balto) and not S.hidden_itself(balto), "greyed, but UNHIDE is for the folder"
    assert S.folder_hidden(str(drive / "Kids")) and S.hidden_itself(str(drive / "Kids"))
    S.find_videos(roots=[str(drive)])
    assert ignored_media.under_ignored(main, str(drive / "Kids" / "Balto.mkv")), "a look leaves it hidden"
    assert S.unhide_row(str(drive / "Kids")) and sorted(i[1] for i in S.video_items()) == ["Balto", "Hook"]


def test_the_page_has_hide_and_unhide_and_looks_on_open_and_on_add_folder():
    page = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "scripts", "modules", "organizer_scrapers.py"), encoding="utf-8").read()
    assert '"START SCAN"' not in page and '"IGNORE"' not in page
    assert page.count('("HIDE", self._hide, "button", hide_on), ("UNHIDE", self._unhide, "button", unhide_on)') == 1 and page.count('"SCRAPE ALL"') == 2, "one Scrape group for Games, Videos and Music; Captions its own"
    show = page[page.index("    def show(self, name):"):page.index("    def arrived(self):")]
    assert "self._look_on_open(name)" in show
    add = page[page.index("    def _add_folder(self):"):page.index("    def _remove_folder(self):")]
    assert "self.sc.sort_folder(p, progress, stop)" in add and "self._find(part)" in add


def test_start_scan_leaves_game_disc_images_off(tmp_path):
    # owner 2026-12-11: "why is the dvd player registering a ps2 game as a video"
    import os
    from tools import scrapers as SC
    def _fake_iso(path, names):
        data = bytearray(24 * 2048)
        data[16 * 2048 + 1:16 * 2048 + 6] = b"CD001"
        data[16 * 2048 + 158:16 * 2048 + 162] = (20).to_bytes(4, "little")
        data[16 * 2048 + 166:16 * 2048 + 170] = (2048).to_bytes(4, "little")
        at = 20 * 2048
        for name in [n.encode("ascii") for n in names]:
            rec = bytearray(34 + len(name)); rec[0], rec[32] = len(rec), len(name); rec[33:33 + len(name)] = name
            data[at:at + len(rec)] = rec; at += len(rec)
        open(path, "wb").write(bytes(data))
    _fake_iso(str(tmp_path / "Film.iso"), ["VIDEO_TS"])
    _fake_iso(str(tmp_path / "Game.iso"), ["SYSTEM.CNF;1"])
    (tmp_path / "Show.mkv").write_text("x")
    found = SC.find_videos(roots=[str(tmp_path)])
    assert sorted(os.path.basename(p) for p in found) == ["Film.iso", "Show.mkv"]


def test_videos_found_outside_the_folders_added_leave_the_list_at_once(tmp_path, monkeypatch):
    # owner 2026-12-18: "i added every drive but one i added my own folders they should have disappeared before i tired to hide them"
    S, main = _setup(tmp_path, monkeypatch)
    drive = tmp_path / "drive"; (drive / "Mine").mkdir(parents=True); (drive / "Other").mkdir()
    (drive / "Mine" / "Hook.mkv").write_bytes(b"x"); (drive / "Other" / "Balto.mkv").write_bytes(b"x")
    S.find_videos(roots=[str(drive)])
    assert sorted(i[1] for i in S.video_items()) == ["Balto", "Hook"], "no folder added: everything the look found"
    assert S.add_part_folder("Videos", str(drive / "Mine")) == "added"
    assert [i[1] for i in S.video_items(with_hidden=True)] == ["Hook"], "before the next look ends, only what is in the folder added"
    assert [i[1] for i in S.caption_items(with_hidden=True)] == ["Hook"]


def test_the_hidden_rows_of_a_whole_list_match_the_one_at_a_time_answers(tmp_path, monkeypatch):
    S, main = _setup(tmp_path, monkeypatch)
    drive = tmp_path / "drive"; (drive / "Kids" / "Old").mkdir(parents=True)
    (drive / "Hook.mkv").write_bytes(b"x"); (drive / "Kids" / "Balto.mkv").write_bytes(b"x"); (drive / "Kids" / "Old" / "Heidi.mkv").write_bytes(b"x")
    S.find_videos(roots=[str(drive)])
    S.hide_folder(str(drive / "Kids"))
    zelda = next(g for g in S.games(["NES"]) if g[1] == "Zelda")
    S.ignore_item(zelda)
    items = S.video_items(with_hidden=True) + S.games(["NES"], with_ignored=True)
    items = [tuple(i) for i in items]
    folders = [str(drive), str(drive / "Kids"), str(drive / "Kids" / "Old")]
    hidden, hidden_folders = S.hidden_rows(items, folders)
    assert hidden == {i for i in items if S.item_hidden(i)}
    assert hidden_folders == {f for f in folders if S.folder_hidden(f)} == {str(drive / "Kids"), str(drive / "Kids" / "Old")}


def test_a_hidden_drive_hides_what_is_on_it_but_not_inside_a_folder_added_there(tmp_path, monkeypatch):
    # owner 2026-12-18: "i added every drive but one i added my own folders"; the log: "HIDE: the folder F:\ and everything in it"
    import ntpath, ignored_media, media_folders
    S, main = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(ignored_media.os, "path", ntpath)
    monkeypatch.setattr(ignored_media, "_load", lambda m: ({}, {"f:"}))
    monkeypatch.setattr(media_folders, "folders", lambda m, part: [r"F:\Videos\Movies"] if part == "DVD" else [])
    under = ignored_media.hidden_check(main)
    assert under(r"F:\Games\Zelda.nes"), "a drive root hidden hides what is on it"
    assert not under(r"F:\Videos\Movies\Hook.mp4"), "a folder added on it is wanted"
    monkeypatch.setattr(ignored_media, "_load", lambda m: ({}, {"f:", r"f:\videos\movies\old"}))
    assert ignored_media.hidden_check(main)(r"F:\Videos\Movies\Old\Heidi.mp4"), "a hide inside the added folder still counts"
