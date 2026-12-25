import logging, os, subprocess, sys, time
import pytest
import speed


@pytest.fixture
def fresh(monkeypatch):
    # every test starts from a throttle letting the conversions run all of each second
    state = {"duty": 1.0, "paused": None, "heat": None, "heat_at": 0.0, "logged_duty": 1.0, "logged_at": 0.0,
             "reported_at": 0.0, "held_total": 0.0, "no_heat_said": False}
    monkeypatch.setattr(speed, "_throttle", state)
    monkeypatch.setattr(speed, "_tracked", [])
    monkeypatch.setattr(speed, "_dests", {})
    monkeypatch.setitem(speed._auto, "watching", False)
    yield state
    speed.let_all_go()


def test_heat_over_its_mark_slows_the_conversions_and_room_speeds_them_up(fresh):
    # owner 2026-12-11 (send_logs8: 94 C at about 60% load): "THROTTLING THE SCAN DOWN TO WHAT THE COMPUTER CAN ACTUALLY HANDLE"
    st = fresh
    speed.throttle_step(st, 84.0, 0.5, 0.8, 50.0, 100.0)
    assert st["duty"] < 1.0 and st["paused"] is None, "over the heat mark: less of each second, never stopped"
    slow = st["duty"]
    st2 = dict(st, duty=1.0)
    speed.throttle_step(st2, 89.0, 0.5, 0.8, 50.0, 100.0)
    assert st2["duty"] < slow, "far over the mark falls faster"
    for _ in range(40):
        speed.throttle_step(st, 88.0, 0.5, 0.8, 50.0, 100.0)
    assert st["duty"] == speed.DUTY_MIN, "it never goes below its least share while not paused"
    for _ in range(40):
        speed.throttle_step(st, 70.0, 0.4, 0.8, 50.0, 100.0)
    # owner 2026-12-19: "dont go back up as high as they were": it climbs back only to where the heat left it
    assert st["duty"] == st["ceiling"] and st["ceiling"] < 1.0, "cool and quiet again: back up to the highest share the heat left it"


def test_the_whole_pcs_load_counts_its_own_conversions_too(fresh):
    # the old level counted only other programs, so FFmpeg alone could run the PC flat out
    st = fresh
    speed.throttle_step(st, None, 0.97, 0.8, 50.0, 100.0)
    assert st["duty"] < 1.0
    st["duty"] = 1.0
    speed.throttle_step(st, None, 0.65, 0.55, 50.0, 100.0)
    assert st["duty"] < 1.0, "the lower mark while someone watches"


def test_too_hot_pauses_them_until_it_has_cooled(fresh):
    # owner 2026-12-11: "EVEN STOPPING IT UNTIL IT HAS WHAT IT NEEDS TO CONTINUE"
    st = fresh
    # owner 2026-12-19: "neither overheat but neither stop": hot runs the least share of each second; only 95 C pauses them
    ev = speed.throttle_step(st, 91.0, 0.5, 0.8, 50.0, 100.0)
    assert st["paused"] is None and st["duty"] > 0.0, "91 C slows them, it does not stop them"
    for _ in range(12):
        speed.throttle_step(st, 91.0, 0.5, 0.8, 50.0, 100.0)
    assert st["duty"] == speed.DUTY_MIN
    ev = speed.throttle_step(st, 96.0, 0.5, 0.8, 50.0, 100.0)
    assert st["duty"] == 0.0 and st["paused"].startswith("heat") and ev[0][0] == "paused"
    assert speed.throttle_step(st, 90.0, 0.3, 0.8, 50.0, 100.0) == [] and st["duty"] == 0.0, "still too hot: still paused"
    ev = speed.throttle_step(st, 87.0, 0.3, 0.8, 50.0, 100.0)
    assert ev == [("resumed", "heat")] and st["paused"] is None and st["duty"] == speed.DUTY_MIN, "carries on gently"


def test_short_memory_or_a_full_drive_pauses_them_too(fresh):
    st = fresh
    speed.throttle_step(st, 60.0, 0.3, 0.8, 5.0, 100.0)
    assert st["paused"].startswith("memory")
    speed.throttle_step(st, 60.0, 0.3, 0.8, 10.0, 100.0)
    assert st["paused"].startswith("memory"), "carries on only once it has enough again"
    speed.throttle_step(st, 60.0, 0.3, 0.8, 20.0, 100.0)
    assert st["paused"] is None
    speed.throttle_step(st, 60.0, 0.3, 0.8, 50.0, 1.0)
    assert st["paused"].startswith("disk")
    speed.throttle_step(st, 60.0, 0.3, 0.8, 50.0, 5.0)
    assert st["paused"] is None


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="reads the process state from /proc")
def test_a_running_conversion_is_paused_and_let_go_without_being_stopped(fresh):
    # the conversion keeps every frame it made: it is paused, never killed and started over
    def state(pid):
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().split(")")[-1].split()[0]
    p = subprocess.Popen([sys.executable, "-c", "import time\nwhile True: time.sleep(0.01)"])
    try:
        speed.track(p, os.path.join(os.getcwd(), "out.mp4"))
        fresh["duty"] = 0.0
        speed._duty_loop(sleep=lambda s: None, rounds=1)
        time.sleep(0.1)
        assert state(p.pid) == "T", "paused"
        assert fresh["held_total"] == speed.DUTY_PERIOD_S, "the held time is kept off the no-progress clock"
        fresh["duty"] = 1.0
        speed._duty_loop(sleep=lambda s: None, rounds=1)
        time.sleep(0.1)
        assert state(p.pid) != "T" and p.poll() is None, "let go, still the same program"
        fresh["duty"] = 0.5
        speed._duty_loop(sleep=lambda s: None, rounds=1)
        assert fresh["held_total"] == pytest.approx(speed.DUTY_PERIOD_S * 1.5)
        speed.let_all_go()
        time.sleep(0.1)
        assert state(p.pid) != "T"
    finally:
        p.kill(); p.wait()


def test_the_no_progress_clock_leaves_out_the_paused_time(fresh):
    before = speed.run_clock()
    fresh["held_total"] += 100.0
    assert speed.run_clock() - before < -99.0
    src = open(os.path.join(os.path.dirname(speed.__file__), "..", "tools", "convert.py"), encoding="utf-8").read()
    assert "if speed.run_clock() - moved > STALL_SECONDS" in src and "speed.track(job.proc, dst)" in src


def test_every_change_is_written_to_the_log(fresh, caplog):
    # owner 2026-12-11: "add some logs in case it happens again we can track it"
    class P:
        pid = 4242
        def poll(self): return None
    speed._tracked.append(P())
    fresh["heat"], fresh["heat_at"] = 96.0, time.time()
    with caplog.at_level(logging.INFO, logger="retro_tv.organizer.speed"):
        speed.throttle_look(0.5, 50.0, now=1000.0)
        fresh["heat"], fresh["heat_at"] = 85.0, time.time()
        speed.throttle_look(0.5, 50.0, now=1010.0)
        fresh["heat"], fresh["heat_at"] = 70.0, time.time()
        speed.throttle_look(0.5, 50.0, now=1020.0)
        speed.throttle_look(0.5, 50.0, now=1100.0)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "[ORGANIZER THROTTLE] conversions paused (heat: the PC is at 96 C" in text
    assert "[ORGANIZER THROTTLE] conversions carry on (the heat is fine again), at 10% of the time to start" in text
    assert "[ORGANIZER THROTTLE] now: " in text and "heat 96 C (keep under 80 C)" in text
    speed._tracked.clear()


def test_no_more_films_start_while_they_are_held_back(fresh, monkeypatch):
    monkeypatch.setitem(speed._auto, "level", "full")
    assert speed.parallel_jobs() == 2
    fresh["duty"] = 0.5
    assert speed.parallel_jobs() == 1
    src = open(os.path.join(os.path.dirname(speed.__file__), "..", "tools", "lanes.py"), encoding="utf-8").read()
    assert "if speed.paused(): last_bad[0] = clock(); return 0" in src
    assert 'if lv != "full" or speed.duty() < 1.0: last_bad[0] = clock(); return 1' in src
    import performance_governor as G
    assert (G.ORGANIZER_HEAT_TARGET_C, G.ORGANIZER_HEAT_PAUSE_C, G.ORGANIZER_HEAT_RESUME_C) == (80.0, 95.0, 88.0)


def test_a_channel_change_pauses_the_conversions_and_the_lookups_wait(fresh, monkeypatch, caplog):
    # owner 2026-12-15: "organizing scans, scraper scans, conversion scans, all of them slowing for top priority, playback and channel changing"
    import inspect
    import performance_governor as G
    def state(pid):
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().split(")")[-1].split()[0]
    p = subprocess.Popen([sys.executable, "-c", "import time\nwhile True: time.sleep(0.01)"])
    try:
        speed.track(p, os.path.join(os.getcwd(), "out.mp4"))
        monkeypatch.setattr(G, "tune_in_progress", lambda: True)
        with caplog.at_level(logging.INFO, logger="retro_tv.organizer.speed"):
            speed._duty_loop(sleep=lambda s: None, rounds=1)
        time.sleep(0.1)
        assert state(p.pid) == "T", "paused while the channel change holds background work"
        assert fresh["held_total"] == speed.DUTY_PERIOD_S, "the paused time is kept off the no-progress clock"
        assert any("paused for a channel change" in r.getMessage() for r in caplog.records)
        monkeypatch.setattr(G, "tune_in_progress", lambda: False)
        speed._duty_loop(sleep=lambda s: None, rounds=1)
        time.sleep(0.1)
        assert state(p.pid) != "T" and p.poll() is None, "it carries on, the same program, never started over"
    finally:
        speed.let_all_go(); p.kill(); p.wait()
    from tools import scrapers, lookup
    import cover_art
    assert 'speed.wait_for_channel_changes("a scraper lookup")' in inspect.getsource(scrapers._get)
    assert 'speed.wait_for_channel_changes("an Organizer lookup")' in inspect.getsource(lookup._get)
    assert '_gov.wait_while_tuning(None, "a cover art download")' in inspect.getsource(cover_art._read_url)


def test_running_hot_backs_off_a_few_percent_under_the_share_that_heated_it_once_per_hot_time(fresh):
    # owner 2026-12-24: "the heat thing is a safety. oh look it got hot. back it down and not that it got hot so it dont happen again. not floor the scan. if it got hot and backed off, a few % should probably keep it from getting hot again"
    st = fresh
    st["duty"] = 0.6
    ev = speed.throttle_step(st, 84.0, 0.3, 0.8, 50.0, 100.0)
    assert ("backed off", "55%") in ev and st["ceiling"] == 0.55 and st["duty"] <= 0.55
    for n in range(20):
        assert not [e for e in speed.throttle_step(st, 84.0, 0.3, 0.8, 50.0, 100.0) if e[0] == "backed off"]
    assert st["ceiling"] == 0.55, "staying hot never lowers it again; the heat look itself slows the share"
    assert st["duty"] == speed.DUTY_MIN
    for n in range(60):
        speed.throttle_step(st, 60.0, 0.2, 0.8, 50.0, 100.0)
    assert st["duty"] == 0.55, "cool again, it climbs back to a few % under where the heat came"
    speed.throttle_step(st, 82.0, 0.3, 0.8, 50.0, 100.0)
    assert st["ceiling"] == 0.5, "a new hot time takes a few % more off the share that heated it"


def test_a_hot_time_ends_only_once_the_pc_is_cool_by_its_margin(fresh):
    st = fresh
    st["duty"] = 0.8
    speed.throttle_step(st, 84.0, 0.3, 0.8, 50.0, 100.0)
    assert st["ceiling"] == 0.75
    speed.throttle_step(st, 79.0, 0.3, 0.8, 50.0, 100.0)
    speed.throttle_step(st, 81.0, 0.3, 0.8, 50.0, 100.0)
    assert st["ceiling"] == 0.75, "back over the target without cooling by the margin is the same hot time"
    speed.throttle_step(st, speed.HEAT_TARGET_C - speed.HEAT_COOL_BELOW_C, 0.3, 0.8, 50.0, 100.0)
    assert st["hot"] is False


def test_a_share_the_load_cut_does_not_set_the_heat_ceiling(fresh):
    # owner 2026-12-19 (live test: the first hot minute held the whole run at 10% after the load had cut the share); owner 2026-12-24 "not floor the scan"
    st = fresh
    st["duty"] = 1.0
    speed.throttle_step(st, None, 0.97, 0.8, 50.0, 100.0)
    assert st["duty"] < 1.0
    for n in range(10):
        speed.throttle_step(st, None, 0.97, 0.8, 50.0, 100.0)
    assert st["duty"] == speed.DUTY_MIN
    speed.throttle_step(st, 92.0, 0.95, 0.8, 50.0, 100.0)
    assert st["ceiling"] == 0.95, "the cap comes off the most it ran since the PC was cool, not the share the load cut"
    for n in range(80):
        speed.throttle_step(st, 60.0, 0.2, 0.8, 50.0, 100.0)
    assert st["duty"] == 0.95, "once the PC is cool and free it climbs back to the cap"


def test_the_heat_cap_never_goes_under_the_lowest_share_and_is_logged_only_when_it_drops(fresh):
    st = fresh
    st["duty"] = speed.DUTY_MIN
    st["peak"] = speed.DUTY_MIN
    st["ceiling"] = speed.DUTY_MIN
    assert not [e for e in speed.throttle_step(st, 92.0, 0.9, 0.8, 50.0, 100.0) if e[0] == "backed off"]
    assert st["ceiling"] == speed.DUTY_MIN
