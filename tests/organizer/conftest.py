"""Shared test set-up: the project's folders on the path, and settings/history kept in a temporary folder."""
import os, sys, tempfile, pytest

# the Organizer's own folder (settings, logs) for the tests: never the program's, never beside its code
os.environ["RTVE_ORGANIZER_HOME"] = tempfile.mkdtemp(prefix="organizer_tests_")

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "organizer")
for sub in ("", "core"):
    p = os.path.join(ROOT, sub)
    if p not in sys.path: sys.path.insert(0, p)

# the Retro TV Emulator's own scripts the Organizer shares (project_move, media_library, server_service), after its own
APP_ROOT = os.path.dirname(os.path.dirname(ROOT))
for sub in ("server", "updater", "modules", "GPU", "pipeline", "profile", "media"):
    p = os.path.join(APP_ROOT, "scripts", sub)
    if p not in sys.path: sys.path.append(p)
p = os.path.join(APP_ROOT, "tests")
if p not in sys.path: sys.path.append(p)

import config as C

@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(C, "ENV_FILE", str(tmp_path / ".env"))
    C.load()
    home = tmp_path / "home"; (home / "Documents").mkdir(parents=True); (home / "Downloads").mkdir()
    C.set("tools.allowed_folders", [str(home / "Documents"), str(home / "Downloads")]); C.set("tools.access", "listed")   # tests stay inside their own folders
    C.set("media.number_series", True); C.set("media.group_series", True); C.set("media.rename", True)   # the opt-in features the old tests cover (off for real: tests/unit/test_hands_off.py)
    from tools import organize                                    # the move history (for Undo) too
    monkeypatch.setattr(organize, "_log_path", lambda: str(tmp_path / "moves.jsonl"))
    from tools import media                                       # looked-up titles too (never the app's own logs folder)
    monkeypatch.setattr(media, "_cache_path", lambda: str(tmp_path / "media_cache.json")); media._cache = None
    from tools import title_index                                 # the list of every movie and show (none in tests unless made)
    monkeypatch.setattr(title_index, "_path", lambda: str(tmp_path / "titles.db"))
    from tools import name_tags                                   # uploader names it learned (kept in each test's own settings)
    name_tags._learned = None
    import jobs                                                   # unfinished conversions are written down here, not in the app
    monkeypatch.setattr(jobs, "_pending_path", lambda: str(tmp_path / "pending_jobs.json"))
    from tools import tidy as _tidy                                # a Start that was cut off is written down here, not in the app's folder
    monkeypatch.setattr(_tidy, "pending_path", lambda: str(tmp_path / "organize_pending.json"))
    monkeypatch.setattr(_tidy, "draft_path", lambda: str(tmp_path / "organize_draft.json"))
    try:
        import rom_database                                       # Libretro's game database is never read off the internet in tests (owner 2026-12-19)
    except ImportError:
        rom_database = None
    if rom_database is not None:
        def _no_download(url, timeout):
            raise OSError("no downloads in tests")
        monkeypatch.setattr(rom_database, "_read_url", _no_download); rom_database.forget()
    yield home
    from tools import title_facts                                  # the facts worker a test started ends inside that test's own folders
    worker = title_facts._later["thread"]
    if worker is not None:
        worker.join(60)
    media._cache = None
