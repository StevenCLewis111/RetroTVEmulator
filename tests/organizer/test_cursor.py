"""the program's own pointer: a valid Windows cursor file with the arrow's tip as its hot spot"""
import os, struct, sys
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "organizer")
sys.path.insert(0, os.path.join(HERE, "ui"))
import cursor

def test_the_pointer_is_made_from_the_retro_tv_emulators_picture(tmp_path, monkeypatch):
    # owner 2026-12-10: "remove the media organizers cursor if its still in there, retro tv emulator uses the same one, just use that one"
    app = os.path.dirname(os.path.dirname(HERE))
    monkeypatch.setenv("RTVE_PROJECT", app)
    pic = cursor.emulator_picture()
    assert pic.endswith(os.path.join("images", "controls", "Glossy_Chrome_Cursor_Arrow.png"))
    out = cursor.build(pic, str(tmp_path / "cursor.cur"))
    d = open(out, "rb").read()
    reserved, kind, n = struct.unpack("<HHH", d[:6])
    assert (reserved, kind, n) == (0, 2, 2)                              # type 2 = cursor, two sizes (32 and 48)
    for i in range(n):
        w, h, _c, _r, hx, hy, size, off = struct.unpack("<BBBBHHII", d[6 + 16 * i: 22 + 16 * i])
        assert (w, h) in ((32, 32), (48, 48)) and hx <= 3 and hy <= 3     # the tip of the arrow, top left
        assert d[off:off + 8] == b"\x89PNG\r\n\x1a\n"
    assert not os.path.exists(os.path.join(HERE, "ui", "assets", "cursor.cur")), "the Organizer keeps no pointer of its own"
    monkeypatch.setenv("RTVE_PROJECT", "")
    monkeypatch.setattr(cursor._C, "get", lambda k, d=None: "")
    assert cursor.emulator_picture() == ""                               # no program: the normal arrow

def test_install_only_changes_windows(monkeypatch):
    class Root:
        def configure(self, **k): raise AssertionError("not on this system")
    monkeypatch.setattr(sys, "platform", "linux")
    assert cursor.install(Root()) is False


def test_the_tab_picture_ships():
    import skin
    assert os.path.isfile(os.path.join(skin.HERE, "tab.png"))
    from PIL import Image
    assert Image.open(os.path.join(skin.HERE, "tab.png")).size[0] > 500


def test_nothing_switches_the_pointer_to_a_hand():
    import glob
    for p in glob.glob(os.path.join(HERE, "ui", "*.py")):
        assert 'hand2' not in open(p, encoding="utf-8").read(), p                  # buttons just highlight; the chrome arrow stays


def test_the_resize_pointer_is_a_real_cur_and_is_only_used_on_windows(monkeypatch):
    d = open(cursor.RESIZE_FILE, "rb").read()
    assert struct.unpack("<HHH", d[:6]) == (0, 2, 2)
    w, h, _c, _r, hx, hy, size, off = struct.unpack("<BBBBHHII", d[6:22])
    assert (hx, hy) == (w // 2, h // 2) and d[off:off + 8] == b"\x89PNG\r\n\x1a\n"
    monkeypatch.setattr(sys, "platform", "linux")
    assert cursor.resize() == "sb_h_double_arrow"
