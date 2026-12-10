"""A messy, download-style library and the names each file should end up with (Retro TV layout, genres off,
years only for remakes, episode titles on, halves as Part 1 / Part 2). Used by run.py with a fake online catalog."""
SHOWS = {
    "dragon ball": ("Dragon Ball", {1: 28, 2: 29, 3: 44, 4: 21, 5: 31}),
    "avatar the last airbender": ("Avatar: The Last Airbender", {1: 20, 2: 20, 3: 21}),
    "avatar": ("Avatar: The Last Airbender", {1: 20, 2: 20, 3: 21}),
    "rugrats": ("Rugrats", {1: 13, 2: 26}),
    "invader zim": ("Invader Zim", {1: 20, 2: 7}),
    "the office": ("The Office", {1: 6, 2: 22}),
    "aaahh real monsters": ("Aaahh!!! Real Monsters", {1: 13, 2: 13}),
    "pokemon": ("Pokémon", {1: 82}),
}
FILMS = {  # title -> (name, year, series, [(name, year) in the series])
    "iron man": ("Iron Man", 2008, "Iron Man", [("Iron Man", 2008), ("Iron Man 2", 2010), ("Iron Man 3", 2013)]),
    "iron man 2": ("Iron Man 2", 2010, "Iron Man", [("Iron Man", 2008), ("Iron Man 2", 2010), ("Iron Man 3", 2013)]),
    "iron man 3": ("Iron Man 3", 2013, "Iron Man", [("Iron Man", 2008), ("Iron Man 2", 2010), ("Iron Man 3", 2013)]),
    "titanic": ("Titanic", 1997, None, []),
    "the karate kid": ("The Karate Kid", 1984, "The Karate Kid", [("The Karate Kid", 1984), ("The Karate Kid Part II", 1986), ("The Karate Kid Part III", 1989)]),
    "the karate kid part ii": ("The Karate Kid Part II", 1986, "The Karate Kid", [("The Karate Kid", 1984), ("The Karate Kid Part II", 1986), ("The Karate Kid Part III", 1989)]),
    "harry potter and the deathly hallows part 1": ("Harry Potter and the Deathly Hallows – Part 1", 2010, None, []),
    "harry potter and the deathly hallows part 2": ("Harry Potter and the Deathly Hallows – Part 2", 2011, None, []),
    "shrek": ("Shrek", 2001, None, []),
    "spider man into the spider verse": ("Spider-Man: Into the Spider-Verse", 2018, None, []),
}
T = "TV Shows"; M = "Movies"
CASES = [
    # (source path under the messy folder, expected path under the library, why)
    (r"Dragon Ball\Episode 97 Final Match Goku vs. Tien.mkv", rf"{T}\Dragon Ball\Dragon Ball Season 3\Dragon Ball S03E40 - DB 3x40.mkv", "absolute number"),
    (r"Dragon Ball\Episode 001 Secret of the Dragon Balls.mkv", rf"{T}\Dragon Ball\Dragon Ball Season 1\Dragon Ball S01E01 - DB 1x1.mkv", "absolute 1"),
    (r"Dragon.Ball.1986.DVDRip\Dragon Ball 029.avi", rf"{T}\Dragon Ball\Dragon Ball Season 2\Dragon Ball S02E01 - DB 2x1.avi", "absolute 029"),
    (r"Avatar\101.mkv", rf"{T}\Avatar - The Last Airbender\Avatar - The Last Airbender Season 1\Avatar - The Last Airbender S01E01 - Av 1x1.mkv", "101 in show folder"),
    (r"Avatar\Season 2\205.mkv", rf"{T}\Avatar - The Last Airbender\Avatar - The Last Airbender Season 2\Avatar - The Last Airbender S02E05 - Av 2x5.mkv", "205 in season folder"),
    (r"Rugrats\Rugrats S01E01A Tommy's First Birthday.mkv", rf"{T}\Rugrats\Rugrats Season 1\Rugrats S01E01 Part 1 - Tommy's First Birthday.mkv", "half a"),
    (r"Rugrats\Rugrats S01E01b Waiter, There's a Baby in My Soup.mkv", rf"{T}\Rugrats\Rugrats Season 1\Rugrats S01E01 Part 2 - Waiter, There's a Baby in My Soup.mkv", "half b"),
    (r"Invader Zim\Invader Zim 1x01a The Nightmare Begins.avi", rf"{T}\Invader Zim\Invader Zim Season 1\Invader Zim S01E01 Part 1 - The Nightmare Begins.avi", "1x01a"),
    (r"The Office\The Office - Pilot.mkv", rf"{T}\The Office\The Office Season 1\The Office S01E00 - Pilot.mkv", "pilot"),
    (r"The.Office.US.S02E03.720p.WEB-DL.x264-GRP\The.Office.US.S02E03.720p.WEB-DL.x264-GRP.mkv", rf"{T}\The Office\The Office Season 2\The Office S02E03 - Of 2x3.mkv", "release folder"),
    (r"Aaahh Real Monsters\aarm_101_the_switch.avi", rf"{T}\Aaahh!!! Real Monsters\Aaahh!!! Real Monsters Season 1\Aaahh!!! Real Monsters S01E01 - RM 1x1.avi", "underscores"),
    (r"Pokemon S01M01.avi", rf"{T}\Pokémon\Pokémon Season 1\Pokémon S01M01.avi", "show movie tag"),
    (r"Iron Man Movies\Iron Man.mkv", rf"{M}\Iron Man Movies\01. Iron Man.mkv", "first film in a series folder"),
    (r"Iron Man Movies\Iron.Man.2.2010.1080p.BluRay.x264-SPARKS.mkv", rf"{M}\Iron Man Movies\02. Iron Man 2.mkv", "second"),
    (r"Iron Man Movies\Iron Man 3 (2013) [1080p] [YTS.MX].mp4", rf"{M}\Iron Man Movies\03. Iron Man 3.mp4", "third, yts tags"),
    (r"Titanic (1997)\Titanic.1997.DVDRip.XviD-CD1.avi", rf"{M}\Titanic\Titanic Part 1.avi", "split cd1"),
    (r"Titanic (1997)\Titanic.1997.DVDRip.XviD-CD2.avi", rf"{M}\Titanic\Titanic Part 2.avi", "split cd2"),
    (r"The Karate Kid Part II (1986)\The.Karate.Kid.Part.II.1986.mkv", rf"{M}\The Karate Kid Movies\02. The Karate Kid Part II.mkv", "sequel named Part II"),
    (r"HP\Harry.Potter.and.the.Deathly.Hallows.Part.1.2010.mkv", rf"{M}\Harry Potter and the Deathly Hallows – Part 1\Harry Potter and the Deathly Hallows – Part 1.mkv", "a film called Part 1"),
    (r"Shrek (2001) (DVDrip) Gigglebox Uploads\Shrek.avi", rf"{M}\Shrek\Shrek.avi", "uploader name"),
    (r"Spiderman Into the Spider Verse (2018)\Spider-Man.Into.the.Spider-Verse.2018.mkv", rf"{M}\Spider-Man - Into the Spider-Verse\Spider-Man - Into the Spider-Verse.mkv", "keeps every letter"),
]
FILMS.update({"kill bill vol 1": ("Kill Bill: Volume 1", 2003, "Kill Bill", [("Kill Bill: Volume 1", 2003), ("Kill Bill: Volume 2", 2004)]),
              "kill bill vol 2": ("Kill Bill: Volume 2", 2004, "Kill Bill", [("Kill Bill: Volume 1", 2003), ("Kill Bill: Volume 2", 2004)])})
CASES += [
    (r"The Office\The.Office.S02E01E02.mkv", rf"{T}\The Office\The Office Season 2\The Office S02E01E02.mkv", "two episodes in one file"),
    (r"The Office\Specials\The Office S00E01.mkv", rf"{T}\The Office\The Office Season 0\The Office S00E01.mkv", "special"),
    (r"Kill Bill\Kill.Bill.Vol.1.2003.1080p.mkv", rf"{M}\Kill Bill Movies\01. Kill Bill - Volume 1.mkv", "volume 1"),
    (r"Kill Bill\Kill Bill Vol. 2 (2004).mp4", rf"{M}\Kill Bill Movies\02. Kill Bill - Volume 2.mp4", "volume 2"),
    (r"Dragon Ball\Dragon Ball - 153 - The End.mkv", rf"{T}\Dragon Ball\Dragon Ball Season 5\Dragon Ball S05E31 - DB 5x31.mkv", "last episode"),
]
