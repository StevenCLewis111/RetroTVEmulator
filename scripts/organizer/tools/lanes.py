"""lanes.py: converting several films at once, as many as this computer can really handle.

A "lane" is one place a conversion can run: a graphics card (or each of two Intel adapters, say the Arc card and the processor's
own graphics), or the processor for the easy ones (small pictures that cost it little). Nothing here is guessed from a
spec sheet. Each lane starts with one film, and the scheduler then tries one more at a time: if the lane's total speed (the
"×" real time of every film it is running, added up) goes up by at least 12%, that stays; if not, the extra film is stopped (it is
put back in line, nothing is lost) and the lane is left at what it can do. What each lane learned is kept for next time, per
computer. A lane that fails on a real film is put aside for the rest of the run and its film goes to the main lane.

It also backs off. When the Organizer's speed manager (core/speed.py) says the computer is busy (a game, a full-screen video,
other programs using the processor) only one film runs, and a film that has barely started is stopped and put back in line; the
ones near their end are allowed to finish. A closing or updating Organizer stops starting new films and lets the running ones
finish (an update) or stops them all (a close).

The Organizer's own "Start" uses run_phase(); the rest of this file is plain logic that tests drive with a fake clock.
"""
import sys
import collections, logging, threading, time
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager

import config as C
# WARNING: logs.failed: a failure carried past is written down once
import logs
import jobs

log = logging.getLogger("retro_tv.organizer.lanes")

try:
    import performance_governor as _gov
except Exception as _gov_error:
    logging.getLogger(__name__).warning("[MEDIA ORGANIZER] %s could not load performance_governor, its own values are used: %s", __name__, _gov_error)
    _gov = None
# WARNING: the fallback numbers below must match the values of the same names in performance_governor.py (ORGANIZER_LANES_*); they are used only when that module fails to import.
TRY_AFTER = getattr(_gov, "ORGANIZER_LANES_TRY_AFTER", 20.0) if _gov is not None else 20.0
JUDGE_AFTER = getattr(_gov, "ORGANIZER_LANES_JUDGE_AFTER", 25.0) if _gov is not None else 25.0
MAX_LOAD = getattr(_gov, "ORGANIZER_LANES_MAX_LOAD", 0.87) if _gov is not None else 0.87
LOAD_TOO_LONG = getattr(_gov, "ORGANIZER_LANES_LOAD_TOO_LONG", 20.0) if _gov is not None else 20.0
LOAD_STEP = getattr(_gov, "ORGANIZER_LANES_LOAD_STEP", 15.0) if _gov is not None else 15.0
CALM_FOR = getattr(_gov, "ORGANIZER_LANES_CALM_FOR", 20.0) if _gov is not None else 20.0
RATE_WINDOW = getattr(_gov, "ORGANIZER_LANES_RATE_WINDOW", 12.0) if _gov is not None else 12.0
MIN_AGE = getattr(_gov, "ORGANIZER_LANES_MIN_AGE", 12.0) if _gov is not None else 12.0
GAIN = getattr(_gov, "ORGANIZER_LANES_GAIN", 1.12) if _gov is not None else 1.12
DEEP_QUEUE = getattr(_gov, "ORGANIZER_LANES_DEEP_QUEUE", 8) if _gov is not None else 8
EASY_HEIGHT = getattr(_gov, "ORGANIZER_LANES_EASY_HEIGHT", 480) if _gov is not None else 480


def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


class Lane:
    def __init__(self, name, gpu=None, device=None, cap=1, only_card=False, easy_only=False, threads=None):
        self.name, self.gpu, self.device, self.cap = name, gpu, device, max(1, cap)
        self.only_card, self.easy_only, self.threads = only_card, easy_only, threads
        self.target, self.locked, self.trial, self.changed = 1, cap <= 1, None, 0.0
        # WARNING: owner 2026-12-28 ("make the changes needed to fix it"): the lane's speed at its present number of films, read twice before one more is tried, 2 x RATE_WINDOW apart so the two readings never share a moment; the faster reading is the base, so a slow moment of the computer shorter than one reading cannot make the extra film look like a gain
        self.base_reads = []
        self.fails = self.ok = 0
        self.disabled = False
        # WARNING: eased off to keep the computer from running flat out: no new films here (the running ones finish)
        self.paused = False
        self.subs = []

    @property
    # WARNING: what convert.replace_one(lane=…) wants
    def spec(self):
        return {"gpu": self.gpu, "device": self.device, "only_card": self.only_card}

    def __repr__(self): return f"<Lane {self.name} target={self.target}/{self.cap}{' locked' if self.locked else ''}>"


class _Procs:
    """job.proc stand-in: jobs.cancel / jobs.shutdown kill the parent's process; here that means every film's FFmpeg"""
    def __init__(self, subs): self.subs = subs
    def kill(self):
        for s in list(self.subs):
            try:
                if s.proc: s.proc.kill()
            except Exception as _failed: logs.failed("lanes._Procs.kill", _failed)
    def poll(self): return None


class Sub:
    """stands in for the job while one film converts (convert.py reads and writes a job's progress, process and speed)"""
    resume = None

    def __init__(self, parent, lane, item, src, dest, started):
        self.parent, self.lane, self.item, self.src0, self.dest0, self.started = parent, lane, item, src, dest, started
        self.proc, self.speed, self.how, self.percent, self.file_pct, self.message = None, None, "", 0.0, 0.0, ""
        # WARNING: this film only (backing off / a lane that didn't pay off)
        self._stop = False
        self.lane_threads = lane.threads
        self.thread = None
        self.result = None
        self.duration = None
        # WARNING: (time, percent): the real progress, to measure how fast it truly goes
        self.samples = collections.deque(maxlen=60)

    @property
    def cancelled(self): return self._stop or bool(self.parent.cancelled)
    @cancelled.setter
    def cancelled(self, v): self._stop = bool(v)

    def check(self):
        if self.cancelled: raise jobs.Cancelled()

    def stop(self):
        self._stop = True
        try:
            if self.proc: self.proc.kill()
        except Exception as _failed: logs.failed("lanes.Sub.stop", _failed)

    def age(self, now): return now - self.started

    def rate(self, now, window=12.0):
        """seconds of film made per second of waiting over the last few seconds, from the real progress (not FFmpeg's own 'speed',
        which is an average since it started and can flatter a film that has only just begun). None until it can tell."""
        dur = getattr(self, "duration", None)
        old = next((p for p in self.samples if now - p[0] <= window), None)
        if not dur or old is None or now - old[0] < window * 0.6: return None
        return max(0.0, (self.file_pct - old[1]) / 100.0 * dur / (now - old[0]))


# WARNING: ---------------------------------------------------------------- which lanes this computer has
def short_name(path):
    """The name a file is shown by on the work line: the Organizer's own reading of it (tools.media.parse, nothing looked up), "Show S01E05" for an episode, "Title (Year)" for a film, so the line keeps room for how far it is and the time left; the file's own name when it reads as neither."""
    # WARNING: owner 2026-12-26 (screenshot "converting [AnimeRG] One Piece - 642 [1080p] [Multi-Sub] [x265] [pseudo].mkv (13%) → MP4 ·"): "simplify these names the same way our program does so that we can see the rest of the text when they are not renamed yet"; the long name pushed "51 of 215 · about 5 min each, about 14 h left" off the line.
    import os
    try:
        from tools import media as M
        info = M.parse(path) or {}
        title = M.clean(info.get("title") or "")
        if title and info.get("kind") == "episode" and info.get("season") is not None and info.get("episodes"):
            return f"{title} {M.ep_code(info['season'], info['episodes'])}"
        if title and info.get("kind") == "seriesmovie" and info.get("season") is not None and info.get("episodes"):
            import name_reader
            return f"{title} {name_reader.movie_tag_text(info['season'], info.get('after'), info['episodes'][0])}"
        if title and info.get("kind") == "movie":
            return f"{title} ({info['year']})" if info.get("year") else title
    except Exception as parse_error:
        import logs
        logs.failed("lanes.short_name: reading the file's name", parse_error)
    return os.path.splitext(os.path.basename(path))[0]


def _learned(): return dict(C.get("convert.lane_caps") or {})

def _remember(lane):
    try:
        d = _learned(); d[lane.name] = lane.target; C.set("convert.lane_caps", d)
    except Exception: log.debug("couldn't keep what the lane learned", exc_info=True)

def discover():
    """the lanes for this computer, main lane first."""
    # WARNING: Always as many as the computer can take: owner 2026-12-10, "it will be smart throttled by the retro tv app. if it has the room it scans one more, and if it still has room it scans one more, if it even comes close to the point that would effect playback it backs off" (the program's load level, core/speed.py with_program)
    from tools import gpu as G
    import speed
    try: fam = G.best()
    except Exception as _failed: logs.failed("lanes.discover", _failed); fam = None
    if not fam:
        # WARNING: the processor alone gains nothing from two films at once (each uses it all)
        return [Lane("main", cap=1)]
    lanes = []
    devs = []
    try: devs = G.devices() if fam == "qsv" else []
    except Exception: log.exception("listing graphics adapters")
    # WARNING: e.g. an Arc card and the processor's own graphics: each is a lane
    if len(devs) >= 2:
        for d in devs:
            lanes.append(Lane(d["name"], gpu="qsv", device=d["index"], cap=4, only_card=bool(lanes), threads=max(2, speed.cores() // 4)))
    else:
        lanes.append(Lane(((G.caps().get("families") or {}).get(fam) or {}).get("card") or "graphics card", cap=4, threads=max(2, speed.cores() // 4)))
    # WARNING: the processor lane is always offered; the scheduler keeps it only while it pays off
    if speed.cores() >= 8:
        lanes.append(Lane("processor", gpu="cpu", cap=1, easy_only=True, threads=max(2, speed.cores() // 3)))
    learned = _learned()
    for l in lanes:
        if l.name in learned:
            l.target = max(1, min(l.cap, int(learned[l.name]))); l.locked = True
    return lanes


# WARNING: ---------------------------------------------------------------- the scheduler
def _fmt(s):
    return f"{s / 3600:.0f} h" if s >= 5400 else f"{s / 60:.0f} min" if s >= 60 else "under a minute"


def run_phase(parent, todo, work, lanes, on_ok, on_fail, heights=None, level=None, clock=time.time, sleep=time.sleep,
              tick=1.0, to="mp4", load=None, max_load=None):
    """convert every item in todo, several at a time.
    todo     list of (item, src, dest)
    work     work(sub, item, dest, lane) -> result; raises convert.ConvertError (a problem with this film) or jobs.Cancelled
    on_ok    on_ok(item, src, dest, result)       on_fail(item, src, dest, error)    (both called from the worker; one at a time)
    heights  heights(path) -> the picture's height (for the processor lane's "easy ones"); cached here
    Returns when everything is done. Raises jobs.Cancelled when the job is cancelled (all films stopped) or when an update is waiting
    (parent.stop_after: the running films finish, no new one starts)."""
    import speed
    level = level or speed.level
    load = load or speed.load
    cap = max(0.4, min(2.0, max_load if max_load is not None else MAX_LOAD))
    queue = collections.deque(todo)
    total, finished = len(todo), 0
    subs = []
    parent.proc = _Procs(subs)
    parent.done_srcs = []
    lock = threading.RLock()
    # WARNING: a film finished: look at the line again at once (not after the next tick)
    wake = threading.Event()
    seen_h = {}
    t0 = clock()

    def height_of(path):
        if path not in seen_h:
            try: seen_h[path] = (heights(path) if heights else 0) or 0
            except Exception as _failed: logs.failed("lanes.height_of", _failed); seen_h[path] = 0
        return seen_h[path]

    def runner(sub):
        nonlocal finished
        item, dest, lane = sub.item, sub.dest0, sub.lane
        try:
            res = work(sub, item, dest, lane.spec if lane else None)
        except jobs.Cancelled as _caught:
            logs.failed("lanes.runner: res = work(sub, item, dest, lane.spec if lane else None)", _caught)
            sub.result = "stopped"
        # WARNING: ConvertError and anything unexpected
        except Exception as e:
            with lock:
                # WARNING: a helper lane failed: the main lane gets this film, and the lane is doubted
                if lane.only_card or lane.easy_only:
                    lane.fails += 1
                    if lane.fails >= 2 and lane.ok == 0:
                        lane.disabled = True; log.warning("%s didn't work for two films in a row: not used again this run", lane.name)
                    if not item.get("_retried"):
                        item["_retried"] = True; item["_main_only"] = True
                        sub.result = "retry"; return
                finished += 1
                try: on_fail(item, sub.src0, dest, e)
                except Exception: log.exception("recording a failed conversion")
            sub.result = "failed"
        else:
            with lock:
                lane.ok += 1; finished += 1; parent.done_srcs.append(sub.src0)
                try: on_ok(item, sub.src0, dest, res)
                except Exception: log.exception("recording a finished conversion")
            sub.result = "ok"
        finally:
            wake.set()

    # WARNING: when the computer was last busy: films only multiply again after it's been calm a while
    last_bad = [float("-inf")]
    def allowed():
        lv = level()
        # WARNING: owner 2026-12-11: while the throttle holds the films back (part of each second, or paused), no more start; one runs, slowed.
        if speed.paused(): last_bad[0] = clock(); return 0
        if lv != "full" or speed.duty() < 1.0: last_bad[0] = clock(); return 1
        if clock() - last_bad[0] < CALM_FOR: return 1
        return sum(l.target for l in lanes if not l.disabled and not l.paused)

    def lane_agg(lane, now):
        live = [s for s in lane.subs]
        if not live or any(s.age(now) < MIN_AGE for s in live): return None
        rates = [s.rate(now, RATE_WINDOW) for s in live]
        if any(r is None for r in rates): return None
        return sum(rates)

    def pick(lane):
        """the next film this lane may take (None if there isn't one)"""
        if lane.easy_only:
            # WARNING: the first few in line: it works right beside the cards' films, so they sit together in the list
            near = range(min(len(queue), 12))
            for k in near:
                it, src, dest = queue[k]
                if it.get("_main_only"): continue
                h = height_of(dest)
                if 0 < h <= EASY_HEIGHT: del queue[k]; return (it, src, dest)
            # WARNING: a long line: the processor takes the next one that isn't tied to a card, even a big one
            if len(queue) >= DEEP_QUEUE:
                for k in near:
                    if not queue[k][0].get("_main_only"):
                        entry = queue[k]; del queue[k]; return entry
            return None
        for k, (it, src, dest) in enumerate(queue):
            if it.get("_main_only") and lane is not lanes[0]: continue
            del queue[k]; return (it, src, dest)
        return None

    def start(lane, entry, now):
        it, src, dest = entry
        sub = Sub(parent, lane, it, src, dest, now)
        # WARNING: the work line is drawn every tick; the file's name is read once here, not on every draw.
        sub.shown_name = short_name(sub.dest0)
        sub.thread = job_manager.thread(f"convert {lane.name}", runner, args=(sub,), lane="organizer", loop=True)
        lane.subs.append(sub); subs.append(sub); sub.thread.start()

    def reap(now):
        for sub in [s for s in subs if s.result is not None]:
            subs.remove(sub); sub.lane.subs.remove(sub)
            if sub.result in ("stopped", "retry") and not parent.cancelled:
                # WARNING: back in line, first
                queue.appendleft((sub.item, sub.src0, sub.dest0))

    over_since, last_shed = [None], [float("-inf")]
    def keep_cool(now):
        """the whole processor flat out for a while: take one film fewer (the processor lane first, then the lane doing the most), never below one"""
        ld = load()
        if ld <= cap: over_since[0] = None; return
        if over_since[0] is None: over_since[0] = now
        if now - over_since[0] < LOAD_TOO_LONG or now - last_shed[0] < LOAD_STEP: return
        helper = next((l for l in lanes if l.easy_only and not l.paused and not l.disabled), None)
        if helper is not None: helper.paused = True; what = helper.name
        else:
            big = max((l for l in lanes if not l.disabled and l.target > 1), key=lambda l: l.target, default=None)
            if big is None: return
            big.target -= 1; big.locked = True; what = big.name
        last_shed[0] = now
        log.info("%s: the computer was %.0f%% busy for %.0fs (limit %.0f%%): one film fewer there", what, ld * 100, now - over_since[0], cap * 100)

    def adapt(now):
        """try one more film in a lane; keep it only if the lane's total speed really goes up"""
        for lane in lanes:
            if lane.disabled or lane.locked or lane.easy_only or lane.cap <= 1 or load() > cap - 0.1 or speed.duty() < 1.0: continue
            tr = lane.trial
            if tr is None:
                if (len(queue) >= 2 and level() == "full" and now - lane.changed >= TRY_AFTER and len(lane.subs) >= lane.target):
                    read = lane_agg(lane, now)
                    if read and lane.target < lane.cap and (not lane.base_reads or now - lane.base_reads[-1][0] >= 2 * RATE_WINDOW):
                        lane.base_reads = (lane.base_reads + [(now, read)])[-2:]
                    if len(lane.base_reads) >= 2 and lane.target < lane.cap:
                        base = max(r for _t, r in lane.base_reads)
                        lane.base_reads = []
                        lane.trial = {"base": base, "at": now, "n": lane.target + 1, "passed": 0}; lane.target += 1
                        log.info("%s: trying %d films at once (now %.1f× real time in all, the faster of two readings)", lane.name, lane.target, base)
                else:
                    lane.base_reads = []
                continue
            if now - tr["at"] < JUDGE_AFTER: continue
            agg = lane_agg(lane, now)
            if agg is None:
                if now - tr["at"] > 90: lane.trial = None; lane.target = max(1, lane.target - 1); lane.locked = True; _remember(lane)
                continue
            if agg >= tr["base"] * GAIN:
                tr["passed"] += 1
                # WARNING: owner 2026-12-28: the extra film is kept only when it is faster on two checks JUDGE_AFTER apart; it is saved for good (_remember), so one lucky reading must not decide it
                if tr["passed"] < 2:
                    log.info("%s: %d films at once looks faster (%.1f× → %.1f×); checked once more before it is kept", lane.name, tr["n"], tr["base"], agg)
                    tr["at"] = now
                    continue
                log.info("%s: %d films at once is faster on two checks (%.1f× → %.1f×): kept", lane.name, tr["n"], tr["base"], agg)
                lane.trial, lane.changed = None, now
                if lane.target >= lane.cap: lane.locked = True; _remember(lane)
            else:
                log.info("%s: %d films at once is no faster (%.1f× → %.1f×): back to %d", lane.name, tr["n"], tr["base"], agg, tr["n"] - 1)
                lane.target = max(1, tr["n"] - 1); lane.trial = None; lane.locked = True; _remember(lane)
                extra = sorted([s for s in lane.subs if s.result is None], key=lambda s: -s.started)
                if len(extra) > lane.target and extra[0].file_pct < 20: extra[0].stop()

    def back_off(now):
        """busy computer: no new films start, and the ones running carry on (stopping and restarting a film wastes what it had done).
        Only a really busy computer (a full-screen game: level "gentle") pauses the newest, and only a film that has barely begun."""
        if level() != "gentle": return
        live = [s for s in subs if s.result is None]
        over = len(live) - 1
        for s in sorted(live, key=lambda s: -s.started):
            if over <= 0: break
            if s.file_pct < 5 and s.age(now) > 5 and not s._stop: s.stop(); over -= 1

    def show(now):
        live = [s for s in subs if s.result is None]
        for s in live: s.samples.append((now, s.file_pct))
        if not live: return
        live.sort(key=lambda s: s.started)
        parent.active = [{"src": s.src0, "dest": s.dest0, "pct": s.file_pct, "lane": s.lane.name} for s in live]
        parent.now_src, parent.file_pct = live[0].src0, live[0].file_pct
        sp = [s.speed for s in live if s.speed]
        parent.speed = sum(sp) if sp else None
        parent.file_started = live[0].started
        # WARNING: owner 2026-12-26 (send_logs101: "thats the same episode it has said its doing for a long time now"): a re-encode held to 10% of the time by the PC's heat showed only "1 of 215" for hours; each file shows how far along it is.
        names = ", ".join(f"{s.shown_name} ({s.file_pct:.0f}%)" for s in live[:3]) + (f" and {len(live) - 3} more" if len(live) > 3 else "")
        part = finished + sum(s.file_pct for s in live) / 100.0
        carried = int(getattr(parent, "carried_done", 0) or 0)
        parent.overall = (carried + part) / max(1, total + carried) * 100
        parent.percent = parent.overall
        per = {}
        for s in live: per.setdefault(s.lane.name, []).append(s)
        parent.how = " + ".join(f"{n}: {len(v)} at once" + (" (testing)" if next(l for l in lanes if l.name == n).trial else "") for n, v in sorted(per.items()))
        eta = ""
        if part >= 0.03 and now - t0 > 5:
            each = (now - t0) / part
            eta = f" · about {_fmt(each)} each, about {_fmt(each * (total - part))} left" + (" (a first guess)" if finished == 0 else "")
        many = f"{len(live)} at once: " if len(live) > 1 else ""
        parent.message = f"converting {many}{names} → {to.upper()} · {finished + 1} of {total}{eta}"

    try:
        while True:
            now = clock()
            if parent.cancelled:
                for s in list(subs): s.stop()
                for s in list(subs): s.thread.join(_wait_s("WAIT_ORGANIZER_LANES_RUN_PHASE_JOIN_2", 30))
                raise jobs.Cancelled()
            reap(now)
            soft_stop = bool(getattr(parent, "stop_after", False))
            if not queue and not subs: break
            if soft_stop and not subs: parent.cancelled = True; parent.check()
            if not soft_stop:
                back_off(now); keep_cool(now); adapt(now)
                room = allowed() - len([s for s in subs if s.result is None])
                for lane in lanes:
                    while room > 0 and queue and not lane.disabled and not lane.paused and len([s for s in lane.subs if s.result is None]) < lane.target:
                        if lane.easy_only and level() != "full": break
                        e = pick(lane)
                        if e is None: break
                        start(lane, e, now); room -= 1
                    if not queue: break
            show(now)
            if sleep is time.sleep: wake.wait(tick); wake.clear()
            else: sleep(tick)
        for s in list(subs): s.thread.join(_wait_s("WAIT_ORGANIZER_LANES_RUN_PHASE_JOIN", 5))
    finally:
        parent.proc = None
