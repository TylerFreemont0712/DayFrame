# Changelog

## Unreleased

- Add work codes for the company timesheet. Time > Work codes… holds PJCD and 業務CD codes, starting with the codes in use (Translation 669B/6699, Meetings 653B/6539, Document preparation 659B/6599, Project coordination 663B/6639, 移動・出張 693B/6939 and the others, the leave codes, and PJCDs 1908 and 3860202); add, edit, remove and search them, each with 開発 or なし and a note. Give each project a PJCD and a default 業務CD, a ticket its own 業務CD, or set codes on any session; Translation tickets book the Translation code that matches the project. A new Timesheet tab lays the week out like the company sheet, one row per PJCD and 業務CD with hours per day in half-hour steps and 合計時間, and copies it or exports it to Excel; the weekly workbook gets the same 工数 sheet. The local AI can read the codes and the Timesheet and propose booking sessions and changing codes. The database moves to schema 13; update the hub before syncing.
- Shade the work schedule on the week calendar: each work day's hours get a tint and a stripe, with breaks left clear.
- Add work hours (Time > Work hours…): hours and breaks per weekday, a hard stop and an end-of-day warning. A clock button in the bottom bar clocks in and out and shows today's worked time; starting a timer clocks in. Ten minutes before the end of the day DayFrame warns and offers Working late; otherwise the timer stops at the end time and you are clocked out, and the hard stop always stops it. A timer left running while DayFrame was closed ends at its cut-off. A nudge comes once when you are on the clock with no timer for 15 minutes. The database moves to schema 10; update the hub before syncing.
- Call the timer without a ticket General work, and list General work without a note under To describe on the Time page, where it can be described, assigned to tickets or split into parts.
- Add an Assistant page for the local AI that LLMLauncher runs on this computer. Ask about your projects, tickets, calendar and time; the assistant reads DayFrame through tools and suggests changes (tickets, comments, events, work blocks, time, the timer, archiving, the week's summary) as cards you apply or skip, one at a time or all together, with Undo. Only addresses on this computer are accepted. Conversations stay on this device. Settings > Integrations > Local AI holds the address, model and LLMLauncher folder, and Start LLMLauncher opens it when it is not running. The database moves to schema 11 for the device-only conversations; the hub needs no update for it.
- Add a Translate page for translation jobs, worked on with LocForge. Drop the files to translate on it: DayFrame suggests each file's direction, document type, size and an estimate from your past speed, remembers the client's DayFrame and LocForge projects, and plans work time before the deadline; you confirm it all, and each job is saved with its source file and work block. Send to LocForge creates the project with the right starter kit when needed, imports the file and runs Translate; the job then shows its approved lines, and Run QA, Export (attached to the job as Output), Open in LocForge and Mark delivered work from the page. A job is a ticket of kind Translation, so it also appears on the board, Map and Tickets pages. Settings > Integrations > Translation holds LocForge's folder, workspace and your name there. LocForge stays a separate program; DayFrame uses its command line only.
- Remove sessions and planned work blocks, with Undo: on Time > Sessions select sessions and press Remove or Delete (double-click edits one), and a work block opened from the calendar has Remove. Sessions longer than 12 hours, such as a timer left running over a weekend, and overlapping sessions are marked under Review, and Needs review lists only those. The local AI can now look up sessions and propose changing or removing them, and moving or removing work blocks; these changes can be undone too. The database moves to schema 12; update the hub before syncing.
- Show what the local AI is thinking: its answer streams into a thinking section that lists its reasoning, the lookups and proposals it makes and the reply as it is written, then folds to "Thought for 14 s · 4 steps" when the reply arrives; click it to open the steps again. Shift+Enter now sends a message on the Assistant page (Enter starts a new line), and Stop also ends an answer in the middle of streaming.
- Add Draft with local AI to translation jobs: the local model drafts the lines that still need translating, eight at a time and up to 200 a run, into LocForge's proposals inbox, where you accept or reject them. Stop drafting ends it. The Assistant can also list translation jobs and how far along they are.
- Add Draft with local AI to the weekly summary on the Time page: the local model writes a draft from the week's sheet in English or Japanese, and nothing is saved until Save summary.
- Add the weekly "What I did" sheet on the Time page: scheduled and worked hours, clock times per day, time per ticket with your notes, completed tickets and a written summary for the week, with Export to Excel in English or Japanese.

- Show how many blockers are still open on tickets with several: "Blocked · 2 of 5 open" on Map and Kanban cards, in the inspector and on the ticket page. On the Map their links meet at one arrowhead with a junction dot, and hovering the card or the junction lists every blocker.
- Draw Map links much faster on large maps (300 cards: from about 7 seconds to about 1.3), and redraw them at most once a frame while dragging.
- Link tickets from the Map. Drag the round handle on a card's right edge onto another card and hold for 1.5 seconds, then choose blocks, is blocked by, related, child or parent; with several cards selected the link applies to all of them, so five tickets can block one main ticket in one step. Add blockers…, Blocks… and Add related… on the card menu, and Edit links on the ticket page, open a searchable list instead. Related tickets never block; they show as grey dotted lines on the Map and under Related on the ticket page.
- Select several Map cards with a Shift- or Ctrl-drag band, Ctrl+click or Ctrl+A, then drag them together: onto a ticket's right edge to make them all its children with one confirmation and one Undo, or into a section.
- Collapse Map sections to a strip that shows ticket counts per stage and blocked tickets, focus on one section, collapse finished ones, or hide a section into the Unsorted tray. Links to cards in a collapsed section end on its strip with a count. These view choices are kept per project on this device.
- Make Map sections quicker to work with: double-click empty canvas to name a new section in place, double-click a header (or press F2) to rename it, give sections a color, and use Group into new section on selected cards. Remove section… returns its cards to automatic placement and moves nested sections up a level, with Undo. The database moves to schema 9 for section colors and removal; update the hub before syncing.
- Move and resize Map sections. Drag a section header onto empty canvas, or around inside its parent, to put it there; drag the corner handle to resize it. Moves snap to an 8 px grid (Alt turns this off) and never cover another section. Tidy layout (Map Layout menu or a section's menu) and Fit to contents go back to the automatic layout. Each change is one Undo step.
- Add a Receipts page for 楽楽精算, turned on in Settings > Integrations. Drop or choose receipt files (one receipt per file; files already stored are pointed out), fill in date, amount, payee, category, purpose, invoice number and payment, and track To submit, Submitted and Reimbursed with the slip number. Each detail has a copy button and Copy all copies the chosen fields separated by tabs; receipts drag out as their original files into the 楽楽精算 upload area, and Open 楽楽精算 opens the company address in the browser. Receipts and their files stay on this device and never sync. DayFrame never signs in to or fills in 楽楽精算. The database moves to schema 8; the hub needs no update for it.
- Add reminders and notifications. A bell beside Add counts unread notifications and lists recent ones, which open their event or ticket. Desktop notifications use the system tray. Settings > Integrations > Notifications has switches for reminders and desktop notifications, the reminder time for all-day items and deadlines (09:00), quiet hours and a test notification. Reminders missed while DayFrame was closed show once when it opens, for up to a day. Notification history stays on the device.
- Add Remind me to the event form, the Quick Add deadline and the ticket editor: up to five reminders per event or deadline, from the start time to a week before. The ticket page lists a deadline's reminders.
- Add a Files panel to the ticket page. Drop files of any type onto it or choose Add files; drag files out of it into a browser upload or a folder; open, save a copy, rename, set a role (source, reference, glossary, output, delivered, receipt) or remove them with Undo. Files can be kept on this device only so they never sync. The inspector shows the file count. Opening a program or script asks first.
- Move the database to schema 7: type-specific details and reminders for events and tickets, free Map section layout, related links, ticket templates, files of any type stored in parts, device-only files that never sync, and this device's notification history. Update the hub before syncing from a client on schema 7.
- Release the source under the Apache License 2.0 and rewrite the README with install steps and current screenshots.

## 0.7.0 — 2026-11-10

- Rework Home into a dashboard: the focus timer beside four figures (overdue, due today, in progress, done today) that open the matching Tickets view; compact task rows with stage symbols; a week strip of seven clickable day cards, each filled in with that day's all-day items and a small timeline; a Day Agenda that follows the selected day; major events as countdown tiles; and upcoming events with a symbol for each event type (a cake for birthdays, a plane for trips). The layout uses three columns when wide, two with tabs for Day Agenda and Coming up at medium widths, and Tasks, Week and Coming up tabs when narrow.
- Add Clear workspace to Settings > Local data for starting over with an empty workspace. It saves and checks a full backup in the profile's backups folder first, asks for a typed confirmation and a second prompt, keeps the account and preferences, and disconnects the device from a configured hub so the cleared data is not downloaded again.
- Redraw Map links: every link leaves and enters a card at a right angle with an arrowhead that sits flush on the card edge, links sharing a side are spread along it, dashed links always meet their arrowhead, and rounded step routes follow the channels between columns instead of passing under neighbouring cards.
- Give every stage its own symbol and color (dashed ring, half, three quarters, ring with a core, checked disc) on Kanban lanes and cards, Map cards, the inspector and ticket page status menus, ticket tables, stage filters, the ticket editor, Quick Add and Code ticket cards.
- Add the Tickets page between Projects and Code: an overview with stat tiles, charts of completions, tracked time, created and completed per week, open work by stage and project, and estimate against tracked time, plus a sortable, filterable table of every ticket; and a forum-style ticket page with a Markdown description, comments, pasted or attached screenshots, activity, relations and in-place editing.
- Make the board inspector a compact read-only summary with Edit, Track, Details, Schedule, Code and a status menu, and let Kanban lanes narrow so the Complete lane stays visible beside it.
- Record when tickets are created and completed, and sync comments and screenshots (schema 6).
- On the Map, drag a section together with its nested sections and cards, route links around unrelated cards (with portal markers where a link must pass under one), and highlight a card's links on hover.
- Make the Code badge on cards a centred button with a hover ring and press animation.
- Add a large demo workspace (Settings > Local data) with eight projects, about ninety tickets with history, comments and screenshots, three weeks of tracked time, scheduled work and events. `Preview DayFrame.cmd -Demo` opens a separate demo profile that also includes a git repository for the Code page.
- Add the Code page. Each project connects a Git repository with a checkout folder per device, and each ticket keeps changesets: saved working-tree changes whose diff is stored and synced, with New changeset, Save to selected, Shelve and Switch to for moving between them.
- Run fetch, fast-forward pull, commit, push and branch create/switch from the Code page in the background, with confirmations that show the command and outgoing commits. Push never forces.
- Connect GitHub with an access token in Settings > Sync (kept in the OS credential store) to see checks, the latest release, pull requests and issues, open pull requests and issues, merge pull requests and create tickets from issues.
- Open a ticket on the Code page from a code badge on Kanban and Map cards, their context menus, the inspector, and the work-block dialog in Calendar and Today.
- Rework the Code page for development: tickets as outlined cards in a fixed column, a changeset strip, and a change browser with a changed-file tree, +/− counts per file and folder, and numbered unified or split diffs that highlight in-line edits and line-ending changes. Add Working tree (stage, unstage, discard), History (commit graph with merges, branches and tags, commit details) and Branches (tracking, ahead/behind, tags, stashes, create and safe delete) tabs.
- Move the database to schema 5 for repositories and changesets. Update the hub before syncing from a client that uses the Code page.

## 0.6.0 — 2026-11-08

- Add the Nord, Catppuccin and Editor themes. Editor offers Dracula, Tokyo Night, One Dark, Monokai, Gruvbox, Solarized, Rosé Pine and Everforest schemes; Nord, Catppuccin and Editor include light schemes.
- Add a Custom color scheme to every theme, with a color wheel for the main colors, Advanced per-element colors (buttons, button text, headings, inputs, selection, warnings, clocks) and a live preview.
- Choose interface, heading and number fonts from installed fonts, and a corner style.
- Make 90% the default text size (existing profiles on the old 100% default move once), widen text size to 75–140%, and add heading size, Spacious density, panel widths and window-size presets.
- Pick the time zone from a searchable list sorted by UTC offset showing each zone's current time, including fixed UTC offsets, and show up to three world clocks in the bottom bar.
- Fit the bottom bar's Ticket/Event selector, timer and totals to the text size, and size calendar all-day chips from the font with a "+N more" marker when a day has more than four rows.
- Reorganize the source into layered subpackages (core, data, sync, ui) with one module per main-window page; no behavior change. Format the code with Ruff and add Pyflakes linting.
- Organize documentation into product, engineering, operations and status folders, with an index and writing rules, a code map, CLAUDE.md and a collected ideas list.
- Rename the themes Graphite, Terminal, Paper and Midnight and add color schemes to each (Terminal now has Amber, Green, Ice, Magenta and Mono). A Colors section in Settings > Theme follows the selected theme and remembers a scheme per theme. Saved Terminal/Amber preferences carry over.

## 0.5.2 — 2026-11-05

- Organize Settings into View, Theme, Local data, Sync and Account, keeping every option in a focused page with independent View/Theme saves.
- Show a visible pressed state on buttons, including compact icon controls.
- Remove the redundant List view; open calendar deadlines in Details.
- Give the Options button and its menu icons more room.
- Highlight Kanban project-key prefixes with stable project colors and matching folder icons; keep ticket bodies neutral.
- Show an immediate destination ghost while dragging Kanban tickets, with clean cancellation and status Undo.
- Rename workflow stages to Not Started, In Progress, Processed, Review and Complete while preserving saved ticket stages and sync history.
- Document natural commit/comment wording and frequent, focused commits.
- Keep routine CI to source tests; make packaging opt-in for requested release waves or validation builds.
- Record the packaged baseline and when to suggest the next release.
- Check all Settings pages, the Kanban destination ghost and Details in the packaged smoke run; report the package version.
- Support portable NSIS compiler resources and include its supplied license notice in Windows packages.

## 0.5.1 — 2026-11-04

- Remove superseded implementations, old application marks, obsolete launch/build files, design mockups and outdated screenshots/documentation.
- Keep only current DayFrame branding, native source, current UI references and the active release.
- Remove obsolete branding from import messages and unused theme/notes UI remnants.
- Preserve existing profile/database/login/sync identifiers and user data.

## 0.5.0 — 2026-11-04

- Native Python/PySide6 desktop with Today, tickets, calendar, project map and time tracking.
- DayFrame logo/icon, distinct themes, rich Quick Add and colored labels.
- Private accounts, remembered login, SQLite persistence and optional private LAN sync.
- Python 3.14 packaging/CI, Windows/Linux setup, project specifications and contribution workflow.
