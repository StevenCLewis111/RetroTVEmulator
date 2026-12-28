"""
jobs.py: long tasks (like converting a video) run in the background, so the program and its menus stay usable.

    job = jobs.submit("Convert Holiday.mkv to mp4", work)      work(job) does the task; it can set job.percent / job.proc
    jobs.wait(job, 20)          wait up to 20 s (handy for quick ones: answer straight away if it's already done)
    jobs.recent()               the last jobs, newest first
    jobs.cancel(id)             stop one (its half-made file is removed by the work function)
    jobs.listeners.append(fn)   fn(job) is called when a job finishes (the Organizer menu shows what happened)
"""
import itertools, queue, threading, time, traceback
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import logs

log = logs.get(__name__)
_ids = itertools.count(1)
_q = queue.Queue()
_all = []
_lock = threading.Lock()
listeners = []

class Cancelled(Exception): pass

class Job:
    def __init__(self, title, work, kind="convert"):
        self.id, self.title, self.work, self.kind = next(_ids), title, work, kind
        self.status, self.percent, self.message, self.result = "waiting", 0.0, "", None
        self.added, self.started, self.ended = time.time(), None, None
        self.proc, self.cancelled, self.done = None, False, threading.Event()
        # WARNING: how fast a conversion runs (× real time), and on what
        self.speed, self.how = None, ""

    def progress_text(self):
        """'9% · 0.3× real time · about 24 min left · on the processor'"""
        bits = [f"{self.percent:.0f}%"]
        sp = getattr(self, "speed", None)
        if sp: bits.append(f"{sp:.1f}× real time" if sp < 10 else f"{sp:.0f}× real time")
        if self.started and 1 < self.percent < 99:
            left = (time.time() - self.started) * (100 - self.percent) / self.percent
            bits.append(f"about {int(left // 60)} min left" if left >= 90 else f"about {int(left)} s left")
        how = getattr(self, "how", "")
        if how: bits.append(how)
        try:
            import speed; bits.append(speed.why())
        except Exception as _failed: logs.failed("jobs.Job.progress_text", _failed)
        return " · ".join(bits)

    def check(self):
        if self.cancelled: raise Cancelled()

    def describe(self):
        if self.status == "running": return f"#{self.id} {self.title}: {self.progress_text()}"
        if self.status == "done": return f"#{self.id} {self.title}: done. {self.message}"
        if self.status == "failed": return f"#{self.id} {self.title}: didn't work. {self.message}"
        return f"#{self.id} {self.title}: {self.status}"

_running = threading.Semaphore(0)
_limit, _gate = [0], threading.Lock()

def _allow():
    """how many jobs may run at once (Settings > Speed): grows or shrinks the gate as the setting changes"""
    try:
        import speed; want = speed.parallel_jobs()
    except Exception as _failed: logs.failed("jobs._allow", _failed); want = 1
    with _gate:
      while _limit[0] < want: _running.release(); _limit[0] += 1
      while _limit[0] > want and _running.acquire(blocking=False): _limit[0] -= 1

def _worker():
    while True:
        job = _q.get()
        _allow(); _running.acquire()
        try: _run(job)
        finally: _running.release()

def _run(job):
    if job.cancelled: job.status = "cancelled"; job.done.set(); return
    job.status, job.started = "running", time.time()
    log.info("job %d started: %s", job.id, job.title)
    try:
        job.result = job.work(job); job.status = "done"
    except Cancelled as _caught:
        logs.failed("jobs._run: job.result = job.work(job)", _caught)
        job.status, job.message = "cancelled", "Stopped."
    except Exception as e:
        job.status, job.message = "failed", str(e)[:600]
        log.error("job %d failed:\n%s", job.id, traceback.format_exc())
    job.ended, job.proc = time.time(), None
    # WARNING: the app is closing: the job is not reported to the listeners as ended
    if _stopping: return
    log.info("job %d %s in %.1fs: %s", job.id, job.status, job.ended - job.started, job.message[:200])
    job.done.set()
    for fn in list(listeners):
        try: fn(job)
        except Exception: log.exception("job listener failed")

for _n in range(2): job_manager.thread(f"jobs{_n}", _worker, lane="organizer", loop=True).start()

def submit(title, work, kind="convert", now=False):
    """now: starts at once, never waiting behind a running conversion (moving and renaming files takes seconds)"""
    job = Job(title, work, kind)
    if now:
        with _lock: _all.append(job); del _all[:-50]
        job_manager.thread("now", _run, args=(job,), lane="organizer", loop=True).start()
        return job
    with _lock: _all.append(job); del _all[:-50]
    _q.put(job); return job

_stopping = False

def shutdown():
    """the app is closing: stop the helpers (FFmpeg)"""
    global _stopping
    _stopping = True
    with _lock: live = [j for j in _all if j.status in ("waiting", "running")]
    for j in live:
        if j.proc:
            try: j.proc.kill()
            except Exception as _failed: logs.failed("jobs.shutdown", _failed)
    if live: log.info("closing with %d job(s) unfinished", len(live))

import atexit; atexit.register(shutdown)

def wait(job, seconds): job.done.wait(seconds); return job.done.is_set()

def recent(n=10):
    with _lock: return list(reversed(_all))[:n]

def get(job_id):
    with _lock: return next((j for j in _all if j.id == int(job_id)), None)

def cancel(job_id):
    j = get(job_id)
    if not j or j.status in ("done", "failed", "cancelled"): return None
    j.cancelled = True
    if j.proc:
        try: j.proc.kill()
        except Exception as _failed: logs.failed("jobs.cancel", _failed)
    return j

def busy(): return any(j.status in ("waiting", "running") for j in recent(50))


def wait_until_idle():
    """waits until no job is waiting or running, woken by each job's own end (job.done), not a look on a timer"""
    # WARNING: owner 2026-12-27 ("i want to get ride of any constant check we can in place of stuff that lets it know when instead"): the Organizer window waited for its work by looking every WORK_WAIT_LOOK_S.
    while True:
        left = [j for j in recent(50) if j.status in ("waiting", "running")]
        if not left:
            return
        left[0].done.wait()

# WARNING: owner 2026-12-25 ("its also missing its tiny bit to show its working"): the Organize page's SCAN and file reading and the Scrapers' runs are not jobs, so the tray was never told of them; each says here when it starts and ends.
_side_work = set()

def note_side_work(name, on):
    """the Organizer's work that is not a job (a SCAN, the reading of the files' length and resolution, a Scrapers run) starting (on) or ending"""
    with _lock:
        if on: _side_work.add(str(name))
        else: _side_work.discard(str(name))

def side_work():
    """True while any of the Organizer's work that is not a job runs"""
    with _lock: return bool(_side_work)

def overall_progress():
    """how much of the work in hand is done, 0 to 1 (the jobs waiting or running, each counted by its percent), None when nothing is in hand; the tray's Media Organizer label lights that far"""
    active = [j for j in recent(50) if j.status in ("waiting", "running")]
    if not active: return None
    return sum(max(0.0, min(100.0, float(j.percent or 0))) for j in active) / (100.0 * len(active))
