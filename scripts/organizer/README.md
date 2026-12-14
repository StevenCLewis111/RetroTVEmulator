# R.TV.E Media Organizer

Gets your videos and music ready for the [Retro TV Emulator](https://github.com/StevenCLewis111/RetroTVEmulator): proper
names, the folder layout it expects, and converting what it can't play.

The Organize page: open a folder, switch on the steps you want, and press Start.

- **Rename**: clean names (`Show S01E05`, `Movie (Year)`), captions and extras renamed with their video.
- **Convert**: everything that isn't mp4 becomes mp4 (up to the size you pick), several at once on every graphics
  card and the processor when the computer can handle it.
- **Sort**: shows into `Show\Show Season 1`, movies into folders, series, genres, ratings.
- **Clean up**: pictures, captions, metadata and text files go to your delete folder; whatever you don't pick comes along.

Every file shows with its resolution, length, size and type, and a **Changes** column with the new name and place.
Double-click to change anything; type one new name in a series and it offers to fill in the rest. No AI is used:
names come from the files, TVmaze, Wikipedia/Wikidata, TMDB (with your key) and an offline IMDb title list.

The Scrapers page finds what the emulator shows with your files:

- **Games**: box art from Libretro Thumbnails for every console or one, kept as `assets/images/boxart/<CONSOLE>/<game name>.png`.
- **Videos**: posters from TMDB (with your key) and TVmaze, kept as `assets/images/boxart/DVDs/<video name>.png`.
- **Music**: CD covers for the emulator's CD player from MusicBrainz and the Cover Art Archive (no key): a backed-up CD (a
  folder of songs) is kept as `assets/images/boxart/CDs/<folder name>.png`, a real CD in a drive is found by its disc ID.
- **Captions**: caption files from SubDL (with your key), kept beside the video with its name. Each one is heard against
  its video: the wrong ones are deleted, and one that runs late or at another frame rate has its times put right.

Start Scan takes only what surely is the file's own; Search By Hand shows the matches with their picture, and adds a
picture of your own or renames the file (its cover follows). Keys go in `assets/data/organizer/config/.env`:
`TMDB_API_KEY=...` and `SUBDL_API_KEY=...`.

It is part of the Retro TV Emulator (scripts/organizer) and opens only from the emulator's tray: **Media Organizer**.
Its settings and logs live in the emulator's assets/data/organizer, it uses the emulator's own ffmpeg, and it updates
with the emulator.
