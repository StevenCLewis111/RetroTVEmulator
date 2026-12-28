"""build_check.py: at boot, checks that every script file of this install is the one its build was made with.

Owner 2026-12-14: the 2.9.1 install had the new files of its zip but ran old code for days of testing; a changed file that was
not replaced when the zip was copied (Windows' "skip") stays old with nothing to say so. Each delivered zip carries
scripts/build_manifest.json: the build's stamp and a fingerprint of every file under scripts/. The main script carries the same
stamp (BUILD_STAMP). A file that differs, is missing, or a main script with another stamp is named in the log and on screen.
"""
import hashlib
import json
import logging
import os
import sys
import threading

log = logging.getLogger("retro_tv.build_check")

MANIFEST_NAME = "build_manifest.json"
_TEXT_ENDINGS = (".py", ".json", ".txt", ".md", ".cfg", ".ini")


# WARNING: owner 2026-12-14 (the build check's box named updater/RetroTVUpdateHelper.exe): a program file in scripts is one the owner builds himself (the update helper, its own Auto PY to EXE build), so it differs on every build and is never compared.
OWNER_BUILT_ENDINGS = (".exe",)


def compared(rel):
    """True for a file of scripts the build check compares: not one the owner builds himself"""
    return not str(rel).lower().endswith(OWNER_BUILT_ENDINGS)


def fingerprint(path):
    """sha256 of a file; text files with Windows line ends read as the same file with plain ones"""
    with open(path, "rb") as fh:
        data = fh.read()
    if path.lower().endswith(_TEXT_ENDINGS):
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def compare(scripts_dir, main_stamp):
    """(the manifest's stamp or None, files that differ, files missing, whether the main script's stamp matches) for the scripts folder"""
    path = os.path.join(scripts_dir, MANIFEST_NAME)
    with open(path, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    differ, missing = [], []
    for rel, want in sorted((manifest.get("files") or {}).items()):
        if not compared(rel):
            continue
        full = os.path.join(scripts_dir, *rel.split("/"))
        if not os.path.isfile(full):
            missing.append(rel)
        elif fingerprint(full) != want:
            differ.append(rel)
    stamp = manifest.get("stamp")
    return stamp, differ, missing, (str(main_stamp) == str(stamp))


def check_at_boot(main_stamp, scripts_dir=None):
    """Runs compare in its own thread for a built (frozen) program; logs the result and, when anything is off, warns on screen once. Never raises."""
    if not getattr(sys, "frozen", False) and scripts_dir is None:
        return None
    if scripts_dir is None:
        scripts_dir = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)), "scripts")
        # WARNING: owner 2026-12-21: a build with no scripts folder of its own runs the one beside the exe, so that is the one checked.
        if not os.path.isdir(scripts_dir):
            scripts_dir = os.path.join(os.path.dirname(sys.executable), "scripts")
    # WARNING: owner 2026-12-27 ("i want every job named and given its spot when it runs, on its thread, on its core"): the check runs as a job_manager job; it is imported here because make_manifest.py reads this file on its own, without the program's modules folder.
    import job_manager
    thread = job_manager.thread("BuildCheck", _check, args=(main_stamp, scripts_dir), lane="update", loop=True)
    thread.start()
    return thread


def _check(main_stamp, scripts_dir):
    """BuildCheck thread: compare, then the log line and the on-screen warning."""
    try:
        stamp, differ, missing, main_ok = compare(scripts_dir, main_stamp)
    except FileNotFoundError:
        log.warning("[BUILD CHECK] this install has no %s; whether its files are the build's cannot be checked", MANIFEST_NAME)
        return
    except Exception as exc:
        log.warning("[BUILD CHECK] the install's files could not be checked: %s", exc)
        return
    if not differ and not missing and main_ok:
        log.info("[BUILD CHECK] every script file matches build %s", stamp)
        return
    parts = []
    if not main_ok:
        parts.append("the program itself (retro_tv_emulator.py) is from build %s, not %s" % (main_stamp, stamp))
    if differ:
        parts.append("%d file(s) differ: %s" % (len(differ), ", ".join(differ[:12]) + (" ..." if len(differ) > 12 else "")))
    if missing:
        parts.append("%d file(s) are missing: %s" % (len(missing), ", ".join(missing[:12]) + (" ..." if len(missing) > 12 else "")))
    text = "; ".join(parts)
    log.warning("[BUILD CHECK] this install is not build %s: %s. The zip was likely copied without replacing older files; copy it again choosing Replace, then build again", stamp, text)
    _warn_on_screen("Retro TV Emulator: this build does not match its files.\n\n%s.\n\nCopy the update zip again and choose \"Replace the files in the destination\", then build again." % text)


def _warn_on_screen(text):
    """One warning box on screen (Windows); elsewhere the log line is all"""
    if os.name != "nt":
        return
    try:
        _windows_message_box(text)
    except Exception as exc:
        log.warning("[BUILD CHECK] the on-screen warning could not be shown: %s", exc)


# ============================================================================
# SECTION: Windows only: the warning box (R28)
# ============================================================================


def _windows_message_box(text):
    """MessageBoxW, on top, with a warning sign; returns when it is closed (this runs on the BuildCheck thread)"""
    import ctypes
    mb_iconwarning, mb_topmost, mb_setforeground = 0x30, 0x40000, 0x10000
    ctypes.windll.user32.MessageBoxW(None, text, "Retro TV Emulator - build check", mb_iconwarning | mb_topmost | mb_setforeground)
