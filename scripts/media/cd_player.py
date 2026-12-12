"""
Owns: the sound of a CD on Channel 03 (owner 2026-12-09: backed-up CDs and real CDs off an optical drive): one VLC player of its own on the DVD engine's VLC (no picture, so nothing of the DVD's picture handling is touched), opening a music file as a file and a real CD's song (D:\\Track03.cda) as cdda:///D:/ with that track; pause, seek, the time, the end of a song, the volume and the mute.
Does not own: which song plays next (cd_audio.PlayOrder), the screens and keys (game_deck.py), the DVD player (the DVD engine in the main script).
"""
import logging
import os

log = logging.getLogger(__name__)
_failed_seen = set()


def _failed_once(where, error):
    """A read of the song player that failed: written once per place and kind of error (these are read every frame)."""
    key = (where, type(error).__name__)
    if key not in _failed_seen:
        _failed_seen.add(key)
        log.warning("[CD] the song player's %s could not be read (it reads 0 / not ended until it can): %s", where, error)


def cdda_source(track_path):
    """('cdda:///D:/', track number) for a real CD's song D:\\Track03.cda; (None, None) for anything else."""
    path = str(track_path)
    name = os.path.basename(path)
    if not name.lower().endswith(".cda"):
        return None, None
    digits = "".join(ch for ch in name if ch.isdigit())
    drive = os.path.splitdrive(path)[0] or path[:2]
    if not digits or not drive:
        return None, None
    return "cdda:///%s/" % drive, int(digits)


class CdPlayer:
    """One song at a time through VLC; `instance` is a vlc.Instance (the DVD engine's), `vlc_module` the vlc module (for its states)."""

    def __init__(self, instance, vlc_module):
        self.vlc = vlc_module
        self.player = instance.media_player_new()
        self.instance = instance
        self.path = None
        self._muted = False
        self._volume = 70

    def play(self, path):
        """Opens and starts the song; False when VLC would not take it."""
        self.path = path
        source, track = cdda_source(path)
        try:
            if source:
                media = self.instance.media_new_location(source)
                media.add_option(":cdda-track=%d" % track)
            else:
                media = self.instance.media_new(str(path))
            self.player.set_media(media)
            ok = self.player.play() == 0
        except Exception as open_error:
            log.warning("[CD] %s could not be opened: %s", path, open_error)
            return False
        self._apply_volume()
        log.info("[CD] playing %s%s", os.path.basename(str(path)), " (track %d of the CD in %s)" % (track, source) if source else "")
        return ok

    def pause(self, paused):
        try:
            self.player.set_pause(1 if paused else 0)
        except Exception as pause_error:
            log.warning("[CD] pause %s failed: %s", paused, pause_error)

    def stop(self):
        try:
            self.player.stop()
        except Exception as stop_error:
            log.warning("[CD] stop failed: %s", stop_error)
        self.path = None

    def release(self):
        self.stop()
        try:
            self.player.release()
        except Exception as release_error:
            log.debug("[CD] release: %s", release_error)

    def time_ms(self):
        try:
            return max(0, int(self.player.get_time() or 0))
        except Exception as read_error:
            _failed_once("time_ms", read_error)
            return 0

    def length_ms(self):
        try:
            return max(0, int(self.player.get_length() or 0))
        except Exception as read_error:
            _failed_once("length_ms", read_error)
            return 0

    def seek_ms(self, ms):
        try:
            length = self.length_ms()
            self.player.set_time(int(max(0, min(ms, length - 1000 if length > 1000 else ms))))
        except Exception as seek_error:
            log.warning("[CD] seek failed: %s", seek_error)

    def ended(self):
        """True once the song has played to its end; a song VLC could not play counts as ended too, so the CD goes on."""
        try:
            state = self.player.get_state()
        except Exception as read_error:
            _failed_once("ended", read_error)
            return False
        return state in (self.vlc.State.Ended, self.vlc.State.Error)

    def failed(self):
        try:
            return self.player.get_state() == self.vlc.State.Error
        except Exception as read_error:
            _failed_once("failed", read_error)
            return False

    def set_volume(self, volume, muted=False):
        """volume is VLC's own number (0 to 200), already worked out from the app's volume and the song's loudness by the main script."""
        self._volume, self._muted = int(volume), bool(muted)
        self._apply_volume()

    def mute(self, muted):
        self._muted = bool(muted)
        self._apply_volume()

    def _apply_volume(self):
        try:
            self.player.audio_set_volume(max(0, min(200, self._volume)))
            self.player.audio_set_mute(self._muted)
        except Exception as volume_error:
            log.debug("[CD] volume: %s", volume_error)


__all__ = ["cdda_source", "CdPlayer"]
