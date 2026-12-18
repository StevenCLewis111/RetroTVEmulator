"""
Owns: checking a caption file against its video (owner 2026-12-09: "is there a test we can create that tests the captions, make sure they are the right ones, and line up with the words bc of differences in length of files"). A few short clips spread through the video are heard by the program's own caption model; at each clip the caption file's lines are slid in time until their words best match what was heard. Few matching words at most clips: the captions are for another video (or another cut) and are turned away. Matching words: the time each clip needed tells how far off the file is, a fixed delay (a different cut's opening) and a steady stretch (another frame rate) fitted as one straight line, and the file's times are put right when that line fits every clip.
Does not own: finding or downloading captions (the Media Organizer's scrapers), the caption model itself (media.py), showing captions (media.py, ui.py).
"""
import logging
import os
import re
import statistics

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _gov_error:
    _gov = None
    log.warning("[CAPTION CHECK] could not import performance_governor, using the fallback values written in caption_check.py: %s", _gov_error)

# ============================================================================
# SECTION: Tunables
# ============================================================================

# WARNING: the fallback numbers below must match CAPTION_CHECK_* in performance_governor.py; they are used only when that module fails to import.
CLIPS = _gov.CAPTION_CHECK_CLIPS if _gov is not None else 4
CLIP_SECONDS = _gov.CAPTION_CHECK_CLIP_SECONDS if _gov is not None else 30.0
SEARCH_SECONDS = _gov.CAPTION_CHECK_SEARCH_SECONDS if _gov is not None else 90.0
COARSE_STEP = _gov.CAPTION_CHECK_COARSE_STEP_SECONDS if _gov is not None else 0.5
FINE_STEP = _gov.CAPTION_CHECK_FINE_STEP_SECONDS if _gov is not None else 0.05
MATCH_MIN = _gov.CAPTION_CHECK_MATCH_MIN if _gov is not None else 0.35
CLIPS_MATCHING_MIN = _gov.CAPTION_CHECK_CLIPS_MATCHING_SHARE if _gov is not None else 0.5
FIT_LEEWAY = _gov.CAPTION_CHECK_FIT_LEEWAY_SECONDS if _gov is not None else 0.6
FIX_FROM = _gov.CAPTION_CHECK_FIX_FROM_SECONDS if _gov is not None else 0.25
WORD_SLACK = _gov.CAPTION_CHECK_WORD_SLACK_SECONDS if _gov is not None else 1.0
RATE_MARGIN = _gov.CAPTION_CHECK_RATE_MARGIN if _gov is not None else 0.02

# WARNING: the frame-rate changes a caption file is usually off by (a film's 23.976 or 24 against a PAL 25, and back); 1.0 is the same speed.
RATES = (1.0, 25.0 / 23.976, 23.976 / 25.0, 25.0 / 24.0, 24.0 / 25.0, 24.0 / 23.976, 23.976 / 24.0)
_WORD = re.compile(r"[a-z0-9']+")
_TAG = re.compile(r"<[^>]+>|\{[^}]+\}")
_TIME = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")


# ============================================================================
# SECTION: Caption files
# ============================================================================

def _seconds(match):
    h, m, s, ms = match.groups()
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0


def read_captions(path):
    """[(start, end, text)] of an .srt or .vtt file, in time order; [] when it cannot be read."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as read_error:
        log.warning("[CAPTION CHECK] %s could not be read: %s", path, read_error)
        return []
    text = None
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            # WARNING: the normal end for a file in another encoding: the next one is tried (latin-1 reads any bytes).
            continue
    cues = []
    for block in re.split(r"\r?\n\s*\r?\n", text or ""):
        lines = [l for l in block.splitlines() if l.strip()]
        for i, line in enumerate(lines):
            if "-->" in line:
                times = list(_TIME.finditer(line))
                if len(times) < 2:
                    # WARNING: a .vtt time may leave the hour out (01:02.500); it is read with the hour as 0.
                    short = re.findall(r"(\d{1,2}):(\d{2})[.,](\d{1,3})", line)
                    if len(short) >= 2:
                        start = int(short[0][0]) * 60 + int(short[0][1]) + int(short[0][2].ljust(3, "0")) / 1000.0
                        end = int(short[1][0]) * 60 + int(short[1][1]) + int(short[1][2].ljust(3, "0")) / 1000.0
                    else:
                        break
                else:
                    start, end = _seconds(times[0]), _seconds(times[1])
                words = _TAG.sub("", " ".join(lines[i + 1:])).strip()
                if words:
                    cues.append((start, end, words))
                break
    cues.sort(key=lambda c: c[0])
    return cues


def _stamp(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def write_srt(path, cues):
    """Writes the cues as an .srt file (through a temporary file, then swapped in)."""
    body = "".join("%d\n%s --> %s\n%s\n\n" % (i, _stamp(s), _stamp(e), t) for i, (s, e, t) in enumerate(cues, 1))
    tmp = path + ".checking"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.replace(tmp, path)


def words_of(text):
    """The words of a line, small letters, no tags or punctuation."""
    return _WORD.findall(_TAG.sub("", str(text)).lower())


# ============================================================================
# SECTION: Matching what was heard to the caption lines
# ============================================================================

def clip_starts(duration, clips=None, clip_seconds=None):
    """Where the clips are heard: spread through the video, away from its first and last minutes (opening and closing credits)."""
    clips = CLIPS if clips is None else clips
    clip_seconds = CLIP_SECONDS if clip_seconds is None else clip_seconds
    if duration <= clip_seconds:
        return [0.0]
    usable_from, usable_to = min(120.0, duration * 0.1), max(0.0, duration - min(180.0, duration * 0.1) - clip_seconds)
    if usable_to <= usable_from:
        return [max(0.0, (duration - clip_seconds) / 2.0)]
    return [usable_from + (usable_to - usable_from) * (i + 0.5) / clips for i in range(clips)]


def _score(heard, caption_words, offset):
    """How well the caption lines, moved by offset seconds, carry the words heard: for each heard line, the share of its words a caption line has, times how much of the two lines' time they share; summed over the heard words."""
    total = 0
    hit = 0.0
    for start, end, words in heard:
        total += len(words)
        best = 0.0
        for c_start, c_end, c_words in caption_words:
            s2, e2 = c_start + offset, c_end + offset
            if e2 < start - WORD_SLACK or s2 > end + WORD_SLACK:
                continue
            shared = sum(1 for w in words if w in c_words)
            if not shared:
                continue
            overlap = max(0.0, min(end, e2) - max(start, s2)) / max(end - start, e2 - s2, 1e-6)
            best = max(best, shared * overlap)
        hit += best
    return hit / float(total) if total else 0.0


def align_clip(heard, captions, search_seconds=None):
    """(offset, score) for one clip: the time the caption lines must move (seconds, + later) for their words to best match the words heard (heard: [(start, end, text)] in the video's time); (None, 0.0) when nothing was heard."""
    search_seconds = SEARCH_SECONDS if search_seconds is None else search_seconds
    heard = [(s, e, words_of(t)) for s, e, t in heard if words_of(t)]
    if not heard:
        return None, 0.0
    lo, hi = heard[0][0] - search_seconds - WORD_SLACK, heard[-1][1] + search_seconds + WORD_SLACK
    caption_words = [(s, e, set(words_of(t))) for s, e, t in captions if e >= lo and s <= hi]
    if not caption_words:
        return None, 0.0
    best, best_score = 0.0, -1.0
    steps = int(search_seconds / COARSE_STEP)
    for k in range(-steps, steps + 1):
        score = _score(heard, caption_words, k * COARSE_STEP)
        if score > best_score + 1e-9 or (abs(score - best_score) <= 1e-9 and abs(k * COARSE_STEP) < abs(best)):
            best, best_score = k * COARSE_STEP, score
    centre = best
    steps = int(COARSE_STEP / FINE_STEP)
    for k in range(-steps, steps + 1):
        offset = centre + k * FINE_STEP
        score = _score(heard, caption_words, offset)
        if score > best_score + 1e-9:
            best, best_score = offset, score
    return round(best, 3), best_score


def fit_line(points):
    """(delay, stretch) of the straight line offset = delay + stretch * time through the (time, offset) points (least squares); stretch 0 for one point."""
    if not points:
        return 0.0, 0.0
    if len(points) == 1:
        return points[0][1], 0.0
    mt = statistics.fmean(t for t, _o in points)
    mo = statistics.fmean(o for _t, o in points)
    var = sum((t - mt) ** 2 for t, _o in points)
    stretch = sum((t - mt) * (o - mo) for t, o in points) / var if var else 0.0
    return mo - stretch * mt, stretch


def _judge_at(clips, captions, rate):
    """Each clip aligned with the caption times first stretched by rate: [(caption time at the clip, total offset there, score)]."""
    stretched = [(s * rate, e * rate, t) for s, e, t in captions]
    out = []
    for start, heard in clips:
        offset, score = align_clip(heard, stretched)
        if offset is not None:
            # WARNING: the point is kept in the caption file's own time, so the fitted line can be laid straight onto the file (corrected).
            cap_t = (start - offset) / rate
            out.append((cap_t, start - cap_t, score))
    return out


def judge(clips, captions):
    """The verdict for a caption file from the clips heard (clips: [(clip start, [(start, end, text)] heard)]): {"right": True/False/None (None: nothing heard), "score", "clips": [(caption time, offset, score)], "delay", "stretch", "fits", "fix"}. Each usual frame-rate change (RATES) is tried and the one whose words match best is kept; fix is True when the times should be put right (a line that fits every matching clip, and moves a line by at least FIX_FROM somewhere)."""
    best = None
    for rate in RATES:
        results = _judge_at(clips, captions, rate)
        mean = statistics.fmean(r[2] for r in results) if results else 0.0
        # WARNING: the file's own speed (RATES[0]) is kept unless another frame rate matches clearly better (RATE_MARGIN); a drift it does not catch inside a clip still shows in the line fitted through the clips.
        if best is None or mean > best[0] + (RATE_MARGIN if rate != RATES[0] else 1e-9):
            best = (mean, results)
    mean, results = best
    if not results:
        return {"right": None, "score": 0.0, "clips": [], "delay": 0.0, "stretch": 0.0, "fits": False, "fix": False}
    matching = [r for r in results if r[2] >= MATCH_MIN]
    right = len(matching) >= max(1, int(round(len(results) * CLIPS_MATCHING_MIN)))
    delay, stretch = fit_line([(t, o) for t, o, _sc in matching]) if matching else (0.0, 0.0)
    fits = bool(matching) and all(abs(o - (delay + stretch * t)) <= FIT_LEEWAY for t, o, _sc in matching)
    biggest = max((abs(delay + stretch * t) for t, _o, _sc in matching), default=0.0)
    return {"right": right, "score": mean, "clips": results, "delay": delay, "stretch": stretch,
            "fits": fits, "fix": bool(right and fits and biggest >= FIX_FROM)}


def corrected(captions, delay, stretch):
    """The caption lines with the fitted line applied: each line moved by delay + stretch * its own time."""
    out = []
    for s, e, t in captions:
        out.append((max(0.0, s + delay + stretch * s), max(0.0, e + delay + stretch * e), t))
    return out


# ============================================================================
# SECTION: Hearing the video (the program's own caption model)
# ============================================================================

def hear(video, starts, clip_seconds=None, should_stop=None):
    """[(clip start, [(start, end, text)] heard in the video's time)] for each clip, through the program's caption model (media.py); a clip that could not be read is left out."""
    import tempfile
    import media
    clip_seconds = CLIP_SECONDS if clip_seconds is None else clip_seconds
    model = media._get_whisper_model(for_scan=True)
    out = []
    if model is None:
        # WARNING: Wine test 2026-12-18: with no caption model (a PC under the memory the model needs) each clip failed on its own ("'NoneType' object has no attribute ..."); the check says once that it cannot hear, and the captions are kept unchecked.
        log.info("[CAPTION CHECK] %s: the caption model is not available on this PC, so the captions cannot be heard against it", os.path.basename(video))
        return out
    for a in starts:
        if should_stop is not None and should_stop():
            break
        fd, wav = tempfile.mkstemp(prefix="caption_check_", suffix=".wav")
        os.close(fd)
        try:
            if media._asr_extract_chunk(video, a, clip_seconds, wav) != "ok":
                log.info("[CAPTION CHECK] %s: the clip at %.0f s could not be read", os.path.basename(video), a)
                continue
            segments = media._asr_transcribe_chunk(model, wav, media._ASR_LANGUAGE, media._ASR_BEAM_SIZE, initial_prompt=None,
                                                   language_check="off", sound_tags=False, thin_recheck=False)
            cues, _drops = media._asr_filter_cues(segments, a, a + clip_seconds, False)
            out.append((a, [(float(c[0]), float(c[1]), str(c[2])) for c in cues]))
        except Exception as hear_error:
            log.warning("[CAPTION CHECK] %s: the clip at %.0f s could not be heard: %s", os.path.basename(video), a, hear_error)
        finally:
            try:
                os.remove(wav)
            except OSError as remove_error:
                log.debug("[CAPTION CHECK] the clip file %s stays: %s", wav, remove_error)
    return out


def check(video, captions_path, duration, put_right=True, hear_fn=None, should_stop=None):
    """Checks the caption file against the video (duration in seconds): the verdict (judge), and with put_right the file's times put right when the verdict says so ("fixed": True). hear_fn(video, starts) replaces the caption model (tests)."""
    captions = read_captions(captions_path)
    if not captions:
        return {"right": False, "score": 0.0, "clips": [], "delay": 0.0, "stretch": 0.0, "fits": False, "fix": False, "fixed": False}
    clips = (hear_fn or (lambda v, s: hear(v, s, should_stop=should_stop)))(video, clip_starts(duration))
    verdict = judge(clips, captions)
    verdict["fixed"] = False
    if put_right and verdict["fix"]:
        write_srt(captions_path, corrected(captions, verdict["delay"], verdict["stretch"]))
        verdict["fixed"] = True
    log.info("[CAPTION CHECK] %s: %s (words matched %.0f%% over %d clip(s)); timing %+.2f s and %+.3f%%%s", os.path.basename(captions_path),
             {True: "right captions", False: "not these captions", None: "nothing heard"}[verdict["right"]], verdict["score"] * 100, len(verdict["clips"]),
             verdict["delay"], verdict["stretch"] * 100, ", put right" if verdict["fixed"] else "")
    return verdict


__all__ = ["read_captions", "write_srt", "words_of", "clip_starts", "align_clip", "fit_line", "judge", "corrected", "hear", "check"]
