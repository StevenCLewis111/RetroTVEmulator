"""Performance governor for the Retro TV emulator: machine profile, throttle level and background-work gates.

The gates (media.py) ask this module before starting background work, and the throttle only tightens
when background work was actually running.

Owns: the per-boot machine profile (cores, RAM, GPU, hardware tier), the core budget and unit
costs, the Lite / Standard / Performance mode table, the hard ceilings table, the smart throttle
level (0-4) with event-vs-sustained classification.
Does not own: any worker pool, semaphore, probe or scan (media.py, retro_tv_emulator.py), saving
the config to disk (media.py RetroDatabase), or reading VLC / loop timing (callers pass signals in).

WARNING: this module imports NO other project module. Callers pass everything in, so an import
cycle between media.py, the main script and this file is impossible. Keep it that way.
WARNING: SHADOW_MODE = False means gates obey the level. Set it True (or config key
"perf_governor_enabled" = False) to return to log-only; both are instant, no other code change.
"""
from __future__ import annotations

import collections
import contextlib
import ctypes
import hashlib
import logging
import os
import gc
import platform
import re
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)


# ============================================================================
# SECTION: Swallowed-failure lines (shared by every script)
# ============================================================================
_swallowed_failure_counts = {}
_memory_cleanup = {"watching": False, "whole_ran": False, "whole_at": 0.0}
_swallowed_failure_lock = threading.Lock()


def _note_memory_cleanup(phase, info):
    """Python calls this around each of its memory cleanups; one that looked at everything is noted for keep_memory_cleanup_short."""
    if phase == "stop" and info.get("generation") == 2:
        _memory_cleanup["whole_ran"] = True


def keep_memory_cleanup_short(covered=False):
    """Called by the main loop every frame. Once Python's memory cleanup has looked at everything the program holds, what it kept is set aside (gc.freeze), so the next one looks only at what is new since; `covered` (a channel change's grey is up) lets one cleanup of everything run again every MEMORY_WHOLE_CLEANUP_EVERY_SECONDS."""
    # WARNING: owner 2026-12-31 (send_logs122): the guide, the schedule and the library are millions of small objects, and every cleanup went through all of them with the whole program standing still, 110 to 250 ms at a time and many times an hour; the player lost 3 or more pictures in a row each time. Measured with the app's own Python on tables that size: 247 ms at the longest before, 11 ms after.
    # WARNING: what is set aside is still freed the moment nothing uses it; only things that hold each other in a ring wait for the cleanup of everything.
    held = _memory_cleanup
    now = time.monotonic()
    if not held["watching"]:
        held.update(watching=True, whole_at=now)
        gc.callbacks.append(_note_memory_cleanup)
        return
    if covered and now - held["whole_at"] >= MEMORY_WHOLE_CLEANUP_EVERY_SECONDS:
        held["whole_at"] = now
        gc.unfreeze()
        freed = gc.collect()
        log.info("[MEMORY CLEANUP] everything looked at again under a channel change: %d object(s) freed in %.0f ms", freed, (time.monotonic() - now) * 1000.0)
    if held["whole_ran"]:
        held["whole_ran"] = False
        gc.freeze()


def log_swallowed(where, error):
    """Writes one [FAILURE] line naming where a caught failure happened, its error text and its source line, and again at the 10th, 100th, 1000th ... repeat."""
    # WARNING: this is the one shared copy; every script imports it from here, so the repeat counts are shared and a new script must import it, not copy it.
    # WARNING: this runs inside handlers on render, VLC callback and worker threads; it must never raise and must never wait on anything but its own short lock.
    try:
        key = (where, type(error).__name__)
        with _swallowed_failure_lock:
            count = _swallowed_failure_counts.get(key, 0) + 1
            _swallowed_failure_counts[key] = count
        if count != 10 ** (len(str(count)) - 1):
            return
        trace = error.__traceback__
        while trace is not None and trace.tb_next is not None:
            trace = trace.tb_next
        source = "" if trace is None else " [%s:%d]" % (os.path.basename(trace.tb_frame.f_code.co_filename), trace.tb_lineno)
        log.warning("[FAILURE] %s: %s: %s%s%s", where, type(error).__name__, error, source,
                    "" if count == 1 else " (seen %d times)" % count)
    except Exception:
        # WARNING: the failure line writer itself; with the log failing there is nowhere left to write (R24 lets crash writers stay quiet).
        pass


_log_swallowed = log_swallowed



_throttled_line_last = {}
_throttled_line_lock = threading.Lock()


def log_throttled(logger, key, interval_s, message, *args, level=logging.WARNING):
    """Writes message on logger at most once per interval_s seconds for each key; the one shared copy of the scripts' throttled lines."""
    # WARNING: like log_swallowed this runs on render and worker threads; it must never raise and never wait on anything but its own short lock.
    try:
        now = time.monotonic()
        mark = (getattr(logger, "name", ""), key)
        with _throttled_line_lock:
            if now - _throttled_line_last.get(mark, float("-inf")) < float(interval_s):
                return
            _throttled_line_last[mark] = now
            # WARNING: owner 2026-11-26: a key can hold a file name, so the marks are held to CACHE_PATH_MEMO_MAX; past it the marks older than an hour go (a line that was quiet that long may be written again).
            if len(_throttled_line_last) > CACHE_PATH_MEMO_MAX:
                for _old_mark in [m for m, at in _throttled_line_last.items() if now - at > 3600.0]:
                    _throttled_line_last.pop(_old_mark, None)
                if len(_throttled_line_last) > CACHE_PATH_MEMO_MAX:
                    _throttled_line_last.clear()
        logger.log(level, message, *args)
    except Exception as throttle_error:
        log_swallowed("performance_governor: writing a throttled line", throttle_error)

# ============================================================================
# SECTION: TUNABLES - every number the governor uses lives in this section
# ============================================================================

# VALUES CHANGE HERE
SHADOW_MODE = False
ACTIVE_MODE_DEFAULT = "standard"
TARGET_FPS = 60.0

# VALUES CHANGE HERE (hardware tiers: the boot scan rates the CPU model first; physical = effective physical cores, see weights below; the memory limits: under the first number of GB a PC is WEAK, under the second it can not be STRONG)
TIER_WEAK_MAX_PHYSICAL = 2
TIER_WEAK_MAX_LOGICAL = 4
TIER_WEAK_MIN_RAM_GB = 8.0
TIER_STRONG_MIN_RAM_GB = 16.0
# VALUES CHANGE HERE (minimum effective physical cores per CPU class for LOW / REFERENCE / STRONG; None = that class never reaches the tier; below LOW = WEAK)
TIER_MIN_EFFECTIVE_BY_CLASS = {"A": (6, None, None), "B": (4, 8, 10), "C": (3, 5, 8)}
EFFICIENCY_CORE_WEIGHT = 0.5

# VALUES CHANGE HERE (core budget by tier, Standard mode; never above physical - 2 except WEAK)
CORE_BUDGET_BY_TIER = {"WEAK": 1.0, "LOW": 2.0, "REFERENCE": 3.0, "STRONG": 4.0}
STRONG_BUDGET_HIGH = 5.0
STRONG_HIGH_AT_PHYSICAL = 10
CORE_BUDGET_RESERVED_CORES = 2
CORE_BUDGET_MIN = 1.0

# VALUES CHANGE HERE (mode multipliers and caps; the smart throttle runs in every mode)
MODE_NAMES = ("lite", "standard", "performance")
MODE_BUDGET_MULTIPLIER = {"lite": 0.5, "standard": 1.0, "performance": 1.5}
PERFORMANCE_RESERVE_FRACTION = 0.33
PERFORMANCE_RESERVE_MIN_CORES = 2
MODE_FACTOR_CAP = {"lite": 0.5, "standard": 1.0, "performance": 1.0}
TIER_FACTOR_CAP = {"WEAK": 0.5, "LOW": 1.0, "REFERENCE": 1.0, "STRONG": 1.0}

# VALUES CHANGE HERE (hard ceilings per lane and mode; None = shares the loudness lane)
CEILINGS = {
    "probe_and_duration": {"lite": 1, "standard": 3, "performance": 4},
    "loudness_and_bake": {"lite": 1, "standard": 2, "performance": 3},
    "music_loudness": {"lite": None, "standard": 1, "performance": 1},
    "whisper_slots": {"lite": 1, "standard": 1, "performance": 1},
    "cropdetect_threads": {"lite": 1, "standard": 2, "performance": 3},
}

# VALUES CHANGE HERE (extra lane slots added in Performance on a STRONG PC, on top of the CEILINGS row)
PERFORMANCE_STRONG_LANE_BONUS = {"probe_and_duration": 2, "loudness_and_bake": 1, "cropdetect_threads": 1}

# VALUES CHANGE HERE (duration probe threads: the pool is the probe lane's slots; a video playing divides it)
DURATION_WORKERS_WHILE_PLAYING_DIVISOR = 3

# VALUES CHANGE HERE (loudness scan dispatch: threads per round normally, and when nothing is playing or waiting; both capped by the loudness lane)
LOUDNESS_DISPATCH_WORKERS_BASE = 1
LOUDNESS_DISPATCH_WORKERS_SPARE = 2

# VALUES CHANGE HERE (VLC video decoder threads: the PC's effective physical cores less the reserved cores (left for the screen), never below the minimum or above the maximum; applied once, when the VLC engine is created; they do work only when the graphics card cannot decode a file)
VLC_AVCODEC_THREADS_RESERVED_CORES = 1
VLC_AVCODEC_THREADS_MIN = 1
VLC_AVCODEC_THREADS_MAX = 4

# VALUES CHANGE HERE (VLC picture shrink, owner 2026-11-28: every picture is shrunk on the CPU to the Decode Resolution canvas (854 x 480 by default) after the graphics card decodes it; a 1080p file takes two full-size passes per picture; the scaler each mode uses: 0 = fast bilinear (least work), 1 = bilinear, 2 = bicubic (VLC's default, best looking); applied when the VLC engine is created, and the main engine is rebuilt when the mode changes it)
VLC_SCALER_BY_MODE = {"lite": 0, "standard": 2, "performance": 2}

# VALUES CHANGE HERE (VLC hardware video decoding: when on, every video file the main engine opens asks VLC to decode on the graphics card, on Windows, when the boot scan found a real graphics card whose rating has a video decoder (or a card it cannot rate); a file the card cannot decode is decoded by the CPU, file by file)
VLC_HW_DECODE_ENABLED = True

# VALUES CHANGE HERE (Whisper thread formulas; P = effective physical cores)
WHISPER_THREADS_LITE = 2
WHISPER_THREADS_STANDARD_MAX = 4
WHISPER_THREADS_STANDARD_MIN = 2
WHISPER_THREADS_STANDARD_DIVISOR = 2
WHISPER_THREADS_PERFORMANCE_MAX = 8
WHISPER_THREADS_PERFORMANCE_MIN = 2

# VALUES CHANGE HERE (shell mode headroom)
SHELL_HEADROOM_MIN_THREADS = {"standard": 1, "performance": 1}
SHELL_HEADROOM_FRACTION = {"standard": 0.10, "performance": 0.10}
SHELL_CORE_BUDGET_BONUS = 1.0
SHELL_CORE_BUDGET_RESERVED_CORES = 1
SHELL_PERFORMANCE_RESERVE_FRACTION = 0.15
SHELL_PERFORMANCE_RESERVE_MIN_CORES = 1
SHELL_LANE_BONUS = {"probe_and_duration": 1, "loudness_and_bake": 1, "cropdetect_threads": 1}
SHELL_VLC_AVCODEC_THREAD_BONUS = 1
SHELL_WHISPER_THREADS_STANDARD_MAX = 6
SHELL_WHISPER_THREADS_STANDARD_DIVISOR = 1

# VALUES CHANGE HERE (headroom left for the user's other programs: threads the app may use = logical threads - max(minimum, logical x fraction), never below the floor)
HEADROOM_MIN_THREADS = {"lite": 2, "standard": 3, "performance": 3}
HEADROOM_FRACTION = {"lite": 0.50, "standard": 0.25, "performance": 0.25}
AFFORDABLE_THREADS_FLOOR = 2
# VALUES CHANGE HERE (weak PCs: the app is the one thing such a PC is used for, so it keeps back only what Windows itself needs: this many threads of headroom in every mode instead of the mode's own, and the same number of cores out of the core budget; standard PCs keep their headroom and Performance unlocks theirs)
WEAK_HEADROOM_THREADS = 1

# VALUES CHANGE HERE (live caption cadence per mode; Standard = the values the captions were tuned on, Lite shares them)
CAPTION_CADENCE = {
    "lite": {"first_chunk_sec": 5.0, "first_overlap_sec": 3.0, "startup_chunk_sec": 10.0},
    "standard": {"first_chunk_sec": 5.0, "first_overlap_sec": 3.0, "startup_chunk_sec": 10.0},
    "performance": {"first_chunk_sec": 4.0, "first_overlap_sec": 2.5, "startup_chunk_sec": 8.0},
}

# VALUES CHANGE HERE (DVD player captions for regular video files, in milliseconds: wait for the caption-source lookup, wait for VLC to list a caption track, check interval, keep VLC's own subtitle track off after a burned-in file starts, check interval for that)
DVD_CAPTIONS_LOOKUP_TIMEOUT_MS = 20000
# WARNING: the longest the DVD load screen waits for the disc to say which one it is (a drive that has to spin up, or a busy PC); the disc then plays without its fixes.
# VALUES CHANGE HERE (game_deck.py dvd_video_is_playing: how often the screen saver's check looks whether the DVD picture moves)
DVD_MOVING_LOOK_EVERY_MS = 500
DVD_DISC_LOOK_TIMEOUT_MS = 20000
DVD_CAPTIONS_TRACK_TIMEOUT_MS = 8000
DVD_CAPTIONS_POLL_MS = 500
DVD_CAPTIONS_SUPPRESS_WATCH_MS = 20000
DVD_CAPTIONS_SUPPRESS_POLL_MS = 400
# VALUES CHANGE HERE (retro_tv_emulator.py, the DVD menu watch: a title the disc's own flag table calls not a menu, that shows this many menu signs within this many milliseconds, is treated as a menu from then on; some discs are mislabeled)
DVD_VETO_OVERRIDE_COUNT = 3
DVD_VETO_OVERRIDE_WINDOW_MS = 4000

# VALUES CHANGE HERE (Loudness Scan toggle, in milliseconds: how long the last picture stays on screen while the rebuilt VLC engine reopens the show)
LOUDNESS_HOLD_LAST_FRAME_MS = 3000

# VALUES CHANGE HERE (Visualizer Equalizer Grid: seconds the column heights take to follow the music level, the top dot fades in and out between whole dots, how fast the peak marker falls per second, longest frame time one step may use in seconds)
EQ_GRID_SMOOTH_SECONDS = 0.12
EQ_GRID_PEAK_FALL_PER_SECOND = 0.42
EQ_GRID_MAX_STEP_SECONDS = 0.1

# VALUES CHANGE HERE (Visualizer flying styles, Neon Starfield and Warp Tunnel: seconds the flying speed takes to ease toward the speed the music asks for, the slowest steady speed it may ever have so it never stops, the fastest speed (the starfield in depth per second, the tunnel in rings per second), longest frame time one step may use in seconds)
FLIGHT_SPEED_EASE_SECONDS = 3.0
FLIGHT_STARFIELD_MIN_SPEED = 0.35
FLIGHT_STARFIELD_MAX_SPEED = 1.4
FLIGHT_TUNNEL_MIN_SPEED = 0.40
FLIGHT_TUNNEL_MAX_SPEED = 1.10
FLIGHT_MAX_STEP_SECONDS = 0.1

# VALUES CHANGE HERE (a WEAK PC whose CPU is decoding the playing video, because the graphics card has no decoder for that file: the most ffmpeg background scans that may run at once, so the scans do not fight the decoder for the cores; the scans are slowed to this many at a time, never stopped)
WEAK_CPU_DECODE_MAX_SCANS_AT_ONCE = 1

# VALUES CHANGE HERE (throttle level -> allowance factor; level 4 pauses everything non-priority)
LEVEL_FACTOR = (1.0, 0.75, 0.5, 0.25, 0.0)
MAX_LEVEL = 4

# VALUES CHANGE HERE (scan pace between units of work = base pace / max(floor, LEVEL_FACTOR[level]); 0.25 = at most 4x slower)
PACE_FACTOR_FLOOR = 0.25

# VALUES CHANGE HERE (pressure thresholds, all relative to the frame budget)
BUSY_RATIO_LEVELS = ((1.00, 1), (1.20, 2), (1.50, 3), (2.00, 4))
WORST_BUMP_RATIO = 3.0
SYSTEM_CPU_LEVELS = ((90.0, 1), (95.0, 2))
LOST_PICTURE_LEVELS = ((3, 1), (10, 2))
LOST_AUDIO_IMMEDIATE_LEVEL = 3
DRIVE_DEGRADED_LEVEL = 1

# VALUES CHANGE HERE (timing; tighten fast, relax slowly)
SUSTAIN_SECONDS = 2.0
RELAX_COOLDOWN_SECONDS = 15.0
RELAX_STEP_SECONDS = 5.0
EVENT_WINDOW_SECONDS = 1.5
# VALUES CHANGE HERE (learning the wait before the level comes down, from how this PC behaves: when the level climbs again within RELAX_RELAPSE_SECONDS of a step down, the calm wait before the next step down doubles, up to RELAX_COOLDOWN_MAX_SECONDS; each step down that holds that long halves it back toward RELAX_COOLDOWN_SECONDS)
RELAX_RELAPSE_SECONDS = 30.0
RELAX_COOLDOWN_MAX_SECONDS = 120.0
# VALUES CHANGE HERE (owner 2026-11-25: after a tune, live captions, loudness scans and every other background job wait until the picture has run steady TUNE_STEADY_SECONDS with a streamed show's buffer filled, or TUNE_STEADY_MAX_SECONDS at most; captions from a file, baked in or saved, and a loudness gain already known, are used at once) (owner 2026-11-15, staged release after a tune: live captions start TUNE_CAPTION_START_DELAY_SECONDS after the new channel's first picture, and every other background job when the picture has run TUNE_STEADY_SECONDS (5 s, so 4 s after the captions start), counted from the first picture and never before it) (after a tuned channel's show starts, background work stays held until the picture has run TUNE_STEADY_SECONDS with no frames over their time and no lost pictures, and at most TUNE_STEADY_MAX_SECONDS; a tuned channel's first loudness scan starts only once the channel has stayed on screen TUNE_LOUDNESS_SETTLE_SECONDS, so flipping through channels does not start a scan on each one passed)
TUNE_STEADY_SECONDS = 5.0
TUNE_STEADY_MAX_SECONDS = 30.0
# VALUES CHANGE HERE (owner 2026-12-15, the owner's 2026-11-15 order brought back: "settle on channel for more then 5s, it buffers the next 5 secs ahead so by the time it reaches 10 secs, it starts a 5 sec buffer while it starts buffering the next sample. this only does not apply if you have the captions file"; live captions with no caption file start this many seconds after the new channel's first picture, and their first piece is the stretch LIVE_CAPTION_FIRST_CHUNK_AHEAD_SEC ahead of the picture)
TUNE_CAPTION_START_DELAY_SECONDS = 5.0
TUNE_LOUDNESS_SETTLE_SECONDS = 1.5
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs68: "having our video playback thread/cores maxing out on channel change, only running one thing ... after building up both buffers throttles down and juggles"; while a streamed show is still short of its buffer the hold is kept past TUNE_STEADY_MAX_SECONDS, up to TUNE_BUFFERS_MAX_SECONDS after the show started, and the hold ends early only once the picture holds its buffer, the live captions are JUGGLE_CAPTION_COMFORT_SECONDS ahead and no pictures were lost for TUNE_STEADY_SECONDS; 215 of 215 holds had run out on the clock with the old frame-time test)
TUNE_BUFFERS_MAX_SECONDS = 60.0

# VALUES CHANGE HERE (event kinds that do NOT restart the calm timer; the frames inside them are already not counted)
RELAX_NEUTRAL_EVENT_KINDS = ("channel_change", "guide_row_switch", "play_file")

# VALUES CHANGE HERE (saved mode keys and fingerprint bucket)
MODE_CONFIG_KEY = "performance_mode"
MODE_SOURCE_CONFIG_KEY = "performance_mode_source"
MODE_AUTO_CONFIG_KEY = "performance_mode_auto"
MODE_FINGERPRINT_CONFIG_KEY = "performance_hw_fingerprint"
RAM_FINGERPRINT_BUCKET_GB = 4.0

# VALUES CHANGE HERE (signal feed)
BUSY_WINDOW_SECONDS = 2.0
# VALUES CHANGE HERE (pressure test: each frame's busy time is judged against the frame time of the rate the app really ran that frame at (Lite menus run at the menu cap, games at the core's rate); the window's busy share is this percentile of those frame shares, so a few slow frames do not read as overload)
BUSY_RATIO_PERCENTILE = 0.75
# VALUES CHANGE HERE (the screen's own load, learned per screen (video, menu, game, other): learned while no background work runs, once the load level has held at the top for the settle seconds (all non-priority work is paused then), and when the last narrowing step has held for the settle seconds without lowering the busy share by the minimum gain; a reading below it lowers it at once; background work is blamed only for the share above it, and only when that share is at least the minimum excess; learn rate = how far one reading moves it; a move of at least the log step is logged, at most once per log interval per screen)
OWN_LOAD_LEARN_RATE = 0.2
OWN_LOAD_SETTLE_SECONDS = 6.0
OWN_LOAD_MIN_GAIN = 0.05
OWN_LOAD_MIN_EXCESS = 0.10
# VALUES CHANGE HERE (the minimum excess also grows with the screen's own load: at least this share of the own load, so the frame-to-frame swings of a screen already over its time are not read as background pressure, N11)
OWN_LOAD_MIN_EXCESS_SHARE = 0.15
OWN_LOAD_LOG_STEP = 0.10
OWN_LOAD_LOG_INTERVAL_SECONDS = 60.0
STALL_LOG_MS = 100.0
MIN_BUSY_SAMPLES = 5
FEED_INTERVAL_SECONDS = 1.0
LOSS_WINDOW_SECONDS = 5.0
MEDIA_START_GRACE_SECONDS = 3.0

# VALUES CHANGE HERE (schedule keeper, owner 2026-11-11, always on schedule is rule 1: while a file plays, every CHECK seconds the picture's real position is compared with the schedule's position; when the picture is more than TOLERANCE seconds behind (every stall of the drive or network leaves it further behind and nothing else pulls it back), it is moved to the schedule; after a move it waits COOLDOWN seconds, and after a file or channel change it waits GRACE seconds)
SCHEDULE_KEEPER_CHECK_SECONDS = 5.0
SCHEDULE_KEEPER_TOLERANCE_SECONDS = 2.5
SCHEDULE_KEEPER_COOLDOWN_SECONDS = 30.0
SCHEDULE_KEEPER_GRACE_SECONDS = 8.0

# VALUES CHANGE HERE (burn-in idle close: seconds with no input before the controls splash, the settings menu with every sub-menu in it, the file explorer and the TV guide close (the guide goes to the channel it was previewing); seconds before every popup closes by itself as if No or Cancel was picked: Quit, the shared Yes/No popup (clear media, reset, burn-in warnings, update), Restart, DVD exit, DVD back to menu, game exit, the controller Pick Layout popup and the wait for a controller button)
MENU_IDLE_CLOSE_SECONDS = 60.0
CONFIRM_POPUP_IDLE_CLOSE_SECONDS = 30.0
# VALUES CHANGE HERE (burn-in idle close for the server feature popups and the update popup: seconds with no input before the update popup, the share-files Yes/No, the clear-choice Yes/No and the reset-server Yes/No close by themselves as if No was picked)
SERVER_POPUP_IDLE_CLOSE_SECONDS = 60.0
# VALUES CHANGE HERE (Server menu: pixels of gap between the Under Construction banner and the edge of the open server's name box, the same on all four sides)
MANAGE_BANNER_GAP_PX = 4
# VALUES CHANGE HERE
UPDATE_POPUP_MAX_OPEN_SECONDS = 60.0
# VALUES CHANGE HERE (Channel Static colour button: the shortest gap between two steps, in seconds, so one press cannot jump over White)
STATIC_COLOR_CYCLE_MIN_SECONDS = 0.25

# VALUES CHANGE HERE (held W/A/S/D key: milliseconds before a hold in a menu or the guide starts repeating)
MENU_NAV_REPEAT_DELAY_MS = 400

# VALUES CHANGE HERE (channel Up/Down: milliseconds you must stay on a channel number before that channel is tuned; presses faster than this only change the number shown on the grey screen)
CHANNEL_SURF_HESITATE_MS = 400

# VALUES CHANGE HERE (channel menu Schedule row: milliseconds a picked scheduling mode must be left alone, with no other press, before the channel really switches to it and the next block is rebuilt; this is the one 5-second wait, the screen shows the pick at once)
SCHEDULE_MODE_COMMIT_HOLD_MS = 5000

# VALUES CHANGE HERE (channel menu Schedule row: how many stopping points are kept per channel; one is written each time a picked scheduling mode is committed and holds the playing file, the clock moment and the show positions at that moment, and only the newest ones are kept)
SCHEDULE_MODE_STOP_POINTS_KEPT = 3

# VALUES CHANGE HERE (typed channel number: milliseconds between the second digit and the tune; the show on air is hidden, muted and shut down the moment the second digit is typed)
CHANNEL_DIGIT_TUNE_DELAY_MS = 350

# VALUES CHANGE HERE (logging)
STATUS_LOG_INTERVAL_SECONDS = 5.0

# VALUES CHANGE HERE (boot load bar: first-boot guesses, replaced by measured times after one boot)
BOOT_BAR_DEFAULT_QUICK_SECONDS = 3.0
BOOT_BAR_DEFAULT_PATHS_SECONDS = 0.5
BOOT_BAR_DEFAULT_READY_SECONDS = 6.0
BOOT_BAR_DEFAULT_PER_TARGET_SECONDS = 0.6
BOOT_BAR_DEFAULT_OTHERS_SECONDS = 6.0
BOOT_BAR_DEFAULT_PRIME_SECONDS = 8.0
BOOT_BAR_LEARN_BLEND = 0.5
BOOT_BAR_MIN_PHASE_SECONDS = 0.05
BOOT_BAR_MAX_PHASE_SECONDS = 120.0
BOOT_BAR_MAX_BEFORE_DONE = 99.0
BOOT_BAR_CATCHUP_RATE_PER_SECOND = 12.0
BOOT_BAR_FINISH_RATE_PER_SECOND = 60.0
BOOT_BAR_CONFIG_KEY = "_boot_bar_costs"
# VALUES CHANGE HERE (playback stall watchdog: a main-loop pass longer than this many ms is a blocked loop, and the blocked time is never counted as a playback stall or a stopped picture; owner logs 2026-11-26: 1000 let a 0.9 s freeze plus VLC's slow picture count reach the stopped-picture rule)
LOOP_BLOCKED_GAP_MS = 500
# VALUES CHANGE HERE (milliseconds between retries when a wedged playback engine is replaced)
WEDGED_ENGINE_REPLACE_RETRY_MS = 5000
# VALUES CHANGE HERE (tester report: bytes read from the end of app_log.txt and of each crash file; the most warning, error and failure lines of app_log.txt kept; the most health report lines kept; the most lines kept from each crash file)
TESTER_REPORT_LOG_TAIL_BYTES = 524288
TESTER_REPORT_MAX_LOG_LINES = 300
TESTER_REPORT_MAX_HEALTH_LINES = 80
TESTER_REPORT_MAX_CRASH_LINES = 200
# VALUES CHANGE HERE (boot stall watchdog: seconds into boot before one [BOOT STALL] report names what is unfinished, 0 = off; seconds before the optional boot warm-up stops holding the loading screen, 0 = never)
BOOT_STALL_REPORT_SECONDS = 8.0
BOOT_PREWARM_MAX_SECONDS = 20.0
# VALUES CHANGE HERE (seconds boot may wait on readying the airing show of every streamed channel before the loading screen leaves; the rest carries on in the background, 0 = off)
BOOT_PRIME_MAX_SECONDS = 30.0
# VALUES CHANGE HERE (boot priming of the streamed channels: the files readied at once, and the share of the whole PC's processor the rush may use before it pauses a moment, owner 2026-11-17)
BOOT_PRIME_WORKERS = 6
# VALUES CHANGE HERE (boot server check: the most seconds boot waits for the saved server to connect and its channels to come in before the priming starts, owner 2026-11-17)
BOOT_SERVER_CONNECT_WAIT_SECONDS = 10.0
BOOT_PRIME_CPU_CEILING_PERCENT = 97.0
# VALUES CHANGE HERE (boot bar weighting and file holds: how much of each file's slice of the bar follows its size, 0 = every file the same slice, 1 = slice follows size only; the most of its slice an unfinished file may fill; the fewest seconds one file may hold the bar before it is skipped (the real limit is the time the whole bar is expected to take); files probed at once; threads reading file sizes; seconds allowed to read one file's size)
BOOT_BAR_FILE_SIZE_WEIGHT = 0.5
BOOT_BAR_INFLIGHT_CAP = 0.9
BOOT_UNIT_HOLD_MIN_SECONDS = 5.0
BOOT_PREWARM_OTHER_WORKERS = 4
# VALUES CHANGE HERE (retro_tv_emulator.py _warm_airing_files_pass, owner 2026-11-14: after boot, after a server profile is opened and after a server is connected, every other channel's airing file gets its picture box and then its gain, one file at a time, resting AIRING_WARM_GAP_SECONDS between two files and starting AIRING_WARM_START_DELAY_SECONDS after the trigger so the channel being tuned comes first)
AIRING_WARM_GAP_SECONDS = 0.5
AIRING_WARM_START_DELAY_SECONDS = 3.0
BOOT_FILE_SIZE_WORKERS = 8
BOOT_FILE_SIZE_TIMEOUT_SECONDS = 1.5
# VALUES CHANGE HERE (boot drive wake-up: the most seconds boot waits for a sleeping media hard drive to spin up before it carries on without it, 0 = do not wake drives at boot)
BOOT_DRIVE_WAKE_SECONDS = 15.0
# VALUES CHANGE HERE (keep-awake: seconds between the reads that keep every media hard drive awake while the app is up, owner 2026-11-06, 0 = off; the most seconds one drive may take to answer before the next round)
DRIVE_KEEP_AWAKE_INTERVAL_SECONDS = 120.0
# VALUES CHANGE HERE (owner 2026-11-28, plan step C1: the server service leaves to the program on the same PC the drives the program kept awake within this many seconds; older than that, the program is taken to be closed and the service reads them itself)
DRIVES_KEPT_AWAKE_FRESH_SECONDS = 300.0
DRIVE_KEEP_AWAKE_READ_TIMEOUT_SECONDS = 10.0
# VALUES CHANGE HERE (owner 2026-11-17, how often the program looks for a media drive it has not measured yet, so a new drive or the first media on a drive is measured within seconds instead of at the next keep-awake round)
DRIVE_WATCH_SECONDS = 10.0
# VALUES CHANGE HERE (owner 2026-11-17, drive profile: MB read from a real file on each drive to measure its read speed, seconds before a drive's speed is measured again, MB read from the start and from the end of each airing file at every keep-awake round so its index is in the PC's file cache, seconds before the same file is read that way again, how many such files are remembered)
DRIVE_PROFILE_SAMPLE_MB = 8
DRIVE_PROFILE_MAX_AGE_SECONDS = 604800.0
DRIVE_READY_HEAD_MB = 6
DRIVE_READY_TAIL_MB = 2
DRIVE_READY_RENEW_SECONDS = 300.0
DRIVE_READY_KEEP_FILES = 256
# VALUES CHANGE HERE (owner 2026-11-17, first-run scan capacity test: seconds after the program is up before it first looks for a quiet moment, seconds between tries when the PC was busy, days before it is measured again; most scans tried at once; seconds of sound and of picture each test scan works through; the most seconds one step may take; a step must be this much faster than the one before to count; the processor use at which the test stops adding scans)
SCAN_CAPACITY_START_DELAY_SECONDS = 30.0
SCAN_CAPACITY_RETRY_SECONDS = 600.0
SCAN_CAPACITY_MAX_AGE_DAYS = 60.0
SCAN_CAPACITY_MAX_WORKERS = 6
SCAN_CAPACITY_AUDIO_SECONDS = 900
SCAN_CAPACITY_VIDEO_SECONDS = 45
SCAN_CAPACITY_STEP_TIMEOUT_SECONDS = 20.0
SCAN_CAPACITY_MIN_GAIN = 0.15
SCAN_CAPACITY_CPU_CEILING_PERCENT = 97.0
# VALUES CHANGE HERE (scan capacity test: seconds between two looks at the test scans while a step runs)
SCAN_CAPACITY_POLL_SECONDS = 0.1
# VALUES CHANGE HERE (owner 2026-11-17, the scan capacity test on the very first start: the longest the loading screen waits for it, and the share of the loading bar the test fills after the real loading, so a quick load of a few seconds sits near the first fifth and the test fills the rest; owner 2026-11-24: "make sure that first boot throttle scan stays in the boot load. not after it loads a channel", so the wait is only a safety limit for a test that is stuck, and a test that reaches it is stopped and finished on the next start's loading screen)
BOOT_CAPACITY_MAX_SECONDS = 120.0
BOOT_CAPACITY_BAR_SHARE = 0.8
# VALUES CHANGE HERE (owner 2026-11-17, the most seconds the first-start capacity test waits for the other loading steps (the media engine and the decks) to finish before it starts, so it never slows them)
BOOT_CAPACITY_WAIT_FOR_BOOT_SECONDS = 20.0
# VALUES CHANGE HERE (owner 2026-11-17, files the boot priming reads at once from one drive: for a drive measured fast, for one measured slow; a drive is fast at or above this MB/s and at or under this first-byte ms, slow at or under this MB/s or at or above this first-byte ms; a drive not measured yet uses BOOT_PRIME_WORKERS)
BOOT_PRIME_WORKERS_FAST = 8
BOOT_PRIME_WORKERS_SLOW = 2
DRIVE_PROFILE_FAST_MB_S = 150.0
DRIVE_PROFILE_SLOW_MB_S = 40.0
DRIVE_PROFILE_FAST_FIRST_BYTE_MS = 30.0
DRIVE_PROFILE_SLOW_FIRST_BYTE_MS = 400.0
# VALUES CHANGE HERE (drive profile: a first read slower than this many milliseconds is a drive spinning up or a share reconnecting and is never remembered; the share of the gap a new first-read time moves the remembered one (1 = take the new time whole); bytes read at a time by an uncached read)
DRIVE_PROFILE_SPIN_UP_MS = 2000.0
DRIVE_PROFILE_SMOOTHING = 0.5
DRIVE_PROFILE_UNCACHED_CHUNK_BYTES = 1048576

# VALUES CHANGE HERE (Advanced Settings menu: width of every bar in pixels; text padding inside a bar; gap between a bar and its side pill or button; pixels between the two columns (owner 2026-11-28); the smallest gap between rows (the rows are spread evenly under the title); space kept free above the Close button; how fast a too-long label scrolls in pixels per second, the pause in seconds at each end of the scroll, and how many times per second the menu is redrawn while one scrolls)
ADVANCED_MENU_BAR_WIDTH = 360
ADVANCED_MENU_TEXT_PAD = 18
ADVANCED_MENU_SIDE_GAP = 20
ADVANCED_MENU_COLUMN_GAP = 40
ADVANCED_MENU_ROW_GAP_MIN = 8
ADVANCED_MENU_BOTTOM_RESERVED = 70
ADVANCED_MENU_SCROLL_SPEED_PX = 55
ADVANCED_MENU_SCROLL_PAUSE_SECONDS = 1.0
ADVANCED_MENU_SCROLL_STEPS_PER_SECOND = 20

# VALUES CHANGE HERE (Step 8 gates: how often a job waiting at a gate looks again)
GATE_POLL_SECONDS = 0.25

# VALUES CHANGE HERE (owner 2026-12-15: "are scans not pausing/slowing to a crawl and waiting for the channel changing to stop for more the 30 secs"; from the channel button, background work that has not started yet (scans, schedule rows, probes, warm-ahead reads) waits until this many seconds after the last channel change, and longer while the new show's picture is not steady yet (TUNE_STEADY_SECONDS, TUNE_STEADY_MAX_SECONDS); every new change starts the seconds again)
TUNE_BACKGROUND_HOLD_SECONDS = 30.0
# VALUES CHANGE HERE (owner 2026-12-14: "if a caption or any other scan or transfer is happening when a channel change happens, it slows drastically or even pauses if needed to get good channel changing right away. the scans hold to check if your done changing channels before proceeding": the background helper programs already running (ffmpeg scans) are paused at a tune and go on once the tune hold ends, or after this many seconds at most; and on the server, how many seconds after a User last changed channel its scans stay paused)
TUNE_PAUSE_HELPERS_MAX_SECONDS = 45.0
SERVER_TUNE_SETTLE_SECONDS = 30.0
BOOT_PREWARM_GATE_WAIT_SECONDS = 5.0
WHISPER_GATE_KEEP_LEAD_SECONDS = 10.0
WHISPER_GATE_MAX_HOLD_SECONDS = 30.0
WHISPER_PREFETCH_GATE_WAIT_SECONDS = 30.0
WHISPER_UNLOAD_WAIT_SECONDS = 20.0
GAME_FRAME_TIMING_LOG_SECONDS = 5.0
GAME_FRAME_TIMING_EARLY_SECONDS = 20.0
GAME_FRAME_TIMING_EARLY_LOG_SECONDS = 1.0
# VALUES CHANGE HERE (libretro_core.py, owner 2026-12-04 "for sure anything that repeats in the logs": a game's timing window is written always when a tick took this many ms or more or a tick caught up, and otherwise at most once in this many seconds)
GAME_FRAME_TIMING_SLOW_TICK_MS = 40.0
GAME_FRAME_TIMING_QUIET_LOG_SECONDS = 60.0
GAME_PAD_POLL_HZ = 120.0
GAME_PAD_SNAPSHOT_MAX_AGE_SECONDS = 0.25
GAME_PAD_WARMUP_MAX_WAIT_SECONDS = 3.0
GAME_PAD_POLL_IDLE_STOP_SECONDS = 2.0
ACTIVITY_LOOKBACK_SECONDS = 3.0
ATTRIBUTION_LOG_INTERVAL_SECONDS = 30.0


# VALUES CHANGE HERE (boot hardware scan)
BOOT_SCAN_INTEL_GEN_CLASS = ((7, "A"), (11, "B"), (99, "C"))
BOOT_SCAN_AMD_SERIES_CLASS = ((2, "A"), (6, "B"), (99, "C"))
BOOT_SCAN_BORDERLINE = (("intel", 11), ("amd", 5))
BOOT_SCAN_CLASS_START_MODE = {"A": "lite", "B": "standard", "C": "standard"}
BOOT_SCAN_TOP_MIN_PHYSICAL = 8
BOOT_SCAN_BORDERLINE_PROMOTE_MIN_PHYSICAL = 6
BOOT_SCAN_PERFORMANCE_SCAN_TIERS = ("REFERENCE", "STRONG")
BOOT_SCAN_PERFORMANCE_SCAN_MIN_EFFECTIVE = 6
BOOT_SCAN_LOW_CORES_BELOW = 4
BOOT_SCAN_LOW_RAM_GB = 8.0
BOOT_SCAN_FALLBACK_CLASS = "C"
BOOT_SCAN_EFFECTS_MAX_MODE = "standard"
BOOT_SCAN_FINGERPRINT_BUCKET_GB = 4.0

# VALUES CHANGE HERE (boot GPU rating: each graphics chip name is matched against these patterns top to bottom, first match wins: (pattern, vendor, family, about the year it came out, the video formats its decoder plays); an empty format list = no video decoder; a chip that matches nothing is rated "unknown" and is still allowed to try hardware decoding)
BOOT_SCAN_GPU_TABLE = (
    (r"basic render|basic display", "microsoft", "software", 0, ()),
    (r"rtx\s*50\d\d", "nvidia", "rtx 50", 2025, ("h264", "hevc", "vp9", "av1")),
    (r"rtx\s*40\d\d", "nvidia", "rtx 40", 2022, ("h264", "hevc", "vp9", "av1")),
    (r"rtx\s*30\d\d|rtx\s*a\d{3,4}", "nvidia", "rtx 30", 2020, ("h264", "hevc", "vp9", "av1")),
    (r"rtx\s*20\d\d|gtx\s*16\d\d|quadro rtx", "nvidia", "rtx 20 / gtx 16", 2018, ("h264", "hevc", "vp9")),
    (r"gtx?\s*10[3-8]0|titan x|quadro p\d", "nvidia", "gtx 10 / gt 1030", 2016, ("h264", "hevc", "vp9")),
    (r"gtx\s*9[5-9]0|gtx\s*750|gtx\s*9\d0m|quadro m\d", "nvidia", "gtx 900 / 750", 2014, ("h264",)),
    (r"g[tx]{1,2}x?\s*[67]\d0|quadro k\d", "nvidia", "gt/gtx 600-700", 2012, ("h264",)),
    (r"g[tx]{1,2}x?\s*[45]\d0|quadro [0-9]{3,4}\b", "nvidia", "gt/gtx 400-500", 2010, ("h264",)),
    (r"geforce|quadro|nvs", "nvidia", "older geforce", 2008, ("h264",)),
    (r"\barc\b", "intel", "arc", 2022, ("h264", "hevc", "vp9", "av1")),
    (r"iris\(r\)?\s*xe|uhd graphics 7\d\d|uhd graphics$|intel\(r\) graphics$", "intel", "xe", 2020, ("h264", "hevc", "vp9", "av1")),
    (r"uhd graphics 6\d\d\b|hd graphics 6\d\d\b|iris\(r\)?\s*plus graphics 6\d\d\b", "intel", "uhd/hd 600", 2017, ("h264", "hevc", "vp9")),
    (r"hd graphics 5\d\d\b|iris\(r\)?\s*(pro )?graphics 5\d\d\b|iris\(r\)?\s*plus graphics 6[45]0", "intel", "hd 500", 2015, ("h264", "hevc")),
    (r"hd graphics [56]\d{3}|iris\(r\)?\s*(pro )?graphics 6\d{3}", "intel", "hd 5000-6000", 2014, ("h264",)),
    (r"hd graphics 4\d{3}|iris\(r\)?\s*(pro )?graphics 5\d{3}", "intel", "hd 4000-5000 (haswell)", 2013, ("h264",)),
    (r"hd graphics (2500|4000)", "intel", "hd 2500/4000", 2012, ("h264",)),
    (r"hd graphics", "intel", "hd graphics (older)", 2011, ("h264",)),
    (r"\bgma\b|media accelerator", "intel", "gma", 2008, ()),
    (r"rx\s*9\d{3}", "amd", "rx 9000", 2025, ("h264", "hevc", "vp9", "av1")),
    (r"rx\s*7\d{3}|radeon 7[0-9]0m", "amd", "rx 7000", 2022, ("h264", "hevc", "vp9", "av1")),
    (r"rx\s*6\d{3}|radeon 6[0-9]0m", "amd", "rx 6000", 2020, ("h264", "hevc", "vp9", "av1")),
    (r"rx\s*5\d{3}\b", "amd", "rx 5000", 2019, ("h264", "hevc", "vp9")),
    (r"vega|radeon\(tm\)? graphics$|radeon graphics$|radeon vii", "amd", "vega / apu", 2017, ("h264", "hevc", "vp9")),
    (r"rx\s*[45][0-9]0\b|rx\s*5[0-9]0x?\b", "amd", "rx 400-500", 2016, ("h264", "hevc")),
    (r"r[579]\s*[23m]\d\d|r9 fury|r9 nano", "amd", "r5/r7/r9", 2013, ("h264",)),
    (r"hd\s*[78]\d{3}", "amd", "hd 7000-8000", 2012, ("h264",)),
    (r"hd\s*[56]\d{3}", "amd", "hd 5000-6000", 2010, ("h264",)),
    (r"radeon|firepro|ati ", "amd", "older radeon", 2008, ("h264",)),
)
# VALUES CHANGE HERE (GPU age class from its year: up to the first year = A (old), up to the second = B, newer = C)
BOOT_SCAN_GPU_YEAR_CLASS = ((2013, "A"), (2018, "B"), (9999, "C"))


# VALUES CHANGE HERE (GPU frame path: adapter choice "monitor" or "fastest"; start-up self-check picture size, per-channel tolerance out of 255 and the share of values allowed past it; failures in a row before the GPU path is switched off for the run; device losses allowed per run; seconds to wait before reopening after a failure)
GPU_ADAPTER_POLICY = "monitor"
GPU_SELF_CHECK_SIZE = (640, 360)
GPU_SELF_CHECK_TOLERANCE = 2
GPU_SELF_CHECK_MAX_OVER_FRACTION = 0.001
GPU_FRAME_FAILURE_LIMIT = 3
GPU_DEVICE_LOST_LIMIT = 3
GPU_RETRY_COOLDOWN_SECONDS = 30.0
# VALUES CHANGE HERE (N7 owner 2026-11-03: the back-buffer size the GPU self-check is drawn at, the same for every window size, so switching between full screen and a window reopens the GPU path at once)
GPU_SELF_CHECK_TARGET_SIZE = (960, 540)
# VALUES CHANGE HERE (GPU frame path, the Video tab's Tint: colour shift per step away from 50, the same as the CPU picture pass)
GPU_PICTURE_TINT_PER_STEP = 1.5


# VALUES CHANGE HERE (stall stacks: when one main-loop frame has run longer than the first ms, a [STALL STACK] line in app_log.txt names where the screen thread is, again every repeat ms while that frame goes on, at most the max lines per frame, each with the innermost depth calls)
STALL_STACK_FIRST_MS = 1000
STALL_STACK_REPEAT_MS = 2000
STALL_STACK_MAX_PER_FRAME = 6
STALL_STACK_DEPTH = 14

# VALUES CHANGE HERE (owner logs 2026-11-20 and 2026-11-21: seconds between the lines that say where a new channel's first-show search is while it takes longer than this)
NEW_CHANNEL_FIND_STACK_EVERY_S = 3.0

# VALUES CHANGE HERE (owner 2026-11-23: the most seconds a channel whose first media was just added holds its first lineup while the show drawn at random from its whole list is measured; after it, the lineup starts with whatever is measured)
FIRST_SHOW_LEAD_HOLD_SECONDS = 10.0

# VALUES CHANGE HERE (owner log 2026-11-23 12:05: seconds a new channel's first-show scan keeps asking the scheduler for the show to air when the first answer named none; seconds between the asks)
NEW_CHANNEL_REASK_SECONDS = 3.0
NEW_CHANNEL_REASK_EVERY_S = 0.25

# VALUES CHANGE HERE (owner 2026-11-21, the playback thread: a channel change or playback step that runs longer than the first number writes one line naming how long it took; one that runs longer than the second is set aside, its call stack is written, and a fresh playback thread takes over so channel changes never stop)
PLAYBACK_STEP_SLOW_LOG_S = 1.0
PLAYBACK_STEP_STUCK_S = 10.0

# VALUES CHANGE HERE (owner test 2026-11-23: the longest the channel number keeps showing a channel handed to the playback thread before that tune has run)
PLAYBACK_TUNE_SHOWN_MAX_MS = 15000

# VALUES CHANGE HERE (owner 2026-11-21: the longest a background database write (the guide's future rows) waits between its turns for the playback thread to finish a step before it takes its next turn anyway)
PLAYBACK_STEP_ASIDE_MAX_S = 5.0

# VALUES CHANGE HERE (owner 2026-11-21, "STAY ON SCHEDULE AT ALL TIMES": how far ahead, and how many items at most, the scheduler prepares each station's next items with their clock starts, so the next item, a commercial break and a channel change are answered from them; the block on air and the next blocks, up to these)
HUB_PREPARED_AHEAD_SECONDS = 3600.0
HUB_PREPARED_ITEMS_MAX = 240
# VALUES CHANGE HERE (scripts/media/media_library.py _prepared_item: how many seconds before its own start the next item answers for when nothing else holds the moment)
HUB_PREPARED_GAP_SECONDS = 2.0
# VALUES CHANGE HERE (owner 2026-11-22: how many hours of each station's projected next blocks or cycles are kept in memory, so the prepared items carry on into the next block, the next day or the next Marathon cycle before it starts)
HUB_NEXT_BLOCKS_KEEP_HOURS = 26.0
# VALUES CHANGE HERE (owner 2026-11-21: how many of each station's prepared items get their open facts (length, loudness, picture size, file check) read ahead on a background thread, and how often one file's facts are read again)
OPEN_FACTS_WARM_ITEMS = 4
OPEN_FACTS_WARM_AGAIN_SECONDS = 60.0

# VALUES CHANGE HERE (owner 2026-11-21: seconds the server finder listens when the Server menu opens or Server Scan is pressed; servers announce every 2 s, so this hears each at least twice)
SERVER_SCAN_LISTEN_S = 4.5

# VALUES CHANGE HERE (guide history rebuild: most recent missed block occurrences recorded per channel at a block change)
GUIDE_REPLAY_MAX_BLOCKS = 60

# VALUES CHANGE HERE (schedule hub saved estimates: scanned episodes of one series needed before its unscanned episodes get the average as their saved estimate; length in seconds saved as the estimate of a movie that is not scanned yet)
HUB_SERIES_ESTIMATE_MIN_SCANNED = 2
HUB_MOVIE_ESTIMATE_SECONDS = 5400
# VALUES CHANGE HERE (media._episode_guess, owner 2026-12-05: the length an unscanned episode is placed with when neither its season nor its show has a scanned episode yet; it is measured when it airs or when the scan reaches it)
HUB_EPISODE_ESTIMATE_SECONDS = 2640

# VALUES CHANGE HERE (season guesses for loudness, picture box and length: scanned episodes of one season needed before its unscanned episodes borrow their values; the scanned episodes must agree within these limits (length in seconds, loudness in dB, picture rectangle and picture shape as shares of the frame) or nothing is guessed; seconds a worked-out guess is kept before it is worked out again)
SEASON_GUESS_MIN_SCANNED = 2
SEASON_GUESS_DURATION_SPREAD_SECONDS = 90.0
SEASON_GUESS_GAIN_SPREAD_DB = 2.0
SEASON_GUESS_PICTURE_RECT_TOLERANCE = 0.02
SEASON_GUESS_PICTURE_ASPECT_TOLERANCE = 0.02
SEASON_GUESS_CACHE_SECONDS = 30.0

# VALUES CHANGE HERE (schedule hub: seconds before the hub asks the library again about a file that has no measured length yet)
HUB_UNMEASURED_RECHECK_SECONDS = 30.0
# VALUES CHANGE HERE (owner log 2026-11-20: files read from the library per turn when a thread goes through a channel's list; one at a time, 1,873 new files kept a new channel's first show waiting 67 s; SQLite takes at most 999 values per query)
LIBRARY_ROWS_PER_READ = 400

# VALUES CHANGE HERE (milliseconds a channel must stay on Static for the file-scanning reason before the "SCANNING FILES" / "SCANNING MUSIC" banner shows; the banner is for a scan that is taking too long, not for every normal tune-in)
FIRST_FILE_SCANNING_BANNER_DELAY_MS = 10000

# VALUES CHANGE HERE (owner 2026-11-25: milliseconds of Static when media is loaded for the first time on an empty channel, before the black load wait starts: "there is a 2 second static before it goes to the black screen")
FIRST_MEDIA_STATIC_MS = 2000

# VALUES CHANGE HERE (schedule hub loudness: seconds before the hub asks the library again about a file that has no scanned gain on record)
HUB_GAIN_MISS_RECHECK_SECONDS = 900.0

# VALUES CHANGE HERE (schedule hub clock check: seconds either side of a slot edge in which the hub's answer for "what is on air now" may differ from the scheduler's without being reported; kept equal to HUB_ROW_GENERATION_START_TOLERANCE_SECONDS because rows that start that close to the scheduler's are kept, so the hub's edge is allowed to sit that far off)
HUB_CLOCK_COMPARE_GRACE_SECONDS = 60.0

# VALUES CHANGE HERE (schedule hub airing lookup: seconds the scheduler waits before asking the hub again for the airing entry after the hub had no matching row; the scheduler's own pick airs in the meantime)
HUB_AIRING_LOOKUP_RETRY_SECONDS = 1.0

# VALUES CHANGE HERE (schedule hub rows: a rebuilt block whose rows at already-aired positions start this many seconds away from the rows on record, or hold other files, gets its own set of rows and the old rows stay as history)
HUB_ROW_GENERATION_START_TOLERANCE_SECONDS = 60.0

# VALUES CHANGE HERE (schedule hub future rows: how many hours ahead of the clock the background step works out what each channel will air and saves it in the hub for the guide to read; 192 is the guide's seven day span plus one extra day)
HUB_FUTURE_HOURS_AHEAD = 192.0

# VALUES CHANGE HERE (update install: milliseconds the full bar stays up before the app hands over to the updater and restarts)
UPDATE_INSTALL_HOLD_AT_100_MS = 700

# VALUES CHANGE HERE (update install: milliseconds an update error stays up before the popup closes)
UPDATE_INSTALL_ERROR_SHOW_MS = 4000

# VALUES CHANGE HERE (update install: the download fills the bar up to this fraction; the rest of the bar moves on its own while the file is checked and unpacked, so the bar never looks stuck)
UPDATE_INSTALL_DOWNLOAD_CAP = 0.80

# VALUES CHANGE HERE (update install in shell mode: the download and the install share one bar; the download fills this fraction of it, 0.5 being the first half, and the update helper's install fills the rest before the computer restarts)
UPDATE_SHELL_DOWNLOAD_SHARE = 0.5

# VALUES CHANGE HERE (update install: milliseconds the bar takes to cover about two thirds of what is left of it while the file is checked and unpacked; it stops just short of full until the unpacking is done)
UPDATE_INSTALL_UNPACK_EASE_MS = 2500

# VALUES CHANGE HERE (update install: the fraction the bar stops at while the unpacking is still running)
UPDATE_INSTALL_UNPACK_HOLD_FRACTION = 0.99

# VALUES CHANGE HERE (schedule hub future rows, owner 2026-11-18: a channel's guide is worked out again only when one of its files got a length, measured or estimated, as the last step of that file's scan; it waits this many seconds after the last such length before it does, so a run of scans makes one update, and it saves this many rows per turn on the database, letting go between turns)
HUB_FUTURE_SETTLE_SECONDS = 20.0
HUB_FUTURE_ROWS_PER_TURN = 200

# VALUES CHANGE HERE (library: how many last-seen answers the library keeps for the screen thread to use while the database is busy)
SCREEN_LIBRARY_MEMO_MAX = 20000
# VALUES CHANGE HERE (media_library.py, owner logs 2026-11-25, server PC in profile mode: most file paths whose content key is kept in memory, so a tune never waits for the database to turn a path into its key)
PATH_KEY_MEMO_MAX = 50000
# VALUES CHANGE HERE (main script, the HUB buffer manager, owner 2026-11-27: "a 4 show buffer done with everything but captions at all times", "commercials and bumpers have their own stay ahead by 2 commercial breaks rule", "music has its buffers 8 songs forward" (owner 2026-12-19: "cache the songs, 10 in advance"): shows after the one on air, whole commercial breaks, songs on a music channel; seconds between [READY] lines; header reads, picture-box scans and loudness requests one pass may start)
HUB_BUFFER_SHOWS = 4
HUB_BUFFER_BREAKS = 2
HUB_BUFFER_SONGS = 10
HUB_BUFFER_REPORT_SECONDS = 60.0
HUB_BUFFER_HEAVY_PER_PASS = 4
# VALUES CHANGE HERE (main script, each channel's show clock, owner 2026-11-28: "a heads up the show is changing soon communication with the cache manager so it can step in per channel"; seconds before the show on air ends that its channel's next show and the one that joins the cards are made ready)
HUB_SHOW_HEADS_UP_SECONDS = 60.0
# VALUES CHANGE HERE (main script, the cache manager, owner 2026-11-28: when a channel has more to fill than one pass's HUB_BUFFER_HEAVY_PER_PASS, the next part starts this many seconds later, for those channels only)
HUB_MORE_WORK_PAUSE_SECONDS = 1.0
# VALUES CHANGE HERE (main script, each channel's show clock, owner send_logs109 2026-12-29: seconds until a channel is looked at again when its show ended while it was being looked at, and when no rows could be read for it)
HUB_SHOW_OVER_RETRY_SECONDS = 1.0
HUB_NO_ROWS_RETRY_SECONDS = 60.0
# VALUES CHANGE HERE (owner 2026-11-27, no extra reads: a share's drive speed is taken from a header-and-index read that took at least this long; a quicker one came from the copy already on this PC)
INDEX_SPEED_MIN_READ_SECONDS = 0.2
# VALUES CHANGE HERE (owner 2026-11-27: seconds a User waits for the server's copy of a video's header and index before it reads it over the share itself)
INDEX_FROM_SERVER_WAIT_SECONDS = 20.0

# VALUES CHANGE HERE (hub writer tick: seconds between the scheduler's bookkeeping passes for the channel on screen)
HUB_WRITER_WATCHED_SECONDS = 0.5

# VALUES CHANGE HERE (hub writer tick: seconds the writer leaves a station alone after a pass that left it with no kept record, such as a Static station)
HUB_WRITER_STATIC_RECHECK_SECONDS = 60.0

# VALUES CHANGE HERE (hub writer tick: seconds between the scheduler's bookkeeping passes for each other channel, one channel per pass)
HUB_WRITER_OTHER_CHANNEL_SECONDS = 20.0

# VALUES CHANGE HERE (schedule hub slot-mode switch: seconds a channel's slot mode must stay unchanged before the hub puts its current set of rows aside and opens a new one, so cycling through modes quickly changes nothing in the hub)
HUB_MODE_SWITCH_SETTLE_SECONDS = 0.5

# VALUES CHANGE HERE (fall back to Static, owner 2026-11-25: "if you are playing video and it fails or drops out... it falls straight to static with an error when the video stops": milliseconds a picture that has played may hold still, a short hitch, before Static and the banner; it must stay below the stall recovery time PLAYBACK_STALL_TIMEOUT_MS)
STALL_FORCES_STATIC_MS = 2000

# VALUES CHANGE HERE (fall back to Static on a channel's first load, server side only (a server profile on screen, or a channel streamed from a server): milliseconds the channel you just tuned to may go without its first picture before the screen shows Static and the red banner; longer than STALL_FORCES_STATIC_MS because the first show is still being measured and opened (owner log 2026-11-06 08:31: ch05 first picture took about 8 s on a cold start); it must stay below PLAYBACK_INITIAL_BUFFER_TIMEOUT_MS)
STALL_FORCES_STATIC_FIRST_LOAD_MS = 10000
# VALUES CHANGE HERE (owner 2026-11-18: the same first-load wait for a Regular-mode channel, which needs no server's extra time: milliseconds of the loading background (black or grey) from the tune, or from media arriving on a channel that sat on Static, before Static and the reason's banner; it also replaces FIRST_FILE_SCANNING_BANNER_DELAY_MS for a Regular channel whose first file is still being measured)
REGULAR_FIRST_LOAD_STATIC_MS = 7000

# VALUES CHANGE HERE (server catch-up, owner 2026-11-11: only while a User catches up after the server changed what it shares, for SERVER_CATCHUP_WINDOW_SECONDS after the last such schedule: milliseconds a playing channel may go without a new picture before Static and the banner, and before the stall recovery; every other time STALL_FORCES_STATIC_MS and PLAYBACK_STALL_TIMEOUT_MS apply unchanged; the recovery stays later than the Static)
SERVER_CATCHUP_WINDOW_SECONDS = 120.0
SERVER_CATCHUP_STATIC_MS = 10000
SERVER_CATCHUP_RECOVERY_MS = 12000

# VALUES CHANGE HERE (loudness scan sampling: each sample window is this many seconds of audio (how many windows a file gets is LOUDNESS_SCAN_WINDOW_COUNTS below); a file up to the whole-file length is scanned whole)
LOUDNESS_SCAN_WINDOW_SECONDS = 60.0
LOUDNESS_SCAN_WHOLE_FILE_MAX_SECONDS = 180.0

# VALUES CHANGE HERE (loudness scan window count by length: each pair is (longest file in seconds, windows), the last pair (None, windows) is for anything longer; windows are evenly spaced; a background first scan stops early once this many windows agree within the LU given, read from the middle, the start and the end of the file first)
LOUDNESS_SCAN_WINDOW_COUNTS = ((600.0, 3), (1500.0, 4), (3600.0, 5), (5400.0, 6), (9000.0, 7), (None, 9))
LOUDNESS_SCAN_EARLY_STOP_WINDOWS = 3
LOUDNESS_SCAN_EARLY_STOP_LU = 1.5

# VALUES CHANGE HERE (one loudness goal for every file: TV dialogue, commercials and music all aim at the target LUFS (ATSC A/85, -24); the station level in dB is then added to every file alike; False for the whole-file peak check skips an extra whole-file read of the true peak when a boosted peak lands near the ceiling)
LOUDNESS_TARGET_LUFS = -24.0
LOUDNESS_STATION_LEVEL_DB = 7.0
LOUDNESS_WHOLE_FILE_PEAK_CHECK = False

# VALUES CHANGE HERE (gain double-check, right away: a scan whose measured loudness lands more than this many dB from the target (the station level not counted) scans this many more batches of windows, each batch the size given below; the gain is then worked out from every window together)
GAIN_CHECK_DRASTIC_DB = 4.0
GAIN_CHECK_DRASTIC_EXTRA_BATCHES = 2

# VALUES CHANGE HERE (gain double-check, after the fact: a file whose gain is this many dB or more from the middle gain of its season folder is scanned again once with this many more batches of windows, and its gain is worked out from every window together; the season folder needs at least the second number of scanned files, the file itself included, before any file in it is compared)
GAIN_CHECK_NEIGHBOR_DB = 3.0
GAIN_CHECK_BUNDLE_MIN_SCANNED = 4
GAIN_CHECK_RECHECK_EXTRA_BATCHES = 2

# VALUES CHANGE HERE (gain double-check, where the new windows go: windows per extra batch; the share of one window a new window may overlap an earlier window, 0 meaning never)
GAIN_CHECK_EXTRA_BATCH_WINDOWS = 3
GAIN_CHECK_MAX_OVERLAP = 0.5

# VALUES CHANGE HERE (scheduler catch-up: most recent missed blocks replayed per channel at a block change; most cycles replayed inside one missed block)
CATCH_UP_MAX_BLOCKS = 3000
CATCH_UP_MAX_CYCLES_PER_BLOCK = 1000


# ============================================================================
# SECTION: Main script values (read by retro_tv_emulator.py)
# ============================================================================

# VALUES CHANGE HERE
BETWEEN_LOUDNESS_PROBES_SECONDS = 0.5

# VALUES CHANGE HERE
PROBE_IDLE_SLEEP_SECONDS = 20.0

# VALUES CHANGE HERE (pipeline pacing)
SCAN_PIPELINE_PREEMPT_CHECK_SECONDS = 5.0
SCAN_GATHER_LIBRARY_LOOKUPS = 400

# VALUES CHANGE HERE
PICTURE_BOX_PAUSE_RECHECK_SECONDS = 5.0

# VALUES CHANGE HERE
DURATION_PRECACHE_PAUSE_RECHECK_SECONDS = 5.0
DURATION_PRECACHE_IDLE_SLEEP_SECONDS = 20.0

# VALUES CHANGE HERE (used only when a bezel image has no transparent screen hole to measure, and before the boot preloader has measured it)
TV_BORDER_KNOWN_CUTOUTS = {
    "bezel":  (0.2943, 0.2434, 0.3523, 0.4591),
    "bezel1": (0.2053, 0.1344, 0.5060, 0.6595),
    "bezel2": (0.0774, 0.1402, 0.5646, 0.7181),
}

# VALUES CHANGE HERE
TV_BORDER_OSD_OFFSET = (48, 64)
# VALUES CHANGE HERE (bezels whose number and song title sit further in from the picture's top right corner than the others, in picture pixels (from the right edge, from the top edge); bezel3's glass has deep rounded corners that hid the number and cut the title off at the top, so both come in to the spot the owner marked on 2026-11-06)
TV_BORDER_OSD_OFFSET_BY_STEM = {
}
# VALUES CHANGE HERE (bezels whose on-picture channel number and song title offsets above are in the picture's own pixels, the same spot the number has with Bezel off, so inside the bezel they shrink with the picture; on the others the offsets are in finished screen pixels)
TV_BORDER_OSD_OFFSET_PICTURE_PX_STEMS = ("bezel2",)
# VALUES CHANGE HERE (the windowed-mode window size, in pixels, that the on-picture channel number and song title spots were set in; on the bezels above they scale with the window so full screen shows them in the same place)
TV_BORDER_OSD_REFERENCE_WINDOW = (1276, 717)

# VALUES CHANGE HERE
PIXEL_ORBITER_MARGIN_PX = 3
PIXEL_ORBITER_INITIAL_DELAY_MS = 2 * 60 * 1000

# VALUES CHANGE HERE
PIXEL_ORBITER_PERIOD_MS = 60 * 1000
# VALUES CHANGE HERE (retro_tv_emulator.py, the green banner for a controller connecting or leaving, owner 2026-11-14: no banner this many milliseconds after the program starts, because the pads already plugged in announce themselves then; the same pad's same news is not shown again within the repeat time, so a Bluetooth pad that drops and returns does not flood the banner bar)
CONTROLLER_BANNER_QUIET_AFTER_BOOT_MS = 8000
CONTROLLER_BANNER_REPEAT_MS = 3000
# VALUES CHANGE HERE (retro_tv_emulator.py, the audio output follow, owner 2026-11-14: the watcher asks Windows which playback device is the default this often; a new default must be seen on this many polls in a row before the program follows it (a Bluetooth headset can flicker while it connects); two follows are at least this far apart; the sound system is reopened right away only when no music or Static noise is playing, else it waits at most this long for them to end; the picture's sound is muted this long while its output restarts so no pop is heard)
AUDIO_FOLLOW_POLL_SECONDS = 2.0
AUDIO_FOLLOW_SETTLE_POLLS = 2
AUDIO_FOLLOW_MIN_GAP_SECONDS = 5.0
AUDIO_FOLLOW_MIXER_WAIT_SECONDS = 20.0
AUDIO_FOLLOW_MUTE_SECONDS = 0.8
WAKE_LOCK_REFRESH_SECONDS = 30.0
# VALUES CHANGE HERE (retro_tv_emulator.py, going back to the Windows desktop from shell mode, owner 2026-11-14: after the program starts Windows' own desktop it waits at most this long for the taskbar to appear, looking this often)
EXPLORER_START_WAIT_SECONDS = 12.0
EXPLORER_START_POLL_SECONDS = 0.25

# VALUES CHANGE HERE
PICTURE_BOX_FIT_RETRY_SECONDS = 2.0

# VALUES CHANGE HERE
PAN_SCAN_ANALYZE_EVERY_N = 2
PAN_SCAN_SMOOTHING = 0.08
PAN_SCAN_DEAD_ZONE = 0.04

# VALUES CHANGE HERE
PAN_SCAN_SHOT_SIG_LEN = 10
PAN_SCAN_SHOT_MEMORY_MAX = 40
PAN_SCAN_REMEMBER_GRACE_MS = 400
PAN_SCAN_SHOT_MATCH_THRESHOLD = 0.025

# VALUES CHANGE HERE
CRT_SHADER_CURVATURE_DEFAULT = 0.20

# VALUES CHANGE HERE
CRT_SHADER_CURVATURE = {
    "bezel":  0.08,
    "bezel1": 0.08,
    "bezel2": 0.08,
}

# VALUES CHANGE HERE
CRT_SHADER_VIGNETTE = 0.35

# VALUES CHANGE HERE
CRT_SCANLINE_MIN_LINES = 180

# VALUES CHANGE HERE
CRT_SCANLINE_MAX_LINES = 320
CRT_SCANLINE_DARKEN_FLOOR = 0.70
CRT_SCANLINE_BLOOM_GAMMA = 1.6
CRT_SCANLINE_BLOOM_STRENGTH = 0.95

# VALUES CHANGE HERE
STATIC_NOISE_REFRESH_MS = 110

# VALUES CHANGE HERE (Static Noise: how often the snow changes to another picture, in ms; smaller is faster, 40 is 25 changes a second; 25 was 40 changes a second, 16 is one on every frame of a 60 Hz screen)
STATIC_NOISE_AMBIENT_REFRESH_MS = 40
# VALUES CHANGE HERE (Static Noise: how many noise pictures are made once per screen size and shown in random order, never the same one twice running, so the snow shows no repeating pattern; how many screen sizes keep their pictures)
STATIC_NOISE_POOL_FRAMES = 12
STATIC_NOISE_POOL_SIZES = 3
# VALUES CHANGE HERE (Static Noise grain: the size in screen pixels of one speck of snow, 1 is the finest and costs the most to make, 3 was the snow until 2026-11-06, 4 is a little bigger so it can be seen; at most one new picture is made every STATIC_NOISE_BUILD_GAP_MS while the set fills, so the screen thread is never given a burst of them)
STATIC_NOISE_GRAIN_PX = 4
STATIC_NOISE_BUILD_GAP_MS = 80
# VALUES CHANGE HERE (Static Noise in Rainbow and Theme colour only: how often the snow changes to another picture, in ms, 40 is the same as White and Grey (since 2026-11-11, so the coloured snow looks like the white snow); and the share of the plain snow's speckle density it keeps, 1.0 is as dense as white and grey snow)
STATIC_NOISE_TINT_AMBIENT_REFRESH_MS = 40
STATIC_NOISE_TINT_DENSITY_SCALE = 1.0
# VALUES CHANGE HERE (Static transition and no-media Static in Rainbow and Theme colour only: how often the snow picture is made again, in ms, 110 is the same as White and Grey since 2026-11-11)
STATIC_NOISE_TINT_REFRESH_MS = 110
# VALUES CHANGE HERE (Static Noise: the snow's strength is baked into each picture's own see-through values in this many steps, because a picture with both its own see-through values and an overall strength drew about 8 times slower; how many baked pictures are kept, all sizes and strengths together)
STATIC_NOISE_STRENGTH_STEPS = 16
STATIC_NOISE_BAKED_MAX = 24

# VALUES CHANGE HERE (Static Noise snow: how thick the snow is, as a share of full strength; it stays at this one level, so its speed and thickness never change; the speck count of each snow picture follows STATIC_HEAVY)
STATIC_NOISE_FIXED_SEVERITY = 0.30
# VALUES CHANGE HERE (Static Noise Color Grey: the grey level, 0 to 255, of the grains of the snow and the reception lines; White uses full white. Owner 2026-12-14: the grey the old 150 showed with the Video tab's Brightness two notches up, 150 + 10 x 2.55)
STATIC_GREY_GRAIN_LEVEL = 176
# VALUES CHANGE HERE (the whole-screen Static (a channel change, a channel with nothing to play) in Static Noise Color Grey: the lowest and highest grey of its grains, 0 to 255, the highest left out; White is 100 to 155. Owner 2026-12-20 picked 55 to 100 from a sheet of shades: the old 10 to 55 showed almost black once the Video tab settings stopped reaching Static)
STATIC_GREY_SCREEN_RANGE = (55, 100)
# VALUES CHANGE HERE (Static Noise Color Rainbow and Theme: how see-through the coloured specks of the snow are, from 0 (not there) to 255 (solid), picked at random in this range per speck; the reception lines use 180 to 255, and the snow's own strength is applied on top)
STATIC_NOISE_TINT_SPECK_ALPHA = (35, 115)
STATIC_HEAVY = 0.62

# VALUES CHANGE HERE
WATERMARK_JUMP_TOLERANCE_PX = 2
WATERMARK_REPOSITION_HIDE_MS = 450
# VALUES CHANGE HERE (Water Mark: milliseconds after a file starts during which a move of the picture hides the badge until it settles; later in the show the badge just follows the picture and never blinks out)
WATERMARK_SETTLE_MS = 4000
WATERMARK_ALPHA = 150
# VALUES CHANGE HERE (File Explorer, owner 2026-12-18: a folder listing that leaves files out logs at most this many of them, with why)
FILE_EXPLORER_LEFT_OUT_LOGGED = 20
WATERMARK_MARGIN_FRAC = 0.12
# VALUES CHANGE HERE (Water Mark, owner 2026-12-18 "one shared corner for every image corner will lock too. and size up from that corner, but maxes out. cant get any bigger then the watermark i have now side to side, same distance up and down"): every watermark's see-through edges are trimmed and what is left is drawn as big as it fits in a box this fraction of the picture's width wide (the owner's R.T.V.E watermark as it was, twice the default's old 0.0891) and WATERMARK_MAX_HEIGHT_OF_WIDTH of that width high, its shape kept
WATERMARK_BOX_WIDTH_FRAC = 0.1782
WATERMARK_MAX_HEIGHT_OF_WIDTH = 1.0
# VALUES CHANGE HERE (Water Mark, owner 2026-12-18 "find out where the red lines are for the location of the bottom right corner of the watermark approved area. then make it the point that ever watermark images bottom right corner locks too"): every watermark's bottom-right corner sits this fraction of the picture's width in from its right edge and this fraction of its height up from its bottom, on every picture shape (measured on the owner's marked screenshots, one stretched to 16:9, one 4:3 between black bars: 119 of 1276 and 93 of 968 px from the right, 66 of 713 and 64 of 714 px from the bottom)
WATERMARK_CORNER_RIGHT_FRAC = 0.095
WATERMARK_CORNER_BOTTOM_FRAC = 0.091
# VALUES CHANGE HERE (Water Mark: a pixel this see-through or more counts as the empty edge that is trimmed, 0-255)
WATERMARK_TRIM_MIN_ALPHA = 9
# VALUES CHANGE HERE (Water Mark MIDDLE: a trimmed watermark this many times taller than wide goes to the bottom centre, this many times wider than tall to the right centre; any other stays in the bottom-right corner)
WATERMARK_SHAPE_RATIO = 1.5
# VALUES CHANGE HERE (Water Mark of a server channel: the biggest image file, in bytes, a server sends with a channel; a bigger one is left out and the server logs it)
WATERMARK_SERVER_MAX_BYTES = 131072
# VALUES CHANGE HERE (server_sync.py, saved captions, owner 2026-11-24: the server looks for newly saved captions this often (seconds) and sends them to every User as one batch; one message carries at most this many files' captions)
SERVER_CAPTIONS_PUSH_S = 300.0
SERVER_CAPTIONS_PER_MESSAGE = 10
# VALUES CHANGE HERE (server_sync.py, owner 2026-12-01 "low priority, wait its turn, every 10 finished captions": a User gets one batch of saved captions at most every this many seconds, and none for the second number of seconds after it changed channel)
SERVER_CAPTIONS_GAP_S = 5.0
SERVER_CAPTIONS_TUNE_QUIET_S = 15.0
# VALUES CHANGE HERE (owner 2026-11-27, header and index copies made by the server: the most videos one ask from a User may name)
INDEX_WANT_MAX_KEYS = 40
# VALUES CHANGE HERE (media/saved_captions.py: a captioned stretch closer than this many seconds to the next one, or to the start or end of the file, counts as joined to it; and the list of saved captions held is trusted this many seconds before the folder is listed again, as another program on this PC such as the server service may have written to it)
SAVED_CAPTIONS_JOIN_GAP_SECONDS = 1.0
SAVED_CAPTIONS_INDEX_FRESH_SECONDS = 30.0
# VALUES CHANGE HERE (server_captions.py, the server's caption scan, owner 2026-11-24: pieces of audio (seconds), how far ahead it reads the schedule (hours), how often it works its order out again and looks again when idle (seconds))
CAPTION_SCAN_CHUNK_SEC = 60.0
CAPTION_SCAN_LOOK_AHEAD_HOURS = 48.0
# VALUES CHANGE HERE (server_captions.py, owner 2026-11-27: "commercials and bumpers have their own stay ahead by 2 commercial breaks rule": the commercials of this many coming breaks of every channel are captioned right after every channel's item on air, before any channel's next show)
CAPTION_SCAN_BREAKS_AHEAD = 2
CAPTION_SCAN_REORDER_S = 300.0
# VALUES CHANGE HERE (server_captions._switched_off, owner 2026-12-26 send_logs105: "i turned of captions scans to see them speed up and they didnt"): how often, at most, the caption scan reads the Full Captions Scan switch again while it works, so it stops within this many seconds of the switch being turned off.
CAPTION_SCAN_SWITCH_READ_SECONDS = 5.0
CAPTION_SCAN_IDLE_LOOK_S = 60.0
# VALUES CHANGE HERE (server_captions.py: the rest after each piece as a share of the time it took, with the program closed and, with it open, by its performance mode; streaming to a User multiplies it by SERVER_SCAN_STREAMING_PAUSE_FACTOR)
CAPTION_SCAN_REST_CLOSED = 0.25
CAPTION_SCAN_REST_OPEN = {"lite": 8.0, "standard": 3.0, "performance": 1.5}
# VALUES CHANGE HERE (server_captions.py: the PC struggles when the whole PC is busier than this percent or the open program's throttle level is at least this; each struggling piece doubles the rest up to this many times)
CAPTION_SCAN_BUSY_CPU_PERCENT = 70.0
CAPTION_SCAN_STRAIN_LEVEL = 1
CAPTION_SCAN_BACKOFF_MAX = 16.0
# VALUES CHANGE HERE (server_captions.py: the scan stops after this many struggling pieces at the slowest pace and starts again once the PC has been calm this many seconds in a row; it checks the PC this often (seconds) while it waits)
CAPTION_SCAN_STOP_AFTER_STRAINED = 3
CAPTION_SCAN_CALM_TO_RESUME_S = 600.0
CAPTION_SCAN_CHECK_S = 5.0
# VALUES CHANGE HERE (server_captions.py, owner 2026-11-24: the scan stays at least this many seconds ahead of the picture; a stretch the picture reaches sooner is left to live captions, and a scan the schedule caught up with jumps to tomorrow's airings)
CAPTION_SCAN_MIN_LEAD_SECONDS = 1800.0
# VALUES CHANGE HERE (server_captions.py: caption model threads while the program is open, and the logical cores left free while it is closed)
CAPTION_SCAN_THREADS_APP_OPEN = 1
CAPTION_SCAN_THREADS_CLOSED_RESERVED = 1
# VALUES CHANGE HERE (server_captions.py, owner 2026-12-14 send_logs27: caption model threads while anyone watches a channel, this PC's program or a User streaming from it; playback and channel changes come first)
CAPTION_SCAN_THREADS_WHILE_WATCHED = 2

# VALUES CHANGE HERE
GAME_CORE_FPS_FALLBACK = 60.0
GAME_CORE_FPS_GUARD = (40.0, 120.0)
UI_COMPOSITOR_FPS = 60.0

# VALUES CHANGE HERE
STATUS_BANNER_DURATION_MS = 30000
# VALUES CHANGE HERE (one-line warnings in the shared banner bar, such as Game Music Not Found: seconds the bar stays up)
NOTICE_BANNER_SECONDS = 6.0
# VALUES CHANGE HERE (seconds a green good-news banner stays up)
NOTICE_BANNER_GOOD_SECONDS = 10.0

# VALUES CHANGE HERE
NATIVE_SUB_WATCH_MS = 20000
NATIVE_SUB_POLL_MS = 400

# VALUES CHANGE HERE
WATCHDOG_SPURIOUS_RESUME_BAIL_AFTER = 3
WATCHDOG_SPURIOUS_RESUME_WINDOW_MS = 20000

# VALUES CHANGE HERE
START_TIME_CONFIRM_MS = 800
# VALUES CHANGE HERE (owner log 2026-11-23 14:05 and 14:25, streaming PC: milliseconds a file streamed from a server's share may report its clock as 0 after it starts playing (VLC fills its network caching, SHARE_RELAY_VLC_CACHING_MS, before its clock starts) before the open is judged to have missed the start asked for; the 800 ms of START_TIME_CONFIRM_MS ran out while VLC was still filling, and the second seek it made was the skip and flicker on every channel change)
START_TIME_CONFIRM_STREAM_MS = 5000
# VALUES CHANGE HERE (owner 2026-12-14 send_logs26: milliseconds an open whose clock still reads 0 (with or without a picture shown, since 522oj) is waited on before it is judged to have missed its start; a slow server ran out the 5000 ms of START_TIME_CONFIRM_STREAM_MS before VLC's first picture, so it was sought from 0 a second time and came up seconds behind the schedule)
START_TIME_NO_PICTURE_MS = 15000

# VALUES CHANGE HERE (a picture that opens within this many milliseconds of the start asked for is left where it is and never sought again: a file with few keyframes (an .avi) lands a little before the time asked, and a seek only takes it back to the same keyframe, which is a visible skip)
START_TIME_ACCEPT_MS = 10000
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs69: "the user streaming pc is about 10-15 seconds behind"; an MP4, MKV or MOV opened through the relay landed 4 to 10 s before the time asked and was left there for the whole show; a file with an index (not an .avi) that opens more than this many milliseconds early is moved to the time asked at once, while the open is still coming up)
START_TIME_ACCEPT_INDEXED_MS = 1500
START_TIME_INDEXED_EXTENSIONS = (".mp4", ".m4v", ".mov", ".mkv", ".webm")

# VALUES CHANGE HERE
START_TIME_POLL_MS = 150

# VALUES CHANGE HERE
LOAD_BAR_TEXT_GAP = 3

# VALUES CHANGE HERE
FE_FOOTER_H = 108
FE_LEFT_W = 215
FE_LEFT_ROW_H = 40
FE_LEFT_REMOVE_W = 24
FE_COL_H = 34
FE_ROW_H = 34
FE_BTN_H = 42

# VALUES CHANGE HERE
FE_BTN_W = 210
FE_BTN_W_SM = 85
FE_ADDLOC_HDR_H = 40
FE_ADDLOC_W = 150

# VALUES CHANGE HERE
# WARNING: owner 2026-12-10 ("use the blue folder UI that the media organizer is using"): the file explorer's folder and file pictures are the Media Organizer's (scripts/organizer/ui/assets: folder.png, 20 x 20; file.png, video.png and music.png, 64 x 64, owner 2026-12-12), drawn at this size.
FE_ICON_W = 20
FE_ICON_H = 20
FE_ICON_GAP = 8

# VALUES CHANGE HERE
# WARNING: the same pictures beside each folder, drive and file of the DVD and CD pickers' list (Cover Art off), this many pixels tall at the menu's full size, with this gap before the name.
DISC_LIST_ICON_PX = 24
DISC_LIST_ICON_GAP_PX = 10
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-12 "these folders should all line up and the text follow the folder": the most rows of the DVD or CD picker's list measured for its widest row, which sets where the picture column starts)
DISC_LIST_WIDEST_ROWS = 2000

# VALUES CHANGE HERE
CHANGED_FILE_SWEEP_INTERVAL_S = 1800

# VALUES CHANGE HERE (series loudness learning: how many of the owner's most recent small changes in one series must agree before the rest of the series is offset by their middle; how many dB apart agreeing changes may be (all up or all down); a change bigger than this many dB on an episode that scans like its season sets the series at once; the most dB an offset may be; seconds after the owner's last press before the change is learned from)
LOUDNESS_LEARN_MIN_FILES = 3
LOUDNESS_LEARN_AGREE_DB = 2.0
LOUDNESS_LEARN_SINGLE_CHANGE_DB = 3.0
LOUDNESS_LEARN_MAX_OFFSET_DB = 12
LOUDNESS_LEARN_SETTLE_SECONDS = 5.0

# VALUES CHANGE HERE (picture drawing: a video file's size and date are kept while it plays; after a failed look the disk is asked again after this many seconds; the number of files kept at once is the second row)
FILE_IDENTITY_KEY_RETRY_SECONDS = 2.0
FILE_IDENTITY_KEY_CACHE_MAX = 32

# VALUES CHANGE HERE
GAIN_CHECK_FOLDER_REVISIT_S = 600

# VALUES CHANGE HERE
SCHED_MEMBERSHIP_CACHE_SECONDS = 5.0

# VALUES CHANGE HERE
ORDERED_CONTENT_CACHE_PRUNE_EVERY_MS = 60000
ORDERED_CONTENT_CACHE_LAST_PRUNE_MS = 0.0

# VALUES CHANGE HERE
MIXER_SEEK_TEST_ENCODERS = {
    ".mp3": "libmp3lame", ".ogg": "libvorbis", ".opus": "libopus", ".flac": "flac",
    ".wav": "pcm_s16le", ".aif": "pcm_s16be", ".aiff": "pcm_s16be",
    ".m4a": "aac", ".aac": "aac", ".wma": "wmav2",
}
MIXER_SEEK_TEST_SECONDS = 4
MIXER_SEEK_TEST_POSITION = 1.0

# VALUES CHANGE HERE
PRIME_DURATIONS_NEAR_TERM_N = 8

# VALUES CHANGE HERE
SCAN_SNAPSHOT_INTERVAL_S = 5.0
SCAN_SNAPSHOT_STALE_S = 15.0
# VALUES CHANGE HERE (the scan snapshot thread: after each rebuild it rests this many times as long as the rebuild took, so it never uses more than about 1 part in this number plus 1 of a core, however many files are being added; the longest that rest may be in seconds, which must stay below SCAN_SNAPSHOT_STALE_S)
SCAN_SNAPSHOT_DUTY_FACTOR = 8.0
SCAN_SNAPSHOT_MAX_REST_S = 10.0
# VALUES CHANGE HERE (owner 2026-11-18, audit A4: the scan snapshot is rebuilt only when something it reads changed, and at least this often in any case, in seconds)
SCAN_SNAPSHOT_MAX_SKIP_S = 60.0
SCAN_PICTURE_BOX_LOOKUPS_PER_BUILD = 200

# VALUES CHANGE HERE
MUSIC_PRECACHE_IDLE_SLEEP_SECONDS = 20.0
MUSIC_PRECACHE_BETWEEN_TRACKS_SECONDS = 0.5
MUSIC_PRECACHE_SAVE_THROTTLE_SECONDS = 10.0

# VALUES CHANGE HERE
GPU_DEDICATED_VRAM_FLOOR_BYTES = 512 * 1024 * 1024

# VALUES CHANGE HERE
SCAN_RETRY_LIMIT = 3
SCAN_DEAD_BURST_LIMIT = 5
SCAN_DEAD_BURST_WINDOW_S = 300.0

# VALUES CHANGE HERE
MAX_COMFORTABLE_VOLUME = 135

# WARNING: owner 2026-12-20 ("i can still see through the menu at full opacity. thats fully solid"): pygame's smoothscale drops a solid menu's alpha from 255 to as low as 251 when it shrinks it to the screen, so the picture showed faintly through.
# VALUES CHANGE HERE: how close to fully solid (0 to 255 alpha) a menu pixel must be after the menu is shrunk to the screen to be made fully solid again
MENU_SCALE_SOLID_SNAP = 6

# VALUES CHANGE HERE
SS_SPEED_FRAC_PER_S = 0.07
SS_VISIBLE_MIN_ALPHA = 24
SS_MAX_DT_S = 0.1


# VALUES CHANGE HERE (main script, values used inside its functions: bezel screen hole grow per bezel image, width and height multipliers, and the multiplier for a bezel not listed)
TV_BORDER_SCREEN_EXPAND = {
    "bezel":  (1.00, 1.00),
    "bezel1": (1.00, 1.00),
    "bezel2": (1.00, 1.00),
}
TV_BORDER_SCREEN_EXPAND_DEFAULT = (1.00, 1.00)
# VALUES CHANGE HERE (bezels whose picture grows to the right from the glass's left edge instead of from the middle; none now, because the picture fits the glass on every bezel, and growing it hid the right edge of the video under the bezel)
TV_BORDER_SCREEN_ANCHOR_LEFT_STEMS = ()
# VALUES CHANGE HERE (bezels whose picture is drawn this much past the glass's cut-out on each side, as shares of the cut-out's width (left, right) and height (top, bottom); the bezel's own frame is drawn over the picture, so the extra hides under it and only closes the thin black gap where the whole-pixel cut-out falls short of the real hole. Measured on bezel 3 in the 1280 x 720 window on 2026-11-07: the static started flush at the left and stopped about 3 pixels short at the right)
TV_BORDER_PICTURE_BLEED_FRAC = {
    "bezel2": (0.0019, 0.0, 0.0050, 0.0),
}
# VALUES CHANGE HERE (bezels whose volume bar sits this many finished screen pixels to the left (negative) or right (positive) of the middle of the picture)
BEZEL_VOLUME_BAR_SHIFT_PX = {
    "bezel2": -2,
}

# VALUES CHANGE HERE (reception line noise band: pixel block size, 2 is as fine as the Static Noise snow and 3 is the coarse look of V349; share of blocks drawn; share drawn bright; alpha range of bright and of dark blocks)
RECEPTION_NOISE_BLOCK_PX = 2
RECEPTION_NOISE_VISIBLE_SHARE = 0.55
RECEPTION_NOISE_BRIGHT_SHARE = 0.30
RECEPTION_NOISE_BRIGHT_ALPHA = (180, 255)
RECEPTION_NOISE_DARK_ALPHA = (110, 210)
# VALUES CHANGE HERE (reception lines: how often the noise inside a rolling line changes, in ms; smaller is faster, 33 is 30 changes a second like the Static Noise snow)
RECEPTION_NOISE_REFRESH_MS = 33

# VALUES CHANGE HERE (reception lines: height of a big, a medium and a small rolling line as a share of the screen height, and the roll speed in pixels per millisecond)
RECEPTION_LINE_BIG_FRAC_RANGE = (0.06, 0.10)
RECEPTION_LINE_MEDIUM_FRAC_RANGE = (0.03, 0.055)
RECEPTION_LINE_SMALL_FRAC_RANGE = (0.012, 0.03)
RECEPTION_LINE_SPEED_PX_MS = 0.85

# VALUES CHANGE HERE (reception lines: how likely a batch holds 1, 2 or 3 lines (relative weights), the chance a batch has one big line, the chance each other line is medium rather than small)
RECEPTION_LINE_COUNT_WEIGHTS = (35, 40, 25)
RECEPTION_LINE_BIG_CHANCE = 0.35
RECEPTION_LINE_MEDIUM_CHANCE = 0.40

# VALUES CHANGE HERE (reception lines: the empty space between two lines of one batch, as a share of the screen height, is picked at random inside this range; two gaps of one batch differ by at least the second number so the spacing is never even)
RECEPTION_LINE_GAP_FRAC_RANGE = (0.12, 0.45)
RECEPTION_LINE_GAP_MIN_DIFF_FRAC = 0.06


# VALUES CHANGE HERE (file explorer: milliseconds a folder walk may go without reaching a new folder or file before it is given up as a drive that stopped answering)
FILE_EXPLORER_EXPAND_TIMEOUT_MS = 6000

# VALUES CHANGE HERE (playback seek: milliseconds between retries while a seek is checked to have landed)
SEEK_RETRY_INTERVAL_MS = 1500

# VALUES CHANGE HERE (guide preload: seconds to wait for the window size before the preload worker gives up for that pass)
GUIDE_PRELOAD_WINDOW_SIZE_WAIT_SECONDS = 30.0

# VALUES CHANGE HERE (caption pre-cache: seconds between the cheap checks of the caption worker)
CAPTION_PRECACHE_BETWEEN_CHEAP_CHECKS_SECONDS = 0.3

# VALUES CHANGE HERE (scheduler repeat guard: seconds after a show ends in which the same show may not start again in the next slot, and seconds the just-ended record is kept)
SCHEDULER_REPEAT_GUARD_SECONDS = 60
SCHEDULER_REPEAT_GUARD_WINDOW_SECONDS = 900
# VALUES CHANGE HERE (owner log 2026-11-24: when the item that just ended is the last of its cycle, the scheduler answers as of the next cycle's start plus this many seconds, so the next cycle is built and its first item opens from its start)
SCHEDULER_CYCLE_END_STEP_SECONDS = 0.05

# VALUES CHANGE HERE (block rotation caches: most blocks kept in the scheduler's rotation cache and in the saved rotation record)
BLOCK_ROTATION_CACHE_MAX_BLOCKS = 12


# ============================================================================
# SECTION: Media script values (read by media.py)
# ============================================================================

# VALUES CHANGE HERE (media.py, path checks: how often the path-exists cache is swept and its most entries; how long a not-found, found and unknown answer is kept in milliseconds; how long one exists check may take)
PATH_EXISTS_CACHE_SWEEP_INTERVAL_MS = 60000
PATH_EXISTS_CACHE_MAX_ENTRIES = 20000
PATH_NOT_FOUND_TTL_MS = 5000
PATH_FOUND_TTL_MS = 30000
PATH_UNKNOWN_TTL_MS = 1500
# VALUES CHANGE HERE (each channel ready ahead, owner 2026-11-02 N1: the screen thread uses a path status it holds for up to this long while its re-check runs on the channel-ready thread; path classes kept; track builds kept)
PATH_STALE_KEEP_MS = 600000
GUESS_CLASS_MEMO_MAX = 60000
TRACK_BUILD_MEMO_MAX = 400
# VALUES CHANGE HERE (media.py, show grouping: most files whose show, season and episode read from the path are kept, so a lineup rebuild does not read every file name again)
SHOW_NAME_MEMO_MAX = 60000
# VALUES CHANGE HERE (channel-ready thread: seconds between passes, pause between channels, re-checks and first checks per pass, seconds between its log lines)
CHANNEL_READY_INTERVAL_SECONDS = 2.0
CHANNEL_READY_CHANNEL_PAUSE_SECONDS = 0.05
WARM_REST_MAX_WAIT_SECONDS = 30.0
SWEEP_SLOW_STAT_SECONDS = 2.0
WARM_READ_HANG_EXTRA_SECONDS = 3.0
CHANNEL_READY_REST_CHANNELS = 2
CHANNEL_READY_REFRESH_BATCH = 400
CHANNEL_READY_WARM_BATCH = 400
CHANNEL_READY_LOG_SECONDS = 60.0
# VALUES CHANGE HERE (seconds between [MUSIC SCAN] lines)
MUSIC_SCAN_LOG_SECONDS = 60.0
PATH_EXISTS_PROBE_TIMEOUT_MS = 2500
# VALUES CHANGE HERE (media.py path checks, owner 2026-11-18: a folder is listed once instead of checking its files one by one when at least PATH_CHECK_LIST_MIN_PATHS of its files are due, counting a held file of that folder as due once PATH_CHECK_SIBLING_DUE_FRACTION of its time has passed)
PATH_CHECK_LIST_MIN_PATHS = 2
PATH_CHECK_SIBLING_DUE_FRACTION = 0.5
# VALUES CHANGE HERE (media.py, the screen thread's first look at a path it holds no status for: milliseconds it waits for the drive's answer, milliseconds a drive that did not answer in time is skipped by the screen thread's first looks)
SCREEN_THREAD_FIRST_LOOK_MS = 150
SCREEN_THREAD_SLOW_DRIVE_HOLD_MS = 10000
# VALUES CHANGE HERE (retro_tv_emulator.py, the focus watchdog in windowed mode: seconds after the main loop starts during which the window takes focus back if another window has it)
WINDOWED_LAUNCH_FOCUS_SECONDS = 20.0
# VALUES CHANGE HERE (retro_tv_emulator.py, a picked server: seconds the screen stays black after the pick instead of showing Static while the server's copy loads)
SERVER_PICK_BLANK_SECONDS = 3.0

# VALUES CHANGE HERE (main script, a change of channel file: a server picked, Manage Server, a profile opened or left; the most seconds the screen stays black while the new channel's first picture has not come)
SERVER_PICK_BLANK_MAX_SECONDS = 10.0
# VALUES CHANGE HERE (retro_tv_emulator.py, a streamed server channel on screen: seconds between the [SYNC CHECK] log lines that let two PCs on one server be compared)
SERVER_SYNC_CHECK_SECONDS = 60.0

# VALUES CHANGE HERE (media.py, disk and scan slots: fast-disk reads at once, loudness scans at once, loudness sample windows read side by side, music loudness scans at once; seconds background work waits for the playing file's reads before going on)
FAST_DISK_IO_MAX_CONCURRENT = 3
LOUDNESS_PROBE_MAX_CONCURRENT = 2
LOUDNESS_PARALLEL_MAX_CONCURRENT = 8
MUSIC_LOUDNESS_PROBE_MAX_CONCURRENT = 1
LIVE_PLAYBACK_PRIORITY_MAX_WAIT_S = 2.5

# VALUES CHANGE HERE (media.py, drive health: how long one drive check may take, how often a drive is checked again, and how soon an unresponsive drive is checked again, in milliseconds)
DRIVE_CHECK_TIMEOUT_MS = 2500
DRIVE_RECHECK_INTERVAL_MS = 4000
DRIVE_UNRESPONSIVE_RECHECK_MS = 3000

# VALUES CHANGE HERE (media.py, drive read cost: reads kept per drive, the fixed start cost of one ffmpeg read in milliseconds; background loudness work backs off only when sustained ffmpeg read cost exceeds the milliseconds per second of audio, one slow read is not enough; the fewest reads and the oldest read in milliseconds that count)
DRIVE_LATENCY_SAMPLE_WINDOW = 6
DRIVE_LATENCY_FIXED_OVERHEAD_MS = 2000
DRIVE_LATENCY_DEGRADED_MS_PER_AUDIO_SEC = 150.0
DRIVE_LATENCY_MIN_SAMPLES = 3
DRIVE_LATENCY_SAMPLE_MAX_AGE_MS = 120_000

# VALUES CHANGE HERE (media.py, file and disc checks: how often a file is test-read again, how long the test read may take in milliseconds and how many bytes it reads; how often disc information is read again in milliseconds)
FILE_PROBE_RECHECK_MS = 5000
FILE_PROBE_TIMEOUT_MS = 3000
FILE_PROBE_READ_BYTES = 65536
DISC_INFO_RECHECK_MS = 4000
# VALUES CHANGE HERE (media.py, owner 2026-12-11 "i would pop in a dvd and it would show up as a drive letter in the dvd channel 03 video picker": ms a disc drive's read may run before the drive counts as having a disc going in (an empty drive answers at once) and is listed by its letter while Windows reads the disc; the most entries looked through on a data disc for a video or music file)
DISC_READING_SHOW_MS = 400
DISC_LOOK_MAX_ENTRIES = 2000

# VALUES CHANGE HERE (media.py, scheduling: seconds from which a file counts as a movie; the movie-heavy ratio and movies per block; recent picks held back from random play; block lengths in seconds by block name (the six-hour blocks are added from their hours); the default commercial interrupt floor in minutes)
MOVIE_LENGTH_THRESHOLD_SECONDS = 4800
# VALUES CHANGE HERE (media.py is_movie_track, owner 2026-12-03: a file in a folder whose name has one of these words, lower case, is a movie whatever its length, so "Pokemon Movies" and "Family Movies" air one film at a time at random, not as a series)
MOVIE_FOLDER_WORDS = ("movie", "movies")
# VALUES CHANGE HERE (media.py, owner 2026-12-03: a name such as S04M02 is season 4's second movie; it is kept as season 4 with this number added to its movie number, so it sorts after the season's episodes and never shares a number with one; must stay above any real episode number)
SEASON_MOVIE_NUMBER_BASE = 1000
MOVIE_HEAVY_RATIO = 2
MOVIES_PER_BLOCK = 2
RANDOM_REPEAT_HOLD_BACK = 10
# VALUES CHANGE HERE (media.repeat_hold_back, owner 2026-12-26: "keep track of the last 10% of shows played in series set to play randomly instead of in order and for movie bundles and song bundles so they dont play the last thing they played first or toward the first shows/songs/movies on the new line up"): a new round of a random series, a movie round or a song round (never a series set to play in order or a Marathon channel, which play in order) keeps the last this percent of the round before (at least one, never all of it) out of its first NEW_ROUND_HELD_START_PERCENT and spreads them at random through the other 90%; RANDOM_REPEAT_HOLD_BACK above is left for commercials.
RANDOM_REPEAT_HOLD_BACK_PERCENT = 10
# VALUES CHANGE HERE (media.py _draw_from_shuffle_bag, owner 2026-12-15: when a round of movies or of a random show's episodes has all played and a new round is shuffled, the last RANDOM_REPEAT_HOLD_BACK that played (as many as the list allows, never all of it) are shuffled in no nearer the front than this percent of the new round, at least one spot; the rest of the round fills the front; mirrored in media.py)
NEW_ROUND_HELD_START_PERCENT = 10
# VALUES CHANGE HERE (schedule_planner.visualizer_lineup, owner 2026-12-16: a music channel's schedule is one round after another with no daily reshuffle; a PC that was off longer than this many days starts a new chain at today's midnight instead of walking every round it missed; mirrored in schedule_planner.py)
VISUALIZER_CHAIN_RESTART_DAYS = 30

# VALUES CHANGE HERE (media.py, NUMBER OF EPISODES: RANDOM, owner 2026-11-25: "make sure random for how many episodes in a row does not do more the 3 episodes in a row"; the most episodes of one series in a row, a pair of short episodes counting as 2, and across the end of one round and the start of the next)
RANDOM_MAX_EPISODES_IN_A_ROW = 3

# VALUES CHANGE HERE (media.py, show shares, owner 2026-12-01: a show's share of its channel is its episode count to this power over every show's (0 = equal turns, 1 = by episode count); a show with at least the first number of episodes airs 2 in a row per turn, with at least the second 3)
SHOW_SHARE_POWER = 0.7
SHOW_RUN_TWO_FROM = 25
SHOW_RUN_THREE_FROM = 100
BLOCK_LENGTH_SECONDS = {"Marathon": 86400, "Full Day": 86400, "Morning": 8 * 3600, "Evening": 8 * 3600, "Night": 8 * 3600}
COMMERCIAL_INTERRUPT_FLOOR_DEFAULT_MINUTES = 15

# VALUES CHANGE HERE (media.py, commercial breaks in a block's timeline: the shortest break in seconds; owner 2026-12-12: "the commercial has minimum and max rules for how long they play for combined" (the longest are max_interrupt_break_seconds, 360, inside a show and max_end_break_seconds, 600, at its end, in build_block_timeline))
BREAK_MIN_SECONDS = 120

# VALUES CHANGE HERE (media.py, shorts: longest show in seconds that counts as a short, and fewest seconds of commercials on each side of a lone short placed inside an end-of-show break)
SHORT_SHOW_MAX_SECONDS = 300
SHORT_IN_BREAK_MIN_SIDE_SECONDS = 60

# VALUES CHANGE HERE (media.py, intro clips: a video under this many seconds whose name says intro, opening or theme is never scheduled)
INTRO_CLIP_MAX_SECONDS = 120

# VALUES CHANGE HERE (media.py, file facts: the highest bit rate in Mbps a believable length may give; seconds a bezel style folder listing is reused; seconds and most entries a shared header read is kept; the selection border width in pixels)
DURATION_SANITY_MAX_PLAUSIBLE_MBPS = 60
BEZEL_STYLE_DISCOVERY_TTL_SEC = 2.0
HEADER_PROBE_SHARE_SECONDS = 120.0
HEADER_PROBE_SHARE_MAX_ENTRIES = 64
# WARNING: owner 2026-11-23: the highlight was hard to see; it is drawn thicker.
SELECTION_BORDER_WIDTH = 5

# VALUES CHANGE HERE (media.py, generated captions, speech finding and cues: beam size, speech-finder settings, threshold and shortest speech in ms; join gap and longest clip in seconds; live audio filter; longest cue in seconds and characters, gap that breaks a cue, shortest time a cue shows, hold after the last word)
ASR_BEAM_SIZE = 5
ASR_VAD_PARAMETERS = {"min_silence_duration_ms": 500}
ASR_VAD_THRESHOLD = 0.35
ASR_VAD_MIN_SPEECH_MS = 150
ASR_MERGE_GAP_SEC = 1.5
# VALUES CHANGE HERE (media.py, generated captions, owner 2026-12-22 caption tests on Aladdin S01E01 scored against large-v3: base.en 75.3% of words right as each pause-to-pause stretch is read alone, 78.5% at the same speed reading whole windows with the lines said before them; small.en 80.9% to 85.4%, and faster: which modes read the speech in whole windows (every stretch from the first speech to the last, joined across pauses, up to the most seconds below, Whisper's own 30 s window) instead of one stretch at a time; how many characters of the lines last said are handed with each read, after the names (0: none))
CAPTION_WHOLE_WINDOWS = {"lite": True, "standard": True, "performance": True, "max": True}
CAPTION_WHOLE_WINDOW_MAX_SEC = 30.0
CAPTION_WHOLE_WINDOW_PAD_SEC = 0.3
CAPTION_CONTEXT_CHARS = 200
# VALUES CHANGE HERE (Captions Quality Max, owner 2026-12-22 tests on Aladdin S01E01 0-11 min against the owner's own subtitles: small.en with every fix 76.9% of the words right; large-v3-turbo read the old way 78.2%, with whole windows and 200 characters of the lines before 81.9% (without the lines before: the same words right but 107 made-up words instead of 89), with 400 characters 82.2%; the short-line drop and the word re-timing changed nothing for turbo; how many characters of the lines last said each caption quality hands its reads, where it is not CAPTION_CONTEXT_CHARS)
CAPTION_CONTEXT_CHARS_BY_QUALITY = {"max": 400}
# VALUES CHANGE HERE (media.py, generated captions, owner 2026-12-22 ("stuff showing up at wrong time"): a word the model stretched over at least this many seconds where the speech finder heard little speech (under this share of the word) is a word timed into music or quiet before it was said ("There they are!" shown 6.6 s early in Aladdin S01E01); it is moved to end where it ended and last this long, and the words before it in its line move with it)
ASR_SMEAR_WORD_SEC = 1.5
ASR_SMEAR_SPEECH_SHARE = 0.5
ASR_SMEAR_WORD_KEEP_SEC = 0.6
ASR_LIVE_AUDIO_FILTER = "highpass=f=80,lowpass=f=7500,dynaudnorm=f=250:g=31:p=0.9:m=8"
ASR_MAX_CLIP_SEC = 25.0
# VALUES CHANGE HERE (media.py, the sound the caption model hears, owner 2026-11-25 "too many wrong captions and inaudible for stuff thats pretty clear": a 5.1 or 7.1 file gives only its centre channel, where films and TV keep the dialogue, instead of every channel mixed together; every read keeps only the voice band (this filter, also for the scans); the speech finder's threshold is 0.5, its usual value, so music and noise are not taken for speech; owner 2026-12-04 ("way to much (inaudible) for stuff i can hear clearly that is whispered, said quieter"): the threshold is now 0.35 so quiet and whispered lines are heard, the scans even out the loudness like live captions (dynaudnorm in ASR_VOICE_BAND_FILTER); a clip stays at most 25 s (ASR_MAX_CLIP_SEC): every clip costs the model a whole 30 s window, so shorter clips would add work the Lite PC cannot spare, and a clip the model stops early in is read on from its last word instead (ASR_CONTINUE_*))
ASR_CENTER_CHANNEL_FILTER = "pan=mono|c0=FC"
ASR_VOICE_BAND_FILTER = "highpass=f=80,lowpass=f=7500,dynaudnorm=f=250:g=31:p=0.9:m=8"
ASR_CUE_MAX_SEC = 6.0
ASR_CUE_MAX_CHARS = 84
ASR_CUE_GAP_BREAK_SEC = 0.8
CAPTION_CLOCK_INTERPOLATE_MAX_MS = 700
# VALUES CHANGE HERE (main script, caption layout: the caption block is laid out once at this screen height and every other height gets it scaled; the font's pixel size, the gap between the two rows and the space under the bottom row at that height)
CAPTION_REF_HEIGHT = 1080
CAPTION_REF_FONT_PX = 46
CAPTION_REF_LINE_GAP_PX = 4
CAPTION_REF_BOTTOM_MARGIN_PX = 24
# VALUES CHANGE HERE (main script, caption timing: how many milliseconds the captions trail VLC's clock; owner 2026-11-16: 0, a caption shows when the clock reaches the start time stamp of its cue; the config key caption_clock_lag_ms can still set a delay on one PC)
CAPTION_CLOCK_LAG_MS = 0
# VALUES CHANGE HERE (main script, caption display: the fewest milliseconds a caption stays up once it shows, used only when nothing else needs its row; the mark put before the text on each row when two captions share the screen (a dash); cues whose words are this share the same or more are one sentence heard twice and are shown once)
CAPTION_MIN_SHOW_MS = 1330
CAPTION_ROW_MARK = "- "
# VALUES CHANGE HERE (main script, caption display, owner 2026-11-24 "flashing a second row of text to quick to read": a caption that would leave within this many milliseconds of a new one starting gives the new one the screen instead of sharing it for a moment)
CAPTION_SHARE_MIN_MS = 1330
# VALUES CHANGE HERE (main script, caption display, owner 2026-11-25 "second lines popping up and disappearing quickly making them seem buggy"; the broadcast rule is one caption block that replaces the one before: two captions share the screen as dashed rows only when the new one starts at least this many milliseconds before the old one's words end (two people talking at once); a caption that follows the one on screen while that one has been up less than CAPTION_MIN_SHOW_MS joins it as one block when both fit CAPTION_BLOCK_MAX_CHARS, otherwise it replaces it)
CAPTION_TALK_OVER_MS = 300
CAPTION_BLOCK_MAX_CHARS = 84
# VALUES CHANGE HERE (server clock: how many of a channel's next shows the server keeps in its clock and scans right after the show on air)
SERVER_CLOCK_NEXT_SHOWS = 2
# VALUES CHANGE HERE (server_clock.py and server_service.py, owner 2026-11-18, audit A8: seconds one reading of a slot's channel clocks is shared by the clocks sent to Users, the scan order and the scanner's show on air)
SERVER_CLOCK_KEEP_S = 5.0
# VALUES CHANGE HERE (server/server_boot_cache.py, on a User PC: the least seconds between two saves of one server's saved copy; a server sends its schedule and file facts many times while it scans)
SERVER_BOOT_CACHE_MIN_SECONDS_BETWEEN_SAVES = 20.0
# VALUES CHANGE HERE (main script, caption speaker marks: the mark put before a caption that starts after a gap with nothing said, and the fewest milliseconds between the end of one caption and the start of the next for that gap)
CAPTION_NEW_SPEAKER_MARK = ">> "
CAPTION_NEW_SPEAKER_GAP_MS = 1500
# VALUES CHANGE HERE (main script, caption log: a caption first drawn more than this many milliseconds after its start time stamp is written to the log as [CAPTION LATE])
CAPTION_LATE_LOG_MS = 400
# VALUES CHANGE HERE (main script, caption log: a caption source lookup (caption file, caption track, burned-in check) that takes more than this many milliseconds is written to the log as [CAPTION SOURCE SLOW] with each step's time)
CAPTION_SOURCE_SLOW_LOG_MS = 1000
# VALUES CHANGE HERE (media.py, caption word times: how many live cues keep the time each of their words is said)
CUE_WORD_STARTS_MAX = 4000
CAPTION_SAME_SPEECH_FRAC = 0.6

# VALUES CHANGE HERE (media.py, generated captions, guards: hallucination guard (highest no-speech chance, lowest average log chance); prompt-echo guard (word chance, repeats); gap recovery (on or off, gap, padding, windows, join, window length, beam, most seconds, share of a chunk, lead kept, word chance, log chance, no-speech chance, words per second, overlap share); runaway character and word runs; repetition-loop guard (fewest characters, highest compression); owner 2026-12-04, send_logs29: the gap recovery dropped 319 real lines ("Good day!", "Fire!", "You too.") under its word confidence of 0.55, now 0.4, the main read's own line between sure and unsure)
ASR_NO_SPEECH_PROB_MAX = 0.75
ASR_AVG_LOGPROB_MIN = -1.5
ASR_ECHO_MAX_WORD_PROB = 0.5
ASR_ECHO_REPEAT_MIN = 3
ASR_ECHO_REPEAT_MAX_WORD_PROB = 0.75
# VALUES CHANGE HERE (media.py, generated captions: a short stock line Whisper invents over quiet or music, such as I love you, Thank you or Bye, is dropped when the model's word confidence is below this; clear spoken lines are above it; raise it to drop more, lower it to keep more)
ASR_SHORT_PHRASE_MAX_WORD_PROB = 0.8
# VALUES CHANGE HERE (media.py, generated captions, owner 2026-12-22 caption tests on Aladdin S01E01 (base.en against large-v3): a caption of at most this many words whose words average under this confidence is dropped; at 0.4 it dropped 13 of the 28 made-up short captions ("See you!", "team.", "Now here's...") and 2 of the 60 real ones; raise it to drop more)
ASR_SHORT_CUE_MAX_WORDS = 3
ASR_SHORT_CUE_MIN_WORD_PROB = 0.4
# VALUES CHANGE HERE (media.py, owner 2026-12-04 "start the improvements", from send_logs29: the model stopped early inside a clip 331 times (929 s of speech lost) and its repetition loops were thrown away: the temperatures a read tries in turn when its text repeats itself (gzip ratio over ASR_COMPRESSION_RATIO_MAX) or, for the scans, when its average log chance is under ASR_FALLBACK_LOGPROB (the standard Whisper retry; live captions retry on loops only); the least seconds of detected speech left in a clip after the last word read for the rest of the clip to be read on from there, and how many times one clip is read on; the seconds of sound on each side an unsure caption is read again with, and the share of the same words two reads must have to count as agreeing (then the words show, not [inaudible]))
ASR_TEMPERATURES = (0.0, 0.2, 0.4)
ASR_COMPRESSION_RATIO_MAX = 2.4
ASR_FALLBACK_LOGPROB = -1.0
ASR_CONTINUE_MIN_SPEECH_SEC = 1.0
ASR_CONTINUE_MAX_TIMES = 3
ASR_INAUDIBLE_CONTEXT_SEC = 1.0
ASR_AGREE_MIN_SHARE = 0.6
ASR_RECOVER_ENABLED = True
ASR_RECOVER_MIN_GAP_SEC = 0.9
ASR_RECOVER_PAD_SEC = 0.3
ASR_RECOVER_MAX_WINDOWS = 2
ASR_RECOVER_JOIN_SEC = 3.0
ASR_RECOVER_MAX_WINDOW_SEC = 14.0
ASR_RECOVER_BEAM = 3
ASR_RECOVER_MAX_SEC = 6.0
ASR_RECOVER_MAX_FRAC_OF_CHUNK = 0.5
ASR_RECOVER_KEEP_LEAD_SEC = 8.0
ASR_RECOVER_MIN_WORD_PROB = 0.4
ASR_RECOVER_MIN_AVG_LOGPROB = -0.95
ASR_RECOVER_MAX_NO_SPEECH = 0.5
ASR_RECOVER_MAX_WORDS_PER_SEC = 5.0
ASR_RECOVER_MAX_OVERLAP_FRAC = 0.3
ASR_RUNAWAY_CHAR_RUN = 12
ASR_RUNAWAY_WORD_RUN = 6
ASR_LOOP_MIN_CHARS = 24
ASR_LOOP_COMPRESSION_MAX = 2.4

# VALUES CHANGE HERE (media.py, generated captions, music, names and chunks: music marking (shortest music, bridge, piece length, quietest level in dB, peak persistence, envelope steadiness, share replaced, word chance); name hint (word chance, fewest cues, shortest name, most names learned, likeness); chunk-boundary carry-over (share covered, nearness); first chunk, chunk and overlap in seconds; shortest tail; duplicate text likeness, short text length and its overlap; accurate seek margin)
ASR_MUSIC_MIN_SEC = 2.0
ASR_MUSIC_BRIDGE_SEC = 1.0
ASR_MUSIC_PIECE_SEC = 6.0
ASR_MUSIC_MIN_RMS_DB = -38.0
ASR_MUSIC_PEAK_PERSIST_MIN = 0.60
ASR_MUSIC_ENVELOPE_CV_MAX = 0.35
ASR_MUSIC_REPLACE_FRAC = 0.7
ASR_MUSIC_REPLACE_MAX_WORD_PROB = 0.5
ASR_NAME_MIN_WORD_PROB = 0.85
ASR_NAME_MIN_CUES = 2
ASR_NAME_MIN_LEN = 3
ASR_NAME_MAX_LEARNED = 6
ASR_NAME_SIMILAR_MIN = 0.75
ASR_CARRY_COVER_FRAC = 0.4
ASR_CARRY_NEAR_SEC = 1.5
# VALUES CHANGE HERE (media.py, caption diagnostics: a stretch of detected speech at least this many seconds long that came back as fewer than this many words per second is logged as [ASR THIN] with its text, so missing words can be found in the logs)
ASR_THIN_MIN_SEC = 3.0
ASR_THIN_WORDS_PER_SEC = 0.8
# VALUES CHANGE HERE (media.py, generated captions, owner 2026-11-24 option A for "middle of a commercial with some noise and it just types fuck": a thin stretch (above) is read a second time, more strictly (the gap recovery's beam and confidence limits); owner 2026-11-29: the second read's confident words are used, and the stretch is left out only when it is sure of none; which modes do it (Lite cannot afford the second read) and whether the server's scan does it)
CAPTION_THIN_RECHECK = {"lite": False, "standard": True, "performance": True, "max": True}
CAPTION_SCAN_THIN_RECHECK = True
ASR_FIRST_CHUNK_SEC = 60.0
ASR_CHUNK_SEC = 300.0
ASR_CHUNK_OVERLAP_SEC = 8.0
ASR_MIN_TAIL_SEC = 15.0
# VALUES CHANGE HERE (media.py, caption windows, owner 2026-12-24 "it repeats part of the sentence"): a window whose end falls inside speech ends instead in the middle of the last pause between two lines at least ASR_WINDOW_CUT_MIN_GAP_SEC seconds long, so the next window starts in that pause and hears the speech whole; the window keeps at least ASR_WINDOW_CUT_MIN_SHARE of its length (with no such pause in its second half its end stays, and the line is cut at its first word said after it)
ASR_WINDOW_CUT_MIN_SHARE = 0.5
ASR_WINDOW_CUT_MIN_GAP_SEC = 0.3
ASR_DUP_TEXT_SIMILARITY_MIN = 0.6
ASR_SHORT_TEXT_CHARS = 6
ASR_SHORT_TEXT_OVERLAP_MIN = 0.85
ASR_ACCURATE_SEEK_MARGIN_SEC = 15.0

# VALUES CHANGE HERE (media.py, live captions: lead, ready deadline and chunk in seconds; startup overlap and first-chunk head start; next-file prefetch (fewest seconds of lead, chunk, longest wait, cap); big-chunk safety margin and default estimate; lead cap; jump-back detection (lead, pace poll, skip behind, resume ahead); cues kept (seconds of past, most cues); most failures in a row; live beam size and accurate seek margin; clock check (shortest step, tolerance))
LIVE_CAPTION_LEAD_SEC = 5.0
ASR_SYNC_EARLY_SEC = 0.25
ASR_SYNC_LATE_SEC = 1.0
LIVE_CAPTION_READY_DEADLINE_SEC = 10.0
LIVE_CAPTION_CHUNK_SEC = 30.0
LIVE_CAPTION_STARTUP_CHUNK_OVERLAP_SEC = 5.0
LIVE_CAPTION_FIRST_CHUNK_AHEAD_SEC = 5.0
LIVE_CAPTION_PREFETCH_MIN_LEAD_SEC = 15.0
LIVE_CAPTION_PREFETCH_CHUNK_SEC = 30.0
LIVE_CAPTION_PREFETCH_MAX_WAIT_SEC = 120.0
LIVE_CAPTION_PREFETCH_CAP_SEC = 120.0
LIVE_CAPTION_BIG_CHUNK_SAFETY_MARGIN_SEC = 3.0
LIVE_CAPTION_BIG_CHUNK_DEFAULT_ESTIMATE_SEC = 15.0
LIVE_CAPTION_MAX_LEAD_SEC = 150.0
LIVE_CAPTION_JUMP_BACK_LEAD_SEC = 240.0
LIVE_CAPTION_PACE_POLL_SEC = 1.0
LIVE_CAPTION_SKIP_BEHIND_SEC = 10.0
LIVE_CAPTION_KEEP_PAST_SEC = 20.0
LIVE_CAPTION_MAX_CUES = 500
# VALUES CHANGE HERE (media.py, live captions, owner 2026-11-15: the first chunks of every file, local or streamed, are short fast-beam chunks of the profile's first-chunk length (CAPTION_CADENCE), so captions are up quickly; this many chunks)
LIVE_CAPTION_FAST_START_CHUNKS = 3
# VALUES CHANGE HERE (media.py, CaptionFeed: how often (seconds) the feed looks at where the picture is against the saved captions and reads what was typed into the typing file since (owner 2026-11-27: the screen shows the live captions from that file); live captions start this many seconds before the saved captions end; the saved cues handed to the screen reach this many seconds ahead of the picture)
CAPTION_FEED_CHECK_SEC = 0.25
CAPTION_FEED_LIVE_BEFORE_END_SEC = 30.0
CAPTION_FEED_WINDOW_SEC = 120.0
# VALUES CHANGE HERE (media.py, the language model, owner 2026-11-24: "lite only gets small, standard gets help from tiny, and performance runs tiny straight up"; the model that says which language speech is in, how it helps in each mode ("off", "unsure" = only stretches the caption model is unsure of, "every" = every stretch of speech), its thread count, and how sure it must be to write the language's name or, less sure, [speaking foreign language]; the server's caption scan always checks every stretch)
CAPTION_LANGUAGE_MODEL = "tiny"
# VALUES CHANGE HERE (media.py, the model that writes the caption words in each Captions Quality (Max, owner 2026-12-22: large-v3-turbo, mobiuslabsgmbh's faster-whisper copy, 1.6 GB, downloaded by hand into the model folder), owner 2026-11-29: "change lite to base, standard to small, and performance to small with stricter read"; of the three models in the folder tiny is the smallest and least accurate, base.en the middle and small.en the largest and most accurate; tiny only says which language speech is in (CAPTION_LANGUAGE_MODEL); the model files must be in the program's model folder)
CAPTION_WORD_MODEL = {"lite": "base.en", "standard": "small.en", "performance": "small.en", "max": "large-v3-turbo"}
# VALUES CHANGE HERE (Advanced Settings, Captions Quality, owner 2026-12-22: "toggles between the options your computer is allowed to handle. greyed out if its only allowed to use the lite mode model. name them stuff like lite, standard, performance, max": the choices in button order with their words; each picks that row of the caption settings above (CAPTION_WORD_MODEL and the rest); a choice with no CAPTION_WORD_MODEL row (Max until its model is added) is never offered; with none picked the best choice this PC may use is used, never Max, and the performance mode no longer decides it ("performance mode does not change the captions choice anymore"))
CAPTION_QUALITY_NAMES = ("lite", "standard", "performance", "max")
CAPTION_QUALITY_LABELS = {"lite": "Lite", "standard": "Standard", "performance": "Performance", "max": "Max"}
CAPTION_QUALITY_CONFIG_KEY = "caption_quality"
# VALUES CHANGE HERE (media.py and server_captions.py, improving saved captions, owner 2026-11-25: seconds added on each side of an unsure caption ([inaudible], a sound, another language) when that stretch is read again)
CAPTION_UNSURE_PAD_SEC = 1.0
CAPTION_LANGUAGE_CHECK = {"lite": "off", "standard": "unsure", "performance": "every", "max": "every"}
CAPTION_LANGUAGE_MODEL_THREADS = 1
CAPTION_LANGUAGE_NAMED_MIN_PROB = 0.75
CAPTION_LANGUAGE_FOREIGN_MIN_PROB = 0.5
CAPTION_SCAN_LANGUAGE_CHECK = "every"
CAPTION_SCAN_LANGUAGE_WAIT_S = 120.0
# VALUES CHANGE HERE (media.py, sound tags, owner 2026-11-24: "is there a way to add on sound or something so it recongnizes more sounds like barking, meowing, whistling"; which modes tag sounds between the speech (the server's scan always does), how sure the sound model must be (0 to 1) for a moment, and how many of its moments in a row (each about half a second) make a tag)
CAPTION_SOUND_TAGS = {"lite": False, "standard": True, "performance": True, "max": True}
CAPTION_SCAN_SOUND_TAGS = True
CAPTION_SOUND_MIN_SCORE = 0.5
CAPTION_SOUND_MIN_FRAMES = 2
# VALUES CHANGE HERE (media.py, [inaudible], owner 2026-11-24: "i need a captions creator not a captions translator"; a word under this confidence is one the caption model is unsure of, and a caption where at least this share of the words are unsure shows as [inaudible] instead of guessed words; owner 2026-12-04 ("way to much (inaudible) for stuff i can hear clearly"): the model's word confidence runs low on quiet words it gets right, so a word counts as unsure under 0.3 and a caption is [inaudible] at three quarters, and where a second read runs (Standard, Performance, the server's scan) two reads that agree show their words (ASR_AGREE_MIN_SHARE))
CAPTION_UNSURE_WORD_PROB = 0.3
CAPTION_INAUDIBLE_SHARE = 0.75
LIVE_CAPTION_MAX_FAILURES = 3
# VALUES CHANGE HERE (live captions: after that many failed windows in a row the session waits this long and goes on from where the picture is, this many times, before it gives up)
LIVE_CAPTION_FAILURE_PAUSE_SECONDS = 60.0
LIVE_CAPTION_FAILURE_RETRIES = 3
# VALUES CHANGE HERE (media.py, live caption pace, owner 2026-11-12: below the minimum lead in seconds the scan runs flat out (fast beam, no gap recovery, nothing else ahead of it); from the ease lead to the high lead it eases from the ease-start speed down to the slow speed, as a multiple of the picture's own speed, by waiting after each chunk; past the high lead it holds the slow speed, so the lead shrinks slowly and the CPU cools, and below the ease lead it is not slowed at all)
LIVE_CAPTION_MIN_LEAD_SEC = 20.0
LIVE_CAPTION_EASE_LEAD_SEC = 60.0
LIVE_CAPTION_HIGH_LEAD_SEC = 120.0
LIVE_CAPTION_EASE_START_SPEED = 1.3
LIVE_CAPTION_SLOW_SPEED = 0.6
ASR_LIVE_BEAM_SIZE = 3
# VALUES CHANGE HERE (media.py, live captions, owner 2026-11-11: while the transcription is less than this many seconds ahead of the picture, a chunk is decoded with this smaller beam (1 is the fastest) so the captions catch up; with more lead the usual ASR_LIVE_BEAM_SIZE gives the better text)
ASR_LIVE_BEAM_SIZE_BEHIND = 1
LIVE_CAPTION_FAST_BEAM_BELOW_LEAD_SEC = 30.0
# VALUES CHANGE HERE (media.py, live captions, owner 2026-11-29: "performance to small with stricter read", picked: full beam always; the modes whose live captions read every chunk at the full beam ASR_BEAM_SIZE (5), never the usual ASR_LIVE_BEAM_SIZE nor the quick ASR_LIVE_BEAM_SIZE_BEHIND, even while behind or after a catch-up)
CAPTION_LIVE_FULL_BEAM = {"lite": False, "standard": False, "performance": True, "max": True}
ASR_LIVE_ACCURATE_SEEK_MARGIN_SEC = 4.0
LIVE_CAPTION_CLOCK_MIN_DT = 0.75
LIVE_CAPTION_CLOCK_TOLERANCE = 0.4

# VALUES CHANGE HERE (media.py, loudness limits: highest and lowest gain multiplier, lowest gain for the standard floor; true-peak ceiling in dBTP; a file scanned by sample windows gets one whole-file true-peak pass when its gained peak would land within the margin in dB of the ceiling (only while LOUDNESS_WHOLE_FILE_PEAK_CHECK is True), and that pass's time limit in seconds)
LOUDNESS_GAIN_CEILING = 10.0
LOUDNESS_GAIN_FLOOR = 0.1
LOUDNESS_GAIN_FLOOR_STANDARD = 0.5
TRUE_PEAK_CEILING_DBTP = -2.0
TRUE_PEAK_CONFIRM_MARGIN_DB = 3.0
TRUE_PEAK_CONFIRM_TIMEOUT_SECONDS = 600.0

# VALUES CHANGE HERE (media.py, loudness compressor and windows: compressor attack and release in ms, threshold in dB, ratio, knee and makeup in dB; sample windows that disagree by more than this many LU use the quieter reading; a window is logged when it took at least this many seconds, or when it belongs to the playing file's first scan; loudness range in LU that flags a wide file)
COMPRESSOR_ATTACK_MS = 25.0
COMPRESSOR_RELEASE_MS = 800.0
COMPRESSOR_THRESHOLD_DB = -18.0
COMPRESSOR_RATIO = 2.0
COMPRESSOR_KNEE_DB = 6.0
COMPRESSOR_MAKEUP_DB = 4.0
LOUDNESS_WINDOW_DISAGREE_LU = 3.0
LOUDNESS_WIDE_LRA_FLAG_LU = 15.0

# VALUES CHANGE HERE (media.py, dialogue loudness: a sample window needs at least this many seconds of subtitled speech, and a file at least this many such windows, before its loudness is measured on dialogue; subtitle lines closer together than the gap in seconds are joined; time limits for the header read and the subtitle extract in seconds; largest subtitle text read in bytes; seconds and most entries the dialogue choice is kept)
DIALOGUE_MIN_WINDOW_SECONDS = 8.0
DIALOGUE_MIN_WINDOWS = 2
DIALOGUE_MERGE_GAP_SECONDS = 0.5
DIALOGUE_HEADER_TIMEOUT_SECONDS = 30.0
DIALOGUE_EXTRACT_TIMEOUT_SECONDS = 180.0
DIALOGUE_SUBTITLE_MAX_BYTES = 8 * 1024 * 1024
DIALOGUE_CACHE_SECONDS = 600.0
DIALOGUE_CACHE_MAX_ENTRIES = 64

# VALUES CHANGE HERE (media.py, schedule: seconds within which the same catch-up walk asked again is answered from the last walk, the longest a file may be and still count as a commercial in seconds, and the most commercial breaks in one half hour)
CATCH_UP_REUSE_SECONDS = 2.0
COMMERCIAL_MAX_SECONDS = 5 * 60
BREAK_MAX_PER_HALF_HOUR = 2

# VALUES CHANGE HERE (media.py, settings save: a change to retro_config.json is written by the settings writer thread at most this many seconds after it was asked for, and every change asked for in that time goes into the same write (owner 2026-11-02: 2 seconds); one [SETTINGS SAVE] summary line is written at most once per report seconds)
SETTINGS_SAVE_DELAY_SECONDS = 2.0
# VALUES CHANGE HERE (how many dated copies of retro_config.json the app keeps in logs/config_backups, one made each time the app starts with a file that loaded)
CONFIG_BACKUPS_KEPT = 5
# VALUES CHANGE HERE (updater/auto_updater.py, the update folder logs/.retro_tv_updates: a leftover download folder younger than this many seconds is never removed because a download may still be running; a pending-install record older than this many seconds is a hand-off that failed and is removed; after the swap helper is started the app waits this many seconds and stays open with an error if the helper has already ended)
UPDATE_LEFTOVER_MIN_AGE_S = 1800.0
UPDATE_PENDING_MAX_AGE_S = 600.0
UPDATE_HELPER_ALIVE_CHECK_S = 3.0
# VALUES CHANGE HERE (updater/auto_updater.py, the download: the largest update package the app will download (4 GiB; the build is close to 1 GiB, so a 1 GiB ceiling would reject it as it grows), the seconds the download and an update check wait on the connection before giving up, and how many of the newest GitHub releases one check reads; there is no check on a timer, owner 2026-12-04: only at boot and from the update button)
UPDATE_MAX_DOWNLOAD_BYTES = 4294967296
UPDATE_DOWNLOAD_TIMEOUT_SECONDS = 60
UPDATE_CHECK_TIMEOUT_SECONDS = 15
UPDATE_GITHUB_RELEASES_PER_PAGE = 30
# VALUES CHANGE HERE (updater/update_helper.py, the update helper exe: it runs on its own and never loads this file, so it keeps the same numbers as its fallbacks and these are the record of them; seconds it waits for the app to close and for the new build to start, the install box's size, padding, theme brightness, refresh and bar stops, the server tray's Yes/No and OK boxes, the shortcut repair limit, the shell-mode restart hold and wait, and the server tray's update bar stops and timings)
UPDATE_HELPER_WAIT_FOR_PARENT_SECONDS = 120
UPDATE_HELPER_HEALTH_CHECK_SECONDS = 15
# VALUES CHANGE HERE (update helper, owner 2026-11-25: seconds the open program is given to close for an install started from the server tray before it is ended)
UPDATE_HELPER_PROGRAM_CLOSE_WAIT_SECONDS = 10
UPDATE_HELPER_TRAY_FOLLOW_MAX_SECONDS = 7200.0
UPDATE_HELPER_PROGRESS_WINDOW_MIN_WIDTH = 440
UPDATE_HELPER_PROGRESS_WINDOW_HEIGHT = 120
UPDATE_HELPER_PROGRESS_TITLE_PX = 22
UPDATE_HELPER_PROGRESS_BAR_HEIGHT = 20
UPDATE_HELPER_PROGRESS_SIDE_PAD = 20
UPDATE_HELPER_PROGRESS_LABEL_PAD = 60
UPDATE_HELPER_PROGRESS_THEME_BG_S = 0.6
UPDATE_HELPER_PROGRESS_THEME_PANEL_V = 0.18
UPDATE_HELPER_PROGRESS_THEME_TRACK_V = 0.12
UPDATE_HELPER_PROGRESS_REFRESH_MS = 50
UPDATE_HELPER_PROGRESS_WAIT_BAR = 0.05
UPDATE_HELPER_PROGRESS_DONE_HOLD_SECONDS = 0.7
UPDATE_HELPER_PROGRESS_STARTING_SECONDS = 2.0
UPDATE_HELPER_PROGRESS_ERROR_SHOW_SECONDS = 4.0
UPDATE_HELPER_ASK_BUTTON_WIDTH = 110
UPDATE_HELPER_ASK_BUTTON_HEIGHT = 36
UPDATE_HELPER_ASK_BUTTON_GAP = 30
UPDATE_HELPER_ASK_LINE_PX = 30
UPDATE_HELPER_ASK_PAD = 30
UPDATE_HELPER_INFORM_BUTTON_WIDTH = 110
# VALUES CHANGE HERE (update_helper.py, owner 2026-12-11: "it disappears so quick and doesnt real indicate it was clicked except disappearing. maybe disappear on the release of the click vs the click": the tray's Yes/No and OK boxes answer when the click (or Enter) is let go; while held the button is drawn pushed in by this many pixels, and it stays pushed in at least this many ms before the box closes)
UPDATE_HELPER_ASK_PRESSED_PX = 3
UPDATE_HELPER_ASK_PRESSED_MS = 150
UPDATE_HELPER_SHORTCUT_REPAIR_TIMEOUT_SECONDS = 60
UPDATE_HELPER_REBOOT_HOLD_SECONDS = 1.5
# VALUES CHANGE HERE (update_helper.py, owner 2026-12-14 send_logs33: seconds the update helper waits for the server service to close itself when asked, so it takes its tray icon off, before it ends it by force)
UPDATE_HELPER_SERVICE_CLOSE_WAIT_SECONDS = 15.0
# VALUES CHANGE HERE (owner 2026-11-27: an update needs this many bytes of free disk for every byte of its package (the package, its unpacked files and the copies of the old files), plus this margin; updater/auto_updater.py checks before the download, updater/update_helper.py before it stops anything)
UPDATE_SPACE_PER_PACKAGE_BYTE = 3.5
UPDATE_HELPER_SPACE_MARGIN_BYTES = 536870912
UPDATE_HELPER_REBOOT_WAIT_SECONDS = 45.0
UPDATE_HELPER_TRAY_DOWNLOAD_BAR = 0.45
UPDATE_HELPER_TRAY_UNPACK_BAR = 0.50
UPDATE_HELPER_TRAY_UNPACK_EASE_SECONDS = 10.0
UPDATE_HELPER_TRAY_FOLLOW_POLL_SECONDS = 0.2
# VALUES CHANGE HERE (the main script, owner 2026-12-04 "it needs to do that itself": the longest vlc-cache-gen.exe may take to write VLC's plugin cache again, in seconds, before it is stopped)
VLC_CACHE_GEN_TIMEOUT_SECONDS = 180.0
# VALUES CHANGE HERE (tests/log_manager.py, the logs folder: how many rotated app logs (app_log1.txt and so on) are kept, and the days after which a file in logs/temp is removed)
LOGS_ROTATED_APP_LOGS_KEPT = 2
# VALUES CHANGE HERE (owner 2026-12-24: "i want a logs folder that holds both the app logs and the server logs in their own folders, organized, and the send logs button sends the whole logs folder holding both the app and server logs"): the folder under logs/ for the program's own logs, the one for the server's, and in the app folder the one that holds the last boot's logs, with the starts of the log file names moved there on each start by hand.
LOGS_APP_FOLDER = "app"
LOGS_SERVER_FOLDER = "server"
LOGS_LAST_BOOT_FOLDER = "last_boot"
LOGS_LAST_BOOT_NAMES = ("app_log", "crash_log", "vlc-debug", "vlc-native-", "tester_report")
LOGS_TEMP_FILE_MAX_AGE_DAYS = 7
SETTINGS_SAVE_REPORT_SECONDS = 60.0
# VALUES CHANGE HERE (media.py, N13 owner 2026-11-03: the settings text is made in pieces of at most this many schedule entries, and the screen gets a turn between pieces, so a big library never holds the picture for the whole save)
SETTINGS_SAVE_PIECE_ENTRIES = 500

# ============================================================================
# SECTION: Menu and guide drawing values (read by ui.py)
# ============================================================================

# VALUES CHANGE HERE (ui.py, channel scan bar: height and moving head in pixels, halo mix)
CHANNEL_SCAN_BAR_HEIGHT_PX = 3
CHANNEL_SCAN_BAR_HEAD_PX = 6
CHANNEL_SCAN_BAR_HALO_MIX = 0.35
# VALUES CHANGE HERE (Channels-tab scan bar: narrowest the bar is drawn while its channel still has files to scan, in pixels; a music station lists hundreds of songs and few are scanned, so its true share is under one pixel (owner log 2026-11-06))
CHANNEL_SCAN_BAR_MIN_PX = 12

# VALUES CHANGE HERE (ui.py, menus: shrink of every menu while bezel style 1 or 2 is on; the menu canvas width and height in pixels)
MENU_FIT_SHRINK_FACTOR = 0.94
MENU_CANVAS_W = 1036
MENU_CANVAS_H = 680
# VALUES CHANGE HERE (owner 2026-12-14, ui.py menu_size_for_screen: "top and bottom gap are the same gap across all resolution sizes"; the share of the screen's height left free above and below the Main Menu on every screen (78 of 1080, the 1920x1080 menu's gap); a side gap smaller than it squeezes the menu side to side to match it. And how far a menu's shape may differ from MENU_CANVAS_W by MENU_CANVAS_H, as a share, and still count as unsqueezed)
MENU_GAP_OF_HEIGHT = 78.0 / 1080.0
MENU_SQUEEZE_TOLERANCE = 0.01

# VALUES CHANGE HERE (ui.py, TV guide: half hours the guide spans (336 = 7 days) and half hours before today's midnight it may scroll back; side padding of a channel name cell; seconds a drawn channel row stays valid and most rows kept)
# WARNING: owner 2026-11-23: "you only see today and 6 future days. the only past you see is the past of today, back to midnight"; the guide never scrolls before today's midnight.
GUIDE_TOTAL_HALF_HOURS = 336
GUIDE_PAST_HALF_HOURS = 0
# VALUES CHANGE HERE (main script, the guide's prepared table, owner 2026-11-23: seconds the table worker waits after the hub notes a change so a run of writes is taken in one build; hours back from now whose aired rows are read again when a show starts or ends (older history is kept as built); the longest it sleeps with no change noted, so midnight and a switch of setup are never missed by more)
GUIDE_TABLE_SETTLE_SECONDS = 1.0
GUIDE_TABLE_RECENT_HOURS = 6.0

# VALUES CHANGE HERE (guide table: seconds before its first spot that are read too, so a break the day begins in stays with the show it belongs to)
GUIDE_TABLE_LOOK_BACK_SECONDS = 3600.0

# VALUES CHANGE HERE (guide table: the longest a changed channel's guide row waits for channel changes and loads to be over, in seconds)
GUIDE_TABLE_YIELD_MAX_SECONDS = 5.0

# VALUES CHANGE HERE (media library: the longest a background job steps aside for a channel change that waits for the library, in seconds, and how often it looks again)
LIBRARY_PLAYER_FIRST_MAX_SECONDS = 0.5
WAIT_MEDIA_LIBRARY_PLAYER_FIRST_SLEEP = 0.01
# VALUES CHANGE HERE (owner 2026-11-27: "the guide needs to build that once for 8 days. leave day 8 not visible": days the guide's table keeps ready after the 7 it shows; at midnight the table moves on one day and only the new last day is read)
GUIDE_TABLE_HIDDEN_DAYS = 1
# VALUES CHANGE HERE (seconds between writes of the guide's saved table, assets/data/guide_table.json, while only shows start and end; a build, a start and a midnight write it at once)
GUIDE_TABLE_SAVE_EVERY_SECONDS = 300.0
GUIDE_TABLE_IDLE_WAKE_SECONDS = 60.0
NAME_CELL_SIDE_PAD = 10
GUIDE_ROW_CACHE_TTL_S = 20.0
GUIDE_ROW_CACHE_MAX = 24
# VALUES CHANGE HERE (retro_tv_emulator.py, owner 2026-12-25: seconds of an already-aired item the schedule still names past which the skip is logged as a warning (the server's rows repeat a show))
PLAY_AHEAD_WARN_S = 60.0
# VALUES CHANGE HERE (retro_tv_emulator.change_channel, owner 2026-12-31 send_logs124: seconds a server channel may be behind its schedule when a show ends before the next one opens where the clock is instead of from its own start)
LATE_JOIN_CLOCK_SECONDS = 300.0

# VALUES CHANGE HERE (ui.py, Server Mode toggle: False greys it out in Advanced Settings (the row can still be reached with the keys and controller but cannot be turned on or off); True lets it be switched again)
SERVER_TOGGLE_ENABLED = True
# VALUES CHANGE HERE (Server service: seconds the app waits after starting the detached server service before it may start another, so a failed liveness check can never start a copy every second)
SERVER_SERVICE_RELAUNCH_COOLDOWN_S = 15.0
# VALUES CHANGE HERE (owner 2026-11-27, Server Mode turned off in the program: seconds the server service is given to see it and close by itself, taking its tray icon with it, before it is ended by force)
SERVER_SERVICE_CLOSE_WAIT_S = 15.0
# VALUES CHANGE HERE (server/server_service.py): how often (seconds) the service's main loop looks at its slots and the tray, the most seconds the tray spends copying the logs before it zips what it has (the program's button uses the same 6 seconds), and the fewest seconds between two writes of the update progress file the helper's bar reads
SERVER_SERVICE_POLL_INTERVAL = 1.0
SEND_LOGS_TRAY_COPY_SECONDS = 6.0
TRAY_UPDATE_PROGRESS_WRITE_S = 0.25
# VALUES CHANGE HERE (owner 2026-11-26, the tray's file scan progress for the program's load bar: written at least this often (seconds))
SERVER_SCAN_STATE_WRITE_S = 10.0
# VALUES CHANGE HERE (retro_tv_emulator.py, a User streaming from a server: seconds the server's computer may keep announcing itself without the picked server before the User is put back on their own channel file with a red Disconnected From Server banner (the owner removed or reset it); a server that does not answer is waited for, owner 2026-12-29)
SERVER_SLOT_GONE_FALLBACK_S = 15.0
# VALUES CHANGE HERE (owner 2026-11-11: after a server is picked, on boot or from the menu, its channel file is empty until its first schedule arrives, a second or so; for this many seconds a channel with nothing scheduled shows a blank screen with no Static noise instead of snow; when the schedule has still not come after this long, Static shows as before; a channel with no media still shows Static as soon as the schedule has arrived)
SERVER_FIRST_SCHEDULE_WAIT_SECONDS = 10.0
# VALUES CHANGE HERE (retro_tv_emulator.py, owner 2026-11-20: VLC writes its own log file with no buffering, line by line, and VlcLogReader reads it on its own thread this often, in seconds, so each line's time is at most this late; the file is emptied once it passes this many bytes)
VLC_NATIVE_LOG_POLL_SECONDS = 0.01
VLC_NATIVE_LOG_MAX_BYTES = 8000000
# VALUES CHANGE HERE (retro_tv_emulator.py, owner 2026-11-11: every call into one VLC player is made one at a time, because the crash logs show several threads inside libvlc at once; a call that has to wait for another thread's call gives up waiting after these many seconds so the program can never hang on it: a read (get_time, get_state, ...) then returns the last answer it had, a call that changes something made on the main thread goes ahead after the main-thread wait, and the same call made on any other thread goes ahead after the other-thread wait, exactly as calls ran before this lock existed)
VLC_GETTER_WAIT_SECONDS = 0.25
VLC_MAIN_CALL_WAIT_SECONDS = 0.5
VLC_CALL_WAIT_SECONDS = 5.0
# VALUES CHANGE HERE (retro_tv_emulator.py, owner logs 2026-11-28 (send_logs85): the captions asked VLC for the playback time on every frame and the screen thread waited inside libvlc up to 1.4 s; a reader thread reads the TV player's file, time and play state this often, in seconds, and the captions use its copy)
VLC_CLOCK_SAMPLE_SEC = 0.05
# VALUES CHANGE HERE (retro_tv_emulator.py and server_service.py, the Send Logs button at the bottom left of Advanced Settings and the server tray's Send logs row: the address of the owner's Send Logs relay (a Cloudflare Worker named retro-tv-logs; its code is kept and edited only in Cloudflare, Edit code) the zipped logs are posted to, ending in /logs; empty shows Not Set Up)
# WARNING: owner 2026-11-27: the repo is public, so a Discord webhook written here was found by bots on every push and used to spam the logs channel; the webhook lives only in the relay as its DISCORD_WEBHOOK secret, and this address can post nothing but a Retro TV log zip. Nothing else can name another address (owner 2026-11-28).
SEND_LOGS_RELAY_URL = "https://retro-tv-logs.retrotvemulator.workers.dev/logs"
# VALUES CHANGE HERE (retro_tv_emulator.py and server_service.py, Send Logs and the tray's Send logs: the biggest zip in bytes that is posted, 9 MB because Discord refuses bigger files on a server with no boost; a log longer than the per-file number below keeps only its newest part, and when the zip is still too big the per-file number is halved and the zip is built again, down to the least number below)
SEND_LOGS_MAX_ZIP_BYTES = 9000000
SEND_LOGS_FILE_TAIL_BYTES = 3000000
SEND_LOGS_FILE_TAIL_BYTES_LEAST = 60000
# VALUES CHANGE HERE (retro_tv_emulator.py, Send Logs (the post time is also the tray's, server_service.py): the most letters of the tester note, seconds the post may take before it is called failed, seconds after a send before another is allowed, and seconds the button keeps showing Logs Sent or Send Failed before it says Send Logs again)
SEND_LOGS_NOTE_MAX_CHARS = 120
SEND_LOGS_TIMEOUT_SECONDS = 60.0
# VALUES CHANGE HERE (send_logs_finisher.py: hours after which a Send Logs job left by a closed app is thrown away instead of sent; bytes copied at a time and seconds rested between copies while the logs are copied; characters scrubbed at a time and seconds rested between pieces, so the picture never stutters)
SEND_LOGS_JOB_MAX_AGE_HOURS = 24.0
SEND_LOGS_COPY_CHUNK_BYTES = 262144
SEND_LOGS_COPY_PAUSE_SECONDS = 0.002
SEND_LOGS_SCRUB_PIECE_CHARS = 48000
SEND_LOGS_SCRUB_PAUSE_SECONDS = 0.003
SEND_LOGS_COOLDOWN_SECONDS = 20.0
SEND_LOGS_STATUS_SHOW_SECONDS = 6.0
# VALUES CHANGE HERE (server_sync.py, the link between a server and a User: seconds between the small keep-alive messages a server sends even when the schedule has not changed, and seconds a User waits for any message before treating the link as dropped; the wait must stay well above the keep-alive)
SERVER_KEEPALIVE_S = 5.0
CLIENT_READ_TIMEOUT_S = 15.0
# VALUES CHANGE HERE (server file facts: seconds between the server's looks at its media library for new facts to send, and how many files go in one message; mirrored in server/server_sync.py)
SERVER_FILES_REFRESH_S = 30.0
# VALUES CHANGE HERE (server_sync.py, owner 2026-11-14: a User tells the server which channel it is watching every WATCHING_REPORT_S seconds, and the server treats a report as current for WATCHING_FRESH_S seconds; the server scans a watched channel's files first)
WATCHING_REPORT_S = 5.0
# VALUES CHANGE HERE (retro_tv_emulator.py _write_program_scan_state and server_scanner.py read_program_scan_state, owner 2026-11-14: while the program shows regular mode it tells the tray every WATCHING_REPORT_S seconds whether its own quick scans (airing now, commercials, next shows) are done, re-checking that every PROGRAM_CAUGHT_UP_CHECK_S seconds; the tray scans a server profile at full pace once they are done, and holds back until then; a report older than PROGRAM_STATE_FRESH_S seconds counts as unknown, which holds the tray back)
PROGRAM_CAUGHT_UP_CHECK_S = 15.0
PROGRAM_STATE_FRESH_S = 45.0
WATCHING_FRESH_S = 30.0
# VALUES CHANGE HERE (server_sync.py, owner 2026-11-18: with each watching report a User names at most this many files of the channel it watches (the show on air, the next shows and the files its schedule waits to have measured), so the server scans them first while its own program is closed)
WATCHING_NEXT_FILES = 12
# VALUES CHANGE HERE (server/server_sync.py): a computer has this many seconds after the server's hello to say which profile it watches
SERVER_JOIN_ANSWER_S = 5.0
# VALUES CHANGE HERE: the server service (program closed) looks for unscanned scheduled files this often (seconds), waits this long between two files, and gives up on a file after this many failed reads (mirrored in server_scanner.py).
SERVER_SCAN_LOOK_S = 20.0
SERVER_SCAN_PAUSE_S = 0.5
SERVER_SCAN_OPEN_PAUSE_S = 1.0
SERVER_SCAN_REORDER_S = 60.0
# VALUES CHANGE HERE (server_scanner.py, owner 2026-11-14: the server service reads files one at a time and, so it never loads the PC while the program plays or Users stream, it waits while the whole PC is busy above SERVER_SCAN_BUSY_CPU_PERCENT (re-looking every SERVER_SCAN_BUSY_WAIT_S seconds, at most SERVER_SCAN_BUSY_MAX_WAIT_S seconds for one file; a file airing now never waits) and rests SERVER_SCAN_STREAMING_PAUSE_FACTOR times as long between two files that no User is watching while a User is watching)
SERVER_SCAN_BUSY_CPU_PERCENT = 70.0
SERVER_SCAN_BUSY_WAIT_S = 10.0
SERVER_SCAN_BUSY_MAX_WAIT_S = 120.0
SERVER_SCAN_STREAMING_PAUSE_FACTOR = 3.0
SERVER_SCAN_MAX_TRIES = 3
# VALUES CHANGE HERE (owner 2026-12-13: a commercial edited shorter kept its old length in the planner; when the scan reads a file's length again and it differs from the length held by this many seconds or more, the held length is dropped so the next plan uses the new one)
LENGTH_CHANGE_FORGET_SECONDS = 1.0
# VALUES CHANGE HERE (owner 2026-11-30: "lets try the on the fly remux"; "8 users watching a different avi file is fine. 8 users is plenty for a limit": how many different AVIs the server repackages and sends at once (more streams of the same AVI are always allowed), and the seconds it may take to find the key frame a stream starts on)
SERVER_LIVE_REMUX_MAX_FILES = 8
SERVER_LIVE_REMUX_PROBE_SECONDS = 5.0
# VALUES CHANGE HERE (owner 2026-11-30: "servers should avoid the first media on a channel being added to be an AVI file. if you can start a different series or movie do it": how many start numbers a server profile's new channel tries for one whose first show is not an AVI)
INTRO_SEED_AVI_TRIES = 24
# VALUES CHANGE HERE (found_media.py, owner 2026-12-14 "the organizer is part of the app now. it should pipeline that stuff in. share a list": the server service looks for the videos and CDs on the drives again every FOUND_MEDIA_LOOK_EVERY_SECONDS, and at once when the DVD or CD FOLDER changes, which it checks every FOUND_MEDIA_KEEPER_CHECK_SECONDS; a list older than FOUND_MEDIA_STALE_SECONDS is looked for again by the Organizer when it opens the part (the service was not running); while someone watches a channel the look waits FOUND_MEDIA_WATCHED_PAUSE_SECONDS between folders)
FOUND_MEDIA_LOOK_EVERY_SECONDS = 3600.0
FOUND_MEDIA_KEEPER_CHECK_SECONDS = 60.0
FOUND_MEDIA_STALE_SECONDS = 7200.0
FOUND_MEDIA_WATCHED_PAUSE_SECONDS = 0.05
# VALUES CHANGE HERE (owner 2026-11-30, the on the fly remux: seconds a User waits for the server to say which key frame an AVI's stream starts on before the tune fails)
SHARE_RELAY_LIVE_PROBE_SECONDS = 6.0
# VALUES CHANGE HERE (owner 2026-11-30: "1 sec of buffer is obviously not enough": a server's repackaged AVI is read into the relay's memory like any other stream, up to STREAM_BUFFER_CEILING_SECONDS ahead; bytes per read of it, and bytes kept behind what the player has taken)
SHARE_RELAY_LIVE_READ_BYTES = 262144
SHARE_RELAY_LIVE_KEEP_BEHIND_BYTES = 4194304
# VALUES CHANGE HERE (owner 2026-12-30, send_logs121: one 10 s silence from the server ended an AVI's stream for good and the show fell to Static 7 minutes later, when what was held had played: seconds between two asks for the stream again; bytes compared where the new stream meets what is held; bytes of a stream's start that differ from ask to ask (its header's own number), never compared; and the part of the expected size under which a stream that ended is asked for once more)
SHARE_RELAY_LIVE_RESUME_GAP_SECONDS = 2.0
SHARE_RELAY_LIVE_RESUME_MATCH_BYTES = 65536
SHARE_RELAY_LIVE_RESUME_HEADER_BYTES = 65536
SHARE_RELAY_LIVE_SHORT_END_PART = 0.8
# VALUES CHANGE HERE (owner 2026-11-30: "if you cant seek how are you finding the spot in the video to keep on schedule": a seek this many seconds or more away from where a repackaged AVI plays asks the server for a new stream from the clock (no more than once per LIVE_REMUX_REOPEN_GAP_SECONDS on a channel); a smaller gap, at most one key frame gap, is taken up by the 2% catch-up)
LIVE_REMUX_REOPEN_MIN_SECONDS = 15.0
LIVE_REMUX_REOPEN_GAP_SECONDS = 30.0
# VALUES CHANGE HERE (owner 2026-11-30: "i should just be able to let go of enter and keep holding down volume button and it scroll": a volume key the keyboard hook catches (media Volume keys, a remote bound to Volume) is repeated by the program when Windows stops repeating it: ms with no key-down from Windows before the program takes over (longer than Windows' first repeat wait, so a normal hold is Windows' own), ms between the program's repeats (the volume hold's repeat), and seconds of repeats before a hold whose key-up never came is taken as let go)
HOOK_KEY_REPEAT_TAKEOVER_MS = 600
HOOK_KEY_REPEAT_MS = 160
HOOK_KEY_REPEAT_MAX_SECONDS = 20.0
# VALUES CHANGE HERE (server service, program closed, owner 2026-11-11: seconds between the service's reads of a small piece of one scheduled file on every drive that holds shared media, so a hard drive never spins down between two streams; the read gives up after the second number of seconds; mirrored in server_scanner.py)
SERVER_KEEP_AWAKE_INTERVAL_SECONDS = 120.0
SERVER_KEEP_AWAKE_READ_TIMEOUT_SECONDS = 10.0
SERVER_FILES_BATCH = 300
# VALUES CHANGE HERE (server_sync.py: how often the server sends every User the channel clocks, and how many times a minute a User may ask for its whole file list again before it reads the missing files itself)
SERVER_CLOCKS_REFRESH_S = 5.0
CLIENT_RESYNC_MAX_PER_MIN = 3
# VALUES CHANGE HERE (server_sync.py, owner 2026-12-27 "Combine the HUB transfers from the server into one pipelined transfer ... one transfer ever so often": seconds between the server's HUB update beats; at each beat every profile's file list, clocks, rows and schedule go out in turn, then the saved captions and the index copy; a User that just linked does not wait for the beat. Keep it at or under SERVER_CLOCKS_REFRESH_S so the clocks never go stale)
SERVER_HUB_UPDATE_EVERY_S = 5.0
# VALUES CHANGE HERE (owner logs 2026-11-27 send_logs80/81: the most seconds the server lets pass without sending the channel clocks, unchanged or not; it must stay under SERVER_CLOCKS_STALE_S, after which a User stops checking its hub against them)
SERVER_CLOCKS_RESEND_S = 10.0
# VALUES CHANGE HERE (server_service.py: how often the server service writes its heartbeat, and how old a heartbeat may be before the program ends that service and starts it again; main script: how many seconds a User's own hub and the server's clocks may differ (the User checks each time the clocks arrive, owner 2026-12-27), and how long the clocks may be missing before they are called stale; a difference is only written to the log, the User keeps playing and catches up at a channel change or in a commercial break)
SERVER_HEARTBEAT_EVERY_S = 5.0
SERVER_HEARTBEAT_STALE_S = 90.0
SERVER_CHECKIN_START_TOLERANCE_S = 8.0
SERVER_CLOCKS_STALE_S = 20.0
SERVER_PREPARING_NOTICE_EVERY_S = 60.0
# VALUES CHANGE HERE (server sharing: seconds between the server's checks for scheduled files that sit outside every shared folder; mirrored in retro_tv_emulator.py)
SERVER_SHARE_WATCH_S = 60.0
# VALUES CHANGE HERE (server tray Stop: two readings of the computer's start time this many seconds apart count as the same boot; mirrored in server/server_service.py)
SAME_BOOT_TOLERANCE_S = 120
# VALUES CHANGE HERE (server tray icon's right-click menu, mirrored in server/server_tray.py: text size in pixels, and the space in pixels left and right of the text and above and below it)
TRAY_MENU_FONT_PX = 16
TRAY_MENU_PAD_X_PX = 10
TRAY_MENU_PAD_Y_PX = 5
# VALUES CHANGE HERE (server tray icon's menu, mirrored in server/server_tray.py: pixels of clear space between the menu's bottom edge and the top of the icon, and how far above the pointer the menu sits when Windows will not say where the icon is)
TRAY_MENU_GAP_PX = 6
TRAY_MENU_FALLBACK_LIFT_PX = 28
# VALUES CHANGE HERE (server tray icon's menu, mirrored in server/server_tray.py: the side in pixels of the Launch on boot checkbox drawn at the right of its row; its unticked centre is COLOR_MENU_BUTTON_GREYED and a tick fills it with the theme's border colour)
TRAY_MENU_CHECKBOX_PX = 12
# VALUES CHANGE HERE (owner 2026-11-30: "i asked for the border line to be a load bar on top of it and disappear when done", and 2026-12-14: "the tray load bar should be the same color as other load bars which are green, with the line in the center of the load bar, load bar being bigger on the top and bottom to be noticeable": pixels high of the load bar drawn across the line under the tray menu's title while a server scan runs, the line in its middle; its colour is COLOR_LOADING_GREEN, the program's own load bar)
TRAY_MENU_LOAD_BAR_PX = 7
# VALUES CHANGE HERE (owner 2026-12-18 "in the tray, i wanna box in the letter at top right saying what the load bar is loading": pixels between the letter and its box's frame, left and right, and above and below)
TRAY_MENU_LETTER_BOX_PAD_X_PX = 3
TRAY_MENU_LETTER_BOX_PAD_Y_PX = 1
# VALUES CHANGE HERE (owner 2026-11-18, a User keeping time with its server; mirrored in retro_tv_emulator.py: seconds the two clocks may differ before a break or a channel change corrects them by a jump; and, owner 2026-12-13 ("an accurate read of the clock"; "do the check every 2 mins"), how many times the User asks the server for its time at each 2-minute check, the answer with the shortest round trip, the most accurate, being the one used)
SERVER_CLOCK_DRIFT_TOLERANCE_S = 2.0
SERVER_CLOCK_SAMPLES = 5
# VALUES CHANGE HERE (owner 2026-12-31, send_logs122: a check whose five answers were all 2 to 4 s on the way read the server's clock 1 to 2 s wrong, and the show sped up, then slowed down again at the next check; seconds of round trip up to which an answer is exact enough to be used as it is, and seconds added to half a slower answer's round trip, inside which it cannot tell the clock moved)
SERVER_CLOCK_EXACT_TRIP_S = 0.3
SERVER_CLOCK_SLOW_SLACK_S = 0.1
# VALUES CHANGE HERE (owner 2026-12-13; server_sync.py: seconds between the questions of one 2-minute check; each is timed at both ends, so the time it took on the way cancels out)
SERVER_TIME_ASK_GAP_SECONDS = 0.2
# VALUES CHANGE HERE (server_sync.py: seconds the thread that reads what the Users send waits before it looks who is connected again; a message is read the moment it comes)
SERVER_LISTEN_WAIT_SECONDS = 0.25
# VALUES CHANGE HERE (owner 2026-12-13: seconds past the 2 minutes the answers of a check may come late before the check says no time came from the server)
SERVER_CLOCK_ANSWER_LATE_SECONDS = 30.0
# VALUES CHANGE HERE (media_library.py, owner 2026-12-13 "make sure it has the right length measured": seconds before the header's end where the read of a file's real end starts, the least a header may overstate the length before the real end is kept, and seconds that read may take)
REAL_END_READ_SECONDS = 60.0
REAL_END_MIN_GAP_SECONDS = 0.5
REAL_END_TIMEOUT_SECONDS = 60.0
# VALUES CHANGE HERE (retro_tv_emulator.py: seconds between a channel's [RESOLVE chNN] lines, which say what its schedule resolves to; a change of its block or file writes one at once)
RESOLVE_LOG_EVERY_SECONDS = 15.0
# VALUES CHANGE HERE (owner 2026-12-13: "add in a clock check every 2 mins to check the servers clocks"; seconds between the checks of this computer's airing clock against the server's while a server channel plays, written to the log as [SERVER CLOCK CHECK])
SERVER_CLOCK_CHECK_EVERY_SECONDS = 120.0
# VALUES CHANGE HERE (owner 2026-12-13: "this 2 min clock should measure and adjust drift ... and learn from that drift adjustments so that it stops drifting"; how many of the 2-minute checks the drift of the server's clock against this computer's is worked out from, how many seconds those checks must span before a drift is learned, and the largest drift taken as real, in millionths of a second a second: a larger one is a clock that was set, not one that drifts)
SERVER_CLOCK_DRIFT_POINTS = 15
SERVER_CLOCK_DRIFT_MIN_SPAN_SECONDS = 360.0
SERVER_CLOCK_DRIFT_MAX_PPM = 500.0
# VALUES CHANGE HERE (owner 2026-11-29, playback plan step 2: "2% is the only number to use, slower or faster"; a server channel's show plays this many percent faster while the channel is behind its rows or the server's clock and this many percent slower while it is ahead, with the pitch held, until the seconds are taken up or the show ends; seconds off below CATCH_UP_SPEED_MIN_SECONDS are left alone)
CATCH_UP_SPEED_PERCENT = 2.0
CATCH_UP_SPEED_MIN_SECONDS = 0.5
# VALUES CHANGE HERE (owner 2026-12-11 "it shouldnt be off by a sec or two at any time": every KEEP_ON_TIME_CHECK_SECONDS while a show plays, its real place is compared with the clock; it plays CATCH_UP_SPEED_PERCENT faster or slower from CATCH_UP_SPEED_MIN_SECONDS off, and back at normal speed within KEEP_ON_TIME_STOP_SECONDS)
KEEP_ON_TIME_CHECK_SECONDS = 2.0
KEEP_ON_TIME_STOP_SECONDS = 0.15
# VALUES CHANGE HERE (retro_tv_emulator.py, owner 2026-12-11 send_logs10 "changing channels is setting off false commercial breaks": the most seconds a picture may read off its clock and still be set right by the speed; past it the reading is a misread or a seek and the speed and the rows count are left alone)
KEEP_ON_TIME_TRUST_SECONDS = 120.0
# VALUES CHANGE HERE (owner 2026-12-12, send_logs18: ch07's count of seconds behind its rows grew about 100 s a commercial with no line saying why; a look that moves the count by this many seconds or more writes a [KEEP ON TIME] line with the picture's place and the schedule's)
KEEP_ON_TIME_COUNT_LOG_SECONDS = 5.0
# VALUES CHANGE HERE (owner 2026-12-11, send_logs7: a commercial played again from its start after a break's added commercial; how many of the items a channel last played to their end are kept, and for how many seconds, so an advance never opens one of them again)
ENDED_RECENTLY_KEPT = 4
ENDED_RECENTLY_SECONDS = 900.0
# VALUES CHANGE HERE (retro_tv_emulator.py _aired_just_now, owner 2026-12-20 send_logs55 "Why am i rewatching the movie that just finished?": an item whose part this channel played to within this many seconds of its end counts as aired, however late it was joined, so the advance never opens it again from its start)
ENDED_PART_END_SLACK_S = 2.0
# VALUES CHANGE HERE (owner 2026-12-12, send_logs18: Jurassic World's first part aired again after a break of nine commercials pushed it off the list above; the parts of shows a channel aired are kept apart from the commercials, for ENDED_RECENTLY_SECONDS, at most this many)
ENDED_RECENTLY_SHOWS_KEPT = 12
# VALUES CHANGE HERE (owner 2026-11-24: "need to add a time dont match warning"; a User whose clock is this many seconds or more from its server's, or whose time zone differs from the server's, gets a red banner once each time it links to the server; channels still air on the server's time)
SERVER_CLOCK_MISMATCH_WARN_S = 60.0
# VALUES CHANGE HERE (owner 2026-11-18, a User catching up with its server between commercials; mirrored in retro_tv_emulator.py: how far back a commercial counts as aired for the one added to a break)
SERVER_BREAK_RECENT_ADS_S = 3600.0
# VALUES CHANGE HERE (a file played from the server's shared folder, a path starting with two backslashes: milliseconds of picture and sound VLC reads ahead before and while it plays, so a slow moment on the network does not show as a glitch; a file on this PC keeps the player's own small read-ahead; mirrored in retro_tv_emulator.py. Wine test 2026-12-15: VLC must hold all of it before the first picture and fills it at decoding speed, not drive speed ("Stream buffering done (11271 ms in 1449 ms)"), so 10000 cost 0.5 to 3 s on every channel change; 1000 keeps a second of cover)
NETWORK_FILE_CACHING_MS = 1000
# VALUES CHANGE HERE (a file on a local drive other than the Windows drive, such as a plugged-in hard drive: milliseconds VLC reads ahead; VLC holds this much before the first picture and fills it at decoding speed, not drive speed (Wine test 2026-12-15: 10000 cost 0.5 to 3 s on every channel change), then keeps it full as it plays; the drive keep-awake and the program's own read-ahead cover a sleeping drive; 0 keeps the player's own small read-ahead; mirrored in retro_tv_emulator.py)
LOCAL_DISK_FILE_CACHING_MS = 1000
# VALUES CHANGE HERE (owner 2026-11-14, share relay in share_relay.py: a streamed mkv, mp4, m4v, mov, avi, webm or flv is played through a loopback address that keeps the file's first and last megabytes on this PC's disk and reads the rest of the share in large blocks ahead of the player; False plays every file straight from the share as before; the app setting share_relay_enabled can also turn it off; mirrored in retro_tv_emulator.py)
SHARE_RELAY_ENABLED = True
# VALUES CHANGE HERE (owner 2026-11-29, playback plan step 4, and 2026-11-30: "just remove it now so i know when HTTP dont work instead of wondering when the share comes up": the server service answers its Users' reads of the shared videos over HTTP on this port (server_http_files.py), sending CHUNK bytes at a time and reading its share list again every SHARES seconds; a User's relay reads a server's videos over HTTP only, giving up on an ask the server does not answer within CONNECT seconds and on a read that waits READ seconds for bytes)
SERVER_HTTP_FILES_PORT = 47533
SERVER_HTTP_FILES_CHUNK_BYTES = 1048576
# VALUES CHANGE HERE (owner logs 2026-11-30, send_logs113 and 114: from how many milliseconds after the ask the server writes that a file's first bytes left slowly)
SERVER_HTTP_FILES_SLOW_MS = 300.0

# VALUES CHANGE HERE (server_http_files.py, owner 2026-12-01: a file whose full path is at least this many characters is opened in Windows' long form, since Windows stops at 260)
SERVER_HTTP_FILES_LONG_PATH_FROM = 248
SERVER_HTTP_FILES_SHARES_SECONDS = 60.0
# VALUES CHANGE HERE (owner 2026-11-30, "yes we are moving over to HTTP fully": the most files a User asks the server about in one "are these there" ask, and the seconds a User waits for the server's answer to it or to "are you up")
SERVER_HTTP_FILES_EXISTS_MAX = 2000
SHARE_RELAY_HTTP_CHECK_SECONDS = 5.0
SHARE_RELAY_HTTP_CONNECT_SECONDS = 2.0
SHARE_RELAY_HTTP_READ_SECONDS = 10.0
# VALUES CHANGE HERE (owner 2026-12-23, send_logs74: "if you lose connection to the server, right after it happens, not after you lose the buffer, reset the connection instead of trying over and over again to connect the old one. pick back up the buffer before its lost": the seconds a connection that is sending a file may go without a byte before it is dropped and a new one carries on from the same byte; on 12/22 at 22:54 each stalled read was waited on for SHARE_RELAY_HTTP_READ_SECONDS while new asks were answered in about 1 s)
SHARE_RELAY_HTTP_STALL_SECONDS = 3.0
# VALUES CHANGE HERE (owner logs 2026-11-30, send_logs113: how long, in seconds, a server's worked-out address is kept before its name is asked again, and from how many milliseconds a size ask or the start of a read over HTTP is written as slow)
SHARE_RELAY_HTTP_ADDRESS_KEEP_SECONDS = 300.0

# VALUES CHANGE HERE (share_relay.py, owner 2026-12-01: when asking for the server's name again fails, the last address it had is kept and the name is asked again after this many seconds)
SHARE_RELAY_HTTP_ADDRESS_RETRY_SECONDS = 10.0
SHARE_RELAY_HTTP_SLOW_MS = 500.0
# VALUES CHANGE HERE (milliseconds the player waits to fill before it shows a file served by the relay; the relay's own read-ahead is the deep buffer, so this stays short for a quick channel change; mirrored in retro_tv_emulator.py; owner 2026-11-27: "allow it to start the video after .5 secs of buffer since the buffer will climb from there right away anyways")
SHARE_RELAY_VLC_CACHING_MS = 500
# VALUES CHANGE HERE (Wine test 2026-12-16: VLC's prefetch filter on a file served by the relay read its default 16 MB before the file opened, most of it past the kept copy and so from the server, on every streamed channel change; the relay on this PC already holds 300 s of the show, so VLC reads this many bytes at a time into a buffer of this many KB; VLC's open through the relay went from about 1.5 s to about 0.9 s; mirrored in retro_tv_emulator.py)
SHARE_RELAY_VLC_PREFETCH_READ_BYTES = 1048576
SHARE_RELAY_VLC_PREFETCH_BUFFER_KB = 4096

# VALUES CHANGE HERE (share relay, pipeline/share_relay.py, a User PC streaming from a server: bytes kept on this PC's disk from the start and from the end of each streamed file (its header and index), and the most disk all those kept copies may use (the least recently used are removed first))
SHARE_RELAY_HEAD_CACHE_BYTES = 3145728
SHARE_RELAY_TAIL_CACHE_BYTES = 6291456
SHARE_RELAY_CACHE_CAP_BYTES = 6442450944
# VALUES CHANGE HERE (owner 2026-11-30, send_logs110: a big AVI has small header pieces all through the file (the start of each RIFF part and the index pieces its main index points to) that VLC reads at the open; bytes kept on this PC from the start of each such piece, and the most kept for all the pieces of one file; the start, the end and the pieces together must stay under the most one copy the server sends a User, INDEX_COPY_MAX_BYTES in server_sync.py, about 11.9 MB)
SHARE_RELAY_AVI_PIECE_BYTES = 65536
SHARE_RELAY_AVI_PIECES_MAX_BYTES = 2621440
# VALUES CHANGE HERE (owner logs 2026-12-01, send_logs8: VLC reads every chapter title of an MP4 at its open, from through the file; how much is kept from each one, VLC reading a little past the title itself)
SHARE_RELAY_MP4_TEXT_PIECE_BYTES = 32768
# VALUES CHANGE HERE (owner logs 2026-12-01, send_logs9: Die Hard 3's subtitle track has 2,760 lines; in a file whose tracks name no chapter track, a text track of more samples than this is subtitles, read as the file plays, and is not kept)
SHARE_RELAY_MP4_CHAPTER_SAMPLES_MAX = 300
# VALUES CHANGE HERE (owner 2026-11-30, send_logs111: seconds two modified times of one file may differ and still be the same time; a server keys its files by os.stat's float time and a User reads the time over HTTP in nanoseconds, so the last digit can differ)
PATH_KEY_MTIME_SLACK_SECONDS = 0.000002
# VALUES CHANGE HERE (owner 2026-11-27: a kept header and index copy used within this many seconds (the 8 days of the schedule) is never removed by the cap above)
SHARE_RELAY_CACHE_KEEP_USED_SECONDS = 691200.0
# VALUES CHANGE HERE (owner 2026-11-28, plan step B1: the share is read in blocks of this many bytes on a handle kept open (4 MB uses about 82% of the share's speed where 1 MB used about half); the buffer hands the player's connection pieces of SHARE_RELAY_HANDOFF_BYTES, at most SHARE_RELAY_HANDOFF_BLOCKS of them waiting, so a byte counts as taken close to when the player really took it)
SHARE_RELAY_BLOCK_BYTES = 4194304
SHARE_RELAY_HANDOFF_BLOCKS = 4
SHARE_RELAY_HANDOFF_BYTES = 262144
# VALUES CHANGE HERE (owner 2026-11-28, plan step B1: while the player waits on a buffer, or the buffer holds less than STREAM_BUFFER_QUICK_START_SECONDS (a channel change, the old tune read's 10 s), the share is read in blocks of this many bytes so the first picture never waits for a whole big block)
SHARE_RELAY_QUICK_BLOCK_BYTES = 1048576
# VALUES CHANGE HERE (owner 2026-11-29, playback plan step 3: "for shows with no buffer, load it as soon as the first frame loads and quick buffer the first 20secs to get ahead fast to prevent stutter. just not so fast it causes stutter")
STREAM_BUFFER_QUICK_START_SECONDS = 20.0
# VALUES CHANGE HERE (share relay: the longest a file's first request waits to copy its index; seconds a file that failed through the relay is opened directly instead; seconds an idle share handle stays open; seconds between sweeps of idle handles; seconds a file named as airing now or next keeps its handles; idle handles kept per file; files registered at once; seconds the share may give no data before a request is dropped)
SHARE_RELAY_INDEX_FILL_MAX_SECONDS = 8.0
SHARE_RELAY_FAIL_HOLD_SECONDS = 120.0
SHARE_RELAY_IDLE_HANDLE_SECONDS = 60.0
SHARE_RELAY_IDLE_REAP_INTERVAL_SECONDS = 15.0
SHARE_RELAY_HOLD_SECONDS = 150.0
SHARE_RELAY_MAX_IDLE_HANDLES_PER_FILE = 2
SHARE_RELAY_MAX_REGISTERED_FILES = 256
SHARE_RELAY_HELD_FILES_MAX = 1024
SHARE_RELAY_STALL_SECONDS = 30.0
# VALUES CHANGE HERE (owner 2026-12-14 send_logs30, share_relay.py: how often, in seconds, a player's request that waits for bytes looks whether the player hung up (a channel change stopped it), so its wait ends and its buffer reads nothing more for it)
SHARE_RELAY_HANGUP_CHECK_SECONDS = 0.25
# VALUES CHANGE HERE (owner 2026-12-14 send_logs36, share_relay.py: an ask the copy kept on this PC began answering (a header, the index, chapter titles) reads from the server only once the player is still connected after this many hang-up checks past those bytes; a peek it lets go of sooner reads nothing from the server)
SHARE_RELAY_KEPT_STAY_CHECKS = 2
# VALUES CHANGE HERE (share relay: an answer to the player that took this many seconds is written to the log; the same file's slow-answer line and its could-not-keep-the-index line are written at most once per these many seconds; how many files each of those two notes remembers)
SHARE_RELAY_SLOW_ANSWER_SECONDS = 1.0
SHARE_RELAY_SLOW_WARN_REPEAT_SECONDS = 60.0
SHARE_RELAY_INDEX_WARN_REPEAT_SECONDS = 600.0
SHARE_RELAY_SLOW_WARN_FILES = 200
SHARE_RELAY_INDEX_WARN_FILES = 500
# VALUES CHANGE HERE (share relay: the biggest MP4 index (moov box) and Matroska cue list read and kept whole; bytes of a Matroska file's start looked through for its layout; files whose kept copy was already measured for a cut-off index (remembered); key frame tables kept; seconds an unfinished temporary copy may sit before it is removed)
SHARE_RELAY_MP4_INDEX_MAX_BYTES = 25165824
SHARE_RELAY_MKV_CUES_MAX_BYTES = 4194304
SHARE_RELAY_MKV_HEAD_SCAN_BYTES = 1048576
SHARE_RELAY_INDEX_REACH_FILES = 2000
SHARE_RELAY_KEYFRAME_TABLES_KEPT = 64
SHARE_RELAY_STALE_TEMP_SECONDS = 3600.0
# VALUES CHANGE HERE (owner 2026-11-25, long file names: the path length from which Windows opens a file only in its long form; the share relay and media.long_form use it)
LONG_PATH_CHARS = 260
# VALUES CHANGE HERE (share relay: how many files it remembers the last hand-over time of, for the opening watchdog)
SHARE_RELAY_SERVED_AT_KEPT_FILES = 1024
# VALUES CHANGE HERE (owner logs 2026-11-26: how far the player has been handed the streamed show on screen is taken from the relay's request that has sent at least this many bytes; the short reads of an index or a file's end never count as the show's place)
SHARE_RELAY_STREAM_MIN_BYTES = 2097152
# VALUES CHANGE HERE (share relay snapshots: a sound track whose bytes for the snapshot's time start more than this many bytes from the picture's bytes is kept in memory as well)
SHARE_RELAY_OTHER_TRACK_NEAR_BYTES = 8388608
# VALUES CHANGE HERE (share relay, channel snapshots kept in memory: the most memory all snapshots may use, the most one file's snapshot may hold, seconds a snapshot is trusted, seconds before the asked time a snapshot starts (audio read ahead of its key frame), the longest one snapshot read may take)
SHARE_RELAY_SNAPSHOT_TOTAL_BYTES = 268435456
SHARE_RELAY_SNAPSHOT_FILE_BYTES = 25165824
SHARE_RELAY_SNAPSHOT_MAX_AGE_SECONDS = 600.0
SHARE_RELAY_SNAPSHOT_BACK_SECONDS = 2.0
# VALUES CHANGE HERE (share_relay._locate_start, owner 2026-12-02, S449: how many seconds before a song's place, by its average bytes a second, the read for a song tuned in the middle starts)
SHARE_RELAY_SONG_TUNE_BACK_SECONDS = 10.0
SHARE_RELAY_SNAPSHOT_READ_MAX_SECONDS = 4.0
# VALUES CHANGE HERE (share relay, the loopback server: seconds the player has to send its request, the biggest request header in bytes, seconds between looks while it waits for the share, a queue slot or a new connection, and how many connections may wait to be taken)
SHARE_RELAY_REQUEST_READ_TIMEOUT_SECONDS = 10.0
SHARE_RELAY_REQUEST_HEADER_MAX_BYTES = 16384
SHARE_RELAY_WAIT_STEP_SECONDS = 0.5
SHARE_RELAY_LISTEN_BACKLOG = 64
# VALUES CHANGE HERE (retro_tv_emulator.py _server_pick_restore_tick, mirrored there: after a start the User waits this many seconds, then looks for the server they picked last time once a second for this many seconds; a server not found by then is left alone)
SERVER_PICK_RESTORE_DELAY_S = 4.0
SERVER_PICK_RESTORE_WINDOW_S = 40.0
# VALUES CHANGE HERE (media.py, saving settings and channel files: how many times a save is tried again when Windows reports the file busy, and the seconds between tries)
CONFIG_REPLACE_RETRIES = 5
CONFIG_REPLACE_RETRY_DELAY_S = 0.05
# VALUES CHANGE HERE (Server mode: True drops every scheduled entry a server sends that points at a network share (\\host\share) or a web address, so a server on the network can never make this PC reach out to another machine; False accepts them)
REMOTE_SCHEDULE_BLOCKS_NETWORK_PATHS = True

# VALUES CHANGE HERE (ui.py, controls splash: gap between a row's keys, between key columns and between columns, and the extra height of a section title, in pixels)
CONTROLS_ROW_KEY_GAP_PX = 48
CONTROLS_COL_KEY_GAP_PX = 40
CONTROLS_COL_GAP_PX = 90
CONTROLS_SECTION_EXTRA_PX = 22

# VALUES CHANGE HERE (ui.py, controls splash key pictures: height of every key in pixels (a long key such as ENTER is as tall and wider); the space between keys shown together; the space between rows; the height of the small keys in the footer; how solid a pixel must be (0 to 255) to count as part of a key when its picture is trimmed to the key's own outline; a picture this many times wider than tall is a long key, anything narrower is drawn exactly square)
CONTROLS_KEY_H_PX = 54
CONTROLS_KEY_GAP_PX = 10
CONTROLS_KEY_ROW_GAP_PX = 14
CONTROLS_FOOTER_KEY_H_PX = 30
CONTROLS_KEY_ALPHA_CUTOFF = 200
CONTROLS_LONG_KEY_MIN_RATIO = 1.25

# VALUES CHANGE HERE (ui.py and game_deck.py, hint lines with key pictures (popups, menu rows, the game menu legend): a key is this many times as tall as the hint's text; the space between a key and its words; the space between one key-and-words pair and the next, in pixels)
CONTROLS_HINT_KEY_SCALE = 1.45
CONTROLS_HINT_KEY_WORD_GAP_PX = 8
CONTROLS_HINT_GROUP_GAP_PX = 26

# VALUES CHANGE HERE (ui.py, controller pictures: how tall the long controller buttons (SELECT, START) are drawn, as a share of a key's height, so they sit beside the round buttons at a matching size)
CONTROLS_PAD_LONG_BUTTON_SCALE = 0.62

# VALUES CHANGE HERE (ui.py, TV guide and controls splash: channel rows shown in 16:9 and in 4:3, time columns in 16:9 and in 4:3, the guide header, clock and smallest font sizes, the controls splash body font size, width of an icon key, and the gaps under the title, between a section title and its body and between sub rows, in pixels)
GUIDE_VISIBLE_ROWS_16_9 = 8
GUIDE_VISIBLE_ROWS_4_3 = 5
GUIDE_ROW_WARN_GAP_SECONDS = 2.0
SCHEDULER_TRANSIENT_WARN_GAP_SECONDS = 600.0
CHANNEL_LOADING_WINDOW_MS = 15000
DRIVE_SLOW_STRIKE_WINDOW_SECONDS = 15.0
SERVER_RECONNECT_CHECK_SECONDS = 2.0
MISSING_FILE_CHECK_WAIT_SECONDS = 2.0
MOVED_FILE_SEARCH_SECONDS = 8.0
MOVED_FILE_SEARCH_MAX_FOLDERS = 4000
MOVED_FILE_SEARCH_MAX_ROOTS = 200
# VALUES CHANGE HERE (moved channel files: how often one channel's missing files are looked for again, and how long and how many folders one look may take)
MOVED_CHANNEL_SEARCH_GAP_SECONDS = 600.0
MOVED_CHANNEL_SEARCH_SECONDS = 120.0
MOVED_CHANNEL_SEARCH_MAX_FOLDERS = 50000
# VALUES CHANGE HERE (moved channel files found by their show, season and episode when the name, place and format all changed: how far apart, in seconds, the old file's length and the new one's may be and still be the same episode)
MOVED_FILE_LENGTH_MATCH_SECONDS = 3.0
# VALUES CHANGE HERE (main script, owner 2026-12-11 "shares the length, duration, name (even if not exactly the same)": how alike two file names must be (0 to 1, spaces, marks, capitals and type aside) for an added file of the same length to be the same file the HUB knew)
ADDED_FILE_NAME_MATCH_RATIO = 0.8
# VALUES CHANGE HERE (the Media Organizer's tools/tidy.py, owner 2026-12-11 "make sure the file currently being change to mp4 files, are being updated in the hub as they go along": seconds between passing a Start's finished files on to the Retro TV Emulator and its HUB)
ORGANIZER_FOLLOW_EVERY_S = 30.0
# VALUES CHANGE HERE (server_service.py, owner 2026-12-11 "is it the converter slowing down the server, bc it needs to prioritize playback and streaming": seconds between the service's words to the Media Organizer (logs/temp/watching_now.json) of whether someone is watching a channel; while someone is, the Organizer converts one film at a time at idle priority)
SERVER_WATCHING_STATE_SECONDS = 5.0
# VALUES CHANGE HERE (server_planner.py, owner 2026-12-11 "grab the new location ... if it matches by name another HUB entry, same length ... then update that info": seconds before a lineup file still missing is looked for in the HUB again)
SERVER_MOVED_FILE_RETRY_SECONDS = 600.0
GUIDE_NUM_COLS_16_9 = 5
GUIDE_NUM_COLS_4_3 = 4
# VALUES CHANGE HERE (ui.py guide_canvas_layout, owner 2026-12-16 "fit it the way it should be in the up and down position and then expand how much you see of the guide side to side so you dont get text stretching"; "the small text one ... in reverse, it shows less of the guide side to side instead of squishing it": the fewest half-hour columns the guide shows on a screen much narrower than its layout)
GUIDE_MIN_TIME_COLS = 2
GUIDE_HDR_FONT_PX = 17
GUIDE_CLOCK_FONT_PX = 17
GUIDE_MIN_FONT_PX = 17
CONTROLS_BODY_FONT_PX = 22
CONTROLS_ICON_KEY_W_PX = 64
CONTROLS_TITLE_SECTION_GAP_PX = 18
CONTROLS_SECTION_BODY_GAP_PX = 24
CONTROLS_SUB_BODY_GAP_PX = 20

# VALUES CHANGE HERE (ui.py, settings menu: how far the left and right toggle columns of the options page sit from their column start, and how far the channel grid moves left and its left column moves back right, in pixels)
OPTIONS_LEFT_TOGGLE_OFFSET_PX = 370
OPTIONS_RIGHT_TOGGLE_OFFSET_PX = 260
CHANNEL_GRID_GROUP_SHIFT_LEFT_PX = 40
CHANNEL_GRID_LEFT_COL_SHIFT_PX = 50

# VALUES CHANGE HERE (ui.py, TV guide in 4:3 (used by the guide drawing and by the channel name length limit, which must agree): clock cell padding, and header cell padding in pixels; the date and time are one space apart)
GUIDE_43_CLOCK_CELL_PAD_PX = 10
GUIDE_43_HDR_CELL_PAD_PX = 12
# VALUES CHANGE HERE (Big Text guide time headers, as a multiple of the clock size; owner 2026-12-25: same size as the date and time, was 22.0 / 17.0)
GUIDE_43_HDR_TO_CLOCK_RATIO = 1.0
# VALUES CHANGE HERE (Big Text guide show titles, as a multiple of the size that shows at the 17 px minimum; was 2.0 before 2026-12-25)
GUIDE_43_ROW_FONT_TO_MIN_RATIO = 1.8

# VALUES CHANGE HERE (ui.py, settings menu layout in pixels: options toggle box width; remote remap label column, key box width and height, gap between the two columns; channel settings header gap, bottom space, smallest top and title top; Holiday rows spread evenly between the title and the Close button (top and bottom space, smallest and largest row height, row padding, toggle width, gap); Video tab slider row space, largest and smallest slider spacing; Theme tab last block space, largest and smallest block spacing, smallest first gap and its trim)
OPTIONS_TOGGLE_BOX_W_PX = 18 + 24
REMOTE_REMAP_LABEL_COL_W_PX = 195
REMOTE_REMAP_KEY_BOX_W_PX = 110
REMOTE_REMAP_KEY_BOX_H_PX = 30
REMOTE_REMAP_COL_GAP_PX = 30
CHANNEL_SETTINGS_HEADER_GAP_PX = 40
CHANNEL_SETTINGS_BOTTOM_RESERVED_PX = 70
CHANNEL_SETTINGS_MIN_TOP_PX = 20
CHANNEL_SETTINGS_TITLE_TOP_PX = 20
HOLIDAY_ROWS_TOP_PX = 60
HOLIDAY_ROWS_BOTTOM_PX = 62
HOLIDAY_ROW_MIN_H_PX = 34
HOLIDAY_ROW_MAX_H_PX = 56
HOLIDAY_ROW_SLOT_PAD_PX = 8
HOLIDAY_TOGGLE_W_PX = 190
HOLIDAY_TOGGLE_GAP_PX = 12
VIDEO_SLIDER_ROW_RESERVE_PX = 40
VIDEO_SLIDER_SPACING_MAX_PX = 70
VIDEO_SLIDER_SPACING_MIN_PX = 40
THEME_SLIDER_LAST_BLOCK_RESERVE_PX = 50
THEME_SLIDER_SPACING_MAX_PX = 88
THEME_SLIDER_SPACING_MIN_PX = 50
THEME_SLIDER_FIRST_GAP_MIN_PX = 38
THEME_SLIDER_FIRST_GAP_TRIM_PX = 18

# ============================================================================
# SECTION: Menu navigation values (read by menu_nav.py)
# ============================================================================

# VALUES CHANGE HERE (menu_nav.py, double presses in milliseconds: a second press of one key with no release between counts as the same press inside the first window; the same press arriving by a different key code counts as one inside the second)
NAV_DUP_HELD_MS = 250
NAV_DUP_PATH_MS = 50
# VALUES CHANGE HERE (menu_nav.py and the main script, owner 2026-12-04, send_logs29: "updates pop up going off when it should not": an Enter arriving this many ms after the last one taken is the same press sent again (the logs show a second Enter 66 to 116 ms after the one that opened Advanced Settings, and three in 140 ms); and the ms after Advanced Settings opens during which an Enter does not press its update button)
# WARNING: owner 2026-12-11 ("what you added so it does not double press enter when going into a sub menu. is just a little to long. cause to have to double press enter to make it work": 150 and 500 were cut to 120 and 200; an Enter is now timed from the Enter just before it, taken or dropped, so three sent in 140 ms are still one press)
NAV_DUP_ACCEPT_MS = 120
UPDATE_BUTTON_ARM_MS = 200

# VALUES CHANGE HERE (menu_nav.py, highlight speed limit: the fewest milliseconds between two W/A/S/D highlight moves made by separate presses in the menu, the TV guide and the file explorer; a press that comes sooner, or a second press in the same frame, is thrown away rather than saved; a held key keeps its own repeat pace from HOLD_RULES)
NAV_MOVE_MIN_MS = 150

# VALUES CHANGE HERE (menu_nav.py, sliders: one left or right press moves SLIDER_STEP; each slider is (config key, value when unset, lowest, highest); the Reactive Strength slider on a music channel's editor the same way; the fastest a value control (slider, volume) may step in milliseconds, however fast the key is pressed or held, kept below the held-key repeat intervals in HOLD_RULES so a hold is never dropped)
# VALUES CHANGE HERE (theme colour, owner 2026-11-29, V2.3.8: "i dont want the menu button changing color anymore. not the red, yellow, green, or blue buttons. instead. if the color for the button and highlight come close to the same button, the highlight when going on that color, shifts color from that red button (or blue, green or yellow) to a lighter color to make it pop"; the fewest degrees of hue the highlight stands from the button it is on before it turns to the button's own colour made lighter, and how far toward white that lighter colour is mixed (0 the button's colour, 1 white))
THEME_HIGHLIGHT_NEAR_HUE = 60
THEME_HIGHLIGHT_LIGHTEN_MIX = 0.6

SLIDER_STEP = 5
SLIDER_SPECS = {
    "brightness": ("brightness", 50, 0, 100), "contrast": ("contrast", 50, 0, 100), "color": ("color", 50, 0, 100),
    "sharpness": ("sharpness", 50, 0, 100), "tint": ("tint", 50, 0, 100),
    "opacity": ("menu_opacity", 50, 0, 100), "bg_hue": ("theme_bg_hue", 220, 0, 360), "ui_hue": ("theme_ui_hue", 140, 0, 360),
}
REACTIVE_STRENGTH_SPEC = ("reactive_visualizer_strength", 50, 0, 100)
VALUE_STEP_MIN_MS = 100

# VALUES CHANGE HERE (menu_nav.py, held keys: each rule is (milliseconds before the first repeat, None for the menu's own delay; milliseconds between repeats; True when a hold of exactly that delay already counts); milliseconds after which a hold with no key-up is treated as stuck; percent one volume press or one repeat moves)
HOLD_RULES = {
    "vertical": (None, 100),
    "horizontal": (None, 110),
    "rom_list": (380, 70, True),
    "gamepad": (400, 180, True),
    "volume": (100, 160),
}
HOLD_STUCK_MS = {"menu": 1500, "guide": 3000, "rom_list": 1500, "volume": 1500, "slider": 15000}
SLIDER_HOLD_LAYERS = ("VIDEO_ROWS", "THEME_ROWS", "CHANNEL_SUB_MENU")
VOLUME_STEP = 5

# VALUES CHANGE HERE (menu_nav.py, file explorer mouse: rows one wheel step scrolls, double-click time in ms, pixels before a drag starts, edge zone in pixels where a drag scrolls, slow and fast drag scroll steps in ms, smallest scrollbar thumb, scrollbar width and padding in pixels)
EXPLORER_WHEEL_ROWS = 3
EXPLORER_DOUBLE_CLICK_MS = 500
EXPLORER_DRAG_START_PX = 4
EXPLORER_DRAG_EDGE_ZONE_PX = 50
EXPLORER_DRAG_SCROLL_SLOW_MS = 120
EXPLORER_DRAG_SCROLL_FAST_MS = 60
EXPLORER_THUMB_MIN_H = 20
EXPLORER_SB_WIDTH = 8
EXPLORER_SB_PAD = 4

# VALUES CHANGE HERE (menu_nav.py, controller in menus: the stick axis that moves up and down and the one that moves left and right; the buttons that accept and the buttons that go back)
JOY_VERTICAL_AXIS = 1
JOY_HORIZONTAL_AXIS = 0
# WARNING: owner 2026-12-03: "start should not select for controller navigation on console and rom picker pages"; only A (button 0) accepts, Start (7) does nothing there.
JOY_ACCEPT_BUTTONS = (0,)
JOY_BACK_BUTTONS = (1, 6)

# VALUES CHANGE HERE (menu_nav.py, channel number entry: milliseconds a single typed digit waits for a second one)
DIGIT_ENTRY_SINGLE_MS = 2500

# VALUES CHANGE HERE (menu_nav.py, name entry: most characters of a channel name when the guide gives no limit, and of a save slot name)
NAME_ENTRY_CHANNEL_MAX_DEFAULT = 18
NAME_ENTRY_SLOT_MAX = 24

# VALUES CHANGE HERE (menu_nav.py, DVD skip in milliseconds: one tap's jump, each step while held, how close to the real end a skip may land, the pause between skips, and how long a press must be held before it repeats)
DVD_SKIP_TAP_MS = 30000
DVD_SKIP_HOLD_MS = 5000
DVD_SKIP_END_GUARD_MS = 10000
DVD_SKIP_COOLDOWN_MS = 400
DVD_SKIP_HOLD_START_MS = 500

# ============================================================================
# SECTION: Game screen values (read by game_deck.py)
# ============================================================================

# VALUES CHANGE HERE (game_deck.py, controller mapping screen: where the left button column ends and the right one starts, as a share of the panel width; gap between the options, space above them under the wireframe, the NES lift as a share of the height, and the drop for every console but N64, in pixels)
GAME_MAP_LEFT_COLUMN_EDGE_FRAC = 0.22
GAME_MAP_RIGHT_COLUMN_EDGE_FRAC = 0.78
GAME_MAP_OPTION_GAP_PX = 40
GAME_MAP_OPTIONS_TOP_GAP_PX = 14
GAME_MAP_NES_OPTIONS_LIFT_FRAC = 0.04
GAME_MAP_OPTIONS_DROP_PX = 20

# VALUES CHANGE HERE (game_deck.py, key legend at the bottom of the game screens: bottom padding in pixels, how much darker the key names are than the titles (0 to 255), the height of its key pictures and the space between its rows in pixels)
GAME_LEGEND_BOTTOM_PAD_PX = 8
GAME_LEGEND_KEY_DARKEN = 60
GAME_LEGEND_KEY_H_PX = 22
GAME_LEGEND_ROW_GAP_PX = 3
# VALUES CHANGE HERE (game_deck.py, key legend: pixels between one action's section and the next)
GAME_LEGEND_SECTION_GAP_PX = 36

# VALUES CHANGE HERE (game_deck.py, console picker and ROM list in pixels: size of the console switch arrows, their space beside the logo, how far past the Back column the ROM list arrows sit, the space under the ROM list and the gap of its arrows from the middle; the ROM list logo box width and height (on the menu canvas, scaled with it), how much taller it is, and its top space)
GAME_NAV_ARROW_SIZE_PX = 15
# VALUES CHANGE HERE (game_deck.py, owner 2026-11-28: the console switch arrows are the chrome arrow picture assets/images/controls/console_arrow.png; its long side in pixels, how see-through it is when there is only one console to switch to (0 to 255), and the arrow is tinted the theme colour while pressed or highlighted)
GAME_NAV_ARROW_IMAGE_LONG_PX = 46
# VALUES CHANGE HERE (ui.py, F11 owner 2026-11-28/29: "options that require you to highlight them and then use A and D to adjust them should be updated to just have the new left and right arrows from the game station icons used next to the button and make them buttons"; "do not include sliders, just buttons that show the A and D icons": the gap in pixels between each arrow button and the button it sits beside, and the arrow picture's height as a share of the button's height)
# VALUES CHANGE HERE (Download Cores, F10, owner 2026-11-29: "it should replace scan cores, download cores instead"; "after it downloads the 1st one for each console, in the background it needs to add the rest too. download them all for each console"; Retro TV is free, open source and takes no money, so every core may be offered: where libretro keeps its Windows cores, every core each console gets in the order of PREFERRED_CORE_ORDER as libretro names its Windows builds (the first is the one fetched first and made live; the PS2 gets pcsx2, lrps2 is not built there), and how long one download may take)
CORE_DOWNLOAD_URL = "https://buildbot.libretro.com/nightly/windows/x86_64/latest"
CORE_DOWNLOAD_CORES = {
    "NES": ["fceumm", "mesen", "nestopia", "quicknes"],
    "SNES": ["snes9x", "bsnes_mercury_accuracy", "bsnes_mercury_balanced", "bsnes_mercury_performance", "bsnes", "mesen-s",
             "snes9x2010", "snes9x2005_plus", "snes9x2005", "snes9x2002", "bsnes2014_accuracy", "bsnes2014_balanced",
             "bsnes2014_performance", "bsnes_hd_beta", "bsnes-jg"],
    "GENESIS": ["genesis_plus_gx", "picodrive", "genesis_plus_gx_wide"],
    "32X": ["picodrive"],
    "MASTERSYSTEM": ["genesis_plus_gx", "smsplus", "picodrive", "genesis_plus_gx_wide"],
    "GB": ["sameboy", "gambatte", "mgba", "gearboy", "tgbdual"],
    "GBC": ["sameboy", "gambatte", "mgba", "gearboy", "tgbdual"],
    "GBA": ["mgba", "vba_next", "vbam", "meteor"],
    "GG": ["genesis_plus_gx", "smsplus", "genesis_plus_gx_wide"],
    "NGP": ["mednafen_ngp"],
    "NGPC": ["mednafen_ngp"],
    "A2600": ["stella2023", "stella2014", "stella"],
    "N64": ["mupen64plus_next", "parallel_n64"],
    "PSX": ["mednafen_psx", "pcsx_rearmed", "swanstation", "mednafen_psx_hw"],
    "A7800": ["prosystem"],
    "SEGACD": ["genesis_plus_gx", "picodrive", "genesis_plus_gx_wide"],
    "JAGUAR": ["virtualjaguar"],
    "LYNX": ["handy", "mednafen_lynx"],
    "ARCADE": ["fbneo", "mame2003_plus", "fbalpha2012", "mame2003", "mame2010", "mame"],
    "SATURN": ["mednafen_saturn", "kronos", "yabasanshiro", "yabause"],
    "DREAMCAST": ["flycast"],
    "PS2": ["pcsx2"],
    "GAMECUBE": ["dolphin"],
    "PSP": ["ppsspp"],
}
CORE_DOWNLOAD_TIMEOUT_SECONDS = 120.0
# VALUES CHANGE HERE (core_download.py, owner 2026-12-04 "Download Cores could fetch these files and Dolphin's Sys folder too ... yes": the address of libretro's system files, the same zips RetroArch's Core System Files Downloader takes, and for each console whose core needs them: the zip's name, the folders under assets/cores/<console>/system they go in (where the core reads them: Dolphin <system>/dolphin-emu/Sys, PPSSPP <system>/PPSSPP), the folder or file in the zip that marks them, and whether that marker is a "folder" whose contents are taken or a "file" whose folder's contents are)
# VALUES CHANGE HERE (libretro_core.py, owner 2026-12-04 "we would like it to actually find the file": the cores that read a console's BIOS under a name and folder of their own, by console and core, and where under the console's system folder the BIOS picked for the console is copied for them (from libretro's core information files: Kronos kronos/saturn_bios.bin, Yabause and YabaSanshiro saturn_bios.bin))
GAME_CORE_BIOS_COPIES = {
    "SATURN": {"kronos": ("kronos", "saturn_bios.bin"), "yabause": ("saturn_bios.bin",), "yabasanshiro": ("saturn_bios.bin",)},
}
CORE_DOWNLOAD_SYSTEM_URL = "https://buildbot.libretro.com/assets/system"
# VALUES CHANGE HERE (libretro_core.py and game_deck.py, owner 2026-12-04 "for known games that need a bios should show a need bios banner": the consoles whose core runs games on its own built-in BIOS, so no BIOS set up shows no banner at launch; the words in a warning of Flycast's built-in BIOS ([REIOS]) that mean it met a call it cannot do (its errors always count), after which the banner GAME_HLE_BIOS_BANNER shows once for that game)
GAME_BIOS_BUILT_IN_CONSOLES = ("DREAMCAST",)
GAME_HLE_BIOS_TROUBLE_WORDS = ("unhandled", "unknown", "not handled")
GAME_HLE_BIOS_BANNER = "DREAMCAST BIOS NEEDED FOR THIS GAME"
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-17: "if it crashes, its not coming back up, why are we waiting 20 secs, and yes it goes back to the list it came from with an error message in our banner system": the banner a game whose core crashed goes back to its list with (%s is the game's file name), and how long in milliseconds the game list keeps a launch or crash message for the banner bar)
GAME_CRASH_BANNER = "GAME CRASHED: %s"
GAME_LIST_ERROR_MS = 4000
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-17 "do a full audit on our message system": milliseconds good news (state saved or loaded, a disc put in, multitap on or off) stays on a game's own screen and fades; milliseconds a DVD or CD player label (PAUSED, NEXT SONG, the skip arrows) stays up, and the longer one for RESUMING...)
GAME_OSD_MS = 2000
DVD_OSD_MS = 2000
DVD_RESUME_OSD_MS = 2500
# VALUES CHANGE HERE (game_deck.py, Wine test 2026-12-17: VLC writes many lines after its DVD reader's "cannot open DVD"; a disc image that will not open reads this many of VLC's last error lines to tell a bad image from DVD support that is missing)
DVD_FAIL_LOG_LINES = 60
CORE_DOWNLOAD_SYSTEM_FILES = {
    # WARNING: Wine test 2026-12-18 (the owner's GameCube IPL.bin in Sys/GC/USA made the Sys folder before Dolphin's files were there, and Dolphin stopped: "Core file codehandler.bin missing"): the fifth value is a file of the download that shows it is in place.
    "GAMECUBE": ("Dolphin.zip", ("dolphin-emu", "Sys"), "Sys", "folder", "codehandler.bin"),
    "PSP": ("PPSSPP.zip", ("PPSSPP",), "ppge_atlas.zim", "file"),
}

# VALUES CHANGE HERE (cover_art.py, F1 owner 2026-11-28/29: front box art from Libretro Thumbnails, read from its GitHub repositories since 2026-12-02 (send_logs11: thumbnails.libretro.com answered 404 for every folder list): the address of a console's list of box art names and of one picture ({repo} is the system name below with _ for each space, {file} the picture's file name); the system names (edit one here if a console finds nothing); how long a console's list of box art names is kept before it is read again; the longest one read may take; how many matches a search shows)
COVER_ART_LIST_URL = "https://api.github.com/repos/libretro-thumbnails/{repo}/git/trees/master:Named_Boxarts"
COVER_ART_PICTURE_URL = "https://raw.githubusercontent.com/libretro-thumbnails/{repo}/master/Named_Boxarts/{file}"
COVER_ART_LIBRETRO_SYSTEMS = {
    "A2600": "Atari - 2600", "A7800": "Atari - 7800",
    "NES": "Nintendo - Nintendo Entertainment System", "MASTERSYSTEM": "Sega - Master System - Mark III",
    "GENESIS": "Sega - Mega Drive - Genesis", "SEGACD": "Sega - Mega-CD - Sega CD",
    "SNES": "Nintendo - Super Nintendo Entertainment System", "JAGUAR": "Atari - Jaguar", "32X": "Sega - 32X",
    "PSX": "Sony - PlayStation", "N64": "Nintendo - Nintendo 64", "GB": "Nintendo - Game Boy", "LYNX": "Atari - Lynx",
    "GG": "Sega - Game Gear", "GBC": "Nintendo - Game Boy Color", "NGP": "SNK - Neo Geo Pocket",
    "NGPC": "SNK - Neo Geo Pocket Color", "GBA": "Nintendo - Game Boy Advance", "ARCADE": "MAME",
    "SATURN": "Sega - Saturn", "DREAMCAST": "Sega - Dreamcast", "PS2": "Sony - PlayStation 2",
    "GAMECUBE": "Nintendo - GameCube", "PSP": "Sony - PlayStation Portable",
}
COVER_ART_LIST_KEEP_SECONDS = 604800.0
# VALUES CHANGE HERE (rom_database.py, owner 2026-12-19 "do it just like retroarch": Libretro's game database files (libretro-database on GitHub) each console's ROM checksums, or an arcade set's file name, are looked up in to get the game's exact name; the address they are read from; seconds a database is kept on this PC before it is read again; the largest ROM whose checksum is worked out (disc images are larger and go by their names))
COVER_ART_DATABASE_URL = "https://raw.githubusercontent.com/libretro/libretro-database/master/{path}"
COVER_ART_DATABASE_FILES = {
    "A2600": ["metadat/no-intro/Atari - 2600.dat"],
    "A7800": ["metadat/no-intro/Atari - 7800.dat", "metadat/headered/Atari - 7800.dat"],
    "NES": ["metadat/no-intro/Nintendo - Nintendo Entertainment System.dat"],
    "MASTERSYSTEM": ["metadat/no-intro/Sega - Master System - Mark III.dat"],
    "GENESIS": ["metadat/no-intro/Sega - Mega Drive - Genesis.dat"],
    "SNES": ["metadat/no-intro/Nintendo - Super Nintendo Entertainment System.dat"],
    "JAGUAR": ["metadat/no-intro/Atari - Jaguar.dat"], "32X": ["metadat/no-intro/Sega - 32X.dat"],
    "N64": ["metadat/no-intro/Nintendo - Nintendo 64.dat"], "GB": ["metadat/no-intro/Nintendo - Game Boy.dat"],
    "LYNX": ["metadat/no-intro/Atari - Lynx.dat", "metadat/headered/Atari - Lynx.dat"],
    "GG": ["metadat/no-intro/Sega - Game Gear.dat"], "GBC": ["metadat/no-intro/Nintendo - Game Boy Color.dat"],
    "NGP": ["metadat/no-intro/SNK - Neo Geo Pocket.dat"], "NGPC": ["metadat/no-intro/SNK - Neo Geo Pocket Color.dat"],
    "GBA": ["metadat/no-intro/Nintendo - Game Boy Advance.dat"],
    "ARCADE": ["metadat/mame/MAME.dat", "metadat/fbneo-split/FBNeo - Arcade Games.dat"],
}
COVER_ART_DATABASE_KEEP_SECONDS = 2592000.0
COVER_ART_CHECKSUM_MAX_BYTES = 67108864
COVER_ART_FETCH_TIMEOUT_SECONDS = 20.0
COVER_ART_SEARCH_RESULTS = 20
# VALUES CHANGE HERE (cover_art.py, owner 2026-12-12 "fine save at whatever size we need that will reduce the storage size": the longest side a cover is kept at in pixels (the largest it is drawn is about 760 px, the middle card of the carousel on a 4K screen); the JPEG quality a cover with no see-through part is kept at)
COVER_ART_MAX_PX = 1000
COVER_ART_JPEG_QUALITY = 92
# VALUES CHANGE HERE (cover_art.py, owner 2026-12-06: the fewest letters a search word needs to be found as part of a longer word, zeld in zelda)
COVER_ART_PART_WORD_MIN = 2
# VALUES CHANGE HERE (main script, F6 owner 2026-11-29: "for the mouse cursor", the owner's picture assets/images/controls/Glossy_Chrome_Cursor_Arrow.png: its height on screen in pixels; the pointer's tip is the picture's top left point; owner 2026-12-14: "make our mouse pointer and its double arrow divider drag icon, smaller by 20%", 40 -> 32)
MOUSE_CURSOR_HEIGHT_PX = 32
# VALUES CHANGE HERE (owner 2026-11-29: "sliders must work with the mouse: click and drag side to side, or hover and use the scroll wheel (scroll up = right, scroll down = left)": pixels the pointer moves side to side while the button is held for the slider under it to take one step, as one press of D or A)
MOUSE_SLIDER_DRAG_STEP_PX = 8
# VALUES CHANGE HERE (owner 2026-12-02: "if you click on the slider on either side of the slider circle, it will jump in the direction you click. and grab and slide needs to be a little smoother": pixels either side of a slider's knob (on the menu's own canvas, before it is scaled to the screen) where a press grabs the knob instead of jumping; the share of the slider's whole range one press beside the knob jumps toward the press (never past it); a slider with a bar follows the pointer while dragged, value for pixel, and MOUSE_SLIDER_DRAG_STEP_PX above is only for the Stick Deadzone rows, which have no bar to follow)
MOUSE_SLIDER_GRAB_PX = 14
MOUSE_SLIDER_JUMP_FRACTION = 0.1
# VALUES CHANGE HERE (owner 2026-12-02: "do logs so we can find out why": how many lines of what led to an update (the popup opening, each key and pointer move that reaches it, how it was answered) the app keeps and copies into logs/update_helper.log when an install starts)
UPDATE_TRAIL_MAX_LINES = 40
# VALUES CHANGE HERE (the buffer wheel, owner 2026-11-29: "this is for only if you lose your buffer, not between channels, this is in place of direct static fall back for catching up on buffer. it should spin until it catches up. if its not catching up, cant buffer, lost server, etc, then it falls back to static bc it errored out": the picture of the wheel (assets/images/controls), its height on screen, milliseconds each of its 12 bars stays lit in the theme's highlight colour as the light goes round, seconds the player may wait on the share with no new bytes coming before the buffer counts as failed, and seconds the wheel stays up after the player has its bytes again, while the player fills its own buffer and shows its next picture)
BUFFER_WHEEL_FILE = "Glossy_Chrome_Loading_Spinner.png"
BUFFER_WHEEL_HEIGHT_PX = 160
BUFFER_WHEEL_STEP_MS = 90
BUFFER_WHEEL_STUCK_SECONDS = 10.0
BUFFER_WHEEL_SETTLE_SECONDS = 5.0
# VALUES CHANGE HERE (the buffer wheel, owner 2026-12-22, send_logs74: "when it goes to the buffer symbol, i can hear static and see the error message, this doesnt happen until the rebuffer fails": a player that waited on the share for the file this many seconds ago or less still counts as catching up, so a picture that stops between two short waits gets the wheel, not Static)
BUFFER_WHEEL_RECENT_WAIT_SECONDS = 3.0
# VALUES CHANGE HERE (owner 2026-11-30: "play the music through VLC player": seconds a song VLC could not open is refused before VLC is asked to open it again, so a Visualizer that polls every frame does not reopen a dead song each frame)
MUSIC_PLAYER_RETRY_SECONDS = 5.0
# VALUES CHANGE HERE (owner 2026-11-30: milliseconds one VLC music call may take before it is logged as slow; the Visualizer and the guide call it from the screen thread)
MUSIC_PLAYER_SLOW_MS = 100.0
# VALUES CHANGE HERE (owner 2026-12-01, "yeah fix those other formats": the longest an .aac or .ogg song started muted is waited on to play before it is moved to the clock's place; past it, it plays from its first second)
MUSIC_SEEK_AFTER_OPEN_WAIT_SECONDS = 5.0
MENU_ARROW_BUTTON_GAP_PX = 8
MENU_ARROW_PICTURE_SHARE = 0.6
GAME_NAV_ARROW_DISABLED_ALPHA = 90
GAME_CONSOLE_ARROW_PAD_PX = 46
GAME_ROMLIST_BOTTOM_SPACE_PX = 90
# VALUES CHANGE HERE (game_deck.py, the Up / Down console arrows on the ROM list, owner 2026-12-04 "moved to the right side ... stay in the same spot of the image" and "bigger then the ones for the rom change": across and down the page as a share of its width and height (the background is stretched to the page, so the arrows keep their spot on it), each arrow's distance from that point and its long side as shares of the page height; always drawn bigger than GAME_NAV_ARROW_IMAGE_LONG_PX, the arrows that change games)
GAME_ROMLIST_CONSOLE_ARROW_X_SHARE = 0.90
GAME_ROMLIST_CONSOLE_ARROW_Y_SHARE = 0.55
GAME_ROMLIST_CONSOLE_ARROW_GAP_SHARE = 0.10
GAME_ROMLIST_CONSOLE_ARROW_SIZE_SHARE = 0.11
GAME_ROMLIST_LOGO_BOX_W_PX = 226
GAME_ROMLIST_LOGO_BOX_H_PX = 72
GAME_ROMLIST_LOGO_HEADER_TALLER = 1.35
GAME_ROMLIST_LOGO_TOP_PX = 20

# VALUES CHANGE HERE (game_deck.py, ROM archives: most entries read from one archive, largest single file taken out of it in bytes, highest compression ratio allowed (safety caps against broken or hostile archives))
GAME_ARCHIVE_MAX_ENTRIES = 20000
GAME_ARCHIVE_MAX_ENTRY_BYTES = 8 * 1024 ** 3
GAME_ARCHIVE_MAX_COMPRESSION_RATIO = 300
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-18 (a GameCube disc in a 7-Zip archive): seconds 7-Zip is given to unpack a game: at least this, and this much more for each gigabyte of the game)
GAME_ARCHIVE_EXTRACT_MIN_SECONDS = 60.0
GAME_ARCHIVE_EXTRACT_SECONDS_PER_GB = 120.0

# VALUES CHANGE HERE (game_deck.py, a game core that finishes loading after its loading screen gave up: seconds it is waited for so it can be unloaded, and seconds between checks)
GAME_LATE_CORE_LOAD_WAIT_SECONDS = 600
GAME_LATE_CORE_LOAD_POLL_SECONDS = 1.0

# VALUES CHANGE HERE (game_deck.py, game loading screen: how fast the bar fills toward 100 % in ms (bigger is slower) for a listed console and for every other one, ms it holds at 100 % before the game shows, and ms a core gets to draw its first picture before the load is given up, for a listed console and for every other one)
GAME_LOAD_BAR_TAU_MS = {"PSX": 9000}
GAME_LOAD_BAR_TAU_MS_DEFAULT = 1200
GAME_LOAD_HOLD_AT_100_MS = 350
GAME_FIRST_FRAME_GIVEUP_MS = {"PSX": 75000}
GAME_FIRST_FRAME_GIVEUP_MS_DEFAULT = 20000

# VALUES CHANGE HERE (game_deck.py, game picture and timing: share of the 4:3 area (GAME_HANDHELD_BEZEL_AREA_ASPECT, the biggest of that shape on the screen) a handheld bezel may fill, the rest a gap round every side; and most game frames run in one pass to catch up after a slow frame)
GAME_HANDHELD_BEZEL_FIT_MARGIN = 0.90
GAME_HANDHELD_BEZEL_AREA_ASPECT = 4.0 / 3.0
GAME_MAX_CATCHUP_FRAMES = 4

# VALUES CHANGE HERE (game_deck.py, game menus: most archives whose contents are remembered, ms between live rescans of the ROM folders, ms a console switch arrow flashes, seconds after one remap capture before the next is taken, and ms a message takes to fade out)
GAME_ARCHIVE_CACHE_MAX_ENTRIES = 5000
GAME_LIVE_RESCAN_INTERVAL_MS = 1500
GAME_CONSOLE_ARROW_FLASH_MS = 220
GAME_REMAP_CAPTURE_COOLDOWN_SECONDS = 0.30
GAME_MESSAGE_FADE_MS = 500

# VALUES CHANGE HERE (game_deck.py, controller mapping screen value boxes in pixels: width, extra height over the text, and gap from the button name)
GAME_MAP_VALUE_BOX_W_PX = 56
GAME_MAP_VALUE_BOX_PAD_PX = 6
GAME_MAP_VALUE_BOX_GAP_PX = 6

# VALUES CHANGE HERE (game_deck.py, DVD player in ms: how long the loading screen shows, how long a custom splash picture shows, longest a splash video plays, how long a disc image gets to open, the wait after a failed open before it is called failed, the wait before a menu change is believed, and how long an end state lasts before the player goes back to the list)
DVD_LOAD_SCREEN_MS = 1600
DVD_CUSTOM_SPLASH_MS = 3000
DVD_SPLASH_VIDEO_MAX_MS = 60000
DVD_ISO_OPEN_TIMEOUT_MS = 9000
DVD_ISO_OPEN_FAIL_GRACE_MS = 700
DVD_MENU_FLIP_DEBOUNCE_MS = 400
DVD_END_STATE_GRACE_MS = 2500
# VALUES CHANGE HERE (game_deck.py, media player: ms a plain video file may go without ever playing, after its splash, before the player gives up and returns to the list with a message; a disc image has its own limit above; owner 2026-11-06, Channel 03 audit)
MEDIA_PLAYER_OPEN_TIMEOUT_MS = 20000

# ============================================================================
# SECTION: Values read by the smaller scripts (visualizers.py, libretro_core.py, media_library.py, audio_analysis.py)
# ============================================================================

# VALUES CHANGE HERE (visualizers.py, real-music visualizers: seconds a level takes to rise toward a louder reading, and to fall toward a quieter one; beat glow fade seconds)
VIS_REACT_ATTACK_SECONDS = 0.035
VIS_REACT_RELEASE_SECONDS = 0.16
VIS_REACT_BEAT_FADE_SECONDS = 0.18

# VALUES CHANGE HERE (visualizers.py, the space left above the Equalizer Grid's tallest bar, in pixels)
VIS_EQ_TOP_MARGIN_PX = 10

# VALUES CHANGE HERE (visualizers.py, every style: how far the animation clock moves each frame, how fast the Lite (no real music) level follows the music, and how many particles (Particle Flow) and stars (Neon Starfield) there are)
VIS_FRAME_TIME_STEP = 0.04
VIS_LITE_LEVEL_SMOOTH = 0.15
VIS_PARTICLE_COUNT = 200
VIS_STAR_COUNT = 200

# VALUES CHANGE HERE (visualizers.py, Prism Shards: mirror slices, shards and turning speed; Liquid Chrome: balls, grid columns across the screen (more is sharper and slower to draw) and the balls' fastest drift per frame)
VIS_PRISM_SLICES = 8
VIS_PRISM_SHARDS = 22
VIS_PRISM_TURN_SPEED = 0.15
VIS_CHROME_BALLS = 7
VIS_CHROME_GRID_COLUMNS = 108
VIS_CHROME_BALL_SPEED = 1.6

# VALUES CHANGE HERE (visualizers.py, Pulse Rings: the most frames between rings in Lite, frames before a ring is sent anyway when real music has no beat, how fast a ring grows per frame and its widest line; Warp Tunnel: sides of each ring and rings in the tunnel)
VIS_PULSE_LITE_SLOWEST_FRAMES = 16
VIS_PULSE_REACTIVE_IDLE_FRAMES = 90
VIS_PULSE_RING_SPEED = 4.0
VIS_PULSE_RING_WIDTH = 10
VIS_TUNNEL_SIDES = 6
VIS_TUNNEL_RINGS = 16

# VALUES CHANGE HERE (visualizers.py, Glow Braid: points along each strand, strands in Lite and Standard and with the full spectrum in Performance, glow and bright line widths; Equalizer Grid: bars and the gap between dots in pixels; Lightning: how much a bolt and the sky flash fade per frame)
VIS_BRAID_POINTS = 220
VIS_BRAID_STRANDS = 3
VIS_BRAID_STRANDS_FULL = 6
VIS_BRAID_GLOW_WIDTH = 5
VIS_BRAID_LINE_WIDTH = 2
VIS_EQ_BARS = 24
VIS_EQ_DOT_GAP_PX = 3
VIS_LIGHTNING_FADE_PER_FRAME = 0.06
VIS_LIGHTNING_FLASH_FADE_PER_FRAME = 0.08

# VALUES CHANGE HERE (libretro_core.py, game audio in sample frames: frames sent to the mixer at a time, the queue it aims for, the most it may hold, the frames gathered before playback starts; the largest speed nudge that keeps the queue level (0.004 = 0.4 %); the game volume multiplier)
LIBRETRO_AUDIO_OUT_CHUNK = 1024
LIBRETRO_AUDIO_TARGET_OUT = 4096
LIBRETRO_AUDIO_MAX_OUT = 12288
LIBRETRO_AUDIO_PREBUFFER = 3072
LIBRETRO_AUDIO_DRC_RANGE = 0.004
LIBRETRO_AUDIO_LOUDNESS_GAIN = 0.45

# VALUES CHANGE HERE (libretro_core.py, game core: seconds between repeats of one throttled warning; the most audio frames one core call may hand over before it is refused as broken; the widest and tallest picture a core may send, in pixels; the default enlargement of the pixel-art scaler)
LIBRETRO_WARN_THROTTLE_SECONDS = 5.0
LIBRETRO_AUDIO_MAX_BATCH_FRAMES = 500_000
LIBRETRO_MAX_FRAME_DIM = 4096
LIBRETRO_PIXEL_ART_SCALE_FACTOR = 2

# VALUES CHANGE HERE (media_library.py, burned-in subtitle check: frame size read; where in the file the frames are taken (shares of the length) and the seconds used when the length is unknown; time limit per frame; the lower share of the picture searched and its left and right edges (the centre only, so a logo in a corner is not read as a caption); brightest and darkest levels that count as text and outline, outline reach in pixels; a text row's least text share and colour changes; a text band's least and most height, least width, centre range, least letter clusters, most fill and contrast; how far bands may move between frames; least frames with text, most bands per frame, frames that end the check early, and the share of frames that must agree; the least share of all frames that must show the text, how far a line's edges may differ and still be the same fixed graphic, and the most share of the agreeing frames that may show that same graphic)
BURNED_IN_FRAME_W = 960
BURNED_IN_FRAME_H = 540
# VALUES CHANGE HERE: a file at least this long (seconds) is scanned only between these fractions of its length, so the studio logo pages at the start and the credits at the end are never read; a shorter file (a commercial) is scanned end to end.
BURNED_IN_LONG_FILE_S = 600.0
BURNED_IN_LONG_START_FRAC = 0.12
BURNED_IN_LONG_END_FRAC = 0.86
BURNED_IN_SAMPLE_FRACTIONS = (0.06, 0.14, 0.22, 0.30, 0.38, 0.46, 0.54, 0.62, 0.70, 0.78, 0.86, 0.94)
BURNED_IN_FALLBACK_OFFSETS_S = (20.0, 60.0, 120.0, 180.0, 240.0, 300.0)
BURNED_IN_FRAME_TIMEOUT_S = 20.0
# VALUES CHANGE HERE (media_library.detect_burned_in_if_needed and file_profile.missing, owner 2026-12-24 send_logs86: six Supernatural files gave no frame to the burned-in check and were tried again every 8 minutes all day, which held the server scan at 961 of 967 and the caption improving behind it: how many times a file's burned-in check may answer "could not tell" before it is left for the caption scan to listen to)
BURNED_IN_UNSURE_TRIES_MAX = 3
BURNED_IN_REGION_TOP_FRAC = 0.55
BURNED_IN_REGION_LEFT_FRAC = 0.125
BURNED_IN_REGION_RIGHT_FRAC = 0.875
BURNED_IN_BRIGHT_MIN = 205
BURNED_IN_DARK_MAX = 75
BURNED_IN_OUTLINE_REACH_PX = 2
BURNED_IN_ROW_MIN_TEXT_FRAC = 0.025
BURNED_IN_ROW_MIN_TRANSITIONS = 10
BURNED_IN_BAND_MIN_H_FRAC = 0.018
BURNED_IN_BAND_MAX_H_FRAC = 0.06
BURNED_IN_BAND_MIN_WIDTH_FRAC = 0.12
BURNED_IN_BAND_CENTER_RANGE = (0.35, 0.65)
BURNED_IN_BAND_MIN_GLYPH_CLUSTERS = 6
BURNED_IN_BAND_MAX_FILL = 0.50
BURNED_IN_BAND_CONTRAST_RATIO = 4.0
BURNED_IN_POSITION_TOLERANCE_FRAC = 0.05
BURNED_IN_MIN_POSITIVE_FRAMES = 3
BURNED_IN_MAX_BANDS_PER_FRAME = 3
BURNED_IN_EARLY_STOP_FRAMES = 4
BURNED_IN_MIN_AGREEING_SHARE = 0.6
BURNED_IN_MIN_POSITIVE_SHARE = 0.25
BURNED_IN_STATIC_BAND_TOLERANCE_FRAC = 0.02
BURNED_IN_STATIC_BAND_MAX_SHARE = 0.7
BURNED_IN_REFERENCE_FRAME_H = 270
BURNED_IN_BAND_GAP_ROWS = 2
# VALUES CHANGE HERE: letters this big are a logo, not a subtitle: when any run of joined letters in a band is wider than this fraction of the search area's width, the band is skipped.
BURNED_IN_BAND_MAX_GLYPH_RUN_FRAC = 0.33
# VALUES CHANGE HERE: text that ends within this fraction of the search area's width from its side counts as running off that side (a word gap right at the edge must not make a cut-off line look like it stops short).
BURNED_IN_EDGE_MARGIN_FRAC = 0.02
# VALUES CHANGE HERE: a caption symbol (a music note) is one small bright shape, caption-sized, alone and centred: at most this fraction of the picture's width, between these width-to-height ratios, filling this share of its box, at least this share of the picture's area in bright pixels, and with its middle within this distance of the picture's middle (fractions of the picture's width).
BURNED_IN_SYMBOL_MAX_WIDTH_FRAC = 0.10
BURNED_IN_SYMBOL_ASPECT = (0.3, 1.0)
BURNED_IN_SYMBOL_FILL = (0.1, 0.65)
BURNED_IN_SYMBOL_MIN_AREA_FRAC = 0.0002
BURNED_IN_SYMBOL_CENTRE_TOLERANCE = 0.08
# VALUES CHANGE HERE: shapes closer together than this fraction of the picture's width are one shape; other bright specks in the search area may add up to at most this many times the symbol's own bright pixels.
BURNED_IN_SYMBOL_JOIN_FRAC = 0.02
BURNED_IN_SYMBOL_OTHERS_RATIO = 2.0
# VALUES CHANGE HERE: a subtitle's lowest band ends at least this far down the picture (a fraction of its height); a band that ends higher is a title card or a caption of the scene.
BURNED_IN_BAND_MIN_BOTTOM_FRAC = 0.76
# VALUES CHANGE HERE: a row whose brightest pixel is at or under this is a black bar; bars shorter than the first fraction are ignored, and when the bars would take more than the second fraction of the frame (a black scene) they are ignored too.
BURNED_IN_BAR_ROW_MAX = 28
BURNED_IN_BAR_MIN_FRAC = 0.03
BURNED_IN_BAR_MAX_TOTAL_FRAC = 0.45
# VALUES CHANGE HERE: a picture that is almost all black (its middle brightness at or under the first number and at least the second fraction of it dark) is a title card or a logo page on black, not a scene with subtitles.
BURNED_IN_BLACK_CARD_MEDIAN = 3
BURNED_IN_BLACK_CARD_DARK_FRAC = 0.8

# VALUES CHANGE HERE (audio_analysis.py, music analysis (raise ANALYSIS_VERSION in audio_analysis.py after changing any number here so cached tracks are rebuilt): sample rate, frames per second, FFT size, spectrum bands and their lowest and highest Hz, top of the low and mid bands in Hz, most seconds analysed, frames per chunk, beat flux bands, frames between beats, beat peak radius in frames)
AUDIO_ANALYSIS_SAMPLE_RATE = 22050
AUDIO_ANALYSIS_FPS = 25
AUDIO_ANALYSIS_FFT_SIZE = 2048
AUDIO_ANALYSIS_SPECTRUM_BINS = 24
AUDIO_ANALYSIS_SPECTRUM_LOW_HZ = 40.0
AUDIO_ANALYSIS_SPECTRUM_HIGH_HZ = 10000.0
AUDIO_ANALYSIS_BAND_LOW_TOP_HZ = 250.0
AUDIO_ANALYSIS_BAND_MID_TOP_HZ = 2500.0
AUDIO_ANALYSIS_MAX_ANALYZED_SECONDS = 1500
AUDIO_ANALYSIS_CHUNK_FRAMES = 1000
AUDIO_ANALYSIS_BEAT_FLUX_BANDS = 16
AUDIO_ANALYSIS_BEAT_REFRACTORY_FRAMES = 5
AUDIO_ANALYSIS_BEAT_PEAK_RADIUS_FRAMES = 2

# VALUES CHANGE HERE (audio_analysis.py, how the music numbers are scaled and beats are picked (raise ANALYSIS_VERSION in audio_analysis.py after changing any number here so cached tracks are rebuilt): the quiet and loud percentiles each band is stretched between and the smallest span in dB; the curve on the spectrum and the 3 bands and on the overall level; a beat must rise this many spreads plus this floor above the local average, its strength is scaled by this share of the given percentile of all rises, and a beat is never weaker than the minimum strength)
AUDIO_ANALYSIS_NORMALISE_FLOOR_PERCENTILE = 5
AUDIO_ANALYSIS_NORMALISE_CEILING_PERCENTILE = 98
AUDIO_ANALYSIS_NORMALISE_MIN_SPAN_DB = 6.0
AUDIO_ANALYSIS_SPECTRUM_GAMMA = 1.3
AUDIO_ANALYSIS_LEVEL_GAMMA = 1.2
AUDIO_ANALYSIS_BEAT_THRESHOLD_SPREAD = 1.0
AUDIO_ANALYSIS_BEAT_THRESHOLD_FLOOR = 0.004
AUDIO_ANALYSIS_BEAT_SCALE_PERCENTILE = 95
AUDIO_ANALYSIS_BEAT_SCALE_SHARE = 0.5
AUDIO_ANALYSIS_BEAT_MIN_STRENGTH = 0.3

# VALUES CHANGE HERE (audio_analysis.py, analysis housekeeping: decode time limit and seconds before a failed track is tried again; tracks kept in memory, tracks waiting at most, most cache files, seconds an idle analysis thread waits for work before it stops)
AUDIO_ANALYSIS_DECODE_TIMEOUT_SECONDS = 240
AUDIO_ANALYSIS_FAILED_RETRY_SECONDS = 600
AUDIO_ANALYSIS_MEMORY_TRACKS = 4
AUDIO_ANALYSIS_MAX_QUEUED_TRACKS = 3
AUDIO_ANALYSIS_MAX_CACHE_FILES = 400
AUDIO_ANALYSIS_WORKER_IDLE_SECONDS = 30.0

# ============================================================================
# SECTION: Mode table
# ============================================================================

# VALUES CHANGE HERE (locked_config_keys = settings greyed out and switched off in that mode; menu_fps = menu/list frame-rate cap, 0 = none)
MODE_TABLE = {
    "lite": {
        "label": "Lite",
        "active": True,
        "locked_config_keys": ("warp_screen_enabled", "fake_43_scanlines_enabled"),
        "menu_fps": 30.0,
        "extra_rules": None,
    },
    "standard": {
        "label": "Standard",
        "active": True,
        "locked_config_keys": (),
        "menu_fps": 0.0,
        "extra_rules": None,
    },
    "performance": {
        "label": "Performance",
        "active": True,
        "locked_config_keys": (),
        "menu_fps": 0.0,
        # WARNING: COMING SOON - Performance rules go here (what to boost)
        "extra_rules": None,
    },
}


def normalize_mode(value):
    text = str(value or "").strip().lower()
    if text in MODE_TABLE and MODE_TABLE[text]["active"]:
        return text
    return ACTIVE_MODE_DEFAULT


def feature_locked(config_key, mode=None):
    """True when `config_key` is greyed out and switched off by the given (default: current) mode."""
    # WARNING: owner 2026-11-24: the Captions switches are never greyed out by memory, a crash or speed; only live captioning stops (live_captions_blocked), and caption files and saved captions still show.
    return config_key in MODE_TABLE[_resolve_mode(mode)].get("locked_config_keys", ())


def menu_fps(mode=None):
    """Frame-rate cap for menus and list screens in the given (default: current) mode; 0 means no cap."""
    return float(MODE_TABLE[_resolve_mode(mode)].get("menu_fps", 0.0) or 0.0)


def _resolve_mode(mode):
    text = str(mode or "").strip().lower()
    if text in MODE_TABLE:
        return text
    return _state["mode"]


# ============================================================================
# SECTION: Machine profile
# ============================================================================


@dataclass
class MachineProfile:
    physical_cores: int = 1
    efficiency_cores: int = 0
    logical_cores: int = 1
    effective_physical: int = 1
    ram_total_gb: float = 0.0
    ram_avail_gb: float = 0.0
    cpu_source: str = "estimate"
    hybrid: bool = False
    gpu_tier: str = "pending"
    gpu_names: tuple = field(default_factory=tuple)
    tier: str = "LOW"
    cpu_name: str = ""
    cpu_class: str = ""
    frame_budget_ms: float = 1000.0 / TARGET_FPS


class _GroupAffinity(ctypes.Structure):
    _fields_ = [("Mask", ctypes.c_size_t), ("Group", ctypes.c_ushort), ("Reserved", ctypes.c_ushort * 3)]


class _ProcessorRelationship(ctypes.Structure):
    _fields_ = [("Flags", ctypes.c_ubyte), ("EfficiencyClass", ctypes.c_ubyte),
                ("Reserved", ctypes.c_ubyte * 20), ("GroupCount", ctypes.c_ushort),
                ("GroupMask", _GroupAffinity * 1)]


class _LogicalProcessorInfoEx(ctypes.Structure):
    _fields_ = [("Relationship", ctypes.c_ulong), ("Size", ctypes.c_ulong),
                ("Processor", _ProcessorRelationship)]


_RELATION_PROCESSOR_CORE = 0
_ERROR_INSUFFICIENT_BUFFER = 122


def _parse_core_records(buf, length):
    """Return a list of (efficiency_class, logical_processors) for each physical core in the buffer."""
    cores = []
    offset = 0
    mask_off = _LogicalProcessorInfoEx.Processor.offset + _ProcessorRelationship.GroupMask.offset
    mask_size = ctypes.sizeof(_GroupAffinity)
    header = _LogicalProcessorInfoEx.Processor.offset
    while offset + header <= length:
        rec = _LogicalProcessorInfoEx.from_buffer(buf, offset) if offset + ctypes.sizeof(_LogicalProcessorInfoEx) <= len(buf) else None
        if rec is None:
            break
        size = int(rec.Size)
        if size <= 0 or offset + size > length:
            break
        if rec.Relationship == _RELATION_PROCESSOR_CORE:
            logical = 0
            for i in range(int(rec.Processor.GroupCount)):
                at = offset + mask_off + i * mask_size
                if at + mask_size > offset + size:
                    break
                logical += bin(_GroupAffinity.from_buffer(buf, at).Mask).count("1")
            cores.append((int(rec.Processor.EfficiencyClass), logical))
        offset += size
    return cores


def _read_cpu_winapi():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = kernel32.GetLogicalProcessorInformationEx
    fn.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    fn.restype = ctypes.c_int
    length = ctypes.c_ulong(0)
    fn(_RELATION_PROCESSOR_CORE, None, ctypes.byref(length))
    if ctypes.get_last_error() != _ERROR_INSUFFICIENT_BUFFER or length.value == 0:
        return None
    buf = ctypes.create_string_buffer(length.value + ctypes.sizeof(_LogicalProcessorInfoEx))
    if not fn(_RELATION_PROCESSOR_CORE, buf, ctypes.byref(length)):
        return None
    return _parse_core_records(buf, length.value)


def _summarize_cores(cores):
    if not cores:
        return None
    top = max(cls for cls, _ in cores)
    efficiency = sum(1 for cls, _ in cores if cls < top)
    logical = sum(n for _, n in cores)
    if logical <= 0 or len(cores) > logical:
        return None
    return len(cores), efficiency, logical


def _read_cpu_counts():
    logical_os = os.cpu_count() or 1
    if os.name == "nt":
        try:
            summary = _summarize_cores(_read_cpu_winapi())
            if summary is not None:
                physical, efficiency, logical = summary
                return physical, efficiency, max(logical, 1), "winapi"
        except Exception as err:
            log.warning("[GOVERNOR] core count API failed, estimating: %s", err)
    return max(1, logical_os // 2), 0, logical_os, "estimate"


def read_process_memory_mb():
    """Returns (working set MB, private MB) of this program for the log lines around the caption model; (0.0, 0.0) when it cannot be read."""
    try:
        if os.name == "nt":
            class _Counters(ctypes.Structure):
                _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                            ("PrivateUsage", ctypes.c_size_t)]
            counters = _Counters()
            counters.cb = ctypes.sizeof(_Counters)
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return counters.WorkingSetSize / 1024 ** 2, counters.PrivateUsage / 1024 ** 2
        else:
            with open("/proc/self/status", "r", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("VmRSS:"):
                        value = int(line.split()[1]) / 1024.0
                        return value, value
    except Exception as _swallowed_error:
        _log_swallowed("read_process_memory_mb: reading this program's memory", _swallowed_error)
    return 0.0, 0.0


def read_commit_gb():
    """Returns the room left before Windows can hand out no more memory (the commit limit less what is promised), in GB; 0.0 when it cannot be read or this is not Windows."""
    if os.name != "nt":
        return 0.0
    try:
        class _MemStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
        status = _MemStatus()
        status.dwLength = ctypes.sizeof(_MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.ullAvailPageFile / 1024 ** 3
    except Exception as _swallowed_error:
        _log_swallowed("read_commit_gb: GlobalMemoryStatusEx", _swallowed_error)
    return 0.0


def _read_ram_gb():
    if os.name == "nt":
        try:
            class _MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            status = _MemStatus()
            status.dwLength = ctypes.sizeof(_MemStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.ullTotalPhys / 1024 ** 3, status.ullAvailPhys / 1024 ** 3
        except Exception as _swallowed_error:
            _log_swallowed("_read_ram_gb: class _MemStatus(ctypes.Structure): _fields_ = [('dwLength',", _swallowed_error)
    else:
        try:
            page = os.sysconf("SC_PAGE_SIZE")
            return (os.sysconf("SC_PHYS_PAGES") * page / 1024 ** 3,
                    os.sysconf("SC_AVPHYS_PAGES") * page / 1024 ** 3)
        except Exception as _swallowed_error:
            _log_swallowed("_read_ram_gb: page = os.sysconf('SC_PAGE_SIZE')", _swallowed_error)
    return 0.0, 0.0


def strong_ram_enough(ram_total_gb):
    """True when the PC has the memory a STRONG PC needs; memory that could not be read never holds a PC back."""
    return ram_total_gb <= 0.0 or ram_total_gb >= TIER_STRONG_MIN_RAM_GB


def classify_tier(effective_physical, logical, ram_total_gb, cpu_class=None):
    """One tier label (WEAK / LOW / REFERENCE / STRONG) from the boot scan's CPU class plus cores, threads and RAM."""
    ram_known = ram_total_gb > 0.0
    if (effective_physical <= TIER_WEAK_MAX_PHYSICAL or logical <= TIER_WEAK_MAX_LOGICAL
            or (ram_known and ram_total_gb < TIER_WEAK_MIN_RAM_GB)):
        return "WEAK"
    low_min, reference_min, strong_min = TIER_MIN_EFFECTIVE_BY_CLASS.get(
        cpu_class or BOOT_SCAN_FALLBACK_CLASS, TIER_MIN_EFFECTIVE_BY_CLASS[BOOT_SCAN_FALLBACK_CLASS])
    if strong_min is not None and effective_physical >= strong_min and strong_ram_enough(ram_total_gb):
        return "STRONG"
    if reference_min is not None and effective_physical >= reference_min:
        return "REFERENCE"
    if low_min is not None and effective_physical >= low_min:
        return "LOW"
    return "WEAK"


def build_profile(physical, efficiency, logical, ram_total_gb, ram_avail_gb, cpu_source="winapi", cpu_name=None):
    performance = max(physical - efficiency, 0)
    effective = max(1, int(performance + efficiency * EFFICIENCY_CORE_WEIGHT))
    cpu_name = _read_cpu_name() if cpu_name is None else cpu_name
    rating = rate_cpu(cpu_name, physical, ram_total_gb)
    return MachineProfile(
        physical_cores=physical, efficiency_cores=efficiency, logical_cores=logical,
        effective_physical=effective, ram_total_gb=ram_total_gb, ram_avail_gb=ram_avail_gb,
        cpu_source=cpu_source, hybrid=efficiency > 0, cpu_name=cpu_name, cpu_class=rating["class"],
        tier=classify_tier(effective, logical, ram_total_gb, rating["class"]))


# ============================================================================
# SECTION: Core budget, ceilings and admission
# ============================================================================


_shell = {"active": False}


def set_shell_mode(active):
    """Tells the governor whether this program is running as the Windows shell (--as-shell). Call it once at startup, before start()."""
    _shell["active"] = bool(active)
    log.info("[GOVERNOR] shell mode %s", "ON: Standard and Performance may use more cores and threads" if _shell["active"] else "off")
    return _shell["active"]


def is_shell_mode():
    return _shell["active"]


def _shell_boost(mode, profile=None):
    """True when shell mode's extra headroom applies: shell mode is on, the mode is Standard or Performance, and the PC is not WEAK."""
    if not _shell["active"] or mode not in SHELL_HEADROOM_MIN_THREADS:
        return False
    profile = profile or get_profile()
    return profile.tier != "WEAK"


def _performance_reserve_cores(effective_physical, shell=False):
    if shell:
        return max(SHELL_PERFORMANCE_RESERVE_MIN_CORES, int(-(-effective_physical * SHELL_PERFORMANCE_RESERVE_FRACTION // 1)))
    return max(PERFORMANCE_RESERVE_MIN_CORES, int(-(-effective_physical * PERFORMANCE_RESERVE_FRACTION // 1)))


def affordable_threads(profile=None, mode=None):
    """Threads the app may use in the given (default: current) mode, leaving headroom for the user's other programs."""
    profile = profile or get_profile()
    mode = _resolve_mode(mode)
    logical = max(1, int(profile.logical_cores))
    if _shell_boost(mode, profile):
        reserve = max(SHELL_HEADROOM_MIN_THREADS[mode], int(-(-logical * SHELL_HEADROOM_FRACTION[mode] // 1)))
    elif profile.tier == "WEAK":
        reserve = WEAK_HEADROOM_THREADS
    else:
        reserve = max(HEADROOM_MIN_THREADS[mode], int(-(-logical * HEADROOM_FRACTION[mode] // 1)))
    return max(AFFORDABLE_THREADS_FLOOR, logical - reserve)


def core_budget(profile, mode=None):
    mode = _limit_mode("scan", _resolve_mode(mode))
    if profile.tier == "WEAK":
        return max(CORE_BUDGET_MIN, float(profile.effective_physical - WEAK_HEADROOM_THREADS))
    if profile.tier == "STRONG":
        base = STRONG_BUDGET_HIGH if profile.effective_physical >= STRONG_HIGH_AT_PHYSICAL else CORE_BUDGET_BY_TIER["STRONG"]
    else:
        base = CORE_BUDGET_BY_TIER[profile.tier]
    shell = _shell_boost(mode, profile)
    reserved = SHELL_CORE_BUDGET_RESERVED_CORES if shell else CORE_BUDGET_RESERVED_CORES
    if shell:
        base += SHELL_CORE_BUDGET_BONUS
    budget = min(base, max(CORE_BUDGET_MIN, float(profile.effective_physical - reserved)))
    budget *= MODE_BUDGET_MULTIPLIER[mode]
    if mode == "performance":
        budget = min(budget, float(profile.effective_physical - _performance_reserve_cores(profile.effective_physical, shell)))
    return max(CORE_BUDGET_MIN, budget)


def whisper_threads(profile, mode=None):
    mode = _limit_mode("caption", _resolve_mode(mode))
    p = profile.effective_physical
    shell = _shell_boost(mode, profile)
    if mode == "lite":
        return WHISPER_THREADS_LITE
    if shell:
        shell_standard = min(SHELL_WHISPER_THREADS_STANDARD_MAX, affordable_threads(profile, mode),
                             max(WHISPER_THREADS_STANDARD_MIN, p // SHELL_WHISPER_THREADS_STANDARD_DIVISOR))
    if mode == "performance":
        value = min(WHISPER_THREADS_PERFORMANCE_MAX, affordable_threads(profile, mode),
                    max(WHISPER_THREADS_PERFORMANCE_MIN, p - _performance_reserve_cores(p, shell)))
        # WARNING: in shell mode Performance must never end up below Standard.
        return max(value, shell_standard) if shell else value
    if shell:
        return shell_standard
    return min(WHISPER_THREADS_STANDARD_MAX,
               max(WHISPER_THREADS_STANDARD_MIN, p // WHISPER_THREADS_STANDARD_DIVISOR))


def caption_cadence(mode=None):
    """First-scan chunk sizes for live captions in the given (default: current) mode, limited by what this PC can do."""
    return dict(CAPTION_CADENCE[_limit_mode("caption", _resolve_mode(mode))])


def cv2_threads(profile=None, mode=None):
    """OpenCV thread count for the given (default: current) mode."""
    return affordable_threads(profile, mode)


def apply_cv2_threads(mode=None):
    """Sets OpenCV's process-wide thread count; returns the count applied, or None when OpenCV is not available."""
    try:
        import cv2
        count = int(cv2_threads(None, mode))
        cv2.setNumThreads(count)
        return count
    except Exception as _swallowed_error:
        _log_swallowed("apply_cv2_threads: import cv2", _swallowed_error)
        return None


# VALUES CHANGE HERE (owner 2026-11-28, Background Scans: a PC that starts for the first time with fewer threads than this, or a DDR3-era chip (Intel up to this generation, Celeron, Pentium and Atom, AMD FX, Athlon, Phenom and A-series) with fewer physical cores than this, or less memory than this many GB, starts with every Background Scans switch off; the viewer may turn them on later)
WEAK_PC_SCANS_MIN_THREADS = 4
WEAK_PC_SCANS_MIN_DDR3_CORES = 4
WEAK_PC_SCANS_DDR3_INTEL_LAST_GEN = 5
WEAK_PC_SCANS_MIN_RAM_GB = 4.0


def weak_pc_starts_scans_off(profile=None):
    """True when this PC is under the floor for background scans (WEAK_PC_SCANS_*), so its Background Scans switches start off; (answer, why)."""
    profile = profile or get_profile()
    vendor, generation, _label, _note = parse_cpu_class(getattr(profile, "cpu_name", ""))
    ddr3_era = (vendor == "intel" and generation <= WEAK_PC_SCANS_DDR3_INTEL_LAST_GEN) or (vendor == "amd" and generation == 0)
    if profile.logical_cores < WEAK_PC_SCANS_MIN_THREADS:
        return True, "%d threads" % profile.logical_cores
    if ddr3_era and profile.physical_cores < WEAK_PC_SCANS_MIN_DDR3_CORES:
        return True, "a DDR3-era chip with %d cores" % profile.physical_cores
    if 0.0 < profile.ram_total_gb < WEAK_PC_SCANS_MIN_RAM_GB:
        return True, "%.1f GB of memory" % profile.ram_total_gb
    return False, ""


def vlc_scaler(mode=None):
    """VLC's picture scaler (--swscale-mode) for the given (default: current) mode."""
    return int(VLC_SCALER_BY_MODE.get(_resolve_mode(mode), 2))


def vlc_decoder_threads(profile=None):
    """Video decoder thread count for the VLC engine, chosen from the PC's effective physical cores."""
    profile = profile or get_profile()
    value = int(profile.effective_physical) - VLC_AVCODEC_THREADS_RESERVED_CORES
    value = max(VLC_AVCODEC_THREADS_MIN, min(VLC_AVCODEC_THREADS_MAX, value))
    if _shell_boost(_state["mode"], profile):
        value += SHELL_VLC_AVCODEC_THREAD_BONUS
    return value


# VALUES CHANGE HERE (which measured scan kind limits each lane: the sound scans follow the sound test, the picture scans the picture test)
SCAN_LANE_KIND = {"loudness_and_bake": "audio", "music_loudness": "audio", "probe_and_duration": "video", "cropdetect_threads": "video"}
_measured_capacity = {}


def set_measured_capacity(workers_by_kind):
    """Replaces the measured scan capacity ({"audio": n, "video": n}) the lane ceilings are held to."""
    _measured_capacity.clear()
    _measured_capacity.update({str(k): int(v) for k, v in (workers_by_kind or {}).items() if v})


def lane_ceiling(lane, mode=None):
    mode = _limit_mode("caption" if lane == "whisper_slots" else "scan", _resolve_mode(mode))
    value = CEILINGS[lane][mode]
    if value is None:
        value = CEILINGS["loudness_and_bake"][mode]
        lane = "loudness_and_bake"
    profile = get_profile()
    shell = _shell_boost(mode, profile)
    if mode == "performance":
        if profile.tier == "STRONG":
            value += PERFORMANCE_STRONG_LANE_BONUS.get(lane, 0)
    if shell:
        value += SHELL_LANE_BONUS.get(lane, 0)
    if mode == "performance" or shell:
        value = min(value, affordable_threads(profile, mode))
    # WARNING: owner 2026-11-17: a measured scan capacity only ever lowers a lane, so a slow PC stops asking for more scans than it can run, and a fast PC keeps the limits above.
    _measured = _measured_capacity.get(SCAN_LANE_KIND.get(lane, ""))
    if _measured:
        value = min(value, _measured)
    return max(1, value)


def effective_factor(level, profile, mode=None):
    mode = _resolve_mode(mode)
    level = max(0, min(MAX_LEVEL, int(level)))
    return min(LEVEL_FACTOR[level], MODE_FACTOR_CAP[mode], TIER_FACTOR_CAP[profile.tier])


def quiet_lane_bonus(lane, level=0):
    """Extra jobs a lane may run while the PC is quiet at load level 0, else 0."""
    # WARNING: the bonus is read when a job is admitted, so a job already running is never stopped; the quiet test (SCAN_QUIET_MAX_SYSTEM_CPU_PCT for SCAN_QUIET_AFTER_SECONDS) is what keeps the extra job from adding to a busy PC.
    bonus = QUIET_LANE_BONUS.get(lane, 0)
    if bonus <= 0 or int(level) != 0:
        return 0
    return bonus if pc_is_quiet() else 0


def lane_slots(lane, level, profile, mode=None):
    factor = effective_factor(level, profile, mode)
    if factor <= 0.0:
        return 0
    return max(1, int(lane_ceiling(lane, mode) * factor)) + quiet_lane_bonus(lane, level)


def duration_workers(playing=False, mode=None):
    """Returns how many duration probe threads one batch may run: the probe lane's slots at the current load level, divided while a video plays, never below 1."""
    level = current_level() if enforcing() else 0
    slots = lane_slots("probe_and_duration", level, get_profile(), mode)
    if playing:
        slots //= DURATION_WORKERS_WHILE_PLAYING_DIVISOR
    return max(1, slots)


def loudness_dispatch_workers(spare=False, cap=None, mode=None):
    """Returns how many loudness probes one round may run: the base or spare count, held to the loudness lane's ceiling and to cap when given, never below 1."""
    value = LOUDNESS_DISPATCH_WORKERS_SPARE if spare else LOUDNESS_DISPATCH_WORKERS_BASE
    bonus = quiet_lane_bonus("loudness_and_bake", current_level() if enforcing() else 0)
    value = min(value + bonus, lane_ceiling("loudness_and_bake", mode) + bonus)
    if cap is not None:
        value = min(value, int(cap))
    return max(1, value)


def quiet_seconds(now=None):
    """Seconds the PC has been quiet (load level 0, low CPU use, light frames), 0 when it is busy or the governor is not enforcing."""
    throttle = _gate_state["throttle"]
    if throttle is None or not enforcing():
        return 0.0
    return throttle.quiet_seconds(now)


def pc_is_quiet(now=None):
    """True when the PC has been quiet for SCAN_QUIET_AFTER_SECONDS, so the scans may speed up."""
    return quiet_seconds(now) >= SCAN_QUIET_AFTER_SECONDS


_scan_turns = {}
_scan_turns_lock = threading.Lock()


def scan_report_head(kind, rank, now=None):
    """Records how urgent a scan's next file is, as (scan class, tier), or None when the scan has nothing waiting."""
    now = time.monotonic() if now is None else now
    with _scan_turns_lock:
        entry = _scan_turns.setdefault(kind, {"rank": None, "reported": now, "progress": now})
        if rank is not None and entry["rank"] is None:
            entry["progress"] = now
        entry["rank"] = None if rank is None else tuple(rank)
        entry["reported"] = now


def scan_note_progress(kind, now=None):
    """Records that a scan finished a file."""
    now = time.monotonic() if now is None else now
    with _scan_turns_lock:
        _scan_turns.setdefault(kind, {"rank": None, "reported": now, "progress": now})["progress"] = now


def _scan_more_urgent(kind, rank, now):
    """The other scans whose next file is in a more urgent scan class than rank and that are still reporting and finishing files."""
    if rank is None:
        return []
    out = []
    with _scan_turns_lock:
        for other, entry in _scan_turns.items():
            if other == kind or entry["rank"] is None:
                continue
            if now - entry["reported"] > SCAN_TURN_STALE_SECONDS or now - entry["progress"] > SCAN_TURN_STUCK_SECONDS:
                continue
            if entry["rank"][0] < rank[0]:
                out.append(other)
    return out


def scan_is_most_urgent(kind, now=None):
    """True when this scan's next file is at least as urgent as every other scan's, so it may use the scan threads the others are leaving."""
    now = time.monotonic() if now is None else now
    with _scan_turns_lock:
        mine = _scan_turns.get(kind, {}).get("rank")
    return mine is not None and not _scan_more_urgent(kind, mine, now) and not any(
        e["rank"] is not None and e["rank"][0] == mine[0] and other != kind and now - e["reported"] <= SCAN_TURN_STALE_SECONDS
        for other, e in list(_scan_turns.items()))


_game_state = {"active": False, "ticks": collections.deque(), "behind_since": None, "steady_since": None}
_game_lock = threading.Lock()


def set_game_active(active):
    """Tells the governor whether a game core is running (loaded and not paused)."""
    with _game_lock:
        if bool(active) != _game_state["active"]:
            _game_state["active"] = bool(active)
            _game_state["ticks"].clear()
            _game_state["behind_since"] = None
            _game_state["steady_since"] = None
    _tune_news(blocking=False)


def game_active():
    return _game_state["active"]


def note_game_tick(caught_up, now=None):
    """Records one drawn game frame and whether the core had to run extra frames to catch up."""
    now = time.monotonic() if now is None else now
    with _game_lock:
        ticks = _game_state["ticks"]
        ticks.append((now, bool(caught_up)))
        while ticks and now - ticks[0][0] > GAME_BEHIND_WINDOW_SECONDS:
            ticks.popleft()
        behind = len(ticks) >= 10 and sum(1 for _t, c in ticks if c) > GAME_BEHIND_CATCHUP_SHARE * len(ticks)
        if behind:
            if _game_state["behind_since"] is None:
                _game_state["behind_since"] = now
                log.info("[GOVERNOR] the game is falling behind: background scans wait until it is steady for %.0fs", GAME_STEADY_SECONDS)
            _game_state["steady_since"] = None
        elif _game_state["behind_since"] is not None:
            if _game_state["steady_since"] is None:
                _game_state["steady_since"] = now
            elif now - _game_state["steady_since"] >= GAME_STEADY_SECONDS:
                _game_state["behind_since"] = None
                _game_state["steady_since"] = None
                log.info("[GOVERNOR] the game is steady again: background scans continue at the game pace")


def game_needs_all(now=None):
    """True while a game is running and falling behind (or has not yet been steady for GAME_STEADY_SECONDS since)."""
    with _game_lock:
        return _game_state["active"] and _game_state["behind_since"] is not None


def ffmpeg_scans_running():
    """How many ffmpeg scans are running right now, priority work included."""
    with _activity._lock:
        return sum(_activity._inflight.get(lane, 0) for lane in FFMPEG_SCAN_LANES)


def scan_threads(profile=None, mode=None):
    """How many of the scans (duration, picture box, loudness, visualizer music) may work on a not-airing-now file at the same time on this PC, in this mode, at this load level; 1 means they share one thread."""
    profile = profile or get_profile()
    count = int(core_budget(profile, mode) // max(0.1, SCAN_THREADS_CORES_PER_THREAD))
    count = min(count, affordable_threads(profile, mode), SCAN_THREADS_MAX)
    level = current_level() if enforcing() else 0
    if profile.tier == "WEAK":
        # WARNING: a weak PC uses the cores the boot scan found free (owner 2026-11-04: "if those cores are sitting unused, use them"); only the load level narrows them, not the weak and Lite caps, so it runs on every free core while the picture keeps up and drops to one as soon as it does not.
        count = int(count * LEVEL_FACTOR[max(0, min(MAX_LEVEL, int(level)))])
    else:
        count = int(count * effective_factor(level, profile, mode))
    if game_active():
        count = min(count, GAME_SCAN_THREADS)
    return max(1, count)


# VALUES CHANGE HERE (owner 2026-11-28, plan step C1: "live buffer, next buffer, captions for what's on now, lengths needed soon, picture box, loudness, captions ahead, music, visualizer analysis"; within one scan class (airing now, commercials, the next shows, the deeper lineup) the scans take the PC's scan places in this order (the buffers come first through the share's turns and the captions through the juggle); a kind not listed goes last)
SCAN_KIND_ORDER = ("duration", "pending", "commercial_check", "picture_box", "loudness", "captions", "music")


# VALUES CHANGE HERE (owner 2026-11-28, plan step C2: "pace each scan to its deadline; a 45-minute show starting in 20 minutes only needs a slow loudness scan, not full speed": after a file that is not airing now, on a PC that is not quiet, a scan rests as long as every one of its next SCAN_DEADLINE_LOOKAHEAD_FILES files still finishes before it airs (each counted at SCAN_DEADLINE_SAFETY times the scan's own measured seconds per file, SCAN_COST_START_SECONDS until it has measured one, smoothed by SCAN_COST_SMOOTHING), at most SCAN_DEADLINE_MAX_REST_SECONDS; a file not planned in the HUB's rows sets no deadline)
SCAN_DEADLINE_LOOKAHEAD_FILES = 24
SCAN_DEADLINE_SAFETY = 2.0
SCAN_DEADLINE_MAX_REST_SECONDS = 20.0
SCAN_COST_START_SECONDS = {"duration": 2.0, "picture_box": 8.0, "loudness": 60.0, "captions": 10.0, "music": 20.0}
SCAN_COST_SMOOTHING = 0.3
# VALUES CHANGE HERE (plan step C2: the HUB is asked when the coming files air at most once per this many seconds for the same files)
SCAN_DEADLINE_LOOKUP_SECONDS = 30.0

_scan_cost = {}
_scan_cost_lock = threading.Lock()


def note_scan_seconds(kind, seconds):
    """A scan finished one file in this many seconds; kept as the scan's smoothed seconds per file."""
    try:
        seconds = float(seconds)
    except (TypeError, ValueError) as bad_seconds:
        _log_swallowed("note_scan_seconds: a scan's time per file that is not a number", bad_seconds)
        return
    if seconds <= 0:
        return
    with _scan_cost_lock:
        held = _scan_cost.get(kind)
        _scan_cost[kind] = seconds if held is None else held + SCAN_COST_SMOOTHING * (seconds - held)


def scan_cost_seconds(kind):
    """The scan's smoothed seconds per file on this PC (SCAN_COST_START_SECONDS until it has measured one)."""
    with _scan_cost_lock:
        held = _scan_cost.get(kind)
    return float(held) if held is not None else float(SCAN_COST_START_SECONDS.get(kind, 10.0))


def deadline_rest_seconds(kind, seconds_until_needed):
    """Seconds a scan may rest before its next file so that every coming file (seconds_until_needed, in queue order; None for a file planned nowhere) still finishes before it airs: the least of (time until the file is needed less the work up to it) over the files up to it, at most SCAN_DEADLINE_MAX_REST_SECONDS, never below 0."""
    cost = scan_cost_seconds(kind) * SCAN_DEADLINE_SAFETY
    rest = float(SCAN_DEADLINE_MAX_REST_SECONDS)
    for position, until in enumerate(seconds_until_needed or (), start=1):
        if until is None:
            continue
        rest = min(rest, (float(until) - cost * position) / position)
    return max(0.0, rest)


def scan_kind_rank(kind):
    """Where a scan kind stands in SCAN_KIND_ORDER (smaller goes first)."""
    try:
        return SCAN_KIND_ORDER.index(str(kind))
    except ValueError:
        return len(SCAN_KIND_ORDER)


# VALUES CHANGE HERE (scan throttle: the scans that decode video or audio and so share the PC's scan capacity, scan_threads(); every other scan only counts; the longest pause after a file in seconds; the pause after a file at each load level 0 to 4, for the files behind the next 3 shows; the share of that pause the next 3 shows get)
SCAN_HEAVY_KINDS = ("picture_box", "loudness", "captions", "music")
SCAN_GAP_MAX_SECONDS = 1.0
SCAN_GAP_BY_LEVEL = (0.0, 0.25, 0.5, 1.0, 1.0)
SCAN_GAP_NEXT_SHARE = 0.5

_slot_cv = threading.Condition()
_slot_active = [0]
_slot_waiting = []
_slot_seq = [0]
_slot_tls = threading.local()


@contextlib.contextmanager
def scan_slot_idle():
    """For a scan that holds one of the PC's scan places and has to wait on another thread (a lock, a semaphore, the gate): gives the place to the next file while it waits and takes it back afterwards without waiting for it; does nothing when the thread holds no place."""
    # WARNING: a scan that sits blocked behind another thread is not using the PC, so its place must not stay taken; without this a waiting scan kept a place and the next file could not start (owner 2026-11-05: "how do they jump to that free thread"). The place is taken back at once on return, so the PC may carry one scan more than its places for a moment, never waiting.
    if not getattr(_slot_tls, "held", False):
        yield
        return
    with _slot_cv:
        _slot_active[0] -= 1
        _slot_tls.held = False
        _slot_cv.notify_all()
    try:
        yield
    finally:
        with _slot_cv:
            _slot_active[0] += 1
            _slot_tls.held = True


_scan_throttle = {"mode": "free", "slow_since": 0.0, "stop_started": None, "stop_until": 0.0, "catchup": None}
_scan_throttle_lock = threading.Lock()


def scan_throttle_mode(now=None):
    """\"free\" while no game is falling behind, \"slow\" while one is and the scans creep, \"stopped\" when creeping was not enough; a stop lasts as long as the game took to catch up the last time."""
    # WARNING: owner order 2026-11-05: throttle before stopping, and a stop never lasts a fixed time (not 60 s): its length is how long the game took to catch up after the previous stop (at least GAME_THROTTLE_STOP_MIN_SECONDS, at most GAME_THROTTLE_STOP_MAX_SECONDS), measured here.
    now = time.monotonic() if now is None else now
    behind = bool(game_needs_all(now))
    with _scan_throttle_lock:
        state = _scan_throttle
        if not behind:
            if state["stop_started"] is not None:
                took = now - state["stop_started"]
                state["catchup"] = max(GAME_THROTTLE_STOP_MIN_SECONDS, min(GAME_THROTTLE_STOP_MAX_SECONDS, took))
            state["mode"] = "free"
            state["stop_started"] = None
        elif state["mode"] == "free":
            state["mode"] = "slow"
            state["slow_since"] = now
        elif state["mode"] == "slow" and now - state["slow_since"] >= GAME_THROTTLE_STOP_AFTER_SECONDS:
            length = state["catchup"] if state["catchup"] is not None else GAME_THROTTLE_STOP_MIN_SECONDS
            state["mode"] = "stopped"
            if state["stop_started"] is None:
                state["stop_started"] = now
            state["stop_until"] = now + length
        elif state["mode"] == "stopped" and now >= state["stop_until"]:
            state["mode"] = "slow"
            state["slow_since"] = now
        return state["mode"]


def scan_gap_seconds(scan_class, mode=None):
    """Seconds a scan rests after one file: 0 for a file airing now and on a quiet PC, otherwise the pause for the current load level (0 at level 0, up to SCAN_GAP_MAX_SECONDS), half of it for the next 3 shows."""
    # WARNING: the load level is how strained the screen thread is (frame time, busy share, lost pictures), so this pause follows the strain on this PC; it is never longer than SCAN_GAP_MAX_SECONDS, because a long pause only makes the scans fall behind the schedule.
    if scan_class == "now":
        return 0.0
    level = current_level() if enforcing() else 0
    gap = float(SCAN_GAP_BY_LEVEL[max(0, min(len(SCAN_GAP_BY_LEVEL) - 1, int(level)))])
    if scan_class != "deep":
        gap *= SCAN_GAP_NEXT_SHARE
    if gap > 0 and pc_is_quiet():
        return 0.0
    gap = min(float(SCAN_GAP_MAX_SECONDS), gap)
    if scan_throttle_mode() == "slow":
        gap = max(gap, float(GAME_THROTTLE_SLOW_GAP_SECONDS))
    return gap


@contextlib.contextmanager
def scan_thread_slot(kind, priority=False, stop=None, rank=None):
    """Holds one place of the PC's scan capacity (scan_threads(): the cores, the RAM and the load level) around one file of a scan that decodes video or audio; the most urgent waiting file takes each place as it frees; yields False only when stop is set while it waits."""
    # WARNING: there is no time limit and no yielding to another kind: a file waits only while every place is taken, and the most urgent file (the lowest rank, then the one that has waited longest) gets the next free place whatever its kind; a file airing now and a priority scope never wait, and the scans that only read a length or a header just count.
    if priority or _is_priority_context():
        yield True
        return
    if kind not in SCAN_HEAVY_KINDS:
        if stop is not None and stop.is_set():
            yield False
            return
        _activity.begin(SCAN_THREADS_LANE)
        try:
            yield True
        finally:
            _activity.end(SCAN_THREADS_LANE)
            scan_note_progress(kind)
        return
    with _slot_cv:
        _slot_seq[0] += 1
        ticket = (tuple(rank) if rank is not None else (99, 0), _slot_seq[0])
        _slot_waiting.append(ticket)
        admitted = False
        while True:
            if stop is not None and stop.is_set():
                break
            if _slot_active[0] < scan_threads() and ticket == min(_slot_waiting):
                admitted = True
                break
            _slot_cv.wait(GATE_POLL_SECONDS)
        _slot_waiting.remove(ticket)
        if admitted:
            _slot_active[0] += 1
        _slot_cv.notify_all()
    if not admitted:
        yield False
        return
    _slot_tls.held = True
    _activity.begin(SCAN_THREADS_LANE)
    try:
        yield True
    finally:
        _activity.end(SCAN_THREADS_LANE)
        with _slot_cv:
            if getattr(_slot_tls, "held", False):
                _slot_active[0] -= 1
            _slot_tls.held = False
            _slot_cv.notify_all()
        scan_note_progress(kind)


_cpu_only_fn = [None]


def set_cpu_only_fn(fn):
    """Takes the check for CPU Only picked on the GPU/CPU button: fn() is True while it is, and then nothing decodes on the graphics card."""
    _cpu_only_fn[0] = fn


def cpu_only_picked():
    """True while CPU Only is picked on the GPU/CPU button (set_cpu_only_fn); False when no check was given or it failed."""
    # WARNING: owner 2026-11-28: "in CPU only mode, it needs to use the CPU only" (a card too weak to help, or no card at all).
    fn = _cpu_only_fn[0]
    if fn is None:
        return False
    try:
        return bool(fn())
    except Exception as error:
        log_swallowed("cpu_only_picked: asking whether CPU Only is picked", error)
        return False


def cpu_only_in_config(config):
    """True when the saved settings `config` say the person picked CPU Only on the GPU/CPU button (the automatic pick never stores CPU Only on a PC with a card)."""
    config = config or {}
    return config.get("render_mode_override") == "cpu_only" and bool(config.get("render_mode_user_chosen", False))


def scan_gpu_decode_allowed(profile=None):
    """True when the picture-box scan may decode on the GPU: the switch is on, this is Windows, CPU Only is not picked and the PC has a real GPU of a listed tier."""
    if not SCAN_GPU_DECODE_ENABLED or os.name != "nt" or cpu_only_picked():
        return False
    profile = profile or get_profile()
    return str(getattr(profile, "gpu_tier", "none")) in SCAN_GPU_DECODE_TIERS


def music_scan_class(distance, falling_behind):
    """The scan class of a music song distance songs ahead of the one playing (0 = playing): "now" for the quick songs, "next" for the rest of the first wave and the wave after it, "deep" for every song beyond them, whether or not the scan is falling behind."""
    # WARNING: owner order 2026-11-06: a music station's first wave (10 songs) and the 10 after it come with the live shows; the rest of the list scans alongside at a slower rate and never ahead of a TV show that is still unscanned. Songs beyond the two waves stay "deep" even when the scan is falling behind, so 560 songs are never level with the TV shows.
    if distance < MUSIC_SCAN_QUICK_SONGS:
        return "now"
    if distance < MUSIC_SCAN_FIRST_WAVE_SONGS + MUSIC_SCAN_NEXT_WAVE_SONGS:
        return "next"
    return "deep"


def music_analysis_class(distance, falling_behind):
    """The pace class of a song's visualizer analysis: "now" for the quick songs, "next" while inside the fast window or while the analysis is falling behind, "deep" after that."""
    if distance < MUSIC_SCAN_QUICK_SONGS:
        return "now"
    if falling_behind or distance < MUSIC_SCAN_FAST_AHEAD_SONGS:
        return "next"
    return "deep"


def music_scan_falling_behind(previous, scanned_ahead):
    """True while the visualizer music scan must go fast: it starts when fewer than MUSIC_SCAN_FALL_BEHIND_SONGS of the next songs are scanned and ends once MUSIC_SCAN_FAST_AHEAD_SONGS are."""
    if scanned_ahead < MUSIC_SCAN_FALL_BEHIND_SONGS:
        return True
    if scanned_ahead >= MUSIC_SCAN_FAST_AHEAD_SONGS:
        return False
    return bool(previous)


# VALUES CHANGE HERE (owner 2026-12-19 "need to set a lowest background scan it will go. it should still be doing stuff even if the user opens more stuff. at some point we stop giving": seconds after which a background job the load level holds back gets one turn anyway; the caption models' least share is CAPTION_HEAT_FLOOR_PERCENT and the conversions' least share is ORGANIZER_DUTY_MIN)
BACKGROUND_FLOOR_EVERY_SECONDS = 30.0
_floor_turns = {}
_floor_lock = threading.Lock()


def background_floor_turn(name, now=None):
    """True at most once every BACKGROUND_FLOOR_EVERY_SECONDS for the background work `name` that the load level holds back: the least it is given, so it still gets something done however busy the PC is with other programs."""
    # WARNING: owner 2026-12-19 ("need to set a lowest background scan it will go. it should still be doing stuff even if the user opens more stuff. at some point we stop giving"): the load level alone never holds a background job for longer than this; a channel tune, a game falling behind and heat still hold it as before.
    now = time.monotonic() if now is None else now
    with _floor_lock:
        if now - _floor_turns.get(name, -1e9) >= BACKGROUND_FLOOR_EVERY_SECONDS:
            _floor_turns[name] = now
            return True
    return False


def level_allows(level, kind):
    if level <= 2:
        return True
    if level == 3:
        return kind in ("priority", "wave1")
    return kind == "priority"


# ============================================================================
# SECTION: GPU gate values
# ============================================================================


def gpu_gate_values():
    """Returns the GPU gate tunables as keyword arguments for GateSettings in d3d11_gpu_gate.py."""
    return {
        "adapter_policy": str(GPU_ADAPTER_POLICY),
        "check_width": int(GPU_SELF_CHECK_SIZE[0]),
        "check_height": int(GPU_SELF_CHECK_SIZE[1]),
        "tolerance": int(GPU_SELF_CHECK_TOLERANCE),
        "max_over_fraction": float(GPU_SELF_CHECK_MAX_OVER_FRACTION),
        "failure_limit": int(GPU_FRAME_FAILURE_LIMIT),
        "lost_limit": int(GPU_DEVICE_LOST_LIMIT),
        "retry_cooldown_s": float(GPU_RETRY_COOLDOWN_SECONDS),
        "target_width": int(GPU_SELF_CHECK_TARGET_SIZE[0]),
        "target_height": int(GPU_SELF_CHECK_TARGET_SIZE[1]),
    }


# ============================================================================
# SECTION: Stick deadzone values
# ============================================================================
# VALUES CHANGE HERE
STICK_DZ_ENABLED_KEY = "stick_deadzone_enabled"
STICK_DZ_ENABLED_DEFAULT = False
STICK_DZ_SPECS = {
    "deadzone": ("stick_deadzone_percent", 0, 0, 95, 1),
    "sensitivity": ("stick_sensitivity_percent", 100, 10, 200, 5),
    "axis_threshold": ("stick_axis_threshold_percent", 50, 5, 95, 1),
}
STICK_DZ_DPAD_RELEASE_FRACTION = 0.75
STICK_DZ_OFF_DPAD_THRESHOLD = 0
STICK_DZ_OFF_DINPUT_THRESHOLD = 0
STICK_DZ_TEST_HOLD_SECONDS = 0.25
STICK_DZ_TEST_RADIUS = 50

# VALUES CHANGE HERE (stick activity numbers: how far a stick must move, out of 32767, to wake the screensaver while a game plays; the same for the multitap controller-activity check; how far a joystick axis must move, 0 to 1, to wake the Channel 03 screensaver; how far a joystick axis must move, 0 to 1, to press a menu direction)
STICK_SS_ACTIVITY_DEADZONE = 6000
STICK_MULTITAP_ACTIVITY_DEADZONE = 6000
STICK_CH03_AXIS_ACTIVITY_DEADZONE = 8000 / 32767.0
STICK_MENU_AXIS_THRESHOLD = 0.6
# VALUES CHANGE HERE (the main script, owner 2026-12-04 "its not letting the controller wake up the screen saver": milliseconds after the controller wakes Channel 03's screen saver during which its menu presses do nothing, so the press that woke it does not also move or pick in the menu)
SCREENSAVER_WAKE_SWALLOW_MS = 400


# ============================================================================
# SECTION: Controller read values
# ============================================================================
# VALUES CHANGE HERE (trigger travel, 0 to 255, that counts as a button press in the Controller Map and the DVD button map; trigger travel for the in-game hotkey; milliseconds before that hotkey can fire again; how far, in raw DirectInput units, an axis must move to show a pad is alive)
TRIGGER_PRESS_THRESHOLD = 30
GAME_HOTKEY_TRIGGER_THRESHOLD = 128
GAME_HOTKEY_COOLDOWN_MS = 2000
# VALUES CHANGE HERE (Auto Save while a game plays: seconds between background saves; the state is taken on the screen thread, the file is written on a background thread; if taking the state is slow the gap doubles up to the maximum; a failed save is tried again after the retry gap; a file write that fails is tried again WRITE_ATTEMPTS times, WRITE_RETRY_SECONDS apart, before the banner bar says Auto-Save Failed)
GAME_AUTOSAVE_INTERVAL_SECONDS = 120
GAME_AUTOSAVE_MAX_INTERVAL_SECONDS = 480
GAME_AUTOSAVE_SLOW_STATE_MS = 40
GAME_AUTOSAVE_RETRY_SECONDS = 15
GAME_AUTOSAVE_WRITE_ATTEMPTS = 8
GAME_AUTOSAVE_WRITE_RETRY_SECONDS = 0.5
# VALUES CHANGE HERE (game_deck.py, owner 2026-11-28: save slots each game has in each of the 3 profiles; Save picks one, Load lists them newest first, and Auto Save, the save hotkey and a quit with Auto Save on write over the empty or oldest one)
GAME_SAVE_SLOTS = 10
# VALUES CHANGE HERE (menu_nav.py and ui.py, owner 2026-11-28: the Save and Load pages list a game's save slots in columns of this many, top to bottom then the next column)
SAVE_SLOTS_PER_COLUMN = 5
DINPUT_AXIS_LIVENESS_THRESHOLD = 1500

# VALUES CHANGE HERE (seconds the screen waits for a fresh controller identity scan before using the last answer; the scan runs on its own thread so a controller that does not answer cannot freeze the app)
HID_SCAN_WAIT_SECONDS = 0.1

# VALUES CHANGE HERE (seconds a pad identity scan is reused; seconds a DirectInput read is reused within one frame; seconds a Linux joystick may stay silent before it is dropped; menu pad polls per second; seconds between polls with no pad; polls with no pad before the slow rate)
HID_IDENTITY_CACHE_TTL_SECONDS = 2.0
DINPUT_FRAME_CACHE_WINDOW_SECONDS = 0.008
JS_DEAD_TIMEOUT_SECONDS = 5.0
XI_NAV_POLL_HZ = 30
XI_NAV_NO_PAD_INTERVAL_SECONDS = 0.25
XI_NAV_MISSES_BEFORE_SLOW = 30


# ============================================================================
# SECTION: Failed-drive values
# ============================================================================
# VALUES CHANGE HERE (milliseconds a drive must stay unresponsive, counted from when it was first marked unresponsive, before the list screen and the failed-drive banner treat it as failed)
DRIVE_FAILED_AFTER_MS = 7000


# ============================================================================
# SECTION: Probe marker rename retry values
# ============================================================================
# VALUES CHANGE HERE (how many times the probe-in-progress marker rename is tried before it gives up)
PROBE_MARKER_RENAME_ATTEMPTS = 6
# VALUES CHANGE HERE (seconds added to the wait after each refused rename: the wait after try n is this times n)
PROBE_MARKER_RENAME_STEP_SECONDS = 0.02


# ============================================================================
# SECTION: Bezel screen hole values
# ============================================================================
# VALUES CHANGE HERE (a bezel pixel counts as part of the transparent screen hole when its alpha is at or below this, 0 to 255)
BEZEL_HOLE_ALPHA_MAX = 23
# VALUES CHANGE HERE (the smallest screen hole accepted, as a share of the whole bezel image; anything smaller is treated as no hole)
BEZEL_HOLE_MIN_AREA_FRAC = 0.005


# ============================================================================
# SECTION: Bezel channel number window values
# ============================================================================
# VALUES CHANGE HERE (a bezel pixel counts as part of the black number window when red, green and blue are each at or below this, 0 to 255)
BEZEL_LED_WINDOW_DARK_MAX = 32
# VALUES CHANGE HERE (a bezel pixel must have at least this alpha to count as part of the black number window, 0 to 255)
BEZEL_LED_WINDOW_ALPHA_MIN = 200
# VALUES CHANGE HERE (the smallest black number window accepted, as a share of the whole bezel image)
BEZEL_LED_WINDOW_MIN_AREA_FRAC = 0.0005
# VALUES CHANGE HERE (how much of the window's box the black pixels must fill, 0 to 1; keeps out dark shadows and thin strips)
BEZEL_LED_WINDOW_MIN_FILL = 0.6
# VALUES CHANGE HERE (the narrowest and widest the window may be, as width divided by height)
BEZEL_LED_WINDOW_MIN_ASPECT = 1.2
BEZEL_LED_WINDOW_MAX_ASPECT = 6.0
# VALUES CHANGE HERE (the most the black number window may be tilted in the art, in degrees; a larger measured tilt is treated as level)
BEZEL_LED_WINDOW_MAX_TILT_DEG = 15.0
# VALUES CHANGE HERE (a measured tilt smaller than this, in degrees, is treated as level)
BEZEL_LED_WINDOW_MIN_TILT_DEG = 0.3


# ============================================================================
# SECTION: Holiday window values
# ============================================================================
# VALUES CHANGE HERE (how many calendar days a holiday lasts, counted back from midnight at the end of the holiday itself; 3 days is 72 hours)
HOLIDAY_WINDOW_DAYS = 3
# VALUES CHANGE HERE (a holiday whose window opens within this many days has its unscanned files scanned ahead of the deep backlog; a later holiday waits behind it)
HOLIDAY_SCAN_LEAD_DAYS = 7


# ============================================================================
# SECTION: Folder listing cache values (ROM/DVD lists and the file explorer)
# ============================================================================

# VALUES CHANGE HERE (most folder listings kept in memory; the oldest is dropped first)
LISTING_CACHE_MAX_FOLDERS = 400
# VALUES CHANGE HERE (seconds a cached listing is shown without a fresh read being forced; after this it is still shown, and re-read in the background)
LISTING_CACHE_FRESH_SECONDS = 30.0
# VALUES CHANGE HERE (how many sub-folders of a just-listed folder are read ahead)
LISTING_READ_AHEAD_FOLDERS = 12
# VALUES CHANGE HERE (most console ROM folders read ahead while the Channel 03 console list shows)
LISTING_CONSOLE_READ_AHEAD_MAX = 24
# VALUES CHANGE HERE (seconds between console ROM folder read-aheads while the console list shows)
LISTING_CONSOLE_READ_AHEAD_SECONDS = 30.0
# VALUES CHANGE HERE (seconds a "this folder has something in it" answer is remembered for the DVD list)
LISTING_DVD_HAS_CONTENT_SECONDS = 30.0
# VALUES CHANGE HERE (owner 2026-12-09: the most files and folders the DVD list reads inside one folder looking for a video before it leaves that folder off the list, so a huge folder with no videos, such as Windows, does not hold the list up)
LISTING_DVD_LOOK_MAX_ENTRIES = 20000
# VALUES CHANGE HERE (owner 2026-12-10: "the dvd player picker and music picker page only pick up video files and ignore locations without any": seconds a drive's "it has something the DVD or CD player plays" answer is kept for This PC, and the most files and folders one drive is read through in the background before it is left off)
DISC_DRIVE_CONTENT_SECONDS = 600.0
DISC_DRIVE_LOOK_MAX_ENTRIES = 200000
# VALUES CHANGE HERE (seconds a list can stay on the rocking wait bar before you are pushed out of the drive)
LISTING_DRIVE_PUSH_OUT_SECONDS = 6.0
# VALUES CHANGE HERE (seconds between retests of a drive that pushed you out; it is shown again once it answers)
LISTING_DRIVE_RETEST_SECONDS = 5.0
# VALUES CHANGE HERE (seconds the "why you were pushed out" banner stays up)
LISTING_PUSH_OUT_BANNER_SECONDS = 4.0
# VALUES CHANGE HERE (owner log 2026-11-18 18:08: an add walked the picked folders and found 0 files, the same add 9 s later found 1128; a walk that finds nothing while a folder could not be read or its drive was not answering walks again this many times, this many seconds apart)
FILE_EXPLORER_EMPTY_WALK_RETRIES = 2
FILE_EXPLORER_EMPTY_WALK_RETRY_SECONDS = 2.0


# ============================================================================
# SECTION: Guide hub fill values
# ============================================================================
# VALUES CHANGE HERE (seconds the guide keeps the hub rows it asked for, so a row drawn every frame asks the hub once)
GUIDE_HUB_FILL_CACHE_SECONDS = 2.0


# ============================================================================
# SECTION: Guide preview picture box hold values
# ============================================================================
# VALUES CHANGE HERE (milliseconds the guide preview stays black while the highlighted file's picture box has not been read yet, before it shows the full frame anyway)
GUIDE_PREVIEW_BOX_HOLD_MS = 1500
# VALUES CHANGE HERE (seconds between looks for the picture box while the guide preview is held black)
GUIDE_PREVIEW_BOX_RECHECK_SECONDS = 0.2


# ============================================================================
# SECTION: Commercial bundle values
# ============================================================================
# VALUES CHANGE HERE (seconds between commercial length bundles: 15 gives bundles of 15, 30, 45 and so on up to the 5 minute commercial limit, twenty bundles)
COMMERCIAL_BUNDLE_STEP_SECONDS = 15


# ============================================================================
# SECTION: Broadcast clock values
# ============================================================================
# VALUES CHANGE HERE (broadcast_clock.py: seconds between the clock's looks at the Windows clock; a move of the Windows clock this size or more is a clock that was set and is followed at once, a smaller one is taken up at CATCH_UP_SPEED_PERCENT with the show (owner 2026-12-13, which also removed the freeze of a backward step); and the smallest move taken up that way, written to the log as [BROADCAST CLOCK]: a smaller one is under two pictures and joins the clock at once)
BROADCAST_CLOCK_RESYNC_SECONDS = 60.0
BROADCAST_CLOCK_STEP_TOLERANCE_SECONDS = 2.0
BROADCAST_CLOCK_SLEW_MIN_SECONDS = 0.05


# ============================================================================
# SECTION: Video decode canvas
# ============================================================================
# VALUES CHANGE HERE
VIDEO_DECODE_CANVAS_SD = (854, 480)
VIDEO_DECODE_CANVAS_HD = (1280, 720)



# ============================================================================
# SECTION: Main script timers, limits and drawing numbers (read by retro_tv_emulator.py)
# ============================================================================

# VALUES CHANGE HERE (main script, logs and watchdogs: seconds between repeats of one throttled warning; seconds between re-installs of the Windows key hook; errors in a row before the playback watchdog gives up on a file; ms the main loop may go without a heartbeat before the watchdog logs it; ms VLC's position may stand still before the log says so; ms a file may be missing before the VLC log watchdog warns; seconds the guide preload may stand still before it is reported, and seconds before it may be reported again; app relaunches allowed inside the relaunch window, and that window in seconds)
THROTTLED_LOG_INTERVAL_S = 30.0
KEY_HOOK_REINSTALL_SECONDS = 45
WATCHDOG_ERROR_BAIL_AFTER = 2
HEARTBEAT_WATCHDOG_TIMEOUT_MS = 45000
WATCHDOG_SUSPEND_GAP_MS = 30000
VLC_LOG_STALL_WARN_MS = 30000
VLC_LOG_MISSING_FILE_GRACE_MS = 15000
GUIDE_PRELOAD_STALL_SECONDS = 2.0
GUIDE_PRELOAD_REPORT_COOLDOWN_SECONDS = 10.0
RELAUNCH_MAX_ATTEMPTS = 4
RELAUNCH_WINDOW_SECONDS = 600

# VALUES CHANGE HERE (main script, crash restart: the flags handed to Windows when it is asked to restart the app after a crash inside native code; 14 means restart only after a crash, not after a hang, an update patch or a reboot)
CRASH_RESTART_FLAGS = 14

# VALUES CHANGE HERE (media.py, caption files the app makes with ffmpeg: how many times a file that comes out empty or unreadable is built again before it is given up)
CAPTION_FILE_BUILD_TRIES = 2
# VALUES CHANGE HERE (seconds the separate caption-model process may take to load the model before it counts as stuck; owner 2026-11-09)
CAPTION_WORKER_START_SECONDS = 240
# VALUES CHANGE HERE (seconds the program waits for a caption process whose link closed without an answer to end, so a crash while loading is told apart from a process that is still running)
CAPTION_WORKER_EXIT_WAIT_S = 3.0

# VALUES CHANGE HERE (main script, start-up: seconds a new start waits for the app already running to close before it gives up as a second copy; seconds it waits instead when Reset All Settings restarted the app, so the old copy can finish closing before its saved data is wiped)
SINGLE_INSTANCE_WAIT_SECONDS = 3.0
SINGLE_INSTANCE_RELAUNCH_WAIT_SECONDS = 30.0
FRESH_START_WAIT_FOR_OLD_APP_SECONDS = 30.0

# VALUES CHANGE HERE (main script, the Reset All Settings button: seconds between its looks at the disk for game saves and the app's own work folders, so the System tab never reads the disk every frame)
RESET_DISK_CHECK_SECONDS = 2.0

# VALUES CHANGE HERE (main script, the background loudness pass over every channel's airing show: the most seconds it waits for the length and picture-box scans of the airing shows before it scans loudness anyway, and seconds between its looks)
LOUDNESS_SWEEP_WAIT_FOR_INFO_SCANS_MAX_SECONDS = 120.0
LOUDNESS_SWEEP_WAIT_RECHECK_SECONDS = 2.0

# VALUES CHANGE HERE (main script, background scan pacing: how many times slower scans go while a file plays; seconds the caption scan sleeps when it has nothing to do; seconds between the picture-box scans of two files, and its sleep when it has nothing to do; seconds before a skipped sweep is tried again; seconds a now-playing probe answer is trusted; seconds before one file's on-demand length probe may run again; how many times slower scans go while the guide is open; seconds before the upcoming-media sweep may run again; seconds between saves of its progress; seconds the guide preload waits between checks; ms a channel's ordered file list is kept; seconds a file whose loudness scan timed out waits before its next try, for the 1st, 2nd, 3rd and later timeouts)
SCAN_BACKOFF_WHILE_PLAYING_MULTIPLIER = 6.0
CAPTION_IDLE_SLEEP_SECONDS = 20.0
PICTURE_BOX_BETWEEN_FILES_SECONDS = 1.0
PICTURE_BOX_IDLE_SLEEP_SECONDS = 20.0
SWEEP_SKIP_BACKOFF_SECONDS = 1.0
PROBE_NOW_STATE_TTL_SECONDS = 3.0
GUIDE_BACKOFF_MULTIPLIER = 2.0
UPCOMING_PROBE_RESWEEP_COOLDOWN_SECONDS = 30.0
UPCOMING_PROBE_SAVE_THROTTLE_SECONDS = 10.0
GUIDE_PRELOAD_POLL_SECONDS = 0.5

# VALUES CHANGE HERE (schedule timelines: how many built block timelines are kept so the same lineup asked for again (the screen, the guide, the scheduler's background threads) is handed back at once instead of being built again; each holds one block's entries)
TIMELINE_MEMO_SIZE = 24

# VALUES CHANGE HERE (guide while closed: the background copy of the guide is rebuilt at most once every this many seconds while the guide is not on screen, unless something asks for it (a channel edit, opening the guide); while the guide is open it is rebuilt as soon as anything changes)
GUIDE_CLOSED_REBUILD_SECONDS = 15.0

# VALUES CHANGE HERE (Python turn-taking: seconds a Python thread may run before it must give another thread a turn; the screen thread waits at most about this long for its turn behind background Python work; Python's own default is 0.005)
PYTHON_SWITCH_INTERVAL_SECONDS = 0.001
# VALUES CHANGE HERE (owner 2026-12-31, send_logs122 "audio and video stalling": seconds between two cleanups that look at everything the program holds again, done under the grey of a channel change; see keep_memory_cleanup_short)
MEMORY_WHOLE_CLEANUP_EVERY_SECONDS = 3600.0
ORDERED_CONTENT_CACHE_TTL_MS = 8000
LOUDNESS_TIMEOUT_BACKOFF_SECONDS = (600, 1800, 7200, 21600)

# VALUES CHANGE HERE (main script, channel loads: seconds one load may run before it counts as stuck, is set aside so the next load can run, and the player is replaced; keep it above PICTURE_BOX_PRE_SHOW_BUDGET_S plus WEDGED_STOP_TIMEOUT_SECONDS plus a few seconds, the longest a healthy load takes; seconds between checks for a stuck load)
ACTIVATION_STUCK_SECONDS = 20.0
ACTIVATION_WATCH_CHECK_SECONDS = 0.5

# VALUES CHANGE HERE (main script, locked picture finder: how many times a frame may step around a locked picture before the error goes through; seconds the first search for what holds the lock may take on the screen thread)
SURFACE_LOCK_SWAPS_MAX = 5
SURFACE_LOCK_FIND_SECONDS = 4.0
# VALUES CHANGE HERE (surface lock recovery: seconds without a locked-screen error after which the next one counts as a new incident with its own SURFACE_LOCK_SWAPS_MAX repairs)
SURFACE_LOCK_INCIDENT_GAP_SECONDS = 10.0

# VALUES CHANGE HERE (health_monitor.py, the app's health report: on or off; ms between looks at what every thread is doing; seconds between report blocks in app_log.txt; seconds of looks kept to explain a stall; a screen-thread gap this long or longer is explained; how many gaps are explained per minute at most)
HEALTH_MONITOR_ENABLED = True
HEALTH_SAMPLE_MS = 50
HEALTH_REPORT_SECONDS = 60.0
HEALTH_RING_SECONDS = 15.0
HEALTH_EXPLAIN_GAP_MS = 100
HEALTH_EXPLAIN_MAX_PER_MINUTE = 20
# VALUES CHANGE HERE (owner 2026-11-26, "add what logs you need to find the freeze": a screen gap this many ms or longer is written as a WARNING (always kept, never quieted) with the CPU each thread used over the gap; how many of those per minute at most; seconds between the CPU readings they are measured from)
# WARNING: owner 2026-11-30 (send_logs106: a 705 ms freeze with 14 lost pictures had no explanation, as the INFO stall lines are quieted): "we need to make sure you are at the very least when adding new code, adding in the debugging"; every freeze of 300 ms or more is written loud.
HEALTH_STALL_LOUD_MS = 300
# VALUES CHANGE HERE (server_captions.py: seconds the server's caption scan waits before it looks again when ffmpeg is not found on the PC; owner logs 2026-11-27, tray11)
CAPTION_SCAN_FFMPEG_WAIT_S = 300.0
HEALTH_STALL_LOUD_MAX_PER_MINUTE = 6
HEALTH_STALL_CPU_EVERY_SECONDS = 1.0
# VALUES CHANGE HERE (owner 2026-11-30, send_logs106: "navigation the new menu you did is jumping keys or freezing or moving too fast" on the Games tab's Scans page: a menu page that takes this many ms or more to draw writes one [MENU BUILD] line, at most once per MENU_BUILD_LOG_EVERY_SECONDS for the same page (owner 2026-12-24 "clean up all old heavy debugging": send_logs85's slow PC drew every page in 45 to 64 ms and wrote 101 such lines); every key is in the timeline)
MENU_BUILD_SLOW_MS = 40.0
MENU_BUILD_LOG_EVERY_SECONDS = 60.0

# VALUES CHANGE HERE (health_monitor.py, stuck threads: seconds a thread may sit on one line of code before it is reported stuck; the shorter limit for the screen thread; seconds a short job thread may wait before it is reported; seconds between full dumps of every thread; ms a watched lock may be held before it is reported; how many places each busy thread lists)
HEALTH_STUCK_SECONDS = 10.0
HEALTH_SCREEN_STUCK_SECONDS = 3.0
HEALTH_JOB_WAIT_WARN_SECONDS = 120.0
HEALTH_DUMP_MIN_GAP_SECONDS = 60.0
HEALTH_LOCK_HOLD_WARN_MS = 500
# VALUES CHANGE HERE (locks that are held across a slow command by design, so a long hold is never reported: _share_files_lock holds while Windows is asked to share folders)
HEALTH_LOCKS_SLOW_BY_DESIGN = ("_share_files_lock",)
HEALTH_PROFILE_TOP = 5

# VALUES CHANGE HERE (health_monitor.py, the PC vitals line: seconds a Windows sensor or event-log question may take before it is given up; seconds before the sensor question is asked again after it came back with nothing; how many of the busiest other programs are named; how many Windows shutdown events are read at the start after an unclean exit)
HEALTH_VITALS_QUERY_TIMEOUT_SECONDS = 10.0
HEALTH_VITALS_RETRY_SECONDS = 600.0
HEALTH_VITALS_TOP_PROGRAMS = 3
HEALTH_SHUTDOWN_EVENTS_READ = 6
# VALUES CHANGE HERE (health_monitor.py, the PC vitals line: degrees C at which the line is written as a HOT warning; the CPU clock share of its maximum under which it is marked SLOWED DOWN; the least share of one core another program must use to be named among the busiest)
HEALTH_HOT_CELSIUS = 85.0
HEALTH_CPU_SLOWED_PERCENT = 70.0
HEALTH_BUSY_PROGRAM_MIN_PERCENT = 3.0
# VALUES CHANGE HERE (tests/health_monitor.py, owner 2026-12-03, send_logs25/26: the first buffer size, in bytes, for the one Windows snapshot of every process the vitals line reads the busiest programs from; it grows when Windows asks for more)
HEALTH_PROCESS_SNAPSHOT_BYTES = 1048576
# VALUES CHANGE HERE (health_monitor.py: the same thread stuck again within this many seconds of its last full report is only counted)
HEALTH_STUCK_REPEAT_SECONDS = 600.0

# VALUES CHANGE HERE (health_monitor.py: threads whose long waits are normal and are never reported stuck; name starts of short job threads, which are reported when they wait too long). FolderWatch waits inside Windows' ReadDirectoryChangesW and PcHeat reads the temperature reader's output line by line: both sit on one line by design.
HEALTH_NEVER_STUCK_THREADS = ("OsKeyHookPump", "ScanCapacity", "OsKeyHookWatchdog", "retro-tv-listener", "_readerthread", "_monitor", "VlcLogWriter", "SettingsWriter", "HealthMonitor", "HealthReport", "NextItemPrep", "_drive_probe_worker", "PathExistsProbe", "LiveCaptionAudioErrors", "FolderWatch", "PcHeat")
HEALTH_JOB_THREAD_STARTS = ("content-activate", "vlc-open", "vlc-stop", "pre-show-picbox", "first-scan-picbox", "prime-", "HubRowSync", "NewChannelFirstShow", "_probe_and_patch_durations", "compressor-bake")

# VALUES CHANGE HERE (main script, playback: ms a playing file may stall before it is called stalled, and the longer limit for its first buffering; ms the sound is held after a seek; ms from the end that counts as ending; seconds a stuck stop may take; seconds of the short wait for a quick stop; seconds the picture-size probe may hold up an open; ms of grace for the first frame after a seek; seconds from the end a seek is kept away from; seconds an open is checked for an error, the longer window when it may be retried, seconds Stopped must last to count as a failed open, and the seconds before each retry; failed plays on one drive before that drive is held; seconds the sound is muted while stereo or mono is switched; failures before a file is set aside as unplayable; ms a channel's failure message stays; ms between sweeps for dead drives; seconds a DVD's audio track count is kept)
# VALUES CHANGE HERE (owner 2026-11-17: the one length of the cover between channels in every mode, profile, server and regular, whether a channel is typed, surfed, or reached from the guide: ms of Black; ms of Static)
BLACK_TRANSITION_MS = 350
STATIC_TRANSITION_MS = 1050
# VALUES CHANGE HERE (owner 2026-11-14: when the show previewed in the guide ends and the next one starts on the same channel, the last picture stays on the preview for up to this many milliseconds until the next show's first picture arrives, like a station cutting to the next show, instead of falling to grey or Static; a channel that failed, or a row the viewer moved to, never gets the held picture; mirrored in retro_tv_emulator.py)
GUIDE_PREVIEW_BOUNDARY_HOLD_MS = 5000
# VALUES CHANGE HERE (owner 2026-11-14: the red SERVER OFFLINE banner waits until the picture on screen has had no new frame for this many milliseconds, or the channel has fallen to Static; while the show is still playing the banner stays away; mirrored in retro_tv_emulator.py)
SERVER_OFFLINE_BANNER_PICTURE_GRACE_MS = 3000
PLAYBACK_STALL_TIMEOUT_MS = 10000
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs61: milliseconds a picture VLC stopped showing, while it plays on, waits before the channel is re-tuned; Static still shows after STALL_FORCES_STATIC_MS)
PICTURE_STOPPED_RETUNE_MS = 4000
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs65: milliseconds VLC's shown-pictures count must stand still, while it plays, before the picture counts as stopped; VLC refreshes the count only now and then)
PICTURE_STOPPED_CONFIRM_MS = 1500
# VALUES CHANGE HERE (owner logs 2026-11-28, send_logs85: The Walking Dead's picture stood still 5 s while the sound played; once the count has stood still PICTURE_STOPPED_CONFIRM_MS, the player is moved to the spot it is playing, which drops the late pictures; milliseconds the picture then gets to move again before the stall rules (Static, re-tune) take over)
PICTURE_RESYNC_WAIT_MS = 2000
# VALUES CHANGE HERE (owner logs 2026-12-13, send_logs23: Timeline.mp4's picture ends at 6663.7 s while VLC gives the file 6672 s; seconds before the length VLC gives in which a picture that stops, with the player not waiting on the share, is the end of what the file holds: the item ends there and the next one opens)
PICTURE_END_TAIL_SECONDS = 15.0
# VALUES CHANGE HERE (owner logs 2026-12-13, send_logs23: the player was moved back to 6663.7 s 141 times in 7 minutes; milliseconds within which a picture that stops again where the player was last moved to is not moved again, the stall rules decide)
PICTURE_RESYNC_SAME_SPOT_MS = 3000
# VALUES CHANGE HERE (owner logs 2026-11-27, send_logs71: after the program itself stood still, VLC's shown-pictures count stood still another 2 s while 148 new pictures showed in those 10 s, and the rule put up Static; milliseconds after such a freeze in which a stopped picture is not called)
PICTURE_STOPPED_AFTER_FREEZE_MS = 5000
# VALUES CHANGE HERE (owner 2026-11-27: seconds between looks in this computer's HUB for a server's channel that has no rows of the server's schedule in memory yet)
SERVER_ROWS_HUB_RETRY_SECONDS = 15.0
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs65: a player clock under this many seconds is not trusted by a caption feed anchored more than twice as far into its file; the seek has not landed yet)
CAPTION_FEED_UNLANDED_SEC = 2.0
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs62: the governor level from which live captions stop their extra recovery passes and wait while they are more than LIVE_CAPTION_TIGHT_LEAD_SEC seconds ahead of the picture)
LIVE_CAPTION_TIGHT_LEVEL = 3
LIVE_CAPTION_TIGHT_LEAD_SEC = 45.0
# VALUES CHANGE HERE (owner 2026-11-25, the juggle between the picture's buffer, the live captions and caching: captions closer to the picture than JUGGLE_CAPTION_URGENT_SECONDS go on even while the picture is short of its buffer; caching waits until the captions are JUGGLE_CAPTION_COMFORT_SECONDS ahead; a caption lead older than JUGGLE_LEAD_FRESH_SECONDS no longer counts)
JUGGLE_CAPTION_URGENT_SECONDS = 10.0
JUGGLE_CAPTION_COMFORT_SECONDS = 30.0
JUGGLE_LEAD_FRESH_SECONDS = 20.0
# VALUES CHANGE HERE (owner 2026-11-25: once the streamed show on screen holds its buffer floor (STREAM_BUFFER_FLOOR_SECONDS) or more, its buffer's reads over the share wait JUGGLE_VIDEO_PACE_SECONDS for every megabyte read while the captions or caching have their turn; 0.25 s per MB still reads about 4 MB/s, faster than any show plays; a read the player is waiting for, or one under the floor, is never paced)
JUGGLE_VIDEO_PACE_SECONDS = 0.25
# VALUES CHANGE HERE (owner 2026-11-25: the next show of the channel on screen goes ahead of the captions once it airs in less than this many seconds)
JUGGLE_NEXT_SHOW_FIRST_SECONDS = 30.0
# VALUES CHANGE HERE (owner 2026-11-25, send_logs66: after a screen frame that took longer than this many milliseconds, a held guide key's repeat timing starts again, so a slow frame never turns one press into two)
GUIDE_HOLD_FRAME_GAP_MS = 250
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs68: the highlighted guide title that is too long for its cell slides this many pixels per millisecond, and the shown guide is redrawn this many times a second while it slides)
GUIDE_TITLE_SCROLL_PX_PER_MS = 0.04
GUIDE_TITLE_SCROLL_STEPS_PER_SECOND = 20
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs68: a commercial this many seconds or less away from a show joins that show's guide spot, so a break that was added to or a show that ran long or short never leaves a commercial as a spot of its own)
GUIDE_COMMERCIAL_JOIN_GAP_SECONDS = 300.0
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs66: an open whose key frame before the asked time is more than KEYFRAME_START_PREROLL_S back starts on a key frame with VLC's fast seek: the next one when it is at most KEYFRAME_START_AHEAD_S ahead (the open itself takes about that long), else the one before)
KEYFRAME_START_PREROLL_S = 2.0
KEYFRAME_START_AHEAD_S = 4.0
# VALUES CHANGE HERE (owner 2026-12-11 "do 3 to help with 1": an open that starts on a key frame hands VLC a time this many seconds past it; VLC's fast seek goes to the key frame at or before the time asked, and a time handed a hair before the key frame (rounded to the millisecond, or VLC's own clock for the file a little off the index's) dropped to the key frame before, 9 s early on Day of the Dead in send_logs7, and the open waited on the server a second time)
KEYFRAME_START_PAST_S = 0.25
# VALUES CHANGE HERE (owner 2026-11-25: cores the helper processes (the caption models) never take; Windows holds them together to the rest of the PC, at least a quarter of it)
HELPER_CPU_RESERVED_CORES = 2
# VALUES CHANGE HERE (owner logs 2026-11-25, send_logs64: an open still in Opening/Buffering is given up after OPENING_STALL_MS; one whose file the relay handed bytes of in the last OPENING_RECEIVING_GRACE_S seconds is left to finish until OPENING_STALL_MAX_MS, and the no-new-picture re-tune waits for it too)
OPENING_STALL_MS = 8000
OPENING_STALL_MAX_MS = 30000
OPENING_RECEIVING_GRACE_S = 3.0
PLAYBACK_INITIAL_BUFFER_TIMEOUT_MS = 20000
# VALUES CHANGE HERE (media_library.py, header probe: seconds the file's whole length may run past the length of its picture before the picture's length is taken as the file's length; the sound of a file whose picture stops early plays on over nothing, and the schedule must not put a channel in that part; owner log 2026-11-06 16:40, Gone In Sixty Seconds.mkv)
PICTURE_ENDS_EARLY_MIN_SECONDS = 30
# VALUES CHANGE HERE (app_log.txt: an INFO line whose text starts with one of these is not written; a WARNING or ERROR line is always written. Status reports that repeat every few seconds and success lines of scans. Remove a name from the list to get that line back. owner 2026-11-06, thin the logs)
LOG_QUIET_APP_PREFIXES = (
    "[LOUDNESS CHECK]",
    "[HEALTH THREADS]", "[HEALTH QUEUES]", "[HEALTH PROFILE]", "[HEALTH MEMORY]", "[HEALTH LOCKS]",
    "[HEALTH CPU]", "[HEALTH WORK]", "[HEALTH STALL]",
    "[GOVERNOR] status", "[GOVERNOR] gate held back", "[GOVERNOR] screen's own load",
    "[GOVERNOR] picture steady", "[GOVERNOR] frames over their time", "[GOVERNOR] stall gap",
    "[HUB CLOCK]", "[HUB MISS]", "[PICTURE BOX]", "[CHANNEL READY]", "[SETTINGS SAVE]",
)
# VALUES CHANGE HERE (app_log.txt: an INFO line of the scheduler that starts with [SCHEDULER] and holds one of these pieces of text is not written)
LOG_QUIET_SCHEDULER_PIECES = ("background probe stored", "is inactive (disabled)")
# VALUES CHANGE HERE (vlc-debug.log: a line holding one of these pieces of text is not written; VLC prints the blending lines for every picture it draws and they were nine tenths of the file; VLC error lines other than these are always written)
# VALUES CHANGE HERE (owner 2026-12-02, "we dont do that kinda debugging. it bogs things down": within each window of this many seconds, a line VLC writes again word for word goes into vlc-debug.log once, and at the window's end one "(VLC repeated "<line>" N more time(s) since <time>)" line takes the place of the rest)
VLC_LOG_REPEAT_WINDOW_SECONDS = 5.0
LOG_QUIET_VLC_PIECES = (
    "blend debug:", "video blending module", "blending YUVA to DXN failed", "blending RGBA to DXN failed",
    "picture might be displayed late", "auto hiding mouse cursor", "waiting decoder fifos to empty",
    "freetype debug:",
)
# VALUES CHANGE HERE (extra milliseconds the last picture is held and the sound stays muted after a CHANNEL CHANGE; it stays at 500 so the audio of the old channel, channel 03's second VLC player above all, never follows the viewer to the new one)
AUDIO_SYNC_HOLD_MS = 500
# VALUES CHANGE HERE (extra milliseconds the last picture is held and the sound stays muted when a show, a break clip or the return to the show changes media on the SAME channel; 0 = none, the new media goes in at once and the mute lifts at its first picture frame; owner 2026-11-06, 14.3)
SAME_CHANNEL_AUDIO_HOLD_MS = 0
END_PROXIMITY_MS = 2000
# VALUES CHANGE HERE (owner 2026-12-29, send_logs114: "move on to the next show and use the slow down/speed up by 2% to get you back on track", "this is only for the end of a movie off by a few secs": milliseconds before a file's known length within which the player's "ended" is the file's real end, so the next item opens at once instead of after the 2.2 s glitch check; the seconds left go to the 2% speed)
END_SHORT_MS = 10000
# VALUES CHANGE HERE (retro_tv_emulator._stream_dropped, owner 2026-12-31 send_logs124: a picture that stops with more than this many seconds of its file left, and more than this share of the file, did not finish: its stream dropped)
STREAM_DROP_LEFT_SECONDS = 45.0
STREAM_DROP_LEFT_SHARE = 0.08
# VALUES CHANGE HERE (main script, owner 2026-11-24 "commercial either cut audio off too soon at the end of the commercial or cut commercial short": when the clock moves to the next item while the file on screen has no more than this many milliseconds of its own left, it plays to its end and the next item opens from its first second, instead of being muted and cut)
CLOCK_SWITCH_FINISH_GRACE_MS = 1500
WEDGED_STOP_TIMEOUT_SECONDS = 5
PLAY_SEGMENTED_STOP_FAST_WAIT_SECONDS = 0.05
PRE_OPEN_DIMS_PROBE_BOUND_SECONDS = 0.35
SEEK_FRAME_READY_GRACE_MS = 600
SEEK_GUARD_TAIL_MARGIN_SECONDS = 5.0
# VALUES CHANGE HERE (when a clip reaches its real end and the schedule still has this many seconds or fewer left of the same clip's slot, the scheduler takes the next item at once instead of reopening the clip's last moment; owner 2026-11-28: a show that ends before its slot is never held, the next item plays in order; also how near a break's end the server catch-up looks for the next row)
SLOT_END_SKIP_SECONDS = 3.0
# VALUES CHANGE HERE (the most seconds into its slot the next item may be found when it starts after another ends; at or under this the item starts at its first second, so no commercial or bumper loses its opening to the open time; owner 2026-11-09; 0 = start where the clock is)
SLOT_START_GRACE_SECONDS = 0.3
PLAY_OPEN_ERROR_CHECK_SECONDS = 0.25
PLAY_OPEN_CONFIRM_WINDOW_SECONDS = 1.5
PLAY_OPEN_STOPPED_DEBOUNCE_SECONDS = 0.15
PLAY_OPEN_RETRY_DELAYS_SECONDS = (0.5, 1.0)
PLAY_RETRY_DRIVE_BAIL_AFTER = 2
STEREO_TOGGLE_MUTE_SECONDS = 0.2
# VALUES CHANGE HERE: dB added to the playing sound while Mono Audio is on, because VLC's mono mix plays quieter than the same stereo mix; raise it if mono is still quieter, lower it if mono is louder.
MONO_LOUDNESS_MAKEUP_DB = 6.0
# VALUES CHANGE HERE: seconds between two [PLAYBACK PULSE] lines in the log.
PLAYBACK_PULSE_EVERY_SECONDS = 10.0
UNPLAYABLE_STRIKE_THRESHOLD = 3
CHANNEL_FAILURE_MESSAGE_MS = 30000
DRIVE_LATCH_RETRY_SECONDS = 2.0
MISSING_DIAG_GAP_SECONDS = 60.0
MISSING_DIAG_LEVEL_WAIT_SECONDS = 3.0
DEAD_DRIVE_SWEEP_INTERVAL_MS = 2000
DVD_AUDIO_TRACK_COUNT_TTL_SECONDS = 1.0

# VALUES CHANGE HERE (main script, sound levels: the music volume multiplier and the quietest dB the stacked volume curve reaches (the channel 03 menu music); the Static sound level; dB a smoothed gain may sit above the show's floor)
MUSIC_GAIN = 1.0
STACKED_GAIN_MIN_DB = -48.0
# VALUES CHANGE HERE (owner 2026-12-01: "just use the same exact loudness scans for music as you do for shows. they take turns anyways": one loudness rule for shows, commercials and visualizer music; the dB the volume slider spans from its top to its bottom, and the dB added to every file so a file at the scan's target plays at slider 70 as loud as a typical show did before (VLC cubes its volume number, so the amplitude's cube root is handed to it))
VOLUME_SLIDER_RANGE_DB = -54.0
VOLUME_LEVEL_MAKEUP_DB = 10.8
SHOW_SMOOTH_TOLERANCE_DB = 0.3

# VALUES CHANGE HERE (main script, captions: seconds before a TV caption lookup is tried again)
TV_CAPTION_RETRY_SECONDS = 8.0

# VALUES CHANGE HERE (main script, picture and bezel drawing: seconds between checks of a bezel file for changes; pixels the channel number is nudged at the top; the menu's shrink inside each bezel and by default, and its extra shrink when warp is off; each bezel's channel LED box, gap, upward nudge, tilt, cover-up stretches and trims, cover-up nudge, text nudges, number scale, text scale and text gap, each with its default for a bezel not listed; the watermark's extra offset inside each bezel; how much of the frame an overlay border may fill and how much of the bezel's screen the picture may fill; CRT power-on: ms the picture grows, ms it settles, and its peak brightness; scan lines drawn on the screen)
TV_BORDER_MTIME_RECHECK_TTL_SECONDS = 2.0
CH_NUM_TOP_ALIGN_NUDGE_PX = -20
MENU_BEZEL_SHRINK = {
    "bezel":  (0.95, 0.95),
    "bezel1": (0.95, 0.95),
    "bezel2": (0.95, 0.95),
}
MENU_BEZEL_SHRINK_DEFAULT = (1.0, 1.0)
MENU_WARP_OFF_EXTRA_SHRINK = 0.97
BEZEL_CHANNEL_LED_FRAC = {
    "bezel":  (0.7010, 0.2402, 0.0676, 0.0776),
    "bezel1": (0.7801, 0.1191, 0.1263, 0.1282),
}
# VALUES CHANGE HERE (bezel number windows that are not measured from the picture because their glass is grey, not near-black; their listed numbers above are used)
BEZEL_LED_LISTED_ONLY = ()

# VALUES CHANGE HERE (the small square on the third bezel is a power light, not a number window: where it sits as fractions of the bezel image (left, top, width, height), and the red filter laid over it: (red, green, blue) added then multiplied)
BEZEL_POWER_LIGHT_FRAC = {
    "bezel2": (0.69495, 0.13173, 0.0231, 0.0354),
}
BEZEL_POWER_LIGHT_ADD_RGB = (170, 0, 0)
BEZEL_POWER_LIGHT_MULT_RGB = (255, 70, 70)
# VALUES CHANGE HERE (the lit bulb in the middle of the power light: its middle colour, its size as a share of the square's shorter side, and the dimmer ring colour around it)
BEZEL_POWER_LIGHT_BULB_RGB = (255, 95, 80)
BEZEL_POWER_LIGHT_BULB_FRAC = 0.34
BEZEL_POWER_LIGHT_HALO_RGB = (230, 25, 20)
# VALUES CHANGE HERE (how far each edge of the power light moves out past its square (positive) or in from it (negative), in image pixels: left, top, right, bottom; a part of a pixel tints the next row or column that part as strongly, or tints the edge row or column that much less)
BEZEL_POWER_LIGHT_EDGE_ADJUST_PX = (-2.0, 0.2, 0.2, -0.8)
# VALUES CHANGE HERE (extra edge moves for the power light on a holiday picture, added to the ones above, in base-picture pixels: left, top, right, bottom; negative shrinks that edge in)
BEZEL_POWER_LIGHT_HOLIDAY_EDGE_ADJUST_PX = {
    "christmas": (0.0, 0.0, -0.4, 0.0),
    "thanksgiving": (0.0, 0.0, -0.4, 0.0),
    "halloween": (0.0, -1.1, -0.9, 0.0),
}
# VALUES CHANGE HERE (holiday pictures of the third bezel are bigger and their little glass square sits a little differently: the base picture's measured glass square as fractions (left, top, width, height) and the base picture's width in pixels; a holiday picture's own glass square is found near that spot and the power light keeps the same place relative to it; the glass is low-colour and mid-dark: most colour spread allowed, darkest and brightest average level (the glass is dark at the top, so it starts below zero), and how far from the base spot to search as fractions of the picture's width and height)
BEZEL_GLASS_REFERENCE_FRAC = {
    "bezel2": (0.69537, 0.13031, 0.02313, 0.03824),
}
BEZEL_GLASS_REFERENCE_WIDTH = 1254
BEZEL_GLASS_COLOR_LIMITS = (50, -1, 130)
BEZEL_GLASS_SEARCH_MARGIN_FRAC = (0.03, 0.05)
BEZEL_CHANNEL_LED_GAP_FRAC = {
    "bezel":  0.28,
    "bezel1": 0.28,
}
BEZEL_CHANNEL_LED_GAP_FRAC_DEFAULT = 0.28
BEZEL_CHANNEL_LED_Y_NUDGE_FRAC = {
    "bezel":  0.0,
    "bezel1": 0.10,
}
BEZEL_CHANNEL_LED_Y_NUDGE_FRAC_DEFAULT = 0.0
BEZEL_CHANNEL_LED_TILT_DEG = {
    "bezel":  -2.0,
    "bezel1": -2.0,
}
BEZEL_CHANNEL_LED_TILT_DEG_DEFAULT = 0.0
BEZEL_CHANNEL_LED_HIDE_RIGHT_EXTEND_FRAC = {
    "bezel":  0.65,
    "bezel1": 0.0,
}
BEZEL_CHANNEL_LED_HIDE_RIGHT_EXTEND_FRAC_DEFAULT = 0.0
BEZEL_CHANNEL_LED_HIDE_LEFT_EXTEND_FRAC = {
    "bezel":  0.22,
    "bezel1": 0.0,
}
BEZEL_CHANNEL_LED_HIDE_LEFT_EXTEND_FRAC_DEFAULT = 0.0
BEZEL_CHANNEL_LED_HIDE_DOWN_EXTEND_FRAC = {
    "bezel":  0.65,
    "bezel1": 0.0,
}
BEZEL_CHANNEL_LED_HIDE_DOWN_EXTEND_FRAC_DEFAULT = 0.0
BEZEL_CHANNEL_LED_HIDE_BOTTOM_TRIM_FRAC = {
    "bezel":  0.061,
}
BEZEL_CHANNEL_LED_HIDE_BOTTOM_TRIM_FRAC_DEFAULT = 0.0
BEZEL_CHANNEL_LED_HIDE_RIGHT_TRIM_FRAC = {
    "bezel":  0.061,
}
BEZEL_CHANNEL_LED_HIDE_RIGHT_TRIM_FRAC_DEFAULT = 0.0
BEZEL_CHANNEL_LED_HIDE_LEFT_EXTRA_FRAC = {
    "bezel":  0.061,
    "bezel1": 0.241,
}
BEZEL_CHANNEL_LED_HIDE_LEFT_EXTRA_FRAC_DEFAULT = 0.0
BEZEL_CHANNEL_LED_HIDE_XY_NUDGE_PX = {
    "bezel1": (1, 1),
}
BEZEL_CHANNEL_LED_HIDE_XY_NUDGE_PX_DEFAULT = (0, 0)
BEZEL_CHANNEL_LED_TEXT_Y_NUDGE_PX = {
    "bezel":  2,
    "bezel1": -6,
}
BEZEL_CHANNEL_LED_TEXT_Y_NUDGE_PX_DEFAULT = 0
BEZEL_CHANNEL_LED_TEXT_X_NUDGE_PX = {
    "bezel":  0,
    "bezel1": -3,
}
BEZEL_CHANNEL_LED_TEXT_X_NUDGE_PX_DEFAULT = 0
BEZEL_SONG_CARD_LED_Y_NUDGE_PX = {
    "bezel":  4,
    "bezel1": 4,
}
BEZEL_SONG_CARD_LED_Y_NUDGE_PX_DEFAULT = 0
BEZEL_CHANNEL_LED_NUM_SCALE_FRAC = {
    "bezel":  1.0,
    "bezel1": 0.78,
}
BEZEL_CHANNEL_LED_NUM_SCALE_FRAC_DEFAULT = 1.0
BEZEL_CHANNEL_LED_TEXT_DISPLAY_SCALE_FRAC = {
    "bezel1": 0.9,
}
BEZEL_CHANNEL_LED_TEXT_DISPLAY_SCALE_FRAC_DEFAULT = 1.0
BEZEL_CHANNEL_LED_TEXT_GAP_ADJUST_PX = {
    "bezel1": -2,
}
BEZEL_CHANNEL_LED_TEXT_GAP_ADJUST_PX_DEFAULT = 0
WATERMARK_BEZEL_EXTRA_OFFSET = {
    "bezel":  (10, 10),
    "bezel1": (10, 10),
    "bezel2": (10, 10),
}
OVERLAY_BORDER_FIT_MARGIN = 0.85
BEZEL_PICTURE_FIT_MARGIN = 1.00
CRT_POWERON_EXPAND_MS = 680
CRT_POWERON_SETTLE_MS = 1000
CRT_POWERON_PEAK_ALPHA = 235
CRT_SCANLINE_TARGET_LINES = 240

# VALUES CHANGE HERE (main script, pan and scan: the motion grid's width and height; the least motion that counts; the frame difference that counts as a scene cut; ms between saves of a file's pan-and-scan memory to the library)
PAN_SCAN_GRID_W = 32
PAN_SCAN_GRID_H = 18
PAN_SCAN_MOTION_FLOOR = 0.006
PAN_SCAN_CUT_THRESHOLD = 0.09
PAN_SCAN_LIBRARY_SAVE_INTERVAL_MS = 8000

# VALUES CHANGE HERE (main script, start-up, file explorer, guide and key capture: the loading bar's centre, width and height on the loading art, and its font size; the boot progress weight of the steps that are not files; seconds the boot screen holds at 100 %; seconds between subsystem starts at boot; boot prewarm workers and seconds it waits for the settings; seconds probes get to finish at shutdown; the file explorer's title and toolbar heights; ms its left list is kept; half-hour steps the guide searches for the next show start; ms within which a second delivery of the same key press is ignored while a key is captured, and ms within which the same key from a second input path is ignored)
LOAD_BAR_CENTER_X = 1196
LOAD_BAR_CENTER_Y = 988
LOAD_BAR_WIDTH = 260
LOAD_BAR_HEIGHT = 12
LOAD_BAR_FONT_SIZE = 34
BOOT_READY_UNIT_WEIGHT = 15
BOOT_HOLD_AT_100_SECONDS = 0.5
BOOT_SUBSYSTEM_YIELD_SECONDS = 0.05
BOOT_PREWARM_WORKERS = 8
BOOT_PREWARM_SETTINGS_WAIT_SECONDS = 15.0
SHUTDOWN_PROBE_GRACE_SECONDS = 0.4
# VALUES CHANGE HERE (retro_tv_emulator.py, owner 2026-12-03, send_logs23: how many seconds after a close is asked for the app is ended if it has not closed by itself, after writing where its threads are)
QUIT_GIVE_UP_SECONDS = 10.0
FILE_EXPLORER_TITLE_H = 44
FILE_EXPLORER_TOOLBAR_H = 40
FILE_EXPLORER_LEFT_ITEMS_TTL_MS = 2000
# VALUES CHANGE HERE (file explorer sizes: the UP button's width, height and letter size inside the toolbar bar (the bar is 40 high, so the button stays under that), the folder and file name letter size in the list, and the folder name letter size in the left panels; the rows keep their heights)
FILE_EXPLORER_UP_W = 84
FILE_EXPLORER_UP_H = 36
FILE_EXPLORER_UP_FONT = 20
FILE_EXPLORER_ITEM_FONT = 25
FILE_EXPLORER_LEFT_ITEM_FONT = 21
GUIDE_TIME_STEP_MAX_SHIFTS = 8
# VALUES CHANGE HERE (guide highlight: how many seconds apart two drawings of the same show's start may be and still count as the same stop, so the highlight does not jump back when a start time drifts a fraction of a second)
GUIDE_STOP_MATCH_SECONDS = 2.0
# VALUES CHANGE HERE (guide highlight: a show the window edge cuts down to fewer half-hour columns than this is a sliver; the highlight stops before it and the next press scrolls it in)
GUIDE_MIN_VISIBLE_COLUMNS = 0.4
# VALUES CHANGE HERE (media.py warnings: the same warning for the same file is written once, then not again until this many seconds have passed)
MEDIA_WARNING_REPEAT_SECONDS = 600.0
# VALUES CHANGE HERE (the main loop: one slow-frame warning is written at most this often, with a count of the slow frames that came with it)
FRAME_GAP_LOG_GAP_MS = 10000
# VALUES CHANGE HERE (captions: a guard that holds captions back this long on one channel is written to the log once)
CAPTION_BLOCKED_WARN_MS = 15000
# VALUES CHANGE HERE (guide highlight: the seconds the drawn highlight time is nudged forward so a show start that drifted just past it still holds the highlight)
GUIDE_HIGHLIGHT_NUDGE_SECONDS = 0.75
KEY_CAPTURE_SAME_PRESS_MS = 250
KEY_CAPTURE_SECOND_PATH_MS = 600


# ============================================================================
# SECTION: Silent files
# ============================================================================
# WARNING: owner 2026-11-26 (from the earlier request): "if its been run and had no audio to adjust even if it had a track, its the file and should be removed. that way i dont have to check it in vlc ... if it comes through no volume on the app i know its the app bc if it was the file, it got removed".
# VALUES CHANGE HERE: the loudness at or under which a file counts as having no sound to adjust (-60 LUFS is far below anything a viewer can hear), and how many scans in a row must find an audio track with nothing measurable before the file is removed (one drive hiccup never removes a good file).
LOUDNESS_SILENT_LUFS = -60.0
LOUDNESS_NO_STATS_REMOVE_AFTER = 2
# WARNING: owner 2026-12-20 ("there is still this one commercial with no audio that keeps playing" ... "its the one that got the max gain adjustment and still could hear nothing"): 90s Commercials - S02.E39 measured -29.2 LUFS on its two sides, but its sides cancel when mixed into one (out of phase), so a one-speaker TV and the caption listener heard nothing.
# VALUES CHANGE HERE: how many LU quieter the one-speaker mix (left plus right, halved) must be than the two sides for a file's sound to count as cancelling out (a normal stereo file is 3 to 6 LU quieter), and the longest file in seconds this check is run on (commercials and other short files; the whole file is read)
LOUDNESS_MONO_CANCEL_LU = 12.0
LOUDNESS_MONO_CHECK_MAX_SECONDS = 180.0
# VALUES CHANGE HERE (media.one_sided and the program's channel mode, owner 2026-12-24: "funny enough if this is the commercial, its audio is fine outside the app. but ive always had issues with no audio in the app for this commercial"; 90s Commercials - S01.E38 has its sound in the right channel only, the left at -77 dB): how many LU quieter one side must be than the other for a file to play its loud side through both speakers, and the dB taken off while it does (the same sound on two speakers measures 3 dB louder than on one)
LOUDNESS_ONE_SIDE_LU = 20.0
LOUDNESS_ONE_SIDE_BOTH_SPEAKERS_DB = 3.0


# ============================================================================
# SECTION: Cache manager (cache_manager.py)
# ============================================================================
# WARNING: owner 2026-11-26: "make sure we are not going to build up and crash over time from maxing out the memory. this is meant to run for as long as you want"; every cache, memo and temp file is held to these limits.
# VALUES CHANGE HERE: how often the manager sweeps, the entry limits of the in-memory memos (one entry per file, one per show, small lookups), how long a temp file may sit before it counts as left behind, the size caps of the logs and the extracted ROM folder, and how often the manager writes its one sizes line.
CACHE_SWEEP_SECONDS = 600.0
CACHE_PATH_MEMO_MAX = 50000
CACHE_SHOW_MEMO_MAX = 2000
CACHE_SMALL_MEMO_MAX = 256
CACHE_SHOW_MEMO_MAX_AGE_SECONDS = 21600.0
CACHE_TEMP_STRAY_MAX_AGE_SECONDS = 21600.0
CACHE_LOG_FILE_MAX_BYTES = 20971520
CACHE_EXTRACTED_ROMS_MAX_BYTES = 4294967296
# VALUES CHANGE HERE (owner 2026-11-27: the program and the server service warn, in the log and on screen or in the tray menu, while the drive holding the program has less than this free; the log line repeats at most this often)
DISK_LOW_FREE_BYTES = 5368709120
DISK_LOW_WARN_EVERY_SECONDS = 3600.0
# VALUES CHANGE HERE (owner 2026-11-27: the compressed copies of music made for the music channel are kept up to this many bytes; the ones played longest ago go first)
CACHE_COMPRESSOR_BAKES_MAX_BYTES = 2147483648
CACHE_REPORT_SECONDS = 3600.0
CACHE_GAME_MUSIC_SOUNDS_KEPT = 3


# ============================================================================
# SECTION: Colours (read by retro_tv_emulator.py; ui.py and game_deck.py share the names that mean the same colour)
# ============================================================================

# VALUES CHANGE HERE (screen fills: the near-black every picture area is filled with (never pure black, which is the game overlay's see-through colour), the grey shown while a channel changes or buffers, and the guide preview's fill when it cannot draw)
COLOR_SCREEN_BLACK = (1, 1, 1)
# VALUES CHANGE HERE (game_deck.py, owner 2026-11-23: channel 03's screen with no background picture of its own takes the menus' theme: the menu background colour, and a border round the edges in the border colour this many pixels thick on a 680-pixel-tall screen, scaled with the screen)
CH03_BACKDROP_BORDER_PX = 3
# VALUES CHANGE HERE (game_deck.py, channel 03 border, owner 2026-11-23 and 2026-11-24: the gap in pixels at a 680-pixel-high screen between the screen edges and the inner border, the same on all four sides, so some background colour shows evenly outside it; the control hints sit inside it)
CH03_BACKDROP_EDGE_GAP_PX = 14
COLOR_TRANSITION_GREY = (15, 15, 15)
# VALUES CHANGE HERE (the buffer wheel: the colour of the wedge that picks out one bar to light; white keeps the bar's own chrome shading under the highlight colour)
COLOR_BUFFER_WHEEL_WEDGE = (255, 255, 255, 255)
COLOR_GUIDE_PREVIEW_ERROR_FILL = (40, 40, 40)

# VALUES CHANGE HERE (loading screen: the fill when there is no loading art, the loading bar's track and its green bar and percentage)
COLOR_LOADING_EMPTY_BG = (5, 5, 5)
COLOR_LOADING_BAR_TRACK = (20, 30, 20)
COLOR_LOADING_GREEN = (0, 255, 128)

# VALUES CHANGE HERE (text shared by the menus and popups: white, the gold of a warning headline and the red of a warning line)
COLOR_TEXT_WHITE = (255, 255, 255)
COLOR_ARCADE_GOLD = (255, 220, 0)
COLOR_ACTION_RED = (255, 60, 60)

# VALUES CHANGE HERE (banners and overlays: the text, fill and edge of the red status banner, the caption colour when a caption names none, the volume bar's track, and the screensaver's stand-in picture)
COLOR_BANNER_TEXT = (255, 255, 255)
COLOR_BANNER_FILL = (120, 20, 20, 210)
COLOR_BANNER_EDGE = (255, 90, 90, 255)
# VALUES CHANGE HERE (the green status banner for good news, such as the server's folders being shared: its fill and edge)
COLOR_BANNER_GOOD_FILL = (20, 100, 40, 210)
COLOR_BANNER_GOOD_EDGE = (90, 220, 120, 255)
COLOR_CAPTION_DEFAULT = (255, 255, 255)
COLOR_VOLUME_OSD_TRACK = (80, 80, 80)
COLOR_SCREENSAVER_FALLBACK = (255, 255, 255, 200)

# VALUES CHANGE HERE (file explorer: grey and locked-file text, the toolbar and footer, the Up button, the path box and its edge, dividers and lines, section headers and their text, item text, the scroll track, the tint on every other row, selected-row text, the Add buttons and their hover, the remove-location sign, its hover and hover tint, the Cancel, Remove, Done buttons and hovers, the warning banner and the busy dim)
COLOR_FE_TEXT_GREY = (150, 150, 150)
COLOR_FE_LOCKED = (255, 170, 60)
COLOR_FE_BAR_BG = (10, 10, 10)
COLOR_FE_UP_BUTTON = (40, 40, 40)
COLOR_FE_PATH_BG = (18, 18, 18)
COLOR_FE_PATH_EDGE = (60, 60, 60)
COLOR_FE_DIVIDER = (50, 50, 50)
COLOR_FE_COLUMN_HEADER_BG = (15, 15, 15)
COLOR_FE_LINE = (45, 45, 45)
COLOR_FE_SECTION_HEADER_BG = (8, 8, 8)
COLOR_FE_SECTION_HEADER_TEXT = (100, 100, 100)
COLOR_FE_ITEM_TEXT = (200, 200, 200)
COLOR_FE_SCROLL_TRACK = (28, 28, 28)
COLOR_FE_ALT_ROW_TINT = (255, 255, 255, 8)
COLOR_FE_SELECTED_TEXT = (200, 225, 255)
COLOR_FE_ADD_BUTTON_HOVER = (40, 80, 150)
COLOR_FE_ADD_BUTTON = (25, 50, 95)
COLOR_FE_REMOVE_LOCATION_HOVER = (255, 120, 120)
COLOR_FE_REMOVE_LOCATION = (130, 70, 70)
COLOR_FE_REMOVE_LOCATION_HOVER_TINT = (180, 40, 40, 90)
COLOR_FE_CANCEL_HOVER = (210, 50, 50)
COLOR_FE_CANCEL = (80, 20, 20)
COLOR_FE_REMOVE_BUTTON_HOVER = (200, 100, 30)
COLOR_FE_REMOVE_BUTTON = (100, 50, 10)
COLOR_FE_DONE = (20, 70, 20)
COLOR_FE_BANNER_BG = (150, 30, 30)
COLOR_FE_BUSY_DIM = (0, 0, 0, 90)

# VALUES CHANGE HERE (game_deck.py, the colours a list or caption text can be set to in the menu, by name)
GAME_LIST_TEXT_COLORS = {
    "white":  (255, 255, 255),
    "black":  (0, 0, 0),
    "red":    (220, 60, 60),
    "orange": (230, 140, 40),
    "yellow": (230, 210, 60),
    "green":  (80, 220, 120),
    "blue":   (80, 140, 230),
    "purple": (170, 90, 220),
}

# VALUES CHANGE HERE (game_deck.py, stick deadzone screen: the stick ring's fill and edge, the deadzone ring, the threshold lines, the raw stick dot and text, and the grey of a label that is not highlighted)
COLOR_GAME_STICK_RING_FILL = (25, 38, 62)
COLOR_GAME_STICK_RING_EDGE = (90, 90, 110)
COLOR_GAME_STICK_DEADZONE_RING = (200, 160, 40)
COLOR_GAME_STICK_THRESHOLD_LINE = (70, 110, 160)
COLOR_GAME_STICK_RAW = (150, 150, 165)
COLOR_GAME_LABEL_GREY = (180, 180, 180)

# VALUES CHANGE HERE (game_deck.py, switches, sliders and buttons on the game screens: a switch or slider that is on and off, the help line, the off red, the plain button blue and the confirm blue)
COLOR_GAME_SWITCH_ON = (40, 167, 69)
COLOR_GAME_SWITCH_OFF = (45, 65, 100)
COLOR_GAME_HINT_TEXT = (120, 120, 140)
COLOR_GAME_OFF_RED = (220, 53, 69)

# VALUES CHANGE HERE (game_deck.py, player number boxes: a connected and an empty player, one waiting for a new controller, the number on a lit box, on a connected one and on an empty one)
COLOR_GAME_PLAYER_BOX_CONNECTED = (70, 70, 95)
COLOR_GAME_PLAYER_BOX_EMPTY = (35, 35, 45)
COLOR_GAME_PLAYER_BOX_ARMED = (200, 160, 30)
COLOR_GAME_PLAYER_TEXT_LIT = (20, 20, 20)
COLOR_GAME_PLAYER_TEXT_CONNECTED = (200, 200, 210)
COLOR_GAME_PLAYER_TEXT_OFF = (90, 90, 95)

# VALUES CHANGE HERE (game_deck.py, controller mapping screen: the missing-wireframe box fill, edge, headline and hint, a value box while it waits for a press and normally, a value box edge, the line and dot to the button on the picture, the controller pick button, and the remap help line)
COLOR_GAME_WIREFRAME_MISSING_FILL = (40, 50, 40)
COLOR_GAME_WIREFRAME_MISSING_EDGE = (60, 80, 60)
COLOR_GAME_WIREFRAME_MISSING_TEXT = (100, 120, 100)
COLOR_GAME_WIREFRAME_MISSING_HINT = (60, 80, 60)
COLOR_GAME_VALUE_BOX_ACTIVE = (90, 30, 30)
COLOR_GAME_VALUE_BOX = (60, 60, 80)
COLOR_GAME_VALUE_BOX_EDGE = (120, 120, 140)
COLOR_GAME_HOTSPOT_LINE = (60, 200, 90)
COLOR_GAME_HOTSPOT_DOT = (90, 255, 130)
COLOR_GAME_PICK_BUTTON = (45, 45, 55)
COLOR_GAME_REMAP_HINT = (120, 120, 60)

# VALUES CHANGE HERE (game_deck.py, ROM list and loading screens: warning text, the loading message, bar track and percentage, a console arrow that cannot switch, the no-files line, a missing ROM selected and not selected, the busy dim, the popup help line, the in-game message text and the controller-disconnected banner fill)
COLOR_GAME_WARNING_TEXT = (255, 90, 90)
# VALUES CHANGE HERE (Games: a console that can use a BIOS (PSX) launched with no BIOS set up shows a red banner; False still starts the game with the core's built-in BIOS, True shows the banner and does not start it)
GAME_NO_BIOS_BLOCKS_LAUNCH = False
COLOR_GAME_LOADING_TEXT = (150, 150, 150)
COLOR_GAME_LOADING_BAR_TRACK = (22, 22, 22)
COLOR_GAME_LOADING_PERCENT = (80, 80, 80)
COLOR_GAME_ARROW_DISABLED = (90, 90, 90)
COLOR_GAME_NO_FILES_TEXT = (200, 80, 80)
COLOR_GAME_MISSING_ROM_SELECTED = (255, 150, 90)
COLOR_GAME_MISSING_ROM = (200, 100, 60)
COLOR_GAME_BUSY_DIM = (0, 0, 0, 90)
COLOR_GAME_POPUP_HINT = (160, 160, 160)
COLOR_GAME_OSD_TEXT = (255, 255, 180)
COLOR_GAME_DISCONNECT_FILL = (120, 20, 20, 225)

# VALUES CHANGE HERE (ui.py, menu buttons and rows: a plain button, a greyed one and its text, a blue button and its dimmed form while another capture runs, the button blue that is on and its edge, a button that is off, the off red and on green of a switch, a switch that is off and greyed, the switch track when off, and a row that is off)
COLOR_MENU_BUTTON = (40, 78, 145)
COLOR_MENU_BUTTON_GREYED = (32, 32, 40)
COLOR_MENU_TEXT_GREYED = (105, 105, 115)
COLOR_MENU_BUTTON_BLUE = (40, 78, 145)
COLOR_MENU_BUTTON_BLUE_DIM = (32, 58, 105)
COLOR_MENU_ON_BLUE = (40, 100, 180)
COLOR_MENU_ON_BLUE_EDGE = (60, 140, 220)
# VALUES CHANGE HERE (owner 2026-12-10, Channels tab: the face of the channel on air's tile is grey, its rim stays blue, "no keep the border blue, i want the black center to go grey"; the green highlight border and the green scan bar still show on it)
COLOR_CHANNEL_ON_AIR = (70, 70, 76)
COLOR_MENU_OFF_BUTTON = (35, 45, 60)
COLOR_MENU_OFF_RED = (220, 53, 69)
COLOR_MENU_ON_GREEN = (40, 167, 69)
# VALUES CHANGE HERE (ui.py, the commercials and holiday sub-menus, owner 2026-11-03: the rows are this share of the menu width, centred side to side, with this gap in pixels between rows, and the block of rows sits centred between the title and the bottom buttons)
SUB_MENU_ROW_WIDTH_SHARE = 0.6
SUB_MENU_ROW_GAP_PX = 40

# VALUES CHANGE HERE (one look for the same kind of button everywhere, owner 2026-11-03: Close and No the same red; Clear Media a darker red; Yes green; every add-media button a darker green than Yes)
COLOR_BUTTON_CLOSE = (220, 53, 69)
COLOR_BUTTON_NO = (220, 53, 69)
COLOR_BUTTON_YES = (40, 167, 69)
COLOR_BUTTON_CLEAR = (130, 28, 38)
COLOR_BUTTON_ADD = (22, 100, 42)
# VALUES CHANGE HERE (the small Add box beside a toggle: watermark Add and the game music Add, owner 2026-11-03: black)
COLOR_BUTTON_TOGGLE_ADD = (0, 0, 0)
# VALUES CHANGE HERE (the audio track button of every channel, owner 2026-11-03: yellow and the dark text on it; while it cannot be used it takes the same greyed look as every other button)
COLOR_BUTTON_AUDIO_TRACK = (230, 190, 40)
COLOR_BUTTON_AUDIO_TRACK_TEXT = (20, 20, 20)
# VALUES CHANGE HERE (where the shared buttons sit in every settings menu and popup: Close at the bottom right, Clear Media at the bottom left, as (inset from the panel side, up from the panel bottom, width, height); Yes left and No right of the popup's centre by the offset, both the given size)
MENU_CLOSE_BUTTON_PLACE = (25, 52, 110, 40)
MENU_CLEAR_BUTTON_PLACE = (25, 52, 240, 40)
# VALUES CHANGE HERE (ui.py, Advanced Settings: pixels between the version label and the Send Logs button under it)
MENU_VERSION_ABOVE_GAP_PX = 6
# VALUES CHANGE HERE (ui.py, Advanced Settings: the Send Logs button is as wide as its longest label plus this padding on each side, and this many pixels from the left edge of the panel; the version is centred above it)
MENU_SEND_LOGS_PAD_PX = 14
MENU_SEND_LOGS_INSET_PX = 12
# VALUES CHANGE HERE (ui.py, the title of every settings menu and sub-menu: the text size, how far below the top of the panel it sits, how far below the text the gold underline sits and how thick it is, in pixels)
MENU_TITLE_FONT_SIZE = 24
MENU_TITLE_TOP_PX = 10
MENU_TITLE_UNDERLINE_GAP_PX = 2
MENU_TITLE_UNDERLINE_THICKNESS_PX = 2
POPUP_YES_NO_OFFSET = 100
POPUP_YES_NO_SIZE = (110, 36)
# VALUES CHANGE HERE (ui.py popup body text and retro_tv_emulator.py busy/update bar: the body text of the Yes/No popups starts at this size and may shrink to the minimum, which is the smallest text the menus use so a CRT can read it (the popup grows wider instead of shrinking the text further); the busy bar's text size, its smallest width, its height and its bar height)
POPUP_BODY_FONT_START = 19
# VALUES CHANGE HERE (every menu, sub menu and pop-up, owner 2026-12-25: "make sure all new stuff added is respecing our minimum text size for visibility on crt tvs"): the smallest text any menu draws, in the menu's design pixels; text that does not fit at it is wrapped or cut, never drawn smaller
MENU_MIN_FONT_PX = 17
# VALUES CHANGE HERE (ui.py controller pick pop-ups, owner 2026-12-25: the minimum text size): pixels kept clear between a pop-up's widest line and each side of its box when the box widens to fit the line
POPUP_TEXT_MARGIN_PX = 24
# VALUES CHANGE HERE (ui.py DVD Button Mapping, owner 2026-12-25: "so the longest text fits"): pixels kept clear between the widest key name and each side of its key box; every key box takes that width
DVD_MAP_KEY_BOX_PAD_PX = 12
# VALUES CHANGE HERE: the room each side of the words on the Reset to Default button of the remapping windows
RESET_BUTTON_PAD_PX = 22
POPUP_BODY_FONT_MIN = MENU_MIN_FONT_PX
# VALUES CHANGE HERE (ui.py: the pixels a Yes/No popup grows by for each body line past its third, so the buttons sit under the last line)
POPUP_BODY_EXTRA_LINE_PX = 24
BUSY_OVERLAY_FONT = 22
BUSY_OVERLAY_MIN_WIDTH = 440
BUSY_OVERLAY_HEIGHT = 120
BUSY_OVERLAY_BAR_HEIGHT = 20
# VALUES CHANGE HERE (ui.py Server Menu: the size of the Server and User button text and of the server names and side buttons, in pixels; the smallest menu text is 17)
MENU_LABEL_FONT_PX = 22
MENU_BUTTON_FONT_PX = 19
COLOR_MENU_SWITCH_OFF = (45, 65, 100)
COLOR_MENU_SWITCH_GREYED = (35, 35, 45)
COLOR_MENU_TRACK_OFF = (55, 55, 60)

# VALUES CHANGE HERE (ui.py, menu text: a value in mint, grey for a disabled label, a lighter disabled grey, the off-label grey, dim text, help lines, the warning red, the flash message red, the last-item grey, text on a lit box, the section label, and greyed text and its focused form)
COLOR_MENU_VALUE_MINT = (200, 255, 200)
COLOR_MENU_DISABLED_GREY = (100, 100, 100)
COLOR_MENU_TEXT_DISABLED_LIGHT = (140, 140, 140)
COLOR_MENU_OFF_LABEL_GREY = (110, 110, 110)
COLOR_MENU_DIM_TEXT = (150, 160, 180)
COLOR_MENU_HINT_TEXT = (120, 120, 140)
COLOR_MENU_WARNING_RED = (255, 80, 80)
COLOR_MENU_FLASH_TEXT = (255, 90, 90)
COLOR_MENU_LAST_ITEM_TEXT = (90, 90, 90)
COLOR_MENU_TEXT_ON_LIT = (20, 20, 20)
COLOR_MENU_SECTION_LABEL = (120, 120, 120)
COLOR_MENU_TEXT_GREYED_LILAC = (130, 130, 150)
COLOR_MENU_TEXT_GREYED_FOCUS = (160, 160, 175)

# VALUES CHANGE HERE (ui.py, menu boxes and edges: the value box, a swatch edge, a greyed edge, the dim grey box, the padlock, a locked switch's on colour and knob, a greyed knob, a greyed toggle and its edge, and the holiday row)
COLOR_MENU_VALUE_BOX = (10, 10, 10)
COLOR_MENU_SWATCH_EDGE = (90, 90, 100)
COLOR_MENU_EDGE_GREYED = (45, 45, 55)
COLOR_MENU_DIM_GREY = (60, 60, 80)
COLOR_MENU_PADLOCK = (80, 80, 80)
COLOR_MENU_LOCKED_SWITCH_ON = (55, 90, 55)
COLOR_MENU_LOCKED_SWITCH_KNOB = (130, 130, 130)
COLOR_MENU_KNOB_GREYED = (80, 80, 90)
COLOR_MENU_TOGGLE_GREYED = (22, 22, 30)
COLOR_MENU_TOGGLE_GREYED_EDGE = (150, 150, 170)

# VALUES CHANGE HERE (ui.py, clear buttons and key capture: the clear button, its text and dimmed form, a key box that clashes with another key and its text, and a key box waiting for a press)
COLOR_MENU_KEY_CONFLICT_FILL = (120, 20, 20)
COLOR_MENU_KEY_CONFLICT_TEXT = (255, 100, 100)
COLOR_MENU_KEY_CAPTURE_FILL = (90, 30, 30)

# VALUES CHANGE HERE (ui.py, cards, radio buttons and the server picker: a card, its edge, a greyed card and edge, card text and greyed card text, an unnamed slot, a pending delete, the radio fill, edge and selected edge, the server-not-found line, a locked cell, its text and edge, the SERVER label, the lock dim and lock text)
COLOR_MENU_CARD = (35, 45, 65)
COLOR_MENU_CARD_EDGE = (90, 90, 110)
COLOR_MENU_CARD_GREYED = (24, 27, 34)
COLOR_MENU_CARD_EDGE_GREYED = (60, 62, 70)
COLOR_MENU_CARD_TEXT = (210, 210, 220)
COLOR_MENU_CARD_TEXT_GREYED = (95, 97, 105)
COLOR_MENU_UNNAMED_TEXT = (110, 112, 120)
COLOR_MENU_DELETE_ARMED = (60, 25, 25)
COLOR_MENU_RADIO_FILL = (15, 15, 20)
COLOR_MENU_RADIO_EDGE = (140, 140, 160)
COLOR_MENU_RADIO_SELECTED_EDGE = (90, 160, 230)
COLOR_MENU_NO_SERVER_TEXT = (200, 160, 60)
# VALUES CHANGE HERE: how bright a server channel's button is in the channel list compared with a normal channel button (1.0 = the same, lower = duller); the same colour, just dimmer, with SERVER stamped on it.
CHANNEL_SERVER_CELL_BRIGHTNESS = 0.6
# VALUES CHANGE HERE (owner 2026-12-10, Channels tab tiles like the Games tab's: the tile's corner round, the black face's gap inside the rim, the light's distance from the top right corner and its size, in pixels)
CHANNEL_TILE_RADIUS = 6
CHANNEL_TILE_FACE_INSET = 6
CHANNEL_TILE_LIGHT_INSET = 18
CHANNEL_TILE_LIGHT_RADIUS = 5

# VALUES CHANGE HERE: when the show or song under an open Loudness Gain row changes, the row blinks for this many milliseconds and cannot be changed, then shows the new file's gain; and how long each blink on or off lasts.
GAIN_CHANGE_BLINK_MS = 3000
GAIN_BLINK_HALF_PERIOD_MS = 250

# VALUES CHANGE HERE: how dark a greyed channel-sub-menu button is (each colour channel of the grey picture is multiplied by this out of 255; lower is darker).
LOCK_GREY_MULTIPLY = (140, 140, 140)

# VALUES CHANGE HERE: how many numbers the Kiosk PIN has.
KIOSK_PIN_LENGTH = 4
# VALUES CHANGE HERE (owner 2026-12-02: the text file in the main folder that holds the Kiosk PIN; open it to read the PIN, delete it to clear the PIN and turn Kiosk off at the next start or the next press of the Kiosk row)
KIOSK_PIN_FILE_NAME = "Kiosk Password.txt"
COLOR_MENU_LOCKED_CELL = (48, 48, 55)
COLOR_MENU_LOCKED_TEXT = (150, 150, 160)
COLOR_MENU_EDGE_LOCKED = (145, 145, 155)
COLOR_MENU_SERVER_LABEL = (175, 175, 185)
# VALUES CHANGE HERE (ui.py Channels tab, owner 2026-12-25: a server channel's label on the channel name's line (owner chose "SRV" at the menu minimum over a 10 px SERVER): its words, its largest and smallest text size, and the gap in pixels between the face edge, the name, SERVER and the light)
CHANNEL_SERVER_LABEL_TEXT = "SRV"
CHANNEL_SERVER_LABEL_MAX_PX = 19
CHANNEL_SERVER_LABEL_MIN_PX = MENU_MIN_FONT_PX
CHANNEL_SERVER_LABEL_GAP_PX = 6
COLOR_MENU_LOCK_DIM = (0, 0, 0, 145)
COLOR_MENU_LOCK_TEXT = (190, 190, 200)

# VALUES CHANGE HERE (ui.py, game, DVD and save profile rows: the player square, the player row, the disc edge and greyed disc, disc text that is off, the profile box focused and not and its edge, a step focused and its edge, the splash file name when splash is off, the dot ring and edge)
COLOR_MENU_PLAYER_SQUARE = (80, 220, 120)
COLOR_MENU_PLAYER_ROW = (25, 35, 55)
COLOR_MENU_DISC_EDGE = (40, 60, 90)
COLOR_MENU_DISC_GREYED = (20, 20, 28)
COLOR_MENU_DISC_TEXT_OFF = (120, 120, 130)
COLOR_MENU_PROFILE_FOCUS = (30, 50, 30)
COLOR_MENU_PROFILE = (20, 30, 50)
COLOR_MENU_PROFILE_EDGE = (50, 70, 100)
COLOR_MENU_STEP_FOCUS = (34, 34, 46)
COLOR_MENU_STEP_FOCUS_EDGE = (110, 110, 125)
COLOR_MENU_SPLASH_FILE_OFF = (75, 75, 82)
COLOR_MENU_DOT_RING = (170, 255, 195)
COLOR_MENU_DOT_EDGE = (90, 150, 220)

# VALUES CHANGE HERE (ui.py, popups and the DVD button-mapping popup: the hint line, the sub line and its dimmer form, the check box, and the mapping popup's off red, panel and key box)
COLOR_MENU_POPUP_HINT = (160, 160, 160)
COLOR_MENU_POPUP_SUBTEXT = (200, 200, 210)
COLOR_MENU_POPUP_SUBTEXT_DIM = (140, 140, 150)
COLOR_MENU_CHECKBOX = (200, 200, 200)
COLOR_MENU_DVD_MAP_PANEL = (16, 22, 40)
COLOR_MENU_DVD_MAP_KEY = (12, 16, 30)

# VALUES CHANGE HERE (visualizers.py: the Equalizer Grid's bottom, middle and top colours and its falling peak dot, and how much of the Glow Braid trail fades each frame (the last number, 0 to 255; bigger fades faster))
COLOR_VIS_EQ_BOTTOM = (255, 60, 170)
COLOR_VIS_EQ_MID = (0, 210, 220)
COLOR_VIS_EQ_TOP = (210, 230, 60)
COLOR_VIS_EQ_PEAK = (255, 240, 80)
COLOR_VIS_GLOW_BRAID_FADE = (0, 0, 0, 16)

# VALUES CHANGE HERE (the theme used when the saved theme cannot be read: menu colour, background and text)
DEFAULT_THEME = {'ui': (0, 255, 128), 'bg': (10, 15, 30), 'text': (255, 255, 255)}

# VALUES CHANGE HERE (media.py, the menu themes by name: menu colour, background and text; DefaultBlueGreen is the theme above)
COLOR_THEMES = {
    "DefaultBlueGreen": dict(DEFAULT_THEME),
    "Classic Amber": {"ui": (255, 170, 0), "bg": (15, 10, 0), "text": (240, 220, 180)},
}

# ============================================================================
# SECTION: Picture shapes
# ============================================================================
# VALUES CHANGE HERE (the picture shapes Normal (Fit to Screen) lays a picture out as, widest first: 2.39 scope film, 2:1, 16:9, 3:2, 4:3, 1:1 square, 4:5 portrait, 9:16 phone; a picture takes the nearest one, so the most any common picture is stretched or squeezed is about 9 %)
# WARNING: a shape wider than halfway between 4:3 and 16:9 is drawn on the whole Bezel screen with Bezel on, a narrower one in the true 4:3 box (_bezel_video_wants_tube_fit); a new shape goes with the group of the one it sits nearest.
PICTURE_STANDARD_ASPECTS = (2.39, 2.0, 16.0 / 9.0, 3.0 / 2.0, 4.0 / 3.0, 1.0, 4.0 / 5.0, 9.0 / 16.0)


# ============================================================================
# SECTION: Game picture shapes
# ============================================================================
# VALUES CHANGE HERE (the shape a console's picture is laid out as in Normal, width divided by height; a console not listed keeps the shape of its own frame)
GAME_DISPLAY_ASPECTS = {"NES": 4.0 / 3.0, "SNES": 4.0 / 3.0}
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-17 "add in one called forced 4:3": the shape every game is drawn in with Game Screen Mode Forced 4:3)
GAME_FORCED_ASPECT = 4.0 / 3.0


# ============================================================================
# SECTION: Picture box before the show
# ============================================================================
# VALUES CHANGE HERE (media.py, the Video tab's picture adjustments done inside VLC, owner 2026-11-03 option 1: degrees of hue turned for each Tint step away from 50; VLC sharpen strength for each Sharpness step above 50; VLC blur strength (sigma) for each Sharpness step below 50)
VLC_TINT_HUE_DEGREES_PER_STEP = 0.6
VLC_SHARPEN_SIGMA_PER_STEP = 0.02
VLC_BLUR_SIGMA_PER_STEP = 0.02

# VALUES CHANGE HERE (retro_tv_emulator.py, N16 owner 2026-11-03: a station file whose open waited at least this many seconds after its start position was worked out (picture box, size probe, stop) opens that much further in, so it joins where the clock is)
OPEN_WAIT_JOIN_CLOCK_MIN_SECONDS = 0.5

# VALUES CHANGE HERE (main script, streamed opens, owner 2026-12-01 "do recommended for tv guide", then "sure" for channel changes: a streamed file that follows the clock opens this far ahead of it, the middle of the last this-many streamed opens' waits from the open to the picture, never more than the most in seconds)
STREAM_OPEN_LEAD_SAMPLES = 5
STREAM_OPEN_LEAD_MAX_SECONDS = 8.0

# VALUES CHANGE HERE
PICTURE_BOX_PRE_SHOW_BUDGET_S = 8.0
# VALUES CHANGE HERE (main script, before a server's file is shown on a User PC: the most seconds to wait for its picture box; a slower scan lands behind the picture)
PICTURE_BOX_SERVER_FILE_BUDGET_S = 1.5
PICTURE_BOX_PRE_SHOW_PARALLEL = 6

# VALUES CHANGE HERE (next-item prep: when a file starts on the channel on air, the picture boxes of the next this-many items of its block are scanned ahead, nearest first, as priority work, so each one opens without a picture-box wait; on a PC whose plan runs first-start scans in sequence it first waits up to the wait seconds for the playing file's own first-start scans)
NEXT_ITEM_PREP_ITEMS = 3
NEXT_ITEM_PREP_FIRST_START_WAIT_SECONDS = 60.0
# VALUES CHANGE HERE (N16 owner 2026-11-03: when the next items are a commercial break, the look-ahead keeps going through the whole break and the item after it, up to this many items in all; while a break is on or next it does not wait for the playing file's first-start scans, since its items are seconds apart)
NEXT_ITEM_PREP_BREAK_MAX_ITEMS = 12
# VALUES CHANGE HERE (server-streamed channels only: when a server's schedule arrives, a file of the channel on screen that does not play through the relay is read this many megabytes in from where it is airing, given up after this many seconds, so its open finds it on the server's disk cache; a relay file starts its buffer at the tune instead (plan step C1 took out the next-item read ahead it shared these numbers with, the relay's next-item buffer does that))
SERVER_AIRING_WARM_HEAD_MB = 16
SERVER_AIRING_WARM_MAX_SECONDS = 20.0
# VALUES CHANGE HERE (server-streamed channels only: every other streamed channel's airing file that does not play through the relay has its header and index read (SERVER_CHANNEL_WARM_INDEX_*), one file at a time, each read given up after this many seconds, with this pause between files; owner 2026-11-28 (B0, plan step C1): no other channel's airing position is read any more)
SERVER_CHANNEL_WARM_MAX_SECONDS = 6.0
SERVER_CHANNEL_WARM_PAUSE_SECONDS = 0.1
# VALUES CHANGE HERE (owner 2026-11-25, send_logs66: the most files of a channel's prepared items, commercials of a break included, kept ready on top of its own next items)
PRIME_PREPARED_FILES_MAX = 40
LIVE_CAPTION_STREAM_RATE = 16000
LIVE_CAPTION_STREAM_SLACK_AHEAD_SEC = 10.0
# VALUES CHANGE HERE (owner logs 2026-11-27 send_logs83: the most seconds a live caption window waits for the show's audio stream before that window is cut from the file on its own; the stream gave nothing for its old 120 s and the first captions came 140 s late)
LIVE_CAPTION_STREAM_WAIT_SEC = 15.0
PRIME_RECHECK_SECONDS = 600.0
# VALUES CHANGE HERE (main script, priming, owner 2026-11-24: a primed file is held open (the relay never closes its share handle) until its channel's countdown runs out plus this many seconds, so no pass has to keep renewing it)
PRIME_HOLD_MARGIN_SECONDS = 120.0
# VALUES CHANGE HERE (server_planner.py, owner 2026-11-24: the schedule rows a server sends its Users start this many seconds before now, so the show on air and the ones just before it are in them)
SERVER_ROWS_BEHIND_S = 10800.0
# VALUES CHANGE HERE (scripts/modules/regular_planner.py: how long Regular's planner steps aside for the player before one channel, at most, and how often it looks again, in seconds)
REGULAR_PLAN_YIELD_MAX_SECONDS = 10.0
REGULAR_PLAN_YIELD_LOOK_SECONDS = 0.25
# VALUES CHANGE HERE (retro_tv_emulator.py _plan_regular: a channel with nothing planned is asked for again this often, in seconds)
REGULAR_PLAN_ASK_GAP_SECONDS = 5.0
# VALUES CHANGE HERE (scripts/media/guide_table.py combine: how many seconds in all a planned show may be moved on past what runs over into it)
GUIDE_MOVE_ON_MAX_SECONDS = 300.0
# VALUES CHANGE HERE (scripts/media/guide_table.py tidy_cells: how many seconds two shows that aired may overlap in the saved rows and both stay in the guide)
GUIDE_AIRED_OVERLAP_MAX_SECONDS = 30.0
# VALUES CHANGE HERE (scripts/server/server_planner.py with_row_on_air: how many seconds past the moment of reading a row just gone on air is still looked for)
ROW_ON_AIR_LOOK_S = 60.0
# VALUES CHANGE HERE (server_planner.py, owner 2026-11-24 "bones is on the server computer and monk is on the user computer. its not on schedule at all": seconds after a planning run that left a served channel with no rows in the HUB before it plans again, instead of waiting for the next midnight or a change of the profile)
SERVER_PLAN_RETRY_SECONDS = 120.0
# VALUES CHANGE HERE (owner 2026-12-02, send_logs14: how often the server's planner looks again at channels whose last plan left files out because their length was not measured yet; a channel is planned again only when one of those lengths has been measured since)
SERVER_PLAN_LENGTHS_RECHECK_SECONDS = 300.0
# VALUES CHANGE HERE (server_planner.py, owner 2026-12-11 "add some logs in case it happens again we can track it": seconds the show on air's start may move between two planning passes of the same file before a [SERVER PLAN] warning names it and what the pass worked from)
SERVER_PLAN_ON_AIR_MOVE_LOG_SECONDS = 2.0
# VALUES CHANGE HERE (server_planner.py, owner 2026-12-25: seconds a file in a channel's rows ahead must stay missing before the server plans those rows again; a drive that did not answer for a moment changes nothing)
SERVER_PLAN_MISSING_CONFIRM_SECONDS = 600.0
# VALUES CHANGE HERE (share_relay.verify_recent, owner 2026-12-02, send_logs17: how many pieces the player was handed the relay keeps a fingerprint of; how many of the last ones a check reads again from the share and compares when the picture stops or VLC cannot read the file; the fewest seconds between two checks of one file)
SHARE_RELAY_VERIFY_PIECES_KEPT = 64
SHARE_RELAY_VERIFY_PIECES_CHECKED = 8
SHARE_RELAY_VERIFY_GAP_SECONDS = 60.0
# VALUES CHANGE HERE (main script, owner 2026-11-24 "the profile created by the server is one .json, one schedule. all is shared and all is the same": seconds between two looks of the server's own program, while it shows one of this computer's server profiles, at the rows the server service keeps for that profile in this computer's HUB)
LOCAL_PROFILE_ROWS_LOOK_SECONDS = 30.0
# VALUES CHANGE HERE (the main script, owner 2026-12-04 "for sure anything that repeats in the logs": seconds between two [SERVER ROWS] lines for the same profile and channels while its rows are taken again as they move on)
LOCAL_PROFILE_ROWS_LOG_SECONDS = 600.0
# VALUES CHANGE HERE (owner logs 2026-11-25: hours ahead of the service's rows the server's own program reads on each look; playback needs only the next hours and the guide reads the HUB itself)
LOCAL_PROFILE_ROWS_HOURS_AHEAD = 12.0
# VALUES CHANGE HERE (main script, the commercial cache of the channel on screen: seconds of the show after the coming break kept in memory from its start, so it opens from memory; owner 2026-11-25)
PRIME_SNAPSHOT_SECONDS = 30.0
# VALUES CHANGE HERE (main script, channel snapshots, owner 2026-11-24: a snapshot is extended on its channel's countdown, when the picture passes its middle or the show ends; a channel whose read gave no snapshot is tried again after this many seconds)
PRIME_SNAPSHOT_RETRY_SECONDS = 10.0
# VALUES CHANGE HERE (owner 2026-11-25: seconds before the item on air on the channel on screen ends that the commercial cache keeps the whole coming break and the start of the show after it in memory; must stay below SHARE_RELAY_SNAPSHOT_MAX_AGE_SECONDS)
PRIME_NEXT_ITEM_AHEAD_SECONDS = 180.0
# VALUES CHANGE HERE: the most often, in seconds, the [PRIME SNAPSHOT] line is written (it lists every streamed channel and whether its airing spot is held).
PRIME_SNAPSHOT_LOG_EVERY_SECONDS = 30.0
# VALUES CHANGE HERE (owner 2026-11-15, channel priming: how many files' picture size and picture box are kept in memory for the tune to read, the oldest dropped first)
PRIMED_FACTS_LIMIT = 600
# VALUES CHANGE HERE (owner 2026-11-14, channel warm: the file's own start and end hold the container header and index the player reads first on every open, and they never move, so each streamed channel's file gets its first and last blocks read once and again only after this many seconds)
SERVER_CHANNEL_WARM_INDEX_HEAD_MB = 0.5
SERVER_CHANNEL_WARM_INDEX_TAIL_MB = 1.5
SERVER_CHANNEL_WARM_INDEX_REREAD_SECONDS = 30.0
# VALUES CHANGE HERE (owner 2026-11-14: a file whose embedded subtitle pull timed out is not pulled again for this many seconds; each try reads the whole file, which on a share competes with the channels being watched)
EMBEDDED_SUBTITLE_RETRY_AFTER_FAIL_SECONDS = 1800.0
EMBEDDED_SUBTITLE_RETRY_BACKOFF_SECONDS = (1800.0, 7200.0, 21600.0, 86400.0)


# ============================================================================
# SECTION: Picture box, flat-bar detection
# ============================================================================
# VALUES CHANGE HERE (a bar is an edge strip of one flat colour in every sample; the frame is read at this size, flat means the pixel levels in the strip differ by no more than the tolerance, a sample whose picture is thinner than the fraction of the frame height is not used)
PICTURE_BOX_FLAT_WIDTH = 640
PICTURE_BOX_FLAT_HEIGHT = 480
PICTURE_BOX_FLAT_TOLERANCE = 12
PICTURE_BOX_FLAT_FRAMES = 2
PICTURE_BOX_FLAT_MIN_PICTURE_FRACTION = 0.125

# VALUES CHANGE HERE (media_library.py, picture-box scan: where in the file the samples are taken as shares of its length, the seconds into the file used when its length is unknown, seconds decoded per sample and the most seconds one sample may take, the fewest good samples for an answer, ffmpeg cropdetect's black level, and the smallest bar as a share of the frame and in pixels)
# WARNING: raise PICTURE_BOX_DETECTOR_VERSION in media_library.py when one of these changes, so stored picture boxes are scanned again under the new numbers.
PICTURE_BOX_SAMPLE_FRACTIONS = (0.10, 0.25, 0.40, 0.55, 0.70, 0.85)
PICTURE_BOX_FALLBACK_OFFSETS_S = (30.0, 120.0, 300.0)
PICTURE_BOX_SAMPLE_SECONDS = 2.0
PICTURE_BOX_SAMPLE_TIMEOUT_S = 25.0
PICTURE_BOX_MIN_GOOD_SAMPLES = 3
PICTURE_BOX_CROPDETECT_LIMIT = 32
PICTURE_BOX_MIN_BAR_FRACTION = 0.004
PICTURE_BOX_MIN_BAR_PX = 2

# VALUES CHANGE HERE (media_library.py, seconds between the two size reads that tell whether a file is still being copied in)
LIBRARY_GROWING_FILE_CHECK_DELAY_S = 0.05

# VALUES CHANGE HERE (screen thread file checks on a share, owner 2026-11-13: a file on a server's share that cannot be reached made the screen thread wait for Windows to give up, so Static, channel changes and the guide froze): the most seconds the screen thread waits for one such check, and the seconds a share that did not answer is then treated as down without asking it again.
SCREEN_THREAD_SHARE_CHECK_WAIT_S = 0.4
SCREEN_THREAD_SHARE_DOWN_FOR_S = 4.0
# VALUES CHANGE HERE (media_library.py stat_for_screen_thread, owner 2026-11-14: a share file's size and modified time are kept this many seconds so the screen thread asks the share once per file per minute at most; at most this many files are kept; mirrored in media_library.py)
SCREEN_THREAD_STAT_CACHE_S = 60.0
SCREEN_THREAD_STAT_CACHE_MAX = 2048

# VALUES CHANGE HERE (server boot cache, owner 2026-11-13): the most seconds the boot channel's warm-up waits for the saved server schedule to be applied before it carries on with what it has.
BOOT_SERVER_CACHE_WAIT_SECONDS = 8.0


# ============================================================================
# SECTION: First-start probe of pending scheduled files
# ============================================================================
# VALUES CHANGE HERE (pending scheduled files are probed in the background, this many at a time; a file whose probe found nothing is tried again after the retry seconds; a channel's request is dropped when its schedule has not asked again for the stale seconds)
# VALUES CHANGE HERE (tune-in loudness scans run at priority; this many may run at once, the channel on screen plus one it just left)
LOUDNESS_PRIME_AT_ONCE = 2
PENDING_SCHEDULE_PROBE_PARALLEL = 2
# VALUES CHANGE HERE (pending-file probe: a file whose length was just stored is not probed and stored again for this many seconds)
PENDING_PROBE_RESTORE_HOLD_SECONDS = 60.0
PENDING_SCHEDULE_PROBE_RETRY_SECONDS = 5.0
PENDING_SCHEDULE_PROBE_REQUEST_STALE_SECONDS = 30.0

# VALUES CHANGE HERE (pending-file probe priority: the first this-many files of a channel's request are needed soon and probe at priority, every channel's next file before any channel's second; every file after them is backlog, probed whenever background scans are not paused and no live open is in flight)
PENDING_PROBE_URGENT_COUNT = 4
# VALUES CHANGE HERE (pending-file probe: seconds between stores of one block's backlog lengths; each store makes that block's lineup be built again, so they are stored together; a length needed soon is stored at once)
PENDING_PROBE_STORE_BATCH_SECONDS = 15.0

# VALUES CHANGE HERE (quiet PC: the PC is quiet when the load level is 0, the whole PC's CPU use is at or below the percent and the app's frame time is at or below the share of its frame budget for the seconds given)
SCAN_QUIET_MAX_SYSTEM_CPU_PCT = 40.0
SCAN_QUIET_MAX_BUSY_RATIO = 0.6
SCAN_QUIET_AFTER_SECONDS = 20.0
# VALUES CHANGE HERE (quiet PC: extra jobs a lane may run at the same time while the PC is quiet and the load level is 0; the extra job is not started when the PC is busy, and the lane falls back to its normal count as soon as the quiet ends)
QUIET_LANE_BONUS = {"loudness_and_bake": 1}

# VALUES CHANGE HERE (scan threads: the duration, picture-box, loudness and visualizer music scans each have their own thread, but only this many of them may work on a not-airing-now file at the same time: the scan cores of this PC and mode divided by the cores per thread, never above the PC's affordable threads or the maximum, cut by the load-level factor, never below 1; 1 means the scans take turns on one shared thread)
SCAN_THREADS_CORES_PER_THREAD = 1.0
SCAN_THREADS_MAX = 4
SCAN_THREADS_LANE = "scan_threads"

# VALUES CHANGE HERE (scan turns: each scan (duration, picture box, loudness, music) reports how urgent its next file is (its scan class: airing now, upcoming commercials, the next shows, the deep backlog); a scan whose next file is less urgent than another scan's waits for its turn instead of taking a shared scan thread; a report older than the stale seconds, or a scan that has finished no file for the stuck seconds, does not make others wait)
SCAN_TURN_STALE_SECONDS = 10.0
SCAN_TURN_STUCK_SECONDS = 90.0

# VALUES CHANGE HERE (ffmpeg scan lanes that count toward one overall cap: background scan work may not start while this many scans are already running as the threads the app may use in this mode; priority work is never held but is counted)
FFMPEG_SCAN_LANES = ("probe_and_duration", "loudness_and_bake", "cropdetect_threads", "music_loudness")

# VALUES CHANGE HERE (games: while a game core runs, the scans keep going on this many shared scan threads in total; the game counts as falling behind when more than the share of its frames in the last window seconds needed catching up, and then background scans wait until it has been steady for the steady seconds)
GAME_SCAN_THREADS = 1
GAME_BEHIND_WINDOW_SECONDS = 5.0
GAME_BEHIND_CATCHUP_SHARE = 0.10
GAME_STEADY_SECONDS = 10.0
# VALUES CHANGE HERE (scan throttle while a game falls behind: the pause after each scanned file while the scans creep, in seconds; how long the scans creep before they stop; the shortest and the longest a stop may last, a stop lasts as long as the game took to catch up the last time)
GAME_THROTTLE_SLOW_GAP_SECONDS = 2.0
GAME_THROTTLE_STOP_AFTER_SECONDS = 10.0
GAME_THROTTLE_STOP_MIN_SECONDS = 3.0
GAME_THROTTLE_STOP_MAX_SECONDS = 30.0

# VALUES CHANGE HERE (GPU help for scans: when the PC has a real GPU of a listed tier, the picture-box scan decodes its video on the GPU with this ffmpeg hwaccel, which takes the decode work off the CPU; seconds allowed for the one-time check that this ffmpeg has the hwaccel; GPU decodes that may fail in a run before the scan goes back to CPU decoding for the rest of the run; the loudness, duration and music scans read audio or file headers only and have nothing for the GPU to do)
SCAN_GPU_DECODE_ENABLED = True
SCAN_GPU_DECODE_TIERS = ("dedicated", "onboard")
SCAN_GPU_DECODE_HWACCEL = "d3d11va"
SCAN_GPU_DECODE_CHECK_TIMEOUT_SECONDS = 5.0
SCAN_GPU_DECODE_FAILURE_LIMIT = 3

# VALUES CHANGE HERE (visualizer music scans: the first this-many songs ahead are scanned with no pause because songs are short; scans stay fast until this many songs ahead are scanned, then slow to the deep pace; when fewer than the fall-behind count of the next songs are scanned the scan is falling behind and goes fast again; the visualizer analysis keeps the fast count of songs ahead analyzed and refills when fewer than the fall-behind count are left)
MUSIC_SCAN_QUICK_SONGS = 3
MUSIC_SCAN_FAST_AHEAD_SONGS = 10
MUSIC_SCAN_FALL_BEHIND_SONGS = 5
# VALUES CHANGE HERE (music scan classes: a music station's first wave of songs, then the wave after it, are scanned as "next" with the TV shows coming up; every song beyond them is "deep" and scans alongside at the slower deep pace)
MUSIC_SCAN_FIRST_WAVE_SONGS = 10
MUSIC_SCAN_NEXT_WAVE_SONGS = 10

# VALUES CHANGE HERE (audio tracks: languages picked first, in order, when a file has no saved track choice (matched against the track's language name or code); milliseconds the track list must stay unchanged after a file starts before the pick is made, and the most milliseconds to wait for that; seconds the Audio Track menu keeps re-reading the track list while it is open, and how often)
AUDIO_TRACK_PREFERRED_LANGUAGES = ("english", "eng", "en")
AUDIO_TRACK_SETTLE_MS = 600
AUDIO_TRACK_SETTLE_MAX_MS = 2500
AUDIO_TRACK_PICKER_REFRESH_SECONDS = 15.0
AUDIO_TRACK_PICKER_REFRESH_INTERVAL_SECONDS = 0.5

# VALUES CHANGE HERE (the first-start scans of the playing file, picture box and loudness, start together only when the PC can spare this many scan cores and threads and its load level is no higher than the limit; otherwise the picture box runs first and loudness follows; the priority disk slots are what those together-scans may hold at once)
FIRST_START_CONCURRENT_MIN_CORES = 3.0
FIRST_START_CONCURRENT_MIN_THREADS = 4
FIRST_START_CONCURRENT_MAX_LEVEL = 2
FIRST_START_PRIORITY_DISK_SLOTS = 3


# ============================================================================
# SECTION: Caption memory check
# ============================================================================
# VALUES CHANGE HERE (live captions: the PC must have at least this much memory in total, and this much free right now, before the caption model may load; owner 2026-12-19: 7.5 so an "8 GB" PC, which Windows shows as 7.7-7.9 GB, may caption; the free-memory check still guards every load)
CAPTION_MODEL_MIN_TOTAL_RAM_GB = 7.5
CAPTION_MODEL_MIN_AVAILABLE_RAM_GB = 1.5
# VALUES CHANGE HERE (captions while they run: the memory watch looks every interval; when the free memory, or the room left before Windows runs out of memory to hand out (the commit limit), stays under the numbers below for the strikes in a row, live captioning stops for the rest of the run and the model is freed (caption files and saved captions still show), so the PC is never taken down by captions; the load also needs the commit room in CAPTION_LOAD_MIN_COMMIT_GB; owner 2026-11-09)
CAPTION_LOAD_MIN_COMMIT_GB = 2.5
CAPTION_RUNTIME_MIN_AVAILABLE_RAM_GB = 0.6
CAPTION_RUNTIME_MIN_COMMIT_GB = 1.0
CAPTION_WATCH_INTERVAL_SECONDS = 2.0
CAPTION_WATCH_STRIKES = 2
# VALUES CHANGE HERE (the caption speed test, owner 2026-11-24: "you should know with the boot scans if they can handle it or not": the live caption model reads a clip of real speech (CAPTION_SPEED_TEST_FILE beside the whisper models, played CAPTION_SPEED_TEST_REPEATS times) when captions are on and the last result is missing or older than SCAN_CAPACITY_MAX_AGE_DAYS; below CAPTION_SPEED_MIN_RATE seconds of speech read per second the PC cannot keep a buffer, so live captioning stays off; owner logs 2026-11-09 to 11-11 on the CRT TV computer decoded live chunks (speech and quiet together) in 0.75 of their length, and its worst 40 chunks in a row had a middle of 1.42 (0.70 per second), which it still captioned, so the limit sits well under that)
CAPTION_SPEED_TEST_FILE = "caption_speed_test.flac"
CAPTION_SPEED_TEST_REPEATS = 3
CAPTION_SPEED_MIN_RATE = 0.5
# VALUES CHANGE HERE (Captions Quality Max, owner 2026-12-22: "maybe even add that it only ungreys if you computer can handle it"; owner 2026-12-23: "If the computer could not handle it, it should not be an option in the first place. testing it after you downloaded it is something a stupid person would do": Max is offered only on a PC with at least this many logical processors and this much memory (GB) whose live caption speed test, times Max's share below, reads at least CAPTION_MAX_MIN_RATE seconds of speech per second)
CAPTION_MAX_MIN_LOGICAL = 8
CAPTION_MAX_MIN_TOTAL_RAM_GB = 12.0
CAPTION_MAX_MIN_RATE = 1.0
# VALUES CHANGE HERE (owner 2026-12-23: how fast Max's model (large-v3-turbo) reads next to the model the live caption speed test timed: measured 2026-12-23 on the speed test's own clip played 3 times, int8, beam 3, two rounds each: base.en 13.80 and 15.18, small.en 6.04 and 5.46, large-v3-turbo 2.12 and 2.02 seconds of speech per second)
CAPTION_MAX_SPEED_SHARE = {"base.en": 0.14, "small.en": 0.36}
# VALUES CHANGE HERE (live captions that fall behind or run the PC hot, owner 2026-11-24: "jump forward and skip upcoming captions to create a buffer so captions can have more cool down. worst case we miss some captions vs overheating"; the whole PC's processor at or over CAPTION_HOT_CPU_PERCENT for CAPTION_HOT_SECONDS in a row while live captions run counts as running hot; a catch-up moves the captions to CAPTION_CATCHUP_AHEAD_SEC ahead of the picture (that much more for each catch-up in the same show, never past LIVE_CAPTION_MAX_LEAD_SEC), rests CAPTION_COOL_DOWN_SEC when it was for heat, and the rest of that show is captioned the light way (no language check, no sound tags, the quick beam); the note shows for CAPTION_CATCHUP_NOTE_SEC and at most once every CAPTION_CATCHUP_NOTE_EVERY_SEC, owner: "i dont want constant buffing text")
CAPTION_HOT_CPU_PERCENT = 90.0
CAPTION_HOT_SECONDS = 120.0
CAPTION_CATCHUP_AHEAD_SEC = 45.0
CAPTION_COOL_DOWN_SEC = 30.0
CAPTION_CATCHUP_NOTE_TEXT = "[captions is catching up its buffer]"
CAPTION_CATCHUP_NOTE_SEC = 5.0
CAPTION_CATCHUP_NOTE_EVERY_SEC = 600.0
# VALUES CHANGE HERE (the caption model is loaded only when a live transcription needs it, and freed when none has run for this many seconds; the check looks every WHISPER_IDLE_CHECK_SECONDS; owner 2026-11-09; 0 = never free it by idle)
WHISPER_IDLE_UNLOAD_SECONDS = 60.0
WHISPER_IDLE_CHECK_SECONDS = 5.0
# VALUES CHANGE HERE (media.py, owner logs 2026-11-24: with Captions on, a commercial break covered by the server's saved captions let the caption model go after 60 s and the next show loaded it again seconds later, four times in an hour, each load a few seconds of a busy processor; while a channel or a DVD plays with Captions on, the model is freed only after this many seconds with no live transcription; the memory watch still frees it at once when memory runs low)
WHISPER_IDLE_UNLOAD_WATCHING_SECONDS = 600.0
# VALUES CHANGE HERE (after a loudness scan could not get the caption model for its voice detector, it waits this many seconds before asking again; owner 2026-11-16)
SPEECH_LISTENER_RETRY_SECONDS = 60.0


CAPTION_LOAD_MARKER_NAME = "caption_load.marker"
_caption_marker = {"path": None}


def set_caption_load_marker(folder):
    """Says which folder holds the caption-load marker, the file that exists only while the caption model is loading."""
    _caption_marker["path"] = os.path.join(folder, CAPTION_LOAD_MARKER_NAME) if folder else None


def set_previous_run_unclean(value):
    """Tells the governor whether the run before this one ended by a crash, kill or power loss instead of a quit."""
    _caption_marker["unclean"] = bool(value)


def _write_caption_marker(state):
    path = _caption_marker["path"]
    if not path:
        return
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("%s %.2f" % (state, _read_ram_gb()[0]))
    except Exception as error:
        log.warning("[GOVERNOR] could not write the caption marker: %s", error)


def caption_load_begin():
    """Writes the marker just before the caption model loads; a program killed by a lack of memory leaves it behind."""
    _write_caption_marker("loading")


def caption_load_resident():
    """Changes the marker to say the caption model is in memory; it stays until the model is freed, so a crash while captions run is found on the next boot."""
    _write_caption_marker("resident")


def caption_load_done():
    """Removes the marker once the caption model has been freed, or failed to load in a way the program survived."""
    path = _caption_marker["path"]
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception as error:
        log.warning("[GOVERNOR] could not remove the caption marker: %s", error)


def caption_load_interrupted():
    """True when an earlier run died with the caption model loading, or in memory when that run did not end by a quit; the lock ends when the PC's total memory changes or the owner deletes the marker file."""
    path = _caption_marker["path"]
    if not path or not os.path.exists(path):
        return False
    state, then_gb = "loading", 0.0
    try:
        with open(path, "r", encoding="utf-8") as handle:
            words = handle.read().split()
        if words and words[0] in ("loading", "resident"):
            state = words.pop(0)
        then_gb = float(words[0]) if words else 0.0
    except Exception as _swallowed_error:
        _log_swallowed("caption_load_interrupted: reading the marker", _swallowed_error)
        return True
    if state == "resident" and not _caption_marker.get("unclean"):
        caption_load_done()
        return False
    now_gb = _read_ram_gb()[0]
    if then_gb > 0.0 and now_gb > 0.0 and abs(now_gb - then_gb) >= 0.5:
        caption_load_done()
        log.info("[GOVERNOR BOOT SCAN] the PC's memory changed from %.1fGB to %.1fGB, so the earlier caption failure no longer blocks live captions", then_gb, now_gb)
        return False
    return True


def caption_forgive_if_memory_ok():
    """Removes the caption marker when the PC has plenty of memory now, for a run the program ended itself because the screen stopped answering; True when it was removed."""
    # WARNING: owner 2026-11-15: a Windows sleep made the watchdog relaunch the program and the next start blamed captions
    path = _caption_marker["path"]
    if not path or not os.path.exists(path):
        return False
    ok = caption_memory_check()[0]
    if ok:
        caption_load_done()
    return bool(ok)


_caption_watch = {"thread": None, "stop": None}


def caption_watch_start(on_shed):
    """Starts the memory watch for the time the caption model is in memory; on_shed(total_gb, available_gb, commit_gb) is called once when captions have to go."""
    with _state_lock:
        thread, running_stop = _caption_watch["thread"], _caption_watch["stop"]
        if thread is not None and thread.is_alive() and running_stop is not None and not running_stop.is_set():
            return
        stop = threading.Event()

        def _run():
            strikes = 0
            while not stop.wait(CAPTION_WATCH_INTERVAL_SECONDS):
                total_gb, avail_gb = _read_ram_gb()
                commit_gb = read_commit_gb()
                low_ram = 0.0 < avail_gb < CAPTION_RUNTIME_MIN_AVAILABLE_RAM_GB
                low_commit = 0.0 < commit_gb < CAPTION_RUNTIME_MIN_COMMIT_GB
                strikes = strikes + 1 if (low_ram or low_commit) else 0
                if strikes < CAPTION_WATCH_STRIKES:
                    continue
                with _state_lock:
                    _state["captions_memory_ok"] = False
                    _state["captions_lock_reason"] = "memory"
                log.warning("[ASR MEMORY] free memory %.1fGB (needs %.1fGB), room before Windows runs out %.1fGB (needs %.1fGB): Live Captions are switched off and greyed out for the rest of this run so the PC keeps running",
                            avail_gb, CAPTION_RUNTIME_MIN_AVAILABLE_RAM_GB, commit_gb, CAPTION_RUNTIME_MIN_COMMIT_GB)
                try:
                    on_shed(total_gb, avail_gb, commit_gb)
                except Exception as _swallowed_error:
                    _log_swallowed("caption_watch_start: on_shed", _swallowed_error)
                return

        _caption_watch["stop"] = stop
        _caption_watch["thread"] = job_manager.thread("CaptionMemoryWatch", _run, lane="caption", loop=True)
        _caption_watch["thread"].start()


def caption_watch_stop():
    """Stops the memory watch; called when the caption model has been freed."""
    stop = _caption_watch.get("stop")
    if stop is not None:
        stop.set()


def scan_caption_memory():
    """Boot memory scan for live captions: reads the memory once per run, keeps the answer and logs it; live captioning stays off for the whole run when the caption model could not load."""
    known = _state.get("captions_memory_ok")
    if known is not None:
        return known
    ok, total_gb, avail_gb, needed_gb = caption_memory_check()
    interrupted = caption_load_interrupted()
    if interrupted:
        ok = False
    with _state_lock:
        if _state.get("captions_memory_ok") is None:
            _state["captions_memory_ok"] = bool(ok)
            _state["captions_lock_reason"] = "crash" if interrupted else "memory"
            first = True
        else:
            first = False
        result = _state["captions_memory_ok"]
    if first:
        log.info("[GOVERNOR BOOT SCAN] memory total=%.1fGB available=%.1fGB captions need %.1fGB in total and %.1fGB free -> live captions %s",
                 total_gb, avail_gb, CAPTION_MODEL_MIN_TOTAL_RAM_GB, needed_gb,
                 "available" if result else "off, caption files and saved captions only (%s)" % ("the last caption load never finished, delete %s to try again" % CAPTION_LOAD_MARKER_NAME if interrupted else "not enough memory"))
    return result


def caption_mark_crashed():
    """Stops live captioning for this run because the caption model crashed, and leaves the marker so it stays off on the next boot until the marker file is deleted."""
    with _state_lock:
        _state["captions_memory_ok"] = False
        _state["captions_lock_reason"] = "crash"
    _write_caption_marker("loading")


def caption_mark_no_memory():
    """Stops live captioning for this run because the caption model was refused for lack of free memory; the next start looks again."""
    with _state_lock:
        _state["captions_memory_ok"] = False
        _state["captions_lock_reason"] = "memory"


def set_caption_speed(rate, model=None):
    """Takes the caption speed test's result (seconds of speech read per second, or None when never measured) and the model it timed (for caption_max_expected_rate)."""
    with _state_lock:
        _state["caption_speed_rate"] = None if rate is None else float(rate)
        _state["caption_speed_model"] = model


def caption_speed_too_slow():
    """True when the caption speed test says this PC reads speech too slowly to keep a buffer (CAPTION_SPEED_MIN_RATE)."""
    rate = _state.get("caption_speed_rate")
    return rate is not None and rate < CAPTION_SPEED_MIN_RATE


# VALUES CHANGE HERE (owner 2026-11-28, plan step C3: "greying out any scan options for computers that are so weak they would crash if it was even turned on": a PC with fewer logical processors than this, or less memory than this many GB, cannot run any background scan safely (the picture needs all of it); memory that could not be read never locks anything; owner 2026-11-29 raised the memory floor from 2 to 3.5 GB: Windows itself takes about 2 GB, and a 4 GB PC that reports 3.7 to 3.9 GB still passes)
SCAN_UNSAFE_MIN_LOGICAL = 2
SCAN_UNSAFE_MIN_RAM_GB = 3.5
# VALUES CHANGE HERE (owner 2026-11-29: a PC with fewer logical processors than this cannot run the caption model beside the picture (on a 4-core i5-4570 it took 2 full cores), so its Live Captions and Full Captions Scan are off and greyed; the Captions switches stay usable for caption files)
CAPTION_SCANS_MIN_LOGICAL = 4
_CAPTION_LOCK_WORDS = {"memory": "not enough memory for the caption model", "crash": "the caption model crashed on this PC",
                       "speed": "the caption model is too slow on this PC"}
# VALUES CHANGE HERE (owner 2026-11-29, a moved project folder: how long a start waits while the program or the server service is already moving the saved paths, the age after which a lock left by a crashed start is taken over, how often the lock is looked at, and how long the media library may stay busy while its paths are moved; seconds)
PROJECT_MOVE_LOCK_WAIT_SECONDS = 120.0
PROJECT_MOVE_LOCK_STALE_SECONDS = 600.0
PROJECT_MOVE_LOCK_POLL_SECONDS = 0.25
PROJECT_MOVE_LIBRARY_TIMEOUT_SECONDS = 30.0
# VALUES CHANGE HERE (project_move.py, owner 2026-12-09: up to this many moves the library is searched with one LIKE per move; more moves, a Media Organizer batch, read each text column once and look every value up)
PROJECT_MOVE_LIKE_MAX_MOVES = 8
# VALUES CHANGE HERE (main script, owner 2026-12-09: seconds between looks at the Media Organizer's inbox of moves while the program is open)
ORGANIZER_MOVES_CHECK_SECONDS = 5.0
# VALUES CHANGE HERE (main script, owner 2026-12-27 "just getting told by windows instead of checking": once Windows tells the program when the Organizer writes its inbox, the inbox is still read this often without word, a backstop; ORGANIZER_MOVES_CHECK_SECONDS stays where Windows cannot tell)
ORGANIZER_MOVES_BACKSTOP_SECONDS = 300.0
# VALUES CHANGE HERE (main script _schedule_broadcaster_controller, owner 2026-12-27 "make all changes": the server controller is woken by a settings change, a server link and shutdown; this is its longest wait without word, for the tray service's heartbeat and the Organizer's report, which other programs write; it looked every second before)
SERVER_CONTROLLER_BACKSTOP_SECONDS = 5.0
# VALUES CHANGE HERE (main script _wait_for_settings, owner 2026-12-27: the longest one wait for the settings to be read lasts before the loop looks whether the program is closing; the settings being read end it at once)
SETTINGS_READY_WAIT_SECONDS = 60.0
# VALUES CHANGE HERE (the Media Organizer's core/speed.py, owner 2026-12-09: "video playback is still most important and should not get bogged down by that app converting stuff in the back ground but should run as many scans as it can"; the program's own load level (0 calm to 4 at its limit, its smart throttle) from which the Organizer runs one conversion at a time, and from which it runs gently: half the cores at low priority)
ORGANIZER_BALANCED_FROM_PROGRAM_LEVEL = 2
ORGANIZER_GENTLE_FROM_PROGRAM_LEVEL = 3
# VALUES CHANGE HERE (pc_heat.py, the one heat rule the Organizer's conversions, the caption models and the governor's Throttle all follow, owner 2026-12-27 "create one that provides the info to all 3 locations properly"; owner 2026-12-11 "THROTTLING THE SCAN DOWN TO WHAT THE COMPUTER CAN ACTUALLY HANDLE WITHOUT STOPPING THE SCAN AND EVEN STOPPING IT UNTIL IT HAS WHAT IT NEEDS TO CONTINUE", send_logs8: the server reached 94 C converting at about 60% load: the PC's hottest temperature the conversions keep it under (they run less of each second above it); the temperature at which they are paused outright, and the one they carry on at; seconds between temperature readings, and seconds after which a reading is too old to use)
PC_HEAT_TARGET_C = 80.0
# VALUES CHANGE HERE (owner 2026-12-19 "slow it down enough to make it not hot and run both ... so neither overheat but neither stop": the conversions are no longer paused at 90 C but run their least share of each second (ORGANIZER_DUTY_MIN) from 80 C up; they are paused only at 95 C, the PC's own danger point, and carry on at 88 C)
ORGANIZER_HEAT_PAUSE_C = 95.0
ORGANIZER_HEAT_RESUME_C = 88.0
# VALUES CHANGE HERE (pc_heat.heat_ceiling, owner 2026-12-24: "the point of reading what the computer can handle to begin with is what should keep it from getting hot and divide the resources as needed. the heat thing is a safety. oh look it got hot. back it down and not that it got hot so it dont happen again. not floor the scan. if it got hot and backed off, a few % should probably keep it from getting hot again": once each time the PC runs over ORGANIZER_HEAT_TARGET_C, the highest share the conversions may run is set this far under the most they ran since the PC was last cool; and how far under ORGANIZER_HEAT_TARGET_C the PC must come before a new time it runs hot counts again (also the margin under which the share may climb))
PC_HEAT_BACKOFF_STEP = 0.05
# VALUES CHANGE HERE (pc_heat.heat_ceiling, owner 2026-12-26: "back down a little": seconds a PC still over the heat target waits before the next PC_HEAT_BACKOFF_STEP comes off, so it has time to cool between steps)
PC_HEAT_BACKOFF_EVERY_SECONDS = 300.0
PC_HEAT_COOL_BELOW_C = 3.0
# VALUES CHANGE HERE (pc_heat.py, owner 2026-12-27 "create one that provides the info to all 3 locations properly": seconds between the one PowerShell's looks at the PC's heat and the other programs' use, and how old a reading may be before it counts as not known)
PC_HEAT_READ_SECONDS = 10.0
PC_HEAT_STALE_SECONDS = 60.0
# VALUES CHANGE HERE (Throttle, owner 2026-12-27 "create one that provides the info to all 3 locations properly": the level the governor's Throttle narrows the background scans to while the PC is over PC_HEAT_TARGET_C (pc_heat.is_hot, the same rule the conversions and captions follow); 0 leaves the heat to the conversions and captions alone)
PC_HEAT_THROTTLE_LEVEL = 1
# VALUES CHANGE HERE (job_manager.py, owner 2026-12-27 "i want every job named and given its spot when it runs, on its thread, on its core ... merging threads and taking more turns to make it work vs running everything side by side": how many one-off background jobs of each lane run at once on each kind of PC (the boot scan's tier); the rest wait their turn, first come first served. Long-running loops hold no turn. The screen, the video player and channel changes are never in a lane)
JOB_LANE_SLOTS = {
    "probe": {"WEAK": 1, "LOW": 1, "REFERENCE": 2, "STRONG": 3},
    "drive": {"WEAK": 1, "LOW": 1, "REFERENCE": 1, "STRONG": 1},
    "writer": {"WEAK": 1, "LOW": 1, "REFERENCE": 1, "STRONG": 1},
    "boot": {"WEAK": 1, "LOW": 1, "REFERENCE": 2, "STRONG": 3},
    "caption": {"WEAK": 1, "LOW": 1, "REFERENCE": 1, "STRONG": 1},
    "misc": {"WEAK": 1, "LOW": 2, "REFERENCE": 3, "STRONG": 4},
    "hub": {"WEAK": 1, "LOW": 1, "REFERENCE": 2, "STRONG": 2},
    "server": {"WEAK": 2, "LOW": 2, "REFERENCE": 3, "STRONG": 4},
    "organizer": {"WEAK": 1, "LOW": 1, "REFERENCE": 2, "STRONG": 2},
    "update": {"WEAK": 1, "LOW": 1, "REFERENCE": 1, "STRONG": 1},
}
# VALUES CHANGE HERE (job_manager.py, owner Wine test 2026-12-27: a background snapshot write waited 46 s and a moved-file search 60 s behind long jobs of their lanes; the lanes whose one-off jobs take turns at the job manager. The heavy scans, probes and caption work take their turns at the governor's scan places and gates (one place for that, not two), so their lanes are not listed; the boot warm-ups and the updates take theirs here)
JOB_TURN_LANES = ("boot", "update")
# VALUES CHANGE HERE (job_manager.py: a one-off job that held its lane's turn this many seconds is written to the log when it lets it go)
JOB_LONG_TURN_LOG_SECONDS = 30.0
# VALUES CHANGE HERE (job_manager.py: the longest a one-off job waits for its turn before it runs anyway, beside the job holding the lane, so a job another job waits on can never stall it for good)
JOB_TURN_MAX_WAIT_SECONDS = 60.0
# VALUES CHANGE HERE (performance_governor.wait_while_held, owner 2026-12-27 "get ride of any constant check we can in place of stuff that lets it know when instead": the waits for a channel change to settle and for the streamed show's buffer are woken by the change itself; this is only the longest one waits without word, a backstop)
HELD_WAIT_LONGEST_LOOK_SECONDS = 5.0
# VALUES CHANGE HERE (job_manager.py: a job that waited at least this many seconds for its turn is written to the log; the same job again only every 50th time)
JOB_WAIT_LOG_SECONDS = 10.0
# VALUES CHANGE HERE (organizer core/speed.py, owner 2026-12-11: the whole PC's load (the conversions' own included) the conversions keep it under, and the lower one while someone watches a Retro TV channel, so streaming and playback keep their room)
ORGANIZER_LOAD_TARGET = 0.80
ORGANIZER_LOAD_TARGET_WATCHING = 0.55
# VALUES CHANGE HERE (organizer core/speed.py, owner 2026-12-11: the least share of each second a slowed conversion still runs; how much that share falls at each look while the PC is over its heat or load (more when far over), and how much it rises at each look while there is room; the length of one run-and-pause round in seconds)
ORGANIZER_DUTY_MIN = 0.10
ORGANIZER_DUTY_STEP_DOWN = 0.10
ORGANIZER_DUTY_STEP_UP = 0.05
ORGANIZER_DUTY_PERIOD_SECONDS = 1.0
# VALUES CHANGE HERE (organizer core/speed.py, owner 2026-12-11 "EVEN STOPPING IT UNTIL IT HAS WHAT IT NEEDS TO CONTINUE": the free memory (percent) under which the conversions are paused and the share they carry on at; the free space (GB) on the drive a conversion writes under which they are paused and the space they carry on at)
ORGANIZER_MEMORY_PAUSE_PERCENT = 8.0
ORGANIZER_MEMORY_RESUME_PERCENT = 15.0
ORGANIZER_DISK_PAUSE_FREE_GB = 2.0
ORGANIZER_DISK_RESUME_FREE_GB = 4.0
# VALUES CHANGE HERE (organizer core/speed.py, owner 2026-12-11 "add some logs in case it happens again we can track it": seconds between the [ORGANIZER THROTTLE] now: lines while a conversion runs)
ORGANIZER_THROTTLE_REPORT_SECONDS = 60.0
# VALUES CHANGE HERE (menu_skin.py, owner 2026-12-09: "use the button UI from the organizer and replace my menu buttons ... all of them, even the black ones", the toggle and slider pictures: the share of the button picture's height its round ends keep; the least of the picture's glow a black button keeps; the smallest and largest button height and the smallest width the picture is drawn for; the width-to-height range of an on/off switch; how bright a greyed switch is; the knob's size against the slider bar's height; how many sized pictures are kept)
MENU_SKIN_BUTTON_CAP_SHARE = 0.42
MENU_SKIN_DARKEST_SHARE = 0.1
MENU_SKIN_BUTTON_MIN_H = 14
MENU_SKIN_BUTTON_MAX_H = 120
MENU_SKIN_BUTTON_MIN_W = 18
MENU_SKIN_TOGGLE_ASPECT_MIN = 1.5
MENU_SKIN_TOGGLE_ASPECT_MAX = 2.8
MENU_SKIN_GREYED_BRIGHTNESS = 0.55
MENU_SKIN_KNOB_SHARE = 2.6
MENU_SKIN_CACHE_ENTRIES = 256
# VALUES CHANGE HERE (menu_skin.py, owner 2026-12-09 "for the dots that need filled in": the filled ball's size inside the dot ring, as a share of the ring)
MENU_SKIN_DOT_FILL_SHARE = 0.62
# VALUES CHANGE HERE (menu_skin.py, owner 2026-12-09 "green and red dot for the channel dot for on and off": the light's size against the old dot, its glowing ring included)
MENU_SKIN_LIGHT_SHARE = 1.6
# VALUES CHANGE HERE (ui.py, owner 2026-12-09: the chrome arrow that shows the next or last page of channels or games, as a share of its button's height)
MENU_PAGE_ARROW_SHARE = 0.6
# VALUES CHANGE HERE (menu_skin.py, owner 2026-12-09 "the game console menus buttons. they are bigger and need more of a corner curve", then "22 looks good" on the 84 pixel tiles: the highlight corner of a Games tab console tile as a share of its height)
MENU_SKIN_TILE_CORNER_SHARE = 0.26
# VALUES CHANGE HERE (menu_skin.py, owner 2026-12-10 "the game icons, some are too big for the new buttons. they extend onto the buttons built it border": how thick a glowing button's visible border (the glow and the bright rim) is as a share of its height (measured on the picture: 12 of 84, 9 of 60, 6 of 40 pixels), and the gap left between a logo and that border)
MENU_SKIN_BORDER_SHARE = 0.14
MENU_SKIN_BORDER_GAP_PX = 1
# VALUES CHANGE HERE (caption_check.py, owner 2026-12-09: "a test ... that tests the captions, make sure they are the right ones, and line up with the words bc of differences in length of files": how many clips of the video are heard and how long each is; how far a caption file may be off and the steps it is slid in; the share of heard words a clip needs for a match and the share of clips that must match; how far a clip may sit off the fitted line; the least correction worth writing; the slack round each heard line)
CAPTION_CHECK_CLIPS = 4
CAPTION_CHECK_CLIP_SECONDS = 30.0
CAPTION_CHECK_SEARCH_SECONDS = 90.0
CAPTION_CHECK_COARSE_STEP_SECONDS = 0.5
CAPTION_CHECK_FINE_STEP_SECONDS = 0.05
CAPTION_CHECK_MATCH_MIN = 0.35
CAPTION_CHECK_CLIPS_MATCHING_SHARE = 0.5
CAPTION_CHECK_FIT_LEEWAY_SECONDS = 0.6
CAPTION_CHECK_FIX_FROM_SECONDS = 0.25
CAPTION_CHECK_WORD_SLACK_SECONDS = 1.0
# VALUES CHANGE HERE (caption_check.py, Wine test 2026-12-18: on a short video every frame-rate stretch matched about as well, and a stretch that won by 0.0002 bent a 3 s correction to 2 s: how much better (share of heard words) another frame rate must match than the file's own speed before it is used)
CAPTION_CHECK_RATE_MARGIN = 0.02
# VALUES CHANGE HERE (spoken-word captions, owner 2026-12-18: the show's or movie's cast names the Media Organizer keeps in the HUB go in the caption model's hint, at most this many, first billed first)
CAPTION_CAST_NAMES_MAX = 20
# VALUES CHANGE HERE (the Media Organizer's title facts for captions, tools/title_facts.py: a show's cast list read from TVmaze is kept this many days)
ORGANIZER_TITLE_FACTS_DAYS = 30
# VALUES CHANGE HERE (spoken-word captions: how long one file's title facts read from the HUB, its audience and cast names, are kept in memory before they are read again)
CAPTION_TITLE_FACTS_KEEP_S = 60.0
# VALUES CHANGE HERE (cd_audio.py, owner 2026-12-09 "a way to play backed up cd's and real cds off an optical drive": the most folders the CD cover list looks through under its folder; Previous goes back to the song before only in a song's first this-many milliseconds, after that it starts the song over)
CD_ALBUM_LOOK_MAX_FOLDERS = 5000
CD_PREVIOUS_RESTARTS_AFTER_MS = 3000
# VALUES CHANGE HERE (game_deck.py, the CD player: milliseconds after a song is opened before its end is looked for, so VLC's state from the song before is never taken for this one's end)
CD_END_CHECK_AFTER_MS = 800
# VALUES CHANGE HERE (main script, the CD player: how many of a backed-up CD's songs are read ahead for the reactive visualizer when it starts)
CD_ANALYZE_AHEAD_SONGS = 4
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-09 the CD player's title "same as visualizer channel does": how long the title card shows at the start of each song, the music stations' 15 seconds)
CD_TITLE_SHOWN_MS = 15000
# VALUES CHANGE HERE (main script, owner 2026-12-11 "do that to retro tv emulator" (the Media Organizer's desktop icon): seconds the desktop icon's PowerShell call may take)
DESKTOP_ICON_POWERSHELL_TIMEOUT_SECONDS = 30.0
# VALUES CHANGE HERE (the Media Organizer's tools/scrapers.py: how many SubDL caption files are tried, and checked, for one video before it waits for Search By Hand)
CAPTION_CHECK_TRIES = 3
# VALUES CHANGE HERE (owner 2026-11-29: "the captions toggle in the system tabs, and both captions scan toggles in the advanced settings/scans/ are both default off"; owner 2026-11-29 later: "captions scans are only off by default on lite mode"): the Background Scans switches that start off, and the performance modes they start off in (in the other modes they start on like every other switch; every switch starts off on a PC under the WEAK_PC_SCANS_* floor)
BACKGROUND_SCANS_START_OFF = ("scan_server_captions", "scan_live_captions")
BACKGROUND_SCANS_START_OFF_MODES = ("lite",)
# WARNING: owner 2026-11-29: the two scans that run the caption model; the burned-in caption check runs only while one of them is on ("this only runs if either captions scan is turned on").
CAPTION_MODEL_SCANS = ("scan_server_captions", "scan_live_captions")


# WARNING: owner 2026-11-29: "combine the music loudness and regular loudness as one toggle ... they come on and go off together"; a scan named here has no switch of its own and follows the one it names.
BACKGROUND_SCAN_SWITCH_OF = {"scan_music_loudness": "scan_loudness"}
# WARNING: owner 2026-11-29: "remove music visualizer beat movement scan from the scan sub menu. it already has its on off in the visualizer settings"; a scan named here has no Background Scans switch and a switch saved for it earlier no longer counts.
BACKGROUND_SCANS_WITHOUT_SWITCH = ("scan_music_analysis",)


def background_scan_switch_on(saved_switches, kind, mode=None):
    """Whether the Background Scans switch of `kind` is on in the saved switches (the "background_scans" setting, or None); Music Loudness follows Loudness (BACKGROUND_SCAN_SWITCH_OF); a switch never saved reads as its start value, which for the caption scans depends on the performance mode (`mode`, else this PC's)."""
    kind = BACKGROUND_SCAN_SWITCH_OF.get(kind, kind)
    if kind in BACKGROUND_SCANS_WITHOUT_SWITCH:
        return True
    if isinstance(saved_switches, dict) and kind in saved_switches:
        return bool(saved_switches[kind])
    if kind not in BACKGROUND_SCANS_START_OFF:
        return True
    return normalize_mode(mode if mode is not None else get_mode()) not in BACKGROUND_SCANS_START_OFF_MODES


def burned_in_check_wanted(scan_runs):
    """True when the burned-in caption check may run: scan_runs(kind) says one of the caption model scans (CAPTION_MODEL_SCANS) runs."""
    return any(scan_runs(kind) for kind in CAPTION_MODEL_SCANS)


def background_scan_unsafe(kind, profile=None):
    """Why this PC cannot safely run the background scan `kind` (a Background Scans switch key), or '' when it can: too few processors or too little memory for any of them, and for live captions and the server's caption scan (both run the caption model) the caption model's own lock."""
    profile = profile or get_profile()
    logical = int(getattr(profile, "logical_cores", 0) or 0)
    ram = float(getattr(profile, "ram_total_gb", 0.0) or 0.0)
    if 0 < logical < SCAN_UNSAFE_MIN_LOGICAL:
        return "this PC has %d processor%s and the picture needs %s" % (logical, "" if logical == 1 else "s", "it" if logical == 1 else "them")
    if 0.0 < ram < SCAN_UNSAFE_MIN_RAM_GB:
        return "this PC has only %.1f GB of memory" % ram
    # WARNING: owner 2026-11-28: the caption model lock greys out the Live Captions and Full Captions Scan, never the Captions switches, so caption files and saved captions still show.
    if kind in ("scan_live_captions", "scan_server_captions"):
        if 0 < logical < CAPTION_SCANS_MIN_LOGICAL:
            return "this PC has %d processors and the caption model needs %d beside the picture" % (logical, CAPTION_SCANS_MIN_LOGICAL)
        lock = caption_lock_reason()
        if lock:
            return _CAPTION_LOCK_WORDS.get(lock, "the caption model cannot run on this PC")
    return ""


def caption_lock_reason():
    """Why live captioning cannot run on this PC: 'crash' when the caption model crashed, 'memory' when there is not enough memory, 'speed' when the speed test said it is too slow, '' when it can run."""
    if _state.get("captions_memory_ok") is False:
        return str(_state.get("captions_lock_reason", ""))
    return "speed" if caption_speed_too_slow() else ""


def live_captions_blocked():
    """True when live captioning cannot run on this PC (caption_lock_reason); caption files and saved captions still show."""
    return caption_lock_reason() != ""


def caption_memory_locked():
    """True when the boot memory scan says the caption model cannot load on this PC this run."""
    return scan_caption_memory() is False


def caption_memory_check():
    """Returns (ok, total_gb, available_gb, needed_gb) for loading the caption model now; ok is True when memory cannot be read, so an unknown machine is never blocked."""
    total_gb, avail_gb = _read_ram_gb()
    needed_gb = float(CAPTION_MODEL_MIN_AVAILABLE_RAM_GB)
    if total_gb <= 0.0 or avail_gb <= 0.0:
        return True, total_gb, avail_gb, needed_gb
    commit_gb = read_commit_gb()
    commit_ok = commit_gb <= 0.0 or commit_gb >= float(CAPTION_LOAD_MIN_COMMIT_GB)
    return (total_gb >= float(CAPTION_MODEL_MIN_TOTAL_RAM_GB) and avail_gb >= needed_gb and commit_ok), total_gb, avail_gb, needed_gb


# ============================================================================
# SECTION: Smart throttle
# ============================================================================


class Throttle:
    def __init__(self, frame_budget_ms, name="main"):
        self.name = name
        self.frame_budget_ms = float(frame_budget_ms)
        self.level = 0
        self._over_since = None
        self._last_hold = 0.0
        self._last_change = 0.0
        self._event_until = 0.0
        self._event_kind = ""
        self._event_logged = True
        self._last_status_log = 0.0
        self._unattributed_target = 0
        self._unattributed_reason = ""
        self._last_unattributed_log = 0.0
        self._quiet_since = None
        self._own_load = {}
        self._own_load_logged = {}
        self._top_since = None
        self._step_check = None
        self._last_ratio = None
        self._last_own_note = 0.0
        self._own_note = ""
        self._relax_cooldown = RELAX_COOLDOWN_SECONDS
        self._last_step_down = None
        self._heat_state = {}
        self._lock = threading.Lock()

    def note_event(self, kind, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            self._event_until = now + EVENT_WINDOW_SECONDS
            self._event_kind = str(kind)
            self._event_logged = False
            self._over_since = None

    def in_event(self, now=None):
        now = time.monotonic() if now is None else now
        return now < self._event_until

    def event_kind(self):
        return self._event_kind

    def _busy_ratios(self, signals):
        """(busy share, worst share) of the frame time from the signals; the shares come from the feed, or from the averages and this throttle's frame budget."""
        ratio = signals.get("busy_ratio")
        worst = signals.get("busy_worst_ratio")
        budget = self.frame_budget_ms
        if ratio is None and signals.get("busy_avg_ms") is not None and budget > 0:
            ratio = signals["busy_avg_ms"] / budget
        if worst is None and signals.get("busy_worst_ms") is not None and budget > 0:
            worst = signals["busy_worst_ms"] / budget
        return ratio, worst

    def own_load(self, kind):
        """The learned share of the frame time this screen kind uses by itself, or None before it is learned."""
        return self._own_load.get(str(kind or "screen"))

    def _learn_own_load(self, signals, now):
        """Learns the screen's own load from a calm reading (no background work, or the top level held long enough), and lowers it at once on any lighter reading."""
        ratio, _worst = self._busy_ratios(signals)
        if ratio is None:
            return
        kind = str(signals.get("busy_kind") or "screen")
        own = self._own_load.get(kind)
        top_settled = (self.level >= MAX_LEVEL and self._top_since is not None
                       and now - self._top_since >= OWN_LOAD_SETTLE_SECONDS)
        step = self._step_check
        no_gain = (step is not None and now - step[0] >= OWN_LOAD_SETTLE_SECONDS
                   and ratio > step[1] - OWN_LOAD_MIN_GAIN)
        if own is not None and ratio < own:
            new = ratio
            how = "lighter reading"
        elif signals.get("background_active") is False or top_settled or no_gain:
            new = ratio if own is None else own + OWN_LOAD_LEARN_RATE * (ratio - own)
            if signals.get("background_active") is False:
                how = "no background work"
            elif top_settled:
                how = "all background work held"
            else:
                how = "narrowing to level %d did not lower it (%d%% before)" % (self.level, round(step[1] * 100))
        else:
            return
        self._own_load[kind] = new
        logged = self._own_load_logged.get(kind)
        if logged is None or (abs(new - logged[0]) >= OWN_LOAD_LOG_STEP
                              and now - logged[1] >= OWN_LOAD_LOG_INTERVAL_SECONDS):
            self._own_load_logged[kind] = (new, now)
            log.info("[GOVERNOR] screen's own load %s=%d%% of its frame time (%s)", kind, round(new * 100), how)

    def _target(self, signals):
        target = 0
        reasons = []
        immediate = False
        self._own_note = ""
        ratio, worst = self._busy_ratios(signals)
        if ratio is not None:
            kind = str(signals.get("busy_kind") or "screen")
            own = self._own_load.get(kind)
            pressure = ratio
            if own is not None:
                excess = ratio - own
                min_excess = max(OWN_LOAD_MIN_EXCESS, own * OWN_LOAD_MIN_EXCESS_SHARE)
                pressure = min(ratio, 1.0 + excess) if excess >= min_excess else 0.0
                if pressure == 0.0 and ratio >= BUSY_RATIO_LEVELS[0][0]:
                    self._own_note = "%s busy=%d%% own=%d%%" % (kind, round(ratio * 100), round(own * 100))
            lvl = 0
            for threshold, level in BUSY_RATIO_LEVELS:
                if pressure >= threshold:
                    lvl = level
            if lvl and worst is not None and worst - (own or 0.0) >= WORST_BUMP_RATIO:
                lvl = min(MAX_LEVEL, lvl + 1)
            if lvl:
                reasons.append("busy=%d%%%s" % (round(ratio * 100),
                                                (" own=%d%%" % round(own * 100)) if own is not None else ""))
            target = max(target, lvl)
        cpu = signals.get("system_cpu_pct")
        if cpu is not None:
            lvl = 0
            for threshold, level in SYSTEM_CPU_LEVELS:
                if cpu >= threshold:
                    lvl = level
            if lvl:
                reasons.append("system_cpu=%.0f%%" % cpu)
            target = max(target, lvl)
        pictures = signals.get("lost_pictures")
        if pictures is not None:
            lvl = 0
            for threshold, level in LOST_PICTURE_LEVELS:
                if pictures >= threshold:
                    lvl = level
            if lvl:
                reasons.append("lost_pictures=%d" % pictures)
            target = max(target, lvl)
        audio = signals.get("lost_audio")
        if audio:
            reasons.append("lost_audio=%d" % audio)
            target = max(target, LOST_AUDIO_IMMEDIATE_LEVEL)
            immediate = True
        if signals.get("drive_degraded"):
            reasons.append("drive_degraded")
            target = max(target, DRIVE_DEGRADED_LEVEL)
        if "pc_heat_c" in signals and PC_HEAT_THROTTLE_LEVEL > 0:
            # WARNING: owner 2026-12-27 ("create one that provides the info to all 3 locations properly"): the PC's heat from pc_heat's one reader, hot by the same rule the conversions and caption models follow (pc_heat.is_hot).
            import pc_heat
            heat = signals.get("pc_heat_c")
            if pc_heat.is_hot(self._heat_state, heat, pc_heat.heat_rule()):
                reasons.append("pc_heat=%s" % ("%.0fC" % heat if heat is not None else "not known"))
                target = max(target, PC_HEAT_THROTTLE_LEVEL)
        if target > 0 and signals.get("background_active") is False:
            self._unattributed_target = target
            self._unattributed_reason = ", ".join(reasons)
            return 0, "not attributable (no background work running): " + ", ".join(reasons), False
        self._unattributed_target = 0
        lanes = signals.get("background_lanes")
        if target > 0 and lanes:
            reasons.append("bg=" + lanes)
        return target, ", ".join(reasons) or "calm", immediate

    def update(self, signals, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            if now >= self._event_until:
                self._learn_own_load(signals, now)
            self._last_ratio = self._busy_ratios(signals)[0]
            target, reason, immediate = self._target(signals)
            # WARNING: owner logs 2026-11-25 (send_logs68): the busy share of the frame time is not a steadiness test, this screen's own share is 52 to 93 % on a 4-core PC and was never under 100 % after a tune; steady is no level to climb to and no lost pictures.
            note_tune_steady(now >= self._event_until and target == 0 and not signals.get("lost_pictures"), now)
            if (self._last_step_down is not None and now - self._last_step_down >= RELAX_RELAPSE_SECONDS):
                self._last_step_down = None
                if self._relax_cooldown > RELAX_COOLDOWN_SECONDS:
                    self._relax_cooldown = max(RELAX_COOLDOWN_SECONDS, self._relax_cooldown / 2.0)
                    log.info("[GOVERNOR] the last step down held %.0fs; calm wait before a step down now %.0fs",
                             RELAX_RELAPSE_SECONDS, self._relax_cooldown)
            self._note_quiet(signals, target, now)
            if (self._own_note and signals.get("background_active")
                    and now - self._last_own_note >= ATTRIBUTION_LOG_INTERVAL_SECONDS):
                self._last_own_note = now
                log.info("[GOVERNOR] frames over their time from the screen's own work, background work not narrowed: %s",
                         self._own_note)
            if self._unattributed_target > self.level and now - self._last_unattributed_log >= ATTRIBUTION_LOG_INTERVAL_SECONDS:
                self._last_unattributed_log = now
                log.info("[GOVERNOR] pressure NOT attributable to background work (none running): would_level=%d (%s)",
                         self._unattributed_target, self._unattributed_reason)
            if now < self._event_until:
                if target > self.level and not self._event_logged:
                    self._event_logged = True
                    log.info("[GOVERNOR] pressure at event start NOT counted kind=%s would_level=%d (signals from before the event: %s)%s",
                             self._event_kind, target, reason, " (shadow)" if SHADOW_MODE else "")
                self._over_since = None
                if self._event_kind not in RELAX_NEUTRAL_EVENT_KINDS:
                    self._last_hold = now
                return self.level
            if target >= self.level:
                self._last_hold = now
            if target > self.level:
                if self._over_since is None:
                    self._over_since = now
                if immediate:
                    self._set_level(target, "tighten: " + reason, now)
                    self._over_since = None
                elif now - self._over_since >= SUSTAIN_SECONDS:
                    # WARNING: one level per SUSTAIN_SECONDS of pressure, never a jump straight to the target, so the scans are narrowed only as far as it takes (audit stage 5, 2026-11-02: it went 0->4->0 in 35 s cycles); lost audio still jumps at once.
                    self._set_level(self.level + 1, "tighten: " + reason, now)
                    self._over_since = now
            else:
                self._over_since = None
                if (target < self.level and now - self._last_hold >= self._relax_cooldown
                        and now - self._last_change >= RELAX_STEP_SECONDS):
                    self._set_level(self.level - 1, "relax: calm for %.0fs" % (now - self._last_hold), now)
            return self.level

    def _note_quiet(self, signals, target, now):
        """Starts or ends the quiet-PC timer from this tick's signals and logs when the scans speed up or slow back down."""
        cpu = signals.get("system_cpu_pct")
        ratio, _worst = self._busy_ratios(signals)
        light = ratio is None or ratio <= SCAN_QUIET_MAX_BUSY_RATIO
        quiet = (target == 0 and self.level == 0 and cpu is not None
                 and cpu <= SCAN_QUIET_MAX_SYSTEM_CPU_PCT and light)
        if quiet:
            if self._quiet_since is None:
                self._quiet_since = now
        else:
            self._quiet_since = None

    def quiet_seconds(self, now=None):
        """Seconds this throttle has seen the PC quiet, 0 when it is not."""
        now = time.monotonic() if now is None else now
        since = self._quiet_since
        return 0.0 if since is None else max(0.0, now - since)

    def _set_level(self, new_level, reason, now):
        old = self.level
        self.level = max(0, min(MAX_LEVEL, new_level))
        self._last_change = now
        if self.level >= MAX_LEVEL:
            if old < MAX_LEVEL:
                self._top_since = now
        else:
            self._top_since = None
        if self.level > old and self._last_ratio is not None:
            self._step_check = (now, self._last_ratio)
        elif self.level < old:
            self._step_check = None
        if self.level > old:
            self._last_hold = now
            if self._last_step_down is not None and now - self._last_step_down <= RELAX_RELAPSE_SECONDS:
                self._relax_cooldown = min(RELAX_COOLDOWN_MAX_SECONDS, self._relax_cooldown * 2.0)
                log.info("[GOVERNOR] climbed again %.0fs after a step down; calm wait before a step down now %.0fs",
                         now - self._last_step_down, self._relax_cooldown)
            self._last_step_down = None
        elif self.level < old:
            self._last_step_down = now
        if self.level != old:
            _wake_gate_waiters()
            _tune_news(blocking=False)
            log.info("[GOVERNOR] level %d->%d reason=%s%s", old, self.level, reason,
                     " (shadow)" if SHADOW_MODE else "")

    def factor(self, profile, mode=None):
        return effective_factor(self.level, profile, mode)

    def status_due(self, now=None):
        now = time.monotonic() if now is None else now
        if now - self._last_status_log >= STATUS_LOG_INTERVAL_SECONDS:
            self._last_status_log = now
            return True
        return False


# ============================================================================
# SECTION: Signal helpers (pure; the caller reads the real sources and passes values in)
# ============================================================================


class BusyWindow:
    def __init__(self, window_seconds=BUSY_WINDOW_SECONDS):
        self.window_seconds = float(window_seconds)
        self._samples = collections.deque()

    def add(self, busy_ms, now, budget_ms=None, kind=None):
        self._samples.append((now, float(busy_ms), float(budget_ms) if budget_ms else None, kind))
        self._trim(now)

    def _trim(self, now):
        cutoff = now - self.window_seconds
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def stats(self, now):
        self._trim(now)
        if not self._samples:
            return None, None, 0
        values = [v for _, v, _b, _k in self._samples]
        return sum(values) / len(values), max(values), len(values)

    def ratio_stats(self, now, kind=None, default_budget_ms=None):
        """(busy share at BUSY_RATIO_PERCENTILE, worst share, count) of the frames of `kind` (all frames when None), each judged against its own frame time."""
        self._trim(now)
        ratios = []
        for _t, busy, budget, sample_kind in self._samples:
            if kind is not None and sample_kind != kind:
                continue
            budget = budget or default_budget_ms
            if budget and budget > 0:
                ratios.append(busy / budget)
        if not ratios:
            return None, None, 0
        ratios.sort()
        index = min(len(ratios) - 1, max(0, int(round(BUSY_RATIO_PERCENTILE * (len(ratios) - 1)))))
        return ratios[index], ratios[-1], len(ratios)


class LossTracker:
    def __init__(self, window_seconds=LOSS_WINDOW_SECONDS, grace_seconds=MEDIA_START_GRACE_SECONDS):
        self.window_seconds = float(window_seconds)
        self.grace_seconds = float(grace_seconds)
        self._key = None
        self._last_pictures = 0
        self._last_audio = 0
        self._grace_until = 0.0
        self._events = collections.deque()

    def update(self, media_key, pictures, audio, now, in_event=False, ignore_audio=False):
        if media_key != self._key:
            self._key = media_key
            self._last_pictures = int(pictures)
            self._last_audio = int(audio)
            self._grace_until = now + self.grace_seconds
            self._events.clear()
            return 0, 0
        d_pictures = int(pictures) - self._last_pictures
        d_audio = int(audio) - self._last_audio
        self._last_pictures = int(pictures)
        self._last_audio = int(audio)
        if d_pictures < 0 or d_audio < 0:
            self._events.clear()
            return 0, 0
        # WARNING: owner 2026-12-15 audit ("Sound lost by the change itself is blamed on background work"): sound lost while a channel change settles (ignore_audio, tune_sound_settling) is the change's own and never counted.
        if ignore_audio:
            d_audio = 0
        if not in_event and now >= self._grace_until and (d_pictures or d_audio):
            self._events.append((now, d_pictures, d_audio))
        cutoff = now - self.window_seconds
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()
        return sum(e[1] for e in self._events), sum(e[2] for e in self._events)

    def reset(self):
        self._key = None
        self._events.clear()


class _FileTime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]


def _read_system_times_winapi():
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None

    def _value(ft):
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

    return _value(idle), _value(kernel), _value(user)


def _read_system_times_proc():
    with open("/proc/stat", "r", encoding="ascii") as handle:
        fields = handle.readline().split()[1:]
    values = [int(x) for x in fields]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    total = sum(values[:8])
    return idle, total, 0


class SystemCpuSampler:
    """The whole PC's busy share (percent) between two readings. With own_seconds_fn (CPU seconds used so far by the work being paced), that work is left out, so a scan never counts its own load as the PC struggling."""
    # WARNING: owner logs 2026-11-25 (tray8): "then fix it to where it dont struggle ... find out why"; the caption scan ran its model on 11 of 12 cores (capped at 83 % of the PC), read the whole PC as over 70 % busy, called that struggling and stopped itself after 7 minutes of one episode.
    def __init__(self, reader=None, own_seconds_fn=None):
        if reader is None:
            reader = _read_system_times_winapi if os.name == "nt" else _read_system_times_proc
        self._reader = reader
        self._own_fn = own_seconds_fn
        self._units = 1e7 if reader is _read_system_times_winapi else float(os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100)
        self._last = None
        self._own_last = None

    def _own(self):
        if self._own_fn is None:
            return None
        try:
            return self._own_fn()
        except Exception as _swallowed_error:
            _log_swallowed("SystemCpuSampler: reading the paced work's own CPU seconds", _swallowed_error)
            return None

    def percent(self):
        try:
            times = self._reader()
        except Exception as _swallowed_error:
            _log_swallowed("percent: times = self._reader()", _swallowed_error)
            return None
        if times is None:
            return None
        own = self._own()
        previous, self._last = self._last, times
        own_previous, self._own_last = self._own_last, own
        if previous is None:
            return None
        d_idle = times[0] - previous[0]
        d_total = (times[1] - previous[1]) + (times[2] - previous[2])
        if d_total <= 0:
            return None
        d_own = 0.0
        if own is not None and own_previous is not None and own >= own_previous:
            d_own = (own - own_previous) * self._units
        return max(0.0, min(100.0, (d_total - d_idle - d_own) * 100.0 / d_total))


def format_status(throttle, profile, signals, mode=None):
    def _fmt(key, template):
        value = signals.get(key)
        return template % value if value is not None else "n/a"

    busy_ratio, _worst_ratio = throttle._busy_ratios(signals)
    ratio = ("%d%%" % round(busy_ratio * 100.0)) if busy_ratio is not None else "n/a"
    kind = signals.get("busy_kind") or "screen"
    own = throttle.own_load(kind)
    return ("[GOVERNOR] status ch=%s level=%d factor=%.2f screen=%s frame_time=%s busy=%s own=%s busy_avg=%s "
            "busy_worst=%s flip_avg=%s cpu=%s heat=%s "
            "lost_pic=%s lost_aud=%s drive_degraded=%s event=%s bg=%s mode=%s%s" % (
                signals.get("channel", "n/a"), throttle.level, throttle.factor(profile, mode),
                kind, _fmt("frame_time_ms", "%.1fms"), ratio,
                ("%d%%" % round(own * 100.0)) if own is not None else "learning",
                _fmt("busy_avg_ms", "%.1fms"), _fmt("busy_worst_ms", "%.0fms"),
                _fmt("flip_avg_ms", "%.1fms"), _fmt("system_cpu_pct", "%.0f%%"), _fmt("pc_heat_c", "%.0fC"),
                _fmt("lost_pictures", "%d"), _fmt("lost_audio", "%d"),
                "yes" if signals.get("drive_degraded") else "no",
                "yes" if throttle.in_event() else "no", signals.get("background_lanes") or "none",
                mode or get_mode(), " (shadow)" if SHADOW_MODE else ""))


# ============================================================================
# SECTION: Activity tracking and gates (Step 8)
# ============================================================================


_gate_news = threading.Condition()


def _wake_gate_waiters():
    """Wakes the jobs waiting at gate(): a lane let a job go or the load level changed. Never waits for the lock."""
    if _gate_news.acquire(blocking=False):
        try:
            _gate_news.notify_all()
        finally:
            _gate_news.release()


class ActivityTracker:
    def __init__(self):
        self._lock = threading.Lock()
        self._inflight = collections.defaultdict(int)
        self._last_end = {}

    def begin(self, lane):
        with self._lock:
            self._inflight[lane] += 1

    def end(self, lane, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            self._inflight[lane] = max(0, self._inflight[lane] - 1)
            self._last_end[lane] = now
        _wake_gate_waiters()


    def try_begin(self, lane, limit):
        """Atomic check-and-start so two jobs cannot both take the last slot."""
        with self._lock:
            if self._inflight[lane] >= limit:
                return False
            self._inflight[lane] += 1
            return True

    def active_lanes(self, now=None, lookback=None):
        now = time.monotonic() if now is None else now
        lookback = ACTIVITY_LOOKBACK_SECONDS if lookback is None else lookback
        with self._lock:
            lanes = [l for l, n in self._inflight.items() if n > 0]
            lanes += [l for l, t in self._last_end.items()
                      if now - t <= lookback and l not in lanes]
        return sorted(lanes)


_activity = ActivityTracker()
_gate_tls = threading.local()
_gate_state = {"throttle": None, "enabled": True, "waits": 0, "last_wait_log": 0.0, "tune_until": 0.0, "tune_floor_until": 0.0, "caption_until": 0.0, "tune_picture_at": None, "cpu_decoding": False}


@contextlib.contextmanager
def background_activity(lane):
    """Marks Python-heavy background work (guide builds, future guide rows, hub saves, the scan snapshot) as running, so the governor counts it as its own background work instead of unexplained pressure."""
    _activity.begin(lane)
    try:
        yield
    finally:
        _activity.end(lane)


# ============================================================================
# SECTION: The streamed show's buffer (background reads over the share give way to it)
# ============================================================================
# VALUES CHANGE HERE (owner 2026-11-23: "use our throttling system to bring those background works down to make sure our streaming buffer stays ahead"; owner 2026-11-28, plan step C1: "scans read the share only while every buffer is over its floor": below STREAM_BUFFER_FLOOR_SECONDS held ahead the background reads and scans of other files over the server's share wait, and go on again once it has held the floor for STREAM_BUFFER_SETTLE_SECONDS; a hold that has not reached the floor in STREAM_BUFFER_HOLD_MAX_SECONDS lets go until the floor is reached once (the link cannot fill it, and the scans must not stop for good))
STREAM_BUFFER_SETTLE_SECONDS = 3.0
STREAM_BUFFER_HOLD_MAX_SECONDS = 90.0
# VALUES CHANGE HERE (owner 2026-11-28, plan step B1, the rolling buffer in share_relay.py: seconds of a streamed file held in memory ahead of the player at most, and the seconds under which it is filled again up to that ceiling; counted at the file's own bytes per second)
# VALUES CHANGE HERE (owner 2026-11-29, playback plan step 3: about 5 minutes ahead on the channel being watched, as Netflix keeps)
STREAM_BUFFER_CEILING_SECONDS = 300.0
STREAM_BUFFER_FLOOR_SECONDS = 60.0
# VALUES CHANGE HERE (owner 2026-11-28, plan step B1: the memory all the buffers together may hold, this percent of the PC's memory and at most this many MB (about 256 MB on a 4 GB PC, 768 MB on 16 GB); the show on screen takes what it needs first, so a big file on a small PC holds what fits and the log says so)
STREAM_BUFFER_RAM_PERCENT = 6.25
STREAM_BUFFER_RAM_MAX_MB = 768
# VALUES CHANGE HERE (owner 2026-11-28, plan step B1: seconds before the next item of the channel on screen starts that its buffer starts filling (it fills only while the show on screen is over its floor); owner 2026-11-29: "keep the expected buffer lead": the same as STREAM_BUFFER_CEILING_SECONDS, so the show's end never shortens the lead, and every item starting within it gets its buffer)
STREAM_BUFFER_NEXT_AHEAD_SECONDS = 300.0
# VALUES CHANGE HERE (plan step B1: seconds a buffer the player no longer reads (a file that left the screen, a stretch the player left) is kept before it is freed; bytes kept behind the player for a small step back; bytes past a buffer's end a request may land and still be served by that buffer (the gap is read); stretches of one file held at once (an mp4 whose sound is stored apart from its picture needs two); bytes per second assumed for a file whose length is not known yet)
STREAM_BUFFER_IDLE_DROP_SECONDS = 20.0
STREAM_BUFFER_KEEP_BEHIND_BYTES = 4194304
STREAM_BUFFER_JOIN_BYTES = 8388608
# WARNING: owner 2026-12-22 (send_logs73, "i keep losing my buffer"): One Piece 012 and 013 ([Dual-Audio] [Multi-Sub] x265 mp4) store their picture and two sound tracks apart, so the player reads them at three places at once (about 49 MB and 56 MB in, and back again after each slow read); with two stretches allowed every third ask freed one that held 61 to 300 s ahead and the picture stopped while it was read again; the whole relay still keeps under STREAM_BUFFER_RAM_MAX_MB.
STREAM_BUFFER_WINDOWS_PER_FILE = 4
# VALUES CHANGE HERE (owner 2026-12-22, send_logs74 and 75, "improve how it reads them how it is": seconds a place the player reads inside one stretch is remembered after its last ask, and how many seconds of the file (at its own bytes per second) a stretch keeps behind its farthest reader for a slower one; One Piece 015's player read its sound about 8 MB (39 s) behind its picture, the stretch kept only STREAM_BUFFER_KEEP_BEHIND_BYTES behind the picture, and every sound read started another stretch from the server)
STREAM_BUFFER_PLACE_SECONDS = 30.0
STREAM_BUFFER_TRAIL_SECONDS = 300.0

# VALUES CHANGE HERE (share_relay.py, owner 2026-12-01: at a tune, this many bytes right after a file's kept head are read beside the tune read, for the player's first read past the head)
SHARE_RELAY_AFTER_HEAD_BYTES = 4194304
# VALUES CHANGE HERE (share_relay.py, owner 2026-12-19 send_logs50 "it takes longer then the tv stations": bytes of a song's start (its tags and header) read beside the read at its place when a music channel is tuned to)
SHARE_RELAY_SONG_HEAD_BYTES = 1048576
# VALUES CHANGE HERE (share_relay.py, owner 2026-12-19 "stream them ... we get the index info": bytes of a song kept on this PC, its start (tags and header) and its end (end tags); the rest of the song streams)
SHARE_RELAY_SONG_KEPT_HEAD_BYTES = 524288
SHARE_RELAY_SONG_KEPT_TAIL_BYTES = 131072
# VALUES CHANGE HERE (share_relay.py, owner 2026-12-11 "do the first one": the kept copy of a file's start holds this many bytes past its header and index, the player's first read at every open (send_logs7: 0.3 to 1.1 s on the network for each slow tune); a kept copy made before holds them from its next channel warm, its one read of this many bytes)
SHARE_RELAY_KEPT_AFTER_HEAD_BYTES = 4194304

# VALUES CHANGE HERE (share_relay.py, owner 2026-12-01 "channel loading and clean video playback is top priority": from a channel's open until its first picture, the background asks to the server (the next shows, folder checks, caption files) wait, for this many seconds at most)
SHARE_RELAY_TUNE_HOLD_SECONDS = 8.0
# VALUES CHANGE HERE (share_relay.py and retro_tv_emulator.py, owner 2026-12-15 (A): a streamed open whose buffer already holds this many seconds from its place opens right at the clock, with no open-ahead)
SHARE_RELAY_HELD_PLACE_SECONDS = 2.0
# VALUES CHANGE HERE (server_sync.py, owner 2026-12-15 (B), send_logs40: a 13.7 MB copy sent as two 9 MB parts timed the schedule link out (each send has 2 s) and dropped it; a kept copy is sent in parts of this many bytes, each sent in well under the link's 2 s over Wi-Fi, and at most INDEX_COPY_MAX_PARTS parts make one copy (a copy that would need more is answered as missing))
INDEX_COPY_PART_BYTES = 1048576
INDEX_COPY_MAX_PARTS = 64
# VALUES CHANGE HERE (main script and server_scanner.py, owner 2026-12-15: "neither the server nor streaming computer saves them all. just whats live and the 3 shows after that, 4 total per channel, all commercials for the next breaks across all channels, and up to 10 songs if songs need an index"; the kept copies (header, index, the 4 MB past them, end) on both PCs are only those of this window, the commercials of the next HUB_BUFFER_BREAKS breaks too; a copy that leaves it is deleted, the HUB's facts stay)
KEPT_COPY_SHOWS_AFTER_LIVE = 3
KEPT_COPY_SONGS = 10
# VALUES CHANGE HERE (main script, owner 2026-12-15: "we need to do more of that starting in the boot load bar when the app starts bc the server load bar finishes and has a 20 sec timer to go static if it dont finish by then"; on the loading bar, the longest the boot channel's streamed show waits for its whole kept copy from the server before it is read over the share instead)
BOOT_STREAM_COPY_WAIT_SECONDS = 8.0
# VALUES CHANGE HERE (main script, owner 2026-12-15: an open VLC started far from its place is opened again fresh at the clock; the same file missing again within this many seconds is moved inside its open instead, so it never loops)
REOPEN_AT_CLOCK_REPEAT_SECONDS = 60.0
STREAM_BUFFER_FALLBACK_BYTES_PER_SECOND = 262144
# VALUES CHANGE HERE (owner 2026-11-28, the User PC is on Wi-Fi: a refill that read at least STREAM_BUFFER_SLOW_LINK_MIN_BYTES from the share slower than the file plays writes one warning per file at most every STREAM_BUFFER_SLOW_LINK_WARN_SECONDS, saying the link cannot keep that file ahead)
STREAM_BUFFER_SLOW_LINK_MIN_BYTES = 8388608
STREAM_BUFFER_SLOW_LINK_WARN_SECONDS = 600.0
# VALUES CHANGE HERE (owner 2026-11-28, plan step B2: the buffers take turns on the share, whichever runs out soonest reads first; while none of them would run out within STREAM_BUFFER_FLOOR_SECONDS they keep the share at most this percent busy, resting after each read, so the rest of the link stays free)
STREAM_BUFFER_SHARE_BUSY_PERCENT = 70.0
# VALUES CHANGE HERE (owner 2026-11-28, plan step B4: for this many seconds after a User PC connects to its server (a boot, a power cut) a channel whose server does not answer says WAITING FOR THE SERVER; after that it says CAN'T REACH THE SERVER)
SERVER_WAIT_BANNER_SECONDS = 120.0
# VALUES CHANGE HERE (owner 2026-11-28, plan step B4: the boot's loading screen stays up at 100% saying WAITING FOR PLAYBACK for at most this many seconds after it is done, until the boot channel's first picture)
BOOT_WAIT_FOR_PLAYBACK_SECONDS = 20.0
# VALUES CHANGE HERE (owner 2026-12-18, "why are we not just adding the prep work to the boot load so that when its done loading the channel is ready": the boot channel's ready step, its lineup and first show, may hold the boot this long before the boot goes on without it)
BOOT_READY_WAIT_MAX_SECONDS = 30.0

_stream_buffer = {"path": None, "ahead": None, "hold": False, "ok_since": None, "since": None, "gave_up": False}
_stream_buffer_lock = threading.Lock()


def _stream_key(path):
    """A file's key for the buffer hold: a share file without its server part (it is the same file under the server's name or its address, plan step B4), a long-form path in its plain form."""
    text = str(path or "")
    if text.startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    if text.startswith("\\\\") and not text.startswith("\\\\?\\"):
        text = "\\\\*\\" + text[2:].partition("\\")[2]
    return os.path.normcase(os.path.normpath(text))


def note_stream_buffer(path, ahead_seconds, left_seconds, now=None):
    """See _note_stream_buffer_now (it wakes every wait_while_held)."""
    result = _note_stream_buffer_now(path, ahead_seconds, left_seconds, now)
    _tune_news(blocking=False)
    return result


def _note_stream_buffer_now(path, ahead_seconds, left_seconds, now=None):
    """Called on each governor tick with the streamed file on screen, the seconds of it the player holds ahead of the picture and the seconds left of it (path None when no streamed show is playing). Returns "hold" when this call starts holding the background reads over the share, "release" when it lets them go, else None."""
    # WARNING: a show nearly over cannot hold more than is left of it, so both marks are cut to what is left; the hold never outlives the show it was for.
    now = time.monotonic() if now is None else now
    with _stream_buffer_lock:
        state = _stream_buffer
        if path is None or ahead_seconds is None:
            was = state["hold"]
            state.update(path=None, ahead=None, hold=False, ok_since=None, since=None)
            return "release" if was else None
        if state["path"] != _stream_key(path):
            was = state["hold"]
            state.update(path=_stream_key(path), hold=False, ok_since=None, since=None, gave_up=False)
            if was:
                state["hold"] = True
                state["since"] = now
        state["ahead"] = float(ahead_seconds)
        left = max(0.0, float(left_seconds or 0) - 1.0)
        low = min(STREAM_BUFFER_FLOOR_SECONDS, left)
        ok = low
        if low > 0 and ahead_seconds < low:
            state["ok_since"] = None
            if state["gave_up"]:
                return None
            if not state["hold"]:
                state["hold"] = True
                state["since"] = now
                return "hold"
            if now - state["since"] >= STREAM_BUFFER_HOLD_MAX_SECONDS:
                state.update(hold=False, gave_up=True)
                return "gave_up"
            return None
        state["gave_up"] = False
        if state["hold"] and ahead_seconds >= ok:
            if state["ok_since"] is None:
                state["ok_since"] = now
            if now - state["ok_since"] >= STREAM_BUFFER_SETTLE_SECONDS:
                state.update(hold=False, ok_since=None)
                return "release"
            return None
        state["ok_since"] = None
        return None


def stream_needs_the_link(path=None):
    """True while the streamed show on screen holds less of itself ahead than STREAM_BUFFER_FLOOR_SECONDS and has not caught up yet (at most STREAM_BUFFER_HOLD_MAX_SECONDS at a time); a read of that same file never waits for itself."""
    with _stream_buffer_lock:
        state = _stream_buffer
        return bool(state["hold"] and state["path"] and (path is None or _stream_key(path) != state["path"]))


_juggle = {"lead": None, "lead_at": 0.0, "turn": None}


def note_caption_lead(lead_seconds):
    """The live captions of the show on screen report how many seconds ahead of the picture they are (None when no live captions run)."""
    _juggle["lead"] = None if lead_seconds is None else float(lead_seconds)
    _juggle["lead_at"] = time.monotonic()


def caption_lead():
    """The live captions' lead over the picture in seconds, or None when none were reported in the last JUGGLE_LEAD_FRESH_SECONDS."""
    if _juggle["lead"] is None or time.monotonic() - _juggle["lead_at"] > JUGGLE_LEAD_FRESH_SECONDS:
        return None
    return _juggle["lead"]


def juggle_turn(kind, path=None):
    """Whose turn it is among the three jobs that share the link and the processor while a show plays: kind "captions" or "cache"; True when that job may go on now. The picture's buffer comes first: while the streamed show is short of it, captions wait unless they are about to run out (JUGGLE_CAPTION_URGENT_SECONDS) and caching waits. Captions come second: caching waits while they are less than JUGGLE_CAPTION_COMFORT_SECONDS ahead. Only when both are comfortable does caching get its turn."""
    # WARNING: owner 2026-11-25: "buffering video, then captions, then in between keeping things cached and ready ... so they both stay up to speed"
    lead = caption_lead()
    short = stream_needs_the_link(path)
    urgent = lead is not None and lead < JUGGLE_CAPTION_URGENT_SECONDS
    if short and not urgent:
        turn = "the picture's buffer"
    elif lead is not None and lead < JUGGLE_CAPTION_COMFORT_SECONDS:
        turn = "the captions"
    else:
        turn = "caching"
    if turn != _juggle["turn"]:
        _juggle["turn"] = turn
        ahead = stream_buffer_state().get("ahead")
        log.info("[JUGGLE] the turn goes to %s: the picture holds %s ahead%s, the captions are %s ahead",
                 turn, "n/a" if ahead is None else "%.0fs" % ahead, " (short)" if short else "", "n/a" if lead is None else "%.0fs" % lead)
    if kind == "captions":
        return (not short) or urgent
    return turn == "caching"


def video_pace_seconds(path, held_seconds):
    """Seconds per megabyte the buffer of the streamed show on screen waits before its next read over the share: JUGGLE_VIDEO_PACE_SECONDS while that buffer holds STREAM_BUFFER_FLOOR_SECONDS or more and the turn is another job's (the captions or caching), so the link is shared instead of filled with picture the viewer will not reach for minutes; 0 otherwise, and always 0 for any other file. The pace still reads faster than any show plays, so the buffer keeps growing, only slower."""
    with _stream_buffer_lock:
        state = dict(_stream_buffer)
    if not state.get("path") or held_seconds is None or _stream_key(path) != state["path"]:
        return 0.0
    if held_seconds < STREAM_BUFFER_FLOOR_SECONDS or _juggle["turn"] == "the picture's buffer":
        return 0.0
    return JUGGLE_VIDEO_PACE_SECONDS


def stream_buffer_budget_bytes():
    """The memory all streamed-file buffers together may hold on this PC: STREAM_BUFFER_RAM_PERCENT of its memory, at most STREAM_BUFFER_RAM_MAX_MB (the most when the memory cannot be read)."""
    cap = int(STREAM_BUFFER_RAM_MAX_MB * 1048576)
    total_gb = _read_ram_gb()[0]
    if total_gb <= 0:
        return cap
    return int(min(cap, total_gb * 1024 ** 3 * STREAM_BUFFER_RAM_PERCENT / 100.0))


def stream_buffer_state():
    """A copy of the streamed show's buffer state, for log lines."""
    with _stream_buffer_lock:
        return dict(_stream_buffer)


_tune_hooks = []


def on_channel_change(fn):
    """Registers fn(), called at every channel button (hold_background_for_tune) on this program's thread; it must not wait."""
    if fn not in _tune_hooks:
        _tune_hooks.append(fn)


def pause_with_background_helpers(process):
    """A background program started outside start_heavy_work (the server's caption scan model) is paused with the other helper programs at a channel change and goes on when it settles."""
    _note_pausable(process)


_tune_cond = threading.Condition()


def _tune_news(blocking=True):
    """Wakes every wait_while_held: the channel-change state or the streamed show's buffer changed. On the screen and playback paths it never waits for the lock (blocking False); a waiter that misses one wakes at the hold's own end time."""
    if _tune_cond.acquire(blocking=blocking):
        try:
            _tune_cond.notify_all()
        finally:
            _tune_cond.release()


def wake_held_waiters():
    """Wakes every wait_while_held: something a waiter's test reads changed (the program's own scan holds, a game starting or stopping, the program closing). Never waits for the lock."""
    _tune_news(blocking=False)


def wait_while_held(held, longest=None, stop_event=None):
    """Waits while held() is true: woken at once by every change of the channel-change state (a tune, its first picture, its end) and of the streamed show's buffer, and at the latest when the hold's own end time comes; at most `longest` seconds (None: no limit); returns the seconds it waited. A stop_event set while it waits is seen at the next of those."""
    # WARNING: owner 2026-12-27 ("i want to get ride of any constant check we can in place of stuff that lets it know when instead"): the waits for a channel change to settle and for the streamed show's buffer looked every 0.1 to 0.5 s; they are woken by the change itself now.
    began = time.monotonic()
    deadline = None if longest is None else began + float(longest)
    with _tune_cond:
        while held():
            if stop_event is not None and stop_event.is_set():
                break
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                break
            ends = [t for t in (_gate_state.get("tune_until", 0.0), _gate_state.get("caption_until", 0.0),
                                _gate_state.get("tune_began", 0.0) + TUNE_BUFFERS_MAX_SECONDS) if t > now]
            if deadline is not None:
                ends.append(deadline)
            # WARNING: HELD_WAIT_LONGEST_LOOK_SECONDS is only a backstop for a change that came without word; the changes themselves wake it.
            ends.append(now + HELD_WAIT_LONGEST_LOOK_SECONDS)
            _tune_cond.wait(max(0.01, min(ends) - now))
    return time.monotonic() - began


def hold_background_for_tune():
    """See _hold_background_for_tune_now (it wakes every wait_while_held)."""
    result = _hold_background_for_tune_now()
    _tune_news(blocking=False)
    return result


def _hold_background_for_tune_now():
    """Holds every background gate that has not admitted its work yet while a channel is being tuned, until TUNE_BACKGROUND_HOLD_SECONDS after this channel button at least, and pauses the background helper programs already running (pause_background_helpers)."""
    now = time.monotonic()
    pause_background_helpers("a channel change")
    for _hook in list(_tune_hooks):
        try:
            _hook()
        except Exception as _hook_error:
            log.warning("[GOVERNOR] a channel change step failed (%s): %s", getattr(_hook, "__name__", "?"), _hook_error)
    _gate_state["tune_until"] = now + TUNE_BACKGROUND_HOLD_SECONDS
    _gate_state["tune_floor_until"] = now + TUNE_BACKGROUND_HOLD_SECONDS
    _gate_state["tune_sound_settled"] = False
    _gate_state["caption_until"] = now + TUNE_BACKGROUND_HOLD_SECONDS
    _gate_state["tune_began"] = now
    _gate_state["tune_settling_since"] = None
    _gate_state["tune_picture_at"] = None


def release_tune_hold(now=None):
    """See _release_tune_hold_now (it wakes every wait_while_held)."""
    result = _release_tune_hold_now(now)
    _tune_news(blocking=False)
    return result


def _release_tune_hold_now(now=None):
    """The new channel's show is playing: background work stays held until the picture has been steady TUNE_STEADY_SECONDS (as the throttle measures it on this PC), or TUNE_STEADY_MAX_SECONDS at most, and never before TUNE_BACKGROUND_HOLD_SECONDS after the last channel button."""
    now = time.monotonic() if now is None else now
    _gate_state["tune_until"] = max(now + TUNE_STEADY_MAX_SECONDS, _gate_state.get("tune_floor_until", 0.0))
    _gate_state["tune_settling_since"] = now
    _gate_state["tune_steady_since"] = None


def note_tune_first_picture(now=None):
    """See _note_tune_first_picture_now (it wakes every wait_while_held)."""
    result = _note_tune_first_picture_now(now)
    _tune_news(blocking=False)
    return result


def _note_tune_first_picture_now(now=None):
    """The new channel's first picture is up: live captions may start TUNE_CAPTION_START_DELAY_SECONDS from now and the other background work once the picture has run TUNE_STEADY_SECONDS (the steady count starts here, never earlier)."""
    now = time.monotonic() if now is None else now
    if _gate_state.get("tune_picture_at") is not None:
        return
    _gate_state["tune_picture_at"] = now
    if _gate_state.get("caption_until", 0.0) > now:
        _gate_state["caption_until"] = now + TUNE_CAPTION_START_DELAY_SECONDS
    if _gate_state.get("tune_settling_since") is not None:
        _gate_state["tune_steady_since"] = None


def caption_tune_hold(now=None, stream_too=True):
    """True from the channel button until TUNE_CAPTION_START_DELAY_SECONDS after the new channel's first picture: live caption chunks wait. After that, once a streamed show holds its buffer, the live captions ride along with the tune (the rest of the background work stays held until both buffers are built) and take turns with the picture's buffer through juggle_turn. Captions from a file, baked in or saved need no live work and are not held."""
    # WARNING: owner logs 2026-11-25 (send_logs68): "letting live captions piggy back on the throttle to quick start them if needed and after building up both buffers throttles down and juggles"; the captions no longer wait for the whole tune hold, only for the first picture and the picture's buffer.
    # WARNING: owner 2026-11-25: "if captions are not just available in a file form or baked in, hold them until video buffers"; a streamed show short of its buffer still holds them.
    # WARNING: owner logs 2026-11-26 (send_logs70): the streamed show's buffer read short for 7 to 16 minutes at a time after a re-tune and the live captions waited here the whole time with nothing on screen; the buffer holds captions for TUNE_BUFFERS_MAX_SECONDS after the channel button at most, and a running caption session that already took its turn through juggle_turn (which lets captions about to run out go first) passes stream_too=False.
    now = time.monotonic() if now is None else now
    if now < _gate_state.get("caption_until", 0.0):
        return True
    if not stream_too or now - _gate_state.get("tune_began", 0.0) >= TUNE_BUFFERS_MAX_SECONDS:
        return False
    return stream_needs_the_link()


def note_tune_steady(steady, now=None):
    """See _note_tune_steady_now (it wakes every wait_while_held)."""
    result = _note_tune_steady_now(steady, now)
    _tune_news(blocking=False)
    return result


def _note_tune_steady_now(steady, now=None):
    """Called by the throttle on each update after a tune: steady is true when this update saw no frames over their time and no lost pictures; TUNE_STEADY_SECONDS of steady updates end the hold."""
    started = _gate_state.get("tune_settling_since")
    if started is None:
        return
    now = time.monotonic() if now is None else now
    if _gate_state.get("tune_picture_at") is None and now < _gate_state["tune_until"]:
        return
    _short = stream_needs_the_link()
    _lead = caption_lead()
    _captions_behind = _lead is not None and _lead < JUGGLE_CAPTION_COMFORT_SECONDS
    if now >= _gate_state["tune_until"]:
        if _short and now - started < TUNE_BUFFERS_MAX_SECONDS:
            _gate_state["tune_until"] = now + 1.0
            return
        _gate_state["tune_until"] = _gate_state.get("tune_floor_until", 0.0) if now < _gate_state.get("tune_floor_until", 0.0) else 0.0
        _gate_state["tune_settling_since"] = None
        _gate_state["tune_sound_settled"] = True
        log.info("[GOVERNOR] tune hold ended after %.0fs before both buffers were built (%s); background work goes on%s",
                 now - started, _buffers_text(_short, _lead), _floor_text(now))
        return
    # WARNING: owner 2026-11-25: "hold scans until video has a steady buffer"; a streamed show still short of its buffer is not steady yet, however smooth its first pictures, and live captions still short of their lead keep the hold too.
    if not steady or _short or _captions_behind:
        _gate_state["tune_steady_since"] = None
        return
    if _gate_state.get("tune_steady_since") is None:
        _gate_state["tune_steady_since"] = now
    elif now - _gate_state["tune_steady_since"] >= TUNE_STEADY_SECONDS:
        # WARNING: owner 2026-12-15 ("waiting for the channel changing to stop for more the 30 secs"): a steady picture never lets background work go before TUNE_BACKGROUND_HOLD_SECONDS after the last channel button.
        _gate_state["tune_until"] = _gate_state.get("tune_floor_until", 0.0) if now < _gate_state.get("tune_floor_until", 0.0) else 0.0
        _gate_state["tune_settling_since"] = None
        _gate_state["tune_sound_settled"] = True
        log.info("[GOVERNOR] both buffers built and the picture steady for %.0fs after the tune (%.1fs after the show started, %s); background work goes on%s",
                 TUNE_STEADY_SECONDS, now - started, _buffers_text(_short, _lead), _floor_text(now))


def _floor_text(now):
    """For the tune hold's log lines: when the hold still waits for TUNE_BACKGROUND_HOLD_SECONDS after the last channel button, how many seconds are left."""
    left = _gate_state.get("tune_floor_until", 0.0) - now
    return " in %.0fs, %.0fs after the last channel change" % (left, TUNE_BACKGROUND_HOLD_SECONDS) if left > 0 else ""


def _buffers_text(short, lead):
    """A few words on the picture's buffer and the live captions' lead, for the tune hold's log lines."""
    ahead = stream_buffer_state().get("ahead")
    return "the picture holds %s%s, the captions are %s ahead" % (
        "n/a" if ahead is None else "%.0fs" % ahead, " (short)" if short else "", "n/a" if lead is None else "%.0fs" % lead)


def hold_background_for_next_item(now=None):
    """The channel on screen is opening its next item (a show after a break, or the next commercial): background work that has not started yet waits until that item plays with both buffers built, like a tune, but the live captions are not held and the picture already on screen counts as the first picture."""
    # WARNING: owner logs 2026-11-25 (send_logs68): "still a lot of stutter when starting shows"; only a channel change held the background work, so a show starting after a break shared the PC with the scans, the guide table and the hub writer.
    now = time.monotonic() if now is None else now
    if now < _gate_state["tune_until"]:
        return
    _gate_state["tune_until"] = now + TUNE_BACKGROUND_HOLD_SECONDS
    _gate_state["tune_settling_since"] = None
    _gate_state["tune_picture_at"] = now


def set_cpu_decoding(value):
    """Called by the app: True while the playing video is decoded by the CPU (the graphics card has no decoder for it), False once a card decodes or the channel changes."""
    _gate_state["cpu_decoding"] = bool(value)


def ffmpeg_scans_at_once(level=None):
    """How many ffmpeg scans the background gates let run at once: this PC's peak (the threads its mode affords) at load level 0, narrowed with the level by LEVEL_FACTOR, never below 1; on a WEAK PC whose CPU is decoding the playing video, at most WEAK_CPU_DECODE_MAX_SCANS_AT_ONCE."""
    level = current_level() if level is None else level
    level = max(0, min(MAX_LEVEL, int(level)))
    value = max(1, int(affordable_threads() * LEVEL_FACTOR[level]))
    if _gate_state.get("cpu_decoding") and get_profile().tier == "WEAK":
        value = min(value, max(1, int(WEAK_CPU_DECODE_MAX_SCANS_AT_ONCE)))
    return value


def tune_loudness_settle_seconds():
    """Seconds a tuned channel must stay on screen before its first loudness scan starts."""
    return TUNE_LOUDNESS_SETTLE_SECONDS


def loudness_parallel_windows(windows):
    """How many of one loudness scan's sample windows are measured at once: never more than the threads this PC's mode affords."""
    return max(1, min(max(1, int(windows)), affordable_threads()))


def tune_sound_settling(now=None):
    """True from the channel button until the new show's picture is steady (or TUNE_BUFFERS_MAX_SECONDS at most): sound lost then is the channel change's own, not background work's."""
    if _gate_state.get("tune_sound_settled", True):
        return False
    now = time.monotonic() if now is None else now
    return now - _gate_state.get("tune_began", 0.0) < TUNE_BUFFERS_MAX_SECONDS


def tune_in_progress():
    """True while a channel tune holds background work."""
    return time.monotonic() < _gate_state["tune_until"]


def hold_background_for_seconds(seconds, why):
    """See _hold_background_for_seconds_now (it wakes every wait_while_held)."""
    result = _hold_background_for_seconds_now(seconds, why)
    _tune_news(blocking=False)
    return result


def _hold_background_for_seconds_now(seconds, why):
    """The server: a User changed channel; background work that has not started waits, and the helper programs already running pause, until `seconds` after the last such change."""
    now = time.monotonic()
    _gate_state["tune_until"] = max(_gate_state.get("tune_until", 0.0), now + float(seconds))
    pause_background_helpers(why)


def wait_while_tuning(stop_event=None, what=""):
    """Holds the calling background work at its next step while a tune holds background work (tune_in_progress), at most TUNE_PAUSE_HELPERS_MAX_SECONDS; returns the seconds it waited."""
    if is_time_critical_thread() or not tune_in_progress():
        return 0.0
    waited = wait_while_held(tune_in_progress, TUNE_PAUSE_HELPERS_MAX_SECONDS, stop_event)
    if waited >= 1.0 and what:
        log.info("[GOVERNOR] %s waited %.1fs for the channel change to settle", what, waited)
    return waited


# ============================================================================
# SECTION: Pausing background helper programs for a channel change
# ============================================================================


# WARNING: owner 2026-12-14 ("it slows drastically or even pauses if needed to get good channel changing right away"): the gates hold work that has not started; a background ffmpeg already running is paused here and goes on where it was once the hold ends.
_pausable = {"procs": [], "paused": {}, "paused_total": {}, "lock": threading.Lock(), "watcher": None}


def _note_pausable(process):
    """Remembers a background helper program started through start_heavy_work so a channel change can pause it."""
    with _pausable["lock"]:
        _pausable["procs"] = [p for p in _pausable["procs"] if p.poll() is None] + [process]


def paused_seconds(process):
    """Seconds a helper program spent paused for channel changes so far (run_heavy_work adds them to its time limit)."""
    with _pausable["lock"]:
        total = _pausable["paused_total"].get(process.pid, 0.0)
        since = _pausable["paused"].get(process.pid)
    return total + (time.monotonic() - since[1] if since else 0.0)


def pause_background_helpers(why):
    """Pauses every background helper program still running and starts the watcher that lets them go on once the tune hold ends; never raises."""
    with _pausable["lock"]:
        running = [p for p in _pausable["procs"] if p.poll() is None]
        _pausable["procs"] = running
        fresh = [p for p in running if p.pid not in _pausable["paused"]]
        for p in fresh:
            if _set_paused(p, True):
                _pausable["paused"][p.pid] = (p, time.monotonic())
        if fresh and _pausable["paused"]:
            log.info("[GOVERNOR] %d background helper program(s) paused for %s; they go on once it settles", len(fresh), why)
        if _pausable["paused"] and (_pausable["watcher"] is None or not _pausable["watcher"].is_alive()):
            _pausable["watcher"] = job_manager.thread("HelperPauseWatch", _resume_when_settled, lane="misc", loop=True)
            _pausable["watcher"].start()


def _resume_when_settled():
    """HelperPauseWatch thread: lets the paused helper programs go on once the tune hold ends, or TUNE_PAUSE_HELPERS_MAX_SECONDS after the first was paused."""
    began = time.monotonic()
    wait_while_held(tune_in_progress, TUNE_PAUSE_HELPERS_MAX_SECONDS)
    with _pausable["lock"]:
        held = list(_pausable["paused"].items())
        _pausable["paused"].clear()
        for pid, (p, at) in held:
            _pausable["paused_total"][pid] = _pausable["paused_total"].get(pid, 0.0) + time.monotonic() - at
            if p.poll() is None:
                _set_paused(p, False)
        if len(_pausable["paused_total"]) > 256:
            _pausable["paused_total"].clear()
    if held:
        log.info("[GOVERNOR] %d background helper program(s) go on after %.1fs paused for the channel change", len(held), time.monotonic() - began)


def _set_paused(process, paused):
    """Pauses or lets go on one helper program; False with one error line when the system refuses."""
    try:
        if os.name == "nt":
            return _windows_set_paused(process, paused)
        import signal
        os.kill(process.pid, signal.SIGSTOP if paused else signal.SIGCONT)
        return True
    except Exception as exc:
        log.warning("[GOVERNOR] helper program pid %s could not be %s: %s", getattr(process, "pid", "?"), "paused" if paused else "let go on", exc)
        return False


# ============================================================================
# SECTION: Windows-only: pausing a helper program (R28)
# ============================================================================


def _windows_set_paused(process, paused):
    """NtSuspendProcess / NtResumeProcess on the helper program's own handle."""
    ntdll = ctypes.WinDLL("ntdll")
    call = ntdll.NtSuspendProcess if paused else ntdll.NtResumeProcess
    call.argtypes = [ctypes.c_void_p]
    status = call(ctypes.c_void_p(int(process._handle)))
    if status != 0:
        raise OSError("NTSTATUS 0x%08x" % (status & 0xFFFFFFFF))
    return True


# ============================================================================
# SECTION: Time-critical threads (the screen thread and the playback thread)
# ============================================================================

_time_critical_idents = set()


def mark_time_critical_thread(on=True):
    """Marks the calling thread as one that never waits on background work (the playback thread), or takes the mark off again; the screen thread always is one."""
    if on:
        _time_critical_idents.add(threading.get_ident())
    else:
        _time_critical_idents.discard(threading.get_ident())


def is_time_critical_thread():
    """True on the screen thread and on any thread marked with mark_time_critical_thread."""
    return threading.current_thread() is threading.main_thread() or threading.get_ident() in _time_critical_idents


def is_marked_time_critical_thread():
    """True only on a thread marked with mark_time_critical_thread (the playback thread)."""
    return threading.get_ident() in _time_critical_idents


_channel_load_idents = set()


def mark_channel_load_thread(on=True):
    """Marks the calling thread as the one that opens a channel's show now (a tune, a guide preview, the next item), or takes the mark off again."""
    if on:
        _channel_load_idents.add(threading.get_ident())
    else:
        _channel_load_idents.discard(threading.get_ident())


def is_channel_load_thread():
    """True on a thread that opens a channel's show now: in the library it is served from what was prepared, or before every background reader."""
    return threading.get_ident() in _channel_load_idents


_playback_step = {"running": False}


def note_playback_step(running):
    """Called by the playback thread: True while it changes a channel or opens the next item, False when that step is done."""
    _playback_step["running"] = bool(running)
    _tune_news(blocking=False)


def playback_needs_the_pc():
    """True while background work should step aside for playback: the playback thread is working on a step, or a channel tune holds background work."""
    return _playback_step["running"] or tune_in_progress()


def register_throttle(throttle):
    _gate_state["throttle"] = throttle


def set_enabled(value):
    _gate_state["enabled"] = bool(value)
    log.info("[GOVERNOR] gates %s (config perf_governor_enabled)", "ENABLED" if _gate_state["enabled"] else "DISABLED")


def enforcing():
    return (not SHADOW_MODE) and _gate_state["enabled"] and _gate_state["throttle"] is not None


def current_level():
    t = _gate_state["throttle"]
    return t.level if t is not None else 0


def health_snapshot():
    """Short text of the governor's state for the health report: the load level, the work running in each lane, the gate waits so far and the scans with work waiting for their turn."""
    with _activity._lock:
        lanes = {lane: n for lane, n in _activity._inflight.items() if n}
    with _scan_turns_lock:
        waiting = sorted(kind for kind, entry in _scan_turns.items() if entry.get("rank") is not None)
    return "level %d, running %s, gate waits %d, scans with work waiting %s" % (
        current_level(), ", ".join("%s %d" % kv for kv in sorted(lanes.items())) or "nothing",
        _gate_state["waits"], ", ".join(waiting) or "none")


def background_active(now=None):
    """(active, 'lane,lane') for the throttle's attribution check."""
    lanes = _activity.active_lanes(now)
    return bool(lanes), ",".join(lanes)


@contextlib.contextmanager
def priority_scope():
    """Work started inside this scope is first-scan / playing-file work and is never held back."""
    _gate_tls.depth = getattr(_gate_tls, "depth", 0) + 1
    try:
        yield
    finally:
        _gate_tls.depth -= 1


def first_start_scan_plan(profile=None, mode=None):
    """(True, reason) when the playing file's first-start scans may run at the same time, (False, reason) when they must run in sequence on this PC right now."""
    profile = profile or get_profile()
    mode = _limit_mode("scan", _resolve_mode(mode))
    if profile.tier == "WEAK":
        return False, "weak PC"
    if mode == "lite":
        return False, "lite mode"
    cores = core_budget(profile, mode)
    if cores < FIRST_START_CONCURRENT_MIN_CORES:
        return False, "scan cores %.1f below %.1f" % (cores, FIRST_START_CONCURRENT_MIN_CORES)
    threads = affordable_threads(profile, mode)
    if threads < FIRST_START_CONCURRENT_MIN_THREADS:
        return False, "threads %d below %d" % (threads, FIRST_START_CONCURRENT_MIN_THREADS)
    level = current_level() if enforcing() else 0
    if level > FIRST_START_CONCURRENT_MAX_LEVEL:
        return False, "load level %d above %d" % (level, FIRST_START_CONCURRENT_MAX_LEVEL)
    return True, "scan cores %.1f, threads %d, load level %d" % (cores, threads, level)


def first_start_scans_concurrent(profile=None, mode=None):
    """True when the playing file's first-start scans may run at the same time on this PC right now."""
    return first_start_scan_plan(profile, mode)[0]


def picture_box_pre_show_parallel(profile=None, mode=None):
    """(sample points decoded at once, reason) for the picture-box scan made before a file's first frame: PICTURE_BOX_PRE_SHOW_PARALLEL where first-start scans may run together, 1 where they must run in sequence."""
    together, why = first_start_scan_plan(profile, mode)
    return (max(1, int(PICTURE_BOX_PRE_SHOW_PARALLEL)) if together else 1), why


def in_priority_scope():
    """True when the calling thread is inside priority_scope (first-scan work of a file about to play)."""
    return getattr(_gate_tls, "depth", 0) > 0


def lane_held(lane):
    """True when the calling thread is inside an admitted gate of this lane."""
    return lane in (getattr(_gate_tls, "held", None) or ())


def _is_priority_context():
    # WARNING: the UI thread must never wait on a gate; it must count as priority.
    return getattr(_gate_tls, "depth", 0) > 0 or is_time_critical_thread()


def _lane_limit(lane, level):
    if lane not in CEILINGS:
        return 1 << 30
    return lane_slots(lane, level, get_profile())


@contextlib.contextmanager
def gate(lane, priority=False, timeout=None, label=""):
    """Context manager around one unit of background work; yields True when admitted, False when the caller's own timeout expired."""
    # WARNING: owner order 2026-11-05: no time cap and no load-level refusal. A job waits only while the PC's capacity is full (the lane's limit, the ffmpeg scans allowed at once for this PC and load level, never fewer than 1), during the short tune hold, or while the scan throttle has stopped the scans because a game could not catch up; the load level narrows the capacity, it never stops the work. While it waits it hands back the scan place it holds.
    held = getattr(_gate_tls, "held", None)
    if held is None:
        held = _gate_tls.held = set()
    # WARNING: a thread that already holds one ffmpeg scan lane is one scan; a step inside it (the audio-track listing of a loudness window, a file key) takes no second place in another ffmpeg lane. Owner log 2026-11-06: loudness windows admitted as priority waited for the length-probe lane, were counted as running scans, and filled the cap that lane waits on; 28 of them stood stuck and no background scan, picture boxes of airing shows included, could start.
    if lane in held or (lane in FFMPEG_SCAN_LANES and not held.isdisjoint(FFMPEG_SCAN_LANES)):
        yield True
        return
    priority = bool(priority) or _is_priority_context()
    admitted = False
    if priority or not enforcing():
        _activity.begin(lane)
        admitted = True
    else:
        start = time.monotonic()
        deadline = None if timeout is None else start + timeout
        waited = False

        def _may_start():
            level = current_level()
            return ((lane == "whisper_slots" or not playback_needs_the_pc()) and scan_throttle_mode() != "stopped"
                    and (lane not in FFMPEG_SCAN_LANES or ffmpeg_scans_running() < ffmpeg_scans_at_once(level))
                    and _activity.try_begin(lane, _lane_limit(lane, level)))
        admitted = _may_start()
        if not admitted:
            waited = True
            with scan_slot_idle():
                while True:
                    if deadline is not None and time.monotonic() >= deadline:
                        _gate_state["waits"] += 1
                        break
                    # WARNING: owner 2026-12-27 ("get ride of any constant check we can in place of stuff that lets it know when instead"): a job let go or a change of the load level wakes it at once; GATE_POLL_SECONDS is now only the longest it waits for that, for the parts of the test that follow the clock (the quiet-PC time).
                    with _gate_news:
                        _gate_news.wait(GATE_POLL_SECONDS)
                    if _may_start():
                        admitted = True
                        break
        if waited and admitted:
            now = time.monotonic()
            if now - _gate_state["last_wait_log"] >= 5.0:
                _gate_state["last_wait_log"] = now
                log.info("[GOVERNOR] gate held back lane=%s %s for %.1fs (level=%d)", lane, label,
                         now - start, current_level())
    if admitted:
        held.add(lane)
        if priority:
            _gate_tls.priority_gates = getattr(_gate_tls, "priority_gates", 0) + 1
    try:
        yield admitted
    finally:
        if admitted:
            held.discard(lane)
            _activity.end(lane)
            if priority:
                _gate_tls.priority_gates -= 1


# ============================================================================
# SECTION: Boot hardware scan (rates the CPU; the result sets the tier, the start mode and the Performance limits)
# ============================================================================

_CLASS_ORDER = ("A", "B", "C")
_MODE_ORDER = ("lite", "standard", "performance")


def _read_cpu_name():
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                value = winreg.QueryValueEx(key, "ProcessorNameString")[0]
                if str(value).strip():
                    return " ".join(str(value).split())
        except Exception as _swallowed_error:
            _log_swallowed("_read_cpu_name: import winreg", _swallowed_error)
    else:
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if line.lower().startswith("model name"):
                        return " ".join(line.split(":", 1)[1].split())
        except Exception as _swallowed_error:
            _log_swallowed("_read_cpu_name: with open('/proc/cpuinfo', 'r', encoding='utf-8', errors='re", _swallowed_error)
    return " ".join(str(platform.processor() or "").split())


def _read_avx2():
    if os.name == "nt":
        try:
            return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))
        except Exception as _swallowed_error:
            _log_swallowed("_read_avx2: return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent", _swallowed_error)
            return None
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.lower().startswith("flags"):
                    return " avx2" in (" " + line.lower())
    except Exception as _swallowed_error:
        _log_swallowed("_read_avx2: with open('/proc/cpuinfo', 'r', encoding='utf-8', errors='re", _swallowed_error)
    return None


def _class_from_threshold(value, table):
    for limit, label in table:
        if value <= limit:
            return label
    return table[-1][1]


def parse_cpu_class(cpu_name):
    """Returns (vendor, generation, class, note) from a CPU model string; class is None when the family is not recognised."""
    name = str(cpu_name or "")
    low = name.lower()
    if "amd" in low or "ryzen" in low or re.search(r"\bfx-|athlon|phenom", low):
        if re.search(r"\bfx-|athlon|phenom|\ba[0-9]+-", low):
            return "amd", 0, "A", "fx/athlon/phenom/a-series"
        if re.search(r"ryzen\s+ai", low):
            return "amd", 9, "C", "ryzen ai"
        found = re.search(r"ryzen\s+[3579]\s+(?:pro\s+)?(\d)(\d{3})", low)
        if found:
            series = int(found.group(1))
            return "amd", series, _class_from_threshold(series, BOOT_SCAN_AMD_SERIES_CLASS), ""
        return "amd", 0, None, "amd family not recognised"
    if "intel" in low or re.search(r"\bcore\b|celeron|pentium|atom", low):
        if re.search(r"celeron|pentium|\batom\b", low):
            return "intel", 0, "A", "celeron/pentium/atom"
        if re.search(r"core\(tm\)\s*ultra|core\s+ultra", low):
            return "intel", 15, "C", "core ultra"
        gen = None
        found = re.search(r"(\d{1,2})(?:st|nd|rd|th)\s+gen", low)
        if found:
            gen = int(found.group(1))
        else:
            found = re.search(r"\bi[3579]-(\d{3,5})", low)
            if found:
                digits = found.group(1)
                if len(digits) == 3:
                    gen = 1
                elif len(digits) == 4:
                    gen = int(digits[:2]) if digits[0] == "1" else int(digits[0])
                else:
                    gen = int(digits[:2])
        if gen is not None:
            return "intel", gen, _class_from_threshold(gen, BOOT_SCAN_INTEL_GEN_CLASS), ""
        return "intel", 0, None, "intel family not recognised"
    return "unknown", 0, None, "vendor not recognised"


def _demote(label, steps=1):
    index = max(_CLASS_ORDER.index(label) - steps, 0)
    return _CLASS_ORDER[index]


def _min_mode(first, second):
    return _MODE_ORDER[min(_MODE_ORDER.index(first), _MODE_ORDER.index(second))]


def make_hardware_fingerprint(profile, cpu_name=""):
    """Hardware-only fingerprint (CPU model, cores, RAM bucket, GPU names); software versions are not part of it."""
    bucket = BOOT_SCAN_FINGERPRINT_BUCKET_GB
    ram_bucket = int(round(profile.ram_total_gb / bucket) * bucket) if profile.ram_total_gb > 0 else 0
    parts = [
        "c" + " ".join(str(cpu_name or "unknown").lower().split()),
        "p%d" % profile.physical_cores, "e%d" % profile.efficiency_cores,
        "l%d" % profile.logical_cores, "r%d" % ram_bucket,
        "g" + ";".join(sorted(str(n).lower() for n in profile.gpu_names)),
    ]
    return hashlib.sha1("|".join(parts).encode("utf-8", "replace")).hexdigest()[:12]


def rate_cpu(cpu_name, physical_cores, ram_total_gb):
    """Rates the CPU model into class A / B / C, then adjusts for cores and RAM; unknown chips use the core-count class."""
    vendor, generation, label, note = parse_cpu_class(cpu_name)
    source = "model"
    if label is None:
        source = "core-count fallback"
        label = BOOT_SCAN_FALLBACK_CLASS
    base_label = label
    reasons = []
    borderline = (vendor, generation) in BOOT_SCAN_BORDERLINE
    if borderline and label == "B" and physical_cores >= BOOT_SCAN_BORDERLINE_PROMOTE_MIN_PHYSICAL:
        label = "C"
        reasons.append("borderline chip with %d+ physical cores counted as class C" % BOOT_SCAN_BORDERLINE_PROMOTE_MIN_PHYSICAL)
    if physical_cores < BOOT_SCAN_LOW_CORES_BELOW:
        label = _demote(label)
        reasons.append("under %d physical cores" % BOOT_SCAN_LOW_CORES_BELOW)
    if ram_total_gb > 0.0 and ram_total_gb < BOOT_SCAN_LOW_RAM_GB:
        label = _demote(label)
        reasons.append("under %.0f GB RAM" % BOOT_SCAN_LOW_RAM_GB)
    return {"vendor": vendor, "generation": generation, "base_class": base_label, "class": label,
            "class_source": source, "note": note, "reasons": reasons, "borderline": borderline}


_GPU_VENDOR_PATTERNS = (("nvidia", r"nvidia|geforce|quadro|titan"), ("intel", r"intel"),
                        ("amd", r"\bamd\b|radeon|\bati\b|firepro"), ("microsoft", r"microsoft"))


def rate_gpu(gpu_name):
    """Rates one graphics chip from its name: vendor, family, about the year it came out, its age class and the video formats its decoder plays (None = not known)."""
    low = " ".join(str(gpu_name or "").lower().split())
    vendor = "unknown"
    for label, pattern in _GPU_VENDOR_PATTERNS:
        if re.search(pattern, low):
            vendor = label
            break
    for pattern, row_vendor, family, year, decoders in BOOT_SCAN_GPU_TABLE:
        if row_vendor == vendor and re.search(pattern, low):
            age_class = _class_from_threshold(year, BOOT_SCAN_GPU_YEAR_CLASS) if year else None
            return {"name": str(gpu_name), "vendor": vendor, "family": family, "year": year or None,
                    "class": age_class, "decoders": tuple(decoders), "software": family == "software"}
    return {"name": str(gpu_name), "vendor": vendor, "family": "unknown", "year": None,
            "class": None, "decoders": None, "software": False}


def rate_gpus(gpu_names):
    """Rates every real graphics chip; the best one (newest with a decoder, then newest) comes first."""
    rated = [r for r in (rate_gpu(n) for n in gpu_names or ()) if not r["software"]]

    def _rank(r):
        decodes = 1 if (r["decoders"] is None or r["decoders"]) else 0
        return (decodes, r["year"] or 0)
    return sorted(rated, key=_rank, reverse=True)


def gpu_rating_text(rating):
    """One short line for a rated chip, for the log."""
    if rating["decoders"] is None:
        decode = "decoder unknown"
    elif rating["decoders"]:
        decode = "decodes " + "/".join(rating["decoders"])
    else:
        decode = "no video decoder"
    return "%s (%s %s, ~%s, class %s, %s)" % (rating["name"], rating["vendor"], rating["family"],
                                             rating["year"] or "year unknown", rating["class"] or "?", decode)


def vlc_hw_decode_allowed(profile=None):
    """True when the main video engine should ask VLC to decode on the graphics card: the switch is on, this is Windows, CPU Only is not picked and a real graphics card was found whose rating has a video decoder (or could not be rated)."""
    if not VLC_HW_DECODE_ENABLED or os.name != "nt" or cpu_only_picked():
        return False
    profile = profile or get_profile()
    if str(getattr(profile, "gpu_tier", "none")) not in ("dedicated", "onboard"):
        return False
    return any(r["decoders"] is None or r["decoders"] for r in rate_gpus(profile.gpu_names))


def run_boot_scan(profile, cpu_name=None, avx2=None):
    """Scores the machine from CPU model, cores, RAM and GPU; returns the per-capability caps (scan and caption caps are applied by _limit_mode)."""
    if cpu_name is None:
        cpu_name = profile.cpu_name or _read_cpu_name()
    avx2 = _read_avx2() if avx2 is None else avx2
    rating = rate_cpu(cpu_name, profile.physical_cores, profile.ram_total_gb)
    label = rating["class"]
    reasons = list(rating["reasons"])
    tier = classify_tier(profile.effective_physical, profile.logical_cores, profile.ram_total_gb, label)
    start_mode = BOOT_SCAN_CLASS_START_MODE[label]
    top = tier == "STRONG" or (label == "C" and (profile.physical_cores >= BOOT_SCAN_TOP_MIN_PHYSICAL or profile.hybrid)
                               and strong_ram_enough(profile.ram_total_gb))
    if tier == "WEAK":
        start_mode = "lite"
    elif top:
        start_mode = "performance"
    performance_ok = (tier in BOOT_SCAN_PERFORMANCE_SCAN_TIERS
                      and profile.effective_physical >= BOOT_SCAN_PERFORMANCE_SCAN_MIN_EFFECTIVE)
    scan_cap = "performance" if performance_ok else "standard"
    caption_cap = scan_cap
    if avx2 is False:
        caption_cap = "off"
        reasons.append("no AVX2: captions off")
    caps = {
        "scan": scan_cap,
        "caption": caption_cap,
        "effects": _min_mode(start_mode, BOOT_SCAN_EFFECTS_MAX_MODE),
        "video": start_mode,
        "gpu": "%s" % profile.gpu_tier,
    }
    gpus = rate_gpus(profile.gpu_names)
    return {
        "cpu_name": cpu_name, "vendor": rating["vendor"], "generation": rating["generation"],
        "base_class": rating["base_class"], "class": label, "class_source": rating["class_source"],
        "note": rating["note"], "reasons": reasons, "avx2": avx2, "borderline": rating["borderline"],
        "tier": tier, "start_mode": start_mode, "caps": caps,
        "hardware_fingerprint": make_hardware_fingerprint(profile, cpu_name),
        "gpus": gpus, "gpu_class": gpus[0]["class"] if gpus else None,
        "video_hw_decode": vlc_hw_decode_allowed(profile),
    }


def _ensure_boot_scan():
    """The boot scan result, computed on first use; None when the scan failed."""
    with _state_lock:
        scan = _state.get("boot_scan")
        failed = _state.get("boot_scan_failed")
    if scan is not None or failed:
        return scan
    profile = get_profile()
    try:
        result = run_boot_scan(profile)
    except Exception as err:
        log.warning("[GOVERNOR BOOT SCAN] failed: %s", err)
        with _state_lock:
            _state["boot_scan_failed"] = True
        return None
    with _state_lock:
        if _state.get("boot_scan") is None:
            _state["boot_scan"] = result
        return _state["boot_scan"]


def get_boot_scan():
    return _ensure_boot_scan()


_limit_logged = set()


def _limit_mode(capability, mode):
    """The mode this PC can actually run `capability` at: Performance drops to Standard where the boot scan says the PC cannot take it; Lite and Standard are never changed."""
    if mode != "performance":
        return mode
    scan = _ensure_boot_scan()
    cap = ((scan or {}).get("caps") or {}).get(capability)
    if cap is None or cap == "performance":
        return mode
    if capability not in _limit_logged:
        _limit_logged.add(capability)
        log.info("[GOVERNOR] Performance limited to Standard for %s on this PC (cpu class %s, tier %s, scan cap %s)",
                 capability, (scan or {}).get("class"), (scan or {}).get("tier"), cap)
    return "standard"


def _log_boot_scan(profile):
    result = _ensure_boot_scan()
    if result is None:
        return None
    caps = result["caps"]
    log.info(
        "[GOVERNOR BOOT SCAN] cpu=%r vendor=%s generation=%s class=%s (base %s, %s) borderline=%s avx2=%s "
        "tier=%s would_start_mode=%s caps: scan=%s caption=%s effects=%s video=%s gpu=%s hw_fingerprint=%s "
        "adjustments=%s%s",
        result["cpu_name"], result["vendor"], result["generation"], result["class"], result["base_class"],
        result["class_source"], result["borderline"], result["avx2"], profile.tier, result["start_mode"],
        caps["scan"], caps["caption"], caps["effects"], caps["video"], caps["gpu"],
        result["hardware_fingerprint"], "; ".join(result["reasons"]) or "none",
        (" note=" + result["note"]) if result["note"] else "")
    log.info("[GOVERNOR BOOT SCAN] gpu rating: %s; video decoding on the graphics card: %s",
             "; ".join(gpu_rating_text(r) for r in result.get("gpus") or ()) or "no real graphics card",
             "yes" if result.get("video_hw_decode") else "no")
    return result


# ============================================================================
# SECTION: Software fingerprint (logged at boot)
# ============================================================================


def make_fingerprint(profile, vlc_version="", app_version="", pygame_version=""):
    bucket = RAM_FINGERPRINT_BUCKET_GB
    ram_bucket = int(round(profile.ram_total_gb / bucket) * bucket) if profile.ram_total_gb > 0 else 0
    parts = [
        "p%d" % profile.physical_cores, "e%d" % profile.efficiency_cores,
        "l%d" % profile.logical_cores, "r%d" % ram_bucket,
        "g" + ";".join(sorted(str(n) for n in profile.gpu_names)),
        "v" + str(vlc_version or "unknown"),
        "a" + str(app_version or "unknown"),
        "y" + str(pygame_version or "unknown"),
    ]
    return hashlib.sha1("|".join(parts).encode("utf-8", "replace")).hexdigest()[:12]


# ============================================================================
# SECTION: Module state and public entry points
# ============================================================================

_state = {
    "profile": None,
    "mode": ACTIVE_MODE_DEFAULT,
    "fingerprint": "",
    "started": False,
    "boot_scan": None,
    "boot_scan_failed": False,
    "captions_memory_ok": None,
    "captions_lock_reason": "",
}
_state_lock = threading.Lock()


def get_profile():
    with _state_lock:
        if _state["profile"] is None:
            physical, efficiency, logical, source = _read_cpu_counts()
            ram_total, ram_avail = _read_ram_gb()
            _state["profile"] = build_profile(physical, efficiency, logical, ram_total, ram_avail, source)
        return _state["profile"]


def set_mode(value):
    _state["mode"] = normalize_mode(value)
    _apply_cv2_threads_logged()
    return _state["mode"]


_cv2_threads_applied = {"count": None}


def _apply_cv2_threads_logged():
    count = apply_cv2_threads(_state["mode"])
    if count is not None and count != _cv2_threads_applied["count"]:
        _cv2_threads_applied["count"] = count
        log.info("[GOVERNOR] OpenCV threads=%d (mode=%s, logical threads=%d)", count, _state["mode"],
                 get_profile().logical_cores)


def is_weak(profile=None):
    """True when the machine is labelled WEAK; Performance mode is not selectable then."""
    profile = profile or get_profile()
    return profile.tier == "WEAK"


def has_graphics(profile=None):
    """False only when the boot scan found no graphics hardware at all (a CPU-only PC); true while the scan has not run yet."""
    profile = profile or get_profile()
    return str(getattr(profile, "gpu_tier", "none")) != "none"


def allowed_modes(profile=None):
    """Modes the user may select on this machine, in menu order; Performance needs a PC that is not WEAK and has graphics hardware."""
    weak = is_weak(profile)
    no_graphics = not has_graphics(profile)
    return tuple(name for name in MODE_NAMES if not ((weak or no_graphics) and name == "performance"))


def next_mode(current=None, profile=None):
    """The mode after `current` in the menu cycle (Lite, Standard, Performance), skipping modes not allowed here."""
    allowed = allowed_modes(profile)
    current = _resolve_mode(current)
    if current not in allowed:
        return ACTIVE_MODE_DEFAULT
    return allowed[(allowed.index(current) + 1) % len(allowed)]


def _auto_mode(profile):
    scan = _state.get("boot_scan")
    pick = scan["start_mode"] if scan else ACTIVE_MODE_DEFAULT
    return pick if pick in allowed_modes(profile) else ACTIVE_MODE_DEFAULT


def apply_boot_mode(config, force_auto=False):
    """Picks the starting mode into `config` and applies it live; returns True when the config changed and needs saving."""
    profile = get_profile()
    scan = _state.get("boot_scan")
    fingerprint = scan["hardware_fingerprint"] if scan else make_hardware_fingerprint(profile, "")
    auto = _auto_mode(profile)
    saved = str(config.get(MODE_CONFIG_KEY, "") or "").strip().lower()
    saved_source = config.get(MODE_SOURCE_CONFIG_KEY)
    same_hardware = config.get(MODE_FINGERPRINT_CONFIG_KEY) == fingerprint
    if force_auto:
        mode, source, why = auto, "auto", "reset"
    elif same_hardware and saved in allowed_modes(profile):
        mode = saved
        source = saved_source if saved_source in ("auto", "user") else "auto"
        why = "saved mode, hardware unchanged"
    else:
        mode, source = auto, "auto"
        why = "no saved mode" if not saved else ("hardware changed" if not same_hardware else "saved mode not allowed here")
    before = (config.get(MODE_CONFIG_KEY), config.get(MODE_SOURCE_CONFIG_KEY),
              config.get(MODE_AUTO_CONFIG_KEY), config.get(MODE_FINGERPRINT_CONFIG_KEY))
    config[MODE_CONFIG_KEY] = mode
    config[MODE_SOURCE_CONFIG_KEY] = source
    config[MODE_AUTO_CONFIG_KEY] = auto
    config[MODE_FINGERPRINT_CONFIG_KEY] = fingerprint
    set_mode(mode)
    log.info("[GOVERNOR] mode=%s source=%s auto_pick=%s (%s) fingerprint=%s", mode, source, auto, why, fingerprint)
    log_mode_ceilings()
    return before != (mode, source, auto, fingerprint)


def log_mode_ceilings():
    """Writes the [GOVERNOR] ceilings line for the mode now in effect: the lane ceilings, thread counts and core budget it gives."""
    profile = get_profile()
    mode_now = _state["mode"]
    log.info(
        "[GOVERNOR] ceilings mode=%s budget_cores=%.1f probe+duration=%s loudness+bake=%s music=%s whisper_slots=%s "
        "whisper_threads=%d cropdetect_threads=%s vlc_avcodec_threads=%d affordable_threads=%d caption_cadence=%s "
        "scan_threads=%d scan_gpu_decode=%s",
        mode_now, core_budget(profile, mode_now), lane_ceiling("probe_and_duration"), lane_ceiling("loudness_and_bake"),
        lane_ceiling("music_loudness"), lane_ceiling("whisper_slots"),
        whisper_threads(profile), lane_ceiling("cropdetect_threads"), vlc_decoder_threads(profile),
        affordable_threads(profile), caption_cadence(), scan_threads(profile),
        SCAN_GPU_DECODE_HWACCEL if scan_gpu_decode_allowed(profile) else "off")


def choose_mode(config, mode):
    """Records a mode the user picked in the menu and applies it live; returns the mode now in effect."""
    mode = mode if mode in allowed_modes() else ACTIVE_MODE_DEFAULT
    config[MODE_CONFIG_KEY] = mode
    config[MODE_SOURCE_CONFIG_KEY] = "user"
    set_mode(mode)
    log.info("[GOVERNOR] mode=%s source=user (menu)", mode)
    log_mode_ceilings()
    return mode


def get_mode():
    return _state["mode"]


def caption_max_big_enough(profile=None):
    """True when this PC is big enough for Max at all (CAPTION_MAX_MIN_LOGICAL processors, CAPTION_MAX_MIN_TOTAL_RAM_GB memory, not WEAK, Performance mode allowed)."""
    profile = profile or get_profile()
    if is_weak(profile) or "performance" not in allowed_modes(profile) or "max" not in CAPTION_WORD_MODEL:
        return False
    total_gb = float(getattr(profile, "ram_total_gb", 0.0) or 0.0)
    return int(getattr(profile, "logical_cores", 1) or 1) >= CAPTION_MAX_MIN_LOGICAL and total_gb >= CAPTION_MAX_MIN_TOTAL_RAM_GB


def caption_max_expected_rate():
    """How fast Max's model would read on this PC: the live caption speed test's result times Max's share next to the model it timed (CAPTION_MAX_SPEED_SHARE), or None before a test of a model in that table."""
    rate = _state.get("caption_speed_rate")
    share = CAPTION_MAX_SPEED_SHARE.get(_state.get("caption_speed_model"))
    if rate is None or share is None:
        return None
    return float(rate) * float(share)


def set_caption_max_here(here):
    """Takes whether Max's model files are in the caption model folder."""
    with _state_lock:
        _state["caption_max_here"] = bool(here)


def set_caption_max_told(ok):
    """The tray's governor: whether the program found that this PC can run Max (its settings' caption_max_ok); None lets this governor work it out itself."""
    with _state_lock:
        _state["caption_max_told"] = None if ok is None else bool(ok)


def caption_max_ok(profile=None):
    """True when this PC can run Max: big enough (caption_max_big_enough) and its expected read (caption_max_expected_rate) at least CAPTION_MAX_MIN_RATE; decided before Max's model is downloaded, never by timing it."""
    # WARNING: owner 2026-12-23: "If the computer could not handle it, it should not be an option in the first place. testing it after you downloaded it is something a stupid person would do".
    told = _state.get("caption_max_told")
    if told is not None:
        return told
    expected = caption_max_expected_rate()
    return caption_max_big_enough(profile) and expected is not None and expected >= CAPTION_MAX_MIN_RATE


def offered_caption_qualities(profile=None):
    """The Captions Quality button's cycle: the choices this PC may use (allowed_caption_qualities), and Max when this PC can run it (caption_max_ok) though its model is not downloaded yet; picking Max then asks to download it."""
    # WARNING: owner 2026-12-23: "make max a download. if you select max, a yes or no pop up will come up. to download"; Max's model is no longer shipped (the exe has to stay under 2 GB), so it is offered before its files are here.
    out = list(allowed_caption_qualities(profile))
    if "max" not in out and not is_weak(profile) and caption_max_ok(profile):
        out.append("max")
    return tuple(out)


def allowed_caption_qualities(profile=None):
    """The Captions Quality choices this PC may use, in button order: Lite only on a WEAK PC; otherwise each choice up to the best performance mode it may use, and Max when this PC can run it (caption_max_ok) and its model is downloaded."""
    if is_weak(profile):
        return ("lite",)
    modes = allowed_modes(profile)
    out = [q for q in CAPTION_QUALITY_NAMES if q in CAPTION_WORD_MODEL and q in modes]
    if "max" in CAPTION_WORD_MODEL and caption_max_ok(profile) and (_state.get("caption_max_here") or _state.get("caption_max_told")):
        out.append("max")
    return tuple(out) or ("lite",)


def best_caption_quality(profile=None):
    """The Captions Quality this PC starts on: the best choice it may use, never Max (owner 2026-12-22: "max is a choice that needs to be made even if its the best for that computer")."""
    allowed = [q for q in allowed_caption_qualities(profile) if q != "max"]
    return allowed[-1] if allowed else "lite"


def effective_caption_quality(picked=None, mode=None, profile=None):
    """The caption settings row in use: the Captions Quality picked when this PC may use it, else the best one it may use (best_caption_quality). The performance mode no longer decides it (owner 2026-12-22: "performance mode does not change the captions choice anymore"); mode is taken only so older callers still work."""
    allowed = allowed_caption_qualities(profile)
    if picked in allowed:
        return picked
    return best_caption_quality(profile)


def set_caption_quality(picked):
    """Takes the saved Captions Quality pick (None: follow the performance mode)."""
    with _state_lock:
        _state["caption_quality"] = picked if picked in CAPTION_QUALITY_NAMES else None


def caption_quality():
    """The caption settings row this PC uses now (lite, standard, performance or max): the Captions Quality picked, else the best this PC may use."""
    return effective_caption_quality(_state.get("caption_quality"))


def next_caption_quality(current=None, profile=None):
    """The Captions Quality after `current` in the button's cycle (offered_caption_qualities), skipping the choices this PC may not use."""
    allowed = offered_caption_qualities(profile)
    current = current if current in allowed else caption_quality()
    if current not in allowed:
        return allowed[0]
    return allowed[(allowed.index(current) + 1) % len(allowed)]


def choose_caption_quality(config, picked):
    """Records the Captions Quality picked in the menu and uses it at once; returns the row now in use."""
    picked = picked if picked in allowed_caption_qualities() else caption_quality()
    config[CAPTION_QUALITY_CONFIG_KEY] = picked
    set_caption_quality(picked)
    log.info("[GOVERNOR] captions quality=%s (menu), model %s", picked, CAPTION_WORD_MODEL.get(picked))
    return picked


def start(gpu_tier="none", gpu_names=(), vlc_version="", app_version="", pygame_version="",
          sdl_version="", mode=None):
    profile = get_profile()
    with _state_lock:
        profile.gpu_tier = str(gpu_tier)
        profile.gpu_names = tuple(str(n) for n in gpu_names)
        _state["fingerprint"] = make_fingerprint(profile, vlc_version, app_version, pygame_version)
        if mode is not None:
            _state["mode"] = normalize_mode(mode)
        first = not _state["started"]
        _state["started"] = True
        if first:
            _state["boot_scan"] = None
            _state["boot_scan_failed"] = False
    if first:
        _log_boot_scan(profile)
        scan_caption_memory()
        # WARNING: the start mode (lite, standard or performance) is picked a moment later by apply_boot_mode; nothing that depends on the mode is logged here, or the boot log names the wrong mode (L16).
        apply_cv2_threads(_state["mode"])
        log.info(
            "[GOVERNOR] profile cores=%d/%d (efficiency=%d) ram=%.1fGB (avail %.1fGB) gpu=%s [%s] "
            "tier=%s shell=%s shadow=%s frame_budget=%.2fms cpu_source=%s "
            "pygame=%s sdl=%s fingerprint=%s",
            profile.physical_cores, profile.logical_cores, profile.efficiency_cores,
            profile.ram_total_gb, profile.ram_avail_gb, profile.gpu_tier,
            "; ".join(profile.gpu_names) or "none", profile.tier,
            _shell["active"], SHADOW_MODE, profile.frame_budget_ms, profile.cpu_source,
            pygame_version or "unknown", sdl_version or "unknown", _state["fingerprint"])
    return profile


def new_throttle(name="main"):
    t = Throttle(get_profile().frame_budget_ms, name)
    if name == "main":
        register_throttle(t)
    return t


__all__ = [
    "MachineProfile", "Throttle", "MODE_TABLE", "MODE_NAMES", "SHADOW_MODE",
    "get_profile", "start", "set_mode", "get_mode", "normalize_mode", "core_budget", "whisper_threads",
    "feature_locked", "menu_fps", "lane_ceiling", "lane_slots", "effective_factor", "level_allows", "new_throttle",
    "ffmpeg_scans_at_once", "tune_loudness_settle_seconds", "loudness_parallel_windows", "note_tune_steady", "hold_background_for_next_item",
    "make_fingerprint",
    "build_profile", "classify_tier", "BusyWindow", "LossTracker", "SystemCpuSampler", "format_status",
    "gate", "priority_scope", "in_priority_scope", "lane_held", "first_start_scan_plan", "first_start_scans_concurrent", "background_active", "enforcing", "set_enabled",
    "register_throttle", "current_level",
    "run_boot_scan", "get_boot_scan", "parse_cpu_class", "rate_gpu", "rate_gpus", "gpu_rating_text", "vlc_hw_decode_allowed", "make_hardware_fingerprint",
    "vlc_decoder_threads", "affordable_threads", "caption_cadence", "cv2_threads", "apply_cv2_threads", "rate_cpu",
    "set_shell_mode", "is_shell_mode", "is_weak", "has_graphics", "scan_caption_memory", "caption_memory_locked", "caption_mark_crashed", "caption_mark_no_memory", "set_caption_speed", "caption_speed_too_slow", "live_captions_blocked", "caption_lock_reason", "set_caption_load_marker", "set_previous_run_unclean", "caption_load_begin", "caption_load_resident", "caption_load_done", "caption_forgive_if_memory_ok", "caption_load_interrupted", "caption_watch_start", "caption_watch_stop", "read_commit_gb", "read_process_memory_mb", "allowed_modes", "next_mode", "allowed_caption_qualities", "offered_caption_qualities", "caption_max_big_enough", "caption_max_expected_rate", "set_caption_max_here", "set_caption_max_told", "caption_max_ok", "best_caption_quality", "effective_caption_quality", "set_caption_quality", "caption_quality", "next_caption_quality", "choose_caption_quality", "apply_boot_mode", "choose_mode", "log_mode_ceilings",
    "quiet_seconds", "pc_is_quiet", "quiet_lane_bonus", "scan_threads", "scan_thread_slot", "scan_gpu_decode_allowed",
    "music_scan_class", "music_analysis_class", "music_scan_falling_behind",
]

# VALUES CHANGE HERE: the least time between two automatic re-tunes of a channel that has produced no picture.
STALL_RETUNE_GAP_MS = 8000


# VALUES CHANGE HERE: the PREPARING SERVER bar and the link test it runs.
SERVER_PREP_MAX_SECONDS = 30.0
SERVER_PREP_LINGER_SECONDS = 0.6
# VALUES CHANGE HERE (main script, owner 2026-11-29: "when the preparing server hits 100%, it starts when its ready or falls back to static after 20 seconds. load bar disappears either after the 20 secs or when the video plays"; seconds after the PREPARING SERVER bar reaches 100% that the channel waits for its picture, under the bar, before Static)
SERVER_PREP_PICTURE_WAIT_SECONDS = 20.0
# VALUES CHANGE HERE (server/server_stream_check.py, owner 2026-11-29 "add what we need to track down why its slow": seconds between two [SERVER STREAM CHECK] lines while a User watches, and the MB read from the show on air on the server's own drive for each)
SERVER_STREAM_CHECK_SECONDS = 60.0
SERVER_STREAM_CHECK_READ_MB = 8
SERVER_LINK_HEAVY_BELOW_MB_S = 40.0
DRIVE_SAMPLE_SEARCH_SECONDS = 4.0
DRIVE_SAMPLE_SEARCH_FOLDERS = 400
DRIVE_SAMPLE_RETRY_SECONDS = 300.0
DRIVE_TEST_FILE_MB = 16
# VALUES CHANGE HERE (server/server_files.py: the most seconds the app waits for the drive upkeep script and for the switch to the streaming account; giving the streaming account read access to a whole drive makes Windows walk every file on it, which takes minutes on a big drive, so the elevated sharing script may run this long; how often the app looks for Windows' permission box while it waits for it; and the seconds the app keeps trying to read the sharing script's result while Windows still holds the file open, the script finishing or a virus scanner reading the new file)
SERVER_FILES_UPKEEP_WAIT_SECONDS = 90
SERVER_FILES_STREAM_SWITCH_TIMEOUT_SECONDS = 15
# VALUES CHANGE HERE (server/server_discovery.py: a server announces itself on the home network this often, in seconds, and a User forgets a server it has not heard from for this long)
SERVER_DISCOVERY_ANNOUNCE_INTERVAL = 2.0
SERVER_DISCOVERY_ENTRY_TIMEOUT = 6.0
# VALUES CHANGE HERE (server/server_diagnostics.py: a repeated server diagnostic line is written again at most once in this many seconds per kind)
SERVER_DIAGNOSTICS_REMINDER_SECONDS = 60.0
# VALUES CHANGE HERE (owner log 2026-11-18 13:57: on the screen thread, an answer of the scheduler that the hub does not keep (Static, or no hub) is used again for this many seconds while a background thread asks again; the screen thread asks the scheduler itself only the first time it sees a channel)
SCREEN_SCHEDULER_ASK_GAP_S = 0.5

# VALUES CHANGE HERE (owner 2026-12-27: "make sure it sounds just like our static. the same."): the Static noise is made in code to the measure of the recorded static.wav (48 kHz stereo, 19.5 minutes). Each row is (Hz, the left-plus-right level in dB, the left-minus-right level in dB), against the level from 1 to 4 kHz; None is no sound at that pitch, and the levels between rows are drawn straight between them. The recording is the same in both ears below 4.1 kHz, differs between the ears from 4.2 to 6.3 kHz, and has nothing above 6.5 kHz.
STATIC_SOUND_SHAPE = (
    (0, -5.9, None), (120, -5.6, None), (160, -4.8, None), (250, -4.0, None), (400, -3.3, None), (500, -2.8, None),
    (640, -1.8, None), (800, -0.9, None), (1000, 0.0, None), (4100, -0.1, None), (4200, -0.1, -21.8), (4300, -0.2, -16.4),
    (4600, -0.2, -16.5), (4700, -0.4, -15.0), (4800, -0.6, -15.0), (4900, -1.1, -15.5), (5000, -2.0, -16.4),
    (5100, -3.5, -17.4), (5200, -5.4, -20.2), (5300, -8.2, -22.9), (5400, -11.4, -25.8), (5500, -14.6, -28.9),
    (5600, -15.8, -30.3), (5700, -17.0, -31.6), (5800, -18.7, -33.6), (5900, -21.4, -35.6), (6000, -25.4, -39.6),
    (6100, -30.8, -45.3), (6200, -37.8, -52.3), (6300, -46.3, -63.2), (6400, -64.7, None), (6500, None, None),
)
# VALUES CHANGE HERE (owner 2026-12-27: "i just want it set to one acceptable gain across both and loudness scans or on and off does not effect it. set it to what it would normally be on a crt tv"): the Static noise's one loudness, as 16-bit sample values (the left-plus-right half, root mean square). 2471 is -17 LUFS at full volume, the level every scanned show plays at (LOUDNESS_TARGET_LUFS plus LOUDNESS_STATION_LEVEL_DB): on a CRT the hiss came out of the same volume knob as the show, at about a show's level. The Loudness Scan switch does not touch it; only the volume slider and mute do. 4473 is the recording's own level (-12 LUFS).
STATIC_SOUND_MID_RMS = 2471.0
# VALUES CHANGE HERE: how many seconds of Static noise are made at the start and looped without a break (about 3.5 MB of memory at 44.1 kHz stereo); the loop ends where it began, so the loop point is not heard.
STATIC_SOUND_LOOP_SECONDS = 20.0

# VALUES CHANGE HERE: reading a file's audio-stream header (os.stat plus ffmpeg) is bounded to this long, and a failure (a broken or slow network share) is remembered for this long before it is tried again, so a share problem can't pile up overlapping blocked threads every time a file is retried.
AUDIO_HEADER_STAT_TIMEOUT_MS = 2500.0
AUDIO_HEADER_FAIL_TTL_MS = 30000.0


# ============================================================================
# SECTION: Heavy work kept off the playback cores (plan step B3; the Windows-only part is in its own section below)
# ============================================================================
# VALUES CHANGE HERE (owner 2026-11-28, plan step B3: "keep stuff off my video playback core/thread"; the first logical processors of the PC kept free of the heavy helper programs (ffmpeg scans, the caption model) so the screen thread and the video player always find them free: (logical processors at least, kept free); a PC with fewer than the smallest keeps none, since every processor is needed)
PLAYBACK_CORES_BY_LOGICAL = ((8, 2), (4, 1))
# VALUES CHANGE HERE (owner 2026-11-28, plan step B3: the Windows priority of a heavy helper program: work for the show on screen (live captions, the scan a tune waits for) runs below normal, every other scan runs only when the processor has nothing else to do (idle))
HEAVY_WORK_PLAYING_PRIORITY = "below_normal"
HEAVY_WORK_BACKGROUND_PRIORITY = "idle"

_heavy_work_logged = {"cores": False, "failed": False}


def playback_core_count(logical):
    """How many of the first logical processors are kept free of heavy helper programs on a PC with this many (PLAYBACK_CORES_BY_LOGICAL)."""
    for at_least, kept in PLAYBACK_CORES_BY_LOGICAL:
        if int(logical or 0) >= at_least:
            return int(kept)
    return 0


def background_core_mask(own_mask):
    """(mask, kept) for a heavy helper program: this program's own processor mask less its first playback_core_count processors, and how many were kept free; (0, 0) when none can be kept (every processor is needed)."""
    bits = [b for b in range(max(1, int(own_mask).bit_length())) if int(own_mask) >> b & 1]
    kept = playback_core_count(len(bits))
    if kept <= 0 or kept >= len(bits):
        return 0, 0
    return sum(1 << b for b in bits[kept:]), kept


def heavy_work_is_playing():
    """True when the calling thread does work for the show on screen: inside priority_scope, a gate admitted at priority, or the screen or playback thread."""
    return _is_priority_context() or getattr(_gate_tls, "priority_gates", 0) > 0


def heavy_work_popen_kwargs(playing=None, extra_flags=0):
    """The keyword arguments that start a heavy helper program (ffmpeg, the caption model) at its priority with no window: below normal for the show on screen, idle for the rest (playing None reads it from the calling thread)."""
    playing = heavy_work_is_playing() if playing is None else bool(playing)
    flags = _windows_priority_flag(HEAVY_WORK_PLAYING_PRIORITY if playing else HEAVY_WORK_BACKGROUND_PRIORITY)
    if os.name != "nt":
        return {}
    return {"creationflags": flags | _WINDOWS_CREATE_NO_WINDOW | int(extra_flags)}


def give_way_to_the_stream(command):
    """Before a helper program reads a file on a server's share: waits, handing back the scan place it holds, while the streamed show on screen is under its buffer floor (stream_needs_the_link; never for the show's own file, never on the screen or playback thread). Returns the seconds waited."""
    # WARNING: owner 2026-11-28 (plan step C1): "live buffer, next buffer, ... then the scans"; every scan of another file over the share starts through here, so none takes the link from a buffer under its floor.
    if is_time_critical_thread():
        return 0.0
    shared = next((str(a) for a in command or () if isinstance(a, str) and a.startswith("\\\\")), None)
    if shared is None or not stream_needs_the_link(shared):
        return 0.0
    began = time.monotonic()
    with scan_slot_idle():
        wait_while_held(lambda: stream_needs_the_link(shared))
    waited = time.monotonic() - began
    if waited >= 1.0:
        log.info("[GOVERNOR] a scan of %s waited %.1fs for the streamed show's buffer to reach its floor", os.path.basename(shared), waited)
    return waited


def start_heavy_work(command, playing=None, **kwargs):
    """subprocess.Popen for a heavy helper program: it first gives way to a streamed show under its buffer floor when it reads another file over the share (give_way_to_the_stream), then starts at its priority with no window (heavy_work_popen_kwargs) and kept off the playback cores (keep_off_playback_cores)."""
    import subprocess
    give_way_to_the_stream(command)
    extra = kwargs.pop("creationflags", 0)
    kwargs.update(heavy_work_popen_kwargs(playing, extra))
    process = subprocess.Popen(command, **kwargs)
    keep_off_playback_cores(process)
    end_with_this_program(process)
    if not (heavy_work_is_playing() if playing is None else bool(playing)):
        _note_pausable(process)
    return process


def run_heavy_work(command, playing=None, timeout=None, input=None, check=False, capture_output=False, **kwargs):
    """subprocess.run for a heavy helper program, started by start_heavy_work; the same answers and errors as subprocess.run (TimeoutExpired after killing the program)."""
    import subprocess
    if capture_output:
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    if input is not None:
        kwargs["stdin"] = subprocess.PIPE
    with start_heavy_work(command, playing=playing, **kwargs) as process:
        began = time.monotonic()
        try:
            while True:
                try:
                    stdout, stderr = process.communicate(input, timeout=None if timeout is None else max(0.1, timeout + paused_seconds(process) - (time.monotonic() - began)))
                    break
                except subprocess.TimeoutExpired as exc:
                    # WARNING: time a helper program spent paused for a channel change does not count against its time limit.
                    if time.monotonic() - began < timeout + paused_seconds(process):
                        input = None
                        continue
                    process.kill()
                    exc.stdout, exc.stderr = process.communicate()
                    raise
        except subprocess.TimeoutExpired:
            raise
        except BaseException:
            process.kill()
            raise
        code = process.poll()
    if check and code:
        raise subprocess.CalledProcessError(code, process.args, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(process.args, code, stdout, stderr)


# ============================================================================
# SECTION: Windows-only: helper programs end with the program that started them (R28)
# ============================================================================
# WARNING: owner 2026-12-13: "check them all and make whatever fixes you need so it dont hang up after close like that"; every helper program (ffmpeg, the caption model, the Organizer's conversions and its temperature reader, the server's live repackaging) is put in one job of the program that started it, and Windows ends the job's programs when that program ends, by a normal close or a crash. Programs meant to outlive it (the update helper, the server service, the Media Organizer, Explorer) are never put in it.
# WARNING: Windows codes: JobObjectExtendedLimitInformation is 9, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE is 0x2000.
_WINDOWS_JOB_EXTENDED_LIMITS = 9
_WINDOWS_JOB_KILL_ON_CLOSE = 0x2000
_end_job = {"handle": None, "lock": threading.Lock(), "logged": False, "failed": False}


class _JobBasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32), ("SchedulingClass", ctypes.c_uint32)]


class _JobExtendedLimits(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _JobBasicLimits), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _helper_job(kernel32):
    """This program's kill-on-close job, made once; its handle stays open until this program ends, which is what ends the programs in it."""
    with _end_job["lock"]:
        if _end_job["handle"] is None:
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                raise OSError("CreateJobObjectW failed (error %d)" % ctypes.get_last_error())
            limits = _JobExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _WINDOWS_JOB_KILL_ON_CLOSE
            if not kernel32.SetInformationJobObject(job, _WINDOWS_JOB_EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise OSError("SetInformationJobObject failed (error %d)" % ctypes.get_last_error())
            _end_job["handle"] = job
        return _end_job["handle"]


def _helper_has_ended(process):
    """True when a started helper program has already ended (its exit code is there)."""
    try:
        return process.poll() is not None
    except Exception as poll_error:
        log_swallowed("performance_governor: asking whether a helper program has ended", poll_error)
        return False


def end_with_this_program(process):
    """Windows: puts a started helper program in this program's kill-on-close job, so Windows ends it when this program ends; nothing on other systems; False with one error line when Windows refuses."""
    if os.name != "nt" or process is None or getattr(process, "_handle", None) is None:
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        job = _helper_job(kernel32)
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        if not kernel32.AssignProcessToJobObject(job, ctypes.c_void_p(int(process._handle))):
            _code = ctypes.get_last_error()
            # WARNING: owner 2026-12-25 (send_logs95: "could not be tied ... AssignProcessToJobObject failed (error 5)" once at each start, for the caption scan's first helper): Windows answers 5 (access denied) for a helper that has already ended; it cannot keep running, so that is no failure.
            if _helper_has_ended(process):
                return False
            raise OSError("AssignProcessToJobObject failed (error %d)" % _code)
        if not _end_job["logged"]:
            _end_job["logged"] = True
            log.info("[GOVERNOR] helper programs (ffmpeg, the caption model) end when this program ends: they are in its job (first: pid %s)", process.pid)
        return True
    except Exception as exc:
        if not _end_job["failed"]:
            _end_job["failed"] = True
            log.error("[GOVERNOR] a helper program (pid %s) could not be tied to this program, so it may keep running after this program closes: %s", getattr(process, "pid", "?"), exc)
        return False


# ============================================================================
# SECTION: Windows-only: priority and cores of the heavy helper programs (plan step B3, R28)
# ============================================================================
# WARNING: Windows codes: CREATE_NO_WINDOW, the priority classes, PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION.
_WINDOWS_CREATE_NO_WINDOW = 0x08000000
_WINDOWS_PRIORITY_FLAGS = {"idle": 0x00000040, "below_normal": 0x00004000, "normal": 0x00000020}
_WINDOWS_PROCESS_SET_AND_QUERY = 0x0200 | 0x1000


def _windows_priority_flag(name):
    return _WINDOWS_PRIORITY_FLAGS.get(str(name), _WINDOWS_PRIORITY_FLAGS["below_normal"]) if os.name == "nt" else 0


def keep_off_playback_cores(process):
    """Windows: lets a started helper program run only on the logical processors after the first playback_core_count of this program's own; nothing on other systems, on a PC too small to keep any, or when Windows refuses (one log line)."""
    if os.name != "nt" or process is None:
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        own, system = ctypes.c_size_t(0), ctypes.c_size_t(0)
        if not kernel32.GetProcessAffinityMask(kernel32.GetCurrentProcess(), ctypes.byref(own), ctypes.byref(system)):
            raise OSError("GetProcessAffinityMask failed (error %d)" % ctypes.get_last_error())
        mask, kept = background_core_mask(own.value)
        if not mask:
            return False
        handle = kernel32.OpenProcess(_WINDOWS_PROCESS_SET_AND_QUERY, False, int(process.pid))
        if not handle:
            raise OSError("OpenProcess failed (error %d)" % ctypes.get_last_error())
        try:
            if not kernel32.SetProcessAffinityMask(handle, mask):
                _code = ctypes.get_last_error()
                # WARNING: owner 2026-12-25 (send_logs95: "SetProcessAffinityMask failed (error 5)" with the same helper): a helper that has already ended needs no cores.
                if _helper_has_ended(process):
                    return False
                raise OSError("SetProcessAffinityMask failed (error %d)" % _code)
        finally:
            kernel32.CloseHandle(handle)
        if not _heavy_work_logged["cores"]:
            _heavy_work_logged["cores"] = True
            log.info("[GOVERNOR] heavy helper programs (ffmpeg, the caption model) run off the first %d of %d logical processor(s), kept for the screen and the video player", kept, bin(own.value).count("1"))
        return True
    except Exception as exc:
        if not _heavy_work_logged["failed"]:
            _heavy_work_logged["failed"] = True
            log.warning("[GOVERNOR] could not keep a helper program off the playback cores (it runs on every core): %s", exc)
        return False

# VALUES CHANGE HERE (libretro_gl.py, owner 2026-12-02, S461: the lowest OpenGL core version a game core is given, the version Dreamcast, GameCube and PS2 draw with; the largest side in pixels of the picture a core draws into)
GAME_GPU_GL_MAJOR = 3
GAME_GPU_GL_MINOR = 3
GAME_GPU_MAX_SIDE = 4096
# VALUES CHANGE HERE (libretro_gl.py, owner 2026-12-03, send_logs22: the OpenGL core versions above the core's own asked for in turn, newest first, so a driver that gives exactly what is asked for still gives a core its newer shader words)
GAME_GPU_GL_CORE_VERSIONS = ((4, 6), (4, 5), (4, 3), (4, 1), (4, 0))

# VALUES CHANGE HERE (core_options.py, owner 2026-12-04: the options shared by the consoles Genesis Plus GX and PicoDrive run, and by the Game Boy and Game Boy Color cores; used in GAME_CORE_OPTIONS below)
_GPGX_AND_PICODRIVE_OPTIONS = ("genesis_plus_gx_region_detect", "genesis_plus_gx_overclock", "genesis_plus_gx_no_sprite_limit",
                               "genesis_plus_gx_frameskip", "genesis_plus_gx_frameskip_threshold",
                               "picodrive_region", "picodrive_drc", "picodrive_renderer", "picodrive_overclk68k", "picodrive_sprlim",
                               "picodrive_frameskip", "picodrive_frameskip_threshold")
_GB_OPTIONS = ("sameboy_model", "sameboy_rtc", "gambatte_gb_hwmode", "gambatte_up_down_allowed",
               "mgba_gb_model", "mgba_skip_bios", "mgba_idle_optimization", "mgba_frameskip", "mgba_frameskip_threshold",
               "mgba_allow_opposing_directions")
# VALUES CHANGE HERE (core_options.py, owner 2026-12-02: "a sub menu for the core options. to switch between openGL and others"; "fixes to play right are more options im looking for vs screen adjustments": the consoles with a Core Options page, and the core options each page shows, in order; "renderer" is the app's own row; an option the installed core does not declare is left out)
GAME_CORE_OPTIONS = {
    # WARNING: owner 2026-12-04 ("add Core Options button to all consoles ... for weaker computers, openGL vs other options", then "stick to the stuff we already picked to be there. no bezel options, no filters, and other useless options that dont matter for gameplay"): each console lists the options of every core it may run (CORE_DOWNLOAD_CORES) that change speed, the renderer, the resolution, the system run or play itself, read from each core's source; a core shows only the ones it declares, so a console's page holds its installed core's.
    "NES": ("fceumm_region", "fceumm_overclocking", "fceumm_nospritelimit", "fceumm_up_down_allowed",
            "mesen_region", "mesen_overclock", "mesen_nospritelimit",
            "nestopia_favored_system", "nestopia_nospritelimit"),
    "SNES": ("snes9x_region", "snes9x_overclock_superfx", "snes9x_overclock_cycles", "snes9x_reduce_sprite_flicker",
             "snes9x_mode7_hires", "snes9x_up_down_allowed"),
    "GENESIS": _GPGX_AND_PICODRIVE_OPTIONS,
    "SEGACD": _GPGX_AND_PICODRIVE_OPTIONS + ("genesis_plus_gx_cd_latency", "genesis_plus_gx_cd_precache"),
    "32X": _GPGX_AND_PICODRIVE_OPTIONS,
    "MASTERSYSTEM": _GPGX_AND_PICODRIVE_OPTIONS,
    "GG": _GPGX_AND_PICODRIVE_OPTIONS,
    "GB": _GB_OPTIONS,
    "GBC": _GB_OPTIONS,
    "GBA": ("mgba_skip_bios", "mgba_idle_optimization", "mgba_frameskip", "mgba_frameskip_threshold", "mgba_allow_opposing_directions",
            "mgba_solar_sensor_level", "vbanext_bios", "vbanext_frameskip", "vbanext_threaded_renderer"),
    "NGP": ("ngp_language",),
    "NGPC": ("ngp_language",),
    "A2600": ("stella_console",),
    "A7800": ("prosystem_gamepad_dual_stick_hack",),
    "LYNX": ("handy_rot", "handy_overclock", "handy_frameskip", "handy_frameskip_threshold", "lynx_rot_screen", "lynx_force_60hz"),
    "JAGUAR": ("virtualjaguar_usefastblitter", "virtualjaguar_doom_res_hack", "virtualjaguar_bios", "virtualjaguar_pal", "virtualjaguar_frameskip"),
    "ARCADE": ("fbneo-neogeo-mode", "fbneo-cpu-speed-adjust", "fbneo-frameskip-type", "fbneo-frameskip-manual-threshold", "fbneo-hiscores",
               "fbneo-vertical-mode", "fbneo-force-60hz",
               "mame2003-plus_frameskip", "mame2003-plus_skip_disclaimer", "mame2003-plus_skip_warnings", "mame2003-plus_four_way_emulation",
               "mame2003-plus_neogeo_bios", "mame2003-plus_tate_mode"),
    "SATURN": ("beetle_saturn_region", "beetle_saturn_cart", "beetle_saturn_cdimagecache", "beetle_saturn_sh2_jit", "beetle_saturn_jit_scu",
               "beetle_saturn_jit_scsp", "beetle_saturn_cpucache_emumode", "beetle_saturn_opposite_directions",
               "yabause_frameskip", "yabause_numthreads", "yabause_addon_cartridge", "yabause_force_hle_bios"),
    "N64": ("mupen64plus-rdp-plugin", "mupen64plus-rsp-plugin", "mupen64plus-cpucore", "mupen64plus-43screensize", "mupen64plus-ThreadedRenderer",
            "mupen64plus-EnableFBEmulation", "mupen64plus-Framerate", "mupen64plus-FrameDuping", "mupen64plus-pak1", "mupen64plus-pak2",
            "parallel-n64-gfxplugin", "parallel-n64-rspplugin", "parallel-n64-cpucore", "parallel-n64-screensize", "parallel-n64-pak1"),
    "PSX": ("beetle_psx_hw_renderer", "beetle_psx_hw_internal_resolution", "beetle_psx_hw_cpu_dynarec", "beetle_psx_cpu_dynarec",
            "beetle_psx_hw_cpu_freq_scale", "beetle_psx_cpu_freq_scale", "beetle_psx_hw_pgxp_mode", "beetle_psx_pgxp_mode",
            "beetle_psx_hw_cd_fastload", "beetle_psx_cd_fastload", "beetle_psx_hw_skip_bios", "beetle_psx_skip_bios",
            "beetle_psx_hw_region", "beetle_psx_region", "beetle_psx_hw_analog_toggle", "beetle_psx_analog_toggle",
            "pcsx_rearmed_drc", "pcsx_rearmed_psxclock", "pcsx_rearmed_gpu_thread_rendering", "pcsx_rearmed_frameskip_type",
            "pcsx_rearmed_frameskip_threshold", "pcsx_rearmed_region", "pcsx_rearmed_show_bios_bootlogo",
            "swanstation_GPU_Renderer", "swanstation_GPU_ResolutionScale", "swanstation_CPU_ExecutionMode", "swanstation_CPU_Overclock",
            "swanstation_BIOS_PatchFastBoot", "swanstation_CDROM_ReadSpeedup", "swanstation_Console_Region"),
    "PSP": ("renderer", "ppsspp_cpu_core", "ppsspp_internal_resolution", "ppsspp_auto_frameskip", "ppsspp_frameskip", "ppsspp_rendering_mode",
            "ppsspp_fast_memory", "ppsspp_io_timing_method", "ppsspp_gpu_hardware_transform", "ppsspp_vertex_cache",
            "ppsspp_block_transfer_gpu", "ppsspp_locked_cpu_speed"),
    "DREAMCAST": ("renderer", "reicast_threaded_rendering", "reicast_auto_skip_frame", "reicast_frame_skipping", "reicast_sh4clock",
                  "reicast_alpha_sorting", "reicast_emulate_framebuffer", "reicast_delay_frame_swapping", "reicast_gdrom_fast_loading",
                  "reicast_internal_resolution"),
    "PS2": ("renderer", "pcsx2_ee_cycle_rate", "pcsx2_ee_cycle_skip", "pcsx2_mtvu", "pcsx2_enable_hw_hacks", "pcsx2_half_pixel_offset",
            "pcsx2_round_sprite", "pcsx2_blending_accuracy", "pcsx2_fastboot", "pcsx2_fastcdvd", "pcsx2_upscale_multiplier",
            "pcsx2_analog_mode1", "pcsx2_analog_mode2"),
    "GAMECUBE": ("renderer", "dolphin_main_cpu_thread", "dolphin_cpu_clock_rate", "dolphin_skip_dupe_frames", "dolphin_sync_gpu",
                 "dolphin_cpu_core", "dolphin_shader_compilation_mode", "dolphin_efb_access_enable", "dolphin_fast_disc_speed",
                 "dolphin_efb_scale"),
}
# VALUES CHANGE HERE (core_options.py: the Renderer row's choices for each console, the first being the default (owner 2026-12-02, "proceed with recommended": DirectX 11 first); "DirectX 11" is shown on Windows only; "Software" draws on the CPU through the core option given)
GAME_CORE_RENDERERS = {
    "DREAMCAST": ("DirectX 11", "OpenGL"),
    "PSP": ("DirectX 11", "OpenGL"),
    "PS2": ("DirectX 11", "OpenGL", "Software"),
    "GAMECUBE": ("DirectX 11", "OpenGL", "Software"),
}
# VALUES CHANGE HERE (core_options.py, owner 2026-12-03, "should I auto-pick Internal Resolution? sure", then "fix the other game consoles that need it ... core options needed": the Core Options choices made for this PC while the owner has not picked them: per console, a list of (the option, its value for each (graphics card kind, age class from BOOT_SCAN_GPU_YEAR_CLASS) the games draw with ("dedicated" when the card has at least GPU_DEDICATED_VRAM_FLOOR_BYTES of its own memory, else "onboard"), the value for any other card, for CPU Only and for the Software renderer); a value written as a tuple is several spellings of one choice (cores of different builds name it differently), the first the core declares is used; owner 2026-12-04, "i cant rotate my camera with the right joystick": the PS2 pads start in analog mode (pcsx2_analog_modeN, "Start in Analog Mode"; off, a pad starts digital and the core sends the game no stick at all until the game or the ANALOG button turns analog on; a game that locks the pad's mode is not changed))
GAME_CORE_AUTO_OPTIONS = {
    "PS2": (("pcsx2_upscale_multiplier", {("dedicated", "C"): "2x"}, "1x (Native)"),
            ("pcsx2_analog_mode1", {}, "enabled"),
            ("pcsx2_analog_mode2", {}, "enabled")),
    "GAMECUBE": (("dolphin_efb_scale", {("dedicated", "C"): "2"}, "1"),
                 ("dolphin_shader_compilation_mode", {("dedicated", "C"): "2"}, "0")),
    "DREAMCAST": (("reicast_internal_resolution", {("dedicated", "C"): ("2x", "1280x960")}, ("1x", "640x480")),),
    "N64": (("mupen64plus-43screensize", {("dedicated", "C"): "1280x960"}, "640x480"),),
    "PSX": (("beetle_psx_hw_internal_resolution", {("dedicated", "C"): "2x"}, "1x(native)"),
            ("swanstation_GPU_ResolutionScale", {("dedicated", "C"): "2"}, "1")),
    "PSP": (("ppsspp_internal_resolution", {("dedicated", "C"): "960x544"}, "480x272"),),
}
# VALUES CHANGE HERE (core_options.py, owner 2026-12-04: a choice a core offers that the page leaves out, by option: the app gives a core no Vulkan and no DirectX 12 to draw with, so picking one would show no picture)
GAME_CORE_HIDDEN_VALUES = {
    "mupen64plus-rdp-plugin": ("parallel",),
    "parallel-n64-gfxplugin": ("parallel",),
    "beetle_psx_hw_renderer": ("hardware_vk",),
    "swanstation_GPU_Renderer": ("Vulkan", "D3D12"),
}
GAME_CORE_RENDERER_OPTION = {
    "PS2": ("pcsx2_renderer", "Auto", "Software (SW)"),
    "GAMECUBE": ("dolphin_renderer", "Hardware", "Software"),
}
# VALUES CHANGE HERE (core_options.py and game_deck.py, owner 2026-12-24: "add any options that help make the image look better for consoles/handhelds for when they are stretched to fit or forced 4:3 so it dont end up fuzzy or hard to play bc of bad up scaling. these settings go in the list that is for the core"): the app's own rows at the end of every console's Core Options page, {key: (label, choices, first is the start value)}; Picture Scaling "Sharp" draws every game pixel as a block of the screen's pixels (some a pixel wider than others when the picture is stretched), "Sharp Smooth" makes the picture the biggest whole number of times its size with sharp blocks and then smooths only the last step, so every pixel is the same size and the edges stay crisp)
GAME_PICTURE_OPTIONS = {
    "picture_scaling": ("Picture Scaling", ("Sharp", "Sharp Smooth")),
}
# VALUES CHANGE HERE (main script, Core Options page: how long, in ms, the list of a core's options is kept before it is looked up again while the page is drawn)
CORE_OPTS_RECHECK_MS = 1000
# VALUES CHANGE HERE (game_deck.py, Core Options page, owner 2026-12-04: the most option rows shown at once; more scroll with the highlighted row)
CORE_OPTS_VISIBLE_ROWS = 12

# VALUES CHANGE HERE (the Media Organizer's Scan: tools/convert.probe and tools/tidy.plan, owner 2026-12-11 "tried to convert files but it stalled out trying to scan the files": the longest one file's read may take before it is taken as not known; how many files are read at once; how often, in files, the Scan writes how far it is to logs/media_organizer.log)
ORGANIZER_PROBE_TIMEOUT_S = 60
ORGANIZER_PROBE_WORKERS = 4
ORGANIZER_SCAN_LOG_EVERY = 100
# VALUES CHANGE HERE (the Media Organizer's file walk, tools/organize.py all_files: a file changed this many seconds ago or less is taken as still being copied or saved and left out; the Scan's note says how many)
ORGANIZER_NEW_FILE_WAIT_S = 120

# VALUES CHANGE HERE (game_deck.py, the ROM list's Grid (its covers, SHOW ROM IMAGES on), owner 2026-12-10 "we are going to need a grid choice": the columns its moves use before the grid is first drawn (after that, the columns drawn); the space between cells as a share of the page width; the ROM, DVD and CD covers' grid from and to these shares of the page width, owner 2026-12-12 "remove 2 on the left side ... one on the right side ... then center the arrows": the middle of the page, so the grid and its arrows are centred)
GAME_GRID_COLUMNS = 5
GAME_GRID_GAP_SHARE = 0.02
GAME_GRID_LEFT_SHARE = 0.26
GAME_GRID_RIGHT_SHARE = 0.74
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-12 "make the first spot in the cover art for dvd and music this arrow with a background that matches your theme choice for border color but a lighter color so you dont lose the highlight ... make the folder ones work the same way but use the blue folder icon. it should put the text under the folder": the back arrow's picture in assets/images/controls and its width as a share of its card; the folder picture's width as a share of its card)
GAME_COVER_BACK_ARROW_FILE = "Glossy_Chrome_Back_Arrow.png"
GAME_COVER_BACK_ARROW_SHARE = 0.7
GAME_COVER_FOLDER_ICON_SHARE = 0.5
# VALUES CHANGE HERE (Games DVD/CD folder cards: the space kept above the name, as a share of the card's height)
GAME_COVER_FOLDER_EDGE_SHARE = 0.08
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-20 "change the dvd/cd file explorer folder and back button on channel 03 from a shared theme color to a dark grey" ... "and add the folder symbol below the names on folders": the back and folder cards' dark grey, and the colour of a folder's name on it)
COLOR_GAME_COVER_NAV_CARD = (52, 52, 58)
COLOR_GAME_COVER_NAV_CARD_TEXT = (235, 235, 240)
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-11 "the grids will have rows depending on the size of the cover art. bigger art gets less rows/columns but it all fits the same space", "adjust for screen resolution too. should decide how many you can see or their size based on canvas area": a cover's height the grid aims at, as a share of the grid's height; the smallest and largest that height may be in pixels on this screen (a small window still shows readable covers, a big screen shows more of them); how many covers must have loaded before the grid lays them out at their own shape; the shape (width to height) used until then for the DVD and CD pickers, every other console using GAME_ROM_CARD_WIDTH_RATIO)
GAME_GRID_CELL_HEIGHT_SHARE = 0.42
GAME_GRID_CELL_MIN_PX = 110
GAME_GRID_CELL_MAX_PX = 400
GAME_GRID_SHAPE_LEARN_COVERS = 3
GAME_GRID_COVER_SHAPES = {"DVD": 0.70, "CD": 1.0}

# VALUES CHANGE HERE (game_deck.py, the ROM list as covers, owner 2026-12-03: a card's width to its height (box art is upright) until the list's own covers have loaded; the smallest letters a name on a card is written in; the most lines a game's name takes on a card with no cover; how many fitted covers are kept)
GAME_ROM_CARD_WIDTH_RATIO = 0.72
GAME_ROM_CARD_NAME_LINES = 4
# VALUES CHANGE HERE (owner 2026-12-25 "the missing image, video/game text in the channel 03 picker page, can be updated": a card name is never under the 17 px menu minimum; was 10)
GAME_ROM_CARD_NAME_MIN_PX = MENU_MIN_FONT_PX
GAME_ROM_COVER_CACHE_MAX = 120
# VALUES CHANGE HERE (game_deck.py: the plain card a game with no cover shows its name on)
COLOR_GAME_ROM_CARD = (34, 40, 58)

# VALUES CHANGE HERE (libretro_core.py, owner 2026-12-03: how many of a core's own information lines are written each game; its warnings and errors are always written)
CORE_LOG_INFO_MAX = 300
# VALUES CHANGE HERE (libretro_core.py, owner 2026-12-03, send_logs19: how many seconds a graphics-card core may run with no picture read before the log says what it handed over)
GAME_GPU_NO_PICTURE_SECONDS = 10.0
# VALUES CHANGE HERE (libretro_core.py, owner 2026-12-03, send_logs21: how many seconds a core drawing with DirectX 11 may run without handing over a single frame before the game is started again on OpenGL)
GAME_GPU_D3D11_GIVE_UP_SECONDS = 3.0
# VALUES CHANGE HERE (libretro_core.py, owner 2026-12-03, send_logs26: the file in a console's core system folder that lists the cores that drew nothing on DirectX 11, so their later games start on OpenGL; delete it to try DirectX 11 again)
GAME_GPU_GAVE_UP_FILE = "retro_tv_renderer.json"
# VALUES CHANGE HERE (libretro_d3d11.py and libretro_gl.py, owner 2026-12-03, "fine do recommended", OpenGL added "fix the other game consoles that need it": True shows a graphics-card game's picture (DirectX 11 or OpenGL) one game frame late (about 17 ms) so the app reads a picture the graphics card has already finished and never waits for it; False reads the newest picture and waits for the card to finish it)
GAME_GPU_READ_ONE_FRAME_LATE = True
# VALUES CHANGE HERE (libretro_gl.py, Wine test 2026-12-18: the most error flags a core left that are read away before the picture is read; OpenGL keeps one per kind of error, so a handful clears them all)
GAME_GPU_GL_ERRORS_CLEARED_MAX = 16
# VALUES CHANGE HERE (game_deck.py, owner 2026-12-03, "fix the other game consoles that need it": a trigger pulled no further than this (0 to 255, XInput's own suggested deadzone is 30) sends no pressure to the core, so a trigger at rest never half-presses a button)
GAME_ANALOG_TRIGGER_DEADZONE = 30
# VALUES CHANGE HERE (libretro_core.py, owner 2026-12-04, "fix all controllers to work as they should": the pad types a core offers that are taken over its plain pad, by the core's own name for them, case ignored; "DualShock" gives the PSX cores the pad with both sticks and L3 and R3)
GAME_PORT_DEVICE_NAMES = ("DualShock",)
# VALUES CHANGE HERE (retro_tv_emulator.py, owner 2026-12-03, send_logs22: how many seconds after a song starts the song player checks once that it can be heard; a line is written only when it cannot)
MUSIC_SOUND_CHECK_SECONDS = 3.0
# VALUES CHANGE HERE (retro_tv_emulator.py _caption_heat_loop, owner 2026-12-19 "if the organizer is running, captions maxes out at 50% giving room to the other scan": seconds between looks at the PC's hottest temperature; the heat the caption models keep under; their least share of the PC (percent, so they never stop); their highest share while the Media Organizer works)
CAPTION_HEAT_CHECK_SECONDS = 10.0
CAPTION_HEAT_FLOOR_PERCENT = 20
CAPTION_CAP_WITH_ORGANIZER_PERCENT = 50
# VALUES CHANGE HERE (retro_tv_emulator.py _caption_heat_loop, owner 2026-12-19 "its suppose to respect other programs running like firefox": percent of the PC kept free beside what the other programs use, so they have room to grow)
CAPTION_ROOM_FOR_OTHERS_PERCENT = 10
# VALUES CHANGE HERE (retro_tv_emulator.py, owner 2026-12-19 "if there is no music yet, there should not be a visualizer yet": the longest a music channel tuned to keeps its transition up waiting for its song to be heard, before the visualizer shows without it)
VISUALIZER_SONG_WAIT_MAX_S = 15.0
# VALUES CHANGE HERE (libretro_core.py, owner 2026-12-03, send_logs23: how many seconds after a game core is unloaded the app's threads and CPU are written once)
GAME_END_CHECK_SECONDS = 5.0


# ============================================================================
# SECTION: Media Organizer values
# ============================================================================
# VALUES CHANGE HERE (Media Organizer, convert.py: stall seconds)
ORGANIZER_CONVERT_STALL_SECONDS = 150
# VALUES CHANGE HERE (Media Organizer, convert.py, owner 2026-12-31 "ive converted these same 110 leftover files that for some reason never stick": the most seconds of picture a damaged file may have lost for the copy made around its bad spots to replace it; with more gone the original stays and its Note says what is missing)
ORGANIZER_REPAIR_MAX_LOST_SECONDS = 60
# VALUES CHANGE HERE (Media Organizer, convert.py: a picture that stands still longer than this many seconds in such a copy is a bad spot)
ORGANIZER_REPAIR_GAP_SECONDS = 1.0
# VALUES CHANGE HERE (Media Organizer, gpu.py: recheck days)
ORGANIZER_GPU_RECHECK_DAYS = 30
# VALUES CHANGE HERE (Media Organizer, lanes.py: seconds a lane must run steadily before one more film is tried)
ORGANIZER_LANES_TRY_AFTER = 20.0
# VALUES CHANGE HERE (Media Organizer, lanes.py: seconds after adding one before its total speed is compared)
ORGANIZER_LANES_JUDGE_AFTER = 25.0
# VALUES CHANGE HERE (Media Organizer, lanes.py: share of the whole processor converting may keep busy (always on))
ORGANIZER_LANES_MAX_LOAD = 0.87
# VALUES CHANGE HERE (Media Organizer, lanes.py: seconds above the processor cap before one film fewer runs)
ORGANIZER_LANES_LOAD_TOO_LONG = 20.0
# VALUES CHANGE HERE (Media Organizer, lanes.py: seconds between each film fewer while it stays over the cap)
ORGANIZER_LANES_LOAD_STEP = 15.0
# VALUES CHANGE HERE (Media Organizer, lanes.py: seconds the computer must stay calm before more than one film runs again (stops start/stop flapping))
ORGANIZER_LANES_CALM_FOR = 20.0
# VALUES CHANGE HERE (Media Organizer, lanes.py: seconds of real progress a film's speed is measured over)
ORGANIZER_LANES_RATE_WINDOW = 12.0
# VALUES CHANGE HERE (Media Organizer, lanes.py: seconds a film must have been running before its speed is trusted)
ORGANIZER_LANES_MIN_AGE = 12.0
# VALUES CHANGE HERE (Media Organizer, lanes.py: the extra film has to add at least this much to the lane's total speed)
ORGANIZER_LANES_GAIN = 1.12
# VALUES CHANGE HERE (Media Organizer, lanes.py: with this many films still waiting, the processor lane helps with any film (the smallest first))
ORGANIZER_LANES_DEEP_QUEUE = 8
# VALUES CHANGE HERE (Media Organizer, lanes.py: the processor only takes pictures this small (or smaller))
ORGANIZER_LANES_EASY_HEIGHT = 480
# VALUES CHANGE HERE (Media Organizer, scrapers.py: timeout)
ORGANIZER_SCRAPERS_TIMEOUT = 20
# WARNING: owner 2026-12-21 ("i guess add in what we are missing"): ScreenScraper's developer sheet asks programs to keep to the daily quota and thread limit; one lookup at a time, this far apart, keeps well under any account's limits.
# VALUES CHANGE HERE (Media Organizer, screenscraper.py: the time limit of one lookup in seconds, the least seconds between two lookups, the wait before one retry when ScreenScraper says it is busy (too many threads), and how many days a game ScreenScraper did not know waits before it is asked about again)
ORGANIZER_SCREENSCRAPER_TIMEOUT_S = 30
ORGANIZER_SCREENSCRAPER_GAP_S = 1.2
ORGANIZER_SCREENSCRAPER_BUSY_WAIT_S = 5.0
ORGANIZER_SCREENSCRAPER_NOT_FOUND_DAYS = 30
# VALUES CHANGE HERE (Media Organizer, scrapers.py: mb gap seconds)
ORGANIZER_SCRAPERS_MB_GAP_SECONDS = 1.1
# VALUES CHANGE HERE (Media Organizer, scrapers.py: choices max)
ORGANIZER_SCRAPERS_CHOICES_MAX = 10
# VALUES CHANGE HERE (Media Organizer, title_index.py: min votes)
ORGANIZER_TITLE_INDEX_MIN_VOTES = 20
# VALUES CHANGE HERE (Media Organizer, title_index.py: straight-to-video films (Bambi II, Cinderella II, Recess: All Growed Down…), without the music videos)
ORGANIZER_TITLE_INDEX_MIN_VOTES_VIDEO = 200
# VALUES CHANGE HERE (organizer_menu.py, the Organizer menu on the Main Menu panel's 1036 x 680 design canvas: title text, tab and button heights, small button height, text sizes, list row height, scroll bar width, a divider's grab width, rows a mouse wheel step moves, the gap between parts, and the most seconds between the two clicks of a double click)
ORGANIZER_MENU_TITLE_PX = 30
ORGANIZER_MENU_TAB_H = 34
ORGANIZER_MENU_BUTTON_H = 30
# VALUES CHANGE HERE (owner 2026-12-25: small Organizer buttons are 26 px tall so the 17 px text does not touch their edges; was 22)
ORGANIZER_MENU_SMALL_BUTTON_H = 26
# VALUES CHANGE HERE (owner 2026-12-25 "do the text for the organizer and scrapper tabs": the Organizer's text is never under the 17 px menu minimum; were 15 and 13)
ORGANIZER_MENU_FONT_PX = MENU_MIN_FONT_PX
ORGANIZER_MENU_SMALL_FONT_PX = MENU_MIN_FONT_PX
# VALUES CHANGE HERE (organizer_menu.py text boxes, owner 2026-12-18 "i cant hold down the arrow and it move steady": seconds Left, Right, Backspace or Delete is held before it repeats, and seconds between repeats)
ORGANIZER_TEXT_REPEAT_DELAY_S = 0.4
ORGANIZER_TEXT_REPEAT_EVERY_S = 0.035
# VALUES CHANGE HERE (organizer_menu.py load bar, owner 2026-12-19 "its suppose to be a block that goes back and forth from end to end": the block's share of the bar, and the seconds it takes to go end to end and back; the same as the app's File Explorer busy bar)
ORGANIZER_LOAD_BLOCK_FRAC = 0.33
ORGANIZER_LOAD_BLOCK_PERIOD_S = 1.1
# VALUES CHANGE HERE (organizer_menu.py folder trees, owner 2026-12-19 "add the right arrows to the explorer": the size of the chrome open and closed arrow on a folder row)
ORGANIZER_TREE_ARROW_PX = 12
# VALUES CHANGE HERE (organizer_menu.py scroll bars, owner 2026-12-19 "make these match our button color and use these": each arrow's height against the bar's width (the pictures are 128 x 98), and the rounded end kept unstretched on the track and thumb against the width)
ORGANIZER_SCROLL_ARROW_OF_WIDTH = 0.77
ORGANIZER_SCROLL_CAP_OF_WIDTH = 0.3
# VALUES CHANGE HERE (organizer_menu.py scroll bars, owner 2026-12-19 "inside the border lines": pixels between the bar's border line and its pictures)
ORGANIZER_SCROLL_INSET_PX = 2
ORGANIZER_MENU_HEADING_FONT_PX = 17
ORGANIZER_MENU_ROW_PX = 26
ORGANIZER_MENU_SCROLL_W = 18
ORGANIZER_MENU_GRIP_PX = 10
ORGANIZER_MENU_WHEEL_ROWS = 3
ORGANIZER_MENU_GAP = 10
ORGANIZER_MENU_DOUBLE_CLICK_S = 0.4
# VALUES CHANGE HERE (the Organizer's sub menus: the height in pixels of a picture shown above a sub menu's text, such as TMDB's logo in its ABOUT sheet)
ORGANIZER_MENU_SHEET_PICTURE_PX = 90
# VALUES CHANGE HERE (organizer_scrapers.py: a cover thumbnail's size, the most covers shown, the list's starting width and its narrowest and widest when dragged, the widest share of the viewer the big picture takes, seconds between looks at the list while work runs, a folder level's indent, a row picture's size, seconds per step of the buffer wheel)
ORGANIZER_SCRAPERS_THUMB_PX = 92
ORGANIZER_SCRAPERS_THUMBS_MAX = 600
ORGANIZER_SCRAPERS_LIST_PX = 330
ORGANIZER_SCRAPERS_LIST_MIN_PX = 180
ORGANIZER_SCRAPERS_LIST_MAX_PX = 640
ORGANIZER_SCRAPERS_BIG_SHARE = 0.40
# VALUES CHANGE HERE (Organizer scrapers: the right side picture area's width for its height, the same on Games, Videos and Music)
ORGANIZER_SCRAPERS_BIG_SHAPE = 0.72
ORGANIZER_SCRAPERS_LOOK_AGAIN_S = 3.0
ORGANIZER_SCRAPERS_INDENT_PX = 16
ORGANIZER_SCRAPERS_ROW_ICON_PX = 16
ORGANIZER_SCRAPERS_WHEEL_STEP_S = 0.08
# VALUES CHANGE HERE (organizer_organize.py: the Name column's starting width, the narrowest a column is dragged, seconds before the changes are written down after one, seconds between looks at a running Start, pixels a row is dragged before it moves, the Name Changes box's least width, a folder level's indent, a row picture's size, pixels either side of a column divider that grab it)
ORGANIZER_ORGANIZE_NAME_W = 250
ORGANIZER_ORGANIZE_COL_MIN_W = 40
ORGANIZER_ORGANIZE_DRAFT_SAVE_S = 0.8
ORGANIZER_ORGANIZE_PROGRESS_LOOK_S = 1.0
ORGANIZER_ORGANIZE_DRAG_START_PX = 6
# VALUES CHANGE HERE (the Organize page: how often it looks whether the tray is carrying out an Organize run, which greys START)
ORGANIZER_ORGANIZE_TRAY_LOOK_S = 2.0
# WARNING: owner 2026-12-22 ("the load bars in the organizer file explorer should not shrink with the column adjustment, it should disappear when covered like the way a file explorer works").
# VALUES CHANGE HERE (Media Organizer, Organize page: the width in pixels of the load bar in a file's row; a narrower column covers it instead of shrinking it)
ORGANIZER_ORGANIZE_ROW_BAR_PX = 90
ORGANIZER_ORGANIZE_EDITOR_MIN_W = 300
ORGANIZER_ORGANIZE_INDENT_PX = 16
ORGANIZER_ORGANIZE_ROW_ICON_PX = 16
ORGANIZER_ORGANIZE_DIVIDER_GRAB_PX = 5
# VALUES CHANGE HERE (server_service.py: seconds between the tray's looks for an Organize run a close cut off, while the program is not open)
ORGANIZER_CARRY_ON_CHECK_SECONDS = 30.0
# VALUES CHANGE HERE (organizer/engine.py, owner 2026-12-20: "i used refresh and the load bar did not go away": how often a run the tray carried on looks whether REFRESH took its list away, and stops when it did)
ORGANIZER_CARRY_ON_STOP_LOOK_S = 1.0
# VALUES CHANGE HERE (organizer_window.py, owner 2026-12-18: the tray's Organizer window: its design size (the window starts at it and its drawing is scaled to the window), frames a second, seconds between looks for the tray's ask to come forward, seconds between looks whether its work is done after it closes)
ORGANIZER_WINDOW_DESIGN_W = 1280
ORGANIZER_WINDOW_DESIGN_H = 720
ORGANIZER_WINDOW_FPS = 30
# VALUES CHANGE HERE (organizer_window.py, live test 2026-12-19: the window drew 30 frames a second all the time and used more of the PC than the conversion it showed; after this many seconds with no key or mouse it draws this many frames a second)
ORGANIZER_WINDOW_IDLE_AFTER_S = 3.0
ORGANIZER_WINDOW_IDLE_FPS = 8
# VALUES CHANGE HERE (organizer_window.py, owner 2026-12-20: "its a lot of info and needs to not have to try and load every time i change a page or open the organizer that technically already open just in the background": closed while the tray runs, the window is hidden and kept, its lists and pictures held; how often it looks, hidden, whether it is asked to come back, and whether the tray still runs (it ends when the tray does))
ORGANIZER_WINDOW_HIDDEN_LOOK_S = 0.25
ORGANIZER_WINDOW_TRAY_LOOK_S = 10.0
ORGANIZER_WINDOW_WARM_AFTER_S = 3.0
# VALUES CHANGE HERE (organizer_scrapers.py, owner 2026-12-20: "load the basics and fill it as it loads so you start getting a list and image while it loads": how many items' cover states are read before the list shows them, and how many pictures are made small before the grid shows them)
ORGANIZER_SCRAPERS_LIST_PIECE = 200
ORGANIZER_SCRAPERS_PICTURES_PIECE = 24
# VALUES CHANGE HERE (organizer_scrapers.py, owner 2026-12-20 "bigger gap above top image so it dont hug the top, and if there are images lower then that you should see them cut off and scroll down to see them ... actually scroll": the space above the covers' first row and under their last, how far one step of the scroll bar's arrows moves the covers, and how many steps one turn of the mouse wheel moves)
ORGANIZER_SCRAPERS_GRID_TOP_PAD_PX = 18
ORGANIZER_SCRAPERS_GRID_STEP_PX = 20
ORGANIZER_SCRAPERS_GRID_WHEEL_STEPS = 3
# VALUES CHANGE HERE (organizer_menu.py, owner 2026-12-20: "cache existing known game, video, music images ... and hang on to them": how many pictures, made to their box's size, the Organizer keeps in memory; a cover made small is about 34 KB, so 6000 is about 200 MB)
ORGANIZER_PICTURES_KEPT = 6000
ORGANIZER_WINDOW_RAISE_LOOK_S = 1.0
# VALUES CHANGE HERE (organizer_window.py and organizer_explorer.py, owner 2026-12-18 "the file explorer that opens in the organizer should be the same file explorer we use in the app": the window's File Explorer fills the window but for this many pixels of the Organizer round its edge; READING FOLDER... shows only for a folder that takes longer than these seconds to read, as the program's explorer)
ORGANIZER_WINDOW_EXPLORER_MARGIN_PX = 12
ORGANIZER_EXPLORER_READING_SHOWN_AFTER_S = 0.15
# VALUES CHANGE HERE (main script, owner 2026-12-14 "make our mouse pointer and its double arrow divider drag icon, smaller by 20%": the double arrow's height in pixels while the pointer is on a column divider, was 32)
MOUSE_DIVIDER_CURSOR_PX = 26

# VALUES CHANGE HERE (timeline.py, owner 2026-12-24: "all in one coherent log/debugging system that is light and does not bog down the program, or spam errors. pipelining it together so we are not running the same tests twice, or unnecessary tests, or miss whats happening along the way in the logs"): the size of logs/app/timeline.txt and logs/server/timeline.txt before it becomes timeline1.txt; how long the same line is counted instead of written again; how many lines may wait for the writer; and the log tags copied into the timeline besides every warning and error)
TIMELINE_MAX_BYTES = 4 * 1024 * 1024
TIMELINE_REPEAT_SECONDS = 60.0
TIMELINE_QUEUE_MAX = 20000
TIMELINE_MIRROR_TAGS = ("[BOOT TUNE]", "[BOOT CHANNEL]", "[GUIDE OPEN]", "[GUIDE EXIT]", "[UPDATE]", "[CH03 MUSIC]", "[STATIC SOUND]",
                        "[ORGANIZER THROTTLE]", "[HELPER CPU CAP]", "[HEALTH VITALS]", "[HEALTH STALL]", "[HEALTH STUCK]", "[GOVERNOR] mode",
                        "[CAPTION SCAN]", "[BURNED-IN SCAN]", "[SERVER SERVICE]", "[SERVER LIVE REMUX]", "[LIVE REMUX]", "[SEND LOGS]",
                        "[SURF]", "[CLOCK SWITCH]", "[KEEP ON TIME]", "[LOUDNESS PROBE]", "[AUDIO FOLLOW]", "[SETTINGS]", "[MENU BUILD]")
# VALUES CHANGE HERE (server_sync.py, owner 2026-12-24 ("clean up all old heavy debugging you find"; send_logs86 held 976 "connection ended before its hello was read" lines in seven hours): how long the same connection line is counted instead of written again)
SERVER_SYNC_REPEAT_LOG_SECONDS = 60.0

# VALUES CHANGE HERE (timeline.RepeatFoldingHandler, owner 2026-12-24 README 522su point 3: "stop the lack of information"): how long a log line with exactly the same text is counted instead of written again in app_log.txt and server_service.log (the count is written when that time is up), and how many different lines are held for counting at once)
LOG_REPEAT_SECONDS = 60.0
LOG_REPEAT_LINES_MAX = 2000

# VALUES CHANGE HERE (media_library._start_library_tally, owner 2026-12-24 README 522su point 4): how often each process writes the [LIBRARY TALLY] line (how many files each check has done and how many it could not); the first comes a minute after the library opens)
LIBRARY_TALLY_SECONDS = 3600.0

# VALUES CHANGE HERE (retro_tv_emulator._check_players_belong, owner 2026-12-24: "stops all its video, audio on exit"): how long after a tune the once-a-second check waits before a player that does not belong to the channel on air is stopped and named in a [PLAYER LEAK] line)
PLAYER_CHECK_SETTLE_MS = 3000

# VALUES CHANGE HERE (server_sync.ScheduleBroadcaster._watch_steps, owner 2026-12-24, send_logs86 and 88): how long one step of the server's schedule link loop may run before a [SERVER LINK STEP] warning names it and where it waits (a User's link ends after CLIENT_READ_TIMEOUT_S with no message)
SERVER_LINK_STEP_WARN_SECONDS = 10.0

# VALUES CHANGE HERE (server_tray, owner 2026-12-25: "it should show the loading as it loads if the tray is open"): how often the tray's open menu reads its load bars again and is drawn again when one moved)
TRAY_MENU_REFRESH_MS = 1000

# VALUES CHANGE HERE (media.caption_repeat_trim, owner 2026-12-25 send_logs92: "multiple examples of the first line, repeating as the beginning of the second line"): how many of a caption's first words must repeat the last words of the caption just before it before they are taken off (one word alone, as "No. No.", is speech said twice)
CAPTION_REPEAT_MIN_WORDS = 2
# VALUES CHANGE HERE (media.caption_repeat_trim): how far apart in seconds two captions may be for the later one's first words to count as a repeat of the earlier one's last words
CAPTION_REPEAT_MAX_GAP_SEC = 1.5
# VALUES CHANGE HERE (owner 2026-12-26: "captions are still repeating ... hes not going to hurt you, / hes not going to hurt you, hes harmless": seconds after a caption ends within which a caption that starts with that whole caption has those words taken off; a shorter overlap of words keeps CAPTION_REPEAT_MAX_GAP_SEC)
CAPTION_REPEAT_WHOLE_MAX_GAP_SEC = 10.0

# VALUES CHANGE HERE (server_sync._send_message, owner 2026-12-25 send_logs93: "did you ever figure out why it was disconnecting so much"): the slowest pace in bytes a second a computer on the schedule link may take a message at before the link is dropped; a message bigger than the link's own time limit allows at this pace gets the time it needs (a 1 MB piece of an index copy over Wi-Fi had 2 s and the User was dropped at 03:47:57)
LINK_SEND_MIN_BYTES_PER_S = 262144
# VALUES CHANGE HERE (server_sync._send_message, owner 2026-12-31 send_logs124 and 125: 15 dropped links in a day, each after a message of any size had 2 s on a Wi-Fi link that pauses for longer): the least seconds any message gets before the link is dropped
LINK_SEND_MIN_SECONDS = 8.0

# VALUES CHANGE HERE (retro_tv_emulator._channel_lock_idle_move, owner 2026-12-25: "check this gap for burn in protection and the new password protection ... if you pause on that station and walk away, it jumps to the next channel if you go inactive after 60 secs of no activity"): seconds a locked channel's PIN box may stay up with no key, button or mouse before the TV moves on to the next channel
CHANNEL_LOCK_IDLE_SECONDS = 60

# VALUES CHANGE HERE (replace_when_free, owner 2026-12-25 send_logs95 and 96: "logs just for you to look for errors, warnings, failures"): how many times a small state file being read by another program at that moment is tried again, and how long to wait between tries, before its write is given up (Windows refuses to replace a file another program has open: watching_now.json, organizer_state.json, server_heartbeat.txt, tray_progress.json)
FILE_REPLACE_TRIES = 5
FILE_REPLACE_WAIT_S = 0.05


def replace_when_free(source, target):
    """os.replace(source, target), tried again FILE_REPLACE_TRIES times FILE_REPLACE_WAIT_S apart while Windows refuses it because another program has target open for a moment; the last refusal is raised."""
    import time as _time
    for attempt in range(max(1, int(FILE_REPLACE_TRIES))):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt + 1 >= max(1, int(FILE_REPLACE_TRIES)):
                raise
            _time.sleep(float(FILE_REPLACE_WAIT_S))


# ============================================================================
# SECTION: Waits and time limits (WAIT_*)
# ============================================================================
# VALUES CHANGE HERE (retro_tv_emulator.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_MAIN_MODULE_MS = 100
WAIT_MAIN_MODULE_MS_2 = 50
WAIT_MAIN_PROBE_AND_PATCH_DURATIONS_MS = 300
WAIT_MAIN_MUSIC_PRECACHE_WORKER_MS = 1000
WAIT_MAIN_PROBE_UPCOMING_MEDIA_MS = 1000
WAIT_MAIN_CAPTION_PRECACHE_WORKER_MS = 1000
WAIT_MAIN_WAIT_FOR_OLD_APP_TO_CLOSE_SLEEP = 0.2
WAIT_MAIN_PENDING_STORE_WORKER_WAIT = 1.0
WAIT_MAIN_WAIT_WHILE_WARM_LOOPS_REST_WAIT = 1.0
WAIT_MAIN_PREWARM_BOOT_CHANNEL_READY_WAIT = 0.1
WAIT_MAIN_PREWARM_OTHER_CHANNELS_NOW_PLAYING_SLEEP = 0.05
WAIT_MAIN_BOOT_CAPACITY_RUN_SLEEP = 0.05
WAIT_MAIN_BOOT_CAPACITY_RUN_TIMEOUT = 10.0
WAIT_MAIN_CAPTION_SPEED_LOOP_WAIT = 1.0
WAIT_MAIN_SCAN_CAPACITY_LOOP_WAIT = 1.0
WAIT_MAIN_COPY_LOGS_WHILE_PAUSED_WAIT = 0.5
WAIT_MAIN_TIDY_LOGS_FOLDER_WAIT = 60.0
WAIT_MAIN_BACKGROUND_SUBSYSTEM_WORKER_WAIT = 0.1
WAIT_MAIN_NEW_CHANNEL_FIRST_SHOW_WORKER_WAIT = 1.0
WAIT_MAIN_COVER_END_SLEEP = 0.01
WAIT_MAIN_SCREEN_ASK_LOOP_WAIT = 1.0
WAIT_MAIN_SERVER_ROWS_PLACE_LOOP_WAIT = 5.0
WAIT_MAIN_WATCHDOG_HOLD_MUTE_DURING_BUFFERING_SLEEP = 0.1
WAIT_MAIN_PLAYBACK_WATCH_LOOP_WAIT = 0.5
WAIT_MAIN_BACKGROUND_WATCHDOG_SCHEDULER_WAIT = 1.0
WAIT_MAIN_ACQUIRE_SINGLE_INSTANCE_SLEEP = 0.2
WAIT_MAIN_WATCH_SLEEP = 0.75
WAIT_MAIN_PENDING_PROBE_WORKER_WAIT = 1.0
WAIT_MAIN_WORKER_TIMEOUT = 1.0
WAIT_MAIN_PROBE_UPCOMING_MEDIA_WAIT_2 = 0.25
WAIT_MAIN_BOOT_SERVER_CHECK_SLEEP = 0.1
WAIT_MAIN_WAKE_MEDIA_DRIVES_WAIT = 0.05
WAIT_MAIN_PREWARM_BOOT_CHANNEL_PATHS_SLEEP = 0.05
WAIT_MAIN_SAVED_CAPTIONS_LOOP_TIMEOUT = 1.0
WAIT_MAIN_GUIDE_TABLE_WORKER_WAIT = 0.5
WAIT_MAIN_VLC_LOG_WRITER_LOOP_WAIT = 30.0
WAIT_MAIN_LAND_AFTER_OPEN_SLEEP = 0.02
WAIT_MAIN_ONE_SLEEP = 0.05
WAIT_MAIN_SERVER_LINK_TEST_TIMEOUT = 10.0
WAIT_MAIN_PROBE_AND_PATCH_DURATIONS_SLEEP = 0.05
WAIT_MAIN_PRIME_MISSING_DURATIONS_SLEEP = 0.5
WAIT_MAIN_PROBE_UPCOMING_MEDIA_WAIT_3 = 0.25
WAIT_MAIN_BOOT_READY_STREAMED_CHANNEL_SLEEP = 0.1
WAIT_MAIN_WAIT_WAIT = 2.0
WAIT_MAIN_GUIDE_TABLE_WORKER_WAIT_2 = 0.25
WAIT_MAIN_VERIFY_MUTE_LANDED_SLEEP = 0.2
WAIT_MAIN_MODULE_SLEEP = 0.05
WAIT_MAIN_PROBE_AND_PATCH_DURATIONS_SLEEP_2 = 0.2
WAIT_MAIN_RUN_MIXER_SEEK_SELFTEST_TIMEOUT = 20
WAIT_MAIN_PLAYBACK_THREAD_LOOP_WAIT = 0.5
WAIT_MAIN_DUMP_DVD_TITLE_MAP_SLEEP = 0.05
WAIT_MAIN_APPLY_NATIVE_DIMS_WHEN_READY_SLEEP = 0.02
WAIT_MAIN_APPLY_DVD_NATIVE_DIMS_WHEN_READY_SLEEP = 0.02
WAIT_MAIN_APPLY_VOLUME_WHEN_READY_MS = 50
WAIT_MAIN_APPLY_SAVED_AUDIO_TRACK_WHEN_READY_MS = 50
WAIT_MAIN_SEEK_WHEN_READY_MS = 150
WAIT_MAIN_CHANGE_CHANNEL_MS = 100
WAIT_MAIN_APPLY_PREFERRED_AUDIO_TRACK_WHEN_READY_MS = 100
WAIT_MAIN_SEEK_WHEN_READY_WAIT_2 = 0.1
WAIT_MAIN_APPLY_VOLUME_WHEN_READY_MS_2 = 150
WAIT_MAIN_SEEK_WHEN_READY_WAIT_3 = 0.02
# VALUES CHANGE HERE (scripts/media/media.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_MEDIA_DRIVE_HEALTH_MONITOR_LOOP_WAIT = 0.5
WAIT_MEDIA_CAPTION_MODEL_DOWNLOAD_JOIN = 2.0
WAIT_MEDIA_START_CAPTION_MODEL_PROCESS_JOIN = 0.5
WAIT_MEDIA_CAPTION_SPEED_TEST_TIMEOUT = 60
WAIT_MEDIA_GET_MEDIA_VIDEO_DIMENSIONS_TIMEOUT = 15
WAIT_MEDIA_RUN_TIMEOUT = 15
WAIT_MEDIA_CLOSE_TIMEOUT = 5
WAIT_MEDIA_PAUSE_AFTER_FAILURES_SLEEP = 0.5
WAIT_MEDIA_PROBE_DURATION_SECONDS_FAST_TIMEOUT = 15
WAIT_MEDIA_ATOMIC_WRITE_TEXT_SLEEP = 0.05
WAIT_MEDIA_WINDOW_WAIT = 0.25
WAIT_MEDIA_GET_MEDIA_DURATION_SLEEP = 0.1
WAIT_MEDIA_GET_MEDIA_DURATION_SLEEP_2 = 0.1
WAIT_MEDIA_RUN_LOCKED_WAIT = 0.25
WAIT_MEDIA_READ_LOOP_WAIT = 0.5
WAIT_MEDIA_RUN_FFMPEG_INTERRUPTIBLE_TIMEOUT = 3.0
WAIT_MEDIA_RUN_FFMPEG_INTERRUPTIBLE_TIMEOUT_2 = 3.0
# VALUES CHANGE HERE (scripts/media/media_library.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_MEDIA_LIBRARY_KEY_WORKER_SLEEP = 0.01
WAIT_MEDIA_LIBRARY_KEY_WORKER_TIMEOUT = 30.0
WAIT_MEDIA_LIBRARY_ESTIMATE_WRITER_TIMEOUT = 30.0
# VALUES CHANGE HERE (scripts/modules/game_deck.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_GAME_DECK_FIND_7ZIP_EXE_TIMEOUT = 5
WAIT_GAME_DECK_LIST_ARCHIVE_ENTRIES_TIMEOUT = 30
WAIT_GAME_DECK_EXTRACT_ROM_FROM_ZIP_TIMEOUT = 30
# VALUES CHANGE HERE (scripts/modules/libretro_core.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_LIBRETRO_CORE_LOG_AFTER_CORE_END_SLEEP = 1.0
# VALUES CHANGE HERE (scripts/modules/organizer_organize.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_ORGANIZE_PROBER_SLEEP = 0.01
WAIT_ORGANIZER_ORGANIZE_PROBER_SLEEP_2 = 0.5
# VALUES CHANGE HERE (scripts/modules/timeline.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_TIMELINE_WRITER_TIMEOUT = 1.0
# VALUES CHANGE HERE (scripts/organizer/core/config.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_CONFIG_READ_SLEEP = 0.15
WAIT_ORGANIZER_CONFIG_READ_SLEEP_2 = 0.15
WAIT_ORGANIZER_CONFIG_READ_SLEEP_3 = 0.15
WAIT_ORGANIZER_CONFIG_SAVE_SLEEP = 0.15
# VALUES CHANGE HERE (scripts/organizer/core/speed.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_SPEED_WATCH_SLEEP = 4
# VALUES CHANGE HERE (scripts/organizer/tools/convert.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_CONVERT_RUN_TIMEOUT = 15
# VALUES CHANGE HERE (scripts/organizer/tools/gpu.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_GPU_DETECT_TIMEOUT = 20
# VALUES CHANGE HERE (scripts/organizer/tools/hardware.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_HARDWARE_ADAPTERS_TIMEOUT = 10
# VALUES CHANGE HERE (scripts/organizer/tools/lanes.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_LANES_RUN_PHASE_JOIN = 5
WAIT_ORGANIZER_LANES_RUN_PHASE_JOIN_2 = 30
# VALUES CHANGE HERE (scripts/organizer/tools/lookup.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_LOOKUP_GET_TIMEOUT = 10
WAIT_ORGANIZER_LOOKUP_GET_SLEEP = 1
WAIT_ORGANIZER_LOOKUP_GET_SLEEP_2 = 1.5
# VALUES CHANGE HERE (scripts/organizer/tools/media.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_MEDIA_WEB_JSON_TIMEOUT = 8
# VALUES CHANGE HERE (scripts/organizer/tools/retro_tv_link.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_RETRO_TV_LINK_CARRY_HUB_TIMEOUT = 30
WAIT_ORGANIZER_RETRO_TV_LINK_WATCH_SLEEP = 60
# VALUES CHANGE HERE (scripts/organizer/tools/in_use.py, owner 2026-12-30 "the organizer is suppose to be the way to remove items that are currently being use or scheduled": seconds between two looks at the files that wait until nothing has them open, the longest wait for the list when another process has it, and how often that is looked at)
WAIT_ORGANIZER_IN_USE_LOOK_S = 5
WAIT_ORGANIZER_IN_USE_CLAIM_S = 10
WAIT_ORGANIZER_IN_USE_CLAIM_LOOK_SLEEP = 0.1
# VALUES CHANGE HERE (scripts/organizer/tools/scrapers.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_SCRAPERS_WAIT_SLEEP = 0.4
WAIT_ORGANIZER_SCRAPERS_PAUSE_SLEEP = 0.02
# VALUES CHANGE HERE (scripts/organizer/tools/swap.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_SWAP_PLAYS_TO_THE_END_TIMEOUT = 300
# VALUES CHANGE HERE (scripts/organizer/tools/title_index.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_ORGANIZER_TITLE_INDEX_DB_TIMEOUT = 30
WAIT_ORGANIZER_TITLE_INDEX_DOWNLOAD_TIMEOUT = 60
# VALUES CHANGE HERE (scripts/pipeline/share_relay.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_SHARE_RELAY_HOLD_FOR_TUNE_SLEEP = 0.05
WAIT_SHARE_RELAY_FILL_WAIT = 1.0
# VALUES CHANGE HERE (scripts/server/server_discovery.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_SERVER_DISCOVERY_STOP_TIMEOUT = 2.0
# VALUES CHANGE HERE (scripts/server/server_files.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_SERVER_FILES_SHARES_FROM_POWERSHELL_TIMEOUT = 20
WAIT_SERVER_FILES_RUN_TASK_AND_WAIT_SLEEP = 0.5
WAIT_SERVER_FILES_READ_FILE_FACTS_TIMEOUT = 2.0
# VALUES CHANGE HERE (scripts/server/server_http_files.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_SERVER_HTTP_FILES_LIVE_TIMEOUT = 5
# VALUES CHANGE HERE (scripts/server/server_scanner.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_SERVER_SCANNER_TURN_WAIT = 0.5
# VALUES CHANGE HERE (scripts/server/server_service.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_SERVER_SERVICE_STOP_SERVICE_SLEEP = 0.2
WAIT_SERVER_SERVICE_STOP_SERVICE_SLEEP_2 = 0.2
WAIT_SERVER_SERVICE_STOP_SERVICE_TIMEOUT = 15
WAIT_SERVER_SERVICE_ASK_YES_NO_TIMEOUT = 600
WAIT_SERVER_SERVICE_TRAY_MESSAGE_TIMEOUT = 600
# VALUES CHANGE HERE (scripts/server/server_sync.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_SERVER_SYNC_WATCH_STEPS_WAIT = 1.0
WAIT_SERVER_SYNC_STOP_TIMEOUT = 2.0
WAIT_SERVER_SYNC_STOP_TIMEOUT_2 = 2.0
# VALUES CHANGE HERE (scripts/server/server_tray.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_SERVER_TRAY_START_WAIT = 5.0
WAIT_SERVER_TRAY_STOP_TIMEOUT = 2.0
# VALUES CHANGE HERE (scripts/updater/auto_updater.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_AUTO_UPDATER_LAUNCH_STAGED_UPDATE_SLEEP = 0.1
WAIT_AUTO_UPDATER_DOWNLOAD_PACKAGE_SLEEP = 0.002
# VALUES CHANGE HERE (scripts/updater/update_helper.py, owner 2026-12-27 "update the performance governor to hold the stuff it was suppose to": the fixed waits and time limits of this file, by the function they are in: seconds, except a name ending _MS, which is milliseconds for pygame.time.wait)
WAIT_UPDATE_HELPER_TASKKILL_TIMEOUT = 15
WAIT_UPDATE_HELPER_INIT_WAIT = 3.0
WAIT_UPDATE_HELPER_CLOSE_JOIN = 2.0
WAIT_UPDATE_HELPER_ASK_SERVER_SERVICE_TO_CLOSE_SLEEP = 0.2
WAIT_UPDATE_HELPER_RESTART_COMPUTER_TIMEOUT = 30
WAIT_UPDATE_HELPER_APPLY_UPDATE_SLEEP = 0.25
WAIT_UPDATE_HELPER_CLOSE_PROGRAM_SLEEP = 0.2
WAIT_UPDATE_HELPER_STOP_SERVER_SERVICE_SLEEP = 0.2
WAIT_UPDATE_HELPER_APPLY_UPDATE_SLEEP_2 = 0.25
WAIT_UPDATE_HELPER_CLOSE_PROGRAM_SLEEP_2 = 0.2
