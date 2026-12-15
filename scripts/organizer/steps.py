"""steps.py: the Organize page's four steps (Rename, Convert, Sort, Clean up), what each does, and the questions each asks, as plain
data the Organizer menu draws (organizer_organize.py) and the tests read."""
STEPS = ("rename", "convert", "sort", "cleanup")
TITLES = {"rename": "Rename", "convert": "Convert", "sort": "Sort", "cleanup": "Clean up"}
ABOUT = {
    "rename": "Changes what files are called: the junk (1080p, x264, group names) comes out, and you choose what goes in.",
    "convert": "Makes every video and song the type below (an .avi becomes .mp4), and shrinks videos bigger than the Size you pick "
               "(none is ever made bigger). Each copy is checked first; only then does it replace the original. Names stay as they are. "
               "To convert just a few, leave this off and right-click those files.",
    "cleanup": "Finds leftovers next to your videos. They are deleted, or moved to the delete folder if \"Keep deleted files here\" is on. "
               "Scan lists each one in the Changes column so you can change it before Start.",
    "sort": "Moves files into folders. It never changes a file's name. Folders it makes are named after the movie, show or artist.",
}
YES_NO = lambda yes, no: ((True, yes), (False, no))

# WARNING: (section, key, label, choices, hint). Choices are (value, text).
QUESTIONS = {
    "rename": [
        ("Movies", "media.movie_years", "Year in the name?", (("remakes", "Only when two share a name"), ("always", "Always"), ("never", "Never")),
         "Shrek  ·  The Lion King (1994) and The Lion King (2019)"),
        ("Movies", "media.movie_genre_in_name", "Genre in the name?", YES_NO("Yes: Arrival (2016) [Drama]", "No"), ""),
        ("Movies", "media.movie_rating_in_name", "Rating in the name?", YES_NO("Yes: Arrival (2016) [PG-13]", "No"),
         "The rating is looked up online, so this makes the plan slower. A movie with no rating found just has none."),
        ("TV episodes", "media.episode_titles", "Episode title in the name?", YES_NO("Show S01E05 - Title", "Just Show S01E05"), ""),
        ("TV episodes", "media.segments", "Half-episodes (a and b)", (("letter", "S01E01A / S01E01B"), ("part", "S01E01 Part 1 / Part 2")),
         "Two short cartoons in one half-hour (Rugrats, Invader Zim)."),
        ("Music", "media.music_name", "What goes in a song's name?",
         (("artist_song", "Artist - Song"), ("artist_album_song", "Artist - Album - Song")),
         "The album name is only added when the song has one."),
    ],
    "convert": [
        ("", "media.video_to", "Videos become", (("mp4", "mp4"), ("mkv", "mkv"), ("m4v", "m4v")), "mp4 is the safe one for Retro TV."),
        ("", "media.music_to", "Songs become", (("mp3", "mp3"), ("m4a", "m4a"), ("flac", "flac")), ""),
        ("", "organize.size", "Size", (("", "Keep"), ("1080p", "1080p"), ("720p", "720p"), ("480p", "480p")),
         "A video is never made bigger than it is."),
    ],
    "sort": [
        ("Movies", "media.sort_movies", "Movies folder", (("flat", "Just Movies"), ("genre", "By genre"), ("rating", "By rating"), ("year", "By year")),
         "Movies\\Action\\Title  ·  Movies\\PG-13\\Title  ·  Movies\\1999\\Title. The rating is looked up online."),
        ("Movies", "media.movie_folders", "A folder for each movie?", YES_NO("Yes: Movies\\Title\\Title.mp4", "No: Movies\\Title.mp4"), ""),
        ("Movies", "media.group_series", "Movies in a series", YES_NO("Gather them into '<Series> Movies' folders", "Leave my movies where they are"), ""),
        ("Movies", "media.number_series", "Number a series", YES_NO("Yes: 01. Iron Man (in the order they came out)", "No"),
         "Only inside a '<Series> Movies' folder."),
        ("TV Shows", "media.sort_tv", "TV Shows folder", (("flat", "Just TV Shows"), ("genre", "By genre")), "TV Shows\\Comedy\\Show"),
        ("TV Shows", "media.season_folders", "Season folders", (("show", "Show Season 1"), ("plain", "Season 1"), ("padded", "Season 01"), ("short", "S01")), ""),
        ("Music", "media.music_layout", "Music folders", (("album", "Artist \\ Album"), ("artist", "Artist")), ""),
        ("Music", "media.sort_music_genre", "Genre folder above artists?", YES_NO("Yes", "No"), ""),
        ("Extra copies", "organize.duplicates", "Extra copies", YES_NO("Move extras to the delete folder", "Keep them all"),
         "Two files of the same movie, episode or song: the best one stays."),
        ("The list", "organize.only_changes", "Only show changes", YES_NO("Hide what isn't changing", "Show everything"), ""),
    ],
}
QUESTIONS["cleanup"] = [
    ("", "cleanup.images", "Pictures", YES_NO("Clean up: jpg, png, gif, tbn…", "Leave them"), "Posters, covers and thumbnails."),
    ("", "cleanup.captions", "Captions", YES_NO("Clean up: srt, ass, sub, vtt…", "Leave them"), "These also stop following their video."),
    ("", "cleanup.metadata", "Metadata", YES_NO("Clean up: metadata folders and .nfo files", "Leave them"), "Folders like metadata, extrafanart and .actors."),
    ("", "cleanup.text", "Text files", YES_NO("Clean up: .txt", "Leave them"), ""),
    # WARNING: the owner's words, 2026-12-11
    ("", "cleanup.duplicates", "Duplicates", YES_NO("Clean up: the extra copies (the best one stays)", "Leave them"), ""),
]
# WARNING: shown as chosen when the setting says "auto"
DEFAULTS = {"media.music_name": "artist_song"}


def describe(step, get):
    """a few words on what a step is set to (shown next to the buttons)"""
    def pick(key):
        for _, k, _, choices, _ in QUESTIONS[step]:
            if k == key: return dict(choices).get(get(k), "")
        return ""
    if step == "rename":
        bits = ["year " + pick("media.movie_years").lower().split(":")[0]]
        if get("media.movie_genre_in_name"): bits.append("genre")
        if get("media.movie_rating_in_name"): bits.append("rating")
        if get("media.episode_titles"): bits.append("episode titles")
        return "names: " + ", ".join(bits)
    if step == "convert":
        size = get("organize.size")
        return f"everything → {get('media.video_to')}/{get('media.music_to')}" + (f", bigger ones shrunk to {size}" if size else "")
    if step == "cleanup":
        on = [name for key, name in (("images", "pictures"), ("captions", "captions"), ("metadata", "metadata"), ("text", "text files"), ("duplicates", "duplicates")) if get("cleanup." + key)]
        return "removes " + (", ".join(on) if on else "nothing")
    mv, tv = get("media.sort_movies"), get("media.sort_tv")
    return "movies " + {"flat": "all together", "genre": "by genre", "rating": "by rating", "year": "by year"}.get(mv, mv) + \
           ", TV " + {"flat": "all together", "genre": "by genre"}.get(tv, tv)


def shown(get, key):
    """The choice a question shows as picked (a setting of \"auto\" shows its default)."""
    v = get(key)
    return DEFAULTS.get(key, v) if v == "auto" else v
