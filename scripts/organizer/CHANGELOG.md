# Changelog

Each version's notes are what the Organizer shows you before it updates itself.

## 1.1.65 (2026-12-09)
- New: when you check the suggested names and one is wrong, type the right name and it learns from it: the other suggestions in that show that follow the same wrong pattern are offered again the way you named it. Names you typed yourself are never replaced by a new scan. A pop-up asks whether to rename the rest the learned way, only when that would change something. Pressing Tab to move on learns quietly and asks when you stop.

## 1.1.64 (2026-12-09)
- New: the Organizer learns how you name a show from the renames you type. After one or two it works out which number in the old name is the episode (S01E03, 103, 0216, "Ep 6", the 3rd number...), where the season comes from (the file, its "Season 2" folder, or one fixed season), your show name with year or extra info, your title style and the folder it goes to, and offers the rest of the show that way. Episodes from different places each get their own reading. Two files that would get the same name are left alone.
- Fixed: one padded number (0216) in a Season 2 folder no longer makes the whole folder read as absolute numbers (S01E201, wrong "extra copy" deletes). "Show 0216" in Season 2 is S02E16.
- Fixed: with Sort on and Rename off, files like "104 - Title Four.avi" are sorted under their show, not under their episode title, and wrongly placed files go to the season their name says.

## 1.1.63 (2026-12-09)
- Fixed: the Frame color and Background color sliders in Settings had gone missing (they were squeezed to nothing). They're back, with the Theme label centered beside them. Reset colors is removed.

## 1.1.62 (2026-12-09)
- GitHub now builds the Windows .exe by itself on every update of the repository, tests that it starts, and puts the newest one under Releases -> latest (`.github/workflows/build-exe.yml`).

## 1.1.61 (2026-12-09)
- Settings now has only: Several at once, and Theme. The explanation above the colors, Panel strength, Updates and Always on top are gone (always on top stays as it was). The Theme label now sits centered beside its two sliders, with Reset colors to their right.
- "colour" is now "color" everywhere.
- The updater is gone (new versions come as a zip). Nothing checks for updates, and the rollback and "install from zip" buttons are removed.
- Ready to be made into an .exe: the program finds its pictures and fonts inside the .exe, and keeps settings, logs and lists next to it; the desktop shortcut is skipped when running as an .exe. A trial build (PyInstaller) starts and runs. See BUILD_EXE.md.
- run.bat no longer mentions the removed terminal mode; removed leftover files (old settings backup, known_files.json).

## 1.1.60 (2026-12-09)
- The line under the headings now sits right under them, also when the list is empty (it used to sit a few pixels up, on the headings). The heading height is measured from the list itself.

## 1.1.59 (2026-12-09)
- Settings is now one page, with no tabs: Updates, Several at once, Always on top, and Theme (the colors, which save as you move them; Reset colors puts them back).
- Removed from Settings: Speed and its text, the Log page, the Graphics card choice, Your files / Only these folders, Media library, Movie lookup key, GitHub, and the Save and Open settings file buttons. The Organizer decides these itself: it picks the best graphics card, keeps out of Windows' own folders and works in the folder you pick in Organize, and sorts films into that same folder.
- The processor always helps when it is worth it (the Organizer judges that on this computer), and keeping the computer from running flat out is always on, now at 87% busy (was 80%).

## 1.1.58 (2026-12-09)
- The window now opens at 1270 × 760, and the file list's columns start at the widths from your screenshot (Name 330, Name Changes 163, Resolution 96, Res. Changes 105, Length 65, Size 76, Type 92, Type Changes 156, Note 107).
- It remembers how you leave it: window size and where it sits (kept a moment after you stop dragging it, and again when you close it), and every column width you drag. If the saved place would be off the screen (a monitor unplugged) it keeps the size and picks a place on screen.

## 1.1.57 (2026-12-09)
- The computer is no longer kept flat out. While converting, the Organizer watches how busy the whole processor is. If it stays above 80% for 20 seconds it takes one film fewer (the processor's helper first, then the card running the most), a step every 15 seconds while it stays over, never below one film. Films already running finish; nothing is stopped. It won't try more films at once while the computer is near the limit. Settings → Converting has a switch ("keep the computer under 80% busy", on by default); the limit is `convert.max_load`.
- Films on the graphics cards now use only a quarter of the processor's threads (before: all of them), since the card does the heavy work. This alone lowers the processor load a lot.

## 1.1.56 (2026-12-09)
- Fixed a start/stop loop found in your log: when the computer flipped between busy and calm every few seconds, the Organizer started three films, stopped them ~12 seconds later, and started them again (about 50 times for the same three films) with nothing finishing. Now a busy computer only stops new films from starting; films already running carry on, and more than one only run again after the computer has been calm for 20 seconds. Only a full-screen game pauses a film, and only one that has barely begun.

## 1.1.55 (2026-12-09)
- The heading row keeps its color all the way across: past the last column (and when you slide the list sideways) the strip that went dark now has the heading color.

## 1.1.54 (2026-12-09)
- Films converting at once now sit next to each other in the list: the processor takes films from the front of the line, beside the graphics cards' films, instead of from the far end, so you can watch all the bars together.
- Folders the Organizer opens to show a converting film close again once nothing in them is converting. Only folders with a load bar stay open (folders you opened yourself are left alone).

## 1.1.53 (2026-12-09)
- Fixed: the file list now really opens each film as it starts converting. Its folders open (even ones you never opened), the list scrolls to it, and its load bar shows in the Type Changes column. Before, rows in closed folders (and on Windows, any row, because of upper/lower case in the path) were never found, so nothing showed.

## 1.1.52 (2026-12-09)
- Fixed: while films converted, the status line, big bar and the new per-film bars froze after the first moment (stuck on "1 of 535" and 2%) even though converting carried on fine. They now refresh every second the whole way.

## 1.1.51 (2026-12-09)
- While converting, every film being converted shows its own load bar in the Type Changes column (▰▰▰▱▱▱▱▱ 42%), so with several at once you see all of them. The list scrolls to each film as it starts, opening its folder. A film's bar goes when it finishes. The column is a little wider for it.

## 1.1.50 (2026-12-09)
- Removed the "Cartoons" question from the Sort step. It was left over from the chat assistant and did nothing; shows and films keep the folders you already have.
- More leftover code removed (unused settings and variables).

## 1.1.49 (2026-12-09)
- The program is now only the Organizer. Removed everything left over from the chat assistant: the chat, saved chats, the brain (Ollama / Claude / other AI engines and their settings), voice, command-line mode, the add-on downloader, the hidden Library and Downloads pages, spell check for the chat box, and about 40 assistant "skills" that nothing in the window used. Movies without a TMDB key now get their genre from the offline title list (no AI guess).
- Converting shows only the big bar (no "now loading" line, no per-film bars). The status line says how many are converting at once. The graphics cards now take up to 4 films each, and when a long line of films is waiting the processor helps with any film (the smallest first), not just small ones; each lane is still only kept if it really speeds things up.
- Manual rename: typing one new name in a series fills the rest by each episode's own number, including shows numbered 001, 002 … 150 and half-episodes (S01E01A) without copying your title to every other episode.
- Fixes from the full test run with the brain off: movies recognised from the offline title list, "Iron Man 1/2" resolved (series folders "Iron Man Movies / 01. Iron Man (2008)" with series numbering on), captions, .nfo, pictures and a film's own folder contents travel with it, Sort alone no longer renames a show's folder, accents no longer create a second nested folder.

## 1.1.48 (2026-12-09)
- Found by running the whole program on a made-up library with the AI brain off (names, sorting, converting and clean up, one at a time and all together):
  - Movies are now recognised from the offline title list when there is no online lookup, so "Shrek.2001.DVDRip", "The Dark Knight 2008 BRRip" and the like get named and sorted instead of being left alone.
  - "Iron Man 1" is Iron Man (2008); "Iron Man 2" is no longer confused with "Iron Man 3". With film-series numbering on, they land in "Iron Man Movies" as "01. Iron Man (2008)" and "02. Iron Man 2".
  - A film's captions, .nfo and pictures that share its name are renamed with it. When a film is alone in its folder, the rest of that folder (poster, notes, a metadata folder) goes with it. Clean up only deletes the kinds you pick; everything else now comes along.
  - Sort alone no longer renames a show's folder ("Pokemon" stays "Pokemon"); accents no longer make a second nested folder.
- Converting several at once: speed is now judged from each film's real progress, and the status line says when it is still testing how many at once.

## 1.1.47 (2026-12-09)
- While several films convert at once, each film has its own line and its own bar above the big bar, so no bar jumps between files. A film's line goes when that film is done.
- The brain is OFF by default now (Settings → Brain → Off; this update switches it off once). Renaming, sorting, converting and cleaning up never used it, and with it off nothing starts Ollama or takes graphics memory. Turn it on there if you want to chat.

## 1.1.46 (2026-12-09)
- Faster converting, decided per computer. Start can now convert several films at once. Each graphics card starts with one film, then tries one more at a time and keeps it only if the card's total speed really goes up (by at least 12%); otherwise the extra film is stopped and put back in line, and what the card learned is remembered for next time. If the computer has two Intel adapters that can each convert (such as an Arc card and the processor's own graphics), each gets its own films. The processor also takes the small ones (480p and under) when it has cores to spare.
- It backs off on its own: when the computer gets busy (a game, full-screen video, other programs) it drops to one film, and a film that has only just started is put back in line. A card or adapter that fails on two films in a row is left out for the rest of the run, and its films go to the main card.
- The file list shows every film being converted with its own percent, and the progress line says "3 at once", with the estimated time left counting all of them. An update waits for every running film to finish.
- Settings has a new "Several at once" row: "Decide for this computer" (default) or "One at a time", plus a switch for the processor helping.

## 1.1.45 (2026-12-09)
- Renamed to "R.TV.E Media Organizer" everywhere you see it: the desktop shortcut (the old "Retro TV Emulator Organizer" shortcut is replaced the first time this starts), the messages, the zip name. Zips with either name still update it. The install folder inside the zip keeps its old name on purpose, so unzipping over your current one keeps your settings.

## 1.1.44 (2026-12-09)
- The main title is now "R.TV.E Media Organizer" (the window's title bar too).

## 1.1.43 (2026-12-09)
- Dragging a column's line shows your glossy chrome double arrow as the pointer (Windows).

## 1.1.42 (2026-12-09)
- Resizing a column no longer moves any other column. Each column keeps exactly the width you give it: smaller hides the text that doesn't fit, bigger shows it, and the more you widen, the more the side-to-side slider has to scroll. A narrower window no longer squeezes them either.
- The lines are much easier to grab: the pointer turns into the resize arrow within about 7 pixels of a line, anywhere down its length, and the drag keeps going wherever you move.

## 1.1.41 (2026-12-09)
- The headings are a lighter shade of your theme color, so they stand out from the list below.
- Grabbing a heading's own edge (right beside a line) now lets the column be made narrower, and it stays where you put it. Before, a column couldn't go narrower than it started and sprang back.

## 1.1.40 (2026-12-09)
- Your theme colors are remembered as soon as you stop moving a slider. Before, they were only kept if you pressed "Save colors", so a restart or update went back to the old ones.

## 1.1.39 (2026-12-09)
- The column lines (and the line under the headings) now stop short of the white border around the file list instead of drawing over it.

## 1.1.38 (2026-12-09)
- The column lines run from the top of the headings all the way down, so they divide the heading tabs from each other too. Each line is now the end of its column: drag it left or right to resize the column. Your column widths are remembered.

## 1.1.37 (2026-12-09)
- The column lines now sit exactly on the edge of each column (they were a few pixels to the left, so long names ran over them).

## 1.1.36 (2026-12-09)
- The file list has a line between every pair of columns, and a line side to side under the headings, in the frame color (they change with the theme).

## 1.1.35 (2026-12-09)
- The estimated finish time for the whole batch now shows from the first file (once it is 3% done), marked "a first guess", instead of waiting for a file to finish.

## 1.1.34 (2026-12-09)
- The Organizer no longer freezes when it starts up and asks to pick up where it left off. Checking which files were already finished now happens in the background (it looks inside every file), and the same check is made again as each file comes up, so nothing is converted twice.
- The main tabs are blue again, like the other buttons (not the rainbow picture).

## 1.1.33 (2026-12-09)
- Carrying on after a close no longer redoes work: a file that was already converted or shrunk before the Organizer closed is skipped (before, it could be converted again).
- "More options…" is gone. Everything in it was already in the Rename / Convert / Sort menus except three choices, which moved into Sort: "Movies in a series", "Number a series" and "Cartoons".

## 1.1.32 (2026-12-09)
- The three change columns are now called "Name Changes", "Res. Changes" and "Type Changes".
- Updating while a task is running no longer refuses. It lets the file it's on finish, then stops, installs the update, restarts, and asks whether to pick up where it left off.

## 1.1.31 (2026-12-09)
- The "Will be" column is now called "Changes".
- While Start runs, the file list shows it live: the row being worked on says what is happening ("converting 40%"), finished rows say "done". You can open folders and look around. Renaming, dragging, deleting and the right-click menu are locked until it finishes (Refresh stops it), because the plan is already being carried out.

## 1.1.30 (2026-12-09)
- Refresh sits on the tab row at the right (Organize page only). Folder, Delete folder and Retro TV folder each have an Open… button, all lined up on the right; the "Keep deleted files here" switch sits beside the Delete folder's.

## 1.1.29 (2026-12-09)
- The "Keep deleted files here" switch also covers Clean up files: off deletes them for good, on moves them to the Delete folder; Proceed? says which.
- The switch to the right of the Delete folder is called "Keep deleted files here".
- The slider along the bottom of the file list stops before the one on the right instead of running under it.

## 1.1.28 (2026-12-08)
- Resizing keeps each location box right up against its button (Folder next to Open…, Retro TV folder next to …) instead of leaving a gap.
- The Delete folder has a … button to pick the place, like the Retro TV folder.
- Refresh sits above Open…, both on the right, and starts everything over (after asking): a running task stops and its half-made copy is deleted, prepared changes, the Folder and Delete folder and the step switches are cleared. Only the Retro TV folder stays.
- The Organize / Settings tabs are hidden while a sub-menu covers the page (they can't be clicked then) and come back when it closes.
- Start is greyed out until something is ready to start; Scan is greyed out after a scan until you change a choice that needs a new scan (or Refresh).
- The big load bar shows a sliver the moment Start begins, and it counts the file being converted, so it moves during the first film instead of sitting at 0%.
- Start asks "Proceed?" (Yes / No) when files will be converted: any file converted is deleted (or, with the "Keep deleted files here" switch to the right of the Delete folder, moved there) after its new copy is confirmed good.

## 1.1.27 (2026-12-08)
- Convert has no "What to convert?" choice any more: when it's on, every video becomes the type you pick (an .avi becomes .mp4) and anything bigger than the Size is shrunk. To convert just a few files, leave Convert off and right-click them.

## 1.1.26 (2026-12-08)
- Closing never loses anything: when you reopen after a shut-down in the middle of Start, a sub-menu asks "Pick up where it left off?". Yes carries on; No stops and deletes the half-made copy (originals are only replaced after the copy is checked).
- A file caught mid-move still gets its conversion, and a rename caught half way is put back before anything else.
- Changes in the Will be column that you hadn't started come back the next time you open the Organizer.
- The note about videos left alone now says why in plain words (for example: they are 720p or smaller and "Only big ones" only converts bigger ones), and that All turns them into .mp4 too.

## 1.1.25 (2026-12-08)
- The page fits any window width: the What to do buttons wrap onto a second line instead of running off the edge, and the Scan and Start buttons stay at the right.
- The three places (Folder, Delete folder, Retro TV folder) start at the same spot and end at the same edge.

## 1.1.24 (2026-12-08)
- The file and folder picker (install zip, Open…, Browse…) is now a sub-menu inside the window's border with a centered title, and its list matches the Organize page's.
- New Clean up step (next to Rename, Convert and Sort): switch on pictures, captions, metadata folders (and .nfo files) and .txt files. Scan lists each one going to the delete folder; Start moves them (nothing is deleted for good).

## 1.1.23 (2026-12-08)
- Click a column heading (Name, Resolution, Size…) to sort like File Explorer; click again to reverse. Folders stay first.
- While renaming, Tab keeps the change and drops to the next file down (Shift+Tab goes up).
- The Naming window and the Rename / Convert / Sort windows open as a sub-menu inside the window: they fill the page under the tabs, share the window's own border, and have no dimmed pop-up box. Done goes back. Titles there are centered; rows are tighter so Half-episodes isn't cut off (the list scrolls if the window is short).
- The pointer no longer turns into a hand over buttons: the chrome arrow stays and the button under it highlights.

## 1.1.22 (2026-12-08)
- The Naming window (More options…) and the Rename / Convert / Sort windows now scroll when they are taller than the app window, so nothing runs off the screen.
- Season folders has a fourth choice, S01 (Show Season 1 / Season 1 / Season 01 / S01).
- "Convert the others too?" buttons say what they cover: this folder's own files, or also its subfolders.

## 1.1.21 (2026-12-08)
- The Delete folder is made inside the folder you open (Delete) unless you type another place; it follows each folder you open until you pick your own.
- The Review tab is gone (nothing feeds it without the chat). A skill that asks "Allow this?" now gets a plain Yes / No pop-up.
- The Library tab is gone, and the Library no longer gathers or fetches covers in the background (the Retro TV Emulator will do its own scraping). Tabs now: Organize, Settings.

## 1.1.20 (2026-12-08)
- Publishing to GitHub is gone (publish.bat, the Publish and Check GitHub buttons, the publish skills). The GitHub token box stays, only for downloading updates from a private repo.
- The Chat tab is hidden (the code stays inside, unused). Finishing a plan goes back to the Organize tab.
- "More naming…" is now "More options…".
- Review tab: its words are centered now (the old leading spaces pushed them right); the tab keeps room for the ● that says a plan is waiting. The main tab text is larger and bolder.

## 1.1.19 (2026-12-08)
- Bigger title. Scan and Start sit at the right end of the button row.
- The two toggles under the buttons are gone from the page: "Extra copies" and the new "Only show changes" are in the Sort settings.

## 1.1.18 (2026-12-08)
- Chats survive a shut-down: every note the window showed (plans, progress, results) is saved with the chat and comes back when it reopens, and the assistant is told what happened. A message that never got an answer before the app closed is put back in the message box to send again.
- A Start that was cut off (app closed, computer shut down) is written down; next launch asks "Carry on where it stopped?" and does only what's left.
- The zip no longer carries your settings or logs files, so updating can't overwrite them.
- Click in the Will be box: with a suggested name the cursor goes where you click; with none yet the existing name is highlighted, ready to type over.
- New mouse pointer (the chrome arrow, Windows) and the rainbow bar picture on the main tabs.

## 1.1.17 (2026-12-08)
- Faster conversions: the start-up graphics-card test (made-up picture) said the Arc A380 can't resize, so every film was resized on the processor with the slow lanczos filter and shuttled to the card and back. Real films now try the card's own decode + resize first and only fall back to the processor if that actually fails. The processor fallback uses the faster bicubic resizer.

## 1.1.16 (2026-12-08)
- Organize tab: a side-to-side scroll bar under the file list so every column fits; columns are never squeezed.
- Cleaner screen: the summary and hint rows are gone, and the text line above the list only appears while it has something to say.
- Folder, Delete folder and Retro TV folder sit together at the top, in one aligned block.

## 1.1.15 (2026-12-08)
- Organize tab: Options merged into the page. Row is now Rename / Convert / Sort, More naming, Undo last, Scan (was Suggest names), Start (was Do it). New folder button removed (right-click > New folder here).
- Right-click menus are drawn in the program's theme (Organize and Review) and have **Convert to ▸** a type; for a file it asks whether to convert the rest of its folder too.
- Select several rows and drag them together into a folder.
- The Will be box is always editable: click where you want to type, or select a row and start typing; Enter or clicking away keeps it. It shows only the name unless the file is moved (then the path).
- Both load bars cycle from the start until there is a real percentage. The converting line shows the target type ("X.mkv → MP4"), not just the source name.
- Title centered; the brain text at the top right is gone.

## 1.1.14 (2026-12-08)
- The Organize tree now shows what a conversion will do, even when nothing is renamed: "Will be" shows the new file name ("converted from .avi, shrunk to 720p"), new **Resolution will be** and **Type will be** columns sit next to Resolution and Type, converting rows are colored, and folders say "N to convert".

## 1.1.13 (2026-12-08)

Fixed: "0 suggestions, 823 already right" with Convert on. Files that are only converted in place keep their name and place, so
they were not counted as suggestions and were counted as "already right". The status line now says how many will convert
("0 rename or move suggestions, 37 to convert, 786 already right"), and when some videos aren't mp4 and are left alone it says so and why
("41 other videos aren't .mp4 and stay as they are: "Only big ones" only shrinks videos bigger than 720p. To convert those too, choose
All in Convert."). The Note column no longer says "Retro TV can't play it" about files it can play.

Changed: your saved Convert choice "Only big ones" is changed to "All" once (every video that isn't mp4 becomes mp4, bigger ones are
shrunk to the size, nothing is made bigger). You can pick any other choice again; it is not changed a second time.

## 1.1.12 (2026-12-08)

Fixed: Convert on, 720p, and 0 suggestions with 386p .avi files in the folder. "Bigger than size" only converts videos taller than
the size, and Retro TV plays .avi, so small AVI files were skipped without a word. Now:
- When Convert is on and nothing converts, the plan says why and what to pick ("Nothing was converted: 'Only big ones' only shrinks
  videos bigger than 720p, and none of the 41 videos is. 41 aren't .mp4. To make them .mp4, choose All in Convert").
- Asking the chat for a size ("convert to mp4 at 720p") now fills in **All** (every video that isn't mp4 becomes mp4, big ones are
  shrunk, nothing is made bigger). "bigger than 720p" or "720p or smaller" in your words still pick those instead.
- The choices are named for what they do: Only what can't play, Only big ones, Only small ones, All, with a line under them.

## 1.1.11 (2026-12-08)

New: the load bar cycles while she is looking or thinking and there is nothing to count yet, then fills with the real percentage in
the same place as soon as there is. This is the bar on the Organize tab (looking through a folder, waiting to start Do it), the one
above the chat's message box (while she thinks or uses a skill, and while the Organize tab looks for a chat request), and the one on
the Library tab (looking through your folders before the number of files is known).

## 1.1.10 (2026-12-08)

Changed: the chat no longer acts on its own to rename, sort or convert a media folder. Whatever you ask, the Rename / Convert / Sort
menu opens first with everything it can tell from your words already chosen (the top line says what it filled in), and you confirm or
change it before anything is looked up or moved. This covers your own messages ("sort F:\\Movies by genre and convert to mkv at 720p",
"just convert to mp4", "rename with the rating in the name, no year") and the assistant's own tidy_media, convert_folder and
organize_folder (media) skills. Nothing is saved until you go on, so Cancel leaves every setting as it was. "Just answer in the chat"
turns the menu off for that message.

## 1.1.9 (2026-12-08)

New: the Organize tab has three steps with their own questions: **Rename**, **Convert** and **Sort**. Click one to turn it on and
answer what it asks. A step that is off does nothing, and if all three are off Suggest names won't start.
- Rename: year, genre and rating in movie names; episode titles; half-episodes; what goes in a song's name (artist, album).
- Convert: what to convert, what to (mp4, mkv, m4v / mp3, m4a, flac) and the size. Names never change.
- Sort: Movies by genre, rating or year, a folder for each movie or not, TV Shows by genre, season folder style, music folders,
  extra copies. Sort never changes a file's name, and Rename alone renames a file where it sits.
The chat's "organize…" now asks the same questions instead of guessing from your words. After updating, all three steps start off.

New: right-click > Leave alone on a file or folder (and Stop leaving alone). Converting still works on them.

Changed: a name you type for a movie is remembered, like a show's. A film in a Movies folder whose name only looks like an
episode (The Jungle Book Movies S01E15) is left alone instead of being given a season, and a folder's number ("02. Iron Man 2")
is no longer part of the title.

## 1.1.8 (2026-12-08)

Changed: convert and replace never needs a name. Naming > Renaming > "Never rename" (or Leave alone on a folder, or a file
whose name you kept) makes every file keep its own name and place. It is still converted when you ask, the converted copy
takes the original's place, and the original goes to the delete folder. Nothing is looked up online for those files, so a
down lookup site can't hold it up, and half-made `.converting.mp4` files are no longer read as videos.

Changed: she never regroups or renames on her own now. Off until you turn them on (Naming): turning movies of one series
into "<Series> Movies" folders, numbering them "01. Title", and sorting cartoons into Family and Adult. While off, those
skills aren't even offered to the brain, and an update switches them off once.

## 1.1.7 (2026-12-08)

Fixed: the window froze for good while converting (09:40 today). A Library lookup that found nothing told the Library tab
while it still held the list's lock. The tab waited for the window, and the window waited for that lock to read the list,
so neither moved. Converting kept going behind the frozen window. The Library now tells the tab after letting go,
and only the window's own timer redraws it.

## 1.1.6 (2026-12-08)

The Library reads names with extra bits on them.
- A number in front ("1. Aladdin", "3. Die Hard 3 - Die Hard With A Vengeance"), "Movies" on the end ("Jurassic Park Movies"),
  "Vol..3", "M02", Roman numbers ("Back to the Future II" is Part II), names run together ("Water World" is Waterworld),
  and a sequel's real subtitle ("Hotel Transylvania 3" is "Hotel Transylvania 3: Summer Vacation").
- A year on the folder ("Birds Of Prey (2020)") picks that one. A Cartoons folder picks the cartoon, not the remake.
  A "... Movies" file in a series folder is the first film.
- It never says it's sure of the wrong film of a series: "Bambi II" is never Bambi, "The Hangover II" never the first one.
  "The Watcher" isn't "Watcher", and "Show S0401" files aren't films. Anything it isn't sure of, it asks you.
- The offline title list now has the straight-to-video films too (Bambi II, Cinderella II, Lion King 1½ and the like).
  Your list rebuilds once by itself (a download of about 250 MB), then everything it couldn't name before is checked again.
  Your own picks and fixes are left alone.
- On your library: 124 of the 221 films it couldn't name are now named for sure, before the new list comes in.

## 1.1.5 (2026-12-08)

**It reads the computer when it starts, the way the Retro TV Emulator does.** Borrowed from the emulator: the graphics
cards straight from DirectX (name, maker, dedicated memory, and whether it's a real card or Windows' software stand-in),
its table of graphics chips (family, about the year, and which video formats each decodes in hardware), the processor's
name, its threads and the memory. Then:
- **Every kind of card, not only Intel.** Intel Quick Sync, NVIDIA NVENC and AMD AMF each get a one-second test
  conversion, and so does resizing on the card. Only what works is used; the best one that works is picked. No card that
  works, or no card at all: the processor converts.
- **The card only reads films it can.** An Arc reads AV1 and HEVC itself; an older Intel HD can't read HEVC, so the
  processor reads those and the card still encodes.
- **Fast starts.** The tests run again only when the computer changes (a card, the memory, the processor, the converter's
  build) or after 30 days. Any other start reads what was found last time, in no time.
- **Settings → General → Graphics card** says what was found and what converts ("converts on Intel(R) Arc(TM) A380 Graphics
  with Intel Quick Sync (resizes on the card too), H264/HEVC/AV1"), with **Use the best card that works**, **Processor
  only** and **Check again**. The log says it too, every start.

## 1.1.4 (2026-12-08)

**Converting to 720p stays on the graphics card.** Shrinking a film used to send every picture from the Arc A380 to the
processor to be resized and back again: about 9½ minutes for a 2-hour film. Now the card reads it, resizes it and writes
it, and the picture never leaves the card. If your card or driver can't resize, the first film shows it, and from then on
it resizes on the processor as before (nothing is lost; that film is done the old way).

**Renames first, then conversions.** In a Do it that converts too, every rename and move happens first (seconds), and
the conversions run after. Your folders are tidy right away instead of waiting hours behind the films.

**How long it will take.** While it converts, the Organize tab says which film it's on, how many are left, how fast it
goes and how long it should take: "Converting: 12% of the conversions · Fight Club (1999).mp4 · 3 of 250 · about 4 min
each, about 16 h left · 21× real time". Under that, the film it's on has its own bar beside its name
("now: Fight Club (1999).mp4 ▕████░░░░░▏ 40%"), and the big bar under it is all the files.

## 1.1.3 (2026-12-08)

- The light and the word next to it (ready, thinking, working, done) moved from beside the title to the left side of the
  Chat tab, between the answers and the box you type in, where you're looking when you send something.

## 1.1.2 (2026-12-08)

**Taught by your own renames.** Your move history held 13,114 moves from last night, most of them typed by hand. I traced
7,818 videos from their download names to where you put them, rebuilt those folders and ran the Organizer on them: it now
suggests your names for 85% of them. Most of the rest were old Organizer mistakes you kept (episodes flattened out of their
season folders, "(2)" names), or shows you hadn't got to yet, where the new names are the tidy ones.

**Each show stays where it lives** (Options → Where things go). Before, Suggest names moved everything into its own
TV Shows\… layout, which isn't how your library is laid out, so the suggestions never fit and you used "rename the rest the
same way" instead. Now the names are tidied around each show, the way you did it by hand:
- Show folders lose what the download added: `Reno 911 S01-S06 (2003-)` → `Reno 911`, `Supernatural 2005, Series #78901`
  → `Supernatural`, `Julie.And.The.Phantoms.S01.COMPLETE.720p…` → `Julie And The Phantoms`, `naked and afraid` → `Naked and Afraid`.
- Season folders become `<Show> Season N`, from S01, Season10, SEASON-1, `Charmed.S01.1080p.BluRay…`, `Reno 911 S01 (360p
  re-dvdrip)` and the rest. A tidy one (`Bob's Burgers Season 01`, `Book One - Water`) stays as it is.
- A show folder that's really a season (`Castle Season 1` in Cop or Legal Dramas) gets its show folder: `Castle\Castle Season 1`.
- Episodes are `<Show> SxxEyy`, named after your show folder: `Dead City S01E01`, `Alien Force S01E03`, `Omniverse S04E02`.
- Release folders holding one episode are emptied out; loose episodes go into their season folder.
- `2. Spartacus - Gods of the Arena` is season 2 of Spartacus; `1. Stargate SG-1` is its own show.
- Sorting into TV Shows and Movies is still there in Options.

**More names read right:**
- "04 - Henry Danger …" in Season 3 is S03E04 (it was counted from the start of the show, so Season 1 and 3 clashed).
- "Home Improvement 5-01" is S05E01; "s16-01" is S16E01; "Season 7, Episode 1" is S07E01; "S03E14HDTV" is S03E14.
- "The Office S01X01" is an extra, `The Office S01X01`, no longer a second "S01E01" (that's where your "(2)" files came from).
- Two episodes in one file: both numbers when it was written S07E21E22, the first otherwise (S05E21-22 → S05E21), as you did.
- Two halves with one number and other titles (Digimon "22 - …" twice) are S03E22A and S03E22B, not copies.
- "Family Guy - S11E16 - 12 And A Half Angry Men": the code wins over numbers in the title.
- Names without titles and halves as A/B are now the default (Naming), the way you typed them.

**Fixed from your log:**
- **Do it on the Review tab did nothing** (since 0.12.35): a line of its code had been lost. It works again, and a test
  presses the real button now.
- Suggest names stopped with an error on a show whose next episode has no number yet, and on a half past "D" — the reason
  you were renaming by hand from 23:55 on.
- TVmaze answered "502 Bad Gateway" all evening, and every file waited up to two minutes for it, which froze the window. A
  site that fails 3 times is left alone for 10 minutes, and a file whose lookup fails is still named from its own name and
  folder (before, it got no suggestion at all).
- "Rename the rest the same way" stays inside one show. A show with its episodes straight in its folder made it reach the
  whole genre folder: that's how iZombie and The Walking Dead became "Marvel Zombies S11E07".
- The Retro TV Emulator's list of moves to repeat later only keeps moves of files it knows (it had grown to 13,376).
- Library gathering stopped on "Pt 1 + Pt 2" names.

## 1.1.1 (2026-12-07)

This time the Organizer was run like you use it: real video files, the real window (Suggest names, Do it, the chat), and a
copy of your Retro TV Emulator whose HUB was built by the emulator's own code. Everything below was found that way and fixed.

**Asking in the chat now walks you through it.**
- You stay in the chat. A load bar under it shows how far along it is.
- When the plan is ready it pops up: how many files get renamed and moved, how many get converted, what goes to the delete
  folder and what it couldn't name, with examples (old name → new name). Then **Do it now**, **Let me check each one**
  (opens the Organize tab showing only the changes) or **Not now**. Nothing changes until you choose.
- When it's finished, a summary says what was done, where your files are and whether the Retro TV Emulator was updated,
  with **Open the folder** and **Undo all of it**. This also shows after Do it on the Organize tab.

**Converting, in this order:** convert, check the copy (same length, plays to the end, the right size), delete the
original for good (it no longer goes to the delete folder), then the copy takes the original's place. If the copy fails
its check, the copy is removed and the original stays. If the original can't be deleted (in use), the copy is removed,
so two full copies are never left behind.

**Nothing of yours goes to the delete folder by mistake.**
- Two parts of one film (CD1/CD2), two halves of an episode (S01E01A/B), and two files in one folder whose names carry
  other numbers (Pokemon - 001 and Pokemon - 101) are never taken for extra copies. Neither is a video of another length.
- A show numbered straight through (001 … 1000, or 98, 99, 100, 101 …) is read that way: "Pokemon - 101" is episode 101
  (S02E19), not S01E01, and "1000" is episode 1000.
- "Pokemon Complete", "Dragon Ball Collection" and "The Office (Complete Series)" folders give the show's real name.

**Your Retro TV Emulator keeps everything.**
- When an extra copy goes to the delete folder, channels and schedule rows that played it now play the copy that was kept.
- A channel set to a show's folder follows the show when its episodes are sorted into season folders
  (Downloads\Dragon Ball → TV Shows\Dragon Ball).
- Checked on 1,027 files: the emulator found every file straight away, every schedule row and channel folder kept
  working, both profiles too, and converted files kept your volume settings.

**Much faster suggestions.** 1,000 episodes took 3 minutes; now about 10 seconds. Each name is read once, and only
possible extra copies are measured.

## 1.1.0 (2026-12-07)

**Smarter names.** These rules come from how FileBot, Plex and Radarr name things, and from your examples. Each was
checked against a test library of messy, download-style names (all 26 come out right, and it runs with every test).
- **Episodes with only a number** take the show's name from their folder.
  - `Avatar\101.mkv` becomes Avatar S01E01, and a "Season 2" or "Disc 1" folder is skipped when finding the show's name.
- **Counted-from-the-start numbers** go into the show's real seasons, using its episode list (specials don't count).
  - Dragon Ball "Episode 97" becomes S03E40 and "Episode 153" becomes S05E31.
  - A number like 153 is checked against the show first: it's only read as 1x53 if season 1 really has an episode 53.
- **Pilots** with no number become S01E00.
- **Half-episodes** (Rugrats, Invader Zim) are read from S01E01A, 1x01b, 101a and S01E01 Part 2.
  - They're named `S01E01 Part 1` / `Part 2` (Retro TV reads those for sure) or `S01E01A` / `S01E01B`: your choice in
    Naming.
- **Specials** keep S00, and a file with two episodes keeps S02E01E02.
- **A film in pieces versus a film called "Part 2":**
  - CD1/CD2, Disc 1/2 and pt1/pt2 become `Titanic Part 1` and `Titanic Part 2` in one Titanic folder.
  - A real film with "Part" or "Vol." in its name stays its own film: The Karate Kid Part II, Kill Bill: Volume 1,
    Deathly Hallows Part 1.
- **The first film in a series** gets its own name in the series folder: `Iron Man Movies\01. Iron Man`.
- **No dropped words:** a colon becomes " - " (Spider-Man - Into the Spider-Verse). Two halves of one film no longer
  count as a remake, so no year is added by mistake.
- **When the file's own name is too short** to say what it is (aarm_101), the folder's name is used.
- **Show names you type are remembered**, and later suggestions use your spelling.
- **Renaming one folder of a row** (Season 1, Disc 1, show.s01…) offers to rename the others the same way, each keeping its
  own number. This works like the offer for episodes.

**Faster suggestions.** Files are looked up six at a time, one file per show first so the rest reuse it, and the Library
waits while you're waiting. With real-world lookup delays the test library went from 24 seconds to 7.

**Options that fit the job.** They're behind Options on the Organize tab, with a one-line summary of what's set.
- **Convert:** Off · Only what can't play · Bigger than size · Size or smaller · All. Then pick a size; a line explains
  exactly what will happen.
- **Remove extra copies:** the same episode or film found more than once keeps the best copy (most lines, then the biggest
  file). The others, with their captions, go to the delete folder.
- **Naming…** is on the Organize tab: years, episode titles, season folders, song numbers, music as
  `Artist\Album\01 - Song` or `Artist\Artist - Song`, and half-episodes.

**Tabs that work together.**
- The tabs are Organize, Chat, Review, Library and Settings.
- Settings has General (with Updates at the top), Add-ons, Look and Log. There are no separate Add-ons, Theme or Log tabs
  any more.
- **The chat asks first.** Ask it to organize, rename, sort or convert, and it asks where, whether to convert, to what
  size, extra copies, years, episode titles, music style and half-episodes. Then it opens your folder on the Organize tab
  and starts the suggestions.
- **Load bars** on the Organize tab, the Library and the Chat (while something is converting).

## 1.0.7 (2026-12-07)

- **Renaming never copies.** A rename or move is a real rename or move: instant on the same drive, nothing duplicated.
  - Earlier versions copied every file, and kept the old one, whenever they thought the Retro TV Emulator was open. Its
    background server service made them think so all the time, so every rename doubled the space it used.
  - **Old files those versions left behind** go to your delete folder when this version starts. Empty it to get the
    space back.
- **A renamed folder is renamed as one folder**, in a single step, not file by file. Renaming into a folder that
  already exists moves its contents into that folder.
- **A converted copy replaces its original at once.** The original goes to the delete folder; no extra copy waits.
- **The emulator's channels and HUB are updated right away**, and checked once more after you close the emulator.
- **Names sort like File Explorer:** Episode 1, 2 … 10, 11, not 1, 10, 11, 2.
- **Buttons no longer overlap** on the Organize tab: Suggest names, New folder, Undo last and Do it have their own row,
  and the table's columns fit the window. The Settings page no longer leaves a big gap under Speed.
- **Install from zip works even while the chat is busy** (from 1.0.6).

## 1.0.6 (2026-12-07)

- **Install from zip (and Update now) always work.** They did nothing at all when the chat was still busy, which
  happened whenever a plan from the chat was still waiting on the Review tab, even after everything looked done.
  - Now the chat's answer, or a waiting plan, is stopped and the update installs.
  - The only time it waits is while Do it is moving files, and then it says so instead of doing nothing.

## 1.0.5 (2026-12-07)

- **Do it is fast.** Moving and renaming 300 files now takes about half a second.
  - The slow part was updating the Retro TV Emulator's HUB: it searched the whole HUB once for every file. It now reads
    the HUB once and updates every file in the same pass, which took one test from 23 s to 0.5 s.
  - Plain moves no longer wait behind a conversion that's running; they start at once.
  - Reading file details on the Organize tab pauses while Do it works, so they don't compete for the drive.
  - Moves within one drive are instant. Moves to another drive still have to copy the file, so they take as long as
    copying does.
- **No empty folders left behind.** After Do it, every folder in the one you're organizing that's now empty is removed.
  - Folders holding only Windows' Thumbs.db or desktop.ini count as empty.
  - Leftovers like .nfo files and poster pictures go to the delete folder first.
  - New folders you made on the Organize tab stay, even if empty, and the delete folder is never touched.

## 1.0.4 (2026-12-07)

- **Converting replaces the original. No more "Converted (mp4)" folders.** Every conversion works the same way, one
  file at a time and finished before the next starts: from the Organize tab, the chat, a whole folder or one file.
  1. The new copy is made beside the original.
  2. It's checked: same length, plays to the end, the size you asked for.
  3. It takes the original's place with the new type (Show.avi becomes Show.mp4, in the same folder).
  4. The original goes to the delete folder, keeping its folder layout.
  5. The Retro TV Emulator is told where the file now is.
  - A copy that fails its check is thrown away and the original stays where it was.
  - A copy made earlier (beside the file, or in an old "Converted (…)" folder above it) is checked and used instead of
    converting again. An emptied "Converted (…)" folder is removed.
  - Taking the sound out of a video, a gif clip, or a smaller copy to send stay extra files, and the original stays.
- **The "Replace originals with converted copies…" button is gone.** It isn't needed now.
- **It says "the Organizer", not "she"**, e.g. "The Organizer has a plan for you to check".
- **Do it always answers.** If there's nothing to do yet, it says so and what to press first:
  - the Will be column is empty, or
  - her suggestions are still being worked out.
- **You can watch it work** on the Organize tab: how far along it is, which file it's on, then the result. Every Suggest
  names and Do it is written to the Log too.
- **Fixed:** looking up albums in the Library could stop with "dictionary changed size during iteration" while the
  Organize tab was reading file details at the same time.

## 1.0.3 (2026-12-07)

- **The icon's corners are see-through** (they were black), with a smooth edge, on the window, the taskbar and the
  desktop shortcut.
- A new test confirms a file converted in place (e.g. .mkv to a 720p .mp4) is pointed to by its new name and type in
  every profile's channels.

## 1.0.2 (2026-12-07)

- **The HUB keeps everything it knows about your files**, in the Regular profile and every server profile.
  - **A moved or renamed file** keeps its scan results (length, loudness, picture framing, captions) and your own
    choices (volume, audio track), because the HUB's records and every channel list, schedule row and guide entry
    point to the new place.
  - **A converted file** (say .avi to a 720p .mp4) is new to the emulator, so the Organizer makes its HUB key the way
    the emulator does (checked against the emulator's own code) and gives it the original's results. Server profiles'
    own volume settings come with it. Only the picture framing and the file's header details are left for the emulator
    to check again, since those really changed.
  - **Server profiles' channel files** (main\data\.json\server\<name>\retro.config.json) are updated along with
    the Regular profile's retro_config.json.

## 1.0.1 (2026-12-07)

- **It finds your Retro TV Emulator by itself.** It looks in Desktop, Downloads, Documents, your home folder and the top
  of each drive (and one folder down, e.g. Downloads\RetroTVEmulator-main\RetroTVEmulator). It uses a folder named
  like it (RetroTVEmulator, Retro TV Emulator, retro_tv_emulator…) that really holds the emulator. You're only asked
  when it can't be found.
- **Nothing is pulled out from under a show that's playing.** While the emulator is open:
  1. Each file is copied to its new place, and the old one stays put.
  2. The moves go into the emulator's inbox (main\data\organizer_moves.json).
  3. When you close the emulator, its channels, schedules and HUB switch to the new places, and then the old files go
     to the delete folder.
  4. If the emulator learns to read that inbox, the old files go as soon as it lists them in organizer_moves_done.json.

## 1.0.0 (2026-12-07)

The Retro TV Emulator Organizer is a new program, made from Scarlett and cut down to one job: getting your videos and music
ready for the Retro TV Emulator. Scarlett carries on as her own program in her own folder.

- **The Organize tab** (opens first) keeps your folder open, like File Explorer, with every file and folder in it.
  - **Will be** sits next to each one: its new name, and where it goes when it moves. Double-click (or F2) to type
    your own; leave it empty to keep it as it is.
  - **Explorer-style details** for each file: resolution, length, size and type.
  - **Suggest names** fills Will be with her ideas in the Retro TV layout:
    - TV: `TV Shows\Show\Show Season 1\Show S01E01 - Title`
    - Movies: series numbered 01., 02. in release order
    - Music: `Music\Artist\Album\01 - Song`
    - Plus what needs converting, and a smaller size if you chose one.
  - **Rename one episode, and the others can follow.** A pop-up offers to rename the rest of the folder (or the whole
    show) the same way, each with its own S## and E##. A new season folder in the name changes for each season.
  - **Captions, covers and .nfo files** named after a video go where it goes, with its new name.
  - **Your own edits:** drag files onto a folder, make new folders, and send things to the delete folder (Delete key or
    right-click).
  - **Do it** carries everything out with no more questions. Converted copies are checked first (same length, plays to
    the end), and only then does the original go to your delete folder. **Undo last** puts the last batch back.
- **Your Retro TV Emulator keeps up.** Tell it where the emulator's folder is. You're asked at every start until it's found;
  tick "Don't ask again" if you haven't set up channels yet. After that, every file the Organizer renames, moves or
  converts is updated in the emulator's channels, schedules and HUB, so nothing needs scheduling again.
  - It uses the same rules the emulator uses when its own folder moves.
  - While the emulator is open, the changes wait and are made as soon as you close it.
- **Kept:** the Chat (text only), the Review tab for plans from the chat, the Library, Add-ons (only the media ones),
  Settings, Theme and Log.
- **Gone:** voice, mic, the animated picture, phone access, the tray icon, reminders, fun skills, apps, the screen and
  picture reader, and running scripts.
- **Its own icon** (the R.T.V.E Organizer TV) on the window, the taskbar and a new desktop shortcut. An old "Scarlett"
  shortcut that started this folder is replaced.
- **Its own place on GitHub:** the "Retro TV Emulator Organizer" folder of the AI-Assistant repo, with tags like
  organizer-v1.0.0. Updates only pick the Organizer's releases.
