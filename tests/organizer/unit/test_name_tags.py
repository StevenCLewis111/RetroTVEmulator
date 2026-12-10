"""Every kind of release tag Steve listed comes out of the name; real titles stay whole."""
import pytest
from tools.name_tags import strip_release

VIDEO = [
    # source and rip type
    ("Inception.2010.WEB-DL.mkv", "Inception"), ("Inception 2010 WEBRip", "Inception"), ("Inception.BluRay", "Inception"),
    ("Inception.BDRip.XviD", "Inception"), ("Inception.BRRip", "Inception"), ("Inception DVDRip", "Inception"),
    ("Inception.HDTV.x264", "Inception"), ("Inception.2010.CAM", "Inception"), ("Inception.2010.TS", "Inception"),
    ("Inception.Telesync", "Inception"), ("Inception.2010.SCR", "Inception"), ("Inception.Screener", "Inception"),
    ("Inception.REMUX", "Inception"),
    # resolution
    ("Inception.480p", "Inception"), ("Inception.720p", "Inception"), ("Inception 1080p", "Inception"), ("Inception.2160p", "Inception"),
    ("Inception.4K", "Inception"), ("Inception.8K", "Inception"), ("Inception.2010.SD", "Inception"), ("Inception.2010.HD", "Inception"),
    ("Inception.UHD", "Inception"),
    # video codec
    ("Inception.x264", "Inception"), ("Inception.H.264", "Inception"), ("Inception.AVC", "Inception"), ("Inception.x265", "Inception"),
    ("Inception.H.265", "Inception"), ("Inception.HEVC", "Inception"), ("Inception.AV1", "Inception"), ("Inception.VP9", "Inception"),
    ("Inception.XviD", "Inception"), ("Inception.DivX", "Inception"),
    # dynamic range and color
    ("Inception.HDR", "Inception"), ("Inception.HDR10", "Inception"), ("Inception.HDR10+", "Inception"), ("Inception.2010.DV", "Inception"),
    ("Inception.Dolby.Vision", "Inception"), ("Inception.HLG", "Inception"), ("Inception.2010.SDR", "Inception"),
    ("Inception.10bit", "Inception"), ("Inception.8bit", "Inception"),
    # audio codec and channels
    ("Inception.AAC", "Inception"), ("Inception.AC3", "Inception"), ("Inception.EAC3", "Inception"), ("Inception.DDP5.1", "Inception"),
    ("Inception.DTS", "Inception"), ("Inception.DTS-HD.MA.5.1", "Inception"), ("Inception.TrueHD.7.1.Atmos", "Inception"),
    ("Inception.Atmos", "Inception"), ("Inception.FLAC", "Inception"), ("Inception.MP3", "Inception"), ("Inception.2010.2.0", "Inception"),
    ("Inception.2010.5.1", "Inception"), ("Inception.2010.7.1", "Inception"),
    # edition and cut
    ("Inception.Extended", "Inception"), ("Inception.Directors.Cut", "Inception"), ("Inception Director's Cut", "Inception"),
    ("Inception.Unrated", "Inception"), ("Inception.2010.Theatrical", "Inception"), ("Inception.IMAX", "Inception"),
    ("Inception.Criterion", "Inception"), ("Inception.Remastered", "Inception"), ("Inception.REPACK", "Inception"),
    ("Inception.PROPER", "Inception"),
    # language and subtitles
    ("Inception.DUAL", "Inception"), ("Inception.MULTI", "Inception"), ("Inception.DUBBED", "Inception"), ("Inception.SUBBED", "Inception"),
    ("Inception.2010.HC", "Inception"), ("Inception.Hardcoded", "Inception"), ("Inception.2010.ENG", "Inception"),
    ("Inception.2010.SPA", "Inception"),
    # release group
    ("Inception.2010.1080p.BluRay.x264-YTS", "Inception"), ("Inception.2010.720p-SPARKS", "Inception"),
    ("Inception.2010.1080p.WEB-DL-RARBG", "Inception"), ("[HorribleSubs] Inception [1080p]", "Inception"),
    ("Inception (2010) [1080p] [YTS.MX]", "Inception"),
    # everything at once
    ("The.Matrix.1999.REMASTERED.2160p.UHD.BluRay.x265.10bit.HDR10+.DTS-HD.MA.7.1-SWTYBLZ", "The Matrix"),
    ("Dune.Part.Two.2024.IMAX.WEB-DL.DDP5.1.Atmos.DV.HDR.H.265-FLUX", "Dune Part Two"),
    ("Mad Max Fury Road 2015 Black and Chrome Edition 1080p BluRay", "Mad Max Fury Road"),
    # real titles that look like tags stay whole
    ("Live Free or Die Hard", "Live Free or Die Hard"), ("Cam", "Cam"), ("Blade.Runner.2049.2017.1080p", "Blade Runner 2049"),
    ("2001.A.Space.Odyssey.1968.1080p", "2001 A Space Odyssey"), ("1917.2019.2160p", "1917"), ("Spider-Man.2002.720p", "Spider-Man"),
    ("Mr. Robot", "Mr. Robot"), ("Extended Family", "Extended Family"), ("Clean Slate", "Clean Slate"), ("Web of Lies", "Web of Lies"),
]

@pytest.mark.parametrize("raw,clean", VIDEO)
def test_video_tags(raw, clean):
    import os
    assert strip_release(os.path.splitext(raw)[0] if raw.endswith(".mkv") else raw) == clean

MUSIC = [
    # bitrate and sample rate
    ("Song Title [320kbps]", "Song Title"), ("Song Title 256kbps", "Song Title"), ("Song Title (192 kbps)", "Song Title"),
    ("Song Title 128kbps", "Song Title"), ("Song Title [V0]", "Song Title"), ("Song Title [V2]", "Song Title"), ("Song Title CBR", "Song Title"),
    ("Song Title VBR", "Song Title"), ("Song Title [16bit 44.1kHz]", "Song Title"), ("Song Title 24bit 96kHz", "Song Title"),
    ("Song Title (192kHz)", "Song Title"),
    # format / codec
    ("Song Title [FLAC]", "Song Title"), ("Song Title ALAC", "Song Title"), ("Song Title (WAV)", "Song Title"), ("Song Title [AIFF]", "Song Title"),
    ("Song Title (MP3)", "Song Title"), ("Song Title [AAC]", "Song Title"), ("Song Title (OGG)", "Song Title"), ("Song Title [OPUS]", "Song Title"),
    ("Song Title (M4A)", "Song Title"),
    # source media
    ("Song Title [CD]", "Song Title"), ("Song Title CDRip", "Song Title"), ("Song Title [WEB]", "Song Title"), ("Song Title (Vinyl)", "Song Title"),
    ("Song Title [LP]", "Song Title"), ("Song Title SACD", "Song Title"), ("Song Title [DAT]", "Song Title"), ("Song Title (Cassette)", "Song Title"),
    # mix and version
    ("Song Title (Remix)", "Song Title"), ("Song Title (Radio Edit)", "Song Title"), ("Song Title [Extended Mix]", "Song Title"),
    ("Song Title (Instrumental)", "Song Title"), ("Song Title (Acapella)", "Song Title"), ("Song Title (Acoustic)", "Song Title"),
    ("Song Title (Live)", "Song Title"), ("Song Title - Live", "Song Title"), ("Song Title (Demo)", "Song Title"),
    ("Song Title (Explicit)", "Song Title"), ("Song Title [Clean]", "Song Title"), ("Song Title (Remastered)", "Song Title"),
    ("Song Title (2011 Remaster)", "Song Title"), ("Song Title - Radio Edit", "Song Title"),
    # everything at once, and real titles
    ("01 - Artist - Song Title (Radio Edit) [320kbps] [FLAC 24bit 96kHz]", "01 - Artist - Song Title"),
    ("Live and Let Die", "Live and Let Die"), ("Clean", "Clean"), ("1999", "1999"), ("Summer of 69", "Summer of 69"),
]

@pytest.mark.parametrize("raw,clean", MUSIC)
def test_music_tags(raw, clean):
    assert strip_release(raw, kind="music") == clean
