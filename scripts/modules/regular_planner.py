"""Regular mode's own schedule (owner 2027-01-01): "look at how the server works, compare it to the regular mode ... pipeline them to use the same functions and work the same from the same code. they do the same thing, one just streams it."

The channels of this computer are planned by the same planner a server uses for its profiles (server_planner.StationPlanner) into the same HUB, filed under Regular's own place there, and the program plays and lists them from those rows like it does a server's. Nothing of a server is here: no profile file is read or written, nothing is sent to a User, no server's clock is followed.
"""
from __future__ import annotations

import copy
import logging
import threading
import time

import server_planner

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: Settings
# ============================================================================
try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    logging.getLogger(__name__).warning("[FAILURE] regular_planner: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)
# WARNING: the fallback number below must match REGULAR_PLAN_YIELD_MAX_SECONDS in performance_governor.py; it is used only when that module fails to import.
YIELD_MAX_S = _gov.REGULAR_PLAN_YIELD_MAX_SECONDS if _gov is not None else 10.0
# WARNING: the fallback number below must match REGULAR_PLAN_YIELD_LOOK_SECONDS in performance_governor.py; it is used only when that module fails to import.
YIELD_LOOK_S = _gov.REGULAR_PLAN_YIELD_LOOK_SECONDS if _gov is not None else 0.25

REGULAR = "regular"
# WARNING: only what a schedule is made from is handed to the planner; where a channel was last left, its name or a volume changing must never have a channel planned again.
NOT_SCHEDULE = ("playback_anchor", "name", "watermark_enabled", "watermark_position", "visualizer_style")
LOG_KEPT = ("intro_seed", "show_pos", "show_order", "commercial_pos", "commercial_next_pos", "marathon_show_order", "marathon_cached_tracks", "marathon_cached_durations", "visualizer_lineup")
CONFIG_KEPT = ("holiday_force", "visualizer_unseekable", "mixer_seekable_formats")


def channel_for_plan(ch_info, overrun_key):
    """A copy of the parts of one channel its schedule is made from. What the channel's old saved blocks were is left out: the HUB keeps what aired and where each block ended."""
    plog = ch_info.get("playback_log") or {}
    out = {k: copy.deepcopy(v) for k, v in ch_info.items() if k != "playback_log" and k not in NOT_SCHEDULE and not str(k).startswith("_")}
    out["playback_log"] = {k: copy.deepcopy(plog[k]) for k in LOG_KEPT + (overrun_key,) if k in plog}
    return out


class RegularPlanner(server_planner.StationPlanner):
    """Background thread: keeps the schedule of this computer's own channels in the HUB. read() gives {channel: channel settings} and the program's settings while Regular's channels are loaded, or None while a server or a profile is in use; then nothing is planned."""

    ARM = "regular_plan"
    THREAD = "RegularPlanner"
    LANE = "hub"

    def __init__(self, read, probe_library_fn, path_exists, overrun_key, config_keys=(), number=None, before=None, busy=None, done=None):
        super().__init__(probe_library_fn, path_exists)
        self.read, self.overrun_key, self.config_keys = read, overrun_key, tuple(config_keys) + CONFIG_KEPT
        self.number, self.before, self.busy, self.done = number, before, busy, done
        self._planned_from = {}
        self._asked = set()
        self._asked_lock = threading.Lock()
        self._whole, self._look, self._lengths = True, False, False
        self._guessed, self._unplanned, self._now_from = set(), set(), {}

    # ---- what is planned
    def _read(self):
        """({channel: the parts its schedule is made from}, settings, {channel: what they come to}), or None while a server or a profile is in use."""
        held = self.read()
        if held is None:
            return None
        channels, config = held
        settings = {k: copy.deepcopy(config[k]) for k in self.config_keys if k in config}
        picked = {}
        for key, info in sorted((channels or {}).items()):
            if not isinstance(info, dict):
                continue
            if self.number is not None and not info.get("is_visualizer", False) and not server_planner.has_start_number(info) and server_planner.channel_media_keys(info):
                self.number(info)
            picked[key] = channel_for_plan(info, self.overrun_key)
        return picked, settings, {key: server_planner.plan_inputs(info, settings, key) for key, info in picked.items()}

    def _slots(self, heal, path_exists):
        held = self._read()
        if held is None:
            return []
        picked, settings, self._now_from = held
        return [(REGULAR, picked, settings)]

    def _changed(self):
        """The channels whose media, options or settings are not the ones they were planned from, and the ones planned with a guessed length or not planned."""
        held = self._read()
        if held is None:
            return set()
        return {key for key, now in held[2].items() if now != self._planned_from.get(key) or key in self._guessed or key in self._unplanned}

    def _scope(self, slot_id):
        import media_library
        return media_library.schedule_scope_for("")

    def _between_channels(self, channel_key, ch_info, path_exists):
        """Steps aside while the player opens something, and has the files the channel waits for looked at first."""
        until = time.monotonic() + YIELD_MAX_S
        while self.busy is not None and self.busy() and time.monotonic() < until and not self._stop.is_set():
            self._stop.wait(YIELD_LOOK_S)
        if self.before is not None:
            self.before(channel_key, ch_info)

    # ---- when it is planned
    def ask(self, channel_key=None):
        """Has one channel (its media or its options changed) looked at now, or every channel when none is named."""
        with self._asked_lock:
            if channel_key is None:
                self._whole = True
            else:
                self._asked.add(str(channel_key).zfill(2))
        self._wake.set()

    def wake(self, _key=None):
        self.ask()

    def look(self):
        """Has the channels whose settings or media changed since they were planned looked at, and the ones planned with a guessed length or not planned yet; the rest are left alone."""
        with self._asked_lock:
            self._look = True
        self._wake.set()

    def _wake_for_lengths(self, _key=None):
        with self._asked_lock:
            self._lengths = True
        self._wake.set()

    def _planned(self, slot_id, channel_key, rows_ahead):
        (self._guessed.add if any(r.get("length_source") == "estimate" and r.get("kind") != "commercial" for r in rows_ahead) else self._guessed.discard)(channel_key)
        self._planned_from[channel_key] = self._now_from.get(channel_key)

    def _wake_for_retry(self, _key=None):
        for _slot, key in set(self._last_empty):
            self.ask(key)

    def plan_all(self, only=None, lengths_only=False):
        with self._asked_lock:
            asked, whole, look, lengths = self._asked, self._whole, self._look, self._lengths
            self._asked, self._whole, self._look, self._lengths = set(), False, False, False
        server_planner.plan_for.regular = True
        if look and not whole:
            asked |= self._changed()
        done = {}
        if whole:
            self._unplanned = set()
            done = super().plan_all(None)
        elif asked:
            self._unplanned -= asked
            done = super().plan_all({(REGULAR, key) for key in asked})
        if lengths:
            done = super().plan_all({k for k, v in self._waiting.items() if v}, lengths_only=True) or done
        self._unplanned |= {key for _slot, key in self._last_empty}
        if self.done is not None and done:
            self.done(asked)
        return done


def waiting(planner, channel_key):
    """How many files of a channel with nothing planned wait for a length; 0 when it waits for none or the planner has not looked at it yet."""
    return 0 if planner is None else len(planner._waiting.get((REGULAR, str(channel_key).zfill(2))) or ())
