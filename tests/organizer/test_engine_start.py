"""The Organizer's start deletes the old AI chat's restart list (owner 2026-12-24)."""
import os


def test_the_old_restart_list_is_deleted_once_and_a_missing_one_is_fine(tmp_path, caplog):
    import engine
    old = tmp_path / "pending_jobs.json"
    old.write_text("[]")
    with caplog.at_level("INFO"):
        engine._remove_old_restart_list(str(old))
    assert not old.exists()
    assert any("deleted the old restart list" in r.getMessage() for r in caplog.records)
    engine._remove_old_restart_list(str(old))


def test_the_start_calls_it_on_the_organizers_logs_folder():
    import inspect
    import engine
    assert '_remove_old_restart_list(C.path("logs", "pending_jobs.json"))' in inspect.getsource(engine.start)
