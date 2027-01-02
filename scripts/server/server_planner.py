"""The server's own schedule for every profile it serves (owner 2026-11-24): "the profile is built. a schedule is made, its stored in the HUB, its shared with the user", with the program open or closed, "keeping a constant 7 day cache of scheduled info".

The service works each served profile's channels out with the program's own planner (schedule_planner, the code the guide's future rows use), from the positions saved in the profile, and keeps the rows in this server's HUB under the profile's scope for HUB_FUTURE_HOURS_AHEAD (8 days). It plans at start, when a profile's file changes, and at midnight on a station-clock countdown, when the day that ended drops off and a new last day is added.
"""
from __future__ import annotations

import copy
import logging
import os
import threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager

import server_clock
import server_scanner
import station_clock


# WARNING: owner 2027-01-01 ("make sure you isolate server only jobs so they dont get carried over to the regular mode"): one planner works both out, so each line says whose schedule it was: a server profile's, or Regular mode's on the thread that sets plan_for.regular.
plan_for = threading.local()


class _WhosePlan(logging.Filter):
    """Names Regular mode in the lines written while its schedule is planned."""

    def filter(self, record):
        if getattr(plan_for, "regular", False):
            record.msg = str(record.msg).replace("[SERVER PLAN]", "[REGULAR PLAN]")
        return True


log = logging.getLogger(__name__)
log.addFilter(_WhosePlan())

# ============================================================================
# SECTION: Settings
# ============================================================================
try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    logging.getLogger(__name__).warning("[FAILURE] server_planner: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None


# WARNING: the fallback values below must match the same names in performance_governor.py; they are used only when that module fails to import.
HOURS_AHEAD = _gov.HUB_FUTURE_HOURS_AHEAD if _gov is not None else 192.0
ROWS_BEHIND_S = _gov.SERVER_ROWS_BEHIND_S if _gov is not None else 10800.0
ROW_ON_AIR_LOOK_S = _gov.ROW_ON_AIR_LOOK_S if _gov is not None else 60.0
PLAN_RETRY_S = _gov.SERVER_PLAN_RETRY_SECONDS if _gov is not None else 120.0
# WARNING: the fallback below must match SERVER_PLAN_LENGTHS_RECHECK_SECONDS in performance_governor.py; it is used only when that module fails to import.
PLAN_LENGTHS_RECHECK_S = _gov.SERVER_PLAN_LENGTHS_RECHECK_SECONDS if _gov is not None else 300.0
# WARNING: the fallbacks below must match MOVED_FILE_LENGTH_MATCH_SECONDS and SERVER_MOVED_FILE_RETRY_SECONDS in performance_governor.py; they are used only when that module fails to import.
MOVED_LENGTH_MATCH_S = _gov.MOVED_FILE_LENGTH_MATCH_SECONDS if _gov is not None else 3.0
MOVED_RETRY_S = _gov.SERVER_MOVED_FILE_RETRY_SECONDS if _gov is not None else 600.0
# WARNING: the fallback below must match SERVER_PLAN_ON_AIR_MOVE_LOG_SECONDS in performance_governor.py; it is used only when that module fails to import.
ON_AIR_MOVE_LOG_S = getattr(_gov, "SERVER_PLAN_ON_AIR_MOVE_LOG_SECONDS", 2.0) if _gov is not None else 2.0
# WARNING: the fallback number below must match SERVER_PLAN_MISSING_CONFIRM_SECONDS in performance_governor.py; it is used only when that module fails to import.
MISSING_CONFIRM_S = getattr(_gov, "SERVER_PLAN_MISSING_CONFIRM_SECONDS", 600.0) if _gov is not None else 600.0
# WARNING: the fallback below must match INTRO_SEED_AVI_TRIES in performance_governor.py; it is used only when that module fails to import.
INTRO_SEED_AVI_TRIES = getattr(_gov, "INTRO_SEED_AVI_TRIES", 24) if _gov is not None else 24
# WARNING: the name under which the HUB keeps, per channel, where the server's blocks ended (plan_state); a profile with no built block is planned from it.
DAY_PROGRESS = "day_progress"
# WARNING: owner 2026-12-25 ("i want it to work correctly, built correctly, pipelined correctly so it gets the correct answer every time"): what a channel's written rows were planned from, and since when a file in its rows ahead has been missing.
PLAN_INPUTS = "plan_inputs"
MISSING_SINCE = "missing_since"
LEFT_OUT = "left_out_for_length"
HAD_BREAKS = "planned_with_breaks"
OLD_ROWS = "its rows were written by the scheduler Regular mode had before V3.4.5"


# ============================================================================
# SECTION: Planning one channel
# ============================================================================


def channel_is_active(ch_info):
    """True for a channel the profile airs; a channel record without the "active" mark is on, as everywhere in the program."""
    return isinstance(ch_info, dict) and bool(ch_info.get("active", True))


def newest_sets_only(rows):
    """The rows of each block's newest set ("<block>#g<n>"): a block planned again opens a new set and keeps the old one's unaired rows, which must not be sent twice."""
    # WARNING: owner logs 2026-11-25 (send_logs_tray5): every 2-minute planning pass opened new sets for ch07 and its rows ahead grew 486, 880, 1270, 1658 with the old sets sent alongside.
    def _set_of(row):
        key = str(row.get("slot_key", ""))
        base, _sep, gen = key.partition("#g")
        return base, int(gen) if gen.isdigit() else 0
    newest = {}
    for row in rows:
        base, gen = _set_of(row)
        newest[base] = max(newest.get(base, gen), gen)
    return [row for row in rows if _set_of(row)[1] == newest[_set_of(row)[0]]]


def planners_rows(rows):
    """The rows of the planner's own sets ("<block>@<start>") when there are any, else all of them, the newest set of each block only; rows the program on this computer filed under the plain block name while it worked a channel out itself never mix with the plan."""
    own = [r for r in rows if "@" in str(r.get("slot_key", ""))]
    return newest_sets_only(own if own else rows)


def _name_of(path):
    """A file's name without its type and without spaces, marks or capitals: "Bones S04E01 The Yanks.mp4" and "bones_s04e01_the_yanks.mkv" are one name."""
    return "".join(c for c in os.path.splitext(os.path.basename(str(path)))[0].lower() if c.isalnum())


def find_moved_files(library, missing, path_exists=os.path.exists):
    """{old path: new path} for lineup files no longer where they were, found in the HUB: a file the HUB knows under the same name (any type, any folder) that is there now, with the same length as the old one, within MOVED_LENGTH_MATCH_S; only one sure match counts. A file the HUB has no such entry for is left (the scan makes its entry when it is in a lineup)."""
    # WARNING: owner 2026-12-11: "grab the new location and start scanning the new media. if it matches by name another HUB entry, same length, proved to be the same file. then update that info. if not create it a new HUB entry. that easy"
    if not missing:
        return {}
    wanted = {}
    for old in missing:
        wanted.setdefault(_name_of(old), []).append(old)
    with library._lock:
        rows = library._conn.execute("SELECT p.norm_path, l.duration FROM path_keys p JOIN library l ON l.content_key = p.content_key").fetchall()
    lengths = {norm: dur for norm, dur in rows}
    by_name = {}
    for norm, dur in rows:
        name = _name_of(norm)
        if name in wanted and dur:
            by_name.setdefault(name, []).append((norm, float(dur)))
    found, used = {}, set()
    for name, olds in wanted.items():
        for old in olds:
            old_len = lengths.get(os.path.normpath(os.path.abspath(str(old))).lower())
            if not old_len:
                continue
            sure = [n for n, d in by_name.get(name, ()) if n not in used and abs(d - float(old_len)) <= MOVED_LENGTH_MATCH_S
                    and n != os.path.normpath(os.path.abspath(str(old))).lower() and path_exists(n)]
            if len(sure) != 1:
                continue
            used.add(sure[0])
            try:
                import media_library
                found[old] = media_library.real_case_path(sure[0])
            except Exception as caught_error:
                _log_swallowed("server_planner: the new place's capital letters", caught_error)
                found[old] = sure[0]
    return found


def channel_media_keys(ch_info):
    """Every file a channel's lineups name (its schedules and holiday schedules, both halves of a pair), normalised for comparing."""
    keys = set()
    for container in ("schedules", "holiday_schedules"):
        for items in ((ch_info or {}).get(container) or {}).values():
            for item in items or ():
                if isinstance(item, dict):
                    for field in ("path", "file", "pair_ep1_path", "pair_ep2_path"):
                        if item.get(field):
                            keys.add(os.path.normcase(os.path.normpath(str(item[field]))))
                elif item:
                    keys.add(os.path.normcase(os.path.normpath(str(item))))
    return keys


def with_row_on_air(hub, channel_key, now_epoch, rows, media=None):
    """The rows to send with the row on air added when the program on this server marked it airing (it is no longer a planned row) and no planned row covers now; in start order."""
    # WARNING: owner logs 2026-11-29 (send_logs101 and 103): the program on the server PC aired the profile, so World Beyond S01E08's row was marked airing; the rows sent after the profile was edited held only planned rows, which began at its end 9 minutes later, and the User showed Static over the show the server still aired.
    # WARNING: 3-day test, 2027-01-01: a row the program marked airing in the last moments can begin just after now_epoch (the time was read before the rows were); it is added too, or the show is missing from the rows sent.
    have = {(str(r.get("slot_key")), int(r.get("position") or 0)) for r in rows}
    covered = any(float(r["planned_start"]) <= now_epoch < float(r["planned_start"]) + float(r.get("used_length") or 0) for r in rows)
    on_air = [r for r in hub.rows_between(channel_key, now_epoch, now_epoch + ROW_ON_AIR_LOOK_S, now_epoch, full=True)
              if r.get("state") == "airing" and (str(r.get("slot_key")), int(r.get("position") or 0)) not in have
              and (not covered or float(r["planned_start"]) > now_epoch)]
    if media is not None:
        # WARNING: owner 2026-12-11 (send_logs2, "the server profile is setup but the streaming side is not picking up the media"): the row on air from the profile's old media (Bones S04E01, moved by the Media Organizer since) was sent with the new plan, so the User opened it, got 404 and showed Static; a row on air is sent only while its file is still in the channel's lineups.
        on_air = [r for r in on_air if os.path.normcase(os.path.normpath(str(r.get("path") or ""))) in media]
    if not on_air:
        return rows
    return sorted(rows + on_air[-1:], key=lambda r: (float(r["planned_start"]), str(r.get("slot_key", "")), int(r.get("position") or 0)))


def why_not_planned(ch_info):
    """The reason plan_channel gave no plan for a channel, in words for the log."""
    if ch_info.get("is_visualizer", False):
        return "no songs this server can play"
    if ch_info.get("scheduling_mode", "random_slots") == "marathon" and not ch_info.get("schedules", {}).get("Marathon"):
        return "no Marathon list"
    seed = (ch_info.get("playback_log") or {}).get("intro_seed")
    if not isinstance(seed, int) or isinstance(seed, bool):
        return "no start number saved yet (the program has not aired it)"
    import media
    if media.get_duration_hub() is None:
        return "no file lengths can be read (the service's length reader isn't installed)"
    paths = [i.get("path", i.get("file", "")) if isinstance(i, dict) else str(i) for items in (ch_info.get("schedules") or {}).values() for i in (items or [])]
    if paths and not any(media.read_track_duration(p, 0)[1] == media.DURATION_MEASURED for p in paths[:400]):
        return "none of its files has a measured length yet (they are planned once the scan has measured them)"
    return "nothing to air (no lineup could be built from its files)"


def _block_before(block_mode, now):
    """The key of the block that aired before the one now is inside (the last one before now when now is in a gap of the layout), or None."""
    import datetime
    import media
    on_air = media.block_key_containing(block_mode, now)
    moment = now
    for _step in range(4 * 48):
        moment = moment - datetime.timedelta(minutes=15)
        key = media.block_key_containing(block_mode, moment)
        if key and key != on_air:
            return key
    return None


def _cycle_on_air_rows(ch_info, built, now, before_epoch):
    """(set key, rows) of each cycle of the built block that the program recorded in the channel's guide ledger and that is still airing or still to come before before_epoch: the plan itself starts where that cycle ends, so without it nothing from the server covers now."""
    import media
    import schedule_planner
    now_abs = now.toordinal() * 86400 + media.seconds_since_midnight_of(now)
    out = []
    for rec_id, rec in sorted(((ch_info.get("playback_log") or {}).get(media.GUIDE_AIRED_LEDGER_KEY) or {}).items()):
        if not isinstance(rec, dict) or str(rec_id).rsplit("@", 1)[0] != str(built):
            continue
        start = int(rec.get("start", 0) or 0)
        timeline = rec.get("timeline") or []
        end = start + max(float(rec.get("total", 0) or 0),
                          max((float(e.get("start_time", 0) or 0) + float(e.get("duration", 0) or 0) for e in timeline if isinstance(e, dict)), default=0.0))
        if end <= now_abs:
            continue
        rows = [r for r in _measured_lengths(media.schedule_rows_from_timeline(timeline, schedule_planner.broadcast_epoch_of(start)))
                if before_epoch is None or float(r.get("planned_start") or 0) < before_epoch - 0.5]
        if rows and before_epoch is not None:
            last = rows[-1]
            last["used_length"] = max(0.0, min(float(last["used_length"]), before_epoch - float(last["planned_start"])))
            if last.get("guide_entry"):
                last["guide_entry"] = media.guide_entry_cut(last["guide_entry"], last["used_length"])
        if rows:
            out.append(("%s@%d" % (built, start), rows))
    return out


def _measured_lengths(rows):
    """The rows of a recorded cycle with every guessed show length replaced by the file's measured one and the rows after it moved by the difference, so the cycle ends where the plan, worked out with the measured lengths, begins."""
    # WARNING: owner logs 2026-11-27 (send_logs75 to 78): the program recorded World Beyond S01E07 with a length that ended at 18:25:26; its real length ends at 18:37:13, where the plan began, so every computer had no row from 18:25 to 18:37 and the Users showed Static for 12 minutes while the episode played on the server.
    import media
    shift = 0.0
    out = []
    for row in rows:
        row = dict(row)
        row["planned_start"] = float(row["planned_start"]) + shift
        entry = row.get("guide_entry") or {}
        if row.get("length_source") == "estimate" and row.get("kind") != "commercial" and not entry.get("interior_cut"):
            seconds, kind = media.read_track_duration(row.get("path") or "", 0)
            if kind == media.DURATION_MEASURED and seconds and seconds > 0:
                measured = max(0.0, float(seconds) - float(entry.get("seek_offset", 0) or 0))
                shift += measured - float(row.get("used_length") or 0)
                row["used_length"] = measured
                row["length_source"] = "measured"
                if row.get("guide_entry"):
                    row["guide_entry"] = dict(entry, duration=measured)
        out.append(row)
    return out


def _held_rows_for_holes(hub, channel_key, written, now_epoch, until_epoch):
    """[rows] of what the HUB already holds for every stretch between now and until_epoch that this pass left without a row, cut to that stretch: the show on air keeps airing as it was planned instead of the channel going to Static."""
    # WARNING: owner 2026-11-27: "i cant have every update messing with scheduling"
    spans = sorted((float(r["planned_start"]), float(r["planned_start"]) + float(r.get("used_length") or 0)) for r in written)
    holes = []
    at = float(now_epoch)
    for start, end in spans:
        if end <= at:
            continue
        if start > at + 1.0:
            holes.append((at, min(start, until_epoch)))
        at = max(at, end)
        if at >= until_epoch:
            break
    if at < until_epoch - 1.0:
        holes.append((at, until_epoch))
    held = []
    for hole_a, hole_b in holes:
        if hole_b - hole_a <= 1.0:
            continue
        # WARNING: audit 2026-12-13 (the OFF AIR after a replan, S711): the show on air is a row marked airing, and reading only the planned rows left a hole where it was; the rows on air are kept too, read the same way the on-air guard reads them (hub.show_on_air).
        for row in hub.planned_rows_between(channel_key, hole_a, hole_b, with_airing=True):
            start = float(row["planned_start"])
            # WARNING: a row is copied with its own start, so the place in its file stays right; one that began before the hole is taken only when the hole begins now (nothing new airs now).
            if start < hole_a - 0.5 and hole_a > float(now_epoch) + 0.5:
                continue
            end = min(start + float(row.get("used_length") or 0), hole_b)
            if end <= max(start, hole_a):
                continue
            entry = row.get("guide_entry") or {}
            if entry and end < start + float(row.get("used_length") or 0) - 0.5:
                import media
                entry = media.guide_entry_cut(entry, end - start)
            held.append({"position": len(held), "path": row.get("path") or "", "kind": row.get("kind") or "episode",
                         "planned_start": start, "used_length": end - start, "length_source": row.get("length_source") or "measured",
                         "continuation": bool(row.get("kind") != "commercial" and (entry.get("seek_offset", 0) or 0) > 0),
                         "guide_entry": entry})
    return held


def first_show_path(channel_key, ch_info, config, now, path_exists, seed):
    """The file of the first show (not a commercial) that is on air now or comes next on a channel if its start number were seed, worked out the same way plan_channel works a channel out; None when it cannot be worked out (a Marathon or Visualizer channel, or nothing to air)."""
    import media
    import schedule_planner
    if ch_info.get("is_visualizer", False) or ch_info.get("scheduling_mode", "random_slots") == "marathon":
        return None
    snap = schedule_planner.snapshot(ch_info)
    snap.setdefault("playback_log", {})
    snap["playback_log"]["intro_seed"] = int(seed)
    if not snap["playback_log"].get("sched_block_key"):
        snap["playback_log"]["sched_block_key"] = _block_before(snap.get("block_mode", "full_day"), now) or ""
    forced = media.holiday_forced_key_for_channel(config, channel_key)
    projected = schedule_planner.project_station(channel_key, snap, now, path_exists, lambda offset: "%d:%d" % (int(seed), int(offset)),
                                                 forced, 1, require_block_on_air=False)
    if projected is None or not projected[0]:
        return None
    now_epoch = now.timestamp()
    for _name, _key, abs_start, timeline, total in projected[0]:
        start = schedule_planner.broadcast_epoch_of(abs_start)
        for row in media.schedule_rows_from_timeline(timeline, start):
            if row["kind"] == "episode" and row["planned_start"] + row["used_length"] > now_epoch:
                return row["path"]
    return None


def has_start_number(ch_info):
    """True when the channel has a saved start number."""
    seed = (ch_info.get("playback_log") or {}).get("intro_seed")
    return isinstance(seed, int) and not isinstance(seed, bool)


def draw_start_number(channel_key, ch_info, config, now, path_exists):
    """A new random start number for a channel, one whose first show is not an AVI when the channel has anything else to start with, the same way the program draws one."""
    import random
    draw = random.SystemRandom()
    first = draw.getrandbits(48)
    naive = now.replace(tzinfo=None) if getattr(now, "tzinfo", None) is not None else now
    seed = first
    for attempt in range(1, INTRO_SEED_AVI_TRIES + 1):
        try:
            path = first_show_path(channel_key, ch_info, config, naive, path_exists, seed)
        except Exception as exc:
            log.warning("[SERVER PLAN] ch%s: the first show of a new start number could not be worked out; the number is drawn without the AVI check: %s", channel_key, exc)
            return first
        if path is None:
            return first
        if not str(path).lower().endswith(".avi"):
            return seed
        seed = draw.getrandbits(48)
    return first


def save_start_number(slot_path, channel_key, seed):
    """Writes a channel's start number into the profile's file unless one is there already; returns the number the file holds afterwards, or None when the file could not be read or written."""
    import json
    key = str(channel_key).zfill(2)
    try:
        with open(slot_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        channels = data.get("channels") if isinstance(data, dict) else None
        ch_info = channels.get(key) if isinstance(channels, dict) else None
        if not isinstance(ch_info, dict):
            log.warning("[SERVER PLAN] ch%s: the profile's file %s no longer has this channel; no start number was saved", key, slot_path)
            return None
        plog = ch_info.get("playback_log")
        if not isinstance(plog, dict):
            plog = ch_info["playback_log"] = {}
        if has_start_number(ch_info):
            return plog["intro_seed"]
        plog["intro_seed"] = int(seed)
        tmp = "%s.start_number.tmp" % slot_path
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=4)
        os.replace(tmp, slot_path)
        return int(seed)
    except (OSError, ValueError) as exc:
        log.warning("[SERVER PLAN] ch%s: the start number could not be saved in the profile's file %s: %s", key, slot_path, exc)
        return None


def _clock_text(epoch):
    import time as _time
    return _time.strftime("%H:%M:%S", _time.localtime(float(epoch)))


def _position_total(show_pos):
    """The saved show positions added up (a change between passes shows as a different number), or '?' when they are not numbers."""
    try:
        return str(sum(int(v) for v in (show_pos or {}).values() if not isinstance(v, (dict, list))))
    except (TypeError, ValueError):
        # WARNING: the normal end for positions saved in another shape: the log line shows "?" for them.
        return "?"


def _row_on_air(placed_sets, now_epoch):
    """(set key, row) of the show (not a commercial) a pass planned on air at now_epoch, the earliest one when two overlap, or None."""
    on = [(set_key, r) for set_key, rows in placed_sets for r in rows
          if r.get("kind") != "commercial" and r.get("planned_start") is not None
          and float(r["planned_start"]) <= now_epoch < float(r["planned_start"]) + float(r.get("used_length") or 0)]
    return min(on, key=lambda item: float(item[1]["planned_start"])) if on else None


def _same_show_on_air(found, held_on_air):
    """Whether a pass's show on air (set key, row) is the file the HUB has on air, starting within ON_AIR_MOVE_LOG_S of it."""
    if found is None or held_on_air is None:
        return False
    row = found[1]
    return (os.path.normcase(os.path.normpath(str(row.get("path") or ""))) == os.path.normcase(os.path.normpath(str(held_on_air["path"] or "")))
            and abs(float(row["planned_start"]) - float(held_on_air["planned_start"])) < ON_AIR_MOVE_LOG_S)


def note_on_air_move(channel_key, placed_sets, now_epoch, details, held_on_air):
    """Writes one [SERVER PLAN] warning when the show on air of a channel, as this pass planned it, is not the show the HUB has on air (hub.show_on_air, read before the pass wrote) or starts ON_AIR_MOVE_LOG_S or more away from it, with what the pass worked from (details); returns the line, or None when nothing moved."""
    # WARNING: owner 2026-12-11 ("add some logs in case it happens again we can track it"): before 19:40 the server moved ch07's Day of the Dead start back again and again, about every 3 minutes, and the update had deleted the service log that would say why.
    # WARNING: owner logs 2026-12-13 (send_logs22): the midnight pass cut The Interview with about 54 minutes left and wrote nothing, because the line compared only with a pass held in memory and the service had restarted at 21:55; it compares with the HUB now.
    try:
        if held_on_air is None:
            return None
        found = _row_on_air(placed_sets, now_epoch)
        if _same_show_on_air(found, held_on_air):
            return None
        h_name = os.path.basename(str(held_on_air["path"] or "").replace("\\", "/"))
        h_start, h_end, h_set = float(held_on_air["planned_start"]), float(held_on_air["show_end"]), held_on_air["slot_key"]
        if found is None:
            line = ("[SERVER PLAN] ch%s: this pass has no show on air where the HUB has %s (until %s, the HUB's set %s); %s"
                    % (channel_key, h_name, _clock_text(h_end), h_set, details))
        else:
            set_key, row = found
            name = os.path.basename(str(row.get("path") or "").replace("\\", "/"))
            start = float(row["planned_start"])
            if os.path.normcase(os.path.normpath(str(row.get("path") or ""))) == os.path.normcase(os.path.normpath(str(held_on_air["path"] or ""))):
                line = ("[SERVER PLAN] ch%s: the show on air %s starts at %s this pass, %+.0f s from the %s the HUB holds (set %s, the HUB's set %s); %s"
                        % (channel_key, name, _clock_text(start), start - h_start, _clock_text(h_start), set_key, h_set, details))
            else:
                line = ("[SERVER PLAN] ch%s: the show on air changed from %s (the HUB has it until %s) to %s from %s before its slot ended (set %s, the HUB's set %s); %s"
                        % (channel_key, h_name, _clock_text(h_end), name, _clock_text(start), set_key, h_set, details))
        log.warning(line)
        return line
    except Exception as error:
        _log_swallowed("server_planner: comparing the show on air with the HUB", error)
        return None


def _keep_show_on_air(channel_key, sets, now_epoch, held_on_air):
    """(sets, held rows): when this pass would cut or move the show the HUB has on air, the HUB's rows from that show to its end (commercial breaks between its parts included) are kept as they are and every row of this pass before that end is left out, the one running across it cut to start there; otherwise the sets unchanged and no held rows."""
    # WARNING: owner 2026-12-13 ("cant i just watch a movie from beginning to end"): the midnight pass started 12/13 at 23:59:58 while The Interview had about 54 minutes left; a pass never cuts the show on air.
    if held_on_air is None or _same_show_on_air(_row_on_air(sets, now_epoch), held_on_air):
        return sets, []
    end = float(held_on_air["show_end"])
    if end <= now_epoch + 1.0:
        return sets, []
    held = []
    for row in held_on_air["rows"]:
        entry = row.get("guide_entry") or {}
        held.append({"position": len(held), "path": row.get("path") or "", "kind": row.get("kind") or "episode",
                     "planned_start": float(row["planned_start"]), "used_length": float(row.get("used_length") or 0),
                     "length_source": row.get("length_source") or "measured",
                     "continuation": bool(row.get("kind") != "commercial" and (entry.get("seek_offset", 0) or 0) > 0),
                     "guide_entry": entry or None})
    # WARNING: owner 2026-12-25 (send_logs97/98, ch31 18:42:44: "im watching Holes ... the tv guide ... is still saying im watching the last movie"): this pass had Richie Rich from 18:53:22, so the row it had on air at the kept show's end was the rest of Richie Rich from 378.9 s, the movie the kept rows had just aired to its end; it was written, the User would not air it again and played 5058 s ahead of its rows from then on, so the guide named a movie the screen had passed. The kept show's own file in this pass's rows at and after its end (its parts and the breaks between them) is dropped, and the rows after it move up to start where the kept show ends, so nothing airs twice and no hole is left.
    held_key = os.path.normcase(os.path.normpath(str(held_on_air["path"] or "")))
    timed = sorted(((float(r["planned_start"]), r) for _k, rs in sets for r in rs if r.get("planned_start") is not None), key=lambda item: item[0])
    late = [(start, row) for start, row in timed if start + float(row.get("used_length") or 0) > end + 0.5]
    dropped = set()
    for n, (start, row) in enumerate(late):
        if row.get("kind") == "commercial":
            next_show = next((r for _s, r in late[n + 1:] if r.get("kind") != "commercial"), None)
            if next_show is not None and os.path.normcase(os.path.normpath(str(next_show.get("path") or ""))) == held_key:
                dropped.add(id(row))
                continue
            break
        if os.path.normcase(os.path.normpath(str(row.get("path") or ""))) != held_key:
            break
        dropped.add(id(row))
    pull = 0.0
    straddle = next(((start, row) for start, row in late if id(row) not in dropped and start < end - 0.5), None)
    if straddle is not None:
        pull = end - straddle[0]
    if dropped:
        after = [start for start, row in timed if id(row) not in dropped and start >= end - 0.5]
        last_dropped_stop = max(start + float(row.get("used_length") or 0) for start, row in timed if id(row) in dropped)
        first_next = min(after) if after else last_dropped_stop
        pull = end - first_next if straddle is None else pull
        log.warning("[SERVER PLAN] ch%s: this pass had %d row(s) of %s, which the kept rows aired to its end, at and after %s; they are left out and the %d row(s) after them move %+.0f s to start at %s",
                    channel_key, len(dropped), os.path.basename(str(held_on_air["path"] or "").replace("\\", "/")), _clock_text(end), len(after), pull, _clock_text(end))
    out = []
    for set_key, rows in sets:
        kept = []
        for row in rows:
            if row.get("planned_start") is None:
                kept.append(row)
                continue
            if id(row) in dropped:
                continue
            start = float(row["planned_start"])
            stop = start + float(row.get("used_length") or 0)
            if start >= end - 0.5:
                if pull:
                    row = dict(row)
                    row["planned_start"] = start + pull
                kept.append(row)
            elif stop > end + 0.5:
                # WARNING: owner 2026-12-25 ("cant i just watch a movie from beginning to end", 2026-12-13, and "pipelined correctly so it gets the correct answer every time"): the show this pass had on air at the kept show's end is not joined partway in; it starts from its own start where the kept show ends, and every row after it moves on by as much.
                row = dict(row)
                row["planned_start"] = end
                kept.append(row)
        if kept:
            out.append((set_key, kept))
    log.warning("[SERVER PLAN] ch%s: this pass would have cut the show on air %s (the HUB has it until %s, set %s); its %d row(s) to that end are kept and this pass's plan starts at %s",
                channel_key, os.path.basename(str(held_on_air["path"] or "").replace("\\", "/")), _clock_text(end), held_on_air["slot_key"], len(held), _clock_text(end))
    return out, held


def _block_start_second(block_mode, block_key):
    """The broadcast wall second (day number * 86400 + seconds since that midnight) a block key starts at in a block mode, or None when the key is not one of that mode's blocks."""
    import media
    parsed = media._parse_block_key(block_key)
    if not parsed:
        return None
    for name, start_hour, _end_hour in media._block_layout(block_mode):
        if name == parsed[1]:
            return parsed[0] * 86400 + start_hour * 3600
    return None


def _block_after(block_mode, block_key):
    """The key of the block that starts next after block_key in a block mode, or None."""
    import datetime
    import media
    begun = _block_start_second(block_mode, block_key)
    if begun is None:
        return None
    for ordinal in range(int(begun // 86400), int(begun // 86400) + 3):
        for name, start_hour, _end_hour in media._block_layout(block_mode):
            if ordinal * 86400 + start_hour * 3600 > begun + 0.5:
                day = datetime.date.fromordinal(ordinal)
                return "%d_%d_%s" % (day.year, day.timetuple().tm_yday, name)
    return None


def _kept_block_end(block_mode, block_key, state):
    """The broadcast wall second a kept block ended: where it ran past its end to, or else the start of the next block; None when the key is unreadable."""
    if state.get("overrun_end") is not None:
        return float(state["overrun_end"])
    nxt = _block_after(block_mode, block_key)
    return _block_start_second(block_mode, nxt) if nxt else None


def _kept_progress_start(hub, channel_key, snap, now):
    """For a channel whose profile holds no built block, puts into the snapshot where the server kept that the last block that has fully aired ended (DAY_PROGRESS in the HUB): that block's key, the show positions, the commercial place, the show orders and how far it ran past its end. A block still running past its end at now is not started from, so the show it has on air stays in the plan. With nothing kept yet it starts from the block before the one on air with the profile's saved positions, as before. Returns (the block the plan starts from, the kept days)."""
    # WARNING: owner logs 2026-12-13 (send_logs22, the server's profile): ch06's profile holds no built block and no positions, so every pass started over from "the day before, at midnight, from the first movie"; within a day the passes agreed, but at midnight the day before became another day, the long run of 12/12 was dropped and 12/13 started at 23:59:58, cutting The Interview. The server keeps where each block ended instead, so every pass starts from the same block.
    import media
    mode = snap.get("block_mode", "full_day")
    plog = snap["playback_log"]
    before = _block_before(mode, now) or ""
    before_at = _block_start_second(mode, before)
    now_abs = now.toordinal() * 86400 + media.seconds_since_midnight_of(now)
    kept = hub.plan_state(channel_key, DAY_PROGRESS)
    days = kept.get("days") if isinstance(kept, dict) and isinstance(kept.get("days"), dict) else {}
    usable = sorted((k for k, v in days.items() if isinstance(v, dict) and _block_start_second(mode, k) is not None
                     and before_at is not None and _block_start_second(mode, k) <= before_at),
                    key=lambda k: _block_start_second(mode, k))
    ended = [k for k in usable if (_kept_block_end(mode, k, days[k]) or 0) <= now_abs + 0.5]
    if ended:
        base = ended[-1]
        state = days[base]
    elif usable:
        base = usable[0]
        state = days[base]
    else:
        base = before
        state = {"show_pos": plog.get("show_pos") or {}, "commercial_next_pos": media.carried_commercial_state(plog),
                 "show_order": plog.get("show_order") or {}, "overrun_end": (plog.get(media.BLOCK_OVERRUN_KEY) or {}).get(before)}
        days = {}
        if state["overrun_end"] is None and not state["show_pos"] and not hub.rows_between(channel_key, 0.0, now.timestamp(), now.timestamp()):
            # WARNING: a channel that never aired anything begins with its first show on the half hour the clock is in; worked out from midnight, a channel set up at 9 in the evening came on at episode 7.
            state["overrun_end"] = float(int(now_abs) // 1800 * 1800)
        log.info("[SERVER PLAN] ch%s: no saved progress in the HUB yet, the plan starts from %s (the block before the one on air) with the profile's saved positions; where each block ends is kept from now on",
                 channel_key, base or "none")
    plog["sched_block_key"] = base
    plog["show_pos"] = state.get("show_pos") or {}
    plog["commercial_next_pos"] = state.get("commercial_next_pos")
    plog.pop("commercial_pos", None)
    plog["show_order"] = state.get("show_order") or {}
    plog[media.BLOCK_OVERRUN_KEY] = {base: state["overrun_end"]} if state.get("overrun_end") is not None else {}
    for gone in ("block_anchors", "sched_cycle_boundary", "sched_cycle_total"):
        plog.pop(gone, None)
    if base and base not in days:
        days = dict(days, **{base: state})
    return base, days


def _keep_progress(hub, channel_key, snap, now, path_exists, order_seed_for, forced, base, days):
    """Keeps in the HUB, for every block from base to the one on air, where it ends as this pass planned it, stepped from base the way the plan was: a block that has ended keeps what was first kept for it, the block on air is worked out again each pass; written once to the log when an ended block's end is first kept."""
    import schedule_planner
    mode = snap.get("block_mode", "full_day")
    before = _block_before(mode, now) or ""
    before_at = _block_start_second(mode, before)
    keep = {base: days[base]} if base in days else {}
    try:
        key = _block_after(mode, base) if base else None
        for _step in range(64):
            if not key:
                break
            at = _block_start_second(mode, key)
            if at is None or (before_at is not None and at > before_at and key != _block_after(mode, before)):
                break
            if at is not None and before_at is not None and at <= before_at and key in days:
                keep[key] = days[key]
            else:
                keep[key] = schedule_planner.state_at_block_start(channel_key, snap, now, path_exists, order_seed_for, forced, _block_after(mode, key))
                if before_at is not None and at <= before_at:
                    log.info("[SERVER PLAN] ch%s: kept where %s ended (the next block starts at %s, %d show position(s)); every later pass starts from there",
                             channel_key, key, _clock_text(schedule_planner.broadcast_epoch_of(keep[key]["overrun_end"])) if keep[key].get("overrun_end") is not None else "its own start",
                             len(keep[key].get("show_pos") or {}))
            if key == _block_after(mode, before):
                break
            key = _block_after(mode, key)
        hub.set_plan_state(channel_key, DAY_PROGRESS, {"days": keep})
    except Exception as error:
        log.warning("[SERVER PLAN] ch%s: where the blocks end could not be kept in the HUB (%s); the next pass starts from what is kept there now: %s", channel_key, base or "none", error)


# ============================================================================
# SECTION: The written rows are the schedule
# ============================================================================


def plan_inputs(ch_info, config, channel_key):
    """A short fingerprint of everything a channel's plan is worked out from (its settings and lineups, its start number, the profile's settings, the holiday forcing it now); a pass whose fingerprint matches the one its rows were written from only adds what comes after them."""
    # WARNING: owner 2026-12-25 (send_logs97/98): every pass worked the whole 192 hours out again and wrote it over the rows ahead, so a file on F: that did not answer for a moment, or a length measured since, made ch31's day come out 84 minutes different from what was airing; the patch at the show on air then aired Richie Rich twice. The written rows are now the schedule, and only a change of what they were planned from plans them again.
    import hashlib
    import json
    import media
    own = {k: v for k, v in (ch_info or {}).items() if k != "playback_log"}
    plog = (ch_info or {}).get("playback_log") or {}
    facts = {"channel": own, "start_number": plog.get("intro_seed"), "config": config or {},
             "holiday": media.holiday_forced_key_for_channel(config or {}, channel_key)}
    return hashlib.sha1(json.dumps(facts, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def plan_reach(now):
    """The moment a channel's rows must reach: the midnight that ends the eighth day, counting today (the guide's seven days and the one waiting to take day 7's place at midnight)."""
    # WARNING: owner 2026-12-26 ("when it hits midnight ... day 8 takes the place of day 7 and a new day 8 cache is sent over"): the rows reach whole days, so a pass between midnights has nothing to add and sends nothing.
    import datetime as _dt
    days = max(1, int(round(HOURS_AHEAD / 24.0)))
    end_day = now.date() + _dt.timedelta(days=days)
    return _dt.datetime(end_day.year, end_day.month, end_day.day).timestamp()


def _block_of(slot_key):
    return str(slot_key).split("#g")[0]


def _rows_end(rows):
    ends = [float(r["planned_start"]) + float(r.get("used_length") or 0) for r in rows if r.get("planned_start") is not None]
    return max(ends) if ends else None


def _why_plan_again(hub, channel_key, inputs, live, now_epoch, path_exists, force):
    """Why a pass plans a channel's rows again instead of only adding to them, in words for the log, or None when the written rows stand."""
    import media
    if force:
        return force
    if not live:
        return "the HUB holds no rows ahead for it"
    kept = hub.plan_state(channel_key, PLAN_INPUTS)
    if kept is None and getattr(plan_for, "regular", False) and not any("@" in str(r.get("slot_key")) for r in live):
        return OLD_ROWS
    if kept is None:
        # WARNING: owner 2026-12-26 (send_logs102: "almost looks like a line going down around 3:15 to 3.20am that cuts off media and is replaced with off air spots"): the server's first pass after its update to V3.3.5 found no kept inputs and planned every channel again at 03:11:56, cutting every show on air; rows written before the inputs were kept stand, and these inputs are kept from now on.
        hub.set_plan_state(channel_key, PLAN_INPUTS, inputs)
        kept = inputs
    if kept != inputs:
        return "its settings, lineups, start number or holiday changed"
    ahead = [r for r in live if float(r["planned_start"]) > now_epoch]
    since = hub.plan_state(channel_key, MISSING_SINCE)
    since = dict(since) if isinstance(since, dict) else {}
    seen_missing = {}
    gone = []
    for row in ahead:
        path = str(row.get("path") or "")
        if not path or path in seen_missing:
            continue
        if path_exists(path):
            seen_missing[path] = False
            continue
        seen_missing[path] = True
        first = float(since.get(path, now_epoch))
        since[path] = first
        if now_epoch - first >= MISSING_CONFIRM_S:
            gone.append(path)
    since = {p: t for p, t in since.items() if seen_missing.get(p)}
    hub.set_plan_state(channel_key, MISSING_SINCE, since)
    if gone:
        return "%d file(s) in its rows ahead have been missing for %.0f s or more (%s)" % (
            len(gone), MISSING_CONFIRM_S, ", ".join(os.path.basename(g.replace("\\", "/")) for g in gone[:3]))
    for row in ahead:
        if row.get("length_source") != "estimate" or row.get("kind") == "commercial":
            continue
        entry = row.get("guide_entry") or {}
        seconds, kind = media.read_track_duration(row.get("path") or "", 0)
        if kind == media.DURATION_MEASURED and seconds and abs(max(0.0, float(seconds) - float(entry.get("seek_offset", 0) or 0)) - float(row.get("used_length") or 0)) > MOVED_LENGTH_MATCH_S:
            return "%s was planned with a guessed length and its measured one is %.0f s" % (os.path.basename(str(row.get("path") or "").replace("\\", "/")), float(seconds))
    return None


def _add_after_written(hub, channel_key, sets, live, now_epoch, reach=None):
    """Writes the sets of this pass the HUB does not hold yet, each one starting where the rows before it end (the written rows are never planned again); returns (rows written, set keys written)."""
    live_blocks = {}
    for r in live:
        if r.get("slot_key"):
            live_blocks.setdefault(_block_of(r.get("slot_key")), []).append(int(r.get("position") or 0))
    frontier = _rows_end(live)
    written, keys = 0, []
    for set_key, rows in sorted(sets, key=lambda item: min((float(r["planned_start"]) for r in item[1] if r.get("planned_start") is not None), default=0.0)):
        if _block_of(set_key) in live_blocks:
            # WARNING: a set the HUB holds only the front of (an earlier pass stopped at the hours-ahead edge) gets the rest of its rows, from where the written rows end; the rows it holds stay as they are.
            last = max(live_blocks[_block_of(set_key)])
            rows = [r for r in rows if int(r.get("position") or 0) > last]
            if not rows:
                continue
        timed = [r for r in rows if r.get("planned_start") is not None]
        if not timed:
            continue
        first = min(float(r["planned_start"]) for r in timed)
        end = _rows_end(timed)
        if frontier is not None and end <= frontier + 0.5:
            continue
        if reach is not None and frontier is not None and frontier >= reach - 0.5:
            break
        shift = (frontier - first) if frontier is not None else 0.0
        if abs(shift) > 0.5:
            rows = [dict(r, planned_start=float(r["planned_start"]) + shift) if r.get("planned_start") is not None else r for r in rows]
            log.info("[SERVER PLAN] ch%s: %s is added after the rows already written, moved %+.0f s to start at %s where they end", channel_key, set_key, shift, _clock_text(frontier))
        written += hub.place_rows(channel_key, set_key, rows, now_epoch=now_epoch)[1]
        keys.append(set_key)
        frontier = _rows_end(rows)
    return written, keys


def _is_ad(row):
    return row.get("kind") == "commercial"


def _begins_part_way(row):
    return float((row.get("guide_entry") or {}).get("seek_offset", 0) or 0) > 0


def _held_through(hub, channel_key, live, now_epoch):
    """What the channel has on air now and airs to its end before anything planned anew: the show on air (hub.show_on_air), in a break inside a show the rest of the break and of that show, in a break between two shows the commercial on air. None when no row holds this moment."""
    # WARNING: owner 2026-11-23: a change of a channel's options never starts its block over; changed during a commercial, it was worked out again from the start of its block.
    held = hub.show_on_air(channel_key, now_epoch)
    if held is not None:
        return held
    on = [r for r in live if float(r["planned_start"]) <= now_epoch < float(r["planned_start"]) + float(r.get("used_length") or 0)]
    if not on:
        return None
    first = max(on, key=lambda r: float(r["planned_start"]))
    rows = sorted((r for r in live if str(r.get("slot_key")) == str(first.get("slot_key")) and float(r["planned_start"]) >= float(first["planned_start"]) - 0.5), key=lambda r: float(r["planned_start"]))
    shows = [i for i, r in enumerate(rows) if not _is_ad(r)]
    last = 0
    if shows and _begins_part_way(rows[shows[0]]):
        path = rows[shows[0]].get("path")
        for i in shows:
            if rows[i].get("path") != path or not _begins_part_way(rows[i]):
                break
            last = i
    rows = rows[:last + 1]
    return {"path": first.get("path"), "slot_key": str(first.get("slot_key")), "planned_start": float(first["planned_start"]), "show_end": _rows_end(rows), "rows": rows}


def _without_its_breaks(held, now_epoch):
    """The show on air with the commercials still to come in it left out: it runs on to its end in one piece, and out of a break it comes back now."""
    # WARNING: owner 2026-11-23: turning commercials off takes them out from this moment on, the show on air included.
    parts = [r for r in held["rows"] if not _is_ad(r)]
    if not parts or not any(_is_ad(r) for r in held["rows"]):
        return held
    start = float(parts[0]["planned_start"]) if float(parts[0]["planned_start"]) <= now_epoch else now_epoch
    length = sum(float(r.get("used_length") or 0) for r in parts)
    whole = dict(parts[0], planned_start=start, used_length=length)
    if whole.get("guide_entry"):
        whole["guide_entry"] = dict(whole["guide_entry"], duration=length, interior_cut=False)
    return dict(held, path=whole.get("path"), planned_start=start, show_end=start + length, rows=[whole])


def _go_on_after_show_on_air(snap, now, show_end):
    """Has the snapshot go on from the moment the show on air ends, as the start of the block it ends in; returns (the block before that one, {it: the state it is left with})."""
    # WARNING: 3-day test, 2027-01-01: a channel whose media or options changed was worked out again from the start of its block with the new ones, so what followed the show on air belonged to a day that never was: the episode on air once more, an added series from its third episode, a holiday switched on today never at all.
    import datetime
    import media
    mode = snap.get("block_mode", "full_day")
    plog = snap["playback_log"]
    ends = now + datetime.timedelta(seconds=show_end - now.timestamp())
    base = _block_before(mode, ends) or ""
    state = {"show_pos": plog.get("show_pos") or {}, "commercial_next_pos": media.carried_commercial_state(plog), "show_order": plog.get("show_order") or {},
             "overrun_end": float(ends.toordinal() * 86400 + media.seconds_since_midnight_of(ends))}
    plog["sched_block_key"] = base
    plog[media.BLOCK_OVERRUN_KEY] = {base: state["overrun_end"]}
    for gone in ("block_anchors", "sched_cycle_boundary", "sched_cycle_total"):
        plog.pop(gone, None)
    return base, {base: state}


def plan_channel(hub, channel_key, ch_info, config, now, path_exists, force=None):
    """Works one channel of a profile out from its saved positions (or, when the profile holds no built block, from where the server kept that the last block ended) and writes the rows of every block from the one on air to HOURS_AHEAD hours ahead into the hub (the caller has set the profile's scope), never cutting the show the HUB has on air, then puts aside the sets an earlier pass wrote that this one no longer holds; a Marathon or Visualizer channel goes to plan_loop_channel. Returns the number of rows written, or None when the channel cannot be planned here (no start number saved yet)."""
    import media
    import schedule_planner
    if ch_info.get("is_visualizer", False) or ch_info.get("scheduling_mode", "random_slots") == "marathon":
        return plan_loop_channel(hub, channel_key, ch_info, config, now, path_exists)
    snap = schedule_planner.snapshot(ch_info)
    seed = (snap.get("playback_log") or {}).get("intro_seed")
    if not isinstance(seed, int) or isinstance(seed, bool):
        return None
    built = (snap.get("playback_log") or {}).get("sched_block_key") or ""
    base, days = "", {}
    if not built:
        # WARNING: owner logs 2026-11-25 (send_logs_tray6): a channel no program had built a block for yet (new, edited, or its mode changed) was "nothing to air" here forever, while the programs waited for this server's rows; the block on air is worked out here, from where the server kept that the block before it ended.
        base, days = _kept_progress_start(hub, channel_key, snap, now)
    forced = media.holiday_forced_key_for_channel(config, channel_key)
    order_seed_for = lambda offset: "%d:%d" % (seed, int(offset))
    now_epoch = now.timestamp()
    reach = plan_reach(now)
    inputs = plan_inputs(ch_info, config, channel_key)
    live = hub.planned_rows_between(channel_key, now_epoch, reach + 3600.0 * 24, with_airing=True)
    why = _why_plan_again(hub, channel_key, inputs, live, now_epoch, path_exists, force)
    frontier = _rows_end(live)
    if why is None and frontier is not None and frontier >= reach - 0.5:
        # WARNING: owner 2026-12-26 ("cant just put something in the places where its changed so it just picks up on the changes if or when they happen?"): rows that stand and already reach the eighth day's end need no planning at all.
        return 0
    held_on_air = _held_through(hub, channel_key, live, now_epoch) if why is not None else None
    breaks = bool(ch_info.get("commercials_enabled", False))
    taken_out = held_on_air is not None and not breaks and hub.plan_state(channel_key, HAD_BREAKS) is True
    if taken_out:
        held_on_air = _without_its_breaks(held_on_air, now_epoch)
    standing, from_epoch = (live, frontier) if why is None else (None, None)
    if held_on_air is not None and float(held_on_air["show_end"]) > now_epoch:
        from_epoch = float(held_on_air["show_end"])
        standing = [r for r in live if float(r["planned_start"]) < from_epoch - 0.5]
        base, days = _go_on_after_show_on_air(snap, now, from_epoch)
        built = ""
    bundles = schedule_planner.channel_bundles(snap, path_exists)
    with schedule_planner.following_the_hub(hub, channel_key, snap, now, bundles, standing=standing, from_epoch=from_epoch):
        projected = schedule_planner.project_station(channel_key, snap, now, path_exists, order_seed_for,
                                                     forced, max(HOURS_AHEAD, (reach - now_epoch) / 3600.0 + 24.0), require_block_on_air=False)
    if projected is None or not projected[0]:
        return None
    first_start = None
    sets = []
    for _name, key, abs_start, timeline, total in projected[0]:
        start = schedule_planner.broadcast_epoch_of(abs_start)
        if start + float(total or 0) <= now_epoch:
            continue
        first_start = start if first_start is None else min(first_start, start)
        rows = media.schedule_rows_from_timeline(timeline, start, bundles)
        if rows:
            sets.append(("%s@%d" % (key, int(abs_start)), rows))
    if built:
        # WARNING: owner logs 2026-11-25 (send_logs60, tray6): the plan starts where the cycle on air ends, so both computers found the server's rows starting 8 to 10 hours away and each worked the hours between out on its own; the cycle on air comes from the ledger the program keeps of it.
        sets.extend(_cycle_on_air_rows(ch_info, built, now, first_start))
    if why is None:
        written, added = _add_after_written(hub, channel_key, sets, live, now_epoch, reach)
        if added:
            log.info("[SERVER PLAN] ch%s: the rows already written stand; %d set(s) added after them (%d row(s))", channel_key, len(added), written)
        return written
    log.info("[SERVER PLAN] ch%s: planned again from the end of the show on air: %s", channel_key, why)
    _log = snap.get("playback_log") or {}
    note_on_air_move(channel_key, sets, now_epoch,
                     "worked from: block %s%s, start number %s, cycle boundary %s, %d show position(s) adding up to %s, %d block anchor(s), plan's first start %s"
                     % (built or base or "none", "" if built else " (kept by the server)", seed, _log.get("sched_cycle_boundary", "none"),
                        len(_log.get("show_pos") or {}), _position_total(_log.get("show_pos")), len(_log.get("block_anchors") or {}),
                        _clock_text(first_start) if first_start is not None else "none"),
                     held_on_air)
    sets, kept_on_air = _keep_show_on_air(channel_key, sets, now_epoch, held_on_air)
    if taken_out and not kept_on_air:
        kept_on_air = held_on_air["rows"]
    written = 0
    kept = []
    placed = []
    if kept_on_air:
        set_key = "on_air@%d" % int(now_epoch)
        written += hub.place_rows(channel_key, set_key, kept_on_air, now_epoch=now_epoch)[1]
        kept.append(set_key)
        placed.extend(kept_on_air)
    for set_key, rows in sets:
        written += hub.place_rows(channel_key, set_key, rows, now_epoch=now_epoch)[1]
        kept.append(set_key)
        placed.extend(rows)
    starts = [float(r["planned_start"]) for _k, rows in sets for r in rows if r.get("planned_start") is not None]
    first_start = min(starts) if starts else first_start
    if first_start is not None and first_start > now_epoch + 1.0:
        held = _held_rows_for_holes(hub, channel_key, placed, now_epoch, first_start)
        if held:
            set_key = "held@%d" % int(now_epoch)
            written += hub.place_rows(channel_key, set_key, held, now_epoch=now_epoch)[1]
            kept.append(set_key)
            log.info("[SERVER PLAN] ch%s: %d row(s) the HUB already held were kept for %.0f s this pass left without a row (the show on air goes on as planned)",
                     channel_key, len(held), sum(float(r["used_length"]) for r in held))
    if not built:
        _keep_progress(hub, channel_key, snap, now, path_exists, order_seed_for, forced, base, days)
    if kept:
        put_aside = hub.set_aside_other_sets(channel_key, kept, now_epoch, marker="" if why == OLD_ROWS else "@")
        if why == OLD_ROWS:
            hub.replace_future_rows(channel_key, [])
        if put_aside:
            log.info("[SERVER PLAN] ch%s: %d set(s) an earlier pass wrote were put aside (this pass planned those hours again), so every computer reads one schedule", channel_key, put_aside)
    hub.set_plan_state(channel_key, PLAN_INPUTS, inputs)
    hub.set_plan_state(channel_key, HAD_BREAKS, breaks)
    return written


# ============================================================================
# SECTION: Marathon and Visualizer channels
# ============================================================================


def _visualizer_admission(config):
    """(unseekable song paths, unseekable extensions) the program found on this server, from the profile's settings."""
    unseekable = set((config.get("visualizer_unseekable") or {}).keys())
    formats = (config.get("mixer_seekable_formats") or {}).get("formats") or {}
    return unseekable, {ext for ext, ok in formats.items() if ok is False}


def _scanned_length(path):
    import media
    real, real_kind = media.read_track_duration(path, 0)
    return int(real) if real_kind == media.DURATION_MEASURED and real and real > 0 else None


_VISUALIZER_SUMMARY_LOGGED = {}


def waiting_for_lengths(ch_info, config, path_exists):
    """The files of a channel a plan leaves out because their length is not known yet: a Visualizer's songs waiting for a length, or any other schedule's files whose length is only a guess."""
    import media
    if ch_info.get("is_visualizer", False):
        unseekable, exts = _visualizer_admission(config)
        return frozenset(media.pending_visualizer_paths(ch_info.get("schedules", {}).get("Music Tracks", []), unseekable, exts))
    waiting = set()
    for items in (ch_info.get("schedules") or {}).values():
        for item in items or []:
            path = item.get("path", item.get("file", "")) if isinstance(item, dict) else str(item)
            if path and path_exists(path) and media.track_duration_is_estimated(path, item.get("duration", 0) if isinstance(item, dict) else 0):
                waiting.add(path)
    return frozenset(waiting)


MARATHON_KEPT = "marathon_lineup"
LOOP_FROM = "loop_from"


def marathon_kept(hub, channel_key, ch_info, naive, path_exists, seed):
    """({"anchor", "order", "paths", "lengths", "given"}, True when its files changed) of a marathon: the moment its run began, its series order and the lengths it was laid out with, kept in the HUB. When files are added, gone or measured anew, each added series goes in after the series on air and the run's start moves so the episode on air keeps its exact place. (None, False) when no file of it can be read."""
    # WARNING: owner 2026-12-02 ("if you add more media, it needs to find its place not just be stacked at the end"): Regular mode did this in its own scheduler and a server profile did not; both do it here.
    import media
    raw = media.build_raw_tracks((ch_info.get("schedules") or {}).get("Marathon", []), path_exists)
    if not raw:
        return None, False
    plog = ch_info.get("playback_log") or {}
    given = ch_info.get("marathon_anchor_epoch")
    now_abs = naive.toordinal() * 86400 + naive.hour * 3600 + naive.minute * 60 + naive.second + naive.microsecond / 1000000.0
    kept = hub.plan_state(channel_key, MARATHON_KEPT)
    was_planned = hub.plan_state(channel_key, PLAN_INPUTS)
    if not isinstance(kept, dict) or was_planned not in (None, "loop") or (given and given not in (kept.get("given"), kept.get("anchor"))):
        anchor = given or (hub.plan_state(channel_key, "marathon_anchor") if was_planned is None else None)
        if not anchor:
            # WARNING: a channel switched to a marathon lets the show on air finish, and the run begins then, at its first episode; with nothing on air it begins on the half hour the clock is in.
            on_air = hub.show_on_air(channel_key, naive.timestamp())
            anchor = now_abs + on_air["show_end"] - naive.timestamp() if on_air is not None and on_air["show_end"] > naive.timestamp() else None
        if not anchor:
            anchor = naive.toordinal() * 86400 + (int(now_abs) % 86400 // 1800) * 1800
        order = plog.get("marathon_show_order") if given else None
        kept = {"anchor": float(anchor), "order": order, "paths": list(plog.get("marathon_cached_tracks") or []) if given else [],
                "lengths": dict(plog.get("marathon_cached_durations") or {}) if given else {}, "given": given}
    ordered = media.build_ordered_tracks(raw, "marathon", "%d:marathon" % seed, show_order=kept["order"])
    lengths = {t["path"]: float(t.get("duration") or 0) for t in ordered}
    was = kept.get("lengths") or {}
    same = bool(kept["paths"]) and set(kept["paths"]) == set(lengths) and all(abs(float(was.get(p) or 0) - lengths[p]) <= 1.0 for p in lengths)
    if same:
        return kept, False
    moved = False
    if kept["paths"]:
        found = _marathon_place(channel_key, ch_info, raw, kept, now_abs, path_exists, seed)
        if found is not None:
            ordered, kept["anchor"] = found
            lengths = {t["path"]: float(t.get("duration") or 0) for t in ordered}
            moved = True
    kept.update(order=media.marathon_show_order(ordered), paths=[t["path"] for t in ordered], lengths=lengths, given=given)
    hub.set_plan_state(channel_key, MARATHON_KEPT, kept)
    return kept, moved


def _marathon_place(channel_key, ch_info, raw, kept, now_abs, path_exists, seed):
    """(the airing order with each added series after the one on air, the moment the run has to have begun for the episode on air to be where it is now), or None when the episode on air is gone."""
    import media
    items = (ch_info.get("schedules") or {}).get("Commercials", []) if ch_info.get("commercials_enabled", False) else []
    ads = media.build_commercial_tracks(items, path_exists) if items else []
    ad_seed = media.marathon_ad_seed(channel_key)
    state = (ch_info.get("playback_log") or {}).get("commercial_pos")

    def _laid_out(tracks):
        return media.build_channel_timeline(tracks, ads, ch_info, ad_seed, commercial_state=copy.deepcopy(state))[:2]
    old, old_total = _laid_out([{"path": p, "duration": float((kept.get("lengths") or {}).get(p) or 1800)} for p in kept["paths"]])
    if not old or not old_total:
        return None
    pos = (now_abs - float(kept["anchor"])) % old_total
    airing, began = None, 0.0
    for item in old:
        if item["start_time"] > pos:
            break
        if not item.get("is_commercial") and item.get("path") != airing:
            airing, began = item.get("path"), item["start_time"]
    series_of = media.marathon_series_by_path(raw)
    if airing not in series_of:
        return None
    ordered = media.build_ordered_tracks(raw, "marathon", "%d:marathon" % seed, show_order=kept["order"], after_show=series_of[airing])
    new, _total = _laid_out(ordered)
    start = next((item["start_time"] for item in new or () if not item.get("is_commercial") and item.get("path") == airing), None)
    if start is None:
        return None
    log.info("[SERVER PLAN] ch%s marathon: its files changed; %s keeps its place and each added series goes in after %s", channel_key, os.path.basename(str(airing).replace("\\", "/")), series_of[airing])
    return ordered, now_abs - (start + (pos - began))


def plan_loop_channel(hub, channel_key, ch_info, config, now, path_exists):
    """Works a Marathon or Visualizer channel of a profile out day by day with the program's own loop planner (schedule_planner.loop_plan) and writes each day's rows into the hub (the caller has set the profile's scope). Today's Visualizer lineup and a Marathon's clock anchor are kept in the hub, so a change of the songs during the day keeps the song on air and the loop stays on the clock. Returns the number of rows written, or None when the channel cannot be planned (no media, or a Marathon with no start number saved yet)."""
    # WARNING: owner 2026-11-24: Marathon and Visualizer work the same as the other modes; the server's HUB holds their 8 days, each day built with its own lineup.
    import datetime
    import media
    import schedule_planner
    naive = now.replace(tzinfo=None)
    log_ = ch_info.get("playback_log") or {}
    anchor, moved = None, False
    if ch_info.get("is_visualizer", False):
        stack = ch_info.get("schedules", {}).get("Music Tracks", [])
        unseekable, exts = _visualizer_admission(config)

        def day_lineup(day):
            assets = media.admit_visualizer_assets(stack, unseekable, exts)
            if not assets:
                return [], 0, 0.0
            if day != naive.date():
                # WARNING: owner 2026-12-16: a music channel's schedule is one chain of rounds with nothing at midnight; any other day is read from the same chain, the same as the program's guide.
                day_lineup(naive.date())
                return schedule_planner.visualizer_tracks(hub.plan_state(channel_key, "visualizer_lineup"), datetime.datetime.combine(day, datetime.time(0, 0)))
            kept = hub.plan_state(channel_key, "visualizer_lineup")
            in_hub = isinstance(kept, dict) and kept.get("v") == schedule_planner.VISUALIZER_LINEUP_VERSION
            if not in_hub:
                kept = log_.get("visualizer_lineup")
            lineup, changed = schedule_planner.visualizer_lineup(channel_key, assets, kept, naive, _scanned_length)
            if changed or not in_hub:
                hub.set_plan_state(channel_key, "visualizer_lineup", lineup)
            # WARNING: owner 2026-12-02 (send_logs14, "i have over 300 songs added to that visualizer channel ... it never added the rest"): no log said how many songs the server's lineup held, so whether the added songs were in it could not be read.
            _summary = schedule_planner.visualizer_lineup_summary(stack, assets, media.pending_visualizer_paths(stack, unseekable, exts), lineup, naive)
            _digest = _summary.rsplit("; airing now:", 1)[0]
            if _VISUALIZER_SUMMARY_LOGGED.get(channel_key) != _digest:
                _VISUALIZER_SUMMARY_LOGGED[channel_key] = _digest
                log.info("[SERVER PLAN] ch%s music: %s%s", channel_key, _summary, " (the order changed this pass)" if changed else "")
            return schedule_planner.visualizer_tracks(lineup, naive)
    else:
        if not ch_info.get("schedules", {}).get("Marathon"):
            return None
        seed = log_.get("intro_seed")
        if not isinstance(seed, int) or isinstance(seed, bool):
            return None
        kept, moved = marathon_kept(hub, channel_key, ch_info, naive, path_exists, seed)
        if kept is None:
            return None
        anchor = kept["anchor"]
        ch_info = dict(ch_info, marathon_anchor_epoch=anchor,
                       playback_log=dict(log_, marathon_show_order=kept["order"], marathon_cached_durations=kept["lengths"], marathon_cached_tracks=kept["paths"]))

        def day_lineup(_day):
            return [], 0, 0.0
    plan = schedule_planner.loop_plan(channel_key, ch_info, now, path_exists, HOURS_AHEAD, day_lineup, anchor)
    if not plan:
        return None
    now_epoch = now.timestamp()
    written = 0
    new_loop = hub.plan_state(channel_key, PLAN_INPUTS) != "loop"
    show_end = None
    if new_loop and not ch_info.get("is_visualizer", False):
        on_air = hub.show_on_air(channel_key, now_epoch)
        if on_air is not None and on_air["show_end"] > now_epoch:
            show_end = on_air["show_end"]
            written += hub.place_rows(channel_key, "on_air@%d" % int(now_epoch), [dict(r) for r in on_air["rows"]], now_epoch=now_epoch)[1]
    # WARNING: a marathon whose files changed is written from the episode on air on, and a channel that becomes a loop from where the show on air ends; what it aired before the change stays as it aired, in every later pass too.
    if moved or new_loop:
        loop_from = show_end if show_end is not None else now_epoch
        hub.set_plan_state(channel_key, LOOP_FROM, loop_from)
    else:
        loop_from = float(hub.plan_state(channel_key, LOOP_FROM) or 0.0)
    for slot_key, day_start, timeline in plan:
        rows = [r for r in media.schedule_rows_from_timeline(timeline, day_start) if r["planned_start"] + r["used_length"] > loop_from + 0.5]
        if rows and rows[-1]["planned_start"] + rows[-1]["used_length"] > now_epoch - ROWS_BEHIND_S:
            written += hub.place_rows(channel_key, slot_key, rows, now_epoch=now_epoch)[1]
    if new_loop:
        # WARNING: once, when the channel becomes a loop: the sets its old mode, or the scheduler before V3.4.5, left ahead are put aside, or two schedules would be there at once.
        hub.set_aside_other_sets(channel_key, [slot_key for slot_key, _start, _timeline in plan] + ["on_air@%d" % int(now_epoch)], now_epoch, marker="")
        hub.replace_future_rows(channel_key, [])
        hub.set_plan_state(channel_key, PLAN_INPUTS, "loop")
    return written


# ============================================================================
# SECTION: The service's planning thread
# ============================================================================


class StationPlanner:
    """Keeps the schedule of a set of channels in the HUB; wake() plans again, and a station-clock countdown plans again just after each midnight. ProfilePlanner does it for the profiles a server shares, regular_planner.RegularPlanner for this computer's own channels."""
    # WARNING: owner 2027-01-01 ("pipeline them to use the same functions and work the same from the same code. they do the same thing, one just streams it"): everything here is used by both; a job only a server has (profile files, rows sent to Users) belongs in ProfilePlanner.

    ARM = "station_plan"
    THREAD = "StationPlanner"
    LANE = "hub"

    def __init__(self, probe_library_fn, path_exists=None):
        self.probe_library_fn = probe_library_fn
        self.path_exists = path_exists
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        # WARNING: generation moves on after every planning run, so the rows sent to the Users are read from the HUB again only then.
        self.generation = 0
        self._changed_this_pass = False
        self._missing_seen = False
        self._rows_cache = {}
        self._retry_only = None
        self._last_empty = set()
        self._show_plan_logged = {}
        self._waiting = {}
        self._lengths_only = False

    def start(self):
        self._thread = job_manager.thread(self.THREAD, self._run, lane=self.LANE, loop=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def wake(self, _key=None):
        self._retry_only = None
        self._lengths_only = False
        self._wake.set()

    def _wake_for_lengths(self, _key=None):
        """The look again at the channels whose last plan left files out for want of a length: each is planned again once one of those lengths is measured."""
        # WARNING: owner 2026-12-02 (send_logs14, "i have over 300 songs added to that visualizer channel ... it never added the rest"): the planner ran only when a profile's file changed and at midnight, so songs added at 01:01 whose lengths the scan measured afterwards stayed out of the day's lineup until the next midnight.
        if self._retry_only is None:
            self._retry_only = {k for k, v in self._waiting.items() if v}
            self._lengths_only = True
        self._wake.set()

    def _wake_for_retry(self, _key=None):
        """The retry after a pass that left channels with no rows: only those channels are planned again."""
        # WARNING: owner logs 2026-11-25 (send_logs_tray5): one channel that could not be planned replanned every channel every 2 minutes, rewrote 6,900 rows each time and sent them all to the Users again.
        if self._retry_only is None:
            self._retry_only = set(self._last_empty)
        self._wake.set()

    def _slots(self, heal, path_exists):
        """[(set id, channels, settings)] of what is planned now; heal is True on a whole pass, when moved files may be looked for first."""
        raise NotImplementedError

    def _scope(self, slot_id):
        """The HUB's place the set's rows are filed under."""
        raise NotImplementedError

    def _give_start_number(self, slot_id, channel_key, ch_info, config, now, path_exists):
        """Gives a channel without a start number one, where this planner may."""

    def _between_channels(self, channel_key, ch_info, path_exists):
        """Called before each channel is planned."""

    def _planned(self, slot_id, channel_key, rows_ahead):
        """Called after a channel was planned, with the rows the HUB holds ahead for it."""

    def plan_all(self, only=None, lengths_only=False):
        """Plans every active channel of every served profile (only: just these (slot id, channel) pairs; lengths_only: only those of them with a file measured since their last plan left it out for want of a length); returns {slot id: rows written}."""
        import broadcast_clock
        import media
        import media_library
        path_exists = self.path_exists or media._cached_path_exists
        hub = media_library.ScheduleHub(self.probe_library_fn().library)
        now = broadcast_clock.now()
        done = {}
        retry = False
        now_epoch = now.timestamp()
        for slot_id, channels, config in self._slots(only is None, path_exists):
            written, parts, empty = 0, [], []
            self._changed_this_pass = False
            with self._scope(slot_id):
                if only is None:
                    _listed = {str(k).zfill(2) for k, v in (channels or {}).items() if isinstance(v, dict)}
                    for _gone in ("%02d" % n for n in range(5, 45)):
                        if _gone not in _listed:
                            self._set_aside_stale(hub, slot_id, _gone, now_epoch, "the profile has no such channel")
                for channel_key, ch_info in sorted((channels or {}).items()):
                    key = str(channel_key).zfill(2)
                    if not isinstance(ch_info, dict) or not key.isdigit() or not 5 <= int(key) <= 44:
                        continue
                    if only is not None and (slot_id, key) not in only:
                        continue
                    self._between_channels(key, ch_info, path_exists)
                    if not channel_is_active(ch_info):
                        parts.append("ch%s off" % key)
                        self._set_aside_stale(hub, slot_id, key, now_epoch, "the channel is off")
                        continue
                    if not channel_media_keys(ch_info):
                        # WARNING: owner 2026-12-11: "server scheduling gap erron on a freshly created profile. no error message needed with no media added yet": a channel with no media added has nothing to plan; it is no warning and no retry, and an old plan of it is put aside.
                        parts.append("ch%s has no media yet" % key)
                        self._set_aside_stale(hub, slot_id, key, now_epoch, "it has no media")
                        continue
                    _waiting_now = waiting_for_lengths(ch_info, config, path_exists)
                    _waiting_before = self._waiting.get((slot_id, key))
                    if _waiting_before is None:
                        # WARNING: kept in the HUB, or a file measured just before the program was closed stayed out of the channel's schedule for good.
                        _waiting_before = frozenset(hub.plan_state(key, LEFT_OUT) or ())
                    if lengths_only and not (_waiting_before - _waiting_now):
                        continue
                    if lengths_only:
                        log.info("[SERVER PLAN] slot %s ch%s: %d file(s) left out for want of a length are measured now; planned again (%d still wait)",
                                 slot_id, key, len(_waiting_before - _waiting_now), len(_waiting_now))
                    self._waiting[(slot_id, key)] = _waiting_now
                    if _waiting_before != _waiting_now:
                        hub.set_plan_state(key, LEFT_OUT, sorted(_waiting_now))
                    if not ch_info.get("is_visualizer", False) and not has_start_number(ch_info):
                        self._give_start_number(slot_id, key, ch_info, config, now, path_exists)
                    try:
                        _force = {"force": "%d file(s) left out for want of a length are measured now" % len(_waiting_before - _waiting_now)} if lengths_only else {}
                        got = plan_channel(hub, key, ch_info, config, now, path_exists, **_force)
                    except Exception as exc:
                        log.warning("[SERVER PLAN] slot %s channel %s could not be planned: %s", slot_id, key, exc)
                        parts.append("ch%s failed" % key)
                        empty.append(key)
                        self._last_empty.add((slot_id, key))
                        continue
                    _ahead = hub.planned_rows_between(key, now_epoch, now_epoch + 3600.0 * HOURS_AHEAD)
                    held = len(_ahead)
                    self._planned(slot_id, key, _ahead)
                    if got:
                        self._log_show_plan(slot_id, key, _ahead)
                    if hub.plan_state(key, MISSING_SINCE):
                        self._missing_seen = True
                    if got is None:
                        _why = why_not_planned(ch_info)
                        parts.append("ch%s not planned: %s" % (key, _why))
                        if _why.startswith("no start number"):
                            self._set_aside_stale(hub, slot_id, key, now_epoch, "its media changed and it has no start number yet")
                            _ahead = hub.planned_rows_between(key, now_epoch, now_epoch + 3600.0 * HOURS_AHEAD)
                            held = len(_ahead)
                    else:
                        written += got
                        parts.append("ch%s %d new, %d ahead in the HUB" % (key, got, held))
                    if not held:
                        empty.append(key)
                        self._last_empty.add((slot_id, key))
            done[slot_id] = written
            if lengths_only and not parts:
                continue
            # WARNING: owner 2026-12-26: the rows sent to the Users change only when a pass changed them; a pass that found every channel's rows standing sends nothing new.
            if written or self._changed_this_pass:
                self.generation += 1
            log.info("[SERVER PLAN] slot %s: the next %.0f hours are in the HUB (%d row(s) written): %s", slot_id, HOURS_AHEAD, written,
                     "; ".join(parts) or "the profile has no channels 05 to 44")
            if empty:
                retry = True
                log.warning("[SERVER PLAN] slot %s: %s hold no rows ahead, so they have no schedule to air; planned again in %.0f s",
                            slot_id, ", ".join("ch" + k for k in empty), PLAN_RETRY_S)
        if retry:
            station_clock.arm_in(self.ARM + ":retry", PLAN_RETRY_S, self._wake_for_retry)
        if any(self._waiting.values()):
            station_clock.arm_in(self.ARM + ":lengths", PLAN_LENGTHS_RECHECK_S, self._wake_for_lengths)
        if self._missing_seen:
            # WARNING: owner 2026-12-26: a file in the rows ahead that went missing is looked at once more when its wait ends, instead of on a pass every few minutes.
            station_clock.arm_in(self.ARM + ":missing", MISSING_CONFIRM_S + 5.0, self.wake)
            self._missing_seen = False
        return done

    def _set_aside_stale(self, hub, slot_id, channel_key, now_epoch, why):
        """Puts aside every set still ahead that an earlier plan wrote for a channel this profile no longer plans (off, gone, or its media changed), so no computer plays a schedule of files the profile no longer holds. Returns how many sets were put aside."""
        # WARNING: owner 2026-12-11 ("its not updating the HUB information as new media is added"): a new profile in the slot an old one used, and a channel whose media was changed, kept the old plan's rows; the program editing the profile played them (files the Media Organizer had since moved) and fell to Static.
        try:
            n = hub.set_aside_other_sets(channel_key, (), now_epoch)
            ended = hub.end_planned_airing(channel_key, now_epoch)
            self._changed_this_pass = self._changed_this_pass or bool(n or ended)
        except Exception as exc:
            log.warning("[SERVER PLAN] slot %s ch%s: the old plan could not be put aside: %s", slot_id, channel_key, exc)
            return 0
        if n or ended:
            log.info("[SERVER PLAN] slot %s ch%s: %d set(s) of an earlier plan were put aside and %d show(s) on air from them ended (%s), so no computer plays them", slot_id, channel_key, n, ended, why)
        return n

    def _log_show_plan(self, slot_id, channel_key, rows):
        """One [SERVER PLAN] line per show of a channel whose plan changed: its share of the episodes ahead and, for each day, the first and last episode planned, so a log shows whether a show moves on day to day."""
        # WARNING: owner 2026-12-01: "check our order of how the waking dead is playing ... i only ever see a handful of the same exact episodes"; the logs had no titles of the plan, so the order could not be checked.
        try:
            import datetime
            import media
            starts = [r for r in rows if r.get("kind") == "episode" and not r.get("continuation") and r.get("path") and r.get("planned_start") is not None]
            if not starts:
                return
            _names, grouped = media.group_shows_flexible([{"path": r["path"], "file": r["path"], "duration": float(r.get("used_length") or 0)} for r in starts])
            tag_of = {}
            show_of = {}
            for show, eps in grouped.items():
                for ep in eps:
                    tag_of[ep.get("path")] = media.season_movie_tag(ep.get("_season_number"), ep.get("_episode_number")) if ep.get("_episode_number") else os.path.basename(str(ep.get("path")))
                    show_of[ep.get("path")] = show
            lines = []
            for show in sorted(grouped):
                days = {}
                for r in starts:
                    if show_of.get(r["path"]) != show:
                        continue
                    day = datetime.datetime.fromtimestamp(float(r["planned_start"])).strftime("%m/%d")
                    days.setdefault(day, []).append(tag_of.get(r["path"], "?"))
                count = sum(len(v) for v in days.values())
                lines.append("ch%s %s: %d of the %d episode(s) planned (%.0f%%); %s" % (
                    channel_key, show, count, len(starts), 100.0 * count / len(starts),
                    ", ".join("%s %s to %s (%d)" % (d, v[0], v[-1], len(v)) for d, v in sorted(days.items()))))
            digest = "\n".join(lines)
            if self._show_plan_logged.get((slot_id, channel_key)) == digest:
                return
            self._show_plan_logged[(slot_id, channel_key)] = digest
            for line in lines:
                log.info("[SERVER PLAN] slot %s %s", slot_id, line)
        except Exception as exc:
            _log_swallowed("server_planner: writing the plan of each show", exc)

    def _run(self):
        while not self._stop.is_set():
            try:
                only, self._retry_only = self._retry_only, None
                lengths_only, self._lengths_only = self._lengths_only, False
                self._last_empty = set()
                self.plan_all(only, lengths_only=lengths_only and only is not None)
            except Exception:
                log.exception("[SERVER PLAN] planning the served profiles failed")
            # WARNING: owner 2026-11-24: at midnight the day that ended drops off and a new last day is added; nothing looks at the clock in between.
            station_clock.arm_in(self.ARM + ":midnight", station_clock.seconds_to_midnight() + 5.0, self.wake)
            self._wake.wait()
            self._wake.clear()


class ProfilePlanner(StationPlanner):
    """Service thread: keeps every served profile's schedule in this server's HUB, and hands its rows to the Users. The jobs only a server has are here: the profiles' files and what the Users are sent."""

    ARM = "server_plan"
    THREAD = "ProfilePlanner"
    LANE = "server"

    def __init__(self, slots_fn, probe_library_fn, path_exists=None, base_dir=None):
        super().__init__(probe_library_fn, path_exists)
        self.slots_fn = slots_fn
        self.base_dir = base_dir
        self._moved_tried = {}
        self._slot_paths = {}

    def _slots(self, heal, path_exists):
        self._slot_paths = dict(self.slots_fn() or {})
        slots = list(server_scanner.read_slots(self._slot_paths))
        if heal and self._heal_moved(slots, path_exists):
            self._slot_paths = dict(self.slots_fn() or {})
            slots = list(server_scanner.read_slots(self._slot_paths))
        return slots

    def _scope(self, slot_id):
        return server_clock._slot_scope(slot_id)

    def _give_start_number(self, slot_id, channel_key, ch_info, config, now, path_exists):
        if not self._slot_paths.get(slot_id):
            return
        # WARNING: owner 2026-12-14 (channels 18, 23, 27, 31 and 36 of a profile opened as a profile stayed Static: "no start number saved yet"): the program draws a start number only while it edits the profile, so a profile opened any other way waited on both sides for ever; the server draws the number itself and saves it in the profile's file, the same way the program draws it.
        _saved = save_start_number(self._slot_paths[slot_id], channel_key, draw_start_number(channel_key, ch_info, config, now, path_exists))
        if _saved is not None:
            ch_info.setdefault("playback_log", {})["intro_seed"] = _saved
            log.info("[SERVER PLAN] slot %s ch%s: the channel had no start number; the server drew one and saved it in the profile's file, so it is planned now", slot_id, channel_key)

    def _heal_moved(self, slots, path_exists):
        """Lineup files no longer where they were are looked for in the HUB (find_moved_files); every one found is put at its new place in every saved file and the HUB (the Media Organizer's own rewrite, project_move), so the plan and the files the Users are sent follow it. True when any moved."""
        if not self.base_dir:
            return False
        import time
        now = time.monotonic()
        missing = []
        for _slot_id, channels, _config in slots:
            for ch_info in (channels or {}).values():
                if not channel_is_active(ch_info):
                    continue
                for container in ("schedules", "holiday_schedules"):
                    for items in ((ch_info or {}).get(container) or {}).values():
                        for item in items or ():
                            path = (item.get("path") or item.get("file")) if isinstance(item, dict) else item
                            if path and now - self._moved_tried.get(path, -1e9) >= MOVED_RETRY_S and not path_exists(path):
                                self._moved_tried[path] = now
                                missing.append(str(path))
        if not missing:
            return False
        try:
            found = find_moved_files(self.probe_library_fn().library, list(dict.fromkeys(missing)), path_exists)
        except Exception as exc:
            log.warning("[SERVER MOVED] %d lineup file(s) are not where they were; the HUB could not be searched: %s", len(missing), exc)
            return False
        log.info("[SERVER MOVED] %d lineup file(s) are not where they were; %d found in the HUB at a new place by their name and length%s",
                 len(set(missing)), len(found), (" (for example %s -> %s)" % next(iter(found.items()))) if found else "")
        if not found:
            return False
        try:
            import project_move
            lock = project_move.take_lock(self.base_dir)
            if lock is None:
                log.warning("[SERVER MOVED] the saved paths are being rewritten by another part of the program; the %d found file(s) are put at their new places on the next pass", len(found))
                for old in found:
                    self._moved_tried.pop(old, None)
                return False
            try:
                changed = project_move.rewrite_saved_paths(self.base_dir, list(found.items()), library_skip_tables=("path_keys",))
            finally:
                project_move.give_lock(lock)
        except Exception as exc:
            log.warning("[SERVER MOVED] the found file(s) could not be put at their new places: %s", exc)
            return False
        log.info("[SERVER MOVED] %d file(s) put at their new places in the profiles, the saved data and the HUB (%d saved path(s) changed); the plan follows them", len(found), changed)
        return True

    def rows_for(self, slot_id, channels):
        """(digest, {channel: [row]}) of the slot's planned rows from ROWS_BEHIND_S ago to HOURS_AHEAD ahead, as the HUB holds them after the last planning run; each row is [planned start, length, kind, slot key, position, guide entry]."""
        import hashlib
        import json
        import media_library
        cached = self._rows_cache.get(str(slot_id))
        if cached is not None and cached[0] == self.generation:
            return cached[1], cached[2]
        hub = media_library.ScheduleHub(self.probe_library_fn().library)
        now = station_clock.now_epoch()
        out = {}
        with server_clock._slot_scope(slot_id):
            for channel_key, ch_info in sorted((channels or {}).items()):
                if not channel_is_active(ch_info):
                    continue
                key = str(channel_key).zfill(2)
                rows = with_row_on_air(hub, key, now, planners_rows(hub.planned_rows_between(key, now - ROWS_BEHIND_S, now + 3600.0 * HOURS_AHEAD)),
                                       media=channel_media_keys(ch_info))
                if rows:
                    out[key] = [[float(r["planned_start"]), float(r.get("used_length") or 0.0), r.get("kind", ""), str(r.get("slot_key", "")),
                                 int(r.get("position") or 0), r.get("guide_entry") or {"path": r.get("path", "")}] for r in rows]
        digest = hashlib.sha1(json.dumps(out, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
        self._rows_cache[str(slot_id)] = (self.generation, digest, out)
        return digest, out


__all__ = ["StationPlanner", "ProfilePlanner", "has_start_number", "draw_start_number", "save_start_number", "with_row_on_air", "channel_media_keys", "find_moved_files", "plan_channel", "plan_loop_channel", "channel_is_active", "why_not_planned", "HOURS_AHEAD"]
