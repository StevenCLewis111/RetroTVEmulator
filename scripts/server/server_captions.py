"""The server's caption scan: once the media scan is done, the server captions the files its channels air soonest (today, then tomorrow), each file once, and saves the text in assets/data/saved captions, where the program's live captions and every User find it.

Owns: the order of files to caption, captioning one file in short pieces, and the pacing that keeps the scan from ever hurting playback on this computer.
Does not own: the caption model and its helpers (media.py), the saved text (saved_captions.py) or sending it to Users (server_sync.py).

WARNING: owner 2026-11-24: "the server computer ... after scanning all media is done, starts a captions scan for each show in advance of when it plays", "with captions on or off", commercials included, each file once; a file with real subtitles or burned-in captions is never scanned.
WARNING: owner 2026-11-24: "do not let those captions mess up any playback of this program on any computer ... make the captions background scans as slow as they need to be on each computer as needed. if the computer is struggling with slowest scans, stop the scan"; CaptionPacer decides every rest and every stop, and counts other programs on the PC through the whole-PC load.
WARNING: owner 2026-11-24: "when the app is closed on the server computer, it uses that extra that was running the app, and put it into the scans unless throttled"; the caption model runs with more threads while the program is closed and is started again with fewer when it opens.
"""
from __future__ import annotations

import logging
# WARNING: owner 2026-11-26: every memo that grows with the library or with time is made by the cache manager, so none can grow without a limit.
import cache_manager
import contextlib
import os
import tempfile
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import time

import server_clock
import server_scanner
import station_clock

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: Settings
# ============================================================================
try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    logging.getLogger(__name__).warning("[FAILURE] server_captions: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


# WARNING: the fallback values below must match the same names in performance_governor.py; they are used only when that module fails to import.
CAPTION_SCAN_CHUNK_SEC = _gov.CAPTION_SCAN_CHUNK_SEC if _gov is not None else 60.0
CAPTION_SCAN_LOOK_AHEAD_HOURS = _gov.CAPTION_SCAN_LOOK_AHEAD_HOURS if _gov is not None else 48.0
# WARNING: the fallback number below must match CAPTION_SCAN_BREAKS_AHEAD in performance_governor.py; it is used only when that module fails to import.
CAPTION_SCAN_BREAKS_AHEAD = getattr(_gov, "CAPTION_SCAN_BREAKS_AHEAD", 2) if _gov is not None else 2
CAPTION_SCAN_REORDER_S = _gov.CAPTION_SCAN_REORDER_S if _gov is not None else 300.0
# WARNING: the fallback number below must match CAPTION_SCAN_SWITCH_READ_SECONDS in performance_governor.py; it is used only when that module fails to import.
CAPTION_SCAN_SWITCH_READ_S = _gov.CAPTION_SCAN_SWITCH_READ_SECONDS if _gov is not None else 5.0
CAPTION_SCAN_IDLE_LOOK_S = _gov.CAPTION_SCAN_IDLE_LOOK_S if _gov is not None else 60.0
CAPTION_SCAN_REST_CLOSED = _gov.CAPTION_SCAN_REST_CLOSED if _gov is not None else 0.25
CAPTION_SCAN_REST_OPEN = _gov.CAPTION_SCAN_REST_OPEN if _gov is not None else {"lite": 8.0, "standard": 3.0, "performance": 1.5}
CAPTION_SCAN_BUSY_CPU_PERCENT = _gov.CAPTION_SCAN_BUSY_CPU_PERCENT if _gov is not None else 70.0
CAPTION_SCAN_STRAIN_LEVEL = _gov.CAPTION_SCAN_STRAIN_LEVEL if _gov is not None else 1
CAPTION_SCAN_BACKOFF_MAX = _gov.CAPTION_SCAN_BACKOFF_MAX if _gov is not None else 16.0
CAPTION_SCAN_STOP_AFTER_STRAINED = _gov.CAPTION_SCAN_STOP_AFTER_STRAINED if _gov is not None else 3
# WARNING: the fallback number below must match BACKGROUND_FLOOR_EVERY_SECONDS in performance_governor.py; it is used only when that module fails to import.
BACKGROUND_FLOOR_EVERY_SECONDS = _gov.BACKGROUND_FLOOR_EVERY_SECONDS if _gov is not None else 30.0
CAPTION_SCAN_CALM_TO_RESUME_S = _gov.CAPTION_SCAN_CALM_TO_RESUME_S if _gov is not None else 600.0
CAPTION_SCAN_CHECK_S = _gov.CAPTION_SCAN_CHECK_S if _gov is not None else 5.0
CAPTION_SCAN_MIN_LEAD_SECONDS = _gov.CAPTION_SCAN_MIN_LEAD_SECONDS if _gov is not None else 1800.0
CAPTION_SCAN_THREADS_APP_OPEN = _gov.CAPTION_SCAN_THREADS_APP_OPEN if _gov is not None else 1
CAPTION_SCAN_THREADS_CLOSED_RESERVED = _gov.CAPTION_SCAN_THREADS_CLOSED_RESERVED if _gov is not None else 1
# WARNING: the fallback number below must match CAPTION_SCAN_THREADS_WHILE_WATCHED in performance_governor.py; it is used only when that module fails to import.
CAPTION_SCAN_THREADS_WHILE_WATCHED = getattr(_gov, "CAPTION_SCAN_THREADS_WHILE_WATCHED", 2) if _gov is not None else 2
CAPTION_SCAN_LANGUAGE_CHECK = _gov.CAPTION_SCAN_LANGUAGE_CHECK if _gov is not None else "every"
CAPTION_SCAN_LANGUAGE_WAIT_S = _gov.CAPTION_SCAN_LANGUAGE_WAIT_S if _gov is not None else 120.0
CAPTION_SCAN_SOUND_TAGS = _gov.CAPTION_SCAN_SOUND_TAGS if _gov is not None else True
CAPTION_SCAN_THIN_RECHECK = _gov.CAPTION_SCAN_THIN_RECHECK if _gov is not None else True
# WARNING: the fallback number below must match CAPTION_SCAN_FFMPEG_WAIT_S in performance_governor.py; it is used only when that module fails to import.
CAPTION_SCAN_FFMPEG_WAIT_S = getattr(_gov, "CAPTION_SCAN_FFMPEG_WAIT_S", 300.0) if _gov is not None else 300.0
# WARNING: the fallback number below must match CAPTION_UNSURE_PAD_SEC in performance_governor.py; it is used only when that module fails to import.
CAPTION_UNSURE_PAD_SEC = _gov.CAPTION_UNSURE_PAD_SEC if _gov is not None else 1.0


def _long_form(path):
    """media.long_form: the path in the form Windows opens past 260 characters."""
    import media
    return media.long_form(path)


def saved_captions_lowest_mode_grade():
    """The grade Lite makes (saved_captions.GRADES "off"): a PC in Lite has nothing to improve with."""
    import saved_captions
    return saved_captions.grade_for("off")


# ============================================================================
# SECTION: Pacing: how long the scan rests and when it stops
# ============================================================================


class CaptionPacer:
    """Decides how long the caption scan rests after each piece and when it stops. The PC struggles when the whole PC is busier than CAPTION_SCAN_BUSY_CPU_PERCENT (other programs count), when the open program's throttle level is CAPTION_SCAN_STRAIN_LEVEL or more, or when the open program is captioning live. Each struggling piece doubles the rest, up to CAPTION_SCAN_BACKOFF_MAX times; after CAPTION_SCAN_STOP_AFTER_STRAINED struggling pieces at the slowest pace the scan stops, until the PC has been calm CAPTION_SCAN_CALM_TO_RESUME_S seconds in a row."""

    def __init__(self, cpu_percent_fn=None, program_open_fn=None, program_state_fn=None, streaming_fn=None, clock=None):
        self.cpu_percent_fn = cpu_percent_fn
        self.program_open_fn = program_open_fn
        self.program_state_fn = program_state_fn
        self.streaming_fn = streaming_fn
        self._clock = clock or time.monotonic
        self.backoff = 1.0
        self._strained_at_max = 0
        self.stopped = False

    def _call(self, fn, default):
        try:
            return fn() if fn is not None else default
        except Exception as call_error:
            _log_swallowed("server_captions: asking %s how the PC is doing" % getattr(fn, "__name__", "a pacer reading"), call_error)
            return default

    def program_open(self):
        return bool(self._call(self.program_open_fn, False))

    def program_state(self):
        """The open program's last scan report (server_scanner.read_program_scan_state), or None."""
        return self._call(self.program_state_fn, None)

    def live_captions_first(self):
        """True while the open program runs live captions: they keep up with the picture, and this scan holds for them however long."""
        if not self.program_open():
            return False
        return bool((self._call(self.program_state_fn, None) or {}).get("live_captions"))

    def strained(self):
        """True while the PC is struggling (see the class)."""
        busy = self._call(self.cpu_percent_fn, None)
        if busy is not None and busy >= CAPTION_SCAN_BUSY_CPU_PERCENT:
            return True
        if self.program_open():
            state = self._call(self.program_state_fn, None) or {}
            if int(state.get("level") or 0) >= CAPTION_SCAN_STRAIN_LEVEL or state.get("live_captions"):
                return True
        return False

    def rest_share(self):
        """The rest after a piece as a share of the time the piece took, before the back-off."""
        if self.program_open():
            state = self._call(self.program_state_fn, None) or {}
            share = float(CAPTION_SCAN_REST_OPEN.get(str(state.get("perf_mode") or "lite"), max(CAPTION_SCAN_REST_OPEN.values())))
        else:
            share = float(CAPTION_SCAN_REST_CLOSED)
        if self._call(self.streaming_fn, False):
            share *= float(server_scanner.SERVER_SCAN_STREAMING_PAUSE_FACTOR)
        return share

    def after_piece(self, worked_seconds, strained=None):
        """Seconds to rest after a piece that took worked_seconds (strained: whether the PC struggles, looked at here when not given); sets stopped when the PC still struggles at the slowest pace."""
        if self.strained() if strained is None else strained:
            if self.backoff >= CAPTION_SCAN_BACKOFF_MAX:
                self._strained_at_max += 1
                # WARNING: owner 2026-12-19 ("need to set a lowest background scan it will go. it should still be doing stuff even if the user opens more stuff. at some point we stop giving"): a busy PC no longer stops this scan; it runs on at the slowest pace. Live captions in the program still hold it (before_piece).
                if self._strained_at_max == CAPTION_SCAN_STOP_AFTER_STRAINED:
                    log.info("[CAPTION SCAN] this PC is still struggling at the slowest caption scan pace; the scan goes on at that pace, its least")
            self.backoff = min(CAPTION_SCAN_BACKOFF_MAX, self.backoff * 2.0)
        else:
            self._strained_at_max = 0
            self.backoff = max(1.0, self.backoff / 2.0)
        rest = max(0.0, float(worked_seconds)) * self.rest_share()
        # WARNING: owner 2026-12-19 ("need to set a lowest background scan it will go ... at some point we stop giving"); live test 2026-12-19: in lite mode with the program open the back-off made the rest after a 29 s piece 62 minutes, so the scan looked stopped. A busy PC never makes the rest longer than the usual rest or BACKGROUND_FLOOR_EVERY_SECONDS, whichever is longer; heat is held by the caption models' share of the PC, not here.
        return min(rest * self.backoff, max(rest, BACKGROUND_FLOOR_EVERY_SECONDS))

    def before_piece(self, stop_event):
        """Holds the next piece while the PC struggles: every CAPTION_SCAN_CHECK_S of struggling counts as a struggling piece (the rest doubles, and at the slowest pace it counts toward the stop). Returns False when the scan is to stop."""
        # WARNING: owner 2026-12-14 ("the scans hold to check if your done changing channels before proceeding"): the next piece waits while a User's channel change settles.
        if _gov is not None:
            _gov.wait_while_tuning(stop_event, "the server's caption scan")
        while not stop_event.is_set() and not self.stopped and self.strained():
            if not self.live_captions_first() and _gov is not None and _gov.background_floor_turn("the server's caption scan"):
                # WARNING: owner 2026-12-19: the least this scan is given; one piece goes now however busy the PC is with other programs.
                break
            self.after_piece(CAPTION_SCAN_CHECK_S, strained=True)
            if not self.stopped:
                stop_event.wait(CAPTION_SCAN_CHECK_S)
        return not stop_event.is_set() and not self.stopped

    def wait_until_calm(self, stop_event):
        """While stopped: returns once the PC has been calm CAPTION_SCAN_CALM_TO_RESUME_S seconds in a row (the scan goes on at the slowest pace), or when stop_event is set."""
        calm_since = None
        while not stop_event.is_set():
            now = self._clock()
            if self.strained():
                calm_since = None
            elif calm_since is None:
                calm_since = now
            elif now - calm_since >= CAPTION_SCAN_CALM_TO_RESUME_S:
                self.stopped = False
                self._strained_at_max = 0
                self.backoff = CAPTION_SCAN_BACKOFF_MAX
                log.info("[CAPTION SCAN] this PC has been calm for %.0f s; the caption scan goes on at the slowest pace", CAPTION_SCAN_CALM_TO_RESUME_S)
                return
            stop_event.wait(CAPTION_SCAN_CHECK_S)

    def threads(self):
        """Caption model threads for now: CAPTION_SCAN_THREADS_APP_OPEN while the program is open; at most CAPTION_SCAN_THREADS_WHILE_WATCHED while a User streams from this PC; otherwise all logical cores but CAPTION_SCAN_THREADS_CLOSED_RESERVED."""
        if self.program_open():
            return max(1, int(CAPTION_SCAN_THREADS_APP_OPEN))
        # WARNING: owner 2026-12-14 (send_logs27, "video playback and staying on schedule is top priority, this includes channel changing"): with the program closed the scan took 11 of 12 threads while a User streamed, and the server took up to 2.5 s to start sending each channel change.
        if self._call(self.streaming_fn, False):
            return max(1, int(CAPTION_SCAN_THREADS_WHILE_WATCHED))
        return max(1, (os.cpu_count() or 2) - int(CAPTION_SCAN_THREADS_CLOSED_RESERVED))


# ============================================================================
# SECTION: What to caption first
# ============================================================================


def airing_order(hub, slots, now_epoch, look_ahead_hours=None, watched=()):
    """[(clock time the file starts airing, path)] of every airing on the slots' channels from now to look_ahead_hours ahead, in the order the scan captions them: the item on air of every channel, then every channel's next CAPTION_SCAN_BREAKS_AHEAD commercial breaks, then every channel's next show, then the show after that on every channel, and so on (a channel being watched, watched as (slot id, channel) pairs, first at each step); a show already on air counts from its own start."""
    # WARNING: owner 2026-11-27: "it does need to do all channels then next show for all channels, etc" and "commercials and bumpers have their own stay ahead by 2 commercial breaks rule (captions for commercials/bumpers needs done and saved somewhere in the priority of scanning"; the scan goes one step deep across every channel before it goes deeper on any.
    end = now_epoch + 3600.0 * float(CAPTION_SCAN_LOOK_AHEAD_HOURS if look_ahead_hours is None else look_ahead_hours)
    watched = {(str(s_id), str(ch).zfill(2)) for s_id, ch in (watched or ())}
    lanes = []
    for slot_id, channels, _config in slots:
        active = [ch for ch, info in (channels or {}).items() if isinstance(info, dict) and info.get("active", True)]
        with server_clock._slot_scope(slot_id):
            for ch in active:
                key = str(ch).zfill(2)
                rows = []
                for reader in (lambda: hub.rows_between(key, now_epoch, now_epoch + 1.0, now_epoch, full=True),
                               lambda: hub.planned_rows_between(key, now_epoch, end),
                               lambda: hub.future_rows_between(key, now_epoch, end)):
                    try:
                        got = reader()
                    except Exception as exc:
                        log.warning("[CAPTION SCAN] the schedule of channel %s could not be read: %s", key, exc)
                        continue
                    if isinstance(got, list):
                        rows.extend(got)
                items = sorted({(float(r["planned_start"]), str(r["path"]), r.get("kind") == "commercial")
                                for r in rows if r.get("path") and r.get("planned_start") is not None})
                lanes.append(((str(slot_id), key) not in watched, key, _caption_steps(items)))
    lanes.sort(key=lambda lane: (lane[0], lane[1]))
    order, seen = [], set()
    depth = max((len(lane[2]) for lane in lanes), default=0)
    for step in range(depth):
        for _not_watched, _key, steps in lanes:
            if step < len(steps):
                for at, path in steps[step]:
                    if (at, path) not in seen:
                        seen.add((at, path))
                        order.append((at, path))
    return order


def _caption_steps(items):
    """One channel's airings [(start, path, is a commercial)] in time order as the scan's steps: [the item on air], [the commercials of the next CAPTION_SCAN_BREAKS_AHEAD breaks], then one step per show after the one on air, each with the commercials of later breaks that air after it."""
    if not items:
        return []
    steps = [[(items[0][0], items[0][1])]]
    ads_first, shows = [], []
    breaks, in_break = 0, False
    for at, path, is_ad in items[1:]:
        if is_ad:
            if not in_break:
                breaks += 1
                in_break = True
            if breaks <= CAPTION_SCAN_BREAKS_AHEAD or not shows:
                ads_first.append((at, path))
            else:
                shows[-1].append((at, path))
        else:
            in_break = False
            shows.append([(at, path)])
    if ads_first:
        steps.append(ads_first)
    return steps + shows


def next_midnight(now_epoch):
    """The clock time of the next midnight on this PC."""
    import datetime
    day = datetime.datetime.fromtimestamp(now_epoch).date() + datetime.timedelta(days=1)
    return datetime.datetime(day.year, day.month, day.day).timestamp()


def scan_plan(airings, now_epoch, still_needed):
    """(the order to caption in as [(clock time it airs, path)], whether the schedule caught up with the scan): each file once, at its first airing the scan can still stay CAPTION_SCAN_MIN_LEAD_SECONDS ahead of. When a file airing sooner than that still needs captions (still_needed(path)), the scan has been caught up: what airs before the next midnight is left to live captions and the scan jumps to tomorrow's airings, taking today's rest only once tomorrow's are done."""
    # WARNING: owner 2026-11-24: "if im live captions on a user computer ... and server is in the same time spot or close to it, it needs to jump to tomorrow. and start future scanning again after closing the gap. i dont want them scanning the same thing."
    lead_until = now_epoch + CAPTION_SCAN_MIN_LEAD_SECONDS
    near = {path for at, path in airings if at < lead_until}
    caught_up = any(still_needed(path) for path in sorted(near))
    first = {}
    for at, path in airings:
        norm = os.path.normcase(os.path.normpath(path))
        if at >= lead_until and norm not in first:
            first[norm] = (at, path)
    # WARNING: owner 2026-11-27: the order airing_order gives (one step deep across every channel at a time) is kept; it is no longer sorted by air time.
    order = list(first.values())
    if caught_up:
        tomorrow = next_midnight(now_epoch)
        order = [item for item in order if item[0] >= tomorrow] + [item for item in order if item[0] < tomorrow]
    return order, caught_up


# ============================================================================
# SECTION: The caption scan thread
# ============================================================================


class CaptionScanner:
    """Background thread of the server service: captions the files in the order scan_plan gives, taking turns with the file scan (ScanTurns) (staying CAPTION_SCAN_MIN_LEAD_SECONDS ahead of the picture, jumping to tomorrow when the schedule catches up), one at a time, each in pieces of CAPTION_SCAN_CHUNK_SEC, saving each piece as it is done, so a User gets the start of a long show before its end is captioned. A file already saved whole, one with its own captions, one with none of its audio readable, and one a User is captioning live are passed over."""

    def __init__(self, slots_fn, probe_library_fn, facts_scanner, pacer, live_keys_fn=None):
        self.slots_fn = slots_fn
        self.probe_library_fn = probe_library_fn
        self.facts_scanner = facts_scanner
        self.pacer = pacer
        # WARNING: profiles_done: a pass found no server profile file left to caption (the improving pass waits for it).
        self.profiles_done = False
        # WARNING: turns (server_scanner.ScanTurns) is shared with the file scan by the service; None works with no turns.
        self.turns = None
        self.live_keys_fn = live_keys_fn
        # WARNING: owner 2026-11-27: the channel a User or this PC is watching goes first at every step of the caption order; the service gives watched_fn ([(slot id, channel)]).
        self.watched_fn = None
        self._stop = threading.Event()
        self._thread = None
        self._model = None
        self._model_threads = None
        self._passed_over = cache_manager.memo("caption files passed over")
        self._caught_up = False
        # WARNING: owner 2026-11-25: the scan works at the performance mode this PC is set to (mode_fn, given by the service); improving is True only during the pass that improves captions saved at a lower mode, which runs after every other scan is done.
        self.mode_fn = None
        self.enabled_fn = None
        self.improving = False
        self._model_size = None
        self._improve_logged = False
        # WARNING: owner 2026-12-14 (send_logs28, "are scans still happening, if so why is the line in the image not acting like a load bar like i asked it to"): the tray's line counted only the file scan, so it showed done while the caption scan worked on; the profiles' files to caption, and those still waiting, are kept here for it.
        # WARNING: owner 2026-12-14 ("they are all different load bars and some take priority over others"): the profiles' captions and the regular channels' captions are counted apart, each its own bar.
        self.caption_counts = {"profiles": (0, set()), "regular": (0, set())}
        # WARNING: owner 2026-12-18 ("i dont think ive seen the captions load bar in the tray move for a while"): the bar counted whole files, and a movie takes about an hour, so it stood still that long; it counts
        # WARNING: seconds now: {part: {"whole": seconds of the files already captioned, "files": {file: [its length, seconds captioned]}}}, the seconds growing with every piece made.
        self.caption_seconds = {"profiles": {"whole": 0.0, "files": {}, "done": {}}, "regular": {"whole": 0.0, "files": {}, "done": {}}}

    def _count_for_bar(self, part, order, still_needed, probe=None, checks=None):
        """Keeps how many files of order (part "profiles" or "regular") there are, which still need captions, and their lengths and the seconds of them captioned already, for the tray's load bar; checks(path) gives the plan's own check of a file (_wants), so no file is checked again."""
        waiting = {os.path.normcase(os.path.normpath(path)) for _at, path in order if still_needed(path)}
        self.caption_counts[part] = (len(order), waiting)
        whole, files, done = 0.0, {}, {}
        for _at, path in order:
            norm = os.path.normcase(os.path.normpath(path))
            length = self._length_for_bar(probe, path)
            if norm in waiting:
                files[norm] = [length, min(length, self._captioned_seconds(probe, path, checks))]
            else:
                whole += length
                done[norm] = length
        self.caption_seconds[part] = {"whole": whole, "files": files, "done": done}

    def _length_for_bar(self, probe, path):
        """The file's length the HUB holds (0 when it holds none), read without probing the file."""
        try:
            fields = probe.file_fields(path, ("duration",)) if probe is not None else None
            return float((fields or {}).get("duration") or 0.0)
        except Exception as length_error:
            _log_swallowed("server_captions: reading the length of %s for the tray's load bar" % os.path.basename(str(path)), length_error)
            return 0.0

    def _captioned_seconds(self, probe, path, checks=None):
        """Seconds of the file already captioned as well as this scan makes them (aim_grade); 0 when none are. checks(path) is the plan's own check of the file, when there is one."""
        import saved_captions
        try:
            wanted = (checks(path) if checks is not None else self._wants(probe, path, set())) if probe is not None else None
            saved = wanted[1] if wanted else None
            return saved_captions.covered_seconds(saved_captions.covered_at_least(saved, self.aim_grade())) if saved else 0.0
        except Exception as covered_error:
            _log_swallowed("server_captions: reading what of %s is captioned for the tray's load bar" % os.path.basename(str(path)), covered_error)
            return 0.0

    def _piece_for_bar(self, path, seconds):
        """A piece of seconds of the file was captioned: the tray's load bar moves on now, not when the whole file is done."""
        norm = os.path.normcase(os.path.normpath(path))
        for part in self.caption_seconds.values():
            held = part["files"].get(norm)
            if held is not None:
                held[1] = min(held[0], held[1] + max(0.0, float(seconds)))

    def caption_fraction(self, part="profiles"):
        """How much of the part's captions ("profiles": the server profiles' look-ahead, "regular": the regular channels') are done (0 to 1): the seconds captioned of the seconds to caption, or the
        files when no lengths are known; None before its first pass or when it has nothing to caption."""
        # WARNING: owner 2026-12-19 ("i turned off the background captions scans ... its still showing the load bar for captions in the tray. should that drop off until its turned back on"): with the Full Captions Scan switch off there is no captions bar.
        if self.enabled_fn is not None:
            try:
                if not self.enabled_fn():
                    return None
            except Exception as switch_error:
                _log_swallowed("server_captions: reading the Full Captions Scan switch for the tray's bar", switch_error)
        if part == "all":
            return self._all_fraction()
        total, waiting = self.caption_counts.get(part, (0, set()))
        if total <= 0:
            return None
        seconds = self.caption_seconds.get(part) or {"whole": 0.0, "files": {}}
        length = seconds["whole"] + sum(held[0] for held in seconds["files"].values())
        if length > 0:
            done = seconds["whole"] + sum(held[1] if norm in waiting else held[0] for norm, held in seconds["files"].items())
            return max(0.0, min(1.0, done / length))
        return max(0.0, min(1.0, 1.0 - len(waiting) / float(total)))

    def _all_fraction(self):
        """How much of every caption to make is done (0 to 1): the server profiles' files and the regular channels' together, a file they share counted once; None before a first count or with nothing to caption."""
        # WARNING: owner 2026-12-18 ("C runs a load bar for the entirety of scans that need done for everything that needs captions").
        lengths, made, waiting = {}, {}, set()
        for part in ("profiles", "regular"):
            _total, part_waiting = self.caption_counts.get(part, (0, set()))
            held = self.caption_seconds.get(part) or {}
            for norm, length in (held.get("done") or {}).items():
                lengths[norm] = length
                made[norm] = length
            for norm, (length, captioned) in (held.get("files") or {}).items():
                if norm in made:
                    continue
                lengths[norm] = length
                made[norm] = max(made.get(norm, 0.0), captioned if norm in part_waiting else length)
                if norm in part_waiting:
                    waiting.add(norm)
        if not lengths:
            return None
        whole = sum(lengths.values())
        if whole > 0:
            return max(0.0, min(1.0, sum(made.values()) / whole))
        return max(0.0, min(1.0, 1.0 - len(waiting) / float(len(lengths))))

    def start(self):
        self._thread = job_manager.thread("ServerCaptionScan", self._run, lane="server", loop=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _close_model(self):
        if self._model is not None:
            try:
                self._model.close()
            except Exception as exc:
                log.warning("[CAPTION SCAN] the caption model could not be closed: %s", exc)
        self._model, self._model_threads = None, None
        import media
        media.release_language_model("the caption scan closed its caption model")

    def _model_for_now(self):
        """The caption model with the thread count for now (pacer.threads()), started again when the program opened or closed since it was started; None when it cannot load (too little memory, or no caption library)."""
        import media
        want = self.pacer.threads()
        size = media.caption_word_model(self.scan_mode())
        if self._model is not None and self._model_threads == want and getattr(self, "_model_size", size) == size and not getattr(self._model, "dead", False):
            return self._model
        self._close_model()
        if not media._caption_memory_allows_load(notify=False):
            return None
        model = media._start_caption_model_process(want, size=size)
        if model is not None:
            # WARNING: owner 2026-12-15: a User's channel change pauses this scan's caption model at once, mid-piece, with the server's other helper programs; the piece goes on where it was once the change settles.
            try:
                if _gov is not None:
                    _gov.pause_with_background_helpers(model._process)
            except Exception as pause_error:
                _log_swallowed("server_captions: letting a channel change pause the caption model", pause_error)
            self._model, self._model_threads, self._model_size = model, want, size
            # WARNING: the language model is started and waited for (up to CAPTION_SCAN_LANGUAGE_WAIT_S) before the first piece, so the scan's first pieces are made at its full grade instead of being made twice.
            media.start_language_model(self.scan_check() if self.scan_check() != "off" else CAPTION_SCAN_LANGUAGE_CHECK)
            media.wait_for_language_model(CAPTION_SCAN_LANGUAGE_WAIT_S)
            log.info("[CAPTION SCAN] caption model '%s' ready with %d thread(s) (the program is %s, %s, this PC is in %s mode)", size, want, "open" if self.pacer.program_open() else "closed", "someone is watching a channel" if self.pacer._call(self.pacer.streaming_fn, False) else "no one is watching a channel", self.scan_mode())
        return model

    def _wants(self, probe, path, live_keys):
        """(content key, saved copy or None) when the file still needs captions from this scan, else None."""
        import media
        import saved_captions
        if not os.path.isfile(_long_form(path)):
            return None
        if self._passed_over.get(path) == os.path.getmtime(_long_form(path)):
            return None
        info = media.resolve_caption_source(path)
        if info.get("kind") is not None:
            self._passed_over[path] = os.path.getmtime(_long_form(path))
            return None
        if path.lower().endswith(server_scanner.AUDIO_SUFFIXES):
            return None
        try:
            verdict = probe.get_burned_in_verdict(path)
        except Exception as verdict_error:
            _log_swallowed("server_captions: reading the burned-in caption verdict of %s" % os.path.basename(path), verdict_error)
            verdict = None
        if verdict:
            self._passed_over[path] = os.path.getmtime(_long_form(path))
            return None
        key = probe.keys.resolve(path)
        if not key or key in live_keys:
            return None
        saved = saved_captions.read(key)
        # WARNING: owner 2026-11-25: a file with captions saved all through, at any mode, waits for the improving pass, which comes after every other scan is done.
        if saved and not getattr(self, "improving", False) and saved_captions.is_complete(saved_captions.covered_at_least(saved, saved_captions.LOWEST_GRADE), saved.get("length")):
            return None
        if saved and saved_captions.is_complete(saved_captions.covered_at_least(saved, self.aim_grade()), saved.get("length")):
            return None
        return key, saved

    def _watched(self):
        """[(slot id, channel)] being watched now, from watched_fn; nothing when it is not set or cannot be read."""
        if getattr(self, "watched_fn", None) is None:
            return []
        try:
            return list(self.watched_fn() or ())
        except Exception as watch_error:
            _log_swallowed("server_captions: reading which channels are watched", watch_error)
            return []

    def scan_mode(self):
        """The performance mode this PC is set to (lite, standard or performance): the program's saved mode (mode_fn), else the governor's own."""
        mode_fn = getattr(self, "mode_fn", None)
        if mode_fn is not None:
            try:
                mode = mode_fn()
                if mode:
                    return str(mode)
            except Exception as mode_error:
                _log_swallowed("server_captions: reading this PC's performance mode", mode_error)
        try:
            import performance_governor
            return str(performance_governor.get_mode())
        except Exception as mode_error:
            _log_swallowed("server_captions: asking the governor for the performance mode", mode_error)
            return "lite"

    def scan_check(self):
        """The language check of this PC's mode (media.caption_language_check): "off" in Lite, "unsure" in Standard, "every" in Performance."""
        import media
        return media.caption_language_check(self.scan_mode())

    def aim_grade(self):
        """The grade this scan makes (saved_captions.GRADES of CAPTION_SCAN_LANGUAGE_CHECK), or the lowest once the language model could not load here, so a stretch the scan cannot make better is never scanned again and again."""
        import media
        import saved_captions
        # WARNING: owner 2026-12-22 ("max ... should replace everything below it to the best version"): a scan on Max aims at the Max grade, so every stretch saved lower is read again by Max.
        if media.caption_max_model() and media.caption_word_model(self.scan_mode()) == media.caption_max_model():
            return saved_captions.grade_for("max")
        if media.language_model_failed():
            return saved_captions.grade_for("off")
        return saved_captions.grade_for(self.scan_check())

    def _left_to_live(self, key, air_at, pos):
        """True when this piece is no longer the scan's to make: a User started captioning the file live, or the picture reaches it (air_at + pos) sooner than CAPTION_SCAN_MIN_LEAD_SECONDS from now."""
        if self.live_keys_fn is not None:
            try:
                if key in set(self.live_keys_fn() or ()):
                    return True
            except Exception as live_error:
                _log_swallowed("server_captions: reading which files the open program captions live", live_error)
        return air_at is not None and air_at + pos - station_clock.now_epoch() < CAPTION_SCAN_MIN_LEAD_SECONDS

    def caption_file(self, path, key, saved, air_at=None):
        """Captions the stretches of the file not saved yet or saved at a lower grade than this scan makes (aim_grade; a stretch saved as well or better is never scanned again), piece by piece, resting after each piece as the pacer says; a piece that has become live captions' to make (_left_to_live) ends the file here. Returns how many pieces were saved."""
        import media
        import saved_captions
        probe = media._asr_probe_media(path)
        if probe is None or not probe.get("duration"):
            self._passed_over[path] = os.path.getmtime(_long_form(path))
            return 0
        if not probe.get("has_audio"):
            self._passed_over[path] = os.path.getmtime(_long_form(path))
            return 0
        duration = float(probe["duration"])
        # WARNING: owner 2026-11-24: "if user scans it but server has better results its rescanned"; a stretch a User saved in Lite or Standard counts as not saved here, and the better copy replaces it on every computer.
        held = saved_captions.covered_at_least(saved, self.aim_grade())
        # WARNING: owner 2026-11-25: before the improving pass only what has no captions at all is made; in the improving pass Standard reads again only the unsure stretches of a lower copy, Performance makes the lower stretches again in full.
        if not getattr(self, "improving", False):
            held = saved_captions.covered_at_least(saved, saved_captions.LOWEST_GRADE)
        elif self.scan_check() == "unsure":
            return self._improve_unsure(path, key, saved, duration, air_at)
        todo = saved_captions.missing_stretches([[0.0, duration]], held)
        # WARNING: owner 2026-12-18: the show's or movie's audience and cast names come from the HUB, where the Media Organizer keeps them ahead of time (media.caption_title_hints).
        audience, cast = media.caption_title_hints(path)
        prompt = media._asr_prompt_with_names(media._asr_prompt_for(path), cast)
        name = os.path.basename(path)
        done = 0
        for a, b in todo:
            pos = a
            while pos < b - 0.05:
                if not self.pacer.before_piece(self._stop) or self._switched_off():
                    return done
                if self._left_to_live(key, air_at, pos):
                    log.info("[CAPTION SCAN] %s from %.0fs is left to live captions (a User captions it live, or it airs within %.0f s); the scan moves on",
                             name, pos, CAPTION_SCAN_MIN_LEAD_SECONDS)
                    return done
                with self._scan_turn():
                    model = self._model_for_now()
                    if model is None:
                        return done
                    threads_now = self._model_threads
                    piece_end = min(b, pos + CAPTION_SCAN_CHUNK_SEC)
                    at_end = piece_end >= duration - 0.5
                    audio_end = duration if at_end else min(duration, piece_end + media._ASR_CHUNK_OVERLAP_SEC)
                    wav_fd, wav_path = tempfile.mkstemp(prefix="caption_scan_", suffix=".wav")
                    os.close(wav_fd)
                    started = time.monotonic()
                    cues = []
                    try:
                        status = media._asr_extract_chunk(path, pos, audio_end - pos, wav_path)
                        if status == "failed" and not media.ffmpeg_found():
                            # WARNING: owner logs 2026-11-27 (tray11): with ffmpeg missing every file "could not be read" and was passed over, and the scan called itself finished; a missing ffmpeg passes nothing over, the scan waits for it.
                            if not getattr(self, "_ffmpeg_missing_said", False):
                                self._ffmpeg_missing_said = True
                                log.warning("[CAPTION SCAN] ffmpeg was not found on this PC (tools/ffmpeg, tools, the program's folder or PATH); no file is passed over, the scan waits for it")
                            self._stop.wait(CAPTION_SCAN_FFMPEG_WAIT_S)
                            return done
                        if status == "failed":
                            log.info("[CAPTION SCAN] the audio of %s at %.0fs could not be read; the file is passed over", name, pos)
                            self._passed_over[path] = os.path.getmtime(_long_form(path))
                            return done
                        if status == "ok":
                            # WARNING: a piece in progress is given up the moment the program opens or someone starts or stops watching (its thread count changes), so the scan never holds the cores the program's start and playback need.
                            def _give_up(_threads=threads_now):
                                return self._stop.is_set() or self.pacer.threads() != _threads or self._switched_off()
                            # WARNING: owner 2026-11-24: the title words (prompt) only drop captions that echo them, they are not a hint to the caption model; the server checks every stretch's language (CAPTION_SCAN_LANGUAGE_CHECK) because its captions are shared with every PC whatever its mode.
                            segments = media._asr_transcribe_chunk(model, wav_path, media._ASR_LANGUAGE, media._ASR_BEAM_SIZE,
                                                                   initial_prompt=media._asr_prompt_with_names(None, cast), should_stop=_give_up,
                                                                   language_check=self.scan_check(), sound_tags=CAPTION_SCAN_SOUND_TAGS,
                                                                   thin_recheck=CAPTION_SCAN_THIN_RECHECK, audience=audience)
                            if _give_up():
                                log.info("[CAPTION SCAN] %s: the piece at %.0fs was given up (the program opened, someone started or stopped watching a channel, or the service is stopping)", name, pos)
                                return done
                            cues, _drops = media._asr_filter_cues(segments, pos, piece_end, at_end, prompt=prompt)
                            # WARNING: owner 2026-12-24 ("it repeats part of the sentence"): the piece ends before a word said across its end, and the next piece starts at that word.
                            piece_end = getattr(cues, "cut_at", None) or piece_end
                    except Exception as exc:
                        log.warning("[CAPTION SCAN] %s at %.0fs could not be captioned: %s", name, pos, exc)
                        self._close_model()
                        return done
                    finally:
                        try:
                            os.remove(wav_path)
                        except FileNotFoundError:
                            # WARNING: the normal end: the piece of audio was never written (its cut failed), so there is nothing to remove.
                            pass
                        except OSError as wav_error:
                            _log_swallowed("server_captions: removing a piece of audio the scan read", wav_error)
                    worked = time.monotonic() - started
                    saved_captions.add(key, [list(c) for c in cues], [[pos, piece_end]], duration, "server",
                                       grade=saved_captions.grade_for(getattr(segments, "language_check", "off")))
                    done += 1
                    self._piece_for_bar(path, piece_end - pos)
                log.info("[CAPTION SCAN] %s %.0f-%.0fs of %.0fs: %d cue(s) in %.1fs", name, pos, piece_end, duration, len(cues), worked)
                pos = piece_end
                rest = self.pacer.after_piece(worked)
                if rest > 0:
                    self._stop.wait(rest)
        return done

    def scan_once(self):
        """Works out the airing order and captions what still needs it, until the order is CAPTION_SCAN_REORDER_S old; returns how many pieces were saved."""
        # WARNING: owner 2026-12-24 ("it should be sharing its resources and both running ... captions takes turns with regular mode video scans and music scans, server scans"): the caption scan never waits for the file scan to be done; each piece takes its turn (_scan_turn).
        # WARNING: owner 2026-11-28: the Full Captions Scan switch in the program's Background Scans menu stops this scan; captions the server already made are still shared.
        if self.enabled_fn is not None and not self.enabled_fn():
            return 0
        probe = self.probe_library_fn()
        import media_library
        hub = media_library.ScheduleHub(probe.library)
        slots = list(server_scanner.read_slots(self.slots_fn()))
        # WARNING: owner 2026-11-24: everything on the schedule reads the one station clock (station_clock.now_epoch), never this computer's clock directly.
        now = station_clock.now_epoch()
        started = time.monotonic()
        done = 0
        try:
            live_keys = set(self.live_keys_fn() or ()) if self.live_keys_fn else set()
        except Exception as keys_error:
            _log_swallowed("server_captions: asking which files Users caption live", keys_error)
            live_keys = set()

        # WARNING: owner 2026-12-25 (send_logs94: "why are my captions scans not going in the tray after the update"; the first caption came 4.5 min after the service started, and 2.5 to 3 min passed at each new order): working out the order checked each file two or three times (the plan, the tray's count, the seconds already captioned), each check reading its saved captions again; one check a file for the whole plan (plan_checks), and one [CAPTION SCAN ORDER] line says how long each part took.
        plan_checks = {}
        plan_ms = {"schedule": 0.0, "checks": 0.0, "count": 0.0}

        def _check(path):
            if path not in plan_checks:
                _t = time.monotonic()
                try:
                    plan_checks[path] = self._wants(probe, path, set())
                except Exception as need_error:
                    _log_swallowed("server_captions: checking whether %s still needs captions" % os.path.basename(str(path)), need_error)
                    plan_checks[path] = None
                plan_ms["checks"] += (time.monotonic() - _t) * 1000.0
            return plan_checks[path]

        def _needed(path):
            return _check(path) is not None
        _t0 = time.monotonic()
        airings = airing_order(hub, slots, now, watched=self._watched())
        plan_ms["schedule"] = (time.monotonic() - _t0) * 1000.0
        order, caught_up = scan_plan(airings, now, _needed)
        _t1 = time.monotonic()
        self._count_for_bar("profiles", order, _needed, probe, checks=_check)
        plan_ms["count"] += (time.monotonic() - _t1) * 1000.0
        if caught_up and not self._caught_up:
            log.info("[CAPTION SCAN] the schedule has caught up with the caption scan: what airs before midnight is left to live captions and the scan jumps to tomorrow")
        self._caught_up = caught_up
        done, finished, wanted_any = self._caption_in_order(order, probe, live_keys, started)
        self.profiles_done = finished and not wanted_any and bool(getattr(self.facts_scanner, "profiles_idle", True))
        # WARNING: owner 2026-12-18: the tray's C bar is every caption to make, so the regular channels' files are counted while the profiles' are still being captioned.
        # WARNING: the profiles' files were captioned since their checks, so the regular channels' order checks again, once a file.
        _checked_for_profiles = len(plan_checks)
        plan_checks.clear()
        _t2 = time.monotonic()
        regular = self._regular_order(hub, now, _needed)
        self._count_for_bar("regular", regular, _needed, probe, checks=_check)
        plan_ms["count"] += (time.monotonic() - _t2) * 1000.0
        log.info("[CAPTION SCAN ORDER] %d airing(s); %d profile file(s) and %d regular channel file(s) checked once each: reading the schedule %.1f s, checking which files still need captions %.1f s, the tray's count %.1f s (its checks included)",
                 len(airings), _checked_for_profiles, len(plan_checks), plan_ms["schedule"] / 1000.0, plan_ms["checks"] / 1000.0, plan_ms["count"] / 1000.0)
        more, _finished, _wanted = self._caption_in_order(regular, probe, live_keys, started)
        # WARNING: owner 2026-11-25: "this happens after all other scans are finished. starting with tomorrows schedule and moving through the media in order across all channels that need it".
        if not (self.profiles_done and _finished and not _wanted and getattr(self.facts_scanner, "idle", False)) or self.aim_grade() <= saved_captions_lowest_mode_grade():
            return done + more
        better = self._improve_order(hub, slots, now, regular)
        self.improving = True
        try:
            gained, _f, wanted = self._caption_in_order(better, probe, live_keys, started)
        finally:
            self.improving = False
        if wanted and not self._improve_logged:
            self._improve_logged = True
            log.info("[CAPTION SCAN] every file is scanned and captioned: captions saved at a lower mode are improved now in %s mode, tomorrow's schedule first", self.scan_mode())
        elif not wanted:
            self._improve_logged = False
        return done + more + gained

    def _improve_order(self, hub, slots, now, regular):
        """[(clock time it airs or None, path)] for the improving pass: every airing from the next midnight on, in time order across all channels, then the airings before it, then the regular channels' other files; each file once."""
        tomorrow = next_midnight(now)
        airings = airing_order(hub, slots, now, watched=self._watched())
        seen, out = set(), []
        for at, path in [a for a in airings if a[0] >= tomorrow] + [a for a in airings if a[0] < tomorrow] + list(regular or []):
            norm = os.path.normcase(os.path.normpath(path))
            if norm not in seen:
                seen.add(norm)
                out.append((at, path))
        return out

    def _improve_unsure(self, path, key, saved, duration, air_at):
        """Standard's improving: the unsure captions ([inaudible], other languages, sounds, music) in the stretches saved at a lower mode are read again with the language check and sound tags on every stretch, and each lower stretch is saved again at Standard with the rest of its captions kept as they were. Returns how many stretches were saved."""
        import media
        import saved_captions
        name = os.path.basename(path)
        aim = self.aim_grade()
        done = 0
        for low_a, low_b in saved_captions.below_grade(saved, aim):
            if not self.pacer.before_piece(self._stop):
                return done
            if self._left_to_live(key, air_at, low_a):
                return done
            model = self._model_for_now()
            if model is None:
                return done
            unsure = saved_captions.overlap(saved_captions.unsure_spans(saved, CAPTION_UNSURE_PAD_SEC), [[low_a, low_b]])
            kept = [list(c) for c in saved.get("cues") or [] if low_a - 0.05 <= float(c[0]) < low_b
                    and not any(a <= float(c[0]) < b for a, b in unsure)]
            fresh = []
            started = time.monotonic()
            for a, b in unsure:
                wav_fd, wav_path = tempfile.mkstemp(prefix="caption_improve_", suffix=".wav")
                os.close(wav_fd)
                try:
                    if media._asr_extract_chunk(path, a, b - a, wav_path) != "ok":
                        continue
                    audience, cast = media.caption_title_hints(path)
                    segments = media._asr_transcribe_chunk(model, wav_path, media._ASR_LANGUAGE, media._ASR_BEAM_SIZE,
                                                           initial_prompt=media._asr_prompt_with_names(None, cast), should_stop=self._stop.is_set,
                                                           language_check="every", sound_tags=True, thin_recheck=True, audience=audience)
                    cues, _drops = media._asr_filter_cues(segments, a, b, b >= duration - 0.5, prompt=media._asr_prompt_with_names(media._asr_prompt_for(path), cast), cut_end=False)
                    fresh.extend(list(c) for c in cues)
                except Exception as exc:
                    log.warning("[CAPTION SCAN] %s %.0f-%.0fs could not be improved: %s", name, a, b, exc)
                    self._close_model()
                    return done
                finally:
                    try:
                        os.remove(wav_path)
                    except FileNotFoundError:
                        # WARNING: the normal end: the piece of audio was never written (its cut failed), so there is nothing to remove.
                        pass
                    except OSError as wav_error:
                        _log_swallowed("server_captions: removing a piece of audio the improving pass read", wav_error)
            saved_captions.add(key, sorted(kept + fresh, key=lambda c: c[0]), [[low_a, low_b]], duration, "server", grade=aim)
            done += 1
            worked = time.monotonic() - started
            log.info("[CAPTION SCAN] %s %.0f-%.0fs improved to %s: %d unsure stretch(es) read again, %d caption(s) kept, %d new, in %.1fs",
                     name, low_a, low_b, self.scan_mode(), len(unsure), len(kept), len(fresh), worked)
            rest = self.pacer.after_piece(max(worked, 0.1))
            if rest > 0:
                self._stop.wait(rest)
        return done

    def _scan_turn(self):
        """The caption scan's turn for one piece (server_scanner.ScanTurns, letter C), or no turn when none is shared."""
        if self.turns is None:
            return contextlib.nullcontext()
        return self.turns.turn("captions", "C", self._stop)

    def _burned_check_waits(self, probe, path):
        """True while the file scan has not answered this file's burned-in caption check and still will; a file with captions in its picture is never captioned."""
        waits = getattr(self.facts_scanner, "burned_check_waits", None)
        if waits is None:
            return False
        try:
            return bool(waits(probe, path))
        except Exception as wait_error:
            _log_swallowed("server_captions: asking whether %s still waits for its burned-in caption check" % os.path.basename(str(path)), wait_error)
            return False

    def _switched_off(self):
        """True when the program's Full Captions Scan switch is off; read again at most every CAPTION_SCAN_SWITCH_READ_S, so a piece in progress stops within that time of the switch."""
        # WARNING: owner 2026-12-26 (send_logs105: "i turned of captions scans to see them speed up and they didnt"): the switch was read only when a pass began (up to CAPTION_SCAN_REORDER_S, 5 min, apart), so the scan carried on after it was turned off; it is read before each file and each piece, and while a piece is being captioned.
        if self.enabled_fn is None:
            return False
        now = time.monotonic()
        if now - getattr(self, "_switch_read_at", -1e9) >= CAPTION_SCAN_SWITCH_READ_S:
            self._switch_read_at = now
            try:
                off = not self.enabled_fn()
            except Exception as switch_error:
                _log_swallowed("server_captions: reading the Full Captions Scan switch", switch_error)
                off = False
            if off and not getattr(self, "_switch_off", False):
                log.info("[CAPTION SCAN] the Full Captions Scan switch is off: the scan stops now")
            self._switch_off = off
        return bool(getattr(self, "_switch_off", False))

    def _caption_in_order(self, order, probe, live_keys, started):
        """Captions the files of order that still need it; (pieces saved, whether the whole order was gone through, whether any file still needed captions)."""
        done, wanted_any = 0, False
        for air_at, path in order:
            if self._stop.is_set() or self.pacer.stopped or time.monotonic() - started >= CAPTION_SCAN_REORDER_S or self._switched_off():
                return done, False, wanted_any
            try:
                wanted = self._wants(probe, path, live_keys)
            except Exception as exc:
                log.warning("[CAPTION SCAN] could not check %s: %s", os.path.basename(path), exc)
                continue
            if wanted is None:
                continue
            wanted_any = True
            if self._burned_check_waits(probe, path):
                continue
            done += self.caption_file(path, wanted[0], wanted[1], air_at)
            norm = os.path.normcase(os.path.normpath(path))
            if any(norm in waiting for _total, waiting in self.caption_counts.values()):
                try:
                    if self._wants(probe, path, set()) is None:
                        for _total, waiting in self.caption_counts.values():
                            waiting.discard(norm)
                except Exception as recheck_error:
                    _log_swallowed("server_captions: checking whether %s is captioned whole for the tray's load bar" % os.path.basename(str(path)), recheck_error)
        return done, True, wanted_any

    def _regular_order(self, hub, now, still_needed):
        """[(clock time it airs or None, path)] of the regular channels' files: their airings in time order (read under the setup in use), then every other file they schedule; [] while the program is open or there are no regular channels."""
        paths = self.facts_scanner._regular_paths() if hasattr(self.facts_scanner, "_regular_paths") else {}
        if not paths:
            return []
        slots = [(None, channels, config) for _regular_id, channels, config in server_scanner.read_slots(paths)]
        order, _caught_up = scan_plan(airing_order(hub, slots, now, watched=self._watched()), now, still_needed)
        planned = {os.path.normcase(os.path.normpath(path)) for _at, path in order}
        rest = [(None, path) for path in server_scanner.scheduled_paths(paths) if os.path.normcase(os.path.normpath(path)) not in planned]
        return list(order) + rest

    def _run(self):
        try:
            while not self._stop.is_set():
                if self.pacer.stopped:
                    self._close_model()
                    self.pacer.wait_until_calm(self._stop)
                    continue
                try:
                    worked = self.scan_once() > 0
                except Exception:
                    log.exception("[CAPTION SCAN] pass failed")
                    worked = False
                if not worked:
                    # WARNING: with nothing to caption the model is let go, so it holds no memory while the scan waits.
                    self._close_model()
                    self._stop.wait(CAPTION_SCAN_IDLE_LOOK_S)
        finally:
            self._close_model()


__all__ = ["CaptionPacer", "CaptionScanner", "airing_order", "scan_plan", "next_midnight"]
