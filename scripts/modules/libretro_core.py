"""ctypes host for libretro emulator cores (.dll) used by the Game Deck.

Owns: the libretro constants and C structures, per-port input state, the audio
queue, the CRT and pixel-art filters, LibretroCore (load, run, save/state,
disc change) and build_core_for_console().
Does not own: the game UI, button settings, or which core a console uses
(game_deck.py).

WARNING: anything a core holds a raw pointer to must stay referenced for as
long as the core can use it: the ctypes callback objects, the ROM and disc
buffers (_rom_data_ref, _disc_data_ref) and the playing/queued Sound objects.
If Python garbage-collects them the core reads freed memory.
"""
import os
import sys
import math
import ctypes
import ctypes.wintypes
import json
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import collections
import time
import logging

import pygame
import numpy as np

try:
    import libretro_gl
except Exception as _gl_import_error:
    logging.getLogger(__name__).warning("[GAME GPU] libretro_gl.py could not be imported, so no core can draw with the graphics card: %s", _gl_import_error)
    libretro_gl = None

try:
    import libretro_d3d11
except Exception as _d3d11_import_error:
    logging.getLogger(__name__).warning("[GAME GPU] libretro_d3d11.py could not be imported, so no core can draw with DirectX 11: %s", _d3d11_import_error)
    libretro_d3d11 = None

log = logging.getLogger(__name__)


# ============================================================================
# SECTION: Swallowed-failure lines
# ============================================================================
try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)

try:
    import performance_governor as _governor
except Exception as _governor_import_error:
    logging.getLogger(__name__).warning("[LIBRETRO] could not import performance_governor, using the fallback values written in libretro_core.py: %s", _governor_import_error)
    _governor = None


# ============================================================================
# SECTION: Game frame timing (log-only)
# ============================================================================


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


class GameFrameTimer:
    """Collects per-stage milliseconds of the libretro game frame and logs one summary line per window; log-only, never changes drawing."""

    _TOP_LEVEL = ("input", "core_run", "audio_tick", "color", "pixel", "blit", "osd")

    def __init__(self):
        self._scratch = {}
        self._scratch_counts = {}
        self._t0 = None
        self._console = ""
        self._session_t0 = time.monotonic()
        self._phase = None
        self._prev_t0 = None
        self._prev_phase = None
        self._pad_src = None
        self._pad_base = None
        self._last_written = 0.0
        self._reset_window()

    def set_pad_stats_source(self, fn):
        """Registers the callable that returns the background controller reader's running totals."""
        self._pad_src = fn

    def _read_pad_src(self):
        try:
            return self._pad_src() if self._pad_src is not None else None
        except Exception as _swallowed_error:
            _log_swallowed("_read_pad_src: return self._pad_src() if self._pad_src is not None else Non", _swallowed_error)
            return None

    def _reset_window(self):
        self._win = {"ticks": 0, "total": 0.0, "worst": 0.0, "runs": 0, "max_runs": 0, "catchup": 0,
                     "cap": 0, "interval": 0.0, "interval_n": 0, "sum": {}, "count": {}}
        self._win_start = time.monotonic()
        self._pad_base = self._read_pad_src()

    def new_session(self):
        """Starts a fresh timing session; called when a ROM load begins."""
        try:
            self._flush()
        except Exception as _swallowed_error:
            _log_swallowed("new_session: self._flush()", _swallowed_error)
        self._session_t0 = time.monotonic()
        self._phase = None
        self._prev_t0 = None
        self._prev_phase = None
        self._reset_window()

    def add(self, stage, ms):
        self._scratch[stage] = self._scratch.get(stage, 0.0) + ms

    def count(self, stage):
        self._scratch_counts[stage] = self._scratch_counts.get(stage, 0) + 1

    def tick_start(self):
        self._t0 = time.perf_counter()
        self._scratch.clear()
        self._scratch_counts.clear()

    def tick_end(self, phase, console, runs, cap):
        """Closes one drawn frame: merges its stage times into the window and logs the window when it is due."""
        if self._t0 is None:
            return
        try:
            end = time.perf_counter()
            total = (end - self._t0) * 1000.0
            self._console = console or self._console
            if phase != self._phase:
                self._flush()
                self._phase = phase
                self._reset_window()
            w = self._win
            w["ticks"] += 1
            w["total"] += total
            w["worst"] = max(w["worst"], total)
            w["runs"] += runs
            w["max_runs"] = max(w["max_runs"], runs)
            w["cap"] = cap
            if runs > 1:
                w["catchup"] += 1
            if self._prev_t0 is not None and self._prev_phase == phase:
                w["interval"] += (self._t0 - self._prev_t0) * 1000.0
                w["interval_n"] += 1
            self._prev_t0 = self._t0
            self._prev_phase = phase
            for k, v in self._scratch.items():
                w["sum"][k] = w["sum"].get(k, 0.0) + v
            for k, v in self._scratch_counts.items():
                w["count"][k] = w["count"].get(k, 0) + v
            self._scratch.clear()
            self._scratch_counts.clear()
            self._t0 = None
            if _governor is None:
                return
            now = time.monotonic()
            early = now - self._session_t0 < _governor.GAME_FRAME_TIMING_EARLY_SECONDS
            period = (_governor.GAME_FRAME_TIMING_EARLY_LOG_SECONDS if early
                      else _governor.GAME_FRAME_TIMING_LOG_SECONDS)
            if now - self._win_start >= period:
                # WARNING: owner 2026-12-04 ("for sure anything that repeats in the logs"): a steady window (no caught-up tick, no tick past GAME_FRAME_TIMING_SLOW_TICK_MS) is written at most once per GAME_FRAME_TIMING_QUIET_LOG_SECONDS; a slow one is always written.
                w = self._win
                steady = w["catchup"] == 0 and w["worst"] < _governor.GAME_FRAME_TIMING_SLOW_TICK_MS
                if not steady or now - self._last_written >= _governor.GAME_FRAME_TIMING_QUIET_LOG_SECONDS:
                    self._flush()
                self._reset_window()
        except Exception as _swallowed_error:
            _log_swallowed("GameFrameTimer.tick_end: end = time.perf_counter()", _swallowed_error)
            self._t0 = None

    def _flush(self):
        w = self._win
        if w["ticks"] <= 0 or self._phase == "idle" or _governor is None:
            return
        n = float(w["ticks"])
        s = w["sum"]
        c = w["count"]
        self._last_written = time.monotonic()

        def mean(key):
            return s.get(key, 0.0) / n

        total = w["total"] / n
        interval = (w["interval"] / w["interval_n"]) if w["interval_n"] else 0.0
        top = sum(mean(k) for k in self._TOP_LEVEL)
        blit_parts = mean("cache_rebuild") + mean("scale") + mean("shader") + mean("border")
        log.info(
            "[GAME FRAME TIMING] %s phase=%s t=+%.1fs ticks=%d interval=%.1fms (outside the game call %.1fms) "
            "core_runs=%d (max %d per tick, cap %d, %d tick(s) caught up) | mean per tick ms: total=%.1f "
            "input=%.1f core_run=%.1f [video_cb=%.1f audio_cb=%.1f] audio_tick=%.1f color=%.1f pixel=%.1f "
            "blit=%.1f [cache_rebuild=%.1f x%d scale=%.1f shader=%.1f border_art_led=%.1f other=%.1f] "
            "osd=%.1f unaccounted=%.1f | worst tick=%.1fms",
            self._console, self._phase, time.monotonic() - self._session_t0, w["ticks"],
            interval, max(0.0, interval - total),
            w["runs"], w["max_runs"], w["cap"], w["catchup"], total,
            mean("input"), mean("core_run"), mean("video_cb"), mean("audio_cb"), mean("audio_tick"),
            mean("color"), mean("pixel"),
            mean("blit"), mean("cache_rebuild"), c.get("cache_rebuild", 0), mean("scale"), mean("shader"),
            mean("border"), max(0.0, mean("blit") - blit_parts),
            mean("osd"), max(0.0, total - top), w["worst"])
        pad_now = self._read_pad_src()
        pad_base = self._pad_base
        pinned = c.get("pad_pinned", 0)
        bg = ""
        if pad_now is not None and pad_base is not None and pad_now["scans"] >= pad_base["scans"]:
            scans = pad_now["scans"] - pad_base["scans"]
            per = max(1, scans)
            bg = (" | background reader per window: scans=%d mean=%.2fms worst=%.2fms [xinput=%.2f joystick=%.2f] "
                  "hid_scans=%d (%.1fms) joystick_reads=%d" % (
                      scans, (pad_now["ms"] - pad_base["ms"]) / per, pad_now["worst"],
                      (pad_now["xinput"] - pad_base["xinput"]) / per, (pad_now["joy"] - pad_base["joy"]) / per,
                      pad_now["hid_scans"] - pad_base["hid_scans"], pad_now["hid_ms"] - pad_base["hid_ms"],
                      pad_now["joy_reads"] - pad_base["joy_reads"]))
        log.info(
            "[GAME PAD TIMING] %s phase=%s | game thread per tick: own controller read=%.2fms (x%d, newest background read "
            "was stale x%d) snapshot age=%.1fms calls served=%.1f%s",
            self._console, self._phase, mean("pad_scan"), c.get("pad_scan", 0), c.get("pad_stale", 0),
            (s.get("pad_age", 0.0) / pinned) if pinned else 0.0, c.get("pad_served", 0) / n, bg)


GAME_FRAME_TIMER = GameFrameTimer()

# ============================================================================
# SECTION: Throttled logging & DLL handle
# ============================================================================
# WARNING: the fallback number below must match LIBRETRO_WARN_THROTTLE_SECONDS in performance_governor.py; it is used only when that module fails to import.
_WARN_THROTTLE_INTERVAL_S = _governor.LIBRETRO_WARN_THROTTLE_SECONDS if _governor is not None else 5.0


def _log_warn_throttled(_key, msg, *args, **kwargs):
    """Log a warning at most once per _WARN_THROTTLE_INTERVAL_S per _key, through performance_governor's one shared copy (every time when it did not import)."""
    if _governor is None:
        log.warning(msg, *args)
        return
    _governor.log_throttled(log, _key, _WARN_THROTTLE_INTERVAL_S, msg, *args)


def _write_file_safely(path, data):
    """Writes data to path through a temporary file next to it and a rename, so a save cut off by a crash or power cut leaves the old file whole; raises OSError when the write fails, after removing the temporary file."""
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except OSError:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError as _cleanup_error:
            _log_swallowed("_write_file_safely: removing the temporary file", _cleanup_error)
        raise


_state_write_lock = threading.Lock()


class _BackgroundStateWriter:
    """Writes save states on one background thread: the newest bytes for a path win, a failed write is tried again a few times (a virus scanner or a busy disk often lets go a moment later), and a save made in the foreground cancels whatever is waiting for the same file."""

    def __init__(self):
        self._lock = threading.Lock()
        self._pending = {}
        self._thread = None

    def submit(self, path, data, attempts, retry_seconds, on_fail):
        with self._lock:
            self._pending[path] = (data, max(1, int(attempts)), float(retry_seconds), on_fail)
            if self._thread is None or not self._thread.is_alive():
                self._thread = job_manager.thread("StateWriter", self._run, lane="probe", loop=True)
                self._thread.start()

    def cancel(self, path):
        with self._lock:
            self._pending.pop(path, None)

    def is_pending(self, path):
        with self._lock:
            return path in self._pending

    def _run(self):
        while True:
            with self._lock:
                if not self._pending:
                    self._thread = None
                    return
                path = next(iter(self._pending))
                data, attempts, retry_seconds, on_fail = self._pending[path]
            written = False
            superseded = False
            for attempt in range(attempts):
                with self._lock:
                    current = self._pending.get(path)
                if current is None or current[0] is not data:
                    superseded = True
                    break
                try:
                    with _state_write_lock:
                        _write_file_safely(path, data)
                    written = True
                    break
                except OSError as e:
                    log.warning("[LIBRETRO] background state write %d of %d failed: %s", attempt + 1, attempts, e)
                    if attempt + 1 < attempts:
                        time.sleep(retry_seconds)
            with self._lock:
                current = self._pending.get(path)
                if current is not None and current[0] is data:
                    self._pending.pop(path, None)
            if not written and not superseded and on_fail is not None:
                try:
                    on_fail(path)
                except Exception as e:
                    log.warning("[LIBRETRO] state write failure callback raised: %s", e)


_state_writer = _BackgroundStateWriter()


def _free_dll_handle(dll):
    """Release a loaded core .dll's OS module handle (FreeLibrary)."""
    if sys.platform != "win32" or dll is None:
        return
    try:
        handle = getattr(dll, "_handle", None)
        if handle:
            ctypes.windll.kernel32.FreeLibrary.argtypes = [ctypes.wintypes.HMODULE]
            ctypes.windll.kernel32.FreeLibrary(handle)
    except Exception as e:
        log.warning(f"[LIBRETRO] FreeLibrary failed (core .dll may stay locked): {e}")


# ============================================================================
# SECTION: Libretro API constants
# ============================================================================


RETRO_ENVIRONMENT_GET_CAN_DUPE              = 3
RETRO_ENVIRONMENT_SET_PERFORMANCE_LEVEL     = 8
RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY      = 9
RETRO_ENVIRONMENT_SET_PIXEL_FORMAT          = 10
RETRO_ENVIRONMENT_SET_DISK_CONTROL_INTERFACE = 13
RETRO_ENVIRONMENT_GET_VARIABLE              = 15
RETRO_ENVIRONMENT_SET_VARIABLES             = 16
RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE       = 17
RETRO_ENVIRONMENT_SET_SUPPORT_NO_GAME       = 18
RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY        = 31
RETRO_ENVIRONMENT_SET_SYSTEM_AV_INFO        = 32
RETRO_ENVIRONMENT_SET_CONTROLLER_INFO       = 35
RETRO_ENVIRONMENT_SET_GEOMETRY              = 37
RETRO_ENVIRONMENT_SET_HW_RENDER             = 14
RETRO_ENVIRONMENT_EXPERIMENTAL              = 0x10000
RETRO_ENVIRONMENT_GET_HW_RENDER_INTERFACE   = 41 | RETRO_ENVIRONMENT_EXPERIMENTAL
RETRO_ENVIRONMENT_SET_HW_RENDER_CONTEXT_NEGOTIATION_INTERFACE = 43 | RETRO_ENVIRONMENT_EXPERIMENTAL
RETRO_ENVIRONMENT_SET_HW_SHARED_CONTEXT     = 44 | RETRO_ENVIRONMENT_EXPERIMENTAL
RETRO_ENVIRONMENT_GET_PREFERRED_HW_RENDER   = 56
RETRO_HW_FRAME_BUFFER_VALID = ctypes.c_void_p(-1).value
_XRGB8888_MASKS = (0x00FF0000, 0x0000FF00, 0x000000FF, 0)
RETRO_ENVIRONMENT_SET_MESSAGE               = 6
RETRO_ENVIRONMENT_GET_LOG_INTERFACE         = 27
RETRO_ENVIRONMENT_SET_MESSAGE_EXT           = 60
RETRO_LOG_LEVEL_NAMES = {0: "debug", 1: "info", 2: "warning", 3: "error"}
# WARNING: a core's log call is printf-style with any number of arguments; the callback takes the first eight as plain 64-bit values (where a Windows x64 caller also puts floating-point ones) and hands them to the C library's snprintf. A format with more conversions than that, or a %n, is written as it stands.
RETRO_LOG_ARGS = 8
RETRO_LOG_CB = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, *([ctypes.c_void_p] * RETRO_LOG_ARGS))
ENVIRONMENT_NAMES = {1: "SET_ROTATION", 2: "GET_OVERSCAN", 7: "SHUTDOWN", 11: "SET_INPUT_DESCRIPTORS", 12: "SET_KEYBOARD_CALLBACK",
                     19: "GET_LIBRETRO_PATH", 21: "SET_FRAME_TIME_CALLBACK", 22: "SET_AUDIO_CALLBACK", 23: "GET_RUMBLE_INTERFACE",
                     24: "GET_INPUT_DEVICE_CAPABILITIES", 27: "GET_LOG_INTERFACE", 28: "GET_PERF_INTERFACE", 30: "GET_CORE_ASSETS_DIRECTORY",
                     33: "SET_PROC_ADDRESS_CALLBACK", 34: "SET_SUBSYSTEM_INFO", 36: "SET_MEMORY_MAPS", 38: "GET_USERNAME",
                     40: "GET_CURRENT_SOFTWARE_FRAMEBUFFER", 42: "SET_SUPPORT_ACHIEVEMENTS", 45: "GET_VFS_INTERFACE", 46: "GET_LED_INTERFACE",
                     47: "GET_AUDIO_VIDEO_ENABLE", 49: "GET_FASTFORWARDING", 50: "GET_TARGET_REFRESH_RATE", 51: "GET_INPUT_BITMASKS",
                     54: "SET_CORE_OPTIONS_INTL", 55: "SET_CORE_OPTIONS_DISPLAY", 57: "GET_DISK_CONTROL_INTERFACE_VERSION",
                     58: "SET_DISK_CONTROL_EXT_INTERFACE", 59: "GET_MESSAGE_INTERFACE_VERSION", 61: "GET_INPUT_MAX_USERS",
                     62: "SET_AUDIO_BUFFER_STATUS_CALLBACK", 63: "SET_MINIMUM_AUDIO_LATENCY", 64: "SET_FASTFORWARDING_OVERRIDE",
                     65: "SET_CONTENT_INFO_OVERRIDE", 66: "GET_GAME_INFO_EXT", 68: "SET_CORE_OPTIONS_V2_INTL",
                     69: "SET_CORE_OPTIONS_UPDATE_DISPLAY_CALLBACK", 70: "SET_VARIABLE", 71: "GET_THROTTLE_STATE", 72: "GET_SAVESTATE_CONTEXT",
                     73 | 0x10000: "GET_HW_RENDER_CONTEXT_NEGOTIATION_INTERFACE_SUPPORT", 74: "GET_JIT_CAPABLE", 75: "GET_MICROPHONE_INTERFACE",
                     77: "GET_DEVICE_POWER", 78: "SET_NETPACKET_INTERFACE", 79: "GET_PLAYLIST_DIRECTORY", 80: "GET_FILE_BROWSER_START_DIRECTORY"}


class retro_message(ctypes.Structure):
    _fields_ = [("msg", ctypes.c_char_p), ("frames", ctypes.c_uint)]

RETRO_MEMORY_SAVE_RAM = 0
RETRO_ENVIRONMENT_GET_LANGUAGE              = 39
RETRO_ENVIRONMENT_GET_CORE_OPTIONS_VERSION  = 52
RETRO_ENVIRONMENT_SET_CORE_OPTIONS          = 53
RETRO_ENVIRONMENT_SET_CORE_OPTIONS_V2       = 67

RETRO_PIXEL_FORMAT_0RGB1555 = 0
RETRO_PIXEL_FORMAT_XRGB8888 = 1
RETRO_PIXEL_FORMAT_RGB565   = 2

RETRO_DEVICE_ID_JOYPAD_B      = 0
RETRO_DEVICE_ID_JOYPAD_Y      = 1
RETRO_DEVICE_ID_JOYPAD_SELECT = 2
RETRO_DEVICE_ID_JOYPAD_START  = 3
RETRO_DEVICE_ID_JOYPAD_UP     = 4
RETRO_DEVICE_ID_JOYPAD_DOWN   = 5
RETRO_DEVICE_ID_JOYPAD_LEFT   = 6
RETRO_DEVICE_ID_JOYPAD_RIGHT  = 7
RETRO_DEVICE_ID_JOYPAD_A      = 8
RETRO_DEVICE_ID_JOYPAD_X      = 9
RETRO_DEVICE_ID_JOYPAD_L      = 10
RETRO_DEVICE_ID_JOYPAD_R      = 11
RETRO_DEVICE_ID_JOYPAD_L2     = 12
RETRO_DEVICE_ID_JOYPAD_R2     = 13
RETRO_DEVICE_ID_JOYPAD_L3     = 14
RETRO_DEVICE_ID_JOYPAD_R3     = 15
RETRO_DEVICE_ID_JOYPAD_MASK   = 256

RETRO_DEVICE_JOYPAD = 1
RETRO_DEVICE_ANALOG = 5

RETRO_DEVICE_TYPE_SHIFT = 8
RETRO_DEVICE_MASK       = (1 << RETRO_DEVICE_TYPE_SHIFT) - 1

RETRO_DEVICE_INDEX_ANALOG_LEFT  = 0
RETRO_DEVICE_INDEX_ANALOG_RIGHT = 1
RETRO_DEVICE_INDEX_ANALOG_BUTTON = 2

RETRO_DEVICE_ID_ANALOG_X = 0
RETRO_DEVICE_ID_ANALOG_Y = 1

RETRO_LANGUAGE_ENGLISH = 0


# ============================================================================
# SECTION: Console button mapping
# ============================================================================


CONSOLE_BTN_TO_LIBRETRO = {
    "Up":     RETRO_DEVICE_ID_JOYPAD_UP,
    "Down":   RETRO_DEVICE_ID_JOYPAD_DOWN,
    "Left":   RETRO_DEVICE_ID_JOYPAD_LEFT,
    "Right":  RETRO_DEVICE_ID_JOYPAD_RIGHT,
    "Start":  RETRO_DEVICE_ID_JOYPAD_START,
    "Select": RETRO_DEVICE_ID_JOYPAD_SELECT,
    "Option": RETRO_DEVICE_ID_JOYPAD_SELECT,
    "A":      RETRO_DEVICE_ID_JOYPAD_A,
    "B":      RETRO_DEVICE_ID_JOYPAD_B,
    "X":      RETRO_DEVICE_ID_JOYPAD_X,
    "Y":      RETRO_DEVICE_ID_JOYPAD_Y,
    "L":      RETRO_DEVICE_ID_JOYPAD_L,
    "R":      RETRO_DEVICE_ID_JOYPAD_R,
    "L2":     RETRO_DEVICE_ID_JOYPAD_L2,
    "R2":     RETRO_DEVICE_ID_JOYPAD_R2,
    "L3":     RETRO_DEVICE_ID_JOYPAD_L3,
    "R3":     RETRO_DEVICE_ID_JOYPAD_R3,
    "1":      RETRO_DEVICE_ID_JOYPAD_B,
    "2":      RETRO_DEVICE_ID_JOYPAD_A,
    "C":      RETRO_DEVICE_ID_JOYPAD_R,
    "Z":      RETRO_DEVICE_ID_JOYPAD_L,
    "Mode":   RETRO_DEVICE_ID_JOYPAD_SELECT,
    "Cross":    RETRO_DEVICE_ID_JOYPAD_B,
    "Circle":   RETRO_DEVICE_ID_JOYPAD_A,
    "Square":   RETRO_DEVICE_ID_JOYPAD_Y,
    "Triangle": RETRO_DEVICE_ID_JOYPAD_X,
    "L1":       RETRO_DEVICE_ID_JOYPAD_L,
    "R1":       RETRO_DEVICE_ID_JOYPAD_R,
}

CONSOLE_BTN_TO_LIBRETRO_OVERRIDES = {
    # WARNING: owner 2026-12-04 ("fix all controllers to work as they should"): read from each core's source. Mupen64Plus-Next reads the N64's A, B and Z on the RetroPad's B, Y and L2, and its C buttons on the right analog stick (game_deck sends CUp, CDown, CLeft and CRight there, they are no RetroPad button).
    ("N64", "A"): RETRO_DEVICE_ID_JOYPAD_B,
    ("N64", "B"): RETRO_DEVICE_ID_JOYPAD_Y,
    ("N64", "Z"): RETRO_DEVICE_ID_JOYPAD_L2,
    # WARNING: owner 2026-12-04: Genesis Plus GX and PicoDrive read the Genesis A, C, X, Y and Z on the RetroPad's Y, A, L, X and R (B on B, Mode on Select).
    ("GENESIS", "A"): RETRO_DEVICE_ID_JOYPAD_Y, ("GENESIS", "C"): RETRO_DEVICE_ID_JOYPAD_A,
    ("GENESIS", "X"): RETRO_DEVICE_ID_JOYPAD_L, ("GENESIS", "Y"): RETRO_DEVICE_ID_JOYPAD_X,
    ("GENESIS", "Z"): RETRO_DEVICE_ID_JOYPAD_R,
    ("SEGACD", "A"): RETRO_DEVICE_ID_JOYPAD_Y, ("SEGACD", "C"): RETRO_DEVICE_ID_JOYPAD_A,
    ("SEGACD", "X"): RETRO_DEVICE_ID_JOYPAD_L, ("SEGACD", "Y"): RETRO_DEVICE_ID_JOYPAD_X,
    ("SEGACD", "Z"): RETRO_DEVICE_ID_JOYPAD_R,
    ("32X", "A"): RETRO_DEVICE_ID_JOYPAD_Y, ("32X", "C"): RETRO_DEVICE_ID_JOYPAD_A,
    ("32X", "X"): RETRO_DEVICE_ID_JOYPAD_L, ("32X", "Y"): RETRO_DEVICE_ID_JOYPAD_X,
    ("32X", "Z"): RETRO_DEVICE_ID_JOYPAD_R,
    # WARNING: owner 2026-12-04: Genesis Plus GX reads the Master System's Pause on Start (1 and 2 on B and A, as the table).
    ("MASTERSYSTEM", "Pause"): RETRO_DEVICE_ID_JOYPAD_START,
    # WARNING: owner 2026-12-04: Beetle Saturn reads the Saturn's A, B, X, Y, L and R on the RetroPad's B, A, Y, X, L2 and R2 (C on R, Z on L).
    ("SATURN", "A"): RETRO_DEVICE_ID_JOYPAD_B, ("SATURN", "B"): RETRO_DEVICE_ID_JOYPAD_A,
    ("SATURN", "X"): RETRO_DEVICE_ID_JOYPAD_Y, ("SATURN", "Y"): RETRO_DEVICE_ID_JOYPAD_X,
    ("SATURN", "L"): RETRO_DEVICE_ID_JOYPAD_L2, ("SATURN", "R"): RETRO_DEVICE_ID_JOYPAD_R2,
    # WARNING: owner 2026-12-04: Beetle NeoPop reads the Neo Geo Pocket's A, B and Option on the RetroPad's B, A and Start.
    ("NGP", "A"): RETRO_DEVICE_ID_JOYPAD_B, ("NGP", "B"): RETRO_DEVICE_ID_JOYPAD_A,
    ("NGP", "Option"): RETRO_DEVICE_ID_JOYPAD_START,
    ("NGPC", "A"): RETRO_DEVICE_ID_JOYPAD_B, ("NGPC", "B"): RETRO_DEVICE_ID_JOYPAD_A,
    ("NGPC", "Option"): RETRO_DEVICE_ID_JOYPAD_START,
    # WARNING: owner 2026-12-04: Stella reads the 2600 joystick's fire button on the RetroPad's B, and the console's Reset and Game Select switches on Start and Select.
    ("A2600", "A"): RETRO_DEVICE_ID_JOYPAD_B,
    ("A2600", "Reset"): RETRO_DEVICE_ID_JOYPAD_START,
    # WARNING: owner 2026-11-30: the Lynx's own buttons, as the libretro Handy core reads them (Option 1 = L, Option 2 = R, Pause = Start).
    ("LYNX", "Option 1"): RETRO_DEVICE_ID_JOYPAD_L,
    ("LYNX", "Option 2"): RETRO_DEVICE_ID_JOYPAD_R,
    ("LYNX", "Pause"): RETRO_DEVICE_ID_JOYPAD_START,
    # WARNING: owner 2026-12-01: the GameCube's own buttons as the libretro Dolphin core reads them (L and R triggers = L2 and R2, Z = R).
    ("GAMECUBE", "L"): RETRO_DEVICE_ID_JOYPAD_L2,
    ("GAMECUBE", "R"): RETRO_DEVICE_ID_JOYPAD_R2,
    ("GAMECUBE", "Z"): RETRO_DEVICE_ID_JOYPAD_R,
    # WARNING: owner 2026-12-01: the Dreamcast's own buttons as the Flycast core reads them (A = B, B = A, X = Y, Y = X, triggers = L2 and R2).
    ("DREAMCAST", "A"): RETRO_DEVICE_ID_JOYPAD_B,
    ("DREAMCAST", "B"): RETRO_DEVICE_ID_JOYPAD_A,
    ("DREAMCAST", "X"): RETRO_DEVICE_ID_JOYPAD_Y,
    ("DREAMCAST", "Y"): RETRO_DEVICE_ID_JOYPAD_X,
    ("DREAMCAST", "L"): RETRO_DEVICE_ID_JOYPAD_L2,
    ("DREAMCAST", "R"): RETRO_DEVICE_ID_JOYPAD_R2,
    # WARNING: owner 2026-12-01: the Jaguar's own buttons as the libretro Virtual Jaguar core reads them (C = Y, Pause = Select, Option = Start).
    ("JAGUAR", "C"): RETRO_DEVICE_ID_JOYPAD_Y,
    ("JAGUAR", "Pause"): RETRO_DEVICE_ID_JOYPAD_SELECT,
    ("JAGUAR", "Option"): RETRO_DEVICE_ID_JOYPAD_START,
    # WARNING: owner 2026-12-01: the 7800's two buttons as the ProSystem core reads them (button 1, the left one, = B; button 2 = A).
    ("A7800", "A"): RETRO_DEVICE_ID_JOYPAD_B,
    ("A7800", "B"): RETRO_DEVICE_ID_JOYPAD_A,
}

def lr_id_for(console, btn_name):
    override = CONSOLE_BTN_TO_LIBRETRO_OVERRIDES.get((console, btn_name))
    if override is not None:
        return override
    return CONSOLE_BTN_TO_LIBRETRO.get(btn_name)


# ============================================================================
# SECTION: C structures & callback types
# ============================================================================


class retro_system_info(ctypes.Structure):
    _fields_ = [
        ("library_name",     ctypes.c_char_p),
        ("library_version",  ctypes.c_char_p),
        ("valid_extensions", ctypes.c_char_p),
        ("need_fullpath",    ctypes.c_bool),
        ("block_extract",    ctypes.c_bool),
    ]


class retro_game_geometry(ctypes.Structure):
    _fields_ = [
        ("base_width",   ctypes.c_uint),
        ("base_height",  ctypes.c_uint),
        ("max_width",    ctypes.c_uint),
        ("max_height",   ctypes.c_uint),
        ("aspect_ratio", ctypes.c_float),
    ]


class retro_hw_render_callback(ctypes.Structure):
    _fields_ = [
        ("context_type",            ctypes.c_int),
        ("context_reset",           ctypes.c_void_p),
        ("get_current_framebuffer", ctypes.c_void_p),
        ("get_proc_address",        ctypes.c_void_p),
        ("depth",                   ctypes.c_bool),
        ("stencil",                 ctypes.c_bool),
        ("bottom_left_origin",      ctypes.c_bool),
        ("version_major",           ctypes.c_uint),
        ("version_minor",           ctypes.c_uint),
        ("cache_context",           ctypes.c_bool),
        ("context_destroy",         ctypes.c_void_p),
        ("debug_context",           ctypes.c_bool),
    ]


RETRO_HW_CONTEXT_CB = ctypes.CFUNCTYPE(None)


class retro_system_timing(ctypes.Structure):
    _fields_ = [
        ("fps",         ctypes.c_double),
        ("sample_rate", ctypes.c_double),
    ]


class retro_system_av_info(ctypes.Structure):
    _fields_ = [
        ("geometry", retro_game_geometry),
        ("timing",   retro_system_timing),
    ]


class retro_game_info(ctypes.Structure):
    _fields_ = [
        ("path",  ctypes.c_char_p),
        ("data",  ctypes.c_void_p),
        ("size",  ctypes.c_size_t),
        ("meta",  ctypes.c_char_p),
    ]


class retro_variable(ctypes.Structure):
    _fields_ = [
        ("key",   ctypes.c_char_p),
        ("value", ctypes.c_char_p),
    ]


RETRO_NUM_CORE_OPTION_VALUES_MAX = 128


class retro_core_option_value(ctypes.Structure):
    _fields_ = [
        ("value", ctypes.c_char_p),
        ("label", ctypes.c_char_p),
    ]


class retro_core_option_definition(ctypes.Structure):
    _fields_ = [
        ("key",           ctypes.c_char_p),
        ("desc",          ctypes.c_char_p),
        ("info",          ctypes.c_char_p),
        ("values",        retro_core_option_value * RETRO_NUM_CORE_OPTION_VALUES_MAX),
        ("default_value", ctypes.c_char_p),
    ]


class retro_core_option_v2_category(ctypes.Structure):
    _fields_ = [
        ("key",  ctypes.c_char_p),
        ("desc", ctypes.c_char_p),
        ("info", ctypes.c_char_p),
    ]


class retro_core_option_v2_definition(ctypes.Structure):
    _fields_ = [
        ("key",              ctypes.c_char_p),
        ("desc",             ctypes.c_char_p),
        ("desc_categorized", ctypes.c_char_p),
        ("info",             ctypes.c_char_p),
        ("info_categorized", ctypes.c_char_p),
        ("category_key",     ctypes.c_char_p),
        ("values",           retro_core_option_value * RETRO_NUM_CORE_OPTION_VALUES_MAX),
        ("default_value",    ctypes.c_char_p),
    ]


class retro_core_options_v2(ctypes.Structure):
    _fields_ = [
        ("categories",  ctypes.POINTER(retro_core_option_v2_category)),
        ("definitions", ctypes.POINTER(retro_core_option_v2_definition)),
    ]


class retro_controller_description(ctypes.Structure):
    _fields_ = [
        ("desc", ctypes.c_char_p),
        ("id",   ctypes.c_uint),
    ]


class retro_controller_info(ctypes.Structure):
    _fields_ = [
        ("types",     ctypes.POINTER(retro_controller_description)),
        ("num_types", ctypes.c_uint),
    ]


RETRO_SET_EJECT_STATE_T     = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_bool)
RETRO_GET_EJECT_STATE_T     = ctypes.CFUNCTYPE(ctypes.c_bool)
RETRO_GET_IMAGE_INDEX_T     = ctypes.CFUNCTYPE(ctypes.c_uint)
RETRO_SET_IMAGE_INDEX_T     = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
RETRO_GET_NUM_IMAGES_T      = ctypes.CFUNCTYPE(ctypes.c_uint)
RETRO_ADD_IMAGE_INDEX_T     = ctypes.CFUNCTYPE(ctypes.c_bool)
RETRO_REPLACE_IMAGE_INDEX_T = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_uint, ctypes.POINTER(retro_game_info))


class retro_disk_control_callback(ctypes.Structure):
    _fields_ = [
        ("set_eject_state",     RETRO_SET_EJECT_STATE_T),
        ("get_eject_state",     RETRO_GET_EJECT_STATE_T),
        ("get_image_index",     RETRO_GET_IMAGE_INDEX_T),
        ("set_image_index",     RETRO_SET_IMAGE_INDEX_T),
        ("get_num_images",      RETRO_GET_NUM_IMAGES_T),
        ("add_image_index",     RETRO_ADD_IMAGE_INDEX_T),
        ("replace_image_index", RETRO_REPLACE_IMAGE_INDEX_T),
    ]


RETRO_ENVIRONMENT_CB        = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_uint, ctypes.c_void_p)
RETRO_VIDEO_REFRESH_CB      = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_size_t)
RETRO_AUDIO_SAMPLE_CB       = ctypes.CFUNCTYPE(None, ctypes.c_int16, ctypes.c_int16)
RETRO_AUDIO_SAMPLE_BATCH_CB = ctypes.CFUNCTYPE(ctypes.c_size_t, ctypes.POINTER(ctypes.c_int16), ctypes.c_size_t)
RETRO_INPUT_POLL_CB         = ctypes.CFUNCTYPE(None)
RETRO_INPUT_STATE_CB        = ctypes.CFUNCTYPE(ctypes.c_int16, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint)


# ============================================================================
# SECTION: Input state
# ============================================================================


class LibretroInputState:

    def __init__(self):
        self._buttons = {}
        self._analog = {}

    def set_buttons(self, state_dict):
        """Replace the full button state.  state_dict: {libretro_id: bool}"""
        self._buttons = dict(state_dict)

    def set_analog(self, index, axis_id, value):
        """Set one analog axis. value range: -32768..32767."""
        self._analog[(index, axis_id)] = int(max(-32768, min(32767, value)))

    def get_button(self, btn_id):
        return 1 if self._buttons.get(btn_id, False) else 0

    def get_button_mask(self):
        """Every held button of the pad as one number, bit n for libretro button n (0 to 15), as the 16-bit value the core reads (R3, bit 15, makes it negative)."""
        mask = 0
        for btn_id, held in self._buttons.items():
            if held and isinstance(btn_id, int) and 0 <= btn_id <= RETRO_DEVICE_ID_JOYPAD_R3:
                mask |= 1 << btn_id
        return mask - 0x10000 if mask & 0x8000 else mask

    def get_analog(self, index, axis_id):
        return self._analog.get((index, axis_id), 0)

    def set_button_pressures(self, pressures):
        """Replace every button's pressure (RETRO_DEVICE_INDEX_ANALOG_BUTTON): pressures {libretro_id: 0..32767}; a button left out reads 0, which a core takes as "read the button as on or off"."""
        for key in [k for k in self._analog if k[0] == RETRO_DEVICE_INDEX_ANALOG_BUTTON]:
            del self._analog[key]
        for btn_id, value in pressures.items():
            self.set_analog(RETRO_DEVICE_INDEX_ANALOG_BUTTON, btn_id, value)

    def both_pressed(self, a, b):
        return bool(self._buttons.get(a, False) and self._buttons.get(b, False))

    def clear(self):
        self._buttons = {}
        self._analog  = {}


class LibretroInputManager:

    def __init__(self):
        self._ports = {p: LibretroInputState() for p in range(4)}

    def port(self, port_num):
        st = self._ports.get(port_num)
        if st is None:
            st = LibretroInputState()
            self._ports[port_num] = st
        return st

    def get_button(self, port_num, btn_id):
        return self.port(port_num).get_button(btn_id)

    def get_button_mask(self, port_num):
        return self.port(port_num).get_button_mask()

    def get_analog(self, port_num, index, axis_id):
        return self.port(port_num).get_analog(index, axis_id)

    def set_buttons(self, port_num, state_dict):
        self.port(port_num).set_buttons(state_dict)

    def set_analog(self, port_num, index, axis_id, value):
        self.port(port_num).set_analog(index, axis_id, value)

    def set_button_pressures(self, port_num, pressures):
        self.port(port_num).set_button_pressures(pressures)

    def both_pressed(self, port_num, a, b):
        return self.port(port_num).both_pressed(a, b)

    def clear(self, port_num=None):
        if port_num is None:
            for st in self._ports.values():
                st.clear()
        else:
            self.port(port_num).clear()


# ============================================================================
# SECTION: Audio output
# ============================================================================


class LibretroAudio:

    # WARNING: the mixer channel game audio plays on; channels 0 to 2 are reserved for the app's own sounds, so this is not a setting.
    CHANNEL_ID  = 6
    # WARNING: the fallback numbers below must match LIBRETRO_AUDIO_OUT_CHUNK, LIBRETRO_AUDIO_TARGET_OUT, LIBRETRO_AUDIO_MAX_OUT, LIBRETRO_AUDIO_PREBUFFER, LIBRETRO_AUDIO_DRC_RANGE, LIBRETRO_AUDIO_LOUDNESS_GAIN in performance_governor.py; they are used only when that module fails to import.
    OUT_CHUNK = _governor.LIBRETRO_AUDIO_OUT_CHUNK if _governor is not None else 1024
    TARGET_OUT = _governor.LIBRETRO_AUDIO_TARGET_OUT if _governor is not None else 4096
    MAX_OUT = _governor.LIBRETRO_AUDIO_MAX_OUT if _governor is not None else 12288
    PREBUFFER = _governor.LIBRETRO_AUDIO_PREBUFFER if _governor is not None else 3072
    DRC_RANGE = _governor.LIBRETRO_AUDIO_DRC_RANGE if _governor is not None else 0.004
    LOUDNESS_GAIN = _governor.LIBRETRO_AUDIO_LOUDNESS_GAIN if _governor is not None else 0.45

    def __init__(self, sample_rate=32768):
        self._sample_rate = int(sample_rate) if sample_rate else 32768

        self._in_blocks = collections.deque()
        self._in_count  = 0
        self._buf_lock  = threading.Lock()

        self._src = np.empty((0, 2), dtype=np.float32)

        self._out = np.empty((0, 2), dtype=np.int16)

        self._pos = 0.0

        self._channel     = None
        # WARNING: keep hard refs to the playing and queued Sound objects so GC never frees one the channel still needs.
        self._snd_playing = None
        self._snd_queued  = None

        self._volume = 1.0
        self._muted  = False
        self._ready  = False

        try:
            self._mixer_freq, _, self._mixer_channels = pygame.mixer.get_init()
        except Exception as _swallowed_error:
            _log_swallowed("LibretroAudio.__init__: self._mixer_freq, _, self._mixer_channels = pygame.mixer.get_init()", _swallowed_error)
            self._mixer_freq     = 44100
            self._mixer_channels = 2

        self._base_ratio = (self._mixer_freq / self._sample_rate
                             if self._sample_rate > 0 else 1.0)

    # WARNING: the fallback number below must match LIBRETRO_AUDIO_MAX_BATCH_FRAMES in performance_governor.py; it is used only when that module fails to import.
    MAX_BATCH_FRAMES = _governor.LIBRETRO_AUDIO_MAX_BATCH_FRAMES if _governor is not None else 500_000

    def push_samples(self, ptr, frames):
        """Zero-copy ingest of int16 stereo pairs from a ctypes pointer."""
        try:
            frames = int(frames)
        except (TypeError, ValueError):
            _log_warn_throttled("audio_bad_count", "[LIBRETRO AUDIO] non-integer frame count from core")
            return 0
        if frames <= 0:
            return frames
        if frames > self.MAX_BATCH_FRAMES:
            _log_warn_throttled("audio_over_cap", "[LIBRETRO AUDIO] frame count %d exceeds the %d-frame safety cap", frames, self.MAX_BATCH_FRAMES)
            return 0
        try:
            raw = np.frombuffer(
                (ctypes.c_int16 * (frames * 2)).from_address(
                    ctypes.cast(ptr, ctypes.c_void_p).value),
                dtype=np.int16
            ).reshape(frames, 2).copy()

            with self._buf_lock:
                self._in_blocks.append(raw)
                self._in_count += frames
                while self._in_count > self.MAX_OUT * 3 and len(self._in_blocks) > 1:
                    dropped = self._in_blocks.popleft()
                    self._in_count -= len(dropped)
        except Exception as exc:
            _log_warn_throttled("audio_push", "[LIBRETRO AUDIO] push_samples error: %s", exc)
        return frames


    def _resample_into_out(self, ratio):
        src = self._src
        n_src = len(src)
        if n_src < 2 or ratio <= 0:
            return

        max_span = (n_src - 1) - self._pos
        if max_span <= 0:
            return
        n_out = int(np.floor(max_span * ratio)) + 1
        if n_out <= 0:
            return

        j   = np.arange(n_out, dtype=np.float64)
        pos = self._pos + j / ratio
        idx = np.floor(pos).astype(np.int64)
        np.clip(idx, 0, n_src - 2, out=idx)
        frac = (pos - idx).astype(np.float32)[:, None]

        out = src[idx] * (1.0 - frac) + src[idx + 1] * frac
        out = np.clip(out, -32768, 32767).astype(np.int16)

        new_pos  = self._pos + n_out / ratio
        consumed = int(np.floor(new_pos))
        if consumed > n_src - 1:
            consumed = n_src - 1
        self._pos = new_pos - consumed

        self._src = src[consumed:]

        if len(self._out):
            self._out = np.concatenate([self._out, out], axis=0)
        else:
            self._out = out
        if len(self._out) > self.MAX_OUT:
            self._out = self._out[-self.MAX_OUT:]


    def tick(self):
        if self._muted:
            with self._buf_lock:
                self._in_blocks.clear()
                self._in_count = 0
            return

        if self._channel is None:
            try:
                self._channel = pygame.mixer.Channel(self.CHANNEL_ID)
                self._channel.set_volume(self._volume)
            except Exception as _swallowed_error:
                _log_swallowed("tick: self._channel = pygame.mixer.Channel(self.CHANNEL_ID)", _swallowed_error)
                return

        with self._buf_lock:
            if self._in_blocks:
                blocks = list(self._in_blocks)
                self._in_blocks.clear()
                self._in_count = 0
            else:
                blocks = None
        if blocks:
            new_src = np.concatenate(blocks, axis=0).astype(np.float32)
            if len(self._src):
                self._src = np.concatenate([self._src, new_src], axis=0)
            else:
                self._src = new_src

        buffered = len(self._out)
        error    = (buffered - self.TARGET_OUT) / float(self.TARGET_OUT)
        error    = max(-1.0, min(1.0, error))
        ratio    = self._base_ratio * (1.0 - self.DRC_RANGE * error)

        self._resample_into_out(ratio)

        if not self._ready:
            if len(self._out) < self.PREBUFFER:
                return
            self._ready = True

        try:
            busy = self._channel.get_busy()
            if not busy:
                self._feed_one_chunk(start=True)
                self._feed_one_chunk(start=False)
            elif self._channel.get_queue() is None:
                self._feed_one_chunk(start=False)
        except Exception as exc:
            _log_warn_throttled("audio_tick", "[LIBRETRO AUDIO] tick feed error: %s", exc)

    def _feed_one_chunk(self, start):
        """Pop one OUT_CHUNK of output and play or queue it on the channel."""
        if len(self._out) < self.OUT_CHUNK:
            return
        chunk     = np.ascontiguousarray(self._out[:self.OUT_CHUNK])
        self._out = self._out[self.OUT_CHUNK:]
        if self._mixer_channels == 1 and chunk.ndim == 2 and chunk.shape[1] == 2:
            chunk = ((chunk[:, 0].astype(np.int32) + chunk[:, 1].astype(np.int32)) // 2).astype(np.int16)
            chunk = np.ascontiguousarray(chunk)
        try:
            snd = pygame.sndarray.make_sound(chunk)
        except Exception as exc:
            _log_warn_throttled("audio_make_sound", "[LIBRETRO AUDIO] make_sound error: %s", exc)
            return
        self._snd_playing = self._snd_queued
        self._snd_queued  = snd
        if start:
            self._channel.play(snd)
        else:
            self._channel.queue(snd)


    def set_sample_rate(self, sample_rate):
        try:
            sample_rate = float(sample_rate)
        except (TypeError, ValueError) as _swallowed_error:
            _log_swallowed("LibretroAudio.set_sample_rate: sample_rate = float(sample_rate)", _swallowed_error)
            return
        if sample_rate <= 0 or sample_rate == self._sample_rate:
            return
        self._sample_rate = sample_rate
        self._base_ratio = (self._mixer_freq / self._sample_rate
                             if self._sample_rate > 0 else 1.0)
        log.info("[LIBRETRO AUDIO] Source sample rate updated to %.1fHz", sample_rate)


    def set_volume(self, volume_pct):
        pct = max(0.0, min(100.0, float(volume_pct)))
        if pct <= 0:
            curved_frac = 0.0
        else:
            frac = pct / 100.0
            db_level = -18.0 * (1.0 - frac)
            curved_frac = 10 ** (db_level / 20.0)
        self._volume = max(0.0, min(1.0, curved_frac * self.LOUDNESS_GAIN))
        if self._channel:
            try:
                self._channel.set_volume(self._volume)
            except Exception as e:
                log.warning("LibretroAudio.set_volume: pygame Channel.set_volume failed: %s", e)

    def set_muted(self, muted):
        self._muted = bool(muted)
        if muted:
            with self._buf_lock:
                self._in_blocks.clear()
                self._in_count = 0
            if self._channel:
                try:
                    self._channel.stop()
                except Exception as e:
                    log.warning("LibretroAudio.set_muted: pygame Channel.stop() failed while muting: %s", e)
            self._src   = np.empty((0, 2), dtype=np.float32)
            self._out   = np.empty((0, 2), dtype=np.int16)
            self._pos   = 0.0
            self._ready = False
        else:
            if self._channel:
                try:
                    self._channel.set_volume(self._volume)
                except Exception as e:
                    log.warning("LibretroAudio.set_muted: pygame Channel.set_volume failed while unmuting: %s", e)

    def stop(self):
        if self._channel:
            try:
                self._channel.stop()
            except Exception as e:
                log.warning("LibretroAudio.stop: pygame Channel.stop() failed: %s", e)
        with self._buf_lock:
            self._in_blocks.clear()
            self._in_count = 0
        self._src         = np.empty((0, 2), dtype=np.float32)
        self._out         = np.empty((0, 2), dtype=np.int16)
        self._pos         = 0.0
        self._snd_playing = None
        self._snd_queued  = None
        self._ready       = False


# ============================================================================
# SECTION: Video filters
# ============================================================================


class CRTFilter:

    def apply(self, surface, brightness=50, contrast=50, saturation=50,
              sharpness=50, hue_shift=50):
        if (brightness == 50 and contrast == 50 and saturation == 50
                and sharpness == 50 and hue_shift == 50):
            return surface

        try:
            arr = pygame.surfarray.array3d(surface).astype(np.float32)

            if brightness != 50:
                arr = arr * (brightness / 50.0)

            if contrast != 50:
                arr = (arr - 127.5) * (contrast / 50.0) + 127.5

            arr = np.clip(arr, 0, 255)

            if saturation != 50:
                grey = arr.mean(axis=2, keepdims=True)
                arr  = grey + (arr - grey) * (saturation / 50.0)
                arr  = np.clip(arr, 0, 255)

            if hue_shift != 50:
                angle = math.radians((hue_shift - 50) / 50.0 * 180.0)
                c, s  = math.cos(angle), math.sin(angle)
                k     = 1.0 / 3.0
                sq    = math.sqrt(k)
                r, g, b = arr[:,:,0], arr[:,:,1], arr[:,:,2]
                arr[:,:,0] = np.clip(r*(c+k*(1-c))+g*(k*(1-c)-sq*s)+b*(k*(1-c)+sq*s), 0, 255)
                arr[:,:,1] = np.clip(r*(k*(1-c)+sq*s)+g*(c+k*(1-c))+b*(k*(1-c)-sq*s), 0, 255)
                arr[:,:,2] = np.clip(r*(k*(1-c)-sq*s)+g*(k*(1-c)+sq*s)+b*(c+k*(1-c)), 0, 255)

            arr = arr.astype(np.uint8)

            if sharpness > 50:
                strength = (sharpness - 50) / 50.0
                blurred  = arr.astype(np.float32)
                blurred[1:-1, 1:-1] = (
                    arr[:-2,:-2]+arr[1:-1,:-2]+arr[2:,:-2]+
                    arr[:-2,1:-1]+arr[1:-1,1:-1]+arr[2:,1:-1]+
                    arr[:-2,2:]+arr[1:-1,2:]+arr[2:,2:]
                ) / 9.0
                arr = np.clip(arr.astype(np.float32) +
                              strength * (arr.astype(np.float32) - blurred),
                              0, 255).astype(np.uint8)

            return pygame.surfarray.make_surface(arr)

        except Exception as e:
            _log_warn_throttled("crt_filter", f"[CRT FILTER] {e}")
            return surface


class PixelArtScaler:
    """Edge-preserving 2x upscale (Scale2x/AdvMAME2x/EPX) of the core's native-resolution frame, applied before the final stretch."""

    def __init__(self):
        self._cache_key = None
        self._cache_surf = None

    @staticmethod
    def _scale2x_pass(arr):
        """One 2x pass. arr: (H, W, 3) uint8 -> (2H, 2W, 3) uint8."""
        h, w = arr.shape[0], arr.shape[1]
        packed = (arr[:, :, 0].astype(np.uint32) << 16
                  | arr[:, :, 1].astype(np.uint32) << 8
                  | arr[:, :, 2].astype(np.uint32))
        padded = np.pad(packed, ((1, 1), (1, 1)), mode="edge")
        C = padded[1:-1, 1:-1]
        B = padded[0:-2, 1:-1]
        H = padded[2:, 1:-1]
        D = padded[1:-1, 0:-2]
        F = padded[1:-1, 2:]

        gate = (B != H) & (D != F)
        out_packed = np.empty((h * 2, w * 2), dtype=np.uint32)
        out_packed[0::2, 0::2] = np.where(gate & (D == B), D, C)
        out_packed[0::2, 1::2] = np.where(gate & (B == F), B, C)
        out_packed[1::2, 0::2] = np.where(gate & (D == H), D, C)
        out_packed[1::2, 1::2] = np.where(gate & (F == H), F, C)

        out = np.empty((h * 2, w * 2, 3), dtype=np.uint8)
        out[:, :, 0] = (out_packed >> 16) & 0xFF
        out[:, :, 1] = (out_packed >> 8) & 0xFF
        out[:, :, 2] = out_packed & 0xFF
        return out

    def apply(self, surface, factor=2):
        """Return `surface` scaled by `factor` (2 or 4, other values fall back to 2) using Scale2x, cached by source-surface identity and factor."""
        if factor not in (2, 4):
            factor = 2
        cache_key = (id(surface), factor)
        if self._cache_key == cache_key and self._cache_surf is not None:
            return self._cache_surf
        try:
            arr = pygame.surfarray.array3d(surface)
            arr = arr.transpose(1, 0, 2)
            out = self._scale2x_pass(arr)
            if factor == 4:
                out = self._scale2x_pass(out)
            out_surf = pygame.surfarray.make_surface(out.transpose(1, 0, 2))
            self._cache_key = cache_key
            self._cache_surf = out_surf
            return out_surf
        except Exception as e:
            _log_warn_throttled("pixel_art_scaler", f"[PIXEL SCALER] {e}")
            return surface


# WARNING: the fallback number below must match LIBRETRO_PIXEL_ART_SCALE_FACTOR in performance_governor.py; it is used only when that module fails to import.
PIXEL_ART_SCALER_DEFAULT_FACTOR = _governor.LIBRETRO_PIXEL_ART_SCALE_FACTOR if _governor is not None else 2


# ============================================================================
# SECTION: Core wrapper
# ============================================================================


# WARNING: the fallback number below must match CORE_LOG_INFO_MAX in performance_governor.py; it is used only when that module fails to import.
CORE_LOG_INFO_MAX = int(getattr(_governor, "CORE_LOG_INFO_MAX", 300)) if _governor is not None else 300
# WARNING: the fallback number below must match GAME_GPU_NO_PICTURE_SECONDS in performance_governor.py; it is used only when that module fails to import.
GAME_GPU_NO_PICTURE_SECONDS = float(getattr(_governor, "GAME_GPU_NO_PICTURE_SECONDS", 10.0)) if _governor is not None else 10.0
# WARNING: the fallback number below must match GAME_GPU_D3D11_GIVE_UP_SECONDS in performance_governor.py; it is used only when that module fails to import.
GAME_GPU_D3D11_GIVE_UP_SECONDS = float(getattr(_governor, "GAME_GPU_D3D11_GIVE_UP_SECONDS", 3.0)) if _governor is not None else 3.0
# WARNING: owner 2026-12-03, send_logs21: the PS2 core took the DirectX 11 device and then said "GS: no device could be created on the frontend's context (type 7); there will be no picture"; a core that hands over no frame on DirectX 11 is started again on OpenGL, and its later games this session start on OpenGL (file names of those cores).
_D3D11_GAVE_UP = set()
# WARNING: the fallback number below must match GAME_END_CHECK_SECONDS in performance_governor.py; it is used only when that module fails to import.
# WARNING: the fallback name below must match GAME_GPU_GAVE_UP_FILE in performance_governor.py; it is used only when that module fails to import.
GAME_GPU_GAVE_UP_FILE = str(getattr(_governor, "GAME_GPU_GAVE_UP_FILE", "retro_tv_renderer.json")) if _governor is not None else "retro_tv_renderer.json"
# WARNING: owner 2026-12-03: the list a core is written down in when it draws nothing on DirectX 11; a list kept under the old name ("d3d11_drew_nothing") was written on the feature level 11.1 device, which the PS2 core could not draw on, so it is not read and those cores try DirectX 11 again.
GAME_GPU_GAVE_UP_KEY = "d3d11_drew_nothing_at_11_0"
GAME_END_CHECK_SECONDS = float(getattr(_governor, "GAME_END_CHECK_SECONDS", 5.0)) if _governor is not None else 5.0


def _process_thread_count():
    """How many threads this process has (a core's own threads included), or None when it cannot be read."""
    try:
        import psutil
        return psutil.Process(os.getpid()).num_threads()
    except Exception as count_error:
        _log_swallowed("libretro_core: counting the process's threads", count_error)
        return None


def _log_after_core_end(core_name, threads_at_load):
    """GameEndCheck timer, GAME_END_CHECK_SECONDS after a core was unloaded: one line with the process's threads now and when the core was loaded, and the CPU it used over the next second."""
    # WARNING: owner 2026-12-03, send_logs23: "even after closing ps2, app continued to be laggy in menu"
    try:
        import psutil
        process = psutil.Process(os.getpid())
        process.cpu_percent(None)
        time.sleep(_wait_s("WAIT_LIBRETRO_CORE_LOG_AFTER_CORE_END_SLEEP", 1.0))
        cpu = process.cpu_percent(None)
        threads = process.num_threads()
    except Exception as check_error:
        log.warning("[GAME END] %s: the process could not be measured after the core was unloaded: %s", core_name, check_error)
        return
    log.info("[GAME END] %.0f s after %s was unloaded: %d thread(s) in the process (%s when it was loaded), the app used %.0f%% of one core over the next second",
             GAME_END_CHECK_SECONDS, core_name, threads, threads_at_load if threads_at_load is not None else "unknown", cpu)
_snprintf = None


def _format_core_log(fmt, args):
    """A core's printf-style log line written out by the C library's snprintf with the callback's eight raw arguments; the format as it stands when it has more conversions than that or a %n."""
    global _snprintf
    raw = fmt.decode("utf-8", "replace")
    conversions = raw.replace("%%", "").count("%")
    if conversions == 0:
        return raw
    if conversions > RETRO_LOG_ARGS or "%n" in raw:
        return raw
    try:
        if _snprintf is None:
            libc = ctypes.cdll.msvcrt if sys.platform == "win32" else ctypes.CDLL(None)
            _snprintf = libc._snprintf if sys.platform == "win32" else libc.snprintf
        buf = ctypes.create_string_buffer(2048)
        _snprintf(buf, 2047, fmt, *[ctypes.c_void_p(a) for a in args])
        return buf.value.decode("utf-8", "replace")
    except Exception as e:
        _log_swallowed("_format_core_log: writing out a core's log line", e)
        return raw


class _NoScope:
    """LibretroCore._hw_scope() for a core that draws on the CPU: a `with` block that does nothing."""

    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


class LibretroCore:

    # ========================================================================
    # SECTION: Setup & core loading
    # ========================================================================

    def __init__(self, dll_path, system_dir, save_dir, create_system_dir=True):
        self.dll_path      = dll_path
        self.system_dir    = system_dir
        self.save_dir      = save_dir
        self._create_system_dir = create_system_dir
        self.active_profile = 1
        self._profile_save_dir = os.path.join(self.save_dir, "profile1")

        self._dll       = None
        self._rom_path  = ""
        self._loaded    = False
        self._initialized = False
        self._frozen    = False
        self._crashed   = ""
        # WARNING: owner 2026-12-17 ("make sure everything says what it should when an error goes off"): why the last load or save state failed, so the banner names the real cause.
        self.load_failure = ""
        self.state_failure = ""
        self._pixel_fmt = RETRO_PIXEL_FORMAT_XRGB8888

        self._vid_surface     = None
        self._raw_vid_surface = None
        self._picture_wanted = True
        self._hw_unread = None

        self._fps         = 60.0
        self._sample_rate = 32768.0
        self._base_w      = 240
        self._aspect      = 0.0
        self._base_h      = 160
        self._need_fullpath = False

        self._audio  = LibretroAudio()
        self._input  = LibretroInputManager()
        self._crt    = CRTFilter()
        self._pixel_scaler = PixelArtScaler()

        self._volume = 100
        self._muted  = False

        self._sys_dir_b  = b""
        self._save_dir_b = b""

        self._disk_control  = None
        # WARNING: _disc_data_ref and _rom_data_ref keep the core's raw buffers alive; dropping them frees memory the core still reads.
        self._disc_data_ref = None
        self._rom_data_ref  = None

        # WARNING: the ctypes callback refs below must stay referenced or the core calls freed callbacks.
        self._cb_env   = None
        self._cb_vid   = None
        self._cb_aud   = None
        self._cb_audb  = None
        self._cb_inp   = None
        self._cb_inps  = None

        self._core_variables = {}
        self._var_dirty      = False
        self._option_info    = {}
        # WARNING: the core keeps the log callback's address; it must stay referenced until the core is unloaded.
        self._cb_log         = RETRO_LOG_CB(self._core_log)
        self._log_struct     = ctypes.c_void_p(ctypes.cast(self._cb_log, ctypes.c_void_p).value)
        self._log_state      = {"info": 0, "last": None, "repeats": 0}
        self.hle_bios_trouble = None
        self._env_unanswered = set()

        self._controller_info = None
        self._multitap_hub_port = None

        self._rom_load_ts        = None
        self._first_nonblack_ts  = None

        # WARNING: a core that draws with the graphics card holds the context's callbacks or interface (inside _hw_ctx) and calls the two functions it handed over (_hw_reset, _hw_destroy); all stay referenced until the core is unloaded.
        self._hw_ctx          = None
        self._hw_reset    = None
        self._hw_destroy  = None
        self._hw_ready    = False
        self._hw_failed   = ""
        self._force_opengl = False
        self._pending_state = None
        self._state_slot_loaded = None
        self._audio_calls = 0
        self._hw_watch    = {"since": 0.0, "runs": 0, "calls": 0, "dupes": 0, "frames": 0, "unbound": 0, "said": False}
        self._max_w       = 0
        self._max_h       = 0


    def load_dll(self):
        """Load and initialise the core DLL. Returns True on success."""
        if not os.path.exists(self.dll_path):
            log.warning(f"[LIBRETRO] DLL not found: {self.dll_path}")
            return False

        try:
            dll_dir = os.path.dirname(self.dll_path)
            if sys.platform == "win32" and dll_dir and hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(dll_dir)
                except Exception as e:
                    log.warning("add_dll_directory(%s) failed (core DLL load may fail next if it needs bundled dependencies): %s", dll_dir, e)
            self._dll = ctypes.CDLL(self.dll_path)
            log.info("[LIBRETRO] Loaded: %s", os.path.basename(self.dll_path))
            self._threads_at_load = _process_thread_count()
        except Exception as e:
            log.warning(f"[LIBRETRO] DLL load failed: {e}")
            return False

        self._setup_prototypes()
        self._register_callbacks()

        self._initialized = False
        try:
            self._dll.retro_init()
            self._initialized = True
        except Exception as e:
            log.warning(f"[LIBRETRO] retro_init() failed: {e}")
            # WARNING: a core that failed to start must still be freed, or its .dll stays locked until the app quits.
            self.unload()
            return False

        self._need_fullpath = False
        _core_name = "unknown"
        _core_version = "unknown"
        try:
            info = retro_system_info()
            self._dll.retro_get_system_info(ctypes.byref(info))
            self._need_fullpath = bool(info.need_fullpath)
            if info.library_name:
                _core_name = info.library_name.decode("utf-8", "replace")
            if info.library_version:
                _core_version = info.library_version.decode("utf-8", "replace")
        except Exception as e:
            log.warning("retro_get_system_info failed (assuming need_fullpath=False): %s", e)
        log.info("[LIBRETRO] Core loaded: %s v%s (%s) -- %sx%s @ %.1ffps, "
                 "audio %sHz, need_fullpath=%s",
                 _core_name, _core_version, os.path.basename(self.dll_path),
                 self._base_w, self._base_h, self._fps,
                 int(self._sample_rate), self._need_fullpath)
        return True

    def _setup_prototypes(self):
        dll = self._dll
        dll.retro_set_environment.argtypes        = [RETRO_ENVIRONMENT_CB];     dll.retro_set_environment.restype        = None
        dll.retro_set_video_refresh.argtypes      = [RETRO_VIDEO_REFRESH_CB];   dll.retro_set_video_refresh.restype      = None
        dll.retro_set_audio_sample.argtypes       = [RETRO_AUDIO_SAMPLE_CB];    dll.retro_set_audio_sample.restype       = None
        dll.retro_set_audio_sample_batch.argtypes = [RETRO_AUDIO_SAMPLE_BATCH_CB]; dll.retro_set_audio_sample_batch.restype = None
        dll.retro_set_input_poll.argtypes         = [RETRO_INPUT_POLL_CB];      dll.retro_set_input_poll.restype         = None
        dll.retro_set_input_state.argtypes        = [RETRO_INPUT_STATE_CB];     dll.retro_set_input_state.restype        = None
        dll.retro_init.argtypes                   = [];    dll.retro_init.restype  = None
        dll.retro_deinit.argtypes                 = [];    dll.retro_deinit.restype = None
        dll.retro_get_system_av_info.argtypes     = [ctypes.POINTER(retro_system_av_info)]; dll.retro_get_system_av_info.restype = None
        dll.retro_get_system_info.argtypes        = [ctypes.POINTER(retro_system_info)]; dll.retro_get_system_info.restype = None
        dll.retro_run.argtypes                    = [];    dll.retro_run.restype   = None
        dll.retro_reset.argtypes                  = [];    dll.retro_reset.restype = None
        dll.retro_serialize_size.argtypes         = [];    dll.retro_serialize_size.restype = ctypes.c_size_t
        dll.retro_serialize.argtypes              = [ctypes.c_void_p, ctypes.c_size_t]; dll.retro_serialize.restype = ctypes.c_bool
        dll.retro_unserialize.argtypes            = [ctypes.c_void_p, ctypes.c_size_t]; dll.retro_unserialize.restype = ctypes.c_bool
        dll.retro_load_game.argtypes              = [ctypes.POINTER(retro_game_info)]; dll.retro_load_game.restype = ctypes.c_bool
        dll.retro_unload_game.argtypes            = [];    dll.retro_unload_game.restype = None
        dll.retro_set_controller_port_device.argtypes = [ctypes.c_uint, ctypes.c_uint]; dll.retro_set_controller_port_device.restype = None
        dll.retro_get_memory_data.argtypes        = [ctypes.c_uint]; dll.retro_get_memory_data.restype = ctypes.c_void_p
        dll.retro_get_memory_size.argtypes        = [ctypes.c_uint]; dll.retro_get_memory_size.restype = ctypes.c_size_t

    def _register_callbacks(self):
        self._cb_env  = RETRO_ENVIRONMENT_CB(self._cb_environment)
        self._cb_vid  = RETRO_VIDEO_REFRESH_CB(self._cb_video_refresh)
        self._cb_aud  = RETRO_AUDIO_SAMPLE_CB(self._cb_audio_sample)
        self._cb_audb = RETRO_AUDIO_SAMPLE_BATCH_CB(self._cb_audio_batch)
        self._cb_inp  = RETRO_INPUT_POLL_CB(self._cb_input_poll)
        self._cb_inps = RETRO_INPUT_STATE_CB(self._cb_input_state)
        self._dll.retro_set_environment(self._cb_env)
        self._dll.retro_set_video_refresh(self._cb_vid)
        self._dll.retro_set_audio_sample(self._cb_aud)
        self._dll.retro_set_audio_sample_batch(self._cb_audb)
        self._dll.retro_set_input_poll(self._cb_inp)
        self._dll.retro_set_input_state(self._cb_inps)

    def _read_av_info(self):
        try:
            av = retro_system_av_info()
            self._dll.retro_get_system_av_info(ctypes.byref(av))
            if av.timing.fps > 0:          self._fps         = av.timing.fps
            if av.timing.sample_rate > 0:  self._sample_rate = av.timing.sample_rate
            if av.geometry.base_width:     self._base_w      = av.geometry.base_width
            if av.geometry.base_height:    self._base_h      = av.geometry.base_height
            if av.geometry.aspect_ratio > 0: self._aspect    = float(av.geometry.aspect_ratio)
            if av.geometry.max_width and av.geometry.max_height:
                self._max_w, self._max_h = av.geometry.max_width, av.geometry.max_height
        except Exception as e:
            log.warning("_read_av_info: retro_get_system_av_info failed, keeping previous fps/sample_rate/geometry values: %s", e)


    def _parse_controller_info(self, data):
        infos = []
        arr = ctypes.cast(data, ctypes.POINTER(retro_controller_info))
        for port in range(64):
            info = arr[port]
            if not info.types:
                break
            types = []
            for i in range(info.num_types):
                desc = info.types[i]
                name = desc.desc.decode("utf-8", "ignore") if desc.desc else f"type_{desc.id}"
                types.append((name, desc.id))
            infos.append(types)
        return infos

    # ========================================================================
    # SECTION: Core callbacks
    # ========================================================================

    def _cb_environment(self, cmd, data):
        try:
            if cmd == RETRO_ENVIRONMENT_SET_PIXEL_FORMAT:
                fmt = ctypes.cast(data, ctypes.POINTER(ctypes.c_int)).contents.value
                self._pixel_fmt = fmt
                return True
            elif cmd == RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY:
                if self._create_system_dir:
                    os.makedirs(self.system_dir, exist_ok=True)
                self._sys_dir_b = self.system_dir.encode("utf-8")
                ctypes.cast(data, ctypes.POINTER(ctypes.c_char_p))[0] = self._sys_dir_b
                return True
            elif cmd == RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY:
                os.makedirs(self._profile_save_dir, exist_ok=True)
                self._save_dir_b = self._profile_save_dir.encode("utf-8")
                ctypes.cast(data, ctypes.POINTER(ctypes.c_char_p))[0] = self._save_dir_b
                return True
            elif cmd == RETRO_ENVIRONMENT_GET_CAN_DUPE:
                ctypes.cast(data, ctypes.POINTER(ctypes.c_bool))[0] = True
                return True
            elif cmd == RETRO_ENVIRONMENT_GET_VARIABLE:
                var_ptr = ctypes.cast(data, ctypes.POINTER(retro_variable))
                key_b = var_ptr[0].key
                key   = key_b.decode("utf-8", "ignore") if key_b else None
                if key is not None and key in self._core_variables:
                    var_ptr[0].value = self._core_variables[key]
                    return True
                var_ptr[0].value = None
                return False
            elif cmd == RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE:
                ctypes.cast(data, ctypes.POINTER(ctypes.c_bool))[0] = self._var_dirty
                self._var_dirty = False
                return True
            elif cmd == RETRO_ENVIRONMENT_GET_LANGUAGE:
                ctypes.cast(data, ctypes.POINTER(ctypes.c_uint))[0] = RETRO_LANGUAGE_ENGLISH
                return True
            elif cmd == RETRO_ENVIRONMENT_GET_CORE_OPTIONS_VERSION:
                ctypes.cast(data, ctypes.POINTER(ctypes.c_uint))[0] = 0
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_DISK_CONTROL_INTERFACE:
                # WARNING: Wine test 2026-12-17 (Genesis Plus GX with Aladdin): a core takes its disc swap back with no interface (NULL) when the game is a cartridge; it was read as a fault and the old interface kept.
                if not data:
                    self._disk_control = None
                    log.info("[LIBRETRO] The core has no disc swap for this game")
                    return True
                try:
                    dc_struct = ctypes.cast(
                        data, ctypes.POINTER(retro_disk_control_callback)).contents
                    self._disk_control = dc_struct
                    log.info("[LIBRETRO] Disk control interface registered; live disc swap available")
                except Exception as e:
                    log.warning(f"[LIBRETRO] Failed to read disk control interface: {e}")
                    self._disk_control = None
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_SYSTEM_AV_INFO:
                try:
                    av = ctypes.cast(data, ctypes.POINTER(retro_system_av_info)).contents
                    if av.timing.fps > 0:
                        self._fps = av.timing.fps
                    if av.timing.sample_rate > 0:
                        self._sample_rate = av.timing.sample_rate
                        self._audio.set_sample_rate(av.timing.sample_rate)
                    if av.geometry.base_width:
                        self._base_w = av.geometry.base_width
                    if av.geometry.base_height:
                        self._base_h = av.geometry.base_height
                    if av.geometry.aspect_ratio > 0:
                        self._aspect = float(av.geometry.aspect_ratio)
                    if av.geometry.max_width and av.geometry.max_height:
                        self._max_w, self._max_h = av.geometry.max_width, av.geometry.max_height
                except Exception as e:
                    log.warning(f"[LIBRETRO ENV] SET_SYSTEM_AV_INFO read failed: {e}")
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_CONTROLLER_INFO:
                try:
                    self._controller_info = self._parse_controller_info(data)
                except Exception as e:
                    log.warning(f"[LIBRETRO ENV] SET_CONTROLLER_INFO read failed "
                          f"(falling back to forcing RETRO_DEVICE_JOYPAD on every "
                          f"port at load time): {e}")
                    self._controller_info = None
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_VARIABLES:
                try:
                    arr = ctypes.cast(data, ctypes.POINTER(retro_variable))
                    i = 0
                    while arr[i].key:
                        key = arr[i].key.decode("utf-8", "ignore")
                        raw = arr[i].value.decode("utf-8", "ignore") if arr[i].value else ""
                        default = raw.split(";", 1)[-1].strip().split("|", 1)[0].strip()
                        if key and key not in self._core_variables and default:
                            self._core_variables[key] = default.encode("utf-8")
                        if key and ";" in raw:
                            self._note_option(key, raw.split(";", 1)[0].strip(),
                                              [v.strip() for v in raw.split(";", 1)[1].split("|") if v.strip()], default)
                        i += 1
                except Exception as e:
                    log.warning(f"[LIBRETRO ENV] SET_VARIABLES parse failed: {e}")
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_CORE_OPTIONS:
                try:
                    arr = ctypes.cast(data, ctypes.POINTER(retro_core_option_definition))
                    i = 0
                    while arr[i].key:
                        key = arr[i].key.decode("utf-8", "ignore")
                        default_b = arr[i].default_value
                        if default_b:
                            default = default_b.decode("utf-8", "ignore")
                        elif arr[i].values[0].value:
                            default = arr[i].values[0].value.decode("utf-8", "ignore")
                        else:
                            default = ""
                        if key and key not in self._core_variables and default:
                            self._core_variables[key] = default.encode("utf-8")
                        if key:
                            self._note_option(key, (arr[i].desc or b"").decode("utf-8", "ignore"), self._option_values(arr[i].values), default)
                        i += 1
                except Exception as e:
                    log.warning(f"[LIBRETRO ENV] SET_CORE_OPTIONS parse failed: {e}")
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_CORE_OPTIONS_V2:
                try:
                    opts = ctypes.cast(data, ctypes.POINTER(retro_core_options_v2)).contents
                    defs = opts.definitions
                    i = 0
                    while defs[i].key:
                        key = defs[i].key.decode("utf-8", "ignore")
                        default_b = defs[i].default_value
                        if default_b:
                            default = default_b.decode("utf-8", "ignore")
                        elif defs[i].values[0].value:
                            default = defs[i].values[0].value.decode("utf-8", "ignore")
                        else:
                            default = ""
                        if key and key not in self._core_variables and default:
                            self._core_variables[key] = default.encode("utf-8")
                        if key:
                            self._note_option(key, (defs[i].desc or b"").decode("utf-8", "ignore"), self._option_values(defs[i].values), default)
                        i += 1
                except Exception as e:
                    log.warning(f"[LIBRETRO ENV] SET_CORE_OPTIONS_V2 parse failed: {e}")
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_HW_RENDER:
                return self._set_hw_render(data)
            elif cmd == RETRO_ENVIRONMENT_GET_PREFERRED_HW_RENDER:
                preferred = self._preferred_hw()
                if preferred is None:
                    return False
                ctypes.cast(data, ctypes.POINTER(ctypes.c_uint))[0] = preferred
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_HW_SHARED_CONTEXT:
                return libretro_gl is not None
            elif cmd == RETRO_ENVIRONMENT_GET_HW_RENDER_INTERFACE:
                address = self._hw_ctx.interface_address() if (self._hw_ctx is not None and hasattr(self._hw_ctx, "interface_address")) else 0
                if not address:
                    return False
                ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0] = address
                return True
            elif cmd == RETRO_ENVIRONMENT_SET_HW_RENDER_CONTEXT_NEGOTIATION_INTERFACE:
                return False
            elif cmd == RETRO_ENVIRONMENT_SET_GEOMETRY:
                try:
                    geo = ctypes.cast(data, ctypes.POINTER(retro_game_geometry)).contents
                    if geo.base_width:
                        self._base_w = geo.base_width
                    if geo.base_height:
                        self._base_h = geo.base_height
                    if geo.aspect_ratio > 0:
                        self._aspect = float(geo.aspect_ratio)
                except Exception as e:
                    log.warning(f"[LIBRETRO ENV] SET_GEOMETRY read failed: {e}")
                return True
            elif cmd in (RETRO_ENVIRONMENT_SET_SUPPORT_NO_GAME, RETRO_ENVIRONMENT_SET_PERFORMANCE_LEVEL):
                return True
            elif cmd == RETRO_ENVIRONMENT_GET_LOG_INTERFACE:
                ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0] = self._log_struct.value
                return True
            elif cmd in (RETRO_ENVIRONMENT_SET_MESSAGE, RETRO_ENVIRONMENT_SET_MESSAGE_EXT):
                text = ctypes.cast(data, ctypes.POINTER(retro_message)).contents.msg if data else None
                text = text.decode("utf-8", "replace").strip() if text else ""
                if text and text != self._log_state.get("message"):
                    self._log_state["message"] = text
                    log.warning("[CORE MESSAGE] %s: %s", os.path.basename(self.dll_path), text)
                return True
            elif cmd not in self._env_unanswered:
                # WARNING: owner 2026-12-03 (send_logs19, a PS2 game with no picture and no sound, and nothing in the log): each environment command the app does not answer is named once per core, so a core waiting on one shows in the log.
                self._env_unanswered.add(cmd)
                log.info("[LIBRETRO ENV] %s asked for environment command %d (%s); not answered", os.path.basename(self.dll_path),
                         cmd & 0xFFFF, ENVIRONMENT_NAMES.get(cmd, ENVIRONMENT_NAMES.get(cmd & 0xFFFF, "unknown")))
        except Exception as e:
            _log_warn_throttled("env_cb_cmd_failed", f"[LIBRETRO ENV] cmd={cmd}: {e}")
        return False

    def _core_log(self, level, fmt, *args):
        """The core's own log lines: warnings and errors as warnings, information lines up to CORE_LOG_INFO_MAX a game, debug lines left out; a line the core repeats word for word is written once with a count."""
        try:
            if level <= 0 or not fmt:
                return
            text = _format_core_log(fmt, args).strip()
            if not text:
                return
            state = self._log_state
            if text == state["last"]:
                state["repeats"] += 1
                return
            name = os.path.basename(self.dll_path)
            if state["repeats"]:
                log.info("[CORE LOG] %s: (the line above repeated %d more time(s))", name, state["repeats"])
            state["last"], state["repeats"] = text, 0
            if self.hle_bios_trouble is None and _is_hle_bios_trouble(level, text):
                self.hle_bios_trouble = text
                log.warning("[LIBRETRO] %s: the core's built-in BIOS cannot do what this game asks (%s); the game needs the real BIOS", name, text)
            if level >= 2:
                log.warning("[CORE LOG] %s %s: %s", name, RETRO_LOG_LEVEL_NAMES.get(level, "error"), text)
                return
            state["info"] += 1
            if state["info"] <= CORE_LOG_INFO_MAX:
                log.info("[CORE LOG] %s: %s", name, text)
            elif state["info"] == CORE_LOG_INFO_MAX + 1:
                log.info("[CORE LOG] %s: %d information lines written; later ones are left out (its warnings and errors are still written)", name, CORE_LOG_INFO_MAX)
        except Exception as e:
            _log_warn_throttled("core_log", "[CORE LOG] a line from the core could not be written: %s" % e)

    # WARNING: the fallback number below must match LIBRETRO_MAX_FRAME_DIM in performance_governor.py; it is used only when that module fails to import.
    _MAX_FRAME_DIM   = _governor.LIBRETRO_MAX_FRAME_DIM if _governor is not None else 4096
    _MAX_FRAME_PITCH = _MAX_FRAME_DIM * 4
    _MAX_FRAME_BYTES = 64 * 1024 * 1024

    # ========================================================================
    # SECTION: Graphics-card drawing (RETRO_ENVIRONMENT_SET_HW_RENDER)
    # ========================================================================

    def _d3d11_offered(self):
        """True when DirectX 11 is offered to this game: Windows, no DirectX 11 device has failed this session, and this game was not started again on OpenGL."""
        return (libretro_d3d11 is not None and libretro_d3d11.available() and not self._force_opengl
                and not self._d3d11_gave_up_before(os.path.basename(self.dll_path)))

    def _preferred_hw(self):
        """The drawing kind answered to GET_PREFERRED_HW_RENDER: DirectX 11 where it is offered (every Windows 10 and 11 PC has it), else OpenGL core; None when neither can be made."""
        # WARNING: owner 2026-12-02 ("proceed with recommended"): DirectX 11 first, its drivers being the most reliable on Windows, with OpenGL as the fallback (_restart_on_opengl).
        if self._d3d11_offered():
            return libretro_d3d11.RETRO_HW_CONTEXT_D3D11
        if libretro_gl is not None:
            return libretro_gl.RETRO_HW_CONTEXT_OPENGL_CORE
        return None

    def _set_hw_render(self, data):
        """The core asks to draw with the graphics card: an OpenGL request, or a DirectX 11 one where DirectX 11 is offered, is taken (the context itself is made on the screen thread before the first frame) and, for OpenGL, the two functions the core needs are handed back; any other kind is refused, so the core can ask for another."""
        req = ctypes.cast(data, ctypes.POINTER(retro_hw_render_callback)).contents
        kind = libretro_gl.CONTEXT_NAMES.get(req.context_type, "type %d" % req.context_type) if libretro_gl is not None else "type %d" % req.context_type
        is_d3d11 = libretro_d3d11 is not None and req.context_type == libretro_d3d11.RETRO_HW_CONTEXT_D3D11 and req.version_major in (0, 11)
        if is_d3d11 and not self._d3d11_offered():
            log.info("[GAME GPU] %s asked to draw with %s %d.%d: refused (%s)", os.path.basename(self.dll_path), kind, req.version_major, req.version_minor,
                     "this game was started again on OpenGL" if self._force_opengl else libretro_d3d11.unavailable_reason())
            return False
        if not is_d3d11 and (libretro_gl is None or req.context_type not in libretro_gl.SUPPORTED_CONTEXTS):
            log.info("[GAME GPU] %s asked to draw with %s %d.%d: refused (only DirectX 11 and OpenGL are offered)",
                     os.path.basename(self.dll_path), kind, req.version_major, req.version_minor)
            return False
        if self._hw_ctx is not None:
            self._drop_hw("the core asked again")
        if is_d3d11:
            ctx = libretro_d3d11.D3D11Context(req.context_type, req.version_major, req.version_minor, req.depth, req.stencil, req.bottom_left_origin)
        else:
            ctx = libretro_gl.GLContext(req.context_type, req.version_major, req.version_minor, req.depth, req.stencil, req.bottom_left_origin)
            req.get_current_framebuffer = ctypes.cast(ctx.get_current_framebuffer_cb, ctypes.c_void_p).value
            req.get_proc_address = ctypes.cast(ctx.get_proc_address_cb, ctypes.c_void_p).value
        self._hw_ctx = ctx
        self._hw_reset = RETRO_HW_CONTEXT_CB(req.context_reset) if req.context_reset else None
        self._hw_destroy = RETRO_HW_CONTEXT_CB(req.context_destroy) if req.context_destroy else None
        self._hw_ready = False
        self._hw_failed = ""
        log.info("[GAME GPU] %s asked to draw with %s: taken", os.path.basename(self.dll_path), ctx.describe_request())
        return True

    def crashed(self):
        """Why the core faulted while running the game; empty while it has not."""
        return self._crashed

    def gpu_failed(self):
        """Why the core's graphics-card drawing could not start; empty when it did or was never asked for."""
        return self._hw_failed

    def _hw_scope(self):
        """A `with` block in which the core's OpenGL context is current on this thread, when the core draws with one and it is ready; otherwise a block that does nothing."""
        if self._hw_ctx is not None and self._hw_ready:
            return self._hw_ctx.using()
        return _NoScope()

    def _start_hw(self):
        """Makes the core's OpenGL context and the picture it draws into, then tells the core (its context_reset); runs on the thread that runs the first frame. True when the core can draw."""
        if self._hw_ready:
            return True
        if self._hw_failed:
            return False
        ctx = self._hw_ctx
        if not ctx.create():
            if libretro_d3d11 is not None and isinstance(ctx, libretro_d3d11.D3D11Context):
                if self._restart_on_opengl():
                    return self._start_hw()
                self._hw_failed = self._hw_failed or "no DirectX 11 device and no OpenGL to fall back to: %s" % libretro_d3d11.unavailable_reason()
                return False
            self._hw_failed = "no OpenGL context: %s" % (libretro_gl.last_reason() or "the graphics driver refused it")
            return False
        width = self._max_w or self._base_w
        height = self._max_h or self._base_h
        try:
            with ctx.using():
                if not ctx.ensure_framebuffer(width, height):
                    self._hw_failed = "the %dx%d picture the core draws into could not be made" % (width, height)
                    return False
                if self._hw_reset is not None:
                    self._hw_reset()
        except Exception as e:
            self._hw_failed = "starting the core's drawing failed: %s" % e
            log.warning("[GAME GPU] %s", self._hw_failed)
            return False
        self._hw_ready = True
        self._hw_watch.update(since=time.monotonic(), runs=0, calls=0, dupes=0, frames=0, unbound=0, said=False)
        log.info("[GAME GPU] %s draws with the graphics card (%s)", os.path.basename(self.dll_path), ctx.info)
        self._load_pending_state()
        return True

    def _load_pending_state(self):
        """A save asked for before the core's drawing started is loaded now, once the core has its context."""
        # WARNING: owner 2026-12-03, send_logs21: the PS2 state loaded before its device was made was rejected, "GS block rejected"
        slot, self._pending_state = self._pending_state, None
        if slot is None:
            return
        if self.load_state(slot):
            log.info("[LIBRETRO] the save of slot %s was loaded once the core's drawing started", slot)

    def _give_up_on_d3d11(self):
        """A core on DirectX 11 handed over no frame in GAME_GPU_D3D11_GIVE_UP_SECONDS: the core is shut down and its .dll freed (its saves written first), then loaded fresh with only OpenGL offered, the game loaded again, and the save loaded at the start loaded again once it draws; the core is written down in its system folder so its later games start on OpenGL."""
        # WARNING: owner 2026-12-03, send_logs26: after the 2.5.6 restart on OpenGL the PS2 core ran 2.5 ms a frame, never read the controller and handed over only repeats: unloading the game and loading it again in the same running core left PCSX2 without a running game, and the first run's sound stream was never stopped ("audio was worse and skippy"); the core is now shut down and loaded fresh.
        name = os.path.basename(self.dll_path)
        path = self._rom_path
        slot = self._state_slot_loaded
        _D3D11_GAVE_UP.add(name)
        self._write_d3d11_gave_up(name)
        log.warning("[GAME GPU] %s: no frame handed over in %.0f s on DirectX 11, so the core is loaded fresh and %s started again with OpenGL (its later games start on OpenGL)",
                    name, GAME_GPU_D3D11_GIVE_UP_SECONDS, os.path.basename(path))
        self._force_opengl = True
        self.unload()
        if not self.load_dll():
            self._hw_failed = "the core could not be loaded again for OpenGL"
            log.warning("[GAME GPU] %s: %s", name, self._hw_failed)
            return
        if not self.load_rom(path):
            self._hw_failed = "the game could not be started again with OpenGL"
            log.warning("[GAME GPU] %s: %s", name, self._hw_failed)
            return
        if self._hw_ctx is None or (libretro_d3d11 is not None and isinstance(self._hw_ctx, libretro_d3d11.D3D11Context)):
            log.warning("[GAME GPU] %s: the core did not ask for OpenGL when started again", name)
        self._pending_state = slot
        self._state_slot_loaded = slot

    def _d3d11_gave_up_file(self):
        """The file in the core's system folder that lists the cores that drew nothing on DirectX 11."""
        return os.path.join(self.system_dir, GAME_GPU_GAVE_UP_FILE)

    def _d3d11_gave_up_before(self, name):
        """True when this core drew nothing on DirectX 11 before, this session or an earlier one."""
        if name in _D3D11_GAVE_UP:
            return True
        try:
            with open(self._d3d11_gave_up_file(), "r", encoding="utf-8") as fh:
                listed = json.load(fh).get(GAME_GPU_GAVE_UP_KEY, [])
        except FileNotFoundError:
            # WARNING: the normal end: no core of this console has failed on DirectX 11.
            return False
        except Exception as read_error:
            _log_swallowed("libretro_core: reading %s" % GAME_GPU_GAVE_UP_FILE, read_error)
            return False
        if name in listed:
            _D3D11_GAVE_UP.add(name)
            return True
        return False

    def _write_d3d11_gave_up(self, name):
        """Adds the core to the list in its system folder."""
        path = self._d3d11_gave_up_file()
        try:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except FileNotFoundError:
                # WARNING: the normal end: the file is not there (yet); it is treated as empty.
                data = {}
            listed = sorted(set(data.get(GAME_GPU_GAVE_UP_KEY, [])) | {name})
            data[GAME_GPU_GAVE_UP_KEY] = listed
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
        except Exception as write_error:
            log.warning("[GAME GPU] %s: writing down that it draws nothing on DirectX 11 failed (%s): %s", name, path, write_error)

    def _watch_hw_frames(self):
        """Once, GAME_GPU_NO_PICTURE_SECONDS after the core started drawing with no picture read: what the core handed over in that time."""
        # WARNING: owner 2026-12-03, send_logs19: a PS2 game ran with no picture and no sound
        watch = self._hw_watch
        watch["runs"] += 1
        if watch["said"] or watch["frames"] or time.monotonic() - watch["since"] < GAME_GPU_NO_PICTURE_SECONDS:
            return
        watch["said"] = True
        log.warning("[GAME GPU] %s: no picture in %.0f s of running (%d frame(s) run; the core handed over %d frame(s): %d repeat(s) of the last one, "
                    "%d with no picture bound to read; %d sound call(s))", os.path.basename(self.dll_path), GAME_GPU_NO_PICTURE_SECONDS, watch["runs"],
                    watch["calls"], watch["dupes"], watch["unbound"], self._audio_calls)

    def _restart_on_opengl(self):
        """DirectX 11 could not start for this game: the core is shut down and loaded fresh with only OpenGL offered, and the game loaded again. True when the core then asked for OpenGL."""
        path = self._rom_path
        name = os.path.basename(self.dll_path)
        log.warning("[GAME GPU] %s: DirectX 11 could not start, so %s is started again with OpenGL (%s)", name, os.path.basename(path), libretro_d3d11.unavailable_reason())
        self._force_opengl = True
        self._free_hw("DirectX 11 could not start")
        # WARNING: owner 2026-12-03, send_logs26: a game loaded again in the same running core may not run (PCSX2); the core is shut down and loaded fresh, as in _give_up_on_d3d11.
        self.unload()
        if not self.load_dll():
            self._hw_failed = "the core could not be loaded again for OpenGL"
            log.warning("[GAME GPU] %s: %s", name, self._hw_failed)
            return False
        if not self.load_rom(path):
            self._hw_failed = "the game could not be started again with OpenGL"
            log.warning("[GAME GPU] %s: %s", name, self._hw_failed)
            return False
        if self._hw_ctx is None or (libretro_d3d11 is not None and isinstance(self._hw_ctx, libretro_d3d11.D3D11Context)):
            self._hw_failed = "the core did not ask for OpenGL when started again"
            log.warning("[GAME GPU] %s: %s", name, self._hw_failed)
            return False
        return True

    def _drop_hw(self, why, then=None):
        """Tells the core its context is going (its context_destroy), runs `then` (the game's unload) while the context is still current, the order RetroArch uses, and frees the context; with no graphics-card drawing, only runs `then`."""
        ctx = self._hw_ctx
        if ctx is None or not self._hw_ready:
            if then is not None:
                then()
            if ctx is not None:
                self._free_hw(why)
            return
        try:
            with ctx.using():
                if self._hw_destroy is not None:
                    try:
                        self._hw_destroy()
                    except Exception as e:
                        log.warning("[GAME GPU] the core's context_destroy failed (%s): %s", why, e)
                if then is not None:
                    then()
        except OSError as e:
            log.warning("[GAME GPU] the context could not be made current to end the core's drawing (%s): %s", why, e)
            if then is not None:
                then()
        self._free_hw(why)

    def _free_hw(self, why):
        """Frees the core's OpenGL context and forgets the functions the core handed over."""
        ctx = self._hw_ctx
        if ctx is None:
            return
        try:
            ctx.destroy()
        except Exception as e:
            log.warning("[GAME GPU] freeing the context failed (%s): %s", why, e)
        log.info("[GAME GPU] %s: graphics-card drawing ended (%s)", os.path.basename(self.dll_path), why)
        self._hw_ctx = None
        self._hw_unread = None
        self._hw_reset = None
        self._hw_destroy = None
        self._hw_ready = False

    def _read_hw_frame(self, width, height):
        """The finished graphics-card picture as XRGB8888 rows, sized width x height; the framebuffer grows first when the core drew more than it holds next frame."""
        ctx = self._hw_ctx
        if getattr(ctx, "grows", True) and (width > ctx.size[0] or height > ctx.size[1]):
            _log_warn_throttled("gpu_frame_larger", "[GAME GPU] the core drew %dx%d into a %dx%d picture; it is made larger for the next frame" % (width, height, ctx.size[0], ctx.size[1]))
            self._max_w, self._max_h = max(width, self._max_w), max(height, self._max_h)
        return ctx.read_frame(width, height)

    def _read_unread_hw_frame(self):
        """The newest picture a catch-up frame drew and nobody read, as XRGB8888 rows; None when there is none."""
        size, self._hw_unread = self._hw_unread, None
        if size is None:
            return None
        read_kept = getattr(self._hw_ctx, "read_kept", None)
        if read_kept is not None and getattr(self._hw_ctx, "can_keep", True):
            return read_kept()
        return self._read_hw_frame(size[0], size[1])

    def _cb_video_refresh(self, data, width, height, pitch):
        _t0 = time.perf_counter()
        try:
            self._cb_video_refresh_impl(data, width, height, pitch)
        finally:
            GAME_FRAME_TIMER.add("video_cb", (time.perf_counter() - _t0) * 1000.0)

    def _cb_video_refresh_impl(self, data, width, height, pitch):
        if self._hw_ctx is not None:
            self._hw_watch["calls"] += 1
            if data is None:
                self._hw_watch["dupes"] += 1
        hw_rows = None
        if data is None:
            if not (self._picture_wanted and self._hw_ctx is not None and self._hw_unread is not None):
                return
            # WARNING: the shown frame repeated the last picture, but a catch-up frame before it drew a new one that was not read; that one is read now so it is not lost.
            try:
                hw_rows = self._read_unread_hw_frame()
            except Exception as e:
                _log_warn_throttled("gpu_frame_read", "[GAME GPU] the finished picture could not be read: %s" % e)
                return
            if hw_rows is None:
                return
            height, width = hw_rows.shape[0], hw_rows.shape[1]
            pitch = width * 4
        elif self._hw_ctx is not None and data == RETRO_HW_FRAME_BUFFER_VALID and not self._picture_wanted:
            # WARNING: owner 2026-12-03 (the PS2 ran at about 10 pictures a second): a catch-up frame's picture is never shown, so it is not read back to the CPU; DirectX 11, and OpenGL with pixel buffers, still keep it on the graphics card, where it is the picture shown one frame late.
            try:
                if (getattr(self._hw_ctx, "keep_frame", None) is not None and getattr(self._hw_ctx, "can_keep", True)
                        and self._hw_ctx.keep_frame(int(width), int(height)) is None):
                    self._hw_watch["unbound"] += 1
                    return
            except Exception as e:
                _log_warn_throttled("gpu_frame_keep", "[GAME GPU] a catch-up picture could not be kept on the graphics card: %s" % e)
                return
            self._hw_watch["frames"] += 1
            self._hw_unread = (int(width), int(height))
            return
        elif self._hw_ctx is not None and data == RETRO_HW_FRAME_BUFFER_VALID:
            self._hw_unread = None
            try:
                hw_rows = self._read_hw_frame(int(width), int(height))
            except Exception as e:
                _log_warn_throttled("gpu_frame_read", "[GAME GPU] the finished picture could not be read: %s" % e)
                return
            if hw_rows is None:
                self._hw_watch["unbound"] += 1
                return
            self._hw_watch["frames"] += 1
            height, width = hw_rows.shape[0], hw_rows.shape[1]
            pitch = width * 4
        try:
            width, height, pitch = int(width), int(height), int(pitch)
        except (TypeError, ValueError):
            _log_warn_throttled("video_cb_bad_geometry", "[LIBRETRO VIDEO] non-integer frame geometry from core")
            return
        if width <= 0 or height <= 0 or pitch <= 0:
            _log_warn_throttled("video_cb_bad_geometry", f"[LIBRETRO VIDEO] non-positive frame geometry w={width} h={height} pitch={pitch}")
            return
        _bytes_per_pixel = 4 if (hw_rows is not None or self._pixel_fmt == RETRO_PIXEL_FORMAT_XRGB8888) else 2
        if (width > self._MAX_FRAME_DIM or height > self._MAX_FRAME_DIM
                or pitch > self._MAX_FRAME_PITCH or pitch < width * _bytes_per_pixel):
            _log_warn_throttled("video_cb_bad_geometry", f"[LIBRETRO VIDEO] frame geometry out of bounds w={width} h={height} pitch={pitch}")
            return
        if height * pitch > self._MAX_FRAME_BYTES:
            _log_warn_throttled("video_cb_bad_geometry", f"[LIBRETRO VIDEO] frame size exceeds cap w={width} h={height} pitch={pitch}")
            return
        try:
            if hw_rows is not None or self._pixel_fmt == RETRO_PIXEL_FORMAT_XRGB8888:
                if hw_rows is not None:
                    arr = hw_rows.reshape((height, pitch))
                else:
                    total = height * pitch
                    raw   = (ctypes.c_uint8 * total).from_address(
                        ctypes.cast(data, ctypes.c_void_p).value)
                    arr   = np.frombuffer(raw, dtype=np.uint8).reshape((height, pitch))
                # WARNING: owner 2026-12-03 (the PS2 ran at about 10 pictures a second): the XRGB8888 rows go into the picture in one copy (a surface whose bytes are blue, green, red, unused); splitting and joining the colours copied a 2x PS2 picture about five times.
                rows = arr[:height, :width * 4].view(np.uint32)
                if self._rom_load_ts is not None and self._first_nonblack_ts is None:
                    if int(arr[:height, :width * 4].reshape((height, width, 4))[:, :, :3].max()) > 8:
                        self._first_nonblack_ts = time.time()
                surface = pygame.Surface((width, height), 0, 32, _XRGB8888_MASKS)
                pixels = pygame.surfarray.pixels2d(surface)
                try:
                    pixels[...] = rows.T
                finally:
                    del pixels
                self._base_w = width
                self._base_h = height
                self._raw_vid_surface = surface
                self._vid_surface = self._raw_vid_surface
                return

            elif self._pixel_fmt == RETRO_PIXEL_FORMAT_RGB565:
                total  = height * pitch
                raw    = (ctypes.c_uint8 * total).from_address(
                    ctypes.cast(data, ctypes.c_void_p).value)
                shorts = np.frombuffer(raw, dtype=np.uint16).reshape((height, pitch//2))[:height,:width]
                r = (((shorts >> 11) & 0x1F) * 255 // 31).astype(np.uint8)
                g = (((shorts >> 5)  & 0x3F) * 255 // 63).astype(np.uint8)
                b = ((shorts         & 0x1F) * 255 // 31).astype(np.uint8)
                rgb = np.stack([r, g, b], axis=2)

            elif self._pixel_fmt == RETRO_PIXEL_FORMAT_0RGB1555:
                total  = height * pitch
                raw    = (ctypes.c_uint8 * total).from_address(
                    ctypes.cast(data, ctypes.c_void_p).value)
                shorts = np.frombuffer(raw, dtype=np.uint16).reshape((height, pitch//2))[:height,:width]
                r = (((shorts >> 10) & 0x1F) * 255 // 31).astype(np.uint8)
                g = (((shorts >> 5)  & 0x1F) * 255 // 31).astype(np.uint8)
                b = ((shorts         & 0x1F) * 255 // 31).astype(np.uint8)
                rgb = np.stack([r, g, b], axis=2)
            else:
                return

            if self._rom_load_ts is not None:
                if self._first_nonblack_ts is None:
                    if int(rgb.max()) > 8:
                        self._first_nonblack_ts = time.time()

            self._base_w = width
            self._base_h = height
            self._raw_vid_surface = pygame.surfarray.make_surface(
                np.ascontiguousarray(rgb.transpose(1, 0, 2)))
            self._vid_surface = self._raw_vid_surface
    
        except Exception as e:
            _log_warn_throttled("video_cb", f"[LIBRETRO VIDEO] {e}")

    def _cb_audio_sample(self, left, right):
        self._audio_calls += 1
        pair = np.array([[left, right]], dtype=np.int16)
        with self._audio._buf_lock:
            self._audio._in_blocks.append(pair)
            self._audio._in_count += 1
            while self._audio._in_count > self._audio.MAX_OUT * 3 and len(self._audio._in_blocks) > 1:
                dropped = self._audio._in_blocks.popleft()
                self._audio._in_count -= len(dropped)

    def _cb_audio_batch(self, data, frames):
        self._audio_calls += 1
        _t0 = time.perf_counter()
        try:
            return self._audio.push_samples(data, frames)
        finally:
            GAME_FRAME_TIMER.add("audio_cb", (time.perf_counter() - _t0) * 1000.0)

    def _cb_input_poll(self):
        """No-op: input state is filled in by game_deck._poll_libretro_input()."""

    def _cb_input_state(self, port, device, index, btn_id):
        if device == RETRO_DEVICE_JOYPAD:
            # WARNING: owner 2026-12-03 (the PS2 took no button): a core may read every button at once with RETRO_DEVICE_ID_JOYPAD_MASK without asking GET_INPUT_BITMASKS first (the PS2 core does); answered as one button it read 0, so no button ever reached the game.
            if btn_id == RETRO_DEVICE_ID_JOYPAD_MASK:
                return self._input.get_button_mask(port)
            return self._input.get_button(port, btn_id)
        if device == RETRO_DEVICE_ANALOG:
            return self._input.get_analog(port, index, btn_id)
        return 0

    # ========================================================================
    # SECTION: ROM loading & controller ports
    # ========================================================================

    def load_rom(self, rom_path):
        """Load a ROM file. Returns True on success."""
        GAME_FRAME_TIMER.new_session()
        self.hle_bios_trouble = None
        self._hle_bios_banner_shown = False
        self._rom_load_ts       = time.time()
        self._first_nonblack_ts = None
        self.load_failure = ""
        if not os.path.exists(rom_path):
            log.warning(f"[LIBRETRO] ROM not found: {rom_path}")
            self.load_failure = "missing"
            return False
        if self._dll is None:
            log.warning("[LIBRETRO] Call load_dll() first")
            self.load_failure = "no_core"
            return False

        try:
            _disk_size = os.path.getsize(rom_path)
        except OSError as _swallowed_error:
            _log_swallowed("LibretroCore.load_rom: _disk_size = os.path.getsize(rom_path)", _swallowed_error)
            _disk_size = -1

        if self._need_fullpath:
            rom_path_for_core = rom_path.replace("\\", "/")
            rom_data = None
            c_data = None
            gi = retro_game_info()
            gi.path = rom_path_for_core.encode()
            gi.data = None
            gi.size = 0
            gi.meta = None
        else:
            try:
                with open(rom_path, "rb") as f:
                    rom_data = f.read()
            except Exception as e:
                log.warning(f"[LIBRETRO] Cannot read ROM: {e}")
                self.load_failure = "unreadable"
                return False

            c_data = (ctypes.c_uint8 * len(rom_data)).from_buffer_copy(rom_data)
            gi     = retro_game_info()
            gi.path = rom_path.encode()
            gi.data = ctypes.cast(c_data, ctypes.c_void_p)
            gi.size = len(rom_data)
            gi.meta = None

        try:
            ok = self._dll.retro_load_game(ctypes.byref(gi))
        except Exception as e:
            log.warning(f"[LIBRETRO] retro_load_game() failed: {e}")
            log.warning(f"[LIBRETRO] Crash context — path={rom_path!r}  "
                  f"need_fullpath={self._need_fullpath}  disk_size={_disk_size:,} B")
            self.load_failure = "crashed"
            if isinstance(e, OSError):
                # WARNING: a Windows fault inside the core while it loads leaves it as broken as one while it runs; it is never called again.
                self._crashed = str(e) or e.__class__.__name__
            return False

        if not ok:
            log.warning("[LIBRETRO] Core rejected the ROM")
            log.warning(f"[LIBRETRO] retro_load_game() returned False — the core refused the "
                  f"file. Common causes: wrong ROM region/format, missing BIOS in "
                  f"system_dir='{self.system_dir}', or the file is still an archive.")
            self.load_failure = "rejected"
            return False

        self._rom_path    = rom_path
        # WARNING: keep this reference alive so the core's pointer doesn't dangle.
        self._rom_data_ref = c_data

        self._read_av_info()
        self._audio = LibretroAudio(int(self._sample_rate))
        self._audio.set_volume(self._volume)
        self._audio.set_muted(self._muted)

        self._multitap_hub_port = None
        self._negotiate_controller_ports()

        os.makedirs(self.save_dir, exist_ok=True)
        self._loaded = True
        self._frozen = False
        self._crashed = ""

        self._migrate_stray_save_file(rom_path)
        self.load_sram()

        log.info("[LIBRETRO] ROM loaded: %s  %s×%s @ %.1ffps", os.path.basename(rom_path), self._base_w, self._base_h, self._fps)
        return True

    def _pick_plain_joypad_id(self, types):
        # WARNING: owner 2026-12-04 ("fix all controllers to work as they should"): a pad type named in GAME_PORT_DEVICE_NAMES (the PSX cores' DualShock, which has the two sticks and L3 and R3) is taken over the plain pad when the core offers it.
        wanted = [n.lower() for n in getattr(_governor, "GAME_PORT_DEVICE_NAMES", ())] if _governor is not None else []
        for want in wanted:
            for name, tid in types:
                if name.lower() == want:
                    return tid
        for _, tid in types:
            if tid == RETRO_DEVICE_JOYPAD:
                return tid
        for _, tid in types:
            if (tid & RETRO_DEVICE_MASK) == RETRO_DEVICE_JOYPAD:
                return tid
        for name, tid in types:
            lname = name.lower()
            if any(k in lname for k in ("retropad", "gamepad", "joypad", "standard", "pad")):
                return tid
        return types[0][1] if types else RETRO_DEVICE_JOYPAD

    def _negotiate_controller_ports(self):
        self._multitap_hub_candidates = {}
        info = self._controller_info
        for _port in range(4):
            types = info[_port] if info and _port < len(info) else None
            if types:
                for name, tid in types:
                    lname = name.lower()
                    if ("multitap" in lname or "multi-tap" in lname or "multi tap" in lname
                            or ("tap" in lname and "player" in lname)):
                        self._multitap_hub_candidates[_port] = (name, tid)
                dev_id = self._pick_plain_joypad_id(types)
                if _port == 0:
                    log.info("[LIBRETRO] controller ports use the core's \"%s\" pad", next((n for n, t in types if t == dev_id), dev_id))
            else:
                dev_id = RETRO_DEVICE_JOYPAD
            try:
                self._dll.retro_set_controller_port_device(_port, dev_id)
            except Exception as e:
                log.warning("retro_set_controller_port_device(%d, %d) failed "
                             "(core may not recognize input on this port for "
                             "this session): %s", _port, dev_id, e)

    def multitap_available(self):
        return bool(getattr(self, "_multitap_hub_candidates", None))

    def multitap_active(self):
        return getattr(self, "_multitap_hub_port", None) is not None

    def enable_multitap(self, hub_port=None):
        candidates = getattr(self, "_multitap_hub_candidates", None)
        if not candidates:
            return False
        if hub_port is None:
            hub_port = next(iter(candidates))
        if hub_port not in candidates:
            return False
        if self._multitap_hub_port == hub_port:
            return True
        name, dev_id = candidates[hub_port]
        try:
            self._dll.retro_set_controller_port_device(hub_port, dev_id)
        except Exception as e:
            log.warning("enable_multitap: retro_set_controller_port_device(%d, %d) failed: %s",
                        hub_port, dev_id, e)
            return False
        self._multitap_hub_port = hub_port
        return True

    def disable_multitap(self):
        if self._multitap_hub_port is None:
            return
        port = self._multitap_hub_port
        try:
            self._dll.retro_set_controller_port_device(port, RETRO_DEVICE_JOYPAD)
        except Exception as e:
            log.warning("disable_multitap: retro_set_controller_port_device(%d) failed: %s", port, e)
        self._multitap_hub_port = None

    # ========================================================================
    # SECTION: Disc change & unload
    # ========================================================================

    def change_disc(self, new_disc_path):
        if self._disk_control is None:
            log.warning("[LIBRETRO] Core has no disk control interface — cannot swap discs live")
            return False
        if not os.path.exists(new_disc_path):
            log.warning(f"[LIBRETRO] Disc image not found: {new_disc_path}")
            return False

        try:
            with open(new_disc_path, "rb") as f:
                disc_data = f.read()
        except Exception as e:
            log.warning(f"[LIBRETRO] Cannot read disc image: {e}")
            return False

        c_data = (ctypes.c_uint8 * len(disc_data)).from_buffer_copy(disc_data)
        gi     = retro_game_info()
        gi.path = new_disc_path.encode()
        gi.data = ctypes.cast(c_data, ctypes.c_void_p)
        gi.size = len(disc_data)
        gi.meta = None
        self._disc_data_ref = c_data

        dc = self._disk_control
        try:
            dc.set_eject_state(True)
            ok = bool(dc.replace_image_index(0, ctypes.byref(gi)))
            dc.set_eject_state(False)
        except Exception as e:
            log.warning(f"[LIBRETRO] Disc swap failed: {e}")
            return False

        if ok:
            self._rom_path = new_disc_path
            log.info("[LIBRETRO] Disc changed live: %s", os.path.basename(new_disc_path))
        else:
            log.warning("[LIBRETRO] Core rejected the replacement disc image")
        return ok

    def unload(self):
        """Shuts the core down and frees its .dll: the game is unloaded when one is loaded, retro_deinit runs only for a core that finished retro_init, and the .dll handle is always released, so a ROM that failed to load never leaves the core locked."""
        if self._dll is None:
            return
        if self._crashed:
            # WARNING: owner 2026-12-17: a core that crashed is never called again (unloading its game or shutting it down could fault inside broken memory and take the whole program down); its .dll is freed, so the next launch loads it fresh.
            log.warning("[LIBRETRO] The crashed core is freed without being called again")
            self._loaded = False
            self._initialized = False
        if self._loaded:
            # WARNING: save SRAM before the core and its memory buffer are released.
            self.save_sram()
            try:
                self._drop_hw("the core was unloaded", then=self._dll.retro_unload_game)
            except Exception as e:
                log.warning(f"[LIBRETRO] Unload error (unload game): {e}")
        if self._crashed:
            if self._hw_ctx is not None:
                self._free_hw("the core crashed")
        else:
            self._drop_hw("the core was unloaded")
        if getattr(self, "_initialized", False):
            try:
                self._dll.retro_deinit()
            except Exception as e:
                log.warning(f"[LIBRETRO] Unload error (deinit): {e}")
        try:
            self._audio.stop()
        except Exception as e:
            log.warning(f"[LIBRETRO] Unload: stopping the core's sound failed: {e}")
        self._loaded = False
        self._initialized = False
        _free_dll_handle(self._dll)
        self._dll    = None
        log.info("[LIBRETRO] Core unloaded.")
        _after = threading.Timer(GAME_END_CHECK_SECONDS, _log_after_core_end, args=(os.path.basename(self.dll_path), getattr(self, "_threads_at_load", None)))
        _after.daemon = True
        _after.name = "GameEndCheck"
        _after.name = "GameEndCheck"
        _after.start()

    def unload_game(self):
        if not self._loaded or self._dll is None:
            return
        # WARNING: save SRAM before the game and its memory buffer are released.
        self.save_sram()
        try:
            self._drop_hw("the game was unloaded", then=self._dll.retro_unload_game)
        except Exception as e:
            log.warning(f"[LIBRETRO] unload_game error: {e}")
        self._drop_hw("the game was unloaded")
        self._audio.stop()
        self._loaded = False
        self._frozen = False
        self._disk_control = None
        self._rom_data_ref = None
        self._disc_data_ref = None
        self._pending_state = None
        self._state_slot_loaded = None
        log.info("[LIBRETRO] Game unloaded (core still initialized).")

    # ========================================================================
    # SECTION: Frame loop & playback state
    # ========================================================================

    def run_frame(self, crt_cfg=None, pixel_cfg=None, shown=True):
        """Runs one frame of the game; shown=False for a catch-up frame whose picture is not shown, so a graphics-card picture is not read back for it."""
        self._picture_wanted = bool(shown)
        if not self._loaded or self._frozen or self._crashed or self._dll is None:
            return self._vid_surface

        if self._hw_ctx is not None and not self._start_hw():
            _log_warn_throttled("gpu_not_ready", "[GAME GPU] %s cannot draw: %s" % (os.path.basename(self.dll_path), self._hw_failed))
            return self._vid_surface
        _t0 = time.perf_counter()
        try:
            with self._hw_scope():
                if self._hw_ctx is not None and self._hw_ctx.grows and (self._max_w, self._max_h) != self._hw_ctx.size and self._max_w and self._max_h:
                    self._hw_ctx.ensure_framebuffer(self._max_w, self._max_h)
                try:
                    self._dll.retro_run()
                except OSError as e:
                    # WARNING: owner 2026-12-17 ("if it crashes, its not coming back up, why are we waiting 20 secs"): a Windows fault inside the core (an access violation and the like) leaves its memory broken, so the core is never run again and the game deck closes the game.
                    self._crashed = str(e) or e.__class__.__name__
                    log.error("[LIBRETRO] %s crashed in retro_run(): %s", os.path.basename(self.dll_path), self._crashed)
                    return self._vid_surface
            if self._hw_ready:
                self._watch_hw_frames()
                if (not self._hw_watch["calls"] and libretro_d3d11 is not None and isinstance(self._hw_ctx, libretro_d3d11.D3D11Context)
                        and time.monotonic() - self._hw_watch["since"] >= GAME_GPU_D3D11_GIVE_UP_SECONDS):
                    self._give_up_on_d3d11()
                    return self._vid_surface

        except Exception as e:
            _log_warn_throttled("retro_run", f"[LIBRETRO] retro_run(): {e}")
            return self._vid_surface
        finally:
            GAME_FRAME_TIMER.add("core_run", (time.perf_counter() - _t0) * 1000.0)

        _t0 = time.perf_counter()
        self._audio.tick()
        GAME_FRAME_TIMER.add("audio_tick", (time.perf_counter() - _t0) * 1000.0)

        if self._raw_vid_surface and crt_cfg:
            if any(v != 50 for v in crt_cfg.values()):
                _t0 = time.perf_counter()
                self._vid_surface = self._crt.apply(
                    self._raw_vid_surface,
                    brightness=crt_cfg.get("brightness", 50),
                    contrast=crt_cfg.get("contrast",   50),
                    saturation=crt_cfg.get("saturation", 50),
                    sharpness=crt_cfg.get("sharpness",  50),
                    hue_shift=crt_cfg.get("hue_shift",  50),
                )
                GAME_FRAME_TIMER.add("color", (time.perf_counter() - _t0) * 1000.0)
            else:
                self._vid_surface = self._raw_vid_surface

        if pixel_cfg and pixel_cfg.get("enabled") and self._vid_surface is not None:
            _t0 = time.perf_counter()
            self._vid_surface = self._pixel_scaler.apply(
                self._vid_surface, factor=pixel_cfg.get("factor", PIXEL_ART_SCALER_DEFAULT_FACTOR))
            GAME_FRAME_TIMER.add("pixel", (time.perf_counter() - _t0) * 1000.0)

        return self._vid_surface

    def reprocess_current_frame(self, crt_cfg=None, pixel_cfg=None):
        if self._raw_vid_surface is None:
            return self._vid_surface
        if crt_cfg and any(v != 50 for v in crt_cfg.values()):
            self._vid_surface = self._crt.apply(
                self._raw_vid_surface,
                brightness=crt_cfg.get("brightness", 50),
                contrast=crt_cfg.get("contrast",   50),
                saturation=crt_cfg.get("saturation", 50),
                sharpness=crt_cfg.get("sharpness",  50),
                hue_shift=crt_cfg.get("hue_shift",  50),
            )
        else:
            self._vid_surface = self._raw_vid_surface
        if pixel_cfg and pixel_cfg.get("enabled") and self._vid_surface is not None:
            self._vid_surface = self._pixel_scaler.apply(
                self._vid_surface, factor=pixel_cfg.get("factor", PIXEL_ART_SCALER_DEFAULT_FACTOR))
        return self._vid_surface

    def get_surface(self):
        return self._vid_surface


    def freeze(self):
        if self._loaded and not self._frozen:
            self._frozen = True
            self._input.clear()
            self._audio.set_muted(True)

    def unfreeze(self, muted=False):
        if self._loaded and self._frozen:
            self._frozen = False
        if self._loaded:
            self._audio.set_muted(muted or self._muted)

    @property
    def is_frozen(self):  return self._frozen
    @property
    def is_loaded(self):  return self._loaded
    @property
    def has_visible_frame(self):
        return self._first_nonblack_ts is not None
    @property
    def fps(self):         return self._fps

    # ========================================================================
    # SECTION: Save profiles, SRAM & save states
    # ========================================================================

    def set_active_profile(self, profile_num):
        self.active_profile = int(profile_num)
        self._profile_save_dir = os.path.join(self.save_dir, f"profile{self.active_profile}")
        os.makedirs(self._profile_save_dir, exist_ok=True)
        log.info("[LIBRETRO] Active save profile set to %s", self.active_profile)

    def _state_path(self, slot):
        name = os.path.splitext(os.path.basename(self._rom_path))[0]
        os.makedirs(self._profile_save_dir, exist_ok=True)
        return os.path.join(self._profile_save_dir, f"{name}_slot{slot}.state")

    def _sram_path(self):
        name = os.path.splitext(os.path.basename(self._rom_path))[0]
        os.makedirs(self._profile_save_dir, exist_ok=True)
        return os.path.join(self._profile_save_dir, f"{name}.srm")

    def save_sram(self):
        if not self._loaded:
            return False
        if self._crashed:
            # WARNING: a core that faulted may hold broken memory; writing it would overwrite the player's good battery save.
            log.warning("[LIBRETRO] The battery save is not written: the core crashed")
            return False
        try:
            size = self._dll.retro_get_memory_size(RETRO_MEMORY_SAVE_RAM)
            if not size:
                return False
            ptr = self._dll.retro_get_memory_data(RETRO_MEMORY_SAVE_RAM)
            if not ptr:
                return False
            buf = (ctypes.c_uint8 * size).from_address(ptr)
            # WARNING: copy the data out before the pointer can move or be invalidated.
            data = bytes(buf)
            path = self._sram_path()
            _write_file_safely(path, data)
            return True
        except Exception as e:
            log.warning(f"[LIBRETRO] save_sram: {e}")
            return False

    def load_sram(self):
        if not self._loaded:
            return False
        path = self._sram_path()
        if not os.path.exists(path):
            return False
        try:
            with open(path, "rb") as f:
                data = f.read()
            if not data:
                return False
            size = self._dll.retro_get_memory_size(RETRO_MEMORY_SAVE_RAM)
            if not size:
                return False
            ptr = self._dll.retro_get_memory_data(RETRO_MEMORY_SAVE_RAM)
            if not ptr:
                return False
            n = min(len(data), size)
            ctypes.memmove(ptr, data, n)
            return True
        except Exception as e:
            log.warning(f"[LIBRETRO] load_sram: {e}")
            return False

    def _migrate_stray_save_file(self, rom_path):
        try:
            rom_dir  = os.path.dirname(rom_path)
            rom_name = os.path.splitext(os.path.basename(rom_path))[0]
            dest = self._sram_path()
            if os.path.exists(dest):
                # WARNING: never overwrite a profile's existing save.
                return
            for ext in (".sav", ".srm"):
                stray = os.path.join(rom_dir, rom_name + ext)
                if os.path.exists(stray):
                    import shutil
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    shutil.copyfile(stray, dest)
                    try:
                        os.rename(stray, stray + ".migrated")
                    except Exception as rename_err:
                        log.warning("Stray save migrated but couldn't rename original %s: %s", stray, rename_err)
                    return
        except Exception as e:
            log.warning("_migrate_stray_save_file failed for %s: %s", rom_path, e)

    def _serialize_state(self):
        """The core's state as bytes, or None when the core cannot give one."""
        with self._hw_scope():
            sz = self._dll.retro_serialize_size()
            if sz == 0:
                return None
            buf = (ctypes.c_uint8 * sz)()
            if not self._dll.retro_serialize(ctypes.cast(buf, ctypes.c_void_p), sz):
                return None
        return bytes(buf)

    def save_state(self, slot=0):
        self.state_failure = ""
        if not self._loaded or self._crashed:
            self.state_failure = "no_game"
            return False
        try:
            data = self._serialize_state()
        except Exception as e:
            log.warning(f"[LIBRETRO] save_state: the core could not give its state: {e}")
            data = None
        if data is None:
            self.state_failure = "unsupported"
            return False
        try:
            path = self._state_path(slot)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            # WARNING: a save made now is the newest; a background save still waiting for this file is dropped and one being written finishes first.
            _state_writer.cancel(path)
            with _state_write_lock:
                _write_file_safely(path, data)
            return True
        except Exception as e:
            log.warning(f"[LIBRETRO] save_state: {e}")
            self.state_failure = "write"
            return False

    def save_state_background(self, slot=0, attempts=8, retry_seconds=0.5, on_fail=None):
        """Takes the state now (the only part that must run on the thread that runs the core) and hands the writing to a background thread that tries again if the disk is busy; True when the state was taken."""
        if not self._loaded or self._crashed: return False
        try:
            data = self._serialize_state()
            if data is None: return False
            path = self._state_path(slot)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _state_writer.submit(path, data, attempts, retry_seconds, on_fail)
            return True
        except Exception as e:
            log.warning(f"[LIBRETRO] save_state_background: {e}")
            return False

    def _promote_leftover_state(self, path):
        """A complete temporary state left by a crash between its write and its rename becomes the state; an incomplete one is removed."""
        tmp_path = path + ".tmp"
        try:
            if not os.path.exists(tmp_path) or _state_writer.is_pending(path):
                return
            size = os.path.getsize(tmp_path)
            if (size > 0 and size == self._dll.retro_serialize_size()
                    and (not os.path.exists(path) or os.path.getmtime(tmp_path) >= os.path.getmtime(path))):
                with _state_write_lock:
                    os.replace(tmp_path, path)
                log.info("[LIBRETRO] recovered an unfinished state write: %s", os.path.basename(path))
            else:
                os.remove(tmp_path)
        except OSError as e:
            log.warning("[LIBRETRO] leftover state check failed: %s", e)

    def load_state(self, slot=0):
        self.state_failure = ""
        if not self._loaded or self._crashed:
            self.state_failure = "no_game"
            return False
        path = self._state_path(slot)
        self._promote_leftover_state(path)
        if not os.path.exists(path):
            self.state_failure = "missing"
            return False
        self._state_slot_loaded = slot
        if self._hw_ctx is not None and not self._hw_ready:
            self._pending_state = slot
            log.info("[LIBRETRO] the save of slot %s waits for the core's drawing to start", slot)
            return True
        try:
            with open(path, "rb") as f: data = f.read()
        except Exception as e:
            log.warning(f"[LIBRETRO] load_state: {e}")
            self.state_failure = "unreadable"
            return False
        try:
            buf = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
            with self._hw_scope():
                ok  = self._dll.retro_unserialize(ctypes.cast(buf, ctypes.c_void_p), len(data))
        except Exception as e:
            log.warning(f"[LIBRETRO] load_state: {e}")
            ok = False
        if not ok:
            log.warning("[LIBRETRO] State FAILED to load ← %s", os.path.basename(path))
            self.state_failure = "rejected"
        return bool(ok)

    def has_state(self, slot=0):
        if not self._loaded: return False
        path = self._state_path(slot)
        self._promote_leftover_state(path)
        return os.path.exists(path)

    def state_slots(self, count):
        """[(slot, time saved or None)] for slots 1..count of the game loaded, in the active profile."""
        if not self._loaded:
            return []
        found = []
        for slot in range(1, int(count) + 1):
            path = self._state_path(slot)
            self._promote_leftover_state(path)
            try:
                found.append((slot, os.path.getmtime(path)))
            except FileNotFoundError:
                # WARNING: the normal end: this slot has no save yet.
                found.append((slot, None))
            except OSError as caught_error:
                _log_swallowed("state_slots: reading the time of a save", caught_error)
                found.append((slot, None))
        return found

    def oldest_slot(self, count):
        """The slot a new save goes into when none is picked: the first empty one, else the one saved longest ago."""
        slots = self.state_slots(count)
        if not slots:
            return 1
        empty = [slot for slot, when in slots if when is None]
        return empty[0] if empty else min(slots, key=lambda item: item[1])[0]

    def newest_slot(self, count):
        """The slot saved most recently, or None when the game has no save in this profile."""
        saved = [(slot, when) for slot, when in self.state_slots(count) if when is not None]
        return max(saved, key=lambda item: item[1])[0] if saved else None

    # ========================================================================
    # SECTION: Audio pass-through & core variables
    # ========================================================================

    def set_volume(self, volume_pct):
        self._volume = volume_pct
        self._audio.set_volume(volume_pct)

    def set_muted(self, muted):
        self._muted = bool(muted)
        if not self._frozen:
            self._audio.set_muted(self._muted)


    def set_variable(self, key, value):
        self._core_variables[key] = str(value).encode("utf-8")

    def change_variable(self, key, value):
        """Changes one core option while a game runs: the core is told on its next GET_VARIABLE_UPDATE."""
        self._core_variables[key] = str(value).encode("utf-8")
        self._var_dirty = True

    def _note_option(self, key, label, values, default):
        """Keeps one option the core declared: its own name, its choices in the core's order, and its default."""
        if values:
            self._option_info[key] = {"label": label or key, "values": list(values), "default": default or values[0]}

    @staticmethod
    def _option_values(values):
        """The choices of a SET_CORE_OPTIONS definition, read up to the empty entry that ends them."""
        out = []
        for j in range(len(values)):
            if not values[j].value:
                break
            out.append(values[j].value.decode("utf-8", "ignore"))
        return out

    def option_info(self):
        """{key: {"label", "values", "default"}} of every option the core declared, in the core's own words."""
        return {k: dict(v, values=list(v["values"])) for k, v in self._option_info.items()}

    def prefer_opengl(self, on):
        """True: this core is offered OpenGL and not DirectX 11 (the Renderer core option)."""
        self._force_opengl = bool(on)


# ============================================================================
# SECTION: Core factory
# ============================================================================


# WARNING: these two must match BIOS_REQUIRED_CONSOLES and BIOS_SUBFOLDER in game_deck.py; a core looks for some BIOS files in a folder of its own under the system folder (Flycast system/dc, LRPS2 system/pcsx2/bios), so the system folder handed to it stays above that.
BIOS_REQUIRED_CONSOLES = {"PSX", "SEGACD", "LYNX", "SATURN", "DREAMCAST", "PS2"}
BIOS_SUBFOLDER = {"DREAMCAST": ("dc",), "PS2": ("pcsx2", "bios")}


def read_core_options(dll_path, system_dir, save_dir):
    """The options a core declares, read by loading it without a game (retro_init only) and freeing it again; {} when it cannot be loaded. Never call it for a core whose .dll a running game holds: retro_init would start that core again."""
    core = LibretroCore(dll_path, system_dir, save_dir, create_system_dir=False)
    try:
        if not core.load_dll():
            return {}
        return core.option_info()
    finally:
        core.unload()


def _remembered_file(saved, old_copy_folder):
    """Return the file a remembered setting points at: a full path where it sits, or an old bare name copied into old_copy_folder by earlier versions, else None."""
    if not saved:
        return None
    saved = str(saved)
    if os.path.isabs(saved):
        return saved if os.path.isfile(saved) else None
    if not old_copy_folder:
        return None
    try:
        for fname in os.listdir(old_copy_folder):
            if fname.lower() == saved.lower() and os.path.isfile(os.path.join(old_copy_folder, fname)):
                return os.path.join(old_copy_folder, fname)
    except FileNotFoundError:
        # WARNING: the normal end: this console has no folder of old copies.
        return None
    except OSError as caught_error:
        _log_swallowed("libretro_core: looking for an old copy of %s" % saved, caught_error)
        return None
    return None


def _is_hle_bios_trouble(level, text):
    """True for a line of a core's built-in (HLE) BIOS saying it cannot do what the game asks: Flycast's [REIOS] errors, and its warnings of a call it does not handle (GAME_HLE_BIOS_TROUBLE_WORDS)."""
    # WARNING: owner 2026-12-04 ("for known games that need a bios should show a need bios banner, can we tell which or a way to know it needs it when its launched"): Flycast keeps no list of the games its built-in BIOS cannot start; its [REIOS] lines are the only sign, so they are read as the game runs.
    if not text.startswith("[REIOS]") or level < 2:
        return False
    if level >= 3:
        return True
    words = getattr(_governor, "GAME_HLE_BIOS_TROUBLE_WORDS", ("unhandled", "unknown", "not handled")) if _governor is not None else ("unhandled", "unknown", "not handled")
    return any(w in text.lower() for w in words)


def _same_bytes(first, second):
    """True when both files hold the same bytes (sizes first, then the bytes in pieces)."""
    try:
        if os.path.getsize(first) != os.path.getsize(second):
            return False
        with open(first, "rb") as a, open(second, "rb") as b:
            while True:
                piece = a.read(1 << 20)
                if piece != b.read(1 << 20):
                    return False
                if not piece:
                    return True
    except FileNotFoundError:
        # WARNING: the normal end: the copy has not been made yet.
        return False
    except OSError as caught_error:
        _log_swallowed("libretro_core: comparing two BIOS files", caught_error)
        return False


def _place_bios_where_the_core_reads_it(console, dll_path, bios_path, system_dir):
    """A core that reads the console's BIOS under its own name and folder (GAME_CORE_BIOS_COPIES: Kronos system/kronos/saturn_bios.bin, Yabause and YabaSanshiro system/saturn_bios.bin) gets a copy of the BIOS picked for the console there, so it finds it; the copy is remembered for Clear BIOS. Never raises."""
    # WARNING: owner 2026-12-04 ("we would like it to actually find the file"): Scan For BIOS and Change Bios keep the Saturn BIOS under its own name in the console's system folder, where Beetle Saturn reads it; the other Saturn cores read only saturn_bios.bin, Kronos in its own folder.
    copies = getattr(_governor, "GAME_CORE_BIOS_COPIES", {}) if _governor is not None else {}
    core_name = os.path.basename(str(dll_path)).lower().replace("_libretro.dll", "")
    where = copies.get(console, {}).get(core_name)
    if where is None or not bios_path:
        return
    target = os.path.join(system_dir, *where)
    if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(bios_path)) or _same_bytes(bios_path, target):
        return
    try:
        import shutil
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(bios_path, target + ".part")
        os.replace(target + ".part", target)
    except OSError as caught_error:
        log.warning("[LIBRETRO] %s: the BIOS %s could not be copied to %s, where %s reads it: %s",
                    console, os.path.basename(bios_path), target, core_name, caught_error)
        return
    log.info("[LIBRETRO] %s: %s reads its BIOS as %s; %s copied there", console, core_name, os.path.relpath(target, system_dir), os.path.basename(bios_path))
    main_module = sys.modules.get("__main__")
    if main_module is not None and hasattr(main_module, "_record_tool_copies"):
        try:
            main_module._record_tool_copies([target])
        except Exception as caught_error:
            _log_swallowed("libretro_core: remembering the BIOS copy for Clear BIOS", caught_error)


def build_core_for_console(console, base_dir, preferred_name=None, preferred_bios_name=None):
    emu_dir    = os.path.join(base_dir, "assets", "cores", console)
    save_dir   = os.path.join(base_dir, "assets", "roms", console, "saves")
    needs_bios = console in BIOS_REQUIRED_CONSOLES

    system_dir = os.path.join(emu_dir, "system")

    dll_path = _remembered_file(preferred_name, emu_dir)
    if dll_path is None:
        log.warning(f"[LIBRETRO] {console}: core {preferred_name or '(none set)'} not found "
              f"-- add one with Select Core or Download Cores")
        return None

    bios_path = _remembered_file(preferred_bios_name, os.path.join(system_dir, *BIOS_SUBFOLDER.get(console, ()))) if needs_bios else None
    create_system_dir = needs_bios
    if bios_path is not None:
        system_dir = os.path.dirname(bios_path)
        for _ in BIOS_SUBFOLDER.get(console, ()):
            system_dir = os.path.dirname(system_dir)
        create_system_dir = False
    elif needs_bios:
        log.warning(f"[LIBRETRO] {console}: BIOS {preferred_bios_name or '(none set)'} not found "
              f"-- the core starts without one where it can; pick one with Change Bios or Scan For BIOS")

    _place_bios_where_the_core_reads_it(console, dll_path, bios_path, system_dir)

    core = LibretroCore(dll_path, system_dir, save_dir, create_system_dir=create_system_dir)

    if console == "PSX":
        _bios_choice = os.path.basename(bios_path) if bios_path else "HLE"
        core.set_variable("pcsx_rearmed_bios", _bios_choice)

    if not core.load_dll():
        return None

    return core


# ============================================================================
# SECTION: Exports
# ============================================================================
__all__ = [
    "LibretroCore", "LibretroAudio", "LibretroInputManager", "LibretroInputState",
    "CRTFilter", "PixelArtScaler", "build_core_for_console", "lr_id_for",
    "BIOS_REQUIRED_CONSOLES", "BIOS_SUBFOLDER",
    "RETRO_DEVICE_ID_JOYPAD_UP", "RETRO_DEVICE_ID_JOYPAD_DOWN",
    "RETRO_DEVICE_ID_JOYPAD_LEFT", "RETRO_DEVICE_ID_JOYPAD_RIGHT",
    "RETRO_DEVICE_INDEX_ANALOG_LEFT", "RETRO_DEVICE_ID_ANALOG_X", "RETRO_DEVICE_ID_ANALOG_Y",
]
