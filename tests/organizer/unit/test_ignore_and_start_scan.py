"""Owner 2026-12-10: "if you ignore one, and decide you want it back, you should see start scan be not grey anymore bc you removed one of the
things that was found by the scan. that way start scan can grab it again". IGNORE lights START SCAN; START SCAN lists the ignored games,
videos and CDs it finds again, here and in Retro TV's own lists."""
import os


def _setup(tmp_path, monkeypatch):
    from tools import scrapers as S
    main = tmp_path / "main"
    roms = main / "roms" / "NES"; roms.mkdir(parents=True)
    for n in ("Zelda.nes", "Metroid.nes"): open(str(roms / n), "w").close()
    monkeypatch.setattr(S, "main_dir", lambda: str(main))
    monkeypatch.setattr(S, "app_settings", lambda: {})
    return S, str(main)


def test_an_ignored_game_lights_start_scan_and_start_scan_brings_it_back(tmp_path, monkeypatch):
    S, main = _setup(tmp_path, monkeypatch)
    assert not S.games_ignored()
    S.ignore_item(("NES", "Zelda", ""))
    assert S.games_ignored(), "START SCAN is lit while a game is ignored"
    assert [g[1] for g in S.games(["NES"])] == ["Metroid"], "the ignored game left the list"
    assert S.bring_back_games() == 1
    assert sorted(g[1] for g in S.games(["NES"])) == ["Metroid", "Zelda"]
    assert not S.games_ignored(), "then START SCAN goes grey again"


def test_a_game_whose_rom_is_gone_stays_ignored(tmp_path, monkeypatch):
    S, main = _setup(tmp_path, monkeypatch)
    S.ignore_item(("NES", "Contra", ""))
    assert S.bring_back_games() == 0
    assert S.games_ignored()


def test_videos_and_cds_found_again_come_back(tmp_path, monkeypatch):
    S, main = _setup(tmp_path, monkeypatch)
    import ignored_media
    drive = tmp_path / "drive"; drive.mkdir()
    hook = drive / "Hook.mkv"; hook.write_bytes(b"x")
    gone = str(drive / "Gone.mkv")
    S.ignore_item(("DVD", "Hook", str(hook)))
    S.ignore_item(("DVD", "Gone", gone))
    assert ignored_media.path_ignored(main, str(hook))
    S.find_videos(roots=[str(drive)])
    assert not ignored_media.path_ignored(main, str(hook)), "found on the drive again: listed again"
    assert ignored_media.path_ignored(main, gone), "not found: stays ignored"
    assert [i[1] for i in S.video_items()] == ["Hook"]


def test_the_page_relights_start_scan_after_ignore_and_runs_the_bring_back():
    page = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "scripts", "organizer", "ui", "scrapers_page.py"), encoding="utf-8").read()
    grey = page[page.index("    def _grey_game_scan(self):"):page.index("    def _scan_game_folder(self):")]
    assert "self.sc.games_ignored()" in grey and "or ignored)" in grey
    scan = page[page.index("    def _scan_game_folder(self):"):page.index("    def _pick_console(self, i):")]
    assert "self.sc.bring_back_games()" in scan
    ignore = page[page.index("    def _ignore(self):"):page.index("    def _centred_buttons(")]
    assert "self._grey_game_scan()" in ignore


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
