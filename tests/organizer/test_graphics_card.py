"""The start-up check of the graphics cards (tools/hardware.py, borrowed from the Retro TV Emulator, and tools/gpu.py), and
the converter using whichever card works: Intel Quick Sync, NVIDIA NVENC, AMD AMF, or the processor."""
import os, json, pytest
import config as C
from tools import hardware as H, gpu as G, convert as V


def _film(**k):
    return dict({"duration": 7560.0, "video": "h264", "width": 1920, "height": 1080, "fps": 23.976, "audio": ["aac"],
                 "channels": [2], "subs": [], "cover": False, "bitrate": 8000, "ten_bit": False}, **k)


@pytest.fixture
def found(isolated, monkeypatch):
    """pretend the start-up check found these cards"""
    def put(best, families):
        monkeypatch.setattr(G, "_caps", {"best": best, "families": families, "cards": [], "hardware": {}})
        monkeypatch.setitem(V._QSV, "scale", None)
    yield put


def test_the_chip_table_knows_what_each_card_plays():
    assert H.rate_gpu("Intel(R) Arc(TM) A380 Graphics")["decoders"] == ["h264", "hevc", "vp9", "av1"]
    assert H.rate_gpu("Intel(R) HD Graphics 4600")["decoders"] == ["h264"]
    assert H.rate_gpu("NVIDIA GeForce GTX 1060 6GB")["family"] == "gtx 10 / gt 1030"
    assert H.rate_gpu("AMD Radeon RX 6600")["year"] == 2020
    assert H.rate_gpu("Some Future Card")["decoders"] is None              # not known: the try finds out
    assert H.decodes({"decoders": ["h264", "hevc"]}, "hevc") and not H.decodes({"decoders": ["h264"]}, "hevc")


def test_the_fingerprint_changes_only_when_the_computer_does():
    a = {"cpu": "Ryzen 7 5800X", "cores": 16, "ram_gb": 31.9, "cards": [{"name": "Intel(R) Arc(TM) A380 Graphics", "vram_mb": 6000}]}
    same = dict(a, ram_gb=32.1)
    other = dict(a, cards=a["cards"] + [{"name": "NVIDIA GeForce RTX 3060", "vram_mb": 12000}])
    assert H.fingerprint(a, "ffmpeg:1") == H.fingerprint(same, "ffmpeg:1")
    assert H.fingerprint(a, "ffmpeg:1") != H.fingerprint(other, "ffmpeg:1") != H.fingerprint(a, "ffmpeg:2")


def test_an_arc_resizes_and_encodes_on_the_card(found):
    found("qsv", {"qsv": {"works": True, "resizes": True, "codecs": ["h264", "hevc", "av1"], "decoders": ["h264", "hevc", "vp9", "av1"]}})
    tries = V.plans("in.mp4", "out.mp4", "mp4", _film(), height=720)
    first = " ".join(tries[0][0] + tries[0][1])
    assert "-hwaccel qsv" in first and "scale_qsv=w=1280:h=720" in first and "h264_qsv" in first
    assert "libx264" in " ".join(tries[-1][1])                                # the processor is always the last try


def test_an_nvidia_card_uses_nvenc_and_resizes_on_the_card(found):
    found("nvenc", {"nvenc": {"works": True, "resizes": True, "codecs": ["h264", "hevc"], "decoders": ["h264", "hevc", "vp9", "av1"]}})
    first = " ".join(sum(V.plans("in.mkv", "out.mp4", "mp4", _film(video="hevc", ten_bit=True), height=720)[0], []))
    assert "-hwaccel cuda" in first and "scale_cuda=1280:720:format=yuv420p" in first and "h264_nvenc" in first and "-cq" in first


def test_an_amd_card_encodes_and_the_processor_resizes(found):
    found("amf", {"amf": {"works": True, "resizes": False, "codecs": ["h264"], "decoders": ["h264", "hevc"]}})
    tries = V.plans("in.mp4", "out.mp4", "mp4", _film(), height=720)
    assert "h264_amf" in " ".join(tries[0][1]) and "scale=-2:720" in " ".join(tries[0][1]) and "-hwaccel" not in " ".join(tries[0][0])


def test_a_card_that_cant_read_the_film_doesnt_try_to(found):
    found("qsv", {"qsv": {"works": True, "resizes": True, "codecs": ["h264"], "decoders": ["h264"]}})     # an old Intel HD
    tries = V.plans("in.mkv", "out.mp4", "mp4", _film(video="hevc"), height=720)
    assert not any("-hwaccel" in " ".join(p) for p, _a in tries)              # the processor reads it, the card encodes
    assert "h264_qsv" in " ".join(tries[0][1])


def test_no_card_that_works_means_the_processor(found):
    found(None, {"qsv": {"works": False, "resizes": False, "codecs": []}})
    tries = V.plans("in.mp4", "out.mp4", "mp4", _film(), height=720)
    assert len(tries) == 1 and "libx264" in " ".join(tries[0][1])


def test_processor_only_in_settings(found):
    found("qsv", {"qsv": {"works": True, "resizes": True, "codecs": ["h264"]}})
    C.set("convert.use_gpu", False)
    assert all("_qsv" not in " ".join(a) for _p, a in V.plans("in.mp4", "out.mp4", "mp4", _film(), height=720))


def test_the_check_is_kept_and_reused_on_the_same_computer(isolated, monkeypatch, tmp_path):
    monkeypatch.setattr(C, "path", (lambda real: lambda *p: str(tmp_path / "/".join(p[1:])) if p and p[0] == "logs" else real(*p))(C.path))
    hw = {"cards": [{"name": "Intel(R) Arc(TM) A380 Graphics", "vendor": "intel", "vram_mb": 6000, "decoders": ["h264", "hevc"]}],
          "cpu": "x", "cores": 8, "ram_gb": 32.0}
    monkeypatch.setattr(G, "_caps", None)                                     # (put back after this test)
    monkeypatch.setattr(H, "read", lambda: hw)
    monkeypatch.setattr(G, "_ffmpeg", lambda: __file__)
    monkeypatch.setattr(G, "_run", lambda args, timeout=25: (0, "h264_qsv hevc_qsv"))
    tests = []
    monkeypatch.setattr(G, "_test", lambda fam, codec="h264": (tests.append((fam, codec)), (True, True, ""))[1])
    first = G.detect()
    assert first["best"] == "qsv" and first["families"]["qsv"]["card"].startswith("Intel(R) Arc")
    assert ("nvenc", "h264") not in tests                                     # no NVIDIA card here: not tested
    n = len(tests); G._caps = None
    again = G.detect()
    assert len(tests) == n and again["best"] == "qsv"                         # the same computer: nothing tested again
    G.detect(force=True); assert len(tests) > n                               # Check again: tested anew
    assert "Arc" in G.summary(again) and "resizes on the card" in G.summary(again)
