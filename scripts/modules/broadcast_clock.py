"""Single wall-clock authority for the TV scheduler and guide: monotonic-counted local time that follows the Windows clock by taking a small move of it up at the catch-up speed (never a jump or a freeze), and moves at once only for a clock that was set or a time zone or daylight-saving change."""
from __future__ import annotations

import datetime as _datetime
import logging as _logging
import threading as _threading
import time as _time

_log = _logging.getLogger("broadcast_clock")

# ============================================================================
# SECTION: Tunables & anchor state
# ============================================================================
# WARNING: every caller that needs "now" must use this module, not datetime.now(), so the scheduler and guide can never disagree.
# WARNING: the fallback numbers must match BROADCAST_CLOCK_* and CATCH_UP_SPEED_PERCENT in performance_governor.py; they are used only when that module fails to import.
try:
    import performance_governor as _governor

    _RESYNC_SECONDS = float(_governor.BROADCAST_CLOCK_RESYNC_SECONDS)
    _STEP_TOLERANCE_SECONDS = float(_governor.BROADCAST_CLOCK_STEP_TOLERANCE_SECONDS)
    _SLEW_MIN_SECONDS = float(getattr(_governor, "BROADCAST_CLOCK_SLEW_MIN_SECONDS", 0.05))
    _SLEW_RATE = float(_governor.CATCH_UP_SPEED_PERCENT) / 100.0
except Exception as _governor_error:
    _log.error("[BROADCAST CLOCK] the settings table could not be loaded, the clock uses its own values: %s", _governor_error)
    _RESYNC_SECONDS = 60.0
    _STEP_TOLERANCE_SECONDS = 2.0
    _SLEW_MIN_SECONDS = 0.05
    _SLEW_RATE = 0.02

_lock = _threading.Lock()
# WARNING: owner 2026-12-13 ("wouldnt it make more sense to slow down the clock and video together by 2% to catch up together vs one freezing and the other adjusted"): the clock is counted from _base at _mono_base; a move of the Windows clock from _SLEW_MIN_SECONDS (under two pictures; smaller ones join at once, unseen) to under _STEP_TOLERANCE_SECONDS found at a resync is not jumped to (and a step back is not frozen through): _slew_s of it is taken up at _SLEW_RATE from _slew_from, and the show on screen plays at slew_rate() meanwhile, so the picture and the clock move together.
_base = _datetime.datetime.now().astimezone()
_mono_base = _time.monotonic()
_last_resync = _mono_base
_raw_anchor = _time.time()
_mono_anchor = _mono_base
_offset_anchor = _time.localtime(_raw_anchor).tm_gmtoff
_slew_s = None
_slew_from = _mono_base
# WARNING: while a server's schedule is on screen this holds the server's UTC offset in seconds, and now() reads the time in that zone so every streaming computer cuts its days and blocks at the same moment as the server; None means this computer's own zone.
_server_utc_offset: int | None = None
# WARNING: owner 2026-11-18: while a server's schedule is on screen this holds how many seconds the server's clock is ahead of this computer's (negative when behind), and now() adds it so this computer airs on the server's time; None means this computer's own clock. The program moves it only by what the catch-up speed takes up, the learned drift, or at a channel change or a commercial break, never by a jump in the middle of a show.
_server_skew_s: float | None = None


# ============================================================================
# SECTION: Public API
# ============================================================================


def _wall_now():
    """The Windows clock as an aware local datetime."""
    return _datetime.datetime.now().astimezone()


def _taken_up(mono):
    """Seconds of the move being taken up that the clock has taken up by mono (signed)."""
    if not _slew_s:
        return 0.0
    done = _SLEW_RATE * max(0.0, mono - _slew_from)
    return _slew_s if done >= abs(_slew_s) else (done if _slew_s > 0 else -done)


def _local_at(mono):
    return _base + _datetime.timedelta(seconds=(mono - _mono_base) + _taken_up(mono))


def now() -> _datetime.datetime:
    """Returns the current local wall time as an aware datetime: counted on this computer's steady counter, following the Windows clock by taking a small move of it up at the catch-up speed; a clock that was set (a move of _STEP_TOLERANCE_SECONDS or more) or a time-zone change moves it at once."""
    global _base, _mono_base, _last_resync, _raw_anchor, _mono_anchor, _offset_anchor, _slew_s, _slew_from
    mono = _time.monotonic()
    raw = _time.time()
    current_offset = _time.localtime(raw).tm_gmtoff
    note = None
    with _lock:
        _stepped = abs((raw - _raw_anchor) - (mono - _mono_anchor)) >= _STEP_TOLERANCE_SECONDS
        _dst_changed = current_offset != _offset_anchor
        if _stepped or _dst_changed or mono - _last_resync >= _RESYNC_SECONDS:
            wall = _wall_now()
            counted = _local_at(mono)
            moved = (wall - counted).total_seconds()
            if abs(moved) < _SLEW_MIN_SECONDS and not (_stepped or _dst_changed):
                _base, _slew_s = wall, 0.0
            elif _stepped or _dst_changed or abs(moved) >= _STEP_TOLERANCE_SECONDS:
                _base, _slew_s = wall, 0.0
                if abs(moved) >= _SLEW_MIN_SECONDS or _dst_changed:
                    note = ("[BROADCAST CLOCK] the Windows clock moved %+.1f s at once (it was set, or the time zone or daylight saving changed); the airing clock moves with it", moved)
            else:
                _base, _slew_s = counted, moved
                note = ("[BROADCAST CLOCK] the Windows clock moved %+.3f s; the airing clock takes it up at %.0f%% %s over %.1f s, the show with it",
                        moved, _SLEW_RATE * 100.0, "faster" if moved > 0 else "slower", abs(moved) / _SLEW_RATE)
            _mono_base = mono
            _slew_from = mono
            _last_resync = mono
            _raw_anchor = raw
            _mono_anchor = mono
            _offset_anchor = current_offset
        result = _local_at(mono)
        if _server_skew_s:
            result = result + _datetime.timedelta(seconds=_server_skew_s)
        if _server_utc_offset is not None:
            result = result.astimezone(_datetime.timezone(_datetime.timedelta(seconds=_server_utc_offset)))
    if note is not None:
        _log.info(note[0], *note[1:])
    return result


def slew_rate() -> float:
    """The speed the clock runs at against this computer's counter right now: 1 plus or minus the catch-up speed while a small move of the Windows clock is being taken up, else 1; the show on screen plays at it so the picture and the clock move together."""
    mono = _time.monotonic()
    with _lock:
        if not _slew_s or _SLEW_RATE * max(0.0, mono - _slew_from) >= abs(_slew_s):
            return 1.0
        return 1.0 + _SLEW_RATE if _slew_s > 0 else 1.0 - _SLEW_RATE


def set_server_utc_offset(seconds) -> None:
    """Follows the zone of the server being streamed (seconds east of UTC); None goes back to this computer's own zone."""
    global _server_utc_offset
    new = None
    if seconds is not None:
        try:
            new = int(seconds)
        except (TypeError, ValueError) as _caught:
            _log.warning("[FAILURE] %s: %s: %s", "set_server_utc_offset: new = int(seconds)", type(_caught).__name__, _caught)
            return
        if abs(new) > 14 * 3600:
            return
    with _lock:
        if new != _server_utc_offset:
            _server_utc_offset = new


def server_utc_offset():
    return _server_utc_offset


def set_server_skew(seconds) -> None:
    """Follows the server's own clock: seconds the server is ahead of this computer (negative when behind); None goes back to this computer's own clock."""
    global _server_skew_s
    new = None
    if seconds is not None:
        try:
            new = float(seconds)
        except (TypeError, ValueError) as _caught:
            _log.warning("[FAILURE] %s: %s: %s", "set_server_skew: new = float(seconds)", type(_caught).__name__, _caught)
            return
    with _lock:
        if new != _server_skew_s:
            _server_skew_s = new


def server_skew():
    return _server_skew_s


def seconds_since_midnight(value: _datetime.datetime | None = None) -> float:
    value = value or now()
    return value.hour * 3600 + value.minute * 60 + value.second + value.microsecond / 1_000_000.0


def force_resync() -> None:
    """Puts the clock on the Windows clock at once, without waiting for the next resync and without taking the move up slowly (the start of the program)."""
    global _base, _mono_base, _last_resync, _raw_anchor, _mono_anchor, _offset_anchor, _slew_s, _slew_from
    mono = _time.monotonic()
    raw = _time.time()
    with _lock:
        _base = _wall_now()
        _mono_base = _mono_anchor = _last_resync = _slew_from = mono
        _raw_anchor = raw
        _offset_anchor = _time.localtime(raw).tm_gmtoff
        _slew_s = 0.0


def date() -> _datetime.date:
    return now().date()


def isoformat() -> str:
    return now().isoformat()


def strftime(fmt: str) -> str:
    return now().strftime(fmt)


# ============================================================================
# SECTION: Exports & import-time init
# ============================================================================
__all__ = ["now", "slew_rate", "date", "seconds_since_midnight", "force_resync", "isoformat", "strftime", "set_server_utc_offset", "server_utc_offset", "set_server_skew", "server_skew"]

force_resync()
