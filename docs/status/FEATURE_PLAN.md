# Feature plan: integrations, event types, Map and translation

This is the implementation plan for the owner's requests of 2026-12-03: 楽楽精算 receipts, Microsoft Teams, type-specific events, a more flexible Map, a translation ticket template and a Translate page connected to LocForge (`C:\Program1\Translation`). Everything here is **proposed**. Nothing is delivered until [CURRENT_STATUS.md](CURRENT_STATUS.md) says so, and each accepted part needs its decision recorded in [DECISIONS.md](../product/DECISIONS.md) before work starts.

## Summary

| # | Request | Feasibility | Approach | Depends on |
|---|---|---|---|---|
| 0 | Shared foundations | Fully possible | Generic file store, type-specific fields, Integrations settings, notifications, schema 7 | none |
| 1 | Events that fit their type | Fully possible | Per-type fields and summaries (age, anniversary number, trip legs, meeting links) | 0 |
| 2 | Looser Map, many-to-one links | Fully possible | Free-moving, resizable, collapsible sections; multi-select; blocker and related links | 0 |
| 3 | Translation ticket template | Fully possible | Ticket templates, a Translation ticket kind, any-file attachments | 0 |
| 4 | Translate page (LocForge) | Fully possible | New page under Code (`</>`) driving the LocForge CLI with `--json` | 0, 3 |
| 5 | Teams calendar, pings, summaries | Possible **if IT allows a Microsoft Graph app** | Graph with delegated permissions, local cache, local AI model on localhost | 0 |
| 6 | Receipts for 楽楽精算 | Fully possible (owner-scoped, 2026-12-03) | A device-only receipt storage section with copy buttons and drag-out into the 楽楽精算 web page; DayFrame never talks to 楽楽精算 | 0 |

Recommended order: 0 → 1 → 2 → 3 → 4 → 6, with the Teams IT check started on day one so phase 5 can follow whenever the answer arrives. Phases 1 and 2 are independent once phase 0 lands. Phase 6 is small and can move up to follow phase 0 directly.

## Policy guardrails

The owner asked that nothing here risk breaking company policy. These rules apply to every phase and win over any convenience in this plan.

- **No automation of company systems.** DayFrame never signs in to, scripts, scrapes or sends data to 楽楽精算 or any other company web application. The owner does every action there by hand.
- **No company passwords.** DayFrame never asks for or stores a 楽楽精算, Microsoft or other company password. Teams sign-in, if IT approves it, uses Microsoft's own sign-in page and an OS-protected token.
- **Teams only through an IT-approved app.** If IT does not approve a Microsoft Graph app, the Teams features are not built. No workarounds: no scraping, no borrowed Microsoft app ids, no reading other programs' notifications.
- **Work data stays on the work PC.** Receipts, the Teams cache and files marked "this device only" never sync to the personal hub, never go into examples or screenshots, and are cleared by the owner's explicit action only. Syncing any work data to the hub needs IT's confirmation first.
- **No cloud AI for work data.** The local model accepts loopback addresses only by default, and nothing is sent to it unless the owner asks for a summary.
- **Originals stay untouched.** Receipt and document files are stored byte for byte with a SHA-256 hash. The company system (for receipts, 楽楽精算 under 電子帳簿保存法) remains the record of truth; DayFrame's copy is a convenience.

## What exists today

The facts below shape the plan; see [CODE_MAP.md](../engineering/CODE_MAP.md) for where they live.

- Events have one `event_type` from a fixed list (`core/planning.py` `EVENT_TYPES`) and the same fields for every type. Only birthdays differ: they default to all-day and yearly.
- Tickets already allow many prerequisites (`ticket_dependencies` is many-to-many) and a parent can have many children, but the Map only has a gesture for parent/child. Prerequisites are edited as a checkbox list in the ticket editor. Related (non-blocking) links from D-022 are not implemented.
- Map sections are laid out automatically: root sections side by side, subsections stacked below. They cannot be placed, resized, collapsed or hidden. Classification, linking and nesting need the 1.5-second hold (D-050).
- Attachments are PNG or JPEG screenshots only, stored base64 in one row, limited to about 220 KB so a sync operation stays under the hub's 500 KB limit.
- There are no reminders or notifications yet (D-028 is planned).
- The Code page talks to git through a subprocess runner (`code/git.py`) and to GitHub with `urllib`, with the token in the OS keyring. Those patterns carry over to LocForge, Graph and the local AI client.

LocForge facts that matter here:

- Every CLI command accepts `--json` and returns `{"ok": ...}`. Import, translate, queue, documents, export, progress, QA, events, doctor and backup are all available.
- LocForge deliberately has no HTTP API, no network use and no AI calls. Its database uses WAL, `BEGIN IMMEDIATE` and a 5-second busy timeout, and its GUI polls an events table. Work done through the CLI therefore shows up in an open LocForge window without a restart.
- It needs Python 3.13 or newer and its own heavy dependencies (SudachiPy, lxml, SQLAlchemy). DayFrame should call it as a separate program, never import it.
- Its `.mcp.json` points at `C:\Program\Translation`, while the program is in `C:\Program1\Translation`. The folder is also not under version control.

---

## Phase 0: shared foundations

Every later phase uses these pieces, so they come first and share one schema migration.

### Progress (2026-12-03, local branch `foundations`, not merged or released)

Built from source and covered by tests on Windows (UI tests run offscreen):

- Schema 7 storage and the hub changes for F1 and F2.
- F1: the Files panel on the ticket page (drop in, choose, drag out, open, save a copy, show in folder, rename, role, remove with Undo, device-only option) and the file count in the inspector. Still to do: files in the event editor, the paperclip count on Kanban and Map cards, Replace with new version and the database-size warning.
- F2: the kinds registry and `DetailsForm`. The event dialog and ticket editor start using them in phases 1 and 3, when the kinds get their fields.
- F3: Settings > Integrations with the Notifications panel.
- F4: `core/reminders.py`, the masthead bell, tray notifications, quiet hours, the all-day reminder time and Remind me on events, Quick Add deadlines and the ticket editor. The window module is `ui/window/notifications.py` rather than `alerts.py`. Teams and LocForge notifications arrive with their phases.
- F5: the subprocess runner moves to phase 4, where LocForge is its first user, so it is built and tested against real calls instead of sitting unused.

Not yet tried by hand: dragging a file into a real browser upload, and tray notifications on a real Windows desktop.

### F1. File store for any file type

Ticket files, translation sources and outputs, and receipts all need real files rather than screenshots.

- New synced entity `file`: owner kind and id (ticket, event or receipt), optional post, name, media type (any), size, SHA-256, part count, role (`source`, `reference`, `glossary`, `output`, `delivered`, `receipt`, `other`), `version_of` (the earlier file this replaces), `created_at`, archive flag, and `device_only`.
- **Device-only files** (`device_only = 1`) are written without outbox rows, so neither the record nor its content ever reaches the hub. Receipts are always device-only; any other file can be marked "Keep on this device only" when it is added. A device-only flag cannot be cleared later, so a file that was meant to stay local never leaks through a later edit.
- New synced entity `file_part`: the content in chunks of about 220 KB, base64-encoded, so each sync operation stays under the existing 500 KB hub limit. The id is `sha256:index`, so identical content is stored once and two devices that attach the same file produce the same parts. Parts never change, so they never conflict.
- `Store` command `file.add` hashes and splits the bytes and writes the file record and any missing parts in one transaction with their outbox rows. `Store.read_file(id)` joins the parts and checks the hash; a missing part reports "still syncing" instead of returning a broken file.
- Snapshots carry metadata only. Files are stored unchanged: PDFs and documents are never recompressed (unlike screenshots).
- A size limit per file (proposed default 50 MB, adjustable) and a warning when the database grows past a threshold. Backups and Clear workspace include files automatically because they live in SQLite.
- UI: a Files list with a drop zone on the ticket page and the event editor; a paperclip count on Kanban and Map cards and in the inspector; Open (writes a copy to a cache folder in the profile, then opens it with the system), Save as, Show in folder, Replace with new version, and dragging a file out of DayFrame into another program (for example a browser upload field).
- Existing screenshots stay as they are; nothing migrates.

### F2. Kinds and details: fields that depend on the type

One mechanism serves both event types (phase 1) and ticket kinds such as Translation (phase 3).

- New pure module `core/kinds.py`: a registry of event kinds and ticket kinds. Each kind lists its fields (key, label, value type, default, help) and a `describe(record, day)` function that produces the one-line summary views show ("Turns 61", "Day 2 of 4 · Osaka").
- Value types: text, long text, year, date, time, time zone, number, money, URL, person list, choice, checklist, language pair, and a small "list of rows" type for things like trip legs.
- Schema: events gain `details` (JSON object); tickets gain `kind` (default `task`) and `details`.
- Validation lives in `core/domain.py` against the registry. Unknown keys are kept, not dropped.
- Sync merges `details` key by key, so two devices editing different keys do not raise a conflict (an extension of the current field merge; document it in [ACCOUNTS_AND_SYNC.md](../engineering/ACCOUNTS_AND_SYNC.md)).
- UI: a `DetailsForm` widget built from the registry, used by the event dialog and the ticket editor, so adding a field later is a registry change rather than new form code.

### F3. Settings > Integrations

A sixth Settings category with one panel per integration: Translation (LocForge), Microsoft Teams, Local AI, and Receipts. Phase 0 ships only the category and its Notifications panel; each integration's panel arrives with its phase, so no control appears before it works (SPEC §15, A-17). Each panel has an Enabled switch, a status line, a Test button and the last error. Paths, URLs and switches are device preferences and never sync. Secrets (the Microsoft token cache) live only in the OS credential store, like the GitHub token. New keyring service names become stable identifiers and are added to [BRANDING.md](../operations/BRANDING.md).

### F4. Notifications and reminders

Teams pings need notifications, and so do the planned reminders (D-028), so build one mechanism for both.

- A tray icon (`QSystemTrayIcon`) for desktop toasts on Windows and Linux, and a bell in the masthead with an unread count and a list of recent notifications with actions.
- Sources: event and deadline reminders (only where the user turned them on, as D-028 requires), Teams pings, LocForge jobs that finish.
- Pure reminder logic in `core/reminders.py` (which reminders fall between the last check and now), so reminders missed while DayFrame was closed show once at start-up as "missed".
- Per-source switches and quiet hours. Notification history is device-local.

### F5. External program runner and package layout

A shared subprocess runner in the style of `code/git.py`: an argument list with no shell, no console window on Windows, stdin closed so nothing can prompt, a timeout, captured output, JSON parsing and readable errors. Everything slow goes through `window.run_async`.

Proposed new modules (all without Qt except `ui/`):

```
dayframe/core/kinds.py            event and ticket kinds, field specs, summaries
dayframe/core/reminders.py        which reminders are due
dayframe/integrations/process.py  subprocess runner shared by external tools
dayframe/integrations/locforge.py LocForge CLI client
dayframe/integrations/graph.py    Microsoft Graph: sign-in, calendar view, chats, mentions
dayframe/integrations/cache.py    device-local cache database for Teams data and summaries
dayframe/integrations/ai.py       local model client (Ollama / LM Studio, localhost only)
dayframe/ui/details_form.py       form generated from a kind's fields
dayframe/ui/views/files.py        file list, drop zone, drag-out
dayframe/ui/window/files.py       FilesMixin: add, open, copy out, rename, role, remove
dayframe/ui/window/translate.py   TranslatePage mixin (show_translate)
dayframe/ui/window/notifications.py  tray icon, bell, reminder checks
```

Import direction becomes `ui → integrations → core`, like `code`. The hub still never imports any of it.

### Schema 7, one migration for phases 0–3

| Change | For |
|---|---|
| `events.details` | phase 1 |
| `tickets.kind`, `tickets.details` | phases 3 and 6 |
| `map_sections.x`, `y`, `width`, `height`, `placed` | phase 2 |
| `ticket_relations` (non-blocking, symmetric links) | phase 2, D-022 |
| `ticket_templates` | phase 3 |
| `files`, `file_parts` | F1 |

One schema step means one hub update. As now, the hub must be updated before a client syncs the new records, and older DayFrame builds refuse the newer database. The migration from 6 gets a test with a version 6 fixture, like the earlier ones.

---

## Phase 1: events that fit what they are

### Fields and summaries per type

| Type | Extra fields | What views show |
|---|---|---|
| Birthday | person, birth year (optional), relationship, gift ideas (checklist), reminder lead | "Mum turns 61 · Sat 12 Dec", the current age in the editor, "61st birthday in 9 days" on the countdown tile. No age if the year is unknown. 29 February keeps today's rule. |
| Anniversary (new) | first year, who or what | "5th wedding anniversary", "10 years at the company" |
| Trip | destination, destination time zone, legs (flight/train/bus: number, from, to, departure, arrival, seat, confirmation), lodging (name, address, check-in/out, confirmation), packing checklist, work trip flag | "Departs in 3 days · JL123 08:10 HND", "Day 2 of 4 · Osaka"; each leg appears as a timed item on its day; receipts and their total once phase 6 lands |
| Meeting | organizer, attendees, join link, agenda (Markdown), notes, linked tickets | a Join button from five minutes before; agenda preview on hover; Teams meetings fill these fields in phase 5 |
| Appointment | with whom, address, phone, preparation checklist, travel buffer (minutes), confirmation number | "Leave by 13:20" when a buffer is set; the buffer shows as a light block before the appointment |
| Holiday | region, office closed, observed date | a tinted day on the week strip and month; optional "Add Japanese public holidays for 2027" from a bundled table |
| Routine | (recurrence and completion come with the planned routine work) | streak and done-today once routines have occurrence state |
| Personal plan, Other event | with whom, place | as today |

The editor asks for the type first (a row of type symbols), then shows that type's fields, then the shared ones (dates, time, location, color, Home options). Quick Add stays title-first; the type's fields appear only when its details are expanded.

Home, Upcoming, the week strip, Day Agenda and countdown tiles all use the kind's `describe()` line, so "turns 61" or the flight number shows wherever the event appears. Hover shows the full details.

### Reminders per type

Turning on "Remind me" offers a sensible lead time for the type (a week and on the day for birthdays, a day for trips, an hour plus the travel buffer for appointments). Nothing reminds unless the user turns it on (D-028).

### Existing events

Existing events get empty details. Birthdays without a year show an "Add birth year" hint in the editor; nothing guesses it from the description.

### Tests

Kind registry and summaries (ages across leap years, ordinals, trip day counts across time zones), details validation and per-key merge, the migration, the editor per type, and the Home and calendar summaries.

---

## Phase 2: a more flexible Map

### Progress (2026-12-03, local branch `foundations`, not merged or released)

Built from source and covered by tests on Windows (UI tests run offscreen): free-moving and resizable sections with snapping, overlap avoidance, Tidy and Fit (schema 7 layout fields, saved through the layout-only `map.save`); double-click and toolbar section creation with in-place naming, F2 rename, nine section colors, Group into new section and Remove section… with Undo (schema 9); collapse, focus, collapse finished and hide, kept per project on this device; multi-select with a selection band, Ctrl+click and Ctrl+A, dragging a selection into a section or onto a ticket's right edge; the link handle with the hold and a confirmation that chooses blocks, is blocked by, related, child or parent, for one card or a selection; Add blockers…, Blocks… and Add related… pickers on the card menu and the ticket page; related links drawn and listed; "Blocked · 2 of 5 open" on Map and Kanban cards with one shared arrowhead and a blocker list on hover. Decisions 2, 3 and 4 below were built with the recommended answer and wait for the owner's confirmation. Map timing with 300 cards and about 170 links: about 1.3 s for a full redraw (100 cards: 0.27 s). Not yet tried by hand with a mouse in the running app.

### Sections that move freely

- Sections gain a position and size. A section starts in automatic layout (today's behavior) until it is moved; then it keeps its place (`placed`), like a manually placed ticket.
- Dragging a section header onto empty canvas, or within its own parent, moves it at once with Undo. This changes layout only, like moving a ticket inside its section today, so it needs no hold. Nesting and sequence changes keep the 1.5-second hold, ghost and confirmation (D-050).
- A resize handle on the corner, with "Fit to contents" to return to automatic size.
- Snapping to an 8 px grid (Alt turns it off). Dropping a section on top of a sibling moves it to the nearest free space instead of overlapping.
- "Tidy layout" for a section or the whole project returns everything to automatic layout, with Undo.

### Easier section creation

- Double-click empty canvas to create a section there with its name editable in place; Enter saves. Rules stay optional and are added later with Rules….
- A "+ Section" button that places a new section in view.
- Select several tickets, then "Group into new section" (one transaction, one Undo).
- Rename in place by double-clicking the header name or pressing F2.
- Section colors, so related areas read at a glance.

### Minimizing and hiding

- A collapse button on each header shrinks the section to a strip with its name, ticket count, a small bar of counts per stage (with the stage symbols) and its blocked count. Links to cards inside a collapsed section end on the strip, grouped ("3 links").
- Collapse all, expand all, and Focus (collapse everything else).
- Hide moves a section into a Hidden list in the side tray, next to Unsorted. Nothing is deleted and counts stay visible.
- An option to collapse sections whose tickets are all complete.
- Proposed: collapse and hide state is a device-local view preference per project, like panel widths (NAV-05). Owner decision below.

### Many tickets on one ticket

- **Multi-select** on the Map: rubber-band selection and Ctrl+click. Dragging a selection onto a ticket's right edge makes all of them its children: one hold, one confirmation listing every ticket, one Undo.
- **Blocker links from the Map.** A small link handle appears on the edge of a hovered or selected card. Dragging from it to another card and holding 1.5 seconds shows a ghost ("PROJ-12 blocks PROJ-7"); releasing opens a confirmation where the relation can be chosen: blocks, is blocked by, related, child, parent. This keeps the current owner rule that Map linking uses the hold, ghost and confirmation. Works with a multi-selection too, so five tickets can be made to block one main ticket at once.
- **Keyboard and menu routes** (no drag-only actions, SPEC §15): card menu Add blockers…, Blocks…, Add related… open a searchable multi-select picker.
- **Related links** (D-022): a new symmetric `ticket_relations` record, drawn as a thin dotted grey line, never blocking.
- **Fan-in display**: a ticket with several blockers shows a badge such as "Blocked · 2 of 5 open" on Map and Kanban cards; links from several blockers join at one port; hovering lists them.
- Parents stay single, so rollups and inheritance stay unambiguous. Many-to-many needs go through blockers and related links. (Owner decision below if multiple parents are wanted.)
- Existing rules stay: cycles and cross-project links are rejected locally and on the hub.

### Tests

Section move, resize, tidy and Undo; overlap resolution; collapse, focus and hide; inline creation and grouping; multi-select child and blocker gestures with hold, early release and cancel; relation records and their sync; badge counts. Map performance with a few hundred cards in the demo workspace.

---

## Phase 3: ticket templates and the Translation ticket

### Ticket templates

This is idea 3 in [IDEAS.md](IDEAS.md), now needed for translation work.

- A synced `ticket_template` record: name, project (or every project), ticket kind, title pattern (for example `翻訳: {document}`), description, labels, estimate, checklist, default details, child tickets to create with it, and the file roles it expects.
- "From template" in Quick Add and on the Tickets page; "Save as template" on any ticket. Creating from a template uses the same atomic capture path as Quick Add.

### Translation ticket kind

| Field | Notes |
|---|---|
| Direction | ja→en or en→ja |
| Requester / client | free text |
| Document type | game script, memo, deck, manual, web page, subtitles, other |
| Size | characters or words, filled from LocForge when linked |
| Delivery format | same as source, Word, Excel |
| Confidential | marks NDA work; shown on the card |
| LocForge link | workspace, project, document ids (filled by phase 4) |
| Progress | segments total, approved, needing work, QA issues, last checked (filled by phase 4, synced so every device sees it) |

Default checklist: receive source files, import into LocForge, run the deterministic pass, translate remaining lines, review proposals, QA, export, deliver.

File roles on the ticket: Source, Reference, Glossary, Output and Delivered, using the F1 store, so files of any type are attached to the ticket and kept in the database. Cards show a direction chip ("JA→EN") and a progress bar.

---

## Phase 4: Translate page connected to LocForge

### Where it lives

A Translate page in the navigation rail directly below Code (`</>`), with a "language" glyph, shown when the LocForge integration is enabled. The order becomes Home, Projects, Tickets, Code, Translate, Calendar, Time (updates D-080). The alternative is a Translate tab inside the Code page; see the decisions below.

### Connection

Settings > Integrations > Translation:

- LocForge folder (default `C:\Program1\Translation`), with `locforge.exe` and `locforge-gui.exe` found in its `.venv\Scripts`.
- Workspace folder (default `<folder>\workspace`).
- Actor recorded in LocForge's history: `human:<name>` for actions the owner starts from DayFrame.
- Test runs `locforge version --json`, `info --json` and `db status --json` and shows the result.

### Client

`integrations/locforge.py` wraps the CLI: version, info, project list/show/create, documents, import (with `--preview`), translate (with `--dry-run`), queue, progress, QA, export, events. Every call adds `--json` and `--workspace`, runs in the background, and reports LocForge's own error message on failure. Calls to one workspace run one at a time; LocForge's write lock and busy timeout cover an open LocForge window.

DayFrame never opens `locforge.db`, never imports LocForge's Python, and never edits translations itself. LocForge owns translation data, history and optimistic locking; DayFrame stores links, progress snapshots and file copies. DayFrame's local AI (phase 5) is never used for translation, so LocForge's determinism contract is untouched.

### Page layout

| Tab | Shows | Actions |
|---|---|---|
| Overview | connection status, LocForge projects with progress bars, recent jobs, open proposals count | Open LocForge, Refresh |
| Documents | each document: name, format, segments, approved %, needing translation, QA issues, linked ticket | Import…, Translate, QA, Export, Open in LocForge, Link to ticket |
| Queue | lines that need work, filtered by flag (read-only) | open LocForge for editing |
| Activity | every command DayFrame ran: time, command, result, duration (never the text being translated); LocForge's events feed | copy details for troubleshooting |
| Glossary (later) | glossary files attached to tickets, starter kits | `termbase import`, `starter install` |

### Ticket workflow

1. Create a Translation ticket from the template and attach the source files.
2. **Send to LocForge**: choose or create the LocForge project (direction from the ticket). DayFrame writes the source files from its file store to `<workspace>\exchange\dayframe\<TICKET-KEY>\in\`, runs `import --preview`, shows what will be imported, and imports on confirmation. The document ids go into the ticket's details. Optionally runs `translate` straight away.
3. **Progress**: refreshed when the Translate page or the ticket opens, and every few minutes while the integration is on. When every line is approved and QA is clean, DayFrame suggests moving the ticket to Review; it never changes the stage by itself.
4. **Open in LocForge**: starts `locforge-gui.exe --workspace <workspace>` as a separate process.
5. **Fetch translation**: `export <document> --out <...>\out --json`, then attaches the written files to the ticket with the Output role (a new version on each re-export).
6. **Deliver**: mark the delivered files and complete the ticket.

### Optional companion changes in LocForge

These live in LocForge's own repository and make the connection smoother; DayFrame works without them.

- `locforge gui --project/--document` to open straight on a document.
- A version number in JSON output (for example `"api": 1`) so DayFrame can refuse an incompatible CLI clearly.
- A single `status --json` with per-document progress, so DayFrame needs one call instead of several.
- Fix the `.mcp.json` path (`C:\Program\Translation` → `C:\Program1\Translation`) and put the folder under version control.

### Rejected alternatives

- Reading `locforge.db` directly: bypasses LocForge's locking and history.
- An HTTP API in LocForge: its spec rules one out.
- Driving LocForge's MCP server from DayFrame: possible, but needs an MCP client and an async loop for no gain over the CLI, which already covers everything.

### Tests

A fake `locforge` script in the tests (a small Python program that returns canned JSON and records its arguments) covers the client, errors, timeouts and the page. An optional integration test runs against the real CLI and demo workspace when an environment variable points at it.

---

## Phase 5: Microsoft Teams

### Step 0: the IT check (start now)

Everything here uses Microsoft Graph, which needs an app registered in the company's Entra ID tenant. Ask IT:

1. May an app be registered as a public client (redirect `http://localhost`), or will IT register it?
2. Will they approve these delegated permissions: `User.Read`, `Calendars.Read`, `Chat.Read`, `offline_access`; optionally `ChannelMessage.Read.All` (channel @mentions; always needs admin consent) and later `Calendars.ReadWrite`?
3. Is it acceptable for work calendar and chat data to be cached on this PC? Is syncing any of it to the personal LAN hub acceptable? (The plan assumes not.)

`Calendars.Read` and `Chat.Read` do not need admin consent by Microsoft's defaults, but many tenants require admin approval for every app, so the answer decides whether this phase happens.

### Sign-in

MSAL for Python as a public client, using the Windows account broker where available so the signed-in work account is used without typing a password; the system browser elsewhere. The token cache is encrypted by the OS (DPAPI on Windows, the Secret Service on Linux) and never enters SQLite, backups, sync or logs. Sign out removes it.

### Calendar

- A read-only **Teams layer**: `/me/calendarView/delta` for a rolling window (30 days back, 90 ahead), checked every five minutes while DayFrame is open and on demand.
- Items are kept in a device-local cache database (`integrations/cache.py`), separate from the main database: not synced, not in backups, cleared at logout. Calendar, Home, the week strip and Day Agenda draw them as a layer that can be switched off, as Meeting kind items with organizer, attendees, join link and response status.
- Actions: Join, Open in Teams or Outlook, Copy to DayFrame (makes a normal event), Create ticket from meeting, Schedule prep time (a work block before the meeting).
- Later and optional: show DayFrame work blocks as Busy in Outlook (`Calendars.ReadWrite`), per event type, off by default.

### Pings

- While DayFrame is open, every 30–60 seconds: list chats with new activity, fetch their new messages, and treat as a ping any message in a one-to-one chat, any message whose mentions include the owner, and, with the optional permission, channel @mentions. The owner's own messages are ignored.
- Notifications through F4: sender, chat, a short plain-text preview. Actions: Open in Teams, Make ticket (title from the message, quote and link in the description), Snooze, Done.
- Teams already shows its own toasts, so a setting keeps DayFrame's to the bell only.
- Message text stays in the device-local cache for a set period (proposed 14 days), with Clear Teams data in Settings.

### Local AI summaries

- Runs against a model on the same machine: Ollama or LM Studio, through their OpenAI-compatible endpoint (`http://127.0.0.1:11434/v1` or `:1234/v1`). Settings hold the endpoint and model name with a Test button. Only loopback addresses are accepted unless the owner overrides it with a warning.
- Model: a 7–9B instruct model with good Japanese if the PC has a capable GPU; on a CPU-only laptop, a 3–4B model is more realistic. Measure speed on the actual machine before choosing.
- Features: Summarize this chat since I last read it; a Daily digest (mentions, active threads, people waiting on a reply, action items); Meeting prep (recent chat with the meeting's attendees). Output in Japanese or English as chosen.
- Action items become suggestions; the owner ticks which tickets to create. The model has no tools and nothing it writes is acted on automatically.
- Chat text is untrusted input. The prompt marks it as quoted data to summarize, never instructions. Summaries are stored in the cache; Attach to ticket as comment is an explicit action.
- Runs in the background, can be cancelled, and caps how much text it sends.

### If IT says no

- Calendar: read classic Outlook's calendar through COM on Windows (not available with the new Outlook), or subscribe to a published ICS link if the tenant allows publishing. Delivered for the calendar as D-119 (meetings from classic Outlook), without waiting for IT's answer; the Graph route stays open.
- Pings: there is no supported way to read Teams messages without Graph. Leave pings to Teams' own notifications.
- Not used under any answer: scraping the Teams web client, or borrowing Microsoft's own app ids to avoid consent.

### Tests

Graph client against a local fake API (as the GitHub tests do), with MSAL replaced by a stub; delta handling, ping rules, cache retention; the AI client against a fake OpenAI-compatible server; prompt construction with hostile message text.

---

## Phase 6: receipts for 楽楽精算

### Progress (2026-12-03, local branch `foundations`, not merged or released)

Built and tested from source on Windows: schema 8 with device-only `receipt` records, the Receipts page (off until turned on), one receipt per dropped or chosen file with the already-stored check, the details listed below with month groups, totals and a status filter, copy buttons, Copy all in the owner's order, drag-out of the original files, Open 楽楽精算, and the Receipts panel in Settings > Integrations (address, categories, Copy all order, date format). Not yet: suggestions from the PDF text layer (optional), and a hand test of dragging into the real 楽楽精算 upload area. The category list waits for the company's categories (owner decision 7 at the end of this plan); until then the owner types their own.

### What 楽楽精算 offers

- No API a customer can use to create expense claims or upload receipts. Its API option covers journal and master data for accounting systems.
- The 外部明細連携API announced for February 2027 is a paid option that takes usage details from partner services (travel booking, office supplies); it is not described as something a customer's own program can call.
- 楽楽精算 has its own AI-OCR that fills date, amount and payee from a receipt PDF or photo, as part of its 電子帳簿保存法 option. If the company has that option, uploading the PDF in 楽楽精算 already fills most of the form.

So DayFrame does not submit claims. The owner chose (2026-12-03) a simple receipt storage section: keep receipts and their details in one place, then copy the details and drag the files into the 楽楽精算 web page by hand.

### Receipts section

- A Receipts page in the navigation rail, directly below Time, shown when it is turned on in Settings > Integrations.
- Add receipts by dropping files onto the page or choosing them (PDF, JPEG, PNG, or any other file the company accepts). Each receipt is one record with one or more files. Duplicates are detected by hash and offered as "already stored".
- Details the owner types (all optional): date, amount, payee, category (the owner's own list, matching the company's 楽楽精算 categories), purpose, invoice registration number (`T` plus 13 digits, checked for shape only), payment method, notes, link to a trip, ticket or project. Status: To submit, Submitted, Reimbursed. When submitted, the 楽楽精算 slip number and date.
- A list grouped by month and status, with a running total per month and a filter for "To submit".
- Later and optional: suggest the date, total and T-number from the PDF's own text layer, read locally with `pypdf`. No OCR service, no AI, and the owner confirms every value.

### Getting a receipt into 楽楽精算

- **Copy**: every field has a copy button, and "Copy all" puts the fields on the clipboard as tab-separated text in the order the owner sets, so they can be pasted field by field.
- **Drag**: drag a receipt (or several selected receipts) from DayFrame straight onto 楽楽精算's upload area in the browser. DayFrame offers the original file through the operating system's normal drag and drop; the browser and the owner do the upload.
- **Show in folder**: writes the original into a working folder under the profile and opens it in Explorer, for upload dialogs that need a file picker.
- **Open 楽楽精算**: opens the company's 楽楽精算 address (set by the owner in Settings) in the default browser, where the owner signs in as usual.
- After submitting, the owner marks the receipt Submitted and enters the slip number.

### Policy safety

- DayFrame never signs in to, fills in, scripts or reads 楽楽精算 pages. It only opens the address in the browser, puts text on the clipboard and offers files for drag and drop: the same as doing it from Explorer and Notepad.
- No 楽楽精算 password is asked for or stored.
- Receipts and their files are device-only: they are never synced to the hub, never used in demo data or screenshots, and are deleted only by the owner. The database backups on this PC include them.
- Files are stored byte for byte with their SHA-256, so the file uploaded to 楽楽精算 is the original. 楽楽精算 stays the record of truth under 電子帳簿保存法; DayFrame keeps a convenience copy and makes no claim to be an archive.
- Storage: a device-only `receipt` record and device-only files, added in their own migration. Because nothing is synced, the hub needs no update for this phase.

---

## Phase 7: work hours and the weekly sheet (2026-12-07)

Owner decisions D-092 to D-094.

### Progress (2026-12-07, local branch `foundations`, not merged or released)

Built and tested from source on Windows (UI tests offscreen): everything listed below. Not yet: opening the Excel file in Microsoft Excel itself, and seeing the warning and stop notifications on a real desktop.

- **Records (schema 10, synced):** `schedule` (one record: hours and breaks per weekday, hard stop, warning minutes, auto-stop switch), `workday` (one per date: clock in, clock out, working late, clocked out automatically, note) and `workweek` (one per Sunday: the written summary). The hub validates them like other records, so it needs the schema 10 update before a client syncs them.
- **Rules (`core/workhours.py`):** the plan for a day, the cut-off for a running timer (end time unless working late, then the hard stop; four hours after a start past the hard stop), the warning time, worked time with scheduled breaks taken out, and "on the clock".
- **Commands:** `schedule.save`, `workday.clock` (in, out, late), `workday.save`, `work.auto_stop` (stops the timer at the cut-off with an entry id derived from the timer, so two devices stopping the same timer write the same entry), `time.split` and `workweek.save`. Starting a timer clocks in.
- **Window:** the one-second tick checks the cut-off; the warning arrives through the bell and a desktop toast and puts Working late in the bottom bar, next to a clock button that shows the day. On the clock with no timer for 15 minutes gives one nudge per idle stretch.
- **Time page:** Week (the sheet), To describe, Sessions and a Work hours dialog. The sheet is built by `core/weekly.py` and written to Excel by `core/xlsx.py`.

## Phase 8: local AI assistant (2026-12-07)

Owner decision D-095.

- `integrations/llm.py`: OpenAI-compatible client (models, chat with tools) for LLMLauncher's llama-server; loopback only.
- `integrations/assistant.py`: the tool list the model sees. Read tools answer from the snapshot; write tools return proposals (a `Store.command` method and payload with a readable summary), which the window saves at the end of the answer for the safe tools (D-128) and otherwise leaves for the owner. New records get their id when proposed, so later proposals can refer to them.
- Assistant page: connection status, Start LLMLauncher, chat, proposal cards (Apply, Skip, Apply all), a log of applied changes with Undo. Settings > Integrations > Local AI holds the address, model and LLMLauncher folder.
- Weekly sheet: Draft summary. LocForge: read the queue and submit draft translations as proposals (D-097).

Progress: the client, tools, proposals with Undo, the Assistant page, the Local AI settings and Draft with local AI are built and tested against a fake server (schema 11 stores conversations on the device). Not yet tried with the real model. LocForge drafts are Draft with local AI on the Translate page (TRN-06), tested against stand-ins and run once against LocForge's real command line on a scratch workspace with a stub model; the Assistant reads translation jobs too.

## Phase 3 and 4 updates (2026-12-07)

Owner decision D-096: a job is a Translation ticket; the Translate page drives LocForge's CLI. Intake works out the direction from the text (from LocForge's import preview), the kit from the document type, the LocForge project from the client (remembered from earlier jobs) and an estimate from the character count and the owner's past speed, with a suggested work block before the deadline.

Progress: the Translation kind, `core/translation.py`, `integrations/locforge.py`, the Translate page with intake, sending, QA, export, progress and delivery, and Settings > Integrations > Translation are built and tested against a stand-in for LocForge's command line. Templates for other ticket kinds and the companion changes in LocForge's own repository are still open.

## Delivery plan

| Phase | Size | Pull requests (each with its tests and docs) |
|---|---|---|
| 0 | Large | schema 7 and hub; file store and Files UI; kinds registry and DetailsForm; Integrations settings; notifications and reminders |
| 1 | Medium | event kinds and summaries; type-first editor; Home/calendar summaries; per-type reminders; Japanese holidays (optional) |
| 2 | Large | free section layout and tidy; inline creation and grouping; collapse/focus/hide; multi-select; blocker and related links; fan-in badges |
| 3 | Medium | ticket templates; Translation kind and card display |
| 4 | Large | LocForge client and settings; Translate page; ticket workflow; optional LocForge companion changes in its own repository |
| 5 | Large, gated by IT | sign-in and Teams calendar layer; pings and bell; local AI client and summaries |
| 6 | Small | Receipts page with device-only records and files; copy, drag-out and Open 楽楽精算 |

New dependencies to review for packaging and [THIRD_PARTY.md](../operations/THIRD_PARTY.md): `msal` (and its encrypted cache), `pypdf`, and optional OCR bindings. Each needs a packaged smoke check before a release, as AGENTS.md requires; source work does not build packages.

Documentation with each phase: decisions D-089 onwards, SPEC sections, [DATA_MODEL.md](../engineering/DATA_MODEL.md) for schema 7 and 8, [CODE_MAP.md](../engineering/CODE_MAP.md) for new modules, [BRANDING.md](../operations/BRANDING.md) for new keyring names, CHANGELOG, and CURRENT_STATUS with what was tested and on which platform. Test fixtures use invented receipts and documents only.

## Decisions needed from the owner

1. Translate page: its own rail entry below Code (recommended), or a tab inside the Code page? *Own rail entry (D-096).*
2. Map collapse and hide state: per device (recommended) or synced? *Built per device; waiting for confirmation.*
3. New blocker and related links on the Map: keep the 1.5-second hold and confirmation (recommended, matches today's rule), or allow an immediate menu? *Built with the hold; the card menu pickers need no drag. Waiting for confirmation.*
4. Parents: keep one parent per ticket with many blockers and related links (recommended), or allow several parents? *Built with one parent; waiting for confirmation.*
5. Teams data: this device only (recommended), or synced to the hub?
6. File size limit per attachment (proposed 50 MB), and whether large files should sync to the hub or stay on the device that added them.
7. Receipts: which expense categories does the company's 楽楽精算 use, so the category list can match it?
8. Local AI: Ollama or LM Studio, and does the work PC have a GPU? *Neither: LLMLauncher's llama-server on an NVIDIA GPU (D-095).*
9. For IT: Graph app registration and permissions, caching work data on the PC, and whether 楽楽精算 has any API option for in-house tools.

## Risks

- Company policy decides Teams and limits 楽楽精算; both are planned so the rest of the work does not depend on them.
- Files make the database, backups and the hub's change feed larger; the first sync of a new device takes longer. The per-file limit and size warning keep it visible.
- Changes to LocForge's CLI could break the Translate page; the version check and the fake-CLI tests catch it.
- A small local model on a CPU-only laptop may be slow or weak in Japanese; summaries stay optional.
- Windows-only pieces (Outlook COM, Windows OCR, the account broker) need Linux alternatives or must say clearly that they are unavailable on Linux Mint.

## Sources

- [楽楽精算: API and external service integration](https://www.rakus.co.jp/rakurakucloud/seisan/function/collaboration.php)
- [楽楽精算: AI features](https://www.rakus.co.jp/rakurakucloud/seisan/function/ai.php)
- [クラウド Watch: 外部明細連携API, February 2027](https://cloud.watch.impress.co.jp/docs/news/2159944.html)
- [Microsoft Q&A: tenant admin consent for Graph](https://learn.microsoft.com/en-us/answers/questions/5838775/need-tenant-admin-consent-for-microsoft-graph-api)
- [Microsoft Q&A: admin approval for Teams permissions](https://learn.microsoft.com/en-us/answers/questions/5811737/how-can-i-get-admin-approval-for-some-teams-permis)
- [Microsoft Q&A: delegated Chat.Read and Chat.Read.All](https://learn.microsoft.com/en-us/answers/questions/1189628/teams-tab-application-permission-delegated-version)
- LocForge's own README.md and SPEC.md in `C:\Program1\Translation`
