"""Reads the buttons of a DVD's screens from the disc itself (a disc in a drive, a backup folder or an .iso): where each button is, when it comes up, and the disc's own picture of it while it is picked. Used by dvd_fixes for a disc whose fixes ask for it."""

import bisect
import logging
import os
import threading
import time
from collections import namedtuple

log = logging.getLogger(__name__)

# WARNING: fixed facts of the DVD format: the sector size, the size of the picture (NTSC; PAL has 576 lines), and the ticks in a second of its clock.
SECTOR = 0x800
PICTURE_SIZE = (720, 480)
_TICKS = 90000
_NAV_PCI = b"\0\0\1\xbf\x03\xd4\x00"
_NAV_DSI = b"\0\0\1\xbf\x03\xfa\x01"
_END_OF_CELL = 0x3FFFFFFF
_MAX_FOLDER_BYTES = 256 * 1024
_MAX_IFO_BYTES = 4 * 1024 * 1024
# VALUES CHANGE HERE: how many half-second steps of a clip are looked at for its first button, and how many of the steps after it for its picture
_MAX_STEPS = 160
_PICTURE_STEPS = 3
_MAX_STEP_SECTORS = 2048
# WARNING: the DVD format's number for the first subtitle stream of a disc.
_FIRST_OVERLAY = 0x20
# VALUES CHANGE HERE: seconds of subtitles made ready ahead of the picture, seconds they are kept after it, and how often the reader looks for the next one
_LINES_AHEAD_S = 20.0
_LINES_KEPT_S = 5.0
_LINES_LOOK_S = 0.1
# WARNING: the MPEG-2 marks of the start of a picture and of a video part of a sector
_PICTURE_START = b"\0\0\1\0"
_VIDEO_PART = b"\0\0\1\xe0"

# WARNING: picture: (left, top, width, height, RGBA bytes), or None for a button the disc shows nothing for
# WARNING: picks: the button pressing this one picks for the next screen, or 0
Button = namedtuple("Button", "box picture picks")
# WARNING: after: seconds into the clip before the buttons come up; size: the disc's picture size; first: the button the disc asks to be picked first, or 0 when it leaves the pick as it is
# WARNING: overlay: the disc's whole overlay as a picture like a button's, in the colours it has while nothing is picked; None unless it was asked for
# WARNING: before: seconds the clip before this one in its program chain runs, 0 for the first; only read when the overlay was asked for
# WARNING: at: sectors into the clip where the buttons come up
Screen = namedtuple("Screen", "after size buttons first overlay before at", defaults=(None, 0.0, 0))
# WARNING: VLC's DVD reader numbers the parts of a disc so: its movie titles, its main menu area, and the menus of one title set.
TITLES, MAIN_MENUS, SET_MENUS = 2, 4, 8
# WARNING: Which clip of the disc is playing, from what VLC says of it: the area, title set, its program chain's running time in ticks, the clip's number in that chain, the sector it ends before and the sum of those of the clips before it, and the title and chapter (0 when VLC has none: many clips of a game disc have no chapter).
# WARNING: overlays: which of the disc's subtitle streams the disc shows here (its languages); 0 for a disc whose fixes do not ask.
Place = namedtuple("Place", "area vts length cell end ends_before title chapter overlays", defaults=(0,))


def _u16(data, at):
    return int.from_bytes(data[at:at + 2], "big")


def _u32(data, at):
    return int.from_bytes(data[at:at + 4], "big")


def _iso_entries(fh, lba, size):
    """The entries of one ISO 9660 folder: upper-case name -> (first sector, bytes)."""
    fh.seek(lba * SECTOR)
    data = fh.read(min(size, _MAX_FOLDER_BYTES))
    entries, at = {}, 0
    while at < len(data):
        length = data[at]
        if length == 0:
            at = (at // SECTOR + 1) * SECTOR
            continue
        if at + 33 > len(data):
            break
        name = data[at + 33:at + 33 + data[at + 32]].decode("ascii", "replace").upper().split(";")[0]
        entries[name] = (int.from_bytes(data[at + 2:at + 6], "little"), int.from_bytes(data[at + 10:at + 14], "little"))
        at += length
    return entries


def _iso_video_ts(path):
    with open(path, "rb") as fh:
        fh.seek(16 * SECTOR)
        volume = fh.read(SECTOR)
        if len(volume) < 190 or volume[1:6] != b"CD001":
            return {}
        root = _iso_entries(fh, int.from_bytes(volume[158:162], "little"), int.from_bytes(volume[166:170], "little"))
        if "VIDEO_TS" not in root:
            return {}
        return {name: (path, lba * SECTOR, size) for name, (lba, size) in _iso_entries(fh, *root["VIDEO_TS"]).items()}


def _folder_video_ts(path):
    folder = str(path)
    if len(folder.rstrip("\\/")) == 2 and folder[1:2] == ":":
        folder = folder[0] + ":\\"
    if os.path.isfile(folder):
        folder = os.path.dirname(folder)
    for name in os.listdir(folder):
        if name.upper() == "VIDEO_TS" and os.path.isdir(os.path.join(folder, name)):
            folder = os.path.join(folder, name)
            break
    found = {}
    # WARNING: scandir has each file's size from the folder itself; asking file by file (a disc has up to 300) took over 20 seconds on a busy PC, so the disc opened without its fixes.
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.upper().endswith((".IFO", ".VOB")):
                found[entry.name.upper()] = (entry.path, 0, entry.stat().st_size)
    return found


def video_ts_files(path):
    """The files of the disc at path: upper-case name -> (the file to open, where it starts in that file, bytes)."""
    return _iso_video_ts(path) if os.path.splitext(str(path))[1].lower() == ".iso" else _folder_video_ts(path)


def read_ifo(files, name):
    """One .IFO file of the disc, or b"" when it has none or it is far too big to be one."""
    if name not in files or files[name][2] > _MAX_IFO_BYTES:
        return b""
    whole, start, size = files[name]
    with open(whole, "rb") as fh:
        fh.seek(start)
        return fh.read(size)


class _Video:
    """The video of one part of the disc, read by its own sector numbers across its .VOB files."""

    def __init__(self, files, names):
        self._parts = []
        for name in names:
            found = files.get(name)
            if found is None:
                break
            self._parts.append((open(found[0], "rb"), found[1], found[2] // SECTOR))

    def read(self, sector, count=1):
        for fh, start, sectors in self._parts:
            if sector < sectors:
                fh.seek(start + sector * SECTOR)
                return fh.read(SECTOR * min(count, sectors - sector))
            sector -= sectors
        return b""

    def close(self):
        for fh, _start, _sectors in self._parts:
            fh.close()


def _rgb(palette, index):
    """One colour of the disc's 16 (kept as brightness, red and blue difference) as red, green, blue."""
    y, cr, cb = palette[index * 4 + 1], palette[index * 4 + 2] - 128, palette[index * 4 + 3] - 128
    y = 1.164 * (y - 16)
    return tuple(max(0, min(255, round(v))) for v in (y + 1.596 * cr, y - 0.813 * cr - 0.391 * cb, y + 2.018 * cb))


def _unreadable(pack, start):
    """True for a part of the disc that is marked protected: the app reads none of it, and what would have been drawn from it is left to VLC (or to a white frame)."""
    return bool(pack[start + 6] & 0x30)


def _overlay_bytes(sectors, stream=0):
    """The first whole overlay picture of one of the disc's subtitle streams in these sectors, or b""."""
    data, wanted = b"", 0
    for at in range(0, len(sectors) - SECTOR + 1, SECTOR):
        pack = sectors[at:at + SECTOR]
        start = 14 + (pack[13] & 7)
        if pack[start:start + 4] != b"\0\0\1\xbd" or _unreadable(pack, start):
            continue
        body = start + 9 + pack[start + 8]
        end = start + 6 + _u16(pack, start + 4)
        if pack[body] != _FIRST_OVERLAY + stream:
            continue
        data += pack[body + 1:end]
        wanted = wanted or _u16(data, 0)
        if wanted and len(data) >= wanted:
            return data[:wanted]
    return b""


def _video_bytes(sectors):
    """The video in these sectors, without the disc's own wrapping; b"" when any of it is protected."""
    parts = []
    for at in range(0, len(sectors) - SECTOR + 1, SECTOR):
        pack = sectors[at:at + SECTOR]
        start = 14 + (pack[13] & 7)
        if pack[start:start + 4] == _VIDEO_PART:
            if _unreadable(pack, start):
                return b""
            parts.append(pack[start + 9 + pack[start + 8]:start + 6 + _u16(pack, start + 4)])
    return b"".join(parts)


def _overlay(data):
    """The overlay as (left, top, width, rows of colour numbers 0 to 3), or None."""
    if len(data) < 4:
        return None
    at, area, fields = _u16(data, 2), None, None
    end = _u16(data, at + 2) if at + 4 <= len(data) else 0
    stop = end if end > at else len(data)
    at += 4
    while at < stop:
        command = data[at]
        at += 1
        if command in (3, 4):
            at += 2
        elif command == 5:
            b = data[at:at + 6]
            area = ((b[0] << 4) | (b[1] >> 4), (b[3] << 4) | (b[4] >> 4), ((b[1] & 15) << 8) | b[2], ((b[4] & 15) << 8) | b[5])
            at += 6
        elif command == 6:
            fields = (_u16(data, at), _u16(data, at + 2))
            at += 4
        elif command not in (0, 1, 2):
            break
    if area is None or fields is None:
        return None
    left, top, right, bottom = area
    width, rows = right - left + 1, []
    places = [fields[0] * 2, fields[1] * 2]

    def nibble(place):
        value = data[place >> 1] if place >> 1 < len(data) else 0
        return value & 15 if place & 1 else value >> 4

    for line in range(bottom - top + 1):
        place, row = places[line & 1], bytearray()
        while len(row) < width:
            code = nibble(place)
            place += 1
            for smallest in (0x4, 0x10, 0x40):
                if code >= smallest:
                    break
                code = (code << 4) | nibble(place)
                place += 1
            run = code >> 2
            row += bytes([code & 3]) * (min(run, width - len(row)) if run else width - len(row))
        places[line & 1] = place + (place & 1)
        rows.append(bytes(row))
    return left, top, width, rows


def _overlay_colours(data):
    """The colours and see-through values the overlay itself has, written as the disc writes a picked button's."""
    at, colours, alphas = _u16(data, 2) + 4, 0, 0
    while at < len(data):
        command = data[at]
        at += 1
        if command == 3:
            colours = _u16(data, at)
        elif command == 4:
            alphas = _u16(data, at)
        elif command not in (0, 1, 2, 5, 6):
            break
        at += {3: 2, 4: 2, 5: 6, 6: 4}.get(command, 0)
    return colours << 16 | alphas


def _button_picture(box, colours, overlay, palette, clear=False):
    """The disc's own picture of a picked button: the overlay inside its box, in the colours the disc gives a picked button; None when nothing of it can be seen, unless clear asks for that too."""
    if overlay is None:
        return None
    left, top, width, rows = overlay
    x0, y0, x1, y1 = max(box[0], left), max(box[1], top), min(box[2], left + width - 1), min(box[3], top + len(rows) - 1)
    if x1 < x0 or y1 < y0:
        return None
    pixels = []
    for number in range(4):
        alpha = (colours >> (4 * number)) & 15
        pixels.append(bytes(_rgb(palette, (colours >> (16 + 4 * number)) & 15) + (alpha * 17,)))
    if not clear and all(pixel[3] == 0 for pixel in pixels):
        return None
    used, out = set(), bytearray()
    for y in range(y0, y1 + 1):
        cut = rows[y - top][x0 - left:x1 - left + 1]
        used.update(cut)
        out += b"".join([pixels[number] for number in cut])
    if not clear and all(pixels[number][3] == 0 for number in used):
        return None
    return x0, y0, x1 - x0 + 1, y1 - y0 + 1, bytes(out)


def _button_picked_by(step):
    """The button one step of the disc's program picks; 0 for a step that picks none, or one worked out while the game runs."""
    if step[0] >> 5 != 2 or step[0] & 15 != 6 or not step[0] & 16 or step[1] >> 4 & 7:
        return 0
    return step[4] >> 2


def _buttons_in(pack):
    """The buttons one navigation pack of the disc names: [(box, colour group, the button it picks)], the colours of its groups, and the button it forces; ([], (), 0) when it names none."""
    at = pack.find(_NAV_PCI)
    if at < 0:
        return [], (), 0
    info = at + 7 + 0x60
    if not _u16(pack, info) & 3:
        return [], (), 0
    colours = [_u32(pack, info + 22 + group * 8) for group in range(3)]
    buttons = []
    for number in range(min(36, pack[info + 17] & 63)):
        b = pack[info + 46 + number * 18:info + 46 + number * 18 + 18]
        buttons.append((((b[0] & 63) << 4 | b[1] >> 4, (b[3] & 63) << 4 | b[4] >> 4, (b[1] & 3) << 8 | b[2], (b[4] & 3) << 8 | b[5]), b[0] >> 6, _button_picked_by(b[10:18])))
    return buttons, colours, pack[info + 20] & 63


def _overlay_times(data):
    """When an overlay comes up and goes, in seconds after its own time; the second is None for one that stays until the next."""
    up, gone, at = 0.0, None, _u16(data, 2)
    while at + 4 < len(data):
        when, following, command = _u16(data, at) * 1024 / _TICKS, _u16(data, at + 2), data[at + 4]
        if command in (0, 1):
            up = when
        elif command == 2:
            gone = when
        if following <= at:
            break
        at = following
    return up, gone


def _seen_part(overlay, colours, palette):
    """The part of an overlay that can be seen, as a picture like a button's, or None."""
    left, top, width, rows = overlay
    seen = [colours >> (4 * number) & 15 for number in range(4)]
    clear = bytes(number for number in range(4) if not seen[number])
    used = [y for y, row in enumerate(rows) if row.strip(clear)]
    if not used:
        return None
    x0 = min(width - len(rows[y].lstrip(clear)) for y in used)
    x1 = max(len(rows[y].rstrip(clear)) for y in used)
    flat = b"".join(row[x0:x1] for row in rows[used[0]:used[-1] + 1])
    pixels = [_rgb(palette, colours >> (16 + 4 * number) & 15) + (seen[number] * 17,) for number in range(4)]
    out = bytearray(len(flat) * 4)
    for part in range(4):
        out[part::4] = flat.translate(bytes(pixel[part] for pixel in pixels) + bytes(252))
    return left + x0, top + used[0], x1 - x0, used[-1] - used[0] + 1, bytes(out)


class TitleSubtitles:
    """One subtitle stream of the title now playing, read from the disc a little ahead of the picture by follow() on its own thread; the main thread asks for the line at a place."""

    def __init__(self, video, cells, stream, palette, size):
        self._video, self._cells, self._stream, self._palette = video, cells, stream, palette
        self.size = size
        self.sectors = sum(last - first + 1 for first, last in cells)
        # WARNING: the disc's half-second steps read so far: where each starts (sectors into the title) and when (seconds into it).
        self._places, self._times = [], []
        self._lines = []
        self._now = 0.0
        self._closed = threading.Event()

    def close(self):
        self._closed.set()

    def time_at(self, part):
        """The time (seconds) of a place in the title (0.0 to 1.0), or None while that place is not read yet."""
        step = bisect.bisect_right(self._places, part * self.sectors) - 1
        return self._times[step] if 0 <= step < len(self._times) else None

    def line_at(self, now):
        """The subtitle up at this time: (its number, its picture), or None."""
        self._now = now
        for number in range(bisect.bisect_right(self._lines, now, key=lambda line: line[0]) - 1, -1, -1):
            start, end, _data, picture = self._lines[number]
            # WARNING: a line without an end of its own stays until the next one.
            return (number, picture) if picture and (end is None or now < end) else None
        return None

    def follow(self):
        """Reads the title from its start, then makes each line's picture shortly before it is due, until close()."""
        try:
            for _step in self._read():
                self._make_ready()
                if self._closed.is_set():
                    return
            while not self._closed.wait(_LINES_LOOK_S):
                self._make_ready()
        except (OSError, IndexError, ValueError) as read_error:
            log.info("[DVD FIXES] the disc's subtitles could not be read: %s", read_error)
        finally:
            self._video.close()

    def _make_ready(self):
        for line in self._lines:
            if line[0] > self._now + _LINES_AHEAD_S:
                break
            due = line[0] > self._now - _LINES_KEPT_S or line[1] is None or line[1] > self._now
            if due and line[3] is None:
                overlay = _overlay(line[2])
                line[3] = overlay and _seen_part(overlay, _overlay_colours(line[2]), self._palette) or False
            elif not due and line[3]:
                line[3] = None

    def _read(self):
        before, seconds, data, came = 0, 0.0, b"", 0.0
        for first, last in self._cells:
            sector = first
            while sector <= last:
                pack = self._video.read(sector)
                pci, dsi = pack.find(_NAV_PCI), pack.find(_NAV_DSI)
                if pci < 0 or dsi < 0:
                    break
                starts, ends, size = _u32(pack, pci + 7 + 12), _u32(pack, pci + 7 + 16), _u32(pack, dsi + 7 + 8) + 1
                self._times.append(seconds)
                self._places.append(before + sector - first)
                step = self._video.read(sector, min(size, _MAX_STEP_SECTORS))
                for at in range(0, len(step) - SECTOR + 1, SECTOR):
                    part = step[at:at + SECTOR]
                    body = 14 + (part[13] & 7)
                    if part[body:body + 4] != b"\0\0\1\xbd":
                        continue
                    text = body + 9 + part[body + 8]
                    if part[text] != _FIRST_OVERLAY + self._stream:
                        continue
                    if part[body + 7] >> 6:
                        # WARNING: the time a part is to be shown, kept as 33 bits spread over five bytes.
                        t = part[body + 9:body + 14]
                        shown = (t[0] >> 1 & 7) << 30 | t[1] << 22 | t[2] >> 1 << 15 | t[3] << 7 | t[4] >> 1
                        data, came = b"", seconds + (shown - starts) / _TICKS
                    data += part[text + 1:body + 6 + _u16(part, body + 4)]
                    if len(data) >= 4 and len(data) >= _u16(data, 0):
                        up, gone = _overlay_times(data)
                        self._lines.append([came + up, None if gone is None else came + gone, data[:_u16(data, 0)], None])
                        data = b""
                seconds += max(0, ends - starts) / _TICKS
                sector += size
                yield
            before += last - first + 1


class DiscButtons:
    """The buttons of every screen of one disc, each screen read once, when it first comes up."""

    def __init__(self, path, whole_overlay=False):
        self._files = video_ts_files(path)
        self._whole = whole_overlay
        self._ifos = {}
        self._screens = {}
        self._titles = self._read_titles(read_ifo(self._files, "VIDEO_TS.IFO"))

    @staticmethod
    def _read_titles(ifo):
        """The disc's titles: number -> (title set, the title's number in it)."""
        at = _u32(ifo, 0xC4) * SECTOR
        return {n + 1: (ifo[at + 8 + n * 12 + 6], ifo[at + 8 + n * 12 + 7]) for n in range(_u16(ifo, at))} if ifo else {}

    def _ifo(self, vts):
        if vts not in self._ifos:
            self._ifos[vts] = read_ifo(self._files, "VTS_%02d_0.IFO" % vts if vts else "VIDEO_TS.IFO")
        return self._ifos[vts]

    def _part(self, ifo, ttn, chapter):
        """Where a chapter of a title starts: the place of its program chain in the .IFO."""
        table = _u32(ifo, 0xC8) * SECTOR
        if not 1 <= ttn <= _u16(ifo, table):
            return 0
        entry = table + _u32(ifo, table + 8 + (ttn - 1) * 4) + (chapter - 1) * 4
        chains = _u32(ifo, 0xCC) * SECTOR
        chain = _u16(ifo, entry)
        return chains + _u32(ifo, chains + 12 + (chain - 1) * 8) if 1 <= chain <= _u16(ifo, chains) else 0

    @staticmethod
    def _ticks(time_field):
        """A running time as the disc keeps it (hours, minutes, seconds, frames, two digits to a byte) in ticks, as VLC's DVD reader counts it."""
        hours, minutes, seconds, frames = ((b >> 4 & (15 if n < 3 else 3)) * 10 + (b & 15) for n, b in enumerate(time_field))
        return ((hours * 60 + minutes) * 60 + seconds) * _TICKS + frames * (3000 if time_field[3] >> 6 == 3 else 3600)

    @staticmethod
    def _cells(ifo, chain):
        """The clips of one program chain: [(first sector, last sector)]."""
        table = chain + _u16(ifo, chain + 0xE8)
        return [(_u32(ifo, table + n * 24 + 8), _u32(ifo, table + n * 24 + 20)) for n in range(ifo[chain + 3])]

    def _chains(self, place):
        """The program chains of the disc this clip can be in, the likeliest first, and the .IFO they are in. A clip's end is a place on the disc, so there is nearly always one; of several that share a clip, the one the title and chapter name comes first."""
        ifo = self._ifo(0 if place.area == MAIN_MENUS else place.vts)
        if not ifo:
            return [], ifo
        table = _u32(ifo, {MAIN_MENUS: 0xC8, SET_MENUS: 0xD0}.get(place.area, 0xCC)) * SECTOR
        if not table or not _u16(ifo, table):
            return [], ifo
        if place.area != TITLES:
            table += _u32(ifo, table + 12)
        alike = []
        for n in range(_u16(ifo, table)):
            chain = table + _u32(ifo, table + 12 + n * 8)
            if ifo[chain + 3] < place.cell or self._ticks(ifo[chain + 4:chain + 8]) != place.length:
                continue
            cells = self._cells(ifo, chain)
            # WARNING: VLC's DVD reader gives a clip's end as its last sector and one, and adds the same up for the clips before it.
            if cells[place.cell - 1][1] + 1 == place.end and sum(last + 1 for _first, last in cells[:place.cell - 1]) == place.ends_before:
                alike.append(chain)
        if len(alike) > 1 and place.area == TITLES:
            vts, ttn = self._titles.get(place.title, (0, 0))
            named = self._part(ifo, ttn, place.chapter) if vts == place.vts and place.chapter > 0 else 0
            alike.sort(key=lambda chain: chain != named)
        return alike, ifo

    def screen(self, place):
        """The buttons of one clip of the disc, or None when it has none."""
        if place not in self._screens:
            try:
                screen = self._read_screen(place)
                if screen is not None and self._whole:
                    screen = screen._replace(before=self._clip_before(place))
                self._screens[place] = screen
            except (OSError, IndexError, ValueError) as read_error:
                log.info("[DVD FIXES] the buttons of the screen %s could not be read: %s", place, read_error)
                self._screens[place] = None
        return self._screens[place]

    def _clip_before(self, place):
        """How long (seconds) the clip before this one in its program chain runs, or 0 for the first."""
        chains, ifo = self._chains(place)
        if not chains or place.cell < 2:
            return 0.0
        clip = chains[0] + _u16(ifo, chains[0] + 0xE8) + (place.cell - 2) * 24
        return self._ticks(ifo[clip + 4:clip + 8]) / _TICKS

    def subtitles(self, place):
        """The subtitles of the title this clip is in, for the caller to follow() on a thread of its own, or None."""
        try:
            chains, ifo = self._chains(place)
            if not chains:
                return None
            height = 576 if ifo[0x200] >> 4 & 3 else 480
            return TitleSubtitles(_Video(self._files, self._video_names(place)), self._cells(ifo, chains[0]), place.overlays,
                                  ifo[chains[0] + 0xA4:chains[0] + 0xA4 + 64], (720, height))
        except (OSError, IndexError) as read_error:
            log.info("[DVD FIXES] the subtitles of %s could not be read: %s", place, read_error)
            return None

    def still(self, place):
        """The one picture of a still screen as the disc keeps it (MPEG-2), or b"" for a clip that moves."""
        try:
            chains, ifo = self._chains(place)
            if not chains:
                return b""
            first, last = self._cells(ifo, chains[0])[place.cell - 1]
            if last - first >= _MAX_STEP_SECTORS:
                return b""
            video = _Video(self._files, self._video_names(place))
            try:
                sectors = video.read(first, last - first + 1)
            finally:
                video.close()
            picture = _video_bytes(sectors)
            return picture if picture.count(_PICTURE_START) == 1 else b""
        except (OSError, IndexError) as read_error:
            log.info("[DVD FIXES] the still screen %s could not be read: %s", place, read_error)
            return b""

    def known(self, place):
        return place in self._screens

    def ends_at(self, place):
        """How far into its title (0.0 to 1.0) the last moment of a clip is, or None when that is not known. A jump there plays its end, so whatever the disc does after the clip still happens."""
        try:
            chains, ifo = self._chains(place)
            if not chains:
                return None
            sizes = [last - first + 1 for first, last in self._cells(ifo, chains[0])]
            return (sum(sizes[:place.cell]) - 1) / sum(sizes)
        except (OSError, IndexError) as read_error:
            log.info("[DVD FIXES] the end of the clip %s could not be read: %s", place, read_error)
            return None

    def buttons_at(self, place):
        """How far into its title (0.0 to 1.0) the buttons of a clip come up, or None when that is not known."""
        try:
            chains, ifo = self._chains(place)
            screen = self.screen(place)
            if not chains or screen is None:
                return None
            sizes = [last - first + 1 for first, last in self._cells(ifo, chains[0])]
            # WARNING: one sector in, so that rounding never lands in the step before.
            return (sum(sizes[:place.cell - 1]) + screen.at + 1) / sum(sizes)
        except (OSError, IndexError) as read_error:
            log.info("[DVD FIXES] the buttons of the clip %s could not be found: %s", place, read_error)
            return None

    def page_at(self, place, turn):
        """How far into its title (0.0 to 1.0) the clip after this one (turn 1) or before it (turn -1) starts, or None when that is not known. After the last clip it is that clip's end, before the first its start."""
        try:
            chains, ifo = self._chains(place)
            if not chains:
                return None
            sizes = [last - first + 1 for first, last in self._cells(ifo, chains[0])]
            if turn > 0 and place.cell == len(sizes):
                return (sum(sizes) - 1) / sum(sizes)
            to = max(1, place.cell + turn)
            # WARNING: one sector in, so that rounding never lands in the clip before.
            return (sum(sizes[:to - 1]) + 1) / sum(sizes) if to > 1 else 0.0
        except (OSError, IndexError) as read_error:
            log.info("[DVD FIXES] the page beside the clip %s could not be read: %s", place, read_error)
            return None

    def starts_at(self, place):
        """How far into its title (0.0 to 1.0, as VLC counts it) a clip starts, or None when that is not known."""
        if place.cell == 1:
            return 0.0
        try:
            chains, ifo = self._chains(place)
            if not chains:
                return None
            sizes = [last - first + 1 for first, last in self._cells(ifo, chains[0])]
            # WARNING: one sector in, so that rounding never lands in the clip before.
            return (sum(sizes[:place.cell - 1]) + 1) / sum(sizes)
        except (OSError, IndexError) as read_error:
            log.info("[DVD FIXES] the start of the clip %s could not be read: %s", place, read_error)
            return None

    @staticmethod
    def _video_names(place):
        """The .VOB files the clip is in."""
        if place.area == MAIN_MENUS:
            return ["VIDEO_TS.VOB"]
        if place.area == SET_MENUS:
            return ["VTS_%02d_0.VOB" % place.vts]
        return ["VTS_%02d_%d.VOB" % (place.vts, n) for n in range(1, 10)]

    def _read_screen(self, place):
        chains, ifo = self._chains(place)
        if not chains:
            return None
        chain = chains[0]
        first, last = self._cells(ifo, chain)[place.cell - 1]
        palette = ifo[chain + 0xA4:chain + 0xA4 + 64]
        height = 576 if ifo[0x200 if place.area == TITLES else 0x100] >> 4 & 3 else 480
        video = _Video(self._files, self._video_names(place))
        try:
            return self._find_buttons(video, first, last, palette, height, self._picked_at_start(ifo, chain), self._whole, place.overlays)
        finally:
            video.close()

    @staticmethod
    def _picked_at_start(ifo, chain):
        """The button the steps before this screen pick, or 0 when they pick none (or one worked out while the game runs)."""
        steps = _u16(ifo, chain + 0xE4)
        if not steps:
            return 0
        steps += chain
        picked = 0
        for n in range(_u16(ifo, steps)):
            step = ifo[steps + 8 + n * 8:steps + 16 + n * 8]
            if step[0] >> 5 == 2 and step[0] & 15 == 6:
                picked = _button_picked_by(step)
        return picked

    @staticmethod
    def _find_buttons(video, first, last, palette, height, picked, whole=False, stream=0):
        sector, began, steps = first, None, []
        for _step in range(_MAX_STEPS):
            pack = video.read(sector)
            pci, dsi = pack.find(_NAV_PCI), pack.find(_NAV_DSI)
            if pci < 0 or dsi < 0:
                return None
            starts = _u32(pack, pci + 7 + 12)
            began = starts if began is None else began
            size = _u32(pack, dsi + 7 + 8) + 1
            steps.append((sector, size))
            buttons, colours, forced = _buttons_in(pack)
            if buttons:
                break
            sector += size
            if sector > last:
                return None
        else:
            return None
        came_up = sector
        # WARNING: The overlay is in the step the buttons come up in, or a step to either side of it.
        overlay = None
        for _step in range(_PICTURE_STEPS):
            data = _overlay_bytes(video.read(sector, min(size, _MAX_STEP_SECTORS)), stream)
            overlay = _overlay(data)
            if overlay is not None or sector + size > last:
                break
            sector += size
            pack = video.read(sector)
            dsi = pack.find(_NAV_DSI)
            if dsi < 0:
                break
            size = _u32(pack, dsi + 7 + 8) + 1
        if overlay is None and len(steps) > 1:
            data = _overlay_bytes(video.read(steps[-2][0], min(steps[-2][1], _MAX_STEP_SECTORS)), stream)
            overlay = _overlay(data)
        made = [Button(box, _button_picture(box, colours[group - 1], overlay, palette, whole) if group else None, picks) for box, group, picks in buttons]
        everything = _button_picture((0, 0, 720, height), _overlay_colours(data), overlay, palette) if whole and overlay is not None else None
        return Screen((starts - began) / _TICKS, (720, height), made, forced or picked, everything, at=came_up - first)
