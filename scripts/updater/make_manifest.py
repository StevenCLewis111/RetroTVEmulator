"""make_manifest.py: writes scripts/build_manifest.json and the main script's BUILD_STAMP for a delivery, just before its zip is made.

Usage: python scripts/updater/make_manifest.py <project folder> <version>
The list holds a sha256 fingerprint of every file under scripts/ (Windows line ends read as plain ones, as build_check.fingerprint reads them),
but not the manifest itself, Python's __pycache__ files or a program the owner builds himself (build_check.compared). The stamp is the version
and the first 12 hex digits of the list's own fingerprint; the main script's BUILD_STAMP is set to the same stamp.
"""
import hashlib
import json
import os
import re
import sys


def _git_ignored(root):
    """The files git leaves out of the project (owner 2026-12-18: a settings file the Media Organizer wrote in the ignored scripts/organizer/home was
    listed in the build's list but never shipped, so every start said the build did not match its files); empty when git cannot be asked."""
    import subprocess
    try:
        out = subprocess.run(["git", "-C", root, "ls-files", "--others", "--ignored", "--exclude-standard", "--", "scripts"],
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        print("git could not list the ignored files (%s); every file under scripts is listed" % error, file=sys.stderr)
        return set()
    return {line.strip().replace("\\", "/") for line in out.stdout.splitlines() if line.strip()}


def main(argv):
    root, version = argv[1], argv[2]
    scripts = os.path.join(root, "scripts")
    sys.path.insert(0, os.path.join(scripts, "updater"))
    import build_check
    files = {}
    ignored = _git_ignored(root)
    for folder, dirs, names in os.walk(scripts):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(names):
            rel = os.path.relpath(os.path.join(folder, name), scripts).replace(os.sep, "/")
            if rel == build_check.MANIFEST_NAME or name.endswith(".pyc") or not build_check.compared(rel) or "scripts/" + rel in ignored:
                continue
            files[rel] = build_check.fingerprint(os.path.join(folder, name))
    stamp = "%s-%s" % (version, hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()[:12])
    with open(os.path.join(scripts, build_check.MANIFEST_NAME), "w", encoding="utf-8") as fh:
        json.dump({"files": dict(sorted(files.items())), "stamp": stamp}, fh, indent=1)
    main_path = os.path.join(root, "retro_tv_emulator.py")
    with open(main_path, "r", encoding="utf-8", newline="") as fh:
        text = fh.read()
    text, count = re.subn(r'^BUILD_STAMP = "[^"]*"', 'BUILD_STAMP = "%s"' % stamp, text, count=1, flags=re.M)
    if count != 1:
        print("BUILD_STAMP was not found in retro_tv_emulator.py", file=sys.stderr)
        return 1
    with open(main_path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    print("build_manifest.json: %d files, stamp %s" % (len(files), stamp))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
