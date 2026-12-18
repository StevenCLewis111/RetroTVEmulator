"""
organize.py: moves files safely (never overwrites or deletes; every move is logged so it can be undone).

How every change works
    1. It makes a PLAN (nothing moves yet) and shows it on the Organize page.
    2. Only after you press START does it move anything, and only inside the folders you've allowed.
    3. Every move is written to logs/moves.jsonl, so "undo that" puts everything back.
    4. It never deletes. Junk and duplicates go to a "To delete" folder for you to check and empty yourself.
    5. It never overwrites: a name that's taken gets " (2)" added.

Ways to tidy (organize_folder's "how"):
    type        PDFs, Pictures, Videos, Music, Documents, Archives, Installers ... into subfolders of that folder
    date        into Year\\MM Month subfolders by the date each file was last changed
    media       movies and TV episodes into Movies\\<Genre>\\<Title (Year)> and TV Shows\\<Genre>\\<Show>\\Season 01 (media.py)
    duplicates  identical copies (same content) into "To delete\\Duplicates", keeping the oldest
    rules       only your own rules ("invoices go to Documents\\Finances")
"""
import os, re, time, json, shutil
import config as C, logs
from tools.safe_paths import resolve, NotAllowed

log = logs.get(__name__)
# WARNING: set lazily, so tests can point it elsewhere
MOVES_LOG = None
TO_DELETE = "To delete"
SKIP_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
PARTIAL = (".crdownload", ".part", ".partial", ".tmp", ".download", ".opdownload", "!qb", ".!ut")

TYPES = {
    "PDFs": ".pdf",
    "Documents": ".doc .docx .odt .rtf .txt .md .pages .xls .xlsx .ods .csv .ppt .pptx .odp .epub .mobi",
    "Pictures": ".jpg .jpeg .png .gif .webp .heic .heif .bmp .tif .tiff .svg .raw .cr2 .nef .arw .dng .psd .kra .xcf",
    "Videos": ".mp4 .mkv .avi .mov .wmv .m4v .webm .flv .mpg .mpeg .ts .m2ts",
    "Music": ".mp3 .flac .wav .m4a .aac .ogg .opus .wma .alac .aiff",
    "Archives": ".zip .rar .7z .tar .gz .bz2 .xz .iso",
    "Installers": ".exe .msi .msix .appx .appinstaller .apk .dmg",
    "Code": ".py .js .ts .html .css .json .xml .yaml .yml .ini .bat .ps1 .sh .c .cpp .h .cs .java .go .rs .ipynb",
    "Fonts": ".ttf .otf .woff .woff2",
    "3D and Design": ".stl .obj .fbx .blend .3mf .gcode .vrm .ai .eps .indd .fig",
    "Subtitles": ".srt .ass .ssa .sub .vtt",
}
EXT_TO_TYPE = {ext: folder for folder, exts in TYPES.items() for ext in exts.split()}
MONTHS = ["01 January", "02 February", "03 March", "04 April", "05 May", "06 June", "07 July", "08 August",
          "09 September", "10 October", "11 November", "12 December"]

# WARNING: (how, folder) -> plan, so what runs is exactly what you were shown
_plans = {}

# WARNING: ---------------------------------------------------------------- plans

def _rel(root, p):
    try: r = os.path.relpath(p, root)
    except ValueError:
        # WARNING: the normal end: the paths are on different drives.
        return p
    return p if r.startswith("..") else r


def unique(path):
    if not os.path.exists(path): return path
    base, ext = os.path.splitext(path); n = 2
    while os.path.exists(f"{base} ({n}){ext}"): n += 1
    return f"{base} ({n}){ext}"

def _log_path():
    return MOVES_LOG or C.path("logs", "moves.jsonl")

def execute(plan):
    """carry out a plan; returns a short report. Every move is logged for undo."""
    done, skipped, touched = [], [], set()
    for src, dst in plan["moves"]:
        try:
            # WARNING: both ends must still be in allowed folders
            resolve(src); resolve(dst)
            if not os.path.exists(src): skipped.append(f"{os.path.basename(src)} (gone)"); continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            final = unique(dst)
            shutil.move(src, final); done.append([src, final]); touched.add(os.path.dirname(src))
        except NotAllowed: skipped.append(f"{os.path.basename(src)} (outside allowed folders)")
        except PermissionError: skipped.append(f"{os.path.basename(src)} (in use, or Windows said no)")
        except OSError as e: skipped.append(f"{os.path.basename(src)} ({e.strerror or e})")
    removed = []
    # WARNING: tidy folders this left empty (never the root)
    for d in sorted(touched, key=len, reverse=True):
        while d and os.path.normcase(d) != os.path.normcase(plan["root"]) and _rel(plan["root"], d) != d:
            try:
                if os.listdir(d): break
                os.rmdir(d); removed.append(d); d = os.path.dirname(d)
            except OSError as _caught:
                logs.failed("organize.execute: if os.listdir(d):", _caught)
                break
    if done:
        os.makedirs(os.path.dirname(_log_path()), exist_ok=True)
        with open(_log_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps({"batch": plan["id"], "at": time.strftime("%Y-%m-%d %H:%M:%S"), "title": plan["title"],
                                "root": plan["root"], "moves": done, "removed_dirs": removed}) + "\n")
    log.info("plan %s (%s): %d moved, %d skipped", plan["id"], plan["title"], len(done), len(skipped))
    msg = f"Done: moved {len(done)} item{'s' * (len(done) != 1)}."
    if skipped: msg += f" Skipped {len(skipped)}: " + ", ".join(skipped)
    return msg + " Say \"undo that\" to put everything back."

def batches():
    """every logged batch with whether it's been undone, newest first"""
    p = _log_path()
    if not os.path.exists(p): return []
    rows, undone = [], set()
    with open(p, encoding="utf-8") as f:
        for line in f:
            try: r = json.loads(line)
            except ValueError as _caught:
                logs.failed("organize.batches: r = json.loads(line)", _caught)
                continue
            if "undo" in r: undone.add(r["undo"])
            else: rows.append(r)
    return [dict(r, undone=r["batch"] in undone) for r in reversed(rows)]

# WARNING: ---------------------------------------------------------------- scanning
def _new_file_wait():
    """seconds since its last change under which a file is taken as still being copied or saved (ORGANIZER_NEW_FILE_WAIT_S)"""
    try:
        import performance_governor as G
        return float(G.ORGANIZER_NEW_FILE_WAIT_S)
    except (ImportError, AttributeError) as _failed:
        # WARNING: the fallback must match ORGANIZER_NEW_FILE_WAIT_S in performance_governor.py; it is used only when that module cannot be read.
        logs.failed("organize._new_file_wait", _failed)
        return 120.0


def _skip(name, path, new=None):
    """True for a file the walk leaves out: a system or partial file, or one changed too recently (still being copied or saved; counted in new[0])"""
    low = name.lower()
    if low in SKIP_NAMES or name.startswith(".") or name.startswith("~$") or low.endswith(PARTIAL): return True
    # WARNING: half-made by one of the Organizer's own conversions (here or in the tray): never a file to organize, and not counted as one left out.
    if ".converting." in low: return True
    # WARNING: still downloading or being saved
    try: fresh = time.time() - os.path.getmtime(path) < _new_file_wait()
    except OSError as _caught:
        logs.failed("organize._skip: os.path.getmtime(path)", _caught)
        return True
    if fresh and new is not None: new[0] += 1
    return fresh


def all_files(folder, skip_dirs=(), new=None):
    """every file under folder the Organizer may touch; new, a one-item list, counts the files left out as still being copied or saved"""
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in skip_dirs]
        for n in files:
            p = os.path.join(root, n)
            if not _skip(n, p, new): yield p


def undo_last_organize():
    todo = next((b for b in batches() if not b["undone"]), None)
    if not todo: return "There's nothing to undo."
    back, problems = 0, []
    for d in sorted(todo.get("removed_dirs", []), key=len): os.makedirs(d, exist_ok=True)
    for src, dst in reversed(todo["moves"]):
        try:
            if not os.path.exists(dst): problems.append(f"{os.path.basename(dst)} isn't there any more"); continue
            os.makedirs(os.path.dirname(src), exist_ok=True); shutil.move(dst, unique(src)); back += 1
        except OSError as e: problems.append(f"{os.path.basename(dst)}: {e.strerror or e}")
    # WARNING: remove folders the tidy-up made, if now empty
    for d in {os.path.dirname(dst) for _, dst in todo["moves"]}:
        while d and os.path.normcase(d) != os.path.normcase(todo["root"]) and d.startswith(todo["root"]):
            try:
                if os.listdir(d): break
                os.rmdir(d); d = os.path.dirname(d)
            except OSError as _caught:
                logs.failed("organize.undo_last_organize: if os.listdir(d):", _caught)
                break
    with open(_log_path(), "a", encoding="utf-8") as f: f.write(json.dumps({"undo": todo["batch"], "at": time.strftime("%Y-%m-%d %H:%M:%S")}) + "\n")
    msg = f"Undid \"{todo['title']}\" from {todo['at']}: put {back} item{'s' * (back != 1)} back."
    return msg + (" Problems: " + "; ".join(problems) if problems else "")


BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


