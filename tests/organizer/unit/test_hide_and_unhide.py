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


def test_a_hidden_game_lights_unhide_and_unhide_brings_it_back(tmp_path, monkeypatch):
    S, main = _setup(tmp_path, monkeypatch)
    assert not S.hidden_in("Games")
    S.ignore_item(("NES", "Zelda", ""))
    assert S.hidden_in("Games"), "UNHIDE is lit while a game is hidden"
    assert [g[1] for g in S.games(["NES"])] == ["Metroid"], "the hidden game left the list"
    assert S.unhide("Games") == 1
    assert sorted(g[1] for g in S.games(["NES"])) == ["Metroid", "Zelda"]
    assert not S.hidden_in("Games"), "then UNHIDE goes grey again"


def test_a_game_whose_rom_is_gone_stays_hidden(tmp_path, monkeypatch):
    S, main = _setup(tmp_path, monkeypatch)
    S.ignore_item(("NES", "Contra", ""))
    assert S.unhide("Games") == 0


def test_a_hidden_video_stays_hidden_through_every_look_until_unhide(tmp_path, monkeypatch):
    S, main = _setup(tmp_path, monkeypatch)
    import ignored_media
    drive = tmp_path / "drive"; drive.mkdir()
    hook = drive / "Hook.mkv"; hook.write_bytes(b"x"); (drive / "Jaws.mkv").write_bytes(b"x")
    S.find_videos(roots=[str(drive)])
    S.ignore_item(("DVD", "Hook", str(hook)))
    S.find_videos(roots=[str(drive)])
    assert ignored_media.path_ignored(main, str(hook)) and [i[1] for i in S.video_items()] == ["Jaws"], "a look leaves it hidden"
    assert S.hidden_in("Videos") and not S.hidden_in("Music"), "UNHIDE is lit in Videos only"
    assert S.unhide("Videos") == 1 and sorted(i[1] for i in S.video_items()) == ["Hook", "Jaws"]
    assert not S.hidden_in("Videos")


def test_the_page_has_hide_and_unhide_and_looks_on_open_and_on_add_folder():
    page = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "scripts", "organizer", "ui", "scrapers_page.py"), encoding="utf-8").read()
    assert '"START SCAN"' not in page and '"IGNORE"' not in page
    assert page.count('("HIDE", self._hide, "button"), ("UNHIDE", self._unhide, "button")') == 3, "Games, Videos and Music"
    show = page[page.index("    def show(self, name):"):page.index("    def cover_folders(self):")]
    assert "self._look_on_open(name)" in show
    add = page[page.index("    def _add_game_folder(self):"):page.index("    def _scan_game_folder(self):")]
    assert "self._scan_game_folder()" in add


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
