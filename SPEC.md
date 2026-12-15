# DayFrame — Product Specification

Version: 0.5, calendar and nested-map baseline
Date: 2026-11-04
Status: product/infrastructure decisions confirmed; runnable DayFrame 0.6.0 foundation exists; see docs/status/CURRENT_STATUS.md for delivered scope
Owner: personal application for the requesting user
Project destination: C:\Apps\TimeManager on Windows; a normal user-owned project directory on Linux

## 1. Purpose and intended use

DayFrame brings daily planning, tickets, projects, events, routines and tracked time into a dashboard the owner can leave open throughout the day. The goal is detailed organization without forcing every action through a large form.

Desktop is the initial priority. Windows and Linux must be first-class targets. Responsive/mobile work follows later. Team ticket coordination and GitHub repository visibility are planned extensions, not reasons to complicate the first personal workflows.

## 2. Core concepts

| Concept | Meaning |
|---|---|
| Account | A private username/password identity with workspace membership and registered devices. |
| Workspace | A personal or future team authorization boundary. |
| Project | A large container for related tickets, milestones, notes, repository metadata, and map organization. |
| Ticket | An actionable work item with status, details, scheduling, dependencies, and tracked time. |
| Checklist item | A small step inside a ticket without independent workflow or timer. |
| Child ticket | A ticket nested under another ticket when independent status, timing, or dependencies are needed. |
| Work block | A scheduled session for a ticket, separate from its deadline. |
| Event | A fixed or movable calendar item, including appointments and personal plans. |
| Routine | A repeated planned activity with occurrence/completion state. |
| Major event | An explicitly marked event eligible for a readable countdown on Home. |
| Map section | A named visual grouping with optional classification rules. |
| Primary map card | The main map representation of a ticket. |
| Map reference | An additional visual link to the same ticket, never a separate copy of its status or time. |
| Note / concept | Persistent project or personal knowledge with text, links, and attachment references. |

## 3. Product invariants

- A ticket has one persistent identity across all views.
- A project contains tickets; Kanban cards are tickets, not project containers.
- Map organization and workflow status are independent.
- Deadline changes require an explicit user action; moving a work block does not change the deadline.
- Overdue work stays overdue until edited, completed, or explicitly rescheduled.
- Automatic map rules respect preserved manual placement.
- Creating a project ticket makes it visible on the map or in Unsorted.
- Completing or blocking work must never silently discard time entries or notes.
- Core data is persisted transactionally, not only kept in renderer state or browser local storage.
- Settings, errors, recovery actions, and sync status are explicit and understandable.
- No real user data is prefilled from the fictional concept examples.
- The implementation must distinguish planned features from available features.

## 4. Information architecture and shell

### NAV-01: primary navigation

A compact icon rail contains Home, Projects, Tickets, Code, Translate, Calendar, Time, Assistant, and Settings, in that order. Receipts appears below Assistant when it is turned on in Settings > Integrations. Icons have labels for assistive technology, hover/focus tooltips, and a clear active state.

### NAV-02: contextual navigation

Home has no secondary sidebar. Projects reveals a collapsible contextual pane with All tickets, Schedule, Time tracker, and the project list. Selecting an individual project exposes project-specific overview/map, milestones, and its Code page. Code reveals the same kind of collapsible pane listing projects and their repositories.

### NAV-03: workspace scope

The Personal / Team switch remains near the upper-left of the content masthead. Personal is the initial working scope. Future team features use explicit membership and sharing/linking. The interface must not imply unavailable team sharing works.

### NAV-04: persistent utilities

A persistent bottom utility area exposes the current timer, pause/stop controls, today's tracked total, and Quick Add. Global search is accessible from the shell. Hidden or collapsed panes do not interrupt the timer.

### NAV-05: navigation persistence

Remember selected view, project, panel sizes, density, and filters at appropriate account/device scopes. Layout and text size can be device-specific; project data is not duplicated per view.

### NAV-06: settings sections

Settings uses a keyboard-accessible category menu with View, Theme, Local data, Sync, Integrations and Account. Show one scrollable section at a time, with bounded form widths. View contains density, text size and time zone; Theme contains the visual profile. Apply those sections independently and preserve entries when switching categories or applying appearance changes. Keep backup/examples, LAN connection credentials, automatic/manual sync, conflict review, the GitHub access token, notification preferences and account actions available in their corresponding sections. Integrations shows only controls that work: Notifications, Meetings from Outlook (on Windows), Receipts (on/off, the 楽楽精算 address, categories, the Copy all fields and order, and the date format), and each connection to another program when it is delivered. Remember the selected category while the app is open.

## 5. Today / Home

### HOME-01: daily focus

Show up to three pinned priority tickets first. Display due-today tickets and overdue tickets in distinct groups. Avoid duplicating the same ticket unnecessarily across priority and due groups; a due badge or a small secondary reference may indicate both roles. Clicking a ticket's title shows it in the inspector; double-clicking it opens its ticket page (TKT-08).

### HOME-02: Day Agenda

Display appointments, ticket work blocks, personal plans, and optional routines against a chronological time ruler. Visually distinguish fixed events, work sessions, and routines. Show the current-time indicator and the active work session.

At wider widths, priorities/due work and agenda appear side by side. A countdown module fits below the work list or in a reserved supporting area. Do not stretch this arrangement into a single cramped strip.

### HOME-06: week strip and day cards

Above the Day Agenda, show the selected week (Sunday first) as seven day cards. Each card is a small picture of its day: weekday and date, all-day items and deadlines as chips with their type symbol, and timed events and work blocks drawn on a miniature timeline that uses one scale for the whole week. Today is marked and carries the current-time line; past days are dimmed. Clicking a card selects that day for the Day Agenda without changing any data; double-clicking adds an event on it. Previous, Today and next move between weeks, and Calendar opens the same week. The selection returns to today when the date changes.

### HOME-07: figures and symbols

Beside the focus timer, show counts of overdue, due-today, in-progress and completed-today tickets; each opens the matching Tickets view. Events on Home carry a symbol for their type (for example a cake for birthdays and a plane for trips) in the event's color, in addition to their title.

### HOME-03: countdowns

Show the next three upcoming events explicitly marked major. Allow pinning a farther-away event into the three slots. Sort automatic slots by event date; prevent duplicate entries when a pinned event is already among the next events.

Display event name, date, and a readable day countdown. Use Today for day zero. Calculate day differences using the event's applicable calendar date/timezone rather than raw milliseconds divided by 24 hours. Past major events leave automatic slots after their occurrence; recurring events target the next occurrence.

### HOME-04: unfinished work

Do not silently roll unfinished work into tomorrow or change its deadline. Overdue items offer an explicit reschedule action.

### HOME-05: focus behavior

Pinning a priority does not change its project or workflow status. Marking a ticket done updates the shared record and removes it from active-only Home sections. Preserve completion in history.

## 6. Projects and tickets

### TKT-01: Projects landing

Projects opens an all-ticket Kanban, with project filters and optional grouping. The Projects shown menu (check boxes, kept per device) leaves unticked projects' tickets off Today, the All tickets board and table, the Tickets lists and the calendar's deadlines and work blocks; opening such a project by name still shows its tickets. The Complete lane keeps tickets finished within the last day; older ones fold into a badge under the lane ("6 older tickets") that opens them, and folds them away again. An individual project opens its Map; its Kanban and Details views remain available.

### TKT-02: workflow

Default status sequence: Not Started → In Progress → Processed → Review → Complete. Stored values remain inbox, ready, doing, review and done respectively, preserving existing tickets and sync history. Home's In Progress group follows the ready stage and any actively timed ticket. Per-project customization is a later feature.

Blocked is an independent indicator. When unfinished prerequisites block work, compute that flag without moving the ticket out of its chosen workflow status. Keep manual blocking reason distinguishable from dependency blocking.

### TKT-03: editing and viewing

Click a ticket to open a side inspector without losing board/map context; double-click a Kanban card to open its ticket page. The inspector is a compact, read-only summary (title, status menu, priority, project, due, estimate, tracked, checklist, relations, next work block, comment and changeset counts, labels and a description excerpt) with Edit, Track, Details, Schedule, Code and More (which also holds Ask the Assistant about it); Edit opens the full form in a dialog. It is narrow enough that all five Kanban lanes stay visible beside it at the default window size. The full ticket page lives on the Tickets page (TKT-08).

### TKT-04: default ticket fields

Title, description, status, priority, owning project, labels, component, deadline, estimated duration, tracked time, checklist, and dependencies. Use optional fields rather than forcing data entry for every ticket. Include creation/update metadata, archive state, and stable identity.

Current inspector tabs are Details and Time, with a Code button that opens the ticket's changesets. Notes is hidden; activity and files remain planned. Child tickets have their own identity, workflow, and time entries. Checklist items do not.

### TKT-05: board behavior

Dragging across status columns immediately shows a translucent ghost plate in the destination, with no hold timer or confirmation. The preview occupies the position the ticket will have in the existing board order. Leaving the lane or cancelling removes it without saving. Drop updates the shared ticket status with Undo; a same-column drop makes no change. Map hold/confirmation behavior stays separate. Filters must not cause hidden items to be deleted or statuses to change. Ticket selection remains stable after unrelated updates. Manual within-column ordering remains planned.

Unfinished tickets due today or overdue have a red outline, edge and due line on every Kanban board ("Due today", "Overdue · 12-01"); those due on the next work day, or before it on a day off, are marked the same way in orange ("Due Mon 12-14"). The next work day is the first following day with work hours (Monday to Friday while work hours are off) that no Holiday event covers (D-108). On Kanban cards, highlight only the project prefix of the ticket key with its project color; the ticket suffix and card body remain neutral. Project folder icons repeat that color. Assign hues deterministically from the stable project identity, matching across devices and surviving project renames; adapt brightness to the theme for contrast. This does not add a database field or change identifiers.

### TKT-06: project and ticket lifecycle

Support create, edit, archive, restore, and recoverable deletion. Project archive hides it from default active views without removing its tickets or history. Delete moves a project (with its tickets), a ticket (with its child tickets) or an event to the Trash after a confirmation that names what goes with it, and Ctrl+Z restores it at once. Deleted records leave every view, count, blocker list and the calendar's work blocks, and the deletion syncs; time tracked on them stays on the timesheet with its codes. The Trash (a Tickets view) lists deleted items newest first with Restore, which brings back everything deleted with the item, and Delete permanently, which removes the item, its comments, screenshots, files and work blocks from this device only and keeps its sessions as General work with the ticket's title as their note. Delete is on the inspector's More menu, the board's card menu, the ticket page's menu, the Tickets table (right-click or Delete key, several at once), the project list's right-click menu (with Rename and Archive) and the event dialog. Map sections are removed on the Map (MAP-10). Moving a ticket to a different project must preview the impact on identifier, map placement, and project-specific metadata; define the precise identifier policy before implementing project moves.

### TKT-09: templates

New from template (Tickets and Projects headers, the Translate page, Ctrl+Shift+N) picks a template, asks for its blanks (document, client, subject, who), the project and the deadline, and creates the ticket with its checklist, labels, estimate, type details and child tickets in one step; Ctrl+Z moves them to the Trash. Built-in templates: Translation (translation piece, review a translation, terminology and glossary, translation job with follow-ups, deliver a translation), Admin (waiting for an email reply, email received with action needed, send an email or document, request an approval, meeting follow-up, expense or receipt, paperwork or filing) and General (bug, research and write up). Child tickets keep their deadlines relative to the main ticket's. "Add follow-ups from a template…" (ticket page, inspector, a translation job's Follow-ups… button and menu) creates them under an existing ticket with its title and client filled in. "Save as template…" on the ticket page keeps a ticket's title, description, labels, estimate, checklist and child titles as a saved template for its project. Email tickets record their state (to write, sent, waiting for a reply, received, replied, done), who, subject, date, follow-up date and where the thread is; Administrative tickets record their state (to do, waiting on someone, submitted, approved, rejected, done), who asked or approves, a reference, where it is filed and a follow-up date. Email and admin tickets that are sent, waiting or submitted show under Waiting in the Current view.

### TKT-07: dependencies

Disallow self-dependencies and dependency cycles. Relationship editing is validated in the authoritative data layer. Deleting or archiving a prerequisite must not silently claim its dependents are complete. Related-ticket links do not block work.

### TKT-08: Tickets page

Tickets sits between Projects and Code. Its contextual pane holds Overview/Current/Details, quick views (All open, Assigned to me, Due this week, Overdue, Blocked, No due date, Completed this week, Everything) with counts, and a project filter.

Overview shows stat tiles (open, completed this week with the change against last week, created this week, overdue, due in 7 days, blocked, tracked this week with its change, median cycle time over 30 days), six charts (completed per day and tracked time per day over 14 days, created and completed per Sunday-first week, open tickets by stage and by project, estimate and tracked by project) with hover values; double-clicking a column or bar lists the tickets behind it in the table under the charts, with a Show all button to clear the list. The table is a sortable list of every ticket in the view: key, title, project, status, priority, assignee, labels, due, estimate, tracked, checklist, comments, changesets, created and completed. The table's due dates say "today", "next work day" or "overdue" in the same red and orange as the board. The table filters by text, stage and priority; double-click opens the ticket page. Assignee shows the signed-in person until Team workspaces add real assignment.

Current lists the work at hand in four groups: Working on (In Progress and Processed, with the timer's ticket first), In review, Waiting (blocked by unfinished tickets or an email/admin ticket waiting on a reply) and Up next (not started, due within two weeks or high priority). Each row shows the stage symbol, key, title, project, the next unchecked checklist step, a progress meter (approved or translated lines for translation jobs, then checklist steps, then tracked time against the estimate, marked when over it), the due date (overdue, today, in N days) and Track, move to the next stage (with Undo) and open buttons. One click shows the ticket in the inspector; a double click opens its page. It follows the project filter and has its own text filter.

Details is the ticket page, laid out like a forum thread: a header with status menu, priority, labels and actions (Edit, Track, Schedule, Code, Ask, Complete/Reopen, show on board, copy key, child ticket, archive); the description rendered from Markdown as the opening post with its screenshots; a checklist whose steps can be ticked; the activity thread of comments with screenshots, tracked time per day and completion; and a composer that takes Markdown text and pasted, dropped or chosen images (Ctrl+Enter posts). Comments can be edited (marked edited) or deleted with Undo. A sidebar lists every field, the PJCD and 業務CD a session on the ticket books and where each comes from (when the code library has codes), estimate use, relations (parent, children, depends on, blocks, related), upcoming work, files, references and the Code page link. References (D-107) link a file or folder on disk where it is (never copied; it opens in place, and shows greyed out where it is not found on this device), a note from the vault (opened on the Notes page) or a web link; Add offers each, the × removes one, and Ctrl+Z undoes either. Files of any type (up to 400 MB each) are dropped in or chosen, dragged out as copies, opened, renamed, given a role or removed with Undo; a file can be kept on this device only so it never syncs. Edit replaces the description with the full form in place; unsaved edits and unsent comments are protected like other drafts. Images are shrunk and recompressed to fit the sync limit and open full size on click.

## 7. Robust project Map

### MAP-01: common ticket data

Adding a ticket inside a project creates its primary map representation or places it in Unsorted. Existing ticket IDs, status, deadlines, descriptions, and timers remain identical across Map, Kanban, and Details.

### MAP-02: subsections and rules

Sections have names, optional descriptions, visible rule summaries, and optional automatic classification rules. Supported initial rule fields should be deliberately bounded: labels, component, milestone, and explicit ticket fields chosen for the implementation.

Rules support preview before applying a bulk reclassification. Rule order and overlap are deterministic. A ticket has one primary placement; optional linked references may be shown in other relevant sections.

### MAP-03: unmatched work

Unsorted is a visible tray with a count and actual ticket cards. No ticket is lost because it lacks a label or a rule has been deleted.

### MAP-04: manual placement

Manual placement is preserved until the user chooses Return to automatic placement. Show a small pin/manual-placement indicator. Adding or changing a rule does not override that placement silently.

### MAP-05: section-aware dragging

Dragging into a rule-based section previews any classification field changes. On drop, change only the relevant field(s) and placement in one transaction and offer Undo. Ambiguous rules require a clear choice rather than guessing which labels to remove. Layout-only movement within a section changes coordinates, not classification.

### MAP-06: relationships and visual hierarchy

Section boundaries express containment. Goals and milestones provide structure. Directional arrows show prerequisite/dependent relationships. Related links have a separate visual treatment. Avoid graph clutter with selection highlighting, collapse/expand, fit-to-view, zoom, and optional minimap.

### MAP-07: card density

Default card: ID, title, status, priority marker, and estimate. Selection or zoom reveals additional fields. Keyboard navigation and an accessible list alternative are required for important map actions.

### MAP-08: reference safety

Editing a reference opens/edits its underlying ticket. Removing a reference does not delete the primary ticket. Removing a section returns its contents to an appropriate remaining placement or Unsorted, subject to a preview: Remove section… says how many tickets go back to automatic placement and how many nested sections move up a level, and Undo restores it. Tickets keep their labels and fields.

### MAP-09: free section layout

A section starts in the automatic layout (root sections in a row, nested sections below their parent's cards). Dragging its header onto empty canvas, or around inside its own parent, moves it at once and it keeps that place. Moves snap to an 8 px grid (Alt turns snapping off) and never cover a neighbouring section: the section goes to the nearest free space instead. A corner handle resizes a section, never smaller than its contents; Fit to contents returns it to automatic size. Tidy layout, for one section or the whole map, returns sections and cards to the automatic layout without changing which section any card is in. Each of these is one Undo step and needs no hold; nesting and before/after links keep the hold and confirmation.

### MAP-10: quick sections

Double-clicking empty canvas, or the empty part of a section, creates a section there (nested when inside one) with its name typed in place: Enter saves, Escape cancels. The Section button does the same near the top left of the visible map. Double-clicking a header, or F2 after clicking it, renames it in place; rules stay optional and are set with Rules… in the section menu. Group into new section on a card's menu moves that card, or all selected cards, into a new section in one step, nested in their section when they share one, with the name ready to type. Sections can have one of nine colors, which tint the area and mark the header. Creating, renaming, coloring and grouping are each one Undo step.

### MAP-11: collapsing and hiding sections

The arrow on a section header collapses it to a strip with its name, ticket count, the number of cards at each stage (with the stage symbols) and how many are blocked; nested sections and cards are folded into it. Links to cards inside a collapsed section end on the strip, and links that share both ends are drawn once with a count. The Layout menu has Collapse all, Expand all and Collapse finished sections (every ticket complete); a section's menu has Focus on this section (collapse everything except it, what it holds and the sections around it) and Hide section. Hidden sections leave the map and are listed, with their ticket counts, in the Unsorted tray, where clicking one shows it again. Collapse and hide are view choices kept per project on this device; they are not synchronized and change no ticket.

### MAP-12: working with several tickets

Shift- or Ctrl-drag on empty canvas draws a selection band; Ctrl+click adds or removes one card; Ctrl+A selects every card on the map and Escape clears the selection. A plain drag on the canvas still pans. Dragging any selected card drags the whole selection. Over a ticket's right edge, after the 1.5-second hold, release asks once, listing every ticket, and makes all of them that ticket's children in one transaction with one Undo; the left edge is refused because a ticket has one parent. Into another section the selection is placed after the hold and one confirmation; inside its own section it moves at once. Group into new section works on the selection too.

### MAP-13: blockers and related tickets

A round handle on the right edge of a hovered or selected card starts a link. Dragging it onto another card and holding for 1.5 seconds shows what will happen ("WEB-12 blocks WEB-7", or "3 tickets block WEB-7" when the handle belongs to one of several selected cards); releasing then opens a confirmation where the link is chosen: blocks, is blocked by, related, child or parent. A choice that would create a loop is shown disabled with the reason, and parent is not offered for several tickets because a ticket has one parent. An early release or Escape changes nothing. Each confirmed link is one transaction and one Undo step.

The same links can be made without dragging: Add blockers…, Blocks… and Add related… on the card menu, and Edit links on the ticket page, open a searchable list of the project's tickets to tick or untick; tickets that would close a dependency cycle are greyed out. Related links (D-022) never block, and may join tickets in different projects (D-107): their list shows the project's own tickets first, then every other project's, named with their project. The Map draws related links inside the project as thin grey dotted lines without arrows and the ticket page lists them all under Related. Cycles and blockers or parentage across projects are refused locally and on the hub.

A ticket with several blockers says how many are still open: "Blocked · 2 of 5 open" on its Map and Kanban cards, in the inspector and on the ticket page (one blocker still reads "Blocked"). On the Map the links from its blockers meet at one arrowhead on a side of the card with room outside it, with a junction dot where they join. Hovering the card, its Kanban card or the junction lists every blocker, finished ones ticked.

## 8. Calendar, events, and routines

Store date-only deadlines as dates, not arbitrary UTC midnight instants. Store actual event/work-session instants with timezone context. Support ticket work blocks independently of deadlines and allow several blocks for one ticket.

Calendar has Month, Upcoming/presets and Sunday-first Week. Home provides Day Agenda. With work hours on, the Week view shades each work day's scheduled hours with a stripe and leaves breaks clear and hatched (D-099). Rescheduling shows the new times before confirmation where fixed-event semantics are involved. Routines and recurring events require a recurrence rule plus exceptions, rather than creating unbounded future rows.

Reminders are opt-in per event or deadline (D-028): each item can have up to five, from the start time to a week before. All-day events and deadlines remind at a configurable time of day (09:00 by default). Reminders appear under the masthead bell and, unless turned off or inside quiet hours, as desktop notifications; those missed while DayFrame was closed show once at start-up, for up to a day. Notification history is local to the device.

Work events are tickets (D-110). A new Meeting, Appointment, Work session or Other event is also a ticket of kind Event, made in the same transaction, in the project chosen under Ticket in (the Calendar project by default, made the first time; or No ticket, calendar only). The event keeps its date, times, place, type, color, reminders, repeat and countdown, so the calendar, Home and reminders show it as before; the ticket gives it time, comments, files, checklist and codes, and a meeting's ticket carries the Meeting label, so a label code for meetings books its time (D-106). The two share one title, and deleting either moves both to the Trash (listed once, as the ticket) and Restore or Delete permanently treats them together. An event ticket sits on the Projects tab (Kanban and the Map) in every stage like any ticket (D-112), and stays off Home's task lists and the Current view while Not Started or Complete. The event's dialog edits its ticket's project, stage, priority and labels. Moving it to another project leaves its parent, blockers and Map placement behind, and is refused while it has child tickets. Complete event (in the event's dialog) and Complete work (in a work block's dialog) save the form and put the planned time on the timesheet as a session of the ticket, from the start to the end, or to now if it is still going, booked under the ticket's codes like any session (D-112). A running timer gives up the overlapping time: what it ran before the start becomes a session, and it counts on from the end. Completing an event makes its ticket Complete (a work event that is not a ticket yet becomes one first), and completing a block takes it off the calendar. Ctrl+Z undoes either. All-day and yearly events cannot be completed, and the same time is not booked twice. When a one-off event ends, its ticket completes itself (the reminder check runs it every 30 seconds), once per end: reopened by hand it stays open, and an event moved later after completing itself opens its ticket again. Yearly and archived events never complete their tickets. An event ticket's page has an Event panel with when and where, Edit event and Calendar; an event's dialog has Open ticket, or Make it a ticket for a work event that is not one. The Calendar page offers Make tickets while some work events are not tickets yet: it makes them all in one step after a confirmation (ended events become Complete tickets, finished when they ended), and Ctrl+Z makes them plain events again and moves those tickets to the Trash. Birthdays, trips, holidays, personal plans and routines stay calendar entries. Events the Assistant proposes are saved as plain events; Make tickets turns them into tickets.

Meetings can come in from classic Outlook on the same computer (D-119), switched on in Settings › Integrations. While DayFrame is open it reads Outlook every 15 minutes, and Import from Outlook on the Calendar page reads at once, from this week's Sunday to four weeks ahead: only each meeting's title, times, place, categories and meeting and response states, never its message, attendees, organizer or join link; all-day, free, cancelled and declined items are left out. A meeting becomes a Meeting ticket in the Calendar project, or joins an event already entered for it (same day and times, or overlapping with one title containing the other), and keeps a link in the event's details. Later reads change only the fields the owner has not changed; an imported meeting still to come that left Outlook goes to the Trash and comes back if it returns, one the owner deleted stays out, and booked meetings stay as booked. Labels that book work codes join the ticket when the title names them as a word of their own or they are among its Outlook categories, and a code its rules leave unset is taken from the latest meeting with the same title. When a meeting that ended this week has both codes decided this way, it is booked without asking, with Undo (which holds it for Book past events); otherwise it waits in Book past events, or the local AI proposes its codes as cards.

Use the user's configured timezone and locale; do not infer them from a source path. The initial known user timezone is Asia/Tokyo, but the application must permit changing it.

## 9. Time tracking

### TIME-01: global timer

One active timer in the current application/account model; one timer per account is the target; the first implementation synchronizes the active record and flags offline overlaps, with stronger online coordination still to be hardened. Timer can attach to a ticket or be unassigned. Starting another session offers a clear switch/pause action without losing elapsed time.

### TIME-02: persistence and recovery

Persist timer start, pause, resume, stop, and association changes. Recover after restart/crash. Calculate duration from persisted timestamps and explicit segments, not only an interval counter in the renderer. Device sleep and large clock changes require a user-visible review policy.

### TIME-03: manual entries and summaries

Support editable manual time entries. Keep an audit trail for corrections. Show estimate versus tracked time on tickets, and daily/project summaries. Split daily totals across midnight in the display timezone while retaining original entry instants.

### TIME-04: overlap

Never silently double-count or discard overlapping sessions. Local validation and future cross-device sync must surface overlaps for review according to the selected timer policy.

### TIME-05: work hours and the clock

The owner sets work hours per weekday (Sunday first) with up to four breaks, a hard stop (default 22:00), how many minutes before the end of the day to warn (default 10) and whether the timer stops by itself. Work hours sync between devices. A clock button in the bottom bar shows On or Off the clock with the time worked today and offers Clock in, Clock out, Working late and Work hours…; it is hidden while work hours are off. Starting a timer clocks in; clocking out stops the timer. A day can have several clock-in periods; gaps and scheduled breaks are not counted as worked.

Before the end of the day a notification (bell and desktop) says when the day ends, and a Working late button appears in the bottom bar. Without it, the timer stops at the end time and the day is clocked out; with it, both carry on until the hard stop, which always stops them. A timer started after the hard stop stops four hours later. Stops use the persisted start time, so a timer left running while DayFrame was closed or the computer slept ends at its cut-off and the notification says why. On the clock within work hours, outside breaks, with no timer for 15 minutes, DayFrame nudges once per idle stretch. Clock times of any day can be corrected from the weekly sheet.

### TIME-06: General work and To describe

The timer without a ticket is General work. General work without a note is listed under To describe on the Time page, with its count on the tab, where sessions are described, assigned to a ticket (several at once) or split into parts with their own ticket, minutes and note. Every session can be edited, split or removed from the Sessions list: double-click to edit; Remove (or Delete) takes away the selected sessions with Undo. Sessions longer than 12 hours, usually a timer left running, and sessions that overlap another are marked under Review, and Needs review shows only those. A planned work block opened from the calendar or agenda can be removed the same way. Removed sessions and blocks are kept archived, so the removal syncs and Undo brings them back; nothing shows or counts them.

### TIME-07: weekly "What I did" sheet

The Time page opens on Week: a Sunday-first week with previous/next and This week. It shows tiles for scheduled and worked hours (worked compared with the hours scheduled up to today), time on tickets, General work, completed tickets and sessions still to describe; a day table (hours, first in, last out, worked, tracked, on tickets, General work, late); time per ticket with the notes written on its sessions; tickets completed that week; and a written summary saved per week, which Draft from this week starts from the week's figures. Export to Excel writes an .xlsx with Summary, Days, Time per ticket and Sessions sheets, in English or Japanese.

### TIME-08: work codes and the Timesheet

Every session books one PJCD (company project) and one 業務CD (kind of work) for the company timesheet (D-098). A session's own codes come first; otherwise each code is the ticket's own, else the one a label of the ticket names (D-106: a 業務CD whose Labels include meeting books for Meeting tickets; with several, the label first in alphabetical order wins, and a 業務CD in the PJCD's 開発 or なし variant comes before one for either), else for the 業務CD the work type of the ticket's kind (a Translation ticket books the Translation code in the PJCD's classification), else the project's defaults. General work books the codes chosen for it on the device. Time > Work codes… opens the library: PJCD and 業務CD tabs to add, edit, remove (kept, with Show removed and Restore) and search codes, each with its 区分 (開発, なし or either), work type, a note on when to use it and the labels that book it, and a Projects and defaults tab for each project's PJCD and default 業務CD and for General work. No codes ship with DayFrame: the library starts empty and lives in the database, and sync carries it between devices. Codes are picked with a searchable list drawn like the company sheet, with All / 開発 / なし filters and a Default row; pickers are in the ticket editor (PJCD and 業務CD), the session dialog, To describe and Sessions (Codes…), and the Timesheet.

The Timesheet tab shows a Sunday-first week like the company sheet: No, PJCD over PJ名, 業務CD over 業務内容, a column per day and 合計時間, with a totals row. Each row's day is rounded to the nearest half hour (a quarter hour rounds up). Rows without a code say コード未設定 and are counted on a tile. Double-click a row, or select rows and Set codes…, to set the codes of their sessions with Undo; selecting a row lists its sessions and where their codes come from. With General work's PJCD and 業務CD set and Fill days to their hours on (the default), General work's row takes what is left of each worked day's hours (D-117): a day that has begun and has clocked or tracked time books its scheduled hours (7.5 on a 09:30–18:00 day with an hour's break), its clocked hours when it is marked Working late (残業) and they are longer, or its clocked hours on a day without scheduled hours. Meetings, leave and other work keep their own rows and take their time from it, so time tracked on General work's own codes is part of the fill, and a day whose other rows pass its hours books them as they are. A note under the toolbar names the codes and each filled day. Copy puts the sheet on the clipboard as tab-separated text, and Export to Excel saves a 工数 workbook; the weekly "What I did" workbook includes the same sheet. The local AI can read the codes and the Timesheet, book sessions, change the library and set project or ticket defaults, all as proposals with Undo.

## 10. Quick Add and search

Quick Add is title-first and supports ticket and event types; a new work event also chooses the project of its ticket (D-110). Optional project/date/priority/estimate chips expand only as needed. A new ticket's details have a Schedule tab: a date and start and end times plan a work block, saved in the same transaction as the ticket and separate from its deadline (D-108). Preserve drafts when switching views. A ticket requires a valid project or an explicitly defined personal inbox destination; settle the inbox policy during implementation.

Notes UI/capture is deferred to reduce clutter; preserve saved data and backup/sync compatibility.

Current search covers ticket titles, descriptions, labels, keys and project names; event search is planned. Search results open the same underlying objects rather than copies.

## 11. Themes and dashboard sizing

Accepted baseline: Graphite / Cyan, using the first combined concept, adapted to a normal compact window used as a dashboard.

Separate color palette, density, typography scale, and panel layout. Provide themes from the first implementation slice. Current set: Graphite, Terminal, Paper, Midnight, Nord, Catppuccin, Editor, Washi, Aurora, Ukiyo-e and System. Profiles change typography, shape and surfaces; each theme also offers several color schemes (default Graphite/Cyan, Terminal/Amber, Paper/Sage, Midnight/Lavender, Nord/Polar Night, Catppuccin/Mocha, Editor/Dracula, Washi/Shu, Aurora/Borealis, Ukiyo-e/Ai-zuri) chosen in a Theme-tab section that follows the selected theme, plus a Custom scheme whose main and advanced element colors the user picks with a color wheel. Interface, heading and number fonts and the corner style can be overridden. Ukiyo-e is the one theme with art: each scheme hangs a bundled public-domain woodblock print behind see-through surfaces, with printed chrome in the palette's colors; pages keep their content on near-opaque paper.

Support resizable contextual panel and ticket inspector, saved widths, flexible main canvas, Compact/Comfortable/Spacious density, text scaling with 90% as the base, a separate heading size, and window-size presets. On a large screen, use available width for useful information rather than oversized padding or huge KPI cards.

Detailed values and breakpoints are in the design-system document.

## 12. Accounts, persistence, and local sync

A real transactional database stores workspaces, projects, tickets, events, work blocks, time entries, notes, settings, and account/device metadata. Attachment bytes may live in a managed file store with database metadata and hashes.

Selected architecture: native Python + PySide6 / Qt Widgets, one local SQLite database per device, and an optional authenticated Python sync hub. The owner confirmed an always-on Linux LAN hub, private username/password accounts with registered devices, merge/review conflict handling, and reliance on OS/disk encryption.

Do not open one live SQLite file from several machines over a shared network folder. Sync application-level changes through an authenticated service. Never put the working database inside the Git checkout or a folder that a consumer file-sync tool overwrites while the application is using it.

Account authentication, offline local unlock, workspace authorization, device registration, and encryption are separate concerns. Store password hashes with suitable salts and parameters, never plaintext. Device credentials are protected by an OS credential mechanism where available; document safe Linux fallback behavior.

## 13. Future team capabilities

Personal application first. Team support later introduces memberships, owners/admins/members, explicit sharing/linking, assignees, auditability, and appropriate access controls.

Plan stable workspace IDs and authorization boundaries now. Do not implement team access as a client-side filter over otherwise accessible personal records. A shared link is an explicit object/authorization relationship, not a hidden duplication of personal work.

## 14. Code area

### CODE-01: repository per project

Each project chooses its version control: Git now, Subversion later. One active repository connection per project stores provider, name, remote URL, GitHub `owner/name` and default branch, and syncs between devices. Each device chooses its own checkout folder; paths never sync. Disconnecting archives the connection and keeps its changesets.

### CODE-02: ticket changesets

The Code page's Tickets tab shows the project's tickets as a fixed-width column of outlined cards (project key, status, priority, labels, changeset count, applied marker) with a filter; the divider does not move. Each ticket keeps changesets: named snapshots of working-tree changes (untracked files included) with branch, base commit, a short stat and the unified diff. The diff is stored in the database and synced, so every device can see and restore it. New changeset and Save to selected capture the working tree and keep working; Shelve saves into the applied changeset (or a new one) and cleans the checkout; Switch to restores a changeset into a clean checkout, shelving uncommitted work first and optionally switching to the changeset's branch. Restores apply the stored patch, falling back to a three-way apply. A local git stash entry is kept as a device backup and is used when a diff was too large to store (about 200 KB encoded). Deleting a changeset archives it with Undo.

### CODE-06: developer views

Every diff (changeset, working tree, commit) opens in a change browser: a folder tree of changed files with status letters and +/− counts per file and folder, a total with a five-block change bar, and the selected file's diff painted with old and new line numbers, highlighted in-line edits, visible tab and line-ending changes, in a unified or split (side-by-side) layout. The Working tree tab separates staged, unstaged and untracked files and stages, unstages or (after confirmation) discards selected files or folders. The History tab draws the commit graph of all branches, remotes and tags with lanes, merges and branch/tag/HEAD badges, filterable by message, author, commit or branch; a selected commit shows its id, parents, author, committer, date and full message beside its change browser (merges against their first parent). The Branches tab lists local branches with tracking and ahead/behind, remote branches, tags and stashes (DayFrame shelves by changeset name), and switches, creates branches from any of them, deletes merged local branches and jumps to a branch in History.

### CODE-03: git actions with failsafes

Refresh, Fetch, Pull, Commit, Push and branch create/switch run in the background. Pull is fast-forward only; push never forces and refuses while the branch is behind. Commit, push, pull, branch switches, shelving and deletion show what will happen first, including the git command, the outgoing commits and a warning for the default branch. Commit can archive the applied changeset and continue to a confirmed push. Git uses its own credentials and never prompts on a terminal.

### CODE-04: GitHub

Settings > Sync holds a GitHub access token (tested against the API before saving) and an API address for GitHub Enterprise. The token lives only in the OS credential store, or in memory for the session; never in the database, backups, sync or logs. The Code page's GitHub tab shows the repository, checks on the current branch, the latest release, open pull requests and issues. It opens pull requests (prefilled from the selected ticket), creates issues, merges a selected pull request after confirmation, and creates DayFrame tickets from issues.

### CODE-05: links from other views

Kanban and Map cards of projects with a repository show a code badge with the ticket's changeset count; clicking it, or Open in Code in the card's context menu, opens the ticket on the Code page. The inspector has a Code button. Calendar and agenda work blocks open their schedule dialog with Open ticket and Open in Code.

Subversion shelves and in-app editing remain outside the current Code area.

## 14a. Receipts for 楽楽精算

### RCPT-01: device-only receipt storage

The Receipts page keeps receipts and the details the owner types: date, amount, payee, category (the owner's own list), purpose, invoice registration number, payment method, notes, an optional link to a ticket, event or project, status (To submit, Submitted, Reimbursed), the 楽楽精算 slip number and the submitted date. Dropping or choosing files makes one receipt per file; a file already stored as a receipt is offered as "already stored". The list groups receipts by month with totals and filters by status. Receipts and their files never leave the device (D-090) and are removed only by the owner, with Undo.

### RCPT-02: getting a receipt into 楽楽精算 by hand

Every detail has a copy button, and Copy all puts the chosen fields on the clipboard as tab-separated text in the owner's order, with dates as yyyy/mm/dd or yyyy-mm-dd. Receipts (one or several) and their files drag out of DayFrame as the original files, for 楽楽精算's upload area in the browser; files can also be opened or shown in their folder. Open 楽楽精算 opens the company address set in Settings in the default browser. DayFrame never signs in to, fills in, scripts or reads 楽楽精算 and never asks for its password.

## 14b. Local AI assistant

### AI-01: the local model

The Assistant page (rail entry below Time) talks to the model that LLMLauncher's llama-server runs on this computer, through its OpenAI-compatible address (default `http://127.0.0.1:9931/v1`). Only loopback addresses are accepted and requests never use a proxy, so work data never leaves the computer (D-090, D-095). The page shows whether the model is ready and which one; when it is not running, Start LLMLauncher opens LLMLauncher from its folder. Settings > Integrations > Local AI holds the address, an optional default model name (empty uses the model already loaded) and the LLMLauncher folder, with Check connection and Start LLMLauncher. The Assistant header lists every model the server offers, LLMLauncher's modes included as `model@mode`, with ● on the one in memory and LLMLauncher's note on each as its tooltip; the choice belongs to the conversation (a new chat starts with the one before's), choosing loads it at once through llama-server's router so the next answer need not wait, and the header says while it loads (D-109).

### AI-02: what the assistant can do

The model reads DayFrame through tools: today's overview (projects, timer, work hours, today's plan, overdue and due tickets), ticket search, a ticket's full details with comments, links (related tickets in any project), time, its files, references and its comments' screenshots, the text of those files and of the files and folders it links on disk (plain text, Markdown, CSV, JSON, HTML, subtitles, XLIFF, Word, Excel, PowerPoint, OpenDocument and PDF, read a piece at a time or from a word it looks for), the calendar for up to two months, the weekly What I did sheet, recorded sessions with their ids (those that need review included), and translation jobs with their client, deadline, estimate and LocForge progress. It can propose new projects and tickets, ticket changes, comments, events, work blocks, finished work sessions (General work included), changing or removing recorded sessions, moving or removing work blocks, starting or stopping the timer, archiving tickets, events and projects, deleting tickets, projects and events to the Trash and restoring them, removing Map sections, the week's summary, and any other allowed DayFrame command. It can list a project's Map sections, what is in the Trash and the ticket templates, and propose a template's tickets with their blanks filled in, under an existing ticket when asked. When the owner allows it, it can search and read Knowledge a little at a time and propose new notes, additions to any note and ticket summaries (KNW-05). When the model reads images (llama-server lists it with image input, or its /props reports vision, which needs the model's mmproj file beside it in LLMLauncher's models folder), it can also look at images on a ticket and comment screenshots, up to four per answer; each is made at most 1280 pixels on its longest side and sent with that answer only, never kept in the conversation (D-109). It can never delete anything permanently. Account, settings, imports and Clear workspace are never available to it. With the owner's leave (D-128, Settings > Integrations > Local AI > What the assistant may do) it can also take a screenshot of this computer's screen, for which DayFrame minimizes itself for a moment, or of DayFrame's window; a model that reads images sees it. Every mode can read and write Knowledge. One answer may use 24 tool rounds; when they run out the model is told so, says what is left, and the answer offers Continue. It has skills (D-129): folders in the Agent Skills format, each a SKILL.md with a name, a description and instructions, from DayFrame (knowledge-notes and presentations) and from the profile's skills folder, where the owner's own replace DayFrame's by name. An answer is told the names and descriptions of only the few skills (at most three) that fit the latest requests or that the conversation already read, and reads a skill's instructions and files with use_skill when it needs them; nothing outside a skill's folder is read and no script is run. Settings > Integrations > Local AI > Assistant skills turns them off, lists them and opens the folder.

### AI-03: proposals, Apply and Undo

Changes Undo takes back are saved by themselves when the answer ends, with the owner's leave (D-128, on by default, Settings > Integrations > Local AI > What the assistant may do): new and added-to notes, tickets, projects, comments, events, work blocks, tickets from templates, archiving and restoring. They are saved together or not at all (then they wait like the rest), their cards show Applied with Undo, and Ctrl+Z right after the answer undoes all of them, latest first. Everything else the model asks for (deleting or removing anything, time and the timesheet, work codes, the timer, run_command and coding changes) is saved only when the owner applies it, and so is every change while that setting is off. Each change is a card with a one-line summary (old and new values for edits); Apply runs it, Skip sets it aside, and Apply all runs every waiting card together, or none of them if one fails. A record a proposal creates has its id from the start, so later proposals in the same answer can refer to it. Applied cards keep an Undo: edits restore the fields they changed and new records are archived; Undo refuses when the record was changed again afterwards. Removed sessions and work blocks come back with Undo, and Undo of a delete restores it from the Trash. The next question tells the model which of its proposals were applied, skipped or undone.

### AI-04: conversations and drafts

Ask on a ticket's page (or Ask the Assistant about it in the inspector's More menu) opens a new conversation about that ticket: it starts with the ticket's key and title, offers questions about it (a summary of the ticket, its comments and files; what is left and what is in the way; a status update; a checklist), tells the model that “this ticket” means it, and its title starts with the key (D-109).

Answers are streamed. In the message box Shift+Enter (or Ctrl+Enter) sends and Enter starts a new line. Conversations stay on this device, per account, never synced; the newest 50 are kept and deleting one leaves the applied changes in place. Stop ends an answer in progress, even in the middle of a streamed reply, and closing DayFrame or logging out stops it too. On the Time page, Draft with local AI adds a summary draft for the week, in the sheet's language, to the summary box; it is saved only with Save summary.

### AI-05: what the model is doing

While the model answers, a status line says what it is doing and for how long: connecting, loading the model, reading the conversation (with the share read when the server reports it), thinking (tokens so far, and of the thinking budget when there is one), preparing or using a tool, or writing the answer (tokens and speed). Under it a bar shows the thinking budget used and another the share of the model's context the conversation fills; both turn amber near their end, and a line says when older messages were left out so the conversation fits. Answer now (beside Stop) ends the thinking and asks for the answer from what the model has so far; Esc stops the answer.

Below, a timeline lists what the answer did, one row per step: each thought, titled by its first heading or sentence, with its time and tokens; each tool call, titled by what it did ("Looked up tickets (3 found)"), with its time and the size of what came back; notes such as a stopped tool loop; and the answer. A round divider separates the model's turns when it used tools. The thought being written shows its text as it arrives, and the answer shows a writing mark. Rows open with a click, Enter or Space: a thought shows its text (a long one its first and last paragraphs, with Show all), a tool call what was asked and what came back as indented JSON (Show full for long results), with Copy and Go to proposal. When the reply is in, the timeline folds to one line such as "Thought for 41 s · 3 thoughts · 2 tools · 1,820 thinking tokens · 14 tok/s"; a stopped, failed or interrupted answer says so and keeps what it got to. Under each answer a muted line gives the model, the time, when the first word came and the answer's tokens, with each round's numbers in its tooltip. Ctrl+Shift+T opens or closes every timeline in the conversation, and Jump to latest appears while the owner reads further up during an answer.

Each answer's full record is kept on the device with its conversation (schema 14, up to 1 MB per answer) and the conversation keeps a summary of it, so the page opens without reading the records. Conversations made before this keep their old steps, shown in the same timeline. DayFrame checks once per model what the local server supports (streamed thinking, prompt progress, timings, turning thinking off, a thinking budget) and remembers it on the device.

### AI-06: when an answer ends early

An answer that is stopped, loses its connection or fails keeps the thinking and the words it got to: the words show as an incomplete answer, marked with the reason, and are not sent back to the model. A note says what happened (the error, "Stopped.", or "Stopped because DayFrame was closing" when DayFrame closes during an answer, or "Stopped when you logged out") with Retry, which asks the same question again; only the latest note offers it. An answer that reaches the model's length limit says so, with the limit from LLMLauncher's presets when known, and offers Continue, which asks the model to go on from where it stopped. A thought cut by the thinking budget is marked "cut at the thinking budget". Tool requests the model writes as unreadable JSON show their raw text in the tool row, and three of them end the answer with a clear note; the eight-round tool limit shows in the timeline. When the model changes between answers in a conversation, a note says which model answers now. The conversation picker shows each conversation's size on the device. Settings > Integrations > Assistant thinking holds "Keep each answer's full thinking and tool data" (on by default; off keeps only the folded summaries), "Remove thinking after" (keep it, a week, a month, three months or a year; applied when the Assistant page first opens after signing in), the size of the thinking kept, and Remove thinking older than… with a confirmation; removing thinking keeps the conversations, answers and summaries.

### AI-07: how hard it thinks, and answering again

Thinking has four levels: Off (no thinking), Quick (about 512 tokens), Normal (as long as the server allows; LLMLauncher's budget is 4,096) and Deep (about 6,144 tokens). Only the levels the capability check confirmed for the server and model are offered: Off and Quick need thinking that can be switched off per answer, Deep a per-answer thinking budget; Quick on a server without a budget field ends the thinking at 512 tokens and answers from it. When only Normal is possible, the header says "Thinking: Normal" and points to LLMLauncher's settings. The default level is in Settings > Integrations > Assistant thinking; each conversation can change it in the Assistant header, and the light bulb beside Send sets a level for the next answer only.

The latest answer offers Ask again (the same question at the same level) and Think harder (one level up, when the server allows one). The latest message offers Edit: its text goes back into the message box, and sending it asks again with the edited text; Ctrl+Z (or Esc before sending) brings the earlier message and its answer back. Each of these makes a new version of the latest turn, kept beside the others, and the arrows under the answer ("2 / 3 · Thought harder: Deep") switch between them; proposals stay with the version that made them, and Apply all only applies the version shown. Sending a new message keeps the version shown and lets the others go, with their thinking and waiting proposals (applied ones stay applied). Settings > Integrations > Local AI shows what the server supports and has Check what it supports, which runs the full check; Show thinking chooses open while answering and folded afterwards, always open, or always folded.

### AI-08: finding, copying and keeping conversations

The Assistant page has a side pane, like Projects and Tickets, that folds away with its « button. It holds New chat (Ctrl+Shift+O), the conversation's mode, a search field (titles and folder names) and every conversation on this device grouped as Pinned, then each folder by name, then Today, Yesterday, Previous 7 days and Earlier; a wide pane also shows when each was last used. Click opens a conversation; Ctrl- and Shift-click select several. Right-click offers Open, Rename… (F2), Pin or Unpin, Move to folder (an existing folder, New folder… or Take out of the folder) and Delete (also the Delete key), the last two for every selected conversation at once. With the pane folded, the conversation button in the header shows the open conversation's name and opens the same list as a popup, with each conversation's time and size. Pinned conversations and those in a folder are never removed by the 50-conversation limit.

A conversation's mode says what the assistant should focus on and which tools it is sent: General (everything), Tickets and planning, Translation, Email and admin, Time and timesheet, and Notes and research. Each mode adds a line to the system message and sends only the tools it needs, which leaves more of a small local model's context for the conversation. The mode stays with the conversation, a new chat starts in the mode of the one before, and an empty conversation offers the mode's own suggested questions (one ending in a space is put in the message box to finish). The transcript and message box keep to a reading width in the middle of the page however wide the window is. Renaming or pinning does not move a conversation to the top. Deleting removes the conversations and their kept thinking from the device, and Ctrl+Z brings them all back while nothing else has been done.

The conversation menu (⋯ in the header) has Find in conversation (Ctrl+F), Copy conversation, Export as Markdown, Export with thinking, Export with thinking and tool calls, Rename, Pin and Delete. Each answer has Copy, which copies the answer as Markdown, and its arrow offers Copy with thinking. Right-clicking a thought or tool row offers Copy this thought or tool call and Copy all thinking. Find searches the messages, answers, notes and thinking of the conversation, the folded and kept thinking included: Enter and the arrows go to the next and previous match (Shift+Enter goes back), each match opens its row and is highlighted, the bar shows "2 of 7" or "No matches", and Esc closes it.

In answers, ticket keys (such as WRK-1A2B3C) of tickets in DayFrame and dates written as YYYY-MM-DD are links: a key opens the ticket in its project with the inspector, a date opens the calendar on that day, and web addresses open in the browser; text in code is left as it is. When an answer that took 30 seconds or more finishes while the owner is on another page, in another conversation or away from DayFrame, a notice says so under the bell (and as a desktop notification outside quiet hours) with the conversation's name, the time and how many proposals it made; opening it opens that conversation. A stopped answer is not announced.

The Inspector (Settings > Integrations > Assistant thinking, off by default, D-101) keeps for the latest five answers exactly what each sent and received: the system message, the conversation after trimming, the tools offered and the fields added to each request, and the server's raw responses (up to 256 KB per round). Inspect what was sent, on an answer's Copy menu, opens it: a Context tab shows where the first round's prompt went (system message, proposal notes, tool list, conversation, with characters and the share of the prompt tokens the server reported) and each round's prompt, cached, thinking and answer tokens, read time, speed and what ended it; the other tabs show the texts, with Copy this tab and Save as JSON. It stays on the device inside the kept thinking, is the first thing cut when an answer is too large to keep, and turning the Inspector off removes what it kept.

## 14c. Translation jobs and LocForge

### TRN-01: jobs

A translation job is a ticket of kind Translation (D-096), so it has a project, deadline, priority, estimate, checklist, files, comments, time and work blocks like any ticket and appears in every ticket view. Its own fields are the client, the direction (Japanese → English or English → Japanese), the document type, the source size in characters and the LocForge project; DayFrame adds the LocForge document, the line counts (total, translated, approved), the QA issue count and the delivery date. The Translate page (rail entry below Code) lists jobs as Open (by deadline, overdue and due-today deadlines marked), Delivered or All, with client, direction, deadline, approved share and state, and shows the selected job with its progress, actions, fields, checklist steps and files.

### TRN-02: taking in work

Dropping files on the job list, or New job, reads each file LocForge can import (up to 20 at a time, 400 MB each). DayFrame works out the direction from the text, the document type from the file name and extension (which picks LocForge's starter kit, game or business, and the job's checklist), the size from LocForge's import preview or the file's own text, and an estimate from the size and the owner's speed: characters per hour over the last ten finished jobs in that direction that have tracked time, once they add up to an hour, else 500 (JA→EN) or 1,200 (EN→JA). A dialog shows all of it per file, with the client (earlier clients offered), the DayFrame project and LocForge project (the client's last ones, else a new "Translation" project and a LocForge project named after the client), an optional deadline, the priority, a suggested work block per job and Send to LocForge. Work blocks keep to work hours (09:00–18:00 on weekdays without them), avoid breaks, timed events, other blocks and each other, and are at most three hours. Saving writes every job, its source file and its work block in one transaction; Ctrl+Z archives the new jobs.

### TRN-03: LocForge

LocForge stays a separate program with its own database. DayFrame runs its JSON command line from the folder set in Settings > Integrations > Translation, against the workspace there, in the owner's name (human:<name>), one command at a time for all jobs; a job shows what LocForge is doing or that it is waiting, and DayFrame waits for a running command before closing. Send to LocForge creates the LocForge project with the direction and starter kit when it is missing, imports the job's newest source file, runs Translate (memory, glossary and rules) and records the project, document and progress on the job, ticking its first step and moving it to In progress. A document with the same name and content that no other job uses is linked instead of imported again; a name another document already has gets the date added, so one job never overwrites another's document. Sending a job again imports its newest source file into its own document, which LocForge merges by key and keeps the work done; after the first send a job names its LocForge project by id. Open in LocForge starts LocForge's own window for editing lines.

### TRN-04: progress, QA, export and delivery

The page reads the progress of open jobs from LocForge at most once a minute, one call per project, and the refresh button reads it at once. Run QA records the number of issues and ticks the QA step when there are no blockers or errors. Export (all lines, or approved lines only) attaches LocForge's output to the job as an Output file and ticks the export step. Mark delivered completes the job and its steps and records the delivery date; Reopen and Ctrl+Z undo it. Archiving a job leaves its LocForge document in LocForge. Failures show LocForge's own message and leave the job as it was.

### TRN-05: settings

Settings > Integrations > Translation holds the LocForge folder and workspace (empty uses the default installation and its workspace folder) and the owner's LocForge name, with Check LocForge, which reports the version, workspace and projects. These are device settings, never synced; a job keeps using the workspace it was sent to.

### TRN-06: drafts from the local AI

Draft with local AI sends the lines of a job's LocForge document that still need translating, and have no proposal waiting, to the local model (AI-01): LocForge work packets of eight lines, at most 200 lines a run. A packet carries LocForge's own rules, glossary hits, neighbouring lines and reply schema; DayFrame asks once more after an unusable reply and otherwise skips those lines. Replies go back to LocForge as `claude:dayframe-local` (D-097), so every draft passes LocForge's checks and waits in its proposals inbox for the owner; DayFrame approves nothing. The job shows how many lines are done, and other LocForge commands wait until the run ends. Stop drafting ends it at once, and closing DayFrame or logging out stops it too; drafts already sent stay in the inbox. The report gives the lines drafted, rejected by LocForge's checks, left without a usable answer and with questions.

## 14d. Knowledge

DayFrame's own notes, kept in its database like tickets (D-120 to D-127, [KNOWLEDGE.md](docs/product/KNOWLEDGE.md)).

### KNW-01: notes that keep themselves

Every ticket has a note from the moment it exists, and so do meetings (a meeting event's note is its ticket's), working days, weeks and months, projects and people and clients. DayFrame writes their generated part from the records each time the note is shown, so it is never out of date and costs nothing to keep: a ticket's facts (key, project, kind, stage, priority, due date, time tracked and estimated, labels, client, blockers), description, checklist, summary and a timeline of its changes, comments, sessions, work blocks, files and completion, and its earlier meetings of the same series; a day's plan, work, tickets created, finished and commented on, meetings and notes, with links to its week and month; a week's days, hours, hours by project and by ticket, finished tickets and What I did; a month's weeks, hours, finished tickets by project and the decisions in its meeting notes; a project's open and finished tickets and its notes; a person's meetings and jobs. Each note has the owner's own part below, which DayFrame never overwrites. Changes to a ticket's stage, priority, due date, title, project, archive and Trash state are kept in a change log that syncs (D-121). People and clients come from translation clients, people fields in ticket details and the Attendees line of meeting notes; a person's note can list other spellings as aliases.

### KNW-02: the Knowledge page

The Knowledge page (rail entry below Assistant) opens on today's note. Its side pane has New (Quick note to the Inbox, Note, Reference or how-to, Person or client, From a template, Import a Markdown folder…), Today, Inbox and Review with their counts when either has something, a search field, pinned notes and the notes arranged By date (Year › Month with its weeks and days, each day listing the notes dated that day), By project (each project's note, its open tickets, then Finished and archived), By type, Folders (the owner's notes and references) or Tags (nested tags under their parent, with counts). A note shows its title, type, state, project, folder, tags and whether it is private; DayFrame's generated part as Markdown with links; then YOUR NOTES, the owner's part, in the live editor; and the notes that link to it. The header has Back, Open ticket, Open project or Open the day where they apply, Draft summary on a finished ticket, Pin, Graph and a menu: Rename, Other names and Merge into on person pages, Move to folder, File under a project, Tags, History, Filed or Back to the Inbox, Make private or Share with Claude again, Copy link, Copy as Markdown, Make a ticket and Delete note (to the Trash, with Undo). Search lists results as cards with the note, its type, date, heading and a short snippet, the owner's text ranked first; a click opens the note at that section.

### KNW-03: the editor and links

The owner's part is plain Markdown in a live editor that styles headings, emphasis, code, lists, checkboxes, quotes, links and #tags as they are typed; a click on a checkbox ticks it. Text saves itself a moment after typing stops, when the editor loses focus, when the note or page changes, at logout and when DayFrame closes; Ctrl+Z inside the editor undoes typing, and a kept version of the text before each sitting of typing, each AI or import change and each change from sync is stored for the version history (60 per note). Typing `[[` offers note titles. Ctrl+click follows `[[note]]` links (creating a note that does not exist yet), ticket keys (opening the ticket), dates (opening the day's note), the names of people, clients and projects, and web addresses. #tags in the text count as the note's tags and share colors with ticket labels of the same name. Meeting and person notes offer a template while their own part is empty.

### KNW-04: tickets, references and the Trash

A ticket's page has a Notes panel under its checklist: the owner's part of the ticket's note, edited in place, Draft summary when the ticket is finished, and Open in Knowledge. The inspector shows the first line of the note (its summary first), which opens it. The More menus have Open note in Knowledge and Find in Knowledge. A ticket's References can link a Knowledge note; references made to vault paths before Knowledge open the note they were imported as. Deleting a ticket keeps its note, shown as In the Trash; Delete permanently asks whether the ticket's notes with the owner's text go too (D-126). Notes in the Trash are listed with the rest and can be restored or deleted permanently.

### KNW-05: private notes, the local AI and Claude

A note is private when marked so, or when it has a private tag (Settings > Integrations > Knowledge, `private` by default). With Let the local AI search and read Knowledge on (the default), the local AI gets search_notes (at most twelve snippets, by type if asked), read_note (a section or about 2,500 characters with where to continue; a note is named by id, title, ticket key, date, month or name), list_notes (by type, tag, project and dates, or a summary of types, folders and tags) and write_note, which proposes a new note or reference, an addition under a heading to any existing note, or a ticket note's summary. It reads private notes too. Its notes are saved when the answer ends, or wait as proposal cards when the owner turned that off (AI-03), with Undo either way; a note or comment can carry pictures, screenshots the local AI took with take_screenshot or images it looked at, kept as the note's files or the comment's screenshots; the note's version history marks them as Local AI. Draft summary asks it for a finished ticket's summary.

`python -m dayframe.notes_mcp --data-dir <profile> [--account <name>]` runs a Model Context Protocol server over standard input and output for Claude Code, Claude Desktop and other MCP clients (Settings > Integrations > Knowledge shows the command and copies a client setup). It opens the database read-only, never migrating or writing it, refuses a database from another DayFrame version, and works whether the window is open or not, seeing changes as they are saved. It offers search_notes, read_note and list_notes over every note except private ones, overview, find_tickets, get_ticket, calendar and time_report read-only, and write_note, create_ticket and update_ticket, whose proposals wait in the Review queue (KNW-08). Text that looks like a password, token or key is hidden, results are short (snippets, sections and pieces up to 12,000 characters) and every answer is cut at 16,000 characters. Its search index is `knowledge-index-mcp.db` in the profile, apart from the window's `knowledge-index.db`; both are caches outside backups and sync.

### KNW-07: the Inbox and filing

Quick note to the Inbox makes a note that waits in the Inbox, and notes Claude proposes land there too. The Inbox lists its notes with filing suggestions worked out from rules, not a model: File under the project whose ticket key, name or key the note mentions; Move to the folder that holds notes with the same tags or whose name the note uses; Tag with a tag other notes have whose word the note uses (never a private tag). Each suggestion says why. Filed takes a note out of the Inbox (with Undo), and Back to the Inbox puts it back. An Inbox note shows its suggestions above its text too.

### KNW-08: the Review queue

Claude's MCP server never writes the database: write_note, create_ticket and update_ticket (the local AI's own tools, with their checks) leave their proposals as files in the profile's `review-inbox` folder, and DayFrame moves them into the device-only Review queue within about ten seconds while it runs, with a toast. A note Claude writes is marked as from Claude in its version history and starts in the Inbox. When a ticket is finished, the local AI drafts the summary of its note fifteen seconds later, when Draft a summary when a ticket is finished is on (Settings > Integrations > Knowledge, on by default) and the Assistant has found its model loaded during this session; finishing a ticket never starts a model, a ticket reopened in the meantime is skipped, and the draft goes to the Review queue with anything that looks like a password hidden. Knowledge › Review lists waiting proposals with what they would change, then the last decided ones. Apply runs a proposal in one transaction, Ctrl+Z takes it back (refused when the record changed again since), and Skip sets it aside with Undo. The rail button's tooltip gives the count waiting.

### KNW-09: templates, files and history

The owner's templates are notes in the Templates folder (and folders under it): New › From a template asks for a title and makes a note of the template's type and tags with {{date}}, {{time}}, {{weekday}}, {{week}}, {{month}} and {{title}} filled in, and New template… starts one. A template named Meeting or Person replaces DayFrame's own for meeting and person notes. A note can hold files: Add files… or a picture pasted into the text, which is kept as a file of the note and written as `![picture-….png](file:<id>)`; Ctrl+click opens it. Files of a note sync like a ticket's and go with it when the note is deleted permanently. History… lists a note's kept versions with their text and source, and Restore this version puts one back with Undo.

### KNW-10: the graph

Graph on a note shows the notes linked with it as dots joined by lines: the notes its text and DayFrame's part link to, the notes linking to it and the project it is filed under, one step away or two (Its links, Two steps). Everything linked shows every note the owner linked in their own text, with the projects those are filed under. At most 150 notes are drawn, the nearest and most linked first, and the caption says when some were left out. Dots are colored by type and the open note is ringed; hovering a dot brightens its links, a click opens the note, the wheel zooms and dragging moves the view. The layout is the same each time for the same notes.

### KNW-11: merging people and clients

Merge into… on a person or client page joins it to another one: the other page gets its name and other names as aliases, its tags and its text under "From <name>", and the merged page is archived. A name kept as an alias opens that page and never makes a page of its own again, from translation clients, people fields or meeting Attendees lines alike. Ctrl+Z puts both pages back. Other names… edits a page's aliases, and warns when a name already has a page of its own.

### KNW-06: importing the Obsidian vault

Import a Markdown folder… (Knowledge's New menu, or Settings > Integrations > Knowledge) reads a folder once and lists what it will do: every Markdown note becomes a note in the same folder path with its title, tags (front matter and inline), creation time and text, and notes whose names start with a ticket key (DayFrame's old ticket notes) are added to that ticket's note under "From <path>". Dot folders, names suggesting secrets, files over 2 MB and texts over 100,000 characters are skipped and listed. The folder is never changed, and the import is one change with Ctrl+Z. Obsidian vault support (the vault page, Open in Obsidian and the vault settings) is gone (D-120).

## 15. Data reliability, accessibility, and quality

- Transactional migrations, foreign keys, integrity constraints, and backups.
- Recoverable deletions, durable outbox for sync, and visible conflict state.
- Keyboard-operable essential workflows and focus management.
- Status conveyed by text/icon as well as color.
- Accessible text contrast, scalable text, reduced-motion support, and no mandatory drag-only actions.
- Long titles, empty states, loading, errors, offline state, and no-connection states designed explicitly.
- No fake success toasts or functional-looking controls without an implemented action.
- Local logs omit passwords, session tokens, personal note bodies, and unnecessary ticket content.
- Cross-platform paths and native build verification; no hardcoded Windows runtime data path.

## 16. Milestones and implementation status

1. Documentation and infrastructure decisions.
2. Cross-platform scaffold, theme system, settings persistence, and account/database foundation.
3. Working local Today, ticket CRUD, Kanban/Details, and durable timer.
4. Calendar/work blocks, major-event countdowns, and notes.
5. Project Map with rule-based sections and robust manual placement.
6. Authenticated local sync, conflict review, device management, and backup/restore.
7. Repository overview and later team features.

Some foundation work for sync begins in milestone 2 even if the network feature ships later. Do not postpone stable IDs, revision metadata, or workspace authorization until the sync UI is built.

## 17. Acceptance examples

| ID | Observable acceptance |
|---|---|
| A-01 | Home has no secondary sidebar; Projects reveals one and it can collapse. |
| A-02 | Editing a ticket's title/status in one view updates every other view and survives restart. |
| A-03 | Overdue deadlines stay unchanged after midnight and restart. |
| A-04 | Three major-event countdowns handle Today, pinned events, and timezone date changes. |
| A-05 | Moving a scheduled work session does not change the ticket deadline. |
| A-06 | Starting, pausing, and stopping a timer survives navigation and restart without lost time. |
| A-07 | A new map ticket matches a section or appears in Unsorted. |
| A-08 | New rules preserve manually placed cards; releasing a pin restores automatic placement. |
| A-09 | A map drag previews classification changes and Undo reverses both fields and placement. |
| A-10 | A linked map reference edits one shared ticket and removing it does not delete the ticket. |
| A-11 | A dependency block does not silently change workflow status. |
| A-12 | Themes, density, text scale, and panel widths persist at their documented scopes. |
| A-13 | Database writes and failed migrations cannot leave a partial ticket or corrupt its relations. |
| A-14 | Two-device sync, when implemented, survives duplicate requests, offline edits, conflict, and deletion. |
| A-15 | Another account/workspace cannot read unauthorized private records through the data/API layer. |
| A-16 | Windows and the selected Linux target launch from their own native package and preserve user data. |
| A-17 | Unimplemented Subversion/Team controls explain availability rather than pretending to complete actions. |
| A-18 | A changeset shelved on one device restores the same files in another device's checkout; push and pull never rewrite remote history. |

## 18. Confirmed infrastructure decisions

Installable offline-capable Windows/Linux desktop; automatic same-LAN synchronization and manual Sync; an always-on Linux hub; private username/password accounts and registered devices; merge independent fields and review same-field conflicts; target one active account timer with offline-overlap review; Graphite/Cyan, Charcoal/Amber/Sage, Light and System modes with independent density/text size; Linux Mint and 1920×1200 dashboard display; login protection with OS/disk encryption.

Initial packages target x64 as a development assumption. Verify exact Mint version and CPU before native Linux deployment. Hub address/certificate and remote-machine access are operational setup details, not invented configured endpoints. Product development began after these decisions were recorded.

## 19. Provenance

The decision log records accepted product choices. DESIGN_SYSTEM.md defines the native layout and visual profiles; docs/screenshots/current/ provides current UI references. The written specification is authoritative for behavior.


## 20. Latest owner correction — compact native app

The owner explicitly requests a normal windowed app with small text, compact pieces and tight spacing following the compact native dashboard layout. Default1280×800, minimum980×640, resizable; the display resolution1920×1200 must not dictate the window size. Today uses compact rows with Priorities/Due today/Overdue counts; the week strip, Day Agenda, three major-event countdown tiles and upcoming events sit alongside (HOME-06, HOME-07). Medium widths put Day Agenda and Coming up in tabs; narrow screens use Tasks/Week/Coming up tabs when the inspector needs room. Home's blocks sit in fixed proportions with no dividers to drag. Keep the compact project pane, five Kanban lanes, detail inspector, footer quick capture and daily tracked total.

Passwords have no minimum length; simple values such as tyler are valid. Remember local sign-in after account creation/login, including across application restarts. Explicit Options → Log out clears remembered sign-in and requires the next login. Store a local account/device marker, never the password, outside backups and sync. Existing password verifiers remain valid; an authenticated local-password-change action is available.

Use bounded native modal forms with scrolling content and a fixed action footer. Ticket work blocks are real linked records; moving a block cannot edit its ticket deadline. The project board includes project/status/label filters and real checklist controls. Map sections/rules can be edited, with preserved manual placement and zoom controls. These corrections override the earlier larger-dashboard layout guidance.


## Calendar and map refinement — 2026-11-04

Latest owner instructions override earlier Notes UI/simple calendar/palette-only concepts. Exact behavior: docs/product/CALENDAR_AND_MAP.md and docs/product/DESIGN_SYSTEM.md.

- Month, Upcoming/details/presets, Sunday–Saturday Week; ordered color/duration marks.
- Click event/work editing; 15-minute single-day move/resize and Undo; independent deadlines.
- Multi-day events, yearly birthdays, metadata/color/archive; Home events/new tickets/timer.
- Graphite/Terminal/Paper/Studio change fonts, shapes and surfaces. Hide Notes UI, preserve data.
- Section center nests; right/left means after/before. Ticket right/left means dragged child/parent.
- Hold 1.5 seconds, ghost/progress, release and confirm. Early release/Cancel changes nothing.
- Parentage stays separate from dependency blocking. Preview inherited tags and empty component/milestone values.
- Collapsible Unsorted, red nonzero count. Reject cycles/cross-project links locally/on hub; Undo restores records.


## Quick Add, screenshot and label refinement — 2026-11-04

Correct rounded native control artifacts, bright tab lines and clipped row badges. Polish Quick Add with initial state/priority, preset labels, descriptions, estimates, checklists, parent/map choices and batch capture. Preserve drafts on failure and atomically persist creation/classification/placement.

Preset labels include red bug and teal feature. Enter/comma/Add commits a typed label without submitting the modal; chips are removable and saved custom names appear in suggestions. Use consistent colors across editor/cards, with visible text.

Apply theme-matched native Windows caption/text/border colors on supported systems, preserving ordinary OS window behavior. Exact scope and platform limits: docs/product/QUICK_ADD_AND_LABELS.md.
