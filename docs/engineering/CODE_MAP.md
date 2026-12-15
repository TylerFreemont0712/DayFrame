# Code map

Where things live in the `dayframe` package, how the pieces call each other, and which thread runs what. [ARCHITECTURE.md](ARCHITECTURE.md) explains why the boundaries exist; this file is the navigation guide. Update it in the same commit whenever a module is added, moved or renamed.

## Package layout

```
dayframe/
├── __init__.py          package version (__version__)
├── __main__.py          python -m dayframe
├── app.py               desktop entry point, profile lock, crash.log (tracebacks on a crash or a window stuck for 20 s), --smoke-test screen capture
├── hub.py               stable `python -m dayframe.hub` launch path (re-exports sync/hub.py)
├── notes_mcp.py         `python -m dayframe.notes_mcp`: Knowledge for Claude and other MCP clients over stdio, reading the database read-only without private notes and leaving proposals in review-inbox (no Qt)
├── resources/           packaged runtime images (application icon; prints/ holds Ukiyo-e's public-domain woodblock prints) and skills/, the local AI's built-in skills (D-129)
├── core/                pure Python: no Qt, no SQLite
│   ├── domain.py        validation, dates, password hashing, field merges, map rules, cycle checks
│   ├── planning.py      calendar projections shared by Today and Calendar (Sunday-first weeks)
│   ├── map_layout.py    Map geometry: section and card positions, collapsed/hidden sections, snapping, free space
│   ├── kinds.py         event and ticket kinds (Task, Translation, Email, Administrative): type-specific detail fields, value checks, summaries, waiting states
│   ├── reminders.py     which event and deadline reminders are due, quiet hours, reminder labels
│   ├── receipts.py      receipts for 楽楽精算: amounts, copy formatting, month groups, status names
│   ├── workhours.py     work hours: day plans, clock-in periods, the timer's cut-off, worked time, splitting sessions
│   ├── weekly.py        the weekly "What I did" sheet: build(), plain_text(), rows() for Excel, English/Japanese
│   ├── workcodes.py     PJCD/業務CD work codes: which codes a session books, the half-hour Timesheet, TSV and Excel
│   ├── meeting_import.py  meetings from Outlook (D-119): the import plan (create, link, update, restore, remove), matching events entered by hand, labels from titles and categories, series codes, which ended meetings book themselves
│   ├── templates.py     ticket templates: the built-in translation, admin and general ones, saved ones, placeholders, instantiate() into ticket.create_many payloads
│   ├── translation.py   translation jobs: direction, document type, kit and checklist, speed and estimates, free slots, job lists
│   ├── xlsx.py          a small .xlsx writer (text, numbers, bold, [h]:mm durations, widths, frozen header)
│   ├── ticket_stats.py  Tickets overview numbers, daily/weekly series, breakdowns, quick views and the Current view's groups and progress
│   ├── palettes.py      themes, color schemes, custom/advanced color roles, contrast helpers
│   ├── knowledge.py     Knowledge (D-120): Markdown helpers (sections, chunks, tags, links, secrets) and the Brain, every note of a workspace (tickets, meetings, days, weeks, months, projects, people, the owner's notes) with its generated part, lookups, backlinks, tags, templates, filing suggestions and the graph
│   ├── preferences.py   device preference defaults and validation (used by Store.settings)
│   └── timezones.py     time zone list, UTC offsets and labels for pickers and world clocks
├── data/                persistence: no Qt
│   ├── store.py         Store: migrations, accounts, commands, snapshot, outbox, backup/import
│   ├── schema.sql       initial SQLite schema
│   ├── knowledge.py     Knowledge's FTS5 trigram search index in the profile, bounded reads, listings, the Reader models use, the Markdown folder import plan and the review-inbox hand-off
│   ├── demo.py          seeded large demo workspace (Settings > Local data, scripts/seed-demo.py)
│   └── schema_definitions.json   entity field definitions used by validation and sync
├── integrations/        other programs on this computer: no Qt, no SQLite
│   ├── llm.py           loopback-only client for an OpenAI-compatible local model (LLMLauncher): plain or streamed answers with typed events (thinking, words, tool calls, prompt progress, timings, usage, finish), Stop and Answer now, the capability check, the router's model list with each model's state and vision, loading and unloading models, starting LLMLauncher and reading its presets and its notes on models and modes
│   ├── workbench.py     the bridge between DayFrame and its translation workbench (D-130, D-131): each account's database path, opening it, the one-time move from LocForge (finding the workspace, copying it, relinking jobs), importing a job's file and filling it, a job's progress, file samples and analysis for new jobs, the backup beside a DayFrame backup, and `AssistantAccess` for the Assistant's Translation mode
│   ├── exact.py         the Exact preview (D-135): PowerPoint, Word or Excel draw the document with a line's text written in, through COM from PowerShell; PDF pages drawn by PDFium
│   ├── officefit.py     fitting (D-139): PowerPoint, Word and Excel measure a translated copy (text room and need, overflowing text boxes, cell widths) and draw the review's pictures in one session
│   ├── fitting.py       the fit run (D-139): measure, layout steps, shorter wording from the local AI measured in Office, changes stored for review, before and after pictures
│   ├── scans.py         scans and pictures in Translate (D-133): next-ocr's folder, Windows OCR installed as the reader that checks it, whether a file needs OCR, and `ModelAside`, which unloads LLMLauncher's models while next-ocr reads and loads them back
│   ├── drafts.py        drafts by the local AI (D-132): each line's brief from the workbench (terms, memory, neighbours, placeholders, length, its room on the page), batches a scene at a time with the scene's lines and speakers (D-139), the JSON reply cleaned, lines to draft, proposals submitted as ai:<model>, Stop between batches
│   ├── trace.py         one answer as a run record: rounds, thoughts, tool calls, timings and the live phase; changes() for the page, summary, headlines, size limit, Markdown
│   ├── filetext.py      readable text from files kept on tickets: Word, Excel, PowerPoint, OpenDocument (from bytes, or read in place from a path at any size), PDF (pypdf, page by page), text in the usual encodings and markup; why a file cannot be read
│   ├── pdfpages.py      scanned PDF pages: which pages have no text, a page rendered to a PNG with PDFium (pypdfium2) for OCR or a model with vision (D-115)
│   ├── ocr.py           text from page pictures with an OCR engine already on the computer: Tesseract (jpn+eng) or Windows OCR through PowerShell (D-115)
│   ├── web.py           the assistant's web access (D-114): search through published APIs (Brave Search, SearXNG, Wikipedia and DuckDuckGo instant answers), public-address-only fetching with robots.txt, readable page text, the Brave key in the keyring
│   ├── outlook.py       classic Outlook's calendar through its object model with PowerShell (D-119): the read script, the import window, Outlook items to meetings in the workspace zone
│   ├── coding.py        coding mode (D-116, D-118): a Folder sandbox for listing, reading (UTF-8, UTF-16, Shift-JIS), searching and read-only git, edits and moves as hash-checked proposals, apply/restore, and running one command at a time with a cleaned environment, Stop and process-tree ends
│   ├── skills.py        the local AI's skills (D-129): SKILL.md folders found in DayFrame's resources and the profile, their front matter, choosing the few that fit a request, reading a skill and its files in pieces inside its folder
│   └── assistant.py     the local AI's tools (Knowledge, web, scanned-PDF, booking, coding and Translate tools, measure_layout and fit_layout, and the conversation modes included; TICKET_TOOLS gives the Coding mode the whole ticket system, TRANSLATION_TOOLS are sent only with a workbench): reads from a snapshot (translation jobs included), ticket files through a reader the window passes in and images for models with vision, screenshots through a camera the window passes in and pictures for notes and comments, skills (use_skill, and the fitting ones named in the system message), proposals (AUTO_TOOLS: the ones saved without asking, D-128), undo plans, the answer loop with thinking levels and Answer now, versions of the latest turn (Ask again, Think harder, Edit), summary drafts
├── translate/           the translation workbench (D-130): LocForge's engine rebuilt in DayFrame; no Qt
│   ├── schema.sql       the translation database's schema (LocForge revision 0005 = schema 1); later versions' tables are UPGRADES in workbench/db.py
│   ├── record.py, config.py, values.py, errors.py   frozen-dataclass records, project settings (ProjectConfig) with canonical JSON and hashes, stored value sets, the workbench's errors
│   ├── text/            pure text tools: code-point classes, normalization and match forms, encodings and mojibake, placeholders and inline tags, segmentation, length units, Sudachi and English tokenizers
│   ├── formats/         readers and writers with inline tags (csv/tsv, xlsx, json, txt/md, docx, pptx, html, srt/vtt, po, xliff, odt/odp/ods, pdf), registry.py choosing one, ocr_engine.py running next-ocr from a configurable folder (D-133) and ocrfmt.py reading scans and storyboards with a pluggable second reader
│   ├── context/, termbase/, tm/   context classes and cues, and scenes.py grouping a document's lines into scenes (D-138); the term matcher (Aho-Corasick, lemma forms); the in-memory memory index with fuzzy lookup and match repair
│   ├── pipeline/        the deterministic fill chain, pattern rules, QA checks and confidence (is_ai_origin: `ai:` and migrated `claude:` work)
│   ├── learn/           term candidates, edit mining and pattern mining; align.py cuts lines into units, joins them back and proposes word links (D-138)
│   ├── starter/         the starter library's data files (game and business terms, phrases and patterns)
│   ├── pairing.py       pairing a source file with its existing translation
│   ├── fit/             fitting text to its layout (D-139): model.py (containers, limits), measure.py (Office's answers read into containers and problems; Word bookmarks, Excel target cells), layout.py (layout changes written into slides, Word text boxes and rows, Excel cells), ladder.py (the order and reach of the run's steps: spacing, box, font, then shorter wording), room.py (a line's room on its slide, in a Word text box or an Excel cell, for the drafting brief)
│   ├── preview.py       where a line lands (D-135): sketches of a slide, Word paragraph, Excel row, subtitle frame or game text box from the stored file, line breaking with kinsoku shori, and Box mode's line spans, checks and break moves
│   └── workbench/       Workbench(path, actor): one mixin per area over the translation database
│       ├── db.py        Database: one connection, BEGIN IMMEDIATE writes with savepoints, events, settings, verified backups; import_file() copies a LocForge workspace read-only
│       ├── projects.py, documents.py   projects and their versioned settings; documents, import with a re-import diff, pairing, export and export_targets() for previews
│       ├── translations.py, flags.py   current translations with revisions, edit events, approval feeding the memory; flags, editor rows, queue and stats
│       ├── termbase.py, memory.py, tmstore.py, rules.py, library.py   glossaries and terms with snapshots, import/export; memory lookups, search, TMX; units learned from approvals; pattern rules; the starter library and reference corpora
│       ├── pipeline.py, proposals.py, review.py   fill runs with replay; the proposals inbox (AI actors propose, only the owner accepts); questions, review sheets, autosave, the line bundle
│       ├── learning.py, overview.py, purge.py   the learning loop, progress, the weekly trend and what was learned; documents and projects at a glance; permanent deletion with a backup first
│       ├── alignment.py, characters.py   saved alignments and the phrase table, alternatives for a span; character profiles, speakers and scenes (D-138)
│       ├── fit.py       fit runs and their changes (D-139): pending until the owner accepts, wording as proposals, accepted layout written into every export, limits per project
│       └── common.py    shared helpers (projects, segments, placeholders for SQL)
├── code/                version control for the Code page: no Qt, no SQLite
│   ├── git.py           GitRepo: status, shelve/restore, stage/discard, history, refs, stashes, branches, commit, fetch/pull/push
│   ├── diff.py          unified diff parser: files, hunks, numbered lines, folder tree, in-line edit spans
│   ├── graph.py         commit graph lane layout (rows, lanes, merge and fold segments)
│   └── github.py        GitHub REST client (overview, pull requests, issues) and TokenStore (keyring)
├── sync/                networking: no Qt (the hub runs with requirements-hub.txt only)
│   ├── client.py        Sync: pairing, push/pull, certificate pinning, keyring, conflict resolution
│   └── hub.py           Hub: private HTTPS change feed and device registry; main() for the service
└── ui/                  PySide6 Qt Widgets
    ├── window/          the main window, one mixin module per page or concern
    ├── views/           self-contained painted widgets
    ├── dialogs.py       Add (AddDialog: one Type list for tickets and events, Details and Advanced tabs, codes), SectionDialog, ConflictDialog, ClearWorkspaceDialog
    ├── book_dialog.py   BookWorkDialog: check each event's or work block's PJCD and 業務CD (best guesses for unset ones) before putting them on the timesheet
    ├── project_filter.py ProjectFilterButton: the Projects shown check-box menu that leaves projects' tickets off Today, All tickets, Tickets and the calendar on this device
    ├── code_dialogs.py  Code page dialogs: RepoDialog, CommitDialog, SwitchDialog, GitHub forms, confirm()
    ├── link_dialogs.py  LinkChoiceDialog (the link chosen after a Map link drag) and TicketPickerDialog
    ├── ticket_editor.py TicketEditor (every editable ticket field) and TicketEditDialog
    ├── details_form.py  DetailsForm: an editor for a kind's detail fields, built from core/kinds.py
    ├── template_dialog.py TemplateDialog: pick a template, fill in its blanks, project and deadline
    ├── translate_dialog.py JobIntakeDialog: confirm new translation jobs (direction, type, size, client, DayFrame and translation projects, deadline, work blocks, import after saving)
    ├── reminder_picker.py ReminderPicker: the Remind me button used by Quick Add/event details and the ticket editor
    ├── widgets.py       label/button/row/column/panel helpers, background_window and fixed_row (Ukiyo-e's background windows, Home's fixed blocks), FormDialog, ElidingLabel, Toast (the status line that clears itself), error()
    ├── labels.py        LabelsEditor chip input, preset label colors, label pill painting
    ├── status.py        stage symbols: painted glyph, color and icon for each workflow status
    ├── theme.py         apply_theme(), CURRENT palette, fonts and sizes, Qt style sheet with per-theme profile rules, mixed colors and the generated chevron/check marks, icon()
    ├── scenery.py       Ukiyo-e's art: each scheme's print cut to the page area, the printed rail, bands, seals and title slip, dress() for the window shell, ground()/veil() for painted views
    ├── woodblock.py     Press: a woodblock press in QPainter (hand-cut edges, grain, misregistration) for Ukiyo-e's chrome
    ├── color_picker.py  color wheel dialog, swatch buttons and the palette preview
    ├── zone_picker.py   searchable time zone drop-down with offsets and current times
    ├── window_frame.py  Windows-only DWM title-bar colors (guarded; no-op elsewhere)
    ├── workers.py       Worker / WorkerSignals for QThreadPool jobs
    └── dragdrop.py      TICKET_MIME, the drag contract shared by Kanban, Map and Unsorted
```

Import direction is one way: `ui → sync → data → core`, `ui → code → core`, `ui → integrations → translate`, `ui → integrations → core`, and `ui → data`, `ui → core`. `translate` imports nothing else from DayFrame. Nothing in `core`, `data`, `sync`, `code`, `integrations` or `translate` imports Qt or anything from `ui`. Keep it that way so the hub stays headless and the domain rules stay testable without a display.

## The main window

`ui/window/main.py` defines `DayFrame(QMainWindow)`. It is assembled from mixins so that each page lives in its own file while sharing one `self`:

| Module | Mixin | Owns |
|---|---|---|
| main.py | `DayFrame` | window state, `run_async`, `execute`, `refresh`/`refresh_page`, `navigate`, Undo, draft guard (`has_draft`/`leave_editor`), close/resize events |
| records.py | `RecordLookups` | read-only lookups on `self.data`: `find_ticket`, `ticket_key`, `blocked`, `project_name`, `tracked_ms`, `code_repo`, `changeset_count` |
| account.py | `AccountMixin` | sign-in screen, register/login, database and LAN imports, local password, logout |
| shell.py | `ShellMixin` | navigation rail, masthead, utility bar (timer, totals, world clocks), search, inline capture, the one-second `tick` |
| today.py | `TodayPage` | `show_today`, layout modes, focus and figures, ticket rows, week strip and day selection, Day Agenda, countdowns and upcoming events, completion |
| projects.py | `ProjectsPage` | `show_projects`, project tree, Map/Kanban/Details, filters, sections, rules, Map Layout menu, milestones |
| inspector.py | `InspectorMixin` | compact read-only inspector, status menu, `edit_ticket` (Edit dialog), archive, work-block scheduling and `remove_block`, `open_ticket` |
| tickets.py | `TicketsPage` | `show_tickets`, `open_ticket_details`, quick views, overview tiles/charts/table, the Current view (`tickets_current`), ticket page with comments, screenshots and in-place editing |
| schedule.py | `CalendarPage` | `show_calendar`, opening and moving calendar items; event tickets (D-110): `make_event_tickets` (Make tickets with Undo), `complete_ended_events` (run by the reminder check), `complete_work` (Complete event and Complete work with Undo, D-112), `ticket_event_panel` (the Event panel on an event ticket's page) |
| tracking.py | `TimePage` | `show_time` with Week (weekly sheet, summary, Export to Excel with the 工数 sheet, clock-time corrections), Timesheet (from workcodes.py), To describe (describe, assign, codes, split General work) and Sessions (Needs review, edit, codes, split, `remove_time` with Undo); manual time entry dialog with PJCD and 業務CD |
| workcodes.py | `WorkCodesMixin` | the code library (`open_code_library`, `save_work_code`, `remove_work_codes`, project and General work defaults), `set_session_codes` and `apply_session_codes` with Undo, the Time page's Timesheet view (`time_timesheet_view`, row sessions, Copy, Export to Excel) |
| workclock.py | `WorkClockMixin` | bottom-bar clock button and Working late, `work_tick` (automatic stop, end-of-day warning, idle nudge), work notices, the Work hours dialog |
| assistant.py | `AssistantPage`, `TicketFiles`, `ScreenCamera` | `show_assistant`, connection status and Start LLMLauncher, `ask_about_ticket` (a conversation about one ticket), `TicketFiles` (ticket files and screenshots for the answer's worker, images shrunk for vision models), `ScreenCamera` (screenshots taken on the GUI thread for the answer's worker), `save_made_changes` (what an answer made itself, with Ctrl+Z), the conversation's model or LLMLauncher mode (`model_picker`, `choose_ai_model`, which loads it), conversations (stored on the device), sending, Stop, Esc and Answer now, the live status and thinking timeline, run records (`keep_run`), the level picker and one-off level, Edit, Ask again, Think harder and version arrows, Retry and Continue, keeping an unfinished answer on close or log out (`keep_unfinished_answer`), thinking retention, the capability check, proposal cards (Apply, Skip, Apply all, Undo), the conversation list and menu (rename, pin, delete with Undo), Copy and Export as Markdown, Find in conversation (`find_in_chat`), ticket and date links in answers (`open_answer_link`), the slow-answer notice (`announce_answer`), the Inspector (`inspect_answer`), `draft_summary_with_ai` for the Time page |
| receipts.py | `ReceiptsPage` | `show_receipts` (rail entry only when turned on), adding receipts with the already-stored check, saving, status, remove with Undo, copy buttons and Copy all, Open 楽楽精算 |
| translate.py | `TranslatePage` | `show_translate` (rail entry below Code) with its inner tabs and the Ctrl+K palette (`palette_entries`), the account's workbench (`workbench`, `close_workbench`), the one-time move from LocForge (`migration_offer`, `move_locforge`), the Linux notice, the queue of slow workbench tasks (`workbench_task`: one at a time, each with its own connection), the Jobs tab (new jobs, import and fill, fill again, QA, export, progress refresh, job form, steps, delivery and archive) |
| translate_editor.py | `TranslateEditor` | the Editor tab: `open_document`, the line grid with its filter and search, the line panel (source, neighbours, target with live checks, proposals, suggestion, memory, terms, questions), `approve_line` (Ctrl+Enter, then the next line that needs work), `keep_line`, history and restore, questions, fill, QA, review sheets, import, export and delete a document |
| translate_drafts.py | `TranslateDrafts`, `DraftDialog` | Draft with local AI on a job or the open document (`draft_job`, `draft_document`): which lines and which model, loading another LLMLauncher mode first, the run in a worker with its own `ai:<model>` connection, progress on the page, `stop_draft` |
| translate_preview.py | `TranslatePreview` | the editor's preview of the line (`line_preview`, `update_preview` as the text is typed) and `exact_preview` in a worker |
| translate_fit.py | `TranslateFit`, `FitDialog`, `PipelineDialog`, `LimitsDialog` | the Fit tab (D-139): Fit to layout for a PowerPoint, Word or Excel document in a worker with Stop (`start_fit`, `stop_fit`), measuring the drafts waiting in Proposals; Run the pipeline on a job (`run_pipeline`: fill, scene drafts, fit, then the owner's review); the waiting changes grouped by slide, page or cell with pictures before and after, Accept or Undo per group or change, accepted layout changes with Undo, the project's limits (`edit_fit_limits`), `open_fit` from the editor's Document menu and Ctrl+K |
| translate_review.py | `TranslateReview` | the Proposals tab (the inbox, accept with or without edits, reject, accept clean drafts), Learn (`run_learning`, also quietly after a delivery; term candidates, what waits, the weekly trend, corrections by source, what was learned, the phrase table) and Stats (projects, progress, proposals by author, corrections) |
| translate_modes.py | `TranslateModes` | the editor's Text, Chips, Align and Box modes (F3 to F6) writing into the one translation editor (`mode_bar`, `set_translate_mode`, `update_mode`, `put_text`), saving alignments, the document's text box size, the Scene view (`view_picker`, `scene_panel`), character profiles (`speaker_note`, `open_profile`, the Termbase tab's Characters view) |
| translate_library.py | `TranslateLibrary` | the Termbase tab (search, edit, starter library, import, export, delete with backup), Memory (search, add, retire, delete, TMX, reference corpora with their attributions) and Rules (edit with a test on the project's lines, delete) |
| settings.py | `SettingsPage` | Settings host, backup, clear workspace, conflict review, automatic and manual sync |
| capture.py | `CaptureMixin` | `quick_add` for new and existing tickets/events; templates: `new_from_template` (the dialog), `create_from_template` (ticket.create_many with Undo), `save_as_template` |
| code.py | `CodePage` | `show_code`, `open_code`, repository connection, status and `code_load` caches, git actions, Tickets tab and changesets, GitHub tab |
| code_repo.py | `CodeRepoViews` | Code page Working tree (stage/unstage/discard), History (commit graph and commit details) and Branches tabs |
| notifications.py | `NotificationsMixin` | reminder checks every 30 s (`check_reminders`), the masthead bell and its menu, the tray icon and desktop toasts, `announce` (a notice once, with a toast outside quiet hours; used by the work clock and the Assistant), test notification, opening a notice's target |
| knowledge.py | `KnowledgePage` | `show_knowledge` and `knowledge_context` (views by date, project, type, folder and tag; pinned notes; search), `brain` (the Brain for `window.data`, rebuilt when it changes), `knowledge_reader` and `assistant_knowledge` for the local AI, `open_note` (by id, title, key, date, name or old vault path), `note_view` with `NoteText` and `NoteEditor`, `knowledge_write` for typing without a rebuild, `flush_note_editors`, `new_note`, field edits with Undo, `delete_note`, `import_markdown_folder` and `confirm_import` with Undo, `ticket_notes_panel`, `ticket_note_line` and `draft_summary` for tickets |
| knowledge_graph.py | `KnowledgeGraphMixin` | `show_graph` and `open_graph` (around a note or everything linked), `merge_person` and `merge_people` with Undo, `edit_aliases` |
| knowledge_review.py | `KnowledgeReviewMixin` | the Inbox (`show_inbox`, `filing_row`, `quick_note`), the Review queue (`collect_reviews` from review-inbox, `show_review`, `apply_review`, `undo_review`, `skip_review`), summaries drafted when a ticket is finished (`knowledge_changed`, `next_summary`), `note_history`, templates, `paste_note_image` |
| trash.py | `TrashMixin` | `delete_record` (`delete_ticket`, `delete_project`, `delete_event`) with a confirmation and Undo, `restore_record`, `purge_record`, the Trash view (`trash_view`) shown as the Tickets page's Trash tab |
| meetings.py | `MeetingsMixin` | meetings from Outlook (D-119): `import_meetings` in a loose background job, `auto_import_meetings` every 15 minutes from the reminder check, `book_imported_meetings` with Undo, `ask_about_meetings` (a drafted request for the local AI), `outlook_state` for Settings |
| files.py | `FilesMixin` | ticket references (`ticket_references_panel`, `pick_reference`, `add_references`, `open_reference`, `remove_reference`); files on tickets and events: `add_files` (read in the background, saved together), `open_file`, `file_paths` (local copies for dragging out), Show in folder, Save a copy, rename, role, remove with Undo |

Page dispatch is by name: `refresh_page()` calls `getattr(self, "show_" + self.page.lower())()`, so a page called "Time" must provide `show_time`. The navigation rail in `shell.py` lists the pages.

### Shared window state

Mixins communicate only through attributes on `self`. The important ones:

| Attribute | Set by | Meaning |
|---|---|---|
| `store`, `sync` | main | the account's `Store` and `Sync` client |
| `data` | main (`refresh`, `execute`), settings (`sync_finished`) | latest `Store.snapshot()`; every page renders from it |
| `page`, `project_id`, `project_view`, `selected` | main, projects, inspector | navigation and selection |
| `home_day`, `home_today` | today | day shown in Home's week strip and Day Agenda; resets when the date changes |
| `filter_project`, `filter_status`, `filter_label`, `search_text` | projects, shell | ticket filters |
| `draft_reader`, `draft_save` | inspector | unsaved-editor guard used by `leave_editor` |
| `undo_action` | any page, views | single-level Undo callable (Ctrl+Z) |
| `work_layout`, `context_layout`, `inspect_layout`, `page_header`, `toast` | shell, main | layout slots that pages fill |
| `jobs`, `busy` | main, account | in-flight background jobs |

### Views and how they reach the window

Each widget in `ui/views/` takes the window as its first argument and stores it as `self.window`. It reads `window.data` and calls window methods; it never talks to `Store` directly except through `window.execute(...)`.

| View | Used by | Calls back into the window |
|---|---|---|
| kanban.py `TicketList`, `BoardDelegate` | projects.py, inspector.py | `execute`, `find_ticket`, `blocked`, `project_name`, `tracked_ms`, `select_ticket`, `selected`, `undo_action`, `code_repo`, `changeset_count`, `open_code`, `schedule_ticket` |
| project_map.py `ProjectMap`, `UnsortedList` | projects.py | `execute`, `refresh`, `select_ticket`, `edit_section`, `new_section`, `new_child_ticket`, `blocked`, `ticket_key`, `undo_action`, `toast`, `code_repo`, `changeset_count`, `open_code` |
| calendar.py `MiniMonth`, `UpcomingPanel`, `WeekCalendar` (shades work hours) | schedule.py | `open_calendar_item`, `move_calendar_item`, `quick_add`, `calendar_selected` |
| workcodes.py `TimesheetTable`, `CodeTable`, `CodePicker`, `CodeField`, `CodeEditDialog`, `CodeLibraryDialog` (drawn like the company sheet) | workcodes.py, tracking.py, ticket_editor.py | `data`, `open_code_library`, `save_work_code`, `remove_work_codes`, `set_project_codes`, `set_general_codes`, `toast` |
| agenda.py `Agenda` | today.py, shell.py (`tick`) | `open_calendar_item` |
| home.py `WeekStrip`, `CountdownTiles`, `StatChip`, event symbols | today.py, shell.py (`tick`) | `data`, `home_select_day`, `quick_add`, `open_calendar_item` |
| charts.py `ColumnChart`, `BarList`, `stat_tile` | tickets.py | none |
| current.py `CurrentRow`, `Meter` | tickets.py | `data`, `ticket_key`, `project_name`, `tracked_ms`, `blocked`, `blocked_note`, `select_ticket`, `set_ticket_status`, `open_ticket_details`, `execute` |
| ticket_thread.py `MarkdownView`, `Thumb`, `PasteEdit`, `prepare_image` | tickets.py | `store` (reads attachment images) |
| receipts.py `ReceiptList`, `ReceiptEditor` | receipts.py | `data`, `receipt_id`, `select_receipt`, `add_receipts`, `file_paths`, `open_file`, `show_file_in_folder`, `set_receipt_state`, `remove_receipts`, `copy_receipt_field`, `toast` |
| jobs.py `JobList`, `job_state` | translate.py | `data`, `translate_job`, `translate_running`, `select_job`, `new_jobs`, `import_job`, `open_job_document`, `job_target`, `translate_supported`, `open_ticket_details`, `job_follow_ups`, `mark_delivered`, `reopen_job`, `archive_job`, `find_ticket` |
| segments.py `SegmentTable`, `SegmentModel` | translate_editor.py | `select_segment` |
| sketch.py `SketchView` | translate_preview.py | (none: paints a sketch and reports `over` and `notes`) |
| chips.py `ChipsView`, align.py `AlignView`, box_editor.py `BoxEditor` | translate_modes.py | (none: each emits the changed text or links; the window passes `alternatives` and `edit` to Chips) |
| script.py `ScriptView` | translate_modes.py | `select_segment` and `open_profile`, passed in |
| thinking.py `RunView`, `StepRow`, `StatusLine`, `TextView`, `JumpChip` | assistant.py | `follow_answer` feeds a live `RunView` the run's `changes()`; a finished one is built from the run summary kept in the chat and reads a row's full text with `store.run` when it is opened; the window keeps which are open (`opened_steps`) |
| inspector.py `InspectorDialog`, `context_rows`, `round_rows` | assistant.py | none; reads the run record it is given (its `inspect` data) |
| conversations.py `ChatSidebar`, `ConversationList`, `FindBar`, `grouped`, `folders_of` | assistant.py | the side pane (`assistant_context`) and the header popup call `open_chat`, `new_assistant_chat`, `set_chat_mode`, `rename_assistant_chat`, `pin_assistant_chat`, `file_assistant_chats`, `delete_assistant_chats`; the find bar calls back into `find_in_chat` and its step functions |
| note_graph.py `NoteGraph`, `graph_layout` | knowledge_graph.py | `note_clicked` opens a note; `graph_layout` is the plain force-directed placement |
| note_editor.py `NoteEditor`, `MarkdownHighlighter`, `NoteText` | knowledge.py, tickets.py | the save and open-link callbacks it is given (`save_note_text`, `knowledge_link`, `knowledge_url`); it saves itself after typing stops, on focus out and when hidden |
| files.py `FileList` | tickets.py, receipts.py, translate.py | `data`, `add_files`, `file_paths`, `open_file`, `save_file_as`, `show_file_in_folder`, `rename_file`, `set_file_role`, `remove_files` |
| diff_view.py `ChangeBrowser`, `DiffCanvas`, `StatBar` | code.py, code_repo.py | none; state dict owned by the page |
| commit_graph.py `CommitGraph` | code_repo.py | none |
| code_cards.py `TicketCards`, `ChangesetStrip` | code.py | `data`, `code_ticket`, `code_item` |
| settings_panel.py `SettingsPanel` | settings.py | `execute`, `build_shell`, `refresh`, `backup`, `clear_workspace`, `sync_now`, `sync_finished`, `run_async`, `review_conflict`, `change_local_password`, `logout`, `settings_section`, `github_token`, `set_github_token`, `assistant_status`, `store` (kept thinking size and removal) |

## Writes: one path into the database

All user changes go through `Store.command(method, payload)` (usually via `window.execute`, which also refreshes the page and reports errors). Commands such as `ticket.create_many` (a template's tickets together), `trash.delete`, `trash.restore`, `trash.purge` (local only), `ticket.save`, `ticket.capture`, `ticket.relate`, `section.save`, `section.remove`, `section.group`, `placement.save`, `placement.move_many`, `ticket.relate_many`, `ticket.set_links`, `map.save`, `map.restore`, `event.save`, `block.save`, `time.add`, `time.split`, `timer.action`, `schedule.save`, `workday.clock`, `workday.save`, `work.auto_stop`, `workweek.save`, `workspace.clear` and `settings.save` run inside `Store.atomic()`, which wraps the domain write and its outbox row in one SQLite transaction or savepoint. Sync later pushes the outbox. Do not write SQL from the UI or add a second write path. Device-only records that never sync have their own Store methods without outbox rows: notices (`add_notice`, `mark_notices_read`) and assistant conversations (`save_chat`, `remove_chat`). The assistant's proposals are applied with the same `Store.command` calls as the rest of the UI.

## Threads, timers and signals

| What | Thread | Notes |
|---|---|---|
| All widgets, painting, `Store` reads/writes from the UI | GUI thread | Qt widgets are never touched off the GUI thread |
| `window.run_async(fn, done)` | QThreadPool worker | used for login/register (password hashing), LAN import/pairing, local password change, sync runs, reading and storing added files, saving new translation jobs, and translation workbench tasks (one at a time through `workbench_task`, each opening its own connection to the account's translation database; DayFrame waits for them before closing). `Worker.signals.done/failed` are queued back to the GUI thread, where `done(result)` runs. `guard=False` (local AI answers and connection checks, reading new translation files and file previews, which never use the Store) leaves the job out of `jobs`, so it does not block closing; its `done` checks the account and page itself |
| `Store` | any | one SQLite connection with `check_same_thread=False`, guarded by `Store.lock` (RLock); `atomic()` holds it for the whole transaction |
| `Sync` | worker | `Sync.guard` (Lock) prevents overlapping runs |
| `Hub` | its own threads | `ThreadingHTTPServer` in a daemon thread; `Hub.lock` (RLock) serializes database work |
| `self.timer` (1 s) | GUI | `tick()`: utility-bar timer, today total, sync label, day rollover, Home focus panel, agenda/week strip/week repaint, `work_tick()` (clock button, automatic stop at most once a minute, end-of-day warning, idle nudge) |
| `self.sync_timer` (5 s) | GUI | `auto_sync()` when sync is enabled and no job is running |
| `self.reminder_timer` (30 s) | GUI | `check_reminders()` while signed in; also once 1.5 s after sign-in for reminders missed while closed |
| `ProjectMap.hover_timer` (50 ms) | GUI | drives the 1.5 s hold-to-confirm ghost preview |
| `QTimer.singleShot(0, ...)` | GUI | defers rebuilds until the current mouse/paint event has finished; do not replace these with direct calls |

Custom signals: `WorkerSignals.done/failed`, `LabelsEditor.textChanged/labelsChanged`, `MonthGrid.daySelected/dayActivated`, `ProjectMap.scaleChanged`.

The window refuses to close or log out while `self.jobs` is non-empty, so a worker never outlives the `Store` it uses.

## Tests

`tests/` mirrors the layers: `test_store.py`, `test_sync.py` (client and hub together), `test_palettes.py`, `test_preferences.py` (preferences, custom colors, time zones) for core/data; `test_ui.py`, `test_home.py`, `test_kanban.py`, `test_map_ui.py`, `test_calendar_map.py`, `test_map_layout.py` (map geometry and layout-only saves), `test_ticket_links.py` (blockers, blocked and related tickets: rules, `ticket.set_links`, related links across projects, ticket references and the schema 16 to 17 migration, sync, the link dialogs and pickers, the References panel), `test_event_tickets.py` (work events as tickets: capture, completion when they end, shared titles, Trash, Make tickets with Undo, the schema 17 to 18 migration, sync, the Projects tab and the dialogs; Complete event and Complete work with the timer overlap and Undo; moving an event ticket between projects), `test_dialogs.py`, `test_settings.py`, `test_capture_polish.py`, `test_code_ui.py` for the window and views; `test_code.py` for the git runner, GitHub client and code records; `test_files.py` for schema 7 records (details, reminders, related links, templates, files, device-only files, notices), their sync, local file copies and the ticket Files panel; `test_kinds.py` for the kinds registry and the details form; `test_reminders.py` for reminder rules, notification preferences, the bell and the Integrations settings; `test_filetext.py` for reading text from Office files, PDFs and text files; `test_pdf_pages.py` for scanned PDFs (which pages are pictures, rendering, PNG encoding, OCR with a real engine when one is installed, and how the assistant reads them); `test_web.py` for the assistant's web access against a stub network (public addresses, redirects, robots.txt, page text, the search APIs and the web tools); `test_coding.py` for coding mode (the folder sandbox, reading, searching and git, edits with apply and undo, commands, the coding tools and the Coding space); `test_booking.py` for putting several events on the timesheet, label codes, guessed codes, the review dialog and hidden projects; `test_meeting_import.py` for meetings from Outlook (Outlook's answer read into meetings, the import plan, matching, labels, series codes, booking ended meetings with Undo and hold, the window's import, Calendar button and settings) with made-up meetings and Outlook never started; `test_assistant.py` for the local AI client (loopback only, Stop, streamed events, Answer now, the capability check), run records and their storage (schema 14), its tools, proposals and undo, stored conversations, the Assistant page (with Find, Copy, Export, the conversation list, answer links, the slow-answer notice and the Inspector) and the summary draft, against a fake OpenAI-compatible server; `test_receipts.py` for receipt rules, device-only storage, the hub refusal and the Receipts page; `test_translate_text.py` for the workbench's pure layers (placeholders, match forms, encodings, lengths, sentences, file round trips, the OCR folder and second reader); `test_translate_workbench.py` for the workbench on its own database (fill and replay, proposals the AI cannot accept, the memory learning from approvals, revisions and conflicts, re-import, terms and snapshots, review sheets, questions, autosave, learner proposals, progress, the weekly trend and what was learned, units and joining, proposed links and the phrase table, character profiles, scenes, deletion with backups, copying a LocForge workspace into schema 2 and refusing other revisions); `test_translate.py` for translation routing rules, file text samples, local AI drafts against a stub model (each line's brief, batches that keep to a scene and carry it with its speakers, cleaning replies, lines skipped when a draft waits, checks turning a draft down, Stop and model errors), the Assistant's Translation-mode tools, scans (next-ocr's folder and the Windows OCR check, which files need OCR, the local AI's models set aside and loaded back), and the Translate page (a storyboard scan read by a stubbed next-ocr with its progress and the model set aside, refused while next-ocr is missing, drafting a job and stopping a slow answer, its tabs and palette, new jobs imported and filled, the editor, proposals only the owner accepts, QA, export, delivery, the library tabs and moving a made-up LocForge workspace in); `test_translate_preview.py` for the line's preview (line breaking with kinsoku shori, sketches from made-up slides, Word, Excel, subtitle and text-box files, the view marking text that runs off a slide or out of a cell or text box, the Office scripts Exact preview runs, and the editor redrawing the sketch as the text is typed and showing an Exact picture); `test_translate_fit.py` for fitting (Office's answers read into containers and problems for slide shapes, tables, Word text boxes, fixed rows and pages, Excel cells; Word bookmarks; officefit's job and answer with PowerShell stubbed; layout changes written into made-up slides, a Word text box and fixed row, and Excel cells; runs, review, export and deletion in the workbench; the ladder's steps and floors; whole runs against a fake PowerPoint and a stub model, keeping the least shortened wording that fits, model errors and Stop; the Fit tab running a fit, its pictures, Accept and Undo, and the limits dialog; a line's room on slides, in Word text boxes and Excel cells); `test_translate_modes.py` for Box mode's line breaking and break moves, the Chips, Align and Box views on their own, and on the page the modes writing into the editor, saving an alignment into the phrase table, the text box size, the Scene view and character profiles; `test_translate_migration.py` for each account's translation database, finding and copying a LocForge workspace once and relinking jobs; `test_workhours.py` for work-hour rules, clocking, the automatic stop (also on two devices through the hub), splitting, the weekly sheet and its Excel file, the clock controls, the Time page and the calendar's work-hours shading; `test_workcodes.py` for the work-code library, which codes a session books, the half-hour Timesheet with its text and Excel output, the schema 12 migration, sync, the assistant's code tools and the Timesheet, library, picker and editors; `test_templates.py` for templates (built-in ones, blanks and dates, the email and admin kinds, ticket.create_many, saved templates, the dialog, translation follow-ups and the assistant's template tools); `test_trash.py` for deleting into the Trash (Store rules, the 14 to 15 migration, sync through the hub, purging, the delete actions and Trash view, and the assistant's delete, restore, sections and trash tools); `test_knowledge.py` for Knowledge's data layer (the change log, fixed-id notes, appends, versions, the Trash, the import, sync and the hub's refusal, the 18 to 19 migration) and the Brain (ticket, day, week, month, meeting, project and person notes, links, tags, private notes, the index); `test_skills.py` for the local AI's skills (front matter, finding and choosing skills, reading them, use_skill and the system message); `test_knowledge_page.py` for its preferences, the local AI's notes tools, the MCP server (private notes and secrets left out, read-only, other schema versions refused) and the Knowledge page with the ticket panel, import and proposals; `test_knowledge_review.py` for templates, filing suggestions, the Review queue and the review-inbox folder, Claude's proposals, files and pictures in notes, version history and summaries when a ticket is finished; `test_knowledge_graph.py` for the graph layout, the Brain's graph, merging people and clients with Undo, other names and the graph page; `test_branding.py` for stable runtime identifiers; `test_crash_log.py` for crash.log; `test_scenery.py` for the Ukiyo-e art and the window wearing it. `check_native_frame.py` is a manual Windows check, not part of discovery. Every test creates its own profile under `build/test-data/`.
