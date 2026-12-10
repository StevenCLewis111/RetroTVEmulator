"""
app_info.py: which program this copy is. Scarlett and the Retro TV Emulator Organizer share one GitHub repo
(StevenCLewis111/AI-Assistant), each in its own folder, with its own version numbers and its own releases.

    NAME        what the program is called (window title, zip name, messages)
    REPO_DIR    its folder in the repo
    TAG         its release tags: TAG + version, e.g. scarlett-v0.12.38
    ZIP         its download: ZIP-<version>.zip
    PORT        the local port the running copy listens on (so the two can run side by side)
"""
NAME = "Retro TV Emulator Organizer"
TITLE = "R.TV.E Media Organizer"                  # what the window and its heading say (NAME stays: it names the folder, zip and updates)
REPO_DIR = "Retro TV Emulator Organizer"
TAG = "organizer-v"
ZIP = "R.TV.E Media Organizer"                       # the download's name from now on
OLD_ZIPS = ("Retro TV Emulator Organizer",)       # (zips with the old name still update it)
PORT = 47822
import os as _os
if _os.environ.get("RTVE_ORGANIZER_HOME"):
    # WARNING: owner 2026-12-10: the Media Organizer inside the Retro TV Emulator listens on a port of its own, so a standalone Organizer left open no longer takes its start (both said "already running" to each other and the tray's copy closed without a window).
    PORT = 47824
APP_ID = "StevenCLewis.RetroTVOrganizer"
OLD_TAGS = False                    # the plain v0.x.y tags are Scarlett's

# both programs in the repo: tag prefix -> (folder, zip name). The release workflow builds whichever was tagged.
ALL = {"scarlett-v": ("Scarlett", "Scarlett"),
       "organizer-v": ("Retro TV Emulator Organizer", "Retro TV Emulator Organizer")}
