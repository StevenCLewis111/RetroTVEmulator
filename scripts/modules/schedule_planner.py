"""What a station airs, worked out from its saved settings and show positions: shared by the program (the guide's future rows) and the server service (each served profile's schedule in its HUB), so both always work it out the same way (owner 2026-11-24: "just pipeline or share code for midnight recache of the tv guide ... keeping a constant 7 day cache of scheduled info").

It plays nothing, changes no saved position and invents no file length (R16, R18): it steps forward from the positions the scheduler saved exactly as the catch-up steps through a gap (media.project_future_blocks).
"""
import copy
import datetime
import logging

import broadcast_clock
import media

# ============================================================================
# SECTION: Failure lines
# ============================================================================
try:
    from performance_governor import log_swallowed as _log_swallowed
except Exception:
    def _log_swallowed(where, error):
        """Fallback used only when performance_governor cannot be imported: writes the failure line through this module's own logger."""
        logging.getLogger(__name__).warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)


# ============================================================================
# SECTION: Channel blocks
# ============================================================================


def snapshot(ch_info):
    """A copy of just the parts of a channel the projection reads, so the scheduler thread changing its saved state cannot change it half way through."""
    _log = ch_info.get("playback_log", {}) or {}
    _keep = ("sched_block_key", "show_pos", "show_order", "commercial_next_pos", "commercial_pos", "block_anchors",
             "sched_cycle_boundary", "sched_cycle_total", "intro_seed", media.BLOCK_OVERRUN_KEY)
    _snap = {k: copy.deepcopy(v) for k, v in ch_info.items() if k not in ("playback_log", "schedules")}
    _snap["schedules"] = {name: list(items) for name, items in (ch_info.get("schedules", {}) or {}).items()}
    _snap["playback_log"] = {k: copy.deepcopy(_log[k]) for k in _keep if k in _log}
    return _snap


def broadcast_epoch_of(abs_second):
    """The clock second (as now().timestamp() counts) of a broadcast wall time given as day number * 86400 + whole seconds since that day's midnight, read in the zone the broadcast clock is in."""
    # WARNING: owner log 2026-11-23: a streaming computer one hour off its server reads the server's wall time; turning it into a clock second in this computer's own zone put every future row an hour late, and the guide drew OFF AIR and cut cells around them.
    _moment = datetime.datetime.fromordinal(int(abs_second) // 86400) + datetime.timedelta(seconds=int(abs_second) % 86400)
    _offset = broadcast_clock.server_utc_offset()
    if _offset is None:
        return _moment.timestamp()
    return _moment.replace(tzinfo=datetime.timezone(datetime.timedelta(seconds=int(_offset)))).timestamp()


def missed_block_day_seeds(prev_block_key, block_name, channel_num, block_offset, now_dt, max_missed=21900):
    if not prev_block_key:
        return []
    parts = prev_block_key.split("_", 2)
    if len(parts) < 2:
        return []
    try:
        prev_year = int(parts[0])
        prev_yday = int(parts[1])
        prev_date = datetime.date(prev_year, 1, 1) + datetime.timedelta(days=prev_yday - 1)
    except (TypeError, ValueError, OverflowError) as _swallowed_error:
        _log_swallowed("missed_block_day_seeds: prev_year = int(parts[0])", _swallowed_error)
        return []

    now_date = now_dt.date()
    gap_days = (now_date - prev_date).days
    if gap_days <= 1:
        return []

    n_missed = min(gap_days - 1, max_missed)
    start_offset = gap_days - n_missed
    seeds = []
    for i in range(n_missed):
        d = prev_date + datetime.timedelta(days=start_offset + i)
        seeds.append(media.block_day_seed(d, channel_num, block_offset))
    return seeds


def _station_inputs(snap, now, path_exists, forced_holiday_key):
    """(commercial tracks, the holiday key of a day or None, whether a day is a holiday day) that a station's projection reads, the same for every step worked out from it."""
    _items = snap.get("schedules", {}).get("Commercials", [])
    _commercials = media.build_commercial_tracks(_items, path_exists) if snap.get("commercials_enabled", False) and _items else []
    _playable = {}

    def _holiday_of(_d):
        _k = media.holiday_key_for_date(_d, forced_holiday_key, now.date())
        if not _k:
            return None
        if _k not in _playable:
            _playable[_k] = bool(media.holiday_day_tracks(snap, _k, path_exists)[0])
        return _k if _playable[_k] else None

    return _commercials, _holiday_of, (lambda _d: _holiday_of(_d) is not None)


def state_at_block_start(channel_key, snap, now, path_exists, order_seed_for, forced_holiday_key, block_key):
    """What a station has saved when block_key starts, stepped from the snapshot's saved block exactly as the projection steps through the blocks between (media.catch_up_state): {"show_pos", "commercial_next_pos", "show_order", "overrun_end"}, overrun_end being the second the block before block_key runs past its end to, or None. Nothing saved is changed (R16, R18)."""
    _commercials, _holiday_of, _is_holiday = _station_inputs(snap, now, path_exists, forced_holiday_key)
    _log = snap.get("playback_log", {}) or {}
    _built = _log.get("sched_block_key") or ""
    _pos = _log.get("show_pos") or {}
    _orders = copy.deepcopy(_log.get("show_order") or {})
    _stepped = media.catch_up_state(channel_key, snap, _pos, _built, block_key, path_exists, _commercials, order_seed_for, _is_holiday)
    if _stepped is None:
        _pos, _commercial = copy.deepcopy(_pos), copy.deepcopy(media.carried_commercial_state(_log))
    else:
        _pos, _commercial, _new_orders = _stepped[:3]
        _orders.update(_new_orders or {})
    _overrun = media.catch_up_overrun_end(channel_key, snap, _log.get("show_pos") or {}, _built, block_key, path_exists, _commercials, order_seed_for, _is_holiday)
    return {"show_pos": _pos, "commercial_next_pos": _commercial, "show_order": _orders, "overrun_end": _overrun}


# ============================================================================
# SECTION: Every plan follows the HUB's bundles
# ============================================================================
# WARNING: owner 2026-12-26: "everything goes through the HUB ... including what has already played, it is not dropped or rescheduled at any point unless all shows are confirmed done" and "that kinda logic should be pipelined so all channels act as they should without updating every section of code": the rule lives in media's draws (the random bag, the paired shorts, the in-order take) and in this one function; every place that works a schedule out (the server's planner, this computer's scheduler and its future rows) opens it once.


def channel_bundles(ch_info, path_exists):
    """The series and movie bundles of every file in a channel's lineups and holiday lineups (media.bundles_of_tracks), or None when they cannot be read."""
    try:
        lineups = list((ch_info.get("schedules") or {}).values()) + list((ch_info.get("holiday_schedules") or {}).values())
        items = [it for block in lineups if isinstance(block, list) for it in block]
        return media.bundles_of_tracks(media.build_raw_tracks(items, path_exists))
    except Exception as error:
        _log_swallowed("channel_bundles: reading the channel's bundles", error)
        return None


_LEDGER_KEPT = {}


def following_the_hub(hub, channel_key, ch_info, now, bundles=None, standing=None, from_epoch=None, path_exists=None):
    """The context a channel's schedule is worked out in: its draws follow the HUB's record of each bundle (every row the channel aired, and the standing rows given).
    from_epoch set (the rows that stand end there): the plan follows the record from there, with the standing rows counted.
    from_epoch None: the block on air is worked out from its start; the record is what aired before the block began, what aired in it since is drawn again as it aired, and every draw after follows the round."""
    def _ledger():
        nonlocal bundles
        _key = None
        if from_epoch is None and bundles is None:
            # WARNING: this computer's scheduler asks often and works the cycle on air out again each time, so the record of a block on air is kept until the HUB marks another row of the channel aired or its lineups change; owner 2026-12-26 ("we stay away from scans that happen ever min. i would rather put something that happens at the end of every show or commercial that pings the HUB to say, hey i finished"): the HUB writer gives every channel, watched or not, a pass as soon as its item on air ends (_hub_writer_next_stale), and that pass marks the item aired (_sync_hub_rows_for_block), which is what changes past_signature.
            try:
                _key = (str(channel_key).zfill(2), media.block_key_containing(ch_info.get("block_mode", "full_day"), now),
                        hub.past_signature(str(channel_key).zfill(2)),
                        hash(tuple(str(it.get("path") if isinstance(it, dict) else it) for block in list((ch_info.get("schedules") or {}).values()) + list((ch_info.get("holiday_schedules") or {}).values()) if isinstance(block, list) for it in block)))
            except Exception as error:
                _log_swallowed("following_the_hub: the key of the kept record", error)
                _key = None
            if _key is not None and _LEDGER_KEPT.get(_key[0], (None,))[0] == _key:
                return copy.deepcopy(_LEDGER_KEPT[_key[0]][1])
        if bundles is None and path_exists is not None:
            bundles = channel_bundles(ch_info, path_exists)
        built = _ledger_built()
        if _key is not None:
            _LEDGER_KEPT[_key[0]] = (_key, copy.deepcopy(built))
        return built

    def _ledger_built():
        now_epoch = now.timestamp()
        now_abs = now.toordinal() * 86400 + media.seconds_since_midnight_of(now)
        aired = []
        try:
            aired = list(hub.rows_between(str(channel_key).zfill(2), 0.0, now_epoch, now_epoch, full=True))
        except Exception as error:
            _log_swallowed("following_the_hub: reading what the channel aired", error)
        if from_epoch is not None:
            # WARNING: 3-day test, 2027-01-01 (ch11 21:51): a show that had begun and was not marked as on air yet was neither aired nor still to come here, so the guide listed it once more in the next round; every standing row counts, each once.
            have = {(str(r.get("slot_key")), r.get("position")) for r in aired if r.get("slot_key") is not None}
            rows = aired + [r for r in standing or () if r.get("slot_key") is None or (str(r.get("slot_key")), r.get("position")) not in have]
            return media.bundle_ledger_from_rows(rows, bundles, now_abs + (float(from_epoch) - now_epoch), abs_minus_epoch=now_abs - now_epoch)
        mode = ch_info.get("block_mode", "full_day")
        key = media.block_key_containing(mode, now) or ""
        parsed = media._parse_block_key(key)
        block_abs = None
        if parsed:
            for name, start_hour, _end in media._block_layout(mode):
                if name == parsed[1]:
                    block_abs = parsed[0] * 86400 + start_hour * 3600
        if block_abs is None:
            block_abs = now_abs
        block_epoch = now_epoch - (now_abs - block_abs)
        before = [r for r in aired if float(r.get("planned_start") or 0) < block_epoch - 0.5]
        inside = [r for r in aired if float(r.get("planned_start") or 0) >= block_epoch - 0.5]
        return media.bundle_ledger_from_rows(before, bundles, block_abs, replay_rows=inside, active=True, abs_minus_epoch=now_abs - now_epoch)

    return media.drawing_from_hub_bundles(_ledger)


def project_station(channel_key, snap, now, path_exists, order_seed_for, forced_holiday_key, hours_ahead, require_block_on_air=True):
    """(records, holiday_today): the (block name, key, start second, timeline, length) records of what a Full Day or block station airs until hours_ahead hours from now, holiday days included, in start order, and whether today is one of its holiday days; with require_block_on_air, None when the block on air is not the last block the scheduler built (the program leaves that channel to its scheduler). Without it (the server service, where no scheduler runs the profile), the records start from the last block built, so the blocks since then and the one on air are worked out the same way the catch-up does."""
    _commercials, _holiday_of, _is_holiday = _station_inputs(snap, now, path_exists, forced_holiday_key)
    _log = snap.get("playback_log", {}) or {}
    _mode = snap.get("block_mode", "full_day")
    _holiday_today = _is_holiday(now.date())
    if require_block_on_air and not _holiday_today and (not _log.get("sched_block_key") or _log.get("sched_block_key") != media.block_key_containing(_mode, now)):
        return None
    _records = [] if _holiday_today else media.project_future_blocks(
        channel_key, snap, now, path_exists, _commercials, order_seed_for, _is_holiday, hours_ahead)
    _records = _records + media.project_holiday_days(
        channel_key, snap, now, path_exists, _commercials, order_seed_for, _holiday_of, missed_block_day_seeds, hours_ahead, other_records=_records)
    _records.sort(key=lambda _r: _r[2])
    return _records, _holiday_today


# ============================================================================
# SECTION: Visualizer lineups
# ============================================================================


def visualizer_lineup_summary(stack, assets, pending, lineup, now):
    """One line on a Visualizer channel's songs: how many its file holds, how many may air, wait for a length or can never air, how many the round airing now holds and which of them airs now."""
    order = (lineup or {}).get("order") or []
    durations = (lineup or {}).get("durations") or {}
    airing = "nothing"
    if order:
        at = _naive_seconds(now) - float((lineup or {}).get("start", 0.0) or 0.0)
        walked = 0.0
        for i, p in enumerate(order):
            walked += float(durations.get(p, 0) or 0)
            if walked > at:
                airing = "song %d of %d" % (i + 1, len(order))
                break
    count = len(stack or [])
    return "%d song(s) in its file: %d may air, %d wait for a length, %d can never air; round %s holds %d, %d of them not measured yet; airing now: %s" % (
        count, len(assets or []), len(pending or []), max(0, count - len(assets or []) - len(pending or [])), (lineup or {}).get("round", "-"),
        len(order), len((lineup or {}).get("unmeasured") or []), airing)


VISUALIZER_LINEUP_VERSION = 2
try:
    import performance_governor as _schedule_governor
except Exception:
    _schedule_governor = None
# WARNING: the fallback number below must match VISUALIZER_CHAIN_RESTART_DAYS in performance_governor.py; it is used only when that module fails to import.
VISUALIZER_CHAIN_RESTART_DAYS = _schedule_governor.VISUALIZER_CHAIN_RESTART_DAYS if _schedule_governor is not None else 30
_EPOCH = datetime.datetime(1970, 1, 1)


def _naive_seconds(moment):
    """Seconds of a naive local date and time since 1970-01-01 (its own clock, no time zone)."""
    return (moment - _EPOCH).total_seconds()


def _midnight_seconds(moment):
    return _naive_seconds(datetime.datetime.combine(moment.date(), datetime.time(0, 0)))


def visualizer_round_order(members, prev_order, seed):
    """A new round of a Visualizer channel: every song once, in a shuffle; the last RANDOM_REPEAT_HOLD_BACK of the round before (as many as the list allows, never all of it) are shuffled in from NEW_ROUND_HELD_START_PERCENT of the round onward, the front filled from the others."""
    # WARNING: owner 2026-12-15 ("when you run out of music and it reshuffles, it takes the last so many audio tracks, and shuffles them 10% and on into the shuffle so they dont repeat right away"): the same rule as a new round of movies (media._draw_from_shuffle_bag).
    import random
    rng = random.Random(seed)
    order = sorted(members)
    rng.shuffle(order)
    n = len(order)
    if n <= 1:
        return order
    hold = media.repeat_hold_back(n)
    in_round = set(order)
    held_set = set([p for p in list(prev_order or []) if p in in_round][-hold:]) if hold else set()
    others = [p for p in order if p not in held_set]
    held = [p for p in order if p in held_set]
    front = min(len(others), max(1, -(-n * media.NEW_ROUND_HELD_START_PERCENT // 100)))
    tail = others[front:] + held
    rng.shuffle(tail)
    return others[:front] + tail


def _round_seed(channel_key, base, number):
    return "%s:%s:%d" % (str(channel_key).zfill(2), base, number)


def _round_length(order, durations):
    return sum(float(durations.get(p, 0) or 0) for p in order)


def visualizer_lineup(channel_key, assets, saved, now, scanned_length):
    """(lineup, changed): a Visualizer channel's schedule, one round after another: {"v", "base", "round", "start", "order", "durations", "members", "unmeasured", "history"}; "order" is the round airing at now, which began at "start" (naive seconds), "history" the rounds before it that ended within the last day."""
    # WARNING: this is the ONLY place a Visualizer schedule is worked out; the program's scheduler, its guide and the server service all use it, so they can never disagree.
    # WARNING: owner 2026-12-16 ("the 24 hour means shit. nothing is interrupted or stopped at midnight or reshuffled"): the schedule is a chain of rounds; a round is every song once, and when it runs out the next round is shuffled (visualizer_round_order) and starts where it ended. Midnight is nothing to it. A song added or a length measured never moves the song airing now.
    import random
    now_s = _naive_seconds(now)
    members = sorted({p for p, _a in assets})
    member_set = set(members)
    asset_by_path = {}
    for p, a in assets:
        asset_by_path.setdefault(p, a)

    def _best_length(path):
        real = scanned_length(path)
        if real is not None:
            return real
        return int((asset_by_path.get(path) or {}).get("duration", 0) or 0)

    if not members:
        return (copy.deepcopy(saved) if isinstance(saved, dict) else {}), False
    lineup = copy.deepcopy(saved) if isinstance(saved, dict) else None
    changed = False
    if not isinstance(lineup, dict) or lineup.get("v") != VISUALIZER_LINEUP_VERSION or not lineup.get("order"):
        base = "%d" % (int(str(channel_key).zfill(2)) + 400)
        durations = {p: _best_length(p) for p in members}
        start = _midnight_seconds(now)
        order = visualizer_round_order(members, [], _round_seed(channel_key, base, 0))
        old = lineup if isinstance(lineup, dict) else None
        if old is not None and old.get("order") and old.get("day") == "%d-%03d" % (now.year, now.timetuple().tm_yday):
            # WARNING: a saved lineup of the older daily kind (V2.9.3 and before) keeps airing where it is the first time this version reads it: its order is taken as the round airing now, begun where its current loop began; from then on it is a chain.
            old_durs = old.get("durations") or {}
            old_order = [p for p in old["order"] if p in member_set] or order
            loop = _round_length(old_order, {p: old_durs.get(p, durations.get(p, 0)) for p in old_order})
            if loop > 0:
                since_loop = (now_s - start - float(old.get("origin", 0.0) or 0.0)) % loop
                start = now_s - since_loop
                order = old_order + [p for p in order if p not in set(old_order)]
                for p in old_order:
                    if old_durs.get(p):
                        durations[p] = old_durs[p]
        lineup = {"v": VISUALIZER_LINEUP_VERSION, "channel": str(channel_key).zfill(2), "base": base, "round": 0, "start": start, "order": order,
                  "durations": durations, "members": members, "history": []}
        changed = True
    else:
        durations = lineup.setdefault("durations", {})
        upgrades = {}
        for p in lineup.get("unmeasured", []):
            real = scanned_length(p)
            if real is not None and real != durations.get(p):
                upgrades[p] = real
        if lineup.get("members") != members or upgrades:
            # WARNING: owner 2026-12-02 ("if you add more media, it needs to find its place not just be stacked at the end"): an added song goes in at a seeded random place among the songs still to air in this round, after the song airing now; a song taken away leaves the round; the song airing now keeps its exact place.
            order = list(lineup["order"])
            start = float(lineup.get("start", 0.0) or 0.0)
            at = now_s - start
            airing_idx, airing_seek, walked = len(order), 0.0, 0.0
            for i, p in enumerate(order):
                d = float(durations.get(p, 0) or 0)
                if walked + d > at:
                    airing_idx, airing_seek = i, at - walked
                    break
                walked += d
            if airing_idx < len(order):
                old_members = set(lineup.get("members") or [])
                airing_survived = order[airing_idx] in member_set
                survivors_before = sum(1 for p in order[:airing_idx] if p in member_set)
                new_order = [p for p in order if p in member_set]
                added = [p for p in members if p not in old_members and p not in set(new_order)]
                join_rng = random.Random("%s:join:%d:%d" % (lineup.get("base", ""), int(lineup.get("round", 0)), len(order)))
                join_rng.shuffle(added)
                first_free = survivors_before + (1 if airing_survived else 0)
                for p in added:
                    new_order.insert(join_rng.randint(min(first_free, len(new_order)), len(new_order)), p)
                for p in members:
                    if p in upgrades:
                        durations[p] = upgrades[p]
                    elif not durations.get(p):
                        durations[p] = _best_length(p)
                lineup["order"] = new_order
                lineup["start"] = now_s - (_round_length(new_order[:survivors_before], durations) + (airing_seek if airing_survived else 0.0))
            else:
                for p in members:
                    if p in upgrades:
                        durations[p] = upgrades[p]
                    elif not durations.get(p):
                        durations[p] = _best_length(p)
            lineup["members"] = members
            changed = True
    # WARNING: a round that has run out is followed by the next round, which starts where it ended; a PC off for more than VISUALIZER_CHAIN_RESTART_DAYS starts a new chain at today's midnight instead of walking every round it missed.
    if now_s - float(lineup["start"]) > VISUALIZER_CHAIN_RESTART_DAYS * 86400:
        lineup["start"] = _midnight_seconds(now)
        lineup["history"] = []
        changed = True
    while True:
        length = _round_length(lineup["order"], lineup["durations"])
        if length <= 0 or now_s < float(lineup["start"]) + length:
            break
        lineup.setdefault("history", []).append({"start": float(lineup["start"]), "order": list(lineup["order"])})
        lineup["round"] = int(lineup.get("round", 0)) + 1
        lineup["start"] = float(lineup["start"]) + length
        lineup["order"] = visualizer_round_order(members, lineup["history"][-1]["order"], _round_seed(lineup.get("channel", channel_key), lineup.get("base", ""), lineup["round"]))
        changed = True
    keep_from = _midnight_seconds(now) - 86400
    history = [h for h in lineup.get("history", []) if float(h["start"]) + _round_length(h["order"], lineup["durations"]) > keep_from]
    if len(history) != len(lineup.get("history", [])):
        lineup["history"] = history
        changed = True
    lineup["unmeasured"] = [p for p in members if scanned_length(p) is None]
    return lineup, changed


_WINDOW_CACHE = {}


def visualizer_tracks(lineup, now=None):
    """(track list, total seconds, origin seconds) of a Visualizer schedule for now's day: the songs from the one airing at midnight through the end of the day, one round after another; the position is (seconds since midnight - origin) % total and never wraps inside the day."""
    # WARNING: a lineup saved in the older daily form is turned into a chain by visualizer_lineup (which every caller runs first), so anything else here is no schedule.
    if not isinstance(lineup, dict) or lineup.get("v") != VISUALIZER_LINEUP_VERSION or not lineup.get("order"):
        return [], 0, 0.0
    if now is None:
        now = broadcast_clock.now().replace(tzinfo=None)
    day_start = _midnight_seconds(now)
    durs = lineup["durations"]
    key = (lineup.get("base"), lineup.get("round"), round(float(lineup["start"]), 3), tuple(lineup["order"]), tuple(sorted(durs.items())), day_start)
    hit = _WINDOW_CACHE.get(key)
    if hit is not None:
        return list(hit[0]), hit[1], hit[2]
    members = lineup.get("members") or sorted(set(lineup["order"]))
    rounds = [(float(h["start"]), list(h["order"])) for h in lineup.get("history", [])]
    rounds.append((float(lineup["start"]), list(lineup["order"])))
    number = int(lineup.get("round", 0))
    day_end = day_start + 86400.0
    while True:
        last_start, last_order = rounds[-1]
        length = _round_length(last_order, durs)
        if length <= 0 or last_start + length >= day_end:
            break
        number += 1
        rounds.append((last_start + length, visualizer_round_order(members, last_order, _round_seed(lineup.get("channel", ""), lineup.get("base", ""), number))))
    first = 0
    for i, (r_start, r_order) in enumerate(rounds):
        if r_start + _round_length(r_order, durs) > day_start:
            first = i
            break
    track_list = []
    for r_start, r_order in rounds[first:]:
        if r_start >= day_end:
            break
        track_list.extend({"path": p, "duration": durs.get(p, 0)} for p in r_order)
    total = sum(float(t["duration"] or 0) for t in track_list)
    origin = rounds[first][0] - day_start
    if len(_WINDOW_CACHE) > 64:
        _WINDOW_CACHE.clear()
    _WINDOW_CACHE[key] = (track_list, total, origin)
    return list(track_list), total, origin


# ============================================================================
# SECTION: Marathon and Visualizer loops
# ============================================================================


def _entry_parts_for_cut(entry):
    """The (file, length) parts an entry plays, in order, the way media.resolve_lineup_playback walks them."""
    if entry.get("is_pair"):
        return [(entry.get("pair_ep1_path", entry.get("path", "")), entry.get("pair_ep1_duration", 0)), (entry.get("pair_ep2_path", ""), entry.get("pair_ep2_duration", 0))]
    if entry.get("is_bundle"):
        return list(zip(entry.get("bundle_item_paths") or media.lineup_paths([entry]), entry.get("bundle_item_durations") or []))
    return None


def cut_entry_front(entry, cut):
    """The entries that air what is left of entry once its first cut seconds are gone (the clock moved to a new lineup part way into it): one entry for a plain show or commercial, and one per file still to play for a pair or bundle, the first starting part way in. Each carries duration and seek_offset; start_time is left to the caller."""
    cut = float(cut)
    parts = _entry_parts_for_cut(entry)
    if parts is None:
        piece = dict(entry)
        piece["seek_offset"] = float(entry.get("seek_offset", 0) or 0) + cut
        piece["duration"] = float(entry.get("duration", 0) or 0) - cut
        piece["interior_cut"] = True
        return [piece] if piece["duration"] > 0.05 else []
    pieces = []
    walked = 0.0
    for path, length in parts:
        length = float(length or 0)
        if not path or length <= 0:
            continue
        if walked + length <= cut + 0.05:
            walked += length
            continue
        into = max(0.0, cut - walked)
        piece = {"path": path, "duration": length - into, "is_commercial": False}
        if into > 0:
            piece["seek_offset"] = into
            piece["interior_cut"] = True
        pieces.append(piece)
        walked += length
    return pieces


def loop_day_timeline(timeline, total, ref_abs, day_ordinal):
    """One day of a looping channel (Marathon or Visualizer) as a timeline from that day's midnight (start_time in seconds after it): passes of timeline end to end, the loop position at any moment being (moment - ref_abs) % total in broadcast wall seconds. The entry on air at midnight starts there with what is left of it, and the one on air at the next midnight ends there, because the next day airs its own lineup from that moment."""
    start_abs = int(day_ordinal) * 86400
    end_abs = start_abs + 86400
    total = float(total)
    out = []
    if total <= 0 or not timeline:
        return out
    p = start_abs - ((start_abs - float(ref_abs)) % total)
    guard = 0
    while p < end_abs and guard < 5000:
        guard += 1
        for entry in timeline:
            length = float(entry.get("duration", 0) or 0)
            begins = p + float(entry.get("start_time", 0) or 0)
            if length <= 0 or begins + length <= start_abs:
                continue
            if begins >= end_abs:
                break
            pieces = cut_entry_front(entry, start_abs - begins) if begins < start_abs else [dict(entry)]
            at = max(begins, start_abs)
            for piece in pieces:
                piece["start_time"] = at - start_abs
                if at + float(piece["duration"]) > end_abs:
                    piece["duration"] = end_abs - at
                at += float(piece["duration"])
                out.append(piece)
        p += total
    return out


def loop_plan(channel_key, ch_info, now, path_exists, hours_ahead, day_lineup, marathon_anchor):
    """What a Marathon or Visualizer channel airs from the start of today until hours_ahead hours from now, as (slot key, the day's midnight clock second, the day's timeline) for each day, each day built with that day's own lineup the way the scheduler builds it: a Marathon with that day's breaks around the same series order, kept on the clock by marathon_anchor (broadcast wall seconds); a Visualizer with day_lineup(date) -> (track list, total seconds, origin seconds). An empty list when the channel cannot be worked out."""
    naive = now.replace(tzinfo=None)
    first = naive.toordinal()
    last = int((naive.toordinal() * 86400 + naive.hour * 3600 + naive.minute * 60 + naive.second + float(hours_ahead) * 3600.0) // 86400)
    plan = []
    if ch_info.get("is_visualizer", False):
        for ordinal in range(first, last + 1):
            day = datetime.datetime.fromordinal(ordinal)
            tracks, total, origin = day_lineup(day.date())
            if not tracks or total <= 0:
                continue
            cycle, at = [], 0.0
            for t in tracks:
                d = float(t.get("duration", 0) or 0)
                if d > 0:
                    cycle.append({"path": t["path"], "duration": d, "start_time": at, "is_commercial": False})
                    at += d
            day_tl = loop_day_timeline(cycle, at, ordinal * 86400 + float(origin), ordinal)
            if day_tl:
                plan.append(("%s@%d" % (media.block_key_for(day, "Music"), ordinal * 86400), broadcast_epoch_of(ordinal * 86400), day_tl))
        return plan
    if not marathon_anchor:
        return plan
    items = ch_info.get("schedules", {}).get("Marathon", [])
    raw = media.build_raw_tracks(items, path_exists)
    seed = (ch_info.get("playback_log") or {}).get("intro_seed")
    if not raw or not isinstance(seed, int) or isinstance(seed, bool):
        return plan
    ordered = media.build_ordered_tracks(raw, "marathon", "%d:marathon" % seed, show_order=(ch_info.get("playback_log") or {}).get("marathon_show_order"))
    durs = (ch_info.get("playback_log") or {}).get("marathon_cached_durations", {}) or {}
    tracks = media.apply_cached_durations(ordered, durs) if durs else ordered
    commercials = []
    if ch_info.get("commercials_enabled", False):
        citems = ch_info.get("schedules", {}).get("Commercials", [])
        commercials = media.build_commercial_tracks(citems, path_exists) if citems else []
    state = copy.deepcopy((ch_info.get("playback_log") or {}).get("commercial_pos"))
    for ordinal in range(first, last + 1):
        day = datetime.datetime.fromordinal(ordinal)
        day_seed = media.marathon_ad_seed(channel_key)
        timeline, total, _next_state = media.build_channel_timeline(tracks, commercials, ch_info, day_seed, commercial_state=copy.deepcopy(state))
        day_tl = loop_day_timeline(timeline or [], float(total or 0), float(marathon_anchor), ordinal)
        if day_tl:
            plan.append(("%s@%d" % (media.block_key_for(day, "Marathon"), ordinal * 86400), broadcast_epoch_of(ordinal * 86400), day_tl))
    return plan
