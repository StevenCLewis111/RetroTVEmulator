"""safe_paths.py: where file skills may go (no @tool here: a helper).

settings tools.access:
    "everything" (the default)  every drive and folder on the PC, except Windows' own system folders
    "listed"                    only the folders in tools.allowed_folders (Settings > Folders)
"""
import os, re
import config as C

SYSTEM = re.compile(r"^[A-Za-z]:[\\/](?:windows|program files|program files \(x86\)|programdata|\$recycle\.bin|"
                    r"system volume information|recovery|boot)(?:[\\/]|$)", re.I)

def system_folder(path):
    """Windows' own folders: she keeps out of them, whatever the settings say"""
    p = os.path.abspath(path)
    root = os.environ.get("SystemRoot")
    return bool(SYSTEM.match(path.strip().strip('"')) or SYSTEM.match(p) or (root and os.path.normcase(p).startswith(os.path.normcase(root))))

NAMES = {"downloads": "~/Downloads", "documents": "~/Documents", "docs": "~/Documents", "desktop": "~/Desktop",
         "pictures": "~/Pictures", "photos": "~/Pictures", "music": "~/Music", "videos": "~/Videos", "home": "~"}

class NotAllowed(ValueError): pass

def resolve(path):
    """a folder word ("downloads") or a path -> a full path inside an allowed folder, or NotAllowed"""
    p = (path or "").strip().strip('"')
    p = NAMES.get(p.lower(), p)
    full = os.path.realpath(os.path.abspath(os.path.expanduser(p)))
    if system_folder(p) or system_folder(full):
        raise NotAllowed(f"{path} is one of Windows' own system folders, so I keep out of it (moving things there can break the PC).")
    if (C.get("tools.access") or "everything") == "everything": return full
    for root in C.allowed_folders():
        root = os.path.realpath(root)
        if full == root or full.startswith(root.rstrip(os.sep) + os.sep): return full
    raise NotAllowed(f"{path} is outside the folders I'm allowed to use ({', '.join(C.get('tools.allowed_folders'))}). "
                     "Add it in Settings > Folders, or turn on \"Use all my drives\" there.")
