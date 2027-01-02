"""Owner 2026-12-30: "the organizer is suppose to be the way to remove items that are currently being use or scheduled ... it should
convert it, update the HUB info for it, direct the program to the new file and remove the old file from the scheduling and then delete
it once its no longer attached and the new file has taken its place": a file another program has open waits (tools/in_use.py)."""
import os

import pytest


def _touch(p, data=b"x"):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return str(p)


@pytest.fixture
def held(tmp_path, monkeypatch):
    """held: the files another program has open; told: what the program was told of."""
    from tools import convert as V, in_use, retro_tv_link
    opened, told = set(), []
    monkeypatch.setattr(in_use, "_list_path", lambda: str(tmp_path / "waiting.json"))
    monkeypatch.setattr(in_use, "_claim_path", lambda: str(tmp_path / "waiting.lock"))
    monkeypatch.setattr(in_use, "free", lambda p: os.path.normcase(p) not in {os.path.normcase(x) for x in opened})
    monkeypatch.setattr(in_use, "watch", lambda: None)
    monkeypatch.setattr(retro_tv_link, "follow", lambda moves: told.extend([list(m) for m in moves]) or "")
    monkeypatch.setattr(V, "convert_one", lambda job, s, to, q, share=None, dst=None, height=None, lane=None: (_touch(dst, b"copy"), "ok"))
    monkeypatch.setattr(V, "check_copy", lambda a, b, h=None: (True, "ok"))
    in_use.told, in_use.opened = told, opened
    return in_use


def test_a_shrunk_copy_takes_its_originals_name_once_nothing_has_it_open(tmp_path, held):
    from tools import convert as V
    src = _touch(tmp_path / "Videos" / "Trix.mp4", b"original")
    held.opened.add(src)
    out, how = V.replace_one(None, src, "mp4", height=720, root=str(tmp_path / "Videos"))
    assert out is None and "in use" in how
    assert open(src, "rb").read() == b"original"
    assert sorted(os.listdir(tmp_path / "Videos")) == ["Trix.mp4", "Trix.mp4.waiting"]      # no second video a scan would put on a channel
    assert held.look() == 0 and held.look() == 0 and held.waiting()
    held.opened.clear()
    assert held.look() == 0, "one free look is not enough: a stream closes a file and opens it again"
    assert held.look() == 1
    assert open(src, "rb").read() == b"copy" and os.listdir(tmp_path / "Videos") == ["Trix.mp4"]
    assert held.told == [[src, src]] and not held.waiting() and not os.path.exists(tmp_path / "waiting.json")


def test_a_new_type_is_used_at_once_and_the_old_file_goes_later(tmp_path, held):
    from tools import convert as V
    src = _touch(tmp_path / "Videos" / "Film.avi", b"original")
    held.opened.add(src)
    out, _how = V.replace_one(None, src, "mp4", root=str(tmp_path / "Videos"))
    assert out == str(tmp_path / "Videos" / "Film.mp4") and open(out, "rb").read() == b"copy" and os.path.exists(src)
    held.opened.clear()
    held.look(); held.look()
    assert os.listdir(tmp_path / "Videos") == ["Film.mp4"]


def test_a_file_that_waits_is_not_converted_again(tmp_path, held):
    from tools import convert as V
    src = _touch(tmp_path / "Videos" / "Trix.mp4", b"original")
    held.opened.add(src)
    V.replace_one(None, src, "mp4", height=720, root=str(tmp_path / "Videos"))
    V.convert_one = None
    out, how = V.replace_one(None, src, "mp4", height=720, root=str(tmp_path / "Videos"))
    assert out is None and "waits" in how and len(held.waiting()) == 1


def test_a_stream_that_opens_the_file_again_starts_the_count_over(tmp_path, held):
    src = _touch(tmp_path / "a.mp4")
    held.wait_for(src)
    held.look(); held.opened.add(src); held.look(); held.opened.clear()
    assert held.look() == 0 and os.path.exists(src)
    assert held.look() == 1 and not os.path.exists(src)


def test_a_rename_in_use_is_done_later_and_the_program_is_told(tmp_path, held):
    src = _touch(tmp_path / "old.mp4")
    new = str(tmp_path / "Show" / "new.mp4")
    held.wait_for(src, final=new)
    held.look(); held.look()
    assert os.path.exists(new) and not os.path.exists(src) and held.told == [[src, new]]


def test_the_original_goes_to_the_delete_folder_when_that_is_chosen(tmp_path, held):
    src = _touch(tmp_path / "Videos" / "a.avi")
    held.wait_for(src, originals="move", delete_to=str(tmp_path / "Delete"), root=str(tmp_path / "Videos"))
    held.look(); held.look()
    assert os.path.exists(tmp_path / "Delete" / "Videos" / "a.avi")


def test_a_lost_copy_never_costs_the_original(tmp_path, held):
    src = _touch(tmp_path / "a.mp4", b"original")
    held.wait_for(src, copy=str(tmp_path / "gone.waiting"), final=src)
    held.look(); held.look()
    assert open(src, "rb").read() == b"original" and not held.waiting()


def test_a_claim_left_by_a_program_that_ended_is_taken_over(tmp_path, held):
    _touch(tmp_path / "waiting.lock", b"999999999")
    assert held.wait_for(_touch(tmp_path / "a.mp4"))
    assert not os.path.exists(tmp_path / "waiting.lock")


def test_a_start_says_the_files_wait_and_never_calls_them_problems(tmp_path, held, monkeypatch):
    from tools import lanes, tidy
    import config as C
    videos = tmp_path / "home" / "Documents" / "Videos"
    src, avi, extra = _touch(videos / "Trix.mp4", b"o"), _touch(videos / "Film.avi", b"o"), _touch(videos / "Film copy.avi", b"o")
    moving = _touch(videos / "old name.mp4", b"o")
    held.opened.update([src, avi, extra, moving])
    monkeypatch.setattr(tidy, "_height", lambda p: 1080)
    monkeypatch.setattr(lanes, "run_phase", lambda job, todo, work, found, ok, bad, **kw: [ok(i, a, b, work(None, i, b, None)) for i, a, b in todo])
    monkeypatch.setattr(lanes, "discover", lambda: [])
    monkeypatch.setattr(tidy, "save_report", lambda p: "report")

    class Job:
        percent, message, cancelled, stop_after, id = 0, "", False, False, 1
        def check(self): return None
    plan = {"id": 1, "root": str(videos), "library": str(videos), "report": [], "opts": {"recycle": True, "originals": "delete", "delete_to": ""},
            "items": [{"src": src, "dest": src, "kind": "movie", "convert": "mp4", "height": 720}, {"src": avi, "dest": avi, "kind": "movie", "convert": "mp4", "height": None},
                      {"src": moving, "dest": str(videos / "New Name.mp4"), "kind": "movie"}, {"src": extra, "dest": None, "kind": "junk", "copy_of": avi}]}
    said = tidy.run(plan, Job())
    assert "problem" not in said and "4 in use right now" in said, said
    assert os.path.exists(videos / "Film.mp4") and [avi, str(videos / "Film.mp4")] in held.told
    held.opened.clear()
    monkeypatch.setattr(held, "_wait_s", lambda name, fallback: fallback)
    held.look(); held.look()
    left = {n for n in os.listdir(videos) if os.path.isfile(videos / n)}
    assert left == {"Trix.mp4", "Film.mp4", "New Name.mp4"}, left
    assert open(src, "rb").read() == b"copy"


def test_a_damaged_file_is_repaired_or_named_and_never_offered_again(tmp_path, monkeypatch):
    """Owner 2026-12-31: "this is like the 20th time ive converted these same 110 leftover files that for some reason never stick"."""
    import config as C
    from tools import convert as V, tidy
    monkeypatch.setattr(C, "path", lambda *p: str(tmp_path.joinpath("home", *p)))
    monkeypatch.setattr(V, "probe", lambda p: {"duration": 1440.0, "video": "h264", "width": 640, "height": 480, "audio": ["aac"], "channels": [2], "subs": ["ass"], "ten_bit": False})
    monkeypatch.setattr(V, "convert_one", lambda *a, **k: (_ for _ in ()).throw(V.ConvertError("Invalid data found when processing input")))
    tried = []
    def run(job, src, dst, attempts, duration, progress=None):
        tried.append(attempts)
        with open(dst, "wb") as fh: fh.write(b"repaired")
        return "ok"
    monkeypatch.setattr(V, "run_ffmpeg", run)
    for lost, name in ((12.0, "InuYasha S01E16"), (600.0, "InuYasha S01E17")):
        src = tmp_path / (name + ".mkv")
        src.write_bytes(b"damaged")
        monkeypatch.setattr(V, "lost_seconds", lambda copy, whole, lost=lost: lost)
        if lost < 60:
            out, how = V.replace_one(None, str(src), "mp4", root=str(tmp_path))
            assert out.endswith(name + ".mp4") and open(out, "rb").read() == b"repaired" and not src.exists() and "repaired" in how
        else:
            try: V.replace_one(None, str(src), "mp4", root=str(tmp_path)); raise AssertionError("ten minutes are gone: the original stays")
            except V.Damaged as e: assert "10:00 of its 24:00 is missing" in str(e)
            assert src.exists() and not (tmp_path / (name + ".mp4")).exists()
            monkeypatch.setattr(tidy, "_damaged_known", V.damaged_files())
            assert tidy.convert_choice(str(src), ".mkv", {"convert_which": "all", "video_to": "mp4"}) == (None, None)
            src.write_bytes(b"a new copy of it")
            assert V.damaged_note(str(src), V.damaged_files()) == "", "a new copy is offered again"
    assert all("-err_detect" in pre and "-hwaccel_output_format" not in pre and " copy" not in " ".join(args).replace("-c:s copy", "") for way in tried for pre, args in way)
