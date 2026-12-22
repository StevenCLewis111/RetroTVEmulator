"""Owner 2026-12-19: "how does retroarch scraper grab the right image" ... "do it just like retroarch": the ROM's checksum names the exact release in Libretro's game database, and only a box art of exactly that name is taken."""
import os
import zipfile
import zlib

import pytest

import cover_art
import rom_database

DAT = '''clrmamepro (
	name "Nintendo - Nintendo Entertainment System"
)

game (
	name "Legend of Zelda, The (USA)"
	region "USA"
	rom ( name "Legend of Zelda, The (USA).nes" size 131088 crc %s md5 00 sha1 00 )
)

game (
	name "Legend of Zelda, The (Europe)"
	rom ( name "Legend of Zelda, The (Europe).nes" size 131088 crc 11111111 md5 00 sha1 00 )
)
'''
MAME = '''game (
	name "Street Fighter II: The World Warrior (World 910522)"
	year "1991"
	rom ( name sf2.zip size 10 crc 22222222 md5 00 sha1 00 )
)
'''
BOXES = ["Legend of Zelda, The (USA)", "Legend of Zelda, The (Europe)", "Legend of Zelda, The (World) (Virtual Console)",
         "Street Fighter II_ The World Warrior (World 910522)", "Pitfall!", "Adventure (USA)"]


def _rom(tmp_path, name, body, header=b""):
    path = tmp_path / name
    path.write_bytes(header + body)
    return str(path)


@pytest.fixture
def db(tmp_path, monkeypatch):
    body = b"zelda" * 100
    crc = "%08X" % (zlib.crc32(b"NES\x1a" + b"\0" * 12 + body) & 0xFFFFFFFF)
    texts = {"nes.dat": DAT % crc, "mame.dat": MAME}
    monkeypatch.setattr(rom_database, "DATABASE_FILES", {"NES": ["nes.dat"], "ARCADE": ["mame.dat"]})
    monkeypatch.setattr(rom_database, "DATABASE_URL", "x/{path}")
    asked = []
    monkeypatch.setattr(rom_database, "_read_url", lambda url, timeout: asked.append(url) or texts[url.split("/")[-1]].encode())
    rom_database.forget()
    return body, asked


def test_the_checksum_names_the_exact_release(tmp_path, db):
    body, asked = db
    rom = _rom(tmp_path, "zelda.nes", body, b"NES\x1a" + b"\0" * 12)
    assert rom_database.game_name(str(tmp_path), "NES", rom) == "Legend of Zelda, The (USA)"
    headerless = _rom(tmp_path, "z2.nes", b"NES\x1a" + b"\0" * 12 + body)
    assert rom_database.game_name(str(tmp_path), "NES", headerless) == "Legend of Zelda, The (USA)"
    rom_database.forget()
    assert rom_database.game_name(str(tmp_path), "NES", rom) == "Legend of Zelda, The (USA)"
    assert len(asked) == 1, "the database is kept on this PC and not read again"
    assert rom_database.game_name(str(tmp_path), "NES", _rom(tmp_path, "other.nes", b"zz")) is None


def test_a_zipped_rom_is_read_by_the_crc_in_the_zip(tmp_path, db):
    body, _ = db
    path = tmp_path / "Zelda.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Zelda.nes", b"NES\x1a" + b"\0" * 12 + body)
    assert rom_database.game_name(str(tmp_path), "NES", str(path)) == "Legend of Zelda, The (USA)"


def test_an_arcade_game_is_named_by_its_set_file(tmp_path, db):
    path = _rom(tmp_path, "sf2.zip", b"not a zip")
    assert rom_database.game_name(str(tmp_path), "ARCADE", path) == "Street Fighter II: The World Warrior (World 910522)"


def test_n64_byte_orders_count_as_one(tmp_path):
    big = b"\x80\x37\x12\x40" + bytes(range(60))
    v64 = bytearray(big); v64[0::2], v64[1::2] = big[1::2], big[0::2]
    n64 = bytearray(len(big))
    for k in range(4):
        n64[k::4] = big[3 - k::4]
    want = rom_database._crcs_of_data(big, "N64")[0]
    assert rom_database._crcs_of_data(bytes(v64), "N64")[0] == want
    assert rom_database._crcs_of_data(bytes(n64), "N64")[0] == want


def test_only_exact_names_are_taken_in_retroarchs_order():
    assert cover_art.retroarch_match(BOXES, ["Legend of Zelda, The (USA)", "zelda", "zelda"]) == "Legend of Zelda, The (USA)"
    assert cover_art.retroarch_match(BOXES, ["Street Fighter II: The World Warrior (World 910522)", "sf2", "sf2"]) == "Street Fighter II_ The World Warrior (World 910522)"
    assert cover_art.retroarch_match(BOXES, [None, "Adventure (USA)", "Adventure"]) == "Adventure (USA)", "the ROM's file name"
    assert cover_art.retroarch_match(BOXES, [None, "Pitfall! (1982) (Activision)", "Pitfall!"]) == "Pitfall!", "the name cut at its first bracket"
    assert cover_art.retroarch_match(BOXES, [None, "Zelda", "Zelda"]) is None, "no close names are guessed at, and nothing is left to pick"


def test_scrape_all_takes_the_database_name(tmp_path, db, monkeypatch):
    import tools.scrapers as sc
    body, _ = db
    rom = _rom(tmp_path, "Zelda.nes", body, b"NES\x1a" + b"\0" * 12)
    monkeypatch.setattr(sc, "main_dir", lambda: str(tmp_path))
    monkeypatch.setattr(sc, "games", lambda scope: [("NES", "Zelda", rom)])
    monkeypatch.setattr(cover_art, "games_without_cover", lambda main, items: list(items))
    monkeypatch.setattr(cover_art, "box_art_names", lambda main, console: BOXES)
    got = []
    monkeypatch.setattr(cover_art, "fetch_cover", lambda main, console, game, pick: got.append(pick) or True)
    done, missed, unsure = sc.scan_games(["NES"])
    assert (done, missed, unsure) == (1, 0, {}) and got == ["Legend of Zelda, The (USA)"]


def test_same_title_box_when_the_database_name_differs():
    names = ["Ghostbusters (USA, Europe) (En,Ja)", "Ghostbusters (Japan) (En,Ja)", "Columns III (USA)", "Toki - Going Ape Spit (USA, Europe)"]
    assert cover_art.title_match(names, ["Ghostbusters (World) (v1.1)", "Ghostbusters", "Ghostbusters"]) == "Ghostbusters (USA, Europe) (En,Ja)"
    assert cover_art.title_match(names, ["Columns III - Revenge of Columns (USA)", "x", "Columns III - Revenge of Columns"]) == "Columns III (USA)"
    assert cover_art.title_match(names, ["Toki - Going Ape Spit (World) (Rev A)", "t", "Toki"]) == "Toki - Going Ape Spit (USA, Europe)"


def test_disc_games_take_the_usa_box_and_their_own_disc():
    names = ["Castlevania - Symphony of the Night (Europe)", "Castlevania - Symphony of the Night (USA)", "Azure Dreams (USA)",
             "Final Fantasy VII (USA) (Disc 1)", "Final Fantasy VII (USA) (Disc 2)", "Saga (Japan)"]
    assert cover_art.title_match(names, [None, "Castlevania Symphony Of The Night", "Castlevania Symphony Of The Night"]) == "Castlevania - Symphony of the Night (USA)"
    assert cover_art.title_match(names, [None, "Azure Dreams", "Azure Dreams"]) == "Azure Dreams (USA)"
    assert cover_art.title_match(names, [None, "Final Fantasy VII (Disc 2)", "Final Fantasy VII"]) == "Final Fantasy VII (USA) (Disc 2)"
    assert cover_art.title_match(names, [None, "Castlevania (E)", "x"]) is None
    assert cover_art.title_match(names, [None, "Saga", "Saga"]) is None
    assert cover_art.title_match(names, [None, "Castlevania Symphony Of The Night (E)", "y"]) == "Castlevania - Symphony of the Night (Europe)"
