# Decision Log

## Confirmed product and visual decisions

| ID | Decision |
|---|---|
| D-001 | Desktop first; responsive/mobile later. |
| D-002 | Compact icon rail with tooltips; collapsible Projects contextual pane. |
| D-003 | Today is Home and has no contextual sidebar. |
| D-004 | Three pinned priorities plus due/overdue work. |
| D-005 | Agenda includes appointments, ticket work blocks, personal plans, and routines. |
| D-006 | Three major-event countdowns with optional pinning. |
| D-007 | Projects landing is an all-ticket Kanban. |
| D-008 | Project selection opens its Map; Map/Kanban/Details share tickets (updated by D-066). |
| D-009 | Ticket click opens a side inspector; full Details is separate. |
| D-010 | Full optional ticket structure with checklists, subtasks, dependencies, estimates, deadlines. |
| D-011 | Not Started/In Progress/Processed/Review/Complete (updated by D-063); Blocked is a separate flag. |
| D-012 | Deadline and calendar work sessions are separate. |
| D-013 | Single active timer plus editable manual entries and unassigned time. |
| D-014 | Unfinished work stays overdue until explicitly changed. |
| D-015 | Personal app first; team integration later. |
| D-016 | Personal/team scopes separate; sharing/linking explicit. |
| D-017 | Named map sections with optional classification rules and manual placement. |
| D-018 | One primary map card and optional linked references. |
| D-019 | Unmatched tickets go to a visible Unsorted tray. |
| D-020 | Preserve manual placement until released. |
| D-021 | Section drag previews/updates defining fields and offers Undo. |
| D-022 | Distinct goal/milestone containment, dependencies, and related links. |
| D-023 | Dependency blocking is computed without changing workflow status. |
| D-024 | Compact map cards expand information on selection/zoom. |
| D-025 | Independent child tickets plus lightweight checklist items. |
| D-026 | Default inspector fields and secondary Notes/Activity/files/code areas. |
| D-027 | Quick Add supports tickets, events, notes, and optional field chips. |
| D-028 | Reminders only for explicitly enabled events/deadlines. |
| D-029 | Revision means branch + latest commit ID + release/tag. |
| D-030 | Repository overview first; files/diffs later (updated by D-075). |
| D-031 | Graphite/Cyan wins over the alternate combined concept. |
| D-032 | Real app is a larger dashboard; do not copy the compressed concept-sheet proportions. |
| D-033 | Smaller text is acceptable with configurable scale/density and readable controls. |
| D-034 | Color/style themes are required from the start. |
| D-035 | Windows and Linux support is required. |
| D-036 | User requests an account system, a real database, and local same-account sync. |
| D-037 | Authoritative project files belong in C:\Apps\TimeManager. |
| D-038 | Questions affecting infrastructure must be asked before product code starts. |

## Confirmed infrastructure answers

| ID | Question | Owner decision |
|---|---|---|
| Q-001 | Launch/package model | Installable Windows/Linux desktop, offline-capable |
| Q-002 | Network scope | Automatic same-LAN sync plus manual Sync |
| Q-003 | Sync host | Always-on Linux machine |
| Q-004 | Initial account model | Private username/password account, registered devices |
| Q-005 | Conflict handling | Merge independent fields, review competing field edits |
| Q-006 | Cross-device timers | One account timer online; review offline overlaps |
| Q-007 | Initial themes | Graphite/Cyan, Charcoal/Amber/Sage, Light, System; separate density/text scale |
| Q-008 | Actual Linux CPU/distro and displays | Linux Mint; 1920×1200; x64 assumed until verified |
| Q-009 | Storage protection | Hashed passwords, OS-protected credentials; database encryption is separate |

The owner accepted the recommended answers in this table and supplied Linux Mint / 1920×1200. Exact Mint version and CPU were not supplied.

## Selected engineering choices

SQLite per device, transactional outbox, stable identities, application-level synchronization, and a separate optional hub remain selected. Native Python + PySide6 / Qt Widgets is the selected desktop stack.

## Native application stack

D-039: Use Python, PySide6-Essentials / Qt Widgets and QGraphicsView.

D-040: Bundle scalable QtAwesome navigation glyphs and the current DayFrame application icon.

D-041: Preserve user data, schema/password compatibility and read-only source import into a fresh native profile.

## Source precedence

Direct user decisions govern. Written accepted requirements govern over incidental visual differences in generated screenshots. Record later changes here and update the affected specifications so old mockups do not silently override new behavior.


## Compact-window and login correction — 2026-11-04

D-042: Use compact task rows, board cards and narrow panes. Default window1280×800; minimum980×640. The display resolution is not the native window size.

D-043: No minimum password length, with existing hashes preserved. Remember local sign-in until explicit Options → Log out.

D-044: Restore inline capture, daily tracked total, separate due/overdue groups, board filters, actual checklist checkboxes, real ticket work blocks and editable section rules. Keep native dialogs bounded with fixed actions.


## Calendar and map refinement — 2026-11-04

D-045: Month marks, Upcoming/details/presets and Sunday-first week; clickable time editing.
D-046: Shared Home events/new tickets/timer. Hide Notes UI, preserve data.
D-047: Font/shape/surface profiles: Graphite, Terminal, Paper, Studio.
D-048: Section center = inside; right = after; left = before. Explicitly confirmed by owner.
D-049: Ticket right = dragged child; left = dragged parent; separate from blocking, preview inheritance.
D-050: Hold 1.5s, ghost/progress, release confirmation, Cancel/early-release protection and Undo.
D-051: Collapsible Unsorted project tray; red nonzero count, muted (0).


## Screenshot and label polish — 2026-11-04

D-052: Fix rounded-control artifacts, bright tab separators and clipped project badges.
D-053: Quick Add should expose useful customization with a compact, polished capture flow.
D-054: Theme the main/dialog Windows border/title bars where the native OS supports it.
D-055: Offer preset labels including bug and feature; manual input adds labels. Bug is red, Feature teal/light green. Reuse saved custom labels in suggestions.

## DayFrame identity and repository — 2026-11-04

D-056: The owner selected DayFrame and requested imagegen branding, followed by a GitHub repository and setup for future iterations.
D-057: Version 0.5.0 uses the dayframe Python package, DayFrame application/bundle names, a generated open-frame D icon and wordmark. Preserve existing TimeManager profile/database/session/keyring/sync identities so the rename does not strand data.
D-058: Establish TylerFreemont0712/DayFrame as a private source repository by default. Keep runtime data, credentials and generated builds out of Git. Include current branding, specifications, contribution instructions, issue/PR templates and Windows/Linux build checks.

D-059: Standardize desktop packaging/CI on Python 3.14 after the Linux 3.11.17 Qt binding crash; require Python 3.12–3.14 in source setup. Keep the application/schema/sync unchanged. The exact Mint installation still needs its own live verification.

D-060: The owner requested removal of obsolete implementations, source/version archives, concepts, old logos and unused references. Retain the current native source, current branding, current release, active environment and useful current documentation. Established account/storage/sync identifiers remain stable.

## Writing, history and release cadence — 2026-11-04

D-061: Use natural, concrete language in commits and comments, with no unnecessary assistant/tool attribution or automatic generation trailers. Preserve required third-party attribution. Commit regularly in small, complete units with one purpose so earlier behavior is easy to trace and recover; preserve shared history.

D-062: Ship releases in deliberate waves only on the owner's instruction. Routine source commits and CI do not rebuild packages, replace the current release or bump versions. Suggest a release at task completion for significant unreleased changes, or after 14 days with source changes waiting; documentation/comment-only work does not trigger a suggestion. Ask once, respect a deferral and wait for explicit authorization. The 14-day threshold is the initial project default for "a while". Track the actual packaged baseline in [RELEASES.md](../operations/RELEASES.md).

## Kanban refinement — 2026-11-04

D-063: Rename workflow stages to Not Started, In Progress, Processed, Review and Complete in that order. Preserve stored IDs inbox, ready, doing, review and done so existing records and sync history remain valid. Home's In Progress group follows the renamed stage; completion and dependency checks still use done.

D-064: Kanban dragging gets an immediate destination ghost plate, with no hold delay or confirmation. Hover/cancellation never writes data; dropping changes only status and offers Undo. The map retains its separate 1.5-second hold and confirmation rules.

D-065: Differentiate projects on Kanban with a colored project-key prefix, keeping the suffix and card body neutral. Repeat the hue in project folder icons. The initial color assignment derives from stable project UUIDs, with theme-aware brightness; no database or sync migration is needed.

D-066: Remove the redundant project List view; use Details for ticket tables and calendar deadline navigation.

## Settings organization — 2026-11-05

D-067: Replace the long Settings form with View, Theme, Local data, Sync and Account categories. Keep all existing controls and actions, with bounded scrollable forms and independent View/Theme saves. Preserve field entries between categories and appearance changes; remember the selected category for the session. Show unresolved conflict counts beside Sync.

D-068: Themes are renamed Graphite, Terminal, Paper and Midnight so each can offer several color schemes (Graphite: Cyan, Azure, Mint, Orange, Rose; Terminal: Amber, Green, Ice, Magenta, Mono; Paper: Sage, Clay, Ocean, Plum; Midnight: Lavender, Ocean, Forest, Wine, Ember). The first scheme of each theme is the previous look. A dynamic Colors section in Settings > Theme lists the schemes of the theme being chosen, and every theme remembers its own scheme (`themeColors` preference, device-local). The saved theme id `amber` is now `terminal` and old values are read as such. System has no scheme of its own and uses the choices for Paper and Graphite.

## Appearance and time customization — 2026-11-08

D-069: 90% is the base text size. New profiles start at 90%, and a profile still on the old 100% default moves to 90% once (layout revision 4). The text scale range is 75–140%, with a separate 80–160% heading size. Density gains Spacious, and a corner style can override the theme radius.

D-070: Add the Nord, Catppuccin and Editor themes. Editor collects popular code-editor palettes (Dracula, Tokyo Night, One Dark, Monokai, Gruvbox, Solarized, Rosé Pine, Everforest). New themes include light schemes, so light/dark behavior follows each palette's background instead of the theme name.

D-071: Every theme offers a Custom scheme with a color wheel for its main colors and an Advanced section for per-element colors (buttons, button text, hover outline, accent-button text, headings and bold labels, inputs, selection, warnings, clocks). Unset advanced colors follow the main colors. Custom colors are device-local and stored per theme.

D-072: Interface, heading and number fonts can be chosen from installed fonts, defaulting to the theme's own with fallbacks. Fonts are not bundled or downloaded.

D-073: The time zone is chosen from a searchable list sorted by UTC offset that shows each zone's current time, including whole-hour fixed UTC offsets. Up to three world clocks show the current time elsewhere in the bottom bar.

D-074: Bottom-bar controls and calendar all-day chips size themselves from the active font; the all-day band shows up to four rows and summarizes the rest as "+N more".

## Code area — 2026-11-08

D-075: The Code page becomes a working hub for version control, not only a read-only overview. Each project selects its version control; Git ships first and Subversion (shelves) follows later. A project has one active repository connection.

D-076: Tickets own changesets: saved working-tree changes whose diff is stored in the database and synced so other devices can see and restore them. Git stash creates them and remains a local backup. Switching between changesets restores files into the checkout, shelving uncommitted work first so nothing is lost.

D-077: GitHub gets full read/write API access through a personal access token in Settings > Sync, kept only in the OS credential store. Commit, push, pull, branch switches, merges and deletions require confirmation; push never forces and pull only fast-forwards.

D-078: Other views link to the Code page: a code badge on Kanban and Map cards, Open in Code in their context menus, a Code button in the inspector, and Open ticket / Open in Code in the work-block dialog used by Calendar and Today.

D-079 (2026-11-09): The Code page is a developer workspace with as much detail as possible, all inside the Code section. Tickets show as outlined cards in a fixed-width column whose divider does not move. Changes open in a change browser (file tree, per-file and folder line counts, numbered diff with in-line edit highlighting, unified or split). Working tree, History (commit graph with merges and refs) and Branches tabs join Tickets and GitHub.

## Tickets page and Map clarity — 2026-11-09

D-080: Navigation order is Home, Projects, Tickets, Code, Calendar, Time. Tickets is a ticketing centre with an overview of efficiency statistics, charts and the full ticket table, and a forum-style ticket page with comments and screenshots. Assignee shows the signed-in person until Teams arrive.

D-081: The board inspector becomes a compact read-only summary with all its actions; editing is an explicit Edit. It must not hide the Complete lane at the default window size.

D-082: Tickets record when they were created and completed, and comments and screenshots are synced records (schema 6), so statistics and discussions are the same on every device.

D-083: Dragging a section on the Map carries its nested sections and cards. Links route around unrelated cards; where they must pass under one, portal rings mark it, and hovering a card highlights its links.

D-084: A large, seeded demo workspace and a separate demo preview profile exist for exploring the app without touching real data.

## Stage symbols, Map links, fresh start and Home — 2026-11-10

D-085: Every workflow stage has its own small symbol so a ticket's stage reads at a glance on cards, lanes, menus and tables. The shapes fill up as work advances and each has its own color; shape, not color alone, carries the meaning.

D-086: Map connections must look smooth and whole: arrowheads sit flush on the card they point at, links meet cards at a right angle, and links sharing a side do not overlap.

D-087: Settings > Local data offers Clear workspace for starting with a fresh database. It must be confirmed (typed word and a second prompt) and saves a checked backup first. The account and preferences stay. Because sync has no delete operation, clearing disconnects the device from its hub instead of deleting anything there.

D-088: Home becomes a compact dashboard in the style of the rest of the app: focus and figures, task rows, a week strip of clickable day cards that are filled in with each day's events, a Day Agenda for the selected day, countdown tiles for major events, and upcoming events with a symbol per event type, including birthdays. D-003, D-004 and D-006 still hold.

## Integrations plan and foundations — 2026-12-03

D-089: The owner accepted the phased plan in [FEATURE_PLAN.md](../status/FEATURE_PLAN.md) and asked to start with its foundations: files of any type stored in the database and synced in parts, type-specific details for events and tickets, reminders, a notification centre, and a Settings > Integrations category (schema 7). Later phases still need their own decisions.

D-090: Nothing DayFrame does may risk company policy. DayFrame never signs in to, scripts or reads company web applications such as 楽楽精算, never stores company passwords, uses Teams only through an app IT approves, keeps work data (receipts, Teams data, files marked device-only) on the device that holds it, and sends nothing to cloud AI. Device-only files never sync.

D-091: 楽楽精算 support is a device-only Receipts section: receipt files and the details the owner types, with copy buttons, drag-out of the original file into the 楽楽精算 web page, and a link that opens the company's 楽楽精算 address in the browser. The owner submits by hand.

## Work hours, translation jobs and the local assistant — 2026-12-07

D-092: Work hours ("on the clock"). The owner sets weekly hours with breaks, a hard stop and an end-of-day warning; the schedule is a synced record so every device stops the timer the same way. Clock in/out records the real work day, one span per date. Starting a timer clocks in; clocking out stops the timer. Ten minutes before the end time DayFrame warns with a Working late button. Without it, the timer stops at the end time and the day is clocked out. Working late extends to the hard stop (default 22:00), which always stops it. A timer started after the hard stop stops four hours later. Stops use persisted timestamps, so a timer left running while DayFrame was closed or the PC slept ends at the cut-off, not when DayFrame next opens.

D-093: The unassigned timer is called General work. General work time that has no note yet collects in To describe on the Time page, where it is described, assigned to a ticket or split across several tickets.

D-094: The weekly "What I did" sheet covers a Sunday-first week (as everywhere else) and shows hours worked against scheduled hours, time per project and ticket with notes, completed tickets and a written summary. It is reviewed on the Time page and saved as an Excel file, in English or Japanese. The summary is a synced record per week. DayFrame writes the .xlsx itself, so no new dependency is added.

D-095: Local AI assistant. An Assistant page talks to LLMLauncher's llama-server (OpenAI-compatible, `http://127.0.0.1:9931/v1`); only loopback addresses are accepted and nothing goes to a cloud AI (D-090). The model reads DayFrame freely through tools. Every change it wants is a proposal card that the owner applies with a click (or Apply all), and applied changes are logged with Undo. It can draft the weekly summary and draft LocForge translations, which land in LocForge's Proposals inbox for the owner to accept. Conversations stay on the device. This replaces "the model has no tools" in FEATURE_PLAN phase 5 for the Assistant only; Teams summaries are unchanged.

D-096: Translation jobs are tickets of kind Translation, worked on from a Translate page below Code (FEATURE_PLAN owner decision 1: own rail entry). LocForge stays a separate program that DayFrame drives through its JSON CLI; editing lines opens LocForge's own window. When a job comes in, DayFrame works out the direction from the text, the starter kit and checklist from the document type, the LocForge project from the client, and an estimate from the size and the owner's past speed, with a suggested work block before the deadline. The owner confirms each of these. Updated by D-130 (2026-12-14): LocForge's engine now runs inside DayFrame, so jobs no longer go through LocForge's command line or open its window; the routing rules stand.

D-097: LocForge only knows `human:`, `claude:` and `system:` actors. Drafts from the local model are submitted as `claude:dayframe-local`, so they take LocForge's AI-proposal path and its trust statistics keep them apart from Claude's own. Adding a separate prefix for local models is a companion change for LocForge's own repository. Replaced by D-132 (2026-12-14): drafts are now `ai:<model>`.

## Work codes and the company timesheet — 2026-12-07

D-098: Time is mainly tracked for the company timesheet, which books every hour to a PJCD (company project, PJ名) and a 業務CD (kind of work, 業務内容). DayFrame keeps both in a code library that syncs and can be extended, edited and pruned (removed codes stay so old sessions keep their label). Work types can have a development (開発) and an other (なし) code. The codes themselves are workplace information: they live only in the owner's database, never in the source, tests or documents (2026-12-08). Each project carries a PJCD and a default 業務CD, a ticket may carry its own 業務CD, and a ticket kind may imply a work type (Translation); the work type's 開発 or なし code follows the PJCD's classification. Any session can be set by hand. The Timesheet on the Time page lays the week out like the company sheet (one row per PJCD + 業務CD, a column per day, 合計時間), rounds each day to the nearest half hour, and copies or exports to Excel. Owner choices: per-day sheet with totals, half-hour steps, project and ticket defaults.

D-099: The week calendar shows the work schedule: each work day's hours are shaded with a stripe, breaks are left clear and hatched, and days off stay plain.

## In-house development — 2026-12-08

D-100: DayFrame is developed in-house on the owner's computer. Work is committed in the local checkout only; nothing is pushed, and no pull requests, issues, releases or CI runs are created on GitHub. The owner uploads to GitHub personally when wanted. Workplace information (the timesheet's work codes, company projects and clients, company systems) lives in the local database, never in the source, tests or documents, so the code can be shared without it.

## The Assistant's thinking and chat — 2026-12-08

D-101: The owner approved [ASSISTANT_PLAN.md](../status/ASSISTANT_PLAN.md) in full, with its proposed answers to the open questions: (1) the full thinking of every answer is kept on the device, up to about 1 MB per answer, with a note where anything longer was cut; (2) thinking is open while the answer is written and folded afterwards, and Settings can make it always open or always folded; (3) thinking levels are Off, Quick, Normal and Deep, with Normal as the default, and only levels the server is confirmed to honour are offered; (4) Answer now may restart the request with thinking off, using what was thought so far; (5) the Inspector, which shows exactly what was sent and received, is opt-in and off by default; (6) earlier thinking is never sent back to the model; (7) thought titles come from the thought's own text, with no extra model calls.

## Assistant sidebar, Trash, ticket views, templates and notes — 2026-12-08

D-102: Projects, tickets and events can be deleted, not only archived. Deleting moves them to a Trash that syncs (sync has no delete operation, so a deletion is a synced mark), from which they are restored with everything deleted along with them; deleting permanently is a separate, confirmed step that acts on this device only. Time tracked on deleted work stays on the timesheet. The local assistant can delete and restore through proposal cards like every other change, but never delete permanently. Map sections keep their existing removal with Undo.

D-103: Tickets can be made from templates. DayFrame ships translation templates (a piece, a review, terminology, a whole job with its scope check, review, delivery and wait for feedback, a delivery) and administrative ones (waiting for an email reply, an email that needs action, sending something, approvals, meeting follow-ups, expenses, paperwork), and the owner can save any ticket as a template. Email and Administrative become ticket kinds whose state says when they are waiting on someone else. Translation jobs get follow-up tickets from the Translate page. Templates are offered wherever tickets are created and to the local assistant.

D-104 (updated by D-120): Notes come from the owner's Obsidian vault rather than a new store in the database. The vault stays the source of truth and is never synced or copied by DayFrame; a device-local search index lets the Notes page, the local assistant and other tools (through a stdio MCP server, `python -m dayframe.notes_mcp`) find notes and read them a section or a bounded piece at a time, so small local models keep their context for the question. DayFrame writes only new notes and additions in its own folder, edits the owner makes on the Notes page, and ticket notes; the assistant's writes are proposals with Undo. Folders and files named like passwords, secrets or credentials, dot folders and the folders the owner leaves out are never indexed, shown or sent to a model. The older in-database notes stay hidden with their data kept; the new Notes page does not use them.

D-105: The Assistant page gets a side pane of conversations (folders, pinning, search, several at once) and per-conversation modes. A mode adds a focus line to the system message and sends only the tools it needs; this trades breadth for context on small local models, and General keeps every tool.

## Ticket codes, links, event tickets and a fuller Assistant — 2026-12-09

The owner asked for the changes below on 2026-12-09 and answered the first four questions about them. The remaining questions were left unanswered; the choices marked "default" are the ones offered as recommended, taken so work could go ahead, and the owner can change them.

D-106: Tickets connect to the timesheet's codes. A ticket can carry its own PJCD beside its 業務CD, and a work code can name the labels it books (for example a 業務CD for the Meeting label). A session books, in order: its own codes, the ticket's own, a label's code, the ticket kind's work type, then the project's defaults (owner's choice: a label's code ranks below a code set on the ticket). When several labels name codes, the first in alphabetical order (the order a ticket keeps its labels in) wins.

D-107: Tickets connect to other tickets and documents. Related links may join tickets in different projects (a translation job and the work ticket it belongs to); they never block and the Map draws only those inside the project. Dependencies and parentage stay inside one project. A ticket also keeps references: files or folders on disk by path (not copied; opened from the ticket), notes from the Obsidian vault and web links. Owner's choice: all four kinds.

D-108: Smaller ticket changes. Quick Add's ticket details get a Schedule tab whose date and times create a work block in the same transaction as the ticket; the deadline stays separate (D-012). Double-clicking a ticket's title on Home opens its ticket page. Kanban cards (every board) and the Tickets table mark tickets due today, or overdue, in red and those due on the next work day in orange; the next work day skips days without work hours (Saturday and Sunday when work hours are off) and days covered by a Holiday event.

D-109: The local AI sees all of a ticket: its comments with their screenshots, its files, its links and references, and its codes. It reads text from common file types (plain text, Markdown, CSV, JSON, HTML, Word, Excel, PowerPoint and PDF, a piece at a time) and looks at images when the loaded model reports vision. Owner's choice: text extraction with PDF support (adding the pure-Python pypdf library) and vision that turns on when the model supports it. A ticket's page and inspector offer Ask the Assistant, which opens a conversation about that ticket (default). The Assistant header picks the model, and each LLMLauncher mode (`model@mode`), from the models the local server lists, per conversation, instead of using one configured model (owner request).

D-110: Events become tickets (owner's choice). Defaults for the details: work events (Meeting, Appointment, Work session, Other event) are tickets of kind Event that keep the event's date, times, location, type, color, reminders, repeat and countdown, so the calendar, Home and reminders show them as before and time, comments, files, checklist and codes work as on any ticket. Birthdays, holidays, trips, personal plans and routines stay plain calendar entries. An event ticket's project is chosen when it is made, defaulting to a Calendar project created once. Event tickets stay off Kanban lanes, the Map, Home's task lists and the Current view while Not Started or Complete, and complete themselves once they have ended. Existing work events are turned into tickets once, on request, with Undo. A Meeting ticket carries the Meeting label, so D-106's label codes apply. As built: the ticket links to its event (`events.ticket_id`) rather than copying the event's fields, so the calendar code is unchanged; a new event may still choose No ticket, calendar only; a ticket completes itself once per end, so one reopened by hand stays open, and moving its event later reopens one that completed itself; yearly events never complete their tickets; events the Assistant proposes stay plain until Make tickets.

D-112: Completing planned work puts it on the timesheet (owner's request, 2026-12-09). An event's dialog has Complete event and a work block's dialog has Complete work. Either saves the form, then books a session of the ticket from the planned start to the planned end (or to now, if it is still going), so the ticket's codes apply as for any session. A running timer gives up the overlapping time: the part it ran before the start becomes a session, and it counts on from the end. A completed event's ticket is Complete; a work event that is not a ticket yet becomes one first. A completed block leaves the calendar. Ctrl+Z undoes all of it, giving the timer its time back while it is still the same run. Meetings and other event tickets also sit on the Projects tab (Kanban and the Map) in every stage like any ticket, correcting D-110's default; Home's task lists and the Current view still leave them out while Not Started or Complete. The event's dialog edits its ticket's project, stage, priority and labels; moving the ticket to another project leaves its parent, blockers and Map placement behind and is refused while it has child tickets. Defaults chosen here: all-day and yearly events cannot be completed, and completed blocks are archived rather than kept as a separate done state, so no schema change is needed.

D-111 (updated by D-120 and D-123): Labels organize notes too (defaults). The Notes side pane lists the vault's tags with counts and filters by one; Save to notes writes the ticket's labels as tags; New note offers a Meeting note (date, attendees, agenda, decisions, action items and the ticket) tagged meeting.

## Add, booking, web, scanned PDFs and coding — 2026-12-09

The owner asked for the changes below on 2026-12-09 without being asked further questions; the details marked "default" were chosen so work could go ahead.

D-113: One Add for tickets and events, and booking meetings from the calendar (owner's request). Quick Add becomes Add: one Type list holds the ticket kinds and the event types and the form follows it, nothing a ticket or event needs is left out of Details (its PJCD and 業務CD included), and an Advanced tab holds the rest; Quick add names only the bottom-bar box. Ended work events show on the calendar whether their time is on the timesheet, Complete event books one, and Book past events books several after a review dialog. Codes a ticket's rules leave unset start on a best guess (default): earlier sessions vote, those of the ticket itself and of tickets with the same title (a meeting series) most, then shared labels, the same kind and the same project, then General work's defaults; whatever the owner keeps becomes the ticket's own code. A label can name its PJCD and 業務CD from Time › Work codes… (one code per kind per label). Projects can be hidden from All projects lists on one device (a device preference, so the owner's personal DayFrame tickets stay out of work lists); picking the project still shows them and the timer's ticket always stays. Double-clicking a Map card opens its ticket page. The assistant can do the same booking (complete_events, label_codes) through proposal cards; it asks before choosing codes it would have to guess.

D-114: The assistant may use the web for public information (owner's request). Defaults: only published search APIs, never scraped result pages; with no settings it uses Wikipedia and DuckDuckGo's Instant Answer API, and the owner can add a Brave Search API key (in the OS keyring as `DayFrame.websearch`, never in the database or sync) or a SearXNG server of their own, or switch web access off. Fetching is limited to public addresses (checked again on every redirect), honours robots.txt, identifies itself honestly, caps a page at 2 MB, and page text is framed as information, never instructions. Searches naming a ticket key or a work code are refused so workplace details do not leave the computer through a query; the assistant is told to keep such details out of searches. Web tools go to the General, Notes, Translation and Coding modes.

D-115: Scanned PDFs are read in any way the computer allows (owner's request, from DAYFRA-383C78). Pages without a text layer are rendered with PDFium (the pypdfium2 package, BSD-3/Apache-2.0), then read with an OCR engine already on the computer (Tesseract with Japanese and English, otherwise Windows' own OCR through PowerShell), or shown to a model with vision a page at a time (within the four-image limit). Nothing leaves the computer (D-090, D-095). When neither is available the assistant says which pages are scanned and what would read them. OCR text is marked as possibly misread.

D-116: The local AI gets a coding mode with its own visible space (owner's request). The Assistant page has Assistant and Coding tabs; a coding conversation shows a purple Coding banner with its folder and is marked in the conversation list. The folder is chosen per conversation from the Code page's checkouts or any folder, and paths never leave it. Reading, searching and read-only git run freely; edits, new files, deletions and commands are proposals with their diff or command shown, applied one by one (Apply all writes edits but leaves commands to their own Apply). An edit records only the text it replaces and a hash of the file, so applying refuses if the file changed since, and Undo refuses if it changed again after; files keep their own line endings. Commands run in the folder (PowerShell on Windows) with a time limit, in the background, and their output goes back to the model with the next message. Default: coding answers may use up to 30 tool rounds. The Assistant transcript also drops message boxes (owner's request): answers read as plain text, the owner's messages are marked at the edge, and conversation text is slightly larger.

## Timesheet fill and coding tools — 2026-12-10

D-117: Worked hours go to the timesheet in full (owner's request). Each worked day books its hours: General work's row (the owner's 教育 codes) takes what is left after meetings, leave and other booked work, so a one-hour meeting turns 7.5 h of General work into 6.5 + 1.0. A day's hours are its scheduled hours; overtime appears only when the day is marked Working late (残業), which books the clocked hours when they are longer, or when booked work itself passes the day. Defaults: a day is filled once it has begun and has clocked or tracked time, so days off and days still to come stay empty and leave is booked with its own code; the fill needs General work's PJCD and 業務CD and can be switched off on the Timesheet; time tracked on General work's codes is absorbed rather than added, and the tracked total stays what was tracked. The fill is computed when the sheet is shown, so no sessions are written for it and later bookings move time out of it at once.

D-118: The Coding space works with the whole folder, in safe mode (owner's request). The local AI may read anything in the folder it is attached to: tool and build folders are listed (marked, and skipped only by pattern listings and searches), files up to 20 MB are read, and UTF-16 and Shift-JIS (cp932) files are read and changed in their own encoding. It can move and rename files and folders, and git blame joins the read-only git views; commits and other git changes are commands. Safe mode stays: every edit, move, deletion and command waits for the owner's Apply or Run. A command runs in the folder, one at a time, with environment variables that look like secrets (tokens, passwords, API keys, the hub's TM_HUB_ variables) left out and git told never to prompt; its time limit can be up to 30 minutes, and the time limit or Stop ends the whole process tree it started. Default: commands still run in the folder itself with network access; a copy of the folder or no network stays an idea.

## Meetings from Outlook — 2026-12-10

D-119: Meetings come in from classic Outlook on this computer (owner's choice; FEATURE_PLAN phase 5 "If IT says no", without waiting for an answer about Graph). DayFrame reads Outlook's calendar through Outlook's own object model with PowerShell: each meeting's title, times, place, categories and meeting and response states only, never its message, attendees, organizer or join link (Outlook guards those), and it signs in nowhere and registers no app. A closed Outlook is started in the background and closed again; the new Outlook cannot be read this way. While DayFrame is open it reads every 15 minutes, and Import from Outlook reads at once, from this week's Sunday to four weeks ahead; all-day, free, cancelled and declined items are left out. Each meeting becomes a Meeting ticket in the Calendar project, or joins an event the owner already entered for it (same day and times, or overlapping with one title inside the other); the link lives in the event's details, so no schema change is needed. Outlook's changes follow unless the owner changed that field; an imported meeting still to come that leaves Outlook goes to the Trash and comes back if it returns, one the owner deleted stays deleted, and a booked meeting is left as booked. Codes come from fixed rules: the ticket's own codes, its labels (a label that books a work code joins the ticket when the title names it as a word of its own or it is one of the meeting's Outlook categories; this stands in for "title or organizer contains X"), the codes the latest meeting with the same title was given, then the project. A meeting that ended this week and whose PJCD and 業務CD the rules decide goes on the timesheet by itself, with Undo; an undone one is held for Book past events. The rest wait in Book past events with best guesses (General work's codes among them), or the local AI proposes their codes as cards (Settings › Integrations › Ask the local AI about the rest). Booked meetings come out of the General work fill (D-117). Imported meetings are ordinary events and tickets holding what the owner would otherwise type, so they sync like typed ones; the owner's workspace has no hub set up. Defaults: off until switched on in Settings › Integrations, booking on once it is.

## Knowledge: DayFrame's own notes — 2026-12-11

The owner asked on 2026-12-11 for a large update of notes, so that tools write and organize notes for nearly every ticket and the notes become a "Brain" the local AI and Claude can use for accurate answers, as DayFrame's own system rather than an Obsidian vault. The owner answered every question below; [KNOWLEDGE.md](KNOWLEDGE.md) describes the result in detail.

D-120: Notes are DayFrame's own knowledge system, called Knowledge in the rail (updates D-104). Notes are database records like tickets: written through Store.command with their outbox rows, kept in backups and synced through the hub, with Undo. The owner's Obsidian vault is imported once (Import a Markdown folder…), and vault support is then removed: no vault reader, Open in Obsidian or vault settings.

D-121: Every ticket has a note from the moment it exists, existing tickets included. A ticket note holds a facts block that always shows the ticket as it is now (key, project, kind, stage, priority, due date, labels, codes, links, references, description and checklist), a timeline that only grows (created, changes of stage, priority, due date, title and project, comments, sessions with their notes, work blocks, files, completion), a summary the local AI drafts when the ticket is finished, and the owner's own section, which DayFrame never overwrites. Notes on tickets show on the ticket page, where the owner's section is edited in place. As built: the facts block and timeline are drawn from the records each time the note is shown, so nothing is copied or rewritten; only the owner's text, the summary and a change log of ticket fields (activity records, new in schema 19, synced) are stored. Stage changes made before schema 19 are not in timelines; creation, comments, sessions, blocks, files and completion are.

D-122: Daily, weekly and monthly notes. Each working day has a daily note from the morning that stays live through the day: the plan (events, work blocks, tickets due and overdue), work done (clock times and sessions per ticket), tickets created and finished and stage changes, meetings and notes written that day, and the owner's own lines. Weekly notes (Sunday-first, with the week's What I did summary) and monthly notes roll the days up. Past days with activity have their notes too. Date folders are Year › Month › Day.

D-123: Organization (updates D-111). Notes have no single home: the side pane offers By date and By project as equal views, beside note types, tags and an Inbox. The types are ticket, daily, weekly, monthly, meeting, project overview, person or client, reference (how-tos, procedures, glossaries) and free notes. Every Meeting gets its note automatically, Outlook imports included. Each project has an overview page. Person and client pages are made automatically from translation clients and from names written in a meeting note's attendees (Outlook gives DayFrame no attendees, D-119); duplicates can be merged. Quick capture puts a note in the Inbox, and DayFrame (and the local AI when it is on) suggests where to file it.

D-124: Editing and links. One live Markdown editor (headings, emphasis, lists and checkboxes styled as they are typed; stored as Markdown). [[Note links]] with completion and backlinks; ticket keys, dates, people and projects mentioned in text link themselves; #tags share colors with ticket labels; a graph view draws how notes, tickets, people and projects connect. Every save is kept in a version history that can be compared and restored. Images and files can be put in notes, and the owner can define note templates per type. Generated text is in English. Semantic search with a local embedding model is deferred (owner's choice: later).

D-125: The local AI and Claude. Automatic notes come from rules and need no model. The local AI reads every note, private ones included, and writes only proposals that the owner applies, with Undo. Claude reaches the Brain through DayFrame's MCP server (`python -m dayframe.notes_mcp`), which now reads DayFrame's database: notes, plus tickets, calendar and time read-only, and it can propose note and ticket changes that wait in a Review queue in DayFrame until the owner applies or skips them. Claude never sees a note marked private or tagged with a private tag (#private by default), and never sees text that looks like a secret.

D-126: Deleting a ticket keeps its note, marked as belonging to a deleted ticket; restoring the ticket reconnects it, and Delete permanently asks whether the note goes too.

D-129: The local AI uses skills (owner's request). A skill is a folder holding a SKILL.md in the open Agent Skills format: a name and a description in its front matter, then instructions, with any reference files beside it. DayFrame ships two of its own, knowledge-notes (notes in the Markdown DayFrame shows: meetings with an Attendees line, decisions, checklists, links, tags) and presentations (a storyline, one point per slide, speaker notes, Marp Markdown that exports to PowerPoint or PDF), written for DayFrame rather than copied, because the popular public ones teach syntax DayFrame does not render or depend on scripts a local model cannot run. The owner's own skills, and skills from others, go in the profile's skills folder (not backed up or synced; one with DayFrame's name replaces it). To keep the context small, an answer is told only the names and short descriptions of at most three skills that fit the latest requests, chosen by the words they share with the skills' names and descriptions (words few skills share count most) plus any skill the conversation already read; with none fitting it gets one line. The model reads a skill's instructions with use_skill only when it needs them, a piece at a time, and its other files only when the instructions point to them. Files outside the skill's folder and scripts are never read or run. Settings > Integrations > Local AI > Assistant skills turns skills off and opens the folder. Third-party skills are added only by the owner.

D-128: The local AI gets more room and acts on its own (owner's request, updates D-095, D-104 and D-125 for the local AI only). One answer may use 24 tool rounds instead of 8, and when they run out it is told so and says what is left, with Continue, rather than that it has no tools. Every conversation mode can search, read and write Knowledge. Changes Undo takes back (notes and additions to them, tickets, projects, comments, events, work blocks, templates, archiving and restoring) are saved when the answer ends, without asking, and their cards and Ctrl+Z undo them; deleting or removing anything, time and the timesheet, work codes, the timer, run_command and coding changes still wait for the owner, as does any tool added later until it is named as safe. Settings > Integrations > Local AI can turn this off. The local AI may also take screenshots of this computer's screen (DayFrame minimizes itself for a moment) or of DayFrame's window, sees them when its model reads images, and can keep screenshots and images it looked at as pictures in notes and comments; Settings can turn screenshots off. Claude through the MCP server is unchanged: its proposals still wait in the Review queue and it gets no pictures.

D-127: The update ships in phases, each committed when it is complete and tested: (1) the data model, automatic notes, the Knowledge page, notes on the ticket page, the vault import and the local AI and MCP server on the database; (2) the Inbox and filing suggestions, templates, images and files, version history and the Review queue; (3) the graph view and merging people.

## The translation workbench moves into DayFrame — 2026-12-14

The owner asked on 2026-12-14 for LocForge's features to become part of Translate: a native, local version rather than a copy, using the local AI and the OCR on this computer, with a full makeover in DayFrame's look. The owner answered every question below.

D-130: LocForge is retired as a separate program. Its engine (formats with inline tags, the deterministic fill, flags, QA and confidence, termbase, memory, rules, proposals, review sheets, the learning loop) is rebuilt inside DayFrame in `dayframe/translate`, which has no Qt. LocForge's workspace is migrated once: DayFrame copies locforge.db read-only with SQLite's backup API and never writes to it, so LocForge stays on disk untouched; after that DayFrame no longer calls LocForge (updates D-096). The work packets and Claude routes (MCP server, CLI, packets) are dropped.

D-131: The workbench keeps its own SQLite database in the translation folder of DayFrame's profile, beside timemanager.db, one per DayFrame account so accounts stay apart; the migration fills the account that runs it. It is device-only (never synced) and is included in DayFrame's backups. Its schema is LocForge's revision 0005, numbered schema 1, so the migration is a copy. Translation jobs stay tickets of kind Translation with their deadlines, estimates, work blocks and time, and they sync as before. Each existing job is relinked to its migrated document, keeping its progress, QA counts and files; a job whose document cannot be found keeps its files and is marked to import again. Client and project names from LocForge live only in the database, never in source, tests or documents.

D-132: The local AI drafts, and the owner decides (replaces D-097). On request (one job, a filter or a selection) the local AI drafts the lines the deterministic fill could not, with glossary, memory and context in its prompt, in the background with Stop. It uses the model LLMLauncher has loaded, chosen per run: the Draft dialog may pick another preset, and DayFrame asks LLMLauncher to switch. Drafts are written as `ai:<model>` and wait in the Proposals inbox; only the owner accepts or rejects, and an accepted draft feeds the memory and the learning loop. The loop runs on request from the Learn tab and quietly after a job is marked delivered; the Learn tab shows whether it works (the weekly share of lines approved as they were, and corrections by where the text came from). `claude:` history from LocForge is kept and counts as AI work. The Assistant gets a Translation mode that searches the memory and termbase, reads a job's lines, explains a line and proposes drafts or terms into the same inbox; it never approves.

D-133: OCR. next-ocr (Qwen3-VL 8B run by llama.cpp) is the main reader for scans, pictures and storyboards. Windows OCR reads each page again as a check, and lines the two disagree on are marked to check against the page (LocForge used RapidOCR through docling; DayFrame has neither). The model and runtime live in E:\LLM\ocr beside the local AI by default, with a folder setting; DayFrame never downloads them. The chat model is unloaded while OCR runs and loaded again afterwards.

D-134: One rail entry, Translate, with inner tabs: Jobs, Editor, Proposals, Termbase, Memory, Rules, Learn and Stats, and a Ctrl+K command palette. It uses DayFrame's themes, density, font scale and panel sizes, not LocForge's look. Japanese↔English only. Windows only for now: on Linux the page says so.

D-135: Seeing the result. The editor shows a live sketch of the edited text as it would appear (the slide's shapes, a Word paragraph, an Excel cell, a subtitle frame, a game text box), marking overflow, and an Exact preview drawn by PowerPoint, Word or Excel in the background (Windows, through COM). The editing modes LocForge never finished come too: Chips, Align with a phrase table, Box with kinsoku rules, and Scene view with character profiles.

D-136: Libraries. The workbench uses SudachiPy with its core dictionary, RapidFuzz, pyahocorasick, simplemma, charset-normalizer, lxml, openpyxl, python-docx, python-pptx, pdfminer.six and Pillow. It does not use SQLAlchemy, Alembic, pydantic, typer or mcp: storage follows DayFrame's own sqlite3 and migration style.

D-137: The work ships straight through in phases, each committed when it is complete and tested: (1) the engine and its database; (2) readers and writers; (3) the migration, relinking jobs and removing the LocForge client; (4) the Translate page; (5) local AI drafts and the Assistant's Translation mode; (6) OCR; (7) previews; (8) the learning loop on the page; (9) the new editing modes.

D-138: The editor's modes are views of the one translation, not separate editors. Text, Chips, Align and Box (F3 to F6) each write into the same editor as one undoable edit, so approval, drafts, the checks and the preview behave the same whichever is open. Align proposes links when it is opened (glossary hits, with forms the glossary forbids linked as "avoid"; placeholders and numbers; saved phrase pairs; co-occurrence across the project's approved lines); only alignments the owner saves feed the phrase table, which is derived from them and offered in Chips' alternatives and the local AI's brief. Box mode writes breaks in the form the source uses (a real line break, `\\n` or `<br>`) and stores the document's box size in the workbench setting the preview reads. Scenes come from a scene key pattern, the storyboard cut, slide, sheet or page, the line keys, or runs of lines. Character profiles belong to a project and match speakers by name; they are shown with each line and given to the local AI. These live in schema 2 of the translation database (alignments, phrase pairs, character profiles), added in place; LocForge never had them.

D-139: Translated documents are fitted to their layout, decided 2026-12-14. PowerPoint, Word and Excel measure the translated file themselves through COM (each slide shape's text height and lines, Word text boxes that overflow and fixed-height table rows, Excel cells' widths and wrapped heights) and report problems: text that runs out of its box, shrinks below a floor, grows off the slide or over another shape, or is cut off in a cell. The local AI fixes everything it is allowed to on its own (spacing and margins, bigger or moved boxes, a smaller font down to a floor, shorter wording), checks the result in Office again and then shows each changed slide, page or cell before and after; the owner accepts or undoes per slide or per change. This widens D-132 for fitting only: the AI applies its changes to a review copy, and nothing reaches the export, the memory or the learning loop until the owner accepts it; accepted wording is approved by the owner. The owner allowed all four kinds of change, and each can be switched off per project with its limits (font floor 85%, margins to half, line spacing to 90%). Drafts are written scene by scene with the scene's lines, speakers and each line's room. Word and Excel are fitted as well as PowerPoint. No local model reads pictures yet, so the AI works from Office's measurements rather than from the slide picture. Run the pipeline on a job (2026-12-15) chains fill, scene drafts and the fit in one worker and stops where the owner's review begins; the fit then measures drafts still waiting in Proposals, a shorter wording supersedes its draft, and undoing it restores the draft.

D-140: The assistant's tools were checked mode by mode, decided 2026-12-15. The Translation mode reaches what the workbench knows beyond lines, memory and terms: a line's scene and room, the Proposals inbox, Learn's figures, character profiles and saved phrase pairs, and for PowerPoint, Word and Excel jobs measure_layout and fit_layout, whose changes wait on the Fit tab like a run from the page. It still cannot accept, reject or approve anything (D-132). The General mode gets the same workbench access; translation tools are sent only when the workbench can be opened. The Coding mode gets the whole ticket system (find, read, create, update, comment, archive, delete, restore, templates, sections, projects and work blocks), because the owner files bugs and follow-ups while coding; its ticket changes are cards to apply, as in every mode. The other modes gained the few tools they were missing (removing work blocks and codes, Trash and restore in Admin, updating tickets in Notes).
