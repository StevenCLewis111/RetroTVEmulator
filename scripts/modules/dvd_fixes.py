"""The DVD player's fixes, kept as shared tools that are off until a disc asks for them. A disc is known by the fingerprint of its own VIDEO_TS.IFO; its entry in DISCS names the tools it needs and their settings. A disc without an entry gets none, and the DVD player runs for it exactly as it does without this file.

A new disc that needs a tool made for another disc: name the tool in the new disc's entry, with its own settings. No other disc changes."""

import ctypes
import hashlib
import logging
import re
import subprocess
import time
from collections import namedtuple

import dvd_buttons
import performance_governor as _gov

log = logging.getLogger(__name__)

# SECTION: The tools
# WARNING: owner 2026-12-28: "certain things only work for the disc we created it for until another disc needs it then we pipeline that new function/job to any disc that needs it in the future vs rebuilding it for every disc": a tool holds no disc's own numbers; those are settings in the disc's entry.
# WARNING: The arrows and Enter go to the disc on its movie titles too (a game disc keeps its button screens there), not only in its menu area.
BUTTONS_IN_TITLES = "buttons_in_titles"
# WARNING: The disc starts at its own beginning (its opening, and the steps that set its game up) in place of VLC's jump to the menu.
START_AT_BEGINNING = "start_at_beginning"
# WARNING: VLC may not grow its read-ahead on this disc: a jump a game makes late grows it to seconds, so VLC reads a whole short clip at once and drops it unplayed at the next jump.
SHORT_CLIPS = "short_clips"
# WARNING: The same with a little room: the read-ahead may grow by 0.4 seconds and no more. With none at all, every small delay of a busy PC has VLC throw away what it has and start its clock over, a hiccup in the sound; a disc of songs cannot have that (The Singing Bee: 41 in one song, 1 with this). In place of SHORT_CLIPS.
SHORT_CLIPS_SMOOTH = "short_clips_smooth"
# WARNING: VLC draws the picked button only in a disc's menu area. The app draws it on the disc's movie titles, with the disc's own picture of it, read from the disc.
DISC_HIGHLIGHT = "disc_highlight"
# WARNING: The same in the disc's menus: VLC draws the picked button there, but takes it away after about 4 seconds. Goes with DISC_HIGHLIGHT.
MENU_HIGHLIGHT = "menu_highlight"
# WARNING: VLC shows only the part of a disc's overlay that is under the picked button, and takes that away too after some seconds. A disc that keeps all its choices in the overlay then shows one of them, and soon none. The app draws the whole overlay, picked button and all, on every screen with buttons, menus too.
WHOLE_OVERLAY = "whole_overlay"
# WARNING: The app reads and draws the disc's subtitles itself, in the language the disc asks for, and has VLC show none. VLC puts a new line up only with a new picture, and a story disc holds one picture for up to a minute while its lines come and go; on movie titles VLC also takes the first language there is. The words of such a game are in its subtitles.
DISC_SUBTITLES = "disc_subtitles"
# WARNING: The app draws a white frame around the picked button, for screens where the disc has no picture of its own to show. Setting `frames`: (title set, clip) -> {button: (left, top, width, height) as parts of the picture}.
FRAME_HIGHLIGHT = "frame_highlight"
# WARNING: The same white frame, at the place the disc itself gives the picked button, on every screen with more than one button (menus too) whose own picture of it the app cannot read. Nothing to set by hand.
FRAME_FROM_DISC = "frame_from_disc"
# WARNING: VLC starts a screen on a button the screen before it asked for, or on one the new screen does not have (the arrows are then dead and Enter does the wrong thing). The app reads the button the disc asks for and points at it.
DISC_FIRST_BUTTON = "disc_first_button"
# WARNING: Goes with DISC_FIRST_BUTTON: a screen made of two clips (one with music, then a still one it waits on) starts on its first button once, not again when its second clip comes up, which put a pick the user had moved back (The Singing Bee: WRONG went back to RIGHT after 11 seconds).
KEEP_PICK = "keep_pick"
# WARNING: The same for a screen whose first button is known by hand. Setting `first_buttons`: (title set, clip) -> (the button, the arrow that goes to it).
FIRST_BUTTON = "first_button"
# WARNING: VLC drops the one picture of a still screen that follows a clip, so the clip's last picture stays up; the app presses an arrow, which brings the screen up. VLC does not always say that it dropped the picture, so the arrow is pressed every time. Setting `still_screens`: {(title, title set): the arrow}; None as the title stands for any title of the set.
SHOW_STILLS = "show_stills"
# WARNING: The app shows the disc's still screens itself, picture and picked button. VLC's video reader keeps the last picture of the clip before a still screen back until the still arrives, shows that, and never shows the still (VLC 3.0.23, avcodec: it is told of the end of the screen with the still itself, and lets go of one picture only).
DRAW_STILLS = "draw_stills"
# WARNING: Goes with DRAW_STILLS: the app also shows the picture of a clip that is one picture with sound under it for some seconds. VLC can miss that one picture without a word, and the last picture of the clip before stays up (The Singing Bee: no RIGHT and WRONG under the picked button of its Karaoke Challenge).
STILL_CLIPS = "still_clips"
# WARNING: Clips that follow one another in one file each start their clock over; VLC then drops the pictures of the next one. The app starts that clip again, which has VLC set its clock anew. Setting `clip_runs`: the title sets with such clips (never one whose clip plays round and round from its start by a jump back: a restart would not let it end).
RESTART_CLIPS = "restart_clips"
# WARNING: VLC names a clip up to a second before the clip before it is over on screen. With RESTART_CLIPS, the clip is started again only once that one has played out; started again at once, the last words before it are cut off.
LET_CLIP_END = "let_clip_end"

# WARNING: The skip-forward key goes to the end of the clip now playing, as SKIP / NEXT does on a DVD remote (a game disc's clips are shorter than the app's 30 second skip, and VLC takes many of them for menus). A screen with buttons is not skipped.
CLIP_SKIP = "clip_skip"
# WARNING: a story disc's titles are pages (short clips, one after the other, with no buttons), which a DVD remote turns with NEXT and PREVIOUS. The rewind and fast-forward buttons turn them here; a screen with buttons is left to the disc.
PAGE_TURN = "page_turn"
# WARNING: Goes with PAGE_TURN: turning the last page of a title jumps to its end, and the title after it starts its clock over before VLC has settled after the jump; VLC then holds the new one still until it has read as far as the old one was (Phantom of Inferno: half a minute and more, with the picks ignored). The app starts the new title again once, which has VLC set its clock anew.
START_AFTER_TURN = "start_after_turn"

# WARNING: How far a clip has played is asked of VLC, not counted from when VLC named it: a jump inside a clip has VLC name it anew, and the count then started over, which held back the buttons that come up late in a clip (Let's Make a Deal: 67 seconds into its opening). With CLIP_SKIP, the skip-forward key goes to where the buttons come up.
COUNT_FROM_DISC = "count_from_disc"

# WARNING: clock-jitter 0: a late jump resets VLC's clock in place of growing the read-ahead (VLC's own default lets it grow by 5000 ms)
_VLC_OPTIONS = {START_AT_BEGINNING: ":no-dvdnav-menu", SHORT_CLIPS: ":clock-jitter=0", SHORT_CLIPS_SMOOTH: ":clock-jitter=400"}

Disc = namedtuple("Disc", "name fixes frames first_buttons still_screens clip_runs", defaults=({}, {}, {}, ()))

# SECTION: The discs
# WARNING: Deal or No Deal: DEAL (1) and NO DEAL (2) after each round, whose first pick is NO DEAL; after the last round Keep Your Case (1) and Switch Your Case (2).
_DEAL_OFFERS = [(vts, cell) for vts in (11, 12, 13) for cell in (2, 3)]
_DEAL_OFFER_BOXES = {1: (0.333, 0.342, 0.334, 0.118), 2: (0.333, 0.547, 0.334, 0.115)}
_DEAL_KEEP_BOXES = {1: (0.104, 0.831, 0.384, 0.082), 2: (0.5125, 0.831, 0.384, 0.082)}

# WARNING: the Scene It? games are built on one game system (Optreve), so they share one set of tools.
_SCENE_IT = frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, SHORT_CLIPS, RESTART_CLIPS, DISC_HIGHLIGHT, DISC_FIRST_BUTTON, CLIP_SKIP})

# VALUES CHANGE HERE: fingerprint: the disc's entry
DISCS = {
    "ca42023732e19e8bed499410247742a2": Disc(
        "Deal or No Deal DVD game",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, SHORT_CLIPS, SHOW_STILLS, RESTART_CLIPS, LET_CLIP_END, FRAME_HIGHLIGHT, FIRST_BUTTON}),
        frames={**{screen: _DEAL_OFFER_BOXES for screen in _DEAL_OFFERS}, (6, 1): _DEAL_KEEP_BOXES},
        first_buttons={(vts, 2): (2, "down") for vts in (11, 12, 13)},
        still_screens={(1, 1): "up"},
        clip_runs=(4,)),
    "3ef22fb9ce39ccbc8de5fa9ce67e8334": Disc(
        "Seinfeld Scene It? The DVD Game",
        _SCENE_IT,
        clip_runs=tuple(range(1, 9))),
    "e9f7d7a005141536f574a64e85dc238a": Disc(
        "Amusement Park (Hirameki)",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, PAGE_TURN})),
    "49be97f8dc71c1dcf8f12257d479baac": Disc(
        "Nickelodeon Scene It? The DVD Game",
        _SCENE_IT,
        clip_runs=tuple(range(1, 8))),
    # WARNING: a movie disc with games in its menus: each question of its photo game is a still screen after a clip, so the photo stayed up in its place.
    "e9f7bfdfe1d41ed4d6433a2b0056d346": Disc(
        "Robots (2005 movie, widescreen)",
        frozenset({SHORT_CLIPS, DRAW_STILLS})),
    # WARNING: the disc's own menu command is its "Are you sure you want to quit?" screen, so it starts at its beginning.
    "5507f81e1d28b51c8c0c6a5821ac8e35": Disc(
        "Lara Croft Tomb Raider: The Action Adventure",
        _SCENE_IT,
        clip_runs=tuple(range(1, 26))),
    "2c4e9f4c54563f9e8b60138bcf5a31a9": Disc(
        "Day of Love (Hirameki)",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, PAGE_TURN})),
    # WARNING: a story disc whose choices and words are all in its overlays, over pictures that stand still for up to a minute.
    "45ed91131755ebef35710e24974d35b4": Disc(
        "Hourglass of Summer (Hirameki)",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, WHOLE_OVERLAY, DISC_SUBTITLES, DRAW_STILLS})),
    # WARNING: a movie disc: its picked button faded out of its menus, its Observation Test opened with none picked, and its DVD-ROM Features page (a movie title with one button) could not be left.
    "b714b4fa60d2432917c215c034c2bb99": Disc(
        "Johnny English (2003 movie)",
        frozenset({WHOLE_OVERLAY, DISC_FIRST_BUTTON, BUTTONS_IN_TITLES})),
    # WARNING: VLC read up to 4 seconds of it ahead, so its choices could be picked before they were on screen, and without that read-ahead it dropped the start of each choice screen (one of the two choices never showed).
    "2b3383aaf0a8ae43d9b8dd28b93115d5": Disc(
        "Let's Make a Deal DVD game",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, SHORT_CLIPS, RESTART_CLIPS, LET_CLIP_END, DISC_HIGHLIGHT, MENU_HIGHLIGHT, DISC_FIRST_BUTTON, CLIP_SKIP, COUNT_FROM_DISC}),
        clip_runs=tuple(range(1, 13))),
    "d72c65c3e91683eb49ac09b6939b294f": Disc(
        "The Singing Bee: The Party Challenge DVD Game",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, SHORT_CLIPS_SMOOTH, RESTART_CLIPS, LET_CLIP_END, DRAW_STILLS, STILL_CLIPS, DISC_HIGHLIGHT, MENU_HIGHLIGHT, DISC_FIRST_BUTTON, KEEP_PICK, CLIP_SKIP, COUNT_FROM_DISC}),
        clip_runs=tuple(range(1, 8))),
    "86aeeb55617ddd0e53a62c847f8956d7": Disc(
        "Phantom of Inferno (Hirameki)",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, WHOLE_OVERLAY, DISC_SUBTITLES, DRAW_STILLS, DISC_FIRST_BUTTON, PAGE_TURN, START_AFTER_TURN})),
    "f7ec4f4b91dbdf2553d1c00e56e8c191": Disc(
        "Tweenies: Messy Time Magic (BBC)",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, SHORT_CLIPS_SMOOTH, RESTART_CLIPS, LET_CLIP_END, DISC_HIGHLIGHT, MENU_HIGHLIGHT, DISC_FIRST_BUTTON, CLIP_SKIP, COUNT_FROM_DISC}),
        clip_runs=tuple(range(1, 23))),
    "7ef76abdcf7f7c42ee367efb7d605e8a": Disc(
        "Wallace & Gromit: The Curse of the Were-Rabbit DVD board game",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, SHORT_CLIPS_SMOOTH, RESTART_CLIPS, LET_CLIP_END, DISC_HIGHLIGHT, DISC_FIRST_BUTTON, CLIP_SKIP, COUNT_FROM_DISC}),
        clip_runs=tuple(range(1, 23))),
    "43256bf1884bbcf460be078f089f2724": Disc(
        "Nickelodeon Scene It? The DVD Game (the small edition)",
        _SCENE_IT,
        clip_runs=(1, 2, 3)),
    # WARNING: owner 2026-12-31 ("set it up based on your knowlege of what it has and what the other discs needed that had the same stuff"): worked out from the disc's own lists of clips and buttons, never played here (its video is protected, so none of it could be read). Every clip starts its clock over (as Deal, Tweenies), sets 3 and 13 have a one-picture screen after a clip (as Deal), and one menu has 11 choices.
    "8e42bb8eaf9639f28c05b86ab364d5a2": Disc(
        "Nick Trivia Challenge (Nick DVD Games)",
        frozenset({BUTTONS_IN_TITLES, START_AT_BEGINNING, SHORT_CLIPS_SMOOTH, SHOW_STILLS, RESTART_CLIPS, LET_CLIP_END, DISC_HIGHLIGHT, MENU_HIGHLIGHT, FRAME_FROM_DISC, DISC_FIRST_BUTTON, CLIP_SKIP, COUNT_FROM_DISC}),
        still_screens={(None, 3): "up", (None, 13): "up"},
        clip_runs=tuple(range(1, 21))),
}

NO_DISC = Disc("", frozenset())

# VALUES CHANGE HERE: seconds after a clip starts before the pick is moved to the disc's first button; VLC reads the clip a little ahead of the picture
_FIRST_BUTTON_DELAY_S = 0.7
# WARNING: 90000 is the DVD clock's ticks in a second, a fixed fact of the disc format. VALUES CHANGE HERE: a clip shorter than 2 seconds is a still screen and is not started again.
_CLIP_MIN_TICKS = 2 * 90000
# VALUES CHANGE HERE: VLC drops a clip's pictures within this long of its start, and the same clip is not started again sooner than this after the last time (a busy PC would never get past it)
_DROPPED_WITHIN_S = 1.5
_RESTART_AGAIN_S = 5.0
# VALUES CHANGE HERE: seconds until the arrow that brings up a still screen is pressed again when the disc did not move on
STILL_AGAIN_S = 1.5
# VALUES CHANGE HERE: seconds after a still screen starts that VLC may take to say the disc waits on it; the clip before it plays its last moment in them
STILL_WAIT_S = 2.0
# VALUES CHANGE HERE: LET_CLIP_END: seconds a clip's sound is behind its first picture, and the longest the next clip waits for it. A clip shorter than CLIP_SHORT_S is not waited for: VLC has read it to its end by then, and it starts 4 seconds late.
CLIP_SOUND_BEHIND_S = 0.35
CLIP_SHORT_S = 3.5
CLIP_ENDS_WITHIN_S = 1.2
# VALUES CHANGE HERE: how long after a clip starts the app looks for its buttons and how often, and how far the picture is behind VLC's reading of the disc
SCREEN_LOOK_S = 2.0
SCREEN_LOOK_EVERY_S = 0.15
# VALUES CHANGE HERE: seconds of a clip that are searched for buttons (dvd_buttons looks at 160 steps of about half a second); after it, a clip with none found takes the arrows and Enter again
BUTTONS_LOOKED_FOR_S = 60.0
PICTURE_BEHIND_S = 0.4
# VALUES CHANGE HERE: how often the app looks that VLC keeps its own subtitles off, and the longest the disc's place is counted on between two steps VLC tells of
SUBTITLES_LOOK_EVERY_S = 0.5
SUBTITLES_COUNT_ON_S = 0.6
# VALUES CHANGE HERE: how long, and how often, the app points at a screen's first button until VLC says it is picked (a busy PC brings the buttons up seconds late)
POINT_FOR_S = 30.0
POINT_EVERY_S = 0.25
# VALUES CHANGE HERE: seconds a still screen may take to decode, and how many of them are kept decoded (one is about 1 MB)
STILL_DECODE_TIMEOUT_S = 10
STILLS_KEPT = 40
# WARNING: VLC writes these lines at every change of the pick and of the screen
_PICKED = re.compile(r"buttonUpdate (?:not done b=(\d+) t=(\d+)|(\d+))")
# WARNING: VLC's own number for a value that is a place (across, down)
_VLC_PLACE = 0xA0
_LENGTH = re.compile(r"- pgc_length=(\d+)")


class DiscScreen:
    """Where the disc is and which button is picked, kept from the lines VLC writes about its own DVD reader (VlcLogReader's thread writes, the main thread reads)."""

    def __init__(self, disc=NO_DISC):
        self.disc = disc
        self.vts = 0
        self.area = 0
        self.cell = 0
        self.button = 0
        self.title = 0
        # WARNING: The arrow that brings up the still screen the disc now waits on, or "", and when it is pressed.
        self.show_again = ""
        self.show_again_due = 0.0
        self.length = 0
        self.end = 0
        self.ends_before = -1
        # WARNING: VLC is dropping the pictures of the clip that just started: the main thread starts it again.
        self.restart_clip = False
        # WARNING: How long after VLC named the clip now playing its first picture came (0 until it has), and so how long the clip before it still plays once VLC has named this one.
        self.picture_after, self.clip_before_plays = 0.0, 0.0
        # WARNING: The clip that was started again last (its title's length, its number in it), and when: a clip is started again once, however busy the PC is.
        self.restarted = None
        self.restarted_at = 0.0
        # WARNING: VLC has read a still screen to its end and waits on it.
        self.still = False
        # WARNING: When the pick is to be moved to the disc's own first button, or 0.
        self.first_due = 0.0
        # WARNING: When the clip now playing started, and a count of the clips so far.
        self.began = 0.0
        self.clips = 0
        # WARNING: The subtitle stream the disc asks for, or -1 before it has.
        self.subtitles, self.subtitles_off = -1, False

    def note_line(self, text):
        if "is called too late" in text:
            if "ignored" in text and self.area in (0, dvd_buttons.TITLES) and self.vts in self.disc.clip_runs and self.length >= _CLIP_MIN_TICKS:
                now, clip = time.monotonic(), (self.length, self.cell)
                if now - self.began < _DROPPED_WITHIN_S and (clip != self.restarted or now - self.restarted_at > _RESTART_AGAIN_S):
                    self.restart_clip, self.restarted, self.restarted_at = True, clip, now
            return
        if text.endswith("Received first picture") and not self.picture_after:
            self.picture_after = time.monotonic() - self.began
            return
        if "dvdnav" not in text:
            return
        length = _LENGTH.search(text)
        if length:
            self.length = int(length.group(1))
            return
        picked = _PICKED.search(text)
        if picked:
            self.button, self.title = int(picked.group(1) or picked.group(3)), int(picked.group(2) or 0)
            return
        if text.endswith("DVDNAV_STILL_FRAME"):
            # WARNING: owner 2026-12-29 (Deal or No Deal: "you have to press enter after the video freezes at the end with no way to know you need to do that"): the arrow was pressed only when VLC had written that the picture was late, 10 of the 25 times in a whole game; the other times the clip stood still.
            self.show_again = self._still_arrow()
            self.still = True
            return
        name, _, value = text.rpartition("=")
        if not value.strip().isdigit():
            return
        if name.endswith("- vtsN"):
            self.vts, self.cell, self.first_due, self.still = int(value), 0, 0.0, False
        elif name.endswith("- domain"):
            self.area = int(value)
        elif name.endswith("- physical_wide"):
            # WARNING: the DVD reader adds a mark (128) to the number when the disc has the subtitles off; the lowest five bits are the stream.
            self.subtitles, self.subtitles_off = int(value) & 0x1F, int(value) > 0x1F
        elif name.endswith("- cell_length"):
            self.end = int(value)
        elif name.endswith("- cell_start"):
            self.ends_before = int(value)
        elif name.endswith("- cellN"):
            self.cell, self.show_again, self.show_again_due, self.restart_clip, self.length = int(value), "", 0.0, False, 0
            self.end, self.ends_before, self.still = 0, -1, False
            self.clip_before_plays, self.picture_after = min(CLIP_ENDS_WITHIN_S, self.picture_after + CLIP_SOUND_BEHIND_S), 0.0
            self.began = time.monotonic()
            self.clips += 1
            self.first_due = self.began + _FIRST_BUTTON_DELAY_S if (self.vts, self.cell) in self.disc.first_buttons else 0.0

    def place(self, title, chapter):
        """The clip now playing as dvd_buttons names it, or None while VLC has not said all of it yet."""
        # WARNING: ends_before is the last of these VLC says of a clip.
        if self.ends_before < 0 or self.area not in (dvd_buttons.TITLES, dvd_buttons.MAIN_MENUS, dvd_buttons.SET_MENUS):
            return None
        return dvd_buttons.Place(self.area, 0 if self.area == dvd_buttons.MAIN_MENUS else self.vts, self.length, self.cell, self.end, self.ends_before, title, chapter,
                                 max(0, self.subtitles) if {WHOLE_OVERLAY, DISC_SUBTITLES} & self.disc.fixes else 0)

    def clip_before_still_plays(self):
        """True while the clip before the one VLC has just named is not over on screen (LET_CLIP_END)."""
        return self.length >= CLIP_SHORT_S * 90000 and time.monotonic() - self.began < self.clip_before_plays

    def _still_arrow(self):
        """The arrow the disc's entry has for a still screen in the title playing now, or in any title of its set; "" when it has none."""
        return self.disc.still_screens.get((self.title, self.vts)) or self.disc.still_screens.get((None, self.vts), "")

    def still_move(self):
        """The arrow that brings up the still screen the disc waits on, again every STILL_AGAIN_S until the disc has moved on; "" when there is none to press now."""
        now = time.monotonic()
        arrow = self.show_again
        if not arrow and not self.still and 0 < self.length < _CLIP_MIN_TICKS and now - self.began >= STILL_WAIT_S:
            # WARNING: owner 2026-12-30 (Deal or No Deal: "when you pick cases to remove and the video of the guy comes up, when that video is done ... the video just freezes"): after his videos VLC holds the still screen's picture for a later time and says that the disc waits only once that has passed, 5 to 8 seconds; the clip before it is over by then.
            arrow = self._still_arrow()
        if not arrow or now < self.show_again_due:
            return ""
        self.show_again_due = now + STILL_AGAIN_S
        return arrow

    def first_button_move(self):
        """The arrow that moves the pick to the button the disc asks for first; "" when it is there already or the screen has none."""
        if not self.first_due or time.monotonic() < self.first_due:
            return ""
        self.first_due = 0.0
        wanted, arrow = self.disc.first_buttons.get((self.vts, self.cell), (self.button, ""))
        return arrow if self.button != wanted else ""

    def frame(self):
        """The box of the picked button on a screen the disc's entry has frames for, or None."""
        return self.disc.frames.get((self.vts, self.cell), {}).get(self.button) if not self.first_due else None


def flush_vlc_log():
    """VLC keeps its log lines back until 4 KB are together, minutes on a quiet screen; this has them written now. The fixes that follow the disc by its log need them at once."""
    # WARNING: Windows-only: VLC's own C library is msvcrt.dll, and flushing "every open file" of it (NULL) writes VLC's log and nothing else of the app's.
    try:
        ctypes.cdll.msvcrt.fflush(None)
    except (AttributeError, OSError) as flush_error:
        log.debug("[DVD FIXES] VLC's log could not be flushed: %s", flush_error)


class _VlcPlace(ctypes.Structure):
    _fields_ = [("across", ctypes.c_int32), ("down", ctypes.c_int32)]


_vlc_core = None


def _core():
    """VLC's inner library, which has the pointer the app's own VLC functions leave out; False when it cannot be used."""
    global _vlc_core
    if _vlc_core is None:
        try:
            core = ctypes.CDLL("libvlccore.dll")
            core.vlc_list_children.restype = ctypes.c_void_p
            core.vlc_list_children.argtypes = [ctypes.c_void_p]
            core.vlc_list_release.argtypes = [ctypes.c_void_p]
            core.var_Type.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            core.var_SetChecked.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, _VlcPlace]
            _vlc_core = core
        except (AttributeError, OSError) as load_error:
            log.info("[DVD FIXES] VLC's pointer cannot be used, so a screen keeps the button VLC picks: %s", load_error)
            _vlc_core = False
    return _vlc_core


def point_at(player, across, down):
    """Points VLC's own DVD pointer at this place of the disc's picture, which picks the button there (it does not press it)."""
    # WARNING: Windows-only (libvlccore.dll). VLC 3 has no public call that picks a button by number or place; it takes the pointer from the "mouse-moved" value of its picture, found here among the player's parts.
    core = _core()
    if not core:
        return False
    parts = core.vlc_list_children(ctypes.cast(player._as_parameter_, ctypes.c_void_p))
    if not parts:
        return False
    told = False
    try:
        # WARNING: VLC 3's list: a type, a count, and where its values are.
        count = ctypes.cast(parts, ctypes.POINTER(ctypes.c_int))[1]
        values = ctypes.cast(ctypes.cast(parts + 8, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        for n in range(count):
            if core.var_Type(values[n], b"mouse-moved") & 0xF0 == _VLC_PLACE:
                told = core.var_SetChecked(values[n], b"mouse-moved", _VLC_PLACE, _VlcPlace(across, down)) == 0 or told
    finally:
        core.vlc_list_release(parts)
    return told


def decode_still(ffmpeg, picture, size):
    """The disc's still picture as red, green, blue bytes of this size, or None."""
    if not ffmpeg or not picture:
        return None
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "mpegvideo", "-i", "pipe:0", "-frames:v", "1",
               "-vf", "scale=%d:%d" % size, "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    try:
        made = _gov.run_heavy_work(command, playing=True, input=picture, capture_output=True, timeout=STILL_DECODE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as decode_error:
        log.info("[DVD FIXES] a still screen could not be decoded: %s", decode_error)
        return None
    if len(made.stdout) != size[0] * size[1] * 3:
        log.info("[DVD FIXES] a still screen could not be decoded: %s", made.stderr.decode("utf-8", "replace").strip()[-200:])
        return None
    return made.stdout


def vlc_options(disc, from_beginning=False):
    """The options VLC is given at the open for this disc's fixes; from_beginning is the DVD menu's Beginning Credits switch."""
    # WARNING: owner 2026-12-29: Beginning Credits is off by default and gives START_AT_BEGINNING to every disc while it is on. The game discs that name START_AT_BEGINNING start there whether it is on or off, since they set their game up there.
    fixes = disc.fixes | {START_AT_BEGINNING} if from_beginning else disc.fixes
    return [option for fix, option in _VLC_OPTIONS.items() if fix in fixes]


def fingerprint(path):
    """The disc's fingerprint, the same for the disc, its backup folder and its .iso; None when it has no readable VIDEO_TS.IFO."""
    ifo = dvd_buttons.read_ifo(dvd_buttons.video_ts_files(path), "VIDEO_TS.IFO")
    if not ifo.startswith(b"DVDVIDEO-VMG"):
        return None
    # WARNING: the first sector holds the region mask, which backup programs change; it is left out so a backup matches its disc.
    return hashlib.sha256(ifo[dvd_buttons.SECTOR:]).hexdigest()[:32]


def disc_at(path):
    """The entry of the disc at path; NO_DISC for a disc that has none or could not be read."""
    try:
        disc = DISCS.get(fingerprint(path), NO_DISC)
    except Exception as read_error:
        log.info("[DVD FIXES] %s could not be read to look for its fixes, so it gets none: %s", path, read_error)
        return NO_DISC
    if disc.fixes:
        log.info("[DVD FIXES] this is %s: %s", disc.name, ", ".join(sorted(disc.fixes)))
    return disc
