# Media Organizer merge plan (owner 2026-12-14)

Owner: "audit it, make the plan, remove old stuff, add new stuff, make it work as it should by following the detailed plan so you miss nothing";
"i would like the organizer finally properly merged into our project with no leftovers or sign it use to be its own app. and work as it should
like very other menu. (it is mouse only bc its more like a file explorer)".

Each step is ticked here when it is done and tested. Nothing is removed before its replacement works.

## 1. Audit (what is there now)

The Organizer is a separate Tk program (scripts/organizer, 12,981 lines) started from the same exe:

| Part | Files | Lines | What it does | Fate |
|---|---|---|---|---|
| Work (no window) | tools/*.py (convert, scrapers, tidy, lookup, media, organize, lanes, gpu, hardware, in_place, learn_names, name_tags, rename_like, retro_tv, retro_tv_link, safe_paths, swap, title_index) | ~6,300 | renaming plans, moves, conversions, cover/caption scraping, name learning | **kept as is**, called by the new menu |
| Engine (no window) | core/config.py, jobs.py, speed.py, logs.py, clip.py, app_info.py | ~1,130 | settings, job queue that survives restarts, speed/throttle, log | **kept**; logs go into the program's own log |
| One-copy guard | core/instance.py, core/shortcut.py | 228 | port 47824 messages (show/quit/state/front/place), desktop shortcut | **removed** |
| Window | main.py (window part), ui/app_window.py, theme.py, skin.py, fit.py, flow.py, loadbar.py, cursor.py, window_owner.py, popup_menu.py, context_menu.py, sheet.py, steps_panel.py | ~2,060 | the Tk window, its theme, see-through, pointer files, owner window, pop-ups | **removed** |
| Pages | ui/scrapers_page.py (1,113), ui/organize_page.py (1,737) | 2,850 | the two pages | **rebuilt as program menu pages**, then removed |
| Pictures | ui/assets/*.png, organizer.ico, resize.cur | 17 files | Tk button/scroll/slider skins, row icons, pointer | row icons (file, folder, video, music, disc) **kept** for the new rows; the rest **removed** |
| Program glue | retro_tv_emulator.py `_organizer_menu*`, `_open_media_organizer_on`, menu backing, front/place messages, pointer rule; server_service.py `_open_media_organizer`, `open/close/carry_on_media_organizer`, port | ~400 | starting the separate program, laying it over the menu | **removed**, replaced by opening the new menu |
| Tests | tests/organizer (Tk window tests, ~455) | | | window tests **removed**; tests of tools/ and core/ **kept**; new menu tests in tests/test_suite.py |

## 2. The new Organizer menu (how it works)

- It is a program menu: drawn by the program on the menu canvas through `draw_at_menu_scale`, sized by the one menu rule, themed by the
  program's colours and Menu Transparency, mouse buttons through the program's own mouse targets. No other window, no taskbar entry.
- Opened from where OPEN SCRAPER opens it now (Games and Media Players). The tray's "Media Organizer" opens the program on it (starting the
  program when it is closed).
- Mouse only, like the File Explorer: click, wheel scroll, drag the scroll bar and column dividers. ESC (and the controller's back) closes it
  and shows the menu it was opened from. Typing is used only while a name is being edited.
- The menu behind it is not drawn while it is up (it is the menu).
- Its long work (scrapes, organize runs, conversions) runs in the program through the job engine, on background threads and helper
  programs at background priority, so it pauses for channel changes (522nb) like every other scan. When the program is closed, the tray
  service carries on unfinished jobs with the same engine and no window.
- Burn-in protection (owner 2026-12-14: "your missing the burn in protection"): like the File Explorer, MENU_IDLE_CLOSE_SECONDS with no
  input closes the Organizer and the menu under it (`[ANTI-BURN-IN SHIELD]` line); its running work carries on.
- Backing out (CLOSE, ESC) shows the menu it was opened from, exactly as it was; that menu is not drawn while the Organizer is up, and the
  video plays behind the Organizer through its Menu Transparency like every other menu (owner 2026-12-14).
- The pointer is the program's; the column divider shows the program's double arrow, a fifth smaller (522ng).

### Pages

**Tabs:** Organize | Scrapers. Bottom bar: CLEAR COVER ART (Scrapers) and CLOSE.

**Scrapers** (sub-tabs Games, Videos, Music, Captions) — everything scrapers_page.py does:
1. Games: Location ADD FOLDER (the program's File Explorer) / REMOVE FOLDER; Consoles ALL / ONE with the console picker (left, name, right);
   Source LIBRETRO THUMBNAILS / SCREENSCRAPER; Scrape SCRAPE ALL / HIDE / UNHIDE.
2. Videos: sources on/off, SCRAPE ALL / HIDE / UNHIDE. Music: the same for albums and CDs. Captions: SCRAPE captions.
3. The status line and load bar (green, like every load bar).
4. The list: folders and items with their state (has picture, hidden, not found), per-row SCRAPE, click to pick, wheel and scroll bar.
5. The picture area: the item's picture, the choices carousel when a scrape finds several (left/right, pick), the big picture, the
   pictures of a folder as thumbnails.
6. The shared found-media list (found_media.py) feeds Videos and Music; a stale list is looked for again as now.

**Organize** — everything organize_page.py does:
1. Folder picker (the program's File Explorer) and the folder tree with columns Name | New name | Will do | Size, sortable by clicking a
   heading, dividers dragged with the double arrow, widths remembered.
2. The steps panel: layout, convert (off / to which format), size; the summary line.
3. SUGGEST (the naming plan from lookup), the changes-only view, inline editing of a new name (typing), the same-way offers for
   companions and folders, new folder, drag rows onto folders to move, right-click menu (convert to, leave alone, delete, open folder).
4. UNDO, drafts kept between openings, BUILD and DO IT with the job progress per row and overall, carry on unfinished work, the done line.

## 3. Order of work (each step tested before the next)

1. [x] Engine in the program (scripts/organizer/engine.py: start, carry_on_unfinished, busy; tested; hooked into the program and the tray at step 5): load core/config, jobs, speed, tools from the program; the Organizer's log lines go to app_log
       (`[ORGANIZER]`); the job engine starts in the program and in the tray service (carry-on without a window).
2. [x] Menu shell: open/close, tabs, bottom bar, ESC/back, menu behind cleared, mouse, theme, sized by the menu rule.
3. [x] Scrapers page, all four sub-tabs, list, picture area, choices, hide/unhide, clear cover art.
4. [x] Organize page: tree, columns, sort, dividers, steps panel, suggest, edit, drag, right-click, undo, drafts, build/do it, progress.
5. [x] Cut over: OPEN SCRAPER and the tray open the new menu; the separate-program start is no longer called.
6. [x] Remove the old: the window files, the one-copy port, the program and service glue, the unused pictures, the Tk tests, governor
       values only they used; README items that describe the old window are marked replaced. Search for every name removed: none left.
7. [x] Tests: the new menu (open/close, ESC, mouse targets, each page's buttons call the same tools as before, sizes on 16:9, 4:3,
       1176x664), the engine in the service; full main suite; the kept tools tests.
8. [x] Version, README items, CHANGE_LIST, build manifest, zip.

### How it is built (decided 2026-12-14)

- New `scripts/modules/organizer_menu.py`: the menu's state, drawing and mouse handling, pygame only. API: `open(part, base_dir, db)`,
  `close()`, `is_open()`, `render(design, region, colours)`, `handle_event(event, design_pos)`, `tick()`.
- It is drawn like the File Explorer: through `draw_at_menu_scale` on the menu panel's place, its own event handler taking the
  pointer in design pixels (the File Explorer's way, the owner's "more like a file explorer").
- The page logic of scrapers_page.py / organize_page.py is ported into it; the tools are called exactly as those pages call them.
- Main script hooks (one place each): open from OPEN SCRAPER, draw when open, events while open, ESC closes, pointer shown,
  menus behind not drawn, picking a folder through the program's File Explorer.

## 4. Checks that nothing is missed

- Every public method of ScrapersPage, Viewer and OrganizePage (listed in section 5) is mapped to a part of the new pages or marked
  "not needed" with the reason, before step 6.
- After step 6: `grep` finds no `tkinter`, `MEDIA_ORGANIZER_PORT`, `_organizer_menu`, `app_window`, `see_through`, `window_owner`,
  `instance.`, `--organizer` window start in the program, the service or the scripts.

## 5. Method map (filled in during steps 3 and 4)

| Old | New | State |
|---|---|---|
| ScrapersPage: show, _look_on_open, _find, _show_covers, _items_of, _consoles_again, _pick_console, _step_console, _scope | organizer_scrapers.ScrapersPage, same names | done |
| ScrapersPage: _scrape_one, _after_scrape, _give_choice, _own_picture | _scrape_named, _after_scrape, the choice's SELECT, _change_cover (the program's File Explorer picks the picture) | done |
| ScrapersPage: _hide, _unhide, _pick_changed, _add_folder, _remove_folder | _hide, _unhide, _row_state, _add_folder (File Explorer, ADD SELECTED keeps each, DONE adds all), _remove_folder | done |
| ScrapersPage: _scrape_list, _scan_games, _scrape_captions, _clear_games, _run, _say, _done_not, _look_while_running | _scrape_all, _clear_games (the menu's own YES/NO), _run, _say, _done_not, tick | done |
| Viewer: set_games, _build_rows, redraw_games, _click_game, _select, pick, picked, picked_row | _take_list, _build_rows, _draw_list, press, _select, picked, picked_row | done |
| Viewer: busy, not_found, choose, _step_choice, _select_choice, _show_big, _turn_wheel (the program's buffer wheel) | mode busy / notfound / choose / picture, _draw_big, the wheel_frames hook | done |
| Viewer: pictures, make_thumbs, show_pictures, _lay_out, _click, the dragged list edge | _pictures, organizer_menu.picture, _draw_grid, press, the grip (double arrow) | done |
| OrganizePage: tree, columns, heading sort, dividers, _restore_widths | nodes/rows, COLS, _heading_click, on_divider + drag_to/drag_end, organize.col_widths | done |
| OrganizePage: steps buttons, step_sheet, _set_choice, _set_on, _summarize | step buttons, _open_step (a sub menu), _set_choice, _set_on, _summary | done |
| OrganizePage: suggest, _got_plan, edit, _typed, _parse_typed, _learn_name, _set_typed, set_change, _companions_follow | same names; the Name Changes box is the menu's TextBox (Enter keeps, Esc drops, Tab next) | done |
| OrganizePage: _offer_same_way, _offer_folders_same_way, _new_folder, _menu (right-click), _convert_to, _leave_alone, _undo | same names; each question is a sub menu; the right-click menu is drawn by the page | done |
| OrganizePage: build, do_it, _launch, carry_on_unfinished, _progress, _mark_running, _job_ended, show_done, refresh_all, drafts | same names; carry on in engine (program and tray, one at a time by organize_run.lock) | done |
| Right-click Show in File Explorer, the Finished box's Open the folder | not needed: they opened Windows' own Explorer outside the program | removed |
| The window's notes (win.note) | organizer_menu.note: a sub menu with OK | done |
