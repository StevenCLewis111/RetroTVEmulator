import json, os, sys, time


def test_someone_watching_slows_the_organizer_to_idle_priority(tmp_path, monkeypatch):
    # owner 2026-12-11: "is it the converter slowing down the server, bc it needs to prioritize playback and streaming"
    import speed, server_scanner
    monkeypatch.setenv("RTVE_PROJECT", str(tmp_path))
    assert speed.someone_watching() is False
    assert server_scanner.write_watching_state(str(tmp_path), True)
    assert speed.someone_watching() is True
    with open(os.path.join(tmp_path, "logs", "temp", "watching_now.json"), "w", encoding="utf-8") as fh:
        json.dump({"watching": True, "at": time.time() - 3600}, fh)
    assert speed.someone_watching() is False, "an old word is no word"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(speed._auto, "watching", True)
    assert speed.process_flags() == 0x00000040
    monkeypatch.setitem(speed._auto, "watching", False)
    monkeypatch.setitem(speed._auto, "guard", True)
    assert speed.process_flags() == 0x00004000
    src = open(speed.__file__, encoding="utf-8").read()
    assert 'if watching: want, reason = "gentle", "a Retro TV channel or game is on a screen"' in src
    # owner 2026-12-20: "on screen stuff has priority. it should never stutter if it can be helped": the program's channel or game on this PC counts as watching
    assert 'watching = someone_watching() or bool((state or {}).get("on_screen"))' in src


def test_the_work_in_hand_is_told_as_one_share_done(monkeypatch):
    # owner 2026-12-11: "i want media organizer to be a load bar for what was closed to work in the background in the media organizer"
    import jobs
    a, b, c = jobs.Job("a", None), jobs.Job("b", None), jobs.Job("c", None)
    a.status, a.percent = "running", 50.0
    b.status, b.percent = "waiting", 0.0
    c.status, c.percent = "done", 100.0
    monkeypatch.setattr(jobs, "recent", lambda n=50: [a, b, c])
    assert jobs.overall_progress() == 0.25
    monkeypatch.setattr(jobs, "recent", lambda n=50: [c])
    assert jobs.overall_progress() is None
