"""0.12.32: convert videos to 1080p, 720p, 480p… (never bigger than they are)"""
import os, sys, shutil, subprocess
import pytest
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "organizer")
sys.path[:0] = [HERE, os.path.join(HERE, "core")]
from tools import convert


@pytest.mark.parametrize("said,h", [("720p", 720), ("1080", 1080), ("4K", 2160), ("full hd", 1080), ("hd", 720), ("", None), ("keep", None)])
def test_sizes_people_say(said, h):
    assert convert.height_of(said) == h


def _info(w, h, v="h264"):
    return {"duration": 60.0, "video": v, "width": w, "height": h, "fps": 24, "audio": ["aac"], "channels": [2], "subs": [], "cover": False, "bitrate": 0}


def test_smaller_means_re_encode_with_height_scale():
    tries = convert.plans("a.mkv", "a.mp4", "mp4", _info(3840, 2160), height=720, gpu=False)
    assert all("-c" not in t[1] or "copy" not in t[1] for t in tries[:1])            # not a straight copy
    assert any("scale=-2:720:flags=bicubic" in " ".join(t[1]) for t in tries)


def test_never_bigger():
    tries = convert.plans("a.mkv", "a.mp4", "mp4", _info(1280, 720), height=1080, gpu=False)
    assert "copy" in " ".join(tries[0][1])                                             # already small enough: just copied


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_real_file_comes_out_720p(tmp_path, monkeypatch):
    monkeypatch.setattr(convert, "ffmpeg", lambda: "ffmpeg")
    src = tmp_path / "big.avi"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=10", "-t", "1", "-c:v", "mpeg4", str(src)], check=True)
    import jobs
    dst, how = convert.convert_one(jobs.Job("t", None), str(src), "mp4", "normal", height=720)
    assert os.path.basename(dst) == "big (720p).mp4"
    assert convert.probe(dst)["height"] == 720 and convert.probe(dst)["width"] == 1280
