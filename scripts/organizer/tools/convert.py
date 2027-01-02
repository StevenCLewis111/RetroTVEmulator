"""
convert.py: converts videos and music (several at once when the computer can), checking every copy.

    video     mp4 mkv webm mov avi m4v (+ gif clips)    "Convert Holiday.mkv to mp4", "make it smaller to send", "shrink to 25 MB"
    music     mp3 m4a aac flac wav ogg opus             "convert my FLAC folder to mp3", "get the audio out of this video"
    pictures  jpg png webp bmp tiff ico gif pdf (iPhone HEIC in)   "turn these HEIC photos into jpg", "resize to 1920"

How it keeps things safe and quick
    - The original is never changed or overwritten; the new file goes next to it (a taken name gets " (2)").
    - Changing only the container (mkv -> mp4) copies the streams without re-encoding: seconds, no quality lost.
    - Video encoding uses the Intel Arc graphics card (Quick Sync) when it can, and falls back to the processor.
    - Video and music run in the background (one at a time); the page shows when each is done. Pictures are instant.

The converter is FFmpeg: the copy bundled with the imageio-ffmpeg add-on (installed by setup.bat), or your own
(settings convert.ffmpeg, or ffmpeg on the PATH).
"""
import sys
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import json, os, re, shutil, subprocess, tempfile, time
import logging
import config as C, logs, jobs, speed

log = logs.get(__name__)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
VIDEO = {"mp4", "mkv", "webm", "mov", "avi", "m4v", "wmv", "flv", "mpg", "mpeg", "ts", "m2ts", "3gp", "ogv"}
AUDIO = {"mp3", "m4a", "aac", "flac", "wav", "ogg", "opus", "wma", "aiff", "aif", "alac", "amr"}
IMAGE = {"jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff", "ico", "gif", "heic", "heif", "pdf"}
VIDEO_OUT = {"mp4", "mkv", "webm", "mov", "avi", "m4v", "gif"}
AUDIO_OUT = {"mp3", "m4a", "aac", "flac", "wav", "ogg", "opus"}
IMAGE_OUT = {"jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff", "ico", "gif", "pdf"}
PIL_FORMAT = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP", "bmp": "BMP", "tif": "TIFF", "tiff": "TIFF", "ico": "ICO",
              "gif": "GIF", "pdf": "PDF"}
CRF = {"best": 18, "normal": 22, "small": 28}

def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


class ConvertError(RuntimeError): pass

def ext(p): return os.path.splitext(p)[1].lower().lstrip(".")

# WARNING: ---------------------------------------------------------------- finding FFmpeg and reading files
_ffmpeg_noted = set()


def _note_ffmpeg(path):
    """Writes once per ffmpeg, on a background thread, its path and version, or that it does not start."""
    # WARNING: owner 2026-12-24 (README 522su point 5): which ffmpeg the Organizer uses and whether it runs is written at the first use.
    if path in _ffmpeg_noted:
        return
    _ffmpeg_noted.add(path)

    def _run():
        try:
            r = subprocess.run([path, "-hide_banner", "-version"], capture_output=True, text=True, errors="replace", timeout=_wait_s("WAIT_ORGANIZER_CONVERT_RUN_TIMEOUT", 15),
                               stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            first = (r.stdout or "").strip().splitlines()
            if r.returncode == 0 and first:
                log.info("[FFMPEG] %s (%s)", first[0][:160], path)
            else:
                said = (r.stderr or "").strip().splitlines()
                log.warning("[FFMPEG] %s did not run: exit %s, %s", path, r.returncode, said[-1][:200] if said else "no error text")
        except Exception as error:
            log.warning("[FFMPEG] %s did not run: %s", path, error)
    job_manager.thread("ffmpeg-version", _run, lane="organizer", loop=True).start()


def ffmpeg():
    # WARNING: owner 2026-12-09: inside the Retro TV Emulator the tray names the app's own ffmpeg (tools/ffmpeg.exe), so the Organizer carries no copy of its own.
    p = C.get("convert.ffmpeg") or os.environ.get("RTVE_FFMPEG") or shutil.which("ffmpeg")
    if p and (os.path.exists(p) or shutil.which(p)):
        _note_ffmpeg(p)
        return p
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        _note_ffmpeg(p)
        return p
    except Exception:
        raise ConvertError("The program's FFmpeg (tools\\ffmpeg.exe) was not found, so videos cannot be read or converted.")

_QSV = {}

# WARNING: what the Arc can read on its own
QSV_DECODE = {"h264", "hevc", "mpeg2video", "vc1", "vp9", "av1"}

def _probe_timeout():
    """seconds one file's read may take (performance_governor ORGANIZER_PROBE_TIMEOUT_S)"""
    try:
        import performance_governor as G
        return float(G.ORGANIZER_PROBE_TIMEOUT_S)
    except (ImportError, AttributeError) as e:
        # WARNING: the fallback must match ORGANIZER_PROBE_TIMEOUT_S in performance_governor.py; it is used only when that cannot be read.
        log.warning("the program's settings file could not be read for the file-read time limit, 60 s is used: %s", e)
        return 60.0

def probe(path):
    """what's inside a media file: dict(duration s, video codec, width, height, audio codecs, subtitle codecs, cover); a file that does not answer within ORGANIZER_PROBE_TIMEOUT_S reads as nothing known"""
    # WARNING: owner 2026-12-11: "tried to convert files but it stalled out trying to scan the files": a read had no time limit, so one file that never answered (a sleeping or busy drive) held the scan for ever.
    try:
        r = subprocess.run([ffmpeg(), "-hide_banner", "-i", path], capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW,
                           timeout=_probe_timeout())
        t = r.stderr
        if "Input #0" not in (t or ""):
            # WARNING: owner 2026-12-27 (audit, logging rule 1): a file ffmpeg could not read writes ffmpeg's exit code and its own last error line.
            _said = [line.strip() for line in (t or "").splitlines() if line.strip()]
            log.warning("ffmpeg could not read %s: exit %s, %s", path, r.returncode, _said[-1][:200] if _said else "no error text")
    except subprocess.TimeoutExpired:
        log.warning("reading %s took longer than %.0f s: its length and size are taken as not known", path, _probe_timeout())
        t = ""
    info = {"duration": 0.0, "video": None, "width": 0, "height": 0, "fps": 0.0, "audio": [], "channels": [], "subs": [], "cover": False,
            "bitrate": 0}
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", t)
    if m: info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    m = re.search(r"bitrate: (\d+) kb/s", t)
    if m: info["bitrate"] = int(m.group(1))
    for line in t.splitlines():
        s = re.search(r"Stream #\S+: (Video|Audio|Subtitle): (\w+)", line)
        if not s: continue
        kind, codec = s.group(1), s.group(2)
        if kind == "Video":
            if "attached pic" in line: info["cover"] = True; continue
            if info["video"] is None:
                info["video"] = codec
                d = re.search(r", (\d{2,5})x(\d{2,5})", line)
                if d: info["width"], info["height"] = int(d.group(1)), int(d.group(2))
                info["ten_bit"] = bool(re.search(r"p010|10le|10be|12le", line))
                f = re.search(r"([\d.]+) fps", line)
                if f: info["fps"] = float(f.group(1))
        elif kind == "Audio":
            info["audio"].append(codec)
            ch = re.search(r", (mono|stereo|[1-7]\.[01](?:\([a-z]+\))?|(\d+) channels)", line)
            info["channels"].append(1 if ch and ch.group(1) == "mono" else 2 if not ch or ch.group(1) == "stereo" else
                                    int(ch.group(2)) if ch.group(2) else sum(int(x) for x in re.findall(r"\d", ch.group(1).split("(")[0])))
        else: info["subs"].append(codec)
    # WARNING: the Scan reads it the HUB's way too: tidy._probe_once
    info["header_text"] = t
    if info["video"] is None and not info["audio"] and "Invalid data" in t: raise ConvertError(f"{os.path.basename(path)} isn't a video or music file that can be read.")
    return info


def out_path(src, to, folder=None, tag=""):
    from tools.organize import unique
    stem = os.path.splitext(os.path.basename(src))[0]
    if ext(src) == to and not tag: tag = " (converted)"
    return unique(os.path.join(folder or os.path.dirname(src), f"{stem}{tag}.{to}"))

# WARNING: ---------------------------------------------------------------- building FFmpeg commands
TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
# WARNING: sound an MP4 can hold that TVs and phones play
MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "alac"}
MP4_VIDEO = {"h264", "hevc", "av1"}

def _audio_args(info, copy_ok, small=False, to="mp4"):
    """every sound track (other languages, commentary), each copied if it can be or else made AAC at a rate that suits its
    channels (5.1 gets more than stereo)"""
    out = []
    chans = (info.get("channels") or []) + [2] * len(info["audio"])
    for i, c in enumerate(info["audio"]):
        # WARNING: mkv holds any sound
        if copy_ok and (c in MP4_AUDIO or to == "mkv"): out += [f"-c:a:{i}", "copy"]
        else:
            many = chans[i] > 2
            out += [f"-c:a:{i}", "aac", f"-b:a:{i}", ("256k" if many else "128k") if small else ("384k" if many else "160k")]
    return out

def _text_subs(info, to):
    """keep the subtitles the new file can hold: all of them in mkv, the text ones (as mov_text) in mp4/mov"""
    if not info["subs"]: return []
    # WARNING: with the fonts ASS needs
    if to == "mkv": return ["-map", "0:s?", "-map", "0:t?", "-c:s", "copy", "-c:t", "copy"]
    if to not in ("mp4", "m4v", "mov"): return []
    keep = [k for k, c in enumerate(info["subs"]) if c in TEXT_SUBS]
    return sum((["-map", f"0:s:{k}"] for k in keep), []) + (["-c:s", "mov_text"] if keep else [])

def left_out(info, to):
    """what the new file can't carry, in words (or '')"""
    if to in AUDIO_OUT or to == "gif": return ""
    pics = [c for c in info["subs"] if c not in TEXT_SUBS]
    if pics and to != "mkv":
        return (f"{len(pics)} picture subtitle track(s) ({', '.join(sorted(set(pics)))}) were left out: a .{to} can't hold them. "
                "Convert to mkv instead to keep them.")
    if info["subs"] and to in ("avi", "webm"): return f"The subtitles were left out: a .{to} can't hold them."
    return ""

def height_of(v):
    """'720p', '720', '4k', 'full hd', 'hd' -> 720 / 2160 / 1080 / 720; '', 'keep', 'original' -> None"""
    t = str(v or "").strip().lower().replace(" ", "")
    if not t or t in ("keep", "original", "same", "none", "0"): return None
    named = {"4k": 2160, "uhd": 2160, "2k": 1440, "qhd": 1440, "fullhd": 1080, "fhd": 1080, "hd": 720, "sd": 480}
    if t in named: return named[t]
    m = re.match(r"(\d{3,4})", t)
    return int(m.group(1)) if m and 144 <= int(m.group(1)) <= 4320 else None

def plans(src, dst, to, info, quality="normal", start=None, seconds=None, target_mb=None, codec="", gpu=None, height=None, device=None, only_card=False):
    """the FFmpeg commands to try, best first (e.g. graphics card, then processor). Each is a list of arguments after -i."""
    # WARNING: the card found at start-up (tools/gpu.py), or none
    if gpu is None:
        from tools import gpu as G
        gpu = G.best() if C.get("convert.use_gpu", True) else None
    # WARNING: older callers: True meant the Arc's Quick Sync
    elif gpu is True: gpu = "qsv"
    pin = []
    # WARNING: one of two Intel adapters: pinned to that one
    if device is not None and gpu == "qsv":
        from tools import gpu as G
        pin = G.device_pre(device)
    q = quality if quality in CRF else "normal"
    pre = (["-ss", str(start)] if start else [])
    post = (["-t", str(seconds)] if seconds else [])
    meta = ["-map_metadata", "0"]
    if to in AUDIO_OUT:
        if not info["audio"]: raise ConvertError(f"{os.path.basename(src)} has no sound to convert.")
        a = {"mp3": ["-c:a", "libmp3lame", "-q:a", {"best": "0", "normal": "2", "small": "5"}[q]],
             "m4a": ["-c:a", "aac", "-b:a", {"best": "256k", "normal": "192k", "small": "128k"}[q]],
             "aac": ["-c:a", "aac", "-b:a", {"best": "256k", "normal": "192k", "small": "128k"}[q]],
             "flac": ["-c:a", "flac"], "wav": ["-c:a", "pcm_s16le"],
             "ogg": ["-c:a", "libvorbis", "-q:a", {"best": "7", "normal": "5", "small": "3"}[q]],
             "opus": ["-c:a", "libopus", "-b:a", {"best": "192k", "normal": "128k", "small": "96k"}[q]]}[to]
        cover = ["-map", "0:v:0", "-c:v", "copy", "-disposition:v", "attached_pic"] if info["cover"] and to in ("mp3", "m4a", "flac") else []
        return [(pre, ["-map", "0:a:0"] + cover + a + meta + post + (["-vn"] if not cover else []) + (["-id3v2_version", "3"] if to == "mp3" else []))]
    if not info["video"]: raise ConvertError(f"{os.path.basename(src)} has no picture, so it can't become a {to} video. Try mp3 or m4a.")
    if to == "gif":
        w = {"best": 640, "normal": 480, "small": 360}[q]
        vf = f"fps={12 if q != 'best' else 15},scale='min({w},iw)':-2:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4"
        return [(pre or ["-ss", "0"], ["-t", str(seconds or 6), "-vf", vf, "-loop", "0", "-an"])]
    acodecs = set(info["audio"])
    trimming = bool(start or seconds)
    # WARNING: never made bigger than it is
    shrink = bool(height and info.get("height") and info["height"] > height)
    # WARNING: 1) only the container changes: copy the streams (fast, no quality lost)
    if q == "normal" and not target_mb and not codec and not trimming and not shrink:
        if to == "mkv":
            return [(pre, ["-map", "0", "-c", "copy"] + post), *plans(src, dst, to, info, "normal", start, seconds, target_mb, "h264", gpu, height, device, only_card)]
        if to in ("mp4", "m4v", "mov") and info["video"] in MP4_VIDEO:
            subs = _text_subs(info, to)
            tag = ["-tag:v", "hvc1"] if info["video"] == "hevc" else []
            # WARNING: everything fits: a straight copy
            if acodecs <= MP4_AUDIO:
                return [(pre, ["-map", "0:v:0", "-map", "0:a?", "-c", "copy"] + subs + tag + ["-movflags", "+faststart"] + post),
                        *plans(src, dst, to, info, "normal", start, seconds, target_mb, "h264", gpu, height, device, only_card)]
            # WARNING: the picture fits but the sound doesn't (DTS, TrueHD, FLAC, Opus…): keep the picture, redo only the sound
            return [(pre, ["-map", "0:v:0", "-map", "0:a?", "-c:v", "copy"] + _audio_args(info, True) + subs + tag
                     + meta + ["-movflags", "+faststart"] + post),
                    *plans(src, dst, to, info, "normal", start, seconds, target_mb, "h264", gpu, height, device, only_card)]
    # WARNING: 2) re-encode
    scale, vb = None, None
    if target_mb:
        dur = max(1.0, (float(seconds) if seconds else info["duration"]) or 1.0)
        # WARNING: bits per second we can afford
        total = target_mb * 8 * 1024 * 1024 * 0.94 / dur
        vb = max(150_000, total - 128_000)
        scale = 1920 if vb > 5_000_000 else 1280 if vb > 1_800_000 else 854 if vb > 700_000 else 640
    elif q == "small": scale = 1280
    vf = ["-vf", f"scale='min({scale},iw)':-2"] if scale and info["width"] > scale else []
    # WARNING: 1080p, 720p…: the picture's height
    if shrink and (not scale or info["width"] * height / info["height"] < scale):
        vf = ["-vf", f"scale=-2:{height}:flags=bicubic"]
    if to == "webm":
        v = ["-c:v", "libvpx-vp9", "-row-mt", "1", "-deadline", "good", "-cpu-used", "4" if q != "best" else "2"]
        v += ["-b:v", str(int(vb)), "-maxrate", str(int(vb * 1.4)), "-bufsize", str(int(vb * 2))] if vb else ["-crf", str(CRF[q] + 10), "-b:v", "0"]
        return [(pre, ["-map", "0:v:0", "-map", "0:a:0?"] + vf + v + ["-c:a", "libopus", "-b:a", "128k"] + meta + post)]
    codec = (codec or "h264").lower().replace("h.264", "h264").replace("h265", "hevc").replace("h.265", "hevc").replace("x265", "hevc")
    if codec not in ("h264", "hevc", "av1"): codec = "h264"
    small = q == "small" or bool(target_mb)
    # WARNING: a size limit: one sound track, so the size holds
    if target_mb:
        audio = ["-c:a", "aac", "-b:a", "128k", "-ac", "2"] if info["audio"] else []
        maps, subs = ["-map", "0:v:0", "-map", "0:a:0?"], []
    # WARNING: every sound track and the subtitles that fit
    else:
        # WARNING: sound that fits is copied, untouched
        audio = _audio_args(info, not small, small, to) if info["audio"] else []
        maps, subs = ["-map", "0:v:0", "-map", "0:a?"], _text_subs(info, to)
    common_after = audio + subs + meta + (["-movflags", "+faststart"] if to in ("mp4", "m4v", "mov") else []) + post
    rate = (["-b:v", str(int(vb)), "-maxrate", str(int(vb * 1.5)), "-bufsize", str(int(vb * 2))] if vb else [])
    out = []
    # WARNING: on the graphics card found at start-up
    if gpu in CARD:
        k = CARD[gpu]
        enc = k["enc"][codec]
        best_q = q == "best"
        quality_args = rate or k["quality"](CRF[q] + (2 if codec != "h264" else 0))
        tag = ["-tag:v", "hvc1"] if codec == "hevc" and to in ("mp4", "m4v", "mov") else []
        tail = ["-c:v", enc] + k["preset"](best_q) + quality_args + tag + common_after
        # WARNING: 10-bit films: H.264 is 8-bit
        eight = info.get("ten_bit") and codec == "h264"
        reads = _card_reads(gpu, info["video"])
        shrink_to = height if (shrink and vf and "scale=-2:" in vf[-1]) else None
        if shrink_to and reads and info["width"] and info["height"] and k["scale"] and _card_can(gpu, "resizes"):
            # WARNING: fastest when it gets smaller too: the card reads, resizes and writes it (on the processor, each picture went
            # WARNING: there to be resized and back: about 9½ minutes for a 2-hour film on the Arc A380)
            w = max(2, int(round(info["width"] * shrink_to / info["height"] / 2)) * 2)
            out.append((pin + k["decode"] + (["-hwaccel_device", "hw"] if pin else []) + pre, maps + ["-vf", k["scale"](w, shrink_to, eight)] + tail))
        # WARNING: the picture never leaves the graphics card
        if not vf and reads and k["decode"]:
            out.append((pin + k["decode"] + (["-hwaccel_device", "hw"] if pin else []) + pre, maps + (["-vf", k["scale"](info["width"], info["height"], True)] if eight and k["scale"] else []) + tail))
        soft_vf = (["-vf", vf[-1] + ",format=nv12"] if vf else ["-vf", "format=nv12"]) if eight else vf
        # WARNING: the processor resizes, the card encodes
        out.append((pin + pre, maps + soft_vf + tail))
        # WARNING: a helper lane never quietly turns into a second processor job
        if only_card and out: return out
    sw = {"h264": ["-c:v", "libx264", "-pix_fmt", "yuv420p"],
          "hevc": ["-c:v", "libx265", "-tag:v", "hvc1"] if to in ("mp4", "m4v", "mov") else ["-c:v", "libx265"],
          "av1": ["-c:v", "libaom-av1", "-cpu-used", "8", "-row-mt", "1"]}[codec]
    preset = [] if codec == "av1" else ["-preset", "slow" if q == "best" else "veryfast"]
    soft_q = rate or (["-crf", str(CRF[q] + {"h264": 0, "hevc": 4, "av1": 10}[codec])] + (["-b:v", "0"] if codec == "av1" else []))
    out.append((pre, maps + vf + sw + preset + soft_q + common_after))
    return out

# WARNING: the graphics cards the converter can use (tools/gpu.py finds out at start-up which of them work on this computer)
CARD = {
    "qsv": {"enc": {"h264": "h264_qsv", "hevc": "hevc_qsv", "av1": "av1_qsv"},
            "decode": ["-hwaccel", "qsv", "-hwaccel_output_format", "qsv"],
            "scale": lambda w, h, eight: f"scale_qsv=w={w}:h={h}" + (":format=nv12" if eight else ""),
            "preset": lambda best: ["-preset", "slow" if best else "medium", "-async_depth", "4"],
            "quality": lambda n: ["-global_quality", str(n)]},
    "nvenc": {"enc": {"h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc"},
              "decode": ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"],
              "scale": lambda w, h, eight: f"scale_cuda={w}:{h}" + (":format=yuv420p" if eight else ""),
              "preset": lambda best: ["-preset", "p6" if best else "p5", "-tune", "hq"],
              "quality": lambda n: ["-rc", "vbr", "-cq", str(n + 1), "-b:v", "0"]},
    "amf": {"enc": {"h264": "h264_amf", "hevc": "hevc_amf", "av1": "av1_amf"},
            # WARNING: the processor resizes; the card encodes
            "decode": [], "scale": None,
            "preset": lambda best: ["-quality", "quality" if best else "balanced"],
            "quality": lambda n: ["-rc", "cqp", "-qp_i", str(n), "-qp_p", str(n + 2), "-qp_b", str(n + 4)]},
}
_CARD_SCALE = {"qsv": "scale_qsv", "nvenc": "scale_cuda"}

def _card_can(fam, what):
    from tools import gpu as G
    c = (G._caps or {}).get("families", {}).get(fam)
    if what == "resizes":
        # WARNING: the start-up test uses a made-up picture and can fail on a card that resizes real films fine (the Arc A380 did: every film
        # WARNING: then went through the processor's slow resizer). So a real film decides: it tries the card first, and only when that
        # WARNING: really fails is the card left out for the rest of the run.
        if fam == "qsv" and _QSV.get("scale") is False: return False
        return not (c or {}).get("resize_failed")
    # WARNING: not checked yet: the try finds out
    return True if c is None else bool(c.get(what))

def _card_reads(fam, video):
    """can the card read this film itself? (its decoders, from the chip table the Retro TV Emulator uses)"""
    if video not in QSV_DECODE: return False
    from tools import gpu as G
    if G._caps is None: return True
    return G.card_decodes(fam, video)

def _which_card(args):
    a = " ".join(args)
    return next((f for f, k in CARD.items() if any(e in a for e in k["enc"].values())), None)

try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_CONVERT_*); they are used only when that module fails to import.
STALL_SECONDS = getattr(_gov, "ORGANIZER_CONVERT_STALL_SECONDS", 150) if _gov is not None else 150
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_REPAIR_*); they are used only when that module fails to import.
REPAIR_MAX_LOST_SECONDS = getattr(_gov, "ORGANIZER_REPAIR_MAX_LOST_SECONDS", 60) if _gov is not None else 60
REPAIR_GAP_SECONDS = getattr(_gov, "ORGANIZER_REPAIR_GAP_SECONDS", 1.0) if _gov is not None else 1.0

def run_ffmpeg(job, src, dst, attempts, duration, progress=None):
    """try each command until one works; progress(percent) hears how far along it is. Returns a note on how it was done."""
    progress = progress or (lambda v: setattr(job, "percent", v))
    last = ""
    for i, (pre, args) in enumerate(attempts):
        job.check()
        # WARNING: owner 2026-12-26 (send_logs99, 01:10:19): the service was closing for an update, shutdown ended try 1 and try 2 started a new ffmpeg.exe, which held the file the update had to replace; no try starts once the Organizer is closing.
        if jobs._stopping:
            _rm(dst); raise jobs.Cancelled()
        gpu_try = _which_card(args) is not None
        # WARNING: the graphics card decodes too
        hw = ["-hwaccel", "auto"] if gpu_try and speed.hw_decode() and "-hwaccel" not in pre and "-init_hw_device" not in pre else []
        cmd = ([ffmpeg(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats"] + hw + pre
               + ["-i", src] + args
               + (["-threads", str(job.lane_threads)] if getattr(job, "lane_threads", None) else speed.ffmpeg_threads()) + [dst])
        log.info("ffmpeg try %d (%s): %s", i + 1, speed.level(), " ".join(cmd[1:])[:600])
        job.how = "copying" if " copy" in " ".join(args) and "-c:v copy" not in " ".join(args) else \
                  "on the graphics card" if gpu_try else "on the processor"
        errf = tempfile.TemporaryFile()
        job.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, text=True, creationflags=NO_WINDOW | speed.process_flags())
        # WARNING: its priority and the throttle follow the speed setting, even mid-way
        speed.track(job.proc, dst)
        speed.end_with_the_organizer(job.proc)
        # WARNING: owner 2026-12-11: the throttle pauses FFmpeg part of each second, or all of it while the PC is too hot; the no-progress check counts only the time it was let run, so a paused film is never killed as stuck.
        started, warned, moved, at, stalled = time.time(), False, speed.run_clock(), -1, False
        for line in job.proc.stdout:
            if line.startswith("out_time_us="):
                try:
                    t = int(line.split("=")[1])
                    if t > at: at, moved = t, speed.run_clock()
                    if duration: progress(min(99.0, t / 1e6 / duration * 100))
                except ValueError as _caught:
                    logs.failed("convert.run_ffmpeg: t = int(line.split('=')[1])", _caught)
                # WARNING: stuck: don't sit on it, try the next way
                if speed.run_clock() - moved > STALL_SECONDS and i + 1 < len(attempts):
                    stalled = True; log.warning("ffmpeg try %d made no progress for %ds; trying the next way", i + 1, STALL_SECONDS)
                    try: job.proc.kill()
                    except OSError:
                        # WARNING: the normal end: the process had already ended.
                        pass
                    break
            # WARNING: "speed=0.31x": how fast, against real time
            elif line.startswith("speed="):
                try: job.speed = float(line.split("=")[1].strip().rstrip("x") or 0) or None
                except (ValueError, AttributeError) as _caught:
                    logs.failed("convert.run_ffmpeg: job.speed = float(line.split('=')[1].strip().rstrip('x') or 0) or None", _caught)
                    # WARNING: "speed=N/A" at the very start
                    pass
                sp = getattr(job, "speed", None)
                if not warned and sp and sp < 0.6 and time.time() - started > 30 and speed.duty() >= 1.0:
                    warned = True; log.warning("slow conversion: %.2fx real time %s (%s)", sp, job.how, " ".join(args)[:200])
        if stalled: job.proc.stdout.close()
        code = job.proc.wait(); errf.seek(0); last = errf.read().decode(errors="replace").strip()[-800:]; errf.close()
        if job.cancelled or jobs._stopping:
            _rm(dst); raise jobs.Cancelled()
        if code == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
            progress(100.0)
            how = " ".join(args)
            if "-c copy" in how: return "copied without re-encoding"
            if "-c:v copy" in how: return "the picture copied as it was; only the sound re-encoded"
            if any(x in how for x in _CARD_SCALE.values()): return "on the graphics card (resized there too)"
            return "on the graphics card" if _which_card(args) else "on the processor"
        fam = _which_card(args)
        # WARNING: the card can't resize here after all:
        if fam and _CARD_SCALE.get(fam, "-") in " ".join(args) and not job.cancelled:
            # WARNING: not tried again this run
            from tools import gpu as G
            G.forget(fam, "resizes")
            if fam == "qsv": _QSV["scale"] = False
            log.warning("resizing on the graphics card didn't work; resizing on the processor from now on")
        _rm(dst); log.warning("ffmpeg try %d failed: exit %s, %s", i + 1, code, (last.splitlines()[-1][:200] if last else "no error text"))
    raise ConvertError("The conversion didn't work: " + (last.splitlines()[-1] if last else "FFmpeg gave no reason"))

def _rm(p):
    try: os.remove(p)
    except OSError as _caught:
        logs.failed("convert._rm: os.remove(p)", _caught)

def _size(n): return f"{n / 2**20:.1f} MB" if n >= 2**20 else f"{n / 1024:.0f} KB"

# WARNING: ---------------------------------------------------------------- pictures (instant, no FFmpeg)
def convert_image(src, dst, to, quality="normal", max_size=None):
    from PIL import Image, ImageOps
    try:
        import pillow_heif; pillow_heif.register_heif_opener()
    except ImportError:
        if ext(src) in ("heic", "heif"): raise ConvertError("Reading iPhone HEIC photos needs the pillow-heif add-on: run setup.bat once.")
    img = Image.open(src)
    animated = getattr(img, "is_animated", False) and to in ("gif", "webp")
    frames = []
    if animated:
        from PIL import ImageSequence
        frames = [f.copy() for f in ImageSequence.Iterator(img)]
    else:
        img = ImageOps.exif_transpose(img)
    def fit(im):
        if max_size: im.thumbnail((int(max_size), int(max_size)), Image.LANCZOS)
        if to in ("jpg", "jpeg", "pdf", "bmp") and im.mode not in ("RGB", "L"):
            bg = Image.new("RGB", im.size, "white")
            rgba = im.convert("RGBA"); bg.paste(rgba, mask=rgba.split()[3]); im = bg
        return im
    opts = {}
    if to in ("jpg", "jpeg"): opts = {"quality": {"best": 95, "normal": 90, "small": 78}.get(quality, 90), "optimize": True}
    if to == "webp": opts = {"quality": {"best": 95, "normal": 85, "small": 70}.get(quality, 85), "method": 5}
    if to == "png": opts = {"optimize": True}
    if to == "ico": opts = {"sizes": [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]}
    exif = img.info.get("exif") if to in ("jpg", "jpeg", "webp") and not max_size else None
    if exif: opts["exif"] = exif
    if animated:
        frames = [fit(f) for f in frames]
        frames[0].save(dst, PIL_FORMAT[to], save_all=True, append_images=frames[1:], loop=0, duration=img.info.get("duration", 80), **opts)
    else:
        fit(img).save(dst, PIL_FORMAT[to], **opts)
    return dst

def kind_of(path):
    e = ext(path)
    return "image" if e in IMAGE and e not in ("gif",) else "video" if e in VIDEO or e == "gif" else "audio" if e in AUDIO else None

def can_make(src, to):
    k = kind_of(src)
    if to in IMAGE_OUT and (k == "image" or (ext(src) == "gif" and to in ("webp", "png", "jpg", "jpeg"))): return "image"
    if to in AUDIO_OUT and k in ("audio", "video"): return "media"
    if to in VIDEO_OUT and k == "video": return "media"
    return None

# WARNING: ---------------------------------------------------------------- the work for one file (used by single and folder jobs)
def partial_path(dst):
    """where a video is written while it converts; it only gets its real name when it's finished, so a file with the real
    name is always a whole one (and a restart knows what's done)"""
    stem, e = os.path.splitext(dst)
    return f"{stem}.converting{e}"

def _lane_args(lane):
    """a conversion lane (tools/lanes.py) as plans() arguments: which kind of card, which adapter, card only"""
    if not lane: return {}
    out = {}
    if lane.get("gpu"): out["gpu"] = lane["gpu"]
    if lane.get("device") is not None: out["device"] = lane["device"]
    if lane.get("only_card"): out["only_card"] = True
    return out

def convert_one(job, src, to, quality, start=None, seconds=None, target_mb=None, codec="", max_size=None, folder=None, share=(0, 1),
                dst=None, height=None, lane=None):
    how = can_make(src, to)
    if not how: raise ConvertError(f"A .{ext(src)} file can't be turned into .{to}.")
    tag = f" ({int(target_mb)} MB)" if target_mb else (" (small)" if quality == "small" and ext(src) == to else "")
    if to == "gif" and ext(src) != "gif": tag = " (clip)"
    if height and how != "image" and to not in AUDIO_OUT and not tag: tag = f" ({height}p)"
    dst = dst or out_path(src, to, folder, tag)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if job is not None:
        # WARNING: shown on the Organizer's job line as it goes
        job.src, job.dst, job.file_n, job.file_count, job.file_pct = src, dst, share[0] + 1, share[1], 0.0
    if how == "image":
        convert_image(src, dst, to, quality, max_size); return dst, "done"
    info = probe(src)
    dur = min(info["duration"] or 0, float(seconds)) if seconds else info["duration"]
    if to == "gif": dur = float(seconds or 6)
    base, part = share
    def setp(v):
        if job is None: return
        # WARNING: this file's share of the whole job
        job.duration = dur; job.file_pct = v; job.percent = (base + v / 100) / part * 100
    tmp = partial_path(dst)
    how_done = run_ffmpeg(job, src, tmp, plans(src, tmp, to, info, quality, start, seconds, target_mb, codec, height=height, **_lane_args(lane)), dur, setp)
    os.replace(tmp, dst)
    note = left_out(info, to)
    return dst, how_done + (f". Note: {note}" if note else "")

# WARNING: ---------------------------------------------------------------- convert, check, replace (the Organizer's way)
# WARNING: A converted video or song never sits in a "Converted (mp4)" folder: the copy is checked (same length, plays to the end,
# WARNING: the right size); only then does the original go to the delete folder, and the copy
# WARNING: takes its place with the new type. Then the
# WARNING: Retro TV Emulator is told (tools/retro_tv_link.py). One file at a time, finished before the next starts.
def delete_folder_for(root):
    """your delete folder (Organize tab), else a "Delete" folder beside the folder being worked on"""
    o = C.get("organize") or {}
    return (o.get("delete_to") or "").strip() or os.path.join(os.path.dirname(os.path.normpath(root)), "Delete")

def to_bin(path, delete_to, root):
    """a file to the delete folder, keeping where it was ("Cartoons\\Up\\Up.avi" -> "Delete\\Cartoons\\Up\\Up.avi")"""
    root = os.path.normpath(root)
    rel = os.path.relpath(path, os.path.dirname(root)) if os.path.normcase(path).startswith(os.path.normcase(root) + os.sep) else os.path.basename(path)
    dest = os.path.join(delete_to, rel)
    if os.path.exists(dest):
        b, e = os.path.splitext(dest); n = 2
        while os.path.exists(f"{b} ({n}){e}"): n += 1
        dest = f"{b} ({n}){e}"
    os.makedirs(os.path.dirname(dest), exist_ok=True); shutil.move(path, dest); return dest

def earlier_copies(src, to, root):
    """copies made before: beside the original, or in a "Converted (…)" folder above it (as far up as root)"""
    stem = os.path.splitext(os.path.basename(src))[0]
    out = []
    beside = os.path.join(os.path.dirname(src), f"{stem}.{to}")
    if os.path.isfile(beside) and os.path.normcase(beside) != os.path.normcase(src): out.append(beside)
    d, top = os.path.dirname(os.path.normpath(src)), os.path.normcase(os.path.normpath(root or os.path.dirname(src)))
    while True:
        try: subs = [x for x in os.listdir(d) if x.lower().startswith("converted (")]
        except OSError as _caught:
            logs.failed("convert.earlier_copies: subs = [x for x in os.listdir(d) if x.lower().startswith('converted ('", _caught)
            subs = []
        for x in subs:
            for base, _dirs, files in os.walk(os.path.join(d, x)):
                for f in files:
                    if f.lower() == f"{stem}.{to}".lower(): out.append(os.path.join(base, f))
        if os.path.normcase(d) == top or len(d) <= len(top) or os.path.dirname(d) == d: break
        d = os.path.dirname(d)
    return out

def check_copy(src, copy, height=None):
    """(ok, why): a video must be the same length, play to the end and be the size asked for; a song the same length"""
    if kind_of(src) == "video":
        from tools import swap
        ok, why, _ = swap.check(src, copy, height); return ok, why
    try: a, b = probe(src)["duration"] or 0, probe(copy)["duration"] or 0
    except Exception as e: return False, f"✗ the copy doesn't open ({e})"
    if not b: return False, "✗ the copy doesn't open"
    if a and abs(a - b) > max(1.0, a * 0.005): return False, "✗ the copy isn't the same length: keeping the original"
    return True, "✓ checked: same length"

class Damaged(ConvertError):
    """The original has lost too much to be replaced by a copy of what is left; it stays, and no later Scan offers it again until the file itself changes."""

def repair_plans(src, dst, to, info, height=None, **lane):
    """The commands that make a copy around a damaged file's bad spots: what can't be read is skipped, and the picture and every sound track are made again (a damaged piece can't be copied), first with the captions, then without them."""
    out = []
    for subs in ((info["subs"], []) if info["subs"] else ([],)):
        again = dict(info, audio=["damaged"] * len(info["audio"]), subs=list(subs))
        for pre, args in plans(src, dst, to, again, codec="h264", height=height, **lane):
            # WARNING: the graphics card's reader gives up at a bad spot; only the ways where the processor reads the file are used.
            if "-hwaccel" in pre: continue
            sound = ["-af", "aresample=async=1000:first_pts=0"] if info["audio"] else []
            out.append((["-fflags", "+discardcorrupt+genpts", "-err_detect", "ignore_err", "-hwaccel", "none"] + pre, args + sound))
    return out

def lost_seconds(copy, whole):
    """Seconds of the picture a copy does not have: where it stands still longer than REPAIR_GAP_SECONDS, and what its end lacks of `whole` seconds."""
    r = subprocess.run([ffmpeg(), "-hide_banner", "-v", "error", "-i", copy, "-map", "0:v:0", "-c", "copy", "-f", "framecrc", "-"], capture_output=True,
                       text=True, errors="replace", creationflags=NO_WINDOW, timeout=_wait_s("WAIT_ORGANIZER_SWAP_PLAYS_TO_THE_END_TIMEOUT", 300))
    base = re.search(r"#tb 0: (\d+)/(\d+)", r.stdout)
    step = int(base.group(1)) / float(int(base.group(2))) if base else 0.0
    at = sorted(int(line.split(",")[2]) * step for line in r.stdout.splitlines() if line[:1] == "0" and line.count(",") >= 4)
    if not at: return float(whole or 0) or 1e9
    gaps = sum(b - a for a, b in zip([0.0] + at, at) if b - a > REPAIR_GAP_SECONDS)
    return gaps + max(0.0, float(whole or 0) - at[-1] - REPAIR_GAP_SECONDS)

def _min_sec(seconds): return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"

def convert_damaged(job, src, to, height, dst, share, lane, why):
    """A file whose copies failed or did not pass the check: a copy is made around its bad spots. Returns (copy, how); raises Damaged when too much of the file is gone."""
    # WARNING: owner 2026-12-31 ("this is like the 20th time ive converted these same 110 leftover files that for some reason never stick"): a file with blank spots in it failed every time in the same place, its copy was thrown away, and the next Scan offered it again.
    log.warning("[ORGANIZER DAMAGED] %s: %s; a copy is made around its bad spots", src, why)
    info = probe(src)
    whole = info["duration"] or 0
    tmp = partial_path(dst)
    try:
        run_ffmpeg(job, src, tmp, repair_plans(src, tmp, to, info, height, **_lane_args(lane)), whole)
        lost = lost_seconds(tmp, whole)
    except ConvertError as e:
        _rm(tmp)
        raise Damaged(f"the file is damaged and can't be repaired ({e}); it needs a new copy")
    if lost > REPAIR_MAX_LOST_SECONDS:
        _rm(tmp)
        raise Damaged(f"the file is damaged: about {_min_sec(lost)} of its {_min_sec(whole)} is missing; it needs a new copy")
    os.replace(tmp, dst)
    log.info("[ORGANIZER DAMAGED] %s: repaired; %.1f s of its %s had no picture left", src, lost, _min_sec(whole))
    return dst, f"repaired around its damaged spots ({lost:.0f} s of it had no picture left)"

def _damaged_path(): return C.path("logs", "organizer_damaged.json")
_damaged_lock = __import__("threading").Lock()

def damaged_files():
    """{file: [size, time, what is wrong]}: the files that are too damaged to convert."""
    try:
        with open(_damaged_path(), encoding="utf-8") as fh: return json.load(fh)
    except FileNotFoundError:
        # WARNING: the normal end: no file is too damaged.
        return {}
    except (OSError, ValueError) as read_error:
        logs.failed("convert.damaged_files", read_error); return {}

def damaged_note(path, known=None):
    """What is wrong with a file too damaged to convert, or "": a file that was replaced since (another size or time) is not that file."""
    e = (damaged_files() if known is None else known).get(os.path.normcase(os.path.normpath(path)))
    if not e: return ""
    try: st = os.stat(path)
    except OSError as stat_error:
        logs.failed("convert.damaged_note", stat_error); return ""
    return e[2] if [st.st_size, int(st.st_mtime)] == e[:2] else ""

def _remember_damaged(path, why):
    with _damaged_lock:
        known = damaged_files()
        try:
            st = os.stat(path)
            known[os.path.normcase(os.path.normpath(path))] = [st.st_size, int(st.st_mtime), why]
            os.makedirs(os.path.dirname(_damaged_path()), exist_ok=True)
            with open(_damaged_path() + ".tmp", "w", encoding="utf-8") as fh: json.dump(known, fh)
            os.replace(_damaged_path() + ".tmp", _damaged_path())
        except OSError as write_error: logs.failed("convert._remember_damaged", write_error)

def _put_beside(src, used, final):
    """Where a checked copy waits while its original is in use: at its own final name when that is another name than the original's, else beside it under an ending no scan takes for a video."""
    from tools import in_use
    to = final if os.path.normcase(final) != os.path.normcase(src) and (os.path.normcase(used) == os.path.normcase(final) or not os.path.exists(final)) else final + in_use.WAITING_END
    if os.path.normcase(to) != os.path.normcase(used):
        os.makedirs(os.path.dirname(to), exist_ok=True); os.replace(used, to) if os.path.splitdrive(used)[0] == os.path.splitdrive(to)[0] else shutil.move(used, to)
    return to

def replace_one(job, src, to, quality="normal", height=None, root=None, delete_to=None, share=(0, 1), final=None, wait_if_playing=False, originals="delete", lane=None):
    """convert src (or reuse a copy made before), check it, and put it where the original was (or at `final`), with the new
    type. In this order: convert, check the copy, delete the original (for good, not to the delete folder: storage fills up),
    then the copy takes the original's place. Returns (new path, how). Raises ConvertError (original kept, copy removed) if the
    copy fails its check or the original can't be deleted."""
    root = root or os.path.dirname(src); delete_to = delete_to or delete_folder_for(root)
    final = final or os.path.splitext(src)[0] + "." + to
    from tools import in_use
    if in_use.is_waiting(src): return None, "converted already; it waits until nothing has the old file open"
    used, how = None, ""
    for c in earlier_copies(src, to, root):
        ok, why = check_copy(src, c, height)
        if ok: used, how = c, "a copy made before, checked"; break
    if used is None:
        tmp = final if (os.path.normcase(final) != os.path.normcase(src) and not os.path.exists(final)) else os.path.splitext(final)[0] + ".new." + to
        try:
            out, how = convert_one(job, src, to, quality or "normal", share=share, dst=tmp, height=height, **({"lane": lane} if lane else {}))
            ok, why = check_copy(src, out, height)
        except Damaged: raise
        except ConvertError as e:
            out, ok, why = None, False, str(e)
        if not ok:
            if out is not None:
                try: os.remove(out)
                except OSError as _caught:
                    logs.failed("convert.replace_one: os.remove(out)", _caught)
            if kind_of(src) != "video" or to not in ("mp4", "m4v", "mov", "mkv"): raise ConvertError(why.lstrip("✗ "))
            try: out, how = convert_damaged(job, src, to, height, tmp, share, lane, why.lstrip("✗ "))
            except Damaged as e:
                _remember_damaged(src, str(e)); raise
        used = out
    try:
        from tools import retro_tv_link
        playing = wait_if_playing and retro_tv_link.live()
    except Exception as _failed: logs.failed("convert.replace_one", _failed); playing = False
    # WARNING: the Retro TV Emulator is open: the swap waits until it's closed
    if playing:
        retro_tv_link.hold_swap(src, used, final, delete_to, root)
        return final, how + " (it takes the original's place when the Retro TV Emulator is closed)"
    try:
        # WARNING: a move of a file that is open copies it and then can't delete it: two full files
        if not in_use.free(src): raise PermissionError(13, "it is in use")
        # WARNING: your choice: the original goes to the delete folder, and it must be there before the next file
        if originals == "move":
            binned = to_bin(src, delete_to, root)
            if not os.path.exists(binned): raise OSError("it isn't in the delete folder")
        # WARNING: the copy passed its check: the original is deleted, for good
        else: os.remove(src)
    except OSError as e:
        # WARNING: owner 2026-12-30: "the organizer is suppose to be the way to remove items that are currently being use or scheduled so it dont mess up the program or get told now bc its being used. it should convert it, update the HUB info for it, direct the program to the new file and remove the old file from the scheduling and then delete it once its no longer attached and the new file has taken its place".
        if in_use.refused_as_in_use(e) and os.path.normcase(used) != os.path.normcase(src):
            ready = _put_beside(src, used, final)
            if in_use.wait_for(src, copy=ready, final=final, originals=originals, delete_to=delete_to, root=root):
                # WARNING: a new name (another type or folder): the program is sent to the new file now. The same name: it changes over when the old file is let go, since both can't have it.
                return (final if os.path.normcase(ready) == os.path.normcase(final) else None), how + " (the old file is in use; it goes once nothing has it open)"
            used = ready
        if os.path.normcase(used) != os.path.normcase(src):
            # WARNING: never two full copies left behind
            try: os.remove(used)
            except OSError as _caught:
                logs.failed("convert.replace_one: os.remove(used)", _caught)
        raise ConvertError(f"the original couldn't be {'moved to the delete folder' if originals == 'move' else 'deleted'} ({e.strerror or e}); it's kept and the copy was removed")
    log.info("converted %s -> %s; original %s", src, final, "moved to the delete folder" if originals == "move" else "deleted")
    if os.path.normcase(used) != os.path.normcase(final):
        if os.path.exists(final): to_bin(final, delete_to, root)
        os.makedirs(os.path.dirname(final), exist_ok=True); shutil.move(used, final)
    # WARNING: an emptied "Converted (…)" folder goes
    for d in {os.path.dirname(used)}:
        while "converted (" in d.lower():
            try:
                if os.listdir(d): break
                os.rmdir(d)
            except OSError as _caught:
                logs.failed("convert.replace_one: if os.listdir(d):", _caught)
                break
            if os.path.basename(d).lower().startswith("converted ("): break
            d = os.path.dirname(d)
    return final, how

_conv_plans = {}


