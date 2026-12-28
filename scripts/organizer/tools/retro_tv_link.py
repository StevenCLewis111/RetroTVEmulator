"""
retro_tv_link.py: when the Organizer renames, moves or converts a file, the Retro TV Emulator is told where it went, so its
channels, schedules and HUB keep playing it without being set up again.

The emulator saves file paths in (see its scripts/profile/project_move.py, which does the same when its own folder moves):
    <project>/retro_config.json                         the Regular profile's channels and their file lists
    <project>/assets/data/*.json                          saved positions and the guide
    <project>/assets/data/.json/**                        every server profile (server/<name>/retro.config.json) and user channel file
    <project>/assets/data/media_library/library.sqlite3   (file facts, the HUB's played record and planned rows)
    (an installed build has assets/ inside _internal/)
Every saved path that starts with a moved file or folder is rewritten to its new place by the emulator's own
project_move.py (either slash, any case; a lower-case HUB key stays lower-case), holding its lock (logs/project_move.lock).

The HUB knows a file by its content key (media_library.compute_identity_key, the emulator's own) and remembers, per path,
the size and time it had (path_keys). A moved file keeps its bytes, so its scan results come with the path. A converted
file is new bytes: its key is worked out the HUB's own way, and the old file's scan results (length, loudness, your own
volume and audio track choices, saved captions, for the Regular and every server profile) are put under it, with its new
size and picture size. Only what really changed (the picture box, the header facts) is left for the emulator to scan again.

While the emulator is open (its running marker, server_service._app_is_open):
    1. the saved paths are rewritten at once, as above
    2. the moves are written to the emulator's inbox, assets/data/organizer_moves.json  {"moves": [[old, new], ...], "written": t}
       (tell_open_emulator) and kept in logs/retro_tv_pending.json
    3. the emulator reads the inbox, switches the channels it has loaded to the new places (so it never saves the old places
       back) and lists the old places it let go of in assets/data/organizer_moves_done.json  {"released": [old, ...]}
    4. when the emulator is closed, the pending moves are made again and every old file still waiting goes to the
       delete folder (checked every minute)
"""
import sys
import os, json, time, sqlite3, threading
# WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): background threads are made by job_manager (named, in a lane, off the playback processors).
import job_manager
import config as C, logs

log = logs.get(__name__)
_PATH_ENDS = ("\\", "/", ":")

def _wait_s(name, fallback):
    """Seconds of a wait or time limit named in performance_governor.py (WAIT_*; a name ending _MS is milliseconds, for pygame.time.wait); the number written at the call when that module is not loaded."""
    # WARNING: owner 2026-12-27 ("update the performance governor to hold the stuff it was suppose to"): every fixed wait and time limit lives in performance_governor.py; the number at each call is its fallback and must match.
    _wait_gov = sys.modules.get("performance_governor")
    return getattr(_wait_gov, name, fallback) if _wait_gov is not None else fallback


def project():
    # WARNING: owner 2026-12-10: "remove the retro tv folder spot bc its linked to the project now": the program's folder is the one the tray named (RTVE_PROJECT); the saved one only when there is none.
    p = (os.environ.get("RTVE_PROJECT", "") or C.get("retro_tv.project") or "").strip().strip('"')
    return p if p and os.path.isdir(p) else ""

def _pending_path(): return C.path("logs", "retro_tv_pending.json")
def _held_path(): return C.path("logs", "retro_tv_old_files.json")

def live():
    """never copy instead of move (a copy fills the drive): files are always renamed or moved in place. Kept for old callers."""
    return False

# WARNING: ---------------------------------------------------------------- the emulator's own path rules
# WARNING: owner 2026-12-09 (R27): the Organizer is part of the Retro TV Emulator now, so it rewrites the emulator's saved paths
# WARNING: with the emulator's own module (scripts/profile/project_move.py), the same code that follows a moved project folder.
import project_move

Moves = project_move.MoveIndex

def rebase_text(text, moves):
    return project_move.rebase_text(text, moves if isinstance(moves, Moves) else Moves(moves))

def rebase_tree(value, moves):
    return project_move.rebase_tree(value, moves if isinstance(moves, Moves) else Moves(moves))

def _key(p): return str(p).replace("/", "\\").rstrip("\\").lower()

def joined(moves):
    """the moves with each chain joined: a file renamed in one run (A -> B) and moved in a later one (B -> C) goes A -> C in one
    pass, as a saved path is looked up once; a move undone later (A -> B, then B -> A) ends where it began"""
    nxt = {_key(a): b for a, b in moves}
    out = []
    for a, b in moves:
        seen = {_key(a)}
        while _key(b) in nxt and _key(b) not in seen:
            seen.add(_key(b))
            b = nxt[_key(b)]
        if _key(a) != _key(b):
            out.append((a, b))
    return out

def ordered(moves):
    """longest first, so a file's own move wins over its folder's; chains joined first (joined)"""
    pairs = [(os.path.normpath(str(a)), os.path.normpath(str(b))) for a, b in moves if a and b]
    return project_move.ordered_moves(joined(pairs))

def _main_dir(base):
    import media
    return media.main_dir_for_base(base)

def saved_captions_folder(base):
    """the emulator's saved captions folder (assets/data/saved captions)"""
    import media, saved_captions
    return os.path.join(_main_dir(base), media.SCAN_DATA_FOLDER_NAME, saved_captions.FOLDER_NAME)

def saved_files(base):
    """(json files, library files) of the emulator at base"""
    return project_move._saved_files(base)

# WARNING: ---------------------------------------------------------------- the HUB: a converted file takes over its original's scan results
def identity_key(path):
    """the HUB's content key for a file: the emulator's own media_library.compute_identity_key"""
    import media_library
    return media_library.compute_identity_key(path, growing_check_delay=0)

def _hub_path(p): return os.path.normpath(os.path.abspath(p)).lower()

# WARNING: what a new copy can't keep from its original: facts about the old bytes, found again by the emulator
_RESCAN = ("picture_box", "picture_box_detector_version", "header_probed_at", "unplayable_strikes", "unplayable_reason",
           "confirmed_unplayable", "share_index_kept", "share_index_at", "remux_file", "remux_size", "remux_version", "remux_reason")

def carry_hub(lib, moves, captions_folder=None):
    """after the paths moved: every moved file whose bytes changed (a conversion) gets its own HUB key, carrying the old
    file's scan results and your own choices across, and its own copy of the old file's saved captions (captions_folder:
    the emulator's saved captions folder). Returns how many files were carried."""
    n = 0
    conn = sqlite3.connect(lib, timeout=_wait_s("WAIT_ORGANIZER_RETRO_TV_LINK_CARRY_HUB_TIMEOUT", 30))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(library)")]
        if not cols or not [r for r in conn.execute("SELECT name FROM sqlite_master WHERE name='path_keys'")]: return 0
        with conn:
            for _old, new in moves:
                if not os.path.isfile(new): continue
                key_path = _hub_path(new)
                row = conn.execute("SELECT size, mtime, content_key FROM path_keys WHERE norm_path=?", (key_path,)).fetchone()
                if not row: continue
                st = os.stat(new)
                # WARNING: same bytes: nothing to do
                if row[0] == st.st_size and abs(float(row[1]) - st.st_mtime) <= 2: continue
                old_key, new_key = row[2], identity_key(new)
                if new_key != old_key and not conn.execute("SELECT 1 FROM library WHERE content_key=?", (new_key,)).fetchone():
                    src = conn.execute("SELECT * FROM library WHERE content_key=?", (old_key,)).fetchone()
                    if src:
                        rec = dict(zip(cols, src)); rec["content_key"] = new_key; rec["size"] = st.st_size
                        rec["updated_at"] = time.time()
                        for c in _RESCAN:
                            if c in rec: rec[c] = None
                        try:
                            from tools import convert as V
                            i = V.probe(new)
                            if i.get("height") and "height" in rec: rec["width"], rec["height"] = i.get("width"), i["height"]
                        except Exception as _failed: logs.failed("retro_tv_link.carry_hub", _failed)
                        conn.execute('INSERT INTO library (%s) VALUES (%s)' % (", ".join('"%s"' % c for c in rec), ", ".join("?" * len(rec))), list(rec.values()))
                    # WARNING: owner 2026-12-24 ("that new mp4 needs access to the captions. the old file is gone at this point"): saved captions are named by the content key, so the new key gets its own copy
                    if new_key != old_key and captions_folder and "saved_captions_file" in cols:
                        import media_library
                        _caps = media_library._carry_saved_captions(old_key, new_key, in_folder=captions_folder)
                        if _caps:
                            conn.execute("UPDATE library SET saved_captions_file=? WHERE content_key=?", (_caps, new_key))
                    # WARNING: server profiles' own volume choices
                    for t in ("context_gain", "context_off_gain"):
                        if conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone():
                            tc = [r[1] for r in conn.execute('PRAGMA table_info("%s")' % t)]
                            for r in conn.execute('SELECT * FROM "%s" WHERE content_key=?' % t, (old_key,)).fetchall():
                                d = dict(zip(tc, r)); d["content_key"] = new_key
                                conn.execute('INSERT OR IGNORE INTO "%s" (%s) VALUES (%s)' % (t, ", ".join('"%s"' % c for c in d), ", ".join("?" * len(d))), list(d.values()))
                conn.execute("UPDATE path_keys SET size=?, mtime=?, content_key=?, updated_at=? WHERE norm_path=?",
                             (st.st_size, st.st_mtime, new_key, time.time(), key_path))
                n += 1
    except sqlite3.Error as e: log.warning("HUB keys in %s: %s", lib, e)
    finally: conn.close()
    return n

# WARNING: ---------------------------------------------------------------- the HUB: what a Scan read about a file, kept for the program
# WARNING: owner 2026-12-11: "just add in what we learn the hub already is looking for and save it where it is needed so we dont have to do it again later": a Scan's file reads go into the HUB's own columns (length, size, picture size and shape, audio and caption tracks), and a file the HUB already read is not read again.
_hub_lock, _hub_open = __import__("threading").Lock(), {}

def hub_db(base=None):
    """the HUB's file of the linked program ('' when no program is linked)"""
    base = base or project()
    if not base: return ""
    import media_library
    return media_library.default_db_path(lambda: _main_dir(base))

def _hub():
    """the HUB, opened once for this Organizer (None when there is none)"""
    db = hub_db()
    if not db: return None
    with _hub_lock:
        if db not in _hub_open:
            try:
                import media_library
                _hub_open[db] = media_library.MediaLibrary(db)
            except Exception as e:
                log.warning("the HUB (%s) could not be opened: %s", db, e); _hub_open[db] = None
        return _hub_open[db]

def hub_known(path):
    """what the HUB already read of this file, while its size and time still match: {duration, width, height}, or None"""
    lib = _hub()
    if lib is None: return None
    try:
        st = os.stat(path)
        key = lib.lookup_path_key(_hub_path(path), st.st_size, st.st_mtime)
        e = lib.get_entry(key) if key else None
    except Exception as e2:
        log.debug("HUB look for %s: %s", path, e2); return None
    if not e or not e.get("header_probed_at"): return None
    return {"duration": e.get("duration") or 0.0, "width": e.get("width") or 0, "height": e.get("height") or 0, "from_hub": True}

def save_scan_facts(facts):
    """facts: {path: the HUB's own reading of its header (media_library.parse_header)}. Each file gets its HUB key (the
    program's own way) and the HUB's header columns, unless the HUB read it already. Returns how many were saved."""
    lib = _hub()
    if lib is None or not facts: return 0
    import media_library
    started, saved = time.time(), 0
    for path, result in facts.items():
        try:
            if not result or not result.ok: continue
            st = os.stat(path)
            norm = _hub_path(path)
            key = lib.lookup_path_key(norm, st.st_size, st.st_mtime)
            if not key:
                key = identity_key(path)
                if not key: continue
                lib.store_path_key(norm, st.st_size, st.st_mtime, key)
            known = lib.get_entry(key)
            # WARNING: the program read it already
            if known and known.get("header_probed_at"): continue
            lib.upsert_fields(key, size=st.st_size, **media_library.header_fields(path, result))
            saved += 1
        except Exception as e: log.warning("HUB save for %s: %s", path, e)
    log.info("Scan: %d of %d videos' lengths and sizes saved to the HUB (%.0f s)", saved, len(facts), time.time() - started)
    return saved

def _hub_key(lib, path):
    """the HUB's content key for a file, keyed the program's own way when it has none yet; None when the file can't be read"""
    st = os.stat(path)
    norm = _hub_path(path)
    key = lib.lookup_path_key(norm, st.st_size, st.st_mtime)
    if not key:
        key = identity_key(path)
        if key: lib.store_path_key(norm, st.st_size, st.st_mtime, key)
    return key

def title_facts_kept(path):
    """True when the HUB already links this video to its show's or movie's facts (title_facts.py)"""
    lib = _hub()
    if lib is None: return False
    try: return lib.title_facts_for_path(_hub_path(path)) is not None
    except Exception as e: log.debug("HUB title facts for %s: %s", path, e); return False

def save_title_facts(path, key, facts):
    """keeps a show's or movie's facts in the HUB (hub_title_facts) and links the video's row to them with its rating and audience; True when saved"""
    lib = _hub()
    if lib is None or not key or not facts: return False
    content_key = _hub_key(lib, path)
    if not content_key: return False
    lib.store_title_facts(key, facts["kind"], facts["name"], facts["audience"], content_rating=facts.get("rating"),
                          genres=facts.get("genres"), names=facts.get("names"), source=facts.get("source"))
    lib.upsert_fields(content_key, size=os.path.getsize(path), title_key=key, content_rating=facts.get("rating"), audience=facts["audience"])
    return True

# WARNING: ---------------------------------------------------------------- is it running?
def running():
    """the emulator is open: its running marker and process number (the tray's own check, server_service._app_is_open); the
    Organizer runs as the same exe, so a look at the process list would always find it"""
    base = project()
    if not base: return False
    import server_service
    return server_service._app_is_open(base)

# WARNING: ---------------------------------------------------------------- the job
def _load_pending():
    try:
        with open(_pending_path(), encoding="utf-8") as f: return json.load(f)
    except (OSError, ValueError) as _caught:
        logs.failed("retro_tv_link._load_pending: with open(_pending_path(), encoding='utf-8') as f:", _caught)
        return []

def _save_pending(moves):
    os.makedirs(os.path.dirname(_pending_path()), exist_ok=True)
    with open(_pending_path(), "w", encoding="utf-8") as f: json.dump(moves, f)

def apply(moves, base=None):
    """rewrite the emulator's saved paths now: how many paths changed (None if its lock couldn't be had)"""
    base = base or project()
    mv = ordered([m[:2] for m in moves if len(m) < 3 or m[2] != "copy"])
    # WARNING: an extra copy that went to the delete folder:
    cp = ordered([m[:2] for m in moves if len(m) > 2 and m[2] == "copy"])
    # WARNING: its channels and schedule play the kept copy
    if not base or not (mv or cp): return 0
    lk = project_move.take_lock(base)
    if lk is None: return None
    try:
        _js, libs = saved_files(base)
        fast = Moves(mv)
        n = 0
        # WARNING: first: an extra copy's channels and schedule rows play the kept copy (not the
        if cp:
            # WARNING: HUB's own path keys)
            n += project_move.rewrite_saved_paths(base, Moves(cp), library_skip_tables=("path_keys",))
        n += project_move.rewrite_saved_paths(base, fast)
        _last_hit.clear(); _last_hit.update(fast.hit)
        n += sum(carry_hub(p, mv, captions_folder=saved_captions_folder(base)) for p in libs)
        log.info("Retro TV Emulator: %d saved paths moved (%d moves)", n, len(mv))
        return n
    finally:
        project_move.give_lock(lk)

def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except FileNotFoundError:
        # WARNING: the normal end: nothing has been written there yet.
        return default
    except (OSError, ValueError) as _caught:
        logs.failed("retro_tv_link._read: with open(path, encoding='utf-8') as f:", _caught)
        return default

def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f)
    os.replace(tmp, path)

def _inbox(base): return os.path.join(_main_dir(base), "data", project_move.ORGANIZER_MOVES_FILE_NAME)
def _done_box(base): return os.path.join(_main_dir(base), "data", project_move.ORGANIZER_MOVES_DONE_FILE_NAME)

def tell_open_emulator(moves, base=None):
    """while the emulator is open: the moves go into its inbox (assets/data/organizer_moves.json), which it reads and uses to
    switch the channels it has loaded to the new places, so it never saves the old places back over them"""
    # WARNING: owner 2026-12-09: "it should also update the HUB for regular mode and server profiles when names, locations or file types are changed".
    base = base or project()
    moves = [list(m[:2]) for m in moves if m and m[0] and m[1] and (len(m) < 3 or m[2] != "copy")]
    if not base or not moves: return 0
    have = _read(_inbox(base), {})
    known = [list(m) for m in (have.get("moves") or []) if isinstance(m, (list, tuple)) and len(m) >= 2]
    seen = {(os.path.normcase(str(a)), os.path.normcase(str(b))) for a, b in known}
    known += [m for m in moves if (os.path.normcase(m[0]), os.path.normcase(m[1])) not in seen]
    _write(_inbox(base), {"moves": known, "written": time.time()})
    log.info("Retro TV Emulator is open: %d move(s) in its inbox", len(known))
    return len(known)

def hold(old_files, delete_to, root):
    """old files left in place while the emulator was open: they go to the delete folder once it lets go of them"""
    have = _read(_held_path(), [])
    have += [{"path": p, "delete_to": delete_to, "root": root} for p in old_files]
    _write(_held_path(), have)

def hold_swap(old, copy, final, delete_to, root):
    """a converted copy waits beside its original while the emulator is open; when it's closed the original goes to the
    delete folder and the copy takes its place (then the emulator's paths are updated)"""
    have = _read(_held_path(), [])
    have.append({"path": old, "delete_to": delete_to, "root": root, "then": [copy, final]})
    _write(_held_path(), have)
    _save_pending(_load_pending() + [[old, final]])

def _put_away(entries):
    """old files -> the delete folder (keeping their place), then empty folders they leave are removed"""
    import shutil
    done = 0
    for e in entries:
        p = e["path"]
        if not os.path.exists(p): continue
        try:
            if e.get("delete_to"):
                root = e.get("root") or os.path.dirname(p)
                rel = os.path.relpath(p, os.path.dirname(root)) if os.path.normcase(p).startswith(os.path.normcase(root)) else os.path.basename(p)
                dest = os.path.join(e["delete_to"], rel); os.makedirs(os.path.dirname(dest), exist_ok=True)
                if os.path.exists(dest): base, ext = os.path.splitext(dest); dest = f"{base} (old){ext}"
                shutil.move(p, dest)
                # WARNING: a converted copy takes the original's place
                if e.get("then"):
                    copy, final = e["then"]
                    if os.path.exists(copy) and os.path.normcase(copy) != os.path.normcase(final):
                        if os.path.exists(final): shutil.move(final, dest + ".replaced" + os.path.splitext(final)[1])
                        shutil.move(copy, final)
            else:
                from send2trash import send2trash; send2trash(p)
            done += 1
            d = os.path.dirname(p); root = e.get("root") or ""
            while root and os.path.normcase(d).startswith(os.path.normcase(root) + os.sep):
                if os.listdir(d): break
                os.rmdir(d); d = os.path.dirname(d)
        except Exception as x: log.info("old file %s stays for now: %s", p, x)
    return done

def release(paths=None):
    """put away the old files the emulator has let go of (all of them when paths is None). Returns how many."""
    held = _read(_held_path(), [])
    if not held: return 0
    want = None if paths is None else {os.path.normcase(os.path.normpath(p)) for p in paths}
    go = [e for e in held if want is None or os.path.normcase(os.path.normpath(e["path"])) in want]
    n = _put_away(go)
    _write(_held_path(), [e for e in held if e not in go or os.path.exists(e["path"])])
    return n

def follow_covers(moves, base=None):
    """a renamed or moved video's cover (assets/images/boxart/DVDs/<video name>.png) takes the video's new name; never over a cover
    already there. Returns how many were renamed."""
    # WARNING: owner 2026-12-09: "the organizer app will need to be responsible for updating those names if they are changed in the organizer".
    base = base or project()
    if not base: return 0
    import cover_art
    main = _main_dir(base); n = 0
    for old, new in moves:
        # WARNING: folders keep their files' names
        if os.path.splitext(str(old))[0] == str(old) or os.path.isdir(new): continue
        a, b = cover_art.video_cover_path(main, old), cover_art.video_cover_path(main, new)
        if os.path.normcase(a) == os.path.normcase(b): continue
        try: n += 1 if cover_art.move_picture(a, b) else 0
        except OSError as e: log.warning("the cover %s keeps its old name: %s", a, e)
    # WARNING: owner 2026-12-09 (the CD player): a backed-up CD's cover is boxart/CDs/<its folder's name>.png, so a CD whose songs moved to a folder of another name takes its cover along.
    import cd_audio
    seen = set()
    for old, new in moves:
        if not cd_audio.is_song(old) or not cd_audio.is_song(new): continue
        a_dir, b_dir = os.path.dirname(str(old)), os.path.dirname(str(new))
        if (a_dir, b_dir) in seen: continue
        seen.add((a_dir, b_dir))
        a, b = cd_audio.album_cover_path(main, a_dir), cd_audio.album_cover_path(main, b_dir)
        if os.path.normcase(a) == os.path.normcase(b): continue
        try: n += 1 if cover_art.move_picture(a, b) else 0
        except OSError as e: log.warning("the cover %s keeps its old name: %s", a, e)
    if n: log.info("Retro TV Emulator: %d cover(s) renamed with their video or CD", n)
    return n

_last_hit = set()

def follow(moves):
    """after a batch: the emulator's saved paths are updated now. If it's open, the same moves are made again when it's
    closed (in case it saved its old paths over them meanwhile). Returns a sentence."""
    moves = [list(m) for m in moves if m and m[0] and m[1]]
    if not project() or not moves: return ""
    follow_covers([m[:2] for m in moves if len(m) < 3 or m[2] != "copy"])
    allm = _load_pending() + moves
    n = apply(allm)
    if n is None:
        _save_pending(allm); return " The Retro TV Emulator was busy, so its saved paths get updated in a minute."
    # WARNING: checked again once it's closed: only the moves the
    if running():
        # WARNING: emulator had saved (13,000 moves of files it never
        keep = [m for m in allm
                # WARNING: knew piled up for Steve and were all
                if str(m[0]).replace("/", "\\").rstrip("\\").lower() in _last_hit]
        # WARNING: made again after every Do it)
        _save_pending(keep)
        # WARNING: the open emulator switches its loaded channels now
        tell_open_emulator(keep)
    else: _save_pending([])
    return f" Updated {n} saved path{'s' * (n != 1)} in the Retro TV Emulator, so its channels and schedules keep playing them." if n else ""

def _watch(notify):
    while True:
        time.sleep(_wait_s("WAIT_ORGANIZER_RETRO_TV_LINK_WATCH_SLEEP", 60))
        try:
            base = project()
            if not base: continue
            done = _read(_done_box(base), {})
            # WARNING: the emulator switched over and let go of these
            if done.get("released"):
                n = release(done["released"])
                try: os.remove(_done_box(base))
                except OSError as _caught:
                    logs.failed("retro_tv_link._watch: os.remove(_done_box(base))", _caught)
                if n: notify(f"The Retro TV Emulator switched to the new places: {n} old file{'s' * (n != 1)} went to the delete folder.")
            pend = _load_pending()
            if not running() and (pend or _read(_held_path(), [])):
                # WARNING: first the files (copies into place)…
                k = release()
                # WARNING: …then the emulator's paths
                n = apply(pend) if pend else 0
                if n is not None:
                    _save_pending([])
                    try: os.remove(_inbox(base))
                    except OSError as _caught:
                        logs.failed("retro_tv_link._watch: os.remove(_inbox(base))", _caught)
                    if n or k: notify(f"The Retro TV Emulator is closed now: updated {n} saved path{'s' * (n != 1)} so its channels "
                                      f"play the new places" + (f", and {k} old file{'s' * (k != 1)} went to the delete folder." if k else "."))
        except Exception: log.exception("retro tv pending")

def _old_copies_out(notify):
    """old files kept by the copy-while-open mode of 1.0.1–1.0.6 (it filled drives): to the delete folder now"""
    try:
        held = _read(_held_path(), [])
        if not held: return
        n = release()
        pend = _load_pending()
        if pend and project(): apply(pend); _save_pending([])
        if n: notify(f"Moved {n} old file{'s' * (n != 1)} left behind by earlier versions to your delete folder (they were "
                     "copies of files already renamed). Empty the delete folder to get the space back.")
    except Exception: log.exception("old copies")

def start(notify=lambda text: None):
    job_manager.thread("old copies", _old_copies_out, args=(notify,), lane="organizer", loop=True).start()
    job_manager.thread("retro tv link", _watch, args=(notify,), lane="organizer", loop=True).start()
