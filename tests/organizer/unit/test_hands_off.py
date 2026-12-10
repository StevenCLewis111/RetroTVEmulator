"""Steve's rule: nothing is renamed, regrouped or moved unless he asked. Convert and replace never touches a name."""
import os, time
import config as C
from tools import tidy


def _make(d, name):
    p = d / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b"x" * 1000)
    os.utime(p, (time.time() - 9999,) * 2); return str(p)




def test_new_settings_start_off():
    d = C._upgrade(C._merge(C.DEFAULTS, {"media": {"number_series": True}, "upgraded": ["steve-names"]}))
    assert d["media"]["number_series"] is False and d["media"]["group_series"] is False


def test_rename_off_keeps_every_name_and_still_converts(tmp_path):
    tmp_path = tmp_path / "home" / "Documents"; tmp_path.mkdir(exist_ok=True)
    C.set("media.rename", False)
    a = _make(tmp_path, "Shrek 2 Movies/Shrek 2.avi"); b = _make(tmp_path, "Show S01E01 Pilot.mkv")
    _make(tmp_path, "half.converting.mp4")
    p = tidy.plan(str(tmp_path), {"convert_which": "all", "layout": "in_place"})
    got = {i["src"]: i for i in p["items"]}
    assert set(got) == {a, b}                                    # the half-made conversion file isn't touched
    for src, i in got.items():
        assert i["dest"] == src and i["convert"] == "mp4" and i["final"] == os.path.splitext(src)[0] + ".mp4"
    assert p["unknown"] == []


def test_leave_alone_folder_and_kept_name(tmp_path):
    tmp_path = tmp_path / "home" / "Documents"; tmp_path.mkdir(exist_ok=True)
    a = _make(tmp_path, "Mine/Shrek 2.avi"); b = _make(tmp_path, "Other/Show S01E01 Pilot.mkv")
    C.set("media.leave_alone", [str(tmp_path / "Mine")]); C.set("media.keep_names", [b])
    p = tidy.plan(str(tmp_path), {"convert_which": "off", "layout": "in_place"})
    assert all(i["dest"] == i["src"] and i["kept"] for i in p["items"]) and len(p["items"]) == 2
