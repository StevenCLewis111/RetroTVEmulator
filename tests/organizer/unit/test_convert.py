"""Converting real (generated) video, music and pictures: copying vs re-encoding, falling back from the graphics card,
shrinking to a size, gif clips, folders, cancelling, and never touching the original."""
import os, shutil, subprocess, time
import pytest
import config as C, jobs
from tools import convert as V

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") or __import__("importlib").util.find_spec("imageio_ffmpeg")), reason="needs ffmpeg")

def ff(*args):
    subprocess.run([V.ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args], check=True)

@pytest.fixture
def media(isolated):
    v = isolated / "Videos"; m = isolated / "Music"; p = isolated / "Pictures"
    for d in (v, m, p): d.mkdir(exist_ok=True)
    C.set("tools.allowed_folders", [str(isolated / x) for x in ("Videos", "Music", "Pictures", "Documents", "Downloads")])
    (v / "subs.srt").write_text("1\n00:00:00,500 --> 00:00:02,000\nHello\n")
    ff("-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=3", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
       "-i", str(v / "subs.srt"), "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "srt", str(v / "Holiday.mkv"))
    ff("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2", "-f", "lavfi", "-i", "sine=duration=2",
       "-c:v", "mpeg4", "-c:a", "libmp3lame", str(v / "old.avi"))
    ff("-f", "lavfi", "-i", "sine=frequency=330:duration=3", "-metadata", "title=Test Song", "-metadata", "artist=Steve", str(m / "song.flac"))
    ff("-f", "lavfi", "-i", "sine=frequency=550:duration=2", str(m / "other.flac"))
    from PIL import Image
    Image.new("RGBA", (800, 600), (255, 0, 0, 128)).save(p / "logo.png")
    frames = [Image.new("RGB", (60, 40), c) for c in ("red", "green", "blue")]
    frames[0].save(p / "anim.gif", save_all=True, append_images=frames[1:], duration=100, loop=0)
    C.set("convert.use_gpu", False)
    return v, m, p










