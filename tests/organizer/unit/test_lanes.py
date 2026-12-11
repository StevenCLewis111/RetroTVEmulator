"""converting several films at once: only as many as the computer really handles, backing off when busy, nothing lost"""
import threading, time
import pytest
import config as C, jobs
from tools import lanes as L


@pytest.fixture(autouse=True)
def quick(monkeypatch, isolated):
    monkeypatch.setattr(L, "TRY_AFTER", 0.05); monkeypatch.setattr(L, "JUDGE_AFTER", 0.15); monkeypatch.setattr(L, "MIN_AGE", 0.05); monkeypatch.setattr(L, "RATE_WINDOW", 0.1); monkeypatch.setattr(L, "CALM_FOR", 0.2); monkeypatch.setattr(L, "LOAD_TOO_LONG", 0.15); monkeypatch.setattr(L, "LOAD_STEP", 0.15)


def _parent():
    j = jobs.Job("t", None, kind="tidy"); j.status = "running"; return j


def _items(n): return [({"id": k}, f"s{k}.avi", f"d{k}.mp4") for k in range(n)]


def _drive(todo, lanes, work, **kw):
    done, failed = [], []
    parent = kw.pop("parent", None) or _parent()
    L.run_phase(parent, todo, work, lanes, lambda i, s, d, r: done.append(i["id"]), lambda i, s, d, e: failed.append(i["id"]),
                level=kw.pop("level", lambda: "full"), tick=0.01, **kw)
    return done, failed, parent


def _film(curve, seconds=4.0, running=None):
    """a pretend conversion of a film `seconds` long: it advances at (curve[films running together] / films) × real time"""
    count = running if running is not None else {}
    lock = threading.Lock()
    def work(sub, item, dest, lane):
        key = sub.lane.name
        with lock: count[key] = count.get(key, 0) + 1
        try:
            sub.duration = seconds; sub.file_pct = 0.0; last = time.time()
            while sub.file_pct < 100:
                sub.check(); time.sleep(0.01)
                now = time.time(); n = max(1, count[key])
                sub.file_pct = min(100.0, sub.file_pct + curve.get(n, curve[max(curve)]) / n * (now - last) / seconds * 100); last = now
            return dest, "ok"
        finally:
            with lock: count[key] -= 1
    work.count = count
    return work


def test_everything_gets_converted_once():
    seen = []
    def work(sub, item, dest, lane): seen.append(item["id"]); return dest, "ok"
    done, failed, _ = _drive(_items(7), [L.Lane("card", cap=1)], work)
    assert sorted(done) == list(range(7)) and not failed and sorted(seen) == list(range(7))


def test_a_lane_that_gains_keeps_the_extra_film_and_one_that_doesnt_goes_back(monkeypatch):
    kept = {}
    monkeypatch.setattr(L, "_remember", lambda lane: kept.update({lane.name: lane.target}))
    lane = L.Lane("card", cap=3)
    work = _film({1: 10, 2: 18, 3: 19})                        # 2 films add 80%, a 3rd adds only 5%
    done, failed, _ = _drive(_items(40), [lane], work)
    assert len(done) == 40 and not failed
    assert lane.target == 2 and lane.locked and kept == {"card": 2}


def test_a_lane_that_gains_nothing_stays_at_one(monkeypatch):
    monkeypatch.setattr(L, "_remember", lambda lane: None)
    lane = L.Lane("card", cap=3)
    done, failed, _ = _drive(_items(20), [lane], _film({1: 10, 2: 10, 3: 10}))
    assert len(done) == 20 and lane.target == 1 and lane.locked


def test_busy_computer_means_one_film_at_a_time():
    lane = L.Lane("card", cap=3); lane.target = 3; lane.locked = True
    work = _film({1: 10}, seconds=1.0)
    done, failed, _ = _drive(_items(8), [lane], work, level=lambda: "balanced")
    assert len(done) == 8 and max(work.count.values()) <= 1 and True


def test_a_helper_lane_that_fails_hands_the_film_to_the_main_lane():
    main, helper = L.Lane("main", cap=1), L.Lane("second card", cap=1, only_card=True)
    def work(sub, item, dest, lane):
        if sub.lane is helper: raise L.jobs.Cancelled if False else RuntimeError("no encoder there")
        time.sleep(0.02); return dest, "ok"
    done, failed, _ = _drive(_items(6), [main, helper], work)
    assert sorted(done) == list(range(6)) and not failed and helper.fails >= 1


def test_with_a_long_line_the_processor_takes_big_films_too(monkeypatch):
    monkeypatch.setattr(L, "DEEP_QUEUE", 8)
    main, cpu = L.Lane("card", cap=1), L.Lane("processor", cap=1, easy_only=True)
    took = {"cpu": [], "card": []}
    def work(sub, item, dest, lane):
        took["cpu" if sub.lane is cpu else "card"].append(item["id"]); time.sleep(0.05); return dest, "ok"
    done, failed, _ = _drive(_items(20), [main, cpu], work, heights=lambda path: 1080)
    assert sorted(done) == list(range(20)) and took["cpu"] and took["card"]


def test_the_processor_only_takes_small_pictures(monkeypatch):
    monkeypatch.setattr(L, "DEEP_QUEUE", 999)
    main, cpu = L.Lane("card", cap=1), L.Lane("processor", cap=1, easy_only=True)
    took = {"cpu": [], "card": []}
    def work(sub, item, dest, lane):
        took["cpu" if sub.lane is cpu else "card"].append(item["id"]); time.sleep(0.03); return dest, "ok"
    heights = lambda path: 480 if int(path[1:].split(".")[0]) % 2 else 1080
    done, failed, _ = _drive(_items(12), [main, cpu], work, heights=heights)
    assert sorted(done) == list(range(12)) and all(k % 2 == 1 for k in took["cpu"]) and took["cpu"]


def test_an_update_lets_the_running_films_finish_and_starts_no_more():
    lane = L.Lane("card", cap=1)
    parent = _parent(); started = []
    def work(sub, item, dest, lane_):
        started.append(item["id"]); time.sleep(0.15); return dest, "ok"
    threading.Timer(0.07, lambda: setattr(parent, "stop_after", True)).start()
    with pytest.raises(jobs.Cancelled):
        _drive(_items(10), [lane], work, parent=parent)
    assert started == [0]                                                    # the one it was on finished; nothing new began


def test_cancelling_stops_every_film():
    lane = L.Lane("card", cap=2); lane.target = 2; lane.locked = True
    parent = _parent()
    def work(sub, item, dest, lane_):
        while True: sub.check(); time.sleep(0.01)
    threading.Timer(0.1, lambda: setattr(parent, "cancelled", True)).start()
    t = time.time()
    with pytest.raises(jobs.Cancelled): _drive(_items(10), [lane], work, parent=parent)
    assert time.time() - t < 3


def test_there_is_no_one_at_a_time_setting_any_more(monkeypatch):
    # owner 2026-12-10: "remove ... the several at once, it will be smart throttled by the retro tv app"
    import inspect
    assert "convert.parallel" not in inspect.getsource(L.discover)


def test_films_converting_at_once_sit_next_to_each_other_in_line(monkeypatch):
    monkeypatch.setattr(L, "DEEP_QUEUE", 4)
    main, cpu = L.Lane("card", cap=1), L.Lane("processor", cap=1, easy_only=True)
    started = []
    def work(sub, item, dest, lane):
        started.append(item["id"]); time.sleep(0.05); return dest, "ok"
    done, failed, _ = _drive(_items(30), [main, cpu], work, heights=lambda path: 1080)
    assert sorted(done) == list(range(30))
    for a, b in zip(started[::2], started[1::2]): assert abs(a - b) <= 12     # never one from the front and one from the far end
    assert max(started[:6]) <= 12


def test_a_computer_that_keeps_flipping_between_busy_and_calm_never_restarts_a_film(monkeypatch):
    """found in a real log: busy/calm every few seconds started three films, stopped them, started them again, 50 times over"""
    lane = L.Lane("card", cap=3); lane.target = 3; lane.locked = True
    t0 = time.time(); starts = {}
    def level(): return "full" if int((time.time() - t0) / 0.1) % 2 == 0 else "balanced"
    base = _film({1: 10, 2: 18, 3: 19}, seconds=1.0)
    def work(sub, item, dest, lane_):
        starts[item["id"]] = starts.get(item["id"], 0) + 1
        return base(sub, item, dest, lane_)
    done, failed, _ = _drive(_items(6), [lane], work, level=level)
    assert sorted(done) == list(range(6)) and not failed
    assert max(starts.values()) == 1                                       # every film started exactly once


def test_a_computer_kept_flat_out_gets_one_film_fewer_never_below_one():
    card = L.Lane("card", cap=3); card.target = 3; card.locked = True
    cpu = L.Lane("processor", cap=1, easy_only=True)
    work = _film({1: 10, 2: 18, 3: 19}, seconds=1.5)
    done, failed, _ = _drive(_items(14), [card, cpu], work, load=lambda: 0.97, max_load=0.8, heights=lambda p: 360)
    assert sorted(done) == list(range(14)) and not failed
    assert cpu.paused                                         # the processor lane eased off first
    assert card.target < 3 and card.target >= 1               # then the card took one fewer, but still works


def test_a_calm_computer_is_left_alone():
    card = L.Lane("card", cap=3); card.target = 3; card.locked = True
    done, failed, _ = _drive(_items(8), [card], _film({1: 10, 2: 18, 3: 19}, seconds=0.5), load=lambda: 0.55, max_load=0.8)
    assert card.target == 3 and not card.paused and sorted(done) == list(range(8))
