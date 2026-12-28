"""
Owns: what a CD is to the program (owner 2026-12-09: "setup the music but for now. only as a way to play backed up cd's and real cds off an optical drive with a scrap for cd cover art for those albums"): a backed-up CD is a folder of music files (one album), a real CD is an optical drive whose disc lists Track01.cda and on; the songs of either in play order; the order songs play in (Song End, Shuffle); the MusicBrainz disc ID of a real CD (worked out from the track places Windows gives in each .cda file) and the cover names that go with each in assets/images/boxart/CDs.
Does not own: playing the sound (cd_player.py), the Channel 03 screens (game_deck.py), finding covers on the internet (the Media Organizer's tools/scrapers.py), the cover folders themselves (cover_art.py).
"""
import base64
import hashlib
import json
import logging
import os
import random
import re
import struct

log = logging.getLogger(__name__)

try:
    import performance_governor as _gov
except Exception as _gov_error:
    _gov = None
    log.warning("[CD] could not import performance_governor, using the fallback values written in cd_audio.py: %s", _gov_error)

# ============================================================================
# SECTION: Tunables
# ============================================================================

# WARNING: the fallback numbers below must match CD_ALBUM_LOOK_MAX_FOLDERS and CD_PREVIOUS_RESTARTS_AFTER_MS in performance_governor.py; they are used only when that module fails to import.
ALBUM_LOOK_MAX_FOLDERS = _gov.CD_ALBUM_LOOK_MAX_FOLDERS if _gov is not None else 5000
PREVIOUS_RESTARTS_AFTER_MS = _gov.CD_PREVIOUS_RESTARTS_AFTER_MS if _gov is not None else 3000

# WARNING: the music files a backed-up CD can hold (the same list the music stations take, media.AUDIO_DISPLAY_EXTS).
AUDIO_EXTS = (".mp3", ".wav", ".ogg", ".oga", ".flac", ".m4a", ".aac", ".wma", ".opus")
CDA_EXT = ".cda"

# WARNING: the Song End choices in the order the CD menu steps through them (owner 2026-12-09: "an option that lets you switch between them").
SONG_END_NEXT = "next"
SONG_END_REPEAT_CD = "repeat_cd"
SONG_END_REPEAT_SONG = "repeat_song"
SONG_END_LIST = "list"
SONG_END_CHOICES = (SONG_END_NEXT, SONG_END_REPEAT_CD, SONG_END_REPEAT_SONG, SONG_END_LIST)
SONG_END_WORDS = {SONG_END_NEXT: "Next Song", SONG_END_REPEAT_CD: "Repeat CD", SONG_END_REPEAT_SONG: "Repeat Song", SONG_END_LIST: "Back To List"}

# WARNING: the Screen choices (owner 2026-12-09: "an option in the menu that lets you choose one").
SCREEN_COVER = "cover"
SCREEN_VISUALIZER = "visualizer"
SCREEN_SAVER = "screen_saver"
SCREEN_BLACK = "black"
SCREEN_CHOICES = (SCREEN_COVER, SCREEN_VISUALIZER, SCREEN_SAVER, SCREEN_BLACK)
SCREEN_WORDS = {SCREEN_COVER: "Cover Art", SCREEN_VISUALIZER: "Visualizer", SCREEN_SAVER: "Screen Saver", SCREEN_BLACK: "Black"}


# WARNING: owner 2026-12-09: the CD menu's TITLE: row, "artist and album and title of song. make and options what to show. those 3, or just artist and song, or just song"; the words are the ones the owner picked.
TITLE_ALL = "all"
TITLE_ARTIST_SONG = "artist_song"
TITLE_SONG = "song"
TITLE_CHOICES = (TITLE_ALL, TITLE_ARTIST_SONG, TITLE_SONG)
TITLE_WORDS = {TITLE_ALL: "ARTIST, ALBUM & SONG", TITLE_ARTIST_SONG: "ARTIST & SONG", TITLE_SONG: "SONG"}


def next_choice(choices, current):
    """The choice after `current` in `choices`, round to the first; the first when `current` is not one of them."""
    choices = tuple(choices)
    return choices[(choices.index(current) + 1) % len(choices)] if current in choices else choices[0]


# ============================================================================
# SECTION: Songs
# ============================================================================

_NUMBER = re.compile(r"(\d+)")


def _natural(name):
    """Sorts 2 before 10 (Track 2, Track 10), letters without case."""
    return [int(p) if p.isdigit() else p.lower() for p in _NUMBER.split(str(name))]


def is_song(path):
    return os.path.splitext(str(path))[1].lower() in AUDIO_EXTS


def is_cd_track(path):
    return os.path.splitext(str(path))[1].lower() == CDA_EXT


def folder_songs(folder):
    """The music files directly in `folder` in play order (by name, 2 before 10); [] when it cannot be read."""
    try:
        with os.scandir(folder) as it:
            names = [e.name for e in it if e.is_file() and is_song(e.name)]
    except OSError as read_error:
        log.info("[CD] %s could not be read: %s", folder, read_error)
        return []
    return [os.path.join(folder, n) for n in sorted(names, key=_natural)]


def drive_root(path):
    """'D:\\' for a drive root given as D:, D:\\ or D:/, else None."""
    p = str(path or "").rstrip("\\/")
    return (p + "\\") if len(p) == 2 and p[1] == ":" else None


def disc_tracks(root):
    """The songs of a real audio CD in `root` (Track01.cda and on, as Windows lists them), in track order; [] for no audio CD."""
    try:
        names = [n for n in os.listdir(root) if n.lower().endswith(CDA_EXT)]
    except OSError as read_error:
        log.info("[CD] the disc in %s could not be read: %s", root, read_error)
        return []
    return [os.path.join(root, n) for n in sorted(names, key=_natural)]


def songs_for(path):
    """(songs, first) for what was picked: a drive with an audio CD (from its first song), a folder (a backed-up CD, from its first song) or one music file (its folder, from that song)."""
    root = drive_root(path)
    if root:
        return disc_tracks(root), 0
    if os.path.isdir(str(path)):
        return folder_songs(path), 0
    folder = os.path.dirname(str(path))
    songs = folder_songs(folder)
    norm = os.path.normcase(os.path.normpath(str(path)))
    for i, song in enumerate(songs):
        if os.path.normcase(os.path.normpath(song)) == norm:
            return songs, i
    return ([str(path)] if is_song(path) else []), 0


def is_link(entry):
    """True for a folder entry that is a junction or a symbolic link, which a look through the drives does not follow."""
    # WARNING: owner send_logs88 and 89 2026-12-25: a user's folder holds Windows' old-name junctions (Application Data, Cookies, Local Settings, My Documents, NetHood, PrintHood, Recent, SendTo, Start Menu, Templates) that refuse to be listed, 1,932 refused folders in one service log; the folders they stand for are looked through under their own names.
    try:
        return entry.is_symlink() or bool(getattr(entry, "is_junction", lambda: False)())
    except OSError:
        # WARNING: the normal end: an entry that can not even be looked at is treated as a link and passed over.
        return True


def albums_under(folder, limit=None, skip=None):
    """Every backed-up CD under `folder` (itself included): the folders that hold music files directly, by name; looks at no more than ALBUM_LOOK_MAX_FOLDERS folders, never into a folder skip(name) turns away."""
    limit = ALBUM_LOOK_MAX_FOLDERS if limit is None else limit
    found, waiting, looked = [], [folder], 0
    while waiting and looked < limit:
        current = waiting.pop()
        looked += 1
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError as read_error:
            log.info("[CD] %s could not be read: %s", current, read_error)
            continue
        if any(e.is_file() and is_song(e.name) for e in entries):
            found.append(current)
        waiting.extend(e.path for e in entries if e.is_dir() and not is_link(e) and not e.name.startswith((".", "$")) and not (skip and skip(e.name)))
    if waiting:
        log.info("[CD] %s: only its first %d folders were looked through for CDs", folder, limit)
    return sorted(found, key=lambda p: _natural(os.path.basename(p)))


# ============================================================================
# SECTION: A real CD: track places and the MusicBrainz disc ID
# ============================================================================

def read_cda(path):
    """(track number, first sector, length in sectors) from a Windows .cda file (its RIFF CDDA fmt part), or None."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(44)
    except OSError as read_error:
        log.info("[CD] %s could not be read: %s", path, read_error)
        return None
    if len(data) < 36 or data[0:4] != b"RIFF" or data[8:12] != b"CDDA":
        return None
    track = struct.unpack_from("<H", data, 22)[0]
    start, length = struct.unpack_from("<II", data, 28)
    return track, start, length


def disc_id(first, last, leadout, offsets):
    """The MusicBrainz disc ID: SHA-1 of the table of contents written as hex text, in MusicBrainz's base64 (. _ - for + / =). offsets are the tracks' first sectors with the 150 sector lead-in added, leadout likewise."""
    sha = hashlib.sha1()
    sha.update(("%02X" % first).encode("ascii"))
    sha.update(("%02X" % last).encode("ascii"))
    sha.update(("%08X" % leadout).encode("ascii"))
    for i in range(99):
        sha.update(("%08X" % (offsets[i] if i < len(offsets) else 0)).encode("ascii"))
    return base64.b64encode(sha.digest()).decode("ascii").replace("+", ".").replace("/", "_").replace("=", "-")


def disc_id_for(root):
    """The MusicBrainz disc ID of the audio CD in `root`, from its .cda files; None when there is no audio CD or a track cannot be read."""
    places = []
    for path in disc_tracks(root):
        info = read_cda(path)
        if info is None:
            return None
        places.append(info)
    if not places:
        return None
    places.sort()
    offsets = [start + 150 for _t, start, _l in places]
    _t, last_start, last_length = places[-1]
    return disc_id(places[0][0], places[-1][0], last_start + last_length + 150, offsets)


# ============================================================================
# SECTION: Cover names (assets/images/boxart/CDs)
# ============================================================================

COVER_FOLDER = "CDs"
DISCS_FILE = "discs.json"


def _covers(main_dir):
    return os.path.join(main_dir, "images", "boxart", COVER_FOLDER)


def album_name(folder):
    return os.path.basename(str(folder).rstrip("\\/"))


def album_cover_path(main_dir, folder):
    """A backed-up CD's cover: boxart/CDs/<its folder's name>.png."""
    # WARNING: owner 2026-12-09: covers by name, like the videos'
    return os.path.join(_covers(main_dir), album_name(folder) + ".png")


def read_discs(main_dir):
    """{disc ID: {"name", "artist", "album", "tracks"}} of the real CDs the Media Organizer looked up (boxart/CDs/discs.json; an older entry that is only the cover name is read as {"name": it}); {} when there is none."""
    try:
        with open(os.path.join(_covers(main_dir), DISCS_FILE), encoding="utf-8") as fh:
            data = json.load(fh) or {}
        if not isinstance(data, dict):
            return {}
        return {k: (v if isinstance(v, dict) else {"name": str(v)}) for k, v in data.items()}
    except FileNotFoundError:
        # WARNING: the normal end: no real CD has been looked up on this PC yet.
        return {}
    except (OSError, ValueError) as read_error:
        log.warning("[CD] %s could not be read: %s", DISCS_FILE, read_error)
        return {}


def remember_disc(main_dir, the_id, name, artist="", album="", tracks=()):
    """Writes down the real CD `the_id`: its cover boxart/CDs/<name>.png, its artist, its album and its songs' names in track order (through a temporary file)."""
    discs = read_discs(main_dir)
    discs[the_id] = {"name": name, "artist": artist or "", "album": album or "", "tracks": list(tracks or ())}
    os.makedirs(_covers(main_dir), exist_ok=True)
    path = os.path.join(_covers(main_dir), DISCS_FILE)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(discs, fh, indent=1, sort_keys=True)
    os.replace(path + ".tmp", path)


def disc_entry(main_dir, root):
    """What the Media Organizer wrote down for the real CD in `root` ({"name", "artist", "album", "tracks"}), or {}."""
    the_id = disc_id_for(root)
    return read_discs(main_dir).get(the_id, {}) if the_id else {}


def disc_cover_path(main_dir, root):
    """The cover of the real CD in `root`, or None when it has no cover written down."""
    name = disc_entry(main_dir, root).get("name")
    return os.path.join(_covers(main_dir), name + ".png") if name else None


def cover_path_for(main_dir, source):
    """The cover for what plays: a drive (its disc), a folder (that CD) or a song (its folder's CD); None for a drive whose disc has none."""
    root = drive_root(source)
    if root:
        return disc_cover_path(main_dir, root)
    folder = source if os.path.isdir(str(source)) else os.path.dirname(str(source))
    return album_cover_path(main_dir, folder)


# ============================================================================
# SECTION: The title shown while a song plays
# ============================================================================

def _name_title(path):
    """A song's name from its file name, cleaned the way the music stations clean theirs (track numbers in front taken off)."""
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    trimmed = re.sub(r"^[0-9\s\.\-_]+", "", stem) or stem
    try:
        import media
        return media.clean_music_display_title(trimmed)
    except Exception as clean_error:
        log.debug("[CD] the song name %s is shown uncleaned: %s", stem, clean_error)
        return trimmed


def song_info(path, disc=None):
    """{"artist", "album", "title"} of a song: a file's own tags (artist, album, title), a real CD's song from what the Media Organizer looked up for its disc (`disc`, disc_entry); a title not known is the file's name, an artist or album not known is left empty."""
    # WARNING: owner 2026-12-09: "Leave it out"
    if is_cd_track(path):
        disc = disc or {}
        # WARNING: a real CD's songs are Windows paths (D:\\Track03.cda); split on either slash so they read the same everywhere.
        name = re.split(r"[\\/]", str(path))[-1]
        digits = "".join(ch for ch in name if ch.isdigit())
        tracks = disc.get("tracks") or []
        n = int(digits) if digits else 0
        title = tracks[n - 1] if 0 < n <= len(tracks) and tracks[n - 1] else os.path.splitext(name)[0]
        return {"artist": disc.get("artist", ""), "album": disc.get("album", ""), "title": title}
    info = {"artist": "", "album": "", "title": ""}
    try:
        import mutagen
        f = mutagen.File(str(path), easy=True)
        tags = (f.tags if f is not None else None) or {}
        g = lambda k: (tags.get(k) or [""])[0].strip()
        info = {"artist": g("artist") or g("albumartist"), "album": g("album"), "title": g("title")}
    except Exception as tag_error:
        log.debug("[CD] the tags of %s could not be read: %s", path, tag_error)
    if not info["title"]:
        info["title"] = _name_title(path)
    return info


def title_text(info, choice):
    """The title as the TITLE: choice says (artist, album and song; artist and song; song), what is not known left out, joined by dashes."""
    keys = {TITLE_ALL: ("artist", "album", "title"), TITLE_ARTIST_SONG: ("artist", "title")}.get(choice, ("title",))
    return " - ".join(str(info.get(k) or "").strip() for k in keys if str(info.get(k) or "").strip())


# ============================================================================
# SECTION: The play order (Song End and Shuffle)
# ============================================================================

class PlayOrder:
    """Which song plays: the CD's songs in order (or shuffled, every song once before any again), stepped by Next and Previous and, at a song's end, by the Song End choice."""

    def __init__(self, songs, first=0, shuffle=False, song_end=SONG_END_NEXT, rng=None):
        self.songs = list(songs)
        self.rng = rng or random.Random()
        self.song_end = song_end if song_end in SONG_END_CHOICES else SONG_END_NEXT
        self.order = list(range(len(self.songs)))
        if shuffle and len(self.order) > 1:
            rest = [i for i in self.order if i != first]
            self.rng.shuffle(rest)
            self.order = [first] + rest
        self.at = self.order.index(first) if first in self.order else 0

    @property
    def song(self):
        return self.songs[self.order[self.at]] if self.songs else None

    def next(self, wrap=True):
        """The next song (round to the first with wrap); None at the end without wrap."""
        if not self.songs:
            return None
        if self.at + 1 >= len(self.order):
            if not wrap:
                return None
            self.at = 0
        else:
            self.at += 1
        return self.song

    def previous(self):
        if not self.songs:
            return None
        self.at = max(0, self.at - 1)
        return self.song

    def after_song_end(self):
        """What follows a song that played to its end: the song to play, or None to stop and go back to the list."""
        if self.song_end == SONG_END_REPEAT_SONG:
            return self.song
        if self.song_end == SONG_END_LIST:
            return None
        return self.next(wrap=self.song_end == SONG_END_REPEAT_CD)


__all__ = ["TITLE_CHOICES", "TITLE_WORDS", "disc_entry", "song_info", "title_text", "AUDIO_EXTS", "CDA_EXT", "SONG_END_CHOICES", "SONG_END_WORDS", "SCREEN_CHOICES", "SCREEN_WORDS", "next_choice", "is_song", "is_cd_track",
           "folder_songs", "drive_root", "disc_tracks", "songs_for", "albums_under", "read_cda", "disc_id", "disc_id_for", "album_name",
           "album_cover_path", "read_discs", "remember_disc", "disc_cover_path", "cover_path_for", "PlayOrder", "PREVIOUS_RESTARTS_AFTER_MS"]
