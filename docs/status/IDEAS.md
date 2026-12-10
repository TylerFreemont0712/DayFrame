# Ideas and future work

The single place to collect everything DayFrame might do next. Nothing here is delivered; [CURRENT_STATUS.md](CURRENT_STATUS.md) is the source of truth for what works today. When an idea is accepted, record the decision in [DECISIONS.md](../product/DECISIONS.md), specify it in [SPEC.md](../../SPEC.md), and remove or mark it here once it ships.

## How to use this file

- Add new ideas under the matching area with a one-line summary and, when useful, a short "why" and the source (owner request, spec section, decision ID).
- Keep each entry small. If an idea grows a design, give it its own document under `docs/product/` and link to it from here.
- Status tags: **planned** (already promised in the spec or decisions), **proposed** (not yet accepted by the owner), **parked** (deliberately postponed).
- Never describe an idea as available in README, CURRENT_STATUS or the UI until it is implemented and tested (SPEC §3).

## New feature proposals

These three fit the existing data model and would reuse current records rather than adding new storage concepts. They are **proposed** and need an owner decision before work starts.

### 1. Weekly review: plan versus actual

A Time-page view (or a Today card on Sundays/Mondays) that compares, per ticket and per project for the selected Sunday-first week:

- estimate (`ticket.estimate_min`) versus tracked time (`time_entry` rows),
- scheduled work blocks (`block`) versus time actually tracked inside or outside those blocks,
- tickets completed, tickets that went overdue, and carried-over pinned priorities.

Why: DayFrame already captures estimates, blocks and entries but never closes the loop. A short weekly reflection makes estimates more accurate and shows where unplanned work went. Reuses `planning.py` week bounds and `domain.day_bounds`, so totals split at midnight in the configured timezone exactly like the utility bar. Read-only at first; no schema change.

### 2. Command palette

Extend Ctrl+K from ticket search into a keyboard palette that searches tickets, events and projects and also runs actions: "Start timer on…", "Go to Calendar", "New event tomorrow 14:00", "Pin…", "Sync now", "Switch theme".

Why: the spec asks for keyboard-operable essential workflows (SPEC §15) and event search is already planned (SPEC §10). A palette gives one consistent entry point, and every action maps onto an existing `Store.command` method or window navigation call, so it adds no new write paths.

### 3. Ticket templates

Save a ticket's checklist, labels, estimate, component and description as a named template per project, then create new tickets (or a parent with children) from it in Quick Add.

Why: recurring kinds of work (release checklists, bug triage, weekly chores) currently need retyping. Templates would be ordinary synced records owned by the account, created through the same transactional command/outbox path as tickets, and Quick Add would prefill fields rather than bypass validation.

## Owner requests, 2026-12-03

**Proposed.** The phased design, the open owner decisions and the feasibility findings are in [FEATURE_PLAN.md](FEATURE_PLAN.md).

- **proposed** Type-specific event fields and summaries: birth year and age for birthdays, anniversaries, trip legs and lodging, meeting links and agendas.
- **proposed** Free-moving, resizable, collapsible and hideable Map sections; easier section creation; multi-select; blocker and related links from the Map.
- **proposed** Attachments of any file type stored in the database and synced in chunks.
- **proposed** Ticket templates (idea 3 above) with a Translation ticket kind.
- **proposed** A Translate page below Code that drives LocForge through its JSON CLI.
- **proposed** Microsoft Teams calendar layer, ping notifications and local-AI summaries, subject to the company allowing a Graph app. Meetings themselves already come in from classic Outlook (D-119); Graph would add attendees, join links and pings.
- **proposed** A device-only Receipts section: store receipt files and details, copy fields and drag files into the 楽楽精算 web page by hand. DayFrame never talks to 楽楽精算.
- **proposed** Desktop notifications and the planned reminders (D-028) as one mechanism.

## Owner requests, 2026-12-07

**Accepted** (D-092 to D-097); the design is in [FEATURE_PLAN.md](FEATURE_PLAN.md) phases 7 and 8 and the updated phases 3 and 4.

- Work hours with clock in/out, an end-of-day warning, Working late and a hard stop for the timer.
- General work timer and a To describe list for time that still needs a ticket or a note.
- Weekly "What I did" sheet on the Time page and as an Excel file, in English or Japanese.
- Assistant page for the local model from LLMLauncher, with proposals applied by the owner.
- Translation tickets and a Translate page driving LocForge, with intake that works out direction, kit, project and estimate.
- **proposed** Pause the timer automatically during scheduled breaks.
- **proposed** A watched inbox folder that turns new files into Translation jobs.
- Work-code library, a Timesheet laid out like the company sheet and work hours on the week calendar (D-098, D-099, accepted and delivered unreleased).
- **proposed** Choose the PJCD and 業務CD for the running timer from the bottom bar, instead of setting them after it stops.
- **proposed** Read the code list from the company's Excel timesheet, so new PJCDs arrive without typing.

## Owner requests, 2026-12-08

**Accepted (D-101) and delivered unreleased.** The phased design is in [ASSISTANT_PLAN.md](ASSISTANT_PLAN.md); checked against LLMLauncher's real server on 2026-12-08 (see CURRENT_STATUS.md).

- A truthful live status for the Assistant: model loading, reading the conversation, thinking with token counts, budget and speed, tools, writing.
- A thinking timeline: titled thoughts in full, tool calls with their arguments and results, rounds, and time and token figures per answer.
- Thinking levels, Answer now, Think harder, Ask again, and edit and resend.
- Copy, export, find, a better conversation list, links in answers, slow-answer notices and an opt-in request Inspector for the Assistant.

## Owner requests, 2026-12-09

**Accepted (D-113 to D-116) and delivered unreleased:** one Add dialog for tickets and events, booking meetings from the calendar with guessed codes, label codes, hidden projects, Map double-click, scanned PDFs, web access and the Assistant's Coding space.

- **proposed** Run coding-mode commands without network access or in a copy of the folder, so a wrong command cannot reach outside the project. Today they run in the folder itself, without secret environment variables, one at a time, with Stop (D-118).
- **proposed** Let the coding space open a git branch per conversation and commit applied edits there, so a session's changes can be reviewed together on the Code page.
- **proposed** Keep a short list of trusted sites the assistant may read without a search, such as the owner's own documentation.

## Planned and previously requested work

Collected from [SPEC.md](../../SPEC.md), [DECISIONS.md](../product/DECISIONS.md), [CURRENT_STATUS.md](CURRENT_STATUS.md) and the area documents.

### Calendar and reminders
- **planned** Weekly/monthly recurrence rules with exceptions instead of generated rows (SPEC §8, CALENDAR_AND_MAP).
- **planned** Reminders, only for explicitly enabled events and deadlines (D-028).
- **planned** Event search alongside ticket search (SPEC §10).
- **planned** Routines with occurrence/completion state (SPEC §2).
- **proposed** Use the event-type symbols from Home in the Calendar's Upcoming list, month marks and week chips as well.
- **proposed** Drag a ticket from Home's task list onto a day card to schedule a work block on that day.

### Tickets, Kanban and Map
- **planned** Manual ordering within a Kanban lane (TKT-05).
- **planned** Per-project workflow customization (TKT-02).
- **planned** Goal and reference objects; linked map references (D-018, D-022).
- **planned** Inspector Activity and Files/attachments tabs (TKT-04, D-026).
- **parked** UI for the older in-database notes; saved notes stay intact (SPEC §10). The Obsidian-based Notes page (D-104) is delivered instead.
- **idea** Notes: semantic search with a local embedding model next to the trigram index, and suggesting related notes on the ticket page.

### Time tracking
- **planned** Stronger cross-device timer leasing instead of the advisory shared record (TIME-01).
- **planned** Audit trail for manual time corrections; daily and project summaries (TIME-03).
- **planned** Review policy for device sleep and large clock changes (TIME-02).

### Data, sync and accounts
- **planned** Durable history and recovery, including sync-aware historical restore.
- **planned** Device management and revocation UI on top of the hub's `/devices` and `/revoke` routes.
- **planned** Hub password change and account recovery.
- **planned** Field-level conflict resolution beyond "keep local / keep hub".
- **planned** Paged queries and virtualized rendering for large collections.
- **proposed** Restore a backup from inside the app (Settings > Local data), so undoing Clear workspace does not need a new profile or a manual file swap.
- **proposed** Delete records through sync (tombstones on the hub), so clearing or deleting on one device can reach the others instead of disconnecting.

### Code area and team
- **planned** Subversion support: per-project SVN checkouts with shelves stored as changesets (D-075).
- **proposed** Use the GitHub token for git push and pull over HTTPS through a credential helper, so one sign-in covers both.
- **proposed** Link tickets to GitHub issues and pull requests both ways, showing pull request state and checks on cards.
- **proposed** Blame view, file history and syntax highlighting in the change browser.
- **proposed** Stage or discard single hunks and lines from the Working tree tab.
- **proposed** Drop DayFrame's own git stash backups when a changeset is committed or deleted.
- **planned** Team workspaces with memberships, explicit sharing and assignees (SPEC §13, D-015, D-016).

### Platforms and packaging
- **planned** Responsive and mobile clients (D-001).
- **planned** Tested Linux Mint installer or AppImage; live check on the owner's Mint machine.
- **proposed** Signed Windows installer.

### Appearance
- **proposed** Bundle a few open-licensed fonts (for example Inter, JetBrains Mono, Atkinson Hyperlegible) so font choices look the same on every machine; needs OFL notices and a packaged check.
- **proposed** Import and export custom color schemes as small JSON files, and share them between devices through sync.
- **proposed** Contrast warnings in the Custom color editor when text or accents fall below the preset schemes' ratios.
- **proposed** 12-hour clock option for world clocks and agenda times.

## Engineering ideas

- **proposed** Add Ruff linting to CI once the formatted baseline has settled, so unused imports and undefined names are caught before review.
- **proposed** Replace the per-page full rebuild in `refresh_page` with targeted updates for the Today agenda and Kanban lanes, which would also help the large-data goal above.
