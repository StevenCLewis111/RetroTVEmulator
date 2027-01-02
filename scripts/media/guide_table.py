"""The TV guide's prepared table: each channel's cells for the guide's 7 visible days, built in the background from the schedule the hub keeps, so the guide only reads it and never works a schedule out while it is on screen."""
# WARNING: owner 2026-11-23: "why is the tv guide not just grabbing the already known schedule, caching the 7 visible days of scheduling, and updating it once a day at midnight"; the table is built at boot, moved on at midnight, and a channel is built again only when the hub says that channel's schedule changed. The guide reads it and nothing else.
import bisect
import threading

# ============================================================================
# SECTION: Layers and the stored tables
# ============================================================================
# WARNING: how a hub row is ranked when two rows claim the same time: what aired (or is airing) wins over the block's plan, and the plan wins over the projected future.
LAYER_PAST = "past"
LAYER_PLAN = "plan"
LAYER_FUTURE = "future"
LAYERS = (LAYER_PAST, LAYER_PLAN, LAYER_FUTURE)

_tables = {}
_lock = threading.Lock()
_version = [0]


def _key(channel):
    return str(channel).rsplit(":", 1)[-1].zfill(2)


# ============================================================================
# SECTION: Building one channel's cells
# ============================================================================


def row_cell(row):
    """One hub row as a cell (start epoch, end epoch, entry), the entry holding the row's saved guide facts; None for a row with no facts, no file or no length."""
    facts = row.get("guide_entry")
    if not facts or not row.get("path"):
        return None
    length = float(row.get("used_length") or 0)
    if length <= 0 or row.get("planned_start") is None:
        return None
    start = float(row["planned_start"])
    entry = dict(facts)
    entry.setdefault("path", row["path"])
    entry["duration"] = length
    entry.setdefault("is_commercial", row.get("kind") == "commercial")
    return (start, start + length, entry)


def layer_cells(rows, now_epoch=None):
    """The cells of one layer's rows in start order, overlaps handled as tidy_cells does."""
    return tidy_cells((c for c in (row_cell(r) for r in rows) if c is not None), now_epoch)


def _moved_to(cell, start):
    """The cell moved to begin at start, keeping its length and entry."""
    return (start, start + (cell[1] - cell[0]), cell[2])


def tidy_cells(cells, now_epoch=None):
    """Cells in start order. A cell that starts at or after now_epoch and overlaps the one before it is moved to begin when that one ends, and the cells after it move with it; a cell before now_epoch (or with no now_epoch) that overlaps the one before it is left out, and so is one before now_epoch that runs into a cell still to come."""
    # WARNING: owner 2026-11-23: "it should never skip the next show bc it didnt fit anymore, you shift the schedule to make it fit". Only what is still to come is moved; history is drawn as it aired.
    # WARNING: a layer's rows come from one timeline and follow each other; a row that began before now and runs into one still to come never aired, so it is the one left out and it moves nothing.
    out = []
    for cell in sorted(cells, key=lambda c: c[0]):
        to_come = now_epoch is not None and cell[0] >= now_epoch
        if out and cell[0] < out[-1][1] - 0.5:
            if not to_come:
                # WARNING: 3-day test, 2027-01-01 (ch08 21:30): a show that came on 4 s before the saved end of the movie ahead of it was left out of the guide while it was playing. A few seconds of overlap between two that aired ends the first one early; only a longer one leaves the second out.
                before = out[-1]
                over = before[1] - cell[0]
                if over > AIRED_OVERLAP_MAX_SECONDS or over > (before[1] - before[0]) / 2.0 or cell[1] <= before[1]:
                    continue
                out[-1] = (before[0], cell[0], before[2])
                out.append(cell)
                continue
            while out and out[-1][0] < now_epoch and cell[0] < out[-1][1] - 0.5:
                out.pop()
            if out and cell[0] < out[-1][1] - 0.5:
                cell = _moved_to(cell, out[-1][1])
        out.append(cell)
    return out


def _same_airing(a, b):
    """True when two cells hold one airing of the same show: the same file, or the same pair or bundle of files."""
    ea, eb = a[2] or {}, b[2] or {}
    if ea.get("is_commercial") or eb.get("is_commercial") or not ea.get("path") or ea.get("path") != eb.get("path"):
        return False
    if ea.get("is_pair") or eb.get("is_pair"):
        return (ea.get("pair_ep1_path"), ea.get("pair_ep2_path")) == (eb.get("pair_ep1_path"), eb.get("pair_ep2_path"))
    if ea.get("is_bundle") or eb.get("is_bundle"):
        return list(ea.get("bundle_item_paths") or ()) == list(eb.get("bundle_item_paths") or ())
    return True


try:
    import performance_governor as _governor
except Exception:
    _governor = None
# WARNING: the fallback number below must match GUIDE_MOVE_ON_MAX_SECONDS in performance_governor.py; it is used only when that module fails to import.
MOVE_ON_MAX_SECONDS = _governor.GUIDE_MOVE_ON_MAX_SECONDS if _governor is not None else 300.0
# WARNING: the fallback number below must match GUIDE_AIRED_OVERLAP_MAX_SECONDS in performance_governor.py; it is used only when that module fails to import.
AIRED_OVERLAP_MAX_SECONDS = _governor.GUIDE_AIRED_OVERLAP_MAX_SECONDS if _governor is not None else 30.0


def combine(layers, now_epoch=None):
    """The cells of the past, plan and future layers laid together in that order of rank. A lower-ranked cell that starts at or after now_epoch and runs into a higher-ranked cell is moved to begin when that cell ends (the higher one overflows into it), and the cells after it move with it; one that starts before now_epoch is kept only where no higher-ranked cell already claims its time. Returns the cells in start order."""
    # WARNING: owner 2026-11-23: a show that runs over keeps playing and the schedule after it moves to fit; the guide dropped a show that overlapped the one before it by a few seconds and drew OFF AIR in its place.
    kept, starts = [], []
    for name in LAYERS:
        own = set()
        for cell in sorted(layers.get(name) or [], key=lambda c: c[0]):
            to_come = now_epoch is not None and cell[0] >= now_epoch
            moved = False
            began = cell[0]
            while True:
                i = bisect.bisect_right(starts, cell[0])
                if i > 0 and kept[i - 1][1] > cell[0] + 0.5:
                    blocker = kept[i - 1]
                elif i < len(kept) and kept[i][0] < cell[1] - 0.5:
                    blocker = kept[i]
                else:
                    break
                # WARNING: owner logs 2026-11-28 (send_logs84): a lower-ranked cell was moved past one higher-ranked cell after another until it found room, so a layer covering the same hours as a higher one was pushed whole past its end (twice the shows in the guide) and the guide's thread held the processor 61 s on a 4-core PC while the picture stuttered. A run-over moves a cell once, to the end of the cell it runs into; a cell that begins with a higher-ranked one, or is still blocked after its move, lies inside time a higher-ranked layer already holds and is left out.
                if not to_come:
                    # WARNING: owner 2026-12-11 ("fix this", the OFF AIR block between two shows): on a User the server's new plan had the show on air from 16:07:42 to 17:21:42 while the hub's history held the same show from 16:44:50 to 17:08:32 (the old plan's row, closed when the new plan came); the plan's cell was left out whole and the guide drew OFF AIR from 17:08:32 to 17:21:42. A cell on air now keeps its time after a higher-ranked cell that ended before now.
                    if now_epoch is not None and cell[0] < now_epoch < cell[1] and blocker[1] < cell[1] - 0.5 and blocker[1] <= now_epoch + 0.5:
                        # WARNING: owner 2026-12-22 (send_logs71, ch11): Firefly S01E01 aired from 02:08:58 to 03:35:41; a new plan at 03:30:04 closed the history's row there, and the plan's own row of the same airing came back as a second cell from 03:30:04 with no seek offset, so the guide drew Firefly twice. When the history's cell is the same airing (same file or pair), it is that cell that runs on to the plan's end.
                        if _same_airing(blocker, cell):
                            j = kept.index(blocker)
                            kept[j] = (blocker[0], cell[1], blocker[2])
                            cell = None
                            break
                        cell = (blocker[1], cell[1], cell[2])
                        continue
                    cell = None
                    break
                if id(blocker) in own:
                    # WARNING: 3-day test, 2027-01-01 (ch05 21:01): the next round's 7 s intro ran into the outro before it and was moved to where Night Shift S01E02 starts; taken as that show's place being claimed, the show was dropped and the guide had a 22 minute hole. The layer's own cells only push each other on.
                    cell = _moved_to(cell, blocker[1])
                    continue
                # WARNING: 3-day test, 2027-01-01 (ch10 23:18): a round that began 20 s before the break ahead of it was over ran into two commercials, was moved past the first and left out at the second, and the guide had an 11 minute hole; a cell is moved past a few short ones, up to MOVE_ON_MAX_SECONDS in all.
                if (moved and blocker[1] - began > MOVE_ON_MAX_SECONDS) or (not moved and abs(blocker[0] - cell[0]) <= 0.5):
                    cell = None
                    break
                cell = _moved_to(cell, blocker[1])
                moved = True
            if cell is None:
                continue
            kept.insert(i, cell)
            own.add(id(cell))
            starts.insert(i, cell[0])
    return kept


# ============================================================================
# SECTION: Made-up listings before a channel's first show of the day
# ============================================================================


def _show_of(entry):
    """The show a guide entry belongs to (its series or title as the guide names it), for the order of the made-up listings."""
    for key in ("_series_title", "series", "show", "title"):
        value = entry.get(key) if isinstance(entry, dict) else None
        if value:
            return str(value).strip().lower()
    path = str((entry or {}).get("path") or "")
    folder = path.replace("\\", "/").rstrip("/").rsplit("/", 2)
    return (folder[-2] if len(folder) >= 2 else path).lower()


def backfill(cells, midnight):
    """The merged cells (entry, start, end, block) with made-up listings laid before the day's first real show back to midnight, when nothing aired on the channel between midnight and that show (a channel set up today).

    The made-up listings follow the channel's own order backwards from that first show, show by show, each one a copy of the listings of that show as they air after it (so they look like the real ones and are as long as that show's episodes and breaks), and the earliest is cut at midnight. They never aired, are marked made_up, and change nothing of the channel's schedule; the next day's guide begins at its own midnight with real listings, so they are gone then."""
    # WARNING: owner 2026-12-22 ("back fill the tv guide with fake listings in that order that never really played or had an episode. they just match the length of the average episode of those shows" ... "it matches the listings it copying" ... "make sure the fake listings only go back to midnight where the tv guide cuts off ... and they are cleared after the day ends, being replaced with a full day of real scheduling"): the first real show's start never moves.
    real = [c for c in cells if c[0] is not None]
    if not real:
        return cells
    first_start = min(c[1] for c in real)
    if first_start <= midnight + 1.0 or any(c[0] is not None and c[2] > midnight + 1.0 and c[1] < first_start for c in cells):
        return cells
    template = sorted((c for c in real if c[1] >= first_start - 0.5), key=lambda c: c[1])
    order, units, prev, taking = [], {}, None, False
    for cell in template:
        show = _show_of(cell[0])
        if show != prev:
            taking = show not in units
            if taking:
                order.append(show)
                units[show] = []
        if taking:
            units[show].append(cell)
        prev = show
    if not order:
        return cells
    made, cursor, at = [], first_start, 0
    while cursor > midnight + 1.0:
        at = (at - 1) % len(order)
        unit = units[order[at]]
        length = sum(c[2] - c[1] for c in unit)
        if length <= 1.0:
            break
        start = cursor - length
        for c in unit:
            span = c[2] - c[1]
            if start + span > midnight + 1.0:
                entry = dict(c[0])
                entry["made_up"] = True
                made.append((entry, max(midnight, start), start + span, c[3]))
            start += span
        cursor -= length
    kept = [c for c in cells if not (c[0] is None and c[1] < first_start and c[2] > midnight)]
    return sorted(made + kept, key=lambda c: c[1])


# ============================================================================
# SECTION: Storing and reading the table
# ============================================================================


def put(channel, start_epoch, end_epoch, cells):
    """Replaces a channel's table with these cells (start epoch, end epoch, entry) in start order, for the span start_epoch to end_epoch. Returns True when the channel's cells differ from the ones it had, False when nothing a viewer would see changed (the table and the version are then left as they were)."""
    cells = list(cells)
    table = {"start": float(start_epoch), "end": float(end_epoch), "cells": cells, "ends": [c[1] for c in cells],
             "shape": [(round(c[0], 1), round(c[1], 1), c[2].get("path"), bool(c[2].get("is_commercial"))) for c in cells]}
    with _lock:
        held = _tables.get(_key(channel))
        # WARNING: a show starting or ending moves its row from plan to history without changing any cell; the guide is drawn again only when a cell or the span changed.
        if held is not None and held["shape"] == table["shape"] and held["start"] == table["start"] and held["end"] == table["end"]:
            return False
        _version[0] += 1
        table["version"] = _version[0]
        _tables[_key(channel)] = table
        return True


def forget(channel=None):
    """Drops one channel's table, or every table."""
    with _lock:
        _version[0] += 1
        if channel is None:
            _tables.clear()
        else:
            _tables.pop(_key(channel), None)


def version():
    """A number that changes whenever any channel's table is replaced or dropped."""
    return _version[0]


def table(channel):
    """The channel's table as last built, or None when it has none yet."""
    return _tables.get(_key(channel))


def cells_between(channel, start_epoch, end_epoch):
    """The cells of the channel's table that touch the span, in start order, or None when the channel has no table yet."""
    found = _tables.get(_key(channel))
    if found is None:
        return None
    cells, ends = found["cells"], found["ends"]
    out = []
    i = bisect.bisect_right(ends, float(start_epoch))
    while i < len(cells) and cells[i][0] < end_epoch:
        out.append(cells[i])
        i += 1
    return out
