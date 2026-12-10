"""Steve: throttle on her own as needed; no manual setting ('why would I force her full speed if she can't handle it')."""
import time
import pytest
import speed, jobs
from tools import convert as V

INFO = {"duration": 60.0, "video": "hevc", "width": 1920, "height": 1080, "fps": 24.0, "audio": ["aac"], "channels": [2],
        "subs": [], "cover": False, "bitrate": 8000}

@pytest.fixture
def at():
    def setlevel(v): speed._auto.update(level=v, why="test")
    yield setlevel
    speed._auto.update(level="full", why="nothing else is busy")

def test_she_decides_from_what_the_pc_is_doing():
    assert speed.decide(0.05, False, 0, False)[0] == "full"                       # nothing else busy
    assert speed.decide(0.05, True, 10, False)[0] == "gentle"                     # a full-screen game in front
    assert speed.decide(0.7, False, 0, False)[0] == "gentle"                      # other programs working the processor hard
    assert speed.decide(0.4, False, 10, False)[0] == "balanced"                   # a fair share used elsewhere
    assert speed.decide(0.4, False, 900, False)[0] == "full"                      # ...but you've stepped away
    assert speed.decide(0.05, False, 0, True)[0] == "balanced"                    # on battery
    assert "full-screen" in speed.decide(0.0, True, 0, False)[1]


def test_what_each_level_changes(at):
    at("full")
    assert speed.ffmpeg_threads() == ["-threads", "0"] and speed.parallel_jobs() == 2 and speed.hw_decode()
    at("gentle")
    assert speed.ffmpeg_threads()[1] == str(max(1, speed.cores() // 2)) and speed.parallel_jobs() == 1 and not speed.hw_decode()
    assert speed.lookup_gap() > 0.5

def test_ffmpeg_follows_her_speed(isolated, monkeypatch, at):
    seen = []
    class P:
        pid = 4242
        def __init__(self, cmd, **kw): seen.append(cmd); self.stdout = iter(["speed=0.31x\n", "out_time_us=6000000\n"])
        def wait(self): return 1
        def poll(self): return None
    monkeypatch.setattr(V.subprocess, "Popen", P); monkeypatch.setattr(V, "ffmpeg", lambda: "ffmpeg")
    class Job:
        cancelled, proc, percent, speed, how, started = False, None, 0, None, "", None
        def check(self): pass
    at("full"); j = Job()
    with pytest.raises(V.ConvertError): V.run_ffmpeg(j, "a.mkv", "a.mp4", V.plans("a.mkv", "a.mp4", "mp4", dict(INFO, video="mpeg4"), gpu=True), 60)
    gpu_cmd, cpu_cmd = [c for c in seen ]
    assert gpu_cmd[gpu_cmd.index("-hwaccel") + 1] == "auto" and "-hwaccel" not in cpu_cmd
    assert j.speed == 0.31 and j.percent == 10.0
    assert any(getattr(p, "pid", 0) == 4242 for p in speed._tracked)             # its priority follows her from now on
    speed._tracked.clear()

def test_progress_says_how_fast_how_long_and_why(at):
    at("gentle"); speed._auto["why"] = "a full-screen game or video is in front"
    j = jobs.Job("Convert Holiday.mkv", lambda j: None)
    j.status, j.started, j.percent, j.speed, j.how = "running", time.time() - 120, 10.0, 0.3, "on the processor"
    t = j.describe()
    assert "10%" in t and "0.3× real time" in t and "min left" in t and "on the processor" in t and "full-screen" in t

def test_two_jobs_at_once_at_full_speed(isolated, at):
    at("full")
    started, gate = [], __import__("threading").Event()
    def work(j): started.append(j.id); gate.wait(3)
    a, b = jobs.submit("one", work, kind="test"), jobs.submit("two", work, kind="test")
    t0 = time.time()
    while len(started) < 2 and time.time() - t0 < 2: time.sleep(0.02)
    assert len(started) == 2
    gate.set(); jobs.wait(a, 3); jobs.wait(b, 3)
